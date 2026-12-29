"""山と谷を覚える部品のテストのツール（D36 §7）。

人工の価格の列（1時間ごとの足）を、部品が受け取る窓の形にし、足を1本ずつ進めながら部品を
直接呼ぶ。あわせて、覚え方の規則（D36 §4.1・§4.2）を素朴に書き直した答え合わせ（`oracle`）を
置く。答え合わせは部品の実装を使わず、列の全体を見て「足 t の時点で認められている山と谷」を
数え直す。

価格はすべて人工の値で、相場のデータは読まない（ADR-0037 第1項・ADR-0041 第2項）。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Final

from odyssey_fx.common.money import Price, decimal_from_str
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.strategy.catalog.registry import ComponentOutputs
from odyssey_fx.strategy.compiler.compiled import ResolvedMarketSource, ResolvedParameter
from odyssey_fx.strategy.declarations.refs import MarketDataField
from odyssey_fx.strategy.declarations.specs import FloatValue, IntValue, StrValue, UnitRef
from odyssey_fx.strategy.records.payloads import (
    SWING_MEMORY_MAX_POINTS,
    SwingKind,
    SwingMemory,
)
from odyssey_fx.strategy.runtime.requests import ResolvedInputs, ValueSample, ValueWindow
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES

__all__ = [
    "DOW_EXAMPLE_ROWS",
    "FIB_EXAMPLE_ROWS",
    "FIRST_END",
    "Evaluate",
    "Expected",
    "Row",
    "Step",
    "bar_end",
    "columns",
    "inputs_at",
    "oracle",
    "parameters",
    "price",
    "ratio_parameter",
    "run",
    "text_parameter",
]

#: 足 0 の区間の終わりの時刻。足 i の区間は [FIRST_END + (i - 1) 時間, FIRST_END + i 時間)。
FIRST_END: Final = UtcTime.from_components(2015, 1, 5, 1, 0)

#: 部品の評価関数（`swing_points.evaluate` の形）。
Evaluate = Callable[[ResolvedInputs, Mapping[str, ResolvedParameter], object], ComponentOutputs]


def price(text: str | int | float) -> Price:
    """人工の価格。数で渡すと 100 を足した値にする（例: 3 → 103）。"""
    if isinstance(text, str):
        return Price(decimal_from_str(text))
    return Price(decimal_from_str("100") + decimal_from_str(repr(text)))


def bar_end(index: int) -> UtcTime:
    """足 `index` の区間の終わりの時刻。"""
    return FIRST_END + timedelta(hours=index)


def _window(values: Sequence[Price], first: int, field: MarketDataField) -> ValueWindow:
    source = ResolvedMarketSource(SIGNAL_SERIES, field)
    samples = []
    for offset, value in enumerate(values):
        end = bar_end(first + offset)
        samples.append(
            ValueSample(
                payload=value,
                source=source,
                freshness_time=end,
                observation_interval=Interval(start=end - timedelta(hours=1), end=end),
            )
        )
    return ValueWindow(samples=tuple(samples))


def inputs_at(
    highs: Sequence[Price],
    lows: Sequence[Price],
    t: int,
    window_bars: int,
    closes: Sequence[Price] | None = None,
) -> ResolvedInputs:
    """足 t を今の足とする窓（足 t − window_bars + 1..t）を、部品が受け取る形にする。"""
    first = t - window_bars + 1
    if first < 0:
        raise ValueError(f"bar {t} has fewer than {window_bars} bars of history")
    by_name = {
        "highs": (_window(highs[first : t + 1], first, MarketDataField.HIGH),),
        "lows": (_window(lows[first : t + 1], first, MarketDataField.LOW),),
    }
    if closes is not None:
        by_name["closes"] = (_window(closes[first : t + 1], first, MarketDataField.CLOSE),)
    return ResolvedInputs(by_name=by_name)


def parameters(**values: int) -> dict[str, ResolvedParameter]:
    """整数のパラメータを解決済みの形にする。"""
    return {
        name: ResolvedParameter(name=name, value=IntValue(value), unit=None, decimal_value=None)
        for name, value in values.items()
    }


def text_parameter(name: str, value: str) -> dict[str, ResolvedParameter]:
    """文字列のパラメータ（向き `direction` など）を解決済みの形にする。"""
    resolved = ResolvedParameter(name=name, value=StrValue(value), unit=None, decimal_value=None)
    return {name: resolved}


def ratio_parameter(name: str, text: str) -> dict[str, ResolvedParameter]:
    """比率のパラメータを、ランタイムと同じく厳密な 10 進数つきの解決済みの形にする（D05 §4.4）。"""
    return {
        name: ResolvedParameter(
            name=name,
            value=FloatValue(float(text)),
            unit=UnitRef.RATIO,
            decimal_value=decimal_from_str(text),
        )
    }


@dataclass(frozen=True, slots=True)
class Step:
    """評価1回の結果（今の足・出力・新しい覚えたもの）。"""

    t: int
    outputs: Mapping[str, object]
    memory: SwingMemory


def run(
    evaluate: Evaluate,
    highs: Sequence[Price],
    lows: Sequence[Price],
    *,
    strength: int,
    window_bars: int,
    times: Sequence[int],
    memory: SwingMemory | None = None,
    closes: Sequence[Price] | None = None,
    extra: Mapping[str, ResolvedParameter] | None = None,
) -> list[Step]:
    """`times` の各足で部品を順に呼ぶ（run の最初は「準備が済んでいない」から始める）。

    終値の窓を読む部品（D36 §4.5・§4.6）には `closes` を、整数でないパラメータ（向き・比率）は
    `extra` に解決済みの形で渡す。
    """
    state: object = SwingMemory(ready=False) if memory is None else memory
    steps: list[Step] = []
    resolved = {
        **parameters(strength=strength, window_bars=window_bars),
        **(dict(extra) if extra is not None else {}),
    }
    for t in times:
        result = evaluate(inputs_at(highs, lows, t, window_bars, closes), resolved, state)
        assert isinstance(result.new_state, SwingMemory)
        state = result.new_state
        steps.append(Step(t=t, outputs=dict(result.outputs), memory=result.new_state))
    return steps


@dataclass(frozen=True, slots=True)
class Expected:
    """答え合わせの結果（点は (種類, 足の番号) で表す）。"""

    points: tuple[tuple[SwingKind, int], ...]
    last_high: int | None
    last_low: int | None


def _is_high(highs: Sequence[Price], c: int, n: int) -> bool:
    return all(highs[c] > highs[i] for i in range(c - n, c)) and all(
        highs[c] >= highs[i] for i in range(c + 1, c + n + 1)
    )


def _is_low(lows: Sequence[Price], c: int, n: int) -> bool:
    return all(lows[c] < lows[i] for i in range(c - n, c)) and all(
        lows[c] <= lows[i] for i in range(c + 1, c + n + 1)
    )


def oracle(
    highs: Sequence[Price], lows: Sequence[Price], *, first: int, t: int, strength: int
) -> Expected:
    """足 `first` から足 t までを空の覚えたものから取り込んだときの山と谷（D36 §4.1・§4.2）。

    候補になれるのは足 first + N..t − N（左右に N 本ずつ、取り込んだ足の範囲にあるもの）。
    同じ足が山と谷の両方なら並びに入れず、続いた同じ種類は極端な方（同じなら新しい方）を残す。
    """
    n = strength
    points: list[tuple[SwingKind, int]] = []
    last_high: int | None = None
    last_low: int | None = None
    for c in range(first + n, t - n + 1):
        is_high = _is_high(highs, c, n)
        is_low = _is_low(lows, c, n)
        if is_high:
            last_high = c
        if is_low:
            last_low = c
        if is_high == is_low:
            continue
        kind = SwingKind.HIGH if is_high else SwingKind.LOW
        if points and points[-1][0] is kind:
            previous = points[-1][1]
            if kind is SwingKind.HIGH:
                newer_wins = highs[c] >= highs[previous]
            else:
                newer_wins = lows[c] <= lows[previous]
            if newer_wins:
                points[-1] = (kind, c)
        else:
            points.append((kind, c))
    return Expected(
        points=tuple(points[-SWING_MEMORY_MAX_POINTS:]), last_high=last_high, last_low=last_low
    )


# --- ダウ理論のトレンドとフィボナッチ・リトレースメントの人工の列（D36 §3.1 の例。N = 1） ------

#: 1 本の足（高値, 安値, 終値）。
Row = tuple[str, str, str]


def columns(rows: Sequence[Row]) -> tuple[list[Price], list[Price], list[Price]]:
    """足の列を、高値・安値・終値の列に分ける。"""
    return (
        [price(high) for high, _, _ in rows],
        [price(low) for _, low, _ in rows],
        [price(close) for _, _, close in rows],
    )


#: D36 §3.1 の 4 時間足の例（谷 L1 = 100.20、山 H1 = 101.00、谷 L2 = 100.60、山 H2 = 101.50 …）
#: を N = 1 の足で書いた列。足 0〜9 は平らな足（山も谷もできない）。足 k の山・谷は足 k + 1 の
#: 確定で認める。
#:
#: | 足 | 点 | 何が起きるか |
#: |---|---|---|
#: | 10 | 谷 L1 100.20 | |
#: | 12 | 山 H1 101.00 | |
#: | 14 | 谷 L2 100.60 | |
#: | 16 | 山 H2 101.50 | 足 17 で上昇。押し安値 L2 = 100.60 を守る |
#: | 18 | 谷 L3 100.90 | 足 19 も上昇のまま（例の 1） |
#: | 19 | 山 H3 101.30 | 足 20 で山が切り下がり上昇でない。L2 を守ったまま（例の 2） |
#: | 21 | 谷 L4 100.50 | 足 21 の終値 100.55 が L2 を割る（例の 3） |
#: | 24 | 山 H4 101.60 | |
#: | 26 | 谷 L5 100.95 | 足 27 で再び上昇。守る押し安値は L4 = 100.50 に移る（例の 4） |
#: | 28 | 山 H5 101.80 | 足 29 で押し安値は L5 = 100.95 に移る |
DOW_EXAMPLE_ROWS: Final[tuple[Row, ...]] = (
    *((("100.70", "100.50", "100.60"),) * 10),
    ("100.50", "100.20", "100.30"),  # 10 谷 L1
    ("100.80", "100.40", "100.70"),
    ("101.00", "100.70", "100.90"),  # 12 山 H1
    ("100.90", "100.70", "100.75"),
    ("100.80", "100.60", "100.70"),  # 14 谷 L2
    ("101.20", "100.80", "101.10"),
    ("101.50", "101.10", "101.40"),  # 16 山 H2
    ("101.30", "101.00", "101.10"),
    ("101.10", "100.90", "101.00"),  # 18 谷 L3
    ("101.30", "101.05", "101.20"),  # 19 山 H3（切り下がり）
    ("101.00", "100.70", "100.80"),
    ("100.80", "100.50", "100.55"),  # 21 谷 L4。終値が L2 を割る
    ("100.70", "100.52", "100.65"),
    ("101.00", "100.70", "100.90"),
    ("101.60", "101.00", "101.50"),  # 24 山 H4
    ("101.40", "101.10", "101.20"),
    ("101.20", "100.95", "101.10"),  # 26 谷 L5
    ("101.50", "101.10", "101.40"),
    ("101.80", "101.30", "101.70"),  # 28 山 H5
    ("101.60", "101.35", "101.50"),
)

#: D36 §3.1 の帯の例（谷 L = 100.00、山 H = 102.00、押しの最安値 100.90）を N = 1 の足で書いた列。
#:
#: | 足 | 点 | 何が起きるか |
#: |---|---|---|
#: | 10 | 谷 L 100.00 | |
#: | 13 | 山 H 102.00 | 足 14 で波（L, H）。浅い線 101.236、深い線 100.764 |
#: | 15 | 谷 100.90 | 押しの最安値 100.90 |
#: | 17 | 山 102.10 | 足 17 の高値が H を超え、波が伸びている途中（無効） |
#: | 18 | | 足 17 の山が確定し、波は（100.90, 102.10） |
#: | 19 | | 終値 100.85 が起点 100.90 を割る（無効） |
FIB_EXAMPLE_ROWS: Final[tuple[Row, ...]] = (
    *((("101.00", "100.50", "100.80"),) * 10),
    ("100.40", "100.00", "100.20"),  # 10 谷 L
    ("101.00", "100.30", "100.90"),
    ("101.60", "100.90", "101.50"),
    ("102.00", "101.40", "101.60"),  # 13 山 H
    ("101.70", "101.10", "101.20"),
    ("101.40", "100.90", "101.00"),  # 15 谷
    ("101.50", "101.00", "101.30"),
    ("102.10", "101.40", "101.90"),  # 17 山（H を超える）
    ("101.80", "101.50", "101.60"),
    ("101.50", "100.70", "100.85"),  # 19 終値が起点を割る
)
