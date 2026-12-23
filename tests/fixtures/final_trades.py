"""最終検証の通しのテストで取引を起こす、封印した期間の人工の足（D55 第3節。決定 1・2）。

**人工データだけ**（価格はすべて架空の値。2024 年の日付も人工の足の日付で、実データの値ではない）。

検証戦略 B の 3 つの条件（日足の終値が平均より上、1 時間足の終値が直前の日足の高値より上、15 分足の
終値が平均より上）を、日足の平均がそろう最後の 1 週間に 2 回だけ成り立たせる:

- 1 つ目の買い（2024-03-26 09:00Z）は、日をまたいだ後に損切りの線に触れて**完了した取引**になる。
- 2 つ目の買い（2024-03-28 09:00Z）は、日をまたいで期間の終わりまで残り、**仮決済**になる。

**1 時間足と 15 分足を同じ表から作る**。行は毎時 0 分に始まり、中の足は全部同じ 4 本値なので、
15 分足を 4 本まとめた高値・安値・終値は 1 時間足と必ず合う。日足は 1 時間足から集約する。

値の幅を小さくしてあるのは、同じ表を EURUSD の名前でも使う（`final_conversion.eurusd_sealed_bars`）
ためである。幅を広げると、損失の見込みを円に直した後の数量が最小の数量に届かず、EURUSD の取引が
0 件に戻る（D55 第3.4節）。紙上トレース T02 の表（`acceptance/t02_market.py`）とは別の表で、T02 の
値は変えない。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Final

from odyssey_fx.common.money import Price, decimal_from_str
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.bar import Bar, Provenance, ProvenanceKind
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.timeframe_def import TimeframeDefinition
from tests.fixtures.acceptance import t02_market
from tests.fixtures.synthetic import market

__all__ = ["sealed_bars"]

#: 4 本値（始値・高値・安値・終値）。
_Ohlc = tuple[str, str, str, str]

#: 価格の表（D55 第3.2節の写し）。各行は (その行が始まる時刻, 4 本値)。次の行が始まるまで同じ値。
_TABLE: Final[tuple[tuple[UtcTime, _Ohlc], ...]] = tuple(
    (UtcTime.parse(start), ohlc)
    for start, ohlc in (
        ("2024-01-01T00:00:00Z", ("149.000", "149.005", "148.995", "149.000")),
        ("2024-03-25T10:00:00Z", ("149.000", "149.025", "148.995", "149.020")),
        ("2024-03-25T11:00:00Z", ("149.020", "149.025", "149.015", "149.020")),
        ("2024-03-26T08:00:00Z", ("149.020", "149.045", "149.015", "149.040")),
        ("2024-03-26T09:00:00Z", ("149.040", "149.045", "149.035", "149.040")),
        ("2024-03-27T04:00:00Z", ("149.040", "149.042", "149.000", "149.005")),
        ("2024-03-27T05:00:00Z", ("149.005", "149.010", "149.000", "149.005")),
        ("2024-03-27T10:00:00Z", ("149.005", "149.035", "149.000", "149.030")),
        ("2024-03-27T11:00:00Z", ("149.030", "149.035", "149.025", "149.030")),
        ("2024-03-28T08:00:00Z", ("149.030", "149.070", "149.025", "149.065")),
        ("2024-03-28T09:00:00Z", ("149.065", "149.070", "149.060", "149.065")),
        ("2024-03-28T20:00:00Z", ("149.065", "149.305", "149.060", "149.300")),
        ("2024-03-28T21:00:00Z", ("149.300", "149.305", "149.295", "149.300")),
        ("2024-03-29T10:00:00Z", ("149.300", "149.505", "149.295", "149.500")),
        ("2024-03-29T11:00:00Z", ("149.500", "149.505", "149.495", "149.500")),
    )
)


def _ohlc_at(bar_start: UtcTime) -> _Ohlc:
    assert bar_start.value >= _TABLE[0][0].value, "the artificial table starts at 2024-01-01"
    return next(ohlc for start, ohlc in reversed(_TABLE) if start.value <= bar_start.value)


def _bars(
    timeframe_id: str,
    definition: TimeframeDefinition,
    calendar: TradingCalendar,
    window: Interval,
) -> tuple[Bar, ...]:
    """カレンダー上存在すべき足を、欠落なしですべて表の値で作る。"""
    series = market.series(market.USDJPY, timeframe_id)
    made: list[Bar] = []
    for bar_start in calendar.expected_bar_starts(definition, window):
        interval = definition.expected_interval(calendar, bar_start)
        assert interval is not None
        open_, high, low, close = (Price(decimal_from_str(text)) for text in _ohlc_at(bar_start))
        made.append(
            Bar(
                series=series,
                interval=interval,
                open=open_,
                high=high,
                low=low,
                close=close,
                volume=Decimal(1000),
                available_at=interval.end,
                provenance=Provenance(
                    kind=ProvenanceKind.HISTDATA, source_ref="tests/fixtures/final_trades"
                ),
            )
        )
    return tuple(made)


def sealed_bars(calendar: TradingCalendar, window: Interval) -> dict[str, tuple[Bar, ...]]:
    """封印した期間の USDJPY の足（1 時間足・15 分足と、1 時間足から集約した日足）。"""
    hourly = _bars("1h", market.TF_1H, calendar, window)
    return {
        "1h": hourly,
        "15m": _bars("15m", market.TF_15M, calendar, window),
        "1d_ny17": t02_market.aggregate(hourly, market.TF_1D_NY17, calendar),
    }
