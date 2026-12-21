"""時刻と曜日のマス（ニューヨーク時刻の 15 分 × 曜日の種類）を決める関数（D50 第4.2節）。

スプレッドの幅の表（D50。決定 D50-2 (a)）は、1 分をちょうど 1 つのマスに入れる。マスの場所は
次の 2 つで決まる（決定 P1・P2）。

- **取引日**: ニューヨークの現地時刻（夏時間に従う）の 17:00 から次の 17:00 まで（取引カレンダー
  `fx_ny17_oanda` の日替わりと同じ境目。D03 のカレンダーの規則）。壁時計で数える。休場と短縮の
  セッションによらない（開場が 17:10 に遅れた取引日も 17:00 から数える。D50 第0.3節の「短縮の
  セッションの日の取引日の始まり」）。
- **区分**: 取引日の始まりからの 15 分ごとの番号（0〜95）。ニューヨークの時差は時間の単位なので、
  区分の境目は UTC の 15 分の境目と一致する（第4.2節【導出】）。

曜日の種類は、取引日が**始まる**ニューヨークの曜日で決める。組は 2 つ（決定 P2 の 3 つと、件数の
決まりで細かくした 5 つ。第5.4節の 4）。期間は全期間 1 つ（`all`）か、取引日の名前（終わりの
ニューヨークの日付）の年（`year`。PR 1 の軽い仮置き）。

この関数は表を作る道具（`tools/survey/spread_table.py`）とエンジン（D50 の実装 PR 3）の両方が使う
（第9.3節「同じ関数を `common` に 1 つ置く」。PR 1 の確認ページの 2 回目の答え 9 = C）。価格も
幅の値も読まない（時刻だけから決まる。先読みが入らない。第4.3節）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from types import MappingProxyType
from typing import Final
from zoneinfo import ZoneInfo

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.time import UtcTime

__all__ = [
    "KIND_OF_WEEKDAY",
    "NEW_YORK",
    "SLOTS_PER_DAY",
    "SLOT_LENGTH",
    "TRADING_DAY_BOUNDARY",
    "TradingSlot",
    "kind_of",
    "period_of",
    "trading_slot_of",
]

#: マスの時刻の基準（決定 P1）。
NEW_YORK: Final = ZoneInfo("America/New_York")
#: 取引日の境目（取引カレンダー `fx_ny17_oanda` の週の開閉の現地時刻。第4.2節）。
TRADING_DAY_BOUNDARY: Final = time(17, 0)
#: 区分の長さ（決定 P1。今の実験の執行足に合わせた 15 分）。
SLOT_LENGTH: Final = timedelta(minutes=15)
#: 1 取引日の区分の数（17:00 からの番号 0〜95）。
SLOTS_PER_DAY: Final = 96

_SLOT_MINUTES: Final = 15
_SUNDAY: Final = 6

#: 曜日の種類（取引日の始まりの曜日。Python の weekday: 月 0 … 日 6）。金曜と土曜に始まる取引日は
#: どの種類にも入らない（金曜 17 時から日曜 17 時は週末の休場。第4.2節）。
KIND_OF_WEEKDAY: Final = MappingProxyType(
    {
        "3": MappingProxyType({6: "first", 0: "middle", 1: "middle", 2: "middle", 3: "last"}),
        "5": MappingProxyType({6: "sun", 0: "mon", 1: "tue", 2: "wed", 3: "thu"}),
    }
)
#: 期間の分け方（全期間 1 つ・年ごと。決定 P3）。
_PERIOD_SPLITS: Final = ("all", "year")


@dataclass(frozen=True, slots=True, order=True)
class TradingSlot:
    """1 分が入るマスの場所: 取引日の始まりのニューヨークの日付と、取引日の中の 15 分の番号。"""

    start_date: date
    slot: int

    def __post_init__(self) -> None:
        if not isinstance(self.start_date, date) or isinstance(self.start_date, datetime):
            raise KernelValueError("TradingSlot.start_date must be a date")
        if (
            isinstance(self.slot, bool)
            or not isinstance(self.slot, int)
            or not 0 <= self.slot < SLOTS_PER_DAY
        ):
            raise KernelValueError(f"TradingSlot.slot must be an int in 0..{SLOTS_PER_DAY - 1}")

    @property
    def start_weekday(self) -> int:
        """取引日が始まるニューヨークの曜日（月 0 … 日 6）。"""
        return self.start_date.weekday()

    @property
    def label(self) -> date:
        """取引日の名前（終わりのニューヨークの日付。カレンダーの取引日単位の休場と同じ読み）。"""
        return self.start_date + timedelta(days=1)


def trading_slot_of(moment: UtcTime) -> TradingSlot:
    """時刻を含むマスの場所（取引日は NY 17:00 から次の 17:00。壁時計で数える）。"""
    if not isinstance(moment, UtcTime):
        raise KernelValueError("trading_slot_of requires a UtcTime")
    local = moment.value.astimezone(NEW_YORK).replace(tzinfo=None)
    shifted = local - timedelta(
        hours=TRADING_DAY_BOUNDARY.hour, minutes=TRADING_DAY_BOUNDARY.minute
    )
    return TradingSlot(shifted.date(), (shifted.hour * 60 + shifted.minute) // _SLOT_MINUTES)


def kind_of(kind_set: str, slot: TradingSlot) -> str | None:
    """曜日の種類（金曜・土曜に始まる取引日は `None`）。"""
    kinds = KIND_OF_WEEKDAY.get(kind_set)
    if kinds is None:
        raise KernelValueError(f"the kind set must be one of {sorted(KIND_OF_WEEKDAY)}")
    return kinds.get(slot.start_weekday)


def period_of(period_split: str, slot: TradingSlot) -> str:
    """期間の名前（全期間は `all`、年ごとは取引日の名前の年）。"""
    if period_split not in _PERIOD_SPLITS:
        raise KernelValueError(f"the period split must be one of {_PERIOD_SPLITS}")
    return "all" if period_split == "all" else str(slot.label.year)
