"""ダウ理論のトレンドとフィボナッチ・リトレースメントの性質（D36 §7 の 3・4・5・9・10・11）。

無作為の人工の列（値の幅を狭くして、同じ高さ・同じ足が山と谷の両方・山の連続がよく起きる
ようにした。終値は足の高値と安値の間）で、部品を足ごとに呼び、次を確かめる。

| 性質 | D36 §7 |
|---|---|
| 答えが、規則を素朴に書き直した答え合わせ（列の全体を見て数え直す）と同じ | 4・5 |
| 出力の性質（上昇なら割っていない、帯の線の順、`valid` が偽なら価格を出さない） | 5 |
| `DOWN` は値を折り返した列で `UP` の答えの折り返し。上昇と下降が同時に成り立たない | 5（D36-5） |
| 先読みが無い: t までで切った列の答えと、全部の列の t の答えが同じ | 3 |
| 新しい足が 2 本以上ある評価（追いつき）も、1 本ずつ取り込んだ場合と同じ | 11(1) |
| 開始位置の違う 2 つの run が、合流の条件（D36 §4.3 の 3）がそろった後に同じ答えを出す | 9・10 |
| 途切れの後の作り直しが、守っている押し安値を新しい上昇が無いときだけ引き継ぐ | 11(3)(4) |

答え合わせの並び（`tests.fixtures.strategy.swing.oracle`）は、山と谷の並びのテスト
（`test_swing_memory_properties.py`）が部品と一致することを確かめたものを使う。
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, localcontext

from hypothesis import given, settings
from hypothesis import strategies as st

from odyssey_fx.common.money import Price, decimal_from_str, kernel_context
from odyssey_fx.strategy.catalog.conditions import dow
from odyssey_fx.strategy.catalog.features import fib
from odyssey_fx.strategy.records.payloads import ConditionState, SwingKind, SwingPoint
from tests.fixtures.strategy.swing import (
    Step,
    bar_end,
    oracle,
    price,
    ratio_parameter,
    run,
    text_parameter,
)

Series = tuple[list[Price], list[Price], list[Price], int, int]

SHALLOW = "0.382"
DEEP = "0.618"


@st.composite
def _series(draw: st.DrawFn) -> Series:
    """高値・安値・終値の列と、左右の本数 N・窓の本数（追いつきが働く 2N + 2 本以上）。"""
    strength = draw(st.integers(min_value=1, max_value=3))
    window_bars = draw(st.integers(min_value=2 * strength + 2, max_value=4 * (2 * strength + 1)))
    length = draw(st.integers(min_value=window_bars + 1, max_value=window_bars + 40))
    highs = draw(st.lists(st.integers(0, 6), min_size=length, max_size=length))
    spreads = draw(st.lists(st.integers(0, 2), min_size=length, max_size=length))
    offsets = draw(st.lists(st.integers(0, 2), min_size=length, max_size=length))
    lows = [high - spread for high, spread in zip(highs, spreads, strict=True)]
    closes = [
        low + min(offset, spread)
        for low, offset, spread in zip(lows, offsets, spreads, strict=True)
    ]
    return (
        [price(value) for value in highs],
        [price(value) for value in lows],
        [price(value) for value in closes],
        strength,
        window_bars,
    )


def _dow(
    data: Series,
    times: Sequence[int] | range,
    *,
    direction: str = "UP",
    cut: int | None = None,
    memory: object = None,
) -> list[Step]:
    highs, lows, closes, strength, window_bars = data
    end = len(highs) if cut is None else cut
    return run(
        dow.evaluate,
        highs[:end],
        lows[:end],
        strength=strength,
        window_bars=window_bars,
        times=list(times),
        memory=memory,  # type: ignore[arg-type]
        closes=closes[:end],
        extra=text_parameter("direction", direction),
    )


def _fib(
    data: Series,
    times: Sequence[int] | range,
    *,
    direction: str = "UP",
    cut: int | None = None,
) -> list[Step]:
    highs, lows, closes, strength, window_bars = data
    end = len(highs) if cut is None else cut
    return run(
        fib.evaluate,
        highs[:end],
        lows[:end],
        strength=strength,
        window_bars=window_bars,
        times=list(times),
        closes=closes[:end],
        extra={
            **text_parameter("direction", direction),
            **ratio_parameter("shallow_ratio", SHALLOW),
            **ratio_parameter("deep_ratio", DEEP),
        },
    )


def _every(data: Series) -> range:
    return range(data[4] - 1, len(data[0]))


def _satisfied(step: Step, name: str) -> bool:
    value = step.outputs[name]
    assert isinstance(value, ConditionState)
    return value.satisfied


def _index(point: SwingPoint | None) -> int | None:
    if point is None:
        return None
    for index in range(10_000):
        if bar_end(index) == point.bar_end:
            return index
    raise AssertionError(point)  # pragma: no cover


# --- 答え合わせ（規則を素朴に書き直したもの） ------------------------------------------------


def _naive_pullback(data: Series, t: int) -> int | None:
    """足 t の時点で上昇なら、押し安値の足の番号（D36 §4.5 の計算の規則を列から数え直す）。"""
    highs, lows, closes, strength, _ = data
    points = oracle(highs, lows, first=0, t=t, strength=strength).points
    high_bars = [i for kind, i in points if kind is SwingKind.HIGH]
    low_bars = [i for kind, i in points if kind is SwingKind.LOW]
    if len(high_bars) < 2 or len(low_bars) < 2:
        return None
    rising = highs[high_bars[-2]] < highs[high_bars[-1]]
    if not (rising and lows[low_bars[-2]] < lows[low_bars[-1]]):
        return None
    lead = max(n for n, (kind, _) in enumerate(points) if kind is SwingKind.HIGH)
    key = points[lead - 1][1]
    return key if min(closes[key + 1 : t + 1]) >= lows[key] else None


def _naive_kept(data: Series) -> dict[int, int | None]:
    """足ごとの守っている押し安値の足の番号（取り込んだ足ごとに置き換える。仮置き 31）。"""
    strength = data[3]
    kept: int | None = None
    by_bar: dict[int, int | None] = {}
    for j in range(2 * strength, len(data[0])):
        found = _naive_pullback(data, j)
        if found is not None:
            kept = found
        by_bar[j] = kept
    return by_bar


def _naive_band(data: Series, t: int) -> dict[str, object]:
    """足 t の時点の波と帯（D36 §4.6 の計算の規則を列から数え直す）。"""
    highs, lows, closes, strength, _ = data
    points = oracle(highs, lows, first=0, t=t, strength=strength).points
    leads = [n for n, (kind, _) in enumerate(points) if kind is SwingKind.HIGH]
    if not leads or leads[-1] == 0:
        return {"valid": ConditionState(False)}
    origin, extreme = points[leads[-1] - 1][1], points[leads[-1]][1]
    after = range(extreme + 1, t + 1)
    broken = min(closes[i] for i in after) < lows[origin]
    if broken or max(highs[i] for i in after) > highs[extreme]:
        return {"valid": ConditionState(False)}
    top, bottom = highs[extreme].value, lows[origin].value
    with localcontext(kernel_context()):
        shallow = top - decimal_from_str(SHALLOW) * (top - bottom)
        deep = top - decimal_from_str(DEEP) * (top - bottom)
    return {
        "valid": ConditionState(True),
        "shallow_level": Price(shallow),
        "deep_level": Price(deep),
        "wave_origin": lows[origin],
        "wave_extreme": highs[extreme],
        "pullback_extreme": min(lows[extreme : t + 1]),
    }


@given(_series())
@settings(max_examples=120, deadline=None)
def test_the_trend_matches_the_rule_written_out_naively(data: Series) -> None:
    """D36 §7 の 4・5: 上昇の判定・守っている押し安値・割ったかが、列から数え直した答えと同じ。"""
    highs, lows, closes, _, _ = data
    kept = _naive_kept(data)
    previous = None
    for step in _dow(data, _every(data)):
        t = step.t
        condition = _naive_pullback(data, t) is not None
        key = kept[t]
        intact = key is not None and min(closes[key + 1 : t + 1]) >= lows[key]
        expected: dict[str, object] = {
            "condition": ConditionState(condition),
            "key_level_intact": ConditionState(intact),
        }
        if key is not None and intact:
            expected["key_level"] = lows[key]
        assert step.outputs == expected
        assert _index(step.memory.key_level) == key
        # 性質: 上昇なら割っていない。上昇でない回は守っている押し安値を動かさない。
        assert not condition or intact
        if previous is not None and not condition:
            assert _index(step.memory.key_level) == _index(previous.memory.key_level)
        previous = step


@given(_series())
@settings(max_examples=120, deadline=None)
def test_the_band_matches_the_rule_written_out_naively(data: Series) -> None:
    """D36 §7 の 4・5: 波・帯・押しの最安値が、列から数え直した答えと同じ。線の順も確かめる。"""
    for step in _fib(data, _every(data)):
        assert step.outputs == _naive_band(data, step.t)
        if not _satisfied(step, "valid"):
            assert set(step.outputs) == {"valid"}
            continue
        out = step.outputs
        assert out["wave_origin"] <= out["deep_level"] <= out["shallow_level"]  # type: ignore[operator]
        assert out["shallow_level"] <= out["wave_extreme"]  # type: ignore[operator]
        assert out["pullback_extreme"] <= out["wave_extreme"]  # type: ignore[operator]


def _reflect_series(data: Series) -> Series:
    highs, lows, closes, strength, window_bars = data
    flipped = ([_reflect(v) for v in lows], [_reflect(v) for v in highs])
    return (*flipped, [_reflect(v) for v in closes], strength, window_bars)


def _reflect(value: Price) -> Price:
    return Price(decimal_from_str("212") - value.value)


def _reflect_outputs(step: Step) -> dict[str, object]:
    return {
        name: _reflect(value) if isinstance(value, Price) else value
        for name, value in step.outputs.items()
    }


@given(_series())
@settings(max_examples=100, deadline=None)
def test_the_falling_direction_is_the_mirror_of_the_rising_one(data: Series) -> None:
    """D36-5・§3.3: `DOWN` は上下逆。折り返した列の `DOWN` の答えは `UP` の答えの折り返し。"""
    mirrored = _reflect_series(data)
    for rising, falling in zip(
        _dow(data, _every(data)), _dow(mirrored, _every(data), direction="DOWN"), strict=True
    ):
        assert falling.outputs == _reflect_outputs(rising)
    for rising, falling in zip(
        _fib(data, _every(data)), _fib(mirrored, _every(data), direction="DOWN"), strict=True
    ):
        assert falling.outputs == _reflect_outputs(rising)


@given(_series())
@settings(max_examples=100, deadline=None)
def test_a_series_is_never_rising_and_falling_at_once(data: Series) -> None:
    """D36 §7 の 5: 同じ列で上昇と下降が同時に成り立たない。"""
    for rising, falling in zip(
        _dow(data, _every(data)), _dow(data, _every(data), direction="DOWN"), strict=True
    ):
        assert not (_satisfied(rising, "condition") and _satisfied(falling, "condition"))


@given(_series(), st.data())
@settings(max_examples=100, deadline=None)
def test_the_answer_at_t_does_not_depend_on_later_bars(data: Series, choice: st.DataObject) -> None:
    """D36 §7 の 3: t までで切った列で動かした t の答えと、全部の列で動かした t の答えが同じ。"""
    t = choice.draw(st.integers(min_value=data[4] - 1, max_value=len(data[0]) - 1))
    times = range(data[4] - 1, t + 1)
    for component in (_dow, _fib):
        full = component(data, times)[-1]
        cut = component(data, times, cut=t + 1)[-1]
        assert full.memory == cut.memory
        assert full.outputs == cut.outputs


@given(_series(), st.data())
@settings(max_examples=100, deadline=None)
def test_catching_up_equals_taking_bars_one_by_one(data: Series, choice: st.DataObject) -> None:
    """D36 §4.2 の手順 4・§7 の 11(1): 守っている押し安値も足ごとに置き換えるので、まとめて
    追いついても 1 本ずつ取り込んでも同じ。
    """
    strength, window_bars = data[3], data[4]
    longest = window_bars - 1 - 2 * strength
    times = [window_bars - 1]
    while True:
        step = choice.draw(st.integers(min_value=1, max_value=longest))
        if times[-1] + step >= len(data[0]):
            break
        times.append(times[-1] + step)
    for component in (_dow, _fib):
        every = {s.t: s for s in component(data, _every(data))}
        for s in component(data, times):
            assert s.memory == every[s.t].memory
            assert s.outputs == every[s.t].outputs


def _lead_in_common_tail(points: Sequence[SwingPoint], lead: SwingKind) -> bool:
    """遅い run の並びで、最後の `lead` の点とその直前の点が 2 点目以降（早い run と同じ部分）。"""
    leads = [n for n, point in enumerate(points) if point.kind is lead]
    return bool(leads) and leads[-1] >= 2


@given(_series(), st.data(), st.sampled_from(["UP", "DOWN"]))
@settings(max_examples=150, deadline=None)
def test_runs_started_at_different_bars_agree_after_they_meet(
    data: Series, choice: st.DataObject, direction: str
) -> None:
    """D36 §4.3 の 3・§7 の 9・10、ADR-0049 第6項（部品の単位。`UP` と `DOWN` の両方）。

    - トレンドの `condition`: 遅い run の並びの 2 点目から先に山 2 つ・谷 2 つがそろった後は同じ。
    - `key_level_intact`・`key_level`: その後に上昇（下降）が一度成り立った後は同じ。
    - 帯: 遅い run の並びの最後の山（`DOWN` では谷）とその直前の点が 2 点目から先にある回は同じ。
    - 覚えたものが一度同じになれば、以後ずっと同じ。
    """
    lead = SwingKind.HIGH if direction == "UP" else SwingKind.LOW
    late_start = choice.draw(st.integers(min_value=data[4] - 1, max_value=len(data[0]) - 1))
    late_times = range(late_start, len(data[0]))

    early = {s.t: s for s in _dow(data, _every(data), direction=direction)}
    agreed = kept = met = False
    for s in _dow(data, late_times, direction=direction):
        other = early[s.t]
        tail = s.memory.points[1:]
        highs = sum(point.kind is SwingKind.HIGH for point in tail)
        lows = sum(point.kind is SwingKind.LOW for point in tail)
        agreed = agreed or (highs >= 2 and lows >= 2)
        if agreed:
            assert s.outputs["condition"] == other.outputs["condition"]
            kept = kept or _satisfied(s, "condition")
        if kept:
            assert s.outputs == other.outputs
        if met:
            assert s.memory == other.memory
        met = met or s.memory == other.memory

    early_band = {s.t: s for s in _fib(data, _every(data), direction=direction)}
    for s in _fib(data, late_times, direction=direction):
        if _lead_in_common_tail(s.memory.points, lead):
            assert s.outputs == early_band[s.t].outputs


@given(_series(), st.data())
@settings(max_examples=120, deadline=None)
def test_a_rebuild_after_a_gap_carries_the_kept_low_only_without_a_new_uptrend(
    data: Series, choice: st.DataObject
) -> None:
    """D36 §4.2 の E4・仮置き 32・§7 の 11(3)(4)。

    途切れ（窓より長い）の後の作り直しで、上昇の判定はその時点から始めた run と同じ。窓の中で
    上昇が成り立てば守っている押し安値もその run と同じ。成り立たなければ前のものを引き継ぎ、
    その後の最安の終値は前の値と今の窓の足だけから作る（途切れの間の足は含めない）。
    """
    _, _, closes, strength, window_bars = data
    before_t = choice.draw(st.integers(min_value=window_bars - 1, max_value=len(closes) - 1))
    after_t = choice.draw(st.integers(min_value=before_t, max_value=len(closes) - 1))
    if after_t - before_t <= window_bars - 1 - 2 * strength:
        return  # 追いつき（E3）か何もしない（E5）。別の性質が確かめる
    before = _dow(data, [before_t])[0].memory
    rebuilt = _dow(data, [after_t], memory=before)[0]
    fresh = _dow(data, [after_t])[0]

    assert rebuilt.memory.points == fresh.memory.points
    assert rebuilt.outputs["condition"] == fresh.outputs["condition"]
    if fresh.memory.key_level is not None:
        assert rebuilt.memory.key_level == fresh.memory.key_level
        assert rebuilt.outputs == fresh.outputs
        return
    old = before.key_level
    carried = rebuilt.memory.key_level
    if old is None:
        assert carried is None
        return
    assert carried is not None
    assert carried.bar_end == old.bar_end
    assert old.min_close_after is not None
    start = max(after_t - window_bars + 1, (_index(old) or 0) + 1)
    window_closes = (close.value for close in closes[start : after_t + 1])
    lowest: Decimal = min([old.min_close_after.value, *window_closes])
    assert carried.min_close_after == Price(lowest)
    assert _satisfied(rebuilt, "key_level_intact") is (lowest >= old.price.value)
