"""ボリンジャーバンド `bollinger_bands` v1（D49 の速い道）。

契約の正本は仕様票 `docs/components/bollinger_bands_v1.md`。

    middle = (x_1 + … + x_n) ÷ n                         （n = period）
    s      = √( ((x_1 − middle)² + … + (x_n − middle)²) ÷ n )
    upper  = middle + k × s、 lower = middle − k × s      （k = multiplier）

標準偏差は**本数 n で割る形**（母標準偏差。人間の決定、2026-12-22）。窓は、評価を起こした**いま
確定した足を含む**直近 `period` 本（`exclude_latest_bars=0`）。窓がそろわない回は評価を見送る
（`SkipEvaluation`）。3 本の線はいつも一緒に出す。状態を持たず、毎回の答えは窓だけで決まる。

**数値**: 10 進数（`kernel_context()`、有効桁 28・`ROUND_HALF_EVEN`）。割るのは平均で 1 回・分散で
1 回、平方根は `Decimal.sqrt()`。価格の刻みに丸めない（丸めは受付の責務）。NumPy を使わない。

価格が動かない窓では `s = 0` で、3 本が同じ値になる（見送らずに出す）。下の線が 0 以下になるときは、
価格の型が拒否して部品の失敗になる（`buffered_level` と同じ扱い）。
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import localcontext

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price, decimal_from_int, kernel_context
from odyssey_fx.strategy.catalog.inputs import (
    ResolvedInputsView,
    ResolvedParameterView,
    decimal_parameter,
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

IMPLEMENTATION_REF = declared_implementation_ref("bollinger_bands", 1)


def _line_output() -> OutputSpec:
    return OutputSpec(
        data_type=PRICE_V1,
        kind=PortKind.VALUE,
        reference_schema={},
        retrigger_mode=None,
    )


CONTRACT = ComponentContract(
    component_id="bollinger_bands",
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
        "middle": _line_output(),
        "upper": _line_output(),
        "lower": _line_output(),
    },
    parameters={
        "period": ParameterSpec(
            value_type=ParameterType.INT,
            unit=UnitRef.BARS,
            bounds=NumericBounds(minimum=2, maximum=500),
        ),
        "multiplier": ParameterSpec(
            value_type=ParameterType.FLOAT,
            unit=UnitRef.RATIO,
            bounds=NumericBounds(
                minimum=0,
                maximum=10,
                minimum_inclusive=False,
                maximum_inclusive=True,
            ),
        ),
    },
    evaluation_spec=EvaluationSpec(allowed=(AllowedBarClose(timeframes=None),), fixed=False),
    state_spec=None,
    temporal_constraints=TemporalConstraints(warmup=None, alignment=()),
    description=ComponentDescription(
        name="ボリンジャーバンド",
        template="{prices} のボリンジャーバンド（期間 {period} 本、標準偏差の {multiplier} 倍）",
        inputs={
            "prices": (
                "平均とばらつきを取る価格の系列。普通は終値。いま確定した足を含む"
                "（期間ぶんの足がそろわないときはその回を見送る）"
            )
        },
        outputs={
            "middle": "真ん中の線（同じ期間の単純移動平均）",
            "upper": "上の線（真ん中の線に、標準偏差の倍率ぶんを足した価格）",
            "lower": "下の線（真ん中の線から、標準偏差の倍率ぶんを引いた価格）",
        },
        parameters={
            "period": (
                "平均と標準偏差の期間（足の本数。2〜500、目安は 20）。標準偏差は本数で割る形。"
                "いま確定した足も計算に入るので、期間が短いと終値は線の外に出ない"
                "（倍率 2 なら 5 本以下）"
            ),
            "multiplier": (
                "線の幅を標準偏差の何倍にするか（0 より大きく 10 以下、目安は 2）。上下で共通"
            ),
        },
    ),
)


def evaluate(
    inputs: ResolvedInputsView, parameters: Mapping[str, ResolvedParameterView]
) -> ComponentOutputs:
    """窓の平均と母標準偏差から、真ん中・上・下の線を計算する（仕様票 第7節）。

    窓の本数が `period` と違えば、宣言と実際に読んだ履歴が食い違っているので部品の失敗にする。
    """
    prices = price_window(inputs, "prices")
    period = int_parameter(parameters, "period")
    multiplier = decimal_parameter(parameters, "multiplier")
    if len(prices) != period:
        raise KernelValueError(
            f"bollinger_bands expected {period} bars from its history window, got {len(prices)}"
        )
    values = [price.value for price in prices]
    with localcontext(kernel_context()):
        zero = decimal_from_int(0)
        count = decimal_from_int(period)
        middle = sum(values, start=zero) / count
        squares = sum(((x - middle) * (x - middle) for x in values), start=zero)
        width = multiplier * (squares / count).sqrt()
        upper = middle + width
        lower = middle - width
    return ComponentOutputs(
        outputs={"middle": Price(middle), "upper": Price(upper), "lower": Price(lower)}
    )


REGISTRATION = ComponentRegistration(
    contract=CONTRACT,
    implementation=StatelessImplementation(evaluate=evaluate),
    implementation_ref=IMPLEMENTATION_REF,
)
