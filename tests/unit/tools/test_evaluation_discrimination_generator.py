"""見分ける力の検査の生成器（D31 §3。受入テスト DC-6・DC-7）。

値はすべて人工で、本物の成績・取引・相場の値は読まない。研究ポリシー第 5 版のファイルは評価範囲と
fold の決め方を取るためだけに読む。
"""

from __future__ import annotations

import random
from decimal import Decimal
from pathlib import Path

import pytest

from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.domain.search import EvaluationStandardV5
from odyssey_fx.evaluation.domain.splits import Fold, generate_folds
from tools.evaluation_checks.generator import (
    DAY_END_HOUR,
    SYNTHETIC_DATE_LIMIT,
    DecayForm,
    Scenario,
    SyntheticCalendar,
    SyntheticRangeError,
    SyntheticTrade,
    center_index,
    generate_trades,
    smooth_edges,
    spike_edges,
    win_probability,
)
from tools.evaluation_checks.judge import load_policy

REPO_ROOT = Path(__file__).resolve().parents[3]
_D = Decimal


@pytest.fixture(scope="module")
def standard() -> EvaluationStandardV5:
    return load_policy(REPO_ROOT, 5).standard


def _boundaries(folds: tuple[Fold, ...]) -> list[UtcTime]:
    return [
        moment
        for fold in folds
        for moment in (fold.train.start, fold.train.end, fold.validation.start, fold.validation.end)
    ]


def _scenario(**changes: object) -> Scenario:
    fields: dict[str, object] = {
        "name": "generator",
        "trial_edges": (_D("0.2"), _D("0.2")),
        "reward_risk": _D("1"),
        "cost": _D("0"),
        "trades_per_year": _D("120"),
        "shared_ratio": _D("0.5"),
    }
    fields.update(changes)
    return Scenario(**fields)  # type: ignore[arg-type]


def _generate(
    standard: EvaluationStandardV5, scenario: Scenario, seed: int, *, change: UtcTime | None = None
) -> tuple[tuple[SyntheticTrade, ...], ...]:
    folds = generate_folds(standard.split)
    return generate_trades(
        scenario,
        SyntheticCalendar.of(standard.split.range),
        boundaries=_boundaries(folds),
        change_point=change,
        rng=random.Random(seed),
    )


# --- 勝ちの確率と格子の形 -------------------------------------------------------------


@pytest.mark.parametrize(
    ("edge", "reward_risk", "expected"),
    [
        ("0", "1", 0.5),
        ("0", "3", 0.25),
        # D31 §3.1 の例: b = 1・p = 0.6 なら s ≈ 0.2041、b = 3・p = 0.3 なら s ≈ 0.1091。
        ("0.20412414523193150818", "1", 0.6),
        ("0.10910894511799619063", "3", 0.3),
    ],
)
def test_win_probability_inverts_the_sharpe_ratio_per_trade(
    edge: str, reward_risk: str, expected: float
) -> None:
    assert win_probability(_D(edge), _D(reward_risk)) == pytest.approx(expected, abs=1e-12)


def test_win_probability_rejects_values_outside_the_model() -> None:
    with pytest.raises(ValueError):
        win_probability(_D("0.2"), _D("0"))
    with pytest.raises(ValueError):
        win_probability(_D("11"), _D("1"))


def test_smooth_edges_lower_the_edge_step_by_step_from_the_center() -> None:
    assert center_index(6) == 2
    assert center_index(1) == 0
    linear = smooth_edges(_D("0.2"), 6, step=_D("0.3"), form=DecayForm.LINEAR)
    assert linear == (_D("0.08"), _D("0.14"), _D("0.2"), _D("0.14"), _D("0.08"), _D("0.02"))
    geometric = smooth_edges(_D("0.2"), 6, step=_D("0.3"), form=DecayForm.GEOMETRIC)
    assert geometric == (
        _D("0.098"),
        _D("0.14"),
        _D("0.2"),
        _D("0.14"),
        _D("0.098"),
        _D("0.0686"),
    )
    assert spike_edges(_D("0.2"), 5) == (_D("0"), _D("0"), _D("0.2"), _D("0"), _D("0"))


# --- DC-6: 勝ちの割合と共有の割合が設定の値に近い ---------------------------------------


def test_dc6_win_rate_shared_ratio_and_frequency_follow_the_settings(
    standard: EvaluationStandardV5,
) -> None:
    scenario = _scenario()
    expected_p = win_probability(_D("0.2"), _D("1"))
    calendar = SyntheticCalendar.of(standard.split.range)
    years = len(calendar.ends) / 260
    wins = 0
    shared = 0
    total = 0
    for seed in range(5):
        trials = _generate(standard, scenario, seed)
        assert len(trials) == 2
        for trades in trials:
            total += len(trades)
            wins += sum(1 for item in trades if item.win)
            shared += sum(1 for item in trades if item.shared)
        # 共有の取引は、勝ちの確率が同じ試行の間で勝ち負けがそろう（同じ `u` を使う）。
        first = {item.entry_day: item.win for item in trials[0] if item.shared}
        second = {item.entry_day: item.win for item in trials[1] if item.shared}
        common = set(first) & set(second)
        assert common
        assert all(first[day] == second[day] for day in common)
    # 許す幅は固定（約 8,000 件で、割合の標準誤差は約 0.006）。
    assert wins / total == pytest.approx(expected_p, abs=0.02)
    assert shared / total == pytest.approx(0.5, abs=0.03)
    # 区間の境目をまたぐ取引を捨てる分（境目の前の 2 日）だけ少し下がる。
    per_year = total / (5 * 2 * years)
    assert 0.9 * 120 <= per_year <= 1.03 * 120


def test_dc6_outcomes_are_plus_b_or_minus_one_less_the_cost(
    standard: EvaluationStandardV5,
) -> None:
    trials = _generate(standard, _scenario(reward_risk=_D("3"), cost=_D("0.05")), 1)
    values = {item.outcome_r for trades in trials for item in trades}
    assert values == {_D("2.95"), _D("-1.05")}


def test_trades_never_cross_a_run_boundary(standard: EvaluationStandardV5) -> None:
    folds = generate_folds(standard.split)
    calendar = SyntheticCalendar.of(standard.split.range)
    marks = [item.value for item in _boundaries(folds)]
    for trades in _generate(standard, _scenario(trades_per_year=_D("200")), 3):
        for item in trades:
            assert item.exit_day == item.entry_day + 2
            entry, closing = calendar.ends[item.entry_day].value, calendar.ends[item.exit_day].value
            assert not any(entry < mark < closing for mark in marks)


def test_the_same_seed_gives_the_same_trades(standard: EvaluationStandardV5) -> None:
    scenario = _scenario()
    assert _generate(standard, scenario, 7) == _generate(standard, scenario, 7)
    assert _generate(standard, scenario, 7) != _generate(standard, scenario, 8)


def test_the_edge_vanishes_after_the_change_point(standard: EvaluationStandardV5) -> None:
    folds = generate_folds(standard.split)
    change = folds[2].validation.start
    calendar = SyntheticCalendar.of(standard.split.range)
    scenario = _scenario(trial_edges=(_D("1"),), trades_per_year=_D("200"))
    before = after = before_wins = after_wins = 0
    for seed in range(3):
        for item in _generate(standard, scenario, seed, change=change)[0]:
            if calendar.ends[item.entry_day] >= change:
                after += 1
                after_wins += item.win
            else:
                before += 1
                before_wins += item.win
    assert before_wins / before == pytest.approx(win_probability(_D("1"), _D("1")), abs=0.03)
    assert after_wins / after == pytest.approx(0.5, abs=0.04)


def test_no_trades_when_the_frequency_is_zero(standard: EvaluationStandardV5) -> None:
    assert _generate(standard, _scenario(trades_per_year=_D("0")), 0) == ((), ())


def test_scenario_rejects_values_outside_the_model() -> None:
    with pytest.raises(ValueError):
        _scenario(trial_edges=())
    with pytest.raises(ValueError):
        _scenario(shared_ratio=_D("1.5"))
    with pytest.raises(ValueError):
        _scenario(cost=_D("-0.1"))
    with pytest.raises(ValueError):
        _scenario(trades_per_year=_D("261"))


# --- DC-7: 評価範囲の外（2024 年以降を含む）の日付を作らない --------------------------------


def test_dc7_synthetic_days_stay_inside_the_evaluation_range(
    standard: EvaluationStandardV5,
) -> None:
    evaluation_range = standard.split.range
    calendar = SyntheticCalendar.of(evaluation_range)
    assert calendar.ends
    for end in calendar.ends:
        assert evaluation_range.start < end <= evaluation_range.end
        assert end < SYNTHETIC_DATE_LIMIT
        assert end.value.weekday() < 5
        assert end.value.hour == DAY_END_HOUR


def test_dc7_a_range_reaching_2024_is_refused() -> None:
    reaching = Interval(
        start=UtcTime.parse("2023-06-01T00:00:00Z"), end=UtcTime.parse("2024-01-02T00:00:00Z")
    )
    with pytest.raises(SyntheticRangeError):
        SyntheticCalendar.of(reaching)


def test_dc7_an_interval_outside_the_evaluation_range_is_refused(
    standard: EvaluationStandardV5,
) -> None:
    calendar = SyntheticCalendar.of(standard.split.range)
    outside = Interval(start=standard.split.range.start, end=UtcTime.parse("2024-01-05T00:00:00Z"))
    with pytest.raises(SyntheticRangeError):
        calendar.indices(outside)
    before = Interval(start=UtcTime.parse("2016-01-04T00:00:00Z"), end=standard.split.range.end)
    with pytest.raises(SyntheticRangeError):
        calendar.indices(before)


def test_dc7_a_boundary_in_2024_is_refused(standard: EvaluationStandardV5) -> None:
    with pytest.raises(SyntheticRangeError):
        generate_trades(
            _scenario(),
            SyntheticCalendar.of(standard.split.range),
            boundaries=[UtcTime.parse("2024-02-01T00:00:00Z")],
            change_point=None,
            rng=random.Random(0),
        )
