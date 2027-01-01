"""「合格なのに merge されない」止まり `MERGE_STALLED`（D33 の実装の PR 2。決定 3・4・5・9・10、
仮置き 4・8・9・11・12・14）のテスト。

人工の世界（`tests.fixtures.research_runner`）だけで確かめる。本物の GitHub・origin・`runs/` には
触れない（`gh` は呼ばない）。番号は D33 第11節の受入の確かめ方のテストの番号、「行」は D33 第3.9節の
「PR の種類 × 出来事」の表の行。成績の数値は扱わない。
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.hypothesis_cards import card_bytes, card_data
from tests.fixtures.research_runner import FakeIssue, FakePr, Rig, make_rig
from tools.ops.research_runner.adapters import REQUIRED_CHECKS
from tools.ops.research_runner.ports import PrState, RequiredCheck
from tools.ops.research_runner.runner import _Context
from tools.ops.research_runner.state import CardState, GlobalState, StateStore, format_time
from tools.ops.research_runner.texts import STOP_LABEL

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

CARD_ID = "h-20261120-dual-ema"
EXPERIMENT = "c_h20261120_dual_ema_gbpusd"
QUEUE = f"research/hypotheses/queue/{CARD_ID}.yaml"
RAW = card_bytes(card_data())
LINT, LEDGER = REQUIRED_CHECKS
CONFLICT = "Pull request is not mergeable: merge conflict"
READY = ((LINT, RequiredCheck.READY), (LEDGER, RequiredCheck.READY))
PENDING = ((LINT, RequiredCheck.PENDING), (LEDGER, RequiredCheck.PENDING))
MISSING = ((LINT, RequiredCheck.READY), (LEDGER, RequiredCheck.MISSING))
STALE = ((LINT, RequiredCheck.STALE_FAILURE), (LEDGER, RequiredCheck.READY))
#: 問いに載ってはならない成績の語（D25 §4.7。背景は識別子・段・版・時刻だけ）。
FORBIDDEN = ("MEETS", "BELOW", "verdict", "sharpe", "profit", "pnl", "損益", "勝率", "drawdown")

#: カードの PR の種類と、その PR を待つ段（第3.9節の行 1〜4）。
CARD_PHASE = {"prereg": "C2", "report": "C14", "done": "C14", "final": "C12"}
KINDS = ("prereg", "report", "done", "final", "exec", "cards")
BRANCH = {
    "prereg": f"runner/prereg-{CARD_ID}-v2",
    "report": f"runner/report-{CARD_ID}",
    "done": f"runner/report-{CARD_ID}",
    "final": f"runner/final-{EXPERIMENT}-1",
    "exec": "runner/exec",
    "cards": "runner/cards-20261124T0100",
}
#: 答え 3 の出し方（決定 9）。`None` は出さない（答えは 2 つ）。
THIRD = {
    "prereg": "3. このカードを終える",
    "report": "3. このカードを終える",
    "done": "3. 終わりの PR を閉じて作り直す",
    "final": None,
    "exec": None,
    "cards": "3. 発想役のカードの PR を閉じる",
}
#: 頼んだ歩から終わりの時計が 30 分に達するまでの歩の数（5 分ごと。最初の歩で時計が始まる）。
STALL_STEPS = 7


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    made = make_rig(tmp_path)
    made.world.put_on_main({QUEUE: RAW})
    return made


def _store(rig: Rig) -> StateStore:
    return StateStore(rig.paths.state_dir)


def _phase(rig: Rig) -> str:
    return str(rig.card(CARD_ID)["phase"])


def _reasons(rig: Rig) -> set[str]:
    return {item["reason"] for item in rig.card(CARD_ID)["reasons"]}


def _global_reasons(rig: Rig) -> set[str]:
    return {item["reason"] for item in rig.state()["reasons"]}


def _calls(rig: Rig, number: int) -> list[str]:
    return [head for asked, head in rig.world.merge_calls if asked == number]


def _stall_issues(rig: Rig) -> list[FakeIssue]:
    return [issue for issue in rig.world.issues.values() if " MERGE_STALLED " in issue.title]


def _steps(rig: Rig, count: int, minutes: float = 5) -> None:
    for _ in range(count):
        rig.step(minutes=minutes)


def _inject(rig: Rig, phase: str, **fields: Any) -> None:
    """カードを done/ に置いた main と、`phase` の状態のファイルを作る（版 2・再現は一致）。"""
    rig.world.put_on_main({f"research/hypotheses/done/{CARD_ID}.yaml": RAW, QUEUE: None})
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
    _store(rig).save_card(card)
    _store(rig).save_global(
        GlobalState(boot_id="boot-1", cards=[CARD_ID], weekly_last_week="2026-11-16")
    )


def _open(rig: Rig, branch: str) -> FakePr:
    """Voyager Research Engine のブランチの PR を 1 本開く（検査は合格。GitHub は merge を拒む =
    #210 の型）。"""
    rig.world.branches[branch] = rig.world.derive(rig.world.main, {f"x/{branch}.txt": b"x"})
    pull = rig.world.prs[rig.world.open_pr(branch, f"[runner] {branch}", "本文")]
    pull.merge_refusal = CONFLICT
    return pull


def _place(rig: Rig, kind: str) -> FakePr:
    """`kind` の PR を、Voyager Research Engine の待ちの枠に置く（第3.2節の列挙）。"""
    if kind in CARD_PHASE:
        _inject(rig, CARD_PHASE[kind])
    elif kind == "exec":
        _inject(rig, "C6", exec_requests=[{"version": 2, "purpose": "run"}])
    else:
        _inject(rig, "C14")  # 発想役のカードの PR はカードの状態を持たない（カードは終わっている）
    pull = _open(rig, BRANCH[kind])
    store = _store(rig)
    if kind in CARD_PHASE:
        card = store.load_card(CARD_ID)
        card.pr = {"kind": kind, "version": 2, "number": pull.number}
        store.save_card(card)
        return pull
    state = store.load_global()
    assert state is not None
    if kind == "exec":
        state.exec_pr = {
            "card": CARD_ID,
            "version": 2,
            "purpose": "run",
            "number": pull.number,
            "commit": pull.commit,
            "paths": [],
        }
    else:
        state.cards_pr = {"number": pull.number, "cards": []}
    store.save_global(state)
    return pull


def _state(pull: FakePr) -> PrState:
    """PR の今の状態（関数で読み、前の assert による型の絞り込みを持ち越さない）。"""
    return pull.state


def _stalled_reasons(rig: Rig, kind: str) -> set[str]:
    return _reasons(rig) if kind in CARD_PHASE else _global_reasons(rig)


def _stalled_list(rig: Rig, kind: str) -> list[int]:
    if kind in CARD_PHASE:
        return list(rig.card(CARD_ID)["checks"].get("merge_stalled_prs", []))
    return list(rig.state()["merge_stalled_prs"])


# --- テスト 6・7・11・19: 範囲・issue の中身・答えの組は PR の種類で決まる（決定 4・5・9） --------


@pytest.mark.parametrize("kind", KINDS)
def test_a_pr_that_passes_but_is_not_merged_for_30_minutes_stops_by_its_kind(
    rig: Rig, kind: str
) -> None:
    pull = _place(rig, kind)
    _steps(rig, STALL_STEPS - 1)
    assert len(_calls(rig, pull.number)) == STALL_STEPS - 1  # 毎歩 1 回だけ頼む（拒まれて待つ）
    assert _stall_issues(rig) == []  # 25 分ではまだ止まらない
    rig.step()
    (issue,) = _stall_issues(rig)
    assert issue.label == STOP_LABEL
    assert _stalled_reasons(rig, kind) == {"MERGE_STALLED"}
    assert _stalled_list(rig, kind) == [pull.number]
    if kind in CARD_PHASE:  # カードの PR はそのカードだけ（決定 4）
        assert _phase(rig) == "C13" and _global_reasons(rig) == set()
        assert issue.title.endswith(CARD_ID)
    else:  # 実行記録・発想役のカードの PR は全体
        assert _reasons(rig) == set() and issue.title.endswith("全体")
    body = issue.body
    assert f"PR #{pull.number} が 30 分 merge されていない" in body
    assert "止まった時計: 検査は終わったが merge されない（30 分。終わりの時計）" in body
    assert f"head {pull.commit[:7]}" in body
    assert "merge できると読めたか: 読めた" in body
    assert f"最後の拒否の文の最初の 1 行: {CONFLICT}" in body
    assert "自動 merge の指定: なし" in body and "mergeStateStatus" in body
    assert "1. 止めたまま（推奨）" in body and "2. 確かめ直して merge を頼み直す" in body
    third = THIRD[kind]
    if third is None:
        assert "\n3. " not in body  # 実行記録・最終検証の台帳の PR では答えは 2 つ（決定 9）
    else:
        assert third in body
    for word in FORBIDDEN:
        assert word not in body
    # 失敗の連続の数えに足さない（仮置き 8）。
    assert not any(rig.state()["failure_streaks"].values())
    # 同じ止まりは 1 つの issue のまま（毎歩に issue を作らない）。
    _steps(rig, 3)
    assert len(_stall_issues(rig)) == 1


# --- テスト 8: 止まりの間に merge されれば外れる（誰が merge しても。
# 仮置き 9） --------------------


@pytest.mark.parametrize("who", ["runner", "human"])
@pytest.mark.parametrize("kind", KINDS)
def test_the_stop_is_released_when_its_pr_is_merged(rig: Rig, kind: str, who: str) -> None:
    pull = _place(rig, kind)
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    if who == "runner":
        pull.merge_refusal = None  # 原因が直った: 次の歩で Voyager Research Engine の頼みが通る
    else:
        rig.world.merge(pull.number)  # 人間が決定 8 の手順で手で merge した
    rig.step()
    assert pull.state is PrState.MERGED
    assert "MERGE_STALLED" not in _reasons(rig) | _global_reasons(rig)
    assert _stalled_list(rig, kind) == []
    assert issue.closed
    assert any("merge された" in comment.body for comment in issue.comments)
    if kind in CARD_PHASE:
        assert _phase(rig) != "C13" or _reasons(rig) - {"MERGE_STALLED"}


@pytest.mark.parametrize("kind", ["prereg", "exec"])
def test_a_failure_during_the_stop_is_written_once_and_the_stop_stays(rig: Rig, kind: str) -> None:
    pull = _place(rig, kind)
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    pull.ci_ok = False
    _steps(rig, 3)
    notes = [comment for comment in issue.comments if "落ちに変わった" in comment.body]
    assert len(notes) == 1
    assert "MERGE_STALLED" in _stalled_reasons(rig, kind) and not issue.closed


def test_a_failure_of_the_ideator_pr_during_the_stop_is_rerun_then_closed(rig: Rig) -> None:
    """第3.9節の行 6「実行器が閉じる」の升（止まりの間に CI が落ち、
    Voyager Research Engine が閉じる。PR #273 の
    テストの不足 2）。人間の決定 (a) の後: 1 回目の落ちは検査を実行し直して止まりはそのまま（issue
    に1 回書く）。2 回目の落ちで閉じて手放し、`ci` に数え、並びから外れて止まりも外れる（(B)）。"""
    pull = _place(rig, "cards")
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    pull.ci_ok = False
    rig.step()
    assert pull.state is PrState.OPEN and pull.reruns == 1
    assert _global_reasons(rig) == {"MERGE_STALLED"} and not issue.closed
    assert len([c for c in issue.comments if "落ちに変わった" in c.body]) == 1
    assert not rig.state()["failure_streaks"].get("ci")
    rig.step()
    state = rig.state()
    assert _state(pull) is PrState.CLOSED and state["cards_pr"] is None
    assert state["failure_streaks"].get("ci") == 1
    assert state["ci_failed_cards_prs"] == [pull.number]
    assert issue.closed and state["merge_stalled_prs"] == []
    assert _global_reasons(rig) == set()
    assert any("閉じられた" in c.body for c in issue.comments)


# --- 人間の決定 (a): 発想役のカードの PR も、1 回目の落ちでは閉じずに実行し直す ------------------


def test_an_ideator_pr_that_passes_after_one_rerun_is_merged_not_closed(rig: Rig) -> None:
    """取り消しだけが見える瞬間のような 1 回の落ち: 閉じず、数えず、実行し直しの合格で merge。"""
    pull = _place(rig, "cards")
    pull.merge_refusal = None
    pull.forced_fail = 1
    rig.step()
    assert pull.state is PrState.OPEN and pull.reruns == 1
    assert not rig.state()["failure_streaks"].get("ci")
    rig.step()
    assert _state(pull) is PrState.MERGED and rig.state()["cards_pr"] is None
    assert rig.state()["ci_failed_cards_prs"] == []


def test_an_ideator_pr_closed_by_a_human_is_not_rerun(rig: Rig) -> None:
    """閉じられたのを見たときは実行し直さず、今までどおりすぐ手放して数える。"""
    pull = _place(rig, "cards")
    rig.github.close_pr(pull.number)
    rig.step()
    assert pull.reruns == 0 and rig.state()["cards_pr"] is None
    assert rig.state()["failure_streaks"].get("ci") == 1


# --- 人間の決定「成功したときだけ数える（推奨）」: 実行し直しのツールの失敗は数えない -------------


def _broken_rerun(monkeypatch: pytest.MonkeyPatch, left: list[int]) -> None:
    """`left[0]` 回だけ実行し直しがツールの失敗になる（接続の失敗の代わり）。"""
    from tests.fixtures.research_runner import FakeGitHub
    from tools.ops.hypothesis_cards.repo import ToolFailure

    original = FakeGitHub.rerun_checks

    def rerun(self: FakeGitHub, number: int) -> None:
        if left[0]:
            left[0] -= 1
            raise ToolFailure("gh run rerun: failed to rerun: connection reset")
        original(self, number)

    monkeypatch.setattr(FakeGitHub, "rerun_checks", rerun)


@pytest.mark.parametrize("kind", ["prereg", "exec", "cards"])
def test_a_rerun_that_fails_by_a_tool_is_tried_again_next_step(
    rig: Rig, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1 回目の落ちの実行し直しが接続の失敗でできなかった: 「1 回やった」と数えず、次の歩で
    もう一度試み、受け付けられた実行し直しの合格で先へ進む（直す前は次の歩で止まっていた）。"""
    _broken_rerun(monkeypatch, [1])
    pull = _place(rig, kind)
    pull.merge_refusal = None
    pull.forced_fail = 1
    rig.step()
    assert pull.reruns == 0 and pull.state is PrState.OPEN
    rig.step()
    assert pull.reruns == 1
    rig.step()
    assert _state(pull) is PrState.MERGED
    assert "CI_FAILED" not in _reasons(rig) and _global_reasons(rig) == set()
    assert not rig.state()["failure_streaks"].get("ci")


def test_a_rerun_refused_by_github_counts_as_done(rig: Rig) -> None:
    """GitHub がはっきり拒んだ実行し直しは `rerun_checks` が失敗にしない（PR #272）ので「やった」と
    数え、次の歩も落ちなら今までどおり `CI_FAILED`（拒否を繰り返し試みない）。"""
    pull = _place(rig, "prereg")
    pull.ci_ok = False  # 偽の実行し直しは受け付けるが、落ちは直らない（拒否と同じ結果）
    rig.step()
    assert pull.reruns == 1 and _reasons(rig) == set()
    rig.step()
    assert pull.reruns == 1 and _reasons(rig) == {"CI_FAILED"}


def test_a_card_pr_rerun_that_keeps_failing_by_a_tool_stops_as_a_tool_failure(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """試みが尽きない道は作らない: カードの PR は、カードのツールの失敗（T4。1 回やり直し、2 回目で
    止まる）で人間に渡る（今までどおり）。"""
    _broken_rerun(monkeypatch, [99])
    pull = _place(rig, "prereg")
    pull.forced_fail = 1
    rig.step()
    assert _reasons(rig) == set() and rig.card(CARD_ID)["retries"].get("TOOL_FAILURE") == 1
    rig.step()
    assert _reasons(rig) == {"TOOL_FAILURE"} and pull.reruns == 0


@pytest.mark.parametrize("kind", ["exec", "cards"])
def test_an_outer_pr_rerun_that_keeps_failing_by_a_tool_gives_up_after_two_steps(
    rig: Rig, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """カードの段の外の PR（実行記録・発想役のカード）は、段のツールの失敗を数えないので、実行し
    直しのツールの失敗が 2 歩続いたら「1 回やった」とみなし、次の歩も落ちなら直す前と同じく止まる
    （実行記録はカードの `CI_FAILED`）・閉じる（発想役のカードは `ci` に数える）。"""
    _broken_rerun(monkeypatch, [99])
    pull = _place(rig, kind)
    pull.ci_ok = False
    rig.step()
    rig.step()
    assert pull.reruns == 0 and pull.state is PrState.OPEN
    assert _reasons(rig) == set() and not rig.state()["failure_streaks"].get("ci")
    rig.step()
    if kind == "exec":
        assert _reasons(rig) == {"CI_FAILED"}
    else:
        assert _state(pull) is PrState.CLOSED and rig.state()["failure_streaks"].get("ci") == 1


# --- 第3.9節の (B): 閉じられたら並びから外し、空なら外す ------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_a_human_close_takes_the_pr_out_of_the_stop(rig: Rig, kind: str) -> None:
    pull = _place(rig, kind)
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    rig.github.close_pr(pull.number)  # 人間が閉じた
    rig.step()
    assert issue.closed
    assert any("閉じられた" in comment.body for comment in issue.comments)
    assert "MERGE_STALLED" not in _reasons(rig) | _global_reasons(rig)
    assert _stalled_list(rig, kind) == []
    # 閉じた後は既存の経路のまま（カードの PR・実行記録の PR は CI_FAILED、発想役のカードの PR は
    # 失敗の数え `ci` に足して手放す。第3.9節の「人間が閉じる」の列）。
    if kind == "cards":
        assert rig.state()["failure_streaks"].get("ci") == 1
        assert rig.state()["cards_pr"] is None
    else:
        assert _reasons(rig) == {"CI_FAILED"}


# --- 決定 12: 開き直された PR には頼まない。待ちの枠に残る間は止まりで渡す（後片付けの PR） ---


@pytest.mark.parametrize("kind", KINDS)
def test_a_pr_reopened_between_steps_is_not_asked_but_stops_after_30_minutes(
    rig: Rig, kind: str
) -> None:
    """PR #273 の残る穴: Voyager Research Engine が「閉じた」を見ないまま、
    歩と歩の間に閉じて開き直された待ちの枠の
    PR。merge は頼まず（決定 12）、時計は進めて 30 分で `MERGE_STALLED` で人間に渡す（黙って
    待たない。頼めないので「頼んでから 1 歩」は当てない）。"""
    pull = _place(rig, kind)
    pull.merge_refusal = None  # 頼めば入る形（頼まないことを確かめる）
    rig.github.close_pr(pull.number)
    rig.world.reopen(pull.number)  # 1 歩の間に閉じて開き直された
    _steps(rig, STALL_STEPS - 1)
    assert _calls(rig, pull.number) == []
    assert _stall_issues(rig) == []
    assert pull.number in rig.state()["closed_seen_prs"]
    rig.step()
    assert _calls(rig, pull.number) == [] and pull.state is PrState.OPEN
    (issue,) = _stall_issues(rig)
    assert _stalled_reasons(rig, kind) == {"MERGE_STALLED"}
    assert _stalled_list(rig, kind) == [pull.number]
    assert "merge できると読めたか: 読めた（実行器は merge を頼まない: 閉じられたことがある" in (
        issue.body
    )
    assert "Voyager Research Engine が merge を頼んだ回数: 0" in issue.body
    # 答え 2 は、選んでも Voyager Research Engine は merge しないと分かる文（人間の決定
    # 「答えの文を直す（推奨）」）。
    assert "2. 時計だけ戻す（この PR は実行器が merge しない。手で merge する）" in issue.body
    assert "確かめ直して merge を頼み直す" not in issue.body
    assert (THIRD[kind] is None) == ("\n3. " not in issue.body)  # 答えの数は変えない
    # 人間が決定 8 の手順で手で merge すると外れる（仮置き 9）。
    rig.world.merge(pull.number)
    rig.step()
    assert issue.closed and "MERGE_STALLED" not in _reasons(rig) | _global_reasons(rig)


@pytest.mark.parametrize(
    ("required", "steps"),
    [(PENDING, 19), (MISSING, STALL_STEPS)],
    ids=["pending", "missing"],
)
@pytest.mark.parametrize("history", ["reopened", "unreadable"])
def test_the_reason_for_not_asking_is_written_when_the_checks_are_not_ready(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
    required: tuple[tuple[str, RequiredCheck], ...],
    steps: int,
    history: str,
) -> None:
    """必須の検査が待ち・実行中・一覧に無いまま止まる PR でも、閉じられたことがある・歴史を
    読めないなら、頼まない理由を問いの背景に書く（D33 §3.9 の v1.0 の注記の 1）。歴史を読むのは
    止まりに入れる 1 歩の 1 回だけ。答え 2 の文は、閉じられたことがあると分かったときだけ変える。"""
    from tests.fixtures.research_runner import FakeGitHub
    from tools.ops.hypothesis_cards.repo import ToolFailure

    pull = _place(rig, "prereg")
    pull.required = required
    rig.github.close_pr(pull.number)
    rig.world.reopen(pull.number)  # 1 歩の間に閉じて開き直された
    reads: list[int] = []
    known = FakeGitHub.was_closed

    def was_closed(self: FakeGitHub, number: int) -> bool:
        reads.append(number)
        if history == "unreadable":
            raise ToolFailure("gh api issues/events: 502")
        return known(self, number)

    monkeypatch.setattr(FakeGitHub, "was_closed", was_closed)
    _steps(rig, steps - 1)
    assert _stall_issues(rig) == [] and reads == []
    _steps(rig, 3)  # 止まりに入れる 1 歩と、その後の 2 歩
    (issue,) = _stall_issues(rig)
    assert reads == [pull.number] and _calls(rig, pull.number) == []
    assert "merge できると読めたか: 読めない" in issue.body
    if history == "reopened":
        assert "実行器は merge を頼まない: 閉じられたことがある PR" in issue.body
        assert "2. 時計だけ戻す（この PR は実行器が merge しない。手で merge する）" in issue.body
    else:
        assert "実行器は merge を頼まない: PR の出来事の歴史を読めない" in issue.body
        assert "2. 確かめ直して merge を頼み直す" in issue.body


def test_a_pr_seen_closed_and_reopened_gets_the_stall_on_top_of_ci_failed(rig: Rig) -> None:
    """Voyager Research Engine が閉じたのを 1 歩の中で見た（カードは `CI_FAILED`）後に、
    人間が開き直した PR も、待ちの
    枠に残る間は時計が進み、30 分で `MERGE_STALLED` が重なる。手の merge で両方外れる。"""
    pull = _place(rig, "prereg")
    pull.merge_refusal = None
    rig.github.close_pr(pull.number)
    rig.step()
    assert _reasons(rig) == {"CI_FAILED"}
    rig.world.reopen(pull.number)
    _steps(rig, STALL_STEPS)
    assert _calls(rig, pull.number) == []
    assert _reasons(rig) == {"CI_FAILED", "MERGE_STALLED"} and len(_stall_issues(rig)) == 1
    rig.world.merge(pull.number)
    rig.step()
    assert _reasons(rig) == set()


def test_answer_two_for_a_reopened_pr_only_resets_the_clock(rig: Rig) -> None:
    """答え 2 の文は変わっても動きは同じ（時計を 0 から）。頼まないまま、30 分でまた追記する。"""
    pull = _place(rig, "prereg")
    pull.merge_refusal = None
    rig.github.close_pr(pull.number)
    rig.world.reopen(pull.number)
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    rig.world.answer(issue.number, "2")
    _steps(rig, STALL_STEPS - 1)
    assert not [c for c in issue.comments if c.body.startswith("追記:")]
    rig.step()
    assert [c for c in issue.comments if c.body.startswith("追記:")]
    assert _calls(rig, pull.number) == [] and _reasons(rig) == {"MERGE_STALLED"}


def test_a_global_stop_mixing_asked_and_reopened_prs_says_which_are_not_asked(rig: Rig) -> None:
    """全体の並びに、Voyager Research Engine が頼む PR（実行記録）と頼まない
    PR（開き直された発想役のカードの PR）が
    混ざる: 答え 2 は「頼み直す（頼まない PR は時計だけ戻す）」の文に改める（同じ issue に番号を
    示す）。答えの数は 3 つのまま。"""
    run = _place(rig, "exec")
    _steps(rig, 2)
    cards = _open(rig, BRANCH["cards"])
    cards.merge_refusal = None
    rig.github.close_pr(cards.number)
    rig.world.reopen(cards.number)
    state = _store(rig).load_global()
    assert state is not None
    state.cards_pr = {"number": cards.number, "cards": []}
    _store(rig).save_global(state)
    _steps(rig, STALL_STEPS - 2)
    (issue,) = _stall_issues(rig)
    assert "2. 確かめ直して merge を頼み直す —" in issue.body  # 実行記録の PR だけの間
    _steps(rig, 2)
    assert rig.state()["merge_stalled_prs"] == [run.number, cards.number]
    (added,) = [c for c in issue.comments if f"PR #{cards.number}" in c.body]
    assert "2. 確かめ直して merge を頼み直す（実行器が頼まない PR は時計だけ戻す）" in added.body
    assert "3. 発想役のカードの PR を閉じる" in added.body
    assert _calls(rig, cards.number) == []


# --- 人間の決定「新しい issue で問い直す（推奨）」: 止まりの issue が消された・移された ---


@pytest.mark.parametrize("kind", ["prereg", "exec"])
def test_a_deleted_stop_issue_is_asked_again_in_a_new_issue(rig: Rig, kind: str) -> None:
    """止まりの issue が無いと分かったら、同じ止まりの同じ問い（同じ答えの組）を新しい issue で
    出し直し、番号を置き換える（出来事の記録に残す）。置き換えた後は新しい issue を読むので、
    作り直しはくり返さない。新しい issue への答えが効く。"""
    pull = _place(rig, kind)
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    rig.world.delete_issue(issue.number)
    rig.step()
    (again,) = [item for item in _stall_issues(rig) if item.number != issue.number]
    assert f"前の問いの issue #{issue.number} が無い" in again.body
    assert f"原因の PR: #{pull.number}" in again.body
    assert (
        "1. 止めたまま（推奨）" in again.body and "2. 確かめ直して merge を頼み直す" in again.body
    )
    assert (THIRD[kind] is None) == ("\n3. " not in again.body)
    reasons = rig.card(CARD_ID)["reasons"] if kind in CARD_PHASE else rig.state()["reasons"]
    assert [item["issue"] for item in reasons if item["reason"] == "MERGE_STALLED"] == [
        again.number
    ]
    events = rig.paths.events_path.read_text(encoding="utf-8")
    assert '"kind": "stop_reasked"' in events and f'"old_issue": {issue.number}' in events
    _steps(rig, 3)
    assert len(_stall_issues(rig)) == 2  # くり返し作らない
    rig.world.merge(pull.number)
    rig.step()
    assert again.closed and "MERGE_STALLED" not in _stalled_reasons(rig, kind)


def test_an_answer_on_the_new_issue_is_read(rig: Rig) -> None:
    pull = _place(rig, "prereg")
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    rig.world.delete_issue(issue.number)
    rig.step()
    (again,) = [item for item in _stall_issues(rig) if item.number != issue.number]
    rig.world.answer(again.number, "3")  # このカードを終える
    rig.step()
    assert pull.state is PrState.CLOSED and again.closed and _phase(rig) == "C14"


def test_a_failed_reask_keeps_the_number_and_tries_again_next_step(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.fixtures.research_runner import FakeGitHub
    from tools.ops.hypothesis_cards.repo import ToolFailure

    _place(rig, "prereg")
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    rig.world.delete_issue(issue.number)
    original = FakeGitHub.create_issue

    def broken(self: FakeGitHub, *, title: str, body: str, label: str) -> int:
        raise ToolFailure("gh issue create: 502")

    monkeypatch.setattr(FakeGitHub, "create_issue", broken)
    rig.step()
    assert len(_stall_issues(rig)) == 1
    assert [item["issue"] for item in rig.card(CARD_ID)["reasons"]] == [issue.number]
    monkeypatch.setattr(FakeGitHub, "create_issue", original)
    rig.step()
    (again,) = [item for item in _stall_issues(rig) if item.number != issue.number]
    assert [item["issue"] for item in rig.card(CARD_ID)["reasons"]] == [again.number]


def test_a_deleted_weekly_issue_does_not_stop_the_step(rig: Rig) -> None:
    """週の要約の issue（止まりの問いではない）が消えても、1 歩は止まらず、出し直さない。"""
    _place(rig, "prereg")
    store = _store(rig)
    state = store.load_global()
    assert state is not None
    state.weekly_issue = 999
    store.save_global(state)
    rig.world.delete_issue(999)
    rig.step()
    assert _stall_issues(rig) == [] and rig.state()["weekly_issue"] == 999


@pytest.mark.parametrize("kind", ["prereg", "exec"])
def test_a_pr_whose_history_cannot_be_read_is_not_asked_but_stops_after_30_minutes(
    rig: Rig, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR の出来事の歴史が読めない間は「頼めない」と同じ: 頼まず、時計は進めて 30 分で渡す。"""
    from tests.fixtures.research_runner import FakeGitHub
    from tools.ops.hypothesis_cards.repo import ToolFailure

    def broken(self: FakeGitHub, number: int) -> bool:
        raise ToolFailure("gh api issues/events: 502")

    monkeypatch.setattr(FakeGitHub, "was_closed", broken)
    pull = _place(rig, kind)
    pull.merge_refusal = None
    _steps(rig, STALL_STEPS - 1)
    assert _calls(rig, pull.number) == [] and _stall_issues(rig) == []
    rig.step()
    (issue,) = _stall_issues(rig)
    assert "実行器は merge を頼まない: PR の出来事の歴史を読めない" in issue.body
    assert pull.number not in rig.state()["closed_seen_prs"]


def test_a_pr_dropped_by_the_runner_and_reopened_is_neither_asked_nor_stopped(rig: Rig) -> None:
    """行 8: 落ちて Voyager Research Engine が閉じて手放した発想役のカードの PR を、
    人間が開き直した（触らない）。"""
    pull = _place(rig, "cards")
    pull.forced_fail = 2
    rig.step()  # 1 回目の落ち: 実行し直す（人間の決定 (a)）
    assert pull.state is PrState.OPEN and pull.reruns == 1
    rig.step()  # 2 回目の落ち: 閉じて手放す
    assert _state(pull) is PrState.CLOSED and rig.state()["ci_failed_cards_prs"] == [pull.number]
    pull.forced_fail = 0
    rig.world.reopen(pull.number)
    _steps(rig, 10)
    assert _calls(rig, pull.number) == []
    assert _stall_issues(rig) == []


def test_the_candidate_fixation_pr_never_stops_however_long_it_waits(rig: Rig) -> None:
    """行 7・テスト 12: 関所 1 の PR は、開いたまま合格が何時間続いても止まらない。"""
    _inject(rig, "C11")
    rig.step()
    record = rig.world.exec_dir / "research/candidate_fixes" / ("a" * 64) / "1" / "1.yaml"
    record.parent.mkdir(parents=True)
    record.write_text("schema_version: 1\n", encoding="utf-8")
    rig.procs.finish("fix", 0)
    rig.step()
    fix = next(pr for pr in rig.world.prs.values() if pr.branch.startswith("candidate-fix/"))
    _steps(rig, 30)  # 2 時間半
    assert rig.world.merge_calls == [] and fix.state is PrState.OPEN
    assert _stall_issues(rig) == [] and _phase(rig) == "C11"


# --- テスト 2・3・5b: merge できると読めなくても、終わりの時計は進む（仮置き 4、決定 13） ---------


@pytest.mark.parametrize(
    ("required", "word"),
    [(STALE, "古い落ちが残る"), (MISSING, "まだ（一覧に無い）")],
)
def test_unmergeable_reads_are_not_asked_but_stop_after_30_minutes(
    rig: Rig, required: tuple[tuple[str, RequiredCheck], ...], word: str
) -> None:
    pull = _place(rig, "prereg")
    pull.required = required
    _steps(rig, STALL_STEPS - 1)
    assert _stall_issues(rig) == []
    rig.step()
    assert rig.world.merge_calls == []
    (issue,) = _stall_issues(rig)
    assert word in issue.body
    assert "merge できると読めたか: 読めない" in issue.body
    assert "Voyager Research Engine が merge を頼んだ回数: 0" in issue.body


# --- テスト 5: 頼んでから 1 歩は止めない（眠りの後の最初の歩。
# 仮置き 11） --------------------------


def test_after_a_sleep_the_runner_asks_once_before_it_stops(rig: Rig) -> None:
    pull = _place(rig, "prereg")
    pull.required = MISSING
    rig.step()  # 終わりの時計が始まる（まだ頼めない）
    pull.required = None  # 眠っている間に必須の検査がそろった
    rig.step(minutes=40)  # 眠りの後の最初の歩: 時計は 40 分だが、まず頼む
    assert _calls(rig, pull.number) == [pull.commit]
    assert _stall_issues(rig) == []
    rig.step()
    assert len(_stall_issues(rig)) == 1


# --- テスト 20: 2 つの時計（決定 3・10、仮置き 14） ----------------------------------------------


def test_checks_that_never_finish_stop_after_90_minutes(rig: Rig) -> None:
    pull = _place(rig, "prereg")
    pull.required = PENDING
    _steps(rig, 18)  # 待ちの時計は 85 分
    assert _stall_issues(rig) == [] and rig.world.merge_calls == []
    rig.step()
    (issue,) = _stall_issues(rig)
    assert "必須の検査が待ち・実行中のまま 90 分終わらず" in issue.body
    assert "止まった時計: 検査が終わらない（待ち・実行中が 90 分。待ちの時計）" in issue.body
    assert "3. このカードを終える" in issue.body  # 範囲・答えは終わりの時計と同じ


def test_the_clock_restarts_from_zero_when_the_reading_moves(rig: Rig) -> None:
    pull = _place(rig, "prereg")
    pull.required = PENDING
    _steps(rig, 13)  # 待ち 60 分
    pull.required = None  # 終わって落ちでない（合格。GitHub は拒む）
    _steps(rig, 6)  # 終わりの時計は 25 分（待ちの時計が残っていれば 90 分を超えている）
    assert _stall_issues(rig) == []
    rig.step()  # 終わりの時計が 30 分
    assert len(_stall_issues(rig)) == 1


def test_a_rerun_back_to_pending_restarts_the_clock(rig: Rig) -> None:
    pull = _place(rig, "prereg")
    _steps(rig, 5)  # 終わりの時計 20 分
    pull.required = PENDING  # 実行し直しで待ちに戻った
    _steps(rig, 4)
    pull.required = None
    _steps(rig, 5)  # 新しい終わりの時計 20 分（前の時計が残っていれば 65 分）
    assert _stall_issues(rig) == []
    _steps(rig, 2)
    assert len(_stall_issues(rig)) == 1


def test_a_new_head_clears_the_clock(rig: Rig) -> None:
    pull = _place(rig, "prereg")
    _steps(rig, 5)  # 20 分
    pull.commit = rig.world.derive(pull.commit, {"x/second.txt": b"2"})
    rig.world.branches[pull.branch] = pull.commit
    _steps(rig, 5)  # 新しい head で 20 分（合わせれば 45 分）
    assert _stall_issues(rig) == []
    assert _calls(rig, pull.number)[-1] == pull.commit


def test_only_the_two_required_checks_drive_the_clocks(rig: Rig) -> None:
    """必須でない検査が実行されていても、必須の 2 つが合格なら終わりの時計が進む（仮置き 4）。"""
    pull = _place(rig, "prereg")
    pull.required = READY
    for _ in range(STALL_STEPS):
        # その歩では、検査の一覧に必須でない検査の実行中の実行がある（すべての検査の読みは
        # 「まだ」。GitHub は merge を拒む）。
        pull.created_at = rig.clock.now() + timedelta(minutes=5)
        rig.step()
    assert len(_stall_issues(rig)) == 1
    assert "止まった時計: 検査は終わったが merge されない" in _stall_issues(rig)[0].body


def test_answer_two_asks_again_and_reports_on_the_same_issue(rig: Rig) -> None:
    """テスト 14: 答え 2 で時計を 0 から（2 つとも消す）。
    また 30 分入らなければ同じ issue に追記。"""
    pull = _place(rig, "prereg")
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    before = len(_calls(rig, pull.number))
    rig.world.answer(issue.number, "2")
    _steps(rig, STALL_STEPS - 1)
    assert len(_calls(rig, pull.number)) == before + STALL_STEPS - 1  # 頼み直した（--admin なし）
    assert not [c for c in issue.comments if c.body.startswith("追記:")]
    rig.step()
    assert [c for c in issue.comments if c.body.startswith("追記:")]
    assert _stall_issues(rig) == [issue] and _reasons(rig) == {"MERGE_STALLED"}


# --- テスト 19: 答え 3 の動き（決定 9） -----------------------------------------------------------


@pytest.mark.parametrize("kind", ["prereg", "report"])
def test_answer_three_ends_the_card(rig: Rig, kind: str) -> None:
    pull = _place(rig, kind)
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    rig.world.answer(issue.number, "3")
    rig.step()
    assert pull.state is PrState.CLOSED
    assert issue.closed and _reasons(rig) == set()
    assert _phase(rig) == "C14"
    assert "merge_stalled_prs" not in rig.card(CARD_ID)["checks"]


def test_answer_three_closes_and_redoes_the_ending_pr_in_the_usual_case(rig: Rig) -> None:
    """行 3 の答え 3「終わりの PR を閉じて作り直す」を、通常の場合（元のカードの原本が main の
    `queue/` に残っている）で作り直しまで確かめる（PR #273 のテストの不足 1）。古い PR を閉じ、
    同じブランチに同じ中身（カードを done/ に移す）の新しい PR を作り、新しい PR は並びを
    引き継がずに入る（第3.9節の (B)）。"""
    card = CardState(
        card_id=CARD_ID,
        mouth="human",
        phase="C14",
        taken_at=format_time(rig.clock.now()),
        symbol="GBPUSD",
        experiment=EXPERIMENT,
        version=2,
        outcome="HUMAN_ENDED",
    )
    store = _store(rig)
    store.save_card(card)
    store.save_global(GlobalState(boot_id="boot-1", cards=[CARD_ID], weekly_last_week="2026-11-16"))
    branch = BRANCH["done"]
    done = f"research/hypotheses/done/{CARD_ID}.yaml"
    rig.world.branches[branch] = rig.world.derive(rig.world.main, {done: RAW, QUEUE: None})
    old = rig.world.prs[rig.world.open_pr(branch, f"[runner] {branch}", "本文")]
    old.merge_refusal = CONFLICT
    card = store.load_card(CARD_ID)
    card.pr = {"kind": "done", "version": 2, "number": old.number}
    store.save_card(card)
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    assert "3. 終わりの PR を閉じて作り直す" in issue.body
    rig.world.answer(issue.number, "3")
    rig.step()
    assert old.state is PrState.CLOSED and issue.closed
    redone = [pr for pr in rig.world.routine() if pr.branch == branch and pr is not old]
    (new,) = redone
    assert rig.card(CARD_ID)["pr"]["number"] == new.number
    assert rig.card(CARD_ID)["pr"]["kind"] == "done"
    assert rig.world.files(new.commit).get(done) == RAW  # 同じ中身: 原本を done/ へ
    assert QUEUE not in rig.world.files(new.commit)
    assert _reasons(rig) == set() and "merge_stalled_prs" not in rig.card(CARD_ID)["checks"]
    _steps(rig, 2)  # 新しい PR は時計を新しく始め、合格で Voyager Research Engine の頼みで入る
    assert new.state is PrState.MERGED and rig.card(CARD_ID)["pr"] is None
    assert rig.world.files(rig.world.main).get(done) == RAW
    assert [item for item in _stall_issues(rig) if not item.closed] == []


def _ended_events(rig: Rig) -> list[tuple[str, str]]:
    """出来事の記録のうち、カードの終わり・棄却の行（種類と理由）。"""
    lines = rig.paths.events_path.read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines if line]
    return [
        (row["kind"], str(row.get("reason") or row.get("outcome")))
        for row in rows
        if row["kind"] in {"card_finished", "card_rejected"}
    ]


def _stop_by_tool(rig: Rig) -> None:
    """カードをツールの失敗で止める（本物の `_stop_card`）。"""
    store = _store(rig)
    state = store.load_global()
    assert state is not None
    cards = {card_id: store.load_card(card_id) for card_id in state.cards}
    ctx = _Context(state=state, cards=cards, now=rig.clock.now(), origin=rig.world.main)
    rig.runner()._stop_card(ctx, cards[CARD_ID], "TOOL_FAILURE", "終わりの PR と関わりのない止まり")
    store.save_card(cards[CARD_ID])
    store.save_global(state)


def _redo_ending(rig: Rig, pull: FakePr, stop: str) -> FakePr:
    """終わりの PR `pull` を止まり `stop` に入れ、答えで閉じて作り直させ、新しい PR を返す。"""
    if stop == "CI_FAILED":
        pull.forced_fail = 2
        _steps(rig, 2)
        rig.world.answer(rig.world.issue_for("CI_FAILED").number, "2")  # このカードを終える
    elif stop == "TOOL_FAILURE":  # 終わりの PR と関わりのない止まり
        _stop_by_tool(rig)
        rig.world.answer(rig.world.issue_for("TOOL_FAILURE").number, "2")  # このカードを終える
    else:
        pull.merge_refusal = CONFLICT
        _steps(rig, STALL_STEPS)
        (issue,) = [item for item in _stall_issues(rig) if not item.closed]
        rig.world.answer(issue.number, "3")  # 終わりの PR を閉じて作り直す
    rig.step()
    assert _state(pull) is PrState.CLOSED
    new = [pr for pr in rig.world.routine() if pr.branch == pull.branch][-1]
    assert new is not pull
    return new


@pytest.mark.parametrize("stop", ["CI_FAILED", "MERGE_STALLED", "TOOL_FAILURE"])
@pytest.mark.parametrize("end", ["rejected", "ended"])
def test_a_redone_ending_pr_keeps_the_first_reason_and_contents(
    rig: Rig, end: str, stop: str
) -> None:
    """行 3: 終わり・棄却の PR を閉じて作り直しても、終わり方の記録は元と同じ中身（本当の終わり方の
    理由・時刻・版）で、どの理由の止まりでも、止まりの理由に置き換わらない。終わりは 1 回だけ
    数える（D33 §3.7・§3.9。週の要約と画面は出来事の記録を数える）。2 回作り直しても同じ。"""
    if end == "rejected":
        data = card_data()
        data["evidence_estimate"]["reaches_floor"] = "UNLIKELY"
        rig.world.put_on_main({QUEUE: card_bytes(data)})
        rig.step()
        reason, counted = "CARD_EVIDENCE_UNLIKELY", "card_rejected"
    else:
        rig.step()
        (prereg,) = [pr for pr in rig.world.routine() if pr.branch.startswith("runner/prereg-")]
        prereg.merge_refusal = CONFLICT
        _steps(rig, STALL_STEPS)
        (issue,) = _stall_issues(rig)
        rig.world.answer(issue.number, "3")  # 進行中のカードを終える: 理由は答えた止まりの理由
        rig.step()
        reason, counted = "MERGE_STALLED", "card_finished"
    path = f"research/hypotheses/done/{CARD_ID}.outcome.yaml"
    (first,) = [pr for pr in rig.world.routine() if pr.branch == BRANCH["done"]]
    written = rig.world.files(first.commit)[path]
    assert f'reason: "{reason}"'.encode() in written
    second = _redo_ending(rig, first, stop)
    third = _redo_ending(rig, second, stop)
    for pull in (second, third):
        assert rig.world.files(pull.commit)[path] == written
    assert rig.card(CARD_ID)["outcome"] == reason and _phase(rig) == "C14"
    assert _ended_events(rig) == [(counted, reason)]


@pytest.mark.parametrize("stop", ["CI_FAILED", "MERGE_STALLED", "TOOL_FAILURE"])
def test_a_finished_card_whose_report_pr_is_ended_is_counted_once(rig: Rig, stop: str) -> None:
    """行 2: 一巡の報告の PR が main に入らないまま終えると、報告の代わりに終わりの PR を作るので、
    終わり方の理由は今までどおり答えた止まりの理由にする。終わりの件数は増やさない。"""
    pull = _place(rig, "report")
    rig.world.put_on_main(
        {
            f"research/hypotheses/done/{CARD_ID}.yaml": None,
            f"research/hypotheses/taken/{CARD_ID}.yaml": RAW,
        }
    )
    store = _store(rig)
    card = store.load_card(CARD_ID)
    card.outcome = "REPORTED"
    store.save_card(card)
    new = _redo_ending(rig, pull, stop)
    path = f"research/hypotheses/done/{CARD_ID}.outcome.yaml"
    assert f'reason: "{stop}"'.encode() in rig.world.files(new.commit)[path]
    assert rig.card(CARD_ID)["outcome"] == stop and _phase(rig) == "C14"
    assert _ended_events(rig) == []


def test_a_finished_card_whose_report_is_in_main_stays_reported(rig: Rig) -> None:
    """一巡の報告の PR がもう main に入っているカードを、別の止まりで終え直しても、作る PR は無く、
    状態の終わり方の理由も main の記録（`REPORTED`）のまま変わらない。"""
    _inject(rig, "C14", outcome="REPORTED")
    _stop_by_tool(rig)
    rig.world.answer(rig.world.issue_for("TOOL_FAILURE").number, "2")
    rig.step()
    card = rig.card(CARD_ID)
    assert card["outcome"] == "REPORTED" and card["phase"] == "C14" and card["pr"] is None
    assert rig.world.routine() == [] and _reasons(rig) == set()
    assert not rig.paths.events_path.exists() or _ended_events(rig) == []


@pytest.mark.parametrize("kind", ["final", "exec"])
def test_answer_three_is_not_offered_where_the_card_cannot_end(rig: Rig, kind: str) -> None:
    pull = _place(rig, kind)
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    rig.world.answer(issue.number, "3")
    _steps(rig, 2)
    assert pull.state is PrState.OPEN and not issue.closed
    assert "MERGE_STALLED" in _stalled_reasons(rig, kind)


def test_answer_three_closes_the_ideator_pr_without_counting_a_failure(rig: Rig) -> None:
    pull = _place(rig, "cards")
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    rig.world.answer(issue.number, "3")
    rig.step()
    state = rig.state()
    assert pull.state is PrState.CLOSED and issue.closed
    assert state["cards_pr"] is None and _global_reasons_of(state) == set()
    assert not state["failure_streaks"].get("ci") and state["ci_failed_cards_prs"] == []


def _global_reasons_of(state: dict[str, Any]) -> set[str]:
    return {item["reason"] for item in state["reasons"]}


# --- テスト 6・15: 全体の止まりの並び（仮置き 12） ------------------------------------------------


def _two_global(rig: Rig) -> tuple[FakePr, FakePr, FakeIssue]:
    """実行記録の PR が先に止まり、2 歩後に発想役のカードの PR も止まる（issue は 1 つ）。"""
    run = _place(rig, "exec")
    _steps(rig, 2)
    cards = _open(rig, BRANCH["cards"])
    state = _store(rig).load_global()
    assert state is not None
    state.cards_pr = {"number": cards.number, "cards": []}
    _store(rig).save_global(state)
    _steps(rig, STALL_STEPS - 2)
    (issue,) = _stall_issues(rig)
    assert rig.state()["merge_stalled_prs"] == [run.number]
    assert "\n3. " not in issue.body  # 実行記録の PR だけの間は答えは 2 つ
    _steps(rig, 2)
    assert _stall_issues(rig) == [issue]  # issue を増やさない
    assert rig.state()["merge_stalled_prs"] == [run.number, cards.number]
    (added,) = [c for c in issue.comments if f"PR #{cards.number}" in c.body]
    assert "答えの番号を次のとおりに改める" in added.body
    assert "3. 発想役のカードの PR を閉じる" in added.body
    return run, cards, issue


def test_a_global_stop_with_two_prs_is_released_only_when_both_are_merged(rig: Rig) -> None:
    run, cards, issue = _two_global(rig)
    run.merge_refusal = None
    rig.step()
    assert run.state is PrState.MERGED
    assert _global_reasons(rig) == {"MERGE_STALLED"} and not issue.closed
    assert rig.state()["merge_stalled_prs"] == [cards.number]
    cards.merge_refusal = None
    rig.step()
    assert cards.state is PrState.MERGED
    assert _global_reasons(rig) == set() and issue.closed


def test_answer_three_leaves_the_run_record_pr_and_asks_again_without_three(rig: Rig) -> None:
    run, cards, issue = _two_global(rig)
    rig.world.answer(issue.number, "3")
    rig.step()
    assert cards.state is PrState.CLOSED and run.state is PrState.OPEN
    state = rig.state()
    assert state["merge_stalled_prs"] == [run.number] and state["cards_pr"] is None
    assert not state["failure_streaks"].get("ci") and state["ci_failed_cards_prs"] == []
    assert issue.closed  # 前の問いは閉じ、残る原因の PR で問い直す
    (again,) = [item for item in _stall_issues(rig) if not item.closed]
    assert f"#{run.number}" in again.body and "\n3. " not in again.body
    assert _global_reasons(rig) == {"MERGE_STALLED"}
    rig.world.answer(again.number, "3")  # 答え 3 は出していないので読まない
    rig.step()
    assert run.state is PrState.OPEN and not again.closed


# --- テスト 17: 実行記録の PR の送り直しで、古い番号が並びから外れる（第3.9節の (B)） -------------


def _run_record_pr(rig: Rig) -> FakePr:
    rig.step()
    rig.step()
    rig.wrapper.finish(0, 0, lines=2)
    rig.step()
    (old,) = [pr for pr in rig.world.routine() if pr.branch == "runner/exec"]
    return old


def test_a_resent_run_record_pr_releases_the_old_number_and_starts_a_new_clock(rig: Rig) -> None:
    old = _run_record_pr(rig)
    old.forced_fail = 2
    _steps(rig, 2)  # 落ち → 実行し直し → また落ち: カードの CI_FAILED
    assert _reasons(rig) == {"CI_FAILED"}
    old.forced_fail = 0
    old.merge_refusal = CONFLICT  # 直って合格したが入らない（#210 の型）
    _steps(rig, STALL_STEPS)
    (stall,) = _stall_issues(rig)
    assert rig.state()["merge_stalled_prs"] == [old.number]
    rig.world.answer(rig.world.issue_for("CI_FAILED").number, "2")  # このカードを終える
    resent: list[FakePr] = []
    for _ in range(3):
        rig.step()
        resent = [pr for pr in rig.world.routine() if pr.branch == "runner/exec"][1:]
        if resent:
            break
    (new,) = resent
    assert old.state is PrState.CLOSED
    assert stall.closed and _global_reasons(rig) == set()
    assert rig.state()["merge_stalled_prs"] == []
    new.merge_refusal = CONFLICT
    _steps(rig, STALL_STEPS - 1)
    assert [item for item in _stall_issues(rig) if not item.closed] == []
    rig.step()  # 新しい PR は時計を新しく始め、30 分後も入らなければ新しい止まり
    (again,) = [item for item in _stall_issues(rig) if not item.closed]
    assert again.number != stall.number and f"PR #{new.number}" in again.body
    assert rig.state()["merge_stalled_prs"] == [new.number]


# --- PR 1 が挙げた「近い形」: 作り直した終わりの PR の後に、古い終わりの PR が手で merge された ---


def test_a_redone_ending_pr_left_behind_by_a_manual_merge_is_handed_to_a_human(rig: Rig) -> None:
    """終わりの PR を Voyager Research Engine が閉じて作り直した後、人間が古い終わりの PR を
    開き直して手で merge し、GitHub が新しい終わりの PR の merge を拒むとき（中身は同じなので衝突は
    しない見込みだが、拒まれても）。Voyager Research Engine は黙って待たず、30 分で
    `MERGE_STALLED` で人間に渡す。
    答え 3（閉じて作り直す）では、カードが既に done/ に入っているので作り直さずに閉じて終わる。"""
    rig.step()  # 取り出して事前登録の PR
    (prereg,) = [pr for pr in rig.world.routine() if pr.branch.startswith("runner/prereg-")]
    rig.github.close_pr(prereg.number)  # 閉じられた: CI_FAILED
    rig.step()
    rig.world.answer(rig.world.issue_for("CI_FAILED").number, "2")  # このカードを終える
    rig.step()
    (first,) = [pr for pr in rig.world.routine() if pr.branch == f"runner/report-{CARD_ID}"]
    assert rig.card(CARD_ID)["pr"]["kind"] == "done"
    first.forced_fail = 2  # 終わりの PR が CI に通らない: CI_FAILED
    _steps(rig, 2)
    assert _reasons(rig) == {"CI_FAILED"}
    rig.world.answer(rig.world.issue_for("CI_FAILED").number, "2")  # 閉じて作り直す
    rig.step()
    done = [pr for pr in rig.world.routine() if pr.branch == f"runner/report-{CARD_ID}"]
    assert len(done) == 2 and first.state is PrState.CLOSED
    second = done[1]
    first.forced_fail = 0
    rig.world.reopen(first.number)  # 人間が古い終わりの PR を開き直して手で merge した
    rig.world.merge(first.number)
    second.merge_refusal = CONFLICT  # 新しい終わりの PR は衝突で入らない
    _steps(rig, STALL_STEPS)
    assert _calls(rig, first.number) == []  # 古い PR には頼まない（行 8）
    (issue,) = [item for item in _stall_issues(rig) if not item.closed]
    assert f"PR #{second.number}" in issue.body
    assert "3. 終わりの PR を閉じて作り直す" in issue.body
    assert _reasons(rig) == {"MERGE_STALLED"}
    rig.world.answer(issue.number, "3")
    rig.step()
    assert second.state is PrState.CLOSED
    assert len([pr for pr in rig.world.routine() if pr.branch == f"runner/report-{CARD_ID}"]) == 2
    assert _reasons(rig) == set() and _phase(rig) == "C14" and rig.card(CARD_ID)["pr"] is None


def _redone_after_ci(rig: Rig) -> tuple[FakePr, FakePr]:
    """検査に落ちた終わりの PR を作り直させ、古い PR を人間が開き直して手で merge したところ。"""
    data = card_data()
    data["evidence_estimate"]["reaches_floor"] = "UNLIKELY"
    rig.world.put_on_main({QUEUE: card_bytes(data)})
    rig.step()
    (first,) = [pr for pr in rig.world.routine() if pr.branch == BRANCH["done"]]
    second = _redo_ending(rig, first, "CI_FAILED")
    first.forced_fail = 0
    rig.world.reopen(first.number)
    rig.world.merge(first.number)
    return first, second


def test_a_redone_ending_pr_with_nothing_left_to_change_is_merged(rig: Rig) -> None:
    """作り直した終わりの PR は元と同じ中身なので、古い PR が先に main に入ると、新しい PR が変える
    物は無くなる。main の先頭と比べる検査を、古い PR が入る前に合格していれば、衝突せずに merge
    され、待ちの枠が空く（黙って待たない。main の終わり方の記録は元のまま）。"""
    first, second = _redone_after_ci(rig)
    path = f"research/hypotheses/done/{CARD_ID}.outcome.yaml"
    written = rig.world.files(rig.world.main)[path]
    assert rig.world.files(second.commit)[path] == written
    assert rig.world.applied_changes(second) == ()  # 差分は空
    _steps(rig, 2)
    assert second.state is PrState.MERGED and rig.card(CARD_ID)["pr"] is None
    assert rig.world.files(rig.world.main)[path] == written
    assert _reasons(rig) == set() and _stall_issues(rig) == []
    assert first.state is PrState.MERGED


def test_a_redone_ending_pr_checked_after_the_old_one_is_handed_to_a_human(rig: Rig) -> None:
    """古い PR が main に入った後に新しい PR の検査が実行されると、差分が空なので、定型 PR の検査
    （カードの移動と終わり方の記録が要る）に落ちる。2 回目の落ちで `CI_FAILED` として人間に渡す。
    「このカードを終える」では、カードがもう done/ にあるので、PR を閉じるだけで作り直さない。"""
    _, second = _redone_after_ci(rig)
    rig.world.ci(second)  # 本物の検査（tools.ops.runner_ci）を、今の main の先頭から当てる
    assert not second.ci_ok
    assert any("done/ への移動が無い" in message for message in second.ci_messages)
    assert any("要るファイルが無い" in message for message in second.ci_messages)
    _steps(rig, 2)
    assert _reasons(rig) == {"CI_FAILED"} and second.state is PrState.OPEN
    rig.world.answer(rig.world.issue_for("CI_FAILED").number, "2")
    rig.step()
    assert _state(second) is PrState.CLOSED
    assert len([pr for pr in rig.world.routine() if pr.branch == BRANCH["done"]]) == 2
    card = rig.card(CARD_ID)
    assert card["pr"] is None and card["sending"] is None and card["phase"] == "C14"
    assert card["outcome"] == "CARD_EVIDENCE_UNLIKELY" and _reasons(rig) == set()


def test_an_ending_already_in_main_is_not_made_again(rig: Rig) -> None:
    """作り直しの答えを当てる時点で、人間が古い終わりの PR を手で merge していれば（カードは
    もう done/ にある）、PR を作らない。"""
    data = card_data()
    data["evidence_estimate"]["reaches_floor"] = "UNLIKELY"
    rig.world.put_on_main({QUEUE: card_bytes(data)})
    rig.step()
    (first,) = [pr for pr in rig.world.routine() if pr.branch == BRANCH["done"]]
    _stop_by_tool(rig)
    rig.world.answer(rig.world.issue_for("TOOL_FAILURE").number, "2")
    rig.world.merge(first.number)
    rig.step()
    assert [pr for pr in rig.world.routine() if pr.branch == BRANCH["done"]] == [first]
    card = rig.card(CARD_ID)
    assert card["pr"] is None and card["sending"] is None
    assert card["outcome"] == "CARD_EVIDENCE_UNLIKELY"


# --- 閉じられたのを見た番号は、待ちの枠の PR の分だけ残す（PR #266 の軽い指摘 3） -----------------


def test_closed_seen_numbers_are_dropped_once_the_pr_leaves_the_waiting_slot(rig: Rig) -> None:
    pull = _place(rig, "prereg")
    rig.github.close_pr(pull.number)
    rig.world.reopen(pull.number)
    rig.step()
    assert rig.state()["closed_seen_prs"] == [pull.number]
    rig.world.merge(pull.number)  # 人間が手で merge した: 枠から外れる
    rig.step()
    assert rig.card(CARD_ID)["pr"] is None
    assert rig.state()["closed_seen_prs"] == []


# --- issue に書けないときも、止まりと並びは食い違わない -------------------------------------------


def test_a_failed_comment_does_not_keep_a_stop_without_causes(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.fixtures.research_runner import FakeGitHub
    from tools.ops.hypothesis_cards.repo import ToolFailure

    pull = _place(rig, "prereg")
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)

    def broken(self: FakeGitHub, number: int, body: str) -> None:
        raise ToolFailure("gh issue comment: 502")

    monkeypatch.setattr(FakeGitHub, "comment", broken)
    rig.world.merge(pull.number)
    rig.step()
    assert "MERGE_STALLED" not in _reasons(rig) and issue.closed


def test_a_failed_renumbering_comment_is_asked_again_in_a_new_issue(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """発想役のカードの PR が加わったときに答えの番号を書けなかった: 次の 1 歩で組の食い違いを
    見つけ、3 つ目を出した新しい issue で問い直す（答え 3 を読めないまま残さない）。"""
    from tests.fixtures.research_runner import FakeGitHub
    from tools.ops.hypothesis_cards.repo import ToolFailure

    run = _place(rig, "exec")
    _steps(rig, 2)
    cards = _open(rig, BRANCH["cards"])
    state = _store(rig).load_global()
    assert state is not None
    state.cards_pr = {"number": cards.number, "cards": []}
    _store(rig).save_global(state)
    _steps(rig, STALL_STEPS - 2)
    (issue,) = _stall_issues(rig)
    original = FakeGitHub.comment

    def broken(self: FakeGitHub, number: int, body: str) -> None:
        raise ToolFailure("gh issue comment: 502")

    monkeypatch.setattr(FakeGitHub, "comment", broken)
    _steps(rig, 2)  # 発想役のカードの PR も止まったが、番号を書けない
    assert rig.state()["merge_stalled_prs"] == [run.number, cards.number]
    monkeypatch.setattr(FakeGitHub, "comment", original)
    rig.step()
    (again,) = [item for item in _stall_issues(rig) if not item.closed]
    assert again.number != issue.number and issue.closed
    assert "3. 発想役のカードの PR を閉じる" in again.body


def test_a_failed_issue_close_keeps_the_stop_until_it_can_be_released(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #273 の Codex 1 巡目の指摘: 原因の PR が merge された歩で issue を閉じられなくても、
    理由を残して次の 1 歩でやり直す（理由だけ消えて C13 に取り残されない）。"""
    from tests.fixtures.research_runner import FakeGitHub
    from tools.ops.hypothesis_cards.repo import ToolFailure

    pull = _place(rig, "prereg")
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    original = FakeGitHub.close_issue

    def broken(self: FakeGitHub, number: int) -> None:
        raise ToolFailure("gh issue close: 502")

    monkeypatch.setattr(FakeGitHub, "close_issue", broken)
    rig.world.merge(pull.number)
    rig.step()
    assert _reasons(rig) == {"MERGE_STALLED"} and _phase(rig) == "C13"  # 理由を残した
    assert "TOOL_FAILURE" not in rig.card(CARD_ID)["retries"]
    monkeypatch.setattr(FakeGitHub, "close_issue", original)
    rig.step()
    assert _reasons(rig) == set() and issue.closed
    assert _phase(rig) in {"C3", "C4"}  # 止まる前の段に戻り、merge の後の段へ進んだ
