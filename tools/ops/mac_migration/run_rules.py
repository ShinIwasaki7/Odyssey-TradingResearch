"""`runs/` の見分け（D70 第5節の 1・2）と、Voyager Research Engine が止まっているかの検査。

写さない run の詳細は、Voyager Research Engine の自動の片づけが消してよい物（D70 第3.1節: 終わった
カードのうち候補でない物の全版）と同じ条件で決める。1 つでも確かめられないことがあれば、run の
詳細を全部写す（写し過ぎは害が無い。写し漏れは、今の Mac を消した後に取り戻せない）。

状態のファイルから読むのは、段・版・止まりの理由・審査の結果の識別子だけで、成績の数値は無い。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from tools.ops.hypothesis_cards.queue import card_path, outcome_path
from tools.ops.research_runner.baseline_state import (
    BASELINE_MOUTH,
    BaselinePhase,
    BaselineStore,
)
from tools.ops.research_runner.ledger_rows import review_proceeded
from tools.ops.research_runner.state import CardPhase, CardState, StateStore

__all__ = [
    "COPIED_RUNS",
    "REBUILT_RUNS",
    "RunDecision",
    "RunIdsReader",
    "engine_problems",
    "is_run_dir",
    "skippable_runs",
]

#: `runs/` の直下で、全部を写すフォルダ（D70 第5節の 1）。`screening_backfill` は D70 の一覧に
#: 無いが、作り直しに計算が要るので足した（本ツールの仮決定）。
COPIED_RUNS: Final = (
    "experiments",
    "reproductions",
    "runner",
    "viewer_store",
    "screening_backfill",
)
#: 作り直せるので写さないフォルダ。
REBUILT_RUNS: Final = ("viewer",)

_RUN_ID: Final = re.compile(r"[0-9a-f]{64}")
_VERSION: Final = re.compile(r"v([1-9][0-9]*)")
#: 採用審査が「進める」でない終わり方（`finished.py` の `_NOT_CANDIDATE` と同じ。テストで照らす）。
_NOT_CANDIDATE: Final = (None, "NOT_ADVANCE", "DEFERRED")

#: 版のディレクトリ → 使った run の識別子。読めなければ例外。
RunIdsReader = Callable[[Path], Collection[str]]


@dataclass(frozen=True, slots=True)
class RunDecision:
    """写さない run の識別子と、決められなかった理由（あれば、全部を写す）。"""

    skip: frozenset[str]
    undecided: str | None = None


def is_run_dir(name: str) -> bool:
    return _RUN_ID.fullmatch(name) is not None


def engine_problems(repo: Path) -> list[str]:
    """写し始めてはいけない理由（D71 第4節の前提・仮決定 20）。空なら写してよい。"""
    problems: list[str] = []
    runner = repo / "runs" / "runner"
    if (runner / "step.lock").exists():
        problems.append("Voyager Research Engine の 1 歩が実行中（runs/runner/step.lock がある）")
    store = StateStore(runner / "state")
    try:
        state = store.load_global()
        if state is None:
            return [*problems, "Voyager Research Engine の全体の状態のファイルが無い"]
        unfinished = [card.card_id for card in store.cards(state) if not _ended(card)]
        running = [
            record.experiment_id
            for record in BaselineStore(runner / "state" / "baselines").all()
            if record.phase == BaselinePhase.B1.name
        ]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return [*problems, f"Voyager Research Engine の状態を読めない（{type(exc).__name__}）"]
    if "HUMAN_PAUSE" not in state.reason_ids():
        problems.append("Voyager Research Engine が、人間の停止（HUMAN_PAUSE）になっていない")
    if unfinished:
        problems.append(f"終わりの段に着いていないカードがある: {'、'.join(unfinished)}")
    if running:
        problems.append(f"作っている途中の比較の基準がある: {'、'.join(running)}")
    return problems


def _ended(card: CardState) -> bool:
    return card.phase == CardPhase.C14.name


def skippable_runs(
    repo: Path, *, done_files: Collection[str], review_ledger: bytes | None, run_ids: RunIdsReader
) -> RunDecision:
    """写さなくてよい run の詳細（消してよいカードの版だけが使う物）。

    `done_files` は `origin/main` の `research/hypotheses/done/` のファイルの名前、
    `review_ledger` は実行用の worktree の審査台帳のバイト列。
    """
    store = StateStore(repo / "runs" / "runner" / "state")
    try:
        state = store.load_global()
        cards = [] if state is None else list(store.cards(state))
        released: dict[tuple[str, int], bool] = {}
        for card in cards:
            free = _removable(card, done_files, review_ledger)
            for version in range(1, card.version + 1):
                key = (card.experiment, version)
                released[key] = released.get(key, True) and free
        found = _version_dirs(repo / "runs" / "experiments")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return RunDecision(frozenset(), f"カードの状態を読めない（{type(exc).__name__}）")
    # 残す版のフォルダが手元に無ければ、その版が使う run を守れない。
    lost = sorted(key for key, free in released.items() if not free and key not in found)
    if lost:
        return RunDecision(
            frozenset(), f"残すカードの版のディレクトリが手元に無い（{len(lost)} 個）"
        )
    dropped: set[str] = set()
    kept: set[str] = set()
    for key, folder in found.items():
        free = released.get(key, False)
        try:
            ids = run_ids(folder)
        except Exception as exc:  # noqa: BLE001  読めない理由によらず、確かめられない
            if free:
                continue  # この版の run は、どこにも数えない（写す側に残る）
            return RunDecision(frozenset(), f"残す版の探索の記録を読めない（{type(exc).__name__}）")
        (dropped if free else kept).update(ids)
    return RunDecision(frozenset(item for item in dropped - kept if is_run_dir(item)))


def _version_dirs(root: Path) -> dict[tuple[str, int], Path]:
    found: dict[tuple[str, int], Path] = {}
    if not root.exists():
        return found
    for experiment in sorted(root.iterdir()):
        if experiment.is_dir():
            for child in sorted(experiment.iterdir()):
                match = _VERSION.fullmatch(child.name)
                if match is not None and child.is_dir():
                    found[(experiment.name, int(match[1]))] = child
    return found


def _removable(card: CardState, done_files: Collection[str], ledger: bytes | None) -> bool:
    """自動の片づけが消してよいカードか（`runner.py` の `_finished_not_candidate` と同じ条件）。"""
    if (
        not _ended(card)
        or card.mouth == BASELINE_MOUTH
        or card.reasons
        or card.pr is not None
        or card.sending is not None
        or card.ending is not None
        or card.review not in _NOT_CANDIDATE
        or not {card_path("done", card.card_id), outcome_path(card.card_id)} <= set(done_files)
    ):
        return False
    if card.review == "NOT_ADVANCE":
        return True
    executions: list[tuple[str, int]] = []
    for info in card.executions.values():
        experiment, execution = info["experiment_id"], info["execution"]
        if not isinstance(experiment, str) or type(execution) is not int:
            return False
        executions.append((experiment, execution))
    return review_proceeded(ledger, executions) is False
