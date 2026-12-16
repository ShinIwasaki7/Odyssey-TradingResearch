"""組の取引の診断の成果物の組み立て（D44 §3・§6。実装 PR 1: 土台と、費用の前と後の損益）。

組の連続口座の検証経路が終端した後（局面の成果物の後）、結末記録より前に、組ごとの取引の診断の
成果物を組み立てる（D44 §6.2、仮置き 9。順番は局面 → 取引の診断。D44 §11）。値の計算は
`evaluation.domain.trade_diagnostics` の純粋関数が行い、ここは材料を集めるだけである。

- 対象の取引は、組の各 fold の**選ばれた試行の検証区間の run の完了取引**（仮置き 2。レポートの
  順 9 の「fold」の行と同じ集合: 選ばれた試行が無い fold と、評価が完了していない run は数えない）。
- 取引は判断履歴の表から評価の取引表と同じ組み立てで読み、1 R の材料（建玉の表の実リスクと受付の
  記録の最初のストップロス）を足す（`diagnostic_trade_facts`）。
- **診断の失敗は判定を変えない**（D44 §6.2 の E3。D24 §5.2 と同じ扱い）: 取引が読めない・解釈
  できないときは、成果物に「出せない（理由）」を書く。

診断は判定・選定・戦略に使わない（D44 §5.1）。本モジュールの結果は診断の成果物にだけ入り、判定の
関数（`domain.search`）へは渡らない。
"""

from __future__ import annotations

from collections.abc import Sequence

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.application.evaluate_run import (
    DiagnosticTradeFacts,
    diagnostic_trade_facts,
)
from odyssey_fx.evaluation.application.ports import ResultRepository
from odyssey_fx.evaluation.domain.search import (
    FoldSelection,
    TrialPhase,
    TrialRunRecord,
    TrialUnitKey,
)
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.evaluation.domain.trade_diagnostics import (
    TradeDiagnosticRow,
    TradeDiagnosticsReport,
    build_trade_diagnostics,
    diagnostic_row,
    unavailable_trade_diagnostics,
)
from odyssey_fx.evaluation.domain.variant import Variant

__all__ = ["variant_trade_diagnostics"]


def variant_trade_diagnostics(
    *,
    variant: Variant,
    selections: Sequence[FoldSelection],
    records: Sequence[TrialRunRecord],
    repository: ResultRepository,
) -> TradeDiagnosticsReport:
    """組の取引の診断の成果物を組み立てる（D44 §3.1・§6.1、仮置き 2・8・9）。

    `selections` は組の fold の選定記録、`records` は組の単位の試行記録（選定区間と検証区間）。
    """
    runs: dict[TrialUnitKey, TrialRunRecord] = {}
    for item in records:
        if not isinstance(item, TrialRunRecord) or item.unit.variant is not variant:
            raise KernelValueError(
                f"variant_trade_diagnostics requires the trial records of the {variant.value}"
                " variant"
            )
        runs[item.unit] = item
    folds: list[int] = []
    rows: list[TradeDiagnosticRow] = []
    for selection in sorted(selections, key=lambda item: item.fold_index):
        if selection.selected_trial_index is None:
            continue
        unit = TrialUnitKey(
            variant=variant,
            fold_index=selection.fold_index,
            phase=TrialPhase.VALIDATION,
            trial_index=selection.selected_trial_index,
        )
        record = runs.get(unit)
        if record is None or record.evaluation_status is not EvaluationStatus.COMPLETED:
            continue
        facts = diagnostic_trade_facts(repository, record.run_id)
        if not isinstance(facts, DiagnosticTradeFacts):
            return unavailable_trade_diagnostics(
                variant=variant,
                reason=f"fold {selection.fold_index} の検証区間の run の取引を読めない: {facts}",
            )
        try:
            rows.extend(
                diagnostic_row(
                    fold_index=selection.fold_index,
                    run_id=record.run_id,
                    trade=trade,
                    risk=risk.risk,
                    initial_stop=risk.initial_stop,
                )
                for trade, risk in zip(facts.closed_trades, facts.risks, strict=True)
            )
        except (KernelValueError, ValueError) as exc:
            return unavailable_trade_diagnostics(
                variant=variant,
                reason=(
                    f"fold {selection.fold_index} の検証区間の run の取引を診断の値にできない:"
                    f" {exc}"
                ),
            )
        folds.append(selection.fold_index)
    try:
        return build_trade_diagnostics(variant=variant, folds=folds, trades=rows)
    except KernelValueError as exc:
        return unavailable_trade_diagnostics(
            variant=variant, reason=f"取引の診断の表を組めない: {exc}"
        )
