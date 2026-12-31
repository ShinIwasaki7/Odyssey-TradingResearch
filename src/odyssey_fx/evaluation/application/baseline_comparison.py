"""基準との比べの材料を run の成果物から組み立てる（D45 §5.3・§7.1・§14、実装 A-3）。

探索の実験の組 1 つについて、比べの材料（`domain.baseline_comparison.PathProfile`）を作る。カードの
実験は実行の終わりに自分の組の結果から、基準の実験は保存済みの成果物から、**同じ関数**で作る（同じ量を
2 通りに作らない）。どれも保存済みの run の判断履歴を読むだけで、run も評価もしない。

- 経路の 5 つの項目: 経路の純収益率・経路の最大ドローダウン率（経路の要約の指標）、年率化下側
  偏差比率（#23 の式を経路の日ごとの資産に当てる。`metrics.annualized_downside_ratio`）、経路の
  プロフィットファクター（経路の取引の集合の要約の `W ÷ L`。研究ポリシーの版 5 以上の経路の要約
  だけが持つ。`PROFIT_FACTOR` の条件と同じ値。D24 §3.3）、取引件数（経路の要約の件数）。
- fold ごとの 5 つの項目: 各 fold の選ばれた試行の検証区間の run の指標（保存した指標の値をそのまま
  使う。計算し直さない）。
- 取引日ごとの点: #17 と同じ日次の作り方（取引日の終わり以前で最後の資産。無ければ前日を持ち越す。
  `loss_side.path_daily_returns` と同じ点の並べ方）と、その取引日のどこかで建玉を持っていたか
  （完了取引の入場から決済まで、区間の終わりに残った建玉は入場から区間の終わりまで）。系列は保存しない。

基準の実験は、合成が渡す口（`BaselineSource`）が鍵（D45 §5.2）で探して、材料か「無い理由」を返す。
比べの成果物は判定に使わない（決定 D45-8）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Protocol

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import decimal_from_int, kernel_context
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.application.evaluate_run import equity_points, segment_trade_facts
from odyssey_fx.evaluation.application.ports import ResultRepository
from odyssey_fx.evaluation.domain.baseline_comparison import (
    BASELINE_COMPARISON_SCHEMA_VERSION,
    COMPARED_METRICS,
    BaselineComparisonReport,
    BaselineKeyView,
    BaselineState,
    DayPoint,
    PathProfile,
    ProfileValue,
    ValueMissing,
    compare_profiles,
)
from odyssey_fx.evaluation.domain.metrics import (
    CountValue,
    MetricId,
    MetricRecord,
    MetricUnavailableReason,
    RatioValue,
    Unavailable,
    annualized_downside_ratio,
)
from odyssey_fx.evaluation.domain.path import PathEnd, PathSegmentEnd, PathSummary, PathSummaryV5
from odyssey_fx.evaluation.domain.search import FoldSelection, TrialPhase, TrialUnitKey
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.marketdata.domain.calendar import TradingCalendar, trading_day_ends

__all__ = [
    "BaselineFound",
    "BaselineMissing",
    "BaselineSource",
    "baseline_report",
    "path_downside_ratio",
    "path_profile",
    "unavailable_report",
]


@dataclass(frozen=True, slots=True)
class BaselineFound:
    """鍵の一致する基準の実験の組 1 つの材料（合成の口が返す）。"""

    key: BaselineKeyView
    git_commit: str
    profile: PathProfile


@dataclass(frozen=True, slots=True)
class BaselineMissing:
    """基準と比べられない理由（合成の口が返す）。`state` は `COMPARED` 以外。"""

    key: BaselineKeyView
    state: BaselineState
    detail: str

    def __post_init__(self) -> None:
        if self.state is BaselineState.COMPARED:
            raise KernelValueError("BaselineMissing.state must not be COMPARED")


class BaselineSource(Protocol):
    """カードの実験の鍵（D45 §5.2）に当たる基準の実験を探す口（合成が渡す）。

    `lookup` は組 1 つについて、基準の材料か無い理由を返す。読めないときも例外を投げずに
    `BaselineMissing`（`UNAVAILABLE` か `NOT_MADE`）を返す（カードの実行を止めない。仮置き 15 の
    決定）。`key` はカードの実験から作った基準の鍵（比べられないときも表に出す）。
    """

    @property
    def key(self) -> BaselineKeyView: ...

    def lookup(self, variant: Variant) -> BaselineFound | BaselineMissing: ...


def _metric_value(value: object) -> ProfileValue:
    if isinstance(value, RatioValue):
        return value.ratio
    if isinstance(value, CountValue):
        return decimal_from_int(value.count)
    if isinstance(value, Unavailable):
        return value.reason.value
    return ValueMissing.NOT_RECORDED.value


def _unit_values(
    records: Sequence[MetricRecord] | None,
) -> tuple[tuple[MetricId, ProfileValue], ...]:
    found = {} if records is None else {record.metric_id: record.value for record in records}
    missing = ValueMissing.NOT_RECORDED.value
    return tuple(
        (metric, _metric_value(found[metric]) if metric in found else missing)
        for metric in COMPARED_METRICS
    )


def _held(spans: Sequence[tuple[UtcTime, UtcTime]], start: UtcTime, end: UtcTime) -> bool:
    """取引日 `(start, end]` のどこかで建玉を持っていたか（入場 < 日の終わり、決済 > 日の始め）。"""
    return any(entry < end and exit_at > start for entry, exit_at in spans)


def _days(
    summary: PathSummary,
    ends: Mapping[int, PathSegmentEnd],
    repository: ResultRepository,
    calendar: TradingCalendar | None,
) -> tuple[tuple[DayPoint, ...], tuple[Decimal, ...]] | str:
    """経路の取引日ごとの点と、`E_0, E_1, …, E_T`（#23 の入力）。作れなければ理由の符号。"""
    if summary.end is PathEnd.INCOMPLETE or not summary.segments:
        return ValueMissing.PATH_INCOMPLETE.value
    if calendar is None:
        return MetricUnavailableReason.INPUT_NOT_AVAILABLE.value
    points: list[tuple[UtcTime, Decimal]] = []
    spans: list[tuple[UtcTime, UtcTime]] = []
    for row in summary.segments:
        if row.trial_index is None:
            continue
        end = ends.get(row.segment_index)
        if end is None or end.settled_equity is None:
            raise KernelValueError(f"the path segment {row.segment_index} has no settled equity")
        read = equity_points(repository, end.run_id)
        if isinstance(read, str):
            raise KernelValueError(f"the path segment {row.segment_index}: {read} (D45 §5.3)")
        points.extend(read)
        points.append((row.interval.end, end.settled_equity.amount))
        facts = segment_trade_facts(repository, end.run_id)
        if isinstance(facts, str):
            raise KernelValueError(f"the path segment {row.segment_index}: {facts} (D45 §5.3)")
        spans.extend((trade.entry_at.time, trade.exit_at.time) for trade in facts.closed_trades)
        spans.extend((entry.entry_at, row.interval.end) for entry in facts.open_entries)
    points.sort(key=lambda item: item[0])
    interval = Interval(
        start=summary.segments[0].interval.start, end=summary.segments[-1].interval.end
    )
    day_ends = trading_day_ends(calendar, interval)
    if day_ends is None:
        return MetricUnavailableReason.INPUT_NOT_AVAILABLE.value
    initial = summary.segments[0].initial_balance.amount
    equities = [initial]
    position = 0
    current = initial
    for day_end in day_ends:
        while position < len(points) and points[position][0] <= day_end:
            current = points[position][1]
            position += 1
        equities.append(current)
    days: list[DayPoint] = []
    start = interval.start
    with localcontext(kernel_context()):
        for index, day_end in enumerate(day_ends):
            previous = equities[index]
            if previous == 0:
                return MetricUnavailableReason.UNDEFINED_DENOMINATOR.value
            days.append(
                DayPoint(
                    day_end=day_end,
                    daily_return=equities[index + 1] / previous - decimal_from_int(1),
                    held=_held(spans, start, day_end),
                )
            )
            start = day_end
    return tuple(days), tuple(equities)


def _profit_factor(summary: PathSummary) -> ProfileValue:
    if not isinstance(summary, PathSummaryV5) or summary.trades is None:
        return ValueMissing.NOT_RECORDED.value
    totals = summary.trades
    if totals.trade_count == 0:
        return MetricUnavailableReason.NO_TRADES.value
    if totals.losses.amount == 0:
        return MetricUnavailableReason.UNDEFINED_DENOMINATOR.value
    with localcontext(kernel_context()):
        return totals.wins.amount / totals.losses.amount


def _downside_of(days: tuple[tuple[DayPoint, ...], tuple[Decimal, ...]] | str) -> ProfileValue:
    """日ごとの点と資産（`_days` の戻り値）から、年率化下側偏差比率か、値が無い理由の符号。"""
    if isinstance(days, str):
        return days
    found = annualized_downside_ratio(days[1])
    return found if isinstance(found, Decimal) else found.value


def path_downside_ratio(
    summary: PathSummary,
    ends: Mapping[int, PathSegmentEnd],
    repository: ResultRepository,
    calendar: TradingCalendar | None,
) -> ProfileValue:
    """経路の年率化下側偏差比率（`path_profile` の値と同じ計算。段の比較の表も使う。D45 §21）。

    `ends` は区間の番号ごとの終端の記録。経路の区間の run の資産・取引が読めないときは
    `KernelValueError`。
    """
    return _downside_of(_days(summary, ends, repository, calendar))


def path_profile(
    *,
    variant: Variant,
    summary: PathSummary,
    ends: Mapping[int, PathSegmentEnd],
    selections: Sequence[FoldSelection],
    metrics: Mapping[TrialUnitKey, Sequence[MetricRecord]],
    repository: ResultRepository,
    calendar: TradingCalendar | None,
) -> PathProfile:
    """組 1 つの比べの材料を作る（D45 §5.3。実装 A-3 の仮置き: fold ごとの値と重なりの日の数え方）。

    経路の区間の run の資産・取引が読めないときは構造エラー（`KernelValueError`。呼び出し側が
    「出せない（理由）」の成果物にする）。
    """
    if not isinstance(summary, PathSummary):
        raise KernelValueError("path_profile requires a PathSummary")
    incomplete = summary.end is PathEnd.INCOMPLETE
    days = _days(summary, ends, repository, calendar)
    points: tuple[DayPoint, ...] | str = days if isinstance(days, str) else days[0]
    values: dict[MetricId, ProfileValue] = {
        MetricId.NET_RETURN_RATE: _metric_value(summary.metric(MetricId.NET_RETURN_RATE)),
        MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK: _metric_value(
            summary.metric(MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK)
        ),
        MetricId.ANNUALIZED_DOWNSIDE_RATIO: _downside_of(days),
        MetricId.PROFIT_FACTOR: _profit_factor(summary),
        MetricId.TRADE_COUNT: ValueMissing.NOT_RECORDED.value
        if summary.trade_count is None
        else decimal_from_int(summary.trade_count),
    }
    if incomplete:
        values = {metric: ValueMissing.PATH_INCOMPLETE.value for metric in values}
    folds: list[tuple[int, tuple[tuple[MetricId, ProfileValue], ...]]] = []
    for selection in sorted(selections, key=lambda item: item.fold_index):
        trial = selection.selected_trial_index
        if trial is None:
            folds.append(
                (
                    selection.fold_index,
                    tuple((metric, ValueMissing.NO_SELECTION.value) for metric in COMPARED_METRICS),
                )
            )
            continue
        unit = TrialUnitKey(
            variant=variant,
            fold_index=selection.fold_index,
            phase=TrialPhase.VALIDATION,
            trial_index=trial,
        )
        folds.append((selection.fold_index, _unit_values(metrics.get(unit))))
    return PathProfile(
        path=tuple((metric, values[metric]) for metric in COMPARED_METRICS),
        folds=tuple(folds),
        days=points,
    )


def baseline_report(
    variant: Variant, card: PathProfile, found: BaselineFound | BaselineMissing
) -> BaselineComparisonReport:
    """組 1 つの基準との比べの成果物（D45 §5.3・§7.1）。"""
    if isinstance(found, BaselineMissing):
        return BaselineComparisonReport(
            schema_version=BASELINE_COMPARISON_SCHEMA_VERSION,
            variant=variant,
            state=found.state,
            detail=found.detail,
            key=found.key,
            baseline_git_commit=None,
            path=(),
            folds=(),
            daily=None,
        )
    if not isinstance(found, BaselineFound):
        raise KernelValueError("baseline_report requires a BaselineFound or BaselineMissing")
    path, folds, daily = compare_profiles(card, found.profile)
    return BaselineComparisonReport(
        schema_version=BASELINE_COMPARISON_SCHEMA_VERSION,
        variant=variant,
        state=BaselineState.COMPARED,
        detail=None,
        key=found.key,
        baseline_git_commit=found.git_commit,
        path=path,
        folds=folds,
        daily=daily,
    )


def unavailable_report(
    variant: Variant, key: BaselineKeyView, detail: str
) -> BaselineComparisonReport:
    """カードの側の材料を作れなかったときの成果物（「出せない（理由）」。判定は変わらない）。"""
    return BaselineComparisonReport(
        schema_version=BASELINE_COMPARISON_SCHEMA_VERSION,
        variant=variant,
        state=BaselineState.UNAVAILABLE,
        detail=detail,
        key=key,
        baseline_git_commit=None,
        path=(),
        folds=(),
        daily=None,
    )
