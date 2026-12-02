"""スワップの値の封印の部分（2024-01-01 以後の行）の検査と区切り（D29 §3.9.5・§3.9.6。PR 2b-1）。

関所の品質確認の許可（`QualityReadPermit`。データ源 `oanda_tokyo_swap_csv`）の下で読んだ原ファイルの
バイト列を受け取り、封印の部分の行について次を行う（I/O は持たない。読むのは adapters の
`read_permitted_raw`、書くのは adapters の `stage_sealed_successor`）。

1. **元の版の照合**（仮置き 151【決定】）: 封印の部分の行のハッシュ（受け取ったままのバイト列の
   SHA-256。仮置き 56【決定】の読み）が、元の版の manifest の記録と同じか。違えば何も作らずに止め
   る。
2. **検査**（D29 §3.9.6 の表、D29-25 (a)【決定】）: 1（列と書式）・2（通貨ペアの対応）・3（重なり
   ）・10（ペアの有無）は失敗なら何も作らない。4・6（値が無い日・0）は 0 で埋めて仮定付き、5（取引
   日の終わりでない日）は使わない、どれも件数を出さない。7（大きさの上限）・9（買い売りがどちらも
   正）は当てて止めず、検査ごとに「警告あり／なし」だけを出す。8（曜日の比）は当てない。
3. **行と区切り**（仮置き 152【決定】）: カレンダー（版 2。仮置き 26【決定】）の取引日の終わり ×
   8 通貨 × 買い・売りの行を、研究の期間の部分と同じ関数（`build_day_rows`）で作る。行の区分と取引週
   は、その行の日替わりの時刻（取引日の終わり。ニューヨーク 17 時）で決める: 日替わりの時刻に終わる
   1 分足の区分と partition の期間（価格と同じ `SealedAccessBoundaries.classify`・`partition_period`
   ）。通貨ペア × 区分 × 取引週で 1 ファイル。CSV の最後の日より後の週は作らない。

**値を出さない**（D29 §3.9.6、仮置き 155【決定】）: 結果の型が持つのは、検査の合否・警告の有無・
partition ごとの行の数とハッシュ（`IngestedSealedPart`）と、書き出すファイルのバイト列
（`SealedPartitionFile.data`。表示の文字列には出さない）だけ。例外は `SealedSwapStop` で、文に値・
日付・行番号・形を書かない。
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, localcontext
from typing import Final

from odyssey_fx.common.money import decimal_from_str, kernel_context
from odyssey_fx.common.time import UtcTime
from odyssey_fx.marketdata.domain.access import SealedAccessBoundaries
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.errors import SealedSwapStop
from odyssey_fx.marketdata.domain.swap_checks import (
    DECIMAL_TEXT,
    build_day_rows,
    trading_day_end_moments,
)
from odyssey_fx.marketdata.domain.swap_source import SEALED_FROM, parse_source
from odyssey_fx.marketdata.domain.swap_table import (
    IngestedSealedPart,
    SealedPartitionEntry,
    TableRow,
    table_csv_bytes,
)

__all__ = [
    "CHECK_FAIL",
    "CHECK_NOT_RUN",
    "CHECK_PASS",
    "SealedBuild",
    "SealedCheckResults",
    "SealedPartitionFile",
    "build_sealed_part",
]

CHECK_PASS: Final = "PASS"
CHECK_FAIL: Final = "FAIL"
CHECK_NOT_RUN: Final = "NOT_RUN"
#: 検査 7・9 の結果（警告の有無だけ。D29-25 (a)【決定】）。
WARNING: Final = "WARNING"
NO_WARNING: Final = "NO_WARNING"

_MINUTE: Final = timedelta(minutes=1)


@dataclass(frozen=True, slots=True)
class SealedCheckResults:
    """封印の部分の検査の結果（番号ごとの合否と、検査 7・9 の警告の有無だけ。D29 §3.9.6）。"""

    check1: str
    check2: str
    check3: str
    check10: str
    check7: str = CHECK_NOT_RUN
    check9: str = CHECK_NOT_RUN

    @property
    def passed(self) -> bool:
        """失敗の検査（1・2・3・10）がすべて合格か。"""
        return all(
            value == CHECK_PASS for value in (self.check1, self.check2, self.check3, self.check10)
        )

    def failed_checks(self) -> tuple[int, ...]:
        """失敗した検査の番号。"""
        pairs = ((1, self.check1), (2, self.check2), (3, self.check3), (10, self.check10))
        return tuple(number for number, value in pairs if value == CHECK_FAIL)

    def record(self) -> dict[str, str]:
        """報告・manifest に書く形（検査の番号 → 合否か警告の有無）。"""
        return {
            "1": self.check1,
            "2": self.check2,
            "3": self.check3,
            "7": self.check7,
            "9": self.check9,
            "10": self.check10,
        }


@dataclass(frozen=True, slots=True)
class SealedPartitionFile:
    """書き出す封印の partition の 1 ファイル（置き場とハッシュは `entry`。中身は表示しない）。"""

    entry: SealedPartitionEntry
    data: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class SealedBuild:
    """封印の部分の検査と区切りの結果。`ingested` と `files` は検査に合格したときだけ持つ。"""

    checks: SealedCheckResults
    ingested: IngestedSealedPart | None
    files: tuple[SealedPartitionFile, ...] = field(repr=False)


def _failed(checks: SealedCheckResults) -> SealedBuild:
    return SealedBuild(checks=checks, ingested=None, files=())


def build_sealed_part(
    data: bytes,
    *,
    expected_sealed_sha256: str,
    symbols: Sequence[str],
    symbol_map: Mapping[str, str],
    abs_limits: Mapping[str, Decimal],
    assumed_until: date,
    calendar: TradingCalendar,
    boundaries: SealedAccessBoundaries,
) -> SealedBuild:
    """原ファイルのバイト列から、封印の部分の検査・行・区切りを作る（モジュールの説明文）。

    十進数の演算は、呼び出し側の Decimal のコンテキストによらず、カーネルの固定のコンテキストで行う
    （研究の期間の検査と同じ。同じ入力なら同じ結果とハッシュになる）。
    """
    with localcontext(kernel_context()):
        return _build(
            data,
            expected_sealed_sha256=expected_sealed_sha256,
            symbols=symbols,
            symbol_map=symbol_map,
            abs_limits=abs_limits,
            assumed_until=assumed_until,
            calendar=calendar,
            boundaries=boundaries,
        )


def _build(
    data: bytes,
    *,
    expected_sealed_sha256: str,
    symbols: Sequence[str],
    symbol_map: Mapping[str, str],
    abs_limits: Mapping[str, Decimal],
    assumed_until: date,
    calendar: TradingCalendar,
    boundaries: SealedAccessBoundaries,
) -> SealedBuild:
    parsed = parse_source(data, sealed_values=True)
    if not parsed.encoding_ok or not parsed.header_ok:
        return _failed(
            SealedCheckResults(
                check1=CHECK_FAIL, check2=CHECK_NOT_RUN, check3=CHECK_NOT_RUN, check10=CHECK_NOT_RUN
            )
        )
    # 元の版の照合（仮置き 151【決定】）。値の列を解釈する前に止める。
    if parsed.sealed_sha256 != expected_sealed_sha256:
        raise SealedSwapStop(
            "the hash of the rows from 2024-01-01 differs from the record of the base version"
            " (D29 仮置き 151); nothing was built"
        )
    sealed = parsed.sealed_rows
    if not sealed:
        raise SealedSwapStop("the source has no rows from 2024-01-01; nothing was built")

    # 検査 1（列と書式）。値の列は十進数の書式だけを確かめる（形は出さない。仮置き 155）。
    check1_ok = (
        parsed.sealed_problem_count == 0
        and parsed.unclassified_problem_count == 0
        and all(
            row.long_text is not None
            and row.short_text is not None
            and DECIMAL_TEXT.fullmatch(row.long_text) is not None
            and DECIMAL_TEXT.fullmatch(row.short_text) is not None
            for row in sealed
        )
    )
    # 検査 2（通貨ペアの対応の表。研究の期間と同じ規則）。
    targets = set(symbols)
    mapped = list(symbol_map.values())
    check2_ok = set(mapped) == targets and len(set(mapped)) == len(mapped)
    # 検査 3（同じ日付・同じ通貨ペアの行が 2 つ以上無い）。
    keys = [(row.trade_date, row.symbol) for row in sealed]
    check3_ok = len(set(keys)) == len(keys)
    # 検査 10（8 通貨のどれにも行がある）。
    present = {symbol_map.get(row.symbol) for row in sealed}
    check10_ok = targets <= present

    def mark(ok: bool) -> str:
        return CHECK_PASS if ok else CHECK_FAIL

    checks = SealedCheckResults(
        check1=mark(check1_ok),
        check2=mark(check2_ok),
        check3=mark(check3_ok),
        check10=mark(check10_ok),
    )
    if not checks.passed:
        return _failed(checks)

    used: dict[tuple[date, str], tuple[Decimal, Decimal]] = {}
    for row in sealed:
        base = symbol_map.get(row.symbol)
        if base is None or base not in targets:
            continue
        assert row.long_text is not None and row.short_text is not None  # noqa: S101 - 検査 1
        used[(row.trade_date, base)] = (
            decimal_from_str(row.long_text),
            decimal_from_str(row.short_text),
        )
    last = max(row.trade_date for row in sealed)
    moments = trading_day_end_moments(calendar, SEALED_FROM, last)
    if not moments:
        raise SealedSwapStop(
            "the calendar has no trading-day end in the rows from 2024-01-01; nothing was built"
        )
    built = build_day_rows(
        [day for day, _ in moments],
        tuple(symbols),
        used,
        limits=abs_limits,
        assumed_until=assumed_until,
    )
    checks = SealedCheckResults(
        check1=checks.check1,
        check2=checks.check2,
        check3=checks.check3,
        check10=checks.check10,
        check7=WARNING if any(built.check7.values()) else NO_WARNING,
        check9=WARNING if any(built.check9.values()) else NO_WARNING,
    )

    # 区切り（仮置き 152【決定】）: 日替わりの時刻に終わる 1 分足の区分と partition の期間。
    place: dict[date, tuple[str, str]] = {}
    for day, moment in moments:
        access_class = boundaries.classify(UtcTime(moment.value - _MINUTE), moment)
        period = boundaries.partition_period(access_class, moment)
        place[day] = (access_class.value, period.start.value.strftime("%Y%m%dT%H%MZ"))
    groups: dict[tuple[str, str, str], list[TableRow]] = defaultdict(list)
    for table_row in built.rows:
        access_class_name, week = place[table_row.trade_date]
        groups[(table_row.symbol, access_class_name, week)].append(table_row)
    files: list[SealedPartitionFile] = []
    for symbol, access_class_name, week in sorted(groups):
        rows = groups[(symbol, access_class_name, week)]
        body = table_csv_bytes(rows)
        files.append(
            SealedPartitionFile(
                entry=SealedPartitionEntry(
                    symbol=symbol,
                    access_class=access_class_name,
                    week_start=week,
                    rows=len(rows),
                    sha256=hashlib.sha256(body).hexdigest(),
                ),
                data=body,
            )
        )
    ingested = IngestedSealedPart(
        calendar_id=calendar.id,
        calendar_version=calendar.version,
        partitions=tuple(item.entry for item in files),
    )
    return SealedBuild(checks=checks, ingested=ingested, files=tuple(files))
