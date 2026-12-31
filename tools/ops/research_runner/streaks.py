"""人間が呼ぶコマンド `reset-streaks`: 失敗の連続の数を 0 に戻す（D32 の決定 9、仮置き 13）。

関所 2 の答え「続ける」（失敗の連続の数を 0 に戻す。D25 §4.7）と同じ動きを、止まる前に人間の
操作で行う形。

- 呼ぶのは人間か、人間の go を受けた司令塔だけ。Voyager Research Engine の 1 歩はこのコマンドを
  呼ばず、切り離して起動するコマンドの許可の一覧（`commands.py`）にも入れない（D32 §4.4）。
- 1 歩のロック（`runs/runner/step.lock`）が取れなければ何もせずに終わる（実行中の 1 歩と同時に
  状態を書かない）。取れたら指定の種類（または全部）を 0 にし、`ci` を戻すときは落ちた発想役の
  カードの PR の並びも空にして（仮置き 12）、出来事の記録に `streaks_reset`（種類と前の値）を
  1 行足す。誰が呼んだかは記録しない（区別できない）。
- 成績の数値は扱わない（数と PR の番号だけ）。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType

from tools.ops.research_runner.events import EventLog
from tools.ops.research_runner.lock import StepLock
from tools.ops.research_runner.runner import Paths
from tools.ops.research_runner.state import StateStore

__all__ = ["ResetOutcome", "reset_streaks"]


@dataclass(frozen=True, slots=True)
class ResetOutcome:
    """`ran` は状態を書いたか。`busy` は 1 歩が実行中で何もしなかったか。"""

    ran: bool
    busy: bool = False
    #: 戻す前の値（種類 → 数）。読むだけの写しで持つ（渡した辞書を後で変えても変わらない）。
    previous: Mapping[str, int] = field(default_factory=dict)
    #: 空にした落ちた発想役のカードの PR の番号の並び。
    cleared_prs: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "previous", MappingProxyType(dict(self.previous)))
        object.__setattr__(self, "cleared_prs", tuple(self.cleared_prs))


def reset_streaks(
    paths: Paths,
    kinds: Sequence[str] | None,
    *,
    now: Callable[[], datetime],
    alive: Callable[[int], bool],
) -> ResetOutcome:
    """`kinds` の種類（`None` なら全部）の失敗の連続の数を 0 に戻す。

    状態がまだ無ければ何も書かない（`ran` は偽）。
    """
    lock = StepLock(paths.lock_path, now, alive)
    if not lock.acquire():
        return ResetOutcome(ran=False, busy=True)
    try:
        store = StateStore(paths.state_dir)
        state = store.load_global()
        if state is None:
            return ResetOutcome(ran=False)
        prs = tuple(state.ci_failed_cards_prs)
        targets = tuple(dict.fromkeys(kinds)) if kinds is not None else None
        previous = state.clear_failures(targets)
        cleared = prs if not state.ci_failed_cards_prs else ()
        store.save_global(state)
        EventLog(paths.events_path).add(
            now(),
            "streaks_reset",
            kinds=list(targets) if targets is not None else ["all"],
            previous=previous,
            cleared_prs=list(cleared),
        )
        return ResetOutcome(ran=True, previous=previous, cleared_prs=cleared)
    finally:
        lock.release()
