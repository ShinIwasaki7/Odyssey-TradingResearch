"""足のファイルが壊れているとき、どこで・どう止まるか（D67 第3.1節の表・第4.2節・第4.3節）。

- 準備の照合: どの壊れ方でも、試行台帳にも記録票にも何も書かず、バックテストを 1 本も実行せずに、
  どのファイルが・なぜ使えないかを画面に出して終わる（終了コード 1）。1 本ずつの探索・並列の探索・
  再現・事前スクリーニング・単一の実験で同じ。
- 事前登録の検査: カードの棄却ではなく「ツールの失敗」にする。足は 1 本も作らない。
- 準備の照合の後、使う前にファイルが替わったとき: 台帳の「開始」の行を残して、同じ形で止まる。

- 並列の子は、準備の照合をやり直さない（親が済ませている）。
- 「いまの組」の入れ物は、どちらへ移っても 1 組の足しか持たず、読めなかった失敗を覚えない。

採用審査は `test_experiment_review.py`、照合そのものは `test_recorded_file_check.py`、円に直すための
snapshot は `test_experiment_review_conversion.py` が見る。人工データだけを使う。
"""

from __future__ import annotations

import gc
import io
from collections.abc import Callable, Iterator
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.app import composition, parallel_search, screening
from odyssey_fx.app.cli.main import main
from odyssey_fx.app.config.experiment_v2 import ExperimentV2, load_experiment_v2
from odyssey_fx.app.parallel_search import EXECUTION_LOCK_FILE
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.adapters.fs_store import read_experiment_manifest, read_trial_ledger_file
from odyssey_fx.evaluation.application.ports import TrialLedgerContents
from odyssey_fx.evaluation.application.search_stages import PathPart
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_VERSIONS
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.application.snapshot_access import VerifiedPartitionBars
from odyssey_fx.marketdata.domain.errors import PartitionFileDamaged
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from tests.fixtures.evaluation.search_experiments import BASE_EXPERIMENT
from tests.fixtures.mt5 import guard_scenes as scenes
from tests.fixtures.synthetic.bar_reads import no_bar_reads, watched_bar_reads
from tests.fixtures.synthetic.damaged_bars import DAMAGES, MINUTE_DAMAGES, damaging
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.hypothesis_cards.screening import Verification
from tools.ops.research_runner.adapters import LocalEvaluation

_VERSION: Final = Path("runs/experiments") / scenes.SEARCH_EXPERIMENT_ID / "v1"


@dataclass(frozen=True)
class _Scene:
    workspace: scenes.SearchWorkspace
    #: 壊す前に終えた探索の版のディレクトリ（再現が読む）。
    finished: Path

    @property
    def snapshots(self) -> Path:
        return self.workspace.repo / "data/snapshots"

    def minute_file(self, snapshot: str) -> Path:
        """snapshot の 1 分足のファイル。"""
        (path,) = (self.snapshots / snapshot).glob("USDJPY_1m_bid/RESEARCH_HISTORY/bars.parquet")
        return path

    def argv(self, command: str, out: Path) -> list[str]:
        """`command` の引数。空白の後ろは組の実行の仕方。"""
        name, _, mode = command.partition(" ")
        target = {
            "run": ["--experiment", str(self.workspace.experiment)],
            "reproduce": ["--experiment-dir", str(self.finished)],
            "screen": ["--experiment", str(self.workspace.experiment), "--card", "c_test"],
            "single": ["--experiment", str(self.workspace.repo / BASE_EXPERIMENT)],
        }[name]
        return [
            "experiment",
            "run" if name == "single" else name,
            *target,
            "--snapshots",
            str(self.snapshots),
            "--out",
            str(out),
            "--repo-root",
            str(self.workspace.repo),
            *(["--variant-mode", mode] if mode else []),
        ]

    def events(self) -> list[str]:
        contents = read_trial_ledger_file(self.workspace.ledger)
        assert isinstance(contents, TrialLedgerContents), contents
        return [line.entry.event.value for line in contents.lines]


@pytest.fixture(scope="module")
def scene(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Scene]:
    root = tmp_path_factory.mktemp("damaged-bars")
    with scenes.fixed_fingerprints() as patch:
        patch.setattr(parallel_search, "free_memory_bytes", lambda: 1 << 50)
        workspace = scenes.build_search(root, lengths=scenes.PARALLEL_LENGTHS, meets=True)
        scenes.run_command(workspace.run_argv(root / "finished", "parallel"))
        yield _Scene(workspace=workspace, finished=root / "finished" / _VERSION)


@pytest.fixture
def damaged(scene: _Scene) -> Iterator[Callable[[str, str], Path]]:
    """snapshot の 1 分足のファイルを壊す口。テストの終わりに元へ戻す。"""
    scene.workspace.empty_ledger()
    with damaging() as damage:

        def apply(snapshot: str, kind: str) -> Path:
            path = scene.minute_file(snapshot)
            damage(path, kind)
            return path

        yield apply


def _call(argv: list[str]) -> tuple[int, str]:
    err = io.StringIO()
    with redirect_stdout(io.StringIO()), redirect_stderr(err):
        code = main(argv)
    return code, err.getvalue()


def _written(out: Path) -> list[str]:
    """出力の下のファイル（実行中の印のロックを除く）。"""
    return sorted(
        path.relative_to(out).as_posix()
        for path in out.rglob("*")
        if path.is_file() and path.name != EXECUTION_LOCK_FILE
    )


@pytest.mark.parametrize("kind", DAMAGES)
@pytest.mark.parametrize(
    "command", ["run serial", "run parallel", "reproduce serial", "screen", "single"]
)
def test_the_preparation_stops_before_anything_is_written(
    scene: _Scene,
    damaged: Callable[[str, str], Path],
    tmp_path: Path,
    command: str,
    kind: str,
) -> None:
    # 事前スクリーニングと単一の実験は、標準の組の snapshot だけを使う。
    both = command.startswith(("run", "reproduce"))
    path = damaged(scene.workspace.candidate if both else scene.workspace.standard, kind)
    with no_bar_reads():
        code, shown = _call(scene.argv(command, tmp_path / "out"))
    assert code == 1, shown
    reason = "partition file not found" if kind == "missing" else "cannot be used"
    assert f"失敗: the bar file {path} {reason}" in shown or f"失敗: {reason}: {path}" in shown
    assert scene.events() == []
    assert _written(tmp_path / "out") == []


def _loaded(scene: _Scene) -> ExperimentV2:
    return load_experiment_v2(
        scene.workspace.experiment,
        repo_root=scene.workspace.repo,
        registry=INITIAL_CATALOG,
        metric_set_versions=METRIC_SET_VERSIONS,
    )


@pytest.mark.parametrize("kind", [None, *DAMAGES])
def test_the_check_before_registration_blames_the_tool_and_makes_no_bars(
    scene: _Scene, damaged: Callable[[str, str], Path], kind: str | None
) -> None:
    repo = scene.workspace.repo
    verification = Verification(problems=(), trial_count=2, loaded=_loaded(scene))
    evaluation = LocalEvaluation(snapshots=scene.snapshots)
    with no_bar_reads():
        if kind is None:
            assert evaluation.prepare(repo, verification).trial_count == 2
            return
        damaged(scene.workspace.candidate, kind)
        with pytest.raises(ToolFailure, match="snapshot を開けない"):
            evaluation.prepare(repo, verification)


@pytest.mark.parametrize("kind", MINUTE_DAMAGES)
def test_the_run_wiring_of_a_review_stops_at_a_damaged_mark(
    scene: _Scene, damaged: Callable[[str, str], Path], tmp_path: Path, kind: str
) -> None:
    """審査は、この例外を受けて「判定できない」にする（`test_experiment_review.py`。その場面に
    1 分足は無いので、1 分足の印の壊れ方だけをここで見る）。"""
    path = damaged(scene.workspace.candidate, kind)
    with no_bar_reads(), pytest.raises(PartitionFileDamaged) as stopped:
        composition.review_run_wiring(
            manifest=read_experiment_manifest(scene.finished),
            snapshots_root=scene.snapshots,
            repo_root=scene.workspace.repo,
            artifacts_root=tmp_path,
        )
    assert str(path) in str(stopped.value)


def _prepared(scene: _Scene) -> tuple[ExperimentV2, composition._SearchParts]:
    loaded = _loaded(scene)
    return loaded, composition._prepare_search(
        loaded=loaded,
        snapshots_root=scene.snapshots,
        repo_root=scene.workspace.repo,
        registry=INITIAL_CATALOG,
    )


def test_a_stage_child_opens_only_its_own_snapshot_without_checking_it_again(
    scene: _Scene, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded, parts = _prepared(scene)

    def refuse(*args: Any) -> None:
        pytest.fail("並列の子が、足のファイルの照合をやり直した")

    monkeypatch.setattr(ParquetSnapshotStore, "require_recorded_file", refuse)
    task = composition._SearchTask(
        loaded=loaded,
        spec=parts.spec,
        refs=parts.refs,
        snapshots_root=scene.snapshots,
        artifacts_root=tmp_path,
        repo_root=scene.workspace.repo,
        swap_tables_root=tmp_path,
    )
    given = composition._StageInput(
        task=task, prepared=parts.prepared, variant=Variant.CANDIDATE, part=PathPart(selections=())
    )
    with no_bar_reads():
        runner, _ = composition._search_wiring(
            loaded, composition._child_parts(given), tmp_path, tmp_path
        )
        held = runner.current.of(Variant.CANDIDATE)
        assert str(held.inputs.snapshot.snapshot_id) == scene.workspace.candidate
        with pytest.raises(KernelValueError, match="holds the candidate variant only"):
            runner.current.of(Variant.STANDARD)
        assert runner.current.of(Variant.CANDIDATE) is held


def test_the_holder_keeps_one_variant_and_forgets_a_failed_read(
    scene: _Scene, damaged: Callable[[str, str], Path]
) -> None:
    """D67 第4.2節の表: 標準 → 候補（読めない）→ 候補（直した後）→ 標準 → 空。"""
    loaded, parts = _prepared(scene)
    current = composition._CurrentVariant(loaded, parts.inputs, parts.conversion_inputs)
    pair = [scene.workspace.standard, scene.workspace.candidate]
    path = scene.minute_file(scene.workspace.candidate)
    good = path.read_bytes()

    def bars(variant: Variant) -> VerifiedPartitionBars:
        return current.of(variant).inputs.verified_bars("test")

    with watched_bar_reads() as reads:
        assert bars(Variant.STANDARD) is bars(Variant.STANDARD)
        damaged(scene.workspace.candidate, "truncated")
        for _ in range(2):
            with pytest.raises(PartitionFileDamaged, match="ComputeError"):
                bars(Variant.CANDIDATE)
        gc.collect()  # `pytest.raises` が持つ例外の足跡は、読もうとした入力一式を指している。
        path.write_bytes(good)
        assert bars(Variant.CANDIDATE) is bars(Variant.CANDIDATE)
        assert reads.snapshots() == pair
        assert reads.held_before(scene.workspace.candidate) == 0
        assert reads.held > 0
        count = len(reads.reads)
        bars(Variant.STANDARD)
        assert reads.snapshots() == [*pair, scene.workspace.standard]
        assert reads.reads[count][1] == 0
        current.release()
        assert reads.held == 0


#: 準備の後に替わったファイルを、使うときに見つけたときの理由の文の目印。
_LATE: Final = {
    "missing": "partition file not found",
    "truncated": "cannot be used: ComputeError",
    "a flipped mark": "does not match spread",
    "another price": "does not match the digest recorded in the manifest",
}


def _damaged_after_the_check(
    patch: pytest.MonkeyPatch, change: Callable[[], object], module: Any, name: str
) -> None:
    """`module` の `name`（準備の照合）の、最後の 1 回が終わった後に `change` を呼ぶ。"""
    check = getattr(module, name)

    def checked(*args: Any, **kwargs: Any) -> Any:
        found = check(*args, **kwargs)
        change()
        return found

    patch.setattr(module, name, checked)


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        *(("run serial", kind) for kind in _LATE),
        ("run parallel", "truncated"),
        ("run parallel", "another price"),
        ("reproduce serial", "another price"),
    ],
)
def test_a_file_that_changes_after_the_check_stops_the_variant_that_reads_it(
    scene: _Scene,
    damaged: Callable[[str, str], Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    kind: str,
) -> None:
    """候補の組の足だけが使えなくなる。順番でも並列でも、標準の組の計算を終えてから止まる。"""
    candidate = scene.workspace.candidate
    _damaged_after_the_check(
        monkeypatch, lambda: damaged(candidate, kind), composition, "_prepare_search"
    )
    out = tmp_path / "out"
    code, shown = _call(scene.argv(command, out))
    assert code == 1, shown
    assert _LATE[kind] in shown
    assert candidate in shown, "どのデータの版のファイルかが、文から分からない"
    assert scene.events() == ([] if command.startswith("reproduce") else ["STARTED"])
    files = _written(out)
    assert not [name for name in files if name.endswith(("outcome.json", "reproduction.json"))]
    assert [name for name in files if name.endswith("/result.json")]


@pytest.mark.parametrize("kind", _LATE)
def test_a_screening_whose_file_changes_after_the_check_leaves_only_the_started_line(
    scene: _Scene,
    damaged: Callable[[str, str], Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    standard = scene.workspace.standard
    _damaged_after_the_check(
        monkeypatch, lambda: damaged(standard, kind), screening, "require_recorded_files"
    )
    code, shown = _call(scene.argv("screen", tmp_path / "out"))
    assert code == 1, shown
    assert _LATE[kind] in shown and standard in shown
    assert scene.events() == ["STARTED"]
    assert _written(tmp_path / "out") == []
