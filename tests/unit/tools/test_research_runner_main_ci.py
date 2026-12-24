"""main の全部のテストが落ちている・結果が無い間は merge を頼まない（D33 第14節。D52 実装 PR 4）。

人工の世界（`tests.fixtures.research_runner`）だけで確かめる。本物の GitHub は呼ばない。`k1`〜`k16`
は D33 第14.6節の状態×出来事表の行、`pass`・`wait`・`halt` は列（K0 通す・K1 待つ・K2 止まり）。
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.fixtures.research_runner import FakeIssue, FakePr, Rig, make_rig
from tests.unit.tools.test_research_runner_stall import KINDS, PENDING, _place
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import adapters, cli
from tools.ops.research_runner.adapters import REQUIRED_CHECKS, GhGitHub
from tools.ops.research_runner.main_ci import LONG_WAIT, STALE_AFTER
from tools.ops.research_runner.ports import MainRun, PrState
from tools.ops.research_runner.runner import Runner, _Context
from tools.ops.research_runner.state import (
    GlobalPhase,
    GlobalState,
    OpenReason,
    StateStore,
    format_time,
)
from tools.ops.research_runner.texts import (
    MAIN_CI_FAILED_TITLE,
    MAIN_CI_WAIT_TITLE,
    NOTICE_LABEL,
    WeeklyCounts,
    weekly_body,
)
from tools.viewer import progress_page
from tools.viewer.progress_data import Paths as ViewerPaths
from tools.viewer.progress_data import collect

#: 人工の世界の組み立て（`make_rig`）が写すファイル（入力の申告。D52 第4.2節）。
pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

ROOT = Path(__file__).resolve().parents[3]
CAUSE = 10
#: 知らせに書いてはならない成績の語。
FORBIDDEN = ("MEETS", "BELOW", "verdict", "sharpe", "profit", "pnl", "損益", "勝率", "drawdown")


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return make_rig(tmp_path)


def _run(
    rig: Rig,
    number: int,
    conclusion: str = "success",
    *,
    ago: float = 0,
    head: str | None = None,
    status: str = "completed",
) -> MainRun:
    """次の 1 歩（5 分後）から見て `ago` 分前に終わった実行。`head` の既定は今の main。"""
    at = rig.clock.now() + timedelta(minutes=5 - ago)
    url = f"https://github.com/o/r/actions/runs/{9000 + number}"
    sha = rig.world.main if head is None else head
    return MainRun(number, 9000 + number, status, conclusion, sha, format_time(at), url)


def _runs(rig: Rig, *runs: MainRun) -> None:
    rig.world.main_runs = runs


def _store(rig: Rig) -> StateStore:
    return StateStore(rig.paths.state_dir)


def _load(rig: Rig) -> GlobalState:
    state = _store(rig).load_global()
    assert state is not None
    return state


def _main(rig: Rig) -> dict[str, Any]:
    return dict(rig.state()["main_ci"])


def _reasons(rig: Rig) -> set[str]:
    return {item["reason"] for item in rig.state()["reasons"]}


def _events(rig: Rig, kind: str) -> list[dict[str, Any]]:
    path = rig.paths.events_path
    if not path.is_file():
        return []
    rows = [yaml.safe_load(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return [row for row in rows if row["kind"] == kind]


def _issues(rig: Rig, title: str) -> list[FakeIssue]:
    return [issue for issue in rig.world.issues.values() if issue.title == title]


def _record(rig: Rig, number: int) -> dict[str, Any]:
    run = _run(rig, number, "failure")
    return {
        "number": number,
        "id": run.identifier,
        "conclusion": "failure",
        "head": run.head,
        "finished_at": run.updated_at,
        "url": run.url,
        "read_at": format_time(rig.clock.now()),
    }


def _seed(
    rig: Rig, state: str, *, since: float = 0, waiting: bool = False, issue: bool = True
) -> None:
    """見張りの状態を置く（`since` 分前から。`waiting` は長い待ちの知らせが開いている。止まりの原因
    は実行 `CAUSE`、`issue` は落ちの知らせが作れている）。"""
    kept = _store(rig).load_global() or GlobalState(boot_id="boot-1", weekly_last_week="2026-11-16")
    at = format_time(rig.clock.now() - timedelta(minutes=since))
    kept.main_ci = {
        "state": {"pass": "pass", "wait": "wait", "halt": "failed"}[state],
        "since": at,
        "read": _record(rig, CAUSE),
    }
    if state == "halt":
        kept.main_ci["cause"] = _record(rig, CAUSE)
        number = None
        if issue:
            number = rig.github.create_issue(
                title=MAIN_CI_FAILED_TITLE, body="x", label=NOTICE_LABEL
            )
            kept.main_ci["noted"] = CAUSE
        kept.reasons.append(OpenReason("MAIN_CI_FAILED", number, "", at))
    if waiting:
        kept.main_ci["wait_issue"] = rig.github.create_issue(
            title=MAIN_CI_WAIT_TITLE, body="x", label=NOTICE_LABEL
        )
    _store(rig).save_global(kept)


def _expect(rig: Rig, state: str) -> None:
    """見張りの状態と、理由の並び・merge を控えているかが合っている。"""
    main = _main(rig)
    assert main["state"] == {"pass": "pass", "wait": "wait", "halt": "failed"}[state]
    assert ("MAIN_CI_FAILED" in _reasons(rig)) is (state == "halt")
    assert ("cause" in main) is (state == "halt")
    if state == "pass":
        assert "wait_issue" not in main
    assert _load(rig).phase is GlobalPhase.G0  # 範囲「定型 PR の merge」は全体の停止に数えない


def _willing(rig: Rig, kind: str = "cards") -> FakePr:
    """待ちの枠の、merge できると読める PR（GitHub も受ける）。"""
    pull = _place(rig, kind)
    pull.merge_refusal = None
    return pull


def _unchanged(rig: Rig, state: str, comments: int = 0) -> None:
    """列 `state` のまま、新しい issue・追記・出来事が無い。"""
    _expect(rig, state)
    for kind in ("stop_new", "main_ci_released", "main_ci_waited"):
        assert _events(rig, kind) == []
    assert sum(len(issue.comments) for issue in rig.world.issues.values()) == comments
    assert not any(issue.closed for issue in rig.world.issues.values())


def _broken(*_: Any, **__: Any) -> Any:
    raise ToolFailure("gh: 502")


# --- k1: 合格で新しい --------------------


def test_k1_pass_stays(rig: Rig) -> None:
    _seed(rig, "pass")
    _runs(rig, _run(rig, 11))
    rig.step()
    _unchanged(rig, "pass")


def test_k1_wait_resumes_and_closes_the_wait_notice(rig: Rig) -> None:
    _seed(rig, "wait", since=130, waiting=True)
    _runs(rig, _run(rig, 11))
    rig.step()
    _expect(rig, "pass")
    (issue,) = _issues(rig, MAIN_CI_WAIT_TITLE)
    assert issue.closed
    assert [item.body for item in issue.comments] == [
        "追記: 実行 https://github.com/o/r/actions/runs/9011（番号 11）が合格した。"
        "merge の頼みを再開した。"
    ]


@pytest.mark.parametrize("number", [CAUSE, CAUSE + 1])  # 走らせ直しの合格・新しい実行の合格
def test_k1_halt_is_released_by_the_cause_or_a_newer_run(rig: Rig, number: int) -> None:
    _seed(rig, "halt", waiting=True)  # 閉じられずに残った待ちの知らせも片づける
    _runs(rig, _run(rig, number))
    rig.step()
    _expect(rig, "pass")
    (failed,) = _issues(rig, MAIN_CI_FAILED_TITLE)
    (waited,) = _issues(rig, MAIN_CI_WAIT_TITLE)
    assert failed.closed and waited.closed
    # 2 つとも、外れた理由（合格した）を書く。「落ちた」とは書かない。
    for issue in (failed, waited):
        (line,) = issue.comments
        assert line.body.endswith(f"（番号 {number}）が合格した。merge の頼みを再開した。")
    assert len(_events(rig, "main_ci_released")) == 1


def test_k1_halt_is_not_released_by_an_older_run(rig: Rig) -> None:
    _seed(rig, "halt")
    _runs(rig, _run(rig, CAUSE - 1))
    rig.step()
    _unchanged(rig, "halt")


# --- k2: 落ち --------------------


@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "startup_failure", "stale"])
def test_k2_pass_halts_and_writes_one_notice(rig: Rig, conclusion: str) -> None:
    pull = _willing(rig)
    _seed(rig, "pass")
    _runs(rig, _run(rig, 11, conclusion, ago=300))  # 落ちは古さを問わない
    rig.step()
    rig.step()
    _expect(rig, "halt")
    assert _main(rig)["cause"]["number"] == 11
    (issue,) = _issues(rig, MAIN_CI_FAILED_TITLE)
    assert issue.label == NOTICE_LABEL and not issue.closed and issue.comments == []
    assert "番号 11、main の版" in issue.body and "actions/runs/9011" in issue.body
    assert "今は始められます" in issue.body
    assert [row["reason"] for row in _events(rig, "stop_new")] == ["MAIN_CI_FAILED"]
    assert pull.state is PrState.OPEN and rig.world.merge_calls == []
    assert rig.state()["failure_streaks"] == {}  # 失敗の連続に数えない


def test_k2_wait_halts_and_closes_the_wait_notice(rig: Rig) -> None:
    _seed(rig, "wait", since=130, waiting=True)
    _runs(rig, _run(rig, 11, "failure"))
    rig.step()
    _expect(rig, "halt")
    (waited,) = _issues(rig, MAIN_CI_WAIT_TITLE)
    assert waited.closed and "wait_issue" not in _main(rig)
    assert "番号 11）が落ちた。落ちの知らせの issue に移る。" in waited.comments[0].body
    assert len(_issues(rig, MAIN_CI_FAILED_TITLE)) == 1


def test_k2_halt_adds_a_line_only_for_a_newer_failure(rig: Rig) -> None:
    _seed(rig, "halt")
    for number in (CAUSE - 1, CAUSE):  # 小さい番号・同じ番号（走らせ直しも落ちた）は変化なし
        _runs(rig, _run(rig, number, "failure"))
        rig.step()
        _unchanged(rig, "halt")
    _runs(rig, _run(rig, 11, "failure"))
    rig.step()
    rig.step()
    _expect(rig, "halt")
    assert _main(rig)["cause"]["number"] == 11 == _main(rig)["noted"]
    (issue,) = _issues(rig, MAIN_CI_FAILED_TITLE)
    assert len(issue.comments) == 1 and "番号 11、" in issue.comments[0].body
    assert issue.comments[0].body.endswith("も落ちた。止まりはそのまま。")


# --- k3: 合格だが古い --------------------


def test_k3_pass_waits(rig: Rig) -> None:
    pull = _willing(rig)
    _seed(rig, "pass")
    _runs(rig, _run(rig, 11, ago=60, head="old"))
    rig.step()
    _expect(rig, "wait")
    assert _main(rig)["since"] == format_time(rig.clock.now())
    assert len(_events(rig, "main_ci_waited")) == 1
    assert pull.state is PrState.OPEN and rig.world.merge_calls == []


def test_k3_wait_stays(rig: Rig) -> None:
    _seed(rig, "wait")
    _runs(rig, _run(rig, 11, ago=60, head="old"))
    rig.step()
    _unchanged(rig, "wait")


def test_k3_halt_moves_to_wait_when_the_failure_is_fixed(rig: Rig) -> None:
    _seed(rig, "halt", since=500, waiting=True)
    _runs(rig, _run(rig, CAUSE - 1, ago=60, head="old"))
    rig.step()
    _expect(rig, "halt")
    _runs(rig, _run(rig, 11, ago=60, head="old"))
    rig.step()
    _expect(rig, "wait")
    assert _main(rig)["since"] == format_time(rig.clock.now())  # 待ちの始まりはこの歩
    (failed,) = _issues(rig, MAIN_CI_FAILED_TITLE)
    assert failed.closed and "次の結果が出るまで merge を待っている" in failed.comments[0].body
    (waited,) = _issues(rig, MAIN_CI_WAIT_TITLE)
    assert waited.closed and "が落ちた。" in waited.comments[0].body  # 止まりの間に閉じた
    assert "wait_issue" not in _main(rig)
    assert len(_events(rig, "main_ci_released")) == len(_events(rig, "main_ci_waited")) == 1


# --- k4・k5: 終わった実行が無い・読めない --------------------


@pytest.mark.parametrize("before", ["pass", "wait", "halt"])
def test_k4_no_finished_run(rig: Rig, before: str) -> None:
    _seed(rig, before)
    _runs(rig, _run(rig, 12, "", status="in_progress"), _run(rig, 11, "cancelled"))
    rig.step()
    if before == "pass":
        _expect(rig, "wait")
        assert len(_events(rig, "main_ci_waited")) == 1
    else:
        _unchanged(rig, before)


@pytest.mark.parametrize("before", ["pass", "wait", "halt"])
def test_k5_unreadable_list(rig: Rig, before: str) -> None:
    pull = _willing(rig)
    _seed(rig, before)
    rig.world.main_runs_broken = True
    notes = rig.step()
    _expect(rig, "wait" if before == "pass" else before)
    assert any("main の実行の一覧を読めない" in note for note in notes)
    assert rig.world.merge_calls == [] and pull.state is PrState.OPEN
    assert rig.state()["failure_streaks"] == {}


# --- k6・k7: 走っている・取り消された・原因の走らせ直し --------------------


@pytest.mark.parametrize("before", ["pass", "wait", "halt"])
def test_k6_running_and_cancelled_runs_are_skipped(rig: Rig, before: str) -> None:
    _seed(rig, before)
    last = {
        "pass": _run(rig, 11),
        "wait": _run(rig, 11, ago=90, head="old"),
        "halt": _run(rig, CAUSE, "failure"),
    }[before]
    cancelled = [_run(rig, number, "cancelled") for number in range(12, 20)]
    _runs(rig, _run(rig, 20, "", status="in_progress"), *cancelled, last)
    rig.step()
    _unchanged(rig, before)


def test_k7_the_cause_run_is_rerun(rig: Rig) -> None:
    """原因の実行の走らせ直しの間、前の合格が読めても外さない。通す・待つには原因の実行が無い
    （`_expect` が `cause` の欄で確かめる）。"""
    _seed(rig, "halt")
    before = _run(rig, CAUSE - 1)
    _runs(rig, _run(rig, CAUSE, "", status="in_progress"), before)
    rig.step()
    _unchanged(rig, "halt")
    _runs(rig, _run(rig, CAUSE), before)
    rig.step()
    _expect(rig, "pass")


@pytest.mark.parametrize("before", ["pass", "wait"])
def test_k7_is_unreachable_without_a_cause(rig: Rig, before: str) -> None:
    _seed(rig, before)
    _runs(rig, _run(rig, 11))
    rig.step()
    _expect(rig, "pass")  # 原因の実行（`cause`）を持たない


# --- k8: main が進んだ --------------------


@pytest.mark.parametrize(("ago", "after"), [(59, "pass"), (60, "wait")])
def test_k8_pass_depends_on_the_age_of_the_result(rig: Rig, ago: float, after: str) -> None:
    assert timedelta(minutes=60) == STALE_AFTER
    pull = _willing(rig)
    _seed(rig, "pass")
    _runs(rig, _run(rig, 11, ago=ago))
    rig.world.put_on_main({"x.txt": b"x"})
    rig.step()
    _expect(rig, after)
    assert (pull.state is PrState.MERGED) is (after == "pass")


@pytest.mark.parametrize("before", ["wait", "halt"])
def test_k8_a_moving_main_does_not_resume(rig: Rig, before: str) -> None:
    _seed(rig, before)
    _runs(rig, _run(rig, CAUSE - 1, ago=90, head="old"))
    rig.world.put_on_main({"x.txt": b"x"})
    rig.step()
    _unchanged(rig, before)


def test_k8_after_a_quiet_time_only_the_first_pr_of_the_step_is_asked(rig: Rig) -> None:
    """結果が 5 時間前でも main が進んでいなければ頼む。その merge が入った
    同じ歩の 2 本目は待つ。"""
    first = _willing(rig, "exec")
    state = _load(rig)
    rig.world.branches["runner/cards-x"] = rig.world.derive(rig.world.main, {"y.txt": b"y"})
    second = rig.world.prs[rig.world.open_pr("runner/cards-x", "[runner] cards", "本文")]
    state.cards_pr = {"number": second.number, "cards": []}
    _store(rig).save_global(state)
    _seed(rig, "pass")
    _runs(rig, _run(rig, 11, ago=300))
    rig.step()
    assert [number for number, _ in rig.world.merge_calls] == [first.number]
    assert first.state is PrState.MERGED and second.state is PrState.OPEN
    _expect(rig, "wait")
    _runs(rig, _run(rig, 12))
    rig.step()
    _expect(rig, "pass")
    assert rig.world.merge_calls[-1][0] == second.number


# --- k9: merge を頼んだ後に落ちが分かった --------------------


@pytest.mark.parametrize("before", ["pass", "wait", "halt"])
def test_k9_a_failure_found_after_the_request(rig: Rig, before: str) -> None:
    """入った PR は戻さず後の確かめを続け、拒まれた PR は頼み直さない。"""
    entered = _willing(rig)
    _seed(rig, "pass")
    _runs(rig, _run(rig, 9))
    rig.world.rule_result = None  # 規則の評価の記録がまだ出ない
    rig.step()
    asked_at = format_time(rig.clock.now())
    assert entered.state is PrState.MERGED and len(rig.state()["merge_checks"]) == 1
    refused = _place(rig, "report")  # 拒まれる PR（カードの枠）
    kept = _load(rig)
    kept.merge_checks = [
        {
            "pr": entered.number,
            "commit": entered.merge_commit,
            "merged_at": asked_at,
        }
    ]
    kept.merge_requests = {
        str(refused.number): {"count": 1, "head": refused.commit, "refusal": "x"}
    }
    _store(rig).save_global(kept)
    calls = len(rig.world.merge_calls)
    _seed(rig, before)
    _runs(rig, _run(rig, CAUSE, "failure"))
    assert entered.merge_commit is not None
    rig.world.rule_results[entered.merge_commit] = "pass"
    rig.step()
    _expect(rig, "halt")
    assert len(rig.world.merge_calls) == calls
    assert [row["pr"] for row in _events(rig, "merge_verified")] == [entered.number]
    assert rig.state()["merge_requests"][str(refused.number)]["count"] == 1


# --- k10: 待ちの枠の PR が merge できると読めた（第14.7節の PR の種類の表） --------------------


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("before", ["pass", "wait", "halt"])
def test_k10_mergeable_pr_of_every_kind(rig: Rig, before: str, kind: str) -> None:
    pull = _willing(rig, kind)
    _seed(rig, before)
    _runs(
        rig,
        {
            "pass": _run(rig, 11),
            "wait": _run(rig, 11, ago=90, head="old"),
            "halt": _run(rig, CAUSE, "failure"),
        }[before],
    )
    notes = rig.step()
    if before == "pass":
        assert [number for number, _ in rig.world.merge_calls] == [pull.number]
        return
    assert rig.world.merge_calls == [] and pull.state is PrState.OPEN
    assert any(f"PR #{pull.number}: main の全部のテスト" in note for note in notes)
    _expect(rig, before)


# --- k11: 待ちが 2 時間続いた --------------------


def test_k11_wait_writes_one_notice_after_two_hours(rig: Rig) -> None:
    assert timedelta(hours=2) == LONG_WAIT
    _seed(rig, "wait", since=110)
    _runs(rig, _run(rig, 11, ago=200, head="old"))
    rig.step()  # 1 時間 55 分
    assert _issues(rig, MAIN_CI_WAIT_TITLE) == []
    rig.step()
    (issue,) = _issues(rig, MAIN_CI_WAIT_TITLE)
    assert issue.label == NOTICE_LABEL
    assert "新しい結果を 2 時間 待っています" in issue.body
    assert "- 待っている理由: 合格の結果が古い" in issue.body and "番号 11、" in issue.body
    rig.step()
    rig.step()
    assert _issues(rig, MAIN_CI_WAIT_TITLE) == [issue] and not issue.closed
    assert issue.comments == [] and _main(rig)["wait_issue"] == issue.number


@pytest.mark.parametrize("before", ["pass", "halt"])
def test_k11_no_wait_notice_outside_a_wait(rig: Rig, before: str) -> None:
    _seed(rig, before, since=600)
    _runs(rig, _run(rig, CAUSE, "success" if before == "pass" else "failure"))
    rig.step()
    assert _issues(rig, MAIN_CI_WAIT_TITLE) == []


# --- k12: 人間が知らせにコメントした・閉じた --------------------


@pytest.mark.parametrize("before", ["pass", "wait", "halt"])
def test_k12_comments_are_not_read_and_a_closed_notice_is_not_remade(rig: Rig, before: str) -> None:
    _seed(rig, before, since=130, waiting=before == "wait")
    if before == "pass":  # 知らせは閉じている
        rig.github.create_issue(title=MAIN_CI_FAILED_TITLE, body="x", label=NOTICE_LABEL)
    (issue,) = rig.world.issues.values()
    for text in ("1", "2", "3"):
        rig.world.answer(issue.number, text)
    issue.closed = True
    _runs(
        rig,
        {
            "pass": _run(rig, 11),
            "wait": _run(rig, 11, ago=200, head="old"),
            "halt": _run(rig, CAUSE, "failure"),
        }[before],
    )
    rig.step()
    rig.step()
    _expect(rig, before)
    assert list(rig.world.issues.values()) == [issue]
    assert rig.state()["last_human_answer_at"] is None


# --- k13: 知らせを作れない・書けない・閉じられない --------------------


def test_k13_wait_notice_cannot_be_made_or_closed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(rig, "wait", since=130)
    _runs(rig, _run(rig, 11, ago=200, head="old"))
    with monkeypatch.context() as patch:
        patch.setattr(rig.github, "create_issue", _broken)
        rig.step()
    _expect(rig, "wait")
    assert "wait_issue" not in _main(rig)
    rig.step()
    (issue,) = _issues(rig, MAIN_CI_WAIT_TITLE)
    _runs(rig, _run(rig, 12))
    with monkeypatch.context() as patch:
        patch.setattr(rig.github, "close_issue", _broken)
        rig.step()
    _expect(rig, "wait")  # 閉じられない: 通さず、番号を持って次の歩でやり直す
    assert _main(rig)["wait_issue"] == issue.number and issue.comments == []
    rig.step()
    _expect(rig, "pass")
    assert issue.closed and len(issue.comments) == 1


def test_k13_wait_to_halt_moves_even_if_the_wait_notice_stays_open(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(rig, "wait", since=130, waiting=True)
    _runs(rig, _run(rig, 11, "failure"))
    with monkeypatch.context() as patch:
        patch.setattr(rig.github, "close_issue", _broken)
        rig.step()
    _expect(rig, "halt")
    (waited,) = _issues(rig, MAIN_CI_WAIT_TITLE)
    assert _main(rig)["wait_issue"] == waited.number and not waited.closed
    rig.step()
    _expect(rig, "halt")
    assert waited.closed and "wait_issue" not in _main(rig) and len(waited.comments) == 1


def test_k13_halt_works_before_its_notice_is_made_and_writes_a_missed_line_once(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    pull = _willing(rig)
    _seed(rig, "pass")
    _runs(rig, _run(rig, 11, "failure"))
    with monkeypatch.context() as patch:
        patch.setattr(rig.github, "create_issue", _broken)
        rig.step()
    _expect(rig, "halt")  # issue が無くても止まりは効く（仮置き 23）
    assert rig.world.merge_calls == [] and pull.state is PrState.OPEN
    _runs(rig, _run(rig, 12, "failure"))  # 作れないうちに新しい実行も落ちた: 新しい原因で作る
    rig.step()
    (issue,) = _issues(rig, MAIN_CI_FAILED_TITLE)
    assert "番号 12、" in issue.body and issue.comments == []
    _runs(rig, _run(rig, 13, "failure"))
    with monkeypatch.context() as patch:
        patch.setattr(rig.github, "comment", _broken)
        rig.step()
    assert issue.comments == [] and _main(rig)["noted"] == 12
    rig.step()
    rig.step()
    assert len(issue.comments) == 1 and "番号 13、" in issue.comments[0].body
    assert len(_events(rig, "stop_new")) == 1


@pytest.mark.parametrize("stuck", [MAIN_CI_FAILED_TITLE, MAIN_CI_WAIT_TITLE])
@pytest.mark.parametrize(("ago", "after"), [(0, "pass"), (90, "wait")])
def test_k13_halt_stays_until_both_notices_are_closed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, stuck: str, ago: float, after: str
) -> None:
    _seed(rig, "halt", waiting=True)
    head = None if after == "pass" else "old"
    _runs(rig, _run(rig, 11, ago=ago, head=head))
    (target,) = _issues(rig, stuck)
    close = rig.github.close_issue

    def refuse(number: int) -> None:
        if number == target.number:
            raise ToolFailure("gh: 502")
        close(number)

    with monkeypatch.context() as patch:
        patch.setattr(rig.github, "close_issue", refuse)
        rig.step()
        rig.step()
    _expect(rig, "halt")
    assert not target.closed and target.comments == []
    assert _events(rig, "main_ci_released") == []
    rig.step()
    _expect(rig, after)
    assert len(_issues(rig, MAIN_CI_FAILED_TITLE)) == 1  # 作り直さない
    word = "merge の頼みを再開した" if after == "pass" else "結果が古いので"
    for issue in rig.world.issues.values():
        assert issue.closed and len(issue.comments) == 1
        assert "番号 11）が合格した" in issue.comments[0].body and word in issue.comments[0].body


def test_k13_pass_has_no_notice_to_write(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(rig, "pass")
    _runs(rig, _run(rig, 11))
    for name in ("create_issue", "comment", "close_issue"):
        monkeypatch.setattr(rig.github, name, _broken)
    rig.step()
    _expect(rig, "pass")


# --- k14: ほかの止まりが足された・外れた --------------------


@pytest.mark.parametrize("before", ["pass", "wait", "halt"])
def test_k14_other_stops_are_independent(rig: Rig, before: str) -> None:
    pull = _willing(rig)
    _seed(rig, before)
    state = _load(rig)
    number = rig.github.create_issue(title="stop", body="x", label="runner-stop")
    state.reasons.append(OpenReason("HUMAN_PAUSE", number, "", format_time(rig.clock.now())))
    _store(rig).save_global(state)
    _runs(
        rig,
        {
            "pass": _run(rig, 11),
            "wait": _run(rig, 11, ago=50, head="old", status="in_progress"),
            "halt": _run(rig, CAUSE, "failure"),
        }[before],
    )
    rig.step()
    assert _load(rig).phase is GlobalPhase.G1
    # 全体の停止の間も見張りは続き、通すなら今までどおり頼む。
    assert (pull.state is PrState.MERGED) is (before == "pass")
    rig.world.answer(number, "2")  # 続ける: その issue の理由だけが外れる
    rig.step()
    assert "HUMAN_PAUSE" not in _reasons(rig)
    _expect(rig, before)


# --- k15: 再起動 --------------------


@pytest.mark.parametrize("before", ["pass", "wait", "halt"])
def test_k15_a_restart_keeps_the_state_and_reads_before_asking(rig: Rig, before: str) -> None:
    pull = _willing(rig)
    _seed(rig, before, since=30, waiting=before != "pass")
    kept = _main(rig)
    rig.system.boot = "boot-2"
    _runs(rig, _run(rig, 11, "", status="queued"))
    if before == "pass":
        _runs(rig, _run(rig, 11, "failure"))
    rig.step()
    assert rig.world.merge_calls == [] and pull.state is PrState.OPEN
    if before == "pass":
        _expect(rig, "halt")  # 同じ歩で読み直してから頼むかを決める
        return
    _expect(rig, before)
    if before == "wait":
        assert _main(rig) == kept
    else:
        assert _main(rig)["cause"] == kept["cause"] and _main(rig)["since"] == kept["since"]
        (failed,) = _issues(rig, MAIN_CI_FAILED_TITLE)
        assert rig.state()["reasons"][0]["issue"] == failed.number


# --- k16: 人間・司令塔が手で merge した --------------------


@pytest.mark.parametrize("before", ["pass", "wait", "halt"])
def test_k16_a_merge_by_hand_resumes_only_after_a_passing_run(rig: Rig, before: str) -> None:
    pull = _place(rig, "cards")
    _seed(rig, before)
    last = {
        "pass": _run(rig, 11, ago=10),
        "wait": _run(rig, 11, ago=90, head="old"),
        "halt": _run(rig, CAUSE, "failure"),
    }[before]
    _runs(rig, last)
    rig.world.merge(pull.number)
    rig.step()
    _expect(rig, before)
    assert rig.state()["cards_pr"] is None and rig.world.merge_calls == []
    _runs(rig, _run(rig, 12), last)
    rig.step()
    _expect(rig, "pass")


# --- 始まりの状態・古い状態のファイル --------------------


@pytest.mark.parametrize(("ago", "after"), [(0, "pass"), (90, "wait")])
def test_a_state_file_without_the_field_starts_from_waiting(
    rig: Rig, ago: float, after: str
) -> None:
    pull = _willing(rig)
    data = rig.state()
    del data["main_ci"]
    (rig.paths.state_dir / "global.json").write_text(json.dumps(data), encoding="utf-8")
    _runs(rig, _run(rig, 11, ago=ago, head=None if after == "pass" else "old"))
    rig.step()
    _expect(rig, after)
    assert (pull.state is PrState.MERGED) is (after == "pass")
    assert len(_events(rig, "main_ci_waited")) == (0 if after == "pass" else 1)


def test_a_notice_survives_a_crash_right_after_it_was_made(rig: Rig) -> None:
    """知らせの番号は状態にあるので、「状態に無い issue」として閉じない。"""
    _seed(rig, "halt", waiting=True)
    rig.paths.asking_path.write_text(
        json.dumps([MAIN_CI_FAILED_TITLE, MAIN_CI_WAIT_TITLE]), encoding="utf-8"
    )
    rig.world.main_runs_broken = True
    runner = rig.runner()
    ctx = _Context(state=_load(rig), cards={}, now=rig.clock.now(), origin="")
    runner._close_orphan_issues(ctx)
    assert not any(issue.closed for issue in rig.world.issues.values())


def test_a_stop_right_after_the_watch_makes_no_second_notice(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """見張りの後に 1 歩が落ちても、止まりと知らせの番号は保存済みで、次の歩で作り直さない。"""
    _seed(rig, "pass")
    _runs(rig, _run(rig, 11, "failure"))
    with monkeypatch.context() as patch:
        patch.setattr(Runner, "_preconditions", _broken)
        with pytest.raises(ToolFailure):
            rig.step()
    rig.step()
    _expect(rig, "halt")
    (issue,) = rig.world.issues.values()
    assert not issue.closed and len(_events(rig, "stop_new")) == 1


# --- 2 つの時計（決定 16） --------------------


def _stalls(rig: Rig) -> list[FakeIssue]:
    return [issue for issue in rig.world.issues.values() if " MERGE_STALLED " in issue.title]


@pytest.mark.parametrize("held", ["wait", "halt"])
def test_the_end_clock_restarts_from_zero_after_a_hold(rig: Rig, held: str) -> None:
    pull = _place(rig, "cards")  # GitHub が拒み続ける PR
    for _ in range(4):
        rig.step()
    watch = rig.state()["cards_pr"]["merge_watch"]
    assert watch["clock"] == "end" and "asked" in watch
    asked = rig.state()["merge_requests"][str(pull.number)]
    _runs(rig, _run(rig, 11, "failure") if held == "halt" else _run(rig, 11, ago=90, head="old"))
    for _ in range(24):  # 2 時間控える
        rig.step()
    watch = rig.state()["cards_pr"]["merge_watch"]
    assert watch["head"] == pull.commit and not {"since", "asked", "stalled"} & set(watch)
    assert rig.state()["merge_requests"][str(pull.number)] == asked  # 頼みの記録は残す
    assert _stalls(rig) == []
    _runs(rig, _run(rig, 12))
    for _ in range(6):  # 再開した歩から 25 分
        rig.step()
        assert _stalls(rig) == []
    rig.step()  # 30 分
    assert len(_stalls(rig)) == 1


def test_the_wait_clock_runs_through_a_hold(rig: Rig) -> None:
    pull = _place(rig, "cards")
    pull.required = PENDING
    rig.step()
    _runs(rig, _run(rig, 11, "failure"))
    for _ in range(17):
        rig.step()
    assert _stalls(rig) == []
    rig.step()  # 90 分
    assert len(_stalls(rig)) == 1
    assert _reasons(rig) == {"MAIN_CI_FAILED", "MERGE_STALLED"}


@pytest.mark.parametrize("kind", ["cards", "report"])
def test_answer_two_during_a_hold_says_why_nothing_is_asked(rig: Rig, kind: str) -> None:
    pull = _place(rig, kind)
    for _ in range(7):
        rig.step()
    (issue,) = _stalls(rig)
    calls = len(rig.world.merge_calls)
    _runs(rig, _run(rig, 11, "failure"))
    rig.world.answer(issue.number, "2")
    rig.step()
    rig.step()
    lines = [item.body for item in issue.comments if "いまは merge を頼まない" in item.body]
    assert len(lines) == 1 and "main の全部のテストが落ちている" in lines[0]
    assert "新しい合格の結果を読めたら" in lines[0]
    assert len(rig.world.merge_calls) == calls
    _runs(rig, _run(rig, 12))
    pull.merge_refusal = None
    rig.step()
    assert pull.state is PrState.MERGED


def test_a_merge_seen_during_a_hold_is_still_verified(rig: Rig) -> None:
    """頼んだ記録が控えの間も残るので、控えている間に見つけた merge も後の確かめに回る。"""
    pull = _place(rig, "cards")
    state = _load(rig)
    state.merge_requests = {str(pull.number): {"count": 1, "accepted": pull.commit}}
    _store(rig).save_global(state)
    _runs(rig, _run(rig, 11, "failure"))
    rig.step()
    rig.world.merge(pull.number)
    rig.step()
    assert [row["pr"] for row in _events(rig, "merge_verified")] == [pull.number]


# --- 見せ方（決定 23）と知らせの文 --------------------


@pytest.mark.parametrize("held", ["wait", "halt"])
@pytest.mark.parametrize("record", [False, True])
def test_the_hold_is_shown_in_the_status_the_page_the_week_and_the_notice(
    rig: Rig, capsys: pytest.CaptureFixture[str], held: str, record: bool
) -> None:
    if record:
        _place(rig, "exec")
    _seed(rig, "wait" if held == "wait" else "pass", since=130)
    state = _load(rig)
    state.weekly_last_week = None
    _store(rig).save_global(state)
    _runs(rig, _run(rig, 11, "failure") if held == "halt" else _run(rig, 11, ago=90, head="old"))
    rig.step()
    why = "main のテストが落ちた" if held == "halt" else "main の結果を待っている"
    tail = "。計算の記録の PR を待っていて、新しい計算は始まらない" if record else ""
    capsys.readouterr()
    assert cli._status(rig.world.repo) == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert first == f"全体: G0 稼働（未解除の理由: なし）／merge: 控えている（{why}）{tail}"
    snapshot, _ = collect(ViewerPaths(rig.world.repo), rig.clock.now(), None)
    page = progress_page._header(snapshot, ())
    mark = " class=warn" if held == "halt" else ""
    assert f"<dt>merge</dt><dd{mark}>控えている（{why}）{tail}</dd>" in page
    assert "未解除の理由" not in page
    (week,) = [issue for issue in rig.world.issues.values() if issue.label == "runner-weekly"]
    launches = "計算の記録の PR を待っていて始まらない" if record else "始められる"
    assert f"今: 控えている（{why}）。新しい計算: {launches}\n" in week.comments[0].body
    assert "答え待ち 0" in week.comments[0].body
    title = MAIN_CI_FAILED_TITLE if held == "halt" else MAIN_CI_WAIT_TITLE
    (notice,) = _issues(rig, title)
    expected = "PR が入るのを待っていて、始まりません" if record else "今は始められます"
    assert expected in notice.body
    assert not any(word in notice.body for word in FORBIDDEN)
    assert not re.search(r"^[0-9]\. ", notice.body, re.MULTILINE)  # 答えの番号が無い


def test_the_weekly_line_counts_stops_and_waits(rig: Rig) -> None:
    body = weekly_body(start="a", end="b", counts=WeeklyCounts(main_ci_failed=1, main_ci_waited=3))
    assert (
        "main の全部のテスト: 止まり 1、待ち 3。今: 控えていない。新しい計算: 始められる\n" in body
    )


# --- 一覧の読み（`gh` は呼ばない） --------------------


ROW: dict[str, Any] = {
    "databaseId": 9011,
    "number": 11,
    "headSha": "a" * 40,
    "status": "completed",
    "conclusion": "success",
    "createdAt": "2026-12-22T04:14:49Z",
    "updatedAt": "2026-12-22T04:45:47Z",
    "url": "https://github.com/o/r/actions/runs/9011",
}


def _listed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payload: str, code: int = 0
) -> tuple[MainRun, ...]:
    seen: list[list[str]] = []

    class _Done:
        returncode = code
        stdout = payload.encode()
        stderr = b"boom"

    def fake(args: list[str], **_: Any) -> _Done:
        seen.append(list(args))
        return _Done()

    monkeypatch.setattr(adapters, "_run", fake)
    runs = GhGitHub(tmp_path).main_runs()
    (args,) = seen
    assert args[:9] == [
        *("gh", "run", "list", "--workflow", "ci.yml", "--branch", "main", "--event", "push")
    ]
    assert args[-2:] == ["-L", "50"]
    return runs


def test_the_list_is_read_with_running_rows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    running = {**ROW, "number": 12, "status": "in_progress", "conclusion": ""}
    first, second = _listed(monkeypatch, tmp_path, json.dumps([running, ROW]))
    assert (first.status, first.conclusion) == ("in_progress", "")
    assert second == MainRun(
        11,
        9011,
        "completed",
        "success",
        "a" * 40,
        ROW["updatedAt"],
        ROW["url"],
    )


@pytest.mark.parametrize(
    "change",
    [
        {"number": None},
        {"headSha": ""},
        {"updatedAt": None},
        {"updatedAt": "yesterday"},
        {"conclusion": ""},  # 終わったのに結論が無い
    ],
)
def test_a_row_with_a_missing_field_makes_the_list_unreadable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: dict[str, Any]
) -> None:
    with pytest.raises(ToolFailure):
        _listed(monkeypatch, tmp_path, json.dumps([{**ROW, **change}]))


@pytest.mark.parametrize(("payload", "code"), [("not json", 0), ("[]", 1), ('{"a": 1}', 0)])
def test_a_failed_or_malformed_list_is_a_tool_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payload: str, code: int
) -> None:
    with pytest.raises(ToolFailure):
        _listed(monkeypatch, tmp_path, payload, code)


def test_the_required_check_waits_for_every_other_job_of_the_ci_workflow() -> None:
    """実行の結論 = この検査の結論、と読むための前提（D33 第14.4節の 1、D52 第3.5.7節）。

    必須の検査の名前を持つのはまとめ役の 1 つだけで、必ず走り、ほかの全部のジョブを待って、その
    全部の結果を読む。ジョブを足して待ちに入れ忘れたら落ちる。
    """
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    (gathering,) = [key for key, job in jobs.items() if job["name"] == REQUIRED_CHECKS[0]]
    others = jobs.keys() - {gathering}
    assert not {jobs[key]["name"] for key in others} & set(REQUIRED_CHECKS)
    job = jobs[gathering]
    assert job["if"] == "always()"
    assert set(job["needs"]) == others and len(job["needs"]) == len(others)
    (step,) = job["steps"]
    for key in others:
        # 名前つきで渡し、命令の中でも見る（値を見る命令は test_ci_shards.py が走らせて確かめる）。
        assert step["env"][key.upper()] == f"${{{{ needs.{key}.result }}}}"
        assert f'"{key}=${key.upper()}"' in step["run"]
