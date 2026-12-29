"""足のファイル（partition の Parquet）を、決まった壊れ方で壊す（D67 第3.1節の表）。

人工の snapshot の写しだけに使う。manifest は変えないので、`missing` のほかの壊れ方はどれも、
ファイルはあるのに「承認したときの中身ではない」状態になる。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Final

import polars as pl

__all__ = ["DAMAGES", "damage", "replace_cell"]


def replace_cell(frame: pl.DataFrame, row: int, column: str, value: str | None) -> pl.DataFrame:
    """1 つの升だけを書き換えた表。"""
    values = frame.get_column(column).to_list()
    values[row] = value
    return frame.with_columns(pl.Series(column, values, dtype=pl.String))


def _flipped(frame: pl.DataFrame) -> pl.DataFrame:
    mark = frame.get_column("negative_spread").to_list()[5]
    return replace_cell(frame, 5, "negative_spread", "false" if mark == "true" else "true")


def _repriced(frame: pl.DataFrame) -> pl.DataFrame:
    # 高値を大きくするだけなので、足としては成り立つ。
    high = frame.get_column("high").to_list()[5]
    return replace_cell(frame, 5, "high", str(int(float(high)) + 5))


_EDITS: Final[Mapping[str, Callable[[pl.DataFrame], pl.DataFrame]]] = MappingProxyType(
    {
        "a column is missing": lambda frame: frame.drop("close"),
        "an old form without the mark": lambda frame: frame.drop("negative_spread"),
        "a flipped mark": _flipped,
        "a row is missing": lambda frame: pl.concat([frame.head(5), frame.tail(-6)]),
        "a row is repeated": lambda frame: pl.concat([frame, frame.tail(1)]),
        "another price": _repriced,
        "an impossible bar": lambda frame: replace_cell(frame, 5, "low", "999"),
        "an empty cell": lambda frame: replace_cell(frame, 5, "volume", None),
    }
)

#: 壊れ方の名前（`missing` = ファイルが無い、`truncated` = 途中で切れている）。
DAMAGES: Final = ("missing", "truncated", *_EDITS)


def damage(path: Path, kind: str) -> None:
    """`path` の足のファイルを `kind` の壊れ方で壊す。"""
    if kind == "missing":
        path.unlink()
    elif kind == "truncated":
        data = path.read_bytes()
        path.write_bytes(data[: len(data) // 2])
    else:
        _EDITS[kind](pl.read_parquet(path)).write_parquet(path)
