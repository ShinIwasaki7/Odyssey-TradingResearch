"""条件で手仕舞いするトレーリングストップ `trailing_stop_with_exit` v1（D36 §4.8）。

1. 保有を続ける条件 `hold` が成り立たないなら、全数量の成行の決済（`ClosePosition`）を返す
   （建玉の向きは問わない）。
2. そうでなければ、既存の `trailing_stop` v1 と同じ規則で、`level` が今の有効な損切り水準より
   有利な側にあるときだけ `UpdateStop(level)` を返す。
3. それ以外は出力を出さない。手仕舞いと引き上げを同じ回に両方は出さない（手仕舞いが優先）。

**1 つの部品にまとめた理由**（D36 仮置き 26）: 戦略の決済の役割は出力 1 つだけ（D04 §11.3）で、
決済の要求は他の部品の入力につなげない（D04 §6.1）。追従と手仕舞いを別の部品にすると、2 つの
決済の要求を 1 つにまとめる配線が書けない。

**2 は既存の `trailing_stop` の評価をそのまま呼ぶ**。入力の名前（`position`・`level`）が同じ
なので、条件が成り立つ間の振る舞いが既存の部品と同じであることを、規則を写さずに保つ。既存の
部品は変えない（D36 §12）。そのため、有効な損切り水準を持たない建玉は、2 に進んだときだけ
既存の部品と同じく部品の失敗になる（欠損に読み替えない）。1 の手仕舞いは損切り水準を読まない。

**状態を持たない**。3 つの入力はどれも読めないとその回を見送る（D36 仮置き 28）。この部品は
建玉がある足の確定でだけ評価される（D05 §6.11）。返した全数量決済は、同じ判断時点の受付
（rank 10）で決済の注文になり、次の執行足の始値で約定する（D06 §4.2 の手順 6・§6.2）。
同じ判断時点の損切りの更新とぶつかったときに決済が勝つ規則（D06 §4.2 の手順 6）は受付の
責務で、この部品は同じ回に両方を返さないことで、その衝突を自分では作らない。
"""

from __future__ import annotations

from collections.abc import Mapping

from odyssey_fx.strategy.catalog.exits import trailing_stop
from odyssey_fx.strategy.catalog.inputs import (
    ResolvedInputsView,
    ResolvedParameterView,
    condition_payload,
)
from odyssey_fx.strategy.catalog.registry import (
    ComponentOutputs,
    ComponentRegistration,
    StatelessImplementation,
    declared_implementation_ref,
)
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.datatypes import (
    CONDITION_STATE_V1,
    MANAGEMENT_ACTION_V1,
    POSITION_CONTEXT_V1,
    PRICE_V1,
)
from odyssey_fx.strategy.declarations.description import ComponentDescription
from odyssey_fx.strategy.declarations.evaluation import AllowedBarClose, EvaluationSpec
from odyssey_fx.strategy.declarations.missing import SkipEvaluation
from odyssey_fx.strategy.declarations.read_spec import CurrentContext, LatestAvailable
from odyssey_fx.strategy.declarations.specs import (
    InputArity,
    InputSpec,
    OutputSpec,
    PortKind,
)
from odyssey_fx.strategy.declarations.temporal import TemporalConstraints
from odyssey_fx.strategy.records.payloads import ClosePosition

__all__ = ["CONTRACT", "IMPLEMENTATION_REF", "REGISTRATION", "evaluate"]

IMPLEMENTATION_REF = declared_implementation_ref("trailing_stop_with_exit", 1)

CONTRACT = ComponentContract(
    component_id="trailing_stop_with_exit",
    version=1,
    implementation_ref=IMPLEMENTATION_REF,
    inputs={
        "position": InputSpec(
            data_type=POSITION_CONTEXT_V1,
            kind=PortKind.VALUE,
            arity=InputArity(min_count=1, max_count=1),
            read_spec=CurrentContext(),
        ),
        "level": InputSpec(
            data_type=PRICE_V1,
            kind=PortKind.VALUE,
            arity=InputArity(min_count=1, max_count=1),
            read_spec=LatestAvailable(max_age=None, on_missing=SkipEvaluation()),
        ),
        "hold": InputSpec(
            data_type=CONDITION_STATE_V1,
            kind=PortKind.VALUE,
            arity=InputArity(min_count=1, max_count=1),
            read_spec=LatestAvailable(max_age=None, on_missing=SkipEvaluation()),
        ),
    },
    outputs={
        "action": OutputSpec(
            data_type=MANAGEMENT_ACTION_V1,
            kind=PortKind.COMMAND,
            reference_schema={},
            retrigger_mode=None,
        )
    },
    parameters={},
    evaluation_spec=EvaluationSpec(allowed=(AllowedBarClose(timeframes=None),), fixed=False),
    state_spec=None,
    temporal_constraints=TemporalConstraints(warmup=None, alignment=()),
    description=ComponentDescription(
        name="トレーリングストップ（条件で手仕舞い）",
        template=(
            "{hold} が成り立たなくなったら {position} を成行で全数量決済し、成り立つ間は"
            "損切りを {level} まで、有利な向きにだけ動かす"
        ),
        inputs={
            "position": (
                "保有中の建玉（向きと今の損切りの価格）。建玉がある間、足が確定するたびに動く"
            ),
            "level": "新しい損切りの候補の価格（読めないときはその回を見送る）",
            "hold": (
                "保有を続ける条件。成り立たなくなった回に手仕舞う（読めないときはその回を見送る）"
            ),
        },
        outputs={
            "action": (
                "手仕舞い（成行で全数量を決済する指示）か、損切りを動かす指示。"
                "手仕舞う回は損切りを動かさない。損切りは買いなら上へ、売りなら下へ動くときだけ"
                "動かし、不利な向きには動かさない"
            )
        },
        parameters={},
    ),
)


def evaluate(
    inputs: ResolvedInputsView, parameters: Mapping[str, ResolvedParameterView]
) -> ComponentOutputs:
    """条件が崩れたら全数量決済、そうでなければ追従の損切りの更新を返す（D36 §4.8）。"""
    if not condition_payload(inputs, "hold").satisfied:
        return ComponentOutputs(outputs={"action": ClosePosition()})
    return trailing_stop.evaluate(inputs, parameters)


REGISTRATION = ComponentRegistration(
    contract=CONTRACT,
    implementation=StatelessImplementation(evaluate=evaluate),
    implementation_ref=IMPLEMENTATION_REF,
)
