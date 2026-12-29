"""連続口座の検証経路（D13 §3.2・§4.3〜§4.7、D09 §6.4・§10.3・§10.6 の 2026-10-21 改訂）。

決定 D13-4 (a)・D13-5 (b)・D13-22 (a)・D13-23 (a)・D13-25 (a)、仮置き 6・11・14〜20・25・26・
28・29、実装 PR の仮置き 45・48・50（2026-10-22 の人間の決定）。

- **経路の区間**（`plan_segments`）: 組ごとに、全 fold の選定記録がそろった後に、隣り合う fold の
  選定記録の `trial_index` が等しい間は 1 つの区間にまとめ（仮置き 14）、候補なしの fold は単独の
  区間にする（仮置き 15）。1 つの区間は 1 本の run（D13-22 (a)）で、区間の中の fold の境目は run の
  途中の時刻にすぎない（建玉・注文はそのまま続く）。
- **区間の終わりの決済**（実装 PR の仮置き 45: 方式 (ii) 仮に閉じた損益で決める）: 区間の run の
  末尾の3集計の `hypothetical_closed`（建玉ごとの明細つき）で、区間の終わりの**費用を引いた後の
  資産** = 台帳の残高 + 仮に閉じた損益（手数料・滑りを引いた後）を求め、経路の資産の系列のその
  区間の最後の点と、次の区間に渡す残高の両方にする（仮置き 28）。
- **資金喪失**（仮置き 29）: 区間の終わりの費用を引いた後の残高が 0 以下なら、次の区間を始めず
  経路を `CAPITAL_LOST` で終える。
- **経路の指標**（D07 §5.6）: 全体の純収益率（最後の残高 ÷ 最初の残高 − 1）と、全体の最大
  ドローダウン率（区間の資産の系列をつなぎ、最高値を持ち越して #20 の式を当てる）。
- **経路の取引の集合と恒等式**（研究ポリシー第 5 版の設計 D24 §3.3、仮置き 4・14。実装 PR 4-1）:
  各区間の run の完了取引（取引損益。入場の費用込み）と、各区間の終わりに仮に閉じた建玉（仮決済
  の損益（決済の費用を引いた後）− その建玉の入場の費用）を 1 つの集合にする（`path_trade_set`）。
  1 件の損益の和は、区間ごとに「区間の終わりの費用を引いた後の資産 − 区間の初期残高」に、経路の
  全体で「経路の最後の残高 − 初期残高」に等しい。破れたら構造エラー（`KernelValueError`）で止める。
  割り切れない値（円への率、割り算で作ったスワップ）が損益に入ると、有効 28 桁の丸めで末尾だけが
  違いうるので、差が許す差（`allowed_rounding_gap`。D57 §3.1）を超えたときだけ破れたとみなす。
  この集合は経路の `PROFIT_FACTOR`（乗算の形。判定は実装 PR 4-2）の入力である。

ここは純粋関数と記録の型だけを持つ。区間の run の実行・評価・記録の保存は
`evaluation.application.search_execution` が行う。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
from enum import Enum
from typing import TYPE_CHECKING, Final

from odyssey_fx.backtest.domain.policies import RunEndMode
from odyssey_fx.backtest.trace.result import HypotheticalCloseLine, RunStatus
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId, PositionId, RunId
from odyssey_fx.common.money import CurrencyCode, Money, decimal_from_int, kernel_context
from odyssey_fx.common.refs import CompiledStrategyRef, ConfigDigest, ContentDigest
from odyssey_fx.common.time import Interval
from odyssey_fx.evaluation.domain.metrics import (
    MetricId,
    MetricKind,
    MetricUnavailableReason,
    MetricValue,
    RatioValue,
    TradeRecord,
    Unavailable,
    max_drawdown_rate_peak,
    ratio_of,
    trade_profit,
)
from odyssey_fx.evaluation.domain.splits import Fold
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.evaluation.domain.variant import Variant

if TYPE_CHECKING:  # pragma: no cover - 型検査のためだけの参照（循環を避けて使う時点で引く）
    from odyssey_fx.evaluation.domain.research_policy import PolicyCheckResult

__all__ = [
    "PATH_METRICS",
    "PathEnd",
    "PathSegmentEnd",
    "PathSegmentKey",
    "PathSegmentRow",
    "PathSegmentStart",
    "PathSummary",
    "PathSummaryV5",
    "PathTrade",
    "PathTradeKind",
    "PathTradeSet",
    "PathTradeTotals",
    "PlannedSegment",
    "SegmentTrades",
    "SettledPosition",
    "allowed_rounding_gap",
    "path_metrics",
    "path_trade_set",
    "plan_segments",
    "rounding_gap_text",
]

#: 経路の条件に書ける指標（D07 §5.6 が経路に定義した指標。実装 PR の仮置き 64）。
PATH_METRICS: Final[frozenset[MetricId]] = frozenset(
    {MetricId.NET_RETURN_RATE, MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK}
)

#: 区間の run の事後検査（区間の開始記録と照合する P4 と、今のままの P5。D13 §4.7 の 2）。
_SEGMENT_POST_RUN_CHECKS: Final = ("run_matches_preregistration", "evaluation_rule_matches")


def _policy_result_type() -> type:
    """`PolicyCheckResult`（`domain.research_policy` は `domain.search` を import し、`search` は
    本モジュールを import するので、循環を避けて使う時点で引く）。"""
    from odyssey_fx.evaluation.domain.research_policy import PolicyCheckResult

    return PolicyCheckResult


def _require_index(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise KernelValueError(f"{label} must be an int >= 0, got {value!r}")
    return value


class PathEnd(Enum):
    """経路の終端（D13 §4.6 の表 2 の終端の状態。仮置き 16・29、実装 PR の仮置き 50）。"""

    #: 全区間を実行し終えた。
    COMPLETED = "COMPLETED"
    #: 区間の run が失敗した（判定できない。後ろの区間は実行しない。仮置き 16）。
    INCOMPLETE = "INCOMPLETE"
    #: 区間の終わりの費用を引いた後の残高が 0 以下（資金喪失。仮置き 29）。
    CAPITAL_LOST = "CAPITAL_LOST"


@dataclass(frozen=True, slots=True)
class PathSegmentKey:
    """経路の区間の run を指す鍵 `(variant, segment_index)`（D13 §4.5、仮置き 19）。"""

    variant: Variant
    segment_index: int

    def __post_init__(self) -> None:
        if not isinstance(self.variant, Variant):
            raise KernelValueError("PathSegmentKey.variant must be a Variant")
        _require_index(self.segment_index, "PathSegmentKey.segment_index")


@dataclass(frozen=True, slots=True)
class PlannedSegment:
    """経路の区間1つ（D13 §4.5 の「経路の区間」）。

    `trial_index` は区間の fold に選んだ試行（候補なしの区間は `None`）。`interval` は区間に
    入る fold の検証区間をつないだ 1 本の区間（検証区間は互いに接する。U2）。
    """

    segment_index: int
    fold_indices: tuple[int, ...]
    trial_index: int | None
    interval: Interval

    def __post_init__(self) -> None:
        _require_index(self.segment_index, "PlannedSegment.segment_index")
        if (
            not isinstance(self.fold_indices, tuple)
            or not self.fold_indices
            or list(self.fold_indices)
            != list(range(self.fold_indices[0], self.fold_indices[0] + len(self.fold_indices)))
        ):
            raise KernelValueError("PlannedSegment.fold_indices は連続した fold の番号")
        if self.trial_index is None:
            if len(self.fold_indices) != 1:
                raise KernelValueError("候補なしの fold は単独の区間（D13 §4.5。仮置き 15）")
        else:
            _require_index(self.trial_index, "PlannedSegment.trial_index")
        if not isinstance(self.interval, Interval):
            raise KernelValueError("PlannedSegment.interval must be an Interval")

    @property
    def carried_boundaries(self) -> int:
        """区間の中の fold の境目の数（同じ試行が続いて建玉を持ち越した境目）。"""
        return len(self.fold_indices) - 1


def plan_segments(
    folds: Sequence[Fold], selected: Sequence[int | None]
) -> tuple[PlannedSegment, ...]:
    """全 fold の選定記録から経路の区間の列を決める（D13 §4.5・§4.6、仮置き 11・14・15）。

    `selected[k]` は fold k の選定記録の `selected_trial_index`。隣り合う fold の値が等しい間は
    1 つの区間、候補なし（`None`）の fold は単独の区間にする。候補なしを挟んで同じ試行が再び
    選ばれても区間はつながらない（仮置き 15）。
    """
    items = tuple(folds)
    chosen = tuple(selected)
    if len(items) != len(chosen) or not items:
        raise KernelValueError("plan_segments: fold と選定記録は同じ数で 1 つ以上")
    if [fold.fold_index for fold in items] != list(range(len(items))):
        raise KernelValueError("plan_segments: fold は 0 からの連番")
    groups: list[list[int]] = []
    for index, trial in enumerate(chosen):
        if groups and trial is not None and chosen[groups[-1][-1]] == trial:
            groups[-1].append(index)
        else:
            groups.append([index])
    segments: list[PlannedSegment] = []
    for number, group in enumerate(groups):
        first, last = items[group[0]], items[group[-1]]
        for previous, current in zip(group, group[1:], strict=False):
            if items[previous].validation.end != items[current].validation.start:
                raise KernelValueError(
                    "plan_segments: 同じ区間の fold の検証区間が接していない（D13 §2.4 の U2）"
                )
        segments.append(
            PlannedSegment(
                segment_index=number,
                fold_indices=tuple(group),
                trial_index=chosen[group[0]],
                interval=Interval(start=first.validation.start, end=last.validation.end),
            )
        )
    return tuple(segments)


@dataclass(frozen=True, slots=True)
class PathSegmentStart:
    """区間の開始記録（D13 §4.7 の 1。仮置き 25、実装 PR の仮置き 48・50）。

    区間の run を始める直前に書き、書き換えない。事後検査 P4 の照合先・既存の成果物の確認・
    再現の照合先である。
    """

    experiment_id: ExperimentId
    key: PathSegmentKey
    fold_indices: tuple[int, ...]
    trial_index: int
    compiled_ref: CompiledStrategyRef
    interval: Interval
    initial_balance: Money
    run_end: RunEndMode
    config_digest: ConfigDigest
    expected_run_id: RunId

    def __post_init__(self) -> None:
        for label, expected in (
            ("experiment_id", ExperimentId),
            ("key", PathSegmentKey),
            ("compiled_ref", CompiledStrategyRef),
            ("interval", Interval),
            ("initial_balance", Money),
            ("run_end", RunEndMode),
            ("config_digest", ConfigDigest),
            ("expected_run_id", RunId),
        ):
            if not isinstance(getattr(self, label), expected):
                raise KernelValueError(f"PathSegmentStart.{label} must be a {expected.__name__}")
        if not isinstance(self.fold_indices, tuple) or not self.fold_indices:
            raise KernelValueError("PathSegmentStart.fold_indices must be a non-empty tuple")
        for item in self.fold_indices:
            _require_index(item, "PathSegmentStart.fold_indices")
        _require_index(self.trial_index, "PathSegmentStart.trial_index")
        if self.run_end is not RunEndMode.CLOSE_ALL:
            raise KernelValueError("区間の run の終わり方は CLOSE_ALL（D13 §4.5。仮置き 22）")
        if self.initial_balance.amount <= 0:
            raise KernelValueError(
                "区間の初期残高は正（0 以下なら経路は資金喪失で終わる。D13 §4.5。仮置き 29）"
            )


@dataclass(frozen=True, slots=True)
class PathSegmentEnd:
    """区間の終端の記録（D13 §4.5 の「記録」、§4.7。実装 PR の仮置き 48・50）。

    区間の run が終端したら（再利用を含む）、開始記録の隣に書き、書き換えない。run が正常完走
    しなかった・評価が `COMPLETED` でない・末尾の3集計が無いときは、残高と仮決済の項目は `None`
    （区間の失敗。仮置き 16）。

    - `final_balance` / `final_equity`: 台帳の最後の残高と、最後の時価の資産（末尾の3集計）。
    - `settlement_lines`: 区間の終わりの全決済の明細（方式 (ii)。建玉ごと。仮置き 45）。
    - `settled_equity`: 区間の終わりの**費用を引いた後の資産**（= 残高 + 仮に閉じた損益）。経路の
      資産の系列の最後の点で、次の区間に渡す残高（仮置き 28）。
    - `trade_count`: 区間の run の完了取引の件数（区間の終わりの決済は含まない）。
    - `outcome_checks`: 事後検査 P4（開始記録と照合）・P5 の 2 件。
    """

    experiment_id: ExperimentId
    key: PathSegmentKey
    expected_run_id: RunId
    run_id: RunId
    run_status: RunStatus
    run_reused: bool
    run_evaluation_id: ContentDigest | None
    evaluation_status: EvaluationStatus | None
    result_digest: ContentDigest | None
    final_balance: Money | None
    final_equity: Money | None
    settlement_lines: tuple[HypotheticalCloseLine, ...]
    settled_equity: Money | None
    trade_count: int | None
    outcome_checks: tuple[PolicyCheckResult, ...]

    def __post_init__(self) -> None:
        for label, expected in (
            ("experiment_id", ExperimentId),
            ("key", PathSegmentKey),
            ("expected_run_id", RunId),
            ("run_id", RunId),
            ("run_status", RunStatus),
        ):
            if not isinstance(getattr(self, label), expected):
                raise KernelValueError(f"PathSegmentEnd.{label} must be a {expected.__name__}")
        if not isinstance(self.run_reused, bool):
            raise KernelValueError("PathSegmentEnd.run_reused must be a bool")
        for label, optional in (
            ("run_evaluation_id", ContentDigest),
            ("evaluation_status", EvaluationStatus),
            ("result_digest", ContentDigest),
            ("final_balance", Money),
            ("final_equity", Money),
            ("settled_equity", Money),
        ):
            value = getattr(self, label)
            if value is not None and not isinstance(value, optional):
                raise KernelValueError(f"PathSegmentEnd.{label} must be a {optional.__name__}")
        if not isinstance(self.settlement_lines, tuple) or not all(
            isinstance(item, HypotheticalCloseLine) for item in self.settlement_lines
        ):
            raise KernelValueError("PathSegmentEnd.settlement_lines must be HypotheticalCloseLine")
        if self.trade_count is not None:
            _require_index(self.trade_count, "PathSegmentEnd.trade_count")
        settled = (self.final_balance, self.final_equity, self.settled_equity, self.trade_count)
        if any(item is None for item in settled) and not all(item is None for item in settled):
            raise KernelValueError(
                "PathSegmentEnd: 残高・時価の資産・費用を引いた後の資産・取引件数はそろって値を"
                "持つかそろって None"
            )
        if self.settled_equity is None and self.settlement_lines:
            raise KernelValueError("PathSegmentEnd: 決済の明細は費用を引いた後の資産と一緒に持つ")
        result_type = _policy_result_type()
        checks = self.outcome_checks
        if not isinstance(checks, tuple) or not all(isinstance(c, result_type) for c in checks):
            raise KernelValueError("PathSegmentEnd.outcome_checks must be PolicyCheckResult")
        if tuple(item.check.value for item in checks) != _SEGMENT_POST_RUN_CHECKS:
            raise KernelValueError(
                "PathSegmentEnd.outcome_checks は区間の run の事後検査 P4・P5 の2件をこの順に持つ"
                "（D13 §4.7 の 2）"
            )

    @property
    def post_run_checks_passed(self) -> bool:
        """事後検査 P4・P5 がすべて合格か。"""
        return all(item.passed for item in self.outcome_checks)

    @property
    def succeeded(self) -> bool:
        """区間の run が成功したか（正常完走・評価 `COMPLETED`・P4・P5 合格・残高がある）。"""
        return (
            self.run_status is RunStatus.COMPLETED
            and self.evaluation_status is EvaluationStatus.COMPLETED
            and self.post_run_checks_passed
            and self.settled_equity is not None
        )

    @property
    def settlement_cost(self) -> Money | None:
        """区間の終わりの決済の費用（手数料と滑り。明細の和）。"""
        if self.settled_equity is None:
            return None
        currency = self.settled_equity.currency
        total = Money(decimal_from_int(0), currency)
        for line in self.settlement_lines:
            total = total + line.commission + line.slippage
        return total


@dataclass(frozen=True, slots=True)
class PathSegmentRow:
    """経路の要約の区間の行（D13 §4.6 の表 3。主キー `(experiment_id, execution, variant,
    segment_index)` の後ろの 2 つ）。

    候補なしの区間は `trial_index` と run の項目が `None` で、`end_balance` は渡された残高の
    まま（現金で保つ。仮置き 15）。区間の run が失敗した区間は `end_balance` が `None`。
    """

    segment_index: int
    fold_indices: tuple[int, ...]
    trial_index: int | None
    interval: Interval
    initial_balance: Money
    end_balance: Money | None
    carried_boundaries: int
    settlement_count: int
    settlement_cost: Money | None
    trade_count: int | None
    run_id: RunId | None
    run_reused: bool | None

    def __post_init__(self) -> None:
        _require_index(self.segment_index, "PathSegmentRow.segment_index")
        if not isinstance(self.fold_indices, tuple) or not self.fold_indices:
            raise KernelValueError("PathSegmentRow.fold_indices must be a non-empty tuple")
        if not isinstance(self.interval, Interval) or not isinstance(self.initial_balance, Money):
            raise KernelValueError("PathSegmentRow.interval / initial_balance の型が違う")
        _require_index(self.carried_boundaries, "PathSegmentRow.carried_boundaries")
        _require_index(self.settlement_count, "PathSegmentRow.settlement_count")
        if self.trial_index is None and (self.run_id is not None or self.run_reused is not None):
            raise KernelValueError("候補なしの区間は run を持たない（D13 §4.6 の表 2 の E3）")


@dataclass(frozen=True, slots=True)
class PathSummary:
    """組ごとの経路の要約（D13 §4.6 の表 3、D09 §10.6 の 2026-10-21 改訂）。

    - `end`: 経路の終端（完了・判定できない・資金喪失）。`end_segment` は判定できない・資金喪失で
      終えた区間の番号（完了は `None`）、`end_reason` はその理由の文。
    - `metrics`: 経路の指標（`PATH_METRICS` の 2 件を `MetricId` の宣言順に）。判定できないで
      終えた経路は空。
    - `trade_count`: 経路の取引件数（区間の和。診断だけで、証拠の要件には使わない。D13-20 (a)）。
    - `final_balance`: 経路の最後の残高（判定できないで終えた経路は `None`）。
    """

    segments: tuple[PathSegmentRow, ...]
    end: PathEnd
    end_segment: int | None
    end_reason: str | None
    metrics: tuple[tuple[MetricId, MetricValue], ...]
    trade_count: int | None
    final_balance: Money | None

    def __post_init__(self) -> None:
        if not isinstance(self.segments, tuple) or not all(
            isinstance(item, PathSegmentRow) for item in self.segments
        ):
            raise KernelValueError("PathSummary.segments must be a tuple of PathSegmentRow")
        if [item.segment_index for item in self.segments] != list(range(len(self.segments))):
            raise KernelValueError("PathSummary.segments は区間の番号 0 からの連番")
        if not isinstance(self.end, PathEnd):
            raise KernelValueError("PathSummary.end must be a PathEnd")
        if (self.end is PathEnd.COMPLETED) != (self.end_segment is None):
            raise KernelValueError("PathSummary.end_segment は完了でない経路だけが持つ")
        if (self.end is PathEnd.COMPLETED) != (self.end_reason is None):
            raise KernelValueError("PathSummary.end_reason は完了でない経路だけが持つ")
        if self.end is PathEnd.INCOMPLETE:
            if self.metrics or self.final_balance is not None or self.trade_count is not None:
                raise KernelValueError("判定できないで終えた経路は指標と最後の残高を持たない")
        elif [item[0] for item in self.metrics] != sorted(
            PATH_METRICS, key=lambda item: list(MetricId).index(item)
        ):
            raise KernelValueError("PathSummary.metrics は経路の指標 2 件を宣言順に持つ")

    def metric(self, metric: MetricId) -> MetricValue | None:
        """経路の指標の値（無ければ `None`）。"""
        for key, value in self.metrics:
            if key is metric:
                return value
        return None


def path_metrics(
    initial_balance: Money,
    series: Sequence[Decimal],
    final_balance: Money,
) -> tuple[tuple[MetricId, MetricValue], ...]:
    """経路の指標（D07 §5.6、D13 §3.2・§4.4）。

    - `series`: 経路の資産の系列（各区間の台帳の `equity` を区間の順につなぎ、各区間の最後に
      費用を引いた後の資産を置いたもの。仮置き 28）。最初に初期残高を置く（#5 と同じく最初の
      snapshot から数える。区間 0 の最初の snapshot は初期残高に等しい）。
    - 全体の純収益率 = 最後の残高 ÷ 最初の残高 − 1（費用はすべて残高に入っている）。
    - 全体の最大ドローダウン率 = 系列に #20 の式（最高値は区間の境目でリセットしない）。
    """
    if not isinstance(initial_balance, Money) or not isinstance(final_balance, Money):
        raise KernelValueError("path_metrics requires Money balances")
    if initial_balance.currency != final_balance.currency:
        raise KernelValueError("path_metrics: 最初と最後の残高の通貨が違う")
    if initial_balance.amount <= 0:
        net: MetricValue = Unavailable(
            MetricKind.RATIO, MetricUnavailableReason.UNDEFINED_DENOMINATOR
        )
    else:
        with localcontext(kernel_context()):
            profit = final_balance.amount - initial_balance.amount
        net = RatioValue(ratio_of(profit, initial_balance.amount))
    rate = max_drawdown_rate_peak([initial_balance.amount, *series])
    drawdown: MetricValue = (
        RatioValue(rate) if isinstance(rate, Decimal) else Unavailable(MetricKind.RATIO, rate)
    )
    values = {MetricId.NET_RETURN_RATE: net, MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK: drawdown}
    return tuple((metric, values[metric]) for metric in MetricId if metric in values)


# --- 経路の取引の集合と恒等式（D24 §3.3、仮置き 4・14。実装 PR 4-1）-------------------------------


class PathTradeKind(Enum):
    """経路の取引の集合の 1 件の出どころ（D24 §3.3）。"""

    #: 区間の run の完了取引（評価の取引表の 1 行）。
    CLOSED_TRADE = "CLOSED_TRADE"
    #: 区間の終わりに仮に閉じた建玉（`hypothetical_close_lines` の 1 行。方式 (ii)）。
    SEGMENT_END_SETTLEMENT = "SEGMENT_END_SETTLEMENT"


@dataclass(frozen=True, slots=True)
class SettledPosition:
    """区間の終わりに仮に閉じた建玉 1 つと、その建玉の入場の費用（D24 §3.3）。

    `entry_commission` は入場約定の手数料（取引表の `entry_commission` と同じ値。記録が無ければ
    `None` で、`trade_profit` と同じく 0 として引く）。
    """

    line: HypotheticalCloseLine
    entry_commission: Money | None

    def __post_init__(self) -> None:
        if not isinstance(self.line, HypotheticalCloseLine):
            raise KernelValueError("SettledPosition.line must be a HypotheticalCloseLine")
        if self.entry_commission is not None and not isinstance(self.entry_commission, Money):
            raise KernelValueError("SettledPosition.entry_commission must be a Money or None")

    @property
    def profit(self) -> Money:
        """完了取引と同じ単位の損益: 仮決済の損益（決済の費用を引いた後）− 入場の費用。"""
        return trade_profit(self.line.profit, self.entry_commission)


@dataclass(frozen=True, slots=True)
class SegmentTrades:
    """経路の区間 1 つの取引の材料（D24 §3.3）。run を持つ区間だけが作る。

    - `initial_balance`: 区間の初期残高（前の区間から渡された残高）。
    - `settled_equity`: 区間の終わりの**費用を引いた後の資産**（`PathSegmentEnd.settled_equity`）。
    - `closed_trades`: 区間の run の完了取引（評価の取引表。取引損益は入場の費用込み）。
    - `settled`: 区間の終わりに仮に閉じた建玉（`PathSegmentEnd.settlement_lines` と入場の費用）。
    """

    segment_index: int
    initial_balance: Money
    settled_equity: Money
    closed_trades: tuple[TradeRecord, ...]
    settled: tuple[SettledPosition, ...]

    def __post_init__(self) -> None:
        _require_index(self.segment_index, "SegmentTrades.segment_index")
        if not isinstance(self.initial_balance, Money) or not isinstance(
            self.settled_equity, Money
        ):
            raise KernelValueError("SegmentTrades.initial_balance / settled_equity must be Money")
        if not isinstance(self.closed_trades, tuple) or not all(
            isinstance(item, TradeRecord) for item in self.closed_trades
        ):
            raise KernelValueError("SegmentTrades.closed_trades must be a tuple of TradeRecord")
        if not isinstance(self.settled, tuple) or not all(
            isinstance(item, SettledPosition) for item in self.settled
        ):
            raise KernelValueError("SegmentTrades.settled must be a tuple of SettledPosition")
        positions = [item.position_id for item in self.closed_trades] + [
            item.line.position_id for item in self.settled
        ]
        if len(set(positions)) != len(positions):
            raise KernelValueError(
                f"経路の区間 {self.segment_index} の取引の集合に同じ建玉が 2 回ある（完了取引と"
                "区間の終わりの仮決済は別の建玉。D24 §3.3）"
            )


@dataclass(frozen=True, slots=True)
class PathTrade:
    """経路の取引の集合の 1 件（D24 §3.3）。`profit` は完了取引と同じ単位（入場の費用込み）。"""

    segment_index: int
    kind: PathTradeKind
    position_id: PositionId
    profit: Money

    def __post_init__(self) -> None:
        _require_index(self.segment_index, "PathTrade.segment_index")
        if not isinstance(self.kind, PathTradeKind):
            raise KernelValueError("PathTrade.kind must be a PathTradeKind")
        if not isinstance(self.position_id, PositionId):
            raise KernelValueError("PathTrade.position_id must be a PositionId")
        if not isinstance(self.profit, Money):
            raise KernelValueError("PathTrade.profit must be a Money")


@dataclass(frozen=True, slots=True)
class PathTradeSet:
    """経路の取引の集合（D24 §3.3）。恒等式を確かめた後の値だけが作られる（`path_trade_set`）。

    並びは区間の番号の順、区間の中は完了取引（取引表の順）→ 区間の終わりの仮決済（明細の順）。
    `wins` は勝ちの合計 `W = Σ max(0, 損益)`、`losses` は負けの合計の絶対値
    `L = Σ max(0, −損益)`（勝敗の符号の規則は #4・#18 と同じ。損益 0 はどちらにも入らない）。
    """

    trades: tuple[PathTrade, ...]
    currency: CurrencyCode

    def __post_init__(self) -> None:
        if not isinstance(self.trades, tuple) or not all(
            isinstance(item, PathTrade) for item in self.trades
        ):
            raise KernelValueError("PathTradeSet.trades must be a tuple of PathTrade")
        if not isinstance(self.currency, CurrencyCode):
            raise KernelValueError("PathTradeSet.currency must be a CurrencyCode")
        if any(item.profit.currency != self.currency for item in self.trades):
            raise KernelValueError("PathTradeSet: 取引の損益の通貨が経路の口座の通貨と違う")

    def _sum(self, *, sign: int) -> Money:
        # 絶対値と加算はカーネルのコンテキストで行う（呼び出し側の精度で丸めない。D07 §5.5）。
        total = decimal_from_int(0)
        with localcontext(kernel_context()):
            for item in self.trades:
                amount = item.profit.amount
                if (sign > 0 and amount > 0) or (sign < 0 and amount < 0):
                    total = total + abs(amount)
        return Money(total, self.currency)

    @property
    def wins(self) -> Money:
        """勝ちの合計 `W`（D24 §3.3）。"""
        return self._sum(sign=1)

    @property
    def losses(self) -> Money:
        """負けの合計の絶対値 `L`（D24 §3.3）。"""
        return self._sum(sign=-1)

    @property
    def win_count(self) -> int:
        """勝ちの件数（損益 > 0）。"""
        return sum(1 for item in self.trades if item.profit.amount > 0)

    @property
    def loss_count(self) -> int:
        """負けの件数（損益 < 0）。"""
        return sum(1 for item in self.trades if item.profit.amount < 0)

    @property
    def net(self) -> Money:
        """1 件の損益の和（恒等式で、丸めの差を除いて経路の純損益に等しい。D57）。"""
        total = Money(decimal_from_int(0), self.currency)
        for item in self.trades:
            total = total + item.profit
        return total


#: 許す差の係数（D57 §3.2、仮置き 1）。取引 1 件で最後の桁の 5 個分まで。
_ROUNDING_GAP_FACTOR: Final = 5
#: 規模の最上位の桁から、許す差に使う最後の桁までの幅（D57 §3.1）。有効 28 桁の最後の桁より
#: 1 桁大きく取る。
_ROUNDING_GAP_DIGITS: Final = 26


def allowed_rounding_gap(initial_balance: Money, profits: Sequence[Money]) -> Decimal:
    """損益の合計の照合で、計算の丸めのせいとみなして通す差の上限（D57 §3.1・§3.2）。

    ```text
    許す差 = 5 × (取引の件数 + 1) × (最後の桁の大きさ)
    最後の桁の大きさ = 10 の (規模の最上位の桁 + 1 − 27) 乗
    規模 = 初めの残高の絶対値 + 取引 1 件ずつの損益の絶対値の合計
    ```

    `profits` は照合する範囲（区間 1 つか経路の全体）の、完了取引と仮決済の 1 件ずつの損益。規模が
    0（残高も損益も 0）なら最上位の桁が無く、丸めも起きないので 0 を返す（D57 の仮置き 12）。
    計算はカーネルのコンテキストで行い、呼び出し側の精度で変わらない。
    """
    scale = abs(initial_balance)
    for profit in profits:
        scale = scale + abs(profit)
    if scale.amount == 0:
        return decimal_from_int(0)
    with localcontext(kernel_context()):
        last_digit = decimal_from_int(1).scaleb(scale.amount.adjusted() - _ROUNDING_GAP_DIGITS)
        return decimal_from_int(_ROUNDING_GAP_FACTOR * (len(profits) + 1)) * last_digit


def _leading_digit_text(value: Decimal) -> str:
    if value >= 1:
        return " 1 円以上"
    if value == 0:
        return " 0 円"
    return f"小数点以下 {-value.adjusted()} 桁目から"


def rounding_gap_text(count: int, gap: Decimal, allowed: Decimal) -> str:
    """照合が破れたときの文に入れる、件数と差の桁（D57 §5、仮置き 7）。

    損益の額は書かない。差は小数点以下の何桁目からかだけを書き、1 円以上は「1 円以上」とだけ書く。
    """
    return (
        f"取引 {count} 件。差は{_leading_digit_text(gap)}。許す差は{_leading_digit_text(allowed)}"
    )


def path_trade_set(
    segments: Sequence[SegmentTrades], *, initial_balance: Money, final_balance: Money
) -> PathTradeSet:
    """経路の取引の集合を組み、恒等式を確かめる（D24 §3.3、仮置き 4・14）。

    `segments` は run を持つ区間の材料を区間の番号の昇順に並べたもの（候補なしの区間は残高を
    現金で保つので取引を持たず、材料を作らない）。`initial_balance` は経路の初期残高、
    `final_balance` は経路の最後の残高（最後の区間の終わりの費用を引いた後の資産）。

    恒等式（破れたら構造エラー `KernelValueError`。判定の入力の誤りは例外。D01 §2.2 の 5）:

    1. 区間ごとに、1 件の損益の和 = 区間の終わりの費用を引いた後の資産 − 区間の初期残高。
    2. 経路の全体で、1 件の損益の和 = 経路の最後の残高 − 経路の初期残高。

    加減算は有効 28 桁の `Decimal` で行う（足すたびに丸まる。D02 §4.1）。残高の側と損益だけの合計は
    足す順が違い末尾が違いうるので、差が許す差（`allowed_rounding_gap`）以内なら等しいとみなす
    （D57 §3.1）。エラー文に損益の額を書かない（D57 §5）。値なしは作らない（取引も仮決済も 0 件の
    経路は空の集合で、`PROFIT_FACTOR` の値なしの扱いは判定の側が決める。D24 §3.3）。
    """
    if not isinstance(initial_balance, Money) or not isinstance(final_balance, Money):
        raise KernelValueError("path_trade_set requires Money balances")
    if initial_balance.currency != final_balance.currency:
        raise KernelValueError("path_trade_set: 経路の初期残高と最後の残高の通貨が違う")
    items = tuple(segments)
    if not all(isinstance(item, SegmentTrades) for item in items):
        raise KernelValueError("path_trade_set requires SegmentTrades values")
    indices = [item.segment_index for item in items]
    if indices != sorted(set(indices)):
        raise KernelValueError("path_trade_set: 区間の材料は区間の番号の昇順で、重複しない")
    currency = initial_balance.currency
    trades: list[PathTrade] = []
    for segment in items:
        if (
            segment.initial_balance.currency != currency
            or segment.settled_equity.currency != currency
        ):
            raise KernelValueError(
                f"path_trade_set: 区間 {segment.segment_index} の残高の通貨が経路と違う"
            )
        found: list[PathTrade] = [
            PathTrade(
                segment_index=segment.segment_index,
                kind=PathTradeKind.CLOSED_TRADE,
                position_id=trade.position_id,
                profit=trade.trade_profit,
            )
            for trade in segment.closed_trades
        ]
        found.extend(
            PathTrade(
                segment_index=segment.segment_index,
                kind=PathTradeKind.SEGMENT_END_SETTLEMENT,
                position_id=item.line.position_id,
                profit=item.profit,
            )
            for item in segment.settled
        )
        total = Money(decimal_from_int(0), currency)
        for item in found:
            total = total + item.profit
        expected = segment.settled_equity - segment.initial_balance
        gap = abs(total - expected).amount
        allowed = allowed_rounding_gap(segment.initial_balance, [item.profit for item in found])
        if gap > allowed:
            raise KernelValueError(
                f"経路の区間 {segment.segment_index} の取引の損益の和が、資産の増減と合わない"
                f"（経路の取引の恒等式。{rounding_gap_text(len(found), gap, allowed)}。"
                "D24 §3.3、仮置き 14、D57）"
            )
        trades.extend(found)
    result = PathTradeSet(trades=tuple(trades), currency=currency)
    expected_net = final_balance - initial_balance
    net_gap = abs(result.net - expected_net).amount
    net_allowed = allowed_rounding_gap(initial_balance, [item.profit for item in trades])
    if net_gap > net_allowed:
        raise KernelValueError(
            "経路の取引の損益の和が、経路の最後の残高 − 初期残高と合わない（経路の取引の恒等式。"
            f"{rounding_gap_text(len(trades), net_gap, net_allowed)}。D24 §3.3、仮置き 14、D57）"
        )
    return result


@dataclass(frozen=True, slots=True)
class PathTradeTotals:
    """経路の取引の集合の要約（結末記録の経路の要約に残す値。D24 §3.3・§9.3。実装 PR 4-2）。

    `wins`（`W`）・`losses`（`L`。負けの合計の絶対値）と、件数（完了取引・区間の終わりの仮決済・
    勝ち・負け）。`PathTradeSet` から作る（`of`）。経路の `PROFIT_FACTOR` の条件の入力である。
    """

    wins: Money
    losses: Money
    closed_count: int
    settlement_count: int
    win_count: int
    loss_count: int

    def __post_init__(self) -> None:
        if not isinstance(self.wins, Money) or not isinstance(self.losses, Money):
            raise KernelValueError("PathTradeTotals.wins / losses must be Money")
        if self.wins.currency != self.losses.currency:
            raise KernelValueError("PathTradeTotals: 勝ちと負けの合計の通貨が違う")
        if self.wins.amount < 0 or self.losses.amount < 0:
            raise KernelValueError("PathTradeTotals: 勝ちと負けの合計は 0 以上")
        for label in ("closed_count", "settlement_count", "win_count", "loss_count"):
            _require_index(getattr(self, label), f"PathTradeTotals.{label}")
        if self.win_count + self.loss_count > self.trade_count:
            raise KernelValueError("PathTradeTotals: 勝ちと負けの件数が取引の件数を超える")
        if (self.win_count == 0) != (self.wins.amount == 0) or (self.loss_count == 0) != (
            self.losses.amount == 0
        ):
            raise KernelValueError("PathTradeTotals: 件数と合計の有無が食い違う")

    @property
    def trade_count(self) -> int:
        """集合の件数（完了取引 ＋ 区間の終わりの仮決済）。"""
        return self.closed_count + self.settlement_count

    @classmethod
    def of(cls, trades: PathTradeSet) -> PathTradeTotals:
        """経路の取引の集合から要約を作る。"""
        if not isinstance(trades, PathTradeSet):
            raise KernelValueError("PathTradeTotals.of requires a PathTradeSet")
        return cls(
            wins=trades.wins,
            losses=trades.losses,
            closed_count=sum(
                1 for item in trades.trades if item.kind is PathTradeKind.CLOSED_TRADE
            ),
            settlement_count=sum(
                1 for item in trades.trades if item.kind is PathTradeKind.SEGMENT_END_SETTLEMENT
            ),
            win_count=trades.win_count,
            loss_count=trades.loss_count,
        )


@dataclass(frozen=True, slots=True)
class PathSummaryV5(PathSummary):
    """研究ポリシーの版 5 以上を指す探索の経路の要約（D24 §3.3・§9.3。実装 PR 4-2）。

    版 4 以下の `PathSummary` に、経路の取引の集合の要約 `trades` を足す。判定できないで終えた経路は
    `None`、それ以外は値を持つ（経路の `PROFIT_FACTOR` の条件の入力）。版 4 以下を指す実験の経路は
    `PathSummary` のまま（結末記録の形を変えない）。
    """

    trades: PathTradeTotals | None

    def __post_init__(self) -> None:
        PathSummary.__post_init__(self)
        if self.end is PathEnd.INCOMPLETE:
            if self.trades is not None:
                raise KernelValueError("判定できないで終えた経路は取引の集合の要約を持たない")
        elif not isinstance(self.trades, PathTradeTotals):
            raise KernelValueError(
                "版 5 の経路の要約は、判定できないで終えた経路のほかは取引の集合の要約を持つ"
                "（D24 §3.3）"
            )
        elif self.final_balance is not None and (
            self.trades.wins.currency != self.final_balance.currency
        ):
            raise KernelValueError("PathSummaryV5: 取引の合計の通貨が経路の口座の通貨と違う")
