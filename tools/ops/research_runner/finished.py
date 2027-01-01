"""終わったカードの出力を消してよいかの判定（D70 §3.1、決定 D70-1 = A）の部品。

片づけ（`runner.py` の `_tidy`）と、研究の保存先からの持ち帰り（`tools.ops.bring_home`。D71 §3.3 の
5）が、残す run の詳細を同じ規則で選ぶために、ここに置く。状態と台帳の結果の語彙だけを読み、成績の
数値は読まない。
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Final

from tools.ops.hypothesis_cards.queue import card_path, outcome_path
from tools.ops.research_runner.baseline_state import BASELINE_MOUTH
from tools.ops.research_runner.ledger_rows import review_proceeded
from tools.ops.research_runner.state import CardPhase, CardState

__all__ = ["recorded_in", "settled", "tidy_target"]

#: 採用審査が「進める」でない終わり方の、審査の結果（結果なし・「進めない」・保留。D70 §3.1）。
#: ここに無い値は読めない結果として、片づけの対象にしない（D70 §4.2）。
_NOT_CANDIDATE: Final = (None, "NOT_ADVANCE", "DEFERRED")


def settled(card: CardState) -> bool:
    """未解除の理由が 0 件で、待っている PR・送信待ち・終える途中の印が無いか。"""
    return not card.reasons and card.pr is None and card.sending is None and card.ending is None


def tidy_target(card: CardState, ledger: Callable[[], bytes | None]) -> bool | None:
    """候補でない終わりか（D70-1 = A。`runner.Runner._tidy_target` の説明が正本）。`ledger` は
    審査台帳を読む関数。候補でないと確かめられなければ `None`。"""
    if (
        card.phase != CardPhase.C14.name
        or card.mouth == BASELINE_MOUTH
        or card.review not in _NOT_CANDIDATE
    ):
        return False
    if card.review == "NOT_ADVANCE":
        return True
    proceeded = _proceeded_in_ledger(card, ledger)
    return None if proceeded is None else not proceeded


def _proceeded_in_ledger(card: CardState, ledger: Callable[[], bytes | None]) -> bool | None:
    """審査台帳の、このカードのどれかの版の最新の行が「進める」か。台帳のファイルが無い・
    読めない・読めない行があるときと、カードの状態の実行の記録の形が違って行を探せないときは
    `None`。"""
    executions: list[tuple[str, int]] = []
    try:
        for info in card.executions.values():
            experiment_id, execution = info["experiment_id"], info["execution"]
            if not isinstance(experiment_id, str) or type(execution) is not int:
                return None
            executions.append((experiment_id, execution))
        data = ledger()
    except (OSError, AttributeError, KeyError, TypeError):
        return None
    return review_proceeded(data, executions)


def recorded_in(done_files: Collection[str], card_id: str) -> bool:
    """一巡の記録の 2 つのファイル（`done/<カード>.yaml` と終わり方の記録）が、どちらも `done/` の
    一覧にあるか（D70 §3.1）。"""
    return {card_path("done", card_id), outcome_path(card_id)} <= set(done_files)
