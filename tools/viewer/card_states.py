"""Voyager Research Engine の状態から読む、カードごとの「進行中・待ち・それ以外」の区分
（D43 §5.3）。

戦略と結果の一覧の行の状態（`tools.viewer.research_viewer`）と、5 分ごとの処理の入力の指紋の
5 つ目の部分（`tools.viewer.progress_data`。D43 §5.3 の 3 つ目の点・表 3）が、同じ関数で読む
（区分の決め方を 1 か所にする）。

- **読むもの**: Voyager Research Engine の状態の全体（`global.json`）のカードの並びと、カードごとの
  状態の段の名前と通貨だけ（`StateStore`。読むだけで書かない）。成績を含まない（D41 §8）。
- **区分**: 段が C1〜C13 → `running`（C13 止まっているも進行中。D43 の仮置き 14）、C0 → `waiting`、
  C14 → `other`（終わった。行の状態は版の判定から決める）。カードの状態のファイルが読めない・
  知らない段の名前 → `unreadable`（そのカードはカードの保存先から決める。D43 §5.3 の 2 つ目の点）。
- 全体の状態が無い・読めないときは `None`（一覧はカードの保存先から決め、件数の行に注記を出す）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

from tools.ops.research_runner.state import CardPhase, StateStore

__all__ = [
    "OTHER",
    "RUNNING",
    "UNREADABLE",
    "WAITING",
    "RunnerCard",
    "fingerprint_part",
    "runner_cards",
]

RUNNING: Final = "running"
WAITING: Final = "waiting"
OTHER: Final = "other"
UNREADABLE: Final = "unreadable"


@dataclass(frozen=True, slots=True)
class RunnerCard:
    """Voyager Research Engine の状態の 1 枚のカード（区分と通貨。通貨が分からなければ空）。"""

    kind: str
    symbol: str = ""


def runner_cards(state_dir: Path) -> dict[str, RunnerCard] | None:
    """`state_dir`（`runs/runner/state`）のカードの区分。全体の状態が無い・読めなければ `None`。"""
    store = StateStore(state_dir)
    try:
        state = store.load_global()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if state is None:
        return None
    found: dict[str, RunnerCard] = {}
    for card_id in state.cards:
        try:
            card = store.load_card(card_id)
            phase = card.phase_enum
        except (OSError, ValueError, KeyError, TypeError):
            found[card_id] = RunnerCard(UNREADABLE)
            continue
        if phase is CardPhase.C0:
            kind = WAITING
        elif phase is CardPhase.C14:
            kind = OTHER
        else:
            kind = RUNNING
        found[card_id] = RunnerCard(kind, card.symbol if isinstance(card.symbol, str) else "")
    return found


def fingerprint_part(state_dir: Path) -> list[list[str]] | str:
    """入力の指紋の 5 つ目の部分（カードの識別子と区分の並び。全体が読めなければ
    `"unreadable"`）。"""
    cards = runner_cards(state_dir)
    if cards is None:
        return UNREADABLE
    return [[card_id, card.kind] for card_id, card in sorted(cards.items())]
