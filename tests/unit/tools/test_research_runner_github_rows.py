"""GitHub の応答の行から実行器が読む物を選ぶ関数（`github_rows`）と、それを使う本物の口
（`GhGitHub`）の試験。D25 §4.7・§6.4 の 2026-12-27 の注記。

`gh` の呼び出しはすべて偽物（`FakeGh`）。本物の GitHub には触れない。番号は人工の値。
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import adapters
from tools.ops.research_runner.adapters import GhGitHub
from tools.ops.research_runner.github_rows import (
    comments_after,
    own_pulls,
    owner_comments,
    owner_issues,
    recent_own_runs,
)
from tools.ops.research_runner.ports import Comment, PrState

#: 持ち主でない書き手の印（GitHub の `author_association` のほかの値と、形の違う値）。
NOT_OWNER = ["MEMBER", "COLLABORATOR", "CONTRIBUTOR", "FIRST_TIMER", "NONE", "owner", "", None]


def _comment(number: int, **fields: object) -> dict[str, Any]:
    return {"id": number, "body": "2", "created_at": "2026-12-27T00:00:00Z", **fields}


def _issue(number: int, title: str = "題", **fields: object) -> dict[str, Any]:
    return {"number": number, "title": title, **fields}


def _pull(number: int, head: object) -> dict[str, Any]:
    """PR の一覧の 1 行（`head` は枝のあるリポジトリ。1 がこのリポジトリ）。"""
    return {"number": number, "head": {"repo": head}, "base": {"repo": {"id": 1}}}


# --- 選び方（外に触れない関数） -------------------------------------------------------------------


def test_only_comments_marked_as_the_owners_are_kept_in_order() -> None:
    rows = [
        _comment(1, author_association="OWNER"),
        *(_comment(10 + at, author_association=mark) for at, mark in enumerate(NOT_OWNER)),
        _comment(30),  # 印の無い行
        _comment(31, author_association="OWNER", body=None),
    ]
    assert [(one.identifier, one.body) for one in owner_comments(rows)] == [("1", "2"), ("31", "")]


def test_only_issues_of_the_owner_with_the_same_title_are_counted() -> None:
    rows = [
        _issue(1, author_association="OWNER"),
        *(_issue(10 + at, author_association=mark) for at, mark in enumerate(NOT_OWNER)),
        _issue(30),  # 印の無い行
        _issue(31, "別の題", author_association="OWNER"),
        _issue(32, author_association="OWNER", pull_request={"url": "u"}),  # PR も一覧に並ぶ
        _issue(33, author_association="OWNER"),
    ]
    assert owner_issues(rows, "題") == (1, 33)


def test_only_pulls_from_a_branch_of_this_repository_are_kept() -> None:
    rows = [_pull(1, {"id": 2}), _pull(2, None), _pull(3, {"id": 1})]
    assert own_pulls(rows) == (3,)
    assert own_pulls([]) == ()


def test_the_latest_five_runs_are_counted_after_leaving_out_other_repositories() -> None:
    def run(number: int, head: object) -> dict[str, Any]:
        return {"id": number, "head_repository": head, "repository": {"id": 1}}

    others = [run(100, {"id": 2}), run(101, None)]
    own = [run(number, {"id": 1}) for number in range(1, 8)]
    rows = [*others * 3, own[0], *others, *own[1:]]
    assert [row["id"] for row in recent_own_runs(rows)] == [1, 2, 3, 4, 5]
    assert recent_own_runs(others) == ()


def _listed(*identifiers: str) -> tuple[Comment, ...]:
    return tuple(Comment(one, f"本文 {one}", "2026-12-27T00:00:00Z") for one in identifiers)


@pytest.mark.parametrize(
    ("listed", "seen", "expected"),
    [
        (("8", "9", "10"), None, ["8", "9", "10"]),
        (("8", "9", "10"), "9", ["10"]),  # 文字の並びでなく、数の大小で比べる
        (("8", "10"), "9", ["10"]),  # 印のコメントが一覧に無い
        (("8", "9"), "10", []),  # 印より前の物は二度読まない
        (("8", "9"), "9", []),
        (("10", "8", "9"), "8", ["9", "10"]),  # 書かれた順に返す
        ((), "9", []),
    ],
)
def test_the_comments_after_the_mark_are_chosen_by_number(
    listed: tuple[str, ...], seen: str | None, expected: list[str]
) -> None:
    assert [one.identifier for one in comments_after(_listed(*listed), seen)] == expected


@pytest.mark.parametrize("seen", ["", "c12", "-1", "1.5", "１２"])
def test_a_mark_that_is_not_a_number_is_a_tool_failure(seen: str) -> None:
    with pytest.raises(ToolFailure, match="数字でない"):
        comments_after(_listed("8"), seen)
    with pytest.raises(ToolFailure, match="数字でない"):
        comments_after((), seen)  # 一覧が空でも黙って飛ばさない


def test_a_comment_identifier_that_is_not_a_number_is_a_tool_failure() -> None:
    with pytest.raises(ToolFailure, match="数字でない"):
        comments_after(_listed("8", "r9"), "7")


# --- 本物の口（`gh` は偽物） ----------------------------------------------------------------------


@dataclass
class FakeGh:
    """`gh` の偽物。`answers` は引数の頭 → 応答（失敗は標準エラーの文を持つ `ToolFailure`）。"""

    answers: dict[tuple[str, ...], object]
    calls: list[tuple[str, ...]] = field(default_factory=list)

    def run(self, args: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        assert args[0] == "gh"
        call = tuple(args[1:])
        self.calls.append(call)
        answer = next(self.answers[key] for key in self.answers if call[: len(key)] == key)
        if isinstance(answer, ToolFailure):
            return subprocess.CompletedProcess(args, 1, b"", str(answer).encode())
        out = answer if isinstance(answer, str) else json.dumps(answer)
        return subprocess.CompletedProcess(args, 0, out.encode(), b"")


PULLS = ("api", "repos/{owner}/{repo}/pulls?head={owner}:runner/x&base=main&state=open")
ISSUES = ("api", "--paginate", "--slurp", "repos/{owner}/{repo}/issues?state=open&per_page=100")
CREATED = "https://github.com/o/r/pull/77\n"


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    made = FakeGh({})
    monkeypatch.setattr(adapters, "_run", made.run)
    return made


def test_only_the_owners_comments_are_read(gh: FakeGh, tmp_path: Path) -> None:
    gh.answers[("api", "--paginate", "repos/{owner}/{repo}/issues/12/comments")] = [
        _comment(7, author_association="NONE"),
        _comment(8),
        _comment(9, author_association="OWNER", body="1"),
    ]
    assert [(one.identifier, one.body) for one in GhGitHub(tmp_path).comments(12)] == [("9", "1")]


def test_the_owners_issue_is_found_on_any_page(gh: FakeGh, tmp_path: Path) -> None:
    others = [_issue(number, author_association="NONE") for number in range(1, 101)]
    gh.answers[ISSUES] = [others, [_issue(200, author_association="OWNER")]]
    assert GhGitHub(tmp_path).open_issues("題") == (200,)
    gh.answers[ISSUES] = [others]
    assert GhGitHub(tmp_path).open_issues("題") == ()
    assert set(gh.calls) == {ISSUES}


def _create_pr(github: GhGitHub) -> int:
    return github.create_pr(branch="runner/x", title="題", body="本文")


def test_an_open_pr_of_the_same_branch_is_used_again(gh: FakeGh, tmp_path: Path) -> None:
    gh.answers[PULLS] = [_pull(4, {"id": 2}), _pull(5, {"id": 1})]
    assert _create_pr(GhGitHub(tmp_path)) == 5
    assert gh.calls == [PULLS]


@pytest.mark.parametrize("head", [{"id": 2}, None], ids=["ほかのリポジトリ", "消えたリポジトリ"])
def test_a_pr_from_another_repository_is_not_used(gh: FakeGh, tmp_path: Path, head: object) -> None:
    gh.answers |= {PULLS: [_pull(4, head)], ("pr", "create"): CREATED}
    assert _create_pr(GhGitHub(tmp_path)) == 77
    assert [call[:2] for call in gh.calls] == [PULLS, ("pr", "create")]


@pytest.mark.parametrize("state", ["OPEN", "CLOSED", "MERGED"])
def test_a_known_pr_from_another_repository_is_a_tool_failure(
    gh: FakeGh, tmp_path: Path, state: str
) -> None:
    view = {"state": state, "headRefName": "runner/x"}
    for wrong in ({"isCrossRepository": True}, {"isCrossRepository": None}, {}):
        gh.answers[("pr", "view")] = {**view, **wrong}
        with pytest.raises(ToolFailure, match="PR #5 は、このリポジトリの枝の PR ではない"):
            GhGitHub(tmp_path).pr_status(5)
    gh.answers[("pr", "view")] = {**view, "isCrossRepository": False}
    assert GhGitHub(tmp_path).pr_status(5).state is PrState(state)


def _create_issue(github: GhGitHub) -> int:
    return github.create_issue(title="題", body="本文", label="runner-stop")


def test_an_issue_is_locked_right_after_it_is_made(
    gh: FakeGh, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gh.answers = {
        ("issue", "create"): "https://github.com/o/r/issues/31\n",
        ("issue", "lock", "31"): "",
    }
    assert _create_issue(GhGitHub(tmp_path)) == 31
    assert [call[:3] for call in gh.calls] == [
        ("issue", "create", "--title"),
        ("issue", "lock", "31"),
    ]
    assert capsys.readouterr().err == ""


def test_a_failed_lock_keeps_the_issue_number_and_is_written_to_the_log(
    gh: FakeGh, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gh.answers = {
        ("issue", "create"): "https://github.com/o/r/issues/31\n",
        ("issue", "lock"): ToolFailure("HTTP 502: Bad Gateway"),
    }
    assert _create_issue(GhGitHub(tmp_path)) == 31
    assert capsys.readouterr().err == "issue #31 に鍵をかけられない: HTTP 502: Bad Gateway\n"
    assert sum(call[:2] == ("issue", "lock") for call in gh.calls) == 1


def test_nothing_is_locked_when_the_issue_was_not_made(gh: FakeGh, tmp_path: Path) -> None:
    gh.answers = {("issue", "create"): ToolFailure("HTTP 502: Bad Gateway")}
    with pytest.raises(ToolFailure, match="gh issue create"):
        _create_issue(GhGitHub(tmp_path))
    assert {call[:2] for call in gh.calls} == {("issue", "create")}
