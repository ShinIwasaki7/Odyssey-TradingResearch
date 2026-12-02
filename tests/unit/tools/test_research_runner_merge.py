"""実行器の merge の頼み方（D33 の実装の PR 1。決定 1・2・6・8・11・12・13）の試験。

人工の世界（`tests.fixtures.research_runner`）だけで確かめる。本物の GitHub・origin・`runs/` には
触れない（`gh` は呼ばない）。番号は D33 第11節の受入の確かめ方の試験の番号。成績の数値は扱わない。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.fixtures.hypothesis_cards import card_bytes, card_data
from tests.fixtures.research_runner import FakePr, Rig, make_rig
from tools.ops.research_runner.adapters import REQUIRED_CHECKS, required_checks_from_rollup
from tools.ops.research_runner.ports import PrState, RequiredCheck
from tools.ops.research_runner.state import CardState, GlobalState, StateStore, format_time
from tools.ops.research_runner.texts import NOTICE_LABEL, NOTICE_TITLE, STOP_LABEL

CARD_ID = "h-20261120-dual-ema"
EXPERIMENT = "c_h20261120_dual_ema_gbpusd"
QUEUE = f"research/hypotheses/queue/{CARD_ID}.yaml"
RAW = card_bytes(card_data())
LINT, LEDGER = REQUIRED_CHECKS
ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    made = make_rig(tmp_path)
    made.world.put_on_main({QUEUE: RAW})
    return made


def _phase(rig: Rig) -> str:
    return str(rig.card(CARD_ID)["phase"])


def _reasons(rig: Rig) -> set[str]:
    return {item["reason"] for item in rig.card(CARD_ID)["reasons"]}


def _global_reasons(rig: Rig) -> set[str]:
    return {item["reason"] for item in rig.state()["reasons"]}


def _prereg(rig: Rig) -> FakePr:
    """取り出して事前登録の PR を作る（同じ 1 歩の中では CI の途中）。"""
    rig.step()
    assert _phase(rig) == "C2"
    (pull,) = [pr for pr in rig.world.routine() if pr.branch.startswith("runner/prereg-")]
    return pull


def _calls(rig: Rig, number: int) -> list[str]:
    return [head for asked, head in rig.world.merge_calls if asked == number]


def _events(rig: Rig, kind: str) -> list[dict[str, Any]]:
    path = rig.paths.events_path
    if not path.is_file():
        return []
    rows = [yaml.safe_load(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return [row for row in rows if row["kind"] == kind]


def _inject(rig: Rig, phase: str, **fields: Any) -> None:
    """カードを done/ に置いた main と、`phase` の状態のファイルを作る（版 2・再現は一致）。"""
    rig.world.put_on_main({f"research/hypotheses/done/{CARD_ID}.yaml": RAW, QUEUE: None})
    store = StateStore(rig.paths.state_dir)
    card = CardState(
        card_id=CARD_ID,
        mouth="human",
        phase=phase,
        taken_at=format_time(rig.clock.now()),
        symbol="GBPUSD",
        experiment=EXPERIMENT,
        version=2,
        executions={"2": {"experiment_id": "a" * 64, "execution": 1}},
        repro="MATCH",
    )
    for key, value in fields.items():
        setattr(card, key, value)
    store.save_card(card)
    store.save_global(GlobalState(boot_id="boot-1", cards=[CARD_ID], weekly_last_week="2026-11-16"))


# --- 試験 1: 自動 merge を指定せず、合格を読んだ歩で head つきで 1 回だけ頼む ---------------------


def test_the_runner_asks_once_with_the_head_it_read_and_never_sets_auto_merge(rig: Rig) -> None:
    pull = _prereg(rig)
    assert not pull.auto  # 作ったときに自動 merge を指定しない（決定 1）
    assert rig.world.merge_calls == []  # 検査が走っている間は頼まない
    rig.step()
    assert rig.world.merge_calls == [(pull.number, pull.commit)]  # 読んだ head で 1 回（決定 2）
    assert pull.state is PrState.MERGED
    assert _phase(rig) in {"C3", "C4"}
    asked = _events(rig, "merge_requested")
    assert [(row["pr"], row["accepted"]) for row in asked] == [(pull.number, True)]
    # 入った後に規則の評価の記録が `pass` と読め、確かめ待ちは空（決定 1 の「後」）。
    assert [row["pr"] for row in _events(rig, "merge_verified")] == [pull.number]
    assert rig.state()["merge_checks"] == []
    assert rig.state()["merge_requests"] == {}


# --- 試験 2・3・21: merge できると読めなければ頼まない（決定 13） ---------------------------------


@pytest.mark.parametrize(
    "required",
    [
        ((LINT, RequiredCheck.STALE_FAILURE), (LEDGER, RequiredCheck.READY)),  # #210 の型
        ((LINT, RequiredCheck.READY), (LEDGER, RequiredCheck.MISSING)),  # 起動しなかった
        ((LINT, RequiredCheck.READY), (LEDGER, RequiredCheck.PENDING)),  # 走っている
    ],
)
def test_no_request_while_the_required_checks_cannot_be_read_as_mergeable(
    rig: Rig, required: tuple[tuple[str, RequiredCheck], ...]
) -> None:
    pull = _prereg(rig)
    pull.required = required
    for _ in range(4):
        rig.step()
    assert rig.world.merge_calls == []
    assert pull.state is PrState.OPEN
    assert _phase(rig) == "C2"
    assert _reasons(rig) == set()  # 30 分の前なので止まり（MERGE_STALLED）はまだ無い


def _check_run(name: str, started: str, conclusion: str) -> dict[str, str]:
    return {
        "__typename": "CheckRun",
        "name": name,
        "workflowName": "w",
        "startedAt": started,
        "status": "COMPLETED",
        "conclusion": conclusion,
    }


#: PR #244 の形（2026-12-01。走らせ直しの後。前の試みの取り消しは一覧に出ない。D33 §3.10 の 2）。
AFTER_RERUN = [
    _check_run(LINT, "2026-12-01T08:20:04Z", "SUCCESS"),
    _check_run(LINT, "2026-12-01T08:19:58Z", "SUCCESS"),
    _check_run(LEDGER, "2026-12-01T08:20:05Z", "SUCCESS"),
    _check_run(LEDGER, "2026-12-01T08:51:05Z", "SUCCESS"),
]
#: PR #210 の形（2026-11-25。開き直しの後。別の実行の古い落ちが同じ head に残る）。
OLD_FAILURE_LEFT = [
    _check_run(LINT, "2026-11-25T10:35:36Z", "FAILURE"),
    _check_run(LINT, "2026-11-25T10:35:27Z", "FAILURE"),
    _check_run(LEDGER, "2026-11-25T10:35:35Z", "CANCELLED"),
    _check_run(LEDGER, "2026-11-25T13:15:09Z", "CANCELLED"),
    _check_run(LINT, "2026-11-25T13:15:12Z", "SUCCESS"),
    _check_run(LEDGER, "2026-11-25T10:35:42Z", "SUCCESS"),
    _check_run(LEDGER, "2026-11-25T13:15:13Z", "SUCCESS"),
]


@pytest.mark.parametrize(("rollup", "asked"), [(AFTER_RERUN, True), (OLD_FAILURE_LEFT, False)])
def test_the_shapes_read_from_past_prs_decide_the_request(
    rig: Rig, rollup: list[dict[str, str]], asked: bool
) -> None:
    """試験 21: 走らせ直しの後の形（#244）なら頼み、古い落ちが残る形（#210）なら頼まない。"""
    pull = _prereg(rig)
    pull.required = required_checks_from_rollup(rollup)
    rig.step()
    assert bool(_calls(rig, pull.number)) is asked
    assert (pull.state is PrState.MERGED) is asked


# --- 試験 4: 拒否は待ち。道具の失敗にしない（仮置き 5） -------------------------------------------


def test_a_refusal_is_kept_and_the_runner_keeps_waiting(rig: Rig) -> None:
    pull = _prereg(rig)
    pull.merge_refusal = (
        "Pull request is not mergeable: the base branch policy prohibits the merge."
    )
    rig.step()
    rig.step()
    assert _calls(rig, pull.number) == [pull.commit, pull.commit]  # 1 歩に 1 回
    record = rig.state()["merge_requests"][str(pull.number)]
    assert record["count"] == 2 and record["head"] == pull.commit
    assert record["refusal"] == pull.merge_refusal
    assert "accepted" not in record
    assert _phase(rig) == "C2" and _reasons(rig) == set()
    assert "TOOL_FAILURE" not in rig.card(CARD_ID)["retries"]
    pull.merge_refusal = None
    rig.step()
    assert pull.state is PrState.MERGED


def test_a_long_refusal_is_cut_to_its_first_line(tmp_path: Path) -> None:
    from tools.ops.research_runner import adapters

    class _Done:
        returncode = 1
        stdout = b""
        stderr = ("x" * 300 + "\nsecond line\n").encode()

    seen: list[list[str]] = []

    def fake_run(args: list[str], **_: Any) -> _Done:
        seen.append(list(args))
        return _Done()

    original = adapters._run
    adapters._run = fake_run  # type: ignore[assignment]
    try:
        refusal = adapters.GhGitHub(tmp_path).request_merge(210, "f" * 40)
    finally:
        adapters._run = original
    assert refusal == "x" * 200
    assert seen == [["gh", "pr", "merge", "210", "--merge", "--match-head-commit", "f" * 40]]


def test_the_runner_code_never_names_the_admin_or_auto_merge_flags() -> None:
    """コードのどこにも管理者の迂回の旗と自動 merge の旗を書かない（決定 1、D25 §6.4）。"""
    found = [
        path.name
        for path in (ROOT / "tools/ops/research_runner").glob("*.py")
        if re.search(r"--(admin|auto)\b", path.read_text(encoding="utf-8"))
    ]
    assert found == []


# --- 試験 9・16: 止まったカードの枠の PR には頼む。固定の記録・開き直した PR には頼まない ---


def test_a_card_stopped_by_ci_resumes_when_its_fixed_pr_is_merged_by_the_runner(rig: Rig) -> None:
    pull = _prereg(rig)
    pull.ci_ok = False
    rig.step()  # 1 回目: 走らせ直す
    rig.step()  # 2 回目: 止まる
    assert _phase(rig) == "C13" and _reasons(rig) == {"CI_FAILED"}
    assert rig.world.merge_calls == []
    pull.ci_ok = True  # 原因が直って合格した
    rig.step()
    assert _calls(rig, pull.number) == [pull.commit]
    assert pull.state is PrState.MERGED
    assert _reasons(rig) == set()
    assert _phase(rig) in {"C3", "C4"}


def test_a_reopened_pr_is_never_asked_but_a_human_merge_still_resumes(rig: Rig) -> None:
    """決定 12: 人間が閉じて開き直した PR には、合格しても頼まない。人間が手で merge すれば
    `CI_FAILED` は外れる。"""
    pull = _prereg(rig)
    rig.github.close_pr(pull.number)
    rig.step()
    assert _phase(rig) == "C13" and _reasons(rig) == {"CI_FAILED"}
    rig.world.reopen(pull.number)
    for _ in range(3):
        rig.step()
    assert rig.world.merge_calls == []
    assert pull.number in rig.state()["closed_seen_prs"]
    rig.world.merge(pull.number)  # 人間が決定 8 の手順で merge した
    rig.step()
    assert _reasons(rig) == set()
    assert _events(rig, "merge_verified") == []  # 手の merge は後の確かめに回さない（仮置き 7）


def test_a_pr_closed_and_reopened_between_two_steps_is_not_asked(rig: Rig) -> None:
    """1 歩の間に閉じて開き直された PR も、出来事の歴史で見つけて頼まない（決定 12。設計適合
    レビューの軽い指摘 5）。"""
    pull = _prereg(rig)
    rig.github.close_pr(pull.number)
    rig.world.reopen(pull.number)
    rig.step()
    assert rig.world.merge_calls == []
    assert pull.state is PrState.OPEN
    assert pull.number in rig.state()["closed_seen_prs"]


def test_a_pr_outside_runner_branches_in_the_waiting_slot_is_not_asked(rig: Rig) -> None:
    rig.world.branches["feature/x"] = rig.world.main
    number = rig.world.open_pr("feature/x", "x", "本文")
    _inject(rig, "C10", pr={"kind": "report", "version": 2, "number": number})
    for _ in range(3):
        rig.step()
    assert rig.world.merge_calls == []
    assert rig.world.prs[number].state is PrState.OPEN


def _fix_pr(rig: Rig) -> FakePr:
    _inject(rig, "C11")
    rig.step()
    record = rig.world.exec_dir / "research/candidate_fixes" / ("a" * 64) / "1" / "1.yaml"
    record.parent.mkdir(parents=True)
    record.write_text("schema_version: 1\n", encoding="utf-8")
    rig.procs.finish("fix", 0)
    rig.step()
    return next(pr for pr in rig.world.prs.values() if pr.branch.startswith("candidate-fix/"))


def test_the_candidate_fixation_pr_is_never_asked(rig: Rig) -> None:
    """試験 16・12: 関所 1 の PR は合格が続いても、`ci_failed_prs` に入っても頼まない。"""
    fix = _fix_pr(rig)
    for _ in range(4):
        rig.step()
    assert rig.world.merge_calls == []
    assert fix.state is PrState.OPEN and _phase(rig) == "C11"
    fix.forced_fail = 2
    rig.step()
    rig.step()
    assert _phase(rig) == "C13" and fix.number in rig.card(CARD_ID)["checks"]["ci_failed_prs"]
    fix.forced_fail = 0
    for _ in range(3):
        rig.step()
    assert rig.world.merge_calls == []
    assert fix.state is PrState.OPEN


# --- 試験 10・22: merge の後の確かめ（決定 6・11、仮置き 6・7・15） -------------------------------


def test_a_bypassed_merge_stops_everything_and_no_further_merge_is_asked(rig: Rig) -> None:
    rig.world.rule_result = "bypass"
    pull = _prereg(rig)
    rig.step()
    assert pull.state is PrState.MERGED
    assert _global_reasons(rig) == {"MERGE_BYPASSED"}
    issue = rig.world.issue_for("MERGE_BYPASSED")
    assert issue.label == STOP_LABEL
    assert f"PR #{pull.number}" in issue.body and pull.merge_commit is not None
    assert pull.merge_commit[:7] in issue.body
    assert "1. 止めたまま（推奨）" in issue.body and "2. 続ける（記録を残して進める）" in issue.body
    # 止まっている間は、待ちの枠の PR が merge できると読めても頼まない（次の PR が入る前に見る）。
    rig.world.rule_result = "pass"
    rig.world.branches["runner/report-x"] = rig.world.main
    report = rig.world.open_pr("runner/report-x", "[runner] 報告", "本文")
    state = rig.state()
    state["cards_pr"] = {"number": report, "cards": []}
    StateStore(rig.paths.state_dir).save_global(GlobalState.from_json(state))
    rig.step()
    rig.step()
    assert _calls(rig, report) == []
    rig.world.answer(issue.number, "2")  # 続ける
    rig.step()
    assert "MERGE_BYPASSED" not in _global_reasons(rig) and issue.closed
    assert _calls(rig, report) == [rig.world.prs[report].commit]


def _tracked_cards_pr(rig: Rig) -> int:
    """発想役のカードの PR を 1 本、実行器が追っている形で置く（検査は合格）。"""
    rig.world.branches["runner/cards-x"] = rig.world.main
    number = rig.world.open_pr("runner/cards-x", "[runner] cards", "本文")
    state = rig.state()
    state["cards_pr"] = {"number": number, "cards": []}
    StateStore(rig.paths.state_dir).save_global(GlobalState.from_json(state))
    return number


def test_a_bypass_in_the_same_step_stops_the_next_merge(rig: Rig) -> None:
    """Codex 1 巡目の指摘 1: 同じ 1 歩で 2 本が merge できると読めても、1 本目の merge が迂回
    なら、2 本目を頼む前に止まる（決定 6「次の PR が入る前に見られます」）。"""
    rig.world.rule_result = "bypass"
    pull = _prereg(rig)
    cards = _tracked_cards_pr(rig)
    rig.step()
    assert pull.state is PrState.MERGED
    assert _global_reasons(rig) == {"MERGE_BYPASSED"}
    assert _calls(rig, cards) == []
    assert rig.world.prs[cards].state is PrState.OPEN


def test_an_unverified_merge_holds_the_next_merge_until_it_is_settled(rig: Rig) -> None:
    """前の merge の記録がまだ見つからない間は次の merge を頼まない。1 時間で知らせに回れば
    頼む（決定 11 で止まらない）。"""
    rig.world.rule_result = None
    pull = _prereg(rig)
    cards = _tracked_cards_pr(rig)
    rig.step()
    assert pull.state is PrState.MERGED
    assert _calls(rig, cards) == []
    rig.step()
    assert _calls(rig, cards) == []
    rig.world.rule_result = "pass"
    rig.step(minutes=60)
    assert [issue for issue in rig.world.issues.values() if issue.title == NOTICE_TITLE]
    assert _calls(rig, cards) == [rig.world.prs[cards].commit]
    assert rig.world.prs[cards].state is PrState.MERGED


def test_a_failed_stop_issue_keeps_the_bypass_to_retry(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex 1 巡目の指摘 2: 止まりの issue を作れなかったら、確かめ待ちから外さず次の 1 歩で
    もう一度止まる（止まりを失わない）。"""
    from tests.fixtures.research_runner import FakeGitHub
    from tools.ops.hypothesis_cards.repo import ToolFailure

    rig.world.rule_result = "bypass"
    pull = _prereg(rig)
    original = FakeGitHub.create_issue
    failing = {"on": True}

    def flaky(self: FakeGitHub, *, title: str, body: str, label: str) -> int:
        if failing["on"]:
            raise ToolFailure("gh issue create: 502")
        return original(self, title=title, body=body, label=label)

    monkeypatch.setattr(FakeGitHub, "create_issue", flaky)
    rig.step()
    assert pull.state is PrState.MERGED
    assert _global_reasons(rig) == set()
    assert [item["pr"] for item in rig.state()["merge_checks"]] == [pull.number]
    failing["on"] = False
    rig.step()
    assert _global_reasons(rig) == {"MERGE_BYPASSED"}
    assert rig.state()["merge_checks"] == []


class _Crash(BaseException):
    """実行器のプロセスが途中で止まった（`ToolFailure` ではない）。"""


def test_a_merge_accepted_just_before_a_crash_is_still_checked(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex 1 巡目の指摘 3: GitHub が頼みを受けた直後、記録を保存する前に実行器が止まっても、
    頼む前に保存した「頼んでいる途中」の印から、次の 1 歩でその merge を確かめる。"""
    from tests.fixtures.research_runner import FakeGitHub

    rig.world.rule_result = "bypass"
    pull = _prereg(rig)
    original = FakeGitHub.request_merge

    def crash_after(self: FakeGitHub, number: int, head: str) -> str | None:
        original(self, number, head)
        raise _Crash

    monkeypatch.setattr(FakeGitHub, "request_merge", crash_after)
    monkeypatch.setattr(StateStore, "save_card", lambda self, value: None)
    with pytest.raises(_Crash):
        rig.step()
    monkeypatch.undo()
    assert pull.state is PrState.MERGED
    assert rig.state()["merge_requests"][str(pull.number)]["inflight"] == pull.commit
    rig.step()
    assert _global_reasons(rig) == {"MERGE_BYPASSED"}


def test_a_human_merge_after_a_refusal_is_not_checked(rig: Rig) -> None:
    """拒まれた後に人間が手で merge した PR は、後の確かめに回さない（仮置き 7）。"""
    rig.world.rule_result = "bypass"
    pull = _prereg(rig)
    pull.merge_refusal = "Pull request is not mergeable"
    rig.step()
    rig.world.merge(pull.number)  # 人間が承認して手で merge した
    rig.step()
    assert _global_reasons(rig) == set()
    assert rig.state()["merge_checks"] == []


def test_an_unverifiable_merge_raises_one_notice_without_stopping(rig: Rig) -> None:
    rig.world.rule_results_broken = True
    pull = _prereg(rig)
    rig.step()
    assert pull.state is PrState.MERGED
    for _ in range(10):  # 1 時間までは読み直すだけ
        rig.step()
    assert not [issue for issue in rig.world.issues.values() if issue.title == NOTICE_TITLE]
    rig.step(minutes=15)
    (notice,) = [issue for issue in rig.world.issues.values() if issue.title == NOTICE_TITLE]
    assert notice.label == NOTICE_LABEL and notice.label != STOP_LABEL
    assert f"PR #{pull.number}" in notice.body and "読めない" in notice.body
    assert _global_reasons(rig) == set() and _reasons(rig) == set()  # 止まらない
    assert rig.state()["merge_checks"] == []
    assert len(_events(rig, "merge_unverified")) == 1
    # 実行器は知らせの issue のコメントを読まない（番号を書いても何も起きない）。
    rig.world.answer(notice.number, "1")
    rig.step()
    assert not notice.closed and _global_reasons(rig) == set()


def test_the_notice_issue_collects_lines_until_a_human_closes_it(rig: Rig) -> None:
    """2 件目からは開いている同じ issue に追記し、人間が閉じた後の 1 件目で新しく作る。"""
    rig.world.rule_result = None  # 記録が見つからない
    state = GlobalState(boot_id="boot-1", weekly_last_week="2026-11-16")
    at = format_time(rig.clock.now())
    state.merge_checks = [
        {"pr": 301, "commit": "1" * 40, "merged_at": at},
        {"pr": 302, "commit": "2" * 40, "merged_at": at},
    ]
    StateStore(rig.paths.state_dir).save_global(state)
    rig.step(minutes=61)
    (notice,) = [issue for issue in rig.world.issues.values() if issue.title == NOTICE_TITLE]
    assert "PR #301" in notice.body and "見つからない" in notice.body
    assert [comment.body for comment in notice.comments if "PR #302" in comment.body]
    rig.github.close_issue(notice.number)  # 人間が閉じた
    state = GlobalState.from_json(rig.state())
    state.merge_checks = [
        {"pr": 303, "commit": "3" * 40, "merged_at": format_time(rig.clock.now())}
    ]
    StateStore(rig.paths.state_dir).save_global(state)
    rig.step(minutes=61)
    notices = [issue for issue in rig.world.issues.values() if issue.title == NOTICE_TITLE]
    assert len(notices) == 2 and "PR #303" in notices[1].body
    assert rig.state()["notice_issue"] == notices[1].number


# --- 試験 18（第3.10節の 1）: 送り直しの後に古い実行記録の PR が開き直されて merge された ---------


def test_a_resent_run_record_pr_whose_rows_came_in_another_way_is_not_waited_for(
    rig: Rig,
) -> None:
    rig.step()
    rig.step()
    assert _phase(rig) == "C4"
    rig.wrapper.finish(0, 0, lines=2)
    rig.step()
    (old,) = [pr for pr in rig.world.routine() if pr.branch == "runner/exec"]
    rig.github.close_pr(old.number)  # merge されずに閉じられた
    rig.step()
    assert _reasons(rig) == {"CI_FAILED"}
    rig.world.answer(rig.world.issue_for("CI_FAILED").number, "2")  # このカードを終える
    for _ in range(3):
        rig.step()
        resent = [pr for pr in rig.world.routine() if pr.branch == "runner/exec"][1:]
        if resent:
            break
    (new,) = resent
    assert new.commit == old.commit
    new.merge_refusal = "Pull request is not mergeable"  # 新しい PR はまだ入らない
    rig.world.reopen(old.number)  # 人間が古い PR を開き直して手で merge した
    rig.world.merge(old.number)
    before = _calls(rig, new.number)
    rig.step()
    assert rig.state()["exec_pr"] is None  # 待ち続けない
    assert new.state is PrState.CLOSED  # 残っていた新しい PR は閉じた
    assert _calls(rig, old.number) == []  # 古い PR には頼まない（行 8）
    assert _calls(rig, new.number) == before  # 中身が入った後の新しい PR にも頼まない
    rows = rig.world.files(rig.world.main)["research/trial_ledger.jsonl"].splitlines()
    assert len(rows) == len(set(rows))  # 台帳の行は 1 回だけ入った


def test_a_closed_resent_run_record_pr_whose_rows_came_in_another_way_is_released(
    rig: Rig,
) -> None:
    """Codex 3 巡目: 送り直した新しい実行記録の PR を人間が閉じ、その後に古い PR を開き直して
    merge した。新しい PR は閉じていても merge と同じに扱い、待ちの枠を空け、その PR が原因の
    `CI_FAILED` を外す（閉じた PR は閉じ直さない。どちらの PR にも頼まない）。"""
    rig.step()
    rig.step()
    rig.wrapper.finish(0, 0, lines=2)
    rig.step()
    (old,) = [pr for pr in rig.world.routine() if pr.branch == "runner/exec"]
    rig.github.close_pr(old.number)
    rig.step()
    rig.world.answer(rig.world.issue_for("CI_FAILED").number, "2")  # このカードを終える
    for _ in range(3):
        rig.step()
        resent = [pr for pr in rig.world.routine() if pr.branch == "runner/exec"][1:]
        if resent:
            break
    (new,) = resent
    rig.github.close_pr(new.number)  # 人間が新しい PR を閉じた
    rig.step()
    assert _reasons(rig) == {"CI_FAILED"}
    assert rig.card(CARD_ID)["checks"]["ci_failed_prs"] == [new.number]
    rig.world.reopen(old.number)  # 人間が古い PR を開き直して手で merge した
    rig.world.merge(old.number)
    before = list(rig.world.merge_calls)
    rig.step()
    assert rig.state()["exec_pr"] is None
    assert _reasons(rig) == set()
    assert _phase(rig) == "C14"
    assert new.state is PrState.CLOSED
    assert rig.world.merge_calls == before


# --- 試験 13: 必須の検査の名前の定数がワークフローのジョブの名前と一致する（仮置き 2） ------------


def test_the_required_check_names_match_the_workflow_job_names() -> None:
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    ledger = yaml.safe_load((ROOT / ".github/workflows/ledger.yml").read_text(encoding="utf-8"))
    names = {job["name"] for job in ci["jobs"].values()} | {
        job["name"] for job in ledger["jobs"].values()
    }
    assert set(REQUIRED_CHECKS) <= names
    assert ci["jobs"]["checks"]["name"] == LINT
    assert ledger["jobs"]["ledger"]["name"] == LEDGER


# --- 週の要約 -------------------------------------------------------------------------------------


def test_the_weekly_summary_counts_bypassed_and_unverified_merges() -> None:
    from tools.ops.research_runner.texts import WeeklyCounts, weekly_body

    quiet = weekly_body(start="a", end="b", counts=WeeklyCounts())
    assert "merge の後の確かめ" not in quiet
    noisy = weekly_body(
        start="a", end="b", counts=WeeklyCounts(merges_bypassed=1, merges_unverified=2)
    )
    assert "merge の後の確かめ: 迂回 1、確かめられなかった 2" in noisy
