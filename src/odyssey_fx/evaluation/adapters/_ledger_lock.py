"""`evaluation` の台帳の追記に使うロックの中身（試行台帳と審査台帳で共有）。

D35 の PR 3-3（決定 3）で、同じ本体のまま `fs_store.py` と `review_store.py` に書かれていた
`_lock_text` をここに寄せた。両モジュールは import の別名で元の名前を残し、ロックを作る手順と順序
（どこで作り、どこで消すか）は各モジュールに残す（D35 の仮置き 13）。

決定 3 のとおり、この補助は `evaluation` のパッケージの中だけで共有する。市場データの側
（`marketdata/adapters/quality_access_log_store.py`）は本体が同じでも別に持つ（依存の向きの規則で
`evaluation.adapters` と `marketdata.adapters` は互いに import しない。共通部品にも置かない）。
"""

from __future__ import annotations

import json
import os
import socket
from datetime import UTC, datetime

__all__ = ["lock_text"]


def lock_text() -> str:
    """ロックの中身（人間が読むためのもの。ツールはこれを見て判断しない。D09 §10.12.1 の W1）。"""
    return (
        json.dumps(
            {
                "created_at": datetime.now(UTC).isoformat(),
                "host": socket.gethostname(),
                "pid": os.getpid(),
            },
            ensure_ascii=False,
        )
        + "\n"
    )
