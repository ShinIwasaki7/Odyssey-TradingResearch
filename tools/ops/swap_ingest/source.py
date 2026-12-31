"""人間が保存した CSV の読み分け（D29 §3.3 の検査 1）。

本体は封印の部分の取り込みの PR（PR 2b-1。D29 §3.9.4）で
`odyssey_fx.marketdata.domain.swap_source` へ移した。ツールは同じ関数を使う（D29-16 (a) と同じ形）。
ここはツールの中の import の名前を保つための置き換えだけで、ツールは封印の部分の値の列を持たない
（`parse_source` の既定 `sealed_values=False`）。
"""

from __future__ import annotations

from odyssey_fx.marketdata.domain.swap_source import (
    HEADER,
    SEALED_FROM,
    LineProblem,
    ParsedSource,
    ResearchRow,
    SealedRow,
    parse_source,
)

__all__ = [
    "HEADER",
    "SEALED_FROM",
    "LineProblem",
    "ParsedSource",
    "ResearchRow",
    "SealedRow",
    "parse_source",
]
