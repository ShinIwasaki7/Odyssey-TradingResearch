"""探索の実験の実行の、段の中身（単位・選定記録・経路・局面・取引の診断。記録を書く側）。

段の順と 2 つへの分け方は `search_stages` が、台帳・判定・結末記録は `run_experiment` が持つ。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from odyssey_fx.backtest.domain.policies import RunEndMode
from odyssey_fx.backtest.trace.manifest import RunManifest
from odyssey_fx.backtest.trace.result import BacktestResult, HypotheticalCloseLine, RunStatus
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Money
from odyssey_fx.evaluation.application.evaluate_run import equity_series
from odyssey_fx.evaluation.application.ports import (
    BacktestRunner,
    DailyBarSource,
    ManifestReadFailure,
    MinuteBarSource,
    SearchRecords,
    SegmentPlanner,
    SegmentRunPlan,
)
from odyssey_fx.evaluation.application.prepared_search import PreparedSearch, PreparedTrial
from odyssey_fx.evaluation.application.regimes import path_regime_report
from odyssey_fx.evaluation.application.search_stages import Boundary, StagedVariant
from odyssey_fx.evaluation.application.trade_diagnostics import variant_trade_diagnostics
from odyssey_fx.evaluation.application.unit_runs import (
    RunEvaluations,
    SpreadTableUse,
    UnitResult,
    run_matches,
    spread_table_use,
)
from odyssey_fx.evaluation.domain.experiment import RegimeDigest, TradeDiagnosticsDigest
from odyssey_fx.evaluation.domain.metrics import MetricRecord
from odyssey_fx.evaluation.domain.path import (
    PathEnd,
    PathSegmentEnd,
    PathSegmentKey,
    PathSegmentRow,
    PathSegmentStart,
    PathSummary,
    PlannedSegment,
    path_metrics,
    plan_segments,
)
from odyssey_fx.evaluation.domain.research_policy import PolicyCheckResult, check_evaluation_rule
from odyssey_fx.evaluation.domain.search import (
    EvaluationStandardV5,
    FoldEvidence,
    FoldSelection,
    TrialRunRecord,
    TrialStartRecord,
    TrialStatus,
    TrialUnitKey,
)
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.evaluation.domain.trade_diagnostics import trade_diagnostics_digest
from odyssey_fx.evaluation.domain.variant import Variant

__all__ = [
    "ExecutedPath",
    "FoldsRun",
    "PathRun",
    "SearchExecution",
    "StageTiming",
    "VariantRun",
    "segment_failure",
    "variant_run",
]


@dataclass(frozen=True, slots=True)
class FoldsRun:
    """組の全 fold の実行の結果（判定の入力・集約表の材料）。"""

    evidence: tuple[FoldEvidence, ...]
    selections: tuple[FoldSelection, ...]
    records: tuple[TrialRunRecord, ...]
    metrics: dict[TrialUnitKey, tuple[MetricRecord, ...]]
    #: 幅の表を使った単位の件数と表の版（`records` の順。経路の区間の run は含めない。D50 の
    #: 実装 PR 4 の仮置き 15）。並列のときも、親は子から受け取ったこの値だけから件数を足す。
    spreads: tuple[SpreadTableUse, ...]


@dataclass(frozen=True, slots=True)
class PathRun:
    """組の連続口座の検証経路の結果（経路の要約と、区間の終端の記録）。"""

    summary: PathSummary
    ends: tuple[PathSegmentEnd, ...]


@dataclass(frozen=True, slots=True)
class ExecutedPath:
    """経路の段の結果（経路と、その後に書いた局面の成果物のダイジェスト）。"""

    run: PathRun
    regimes: RegimeDigest | None


@dataclass(frozen=True, slots=True)
class VariantRun:
    """組 1 つの実行の結果（判定と終わりの書き込みの材料）。"""

    folds: FoldsRun
    path: PathRun
    #: 組の局面の成果物のダイジェスト（研究ポリシーの版 5 以上を指す実験だけ。D24 §5.2・
    #: 仮置き 15、D26 §3.8 の 4）。それ以外は `None`。
    regimes: RegimeDigest | None
    #: 組の取引の診断の成果物のダイジェスト（D44 §6.1・§6.2、仮置き 8・9。局面の成果物の後に書く）。
    trade_diagnostics: TradeDiagnosticsDigest

    @property
    def checks(self) -> tuple[PolicyCheckResult, ...]:
        """組の単位と経路の区間の事後検査 P4・P5 のすべて。"""
        return (
            *(check for record in self.folds.records for check in record.outcome_checks),
            *(check for end in self.path.ends for check in end.outcome_checks),
        )


def segment_failure(end: PathSegmentEnd) -> str:
    """区間の run の失敗の理由（経路の要約の `end_reason`。D13 §4.6 の表 2 の E5）。"""
    if end.run_status is not RunStatus.COMPLETED:
        return f"the segment run ended {end.run_status.value} (D13 §4.5。仮置き 16)"
    if end.evaluation_status is not EvaluationStatus.COMPLETED:
        status = None if end.evaluation_status is None else end.evaluation_status.value
        return f"the evaluation of the segment run is {status} (D13 §4.5。仮置き 16)"
    if not end.post_run_checks_passed:
        failed = [item.check.value for item in end.outcome_checks if not item.passed]
        return f"the post-run checks {failed} of the segment run did not pass (D13 §4.7 の 2)"
    return "the segment run has no final summaries (D06 §10.3)"


@dataclass(frozen=True, slots=True)
class StageTiming:
    """取引の診断の段の時間の計測（D44 §7.3）。合成（`app`）が結線する。

    `clock` は経過時間を測る時計（秒。合成が `time.perf_counter` を渡す。application は実時計を
    直接読まない。D01 §2.2 規則 2）、`notice` は段の時間（秒）と成果物の大きさ（バイト）の 1 行を
    渡す先（合成が標準エラーを結線する。成績の値は渡さない）。
    """

    clock: Callable[[], float]
    notice: Callable[[str], None]


def variant_run(
    staged: StagedVariant[UnitResult, TradeDiagnosticsDigest, ExecutedPath],
) -> VariantRun:
    """全部の段の結果を、組の実行の結果にまとめる。記録の順は期間ごとに選定区間 → 検証区間。"""
    variant = staged.variant
    units = [
        done
        for fold in staged.folds
        for done in (*fold.trained, *(() if fold.validated is None else (fold.validated,)))
    ]
    path, regimes, diagnostics = staged.path.run, staged.path.regimes, staged.validation
    if (
        any(done.record.unit.variant is not variant for done in units)
        or any(end.key.variant is not variant for end in path.ends)
        or (regimes is not None and regimes.variant is not variant)
        or diagnostics.variant is not variant
    ):
        raise KernelValueError(
            f"the {variant.value} variant run carries records of another variant (D26 §3.5)"
        )
    return VariantRun(
        folds=FoldsRun(
            evidence=tuple(
                FoldEvidence(
                    fold=fold.fold,
                    selection=fold.selection,
                    train_units=fold.train_units,
                    validation=None if fold.validated is None else fold.validated.validation,
                )
                for fold in staged.folds
            ),
            selections=tuple(fold.selection for fold in staged.folds),
            records=tuple(done.record for done in units),
            metrics={done.record.unit: done.metrics for done in units},
            spreads=tuple(done.spread for done in units if done.spread is not None),
        ),
        path=path,
        regimes=regimes,
        trade_diagnostics=diagnostics,
    )


@dataclass(frozen=True, slots=True)
class SearchExecution:
    """`StageWork` の実行の側。束縛の記録を書いた後にだけ実行する。

    台帳・記録票・束縛の記録・集約表・結末記録は書かない（D26 §3.4 の後の注記）。
    """

    prepared: PreparedSearch
    store: SearchRecords
    runner: BacktestRunner
    runs: RunEvaluations
    #: 連続口座の検証経路の区間の run の設定を組み立てる合成の口（D13 §4.7）。
    segments: SegmentPlanner
    #: 局面の付与に使う日足の読み出し。`None` なら局面の成果物は「出せない（理由）」になる。
    daily_bars: DailyBarSource | None = None
    #: 取引の診断に使う 1 分足の読み出し（D44 §6.2）。`None` なら項目 2・3・4 が「出せない」になる。
    minute_bars: MinuteBarSource | None = None
    #: 取引の診断の段の時間の計測（D44 §7.3）。`None` なら測らず、何も出さない。
    stage_timing: StageTiming | None = None

    def run_unit(self, trial: PreparedTrial, unit: TrialUnitKey) -> UnitResult:
        """単位1つ: 開始記録 → run（か再利用）→ 評価（か再利用）→ P4・P5 → 試行記録（§10.5）。"""
        manifest = self.prepared.manifest
        expected_run_id = trial.expected_run_id(unit)
        expected_digest = trial.plan.expected_config_digest(unit)
        self.store.write_trial_start(
            TrialStartRecord(
                experiment_id=manifest.experiment_id, unit=unit, expected_run_id=expected_run_id
            )
        )
        version = manifest.metric_set_version
        checked = self.runs.existing(
            expected_run_id, expected_digest, version, self.prepared.calendar, read_metrics=True
        )
        if isinstance(checked, str):
            # 保存の前に全単位を確かめた（D09 §10.5 の注記）。ここで衝突するのは、その後に別の
            # 書き手が成果物を置いた場合だけで、構造エラーとして止める（中断）。
            raise KernelValueError(
                f"runs/{expected_run_id}/ ({unit.variant.value} fold {unit.fold_index}"
                f" {unit.phase.value} trial {unit.trial_index}) cannot be reused any more:"
                f" {checked} (D09 §10.5)"
            )
        config = trial.run_config(unit)
        if checked is not None:
            result = checked.result
            read: RunManifest | ManifestReadFailure = checked.manifest
            reused = True
        else:
            compiled = trial.compiled
            if compiled is None:  # pragma: no cover - コンパイル拒否の試行は単位を持たない
                raise KernelValueError("a trial rejected by the compiler has no unit to run")
            result = self.runner.run(config, compiled)
            if not isinstance(result, BacktestResult):
                raise KernelValueError("BacktestRunner.run must return a BacktestResult")
            read = self.runs.repository.read_manifest(result.run_id)
            reused = False
        evaluated = self.runs.evaluate(self.prepared, result, read, checked)
        post = (
            run_matches(expected_digest, expected_run_id, result, read),
            check_evaluation_rule(version, evaluated.metric_set_version),
        )
        record = TrialRunRecord(
            experiment_id=manifest.experiment_id,
            unit=unit,
            status=TrialStatus.COMPLETED,
            expected_run_id=expected_run_id,
            run_id=result.run_id,
            run_status=result.status,
            run_reused=reused,
            run_evaluation_id=evaluated.run_evaluation_id.digest,
            evaluation_status=evaluated.status,
            result_digest=evaluated.result_digest,
            outcome_checks=post,
        )
        self.store.write_trial_run(record)
        return UnitResult(
            record=record, metrics=evaluated.metrics, spread=spread_table_use(result, config)
        )

    def record_selection(self, variant: Variant, selection: FoldSelection) -> None:
        """選定記録を保存する（検証区間の単位より前。D09 §7.5）。"""
        self.store.write_selection(variant, selection)

    def run_path(
        self, variant: Variant, selections: Sequence[FoldSelection], boundary: Boundary
    ) -> ExecutedPath:
        """経路の全部の区間と、局面の成果物（研究ポリシーの版 5 以上だけ）。

        局面は経路が終端した直後に書く（D24 §5.2・仮置き 15）。判定の関数には渡さない（決定 134。
        RP5-16）。
        """
        path = self.run_segments(variant, selections, boundary)
        standard = self.prepared.manifest.evaluation_standard
        regimes = (
            self._write_regimes(standard, variant, path)
            if isinstance(standard, EvaluationStandardV5)
            else None
        )
        return ExecutedPath(run=path, regimes=regimes)

    def finish_validation(
        self,
        variant: Variant,
        selections: Sequence[FoldSelection],
        validated: Sequence[UnitResult],
    ) -> TradeDiagnosticsDigest:
        """組の取引の診断の成果物を書き、そのダイジェストを返す（D44 §6.1・§6.2・§7.3）。

        診断の失敗は判定を変えず、成果物に「出せない（理由）」を書く（D44 §6.2 の E3）。診断の段の
        時間（秒）と成果物の大きさ（バイト）だけを、結線された計測の先に渡す（D44 §7.3。成績の値は
        渡さない）。時計は合成が渡したものだけを使う（D01 §2.2 規則 2）。診断が読むのは、
        選んだ試行の検証区間の単位だけである。判定の関数には渡さない（D44 §5.1）。
        """
        timing = self.stage_timing
        started = None if timing is None else timing.clock()
        report = variant_trade_diagnostics(
            variant=variant,
            selections=selections,
            records=[done.record for done in validated],
            repository=self.runs.repository,
            calendar=self.prepared.calendar,
            minute_bars=self.minute_bars,
        )
        size = self.store.write_trade_diagnostics(report)
        if timing is not None and started is not None:
            elapsed = timing.clock() - started
            timing.notice(
                f"取引の診断の段（{variant.value} の組）: {elapsed:.3f} 秒、成果物 {size} バイト"
                "（D44 §7.3）"
            )
        return TradeDiagnosticsDigest(variant=variant, digest=trade_diagnostics_digest(report))

    def run_segments(
        self, variant: Variant, selections: Sequence[FoldSelection], boundary: Boundary
    ) -> PathRun:
        """組の連続口座の検証経路を区間 0 から順に実行する（D13 §4.5〜§4.7 の表 2）。

        カードの経路（`run_path`）と、段の経路（`stage_execution`。局面の成果物は書かない）が使う。

        区間の run を 1 つ終えるごとに `boundary` を呼ぶ（D26 §3.4 の子の表の K2）。

        区間の列は全 fold の選定記録から決める（仮置き 11・14・15）。選んだ試行のある区間は、
        開始記録 → 既存の成果物の確認（無ければ run、一致すれば再利用、一致しない・読めなければ
        構造エラー。仮置き 26）→ 評価 → P4（開始記録と照合）・P5 → 終端の記録の順に進める。
        区間の run が失敗すれば「判定できない」で後ろの区間は実行せず（仮置き 16）、区間の
        終わりの費用を引いた後の残高が 0 以下なら「資金喪失」で終える（仮置き 29）。
        """
        planned = plan_segments(
            self.prepared.split.folds, [selection.selected_trial_index for selection in selections]
        )
        initial = self.prepared.initial_balance(variant)
        balance = initial
        rows: list[PathSegmentRow] = []
        ends: list[PathSegmentEnd] = []
        series: list[Decimal] = []
        trade_count = 0
        end = PathEnd.COMPLETED
        end_segment: int | None = None
        end_reason: str | None = None
        for segment in planned:
            if segment.trial_index is None:
                # 候補なしの区間: 取引せず、残高を現金のまま次へ渡す（仮置き 15。表 2 の E3）。
                rows.append(
                    PathSegmentRow(
                        segment_index=segment.segment_index,
                        fold_indices=segment.fold_indices,
                        trial_index=None,
                        interval=segment.interval,
                        initial_balance=balance,
                        end_balance=balance,
                        carried_boundaries=segment.carried_boundaries,
                        settlement_count=0,
                        settlement_cost=None,
                        trade_count=None,
                        run_id=None,
                        run_reused=None,
                    )
                )
                continue
            done = self._run_segment(variant, segment, balance)
            ends.append(done)
            boundary()
            row = PathSegmentRow(
                segment_index=segment.segment_index,
                fold_indices=segment.fold_indices,
                trial_index=segment.trial_index,
                interval=segment.interval,
                initial_balance=balance,
                end_balance=done.settled_equity if done.succeeded else None,
                carried_boundaries=segment.carried_boundaries,
                settlement_count=len(done.settlement_lines),
                settlement_cost=done.settlement_cost if done.succeeded else None,
                trade_count=done.trade_count if done.succeeded else None,
                run_id=done.run_id,
                run_reused=done.run_reused,
            )
            rows.append(row)
            if not done.succeeded:
                end = PathEnd.INCOMPLETE
                end_segment = segment.segment_index
                end_reason = segment_failure(done)
                break
            settled = done.settled_equity
            if settled is None or done.trade_count is None:  # pragma: no cover - succeeded
                raise KernelValueError("a succeeded segment carries its settled equity")
            equities = equity_series(self.runs.repository, done.run_id)
            if isinstance(equities, str):
                raise KernelValueError(
                    f"the path segment {variant.value} {segment.segment_index}: {equities}"
                    " (D07 §5.6)"
                )
            series.extend(equities)
            series.append(settled.amount)
            trade_count += done.trade_count
            balance = settled
            if settled.amount <= 0:
                end = PathEnd.CAPITAL_LOST
                end_segment = segment.segment_index
                end_reason = (
                    f"the settled balance {settled} at the end of segment"
                    f" {segment.segment_index} is not positive (D13 §4.5。仮置き 29)"
                )
                break
        if end is PathEnd.INCOMPLETE:
            summary = PathSummary(
                segments=tuple(rows),
                end=end,
                end_segment=end_segment,
                end_reason=end_reason,
                metrics=(),
                trade_count=None,
                final_balance=None,
            )
        else:
            summary = PathSummary(
                segments=tuple(rows),
                end=end,
                end_segment=end_segment,
                end_reason=end_reason,
                metrics=path_metrics(initial, series, balance),
                trade_count=trade_count,
                final_balance=balance,
            )
        return PathRun(summary=summary, ends=tuple(ends))

    def _run_segment(
        self, variant: Variant, segment: PlannedSegment, balance: Money
    ) -> PathSegmentEnd:
        """区間 1 つ（表 2 の E2・E4・E5）。

        開始記録 → 既存の成果物 → run → 評価 → P4・P5 → 終端の記録。
        """
        manifest = self.prepared.manifest
        trial_index = segment.trial_index
        if trial_index is None:  # pragma: no cover - 呼び出し側が分ける
            raise KernelValueError("a segment without a candidate has no run")
        trial = self.prepared.trials[trial_index]
        compiled = trial.compiled
        if compiled is None or trial.plan.compiled_ref is None:  # pragma: no cover - 選ばれた試行
            raise KernelValueError("a selected trial has compiled (D09 §7.4)")
        plan = self.segments.plan(variant, compiled, segment.interval, balance)
        if not isinstance(plan, SegmentRunPlan):
            raise KernelValueError("SegmentPlanner.plan must return a SegmentRunPlan")
        config = plan.config
        if (
            config.run_end is not RunEndMode.CLOSE_ALL
            or config.run_interval != segment.interval
            or config.account.initial_balance != balance
            or config.compiled_ref != trial.plan.compiled_ref
        ):
            raise KernelValueError(
                "the segment run configuration must close all at the end of the segment and"
                " start from the passed balance (D13 §4.5)"
            )
        key = PathSegmentKey(variant=variant, segment_index=segment.segment_index)
        start = PathSegmentStart(
            experiment_id=manifest.experiment_id,
            key=key,
            fold_indices=segment.fold_indices,
            trial_index=trial_index,
            compiled_ref=trial.plan.compiled_ref,
            interval=segment.interval,
            initial_balance=balance,
            run_end=config.run_end,
            config_digest=plan.config_digest,
            expected_run_id=plan.expected_run_id,
        )
        self.store.write_path_segment_start(start)
        version = manifest.metric_set_version
        checked = self.runs.existing(
            plan.expected_run_id,
            plan.config_digest,
            version,
            self.prepared.calendar,
            read_metrics=True,
        )
        if isinstance(checked, str):
            # 区間の run の既存の成果物が一致しない・読めない: 構造エラーで中断（仮置き 26）。
            raise KernelValueError(
                f"runs/{plan.expected_run_id}/ (the path segment {variant.value}"
                f" {segment.segment_index}) cannot be reused: {checked} (D13 §4.7 の 3)"
            )
        if checked is not None:
            result = checked.result
            read: RunManifest | ManifestReadFailure = checked.manifest
            reused = True
        else:
            result = self.runner.run(config, compiled)
            if not isinstance(result, BacktestResult):
                raise KernelValueError("BacktestRunner.run must return a BacktestResult")
            read = self.runs.repository.read_manifest(result.run_id)
            reused = False
        evaluated = self.runs.evaluate(self.prepared, result, read, checked)
        post = (
            run_matches(plan.config_digest, plan.expected_run_id, result, read),
            check_evaluation_rule(version, evaluated.metric_set_version),
        )
        summaries = result.summaries
        settled: Money | None = None
        final_balance: Money | None = None
        final_equity: Money | None = None
        lines: tuple[HypotheticalCloseLine, ...] = ()
        trades: int | None = None
        if summaries is not None and evaluated.status is EvaluationStatus.COMPLETED:
            final_balance = balance + summaries.realized
            final_equity = summaries.equity_with_mtm
            # 方式 (ii): 区間の終わりの費用を引いた後の資産 = 残高 + 仮に閉じた損益
            # （仮置き 28、実装 PR の仮置き 45）。
            settled = final_balance + summaries.hypothetical_closed
            lines = summaries.hypothetical_close_lines
            trades = result.trade_count
        end = PathSegmentEnd(
            experiment_id=manifest.experiment_id,
            key=key,
            expected_run_id=plan.expected_run_id,
            run_id=result.run_id,
            run_status=result.status,
            run_reused=reused,
            run_evaluation_id=evaluated.run_evaluation_id.digest,
            evaluation_status=evaluated.status,
            result_digest=evaluated.result_digest,
            final_balance=final_balance,
            final_equity=final_equity,
            settlement_lines=lines,
            settled_equity=settled,
            trade_count=trades,
            outcome_checks=post,
        )
        self.store.write_path_segment_end(end)
        return end

    def _write_regimes(
        self, standard: EvaluationStandardV5, variant: Variant, path: PathRun
    ) -> RegimeDigest:
        """組の局面の成果物を書き、そのダイジェストを返す（D24 §5.2〜§5.4・§9.3、仮置き 15）。

        局面の付与の失敗は判定を変えず、成果物に「出せない（理由）」を書く（D24 §5.2）。読みの
        制限の外への要求（封印・隔離の partition）は構造エラーで止まる（RP5-15）。
        """
        report = path_regime_report(
            variant=variant,
            spec=standard.regimes,
            favored_regimes=self.prepared.favored_regimes,
            summary=path.summary,
            ends=path.ends,
            daily_bars=self.daily_bars,
            calendar=self.prepared.calendar,
            repository=self.runs.repository,
        )
        self.store.write_regimes(report)
        return RegimeDigest(variant=variant, digest=digest(report))
