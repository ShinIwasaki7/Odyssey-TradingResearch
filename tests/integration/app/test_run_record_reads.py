"""run の記録票と結果のファイルを読み直さないこと（D65 §3.2 の 6〜8・§5.5。PR 1）。

T02 の人工の作業場に、人工の幅の表の版を書く第 7 版の形の研究ポリシーを足し、2 試行の探索の実験を
本物のコマンドで実行して比べる（標準と候補でデータの版が違う）。

確かめること:

1. 結末記録の幅の表の印（件数と表の版）が、版の終わりに全部の結果のファイルを読み直す前の算法
   （このファイルに写した `_reference_mark`）と同じ。順番の実行・並列の実行・同じ版の再実行（全部の
   単位を再利用）で同じで、順番と並列は `runs/` 配下の全ファイルのバイト列も同じ。連続口座の検証
   経路の区間の run の件数は入らない（D50 の実装 PR 4 の仮置き 15）。固定の幅の版は印を持たない。
2. 版の終わりに、単位の結果のファイルが壊れていても件数は減らない（前の算法は黙って少なく数えた）。
3. 記録票（`read_manifest`）と結果（`read_result`）を読む回数の上限。単一の実験と、探索の実験の
   単位ごとと、再現。回数が増える変更はここで落ちる。
4. 読んだ記録票を、次の run まで持ち越さないこと。本物の記録票は 1 本ごとに大きく、溜めると再現と
   再実行のメモリが足りなくなる。

T02 の人工データは 2015 年なので、幅の表が覆う期間の検査だけを外す（`_covered`。並列の子にも同じ
差し替えを当てる）。**人工データだけ**: 表の値・スワップの値・価格はすべて作り話で、成績の値は
確かめない。
"""

from __future__ import annotations

import gc
import hashlib
import io
import json
import secrets
import shutil
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.app import composition, parallel_search
from odyssey_fx.app.cli.main import main
from odyssey_fx.backtest.trace.manifest import RunManifest
from odyssey_fx.backtest.trace.result import BacktestResult
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.evaluation.adapters.fs_store import (
    EXPERIMENT_OUTCOME_FILE,
    FileSystemExperimentStore,
    FileSystemResultRepository,
    read_path_records,
    read_unit_records,
)
from odyssey_fx.evaluation.application import search_stages
from odyssey_fx.evaluation.domain import search
from odyssey_fx.evaluation.domain.experiment import SpreadTableMark
from odyssey_fx.evaluation.domain.search import FoldSelection, TrialPhase, TrialRunRecord
from odyssey_fx.evaluation.domain.variant import VARIANTS
from odyssey_fx.marketdata.domain import spread_table
from tests.fixtures.evaluation.research_policies import (
    TEST_COMPARISON_BASIS_V6,
    TEST_SWAP_RESEARCH_PART_DIGEST,
    TEST_SWAP_VERSION_ID,
    append_registry_entry,
    policy_v3_text,
    write_policy,
)
from tests.fixtures.spread_table import write_spread_version
from tests.integration.app.test_policy_v6_swap_entry import _Setup, build_setup
from tests.integration.app.test_spread_table_entry import _search, _single

_POLICY_FIXED: Final = 'spread_offset: "0.02",'
_AXIS: Final = "parameter: lookback, values: [10, 20]"

#: T02 の唯一の取引（2015-01-07）が fold 0 の検証の区間に入る 2 fold の分割。fold 0 の検証の区間と
#: fold 1 の選定の区間が同じなので、同じ試行の 2 つの単位が 1 つの run を共有し、経路の区間の run も
#: 表で幅を付けた約定を持つ。
_SPLIT: Final = (
    "  split:\n"
    '    range: {start: "2015-01-04T22:00:00Z", end: "2015-01-10T22:00:00Z"}\n'
    '    train_length: "2d"\n'
    '    validation_length: "2d"\n'
    "    window: ROLLING\n"
    '    purge: "0s"\n'
    "    partial_fold: AT_START\n"
    "    min_folds: 2"
)


#: 並列の実行の分割。検証の区間が別の fold の選定の区間と同じ版は、並列にしない（D68 第3.2節の 4）。
_PARALLEL_SPLIT: Final = _SPLIT.replace('validation_length: "2d"', 'validation_length: "1d"')


def _covered(monkeypatch: pytest.MonkeyPatch) -> None:
    """幅の表が覆う期間の検査を外す（人工データは 2015 年。表の値も期間も作り話）。"""
    monkeypatch.setattr(spread_table, "_in_research_period", lambda moment: True)


def covered_stage_work(payload: bytes, boundary: Callable[[], None]) -> object:
    """並列の子の本物の仕事を、親と同じ差し替えの下で行う（子は別のプロセスなので当て直す）。"""
    with pytest.MonkeyPatch.context() as patch:
        _covered(patch)
        return composition.search_stage_work(payload, boundary)


#: 経路の区間の run 1 本の記録票を読む回数の上限: run の直後の 1 回と、判断履歴を読む 7 つの処理
#: （経路の資産の系列・局面・経路の取引の集合・経路の日次の収益率・基準との比べの資産と取引・
#: レポートの経路の診断）の 1 回ずつ。
SEGMENT_LIMIT: Final = 8


# --- 作業場と実行 ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Bench:
    setup: _Setup
    root: Path
    table: spread_table.SpreadTableRef
    table_experiment: Path
    fixed_experiment: Path

    @property
    def ledger(self) -> Path:
        return self.setup.repo / "research/trial_ledger.jsonl"

    def run(self, experiment: Path, out: Path, *options: str) -> str:
        """`experiment run` を 1 回通し、画面の文を返す。台帳は同じ `out` の再実行だけ引き継ぐ。"""
        if not out.exists():
            self.ledger.write_bytes(b"")
        argv = ["experiment", "run", "--experiment", str(experiment)]
        argv += ["--snapshots", str(self.setup.snapshots), "--out", str(out)]
        argv += ["--repo-root", str(self.setup.repo), *options]
        shown = io.StringIO()
        with redirect_stdout(shown), redirect_stderr(shown):
            code = main(argv)
        assert code == 0, shown.getvalue()
        return shown.getvalue()


def _directory(out: Path, experiment: Path) -> Path:
    return out / "runs/experiments" / experiment.stem / "v1"


def _outcome(out: Path, experiment: Path) -> dict[str, Any]:
    path = _directory(out, experiment) / EXPERIMENT_OUTCOME_FILE
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def _two_trials(experiment: Path) -> Path:
    """4 試行の格子を 2 試行にする（時間を短くするため）。"""
    text = experiment.read_text(encoding="utf-8")
    assert text.count(_AXIS) == 1
    experiment.write_text(text.replace(_AXIS, "parameter: lookback, values: [10]"), "utf-8")
    return experiment


@pytest.fixture(scope="module")
def bench(tmp_path_factory: pytest.TempPathFactory) -> _Bench:
    return _bench(tmp_path_factory.mktemp("run-record-reads"), _SPLIT)


def _bench(root: Path, split: str) -> _Bench:
    setup = build_setup(root / "workspace")
    table = write_spread_version(setup.repo / "data/spread_tables", default="0.02")
    v6 = (setup.repo / "configs/policies/research/research_policy_v6.yaml").read_text("utf-8")
    comparison = TEST_COMPARISON_BASIS_V6.replace(
        TEST_SWAP_VERSION_ID, setup.ref.version_id
    ).replace(TEST_SWAP_RESEARCH_PART_DIGEST, setup.ref.research_part_digest)
    assert comparison in v6 and comparison.count(_POLICY_FIXED) == 1
    basis = v6.split("  basis:\n", 1)[1].split("\n  comparison_basis:\n", 1)[0]
    written = (
        f'spread_table: {{version_id: "{table.version_id}",'
        f' research_part_digest: "{table.research_part_digest}"}},'
    )
    replace: dict[str, str | None] = {
        "split": split,
        "purpose": "  purpose: STANDARD",
        "basis": "  basis:\n" + basis,
        "comparison_basis": comparison.replace(_POLICY_FIXED, written),
    }
    write_policy(setup.repo, "research_policy", 7, policy_v3_text(version=7, replace=replace))
    append_registry_entry(setup.repo, "research_policy", 7)
    return _Bench(
        setup=setup,
        root=root,
        table=table,
        # 比較の基準の名前にして、両方の組を計算させる（標準の組は条件を満たさない）。
        table_experiment=_two_trials(_search(setup, "baseline_reads_table", table=table)),
        fixed_experiment=_two_trials(_search(setup, "baseline_reads_fixed", policy_version=6)),
    )


def _fix_environment(patch: pytest.MonkeyPatch) -> None:
    """実行ごとの乱数を固定し、空きメモリは足りることにする（`test_search_parallel_variants.py`）。"""
    patch.setattr(secrets, "token_hex", lambda size: "ab" * size)
    patch.setattr(parallel_search, "free_memory_bytes", lambda: 1 << 50)
    _covered(patch)


@pytest.fixture(autouse=True)
def _fixed_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    _fix_environment(monkeypatch)


@pytest.fixture(scope="module")
def serial(bench: _Bench) -> Path:
    """表を使う探索を順番に 1 回実行した成果物。"""
    out = bench.root / "out-table"
    with pytest.MonkeyPatch.context() as patch:
        _fix_environment(patch)
        bench.run(bench.table_experiment, out, "--variant-mode", "serial")
    return out


# --- 読む回数の記録 -------------------------------------------------------------------------------


@dataclass
class _Reads:
    """読んだ回数（run の識別子ごと）。"""

    manifests: Counter[RunId]
    results: Counter[RunId]


@pytest.fixture()
def reads(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Reads]:
    counted = _Reads(manifests=Counter(), results=Counter())
    read_manifest = FileSystemResultRepository.read_manifest
    read_result = FileSystemResultRepository.read_result

    def manifest(self: FileSystemResultRepository, run_id: RunId) -> object:
        counted.manifests[run_id] += 1
        return read_manifest(self, run_id)

    def result(self: FileSystemResultRepository, run_id: RunId) -> object:
        counted.results[run_id] += 1
        return read_result(self, run_id)

    monkeypatch.setattr(FileSystemResultRepository, "read_manifest", manifest)
    monkeypatch.setattr(FileSystemResultRepository, "read_result", result)
    yield counted


# --- 1・2: 幅の表の印 -----------------------------------------------------------------------------


def _reference_mark(
    repository: FileSystemResultRepository, records: Sequence[TrialRunRecord]
) -> SpreadTableMark | None:
    """直す前の算法の写し（D65 の PR 1 より前の `RunExperiment._search_spread_mark`）。"""
    total = 0
    versions: set[str] = set()
    for record in records:
        result = repository.read_result(record.run_id)
        if not isinstance(result, BacktestResult) or result.spread_table_fill_count is None:
            continue
        total += result.spread_table_fill_count
        manifest = repository.read_manifest(record.run_id)
        if isinstance(manifest, RunManifest) and manifest.config.spread_table_ref is not None:
            versions.add(manifest.config.spread_table_ref.version_id)
    if not versions:
        return None
    if len(versions) != 1:
        raise KernelValueError("the unit runs of one version used two spread table versions")
    (version_id,) = versions
    return SpreadTableMark(version_id=version_id, fill_count=total)


def _unit_records(out: Path, experiment: Path) -> list[TrialRunRecord]:
    directory = _directory(out, experiment)
    return [
        record
        for variant in VARIANTS
        for record in read_unit_records(directory, variant)[1].values()
    ]


def _segment_run_ids(out: Path, experiment: Path) -> list[RunId]:
    directory = _directory(out, experiment)
    return [
        end.run_id
        for variant in VARIANTS
        for end in read_path_records(directory, variant)[1].values()
    ]


def _fill_count(repository: FileSystemResultRepository, run_id: RunId) -> int:
    result = repository.read_result(run_id)
    assert isinstance(result, BacktestResult), result
    return result.spread_table_fill_count or 0


def _mark_payload(mark: SpreadTableMark | None) -> Mapping[str, object] | None:
    if mark is None:
        return None
    return {"version_id": mark.version_id, "fill_count": mark.fill_count}


def _tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_the_table_mark_equals_the_sum_over_the_stored_units(bench: _Bench, serial: Path) -> None:
    experiment = bench.table_experiment
    mark = _outcome(serial, experiment)["spread_table"]
    repository = FileSystemResultRepository(root=serial)
    records = _unit_records(serial, experiment)
    assert mark == _mark_payload(_reference_mark(repository, records))
    assert mark["version_id"] == bench.table.version_id
    # 確認の対象が空でない: 1 つの run を共有する 2 つの単位の件数は 2 度数え、足してはいけない
    # 経路の区間の run も件数を持つ。
    sharing = Counter(record.run_id for record in records)
    shared = [run_id for run_id, count in sharing.items() if count == 2]
    assert shared and all(_fill_count(repository, run_id) > 0 for run_id in shared)
    assert mark["fill_count"] > sum(_fill_count(repository, run_id) for run_id in sharing)
    segments = _segment_run_ids(serial, experiment)
    assert segments and all(_fill_count(repository, run_id) > 0 for run_id in segments)


def test_a_parallel_execution_writes_the_same_bytes_and_a_rerun_the_same_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = _bench(tmp_path, _PARALLEL_SPLIT)
    experiment = bench.table_experiment
    out, serial = bench.root / "out-table", bench.root / "out-table-serial"
    bench.run(experiment, out, "--variant-mode", "serial")
    shutil.move(out, serial)
    # 並列: 子から親へ渡した値だけから数え、全ファイルのバイト列が順番と同じ。
    monkeypatch.setattr(composition, "search_stage_work", covered_stage_work)
    shown = bench.run(experiment, out, "--variant-mode", "parallel")
    assert "2 つの子プロセスで並列に実行する" in shown
    assert _tree(out) == _tree(serial)
    # 同じ版の再実行: 全部の単位を再利用し、保存した結果と記録票から取った件数が同じ。
    bench.run(experiment, out, "--variant-mode", "serial")
    assert all(record.run_reused for record in _unit_records(out, experiment))
    mark = _outcome(serial, experiment)["spread_table"]
    assert mark["fill_count"] > 0
    assert _outcome(out, experiment)["spread_table"] == mark


def test_a_result_broken_after_its_run_does_not_make_the_count_smaller(
    bench: _Bench, serial: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """版の終わり（集約表を書く時）に結果のファイルを 1 つ壊す。結末記録は壊さないときと同じ。"""
    experiment = bench.table_experiment
    out = bench.root / "out-broken"
    broken: list[RunId] = []
    write = FileSystemExperimentStore.write_aggregate_tables

    def breaking(self: FileSystemExperimentStore, *args: Any, **kwargs: Any) -> None:
        write(self, *args, **kwargs)
        if broken:
            return
        repository = FileSystemResultRepository(root=out)
        run_id = next(
            record.run_id
            for record in _unit_records(out, experiment)
            if _fill_count(repository, record.run_id) > 0
        )
        (out / "runs" / run_id.hex / "result.json").write_text("{", encoding="utf-8")
        broken.append(run_id)

    monkeypatch.setattr(FileSystemExperimentStore, "write_aggregate_tables", breaking)
    bench.run(experiment, out, "--variant-mode", "serial")
    assert broken
    outcome = _outcome(out, experiment)
    assert outcome == _outcome(serial, experiment)
    # 前の算法は、読めない結果を黙って飛ばして少なく数えた。
    before = _reference_mark(FileSystemResultRepository(root=out), _unit_records(out, experiment))
    assert before is not None and before.fill_count < outcome["spread_table"]["fill_count"]


# --- 3: 読む回数の上限 ----------------------------------------------------------------------------


def test_a_fixed_spread_search_has_no_mark_and_reads_each_unit_within_the_limit(
    bench: _Bench, reads: _Reads
) -> None:
    experiment = bench.fixed_experiment
    out = bench.root / "out-fixed"
    bench.run(experiment, out, "--variant-mode", "serial")
    assert "spread_table" not in _outcome(out, experiment)
    records = _unit_records(out, experiment)
    assert {record.unit.phase for record in records} == set(TrialPhase)
    # 比較の基準の名前なので、両方の組を計算する。
    assert (_directory(out, experiment) / "search/candidate").is_dir()
    units = Counter(record.run_id for record in records)
    for run_id, count in units.items():
        # 1 つの単位が記録票を読むのは、run の直後（か再利用の検査）の 1 回と、選定の区間なら
        # 日次の収益率、検証の区間なら取引の診断の 1 回だけ。
        assert reads.manifests[run_id] <= 2 * count
        # 結果を読むのは、前の単位の run を再利用する単位だけ（版の終わりには読み直さない）。
        assert reads.results[run_id] <= count - 1
    segments = _segment_run_ids(out, experiment)
    assert segments
    for run_id in segments:
        assert reads.manifests[run_id] <= SEGMENT_LIMIT
        assert reads.results[run_id] == 0

    # 同じ版の再実行: 保存の前の検査の 1 回と、単位ごとの上の回数だけ。
    reads.manifests.clear()
    reads.results.clear()
    bench.run(experiment, out, "--variant-mode", "serial")
    assert "spread_table" not in _outcome(out, experiment)
    assert all(record.run_reused for record in _unit_records(out, experiment))
    for run_id, count in units.items():
        assert reads.manifests[run_id] <= 1 + 2 * count
        assert reads.results[run_id] <= 1 + count


def test_a_single_experiment_reads_its_manifest_once_and_the_report_once(
    bench: _Bench, reads: _Reads
) -> None:
    experiment = _single(bench.setup, "reads_single")
    out = bench.root / "out-single"
    bench.run(experiment, out)
    outcome = _outcome(out, experiment)
    assert outcome["status"] == "COMPLETED"
    assert sum(reads.results.values()) == 0
    # 評価（C11）と検査 P4 に渡す 1 回と、レポートの 1 回。
    assert {run_id.hex: count for run_id, count in reads.manifests.items()} == {
        outcome["run_id"]: 2
    }


# --- 4: 記録票を持ち越さない ----------------------------------------------------------------------


def _alive_manifests() -> int:
    """いまメモリにある、読んだ記録票の数。"""
    gc.collect()
    return sum(type(item) is RunManifest for item in gc.get_objects())


def test_a_reproduction_and_a_rerun_keep_no_manifest_of_an_earlier_run(
    bench: _Bench, reads: _Reads, monkeypatch: pytest.MonkeyPatch
) -> None:
    """再現は記録票を 1 本につき 1 回だけ読み、次の run を始める時には 1 つも残っていない。

    選定の区間だけは、日次の収益率の 1 回が加わる。実行する前の全単位の検査も、読んだ記録票を
    次の単位へ持ち越さない。

    選んだ試行を fold ごとに変えて、経路の区間を組ごとに 2 本にする（区間が 1 本だと、前の区間の
    記録票が残っていても見えない）。
    """
    select = search.select_trial

    def alternating(fold_index: int, *rest: Any) -> FoldSelection:
        return replace(select(fold_index, *rest), selected_trial_index=fold_index % 2)

    for module in (search_stages, search):  # 選ぶ側と、選定記録を作り直して確かめる側
        monkeypatch.setattr(module, "select_trial", alternating)
    experiment = bench.table_experiment
    out = bench.root / "out-two-segments"
    bench.run(experiment, out, "--variant-mode", "serial")
    segments = _segment_run_ids(out, experiment)
    assert len(segments) == 2 * len(VARIANTS)

    before = _alive_manifests()
    alive: list[int] = []
    run = composition._SearchRunner.run

    def counted(self: Any, *args: Any) -> BacktestResult:
        alive.append(_alive_manifests() - before)
        return run(self, *args)

    monkeypatch.setattr(composition._SearchRunner, "run", counted)
    reads.manifests.clear()
    reads.results.clear()
    argv = ["experiment", "reproduce", "--experiment-dir", str(_directory(out, experiment))]
    argv += ["--snapshots", str(bench.setup.snapshots), "--out", str(bench.root / "out-again")]
    argv += ["--repo-root", str(bench.setup.repo), "--variant-mode", "serial"]
    shown = io.StringIO()
    with redirect_stdout(shown), redirect_stderr(shown):
        code = main(argv)
    assert code == 0, shown.getvalue()
    assert alive and set(alive) == {0}
    records = _unit_records(out, experiment)
    trains = sum(record.unit.phase is TrialPhase.TRAIN for record in records)
    assert sum(reads.manifests.values()) <= len(records) + len(segments) + trains
    assert not reads.results

    # 同じ版の再実行の、実行する前の全単位の検査: 前の単位の記録票は、次を読む時には無い。
    read_manifest = FileSystemResultRepository.read_manifest
    held: list[int] = []

    def watched(self: FileSystemResultRepository, run_id: RunId) -> object:
        held.append(_alive_manifests() - before)
        return read_manifest(self, run_id)

    monkeypatch.setattr(FileSystemResultRepository, "read_manifest", watched)
    bench.run(experiment, out, "--variant-mode", "serial")
    checked = len({record.run_id for record in records})
    assert set(held[:checked]) == {0}
