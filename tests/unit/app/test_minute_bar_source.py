"""取引の診断の 1 分足の読み口の記録の無い分（D44 §3.1。実装 PR 2）。

取引カレンダーでは開いているのに 1 分足の無い分だけを数え、週末の休場は数えない。足と足の隙間・
区間の頭・区間の尻だけを調べる。1 分足と取引カレンダーはすべて人工（ニューヨーク 17 時の週の開閉）。
読みの制限（区間の外・研究期間の外・封印の partition）は結合テスト
`tests/integration/app/test_search_trade_diagnostics.py` が確かめる。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Final, cast

from odyssey_fx.app import composition
from odyssey_fx.common.money import Price, decimal_from_str
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.bar import Bar, Provenance, ProvenanceKind
from tests.fixtures.synthetic import market

_SERIES: Final = market.series(timeframe_id="1m")
_CALENDAR: Final = market.calendar()


def _t(text: str) -> UtcTime:
    return UtcTime.parse(text)


def _bar(start: str) -> Bar:
    begin = _t(start)
    interval = Interval(begin, begin + composition._ONE_MINUTE)
    price = Price(decimal_from_str("150"))
    return Bar(
        series=_SERIES,
        interval=interval,
        open=price,
        high=price,
        low=price,
        close=price,
        volume=Decimal(0),
        available_at=interval.end,
        provenance=Provenance(kind=ProvenanceKind.HISTDATA, source_ref="test"),
    )


def _series(starts: list[str]) -> composition._MinuteSeries:
    bars = tuple(_bar(start) for start in starts)
    return composition._MinuteSeries(
        series=_SERIES,
        calendar=_CALENDAR,
        bars=bars,
        starts=tuple(bar.bar_start for bar in bars),
        gaps=tuple(
            index
            for index in range(len(bars) - 1)
            if bars[index].bar_end != bars[index + 1].bar_start
        ),
        view=cast(Any, None),
    )


def test_only_open_minutes_without_a_bar_are_unrecorded() -> None:
    """金曜 21:55〜22:00（UTC）は開いていて、22:00 から日曜 22:00 までは週末の休場。

    足: 金曜 21:55・21:56・21:58、日曜 22:00・22:02。記録の無い分は 21:57・21:59・22:01 だけ。
    """
    loaded = _series(
        [
            "2019-03-01T21:55:00Z",
            "2019-03-01T21:56:00Z",
            "2019-03-01T21:58:00Z",
            "2019-03-03T22:00:00Z",
            "2019-03-03T22:02:00Z",
        ]
    )
    window = Interval(_t("2019-03-01T21:55:00Z"), _t("2019-03-03T22:03:00Z"))
    found = composition._unrecorded_minutes(loaded, 0, len(loaded.bars), window)
    assert found == (
        _t("2019-03-01T21:57:00Z"),
        _t("2019-03-01T21:59:00Z"),
        _t("2019-03-03T22:01:00Z"),
    )


def test_the_head_and_the_tail_of_the_window_are_checked() -> None:
    loaded = _series(["2019-03-04T01:02:00Z", "2019-03-04T01:03:00Z"])
    window = Interval(_t("2019-03-04T01:00:00Z"), _t("2019-03-04T01:06:00Z"))
    found = composition._unrecorded_minutes(loaded, 0, 2, window)
    assert found == tuple(_t(f"2019-03-04T01:0{minute}:00Z") for minute in (0, 1, 4, 5))
    # 区間に足が 1 本も無ければ、区間の開いている分がすべて記録の無い分。
    empty = composition._unrecorded_minutes(
        loaded, 0, 0, Interval(_t("2019-03-04T01:00:00Z"), _t("2019-03-04T01:02:00Z"))
    )
    assert empty == (_t("2019-03-04T01:00:00Z"), _t("2019-03-04T01:01:00Z"))
