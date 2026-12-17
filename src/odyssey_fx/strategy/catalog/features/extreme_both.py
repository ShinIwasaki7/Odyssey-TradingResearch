"""高値の最大と安値の最小を同時に出す `extreme_price` v2（D45 §5.1.1、人間の決定 A1-1）。

窓（今の足を除く直近 `lookback` 本）の高値の最大を `upper`、安値の最小を `lower` として出す。
v1 は 1 つの使用箇所で最大か最小の片方だけを出すので、高値と安値を取るには使用箇所が 2 つ要り、
窓の本数のパラメータも 2 つになる。探索の軸は使用箇所 1 つのパラメータ 1 つにしか掛からない
（`ParameterAxis`、D09 §5.1）ので、基準の戦略の格子「窓の本数の軸 1 本」（D45 §5.1）を守るために、
**1 つの `lookback` で高値と安値の両方の窓を読む**版を足した（人間の決定 A1-1 (c)「高値と安値を
同時に出す部品をもう 1 つ足す」）。v1 は変えない。

窓の読み方は v1 と同じ（`exclude_latest_bars=1`。今の足の高値を水準にすると、その足の終値は必ず
水準以下になり、上抜けが原理的に起きない。D04 §6.2）。比較は `Price` どうしだけ（D02 §4.3）。
状態を持たない。
"""

from __future__ import annotations

from collections.abc import Mapping

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.strategy.catalog.inputs import (
    ResolvedInputsView,
    ResolvedParameterView,
    int_parameter,
    price_window,
)
from odyssey_fx.strategy.catalog.registry import (
    ComponentOutputs,
    ComponentRegistration,
    StatelessImplementation,
    declared_implementation_ref,
)
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.datatypes import PRICE_V1
from odyssey_fx.strategy.declarations.description import ComponentDescription
from odyssey_fx.strategy.declarations.evaluation import AllowedBarClose, EvaluationSpec
from odyssey_fx.strategy.declarations.missing import SkipEvaluation
from odyssey_fx.strategy.declarations.read_spec import BarsWindow, HistoryWindow, ParameterRef
from odyssey_fx.strategy.declarations.specs import (
    InputArity,
    InputSpec,
    NumericBounds,
    OutputSpec,
    ParameterSpec,
    ParameterType,
    PortKind,
    UnitRef,
)
from odyssey_fx.strategy.declarations.temporal import TemporalConstraints

__all__ = ["CONTRACT_V2", "IMPLEMENTATION_REF", "REGISTRATION_V2", "evaluate"]

#: v1 と計算が違う（2 つの窓から 2 つを出す）ので、実装の識別子を分ける（D05 §5.5 の 5）。
IMPLEMENTATION_REF = declared_implementation_ref("extreme_price_both_sides", 1)


def _window_input() -> InputSpec:
    """v1 の `prices` と同じ読み方（今の足を除く直近 `lookback` 本）。"""
    return InputSpec(
        data_type=PRICE_V1,
        kind=PortKind.VALUE,
        arity=InputArity(min_count=1, max_count=1),
        read_spec=HistoryWindow(
            window=BarsWindow(ParameterRef("lookback")),
            max_age=None,
            on_missing=SkipEvaluation(),
            exclude_latest_bars=1,
        ),
    )


def _level_output() -> OutputSpec:
    return OutputSpec(
        data_type=PRICE_V1,
        kind=PortKind.VALUE,
        reference_schema={},
        retrigger_mode=None,
    )


CONTRACT_V2 = ComponentContract(
    component_id="extreme_price",
    version=2,
    implementation_ref=IMPLEMENTATION_REF,
    inputs={"highs": _window_input(), "lows": _window_input()},
    outputs={"upper": _level_output(), "lower": _level_output()},
    parameters={
        # v1 の `lookback` と同じ範囲（D05 §4.3(1)）。
        "lookback": ParameterSpec(
            value_type=ParameterType.INT,
            unit=UnitRef.BARS,
            bounds=NumericBounds(minimum=2, maximum=500),
        ),
    },
    evaluation_spec=EvaluationSpec(allowed=(AllowedBarClose(timeframes=None),), fixed=False),
    state_spec=None,
    temporal_constraints=TemporalConstraints(warmup=None, alignment=()),
    description=ComponentDescription(
        name="直近の高値の最大と安値の最小",
        template="{highs} の直近 {lookback} 本（今の足を除く）の最大と、{lows} の同じ本数の最小",
        inputs={
            "highs": "最大を探す高値の系列（読めないときはその回を見送る）",
            "lows": "最小を探す安値の系列（読めないときはその回を見送る）",
        },
        outputs={
            "upper": "見つけた高値の最大",
            "lower": "見つけた安値の最小",
        },
        parameters={"lookback": "さかのぼる足の本数（今の足は数えない）。高値と安値で同じ本数"},
    ),
)


def evaluate(
    inputs: ResolvedInputsView, parameters: Mapping[str, ResolvedParameterView]
) -> ComponentOutputs:
    """窓の高値の最大と安値の最小を返す（D45 §5.1.1）。"""
    lookback = int_parameter(parameters, "lookback")
    highs = price_window(inputs, "highs")
    lows = price_window(inputs, "lows")
    for name, window in (("highs", highs), ("lows", lows)):
        if len(window) != lookback:
            raise KernelValueError(
                f"extreme_price@v2 expected {lookback} bars in {name!r}, got {len(window)}"
            )
    return ComponentOutputs(outputs={"upper": max(highs), "lower": min(lows)})


REGISTRATION_V2 = ComponentRegistration(
    contract=CONTRACT_V2,
    implementation=StatelessImplementation(evaluate=evaluate),
    implementation_ref=IMPLEMENTATION_REF,
)
