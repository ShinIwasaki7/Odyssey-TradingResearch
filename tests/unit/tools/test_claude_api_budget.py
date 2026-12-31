"""月間 API クレジットの枠と使用額の記録（D69 第3.1節・第3.2節）。額・期間・料金はすべて架空。"""

from __future__ import annotations

import json
import random
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tools.ops.claude_api import budget as b
from tools.ops.claude_api import design_audit, evaluator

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
    budget.reserve("evaluator", SIX, HALF_HOUR)  # 確定していないので、どちらから減ったか言えない
    clock.at = T0 + timedelta(days=11)
    # a の残りは数えない。上の 6 ドルは b から減ったかもしれないので、残りは 1 ドル。
    with pytest.raises(b.NoBudgetError):
        budget.reserve("evaluator", SIX, HALF_HOUR)
    budget.reserve("evaluator", Decimal(1), HALF_HOUR)


def test_new_cycle_starts_from_zero(budget: b.Budget, tmp_path: Path, clock: Clock) -> None:
    budget.reserve("evaluator", SIX, HALF_HOUR)
    _settings(tmp_path, _grant("a", -1, 10, evaluator="13"), _grant("b", 10, 40, evaluator="6"))
    clock.at = T0 + timedelta(days=10)
    budget.reserve("evaluator", SIX, HALF_HOUR)


def _available(budget: b.Budget, use: str = "evaluator") -> Decimal:
    uses: Any = budget.status()["uses"]
    return Decimal(uses[use]["available_usd"])


def _spend(budget: b.Budget, use: str, usd: str, reserved: str | None = None) -> None:
    budget.settle(budget.reserve(use, Decimal(reserved or usd), HALF_HOUR), Decimal(usd), {})


A = _grant("a", -1, 10, evaluator="13", design_audit="6")
B = _grant("b", -1, 40, evaluator="20", design_audit="8")


@pytest.fixture
def two(budget: b.Budget, tmp_path: Path) -> b.Budget:
    """先に失効する a と、後に失効する b が、どちらも使える。"""
    _settings(tmp_path, B, A)
    return budget


@pytest.mark.parametrize("settings", [(B, A), (B,)], ids=["失効した付与を残す", "消す"])
def test_spending_paid_by_the_expired_grant_is_not_taken_from_the_next(
    two: b.Budget, tmp_path: Path, clock: Clock, settings: tuple[dict[str, Any], ...]
) -> None:
    _spend(two, "evaluator", "10")
    _spend(two, "design_audit", "2")
    assert (_available(two), _available(two, "design_audit")) == (Decimal(23), Decimal(12))
    _spend(two, "evaluator", "7")  # a の枠の残り 3 を超えた 4 は、b の枠から
    clock.at = T0 + timedelta(days=11)
    _settings(tmp_path, *settings)
    assert (_available(two), _available(two, "design_audit")) == (Decimal(16), Decimal(8))


def test_open_reservation_is_taken_from_the_next_grant(two: b.Budget, clock: Clock) -> None:
    two.reserve("evaluator", SIX, HALF_HOUR)
    clock.at = T0 + timedelta(days=11)
    assert _available(two) == 14


def test_grant_that_expired_before_settling_is_not_assumed_to_have_paid(
    two: b.Budget, clock: Clock
) -> None:
    clock.at = T0 + timedelta(days=9.99)
    key = two.reserve("design_audit", SIX, timedelta(hours=25))
    clock.at = T0 + timedelta(days=11)
    two.settle(key, Decimal(5), {})
    assert _available(two, "design_audit") == 3


@pytest.mark.parametrize("next_starts", [-1, 10], ids=["重なる付与", "失効と同時に始まる付与"])
@pytest.mark.parametrize(("early", "left"), [(timedelta(minutes=1), 20), (timedelta(0), 15)])
def test_spending_settled_within_a_day_of_expiry_is_taken_from_the_next(
    budget: b.Budget, tmp_path: Path, clock: Clock, next_starts: int, early: timedelta, left: int
) -> None:
    """残高は遅れて減ることがある。期限のちょうど 24 時間前の確定から、残る付与から引く。"""
    _settings(tmp_path, A, _grant("b", next_starts, 40, evaluator="20"))
    clock.at = T0 + timedelta(days=9) - early
    _spend(budget, "evaluator", "5")
    clock.at = T0 + timedelta(days=11)
    assert _available(budget) == left


def test_open_reservation_just_before_expiry_is_taken_from_the_next(
    budget: b.Budget, tmp_path: Path, clock: Clock
) -> None:
    _settings(tmp_path, A, _grant("b", 10, 40, evaluator="20"))
    clock.at = T0 + timedelta(days=9.5)
    budget.reserve("evaluator", SIX, HALF_HOUR)
    clock.at = T0 + timedelta(days=11)
    assert _available(budget) == 14


def test_longest_run_covers_every_caller() -> None:
    longest = max(design_audit.BATCH_LASTS, timedelta(seconds=evaluator.RUN_SECONDS))
    assert longest <= b.LONGEST_RUN


@pytest.mark.parametrize("next_starts", [10, 1], ids=["失効と同時に始まる", "実行の途中に始まる"])
def test_old_reservation_is_paid_by_the_last_grant_it_could_use(
    budget: b.Budget, tmp_path: Path, clock: Clock, next_starts: int
) -> None:
    """予約した時の付与が a だけなら、確定しなくても、失効の後に確定しても、a から払った。"""
    _settings(tmp_path, A, _grant("b", next_starts, 40, evaluator="20"))
    budget.reserve("evaluator", SIX, HALF_HOUR)
    late = budget.reserve("evaluator", Decimal(5), HALF_HOUR)
    clock.at = T0 + timedelta(days=11)
    assert _available(budget) == 20
    budget.settle(late, Decimal(5), {})
    assert _available(budget) == 20


def test_long_run_does_not_count_a_grant_that_expires_during_it(
    two: b.Budget, clock: Clock
) -> None:
    _spend(two, "design_audit", "5")
    clock.at = T0 + timedelta(days=9.5)
    # 25 時間の点検には b の枠 8 だけが使える。a から払った 5 は引かない。
    with pytest.raises(b.NoBudgetError):
        two.reserve("design_audit", Decimal("8.01"), timedelta(hours=25))
    two.reserve("design_audit", Decimal(8), timedelta(hours=25))


def test_overspending_of_one_use_is_not_available_to_the_other(
    two: b.Budget, tmp_path: Path, clock: Clock
) -> None:
    _spend(two, "evaluator", "35", reserved="33")  # 枠の合計 33 を 2 超えた
    assert (_available(two), _available(two, "design_audit")) == (Decimal(-2), Decimal(12))
    clock.at = T0 + timedelta(days=11)
    assert (_available(two), _available(two, "design_audit")) == (Decimal(-2), Decimal(6))


def test_overspending_before_the_next_grant_started_uses_up_the_first(
    budget: b.Budget, tmp_path: Path, clock: Clock
) -> None:
    """a だけのときに評価担当が 2 超えた分は a から減ったので、点検が a から払えたのは 4 だけ。"""
    _spend(budget, "evaluator", "15", reserved="13")
    late = _grant("b", 5, 40, evaluator="20", design_audit="8")
    _settings(tmp_path, A, late)
    clock.at = T0 + timedelta(days=6)
    _spend(budget, "design_audit", "6")
    clock.at = T0 + timedelta(days=11)
    assert (_available(budget), _available(budget, "design_audit")) == (Decimal(20), Decimal(6))


def test_overspending_may_be_paid_by_a_grant_that_started_during_the_run(
    budget: b.Budget, tmp_path: Path, clock: Clock
) -> None:
    _settings(tmp_path, A, _grant("b", 5, 40, evaluator="20"))
    clock.at = T0 + timedelta(days=5) - timedelta(minutes=10)
    key = budget.reserve("evaluator", Decimal(13), HALF_HOUR)  # 記録に載るのは a だけ
    clock.at += timedelta(minutes=20)
    budget.settle(key, Decimal(15), {})
    clock.at = T0 + timedelta(days=11)
    assert _available(budget) == 18


def test_overspending_in_an_old_cycle_does_not_reduce_later_grants(
    budget: b.Budget, tmp_path: Path, clock: Clock
) -> None:
    _spend(budget, "evaluator", "15", reserved="13")  # a だけのときに、枠を 2 超えた
    later = [_grant("b", 11, 20, evaluator="20"), _grant("c", 11, 40, evaluator="20")]
    _settings(tmp_path, *later)
    clock.at = T0 + timedelta(days=12)
    _spend(budget, "evaluator", "6")
    clock.at = T0 + timedelta(days=21)
    assert _available(budget) == 20


def test_spending_near_an_old_expiry_does_not_reduce_the_grant_after_next(
    budget: b.Budget, tmp_path: Path, clock: Clock
) -> None:
    """a の失効の直前に使った 5 は a か b から減った。b も失効した後は、c から引かない。"""
    later = [_grant("b", 10, 20, evaluator="20"), _grant("c", 15, 40, evaluator="20")]
    _settings(tmp_path, A, *later)
    clock.at = T0 + timedelta(days=9.5)
    _spend(budget, "evaluator", "5")
    clock.at = T0 + timedelta(days=16)
    _spend(budget, "evaluator", "6")
    clock.at = T0 + timedelta(days=21)
    assert _available(budget) == 20


def test_unclear_old_spending_uses_up_the_later_grant_first(
    budget: b.Budget, tmp_path: Path, clock: Clock
) -> None:
    """a の失効の直前の 5 が b から減っていれば、b の枠 20 を使った次の行の 5 は c から減る。"""
    later = [_grant("b", 10, 20, evaluator="20"), _grant("c", 15, 40, evaluator="20")]
    _settings(tmp_path, A, *later)
    clock.at = T0 + timedelta(days=9.5)
    _spend(budget, "evaluator", "5")
    clock.at = T0 + timedelta(days=16)
    _spend(budget, "evaluator", "20")
    clock.at = T0 + timedelta(days=21)
    assert _available(budget) == 15


def test_unclear_old_spending_may_use_the_share_of_another_use(
    budget: b.Budget, tmp_path: Path, clock: Clock
) -> None:
    """a の失効の直前の点検 7 が b から減れば、b の残りは 4。次の評価 10 のうち 6 は c から減る。"""
    _settings(
        tmp_path,
        _grant("a", 0, 3, design_audit="7"),
        _grant("b", 2, 10, evaluator="10", design_audit="1"),
        _grant("c", 5, 20, evaluator="20"),
    )
    clock.at = T0 + timedelta(days=1.5)
    key = budget.reserve("design_audit", Decimal(7), timedelta(hours=25))
    clock.at = T0 + timedelta(days=2.5)
    budget.settle(key, Decimal(7), {})
    clock.at = T0 + timedelta(days=6)
    _spend(budget, "evaluator", "10")
    clock.at = T0 + timedelta(days=11)
    assert _available(budget) == 14


def test_old_spending_that_ended_first_is_assigned_first(
    budget: b.Budget, tmp_path: Path, clock: Clock
) -> None:
    """b が始まる前に終わった 4 は、必ず a から減る。a の枠 10 の残り 6 を超えた 2 は b から。"""
    _settings(
        tmp_path,
        _grant("a", -1, 10, evaluator="10"),
        _grant("b", 2, 20, evaluator="20"),
        _grant("c", 5, 40, evaluator="20"),
    )
    long = budget.reserve("evaluator", Decimal(8), timedelta(hours=25))
    clock.at = T0 + timedelta(days=0.5)
    _spend(budget, "evaluator", "4", reserved="2")
    clock.at = T0 + timedelta(days=1)
    budget.settle(long, Decimal(8), {})
    clock.at = T0 + timedelta(days=6)
    _spend(budget, "evaluator", "20")
    clock.at = T0 + timedelta(days=21)
    assert _available(budget) == 18


def test_changed_allotment_is_applied_to_past_spending(
    two: b.Budget, tmp_path: Path, clock: Clock
) -> None:
    _spend(two, "evaluator", "13")
    _settings(tmp_path, B, _grant("a", -1, 10, evaluator="3", design_audit="16"))
    _spend(two, "design_audit", "16")  # この行に、新しい分け方が写る
    clock.at = T0 + timedelta(days=11)
    # a から払ったのは、評価担当 3 と点検 16 の合計 19 まで。評価担当の残り 10 は b から。
    assert (_available(two), _available(two, "design_audit")) == (Decimal(10), Decimal(8))


def _strip_new_field(folder: Path, *, settled_at: bool = True) -> None:
    path = folder / b.USAGE_NAME
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    for row in rows:
        row.pop("terms", None)
        if row["kind"] == "settle" and not settled_at:
            del row["at"]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_rows_written_before_the_fix_are_read_and_counted_safely(
    two: b.Budget, tmp_path: Path, clock: Clock
) -> None:
    _spend(two, "evaluator", "10")
    _strip_new_field(tmp_path)
    assert _available(two) == 23
    clock.at = T0 + timedelta(days=11)
    assert _available(two) == 10  # a の枠が記録に無いので、今までどおり全部を b から引く
    clock.at = T0 + timedelta(days=9)
    _spend(two, "design_audit", "1")  # a が使えるうちに 1 回予約すれば、前の行も数え直せる
    clock.at = T0 + timedelta(days=11)
    assert _available(two) == 20


def test_settle_row_added_by_hand_without_a_time_is_counted_safely(
    two: b.Budget, tmp_path: Path, clock: Clock
) -> None:
    _spend(two, "evaluator", "10")
    _strip_new_field(tmp_path, settled_at=False)
    _spend(two, "design_audit", "1")
    clock.at = T0 + timedelta(days=11)
    assert _available(two) == 10


@pytest.mark.parametrize("seed", range(24))
def test_never_more_than_the_real_balance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    """期限の早い付与から減る残高を別に計算し、どの時点でも、使える額がそれを超えないこと。

    残高は、使ってから 24 時間までの遅れで減る。まだ減っていない分も、減った後の残高と比べる。
    期間の重なる 5 つの付与・設定に足すのが遅れた付与・写しの無い行・2 つの用途・
    予約を超えた実額・確定しない予約・分け方の変更・失効した付与の削除を、乱数で混ぜる。
    """
    monkeypatch.setattr("os.fsync", lambda fd: None)  # 速くするためだけ
    rng = random.Random(seed)
    clock = Clock()
    b.init_folder(tmp_path)
    budget = b.Budget(tmp_path, clock)
    names = ("evaluator", "design_audit")

    def grant(name: str, start: float, end: float) -> dict[str, Any]:
        raw = _grant(name, 0, 0, **{use: str(rng.randint(0, 20)) for use in names})
        raw["starts_at"] = (T0 + timedelta(days=start)).isoformat()
        raw["expires_at"] = (T0 + timedelta(days=end)).isoformat()
        raw["usd"] = str(sum(int(v) for v in raw["allot"].values()))
        return raw

    ends = [rng.uniform(5 * n - 1, 5 * n + 3) for n in range(1, 6)]
    starts = [0.0, *(max(0.0, end - rng.uniform(5, 12)) for end in ends[1:])]
    grants = sorted(
        (grant(*one) for one in zip("abcde", starts, ends, strict=True)),
        key=lambda g: g["expires_at"],
    )
    listed_from = {g["id"]: T0 + timedelta(days=rng.choice([0, 0, 3, 9, 15])) for g in grants}
    balance = {g["id"]: Decimal(g["usd"]) for g in grants}

    def live(at: datetime) -> list[str]:
        return [
            g["id"]
            for g in grants
            if datetime.fromisoformat(g["starts_at"])
            <= at
            < datetime.fromisoformat(g["expires_at"])
        ]

    waiting: list[tuple[datetime, Decimal]] = []

    def post(until: datetime, funds: dict[str, Decimal]) -> list[tuple[datetime, Decimal]]:
        """``until`` までに減る分を ``funds`` から引き、残りを返す。"""
        for at, usd in sorted(one for one in waiting if one[0] <= until):
            for name in live(at):  # 期限の早い順
                part = min(usd, funds[name])
                funds[name] -= part
                usd -= part
        return [one for one in waiting if one[0] > until]

    for _ in range(60):
        clock.at += timedelta(hours=rng.uniform(1, 20))
        if rng.random() < 0.1:
            one = rng.choice(grants)
            share = rng.randint(0, int(one["usd"]))
            one["allot"] = {names[0]: str(share), names[1]: str(int(one["usd"]) - share)}
        listed = [g for g in grants if listed_from[g["id"]] <= clock.at]
        _settings(tmp_path, *listed)
        if rng.random() < 0.02:
            _strip_new_field(tmp_path)
        kept = [g for g in listed if datetime.fromisoformat(g["expires_at"]) > clock.at]
        shown = budget.status()["uses"]
        _settings(tmp_path, *kept)
        assert isinstance(shown, dict)
        assert budget.status()["uses"] == (shown if kept else {})
        lasts = timedelta(hours=rng.choice([0.5, 25]))
        waiting = post(clock.at, balance)
        after = dict(balance)
        post(clock.at + timedelta(days=9), after)
        settings = b.parse_settings((tmp_path / b.SETTINGS_NAME).read_text(encoding="utf-8"))
        usage = b._parse_usage((tmp_path / b.USAGE_NAME).read_text(encoding="utf-8"))
        for span in (timedelta(0), lasts):
            both = set(live(clock.at)) & set(live(clock.at + span)) & {g["id"] for g in kept}
            real = sum((after[name] for name in both), Decimal(0))
            for use in names:
                assert budget._available(settings, usage, use, clock.at, span) <= real
        usd = Decimal(rng.randint(1, 8))
        try:
            key = budget.reserve(rng.choice(names), usd, lasts)
        except b.NoBudgetError:
            continue
        end = clock.at + lasts * rng.random()
        paid = Decimal(0)
        for moment in sorted(clock.at + (end - clock.at) * rng.random() for _ in range(2)):
            part = usd * Decimal(rng.randint(0, 6)) / 8
            waiting.append((moment + timedelta(hours=24) * rng.random(), part))
            paid += part
        if rng.random() < 0.2 and paid <= usd:
            continue  # 確定しないまま残る
        clock.at = end
        budget.settle(key, paid, {})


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
