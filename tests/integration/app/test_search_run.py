"""探索の実験の実行と記録（D09 §4.1・§10.3〜§10.8・§10.12・§11。段階5 実装 PR 4）。

T02 の人工データを受け入れて承認した作業場（`tests/fixtures/acceptance/t02_workspace.py`）に、
テスト用の研究ポリシー版 3（2 fold。テスト用であり研究ポリシーではない）・空の試行台帳
（`research/trial_ledger.jsonl`）・探索の実験設定（検証戦略 B の2軸 × 2値。4 試行とも
コンパイルが通る）を置き、`odyssey-fx experiment run` を同じプロセスで呼ぶ。

確かめること（D08 §7.4 の行の番号を括弧に書いた）:

- 2 × 2 × 2 fold を最後まで通し、全単位の開始記録と試行記録・選定記録・集約表・結末記録・台帳の
  2行（開始と結末）がそろう。記録票は保存して読み戻せる（PR 2 の完了条件9）。
- 書く順序: 台帳の開始の行 → 束縛の記録 → 最初の単位の開始記録（#22）、選定記録 → 検証区間の
  単位の開始記録（#4）、結末記録 → 台帳の結末の行（#15）。
- 途中で止まると、記録票・束縛の記録・開始記録と台帳の開始の行だけが残る（#15・#23 の d）。
- 同じ版の再実行は前回の記録を退避し、実行番号 2 の開始と結末の行を足す。
- 台帳の読込検査 L0〜L11 のどれかに当たる・ロックがあると run を1つも始めずに終了コード 1。
- 研究ポリシーの版の登録簿が読めなければ終了コード 2（Q37。読込の照合で止まる）。
- 数え直し待ち（Q39）: 数え直し待ちの版の再実行だけが通り、ほかの版は止まる（#27〜#29）。
- 候補なしの fold の後も次の fold を実行する（#6）。事後検査が合格でない単位は候補から外れ、
  実験は `FAILED_POST_RUN_CHECK`（#7）。`experiment run` は封印期間の許可判定を呼ばない（#8）。
- 結末の行の前に自分の開始の行が台帳から消えていれば、結末の行を書かずに終了コード 1（#24）。
- 保存済みの評価の再利用（D09 §17.7.4 の2・3、§13 の22）: 指標は保存済みの `METRICS` 表から読み、
  評価をやり直さない。読めなければ記録票の保存の前に拒否（終了コード 5）、実行中に読めなく
  なれば中断（終了コード 1）。

最後まで通す実行は1回だけ行って複数のテストで確かめる（`full`）。ほかのテストは、その実行が
作った run と評価の成果物（`runs/<run_id>/`）を成果物の基点へ写してから実行する（同じ設定の
単位は既存の成果物を再利用する。D07 §19.6）。実験の記録・台帳はテストごとに別である。
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from odyssey_fx.app import composition
from odyssey_fx.app.cli.main import main
from odyssey_fx.app.config.trial_ledger_store import TRIAL_LEDGER_STORE_PATH
from odyssey_fx.app.parallel_search import EXECUTION_LOCK_FILE
from odyssey_fx.common.canonical import digest, encode
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId, RunId
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.evaluation.adapters.fs_store import (
    TRIAL_LEDGER_LOCK_PATH,
    FileSystemExperimentStore,
    FileSystemResultRepository,
    parse_trial_ledger_bytes,
    read_experiment_manifest,
    read_experiment_outcome,
    read_ledger_binding,
    read_path_records,
    read_selections,
    read_trial_ledger_file,
    read_unit_records,
    unit_name,
)
from odyssey_fx.evaluation.application import search_execution
from odyssey_fx.evaluation.application.evaluate_run import EvaluateRun
from odyssey_fx.evaluation.application.manifest import RunEvaluationId
from odyssey_fx.evaluation.application.ports import EvaluationReadFailure, TrialLedgerContents
from odyssey_fx.evaluation.domain import research_policy
from odyssey_fx.evaluation.domain.experiment import ExperimentStatus
from odyssey_fx.evaluation.domain.research_policy import PolicyCheck
from odyssey_fx.evaluation.domain.search import (
    CandidateStatus,
    TrialLedgerEvent,
    TrialLedgerLine,
    TrialPhase,
    TrialUnitKey,
)
from odyssey_fx.evaluation.domain.status import CheckOutcome
from odyssey_fx.evaluation.domain.variant import VARIANTS, Paired, Variant
from tests.fixtures.acceptance.t02_workspace import (
    T02Workspace,
    build_workspace,
    install_candidate,
)
from tests.fixtures.evaluation import fake_s3
from tests.fixtures.evaluation.research_policies import (
    append_registry_entry,
    policy_v3_text,
    write_policy,
)
from tests.fixtures.evaluation.search_experiments import (
    TWO_FOLD_SPLIT,
    install_policy_v3,
    write_search_experiment,
)
from tests.fixtures.evaluation.trial_ledger import chain, finished, started, write_ledger

#: 4 試行ともコンパイルが通る2軸（15分足 EMA の期間 × 損切りの安値の本数）。
AXES = (
    "    - {instance: m15_ema, parameter: period, values: [10, 20]}\n"
    "    - {instance: stop_level, parameter: lookback, values: [10, 20]}"
)
#: 足切りを通る試行が無い評価基準（候補なしの fold を作る。テスト用）。
_NO_CANDIDATE = (
    "  selection:\n    metric: NET_RETURN_RATE\n    direction: MAXIMIZE\n"
    '    eligibility:\n      - {metric: NET_RETURN_RATE, comparator: GT, threshold: "1000"}'
)


@pytest.fixture(scope="module")
def workspace(tmp_path_factory: pytest.TempPathFactory) -> T02Workspace:
    """テスト用の研究ポリシー版 3（2 fold。両組が条件をすべて満たす）・版 4（試行数の上限 3）・版 5
    （足切りを通らない）。"""
    root = tmp_path_factory.mktemp("t02-search-run")
    built = build_workspace(root)
    # 探索の実験は標準・候補の両組の snapshot を書く（2026-10-21 改訂。D13-15 (a)）。
    install_candidate(built, root / "candidate")
    install_policy_v3(built.repo, meets=True)
    install_policy_v3(built.repo, version=4, trials=3)
    text = policy_v3_text(version=5, replace={"split": TWO_FOLD_SPLIT, "selection": _NO_CANDIDATE})
    write_policy(built.repo, "research_policy", 5, text)
    append_registry_entry(built.repo, "research_policy", 5)
    return built


def _reset_ledger(workspace: T02Workspace) -> Path:
    ledger = workspace.repo / "research" / "trial_ledger.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_bytes(b"")
    (workspace.repo / TRIAL_LEDGER_LOCK_PATH).unlink(missing_ok=True)
    return ledger


@pytest.fixture(autouse=True)
def empty_ledger(workspace: T02Workspace) -> Iterator[Path]:
    """各テストは空の台帳（版管理で置かれた空のファイルと同じ）から始める。"""
    ledger = _reset_ledger(workspace)
    yield ledger
    (workspace.repo / TRIAL_LEDGER_LOCK_PATH).unlink(missing_ok=True)


def _experiment(workspace: T02Workspace, name: str, **kwargs: Any) -> Path:
    return write_search_experiment(
        workspace.repo, f"{name}.yaml", experiment_id=name, axes=AXES, **kwargs
    )


def _run(workspace: T02Workspace, out: Path, experiment: Path) -> tuple[int, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = main(
            [
                "experiment",
                "run",
                "--experiment",
                str(experiment),
                "--snapshots",
                str(workspace.repo / "data/snapshots"),
                "--out",
                str(out),
                "--repo-root",
                str(workspace.repo),
            ]
        )
    return code, stdout.getvalue() + stderr.getvalue()


def _version(out: Path, name: str, version: int = 1) -> Path:
    return out / "runs" / "experiments" / name / f"v{version}"


def _ledger(workspace: T02Workspace) -> tuple[TrialLedgerLine, ...]:
    contents = read_trial_ledger_file(workspace.repo / "research" / "trial_ledger.jsonl")
    assert isinstance(contents, TrialLedgerContents), contents
    return contents.lines


def _unit(
    fold: int, phase: TrialPhase, trial: int, variant: Variant = Variant.STANDARD
) -> TrialUnitKey:
    return TrialUnitKey(variant=variant, fold_index=fold, phase=phase, trial_index=trial)


# --- 最後まで通す（2 × 2 × 2 fold）-------------------------------------------------------


class _RecordingStore(FileSystemExperimentStore):
    """書き込みの順序を記録する（D09 §7.5・§10.12.3 の2・§10.7 の終端の書き込みの順序）。"""

    calls: list[str] = []

    def append_trial_ledger(self, line: Any) -> Any:
        type(self).calls.append(f"ledger {line.entry.event.value}")
        return super().append_trial_ledger(line)

    def write_ledger_binding(self, binding: Any) -> None:
        type(self).calls.append("binding")
        super().write_ledger_binding(binding)

    def write_trial_start(self, record: Any) -> None:
        type(self).calls.append(f"start {record.unit.variant.value} {unit_name(record.unit)}")
        super().write_trial_start(record)

    def write_selection(self, variant: Any, selection: Any) -> None:
        type(self).calls.append(f"selection {variant.value} {selection.fold_index}")
        super().write_selection(variant, selection)

    def write_path_segment_start(self, record: Any) -> None:
        type(self).calls.append(f"path {record.key.variant.value} {record.key.segment_index}")
        super().write_path_segment_start(record)

    def write_aggregate_tables(self, *args: Any) -> None:
        type(self).calls.append(f"tables {args[1].value}")
        super().write_aggregate_tables(*args)

    def write_outcome(self, outcome: Any) -> None:
        type(self).calls.append("outcome")
        super().write_outcome(outcome)


@dataclass(frozen=True)
class _Full:
    out: Path
    code: int
    output: str
    calls: tuple[str, ...]
    lines: tuple[TrialLedgerLine, ...]


@pytest.fixture(scope="module")
def full(workspace: T02Workspace, tmp_path_factory: pytest.TempPathFactory) -> _Full:
    """2 × 2 × 2 fold を何も無い基点で最後まで通した1回の実行（書き込みの順序も記録する）。"""
    _reset_ledger(workspace)
    out = tmp_path_factory.mktemp("full-out")
    _RecordingStore.calls = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(composition, "FileSystemExperimentStore", _RecordingStore)
        code, output = _run(workspace, out, _experiment(workspace, "full"))
    return _Full(
        out=out,
        code=code,
        output=output,
        calls=tuple(_RecordingStore.calls),
        lines=_ledger(workspace),
    )


def _seeded(full: _Full, tmp_path: Path) -> Path:
    """`full` が作った run と評価の成果物だけを写した成果物の基点（実験の記録は写さない）。"""
    out = tmp_path / "out"
    (out / "runs").mkdir(parents=True)
    for entry in (full.out / "runs").iterdir():
        if entry.name != "experiments":
            shutil.copytree(entry, out / "runs" / entry.name)
    return out


def test_a_full_search_records_every_unit_selection_table_outcome_and_two_ledger_lines(
    full: _Full,
) -> None:
    assert full.code == 0, full.output
    directory = _version(full.out, "full")

    manifest = read_experiment_manifest(directory)
    assert manifest.is_search and len(manifest.trials) == 4
    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.status is ExperimentStatus.COMPLETED
    assert outcome.expected_run_id is None and outcome.run_id is None
    assert [item.check for item in outcome.outcome_checks] == [
        PolicyCheck.PREREGISTRATION_UNCHANGED
    ]
    search = outcome.search
    assert search is not None and search.ledger_execution == 1

    # 1 回の実行で標準・候補の両組を評価し、記録は組ごとの保存先 `search/<組>/` に置く
    # （2026-10-21 改訂。D13-15 (a)、実装 PR の仮置き 47）。
    run_ids: dict[Variant, set[RunId]] = {}
    for variant in VARIANTS:
        starts, runs = read_unit_records(directory, variant)
        selections = read_selections(directory, variant)
        assert sorted(selections) == [0, 1]
        expected_units = {
            _unit(fold, TrialPhase.TRAIN, trial, variant) for fold in (0, 1) for trial in range(4)
        }
        for fold, selection in selections.items():
            assert selection.selected_trial_index is not None
            expected_units.add(
                _unit(fold, TrialPhase.VALIDATION, selection.selected_trial_index, variant)
            )
        assert set(starts) == set(runs) == expected_units
        result = dict(search.variants.items())[variant]
        assert sum(count for _, count in result.trial_counts) == len(expected_units)
        assert result.selections == tuple(selections[fold] for fold in (0, 1))
        for record in runs.values():
            assert [check.outcome for check in record.outcome_checks] == [CheckOutcome.PASSED] * 2

        # fold 0 の検証区間と fold 1 の選定区間は同じ区間なので、fold 0 で選んだ試行の2単位は
        # 1つの run を共有し、後の単位は前の単位の成果物を再利用する（D09 §6.2・§10.5）。
        chosen = selections[0].selected_trial_index
        assert chosen is not None
        shared = runs[_unit(1, TrialPhase.TRAIN, chosen, variant)]
        assert shared.run_id == runs[_unit(0, TrialPhase.VALIDATION, chosen, variant)].run_id
        assert shared.run_reused
        run_ids[variant] = {record.run_id for record in runs.values()}

        units = pl.read_parquet(directory / "search" / variant.value / "trial_units.parquet")
        assert units.height == len(expected_units)
        assert units.columns[:3] == ["fold_index", "phase", "trial_index"]
        assert units.schema["run_reused"] == pl.Boolean()
        assert set(units.get_column("status").to_list()) == {"COMPLETED"}
        metrics = pl.read_parquet(directory / "search" / variant.value / "trial_metrics.parquet")
        assert metrics.columns[:4] == ["fold_index", "phase", "trial_index", "metric_id"]
        assert (
            not metrics.select(["fold_index", "phase", "trial_index", "metric_id"])
            .is_duplicated()
            .any()
        )

        # 連続口座の検証経路: 区間ごとに開始記録と終端の記録がそろう（D13 §4.7）。
        segment_starts, segment_ends = read_path_records(directory, variant)
        assert segment_starts and set(segment_starts) == set(segment_ends)
        assert result.path.end.value == "COMPLETED"
        for index, end in segment_ends.items():
            assert end.run_id == segment_starts[index].expected_run_id
            assert [check.outcome for check in end.outcome_checks] == [CheckOutcome.PASSED] * 2
            # 区間の run は終わり方（全決済）が違うので独立口座の run と成果物を共有しない。
            assert end.run_id not in run_ids[variant]
    # 組が違えば snapshot が違うので run を共有しない（D09 §6.2 の (3)）。
    assert not run_ids[Variant.STANDARD] & run_ids[Variant.CANDIDATE]

    lines = full.lines
    assert [line.entry.event for line in lines] == [
        TrialLedgerEvent.STARTED,
        TrialLedgerEvent.FINISHED,
    ]
    assert lines[1].entry.verdict is search.verdict
    assert lines[1].entry.status is ExperimentStatus.COMPLETED
    results = lines[1].entry.results
    assert results is not None
    for variant, item in results.variants.items():
        assert item.verdict is dict(search.variants.items())[variant].verdict
    binding = read_ledger_binding(directory)
    assert binding is not None
    assert (binding.execution, binding.started_line_digest) == (1, lines[0].digest)
    assert lines[0].entry.search_plan_digest == digest(manifest.search_plan)
    assert lines[0].entry.trial_count == 4
    # 終端の書き込みの (4): 探索の実験のレポートを最後に書く（D09 §10.7。段階5 実装 PR 5）。
    assert (directory / "report.md").is_file()
    assert "レポート: " in full.output


def test_4_22_the_records_are_written_in_the_designed_order(full: _Full) -> None:
    """台帳の開始の行 → 束縛の記録 → 最初の開始記録（#22）。各 fold の選定記録は検証区間の単位の
    開始記録より前（#4）。組の順は標準 → 候補で、組の中は全 fold の後にその組の経路の区間（D09
    §5.4 の 2026-10-21 改訂。改訂 PR の仮置き 35 (a)）。集約表（組ごと）→ 結末記録 → 台帳の結末の
    行（D09 §10.7）。"""
    calls = list(full.calls)
    assert calls[:3] == ["ledger STARTED", "binding", "start standard f0_TRAIN_t0"]
    for variant in ("standard", "candidate"):
        for fold in (0, 1):
            validation = next(
                c for c in calls if c.startswith(f"start {variant} f{fold}_VALIDATION")
            )
            assert calls.index(f"selection {variant} {fold}") < calls.index(validation)
            assert all(
                calls.index(f"start {variant} f{fold}_TRAIN_t{trial}")
                < calls.index(f"selection {variant} {fold}")
                for trial in range(4)
            )

    def positions(prefix: str) -> list[int]:
        return [index for index, call in enumerate(calls) if call.startswith(prefix)]

    assert max(positions("start standard")) < min(positions("path standard"))
    assert max(positions("path standard")) < min(positions("start candidate"))
    assert max(positions("start candidate")) < min(positions("path candidate"))
    assert calls[-4:] == ["tables standard", "tables candidate", "outcome", "ledger FINISHED"]


def test_15_23_an_interrupted_search_leaves_the_start_records_and_the_started_line_only(
    workspace: T02Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """途中で止まった実行（§10.12.4 の d）: 記録票・束縛の記録・開始記録と台帳の開始の行だけ。"""

    def stop(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the process stopped")

    monkeypatch.setattr(composition, "_run_use_case", stop)
    with pytest.raises(RuntimeError, match="the process stopped"):
        _run(workspace, tmp_path, _experiment(workspace, "stopped"))
    directory = _version(tmp_path, "stopped")
    assert (directory / "experiment_manifest.json").is_file()
    assert read_experiment_outcome(directory) is None
    starts, runs = read_unit_records(directory, Variant.STANDARD)
    assert list(starts) == [_unit(0, TrialPhase.TRAIN, 0)] and runs == {}
    assert read_unit_records(directory, Variant.CANDIDATE) == ({}, {})
    assert read_selections(directory, Variant.STANDARD) == {}
    assert read_ledger_binding(directory) is not None
    assert [line.entry.event for line in _ledger(workspace)] == [TrialLedgerEvent.STARTED]


def test_the_same_version_rerun_retreats_the_records_and_counts_execution_2(
    workspace: T02Workspace, tmp_path: Path, full: _Full
) -> None:
    out = _seeded(full, tmp_path)
    experiment = _experiment(workspace, "again")
    assert _run(workspace, out, experiment)[0] == 0
    code, output = _run(workspace, out, experiment)
    assert code == 0, output
    directory = _version(out, "again")
    assert (directory / "experiment_outcome.1.json").is_file()
    assert (directory / "search.1" / "ledger_execution.json").is_file()
    assert not (directory / "retreat_in_progress.json").exists()
    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.search is not None
    assert outcome.search.ledger_execution == 2
    for variant in VARIANTS:
        _, runs = read_unit_records(directory, variant)
        assert all(record.run_reused for record in runs.values())
        # 同じ版を同じコードで再実行すると、経路の区間の run も前回と同じ RunId で再利用する
        # （D13 §4.7 の 3。仮置き 26）。
        _, ends = read_path_records(directory, variant)
        assert ends and all(end.run_reused for end in ends.values())
    lines = _ledger(workspace)
    assert [(line.entry.execution, line.entry.event) for line in lines] == [
        (1, TrialLedgerEvent.STARTED),
        (1, TrialLedgerEvent.FINISHED),
        (2, TrialLedgerEvent.STARTED),
        (2, TrialLedgerEvent.FINISHED),
    ]
    assert lines[0].entry.execution_nonce != lines[2].entry.execution_nonce


def test_r2_29_a_pending_final_validation_refuses_a_rerun_of_the_same_version(
    workspace: T02Workspace, tmp_path: Path, full: _Full
) -> None:
    """同じ版の最終検証の申請が状態 B・C の間は `experiment run` を記録票の保存の前に拒否する
    （終了コード 5、`FINAL_VALIDATION_PENDING`。D09 仮置き R2-29 の (1)・R4b-9）。"""
    out = _seeded(full, tmp_path)
    experiment = _experiment(workspace, "pending")
    assert _run(workspace, out, experiment)[0] == 0
    directory = _version(out, "pending")
    manifest = (directory / "experiment_manifest.json").read_bytes()
    final = directory / "final" / "1"
    final.mkdir(parents=True)
    (final / "final.lock").write_text("running\n")  # 状態 B（人工）
    code, output = _run(workspace, out, experiment)
    assert code == 5 and "FINAL_VALIDATION_PENDING" in output, output
    (final / "final.lock").unlink()
    (workspace.repo / "research" / "final_validations.jsonl").write_bytes(b"")
    (final / "permit.json").write_text('{"permit_id": "' + "a" * 32 + '"}')  # 状態 C（人工）
    code, output = _run(workspace, out, experiment)
    assert code == 5 and "state C" in output, output
    assert (directory / "experiment_manifest.json").read_bytes() == manifest
    assert not (directory / "experiment_outcome.1.json").exists()  # 退避していない
    assert len(_ledger(workspace)) == 2  # 台帳に書いていない
    shutil.rmtree(directory / "final")
    assert _run(workspace, out, experiment)[0] == 0  # 終われば再実行できる


def test_a_search_rejected_by_the_pre_run_checks_writes_nothing_to_the_ledger(
    workspace: T02Workspace, tmp_path: Path
) -> None:
    """事前検査（P7）で止まった実験は台帳に書かず、探索の記録 `search/` も作らない（§10.10）。"""
    code, output = _run(workspace, tmp_path, _experiment(workspace, "p7", policy_version=4))
    assert code == 3, output
    directory = _version(tmp_path, "p7")
    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.status is ExperimentStatus.REJECTED_BY_POLICY
    assert outcome.search is None
    assert outcome.failed_checks == (PolicyCheck.TRIAL_COUNT_WITHIN_LIMIT,)
    assert not (directory / "search").exists()
    assert _ledger(workspace) == ()


# --- 台帳が読めない・追記できない（D09 §10.12.2・§10.12.4 の a〜c）------------------------


def _corrupt(path: Path) -> None:
    write_ledger(path.parent.parent, [b"not json\n"])


def _broken_chain(path: Path) -> None:
    write_ledger(
        path.parent.parent, [*chain([started("x")]), *chain([started("y")], prev=digest("z"))]
    )


def _gap(path: Path) -> None:
    write_ledger(path.parent.parent, chain([started("x", 2)]))


def _orphan(path: Path) -> None:
    write_ledger(path.parent.parent, chain([finished(started("x"))]))


def _missing(path: Path) -> None:
    path.unlink()


def _locked(path: Path) -> None:
    (path.parent / "trial_ledger.lock").write_text("held\n", encoding="utf-8")


_DEFECTS = {
    "L0_missing": (_missing, "FILE_MISSING"),
    "L2_corrupt": (_corrupt, "LINE_CORRUPT"),
    "L3_chain": (_broken_chain, "CHAIN_BROKEN"),
    "L7_gap": (_gap, "EXECUTION_GAP"),
    "L8_orphan": (_orphan, "ORPHAN_FINISHED"),
    "locked": (_locked, "LOCKED"),
}


@pytest.mark.parametrize("case", sorted(_DEFECTS))
def test_a_ledger_that_cannot_be_read_or_appended_stops_before_any_run(
    workspace: T02Workspace, tmp_path: Path, empty_ledger: Path, case: str
) -> None:
    """台帳の読込検査に当たる・ロックがあると、run を1つも始めずに終了コード 1（開始の行を
    書けなければ run しない。D09 §10.7・§10.12.4 の a〜c）。記録票は残り、結末記録は無い。"""
    damage, kind = _DEFECTS[case]
    damage(empty_ledger)
    code, output = _run(workspace, tmp_path, _experiment(workspace, f"ledger_{case.lower()}"))
    assert code == 1, output
    assert kind in output
    directory = _version(tmp_path, f"ledger_{case.lower()}")
    assert (directory / "experiment_manifest.json").is_file()
    assert read_experiment_outcome(directory) is None
    assert not (directory / "search").exists()
    run_dirs = [p for p in (tmp_path / "runs").iterdir() if p.name != "experiments"]
    assert run_dirs == []


def test_l11_a_discarded_execution_stops_other_experiments_until_it_is_re_run(
    workspace: T02Workspace, tmp_path: Path, empty_ledger: Path, full: _Full
) -> None:
    """数え直し待ち（Q38・Q39。#27〜#29）。

    実験 A を実行した後に台帳を空へ戻す（合流の衝突を片方の側だけ残して解消した状態）と、A の
    束縛の記録が台帳と合わず A は数え直し待ちになる。ほかの実験 B は採番の読込で止まり（終了
    コード 1）、A の再実行は通る。再実行が退避の後・開始の行の前で止まっても（ロック）A は
    数え直し待ちのまま。A を数え直すと B が実行できる。
    """
    tmp_path = _seeded(full, tmp_path)
    a = _experiment(workspace, "pending_a")
    b = _experiment(workspace, "pending_b")
    assert _run(workspace, tmp_path, a)[0] == 0
    empty_ledger.write_bytes(b"")

    code, output = _run(workspace, tmp_path, b)
    assert code == 1 and "UNMATCHED_BINDING" in output, output
    assert "runs/experiments/pending_a/v1/search/ledger_execution.json" in output

    lock = workspace.repo / TRIAL_LEDGER_LOCK_PATH
    lock.write_text("held\n", encoding="utf-8")
    code, output = _run(workspace, tmp_path, a)
    assert code == 1 and "LOCKED" in output, output
    assert (_version(tmp_path, "pending_a") / "search.1" / "ledger_execution.json").is_file()
    lock.unlink()
    assert _run(workspace, tmp_path, b)[0] == 1  # 退避されただけでは解けない

    code, output = _run(workspace, tmp_path, a)
    assert code == 0, output
    code, output = _run(workspace, tmp_path, b)
    assert code == 0, output
    executions = [(line.entry.experiment_name, line.entry.execution) for line in _ledger(workspace)]
    assert executions == [("pending_a", 1), ("pending_a", 1), ("pending_b", 1), ("pending_b", 1)]


def test_24_the_finished_line_is_not_written_when_the_started_line_is_gone(
    workspace: T02Workspace,
    tmp_path: Path,
    empty_ledger: Path,
    monkeypatch: pytest.MonkeyPatch,
    full: _Full,
) -> None:
    """結末記録を書いた後、台帳から自分の開始の行が消えていれば、結末の行を書かずに終了コード 1
    （後から足さない。D09 §10.12.3 の3・§10.12.4 の e）。"""

    class _Reverting(FileSystemExperimentStore):
        def write_outcome(self, outcome: Any) -> None:
            super().write_outcome(outcome)
            empty_ledger.write_bytes(b"")  # 人間が台帳を履歴の版へ戻した

    monkeypatch.setattr(composition, "FileSystemExperimentStore", _Reverting)
    out = _seeded(full, tmp_path)
    code, output = _run(workspace, out, _experiment(workspace, "reverted"))
    assert code == 1, output
    assert "FINISHED" in output
    assert read_experiment_outcome(_version(out, "reverted")) is not None
    assert _ledger(workspace) == ()


# --- 途中停止の位置と回復（D09 §10.12.4 の c・e・f、#23・#27・#28）--------------------------


def _executions(workspace: T02Workspace) -> list[tuple[int, TrialLedgerEvent]]:
    return [(line.entry.execution, line.entry.event) for line in _ledger(workspace)]


def test_23_c_a_binding_that_cannot_be_written_stops_before_any_run_and_counts_the_execution(
    workspace: T02Workspace, tmp_path: Path, full: _Full, monkeypatch: pytest.MonkeyPatch
) -> None:
    """位置 c: 開始の行の後、束縛の記録を書けずに止まる。run は1つも始まらず（開始記録なし）、
    終了コード 1。開始の行は数えられたままで、同じ版の再実行は実行番号 2 になる。"""

    class _NoBinding(FileSystemExperimentStore):
        def write_ledger_binding(self, binding: Any) -> None:
            raise KernelValueError("the binding record could not be written")

    out = _seeded(full, tmp_path)
    experiment = _experiment(workspace, "stop_c")
    with monkeypatch.context() as patch:
        patch.setattr(composition, "FileSystemExperimentStore", _NoBinding)
        code, output = _run(workspace, out, experiment)
    assert code == 1, output
    directory = _version(out, "stop_c")
    for variant in VARIANTS:
        starts, runs = read_unit_records(directory, variant)
        assert starts == {} and runs == {}
    assert read_experiment_outcome(directory) is None
    assert _executions(workspace) == [(1, TrialLedgerEvent.STARTED)]

    code, output = _run(workspace, out, experiment)
    assert code == 0, output
    assert _executions(workspace) == [
        (1, TrialLedgerEvent.STARTED),
        (2, TrialLedgerEvent.STARTED),
        (2, TrialLedgerEvent.FINISHED),
    ]


def test_23_e_a_stop_after_the_outcome_is_recounted_by_a_rerun(
    workspace: T02Workspace, tmp_path: Path, full: _Full, monkeypatch: pytest.MonkeyPatch
) -> None:
    """位置 e: 結末記録の後・結末の行の前で止まる。結末の行は後から足さず、同じ版の再実行が
    実行番号 + 1 の開始と結末の行をそろえる。"""

    class _StopAfterOutcome(FileSystemExperimentStore):
        def write_outcome(self, outcome: Any) -> None:
            super().write_outcome(outcome)
            raise RuntimeError("the process stopped after the outcome")

    out = _seeded(full, tmp_path)
    experiment = _experiment(workspace, "stop_e")
    with monkeypatch.context() as patch:
        patch.setattr(composition, "FileSystemExperimentStore", _StopAfterOutcome)
        with pytest.raises(RuntimeError, match="after the outcome"):
            _run(workspace, out, experiment)
    assert read_experiment_outcome(_version(out, "stop_e")) is not None
    assert _executions(workspace) == [(1, TrialLedgerEvent.STARTED)]

    code, output = _run(workspace, out, experiment)
    assert code == 0, output
    assert (_version(out, "stop_e") / "experiment_outcome.1.json").is_file()
    assert _executions(workspace) == [
        (1, TrialLedgerEvent.STARTED),
        (2, TrialLedgerEvent.STARTED),
        (2, TrialLedgerEvent.FINISHED),
    ]


def test_23_f_a_torn_finished_line_is_cut_and_a_rerun_counts_the_next_execution(
    workspace: T02Workspace,
    tmp_path: Path,
    full: _Full,
    empty_ledger: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """位置 f: 結末の行の書きかけで止まる。次の読込は書きかけを無視し、次の追記がそれを切り詰める。
    同じ版の再実行は実行番号 2 の開始と結末の行をそろえる（1 の結末の行は足されない）。"""

    class _TornFinish(FileSystemExperimentStore):
        def append_trial_ledger(self, line: Any) -> Any:
            if line.entry.event is TrialLedgerEvent.FINISHED:
                with empty_ledger.open("ab") as stream:
                    stream.write(b'{"entry": {"event": "FINI')
                raise RuntimeError("the process stopped while appending the finished line")
            return super().append_trial_ledger(line)

    out = _seeded(full, tmp_path)
    experiment = _experiment(workspace, "stop_f")
    with monkeypatch.context() as patch:
        patch.setattr(composition, "FileSystemExperimentStore", _TornFinish)
        with pytest.raises(RuntimeError, match="finished line"):
            _run(workspace, out, experiment)
    contents = read_trial_ledger_file(empty_ledger)
    assert isinstance(contents, TrialLedgerContents) and contents.torn_tail
    assert _executions(workspace) == [(1, TrialLedgerEvent.STARTED)]

    code, output = _run(workspace, out, experiment)
    assert code == 0, output
    assert _executions(workspace) == [
        (1, TrialLedgerEvent.STARTED),
        (2, TrialLedgerEvent.STARTED),
        (2, TrialLedgerEvent.FINISHED),
    ]
    assert empty_ledger.read_bytes().endswith(b"\n")


def test_27_a_running_execution_finishes_while_another_version_waits_for_a_recount(
    workspace: T02Workspace,
    tmp_path: Path,
    full: _Full,
    empty_ledger: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#27: 数え直し待ちの版が実行の途中で現れても、すでに始まった実行の結末の行の追記は通る
    （逆照合 L11 は採番の読込にだけ掛かる）。その後、ほかの版は止まる。"""
    out = _seeded(full, tmp_path)
    assert _run(workspace, out, _experiment(workspace, "late_a"))[0] == 0
    aside = tmp_path / "aside"
    shutil.move(_version(out, "late_a"), aside)
    empty_ledger.write_bytes(b"")

    class _PendingAppears(FileSystemExperimentStore):
        def write_ledger_binding(self, binding: Any) -> None:
            super().write_ledger_binding(binding)
            if not _version(out, "late_a").exists():
                shutil.move(aside, _version(out, "late_a"))

    with monkeypatch.context() as patch:
        patch.setattr(composition, "FileSystemExperimentStore", _PendingAppears)
        code, output = _run(workspace, out, _experiment(workspace, "late_c"))
    assert code == 0, output
    assert [(line.entry.experiment_name, line.entry.event) for line in _ledger(workspace)] == [
        ("late_c", TrialLedgerEvent.STARTED),
        ("late_c", TrialLedgerEvent.FINISHED),
    ]
    code, output = _run(workspace, out, _experiment(workspace, "late_b"))
    assert code == 1 and "UNMATCHED_BINDING" in output, output


def test_28_a_rerun_stopped_after_the_retreat_by_an_exception_stays_pending(
    workspace: T02Workspace,
    tmp_path: Path,
    full: _Full,
    empty_ledger: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#28: 数え直し待ちの版の再実行が、退避の後・開始の行の前に例外で止まっても、その版は数え
    直し待ちのまま（退避されただけでは解けない）。ロックで止まる場合は上の L11 のテスト。"""
    out = _seeded(full, tmp_path)
    a = _experiment(workspace, "crash_a")
    assert _run(workspace, out, a)[0] == 0
    empty_ledger.write_bytes(b"")

    class _CrashBeforeStart(FileSystemExperimentStore):
        def append_trial_ledger(self, line: Any) -> Any:
            raise RuntimeError("the process stopped before the started line")

    with monkeypatch.context() as patch:
        patch.setattr(composition, "FileSystemExperimentStore", _CrashBeforeStart)
        with pytest.raises(RuntimeError, match="before the started line"):
            _run(workspace, out, a)
    assert (_version(out, "crash_a") / "search.1" / "ledger_execution.json").is_file()
    assert _ledger(workspace) == ()
    code, output = _run(workspace, out, _experiment(workspace, "crash_b"))
    assert code == 1 and "UNMATCHED_BINDING" in output, output
    assert _run(workspace, out, a)[0] == 0


# --- 読込の誤り（Q37）-----------------------------------------------------------------


def test_an_unreadable_policy_registry_stops_the_search_with_exit_code_2(
    workspace: T02Workspace, tmp_path: Path
) -> None:
    """研究ポリシーの版の登録簿が読めなければ、読込の照合で止まり終了コード 2（何も書かない）。"""
    registry = workspace.repo / "configs/policies/research/registry.yaml"
    kept = registry.read_bytes()
    try:
        registry.write_text("entries: [\n", encoding="utf-8")
        code, output = _run(workspace, tmp_path, _experiment(workspace, "registry"))
    finally:
        registry.write_bytes(kept)
    assert code == 2, output
    assert not (tmp_path / "runs").exists()
    assert _ledger(workspace) == ()


# --- 意味論の行 #6・#7・#8 ----------------------------------------------------------------


def test_6_the_next_fold_runs_after_a_fold_without_a_candidate(
    workspace: T02Workspace, tmp_path: Path, full: _Full
) -> None:
    out = _seeded(full, tmp_path)
    code, output = _run(workspace, out, _experiment(workspace, "nocand", policy_version=5))
    assert code == 0, output
    directory = _version(out, "nocand")
    selections = read_selections(directory, Variant.STANDARD)
    assert sorted(selections) == [0, 1]
    assert all(item.selected_trial_index is None for item in selections.values())
    starts, _ = read_unit_records(directory, Variant.STANDARD)
    assert {unit.fold_index for unit in starts} == {0, 1}
    assert all(unit.phase is TrialPhase.TRAIN for unit in starts)
    # 候補なしの fold は取引しない現金の区間で、区間の run は無い（仮置き 15）。
    assert read_path_records(directory, Variant.STANDARD) == ({}, {})
    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.search is not None
    assert outcome.search.verdict.value == "BELOW_STANDARD"


def test_7_a_unit_failing_a_post_run_check_is_excluded_and_fails_the_search(
    workspace: T02Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, full: _Full
) -> None:
    """事後検査（P5）が合格でない単位は候補から外れ、実験は `FAILED_POST_RUN_CHECK`（終了 4）。
    合格でない検査の詳細は試行記録に残る（D09 §10.8・§17.7.3 の3）。"""
    original = research_policy.check_evaluation_rule

    def failing(expected: int, observed: int) -> Any:
        return original(expected, observed + 1)

    monkeypatch.setattr(search_execution, "check_evaluation_rule", failing)
    out = _seeded(full, tmp_path)
    code, output = _run(workspace, out, _experiment(workspace, "postrun"))
    assert code == 4, output
    directory = _version(out, "postrun")
    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.status is ExperimentStatus.FAILED_POST_RUN_CHECK
    assert outcome.failed_checks == (PolicyCheck.EVALUATION_RULE_MATCHES,)
    _, runs = read_unit_records(directory, Variant.STANDARD)
    record = runs[_unit(0, TrialPhase.TRAIN, 0)]
    assert record.outcome_checks[1].outcome is CheckOutcome.FAILED
    assert '"metric_set_version":3' in record.outcome_checks[1].observed
    for selection in read_selections(directory, Variant.STANDARD).values():
        assert {entry[2] for entry in selection.inputs} == {CandidateStatus.EXCLUDED_POST_RUN_CHECK}
    assert _ledger(workspace)[-1].entry.status is ExperimentStatus.FAILED_POST_RUN_CHECK


def test_8_experiment_run_does_not_call_the_holdout_gate(full: _Full) -> None:
    """探索の経路は封印期間の許可判定（`holdout_gate`。後続版）を持たず、許可集合は研究履歴だけ。"""
    assert full.code == 0, full.output
    # 関所のモジュールは品質確認の許可のために存在する（順 6 の S3）。探索の経路（CLI と組み立て）が
    # それを import しないことを、他のテストの import に左右されない別プロセスで確かめる。
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, odyssey_fx.app.cli.main, odyssey_fx.app.composition;"
            " print(any('holdout_gate' in name for name in sys.modules))",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert probe.stdout.strip() == "False"
    manifest = read_experiment_manifest(_version(full.out, "full"))
    partitions = manifest.allowed_partitions
    assert isinstance(partitions, Paired)  # 探索の実験は組の写像（2026-10-21 改訂）
    for _, allowed in partitions.items():
        assert {access.value for access in allowed.values()} == {"RESEARCH_HISTORY"}
    checks = {item.check: item.outcome for item in manifest.pre_run_checks}
    assert checks[PolicyCheck.RESEARCH_HISTORY_ONLY] is CheckOutcome.PASSED


def test_the_final_validation_reads_the_facts_of_a_search_execution(
    full: _Full, workspace: T02Workspace
) -> None:
    """最終検証の申請が読む候補の事実（記録票・結末記録・束縛の記録。D09 §9.10.10。R4）。

    値は人工データの実験のもの。判定の値そのものは確かめない（成績を読まない）。
    """
    from odyssey_fx.app.config.loader import ConfigError
    from odyssey_fx.app.final_validation import ExperimentCandidates

    directory = _version(full.out, "full")
    facts = ExperimentCandidates(workspace.repo).read(directory, 1)
    assert (facts.key.experiment_name, facts.key.execution) == ("full", 1)
    assert facts.symbols == frozenset({"USDJPY"})
    assert facts.started_line_digest == full.lines[0].digest.hex
    assert facts.record_snapshots.standard != facts.record_snapshots.candidate
    with pytest.raises(ConfigError, match="実行番号"):
        ExperimentCandidates(workspace.repo).read(directory, 2)


def test_24_the_finished_line_copies_the_started_line(full: _Full) -> None:
    """結末の行は開始の行の項目を写し、`status`（実験の状態）/ `verdict`（組の判定）/ `results`
    （組ごとの結果）だけが結末記録の値になる（D09 §10.12.3 の3。行の形式版 2 では最上位の
    `frequency_class` は空で、頻度区分は組ごと。実装 PR の仮置き 55）。"""
    opening, closing = full.lines
    outcome = read_experiment_outcome(_version(full.out, "full"))
    assert outcome is not None and outcome.search is not None
    assert (closing.entry.status, closing.entry.verdict, closing.entry.frequency_class) == (
        outcome.status,
        outcome.search.verdict,
        None,
    )
    results = closing.entry.results
    assert results is not None
    for variant, item in results.variants.items():
        frequency = dict(outcome.search.variants.items())[variant].frequency
        assert item.frequency_class == (None if frequency is None else frequency.class_name)
    restored = replace(
        closing.entry,
        event=TrialLedgerEvent.STARTED,
        status=None,
        verdict=None,
        frequency_class=None,
        results=None,
    )
    assert encode(restored) == encode(opening.entry)
    assert closing.prev == opening.digest


def test_experiment_report_of_a_search_requires_the_repo_root(full: _Full) -> None:
    """探索の実験の版のディレクトリを渡すときは `--repo-root` が必須（D09 §11.4。無ければ引数の
    誤り＝終了コード 2）。既存のレポートには触れない。"""
    directory = _version(full.out, "full")
    before = (directory / "report.md").read_bytes()
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = main(["experiment", "report", "--experiment-dir", str(directory)])
    assert code == 2, stdout.getvalue() + stderr.getvalue()
    assert "--repo-root" in stderr.getvalue()
    assert (directory / "report.md").read_bytes() == before
    assert not (directory / "report.1.md").exists()


# --- 保存済みの評価の再利用（D07 v2.11 §3・§19.6、D09 §17.7.4 の2・3、§13 の22）---------------


def _metrics_files(out: Path) -> list[Path]:
    """独立口座の単位の run の評価の指標の表（経路の区間の run は除く）。

    経路の区間の run（終わり方 `CLOSE_ALL`）は記録票に予測値が無く、記録票の保存の前の確認の
    対象にならない（読めない既存の成果物は実行中の構造エラー。D13 §4.7 の 3）。run の識別子の
    並びに左右されないよう、区間の run の表は選ばない。
    """
    return sorted(
        path
        for path in (out / "runs").glob("*/eval/*/METRICS.parquet")
        if '"run_end":"CLOSE_ALL"'
        not in json.loads(
            (path.parent.parent.parent / "manifest.json").read_text(encoding="utf-8")
        )["config"]
    )


def test_22_a_reused_evaluation_reads_the_stored_metrics_without_re_evaluating(
    workspace: T02Workspace, tmp_path: Path, full: _Full, monkeypatch: pytest.MonkeyPatch
) -> None:
    """別の実行で保存した評価を再利用する単位は、指標を保存済みの `METRICS` 表から読み、評価を
    やり直さない。選定と判定には読んだ値が渡り、何も無い基点で通した実行と同じ記録になる。"""
    out = _seeded(full, tmp_path)

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("a reused evaluation must not be evaluated again (D09 §17.7.4)")

    monkeypatch.setattr(EvaluateRun, "evaluate", refuse)
    code, output = _run(workspace, out, _experiment(workspace, "reused"))
    assert code == 0, output
    directory = _version(out, "reused")
    original = _version(full.out, "full")
    for variant in VARIANTS:
        _, runs = read_unit_records(directory, variant)
        assert all(record.run_reused for record in runs.values())
        assert read_selections(directory, variant) == read_selections(original, variant)
        # 集約表は `run_reused`（この実行では全単位が再利用）だけが違う。
        for name in ("trial_units.parquet", "trial_metrics.parquet"):
            new, old = (
                pl.read_parquet(base / "search" / variant.value / name).drop(
                    "run_reused", strict=False
                )
                for base in (directory, original)
            )
            assert new.equals(old), name
    outcome, expected = read_experiment_outcome(directory), read_experiment_outcome(original)
    assert outcome is not None and outcome.search is not None
    assert expected is not None and expected.search is not None
    assert outcome.search.verdict is expected.search.verdict


def _drop(path: Path) -> None:
    path.unlink()


def _garble(path: Path) -> None:
    path.write_bytes(b"not a parquet file")


def _swap_columns(path: Path) -> None:
    frame = pl.read_parquet(path)
    frame.select(list(reversed(frame.columns))).write_parquet(path)


def _reverse_rows(path: Path) -> None:
    pl.read_parquet(path).reverse().write_parquet(path)


_UNREADABLE_METRICS = {
    "missing": _drop,
    "garbled": _garble,
    "columns": _swap_columns,
    "order": _reverse_rows,
}


@pytest.mark.parametrize("case", sorted(_UNREADABLE_METRICS))
def test_an_unreadable_stored_metrics_table_refuses_the_search_before_anything_is_written(
    workspace: T02Workspace, tmp_path: Path, full: _Full, case: str
) -> None:
    """D09 §17.7.4 の3（選択肢 A）: 記録票の保存の前に確かめ、実験全体を拒否する（終了コード 5。
    記録票・台帳の行を書かない）。再評価で補わない。"""
    out = _seeded(full, tmp_path)
    target = _metrics_files(out)[0]
    _UNREADABLE_METRICS[case](target)
    code, output = _run(workspace, out, _experiment(workspace, f"metrics-{case}"))
    assert code == 5, output
    assert "cannot be read" in output
    # 拒否でも、版のディレクトリと実行中の印（中身なし）だけは作る（D26 §3.9 の 2。「何も書かない」
    # の例外）。記録票・結末記録・探索の記録は書かない。
    assert [path.name for path in _version(out, f"metrics-{case}").iterdir()] == [
        EXECUTION_LOCK_FILE
    ]
    assert _ledger(workspace) == ()
    if case != "missing":
        assert target.is_file()


def test_the_evaluation_manifest_must_name_the_metrics_it_holds(
    full: _Full, tmp_path: Path
) -> None:
    """識別子が合わない評価 manifest の下の表は読まない（`EvaluationReadFailure`）。"""
    out = _seeded(full, tmp_path)
    target = _metrics_files(out)[0]
    evaluation_dir = target.parent
    run_id = RunId(ContentDigest.sha256(evaluation_dir.parent.parent.name))
    evaluation_id = RunEvaluationId(ContentDigest.sha256(evaluation_dir.name))
    repository = FileSystemResultRepository(root=out)
    read = repository.read_evaluation_metrics(run_id, evaluation_id)
    assert isinstance(read, tuple) and read
    payload = json.loads((evaluation_dir / "evaluation.json").read_text(encoding="utf-8"))
    other = next(p for p in _metrics_files(out) if p.parent != evaluation_dir).parent.name
    payload["run_evaluation_id"] = other
    (evaluation_dir / "evaluation.json").write_text(json.dumps(payload), encoding="utf-8")
    assert isinstance(
        repository.read_evaluation_metrics(run_id, evaluation_id), EvaluationReadFailure
    )


def test_metrics_that_become_unreadable_during_the_search_interrupt_it(
    workspace: T02Workspace, tmp_path: Path, full: _Full, monkeypatch: pytest.MonkeyPatch
) -> None:
    """確認の後に実行中に読めなくなった場合は中断する（終了コード 1）。開始記録と台帳の開始の行
    だけが残り、結末記録も試行記録も無い（D09 §17.7.4 の3、§10.12.4 の d）。"""
    out = _seeded(full, tmp_path)
    started_ledger: list[bool] = []
    original_append = FileSystemExperimentStore.append_trial_ledger
    original_read = FileSystemResultRepository.read_evaluation_metrics

    def append(self: FileSystemExperimentStore, line: Any) -> Any:
        started_ledger.append(True)
        return original_append(self, line)

    def read(self: FileSystemResultRepository, run_id: Any, evaluation_id: Any) -> Any:
        if started_ledger:
            return EvaluationReadFailure(run_id=run_id, detail="the table vanished")
        return original_read(self, run_id, evaluation_id)

    monkeypatch.setattr(FileSystemExperimentStore, "append_trial_ledger", append)
    monkeypatch.setattr(FileSystemResultRepository, "read_evaluation_metrics", read)
    code, output = _run(workspace, out, _experiment(workspace, "vanished"))
    assert code == 1, output
    directory = _version(out, "vanished")
    assert read_experiment_outcome(directory) is None
    starts, runs = read_unit_records(directory, Variant.STANDARD)
    assert list(starts) == [_unit(0, TrialPhase.TRAIN, 0)] and runs == {}
    assert [line.entry.event for line in _ledger(workspace)] == [TrialLedgerEvent.STARTED]


def test_a_ledger_that_is_not_the_original_is_refused_before_anything_is_written(
    workspace: T02Workspace, tmp_path: Path
) -> None:
    """D71 §7.6: 宣言が手元で、実行用の worktree でないチェックアウトなら、記録票も行も書かない。"""
    path = workspace.repo / "research" / "trial_ledger.jsonl"
    before, out = path.read_bytes(), tmp_path / "out"
    checkout = workspace.repo / ".git"
    checkout.mkdir()
    try:
        code, output = _run(workspace, out, _experiment(workspace, "not_the_original"))
    finally:
        checkout.rmdir()
    assert code == 2 and "正本でない" in output
    assert path.read_bytes() == before
    assert not [item for item in _version(out, "not_the_original").rglob("*.json")]


# --- 試行台帳の保存先が S3 のとき（D37 §5.4・§10 の 1、仮置き 41・63）-------------------------


@pytest.fixture
def s3_declared(workspace: T02Workspace) -> Iterator[Path]:
    """作業場の台帳の保存先の宣言を S3 にする（テストの後に消して手元のファイルへ戻す）。"""
    path = workspace.repo / TRIAL_LEDGER_STORE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"schema_version: 1\nstore: s3\ns3:\n  bucket: {fake_s3.BUCKET}\n  profile: ledger-test\n",
        encoding="utf-8",
    )
    yield path
    path.unlink()


@dataclass
class _FakeS3:
    target: fake_s3.FakeLedgerObject
    client: fake_s3.FakeS3Client
    profiles: list[str | None]


def _fake_s3(monkeypatch: pytest.MonkeyPatch, data: bytes = b"") -> _FakeS3:
    """合成が作る S3 の client を偽物に差し替える（AWS を呼ばない。D37 の仮置き 59）。"""
    target = fake_s3.FakeLedgerObject(data)
    made = _FakeS3(target=target, client=fake_s3.FakeS3Client(target), profiles=[])

    def client(*, profile: str | None) -> fake_s3.FakeS3Client:
        made.profiles.append(profile)
        return made.client

    monkeypatch.setattr(composition, "s3_client", client)
    return made


_PLACEHOLDER_ID = ExperimentId(digest("placeholder"))


def _neutral(line: TrialLedgerLine) -> object:
    """実験の名前から決まる項目（識別子・名前）と実行ごとの乱数を除いた行の中身。"""
    return replace(
        line.entry,
        experiment_id=_PLACEHOLDER_ID,
        experiment_name="-",
        execution_nonce="0" * 32,
    )


def test_with_an_s3_ledger_the_search_writes_the_same_lines_to_s3_and_leaves_the_file(
    workspace: T02Workspace,
    tmp_path: Path,
    full: _Full,
    empty_ledger: Path,
    s3_declared: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """宣言が S3 の間、`experiment run` は台帳の保存先の物に開始と結末の行を書き、手元のファイル
    は読みも書きもしない。行は手元のファイルで実行したときと同じ（識別子と乱数を除く）。"""
    fake = _fake_s3(monkeypatch)
    out = _seeded(full, tmp_path)

    code, output = _run(workspace, out, _experiment(workspace, "s3ledger"))

    assert code == 0, output
    assert empty_ledger.read_bytes() == b""
    assert fake.profiles == ["ledger-test"]
    assert {name for name, _ in fake.client.calls} == {"get_object", "put_object"}
    assert fake.target.data is not None
    contents = parse_trial_ledger_bytes(fake.target.data)
    assert isinstance(contents, TrialLedgerContents) and not contents.torn_tail
    assert [line.entry.event for line in contents.lines] == [
        TrialLedgerEvent.STARTED,
        TrialLedgerEvent.FINISHED,
    ]
    assert [_neutral(line) for line in contents.lines] == [_neutral(line) for line in full.lines]
    binding = read_ledger_binding(_version(out, "s3ledger"))
    assert binding is not None
    assert binding.started_line_digest == contents.lines[0].digest


def test_with_an_s3_ledger_that_cannot_be_read_nothing_runs_and_the_file_is_not_used(
    workspace: T02Workspace,
    tmp_path: Path,
    empty_ledger: Path,
    s3_declared: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S3 の台帳が読めないとき、手元のファイルへ逃げずに run を1つも始めずに終了コード 1。"""
    fake = _fake_s3(monkeypatch)
    fake.client.get_faults.append(fake_s3.client_error("AccessDenied", 403, "GetObject"))

    code, output = _run(workspace, tmp_path, _experiment(workspace, "s3denied"))

    assert code == 1, output
    assert "FILE_UNREADABLE" in output
    assert empty_ledger.read_bytes() == b""
    assert fake.target.versions == [b""]
    directory = _version(tmp_path, "s3denied")
    assert read_experiment_outcome(directory) is None
    assert not (directory / "search").exists()
