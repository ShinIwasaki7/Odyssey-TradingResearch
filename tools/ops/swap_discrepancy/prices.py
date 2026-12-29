"""作り方 R の価格 `P`（D29 §6.3.5、仮置き 66【決定】）。

`P` は、承認済みの研究の期間の価格の snapshot の、その通貨ペアの 1 分足（bid）のうち、
日替わり（ニューヨーク 17 時）までに終わった最後の足の終値。その足が日替わりの前 `window`
分の中に始まっていなければ、その日の `P` は作らない（R も作らず、件数を報告する）。

読む前の守り（D29 §6.3.6 の「2024 年以降の値がどこにも出ない形」、第6.3.2節の事実 4）:

- snapshot は `open_readable` で開く（承認済み・確定済みだけ。承認前は開けない）。
- 読むのは研究履歴の区分（`RESEARCH_HISTORY`）で、終わりが 2024-01-01T00:00Z 以前の
  partition だけ。違えばファイルを開く前に止める（`PriceRefused`）。前例は
  `tools/survey/conversion_staleness_scan.py` の `require_research_partition`。
- 読む列は `bar_start`・`bar_end`・`close` だけ。価格は測定の出力に出さない。
"""

from __future__ import annotations

import bisect
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Final, Protocol

from odyssey_fx.common.money import decimal_from_str
from odyssey_fx.common.time import UtcTime
from odyssey_fx.marketdata.application.quality_access_log import require_partition_read_allowed
from odyssey_fx.marketdata.domain.access import SEALED_RESEARCH_UNTIL, AccessClass
from odyssey_fx.marketdata.domain.series import PriceBasis
from odyssey_fx.marketdata.domain.snapshot import PartitionRecord

__all__ = [
    "MinuteCloses",
    "PriceRefused",
    "parse_snapshot_args",
    "pick_close",
    "read_minute_closes",
    "require_research_partition",
    "snapshot_prices",
]

_READABLE: Final = AccessClass.RESEARCH_HISTORY
_MINUTE: Final = "1m"
_COLUMNS: Final = ("bar_start", "bar_end", "close")


class PriceRefused(Exception):
    """読んではいけない partition・snapshot を読もうとした（読み取りを始めずに止める）。"""


def require_research_partition(record: PartitionRecord) -> None:
    """研究履歴の、終わりが 2024-01-01T00:00Z 以前の partition でなければ止める。"""
    partition = record.partition_id
    if partition.access_class is not _READABLE:
        raise PriceRefused(
            f"{partition} は {partition.access_class.value} の区分。ズレの測定は"
            f" {_READABLE.value} の partition だけを読む（D29 §6.3.6）"
        )
    if SEALED_RESEARCH_UNTIL < record.interval.end:
        raise PriceRefused(
            f"{partition} の終わりは {record.interval.end} で {SEALED_RESEARCH_UNTIL} より後。"
            "2024 年以降の価格は開かない（D29 §6.3.6、ADR-0037）"
        )


@dataclass(frozen=True, slots=True)
class MinuteCloses:
    """1 分足の開始・終了の時刻（昇順）と終値の文字列（同じ並び）。"""

    starts: tuple[UtcTime, ...]
    ends: tuple[UtcTime, ...]
    closes: tuple[str, ...]


def pick_close(bars: MinuteCloses, day_end: UtcTime, window: timedelta) -> Decimal | None:
    """日替わり `day_end` までに終わった最後の足の終値。

    その足が前 `window` の中に始まっていなければ `None`。
    """
    index = bisect.bisect_right(bars.ends, day_end) - 1
    if index < 0 or bars.starts[index] < day_end - window:
        return None
    return decimal_from_str(bars.closes[index])


class _Manifest(Protocol):
    @property
    def series(self) -> Sequence[Any]: ...

    @property
    def partitions(self) -> Sequence[PartitionRecord]: ...


class _Readable(Protocol):
    @property
    def manifest(self) -> _Manifest: ...


class _Store(Protocol):
    def open_readable(self, snapshot_id: str) -> _Readable: ...

    def partition_file(self, snapshot_dir: str, partition_id: Any) -> Path: ...


#: partition のファイルから 3 つの列（文字列）を読む関数。既定は polars で読む。
ReadColumns = Callable[[Path, Sequence[str]], Mapping[str, Sequence[str]]]


def _read_parquet_columns(path: Path, columns: Sequence[str]) -> Mapping[str, Sequence[str]]:
    import polars as pl  # 読む時にだけ読み込む（テストと測定以外の段で読み込まない）

    frame = pl.read_parquet(path, columns=list(columns))
    return {name: [str(v) for v in frame.get_column(name).to_list()] for name in columns}


def read_minute_closes(
    store: _Store,
    snapshot_id: str,
    symbol: str,
    read_columns: ReadColumns = _read_parquet_columns,
) -> MinuteCloses:
    """承認済みの snapshot から、通貨ペアの 1 分足（bid）の時刻と終値を読む。

    読むのは研究履歴の partition だけ（`require_research_partition`）。
    """
    readable = store.open_readable(snapshot_id)
    manifest = readable.manifest
    series = [
        record.series_id
        for record in manifest.series
        if str(record.series_id.symbol) == symbol
        and record.series_id.timeframe.id == _MINUTE
        and record.series_id.basis is PriceBasis.BID
    ]
    if len(series) != 1:
        raise PriceRefused(
            f"snapshot {snapshot_id} に {symbol} の 1 分足（bid）の系列が 1 つでない"
        )
    records = [r for r in manifest.partitions if r.partition_id.series == series[0]]
    research = [r for r in records if r.partition_id.access_class is _READABLE]
    if len(research) != 1:
        raise PriceRefused(
            f"snapshot {snapshot_id} の {symbol} の 1 分足に研究履歴の partition が 1 つでない"
        )
    record = research[0]
    require_research_partition(record)
    require_partition_read_allowed(record.partition_id, None, snapshot_id)
    path = store.partition_file(snapshot_id, record.partition_id)
    columns = read_columns(path, _COLUMNS)
    starts = tuple(UtcTime.parse(t) for t in columns["bar_start"])
    ends = tuple(UtcTime.parse(t) for t in columns["bar_end"])
    closes = tuple(columns["close"])
    if not (len(starts) == len(ends) == len(closes)):
        raise PriceRefused(f"snapshot {snapshot_id} の {symbol} の列の長さが揃わない")
    order = sorted(range(len(ends)), key=ends.__getitem__)
    return MinuteCloses(
        starts=tuple(starts[i] for i in order),
        ends=tuple(ends[i] for i in order),
        closes=tuple(closes[i] for i in order),
    )


def snapshot_prices(
    store: _Store,
    snapshots: Mapping[str, str],
    day_ends: Mapping[date, UtcTime],
    window: timedelta,
    read_columns: ReadColumns = _read_parquet_columns,
) -> dict[tuple[str, date], Decimal]:
    """通貨ペアごとの snapshot から、日替わりごとの `P`（作れない日は入れない）。"""
    found: dict[tuple[str, date], Decimal] = {}
    for symbol, snapshot_id in sorted(snapshots.items()):
        bars = read_minute_closes(store, snapshot_id, symbol, read_columns)
        for day, end in day_ends.items():
            price = pick_close(bars, end, window)
            if price is not None:
                found[(symbol, day)] = price
    return found


def parse_snapshot_args(items: Iterable[str], symbols: Sequence[str]) -> dict[str, str]:
    """`--snapshot <通貨ペア>=<snapshot の識別子>` の並びを読む（8 通貨そろうこと）。"""
    mapping: dict[str, str] = {}
    for item in items:
        symbol, sep, snapshot_id = item.partition("=")
        if not sep or symbol not in symbols or not snapshot_id or symbol in mapping:
            raise ValueError(
                "--snapshot は '<通貨ペア>=<snapshot の識別子>' の形で、8 通貨に 1 つずつ: "
                f"{item!r}"
            )
        mapping[symbol] = snapshot_id
    if set(mapping) != set(symbols):
        raise ValueError(f"--snapshot に無い通貨ペア: {sorted(set(symbols) - set(mapping))}")
    return mapping
