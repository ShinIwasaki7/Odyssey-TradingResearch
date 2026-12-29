"""Voyager Research Engine が、持ち主の書き込みとこのリポジトリのブランチの PR
だけで動くことのテスト（D25 §4.7・§6.4 の
2026-12-27 の注記）。

人工の世界（`tests.fixtures.research_runner`）だけで確かめる。本物の GitHub・origin・`runs/` には
触れない。選び方の関数と本物の口は `test_research_runner_github_rows.py`。成績の数値は扱わない。
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.research_runner import (
    CARD_ID,
    QUEUE,
    RAW,
    FakeGitHub,
    FakeIssue,
    FakePr,
    Rig,
    _Crash,
    _kill,
    make_rig,
)
from tests.unit.tools.test_research_runner_merge import (
    _calls,
    _fix_pr,
    _phase,
    _prereg,
    _reasons,
)
from tests.unit.tools.test_research_runner_stall import KINDS, _place, _state, _steps
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import adapters
from tools.ops.research_runner.baseline_state import BaselineRecord, BaselineStore
from tools.ops.research_runner.ports import PrState
from tools.ops.research_runner.runner import Runner
from tools.ops.research_runner.state import StateStore, format_time
from tools.ops.research_runner.step_failure import StepFailures
from tools.ops.research_runner.texts import NOTICE_LABEL, STEP_FAILED_NOTICE_TITLE

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

#: 持ち主でない書き手の印（`None` は印の無い行）。
OTHERS = pytest.mark.parametrize(
    "mark", ["COLLABORATOR", "NONE", None], ids=["共同作業者", "ほかの人と Bot", "印の無い行"]
)
BASELINE = "c_baseline_gbpusd"


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    made = make_rig(tmp_path)
    made.world.put_on_main({QUEUE: RAW})
    return made


def _store(rig: Rig) -> StateStore:
    return StateStore(rig.paths.state_dir)


def _edit_state(rig: Rig, **fields: Any) -> None:
    state = _store(rig).load_global()
    assert state is not None
    for key, value in fields.items():
        setattr(state, key, value)
    _store(rig).save_global(state)


def _global_reasons(rig: Rig) -> list[str]:
    return [item["reason"] for item in rig.state()["reasons"]]


def _weekly(rig: Rig) -> FakeIssue:
    return rig.world.issues[int(rig.state()["weekly_issue"])]


def _card_stop(rig: Rig) -> FakeIssue:
    """事前登録の PR の検査が 2 回落ちて止まったカードの、問いの issue。"""
    pull = _prereg(rig)
    pull.ci_ok = False
    _steps(rig, 2)
    assert _phase(rig) == "C13" and _reasons(rig) == {"CI_FAILED"}
    return rig.world.issue_for("CI_FAILED")


def _global_stop(rig: Rig) -> FakeIssue:
    """「止めて」による全体の停止の、問いの issue。"""
    rig.step()
    rig.world.answer(_weekly(rig).number, "止めて")
    rig.step()
    assert _global_reasons(rig) == ["HUMAN_PAUSE"]
    return rig.world.issue_for("HUMAN_PAUSE")


def _baseline_question(rig: Rig) -> FakeIssue:
    """比較の基準を作れないときの問い（B4）の issue。"""
    rig.step()
    number = rig.github.create_issue(title="比較の基準の問い", body="", label="runner-stop")
    record = BaselineRecord(BASELINE, {"symbol": "GBPUSD"}, phase="B4", issue=number)
    BaselineStore(rig.paths.state_dir / "baselines").save(record)
    return rig.world.issues[number]


def _declined(rig: Rig) -> bool:
    record = BaselineStore(rig.paths.state_dir / "baselines").load(BASELINE)
    assert record is not None
    return record.declined


#: 番号の答えを読む 3 つの場所（問いを作る・答えの前の様子・答え「2」の後の様子）。
QUESTIONS: dict[str, tuple[Callable[[Rig], FakeIssue], Callable[[Rig], object], object, object]] = {
    "カードの止まり": (_card_stop, lambda rig: rig.card(CARD_ID)["outcome"], None, "CI_FAILED"),
    "全体の停止": (_global_stop, _global_reasons, ["HUMAN_PAUSE"], []),
    "比較の基準": (_baseline_question, _declined, False, True),
}
ASKED = pytest.mark.parametrize("place", QUESTIONS)


# --- コメント: 持ち主の答えだけが Voyager Research Engine を動かす --------------------------------


@OTHERS
@ASKED
def test_only_a_number_written_by_the_owner_is_an_answer(
    rig: Rig, place: str, mark: str | None
) -> None:
    ask, seen, before, after = QUESTIONS[place]
    issue = ask(rig)
    at = rig.state()["last_human_answer_at"]
    rig.world.answer(issue.number, "2", association=mark)
    _steps(rig, 2)
    assert seen(rig) == before and not issue.closed
    assert rig.state()["last_human_answer_at"] == at
    rig.world.answer(issue.number, "2")
    rig.step()
    assert seen(rig) == after and issue.closed
    assert rig.state()["last_human_answer_at"] != at


@OTHERS
@pytest.mark.parametrize("body", ["止めて", f"止めて {CARD_ID}"])
def test_only_a_stop_word_written_by_the_owner_stops(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, body: str, mark: str | None
) -> None:
    monkeypatch.setattr(Runner, "_schedule", lambda self, ctx: None)  # 起動待ちに置いておく
    _steps(rig, 3)
    assert _phase(rig) == "C3"
    weekly = _weekly(rig)
    rig.world.answer(weekly.number, body, association=mark)
    count = len(weekly.comments)
    _steps(rig, 2)
    assert _global_reasons(rig) == [] and _phase(rig) == "C3"
    assert len(weekly.comments) == count  # 返しも書かない
    rig.world.answer(weekly.number, body)
    rig.step()
    everything = body == "止めて"
    assert _global_reasons(rig) == (["HUMAN_PAUSE"] if everything else [])
    assert _phase(rig) == ("C3" if everything else "C13")


# --- 直してから読むコメントが 1 件混ざっていても、1 歩は最後まで進み、持ち主の書き込みが効く ------


@pytest.fixture
def raw_comments(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """コメントだけは、`gh` の応答の文字列を本物の読み口（`GhGitHub.comments`）で読む。本文の `@`
    は、JSON に無い書き方 `\\^` で届く。"""

    def run(args: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        assert args[:3] == ["gh", "api", "--paginate"] and args[3].endswith("/comments")
        issue = rig.world.issues[int(args[3].split("/")[-2])]
        out = json.dumps([one.row() for one in issue.comments]).replace("@", r"\^")
        return subprocess.CompletedProcess(args, 0, out.encode(), b"")

    monkeypatch.setattr(adapters, "_run", run)
    monkeypatch.setattr(rig.github, "comments", adapters.GhGitHub(rig.paths.repo).comments)


def _step_to_the_end(rig: Rig) -> None:
    rig.step()
    assert rig.state()["last_step_at"] == format_time(rig.clock.now())


MIXED = pytest.mark.parametrize("mark", ["NONE", "OWNER"], ids=["ほかの人の物", "持ち主の物"])


@pytest.mark.usefixtures("raw_comments")
@MIXED
@ASKED
def test_a_number_works_next_to_a_comment_that_is_fixed_before_reading(
    rig: Rig, place: str, mark: str
) -> None:
    ask, seen, before, after = QUESTIONS[place]
    issue = ask(rig)
    rig.world.answer(issue.number, "@ 1", association=mark)
    _step_to_the_end(rig)
    assert seen(rig) == before and not issue.closed
    rig.world.answer(issue.number, "2")
    _step_to_the_end(rig)
    assert seen(rig) == after and issue.closed


@pytest.mark.usefixtures("raw_comments")
@MIXED
def test_a_stop_word_works_next_to_a_comment_that_is_fixed_before_reading(
    rig: Rig, mark: str
) -> None:
    rig.step()
    weekly = _weekly(rig)
    rig.world.answer(weekly.number, "@ 止めて", association=mark)
    _step_to_the_end(rig)
    assert _global_reasons(rig) == []
    rig.world.answer(weekly.number, "止めて")
    _step_to_the_end(rig)
    assert _global_reasons(rig) == ["HUMAN_PAUSE"]


# --- 読んだ印: 印のコメントが一覧に無くても、その後を読み、二度は読まない -------------------------


@ASKED
def test_an_answer_is_read_after_the_marked_comment_was_deleted(rig: Rig, place: str) -> None:
    ask, seen, before, after = QUESTIONS[place]
    issue = ask(rig)
    memo = rig.world.answer(issue.number, "見ました")
    rig.step()  # 読んだ印はこのコメントを指す
    issue.comments.remove(memo)
    rig.step()
    assert seen(rig) == before
    rig.world.answer(issue.number, "2")
    rig.step()
    assert seen(rig) == after and issue.closed


def test_a_stop_word_is_read_once_even_after_the_marked_comment_was_deleted(rig: Rig) -> None:
    issue = _global_stop(rig)
    weekly = _weekly(rig)
    memo = rig.world.answer(weekly.number, "見ました")
    rig.world.answer(issue.number, "2")  # 続ける
    rig.step()
    assert _global_reasons(rig) == []
    assert rig.state()["weekly_seen_comment"] == memo.identifier
    weekly.comments.remove(memo)
    _steps(rig, 2)
    assert _global_reasons(rig) == []  # 前の「止めて」を二度読まない
    rig.world.answer(weekly.number, "止めて")
    rig.step()
    assert _global_reasons(rig) == ["HUMAN_PAUSE"]


def test_a_mark_on_a_comment_that_is_not_the_owners_does_not_hide_later_answers(rig: Rig) -> None:
    issue, weekly = _card_stop(rig), _weekly(rig)
    card = _store(rig).load_card(CARD_ID)
    other = rig.world.answer(issue.number, "見ました", association="NONE")
    card.reasons[0].seen_comment = other.identifier
    _store(rig).save_card(card)
    other = rig.world.answer(weekly.number, "見ました", association="NONE")
    _edit_state(rig, weekly_seen_comment=other.identifier)
    rig.world.answer(issue.number, "2")
    rig.world.answer(weekly.number, "止めて")
    rig.step()
    assert rig.card(CARD_ID)["outcome"] == "CI_FAILED" and issue.closed
    assert _global_reasons(rig) == ["HUMAN_PAUSE"]


def test_a_mark_that_is_not_a_number_fails_the_step_instead_of_skipping(rig: Rig) -> None:
    rig.step()
    rig.world.answer(_weekly(rig).number, "止めて")
    _edit_state(rig, weekly_seen_comment="c12")
    with pytest.raises(ToolFailure, match="数字でない"):
        rig.step()
    assert _global_reasons(rig) == [] and rig.state()["weekly_seen_comment"] == "c12"


# --- PR: このリポジトリのブランチ・main 向きの物だけを使う ----------------------------------------


PREREG = f"runner/prereg-{CARD_ID}-v1"


def _other_pr(rig: Rig, **fields: Any) -> FakePr:
    """ブランチの名前が事前登録の PR と同じ、開いた別の PR。"""
    world = rig.world
    number = next(world.numbers)
    commit = world.derive(world.main, {"x/other.txt": b"x"})
    now = world.clock.now()
    world.prs[number] = FakePr(
        number, PREREG, "題", "本文", commit, world.main, created_at=now, **fields
    )
    return world.prs[number]


@pytest.mark.parametrize(
    "fields", [{"fork": True}, {"target": "develop"}], ids=["ほかのリポジトリ", "向き先が違う"]
)
def test_a_pr_with_only_the_same_branch_name_is_not_used(rig: Rig, fields: dict[str, Any]) -> None:
    other = _other_pr(rig, **fields)
    rig.step()
    own = rig.world.prs[int(rig.card(CARD_ID)["pr"]["number"])]
    assert own is not other and own.branch == other.branch
    rig.step()
    assert own.state is PrState.MERGED and _phase(rig) in {"C3", "C4"}
    assert _calls(rig, other.number) == [] and other.state is PrState.OPEN


def test_the_runner_finds_its_pr_again_after_a_crash(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR を作った直後に止まった後は、同じブランチの開いた PR を使う（2 本目は GitHub が断る）。"""
    other = _other_pr(rig, fork=True)
    create = FakeGitHub.create_pr
    with _kill(monkeypatch) as kill:

        def create_then_stop(self: FakeGitHub, **fields: Any) -> int:
            create(self, **fields)
            kill()
            raise AssertionError

        monkeypatch.setattr(FakeGitHub, "create_pr", create_then_stop)
        with pytest.raises(_Crash):
            rig.step()
    (own,) = [pr for pr in rig.world.prs.values() if pr.branch == PREREG and pr is not other]
    rig.step()
    assert rig.card(CARD_ID)["pr"]["number"] == own.number
    assert len([pr for pr in rig.world.prs.values() if pr.branch == PREREG]) == 2


@pytest.mark.parametrize("state", [PrState.OPEN, PrState.CLOSED, PrState.MERGED])
@pytest.mark.parametrize("kind", [*KINDS, "fix"])
def test_a_known_pr_from_another_repository_is_a_tool_failure(
    rig: Rig, kind: str, state: PrState
) -> None:
    """開いている・閉じられた・merge されたのどれとも読まない（merge も頼まない）。`fix` は関所 1 の
    PR で、最終検証の予約も「人間が断った」も付かない。"""
    pull = _fix_pr(rig) if kind == "fix" else _place(rig, kind)
    pull.merge_refusal, pull.fork, pull.state = None, True, state
    _steps(rig, 2)
    assert _calls(rig, pull.number) == [] and pull.state is state
    if kind in {"exec", "cards"}:  # 次の 1 歩でまた読む（止まらず、問いも出ない）
        assert rig.state()[f"{kind}_pr"]["number"] == pull.number
        assert _global_reasons(rig) == [] and _reasons(rig) == set()
    else:  # 1 回やり直して、だめなら止めて問う（今までのツールの失敗と同じ）
        card = rig.card(CARD_ID)
        assert _phase(rig) == "C13" and _reasons(rig) == {"TOOL_FAILURE"}
        assert card["reservations"] == [] and card["outcome"] is None


@pytest.mark.parametrize("runs", [(), (2, 2)], ids=["実行が無い", "ほかのリポジトリの実行だけ"])
@pytest.mark.parametrize("kind", ["prereg", "exec", "cards"])
def test_a_rerun_is_counted_only_when_a_run_of_this_repository_exists(
    rig: Rig, kind: str, runs: tuple[int, ...]
) -> None:
    def counted() -> bool:
        marks = rig.state()["cards_pr"] if kind == "cards" else rig.card(CARD_ID)["retries"]
        return f"CI_FAILED:{pull.number}" in marks

    pull = _place(rig, kind)
    pull.merge_refusal, pull.forced_fail, pull.run_repositories = None, 1, runs
    rig.step()
    assert pull.reruns == 0 and not counted()
    pull.run_repositories = (*runs, 1)
    rig.step()
    assert pull.reruns == 1 and counted()
    rig.step()
    assert _state(pull) is PrState.MERGED


# --- 同じ題の issue・同じ週の要約: 持ち主の物だけを数える -----------------------------------------


def _same_title(rig: Rig, title: str, mark: str | None) -> FakeIssue:
    number = rig.github.create_issue(title=title, body="", label=NOTICE_LABEL)
    rig.world.issues[number].association = mark
    return rig.world.issues[number]


@OTHERS
def test_a_notice_is_written_even_if_another_issue_has_the_same_title(
    rig: Rig, mark: str | None
) -> None:
    title = STEP_FAILED_NOTICE_TITLE
    _same_title(rig, title, mark)
    failures = StepFailures(rig.paths.step_failing_path, rig.github, rig.clock.now)
    for _ in range(2):  # 2 回目は、持ち主の知らせが開いているので増やさない
        failures.unexpected(ValueError("人工の失敗"))
        assert sum(issue.title == title for issue in rig.world.open_issues()) == 2


@OTHERS
def test_the_weekly_summary_is_written_even_if_another_comment_has_the_same_text(
    rig: Rig, mark: str | None
) -> None:
    rig.step()
    weekly = _weekly(rig)
    (summary,) = weekly.comments
    weekly.comments = [replace(summary, association=mark)]
    for _ in range(2):  # 2 回目は、持ち主の要約があるので重ねて書かない
        _edit_state(rig, weekly_last_week=None)
        rig.step()
        assert [one.association for one in weekly.comments] == [mark, "OWNER"]
    assert weekly.comments[1].body == summary.body


@OTHERS
def test_only_the_owners_leftover_issue_is_closed(rig: Rig, mark: str | None) -> None:
    """作った直後に止まった issue の片付けは、同じ題のほかの人の issue に触れない。"""
    other, own = _same_title(rig, "残った問い", mark), _same_title(rig, "残った問い", "OWNER")
    path = rig.paths.asking_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('["残った問い"]', encoding="utf-8")
    rig.step()
    assert own.closed and not other.closed
