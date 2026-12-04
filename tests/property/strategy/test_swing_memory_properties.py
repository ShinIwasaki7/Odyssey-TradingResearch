"""山と谷を覚える仕組みの性質（D36 §7 の 3・4・5・10・11、ADR-0049 第7項）。

無作為の人工の列（値の幅を狭くして、同じ高さ・同じ足が山と谷の両方・山の連続がよく起きる
ようにした）で、スイングハイ・スイングロー `swing_points` を足ごとに呼び、次を確かめる。

| 性質 | D36 §7 |
|---|---|
| 覚えたものが、規則を素朴に書き直した答え合わせ（列の全体を見て数え直す）と項目まで同じ | 4 |
| 先読みが無い: t までで切った列の答えと、全部の列の t の答えが同じ。点は t − N 以前 | 3 |
| 出力の性質: 山の価格はその足の高値、その後の最安値はその足より後の安値の最小 | 5 |
| 新しい足が 2 本以上ある評価（追いつき）も、1 本ずつ取り込んだ場合と同じ | 11(1) |
| 開始位置の違う 2 つの run が合流の後に同じ答えを出す（下の 1） | 9・10 |
| 途切れの後の作り直しが、並びを作り直し、見つからないものだけを引き継ぐ（下の 2） | 11(3)(4) |

1. 遅い run が山（谷）を見つけた後は直近の山（谷）が同じ。切り替わりの点から先の並びが同じ。
   覚えたものが一度同じになれば以後も同じ。
2. 並びはその時点から始めた run と同じ。新しい山（谷）が無ければ前のものを引き継ぎ、極値は
   今の窓の足だけで延ばす。
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from odyssey_fx.common.money import Price
from odyssey_fx.strategy.catalog.features import swing
from odyssey_fx.strategy.records.payloads import SwingKind, SwingMemory, SwingPoint
from tests.fixtures.strategy.swing import bar_end, oracle, price, run


@st.composite
def _series(draw: st.DrawFn) -> tuple[list[Price], list[Price], int, int]:
    """高値・安値の列と、左右の本数 N・窓の本数（追いつきが働く 2N + 2 本以上）。"""
    strength = draw(st.integers(min_value=1, max_value=3))
    window_bars = draw(st.integers(min_value=2 * strength + 2, max_value=4 * (2 * strength + 1)))
    length = draw(st.integers(min_value=window_bars + 1, max_value=window_bars + 40))
    highs = draw(st.lists(st.integers(0, 6), min_size=length, max_size=length))
    spreads = draw(st.lists(st.integers(0, 2), min_size=length, max_size=length))
    return (
        [price(value) for value in highs],
        [price(value - spread) for value, spread in zip(highs, spreads, strict=True)],
        strength,
        window_bars,
    )


def _index(point: SwingPoint | None) -> int | None:
    if point is None:
        return None
    for index in range(10_000):
        if bar_end(index) == point.bar_end:
            return index
    raise AssertionError(point)  # pragma: no cover


def _check_extremes(point: SwingPoint, highs: list[Price], lows: list[Price], t: int) -> None:
    index = _index(point)
    assert index is not None
    assert point.price == (highs[index] if point.kind is SwingKind.HIGH else lows[index])
    assert point.high_after == max(highs[index + 1 : t + 1])
    assert point.low_after == min(lows[index + 1 : t + 1])


@given(_series())
@settings(max_examples=150, deadline=None)
def test_the_memory_matches_the_rule_written_out_naively(
    data: tuple[list[Price], list[Price], int, int],
) -> None:
    """D36 §7 の 4・5: 足ごとの覚えたものが、列の全体から数え直した答えと同じ。"""
    highs, lows, strength, window_bars = data
    times = range(window_bars - 1, len(highs))
    for step in run(
        swing.evaluate, highs, lows, strength=strength, window_bars=window_bars, times=times
    ):
        expected = oracle(highs, lows, first=0, t=step.t, strength=strength)
        memory = step.memory
        assert tuple((p.kind, _index(p)) for p in memory.points) == expected.points
        assert _index(memory.last_high) == expected.last_high
        assert _index(memory.last_low) == expected.last_low
        assert memory.last_bar_end == bar_end(step.t)
        for point in (memory.last_high, memory.last_low, *memory.points):
            if point is not None:
                _check_extremes(point, highs, lows, step.t)
                assert point.bar_end <= bar_end(step.t - strength)
        if memory.last_high is not None:
            assert step.outputs["last_high"] == memory.last_high.price
            assert step.outputs["low_since_high"] == memory.last_high.low_after
        else:
            assert "last_high" not in step.outputs
            assert "low_since_high" not in step.outputs
        if memory.last_low is not None:
            assert step.outputs["last_low"] == memory.last_low.price
            assert step.outputs["high_since_low"] == memory.last_low.high_after
        else:
            assert "last_low" not in step.outputs


@given(_series(), st.data())
@settings(max_examples=100, deadline=None)
def test_the_answer_at_t_does_not_depend_on_later_bars(
    data: tuple[list[Price], list[Price], int, int], choice: st.DataObject
) -> None:
    """D36 §7 の 3: t までで切った列で動かした t の答えと、全部の列で動かした t の答えが同じ。"""
    highs, lows, strength, window_bars = data
    t = choice.draw(st.integers(min_value=window_bars - 1, max_value=len(highs) - 1))
    times = range(window_bars - 1, t + 1)
    full = run(swing.evaluate, highs, lows, strength=strength, window_bars=window_bars, times=times)
    cut = run(
        swing.evaluate,
        highs[: t + 1],
        lows[: t + 1],
        strength=strength,
        window_bars=window_bars,
        times=times,
    )
    assert full[-1].memory == cut[-1].memory
    assert full[-1].outputs == cut[-1].outputs


@given(_series(), st.data())
@settings(max_examples=150, deadline=None)
def test_catching_up_equals_taking_bars_one_by_one(
    data: tuple[list[Price], list[Price], int, int], choice: st.DataObject
) -> None:
    """D36 §7 の 11(1)・ADR-0049 第5項: 決着しなかった回の有無で、後の評価の答えは変わらない。

    飛ばす本数は、窓に最後に取り込んだ足とその前の 2N 本が残る範囲（追いつき E3）にする。
    """
    highs, lows, strength, window_bars = data
    longest = window_bars - 1 - 2 * strength
    times = [window_bars - 1]
    while True:
        step = choice.draw(st.integers(min_value=1, max_value=longest))
        if times[-1] + step >= len(highs):
            break
        times.append(times[-1] + step)
    every = {
        s.t: s
        for s in run(
            swing.evaluate,
            highs,
            lows,
            strength=strength,
            window_bars=window_bars,
            times=range(window_bars - 1, len(highs)),
        )
    }
    for s in run(
        swing.evaluate, highs, lows, strength=strength, window_bars=window_bars, times=times
    ):
        assert s.memory == every[s.t].memory
        assert s.outputs == every[s.t].outputs


@given(_series(), st.data())
@settings(max_examples=150, deadline=None)
def test_runs_started_at_different_bars_agree_after_they_meet(
    data: tuple[list[Price], list[Price], int, int], choice: st.DataObject
) -> None:
    """D36 §4.3・§7 の 9・10、ADR-0049 第6項: 開始位置への依存は合流の後に消える。

    - 遅い run が山（谷）を 1 つ見つけた後は、直近の山（谷）が早い run と同じ。
    - 遅い run の並びの 2 点目（切り替わりの点）から先は、早い run の並びの末尾と同じ。
    - 覚えたものが一度同じになれば、以後ずっと同じ。
    """
    highs, lows, strength, window_bars = data
    late_start = choice.draw(st.integers(min_value=window_bars - 1, max_value=len(highs) - 1))
    early = {
        s.t: s
        for s in run(
            swing.evaluate,
            highs,
            lows,
            strength=strength,
            window_bars=window_bars,
            times=range(window_bars - 1, len(highs)),
        )
    }
    met = False
    for s in run(
        swing.evaluate,
        highs,
        lows,
        strength=strength,
        window_bars=window_bars,
        times=range(late_start, len(highs)),
    ):
        other = early[s.t].memory
        late = s.memory
        if late.last_high is not None:
            assert late.last_high == other.last_high
        if late.last_low is not None:
            assert late.last_low == other.last_low
        if len(late.points) >= 2:
            tail = len(late.points) - 1
            assert late.points[1:] == other.points[-tail:]
        if met:
            assert late == other
        met = met or late == other


@given(_series(), st.data())
@settings(max_examples=150, deadline=None)
def test_a_rebuild_after_a_gap_carries_only_what_it_cannot_find_again(
    data: tuple[list[Price], list[Price], int, int], choice: st.DataObject
) -> None:
    """D36 §4.2 の E4・仮置き 21・32、§7 の 11(3)(4)。

    途切れ（窓より長い）の後の作り直しで、並びはその時点から始めた run と同じ。直近の山（谷）は
    窓に新しいものがあればそれ、無ければ前のものを引き継ぎ、その「後」の極値は前の値と今の窓の
    足だけから作る（途切れの間の足は含めない）。
    """
    highs, lows, strength, window_bars = data
    before_t = choice.draw(st.integers(min_value=window_bars - 1, max_value=len(highs) - 1))
    after_t = choice.draw(st.integers(min_value=before_t, max_value=len(highs) - 1))
    if after_t - before_t <= window_bars - 1 - 2 * strength:
        return  # 追いつき（E3）か何もしない（E5）。別の性質が確かめる
    before = run(
        swing.evaluate, highs, lows, strength=strength, window_bars=window_bars, times=[before_t]
    )[0].memory
    rebuilt = run(
        swing.evaluate,
        highs,
        lows,
        strength=strength,
        window_bars=window_bars,
        times=[after_t],
        memory=before,
    )[0].memory
    fresh = run(
        swing.evaluate, highs, lows, strength=strength, window_bars=window_bars, times=[after_t]
    )[0].memory

    assert rebuilt.points == fresh.points
    assert rebuilt.last_bar_end == fresh.last_bar_end
    first = after_t - window_bars + 1
    for found, carried, old in (
        (fresh.last_high, rebuilt.last_high, before.last_high),
        (fresh.last_low, rebuilt.last_low, before.last_low),
    ):
        if found is not None:
            assert carried == found
            continue
        assert carried is not None or old is None
        if carried is None or old is None:
            continue
        assert carried.bar_end == old.bar_end
        start = max(first, (_index(old) or 0) + 1)
        assert carried.low_after == min([old.low_after, *lows[start : after_t + 1]])
        assert carried.high_after == max([old.high_after, *highs[start : after_t + 1]])


def test_the_property_helpers_agree_on_a_tiny_series() -> None:
    """答え合わせ自体の確かめ: 足 1 が山、足 2 が谷（N = 1）。"""
    highs = [price(v) for v in (1, 3, 2, 4)]
    lows = [price(v) for v in (0, 2, 0, 3)]
    expected = oracle(highs, lows, first=0, t=3, strength=1)
    assert expected.points == ((SwingKind.HIGH, 1), (SwingKind.LOW, 2))
    memory: SwingMemory = run(swing.evaluate, highs, lows, strength=1, window_bars=4, times=[3])[
        0
    ].memory
    assert _index(memory.last_low) == 2
