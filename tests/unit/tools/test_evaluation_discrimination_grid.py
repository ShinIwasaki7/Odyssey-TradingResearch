"""見分ける力の検査の格子（D31 §3.4 の 35 組と、人間の 2026-12-01 13:14 の決定 = 幾何の下げ方）。

格子の定義だけを確かめる（判定は呼ばない）。すべて人工の値。
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

from tools.evaluation_checks.generator import center_index
from tools.evaluation_checks.grid import (
    DECLINE_FOLDS,
    FREQUENCIES,
    TRIAL_COUNTS,
    Group,
    Mode,
    Shape,
    decision_grid,
)

_D = Decimal


def test_the_decision_grid_has_35_scenarios_in_four_groups() -> None:
    grid = decision_grid()
    assert len(grid) == 35
    assert Counter(item.group for item in grid) == {
        Group.MAIN: 30,
        Group.DECLINE: 2,
        Group.HIGH_REWARD: 2,
        Group.SPIKE: 1,
    }
    assert [item.index for item in grid] == list(range(35))
    assert len({item.name for item in grid}) == 35
    assert grid == decision_grid()


def test_the_main_grid_crosses_five_edges_three_frequencies_and_two_trial_counts() -> None:
    main = [item for item in decision_grid() if item.group is Group.MAIN]
    found = {
        (item.level.token, item.scenario.trades_per_year, item.scenario.trial_count)
        for item in main
    }
    assert found == {
        (level, frequency, trials)
        for level in ("none", "cost", "s0.1", "s0.2", "s0.3")
        for frequency in FREQUENCIES
        for trials in TRIAL_COUNTS
    }
    assert FREQUENCIES == (_D(3), _D(12), _D(50))
    assert TRIAL_COUNTS == (6, 20)
    for item in main:
        scenario = item.scenario
        assert scenario.reward_risk == _D(1)
        assert scenario.shared_ratio == _D("0.5")
        assert scenario.decline_from_fold is None
        assert item.shape is Shape.SMOOTH
        expected_cost = _D("0.05") if item.level.token == "cost" else _D(0)
        assert scenario.cost == expected_cost


def test_smooth_edges_fall_geometrically_by_0_7_per_step() -> None:
    """人間の決定（幾何）: 中央の優位性 × 0.7 の段数乗。全試行の優位性が 0 以上。"""
    for item in decision_grid():
        if item.shape is not Shape.SMOOTH:
            continue
        edges = item.scenario.trial_edges
        middle = center_index(len(edges))
        for index, edge in enumerate(edges):
            assert edge == item.level.edge * _D("0.7") ** abs(index - middle)
            assert edge >= 0
    twenty = next(item for item in decision_grid() if item.name == "main-s0.3-f12-t20")
    assert twenty.center_edge == _D("0.3")
    assert twenty.scenario.trial_edges[0] == _D("0.3") * _D("0.7") ** 9
    assert twenty.scenario.trial_edges[-1] == _D("0.3") * _D("0.7") ** 10


def test_the_side_groups_follow_section_3_4() -> None:
    grid = {item.name: item for item in decision_grid()}
    for fold in DECLINE_FOLDS:
        item = grid[f"decline-fold{fold}"]
        assert item.scenario.decline_from_fold == fold
        assert item.baseline == "main-s0.2-f12-t6"
        assert item.center_edge == _D("0.2")
        assert item.scenario.trades_per_year == _D(12)
        assert item.scenario.trial_count == 6
    assert DECLINE_FOLDS == (2, 4)
    for token, edge in (("none", _D(0)), ("s0.2", _D("0.2"))):
        item = grid[f"rr3-{token}"]
        assert item.scenario.reward_risk == _D(3)
        assert item.center_edge == edge
        assert item.scenario.cost == _D(0)
        assert item.scenario.trial_count == 6
    spike = grid["spike-s0.2"]
    assert spike.shape is Shape.SPIKE
    assert spike.scenario.trial_edges == (_D(0), _D(0), _D("0.2"), _D(0), _D(0), _D(0))


def test_the_modes_are_200_and_1000_replicates() -> None:
    assert Mode.PILOT.value == 200
    assert Mode.PRODUCTION.value == 1000


def test_as_config_holds_only_plain_values() -> None:
    for item in decision_grid():
        config = item.as_config()
        assert config["name"] == item.name
        assert config["index"] == item.index
        for value in config.values():
            assert value is None or isinstance(value, (str, int, list))
