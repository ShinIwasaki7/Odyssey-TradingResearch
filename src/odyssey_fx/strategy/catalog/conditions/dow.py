"""ダウ理論のトレンド `dow_trend` v1（D36 §4.5、ADR-0049）。

覚えた山と谷の並びから上昇（`direction=UP`）か下降（`DOWN`）かを判定し、あわせて守っている
押し安値（下降なら戻り高値）を終値で割っていないかと、その価格を出す。山と谷の見つけ方・
覚え方は `swing_memory`（D36 §4.1・§4.2）にあり、本部品はその上で判定するだけである。

**上昇の条件**（`UP`。D36-2）: 並びの直近の 2 つの山が切り上がり、直近の 2 つの谷が切り上がり、
押し安値（並びの中で直近の山の直前にある谷）ができた足より後の終値が、一度も押し安値を
下回っていない。山か谷が 2 つ未満なら成り立たない。

**守っている押し安値**（D36-13、仮置き 31）: 足を 1 本取り込むたびに、上昇の条件が成り立てば
その時点の押し安値に置き換え、成り立たなければ動かさない（D36 §4.2 の取り込みの手順 4）。
評価の回ごとではなく足ごとに置き換えるので、まとめて追いついても 1 本ずつ取り込んでも同じ
になる。作り直し（D36 §4.2.1 の E4）では、新しく上昇と判定されなければ前のものを引き継ぐ
（仮置き 32。`swing_memory.advance` が引き継ぐ）。

| 出力 | 中身 | 出さない回 |
|---|---|---|
| `condition` | 上昇（下降）か。新しい買い（売り）を止める | 無し（決着した回は必ず出す） |
| `key_level_intact` | 守っている押し安値を終値で割っていないか。手仕舞いに使う | 無し（同上） |
| `key_level` | 守っている押し安値（戻り高値）の価格 | `key_level_intact` が偽の回（仮置き 12） |

`condition` が成り立つ回は `key_level_intact` も必ず成り立つ（上昇の条件に「押し安値を割って
いない」が入り、その回に守っている押し安値はその押し安値になるため）。逆は成り立たない
（山が切り下がっただけの回。D36 §3.1 の例の 2）。`DOWN` は上下逆で、割ったの判定は「終値が
戻り高値を上回った」。終値が押し安値（戻り高値）と同じ値なら割っていない。

**状態を持つ**（D36-6、ADR-0049。D05 §4.5 の例外）。価格は比べるだけで計算しない。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.strategy.catalog.features.swing_memory import (
    DIRECTION_PARAMETER,
    DIRECTIONS,
    PARAMETER_CONSTRAINT,
    STATE_SPEC,
    STRENGTH_PARAMETER,
    UP,
    WINDOW_PARAMETER,
    AfterBar,
    SwingBar,
    advance,
    read_bars,
    swing_window_input,
)
from odyssey_fx.strategy.catalog.inputs import (
    ResolvedInputsView,
    ResolvedParameterView,
    int_parameter,
    str_parameter,
)
from odyssey_fx.strategy.catalog.registry import (
    ComponentOutputs,
    ComponentRegistration,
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
from odyssey_fx.strategy.declarations.specs import OutputSpec, PortKind
from odyssey_fx.strategy.declarations.temporal import (
    AlignmentRequirement,
    AlignmentRule,
    TemporalConstraints,
)
from odyssey_fx.strategy.records.payloads import ConditionState, SwingKind, SwingMemory, SwingPoint

__all__ = ["CONTRACT", "IMPLEMENTATION_REF", "REGISTRATION", "evaluate", "trend_key_level"]

IMPLEMENTATION_REF = declared_implementation_ref("dow_trend", 1)


def _output(data_type: DataTypeRef) -> OutputSpec:
    return OutputSpec(
        data_type=data_type, kind=PortKind.VALUE, reference_schema={}, retrigger_mode=None
    )


CONTRACT = ComponentContract(
    component_id="dow_trend",
    version=1,
    implementation_ref=IMPLEMENTATION_REF,
    inputs={
        "highs": swing_window_input(),
        "lows": swing_window_input(),
        "closes": swing_window_input(),
    },
    outputs={
        "condition": _output(CONDITION_STATE_V1),
        "key_level_intact": _output(CONDITION_STATE_V1),
        "key_level": _output(PRICE_V1),
    },
    parameters={
        "strength": STRENGTH_PARAMETER,
        "window_bars": WINDOW_PARAMETER,
        "direction": DIRECTION_PARAMETER,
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
        name="ダウ理論のトレンド",
        template=(
            "{highs}・{lows}・{closes} の左右 {strength} 本で決めた山と谷の並びで見た、"
            "{direction} のトレンドと、守っている押し安値（戻り高値）を終値で割っていないか"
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
            "condition": (
                "UP では上昇が成り立つか: 直近の 2 つの山が切り上がり、直近の 2 つの谷が"
                "切り上がり、"
                "押し安値（直近の山の直前の谷）の足より後の終値が一度も押し安値を下回っていない。"
                "DOWN では下降（上下逆）。新しい買い（売り）を止めるのに使う。評価した回は必ず出す"
            ),
            "key_level_intact": (
                "守っている押し安値（DOWN では戻り高値）を終値で割って（上抜けて）いないか。"
                "守っている押し安値は最後に上昇（下降）と判定されたときの押し安値で、上昇でない間は"
                "動かさない（山が切り下がっただけでは割ったことにならない）。まだ一度も上昇"
                "（下降）と判定されていなければ成り立たない。持っている建玉の手仕舞いに使う。"
                "評価した回は必ず出す"
            ),
            "key_level": (
                "守っている押し安値（戻り高値）の価格。key_level_intact が成り立つ回だけ出す"
            ),
        },
        parameters={
            "strength": "山と谷を決める左右の足の本数",
            "window_bars": (
                "run の始めに山と谷を作り直すために読む足の本数（今の足を含む）。"
                "4 ×（2 × strength ＋ 1）本以上が要る"
            ),
            "direction": ("UP = 上昇を判定して押し安値を守る、DOWN = 下降を判定して戻り高値を守る"),
        },
    ),
)


def _key_kind(direction: str) -> SwingKind:
    """守る点の種類（`UP` は谷＝押し安値、`DOWN` は山＝戻り高値）。"""
    return SwingKind.LOW if direction == UP else SwingKind.HIGH


def _intact(key: SwingPoint, direction: str) -> bool:
    """点の足より後の終値が、点を割って（上抜けて）いないか。同じ値は割っていない。"""
    if key.min_close_after is None or key.max_close_after is None:
        raise KernelValueError("dow_trend needs the close extremes after its swing points")
    if direction == UP:
        return key.min_close_after >= key.price
    return key.max_close_after <= key.price


def trend_key_level(memory: SwingMemory, direction: str) -> SwingPoint | None:
    """上昇（下降）が成り立つならその時点の押し安値（戻り高値）を、成り立たなければ `None`。

    D36 §4.5 の計算の規則。並びは山と谷が交互なので、山が 2 つあれば直近の山の直前の点は
    必ず谷である（`DOWN` は上下逆）。
    """
    highs = [point.price for point in memory.points if point.kind is SwingKind.HIGH]
    lows = [point.price for point in memory.points if point.kind is SwingKind.LOW]
    if len(highs) < 2 or len(lows) < 2:
        return None
    if direction == UP:
        rising = highs[-2] < highs[-1] and lows[-2] < lows[-1]
        if not rising:
            return None
        lead = SwingKind.HIGH
    else:
        falling = highs[-2] > highs[-1] and lows[-2] > lows[-1]
        if not falling:
            return None
        lead = SwingKind.LOW
    lead_index = max(i for i, point in enumerate(memory.points) if point.kind is lead)
    if lead_index == 0:  # pragma: no cover - 交互の並びに山と谷が 2 つずつあれば起きない
        raise KernelValueError("the latest swing must follow an opposite swing point")
    key = memory.points[lead_index - 1]
    return key if _intact(key, direction) else None


def _hold_key_level(direction: str) -> AfterBar:
    """足を 1 本取り込み終えるたびに、守っている押し安値を置き換えるか決める（手順 4）。"""

    def after_bar(memory: SwingMemory, _bar: SwingBar) -> SwingMemory:
        # 守っている押し安値の「その足より後」の終値の極値は、取り込みの手順 1 が既に更新した。
        key = trend_key_level(memory, direction)
        return memory if key is None else replace(memory, key_level=key)

    return after_bar


def evaluate(
    inputs: ResolvedInputsView,
    parameters: Mapping[str, ResolvedParameterView],
    state: object,
) -> ComponentOutputs:
    """覚えたものに今の窓を取り込み、トレンドと守っている押し安値を出す（D36 §4.5）。"""
    if not isinstance(state, SwingMemory):
        raise KernelValueError(f"dow_trend state must be a SwingMemory, got {state!r}")
    strength = int_parameter(parameters, "strength")
    window_bars = int_parameter(parameters, "window_bars")
    direction = str_parameter(parameters, "direction")
    if direction not in DIRECTIONS:  # pragma: no cover - 許可値の検査がコンパイル時に弾く
        raise KernelValueError(
            f"dow_trend direction must be one of {DIRECTIONS}, got {direction!r}"
        )
    bars = read_bars(inputs, window_bars=window_bars, with_closes=True)
    memory = advance(state, bars, strength, after_bar=_hold_key_level(direction))
    key = memory.key_level
    expected_kind = _key_kind(direction)
    if key is not None and key.kind is not expected_kind:
        raise KernelValueError(
            f"dow_trend {direction} keeps a {expected_kind.value} point, got {key.kind.value}"
        )
    intact = key is not None and _intact(key, direction)
    outputs: dict[str, object] = {
        "condition": ConditionState(trend_key_level(memory, direction) is not None),
        "key_level_intact": ConditionState(intact),
    }
    if key is not None and intact:
        outputs["key_level"] = key.price
    return ComponentOutputs(outputs=outputs, new_state=memory)


REGISTRATION = ComponentRegistration(
    contract=CONTRACT,
    implementation=StatefulImplementation(evaluate=evaluate, state_type=SWING_MEMORY_V1),
    implementation_ref=IMPLEMENTATION_REF,
    parameter_constraint=PARAMETER_CONSTRAINT,
)
