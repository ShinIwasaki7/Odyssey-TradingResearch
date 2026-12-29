"""ストップロスと利確の幅の近似（D44 §3.3 の 10。実装 PR 4。狭める向きだけ。判定に使わない）。

研究の一巡で実行した run の取引について、「ストップロスを今より近くに置いていたら」「利確を入場から
近くに置いていたら」損益が R の何倍に変わったかを、run をやり直さずに取引の記録と保有中の 1 分足から
近似する（決定 D44-6: 狭める向きだけ）。細かい計算の定義は、実装 PR 4 を始める前の人間の決定
（2026-12-17。D44 §9.1 の 1〜7 と追加 1〜3）による。

- 行（§9.1 の 1）: 実際の損益と 6 つの条件。ストップロスを最初のストップロスの距離の 0.75 倍・
  0.5 倍に狭める 2 行と、利確を入場から 1・1.5・2・3 R に置く 4 行。1 行で変える幅は 1 つだけ。
- 触れの判定（§9.1 の 2・3・4、追加 1）: 保有中の 1 分足（入場の分足から決済の分足の 1 つ前まで。
  最大含み益と同じ範囲）を入場から順に見て、決済する側の価格（買いは bid、売りは bid から作る
  ask）が新しい水準に届いたら、その水準で決済したとみなす。始値が新しいストップロスを越えて
  始まった分足は始値で、利確を越えて始まった分足は水準で決済したとみなす（エンジンの保護の決済と
  同じ向き）。同じ分足でストップロスと利確の両方に触れたらストップロスが先。保有中に届かず、実際の
  決済の価格が新しい水準を越えていれば、決済の分足で届いたとみなす（決済の分足の高値・安値は
  読まない。その分足の始値が新しいストップロスを越えていれば始値）。
- 費用（§9.1 の 5・6・7、追加 3）: すべて R で計算する。ストップロスを k 倍の距離に狭めた行は
  建玉を 1/k 倍とし（1 R の円の額は同じ）、利確の行は k = 1。新しい水準で決済した取引は、価格の
  損益 ÷（k × 価格の R）から、価格に入っていない費用（実際の記録の決済のスリッページと、入場と
  決済の手数料）を 1 R の円の額 × k で割って引き、新しい決済までのスワップの付与を同じく足す。
- 近似できない取引（§9.1 の 7）: 利確で決済した取引に、実際の決済の価格より遠い利確を当てる行
  （決済の後の値動きを読まないと分からない）。その取引を含む行は合計と平均を出さない（方針 4）。
- 表（追加 2）: 行ごとに取引の件数・R が決まる件数・新しい水準に触れた件数・近似できない件数・
  合計（R）・平均（R）。R が決まる取引が 30 件未満の行と、近似できない取引が 1 件でもある行は合計と
  平均を出さない。

**判定に使わない**（D44 §5.1）: 本モジュールの型は判定・選定の関数（`domain.search`）の引数にも、
判定の結果の型の項目にも現れない（`tests/unit/evaluation/test_trade_diagnostics_not_judged.py`）。
エンジンと取引の記録は変えない（決定 D44-1）。**再実行の代わりではない**（方針 5）。

どれも実時計・乱数・ファイルを読まない純粋関数である（十進数だけで計算し `float` を使わない）。
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
from enum import Enum
from typing import Final

from odyssey_fx.backtest.domain.orders import CloseCause, OrderSide
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Money, Price, decimal_from_int, decimal_from_str, kernel_context
from odyssey_fx.common.time import UtcTime
from odyssey_fx.evaluation.domain.trade_excursions import (
    MIN_EXCURSION_TRADES,
    FillTiming,
    MinuteSpread,
    require_minute_bars,
    spread_at,
)
from odyssey_fx.marketdata.domain.bar import Bar

__all__ = [
    "WIDTH_CONDITIONS",
    "LevelKind",
    "LevelTouch",
    "SwapAccrual",
    "TradeWidthResult",
    "TradeWidthRow",
    "WidthCondition",
    "WidthDiagnostics",
    "WidthOutcome",
    "WidthRow",
    "WidthStatus",
    "available_widths",
    "condition_setting",
    "first_touch",
    "trade_widths",
    "unavailable_widths",
    "width_rows",
]


class LevelKind(Enum):
    """近似で置く水準の種類。"""

    STOP_LOSS = "STOP_LOSS"
    TAKE_PROFIT = "TAKE_PROFIT"


class WidthCondition(Enum):
    """近似の条件（表の行。D44 §9.1 の 1 の人間の決定: 6 行）。値は保存する名前。

    ストップロスの行の値は最初のストップロスの距離の倍率、利確の行の値は入場からの R の倍数。
    """

    STOP_LOSS_0_75 = "STOP_LOSS_0.75"
    STOP_LOSS_0_5 = "STOP_LOSS_0.5"
    TAKE_PROFIT_1 = "TAKE_PROFIT_1"
    TAKE_PROFIT_1_5 = "TAKE_PROFIT_1.5"
    TAKE_PROFIT_2 = "TAKE_PROFIT_2"
    TAKE_PROFIT_3 = "TAKE_PROFIT_3"


#: 条件ごとの水準の種類と値（診断の決まりの値。コードの定数で、変えるのは PR だけ。D44 §3.1）。
_SETTINGS: Final[dict[WidthCondition, tuple[LevelKind, Decimal]]] = {
    WidthCondition.STOP_LOSS_0_75: (LevelKind.STOP_LOSS, decimal_from_str("0.75")),
    WidthCondition.STOP_LOSS_0_5: (LevelKind.STOP_LOSS, decimal_from_str("0.5")),
    WidthCondition.TAKE_PROFIT_1: (LevelKind.TAKE_PROFIT, decimal_from_str("1")),
    WidthCondition.TAKE_PROFIT_1_5: (LevelKind.TAKE_PROFIT, decimal_from_str("1.5")),
    WidthCondition.TAKE_PROFIT_2: (LevelKind.TAKE_PROFIT, decimal_from_str("2")),
    WidthCondition.TAKE_PROFIT_3: (LevelKind.TAKE_PROFIT, decimal_from_str("3")),
}

#: 表の行の並び（実際の損益の行の後）。実際の水準に近い順に、ストップロス、利確。
WIDTH_CONDITIONS: Final[tuple[WidthCondition, ...]] = tuple(WidthCondition)

_ONE: Final = decimal_from_int(1)


def condition_setting(condition: WidthCondition) -> tuple[LevelKind, Decimal]:
    """条件の水準の種類と値（ストップロスは距離の倍率 k、利確は入場からの R の倍数）。"""
    if not isinstance(condition, WidthCondition):
        raise KernelValueError("condition_setting requires a WidthCondition")
    return _SETTINGS[condition]


@dataclass(frozen=True, slots=True)
class SwapAccrual:
    """建玉 1 つへの日替わり 1 回のスワップの付与（判断履歴の表 23。口座の通貨。正 = 受け取り）。"""

    rollover_at: UtcTime
    amount: Money

    def __post_init__(self) -> None:
        if not isinstance(self.rollover_at, UtcTime):
            raise KernelValueError("SwapAccrual.rollover_at must be a UtcTime")
        if not isinstance(self.amount, Money):
            raise KernelValueError("SwapAccrual.amount must be a Money")


@dataclass(frozen=True, slots=True)
class LevelTouch:
    """新しい水準に触れた分足と、決済したとみなす価格（決済する側の価格）。

    `at` は触れた 1 分足の始まり（決済の分足で触れたとみなすときは、その分足の始まり）。`gap` は
    始値が水準を越えて始まった分足か。
    """

    kind: LevelKind
    price: Decimal
    at: UtcTime
    gap: bool


def _exit_side(bid: Decimal, bar: Bar, *, buy: bool, spread_model: MinuteSpread) -> Decimal:
    # 決済する側の価格（`mtm.exit_price_for` と同じ: 買いは bid、売りは bid から作る ask）。
    # 幅はその足の始まりの時刻のマス（D50 第4.3節。決定 P10）。
    if buy:
        return bid
    return spread_at(spread_model, bar.bar_start).ask_from_bid(Price(bid)).value


def _beyond(kind: LevelKind, price: Decimal, level: Decimal, *, buy: bool) -> bool:
    """決済する側の価格 `price` が水準 `level` に届いている（越えている）か。

    エンジンの判定と同じ向きと等号（`protection_hits.touches`・`emergency.gap_breaches_stop`）:
    買いのストップロスは以下、売りのストップロスは以上、買いの利確は以上、売りの利確は以下。
    """
    stop = kind is LevelKind.STOP_LOSS
    if buy:
        return price <= level if stop else price >= level
    return price >= level if stop else price <= level


def first_touch(
    *,
    side: OrderSide,
    bars: Sequence[Bar],
    stop_loss: Decimal | None,
    take_profit: Decimal | None,
    spread_model: MinuteSpread,
) -> LevelTouch | None:
    """保有中の 1 分足を順に見て、新しい水準に最初に触れた分足と決済の価格（D44 §9.1 の 2・3・4）。

    - 始値が水準を越えて始まった分足: ストップロスは始値、利確は水準で決済（エンジンの
      `protection_base_price` と `GapKind.TAKE_PROFIT_GAP` と同じ向き）。始値は 1 つなので、両方を
      越えて始まることは無い。
    - 足の中で触れた: 水準で決済。同じ分足で両方に触れたらストップロスが先（ADR-0030 と同じ向き）。
    - どちらの水準にも触れなければ `None`。
    """
    if not isinstance(side, OrderSide):
        raise KernelValueError("first_touch requires an OrderSide")
    buy = side is OrderSide.BUY
    for bar in bars:
        start = _exit_side(bar.open.value, bar, buy=buy, spread_model=spread_model)
        high = _exit_side(bar.high.value, bar, buy=buy, spread_model=spread_model)
        low = _exit_side(bar.low.value, bar, buy=buy, spread_model=spread_model)
        if stop_loss is not None and _beyond(LevelKind.STOP_LOSS, start, stop_loss, buy=buy):
            return LevelTouch(LevelKind.STOP_LOSS, start, bar.bar_start, gap=True)
        if take_profit is not None and _beyond(LevelKind.TAKE_PROFIT, start, take_profit, buy=buy):
            return LevelTouch(LevelKind.TAKE_PROFIT, take_profit, bar.bar_start, gap=True)
        # 足の中で一番不利な値（買いは安値、売りは ask の高値）と一番有利な値。
        adverse, favorable = (low, high) if buy else (high, low)
        if stop_loss is not None and _beyond(LevelKind.STOP_LOSS, adverse, stop_loss, buy=buy):
            return LevelTouch(LevelKind.STOP_LOSS, stop_loss, bar.bar_start, gap=False)
        if take_profit is not None and _beyond(
            LevelKind.TAKE_PROFIT, favorable, take_profit, buy=buy
        ):
            return LevelTouch(LevelKind.TAKE_PROFIT, take_profit, bar.bar_start, gap=False)
    return None


class WidthOutcome(Enum):
    """取引 1 件 × 条件 1 つの近似の結果。"""

    #: 新しい水準に触れなかった。実際の決済のまま（建玉を 1/k 倍にした値）。
    ACTUAL = "ACTUAL"
    #: 新しい水準に触れた。その水準（窓開けのストップロスは始値）で決済したとみなした。
    TOUCHED = "TOUCHED"
    #: 近似できない（実際の決済の後の値動きが要る。値で埋めない）。
    NOT_APPROXIMABLE = "NOT_APPROXIMABLE"


def _optional_decimal(value: object, label: str) -> None:
    if value is not None and not isinstance(value, Decimal):
        raise KernelValueError(f"{label} must be a Decimal or None")


def _require_count(value: object, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise KernelValueError(f"{label} must be an int >= 0")


@dataclass(frozen=True, slots=True)
class TradeWidthResult:
    """取引 1 件 × 条件 1 つの近似（R の倍数。近似できなければ `value_r` は `None`）。"""

    condition: WidthCondition
    outcome: WidthOutcome
    value_r: Decimal | None

    def __post_init__(self) -> None:
        if not isinstance(self.condition, WidthCondition):
            raise KernelValueError("TradeWidthResult.condition must be a WidthCondition")
        if not isinstance(self.outcome, WidthOutcome):
            raise KernelValueError("TradeWidthResult.outcome must be a WidthOutcome")
        _optional_decimal(self.value_r, "TradeWidthResult.value_r")
        if (self.outcome is WidthOutcome.NOT_APPROXIMABLE) != (self.value_r is None):
            raise KernelValueError(
                "TradeWidthResult: only a trade that cannot be approximated has no value"
            )


@dataclass(frozen=True, slots=True)
class TradeWidthRow:
    """完了取引 1 件の幅の近似（D44 §3.3 の 10・§6.1）。鍵は `(fold_index, trade_seq)`。

    `actual_r` は実際の取引損益の R の倍数。R が決まらない取引は `actual_r` が `None` で、近似を
    持たない（`results` は空。表では件数だけ数える）。R が決まる取引は条件ごとに 1 つ、表の行の
    順に持つ。
    """

    fold_index: int
    trade_seq: int
    actual_r: Decimal | None
    results: tuple[TradeWidthResult, ...]

    def __post_init__(self) -> None:
        _require_count(self.fold_index, "TradeWidthRow.fold_index")
        if isinstance(self.trade_seq, bool) or not isinstance(self.trade_seq, int):
            raise KernelValueError("TradeWidthRow.trade_seq must be an int")
        if self.trade_seq < 1:
            raise KernelValueError("TradeWidthRow.trade_seq starts at 1")
        _optional_decimal(self.actual_r, "TradeWidthRow.actual_r")
        if not isinstance(self.results, tuple) or not all(
            isinstance(item, TradeWidthResult) for item in self.results
        ):
            raise KernelValueError("TradeWidthRow.results must be TradeWidthResult values")
        expected = () if self.actual_r is None else WIDTH_CONDITIONS
        if tuple(item.condition for item in self.results) != expected:
            raise KernelValueError(
                "TradeWidthRow.results は R が決まる取引だけが、条件ごとに 1 つを表の順に持つ"
            )

    @property
    def key(self) -> tuple[int, int]:
        """鍵 `(fold_index, trade_seq)`。"""
        return (self.fold_index, self.trade_seq)


def _ratio(value: Decimal, unit: Decimal) -> Decimal:
    with localcontext(kernel_context()):
        return value / unit


def _same_currency(value: Money, reference: Money, label: str) -> None:
    if value.currency != reference.currency:
        raise KernelValueError(
            f"{label} is in {value.currency}, not in the account currency {reference.currency}"
            " of the trade profit (D44 §3.1)"
        )


def trade_widths(
    *,
    fold_index: int,
    trade_seq: int,
    side: OrderSide,
    close_cause: CloseCause | None,
    entry_price: Price,
    exit_price: Price,
    timing: FillTiming,
    price_r: Decimal | None,
    one_r: Money | None,
    trade_profit: Money,
    commission: Money,
    close_slippage: Money | None,
    swaps: Sequence[SwapAccrual] | None,
    bars: Sequence[Bar],
    spread_model: MinuteSpread,
) -> TradeWidthRow:
    """完了取引 1 件の幅の近似（D44 §3.3 の 10、§9.1 の人間の決定）。

    - `bars` は読む区間（`minute_read_window`）の bid の 1 分足（始まりの昇順）。使うのは保有中の
      範囲（入場の分足から決済の分足の 1 つ前まで。最大含み益と同じ）と、決済の分足の始値だけ。
    - `price_r` は入場の約定価格と最初のストップロスの差、`one_r` は 1 R の円の額（どちらかが
      決まらなければ近似しない）。`trade_profit` は実際の取引損益。
    - `commission` は入場と決済の手数料の和、`close_slippage` は実際の記録の決済のスリッページ
      （記録が無ければ `None` で 0 として扱う。項目 1 と同じ）。どちらも口座の通貨で正 = 払った額。
    - `swaps` はこの建玉のスワップの付与（スワップを計上しない run は `None` で 0）。
    - 値が解釈できないときは `KernelValueError`（呼び出し側が「出せない（理由）」にする）。
    """
    if not isinstance(side, OrderSide):
        raise KernelValueError("trade_widths requires an OrderSide")
    if close_cause is not None and not isinstance(close_cause, CloseCause):
        raise KernelValueError("trade_widths requires a CloseCause or None")
    if not isinstance(entry_price, Price) or not isinstance(exit_price, Price):
        raise KernelValueError("trade_widths requires the entry and exit prices")
    if not isinstance(timing, FillTiming):
        raise KernelValueError("trade_widths requires a FillTiming")
    if not isinstance(trade_profit, Money) or not isinstance(commission, Money):
        raise KernelValueError("trade_widths requires the trade profit and the commission")
    require_minute_bars(bars)
    if price_r is None or one_r is None:
        return TradeWidthRow(fold_index=fold_index, trade_seq=trade_seq, actual_r=None, results=())
    if not isinstance(price_r, Decimal) or price_r <= 0:
        raise KernelValueError("trade_widths requires a positive price R")
    if not isinstance(one_r, Money) or one_r.amount <= 0:
        raise KernelValueError("trade_widths requires a positive 1 R")
    costs = [commission, *(() if close_slippage is None else (close_slippage,))]
    for value in (one_r, *costs):
        _same_currency(value, trade_profit, f"the money of trade {trade_seq}")
    accruals = tuple(swaps or ())
    for accrual in accruals:
        if not isinstance(accrual, SwapAccrual):
            raise KernelValueError("trade_widths requires SwapAccrual values")
        _same_currency(accrual.amount, trade_profit, f"the swap of trade {trade_seq}")
    # 足す順を日替わりの時刻の順に固定する（評価の取引表のスワップの合計と同じ考え方）。
    accruals = tuple(sorted(accruals, key=lambda item: item.rollover_at))

    buy = side is OrderSide.BUY
    entry_start = UtcTime(timing.entry_time.value.replace(second=0, microsecond=0))
    holding_end = timing.holding_end
    starts = [bar.bar_start for bar in bars]
    holding = bars[bisect_left(starts, entry_start) : bisect_left(starts, holding_end)]
    exit_index = bisect_left(starts, holding_end)
    exit_open = (
        _exit_side(
            bars[exit_index].open.value, bars[exit_index], buy=buy, spread_model=spread_model
        )
        if exit_index < len(bars) and bars[exit_index].bar_start == holding_end
        else None
    )
    with localcontext(kernel_context()):
        direction = decimal_from_int(1 if buy else -1)
        unpriced = sum((value.amount for value in costs), decimal_from_int(0))
        actual_r = trade_profit.amount / one_r.amount

    def exit_bar_touch(kind: LevelKind, level: Decimal) -> LevelTouch | None:
        # 保有中に届かず、実際の決済の価格が水準を越えていれば、決済の分足で届いたとみなす
        # （決済の分足の高値・安値は読まない。人間の決定 追加 1）。
        if not _beyond(kind, exit_price.value, level, buy=buy):
            return None
        if (
            kind is LevelKind.STOP_LOSS
            and exit_open is not None
            and _beyond(kind, exit_open, level, buy=buy)
        ):
            return LevelTouch(kind, exit_open, holding_end, gap=True)
        return LevelTouch(kind, level, holding_end, gap=False)

    results: list[TradeWidthResult] = []
    for condition in WIDTH_CONDITIONS:
        kind, value = _SETTINGS[condition]
        with localcontext(kernel_context()):
            factor = value if kind is LevelKind.STOP_LOSS else _ONE
            level = (
                entry_price.value - direction * value * price_r
                if kind is LevelKind.STOP_LOSS
                else entry_price.value + direction * value * price_r
            )
        touch = first_touch(
            side=side,
            bars=holding,
            stop_loss=level if kind is LevelKind.STOP_LOSS else None,
            take_profit=level if kind is LevelKind.TAKE_PROFIT else None,
            spread_model=spread_model,
        ) or exit_bar_touch(kind, level)
        if touch is None:
            if kind is LevelKind.TAKE_PROFIT and close_cause in (CloseCause.TAKE_PROFIT, None):
                # 利確で決済した取引に、実際の決済の価格より遠い利確を当てる（決済の後の値動きが
                # 要る）。決済の原因の記録が無い取引も、利確だったかもしれないので同じに扱う。
                results.append(TradeWidthResult(condition, WidthOutcome.NOT_APPROXIMABLE, None))
                continue
            with localcontext(kernel_context()):
                shown = actual_r / factor
            results.append(TradeWidthResult(condition, WidthOutcome.ACTUAL, shown))
            continue
        with localcontext(kernel_context()):
            swap = sum(
                (item.amount.amount for item in accruals if item.rollover_at <= touch.at),
                decimal_from_int(0),
            )
            price_part = (touch.price - entry_price.value) * direction / (factor * price_r)
            money_part = (swap - unpriced) / (factor * one_r.amount)
            shown = price_part + money_part
        results.append(TradeWidthResult(condition, WidthOutcome.TOUCHED, shown))
    return TradeWidthRow(
        fold_index=fold_index, trade_seq=trade_seq, actual_r=actual_r, results=tuple(results)
    )


# --- 表（D44 §3.3 の 10、人間の決定 追加 2）------------------------------------------------


@dataclass(frozen=True, slots=True)
class WidthRow:
    """幅の近似の表の 1 行（`condition` が `None` の行は実際の損益）。

    - 件数: 取引（`trade_count`）、R が決まる取引（`r_count`）、新しい水準に触れた取引
      （`touched_count`）、近似できない取引（`unapproximable_count`）。実際の行の後の 2 つは 0。
    - 合計と平均（R）は、R が決まる取引が下限以上で、近似できない取引が 0 件のときだけ持つ（決定
      D44-4、方針 4）。
    """

    condition: WidthCondition | None
    trade_count: int
    r_count: int
    touched_count: int
    unapproximable_count: int
    total_r: Decimal | None
    mean_r: Decimal | None

    def __post_init__(self) -> None:
        if self.condition is not None and not isinstance(self.condition, WidthCondition):
            raise KernelValueError("WidthRow.condition must be a WidthCondition or None")
        for name in ("trade_count", "r_count", "touched_count", "unapproximable_count"):
            _require_count(getattr(self, name), f"WidthRow.{name}")
        for name in ("total_r", "mean_r"):
            _optional_decimal(getattr(self, name), f"WidthRow.{name}")
        if (self.total_r is None) != (self.mean_r is None):
            raise KernelValueError("WidthRow: the total and the mean are shown together")
        if self.values_shown != (self.total_r is not None):
            raise KernelValueError("WidthRow: the values follow the count guard")

    @property
    def enough_trades(self) -> bool:
        """R が決まる取引が件数の下限以上か（件数の守り）。"""
        return self.r_count >= MIN_EXCURSION_TRADES

    @property
    def values_shown(self) -> bool:
        """合計と平均を出すか（件数の守りと、近似できない取引が無いこと）。"""
        return self.enough_trades and self.unapproximable_count == 0


def _row(
    condition: WidthCondition | None,
    trade_count: int,
    values: Sequence[Decimal],
    touched: int,
    unapproximable: int,
) -> WidthRow:
    shown = len(values) + unapproximable >= MIN_EXCURSION_TRADES and unapproximable == 0
    total: Decimal | None = None
    mean: Decimal | None = None
    if shown:
        with localcontext(kernel_context()):
            total = sum(values, decimal_from_int(0))
            mean = total / len(values)
    return WidthRow(
        condition=condition,
        trade_count=trade_count,
        r_count=len(values) + unapproximable,
        touched_count=touched,
        unapproximable_count=unapproximable,
        total_r=total,
        mean_r=mean,
    )


def width_rows(trades: Sequence[TradeWidthRow]) -> tuple[WidthRow, ...]:
    """取引ごとの近似から、表の行（実際の損益と 6 つの条件）を組む（人間の決定 追加 2）。"""
    trades = tuple(trades)
    if not all(isinstance(row, TradeWidthRow) for row in trades):
        raise KernelValueError("width_rows requires TradeWidthRow values")
    decided = [row for row in trades if row.actual_r is not None]
    rows = [
        _row(None, len(trades), [row.actual_r for row in decided if row.actual_r is not None], 0, 0)
    ]
    for index, condition in enumerate(WIDTH_CONDITIONS):
        results = [row.results[index] for row in decided]
        rows.append(
            _row(
                condition,
                len(trades),
                [item.value_r for item in results if item.value_r is not None],
                sum(1 for item in results if item.outcome is WidthOutcome.TOUCHED),
                sum(1 for item in results if item.outcome is WidthOutcome.NOT_APPROXIMABLE),
            )
        )
    return tuple(rows)


# --- 組 1 つの項目 10（診断の成果物の一部。D44 §6.1）------------------------------------------


class WidthStatus(Enum):
    """項目 10 を出せたか（D44 §6.1 の「出した」か「出せない（理由）」）。"""

    AVAILABLE = "AVAILABLE"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True, slots=True)
class WidthDiagnostics:
    """組 1 つの項目 10（取引ごとの近似と表。D44 §3.3 の 10・§6.1）。

    1 分足が読めない・値動きを測れない取引が 1 件でもあるときは `UNAVAILABLE` で理由だけを持つ
    （最大含み益などの表と同じ決まり。人間の決定 追加 2）。
    """

    status: WidthStatus
    reason: str | None
    trades: tuple[TradeWidthRow, ...]
    rows: tuple[WidthRow, ...] | None

    def __post_init__(self) -> None:
        if not isinstance(self.status, WidthStatus):
            raise KernelValueError("WidthDiagnostics.status must be a WidthStatus")
        if not isinstance(self.trades, tuple) or not all(
            isinstance(row, TradeWidthRow) for row in self.trades
        ):
            raise KernelValueError("WidthDiagnostics.trades must be TradeWidthRow values")
        if self.status is WidthStatus.UNAVAILABLE:
            if not isinstance(self.reason, str) or not self.reason:
                raise KernelValueError("WidthDiagnostics(UNAVAILABLE) carries a reason")
            if self.trades or self.rows is not None:
                raise KernelValueError("WidthDiagnostics(UNAVAILABLE) carries only a reason")
            return
        if self.reason is not None:
            raise KernelValueError("WidthDiagnostics(AVAILABLE).reason must be None")
        keys = [row.key for row in self.trades]
        if keys != sorted(set(keys)):
            raise KernelValueError(
                "WidthDiagnostics.trades は (fold, 取引の通し番号) の昇順で重ならない"
            )
        if self.rows != width_rows(self.trades):
            raise KernelValueError(
                "WidthDiagnostics.rows は取引ごとの近似から組んだ項目 10 の表と一致する"
            )


def available_widths(rows: Sequence[TradeWidthRow]) -> WidthDiagnostics:
    """取引ごとの近似から、組の項目 10 を組む。"""
    ordered = tuple(sorted(rows, key=lambda row: row.key))
    return WidthDiagnostics(
        status=WidthStatus.AVAILABLE, reason=None, trades=ordered, rows=width_rows(ordered)
    )


def unavailable_widths(reason: str) -> WidthDiagnostics:
    """項目 10 を出せない組の値（理由だけ。判定は変えない）。"""
    return WidthDiagnostics(status=WidthStatus.UNAVAILABLE, reason=reason, trades=(), rows=None)
