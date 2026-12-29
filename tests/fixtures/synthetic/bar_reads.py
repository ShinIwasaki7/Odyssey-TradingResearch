"""足のファイルを読んで足を作る所の見張り（D67 第3.1節の 2・4）。

読んだファイルの順と、読む直前にプロセスに残っていた足の本数を書き留める。不要メモリの回収は止めて
おくので、回収を待たないと消えない持ち方も「残っている」に数える。

換算の 1 分足（開始の時刻と終値だけの並び。D67 第3.3節）も、同じように書き留める。
"""

from __future__ import annotations

import gc
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.marketdata.adapters import parquet_store
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.application.minute_closes import MinuteCloses
from odyssey_fx.marketdata.domain.bar import Bar

__all__ = ["BarReads", "counts_when_called", "no_bar_reads", "watched_bar_reads"]


def _live(kind: type) -> int:
    return sum(type(item) is kind for item in gc.get_objects())


class BarReads:
    """足を作った順の記録。"""

    def __init__(self) -> None:
        self._start = _live(Bar)
        self._closes_start = _live(MinuteCloses)
        #: 読んだファイルと、読む直前に残っていた足の本数（見張りを始めた後に作られた分）。
        self.reads: list[tuple[Path, int]] = []
        #: 換算の 1 分足を読んだ snapshot と、読む直前に残っていた換算の並びの数（同じ）。
        self.closes: list[tuple[str, int]] = []

    @property
    def held(self) -> int:
        """いま残っている足の本数（見張りを始めた後に作られた分）。"""
        return _live(Bar) - self._start

    @property
    def held_closes(self) -> int:
        """いま残っている、換算の 1 分足の並びの数（見張りを始めた後に作られた分）。"""
        return _live(MinuteCloses) - self._closes_start

    def add(self, path: Path) -> None:
        self.reads.append((path, self.held))

    def snapshots(self) -> list[str]:
        """読んだ snapshot（続けて読んだ分は 1 つにまとめる）。"""
        names = [_snapshot_of(path) for path, _ in self.reads]
        return [name for i, name in enumerate(names) if i == 0 or names[i - 1] != name]

    def held_before(self, snapshot: str) -> int:
        """`snapshot` を最初に読む直前に残っていた足の本数。"""
        return next(held for path, held in self.reads if _snapshot_of(path) == snapshot)


def _snapshot_of(path: Path) -> str:
    """`<保存先のフォルダ>/<snapshot>/<系列>/<区分>/bars.parquet` の snapshot。"""
    return path.parents[2].name


@contextmanager
def watched_bar_reads() -> Iterator[BarReads]:
    """この中で作られた足を見張る。"""
    gc.collect()
    gc.disable()
    seen = BarReads()
    read = parquet_store._read_bars
    read_closes = ParquetSnapshotStore.read_minute_closes

    def watched(path: Path, *args: Any) -> tuple[Bar, ...]:
        seen.add(path)
        return read(path, *args)

    def watched_closes(store: ParquetSnapshotStore, snapshot: str, *args: Any) -> MinuteCloses:
        seen.closes.append((snapshot, seen.held_closes))
        return read_closes(store, snapshot, *args)

    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(parquet_store, "_read_bars", watched)
            patch.setattr(ParquetSnapshotStore, "read_minute_closes", watched_closes)
            yield seen
    finally:
        gc.enable()


def counts_when_called[T](
    patch: pytest.MonkeyPatch, module: Any, name: str, count: Callable[[], T]
) -> list[T]:
    """`module` の関数 `name` が呼ばれるたびに、その直前の `count()` を書き足す並び。"""
    counts: list[T] = []
    call = getattr(module, name)

    def watched(*args: Any, **kwargs: Any) -> Any:
        counts.append(count())
        return call(*args, **kwargs)

    patch.setattr(module, name, watched)
    return counts


@contextmanager
def no_bar_reads() -> Iterator[None]:
    """この中で足を作ったら、その場で失敗する（子のプロセスは見ない）。"""

    def refuse(path: Path, *args: Any) -> None:
        pytest.fail(f"足を使わない所が、足を作った: {path}")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(parquet_store, "_read_bars", refuse)
        yield
