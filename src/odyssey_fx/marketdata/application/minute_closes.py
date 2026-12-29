"""1 分足の、開始の時刻と終値だけの並び（D67 第3.3節）。

換算の脚が使うのは「その時刻までに終わった最後の 1 分足」の終値だけである（D06 §19.4）。何年分もの
1 分足を `Bar` で持つと約 1 GiB になるので、要る 2 つだけを持つ。
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

from odyssey_fx.common.money import Price
from odyssey_fx.common.time import UtcTime

__all__ = ["ONE_MINUTE", "MinuteClose", "MinuteCloses"]

#: 1 分足の長さ。
ONE_MINUTE: Final = timedelta(minutes=1)

_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
#: `UtcTime` の精度。この単位の整数で持つので、作り直した時刻は元の時刻と同じになる。
_TICK: Final = timedelta(microseconds=1)


@dataclass(frozen=True, slots=True)
class MinuteClose:
    """1 分足 1 本の、開始の時刻と終値。"""

    bar_start: UtcTime
    close: Price

    @property
    def bar_end(self) -> UtcTime:
        """終わりの時刻。"""
        return self.bar_start + ONE_MINUTE


class MinuteCloses:
    """1 系列の 1 分足の、開始の時刻と終値の並び（足した順）。

    `MinuteClose` は、位置で引かれた 1 本だけを作る。
    """

    __slots__ = ("_closes", "_starts")

    def __init__(self) -> None:
        self._starts = array("q")
        self._closes: list[Price] = []

    def append(self, bar_start: UtcTime, close: Price) -> None:
        """1 本を後ろへ足す。"""
        self._starts.append((bar_start.value - _EPOCH) // _TICK)
        self._closes.append(close)

    def __len__(self) -> int:
        return len(self._starts)

    def __getitem__(self, position: int) -> MinuteClose:
        return MinuteClose(
            bar_start=UtcTime(_EPOCH + self._starts[position] * _TICK),
            close=self._closes[position],
        )
