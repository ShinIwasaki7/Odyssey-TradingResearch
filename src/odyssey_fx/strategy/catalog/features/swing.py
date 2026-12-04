"""スイングハイ・スイングロー `swing_points` v1（D36 §4.4、ADR-0049）。

覚えた直近の確定した山と谷の価格と、その後の最安値・最高値を出す。山と谷の見つけ方・覚え方は
`swing_memory`（D36 §4.1・§4.2）にあり、本部品はその上で「直近の山・谷（並びにまとめる前）」を
読むだけである。

**状態を持つ**（D36 の決定 D36-6「覚える」、ADR-0049）。D05 §4.5 の「指標の部品は状態を持た
ず、窓だけで決める」（Q11 決定）の例外で、扱いは ADR-0049 に置いた。run の最初の評価で窓の
`window_bars` 本から山と谷を作り直し（準備）、その後は足をまたいで覚える。

| 出力 | 中身 | 出さない回 |
|---|---|---|
| `last_high` | 直近の確定した山の高値 | run の中で山がまだ1つも無い（D36 の仮置き 19） |
| `low_since_high` | 直近の山の次の足から今の足までの安値の最小 | 同上 |
| `last_low` | 直近の確定した谷の安値 | run の中で谷がまだ1つも無い |
| `high_since_low` | 直近の谷の次の足から今の足までの高値の最大 | 同上 |

作り直し（D36 §4.2.1 の E4）では直近の山・谷を引き継ぐ（D36 の仮置き 32）ので、作り直しを
理由に出力を省くことは無い。終値は読まない（D36 §4.4 の入力）ので、覚えたものの終値の極値は
空のままである。
"""

from __future__ import annotations

from collections.abc import Mapping

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.strategy.catalog.features.swing_memory import (
    PARAMETER_CONSTRAINT,
    STATE_SPEC,
    STRENGTH_PARAMETER,
    WINDOW_PARAMETER,
    advance,
    read_bars,
    swing_window_input,
)
from odyssey_fx.strategy.catalog.inputs import (
    ResolvedInputsView,
    ResolvedParameterView,
    int_parameter,
)
from odyssey_fx.strategy.catalog.registry import (
    ComponentOutputs,
    ComponentRegistration,
    StatefulImplementation,
    declared_implementation_ref,
)
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.datatypes import PRICE_V1, SWING_MEMORY_V1
from odyssey_fx.strategy.declarations.description import ComponentDescription
from odyssey_fx.strategy.declarations.evaluation import AllowedBarClose, EvaluationSpec
from odyssey_fx.strategy.declarations.specs import OutputSpec, PortKind
from odyssey_fx.strategy.declarations.temporal import (
    AlignmentRequirement,
    AlignmentRule,
    TemporalConstraints,
)
from odyssey_fx.strategy.records.payloads import SwingMemory

__all__ = ["CONTRACT", "IMPLEMENTATION_REF", "REGISTRATION", "evaluate"]

IMPLEMENTATION_REF = declared_implementation_ref("swing_points", 1)


def _price_output() -> OutputSpec:
    return OutputSpec(
        data_type=PRICE_V1, kind=PortKind.VALUE, reference_schema={}, retrigger_mode=None
    )


CONTRACT = ComponentContract(
    component_id="swing_points",
    version=1,
    implementation_ref=IMPLEMENTATION_REF,
    inputs={"highs": swing_window_input(), "lows": swing_window_input()},
    outputs={
        "last_high": _price_output(),
        "low_since_high": _price_output(),
        "last_low": _price_output(),
        "high_since_low": _price_output(),
    },
    parameters={"strength": STRENGTH_PARAMETER, "window_bars": WINDOW_PARAMETER},
    evaluation_spec=EvaluationSpec(allowed=(AllowedBarClose(timeframes=None),), fixed=False),
    state_spec=STATE_SPEC,
    temporal_constraints=TemporalConstraints(
        warmup=None,
        alignment=(
            AlignmentRequirement(
                input_names=("highs", "lows"), rule=AlignmentRule.SAME_OBSERVATION_INTERVAL
            ),
        ),
    ),
    description=ComponentDescription(
        name="スイングハイ・スイングロー",
        template=(
            "{highs}・{lows} の左右 {strength} 本で決めた、直近の確定した山と谷"
            "（run の始めに過去 {window_bars} 本の足から山と谷を作り直し、"
            "その後は足をまたいで覚える）"
        ),
        inputs={
            "highs": (
                "高値の系列。今の足を含む（読めないときはその回を見送る。2 つの系列は同じ足の"
                "区間でそろえる）"
            ),
            "lows": "安値の系列。今の足を含む（読めないときはその回を見送る）",
        },
        outputs={
            "last_high": (
                "直近の確定した山の高値。山は、高値が左の strength 本のどれよりも高く、右の"
                " strength 本のどれ以上でもある足で、右の strength 本が確定した時点で初めて認める"
                "（同じ高さが並んだら先の足）。run の中でまだ山が 1 つも無いときは出さない"
            ),
            "low_since_high": (
                "直近の山の次の足から今の足までの安値の最小（山が無いときは出さない）"
            ),
            "last_low": (
                "直近の確定した谷の安値。谷は、安値が左の strength 本のどれよりも低く、右の"
                " strength 本のどれ以下でもある足で、右の strength 本が確定した時点で初めて認める"
                "（同じ安さが並んだら先の足）。run の中でまだ谷が 1 つも無いときは出さない"
            ),
            "high_since_low": (
                "直近の谷の次の足から今の足までの高値の最大（谷が無いときは出さない）"
            ),
        },
        parameters={
            "strength": "山と谷を決める左右の足の本数",
            "window_bars": (
                "run の始めに山と谷を作り直すために読む足の本数（今の足を含む）。"
                "4 ×（2 × strength ＋ 1）本以上が要る"
            ),
        },
    ),
)


def evaluate(
    inputs: ResolvedInputsView,
    parameters: Mapping[str, ResolvedParameterView],
    state: object,
) -> ComponentOutputs:
    """覚えたものに今の窓を取り込み、直近の山と谷を出す（D36 §4.4）。"""
    if not isinstance(state, SwingMemory):
        raise KernelValueError(f"swing_points state must be a SwingMemory, got {state!r}")
    strength = int_parameter(parameters, "strength")
    window_bars = int_parameter(parameters, "window_bars")
    bars = read_bars(inputs, window_bars=window_bars, with_closes=False)
    memory = advance(state, bars, strength)
    outputs: dict[str, object] = {}
    if memory.last_high is not None:
        outputs["last_high"] = memory.last_high.price
        outputs["low_since_high"] = memory.last_high.low_after
    if memory.last_low is not None:
        outputs["last_low"] = memory.last_low.price
        outputs["high_since_low"] = memory.last_low.high_after
    return ComponentOutputs(outputs=outputs, new_state=memory)


REGISTRATION = ComponentRegistration(
    contract=CONTRACT,
    implementation=StatefulImplementation(evaluate=evaluate, state_type=SWING_MEMORY_V1),
    implementation_ref=IMPLEMENTATION_REF,
    parameter_constraint=PARAMETER_CONSTRAINT,
)
