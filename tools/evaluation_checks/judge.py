"""人工の取引の列から研究ポリシーの判定までの通し（D31 §2。人工の値だけ）。

研究ポリシーは既存の読込（`app.config.research_policy`）で読み、版の登録簿と照合する（D31 の
仮置き 5）。**閾値・fold の決め方・選定の規則・比較の前提（初期残高・1 取引の損失の割合）は読んだ
評価基準から取り、このツールに数を持たない**（受入テスト DC-2）。

1 回の繰り返し（`judge_replicate`）の手順（D31 §2.1 の再現の表）:

1. fold を本物の規則（`splits.generate_folds`）で作り、人工の取引日と取引の列を作る（`generator`）。
2. fold ごとに、全試行の選定の区間の run（独立口座。初期残高から始める）の資産の列を作り、判定に
   使う指標を本物の関数（`metrics` の #17・#18・#20・#21・#23 と件数 #3）で計算する。使わない指標の
   行は入力が無い値なし（D31 の仮置き 12）。
3. 選定を本物の関数（`search.select_trial`）で行い、選んだ試行の検証の区間の run の指標を
   同じく作る。
4. 経路（選んだ試行の検証の区間を残高を引き継いでつないだ 1 本の口座）の区間を本物の規則
   （`path.plan_segments`）で決め、経路の指標（`path.path_metrics`）と取引の集合の要約を作る。
5. 割り引きの入力（経路と選定の区間の試行ごとの日次の収益率。`deflated_sharpe.daily_returns`）と
   近傍の表（`search.grid_neighbors`。1 軸の格子）を作る。
6. 標準と候補の 2 組に同じ値を渡して（D31 の仮置き 9）`build_variant_outcome` →
   `build_search_outcome` で組の判定を出す。

資産は掛け算で動く（決済の日に `資産 ← 資産 × (1 + 損失の割合 × X)`。D31 の仮置き 8）。保有中の
含み損益は持たず、区間末の評価は 0（D31 の仮置き 7）。
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.research_policy import (
    load_research_policy,
    load_research_policy_registry,
    research_policy_path,
    research_policy_registry_path,
    verify_registered,
)
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.money import CurrencyCode, Money, decimal_from_int, kernel_context
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.domain.deflated_downside import (
    DailyReturns,
    DeflatedDownsideInputs,
    TrialDailyReturns,
)
from odyssey_fx.evaluation.domain.deflated_sharpe import daily_returns
from odyssey_fx.evaluation.domain.metrics import (
    METRIC_KINDS,
    CountValue,
    MetricId,
    MetricKind,
    MetricRecord,
    MetricUnavailableReason,
    MetricValue,
    RatioValue,
    TradeOutcome,
    Unavailable,
    annualized_downside_ratio,
    annualized_sharpe_ratio,
    max_drawdown_rate_peak,
    metric_ids_of,
    net_return_rate_closed_out,
    profit_factor,
    trade_outcome,
)
from odyssey_fx.evaluation.domain.path import (
    PathEnd,
    PathSegmentRow,
    PathSummaryV5,
    PathTradeTotals,
    path_metrics,
    plan_segments,
)
from odyssey_fx.evaluation.domain.search import (
    ConditionOutcome,
    DeflatedDownsideResult,
    EvaluationStandardV5,
    FoldEvidence,
    LossSideEvidence,
    ParameterAxis,
    SearchOutcome,
    SearchPlan,
    SearchPlanKind,
    TrainUnitEvaluation,
    TrialStatus,
    ValidationUnitEvaluation,
    build_search_outcome,
    build_variant_outcome,
    grid_neighbors,
    select_trial,
)
from odyssey_fx.evaluation.domain.splits import Fold, generate_folds
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.strategy.declarations.specs import IntValue
from tools.evaluation_checks.generator import (
    Scenario,
    SyntheticCalendar,
    SyntheticTrade,
    generate_trades,
)

__all__ = [
    "METRIC_SET_VERSION",
    "LoadedPolicy",
    "PolicyShapeError",
    "ReplicateInputs",
    "ReplicateJudgement",
    "ReplicateRecord",
    "judge_replicate",
    "load_policy",
    "prepare_replicate",
    "replicate_seed",
    "run_replicates",
    "verdict_hash",
]

#: 第 5 版を指す探索が使う指標集合の版（D24 §8.1 の検査 E11。単位の行は 23 行。D31 §2.2）。
METRIC_SET_VERSION: Final = 4

#: 研究ポリシーの id（`configs/policies/research/` のファイル名の頭）。
POLICY_ID: Final = "research_policy"

#: 人工の結末記録の試行台帳の実行番号（本物の台帳には書かない。D31 §1.3 の 2）。
_LEDGER_EXECUTION: Final = 1

#: 格子の 1 軸の名前（近傍の表を本物の `grid_neighbors` で作るための人工の名前）。
_AXIS_INSTANCE: Final = "synthetic"
_AXIS_PARAMETER: Final = "trial"


class PolicyShapeError(ValueError):
    """研究ポリシーが版 5 以上の形（損失の側の判定）を持たない
    （このツールは版 5 以上だけを測る）。"""


# --- 研究ポリシー -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LoadedPolicy:
    """読んで登録簿と照合した研究ポリシー（版・ダイジェスト・評価基準）。"""

    version: int
    digest: str
    standard: EvaluationStandardV5


def load_policy(repo_root: Path, version: int) -> LoadedPolicy:
    """研究ポリシーの版を既存の読込で読み、版の登録簿と照合する（D31 の仮置き 5）。

    前提のファイルの SHA-256 の照合（`repo_root` を渡す読込）はしない（データの取得の記録などを
    開かないため。登録簿のダイジェストの照合で中身の一致は確かめる）。
    """
    path = research_policy_path(repo_root, POLICY_ID, version)
    policy = load_research_policy(path, policy_id=POLICY_ID, version=version)
    registry = research_policy_registry_path(repo_root)
    verify_registered(policy, load_research_policy_registry(registry), registry_path=registry)
    standard = policy.evaluation_standard
    if not isinstance(standard, EvaluationStandardV5):
        raise PolicyShapeError(
            f"研究ポリシー v{version} は版 5 以上の評価基準（損失の側の判定）を持たない。"
            "見分ける力の検査は版 5 以上の判定だけを通す（D31 §2）"
        )
    return LoadedPolicy(version=version, digest=policy.digest.hex, standard=standard)


# --- run の資産の列と指標 -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Run:
    """人工の run 1 本（独立口座か経路の区間）の資産の列と取引の損益。

    `equities` は `E_0`（始まりの残高）と区間の各取引日の終わりの資産（#17・#23 の材料）。
    `points` は決済ごとの時刻（その取引日の終わり）と決済の後の資産（#20 と経路の材料。同じ日の
    決済は 1 件ずつ点になる）。`profits` は決済の順の取引の損益。
    """

    initial: Decimal
    equities: tuple[Decimal, ...]
    points: tuple[tuple[UtcTime, Decimal], ...]
    profits: tuple[Money, ...]
    day_ends: tuple[UtcTime, ...]

    @property
    def final(self) -> Decimal:
        return self.equities[-1]


def _by_exit(trades: Sequence[SyntheticTrade]) -> dict[int, tuple[SyntheticTrade, ...]]:
    found: dict[int, list[SyntheticTrade]] = {}
    for trade in trades:
        found.setdefault(trade.exit_day, []).append(trade)
    return {day: tuple(items) for day, items in found.items()}


def _run(
    exits: Mapping[int, tuple[SyntheticTrade, ...]],
    days: range,
    calendar: SyntheticCalendar,
    initial: Decimal,
    risk_rate: Decimal,
    currency: CurrencyCode,
) -> _Run:
    """区間の取引日 `days` に入場と決済の両方が入る取引だけで資産を動かす（D31 §3.1）。"""
    equity = initial
    equities = [equity]
    points: list[tuple[UtcTime, Decimal]] = []
    profits: list[Money] = []
    for day in days:
        for trade in exits.get(day, ()):
            if trade.entry_day < days.start:
                # 区間の境目をまたぐ取引は生成器が作らない（D31 の仮置き 7）。
                raise ValueError("a synthetic trade crosses a run boundary (D31 §3.1)")
            with localcontext(kernel_context()):
                profit = equity * risk_rate * trade.outcome_r
                equity = equity + profit
            if equity <= 0:
                raise ValueError("the synthetic account lost its capital (outside D31 §3.1)")
            profits.append(Money(profit, currency))
            points.append((calendar.ends[day], equity))
        equities.append(equity)
    return _Run(
        initial=initial,
        equities=tuple(equities),
        points=tuple(points),
        profits=tuple(profits),
        day_ends=tuple(calendar.ends[day] for day in days),
    )


def _ratio(value: Decimal | MetricUnavailableReason) -> MetricValue:
    if isinstance(value, MetricUnavailableReason):
        return Unavailable(kind=MetricKind.RATIO, reason=value)
    return RatioValue(value)


def _metric_rows(run: _Run, currency: CurrencyCode) -> tuple[MetricRecord, ...]:
    """指標集合 v4 の 23 行。判定に使う指標だけ本物の関数で計算し、他は入力が無い値なし。"""
    zero = Money(decimal_from_int(0), currency)
    computed: dict[MetricId, MetricValue] = {
        MetricId.TRADE_COUNT: CountValue(len(run.profits)),
        MetricId.ANNUALIZED_SHARPE_RATIO: _ratio(annualized_sharpe_ratio(run.equities)),
        MetricId.PROFIT_FACTOR: _ratio(profit_factor(run.profits)),
        # #20 は資産の点の列（初期残高と決済ごとの資産）に当てる。日の終わりだけに間引くと、同じ
        # 日の複数の決済の途中の下落を落とす（D31 §2.2）。
        MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK: _ratio(
            max_drawdown_rate_peak([run.initial, *(value for _, value in run.points)])
        ),
        MetricId.NET_RETURN_RATE_CLOSED_OUT: _ratio(
            net_return_rate_closed_out(
                Money(run.final, currency), zero, Money(run.initial, currency)
            )
        ),
        MetricId.ANNUALIZED_DOWNSIDE_RATIO: _ratio(annualized_downside_ratio(run.equities)),
    }
    return tuple(
        MetricRecord(
            metric_id=metric,
            value=computed[metric]
            if metric in computed
            else Unavailable(
                kind=METRIC_KINDS[metric], reason=MetricUnavailableReason.INPUT_NOT_AVAILABLE
            ),
        )
        for metric in metric_ids_of(METRIC_SET_VERSION)
    )


def _daily(run: _Run) -> DailyReturns:
    found = daily_returns(run.initial, run.points, run.day_ends)
    return MetricUnavailableReason.UNDEFINED_DENOMINATOR if found is None else found


def _unit_digest(seed: int, phase: str, fold_index: int, trial_index: int) -> ContentDigest:
    payload = f"{seed}:{phase}:{fold_index}:{trial_index}".encode()
    return ContentDigest(algorithm="sha256", hex=hashlib.sha256(payload).hexdigest())


def _train_unit(
    seed: int, fold_index: int, trial_index: int, rows: tuple[MetricRecord, ...]
) -> TrainUnitEvaluation:
    return TrainUnitEvaluation(
        fold_index=fold_index,
        trial_index=trial_index,
        status=TrialStatus.COMPLETED,
        run_status=RunStatus.COMPLETED,
        run_evaluation_id=_unit_digest(seed, "train", fold_index, trial_index),
        evaluation_status=EvaluationStatus.COMPLETED,
        post_run_checks_passed=True,
        metrics=rows,
    )


def _validation_unit(
    seed: int, fold_index: int, trial_index: int, rows: tuple[MetricRecord, ...]
) -> ValidationUnitEvaluation:
    return ValidationUnitEvaluation(
        fold_index=fold_index,
        trial_index=trial_index,
        status=TrialStatus.COMPLETED,
        run_status=RunStatus.COMPLETED,
        run_evaluation_id=_unit_digest(seed, "validation", fold_index, trial_index),
        evaluation_status=EvaluationStatus.COMPLETED,
        post_run_checks_passed=True,
        metrics=rows,
    )


def _neighbors(trial_count: int) -> tuple[tuple[int, ...], ...]:
    """1 軸の格子の近傍の表（本物の `grid_neighbors`。D31 の仮置き 10）。"""
    axis = ParameterAxis(
        instance_id=_AXIS_INSTANCE,
        parameter=_AXIS_PARAMETER,
        values=tuple(IntValue(index) for index in range(trial_count)),
    )
    plan = SearchPlan(kind=SearchPlanKind.GRID, axes=(axis,), max_trials=trial_count)
    return grid_neighbors(plan)


# --- 経路 ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Path:
    summary: PathSummaryV5
    returns: DailyReturns


def _path(
    folds: Sequence[Fold],
    evidence: Sequence[FoldEvidence],
    exits: Sequence[Mapping[int, tuple[SyntheticTrade, ...]]],
    calendar: SyntheticCalendar,
    initial: Decimal,
    risk_rate: Decimal,
    currency: CurrencyCode,
) -> _Path:
    """選んだ試行の検証の区間を残高を引き継いでつないだ経路（D13 §4.5・§4.6 の形）。"""
    segments = plan_segments(folds, [item.selection.selected_trial_index for item in evidence])
    balance = initial
    rows: list[PathSegmentRow] = []
    points: list[tuple[UtcTime, Decimal]] = []
    profits: list[Money] = []
    for segment in segments:
        start = balance
        trade_count: int | None = None
        if segment.trial_index is not None:
            run = _run(
                exits[segment.trial_index],
                calendar.indices(segment.interval),
                calendar,
                balance,
                risk_rate,
                currency,
            )
            balance = run.final
            points.extend(run.points)
            profits.extend(run.profits)
            trade_count = len(run.profits)
        rows.append(
            PathSegmentRow(
                segment_index=segment.segment_index,
                fold_indices=segment.fold_indices,
                trial_index=segment.trial_index,
                interval=segment.interval,
                initial_balance=Money(start, currency),
                end_balance=Money(balance, currency),
                carried_boundaries=segment.carried_boundaries,
                settlement_count=0,
                settlement_cost=None,
                trade_count=trade_count,
                run_id=None,
                run_reused=None,
            )
        )
    whole = Interval(start=segments[0].interval.start, end=segments[-1].interval.end)
    days = calendar.indices(whole)
    day_ends = tuple(calendar.ends[day] for day in days)
    # 経路の資産の系列は決済ごとの資産の点（同じ日の複数の決済の途中の下落も落とさない。D31 §2.2、
    # D07 §5.6）。`path_metrics` が初期残高を先頭に置く。
    series = [value for _, value in points]
    wins = decimal_from_int(0)
    losses = decimal_from_int(0)
    win_count = 0
    loss_count = 0
    with localcontext(kernel_context()):
        for profit in profits:
            outcome = trade_outcome(profit)
            if outcome is TradeOutcome.WIN:
                wins = wins + profit.amount
                win_count += 1
            elif outcome is TradeOutcome.LOSS:
                losses = losses + abs(profit.amount)
                loss_count += 1
    final = Money(balance, currency)
    summary = PathSummaryV5(
        segments=tuple(rows),
        end=PathEnd.COMPLETED,
        end_segment=None,
        end_reason=None,
        metrics=path_metrics(Money(initial, currency), series, final),
        trade_count=len(profits),
        final_balance=final,
        trades=PathTradeTotals(
            wins=Money(wins, currency),
            losses=Money(losses, currency),
            closed_count=len(profits),
            settlement_count=0,
            win_count=win_count,
            loss_count=loss_count,
        ),
    )
    found = daily_returns(initial, points, day_ends)
    returns: DailyReturns = (
        MetricUnavailableReason.UNDEFINED_DENOMINATOR if found is None else found
    )
    return _Path(summary=summary, returns=returns)


# --- 1 回の繰り返し -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ReplicateRecord:
    """1 回の繰り返しで残すこと（D31 §4.1。すべて人工の値）。"""

    scenario: str
    replicate: int
    seed: int
    combined_verdict: str
    standard_verdict: str
    candidate_verdict: str
    profitability: str
    evidence: str
    hold: bool | None
    failed_conditions: tuple[str, ...]
    shortfalls: tuple[str, ...]
    deflated_probability: str | None
    path_net_return: str | None
    validation_trades: int
    selected_trials: tuple[int | None, ...]

    def as_row(self) -> dict[str, object]:
        """`replicates.jsonl` の 1 行の形（JSON にそのまま書ける値だけ）。"""
        return {
            "scenario": self.scenario,
            "replicate": self.replicate,
            "seed": self.seed,
            "combined_verdict": self.combined_verdict,
            "standard_verdict": self.standard_verdict,
            "candidate_verdict": self.candidate_verdict,
            "profitability": self.profitability,
            "evidence": self.evidence,
            "hold": self.hold,
            "failed_conditions": list(self.failed_conditions),
            "shortfalls": list(self.shortfalls),
            "deflated_probability": self.deflated_probability,
            "path_net_return": self.path_net_return,
            "validation_trades": self.validation_trades,
            "selected_trials": list(self.selected_trials),
        }


@dataclass(frozen=True, slots=True)
class ReplicateJudgement:
    """1 回の繰り返しの判定（本物の結末記録の探索の項目）と、残す行。"""

    outcome: SearchOutcome
    record: ReplicateRecord


def _record(
    scenario: Scenario,
    replicate: int,
    seed: int,
    outcome: SearchOutcome,
    evidence: Sequence[FoldEvidence],
) -> ReplicateRecord:
    standard = outcome.variants.standard
    failed = sorted(
        {
            f"{item.scope.value}:{item.metric.value}"
            for item in standard.condition_results
            if item.outcome is ConditionOutcome.NOT_MET
        }
    )
    shortfalls = sorted(
        {
            item.kind.value if item.metric is None else f"{item.kind.value}:{item.metric.value}"
            for item in standard.shortfalls
        }
    )
    probability = next(
        (
            item.observed
            for item in standard.condition_results
            if isinstance(item, DeflatedDownsideResult)
        ),
        None,
    )
    net = standard.path.metric(MetricId.NET_RETURN_RATE)
    trades = 0
    for item in evidence:
        if item.validation is not None:
            value = item.validation.value_of(MetricId.TRADE_COUNT)
            if isinstance(value, CountValue):
                trades += value.count
    return ReplicateRecord(
        scenario=scenario.name,
        replicate=replicate,
        seed=seed,
        combined_verdict=outcome.combined.verdict.value,
        standard_verdict=outcome.variants.standard.verdict.value,
        candidate_verdict=dict(outcome.variants.items())[Variant.CANDIDATE].verdict.value,
        profitability=standard.profitability.value,
        evidence=standard.evidence.value,
        hold=outcome.combined.hold,
        failed_conditions=tuple(failed),
        shortfalls=tuple(shortfalls),
        deflated_probability=None if probability is None else str(probability),
        path_net_return=str(net.ratio) if isinstance(net, RatioValue) else None,
        validation_trades=trades,
        selected_trials=tuple(item.selection.selected_trial_index for item in evidence),
    )


@dataclass(frozen=True, slots=True)
class ReplicateInputs:
    """1 回の繰り返しで判定の関数に渡す入力（D31 §2.1。受入テスト DC-9・DC-10 が中を見る）。

    `trials` は試行ごとの人工の取引の列（評価範囲の全体で 1 本）、`evidence` は fold ごとの選定の
    記録と単位の指標の行、`path` は経路の要約、`loss_side` は近傍の表と割り引きの入力。
    """

    folds: tuple[Fold, ...]
    calendar: SyntheticCalendar
    trials: tuple[tuple[SyntheticTrade, ...], ...]
    evidence: tuple[FoldEvidence, ...]
    path: PathSummaryV5
    loss_side: LossSideEvidence


def prepare_replicate(
    standard: EvaluationStandardV5, scenario: Scenario, *, seed: int
) -> ReplicateInputs:
    """1 回の繰り返しの判定の入力を作る（D31 §2.1 の手順 1〜5）。"""
    if not isinstance(standard, EvaluationStandardV5):
        raise PolicyShapeError("judge_replicate requires an EvaluationStandardV5 (D31 §2)")
    if not isinstance(scenario, Scenario):
        raise TypeError("judge_replicate requires a Scenario")
    folds = generate_folds(standard.split)
    if not folds:
        raise ValueError("the research policy yields no fold")
    decline = scenario.decline_from_fold
    if decline is not None and decline >= len(folds):
        raise ValueError(f"decline_from_fold {decline} is not a fold (there are {len(folds)})")
    calendar = SyntheticCalendar.of(standard.split.range)
    boundaries = [
        moment
        for fold in folds
        for moment in (fold.train.start, fold.train.end, fold.validation.start, fold.validation.end)
    ]
    trials = generate_trades(
        scenario,
        calendar,
        boundaries=boundaries,
        change_point=None if decline is None else folds[decline].validation.start,
        rng=random.Random(seed),
    )
    exits = [_by_exit(items) for items in trials]
    basis = standard.comparison_basis
    currency = CurrencyCode(basis.currency)
    initial = basis.initial_balance
    risk_rate = basis.trial_risk_rate

    evidence: list[FoldEvidence] = []
    trial_returns: list[TrialDailyReturns] = []
    for fold in folds:
        train_days = calendar.indices(fold.train)
        units: list[TrainUnitEvaluation] = []
        for trial in range(scenario.trial_count):
            run = _run(exits[trial], train_days, calendar, initial, risk_rate, currency)
            units.append(_train_unit(seed, fold.fold_index, trial, _metric_rows(run, currency)))
            trial_returns.append(
                TrialDailyReturns(
                    fold_index=fold.fold_index, trial_index=trial, returns=_daily(run)
                )
            )
        selection = select_trial(fold.fold_index, standard.selection, units)
        validation: ValidationUnitEvaluation | None = None
        chosen = selection.selected_trial_index
        if chosen is not None:
            run = _run(
                exits[chosen],
                calendar.indices(fold.validation),
                calendar,
                initial,
                risk_rate,
                currency,
            )
            validation = _validation_unit(
                seed, fold.fold_index, chosen, _metric_rows(run, currency)
            )
        evidence.append(
            FoldEvidence(
                fold=fold, selection=selection, train_units=tuple(units), validation=validation
            )
        )

    path = _path(folds, evidence, exits, calendar, initial, risk_rate, currency)
    loss_side = LossSideEvidence(
        neighbors=_neighbors(scenario.trial_count),
        deflated=DeflatedDownsideInputs(
            path_returns=path.returns,
            trial_count=scenario.trial_count,
            trials=tuple(trial_returns),
        ),
    )
    return ReplicateInputs(
        folds=tuple(folds),
        calendar=calendar,
        trials=trials,
        evidence=tuple(evidence),
        path=path.summary,
        loss_side=loss_side,
    )


def judge_replicate(
    standard: EvaluationStandardV5, scenario: Scenario, *, seed: int, replicate: int = 0
) -> ReplicateJudgement:
    """1 回の繰り返し: 人工の取引の列を作り、判定まで通す（D31 §2.1）。"""
    inputs = prepare_replicate(standard, scenario, seed=seed)
    # 標準と候補の 2 組に同じ値を渡す（D31 の仮置き 9）。
    standard_outcome = build_variant_outcome(
        standard, Variant.STANDARD, inputs.evidence, inputs.path, inputs.loss_side
    )
    candidate_outcome = build_variant_outcome(
        standard, Variant.CANDIDATE, inputs.evidence, inputs.path, inputs.loss_side
    )
    outcome = build_search_outcome(standard_outcome, candidate_outcome, _LEDGER_EXECUTION)
    return ReplicateJudgement(
        outcome=outcome, record=_record(scenario, replicate, seed, outcome, inputs.evidence)
    )


# --- 繰り返しと再現の照合 -----------------------------------------------------------------


def replicate_seed(base_seed: int, scenario_index: int, replicate: int) -> int:
    """繰り返しの seed（基の seed・組の番号・繰り返しの番号から決める。D31 の仮置き 13）。"""
    for label, value in (
        ("base_seed", base_seed),
        ("scenario_index", scenario_index),
        ("replicate", replicate),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{label} must be an int >= 0")
    payload = f"{base_seed}:{scenario_index}:{replicate}".encode()
    return int.from_bytes(hashlib.sha256(payload).digest()[:8], "big")


def run_replicates(
    standard: EvaluationStandardV5,
    scenario: Scenario,
    *,
    scenario_index: int,
    replicates: int,
    base_seed: int = 0,
) -> tuple[ReplicateRecord, ...]:
    """1 つの組を `replicates` 回繰り返す（繰り返しの番号の順）。"""
    if isinstance(replicates, bool) or not isinstance(replicates, int) or replicates < 1:
        raise ValueError("replicates must be an int >= 1")
    return tuple(
        judge_replicate(
            standard,
            scenario,
            seed=replicate_seed(base_seed, scenario_index, index),
            replicate=index,
        ).record
        for index in range(replicates)
    )


def verdict_hash(records: Sequence[ReplicateRecord]) -> str:
    """判定の列のハッシュ（全繰り返しの組の判定を順に並べた SHA-256。D31 §6.1、DC-1）。"""
    joined = "\n".join(item.combined_verdict for item in records)
    return hashlib.sha256(joined.encode()).hexdigest()
