"""人間が保存したスワップの CSV の読み分け（D29 §3.3 の検査 1、§3.8.3、仮置き 39【決定】）。

**コードの場所**: 取り込みのツールの PR（PR 2）では `tools/ops/swap_ingest/source.py` に置き、封印の
部分の取り込みの PR（PR 2b-1。D29 §3.9.4）で、封印の部分の取り込みと同じ関数をツールも使うように
ここへ移した（D29-16 (a) と同じ形）。関数の本体は、封印の部分の値の列を持つかを選ぶ引数
（`sealed_values`）を足したほかは移す前と同じで、ツール（`sealed_values=False`）の結果は移す前と
同じである。

1 行ずつ、まず日付の列だけを見て、研究の期間の部分（2023-12-31 以前）と封印の部分（2024-01-01 以
後）に分ける。

- 研究の期間の部分: 4 つの列を読み、値の列（`SwapLong`・`SwapShort`）は文字列のまま `ResearchRow`
  に持つ（十進数として読むのは取り込みの段だけ。受け取りの段は値の列を使わない）。
- 封印の部分: 日付と通貨ペアの列だけを読み、値の列は解釈せず、どこにも持たない（D29-14 (a)【決定
  】）。例外は、関所の品質確認の許可の下で封印の部分を取り込む `marketdata` の処理（D29 §3.9.4。
  `marketdata.application.swap_sealed_intake`）だけで、`sealed_values=True` のときに値の列を文字列
  のまま `SealedRow` に持つ（表示の文字列（`repr`）には出さない。十進数として読むのはその処理）。
  列の数が 4 であることだけを、区切りの数で確かめる（値の中身は見ない）。封印の部分のハッシュは、
  その行の受け取ったままのバイト列（行末の CR・LF を含む。最後の行の後に改行が無ければ無いま
  ま）を連結して SHA-256 に通して作る（仮置き 56【決定】の読み）。出してよいのはハッシュ・件数・日
  付の範囲・合否だけ。

この段の失敗は「検査 1 の失敗」として件数と種類だけを返し、値は返さない。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date

__all__ = [
    "HEADER",
    "SEALED_FROM",
    "LineProblem",
    "ParsedSource",
    "ResearchRow",
    "SealedRow",
    "parse_source",
]

#: 見出しの行（D29 §3.3 の検査 1）。
HEADER = "TradeDate,Symbol,SwapLong,SwapShort"
#: 封印の部分の始まり（ADR-0046 第1項）。
SEALED_FROM = date(2024, 1, 1)

_BOM = b"\xef\xbb\xbf"
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True, slots=True)
class LineProblem:
    """検査 1 の失敗の 1 件（行番号と種類だけ。値は持たない）。"""

    line: int
    kind: str


@dataclass(frozen=True, slots=True)
class ResearchRow:
    """研究の期間の部分の 1 行。値の列は文字列のまま（十進数として読むのは取り込みの段）。"""

    line: int
    trade_date: date
    symbol: str
    long_text: str
    short_text: str


@dataclass(frozen=True, slots=True)
class SealedRow:
    """封印の部分の 1 行。日付と通貨ペアを持つ。

    値の列（`long_text`・`short_text`）は `parse_source(..., sealed_values=True)` のときだけ持ち
    （関所の許可の下の封印の部分の取り込みだけ。D29 §3.9.4）、表示の文字列（`repr`）には出さない。
    """

    trade_date: date
    symbol: str
    long_text: str | None = field(default=None, repr=False)
    short_text: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class ParsedSource:
    """読み分けた結果。

    `header_ok` が偽か `encoding_ok` が偽なら、行は読んでいない。`research_problems` は研究の期間の
    部分の検査 1 の失敗（行番号と種類）。封印の部分と、日付が読めず部分を決められない行の失敗は件数
    だけ。
    """

    encoding_ok: bool
    header_ok: bool
    research_rows: tuple[ResearchRow, ...] = ()
    sealed_rows: tuple[SealedRow, ...] = ()
    research_problems: tuple[LineProblem, ...] = ()
    sealed_problem_count: int = 0
    unclassified_problem_count: int = 0
    sealed_sha256: str = field(default=hashlib.sha256(b"").hexdigest())

    @property
    def check1_passed(self) -> bool:
        return (
            self.encoding_ok
            and self.header_ok
            and not self.research_problems
            and self.sealed_problem_count == 0
            and self.unclassified_problem_count == 0
        )


def _read_date(text: str) -> date | None:
    if not _DATE.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def parse_source(data: bytes, *, sealed_values: bool = False) -> ParsedSource:
    """CSV のバイト列を読み分ける。値の列は十進数として読まない（取り込みの段の仕事）。

    文字コードは UTF-8（先頭の BOM は許す）、改行は LF か CRLF（仮置き 39【決定】）。
    `sealed_values` が真なら、封印の部分の行の値の列を文字列のまま持つ（関所の許可の下の封印の部分の
    取り込みだけが使う。D29 §3.9.4）。偽（ツールの既定）なら持たない（移す前と同じ）。
    """
    if data.startswith(_BOM):
        data = data[len(_BOM) :]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return ParsedSource(encoding_ok=False, header_ok=False)
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines or lines[0].removesuffix("\r") != HEADER:
        return ParsedSource(encoding_ok=True, header_ok=False)
    # 最後の行の後に改行があるか（無ければ、封印の部分のハッシュにも改行を足さない）。
    last_line_has_newline = text.endswith("\n")

    research: list[ResearchRow] = []
    sealed: list[SealedRow] = []
    problems: list[LineProblem] = []
    sealed_problems = 0
    unclassified = 0
    sealed_hash = hashlib.sha256()
    for number, raw in enumerate(lines[1:], start=2):
        line = raw.removesuffix("\r")
        head = line.split(",", 2)
        trade_date = _read_date(head[0]) if head else None
        if trade_date is None:
            unclassified += 1
            continue
        if trade_date >= SEALED_FROM:
            # 封印の部分: 日付と通貨ペアの列だけを読む。値の列は区切りの数だけを数え、中身は見ない。
            # ハッシュは受け取ったままのバイト列（行末の CR・LF を含む）から作る（仮置き 56【決定】
            # の読み。人間の答えの記録の第39節）。
            ending = b"\n" if number < len(lines) or last_line_has_newline else b""
            sealed_hash.update(raw.encode("utf-8") + ending)
            if len(head) != 3 or head[2].count(",") != 1 or "\r" in line or not head[1]:
                sealed_problems += 1
                continue
            if sealed_values:
                long_text, short_text = head[2].split(",")
                sealed.append(
                    SealedRow(
                        trade_date=trade_date,
                        symbol=head[1],
                        long_text=long_text,
                        short_text=short_text,
                    )
                )
            else:
                sealed.append(SealedRow(trade_date=trade_date, symbol=head[1]))
            continue
        fields = line.split(",")
        if len(fields) != 4 or "\r" in line:
            problems.append(LineProblem(line=number, kind="COLUMN_COUNT"))
            continue
        if not fields[1]:
            problems.append(LineProblem(line=number, kind="SYMBOL_EMPTY"))
            continue
        research.append(
            ResearchRow(
                line=number,
                trade_date=trade_date,
                symbol=fields[1],
                long_text=fields[2],
                short_text=fields[3],
            )
        )
    return ParsedSource(
        encoding_ok=True,
        header_ok=True,
        research_rows=tuple(research),
        sealed_rows=tuple(sealed),
        research_problems=tuple(problems),
        sealed_problem_count=sealed_problems,
        unclassified_problem_count=unclassified,
        sealed_sha256=sealed_hash.hexdigest(),
    )
