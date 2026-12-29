"""GitHub の応答の行から、Voyager Research Engine が読む物だけを選ぶ（D25 §4.7・
§6.4 の 2026-12-27 の注記）。

- コメントと issue は、リポジトリの持ち主が書いた物だけ。書いた人は、GitHub が 1 行ごとに付ける
  書き手の印（`author_association`）で見分ける。印の無い行と、ほかの値の行は読まない。
- PR と検査の実行は、このリポジトリのブランチの物だけ。リポジトリは、名前ではなく番号（`id`）で
  比べる。

外の世界に触れない関数だけを置く。`adapters.GhGitHub` とテストの偽の GitHub が同じ関数を使う。欄の
欠けた行は、`KeyError` などの例外のまま返す（ツールの失敗に直すのは `adapters` の読み口）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final

from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.ports import Comment

__all__ = ["comments_after", "own_pulls", "owner_comments", "owner_issues", "recent_own_runs"]

#: リポジトリの持ち主の印（GitHub の GraphQL の型 `CommentAuthorAssociation` の値）。
_OWNER: Final = "OWNER"
#: 再実行の相手を探す実行の数（ブランチの直近 5 本。D25 §6.4）。
_RECENT_RUNS: Final = 5


def owner_comments(rows: Iterable[Mapping[str, Any]]) -> tuple[Comment, ...]:
    """コメントの一覧（REST の応答）のうち、持ち主が書いた物（並びは応答のまま）。"""
    return tuple(
        Comment(str(row["id"]), str(row["body"] or ""), str(row["created_at"]))
        for row in rows
        if _by_owner(row)
    )


def owner_issues(rows: Iterable[Mapping[str, Any]], title: str) -> tuple[int, ...]:
    """issue の一覧（REST の応答）のうち、持ち主が作った、題が `title` と同じ issue の番号。同じ
    一覧に並ぶ PR（`pull_request` の欄がある行）は数えない。"""
    return tuple(
        int(row["number"])
        for row in rows
        if _by_owner(row) and "pull_request" not in row and row["title"] == title
    )


def own_pulls(rows: Iterable[Mapping[str, Any]], branch: str) -> tuple[int, ...]:
    """PR の一覧（REST の応答）のうち、このリポジトリのブランチ `branch` から main に向けた PR の
    番号。"""
    return tuple(
        int(row["number"])
        for row in rows
        if (row["head"]["ref"], row["base"]["ref"]) == (branch, "main")
        and _same_repository(row["head"]["repo"], row["base"]["repo"])
    )


def recent_own_runs(rows: Iterable[Mapping[str, Any]]) -> tuple[Mapping[str, Any], ...]:
    """検査の実行の一覧（REST の応答。新しい順）のうち、このリポジトリのブランチで実行した直近
    5 本。1 本も無ければ `ToolFailure`（実行し直す相手が無いのに「1 回やった」と数えない）。"""
    own = [row for row in rows if _same_repository(row["head_repository"], row["repository"])]
    if not own:
        raise ToolFailure("実行し直す検査の実行が見つからない")
    return tuple(own[:_RECENT_RUNS])


def comments_after(listed: Iterable[Comment], seen: str | None) -> tuple[Comment, ...]:
    """読んだ印 `seen` より後のコメント（書かれた順）。印が無ければ全部。

    GitHub のコメントの識別子は増えていく整数なので、印より大きい物を選ぶ（印のコメントが一覧に
    無くてもよい）。数字でない印・識別子は `ToolFailure`（黙って飛ばさない）。
    """
    floor = -1 if seen is None else _order(seen)
    later = [(order, one) for one in listed if (order := _order(one.identifier)) > floor]
    return tuple(one for _, one in sorted(later, key=lambda item: item[0]))


def _by_owner(row: Mapping[str, Any]) -> bool:
    return row.get("author_association") == _OWNER


def _same_repository(one: Mapping[str, Any] | None, other: Mapping[str, Any]) -> bool:
    """同じリポジトリか（消えたリポジトリは `None` で返るので、同じと読まない）。"""
    return one is not None and one["id"] == other["id"]


def _order(identifier: str) -> int:
    if not (identifier.isascii() and identifier.isdecimal()):
        raise ToolFailure(f"コメントの識別子が数字でない: {identifier!r}")
    return int(identifier)
