"""補充の記録を読み戻すときの小さな検査補助（対応表と列であることの確かめ）。

D35 の PR 3-3 で、同じ本体と同じ文面のまま `refill.py` と `refill_manifest.py` に書かれていた
`_mapping`・`_sequence` をここに寄せた。両モジュールは import の別名で元の名前を残し、モジュールの
中の呼び出しはその名前のままにする（D35 の仮置き 13）。エラーの型（`MarketDataValueError`）と文面は
寄せる前と同じ。

文面や例外の型が違う同名の補助（`time_label_correction.py`・`application/quality_access_log.py`・
`adapters/mt5_csv_source.py` など）は寄せない（D35 §4.5 の PR 3-3）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from odyssey_fx.marketdata.domain.errors import MarketDataValueError

__all__ = ["mapping", "sequence"]


def mapping(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise MarketDataValueError(f"{label} must be a mapping, got {type(value).__name__}")
    return value


def sequence(value: object, label: str) -> Sequence[Any]:
    if not isinstance(value, (list, tuple)):
        raise MarketDataValueError(f"{label} must be a list, got {type(value).__name__}")
    return value
