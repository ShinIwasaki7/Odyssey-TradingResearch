"""幅の表の封印の部分の系列を読み、最終検証の run のマスの値に集計する（D50 第6.3節。実装 PR 8）。

系列のファイル（通貨 × 区分 × 取引週）は取り込みのツール（`spread_sealed_intake`）が書いた物で、1
行が取引日 × 15 分の区分の、その日の幅の平均（補正つき・価格の単位・分数のまま）。ここでは、許可の
週のファイルだけを合わせて、マス（曜日の種類 × 区分）ごとに取引日の平均を取る（決定 P13。代表値と
桁の丸めは研究期間の表と同じ。第6.3.1節の B3・決定 D50-4）。**許可に入らない週の値は混ざらない**。

値・日付・行の番号・件数は、例外の文にも表示の文字列にも出さない（第6.3.1節の B4）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Final

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import decimal_from_int, kernel_context
from odyssey_fx.common.trading_slot import TradingSlot, kind_of
from odyssey_fx.marketdata.domain.errors import SealedSpreadStop
from odyssey_fx.marketdata.domain.spread_sealed import SERIES_COLUMNS

__all__ = ["TABLE_EXTRA_DIGITS", "cell_values", "series_rows"]

#: 表の値の桁: 価格の刻みより何桁細かくするか（研究期間の表のツール `tools/survey/spread_table.py`
#: の `VALUE_EXTRA_DIGITS` と同じ値。テストで照らす）。
TABLE_EXTRA_DIGITS: Final = 4

_ROW: Final = re.compile(r"(\d{4}-\d{2}-\d{2}),(\d{1,2}),(\d+)/([1-9]\d*)", re.ASCII)


def series_rows(data: bytes) -> dict[TradingSlot, Fraction]:
    """系列の 1 ファイルを読む（形が違えば `SealedSpreadStop`。場所も中身も書かない）。"""
    malformed = SealedSpreadStop("a series file of the sealed part is malformed")
    try:
        lines = data.decode("utf-8").split("\n")
        if lines[0] != ",".join(SERIES_COLUMNS) or lines[-1] != "":
            raise malformed
        rows: dict[TradingSlot, Fraction] = {}
        for line in lines[1:-1]:
            found = _ROW.fullmatch(line)
            if found is None:
                raise malformed
            slot = TradingSlot(date.fromisoformat(found[1]), int(found[2]))
            if slot in rows:
                raise malformed
            rows[slot] = Fraction(int(found[3]), int(found[4]))
    except (UnicodeDecodeError, ValueError, KernelValueError):
        raise malformed from None
    return rows


def cell_values(
    files: Iterable[Mapping[TradingSlot, Fraction]], *, kind_set: str, point: Decimal
) -> dict[tuple[str, int], Decimal]:
    """許可の週の系列から、マスごとの値（取引日の平均）を作る。"""
    days: dict[tuple[str, int], list[Fraction]] = {}
    seen: set[TradingSlot] = set()
    for rows in files:
        for slot, value in rows.items():
            kind = kind_of(kind_set, slot)
            if kind is None or slot in seen:
                raise SealedSpreadStop("the series files of the sealed part do not fit together")
            seen.add(slot)
            days.setdefault((kind, slot.slot), []).append(value)
    exponent = point.as_tuple().exponent
    if not isinstance(exponent, int):
        raise KernelValueError("cell_values.point must be a finite Decimal")
    digits = TABLE_EXTRA_DIGITS - exponent
    return {
        cell: _rounded(sum(values, Fraction(0)) / len(values), digits)
        for cell, values in days.items()
    }


def _rounded(value: Fraction, digits: int) -> Decimal:
    """小数 `digits` 桁に偶数丸めする（整数の計算。研究期間の表のツールと同じ）。

    `scaleb` は呼び出し元の Decimal の文脈の精度で丸め直すので、固定の文脈の中で行う（D02 §4.1）。
    """
    scaled = decimal_from_int(round(value * Fraction(10) ** digits))
    with localcontext(kernel_context()):
        return scaled.scaleb(-digits)
