"""値としきい値の比較 `threshold_compare` v1 の手計算と性質。

仕様票は `docs/components/threshold_compare_v1.md`。手計算の値は仕様票の第10節（人工の例）をそのまま
使う。先読み・決定論・NumPy・契約の指紋は、全登録に当たる共通の守りのテスト
（`test_component_guards.py`）が見る。
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price, decimal_from_str
from odyssey_fx.strategy.catalog.conditions import threshold
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.compiler.compiled import (
    CompileFailed,
    CompileRejection,
    CompileSucceeded,
    ResolvedMarketSource,
)
from odyssey_fx.strategy.compiler.validate import compile_strategy
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.missing import SkipEvaluation
from odyssey_fx.strategy.declarations.read_spec import LatestAvailable
from odyssey_fx.strategy.declarations.refs import MarketDataField, MarketDataRef
from odyssey_fx.strategy.declarations.specs import InputBinding
from odyssey_fx.strategy.records.payloads import ConditionState
from odyssey_fx.strategy.runtime.requests import ResolvedInputs, ValueSample
from tests.fixtures.strategy.component_guard import bar_end, ratio_param, str_param
from tests.fixtures.strategy.indicator_strategies import CONDITION, rsi_filter_strategy
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES, TIMEFRAMES


def _evaluate(value: object, operator: str, line: str) -> bool:
    sample = ValueSample(
        payload=value,
        source=ResolvedMarketSource(SIGNAL_SERIES, MarketDataField.CLOSE),
        freshness_time=bar_end(0),
    )
    result = threshold.evaluate(
        ResolvedInputs(by_name={"value": (sample,)}),
        {"operator": str_param("operator", operator), "threshold": ratio_param("threshold", line)},
    )
    assert result.new_state is None
    assert set(result.outputs) == {"condition"}
    condition = result.outputs["condition"]
    assert isinstance(condition, ConditionState)
    return condition.satisfied


@pytest.mark.parametrize(
    ("value", "operator", "line", "expected"),
    [
        ("88.88888888888888888888888889", "GT", "70", True),
        ("37.5", "GT", "70", False),
        ("37.5", "LT", "30", False),
        ("0", "LT", "30", True),
        ("70", "GT", "70", False),
        ("70", "GE", "70", True),
        ("30", "LT", "30", False),
        ("30", "LE", "30", True),
    ],
)
def test_the_condition_matches_the_hand_computed_examples(
    value: str, operator: str, line: str, expected: bool
) -> None:
    """仕様票 第10節の例 1〜8。"""
    assert _evaluate(decimal_from_str(value), operator, line) is expected


_RATIOS = st.decimals(min_value="0", max_value="100", places=2)


@given(value=_RATIOS, line=_RATIOS)
def test_the_operators_split_every_value_in_two(value: Decimal, line: Decimal) -> None:
    """「より大きい」と「以下」、「以上」と「より小さい」は、いつもどちらか片方だけが成り立つ。"""
    text = str(line)
    assert _evaluate(value, "GT", text) is not _evaluate(value, "LE", text)
    assert _evaluate(value, "GE", text) is not _evaluate(value, "LT", text)


def test_the_comparison_does_not_round() -> None:
    """仕様票 第7節: 最後の桁だけ線を超えた値も、丸めずに「より大きい」とする。"""
    assert _evaluate(decimal_from_str("70.00000000000000000000000002"), "GT", "70") is True


def test_a_value_outside_zero_to_one_hundred_is_compared_as_is() -> None:
    """仕様票 第7節（仮置き 7）: 実行の時は、範囲の外の値でも止めない。"""
    assert _evaluate(decimal_from_str("120"), "GT", "70") is True
    assert _evaluate(decimal_from_str("-5"), "LT", "30") is True


def test_a_payload_that_is_not_a_ratio_is_a_component_failure() -> None:
    with pytest.raises(KernelValueError, match="Decimal ratio"):
        _evaluate(Price(decimal_from_str("70")), "GT", "70")


def test_the_contract_follows_the_spec_sheet() -> None:
    """仕様票 第4節・第6節・第8節: 最新の値を読み、出ていない回は見送る。省ける値は無い。"""
    assert threshold.CONTRACT.inputs["value"].read_spec == LatestAvailable(
        max_age=None, on_missing=SkipEvaluation()
    )
    assert threshold.CONTRACT.state_spec is None
    assert all(spec.default is None for spec in threshold.CONTRACT.parameters.values())


def _rejections(definition: StrategyDefinition) -> list[tuple[str, CompileRejection]]:
    outcome = compile_strategy(definition, INITIAL_CATALOG, TIMEFRAMES)
    assert isinstance(outcome, CompileFailed)
    return [(error.check_id, error.rejection) for error in outcome.errors]


@pytest.mark.parametrize(
    ("operator", "line"),
    [
        ("GT", 0.0),
        ("LE", 0.0),
        ("GE", 100.0),
        ("LT", 100.0),
        ("GT", 99.99),
        ("GE", 0.01),
        ("LT", 0.01),
        ("LE", 99.99),
        ("GT", 70.0),
        ("LT", 30.0),
    ],
)
def test_the_compiler_accepts_comparisons_whose_answer_can_change(
    operator: str, line: float
) -> None:
    definition = rsi_filter_strategy(operator=operator, threshold=line)
    outcome = compile_strategy(definition, INITIAL_CATALOG, TIMEFRAMES)
    assert isinstance(outcome, CompileSucceeded), outcome


@pytest.mark.parametrize(
    ("operator", "line"), [("GT", 100.0), ("LT", 0.0), ("GE", 0.0), ("LE", 100.0)]
)
def test_the_compiler_rejects_comparisons_whose_answer_never_changes(
    operator: str, line: float
) -> None:
    """仕様票 第6節（人間の決定、2026-12-22）: 100 より大きい・0 より小さい・0 以上・100 以下。"""
    definition = rsi_filter_strategy(operator=operator, threshold=line)
    assert _rejections(definition) == [("#12", CompileRejection.PARAMETER_INVALID)]


@pytest.mark.parametrize("line", [-1.0, 100.5])
def test_the_compiler_rejects_thresholds_outside_the_range(line: float) -> None:
    definition = rsi_filter_strategy(operator="GT", threshold=line)
    assert _rejections(definition) == [("#3", CompileRejection.PARAMETER_INVALID)]


def test_the_compiler_rejects_an_unknown_operator() -> None:
    assert _rejections(rsi_filter_strategy(operator="EQ")) == [
        ("#3", CompileRejection.PARAMETER_INVALID)
    ]


def test_the_compiler_rejects_a_price_as_the_value() -> None:
    """仕様票 第4節: 価格はつなげない（型が違う）。"""
    base = rsi_filter_strategy()
    close = InputBinding(sources=(MarketDataRef(SIGNAL_SERIES, MarketDataField.CLOSE),))
    components = tuple(
        replace(item, inputs={"value": close}) if item.instance_id == CONDITION else item
        for item in base.components
    )
    outcome = compile_strategy(replace(base, components=components), INITIAL_CATALOG, TIMEFRAMES)
    assert isinstance(outcome, CompileFailed)
    assert {error.location.instance_id for error in outcome.errors} == {CONDITION}
    assert CompileRejection.TYPE_MISMATCH in {error.rejection for error in outcome.errors}
