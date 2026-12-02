"""BIS の応答とくりっく 365 の CSV の行の読み分け（D29 §6.3.4・§6.3.5、仮置き 61・76【決定】）。

どちらも、1 行ずつ**日付の列だけ**を見て、2024-01-01 以後の行は値の列を解釈せずに捨て、どこにも持た
ない（ディスクにも書かない）。捨てた行の数だけを返す。残す行は受け取ったままのバイト列（行末を含む）
で持つので、写しのファイルは「受け取ったバイト列から 2024-01-01 以後の行を除いたもの」になる。

行はバイト列のまま改行（LF）で分ける。UTF-8 と Shift_JIS（cp932）のどちらでも、LF のバイト（0x0A）
は文字の途中に現れないので、分けた後に 1 行ずつ文字に直せる。

このモジュールは通信しない（`HttpResult` は取得の結果の入れ物だけ）。
"""

from __future__ import annotations

import csv
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final

__all__ = [
    "PAIRS_LABEL",
    "PERIOD_LABEL",
    "SEALED_FROM",
    "BisSplit",
    "HttpResult",
    "TfxFile",
    "TfxRow",
    "parse_tfx_date",
    "read_tfx",
    "split_bis",
]

#: 封印の始まり（ADR-0037 第1項）。この日以後の行は捨てる。
SEALED_FROM: Final = date(2024, 1, 1)
_BOM: Final = b"\xef\xbb\xbf"
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_SLASH_DATE = re.compile(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})")
_COMPACT_DATE = re.compile(r"(\d{4})(\d{2})(\d{2})")
#: くりっく 365 の CSV の 1 行目の前置きの行の最初の欄（控えの第66節）。
PERIOD_LABEL: Final = "期間指定"
#: 前置きの行の期間。区切りは全角の「～」（U+FF5E。cp932 の 0x8160 を読んだ文字）か半角の「~」。
_PERIOD = re.compile(r"([0-9/-]+)\s*[～~]\s*([0-9/-]+)")
#: 2 行目の前置きの行の最初の欄（控えの第68節・第69節）。
PAIRS_LABEL: Final = "通貨ペア"
#: 2 行目の通貨ペアの並びの 1 つ（例の形: `USD/JPY`）。
_LISTED_PAIR = re.compile(r"[A-Z]{3}/[A-Z]{3}")


@dataclass(frozen=True, slots=True)
class HttpResult:
    """1 本の要求の結果。`status` は HTTP の状態の番号（接続できなければ `None`）。"""

    status: int | None
    body: bytes | None
    error: str | None


def _lines(data: bytes) -> list[bytes]:
    """LF で分けたバイト列の行（行末を含む。CRLF は CR を含めて 1 行。
    最後の改行が無ければ無いまま）。"""
    parts = data.split(b"\n")
    lines = [p + b"\n" for p in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def _fields(text: str) -> list[str] | None:
    """1 行を CSV の欄に分ける（引用符を含む）。読めなければ `None`。"""
    stripped = text.rstrip("\r\n")
    try:
        rows = list(csv.reader([stripped]))
    except csv.Error:
        return None
    return rows[0] if len(rows) == 1 else []


@dataclass(frozen=True, slots=True)
class BisSplit:
    """BIS の応答を読み分けた結果。値は持たない（`kept` は残す行のバイト列で、写しに書くだけ）。"""

    encoding_ok: bool
    columns: tuple[str, ...]
    date_column_found: bool
    kept: bytes = b""
    rows_total: int = 0
    rows_kept: int = 0
    dropped_from_2024: int = 0
    dropped_unreadable: int = 0
    first_date: date | None = None
    last_date: date | None = None

    @property
    def out_of_range(self) -> bool:
        """要求の外の行（2024-01-01 以後・日付の読めない行）を捨てたか（仮置き 61【決定】の印）。"""
        return self.dropped_from_2024 > 0 or self.dropped_unreadable > 0


def split_bis(data: bytes, date_column: str) -> BisSplit:
    """BIS の CSV の応答を読み分ける（値の列は解釈しない）。

    日付の読めない行（欄の数が違う・日付が `YYYY-MM-DD` でない）は、封印の部分かどうかを決められない
    ので、2024-01-01 以後の行と同じく捨てて数え、印を付ける（PR #248 の実装の仮置き）。
    """
    bom = _BOM if data.startswith(_BOM) else b""
    body = data[len(bom) :]
    lines = _lines(body)
    if not lines:
        return BisSplit(encoding_ok=True, columns=(), date_column_found=False)
    try:
        header_text = lines[0].decode("utf-8")
    except UnicodeDecodeError:
        return BisSplit(encoding_ok=False, columns=(), date_column_found=False)
    columns = tuple(_fields(header_text) or ())
    if date_column not in columns:
        return BisSplit(encoding_ok=True, columns=columns, date_column_found=False)
    index = columns.index(date_column)
    kept: list[bytes] = [bom, lines[0]]
    total = kept_count = dropped_2024 = dropped_unreadable = 0
    dates: list[date] = []
    for raw in lines[1:]:
        if not raw.strip():
            continue
        total += 1
        try:
            fields = _fields(raw.decode("utf-8"))
        except UnicodeDecodeError:
            fields = None
        day = _iso(fields[index]) if fields and len(fields) == len(columns) else None
        if day is None:
            dropped_unreadable += 1
            continue
        if day >= SEALED_FROM:
            dropped_2024 += 1
            continue
        kept.append(raw)
        kept_count += 1
        dates.append(day)
    return BisSplit(
        encoding_ok=True,
        columns=columns,
        date_column_found=True,
        kept=b"".join(kept),
        rows_total=total,
        rows_kept=kept_count,
        dropped_from_2024=dropped_2024,
        dropped_unreadable=dropped_unreadable,
        first_date=min(dates) if dates else None,
        last_date=max(dates) if dates else None,
    )


def _iso(text: str) -> date | None:
    text = text.strip()
    if not _ISO_DATE.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def parse_tfx_date(text: str) -> date | None:
    """くりっく 365 の `取引日` を読む。

    `YYYY/MM/DD`・`YYYY-MM-DD`・`YYYYMMDD`（月と日は 1 桁も許す。PR #248 の実装の仮置き）。
    """
    text = text.strip()
    match = _SLASH_DATE.fullmatch(text) or _COMPACT_DATE.fullmatch(text)
    if match is None:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class TfxRow:
    """くりっく 365 の 2023-12-31 以前の 1 行。
    値の列は文字列のまま（十進数として読むのは検査の段）。"""

    line: int
    trade_date: date
    product: str
    product_type: str
    value_text: str


@dataclass(frozen=True, slots=True)
class TfxFile:
    """人間が保存した 1 本のファイルを読み分けた結果。

    `encoding` は読めた文字コード（`utf-8` か `cp932`。読めなければ `None`）。`problems` は
    2023-12-31 以前とみなせない行の失敗（行番号と種類）で、1 つでもあれば受け取りの検査に通らない。

    `period` は 1 行目の前置きの行「期間指定」の期間（始まり・終わり。前置きが無ければ `None`）、
    `period_text` はその期間の欄の文字列（受け取ったまま。読めなかったときは値かもしれないので、
    失敗の文には出さず、読めた `period` から作った文字列だけを出す）。
    `listed_pairs` は 2 行目の前置きの行「通貨ペア」の並び（検査には使わず、受け取りの記録に書く
    だけ。控えの第69節）。`header_line` は見出しの行の番号（前置きが無ければ 1、あれば 3）。
    `preamble_problem` は前置きの行の失敗の種類（`PREAMBLE_FORM`: 前置きが「期間指定」→
    「通貨ペア」の 2 行の形でない、`PERIOD_FORMAT`: 期間が読めない・欄の数が違う、
    `PERIOD_NOT_ONE_YEAR`: 期間が 1 月 1 日〜12 月 31 日の 1 年でない、`PAIRS_FORMAT`: 通貨ペアの
    並びが読めない・欄の数が違う）。失敗があれば行は読まない（D29 §6.3.5、控えの第66節・第69節）。
    """

    encoding: str | None
    header: tuple[str, ...]
    header_ok: bool
    rows: tuple[TfxRow, ...] = ()
    problems: tuple[tuple[int, str], ...] = ()
    dropped_from_2024: int = 0
    kept: bytes = b""
    rows_total: int = 0
    period: tuple[date, date] | None = None
    period_text: str | None = None
    preamble_problem: str | None = None
    listed_pairs: tuple[str, ...] | None = None
    header_line: int = 1


def _decode(data: bytes) -> tuple[str, str] | None:
    for encoding in ("utf-8", "cp932"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return None


def _period(text: str) -> tuple[date, date] | None:
    """前置きの行の期間（`YYYY/MM/DD～YYYY/MM/DD`）を読む。区切りは全角の「～」か半角の「~」。"""
    match = _PERIOD.fullmatch(text.strip())
    if match is None:
        return None
    start = parse_tfx_date(match.group(1))
    end = parse_tfx_date(match.group(2))
    if start is None or end is None:
        return None
    return start, end


def _listed_pairs(fields: Sequence[str]) -> tuple[str, ...] | None:
    """2 行目の「通貨ペア」の行の並びを読む（欄はちょうど 2 つ。並びは引用符で囲んだ 1 欄）。"""
    if len(fields) != 2:
        return None
    pairs = tuple(p.strip() for p in fields[1].split(","))
    if not pairs or not all(_LISTED_PAIR.fullmatch(p) for p in pairs):
        return None
    return pairs


def read_tfx(data: bytes, columns: Sequence[str]) -> TfxFile:
    """くりっく 365 の CSV を読み分ける。

    文字コードは UTF-8（先頭の BOM は許す）か Shift_JIS（cp932）。1 行目の最初の欄が
    「期間指定」か「通貨ペア」なら、前置きは「期間指定」→「通貨ペア」の 2 行だけを許し、期間と
    通貨ペアの並びを読んで、見出しは 3 行目とする（控えの第66節・第69節。ほかの形の前置きは
    失敗。前置きの無いファイルは見出しが 1 行目）。前置きの失敗と、見出しが `columns` と
    違うときは行を読まない。2024-01-01 以後の行は日付の列だけを見て捨て、数だけを返す（仮置き
    61【決定】）。欄の数が違う行と日付の読めない行は `problems` に入れる（受け取りの検査に
    通らない。仮置き 76【決定】）。前置きの行も写しに残す（受け取ったバイト列から 2024-01-01
    以後の行を除いたもの）。
    """
    bom = _BOM if data.startswith(_BOM) else b""
    body = data[len(bom) :]
    decoded = _decode(body)
    if decoded is None:
        return TfxFile(encoding=None, header=(), header_ok=False)
    encoding = decoded[1]
    lines = _lines(body)
    if not lines:
        return TfxFile(encoding=encoding, header=(), header_ok=False)
    first = [f.strip() for f in (_fields(lines[0].decode(encoding)) or ())]
    preamble: list[bytes] = []
    period: tuple[date, date] | None = None
    period_text: str | None = None
    listed_pairs: tuple[str, ...] | None = None
    if first and first[0] in (PERIOD_LABEL, PAIRS_LABEL):
        problem: str | None = None
        second: list[str] = []
        if first[0] == PERIOD_LABEL:
            period_text = first[1] if len(first) == 2 else None
            period = _period(period_text) if period_text is not None else None
        if len(lines) > 1:
            second = [f.strip() for f in (_fields(lines[1].decode(encoding)) or ())]
        if first[0] != PERIOD_LABEL or not second or second[0] != PAIRS_LABEL:
            problem = "PREAMBLE_FORM"
        elif period is None:
            problem = "PERIOD_FORMAT"
        elif not (
            period[0] == date(period[0].year, 1, 1) and period[1] == date(period[0].year, 12, 31)
        ):
            problem = "PERIOD_NOT_ONE_YEAR"
        else:
            listed_pairs = _listed_pairs(second)
            if listed_pairs is None:
                problem = "PAIRS_FORMAT"
        if problem is not None:
            return TfxFile(
                encoding=encoding,
                header=(),
                header_ok=False,
                period=period,
                period_text=period_text,
                preamble_problem=problem,
            )
        preamble = lines[:2]
        lines = lines[2:]
        if not lines:
            return TfxFile(
                encoding=encoding,
                header=(),
                header_ok=False,
                period=period,
                period_text=period_text,
                listed_pairs=listed_pairs,
                header_line=3,
            )
    header = tuple(f.strip() for f in (_fields(lines[0].decode(encoding)) or ()))
    if header != tuple(columns):
        return TfxFile(
            encoding=encoding,
            header=header,
            header_ok=False,
            period=period,
            period_text=period_text,
            listed_pairs=listed_pairs,
            header_line=1 + len(preamble),
        )
    date_index = 2
    kept: list[bytes] = [bom, *preamble, lines[0]]
    rows: list[TfxRow] = []
    problems: list[tuple[int, str]] = []
    dropped = total = 0
    for number, raw in enumerate(lines[1:], start=2 + len(preamble)):
        if not raw.strip():
            continue
        total += 1
        fields = _fields(raw.decode(encoding))
        if not fields or len(fields) != len(columns):
            problems.append((number, "COLUMN_COUNT"))
            continue
        day = parse_tfx_date(fields[date_index])
        if day is None:
            problems.append((number, "DATE"))
            continue
        if day >= SEALED_FROM:
            dropped += 1
            continue
        kept.append(raw)
        rows.append(
            TfxRow(
                line=number,
                trade_date=day,
                product=fields[0].strip(),
                product_type=fields[1].strip(),
                value_text=fields[3].strip(),
            )
        )
    return TfxFile(
        encoding=encoding,
        header=header,
        header_ok=True,
        rows=tuple(rows),
        problems=tuple(problems),
        dropped_from_2024=dropped,
        kept=b"".join(kept),
        rows_total=total,
        period=period,
        period_text=period_text,
        listed_pairs=listed_pairs,
        header_line=1 + len(preamble),
    )
