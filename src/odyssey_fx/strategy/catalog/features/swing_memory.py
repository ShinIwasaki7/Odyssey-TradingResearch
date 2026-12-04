"""山と谷を覚える仕組み（D36 §4.1・§4.2・§4.2.1、ADR-0049）。

スイングの山と谷を使う3部品（スイングハイ・スイングロー `swing_points`、ダウ理論のトレンド
`dow_trend`、フィボナッチ・リトレースメント `fib_retracement`）が共有する計算を1か所に置く。
規則を3部品に写さないためである（D36 §4.0）。各部品はそれぞれ自分の覚えたもの
（`swing_memory@v1` の `SwingMemory`）を持ち、ランタイムが使用箇所ごとに保持する（D05 §6.5）。

**山と谷の見つけ方**（D36 §4.1）: 足 i は、高値が左の N 本のどれよりも高く、右の N 本の
どれ以上でもあれば山（同じ高さが並んだら先の足。D36 の仮置き 1）。谷は安値で逆。右の N 本が
確定した時点（足 i + N の取り込み）で初めて認めるので、窓の外（未来）を読む経路が無い。

**1本の足 j の取り込み**（D36 §4.2）:

1. 覚えている点（並びの点・直近の山と谷・守っている押し安値）の「その足より後」の極値を足 j で
   更新する。
2. 足 j − N を候補として、足 j − 2N..j で山・谷を調べる。山（谷）なら直近の山（谷）を置き換え、
   並びの末尾へ足す。同じ足が山と谷の両方なら並びには足さない（直近の山・谷には使う。仮置き 2）。
   続いた同じ種類は、山なら高い方、谷なら低い方だけを残す（同じ値なら新しい方。仮置き 3）。
3. 並びを末尾6点に切り詰め（仮置き 22）、最後に取り込んだ足を j にする。
4. 呼び手が渡した `after_bar` を当てる（「ダウ理論のトレンド」が守っている押し安値を置き換える
   手順。D36 §4.2 の手順 4。評価の回ごとではなく足ごとに当てる）。

**評価ごとの場合分け**（D36 §4.2 の表、§4.2.1 の E2〜E6）は `advance` が行う。足は区間の
終わりの時刻で見分ける（仮置き 20）。

部品と同じく純粋関数であり、実時計・乱数・I/O・グローバル可変状態を読まない（ADR-0008）。
価格は比べるだけで計算しないので、10進数の文脈は使わない（D36 の仮置き 10）。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price
from odyssey_fx.common.time import UtcTime
from odyssey_fx.strategy.catalog.inputs import (
    ResolvedInputsView,
    ResolvedParameterView,
    price_window,
    window_intervals,
)
from odyssey_fx.strategy.catalog.registry import ParameterConstraint
from odyssey_fx.strategy.declarations.datatypes import PRICE_V1, SWING_MEMORY_V1
from odyssey_fx.strategy.declarations.missing import SkipEvaluation
from odyssey_fx.strategy.declarations.read_spec import BarsWindow, HistoryWindow, ParameterRef
from odyssey_fx.strategy.declarations.specs import (
    BoolValue,
    InputArity,
    InputSpec,
    IntValue,
    NumericBounds,
    ParameterSpec,
    ParameterType,
    PortKind,
    StrValue,
    UnitRef,
)
from odyssey_fx.strategy.declarations.state_spec import (
    LiteralInitialState,
    ResetTrigger,
    StateSpec,
)
from odyssey_fx.strategy.records.payloads import (
    SWING_MEMORY_MAX_POINTS,
    SwingKind,
    SwingMemory,
    SwingPoint,
)

__all__ = [
    "DIRECTIONS",
    "DIRECTION_PARAMETER",
    "DOWN",
    "PARAMETER_CONSTRAINT",
    "STATE_SPEC",
    "STRENGTH_PARAMETER",
    "UP",
    "WINDOW_PARAMETER",
    "AfterBar",
    "SwingBar",
    "advance",
    "find_swing",
    "read_bars",
    "swing_window_input",
    "window_holds_swing_spans",
]


@dataclass(frozen=True, slots=True)
class SwingBar:
    """取り込む足1本（区間の終わりの時刻と、部品が読んだ価格）。

    終値は終値の窓を読む部品（D36 §4.5・§4.6）だけが持ち、読まない部品では空にする。
    """

    end: UtcTime
    high: Price
    low: Price
    close: Price | None = None


#: 足を1本取り込み終えた覚えたものに当てる手順（D36 §4.2 の手順 4）。純粋関数でなければならない。
AfterBar = Callable[[SwingMemory, SwingBar], SwingMemory]

#: 左右の本数 N（D36 の仮置き 8）。
STRENGTH_PARAMETER = ParameterSpec(
    value_type=ParameterType.INT,
    unit=UnitRef.BARS,
    bounds=NumericBounds(minimum=1, maximum=10),
)

#: 窓の本数＝開始時の準備の長さ（D36 の仮置き 8、ADR-0049 第3項）。
WINDOW_PARAMETER = ParameterSpec(
    value_type=ParameterType.INT,
    unit=UnitRef.BARS,
    bounds=NumericBounds(minimum=10, maximum=1000),
)

#: 向き（パラメータ `direction` の値。D36 §4.5・§4.6）。部品は最初から売りの向きにも使える
#: 形にする（D36-5）。`UP` は上昇（谷 → 山の波）、`DOWN` は下降（山 → 谷の波）を見る。
UP = "UP"
DOWN = "DOWN"
DIRECTIONS = (UP, DOWN)

#: 向きのパラメータ（「ダウ理論のトレンド」と「フィボナッチ・リトレースメント」が共有する）。
DIRECTION_PARAMETER = ParameterSpec(
    value_type=ParameterType.STR,
    allowed_values=tuple(StrValue(direction) for direction in DIRECTIONS),
)

#: 覚えたものの宣言（D36 §4.2）。初期値は「準備が済んでいない」の1項目だけで、run の開始で
#: 初期値に戻す（D04 §9.1）。他の項目は内容型の既定値（空）になる（D05 §6.5）。
STATE_SPEC = StateSpec(
    state_type=SWING_MEMORY_V1,
    initial=LiteralInitialState({"ready": BoolValue(False)}),
    reset_on=(ResetTrigger.RUN_START,),
)


def swing_window_input() -> InputSpec:
    """3部品が読む価格の窓（今の足を含む `window_bars` 本。読めないときは見送り）。

    待つ版は作らない（D36 の仮置き 7）。これで評価の順が足の順から外れない（D36 §4.2.1 の E6）。
    """
    return InputSpec(
        data_type=PRICE_V1,
        kind=PortKind.VALUE,
        arity=InputArity(min_count=1, max_count=1),
        read_spec=HistoryWindow(
            window=BarsWindow(ParameterRef("window_bars")),
            max_age=None,
            on_missing=SkipEvaluation(),
            exclude_latest_bars=0,
        ),
    )


def window_holds_swing_spans(parameters: Mapping[str, ResolvedParameterView]) -> bool:
    """`window_bars >= 4 * (2 * strength + 1)` が成り立つか（D36 の仮置き 8）。

    準備の窓の中で山と谷が原理的に並ばない設定を通さない。純粋関数であり、整数でない値が
    来たら例外で終わる（コンパイラは例外も拒否として扱う。D05 §4.1）。
    """
    strength = parameters["strength"].value
    window_bars = parameters["window_bars"].value
    if not isinstance(strength, IntValue) or not isinstance(window_bars, IntValue):
        raise KernelValueError(
            f"window_bars and strength must be integers, got {window_bars!r} and {strength!r}"
        )
    return window_bars.value >= 4 * (2 * strength.value + 1)


#: 3部品の登録が共有するパラメータどうしの関係（D36 の仮置き 8。D05 §4.1 の検査 e）。
PARAMETER_CONSTRAINT = ParameterConstraint(
    reads=("window_bars", "strength"),
    check=window_holds_swing_spans,
    message=("準備の窓の中で山と谷が並ばない（window_bars >= 4 * (2 * strength + 1) が要る）"),
)


def read_bars(
    inputs: ResolvedInputsView, *, window_bars: int, with_closes: bool
) -> tuple[SwingBar, ...]:
    """高値・安値（と終値）の窓を、区間の終わりの時刻つきの足の列（古い順）にする。

    窓が宣言の本数でない、窓どうしの足の区間が食い違う、足の時刻が古い順に並んでいない、の
    どれかなら失敗させる（観測区間の一致はランタイムも守らせる。D05 §6.7）。
    """
    names = ("highs", "lows", "closes") if with_closes else ("highs", "lows")
    windows = {name: price_window(inputs, name) for name in names}
    intervals = {name: window_intervals(inputs, name) for name in names}
    for name in names:
        if len(windows[name]) != window_bars or len(intervals[name]) != window_bars:
            raise KernelValueError(
                f"expected {window_bars} bars in {name!r}, got {len(windows[name])}"
            )
        if intervals[name] != intervals["highs"]:
            raise KernelValueError(f"{name!r} must be read from the same bars as 'highs'")
    ends = tuple(interval.end for interval in intervals["highs"])
    for index in range(1, len(ends)):
        if not ends[index - 1] < ends[index]:
            raise KernelValueError("the history window must be in time order")
    closes = windows["closes"] if with_closes else (None,) * window_bars
    return tuple(
        SwingBar(end=end, high=high, low=low, close=close)
        for end, high, low, close in zip(
            ends, windows["highs"], windows["lows"], closes, strict=True
        )
    )


def find_swing(bars: Sequence[SwingBar], candidate: int, strength: int) -> tuple[bool, bool]:
    """足 `candidate` が山か・谷かを、左右 `strength` 本で調べる（D36 §4.1、仮置き 1）。

    呼び手は `candidate - strength >= 0` と `candidate + strength < len(bars)` を守る。
    """
    if candidate - strength < 0 or candidate + strength >= len(bars):
        raise KernelValueError(
            f"bar {candidate} needs {strength} bars on each side, the window has {len(bars)}"
        )
    bar = bars[candidate]
    left = bars[candidate - strength : candidate]
    right = bars[candidate + 1 : candidate + strength + 1]
    is_high = all(bar.high > item.high for item in left) and all(
        bar.high >= item.high for item in right
    )
    is_low = all(bar.low < item.low for item in left) and all(bar.low <= item.low for item in right)
    return is_high, is_low


def _extend(point: SwingPoint, bar: SwingBar) -> SwingPoint:
    """点の「その足より後」の極値に足1本を足す（D36 §4.2 の手順 1）。

    点の足より後でない足（点の足そのものと、それより前の足）は足さない。普段の取り込みでは
    起きず、作り直しで引き継ぐ点（`_carry`）にだけ効く。
    """
    if not point.bar_end < bar.end:
        return point
    max_close = point.max_close_after
    min_close = point.min_close_after
    if bar.close is not None:
        if max_close is None or min_close is None:
            raise KernelValueError("a swing point without close extremes cannot take a close")
        max_close = max(max_close, bar.close)
        min_close = min(min_close, bar.close)
    elif max_close is not None:
        raise KernelValueError("a swing point with close extremes needs the close of every bar")
    return replace(
        point,
        high_after=max(point.high_after, bar.high),
        low_after=min(point.low_after, bar.low),
        max_close_after=max_close,
        min_close_after=min_close,
    )


def _new_point(kind: SwingKind, bars: Sequence[SwingBar], candidate: int, last: int) -> SwingPoint:
    """候補の足を点にする（D36 §4.2 の手順 2）。

    「その足より後」の極値は、足 candidate + 1..last から作る。
    """
    bar = bars[candidate]
    after = bars[candidate + 1 : last + 1]
    closes = [item.close for item in after if item.close is not None]
    if closes and len(closes) != len(after):  # pragma: no cover - read_bars が揃える
        raise KernelValueError("every bar must carry a close, or none of them")
    return SwingPoint(
        kind=kind,
        price=bar.high if kind is SwingKind.HIGH else bar.low,
        bar_end=bar.end,
        bar_high=bar.high,
        bar_low=bar.low,
        high_after=max(item.high for item in after),
        low_after=min(item.low for item in after),
        max_close_after=max(closes) if closes else None,
        min_close_after=min(closes) if closes else None,
    )


def _append(points: tuple[SwingPoint, ...], point: SwingPoint) -> tuple[SwingPoint, ...]:
    """並びの末尾へ足す。同じ種類が続いたら極端な方だけを残す（D36 の仮置き 3・22）。"""
    if points and points[-1].kind is point.kind:
        last = points[-1]
        newer_wins = (
            point.price >= last.price
            if point.kind is SwingKind.HIGH
            else (point.price <= last.price)
        )
        merged = (*points[:-1], point) if newer_wins else points
    else:
        merged = (*points, point)
    return merged[-SWING_MEMORY_MAX_POINTS:]


def _ingest(
    memory: SwingMemory,
    bars: Sequence[SwingBar],
    index: int,
    strength: int,
    after_bar: AfterBar | None,
) -> SwingMemory:
    """窓の足 `index` を1本取り込む（D36 §4.2 の手順 1〜4）。`index >= 2 * strength`。"""
    bar = bars[index]

    def extend(point: SwingPoint | None) -> SwingPoint | None:
        return None if point is None else _extend(point, bar)

    points = tuple(_extend(point, bar) for point in memory.points)
    last_high = extend(memory.last_high)
    last_low = extend(memory.last_low)
    key_level = extend(memory.key_level)

    candidate = index - strength
    is_high, is_low = find_swing(bars, candidate, strength)
    if is_high:
        last_high = _new_point(SwingKind.HIGH, bars, candidate, index)
    if is_low:
        last_low = _new_point(SwingKind.LOW, bars, candidate, index)
    if is_high and not is_low and last_high is not None:
        points = _append(points, last_high)
    elif is_low and not is_high and last_low is not None:
        points = _append(points, last_low)

    ingested = SwingMemory(
        ready=True,
        last_bar_end=bar.end,
        points=points,
        last_high=last_high,
        last_low=last_low,
        key_level=key_level,
    )
    if after_bar is None:
        return ingested
    result = after_bar(ingested, bar)
    if not isinstance(result, SwingMemory):
        raise KernelValueError(f"after_bar must return a SwingMemory, got {result!r}")
    return result


def _carry(point: SwingPoint | None, bars: Sequence[SwingBar]) -> SwingPoint | None:
    """作り直しで引き継ぐ点の極値に、今の窓のうちその足より後の足を足す（D36 の仮置き 32）。

    途切れの間の読めない足は窓に無いので含まれない。その点の足より前（同じ足を含む）の足は
    「その足より後」ではないので足さない。最後に取り込んだ足までの足は既に含まれており、
    足し直しても極値は変わらない。
    """
    if point is None:
        return None
    for bar in bars:
        point = _extend(point, bar)
    return point


def _ingest_from(
    memory: SwingMemory,
    bars: Sequence[SwingBar],
    start: int,
    strength: int,
    after_bar: AfterBar | None,
) -> SwingMemory:
    for index in range(start, len(bars)):
        memory = _ingest(memory, bars, index, strength, after_bar)
    return memory


def advance(
    memory: SwingMemory,
    bars: Sequence[SwingBar],
    strength: int,
    *,
    after_bar: AfterBar | None = None,
) -> SwingMemory:
    """評価1回ぶんの取り込み（D36 §4.2 の表、§4.2.1 の E2〜E6）。

    - 準備前（E2）: 空の覚えたものから、窓の 2N+1 本目以降を古い順に取り込む（準備）。
    - 窓に最後に取り込んだ足があり、その前に 2N 本以上ある（E3）: それより新しい足を
      取り込む（追いつき）。
    - 窓に最後に取り込んだ足が無いか、その前に 2N 本無い（E4）: 今の窓から作り直す。直近の
      山・谷と守っている押し安値は、新しいものが見つからなければ引き継ぐ（仮置き 21・32）。
    - 窓の最後の足が最後に取り込んだ足（E5）: 何も取り込まない。
    - 窓の最後の足が最後に取り込んだ足より古い（E6）: 失敗させる（`KernelValueError`）。

    `bars` は古い順で、`2 * strength + 1` 本以上なければならない（登録の関係が保証する）。
    """
    if not isinstance(memory, SwingMemory):
        raise KernelValueError(f"the state must be a SwingMemory, got {memory!r}")
    span = 2 * strength
    if strength < 1 or len(bars) <= span:
        raise KernelValueError(
            f"a window of {len(bars)} bars cannot hold a swing of strength {strength}"
        )
    if not memory.ready:
        return _ingest_from(SwingMemory(ready=False), bars, span, strength, after_bar)
    last_end = memory.last_bar_end
    if last_end is None:  # pragma: no cover - SwingMemory が保証する
        raise KernelValueError("a ready SwingMemory must know its last ingested bar")
    newest = bars[-1].end
    if newest < last_end:
        raise KernelValueError(
            f"the window ends at {newest}, before the last ingested bar {last_end};"
            " the memory cannot answer for an older bar"
        )
    if newest == last_end:
        return memory
    position = next((i for i, bar in enumerate(bars) if bar.end == last_end), None)
    if position is not None and position >= span:
        return _ingest_from(memory, bars, position + 1, strength, after_bar)
    rebuilding = SwingMemory(
        ready=False,
        last_high=_carry(memory.last_high, bars[:span]),
        last_low=_carry(memory.last_low, bars[:span]),
        key_level=_carry(memory.key_level, bars[:span]),
    )
    return _ingest_from(rebuilding, bars, span, strength, after_bar)
