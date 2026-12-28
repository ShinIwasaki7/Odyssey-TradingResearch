"""1 分足のビューの二分探索が、辞書を作って引いた答えと同じこと（D67 第3.2節の 3）。人工の足。"""

from __future__ import annotations

from datetime import timedelta
from types import MappingProxyType
from typing import Final

import pytest

from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.application.mt5_observation import (
    Mt5MinuteView,
    Mt5Observation,
    Resumption,
)
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.time_rule import TimeRuleTableRef, TimeRuleVariant
from tests.fixtures.synthetic.market import make_bar, series

MINUTE_SERIES: Final = series(timeframe_id="1m")
START: Final = UtcTime.parse("2026-01-05T00:00:00Z")
MINUTE: Final = timedelta(minutes=1)
#: 記録の無い分（1 分・3 分続き）。最後の 1 つは、終わりの分（30）にも足が無い。
HOLES: Final = ((7, 8), (12, 15), (28, 30))
MISSING: Final = {7, 12, 13, 14, 28, 29, 30}


def _at(minute: int) -> UtcTime:
    return START + minute * MINUTE


def _span(start: int, end: int) -> Interval:
    return Interval(start=_at(start), end=_at(end))


def _bars() -> tuple[Bar, ...]:
    """0〜39 分の足（記録の無い分を除く）。5 分と 20 分は、値の違う足が 2 本重なる。"""
    made = [make_bar(MINUTE_SERIES, _span(m, m + 1)) for m in range(40) if m not in MISSING]
    for minute in (5, 20):
        again = make_bar(MINUTE_SERIES, _span(minute, minute + 1), volume="7")
        made.insert(made.index(make_bar(MINUTE_SERIES, _span(minute, minute + 1))) + 1, again)
    return tuple(made)


def _view(bars: tuple[Bar, ...]) -> Mt5MinuteView:
    holes = tuple(_span(start, end) for start, end in HOLES)
    observation = Mt5Observation(
        table_ref=TimeRuleTableRef(
            table_id="synthetic", version=1, sha256="0" * 64, variant=TimeRuleVariant.STANDARD
        ),
        no_record=MappingProxyType({}),
        no_record_intervals=MappingProxyType({}),
        unrecorded=MappingProxyType({MINUTE_SERIES: holes}),
        shortfall=MappingProxyType({}),
    )
    return Mt5MinuteView(observation=observation, minute_series=MINUTE_SERIES, bars=bars)


@pytest.mark.parametrize("ordered", [True, False])
def test_every_minute_is_answered_as_by_a_dictionary(ordered: bool) -> None:
    """始まりより前・終わりより後・記録の無い分・足が重なる分・分の途中の時刻も見る。"""
    bars = _bars() if ordered else _bars()[25:] + _bars()[:25]
    view = _view(bars)
    in_order = sorted(bars, key=lambda bar: bar.bar_start.value)
    by_start = {bar.bar_start: bar for bar in in_order}
    moments = [START + half * (MINUTE / 2) for half in range(-6, 90)]
    for moment in moments:
        assert view.minute_bar_at(moment) is by_start.get(moment)
        assert (moment in view) is (moment in by_start)
        before = [bar for bar in in_order if bar.bar_start < moment]
        assert view.last_bar_before(moment) is (before[-1] if before else None)
        for end in moments:
            if moment < end:
                found = view.minute_bars_in(Interval(start=moment, end=end))
                assert found == tuple(b for b in in_order if moment <= b.bar_start < end)


def test_a_resumption_needs_a_recorded_minute() -> None:
    """30 分は無記録の区間の終わりだが、その分にも足が無いので、再開の分ではない。"""
    view = _view(_bars())
    expected = tuple(
        Resumption(minute=_at(end), unrecorded_from=_at(start)) for start, end in HOLES[:2]
    )
    assert view.resumptions_in(_span(0, 40)) == expected
    found = [view.resumption_at(_at(minute)) for minute in range(-1, 41)]
    assert tuple(item for item in found if item is not None) == expected


def test_bars_already_in_order_are_not_copied() -> None:
    """もう並んでいる足は、渡された並びをそのまま持つ（7 年分で約 280 万本ある）。"""
    bars = _bars()
    assert _view(bars).bars is bars
    assert _view(()).bars == ()
