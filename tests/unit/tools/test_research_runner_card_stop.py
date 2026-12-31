"""人間が起動待ちのカード 1 枚を、他のカードを止めずに終える仕組み（D38）を人工の世界で確かめる。

週の要約の issue に「止めて <カードの識別子>」と書くと、
Voyager Research Engine はそのカードだけを止めて
（C13。理由 `HUMAN_CARD_STOP`）問いの issue を立て、答え「1」で今の「このカードを終える」（T41）の
動きでカードを `done/` に移す（D38 の決定 1〜3・仮置き 2〜8）。

本物の run・GitHub・エージェント・`runs/` には触れない（`tests.fixtures.research_runner`）。
カード・台帳の
行はすべて人工の値で、成績の数値・判定の値は扱わない。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.hypothesis_cards import card_bytes, card_data
from tests.fixtures.research_runner import FakeIssue, Rig, make_rig
from tools.ops.hypothesis_cards.emit import dump_document
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.intake import INTAKE_PATH
from tools.ops.research_runner.ports import ChangeOutput
from tools.ops.research_runner.reasons import REASONS, Action, Recovery, Scope, options_for
from tools.ops.research_runner.runner import Runner

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

FIRST = card_data(symbol="GBPUSD", title="dual-ema", created_at="2026-11-20T03:00:00Z")
SECOND = card_data(symbol="AUDUSD", title="dual-ema-two", created_at="2026-11-21T03:00:00Z")
A = str(FIRST["id"])
B = str(SECOND["id"])
MEMO = "cd" * 32


def _queue(card_id: str) -> str:
    return f"research/hypotheses/queue/{card_id}.yaml"


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    made = make_rig(tmp_path)
    made.world.put_on_main({_queue(A): card_bytes(FIRST)})
    return made


def _phase(rig: Rig, card: str = A) -> str:
    return str(rig.card(card)["phase"])


def _until(rig: Rig, phase: str, *, card: str = A, limit: int = 6) -> None:
    path = rig.paths.state_dir / "cards" / f"{card}.json"
    for _ in range(limit):
        if path.is_file() and _phase(rig, card) == phase:
            return
        rig.step()
    assert _phase(rig, card) == phase


@contextmanager
def _no_launch(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """起動（`_schedule`）だけを止める（起動待ちのカードを C3 に置いておくため）。"""
    with monkeypatch.context() as patch:
        patch.setattr(Runner, "_schedule", lambda self, ctx: None)
        yield


def _edit_card(rig: Rig, card: str, **fields: Any) -> None:
    """状態のファイルの項目を書き換える（テストの場面を作るためだけ）。"""
    path = rig.paths.state_dir / "cards" / f"{card}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(fields)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _weekly(rig: Rig) -> FakeIssue:
    number = rig.state()["weekly_issue"]
    assert number is not None
    return rig.world.issues[int(number)]


def _write(rig: Rig, body: str) -> None:
    """週の要約の issue に人間がコメントを書く。"""
    rig.world.answer(_weekly(rig).number, body)


def _replies(rig: Rig) -> list[str]:
    """週の要約の issue への Voyager Research Engine の返し（週の要約の本文を除く）。"""
    return [
        comment.body
        for comment in _weekly(rig).comments
        if comment.by_runner and not comment.body.startswith("週: ")
    ]


def _stop_issues(rig: Rig) -> list[FakeIssue]:
    return [issue for issue in rig.world.issues.values() if issue.label == "runner-stop"]


def _two_waiting(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """カード A・B の 2 枚を起動待ち（C3）に置く。

    取り出しは起動待ちのカードがある間は次を取らない（D25 §3.6 の 4）ので、A を一時的に止まり
    （理由なし）に見せて B を取り出させ、B が C3 に来たら A を C3 に戻す。
    """
    with _no_launch(monkeypatch):
        _until(rig, "C3", card=A)
        _edit_card(rig, A, phase="C13")
        rig.world.put_on_main({_queue(B): card_bytes(SECOND)})
        _until(rig, "C3", card=B)
        _edit_card(rig, A, phase="C3")
    assert _phase(rig, A) == _phase(rig, B) == "C3"
    assert rig.wrapper.launched == []


# --- 理由の表（D38 §5.3、仮置き 4） ---


def test_the_reason_row_asks_to_end_the_card_with_three_answers() -> None:
    row = REASONS["HUMAN_CARD_STOP"]
    assert row.scope is Scope.CARD and row.recovery is Recovery.STOP and not row.auto
    options = options_for("HUMAN_CARD_STOP")
    assert [option.label for option in options] == [
        "このカードを終える（推奨）",
        "止めたまま",
        "続ける（起動待ちに戻す）",
    ]
    assert [option.action for option in options] == [
        Action.END_CARD,
        Action.KEEP,
        Action.RESUME_WAITING,
    ]


# --- 1. 1 枚だけ止まり、ほかのカードは起動される ---


def test_stopping_one_waiting_card_launches_the_other_in_the_same_step(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _two_waiting(rig, monkeypatch)
    _write(rig, f"止めて {A}")
    rig.step()
    assert _phase(rig, A) == "C13"
    card = rig.card(A)
    assert [item["reason"] for item in card["reasons"]] == ["HUMAN_CARD_STOP"]
    assert card["return_phase"] == "C3"
    assert rig.state()["reasons"] == []  # 全体の理由は増えない
    issue = rig.world.issue_for("HUMAN_CARD_STOP")
    assert issue.title == f"[runner] 止まった: HUMAN_CARD_STOP {A}"
    assert "C3 起動待ち" in issue.body
    assert len(_stop_issues(rig)) == 1
    # 同じ 1 歩の起動で、もう片方（B）だけが起動された。
    assert _phase(rig, B) == "C4"
    assert len(rig.wrapper.launched) == 1
    assert rig.card(B)["experiment"] in rig.wrapper.launched[0]["experiment"]
    assert _replies(rig) == []  # 受け付けたときは返さない（止まりの issue が知らせ）
    rig.step()
    assert _phase(rig, A) == "C13" and len(rig.wrapper.launched) == 1


# --- 2. 答え「1」で終える（T41） ---


def test_answer_one_ends_the_card_with_a_done_pr_of_three_files(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "C3")
        _write(rig, f"止めて {A}")
        rig.step()
    assert _phase(rig) == "C13"
    before = rig.state()
    issue = rig.world.issue_for("HUMAN_CARD_STOP")
    rig.world.answer(issue.number, "1")
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C14" and card["outcome"] == "HUMAN_CARD_STOP"
    assert card["reasons"] == [] and issue.closed
    done = [pr for pr in rig.world.routine() if pr.branch == f"runner/report-{A}"]
    assert len(done) == 1 and done[0].ci_ok, done[0].ci_messages
    base = rig.world.files(rig.world.merge_base(rig.world.main, done[0].commit))
    head = rig.world.files(done[0].commit)
    changed = {path for path in set(base) | set(head) if base.get(path) != head.get(path)}
    assert changed == {
        f"research/hypotheses/taken/{A}.yaml",
        f"research/hypotheses/done/{A}.yaml",
        f"research/hypotheses/done/{A}.outcome.yaml",
    }
    outcome = head[f"research/hypotheses/done/{A}.outcome.yaml"].decode("utf-8")
    assert 'reason: "HUMAN_CARD_STOP"' in outcome and "last_version: 1" in outcome
    # 事前登録の生成物と注記は main に残る（取り下げの印も足さない。D38 の仮置き 6）。
    prereg = [path for path in base if path.startswith(f"research/loops/{A}/")]
    assert prereg and all(path in head for path in prereg)
    after = rig.state()
    # 棄却の連続の数・失敗の連続の数は変わらない（D38 の仮置き 8）。実行記録の要求も出さない。
    assert after["reject_streak"] == before["reject_streak"]
    assert after["failure_streaks"] == before["failure_streaks"]
    assert after["exec_queue"] == [] and after["exec_pr"] is None
    assert rig.wrapper.launched == []
    # 通し: 終わりの PR が CI の合格で merge され、カードは C14 のまま。
    rig.step()
    assert done[0].merge_commit is not None
    assert f"research/hypotheses/done/{A}.outcome.yaml" in rig.world.files(rig.world.main)
    assert f"research/hypotheses/taken/{A}.yaml" not in rig.world.files(rig.world.main)
    assert _phase(rig) == "C14"


# --- 3. 答え「3」「2」 ---


def test_answer_three_returns_to_waiting_and_answer_two_keeps_the_stop(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "C3")
        _write(rig, f"止めて {A}")
        rig.step()
        issue = rig.world.issue_for("HUMAN_CARD_STOP")
        rig.world.answer(issue.number, "2")
        rig.step()
        assert _phase(rig) == "C13" and not issue.closed
        assert rig.card(A)["reasons"][0]["answer"] == 2
    rig.world.answer(issue.number, "3")
    rig.step()  # 理由を外して C3 へ戻し、同じ 1 歩の起動で起動される
    card = rig.card(A)
    assert issue.closed and card["reasons"] == [] and card["return_phase"] is None
    assert card["phase"] == "C4" and len(rig.wrapper.launched) == 1


def test_answer_three_keeps_other_reasons_on_the_card(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ほかの理由が残っていれば C13 のまま（D38 §5.6 の e15h の 3）。"""
    with _no_launch(monkeypatch):
        _until(rig, "C3")
        _write(rig, f"止めて {A}")
        rig.step()
        card = rig.card(A)
        card["reasons"].append(
            {
                "reason": "REPRO_MISMATCH",
                "issue": None,
                "detail": "試験",
                "opened_at": card["reasons"][0]["opened_at"],
            }
        )
        _edit_card(rig, A, reasons=card["reasons"])
        issue = rig.world.issue_for("HUMAN_CARD_STOP")
        rig.world.answer(issue.number, "3")
        rig.step()
    card = rig.card(A)
    assert card["phase"] == "C13" and issue.closed
    assert [item["reason"] for item in card["reasons"]] == ["REPRO_MISMATCH"]


# --- 4. 全体の停止の間も受け付ける（D38 の仮置き 7） ---


def test_a_card_stop_during_the_global_pause_ends_the_card_and_keeps_the_pause(rig: Rig) -> None:
    rig.step()
    _write(rig, "止めて")
    _until(rig, "C3")
    assert [item["reason"] for item in rig.state()["reasons"]] == ["HUMAN_PAUSE"]
    assert rig.wrapper.launched == []
    _write(rig, f"止めて {A}")
    rig.step()
    assert _phase(rig) == "C13"
    rig.world.answer(rig.world.issue_for("HUMAN_CARD_STOP").number, "1")
    rig.step()
    assert _phase(rig) == "C14"
    done = [pr for pr in rig.world.routine() if pr.branch == f"runner/report-{A}"]
    assert len(done) == 1
    rig.step()  # 全体の停止の間も merge を頼む
    assert done[0].number in [number for number, _ in rig.world.merge_calls]
    assert done[0].merge_commit is not None
    assert [item["reason"] for item in rig.state()["reasons"]] == ["HUMAN_PAUSE"]
    assert rig.wrapper.launched == []


# --- 5. 受け付けない場合 ---


def _stops(rig: Rig) -> dict[str, Any]:
    """止まりに関わる状態（カードごとの理由の集合と止まる前の段、全体の理由の集合）。"""
    state = rig.state()
    return {
        "global": state["reasons"],
        **{
            card: (rig.card(card)["reasons"], rig.card(card)["return_phase"])
            for card in state["cards"]
        },
    }


def _assert_refused_once(rig: Rig, body: str, expected: str) -> None:
    """止まりを何も足さず（問いの issue も作らず）、週の要約の issue に返しが 1 回だけ届く。

    返しの文は、読んだ時点（1 歩の始め。カードの段より前）のカードの様子で決まる。
    """
    before = _stops(rig)
    issues = len(_stop_issues(rig))
    replies = len(_replies(rig))
    _write(rig, body)
    rig.step()
    assert _replies(rig)[replies:] == [expected]
    assert len(_stop_issues(rig)) == issues
    assert _stops(rig) == before
    rig.step()  # 次の 1 歩で同じ返しを繰り返さない
    assert len(_replies(rig)) == replies + 1


def test_an_unknown_identifier_is_answered_and_not_stopped(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "C3")
        _assert_refused_once(
            rig,
            "止めて h-20261120-dual",  # 識別子の一部だけは状態に無い識別子（仮置き 2）
            "h-20261120-dual は Voyager Research Engine の状態に無い"
            "（取り出し前のカードは普通の PR で仮説カードキューから外す）",
        )
        assert _phase(rig) == "C3"


def test_a_running_card_is_answered_and_not_stopped(rig: Rig) -> None:
    _until(rig, "C4")
    _assert_refused_once(
        rig,
        f"止めて {A}",
        f"{A} は run が実行中。止めるなら全体の停止か、見積りの 2 倍の一時停止の問いで",
    )
    assert _phase(rig) == "C4"


def test_an_already_stopped_card_is_answered_with_its_question(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "C3")
        _write(rig, f"止めて {A}")
        rig.step()
        own = rig.world.issue_for("HUMAN_CARD_STOP")
        _assert_refused_once(
            rig, f"止めて {A}", f"{A} は既に受け付けた。問い #{own.number} に答える"
        )
    # ほかの理由の止まり（起動のツールの失敗 2 回で TOOL_FAILURE）。
    rig2 = make_rig(tmp_path / "other")
    rig2.world.put_on_main({_queue(A): card_bytes(FIRST)})
    rig2.wrapper.refuse = True
    _until(rig2, "C13", limit=8)
    tool = rig2.world.issue_for("TOOL_FAILURE")
    _assert_refused_once(
        rig2,
        f"止めて {A}",
        f"{A} は既に止まっている。その止まりの問い #{tool.number} に"
        "「このカードを終える」の番号で答える",
    )


def test_an_ended_card_is_answered(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "C3")
        _write(rig, f"止めて {A}")
        rig.step()
        rig.world.answer(rig.world.issue_for("HUMAN_CARD_STOP").number, "1")
        rig.step()
        assert _phase(rig) == "C14"
        _assert_refused_once(rig, f"止めて {A}", f"{A} は既に終わっている")


def test_a_card_in_another_stage_is_answered(rig: Rig) -> None:
    rig.step()
    assert _phase(rig) == "C2"
    _assert_refused_once(rig, f"止めて {A}", f"{A} は今の段（C2 登録 PR 待ち）では受け付けない")


def test_a_card_with_a_launch_mark_is_answered(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "C3")
        version_dir = rig.paths.repo / "runs" / "experiments" / "x" / "v1"
        _edit_card(
            rig,
            A,
            run={
                "version": 1,
                "launching_at": "2026-11-24T01:00:00Z",
                "version_dir": str(version_dir),
            },
        )
        _assert_refused_once(
            rig, f"止めて {A}", f"{A} は run の起動の途中。終わってからもう一度書く"
        )
        assert _phase(rig) == "C3"


def _change() -> bytes:
    return dump_document(
        {
            "schema_version": 1,
            "card": A,
            "from_version": 1,
            "decision": "CHANGE",
            "change_kind": "PARAMETERS",
            "operations": [
                {
                    "op": "set_axis_values",
                    "instance": "slow_ema",
                    "parameter": "period",
                    "values": [100, 150],
                }
            ],
            "reason": "長い側の移動平均を広げると取引の数がどう変わるかを見る",
            "prediction": "取引が減り、横ばいの局面での負けが減る",
            "memo_sha256": MEMO,
        }
    )


def test_a_waiting_version_two_is_refused_while_its_reproduction_runs(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """版 2 の起動待ちで再現が実行されている間は受け付けず、再現が終わった後は受け付けて終える
    （終わり方の記録の最後の版は、事前登録だけで実行されていない版 2。D38 §5.7）。"""
    rig.workers.add("analyst_change", ChangeOutput("CHANGE", _change(), "analysis/memo.md", MEMO))
    _until(rig, "C4")
    rig.wrapper.finish(0, 0, lines=2)
    rig.step()
    _until(rig, "C2")
    _until(rig, "C3")
    assert rig.card(A)["version"] == 2 and "reproduce" in rig.card(A)["procs"]
    _assert_refused_once(rig, f"止めて {A}", f"{A} は再現の途中。終わってからもう一度書く")
    assert _phase(rig) == "C3" and len(rig.wrapper.launched) == 1  # 再現が枠を使うので版 2 は待つ
    signals = len(rig.procs.signals)
    with _no_launch(monkeypatch):
        rig.procs.finish("reproduce", 0)
        rig.step()  # 再現が一致（記録）
        assert _phase(rig) == "C3" and "reproduce" not in rig.card(A)["procs"]
        _write(rig, f"止めて {A}")
        rig.step()
        assert _phase(rig) == "C13"
        rig.world.answer(rig.world.issue_for("HUMAN_CARD_STOP").number, "1")
        rig.step()
    assert _phase(rig) == "C14" and len(rig.wrapper.launched) == 1
    assert len(rig.procs.signals) == signals  # 終わらせるプロセスは無かった
    done = next(pr for pr in rig.world.routine() if pr.branch == f"runner/report-{A}")
    outcome = rig.world.files(done.commit)[f"research/hypotheses/done/{A}.outcome.yaml"]
    assert b"last_version: 2" in outcome
    assert rig.state()["exec_queue"] == []  # 版 1 の記録は済んでいるので実行記録の要求は無い


# --- 6. 読む形（D38 の仮置き 2） ---


def test_only_the_exact_two_word_form_stops_a_card(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "C3")
        for body in (
            f"止めて {A} お願いします",  # 3 語以上
            f"{A} を止めて",  # 別の語で始まる
            f"止めて、{A}",  # 空白で区切っていない
            f"止めては {A}",
        ):
            _write(rig, body)
        rig.step()
        assert _phase(rig) == "C3" and rig.state()["reasons"] == []
        assert _replies(rig) == [] and _stop_issues(rig) == []
        _write(rig, f"  止めて　 {A}\n")  # 前後の空白・全角の空白は許す
        rig.step()
        assert _phase(rig) == "C13"
        assert rig.state()["reasons"] == []  # 全体の停止にはならない


def test_a_global_and_a_card_stop_in_the_same_step_both_apply(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "C3")
        _write(rig, f"止めて {A}")
        _write(rig, "止めて")
        rig.step()
    assert _phase(rig) == "C13"
    assert [item["reason"] for item in rig.state()["reasons"]] == ["HUMAN_PAUSE"]
    assert rig.state()["last_human_answer_at"] is not None
    assert len(_stop_issues(rig)) == 2


def test_a_failed_reply_is_not_retried(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """返しを書けなくても Voyager Research Engine の 1 歩は止めない
    （読んだ印は進むので、同じコメントに返し
    直さない）。"""
    from tests.fixtures.research_runner import FakeGitHub

    rig.step()

    def broken(self: FakeGitHub, number: int, body: str) -> None:
        raise ToolFailure("gh issue comment: 502")

    monkeypatch.setattr(FakeGitHub, "comment", broken)
    _write(rig, "止めて h-unknown")
    notes = rig.step()
    assert any("週の要約の issue に返せない" in note for note in notes)
    monkeypatch.undo()
    rig.step()
    assert _replies(rig) == []


# --- 7. 取り出しの上限の数え（D38 の決定 3） ---


def test_an_ended_card_still_counts_toward_the_mouth_cap(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.world.put_on_main(
        {INTAKE_PATH: b"schema_version: 1\nmax_cards_per_mouth:\n  human: 1\n  ai: 1\n"}
    )
    with _no_launch(monkeypatch):
        _until(rig, "C3")
        _write(rig, f"止めて {A}")
        rig.step()
        rig.world.answer(rig.world.issue_for("HUMAN_CARD_STOP").number, "1")
        rig.step()
    assert _phase(rig) == "C14"
    rig.world.put_on_main({_queue(B): card_bytes(SECOND)})
    for _ in range(3):
        rig.step()
    assert rig.state()["cards"] == [A]  # 人間の口は 1 枚のまま数えるので、B は取り出さない
    # 対照: 人間がその口の上限を 1 つ上げると、次の 1 歩で B を取り出す（止めていたのは上限）。
    rig.world.put_on_main(
        {INTAKE_PATH: b"schema_version: 1\nmax_cards_per_mouth:\n  human: 2\n  ai: 1\n"}
    )
    rig.step()
    assert rig.state()["cards"] == [A, B]


# --- 8. 分析中のカード（D38 第13節） ---


def _analysis_during_the_pause(rig: Rig) -> None:
    """全体の停止の間に版 1 の run が終わり、分析役も再現も起動していない分析中（C7）に置く。"""
    _until(rig, "C4")
    _write(rig, "止めて")
    rig.step()
    rig.wrapper.finish(0, 0, lines=2)
    _until(rig, "C7")
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C7"
    assert "worker" not in card["procs"] and "reproduce" not in card["procs"]


def test_an_analysis_card_is_stopped_and_ended_during_the_global_pause(rig: Rig) -> None:
    _analysis_during_the_pause(rig)
    launched = len(rig.workers.launched)
    _write(rig, f"止めて {A}")
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C13" and card["return_phase"] == "C7"
    assert [item["reason"] for item in card["reasons"]] == ["HUMAN_CARD_STOP"]
    issue = rig.world.issue_for("HUMAN_CARD_STOP")
    assert "C7 分析中" in issue.body and _replies(rig) == []
    rig.world.answer(issue.number, "1")
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C14" and card["outcome"] == "HUMAN_CARD_STOP" and issue.closed
    rig.step()  # 全体の停止の間も、終わりの定型 PR は CI の合格で main に入る
    files = rig.world.files(rig.world.main)
    assert f"research/hypotheses/done/{A}.outcome.yaml" in files
    assert f"research/hypotheses/taken/{A}.yaml" not in files
    assert f"research/loops/{A}/run_v1.yaml" in files  # 実行記録は消えない
    assert len(rig.workers.launched) == launched and len(rig.wrapper.launched) == 1
    assert [item["reason"] for item in rig.state()["reasons"]] == ["HUMAN_PAUSE"]


def test_answer_three_returns_an_analysis_card_to_the_analysis(rig: Rig) -> None:
    _analysis_during_the_pause(rig)
    _write(rig, f"止めて {A}")
    rig.step()
    rig.world.answer(rig.world.issue_for("HUMAN_CARD_STOP").number, "3")
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C7" and card["reasons"] == [] and card["return_phase"] is None


@pytest.mark.parametrize(
    ("mark", "expected"),
    [
        ("worker", "は分析役が実行中。終わってからもう一度書く"),
        ("reproduce", "は再現の途中。終わってからもう一度書く"),
    ],
)
def test_an_analysis_card_is_refused_while_something_runs(
    rig: Rig, mark: str, expected: str
) -> None:
    """実行中の分析役・再現は途中で止めない。受け付けずに理由を返す。"""
    rig.workers.hold.add("analyst_change")
    _until(rig, "C4")
    rig.wrapper.finish(0, 0, lines=2)
    _until(rig, "C7")
    rig.step()
    procs = rig.card(A)["procs"]
    assert "worker" in procs and "reproduce" in procs
    if mark == "worker":  # 再現だけが先に終わった場面
        rig.procs.finish("reproduce", 0)
        rig.step()
        assert "reproduce" not in rig.card(A)["procs"]
    _assert_refused_once(rig, f"止めて {A}", f"{A} {expected}")
    assert _phase(rig) == "C7" and "worker" in rig.card(A)["procs"]
