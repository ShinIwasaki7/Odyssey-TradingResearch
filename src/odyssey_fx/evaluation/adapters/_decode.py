"""`evaluation` の保存物を読み戻すときの小さな検査補助（JSON の値の型とキーの集合）。

D35 の PR 3-3 で、同じ本体のまま `fs_store.py`（`_keys`・`_int_of`・`_str_of`・`_list_of`）と
`review_store.py`（`_keys`・`_int`・`_str`・`_list`）に書かれていた 4 組をここに寄せた。
各モジュールは import の別名で元の名前を残し、モジュールの中の呼び出しはその名前のままに
する（D35 の仮置き 13）。エラーの型（`KernelValueError`）と文面は寄せる前と同じ。

緩い読み（`_of`）と厳しい読み（`_c`）の関数の対は寄せない（D35 §6。読み戻しの許容範囲が違う）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from odyssey_fx.common.errors import KernelValueError

__all__ = ["int_of", "keys", "list_of", "str_of"]


def keys(payload: object, names: Sequence[str], label: str) -> Mapping[str, Any]:
    """キーの集合がちょうど `names` の JSON オブジェクトであることを確かめる。"""
    if not isinstance(payload, Mapping):
        raise KernelValueError(f"{label} must be a JSON object")
    if set(payload) != set(names):
        raise KernelValueError(
            f"{label} must have exactly the keys {sorted(names)}, got {sorted(payload)}"
        )
    return payload


def int_of(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise KernelValueError(f"{label} must be an int, got {value!r}")
    return value


def str_of(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise KernelValueError(f"{label} must be a str, got {value!r}")
    return value


def list_of(value: object, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise KernelValueError(f"{label} must be a JSON array")
    return value
