"""進行状況の画面と 5 分ごとの処理（D41 §3、実装 PR 1）の試験。

実行器の状態はすべて人工のもの（tmp_path に書く）。本物の `runs/` は開かない（D41 §8）。
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tools.ops.research_runner.compute import PlaceStore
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
    # 道具は 5 分前に動いたので目安でない。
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
    # 枠: C4 の AWS のカードは Mac の枠を使わない。計算機は 1 台。
    assert snapshot.runner.mac_slots_used == 0
    assert snapshot.runner.aws_machines == 1
    assert book is not None and "h-20261201-broken" not in book.cards


def test_collect_reads_intake_caps_and_marks_full(tmp_path: Path) -> None:
    _write_state(tmp_path, [_card("a-20261201-one", "C7")])
    config = tmp_path / "configs" / "runner" / "intake.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("schema_version: 1\nmax_cards_per_mouth:\n  human: 4\n  ai: 1\n")
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    assert snapshot.runner is not None
    intake = {item.label: (item.used, item.cap, item.full) for item in snapshot.runner.intake}
    assert intake == {"人間の口": (0, 4, False), "AI の口": (1, 1, True)}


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
    page = render(snapshot, research_href=None, cards_href=None, issue_base=None)
    assert "SECRET_OUTCOME" not in page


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
        research_href="index.html",
        cards_href=None,
        issue_base="https://github.com/owner/repo/issues/",
    )
    assert '<meta http-equiv="refresh" content="300">' in page
    assert "実行器は動いています" in page and "state alarm" not in page
    assert "<a href='index.html'>研究の画面</a>" in page
    assert "カードの一覧（まだ無い）" in page
    assert "class='line mac'" in page and "実行中" in page
    assert "href='https://github.com/owner/repo/issues/12'" in page
    assert "fonts.googleapis" not in page and "http://" not in page.split("<style>")[0]


def test_render_alarms(tmp_path: Path) -> None:
    _write_state(tmp_path, [], step_at=NOW - timedelta(minutes=20))
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    page = render(snapshot, research_href=None, cards_href=None, issue_base=None)
    assert "state alarm" in page and "15 分来ていません" in page

    _write_state(tmp_path, [], reasons=[OpenReason(reason="SOME_STOP")])
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    page = render(snapshot, research_href=None, cards_href=None, issue_base=None)
    assert "全体の停止中" in page and "SOME_STOP" in page


def test_render_escapes_values(tmp_path: Path) -> None:
    _write_state(tmp_path, [_card("h-20261201-run", "C7", symbol="<b>X</b>")])
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    page = render(snapshot, research_href=None, cards_href=None, issue_base=None)
    assert "<b>X</b>" not in page and "&lt;b&gt;X&lt;/b&gt;" in page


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
    assert "<a href='index.html'>研究の画面</a>" in paths.page.read_text()

    tick(tmp_path, now=NOW + timedelta(minutes=5), git=_git(), rebuild=rebuild)
    assert len(rebuild.calls) == 4  # 進行状況の画面ができた: 行き来の行のリンクのために 1 回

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
    assert "研究の画面の作り直しに失敗した" in paths.page.read_text()
    assert "研究の画面の作り直しに失敗した" in paths.log.read_text()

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
    assert "研究の画面を作り直せない（入力を読めない）" in page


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
    assert [item.label for item in snapshot.runner.intake] == ["人間の口"]
    assert snapshot.runner.settings_problem is not None
    assert "計算機の設定を読めない" in snapshot.runner.settings_problem
