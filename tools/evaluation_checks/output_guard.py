"""見分ける力の検査の結果の保存先と、本物の台帳・成果物に書かない守り（D31 §6.1、仮置き 17）。

- 既定の保存先:
  `<repo-root>/checks/evaluation_discrimination/<UTC の日時>_<設定のハッシュの先頭 8 文字>/`
  （版管理の外。`.gitignore` の `/checks/`。`runs/` と分ける。D31-5 = (a)）。
- 守り: 出力先が `<repo-root>/runs/experiments/`・`<repo-root>/research/`・`<repo-root>/data/` の下
  （それ自身を含む）なら拒否して止まる（受入テスト DC-8）。記号リンクと `..` は解決してから比べる。
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

# 道の判定の補助は `tools/evaluation_checks/paths.py` に寄せた（D35 の PR 3-3）。
# 元の名前を別名で残す。
from tools.evaluation_checks.paths import is_within as _is_within

__all__ = [
    "FORBIDDEN_OUTPUT_ROOTS",
    "OUTPUT_ROOT",
    "OutputLocationError",
    "check_output_dir",
    "default_output_dir",
]

#: 書いてはいけない保存先（リポジトリのルートディレクトリからの相対。本物の実験の
#: 成果物・台帳・データ）。
FORBIDDEN_OUTPUT_ROOTS: Final = (
    Path("runs") / "experiments",
    Path("research"),
    Path("data"),
)

#: 既定の保存先（リポジトリのルートディレクトリからの相対。D31-5 = (a)）。
OUTPUT_ROOT: Final = Path("checks") / "evaluation_discrimination"

_HASH_PATTERN: Final = re.compile(r"[0-9a-f]{8,64}")


class OutputLocationError(ValueError):
    """出力先が本物の台帳・成果物・データの保存先の下にある（D31 の仮置き 17）。"""


def check_output_dir(out: Path, repo_root: Path) -> Path:
    """出力先を解決し、本物の保存先の下なら `OutputLocationError` で止める。解決した道を返す。"""
    root = repo_root.resolve()
    resolved = (out if out.is_absolute() else root / out).resolve()
    for forbidden in FORBIDDEN_OUTPUT_ROOTS:
        target = (root / forbidden).resolve()
        if _is_within(resolved, target):
            raise OutputLocationError(
                f"出力先 {resolved} は {forbidden.as_posix()}/ の下にある。見分ける力の検査は本物の"
                "台帳・実験の成果物・データの保存先に書かない（D31 §6.1、仮置き 17）"
            )
    return resolved


def default_output_dir(repo_root: Path, *, config_hash: str, now: datetime) -> Path:
    """既定の保存先 `checks/evaluation_discrimination/<UTC の日時>_<ハッシュの先頭 8 文字>/`。"""
    if not _HASH_PATTERN.fullmatch(config_hash):
        raise ValueError("config_hash must be 8 to 64 lowercase hex characters")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be a tz-aware datetime")
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    # 相対の保存先を渡し、`check_output_dir` が解決したリポジトリのルートディレクトリに
    # 1 回だけつなぐ（相対の `repo_root` を 2 回つながない）。
    return check_output_dir(OUTPUT_ROOT / f"{stamp}_{config_hash[:8]}", repo_root)
