"""月間 API クレジットの枠と使用額の記録（D69 第3.1節・第3.2節）。額・期間・料金はすべて架空。"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tools.ops.claude_api import budget as b

T0 = datetime(2099, 1, 10, tzinfo=UTC)
SIX = Decimal(6)
HALF_HOUR = timedelta(minutes=30)
PRICE = {"input": "8", "output": "40", "cache_write_5m": "10", "cache_read": "0.2"}


def _grant(name: str, start: int, end: int, **allot: str) -> dict[str, Any]:
    """T0 から数えた日で期間を書く。"""
    return {
        "id": name,
        "usd": "100",
        "starts_at": (T0 + timedelta(days=start)).isoformat(),
        "expires_at": (T0 + timedelta(days=end)).isoformat(),
        "allot": allot,
    }


def _settings(folder: Path, *grants: dict[str, Any]) -> None:
    raw = {"format_version": 1, "grants": list(grants), "prices": {"m": PRICE}}
    (folder / b.SETTINGS_NAME).write_text(json.dumps(raw), encoding="utf-8")


class Clock:
    def __init__(self) -> None:
        self.at = T0

    def __call__(self) -> datetime:
        return self.at


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def budget(tmp_path: Path, clock: Clock) -> b.Budget:
    b.init_folder(tmp_path)
    _settings(tmp_path, _grant("a", -1, 10, evaluator="13", design_audit="6"))
    return b.Budget(tmp_path, clock)


def test_reservations_count_until_settled_and_uses_are_separate(budget: b.Budget) -> None:
    first = budget.reserve("evaluator", SIX, HALF_HOUR)
    budget.reserve("evaluator", SIX, HALF_HOUR)
    with pytest.raises(b.NoBudgetError):
        budget.reserve("evaluator", SIX, HALF_HOUR)
    budget.reserve("design_audit", SIX, HALF_HOUR)  # ほかの用途の枠は減っていない
    budget.settle(first, Decimal("1.5"), {})
    # 13 - 6 - 1.5 = 5.5 なので、まだ足りない。5.5 ちょうどなら通る。
    with pytest.raises(b.NoBudgetError):
        budget.reserve("evaluator", SIX, HALF_HOUR)
    budget.reserve("evaluator", Decimal("5.5"), HALF_HOUR)


def test_reservation_of_a_dead_process_is_not_given_back(budget: b.Budget, tmp_path: Path) -> None:
    """予約したまま落ちたプロセスの額は、別のプロセスから見ても使用済みのまま。"""
    budget.reserve("evaluator", SIX, HALF_HOUR)
    budget.reserve("evaluator", SIX, HALF_HOUR)
    with pytest.raises(b.NoBudgetError):
        b.Budget(tmp_path, Clock()).reserve("evaluator", SIX, HALF_HOUR)


def test_settling_more_than_reserved_is_recorded_in_full(budget: b.Budget) -> None:
    key = budget.reserve("evaluator", SIX, HALF_HOUR)
    budget.settle(key, Decimal("7.5"), {})
    with pytest.raises(b.NoBudgetError):
        budget.reserve("evaluator", SIX, HALF_HOUR)
    with pytest.raises(b.RecordUnreadableError):
        budget.settle(key, Decimal(1), {})
    with pytest.raises(b.RecordUnreadableError):  # 置き換えに失敗したら、記録を閉じる
        budget.reserve("design_audit", Decimal(1), HALF_HOUR)


def test_rest_of_an_expired_grant_is_not_usable(
    budget: b.Budget, tmp_path: Path, clock: Clock
) -> None:
    _settings(tmp_path, _grant("a", -1, 10, evaluator="50"), _grant("b", 5, 40, evaluator="7"))
    clock.at = T0 + timedelta(days=6)
    budget.reserve("evaluator", SIX, HALF_HOUR)  # a と b のどちらから減ったか分からない
    clock.at = T0 + timedelta(days=11)
    # a の残りは数えない。上の 6 ドルは b から減ったとみなすので、残りは 1 ドル。
    with pytest.raises(b.NoBudgetError):
        budget.reserve("evaluator", SIX, HALF_HOUR)
    budget.reserve("evaluator", Decimal(1), HALF_HOUR)


def test_new_cycle_starts_from_zero(budget: b.Budget, tmp_path: Path, clock: Clock) -> None:
    budget.reserve("evaluator", SIX, HALF_HOUR)
    _settings(tmp_path, _grant("a", -1, 10, evaluator="13"), _grant("b", 10, 40, evaluator="6"))
    clock.at = T0 + timedelta(days=10)
    budget.reserve("evaluator", SIX, HALF_HOUR)


@pytest.mark.parametrize("day", [9.99, 10, 40, -2])
def test_grant_must_last_through_the_run(budget: b.Budget, clock: Clock, day: float) -> None:
    clock.at = T0 + timedelta(days=day)
    with pytest.raises(b.NoBudgetError):
        budget.reserve("evaluator", SIX, HALF_HOUR)


def test_stop_lasts_until_the_grant_expires(budget: b.Budget, tmp_path: Path, clock: Clock) -> None:
    key = budget.reserve("evaluator", Decimal(1), HALF_HOUR)
    budget.settle(key, Decimal(0), {}, stop=True)
    with pytest.raises(b.StoppedError):
        budget.reserve("evaluator", Decimal(1), HALF_HOUR)
    budget.reserve("design_audit", Decimal(1), HALF_HOUR)
    _settings(tmp_path, _grant("a", -1, 10, evaluator="13"), _grant("b", 9, 40, evaluator="6"))
    clock.at = T0 + timedelta(days=9.5)
    with pytest.raises(b.StoppedError):
        budget.reserve("evaluator", Decimal(1), HALF_HOUR)
    clock.at = T0 + timedelta(days=10)
    budget.reserve("evaluator", Decimal(1), HALF_HOUR)


def _append(text: str) -> Callable[[Path], None]:
    def write(folder: Path) -> None:
        with (folder / b.USAGE_NAME).open("a", encoding="utf-8") as handle:
            handle.write(text)

    return write


def _replace(**changes: object) -> Callable[[Path], None]:
    def write(folder: Path) -> None:
        raw = json.loads((folder / b.SETTINGS_NAME).read_text(encoding="utf-8"))
        raw["grants"][0].update(changes)
        (folder / b.SETTINGS_NAME).write_text(json.dumps(raw), encoding="utf-8")

    return write


@pytest.mark.parametrize(
    "damage",
    [
        lambda folder: (folder / b.USAGE_NAME).unlink(),
        lambda folder: (folder / b.SETTINGS_NAME).unlink(),
        _append('{"kind": "reserve"'),
        _append("{}\n"),
        _append("[" * 100_000 + "\n"),
        _append('{"kind": "settle", "id": "none", "usd": "0"}\n'),
        _append('{"kind": "reserve", "id": "x", "use": "evaluator", "usd": "-9", "grants": {}}\n'),
        _replace(id="renamed"),
        _replace(allot={"evaluator": "99", "design_audit": "2"}),
        _replace(usd=100.5),
        _replace(usd="NaN"),
        _replace(expires_at="2099-02-01T00:00:00"),
    ],
)
def test_unreadable_record_or_settings_refuses(
    budget: b.Budget, tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    budget.reserve("evaluator", Decimal(1), HALF_HOUR)
    damage(tmp_path)
    with pytest.raises(b.RecordUnreadableError):
        budget.reserve("evaluator", Decimal(1), HALF_HOUR)


def test_price_is_required_and_cost_is_exact(budget: b.Budget) -> None:
    with pytest.raises(b.NoPriceError):
        budget.price("unknown")
    cost = budget.price("m").cost(
        input_tokens=1_000, output_tokens=20_000, cache_write=100_000, cache_read=500_000
    )
    assert cost == Decimal("0.008") + Decimal("0.8") + Decimal(1) + Decimal("0.1")


def test_parallel_processes_do_not_share_the_same_money(tmp_path: Path) -> None:
    """同時に起動した 8 個のうち、枠に入る 2 個だけが予約できる。"""
    now = datetime.now(UTC)
    grant = _grant("a", 0, 0, evaluator="13")
    grant |= {
        "starts_at": (now - timedelta(days=1)).isoformat(),
        "expires_at": (now + timedelta(days=9)).isoformat(),
    }
    b.init_folder(tmp_path)
    _settings(tmp_path, grant)
    code = (
        "import sys; from datetime import timedelta; from decimal import Decimal\n"
        "from pathlib import Path; from tools.ops.claude_api.budget import *\n"
        "try: Budget(Path(sys.argv[1])).reserve('evaluator', Decimal(6), timedelta(minutes=1))\n"
        "except NoBudgetError: sys.exit(3)\n"
    )
    running = [subprocess.Popen([sys.executable, "-c", code, str(tmp_path)]) for _ in range(8)]
    assert sorted(p.wait(timeout=60) for p in running) == [0, 0, 3, 3, 3, 3, 3, 3]


def test_cli_init_never_overwrites(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = str(tmp_path / "new")
    assert b.main(["status", "--folder", folder]) == 1
    assert b.main(["init", "--folder", folder]) == 0
    _settings(tmp_path / "new", _grant("a", 0, 1, evaluator="5"))
    assert b.main(["init", "--folder", folder]) == 1
    capsys.readouterr()
    assert b.main(["status", "--folder", folder]) == 0
    assert json.loads(capsys.readouterr().out)["uses"]["evaluator"]["open_reservations"] == 0
