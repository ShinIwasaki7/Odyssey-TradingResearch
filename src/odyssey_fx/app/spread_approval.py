"""幅の表の後継の版の承認（D50 の実装 PR 7 の確認ページ 3 回目の答え 4 = A）。

人間の承認の発言の後に 1 回だけ実行する。封印の部分を足した後継の版（`app.spread_sealed` が書いた未
承認の版）について、ファイルが記録のとおりにそろっているかを確かめ、通ったときだけ manifest の承認
の欄を書く。最後に効かせるのは、その manifest を載せた PR の人間の merge（形はスワップの値の版の承
認と同じ。D29 第3.9.5節）。

作った道具の版が今の道具の版と違う後継の版は承認しない。

系列のファイルは有無とハッシュだけを照らし、**中身を解釈しない・表示しない**。合わないときも、どの
通貨のどの週かは出さない（ADR-0037 第9項の 2026-12-24 の注記）。承認の後に壊れた分は、読む側（PR
8）でも確かめる。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from odyssey_fx.app._clock import now_utc
from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.spread_sealed import SPREAD_SEALED_TOOL
from odyssey_fx.common.time import UtcTime
from odyssey_fx.marketdata.adapters.spread_table_store import approve_successor
from odyssey_fx.marketdata.domain.errors import SealedSpreadStop

__all__ = ["SpreadApprovalRefused", "SpreadApproved", "approve_sealed_spread"]


class SpreadApprovalRefused(ConfigError):
    """後継の版を承認しない（確かめに外れた。何も書かない）。"""


@dataclass(frozen=True, slots=True)
class SpreadApproved:
    """承認の欄を書いた後継の版（識別子は変わらない）。"""

    version_id: str
    by: str
    manifest: Path


def approve_sealed_spread(
    *,
    repo_root: Path,
    version: str,
    by: str,
    comment: str | None = None,
    now: Callable[[], UtcTime] = now_utc,
) -> SpreadApproved:
    """後継の版のファイルを確かめ、通ったときだけ承認の欄を書く。"""
    if not by.strip():
        raise SpreadApprovalRefused("--by（承認した人の名前）が空")
    tables_root = Path(repo_root) / "data" / "spread_tables"
    approval = {"by": by.strip(), "at_utc": str(now()), "comment": comment}
    try:
        manifest = approve_successor(
            tables_root,
            version,
            approval,
            tool=(SPREAD_SEALED_TOOL.name, SPREAD_SEALED_TOOL.version),
        )
    except SealedSpreadStop as stopped:
        raise SpreadApprovalRefused(f"承認しない（何も書いていない）: {stopped}") from None
    return SpreadApproved(version_id=version, by=by.strip(), manifest=manifest)
