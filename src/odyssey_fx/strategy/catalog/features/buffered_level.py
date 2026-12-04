"""値幅の何倍かだけずらした価格の水準 `buffered_level` v1（D36 §4.7、ATR バッファ）。

    BELOW: 水準 − 値幅 × 倍率
    ABOVE: 水準 ＋ 値幅 × 倍率

押し目買いの戦略（D36）で、最初のストップロス（押しの最安値 − ATR × 1.0）と引き上げた
損切りライン（1 時間足の谷 − ATR × 1.0）の 2 か所で同じ計算を使うために独立の部品にした
（D36 §4.0、人間の決定の追加 1・追加 2）。値幅は既存の `atr` の出力（`price_offset@v1`）を
そのままつなぐので、ATR の計算をこの部品の中に二重に持たない。

**状態を持たない**。毎回の評価を 2 つの入力の最新値だけで決める。入力のどちらかが読めない
回は評価を見送る（D36 仮置き 7）。上流が出力を省いた回は、ランタイムが持つ前の値を読む
（D36 §2 の事実 4・§4.7）。

**数値**: 10 進数（`kernel_context()`、有効桁 28）で計算し、価格の刻みに丸めない（丸めは
受付の責務。D36 仮置き 10）。倍率はランタイムが厳密な 10 進数に直して渡す（D05 §4.4）。

**負の値幅は受け付けない**（実装 PR 3 の仮置き）。平均の値幅は負にならないので、負の値幅は
上流の取り違えである。そのまま計算すると `BELOW` が水準より上にずれ、「下にずらす」と
いう名前の約束が黙って破れるので、欠損に読み替えず部品の失敗にする。ずらした結果が 0 以下に
なる場合も、価格の型が拒否して部品の失敗になる。
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import PriceOffset
from odyssey_fx.strategy.catalog.inputs import (
    ResolvedInputsView,
    ResolvedParameterView,
    decimal_parameter,
    price_payload,
    single_payload,
    str_parameter,
)
from odyssey_fx.strategy.catalog.registry import (
    ComponentOutputs,
    ComponentRegistration,
    StatelessImplementation,
    declared_implementation_ref,
)
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.datatypes import PRICE_OFFSET_V1, PRICE_V1, DataTypeRef
from odyssey_fx.strategy.declarations.description import ComponentDescription
from odyssey_fx.strategy.declarations.evaluation import AllowedBarClose, EvaluationSpec
from odyssey_fx.strategy.declarations.missing import SkipEvaluation
from odyssey_fx.strategy.declarations.read_spec import LatestAvailable
from odyssey_fx.strategy.declarations.specs import (
    InputArity,
    InputSpec,
    NumericBounds,
    OutputSpec,
    ParameterSpec,
    ParameterType,
    PortKind,
    StrValue,
    UnitRef,
)
from odyssey_fx.strategy.declarations.temporal import TemporalConstraints

__all__ = ["ABOVE", "BELOW", "CONTRACT", "IMPLEMENTATION_REF", "REGISTRATION", "SIDES", "evaluate"]

IMPLEMENTATION_REF = declared_implementation_ref("buffered_level", 1)

#: ずらす向き（パラメータ `side` の値）。
BELOW = "BELOW"
ABOVE = "ABOVE"
SIDES = (BELOW, ABOVE)


def _latest_input(data_type: DataTypeRef) -> InputSpec:
    return InputSpec(
        data_type=data_type,
        kind=PortKind.VALUE,
        arity=InputArity(min_count=1, max_count=1),
        read_spec=LatestAvailable(max_age=None, on_missing=SkipEvaluation()),
    )


CONTRACT = ComponentContract(
    component_id="buffered_level",
    version=1,
    implementation_ref=IMPLEMENTATION_REF,
    inputs={
        "level": _latest_input(PRICE_V1),
        "offset": _latest_input(PRICE_OFFSET_V1),
    },
    outputs={
        "level": OutputSpec(
            data_type=PRICE_V1,
            kind=PortKind.VALUE,
            reference_schema={},
            retrigger_mode=None,
        )
    },
    parameters={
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
        "side": ParameterSpec(
            value_type=ParameterType.STR,
            allowed_values=tuple(StrValue(side) for side in SIDES),
        ),
    },
    evaluation_spec=EvaluationSpec(allowed=(AllowedBarClose(timeframes=None),), fixed=False),
    state_spec=None,
    temporal_constraints=TemporalConstraints(warmup=None, alignment=()),
    description=ComponentDescription(
        name="ATR バッファ",
        template="{level} を {offset} の {multiplier} 倍だけ {side} にずらした価格",
        inputs={
            "level": "ずらす元の価格の水準（読めないときはその回を見送る）",
            "offset": (
                "ずらす幅のもとになる値幅。平均の値幅（ATR）の出力をつなぐ"
                "（読めないときはその回を見送る）"
            ),
        },
        outputs={"level": ("ずらした価格。価格の刻みに丸めない。2 つの入力が読めた回は必ず出す")},
        parameters={
            "multiplier": "値幅の何倍ずらすか（0 より大きく 10 以下）",
            "side": "BELOW = 下、ABOVE = 上",
        },
    ),
)


def evaluate(
    inputs: ResolvedInputsView, parameters: Mapping[str, ResolvedParameterView]
) -> ComponentOutputs:
    """水準を値幅の何倍かだけ下（上）にずらす（D36 §4.7）。"""
    level = price_payload(inputs, "level")
    offset = single_payload(inputs, "offset")
    if not isinstance(offset, PriceOffset):
        raise KernelValueError(f"input 'offset' must carry a PriceOffset, got {offset!r}")
    if offset.value < 0:
        raise KernelValueError(f"buffered_level needs a non-negative offset, got {offset.value}")
    multiplier: Decimal = decimal_parameter(parameters, "multiplier")
    side = str_parameter(parameters, "side")
    shift = offset * multiplier
    if side == BELOW:
        shifted = level - shift
    elif side == ABOVE:
        shifted = level + shift
    else:
        raise KernelValueError(f"buffered_level side must be one of {SIDES}, got {side!r}")
    return ComponentOutputs(outputs={"level": shifted})


REGISTRATION = ComponentRegistration(
    contract=CONTRACT,
    implementation=StatelessImplementation(evaluate=evaluate),
    implementation_ref=IMPLEMENTATION_REF,
)
