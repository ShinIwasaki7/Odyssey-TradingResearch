"""スワップの取り込みの検査のうち、研究の期間の部分と封印の部分が同じ関数を使うもの（D29 §3.3）。

**コードの場所**（D29 §3.9.4、仮置き 157【決定】）: 取り込みのツールの PR（PR 2）では
`tools/ops/swap_ingest/checks.py` の中にあった。封印の部分（2024-01-01 以後）の検査と表の行の
作成を関所の許可の下の `marketdata` の処理（`marketdata.application.swap_sealed_intake`）に置く
ため、両方が使う部分をここへ移し、ツールも同じ関数を使う。移す前後で、研究の期間の検査の結果と値の
版の識別子が変わらないことを、ツールのテスト（`tests/unit/tools/test_swap_ingest_*.py`）で確かめる。

- `DECIMAL_TEXT`: 検査 1 の十進数の書式（仮置き 39【決定】。指数の表記は不可）。
- `read_swap_pair`: 1 行の買い・売りの欄の読み方（検査 1 の値の書式と、片方だけが空欄の行の扱い。
  D29 §3.3 の 2027-01-01 の注記）。
- `trading_day_end_moments`・`trading_dates`: 取引日の終わり（`trading_day_ends` と同じ数え方。
  仮置き 2【決定】）。日付と、その日付のニューヨーク 17 時（日替わり）の UTC の時刻を返す。
- `build_day_rows`: 取引日の終わり × 通貨ペア × 向きの表の行と、検査 4・6・7・9 に当たった日付。

値はどの関数の例外の文にも入れない（D29 §3.8.5・§3.9.6）。
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Final

from odyssey_fx.common.money import decimal_from_int, decimal_from_str
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.calendar import TradingCalendar, trading_day_ends
from odyssey_fx.marketdata.domain.errors import MarketDataValueError
from odyssey_fx.marketdata.domain.swap_table import SIDES, TableRow

__all__ = [
    "DECIMAL_TEXT",
    "DayRows",
    "PairSide",
    "build_day_rows",
    "read_swap_pair",
    "trading_dates",
    "trading_day_end_moments",
]

#: 検査 1 の十進数の書式（符号・整数部・小数部。指数の表記は不可。仮置き 39【決定】）。
DECIMAL_TEXT: Final = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")

PairSide = tuple[str, str]


def read_swap_pair(long_text: str | None, short_text: str | None) -> tuple[Decimal, Decimal] | None:
    """1 行の買い・売りの欄を十進数として読む。読めない行（検査 1 の失敗）は `None`。

    片方だけが空欄なら、空欄の向きを 0 とする。0 の向きは `build_day_rows` が仮定付きの 0 の行に
    し、値がある向きはそのまま使う（D29 §3.3 の 2027-01-01 の注記。人間の決定）。両方が空欄の行は
    読めない行にする。空欄は長さ 0 の欄だけで、空白の文字だけの欄は読めない値である。
    """
    if long_text == "" and short_text == "":
        return None
    values: list[Decimal] = []
    for text in (long_text, short_text):
        if text == "":
            values.append(decimal_from_int(0))
        elif text is not None and DECIMAL_TEXT.fullmatch(text):
            values.append(decimal_from_str(text))
        else:
            return None
    return values[0], values[1]


def trading_day_end_moments(
    calendar: TradingCalendar, first: date, last: date
) -> tuple[tuple[date, UtcTime], ...]:
    """`first`〜`last`（両端を含む）の取引日の終わりの日付と、その時刻（UTC）。

    `trading_day_ends`（D07 §5.5。週末と取引日単位の休場は数えない）と同じ数え方（D29 仮置き 2
    【決定】）。日付はニューヨークの暦の日付で、時刻はその日付の取引日の境界（ニューヨーク 17 時。
    日替わりの付与の時刻）である。
    """
    start = UtcTime(datetime(first.year, first.month, first.day, tzinfo=UTC) - timedelta(days=1))
    end = UtcTime(datetime(last.year, last.month, last.day, tzinfo=UTC) + timedelta(days=2))
    ends = trading_day_ends(calendar, Interval(start, end))
    if ends is None:
        raise MarketDataValueError("calendar has no single trading-day boundary")
    moments: dict[date, UtcTime] = {}
    for moment in ends:
        moments[moment.value.astimezone(calendar.tz).date()] = moment
    return tuple((day, moments[day]) for day in sorted(moments) if first <= day <= last)


def trading_dates(calendar: TradingCalendar, first: date, last: date) -> tuple[date, ...]:
    """`first`〜`last`（両端を含む）の取引日の終わりの日付（ニューヨークの暦）。"""
    return tuple(day for day, _ in trading_day_end_moments(calendar, first, last))


@dataclass(frozen=True, slots=True)
class DayRows:
    """取引日の終わり × 通貨ペア × 向きの表の行と、検査 4・6・7・9 に当たった日付（ISO の文字列）。

    `abs_values` は 0 でない値の絶対値で、**値そのもの**である（研究の期間の「測るだけ」の回だけが
    使う。報告・標準出力・manifest には渡さない）。表示の文字列（`repr`）には値を出さない。
    """

    rows: tuple[TableRow, ...] = field(repr=False)
    check4: Mapping[PairSide, tuple[str, ...]]
    check6: Mapping[PairSide, tuple[str, ...]]
    check7: Mapping[PairSide, tuple[str, ...]]
    check9: Mapping[str, tuple[str, ...]]
    abs_values: Mapping[PairSide, tuple[Decimal, ...]] = field(repr=False)


def build_day_rows(
    days: Iterable[date],
    symbols: Sequence[str],
    used: Mapping[tuple[date, str], tuple[Decimal, Decimal]],
    *,
    limits: Mapping[str, Decimal] | None,
    assumed_until: date,
) -> DayRows:
    """表の行を作り、検査 4・6・7・9 に当たった日付を集める（D29 §3.3、D29-4、仮置き 20【決定】）。

    - 検査 4: その日のその通貨ペアの行が無い → 買い・売りとも 0 で仮定付き。
    - 検査 6: 値が 0（片方だけの空欄を含む。`read_swap_pair`）→ その向きを 0 で仮定付き。
    - 検査 7: 0 でない値の絶対値が通貨ペアの上限を超える（`limits` が `None` なら当てない）。警告。
    - 検査 9: 買いと売りがどちらも正。警告。
    - 0 でない値は `assumed_until` 以前の日付なら仮定付き（仮置き 11【決定】）。
    """
    rows: list[TableRow] = []
    c4: dict[PairSide, list[str]] = defaultdict(list)
    c6: dict[PairSide, list[str]] = defaultdict(list)
    c7: dict[PairSide, list[str]] = defaultdict(list)
    c9: dict[str, list[str]] = defaultdict(list)
    abs_values: dict[PairSide, list[Decimal]] = defaultdict(list)
    zero = decimal_from_int(0)
    for d in days:
        for base in symbols:
            pair = used.get((d, base))
            if pair is None:
                for side in SIDES:
                    c4[(base, side)].append(d.isoformat())
                    rows.append(TableRow(d, base, side, zero, True))
                continue
            if pair[0] > 0 and pair[1] > 0:
                c9[base].append(d.isoformat())
            for side, value in zip(SIDES, pair, strict=True):
                if value.is_zero():
                    c6[(base, side)].append(d.isoformat())
                    rows.append(TableRow(d, base, side, zero, True))
                    continue
                abs_values[(base, side)].append(abs(value))
                if limits is not None and abs(value) > limits[base]:
                    c7[(base, side)].append(d.isoformat())
                rows.append(TableRow(d, base, side, value, d <= assumed_until))
    return DayRows(
        rows=tuple(rows),
        check4={k: tuple(v) for k, v in c4.items()},
        check6={k: tuple(v) for k, v in c6.items()},
        check7={k: tuple(v) for k, v in c7.items()},
        check9={k: tuple(v) for k, v in c9.items()},
        abs_values={k: tuple(v) for k, v in abs_values.items()},
    )
