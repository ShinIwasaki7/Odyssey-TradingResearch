"""イメージに入れる物が、Claude に読ませない設定（`.claude/settings.json`）で断られているかの検査。

入れる物の決め方（`places`）と設定の断りは別々に書くので、食い違いを `list` で知らせる
（D71 第7.4節の 78）。見るのは `Read(//…)` の形の行だけ。

手元の設定と、main に入っている設定の両方を見る（第7.4節の 100）。手元だけの行は、ほかの
チェックアウトや worktree から始めた Claude の作業には効かない。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Final

from odyssey_fx.app.holdout_access_log import GitHoldoutAccessLog
from odyssey_fx.evaluation.application.ports import HoldoutAccessLogStop
from tools.ops.sealed_image.places import SealedImageError

__all__ = [
    "SETTINGS_PATH",
    "DenyRules",
    "load_deny_rules",
    "parse_deny_rules",
    "settings_at_main",
]

#: 設定の保存先（リポジトリのルートディレクトリからの相対パス）。
SETTINGS_PATH: Final = Path(".claude") / "settings.json"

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


def parse_deny_rules(data: bytes, where: str) -> DenyRules:
    """設定の中身から、断りの行を読む（読めなければ止める）。"""
    try:
        return DenyRules(str(rule) for rule in json.loads(data)["permissions"]["deny"])
    except (ValueError, KeyError, TypeError) as error:
        raise SealedImageError(
            f"Claude に読ませない設定を読めない（{type(error).__name__}）: {where}"
        ) from error


def load_deny_rules(repo: Path) -> DenyRules:
    """手元の設定の断りの行（読めなければ止める）。"""
    path = repo / SETTINGS_PATH
    try:
        data = path.read_bytes()
    except OSError as error:
        raise SealedImageError(
            f"Claude に読ませない設定を読めない（{type(error).__name__}）: {path}"
        ) from error
    return parse_deny_rules(data, str(path))


def settings_at_main(repo: Path) -> bytes:
    """main（origin の既定ブランチ）に入っている設定の中身。

    イメージの開く場所の設定を main と比べるとき（D71 第7.4節の 72）と同じ部品で、取得してから読む。
    取得か読み取りに失敗したら止める。書くのは `.git` の中（取得した参照）だけ。
    """
    try:
        main = GitHoldoutAccessLog(repo, repo / "data" / "snapshots")
        main.fetch_origin()
        data = main.read_at_origin(SETTINGS_PATH.as_posix())
    except HoldoutAccessLogStop as stop:
        raise SealedImageError(
            f"main の Claude に読ませない設定を読めない: {stop.detail}"
        ) from stop
    if data is None:
        raise SealedImageError(f"main に Claude に読ませない設定が無い: {SETTINGS_PATH}")
    return data
