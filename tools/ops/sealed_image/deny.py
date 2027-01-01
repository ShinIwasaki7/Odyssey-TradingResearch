"""イメージに入れる物が、Claude に読ませない設定（`.claude/settings.json`）で断られているかの検査。

入れる物の決め方（`places`）と設定の断りは別々に書くので、食い違いを `list` で知らせる
（D71 第7.3節の 78）。見るのは `Read(//…)` の形の行だけ。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Final

from tools.ops.sealed_image.places import SealedImageError

__all__ = ["DenyRules", "load_deny_rules"]

#: `**` はフォルダをまたぎ、`*` はまたがない。
_MARKS: Final = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}


class DenyRules:
    """絶対パスで書いた、読むのを断る行の集まり。"""

    def __init__(self, rules: Iterable[str]) -> None:
        self._patterns = [
            re.compile(
                "".join(
                    _MARKS.get(part, re.escape(part))
                    for part in re.split(r"(\*\*/|\*\*|\*)", rule.removeprefix("Read(/")[:-1])
                )
            )
            for rule in rules
            if rule.startswith("Read(//") and rule.endswith(")")
        ]

    def covers(self, path: Path) -> bool:
        """`path` を読むのが断られるか。"""
        return any(pattern.fullmatch(str(path)) for pattern in self._patterns)


def load_deny_rules(repo: Path) -> DenyRules:
    """リポジトリの設定の断りの行（読めなければ止める）。"""
    path = repo / ".claude" / "settings.json"
    try:
        rules = json.loads(path.read_text(encoding="utf-8"))["permissions"]["deny"]
        return DenyRules(str(rule) for rule in rules)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SealedImageError(
            f"Claude に読ませない設定を読めない（{type(error).__name__}）: {path}"
        ) from error
