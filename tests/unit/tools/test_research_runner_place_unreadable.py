"""場所の記録を読めないカードがあるときの Voyager Research Engine（D40 §8.7 の D2 a。
人間の決定 2026-12-13「問い 1
は a 両方」）。

場所の記録（`runs/runner/state/cloud/places/<カード>.json`）を読めないカードは、Mac の枠にも AWS の
台数にも 1 つ使っていると多めに数え、片づけでは消さず、起動もしない。1 枚の読めない記録で 1 歩の段
（片づけ・起動・取り出し）をツールの失敗にせず、ディスクが下限を割っていればディスク不足の止まり
（`DISK_LOW`）が立ち、ほかのカードの起動と取り出しは続く。読める記録の動きは変えない。

データはすべて人工（成績・判定の値を読まない・書かない）。AWS を呼ばない（計算機・保存先の口は
偽物）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.research_runner import CARD_ID, START, FakeIssue, Rig, make_rig
from tests.fixtures.research_store import MemoryS3, memory_store
from tests.unit.tools.test_research_runner_cloud_flow import _aws_world
from tests.unit.tools.test_research_runner_disk import GB, _card, _hex, _runs_of, _save
from tests.unit.tools.test_research_runner_intake_placement import (
    _assembled,
    _auto_yaml,
    _mac_card_for_review,
    _place_yaml,
    _put_card,
    _record,
)
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import runner as runner_module
from tools.ops.research_runner.compute import PlaceStore
from tools.ops.research_runner.runner import Runner, _Context
from tools.ops.research_runner.state import (
    CardState,
    OpenReason,
    StateStore,
    format_time,
    write_json,
)
from tools.ops.research_runner.store import LocalStore, StoreUnavailable, VersionStores
from tools.ops.research_runner.texts import NOTICE_LABEL, PLACE_NOTICE_INTRO, PLACE_NOTICE_TITLE

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

BROKEN = "h-20261125-broken"
EXP_BROKEN = "c_h20261125_broken_usdjpy"
WAITING = "h-20261125-waiting"
EXP_WAITING = "c_h20261125_waiting_usdjpy"


def _break(rig: Rig, card_id: str = BROKEN) -> None:
    """そのカードの場所の記録を、読めない中身にする（人工）。"""
    path = rig.paths.cloud_dir / "places" / f"{card_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{", encoding="utf-8")


def _unread_notes(notes: tuple[str, ...], card_id: str = BROKEN) -> list[str]:
    return [note for note in notes if note.startswith(f"{card_id}: 場所の記録を読めない")]


def _failures(notes: tuple[str, ...]) -> list[str]:
    """段のツールの失敗の知らせ（1 歩の段が場所の記録の読みで落ちたら出る）。"""
    return [note for note in notes if note.startswith("ツールの失敗")]


def _ctx(rig: Rig) -> _Context:
    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    return _Context(
        state=state,
        cards={card_id: store.load_card(card_id) for card_id in state.cards},
        now=rig.clock.now(),
        origin=rig.world.main,
    )


def _waiting_review() -> CardState:
    """関門の前の Mac のカード（記録なし）。審査の予約で起動の順の先頭に立つ（人工）。"""
    return _card(
        WAITING,
        EXP_WAITING,
        1,
        phase="C10",
        review=None,
        gate=False,
        repro=None,
        reservations=["review"],
    )


def _broken(phase: str) -> CardState:
    """場所の記録を読めないカード。C14 は候補でない終わり（読めれば片づけの対象）、C13 は止まって
    待つカード（未解除の理由を 1 つ置く）。"""
    if phase == "C14":
        return _card(BROKEN, EXP_BROKEN, 1)
    stop = OpenReason("RUN_FAILED", None, "試験", format_time(START))
    return _card(BROKEN, EXP_BROKEN, 1, phase=phase, reasons=[stop])


def _disk_world(rig: Rig, phase: str) -> Path:
    """読めない記録のカード 1 枚と、審査を待つ Mac のカード 1 枚。両方に人工の run の詳細を置き、
    読めないカードの run の詳細のパスを返す。"""
    _save(rig, _broken(phase), _waiting_review())
    _runs_of(rig, {(EXP_BROKEN, 1): (_hex("broken"),), (EXP_WAITING, 1): (_hex("waiting"),)})
    _break(rig)
    return rig.world.repo / "runs" / _hex("broken")


# --- 1 歩を通す: 下限割れでディスク不足の止まりが立つ ------------------------------------------


@pytest.mark.parametrize("phase", ["C14", "C13"])
def test_a_step_with_an_unreadable_place_record_raises_disk_low(tmp_path: Path, phase: str) -> None:
    """読めない記録 1 枚 ＋ 空きが下限より下: 片づけ・起動・取り出しのどの段もツールの失敗にならず、
    ディスク不足の止まりが立つ。読めないカードの run の詳細は消えない（読めれば片づけの対象の
    C14 でも）。知らせの行は 1 歩に 1 回。"""
    rig = make_rig(tmp_path)
    broken_runs = _disk_world(rig, phase)
    rig.system.disk = 10 * GB
    notes = rig.step()
    assert _failures(notes) == []
    assert len(_unread_notes(notes)) == 1
    assert rig.world.issue_for("DISK_LOW")
    assert broken_runs.exists()
    assert rig.card(BROKEN)["phase"] == phase


def test_the_disk_low_stop_is_released_by_the_check_with_an_unreadable_record(
    tmp_path: Path,
) -> None:
    """止まりの自動の解除の検査（起動の前の検査と同じ式）も、読めない記録で 1 歩を
    落とさない。"""
    rig = make_rig(tmp_path)
    _disk_world(rig, "C13")
    rig.system.disk = 10 * GB
    rig.step()
    assert rig.world.issue_for("DISK_LOW")
    rig.system.disk = 500 * GB
    notes = rig.step()
    assert "DISK_LOW" not in [item["reason"] for item in rig.state()["reasons"]]
    assert _failures(notes) == []


# --- ほかのカードの起動と取り出しは続く ---------------------------------------------------------


def test_other_cards_still_launch_and_the_unreadable_card_does_not(tmp_path: Path) -> None:
    """読めない記録のカードが起動待ち（C3）にいても、その後ろのカードの審査は起動する。読めない
    カード自身は Mac にも AWS にも起動しない。"""
    rig = make_rig(tmp_path)
    broken = _card(BROKEN, EXP_BROKEN, 1, phase="C3", review=None, gate=False, repro=None)
    _save(rig, broken, _waiting_review())
    _runs_of(rig, {(EXP_WAITING, 1): ()})
    _break(rig)
    notes = rig.step()
    assert "review" in rig.card(WAITING)["procs"]
    assert not rig.wrapper.launched
    assert rig.card(BROKEN)["phase"] in {"C3", "C13"}  # 自分の段では、いまどおりのツールの失敗
    assert _unread_notes(notes)


def test_the_intake_continues_with_an_unreadable_record_under_auto(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`place: auto`（組み立てた Voyager Research Engine を通す）: 読めない記録のカードがあっても
    取り出しは続き、
    振り分けの入力で AWS の進行中にも Mac の使っている枠にも 1 つと数える。"""
    world = _aws_world(tmp_path)
    rig = world.rig
    step = _assembled(world, monkeypatch, _auto_yaml())
    _put_card(rig, BROKEN, "C13", None)
    _break(rig)
    notes = step()
    assert _failures(notes) == []
    assert CARD_ID in rig.state()["cards"]
    record = _record(rig, CARD_ID)
    assert record["inputs"]["aws_cards"] == 1
    assert record["inputs"]["mac_used_slots"] == 1
    assert record["place"] == "aws"


def test_an_unreadable_record_fills_the_last_aws_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AWS の進行中 2 枚（上限 3）＋ 読めない記録 1 枚: 台数に空きが無いと読み、Mac に回す（理由
    `machines`）。"""
    world = _aws_world(tmp_path)
    rig = world.rig
    step = _assembled(world, monkeypatch, _auto_yaml())
    for number in range(2):
        _put_card(rig, f"h-2026110{number + 1}-aws-{number}", "C13", "aws")
    _put_card(rig, BROKEN, "C13", None)
    _break(rig)
    step()
    record = _record(rig, CARD_ID)
    assert (record["place"], record["reason"]) == ("mac", "machines")
    assert record["inputs"]["aws_cards"] == 3


def test_an_unreadable_record_fills_the_last_mac_slot_under_place_mac(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`place: mac`: 審査が Mac の枠 1 つを使い、読めない記録がもう 1 つと数えられて枠が埋まる
    （取り出さない）。読めない記録が無ければ取り出す。"""
    for broken in (True, False):
        world = _aws_world(tmp_path / str(broken))
        rig = world.rig
        step = _assembled(world, monkeypatch, _place_yaml("mac"))
        _mac_card_for_review(rig, "h-20261102-mac-review")
        _put_card(rig, BROKEN, "C13", None)
        if broken:
            _break(rig)
        notes = step()
        assert _failures(notes) == []
        assert "review" in rig.card("h-20261102-mac-review")["procs"]
        assert (CARD_ID in rig.state()["cards"]) is (not broken)


# --- 数え方（読める記録はいまのまま） -----------------------------------------------------------


@pytest.mark.parametrize(
    ("place", "phase", "slots"),
    [
        ("aws", "C13", 0),
        ("mac", "C13", 0),
        (None, "C13", 0),
        ("broken", "C13", 1),
        ("broken", "C3", 1),
        ("broken", "C14", 0),
    ],
)
def test_the_mac_slots_count_an_unreadable_record_once(
    tmp_path: Path, place: str | None, phase: str, slots: int
) -> None:
    """実行されていないカード: 読める記録（AWS・Mac・記録なし）は枠を使わない（いまのまま）。
    読めない記録は終わり（C14）でなければ枠 1 つ。重い処理には数えない（ディスク不足の止まりを
    待たせない）。"""
    rig = make_rig(tmp_path)
    _save(rig, _card(BROKEN, EXP_BROKEN, 1, phase=phase))
    if place == "broken":
        _break(rig)
    elif place is not None:
        PlaceStore(rig.paths.cloud_dir).fix(BROKEN, place, format_time(START))
    assert rig.runner()._used(_ctx(rig)) == (slots, 0)


def test_a_running_unreadable_card_counts_like_a_mac_run(tmp_path: Path) -> None:
    """実行中の run を持つ読めない記録のカードは、Mac の run と同じに数える（枠・重い処理・
    ディスクの残りの見込み）。"""
    rig = make_rig(tmp_path)
    run = {"version": 1, "launched_at": format_time(START), "slots": 2, "disk_estimate": 4 * GB}
    _save(rig, _card(BROKEN, EXP_BROKEN, 1, phase="C4", run=run))
    runner = rig.runner()
    mac_remaining = runner._running_remaining(_ctx(rig), 100 * GB)  # 記録なし = Mac のカード
    assert runner._used(_ctx(rig)) == (2, 1) and mac_remaining > 0
    _break(rig)
    assert runner._used(_ctx(rig)) == (2, 1)
    assert runner._running_remaining(_ctx(rig), 100 * GB) == mac_remaining
    (rig.paths.cloud_dir / "places" / f"{BROKEN}.json").unlink()
    PlaceStore(rig.paths.cloud_dir).fix(BROKEN, "aws", format_time(START))
    assert runner._used(_ctx(rig)) == (0, 0)  # 読める AWS の記録はいまのまま
    assert runner._running_remaining(_ctx(rig), 100 * GB) == 0


def test_an_unreadable_record_is_never_cleaned(tmp_path: Path) -> None:
    """片づけてよい版: 読めない記録のカードは、経路 (1)・(2) とも空（消さない側）。"""
    rig = make_rig(tmp_path)
    card = _card(BROKEN, EXP_BROKEN, 2)
    _save(rig, card)
    runner = rig.runner()
    assert runner._cleanable(_ctx(rig), card, low_disk=False) == [1, 2]
    _break(rig)
    ctx = _ctx(rig)
    assert runner._cleanable(ctx, card, low_disk=False) == []
    assert runner._cleanable(ctx, card, low_disk=True) == []
    assert len(_unread_notes(tuple(ctx.notes))) == 1


def test_the_budget_list_marks_an_unreadable_card(tmp_path: Path) -> None:
    """予算の止まりの問いの「起こせずに待っている AWS のカード」の一覧は、読めない記録のカードも
    AWS の側に数えて載せ、「場所の記録を読めない」と添える（一覧を作るために失敗しない）。"""
    rig = make_rig(tmp_path)
    trigger = _card(WAITING, EXP_WAITING, 1, phase="C3", review=None, gate=False, repro=None)
    broken = _card(BROKEN, EXP_BROKEN, 1, phase="C3", review=None, gate=False, repro=None)
    mac = _card("h-20261125-mac", "c_mac", 1, phase="C3", review=None, gate=False, repro=None)
    _save(rig, trigger, broken, mac)
    PlaceStore(rig.paths.cloud_dir).fix(WAITING, "aws", format_time(START))
    _break(rig)
    ctx = _ctx(rig)
    lines = rig.runner()._budget_waiting(ctx, ctx.cards[WAITING])
    assert lines[1:] == [
        f"- {WAITING}（C3 起動待ち）",
        f"- {BROKEN}（C3 起動待ち・場所の記録を読めない）",
    ]


# --- 人間の答え: 読めない記録のカードに「終える」「実行し直す」を当てない ----------------------


@pytest.mark.parametrize("number", [1, 2], ids=["rerun", "end"])
def test_an_answer_on_an_unreadable_card_does_not_fail_the_step(
    tmp_path: Path, number: int
) -> None:
    """止まったカードの問いに「実行し直す」（1）か「終える」（2）と答えても、場所の記録を読めない
    間は当てずに知らせの行を出す（1 歩は落ちない。issue は開いたまま）。"""
    rig = make_rig(tmp_path)
    issue = rig.github.create_issue(title="[runner] 試験 RUN_FAILED ", body="", label="runner-stop")
    stop = OpenReason("RUN_FAILED", issue, "試験", format_time(START))
    run = {"version": 1, "version_dir": str(rig.paths.version_dir(EXP_BROKEN, 1))}
    _save(rig, _card(BROKEN, EXP_BROKEN, 1, phase="C13", reasons=[stop], run=run))
    _break(rig)
    rig.world.answer(issue, str(number))
    notes = rig.step()
    assert any("答え" in note and "当てない" in note for note in _unread_notes(notes))
    card = rig.card(BROKEN)
    assert card["phase"] == "C13" and card["ending"] is None
    assert [item["reason"] for item in card["reasons"]] == ["RUN_FAILED"]
    assert not rig.world.issues[issue].closed


# --- 残りの読み（DA7）を直接通す --------------------------------------------------------------


def _running_broken(rig: Rig) -> None:
    """起動済みで終わっていない run を持つカード（C4。場所の記録はテストが決める。人工）。"""
    run = {
        "version": 1,
        "version_dir": str(rig.paths.version_dir(EXP_BROKEN, 1)),
        "launched_at": format_time(START),
        "launch_commit": rig.world.main,
        "slots": 1,
    }
    _save(rig, _card(BROKEN, EXP_BROKEN, 1, phase="C4", run=run))


def test_the_ledger_lock_watch_counts_an_unreadable_run_as_alive(tmp_path: Path) -> None:
    """台帳のロックの見張り（`_writer_alive`）: 読めない記録の実行中の run は「書きうる処理が
    生きている」と数える（失敗しない）。読める Mac の記録なら、いまどおり印のプロセスを見る。"""
    rig = make_rig(tmp_path)
    _running_broken(rig)
    runner = rig.runner()
    assert runner._writer_alive(_ctx(rig)) is False  # 記録なし = Mac。印のプロセスは居ない
    _break(rig)
    ctx = _ctx(rig)
    assert runner._writer_alive(ctx) is True
    assert len(_unread_notes(tuple(ctx.notes))) == 1


def test_the_launch_check_applies_the_mac_diff_check_to_an_unreadable_run(tmp_path: Path) -> None:
    """起動の前の検査 4（`_exec_ready`）: 実行中の run を持つ読めない記録のカードは Mac の側に
    数え、`origin/main` に事前登録以外の変更があれば起動しない（止める側）。読める AWS の記録なら
    いまどおり検査を当てない。"""
    rig = make_rig(tmp_path)
    _running_broken(rig)
    rig.world.put_on_main({"docs/changed.md": b"x"})
    runner = rig.runner()
    _break(rig)
    assert runner._exec_ready(_ctx(rig)) is False
    (rig.paths.cloud_dir / "places" / f"{BROKEN}.json").unlink()
    PlaceStore(rig.paths.cloud_dir).fix(BROKEN, "aws", format_time(START))
    assert runner._exec_ready(_ctx(rig)) is True


def test_an_unreachable_error_on_an_unreadable_card_is_a_mac_tool_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S3・EC2 に届かない例外の受け手（`_advance`）: 読めない記録のカードは、いまの Mac のカード
    と同じツールの失敗にする（受け手の中で失敗しない。AWS の 6 時間の待ちにしない）。"""
    rig = make_rig(tmp_path)
    _save(rig, _card(BROKEN, EXP_BROKEN, 1, phase="C3", review=None, gate=False, repro=None))
    _break(rig)
    runner = rig.runner()
    calls: list[str] = []

    def unreachable(self: Runner, ctx: _Context, card: CardState) -> None:
        raise StoreUnavailable("試験: 届かない")

    def tool(self: Runner, ctx: _Context, card: CardState, detail: str) -> None:
        calls.append("tool")

    def cloud(self: Runner, ctx: _Context, card: CardState, detail: str) -> None:
        calls.append("cloud")

    monkeypatch.setattr(Runner, "_cloud_poll_procs", unreachable)
    monkeypatch.setattr(Runner, "_tool_failure", tool)
    monkeypatch.setattr(Runner, "_cloud_unreachable", cloud)
    ctx = _ctx(rig)
    runner._advance(ctx, ctx.cards[BROKEN])
    assert calls == ["tool"]


# --- 確認 9（DA9）: 実行記録の送りが詰まる場面（この PR の前からある動きを事実として固定） ---


@pytest.mark.parametrize(
    ("stuck", "low_disk"),
    [(False, False), (True, False), (True, True)],
    ids=["no-record-waiting", "stuck", "stuck-low-disk"],
)
def test_a_stuck_record_of_an_unreadable_card_holds_mac_launches_but_disk_low_still_rises(
    tmp_path: Path, stuck: bool, low_disk: bool
) -> None:
    """読めない記録のカードの実行記録が送りのキューの先頭にあると、送り（`_exec_flow` →
    `_commit_exec`）は版のディレクトリの保存先を選べずに段のツールの失敗になり続け、台帳の行は
    未コミットのまま残る。その間、起動の前の検査（`_exec_ready`）が偽なので、Mac のカードの
    新しい起動（ここでは審査）も待つ。ディスク不足の止まりは立つ（人間の決定 2026-12-13 の
    確認 9「このまま認め、設計書と PR に正しく書く」。実行記録の順は変えない）。"""
    rig = make_rig(tmp_path)
    # 研究の保存先のある Voyager Research Engine と同じく、
    # 版のディレクトリの保存先を場所の記録で選ぶ（保存先は
    # 偽物。試行台帳は手元のまま）。
    places = PlaceStore(rig.paths.cloud_dir)
    rig.stores = VersionStores(
        local=LocalStore(rig.world.repo),
        remote=memory_store(MemoryS3()),
        is_remote=lambda card_id: places.place_of(card_id) == "aws",
        workcopy_root=tmp_path / "workcopy",
    )
    step = rig.step
    _mac_card_for_review(rig, "h-20261102-mac-review")
    run = {"version": 1, "version_dir": str(rig.paths.version_dir(EXP_BROKEN, 1))}
    requests = [{"version": 1, "purpose": "run"}] if stuck else []
    _put_card(rig, BROKEN, "C13", None, run=run, exec_requests=requests)
    _break(rig)
    if stuck:
        rig.wrapper.append_lines(1)  # 読めないカードの run が書いた、未コミットの人工の台帳の行
    rig.system.disk = 10 * GB if low_disk else rig.system.disk
    notes = step()
    launched = "review" in rig.card("h-20261102-mac-review")["procs"]
    if low_disk:
        assert rig.world.issue_for("DISK_LOW") and not launched
        return
    assert launched is (not stuck)  # 詰まりが無ければ起動する。詰まると起動も待つ
    stuck_notes = [note for note in notes if note.startswith("ツールの失敗") and "読めない" in note]
    assert bool(stuck_notes) is stuck
    if stuck:
        assert rig.state()["exec_queue"][0]["card"] == BROKEN


# --- 確認 4（DA4）: 知らせの issue にも 1 行出す ------------------------------------------------


def _place_issues(rig: Rig) -> list[FakeIssue]:
    return [issue for issue in rig.world.issues.values() if issue.title == PLACE_NOTICE_TITLE]


def _place_lines(rig: Rig) -> list[str]:
    """知らせの issue の行（本文の行とコメント）のうち、カードの行だけ。"""
    found: list[str] = []
    for issue in _place_issues(rig):
        found += [line for line in issue.body.splitlines() if line.startswith("- カード ")]
        found += [comment.body for comment in issue.comments]
    return found


def test_an_unreadable_record_is_noticed_once_in_the_notice_issue(tmp_path: Path) -> None:
    """読めない記録を見つけた 1 歩で、知らせの issue（答えを求めない）に 1 行（カードの名前・
    読めないこと・時刻だけ）。次の 1 歩では書き足さない。1 歩の知らせの行はいまのまま出る。"""
    rig = make_rig(tmp_path)
    _save(rig, _broken("C13"))
    _break(rig)
    notes = rig.step()
    assert _unread_notes(notes)
    (issue,) = _place_issues(rig)
    assert issue.label == NOTICE_LABEL and not issue.closed
    assert issue.body.startswith(PLACE_NOTICE_INTRO)
    at = rig.state()["last_step_at"]
    assert _place_lines(rig) == [f"- カード {BROKEN}・場所の記録を読めない・{at}"]
    rig.step()
    assert len(_place_lines(rig)) == 1 and len(_place_issues(rig)) == 1


def test_a_readable_record_writes_no_notice(tmp_path: Path) -> None:
    """読める記録（AWS・記録なし）のカードでは、知らせの issue を作らない。"""
    rig = make_rig(tmp_path)
    _save(rig, _broken("C13"), _waiting_review())
    PlaceStore(rig.paths.cloud_dir).fix(BROKEN, "aws", format_time(START))
    rig.step()
    assert _place_issues(rig) == []


def test_a_notice_that_cannot_be_written_never_fails_the_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub に届かず知らせの issue に書けない 1 歩は失敗させず、知らせの行を出して次の 1 歩で
    やり直す。読めないカードの扱い（ディスク不足の止まりが立つ）は変えない。"""
    rig = make_rig(tmp_path)
    _disk_world(rig, "C13")
    rig.system.disk = 10 * GB
    original = rig.github.create_issue

    def refuse(*, title: str, body: str, label: str) -> int:
        if title == PLACE_NOTICE_TITLE:
            raise ToolFailure("試験: GitHub に届かない")
        return original(title=title, body=body, label=label)

    monkeypatch.setattr(rig.github, "create_issue", refuse)
    notes = rig.step()
    assert any("知らせの issue に書けない" in note for note in _unread_notes(notes))
    assert rig.world.issue_for("DISK_LOW")
    assert _place_issues(rig) == []
    monkeypatch.setattr(rig.github, "create_issue", original)
    rig.step()
    assert len(_place_lines(rig)) == 1


def test_a_record_that_breaks_again_after_a_fix_is_noticed_again(tmp_path: Path) -> None:
    """読める記録に直ったカードは記録から外れ、また読めなくなったら新しく 1 行書く（開いている
    issue に追記）。"""
    rig = make_rig(tmp_path)
    _save(rig, _broken("C13"))
    _break(rig)
    rig.step()
    record = rig.paths.cloud_dir / "places" / f"{BROKEN}.json"
    record.unlink()
    PlaceStore(rig.paths.cloud_dir).fix(BROKEN, "mac", format_time(START))
    rig.step()
    assert len(_place_lines(rig)) == 1
    _break(rig)
    rig.step()
    assert len(_place_lines(rig)) == 2 and len(_place_issues(rig)) == 1


def _notice_keys(rig: Rig) -> list[str]:
    """知らせの記録（`runs/runner/state/notices/place_unreadable.json`）の書き終えた鍵。"""
    path = rig.paths.notices_dir / "place_unreadable.json"
    if not path.is_file():
        return []
    return list(json.loads(path.read_text(encoding="utf-8")).get("written", []))


def test_a_comment_that_cannot_be_written_is_retried_next_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """題の issue が開いていて追記（コメント）に失敗する 1 歩: 1 歩は落ちず、記録は進まず、次の
    1 歩でやり直して 1 行だけ書く。"""
    rig = make_rig(tmp_path)
    second = _card("h-20261125-broken-2", "c_h20261125_broken_2_usdjpy", 1, phase="C14")
    _save(rig, _broken("C13"))
    _break(rig)
    rig.step()  # 1 枚目で issue を作る
    store = StateStore(rig.paths.state_dir)
    store.save_card(second)
    whole = store.load_global()
    assert whole is not None
    whole.cards = [*whole.cards, second.card_id]
    store.save_global(whole)
    _break(rig, second.card_id)
    original = rig.github.comment

    def refuse(number: int, body: str) -> None:
        raise ToolFailure("試験: GitHub に届かない")

    monkeypatch.setattr(rig.github, "comment", refuse)
    notes = rig.step()
    assert any("知らせの issue に書けない" in note for note in _unread_notes(notes, second.card_id))
    assert _notice_keys(rig) == [BROKEN]
    assert len(_place_lines(rig)) == 1
    monkeypatch.setattr(rig.github, "comment", original)
    rig.step()
    assert sorted(_notice_keys(rig)) == sorted([BROKEN, second.card_id])
    assert len(_place_lines(rig)) == 2 and len(_place_issues(rig)) == 1


def test_each_unreadable_card_gets_its_own_line(tmp_path: Path) -> None:
    """読めないカードが複数ある 1 歩: カードごとに 1 行（同じ issue に）。"""
    rig = make_rig(tmp_path)
    second = _card("h-20261125-broken-2", "c_h20261125_broken_2_usdjpy", 1, phase="C13")
    _save(rig, _broken("C13"), second, _waiting_review())
    _break(rig)
    _break(rig, second.card_id)
    rig.step()
    at = rig.state()["last_step_at"]
    assert sorted(_place_lines(rig)) == sorted(
        [
            f"- カード {BROKEN}・場所の記録を読めない・{at}",
            f"- カード {second.card_id}・場所の記録を読めない・{at}",
        ]
    )
    assert len(_place_issues(rig)) == 1


def test_a_closed_notice_issue_is_replaced_by_a_new_one(tmp_path: Path) -> None:
    """人間が知らせの issue を閉じた後に、新しく読めないカードが出たら、新しい issue を作る。"""
    rig = make_rig(tmp_path)
    second = _card("h-20261125-broken-2", "c_h20261125_broken_2_usdjpy", 1, phase="C13")
    _save(rig, _broken("C13"), second)
    _break(rig)
    rig.step()
    (first,) = _place_issues(rig)
    rig.github.close_issue(first.number)
    _break(rig, second.card_id)
    rig.step()
    issues = _place_issues(rig)
    assert len(issues) == 2
    reopened = [issue for issue in issues if not issue.closed]
    assert len(reopened) == 1 and second.card_id in reopened[0].body


def test_da4p1_decision_1_a_finished_card_with_an_unreadable_record_is_noticed(
    tmp_path: Path,
) -> None:
    """DA4P1 の決定 1（人間の決定 2026-12-14「追加の確認は 1」= すべてのカードを知らせる）を守る
    テスト: 終わったカード（C14）の場所の記録が読めなくても、1 歩の終わりに読み直して知らせる
    （その 1 歩の段でそのカードを読んだかに依らない）。"""
    rig = make_rig(tmp_path)
    _save(rig, _broken("C14"))
    _break(rig)
    rig.step()
    at = rig.state()["last_step_at"]
    assert _place_lines(rig) == [f"- カード {BROKEN}・場所の記録を読めない・{at}"]


def test_a_notice_record_that_cannot_be_saved_fails_the_step_and_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """実装の注（人間に示していない）: 新しく作った知らせの issue を記録に書けない 1 歩
    （`OSError`）は失敗で終わる。同じ 1 歩の段で立てたディスク不足の止まりは、段ごとの保存で
    残る。次の 1 歩の初めに、記録に入らなかった知らせの issue を閉じ、新しく作り直す（開いた
    知らせの issue は 1 つ）。"""
    rig = make_rig(tmp_path)
    _disk_world(rig, "C13")
    rig.system.disk = 10 * GB
    original = write_json  # Voyager Research Engine が使う関数と同じもの

    def refuse(path: Path, data: Any) -> None:
        if Path(path).name == "place_unreadable.json":
            raise OSError("試験: 控えを書けない")
        original(path, data)

    monkeypatch.setattr(runner_module, "write_json", refuse)
    with pytest.raises(OSError):
        rig.step()
    assert [item["reason"] for item in rig.state()["reasons"]] == ["DISK_LOW"]
    assert rig.world.issue_for("DISK_LOW")
    assert len(_place_issues(rig)) == 1 and _notice_keys(rig) == []
    monkeypatch.setattr(runner_module, "write_json", original)
    rig.step()
    assert [item["reason"] for item in rig.state()["reasons"]] == ["DISK_LOW"]
    assert rig.world.issue_for("DISK_LOW")
    open_place = [issue for issue in _place_issues(rig) if not issue.closed]
    assert len(open_place) == 1 and len(_place_issues(rig)) == 2
    assert _notice_keys(rig) == [BROKEN]
