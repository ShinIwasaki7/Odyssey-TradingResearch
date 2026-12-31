"""merge の前の確かめのツールの、`gh` の応答の読み方（D54 第3.3節の「読めない物は不合格」）。

`gh` の代わりに、決めた応答を返す小さなプログラムを `PATH` に置く（GitHub には触れない）。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from tools.ops.merge_check import cli
from tools.ops.merge_check.github import GhClient, Unreadable
from tools.ops.merge_check.records import (
    ConformanceReview,
    IndependentReview,
    Lane,
    render,
)

HEAD = "a" * 40
MAIN = "c" * 40
PR = "repos/{owner}/{repo}/pulls/700"
COMMENTS = "repos/{owner}/{repo}/issues/700/comments"
VIEW = (
    "pr view 700 --json state,isDraft,headRefOid,headRefName,baseRefName,body,mergeable,"
    "changedFiles,labels,statusCheckRollup"
)
RUNS = (
    "run list --workflow ci.yml --branch main --event push --json "
    "databaseId,number,headSha,status,conclusion,createdAt,updatedAt,url -L 50"
)

_FAKE = """#!{python}
import json, sys
from pathlib import Path
here = Path(__file__).parent
args = " ".join(sys.argv[1:])
with (here / "calls.txt").open("a", encoding="utf-8") as calls:
    calls.write(args + "\\n")
answers = json.loads((here / "answers.json").read_text(encoding="utf-8"))
if args not in answers:
    sys.exit("unexpected: " + args)
if "--body-file" in args:
    (here / "stdin.txt").write_text(sys.stdin.read(), encoding="utf-8")
sys.stdout.write(answers[args])
"""


def pull_view(**changes: Any) -> dict[str, Any]:
    return {
        "state": "OPEN",
        "isDraft": False,
        "headRefOid": HEAD,
        "headRefName": "feat/x",
        "baseRefName": "main",
        "body": "仮置きの一覧: 全部=なし 未回答=なし",
        "mergeable": "MERGEABLE",
        "changedFiles": 2,
        "labels": [{"name": "ci-full"}],
        "statusCheckRollup": [
            {"name": name, "status": "COMPLETED", "conclusion": "SUCCESS", "startedAt": "t"}
            for name in ("lint / types / imports / tests", "ledger / routine PR checks")
        ],
    } | changes


def listed(identifier: int, body: str, login: str | None = "owner") -> dict[str, Any]:
    at = f"2026-12-24T01:00:{identifier:02d}Z"
    user = None if login is None else {"login": login}
    return {"id": identifier, "user": user, "body": body, "created_at": at, "updated_at": at}


class FakeGh:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.answers: dict[str, str] = {}
        program = folder / "gh"
        program.write_text(_FAKE.format(python=sys.executable), encoding="utf-8")
        program.chmod(0o755)
        reviews = [
            listed(1, render(IndependentReview(HEAD, Lane.CODEX, 1, 0, 0, 0))),
            listed(2, "ふつうのコメント", None),
            listed(3, render(ConformanceReview(HEAD, 0, 0, 0, 0, ()))),
        ]
        run = {
            "databaseId": 5,
            "number": 5,
            "headSha": MAIN,
            "status": "completed",
            "conclusion": "success",
            "createdAt": "2026-12-24T00:00:00Z",
            "updatedAt": "2026-12-24T00:10:00Z",
            "url": "https://github.com/o/r/actions/runs/5",
        }
        self.set("api user --jq .login", "owner\n")
        self.set(VIEW, pull_view())
        self.set(f"api {PR}", {"comments": 3, "changed_files": 2, "commits": 1})
        # 2 ページに分かれた一覧。
        self.set(self.pages(COMMENTS), [reviews[:2], reviews[2:]])
        files = [{"filename": "a.py"}, {"filename": "b.py", "previous_filename": "old.py"}]
        self.set(self.pages(f"{PR}/files"), [files])
        self.set(self.pages(f"{PR}/commits"), [[{"sha": HEAD}]])
        self.set("api repos/{owner}/{repo}/git/ref/heads/main", {"object": {"sha": MAIN}})
        self.set(RUNS, [run])

    @staticmethod
    def pages(path: str) -> str:
        return f"api --paginate --slurp {path}?per_page=100"

    def set(self, args: str, answer: Any) -> None:
        self.answers[args] = answer if isinstance(answer, str) else json.dumps(answer)
        text = json.dumps(self.answers)
        (self.folder / "answers.json").write_text(text, encoding="utf-8")

    def calls(self) -> list[str]:
        return (self.folder / "calls.txt").read_text(encoding="utf-8").splitlines()


@pytest.fixture
def gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    return FakeGh(tmp_path)


CHECK = ("check", "--pr", "700", "--scene", "ordinary", "--json")


def test_the_whole_check_only_reads(
    gh: FakeGh, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(CHECK, github=GhClient(tmp_path)) == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["row"], data["head"]) == ("READY", HEAD)
    # 書く命令・merge の命令を 1 つも呼ばない。
    for call in gh.calls():
        assert call.startswith(("api ", "pr view ", "run list "))
        assert not {"--method", "-X", "-f", "-F", "--input"} & set(call.split())


def test_renamed_files_count_with_both_names(gh: FakeGh, tmp_path: Path) -> None:
    assert GhClient(tmp_path).paths(700) == ("a.py", "b.py", "old.py")


@pytest.mark.parametrize(
    ("args", "answer"),
    [
        (f"api {PR}", {"comments": 4, "changed_files": 2, "commits": 1}),
        (FakeGh.pages(COMMENTS), "[[{"),
        (FakeGh.pages(COMMENTS), {"message": "x"}),
        (FakeGh.pages(COMMENTS), [[{"id": 1}, {"id": 2}, {"id": 3}]]),
        (VIEW, ""),
        (VIEW, pull_view(headRefOid="abc")),
        (VIEW, pull_view(mergeable="MAYBE")),
        (VIEW, {"state": "OPEN"}),
        ("api user --jq .login", "\n"),
        ("api repos/{owner}/{repo}/git/ref/heads/main", {}),
        (RUNS, [{"number": 5}]),
    ],
)
def test_broken_or_truncated_answers_never_pass(
    gh: FakeGh, tmp_path: Path, capsys: pytest.CaptureFixture[str], args: str, answer: Any
) -> None:
    gh.set(args, answer)
    assert cli.main(CHECK, github=GhClient(tmp_path)) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["row"] == "UNREADABLE"
    assert data["error"]


def test_a_truncated_file_list_is_unreadable(gh: FakeGh, tmp_path: Path) -> None:
    gh.set(f"api {PR}", {"comments": 3, "changed_files": 3001, "commits": 1})
    with pytest.raises(Unreadable, match="件数が合わない"):
        GhClient(tmp_path).paths(700)


def test_a_failing_gh_is_unreadable(gh: FakeGh, tmp_path: Path) -> None:
    with pytest.raises(Unreadable, match="unexpected"):
        GhClient(tmp_path).job_log(1)


def test_a_missing_gh_is_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(Unreadable):
        GhClient(tmp_path).login()


def test_records_are_written_through_pr_comment(gh: FakeGh, tmp_path: Path) -> None:
    gh.set("pr comment 700 --body-file -", "https://github.com/o/r/pull/700#issuecomment-9\n")
    args = ("conformance", "--pr", "700", "--head", HEAD[:7], "--p0", "0", "--p1", "0")
    assert (
        cli.main(
            (*args, "--p2", "0", "--fixes", "0", "--provisional", "なし"), github=GhClient(tmp_path)
        )
        == 0
    )
    written = (tmp_path / "stdin.txt").read_text(encoding="utf-8")
    assert written == render(ConformanceReview(HEAD, 0, 0, 0, 0, ()))
