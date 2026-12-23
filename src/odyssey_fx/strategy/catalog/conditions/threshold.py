"""値としきい値の比較 `threshold_compare` v1（D49 の速い道）。

契約の正本は仕様票 `docs/components/threshold_compare_v1.md`。

    condition = （value <operator> threshold）が成り立つか

RSI のような 0〜100 の比率（`ratio@v1`）1 つを、カードに書いた決まった数と比べる。比べ方の名前・
意味と、等しいときの扱い（`GE` / `LE` が含み、`GT` / `LT` が含まない）は価格の比較
`price_compare` と同じ。最新の値 1 つを読み、まだ一度も出ていない回は評価を見送る
（`SkipEvaluation`）。状態を持たない。

**意味の無い比べ方は構成の時点で拒否する**（人間の決定、2026-12-22）: 値が 0〜100 の範囲に収まる
とき、「100 より大きい」「0 より小さい」は決して成り立たず、「0 以上」「100 以下」はいつも成り立つ。
この 4 つの組み合わせを登録の `parameter_constraint` で止める。前提は**値が 0〜100 の範囲**で
あることで、ほかの範囲の値をつなぐには新しい版が要る。

**数値**: 10 進数のまま比べ、丸めない。実行の時は、値が 0〜100 の外でも止めずにそのまま比べる。
NumPy を使わない。
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Final

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import decimal_from_int
from odyssey_fx.strategy.catalog.inputs import (
    ResolvedInputsView,
    ResolvedParameterView,
    decimal_parameter,
    single_payload,
    str_parameter,
)
from odyssey_fx.strategy.catalog.registry import (
    ComponentOutputs,
    ComponentRegistration,
    ParameterConstraint,
    StatelessImplementation,
    declared_implementation_ref,
)
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.datatypes import CONDITION_STATE_V1, RATIO_V1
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
from odyssey_fx.strategy.records.payloads import ConditionState

__all__ = [
    "CONTRACT",
    "IMPLEMENTATION_REF",
    "OPERATORS",
    "PARAMETER_CONSTRAINT",
    "REGISTRATION",
    "comparison_can_change",
    "evaluate",
]

#: 比較演算子の許可値（仕様票 第6節。価格の比較と同じ 4 つ）。
OPERATORS: Final = ("GT", "GE", "LT", "LE")

#: つながる値の範囲の両端（仕様票 第6節の前提）。
_LOWEST: Final = 0
_HIGHEST: Final = 100

IMPLEMENTATION_REF = declared_implementation_ref("threshold_compare", 1)


def comparison_can_change(parameters: Mapping[str, ResolvedParameterView]) -> bool:
    """0〜100 の値に対して、成り立つ回も成り立たない回もありうる比べ方か（仕様票 第6節）。

    「100 より大きい」「0 より小さい」（決して成り立たない）と「0 以上」「100 以下」（いつも
    成り立つ）で `False` を返す。純粋関数であり、渡された写像だけを読む。
    """
    operator = str_parameter(parameters, "operator")
    threshold = decimal_parameter(parameters, "threshold")
    if operator in ("GT", "LE"):
        return threshold != decimal_from_int(_HIGHEST)
    return threshold != decimal_from_int(_LOWEST)


#: 登録が持つパラメータどうしの関係（仕様票 第6節）。
PARAMETER_CONSTRAINT = ParameterConstraint(
    reads=("operator", "threshold"),
    check=comparison_can_change,
    message=(
        "0〜100 の値に対して答えがいつも同じになる比べ方（100 より大きい・0 より小さい・"
        "0 以上・100 以下）は使えない"
    ),
)

CONTRACT = ComponentContract(
    component_id="threshold_compare",
    version=1,
    implementation_ref=IMPLEMENTATION_REF,
    inputs={
        "value": InputSpec(
            data_type=RATIO_V1,
            kind=PortKind.VALUE,
            arity=InputArity(min_count=1, max_count=1),
            read_spec=LatestAvailable(max_age=None, on_missing=SkipEvaluation()),
        )
    },
    outputs={
        "condition": OutputSpec(
            data_type=CONDITION_STATE_V1,
            kind=PortKind.VALUE,
            reference_schema={},
            retrigger_mode=None,
        )
    },
    parameters={
        "operator": ParameterSpec(
            value_type=ParameterType.STR,
            allowed_values=tuple(StrValue(name) for name in OPERATORS),
        ),
        "threshold": ParameterSpec(
            value_type=ParameterType.FLOAT,
            unit=UnitRef.RATIO,
            bounds=NumericBounds(minimum=_LOWEST, maximum=_HIGHEST),
        ),
    },
    evaluation_spec=EvaluationSpec(allowed=(AllowedBarClose(timeframes=None),), fixed=False),
    state_spec=None,
    temporal_constraints=TemporalConstraints(warmup=None, alignment=()),
    description=ComponentDescription(
        name="値としきい値の比較",
        template="{value} をしきい値 {threshold} と比べて {operator} が成り立つ",
        inputs={
            "value": (
                "比べる値（0〜100 の値。普通は RSI）。一番新しい値を読む"
                "（まだ一度も出ていないときはその回を見送る）"
            )
        },
        outputs={"condition": "比べた結果（成り立つ・成り立たない）"},
        parameters={
            "operator": (
                "GT = 値がしきい値より大きい、GE = 値がしきい値以上、"
                "LT = 値がしきい値より小さい、LE = 値がしきい値以下"
            ),
            "threshold": (
                "比べる決まった数（0 以上 100 以下。目安は、買われすぎの線が 70、売られすぎの線が"
                " 30）。答えがいつも同じになる 100 より大きい・0 より小さい・0 以上・100 以下は"
                "使えない"
            ),
        },
    ),
)


def evaluate(
    inputs: ResolvedInputsView, parameters: Mapping[str, ResolvedParameterView]
) -> ComponentOutputs:
    """値を決まった数と比べて条件の成否を返す（仕様票 第7節）。"""
    value = single_payload(inputs, "value")
    if not isinstance(value, Decimal):
        raise KernelValueError(f"input 'value' must carry a Decimal ratio, got {value!r}")
    threshold = decimal_parameter(parameters, "threshold")
    operator = str_parameter(parameters, "operator")
    if operator == "GT":
        satisfied = value > threshold
    elif operator == "GE":
        satisfied = value >= threshold
    elif operator == "LT":
        satisfied = value < threshold
    elif operator == "LE":
        satisfied = value <= threshold
    else:  # pragma: no cover - 許可値の検査がコンパイル時に弾く（D04 §12 #3）
        raise KernelValueError(
            f"threshold_compare operator must be one of {OPERATORS}, got {operator!r}"
        )
    return ComponentOutputs(outputs={"condition": ConditionState(satisfied)})


REGISTRATION = ComponentRegistration(
    contract=CONTRACT,
    implementation=StatelessImplementation(evaluate=evaluate),
    implementation_ref=IMPLEMENTATION_REF,
    parameter_constraint=PARAMETER_CONSTRAINT,
)
