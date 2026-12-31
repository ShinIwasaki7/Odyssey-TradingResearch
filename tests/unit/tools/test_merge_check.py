"""merge の前の確かめのツールの、条件ごとの合否と記録の読み書き（D54 第3.3節〜第3.6節）。

GitHub には触れない。応答はすべて作り物で、`gh` を呼ぶ所（`GitHub`）を差し替える。`gh` の応答の
読み方は `test_merge_check_github.py` で確かめる。
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from tools.ops.merge_check import cli
from tools.ops.merge_check import judge as judge_module
from tools.ops.merge_check.github import Pull, Unreadable
from tools.ops.merge_check.judge import MainRule, Report, Row, Scene, judge
from tools.ops.merge_check.records import (
    Cancellation,
    CancelReason,
    Comment,
    ConformanceReview,
    Entry,
    FormatError,
    IndependentReview,
    Kind,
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


def independent(
    head: str = HEAD, *, p0: int = 0, p1: int = 0, p2: int = 0, number: int = 1
) -> IndependentReview:
    return IndependentReview(head, Lane.CODEX, number, p0, p1, p2)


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
    #: 読めないことにする物（`runs`・`head`・`log`）。
    unreadable: frozenset[str] = frozenset()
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

    def _read(self, what: str) -> None:
        if what in self.unreadable:
            raise Unreadable(f"{what} を読めない")

    def main_head(self) -> str:
        self._read("head")
        return MAIN

    def main_runs(self) -> tuple[MainRun, ...]:
        self._read("runs")
        return self.runs

    def job_log(self, job: int) -> str:
        self._read("log")
        return self.logs[job]

    def post_comment(self, number: int, body: str) -> str:
        self.posted.append((number, body))
        return "https://github.com/o/r/pull/700#issuecomment-1"


NORMAL, FIXES_MAIN = MainRule(), MainRule(fixes_main=True)


def run(
    github: FakeGitHub,
    scene: Scene = Scene.RESERVATION,
    main: MainRule = NORMAL,
    now: datetime = NOW,
) -> Report:
    return judge(github, NUMBER, scene=scene, main=main, clock=lambda: now)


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


def test_reservation_received_after_its_own_record_is_not_used() -> None:
    listed = [*REVIEWED, comment(reservation(hours(1)), hours(2))]
    assert run(FakeGitHub(listed=listed)).row is Row.LAPSED


@pytest.mark.parametrize("received", [hours(2), hours(3)])
def test_a_reservation_is_replaced_only_by_a_newer_reply(received: datetime) -> None:
    """同じか古い受けた時刻での書き直しは使わない（後から起きた変化を、前からの物にしない）。"""
    listed = [
        *REVIEWED,
        comment(reservation(hours(2)), hours(2)),
        comment(reservation(received), hours(1)),
    ]
    assert run(FakeGitHub(listed=listed)).row is Row.LAPSED


def test_a_reply_older_than_the_record_of_a_cancellation_is_not_used() -> None:
    """無効になった時刻を早く書いても、その記録を書いた時刻より前の返信は使えない。"""
    listed = [
        *REVIEWED,
        comment(Cancellation(hours(5), CancelReason.CHECK_FAILED), hours(2)),
        comment(reservation(hours(3)), hours(1)),
    ]
    assert run(FakeGitHub(listed=listed)).row is Row.LAPSED


def broken(record: Record, at: datetime, *, edited: datetime | None = None) -> Comment:
    """種類は読めるが、ツールの書いた文と違う記録。"""
    return comment(render(record).replace("（道具", "（手で"), at, edited=edited)


def test_an_unreadable_cancellation_still_cancels() -> None:
    cancel = broken(Cancellation(hours(2), CancelReason.HUMAN), hours(2))
    first = comment(reservation(hours(3)), hours(3))
    again = comment(reservation(hours(2.5)), hours(1))
    assert run(FakeGitHub(listed=[*REVIEWED, first, cancel])).row is Row.LAPSED
    assert run(FakeGitHub(listed=[*REVIEWED, first, cancel, again])).row is Row.LAPSED


def test_a_reservation_written_by_hand_can_be_written_again() -> None:
    """ツールで書く前の、書式の誤りだけの記録は、同じ返信の時刻で書き直せる。"""
    wrong = broken(reservation(), hours(1))
    again = comment(reservation(), hours(0.5))
    assert run(FakeGitHub(listed=[*REVIEWED, wrong])).row is Row.RECORD
    assert run(FakeGitHub(listed=[*REVIEWED, wrong, again])).row is Row.READY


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
    # 種類も読めない記録は、取り消しかもしれないので、予約を残さない。
    unknown = kind in {"JSON が壊れた", "知らない版"}
    assert report.row is (Row.LAPSED if unknown else Row.RECORD)
    assert 1 in failed(report)


@pytest.mark.parametrize("make", [comment, broken])
def test_an_edited_reservation_needs_a_newer_reply(make: Callable[..., Comment]) -> None:
    """編集されると元の中身が分からないので、同じ返信では書き直せない。"""
    edited = make(reservation(hours(3)), hours(3), edited=hours(2))
    same = comment(reservation(hours(3)), hours(1))
    before_edit = comment(reservation(hours(2.5)), hours(1))
    newer = comment(reservation(hours(1)), hours(1))
    assert run(FakeGitHub(listed=[*REVIEWED, edited])).row is Row.LAPSED
    assert run(FakeGitHub(listed=[*REVIEWED, edited, same])).row is Row.LAPSED
    assert run(FakeGitHub(listed=[*REVIEWED, edited, before_edit])).row is Row.LAPSED
    assert run(FakeGitHub(listed=[*REVIEWED, edited, newer])).row is Row.READY


def test_an_edited_review_record_can_be_written_again() -> None:
    edited = comment(independent(), hours(3), edited=hours(2.5))
    design = comment(conformance(), hours(2))
    github = FakeGitHub(listed=[edited, design])
    assert run(github, Scene.ORDINARY).row is Row.RECORD
    github = FakeGitHub(listed=[edited, design, comment(independent(), hours(1))])
    assert run(github, Scene.ORDINARY).row is Row.READY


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
    assert (report.row, failed(report)) == (Row.LIST_CHANGED, {3})
    assert run(FakeGitHub(pulls=list(pulls), listed=listed), Scene.ORDINARY).row is Row.READY


@pytest.mark.parametrize("line", ["全部=1,2,3 未回答=なし", "全部=1 未回答=なし"])
def test_a_conformance_review_of_another_list_does_not_count(line: str) -> None:
    """コミットが同じでも、見た後に仮置きの一覧が変わったら、設計適合レビューはやり直す。"""
    report = run(FakeGitHub(pulls=with_line(f"仮置きの一覧: {line}")), Scene.ORDINARY)
    assert (report.row, failed(report)) == (Row.LIST_CHANGED, {5})


def test_a_list_that_changed_before_the_reservation_keeps_it() -> None:
    """予約が今の一覧に対する物なら、足りないのは今の一覧を見たレビューだけ。予約は残る。"""
    pulls = with_line("仮置きの一覧: 全部=1,2,3 未回答=なし")
    listed = [*REVIEWED, comment(reservation(provisional=("1", "2", "3")), hours(1))]
    report = run(FakeGitHub(pulls=pulls, listed=listed))
    assert (report.row, failed(report)) == (Row.RECORD, {5})


@pytest.mark.parametrize("wrong", [[], [broken(reservation(), hours(1))]])
def test_a_missing_or_malformed_reservation_is_kept_whatever_list_was_reviewed(
    wrong: list[Comment],
) -> None:
    """予約の記録の書き漏れ・書式の誤りは、予約を残して直す。一覧の違いは、予約を読めてから見る。"""
    pulls = with_line("仮置きの一覧: 全部=1,2,3 未回答=なし")
    report = run(FakeGitHub(pulls=pulls, listed=[*REVIEWED, *wrong]))
    assert (report.row, failed(report)) == (Row.RECORD, {1, 5})


def test_an_item_added_and_removed_after_the_reservation_still_voids_it() -> None:
    """増えた仮置きを一覧から消しても、増えた後の一覧を見た記録が残っていれば、予約は戻らない。"""
    listed = [
        *REVIEWED,
        comment(reservation(), hours(1)),
        comment(conformance(provisional=("1", "2", "3")), hours(0.8)),
        comment(conformance(), hours(0.5)),
    ]
    report = run(FakeGitHub(listed=listed))
    assert (report.row, failed(report)) == (Row.LIST_CHANGED, {3})


def test_answering_the_items_does_not_void_the_conformance_review() -> None:
    github = FakeGitHub(pulls=with_line("仮置きの一覧: 全部=2,1 未回答=なし"))
    assert run(github, Scene.ORDINARY).row is Row.READY


def test_a_provisional_item_that_vanished_voids_the_reservation() -> None:
    report = run(FakeGitHub(pulls=with_line("仮置きの一覧: 全部=1 未回答=なし")))
    assert (report.row, failed(report)) == (Row.LIST_CHANGED, {3, 5})


@pytest.mark.parametrize(
    "line",
    [
        "",
        "仮置きの一覧: なし",
        "仮置きの一覧: 全部=1〜3 未回答=なし",
        "仮置きの一覧: 全部=39-54 未回答=なし",
        "仮置きの一覧: 全部=1,3-5 未回答=なし",
        "仮置きの一覧: 全部=A1-A5 未回答=なし",
        "仮置きの一覧: 全部=A1-5 未回答=なし",
        "仮置きの一覧: 全部=D54-1 未回答=なし",
        "仮置きの一覧: 全部=1..5 未回答=なし",
        "仮置きの一覧: 全部=1- 未回答=なし",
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
    [
        ProvisionalList((), ()),
        ProvisionalList(("1", "A2Q1", "7a"), ("A2Q1",)),
    ],
)
def test_provisional_line_round_trips(items: ProvisionalList) -> None:
    assert parse_provisional(f"x\n{render_provisional(items)}\ny") == items


# --- 条件 4・5: 2 つのレビュー --------------------------------------------------------------


def test_a_conformance_review_of_an_older_commit_does_not_count() -> None:
    listed = [comment(independent(), hours(3)), comment(conformance(OLD), hours(2))]
    report = run(FakeGitHub(listed=listed), Scene.ORDINARY)
    assert (report.row, failed(report)) == (Row.RECORD, {5})


@pytest.mark.parametrize("scene", list(Scene))
def test_fixes_after_a_clean_independent_review_do_not_need_another_round(scene: Scene) -> None:
    """重大な指摘 0 件の後の直しでは、独立レビューをやり直さない（方針 §4.6 の規則4）。直しだけかは
    ツールに分からないので、司令塔が確かめることとして出す。"""
    listed = [
        comment(independent(OLD), hours(4)),
        comment(conformance(OLD, p1=1, fixes=1), hours(3)),
        comment(conformance(), hours(2)),
        comment(reservation(), hours(1)),
    ]
    report = run(FakeGitHub(listed=listed), scene)
    assert report.row is Row.READY
    (note,) = next(item.notes for item in report.conditions if item.number == 4)
    assert OLD in note
    assert "司令塔が確かめる" in note


def test_nothing_is_left_to_check_when_the_independent_review_saw_the_final_commit() -> None:
    report = run(FakeGitHub(), Scene.ORDINARY)
    assert next(item.notes for item in report.conditions if item.number == 4) == ()


def test_serious_findings_need_another_round_even_after_they_are_fixed() -> None:
    """重大な指摘が 1 件でもあれば、直した後にもう 1 巡が要る。"""
    listed = [comment(independent(OLD, p1=1), hours(3)), comment(conformance(), hours(2))]
    report = run(FakeGitHub(listed=listed), Scene.ORDINARY)
    assert (report.row, failed(report)) == (Row.OTHER, {4})


@pytest.mark.parametrize(
    ("second", "row"),
    [
        (independent(OLD, number=2), Row.RECORD),  # 直す前の版をもう一度見た 0 件
        (independent(HEAD, number=2), Row.READY),  # 直した版を見た 0 件
        (independent(OLD, number=1), Row.READY),  # 同じ巡の分類の書き直し
    ],
)
def test_a_clean_round_must_have_seen_the_fix(second: IndependentReview, row: Row) -> None:
    listed = [
        comment(independent(OLD, p1=1), hours(4)),
        comment(second, hours(3)),
        comment(conformance(), hours(2)),
    ]
    assert run(FakeGitHub(listed=listed), Scene.ORDINARY).row is row


def test_a_reused_round_number_does_not_hide_a_finding_on_a_new_commit() -> None:
    """作り直しの後に番号を 1 から付け直しても、別のコミットを見た巡は新しい巡として読む。"""
    listed = [
        comment(independent("c" * 40, p1=1), hours(5)),
        comment(independent(OLD, number=2), hours(4)),
        comment(independent(p1=1), hours(3)),
        comment(conformance(), hours(2)),
    ]
    report = run(FakeGitHub(listed=listed), Scene.ORDINARY)
    assert (report.row, failed(report)) == (Row.OTHER, {4})


def test_correcting_the_commit_of_an_earlier_round_does_not_hide_a_later_finding() -> None:
    listed = [
        comment(independent("c" * 40), hours(5)),
        comment(independent(p1=1, number=2), hours(4)),
        comment(independent(OLD), hours(3)),
        comment(conformance(), hours(2)),
    ]
    report = run(FakeGitHub(listed=listed), Scene.ORDINARY)
    assert (report.row, failed(report)) == (Row.RECORD, {4})


def test_every_pass_has_a_clean_round_after_every_serious_one() -> None:
    """記録を 4 つまで並べたすべての形で、通るのは、重大な指摘の巡のどれよりも後・番号も上・別の
    コミットの 0 件の巡があるときだけ（同じ番号・同じコミットは、新しい方の中身を元の所で読む）。"""
    choices = [(number, head, p1) for number in (1, 2, 3) for head in (OLD, HEAD) for p1 in (0, 1)]
    passed = 0
    for length in (1, 2, 3, 4):
        for rows in itertools.product(choices, repeat=length):
            last = {(number, head): p1 for number, head, p1 in rows}
            order = list(dict.fromkeys((number, head) for number, head, _ in rows))
            serious = [key for key in order if last[key]]
            clean = [key for key in order if not last[key]]
            expected = any(
                all(
                    order.index(bad) < order.index(good) and bad[0] < good[0] and bad[1] != good[1]
                    for bad in serious
                )
                for good in clean
            )
            at = hours(1)
            rounds = judge_module._rounds(
                [
                    Entry(at, at, Kind.INDEPENDENT, independent(head, p1=p1, number=number))
                    for number, head, p1 in rows
                ]
            )
            assert (judge_module._independent_problem(rounds) is None) is expected, rows
            passed += expected
    assert passed


def test_writing_the_same_round_again_is_said(capsys: pytest.CaptureFixture[str]) -> None:
    args = ["review", "--pr", str(NUMBER), "--head", HEAD, "--lane", "codex", "--round", "1"]
    counts = ["--p0", "0", "--p1", "0", "--p2", "0"]
    assert call(FakeGitHub(), *args, *counts) == 0
    assert "書き直しとして読む" in capsys.readouterr().out
    args[-1] = "2"
    assert call(FakeGitHub(), *args, *counts) == 0
    assert "書き直しとして読む" not in capsys.readouterr().out


def test_rewriting_an_earlier_round_does_not_hide_a_later_finding() -> None:
    listed = [
        comment(independent(OLD, p1=1), hours(5)),
        comment(independent(p1=1, number=2), hours(4)),
        comment(independent(OLD), hours(3)),
        comment(conformance(), hours(2)),
    ]
    report = run(FakeGitHub(listed=listed), Scene.ORDINARY)
    assert (report.row, failed(report)) == (Row.OTHER, {4})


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
        assert run(github, scene, FIXES_MAIN).row is row


def test_a_pr_that_fixes_main_does_not_need_the_main_result() -> None:
    pull = replace(PULL, labels=frozenset({"ci-full"}))
    github = FakeGitHub(pulls=[pull], runs=(), logs={1: FULL})
    assert run(github, main=FIXES_MAIN).row is Row.READY


def test_the_acknowledgement_changes_nothing_while_main_passes() -> None:
    assert run(FakeGitHub(), Scene.ORDINARY, MainRule(acknowledged_run=10)).row is Row.READY


def test_the_log_of_the_newest_run_is_read() -> None:
    checks = (
        check(CI, started=LATE, job=2),
        check(CI, "CANCELLED", started=EARLY, job=1),
        check(LEDGER, job=3),
    )
    pull = replace(PULL, labels=frozenset({"ci-full"}), checks=checks)
    github = FakeGitHub(pulls=[pull], runs=BROKEN_MAIN, logs={1: FULL, 2: NARROW})
    assert run(github, main=FIXES_MAIN).row is Row.RECORD


def test_a_log_without_the_range_line_is_unreadable() -> None:
    pull = replace(PULL, labels=frozenset({"ci-full"}))
    log = '2026-12-24T10:00:00.0Z echo "全部の実行にする: PR にラベル ci-full が付いている"\n'
    github = FakeGitHub(pulls=[pull], runs=BROKEN_MAIN, logs={1: log})
    with pytest.raises(Unreadable, match="テストの範囲"):
        run(github, main=FIXES_MAIN)


def test_the_full_run_is_checked_only_after_ci_passes() -> None:
    pull = replace(PULL, checks=(check(CI, "", status="IN_PROGRESS"), check(LEDGER)))
    github = FakeGitHub(pulls=[pull], runs=BROKEN_MAIN)
    assert run(github, main=FIXES_MAIN).row is Row.CI_PENDING


def test_acknowledged_main_failure_needs_a_full_run() -> None:
    for log, row in ((FULL, Row.READY), (NARROW, Row.MAIN_FAILED)):
        github = FakeGitHub(runs=BROKEN_MAIN, logs={1: log})
        assert run(github, Scene.ORDINARY, MainRule(acknowledged_run=10)).row is row


def test_the_acknowledgement_covers_only_the_failure_the_human_knew() -> None:
    """答えの後に別の実行が落ちたら、その落ちは人間が知らない。"""
    runs = (main_run(11, "failure"), main_run(10, "failure"))
    github = FakeGitHub(runs=runs, logs={1: FULL})
    report = run(github, Scene.ORDINARY, MainRule(acknowledged_run=10))
    assert (report.row, failed(report)) == (Row.OTHER, {7})


@pytest.mark.parametrize("scene", list(Scene))
@pytest.mark.parametrize(
    "github",
    [
        FakeGitHub(runs=()),
        FakeGitHub(runs=(main_run(1, "cancelled"),)),
        FakeGitHub(unreadable=frozenset({"runs"})),
        FakeGitHub(unreadable=frozenset({"head"})),
    ],
)
def test_a_missing_main_result_never_passes(github: FakeGitHub, scene: Scene) -> None:
    """main の終わった結果が無い・読めないときは、合格にしない（D54 の仮置き 45）。"""
    with pytest.raises(Unreadable):
        run(github, scene)


def test_a_failure_is_read_even_when_the_head_of_main_is_not() -> None:
    github = FakeGitHub(runs=BROKEN_MAIN, logs={1: FULL}, unreadable=frozenset({"head"}))
    report = run(github, Scene.ORDINARY)
    assert (report.row, failed(report)) == (Row.MAIN_FAILED, {7})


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


def checked(github: FakeGitHub, capsys: pytest.CaptureFixture[str], *extra: str) -> dict[str, Any]:
    call(github, "check", "--pr", str(NUMBER), "--scene", "reservation", "--json", *extra)
    return payload(capsys)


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
        (FakeGitHub(pulls=with_line("仮置きの一覧: 全部=1,2,3 未回答=3")), 5, "LIST_CHANGED"),
        (FakeGitHub(pulls=[replace(PULL, branch="runner/exec")]), 6, "NOT_COVERED"),
    ]
    for github, code, row in cases:
        args = ("check", "--pr", str(NUMBER), "--scene", "reservation", "--json")
        assert call(github, *args) == code
        data = payload(capsys)
        assert (data["row"], data["exit_code"]) == (row, code)
        assert data["next"]


CANCELLED = comment(Cancellation(hours(0.5), CancelReason.HUMAN), hours(0.5))
FAILED_CI = replace(PULL, checks=(check(CI, "FAILURE"), check(LEDGER)))
RUNNING_CI = replace(PULL, checks=(check(CI, "", status="IN_PROGRESS"), check(LEDGER)))
ASK = "落ちた条件を添えて merge を問う"
FIX_FIRST = "先に直して push し、設計適合レビューをやり直してから merge を問う"
MAIN_BLOCKS = "main が直るまで merge を問わない"


@pytest.mark.parametrize(
    ("pull", "log", "included", "excluded"),
    [
        # CI の落ち・main とのぶつかりは、main の落ちより先に直す。
        (FAILED_CI, FULL, FIX_FIRST, MAIN_BLOCKS),
        (replace(PULL, mergeable="CONFLICTING"), NARROW, FIX_FIRST, MAIN_BLOCKS),
        (PULL, NARROW, MAIN_BLOCKS, ASK),
        (PULL, FULL, ASK, MAIN_BLOCKS),
    ],
)
def test_the_next_action_after_a_lapse_says_what_comes_first(
    pull: Pull, log: str, included: str, excluded: str, capsys: pytest.CaptureFixture[str]
) -> None:
    listed = [*REVIEWED, comment(reservation(), hours(1)), CANCELLED]
    github = FakeGitHub(pulls=[pull], listed=listed, runs=BROKEN_MAIN, logs={1: log})
    data = checked(github, capsys)
    # 結果の行と終了コードは変わらない。
    assert (data["row"], data["exit_code"]) == ("LAPSED", 5)
    assert data["next"].startswith("予約を外")
    assert included in data["next"]
    assert excluded not in data["next"]


@pytest.mark.parametrize("github", [FakeGitHub(pulls=[RUNNING_CI]), FakeGitHub(logs={1: "x"})])
def test_an_unknown_test_range_is_said_while_main_fails(
    github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    """CI のログをまだ読めない・行が無いときは、絞った PR なら問わないことを添える。"""
    github.listed = [*REVIEWED, comment(reservation(), hours(1)), CANCELLED]
    github.runs = BROKEN_MAIN
    data = checked(github, capsys)
    assert (data["row"], data["exit_code"]) == ("LAPSED", 5)
    assert ASK in data["next"]
    assert "CI のログから読めない" in data["next"]


def test_running_ci_alone_does_not_delay_the_question(capsys: pytest.CaptureFixture[str]) -> None:
    listed = [*REVIEWED, comment(reservation(), hours(1)), CANCELLED]
    data = checked(FakeGitHub(pulls=[RUNNING_CI], listed=listed), capsys)
    assert data["next"] == f"予約を外し（命令 cancel で記録する）、{ASK}"


def test_a_pr_that_fixes_main_waits_for_the_full_run(capsys: pytest.CaptureFixture[str]) -> None:
    """落ちた main を直す PR は、全部の実行の合格を見てから問う（方針 §7.1）。"""
    listed = [*REVIEWED, comment(reservation(), hours(1)), CANCELLED]
    labelled = replace(PULL, labels=frozenset({"ci-full"}))
    for pull, waits in ((replace(RUNNING_CI, labels=labelled.labels), True), (labelled, False)):
        github = FakeGitHub(pulls=[pull], listed=listed, runs=BROKEN_MAIN, logs={1: FULL})
        data = checked(github, capsys, "--fixes-main")
        assert data["row"] == "LAPSED"
        assert ("全部の実行の合格を見てから" in data["next"]) is waits


def test_a_changed_list_also_says_what_comes_first(capsys: pytest.CaptureFixture[str]) -> None:
    pull = replace(FAILED_CI, body="仮置きの一覧: 全部=1,2,3 未回答=なし")
    data = checked(FakeGitHub(pulls=[pull]), capsys)
    assert (data["row"], data["exit_code"]) == ("LIST_CHANGED", 5)
    assert FIX_FIRST in data["next"]
    assert "一覧に戻" in data["next"]


@pytest.mark.parametrize("labels", ["1,1,2", "1,2,", "1-2", "", "1, 2"])
def test_a_record_that_could_not_be_read_back_is_not_written(labels: str) -> None:
    """番号の重なり・使えない字は、書く前に断る（書いた後では、自分で読めない記録になる）。"""
    counts = ("--p0", "0", "--p1", "0", "--p2", "0", "--fixes", "0", "--provisional", labels)
    for body in ("仮置きの一覧: 全部=1,2 未回答=なし", "仮置きの一覧: 全部=1 未回答=なし"):
        github = FakeGitHub(pulls=[replace(PULL, body=body)], listed=[])
        given = ("--pr", str(NUMBER), "--head", HEAD[:10])
        assert call(github, "conformance", *given, *counts) == 5
        assert reserve(github, AT_ELEVEN, labels=labels) == 5
        assert github.posted == []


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
        ["--main-failure-acknowledged", "10"],
        ["--fixes-main", "--main-failure-acknowledged", "10"],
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
    seen = ("--provisional", "1,2")
    assert call(github, "conformance", *pr, *counts, *seen, "--fixes", "0") == 0
    assert reserve(github, "2026-12-24T20:00:00+09:00") == 0
    github.listed = [
        comment(body, hours(3 - index)) for index, (_, body) in enumerate(github.posted)
    ]
    assert run(github).row is Row.READY
    assert call(github, "cancel", *pr, "--at", "2026-12-24T11:30:00Z", "--reason", "human") == 0
    github.listed.append(comment(github.posted[-1][1], hours(0.5)))
    assert run(github).row is Row.LAPSED


AT_ELEVEN = "2026-12-24T11:00:00Z"


def reserve(
    github: FakeGitHub, received: str, *extra: str, head: str = HEAD, labels: str = "1,2"
) -> int:
    given = ("--received-at", received, "--head", head[:10], "--provisional", labels)
    return call(github, "reserve", "--pr", str(NUMBER), *given, *extra)


def write_back(github: FakeGitHub, at: datetime) -> None:
    """書いた記録を、PR のコメントとして読めるようにする。"""
    github.listed.append(comment(github.posted[-1][1], at))


def test_writing_a_reservation_again_does_not_hide_an_added_item(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """予約の後に仮置き 3 が増えた。同じ返信の時刻では、番号を足しても足さなくても書き直せない。"""
    pulls = with_line("仮置きの一覧: 全部=1,2,3 未回答=なし")
    seen = comment(conformance(provisional=("1", "2", "3")), hours(0.5))
    github = FakeGitHub(pulls=pulls, listed=[*REVIEWED, comment(reservation(), hours(1)), seen])
    for labels in ("1,2,3", "1,2"):
        assert reserve(github, AT_ELEVEN, labels=labels) == 5
    assert reserve(github, "2026-12-24T10:00:00Z", labels="1,2,3") == 5
    assert "新しい返信" in capsys.readouterr().err
    assert github.posted == []
    assert run(github).row is Row.LIST_CHANGED


def test_a_reservation_written_late_records_what_the_human_saw(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """書き漏れた予約を後から書く。予約の後に増えた仮置きは、増えた物として残る。"""
    pulls = with_line("仮置きの一覧: 全部=1,2,3 未回答=なし")
    seen = comment(conformance(provisional=("1", "2", "3")), hours(0.5))
    github = FakeGitHub(pulls=pulls, listed=[*REVIEWED, seen])
    assert reserve(github, AT_ELEVEN, head=OLD) == 0
    assert "この予約は有効にならない" in capsys.readouterr().out
    assert render(reservation(head=OLD)) == github.posted[-1][1]
    write_back(github, hours(0.1))
    assert run(github).row is Row.LIST_CHANGED


def test_a_push_after_the_reservation_does_not_void_it() -> None:
    github = FakeGitHub(listed=list(REVIEWED))
    assert reserve(github, AT_ELEVEN, head=OLD) == 0
    write_back(github, hours(0.9))
    assert run(github).row is Row.READY


@pytest.mark.parametrize(
    "earlier",
    [
        comment(Cancellation(hours(1), CancelReason.HUMAN), hours(1)),
        comment(Cancellation(hours(3), CancelReason.RECORD_ERROR), hours(0.5)),
        comment(reservation(hours(1.5)), hours(1.5), edited=hours(0.5)),
    ],
)
def test_only_a_newer_reply_can_reserve_again(earlier: Comment) -> None:
    github = FakeGitHub(listed=[*REVIEWED, earlier])
    assert reserve(github, AT_ELEVEN) == 5
    assert github.posted == []
    assert reserve(github, "2026-12-24T11:45:00Z") == 0


def test_a_conformance_result_of_an_older_list_is_not_written() -> None:
    """見た後に一覧が変わった結果は使えない。書く時の一覧を、見た一覧として記録しない。"""
    pulls = with_line("仮置きの一覧: 全部=1,2,3 未回答=なし")
    github = FakeGitHub(pulls=pulls, listed=[])
    counts = ("--head", HEAD[:7], "--p0", "0", "--p1", "0", "--p2", "0", "--fixes", "0")
    args = ("conformance", "--pr", "700", *counts, "--provisional")
    assert call(github, *args, "1,2") == 5
    assert github.posted == []
    assert call(github, *args, "3,2,1") == 0


def test_dry_run_does_not_write(capsys: pytest.CaptureFixture[str]) -> None:
    github = FakeGitHub(listed=list(REVIEWED))
    assert reserve(github, AT_ELEVEN, "--dry-run") == 0
    assert github.posted == []
    assert render(reservation()) in capsys.readouterr().out


@pytest.mark.parametrize(
    ("github", "received", "code"),
    [
        (FakeGitHub(), "2026-12-24T12:00:01Z", 5),
        (FakeGitHub(), "2026-12-23T12:00:00Z", 5),
        (FakeGitHub(pulls=[replace(PULL, body="行が無い")]), "2026-12-24T11:00:00Z", 5),
        (FakeGitHub(changed=("configs/policies/p.yaml",)), "2026-12-24T09:30:00Z", 5),
        (FakeGitHub(pulls=[replace(PULL, branch="runner/exec")]), "2026-12-24T11:00:00Z", 6),
        (FakeGitHub(pulls=[replace(PULL, state="MERGED")]), "2026-12-24T11:00:00Z", 6),
    ],
)
def test_reservations_that_cannot_be_used_are_not_written(
    github: FakeGitHub, received: str, code: int
) -> None:
    github.listed = list(REVIEWED)
    assert reserve(github, received) == code
    assert github.posted == []


def test_review_of_a_commit_outside_the_pr_is_not_written() -> None:
    github = FakeGitHub()
    counts = ("--p0", "0", "--p1", "0", "--p2", "0", "--fixes", "0", "--provisional", "1,2")
    assert call(github, "conformance", "--pr", "700", "--head", "1234567", *counts) == 5
    assert github.posted == []


def test_times_need_an_offset() -> None:
    with pytest.raises(SystemExit) as stopped:
        reserve(FakeGitHub(), "2026-12-24T11:00:00")
    assert stopped.value.code == 2


def test_provisional_line_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert call(FakeGitHub(), "provisional-line", "--all", "1,2", "--open", "なし") == 0
    assert capsys.readouterr().out == "仮置きの一覧: 全部=1,2 未回答=なし\n"
    assert call(FakeGitHub(), "provisional-line", "--all", "1", "--open", "2") == 5
