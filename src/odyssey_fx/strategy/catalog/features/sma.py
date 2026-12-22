"""単純移動平均 `sma` v1（契約の正本は仕様票 `docs/components/sma_v1.md`。D49 の速い道）。

    value = (x_1 + … + x_n) ÷ n    （n = period。窓の価格を同じ重みで数える）

窓は、評価を起こした**いま確定した足を含む**直近 `period` 本（`exclude_latest_bars=0`。指数移動
平均 `ema`・ATR と同じ読み方）。窓がそろわない回は評価を見送る（`SkipEvaluation`）。状態を持たず、
毎回の答えは窓だけで決まる。

**数値**: 10 進数（`kernel_context()`、有効桁 28・`ROUND_HALF_EVEN`）で、合計してから 1 回だけ割る。
価格の刻みに丸めない（丸めは受付の責務）。NumPy を使わない。
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import localcontext

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price, decimal_from_int, kernel_context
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

__all__ = ["CONTRACT", "IMPLEMENTATION_REF", "REGISTRATION", "evaluate"]

IMPLEMENTATION_REF = declared_implementation_ref("sma", 1)

CONTRACT = ComponentContract(
    component_id="sma",
    version=1,
    implementation_ref=IMPLEMENTATION_REF,
    inputs={
        "prices": InputSpec(
            data_type=PRICE_V1,
            kind=PortKind.VALUE,
            arity=InputArity(min_count=1, max_count=1),
            read_spec=HistoryWindow(
                window=BarsWindow(ParameterRef("period")),
                max_age=None,
                on_missing=SkipEvaluation(),
                exclude_latest_bars=0,
            ),
        )
    },
    outputs={
        "value": OutputSpec(
            data_type=PRICE_V1,
            kind=PortKind.VALUE,
            reference_schema={},
            retrigger_mode=None,
        )
    },
    parameters={
        "period": ParameterSpec(
            value_type=ParameterType.INT,
            unit=UnitRef.BARS,
            bounds=NumericBounds(minimum=2, maximum=500),
        ),
    },
    evaluation_spec=EvaluationSpec(allowed=(AllowedBarClose(timeframes=None),), fixed=False),
    state_spec=None,
    temporal_constraints=TemporalConstraints(warmup=None, alignment=()),
    description=ComponentDescription(
        name="単純移動平均",
        template="{prices} の単純移動平均（期間 {period} 本）",
        inputs={
            "prices": (
                "平均を取る価格の系列。普通は終値。いま確定した足を含む"
                "（期間ぶんの足がそろわないときはその回を見送る）"
            )
        },
        outputs={"value": "単純移動平均の値（価格）。価格の刻みに丸めない"},
        parameters={
            "period": (
                "平均の期間（足の本数。2〜500、目安は 20）。期間の中の足をどれも同じ重みで数える"
            )
        },
    ),
)


def evaluate(
    inputs: ResolvedInputsView, parameters: Mapping[str, ResolvedParameterView]
) -> ComponentOutputs:
    """窓の価格を合計し、本数で 1 回だけ割る（仕様票 第7節）。

    窓の本数が `period` と違えば、宣言と実際に読んだ履歴が食い違っているので部品の失敗にする。
    """
    prices = price_window(inputs, "prices")
    period = int_parameter(parameters, "period")
    if len(prices) != period:
        raise KernelValueError(
            f"sma expected {period} bars from its history window, got {len(prices)}"
        )
    with localcontext(kernel_context()):
        total = sum((price.value for price in prices), start=decimal_from_int(0))
        value = total / decimal_from_int(period)
    return ComponentOutputs(outputs={"value": Price(value)})


REGISTRATION = ComponentRegistration(
    contract=CONTRACT,
    implementation=StatelessImplementation(evaluate=evaluate),
    implementation_ref=IMPLEMENTATION_REF,
)
