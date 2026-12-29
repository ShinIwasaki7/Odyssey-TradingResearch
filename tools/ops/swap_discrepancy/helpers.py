"""スワップのツールのハッシュと時刻の小さな補助（D35 の PR 3-4。調べ直しの決定 D-2）。

同じ本体のまま `swap_ingest/stages.py`・`swap_ingest/early_r.py`・`swap_discrepancy/stages.py` に
書かれていた `_sha256`（3 つ）と `_utc_text`（2 つ）をここに寄せた。3 つのモジュールは
`sha256_hex as _sha256`・`utc_text as _utc_text` の import の別名で元の名前を残す
（D35 の仮置き 19）。
標準ライブラリしか import しない（ツールの他のモジュールを import しないので、循環を作らない）。
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

__all__ = ["sha256_hex", "utc_text"]


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def utc_text(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")
