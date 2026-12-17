"""両方の向きのブレイクアウト `breakout_trigger` v3（D45 §5.1.1、2026-12-17 の人間の決定）。

直近 `lookback` 本（今の足を除く）の高値の最大を終値で上抜けたら買い（`LONG`）、安値の最小を
終値で下抜けたら売り（`SHORT`）の取引機会を出す。v1・v2 は向きをパラメータで片方に固定するので、
戦略の宣言の「取引の入口」の役割（出力 1 つ。D04 §11.3）に、買いと売りの両方をつなげない。基準の
戦略（D45 §5.1。1 時間足の高値と安値のブレイクアウトを買いと売りの両方で 1 本）のために足した版で
ある（D45 の要決定への人間の答え「部品に「両方の向き」の版を足す」）。

**窓の高値と安値をこの部品の中で取る**（D45 §5.1.1 の仮置き A1-1）: 基準の格子は「窓の本数の軸
1 本」（D45 §5.1）で、探索の軸は使用箇所 1 つのパラメータ 1 つにしか掛からない（`ParameterAxis`、
D09 §5.1）。窓の高値と安値を別の部品（`extreme_price` の使用箇所 2 つ）で取ると、軸が 2 本になり
直積で試行が増える。そこで窓を 1 つのパラメータ `lookback` で読む。窓の読み方は `extreme_price`
v1 と同じ（今の足を除く `exclude_latest_bars=1`。今の足の高値を水準にすると、その足の終値は必ず
水準以下になり、上抜けが原理的に起きない）。

**再武装**（D04 §10.4。v1 と同じ `EDGE`）: 状態の 1 つの真偽（`condition_state@v1`。`EDGE` の
契約に許された唯一の状態の型。D05 §5.6 の検査 b）に「前の回に、窓の外（高値の最大より上か、
安値の最小より下）にいたか」を持つ。窓の外にいなかった回の次に、窓の外に出た回でだけ発火し、
外にいる間は再発火しない。窓の中に戻った回で再武装する。

**v1 との違い（受け入れた限界。仮置き A1-2）**: 前の回に高値の側の外にいて、今回いきなり安値の
側の外に出た（1 本で窓の全幅を抜けた）ときは、発火しない（状態は「外にいた」のまま）。v1 の
買いと売りを別々に置けば売りは発火するが、1 つの真偽では区別できない。窓の中に一度戻れば次の
抜けで発火する。

**状態は毎回更新する**（v1 と同じ）。入力が読めず評価を見送った回は更新しない（ランタイムの責務。
D05 §6.5）。部品が返すのは向きと根拠値（抜けた水準）だけで、識別子・銘柄・対象区間はランタイムが
付ける（D05 §4.2）。窓の高値の最大が安値の最小より低いことは足の定義から起きないので、両方の
条件が同時に成り立つことは無い（起きたら上流の取り違えとして部品の失敗にする）。
"""

from __future__ import annotations

from collections.abc import Mapping

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.strategy.catalog.inputs import (
    ResolvedInputsView,
    ResolvedParameterView,
    int_parameter,
    price_payload,
    price_window,
)
from odyssey_fx.strategy.catalog.registry import (
    ComponentOutputs,
    ComponentRegistration,
    StatefulImplementation,
    declared_implementation_ref,
)
from odyssey_fx.strategy.catalog.triggers.breakout import BREAKOUT_LEVEL_KEY
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.datatypes import CONDITION_STATE_V1, OPPORTUNITY_V1, PRICE_V1
from odyssey_fx.strategy.declarations.description import ComponentDescription
from odyssey_fx.strategy.declarations.evaluation import AllowedBarClose, EvaluationSpec
from odyssey_fx.strategy.declarations.missing import SkipEvaluation
from odyssey_fx.strategy.declarations.read_spec import (
    BarsWindow,
    HistoryWindow,
    LatestAvailable,
    ParameterRef,
)
from odyssey_fx.strategy.declarations.specs import (
    BoolValue,
    InputArity,
    InputSpec,
    NumericBounds,
    OutputSpec,
    ParameterSpec,
    ParameterType,
    PortKind,
    RetriggerMode,
    UnitRef,
)
from odyssey_fx.strategy.declarations.state_spec import (
    LiteralInitialState,
    ResetTrigger,
    StateSpec,
)
from odyssey_fx.strategy.declarations.temporal import TemporalConstraints
from odyssey_fx.strategy.records.payloads import (
    ConditionState,
    OpportunityContent,
    TradeDirection,
)

__all__ = ["CONTRACT_V3", "IMPLEMENTATION_REF", "REGISTRATION_V3", "evaluate"]

#: v1・v2 と計算が違うので、実装の識別子を分ける（D05 §5.5 の 5。版を上げるのでなく別の実装）。
IMPLEMENTATION_REF = declared_implementation_ref("breakout_trigger_both_sides", 1)


def _window_input() -> InputSpec:
    """`extreme_price` v1 の `prices` と同じ読み方（今の足を除く直近 `lookback` 本）。"""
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


CONTRACT_V3 = ComponentContract(
    component_id="breakout_trigger",
    version=3,
    implementation_ref=IMPLEMENTATION_REF,
    inputs={
        "price": InputSpec(
            data_type=PRICE_V1,
            kind=PortKind.VALUE,
            arity=InputArity(min_count=1, max_count=1),
            read_spec=LatestAvailable(max_age=None, on_missing=SkipEvaluation()),
        ),
        "highs": _window_input(),
        "lows": _window_input(),
    },
    outputs={
        "opportunity": OutputSpec(
            data_type=OPPORTUNITY_V1,
            kind=PortKind.EVENT,
            reference_schema={BREAKOUT_LEVEL_KEY: PRICE_V1},
            retrigger_mode=RetriggerMode.EDGE,
        )
    },
    parameters={
        # `extreme_price` v1 の `lookback` と同じ範囲（D05 §4.3(1)）。
        "lookback": ParameterSpec(
            value_type=ParameterType.INT,
            unit=UnitRef.BARS,
            bounds=NumericBounds(minimum=2, maximum=500),
        ),
    },
    evaluation_spec=EvaluationSpec(allowed=(AllowedBarClose(timeframes=None),), fixed=False),
    state_spec=StateSpec(
        state_type=CONDITION_STATE_V1,
        initial=LiteralInitialState({"satisfied": BoolValue(False)}),
        reset_on=(ResetTrigger.RUN_START,),
    ),
    temporal_constraints=TemporalConstraints(warmup=None, alignment=()),
    description=ComponentDescription(
        name="ブレイクアウト（買いと売りの両方）",
        template=(
            "{price} が {highs} の直近 {lookback} 本（今の足を除く）の最大を上に抜けたら買い、"
            "{lows} の直近 {lookback} 本の最小を下に抜けたら売り"
        ),
        inputs={
            "price": "高値の最大・安値の最小と比べる価格（読めないときはその回を見送る）",
            "highs": "最大を探す高値の系列（読めないときはその回を見送る）",
            "lows": "最小を探す安値の系列（読めないときはその回を見送る）",
        },
        outputs={
            "opportunity": (
                "取引機会（向きと、抜けた水準を持つ）。窓の中にいた状態から外に出た足でだけ出し、"
                "外にいる間は出さない。run の最初の回は、1 つ前を「窓の中」とみなす。高値の側の外に"
                "いた次の足でいきなり安値の側の外に出たときは出さない（窓の中に戻ってから次に抜けた"
                "足で出す）"
            )
        },
        parameters={"lookback": "さかのぼる足の本数（今の足は数えない）。高値と安値で同じ本数"},
    ),
)


def evaluate(
    inputs: ResolvedInputsView,
    parameters: Mapping[str, ResolvedParameterView],
    state: object,
) -> ComponentOutputs:
    """窓の外に出た評価でだけ、出た側の向きの取引機会を出す（D45 §5.1.1）。"""
    if not isinstance(state, ConditionState):
        raise KernelValueError(f"breakout_trigger@v3 state must be a ConditionState, got {state!r}")
    lookback = int_parameter(parameters, "lookback")
    highs = price_window(inputs, "highs")
    lows = price_window(inputs, "lows")
    for name, window in (("highs", highs), ("lows", lows)):
        if len(window) != lookback:
            raise KernelValueError(
                f"breakout_trigger@v3 expected {lookback} bars in {name!r}, got {len(window)}"
            )
    price = price_payload(inputs, "price")
    upper = max(highs)
    lower = min(lows)
    above = price > upper
    below = price < lower
    if above and below:  # pragma: no cover - 高値の最大 < 安値の最小 は足の定義から起きない
        raise KernelValueError(
            f"breakout_trigger@v3 found the highest high {upper} below the lowest low {lower}"
        )
    outside = above or below
    outputs: dict[str, object] = {}
    if outside and not state.satisfied:
        direction = TradeDirection.LONG if above else TradeDirection.SHORT
        outputs["opportunity"] = OpportunityContent(
            direction=direction,
            reference_values={BREAKOUT_LEVEL_KEY: upper if above else lower},
        )
    return ComponentOutputs(outputs=outputs, new_state=ConditionState(outside))


REGISTRATION_V3 = ComponentRegistration(
    contract=CONTRACT_V3,
    implementation=StatefulImplementation(evaluate=evaluate, state_type=CONDITION_STATE_V1),
    implementation_ref=IMPLEMENTATION_REF,
)
