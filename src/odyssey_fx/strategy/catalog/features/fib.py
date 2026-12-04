"""フィボナッチ・リトレースメント `fib_retracement` v1（D36 §4.6、ADR-0049）。

覚えた山と谷の並びの直近の波から、比率で戻した 2 本の線（帯）と、山の後の最安値（押しの
最安値）を出す。山と谷の見つけ方・覚え方は `swing_memory`（D36 §4.1・§4.2）にあり、本部品は
その上で計算するだけである。

**波**（`direction=UP`）: 並びの最後の山 H と、その直前の谷 L（谷 → 山）。次のどちらかなら無効
（D36 §3.1）:

1. H の足より後の終値が L を下回った（起点を割った。終値で判定する。仮置き 5）。
2. H の足より後の高値が H を上回った（波が伸びている途中。仮置き 6）。

**線**（D36-10 の比率はパラメータ）:

    浅い線 = H − shallow_ratio ×（H − L）
    深い線 = H − deep_ratio ×（H − L）
    押しの最安値 = min（H の足の安値、H の足より後の安値）（D36-4、仮置き 24）

`DOWN` は上下逆（波は山 → 谷、線は L ＋ 比率 ×（H − L）、押しの最高値は谷の足を含めた後の
高値の最大）。

| 出力 | 出さない回 |
|---|---|
| `valid`（有効な波があるか） | 無し（評価が決着した回は必ず出す） |
| `shallow_level`・`deep_level`・`wave_origin`・`wave_extreme`・`pullback_extreme` | `valid` が偽 |

**数値**: 10 進数（有効桁 28）で計算し、価格の刻みに丸めない（仮置き 10）。比率はランタイムが
厳密な 10 進数に直して渡す（D05 §4.4）。有効な波では H ≥ L になる（H の後の足の終値は L 以上で、
高値は H 以下なので）。

**状態を持つ**（D36-6、ADR-0049。D05 §4.5 の例外）。
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price
from odyssey_fx.strategy.catalog.features.swing_memory import (
    DIRECTION_PARAMETER,
    DIRECTIONS,
    STATE_SPEC,
    STRENGTH_PARAMETER,
    UP,
    WINDOW_PARAMETER,
    advance,
    read_bars,
    swing_window_input,
    window_holds_swing_spans,
)
from odyssey_fx.strategy.catalog.inputs import (
    ResolvedInputsView,
    ResolvedParameterView,
    decimal_parameter,
    int_parameter,
    str_parameter,
)
from odyssey_fx.strategy.catalog.registry import (
    ComponentOutputs,
    ComponentRegistration,
    ParameterConstraint,
    StatefulImplementation,
    declared_implementation_ref,
)
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.datatypes import (
    CONDITION_STATE_V1,
    PRICE_V1,
    SWING_MEMORY_V1,
    DataTypeRef,
)
from odyssey_fx.strategy.declarations.description import ComponentDescription
from odyssey_fx.strategy.declarations.evaluation import AllowedBarClose, EvaluationSpec
from odyssey_fx.strategy.declarations.specs import (
    FloatValue,
    NumericBounds,
    OutputSpec,
    ParameterSpec,
    ParameterType,
    PortKind,
    UnitRef,
)
from odyssey_fx.strategy.declarations.temporal import (
    AlignmentRequirement,
    AlignmentRule,
    TemporalConstraints,
)
from odyssey_fx.strategy.records.payloads import ConditionState, SwingKind, SwingMemory, SwingPoint

__all__ = [
    "CONTRACT",
    "IMPLEMENTATION_REF",
    "PARAMETER_CONSTRAINT",
    "REGISTRATION",
    "evaluate",
    "latest_wave",
]

IMPLEMENTATION_REF = declared_implementation_ref("fib_retracement", 1)

#: 価格の出力（`valid` が成り立つ回だけ出す）。
PRICE_OUTPUTS = ("shallow_level", "deep_level", "wave_origin", "wave_extreme", "pullback_extreme")

#: 比率（D36 の仮置き 9）: 小数・単位 `RATIO`、0 より大きく 1 より小さい。
_RATIO_PARAMETER = ParameterSpec(
    value_type=ParameterType.FLOAT,
    unit=UnitRef.RATIO,
    bounds=NumericBounds(minimum=0, maximum=1, minimum_inclusive=False, maximum_inclusive=False),
)


def _output(data_type: DataTypeRef) -> OutputSpec:
    return OutputSpec(
        data_type=data_type, kind=PortKind.VALUE, reference_schema={}, retrigger_mode=None
    )


def _float(parameters: Mapping[str, ResolvedParameterView], name: str) -> float:
    value = parameters[name].value
    if not isinstance(value, FloatValue):
        raise KernelValueError(f"{name} must be a float, got {value!r}")
    return value.value


def _parameters_hold(parameters: Mapping[str, ResolvedParameterView]) -> bool:
    """窓とパラメータの関係（仮置き 8）と、浅い線の比率 < 深い線の比率（仮置き 9）。"""
    return window_holds_swing_spans(parameters) and _float(parameters, "shallow_ratio") < _float(
        parameters, "deep_ratio"
    )


#: 登録が持つパラメータどうしの関係（D05 §4.1 の検査 e。関係は登録 1 件につき 1 つにまとめる）。
PARAMETER_CONSTRAINT = ParameterConstraint(
    reads=("window_bars", "strength", "shallow_ratio", "deep_ratio"),
    check=_parameters_hold,
    message=(
        "準備の窓の中で山と谷が並ばない（window_bars >= 4 * (2 * strength + 1) が要る）か、"
        "浅い線の比率が深い線の比率以上である（shallow_ratio < deep_ratio が要る）"
    ),
)


CONTRACT = ComponentContract(
    component_id="fib_retracement",
    version=1,
    implementation_ref=IMPLEMENTATION_REF,
    inputs={
        "highs": swing_window_input(),
        "lows": swing_window_input(),
        "closes": swing_window_input(),
    },
    outputs={
        "valid": _output(CONDITION_STATE_V1),
        **{name: _output(PRICE_V1) for name in PRICE_OUTPUTS},
    },
    parameters={
        "strength": STRENGTH_PARAMETER,
        "window_bars": WINDOW_PARAMETER,
        "direction": DIRECTION_PARAMETER,
        "shallow_ratio": _RATIO_PARAMETER,
        "deep_ratio": _RATIO_PARAMETER,
    },
    evaluation_spec=EvaluationSpec(allowed=(AllowedBarClose(timeframes=None),), fixed=False),
    state_spec=STATE_SPEC,
    temporal_constraints=TemporalConstraints(
        warmup=None,
        alignment=(
            AlignmentRequirement(
                input_names=("highs", "lows", "closes"),
                rule=AlignmentRule.SAME_OBSERVATION_INTERVAL,
            ),
        ),
    ),
    description=ComponentDescription(
        name="フィボナッチ・リトレースメント",
        template=(
            "{highs}・{lows}・{closes} の左右 {strength} 本で決めた山と谷の並びの、直近の"
            " {direction} の波を {shallow_ratio} と {deep_ratio} の比率で戻した 2 本の線"
            "（run の始めに過去 {window_bars} 本の足から山と谷を作り直し、"
            "その後は足をまたいで覚える）"
        ),
        inputs={
            "highs": (
                "高値の系列。今の足を含む（読めないときはその回を見送る。3 つの系列は同じ足の"
                "区間でそろえる）"
            ),
            "lows": "安値の系列。今の足を含む（読めないときはその回を見送る）",
            "closes": "終値の系列。今の足を含む（読めないときはその回を見送る）",
        },
        outputs={
            "valid": (
                "有効な波があるか。波は覚えた山と谷の並びの最後の山とその直前の谷"
                "（DOWN では最後の谷とその直前の山）。山の後の終値が起点の谷を下回った（起点を"
                "割った）か、山の後の高値が山を上回った（波が伸びている途中）なら無効"
                "（DOWN は上下逆）。評価した回は必ず出す"
            ),
            "shallow_level": (
                "浅い線 ＝ 山 − shallow_ratio ×（山 − 谷）（DOWN では 谷 ＋ shallow_ratio ×"
                "（山 − 谷））。valid が成り立つ回だけ出す"
            ),
            "deep_level": (
                "深い線 ＝ 山 − deep_ratio ×（山 − 谷）（DOWN では 谷 ＋ deep_ratio ×"
                "（山 − 谷））。valid が成り立つ回だけ出す"
            ),
            "wave_origin": (
                "波の起点（UP では谷の安値、DOWN では山の高値）。valid が成り立つ回だけ出す"
            ),
            "wave_extreme": (
                "波の頂点（UP では山の高値、DOWN では谷の安値）。valid が成り立つ回だけ出す"
            ),
            "pullback_extreme": (
                "押しの最安値: 山の足を含めて、その後の足の安値の最小（DOWN では戻りの最高値:"
                " 谷の足を含めて、その後の足の高値の最大）。valid が成り立つ回だけ出す"
            ),
        },
        parameters={
            "strength": "山と谷を決める左右の足の本数",
            "window_bars": (
                "run の始めに山と谷を作り直すために読む足の本数（今の足を含む）。"
                "4 ×（2 × strength ＋ 1）本以上が要る"
            ),
            "direction": (
                "UP = 谷から山への上昇の波の押しを測る、DOWN = 山から谷への下降の波の戻りを測る"
            ),
            "shallow_ratio": "浅い線の比率（0 より大きく 1 より小さく、deep_ratio より小さい）",
            "deep_ratio": "深い線の比率（0 より大きく 1 より小さい）",
        },
    ),
)


def latest_wave(memory: SwingMemory, direction: str) -> tuple[SwingPoint, SwingPoint] | None:
    """並びの直近の波（起点、頂点）。`UP` は最後の山とその直前の谷、`DOWN` は上下逆。

    頂点の種類の点が並びに無いか、その直前に点が無ければ `None`（D36 §4.6 の出力が無い条件）。
    """
    lead = SwingKind.HIGH if direction == UP else SwingKind.LOW
    indexes = [i for i, point in enumerate(memory.points) if point.kind is lead]
    if not indexes or indexes[-1] == 0:
        return None
    return memory.points[indexes[-1] - 1], memory.points[indexes[-1]]


def _wave_holds(origin: SwingPoint, extreme: SwingPoint, direction: str) -> bool:
    """頂点の足より後の終値が起点を割らず、頂点を超えた足が無いか（D36 §3.1 の波の無効）。"""
    if extreme.min_close_after is None or extreme.max_close_after is None:
        raise KernelValueError("fib_retracement needs the close extremes after its swing points")
    if direction == UP:
        return extreme.min_close_after >= origin.price and extreme.high_after <= extreme.price
    return extreme.max_close_after <= origin.price and extreme.low_after >= extreme.price


def _levels(
    origin: SwingPoint, extreme: SwingPoint, direction: str, shallow: Decimal, deep: Decimal
) -> dict[str, object]:
    span = extreme.price - origin.price if direction == UP else origin.price - extreme.price
    if span.value < 0:  # pragma: no cover - 有効な波では起きない（足の終値は高値と安値の間）
        raise KernelValueError(
            f"the wave extreme {extreme.price} lies beyond its origin {origin.price}"
        )
    lines: tuple[Price, Price]
    if direction == UP:
        lines = (extreme.price - span * shallow, extreme.price - span * deep)
        pullback = min(extreme.bar_low, extreme.low_after)
    else:
        lines = (extreme.price + span * shallow, extreme.price + span * deep)
        pullback = max(extreme.bar_high, extreme.high_after)
    return {
        "shallow_level": lines[0],
        "deep_level": lines[1],
        "wave_origin": origin.price,
        "wave_extreme": extreme.price,
        "pullback_extreme": pullback,
    }


def evaluate(
    inputs: ResolvedInputsView,
    parameters: Mapping[str, ResolvedParameterView],
    state: object,
) -> ComponentOutputs:
    """覚えたものに今の窓を取り込み、直近の波の帯と押しの最安値を出す（D36 §4.6）。"""
    if not isinstance(state, SwingMemory):
        raise KernelValueError(f"fib_retracement state must be a SwingMemory, got {state!r}")
    strength = int_parameter(parameters, "strength")
    window_bars = int_parameter(parameters, "window_bars")
    direction = str_parameter(parameters, "direction")
    if direction not in DIRECTIONS:  # pragma: no cover - 許可値の検査がコンパイル時に弾く
        raise KernelValueError(
            f"fib_retracement direction must be one of {DIRECTIONS}, got {direction!r}"
        )
    shallow = decimal_parameter(parameters, "shallow_ratio")
    deep = decimal_parameter(parameters, "deep_ratio")
    bars = read_bars(inputs, window_bars=window_bars, with_closes=True)
    memory = advance(state, bars, strength)
    wave = latest_wave(memory, direction)
    if wave is None or not _wave_holds(*wave, direction):
        return ComponentOutputs(outputs={"valid": ConditionState(False)}, new_state=memory)
    origin, extreme = wave
    outputs: dict[str, object] = {
        "valid": ConditionState(True),
        **_levels(origin, extreme, direction, shallow, deep),
    }
    return ComponentOutputs(outputs=outputs, new_state=memory)


REGISTRATION = ComponentRegistration(
    contract=CONTRACT,
    implementation=StatefulImplementation(evaluate=evaluate, state_type=SWING_MEMORY_V1),
    implementation_ref=IMPLEMENTATION_REF,
    parameter_constraint=PARAMETER_CONSTRAINT,
)
