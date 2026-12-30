"""スイングハイ・スイングロー `swing_points` と、山と谷を覚える仕組み（D36 §4.1・§4.2・§4.4・§7）。

人工の価格の列で、部品を直接呼んで確かめる。値は手で計算できる短い列にした。

| 何を確かめるか | D36 §7 の番号 |
|---|---|
| 山と谷・直近の山と谷・その後の極値が手計算と合う（D36 §3.1 の例） | 1 |
| 同じ高さが並ぶ・同じ足が山と谷の両方・山が続く・全部同じ価格・一方向に動き続ける | 2 |
| 確定前の山谷を出さない（山の位置は常に t − N 以前） | 3 |
| 追いつき・作り直し・何もしない・失敗（覚えたものの状態×出来事表 E2〜E6） | 4・11(1)(3)(4)・12 |
| 開始位置を変えても、合流の後は答えが一致する（部品の単位） | 9 の部品の単位 |
| 登録の検査・パラメータの関係・状態の型・状態にだけ使う型 | 7・8 |

答え合わせ（`tests.fixtures.strategy.swing.oracle`）と無作為の列での一致は、
`tests/property/strategy/test_swing_memory_properties.py` が確かめる。ランタイムを通す
状態×出来事表の E1・E7・E8 は `tests/semantics/strategy/test_swing_points_runtime.py`。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

import pytest

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price
from odyssey_fx.common.time import UtcTime
from odyssey_fx.strategy.catalog.features import swing, swing_memory
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ComponentRegistration, StatefulImplementation
from odyssey_fx.strategy.declarations.datatypes import SWING_MEMORY_V1
from odyssey_fx.strategy.declarations.specs import BoolValue, OutputSpec, PortKind, StrValue
from odyssey_fx.strategy.records.payloads import (
    SwingKind,
    SwingMemory,
    SwingPoint,
    payload_type_for,
)
from odyssey_fx.strategy.runtime.requests import ResolvedInputs, ValueWindow
from tests.fixtures.strategy.swing import (
    Step,
    bar_end,
    inputs_at,
    parameters,
    price,
    run,
)

#: D36 §3.1 の例の前に置く平らな足の本数。窓を登録の関係どおりの 4 ×（2N ＋ 1）＝ 20 本にして、
#: 1 本ずつの追いつきで動かすため（平らな足どうしからは山も谷もできない）。
PREFIX = 16

#: D36 §3.1 の例の高値（N = 2）。安値は高値より 0.20 低い。例の足 k は列の足 PREFIX + k。
EXAMPLE_HIGHS = tuple(
    price(text)
    for text in ("100.00",) * PREFIX
    + (
        "100.10",
        "100.30",
        "100.50",
        "100.40",
        "100.20",
        "100.35",
        "100.60",
        "100.55",
        "100.45",
    )
)
EXAMPLE_LOWS = tuple(
    price(text)
    for text in ("99.80",) * PREFIX
    + (
        "99.90",
        "100.10",
        "100.30",
        "100.20",
        "100.00",
        "100.15",
        "100.40",
        "100.35",
        "100.25",
    )
)


def _example(times: Sequence[int]) -> dict[int, Step]:
    """例の足 k の確定ごとに部品を呼ぶ（N = 2、窓 20 本）。戻り値の鍵は例の足の番号。"""
    steps = _run(
        EXAMPLE_HIGHS,
        EXAMPLE_LOWS,
        strength=2,
        window_bars=20,
        times=[PREFIX + k for k in times],
    )
    return {step.t - PREFIX: step for step in steps}


def _prices(values: Sequence[int | Price]) -> list[Price]:
    return [value if isinstance(value, Price) else price(value) for value in values]


def _run(
    highs: Sequence[int | Price],
    lows: Sequence[int | Price],
    *,
    strength: int,
    window_bars: int,
    times: list[int] | range,
    memory: SwingMemory | None = None,
) -> list[Step]:
    return run(
        swing.evaluate,
        _prices(highs),
        _prices(lows),
        strength=strength,
        window_bars=window_bars,
        times=list(times),
        memory=memory,
    )


def _by_t(steps: list[Step]) -> dict[int, Step]:
    return {step.t: step for step in steps}


# --- 1. 手計算と合う ----------------------------------------------------------------


def test_the_example_of_d36_finds_the_high_only_after_its_right_bars_close() -> None:
    """D36 §3.1 の例: 3 本目（100.50）は 5 本目の確定で山と認め、7 本目は 9 本目の確定まで
    使わない（例の足 k は 0 から数える。3 本目は足 2）。"""
    steps = _example(range(4, 9))

    assert steps[4].outputs["last_high"] == price("100.50")
    assert steps[7].outputs["last_high"] == price("100.50")
    assert steps[8].outputs["last_high"] == price("100.60")


def test_the_example_of_d36_gives_the_extremes_after_the_last_high_and_low() -> None:
    """その後の最安値・最高値は、山（谷）の次の足から今の足まで（手計算）。"""
    steps = _example(range(4, 9))

    # 足 7 の時点: 山は足 2。足 3〜7 の安値の最小は足 4 の 100.00。
    assert steps[7].outputs["low_since_high"] == price("100.00")
    # 谷は足 4（100.00）。左 100.30・100.20 より低く、右 100.15・100.40 以下。足 6 の確定で認める。
    assert "last_low" not in steps[5].outputs
    assert steps[6].outputs["last_low"] == price("100.00")
    assert steps[6].outputs["high_since_low"] == price("100.60")
    # 足 8 の時点: 山は足 6（100.60）。その後の安値の最小は足 8 の 100.25。
    assert steps[8].outputs["low_since_high"] == price("100.25")
    assert steps[8].outputs["high_since_low"] == price("100.60")


def test_the_example_of_d36_remembers_the_alternating_sequence() -> None:
    """並びは 山（足 2）→ 谷（足 4）→ 山（足 6）。各点は足の区間の終わりの時刻で見分ける。"""
    memory = _example(range(4, 9))[8].memory

    assert [(point.kind, point.bar_end) for point in memory.points] == [
        (SwingKind.HIGH, bar_end(PREFIX + 2)),
        (SwingKind.LOW, bar_end(PREFIX + 4)),
        (SwingKind.HIGH, bar_end(PREFIX + 6)),
    ]
    assert memory.last_bar_end == bar_end(PREFIX + 8)
    assert memory.key_level is None


def test_the_outputs_are_omitted_until_a_high_or_low_is_found() -> None:
    """D36 の仮置き 19: run の中でまだ山（谷）が無いときだけ、その出力を省く。"""
    steps = _example([4])

    assert set(steps[4].outputs) == {"last_high", "low_since_high"}


# --- 2. 境界 ------------------------------------------------------------------------


def test_of_two_equal_highs_the_earlier_bar_is_the_high() -> None:
    """D36 の仮置き 1: 左より「高い」、右「以上」。同じ高さが並んだら先の足を山にする。"""
    highs = (1, 2, 3, 3, 2, 1, 0)
    lows = (0, 1, 2, 2, 1, 0, -1)
    memory = _run(highs, lows, strength=2, window_bars=7, times=[6])[-1].memory

    assert memory.last_high is not None
    assert memory.last_high.bar_end == bar_end(2)
    assert [point.bar_end for point in memory.points] == [bar_end(2)]


def test_of_two_equal_lows_the_earlier_bar_is_the_low() -> None:
    """D36 の仮置き 1: 谷は左より「低い」、右「以下」。"""
    highs = (5, 4, 3, 3, 4, 5, 6)
    lows = (4, 3, 2, 2, 3, 4, 5)
    memory = _run(highs, lows, strength=2, window_bars=7, times=[6])[-1].memory

    assert memory.last_low is not None
    assert memory.last_low.bar_end == bar_end(2)


def test_a_bar_that_is_both_a_high_and_a_low_stays_out_of_the_sequence() -> None:
    """D36 の仮置き 2: 並びには足さず、直近の山・直近の谷には両方とも使う。"""
    # 足 1 は高値 3 で左右より高く、安値 -3 で左右より低い（はらみの逆の大きな足）。
    highs = (1, 3, 2, 2)
    lows = (0, -3, -1, -1)
    step = _run(highs, lows, strength=1, window_bars=3, times=[2])[0]

    assert step.memory.points == ()
    assert step.outputs["last_high"] == price(3)
    assert step.outputs["last_low"] == price(-3)
    assert step.outputs["low_since_high"] == price(-1)
    assert step.outputs["high_since_low"] == price(2)


def test_consecutive_highs_keep_only_the_higher_one() -> None:
    """D36 の仮置き 3: 山が続いたら高い方だけを残す。直近の山（まとめる前）は新しい方。"""
    # 足 1 が山（5）、足 3 が山（4）。その間に谷は無い（足 2 の安値は左右より低くない）。
    highs = (1, 5, 3, 4, 2)
    lows = (0, 2, 2, 2, 1)
    memory = _run(highs, lows, strength=1, window_bars=5, times=[4])[-1].memory

    assert [(point.kind, point.bar_end) for point in memory.points] == [
        (SwingKind.HIGH, bar_end(1))
    ]
    assert memory.last_high is not None
    assert memory.last_high.bar_end == bar_end(3)


def test_consecutive_equal_lows_keep_the_newer_one() -> None:
    """D36 の仮置き 3: 同じ値なら新しい方を残す。"""
    highs = (5, 3, 2, 3, 5)
    lows = (4, 1, 2, 1, 4)
    memory = _run(highs, lows, strength=1, window_bars=5, times=[4])[-1].memory

    assert [(point.kind, point.bar_end) for point in memory.points] == [(SwingKind.LOW, bar_end(3))]


def test_a_flat_series_has_no_highs_and_no_lows() -> None:
    """全部同じ価格なら、左より「高い」が成り立たないので山も谷も無い。出力は1つも出ない。"""
    flat = (1,) * 12
    steps = _run(flat, flat, strength=1, window_bars=12, times=[11])

    assert steps[0].outputs == {}
    assert steps[0].memory.points == ()


def test_a_series_moving_one_way_has_no_highs_and_no_lows() -> None:
    """一方向に動き続けると山も谷もできない（D36 の仮置き 19 が出力を省く場合）。"""
    rising = tuple(range(12))
    steps = _run(rising, tuple(v - 1 for v in rising), strength=2, window_bars=12, times=[11])

    assert steps[0].outputs == {}


def test_the_minimum_window_finds_one_candidate() -> None:
    """窓がちょうど 2N + 1 本なら、候補は真ん中の 1 本だけ。"""
    steps = _run((1, 3, 2), (0, 2, 1), strength=1, window_bars=3, times=[2])

    assert steps[0].outputs["last_high"] == price(3)


def test_a_window_too_short_for_the_strength_fails() -> None:
    """2N + 1 本に満たない窓では山と谷を調べられない（黙って何も出さないのではなく失敗）。"""
    with pytest.raises(KernelValueError, match="cannot hold a swing"):
        _run((1, 3), (0, 2), strength=1, window_bars=2, times=[1])


# --- 3. 先読みが無い ----------------------------------------------------------------


def test_a_high_is_never_younger_than_n_bars() -> None:
    """D36 §4.1: 位置 i の山は i + N 本目の確定まで現れない。"""
    highs = (1, 4, 2, 6, 3, 5, 1, 7, 2, 3, 1, 2)
    lows = tuple(v - 1 for v in highs)
    for step in _run(highs, lows, strength=1, window_bars=4, times=range(3, 12)):
        for point in (step.memory.last_high, step.memory.last_low, *step.memory.points):
            if point is not None:
                assert point.bar_end <= bar_end(step.t - 1)


# --- 4・11・12. 追いつき・作り直し・何もしない・失敗 -----------------------------------

#: 追いつきと作り直しのテストに使う列（N = 1、窓 6 本）。
WAVE_HIGHS = (2, 5, 3, 1, 4, 2, 6, 3, 2, 5, 1, 3, 2, 4, 1, 2, 3, 1, 4, 2)
WAVE_LOWS = tuple(v - 1 for v in WAVE_HIGHS)


def test_catching_up_over_skipped_bars_equals_taking_them_one_by_one() -> None:
    """E3（D36 §7 の 11(1)）: 新しい足が 2 本以上ある評価も、1 本ずつ取り込んだ場合と同じ。"""
    one_by_one = _by_t(_run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=range(5, 20)))
    skipping = _by_t(
        _run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=[5, 8, 9, 12, 14, 15, 18])
    )

    for t, step in skipping.items():
        assert step.memory == one_by_one[t].memory, t
        assert step.outputs == one_by_one[t].outputs, t


def test_catching_up_equals_ingesting_from_the_first_window() -> None:
    """D36 §7 の 4: 追いつきで作った覚えたものは、準備の窓の先頭から空の覚えたものへ取り込み直した
    結果と項目まで同じ（列の全体を 1 つの窓として渡して確かめる）。"""
    incremental = _run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=range(5, 20))[-1]
    at_once = _run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=20, times=[19])[-1]

    assert incremental.memory == at_once.memory


def test_the_same_window_twice_changes_nothing() -> None:
    """E5: 新しい足が無ければ何も取り込まず、同じ覚えたものから同じ答えを出す。"""
    first = _run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=[9])[0]
    again = _run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=[9], memory=first.memory)[
        0
    ]

    assert again.memory is first.memory
    assert again.outputs == first.outputs


def test_an_older_window_than_the_memory_fails() -> None:
    """E6: 窓の最後の足が最後に取り込んだ足より古ければ、黙って答えず失敗させる。"""
    later = _run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=[12])[0]

    with pytest.raises(KernelValueError, match="before the last ingested bar"):
        _run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=[11], memory=later.memory)


def test_a_gap_longer_than_the_window_rebuilds_the_sequence() -> None:
    """E4（D36 の仮置き 21）: 窓に最後に取り込んだ足が無ければ、並びを捨てて今の窓から作り直す。"""
    before = _run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=[8])[0]
    rebuilt = _run(
        WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=[19], memory=before.memory
    )[0]
    fresh = _run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=[19])[0]

    assert rebuilt.memory == fresh.memory
    assert rebuilt.outputs == fresh.outputs


def test_too_few_bars_before_the_last_ingested_bar_rebuilds_the_sequence() -> None:
    """E4（D36 の仮置き 21）: 最後に取り込んだ足が窓にあっても、その前に 2N 本無ければ作り直す。"""
    before = _run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=[8])[0]
    # 足 12 の窓は足 7..12。最後に取り込んだ足 8 は窓の 2 本目で、その前に 1 本しか無い。
    rebuilt = _run(
        WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=[12], memory=before.memory
    )[0]
    fresh = _run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=[12])[0]

    assert rebuilt.memory.points == fresh.memory.points
    assert rebuilt.memory.last_bar_end == bar_end(12)


#: 作り直しの窓に山も谷も無い列（N = 1、窓 5 本）。足 2 が山、足 4 が谷。足 6 に深い安値が
#: あるが、足 5 の次に足 15 で評価するので窓（足 11..15）に入らない（読めなかった足の代わり）。
#: 足 7 以降は上がり続けるので、作り直しの窓に新しい山も谷もできない。
CARRY_HIGHS = (1, 2, 4, 3, 2, 3, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9)
CARRY_LOWS = (0, 1, 3, 2, 1, 2, -9, 0, 1, 2, 3, 4, 5, 6, 7, 8)


def test_a_rebuild_without_new_swings_carries_the_last_high_and_low() -> None:
    """E4（D36 の仮置き 32）: 作り直しで新しい山・谷が見つからなければ引き継ぐ。

    出力を途切れさせない。

    引き継いだ点の「その後」の極値は、前の値に今の窓の足だけを足す。途切れの間の足（足 6 の
    深い安値）は窓に無いので含めない。
    """
    before = _run(CARRY_HIGHS, CARRY_LOWS, strength=1, window_bars=5, times=[5])[0]
    assert before.outputs["last_high"] == price(4)
    assert before.outputs["last_low"] == price(1)
    assert before.outputs["low_since_high"] == price(1)

    rebuilt = _run(
        CARRY_HIGHS, CARRY_LOWS, strength=1, window_bars=5, times=[15], memory=before.memory
    )[0]

    assert rebuilt.memory.points == ()
    assert rebuilt.outputs["last_high"] == price(4)
    assert rebuilt.outputs["last_low"] == price(1)
    # 足 2 の山の後: 前の最小 1（足 4）と、今の窓（足 11..15 の安値 4..8）。足 6 の -9 は含めない。
    assert rebuilt.outputs["low_since_high"] == price(1)
    # 足 4 の谷の後: 前の最大 3（足 5）と、今の窓の高値の最大 9。
    assert rebuilt.outputs["high_since_low"] == price(9)
    # 同じ時点から始めた run は山も谷も持たない（引き継いだぶんだけ違う。D36 §4.3 の 6）。
    fresh = _run(CARRY_HIGHS, CARRY_LOWS, strength=1, window_bars=5, times=[15])[0]
    assert fresh.outputs == {}


def test_a_rebuild_with_new_swings_replaces_the_carried_ones() -> None:
    """D36 §7 の 11(4): 作り直しの窓に新しい山・谷があれば置き換わる。

    置き換わった後は、その時点から始めた run と同じになる。
    """
    before = _run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=[5])[0]
    rebuilt = _run(
        WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=[17], memory=before.memory
    )[0]
    fresh = _run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=[17])[0]

    assert before.memory.last_high != fresh.memory.last_high
    assert rebuilt.memory == fresh.memory
    assert rebuilt.outputs == fresh.outputs


def test_a_carried_point_does_not_count_its_own_bar_or_older_bars() -> None:
    """作り直しで引き継ぐ点の極値には、その点の足より後の足だけを足す。

    D36 §4.2 の「その足より後」。
    """
    point = SwingPoint(
        kind=SwingKind.HIGH,
        price=price(9),
        bar_end=bar_end(3),
        bar_high=price(9),
        bar_low=price(-5),
        high_after=price(4),
        low_after=price(2),
    )
    memory = SwingMemory(ready=True, last_bar_end=bar_end(4), last_high=point)
    # N = 2、窓は足 1..10。最後に取り込んだ足 4 は窓の 4 本目で、その前に 2N = 4 本が無いので
    # 作り直しになる。高値は平ら、安値は足 4 以降が平らなので、作り直しで新しい山も谷もできない。
    highs = (1,) * 11
    lows = (0, -8, -8, -5) + (0,) * 7
    step = _run(highs, lows, strength=2, window_bars=10, times=[10], memory=memory)[0]

    # 足 4..10 の安値の最小は 0。点の足（足 3 の -5）とその前（足 1・2 の -8）は含めない。
    assert step.memory.points == ()
    assert step.outputs["last_high"] == price(9)
    assert step.outputs["low_since_high"] == price(0)


# --- 9. 開始位置を変えても、合流の後は一致する（部品の単位） ------------------------------


def test_runs_started_at_different_bars_agree_once_the_later_one_finds_a_high() -> None:
    """D36 §4.3: 遅く始めた run が山を 1 つ見つけた後は、直近の山とその後の最安値が一致する。

    遅く始めた run の準備の窓の先頭は、早い run が覚えている山（足 1）より後にある。合流までは
    遅い run だけが山を持たない。
    """
    early = _by_t(_run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=range(5, 20)))
    late = _by_t(_run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=range(9, 20)))

    found = min(t for t, step in late.items() if step.memory.last_high is not None)
    for t in range(found, 20):
        assert late[t].outputs["last_high"] == early[t].outputs["last_high"], t
        assert late[t].outputs["low_since_high"] == early[t].outputs["low_since_high"], t


def test_runs_started_at_different_bars_converge_to_the_same_memory() -> None:
    """D36 §4.3・ADR-0049 第6項: 覚えたものが一度同じになれば、以後はずっと同じ。"""
    early = _by_t(_run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=range(5, 20)))
    late = _by_t(_run(WAVE_HIGHS, WAVE_LOWS, strength=1, window_bars=6, times=range(9, 20)))

    same = [t for t in late if late[t].memory == early[t].memory]
    assert same, "the two runs never converged on this series"
    assert same == list(range(same[0], 20))
    assert late[9].memory != early[9].memory


# --- 7・8. 登録・状態の型・パラメータの関係 ----------------------------------------------


def test_swing_points_is_registered_with_its_state_and_relation() -> None:
    """D05 §4.1 の検査 (a)〜(e) を通って登録される（状態の型の一致を含む）。"""
    registration = INITIAL_CATALOG.get(swing.REGISTRATION.key)

    assert registration is swing.REGISTRATION
    assert swing.CONTRACT.state_spec is swing_memory.STATE_SPEC
    assert swing.CONTRACT.state_spec.state_type == SWING_MEMORY_V1
    assert swing.CONTRACT.state_spec.initial.values == {"ready": BoolValue(False)}
    assert isinstance(registration.implementation, StatefulImplementation)
    assert registration.parameter_constraint is swing_memory.PARAMETER_CONSTRAINT


def test_the_initial_state_is_built_from_the_declared_literal() -> None:
    """E1: ランタイムは状態の型の内容型を宣言の初期値から作る（D05 §6.5）。他の項目は空。"""
    (payload_type,) = payload_type_for(SWING_MEMORY_V1)
    state = payload_type(ready=False)

    assert state == SwingMemory(ready=False)
    assert state.points == ()
    assert state.last_high is None


def test_the_parameter_relation_needs_four_swing_spans() -> None:
    """D36 の仮置き 8: `window_bars >= 4 * (2 * strength + 1)`。"""
    check = swing_memory.PARAMETER_CONSTRAINT.check

    assert check(parameters(strength=2, window_bars=20))
    assert not check(parameters(strength=2, window_bars=19))
    assert check(parameters(strength=3, window_bars=180))
    with pytest.raises(KernelValueError, match="must be integers"):
        check(
            {
                **parameters(window_bars=20),
                "strength": replace(parameters(strength=2)["strength"], value=StrValue("2")),
            }
        )


def test_the_parameter_ranges_follow_d36() -> None:
    """D36 の仮置き 8: N は 1〜10 本、窓は 10〜1000 本。"""
    strength = swing.CONTRACT.parameters["strength"].bounds
    window = swing.CONTRACT.parameters["window_bars"].bounds
    assert strength is not None and window is not None
    assert (strength.minimum, strength.maximum) == (1, 10)
    assert (window.minimum, window.maximum) == (10, 1000)


def test_a_state_only_type_cannot_be_an_output() -> None:
    """D04 §5: `swing_memory@v1` は状態にだけ使う。出力の型にした契約は登録で拒否する。"""
    outputs = dict(swing.CONTRACT.outputs)
    outputs["memory"] = OutputSpec(
        data_type=SWING_MEMORY_V1, kind=PortKind.VALUE, reference_schema={}, retrigger_mode=None
    )
    contract = replace(swing.CONTRACT, outputs=outputs, description=None)

    with pytest.raises(KernelValueError, match="only for state"):
        ComponentRegistration(
            contract=contract,
            implementation=swing.REGISTRATION.implementation,
            implementation_ref=swing.IMPLEMENTATION_REF,
        )


def test_a_state_only_type_cannot_be_an_input() -> None:
    """D04 §5: 入力の型にした契約も登録で拒否する。"""
    inputs = dict(swing.CONTRACT.inputs)
    inputs["memory"] = replace(swing.CONTRACT.inputs["highs"], data_type=SWING_MEMORY_V1)
    contract = replace(swing.CONTRACT, inputs=inputs, description=None)

    with pytest.raises(KernelValueError, match="only for state"):
        ComponentRegistration(
            contract=contract,
            implementation=swing.REGISTRATION.implementation,
            implementation_ref=swing.IMPLEMENTATION_REF,
        )


def test_the_component_rejects_a_state_of_another_type() -> None:
    """状態の型が違えば、欠損に読み替えず失敗させる。"""
    with pytest.raises(KernelValueError, match="must be a SwingMemory"):
        swing.evaluate(
            inputs_at([price(1)] * 3, [price(0)] * 3, 2, 3),
            parameters(strength=1, window_bars=3),
            object(),
        )


def test_the_component_rejects_a_window_of_the_wrong_length() -> None:
    """宣言した本数と実際に読んだ履歴が食い違ったら、黙って計算しない。"""
    with pytest.raises(KernelValueError, match="expected 6 bars"):
        swing.evaluate(
            inputs_at([price(1)] * 5, [price(0)] * 5, 4, 5),
            parameters(strength=1, window_bars=6),
            SwingMemory(ready=False),
        )


def test_the_memory_keeps_at_most_six_points() -> None:
    """D36 の仮置き 22: 並びは直近の 6 点まで（山 3 つ・谷 3 つ）。"""
    highs = (1, 3, 1, 3, 1, 3, 1, 3, 1, 3, 1, 3, 1, 3, 1, 3, 1)
    lows = tuple(v - 1 for v in highs)
    memory = _run(highs, lows, strength=1, window_bars=17, times=[16])[0].memory

    assert len(memory.points) == 6
    assert [point.kind for point in memory.points] == [SwingKind.LOW, SwingKind.HIGH] * 3
    assert memory.points[-1].bar_end == bar_end(15)


def test_the_memory_type_rejects_a_sequence_that_does_not_alternate() -> None:
    """覚えたものの型の不変条件: 並びは山と谷が交互で、時刻の順。"""
    high = SwingPoint(
        kind=SwingKind.HIGH,
        price=price(3),
        bar_end=bar_end(1),
        bar_high=price(3),
        bar_low=price(2),
        high_after=price(2),
        low_after=price(1),
    )
    later_high = replace(high, bar_end=bar_end(3))
    with pytest.raises(KernelValueError, match="alternate"):
        SwingMemory(ready=True, last_bar_end=bar_end(4), points=(high, later_high))
    with pytest.raises(KernelValueError, match="not ready"):
        SwingMemory(ready=False, points=(high,))


# --- 窓の読み方の失敗（D36 §14.2 の 4、ADR-0049 の不採用「評価の回数で足を数える」） ---------


def _windows(t: int) -> tuple[ValueWindow, ValueWindow]:
    inputs = inputs_at([price(v) for v in WAVE_HIGHS], [price(v) for v in WAVE_LOWS], t, 6)
    (highs,) = inputs.by_name["highs"]
    (lows,) = inputs.by_name["lows"]
    assert isinstance(highs, ValueWindow)
    assert isinstance(lows, ValueWindow)
    return highs, lows


def _evaluate_windows(highs: ValueWindow, lows: ValueWindow) -> object:
    return swing.evaluate(
        ResolvedInputs(by_name={"highs": (highs,), "lows": (lows,)}),
        parameters(strength=1, window_bars=6),
        SwingMemory(ready=False),
    )


def test_a_window_element_without_its_bar_interval_fails() -> None:
    """足の区間を持たない要素があれば、位置で数えずに失敗させる。"""
    highs, lows = _windows(5)
    samples = list(highs.samples)
    samples[2] = replace(samples[2], observation_interval=None)

    with pytest.raises(KernelValueError, match="observation interval"):
        _evaluate_windows(ValueWindow(samples=tuple(samples)), lows)


def test_highs_and_lows_read_from_different_bars_fail() -> None:
    """高値の窓と安値の窓が別の足を読んでいたら、失敗させる。"""
    highs, _ = _windows(5)
    _, later_lows = _windows(6)

    with pytest.raises(KernelValueError, match="same bars"):
        _evaluate_windows(highs, later_lows)


def test_a_window_out_of_time_order_fails() -> None:
    """窓の足が古い順に並んでいなければ、失敗させる。"""
    highs, lows = _windows(5)

    with pytest.raises(KernelValueError, match="time order"):
        _evaluate_windows(
            ValueWindow(samples=tuple(reversed(highs.samples))),
            ValueWindow(samples=tuple(reversed(lows.samples))),
        )


# --- 実装 PR 2 が使う経路: 終値の極値と、足ごとの手順（D36 §4.2 の手順 4） --------------------


def test_close_extremes_and_the_after_bar_step_follow_each_ingested_bar() -> None:
    """終値を読むと点に終値の極値が付き、`after_bar` は取り込む足ごとに 1 回ずつ呼ばれる。

    追いつき（新しい足 2 本）でも足ごとに呼ばれ、`after_bar` が置いた守っている押し安値は、
    以後の足の取り込みで「その後」の終値の極値が延びる。
    """
    highs = [price(v) for v in WAVE_HIGHS]
    lows = [price(v) for v in WAVE_LOWS]
    closes = [price(v) for v in WAVE_HIGHS[:1] + WAVE_LOWS[1:]]
    seen: list[UtcTime] = []

    def after_bar(memory: SwingMemory, bar: swing_memory.SwingBar) -> SwingMemory:
        seen.append(bar.end)
        if memory.key_level is None and memory.last_low is not None:
            return replace(memory, key_level=memory.last_low)
        return memory

    def bars_at(t: int) -> tuple[swing_memory.SwingBar, ...]:
        return swing_memory.read_bars(
            inputs_at(highs, lows, t, 6, closes=closes), window_bars=6, with_closes=True
        )

    first = swing_memory.advance(SwingMemory(ready=False), bars_at(5), 1, after_bar=after_bar)
    assert seen == [bar_end(i) for i in (2, 3, 4, 5)]  # 窓 6 本のうち 2N+1 本目以降
    later = swing_memory.advance(first, bars_at(7), 1, after_bar=after_bar)
    assert seen[4:] == [bar_end(6), bar_end(7)]  # 追いつきで足ごとに 1 回

    key_level = later.key_level
    assert key_level is not None
    key_index = next(i for i in range(20) if bar_end(i) == key_level.bar_end)
    assert key_level.min_close_after == min(closes[key_index + 1 : 8])
    assert key_level.max_close_after == max(closes[key_index + 1 : 8])
    assert all(point.max_close_after is not None for point in later.points)
