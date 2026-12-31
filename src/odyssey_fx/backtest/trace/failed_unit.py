"""確定単位の検査が落ちた run に残す、直前の整合状態と失敗診断（D06 §4.4）。

確定単位は「検査 → 新しい台帳の組み立て → 参照の差し替え」で、途中で検査に落ちたら差し替えない。
落ちるのは不変条件の違反（`KernelValueError`）、つまりプログラムの誤りか想定外の値なので、run は
**例外で終わる**（run の結末 `RunStatus` を付けず、結果・run manifest・判断履歴を書かない）。ここの
記録は、その原因を後から追うための物で、評価の入力ではない。
"""

from __future__ import annotations

import traceback
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

from odyssey_fx.backtest.domain.account import AccountLedger
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import PositionId, RunId
from odyssey_fx.common.money import Money
from odyssey_fx.common.reason import Reason
from odyssey_fx.common.refs import CodeDigest, ConfigDigest, EnvDigest, LockDigest
from odyssey_fx.common.time import Interval, ProcessingPoint

__all__ = ["CommitUnit", "FailedCommitUnit", "FailedRunDiagnostics"]


class CommitUnit(Enum):
    """確定単位の種類（D06 §4.4 の表と、§8.3 の保護水準の差し替え）。"""

    ENTRY_ACCEPTANCE = "ENTRY_ACCEPTANCE"
    CLOSE_ACCEPTANCE = "CLOSE_ACCEPTANCE"
    ENTRY_FILL = "ENTRY_FILL"
    CLOSE_FILL = "CLOSE_FILL"
    IMMEDIATE_CLOSE = "IMMEDIATE_CLOSE"
    ORDER_TERMINATION = "ORDER_TERMINATION"
    PROTECTION_UPDATE = "PROTECTION_UPDATE"


@dataclass(frozen=True, slots=True)
class FailedCommitUnit:
    """検査に落ちた確定単位と、その直前の状態（エンジンが残す）。

    - `at`: その単位を始めた処理点。
    - `error`: 送出された例外そのもの（呼び出し側へもそのまま届く）。
    - `ledger`: 差し替えの前の台帳。1つ前の確定単位までが入っている。
    - `last_equity`・`last_snapshot_at`: 最後に時価評価した資産と、その処理点。
    - `swap_accrued`: 開いている建玉のスワップの付与の累計（台帳の `balance` に入っていない分）。
    - `run_failure`: データの不整合による run の失敗（D06 §10.4）の後始末の途中で落ちたときの、
      元の失敗の理由。
    """

    unit: CommitUnit
    at: ProcessingPoint
    error: KernelValueError
    ledger: AccountLedger
    last_equity: Money
    last_snapshot_at: ProcessingPoint | None
    swap_accrued: Mapping[PositionId, Money]
    run_failure: Reason | None

    def error_frames(self) -> tuple[str, ...]:
        """例外が通った場所（`モジュール.関数:行`。外側から）。ファイルの絶対パスは入れない。"""
        return tuple(
            f"{frame.f_globals.get('__name__', '?')}.{frame.f_code.co_name}:{line}"
            for frame, line in traceback.walk_tb(self.error.__traceback__)
        )


@dataclass(frozen=True, slots=True)
class FailedRunDiagnostics:
    """保存する失敗診断: どの run か（D06 §9.3 の識別の群）と、落ちた確定単位。

    `details` は値の入りうる物（処理点・例外の文・台帳・元の失敗の理由）の全部。封印の期間を読まない
    と言える run だけが持ち、言えない run（最終検証など）では `None`（D06 §4.4 の 2027-01-01 の
    注記 9）。書き手は `details` の外の項目だけを、どの run でも書く。
    """

    run_id: RunId
    config_digest: ConfigDigest
    code_digest: CodeDigest
    lock_digest: LockDigest
    env_digest: EnvDigest
    git_commit: str
    git_dirty: bool
    unit: CommitUnit
    error_type: str
    error_frames: tuple[str, ...]
    run_interval: Interval | None
    details: FailedCommitUnit | None

    def __post_init__(self) -> None:
        if (self.run_interval is None) != (self.details is None):
            raise KernelValueError("FailedRunDiagnostics withholds run_interval with the details")
