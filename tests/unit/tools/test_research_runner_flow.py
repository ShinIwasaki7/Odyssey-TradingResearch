"""Voyager Research Engine の一巡の通し（D25 §2.1 の段 1〜9、表 2-1 の主な遷移）
を人工の世界で確かめる。

本物の run・GitHub・エージェントは使わない（`tests.fixtures.research_runner`）。
Voyager Research Engine が作った定型 PR には
CI の段（`tools.ops.runner_ci`）の検査 1〜8 を本物のまま当て、全部が通ることを確かめる。
成績の数値・判定の値は扱わない（台帳の行・記録はすべて人工）。
"""

from __future__ import annotations

import base64
import json
import signal
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.hypothesis_cards import RATIONALE, card_bytes, card_data, with_rationale
from tests.fixtures.research_runner import FINAL, Rig, make_rig
from tests.fixtures.runner_ci import final_ledger
from tools.ops.hypothesis_cards.emit import dump_document
from tools.ops.research_runner.ports import (
    ChangeOutput,
    PrState,
    ReportOutput,
    VerdictOutput,
    WorkerPoll,
    WorkerStatus,
)
from tools.ops.research_runner.resources import PARALLEL, SERIAL, estimate_seconds
from tools.ops.research_runner.runner import Runner
from tools.ops.research_runner.state import OpenReason, StateStore

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

CARD_ID = "h-20261120-dual-ema"
EXPERIMENT = "c_h20261120_dual_ema_gbpusd"
QUEUE = f"research/hypotheses/queue/{CARD_ID}.yaml"
MEMO = "cd" * 32


def _change(from_version: int, operations: list[dict[str, Any]]) -> bytes:
    return dump_document(
        {
            "schema_version": 1,
            "card": CARD_ID,
            "from_version": from_version,
            "decision": "CHANGE",
            "change_kind": "PARAMETERS",
            "operations": operations,
            "reason": "長い側の移動平均を広げると取引の数がどう変わるかを見る",
            "prediction": "取引が減り、横ばいの局面での負けが減る",
            "memo_sha256": MEMO,
        }
    )


FIRST = _change(
    1,
    [
        {
            "op": "set_axis_values",
            "instance": "slow_ema",
            "parameter": "period",
            "values": [100, 150],
        }
    ],
)
SECOND = _change(
    2,
    [
        {"op": "remove_axis", "instance": "take_profit", "parameter": "reward_risk"},
        {
            "op": "set_axis_values",
            "instance": "slow_ema",
            "parameter": "period",
            "values": [60, 80, 100, 150],
        },
    ],
)


def _analysis(raw: bytes, decision: str = "CHANGE") -> ChangeOutput:
    return ChangeOutput(decision, raw, "analysis/memo.md", MEMO)


def _ambiguous(raw: bytes) -> ChangeOutput:
    return ChangeOutput("AMBIGUOUS", raw, "analysis/memo.md", MEMO, "NO_RULE")


REPORT = ReportOutput(
    prediction="上昇の局面で取引が多いと予想した",
    change_reasons=("長い側を広げて取引を絞る", "利確の軸を外して試行を揃える"),
    change_contents=("長い側の期間の格子を変えた", "利確の倍率の軸を外した"),
    comparison_path="analysis/comparison.md",
    comparison_sha256="ef" * 32,
)


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    made = make_rig(tmp_path)
    made.world.put_on_main({QUEUE: card_bytes(card_data())})
    return made


def _assert_ci_passed(rig: Rig) -> None:
    for pr in rig.world.routine():
        assert pr.ci_ok, (pr.branch, pr.ci_messages)


def _phase(rig: Rig, card: str = CARD_ID) -> str:
    return str(rig.card(card)["phase"])


def _until(rig: Rig, phase: str, *, card: str = CARD_ID, limit: int = 6) -> None:
    """カードが `phase` になるまで「1 歩」を進める（`limit` 歩まで）。"""
    path = rig.paths.state_dir / "cards" / f"{card}.json"
    for _ in range(limit):
        if path.is_file() and _phase(rig, card) == phase:
            return
        rig.step()
    assert _phase(rig, card) == phase


def _run_version(rig: Rig, version: int) -> None:
    """版 `version` の run が起動している状態から、run を終えて記録の PR を作るまで進める。"""
    _until(rig, "C4")
    assert rig.card(CARD_ID)["version"] == version
    rig.wrapper.finish(len(rig.wrapper.launched) - 1, 0, lines=2)
    rig.step()


def test_a_human_card_goes_through_the_whole_loop(rig: Rig) -> None:
    """取り出し → 事前登録 → 実行 → 記録 → 改善 2 回 → 報告 → 検証 → 審査 → 関所 1 → 最終検証。"""
    workers = rig.workers
    workers.add("analyst_change", _analysis(FIRST))
    workers.add("analyst_change", _analysis(SECOND))
    workers.add("analyst_report", REPORT)
    workers.add("verifier", VerdictOutput(True))

    rig.step()  # T1・T2: 取り出し、検査、事前登録の定型 PR
    assert _phase(rig) == "C2"
    prereg = rig.world.routine()[0]
    assert prereg.branch == f"runner/prereg-{CARD_ID}-v1"
    # 自動 merge は指定しない。merge は検査の合格を読んだ次の 1 歩で
    # Voyager Research Engine が頼む（D33 の決定 1）。
    assert not prereg.auto
    assert rig.world.merge_calls == []
    _assert_ci_passed(rig)

    rig.step()  # T5・T7: merge → 起動（空きが 2 つなので並列を要求し、枠を 2 つ使う）
    assert _phase(rig) == "C4"
    assert rig.world.merge_calls == [(prereg.number, prereg.commit)]
    assert rig.wrapper.launched[0]["mode"] == "parallel"
    assert rig.card(CARD_ID)["run"]["slots"] == 2
    # 並列で起動した run の見積りは順番の値の半分。上限はその 2 倍（D25 の仮置き 17・31）。
    assert rig.card(CARD_ID)["run"]["mode"] == PARALLEL
    assert rig.card(CARD_ID)["run"]["estimate_seconds"] == estimate_seconds(4, mode=PARALLEL)
    assert rig.card(CARD_ID)["run"]["estimate_seconds"] == estimate_seconds(4, mode=SERIAL) // 2
    assert rig.card(CARD_ID)["run"]["limit_seconds"] == 2 * estimate_seconds(4, mode=PARALLEL)

    _run_version(rig, 1)  # T8: 記録の PR（台帳の追記と数値なしの実行記録）
    exec_pr = rig.world.routine()[-1]
    assert exec_pr.branch == "runner/exec"
    assert f"research/loops/{CARD_ID}/run_v1.yaml" in rig.world.files(exec_pr.commit)
    _assert_ci_passed(rig)

    _until(rig, "C2")  # T14: merge → 分析役（版 1）→ 改善の事前登録の PR（版 2）
    assert rig.card(CARD_ID)["version"] == 2
    assert "reproduce:" in " ".join(rig.procs.spawned)  # 元の実験の再現（決定 107）
    _assert_ci_passed(rig)
    rig.procs.finish("reproduce", 0)

    _run_version(rig, 2)  # 版 2（再現が終わって枠が空いた）
    assert rig.card(CARD_ID)["repro"] == "MATCH"
    _until(rig, "C2")  # 版 2 の記録の merge → 分析役 → 版 3 の事前登録
    assert rig.card(CARD_ID)["version"] == 3
    _run_version(rig, 3)
    _until(rig, "C10")  # T15・T21・T22: 版 3 の記録 → 報告 → 検証 → 一巡の報告の PR
    report = [pr for pr in rig.world.routine() if pr.branch == f"runner/report-{CARD_ID}"]
    assert report and report[0].title == f"[runner] 一巡の報告 {CARD_ID} v3"
    _assert_ci_passed(rig)
    rig.step()
    assert "--execution" in rig.procs.by_kind("review")["command"]

    _until(rig, "C10")
    rig.procs.finish("review", 0)  # 審査が「進める」（行は人工の世界では足さない）
    _until(rig, "C11")  # T28: C11 → 固定の前の検査を起動
    rig.step()
    fix = rig.procs.by_kind("fix")
    record = rig.world.exec_dir / "research/candidate_fixes" / ("a" * 64) / "1" / "1.yaml"
    record.parent.mkdir(parents=True)
    record.write_text("schema_version: 1\n", encoding="utf-8")
    rig.procs.finish("fix", 0, output="固定の前の確かめ: 9 項目 合格\n")
    assert fix["command"][5] == "fix"
    rig.step()  # 関所 1 の PR（定型でない。自動 merge を付けない）
    fix_pr = [pr for pr in rig.world.prs.values() if pr.branch.startswith("candidate-fix/")]
    assert len(fix_pr) == 1 and not fix_pr[0].auto
    assert fix_pr[0].title.startswith("[関所 1] ")
    assert not record.exists()
    rig.world.merge(fix_pr[0].number)  # 人間の merge（関所 1）

    _until(rig, "C12")  # T33・T35: 最終検証を主の worktree で起動
    rig.step()
    final = rig.procs.by_kind("final-validate")
    assert final["cwd"] == rig.world.repo
    (rig.world.repo / FINAL).write_bytes(final_ledger(rig.world.repo / "tmp", 1))
    rig.procs.finish("final-validate", 0)
    _until(rig, "C14")  # 最終検証の台帳の行の定型 PR → merge → 主の worktree を戻して早送り
    final_pr = [pr for pr in rig.world.routine() if pr.branch.startswith("runner/final-")]
    assert final_pr and final_pr[0].branch == f"runner/final-{EXPERIMENT}-1"
    _assert_ci_passed(rig)
    assert rig.world.main_head == rig.world.main
    assert not [issue for issue in rig.world.open_issues() if issue.label == "runner-stop"]


def test_the_gate_1_pr_reads_the_card_that_the_report_pr_moved_to_done(rig: Rig) -> None:
    """通常の順番（一巡の報告の PR が先に merge され、カードが `done/` に移った後に関所 1 の PR を
    作る）でも、本文に種類の札と理由の欄の 3 つの文が載る（D47 §3.5・§11.2 の PR1-8）。"""
    rig.world.put_on_main({QUEUE: card_bytes(with_rationale(card_data(), kind="CARRY"))})
    rig.workers.add("analyst_change", _analysis(FIRST))
    rig.workers.add("analyst_change", _analysis(SECOND))
    rig.workers.add("analyst_report", REPORT)
    rig.workers.add("verifier", VerdictOutput(True))
    _run_version(rig, 1)
    _until(rig, "C2")
    rig.procs.finish("reproduce", 0)
    _run_version(rig, 2)
    _until(rig, "C2")
    _run_version(rig, 3)
    _until(rig, "C10")
    rig.step()
    rig.procs.finish("review", 0)
    _until(rig, "C11")
    (report,) = [pr for pr in rig.world.routine() if pr.branch == f"runner/report-{CARD_ID}"]
    assert report.state is PrState.MERGED
    files = rig.world.files(rig.world.main)
    assert f"research/hypotheses/done/{CARD_ID}.yaml" in files
    assert f"research/hypotheses/taken/{CARD_ID}.yaml" not in files
    rig.step()
    record = rig.world.exec_dir / "research/candidate_fixes" / ("a" * 64) / "1" / "1.yaml"
    record.parent.mkdir(parents=True)
    record.write_text("schema_version: 1\n", encoding="utf-8")
    rig.procs.finish("fix", 0)
    rig.step()
    (fix,) = [pr for pr in rig.world.prs.values() if pr.branch.startswith("candidate-fix/")]
    assert "カードが読めなかった" not in fix.body
    assert "- 案の種類: キャリー" in fix.body
    assert all(text in fix.body for text in RATIONALE.values())


def test_the_wrapper_before_pr_b_stops_everything_without_launching(rig: Rig) -> None:
    """包みが D26 の PR-B の前なら、何も起動せずに全体の停止（D25 §8）。そろえば自動で解ける。"""
    rig.wrapper.ready = False
    rig.step()
    assert rig.state()["reasons"][0]["reason"] == "TOOL_FAILURE_GLOBAL"
    issue = rig.world.issue_for("TOOL_FAILURE")
    assert issue.label == "runner-stop"
    assert "【何を決めるか】" in issue.body and "1. " in issue.body
    assert not rig.wrapper.launched and not rig.world.prs
    rig.step()
    stops = [issue for issue in rig.world.issues.values() if issue.label == "runner-stop"]
    assert len(stops) == 1  # 同じ理由で issue を増やさない
    rig.wrapper.ready = True
    rig.step()
    assert rig.state()["reasons"] == []
    assert issue.closed
    assert _phase(rig) == "C2"


def test_resuming_a_global_stop_keeps_it_until_the_preconditions_hold(rig: Rig) -> None:
    """前提がそろわない間は、「再開」の答えでも全体の停止を外さない（安全側の検査を飛ばさない）。"""
    rig.wrapper.ready = False
    rig.step()
    issue = rig.world.issue_for("TOOL_FAILURE")
    rig.world.answer(issue.number, "2")  # 再開
    rig.step()
    assert [item["reason"] for item in rig.state()["reasons"]] == ["TOOL_FAILURE_GLOBAL"]
    assert not issue.closed
    assert not rig.wrapper.launched and not rig.world.prs
    assert not (rig.paths.state_dir / "cards" / f"{CARD_ID}.json").exists()  # 取り出さない
    rig.wrapper.ready = True
    rig.step()
    assert rig.state()["reasons"] == [] and issue.closed


def test_a_committed_run_record_is_sent_after_a_failed_push(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """実行記録をコミットした後に push が失敗しても、次の 1 歩はコミットし直さずに push と
    PR の作成から続ける（未送信のコミットを merge 済みと取り違えない）。"""
    from tests.fixtures.research_runner import FakeGit
    from tools.ops.hypothesis_cards.repo import ToolFailure

    _launch(rig)
    original = FakeGit.exec_push
    calls = {"push": 0}

    def flaky(self: FakeGit) -> None:
        calls["push"] += 1
        if calls["push"] == 1:
            raise ToolFailure("push が一時的に失敗した（試験）")
        original(self)

    monkeypatch.setattr(FakeGit, "exec_push", flaky)
    rig.wrapper.finish(0, 0, lines=2)
    notes = rig.step()
    assert any("push が一時的に失敗した" in note for note in notes)
    assert rig.state()["exec_sending"] is not None and rig.state()["exec_pr"] is None
    committed = rig.world.exec_head
    rig.step()
    assert rig.world.exec_head == committed  # コミットし直さない
    assert rig.state()["exec_sending"] is None
    assert rig.state()["exec_queue"] == []
    exec_prs = [pr for pr in rig.world.routine() if pr.branch == "runner/exec"]
    assert len(exec_prs) == 1 and exec_prs[0].commit == committed
    _assert_ci_passed(rig)
    _until(rig, "C7")  # merge → 分析へ


class _Crash(BaseException):
    """Voyager Research Engine のプロセスが途中で止まった（停電・強制終了の代わり。
    `ToolFailure` ではない）。"""


def test_the_run_record_pr_body_is_made_from_the_committed_files(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """コミットの後に台帳へ行が足されても（別の run の追記など）、実行記録の PR の本文の SHA-256 と
    行数はコミットした中身から作り、CI の照合を通る（Codex 3 巡目の指摘 2）。"""
    from tests.fixtures.research_runner import TRIAL, FakeGit

    _launch(rig)
    original = FakeGit.exec_commit
    calls = {"commit": 0}

    def commit_then_append(self: FakeGit, paths: Any, message: str) -> str:
        head = original(self, paths, message)
        calls["commit"] += 1
        if calls["commit"] == 1:
            rig.wrapper.append_lines(1)  # コミットの直後に台帳へ 1 行足された
        return head

    monkeypatch.setattr(FakeGit, "exec_commit", commit_then_append)
    rig.wrapper.finish(0, 0, lines=2)
    rig.step()
    exec_prs = [pr for pr in rig.world.routine() if pr.branch == "runner/exec"]
    assert len(exec_prs) == 1
    assert exec_prs[0].ci_ok, exec_prs[0].ci_messages
    assert "行 2" in exec_prs[0].body
    committed = rig.world.files(exec_prs[0].commit)[TRIAL]
    assert len(committed.splitlines()) == 2


def test_a_run_record_committed_just_before_the_runner_stopped_is_sent(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """実行記録をコミットした直後（送信待ちの印を書く前）に Voyager Research Engine が止まっても、
    次の 1 歩は
    そのコミットを送る（merge 済みと取り違えず、コミットし直さない）。"""
    from tests.fixtures.research_runner import FakeGit

    _launch(rig)
    original = FakeGit.exec_commit

    def commit_then_stop(self: FakeGit, paths: Any, message: str) -> str:
        original(self, paths, message)
        raise _Crash

    monkeypatch.setattr(FakeGit, "exec_commit", commit_then_stop)
    rig.wrapper.finish(0, 0, lines=2)
    with pytest.raises(_Crash):
        rig.step()
    monkeypatch.undo()
    committed = rig.world.exec_head
    rig.step()
    assert rig.world.exec_head == committed
    exec_prs = [pr for pr in rig.world.routine() if pr.branch == "runner/exec"]
    assert len(exec_prs) == 1 and exec_prs[0].commit == committed
    _assert_ci_passed(rig)
    _until(rig, "C7")


def test_a_run_launched_just_before_the_runner_stopped_is_adopted(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """包みが run を起動した直後（状態を保存する前）に Voyager Research Engine が止まっても、
    次の 1 歩は包みの
    `launch.json` からその run を引き取り、起動し直さない（枠も数える）。"""
    from tests.fixtures.research_runner import FakeWrapper

    rig.step()
    original = FakeWrapper.launch

    def launch_then_stop(self: FakeWrapper, **kw: Any) -> int:
        original(self, **kw)
        raise _Crash

    monkeypatch.setattr(FakeWrapper, "launch", launch_then_stop)
    with pytest.raises(_Crash):
        rig.step()
    monkeypatch.undo()
    assert _phase(rig) == "C3"
    rig.step()
    assert _phase(rig) == "C4"
    assert len(rig.wrapper.launched) == 1
    assert "TOOL_FAILURE" not in rig.card(CARD_ID)["retries"]
    rig.wrapper.finish(0, 0, lines=2)
    _until(rig, "C7")
    _assert_ci_passed(rig)


def test_a_rejected_card_is_moved_to_done_and_three_in_a_row_stop(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    for index, title in enumerate(("bad-one", "bad-two", "bad-three")):
        data = card_data(title=title, created_at=f"2026-11-2{index}T03:00:00Z")
        data["evidence_estimate"]["reaches_floor"] = "UNLIKELY"
        rig.world.put_on_main({f"research/hypotheses/queue/{data['id']}.yaml": card_bytes(data)})
        rig.clock.advance(minutes=1)
    for _ in range(3):
        rig.step()
    _assert_ci_passed(rig)
    done = [pr for pr in rig.world.routine() if pr.branch.startswith("runner/report-")]
    assert len(done) == 3
    assert all(pr.title.endswith(" v0") for pr in done)
    assert rig.state()["reasons"][0]["reason"] == "REJECT_THREE_IN_A_ROW"
    issue = rig.world.issue_for("REJECT_THREE_IN_A_ROW")
    rig.world.answer(issue.number, " 2 ")
    rig.step()
    assert rig.state()["reasons"] == [] and rig.state()["reject_streak"] == 0


def _launch(rig: Rig) -> None:
    rig.step()
    rig.step()
    assert _phase(rig) == "C4"


def test_a_run_over_twice_the_estimate_is_paused_and_resumed(rig: Rig) -> None:
    _launch(rig)
    run_pid = rig.wrapper.launched[0]["pids"][0]
    limit = int(rig.card(CARD_ID)["run"]["limit_seconds"])
    assert limit == 2 * estimate_seconds(4, mode=PARALLEL)  # 並列の見積り（半分）の 2 倍
    rig.step(minutes=limit / 60 - 5)  # 上限の手前では止めない
    assert _phase(rig) == "C4"
    assert not [signal_ for _, signal_ in rig.procs.signals if signal_ == signal.SIGSTOP]
    rig.step(minutes=6)  # T10
    assert _phase(rig) == "C5"
    assert (run_pid, signal.SIGSTOP) in rig.procs.signals
    issue = rig.world.issue_for("RUN_OVER_ESTIMATE")
    rig.world.answer(issue.number, "他: 少し待って")
    rig.step(minutes=30)
    assert _phase(rig) == "C5" and not issue.closed
    rig.world.answer(issue.number, "1")
    rig.step(minutes=10)  # T11: 再開し、上限を「止めた時点まで＋見積り 1 倍」に
    run = rig.card(CARD_ID)["run"]
    assert _phase(rig) == "C4" and issue.closed
    assert (run_pid, signal.SIGCONT) in rig.procs.signals
    assert run["paused_seconds"] >= 40 * 60
    # 再開の後の上限は「止めた時点まで＋状態に残る見積り 1 倍」（並列の見積り）。
    assert run["estimate_seconds"] == estimate_seconds(4, mode=PARALLEL)
    assert run["limit_seconds"] == pytest.approx(
        limit + 60 + estimate_seconds(4, mode=PARALLEL), abs=600
    )


def test_ending_a_paused_run_terminates_the_group_and_moves_the_card(rig: Rig) -> None:
    _launch(rig)
    run_pid = rig.wrapper.launched[0]["pids"][0]
    rig.step(minutes=int(rig.card(CARD_ID)["run"]["limit_seconds"]) / 60 + 1)
    issue = rig.world.issue_for("RUN_OVER_ESTIMATE")
    rig.world.answer(issue.number, "2")
    rig.step()  # T12: SIGTERM の後に SIGCONT、終わりを確かめてから done/ へ
    assert rig.procs.signals[-2:] == [(run_pid, signal.SIGTERM), (run_pid, signal.SIGCONT)]
    assert _phase(rig) == "C14"
    assert rig.card(CARD_ID)["outcome"] == "RUN_OVER_ESTIMATE"
    rig.step()
    done = [pr for pr in rig.world.routine() if pr.branch == f"runner/report-{CARD_ID}"]
    assert done and done[0].ci_ok, done[0].ci_messages


def test_ending_a_paused_run_sends_its_leftover_ledger_line(rig: Rig) -> None:
    """一時停止の後に「終える」を選んでも、残った開始の行を実行記録の PR で送る（残すと後の
    カードが起動できない。仮置き 11）。"""
    _launch(rig)
    rig.wrapper.append_lines(1)  # 開始の行（未コミット）
    rig.step(minutes=int(rig.card(CARD_ID)["run"]["limit_seconds"]) / 60 + 1)
    issue = rig.world.issue_for("RUN_OVER_ESTIMATE")
    rig.world.answer(issue.number, "2")
    for _ in range(3):
        rig.step()
    assert _phase(rig) == "C14"
    exec_prs = [pr for pr in rig.world.routine() if pr.branch == "runner/exec"]
    assert exec_prs and exec_prs[0].ci_ok, exec_prs[0].ci_messages
    assert exec_prs[0].state.name == "MERGED"
    assert rig.state()["exec_queue"] == [] and rig.state()["exec_pr"] is None


def test_a_failed_run_is_rerun_as_a_new_attempt_after_the_answer(rig: Rig) -> None:
    _launch(rig)
    rig.wrapper.finish(0, 1)
    rig.step()  # T9
    assert _phase(rig) == "C13"
    assert rig.state()["failure_streaks"]["run"] == 1
    issue = rig.world.issue_for("RUN_FAILED")
    rig.world.answer(issue.number, "1")
    rig.step()  # 包みのファイルを runner_attempts/1/ に移して C3 → 起動し直す
    version_dir = rig.world.repo / "runs/experiments" / EXPERIMENT / "v1"
    assert (version_dir / "runner_attempts/1/launch.json").is_file()
    assert _phase(rig) == "C4"
    assert rig.card(CARD_ID)["run"]["attempt"] == 2
    assert len(rig.wrapper.launched) == 2


def test_two_failures_of_the_same_kind_stop_everything(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    cards = []
    for title, symbol in (("first-card", "GBPUSD"), ("second-card", "AUDUSD")):
        data = card_data(title=title, symbol=symbol)
        cards.append(data["id"])
        rig.world.put_on_main({f"research/hypotheses/queue/{data['id']}.yaml": card_bytes(data)})
        rig.clock.advance(minutes=1)
    _until(rig, "C4", card=cards[0])
    rig.wrapper.finish(0, 1)
    _until(rig, "C4", card=cards[1])
    assert rig.state()["failure_streaks"]["run"] == 1
    rig.wrapper.finish(1, 1)
    rig.step()
    assert "SAME_FAILURE_TWICE" in {item["reason"] for item in rig.state()["reasons"]}


def test_the_lock_refusal_is_not_a_failure_and_waits(rig: Rig) -> None:
    _launch(rig)
    rig.wrapper.finish(0, rig.wrapper.locked_code, lines=0)
    rig.step()
    assert _phase(rig) == "C3"
    assert rig.state()["failure_streaks"].get("run", 0) == 0
    rig.step()
    assert len(rig.wrapper.launched) == 1  # 15 分は待つ
    rig.step(minutes=15)
    assert len(rig.wrapper.launched) == 2


def test_a_vanished_run_without_an_exit_code_is_a_failure(rig: Rig) -> None:
    """起動し直した後（G2 → e17）に run のプロセスが消えていて exit_code.txt が無い: T9。"""
    _launch(rig)
    rig.procs.alive_pids -= set(rig.wrapper.launched[0]["pids"])
    rig.system.boot = "boot-2"
    notes = rig.step()
    assert any("起動し直した" in note for note in notes)
    assert _phase(rig) == "C13"
    assert rig.world.issue_for("RUN_FAILED")


def _boottime(sec: int, usec: int = 527424, when: str = "Wed Nov 25 10:18:03 2026") -> str:
    """`sysctl -n kern.boottime` の出力の形（値は人工）。"""
    return f"{{ sec = {sec}, usec = {usec} }} {when}"


def _restarted(notes: tuple[str, ...]) -> bool:
    return any("起動し直した" in note for note in notes)


@pytest.mark.parametrize(
    ("shift", "expected"),
    [(0, False), (3, False), (-5, False), (120, False), (-120, False), (121, True), (-121, True)],
)
def test_only_a_boot_time_shift_over_120_seconds_is_a_restart(
    rig: Rig, shift: int, expected: bool
) -> None:
    """秒の差が 120 秒以内なら同じ起動（D25 §2.4 の【2026-12-02 注記】）。

    usec と日時の文字列は見ない。"""
    rig.system.boot = _boottime(1_000_000_000)
    assert not _restarted(rig.step())  # 前回が空: 比べない
    rig.system.boot = _boottime(1_000_000_000 + shift, usec=1, when="Thu Nov 26 00:00:00 2026")
    assert _restarted(rig.step()) is expected
    assert rig.state()["boot_id"] == rig.system.boot  # どちらでも今回の値で上書きする


def test_small_shifts_do_not_add_up_to_a_restart(rig: Rig) -> None:
    """同じ起動でも上書きするので、1 回ずつは小さいずれが合わせて 120 秒を超えても注記しない。"""
    rig.system.boot = _boottime(1_000_000_000)
    rig.step()
    for index in range(1, 5):
        rig.system.boot = _boottime(1_000_000_000 + 100 * index)
        assert not _restarted(rig.step())


def test_an_unreadable_boot_value_does_not_break_the_step(rig: Rig) -> None:
    """コマンドの失敗（空）は比べず前回の値を残す。形の違う値は文字列の全体で比べる。"""
    first = _boottime(1_000_000_000)
    rig.system.boot = first
    rig.step()
    rig.system.boot = ""
    assert not _restarted(rig.step())
    assert rig.state()["boot_id"] == first
    rig.system.boot = _boottime(1_000_000_030)
    assert not _restarted(rig.step())
    rig.system.boot = "{ sec = ?, usec = 0 }"
    notes = rig.step()
    assert _restarted(notes)
    assert rig.state()["boot_id"] == "{ sec = ?, usec = 0 }"
    assert not _restarted(rig.step())  # 同じ値なら同じ起動


def test_ci_failure_reruns_once_then_stops_and_resolves_on_merge(rig: Rig) -> None:
    rig.step()
    pr = rig.world.routine()[0]
    pr.forced_fail = 2
    rig.step()  # 1 回目: 実行し直す
    assert pr.reruns == 1 and _phase(rig) == "C2"
    rig.step()  # 2 回目: 停止
    assert _phase(rig) == "C13"
    issue = rig.world.issue_for("CI_FAILED")
    rig.world.merge(pr.number)  # 直されて merge された（自動で解ける）
    rig.step()
    assert issue.closed
    assert _phase(rig) == "C4"


def test_a_second_run_waits_for_the_first_start_line_to_be_merged(tmp_path: Path) -> None:
    """2 本目の起動の前に、1 本目の開始の行の実行記録の PR を merge して早送りする（D25 §4.4）。"""
    rig = make_rig(tmp_path)
    for title, symbol in (("first-card", "GBPUSD"), ("second-card", "AUDUSD")):
        data = card_data(title=title, symbol=symbol)
        rig.world.put_on_main({f"research/hypotheses/queue/{data['id']}.yaml": card_bytes(data)})
        rig.clock.advance(minutes=1)
    rig.step()
    first, second = "h-20261120-first-card", "h-20261120-second-card"
    _until(rig, "C4", card=first)
    # 1 本目は並列で枠を 2 つ使うので、2 枚目は取り出さない。
    rig.step()
    assert not (rig.paths.state_dir / "cards" / f"{second}.json").exists()
    # 1 本目を順番（枠 1 つ）の run として扱うため、状態を直す。
    state_path = rig.paths.state_dir / "cards" / f"{first}.json"
    text = state_path.read_text(encoding="utf-8").replace('"slots": 2', '"slots": 1')
    state_path.write_text(text, encoding="utf-8")
    rig.wrapper.append_lines(1)  # 1 本目の開始の行（未コミット）
    rig.system.memory = 4 * 1024**3
    _until(rig, "C3", card=second)
    rig.step()
    assert len(rig.wrapper.launched) == 1  # 空きメモリが 8 GiB 未満なので待つ
    assert not [pr for pr in rig.world.routine() if pr.branch == "runner/exec"]
    rig.system.memory = 12 * 1024**3
    rig.step()  # 開始の行のコミットを予約する
    rig.step()  # 開始の行だけの実行記録の PR を出す（起動はまだ）
    start = [pr for pr in rig.world.routine() if pr.branch == "runner/exec"]
    assert start and start[0].title == f"[runner] 実行記録 {first} v1"
    _assert_ci_passed(rig)
    assert len(rig.wrapper.launched) == 1
    _until(rig, "C4", card=second)  # merge → 早送り → 2 本目を順番（枠 1 つ）で起動
    assert rig.wrapper.launched[1]["mode"] == "serial"
    assert rig.card(second)["run"]["slots"] == 1
    # 順番で起動した run の見積りは今のまま（半分にしない）。上限はその 2 倍。
    assert rig.card(second)["run"]["mode"] == SERIAL
    assert rig.card(second)["run"]["estimate_seconds"] == estimate_seconds(4, mode=SERIAL)
    assert rig.card(second)["run"]["limit_seconds"] == 2 * estimate_seconds(4, mode=SERIAL)


def test_a_reproduction_refused_by_the_lock_waits_and_is_relaunched(rig: Rig) -> None:
    """再現がロックの拒否（終了コード 10）で終わっても不一致に数えず、待って起動し直す。"""
    rig.workers.add("analyst_change", _analysis(FIRST))
    _launch(rig)
    _run_version(rig, 1)
    _until(rig, "C2")
    first = rig.procs.by_kind("reproduce")
    rig.procs.finish("reproduce", rig.wrapper.locked_code)
    rig.step()
    assert not [issue for issue in rig.world.open_issues() if "REPRO_MISMATCH" in issue.title]
    assert rig.card(CARD_ID)["repro"] is None
    assert rig.procs.by_kind("reproduce") is first  # 15 分は待つ
    assert "reproduce" in rig.card(CARD_ID)["reservations"]  # 予約に戻す（起動し直す）
    assert rig.card(CARD_ID)["checks"]["repro_retry_after"]


def test_a_reproduction_mismatch_during_a_run_stops_after_the_run(rig: Rig) -> None:
    rig.workers.add("analyst_change", _analysis(FIRST))
    _launch(rig)
    _run_version(rig, 1)
    _until(rig, "C2")  # 分析 → 版 2 の登録 PR、再現を起動
    # 重い処理が 0 なので、再現は並列（枠 2 つ）を要求する（D25 §4.4、PR #194 の引数）。
    assert rig.procs.by_kind("reproduce")["command"][-2:] == ["--variant-mode", "parallel"]
    _until(rig, "C3")
    rig.step()
    assert len(rig.wrapper.launched) == 1  # 再現が枠を 2 つ使うので、版 2 は待つ
    # 再現を順番（枠 1 つ）の処理として扱うため、状態を直す。
    state_path = rig.paths.state_dir / "cards" / f"{CARD_ID}.json"
    text = state_path.read_text(encoding="utf-8").replace('"slots": 2', '"slots": 1')
    state_path.write_text(text, encoding="utf-8")
    _until(rig, "C4")  # 版 2 の起動（再現と並んで枠 1 つずつ）
    rig.procs.finish("reproduce", 6)
    rig.step()  # T16: run は続け、理由の集合に足す
    assert _phase(rig) == "C4"
    assert rig.world.issue_for("REPRO_MISMATCH")
    rig.wrapper.finish(1, 0)
    rig.step()  # run の終わりの後に記録の PR を作ってから C13
    assert _phase(rig) == "C13"
    assert rig.card(CARD_ID)["return_phase"] == "C6"


def test_the_weekly_summary_and_a_pause_request(rig: Rig) -> None:
    rig.step()
    summary = [issue for issue in rig.world.issues.values() if issue.label == "runner-weekly"]
    assert len(summary) == 1
    body = summary[0].comments[0].body
    assert body.startswith("週: 2026-11-16〜2026-11-22\n")
    assert "カード: 取り出した" in body and "ディスク: 空き" in body
    rig.step()
    assert len(summary[0].comments) == 1  # 週に 1 回
    rig.world.answer(summary[0].number, "止めて")
    rig.step()
    assert rig.state()["reasons"][0]["reason"] == "HUMAN_PAUSE"
    issue = rig.world.issue_for("HUMAN_PAUSE")
    rig.world.answer(issue.number, "2")
    rig.step()
    assert rig.state()["reasons"] == []


def test_low_disk_stops_everything_after_trying_to_delete(rig: Rig) -> None:
    rig.step()
    rig.system.disk = 10 * 1000**3
    rig.step()
    assert _phase(rig) == "C3"
    assert rig.world.issue_for("DISK_LOW")
    # 解除は起動の前の検査と同じ式（25 GB ＋ 先頭の待ちの見込み。D32 の仮置き 19）。
    need = 25 * 1000**3 + 4 * 1000**3 * int(rig.card(CARD_ID)["trial_counts"]["1"])
    rig.system.disk = need - 1
    rig.step()
    assert [item["reason"] for item in rig.state()["reasons"]] == ["DISK_LOW"]
    assert _phase(rig) == "C3"
    rig.system.disk = need
    rig.step()
    assert rig.state()["reasons"] == []
    assert _phase(rig) == "C4"


def test_the_ideator_fills_an_empty_queue_or_stops(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    ai = with_rationale(card_data(mouth="ai", title="ai-dual-ema", symbol="AUDUSD"))
    from tools.ops.research_runner.ports import IdeatorOutput

    rig.workers.add("ideator", IdeatorOutput((card_bytes(ai),), ("ledger/trial_ledger.jsonl",)))
    rig.step()  # 仮説カードキューが空 → 発想役を 1 回だけ起動
    assert [request.role for request in rig.workers.launched] == ["ideator"]
    rig.step()  # 出力のカードを機械の検査に当て、AI の口の定型 PR で仮説カードキューに入れる
    cards = [pr for pr in rig.world.routine() if pr.branch.startswith("runner/cards-")]
    assert len(cards) == 1
    _assert_ci_passed(rig)
    rig.step()  # merge → 取り出す
    assert rig.card(ai["id"])["phase"] in {"C1", "C2", "C3", "C4"}


def test_the_ideator_cards_must_be_version_3_without_an_idea_id(tmp_path: Path) -> None:
    """D47 §3.2（決定 D47-P3）: 発想役のカードは新しく足すカードなので版 3 だけを受け取る。発想の
    識別子は Voyager Research Engine が付ける項目なので、発想役が書いたカードは捨てる
    （D47 §6.2）。"""
    rig = make_rig(tmp_path)
    old = card_data(mouth="ai", title="ai-old-format", symbol="AUDUSD")
    with_id = with_rationale(card_data(mouth="ai", title="ai-with-idea", symbol="EURUSD"))
    with_id["idea_id"] = "g-one"
    good = with_rationale(card_data(mouth="ai", title="ai-new-format", symbol="USDJPY"))
    from tools.ops.research_runner.ports import IdeatorOutput

    rig.workers.add(
        "ideator",
        IdeatorOutput(
            tuple(card_bytes(data) for data in (old, with_id, good)),
            ("ledger/trial_ledger.jsonl",),
        ),
    )
    rig.step()
    rig.step()
    cards = [pr for pr in rig.world.routine() if pr.branch.startswith("runner/cards-")]
    assert len(cards) == 1
    assert f"カード: {good['id']}" in cards[0].body
    events = [
        json.loads(line) for line in rig.paths.events_path.read_text(encoding="utf-8").splitlines()
    ]
    discarded = [event for event in events if event.get("kind") == "cards_discarded"]
    assert discarded and discarded[-1].get("count") == 2


def test_the_ideator_writing_nothing_on_an_empty_queue_stops(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    from tools.ops.research_runner.ports import IdeatorOutput

    rig.workers.add("ideator", IdeatorOutput((), ()))
    rig.step()
    rig.step()
    assert rig.world.issue_for("QUEUE_EMPTY")
    rig.world.put_on_main({QUEUE: card_bytes(card_data())})
    rig.step()  # 自動: 仮説カードキューにカードが入れば外す
    assert rig.state()["reasons"] == []


def test_a_busy_step_does_nothing(rig: Rig) -> None:
    rig.paths.lock_path.parent.mkdir(parents=True)
    rig.paths.lock_path.write_text('{"pid": 1, "created_at": "2026-11-24T01:00:00Z"}')
    rig.procs.alive_pids.add(1)
    assert Runner.step(rig.runner()).ran is False
    assert not rig.world.prs


def test_worker_usage_limit_stops_everything(rig: Rig) -> None:
    rig.workers.add("analyst_change", status=WorkerStatus.USAGE_LIMIT)
    _launch(rig)
    _run_version(rig, 1)
    _until(rig, "C7")
    rig.step()
    issue = rig.world.issue_for("USAGE_LIMIT")
    rig.workers.add("analyst_change", _analysis(FIRST))
    rig.world.answer(issue.number, "1")
    _until(rig, "C2")
    assert rig.card(CARD_ID)["version"] == 2


def test_an_ambiguous_change_stops_the_card_and_another_change_resumes(rig: Rig) -> None:
    rig.workers.add("analyst_change", ChangeOutput("AMBIGUOUS", b"", "m.md", MEMO, "NO_RULE"))
    rig.workers.add("analyst_change", _analysis(FIRST))
    _launch(rig)
    _run_version(rig, 1)
    _until(rig, "C13")
    issue = rig.world.issue_for("AMBIGUOUS_RULE")
    rig.world.answer(issue.number, "2")  # 範囲を変えずに別の変更（T40）
    _until(rig, "C2")
    assert rig.card(CARD_ID)["version"] == 2
    assert rig.workers.launched[-1].extra.get("note")


@pytest.mark.parametrize(
    ("first", "reason", "number", "raw"),
    [
        (
            WorkerPoll(WorkerStatus.DONE, _ambiguous(b"kept: 1\n")),
            "AMBIGUOUS_RULE",
            "2",
            b"kept: 1\n",
        ),
        (
            WorkerPoll(WorkerStatus.REJECTED, reason="VALUE_MISSING", rejected_change=b"kept: 2\n"),
            "VALUE_MISSING",
            "1",
            b"kept: 2\n",
        ),
        (WorkerPoll(WorkerStatus.DONE, _analysis(b"", "FINISH")), "CHANGE_OUT_OF_RULES", "1", None),
        (WorkerPoll(WorkerStatus.DONE, _analysis(SECOND)), "CHANGE_OUT_OF_RULES", "1", SECOND),
    ],
    ids=["ambiguous", "refused_on_receipt", "no_bytes", "refused_by_the_rules"],
)
def test_the_next_analyst_gets_the_rejected_change_and_the_reason(
    rig: Rig, first: WorkerPoll, reason: str, number: str, raw: bytes | None
) -> None:
    """答え「別の変更を選ぶ」の起動し直しに、退けた提案と止まった理由の識別子を渡す（D25 §4.7 の
    T40）。受け取った後は状態に残さない。"""
    rig.workers.script["analyst_change"] = [
        first,
        WorkerPoll(WorkerStatus.DONE, _analysis(FIRST)),
    ]
    _launch(rig)
    _run_version(rig, 1)
    _until(rig, "C13")
    rig.world.answer(rig.world.issue_for(reason).number, number)
    _until(rig, "C2")
    extra = dict(rig.workers.launched[-1].extra)
    assert extra["note"].startswith(reason)
    if raw is None:
        assert "rejected_change" not in extra
    else:
        assert base64.b64decode(extra["rejected_change"]) == raw
        assert extra["rejected_reason"] == reason
    assert "rejected_change" not in rig.card(CARD_ID)["checks"]


def test_a_stop_without_a_proposal_does_not_hand_over_an_older_one(rig: Rig) -> None:
    """換算の古さの止まりなど、提案を退けていない止まりでは、前に退けた提案を渡さない。"""
    _launch(rig)
    _run_version(rig, 1)
    _until(rig, "C7")
    store = StateStore(rig.paths.state_dir)
    card = store.load_card(CARD_ID)
    card.checks["rejected_change"] = {"change": "b2xk", "reason": "AMBIGUOUS_RULE"}
    card.procs, card.return_phase, card.phase = {}, "C7", "C13"
    issue = rig.github.create_issue(title="人工", body="人工", label="x")
    card.reasons = [OpenReason("CONVERSION_STALE", issue, "", "2026-11-24T01:00:00Z")]
    store.save_card(card)
    rig.workers.hold.add("analyst_change")
    rig.world.answer(issue, "2")
    for _ in range(3):
        rig.step()
    assert dict(rig.workers.launched[-1].extra) == {"note": "CONVERSION_STALE"}


def test_a_change_proposal_is_kept_when_its_pr_cannot_be_sent(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """改善後の事前登録の PR の push が一時的に失敗しても、分析役を起動し直さずに、受け取った
    変更の提案のまま送り直す（提案を失わない）。"""
    from tests.fixtures.research_runner import FakeGit
    from tools.ops.hypothesis_cards.repo import ToolFailure

    rig.workers.add("analyst_change", _analysis(FIRST))
    _launch(rig)
    _run_version(rig, 1)
    _until(rig, "C7")
    original = FakeGit.push_branch
    calls = {"push": 0}

    def flaky(self: FakeGit, commit: str, branch: str) -> None:
        if branch.endswith("-v2"):
            calls["push"] += 1
            if calls["push"] == 1:
                raise ToolFailure("push が一時的に失敗した（試験）")
        original(self, commit, branch)

    monkeypatch.setattr(FakeGit, "push_branch", flaky)
    _until(rig, "C3", limit=8)
    assert calls["push"] == 2
    assert len([item for item in rig.workers.launched if item.role == "analyst_change"]) == 1
    assert rig.card(CARD_ID)["version"] == 2
    _assert_ci_passed(rig)


# --- 分析役の足りない部品の文（D49 §5.5 の 3、決定 D49-P9、D49 実装 PR 2 の選択 2・3） -----------


def _needs_component(missing: str | None) -> ChangeOutput:
    return ChangeOutput("AMBIGUOUS", b"", "m.md", MEMO, "NEEDS_COMPONENT", missing)


def _question_and_options(body: str) -> list[str]:
    """問いの本文のうち、背景の後に足す行を除いた所（問い・背景・選択肢・返信の決まり）。"""
    return [
        line
        for line in body.splitlines()
        if not line.startswith(("分析役の理由: ", "足りない部品: ", "問い直しの理由: "))
    ]


def test_the_missing_component_reaches_the_stop_issue_with_the_same_question(
    rig: Rig, tmp_path: Path
) -> None:
    """部品の文は背景の後の 2 行で届き、問いと選択肢は文の無い止まりと同じ（理由を足さない）。"""
    rig.workers.add("analyst_change", _needs_component("終値が直近の平均からどれだけ離れたかの線"))
    _launch(rig)
    _run_version(rig, 1)
    _until(rig, "C13")
    issue = rig.world.issue_for("AMBIGUOUS_RULE")
    lines = issue.body.splitlines()
    background = next(index for index, line in enumerate(lines) if line.startswith("【背景】"))
    assert lines[background + 1 : background + 3] == [
        "分析役の理由: NEEDS_COMPONENT",
        "足りない部品: 終値が直近の平均からどれだけ離れたかの線",
    ]
    assert rig.card(CARD_ID)["checks"]["missing_component"].startswith("終値が")

    other = make_rig(tmp_path / "other")
    other.world.put_on_main({QUEUE: card_bytes(card_data())})
    other.workers.add("analyst_change", _needs_component(None))
    _launch(other)
    _run_version(other, 1)
    _until(other, "C13")
    plain = other.world.issue_for("AMBIGUOUS_RULE").body
    assert "足りない部品: " not in plain
    assert "分析役の理由: NEEDS_COMPONENT" in plain
    assert "missing_component" not in other.card(CARD_ID)["checks"]
    assert _question_and_options(plain) == _question_and_options(issue.body)


def test_a_deleted_stop_issue_is_asked_again_with_the_missing_component(rig: Rig) -> None:
    rig.workers.add("analyst_change", _needs_component("時刻で取引を許す条件"))
    rig.workers.add("analyst_change", _analysis(FIRST))
    _launch(rig)
    _run_version(rig, 1)
    _until(rig, "C13")
    first = rig.world.issue_for("AMBIGUOUS_RULE")
    rig.world.delete_issue(first.number)
    rig.step()
    again = rig.world.issue_for("AMBIGUOUS_RULE")
    assert again.number != first.number
    assert "分析役の理由: NEEDS_COMPONENT\n足りない部品: 時刻で取引を許す条件\n" in again.body
    # 答えて止まりが外れたら、記録も消える（次の止まりに前の文が混ざらない）。
    rig.world.answer(again.number, "2")
    _until(rig, "C2")
    assert "missing_component" not in rig.card(CARD_ID)["checks"]


@pytest.mark.parametrize("kept", ["absent", None, ["並び"], {"入れ子": "文"}, 7], ids=repr)
def test_an_old_state_without_the_kept_text_is_asked_again_without_it(
    rig: Rig, kept: object
) -> None:
    """記録の鍵が無い古い状態（PR 2 の前に止まったカード）や、文字列でない記録も落ちずに読め、
    問い直しは理由の行だけになる。"""
    rig.workers.add("analyst_change", _needs_component("時刻で取引を許す条件"))
    _launch(rig)
    _run_version(rig, 1)
    _until(rig, "C13")
    path = rig.paths.state_dir / "cards" / f"{CARD_ID}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["checks"].pop("missing_component")
    if kept != "absent":
        data["checks"]["missing_component"] = kept
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    first = rig.world.issue_for("AMBIGUOUS_RULE")
    rig.world.delete_issue(first.number)
    rig.step()
    again = rig.world.issue_for("AMBIGUOUS_RULE")
    assert "分析役の理由: NEEDS_COMPONENT" in again.body
    assert "足りない部品: " not in again.body
    assert _phase(rig) == "C13"
