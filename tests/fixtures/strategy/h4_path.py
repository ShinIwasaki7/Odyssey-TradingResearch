"""4 時間足（`4h_ny17`）を入力にした人工の戦略と、その通しの検証の人工の 1 分足（D36 §6）。

D36 の実装 PR 4 の前半（4a）のテストが共通で使う。新しい部品（スイング・ダウ理論・フィボナッチ）
には依らず、既存の部品だけで「4 時間足の判定で新しい買いを止め、持っている買いを 1 時間足の確定で
手仕舞う」形を組む（D36 §8.1 の配線の骨組みを既存の部品で置き換えたもの）。

| 使用箇所 | 部品 | 時間足 | 中身 |
|---|---|---|---|
| `h4_ema` | EMA（v2。4 時間足を 1 本ぶん待つ） | 4 時間足 | 終値の EMA（期間 3・窓 12 本） |
| `h4_up` | 価格の比較（v2） | 4 時間足 | 終値 > `h4_ema`（4 時間足の判定） |
| `no_short` | 固定値の条件 | 15 分足 | 売らない |
| `market_state` | 取引してよい向き | 15 分足 | 買い = `h4_up` |
| `m15_high` | 高値・安値の抽出（最大） | 15 分足 | 直近 4 本の高値の最大（今の足を除く） |
| `entry_trigger` | ブレイクアウト | 15 分足 | 15 分足の終値が `m15_high` を上抜け |
| `entry_order` | 成行注文 | — | 取引機会 |
| `h1_low` | 高値・安値の抽出（最小） | 1 時間足 | 直近 3 本の安値の最小 |
| `initial_stop` | ストップロス | — | 取引機会・`h1_low` |
| `h1_floor` | 高値・安値の抽出（最小） | 1 時間足 | 直近 24 本の安値の最小 |
| `h1_atr` | ATR | 1 時間足 | 周期 2・窓 4 本 |
| `trail_level` | ATR バッファ | 1 時間足 | `h1_floor` − ATR × 1.0 |
| `exit` | トレーリングストップ（条件で手仕舞い） | 1 時間足 | 保有を続ける条件 = `h4_up` |

**人工の 1 分足**（`minute_prices`）: 週の始まり 2026-01-04 22:00Z（NY 17 時）から、4 時間足の
1 本ごとに水準を 0.040 ずつ上げる（足の中の 1 分足はすべて同じ 4 値）。`DROP_BAR`（2026-01-08
02:00Z に始まる 4 時間足）の最初の分から、水準を 1 本前より 0.060 下げ、以後はその水準のまま。

- `h4_up` は `DROP_BAR` の確定（06:00Z）までずっと成り立ち、その確定で成り立たなくなる
  （EMA の期間 3・平滑の係数 0.5。終値が 0.040 ずつ上がる間、EMA は終値より約 0.040 遅れ、
  下げた終値は 1 本前の EMA より下にある）。
- 1 時間足・15 分足は `DROP_BAR` の最初の分から下がった値を持つが、`DROP_BAR` が確定する前の
  1 時間足・15 分足の判断は、前に確定した 4 時間足の判定（成り立つ）を読む（D36 §6 の 4）。
- 損切り（直近 24 本の 1 時間足の安値の最小 − ATR）は下げた水準より十分下にあり、手仕舞いの前に
  損切りに掛からない。

値はすべて人工（実データ・成績ではない。2024-01-01 以降の相場の値でもない）。
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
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
    "DROP",
    "DROP_BAR",
    "H1",
    "H4",
    "M15",
    "RUN",
    "STEP",
    "card_data",
    "definition",
    "four_hour_starts",
    "level_of",
    "minute_prices",
    "strategy_document",
]

H4: Final = "USDJPY/4h_ny17/bid"
H1: Final = "USDJPY/1h/bid"
M15: Final = "USDJPY/15m/bid"

#: カードの識別子（人工。仮説カードキューには置かない）。
CARD_ID: Final = "h-20261204-h4-path-check"

#: 1 分足を作る区間（週の始まりの NY 17 時から次の週の水曜の NY 17 時まで。休場は除かれる）。
DATA: Final = Interval(
    start=UtcTime.parse("2026-01-04T22:00:00Z"), end=UtcTime.parse("2026-01-14T22:00:00Z")
)
#: run の区間。4 時間足の窓 12 本（48 時間）は run の始まりの前の足（01-04 22:00Z から）で満ちる。
RUN: Final = Interval(
    start=UtcTime.parse("2026-01-07T00:00:00Z"), end=UtcTime.parse("2026-01-14T00:00:00Z")
)
#: 水準を下げる 4 時間足の始まり（確定は 06:00Z）。
DROP_BAR: Final = UtcTime.parse("2026-01-08T02:00:00Z")

BASE_LEVEL: Final = Decimal("150.000")
STEP: Final = Decimal("0.040")
DROP: Final = Decimal("0.060")


def _on(name: str, series: str) -> list[dict[str, str]]:
    return [{"name": name, "when": "bar_close", "series": series}]


def _int(value: int) -> dict[str, Any]:
    return {"type": "INT", "value": value}


def _str(value: str) -> dict[str, Any]:
    return {"type": "STR", "value": value}


def _components(*, h4_window: int) -> list[dict[str, Any]]:
    on_opportunity = [{"name": "opp", "when": "input_event", "input_name": "opportunity"}]
    return [
        {
            "instance_id": "h4_ema",
            "component": "ema",
            "component_version": 2,
            "inputs": {"prices": [f"market:{H4}:CLOSE"]},
            "parameters": {"period": _int(3), "window_bars": _int(h4_window)},
            "triggers": _on("h4", H4),
        },
        {
            "instance_id": "h4_up",
            "component": "price_compare",
            "component_version": 2,
            "inputs": {"left": [f"market:{H4}:CLOSE"], "right": ["output:h4_ema.value"]},
            "parameters": {"operator": _str("GT")},
            "triggers": _on("h4", H4),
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
                "long_allowed": ["output:h4_up.condition"],
                "short_allowed": ["output:no_short.condition"],
            },
            "triggers": _on("m15", M15),
        },
        {
            "instance_id": "m15_high",
            "component": "extreme_price",
            "component_version": 1,
            "inputs": {"prices": [f"market:{M15}:HIGH"]},
            "parameters": {"lookback": _int(4), "mode": _str("MAX")},
            "triggers": _on("m15", M15),
        },
        {
            "instance_id": "entry_trigger",
            "component": "breakout_trigger",
            "component_version": 1,
            "inputs": {"price": [f"market:{M15}:CLOSE"], "level": ["output:m15_high.level"]},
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
            "instance_id": "h1_low",
            "component": "extreme_price",
            "component_version": 1,
            "inputs": {"prices": [f"market:{H1}:LOW"]},
            "parameters": {"lookback": _int(3), "mode": _str("MIN")},
            "triggers": _on("h1", H1),
        },
        {
            "instance_id": "initial_stop",
            "component": "level_stop_loss",
            "component_version": 1,
            "inputs": {
                "opportunity": ["output:entry_trigger.opportunity"],
                "level": ["output:h1_low.level"],
            },
            "triggers": copy.deepcopy(on_opportunity),
        },
        {
            "instance_id": "h1_floor",
            "component": "extreme_price",
            "component_version": 1,
            "inputs": {"prices": [f"market:{H1}:LOW"]},
            "parameters": {"lookback": _int(24), "mode": _str("MIN")},
            "triggers": _on("h1", H1),
        },
        {
            "instance_id": "h1_atr",
            "component": "atr",
            "component_version": 1,
            "inputs": {
                "highs": [f"market:{H1}:HIGH"],
                "lows": [f"market:{H1}:LOW"],
                "closes": [f"market:{H1}:CLOSE"],
            },
            "parameters": {"period": _int(2), "window_bars": _int(4)},
            "triggers": _on("h1", H1),
        },
        {
            "instance_id": "trail_level",
            "component": "buffered_level",
            "component_version": 1,
            "inputs": {"level": ["output:h1_floor.level"], "offset": ["output:h1_atr.value"]},
            "parameters": {"multiplier": {"type": "FLOAT", "value": 1.0}, "side": _str("BELOW")},
            "triggers": _on("h1", H1),
        },
        {
            "instance_id": "exit",
            "component": "trailing_stop_with_exit",
            "component_version": 1,
            "inputs": {
                "position": ["runtime:POSITION"],
                "level": ["output:trail_level.level"],
                "hold": ["output:h4_up.condition"],
            },
            "triggers": _on("h1", H1),
        },
    ]


def card_data(*, h4_window: int = 12) -> dict[str, Any]:
    """人工のカード（書式の版 2・人間の口）。`h4_window` は 4 時間足の EMA の窓の本数。"""
    return {
        "schema_version": 2,
        "id": CARD_ID,
        "mouth": "human",
        "created_at": "2026-12-04T03:00:00Z",
        "title": "h4-path-check",
        "symbol": "USDJPY",
        "rule": (
            "USDJPY の四時間足の終値が四時間足の EMA を上回る間だけ、十五分足の終値が直近の高値を"
            "上抜けたら成行で買い、一時間足の安値に損切りを置き、四時間足の終値が EMA を下回ったら"
            "一時間足の確定で成行で手仕舞う規則"
        ),
        "request": (
            "人工の確かめ用の文。4 時間足の終値が 4 時間足の EMA（期間 3）を上回る間だけ、15 分足の"
            "終値が直近 4 本の高値を上抜けたら成行で買う。損切りは 1 時間足の直近 3 本の安値。"
            "4 時間足の終値が EMA を下回ったら 1 時間足の確定で成行で手仕舞う。"
        ),
        "strategy": {
            "entry_policy": {"kind": "IMMEDIATE"},
            "opportunity_validity": {"bindings": []},
            "components": _components(h4_window=h4_window),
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
                {"instance": "h4_ema", "parameter": "period", "values": [3, 4]},
                {"instance": "h1_floor", "parameter": "lookback", "values": [24, 36]},
            ]
        },
        "prediction": "四時間足が上向きの間だけ買い、下向きに変わった確定で手仕舞う",
        "inspiration": "四時間足を戦略の入力に使う通しの確かめ（人工）",
        "evidence_estimate": {"frequency_band": "MEDIUM", "reaches_floor": "LIKELY"},
    }


def strategy_document(data: Mapping[str, Any] | None = None) -> bytes:
    """カードの戦略を戦略の宣言のファイルの形（D04 §13.1）にしたバイト列。"""
    strategy = (data or card_data())["strategy"]
    return dump_document(
        {"schema_version": 1, "strategy_id": "h4_path_check", "version": 1, **strategy}
    )


def definition(document: bytes | None = None) -> StrategyDefinition:
    """戦略の宣言のファイルを本番の読込（`load_strategy_file`）で読んだ戦略。"""
    text = (document if document is not None else strategy_document()).decode("utf-8")
    return load_strategy_file(
        Path("configs/strategies/h4_path_check_v1.yaml"),
        INITIAL_CATALOG,
        market.TIMEFRAME_DEFS,
        text=text,
    )


def four_hour_starts(calendar: TradingCalendar, window: Interval = DATA) -> tuple[UtcTime, ...]:
    """`window` の中にある 4 時間足の始まり（カレンダーが休場を除く）。"""
    return tuple(calendar.expected_bar_starts(market.TF_4H_NY17, window))


def level_of(index: int, starts: tuple[UtcTime, ...]) -> Decimal:
    """`index` 本目（0 始まり）の 4 時間足の水準。"""
    drop = starts.index(DROP_BAR)
    if index < drop:
        return BASE_LEVEL + STEP * index
    return BASE_LEVEL + STEP * (drop - 1) - DROP


def minute_prices(calendar: TradingCalendar) -> dict[UtcTime, tuple[str, str, str, str]]:
    """`DATA` の中のセッションの分ごとの 4 値（足の中は同じ値。4 時間足ごとに水準が変わる）。"""
    starts = four_hour_starts(calendar)
    prices: dict[UtcTime, tuple[str, str, str, str]] = {}
    for index, start in enumerate(starts):
        interval = market.TF_4H_NY17.expected_interval(calendar, start)
        assert interval is not None
        text = f"{level_of(index, starts):.3f}"
        moment = interval.start
        while moment < interval.end:
            prices[moment] = (text, text, text, text)
            moment = moment + timedelta(minutes=1)
    return prices
