"""`app` の中で実時計と乱数から値を取る小さな補助（現在時刻と乱数の識別子）。

D35 の PR 3-2 で、同じ本体のまま複数のモジュールに書かれていた `_now`（4 つ）と `_new_id`（3 つ）を
ここに寄せた。各モジュールは `now_utc as _now`・`new_id as _new_id` の import の別名で元の名前を
残し、モジュールの中の呼び出しと引数の既定値はその名前のままにする（D35 の仮置き 13）。

公開の `composition.now_utc` は本体が同じでも動かさない（説明文が D03 §3.7 の設計の理由を
持つため）。
domain と application は乱数と実時計を読まない（D01 §2.2 規則2）ので、ここは `app` の中に置く。
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime

from odyssey_fx.common.time import UtcTime

__all__ = ["new_id", "now_utc"]


def now_utc() -> UtcTime:
    return UtcTime(datetime.now(UTC))


def new_id() -> str:
    return secrets.token_hex(16)
