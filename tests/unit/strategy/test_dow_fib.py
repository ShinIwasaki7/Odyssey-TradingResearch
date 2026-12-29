"""ダウ理論のトレンドとフィボナッチ・リトレースメント（D36 §4.5・§4.6・§7）。

対象は `dow_trend` と `fib_retracement`。

人工の価格の列で部品を直接呼んで確かめる。列は D36 §3.1 の例を左右 1 本（N = 1）の足で書いた
もの（`tests.fixtures.strategy.swing` の `DOW_EXAMPLE_ROWS`・`FIB_EXAMPLE_ROWS`）で、値は手で
計算できる。

| 何を確かめるか | D36 §7 の番号 |
|---|---|
| 上昇・押し安値・守っている押し安値の移り方（D36 §3.1 の例の 1〜4、D36-13・仮置き 31） | 1 |
| 終値で割ったときだけ `key_level_intact` が偽。ヒゲだけ・同じ値では割っていない | 1・2 |
| 帯の線と押しの最安値が手計算と合う（10 進数・丸めなし）。波の無効と帯を出さない条件 | 1・2 |
| 作り直し（E4）で守っている押し安値を引き継ぐ（仮置き 32）。E5・E6 | 11(3)・12 |
| 開始位置を変えても、合流の後は答えが一致する（部品の単位） | 9 の部品の単位 |
| 売りの向き（`DOWN`）は値を上下に折り返した列で `UP` と同じ答え | 1（D36-5） |
| 登録の検査・パラメータの関係（窓と N、浅い比率 < 深い比率） | 7・8 |

無作為の列での答え合わせ・先読みが無いこと・追いつき・合流・作り直しは
`tests/property/strategy/test_dow_fib_properties.py`、ランタイムを通すテストは
`tests/semantics/strategy/test_dow_fib_runtime.py`。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import pytest

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price, decimal_from_str
from odyssey_fx.strategy.catalog.conditions import dow
from odyssey_fx.strategy.catalog.features import fib, swing_memory
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ComponentRegistration, StatefulImplementation
from odyssey_fx.strategy.compiler.compiled import ResolvedParameter
from odyssey_fx.strategy.declarations.datatypes import (
    CONDITION_STATE_V1,
    PRICE_V1,
    SWING_MEMORY_V1,
)
from odyssey_fx.strategy.declarations.specs import ParameterType, StrValue, UnitRef
from odyssey_fx.strategy.records.payloads import ConditionState, SwingMemory
from tests.fixtures.strategy.swing import (
    DOW_EXAMPLE_ROWS,
    FIB_EXAMPLE_ROWS,
    Row,
    Step,
    bar_end,
    columns,
    parameters,
    price,
    ratio_parameter,
    run,
    text_parameter,
)

#: 左右の本数と窓（登録の関係 4 ×（2 × 1 ＋ 1）＝ 12 本ちょうど）。
STRENGTH = 1
WINDOW = 12


def _dow(
    rows: Sequence[Row],
    times: Sequence[int] | range,
    *,
    direction: str = "UP",
    memory: SwingMemory | None = None,
) -> dict[int, Step]:
    highs, lows, closes = columns(rows)
    steps = run(
        dow.evaluate,
        highs,
        lows,
        strength=STRENGTH,
        window_bars=WINDOW,
        times=list(times),
        memory=memory,
        closes=closes,
        extra=text_parameter("direction", direction),
    )
    return {step.t: step for step in steps}


def _fib(
    rows: Sequence[Row], times: Sequence[int] | range, *, direction: str = "UP"
) -> dict[int, Step]:
    highs, lows, closes = columns(rows)
    steps = run(
        fib.evaluate,
        highs,
        lows,
        strength=STRENGTH,
        window_bars=WINDOW,
        times=list(times),
        closes=closes,
        extra={
            **text_parameter("direction", direction),
            **ratio_parameter("shallow_ratio", "0.382"),
            **ratio_parameter("deep_ratio", "0.618"),
        },
    )
    return {step.t: step for step in steps}


def _trend(step: Step) -> tuple[bool, bool, Price | None]:
    """（上昇か、守っている押し安値を割っていないか、その価格）。"""
    condition = step.outputs["condition"]
    intact = step.outputs["key_level_intact"]
    assert isinstance(condition, ConditionState)
    assert isinstance(intact, ConditionState)
    level = step.outputs.get("key_level")
    assert level is None or isinstance(level, Price)
    return condition.satisfied, intact.satisfied, level


def _mirror(rows: Sequence[Row]) -> tuple[Row, ...]:
    """値を 202 で折り返した列（高値と安値が入れ替わる。売りの向きのテストに使う）。"""
    flip = decimal_from_str("202")

    def reflect(text: str) -> str:
        return str(flip - decimal_from_str(text))

    return tuple((reflect(low), reflect(high), reflect(close)) for high, low, close in rows)


def _reflect(value: object) -> object:
    if isinstance(value, Price):
        return Price(decimal_from_str("202") - value.value)
    return value


ALL_TIMES = range(WINDOW - 1, len(DOW_EXAMPLE_ROWS))

#: D36 §3.1 の 4 時間足の例の答え（足 → 上昇か・割っていないか・守っている押し安値）。
DOW_EXPECTED: Mapping[int, tuple[bool, bool, str | None]] = {
    **{t: (False, False, None) for t in range(11, 17)},  # 山が 2 つそろわない
    17: (True, True, "100.60"),  # H2 の確定で上昇。押し安値 L2
    18: (True, True, "100.60"),
    19: (True, True, "100.60"),  # 例の 1: L3 の確定。押し安値は L2 のまま
    20: (False, True, "100.60"),  # 例の 2: 山が切り下がる。新しい買いは止まり、L2 を守る
    21: (False, False, None),  # 例の 3: 終値 100.55 が L2 を割る
    **{t: (False, False, None) for t in range(22, 27)},  # 割った後は割ったまま
    27: (True, True, "100.50"),  # 例の 4: 再び上昇。守る押し安値は L4 に移る
    28: (True, True, "100.50"),
    29: (True, True, "100.95"),  # H5 の確定で押し安値は L5 に移る
}


# --- 1. ダウ理論のトレンド: 手計算と合う ---------------------------------------------------


def test_the_example_of_d36_moves_the_trend_and_the_kept_pullback_low() -> None:
    """D36 §3.1 の例の 1〜4 と §7 の 1 の (1)(2)(4)。"""
    steps = _dow(DOW_EXAMPLE_ROWS, ALL_TIMES)
    for t, (condition, intact, level) in DOW_EXPECTED.items():
        expected = (condition, intact, None if level is None else price(level))
        assert _trend(steps[t]) == expected, t


def test_a_lower_high_keeps_the_pullback_low_it_was_holding() -> None:
    """仮置き 31: 山が切り下がった後も、L3 = 100.90 へ移さず L2 = 100.60 を守る。"""
    key = _dow(DOW_EXAMPLE_ROWS, ALL_TIMES)[20].memory.key_level
    assert key is not None
    assert key.bar_end == bar_end(14)
    assert key.price == price("100.60")


def test_the_condition_implies_that_the_kept_low_is_intact() -> None:
    """D36 §4.5 の性質: `condition` が成り立つ回は `key_level_intact` も成り立つ。逆は無い。"""
    steps = _dow(DOW_EXAMPLE_ROWS, ALL_TIMES)
    pairs = {(_trend(step)[0], _trend(step)[1]) for step in steps.values()}
    assert (True, False) not in pairs
    assert (False, True) in pairs


def _wick_rows(close_at_low: str) -> tuple[Row, ...]:
    """足 19 までは例と同じで、足 21 の安値が 100.40 まで下に伸びる（終値は 100.60 以上）。"""
    return (
        *DOW_EXAMPLE_ROWS[:20],
        ("101.00", "100.70", "100.80"),
        ("100.80", "100.40", "100.65"),  # 21 ヒゲで L2 = 100.60 を下回る
        ("100.90", "100.55", close_at_low),  # 22
    )


def test_a_wick_below_the_kept_low_does_not_break_it() -> None:
    """仮置き 5・D36-13: 割ったかは終値で見る。終値が押し安値と同じ値なら割っていない。"""
    steps = _dow(_wick_rows("100.60"), range(11, 23))
    assert _trend(steps[22]) == (False, True, price("100.60"))


def test_a_close_one_tick_below_the_kept_low_breaks_it() -> None:
    steps = _dow(_wick_rows("100.59"), range(11, 23))
    assert _trend(steps[22]) == (False, False, None)


def test_a_lower_low_by_a_wick_stops_the_trend_but_keeps_the_low() -> None:
    """D36 §7 の 1 の (3): 谷がヒゲだけで切り下がった回も、上昇でなく押し安値は守ったまま。

    足 19 が H2 より高い山になり（足 20 で上昇、押し安値は L3 = 100.90）、足 21 の谷 100.70 が
    L3 を下回る。終値は 100.90 以上のまま。
    """
    rows = (
        *DOW_EXAMPLE_ROWS[:19],
        ("101.70", "101.05", "101.60"),  # 19 山（H2 より高い）
        ("101.40", "101.00", "101.10"),
        ("101.20", "100.70", "100.95"),  # 21 谷（L3 より低い。ヒゲ）
        ("101.30", "100.92", "101.20"),
    )
    steps = _dow(rows, range(11, 23))
    assert _trend(steps[20]) == (True, True, price("100.90"))
    assert _trend(steps[21]) == (True, True, price("100.90"))
    assert _trend(steps[22]) == (False, True, price("100.90"))


def test_too_few_highs_and_lows_is_no_trend_and_nothing_kept() -> None:
    """山か谷が 2 つ未満なら上昇でない。一度も上昇でなければ守っている押し安値は無い。"""
    steps = _dow(DOW_EXAMPLE_ROWS[:17], range(11, 17))
    for step in steps.values():
        assert _trend(step) == (False, False, None)
        assert step.memory.key_level is None


def test_a_flat_series_never_trends() -> None:
    rows = (("100.70", "100.50", "100.60"),) * 20
    for step in _dow(rows, range(11, 20)).values():
        assert _trend(step) == (False, False, None)


def test_the_falling_direction_mirrors_the_rising_one() -> None:
    """D36-5・§3.3: `DOWN` は上下逆。値を折り返した列の答えは `UP` の答えの折り返し。"""
    rising = _dow(DOW_EXAMPLE_ROWS, ALL_TIMES)
    falling = _dow(_mirror(DOW_EXAMPLE_ROWS), ALL_TIMES, direction="DOWN")
    for t in ALL_TIMES:
        assert falling[t].outputs == {
            name: _reflect(value) for name, value in rising[t].outputs.items()
        }
    key = falling[20].memory.key_level
    assert key is not None
    assert key.price == price("101.40")  # 守っている戻り高値 = 202 − 100.60


def test_the_rising_direction_does_not_see_a_downtrend() -> None:
    """同じ列で `UP` と `DOWN` が同時に成り立たない（D36 §7 の 5）。"""
    rows = _mirror(DOW_EXAMPLE_ROWS)
    rising = _dow(rows, ALL_TIMES)
    falling = _dow(rows, ALL_TIMES, direction="DOWN")
    for t in ALL_TIMES:
        assert not (_trend(rising[t])[0] and _trend(falling[t])[0])
    assert any(_trend(falling[t])[0] for t in ALL_TIMES)


# --- 11・12. 作り直し・何もしない・失敗（状態×出来事表 E4〜E6） ------------------------------


def _after_a_gap(tail: Row) -> Step:
    """足 20（L2 を守っている）で評価し、窓より長い途切れの後の足 45 で評価する。"""
    rows = (*DOW_EXAMPLE_ROWS[:21], *((tail,) * 30))
    before = _dow(rows, [20])[20].memory
    return _dow(rows, [45], memory=before)[45]


def test_a_rebuild_without_a_new_uptrend_carries_the_kept_low() -> None:
    """仮置き 32・D36 §7 の 11(3): 作り直しの窓に山も上昇も無くても、L2 を守り続ける。"""
    step = _after_a_gap(("101.00", "100.80", "100.90"))
    assert _trend(step) == (False, True, price("100.60"))
    key = step.memory.key_level
    assert key is not None
    assert key.bar_end == bar_end(14)
    assert key.min_close_after == price("100.80")  # 足 20 までの 100.80 と、窓の 100.90
    assert step.memory.points == ()


def test_a_rebuild_counts_the_closes_of_the_new_window() -> None:
    """作り直しの窓の終値が守っている押し安値を割れば、割ったになる。"""
    step = _after_a_gap(("100.70", "100.50", "100.55"))
    assert _trend(step) == (False, False, None)
    key = step.memory.key_level
    assert key is not None
    assert key.bar_end == bar_end(14)


def test_the_same_window_twice_changes_nothing() -> None:
    """E5: 新しい足が無ければ、覚えたものも出力も同じ。"""
    first = _dow(DOW_EXAMPLE_ROWS, [20])[20]
    again = _dow(DOW_EXAMPLE_ROWS, [20], memory=first.memory)[20]
    assert again.memory == first.memory
    assert again.outputs == first.outputs


def test_an_older_window_than_the_memory_fails() -> None:
    """E6: 覚えたものより古い足の答えは出さない（部品の失敗）。"""
    memory = _dow(DOW_EXAMPLE_ROWS, [20])[20].memory
    with pytest.raises(KernelValueError, match="before the last ingested bar"):
        _dow(DOW_EXAMPLE_ROWS, [19], memory=memory)


# --- 9. 開始位置を変えても、合流の後は一致する（部品の単位） ----------------------------------


def test_a_later_start_agrees_once_both_runs_see_the_same_uptrend() -> None:
    """D36 §4.3 の 3: 足 25 から始めた run は L1・H1・L2 を見ないが、足 27 で上昇が成り立つと、
    覚えたものまで早い run と同じになり、以後ずっと同じ。それまでの答えも、この列では同じ。
    """
    early = _dow(DOW_EXAMPLE_ROWS, ALL_TIMES)
    late = _dow(DOW_EXAMPLE_ROWS, range(25, len(DOW_EXAMPLE_ROWS)))
    assert late[25].memory != early[25].memory
    for t in late:
        assert late[t].outputs == early[t].outputs, t
        if t >= 27:
            assert late[t].memory == early[t].memory, t


# --- 1・2. フィボナッチ・リトレースメント: 手計算と合う -------------------------------------


def _band(step: Step) -> dict[str, object]:
    return dict(step.outputs)


FIB_TIMES = range(WINDOW - 1, len(FIB_EXAMPLE_ROWS))


def test_the_band_of_d36_matches_the_hand_calculation() -> None:
    """D36 §3.1 の例: 波 100.00 → 102.00 で、浅い線 101.236・深い線 100.764（丸めなし）。"""
    steps = _fib(FIB_EXAMPLE_ROWS, FIB_TIMES)
    expected = {
        "valid": ConditionState(True),
        "shallow_level": price("101.236"),
        "deep_level": price("100.764"),
        "wave_origin": price("100.00"),
        "wave_extreme": price("102.00"),
    }
    assert _band(steps[14]) == {**expected, "pullback_extreme": price("101.10")}
    # 押しの最安値は、山の足を含めて、その後の足の安値の最小（D36-4、仮置き 24）。
    assert _band(steps[15]) == {**expected, "pullback_extreme": price("100.90")}
    # 足 15 の谷が確定しても、波は最後の山とその直前の谷のまま（D36 §3.5）。
    assert _band(steps[16]) == {**expected, "pullback_extreme": price("100.90")}


def test_the_lines_are_not_rounded_to_the_price_tick() -> None:
    """仮置き 10: 波 100.90 → 102.10 の線は 0.382 × 1.20 = 0.4584 を引いた 101.6416。"""
    step = _fib(FIB_EXAMPLE_ROWS, FIB_TIMES)[18]
    assert _band(step) == {
        "valid": ConditionState(True),
        "shallow_level": price("101.6416"),
        "deep_level": price("101.3584"),
        "wave_origin": price("100.90"),
        "wave_extreme": price("102.10"),
        "pullback_extreme": price("101.40"),
    }


def test_no_wave_before_a_low_followed_by_a_high() -> None:
    """並びに「谷の後の山」が無い回は、`valid` に偽を出して線を出さない。"""
    steps = _fib(FIB_EXAMPLE_ROWS, FIB_TIMES)
    for t in (11, 12, 13):
        assert _band(steps[t]) == {"valid": ConditionState(False)}, t


def test_a_high_above_the_wave_high_makes_the_wave_invalid() -> None:
    """仮置き 6: 山の後の高値が山を上回ったら、波が伸びている途中として帯を出さない。"""
    assert _band(_fib(FIB_EXAMPLE_ROWS, FIB_TIMES)[17]) == {"valid": ConditionState(False)}


def test_a_close_below_the_wave_origin_makes_the_wave_invalid() -> None:
    """仮置き 5: 山の後の終値が起点を下回ったら無効。"""
    assert _band(_fib(FIB_EXAMPLE_ROWS, FIB_TIMES)[19]) == {"valid": ConditionState(False)}


def test_a_wick_below_the_wave_origin_keeps_the_wave() -> None:
    """仮置き 5: 起点の判定は終値。安値だけが起点を下回っても波は有効。"""
    rows = (*FIB_EXAMPLE_ROWS[:19], ("101.50", "100.80", "101.00"))
    step = _fib(rows, FIB_TIMES)[19]
    assert step.outputs["valid"] == ConditionState(True)
    assert step.outputs["pullback_extreme"] == price("100.80")
    assert step.outputs["wave_origin"] == price("100.90")


def test_a_high_equal_to_the_wave_high_and_a_close_at_the_origin_keep_the_wave() -> None:
    """仮置き 5・6 の境界: 山と同じ高値は「上回った」でなく、起点と同じ終値は「下回った」でない。"""
    rows = (
        *FIB_EXAMPLE_ROWS[:14],
        ("102.00", "101.10", "101.20"),  # 14 高値が山 102.00 と同じ
        ("101.40", "100.00", "100.00"),  # 15 終値が起点 100.00 と同じ
    )
    steps = _fib(rows, range(11, 16))
    for t in (14, 15):
        assert steps[t].outputs["valid"] == ConditionState(True), t
        assert steps[t].outputs["wave_extreme"] == price("102.00"), t
    assert steps[15].outputs["pullback_extreme"] == price("100.00")


def test_the_falling_wave_mirrors_the_rising_one() -> None:
    """D36-5・§3.3: `DOWN` の波は山 → 谷で、線は 谷 ＋ 比率 ×（山 − 谷）。折り返しで一致する。"""
    rising = _fib(FIB_EXAMPLE_ROWS, FIB_TIMES)
    falling = _fib(_mirror(FIB_EXAMPLE_ROWS), FIB_TIMES, direction="DOWN")
    for t in FIB_TIMES:
        assert falling[t].outputs == {
            name: _reflect(value) for name, value in rising[t].outputs.items()
        }
    # 山 101.90 → 谷 100.00（折り返した値）: 浅い線 = 100.00 + 0.382 × 2.00 = 100.764。
    assert falling[14].outputs["shallow_level"] == price("100.764")
    assert falling[14].outputs["wave_origin"] == price("102.00")


# --- 7・8. 登録とパラメータの関係 -----------------------------------------------------------


@pytest.mark.parametrize(
    "registration", [dow.REGISTRATION, fib.REGISTRATION], ids=["dow_trend", "fib_retracement"]
)
def test_the_component_is_registered_with_its_state(registration: ComponentRegistration) -> None:
    assert INITIAL_CATALOG.get(registration.key) is registration
    contract = registration.contract
    assert contract.state_spec is swing_memory.STATE_SPEC
    assert isinstance(registration.implementation, StatefulImplementation)
    assert registration.implementation.state_type == SWING_MEMORY_V1
    assert set(contract.inputs) == {"highs", "lows", "closes"}
    assert set(contract.parameters["direction"].allowed_values or ()) == {
        StrValue("UP"),
        StrValue("DOWN"),
    }


def test_the_outputs_follow_d36() -> None:
    """D36 §4.5・§4.6 の出力の名前と型。"""
    assert {name: spec.data_type for name, spec in dow.CONTRACT.outputs.items()} == {
        "condition": CONDITION_STATE_V1,
        "key_level_intact": CONDITION_STATE_V1,
        "key_level": PRICE_V1,
    }
    assert {name: spec.data_type for name, spec in fib.CONTRACT.outputs.items()} == {
        "valid": CONDITION_STATE_V1,
        "shallow_level": PRICE_V1,
        "deep_level": PRICE_V1,
        "wave_origin": PRICE_V1,
        "wave_extreme": PRICE_V1,
        "pullback_extreme": PRICE_V1,
    }


def test_the_ratios_are_fractions_between_zero_and_one() -> None:
    """仮置き 9: 比率は小数・単位 `RATIO`、0 より大きく 1 より小さい。"""
    for name in ("shallow_ratio", "deep_ratio"):
        spec = fib.CONTRACT.parameters[name]
        assert spec.value_type is ParameterType.FLOAT
        assert spec.unit is UnitRef.RATIO
        bounds = spec.bounds
        assert bounds is not None
        assert (bounds.minimum, bounds.maximum) == (0, 1)
        assert not bounds.minimum_inclusive
        assert not bounds.maximum_inclusive


def _fib_parameters(window_bars: int, shallow: str, deep: str) -> dict[str, ResolvedParameter]:
    return {
        **parameters(strength=STRENGTH, window_bars=window_bars),
        **ratio_parameter("shallow_ratio", shallow),
        **ratio_parameter("deep_ratio", deep),
    }


@pytest.mark.parametrize(
    ("window_bars", "shallow", "deep", "holds"),
    [
        (12, "0.382", "0.618", True),
        (11, "0.382", "0.618", False),  # 窓が 4 ×（2N ＋ 1）本に足りない
        (12, "0.618", "0.382", False),  # 浅い比率が深い比率より大きい
        (12, "0.5", "0.5", False),  # 同じ比率
    ],
)
def test_the_fib_relation_needs_four_swing_spans_and_a_shallower_first_line(
    window_bars: int, shallow: str, deep: str, holds: bool
) -> None:
    constraint = fib.REGISTRATION.parameter_constraint
    assert constraint is not None
    assert constraint.check(_fib_parameters(window_bars, shallow, deep)) is holds


def test_the_dow_relation_is_the_shared_window_relation() -> None:
    assert dow.REGISTRATION.parameter_constraint is swing_memory.PARAMETER_CONSTRAINT


def test_the_component_rejects_a_state_of_another_type() -> None:
    highs, lows, closes = columns(DOW_EXAMPLE_ROWS)
    with pytest.raises(KernelValueError, match="SwingMemory"):
        run(
            dow.evaluate,
            highs,
            lows,
            strength=STRENGTH,
            window_bars=WINDOW,
            times=[20],
            memory=ConditionState(False),  # type: ignore[arg-type]
            closes=closes,
            extra=text_parameter("direction", "UP"),
        )


def test_the_trend_needs_the_closes() -> None:
    """終値の窓が無い入力は読めない（終値で割ったかを決められない）。"""
    highs, lows, _ = columns(DOW_EXAMPLE_ROWS)
    with pytest.raises(KernelValueError):
        run(
            dow.evaluate,
            highs,
            lows,
            strength=STRENGTH,
            window_bars=WINDOW,
            times=[20],
            extra=text_parameter("direction", "UP"),
        )
