"""読んだ回数を数える、足の並び（全件の走査へ戻ったことを見つけるテストが使う。
D65 第3.2節の 10）。"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from odyssey_fx.marketdata.domain.bar import Bar

__all__ = ["CountedBars"]


class CountedBars(tuple[Bar, ...]):
    """`tuple` と同じ並び。取り出した足の数を `reads` に足す（切り出しは、その本数を足す）。"""

    reads: int = 0

    def __getitem__(self, index: Any) -> Any:
        found = super().__getitem__(index)
        self.reads += len(found) if isinstance(index, slice) else 1
        return found

    def __iter__(self) -> Iterator[Bar]:
        for bar in super().__iter__():
            self.reads += 1
            yield bar
