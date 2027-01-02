"""進行状況の画面と 5 分ごとの処理（D41 §3、実装 PR 1）のテスト。

Voyager Research Engine の状態はすべて人工のもの（tmp_path に書く）。
本物の `runs/` は開かない（D41 §8）。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from tools.ops.research_runner.baseline_state import (
    BASELINE_MOUTH,
    BaselineRecord,
    BaselineStore,
)
from tools.ops.research_runner.compute import PlaceStore
from tools.ops.research_runner.runner import Paths as RunnerPaths
from tools.ops.research_runner.runner import Ports, Runner, _Context
from tools.ops.research_runner.state import (
    CardState,
    GlobalState,
    OpenReason,
    StateStore,
    format_time,
)
from tools.viewer import progress_page
from tools.viewer.progress_data import (
    STALE_AFTER,
    FingerprintError,
    Paths,
    Seen,
    SeenBook,
    collect,
    fingerprint_local,
    load_seen,
    save_seen,
    update_seen,
)
from tools.viewer.progress_page import Git, launchd_path, plist_text, render, tick

NOW = datetime(2026, 12, 13, 1, 25, tzinfo=UTC)


# --- 人工の材料 -------------------------------------------------------------------


def _git(head: str = "a" * 40, origin: str = "git@github.com:owner/repo.git") -> Git:
    def run(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if command[-2:] == ["rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(list(command), 0, head + "\n", "")
        return subprocess.CompletedProcess(list(command), 0, origin + "\n", "")

    return Git(run)


def _broken_git() -> Git:
    def run(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(command), 128, "", "not a repository")

    return Git(run)


def _write_state(
    repo: Path,
    cards: Sequence[CardState],
    *,
    reasons: Sequence[OpenReason] = (),
    places: dict[str, str] | None = None,
    step_at: datetime = NOW,
) -> StateStore:
    store = StateStore(repo / "runs" / "runner" / "state")
    store.save_global(GlobalState(cards=[card.card_id for card in cards], reasons=list(reasons)))
    for card in cards:
        store.save_card(card)
    for card_id, place in (places or {}).items():
        PlaceStore(store.root / "cloud").fix(card_id, place, format_time(NOW))
    stamp = step_at.timestamp()
    os.utime(store.global_path, (stamp, stamp))
    return store


def _card(card_id: str, phase: str, **fields: object) -> CardState:
    mouth = "human" if card_id.startswith("h-") else "ai"
    card = CardState(card_id=card_id, mouth=mouth, phase=phase, symbol="USDJPY", version=1)
    for key, value in fields.items():
        setattr(card, key, value)
    return card


def _write_place(store: StateStore, card_id: str, place: str) -> None:
    """場所の記録を書く（`broken` は読めない中身）。"""
    places = PlaceStore(store.root / "cloud")
    if place != "broken":
        places.fix(card_id, place, format_time(NOW))
        return
    path = places.root / "places" / f"{card_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{", encoding="utf-8")


#: 比較の基準（D45）の実験の識別子（人工）。
BASELINE = "baseline_breakout_both_h1_usdjpy_p6_d1_0123abcd"


def _write_baseline(
    store: StateStore, phase: str, *, record: str = "B1", place: str = "mac", **fields: object
) -> None:
    """比較の基準の記録（表 2-B の行 `record`）と、その試みの状態・場所の記録を書く。"""
    store.save_card(_card(BASELINE, phase, mouth=BASELINE_MOUTH, **fields))
    _write_place(store, BASELINE, place)
    BaselineStore(store.root / "baselines").save(BaselineRecord(BASELINE, {}, phase=record))


def _queue_card(repo: Path, card_id: str, symbol: str) -> None:
    path = repo / "research" / "hypotheses" / "queue" / f"{card_id}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"schema_version: 2\ncard_id: {card_id}\nsymbol: {symbol}\n", encoding="utf-8")


# --- 段の記録（表 2-1） -----------------------------------------------------------


def test_seen_first_time_is_rough() -> None:
    book = update_seen(None, {"h-20261201-aaa": (1, "C4")}, NOW)
    assert book.cards["h-20261201-aaa"] == Seen(1, "C4", format_time(NOW), rough=True)


def test_seen_same_pair_keeps_time_and_new_pair_restarts() -> None:
    earlier = NOW - timedelta(minutes=5)
    book = SeenBook(
        format_time(earlier),
        {
            "h-20261201-aaa": Seen(1, "C4", format_time(earlier), rough=False),
            "h-20261201-bbb": Seen(1, "C4", format_time(earlier), rough=False),
            "h-20261201-ccc": Seen(1, "C4", format_time(earlier), rough=False),
        },
    )
    after = update_seen(
        book,
        {"h-20261201-aaa": (1, "C4"), "h-20261201-bbb": (1, "C6"), "h-20261201-ccc": (2, "C4")},
        NOW,
    )
    assert after.cards["h-20261201-aaa"].since == format_time(earlier)
    # 段が変わった・同じ段のまま版が替わった: 今の時刻で数え直す。
    # ツールは 5 分前に動いたので目安でない。
    assert after.cards["h-20261201-bbb"] == Seen(1, "C6", format_time(NOW), rough=False)
    assert after.cards["h-20261201-ccc"] == Seen(2, "C4", format_time(NOW), rough=False)


def test_seen_unreadable_card_keeps_record_and_vanished_card_is_dropped() -> None:
    earlier = NOW - timedelta(minutes=5)
    book = SeenBook(
        format_time(earlier),
        {
            "h-20261201-aaa": Seen(1, "C4", format_time(earlier), rough=False),
            "h-20261201-gone": Seen(1, "C7", format_time(earlier), rough=False),
        },
    )
    after = update_seen(book, {"h-20261201-aaa": None, "h-20261201-new": None}, NOW)
    assert after.cards == {"h-20261201-aaa": book.cards["h-20261201-aaa"]}


def test_seen_after_tool_gap_new_pairs_are_rough() -> None:
    earlier = NOW - STALE_AFTER - timedelta(minutes=1)
    book = SeenBook(
        format_time(earlier), {"h-20261201-aaa": Seen(1, "C4", format_time(earlier), False)}
    )
    after = update_seen(book, {"h-20261201-aaa": (1, "C6")}, NOW)
    assert after.cards["h-20261201-aaa"].rough is True


def test_seen_file_round_trip_and_broken_file(tmp_path: Path) -> None:
    path = tmp_path / "seen.json"
    book = update_seen(None, {"h-20261201-aaa": (3, "C7")}, NOW)
    save_seen(path, book)
    assert load_seen(path) == book
    path.write_text("{broken", encoding="utf-8")
    assert load_seen(path) is None
    assert load_seen(tmp_path / "missing.json") is None


# --- 画面の材料 ---------------------------------------------------------------------


def test_collect_without_runner_state_clears_record(tmp_path: Path) -> None:
    _queue_card(tmp_path, "h-20261205-queued", "GBPUSD")
    snapshot, book = collect(Paths(tmp_path), NOW, update_seen(None, {"h-x": (1, "C4")}, NOW))
    assert snapshot.runner is None and not snapshot.runner_unreadable
    assert book is not None and book.cards == {}
    assert [(item.card_id, item.symbol) for item in snapshot.queue] == [
        ("h-20261205-queued", "GBPUSD")
    ]


def test_collect_with_broken_global_state_writes_no_record(tmp_path: Path) -> None:
    path = tmp_path / "runs" / "runner" / "state" / "global.json"
    path.parent.mkdir(parents=True)
    path.write_text("{broken", encoding="utf-8")
    snapshot, book = collect(Paths(tmp_path), NOW, None)
    assert snapshot.runner_unreadable and book is None


def test_collect_sorts_cards_into_sections(tmp_path: Path) -> None:
    launched = format_time(NOW - timedelta(hours=2, minutes=10))
    cards = [
        _card("h-20261201-waiting", "C0"),
        _card(
            "h-20261201-running",
            "C4",
            symbol="GBPJPY",
            version=3,
            run={"launched_at": launched, "estimate_seconds": 18000, "slots": 0},
        ),
        _card("a-20261201-analysis", "C7", run={"slots": 1}),
        _card(
            "h-20261201-stopped",
            "C13",
            reasons=[OpenReason(reason="ASK_HUMAN", issue=9999)],
        ),
        _card("h-20261201-done", "C14"),
    ]
    _write_state(tmp_path, cards, places={"h-20261201-running": "aws"})
    _queue_card(tmp_path, "h-20261205-queued", "GBPUSD")
    (tmp_path / "runs" / "runner" / "state" / "cards" / "h-20261201-broken.json").write_text(
        "{", encoding="utf-8"
    )
    store = StateStore(tmp_path / "runs" / "runner" / "state")
    state = store.load_global()
    assert state is not None
    state.cards.append("h-20261201-broken")
    store.save_global(state)

    snapshot, book = collect(Paths(tmp_path), NOW, None)

    assert snapshot.runner is not None
    running = {row.card_id: row for row in snapshot.running}
    assert set(running) == {"h-20261201-running", "a-20261201-analysis", "h-20261201-broken"}
    aws = running["h-20261201-running"]
    assert (aws.place, aws.version, aws.symbol) == ("aws", 3, "GBPJPY")
    assert aws.elapsed == timedelta(hours=2, minutes=10) and aws.rough is False
    assert aws.estimate_seconds == 18000
    assert running["a-20261201-analysis"].place == "mac"
    assert running["a-20261201-analysis"].rough is True  # 初めて見た
    assert running["h-20261201-broken"].phase is None
    assert [row.card_id for row in snapshot.stopped] == ["h-20261201-stopped"]
    assert snapshot.stopped[0].issues == (9999,)
    assert [item.card_id for item in snapshot.queue] == ["h-20261201-waiting", "h-20261205-queued"]
    # 枠: C4 の AWS のカードは Mac の枠を使わない。
    assert snapshot.runner.mac_slots_used == 0
    assert book is not None and "h-20261201-broken" not in book.cards


def test_collect_reads_intake_caps_and_marks_full(tmp_path: Path) -> None:
    _write_state(tmp_path, [_card("a-20261201-one", "C7")])
    config = tmp_path / "configs" / "runner" / "intake.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("schema_version: 1\nmax_cards_per_mouth:\n  human: 4\n  ai: 1\n")
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    assert snapshot.runner is not None
    intake = {item.label: (item.used, item.cap, item.full) for item in snapshot.runner.intake}
    assert intake == {"岩﨑": (0, 4, False), "AI": (1, 1, True)}


def test_collect_marks_stale_runner(tmp_path: Path) -> None:
    _write_state(tmp_path, [], step_at=NOW - STALE_AFTER - timedelta(seconds=1))
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    assert snapshot.stale
    _write_state(tmp_path, [], step_at=NOW - timedelta(minutes=4))
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    assert not snapshot.stale


def test_finished_cards_ignore_outcome_and_keep_latest_five(tmp_path: Path) -> None:
    _write_state(tmp_path, [])
    events = tmp_path / "runs" / "runner" / "log" / "events.jsonl"
    events.parent.mkdir(parents=True)
    lines = [
        f'{{"at": "2026-12-0{day}T00:00:00Z", "kind": "card_finished", '
        f'"card": "h-2026120{day}-c", "outcome": "SECRET_OUTCOME"}}'
        for day in range(1, 8)
    ]
    events.write_text("\n".join([*lines, "not json"]) + "\n", encoding="utf-8")
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    assert [item.card_id for item in snapshot.finished] == [
        f"h-2026120{day}-c" for day in range(7, 2, -1)
    ]
    page = render(snapshot, results_href=None, issue_base=None)
    assert "SECRET_OUTCOME" not in page


# --- Mac の枠の数（D41 §3.2 の 3） ---------------------------------------------------


def _fact(page: str, name: str) -> str:
    """見出しの下の事実の欄の 1 つの値。"""
    found = re.search(f"<dt>{re.escape(name)}</dt>(<dd.*?</dd>)", page)
    assert found is not None, name
    return found.group(1)


def _runner_slots(repo: Path) -> int:
    """同じ状態のファイルを Voyager Research Engine が読んだときに数える、
    使っている Mac の枠の数。"""
    runner = Runner(
        RunnerPaths(repo=repo, exec_worktree=repo / "exec", snapshots=repo / "snapshots"),
        cast(Ports, SimpleNamespace(stores=None)),  # 数えるだけなので、外の口は使わない
    )
    state = runner.store.load_global()
    assert state is not None
    cards = {card_id: runner.store.load_card(card_id) for card_id in state.cards}
    ctx = _Context(state=state, cards=cards, now=NOW, origin="0" * 40)
    runner._load_baselines(ctx)
    return runner._used(ctx)[0]


@pytest.mark.parametrize(
    ("phase", "run", "slots"),
    [
        ("C13", {}, 1),
        ("C3", {}, 1),
        ("C14", {}, 0),
        # run が実行中のカードは、今までどおり run の枠の数だけ（1 つ多く数えない）。
        ("C4", {"launched_at": format_time(NOW), "slots": 2}, 2),
    ],
)
def test_mac_slots_count_a_card_with_an_unreadable_place(
    tmp_path: Path, phase: str, run: dict[str, object], slots: int
) -> None:
    """場所の記録が壊れたカードは、終わりでなければ Mac の枠 1 つと数える
    （Voyager Research Engine の `_used` と
    同じ。D40 §8.7 の D2 a。
    Voyager Research Engine の側の表は `test_research_runner_place_unreadable.py`）。"""
    card = "h-20261201-broken"
    store = _write_state(tmp_path, [_card(card, phase, run=run)])
    _write_place(store, card, "broken")
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    assert snapshot.runner is not None and snapshot.runner.mac_slots_used == slots
    assert _runner_slots(tmp_path) == slots


@pytest.mark.parametrize(
    ("phase", "slots", "place", "record", "used"),
    [
        ("C4", 2, "mac", "B1", 2),  # 並列で実行中
        ("C5", 1, "mac", "B1", 1),  # 順番で実行中（一時停止中も枠を使う）
        ("C3", None, "mac", "B1", 0),  # 起動待ち
        ("C3", None, "broken", "B1", 1),  # 場所の記録を読めない
        ("C4", 0, "aws", "B1", 0),  # AWS で実行中
        ("C4", 2, "mac", "B3", 0),  # 失敗した（前の試みの状態だけが残っている）
    ],
)
@pytest.mark.parametrize("card_slots", [0, 1])
def test_mac_slots_count_the_running_baseline_like_the_runner(
    tmp_path: Path,
    phase: str,
    slots: int | None,
    place: str,
    record: str,
    used: int,
    card_slots: int,
) -> None:
    """実行中の比較の基準（B1）の枠も、同じ状態を読んだ Voyager Research Engine と同じに数える
    （D25 §4.4 の
    2026-12-18 の注記）。カードが実行中のときは足す。"""
    launched = {"launched_at": format_time(NOW)}
    cards = [_card("h-20261201-run", "C4", run={**launched, "slots": 1})] * card_slots
    store = _write_state(tmp_path, cards)
    run = None if slots is None else {**launched, "slots": slots}
    _write_baseline(store, phase, record=record, place=place, run=run)
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    assert snapshot.runner is not None
    assert snapshot.runner.mac_slots_used == _runner_slots(tmp_path)
    assert _runner_slots(tmp_path) == used + card_slots  # 比べる相手が 0 のままでない


def test_a_baseline_fills_the_slots_without_a_row(tmp_path: Path) -> None:
    """基準の枠は数に入るが、行は出さない（2 / 2 でも動いているカードは 0 枚）。"""
    store = _write_state(tmp_path, [])
    _write_baseline(store, "C4", run={"launched_at": format_time(NOW), "slots": 2})
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    assert snapshot.running == () and snapshot.stopped == ()
    page = render(snapshot, results_href=None, issue_base=None)
    assert _fact(page, "Mac で計算中") == "<dd>2 / 2</dd>"
    assert "baseline_" not in page


@pytest.mark.parametrize(
    ("name", "broken"),
    [
        (f"{BASELINE}.json", "{"),
        (f"{BASELINE}.json", "[]"),
        (f"{BASELINE}.json", f'{{"experiment_id": "{BASELINE}", "key": {{}}, "phase": "B9"}}'),
        (f"cards/{BASELINE}.json", "{"),
        (f"cards/{BASELINE}.json", f'{{"card_id": "{BASELINE}", "mouth": "x", "phase": "C99"}}'),
        (f"cards/{BASELINE}.json", f'{{"card_id": "{BASELINE}", "mouth": "x", "run": [1]}}'),
    ],
)
def test_unreadable_baseline_records_do_not_stop_the_page(
    tmp_path: Path, name: str, broken: str
) -> None:
    """比較の基準の記録か試みの状態を読めなければ、Mac の欄にだけ赤で「数えられません」と出し、
    画面は書く（5 分ごとの処理を落とさない）。"""
    store = _write_state(tmp_path, [])
    _write_baseline(store, "C4", run={"launched_at": format_time(NOW), "slots": 2})
    (store.root / "baselines" / name).write_text(broken, encoding="utf-8")
    assert tick(tmp_path, now=NOW, git=_git(), rebuild=_FakeRebuild()) == 0
    page = Paths(tmp_path).page.read_text(encoding="utf-8")
    shown = "<dd class=warn>数えられません（記録を読めない）</dd>"
    assert _fact(page, "Mac で計算中") == shown


# --- 画面 ---------------------------------------------------------------------------


def test_render_running_page(tmp_path: Path) -> None:
    cards = [
        _card("h-20261201-run", "C4", run={"launched_at": format_time(NOW), "slots": 1}),
        _card("h-20261201-stop", "C13", reasons=[OpenReason(reason="ASK_HUMAN", issue=12)]),
    ]
    _write_state(tmp_path, cards)
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    page = render(
        snapshot,
        results_href="index.html",
        issue_base="https://github.com/owner/repo/issues/",
    )
    assert '<meta http-equiv="refresh" content="300">' in page
    assert "Voyager Research Engine は動いています" in page and "state alarm" not in page
    assert "<a class='tab' href='index.html'>戦略と結果</a>" in page
    assert "カードの一覧" not in page
    assert "class='line mac'" in page and "実行中" in page
    assert "href='https://github.com/owner/repo/issues/12'" in page
    assert "fonts.googleapis" not in page and "http://" not in page.split("<style>")[0]


def test_render_the_stage_comparison_row_and_its_launch_stop(tmp_path: Path) -> None:
    """段の比較中のカードは「記録・分析」に出る。段の起動だけの止まりは、全体の停止にしない
    （D45 §22）。"""
    stage = {"attempt": 1, "started_at": format_time(NOW), "slots": 1, "stage": 0}
    _write_state(
        tmp_path,
        [_card("h-20261201-run", "CT", procs={"stage": stage})],
        reasons=[OpenReason(reason="STAGE_FAILED_TWICE", issue=12)],
    )
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    assert snapshot.runner is not None and snapshot.runner.mac_slots_used == 1
    assert snapshot.runner.stage_launch_reasons == ("STAGE_FAILED_TWICE",)
    page = render(snapshot, results_href="index.html", issue_base=None)
    now = "<li class='now'><span class='st'>記録・分析</span><span class='at'>段の比較中<br>"
    assert now in page
    assert "Voyager Research Engine は動いています" in page
    assert "<dt>段の比較の起動</dt>" in page and "STAGE_FAILED_TWICE" not in page


def test_render_alarms(tmp_path: Path) -> None:
    _write_state(tmp_path, [], step_at=NOW - timedelta(minutes=20))
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    page = render(snapshot, results_href=None, issue_base=None)
    assert "state alarm" in page and "Voyager Research Engine が 15 分動いていません" in page

    _write_state(tmp_path, [], reasons=[OpenReason(reason="SOME_STOP")])
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    page = render(snapshot, results_href=None, issue_base=None)
    assert "Voyager Research Engine は全体の停止中です" in page and "SOME_STOP" in page


def test_render_escapes_values(tmp_path: Path) -> None:
    _write_state(tmp_path, [_card("h-20261201-run", "C7", symbol="<b>X</b>")])
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    page = render(snapshot, results_href=None, issue_base=None)
    # 表示名の通貨は大文字にする（D43 §4.1）。値はエスケープして出す。
    assert "<b>X</b>".upper() not in page and "&lt;B&gt;X&lt;/B&gt;" in page


# --- 入力の指紋（表 2-3） -----------------------------------------------------------


def test_fingerprint_follows_each_input(tmp_path: Path) -> None:
    card = tmp_path / "research" / "hypotheses" / "queue" / "h-20261201-aaa.yaml"
    card.parent.mkdir(parents=True)
    card.write_text("a")
    record = tmp_path / "runs" / "experiments" / "e" / "v1" / "x.json"
    record.parent.mkdir(parents=True)
    record.write_text("{}")
    base = fingerprint_local(tmp_path, _git().head)
    assert fingerprint_local(tmp_path, _git().head) == base

    card.write_text("b")
    after_card = fingerprint_local(tmp_path, _git().head)
    assert after_card != base

    figure = tmp_path / "runs" / "runner" / "figures" / "h-20261201-aaa.status.json"
    figure.parent.mkdir(parents=True)
    figure.write_text("{}")
    after_figure = fingerprint_local(tmp_path, _git().head)
    assert after_figure != after_card

    os.utime(record, (1_000_000, 1_000_000))
    after_record = fingerprint_local(tmp_path, _git().head)
    assert after_record != after_figure

    assert fingerprint_local(tmp_path, _git(head="b" * 40).head) != after_record


def test_fingerprint_follows_progress_page_existence(tmp_path: Path) -> None:
    """最初の作り直しは進行状況の画面より先なので、画面ができた次の回に作り直してリンクを入れる。"""
    before = fingerprint_local(tmp_path, _git().head)
    page = tmp_path / "runs" / "viewer" / "progress.html"
    page.parent.mkdir(parents=True)
    page.write_text("x")
    assert fingerprint_local(tmp_path, _git().head) != before


def test_tick_second_run_rebuilds_once_to_link_progress_page(tmp_path: Path) -> None:
    _write_state(tmp_path, [])
    rebuild = _FakeRebuild()
    tick(tmp_path, now=NOW, git=_git(), rebuild=rebuild)
    tick(tmp_path, now=NOW + timedelta(minutes=5), git=_git(), rebuild=rebuild)
    tick(tmp_path, now=NOW + timedelta(minutes=10), git=_git(), rebuild=rebuild)
    assert rebuild.calls.count("tools.viewer.research_viewer") == 2


def test_fingerprint_fails_when_head_unreadable(tmp_path: Path) -> None:
    with pytest.raises(FingerprintError):
        fingerprint_local(tmp_path, _broken_git().head)


# --- 1 回の処理 ---------------------------------------------------------------------


class _FakeRebuild:
    def __init__(self, readback: int = 0, viewer: int = 0) -> None:
        self.codes = {"tools.cards.readback": readback, "tools.viewer.research_viewer": viewer}
        self.calls: list[str] = []

    def __call__(self, command: Sequence[str], cwd: Path) -> tuple[int, str]:
        module = command[2]
        self.calls.append(module)
        code = self.codes[module]
        if module == "tools.viewer.research_viewer" and code == 0:
            out = Path(command[command.index("--out") + 1])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text("new research page", encoding="utf-8")
        return code, ""


def test_tick_rebuilds_only_when_fingerprint_changes(tmp_path: Path) -> None:
    _write_state(tmp_path, [])
    rebuild = _FakeRebuild(readback=1)  # 説明の無い部品のあるカードがあっても書き終えている
    assert tick(tmp_path, now=NOW, git=_git(), rebuild=rebuild) == 0
    paths = Paths(tmp_path)
    assert rebuild.calls == ["tools.cards.readback", "tools.viewer.research_viewer"]
    assert (paths.viewer / "index.html").read_text() == "new research page"
    assert not (paths.viewer / "index.next.html").exists()
    assert paths.page.is_file() and paths.fingerprint_local.is_file() and paths.seen.is_file()
    assert "<a class='tab' href='index.html'>戦略と結果</a>" in paths.page.read_text()

    tick(tmp_path, now=NOW + timedelta(minutes=5), git=_git(), rebuild=rebuild)
    assert len(rebuild.calls) == 4  # 進行状況の画面ができた: 上の帯のリンクのために 1 回

    tick(tmp_path, now=NOW + timedelta(minutes=10), git=_git(), rebuild=rebuild)
    assert len(rebuild.calls) == 4  # 指紋が同じ: 作り直さない

    tick(tmp_path, now=NOW + timedelta(minutes=15), git=_git(head="c" * 40), rebuild=rebuild)
    assert len(rebuild.calls) == 6


def test_tick_failed_rebuild_keeps_old_page_and_retries(tmp_path: Path) -> None:
    _write_state(tmp_path, [])
    paths = Paths(tmp_path)
    paths.viewer.mkdir(parents=True)
    (paths.viewer / "index.html").write_text("old page", encoding="utf-8")
    failing = _FakeRebuild(viewer=1)
    tick(tmp_path, now=NOW, git=_git(), rebuild=failing)
    assert (paths.viewer / "index.html").read_text() == "old page"
    assert not paths.fingerprint_local.exists()
    assert "戦略と結果（手元）の作り直しに失敗した" in paths.page.read_text()
    assert "研究の画面（手元）の作り直しに失敗した" in paths.log.read_text()  # ログの言葉は変えない

    tick(tmp_path, now=NOW + timedelta(minutes=5), git=_git(), rebuild=failing)
    assert failing.calls.count("tools.viewer.research_viewer") == 2  # 次の 5 分でやり直す


def test_tick_readback_crash_skips_viewer(tmp_path: Path) -> None:
    _write_state(tmp_path, [])
    rebuild = _FakeRebuild(readback=124)
    tick(tmp_path, now=NOW, git=_git(), rebuild=rebuild)
    assert rebuild.calls == ["tools.cards.readback"]
    assert not Paths(tmp_path).fingerprint_local.exists()


def test_tick_without_fingerprint_still_writes_progress(tmp_path: Path) -> None:
    _write_state(tmp_path, [])
    rebuild = _FakeRebuild()
    tick(tmp_path, now=NOW, git=_broken_git(), rebuild=rebuild)
    assert rebuild.calls == []
    page = Paths(tmp_path).page.read_text()
    assert "戦略と結果（手元）を作り直せない（入力を読めない）" in page


def test_issue_base_from_origin() -> None:
    repo = Path(".")
    assert _git().issue_base(repo) == "https://github.com/owner/repo/issues/"
    https = _git(origin="https://github.com/owner/repo.git")
    assert https.issue_base(repo) == "https://github.com/owner/repo/issues/"
    assert _git(origin="https://example.com/x").issue_base(repo) is None
    assert _broken_git().issue_base(repo) is None


# --- launchd の定義 -----------------------------------------------------------------


def test_plist_text_runs_progress_page_every_five_minutes() -> None:
    text = plist_text(Path("/repo"), path="/usr/bin:/opt/uv")
    assert "<string>local.odyssey.research-progress</string>" in text
    assert "<integer>300</integer>" in text
    assert "<string>tools.viewer.progress_page</string>" in text
    assert "<string>/repo</string>" in text
    assert "<string>/usr/bin:/opt/uv</string>" in text


def test_launchd_path() -> None:
    assert launchd_path(lambda name: "/opt/homebrew/bin/uv") == (
        "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin"
    )
    assert launchd_path(lambda name: "/usr/bin/uv") == "/usr/bin:/bin:/usr/sbin:/sbin"
    assert launchd_path(lambda name: None) is None
    assert launchd_path(lambda name: "uv") is None


def test_main_launchd_plist_refuses_without_uv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert progress_page.main(["launchd-plist", "--repo", "/repo"]) == 2


def test_broken_compute_settings_keep_intake_caps(tmp_path: Path) -> None:
    _write_state(tmp_path, [_card("h-20261201-one", "C7")])
    configs = tmp_path / "configs" / "runner"
    configs.mkdir(parents=True)
    (configs / "intake.yaml").write_text("schema_version: 1\nmax_cards_per_mouth:\n  human: 4\n")
    (configs / "compute.yaml").write_text("schema_version: 1\nplace: nowhere\n")
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    assert snapshot.runner is not None
    assert [item.label for item in snapshot.runner.intake] == ["岩﨑"]
    assert snapshot.runner.settings_problem is not None
    assert "計算機の設定を読めない" in snapshot.runner.settings_problem


# --- AWS の計算機で実行していた間の、残っているファイル（D71 第7.12節の 181・183） --------------


#: AWS の費用・計算機・起動の止まり・作業用の写しの画面に使っていた言葉（画面に出ない）。
_REMOVED_WORDS = (
    "AWS の費用",
    "計算費用",
    "AWS で稼働中の計算機",
    "AWS の起動",
    "CLOUD_BUDGET",
    "実際の請求",
    "研究の保存先",
    "viewer_store",
)


def _aws_leftovers(repo: Path, store: StateStore) -> None:
    """AWS の計算機を使っていたときの状態のファイルと設定と画面（人工の値）を置く。"""
    jobs = store.root / "cloud" / "jobs"
    jobs.mkdir(parents=True)
    job = {"job_id": "x", "card_id": "h-20261201-run", "kind": "run", "version": 1}
    job |= {"attempt": 1, "state": "J2", "launched_at": format_time(NOW)}
    (jobs / "x.json").write_text(json.dumps(job), encoding="utf-8")
    (jobs / "broken.json").write_text("{", encoding="utf-8")
    viewer = Paths(repo).viewer
    viewer.mkdir(parents=True)
    (viewer / "aws_bill.json").write_text('{"month": "2026-12", "actual_usd": 1}', encoding="utf-8")
    (viewer / "progress_fingerprint_store.json").write_text("{", encoding="utf-8")
    old = repo / "runs" / "viewer_store" / "runs" / "viewer" / "index.html"
    old.parent.mkdir(parents=True)
    old.write_text("old store page", encoding="utf-8")
    configs = repo / "configs" / "runner"
    configs.mkdir(parents=True)
    (configs / "compute.yaml").write_text(
        "schema_version: 1\nplace: mac\naws:\n"
        "  research_bucket: test-research\n  profile: null\n"
        "  launch_template: test-template\n  max_machines: 1\n  max_reviews: 1\n"
        "  monthly_budget_usd: 1\n  prices_usd:\n    instance_hour: 0.1\n"
        "    disk_gb_month: 0.1\n    public_ip_hour: 0.1\n    storage_month: 0\n"
        f'  workcopy_root: "{repo / "copy"}"\n',
        encoding="utf-8",
    )


def test_files_left_from_aws_do_not_stop_or_change_the_page(tmp_path: Path) -> None:
    """外の仕事の記録（壊れた物を含む）・請求の記録・予算の止まり・AWS の設定・作業用の写しの画面が
    残っていても、5 分ごとの処理は落ちず、読み飛ばす。実行した場所の印は出す（D71 の 139）。"""
    store = _write_state(
        tmp_path,
        [
            _card("h-20261201-run", "C4", run={"launched_at": format_time(NOW), "slots": 0}),
            _card("h-20261201-done", "C14"),
        ],
        reasons=[OpenReason(reason="CLOUD_BUDGET", issue=12)],
        places={"h-20261201-run": "aws", "h-20261201-done": "aws"},
    )
    events = tmp_path / "runs" / "runner" / "log" / "events.jsonl"
    events.parent.mkdir(parents=True)
    done = {"at": format_time(NOW), "kind": "card_finished", "card": "h-20261201-done"}
    events.write_text(json.dumps(done) + "\n", encoding="utf-8")
    _aws_leftovers(tmp_path, store)
    rebuild = _FakeRebuild()
    assert tick(tmp_path, now=NOW, git=_git(), rebuild=rebuild) == 0
    paths = Paths(tmp_path)
    page = paths.page.read_text(encoding="utf-8")
    assert "Voyager Research Engine は動いています" in page and "<dt>注意</dt>" not in page
    assert "<span class='chip aws'>AWS</span>" in page and "class='line aws'" in page
    assert "</th><td>岩﨑</td><td>AWS</td>" in page
    for word in _REMOVED_WORDS:
        assert word not in page, word
    # 研究の画面は手元の 1 つだけを作り直し、上の帯もそれを指す（古い写しの画面は触らない）。
    assert rebuild.calls == ["tools.cards.readback", "tools.viewer.research_viewer"]
    assert "<a class='tab' href='index.html'>戦略と結果</a>" in page
    old = tmp_path / "runs" / "viewer_store" / "runs" / "viewer" / "index.html"
    assert old.read_text(encoding="utf-8") == "old store page"
