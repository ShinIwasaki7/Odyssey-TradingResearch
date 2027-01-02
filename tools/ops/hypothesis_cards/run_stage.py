"""固定済みのカードの段 1 つを実行するコマンドの本体（`run-stage`。D45 §20.6）。

段の戦略を作り直して事前登録の記録と比べる所は `cli` が行い、ここは `odyssey_fx.app.stage_run` に
渡して、終わり方だけを表示する。**成績の値は表示しない**（方針 §6.3 の基準4）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Final

from odyssey_fx.app.composition import ExecutionLocked, TrialLedgerStop
from odyssey_fx.app.config import ConfigError
from odyssey_fx.app.stage_run import StageRequest, run_stage
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.domain.stage_run import CARD_RERUN, StageRefusal, StageRow
from tools.ops.hypothesis_cards.card import CardFormatError, parse_card
from tools.ops.hypothesis_cards.repo import DirView, ToolFailure
from tools.ops.hypothesis_cards.screening import frozen_card, stage_strategy_file
from tools.ops.hypothesis_cards.stages import STAGE_FILE_CARDS, StageResult

__all__ = ["LOCKED", "run_card_stage"]

#: 最初の版のロックを、ほかの処理が持っていて始められなかったときの終了コード（何も書いていない。
#: 待ってから同じコマンドを打てる。D45 §21）。
LOCKED: Final = 3


def _request(repo: Path, card_id: str, stage: StageResult | None) -> StageRequest:
    """実行する段（`stage` が `None` なら、実行し直すカードの行）。"""
    experiment = parse_card(frozen_card(DirView(repo), card_id)).experiment_id
    rerun = card_id in STAGE_FILE_CARDS
    if stage is None:
        if not rerun:
            raise ToolFailure("カードの行を実行し直すのは、固定済みの押し目の戦略だけ（決定 B2-1）")
        return StageRequest(experiment, CARD_RERUN, compare_with_rerun=True)
    if stage.strategy is None:
        raise ToolFailure("作れない段は実行できない")
    return StageRequest(
        experiment_name=experiment,
        row=StageRow(stage.number),
        strategy_text=stage_strategy_file(stage.strategy_id, stage.strategy).decode("utf-8"),
        strategy_digest=stage.digest,
        dropped_axes=stage.dropped_axes,
        compare_with_rerun=rerun,
    )


def run_card_stage(
    repo: Path,
    card_id: str,
    stage: StageResult | None,
    *,
    artifacts_root: Path,
    snapshots_root: Path,
    swap_tables_root: Path | None,
    ledger_switched: bool,
    ledger_root: Path | None = None,
) -> int:
    """段 1 つを実行し、終了コードを返す（0 = 結果がある、1 = 出せない、2 = 入力・ツールの
    誤り、3 = 最初の版のロックをほかの処理が持っている）。"""
    label = "カードの行（実行し直し）" if stage is None else f"段 {stage.number}"
    try:
        outcome = run_stage(
            _request(repo, card_id, stage),
            artifacts_root=artifacts_root,
            snapshots_root=snapshots_root,
            repo_root=repo,
            ledger_switched=ledger_switched,
            ledger_root=ledger_root,
            swap_tables_root=swap_tables_root,
            notify=lambda text: print(text, file=sys.stderr, flush=True),
        )
    except ExecutionLocked as exc:
        print(f"LOCKED: {exc}", file=sys.stderr)
        return LOCKED
    except (
        CardFormatError,
        ConfigError,
        KernelValueError,
        OSError,
        ToolFailure,
        TrialLedgerStop,
        ValueError,
    ) as exc:
        print(f"TOOL_FAILURE: {exc}", file=sys.stderr)
        return 2
    if isinstance(outcome, StageRefusal):
        print(f"{label}: 出せない — {outcome.detail}（{outcome.reason.value}）")
        return 1
    failure = outcome.result.failure
    print(f"{label}: {'結果がある' if failure is None else f'出せない — {failure}'}")
    print(f"  結果のファイル: {outcome.path}（{outcome.path.stat().st_size} バイト）")
    print(f"  試行台帳の実行番号: {outcome.ledger_execution}")
    print(f"  時間: {outcome.elapsed_seconds:.1f} 秒")
    return 0 if failure is None else 1
