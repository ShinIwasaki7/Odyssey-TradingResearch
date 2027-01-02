"""終わったカード（棄却などで終わりの段に入ったカード）に残った、元の実験の再現の終わりの拾い方
（D40 §0.5.12・§8.7 の PR4-27、D56 §5.7）のテスト。

カード・run・記録はすべて人工で、成績の数値は扱わない。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.research_runner import Rig, make_rig, origin_outcome
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.repro import OUTCOME_FILE
from tools.ops.research_runner.runner import _Context
from tools.ops.research_runner.state import CardState, GlobalState, StateStore, format_time
from tools.ops.research_runner.texts import REPRO_NOTICE_TITLE

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

#: テストの中だけのカードと実験の名前（人工）。
MAC = "h-20261212-finished-repro"
EXP = "c_h20261212_finished_repro_usdjpy"


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return make_rig(tmp_path / "world")


def _save(rig: Rig, **fields: Any) -> None:
    """棄却で終わったカード（C14）1 枚の状態と、版 1 の記録を置く。"""
    card = CardState(
        card_id=MAC,
        mouth="human",
        phase="C14",
        taken_at=format_time(rig.clock.now()),
        symbol="USDJPY",
        experiment=EXP,
        version=1,
        outcome="GATE_FAILED",
        **fields,
    )
    rig.world.record_finished(MAC)
    store = StateStore(rig.paths.state_dir)
    store.save_card(card)
    store.save_global(GlobalState(boot_id="boot-1", cards=[MAC], weekly_last_week="2026-11-16"))
    folder = rig.paths.version_dir(EXP, 1)
    (folder / "search").mkdir(parents=True)
    (folder / "report.md").write_bytes(b"report")
    (folder / "search" / "ledger_execution.json").write_bytes(b"binding")
    (folder / OUTCOME_FILE).write_bytes(origin_outcome(rig.world.main))


def _finished_with_reproduction(rig: Rig) -> None:
    """再現の予約が残り、カードが終わった後に再現が起動した形。"""
    _save(rig, reservations=["reproduce"], checks={"repro_wanted": True})
    rig.step()
    card = rig.card(MAC)
    assert "reproduce" in card["procs"] and not card["reservations"]  # 終わった後に起動した


def test_a_finished_cards_reproduction_end_is_picked_up(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """人間の決定 E1 a（D40 §8.7 の PR4-27）: 終わったカードの再現の終わり（一致）を拾い、
    「実行中」の印を消す。段・判定は変えない。"""
    _finished_with_reproduction(rig)
    prs = len(rig.world.routine())
    issues = len(rig.world.issues)
    rig.procs.finish("reproduce", 0)
    notes = rig.step()
    assert any("終わったカードの再現の終わりを拾った（一致）" in note for note in notes)
    card = rig.card(MAC)
    assert "reproduce" not in card["procs"] and "reproduce" not in card["reservations"]
    assert card["repro"] == "MATCH"
    assert card["phase"] == "C14" and card["outcome"] == "GATE_FAILED"
    assert not card["reasons"]
    assert len(rig.world.routine()) == prs  # 記録の PR（台帳）を作らない
    assert len(rig.world.issues) == issues  # 問いも知らせも作らない
    rig.step()
    assert rig.card(MAC)["phase"] == "C14"


def test_a_finished_cards_reproduction_refused_by_the_lock_is_relaunched(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """終わったカードの再現がロックの拒否で終わった: 進行中のカードと同じく、不一致に数えず予約に
    戻して待つ。"""
    _finished_with_reproduction(rig)
    first = rig.procs.by_kind("reproduce")
    rig.procs.finish("reproduce", rig.wrapper.locked_code)
    rig.step()
    card = rig.card(MAC)
    assert "reproduce" not in card["procs"] and "reproduce" in card["reservations"]
    assert card["checks"]["repro_retry_after"]
    assert card["repro"] is None
    assert card["phase"] == "C14" and not card["reasons"]
    assert rig.procs.by_kind("reproduce") is first  # 15 分は待つ
    rig.step(20)  # 待ちが過ぎた: 実際に起動し直す
    again = rig.procs.by_kind("reproduce")
    assert again is not first
    card = rig.card(MAC)
    assert "reproduce" in card["procs"] and "reproduce" not in card["reservations"]
    assert "repro_retry_after" not in card["checks"]
    assert card["phase"] == "C14"
    rig.procs.finish("reproduce", 0)
    rig.step()
    rig.step()
    assert rig.card(MAC)["repro"] == "MATCH"


def _repro_notices(rig: Rig) -> list[Any]:
    return [issue for issue in rig.world.issues.values() if issue.title == REPRO_NOTICE_TITLE]


def _fail(rig: Rig, vanish: bool) -> None:
    if vanish:
        rig.procs.alive_pids.discard(int(rig.procs.by_kind("reproduce")["pid"]))
    else:
        rig.procs.finish("reproduce", 6)


@pytest.mark.parametrize("vanish", [False, True])
def test_a_finished_cards_failed_reproduction_is_noticed_without_moving_the_card(
    rig: Rig, vanish: bool
) -> None:
    """人間の決定（D40 §0.5.12）「問い 2 は 1」「仮置き 1 は a」「仮置き 2 は a」: 終わったカードの
    再現が不一致の終了コードで終わったら「不一致」と記録し、終了コードを書かずに消えたら記録しない
    （未記録のまま）。どちらも印を消し、知らせの issue に 1 行書き、1 歩の知らせの行も出す。段・
    判定・台帳は動かさず、問わず、やり直さない。"""
    _finished_with_reproduction(rig)
    _fail(rig, vanish)
    prs = len(rig.world.routine())
    spawned = len(rig.procs.spawned)
    notes = rig.step()
    reason = "終了コードを書かずに消えた" if vanish else "終了コード 6"
    recorded = "記録しなかった（未記録のまま）" if vanish else "「不一致」と記録した"
    lines = [note for note in notes if "終わったカードの再現が失敗で終わった" in note]
    assert len(lines) == 1 and reason in lines[0] and recorded in lines[0]
    card = rig.card(MAC)
    assert "reproduce" not in card["procs"] and "reproduce" not in card["reservations"]
    assert card["repro"] == (None if vanish else "MISMATCH")
    assert card["phase"] == "C14" and card["outcome"] == "GATE_FAILED"
    assert not card["reasons"] and card["return_phase"] is None
    assert len(rig.world.routine()) == prs  # 記録の PR（台帳）を作らない
    (issue,) = _repro_notices(rig)
    assert issue.label == "runner-notice" and not issue.closed
    what = "途中で消えた（未記録のまま）" if vanish else "結果が一致しない（「不一致」と記録）"
    at = format_time(rig.clock.now())
    assert issue.body.endswith(f"\n\n- カード {MAC}・{what}・{at}\n")
    assert "終了コード" not in issue.body.split("\n\n")[-1]  # 行に終了コードの値を書かない
    assert [item.title for item in rig.world.open_issues()] == [REPRO_NOTICE_TITLE]
    notes = rig.step()
    assert not any("終わったカードの再現が失敗で終わった" in note for note in notes)  # 1 回だけ
    assert len(rig.procs.spawned) == spawned  # やり直さない
    assert len(_repro_notices(rig)) == 1 and not issue.comments  # 二度書かない
    card = rig.card(MAC)
    assert card["phase"] == "C14" and card["repro"] == (None if vanish else "MISMATCH")


def test_the_failure_notice_appends_while_open_and_opens_a_new_issue_after_closing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """知らせの issue は、開いていれば追記し、人間が閉じた後に
    新しく起きたら新しい issue を作る（`_notice_once`）。"""
    _finished_with_reproduction(rig)
    _fail(rig, False)
    rig.step()
    (first,) = _repro_notices(rig)
    # 同じカードの次の再現（起動し直しの回が違う別の出来事）を、開いている issue に追記する。
    store = StateStore(rig.paths.state_dir)
    card = store.load_card(MAC)
    card.repro = None
    card.reservations.append("reproduce")
    store.save_card(card)
    rig.step()
    _fail(rig, True)
    rig.step()
    assert len(_repro_notices(rig)) == 1
    assert [comment.body for comment in first.comments] == [
        f"- カード {MAC}・途中で消えた（未記録のまま）・{format_time(rig.clock.now())}"
    ]
    first.closed = True
    card = store.load_card(MAC)
    card.reservations.append("reproduce")
    store.save_card(card)
    rig.step()
    _fail(rig, False)
    rig.step()
    issues = _repro_notices(rig)
    assert len(issues) == 2 and not issues[1].closed and len(first.comments) == 1


def test_the_failure_is_picked_up_again_when_the_notice_cannot_be_written(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """知らせの issue に書けない 1 歩は、カードを変えずに（印を残して）次の 1 歩でやり直す。
    書いた後に状態を保存する前に止まっても、同じ出来事を二度書かない（記録の鍵）。"""
    _finished_with_reproduction(rig)
    _fail(rig, False)

    original = rig.github.create_issue

    def refuse(**_: Any) -> int:
        raise ToolFailure("gh issue create: 502")

    monkeypatch.setattr(rig.github, "create_issue", refuse)
    notes = rig.step()
    assert any("知らせの issue に書けない（次の 1 歩でやり直す）" in note for note in notes)
    card = rig.card(MAC)
    assert "reproduce" in card["procs"] and card["repro"] is None
    monkeypatch.setattr(rig.github, "create_issue", original)
    state_path = rig.paths.state_dir / "cards" / f"{MAC}.json"
    before = state_path.read_bytes()
    rig.step()
    (issue,) = _repro_notices(rig)
    assert rig.card(MAC)["repro"] == "MISMATCH"
    # 書いた後・状態を保存する前に止まった形: 記録には鍵があり、カードは前のまま（印が残る）。
    state_path.write_bytes(before)
    rig.step()
    assert len(_repro_notices(rig)) == 1 and not issue.comments
    card = rig.card(MAC)
    assert "reproduce" not in card["procs"] and card["repro"] == "MISMATCH"


def test_a_contract_that_cannot_be_read_leaves_the_finished_cards_mark(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """包みの約束（ロックの拒否の終了コード）を読めない: 終わったカードの印を残して知らせの行だけ
    出し、次の 1 歩で読み直す（`_poll_finished_repro` の `ToolFailure` の枝）。"""
    _finished_with_reproduction(rig)
    rig.procs.finish("reproduce", 0)
    runner = rig.runner()
    store = StateStore(rig.paths.state_dir)
    card = store.load_card(MAC)
    ctx = _Context(
        state=store.load_global() or GlobalState(),
        cards={MAC: card},
        now=rig.clock.now(),
        origin="",
    )

    original = rig.wrapper.contract

    def unreadable() -> Any:
        raise ToolFailure("包みの約束を読めない（試験）")

    monkeypatch.setattr(rig.wrapper, "contract", unreadable)
    runner._poll_finished_repro(ctx)
    assert ctx.notes == [
        f"{MAC}: 終わったカードの再現の終わりを読めない: 包みの約束を読めない（試験）"
    ]
    assert "reproduce" in card.procs and card.repro is None
    assert not _repro_notices(rig)
    monkeypatch.setattr(rig.wrapper, "contract", original)
    rig.step()
    assert rig.card(MAC)["repro"] == "MATCH"


def test_an_outside_job_of_a_finished_card_is_not_read(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """過去に AWS の計算機で実行していた再現の印（`job_id`）は、終わったカードでも読まない。
    終了コードがあっても印は残り、記録も変えない。"""
    state_dir = rig.world.repo.parent / "outside-job"
    state_dir.mkdir()
    (state_dir / "exit_code.txt").write_text("6\n", encoding="utf-8")
    proc = {
        "attempt": 1,
        "started_at": "2026-12-12T00:00:00Z",
        "slots": 0,
        "state_dir": str(state_dir),
        "pid": None,
        "job_id": "job-outside-1",
    }
    _save(rig, procs={"reproduce": proc})
    notes = rig.step()
    assert not any("終わったカードの再現" in note for note in notes)
    saved = rig.card(MAC)
    assert saved["procs"]["reproduce"]["job_id"] == "job-outside-1"
    assert saved["repro"] is None and saved["phase"] == "C14"


def test_a_finished_card_with_an_open_ending_pr_is_read_as_a_finished_card(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """終わりの PR が開いている終わったカードは 1 歩のカードの段を通るが、再現の終わりは終わった
    カードと同じに読む（D56 §5.7 の「終わった・Mac」の列。D40 の E1N3 を改めた）: 不一致と記録し、
    止めて問わず、段を動かさず、知らせる。"""
    _finished_with_reproduction(rig)
    branch = f"runner/done-{MAC}"
    rig.world.branches[branch] = rig.world.derive(rig.world.main, {"done.txt": b"done"})
    number = rig.world.open_pr(branch, f"[runner] {branch}", "本文")
    store = StateStore(rig.paths.state_dir)
    card = store.load_card(MAC)
    card.pr = {"kind": "done", "version": 1, "number": number}
    store.save_card(card)
    rig.procs.finish("reproduce", 6)
    notes = rig.step()
    assert not any("終わったカードの再現の終わりを拾った" in note for note in notes)
    card = store.load_card(MAC)
    assert "reproduce" not in card.procs
    assert card.repro == "MISMATCH"
    assert card.phase == "C14" and not card.reasons and len(_repro_notices(rig)) == 1
