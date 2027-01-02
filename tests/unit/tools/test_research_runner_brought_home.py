"""手元に持ち帰ったカードと、持ち帰っていないカードの扱い（D71 §3.3 の 6・7、仮決定 139）の
テスト。

過去に AWS で実行したカードと、正本を S3 に切り替えた Mac のカードは、手元に持ち帰った印があれば
手元のカードと同じに読む・片づける。印の無いカードは、Mac の扱いに倒さず、ツールの失敗で知らせる。

カード・run・記録はすべて人工で、成績の数値は扱わない。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.assembled_runner import assembled_from_main
from tests.fixtures.place_records import add_to_place, switch_to_s3
from tests.fixtures.research_runner import Rig, make_rig
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.baseline_state import BaselinePhase, BaselineRecord, BaselineStore
from tools.ops.research_runner.compute import PlaceStore
from tools.ops.research_runner.runner import _Context
from tools.ops.research_runner.state import (
    CardState,
    GlobalState,
    OpenReason,
    StateStore,
    format_time,
)
from tools.ops.research_runner.texts import place_label
from tools.ops.screening_backfill.execute import runner_heavy
from tools.viewer.progress_data import _baseline_slots

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

AWS = "h-20270101-aws-done"
SWITCHED = "h-20270101-mac-switched"
MAC = "h-20270101-mac-plain"
EXP = {AWS: "c_aws_done", SWITCHED: "c_mac_switched", MAC: "c_mac_plain"}
BASELINE = "baseline_breakout_both_h1_gbpjpy_p6_d1_00000000"
AT = "2026-12-20T00:00:00Z"
HOME = "2027-01-02T00:00:00Z"


def _run(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()


# --- 場所の記録 ---------------------------------------------------------------------------


def _places(tmp_path: Path) -> PlaceStore:
    places = PlaceStore(tmp_path / "cloud")
    places.fix(AWS, "aws", AT)
    add_to_place(places, AWS, rule="aws_first")
    switch_to_s3(places, SWITCHED)
    places.fix(MAC, "mac", AT)
    return places


def test_the_mark_keeps_where_the_card_was_computed(tmp_path: Path) -> None:
    places = _places(tmp_path)
    before = {card_id: places.record(card_id) for card_id in (AWS, SWITCHED)}
    for card_id in (AWS, SWITCHED):
        names = [f"runs/experiments/{EXP[card_id]}/v1"]
        assert places.brought_home(card_id) is None
        places.mark_brought_home(card_id, HOME, names)
        home = places.brought_home(card_id)
        assert home is not None and (home.at, home.version_dirs) == (HOME, tuple(names))
        record = places.record(card_id)
        assert record == {
            **(before[card_id] or {}),
            "brought_home": {"at": HOME, "version_dirs": names},
        }
    assert places.place_of(AWS) == "aws" and places.rule_of(AWS) == "aws_first"
    assert places.results_on_s3(SWITCHED)


@pytest.mark.parametrize("card_id", [MAC, "h-20270101-no-record"])
def test_a_card_that_is_not_on_the_store_gets_no_mark(tmp_path: Path, card_id: str) -> None:
    places = _places(tmp_path)
    with pytest.raises(ValueError, match="研究の保存先でない"):
        places.mark_brought_home(card_id, HOME, [])


def test_the_working_place_follows_the_mark(tmp_path: Path) -> None:
    places = _places(tmp_path)
    assert places.working_place(AWS) == "aws" and places.results_away(SWITCHED)
    places.mark_brought_home(AWS, HOME, [])
    places.mark_brought_home(SWITCHED, HOME, [])
    assert places.working_place(AWS) == "mac" and not places.results_away(SWITCHED)
    assert places.place_of(AWS) == "aws" and places.results_on_s3(SWITCHED)
    for card_id in (MAC, "h-20270101-no-record"):
        assert places.working_place(card_id) == "mac" and not places.results_away(card_id)


@pytest.mark.parametrize("value", [None, True, {}, {"at": HOME}, {"at": "x", "version_dirs": []}])
def test_a_broken_mark_is_not_read_as_brought_home(tmp_path: Path, value: Any) -> None:
    places = _places(tmp_path)
    path = places.root / "places" / f"{AWS}.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "brought_home": value}))
    with pytest.raises(ToolFailure, match="brought_home"):
        places.working_place(AWS)


# --- 組み立てた Voyager Research Engine --------------------------------------------------------


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    """3 枚とも候補でない終わり。`shared` は 2 枚が使い、ほかは 1 枚だけが使う run。"""
    made = make_rig(tmp_path)
    places = PlaceStore(made.paths.cloud_dir)
    places.fix(AWS, "aws", AT)
    switch_to_s3(places, SWITCHED)
    store = StateStore(made.paths.state_dir)
    for card_id, experiment in EXP.items():
        store.save_card(
            CardState(
                card_id=card_id,
                mouth="human",
                phase="C14",
                taken_at=AT,
                symbol="USDJPY",
                experiment=experiment,
                version=1,
                repro="MATCH",
                review="NOT_ADVANCE",
                checks={"gate_passed": True},
            )
        )
        folder = made.paths.version_dir(experiment, 1) / "search"
        folder.mkdir(parents=True)
        (folder / "trial_units.parquet").write_text(f"{_run(card_id)}\n{_run('shared')}\n")
        for name in (_run(card_id), _run("shared")):
            (made.world.repo / "runs" / name).mkdir(parents=True, exist_ok=True)
            (made.world.repo / "runs" / name / "manifest.json").write_bytes(b"{}")
    store.save_global(GlobalState(boot_id="boot-1", cards=list(EXP), weekly_last_week="2026-11-16"))
    made.world.record_finished(*EXP)

    def run_ids(version_dir: Path) -> tuple[str, ...]:
        units = version_dir / "search" / "trial_units.parquet"
        return tuple(units.read_text().split()) if units.is_file() else ()

    made.evaluation.run_ids = run_ids  # type: ignore[method-assign]
    return made


def _bring_home(rig: Rig, *card_ids: str) -> None:
    places = PlaceStore(rig.paths.cloud_dir)
    for card_id in card_ids:
        places.mark_brought_home(card_id, HOME, [f"runs/experiments/{EXP[card_id]}/v1"])


def _steps(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> Callable[[], tuple[str, ...]]:
    def step() -> tuple[str, ...]:
        rig.clock.advance(minutes=5)
        runner, _workers = assembled_from_main(rig, monkeypatch)
        return runner.step().notes

    return step


def _keep(rig: Rig, card_id: str) -> None:
    """候補のカード（出力を残す）にする。"""
    store = StateStore(rig.paths.state_dir)
    card = store.load_card(card_id)
    card.review = "ADVANCE"
    store.save_card(card)


def _exists(rig: Rig, seed: str) -> bool:
    return (rig.world.repo / "runs" / _run(seed)).is_dir()


def test_cards_that_are_home_are_tidied_like_the_others(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """持ち帰ったカードは手元のカードと同じに片づく。"""
    _bring_home(rig, AWS, SWITCHED)
    step = _steps(rig, monkeypatch)
    notes = [note for _ in range(5) for note in step()]
    assert not [note for note in notes if "研究の保存先" in note or "ツールの失敗" in note], notes
    for card_id in EXP:
        assert set(rig.card(card_id)["checks"]["deleted_places"]) == {"run:v1", "repro:v1"}
        assert not _exists(rig, card_id)
    assert not _exists(rig, "shared")  # 3 枚とも手放した
    assert all((rig.paths.version_dir(name, 1) / "search").is_dir() for name in EXP.values())
    assert PlaceStore(rig.paths.cloud_dir).place_of(AWS) == "aws"


def test_a_run_used_by_a_kept_card_is_protected_by_its_local_record(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """残すカード（候補）の探索の記録は、持ち帰った手元の物から読む。"""
    _bring_home(rig, AWS, SWITCHED)
    _keep(rig, SWITCHED)
    step = _steps(rig, monkeypatch)
    for _ in range(5):
        step()
    assert _exists(rig, "shared") and _exists(rig, SWITCHED)
    assert not _exists(rig, AWS) and not _exists(rig, MAC)


def test_cards_that_are_not_home_wait(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """持ち帰っていないカードが残っていれば、消さずに知らせる。"""
    _keep(rig, SWITCHED)
    step = _steps(rig, monkeypatch)
    notes = [note for _ in range(3) for note in step()]
    assert any(AWS in note and "研究の保存先の run:v1 を片づけられない" in note for note in notes)
    assert any(MAC in note and "共有を確かめられない" in note for note in notes)
    assert all(_exists(rig, card_id) for card_id in EXP)
    assert "deleted_places" not in rig.card(AWS)["checks"]


def test_a_switched_card_without_its_local_copy_is_kept_not_marked_deleted(rig: Rig) -> None:
    """正本を S3 に切り替え、手元の版のディレクトリが無い終わったカード: 使った run を見つけられない
    ので、run の詳細を消さず、「残した」と記録する（D70 §3.1）。"""
    _bring_home(rig, AWS, SWITCHED)
    shutil.rmtree(rig.paths.version_dir(EXP[SWITCHED], 1))
    for _ in range(4):
        rig.step()
    (kept,) = rig.card(SWITCHED)["checks"]["kept_places"]
    assert (kept["place"], kept["reason"]) == ("run:v1", "NO_SEARCH_RECORD")
    assert _exists(rig, SWITCHED)


def _context(rig: Rig) -> _Context:
    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    cards = {card_id: store.load_card(card_id) for card_id in state.cards}
    return _Context(state, cards, rig.clock.now(), rig.world.main)


@pytest.mark.parametrize(
    ("broken", "shown"),
    [
        (False, "共有を確かめられない（持ち帰っていないカードがある）"),
        (True, "共有を確かめられない（場所の記録を読めない）"),
    ],
)
def test_the_disk_list_says_when_sharing_cannot_be_checked(
    rig: Rig, broken: bool, shown: str
) -> None:
    """ディスク不足の止まりの一覧は、持ち帰っていないカード・場所の記録を読めないカードがあっても
    失敗せず、run の詳細を「どの版の探索の記録にも無い」とは書かない（D40 §4.4）。"""
    _bring_home(rig, AWS)
    if broken:
        _bring_home(rig, SWITCHED)
        (rig.paths.cloud_dir / "places" / f"{SWITCHED}.json").write_text("{", encoding="utf-8")
    shutil.rmtree(rig.paths.version_dir(EXP[SWITCHED], 1))
    runner = rig.runner()
    ctx = _context(rig)
    lines = runner._disk_candidates(ctx, free=1, need=2)
    (written,) = (rig.paths.runner_dir / "disk").glob("*.json")
    data = json.loads(written.read_text(encoding="utf-8"))
    assert data["unreadable_records"] == [f"runs/experiments/{EXP[SWITCHED]}/v1"]
    states = {item["name"]: item["state"] for item in data["entries"] if item["category"] == "ii"}
    assert states[f"runs/{_run(SWITCHED)}"] == shown
    assert any("共有を確かめられない" in line for line in lines)
    assert runner._protected_ids(ctx, set()) is None  # 残す run を決められない: 消さない


# --- 持ち帰っていない、進行中の AWS のカード ------------------------------------------------------


def _unfinished(rig: Rig, phase: str, **fields: Any) -> None:
    store = StateStore(rig.paths.state_dir)
    card = store.load_card(AWS)
    card.phase, card.review, card.repro, card.checks = phase, None, None, {}
    for name, value in fields.items():
        setattr(card, name, value)
    store.save_card(card)
    rig.evaluation.declaration = False


def _job(rig: Rig, name: str, code: int | None = None) -> dict[str, Any]:
    """AWS の計算機で実行していた処理の印（古い状態の形）。"""
    folder = rig.paths.proc_dir(AWS, name, 1)
    folder.mkdir(parents=True)
    if code is not None:
        (folder / "exit_code.txt").write_text(f"{code}\n", encoding="utf-8")
    return {"attempt": 1, "started_at": AT, "slots": 0, "state_dir": str(folder), "job_id": "j-1"}


_ACTIVE: dict[str, Callable[[Rig], None]] = {
    "起動待ち": lambda rig: _unfinished(rig, "C3", trial_counts={"1": 1}),
    "実行中": lambda rig: _unfinished(
        rig, "C4", run={"version": 1, "version_dir": "x", "launched_at": AT, "job_id": "j-1"}
    ),
    "審査の予約": lambda rig: _unfinished(rig, "C10", reservations=["review"]),
    "最終検証の予約": lambda rig: _unfinished(rig, "C12", reservations=["final"]),
    "再現の予約": lambda rig: _unfinished(rig, "C7", reservations=["reproduce"]),
    "関門の前": lambda rig: _unfinished(rig, "C9", repro="MATCH"),
    "終わった再現の印": lambda rig: _unfinished(
        rig, "C7", procs={"reproduce": _job(rig, "reproduce", 6)}
    ),
}


@pytest.mark.parametrize("name", _ACTIVE)
def test_an_active_card_that_is_not_home_is_a_tool_failure(rig: Rig, name: str) -> None:
    """Mac の扱いに倒さない: 手元で何も起動せず、終わりも読まず、ツールの失敗（1 回やり直し、
    2 回目で止めて問う）にする。ほかのカードの片づけは続く。"""
    _bring_home(rig, SWITCHED)
    _ACTIVE[name](rig)
    notes = rig.step()
    assert any(AWS in note and "手元に持ち帰っていない" in note for note in notes), notes
    for _ in range(2):
        rig.step()
    card = rig.card(AWS)
    assert "TOOL_FAILURE" in [item["reason"] for item in card["reasons"]]
    assert card["repro"] in {None, "MATCH"} and not rig.procs.spawned and not rig.wrapper.launched
    assert not rig.gate.calls
    assert rig.state()["reasons"] == []  # 全体は止めない
    assert set(rig.card(MAC)["checks"]["deleted_places"]) >= {"repro:v1"}


def test_a_card_that_is_not_home_can_be_ended_but_not_run_again(rig: Rig) -> None:
    _unfinished(
        rig,
        "C13",
        return_phase="C3",
        run={"version": 1, "version_dir": "x", "launched_at": AT, "job_id": "j-1"},
        procs={"reproduce": _job(rig, "reproduce", 6)},
    )
    store = StateStore(rig.paths.state_dir)
    card = store.load_card(AWS)
    issue = rig.github.create_issue(title="試験の止まり", body="", label="runner-stop")
    card.reasons = [OpenReason("RUN_FAILED", issue, "試験", AT)]
    store.save_card(card)
    rig.world.answer(issue, "1")  # 同じ版の再実行
    notes = rig.step()
    assert any("答え（同じ版の再実行）を当てない" in note for note in notes)
    assert rig.card(AWS)["phase"] == "C13"
    rig.world.answer(issue, "2")  # このカードを終える
    rig.step()
    ended = rig.card(AWS)
    assert ended["phase"] == "C14" and ended["repro"] is None and not ended["reasons"]


def test_a_mark_left_by_an_aws_job_is_read_as_gone_once_the_card_is_home(rig: Rig) -> None:
    """持ち帰ったカードに AWS の処理の印が残っていても、終わった（消えた）処理として、手元で
    やり直す。"""
    _bring_home(rig, AWS, SWITCHED)
    _unfinished(rig, "C7", procs={"reproduce": _job(rig, "reproduce")})
    rig.workers.hold.add("analyst_change")
    runner = rig.runner()
    ctx = _context(rig)
    assert not runner._proc_alive(ctx, ctx.cards[AWS].procs["reproduce"])
    assert not runner._writer_alive(ctx)
    runner._advance(ctx, ctx.cards[AWS])
    card = ctx.cards[AWS]
    assert "reproduce" not in card.procs and card.reservations == ["reproduce"]
    assert card.repro is None and not card.reasons


# --- ほかの読み手 -----------------------------------------------------------------------------


def test_the_ledger_check_reads_the_local_tree(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """台帳の検査には、メインの worktree の `runs/` を全部渡す（D71 §3.4）。"""
    seen: list[Path] = []

    def check(root: Path, out: Path) -> int:
        seen.append(out)
        return 1

    monkeypatch.setattr(rig.evaluation, "ledger_check", check)
    runner = rig.runner()
    ctx = _context(rig)
    assert runner._commit_exec(ctx, ctx.cards[MAC], {"version": 1, "purpose": "ledger"}) is None
    assert seen == [rig.world.repo]


def test_a_question_shows_where_the_card_was_computed(rig: Rig) -> None:
    """問いの issue の場所は、進行状況の画面・`status` と同じに、実行した場所（D71 の仮決定 7）。"""
    runner = rig.runner()
    before = {card_id: runner._place_label(card_id) for card_id in EXP}
    _bring_home(rig, AWS, SWITCHED)
    assert {card_id: runner._place_label(card_id) for card_id in EXP} == before
    assert before[AWS] == place_label("aws") != before[SWITCHED] == place_label("mac")


# --- 比較の基準 ---------------------------------------------------------------------------


def _baseline(rig: Rig, stage: BaselinePhase, **fields: Any) -> BaselineRecord:
    PlaceStore(rig.paths.cloud_dir).fix(BASELINE, "aws", AT)
    record = BaselineRecord(
        BASELINE, {"symbol": "GBPJPY"}, phase=stage.name, attempts=2, place="aws"
    )
    BaselineStore(rig.paths.state_dir / "baselines").save(record)
    card = CardState(BASELINE, "baseline", experiment=BASELINE, version=1, **fields)
    StateStore(rig.paths.state_dir).save_card(card)
    return record


@pytest.mark.parametrize("home", [True, False])
def test_a_baseline_that_is_home_is_built_again_on_the_mac(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, home: bool
) -> None:
    """やり直しの試みの場所は Mac になる。場所の記録の「実行した場所」は変えない。"""
    record = _baseline(rig, BaselinePhase.B3, phase="C14", run={"version": 1, "job_id": "j"})
    places = PlaceStore(rig.paths.cloud_dir)
    if home:
        places.mark_brought_home(BASELINE, HOME, [])
    runner = rig.runner()
    monkeypatch.setattr(runner, "_advance", lambda ctx, card: None)
    ctx = _Context(GlobalState(), {}, rig.clock.now(), rig.world.main)
    runner._baseline_retry(ctx, record)
    assert (record.phase, record.attempts) == ("B1", 3)
    assert record.place == ("mac" if home else "aws")
    assert runner._place(ctx, ctx.cards[BASELINE]) == record.place
    assert places.place_of(BASELINE) == "aws"


@pytest.mark.parametrize(("home", "slots"), [(False, 0), (True, 1)])
def test_the_screen_and_the_backfill_count_it_on_the_mac(rig: Rig, home: bool, slots: int) -> None:
    """持ち帰った基準のやり直しは、Mac の枠を使うと数える。"""
    run = {"version": 1, "launched_at": format_time(rig.clock.now()), "slots": 1}
    _baseline(rig, BaselinePhase.B1, phase="C4", run=run)
    places = PlaceStore(rig.paths.cloud_dir)
    if home:
        places.mark_brought_home(BASELINE, HOME, [])
    states = StateStore(rig.paths.state_dir)
    states.save_global(GlobalState(reasons=[OpenReason(reason="HUMAN_PAUSE")]))
    assert _baseline_slots(states, places) == slots
    assert runner_heavy(rig.paths.state_dir) is home
