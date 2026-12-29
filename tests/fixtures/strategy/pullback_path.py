"""押し目買いの戦略（D36 §8.1 の配線）と、その通しの検証の人工の値動き（D36 §6・§7）。

D36 の実装 PR 4 の後半（4b）のテストが共通で使う。戦略は D36 §8.1 の表のとおりに、新しい 5 部品
（スイングハイ・スイングロー、ダウ理論のトレンド、フィボナッチ・リトレースメント、ATR バッファ、
トレーリングストップ（条件で手仕舞い））と既存の部品を配線した買いの 1 枚で、パラメータも §8.1 の
値（4 時間足の窓 180 本など）のままにする。格子は D36-11 の 6 通り（4 時間足の N {3, 2} ×
1 時間足の波の N {3, 2, 5}。先頭の値が宣言の値）。

**人工の値動き**: 1 時間足 1 本を「15 分足 4 本の値の差（単位は 0.001）」で書く。15 分足の中の
1 分足はすべて同じ 4 値（始値 = 高値 = 安値 = 終値）なので、15 分足も 4 値が同じになり、1 時間足・
4 時間足は本番の受入れ（`build_mt5_pending`）が 1 分足から作る（D03 §15.4）。

- 上げの足 `UP` は 15 分足ごとに +0.002、下げの足 `DOWN` は −0.002。どちらも 1 時間足の真の値幅は
  0.008 で、上げと下げだけが続く間は ATR(14) がちょうど 0.008 になる（窓の 56 本がすべて 0.008）。
- 足の向きが変わるのは 1 時間足の区切りだけ（`SMALL_*`・`STOP_SPIKE` などの決まった足を除く）。
  そのため 15 分足・1 時間足・4 時間足の山と谷は、作った折り返しの位置にだけ現れる。
- 準備（`WARMUP_CYCLES` 回の繰り返し）: 上げ 48 本（4 時間足 12 本）・下げ 24 本（同 6 本）の
  繰り返しで、4 時間足の山と谷がどちらも切り上がる（上昇）。押しは波の 50%（帯の中）だが、
  押しの途中に 15 分足の戻り高値が無いので入らない。

**run の中の出来事**（1 時間足の番号は `PATH_A.marks` の名前。値は `level`。H10 などは D36 §3.1 の
記号の使い方にならった名前）:

- 帯の外（10 回目の押し。`break_outside`）: 戻り高値が浅い線より上。合図は出るが入らない。
- 波が無効（10 回目の押しの続き。`break_invalid`）: 波の起点を終値で割った後、古い帯の中の
  戻り高値を上抜ける。入らない。
- 入る（11 回目の押し。`entry_bar`）: 帯の中の戻り高値を上抜けて成行で買う。最初のストップロス
  = 押しの最安値 − ATR。
- 追従（12 回目の押しの谷 `bottom12` の 2 本後）: 1 時間足の谷 − ATR まで損切りを引き上げる。
- 山が切り下がる（13 回目の山。`top13`）: 4 時間足は上昇でなくなるが、手仕舞わない（D36-13）。
- 押し安値割れ（13 回目の押しの最後。`break_key`。4 時間足の区切り）: 4 時間足の終値が守って
  いる押し安値を割り、成行で手仕舞う。
- 上昇でない（手仕舞いの後。`break_not_up`）: 帯の中の戻り高値を上抜けるが、4 時間足が上昇で
  ないので入らない。

`PATH_B` は `PATH_A` と 13 回目の押しまで同じで、押しの最後の足の 15 分足 1 本だけが損切りの
水準まで下がる（`stop_spike`）。4 時間足の終値は押し安値を割らないので、損切りで手仕舞う。

値はすべて人工（実データ・成績ではない。2024-01-01 以降の相場の値でもない）。
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from odyssey_fx.app.config.strategy_file import load_strategy_file
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from tests.fixtures.synthetic import market
from tools.ops.hypothesis_cards.emit import dump_document

__all__ = [
    "BASE_LEVEL",
    "CARD_ID",
    "DATA",
    "DOWN",
    "H1",
    "H4",
    "M15",
    "PATH_A",
    "PATH_B",
    "PATH_EDGE",
    "PATH_GAP",
    "POINT",
    "RUN",
    "RUN_B",
    "SMALL_WINDOWS",
    "UP",
    "WARMUP_CYCLES",
    "PricePath",
    "card_data",
    "data_for",
    "definition",
    "gap_minutes",
    "hour_end",
    "hour_starts",
    "minute_prices",
    "strategy_document",
]

H4: Final = "USDJPY/4h_ny17/bid"
H1: Final = "USDJPY/1h/bid"
M15: Final = "USDJPY/15m/bid"

#: カードの識別子（人工。仮説カードキューには置かない）。
CARD_ID: Final = "h-20261204-pullback-check"

#: 価格の 1 単位（値の差はこの何倍かで書く）。
POINT: Final = Decimal("0.001")

#: 最初の 1 時間足の始値の 1 つ前の終値。
BASE_LEVEL: Final = Decimal("150.000")

#: 1 時間足 1 本 = 15 分足 4 本の値の差（`POINT` の何倍か）。
Hour = tuple[int, int, int, int]

UP: Final[Hour] = (2, 2, 2, 2)
DOWN: Final[Hour] = (-2, -2, -2, -2)
#: 押しの最後の小さな下げ（真の値幅 0.004）。12 回目の押しの谷を 11 回目の谷の 0.004 上にする。
SMALL_DOWN: Final[Hour] = (-1, -1, -1, -1)
#: 谷の後の小さな上げ（真の値幅 0.004）。追従の水準を作るときの ATR を小さくする。
SMALL_UP: Final[Hour] = (1, 1, 1, 1)
#: 4 時間足の終値で押し安値を割る最後の足（真の値幅 0.014）。
BREAK_DOWN: Final[Hour] = (-3, -4, -3, -4)
#: 15 分足 1 本だけが損切りの水準まで下がり、戻る足（`PATH_B`）。
STOP_SPIKE: Final[Hour] = (-4, -12, 6, 6)

#: 帯の中に戻り高値を作る 4 本（上げ・下げ・上げ・上げ）。1 本目の終わりが 15 分足の戻り高値、
#: 4 本目の最初の 15 分足が戻り高値を上抜ける（D36 §3.1 のきっかけ）。
BOUNCE: Final[tuple[Hour, ...]] = (UP, DOWN, UP, UP)

#: 準備の繰り返しの回数（4 時間足 180 本 = D36-12 の窓の本数）。
WARMUP_CYCLES: Final = 10


@dataclass
class PricePath:
    """1 時間足の並び（15 分足 4 本の値の差）と、出来事の 1 時間足の番号。"""

    hours: list[Hour] = field(default_factory=list)
    marks: dict[str, int] = field(default_factory=dict)

    def add(self, hour: Hour, count: int = 1) -> PricePath:
        self.hours.extend([hour] * count)
        return self

    def bounce(self, name: str) -> PricePath:
        """`BOUNCE` を足し、戻り高値の足を `<name>_high`、上抜ける足を `<name>` と名付ける。"""
        self.hours.append(BOUNCE[0])
        self.mark(f"{name}_high")
        self.hours.extend(BOUNCE[1:])
        self.mark(name)
        return self

    def mark(self, name: str) -> PricePath:
        """直前に足した 1 時間足の番号に名前を付ける。"""
        self.marks[name] = len(self.hours) - 1
        return self

    def quarter(self, index: int, position: int) -> int:
        """1 時間足 `index` の `position` 番目（0〜3）の 15 分足の値（基準からの差）。

        値は `BASE_LEVEL` + `POINT` × この数。
        """
        return sum(sum(hour) for hour in self.hours[:index]) + sum(
            self.hours[index][: position + 1]
        )

    def close(self, index: int) -> int:
        """1 時間足 `index` の終値（基準からの差）。"""
        return self.quarter(index, 3)

    def level(self, name_or_index: str | int, position: int = 3) -> Decimal:
        """名前（または番号）の 1 時間足の `position` 番目の 15 分足の価格。"""
        index = self.marks[name_or_index] if isinstance(name_or_index, str) else name_or_index
        return BASE_LEVEL + POINT * self.quarter(index, position)

    def values(self) -> list[Decimal]:
        """15 分足の値を古い順に（1 時間足ごとに 4 本）。"""
        found: list[Decimal] = []
        level = BASE_LEVEL
        for hour in self.hours:
            for delta in hour:
                level += POINT * delta
                found.append(level)
        return found


def _common_prefix() -> PricePath:
    """準備の 10 回と、10〜12 回目（`PATH_A` と `PATH_B` で同じ部分）。"""
    path = PricePath()
    for _ in range(WARMUP_CYCLES):
        path.add(UP, 48).mark("top").add(DOWN, 24).mark("bottom")
    # 10 回目: 帯の外の戻り高値（押しが浅い）と、波が無効な間の戻り高値。
    path.add(UP, 48).mark("top10")
    path.add(DOWN, 12).mark("dip_outside").bounce("break_outside")
    path.add(DOWN, 12).mark("dip_invalid").bounce("break_invalid")
    path.add(DOWN, 5).mark("bottom10")
    # 11 回目: 押しの 50% の谷。12 回目の最初の 4 本で帯の中の戻り高値を上抜けて入る。
    path.add(UP, 48).mark("top11")
    path.add(DOWN, 24).mark("bottom11")
    path.bounce("entry_bar")
    # 12 回目: 山を切り上げ、11 回目の谷の 0.004 上に谷を作る（4 時間足の上昇のまま）。
    path.add(UP, 24).mark("top12")
    path.add(DOWN, 25).add(SMALL_DOWN).mark("bottom12")
    # 13 回目: 12 回目の山より低い山（山が切り下がる）。
    path.add(SMALL_UP, 2).add(UP, 23).mark("top13")
    path.add(DOWN, 23).mark("before_break")
    return path


def _path_a() -> PricePath:
    path = _common_prefix()
    # 4 時間足の区切りで、11 回目の谷（守っている押し安値）を終値で割る。
    path.add(BREAK_DOWN).mark("break_key")
    # 手仕舞いの後: 割った足を谷として山・押しを作り、帯の中の戻り高値を上抜ける（4 時間足は
    # 山が切り下がったままなので上昇でない）。手仕舞いの約定の足は損切りの水準より上で始まる。
    path.add(UP, 12).mark("top_after")
    path.add(DOWN, 7).bounce("break_not_up")
    path.add(UP, 5)
    return path


def _path_b() -> PricePath:
    path = _common_prefix()
    # 15 分足 1 本だけが損切りの水準まで下がる（4 時間足の終値は押し安値を割らない）。
    path.add(STOP_SPIKE).mark("stop_spike")
    path.add(UP, 28)
    return path


def _path_gap() -> PricePath:
    """欠けた足の後の作り直しの値動き（窓を小さくした宣言 `SMALL_WINDOWS` で使う）。

    上昇の 4 回の後、上げの途中の 4 時間足 1 本（1 時間足 296〜299）を記録の無い足にし
    （`gap_minutes`）、そのまま上げ続ける。4 時間足の窓 28 本が欠けた足を出た後の最初の確定
    （1 時間足 411）の窓には山も谷も無い。その後に谷・山・谷を作り、上昇を作り直す。
    """
    path = PricePath()
    for _ in range(4):
        path.add(UP, 48).mark("top").add(DOWN, 24).mark("bottom")
    path.add(UP, 8).add(UP, 4).mark("gap")
    path.add(UP, 128).mark("top_rise")
    path.add(DOWN, 24).mark("bottom_1").add(UP, 48).mark("top_2")
    path.add(DOWN, 24).mark("bottom_2").add(UP, 24)
    return path


PATH_A: Final = _path_a()
PATH_B: Final = _path_b()
PATH_GAP: Final = _path_gap()


def _path_edge() -> PricePath:
    """波の起点の谷が窓の古い側にあり、その後に谷が無い値動き（D36 §7 の 13、仮置き 15・28）。

    1 時間足 0〜3 で下げて 3 の終わりを谷にし（左に 3 本ある最も古い位置）、200 本上げて山を作り、
    押しに入る。1 時間足の窓 240 本（波・追従とも）が最初に満ちる足 239 では、谷は窓の 4 本目に
    あり、その後に谷は無い。
    """
    path = PricePath()
    path.add(DOWN, 4).mark("origin").add(UP, 200).mark("top").add(DOWN, 46)
    return path


PATH_EDGE: Final = _path_edge()

#: `PATH_GAP` のテストで使う小さな窓（どれも登録の関係 `window_bars >= 4 * (2 * strength + 1)`
#: の下限。ATR は `window_bars >= 2 * period` の下限）。欠けた足が窓から早く出るようにする。
SMALL_WINDOWS: Final[Mapping[str, int]] = {
    "h4_trend": 28,
    "h1_wave": 28,
    "h1_atr": 28,
    "m15_swing": 20,
    "h1_swing": 20,
}

#: 1 時間足の番号を時刻に直す区間（週の始まりの NY 17 時から。夏時間の切替より前）。
_HOURS: Final = Interval(
    start=UtcTime.parse("2025-12-07T22:00:00Z"), end=UtcTime.parse("2026-03-01T00:00:00Z")
)


def hour_starts(calendar: TradingCalendar) -> tuple[UtcTime, ...]:
    """1 時間足の番号 0 から順の始まりの時刻（カレンダーが休場を除く）。"""
    return tuple(calendar.expected_bar_starts(market.TF_1H, _HOURS))


def _data_interval() -> Interval:
    starts = hour_starts(market.calendar())
    return Interval(start=_HOURS.start, end=starts[len(PATH_A.hours) - 1] + timedelta(hours=1))


#: 1 分足を作る区間（`PATH_A`・`PATH_B` の 1,008 本ちょうど）。
DATA: Final = _data_interval()


def data_for(path: PricePath) -> Interval:
    """`path` の 1 時間足ちょうどの区間。"""
    starts = hour_starts(market.calendar())
    return Interval(start=_HOURS.start, end=starts[len(path.hours) - 1] + timedelta(hours=1))


def gap_minutes() -> Interval:
    """`PATH_GAP` の記録の無い 4 時間足（1 時間足 296〜299）。"""
    starts = hour_starts(market.calendar())
    index = PATH_GAP.marks["gap"]
    return Interval(start=starts[index - 3], end=starts[index] + timedelta(hours=1))


def hour_end(calendar: TradingCalendar, index: int) -> UtcTime:
    """1 時間足 `index` の終わり（その足の確定の判断時点）。"""
    return hour_starts(calendar)[index] + timedelta(hours=1)


def _run_interval() -> Interval:
    starts = hour_starts(market.calendar())
    # 4 時間足 180 本目（1 時間足 716〜719）から。4 時間足の窓は run の前の足で満ちる。
    return Interval(start=starts[716], end=starts[len(PATH_A.hours) - 2])


#: run の区間。最初の 4 時間足の確定（準備の窓 180 本がちょうど満ちる）から
#: `PATH_A` の終わりの前まで。
RUN: Final = _run_interval()


def _late_run_interval() -> Interval:
    starts = hour_starts(market.calendar())
    # 11 回目の押しの途中（1 時間足 860）から。`RUN` より 4 時間足 36 本遅く始まる。
    return Interval(start=starts[860], end=starts[985])


#: `PATH_B` の run の区間（`RUN` より遅く始める。開始位置の違う run の比べる相手を兼ねる）。
RUN_B: Final = _late_run_interval()


def minute_prices(
    calendar: TradingCalendar, path: PricePath = PATH_A
) -> dict[UtcTime, tuple[str, str, str, str]]:
    """`path` の 15 分足の値を、その 15 分の 1 分足すべての 4 値にする。"""
    starts = hour_starts(calendar)
    values = path.values()
    if len(values) > 4 * len(starts):  # pragma: no cover - 区間の取り違え
        raise ValueError("the path is longer than the data interval")
    prices: dict[UtcTime, tuple[str, str, str, str]] = {}
    for index, value in enumerate(values):
        text = f"{value:.3f}"
        quarter = starts[index // 4] + timedelta(minutes=15 * (index % 4))
        for minute in range(15):
            prices[quarter + timedelta(minutes=minute)] = (text, text, text, text)
    return prices


# --- 戦略（D36 §8.1） ------------------------------------------------------------------


def _on(name: str, series: str) -> list[dict[str, str]]:
    return [{"name": name, "when": "bar_close", "series": series}]


def _int(value: int) -> dict[str, Any]:
    return {"type": "INT", "value": value}


def _str(value: str) -> dict[str, Any]:
    return {"type": "STR", "value": value}


def _float(value: float) -> dict[str, Any]:
    return {"type": "FLOAT", "value": value}


def _bars(series: str) -> dict[str, list[str]]:
    return {
        "highs": [f"market:{series}:HIGH"],
        "lows": [f"market:{series}:LOW"],
        "closes": [f"market:{series}:CLOSE"],
    }


#: 窓の本数（D36 §8.1・仮置き 15・D36-12）。開始位置のテストはこれを小さくした宣言も使う。
WINDOWS: Final[Mapping[str, int]] = {
    "h4_trend": 180,
    "h1_wave": 240,
    "h1_atr": 56,
    "m15_swing": 96,
    "h1_swing": 240,
}


def _components(windows: Mapping[str, int]) -> list[dict[str, Any]]:
    on_opportunity = [{"name": "opp", "when": "input_event", "input_name": "opportunity"}]
    highs_lows = {name: values for name, values in _bars(M15).items() if name in ("highs", "lows")}
    return [
        {
            "instance_id": "h4_trend",
            "component": "dow_trend",
            "component_version": 1,
            "inputs": _bars(H4),
            "parameters": {
                "strength": _int(3),
                "window_bars": _int(windows["h4_trend"]),
                "direction": _str("UP"),
            },
            "triggers": _on("h4", H4),
        },
        {
            "instance_id": "h1_wave",
            "component": "fib_retracement",
            "component_version": 1,
            "inputs": _bars(H1),
            "parameters": {
                "strength": _int(3),
                "window_bars": _int(windows["h1_wave"]),
                "direction": _str("UP"),
                "shallow_ratio": _float(0.382),
                "deep_ratio": _float(0.618),
            },
            "triggers": _on("h1", H1),
        },
        {
            "instance_id": "h1_atr",
            "component": "atr",
            "component_version": 1,
            "inputs": _bars(H1),
            "parameters": {"period": _int(14), "window_bars": _int(windows["h1_atr"])},
            "triggers": _on("h1", H1),
        },
        {
            "instance_id": "initial_stop_level",
            "component": "buffered_level",
            "component_version": 1,
            "inputs": {
                "level": ["output:h1_wave.pullback_extreme"],
                "offset": ["output:h1_atr.value"],
            },
            "parameters": {"multiplier": _float(1.0), "side": _str("BELOW")},
            "triggers": _on("h1", H1),
        },
        {
            "instance_id": "m15_swing",
            "component": "swing_points",
            "component_version": 1,
            "inputs": highs_lows,
            "parameters": {"strength": _int(2), "window_bars": _int(windows["m15_swing"])},
            "triggers": _on("m15", M15),
        },
        {
            "instance_id": "band_upper",
            "component": "price_compare",
            "component_version": 1,
            "inputs": {
                "left": ["output:m15_swing.last_high"],
                "right": ["output:h1_wave.shallow_level"],
            },
            "parameters": {"operator": _str("LE")},
            "triggers": _on("m15", M15),
        },
        {
            "instance_id": "band_lower",
            "component": "price_compare",
            "component_version": 1,
            "inputs": {
                "left": ["output:m15_swing.last_high"],
                "right": ["output:h1_wave.deep_level"],
            },
            "parameters": {"operator": _str("GE")},
            "triggers": _on("m15", M15),
        },
        {
            "instance_id": "long_ok",
            "component": "all_conditions",
            "component_version": 1,
            "inputs": {
                "conditions": [
                    "output:h4_trend.condition",
                    "output:h1_wave.valid",
                    "output:band_upper.condition",
                    "output:band_lower.condition",
                ]
            },
            "triggers": _on("m15", M15),
        },
        {
            "instance_id": "no_short",
            "component": "constant_condition",
            "component_version": 1,
            "parameters": {"value": {"type": "BOOL", "value": False}},
            "triggers": _on("m15", M15),
        },
        {
            "instance_id": "market_state",
            "component": "permission_from_condition",
            "component_version": 1,
            "inputs": {
                "long_allowed": ["output:long_ok.condition"],
                "short_allowed": ["output:no_short.condition"],
            },
            "triggers": _on("m15", M15),
        },
        {
            "instance_id": "entry_trigger",
            "component": "breakout_trigger",
            "component_version": 1,
            "inputs": {
                "price": [f"market:{M15}:CLOSE"],
                "level": ["output:m15_swing.last_high"],
            },
            "parameters": {"direction": _str("LONG")},
            "triggers": _on("m15", M15),
        },
        {
            "instance_id": "entry_order",
            "component": "market_order_intent",
            "component_version": 1,
            "inputs": {"opportunity": ["output:entry_trigger.opportunity"]},
            "triggers": copy.deepcopy(on_opportunity),
        },
        {
            "instance_id": "initial_stop",
            "component": "level_stop_loss",
            "component_version": 1,
            "inputs": {
                "opportunity": ["output:entry_trigger.opportunity"],
                "level": ["output:initial_stop_level.level"],
            },
            "triggers": copy.deepcopy(on_opportunity),
        },
        {
            "instance_id": "h1_swing",
            "component": "swing_points",
            "component_version": 1,
            "inputs": {name: values for name, values in _bars(H1).items() if name != "closes"},
            "parameters": {"strength": _int(2), "window_bars": _int(windows["h1_swing"])},
            "triggers": _on("h1", H1),
        },
        {
            "instance_id": "trail_level",
            "component": "buffered_level",
            "component_version": 1,
            "inputs": {"level": ["output:h1_swing.last_low"], "offset": ["output:h1_atr.value"]},
            "parameters": {"multiplier": _float(1.0), "side": _str("BELOW")},
            "triggers": _on("h1", H1),
        },
        {
            "instance_id": "exit",
            "component": "trailing_stop_with_exit",
            "component_version": 1,
            "inputs": {
                "position": ["runtime:POSITION"],
                "level": ["output:trail_level.level"],
                "hold": ["output:h4_trend.key_level_intact"],
            },
            "triggers": _on("h1", H1),
        },
    ]


#: D36 §8.2 の人間の文の下書き（人工の検証用のカードの `request` に写す。
#: 人間の口のカードではない）。
REQUEST: Final = (
    "4 時間足でダウ理論の上昇（直近の 2 つの山と 2 つの谷がどちらも切り上がり、押し安値を終値で"
    "割っていない）のときだけ買う。1 時間足の直近の上昇の波（谷から山）を 38.2% と 61.8% で戻した"
    "帯の中に、15 分足の直近の戻り高値があり、15 分足の終値がその戻り高値を上抜けたら、成行で買う。"
    "波の起点を終値で割ったら、その波では買わない。最初のストップロスは、1 時間足の波の山の後の"
    "最安値から、1 時間足の ATR(14) の 1.0 倍だけ下に置く。利確は置かず、1 時間足の谷が切り上がる"
    "たびに、ストップロスをその谷から 1 時間足の ATR(14) の 1.0 倍だけ下まで引き上げる。4 時間足が"
    "上昇でなくなったら新しくは買わないが、持っている買いは、4 時間足の終値が押し安値を下回った"
    "ときだけ成行で決済する（山が切り下がっただけでは持ち続ける。守る押し安値は、4 時間足が最後に"
    "上昇だったときの押し安値）。山と谷は左右の本数で決め（4 時間足は 3 本、1 時間足の波は 3 本、"
    "1 時間足の追従は 2 本、15 分足は 2 本）、確定する前の山と谷は使わない。山と谷は足をまたいで"
    "覚えておき、run の始めに過去の足（4 時間足は 180 本、1 時間足の波は 240 本、1 時間足の追従は"
    " 240 本、15 分足は 96 本）から作り直す。USDJPY で、買いだけ。"
)


def card_data(*, windows: Mapping[str, int] = WINDOWS) -> dict[str, Any]:
    """人工のカード（書式の版 2・人間の口）。仮説カードキューには置かない。"""
    return {
        "schema_version": 2,
        "id": CARD_ID,
        "mouth": "human",
        "created_at": "2026-12-04T09:00:00Z",
        "title": "pullback-check",
        "symbol": "USDJPY",
        "rule": (
            "USDJPY で、四時間足のダウ理論のトレンドが上昇の間だけ、一時間足の直近の上昇の波を"
            "フィボナッチの比率で戻した帯の中に十五分足の直近の戻り高値があり、十五分足の終値が"
            "それを上抜けたら成行で買う。最初のストップロスは一時間足の押しの最安値から一時間足の"
            "ATR の分だけ下に置き、一時間足の谷から ATR の分だけ下まで引き上げ、四時間足の終値が"
            "守っている押し安値を割ったら一時間足の確定で成行で手仕舞う規則"
        ),
        "request": REQUEST,
        "strategy": {
            "entry_policy": {"kind": "IMMEDIATE"},
            "opportunity_validity": {"bindings": []},
            "components": _components(windows),
            "roles": {
                "market_state": "market_state.permission",
                "trigger": "entry_trigger.opportunity",
                "order": "entry_order.intent",
                "protection": "initial_stop.protection",
                "exit": "exit.action",
            },
            "opportunity_concurrency": {
                "max_active": 1,
                "on_new_trigger": "KEEP_EXISTING",
                "on_order_accepted": "KEEP_OTHERS",
            },
        },
        "grid": {
            "axes": [
                {"instance": "h4_trend", "parameter": "strength", "values": [3, 2]},
                {"instance": "h1_wave", "parameter": "strength", "values": [3, 2, 5]},
            ]
        },
        "prediction": "四時間足の上昇の向きに沿って押しの帯から入り、押し安値を割るまで持つ",
        "inspiration": "押し目買いの戦略の通しの確かめ（人工）",
        "evidence_estimate": {"frequency_band": "LOW", "reaches_floor": "UNSURE"},
    }


def strategy_document(data: Mapping[str, Any] | None = None) -> bytes:
    """カードの戦略を戦略の宣言のファイルの形（D04 §13.1）にしたバイト列。"""
    strategy = (data or card_data())["strategy"]
    return dump_document(
        {"schema_version": 1, "strategy_id": "pullback_check", "version": 1, **strategy}
    )


def definition(
    document: bytes | None = None, *, windows: Mapping[str, int] | None = None
) -> StrategyDefinition:
    """戦略の宣言のファイルを本番の読込（`load_strategy_file`）で読んだ戦略。"""
    if document is None:
        document = strategy_document(card_data(windows=windows or WINDOWS))
    return load_strategy_file(
        Path("configs/strategies/pullback_check_v1.yaml"),
        INITIAL_CATALOG,
        market.TIMEFRAME_DEFS,
        text=document.decode("utf-8"),
    )
