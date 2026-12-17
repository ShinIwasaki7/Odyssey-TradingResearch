"""向きで水準を選ぶ初期の損切り `level_stop_loss` v3（D45 §5.1.1、2026-12-17 の人間の決定）。

v1 は接続された水準 1 つをそのまま損切りの価格にする。買いの損切りは価格の下、売りの損切りは
価格の上に置くので、両方の向きの取引機会を出す戦略（`breakout_trigger` v3）では、水準 1 つでは
足りない。v3 は買い用の水準 `long_level` と売り用の水準 `short_level` を受け、**届いた取引機会の
向き**で片方を選んで損切りの価格にする（D45 の要決定への人間の答え「部品に「両方の向き」の版を
足す」）。

選んだ後の扱いは v1 と同じ: 解決済みの絶対価格を渡し（距離では渡さない）、価格の刻みに丸めず、
利確は持たない（`take_profit=None`）。損切りが向きと整合するか（買いなら約定価格より下か）の検査は
受付の責務で、ここでは行わない（D05 §4.3(4)）。

**2 つの水準のどちらかが読めない回は見送る**（人間の決定 A1-4）: 入力の読み方は契約が固定し、
取引機会の向きでは変えられない（D04 §4.1）。使わない側の水準が読めないだけでも見送りになる。
両方を同じ判断時点に同じ材料（終値と ATR）から作る基準の戦略（D45 §5.1）では起きない。
"""

from __future__ import annotations

from collections.abc import Mapping

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.strategy.catalog.inputs import (
    ResolvedInputsView,
    ResolvedParameterView,
    price_payload,
    single_payload,
)
from odyssey_fx.strategy.catalog.registry import (
    ComponentOutputs,
    ComponentRegistration,
    StatelessImplementation,
    declared_implementation_ref,
)
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.datatypes import (
    OPPORTUNITY_V1,
    PRICE_V1,
    PROTECTION_LEVELS_V1,
)
from odyssey_fx.strategy.declarations.description import ComponentDescription
from odyssey_fx.strategy.declarations.evaluation import AllowedInputEvent, EvaluationSpec
from odyssey_fx.strategy.declarations.missing import SkipEvaluation
from odyssey_fx.strategy.declarations.read_spec import DeliveredEvent, LatestAvailable
from odyssey_fx.strategy.declarations.specs import InputArity, InputSpec, OutputSpec, PortKind
from odyssey_fx.strategy.declarations.temporal import TemporalConstraints
from odyssey_fx.strategy.records.payloads import Opportunity, ProtectionLevels, TradeDirection

__all__ = ["CONTRACT_V3", "IMPLEMENTATION_REF", "REGISTRATION_V3", "evaluate"]

#: v1・v2 と計算が違う（向きで水準を選ぶ）ので、実装の識別子を分ける（D05 §5.5 の 5）。
IMPLEMENTATION_REF = declared_implementation_ref("level_stop_loss_both_sides", 1)


def _level_input() -> InputSpec:
    return InputSpec(
        data_type=PRICE_V1,
        kind=PortKind.VALUE,
        arity=InputArity(min_count=1, max_count=1),
        read_spec=LatestAvailable(max_age=None, on_missing=SkipEvaluation()),
    )


CONTRACT_V3 = ComponentContract(
    component_id="level_stop_loss",
    version=3,
    implementation_ref=IMPLEMENTATION_REF,
    inputs={
        "opportunity": InputSpec(
            data_type=OPPORTUNITY_V1,
            kind=PortKind.EVENT,
            arity=InputArity(min_count=1, max_count=1),
            read_spec=DeliveredEvent(),
        ),
        "long_level": _level_input(),
        "short_level": _level_input(),
    },
    outputs={
        "protection": OutputSpec(
            data_type=PROTECTION_LEVELS_V1,
            kind=PortKind.COMMAND,
            reference_schema={},
            retrigger_mode=None,
        )
    },
    parameters={},
    evaluation_spec=EvaluationSpec(
        allowed=(AllowedInputEvent(input_names=("opportunity",)),), fixed=False
    ),
    state_spec=None,
    temporal_constraints=TemporalConstraints(warmup=None, alignment=()),
    description=ComponentDescription(
        name="ストップロス（買いと売りで水準を選ぶ）",
        template=(
            "{opportunity} が届いた時点で、買いなら {long_level}、売りなら {short_level} を、"
            "損切りの価格にする"
        ),
        inputs={
            "opportunity": "損切りを決める取引機会（届いたときに動く。向きで水準を選ぶ）",
            "long_level": (
                "買いのときの損切りの価格の水準（読めないときは、売りのときもその回を見送る）"
            ),
            "short_level": (
                "売りのときの損切りの価格の水準（読めないときは、買いのときもその回を見送る）"
            ),
        },
        outputs={"protection": "初期の損切りの価格。利確はこの部品では決めない"},
        parameters={},
    ),
)


def evaluate(
    inputs: ResolvedInputsView, parameters: Mapping[str, ResolvedParameterView]
) -> ComponentOutputs:
    """取引機会の向きで選んだ水準を、初期の損切りの価格として凍結する（D45 §5.1.1）。"""
    del parameters  # パラメータを持たない。
    opportunity = single_payload(inputs, "opportunity")
    if not isinstance(opportunity, Opportunity):
        raise KernelValueError(
            f"level_stop_loss@v3 input 'opportunity' must carry an Opportunity, got {opportunity!r}"
        )
    name = "long_level" if opportunity.direction is TradeDirection.LONG else "short_level"
    level = price_payload(inputs, name)
    return ComponentOutputs(
        outputs={"protection": ProtectionLevels(stop_loss=level, take_profit=None)}
    )


REGISTRATION_V3 = ComponentRegistration(
    contract=CONTRACT_V3,
    implementation=StatelessImplementation(evaluate=evaluate),
    implementation_ref=IMPLEMENTATION_REF,
)
