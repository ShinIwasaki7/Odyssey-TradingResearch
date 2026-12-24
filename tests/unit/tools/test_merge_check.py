"""merge の前の確かめの道具の、条件ごとの合否と記録の読み書き（D54 第3.3節〜第3.6節）。

GitHub には触れない。応答はすべて作り物で、`gh` を呼ぶ所（`GitHub`）を差し替える。`gh` の応答の
読み方は `test_merge_check_github.py` で確かめる。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from tools.ops.merge_check import cli
from tools.ops.merge_check.github import Pull, Unreadable
from tools.ops.merge_check.judge import MainRule, Report, Row, Scene, judge
from tools.ops.merge_check.records import (
    Cancellation,
    CancelReason,
    Comment,
    ConformanceReview,
    FormatError,
    IndependentReview,
    Lane,
    ProvisionalList,
    Record,
    Reservation,
    parse_provisional,
    read_entries,
    render,
    render_provisional,
)
from tools.ops.research_runner.ports import MainRun

ME = "owner"
HEAD = "a" * 40
OLD = "b" * 40
MAIN = "c" * 40
NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
CI = "lint / types / imports / tests"
LEDGER = "ledger / routine PR checks"
NUMBER = 700


def hours(value: float) -> datetime:
    """`NOW` から `value` 時間前。"""
    return NOW - timedelta(hours=value)


def comment(
    record: Record | str, at: datetime, *, author: str = ME, edited: datetime | None = None
) -> Comment:
    body = record if isinstance(record, str) else render(record)
    identifier = int(at.timestamp())
    return Comment(identifier, author, body, at, edited or at)


RECEIVED = hours(1)


def reservation(
    received: datetime = RECEIVED, *, head: str = HEAD, provisional: tuple[str, ...] = ("1", "2")
) -> Reservation:
    return Reservation(received, head, provisional)


def independent(head: str = HEAD, *, p0: int = 0, p1: int = 0, p2: int = 0) -> IndependentReview:
    return IndependentReview(head, Lane.CODEX, 1, p0, p1, p2)


def conformance(
    head: str = HEAD,
    *,
    p0: int = 0,
    p1: int = 0,
    p2: int = 0,
    fixes: int = 0,
    provisional: tuple[str, ...] = ("1", "2"),
) -> ConformanceReview:
    return ConformanceReview(head, p0, p1, p2, fixes, provisional)


def check(
    name: str,
    conclusion: str = "SUCCESS",
    *,
    status: str = "COMPLETED",
    started: str = "2026-12-24T10:00:00Z",
    job: int = 1,
) -> dict[str, Any]:
    return {
        "name": name,
        "conclusion": conclusion,
        "status": status,
        "startedAt": started,
        "detailsUrl": f"https://github.com/o/r/actions/runs/9/job/{job}",
    }


def main_run(
    number: int, conclusion: str, *, head: str = MAIN, status: str = "completed"
) -> MainRun:
    return MainRun(
        number, number, status, conclusion, head, "2026-12-24T11:30:00Z", f"run/{number}"
    )


PULL = Pull(
    state="OPEN",
    draft=False,
    head=HEAD,
    branch="feat/something",
    base="main",
    body="## 仮置き\n\n仮置きの一覧: 全部=1,2 未回答=なし\n",
    mergeable="MERGEABLE",
    changed_files=1,
    labels=frozenset(),
    checks=(check(CI), check(LEDGER)),
)
REVIEWED = (comment(independent(), hours(3)), comment(conformance(), hours(2)))


@dataclass
class FakeGitHub:
    """作り物の GitHub。`pulls` は読むたびに 1 つずつ進む（最後の 1 つは繰り返す）。"""

    pulls: list[Pull] = field(default_factory=lambda: [PULL])
    listed: list[Comment] = field(
        default_factory=lambda: [*REVIEWED, comment(reservation(), hours(1))]
    )
    changed: tuple[str, ...] = ("tools/ops/x.py",)
    runs: tuple[MainRun, ...] = (main_run(10, "success"),)
    logs: dict[int, str] = field(default_factory=dict)
    posted: list[tuple[int, str]] = field(default_factory=list)

    def login(self) -> str:
        return ME

    def pull(self, number: int) -> Pull:
        assert number == NUMBER
        return self.pulls.pop(0) if len(self.pulls) > 1 else self.pulls[0]

    def comments(self, number: int) -> tuple[Comment, ...]:
        return tuple(self.listed)

    def paths(self, number: int) -> tuple[str, ...]:
        return self.changed

    def commits(self, number: int) -> tuple[str, ...]:
        return (OLD, HEAD)

    def main_head(self) -> str:
        return MAIN

    def main_runs(self) -> tuple[MainRun, ...]:
        return self.runs

    def job_log(self, job: int) -> str:
        return self.logs[job]

    def post_comment(self, number: int, body: str) -> str:
        self.posted.append((number, body))
        return "https://github.com/o/r/pull/700#issuecomment-1"


def run(
    github: FakeGitHub,
    scene: Scene = Scene.RESERVATION,
    rule: MainRule = MainRule.NORMAL,
    now: datetime = NOW,
) -> Report:
    return judge(github, NUMBER, scene=scene, rule=rule, clock=lambda: now)


def failed(report: Report) -> set[int]:
    return {item.number for item in report.conditions if item.problems}


# --- すべてそろう場面 -------------------------------------------------------------------


@pytest.mark.parametrize("scene", list(Scene))
def test_everything_is_ready(scene: Scene) -> None:
    report = run(FakeGitHub(), scene)
    assert report.row is Row.READY
    assert report.head == HEAD
    skipped = {item.number for item in report.conditions if not item.applied}
    assert skipped == (set() if scene is Scene.RESERVATION else {1, 2})


def test_ordinary_merge_needs_no_reservation_and_ignores_the_exempt_paths() -> None:
    github = FakeGitHub(listed=list(REVIEWED), changed=("docs/decisions/0001-x.md",))
    assert run(github, Scene.ORDINARY).row is Row.READY


# --- 条件 1: 予約 -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("elapsed", "row"),
    [
        (timedelta(hours=24) - timedelta(seconds=1), Row.READY),
        (timedelta(hours=24), Row.LAPSED),
        (timedelta(hours=24, seconds=1), Row.LAPSED),
    ],
)
def test_reservation_lapses_exactly_at_24_hours(elapsed: timedelta, row: Row) -> None:
    received = NOW - elapsed
    listed = [*REVIEWED, comment(reservation(received), received)]
    assert run(FakeGitHub(listed=listed)).row is row


def test_the_24_hours_count_from_the_reply_not_from_the_record() -> None:
    listed = [*REVIEWED, comment(reservation(hours(25)), hours(1))]
    assert run(FakeGitHub(listed=listed)).row is Row.LAPSED


def test_missing_reservation_is_a_missing_record() -> None:
    report = run(FakeGitHub(listed=list(REVIEWED)))
    assert (report.row, failed(report)) == (Row.RECORD, {1})


def test_cancelled_then_reserved_again() -> None:
    first = comment(reservation(hours(5)), hours(5))
    cancel = comment(Cancellation(hours(4), CancelReason.HUMAN), hours(4))
    again = comment(reservation(hours(1)), hours(1))
    assert run(FakeGitHub(listed=[*REVIEWED, first, cancel])).row is Row.LAPSED
    assert run(FakeGitHub(listed=[*REVIEWED, first, cancel, again])).row is Row.READY


def test_rewriting_an_old_reservation_after_a_cancellation_does_not_revive_it() -> None:
    cancel = comment(Cancellation(hours(4), CancelReason.HUMAN), hours(4))
    old_again = comment(reservation(hours(5)), hours(1))
    assert run(FakeGitHub(listed=[*REVIEWED, cancel, old_again])).row is Row.LAPSED


def test_a_lapsed_reservation_comes_before_waiting_for_ci_or_main() -> None:
    pull = replace(PULL, checks=(check(CI, "", status="IN_PROGRESS"), check(LEDGER)))
    cancel = comment(Cancellation(hours(0.5), CancelReason.HUMAN), hours(0.5))
    listed = [*REVIEWED, comment(reservation(), hours(1)), cancel]
    github = FakeGitHub(pulls=[pull], listed=listed, runs=(main_run(1, "failure"),))
    assert run(github).row is Row.LAPSED


def test_reservation_received_after_its_own_record_is_a_format_error() -> None:
    listed = [*REVIEWED, comment(reservation(hours(1)), hours(2))]
    assert run(FakeGitHub(listed=listed)).row is Row.RECORD


def test_a_slow_local_clock_is_not_trusted() -> None:
    with pytest.raises(Unreadable, match="時計"):
        run(FakeGitHub(), now=hours(1.5))


# --- 記録の書式 -------------------------------------------------------------------------


def test_records_by_other_people_are_ignored() -> None:
    forged = comment(reservation(), hours(1), author="stranger")
    assert run(FakeGitHub(listed=[*REVIEWED, forged])).row is Row.RECORD
    cancel = comment(Cancellation(hours(0.5), CancelReason.HUMAN), hours(0.5), author="stranger")
    listed = [*REVIEWED, comment(reservation(), hours(1)), cancel]
    assert run(FakeGitHub(listed=listed)).row is Row.READY


def _tampered(kind: str) -> Comment:
    body = render(reservation())
    changes: dict[str, Callable[[str], str]] = {
        "見せる文だけを直した": lambda text: text.replace("24 時間で切れる", "48 時間で切れる"),
        "機械の行だけを直した": lambda text: text.replace(HEAD, OLD, 1),
        "JSON が壊れた": lambda text: text.replace('"head"', "head"),
        "欄が無い": lambda text: text.replace('"head": "' + HEAD + '", ', ""),
        "前に文を足した": lambda text: "メモ\n\n" + text,
        "知らない版": lambda text: text.replace("merge-check:v1", "merge-check:v2"),
    }
    changed = changes[kind](body)
    assert changed != body
    return comment(changed, hours(1))


@pytest.mark.parametrize(
    "kind",
    [
        "見せる文だけを直した",
        "機械の行だけを直した",
        "JSON が壊れた",
        "欄が無い",
        "前に文を足した",
        "知らない版",
    ],
)
def test_a_tampered_record_is_a_format_error(kind: str) -> None:
    report = run(FakeGitHub(listed=[*REVIEWED, _tampered(kind)]))
    assert report.row is Row.RECORD
    assert 1 in failed(report)


def test_an_edited_record_is_a_format_error_until_it_is_written_again() -> None:
    edited = comment(reservation(), hours(1), edited=hours(0.9))
    assert run(FakeGitHub(listed=[*REVIEWED, edited])).row is Row.RECORD
    again = comment(reservation(), hours(0.5))
    assert run(FakeGitHub(listed=[*REVIEWED, edited, again])).row is Row.READY


def test_crlf_from_github_is_the_same_record() -> None:
    body = render(reservation()).replace("\n", "\r\n") + "\r\n"
    assert run(FakeGitHub(listed=[*REVIEWED, comment(body, hours(1))])).row is Row.READY


@pytest.mark.parametrize(
    "record",
    [
        reservation(),
        reservation(provisional=()),
        *(Cancellation(hours(1), reason) for reason in CancelReason),
        IndependentReview(HEAD, Lane.CLAUDE, 3, 1, 2, 3),
        conformance(p0=1, p1=1, p2=2, fixes=3),
    ],
)
def test_records_round_trip(record: Record) -> None:
    (entry,) = read_entries([comment(record, hours(1))], ME)
    assert entry.record == record


@pytest.mark.parametrize(
    "record",
    [
        IndependentReview(HEAD, Lane.CODEX, 0, 0, 0, 0),
        conformance(p1=1, fixes=0),
        conformance(p2=1, fixes=2),
    ],
)
def test_impossible_counts_are_refused(record: Record) -> None:
    with pytest.raises(FormatError):
        render(record)


# --- 条件 2: 予約の対象にしない PR ---------------------------------------------------------


@pytest.mark.parametrize("path", ["docs/decisions/0001-x.md", "configs/policies/p.yaml"])
def test_exempt_paths_accept_only_an_answer_after_the_reviews(path: str) -> None:
    after = FakeGitHub(changed=(path,))
    assert run(after).row is Row.READY

    early = [*REVIEWED, comment(reservation(hours(2.5)), hours(1))]
    report = run(FakeGitHub(changed=(path,), listed=early))
    assert (report.row, failed(report)) == (Row.LAPSED, {2})

    moved = [*REVIEWED, comment(reservation(head=OLD), hours(1))]
    report = run(FakeGitHub(changed=(path,), listed=moved))
    assert (report.row, failed(report)) == (Row.LAPSED, {2})


@pytest.mark.parametrize("record", [conformance(p2=1, fixes=1), independent(p1=1)])
def test_exempt_path_answered_between_a_finding_and_the_next_clean_review(record: Record) -> None:
    """直しなし → 直しを生む再レビュー → 答え → 直しなし。答えの時はまだ終わっていない。"""
    again = independent() if isinstance(record, IndependentReview) else conformance()
    listed = [
        *REVIEWED,
        comment(record, hours(1.5)),
        comment(reservation(), hours(1)),
        comment(again, hours(0.5)),
    ]
    report = run(FakeGitHub(changed=("docs/decisions/0001-x.md",), listed=listed))
    assert (report.row, failed(report)) == (Row.LAPSED, {2})
    assert run(FakeGitHub(listed=listed)).row is Row.READY


def test_exempt_path_with_open_findings_before_the_answer() -> None:
    listed = [
        comment(independent(p1=1), hours(4)),
        comment(conformance(), hours(3)),
        comment(reservation(hours(2)), hours(2)),
        comment(independent(), hours(1)),
    ]
    github = FakeGitHub(changed=("docs/decisions/0001-x.md",), listed=listed)
    assert run(github).row is Row.LAPSED


# --- 条件 3: 仮置き ----------------------------------------------------------------------


def with_line(line: str) -> list[Pull]:
    return [replace(PULL, body=f"前の文\r\n{line}\r\n後の文")]


def test_open_provisional_items_fail() -> None:
    report = run(FakeGitHub(pulls=with_line("仮置きの一覧: 全部=1,2 未回答=2")))
    assert (report.row, failed(report)) == (Row.OTHER, {3})
    texts = [problem.text for item in report.conditions for problem in item.problems]
    assert texts == ["未回答の仮置きが 1 件ある（2）"]


def test_a_provisional_item_added_after_the_reservation_voids_it() -> None:
    pulls = with_line("仮置きの一覧: 全部=1,2,3 未回答=なし")
    reviewed = comment(conformance(provisional=("1", "2", "3")), hours(0.5))
    listed = [*REVIEWED, comment(reservation(), hours(1)), reviewed]
    report = run(FakeGitHub(pulls=list(pulls), listed=listed))
    assert (report.row, failed(report)) == (Row.PROVISIONAL_ADDED, {3})
    assert run(FakeGitHub(pulls=list(pulls), listed=listed), Scene.ORDINARY).row is Row.READY


@pytest.mark.parametrize("line", ["全部=1,2,3 未回答=なし", "全部=1 未回答=なし"])
def test_a_conformance_review_of_another_list_does_not_count(line: str) -> None:
    """コミットが同じでも、見た後に仮置きの一覧が変わったら、設計適合レビューはやり直す。"""
    report = run(FakeGitHub(pulls=with_line(f"仮置きの一覧: {line}")), Scene.ORDINARY)
    assert (report.row, failed(report)) == (Row.RECORD, {5})


def test_answering_the_items_does_not_void_the_conformance_review() -> None:
    github = FakeGitHub(pulls=with_line("仮置きの一覧: 全部=2,1 未回答=なし"))
    assert run(github, Scene.ORDINARY).row is Row.READY


def test_a_provisional_item_that_vanished_is_a_record_error() -> None:
    github = FakeGitHub(pulls=with_line("仮置きの一覧: 全部=1 未回答=なし"))
    assert run(github).row is Row.RECORD


@pytest.mark.parametrize(
    "line",
    [
        "",
        "仮置きの一覧: なし",
        "仮置きの一覧: 全部=1〜3 未回答=なし",
        "仮置きの一覧: 全部=1,1 未回答=なし",
        "仮置きの一覧: 全部=1, 2 未回答=なし",
        "仮置きの一覧: 全部=1 未回答=2",
        "仮置きの一覧: 全部=1,2 未回答=なし\n仮置きの一覧: 全部=1,2 未回答=なし",
    ],
)
def test_unreadable_provisional_line_is_a_record_error(line: str) -> None:
    report = run(FakeGitHub(pulls=with_line(line)), Scene.ORDINARY)
    assert (report.row, failed(report)) == (Row.RECORD, {3, 5})


@pytest.mark.parametrize(
    "items",
    [ProvisionalList((), ()), ProvisionalList(("1", "A2-Q1"), ("A2-Q1",))],
)
def test_provisional_line_round_trips(items: ProvisionalList) -> None:
    assert parse_provisional(f"x\n{render_provisional(items)}\ny") == items


# --- 条件 4・5: 2 つのレビュー --------------------------------------------------------------


@pytest.mark.parametrize(("codex", "design", "number"), [(OLD, HEAD, 4), (HEAD, OLD, 5)])
def test_a_review_of_an_older_commit_does_not_count(codex: str, design: str, number: int) -> None:
    listed = [
        comment(independent(codex), hours(3)),
        comment(conformance(design), hours(2)),
    ]
    report = run(FakeGitHub(listed=listed), Scene.ORDINARY)
    assert (report.row, failed(report)) == (Row.RECORD, {number})


@pytest.mark.parametrize(
    ("record", "number"),
    [
        (independent(p0=1), 4),
        (independent(p1=1), 4),
        (conformance(p1=1, fixes=1), 5),
        (conformance(p2=1, fixes=1), 5),
    ],
)
def test_findings_that_need_a_fix_fail(record: Record, number: int) -> None:
    listed = [*REVIEWED, comment(record, hours(1))]
    report = run(FakeGitHub(listed=listed), Scene.ORDINARY)
    assert (report.row, failed(report)) == (Row.OTHER, {number})


def test_minor_findings_left_alone_pass() -> None:
    listed = [comment(independent(p2=2), hours(3)), comment(conformance(p2=1), hours(2))]
    assert run(FakeGitHub(listed=listed), Scene.ORDINARY).row is Row.READY


# --- 条件 6: 必須の検査とぶつかり -------------------------------------------------------------


@pytest.mark.parametrize(
    ("checks", "row"),
    [
        ((check(CI),), Row.CI_PENDING),
        ((check(LEDGER),), Row.CI_PENDING),
        ((), Row.CI_PENDING),
        ((check(CI, "", status="QUEUED"), check(LEDGER)), Row.CI_PENDING),
        ((check(CI, "FAILURE"), check(LEDGER)), Row.CI_FAILED),
        ((check(CI), check(LEDGER, "FAILURE")), Row.CI_FAILED),
        ((check("別の名前"), check(LEDGER)), Row.CI_PENDING),
    ],
)
def test_both_required_checks_must_pass(checks: tuple[dict[str, Any], ...], row: Row) -> None:
    report = run(FakeGitHub(pulls=[replace(PULL, checks=checks)]))
    assert (report.row, failed(report)) == (row, {6})


EARLY, LATE = "2026-12-24T09:00:00Z", "2026-12-24T10:00:00Z"


@pytest.mark.parametrize(
    ("first", "second", "row"),
    [
        # 置き換えられて取り消された古い実行は、落ちに数えない。
        (("CANCELLED", "COMPLETED"), ("SUCCESS", "COMPLETED"), Row.READY),
        (("SUCCESS", "COMPLETED"), ("SUCCESS", "COMPLETED"), Row.READY),
        # 古い合格があっても、新しい実行の結果を待つ。
        (("SUCCESS", "COMPLETED"), ("", "IN_PROGRESS"), Row.CI_PENDING),
        (("SUCCESS", "COMPLETED"), ("FAILURE", "COMPLETED"), Row.CI_FAILED),
        # 同じコミットに落ちが残っていれば、新しい実行が合格でも合格にしない。
        (("FAILURE", "COMPLETED"), ("SUCCESS", "COMPLETED"), Row.CI_FAILED),
    ],
)
def test_two_runs_on_the_same_commit(
    first: tuple[str, str], second: tuple[str, str], row: Row
) -> None:
    checks = (
        check(CI, second[0], status=second[1], started=LATE),
        check(CI, first[0], status=first[1], started=EARLY),
        check(LEDGER),
    )
    assert run(FakeGitHub(pulls=[replace(PULL, checks=checks)])).row is row


def test_conflict_and_unknown_mergeability() -> None:
    conflict = replace(PULL, mergeable="CONFLICTING", checks=())
    assert run(FakeGitHub(pulls=[conflict])).row is Row.CONFLICT
    unknown = replace(PULL, mergeable="UNKNOWN")
    assert run(FakeGitHub(pulls=[unknown])).row is Row.CI_PENDING
    # 1 回目の読みで GitHub が調べ始め、2 回目で答えが出る。
    assert run(FakeGitHub(pulls=[unknown, PULL])).row is Row.READY


# --- 条件 7: main --------------------------------------------------------------------------


def test_main_failure_waits_in_both_scenes() -> None:
    runs = (main_run(11, "", status="in_progress"), main_run(10, "failure"), main_run(9, "success"))
    for scene in Scene:
        report = run(FakeGitHub(runs=runs), scene)
        assert (report.row, failed(report)) == (Row.MAIN_FAILED, {7})


def test_waiting_for_main_is_allowed_and_said() -> None:
    runs = (main_run(11, "", status="in_progress"), main_run(10, "success", head=OLD))
    report = run(FakeGitHub(runs=runs))
    assert report.row is Row.READY
    assert any("結果待ち" in note for note in report.conditions[7].notes)


def test_cancelled_main_runs_are_skipped() -> None:
    runs = (main_run(11, "cancelled"), main_run(10, "failure"))
    assert run(FakeGitHub(runs=runs)).row is Row.MAIN_FAILED


@pytest.mark.parametrize("runs", [(), (main_run(1, "cancelled"),)])
def test_no_finished_main_run_is_unreadable(runs: tuple[MainRun, ...]) -> None:
    with pytest.raises(Unreadable):
        run(FakeGitHub(runs=runs))


FULL = "2026-12-24T10:01:00.0Z テストの範囲: 全部の実行（理由: 引数が無い）\n"
NARROW = "2026-12-24T10:01:00.0Z テストの範囲: 絞った実行（理由: すべてのパスが docs/ の下）\n"
BROKEN_MAIN = (main_run(10, "failure"),)


@pytest.mark.parametrize("scene", list(Scene))
def test_a_pr_that_fixes_main_needs_the_label_and_a_full_run(scene: Scene) -> None:
    labelled = replace(PULL, labels=frozenset({"ci-full"}))
    cases = [
        (labelled, FULL, Row.READY),
        (PULL, FULL, Row.RECORD),
        (labelled, NARROW, Row.RECORD),
    ]
    for pull, log, row in cases:
        github = FakeGitHub(pulls=[pull], runs=BROKEN_MAIN, logs={1: log})
        assert run(github, scene, MainRule.FIXES_MAIN).row is row


def test_a_pr_that_fixes_main_does_not_need_the_main_result() -> None:
    pull = replace(PULL, labels=frozenset({"ci-full"}))
    github = FakeGitHub(pulls=[pull], runs=(), logs={1: FULL})
    assert run(github, rule=MainRule.FIXES_MAIN).row is Row.READY


def test_the_acknowledgement_changes_nothing_while_main_passes() -> None:
    assert run(FakeGitHub(), Scene.ORDINARY, MainRule.ACKNOWLEDGED).row is Row.READY


def test_the_log_of_the_newest_run_is_read() -> None:
    checks = (
        check(CI, started=LATE, job=2),
        check(CI, "CANCELLED", started=EARLY, job=1),
        check(LEDGER, job=3),
    )
    pull = replace(PULL, labels=frozenset({"ci-full"}), checks=checks)
    github = FakeGitHub(pulls=[pull], runs=BROKEN_MAIN, logs={1: FULL, 2: NARROW})
    assert run(github, rule=MainRule.FIXES_MAIN).row is Row.RECORD


def test_a_log_without_the_range_line_is_unreadable() -> None:
    pull = replace(PULL, labels=frozenset({"ci-full"}))
    log = '2026-12-24T10:00:00.0Z echo "全部の実行にする: PR にラベル ci-full が付いている"\n'
    github = FakeGitHub(pulls=[pull], runs=BROKEN_MAIN, logs={1: log})
    with pytest.raises(Unreadable, match="テストの範囲"):
        run(github, rule=MainRule.FIXES_MAIN)


def test_the_full_run_is_checked_only_after_ci_passes() -> None:
    pull = replace(PULL, checks=(check(CI, "", status="IN_PROGRESS"), check(LEDGER)))
    github = FakeGitHub(pulls=[pull], runs=BROKEN_MAIN)
    assert run(github, rule=MainRule.FIXES_MAIN).row is Row.CI_PENDING


def test_acknowledged_main_failure_needs_a_full_run() -> None:
    for log, row in ((FULL, Row.READY), (NARROW, Row.MAIN_FAILED)):
        github = FakeGitHub(runs=BROKEN_MAIN, logs={1: log})
        assert run(github, Scene.ORDINARY, MainRule.ACKNOWLEDGED).row is row


# --- 当てない PR・読んでいる間の変化・行の順 ---------------------------------------------------


@pytest.mark.parametrize("branch", ["runner/exec", "candidate-fix/e-1"])
def test_routine_and_candidate_prs_are_not_covered(branch: str) -> None:
    report = run(FakeGitHub(pulls=[replace(PULL, branch=branch)]))
    assert report.row is Row.NOT_COVERED
    assert len(report.conditions) == 1


@pytest.mark.parametrize(
    ("changes", "row"),
    [
        ({"state": "MERGED"}, Row.NOT_COVERED),
        ({"state": "CLOSED"}, Row.NOT_COVERED),
        ({"base": "docs/other"}, Row.NOT_COVERED),
        ({"draft": True}, Row.OTHER),
    ],
)
def test_closed_draft_or_stacked_prs_do_not_pass(changes: dict[str, Any], row: Row) -> None:
    assert run(FakeGitHub(pulls=[replace(PULL, **changes)])).row is row


@pytest.mark.parametrize("changes", [{"head": OLD}, {"body": "x"}, {"labels": frozenset({"x"})}])
def test_a_pr_that_changes_while_reading_is_unreadable(changes: dict[str, Any]) -> None:
    with pytest.raises(Unreadable, match="変わった"):
        run(FakeGitHub(pulls=[PULL, replace(PULL, **changes)]))


def test_rows_follow_the_order_of_the_design_table() -> None:
    order = [Row.CI_FAILED, Row.CONFLICT, Row.CI_PENDING, Row.MAIN_FAILED, Row.RECORD, Row.OTHER]
    assert [row for row in Row if row in order] == order


# --- 命令 -------------------------------------------------------------------------------


def call(github: FakeGitHub, *args: str) -> int:
    return cli.main(args, github=github, clock=lambda: NOW)


def payload(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    data = json.loads(capsys.readouterr().out)
    assert isinstance(data, dict)
    return data


def test_exit_codes_and_the_one_next_action(capsys: pytest.CaptureFixture[str]) -> None:
    pending = replace(PULL, checks=())
    cases = [
        (FakeGitHub(), 0, "READY"),
        (FakeGitHub(runs=()), 1, "UNREADABLE"),
        (FakeGitHub(pulls=[pending]), 3, "CI_PENDING"),
        (FakeGitHub(runs=BROKEN_MAIN), 3, "MAIN_FAILED"),
        (FakeGitHub(pulls=[replace(PULL, mergeable="CONFLICTING")]), 4, "CONFLICT"),
        (FakeGitHub(listed=list(REVIEWED)), 4, "RECORD"),
        (FakeGitHub(pulls=with_line("仮置きの一覧: 全部=1,2 未回答=1")), 5, "OTHER"),
        (FakeGitHub(pulls=with_line("仮置きの一覧: 全部=1,2,3 未回答=3")), 5, "PROVISIONAL_ADDED"),
        (FakeGitHub(pulls=[replace(PULL, branch="runner/exec")]), 6, "NOT_COVERED"),
    ]
    for github, code, row in cases:
        args = ("check", "--pr", str(NUMBER), "--scene", "reservation", "--json")
        assert call(github, *args) == code
        data = payload(capsys)
        assert (data["row"], data["exit_code"]) == (row, code)
        assert data["next"]


def test_every_row_has_a_next_action() -> None:
    assert set(cli._NEXT) == set(Row)
    assert all(reserved and ordinary for _, reserved, ordinary in cli._NEXT.values())


def test_the_text_output_shows_the_commit_and_the_reasons(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pulls = with_line("仮置きの一覧: 全部=1,2 未回答=2")
    assert call(FakeGitHub(pulls=pulls), "check", "--pr", "700", "--scene", "ordinary") == 5
    out = capsys.readouterr().out
    assert f"確かめたコミット: {HEAD}" in out
    assert "[不合格] 条件 3" in out
    assert "[当てない] 条件 1" in out
    assert out.rstrip().splitlines()[-2:] == [
        "結果: 不合格（方針 §4.6.3 の表の「上のどれでもない」）",
        "次の動き: merge しない。落ちた条件を添えて人間に問う",
    ]


@pytest.mark.parametrize(
    "extra",
    [
        ["--main-failure-acknowledged"],
        ["--fixes-main", "--main-failure-acknowledged"],
    ],
)
def test_the_exceptions_of_condition_7_are_exclusive(extra: list[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        call(FakeGitHub(), "check", "--pr", "700", "--scene", "reservation", *extra)
    assert stopped.value.code == 2


def test_written_records_are_the_ones_that_check_reads() -> None:
    github = FakeGitHub(listed=[])
    pr = ("--pr", str(NUMBER))
    counts = ("--head", HEAD[:10], "--p0", "0", "--p1", "0", "--p2", "1")
    assert call(github, "review", *pr, *counts, "--lane", "codex", "--round", "2") == 0
    assert call(github, "conformance", *pr, *counts, "--fixes", "0") == 0
    assert call(github, "reserve", *pr, "--received-at", "2026-12-24T20:00:00+09:00") == 0
    github.listed = [
        comment(body, hours(3 - index)) for index, (_, body) in enumerate(github.posted)
    ]
    assert run(github).row is Row.READY
    assert call(github, "cancel", *pr, "--at", "2026-12-24T11:30:00Z", "--reason", "human") == 0
    github.listed.append(comment(github.posted[-1][1], hours(0.5)))
    assert run(github).row is Row.LAPSED


def test_dry_run_does_not_write(capsys: pytest.CaptureFixture[str]) -> None:
    github = FakeGitHub()
    args = ("--pr", "700", "--received-at", "2026-12-24T11:00:00Z", "--dry-run")
    assert call(github, "reserve", *args) == 0
    assert github.posted == []
    assert render(reservation()) in capsys.readouterr().out


@pytest.mark.parametrize(
    ("github", "received", "code"),
    [
        (FakeGitHub(), "2026-12-24T12:00:01Z", 5),
        (FakeGitHub(), "2026-12-23T12:00:00Z", 5),
        (FakeGitHub(pulls=[replace(PULL, body="行が無い")]), "2026-12-24T11:00:00Z", 5),
        (FakeGitHub(changed=("configs/policies/p.yaml",), listed=[]), "2026-12-24T11:00:00Z", 5),
        (FakeGitHub(pulls=[replace(PULL, branch="runner/exec")]), "2026-12-24T11:00:00Z", 6),
        (FakeGitHub(pulls=[replace(PULL, state="MERGED")]), "2026-12-24T11:00:00Z", 6),
    ],
)
def test_reservations_that_cannot_be_used_are_not_written(
    github: FakeGitHub, received: str, code: int
) -> None:
    assert call(github, "reserve", "--pr", "700", "--received-at", received) == code
    assert github.posted == []


def test_review_of_a_commit_outside_the_pr_is_not_written() -> None:
    github = FakeGitHub()
    counts = ("--p0", "0", "--p1", "0", "--p2", "0", "--fixes", "0")
    assert call(github, "conformance", "--pr", "700", "--head", "1234567", *counts) == 5
    assert github.posted == []


def test_times_need_an_offset() -> None:
    with pytest.raises(SystemExit) as stopped:
        call(FakeGitHub(), "reserve", "--pr", "700", "--received-at", "2026-12-24T11:00:00")
    assert stopped.value.code == 2


def test_provisional_line_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert call(FakeGitHub(), "provisional-line", "--all", "1,2", "--open", "なし") == 0
    assert capsys.readouterr().out == "仮置きの一覧: 全部=1,2 未回答=なし\n"
    assert call(FakeGitHub(), "provisional-line", "--all", "1", "--open", "2") == 5
