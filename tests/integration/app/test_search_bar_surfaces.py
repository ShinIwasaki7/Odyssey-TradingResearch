"""足と、足から作った読み取りの面を、組ごとに 1 回だけ作り、使い回し、手放すこと（D65 第3.2節の 10、
D67 第3.1節の 2・4）。

`app.composition.BarSurfaces` は、探索の実験の組（標準・候補）ごとに 1 回だけ作り、その組の全部の
バックテストに引数で渡す。ここで確かめること:

- 1 本ずつの探索・再現・採用審査・事前スクリーニングで、作る回数が組の数と同じ。
  次の組の分を作る時には、前の組の分が残っていない。終わった後には 1 つも残らない（弱い参照で見る。
  不要メモリの回収は止めておくので、回収を待たないと消えない持ち方も見つかる）。
- 候補の組の足を読む直前に、標準の組の足が 1 本も残っていない。遅延の設定がある場合・同じ版の
  再実行（計算が全部使い回される場合）・再現・採用審査でも同じ。
- 並列の実行と再現の親は、足も、足から作る面も、1 つも作らない。
- 後の区間で使った面を前の区間のバックテストに使っても、作りたての面と保存物が 1 バイトも違わない。
- 短い区間のバックテストの結線は、系列の全部の足を読まない（読んだ本数を数える）。
- 研究のバックテストの面に、封印の許可を入れる欄も、許可も無い（D65 の仮置き 8【決定】）。許可が
  通りうる 4 つの道（ビュー 2 つ・照合済みの足・公開フィードの組み立て）を、実行した全部の
  バックテストで見る。

場面は、標準と候補で足の値も無記録の足も違う小さな探索（`tests/fixtures/mt5/guard_scenes.py` の
`build_search`）。保存物そのものは `test_search_tree_identity_mt5.py` が固定値と比べる。

人工データだけを使う。
"""

from __future__ import annotations

import dataclasses
import gc
import hashlib
import typing
import weakref
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.app import composition, parallel_search, screening
from odyssey_fx.backtest.domain.policies import RunConfig
from odyssey_fx.common.time import Interval
from odyssey_fx.evaluation.adapters.fs_store import read_experiment_manifest
from odyssey_fx.evaluation.domain.search import TrialPhase
from odyssey_fx.evaluation.domain.variant import VARIANTS, Variant
from odyssey_fx.marketdata.application import publication
from odyssey_fx.marketdata.application.asof import AsOfView, ExecutionSeriesView
from odyssey_fx.marketdata.application.snapshot_access import FinalSources
from odyssey_fx.marketdata.domain.access import AccessClass
from odyssey_fx.marketdata.domain.final_grant import FinalReadGrant
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.strategy.compiler.compiled import CompiledStrategy
from tests.fixtures.mt5 import guard_scenes as scenes
from tests.fixtures.synthetic.bar_reads import (
    BarReads,
    counts_when_called,
    no_bar_reads,
    watched_bar_reads,
)
from tests.fixtures.synthetic.counted import CountedBars

_VERSION: Final = Path("runs/experiments") / scenes.SEARCH_EXPERIMENT_ID / "v1"


# 本番の型は弱い参照を受け付けないので、受け付けるだけの派生の型に差し替える。
class _Surfaces(composition.BarSurfaces):
    __slots__ = ("__weakref__",)


class _View(AsOfView):
    __slots__ = ("__weakref__",)


class _Execution(ExecutionSeriesView):
    __slots__ = ("__weakref__",)


class _Builds:
    """作った面と、面を使ったバックテストの記録。"""

    def __init__(self) -> None:
        #: 作った面が読む snapshot（作った順）。
        self.made: list[str] = []
        #: バックテストが読む snapshot（実行した順）。
        self.runs: list[str] = []
        #: 組み立てた公開フィードの数。
        self.feeds = 0
        self._parts: list[weakref.ref[Any]] = []

    def add(self, plan: Any, surfaces: composition.BarSurfaces) -> None:
        assert surfaces.market_data.final_sources is None
        assert surfaces.execution_view.final_sources is None
        self.made.append(str(plan.inputs.snapshot.snapshot_id))
        self._parts += [
            weakref.ref(part) for part in (surfaces, surfaces.market_data, surfaces.execution_view)
        ]

    @property
    def alive(self) -> int:
        """まだ残っている面の部品の数。"""
        return sum(part() is not None for part in self._parts)


@pytest.fixture
def builds(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Builds]:
    seen = _Builds()
    make, wire = composition._research_surfaces, composition._run_use_case

    def made(plan: Any) -> composition.BarSurfaces:
        assert seen.alive == 0, "前の組の面を持ったまま、次の組の面を作った"
        surfaces = make(plan)
        seen.add(plan, surfaces)
        return surfaces

    def wired(plan: Any, surfaces: composition.BarSurfaces, *args: Any, **kwargs: Any) -> Any:
        # 最終検証だけの物を持たず、足は許可なしで照合した研究の期間の物だけ。
        allowed = plan.inputs.allowed_partitions
        assert plan.final is None
        assert surfaces.verified.verified_for(plan.inputs.snapshot, allowed)
        assert {item.access_class for item in allowed} == {AccessClass.RESEARCH_HISTORY}
        seen.runs.append(str(plan.inputs.snapshot.snapshot_id))
        return wire(plan, surfaces, *args, **kwargs)

    def feed(*args: Any, **kwargs: Any) -> Any:
        assert "final_sources" not in kwargs, "研究の公開フィードに封印の許可を渡した"
        seen.feeds += 1
        return publication.build_feed(*args, **kwargs)

    for name, value in (
        ("build_feed", feed),
        ("BarSurfaces", _Surfaces),
        ("AsOfView", _View),
        ("ExecutionSeriesView", _Execution),
    ):
        monkeypatch.setattr(composition, name, value)
    monkeypatch.setattr(composition, "_research_surfaces", made)
    for module in (composition, screening):
        monkeypatch.setattr(module, "_run_use_case", wired)
    gc.collect()
    gc.disable()
    try:
        yield seen
    finally:
        gc.enable()


@pytest.fixture
def reads() -> Iterator[BarReads]:
    with watched_bar_reads() as seen:
        yield seen


@dataclasses.dataclass(frozen=True)
class _Scene:
    workspace: scenes.SearchWorkspace
    #: 並列で実行した探索の出力（再現と審査が読む）。
    out: Path

    @property
    def pair(self) -> list[str]:
        """組の順の snapshot。"""
        return [self.workspace.standard, self.workspace.candidate]

    def common(self, out: Path) -> list[str]:
        repo = self.workspace.repo
        return ["--snapshots", str(repo / "data/snapshots"), "--out", str(out)] + [
            "--repo-root",
            str(repo),
        ]

    def wiring(self, out: Path) -> composition.ReviewRunWiring:
        """採用審査の、固定した試行の run の結線（全部の単位を実行できる）。"""
        repo = self.workspace.repo
        wiring = composition.review_run_wiring(
            manifest=read_experiment_manifest(self.out / _VERSION),
            snapshots_root=repo / "data/snapshots",
            repo_root=repo,
            artifacts_root=out,
        )
        assert isinstance(wiring, composition.ReviewRunWiring), wiring
        return wiring


@pytest.fixture(scope="module")
def scene(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Scene]:
    """探索を並列で 1 回通した場面。親が面を作ったら、その場で失敗する。"""
    root = tmp_path_factory.mktemp("bar-surfaces")
    with scenes.fixed_fingerprints() as patch:
        workspace = scenes.build_search(root, lengths=scenes.PARALLEL_LENGTHS, meets=True)
        out = root / "parallel"
        with pytest.MonkeyPatch.context() as parent:

            def refuse(plan: Any) -> None:
                pytest.fail("並列の親が、足から作る読み取りの面を作った")

            parent.setattr(composition, "_research_surfaces", refuse)
            parent.setattr(parallel_search, "free_memory_bytes", lambda: 1 << 50)
            with no_bar_reads():
                shown = scenes.run_command(workspace.run_argv(out, "parallel"))
        assert "2 つの子プロセスで並列に実行する" in shown
        assert patch is not None
        yield _Scene(workspace=workspace, out=out)


def test_the_parallel_parent_builds_nothing_and_the_children_run(scene: _Scene) -> None:
    """場面を作った時に、親は面を作らず（作れば失敗する）、両組のバックテストは終わっている。"""
    assert len(list(scene.out.glob("runs/*/result.json"))) > 2 * len(VARIANTS)


def test_the_parent_of_a_parallel_reproduction_makes_no_bars(
    scene: _Scene, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(parallel_search, "free_memory_bytes", lambda: 1 << 50)
    argv = ["experiment", "reproduce", "--experiment-dir", str(scene.out / _VERSION)]
    with no_bar_reads():
        shown = scenes.run_command(
            [*argv, *scene.common(tmp_path / "again"), "--variant-mode=parallel"]
        )
    assert "2 つの子プロセスで並列に再現する" in shown
    assert "判定: REPRODUCED" in shown


def _delayed(scene: _Scene, target: Path) -> Path:
    """場面の実験に、足が 1 本遅れて届く設定を足した実験設定。"""
    head, tail = scene.workspace.experiment.read_text(encoding="utf-8").split("evaluation:")
    target.write_text(
        f'{head}delay_scenario:\n  id: "one_bar_late"\n  version: 1\n  rules:\n'
        '    - {kind: "INJECTED_BAR_DELAY", series: "USDJPY/1h/bid",'
        f' bar_start: "{scenes.first_search_hour(3)}", delay: "150m"}}\n\nevaluation:{tail}',
        encoding="utf-8",
    )
    return target


def _held_when_writing(
    patch: pytest.MonkeyPatch, name: str, builds: _Builds, reads: BarReads
) -> list[tuple[int, int]]:
    """書き出しの関数 `name` が呼ばれるたびの、残っている面の部品の数と足の本数。"""
    return counts_when_called(patch, composition, name, lambda: (builds.alive, reads.held))


@pytest.mark.parametrize("delayed", [False, True])
def test_a_serial_search_builds_once_per_variant_and_lets_go(
    scene: _Scene,
    builds: _Builds,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    delayed: bool,
) -> None:
    """2 回目（同じ版の再実行）は計算が全部使い回され、最初に足を読むのは取引の診断の口になる。"""
    argv = scene.workspace.run_argv(tmp_path / "out", "serial")
    if delayed:
        experiment = _delayed(scene, tmp_path / "delayed.yaml")
        argv[argv.index(str(scene.workspace.experiment))] = str(experiment)
    scene.workspace.empty_ledger()
    for attempt in (1, 2):
        with watched_bar_reads() as reads, monkeypatch.context() as patch:
            held = _held_when_writing(patch, "write_search_report", builds, reads)
            scenes.run_command(argv)
            assert builds.made == scene.pair, attempt
            assert builds.feeds == len(builds.runs) > 2 * len(VARIANTS)
            assert held == [(0, 0)], "レポートを書く時に、最後の組の面か足が残っている"
            assert builds.alive == 0
            assert reads.snapshots() == scene.pair, attempt
            assert reads.held_before(scene.workspace.candidate) == 0, attempt
            assert reads.held == 0, attempt


def test_a_search_that_does_not_need_the_candidate_never_reads_its_bars(
    builds: _Builds, tmp_path: Path
) -> None:
    """標準の組が満たさない版は、候補の組の足を 1 本も読まず、面も作らない（D68 §3.1）。"""
    workspace = scenes.build_search(tmp_path)
    with watched_bar_reads() as reads:
        scenes.run_command(workspace.run_argv(tmp_path / "out", "serial"))
        assert reads.snapshots() == [workspace.standard]
        assert reads.held == 0
    assert builds.made == [workspace.standard]
    assert builds.alive == 0


def test_a_serial_reproduction_builds_once_per_variant_and_lets_go(
    scene: _Scene,
    builds: _Builds,
    reads: BarReads,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = _held_when_writing(monkeypatch, "write_reproduction", builds, reads)
    argv = ["experiment", "reproduce", "--experiment-dir", str(scene.out / _VERSION)]
    shown = scenes.run_command([*argv, *scene.common(tmp_path / "again"), "--variant-mode=serial"])
    assert "判定: REPRODUCED" in shown
    assert held == [(0, 0)], "再現の記録を書く時に、最後の組の面か足が残っている"
    assert builds.made == scene.pair
    assert len(builds.runs) > 2 * len(VARIANTS)
    assert builds.alive == 0
    assert reads.snapshots() == scene.pair
    assert reads.held_before(scene.workspace.candidate) == 0
    assert reads.held == 0


def test_a_screening_builds_once_for_all_trials_and_lets_go(
    scene: _Scene,
    builds: _Builds,
    reads: BarReads,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = counts_when_called(monkeypatch, screening, "screen_card", lambda: builds.alive)
    argv = ["experiment", "screen", "--experiment", str(scene.workspace.experiment)]
    scenes.run_command([*argv, *scene.common(tmp_path / "screen"), "--card", "c_test_surfaces"])
    assert builds.made == [scene.workspace.standard]
    assert builds.runs == [scene.workspace.standard] * 2
    assert held == [0], "合図を比べる時に、バックテストの面が残っている"
    assert builds.alive == 0
    # 足は、合図の比べ（1 分足の口）まで読み直さずに使う。
    assert reads.snapshots() == [scene.workspace.standard]
    assert len(reads.reads) == len({path for path, _ in reads.reads})
    assert reads.held == 0


def _length(interval: Interval) -> timedelta:
    return interval.end - interval.start


def _units(
    wiring: composition.ReviewRunWiring, variant: Variant, phase: TrialPhase | None = None
) -> list[tuple[RunConfig, CompiledStrategy]]:
    """組の単位の設定（試行 → 区間の順）。（同じ設定は 1 つにする）。"""
    found: dict[RunConfig, CompiledStrategy] = {}
    for trial in wiring.prepared.trials:
        assert trial.compiled is not None
        for unit, config in trial.run_configs:
            if unit.variant is variant and phase in (None, unit.phase):
                found[config] = trial.compiled
    return list(found.items())


def test_the_review_runs_build_once_per_variant_and_let_go(
    scene: _Scene, builds: _Builds, reads: BarReads, tmp_path: Path
) -> None:
    """採用審査は、組ごとに全部の検証区間を続けて実行する（`app.adoption_review._fixed_run`）。"""
    wiring = scene.wiring(tmp_path)
    for variant in VARIANTS:
        for config, compiled in _units(wiring, variant, TrialPhase.VALIDATION):
            wiring.runner.run(config, compiled)
    assert builds.made == scene.pair
    assert reads.snapshots() == scene.pair
    assert reads.held_before(scene.workspace.candidate) == 0
    assert builds.alive > 0 and reads.held > 0
    wiring.runner.release()
    assert builds.alive == 0 and reads.held == 0


def _tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.mark.parametrize("variant", VARIANTS)
def test_surfaces_that_served_a_later_interval_write_the_same_bytes(
    scene: _Scene, builds: _Builds, tmp_path: Path, variant: Variant
) -> None:
    """後の区間から前の区間へ戻る順で、1 つの面を使い回したときと、毎回作り直したときを比べる。"""
    shared, fresh = scene.wiring(tmp_path / "shared"), scene.wiring(tmp_path / "fresh")
    units = sorted(
        _units(shared, variant), key=lambda unit: unit[0].run_interval.start.value, reverse=True
    )
    assert len({config.run_interval for config, _ in units}) == 6
    for config, compiled in units:
        shared.runner.run(config, compiled)
    assert len(builds.made) == 1
    del shared
    runner = fresh.runner
    for config, compiled in units:
        runner.run(config, compiled)
        runner.release()
    assert len(builds.made) == 1 + len(units)
    written = _tree(tmp_path / "shared")
    assert len(written) > 20 * len(units)
    assert written == _tree(tmp_path / "fresh")


def test_the_wiring_of_a_short_run_does_not_walk_all_bars(
    scene: _Scene, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1 本の結線で読む足は、系列の足の一部だけ（全件の走査へ戻ると、出力は同じまま遅くなる）。

    数えるのは 2 つ。面の足の並び（公開した足の表・被覆の報告）から取り出した本数と、公開フィードが
    イベントを調べた足の本数。
    """
    counted: dict[SeriesId, CountedBars] = {}
    examined: list[object] = []
    make, times = composition._research_surfaces, publication.bar_event_times

    def made(plan: Any) -> composition.BarSurfaces:
        surfaces = make(plan)
        bars_of = {series: CountedBars(bars) for series, bars in surfaces.bars_of.items()}
        counted.update(bars_of)
        return dataclasses.replace(surfaces, bars_of=bars_of)

    def examine(**kwargs: Any) -> Any:
        examined.append(kwargs["bar_end"])
        return times(**kwargs)

    class _Wired(Exception):
        """結線が終わった（バックテストは実行しない）。"""

    def stop(*args: Any, **kwargs: Any) -> None:
        raise _Wired

    monkeypatch.setattr(composition, "_research_surfaces", made)
    monkeypatch.setattr(publication, "bar_event_times", examine)
    monkeypatch.setattr(composition, "RunBacktest", stop)
    wiring = scene.wiring(tmp_path)
    config, compiled = min(
        _units(wiring, Variant.STANDARD), key=lambda unit: _length(unit[0].run_interval)
    )
    with pytest.raises(_Wired):
        wiring.runner.run(config, compiled)
    # 足は 7 日分、区間は 6 時間。全件を 1 回でも調べれば、読んだ本数は系列の本数以上になる。
    assert _length(config.run_interval) == timedelta(hours=6)
    long = {series: bars for series, bars in counted.items() if len(bars) >= 100}
    assert {series.timeframe.id for series in long} == {"1m", "15m", "1h"}
    for series, bars in long.items():
        assert 0 < bars.reads < 0.75 * len(bars), series
    delivered = sum(len(bars) for series, bars in counted.items() if series.timeframe.id != "1m")
    assert 0 < len(examined) < 0.25 * delivered


def test_the_bar_surfaces_have_no_field_for_a_sealed_permit() -> None:
    """最終検証だけの物は `FinalInputs` に分けてあり、研究の計画はそれを持たない。"""
    sealed = {FinalSources, FinalReadGrant, composition.FinalInputs}
    hints = typing.get_type_hints(composition.BarSurfaces)
    for name, hint in hints.items():
        assert not sealed & {hint, *typing.get_args(hint)}, name
    (field,) = (f for f in dataclasses.fields(composition._RunPlan) if f.name == "final")
    assert field.default is None
