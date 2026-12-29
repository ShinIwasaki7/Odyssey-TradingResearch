"""GitHub の応答の行から Voyager Research Engine が読む物を選ぶ関数（`github_rows`）と
、それを使う本物の口
（`GhGitHub`）のテスト。D25 §4.7・§6.4 の 2026-12-27 の注記。

`gh` の呼び出しはすべて偽物（`FakeGh`）。本物の GitHub には触れない。番号は人工の値。
"""

from __future__ import annotations

import copy
import json
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import reduce
from operator import getitem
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


def _pull(
    number: int, head: object, *, branch: str = "runner/x", target: str = "main"
) -> dict[str, Any]:
    """PR の一覧の 1 行（`head` はブランチのあるリポジトリ。1 がこのリポジトリ）。"""
    return {
        "number": number,
        "head": {"ref": branch, "repo": head},
        "base": {"ref": target, "repo": {"id": 1}},
    }


def _run(number: int, head: object) -> dict[str, Any]:
    """落ちた検査の実行の一覧の 1 行（`head` はブランチのあるリポジトリ。1 がこのリポジトリ）。"""
    here = {"id": 1}
    return {"id": number, "conclusion": "failure", "head_repository": head, "repository": here}


#: 使わない PR の行（どれも番号は 4）。
OTHER_PULLS = {
    "ほかのリポジトリ": _pull(4, {"id": 2}),
    "消えたリポジトリ": _pull(4, None),
    "別の枝": _pull(4, {"id": 1}, branch="runner/y"),
    "main 以外に向けた PR": _pull(4, {"id": 1}, target="develop"),
}
#: このリポジトリのブランチの実行が 1 本も無い一覧。
NO_OWN_RUNS = {
    "空の一覧": [],
    "ほかのリポジトリの行だけ": [_run(100, {"id": 2}), _run(101, None)],
}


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


def test_only_pulls_from_the_branch_of_this_repository_to_main_are_kept() -> None:
    rows = [*OTHER_PULLS.values(), _pull(5, {"id": 1})]
    assert own_pulls(rows, "runner/x") == (5,)
    assert own_pulls([], "runner/x") == ()


def test_the_latest_five_runs_are_counted_after_leaving_out_other_repositories() -> None:
    others = NO_OWN_RUNS["ほかのリポジトリの行だけ"]
    own = [_run(number, {"id": 1}) for number in range(1, 8)]
    rows = [*others * 3, own[0], *others, *own[1:]]
    assert [row["id"] for row in recent_own_runs(rows)] == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("rows", NO_OWN_RUNS.values(), ids=NO_OWN_RUNS)
def test_no_run_of_this_repository_is_a_tool_failure(rows: list[dict[str, Any]]) -> None:
    with pytest.raises(ToolFailure, match="実行し直す検査の実行が見つからない"):
        recent_own_runs(rows)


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
    """`gh` の偽物。`answers` は引数の頭 → 応答（文字列と `bytes` はそのまま、失敗は標準エラーの文を
    持つ `ToolFailure`、ほかは JSON にして返す）。"""

    answers: dict[tuple[str, ...], object]
    calls: list[tuple[str, ...]] = field(default_factory=list)

    def run(self, args: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        assert args[0] == "gh"
        call = tuple(args[1:])
        self.calls.append(call)
        answer = next(self.answers[key] for key in self.answers if call[: len(key)] == key)
        if isinstance(answer, ToolFailure):
            return subprocess.CompletedProcess(args, 1, b"", str(answer).encode())
        if not isinstance(answer, (str, bytes)):
            answer = json.dumps(answer)
        out = answer.encode() if isinstance(answer, str) else answer
        return subprocess.CompletedProcess(args, 0, out, b"")


REPO = "repos/{owner}/{repo}"
PULLS = ("api", f"{REPO}/pulls?head={{owner}}:runner/x&base=main&state=open")
RUNS = ("api", f"{REPO}/actions/runs?branch=runner/x&actor={{owner}}&per_page=100")
ISSUES = (
    *("api", "--paginate", "--slurp"),
    f"{REPO}/issues?creator={{owner}}&state=open&per_page=100",
)
COMMENTS = ("api", "--paginate", f"{REPO}/issues/12/comments")
VIEW, RERUN = ("pr", "view"), ("run", "rerun")
CREATED = "https://github.com/o/r/pull/77\n"


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    made = FakeGh({})
    monkeypatch.setattr(adapters, "_run", made.run)
    return made


def test_only_the_owners_comments_are_read(gh: FakeGh, tmp_path: Path) -> None:
    gh.answers[COMMENTS] = [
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
    gh.answers[PULLS] = [*OTHER_PULLS.values(), _pull(5, {"id": 1})]
    assert _create_pr(GhGitHub(tmp_path)) == 5
    assert gh.calls == [PULLS]


@pytest.mark.parametrize("row", OTHER_PULLS.values(), ids=OTHER_PULLS)
def test_a_pr_that_is_not_ours_is_not_used(gh: FakeGh, tmp_path: Path, row: dict[str, Any]) -> None:
    gh.answers |= {PULLS: [row], ("pr", "create"): CREATED}
    assert _create_pr(GhGitHub(tmp_path)) == 77
    assert [call[:2] for call in gh.calls] == [PULLS, ("pr", "create")]


#: `gh pr view --json` の応答（`pr_status` が頼む欄の全部）。
STATUS: dict[str, Any] = {
    "state": "OPEN",
    "mergeCommit": None,
    "closedAt": None,
    "statusCheckRollup": [],
    "headRefOid": "c" * 40,
    "headRefName": "runner/x",
    "autoMergeRequest": None,
    "mergeStateStatus": "CLEAN",
    "isCrossRepository": False,
}


@pytest.mark.parametrize("state", ["OPEN", "CLOSED", "MERGED"])
def test_a_known_pr_from_another_repository_is_a_tool_failure(
    gh: FakeGh, tmp_path: Path, state: str
) -> None:
    for wrong in (True, None):
        gh.answers[VIEW] = {**STATUS, "state": state, "isCrossRepository": wrong}
        with pytest.raises(ToolFailure, match="PR #5 は、このリポジトリのブランチの PR ではない"):
            GhGitHub(tmp_path).pr_status(5)
    gh.answers[VIEW] = {**STATUS, "state": state}
    assert GhGitHub(tmp_path).pr_status(5).state is PrState(state)


def _rerun(github: GhGitHub) -> None:
    github.rerun_checks(5)


@pytest.mark.parametrize("rows", NO_OWN_RUNS.values(), ids=NO_OWN_RUNS)
def test_nothing_is_rerun_without_a_run_of_this_repository(
    gh: FakeGh, tmp_path: Path, rows: list[dict[str, Any]]
) -> None:
    gh.answers = {VIEW: {"headRefName": "runner/x"}, RUNS: {"workflow_runs": rows}}
    with pytest.raises(ToolFailure, match="実行し直す検査の実行が見つからない"):
        _rerun(GhGitHub(tmp_path))
    assert [call[:2] for call in gh.calls] == [VIEW, RUNS]


# --- 読めない応答・欄の欠けた応答は、どの読み口でもツールの失敗 -----------------------------------


@dataclass(frozen=True)
class Reading:
    """応答を読む口 1 つ: 呼び方・試す応答の引数の頭・その応答（読む欄だけ）・ほかの応答。"""

    call: Callable[[GhGitHub], object]
    key: tuple[str, ...]
    answer: Any
    others: dict[tuple[str, ...], object] = field(default_factory=dict)


HEAD, FAILED = {"headRefName": "runner/x"}, {"workflow_runs": [_run(7, {"id": 1})]}
MAIN_RUN = {
    "databaseId": 9011,
    "number": 11,
    "headSha": "a" * 40,
    "status": "completed",
    "conclusion": "success",
    "updatedAt": "2026-12-22T04:45:47Z",
    "url": "https://github.com/o/r/actions/runs/9011",
}
READINGS = {
    "同じ枝の PR": Reading(_create_pr, PULLS, [_pull(5, {"id": 1})]),
    "PR の様子": Reading(lambda github: github.pr_status(5), VIEW, STATUS),
    "PR の枝": Reading(_rerun, VIEW, HEAD, {RUNS: FAILED, RERUN: ""}),
    "枝の実行": Reading(_rerun, RUNS, FAILED, {VIEW: HEAD, RERUN: ""}),
    "issue": Reading(
        lambda github: github.open_issues("題"), ISSUES, [[_issue(3, author_association="OWNER")]]
    ),
    "コメント": Reading(
        lambda github: github.comments(12), COMMENTS, [_comment(9, author_association="OWNER")]
    ),
    "main の実行": Reading(lambda github: github.main_runs(), ("run", "list"), [MAIN_RUN]),
}


def _fields(value: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[Any, ...]]:
    """応答の中の欄の場所の全部（書き手の印は除く: 印の無い行は、読まないだけ）。"""
    if isinstance(value, list):
        for at, inner in enumerate(value):
            yield from _fields(inner, (*path, at))
    elif isinstance(value, dict):
        for key, inner in value.items():
            if key != "author_association":
                yield (*path, key)
            yield from _fields(inner, (*path, key))


@pytest.mark.parametrize("name", READINGS)
@pytest.mark.parametrize("broken", ["", "<html></html>", '[{"number": 5', "null", "5", b"\xff"])
def test_an_answer_that_cannot_be_read_is_a_tool_failure(
    gh: FakeGh, tmp_path: Path, name: str, broken: str | bytes
) -> None:
    reading = READINGS[name]
    gh.answers = {**reading.others, reading.key: broken}
    with pytest.raises(ToolFailure, match="の形が違う"):
        reading.call(GhGitHub(tmp_path))
    assert RERUN not in {call[:2] for call in gh.calls}


@pytest.mark.parametrize(
    ("name", "path"),
    [(name, path) for name, reading in READINGS.items() for path in _fields(reading.answer)],
    ids=lambda value: value if isinstance(value, str) else ".".join(map(str, value)),
)
def test_an_answer_without_a_field_is_a_tool_failure(
    gh: FakeGh, tmp_path: Path, name: str, path: tuple[Any, ...]
) -> None:
    reading = READINGS[name]
    answer = copy.deepcopy(reading.answer)
    del reduce(getitem, path[:-1], answer)[path[-1]]
    gh.answers = {**reading.others, reading.key: answer}
    with pytest.raises(ToolFailure, match="の形が違う"):
        reading.call(GhGitHub(tmp_path))
    assert RERUN not in {call[:2] for call in gh.calls}


@pytest.mark.parametrize("name", READINGS)
def test_an_answer_with_an_escape_outside_json_is_read_the_same(
    gh: FakeGh, tmp_path: Path, name: str
) -> None:
    reading = READINGS[name]
    clean = json.dumps(reading.answer)
    seen: list[object] = []
    for text in (clean, clean.replace("{", r'{"x": "a\^b", ', 1)):
        gh.answers, gh.calls = {**reading.others, reading.key: text}, []
        seen.append((reading.call(GhGitHub(tmp_path)), gh.calls))
    assert seen[0] == seen[1]


def test_the_owners_text_is_read_as_it_was_written(gh: FakeGh, tmp_path: Path) -> None:
    text = "1\n^ \\^ \\\\^ \\n \\"  # `^` と逆スラッシュの並び
    rows = [
        _comment(7, author_association="NONE", body="@ \\@ \\"),
        _comment(9, author_association="OWNER", body=text),
    ]
    gh.answers[COMMENTS] = json.dumps(rows).replace("@", r"\^")
    assert [(one.identifier, one.body) for one in GhGitHub(tmp_path).comments(12)] == [("9", text)]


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
