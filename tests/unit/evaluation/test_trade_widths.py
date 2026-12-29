"""ストップロスと利確の幅の近似（D44 実装 PR 4。§3.3 の 10・§9.1 の人間の決定のテスト）。

人工の 1 分足と人工の取引だけを使い、値を手計算と照合する。値はすべて架空で、本物の結果ではない。
決まりを 1 つずつ確かめる:

- 触れ: 保有中の 1 分足で決済する側の価格（買いは bid、売りは bid に幅 0.02 を足した ask）が新しい
  水準に届いたら、その水準で決済。届かなければ実際の決済のまま。
- 同じ分足で両方に触れたらストップロスが先。
- 窓開け: 始値がストップロスを越えていれば始値、利確を越えていれば水準（エンジンの
  `protection_base_price`・`_gap_reaches_take_profit`・`touches` と同じ向きであることも確かめる）。
- 決済の分足: 高値・安値は読まない。実際の決済の価格が水準を越えていれば水準（始値が
  ストップロスを越えていれば始値）。
- 費用: 価格に入っていない費用（決済のスリッページと手数料）だけを引く。R で計算し、建玉は 1/k 倍。
- 近似できない: 利確（または原因の記録なし）で決済した取引に、実際の決済の価格より遠い利確。
- 件数の守り（29 件と 30 件の境目）と、近似できない取引のある行。
- スワップ: 新しい決済までの付与だけ。計上しない run は 0。
- 円以外のペア: 価格の損益は価格の R で、費用は 1 R の円の額で R にする（換算しない）。
- 成果物の保存と読み戻し、形式の版 3 の成果物も読めること、レポートの表と限界の注記、application
  の組み立て（出せないとき）。
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest

from odyssey_fx.backtest.domain.orders import CloseCause, OrderSide
from odyssey_fx.backtest.domain.policies import FixedSpread
from odyssey_fx.backtest.domain.positions import ProtectionState
from odyssey_fx.backtest.engine.loop import _gap_reaches_take_profit
from odyssey_fx.backtest.execution.emergency import gap_breaches_stop, protection_base_price
from odyssey_fx.backtest.execution.protection_hits import touches
from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.common.canonical import digest, encode
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import FillId, PositionId, RunId
from odyssey_fx.common.money import (
    CurrencyCode,
    Money,
    Price,
    PriceOffset,
    Quantity,
    decimal_from_str,
    kernel_context,
)
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import Interval, PhaseRank, ProcessingPoint, UtcTime
from odyssey_fx.evaluation.adapters import search_report
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemExperimentStore,
    read_trade_diagnostics,
    search_directory,
)
from odyssey_fx.evaluation.application import evaluate_run
from odyssey_fx.evaluation.application import trade_diagnostics as stage
from odyssey_fx.evaluation.application.evaluate_run import DiagnosticTradeFacts, TradeRiskFacts
from odyssey_fx.evaluation.application.manifest import RunEvaluationId
from odyssey_fx.evaluation.application.ports import MinuteBars, MinuteBarsUnavailable
from odyssey_fx.evaluation.domain.metrics import TradeRecord, trade_outcome, trade_profit
from odyssey_fx.evaluation.domain.trade_diagnostics import (
    DIAGNOSTICS_VERSION,
    TRADE_DIAGNOSTICS_SCHEMA_VERSION,
    TradeDiagnosticRow,
    TradeDiagnosticsReport,
    build_trade_diagnostics,
    diagnostic_row,
    trade_diagnostics_digest,
)
from odyssey_fx.evaluation.domain.trade_excursions import (
    FillTiming,
    available_excursions,
    minute_read_window,
    trade_excursion,
    unavailable_excursions,
)
from odyssey_fx.evaluation.domain.trade_funnel import unavailable_funnel
from odyssey_fx.evaluation.domain.trade_segments import unavailable_segments
from odyssey_fx.evaluation.domain.trade_widths import (
    WIDTH_CONDITIONS,
    LevelKind,
    SwapAccrual,
    TradeWidthRow,
    WidthCondition,
    WidthOutcome,
    WidthStatus,
    available_widths,
    condition_setting,
    first_touch,
    trade_widths,
    unavailable_widths,
    width_rows,
)
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.marketdata.domain.bar import Bar, Provenance, ProvenanceKind
from tests.fixtures.synthetic import market

_JPY: Final = CurrencyCode("JPY")
_MINUTE_SERIES: Final = market.series(timeframe_id="1m")
_SPREAD: Final = FixedSpread(offset=PriceOffset(decimal_from_str("0.02")))
_ENTRY: Final = UtcTime.parse("2019-03-04T01:00:00Z")
_RUN_END: Final = UtcTime.parse("2019-03-08T12:00:00Z")
_RUN: Final = RunId(ContentDigest.sha256("ab" * 32))
_PHASE: Final = PhaseRank(rank=0, name="EXECUTION_OPEN")

SL75: Final = WidthCondition.STOP_LOSS_0_75
SL50: Final = WidthCondition.STOP_LOSS_0_5
TP1: Final = WidthCondition.TAKE_PROFIT_1
TP15: Final = WidthCondition.TAKE_PROFIT_1_5
TP2: Final = WidthCondition.TAKE_PROFIT_2
TP3: Final = WidthCondition.TAKE_PROFIT_3


def _d(text: str) -> Decimal:
    return decimal_from_str(text)


def _div(numerator: str, denominator: str) -> Decimal:
    with localcontext(kernel_context()):
        return _d(numerator) / _d(denominator)


def _at(minutes: int) -> UtcTime:
    return _ENTRY + timedelta(minutes=minutes)


def _bar(minute: int, open_: str, high: str, low: str, close: str | None = None) -> Bar:
    """入場から `minute` 分後に始まる bid の 1 分足（人工の値）。"""
    start = _at(minute)
    interval = Interval(start=start, end=start + timedelta(minutes=1))
    return Bar(
        series=_MINUTE_SERIES,
        interval=interval,
        open=Price(_d(open_)),
        high=Price(_d(high)),
        low=Price(_d(low)),
        close=Price(_d(close or open_)),
        volume=Decimal(0),
        available_at=interval.end,
        provenance=Provenance(kind=ProvenanceKind.HISTDATA, source_ref="test"),
    )


#: 既定の決済の時刻（時刻の決まる決済。01:10）。
_EXIT: Final = _ENTRY + timedelta(minutes=10)


def _yen(text: str) -> Money:
    return Money(_d(text), _JPY)


def _widths(
    *,
    side: OrderSide = OrderSide.BUY,
    cause: CloseCause | None = CloseCause.STRATEGY_EXIT,
    entry: str = "150.00",
    exit_price: str = "150.10",
    exit_at: UtcTime | Interval = _EXIT,
    price_r: str | None = "0.20",
    one_r: str | None = "2000",
    profit: str = "1000",
    commission: str = "100",
    close_slippage: str | None = "20",
    swaps: tuple[SwapAccrual, ...] | None = None,
    bars: tuple[Bar, ...] = (),
) -> dict[WidthCondition, tuple[WidthOutcome, Decimal | None]]:
    """取引 1 件の近似を、条件ごとの（結果, R の値）にする。

    既定の取引（人工）: 買い、入場の約定価格 150.00、最初のストップロス 149.80（価格の R 0.20）、
    1 R = 2,000 円、実際の取引損益 1,000 円（= 0.5 R）、手数料（入場と決済の和）100 円、決済の
    スリッページ 20 円。
    """
    row = trade_widths(
        fold_index=0,
        trade_seq=1,
        side=side,
        close_cause=cause,
        entry_price=Price(_d(entry)),
        exit_price=Price(_d(exit_price)),
        timing=FillTiming(entry=_ENTRY, exit=exit_at),
        price_r=None if price_r is None else _d(price_r),
        one_r=None if one_r is None else _yen(one_r),
        trade_profit=_yen(profit),
        commission=_yen(commission),
        close_slippage=None if close_slippage is None else _yen(close_slippage),
        swaps=swaps,
        bars=bars,
        spread_model=_SPREAD,
    )
    return {item.condition: (item.outcome, item.value_r) for item in row.results}


# --- 行（人間の決定 9.1-1: 6 行）--------------------------------------------------------------


def test_the_rows_are_two_stop_losses_and_four_take_profits() -> None:
    settings = [condition_setting(condition) for condition in WIDTH_CONDITIONS]
    assert settings == [
        (LevelKind.STOP_LOSS, _d("0.75")),
        (LevelKind.STOP_LOSS, _d("0.5")),
        (LevelKind.TAKE_PROFIT, _d("1")),
        (LevelKind.TAKE_PROFIT, _d("1.5")),
        (LevelKind.TAKE_PROFIT, _d("2")),
        (LevelKind.TAKE_PROFIT, _d("3")),
    ]
    # 狭める向きだけ: ストップロスは 1 倍未満、利確は入場から有利な側。
    assert all(value < 1 for kind, value in settings if kind is LevelKind.STOP_LOSS)
    assert DIAGNOSTICS_VERSION == 2 and TRADE_DIAGNOSTICS_SCHEMA_VERSION == 4


# --- 触れ（9.1-2）・費用（9.1-5）・建玉の 1/k（9.1-7）-----------------------------------------


def test_a_stop_loss_touched_while_holding_closes_at_the_level_with_the_unpriced_costs() -> None:
    """手計算（買い）。0.5 倍のストップロス = 150.00 − 0.5 × 0.20 = 149.90。

    01:02 の分足の安値 149.89 で触れる → 149.90 で決済: 価格の損益 −0.10 ÷（0.5 × 0.20）= −1 R。
    費用: (手数料 100 ＋ 決済のスリッページ 20) ÷（0.5 × 2,000）= 0.12 R → −1.12 R。
    0.75 倍（149.85）には触れない → 実際の 0.5 R を 1/0.75 倍 = 0.6666… R。
    """
    bars = (
        _bar(0, "149.98", "150.05", "149.95"),
        _bar(1, "150.00", "150.08", "149.93"),
        _bar(2, "149.95", "149.96", "149.89"),
        _bar(3, "149.92", "150.12", "149.91"),
    )
    found = _widths(bars=bars)
    assert found[SL50] == (WidthOutcome.TOUCHED, _d("-1.12"))
    assert found[SL75] == (WidthOutcome.ACTUAL, _div("0.5", "0.75"))


def test_a_level_not_touched_keeps_the_actual_result_scaled_by_one_over_k() -> None:
    """触れない取引は実際の決済のまま。ストップロスを k 倍に狭めた行は建玉が 1/k 倍なので、R も
    1/k 倍になる。

    利確の行は k = 1（実際の 0.5 R のまま）。戦略の出口の取引なので、遠い利確も近似できる。
    """
    found = _widths(bars=(_bar(0, "150.00", "150.05", "149.95"),))
    assert found[SL50] == (WidthOutcome.ACTUAL, _d("1"))
    assert found[SL75] == (WidthOutcome.ACTUAL, _div("0.5", "0.75"))
    for condition in (TP15, TP2, TP3):
        assert found[condition] == (WidthOutcome.ACTUAL, _d("0.5"))


def test_a_take_profit_touched_while_holding_closes_at_the_level() -> None:
    """利確 1 R = 150.20（k = 1）。01:01 の高値 150.21 で触れる。

    +1 R − (100 + 20) ÷ 2,000 = 0.94 R。
    """
    bars = (_bar(0, "150.00", "150.10", "149.95"), _bar(1, "150.10", "150.21", "150.05"))
    found = _widths(bars=bars)
    assert found[TP1] == (WidthOutcome.TOUCHED, _d("0.94"))
    assert found[TP15] == (WidthOutcome.ACTUAL, _d("0.5"))


def test_a_missing_close_slippage_record_counts_as_zero() -> None:
    bars = (_bar(0, "150.00", "150.21", "149.95"),)
    assert _widths(bars=bars, close_slippage=None)[TP1] == (WidthOutcome.TOUCHED, _d("0.95"))


def test_a_sell_is_touched_on_the_ask_built_from_the_bid() -> None:
    """売り: 入場 150.00、最初のストップロス 150.20（価格の R 0.20）。ask = bid ＋ 0.02。

    0.5 倍のストップロス 150.10: 01:01 の bid の高値 150.08 → ask 150.10 で触れる → −1 R − 0.12 R。
    利確 1 R = 149.80: 01:00 の bid の安値 149.79 → ask 149.81 で触れない。決済 150.05 も届かない。
    """
    bars = (_bar(0, "149.98", "150.00", "149.79"), _bar(1, "150.00", "150.08", "149.98"))
    found = _widths(side=OrderSide.SELL, exit_price="150.05", bars=bars)
    assert found[SL50] == (WidthOutcome.TOUCHED, _d("-1.12"))
    assert found[SL75][0] is WidthOutcome.ACTUAL
    assert found[TP1] == (WidthOutcome.ACTUAL, _d("0.5"))
    lower = (_bar(0, "149.98", "150.00", "149.78"),)
    assert _widths(side=OrderSide.SELL, exit_price="150.05", bars=lower)[TP1] == (
        WidthOutcome.TOUCHED,
        _d("0.94"),
    )


# --- 同じ分足で両方（9.1-3）---------------------------------------------------------------------


def test_a_bar_touching_both_levels_closes_at_the_stop_loss_first() -> None:
    bar = _bar(0, "150.00", "150.30", "149.85")
    touch = first_touch(
        side=OrderSide.BUY,
        bars=(bar,),
        stop_loss=_d("149.90"),
        take_profit=_d("150.20"),
        spread_model=_SPREAD,
    )
    assert touch is not None
    assert (touch.kind, touch.price, touch.at, touch.gap) == (
        LevelKind.STOP_LOSS,
        _d("149.90"),
        _at(0),
        False,
    )
    # エンジンの判定も同じ足で両方に触れる（子足が無ければ損切りを採用。ADR-0030）。
    protection = ProtectionState(
        version=1,
        stop_loss=Price(_d("149.90")),
        effective_from=bar.key,
        take_profit=Price(_d("150.20")),
    )
    assert touches(OrderSide.BUY, protection, bar, _SPREAD) == (True, True)


# --- 窓開け（9.1-4）: エンジンと同じ向き ---------------------------------------------------------


def test_a_gap_beyond_the_stop_closes_at_the_open_and_beyond_the_take_profit_at_the_level() -> None:
    """買い: 01:01 の始値 149.85 が 0.5 倍のストップロス 149.90 を越えて始まる → 始値で決済。

    価格の損益 −0.15 ÷ 0.10 = −1.5 R、費用 0.12 R → −1.62 R。
    利確 2 R = 150.40 を越えて始まる始値 150.45 → 水準 150.40 で決済（2 R − 0.06 R = 1.94 R）。
    """
    down = (_bar(0, "150.00", "150.05", "149.95"), _bar(1, "149.85", "149.88", "149.80"))
    assert _widths(bars=down)[SL50] == (WidthOutcome.TOUCHED, _d("-1.62"))
    up = (_bar(0, "150.00", "150.05", "149.95"), _bar(1, "150.45", "150.50", "150.44"))
    found = _widths(bars=up)
    assert found[TP2] == (WidthOutcome.TOUCHED, _d("1.94"))
    # 利確 1 R（150.20）も同じ分足の始値で越える → 水準で決済（有利に飛んだ分は足さない）。
    assert found[TP1] == (WidthOutcome.TOUCHED, _d("0.94"))


@pytest.mark.parametrize("side", [OrderSide.BUY, OrderSide.SELL])
@pytest.mark.parametrize(
    ("open_", "high", "low"),
    [
        ("149.85", "149.88", "149.80"),
        ("150.45", "150.50", "150.44"),
        ("150.00", "150.30", "149.85"),
        ("150.00", "150.05", "149.95"),
        ("149.90", "149.95", "149.90"),
        ("150.18", "150.25", "150.15"),
    ],
)
def test_the_touch_and_the_gap_agree_with_the_engine(
    side: OrderSide, open_: str, high: str, low: str
) -> None:
    """人工の分足ごとに、近似の触れの判定・窓開けの決済の価格がエンジンの決まりと同じ向きか。

    エンジン: 窓開けは `gap_breaches_stop`（ストップロス）→ `protection_base_price` の基準価格、
    `_gap_reaches_take_profit`（利確）→ 利確の水準。足の中は `touches`（両方なら損切り）。
    """
    buy = side is OrderSide.BUY
    stop = _d("149.90") if buy else _d("150.10")
    take = _d("150.20") if buy else _d("149.80")
    bar = _bar(0, open_, high, low)
    protection = ProtectionState(
        version=1, stop_loss=Price(stop), effective_from=bar.key, take_profit=Price(take)
    )
    closing = OrderSide.SELL if buy else OrderSide.BUY
    if gap_breaches_stop(side, protection, bar.open, _SPREAD):
        base, applied = protection_base_price(closing, Price(stop), bar.open, _SPREAD)
        engine: tuple[LevelKind, Decimal] | None = (
            LevelKind.STOP_LOSS,
            (_SPREAD.ask_from_bid(base) if applied and not buy else base).value,
        )
    elif _gap_reaches_take_profit(side, Price(take), bar.open, _SPREAD):
        engine = (LevelKind.TAKE_PROFIT, take)
    else:
        stop_hit, take_hit = touches(side, protection, bar, _SPREAD)
        engine = (
            (LevelKind.STOP_LOSS, stop)
            if stop_hit
            else (LevelKind.TAKE_PROFIT, take)
            if take_hit
            else None
        )
    touch = first_touch(
        side=side, bars=(bar,), stop_loss=stop, take_profit=take, spread_model=_SPREAD
    )
    assert (None if touch is None else (touch.kind, touch.price)) == engine


# --- 決済の分足（追加 1）--------------------------------------------------------------------


def test_the_exit_minute_is_not_read_but_the_exit_price_beyond_the_level_touches_it() -> None:
    """ストップロスで決済（1 分の足の区間 [01:03, 01:04)、決済の価格 149.79）。

    保有中（01:00〜01:02）は 0.5 倍の 149.90 に届かない。決済の分足の安値 149.00 は読まない。
    決済の価格 149.79 が 149.90 を越えている → 決済の分足で届いたとみなし、水準 149.90 で決済。
    決済の分足の始値 149.88 が 149.90 を越えていれば、その始値で決済（窓開けと同じ）。
    """
    holding = (
        _bar(0, "150.00", "150.05", "149.95"),
        _bar(1, "149.96", "150.00", "149.92"),
        _bar(2, "149.94", "149.98", "149.91"),
    )
    common: dict[str, Any] = {
        "cause": CloseCause.STOP_LOSS,
        "exit_price": "149.79",
        "exit_at": Interval(_at(3), _at(4)),
        "profit": "-2120",
    }
    level = _widths(bars=(*holding, _bar(3, "149.91", "149.95", "149.00")), **common)
    assert level[SL50] == (WidthOutcome.TOUCHED, _d("-1.12"))
    opened = _widths(bars=(*holding, _bar(3, "149.88", "149.95", "149.00")), **common)
    # −0.12 ÷ 0.10 = −1.2 R、費用 0.12 R。
    assert opened[SL50] == (WidthOutcome.TOUCHED, _d("-1.32"))
    # 利確の行: 保有中に届かず、決済の価格も届かない（損失の側）→ 実際のまま（−1.06 R）。
    assert opened[TP1] == (WidthOutcome.ACTUAL, _d("-1.06"))


def test_an_exit_minute_without_a_record_closes_at_the_level() -> None:
    """PR #483 の仮置き 2 の決定: 決済の分足の記録が無いときは、窓開けを見ずに水準で決済する。

    上のテストと同じ取引（保有中は 149.91 以上、決済の価格 149.79）で、01:03 の 1 分足が無い
    （記録の無い分）。決済の分足の始値を確かめられないので、水準 149.90 で決済 → −1 R − 0.12 R。
    始値 149.88 の分足があれば −1.32 R になる（上のテスト）ので、始値を読んでいないと分かる。
    """
    holding = (
        _bar(0, "150.00", "150.05", "149.95"),
        _bar(1, "149.96", "150.00", "149.92"),
        _bar(2, "149.94", "149.98", "149.91"),
    )
    found = _widths(
        bars=holding,
        cause=CloseCause.STOP_LOSS,
        exit_price="149.79",
        exit_at=Interval(_at(3), _at(4)),
        profit="-2120",
    )
    assert found[SL50] == (WidthOutcome.TOUCHED, _d("-1.12"))
    # 後の分（01:05）の足があっても、決済の分足の始値の代わりには使わない。
    later = _widths(
        bars=(*holding, _bar(5, "149.50", "149.60", "149.40")),
        cause=CloseCause.STOP_LOSS,
        exit_price="149.79",
        exit_at=Interval(_at(3), _at(4)),
        profit="-2120",
    )
    assert later[SL50] == (WidthOutcome.TOUCHED, _d("-1.12"))


def test_the_exit_minute_highs_are_not_read_for_the_take_profit() -> None:
    """戦略の出口で決済した分足の高値 150.30 は 1 R（150.20）を越えるが読まない → 実際のまま。"""
    bars = (_bar(0, "150.00", "150.10", "149.95"), _bar(10, "150.10", "150.30", "150.05"))
    assert _widths(bars=bars)[TP1] == (WidthOutcome.ACTUAL, _d("0.5"))


# --- 近似できない取引（9.1-7）----------------------------------------------------------------


def test_a_farther_take_profit_than_a_take_profit_exit_cannot_be_approximated() -> None:
    """利確で決済（決済の価格 150.39。実際の利確は 2 R 付近）。

    1 R（150.20）・1.5 R（150.30）は決済の価格が越えている → 決済の分足で届いたとみなす。
    2 R（150.40）・3 R（150.60）は決済の価格より遠い → 近似できない（決済の後の値動きが要る）。
    ストップロスの行は触れなければ実際のまま。
    """
    found = _widths(cause=CloseCause.TAKE_PROFIT, exit_price="150.39", profit="3780")
    assert found[TP1] == (WidthOutcome.TOUCHED, _d("0.94"))
    assert found[TP15] == (WidthOutcome.TOUCHED, _d("1.44"))
    assert found[TP2] == (WidthOutcome.NOT_APPROXIMABLE, None)
    assert found[TP3] == (WidthOutcome.NOT_APPROXIMABLE, None)
    assert found[SL50] == (WidthOutcome.ACTUAL, _d("3.78"))


def test_the_other_exits_keep_the_actual_result_and_an_unknown_cause_cannot_be_approximated() -> (
    None
):
    for cause in (CloseCause.STRATEGY_EXIT, CloseCause.EMERGENCY, CloseCause.STOP_LOSS):
        assert _widths(cause=cause)[TP3] == (WidthOutcome.ACTUAL, _d("0.5"))
    assert _widths(cause=None)[TP3] == (WidthOutcome.NOT_APPROXIMABLE, None)


def test_a_trade_without_r_is_not_approximated() -> None:
    assert _widths(price_r=None) == {}
    assert _widths(one_r=None) == {}


# --- スワップ（追加 3）----------------------------------------------------------------------


def test_only_the_swaps_before_the_new_exit_are_added_and_scaled() -> None:
    """日替わり 2 回（01:01 に +40 円、01:05 に +60 円）。0.5 倍のストップロスに 01:02 で触れる。

    01:01 の付与だけを足す: +40 ÷（0.5 × 2,000）= +0.04 R → −1.12 + 0.04 = −1.08 R。
    触れた分足の始まりと同じ時刻の日替わりは足す（その時刻には建玉を持っていた）。
    """
    bars = (
        _bar(0, "150.00", "150.05", "149.95"),
        _bar(1, "149.96", "150.00", "149.92"),
        _bar(2, "149.95", "149.96", "149.89"),
    )
    swaps = (
        SwapAccrual(rollover_at=_at(5), amount=_yen("60")),
        SwapAccrual(rollover_at=_at(1), amount=_yen("40")),
    )
    assert _widths(bars=bars, swaps=swaps)[SL50] == (WidthOutcome.TOUCHED, _d("-1.08"))
    at_touch = (SwapAccrual(rollover_at=_at(2), amount=_yen("40")),)
    assert _widths(bars=bars, swaps=at_touch)[SL50] == (WidthOutcome.TOUCHED, _d("-1.08"))
    assert _widths(bars=bars, swaps=None)[SL50] == (WidthOutcome.TOUCHED, _d("-1.12"))


# --- 円以外の通貨ペア（9.1-6）---------------------------------------------------------------


def test_a_pair_settled_outside_yen_is_computed_in_r_without_conversion() -> None:
    """EURUSD の人工の取引: 入場 1.1000、最初のストップロス 1.0980（価格の R 0.0020）、
    1 R = 3,000 円。

    0.5 倍のストップロス 1.0990 に触れる: 価格 −0.0010 ÷ 0.0010 = −1 R（通貨によらない）。
    費用 (150 ＋ 30) 円 ÷（0.5 × 3,000 円）= 0.12 R（記録の円の額のまま。価格の通貨へ戻さない）。
    """
    spread = FixedSpread(offset=PriceOffset(_d("0.0001")))
    row = trade_widths(
        fold_index=0,
        trade_seq=1,
        side=OrderSide.BUY,
        close_cause=CloseCause.STRATEGY_EXIT,
        entry_price=Price(_d("1.1000")),
        exit_price=Price(_d("1.1015")),
        timing=FillTiming(entry=_ENTRY, exit=_at(10)),
        price_r=_d("0.0020"),
        one_r=_yen("3000"),
        trade_profit=_yen("2250"),
        commission=_yen("150"),
        close_slippage=_yen("30"),
        swaps=None,
        bars=(_bar(0, "1.1000", "1.1005", "1.0989"),),
        spread_model=spread,
    )
    found = {item.condition: (item.outcome, item.value_r) for item in row.results}
    assert found[SL50] == (WidthOutcome.TOUCHED, _d("-1.12"))
    assert row.actual_r == _d("0.75")


def test_money_in_another_currency_is_refused() -> None:
    with pytest.raises(KernelValueError, match="account currency"):
        trade_widths(
            fold_index=0,
            trade_seq=1,
            side=OrderSide.BUY,
            close_cause=None,
            entry_price=Price(_d("150.00")),
            exit_price=Price(_d("150.10")),
            timing=FillTiming(entry=_ENTRY, exit=_at(10)),
            price_r=_d("0.20"),
            one_r=_yen("2000"),
            trade_profit=_yen("1000"),
            commission=Money(_d("1"), CurrencyCode("USD")),
            close_slippage=None,
            swaps=None,
            bars=(),
            spread_model=_SPREAD,
        )


# --- 表（追加 2）と件数の守り ------------------------------------------------------------------


def _row(seq: int, *, actual: str | None = "0.5", farther: bool = False) -> TradeWidthRow:
    if actual is None:
        return TradeWidthRow(fold_index=0, trade_seq=seq, actual_r=None, results=())
    results = trade_widths(
        fold_index=0,
        trade_seq=seq,
        side=OrderSide.BUY,
        close_cause=CloseCause.TAKE_PROFIT if farther else CloseCause.STRATEGY_EXIT,
        entry_price=Price(_d("150.00")),
        exit_price=Price(_d("150.10")),
        timing=FillTiming(entry=_ENTRY, exit=_at(10)),
        price_r=_d("0.20"),
        one_r=_yen("2000"),
        trade_profit=_yen(str(_d(actual) * 2000)),
        commission=_yen("100"),
        close_slippage=_yen("20"),
        swaps=None,
        bars=(_bar(0, "150.00", "150.21", "149.95"),),
        spread_model=_SPREAD,
    ).results
    return TradeWidthRow(fold_index=0, trade_seq=seq, actual_r=_d(actual), results=results)


def test_the_table_shows_values_from_30_trades_with_r_and_counts_below() -> None:
    """R が決まる 29 件 ＋ 決まらない 1 件 → 件数だけ。30 件で合計と平均。"""
    rows = width_rows([_row(seq) for seq in range(1, 30)] + [_row(30, actual=None)])
    actual = rows[0]
    assert (actual.condition, actual.trade_count, actual.r_count) == (None, 30, 29)
    assert actual.total_r is None and not actual.values_shown
    rows = width_rows([_row(seq) for seq in range(1, 31)])
    actual, sl75, sl50, tp1 = rows[0], rows[1], rows[2], rows[3]
    assert (actual.total_r, actual.mean_r) == (_d("15.0"), _d("0.5"))
    assert (sl50.condition, sl50.touched_count, sl50.total_r) == (SL50, 0, _d("30.0"))
    # 0.5 ÷ 0.75 の 30 件の和を 30 で割る（十進数の 28 桁の丸めの分だけずれる）。
    assert sl75.condition is SL75 and sl75.mean_r is not None
    assert abs(sl75.mean_r - _div("0.5", "0.75")) < _d("1E-20")
    # 利確 1 R（150.20）は 01:00 の高値 150.21 で触れる: 1 − 0.06 = 0.94 R。
    assert (tp1.touched_count, tp1.mean_r) == (30, _d("0.94"))
    assert [row.condition for row in rows] == [None, *WIDTH_CONDITIONS]


def test_a_row_with_a_trade_that_cannot_be_approximated_has_no_total() -> None:
    rows = width_rows([_row(seq) for seq in range(1, 30)] + [_row(30, farther=True)])
    by_condition = {row.condition: row for row in rows}
    assert by_condition[TP3].unapproximable_count == 1
    assert by_condition[TP3].total_r is None and by_condition[TP3].mean_r is None
    assert by_condition[TP1].unapproximable_count == 0 and by_condition[TP1].total_r is not None
    assert by_condition[None].total_r is not None


def test_the_touched_count_holds_both_holding_and_exit_minute_touches() -> None:
    """PR #483 の仮置き 10 の決定: 「新しい水準に触れた件数」は両方を数える。

    0.5 倍のストップロス 149.90 に、人工の取引 3 種類を 10 件ずつ当てる:
    - 保有中に届く（01:01 の安値 149.89）: 10 件
    - 保有中は届かず、ストップロス 149.80 で決済した価格 149.79 で決済の分足で届いたとみなす: 10 件
    - どちらでも届かない（戦略の出口 150.10）: 10 件
    → 触れた件数 20。
    """

    def trade(seq: int, kind: str) -> TradeWidthRow:
        holding = (
            _bar(0, "150.00", "150.05", "149.95"),
            _bar(1, "149.96", "150.00", "149.89" if kind == "holding" else "149.92"),
        )
        stopped = kind != "untouched"
        return trade_widths(
            fold_index=0,
            trade_seq=seq,
            side=OrderSide.BUY,
            close_cause=CloseCause.STOP_LOSS if stopped else CloseCause.STRATEGY_EXIT,
            entry_price=Price(_d("150.00")),
            exit_price=Price(_d("149.79" if stopped else "150.10")),
            timing=FillTiming(entry=_ENTRY, exit=Interval(_at(3), _at(4))),
            price_r=_d("0.20"),
            one_r=_yen("2000"),
            trade_profit=_yen("-2120" if stopped else "1000"),
            commission=_yen("100"),
            close_slippage=_yen("20"),
            swaps=None,
            bars=holding,
            spread_model=_SPREAD,
        )

    trades = [
        trade(seq, kind)
        for seq, kind in enumerate(
            ["holding"] * 10 + ["exit_minute"] * 10 + ["untouched"] * 10, start=1
        )
    ]
    row = {item.condition: item for item in width_rows(trades)}[SL50]
    assert (row.r_count, row.touched_count, row.unapproximable_count) == (30, 20, 0)
    # 触れた 20 件はどちらも水準 149.90 で決済（−1.12 R）、触れない 10 件は 0.5 R × 2 = 1 R。
    assert row.total_r == _d("-12.4")


def test_widths_carry_their_reason_when_unavailable() -> None:
    gone = unavailable_widths("1 分足が無い（試験）")
    assert gone.status is WidthStatus.UNAVAILABLE and gone.rows is None
    with pytest.raises(KernelValueError):
        unavailable_widths("")
    ready = available_widths([_row(2), _row(1)])
    assert [row.key for row in ready.trades] == [(0, 1), (0, 2)]


# --- 成果物（形式の版 4）----------------------------------------------------------------------


def _trade(seq: int, *, realized: str = "1050") -> TradeRecord:
    gross = _yen(realized)
    commission = _yen("50")
    profit = trade_profit(gross, commission)
    return TradeRecord(
        trade_seq=seq,
        position_id=PositionId(seq=seq),
        opportunity_id=None,
        symbol=Symbol("USDJPY"),
        side=OrderSide.BUY,
        quantity=Quantity(_d("10000")),
        entry_fill_id=FillId(seq=2 * seq - 1),
        entry_price=Price(_d("150.00")),
        entry_at=ProcessingPoint(time=_ENTRY, phase=_PHASE, sequence=0),
        close_fill_id=FillId(seq=2 * seq),
        exit_price=Price(_d("150.10")),
        exit_at=ProcessingPoint(time=_at(10), phase=_PHASE, sequence=0),
        close_cause=CloseCause.STRATEGY_EXIT,
        realized=gross,
        holding=timedelta(minutes=10),
        outcome=trade_outcome(profit),
        entry_commission=commission,
        entry_slippage_in_price=None,
        entry_spread_in_price=None,
        close_commission=_yen("50"),
        close_slippage_in_price=_yen("20"),
        close_spread_in_price=None,
        trade_profit=profit,
        swap_total=None,
        swap_accrual_count=None,
        swap_assumed_count=None,
    )


def _diagnostic(trade: TradeRecord) -> TradeDiagnosticRow:
    return diagnostic_row(
        fold_index=0,
        run_id=_RUN,
        trade=trade,
        risk=_yen("2000"),
        initial_stop=Price(_d("149.80")),
    )


_BARS: Final = (_bar(0, "150.00", "150.21", "149.95"),)


def _report(count: int = 3) -> TradeDiagnosticsReport:
    trades = [_trade(seq) for seq in range(1, count + 1)]
    rows = [_diagnostic(trade) for trade in trades]
    timing = FillTiming(entry=_ENTRY, exit=_at(10))
    measured = [
        trade_excursion(
            fold_index=0,
            trade_seq=trade.trade_seq,
            outcome=trade.outcome,
            side=trade.side,
            entry_price=trade.entry_price,
            exit_price=trade.exit_price,
            timing=timing,
            price_r=row.price_r,
            run_end=_RUN_END,
            bars=_BARS,
            unrecorded=(),
            published_at=lambda bar: bar.available_at,
            spread_model=_SPREAD,
            pip_size=_d("0.01"),
        )
        for trade, row in zip(trades, rows, strict=True)
    ]
    approximated = [
        trade_widths(
            fold_index=0,
            trade_seq=trade.trade_seq,
            side=trade.side,
            close_cause=trade.close_cause,
            entry_price=trade.entry_price,
            exit_price=trade.exit_price,
            timing=timing,
            price_r=row.price_r,
            one_r=row.one_r,
            trade_profit=row.trade_profit,
            commission=row.commission,
            close_slippage=trade.close_slippage_in_price,
            swaps=None,
            bars=_BARS,
            spread_model=_SPREAD,
        )
        for trade, row in zip(trades, rows, strict=True)
    ]
    return build_trade_diagnostics(
        variant=Variant.STANDARD,
        folds=(0,),
        trades=rows,
        excursions=available_excursions(measured),
        segments=unavailable_segments("試験: 区分を決めない"),
        funnel=unavailable_funnel("試験: 集計を読まない"),
        widths=available_widths(approximated),
    )


def test_the_report_holds_the_widths_of_the_same_trades() -> None:
    report = _report()
    assert (report.schema_version, report.diagnostics_version) == (4, 2)
    assert report.widths is not None and report.widths.status is WidthStatus.AVAILABLE
    assert [row.key for row in report.widths.trades] == [(0, 1), (0, 2), (0, 3)]
    assert trade_diagnostics_digest(report) == digest(report)


def test_widths_that_disagree_with_the_report_are_refused() -> None:
    report = _report()
    assert report.widths is not None
    with pytest.raises(KernelValueError, match="same trades"):
        replace(report, widths=available_widths(report.widths.trades[:-1]))
    wrong = [replace(row, actual_r=_d("9")) for row in report.widths.trades]
    with pytest.raises(KernelValueError, match="actual R"):
        replace(report, widths=available_widths(wrong))
    with pytest.raises(KernelValueError, match="only with the excursions"):
        replace(report, excursions=unavailable_excursions("試験"))
    with pytest.raises(KernelValueError, match="carries the widths"):
        replace(report, widths=None)
    with pytest.raises(KernelValueError, match="schema version 3 has no widths"):
        replace(report, schema_version=3, diagnostics_version=1)
    with pytest.raises(KernelValueError, match="diagnostics_version must be 2"):
        replace(report, diagnostics_version=1)


def _store(tmp_path: Path) -> FileSystemExperimentStore:
    return FileSystemExperimentStore(
        root=tmp_path,
        experiment_name="widths",
        experiment_version=1,
        identity_of=lambda manifest: manifest.experiment_id,
    )


@pytest.mark.parametrize("unavailable", [False, True])
def test_the_report_round_trips_with_its_widths(tmp_path: Path, unavailable: bool) -> None:
    store = _store(tmp_path)
    report = _report()
    if unavailable:
        report = replace(report, widths=unavailable_widths("幅の近似を計算できない（試験）"))
    store.write_trade_diagnostics(report)
    read = read_trade_diagnostics(store.directory, Variant.STANDARD)
    assert read == report
    assert trade_diagnostics_digest(read) == digest(report)


def test_a_schema_3_report_of_implementation_pr_3_is_still_read(tmp_path: Path) -> None:
    """実装 PR 3 のコードが書いた成果物（形式の版 3・診断の版 1。`widths` が無い）を読める。"""
    store = _store(tmp_path)
    payload = json.loads(encode(_report()))
    del payload["widths"]
    payload["schema_version"] = 3
    payload["diagnostics_version"] = 1
    path = search_directory(store.directory) / "trade_diagnostics_standard.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode(payload))
    read = read_trade_diagnostics(store.directory, Variant.STANDARD)
    assert read is not None and read.schema_version == 3 and read.widths is None
    assert trade_diagnostics_digest(read) == digest(payload)
    payload["widths"] = None
    path.write_bytes(encode(payload))
    with pytest.raises(KernelValueError, match="not a valid trade diagnostics report"):
        read_trade_diagnostics(store.directory, Variant.STANDARD)


# --- レポートの小見出し（成果物を写すだけ）---------------------------------------------------


def _lines(report: TradeDiagnosticsReport) -> str:
    inputs: Any = SimpleNamespace(stopped=False, trade_diagnostics=report)
    return "\n".join(search_report._trade_diagnostics_lines(inputs))


_HEADING: Final = "##### 10. ストップロスと利確の幅の近似（狭める向きだけ。再実行の代わりではない）"
_FEW: Final = "件数が少ない（30 件未満）"


def test_the_subsection_shows_the_width_table_after_item_9_with_its_limits() -> None:
    text = _lines(_report())
    head, tail = text.split(_HEADING)
    assert "##### 9. 曜日ごとの損益" in head
    assert f"| 実際の損益（今のまま） | 3 | 3 | — | — | {_FEW} | {_FEW} |" in tail
    assert f"| ストップロスを 0.75 倍の距離に狭める | 3 | 3 | 0 | 0 | {_FEW} | {_FEW} |" in tail
    assert f"| 利確を入場から 1 R に置く | 3 | 3 | 3 | 0 | {_FEW} | {_FEW} |" in tail
    for limit in (
        "後の取引との重なり",
        "複利",
        "戦略の出口の動きの変化",
        "換算の率の差",
        "建玉の丸め・上限・証拠金の制約",
        "決済の分足の中だけで新しい水準に届いた可能性",
        "**再実行の代わりではない**",
        # 「狭める」はトレーリングではなく、最初から近くに置いた場合（PR #483 の仮置き 1 の決定）。
        "最初からストップロスを近くに置いた場合のこと（保有中にストップロスを動かすトレーリングの"
        "話ではない）",
        "建玉に合わせて数える",
    ):
        assert limit in tail, limit


def test_the_subsection_shows_the_values_from_30_trades() -> None:
    """30 件（取引損益 1,000 円 = 0.5 R）: 利確 1 R に 01:00 で触れる → 1 − (100 + 20) ÷ 2,000。"""
    text = _lines(_report(30))
    assert "| 実際の損益（今のまま） | 30 | 30 | — | — | 15 | 0.5 |" in text
    assert "| ストップロスを 0.5 倍の距離に狭める | 30 | 30 | 0 | 0 | 30 | 1 |" in text
    assert "| 利確を入場から 1 R に置く | 30 | 30 | 30 | 0 | 28.2 | 0.94 |" in text


def test_the_subsection_says_why_the_widths_are_missing() -> None:
    report = _report()
    gone = replace(report, widths=unavailable_widths("幅の近似を計算できない（試験）"))
    assert "幅の近似を出せない: 幅の近似を計算できない（試験）" in _lines(gone)
    old = replace(report, schema_version=3, diagnostics_version=1, widths=None)
    assert "取引の診断の実装 PR 4 より前に実行した版" in _lines(old)


def test_a_row_with_a_trade_that_cannot_be_approximated_says_so() -> None:
    report = _report(30)
    assert report.widths is not None
    trades = list(report.widths.trades)
    trades[0] = replace(
        trades[0],
        results=tuple(
            replace(item, outcome=WidthOutcome.NOT_APPROXIMABLE, value_r=None)
            if item.condition is TP3
            else item
            for item in trades[0].results
        ),
    )
    text = _lines(replace(report, widths=available_widths(trades)))
    shown = "近似できない取引がある（1 件）ので出さない"
    assert f"| 利確を入場から 3 R に置く | 30 | 30 | 0 | 1 | {shown} | {shown} |" in text


# --- application の組み立て -----------------------------------------------------------------


class _Source:
    def __init__(self, result: MinuteBars | MinuteBarsUnavailable) -> None:
        self.result = result

    def minute_bars(
        self, variant: Variant, bounds: Interval, window: Interval
    ) -> MinuteBars | MinuteBarsUnavailable:
        return self.result


def _fold(swaps: tuple[tuple[SwapAccrual, ...], ...] | None) -> Any:
    trades = (_trade(1), _trade(2))
    facts = DiagnosticTradeFacts(
        closed_trades=trades,
        risks=tuple(
            TradeRiskFacts(
                position_id=trade.position_id, risk=_yen("2000"), initial_stop=Price(_d("149.80"))
            )
            for trade in trades
        ),
        timings=tuple(FillTiming(entry=_ENTRY, exit=_at(10)) for _ in trades),
        run_interval=Interval(UtcTime.parse("2019-03-01T00:00:00Z"), _RUN_END),
        position_count=len(trades),
        swaps=swaps,
    )
    return stage._FoldTrades(
        fold_index=0,
        run_id=_RUN,
        facts=facts,
        rows=tuple(_diagnostic(trade) for trade in trades),
        run_evaluation_id=RunEvaluationId(ContentDigest.sha256("ef" * 32)),
    )


def _bars_source() -> _Source:
    bars = (
        _bar(0, "150.00", "150.05", "149.95"),
        _bar(1, "149.96", "150.00", "149.92"),
        _bar(2, "149.95", "149.96", "149.89"),
    )
    return _Source(
        MinuteBars(
            bars=bars,
            unrecorded=(),
            published_at=lambda bar: bar.available_at,
            spread_model=_SPREAD,
            pip_size=_d("0.01"),
        )
    )


def test_the_stage_approximates_each_trade_with_its_swaps() -> None:
    swaps = ((SwapAccrual(rollover_at=_at(1), amount=_yen("40")),), ())
    excursions, widths = stage._minute_measures(Variant.STANDARD, [_fold(swaps)], _bars_source())
    assert widths.status is WidthStatus.AVAILABLE
    first, second = (
        {item.condition: item.value_r for item in row.results} for row in widths.trades
    )
    assert (first[SL50], second[SL50]) == (_d("-1.08"), _d("-1.12"))
    assert len(excursions.trades) == len(widths.trades) == 2


class _WindowSource:
    """読み出しの口と同じく、要求された区間に収まる足（終わり ≦ 区間の終わり）だけを返す。"""

    def __init__(self, bars: tuple[Bar, ...]) -> None:
        self.bars = bars
        self.windows: list[Interval] = []

    def minute_bars(
        self, variant: Variant, bounds: Interval, window: Interval
    ) -> MinuteBars | MinuteBarsUnavailable:
        self.windows.append(window)
        return MinuteBars(
            bars=tuple(
                bar
                for bar in self.bars
                if window.start <= bar.bar_start and bar.bar_end <= window.end
            ),
            unrecorded=(),
            published_at=lambda bar: bar.available_at,
            spread_model=_SPREAD,
            pip_size=_d("0.01"),
        )


def _held_fold(exit_minute: int, exit_price: str) -> Any:
    """ストップロスで、分の始まりちょうど（時刻の決まる決済）に決済した 1 件の取引の fold。"""
    base = _trade(1)
    realized = _yen("-4950")
    profit = trade_profit(realized, _yen("50"))
    trade = replace(
        base,
        close_cause=CloseCause.STOP_LOSS,
        exit_price=Price(_d(exit_price)),
        exit_at=ProcessingPoint(time=_at(exit_minute), phase=_PHASE, sequence=0),
        holding=timedelta(minutes=exit_minute),
        realized=realized,
        trade_profit=profit,
        outcome=trade_outcome(profit),
    )
    facts = DiagnosticTradeFacts(
        closed_trades=(trade,),
        risks=(
            TradeRiskFacts(
                position_id=trade.position_id, risk=_yen("2000"), initial_stop=Price(_d("149.80"))
            ),
        ),
        timings=(FillTiming(entry=_ENTRY, exit=_at(exit_minute)),),
        run_interval=Interval(UtcTime.parse("2019-03-01T00:00:00Z"), _RUN_END),
        position_count=1,
        swaps=None,
    )
    return stage._FoldTrades(
        fold_index=0,
        run_id=_RUN,
        facts=facts,
        rows=(_diagnostic(trade),),
        run_evaluation_id=RunEvaluationId(ContentDigest.sha256("ef" * 32)),
    )


def test_a_gap_stop_after_24_hours_closes_at_the_exit_minute_open() -> None:
    """2026-12-17 の人間の決定（PR #483 の追加の要決定。Codex 3 巡目の指摘）。

    48 時間持った買い（入場 150.00、価格の R 0.20）が、1 分足の始まりちょうど（03-06 01:00）に
    149.50 で損切りされた（時刻の決まる決済）。保有中は 149.91 以上で、0.5 倍のストップロス 149.90
    に届かない。読む区間は決済の分足の終わり（01:01）まで延び、決済の分足の始値 149.50 が 149.90 を
    越えている → 始値で決済: −0.50 ÷ 0.10 = −5 R、費用 (100 ＋ 20) ÷ 1,000 = 0.12 R → −5.12 R。
    決済の分足の高値・安値（149.99・149.40）は使わない。最大含み益などの値は、決済の分足を読む前と同じ。
    """
    holding = (
        _bar(0, "150.00", "150.05", "149.95"),
        _bar(1, "149.98", "150.10", "149.92"),
        _bar(2879, "149.95", "149.97", "149.91"),
    )
    exit_bar = _bar(2880, "149.50", "149.99", "149.40")
    source = _WindowSource((*holding, exit_bar))
    excursions, widths = stage._minute_measures(
        Variant.STANDARD, [_held_fold(2880, "149.50")], source
    )
    assert source.windows == [Interval(_ENTRY, _at(2881))]
    assert widths.status is WidthStatus.AVAILABLE
    found = {item.condition: (item.outcome, item.value_r) for item in widths.trades[0].results}
    assert found[SL50] == (WidthOutcome.TOUCHED, _d("-5.12"))
    # 最大含み益などは、決済の分足を読まない区間（〜01:00）で測った値と同じ。
    before, _ = stage._minute_measures(
        Variant.STANDARD, [_held_fold(2880, "149.50")], _WindowSource(holding)
    )
    assert excursions == before
    # 決済の分足の記録が無いときは、仮置き 2 の決定のまま水準で決済（−1 R − 0.12 R）。
    _, missing = stage._minute_measures(
        Variant.STANDARD, [_held_fold(2880, "149.50")], _WindowSource(holding)
    )
    assert {item.condition: item.value_r for item in missing.trades[0].results}[SL50] == _d("-1.12")


def test_a_trade_within_24_hours_reads_the_same_window_as_before() -> None:
    """24 時間以内の取引は、読む区間（入場 ＋ 24 時間まで）も幅の近似の値も変わらない。

    3 時間後（04:00）に分の始まりちょうどで損切りされた取引。決済の分足は前から読む区間に入って
    いた（窓開けの始値 149.85 で 0.5 倍のストップロスを決済: −1.5 R − 0.12 R = −1.62 R）。
    """
    holding = (_bar(0, "150.00", "150.05", "149.95"), _bar(179, "149.95", "149.97", "149.91"))
    source = _WindowSource((*holding, _bar(180, "149.85", "149.90", "149.70")))
    _, widths = stage._minute_measures(Variant.STANDARD, [_held_fold(180, "149.70")], source)
    assert source.windows == [Interval(_ENTRY, _at(1440))]
    assert {item.condition: item.value_r for item in widths.trades[0].results}[SL50] == _d("-1.62")
    timing = FillTiming(entry=_ENTRY, exit=_at(180))
    run = Interval(UtcTime.parse("2019-03-01T00:00:00Z"), _RUN_END)
    assert minute_read_window(timing, run) == Interval(_ENTRY, _ENTRY + timedelta(hours=24))


def test_widths_that_cannot_be_computed_leave_the_excursions() -> None:
    swaps = ((SwapAccrual(rollover_at=_at(1), amount=Money(_d("1"), CurrencyCode("USD"))),), ())
    excursions, widths = stage._minute_measures(Variant.STANDARD, [_fold(swaps)], _bars_source())
    assert excursions.status.value == "AVAILABLE"
    assert widths.status is WidthStatus.UNAVAILABLE
    assert "幅の近似を計算できない" in (widths.reason or "")


def test_the_swap_accruals_are_grouped_by_position_in_time_order() -> None:
    def accrual(position: int, at: str, amount: str) -> dict[str, str]:
        return {
            "position_id": str(PositionId(seq=position)),
            "rollover_at": at,
            "amount_account_amount": amount,
            "amount_account_currency": "JPY",
        }

    reads: Any = {
        TraceTable.SWAP_ACCRUALS: SimpleNamespace(
            records=(
                accrual(1, "2019-03-05T22:00:00Z", "30"),
                accrual(2, "2019-03-04T22:00:00Z", "-5"),
                accrual(1, "2019-03-04T22:00:00Z", "20"),
            )
        )
    }
    found = evaluate_run._swap_accruals(reads, (_trade(1), _trade(2), _trade(3)))
    assert found is not None
    assert [[item.amount.amount for item in group] for group in found] == [
        [_d("20"), _d("30")],
        [_d("-5")],
        [],
    ]
    assert evaluate_run._swap_accruals({}, (_trade(1),)) is None
