"""画面に出す戦略の名前・立案者・画面から外す実験の決まりの 1 か所（D43 §4、実装 PR 1）。

人間の決定（2026-12-14。D43 第0.3節の決定 1・7・9）:

- **表示名**: 全画面で `英字の名前（通貨ペア）`（例 `channel_trail_long（GBPJPY）`）。日付と先頭の
  記号を出さない。進行状況の画面・戦略と結果・詳しい説明のページは、どれもこのモジュールの関数で
  名前を作る（「全体としてルールを統一」）。**表示だけ**を変え、カードの識別子・実験の名前・保存先・
  台帳の鍵は変えない（D43 の仮置き 2）。
- **立案者**: 「岩﨑」（カードの口 `human`）・「AI」（口 `ai`）・分からなければ「—」。カードの値
  `mouth` は変えない（D43 の仮置き 8）。
- **動作確認の実験を外す決まり**: 実験設定の `search_plan` が格子の探索（`kind` を持つ対応表）で
  ない実験は、戦略と結果に出さない（D43 の仮置き 7。当てはめは実装 PR 2）。

表示名の作り方（D43 §4.1、仮置き 3〜5）:

1. カードから作った実験・カード: カードの識別子の `title` の部分の `-` を `_` にしたものと、通貨の
   大文字（`experiment_id_of` の逆。ファイルは読まない）。
2. カードより前の実験（`h2_…`・`h6_…`・`h7_…`）: 小さな対応表 `LEGACY_EXPERIMENTS`（3 行）。
3. そのほか: 実験の名前をそのまま名前にし、通貨は呼ぶ側が実験設定の `execution_series` の先頭から
   渡す。立案者は「—」。

あわせて、系列の時間足と入力の参照の言い換え（`timeframe_name`・`describe_ref`）をここに置く
（研究の画面・規則の図・機械の文が共有する。研究の画面が詳しい説明のツールを import しても輪に
ならないように。D43 §5.4.2）。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from tools.ops.hypothesis_cards.card import CARD_ID_PATTERN, MOUTHS, SYMBOLS, experiment_id_of

__all__ = [
    "AI_PLANNER_LABEL",
    "HUMAN_PLANNER_LABEL",
    "LEGACY_EXPERIMENTS",
    "UNKNOWN_PLANNER_LABEL",
    "StrategyName",
    "card_id_of_experiment",
    "card_strategy_name",
    "describe_ref",
    "experiment_strategy_name",
    "is_research_experiment",
    "planner_label",
    "planner_of_card",
    "timeframe_name",
]

#: 立案者の画面の言葉（D43 の決定 9・仮置き 8。人間の言葉「人間は基本的に私しか見ないので」）。
HUMAN_PLANNER_LABEL: Final = "岩﨑"
AI_PLANNER_LABEL: Final = "AI"
UNKNOWN_PLANNER_LABEL: Final = "—"
_PLANNER_LABELS: Final[Mapping[str, str]] = {"human": HUMAN_PLANNER_LABEL, "ai": AI_PLANNER_LABEL}


@dataclass(frozen=True, slots=True)
class _Legacy:
    name: str
    pair: str
    mouth: str


#: カードより前の実験の表示名・通貨・立案者（D43 §4.1、仮置き 4。3 件とも人間が承認した仮説）。
LEGACY_EXPERIMENTS: Final[Mapping[str, _Legacy]] = {
    "h2_daily_uptrend_h1_ema_cross": _Legacy("daily_uptrend_h1_ema_cross", "USDJPY", "human"),
    "h6_h1_breakout_m15_ema_confirm_eurusd": _Legacy(
        "h1_breakout_m15_ema_confirm", "EURUSD", "human"
    ),
    "h7_h1_dual_ema_cross_eurusd": _Legacy("h1_dual_ema_cross", "EURUSD", "human"),
}

#: カードから作った実験の名前（`experiment_id_of` の形）。
_CARD_EXPERIMENT: Final = re.compile(
    r"^c_(?P<mouth>[ha])(?P<date>[0-9]{8})_(?P<title>[a-z0-9_]+)_(?P<symbol>[a-z]{6})$"
)


@dataclass(frozen=True, slots=True)
class StrategyName:
    """画面に出す戦略の名前。`label` が表示名（`英字の名前（通貨ペア）`。通貨が分からなければ
    名前だけ）。`planner` は立案者の画面の言葉。"""

    name: str
    pair: str | None
    planner: str

    @property
    def label(self) -> str:
        return f"{self.name}（{self.pair}）" if self.pair else self.name


def planner_label(mouth: str | None) -> str:
    """カードの口（`human`・`ai`）の画面の言葉。知らない値は「—」。"""
    return _PLANNER_LABELS.get(mouth or "", UNKNOWN_PLANNER_LABEL)


def planner_of_card(card_id: str) -> str:
    """カードの識別子の 1 文字目から立案者の言葉（`h-` → 岩﨑、`a-` → AI。違えば「—」）。"""
    for mouth, letter in MOUTHS.items():
        if card_id.startswith(f"{letter}-"):
            return planner_label(mouth)
    return UNKNOWN_PLANNER_LABEL


def card_strategy_name(card_id: str, symbol: str | None) -> StrategyName:
    """カード（識別子と通貨）の表示名。識別子の形でなければ識別子をそのまま名前にする。"""
    matched = CARD_ID_PATTERN.fullmatch(card_id)
    name = card_id if matched is None else matched["title"].replace("-", "_")
    pair = symbol.upper() if symbol else None
    return StrategyName(name, pair, planner_of_card(card_id))


def card_id_of_experiment(name: str) -> str | None:
    """カードから作った実験の名前なら、そのカードの識別子（`experiment_id_of` の逆）。

    名前を分け、カードの識別子の形と通貨を確かめ、`experiment_id_of` で作り直して同じ名前に
    なるときだけ返す。ファイルは読まない。
    """
    matched = _CARD_EXPERIMENT.fullmatch(name)
    if matched is None:
        return None
    symbol = matched["symbol"].upper()
    card_id = f"{matched['mouth']}-{matched['date']}-{matched['title'].replace('_', '-')}"
    if symbol not in SYMBOLS or CARD_ID_PATTERN.fullmatch(card_id) is None:
        return None
    return card_id if experiment_id_of(card_id, symbol) == name else None


def experiment_strategy_name(experiment_id: str, *, series_pair: str | None = None) -> StrategyName:
    """実験の名前の表示名（D43 §4.1 の表の上から: カード → 対応表 → そのほか）。

    `series_pair` は「そのほか」の実験の通貨（実験設定の `execution_series` の先頭の通貨。呼ぶ側が
    渡す。無ければ通貨なし）。
    """
    card_id = card_id_of_experiment(experiment_id)
    if card_id is not None:
        return card_strategy_name(card_id, experiment_id.rsplit("_", 1)[1])
    legacy = LEGACY_EXPERIMENTS.get(experiment_id)
    if legacy is not None:
        return StrategyName(legacy.name, legacy.pair, planner_label(legacy.mouth))
    return StrategyName(experiment_id, series_pair, UNKNOWN_PLANNER_LABEL)


def is_research_experiment(experiment: Mapping[str, Any]) -> bool:
    """戦略と結果に出す実験か（D43 §4.4、仮置き 7）。

    `search_plan` が格子の探索（`kind` を持つ対応表）なら真。文字列 `"NONE"`（探索しない単一実行）
    や項目の無い書式 v1 の実験（動作確認の実験）は偽。ファイルは消さず、画面に出さないだけ。
    """
    plan = experiment.get("search_plan")
    return isinstance(plan, Mapping) and "kind" in plan


# --- 系列の時間足と入力の参照の言い換え（研究の画面・規則の図・機械の文が共有する） -----------

_FIELD_NAMES: Final[Mapping[str, str]] = {
    "OPEN": "始値",
    "HIGH": "高値",
    "LOW": "安値",
    "CLOSE": "終値",
}

_TIMEFRAME_NAMES: Final[Mapping[str, str]] = {
    "1m": "1 分足",
    "15m": "15 分足",
    "1h": "1 時間足",
    "4h_ny17": "4 時間足",
    "1d_ny17": "日足",
}

_MARKET_REF: Final = re.compile(
    r"^market:(?P<symbol>[A-Z]+)/(?P<tf>[^/]+)/(?P<side>[a-z]+):(?P<field>\w+)$"
)


def timeframe_name(timeframe: str) -> str:
    """系列の時間足の名前（例: `1h` → 1 時間足）。知らない名前はそのまま返す。"""
    return _TIMEFRAME_NAMES.get(timeframe, timeframe)


def describe_ref(ref: str) -> str:
    """入力の参照を読める形にする（例: `market:USDJPY/1h/bid:CLOSE` → 1 時間足の終値）。"""
    market = _MARKET_REF.match(ref)
    if market:
        timeframe = timeframe_name(market["tf"])
        field_name = _FIELD_NAMES.get(market["field"], market["field"])
        return f"{timeframe}の{field_name}（{market['symbol']} {market['side']}）"
    if ref.startswith("output:"):
        instance, _, port = ref[len("output:") :].partition(".")
        return f"部品 {instance} の出力 {port}"
    if ref == "runtime:POSITION":
        return "保有中のポジション"
    return ref
