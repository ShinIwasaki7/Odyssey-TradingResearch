"""1 歩が進まない知らせ（`step_failure` と `cli.main` の `step`。D46 第0.13節の決定 D46-U2）。

偽の GitHub と一時の保存先だけを使う。本物の `gh`・git・`runs/` には触れない。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import cli
from tools.ops.research_runner.runner import StepOutcome
from tools.ops.research_runner.step_failure import StepFailures
from tools.ops.research_runner.texts import NOTICE_LABEL, STEP_FAILED_NOTICE_TITLE

START = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


@dataclass
class Issues:
    created: list[tuple[str, str, str]] = field(default_factory=list)
    open: bool = False
    broken: bool = False

    def open_issues(self, title: str) -> tuple[int, ...]:
        assert title == STEP_FAILED_NOTICE_TITLE
        if self.broken:
            raise ToolFailure("gh issue list が失敗した")
        return (1,) if self.open else ()

    def create_issue(self, *, title: str, body: str, label: str) -> int:
        self.created.append((title, body, label))
        self.open = True
        return 1


@dataclass
class World:
    """`cli.main(["step"])` を、偽の Voyager Research Engine・GitHub・時計で呼ぶ。"""

    root: Path
    issues: Issues = field(default_factory=Issues)
    moment: datetime = START
    act: Callable[[], StepOutcome] = lambda: StepOutcome(True)

    @property
    def record(self) -> Path:
        return self.root / "runs" / "runner" / "state" / "step_failing.json"

    def step(self, act: Callable[[], StepOutcome], *, minutes: int = 5) -> int:
        self.act = act
        self.moment += timedelta(minutes=minutes)
        return cli.main(["step", "--repo", str(self.root)])


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    made = World(tmp_path.resolve())

    class Clock:
        def now(self) -> datetime:
            return made.moment

    class FakeRunner:
        def step(self) -> StepOutcome:
            return made.act()

    monkeypatch.setattr(cli, "GhGitHub", lambda repo: made.issues)
    monkeypatch.setattr(cli, "SystemClock", Clock)
    monkeypatch.setattr(cli, "build_runner", lambda *_: FakeRunner())
    return made


def _raise(exc: Exception) -> Callable[[], StepOutcome]:
    def act() -> StepOutcome:
        raise exc

    return act


def _busy() -> StepOutcome:
    return StepOutcome(False, ("別の「1 歩」が走っている",))


def _done() -> StepOutcome:
    return StepOutcome(True)


def test_an_unexpected_failure_is_noticed_once_without_local_files(world: World) -> None:
    crash = _raise(PermissionError(13, "人工の文", "/secret/path"))
    for _ in range(3):
        with pytest.raises(PermissionError):
            world.step(crash)  # 今までどおり失敗として終わる
    ((title, body, label),) = world.issues.created
    assert title == STEP_FAILED_NOTICE_TITLE and label == NOTICE_LABEL
    assert "PermissionError" in body and "2026-12-01T00:05:00Z" in body
    assert "人工の文" not in body and "/secret/path" not in body
    assert not (world.root / "runs").exists()  # 手元に何も書かない
    world.issues.open = False  # 人間が閉じた後にまた落ちたら、新しく知らせる
    with pytest.raises(PermissionError):
        world.step(crash)
    assert len(world.issues.created) == 2


def test_an_expected_failure_is_noticed_only_after_one_hour(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    fail = _raise(ToolFailure("git fetch が失敗した: 人工の文"))
    assert world.step(fail) == 2
    assert world.step(fail, minutes=55) == 2
    assert world.issues.created == []
    assert world.step(fail) == 2
    assert world.step(fail) == 2
    ((_, body, _),) = world.issues.created
    assert "2026-12-01T00:05:00Z から" in body and "人工の文" not in body
    assert "道具の失敗: git fetch" in capsys.readouterr().err


def test_a_finished_step_resets_the_clock_and_a_busy_one_does_not(world: World) -> None:
    fail = _raise(ToolFailure("人工の失敗"))
    world.step(fail)
    assert world.step(_busy) == 0 and world.record.is_file()
    assert world.step(_done) == 0 and not world.record.exists()
    world.step(fail, minutes=55)
    world.step(fail, minutes=55)
    assert world.issues.created == []


def test_a_clock_that_cannot_be_written_does_not_change_the_result(world: World) -> None:
    (world.root / "runs").write_bytes(b"")  # 記録のフォルダを作れない
    fail = _raise(ToolFailure("人工の失敗"))
    assert world.step(fail) == 2 and world.step(fail, minutes=120) == 2
    assert world.issues.created == []
    assert world.step(_done) == 0


@pytest.mark.parametrize("content", ["", "[]", "{}", '{"since": 1}', '{"since": "x"}'])
def test_a_broken_clock_starts_again(world: World, content: str) -> None:
    world.record.parent.mkdir(parents=True)
    world.record.write_text(content, encoding="utf-8")
    fail = _raise(ToolFailure("人工の失敗"))
    world.step(fail)
    world.step(fail, minutes=60)
    assert len(world.issues.created) == 1


def test_a_notice_that_cannot_be_written_keeps_the_original_failure(world: World) -> None:
    world.issues.broken = True
    with pytest.raises(ValueError, match="元の失敗"):
        world.step(_raise(ValueError("元の失敗")))
    world.issues.broken = False
    with pytest.raises(ValueError, match="元の失敗"):
        world.step(_raise(ValueError("元の失敗")))
    assert len(world.issues.created) == 1


def test_a_future_start_time_is_replaced(tmp_path: Path) -> None:
    """時計が戻った: 未来の始まりの時刻を使い続けない。"""
    issues = Issues()
    times: list[Any] = [START, START - timedelta(hours=5), START - timedelta(hours=4)]
    failures = StepFailures(tmp_path / "clock.json", issues, lambda: times[0])
    for _ in range(3):
        failures.expected(ToolFailure("人工の失敗"))
        if len(times) > 1:
            times.pop(0)
    assert len(issues.created) == 1
