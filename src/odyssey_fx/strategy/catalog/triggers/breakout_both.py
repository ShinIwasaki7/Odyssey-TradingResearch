"""両方の向きのブレイクアウト `breakout_trigger` v3（D45 §5.1.1、2026-12-17 の人間の決定）。

価格が上の水準 `upper` を上抜けたら買い（`LONG`）、下の水準 `lower` を下抜けたら売り（`SHORT`）の
取引機会を出す。v1・v2 は向きをパラメータで片方に固定するので、戦略の宣言の「取引の入口」の役割
（出力 1 つ。D04 §11.3）に、買いと売りの両方をつなげない。基準の戦略（D45 §5.1。1 時間足の高値と
安値のブレイクアウトを買いと売りの両方で 1 本）のために足した版である（D45 の決定 A-1「部品に
「両方の向き」の版を足す」）。

**水準は外から受ける**（人間の決定 A1-1 (c)）: 基準の戦略では、窓の高値の最大と安値の最小を
同時に出す `extreme_price` v2 の 2 つの出力をつなぐ。ほかの水準（移動平均の線など）もつなげる。

**再武装は向きごとに持つ**（D04 §10.4 の `EDGE`、人間の決定 A1-2 (b)）: 状態
`side_condition_state@v1` に「前の回に、上の水準より上にいたか」と「下の水準より下にいたか」を
別々に持つ。買いは上にいなかった回の次に上へ出た回でだけ、売りは下にいなかった回の次に下へ出た
回でだけ発火する。そのため、前の足で上に抜けていて次の 1 本でいきなり下に抜けたときも、売りの
合図を出す（人工の例: 水準 150.00〜150.24、前の足の終値 150.30、次の足の終値 149.90 で売り）。
上にいる間は買いを、下にいる間は売りを再発火しない。水準の内側に戻った向きは再武装する。

**状態は毎回更新する**（v1 と同じ）。入力が読めず評価を見送った回は更新しない（ランタイムの
責務。D05 §6.5）。部品が返すのは向きと根拠値（抜けた水準）だけで、識別子・銘柄・対象区間は
ランタイムが付ける（D05 §4.2）。

**上の水準が下の水準より低い回**（人間の決定 R2-1）: 価格が両方を同時に抜けたことになり、向きが
決まらないので、上流の取り違えとして部品の失敗にする。`extreme_price` v2 の 2 つの出力では、
同じ窓の高値の最大は安値の最小以上なので起きない。
"""

from __future__ import annotations

from collections.abc import Mapping

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.strategy.catalog.inputs import (
    ResolvedInputsView,
    ResolvedParameterView,
    price_payload,
)
from odyssey_fx.strategy.catalog.registry import (
    ComponentOutputs,
    ComponentRegistration,
    StatefulImplementation,
    declared_implementation_ref,
)
from odyssey_fx.strategy.catalog.triggers.breakout import BREAKOUT_LEVEL_KEY
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.datatypes import (
    OPPORTUNITY_V1,
    PRICE_V1,
    SIDE_CONDITION_STATE_V1,
)
from odyssey_fx.strategy.declarations.description import ComponentDescription
from odyssey_fx.strategy.declarations.evaluation import AllowedBarClose, EvaluationSpec
from odyssey_fx.strategy.declarations.missing import SkipEvaluation
from odyssey_fx.strategy.declarations.read_spec import LatestAvailable
from odyssey_fx.strategy.declarations.specs import (
    BoolValue,
    InputArity,
    InputSpec,
    OutputSpec,
    PortKind,
    RetriggerMode,
)
from odyssey_fx.strategy.declarations.state_spec import (
    LiteralInitialState,
    ResetTrigger,
    StateSpec,
)
from odyssey_fx.strategy.declarations.temporal import TemporalConstraints
from odyssey_fx.strategy.records.payloads import (
    OpportunityContent,
    SideConditionState,
    TradeDirection,
)

__all__ = ["CONTRACT_V3", "IMPLEMENTATION_REF", "REGISTRATION_V3", "evaluate"]

#: v1・v2 と計算が違うので、実装の識別子を分ける（D05 §5.5 の 5。版を上げるのでなく別の実装）。
IMPLEMENTATION_REF = declared_implementation_ref("breakout_trigger_both_sides", 1)


def _latest_price() -> InputSpec:
    return InputSpec(
        data_type=PRICE_V1,
        kind=PortKind.VALUE,
        arity=InputArity(min_count=1, max_count=1),
        read_spec=LatestAvailable(max_age=None, on_missing=SkipEvaluation()),
    )


CONTRACT_V3 = ComponentContract(
    component_id="breakout_trigger",
    version=3,
    implementation_ref=IMPLEMENTATION_REF,
    inputs={"price": _latest_price(), "upper": _latest_price(), "lower": _latest_price()},
    outputs={
        "opportunity": OutputSpec(
            data_type=OPPORTUNITY_V1,
            kind=PortKind.EVENT,
            reference_schema={BREAKOUT_LEVEL_KEY: PRICE_V1},
            retrigger_mode=RetriggerMode.EDGE,
        )
    },
    parameters={},
    evaluation_spec=EvaluationSpec(allowed=(AllowedBarClose(timeframes=None),), fixed=False),
    state_spec=StateSpec(
        state_type=SIDE_CONDITION_STATE_V1,
        initial=LiteralInitialState(
            {"long_satisfied": BoolValue(False), "short_satisfied": BoolValue(False)}
        ),
        reset_on=(ResetTrigger.RUN_START,),
    ),
    temporal_constraints=TemporalConstraints(warmup=None, alignment=()),
    description=ComponentDescription(
        name="ブレイクアウト（買いと売りの両方）",
        template="{price} が {upper} を上に抜けたら買い、{lower} を下に抜けたら売り",
        inputs={
            "price": "水準と比べる価格（読めないときはその回を見送る）",
            "upper": "上に抜けたら買う水準（読めないときはその回を見送る）",
            "lower": "下に抜けたら売る水準（読めないときはその回を見送る）",
        },
        outputs={
            "opportunity": (
                "取引機会（向きと、抜けた水準を持つ）。買いは上の水準より上に出た足でだけ、売りは"
                "下の水準より下に出た足でだけ出し、出たままの間は出さない。上に出ていた次の足で"
                "いきなり下に出たときも売りを出す。run の最初の回は、1 つ前を"
                "「どちらにも出ていない」とみなす"
            )
        },
        parameters={},
    ),
)


def evaluate(
    inputs: ResolvedInputsView,
    parameters: Mapping[str, ResolvedParameterView],
    state: object,
) -> ComponentOutputs:
    """向きごとに、水準の外へ出た評価でだけ、その向きの取引機会を出す（D45 §5.1.1）。"""
    del parameters  # パラメータを持たない。
    if not isinstance(state, SideConditionState):
        raise KernelValueError(
            f"breakout_trigger@v3 state must be a SideConditionState, got {state!r}"
        )
    price = price_payload(inputs, "price")
    upper = price_payload(inputs, "upper")
    lower = price_payload(inputs, "lower")
    above = price > upper
    below = price < lower
    if above and below:
        raise KernelValueError(
            f"breakout_trigger@v3 got an upper level {upper} below the lower level {lower}"
        )
    outputs: dict[str, object] = {}
    if above and not state.long_satisfied:
        outputs["opportunity"] = OpportunityContent(
            direction=TradeDirection.LONG, reference_values={BREAKOUT_LEVEL_KEY: upper}
        )
    elif below and not state.short_satisfied:
        outputs["opportunity"] = OpportunityContent(
            direction=TradeDirection.SHORT, reference_values={BREAKOUT_LEVEL_KEY: lower}
        )
    return ComponentOutputs(
        outputs=outputs,
        new_state=SideConditionState(long_satisfied=above, short_satisfied=below),
    )


REGISTRATION_V3 = ComponentRegistration(
    contract=CONTRACT_V3,
    implementation=StatefulImplementation(evaluate=evaluate, state_type=SIDE_CONDITION_STATE_V1),
    implementation_ref=IMPLEMENTATION_REF,
)
