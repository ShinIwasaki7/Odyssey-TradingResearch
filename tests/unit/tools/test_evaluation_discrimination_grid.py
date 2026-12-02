"""見分ける力の検査の格子（D31 §3.4 の 37 組と、人間の 2026-12-01 13:14 の決定 = 幾何の下げ方、
2026-12-02 の決定 D31-8 = (a) = 衰えの 2 組を足す）。

格子の定義だけを確かめる（判定は呼ばない）。すべて人工の値。
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest

from tools.evaluation_checks.generator import center_index
from tools.evaluation_checks.grid import (
    DECLINE_FOLDS,
    FREQUENCIES,
    TRIAL_COUNTS,
    V04_SCENARIO_COUNT,
    Group,
    Mode,
    Shape,
    check_baselines,
    decision_grid,
    select_scenarios,
)
from tools.evaluation_checks.judge import load_policy
from tools.evaluation_checks.run import config_document, config_hash

REPO_ROOT = Path(__file__).resolve().parents[3]

#: D31 v0.4 の本番の実行（版管理の外の
#: `checks/evaluation_discrimination/20261201T074043Z_befe1bb8/`）の設定のハッシュと、研究ポリシーの
#: ダイジェスト（D31 §10.2 の表）。
_V04_PRODUCTION_CONFIG_HASH = "befe1bb845470651de816861d4118d6114e7c88ff7941cde5ffd4ae8ea3e864c"
_V04_POLICY_DIGEST = "3aff86c5c46f3848e060dfa2ace1d9971e84146c4c7a84190c28eefb8ef8f663"
#: 足した 2 組（D31-8 = (a)）と、その比べる元。
_ADDED = ("decline-s0.3-f50-t6-fold2", "decline-s0.3-f50-t6-fold4")
_STRONG_BASELINE = "main-s0.3-f50-t6"

_D = Decimal


def test_the_decision_grid_has_37_scenarios_in_four_groups() -> None:
    grid = decision_grid()
    assert len(grid) == 37
    assert Counter(item.group for item in grid) == {
        Group.MAIN: 30,
        Group.DECLINE: 4,
        Group.HIGH_REWARD: 2,
        Group.SPIKE: 1,
    }
    assert [item.index for item in grid] == list(range(37))
    assert len({item.name for item in grid}) == 37
    assert grid == decision_grid()
    check_baselines(grid)


def test_the_first_35_scenarios_are_the_v04_production_run() -> None:
    """前の 35 組の定義・番号（seed の材料）は D31 v0.4 の本番と同じ（設定のハッシュが一致）。"""
    assert V04_SCENARIO_COUNT == 35
    policy = load_policy(REPO_ROOT, 5)
    assert policy.digest == _V04_POLICY_DIGEST
    first = decision_grid()[:V04_SCENARIO_COUNT]
    document = config_document(first, Mode.PRODUCTION, 1000, 0, policy)
    assert config_hash(document) == _V04_PRODUCTION_CONFIG_HASH
    assert [item.name for item in decision_grid()[V04_SCENARIO_COUNT:]] == list(_ADDED)


def test_the_added_declines_start_from_the_strong_baseline() -> None:
    """D31-8 = (a): 合格の多い組（s = 0.3・年 50 回・試行数 6）を元に、変化点 2 か所。"""
    grid = {item.name: item for item in decision_grid()}
    baseline = grid[_STRONG_BASELINE]
    for name, fold in zip(_ADDED, DECLINE_FOLDS, strict=True):
        item = grid[name]
        assert item.group is Group.DECLINE
        assert item.baseline == _STRONG_BASELINE
        assert item.scenario.decline_from_fold == fold
        assert item.index in (35, 36)
        own = item.as_config()
        base = baseline.as_config()
        differing = {key for key in own if own[key] != base[key]}
        assert differing == {"index", "name", "group", "decline_from_fold", "baseline"}


def test_select_scenarios_keeps_the_grid_order_and_indices() -> None:
    chosen = select_scenarios([*reversed(_ADDED), _STRONG_BASELINE])
    assert [item.name for item in chosen] == [_STRONG_BASELINE, *_ADDED]
    assert [item.index for item in chosen] == [28, 35, 36]
    full = {item.name: item for item in decision_grid()}
    assert all(item == full[item.name] for item in chosen)


@pytest.mark.parametrize(
    ("names", "message"),
    [
        ([], "no scenario names"),
        (["nope"], "unknown scenario names"),
        ([_STRONG_BASELINE, _STRONG_BASELINE], "repeated"),
        (list(_ADDED), "baselines are not in the grid"),
    ],
)
def test_select_scenarios_refuses_bad_names(names: list[str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        select_scenarios(names)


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
