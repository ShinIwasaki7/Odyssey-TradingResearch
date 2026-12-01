"""見分ける力の検査の要約（D31 §4.1。受入テスト DC-11 と §3.6 の参照値）。

要約の割合とウィルソンの幅を、手で数えた小さな例と照合する。繰り返しの行は人工の行を手で作る
（判定は呼ばない）。
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from odyssey_fx.evaluation.domain.search import EvaluationStandardV5
from tools.evaluation_checks.grid import Mode, decision_grid
from tools.evaluation_checks.judge import ReplicateRecord, load_policy, verdict_hash
from tools.evaluation_checks.summary import (
    build_summary,
    expected_validation_trades,
    net_edge,
    reference_power,
    validation_days,
    wilson_interval,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
_D = Decimal


@pytest.fixture(scope="module")
def standard() -> EvaluationStandardV5:
    return load_policy(REPO_ROOT, 5).standard


# --- DC-11: ウィルソンの幅 ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("successes", "total", "low", "high"),
    [
        # 別の解き方で求めた値: 区間の端は (p̂ − π)² = z²π(1 − π)/n の 2 つの根
        # （z = 1.959963984540054、40 桁の十進数で計算して 6 桁に丸めた）。
        (3, 10, 0.107791, 0.603222),
        (0, 10, 0.0, 0.277533),
        (10, 10, 0.722467, 1.0),
        (50, 1000, 0.038130, 0.065314),
    ],
)
def test_dc11_wilson_interval_matches_hand_computed_values(
    successes: int, total: int, low: float, high: float
) -> None:
    found = wilson_interval(successes, total)
    assert found == pytest.approx((low, high), abs=1e-6)


def test_wilson_interval_rejects_impossible_counts() -> None:
    assert wilson_interval(0, 0) == (0.0, 1.0)
    for successes, total in ((-1, 3), (4, 3), (True, 3)):
        with pytest.raises(ValueError):
            wilson_interval(successes, total)


def _record(name: str, replicate: int, verdict: str, **kwargs: object) -> ReplicateRecord:
    values: dict[str, object] = {
        "scenario": name,
        "replicate": replicate,
        "seed": replicate,
        "combined_verdict": verdict,
        "standard_verdict": verdict,
        "candidate_verdict": verdict,
        "profitability": "MET",
        "evidence": "SUFFICIENT",
        "hold": None,
        "failed_conditions": (),
        "shortfalls": (),
        "deflated_probability": None,
        "path_net_return": None,
        "validation_trades": 10,
        "selected_trials": (0, 0, 0, 0, 0),
    }
    values.update(kwargs)
    return ReplicateRecord(**values)  # type: ignore[arg-type]


def test_dc11_summary_counts_match_a_hand_counted_example(
    standard: EvaluationStandardV5,
) -> None:
    grid = {item.name: item for item in decision_grid()}
    chosen = [grid["main-s0.2-f12-t6"], grid["decline-fold4"]]
    base = [
        _record("main-s0.2-f12-t6", 0, "MEETS_STANDARD"),
        _record("main-s0.2-f12-t6", 1, "MEETS_STANDARD"),
        _record("main-s0.2-f12-t6", 2, "MEETS_STANDARD"),
        _record(
            "main-s0.2-f12-t6",
            3,
            "BELOW_STANDARD",
            failed_conditions=("PATH_AGGREGATE:NET_RETURN_RATE", "PATH_AGGREGATE:PROFIT_FACTOR"),
        ),
        _record(
            "main-s0.2-f12-t6",
            4,
            "INSUFFICIENT_EVIDENCE",
            hold=True,
            shortfalls=("TOTAL_TRADES_BELOW",),
        ),
    ]
    decline = [
        _record("decline-fold4", 0, "MEETS_STANDARD"),
        _record(
            "decline-fold4",
            1,
            "BELOW_STANDARD",
            failed_conditions=("PATH_AGGREGATE:PROFIT_FACTOR",),
        ),
        _record("decline-fold4", 2, "INCOMPLETE"),
        _record("decline-fold4", 3, "INSUFFICIENT_EVIDENCE", hold=False),
    ]
    summary = build_summary(
        chosen,
        {"main-s0.2-f12-t6": base, "decline-fold4": decline},
        standard=standard,
        mode=Mode.PILOT,
        replicates=5,
        base_seed=0,
        policy={"id": "research_policy", "version": 5, "digest": "x"},
        config_hash="0" * 64,
    )
    scenarios = summary["scenarios"]
    assert isinstance(scenarios, list)
    first, second = scenarios
    assert first["verdicts"] == {
        "MEETS_STANDARD": 3,
        "BELOW_STANDARD": 1,
        "INSUFFICIENT_EVIDENCE": 1,
        "INCOMPLETE": 0,
    }
    assert first["pass"]["count"] == 3
    assert first["pass"]["rate"] == pytest.approx(0.6)
    assert (first["pass"]["low"], first["pass"]["high"]) == pytest.approx(wilson_interval(3, 5))
    assert first["hold"] == {"count": 1, "rate": pytest.approx(0.2)}
    assert first["failed_conditions"] == {
        "PATH_AGGREGATE:NET_RETURN_RATE": 1,
        "PATH_AGGREGATE:PROFIT_FACTOR": 1,
    }
    assert first["shortfalls"] == {"TOTAL_TRADES_BELOW": 1}
    assert first["verdict_hash"] == verdict_hash(base)
    assert second["verdicts"]["INCOMPLETE"] == 1
    assert second["pass"]["rate"] == pytest.approx(0.25)
    assert second["hold"]["count"] == 0
    assert second["reference"] is None
    assert first["reference"] == pytest.approx(0.448, abs=0.005)
    declines = summary["declines"]
    assert isinstance(declines, list)
    (decline_entry,) = declines
    assert decline_entry["baseline"] == "main-s0.2-f12-t6"
    assert decline_entry["difference"] == pytest.approx(0.25 - 0.6)
    assert summary["verdict_hash"] == verdict_hash(base + decline)
    assert summary["replicates_per_scenario"] == 5


def test_summary_requires_every_scenario_and_the_baseline(
    standard: EvaluationStandardV5,
) -> None:
    grid = {item.name: item for item in decision_grid()}
    kwargs: dict[str, object] = {
        "standard": standard,
        "mode": Mode.PILOT,
        "replicates": 1,
        "base_seed": 0,
        "policy": {},
        "config_hash": "0" * 64,
    }
    with pytest.raises(ValueError):
        build_summary([grid["main-none-f3-t6"]], {}, **kwargs)  # type: ignore[arg-type]
    only_decline = {"decline-fold2": [_record("decline-fold2", 0, "MEETS_STANDARD")]}
    with pytest.raises(ValueError):
        build_summary([grid["decline-fold2"]], only_decline, **kwargs)  # type: ignore[arg-type]


# --- D31 §3.6 の参照値 --------------------------------------------------------------------


def test_validation_days_follow_the_policy_folds(standard: EvaluationStandardV5) -> None:
    assert validation_days(standard) == pytest.approx(1743.0)


@pytest.mark.parametrize(
    ("frequency", "edge", "expected"),
    [
        # D31 §3.6 の表（約の値）。
        (3, "0.1", 0.10),
        (3, "0.3", 0.31),
        (12, "0.2", 0.45),
        (12, "0.3", 0.73),
        (50, "0.1", 0.46),
        (50, "0.2", 0.93),
    ],
)
def test_reference_power_reproduces_the_design_table(
    standard: EvaluationStandardV5, frequency: int, edge: str, expected: float
) -> None:
    trades = expected_validation_trades(frequency, validation_days(standard))
    found = reference_power(net_edge(_D(edge), _D(1), _D(0)), trades)
    assert found == pytest.approx(expected, abs=0.01)


def test_net_edge_subtracts_the_cost_from_the_mean_only() -> None:
    assert net_edge(_D(0), _D(1), _D(0)) == pytest.approx(0.0, abs=1e-9)
    assert net_edge(_D(0), _D(1), _D("0.05")) == pytest.approx(-0.05, abs=1e-9)
    assert reference_power(0.0, 100.0) == pytest.approx(0.05)
