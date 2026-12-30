"""Voyager Research Engine が最終検証を始める直前の、判定待ちの記録の検査
（D25 §6.5 の 2026-12-28 の注記、
D50 §5.5）。記録はどれも一時フォルダの人工のファイルで、本物の `~/odyssey_d50_seen/` は読まない。
"""

from __future__ import annotations

import contextlib
import json
import os
from datetime import timedelta
from pathlib import Path

import pytest

from tests.fixtures.research_runner import CARD_ID, FakeGitHub, Rig, _inject, make_rig
from tests.unit.tools.test_research_runner_final_copy import _final_world, _sealed_on_mac
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import cli, final_copy
from tools.ops.research_runner import runner as runner_module
from tools.ops.research_runner.pending import (
    DONE,
    PENDING,
    VIOLATION,
    default_pending_file,
    pending_problems,
)
from tools.ops.research_runner.reasons import Action, options_for
from tools.ops.research_runner.runner import Paths
from tools.ops.research_runner.state import parse_time

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

REASON = "PENDING_JUDGMENT_NOT_CLEAR"


def _line(state: str, access: str = "access-1") -> str:
    return f"- {access} | 2026-12-28 10:15 JST | {state}\n"


def _reasons(rig: Rig) -> set[str]:
    return {item["reason"] for item in rig.card(CARD_ID)["reasons"]}


def _passed(rig: Rig) -> list[dict[str, object]]:
    path = rig.paths.events_path
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return [item for item in map(json.loads, lines) if item["kind"] == "pending_judgment_clear"]


def _launched(rig: Rig) -> bool:
    return any(key.startswith("final-validate:") for key in rig.procs.spawned)


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    made = make_rig(tmp_path)
    _inject(made, "C12", reservations=["final"])
    return made


# --- 記録の読み方 -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["", "\n", "  \n\n", _line(DONE), _line(DONE) + "\n" + _line(DONE, "b"), _line(DONE).rstrip()],
)
def test_no_rows_or_only_finished_rows_are_clear(tmp_path: Path, text: str) -> None:
    path = tmp_path / "pending.md"
    path.write_text(text, encoding="utf-8")
    assert pending_problems(path) == ()


@pytest.mark.parametrize("state", [PENDING, VIOLATION])
def test_a_stopping_state_is_found_wherever_it_is(tmp_path: Path, state: str) -> None:
    path = tmp_path / "pending.md"
    path.write_text(_line(DONE, "a") + _line(state, "b") + _line(DONE, "c"), encoding="utf-8")
    assert pending_problems(path) == (f"判定待ちの控え: 「{state}」の行が 1 件ある",)


@pytest.mark.parametrize(
    "line",
    [
        "# 判定待ちの控え",
        "access-1 | 2026-12-28 10:15 JST | 済み",
        "- access-1 | 2026-12-28 10:15 JST | 済",
        "- access-1 | 2026-12-28 10:15 JST | 済み（待ち）",
        "- access-1 | 2026-12-28 10:15 JST | 済み ",
        "- access-1 | 2026-12-28 10:15 JST | 済み\r",
        "- access-1 | 2026-12-28 10:15 JST | 違反と分かった",
        "- access-1 | 2026-12-28 | 済み",
        "- access-1 | 2026-12-28 10:15 JST",
        "- access-1 | 2026-12-28 10:15 JST | 済み\u2028- access-2 | 2026-12-28 10:15 JST | 待ち",
        "\ufeff- access-1 | 2026-12-28 10:15 JST | 済み",
    ],
)
def test_a_line_of_another_shape_is_never_read_as_finished(tmp_path: Path, line: str) -> None:
    path = tmp_path / "pending.md"
    path.write_bytes((_line(DONE) + line + "\n").encode("utf-8"))
    assert pending_problems(path) == ("判定待ちの控え: 決まった形でない行が 1 件ある（2 行目）",)


def test_the_problem_text_never_copies_a_line(tmp_path: Path) -> None:
    path = tmp_path / "pending.md"
    path.write_text("SECRET-TEXT\n" * 7 + _line(PENDING, "SECRET-ID"), encoding="utf-8")
    problems = pending_problems(path)
    assert problems == (
        "判定待ちの控え: 「待ち」の行が 1 件ある",
        "判定待ちの控え: 決まった形でない行が 7 件ある（1・2・3・4・5 行目 ほか）",
    )


def test_a_file_that_cannot_be_read_is_a_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "ファイルが無い" in pending_problems(tmp_path / "none" / "pending.md")[0]
    assert "渡されていない" in pending_problems(None)[0]
    assert "ふつうのファイルでない" in pending_problems(tmp_path)[0]
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    assert "ふつうのファイルでない" in pending_problems(pipe)[0]  # 開いて待ち続けない
    broken = tmp_path / "broken.md"
    broken.write_bytes(b"\xff\xfe\x00")
    assert pending_problems(broken) == ("判定待ちの控え: 読めない（UnicodeDecodeError）",)

    def denied(self: Path) -> bytes:
        raise PermissionError(13, "denied", str(self))

    monkeypatch.setattr(Path, "read_bytes", denied)
    assert pending_problems(broken) == ("判定待ちの控え: 読めない（PermissionError）",)


def test_the_cli_passes_the_file_in_the_home_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    expected = tmp_path / "odyssey_d50_seen" / "pending_judgments.md"
    assert default_pending_file() == expected
    passed: list[Paths] = []

    class Stop(Exception):
        pass

    def runner(paths: Paths, ports: object) -> None:
        passed.append(paths)
        raise Stop

    monkeypatch.setattr(cli, "origin_settings", lambda view, worktree: (None, None))
    monkeypatch.setattr(cli, "cloud_ports", lambda settings, paths: (None, None))
    monkeypatch.setattr(cli, "Runner", runner)
    with pytest.raises(Stop):
        cli.build_runner(tmp_path / "repo", tmp_path / "exec", tmp_path / "snapshots")
    assert passed[0].pending_file == expected


# --- Voyager Research Engine の動き ---------------------------------------------------------------


def test_the_final_validation_starts_when_the_file_is_clear(rig: Rig) -> None:
    rig.pending_file.write_text(_line(DONE), encoding="utf-8")
    rig.step()
    assert _launched(rig) and _reasons(rig) == set()
    # 通った跡は、時刻・カード・版だけ（記録の中身は書かない）。
    (passed,) = _passed(rig)
    assert set(passed) == {"at", "kind", "card", "version"} and passed["card"] == CARD_ID


@pytest.mark.parametrize("case", ["pending", "violation", "missing", "unreadable", "malformed"])
def test_the_runner_stops_and_asks_instead_of_starting(rig: Rig, case: str) -> None:
    path = rig.pending_file
    if case == "missing":
        path.unlink()
    elif case == "unreadable":
        path.write_bytes(b"\xff")
    else:
        text = {"pending": _line(PENDING), "violation": _line(VIOLATION), "malformed": "memo\n"}
        path.write_text(text[case], encoding="utf-8")
    rig.step()
    card = rig.card(CARD_ID)
    assert not _launched(rig)
    assert card["phase"] == "C13" and _reasons(rig) == {REASON}
    assert "final" not in card["reservations"] and _passed(rig) == []
    issue = rig.world.issue_for(REASON)
    assert "判定待ちの控え: " in issue.body
    assert "access-1" not in issue.body and str(path) not in issue.body
    # 答えが無い間は、記録が直っても自動では始めない。
    path.write_text("", encoding="utf-8")
    rig.step()
    assert not _launched(rig) and _reasons(rig) == {REASON}


def test_the_recheck_answer_starts_only_when_the_file_is_clear(rig: Rig) -> None:
    rig.pending_file.write_text(_line(PENDING), encoding="utf-8")
    rig.step()
    first = rig.world.issue_for(REASON).number
    rig.world.answer(first, "2")
    rig.step()  # まだ「待ち」: 新しい問いで、また止まる
    assert not _launched(rig) and _reasons(rig) == {REASON}
    second = rig.card(CARD_ID)["reasons"][0]["issue"]
    assert second != first
    rig.pending_file.write_text(_line(DONE), encoding="utf-8")
    rig.world.answer(second, "2")
    rig.step()
    assert _launched(rig) and _reasons(rig) == set()
    assert rig.card(CARD_ID)["phase"] == "C12"


def test_the_card_can_be_ended_from_the_stop(rig: Rig) -> None:
    assert [option.action for option in options_for(REASON)] == [
        Action.KEEP,
        Action.RECHECK,
        Action.END_CARD,
    ]
    rig.pending_file.unlink()
    rig.step()
    rig.world.answer(rig.world.issue_for(REASON).number, "3")
    rig.step()
    assert not _launched(rig)
    assert rig.card(CARD_ID)["outcome"] == REASON


def test_a_retry_of_the_final_validation_is_checked_again(rig: Rig) -> None:
    """消費の前に落ちた最終検証の自動のやり直し（状態 A）の前にも確かめる。"""
    rig.step()
    rig.procs.finish("final-validate", 8)
    rig.pending_file.write_text(_line(PENDING), encoding="utf-8")
    before = len(rig.procs.spawned)
    rig.step()
    rig.step()
    assert len(rig.procs.spawned) == before
    assert _reasons(rig) == {REASON}


def test_a_running_final_validation_is_not_touched(rig: Rig) -> None:
    rig.step()
    rig.pending_file.write_text(_line(PENDING), encoding="utf-8")
    rig.step()
    assert _reasons(rig) == set() and not rig.procs.signals


def test_an_aws_card_is_stopped_before_the_sealed_copy_is_fetched(tmp_path: Path) -> None:
    world, sealed, sessions = _final_world(tmp_path)
    world.rig.pending_file.write_text(_line(PENDING), encoding="utf-8")
    world.rig.step()
    assert not _launched(world.rig) and _reasons(world.rig) == {REASON}
    assert sessions == [] and sealed.operations() == set()


@pytest.mark.parametrize("github_down", [False, True])
@pytest.mark.parametrize("case", ["pending", "missing", "unreadable"])
def test_a_change_while_the_copy_is_fetched_stops_and_removes_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, github_down: bool, case: str
) -> None:
    world, _, _ = _final_world(tmp_path)
    rig = world.rig
    real = final_copy.open_copy

    def slow(*args: object, **kwargs: object) -> Path:
        opened: Path = real(*args, **kwargs)  # type: ignore[arg-type]
        assert _sealed_on_mac(world)
        if case == "pending":
            rig.pending_file.write_text(_line(PENDING), encoding="utf-8")
        elif case == "missing":
            rig.pending_file.unlink(missing_ok=True)
        else:
            rig.pending_file.write_bytes(b"\xff")
        return opened

    monkeypatch.setattr(runner_module, "open_copy", slow)
    if github_down:  # 問いを書けない歩でも、封印の写しは残さず、起動もしない

        def down(self: FakeGitHub, *, title: str, body: str, label: str) -> int:
            raise ToolFailure("偽物: GitHub に届かない")

        with monkeypatch.context() as patch:
            patch.setattr(FakeGitHub, "create_issue", down)
            with contextlib.suppress(ToolFailure):
                rig.step()
        assert not _launched(rig) and _sealed_on_mac(world) == []
    rig.step()
    assert not _launched(rig) and _reasons(rig) == {REASON}
    assert _sealed_on_mac(world) == [] and _passed(rig) == []
    assert not (rig.paths.cloud_dir / "final_copy" / f"{CARD_ID}.json").exists()


def test_the_trace_has_the_time_of_the_check_not_of_the_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """写しを取ってくるのに 40 分かかったら、跡の時刻は取ってきた後の検査の時刻。"""
    world, _, _ = _final_world(tmp_path)
    rig = world.rig
    real = final_copy.open_copy

    def slow(*args: object, **kwargs: object) -> Path:
        opened: Path = real(*args, **kwargs)  # type: ignore[arg-type]
        rig.clock.advance(minutes=40)
        return opened

    monkeypatch.setattr(runner_module, "open_copy", slow)
    before = rig.clock.now()
    rig.step(minutes=5)
    assert _launched(rig)
    (passed,) = _passed(rig)
    assert parse_time(str(passed["at"])) == before + timedelta(minutes=45)


@pytest.mark.parametrize("fixed", [False, True])
def test_a_step_that_cannot_write_the_question_checks_again_in_the_next_step(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, fixed: bool
) -> None:
    """問いの issue を書けない歩では起動せず、止まりも残らない。次の歩で確かめ直し、まだ止まる物が
    あれば問い、無ければ始める（ほかの止まりと同じ作り）。"""

    def down(self: FakeGitHub, *, title: str, body: str, label: str) -> int:
        raise ToolFailure("偽物: GitHub に届かない")

    rig.pending_file.write_text(_line(PENDING), encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "create_issue", down)
        with contextlib.suppress(ToolFailure):
            rig.step()
    assert not _launched(rig) and _reasons(rig) == set()
    if fixed:
        rig.pending_file.write_text(_line(DONE), encoding="utf-8")
    rig.step()
    assert _launched(rig) == fixed
    assert _reasons(rig) == (set() if fixed else {REASON})
