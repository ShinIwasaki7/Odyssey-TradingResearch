"""GitHub の読みと、PR のコメントの書き込み（`gh` を呼ぶのは、このツールではここだけ）。

読めない物・形の違う物・途中で切れた物は `Unreadable` にする。空や既定の値で埋めない。
main の実行の一覧は、Voyager Research Engine の読み（D33 第14.5節）をそのまま使う。
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Protocol

from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.merge_check.records import Comment
from tools.ops.research_runner.adapters import GhGitHub
from tools.ops.research_runner.ports import MainRun

__all__ = ["GhClient", "GitHub", "Pull", "Unreadable"]

#: `gh` の 1 回の待ちの上限（秒）。
_TIMEOUT: Final = 120
_COMMIT: Final = re.compile(r"[0-9a-f]{40}")
_STATES: Final = frozenset({"OPEN", "CLOSED", "MERGED"})
_MERGEABLE: Final = frozenset({"MERGEABLE", "CONFLICTING", "UNKNOWN"})
_PULL_FIELDS: Final = (
    "state,isDraft,headRefOid,headRefName,baseRefName,body,mergeable,changedFiles,labels,"
    "statusCheckRollup"
)


class Unreadable(RuntimeError):
    """GitHub から読めない（`gh` の失敗・形の違い・途中で切れた一覧）。"""


@dataclass(frozen=True, slots=True)
class Pull:
    """PR の今の様子（1 回の読み）。"""

    state: str
    draft: bool
    head: str
    branch: str
    base: str
    body: str
    #: main とぶつかっているかの GitHub の答え（`MERGEABLE`・`CONFLICTING`・`UNKNOWN`）。
    mergeable: str
    changed_files: int
    labels: frozenset[str]
    #: いまの head の検査の一覧（`statusCheckRollup`）。
    checks: tuple[Mapping[str, Any], ...]


class GitHub(Protocol):
    """検査に要る読みと、記録の書き込み。merge の口は持たない。"""

    def login(self) -> str:
        """`gh` で認証している本人の名前。"""
        ...

    def pull(self, number: int) -> Pull: ...

    def comments(self, number: int) -> tuple[Comment, ...]:
        """PR のコメントの全部。"""
        ...

    def paths(self, number: int) -> tuple[str, ...]:
        """PR が変えたファイルのパスの全部（名前を変えたファイルは、前の名前も）。"""
        ...

    def commits(self, number: int) -> tuple[str, ...]:
        """PR のコミットの全部。"""
        ...

    def main_head(self) -> str: ...

    def main_runs(self) -> tuple[MainRun, ...]:
        """main への push で起きた `ci.yml` の実行（Voyager Research Engine と同じ読み）。"""
        ...

    def job_log(self, job: int) -> str:
        """CI のジョブ 1 つのログ。"""
        ...

    def post_comment(self, number: int, body: str) -> str:
        """PR にコメントを書き、URL を返す。"""
        ...


def _time(value: object) -> datetime:
    return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def _commit(value: object) -> str:
    if not isinstance(value, str) or _COMMIT.fullmatch(value) is None:
        raise ValueError(f"コミットの形でない: {value!r}")
    return value


def _known(value: object, allowed: frozenset[str], what: str) -> str:
    if value not in allowed:
        raise ValueError(f"知らない{what}: {value!r}")
    return str(value)


@dataclass(frozen=True, slots=True)
class GhClient:
    """`gh` の実物。リポジトリは `root`（worktree）の origin。"""

    root: Path

    def _gh(self, *args: str, stdin: str | None = None) -> str:
        what = f"gh {' '.join(args[:3])}"
        try:
            completed = subprocess.run(  # noqa: S603 - 固定の部分命令と、数か、ツールの作った文
                ["gh", *args],  # noqa: S607
                cwd=self.root,
                input=stdin,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Unreadable(f"{what} を実行できない: {exc}") from exc
        if completed.returncode != 0:
            raise Unreadable(f"{what} が失敗した: {completed.stderr.strip()}")
        return completed.stdout

    def _json(self, *args: str) -> Any:
        out = self._gh(*args)
        try:
            return json.loads(out)
        except ValueError as exc:
            raise Unreadable(f"gh {' '.join(args[:3])} の応答を読めない") from exc

    def _pages(self, path: str, expected: int) -> list[Mapping[str, Any]]:
        """ページに分かれた一覧の全部。GitHub の数えた件数と合わなければ読めない（取りこぼし）。"""
        pages = self._json("api", "--paginate", "--slurp", f"{path}?per_page=100")
        items: list[Mapping[str, Any]] = []
        for page in pages if isinstance(pages, list) else [None]:
            if not isinstance(page, list) or not all(isinstance(item, dict) for item in page):
                raise Unreadable(f"{path} の応答の形が違う")
            items.extend(page)
        if len(items) != expected:
            raise Unreadable(f"{path} の件数が合わない（読めた {len(items)}・全部 {expected}）")
        return items

    def login(self) -> str:
        name = self._gh("api", "user", "--jq", ".login").strip()
        if not name:
            raise Unreadable("gh で認証している本人の名前を読めない")
        return name

    def pull(self, number: int) -> Pull:
        data = self._json("pr", "view", str(number), "--json", _PULL_FIELDS)
        try:
            checks = data["statusCheckRollup"] or []
            if not all(isinstance(item, dict) for item in checks):
                raise ValueError("検査の一覧の形が違う")
            return Pull(
                state=_known(data["state"], _STATES, "PR の状態"),
                draft=bool(data["isDraft"]),
                head=_commit(data["headRefOid"]),
                branch=str(data["headRefName"]),
                base=str(data["baseRefName"]),
                body=str(data["body"] or ""),
                mergeable=_known(data["mergeable"], _MERGEABLE, "ぶつかりの答え"),
                changed_files=int(data["changedFiles"]),
                labels=frozenset(str(label["name"]) for label in data["labels"]),
                checks=tuple(checks),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise Unreadable(f"PR の応答の形が違う: {type(exc).__name__}: {exc}") from exc

    def _count(self, number: int, field: str) -> int:
        data = self._json("api", f"repos/{{owner}}/{{repo}}/pulls/{number}")
        try:
            return int(data[field])
        except (KeyError, TypeError, ValueError) as exc:
            raise Unreadable(f"PR の {field} の数を読めない") from exc

    def comments(self, number: int) -> tuple[Comment, ...]:
        path = f"repos/{{owner}}/{{repo}}/issues/{number}/comments"
        try:
            return tuple(
                Comment(
                    identifier=int(item["id"]),
                    # 消えた人のコメントでは `user` が空になる。
                    author=str(item["user"]["login"]) if item["user"] else "",
                    body=str(item["body"] or ""),
                    created_at=_time(item["created_at"]),
                    updated_at=_time(item["updated_at"]),
                )
                for item in self._pages(path, self._count(number, "comments"))
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise Unreadable(f"コメントの形が違う: {type(exc).__name__}: {exc}") from exc

    def paths(self, number: int) -> tuple[str, ...]:
        path = f"repos/{{owner}}/{{repo}}/pulls/{number}/files"
        items = self._pages(path, self._count(number, "changed_files"))
        try:
            now = {str(item["filename"]) for item in items}
        except KeyError as exc:
            raise Unreadable("変えたファイルの一覧の形が違う") from exc
        before = {str(item["previous_filename"]) for item in items if "previous_filename" in item}
        return tuple(sorted(now | before))

    def commits(self, number: int) -> tuple[str, ...]:
        path = f"repos/{{owner}}/{{repo}}/pulls/{number}/commits"
        try:
            items = self._pages(path, self._count(number, "commits"))
            return tuple(_commit(item["sha"]) for item in items)
        except (KeyError, ValueError) as exc:
            raise Unreadable(f"コミットの一覧の形が違う: {exc}") from exc

    def main_head(self) -> str:
        data = self._json("api", "repos/{owner}/{repo}/git/ref/heads/main")
        try:
            return _commit(data["object"]["sha"])
        except (KeyError, TypeError, ValueError) as exc:
            raise Unreadable(f"main の先頭を読めない: {exc}") from exc

    def main_runs(self) -> tuple[MainRun, ...]:
        try:
            return GhGitHub(self.root).main_runs()
        except ToolFailure as exc:
            raise Unreadable(str(exc)) from exc

    def job_log(self, job: int) -> str:
        return self._gh("api", f"repos/{{owner}}/{{repo}}/actions/jobs/{job}/logs")

    def post_comment(self, number: int, body: str) -> str:
        return self._gh("pr", "comment", str(number), "--body-file", "-", stdin=body).strip()


def same_input(first: Pull, second: Pull) -> bool:
    """2 回の読みの間に PR が変わっていないか（検査の進みとぶつかりの答えは、変わってよい）。"""

    def key(pull: Pull) -> Sequence[object]:
        return (
            pull.state,
            pull.draft,
            pull.head,
            pull.branch,
            pull.base,
            pull.body,
            pull.changed_files,
            pull.labels,
        )

    return key(first) == key(second)
