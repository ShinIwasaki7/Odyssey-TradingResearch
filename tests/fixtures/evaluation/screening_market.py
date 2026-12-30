"""事前スクリーニングのテストの人工の相場と人工の合図（D46 実装 PR 2。値はすべて架空）。

- 期間は 2019-01-07（月）〜2019-02-02（土）の 4 週。平日だけ 1 分足と 1 時間足がある。
- 1 分足の bid は 150.000 を中心に 0.001 刻みで上下する鋸の歯（相場の値ではない）。
- 1 時間足は高値 − 安値 = 0.1 の一定（ATR はどの時刻も 0.1 で、段は全部が低い段）。
- 合図は 2 日目からの平日ごとに買い（東京の時間帯）と売り（ロンドンとニューヨークの重なり）の
  2 つ。同じ向きの合図は 24 時間 ＋ 1 分ずつ離して、近い合図のまとめで外れないようにする。
  ストップロスは買い 149.0・売り 151.0（起点の価格がどこでも R が決まる）。

1 分足の読み口（`MinuteBarSource`）の作り物は、読んだ要求を記録する
（事前スクリーニングが期間だけを読むことの検査）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Final

from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.backtest.domain.policies import FixedSpread
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.money import Price, PriceOffset, decimal_from_int, decimal_from_str
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.application.ports import MinuteBars, MinuteBarsUnavailable
from odyssey_fx.evaluation.application.screening_stage import (
    EntrySignal,
    ScreeningMeta,
    TrialSignals,
)
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.marketdata.domain.bar import Bar, Provenance, ProvenanceKind
from tests.fixtures.synthetic import market

__all__ = [
    "PERIOD",
    "RecordingSource",
    "hour_bars",
    "meta",
    "minute_bars",
    "trial_signals",
]

PERIOD: Final = Interval(
    UtcTime.parse("2019-01-07T00:00:00Z"), UtcTime.parse("2019-02-02T00:00:00Z")
)
SPREAD: Final = FixedSpread(offset=PriceOffset(decimal_from_str("0.003")))
PIP: Final = decimal_from_str("0.01")
_MINUTE: Final = timedelta(minutes=1)
_HOUR: Final = timedelta(hours=1)
_PROVENANCE: Final = Provenance(kind=ProvenanceKind.HISTDATA, source_ref="test")
_CENTER: Final = decimal_from_str("150.000")
_TICK: Final = decimal_from_str("0.001")


def _bar(start: UtcTime, length: timedelta, open_: Decimal, high: Decimal, low: Decimal) -> Bar:
    interval = Interval(start=start, end=start + length)
    return Bar(
        series=market.series(timeframe_id="1m" if length == _MINUTE else "1h"),
        interval=interval,
        open=Price(open_),
        high=Price(high),
        low=Price(low),
        close=Price(open_),
        volume=decimal_from_int(0),
        available_at=interval.end,
        provenance=_PROVENANCE,
    )


def _weekdays(step: timedelta) -> list[UtcTime]:
    found: list[UtcTime] = []
    moment = PERIOD.start
    while moment + step <= PERIOD.end:
        if moment.value.weekday() < 5:
            found.append(moment)
        moment = moment + step
    return found


def minute_bars() -> tuple[Bar, ...]:
    """平日の 1 分足（鋸の歯。高値 = 始値 ＋ 0.002、安値 = 始値 − 0.001）。"""
    found: list[Bar] = []
    for index, start in enumerate(_weekdays(_MINUTE)):
        value = _CENTER + _TICK * ((index % 600) - 300)
        found.append(_bar(start, _MINUTE, value, value + 2 * _TICK, value - _TICK))
    return tuple(found)


def hour_bars() -> tuple[Bar, ...]:
    """平日の 1 時間足（高値 − 安値 = 0.1。始値 = 終値 = 150.000）。"""
    width = decimal_from_str("0.1")
    return tuple(
        _bar(start, _HOUR, _CENTER, _CENTER + width, _CENTER) for start in _weekdays(_HOUR)
    )


def trial_signals(
    trial_index: int = 0, *, days: int = 16, with_period_end: bool = False
) -> TrialSignals:
    """平日ごとの買い（02:00 ＋ n 分）と売り（14:00 ＋ n 分）の合図（n は日の番号）。

    `with_period_end` なら、判断時刻が期間の終わりちょうどの要求を 1 つ足す（run の終わりの
    処理点）。
    """
    found: list[EntrySignal] = []
    # 1 日目は 1 時間足の ATR がまだ決まらない（15 本目の公開が 15:00）ので、2 日目から置く。
    day = PERIOD.start + timedelta(days=1)
    number = 0
    while number < days:
        if day.value.weekday() < 5:
            buy = day + timedelta(hours=2, minutes=number)
            sell = day + timedelta(hours=14, minutes=number)
            found.append(
                EntrySignal(f"o{2 * number}", buy, OrderSide.BUY, Price(decimal_from_str("149.0")))
            )
            found.append(
                EntrySignal(
                    f"o{2 * number + 1}", sell, OrderSide.SELL, Price(decimal_from_str("151.0"))
                )
            )
            number += 1
        day = day + timedelta(days=1)
    if with_period_end:
        found.append(EntrySignal("o-end", PERIOD.end, OrderSide.BUY, None))
    return TrialSignals(
        trial_index=trial_index,
        assignment=f"entry.window={20 + trial_index}",
        run_id=RunId(ContentDigest.sha256(f"{trial_index:064x}")),
        signals=tuple(found),
    )


def meta(card_id: str = "c_test_card", screening_version: int = 1) -> ScreeningMeta:
    return ScreeningMeta(
        card_id=card_id,
        experiment_name="test_screening_experiment",
        experiment_version=1,
        screening_version=screening_version,
        attempt=1,
        launch_id="launch-1",
        variant=Variant.STANDARD,
        period=PERIOD,
    )


@dataclass
class RecordingSource:
    """`MinuteBarSource` の作り物（足を返し、要求を記録する）。"""

    bars: tuple[Bar, ...] | None
    reason: str = "no series"
    calls: list[tuple[Variant, Interval, Interval]] = field(default_factory=list)
    published_at: Callable[[Bar], UtcTime] = lambda bar: bar.available_at

    def minute_bars(
        self, variant: Variant, bounds: Interval, window: Interval
    ) -> MinuteBars | MinuteBarsUnavailable:
        self.calls.append((variant, bounds, window))
        if self.bars is None:
            return MinuteBarsUnavailable(self.reason)
        return MinuteBars(
            bars=self.bars,
            unrecorded=(),
            published_at=self.published_at,
            spread_model=SPREAD,
            pip_size=PIP,
        )
