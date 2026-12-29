"""見分ける力の検査の道の判定の小さな補助（D35 の PR 3-3）。

同じ本体のまま `output_guard.py` と `reference.py` に書かれていた `_is_within` をここに寄せた。
両モジュールは `is_within as _is_within` の import の別名で元の名前を残す（D35 の仮置き 13）。
標準ライブラリしか import しない（このツールの他のモジュールを import しないので、循環を作らない）。
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["is_within"]


def is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents
