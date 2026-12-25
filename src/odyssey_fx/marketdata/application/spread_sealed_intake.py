"""封印の期間の 1 分足のスプレッドの列から、幅の系列と日数の合否を作る（D50 第6.3節。実装 PR 7）。

I/O は持たない。読む口（`read`）は `app` が関所の許可つきで渡す。規則は研究期間の表と同じ（第6.3.1
節の B3）で、違うのは次の 2 つだけ（実装 PR 7 の確認ページ 1 回目の答え 1〜3 = A）:

- 必要な日数（封印の期間だけの値）。
- 分け方は選び直さず、元の版の通貨ごとの分け方をそのまま使う。

手順:

1. `choose_weeks`: 通貨 × 取引週ごとに読む partition を 1 つ選ぶ。封印の期間の最初の週から最後の週
   まで抜けがあれば止める（2 回目の軽い d）。同じ週が 2 つ以上の snapshot にあれば、ダイジェストが
   同じなら最初に承認された方を読み、違えば止める（同 c。D09 第9.10.3節の 5 と同じ）。manifest だけ
   で決まり、partition は開かない。
2. `build_sealed_series`: 週ごとに、取引日 × 15 分の観測（開場の分で、列が負でない分の幅の平均。欠
   けの扱いは第5.3節）に補正（倍率。決定 P18）を掛け、価格の単位の値を系列のファイルにする。値は丸
   めない（分数のまま書く。丸めは表を集計する側）。
3. 終わりの週ごとの合否: 封印の期間の最初の週からその週までで、値を持たなければならないすべてのマス
   （カレンダーで開場の分か、記録のある分を含むマス。第4.2節）の観測のある取引日が必要な日数以上
   か。

**値も件数も出さない**（B4・P15）: 結果が持つのはハッシュと合否だけで、系列の中身は表示の文字列に出
さない。止める理由の文には、通貨・週・日付・数を書かない（ADR-0037 第9項: 欠けの一覧を作らない）。
"""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_right
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from fractions import Fraction
from typing import Final

from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.trading_slot import (
    SLOT_LENGTH,
    TRADING_DAY_BOUNDARY,
    TradingSlot,
    kind_of,
    trading_slot_of,
)
from odyssey_fx.marketdata.application.partition_digest import partition_digest_hex
from odyssey_fx.marketdata.domain.access import SEALED_RESEARCH_UNTIL, sealed_partition_period
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.errors import SealedSpreadStop
from odyssey_fx.marketdata.domain.snapshot import PartitionId
from odyssey_fx.marketdata.domain.spread_sealed import (
    SERIES_COLUMNS,
    IngestedSpreadPart,
    RequiredDays,
    SeriesFileEntry,
    SufficiencyRow,
)
from odyssey_fx.marketdata.domain.spread_table import SymbolPartition

__all__ = [
    "MinutePartition",
    "SealedSeriesBuild",
    "SealedSeriesFile",
    "build_sealed_series",
    "choose_weeks",
]

_SLOT_SECONDS: Final = int(SLOT_LENGTH.total_seconds())

_Cell = tuple[str, int]  # (曜日の種類, 15 分の番号)。期間は全期間 1 つだけ


@dataclass(frozen=True, slots=True)
class MinutePartition:
    """承認済みの snapshot の、封印の区分の 1 分足の partition 1 つ（manifest から）。"""

    snapshot_id: str
    approved_at: UtcTime
    partition_id: PartitionId
    digest: str

    @property
    def symbol(self) -> str:
        return str(self.partition_id.series.symbol)

    @property
    def period(self) -> Interval:
        period = self.partition_id.period
        if period is None:
            raise SealedSpreadStop("a partition without a trading week cannot be ingested")
        return period


@dataclass(frozen=True, slots=True)
class SealedSeriesFile:
    """書き出す系列の 1 ファイル（中身は表示しない）。"""

    entry: SeriesFileEntry
    data: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class SealedSeriesBuild:
    """取り込みの結果（記録に入る部分と、版管理の外に置くファイル）。"""

    part: IngestedSpreadPart
    files: tuple[SealedSeriesFile, ...] = field(repr=False)


def choose_weeks(
    found: Iterable[MinutePartition], symbols: Sequence[str]
) -> tuple[tuple[MinutePartition, ...], ...]:
    """読む partition を、取引週の順（内側は `symbols` の順）に 1 つずつ選ぶ。"""
    groups: dict[tuple[str, UtcTime], list[MinutePartition]] = {}
    for item in found:
        if item.symbol in symbols:
            groups.setdefault((item.symbol, item.period.start), []).append(item)
    if not groups:
        raise SealedSpreadStop("no approved sealed 1-minute partition of the standard set exists")
    last = max(start for _, start in groups)
    weeks: list[tuple[MinutePartition, ...]] = []
    start = SEALED_RESEARCH_UNTIL
    while start <= last:
        chosen: list[MinutePartition] = []
        for symbol in symbols:
            group = groups.get((symbol, start))
            if not group:
                raise SealedSpreadStop(
                    "a trading week without an approved partition lies inside the period to"
                    " ingest; nothing was read or built (D50 実装 PR 7 の 2 回目の軽い d)"
                )
            if len({item.digest for item in group}) > 1:
                raise SealedSpreadStop(
                    "the same trading week has different digests in two approved snapshots;"
                    " nothing was read or built (D09 §9.10.3 の 5)"
                )
            chosen.append(min(group, key=lambda item: (item.approved_at.value, item.snapshot_id)))
        weeks.append(tuple(chosen))
        start = sealed_partition_period(start).end
    return tuple(weeks)


def build_sealed_series(
    weeks: Sequence[Sequence[MinutePartition]],
    read: Callable[[MinutePartition], Sequence[Bar]],
    *,
    partitions: Mapping[str, SymbolPartition],
    ratios: Mapping[str, Fraction],
    points: Mapping[str, Decimal],
    calendar: TradingCalendar,
    required: RequiredDays,
    tool: tuple[str, str],
) -> SealedSeriesBuild:
    """`choose_weeks` の並びを順に読み、系列のファイルと終わりの週ごとの合否を作る。"""
    if calendar.trading_day_boundary != TRADING_DAY_BOUNDARY:
        raise SealedSpreadStop("the trading-day boundary of the calendar is not 17:00 New York")
    if any(item.period_split != "all" for item in partitions.values()):
        raise SealedSpreadStop("the sealed part supports the undivided period only")
    if any(ratio <= 0 for ratio in ratios.values()):
        raise SealedSpreadStop("a correction ratio is not positive")
    must_have: dict[str, set[_Cell]] = {symbol: set() for symbol in partitions}
    days: dict[str, dict[_Cell, set[date]]] = {symbol: {} for symbol in partitions}
    files: list[SealedSeriesFile] = []
    rows: list[SufficiencyRow] = []
    slots = _SlotCache()
    for week in weeks:
        sessions = _sessions(calendar, week[0].period)
        open_slots = _open_slots(sessions)
        for source in week:
            symbol = source.symbol
            kind_set = partitions[symbol].kind_set
            bars = read(source)
            if partition_digest_hex(bars) != source.digest:
                raise SealedSpreadStop(
                    "a sealed partition does not match the digest of its snapshot manifest"
                )
            recorded, observed = _aggregate(bars, source.period, sessions, slots)
            cells = must_have[symbol]
            cells.update(_cell(kind_set, slot) for slot in open_slots)
            cells.update(_cell(kind_set, slot) for slot in recorded)
            for slot in observed:
                days[symbol].setdefault(_cell(kind_set, slot), set()).add(slot.start_date)
            scale = ratios[symbol] * Fraction(points[symbol])
            body = _csv(observed, scale)
            place = (
                symbol,
                source.partition_id.access_class.value,
                source.period.start.value.strftime("%Y%m%dT%H%MZ"),
            )
            files.append(
                SealedSeriesFile(
                    entry=SeriesFileEntry(*place, sha256=hashlib.sha256(body).hexdigest()),
                    data=body,
                )
            )
            rows.append(
                SufficiencyRow(
                    *place,
                    sufficient=bool(cells)
                    and all(len(days[symbol].get(cell, ())) >= required.days for cell in cells),
                )
            )
    files.sort(key=lambda item: (item.entry.symbol, item.entry.week_start))
    rows.sort(key=lambda item: (item.symbol, item.week_start))
    return SealedSeriesBuild(
        part=IngestedSpreadPart(
            tool=tool[0],
            tool_version=tool[1],
            calendar_id=calendar.id,
            calendar_version=calendar.version,
            required=required,
            source_digest=_source_digest(weeks),
            files=tuple(item.entry for item in files),
            sufficiency=tuple(rows),
        ),
        files=tuple(files),
    )


class _SlotCache:
    """1 分のマスの場所（同じ UTC の 15 分の中の分は同じマス。第4.2節【導出】）。"""

    def __init__(self) -> None:
        self._known: dict[int, TradingSlot] = {}

    def at(self, moment: UtcTime) -> TradingSlot:
        block = int(moment.value.timestamp()) // _SLOT_SECONDS
        slot = self._known.get(block)
        if slot is None:
            slot = self._known[block] = trading_slot_of(moment)
        return slot


def _cell(kind_set: str, slot: TradingSlot) -> _Cell:
    kind = kind_of(kind_set, slot)
    if kind is None:
        raise SealedSpreadStop(
            "a record or an open session lies between Friday 17:00 and Sunday 17:00 New York,"
            " outside every kind of trading day (D50 §4.2)"
        )
    return (kind, slot.slot)


def _sessions(calendar: TradingCalendar, period: Interval) -> list[tuple[datetime, datetime]]:
    return [(part.start.value, part.end.value) for part in calendar.sessions(period)]


def _open_slots(sessions: Sequence[tuple[datetime, datetime]]) -> set[TradingSlot]:
    """開場の分を 1 つ以上含むマスの場所（研究期間の道具の `calendar_slots` と同じ数え方）。"""
    out: set[TradingSlot] = set()
    for start, end in sessions:
        second, stop = int(start.timestamp()), int(end.timestamp())
        while second < stop:
            out.add(trading_slot_of(UtcTime(datetime.fromtimestamp(second, UTC))))
            second = (second // _SLOT_SECONDS + 1) * _SLOT_SECONDS
    return out


def _aggregate(
    bars: Sequence[Bar],
    period: Interval,
    sessions: Sequence[tuple[datetime, datetime]],
    slots: _SlotCache,
) -> tuple[set[TradingSlot], dict[TradingSlot, tuple[int, int]]]:
    """記録のあるマスの場所と、観測に入る分の（数, 幅の和。ポイント）。"""
    starts = [start for start, _ in sessions]
    recorded: set[TradingSlot] = set()
    observed: dict[TradingSlot, tuple[int, int]] = {}
    for bar in bars:
        if bar.minute is None or bar.bar_start < period.start or bar.bar_end > period.end:
            raise SealedSpreadStop("a sealed partition holds a bar outside its trading week")
        slot = slots.at(bar.bar_start)
        recorded.add(slot)
        index = bisect_right(starts, bar.bar_start.value) - 1
        if index < 0 or bar.bar_start.value >= sessions[index][1]:
            continue  # 休場の分の記録はどのマスの観測にもならない（第4.2節）
        spread = bar.minute.spread
        if spread < 0:
            continue  # 列が負の分は観測に入れない。0 は入れる（第5.3節）
        count, total = observed.get(slot, (0, 0))
        observed[slot] = (count + 1, total + spread)
    return recorded, observed


def _csv(observed: Mapping[TradingSlot, tuple[int, int]], scale: Fraction) -> bytes:
    lines = [",".join(SERIES_COLUMNS)]
    for slot in sorted(observed):
        count, total = observed[slot]
        value = Fraction(total, count) * scale
        lines.append(
            f"{slot.start_date.isoformat()},{slot.slot},{value.numerator}/{value.denominator}"
        )
    return ("\n".join(lines) + "\n").encode("utf-8")


def _source_digest(weeks: Sequence[Sequence[MinutePartition]]) -> str:
    """読んだ partition（通貨・週・ダイジェスト）をまとめたハッシュ。"""
    listed = sorted([str(item.partition_id), item.digest] for week in weeks for item in week)
    return hashlib.sha256(json.dumps(listed, separators=(",", ":")).encode("utf-8")).hexdigest()
