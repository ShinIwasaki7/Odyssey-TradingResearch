"""マスを決める common の関数のテスト（D50 第4.2節。実装 PR 3 の完了の条件）。

PR 1 の確認ページの 2 回目の答え 9 = C で足した完了の条件: 表を作るツール（`tools/survey/
spread_table.py`）のマスの関数を common の関数に切り替え、**切り替えの前後で、境目の分（日曜 17 時
ちょうど・夏時間の切替の週・短縮のセッション）のマスが変わらない**ことを確かめる。ツールの同じ境目の
テスト（`tests/unit/test_spread_table.py`）を common の関数に当て、切り替えの前のツールの計算（下の
`_before`。PR 1 のツールの式をそのまま写した物）と、時刻を細かく並べて全部一致することを確かめる。
時刻だけのテストで、価格・幅の値は使わない。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import polars as pl
import pytest

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.time import UtcTime
from odyssey_fx.common.trading_slot import (
    KIND_OF_WEEKDAY,
    SLOTS_PER_DAY,
    TradingSlot,
    kind_of,
    period_of,
    trading_slot_of,
)
from tools.survey import spread_table as st

_NEW_YORK = ZoneInfo("America/New_York")


def _ts(y: int, mo: int, d: int, h: int = 0, mi: int = 0) -> int:
    return int(datetime(y, mo, d, h, mi, tzinfo=UTC).timestamp())


def _utc(seconds: int) -> UtcTime:
    return UtcTime(datetime.fromtimestamp(seconds, UTC))


def _before(utc_seconds: int) -> tuple[date, int]:
    """切り替えの前のツールの `slot_of` の式（PR 1。#514 のツールのまま写した）。"""
    local = datetime.fromtimestamp(utc_seconds, _NEW_YORK).replace(tzinfo=None)
    shifted = local - timedelta(hours=17, minutes=0)
    return shifted.date(), (shifted.hour * 60 + shifted.minute) // 15


@pytest.mark.parametrize(
    ("utc", "start_date", "slot", "kind"),
    [
        # 日曜 17 時ちょうど（2019-03-03。冬時間。17:00 NY = 22:00 UTC）と、その前後の分。
        (_ts(2019, 3, 3, 22, 0), date(2019, 3, 3), 0, "first"),
        (_ts(2019, 3, 3, 22, 14), date(2019, 3, 3), 0, "first"),
        (_ts(2019, 3, 3, 22, 15), date(2019, 3, 3), 1, "first"),
        (_ts(2019, 3, 4, 21, 59), date(2019, 3, 3), 95, "first"),
        (_ts(2019, 3, 4, 22, 0), date(2019, 3, 4), 0, "middle"),
        (_ts(2019, 3, 7, 22, 0), date(2019, 3, 7), 0, "last"),
        (_ts(2019, 3, 8, 21, 45), date(2019, 3, 7), 95, "last"),
        # 夏時間の切替の週（2019-03-10 に夏時間が始まる。日曜 17:00 EDT = 21:00 UTC）。
        (_ts(2019, 3, 10, 21, 0), date(2019, 3, 10), 0, "first"),
        (_ts(2019, 3, 11, 20, 59), date(2019, 3, 10), 95, "first"),
        # 冬時間に戻る週（2019-11-03 に夏時間が終わる。日曜 17:00 EST = 22:00 UTC）。
        (_ts(2019, 11, 3, 22, 0), date(2019, 11, 3), 0, "first"),
        (_ts(2019, 11, 1, 20, 59), date(2019, 10, 31), 95, "last"),
        # 短縮のセッション（2018-12-25 の 17:00〜17:10 NY は閉場、17:10 から開場）。どちらの分も
        # 火曜 17:00 に始まる取引日の番号 0 のマス（取引日の境目は短縮によらず NY 17:00）。
        (_ts(2018, 12, 25, 22, 5), date(2018, 12, 25), 0, "middle"),
        (_ts(2018, 12, 25, 22, 10), date(2018, 12, 25), 0, "middle"),
    ],
)
def test_boundary_minutes_fall_in_the_same_cells_as_the_tool(
    utc: int, start_date: date, slot: int, kind: str
) -> None:
    common = trading_slot_of(_utc(utc))
    assert (common.start_date, common.slot) == (start_date, slot)
    assert kind_of("3", common) == kind
    tool = st.slot_of(utc)
    assert (tool.start_date, tool.slot) == (start_date, slot)
    assert _before(utc) == (start_date, slot)


@pytest.mark.parametrize(
    ("first", "last"),
    [
        # 夏時間の始まりの週と、冬時間に戻る週（それぞれ前後の週を含む）。
        ((2019, 3, 1), (2019, 3, 18)),
        ((2019, 10, 25), (2019, 11, 11)),
        # 短縮のセッションと取引日単位の休場のある年末の週。
        ((2018, 12, 21), (2019, 1, 4)),
    ],
)
def test_every_minute_keeps_its_cell_across_the_switch(
    first: tuple[int, int, int], last: tuple[int, int, int]
) -> None:
    start, end = _ts(*first), _ts(*last)
    minutes = list(range(start, end, 60))
    frame = st.with_slots(pl.DataFrame({"minute": minutes}, schema={"minute": pl.Int64}))
    for minute, start_date, slot, weekday in frame.select(
        "minute", "start_date", "slot", "start_wd"
    ).iter_rows():
        common = trading_slot_of(_utc(minute))
        expected = _before(minute)
        assert (common.start_date, common.slot) == expected
        assert (st.slot_of(minute).start_date, st.slot_of(minute).slot) == expected
        # ツールの列の計算（polars。common の関数を区切りごとに引く。軽い確認 問い 7）も同じマス。
        assert (start_date, slot, weekday) == (*expected, common.start_weekday)


def test_kinds_and_periods_match_the_tool() -> None:
    for kind_set, kinds in KIND_OF_WEEKDAY.items():
        for weekday in range(7):
            assert kinds.get(weekday) == st.kind_of(kind_set, weekday)
    slot = trading_slot_of(_utc(_ts(2019, 12, 31, 22, 30)))  # 2020-01-01 に終わる取引日
    tool = st.slot_of(_ts(2019, 12, 31, 22, 30))
    for split in ("all", "year"):
        assert period_of(split, slot) == st.period_of(split, tool)
    assert period_of("year", slot) == "2020"


def test_the_kind_names_are_the_kind_names_of_the_table_format() -> None:
    from odyssey_fx.marketdata.domain.spread_table import KIND_SETS

    for kind_set, names in KIND_SETS.items():
        assert sorted(set(KIND_OF_WEEKDAY[kind_set].values())) == sorted(names)


def test_friday_and_saturday_trading_days_have_no_kind() -> None:
    assert kind_of("3", trading_slot_of(_utc(_ts(2019, 3, 8, 22, 0)))) is None
    assert kind_of("5", trading_slot_of(_utc(_ts(2019, 3, 9, 12, 0)))) is None


def test_invalid_inputs_are_refused() -> None:
    with pytest.raises(KernelValueError):
        TradingSlot(date(2019, 3, 3), SLOTS_PER_DAY)
    with pytest.raises(KernelValueError):
        kind_of("4", TradingSlot(date(2019, 3, 3), 0))
    with pytest.raises(KernelValueError):
        period_of("month", TradingSlot(date(2019, 3, 3), 0))
    with pytest.raises(KernelValueError):
        trading_slot_of(datetime(2019, 3, 3, tzinfo=UTC))  # type: ignore[arg-type]
