"""段の計算（検証区間 → 取引の診断 → 経路。D45 §4.5・§20.6）。

計算の中身は、探索の実行と同じ `SearchExecution` と、段の分担の実行 `run_part` を使う（同じ計算を
2 か所に書かない）。違いは 3 つ:

- 選定区間を実行せず、カードの最初の版の選定の記録をそのまま渡す（決定 D45-5）。だから、検証する
  試行・休む期間・経路の区切りは、カードと同じになる（決定 B2-4・B2-19）。
- 記録は `StageRecords` が受け取り、最初の版の記録のファイルには何も書かない。
- 局面の成果物は作らない（段の比べの表に出さない）。

run の判断履歴を片づける前に、run の終わりまで注文にならずに残った取引機会の数（決定 B2-23）と、
経路の年率化下側偏差比率（D45 §21）を計算する。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final, cast

from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.evaluation.application.baseline_comparison import path_downside_ratio
from odyssey_fx.evaluation.application.ports import (
    ColumnValueKind,
    ResultRepository,
    TraceColumnSpec,
)
from odyssey_fx.evaluation.application.search_execution import SearchExecution
from odyssey_fx.evaluation.application.search_stages import ValidationPart, run_part
from odyssey_fx.evaluation.application.unit_runs import UnitResult
from odyssey_fx.evaluation.domain.path import PathSegmentEnd, PathSegmentStart
from odyssey_fx.evaluation.domain.regimes import RegimeReport
from odyssey_fx.evaluation.domain.search import (
    FoldSelection,
    TrialRunRecord,
    TrialStartRecord,
    TrialUnitKey,
)
from odyssey_fx.evaluation.domain.stage_run import (
    OpenOpportunities,
    StageFoldResult,
    StageVariantResult,
)
from odyssey_fx.evaluation.domain.trade_diagnostics import TradeDiagnosticsReport
from odyssey_fx.evaluation.domain.variant import Variant

__all__ = ["StageRecords", "open_opportunities", "run_stage_variant"]


@dataclass(slots=True)
class StageRecords:
    """計算の部品が書く記録の受け手（`SearchRecords`。ファイルには書かない）。

    単位の記録と経路の区間の記録は計算の戻り値にも入っているので、ここでは取引の診断だけを持つ。
    """

    diagnostics: dict[Variant, TradeDiagnosticsReport] = field(default_factory=dict)

    def write_trial_start(self, record: TrialStartRecord) -> None:
        """始めの印はファイルに残さない（途中で止まった段は、台帳の始めの行だけが残る）。"""

    def write_trial_run(self, record: TrialRunRecord) -> None:
        """戻り値の `UnitResult` に入っている。"""

    def write_path_segment_start(self, record: PathSegmentStart) -> None:
        """始めの印はファイルに残さない。"""

    def write_path_segment_end(self, record: PathSegmentEnd) -> None:
        """戻り値の `PathRun` に入っている。"""

    def write_selection(self, variant: Variant, selection: FoldSelection) -> None:
        raise KernelValueError("段は設定を選び直さない（決定 D45-5）")

    def write_regimes(self, report: RegimeReport) -> None:
        raise KernelValueError("段は局面の成果物を作らない（D45 §20.6）")

    def write_trade_diagnostics(self, report: TradeDiagnosticsReport) -> int:
        self.diagnostics[report.variant] = report
        return 0


_STRING: Final = ColumnValueKind.STRING
_TRANSITIONS: Final = tuple(
    TraceColumnSpec(TraceTable.OPPORTUNITY_TRANSITIONS, name, _STRING)
    for name in ("opportunity_id", "from_state", "to_state", "reason_code")
)
_EVALUATIONS: Final = tuple(
    TraceColumnSpec(TraceTable.EVALUATIONS, name, _STRING)
    for name in ("opportunity_id", "instance_id", "outcome_kind")
)


def _rows(
    repository: ResultRepository, run_id: RunId, columns: tuple[TraceColumnSpec, ...]
) -> tuple[tuple[str | None, ...], ...]:
    table = columns[0].table
    read = repository.read_table(run_id, table, columns)
    if not read.table_present or read.missing_columns:
        raise KernelValueError(f"{run_id} の {table.value} の表を読めない（D45 §20.6）")
    return read.rows


def open_opportunities(
    repository: ResultRepository, run_id: RunId, protection: str
) -> OpenOpportunities:
    """run の終わりまで注文にならずに残った取引機会を、理由で 2 つに分けて数える（決定 B2-23）。

    残った取引機会は、注文待ちを経ずに、run の終わりの処理（`RUN_END`）で終わったもの。そのうち、
    ストップロスの部品 `protection` の評価が、入力が足りずに見送られた（`SKIPPED`）ものを
    `without_stop` に数える。確認を待つ間に run が終わった取引機会のように、見送りの記録が無いものは
    `other` に入る。期限切れ・失効など、ほかの理由で終わった取引機会は数えない。
    """
    ordered: set[str | None] = set()
    remained: set[str | None] = set()
    for opportunity, before, after, reason in _rows(repository, run_id, _TRANSITIONS):
        if "ORDER_PENDING" in (before, after):
            ordered.add(opportunity)
        if after == "TERMINATED" and reason == "RUN_END":
            remained.add(opportunity)
    remained -= ordered
    skipped = {
        opportunity
        for opportunity, instance, outcome in _rows(repository, run_id, _EVALUATIONS)
        if instance == protection and outcome == "SKIPPED"
    }
    without_stop = len(remained & skipped)
    return OpenOpportunities(without_stop=without_stop, other=len(remained) - without_stop)


def _no_boundary() -> None:
    """段は 1 つのプロセスで順番に実行する（境目の検査は無い）。"""


def run_stage_variant(
    work: SearchExecution,
    records: StageRecords,
    variant: Variant,
    selections: Sequence[FoldSelection],
) -> StageVariantResult:
    """組 1 つの検証区間・取引の診断・経路を実行する。

    `selections` はカードの最初の版の選定の記録。`work.store` は `records` であること。
    """
    if work.store is not records:
        raise KernelValueError("run_stage_variant: 記録の受け手が、計算の部品の物と違う")
    prepared = work.prepared
    repository = work.runs.repository

    def counted(run_id: RunId, status: RunStatus | None, trial: int) -> OpenOpportunities | None:
        compiled = prepared.trials[trial].compiled
        if status is not RunStatus.COMPLETED or compiled is None:
            return None
        return open_opportunities(repository, run_id, compiled.roles.protection.instance_id)

    units, _ = cast(
        tuple[dict[TrialUnitKey, UnitResult], Any],
        run_part(work, prepared, variant, ValidationPart(tuple(selections)), _no_boundary),
    )
    by_fold = {unit.fold_index: done for unit, done in units.items()}
    folds = []
    for selection in selections:
        fold, trial = selection.fold_index, selection.selected_trial_index
        if trial is None:
            folds.append(StageFoldResult(fold, None, None, (), None))
            continue
        done = by_fold[fold]
        folds.append(
            StageFoldResult(
                fold_index=fold,
                trial_index=trial,
                run=done.record,
                metrics=done.validation.metrics,
                open_opportunities=counted(done.record.run_id, done.record.run_status, trial),
            )
        )
    path = work.run_segments(variant, selections, _no_boundary)
    trials = {
        row.segment_index: row.trial_index
        for row in path.summary.segments
        if row.trial_index is not None
    }
    return StageVariantResult(
        variant=variant,
        folds=tuple(folds),
        segments=path.ends,
        segment_open_opportunities=tuple(
            counted(end.run_id, end.run_status, trials[end.key.segment_index]) for end in path.ends
        ),
        path=path.summary,
        trade_diagnostics=records.diagnostics[variant],
        path_downside_ratio=path_downside_ratio(
            path.summary,
            {end.key.segment_index: end for end in path.ends},
            repository,
            prepared.calendar,
        ),
    )
