"""合流に要る長さの見積り（D36 §4.3 の 4・§5.2。4 時間足・N = 3 で約 50〜70 本）を人工の値動きで
確かめる（実装 PR 4 の後半 4b）。

価格が無作為に動くときの見積りなので、乱数の種を固定した人工の 4 時間足（15 分足 16 本ぶんを
±0.002 ずつ無作為に動かした足）を作り、ダウ理論のトレンドの覚え方（`swing_memory.advance` と、
`dow_trend` が足ごとに当てる守っている押し安値の置き換え）を次の 2 つの run で比べる。

- 早く始めた run: 足 0 から取り込む。
- 遅く始めた run: 足 `start` から取り込む（その run の準備の窓の先頭が `start`）。

**合流の十分条件**（D36 §4.3 の 3）は「窓の先頭から N 本より後に切り替わり 1 回 ＋ 4 点」で、
覚えた並びが 5 点そろった時点に当たる。確かめること:

1. 十分条件がそろった後は、上昇の判定（`condition`）がいつも早く始めた run と同じ
   （ADR-0049 の約束）。
2. 十分条件がそろうまでの長さ（窓の先頭から数えた本数）は、どの試行でも D36-12 の準備の 180 本より
   短い。長さの分布（中央値・9 割・最大）は D36 §14.5 に記録した（このテストの標本そのもの）。

値はすべて人工（相場のデータは読まない）。
"""

from __future__ import annotations

import random
import statistics
from dataclasses import replace
from datetime import timedelta
from typing import Final

from odyssey_fx.common.money import Price, decimal_from_str
from odyssey_fx.common.time import UtcTime
from odyssey_fx.strategy.catalog.conditions import dow
from odyssey_fx.strategy.catalog.features.swing_memory import UP, SwingBar, advance
from odyssey_fx.strategy.records.payloads import SwingMemory

#: 4 時間足の N（D36 §8.1）と準備の窓（D36-12）。
STRENGTH: Final = 3
WINDOW: Final = 180
#: 標本: 乱数の種 8 個 × 遅く始める位置 8 個。
SEEDS: Final = range(8)
STARTS: Final = range(100, 500, 50)
BARS: Final = 700
FIRST_END: Final = UtcTime.parse("2015-01-05T04:00:00Z")


def _walk(seed: int) -> list[SwingBar]:
    rng = random.Random(seed)
    level = 150_000
    bars: list[SwingBar] = []
    for index in range(BARS):
        values = []
        for _ in range(16):
            level += rng.choice((-2, 2))
            values.append(level)

        def price(points: int) -> Price:
            return Price(decimal_from_str(f"{points / 1000:.3f}"))

        bars.append(
            SwingBar(
                end=FIRST_END + timedelta(hours=4 * index),
                high=price(max(values)),
                low=price(min(values)),
                close=price(values[-1]),
            )
        )
    return bars


def _hold_key_level(memory: SwingMemory, _bar: SwingBar) -> SwingMemory:
    """`dow_trend` の取り込みの手順 4（D36 §4.2）: 上昇が成り立てばその時点の押し安値を守る。"""
    key = dow.trend_key_level(memory, UP)
    return memory if key is None else replace(memory, key_level=key)


def _run(bars: list[SwingBar], start: int) -> dict[int, tuple[bool, int]]:
    """足 `start` から取り込んだ run の、各足での（上昇の判定、並びの点の数）。"""
    memory = SwingMemory(ready=False)
    found: dict[int, tuple[bool, int]] = {}
    for index in range(start + 2 * STRENGTH, len(bars)):
        window = bars[max(start, index - WINDOW + 1) : index + 1]
        memory = advance(memory, window, STRENGTH, after_bar=_hold_key_level)
        found[index] = (dow.trend_key_level(memory, UP) is not None, len(memory.points))
    return found


def _lengths() -> tuple[list[int], int]:
    lengths: list[int] = []
    violations = 0
    for seed in SEEDS:
        bars = _walk(seed)
        early = _run(bars, 0)
        for start in STARTS:
            late = _run(bars, start)
            settled = min(index for index, (_, points) in late.items() if points >= 5)
            lengths.append(settled - start + 1)
            violations += sum(
                late[index][0] != early[index][0] for index in late if index >= settled
            )
    return lengths, violations


def test_the_merge_condition_settles_well_within_the_180_bar_warmup() -> None:
    lengths, violations = _lengths()
    assert violations == 0
    assert len(lengths) == len(SEEDS) * len(STARTS)
    ordered = sorted(lengths)
    assert max(ordered) < WINDOW
    # D36 §14.5 に記録した分布（この標本の 64 試行）。見積りの約 50〜70 本は多めの側で、
    # 中央値はそれより短く、9 割と最大は見積りの幅の中にある。
    assert statistics.median(ordered) == 34
    assert ordered[int(len(ordered) * 0.9)] == 53
    assert max(ordered) == 67
