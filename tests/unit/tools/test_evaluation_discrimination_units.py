"""判定の関数に渡す単位の行と選定の記録（D31 §2。受入テスト DC-9・DC-10）。

人工の値だけを使う。指標は、テストの中で人工の取引の列から資産の列を作り直し、本物の関数
（`evaluation.domain.metrics`）で計算した値と照合する。テストの時間を短くするため試行は 3 つ。
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from decimal import Decimal, localcontext
from pathlib import Path

import pytest

from odyssey_fx.common.money import CurrencyCode, Money, decimal_from_int, kernel_context
from odyssey_fx.evaluation.domain.metrics import (
    CountValue,
    MetricId,
    MetricKind,
    MetricUnavailableReason,
    MetricValue,
    RatioValue,
    Unavailable,
    annualized_downside_ratio,
    annualized_sharpe_ratio,
    max_drawdown_rate_peak,
    metric_ids_of,
    net_return_rate_closed_out,
    profit_factor,
)
from odyssey_fx.evaluation.domain.search import (
    EvaluationStandardV5,
    FoldEvidence,
    build_variant_outcome,
    select_trial,
)
from odyssey_fx.evaluation.domain.variant import Variant
from tools.evaluation_checks.generator import Scenario, SyntheticTrade
from tools.evaluation_checks.judge import (
    METRIC_SET_VERSION,
    ReplicateInputs,
    judge_replicate,
    load_policy,
    prepare_replicate,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
_D = Decimal

SCENARIO = Scenario(
    name="units",
    trial_edges=(_D("0.1"), _D("0.3"), _D("0.2")),
    reward_risk=_D("1"),
    cost=_D("0.05"),
    trades_per_year=_D("50"),
    shared_ratio=_D("0.5"),
)

_JUDGED = (
    MetricId.TRADE_COUNT,
    MetricId.ANNUALIZED_SHARPE_RATIO,
    MetricId.PROFIT_FACTOR,
    MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK,
    MetricId.NET_RETURN_RATE_CLOSED_OUT,
    MetricId.ANNUALIZED_DOWNSIDE_RATIO,
)


@pytest.fixture(scope="module")
def standard() -> EvaluationStandardV5:
    return load_policy(REPO_ROOT, 5).standard


@pytest.fixture(scope="module")
def inputs(standard: EvaluationStandardV5) -> ReplicateInputs:
    return prepare_replicate(standard, SCENARIO, seed=7)


def _ratio(value: Decimal | MetricUnavailableReason) -> MetricValue:
    if isinstance(value, MetricUnavailableReason):
        return Unavailable(kind=MetricKind.RATIO, reason=value)
    return RatioValue(value)


def _expected(
    trades: Sequence[SyntheticTrade], days: range, initial: Decimal, rate: Decimal, currency: str
) -> dict[MetricId, MetricValue]:
    """テストの側で資産の列を作り直し、本物の指標の関数で計算する（ツールの `_run` を使わない）。"""
    equity = initial
    equities = [equity]
    points = [initial]
    profits: list[Money] = []
    for day in days:
        for trade in sorted(
            (item for item in trades if item.exit_day == day),
            key=lambda item: (item.entry_day, not item.shared),
        ):
            assert trade.entry_day >= days.start
            with localcontext(kernel_context()):
                profit = equity * rate * trade.outcome_r
                equity = equity + profit
            profits.append(Money(profit, CurrencyCode(currency)))
            points.append(equity)
        equities.append(equity)
    zero = Money(decimal_from_int(0), CurrencyCode(currency))
    return {
        MetricId.TRADE_COUNT: CountValue(len(profits)),
        MetricId.ANNUALIZED_SHARPE_RATIO: _ratio(annualized_sharpe_ratio(equities)),
        MetricId.PROFIT_FACTOR: _ratio(profit_factor(profits)),
        MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK: _ratio(max_drawdown_rate_peak(points)),
        MetricId.NET_RETURN_RATE_CLOSED_OUT: _ratio(
            net_return_rate_closed_out(
                Money(equity, CurrencyCode(currency)), zero, Money(initial, CurrencyCode(currency))
            )
        ),
        MetricId.ANNUALIZED_DOWNSIDE_RATIO: _ratio(annualized_downside_ratio(equities)),
    }


# --- DC-9: 単位の行は版 4 の 23 行で、判定に使う指標は本物の関数の値 ---------------------


def test_dc9_unit_rows_are_the_23_rows_with_real_metric_values(
    standard: EvaluationStandardV5, inputs: ReplicateInputs
) -> None:
    basis = standard.comparison_basis
    order = list(metric_ids_of(METRIC_SET_VERSION))
    assert len(order) == 23
    checked = 0
    for evidence in inputs.evidence:
        units = [(unit, evidence.fold.train) for unit in evidence.train_units] + (
            [] if evidence.validation is None else [(evidence.validation, evidence.fold.validation)]
        )
        for unit, interval in units:
            assert [row.metric_id for row in unit.metrics] == order
            expected = _expected(
                inputs.trials[unit.trial_index],
                inputs.calendar.indices(interval),
                basis.initial_balance,
                basis.trial_risk_rate,
                basis.currency,
            )
            for metric in order:
                value = unit.value_of(metric)
                if metric in expected:
                    assert value == expected[metric], (evidence.fold.fold_index, metric)
                else:
                    assert value == Unavailable(
                        kind=value.kind, reason=MetricUnavailableReason.INPUT_NOT_AVAILABLE
                    )
            checked += 1
    assert checked == 5 * SCENARIO.trial_count + 5
    trade_counts = [
        unit.value_of(MetricId.TRADE_COUNT) for item in inputs.evidence for unit in item.train_units
    ]
    assert all(isinstance(value, CountValue) and value.count > 0 for value in trade_counts)


def test_dc9_the_judged_metric_set_is_the_one_the_policy_reads(
    standard: EvaluationStandardV5,
) -> None:
    assert standard.selection.metric is MetricId.ANNUALIZED_SHARPE_RATIO
    assert set(_JUDGED) <= set(metric_ids_of(METRIC_SET_VERSION))


# --- DC-10: 選定の記録は select_trial の作り直しと一致する --------------------------------


def test_dc10_selection_records_match_select_trial(
    standard: EvaluationStandardV5, inputs: ReplicateInputs
) -> None:
    for evidence in inputs.evidence:
        rebuilt = select_trial(evidence.fold.fold_index, standard.selection, evidence.train_units)
        assert rebuilt == evidence.selection
        best = max(
            (
                unit
                for unit in evidence.train_units
                if isinstance(unit.value_of(MetricId.ANNUALIZED_SHARPE_RATIO), RatioValue)
            ),
            key=lambda unit: (
                _sharpe(unit.value_of(MetricId.ANNUALIZED_SHARPE_RATIO)),
                -unit.trial_index,
            ),
        )
        assert evidence.selection.selected_trial_index == best.trial_index
    judged = judge_replicate(standard, SCENARIO, seed=7)
    selections = judged.outcome.variants.standard.selections
    assert selections == tuple(item.selection for item in inputs.evidence)
    assert judged.record.selected_trials == tuple(item.selected_trial_index for item in selections)


def _sharpe(value: MetricValue) -> Decimal:
    assert isinstance(value, RatioValue)
    return value.ratio


def test_dc10_a_tampered_selection_is_refused_by_the_judgement(
    standard: EvaluationStandardV5, inputs: ReplicateInputs
) -> None:
    first = inputs.evidence[0]
    assert first.selection.selected_value is not None
    tampered = dataclasses.replace(
        first.selection, selected_value=first.selection.selected_value + 1
    )
    evidence = (
        FoldEvidence(
            fold=first.fold,
            selection=tampered,
            train_units=first.train_units,
            validation=first.validation,
        ),
        *inputs.evidence[1:],
    )
    with pytest.raises(ValueError, match="作り直した値と違う"):
        build_variant_outcome(standard, Variant.STANDARD, evidence, inputs.path, inputs.loss_side)
