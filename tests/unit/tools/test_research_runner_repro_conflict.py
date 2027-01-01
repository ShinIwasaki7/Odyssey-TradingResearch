"""再現の仕事の版のフォルダの食い違いの止まりへの答え 3「1 回目の再現の結果を採って続ける」
（D37 §5.3.8 の決定 2・4 と確認 2〜6。issue #386 の止まり）を、偽物の AWS の口と保存先の口で試す。
AWS を呼ばない。データは人工のものだけ。

- 答え 3 は再現の仕事の食い違いにだけ出る（計算・審査の仕事の食い違いには出ない。確認 3）。
- 印の無いまま立った止まり（#386 の形）には、1 歩目に印を付けて issue に 1 回だけ書き足す
  （確認 4）。
- 採る前の機械の検査 4 つ（確認 5）。合わなければ当てず、理由を issue に 1 回書く。
- 結果の記録と後片づけ（確認 6）。答え 1・2 の動きは変わらない。
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from tests.fixtures.research_runner import CARD_ID
from tests.unit.tools.test_research_runner_cloud_flow import (
    AwsWorld,
    _aws_card,
    _aws_world,
    _done_bytes,
    _launched_jobs,
    _review_world,
    _to_c4,
)
from tools.ops.research_runner.cloud import JobRecord, JobStore
from tools.ops.research_runner.ports import Comment
from tools.ops.research_runner.reasons import (
    HELD_OUTPUT,
    REPRO_CONFLICT,
    Action,
    options_for,
)
from tools.ops.research_runner.runner import REPRO_SKIP_KEY, _before_repro_mark
from tools.ops.research_runner.state import OpenReason, StateStore

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

FIRST = f"{CARD_ID}-reproduce-v1-a1"
SECOND = f"{CARD_ID}-reproduce-v1-a2"
#: 人間に示した答え 3 の文（D37 §5.3.8 の確認 2）。
ANSWER_THREE = (
    "3. 1 回目の再現の結果を採って続ける"
    "（食い違った物の名前を確かめた後に選ぶ。計算機は起こさない）"
)


def _conflict_stop(tmp_path: Path, *, exit_code: int | None = 0) -> AwsWorld:
    """版 1 の再現の仕事 a1 が版のフォルダの食い違いで終わって止まり、2 回目 a2 は仕事の書式
    だけが置かれた（起こす前。J0）、という #386 の形を作る。"""
    world = _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    world.rig.step()
    assert _launched_jobs(world) == [FIRST]
    world.put(f"jobs/{FIRST}/started.json", b"{}")
    world.put(
        f"jobs/{FIRST}/done.json",
        _done_bytes(FIRST, exit_code, False, ("VERSION_DIR_CONFLICT",)),
    )
    world.machines.gone(FIRST)
    world.rig.step()
    assert world.reasons() == ["VERSION_DIR_CONFLICT"]
    # 2 回目の仕事の書式だけが置かれた（#386 では版 2 の計算中に置かれた。止まりのある間は
    # 計算機を起こさない）。
    jobs = JobStore(world.rig.paths.cloud_dir)
    jobs.save(
        JobRecord(
            job_id=SECOND,
            card_id=CARD_ID,
            kind="reproduce",
            version=1,
            attempt=2,
            state="J0",
            created_at="2026-11-24T01:15:00Z",
            disk_gib=34,
            argv=["experiment", "reproduce"],
        )
    )
    world.put(f"jobs/{SECOND}/job.json", b"{}")
    store = StateStore(world.rig.paths.state_dir)
    card = store.load_card(CARD_ID)
    state_dir = world.rig.paths.proc_dir(CARD_ID, "reproduce", 2)
    state_dir.mkdir(parents=True)
    card.procs["reproduce"] = {
        "attempt": 2,
        "started_at": "2026-11-24T01:15:00Z",
        "slots": 0,
        "state_dir": str(state_dir),
        "pid": None,
        "job_id": SECOND,
    }
    card.reservations = [name for name in card.reservations if name != "reproduce"]
    card.retries["spawn:reproduce"] = 2
    store.save_card(card)
    return world


def _strip_mark(world: AwsWorld) -> None:
    """止まりの印を消す（この直しの前に立った止まり。#386 の形）。"""
    store = StateStore(world.rig.paths.state_dir)
    card = store.load_card(CARD_ID)
    for item in card.reasons:
        item.variant = None
    store.save_card(card)


def _issue_comments(world: AwsWorld) -> list[str]:
    issue = world.rig.world.issue_for("VERSION_DIR_CONFLICT")
    return [comment.body for comment in issue.comments]


def _runner_comments(world: AwsWorld) -> list[str]:
    """Voyager Research Engine が止まりの issue に書いた文（人間の答えの番号を除く）。"""
    return [body for body in _issue_comments(world) if not body.strip().isdigit()]


def _answer(world: AwsWorld, body: str) -> None:
    world.rig.world.answer(world.rig.world.issue_for("VERSION_DIR_CONFLICT").number, body)


# --- 答え 3 を出す止まりの範囲（確認 2・3） ------------------------------------------------


def test_answer_three_is_added_only_to_the_reproduction_variant() -> None:
    plain = options_for("VERSION_DIR_CONFLICT")
    marked = options_for("VERSION_DIR_CONFLICT", variant=REPRO_CONFLICT)
    held = options_for("VERSION_DIR_CONFLICT", variant=HELD_OUTPUT)
    assert marked[:2] == plain and len(plain) == 2  # 1・2 は変えない（推奨は 1 のまま）
    assert marked[2].action is Action.TAKE_FIRST_REPRO
    assert held[2].action is Action.REFLECT_HELD  # エージェントの出力を残した組とは別の組
    assert Action.TAKE_FIRST_REPRO not in {option.action for option in held}
    for other in ("RUN_ARTIFACT_CONFLICT", "REPRO_MISMATCH"):
        actions = {option.action for option in options_for(other, variant=REPRO_CONFLICT)}
        assert Action.TAKE_FIRST_REPRO not in actions


def test_a_reproduction_conflict_asks_with_answer_three(tmp_path: Path) -> None:
    world = _conflict_stop(tmp_path)
    reason = world.rig.card(CARD_ID)["reasons"][0]
    assert reason["variant"] == REPRO_CONFLICT
    body = world.rig.world.issue_for("VERSION_DIR_CONFLICT").body
    assert ANSWER_THREE in body
    world.rig.step()
    assert _runner_comments(world) == []  # 印のある止まりには書き足さない
    assert _launched_jobs(world) == [FIRST]  # 止まりのある間は 2 回目を起こさない


def test_a_run_conflict_does_not_get_answer_three(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    _to_c4(world)
    world.finish(conflicts=("VERSION_DIR_CONFLICT",))
    world.rig.step()
    assert world.reasons() == ["VERSION_DIR_CONFLICT"]
    assert world.rig.card(CARD_ID)["reasons"][0]["variant"] is None
    world.rig.step()
    assert "\n3. " not in world.rig.world.issue_for("VERSION_DIR_CONFLICT").body
    assert _runner_comments(world) == []  # 計算の仕事の止まりには書き足さない


def test_a_review_conflict_does_not_get_answer_three(tmp_path: Path) -> None:
    world, job = _review_world(tmp_path)
    world.put(f"jobs/{job}/done.json", _done_bytes(job, 0, False, ("VERSION_DIR_CONFLICT",)))
    world.machines.gone(job)
    world.rig.step()
    assert "VERSION_DIR_CONFLICT" in world.reasons()
    reason = next(
        item
        for item in world.rig.card(CARD_ID)["reasons"]
        if item["reason"] == "VERSION_DIR_CONFLICT"
    )
    assert reason["variant"] is None
    world.rig.step()
    assert "\n3. " not in world.rig.world.issue_for("VERSION_DIR_CONFLICT").body
    assert _runner_comments(world) == []


# --- 印の無いまま立った止まり（#386 の形。確認 4） -------------------------------------------


def test_an_old_reproduction_stop_is_marked_and_told_once(tmp_path: Path) -> None:
    world = _conflict_stop(tmp_path)
    _strip_mark(world)
    world.rig.step()
    assert world.rig.card(CARD_ID)["reasons"][0]["variant"] == REPRO_CONFLICT
    written = _runner_comments(world)
    assert len(written) == 1
    assert ANSWER_THREE in written[0] and FIRST in written[0]
    assert "1. 止めたまま（推奨）" in written[0]
    world.rig.step()
    world.rig.step()
    assert len(_runner_comments(world)) == 1  # 2 歩目以降に重ねて書かない


def test_an_old_stop_is_marked_only_after_the_issue_was_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """issue に書けなければ印を付けず、次の 1 歩でやり直す。"""
    from tests.fixtures.research_runner import FakeGitHub
    from tools.ops.hypothesis_cards.repo import ToolFailure

    world = _conflict_stop(tmp_path)
    _strip_mark(world)

    def refuse(self: FakeGitHub, number: int, body: str) -> None:
        raise ToolFailure("偽物: 書けない")

    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "comment", refuse)
        world.rig.step()
    assert world.rig.card(CARD_ID)["reasons"][0]["variant"] is None
    world.rig.step()
    assert world.rig.card(CARD_ID)["reasons"][0]["variant"] == REPRO_CONFLICT
    assert len(_runner_comments(world)) == 1


def test_an_old_stop_of_another_job_is_not_marked(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    _to_c4(world)
    world.finish(conflicts=("VERSION_DIR_CONFLICT",))
    world.rig.step()
    _strip_mark(world)
    world.rig.step()
    assert world.rig.card(CARD_ID)["reasons"][0]["variant"] is None
    assert _runner_comments(world) == []


def test_answer_three_written_after_the_mark_is_read(tmp_path: Path) -> None:
    world = _conflict_stop(tmp_path)
    _strip_mark(world)
    world.rig.step()
    _answer(world, "3")
    world.rig.step()
    assert world.rig.card(CARD_ID)["repro"] == "MATCH"
    assert world.reasons() == []


# --- 結果を採る（確認 6） ---------------------------------------------------------------


def test_answer_three_takes_a_matching_first_result(tmp_path: Path) -> None:
    world = _conflict_stop(tmp_path, exit_code=0)
    issue = world.rig.world.issue_for("VERSION_DIR_CONFLICT")
    _answer(world, "3")
    world.rig.step()
    card = world.rig.card(CARD_ID)
    assert card["repro"] == "MATCH"
    assert world.reasons() == [] and card["phase"] == "C7"  # 止まる前の段へ戻る
    assert issue.closed
    assert world.job(SECOND)["state"] == "J5"  # 2 回目は起こさずに終えた
    assert "reproduce" not in card["procs"] and "reproduce" not in card["reservations"]
    assert "repro_wanted" not in card["checks"]
    assert card["retries"]["reproduce_lost"] == 1  # 数えは戻さない
    for _ in range(3):
        world.rig.step()
    assert _launched_jobs(world) == [FIRST]  # 計算機は起こさない
    assert world.rig.card(CARD_ID)["reservations"].count("reproduce") == 0


def test_answer_three_records_a_mismatch_and_stops_as_before(tmp_path: Path) -> None:
    """判定を読めない終了コード 6 は、今のまま不一致（D56 §5.7 の行 6）。"""
    world = _conflict_stop(tmp_path, exit_code=6)
    _answer(world, "3")
    world.rig.step()
    card = world.rig.card(CARD_ID)
    assert card["repro"] == "MISMATCH"
    assert world.reasons() == ["REPRO_MISMATCH"] and card["phase"] == "C13"
    assert card["return_phase"] == "C7"
    assert "終了コード 6" in card["reasons"][0]["detail"]
    assert world.job(SECOND)["state"] == "J5"
    assert "reproduce" not in card["procs"] and "reproduce" not in card["reservations"]
    assert card["retries"]["reproduce_lost"] == 1
    assert _launched_jobs(world) == [FIRST]


def test_answer_three_ends_a_second_job_that_was_not_yet_written(tmp_path: Path) -> None:
    """2 回目の仕事の記録がまだ無く、予約だけが残る形でも、予約を消して結果を採る。"""
    world = _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    world.rig.step()
    world.put(f"jobs/{FIRST}/started.json", b"{}")
    world.put(f"jobs/{FIRST}/done.json", _done_bytes(FIRST, 0, False, ("VERSION_DIR_CONFLICT",)))
    world.machines.gone(FIRST)
    world.rig.step()
    assert "reproduce" in world.rig.card(CARD_ID)["reservations"]
    _answer(world, "3")
    world.rig.step()
    card = world.rig.card(CARD_ID)
    assert card["repro"] == "MATCH" and world.reasons() == []
    assert "reproduce" not in card["reservations"]
    assert _launched_jobs(world) == [FIRST]


# --- 採る前の機械の検査（確認 5） ---------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"status": "failed"}, "正常に終わっていない"),
        ({"timed_out": True}, "時間の上限で消した"),
        (
            {"conflicts": ["RUN_ARTIFACT_CONFLICT", "VERSION_DIR_CONFLICT"]},
            "食い違いの種類が版のフォルダの食い違いだけでない",
        ),
        ({"exit_code": 10}, "元の版のロックの拒否"),  # 偽物の包みのロックの拒否の値は 10
    ],
)
def test_answer_three_is_not_applied_when_a_check_fails(
    tmp_path: Path, change: dict[str, object], said: str
) -> None:
    world = _conflict_stop(tmp_path)
    jobs = JobStore(world.rig.paths.cloud_dir)
    record = jobs.load(FIRST)
    assert record is not None
    jobs.save(replace(record, **change))  # type: ignore[arg-type]
    _answer(world, "3")
    notes = world.rig.step()
    card = world.rig.card(CARD_ID)
    assert world.reasons() == ["VERSION_DIR_CONFLICT"] and card["phase"] == "C13"
    assert card["repro"] is None
    assert world.job(SECOND)["state"] == "J0" and card["procs"]["reproduce"]["job_id"] == SECOND
    written = _runner_comments(world)
    assert len(written) == 1 and said in written[0] and FIRST in written[0]
    assert "当てなかった" in written[0]
    assert any(said in note for note in notes)  # Voyager Research Engine のログにも出す
    for _ in range(2):
        world.rig.step()
    assert len(_runner_comments(world)) == 1  # 同じ答えで重ねて書かない
    assert world.reasons() == ["VERSION_DIR_CONFLICT"]


def test_answer_three_is_not_applied_without_the_first_jobs_record(tmp_path: Path) -> None:
    world = _conflict_stop(tmp_path)
    (world.rig.paths.cloud_dir / "jobs" / f"{FIRST}.json").unlink()
    assert JobStore(world.rig.paths.cloud_dir).load(FIRST) is None
    _answer(world, "3")
    world.rig.step()
    assert world.reasons() == ["VERSION_DIR_CONFLICT"]
    written = _runner_comments(world)
    assert len(written) == 1 and "仕事の記録が無い" in written[0]


def test_answer_three_is_not_applied_when_the_second_job_is_running(tmp_path: Path) -> None:
    """2 回目の仕事の計算機が起こされている（起きない見込みの組）なら、消さずに当てない。"""
    world = _conflict_stop(tmp_path)
    jobs = JobStore(world.rig.paths.cloud_dir)
    record = jobs.load(SECOND)
    assert record is not None
    jobs.save(replace(record, state="J2", launched_at="2026-11-24T01:20:00Z"))
    _answer(world, "3")
    world.rig.step()
    assert world.reasons() == ["VERSION_DIR_CONFLICT"]
    assert world.job(SECOND)["state"] == "J2" and not world.machines.terminated
    written = _runner_comments(world)
    assert len(written) == 1 and "2 回目の再現の仕事の計算機が起こされている" in written[0]


# --- 答え 1・2 は今のまま ---------------------------------------------------------------


def test_answer_one_keeps_the_reproduction_stop(tmp_path: Path) -> None:
    world = _conflict_stop(tmp_path)
    _answer(world, "1")
    for _ in range(2):
        world.rig.step()
    card = world.rig.card(CARD_ID)
    assert world.reasons() == ["VERSION_DIR_CONFLICT"] and card["phase"] == "C13"
    assert card["repro"] is None and world.job(SECOND)["state"] == "J0"
    assert _runner_comments(world) == [] and _launched_jobs(world) == [FIRST]


def test_answer_two_ends_the_card_without_launching_the_second_job(tmp_path: Path) -> None:
    world = _conflict_stop(tmp_path)
    _answer(world, "2")
    for _ in range(3):
        world.rig.step()
    assert world.job(SECOND)["state"] == "J5"
    assert _launched_jobs(world) == [FIRST]
    assert world.rig.card(CARD_ID)["repro"] is None


# --- 人間の決定（2026-12-14、仮置き 1〜11）の後に足したテスト ------------------------------------

#: 当てなかった理由の文の末尾（仮置き 5 の人間の決定）。
NEXT_STEP = "答え 1・2 は今のまま使える。もう一度 3 と書けば確かめ直す"


def _edit_first(world: AwsWorld, **change: object) -> None:
    jobs = JobStore(world.rig.paths.cloud_dir)
    record = jobs.load(FIRST)
    assert record is not None
    jobs.save(replace(record, **change))  # type: ignore[arg-type]


def _edit_second(world: AwsWorld, **change: object) -> None:
    jobs = JobStore(world.rig.paths.cloud_dir)
    record = jobs.load(SECOND)
    assert record is not None
    jobs.save(replace(record, **change))  # type: ignore[arg-type]


def _assert_untouched(world: AwsWorld) -> None:
    """答え 3 を当てていない（止まり・2 回目・印はそのまま）。"""
    card = world.rig.card(CARD_ID)
    assert world.reasons() == ["VERSION_DIR_CONFLICT"] and card["phase"] == "C13"
    assert card["repro"] is None and card["checks"].get("repro_wanted") is True
    assert world.job(SECOND)["state"] == "J0" and card["procs"]["reproduce"]["job_id"] == SECOND


def test_a_refusal_tells_the_next_answers(tmp_path: Path) -> None:
    world = _conflict_stop(tmp_path)
    _edit_first(world, status="failed")
    _answer(world, "3")
    world.rig.step()
    written = _runner_comments(world)
    assert len(written) == 1 and written[0].endswith(NEXT_STEP)


def test_a_missing_exit_code_is_not_taken(tmp_path: Path) -> None:
    """終了の値の無い記録は「確かめられない」ので当てない（仮置き 6 の人間の決定）。"""
    world = _conflict_stop(tmp_path, exit_code=None)  # 終了コードの欠けた `done.json` から読む
    assert world.job(FIRST)["exit_code"] is None
    _answer(world, "3")
    notes = world.rig.step()
    _assert_untouched(world)
    written = _runner_comments(world)
    assert len(written) == 1 and "終了の値が無い" in written[0]
    assert any("終了の値が無い" in note for note in notes)
    assert "REPRO_MISMATCH" not in world.reasons()


@pytest.mark.parametrize(
    "change", [{"card_id": "another-card"}, {"kind": "review"}], ids=["other_card", "other_kind"]
)
def test_a_record_of_another_job_is_not_taken(tmp_path: Path, change: dict[str, object]) -> None:
    world = _conflict_stop(tmp_path)
    _edit_first(world, **change)
    _answer(world, "3")
    world.rig.step()
    _assert_untouched(world)
    written = _runner_comments(world)
    assert len(written) == 1 and "このカードの再現の仕事の記録でない" in written[0]


def test_a_record_without_conflict_kinds_is_not_taken(tmp_path: Path) -> None:
    world = _conflict_stop(tmp_path)
    _edit_first(world, conflicts=[])
    _answer(world, "3")
    world.rig.step()
    _assert_untouched(world)
    written = _runner_comments(world)
    assert len(written) == 1 and "版のフォルダの食い違いだけでない（無い）" in written[0]


def test_writing_three_again_checks_again(tmp_path: Path) -> None:
    """答え 1 つにつき 1 回書く。もう一度 3 と書けば確かめ直し、合わなければもう 1 回書く。
    記録が合うようになっていれば当てる。"""
    world = _conflict_stop(tmp_path)
    _edit_first(world, status="failed")
    _answer(world, "3")
    world.rig.step()
    _answer(world, "3")
    world.rig.step()
    assert len(_runner_comments(world)) == 2
    _assert_untouched(world)
    issue = world.rig.world.issue_for("VERSION_DIR_CONFLICT")
    _edit_first(world, status="ok")
    _answer(world, "3")
    world.rig.step()
    assert sum(not item.body.strip().isdigit() for item in issue.comments) == 2
    assert world.rig.card(CARD_ID)["repro"] == "MATCH" and world.reasons() == []


def test_a_refusal_that_cannot_be_written_is_only_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.fixtures.research_runner import FakeGitHub
    from tools.ops.hypothesis_cards.repo import ToolFailure

    world = _conflict_stop(tmp_path)
    _edit_first(world, timed_out=True)
    _answer(world, "3")

    def refuse(self: FakeGitHub, number: int, body: str) -> None:
        raise ToolFailure("偽物: 書けない")

    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "comment", refuse)
        notes = world.rig.step()
    assert any("時間の上限で消した" in note for note in notes)
    for _ in range(2):
        world.rig.step()
    assert _runner_comments(world) == []  # 書き直さない
    _assert_untouched(world)


def test_taking_the_result_clears_the_lock_wait(tmp_path: Path) -> None:
    world = _conflict_stop(tmp_path)
    store = StateStore(world.rig.paths.state_dir)
    card = store.load_card(CARD_ID)
    card.checks["repro_retry_after"] = "2026-11-24T02:00:00Z"
    store.save_card(card)
    _answer(world, "3")
    world.rig.step()
    assert "repro_retry_after" not in world.rig.card(CARD_ID)["checks"]


@pytest.mark.parametrize("state", ["J3", "J4"])
def test_a_finished_second_job_is_ended_too(tmp_path: Path, state: str) -> None:
    world = _conflict_stop(tmp_path)
    _edit_second(world, state=state)
    _answer(world, "3")
    world.rig.step()
    assert world.job(SECOND)["state"] == "J5"
    assert world.rig.card(CARD_ID)["repro"] == "MATCH"
    assert not world.machines.terminated and _launched_jobs(world) == [FIRST]


def test_another_open_reason_keeps_the_card_stopped(tmp_path: Path) -> None:
    from tools.ops.research_runner.state import OpenReason

    world = _conflict_stop(tmp_path)
    store = StateStore(world.rig.paths.state_dir)
    card = store.load_card(CARD_ID)
    card.reasons.append(OpenReason("TOOL_FAILURE", None, "試験", "2026-11-24T01:20:00Z"))
    store.save_card(card)
    _answer(world, "3")
    world.rig.step()
    card_json = world.rig.card(CARD_ID)
    assert card_json["repro"] == "MATCH"
    assert world.reasons() == ["TOOL_FAILURE"] and card_json["phase"] == "C13"


def test_a_failed_close_changes_nothing_and_the_next_step_takes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.fixtures.research_runner import FakeGitHub
    from tools.ops.hypothesis_cards.repo import ToolFailure

    world = _conflict_stop(tmp_path)
    _answer(world, "3")

    def refuse(self: FakeGitHub, number: int) -> None:
        raise ToolFailure("偽物: 閉じられない")

    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "close_issue", refuse)
        with pytest.raises(ToolFailure):
            world.rig.step()
    _assert_untouched(world)
    world.rig.step()
    card = world.rig.card(CARD_ID)
    assert card["repro"] == "MATCH" and world.reasons() == []
    assert world.job(SECOND)["state"] == "J5"


def test_a_failure_after_the_close_is_recovered_in_the_next_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """issue を閉じた後（不一致の問いを作る所）で 1 歩が止まっても、次の 1 歩で答えを読み直して
    残りを進める（2 回目は終わったまま、止まりは二重にならない）。"""
    from tests.fixtures.research_runner import FakeGitHub
    from tools.ops.hypothesis_cards.repo import ToolFailure

    world = _conflict_stop(tmp_path, exit_code=6)
    issue = world.rig.world.issue_for("VERSION_DIR_CONFLICT")
    _answer(world, "3")

    def refuse(self: FakeGitHub, *, title: str, body: str, label: str) -> int:
        raise ToolFailure("偽物: 作れない")

    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "create_issue", refuse)
        with pytest.raises(ToolFailure):
            world.rig.step()
    assert issue.closed and world.job(SECOND)["state"] == "J5"
    assert world.reasons() == ["VERSION_DIR_CONFLICT"]  # 状態は保存されていない
    world.rig.step()
    card = world.rig.card(CARD_ID)
    assert card["repro"] == "MISMATCH" and world.reasons() == ["REPRO_MISMATCH"]
    assert "reproduce" not in card["procs"] and "reproduce" not in card["reservations"]


def test_a_second_job_in_the_middle_of_launching_is_not_ended(tmp_path: Path) -> None:
    """仮置き 7 の守り: 起こす呼び出しの途中の 2 回目（記録は起こす前のまま）も当てない。"""
    from tools.ops.research_runner.runner import _LAUNCHING

    world = _conflict_stop(tmp_path)
    _edit_second(world, note=_LAUNCHING)
    _answer(world, "3")
    world.rig.step()
    assert world.reasons() == ["VERSION_DIR_CONFLICT"]
    assert world.job(SECOND)["state"] == "J0"
    written = _runner_comments(world)
    assert len(written) == 1 and "2 回目の再現の仕事の計算機が起こされている" in written[0]


def test_a_three_already_read_before_the_mark_is_not_applied(tmp_path: Path) -> None:
    """直しの前の Voyager Research Engine が読み過ぎた「3」（答えの数が 2 の間に書かれた）は、
    印を付けた後も答えとして読まない。"""
    world = _conflict_stop(tmp_path)
    _strip_mark(world)
    _answer(world, "3")
    issue = world.rig.world.issue_for("VERSION_DIR_CONFLICT")
    store = StateStore(world.rig.paths.state_dir)
    card = store.load_card(CARD_ID)
    card.reasons[0].seen_comment = issue.comments[-1].identifier  # 直しの前の 1 歩が読んだ
    store.save_card(card)
    for _ in range(2):
        world.rig.step()
    assert world.rig.card(CARD_ID)["reasons"][0]["variant"] == REPRO_CONFLICT
    _assert_untouched(world)
    assert len(_runner_comments(world)) == 1  # 書き足しだけ（当てなかった理由は無い）


def test_an_unread_three_written_before_the_mark_is_not_applied(tmp_path: Path) -> None:
    """書き足しより前に書かれた「3」は、まだ読まれていなくても答えとして読まない（仮置き 12 の
    人間の決定）。書き足しの後にもう一度「3」と書けば当たる。"""
    world = _conflict_stop(tmp_path)
    _strip_mark(world)
    _answer(world, "3")
    for _ in range(2):
        world.rig.step()
    _assert_untouched(world)
    assert len(_runner_comments(world)) == 1  # 書き足しだけ（当てなかった理由も書かない）
    _answer(world, "3")
    world.rig.step()
    assert world.rig.card(CARD_ID)["repro"] == "MATCH" and world.reasons() == []
    assert "repro_skip_answers" not in world.rig.card(CARD_ID)["checks"]


def test_an_unread_one_written_before_the_mark_is_still_read(tmp_path: Path) -> None:
    """書き足しより前の未読の「1」は今までどおり答えとして読む（止めたまま）。"""
    world = _conflict_stop(tmp_path)
    _strip_mark(world)
    _answer(world, "1")
    world.rig.step()
    reason = world.rig.card(CARD_ID)["reasons"][0]
    assert reason["answer"] == 1 and reason["variant"] == REPRO_CONFLICT
    _assert_untouched(world)


def test_an_unread_two_written_before_the_mark_is_still_read(tmp_path: Path) -> None:
    """書き足しより前の未読の「2」は今までどおり答えとして読む（このカードを終える）。"""
    world = _conflict_stop(tmp_path)
    _strip_mark(world)
    _answer(world, "2")
    for _ in range(3):
        world.rig.step()
    assert world.job(SECOND)["state"] == "J5"
    assert _launched_jobs(world) == [FIRST]
    assert world.rig.card(CARD_ID)["repro"] is None


def test_an_old_stop_without_an_issue_is_not_marked(tmp_path: Path) -> None:
    """問いの issue の番号が無い止まりには、書き足せないので印を付けない。"""
    world = _conflict_stop(tmp_path)
    store = StateStore(world.rig.paths.state_dir)
    card = store.load_card(CARD_ID)
    card.reasons[0].variant = None
    card.reasons[0].issue = None
    store.save_card(card)
    for _ in range(2):
        world.rig.step()
    reason = world.rig.card(CARD_ID)["reasons"][0]
    assert reason["variant"] is None and reason["issue"] is None
    assert world.reasons() == ["VERSION_DIR_CONFLICT"]


def test_a_detail_without_the_job_is_not_taken(tmp_path: Path) -> None:
    """止まりの細部の文から仕事の識別子を取れなければ当てない（記録が無いのと同じ扱い）。"""
    world = _conflict_stop(tmp_path)
    store = StateStore(world.rig.paths.state_dir)
    card = store.load_card(CARD_ID)
    card.reasons[0].detail = "外の仕事 別の形の文"
    store.save_card(card)
    _answer(world, "3")
    world.rig.step()
    _assert_untouched(world)
    written = _runner_comments(world)
    assert len(written) == 1 and "仕事の記録が無い" in written[0]
    assert "外の仕事 別の形の文" in written[0]


@pytest.mark.parametrize(
    ("exit_code", "said"),
    [(6, None), (10, "コマンドの失敗で、採れる結果が無い"), (None, "終了の値が無い")],
)
def test_without_a_lock_exit_code(tmp_path: Path, exit_code: int | None, said: str | None) -> None:
    """包みにロックの拒否の値が無いとき: 6 は不一致と記録し、報告の無いほかの値（10）はコマンドの
    失敗なので当てない（D56 の決定 12）。値の無い記録も当てない。"""
    world = _conflict_stop(tmp_path)
    world.rig.wrapper.locked_code = None  # type: ignore[assignment]
    _edit_first(world, exit_code=exit_code)
    _answer(world, "3")
    world.rig.step()
    if said is None:
        assert world.rig.card(CARD_ID)["repro"] == "MISMATCH"
        assert world.reasons() == ["REPRO_MISMATCH"]
    else:
        _assert_untouched(world)
        assert said in _runner_comments(world)[0]


# --- PR #404 の設計との突き合わせで持ち越したテスト（2026-12-14。コードは変えていない） -----------


def test_an_old_stop_is_not_marked_while_the_comments_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """答え 3 の文を書き足す直前に issue の書き込みの一覧を読めなければ、その 1 歩では書き足さず、
    印も記録も付けず、次の 1 歩でやり直す（D37 §5.3.8 (9) の仮置き 13 の実装の注記 2）。やり直した
    1 歩で、書き足しより前の「3」は記録に入り、答えとして読まない。"""
    from tests.fixtures.research_runner import FakeGitHub
    from tools.ops.hypothesis_cards.repo import ToolFailure

    world = _conflict_stop(tmp_path)
    _strip_mark(world)
    _answer(world, "3")  # 書き足しより前の「3」
    issue = world.rig.world.issue_for("VERSION_DIR_CONFLICT")
    early = issue.comments[-1].identifier
    real = FakeGitHub.comments
    refused: list[int] = []

    def refuse_once(self: FakeGitHub, number: int) -> tuple[Comment, ...]:
        # 止まりの issue の最初の読み（書き足す直前の読み）だけを断る。同じ 1 歩の答えの読みは通す。
        if number == issue.number and not refused:
            refused.append(number)
            raise ToolFailure("偽物: 読めない")
        return real(self, number)

    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "comments", refuse_once)
        notes = world.rig.step()
    assert refused == [issue.number]
    card = world.rig.card(CARD_ID)
    assert card["reasons"][0]["variant"] is None  # 印を付けない
    assert REPRO_SKIP_KEY not in card["checks"]  # 記録も取らない
    assert _runner_comments(world) == []  # 書き足さない
    assert any(f"止まりの issue #{issue.number} を読めない（次の 1 歩）" in n for n in notes)
    _assert_untouched(world)

    world.rig.step()  # 次の 1 歩でやり直す
    card = world.rig.card(CARD_ID)
    assert card["reasons"][0]["variant"] == REPRO_CONFLICT
    assert card["checks"][REPRO_SKIP_KEY] == {"issue": issue.number, "comments": [early]}
    assert len(_runner_comments(world)) == 1
    _assert_untouched(world)  # 書き足しより前の「3」は当てない
    _answer(world, "3")
    world.rig.step()
    assert world.rig.card(CARD_ID)["repro"] == "MATCH" and world.reasons() == []


def test_the_skip_list_left_after_answer_two_skips_no_other_answer(tmp_path: Path) -> None:
    """答え 2（このカードを終える）で終えると、読まない「3」の記録は消えずに残る（消すのは答え 3 を
    当てたときだけ。仮置き 13 の実装の注記 3）。残った記録は issue の番号と書き込みの識別子つき
    なので、その issue の書き足しより前の「3」のほかは読み飛ばさない。"""
    world = _conflict_stop(tmp_path)
    _strip_mark(world)
    _answer(world, "3")  # 書き足しより前の「3」（記録に入る）
    issue = world.rig.world.issue_for("VERSION_DIR_CONFLICT")
    early = issue.comments[-1].identifier
    world.rig.step()  # 印を付けて書き足す
    _answer(world, "2")  # 記録があっても「2」は読む
    for _ in range(3):
        world.rig.step()
    assert world.job(SECOND)["state"] == "J5"
    assert _launched_jobs(world) == [FIRST]
    assert world.rig.card(CARD_ID)["repro"] is None
    card = StateStore(world.rig.paths.state_dir).load_card(CARD_ID)
    assert card.checks[REPRO_SKIP_KEY] == {"issue": issue.number, "comments": [early]}  # 残る

    def skipped(number: int, comment: str, *, issue_number: int, variant: str | None) -> bool:
        item = OpenReason("VERSION_DIR_CONFLICT", issue_number, variant=variant)
        return _before_repro_mark(card, item, comment, number)

    here = issue.number
    assert skipped(3, early, issue_number=here, variant=REPRO_CONFLICT)  # 記録にある「3」だけ
    later = str(int(early) + 1)  # 書き足しの後
    assert not skipped(3, later, issue_number=here, variant=REPRO_CONFLICT)
    assert not skipped(1, early, issue_number=here, variant=REPRO_CONFLICT)
    assert not skipped(2, early, issue_number=here, variant=REPRO_CONFLICT)
    assert not skipped(3, early, issue_number=here + 100, variant=REPRO_CONFLICT)  # 別の issue
    assert not skipped(3, early, issue_number=here, variant=None)  # 印の無い止まり
    assert not skipped(3, early, issue_number=here, variant=HELD_OUTPUT)  # 別の答えの組


@pytest.mark.parametrize(
    "order", [("3", "1"), ("1", "3")], ids=["three_then_one", "one_then_three"]
)
def test_a_three_and_a_one_both_written_before_the_mark(
    tmp_path: Path, order: tuple[str, str]
) -> None:
    """書き足しより前に「3」と「1」の両方が書かれていたとき、「3」は読まず、「1」は今までどおり
    答えとして読む（止めたまま）。書き足しの後の「3」は当たる。"""
    world = _conflict_stop(tmp_path)
    _strip_mark(world)
    for body in order:
        _answer(world, body)
    world.rig.step()
    reason = world.rig.card(CARD_ID)["reasons"][0]
    assert reason["variant"] == REPRO_CONFLICT and reason["answer"] == 1
    _assert_untouched(world)
    assert len(_runner_comments(world)) == 1  # 書き足しだけ（当てなかった理由は書かない）
    _answer(world, "3")
    world.rig.step()
    assert world.rig.card(CARD_ID)["repro"] == "MATCH" and world.reasons() == []
