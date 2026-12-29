"""別プロセスでの再現（D07 §21。同じ計算をやり直して、保存済みの記録と照らす）。

単一実行の実験の判定の規則と、探索の実験の段の中身（`SearchReproduction`）・照合の行を持つ。記録票と
結末記録の読込、設定の組み立て、報告の書き出しは合成（`app`）の仕事である（D01 §2.2）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Final

from odyssey_fx.backtest.domain.policies import RunConfig
from odyssey_fx.backtest.trace.manifest import RunManifest
from odyssey_fx.backtest.trace.result import BacktestResult
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId, RunId
from odyssey_fx.common.money import Money
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.evaluation.application.ports import (
    BacktestRunner,
    ManifestReadFailure,
    SegmentPlanner,
)
from odyssey_fx.evaluation.application.prepared_search import PreparedSearch, PreparedTrial
from odyssey_fx.evaluation.application.search_stages import Boundary, VariantStages
from odyssey_fx.evaluation.application.unit_runs import (
    EvaluatedRun,
    RunEvaluations,
    UnitResult,
    run_matches,
)
from odyssey_fx.evaluation.domain.path import (
    PathEnd,
    PathSegmentEnd,
    PathSegmentRow,
    PathSegmentStart,
    PathSummary,
    PlannedSegment,
    plan_segments,
)
from odyssey_fx.evaluation.domain.research_policy import check_evaluation_rule
from odyssey_fx.evaluation.domain.search import (
    FoldSelection,
    TrainUnitEvaluation,
    TrialRunRecord,
    TrialStatus,
    TrialUnitKey,
)
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.evaluation.domain.variant import RunVariants, Variant
from odyssey_fx.strategy.compiler.compiled import CompiledStrategy

__all__ = [
    "RecordedSearch",
    "ReproducedUnit",
    "ReproductionItem",
    "ReproductionReport",
    "ReproductionRow",
    "ReproductionVerdict",
    "SearchReproduction",
    "judge_reproduction",
    "overall_reproduction",
    "reproduce_search",
]


class ReproductionVerdict(Enum):
    """再現の判定5値（D07 §21.2）。"""

    #: `run_id` と `result_digest` が結末記録と一致した。
    REPRODUCED = "REPRODUCED"
    #: 記録票の入力から組み立てた（または run した）`run_id` / `ConfigDigest` が記録と違う。
    RUN_ID_MISMATCH = "RUN_ID_MISMATCH"
    #: `run_id` は一致したが `result_digest` が違う。
    RESULT_MISMATCH = "RESULT_MISMATCH"
    #: 現在の環境のダイジェストが結末記録と違う（run しない。Q12 決定）。
    ENVIRONMENT_MISMATCH = "ENVIRONMENT_MISMATCH"
    #: 記録票が改変された（識別子の再計算・本文の SHA-256・結末記録との対応が合わない）。
    MANIFEST_TAMPERED = "MANIFEST_TAMPERED"


@dataclass(frozen=True, slots=True)
class ReproductionReport:
    """再現の報告（D07 §21.2。`--out` の下の `reproduction.json` に書く）。

    探索の実験（2026-10-21 改訂。D13-25 (a)）は単数の `run_id`・結果のダイジェストを持たない
    （`expected_*` / `observed_*` は `None`。照合の行は `reproduction.json` に書く。実装 PR の
    仮置き 57）。
    """

    experiment_id: ExperimentId
    verdict: ReproductionVerdict
    expected_run_id: RunId | None
    observed_run_id: RunId | None
    expected_result_digest: ContentDigest | None
    observed_result_digest: ContentDigest | None

    def __post_init__(self) -> None:
        if not isinstance(self.experiment_id, ExperimentId):
            raise KernelValueError("ReproductionReport.experiment_id must be an ExperimentId")
        if not isinstance(self.verdict, ReproductionVerdict):
            raise KernelValueError("ReproductionReport.verdict must be a ReproductionVerdict")
        if self.expected_run_id is not None and not isinstance(self.expected_run_id, RunId):
            raise KernelValueError("ReproductionReport.expected_run_id must be a RunId")
        if self.observed_run_id is not None and not isinstance(self.observed_run_id, RunId):
            raise KernelValueError("ReproductionReport.observed_run_id must be a RunId or None")
        if self.expected_result_digest is not None and not isinstance(
            self.expected_result_digest, ContentDigest
        ):
            raise KernelValueError("ReproductionReport.expected_result_digest must be a digest")
        if self.observed_result_digest is not None and not isinstance(
            self.observed_result_digest, ContentDigest
        ):
            raise KernelValueError("ReproductionReport.observed_result_digest must be a digest")


def judge_reproduction(
    *,
    expected_run_id: RunId,
    observed_run_id: RunId,
    expected_result_digest: ContentDigest,
    observed_result_digest: ContentDigest,
) -> ReproductionVerdict:
    """手順5: run し直した結果を結末記録と比べる（D07 §21.2）。"""
    if observed_run_id != expected_run_id:
        return ReproductionVerdict.RUN_ID_MISMATCH
    if observed_result_digest != expected_result_digest:
        return ReproductionVerdict.RESULT_MISMATCH
    return ReproductionVerdict.REPRODUCED


# --- 探索の実験の別プロセスでの再現（D13 §4.5・§4.7、D09 §11.4・D07 §21 の 2026-10-21 改訂）---


class ReproductionItem(Enum):
    """再現の照合の行の種類（実装 PR の仮置き 57）。"""

    #: 独立口座の単位の run（`run_id` と結果のダイジェスト）。
    UNIT = "UNIT"
    #: fold の選定（選定区間の結果から選び直した選定記録）。
    SELECTION = "SELECTION"
    #: 連続口座の検証経路の区間の run（`RunId`・結果のダイジェスト・終わりの残高）。
    SEGMENT = "SEGMENT"


@dataclass(frozen=True, slots=True)
class ReproductionRow:
    """再現の照合の 1 行（実装 PR の仮置き 57）。判定は今の 5 値（D07 §21.2）。

    `key` は行の鍵の表示（単位は `f<k>_<局面>_t<i>`、選定は `f<k>`、区間は `s<b>`）。
    `expected` / `observed` は比べた値の表示（`run_id`・結果のダイジェスト・残高・選んだ試行）。
    """

    item: ReproductionItem
    variant: Variant
    key: str
    expected: tuple[tuple[str, str | None], ...]
    observed: tuple[tuple[str, str | None], ...]
    verdict: ReproductionVerdict


@dataclass(frozen=True, slots=True)
class RecordedSearch:
    """組ごとの保存済みの探索の記録（再現の照合先）。

    - `runs` / `selections` / `segment_starts` / `segment_ends`: `search/<組>/` の試行記録・
      選定記録・区間の開始記録と終端の記録（実験の版のディレクトリから読んだもの）。
    - `outcome_selections` / `outcome_path`: 結末記録の組の選定と経路の要約（D13 §4.5 の「再現」:
      選定は選定記録と、区間の残高は開始・終端の記録と結末記録の両方と照合する）。
    """

    runs: Mapping[TrialUnitKey, TrialRunRecord]
    selections: Mapping[int, FoldSelection]
    segment_starts: Mapping[int, PathSegmentStart]
    segment_ends: Mapping[int, PathSegmentEnd]
    outcome_selections: Mapping[int, FoldSelection]
    outcome_path: PathSummary


#: 全体の判定に写す順（最初に当てはまる不一致。実装 PR の仮置き 57）。
_REPRODUCTION_PRIORITY: Final = (
    ReproductionVerdict.MANIFEST_TAMPERED,
    ReproductionVerdict.ENVIRONMENT_MISMATCH,
    ReproductionVerdict.RUN_ID_MISMATCH,
    ReproductionVerdict.RESULT_MISMATCH,
)


def overall_reproduction(rows: Sequence[ReproductionRow]) -> ReproductionVerdict:
    """全行が `REPRODUCED` なら `REPRODUCED`、それ以外は優先順で最初の不一致（仮置き 57）。"""
    verdicts = {row.verdict for row in rows}
    for verdict in _REPRODUCTION_PRIORITY:
        if verdict in verdicts:
            return verdict
    return ReproductionVerdict.REPRODUCED


#: やり直した run 1 本の、結果・読んだ run manifest・評価。
type _Rerun = tuple[BacktestResult, RunManifest | ManifestReadFailure, EvaluatedRun]


@dataclass(frozen=True, slots=True)
class ReproducedUnit:
    """やり直した単位 1 つの、照合の行と結果（結果からは選定を計算し直す）。"""

    row: ReproductionRow
    result: UnitResult

    @property
    def training(self) -> TrainUnitEvaluation:
        """選定の関数の入力。"""
        return self.result.training


@dataclass(frozen=True, slots=True)
class SearchReproduction:
    """`StageWork` の再現の側。記録は書かず、run と評価の成果物だけを別の基点に書く。"""

    prepared: PreparedSearch
    runner: BacktestRunner
    runs: RunEvaluations
    segments: SegmentPlanner
    #: 組ごとの保存済みの記録（このプロセスがやり直す組の分）。
    recorded: Mapping[Variant, RecordedSearch]
    _results: dict[RunId, BacktestResult] = field(default_factory=dict, init=False, repr=False)

    def run_unit(self, trial: PreparedTrial, unit: TrialUnitKey) -> ReproducedUnit:
        """単位 1 つをやり直して試行記録と照合する（手順 3〜5 を単位ごとに。仮置き 57）。"""
        compiled = trial.compiled
        if compiled is None:  # pragma: no cover - 呼び出し側が分ける
            raise KernelValueError("a trial rejected by the compiler has no unit to run")
        expected_run_id = trial.expected_run_id(unit)
        result, read, evaluated = self._rerun(trial.run_config(unit), compiled, expected_run_id)
        saved = self.recorded[unit.variant].runs.get(unit)
        post = (
            run_matches(trial.plan.expected_config_digest(unit), expected_run_id, result, read),
            check_evaluation_rule(
                self.prepared.manifest.metric_set_version, evaluated.metric_set_version
            ),
        )
        rerun_record = TrialRunRecord(
            experiment_id=self.prepared.manifest.experiment_id,
            unit=unit,
            status=TrialStatus.COMPLETED,
            expected_run_id=expected_run_id,
            run_id=result.run_id,
            run_status=result.status,
            run_reused=False,
            run_evaluation_id=evaluated.run_evaluation_id.digest,
            evaluation_status=evaluated.status,
            result_digest=evaluated.result_digest,
            outcome_checks=post,
        )
        if saved is None:
            verdict = ReproductionVerdict.RESULT_MISMATCH
        elif saved.run_id != result.run_id:
            verdict = ReproductionVerdict.RUN_ID_MISMATCH
        elif saved.result_digest != evaluated.result_digest:
            verdict = ReproductionVerdict.RESULT_MISMATCH
        else:
            verdict = ReproductionVerdict.REPRODUCED
        row = ReproductionRow(
            item=ReproductionItem.UNIT,
            variant=unit.variant,
            key=f"f{unit.fold_index}_{unit.phase.value}_t{unit.trial_index}",
            expected=(
                ("run_id", None if saved is None else _hex(saved.run_id)),
                ("result_digest", None if saved is None else _hex(saved.result_digest)),
            ),
            observed=(
                ("run_id", _hex(result.run_id)),
                ("result_digest", _hex(evaluated.result_digest)),
            ),
            verdict=verdict,
        )
        # 再現は結末記録を書かないので、幅の表の件数は持ち回らない。
        return ReproducedUnit(
            row=row,
            result=UnitResult(record=rerun_record, metrics=evaluated.metrics, spread=None),
        )

    def record_selection(self, variant: Variant, selection: FoldSelection) -> None:
        """再現は記録を書かない（選定は `reproduce_search` が保存済みの記録と照らす）。"""

    def finish_validation(
        self,
        variant: Variant,
        selections: Sequence[FoldSelection],
        validated: Sequence[ReproducedUnit],
    ) -> None:
        """検証の後の仕事は無い（取引の診断は作り直さない）。"""

    def run_path(
        self, variant: Variant, selections: Sequence[FoldSelection], boundary: Boundary
    ) -> tuple[ReproductionRow, ...]:
        """経路の区間を区間 0 から順にやり直し、残高を計算し直して照合する（仮置き 20）。

        各区間の `RunId`・結果のダイジェスト・終わりの残高を、区間の開始記録・終端の記録と、結末記録
        の経路の要約の区間の行（試行・`RunId`・初めと終わりの残高）の両方と照合する。候補なしの区間
        （run の無い現金の区間。仮置き 15）も、計算し直した渡す残高を結末記録の区間の行と照合する。
        最後に経路の終端と最後の残高、区間の数を照合する（D13 §4.5 の「再現」、§10.1 の 20）。
        """
        record = self.recorded[variant]
        rows: list[ReproductionRow] = []
        concluded = {row.segment_index: row for row in record.outcome_path.segments}
        balance = self.prepared.initial_balance(variant)
        end = PathEnd.COMPLETED
        final: Money | None = balance
        reran = 0
        for segment in plan_segments(
            self.prepared.split.folds, [selection.selected_trial_index for selection in selections]
        ):
            if segment.trial_index is None:
                rows.append(_cash_segment_row(variant, segment, balance, concluded))
                continue
            reran += 1
            trial = self.prepared.trials[segment.trial_index]
            compiled = trial.compiled
            if compiled is None:  # pragma: no cover - 選ばれた試行はコンパイルが通っている
                raise KernelValueError("a selected trial has compiled (D09 §7.4)")
            plan = self.segments.plan(variant, compiled, segment.interval, balance)
            start = record.segment_starts.get(segment.segment_index)
            saved = record.segment_ends.get(segment.segment_index)
            row = concluded.get(segment.segment_index)
            result, read, evaluated = self._rerun(plan.config, compiled, plan.expected_run_id)
            # 区間は run manifest を使わない。1 本ごとに大きいので、次の区間まで持ち越さない。
            del read
            summaries = result.summaries
            settled: Money | None = None
            if summaries is not None and evaluated.status is EvaluationStatus.COMPLETED:
                settled = balance + summaries.realized + summaries.hypothetical_closed
            if start is None or saved is None or row is None:
                verdict = ReproductionVerdict.RESULT_MISMATCH
            elif (
                start.expected_run_id != plan.expected_run_id
                or start.config_digest != plan.config_digest
                or saved.run_id != result.run_id
                or row.run_id != result.run_id
            ):
                verdict = ReproductionVerdict.RUN_ID_MISMATCH
            elif (
                saved.result_digest != evaluated.result_digest
                or saved.settled_equity != settled
                or row.trial_index != segment.trial_index
                or row.initial_balance != balance
                or row.end_balance != settled
            ):
                verdict = ReproductionVerdict.RESULT_MISMATCH
            else:
                verdict = ReproductionVerdict.REPRODUCED
            rows.append(
                ReproductionRow(
                    item=ReproductionItem.SEGMENT,
                    variant=variant,
                    key=f"s{segment.segment_index}",
                    expected=(
                        ("run_id", None if saved is None else _hex(saved.run_id)),
                        ("result_digest", None if saved is None else _hex(saved.result_digest)),
                        ("settled_balance", None if saved is None else _hex(saved.settled_equity)),
                        ("outcome_run_id", None if row is None else _hex(row.run_id)),
                        (
                            "outcome_initial_balance",
                            None if row is None else _hex(row.initial_balance),
                        ),
                        ("outcome_end_balance", None if row is None else _hex(row.end_balance)),
                    ),
                    observed=(
                        ("run_id", _hex(result.run_id)),
                        ("result_digest", _hex(evaluated.result_digest)),
                        ("initial_balance", _hex(balance)),
                        ("settled_balance", _hex(settled)),
                    ),
                    verdict=verdict,
                )
            )
            boundary()
            if settled is None:
                end, final = PathEnd.INCOMPLETE, None
                break
            balance = final = settled
            if settled.amount <= 0:
                end = PathEnd.CAPITAL_LOST
                break
        outcome_path = record.outcome_path
        rows.append(
            ReproductionRow(
                item=ReproductionItem.SEGMENT,
                variant=variant,
                key="end",
                expected=(
                    ("end", outcome_path.end.value),
                    ("final_balance", _hex(outcome_path.final_balance)),
                ),
                observed=(("end", end.value), ("final_balance", _hex(final))),
                verdict=ReproductionVerdict.REPRODUCED
                if (outcome_path.end, outcome_path.final_balance) == (end, final)
                else ReproductionVerdict.RESULT_MISMATCH,
            )
        )
        reproduced = sum(1 for row in rows if row.key.startswith("s"))
        recorded_runs = sum(1 for row in outcome_path.segments if row.run_id is not None)
        if (
            reran != len(record.segment_ends)
            or reran != recorded_runs
            or reproduced != len(outcome_path.segments)
        ):
            rows.append(
                ReproductionRow(
                    item=ReproductionItem.SEGMENT,
                    variant=variant,
                    key="count",
                    expected=(
                        ("segments", str(len(record.segment_ends))),
                        ("outcome_segments", str(recorded_runs)),
                        ("outcome_all_segments", str(len(outcome_path.segments))),
                    ),
                    observed=(("segments", str(reran)), ("all_segments", str(reproduced))),
                    verdict=ReproductionVerdict.RESULT_MISMATCH,
                )
            )
        return tuple(rows)

    def _rerun(self, config: RunConfig, compiled: CompiledStrategy, run_id: RunId) -> _Rerun:
        result = self._results.get(run_id)
        if result is None:
            result = self.runner.run(config, compiled)
            if not isinstance(result, BacktestResult):
                raise KernelValueError("BacktestRunner.run must return a BacktestResult")
            self._results[result.run_id] = result
        # run manifest は 1 本ごとに大きいので、版の全部の run の分を持ち続けない。
        read = self.runs.repository.read_manifest(result.run_id)
        return result, read, self.runs.evaluate(self.prepared, result, read, None)


def reproduce_search(
    prepared: PreparedSearch,
    recorded: RunVariants[RecordedSearch],
    stages: VariantStages[ReproducedUnit, None, tuple[ReproductionRow, ...]],
) -> tuple[ReproductionRow, ...]:
    """探索の実験を別の成果物の基点でやり直し、保存済みの記録と照合する（D13-25 (a)）。

    元の実験で実行した組だけをやり直す（D68 §8 の仮決定 6）。照合の行は、組の順（標準 → 候補）に、
    期間ごとの選定区間の単位 → 選定 → 検証区間の単位、最後に経路の区間の順に並べる。

    (1) 独立口座の単位: 試行記録のある各単位の run をやり直し、`run_id` と結果のダイジェストを試行
    記録の値と照合し、選定区間の結果から選定を計算し直して選定記録と照合する。(2) 経路の区間: 組
    ごとに区間 0 から順に区間の run をやり直し、受け渡す残高を計算し直して（記録の残高を読んで使わ
    ない。仮置き 20）、各区間の `RunId`・結果のダイジェスト・終わりの残高を区間の開始記録・終端の
    記録と照合する。
    """
    rows: list[ReproductionRow] = []
    for variant, record in recorded.items():
        staged = stages.run(prepared, variant)
        own: list[ReproductionRow] = []
        for fold in staged.folds:
            own.extend(done.row for done in fold.trained)
            own.append(_selection_row(variant, fold.selection, record))
            if fold.validated is not None:
                own.append(fold.validated.row)
        own.extend(staged.path)
        if any(row.variant is not variant for row in own):
            raise KernelValueError(
                f"the {variant.value} reproduction carries rows of another variant (D26 §3.5)"
            )
        rows.extend(own)
    return tuple(rows)


def _selection_row(
    variant: Variant, selection: FoldSelection, record: RecordedSearch
) -> ReproductionRow:
    """選び直した選定を、選定記録と結末記録の両方と照合する行。"""
    saved = record.selections.get(selection.fold_index)
    concluded = record.outcome_selections.get(selection.fold_index)
    return ReproductionRow(
        item=ReproductionItem.SELECTION,
        variant=variant,
        key=f"f{selection.fold_index}",
        expected=(
            ("selected_trial_index", None if saved is None else _hex(saved.selected_trial_index)),
            (
                "outcome_selected_trial_index",
                None if concluded is None else _hex(concluded.selected_trial_index),
            ),
        ),
        observed=(("selected_trial_index", _hex(selection.selected_trial_index)),),
        verdict=ReproductionVerdict.REPRODUCED
        if saved == selection and concluded == selection
        else ReproductionVerdict.RESULT_MISMATCH,
    )


def _cash_segment_row(
    variant: Variant,
    segment: PlannedSegment,
    balance: Money,
    concluded: Mapping[int, PathSegmentRow],
) -> ReproductionRow:
    """候補なしの区間（run の無い現金の区間。仮置き 15）の照合の行（D13 §4.5 の「再現」）。

    計算し直した渡す残高（取引しないので初めと終わりが同じ）を、結末記録の経路の要約の区間の行の
    試行（無い）・`RunId`（無い）・初めと終わりの残高と照合する。
    """
    row = concluded.get(segment.segment_index)
    matches = (
        row is not None
        and row.trial_index is None
        and row.run_id is None
        and row.initial_balance == balance
        and row.end_balance == balance
    )
    return ReproductionRow(
        item=ReproductionItem.SEGMENT,
        variant=variant,
        key=f"s{segment.segment_index}",
        expected=(
            ("outcome_trial_index", None if row is None else _hex(row.trial_index)),
            ("outcome_run_id", None if row is None else _hex(row.run_id)),
            ("outcome_initial_balance", None if row is None else _hex(row.initial_balance)),
            ("outcome_end_balance", None if row is None else _hex(row.end_balance)),
        ),
        observed=(
            ("trial_index", None),
            ("run_id", None),
            ("initial_balance", _hex(balance)),
            ("end_balance", _hex(balance)),
        ),
        verdict=ReproductionVerdict.REPRODUCED if matches else ReproductionVerdict.RESULT_MISMATCH,
    )


def _hex(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, RunId):
        return value.hex
    if isinstance(value, ContentDigest):
        return value.hex
    return str(value)
