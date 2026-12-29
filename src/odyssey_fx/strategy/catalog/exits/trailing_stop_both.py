"""建玉の向きで水準を選ぶトレーリングストップ `trailing_stop` v2（D45 §5.1.1）。

2026-12-17 の人間の決定で足した版。

v1 は候補の水準 1 つを読み、建玉が買いなら上へ、売りなら下へ動くときだけ損切りを動かす。買いの
候補（価格の下に置く）と売りの候補（価格の上に置く）は別の値なので、両方の向きの建玉を持つ戦略
（`breakout_trigger` v3）では水準 1 つでは足りない。v2 は買い用の候補 `long_level` と売り用の候補
`short_level` を受け、**保有中の建玉の向き**で片方を選ぶ（D45 の要決定への人間の答え「部品に
「両方の向き」の版を足す」）。

選んだ後の規則は v1 と同じ: 選んだ候補が今の有効な損切りより有利な側（買いなら高い、売りなら低い）に
あるときだけ `UpdateStop` を返し、それ以外は出力を出さない（不利な向きには動かさない）。有効な
損切りを持たない建玉は比べる基準が無いので、欠損に読み替えず部品の失敗にする。v1 と同じ結果に
なることはテストで確かめる（v1 の評価に選んだ候補を渡した結果と一致する）。

**2 つの候補のどちらかが読めない回は見送る**（人間の決定 A1-4。`level_stop_loss` v3 と同じ理由）。
この部品は建玉がある足の確定でだけ評価される（D05 §6.11）。
"""

from __future__ import annotations

from collections.abc import Mapping

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.strategy.catalog.inputs import (
    ResolvedInputsView,
    ResolvedParameterView,
    position_context,
    price_payload,
)
from odyssey_fx.strategy.catalog.registry import (
    ComponentOutputs,
    ComponentRegistration,
    StatelessImplementation,
    declared_implementation_ref,
)
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.datatypes import (
    MANAGEMENT_ACTION_V1,
    POSITION_CONTEXT_V1,
    PRICE_V1,
)
from odyssey_fx.strategy.declarations.description import ComponentDescription
from odyssey_fx.strategy.declarations.evaluation import AllowedBarClose, EvaluationSpec
from odyssey_fx.strategy.declarations.missing import SkipEvaluation
from odyssey_fx.strategy.declarations.read_spec import CurrentContext, LatestAvailable
from odyssey_fx.strategy.declarations.specs import InputArity, InputSpec, OutputSpec, PortKind
from odyssey_fx.strategy.declarations.temporal import TemporalConstraints
from odyssey_fx.strategy.records.payloads import TradeDirection, UpdateStop

__all__ = ["CONTRACT_V2", "IMPLEMENTATION_REF", "REGISTRATION_V2", "evaluate"]

#: v1 と計算が違う（向きで候補を選ぶ）ので、実装の識別子を分ける（D05 §5.5 の 5）。
IMPLEMENTATION_REF = declared_implementation_ref("trailing_stop_both_sides", 1)


def _level_input() -> InputSpec:
    return InputSpec(
        data_type=PRICE_V1,
        kind=PortKind.VALUE,
        arity=InputArity(min_count=1, max_count=1),
        read_spec=LatestAvailable(max_age=None, on_missing=SkipEvaluation()),
    )


CONTRACT_V2 = ComponentContract(
    component_id="trailing_stop",
    version=2,
    implementation_ref=IMPLEMENTATION_REF,
    inputs={
        "position": InputSpec(
            data_type=POSITION_CONTEXT_V1,
            kind=PortKind.VALUE,
            arity=InputArity(min_count=1, max_count=1),
            read_spec=CurrentContext(),
        ),
        "long_level": _level_input(),
        "short_level": _level_input(),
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
        name="トレーリングストップ（買いと売りで水準を選ぶ）",
        template=(
            "{position} が買いなら {long_level}、売りなら {short_level} を候補にし、候補が今の"
            "損切りより有利な側にあれば、損切りを候補に動かす"
        ),
        inputs={
            "position": (
                "保有中の建玉（向きと今の損切りの価格）。建玉がある間、足が確定するたびに動く"
            ),
            "long_level": (
                "買いの建玉の新しい損切りの候補の価格（読めないときは、売りの建玉でもその回を"
                "見送る）"
            ),
            "short_level": (
                "売りの建玉の新しい損切りの候補の価格（読めないときは、買いの建玉でもその回を"
                "見送る）"
            ),
        },
        outputs={
            "action": (
                "損切りを動かす指示。買いなら上へ、売りなら下へ動くときだけ出し、"
                "不利な向きには動かさない"
            )
        },
        parameters={},
    ),
)


def evaluate(
    inputs: ResolvedInputsView, parameters: Mapping[str, ResolvedParameterView]
) -> ComponentOutputs:
    """建玉の向きで選んだ候補が有利な向きにあるときだけ、損切りの更新を返す（D45 §5.1.1）。"""
    del parameters  # パラメータを持たない。
    position = position_context(inputs, "position")
    long_side = position.direction is TradeDirection.LONG
    level = price_payload(inputs, "long_level" if long_side else "short_level")
    current = position.effective_stop_loss
    if current is None:
        raise KernelValueError(
            "trailing_stop@v2 needs an effective stop loss on the position to compare against"
        )
    tightens = level > current if long_side else level < current
    if not tightens:
        return ComponentOutputs(outputs={})
    return ComponentOutputs(outputs={"action": UpdateStop(stop_loss=level)})


REGISTRATION_V2 = ComponentRegistration(
    contract=CONTRACT_V2,
    implementation=StatelessImplementation(evaluate=evaluate),
    implementation_ref=IMPLEMENTATION_REF,
)
