"""足から作った読み取りの面を、組ごとに 1 回だけ作り、使い回し、手放すこと（D65 第3.2節の 10）。

`app.composition.BarSurfaces` は、探索の実験の組（標準・候補）ごとに 1 回だけ作り、その組の全部の
バックテストに引数で渡す。ここで確かめること:

- 1 本ずつの探索・再現・採用審査・前さばきで、作る回数が組の数と同じ。次の組の分を作る時には、
  前の組の分が残っていない。終わった後には 1 つも残らない（弱い参照で見る。不要メモリの回収は
  止めておくので、回収を待たないと消えない持ち方も見つかる）。
- 並列の実行では、親は 1 つも作らない（親は子を起こす前に足を手放す。D26 §3.3）。
- 後の区間で使った面を前の区間のバックテストに使っても、作りたての面と保存物が 1 バイトも違わない。
- 研究のバックテストの面に、封印の許可を入れる欄も、許可も無い（D65 の仮置き 8【決定】）。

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
from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.app import composition, parallel_search, screening
from odyssey_fx.backtest.domain.policies import RunConfig
from odyssey_fx.evaluation.adapters.fs_store import read_experiment_manifest
from odyssey_fx.evaluation.adapters.search_report import write_search_report
from odyssey_fx.evaluation.domain.search import TrialPhase
from odyssey_fx.evaluation.domain.variant import VARIANTS, Variant
from odyssey_fx.marketdata.application.asof import AsOfView, ExecutionSeriesView
from odyssey_fx.marketdata.application.snapshot_access import FinalSources
from odyssey_fx.marketdata.domain.final_grant import FinalReadGrant
from odyssey_fx.strategy.compiler.compiled import CompiledStrategy
from tests.fixtures.mt5 import guard_scenes as scenes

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
        #: バックテストが読む snapshot（走った順）。
        self.runs: list[str] = []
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
        assert surfaces.verified.verified_for(plan.inputs.snapshot, plan.inputs.allowed_partitions)
        seen.runs.append(str(plan.inputs.snapshot.snapshot_id))
        return wire(plan, surfaces, *args, **kwargs)

    for name, value in (
        ("BarSurfaces", _Surfaces),
        ("AsOfView", _View),
        ("ExecutionSeriesView", _Execution),
    ):
        monkeypatch.setattr(composition, name, value)
    for module in (composition, screening):
        monkeypatch.setattr(module, "_research_surfaces", made)
        monkeypatch.setattr(module, "_run_use_case", wired)
    gc.collect()
    gc.disable()
    try:
        yield seen
    finally:
        gc.enable()


@dataclasses.dataclass(frozen=True)
class _Scene:
    workspace: scenes.SearchWorkspace
    #: 並列で走らせた探索の出力（再現と審査が読む）。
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
        """採用審査の、固定した試行の run の結線（全部の単位を走らせられる）。"""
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
        workspace = scenes.build_search(root)
        out = root / "parallel"
        with pytest.MonkeyPatch.context() as parent:

            def refuse(plan: Any) -> None:
                pytest.fail("並列の親が、足から作る読み取りの面を作った")

            parent.setattr(composition, "_research_surfaces", refuse)
            parent.setattr(parallel_search, "free_memory_bytes", lambda: 1 << 50)
            shown = scenes.run_command(workspace.run_argv(out, "parallel"))
        assert "2 つの子プロセスで並列に走らせる" in shown
        assert patch is not None
        yield _Scene(workspace=workspace, out=out)


def test_the_parallel_parent_builds_nothing_and_the_children_run(scene: _Scene) -> None:
    """場面を作った時に、親は面を作らず（作れば失敗する）、両組のバックテストは終わっている。"""
    assert len(list(scene.out.glob("runs/*/result.json"))) > 2 * len(VARIANTS)


def test_a_serial_search_builds_once_per_variant_and_lets_go(
    scene: _Scene, builds: _Builds, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: list[int] = []

    def written(*args: Any, **kwargs: Any) -> Any:
        held.append(builds.alive)
        return write_search_report(*args, **kwargs)

    monkeypatch.setattr(composition, "write_search_report", written)
    scene.workspace.empty_ledger()
    scenes.run_command(scene.workspace.run_argv(tmp_path / "out", "serial"))
    assert builds.made == scene.pair
    assert len(builds.runs) > 2 * len(VARIANTS)
    assert held == [0], "レポートを書く時に、最後の組の面が残っている"
    assert builds.alive == 0


def test_a_serial_reproduction_builds_once_per_variant_and_lets_go(
    scene: _Scene, builds: _Builds, tmp_path: Path
) -> None:
    argv = ["experiment", "reproduce", "--experiment-dir", str(scene.out / _VERSION)]
    shown = scenes.run_command([*argv, *scene.common(tmp_path / "again"), "--variant-mode=serial"])
    assert "判定: REPRODUCED" in shown
    assert builds.made == scene.pair
    assert len(builds.runs) > 2 * len(VARIANTS)
    assert builds.alive == 0


def test_a_screening_builds_once_for_all_trials_and_lets_go(
    scene: _Scene, builds: _Builds, tmp_path: Path
) -> None:
    argv = ["experiment", "screen", "--experiment", str(scene.workspace.experiment)]
    scenes.run_command([*argv, *scene.common(tmp_path / "screen"), "--card", "c_test_surfaces"])
    assert builds.made == [scene.workspace.standard]
    assert builds.runs == [scene.workspace.standard] * 2
    assert builds.alive == 0


def _units(
    wiring: composition.ReviewRunWiring, variant: Variant, phase: TrialPhase | None = None
) -> list[tuple[RunConfig, CompiledStrategy]]:
    """組の単位の設定（試行 → 区間の順）。同じ設定（前の fold の検証と次の選定）は 1 つにする。"""
    found: dict[RunConfig, CompiledStrategy] = {}
    for trial in wiring.prepared.trials:
        assert trial.compiled is not None
        for unit, config in trial.run_configs:
            if unit.variant is variant and phase in (None, unit.phase):
                found[config] = trial.compiled
    return list(found.items())


def test_the_review_runs_build_once_per_variant_and_let_go(
    scene: _Scene, builds: _Builds, tmp_path: Path
) -> None:
    """採用審査は、組ごとに全部の検証区間を続けて走らせる（`app.adoption_review._fixed_run`）。"""
    wiring = scene.wiring(tmp_path)
    for variant in VARIANTS:
        for config, compiled in _units(wiring, variant, TrialPhase.VALIDATION):
            wiring.runner.run(config, compiled)
    assert builds.made == scene.pair
    assert builds.alive > 0
    del wiring
    assert builds.alive == 0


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
    assert len({config.run_interval for config, _ in units}) == 3
    for config, compiled in units:
        shared.runner.run(config, compiled)
    assert len(builds.made) == 1
    del shared
    runner = fresh.runner
    assert isinstance(runner, composition._SearchRunner)
    for config, compiled in units:
        runner.run(config, compiled)
        runner.release()
    assert len(builds.made) == 1 + len(units)
    written = _tree(tmp_path / "shared")
    assert len(written) > 20 * len(units)
    assert written == _tree(tmp_path / "fresh")


def test_the_bar_surfaces_have_no_field_for_a_sealed_permit() -> None:
    """最終検証だけの物は `FinalInputs` に分けてあり、研究の計画はそれを持たない。"""
    sealed = {FinalSources, FinalReadGrant, composition.FinalInputs}
    hints = typing.get_type_hints(composition.BarSurfaces)
    for name, hint in hints.items():
        assert not sealed & {hint, *typing.get_args(hint)}, name
    (field,) = (f for f in dataclasses.fields(composition._RunPlan) if f.name == "final")
    assert field.default is None
