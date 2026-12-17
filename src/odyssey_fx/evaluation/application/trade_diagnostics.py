"""組の取引の診断の成果物の組み立て（D44 §3・§6。実装 PR 1・2）。

組の連続口座の検証経路が終端した後（局面の成果物の後）、結末記録より前に、組ごとの取引の診断の
成果物を組み立てる（D44 §6.2、仮置き 9。順番は局面 → 取引の診断。D44 §11）。値の計算は
`evaluation.domain.trade_diagnostics` と `evaluation.domain.trade_excursions` の純粋関数が行い、
ここは材料を集めるだけである。

- 対象の取引は、組の各 fold の**選ばれた試行の検証区間の run の完了取引**（仮置き 2。レポートの
  順 9 の「fold」の行と同じ集合: 選ばれた試行が無い fold と、評価が完了していない run は数えない）。
- 取引は判断履歴の表から評価の取引表と同じ組み立てで読み、1 R の材料（建玉の表の実リスクと受付の
  記録の最初のストップロス）と約定の時刻を足す（`diagnostic_trade_facts`）。
- 最大含み益・最大含み損・入場の後の値動き（項目 2・3・4。実装 PR 2）は、取引ごとに 1 分足の
  読み出しのポート（`MinuteBarSource`）で、その取引の run の区間の中の読む区間だけを読んで測る
  （D44 §6.2・§13、決定 D44-1）。
- **診断の失敗は判定を変えない**（D44 §6.2 の E3・E4。D24 §5.2 と同じ扱い）: 取引が読めない・解釈
  できないときは成果物全体に、1 分足が読めない・値動きが解釈できないときは項目 2・3・4 に「出せない
  （理由）」を書く。**読みの制限の外への要求**（run の区間の外・研究期間の外・封印の partition）は
  捕まえず、構造エラーのまま止める（D44 §6.2 の E5・§6.4）。

診断は判定・選定・戦略に使わない（D44 §5.1）。本モジュールの結果は診断の成果物にだけ入り、判定の
関数（`domain.search`）へは渡らない。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.evaluation.application.evaluate_run import (
    DiagnosticTradeFacts,
    diagnostic_trade_facts,
)
from odyssey_fx.evaluation.application.ports import (
    MinuteBars,
    MinuteBarSource,
    ResultRepository,
)
from odyssey_fx.evaluation.domain.metrics import TradeRecord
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
from odyssey_fx.evaluation.domain.trade_excursions import (
    ExcursionDiagnostics,
    FillTiming,
    TradeExcursionRow,
    available_excursions,
    minute_read_window,
    trade_excursion,
    unavailable_excursions,
)
from odyssey_fx.evaluation.domain.variant import Variant

__all__ = ["variant_trade_diagnostics"]


@dataclass(frozen=True, slots=True)
class _FoldTrades:
    """1 つの fold の検証区間の run の取引（項目 1 の値と、項目 2・3・4 の材料）。"""

    fold_index: int
    run_id: RunId
    facts: DiagnosticTradeFacts
    rows: tuple[TradeDiagnosticRow, ...]


def variant_trade_diagnostics(
    *,
    variant: Variant,
    selections: Sequence[FoldSelection],
    records: Sequence[TrialRunRecord],
    repository: ResultRepository,
    minute_bars: MinuteBarSource | None = None,
) -> TradeDiagnosticsReport:
    """組の取引の診断の成果物を組み立てる（D44 §3.1・§6.1、仮置き 2・8・9）。

    `selections` は組の fold の選定記録、`records` は組の単位の試行記録（選定区間と検証区間）。
    `minute_bars` は 1 分足の読み出し（結線されていなければ項目 2・3・4 は「出せない（理由）」）。
    """
    runs: dict[TrialUnitKey, TrialRunRecord] = {}
    for item in records:
        if not isinstance(item, TrialRunRecord) or item.unit.variant is not variant:
            raise KernelValueError(
                f"variant_trade_diagnostics requires the trial records of the {variant.value}"
                " variant"
            )
        runs[item.unit] = item
    folds: list[_FoldTrades] = []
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
            rows = tuple(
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
        folds.append(
            _FoldTrades(
                fold_index=selection.fold_index, run_id=record.run_id, facts=facts, rows=rows
            )
        )
    excursions = _excursions(variant, folds, minute_bars)
    try:
        return build_trade_diagnostics(
            variant=variant,
            folds=[fold.fold_index for fold in folds],
            trades=[row for fold in folds for row in fold.rows],
            excursions=excursions,
        )
    except KernelValueError as exc:
        return unavailable_trade_diagnostics(
            variant=variant, reason=f"取引の診断の表を組めない: {exc}"
        )


def _excursions(
    variant: Variant, folds: Sequence[_FoldTrades], minute_bars: MinuteBarSource | None
) -> ExcursionDiagnostics:
    """組の項目 2・3・4（最大含み益・最大含み損・入場の後の値動き。D44 §3.3 の 2・3・4）。

    1 分足のポートの呼び出しは捕まえない（読みの制限の外への要求は構造エラーのまま止める。D44
    §6.2 の E5）。1 分足が読めない・値が解釈できないときは理由だけを返す（D44 §6.2 の E4）。
    """
    if minute_bars is None:
        return unavailable_excursions("1 分足の読み出しが結線されていない")
    measured: list[TradeExcursionRow] = []
    for fold in folds:
        facts = fold.facts
        for trade, timing, row in zip(facts.closed_trades, facts.timings, fold.rows, strict=True):
            try:
                window = minute_read_window(timing, facts.run_interval)
            except (KernelValueError, ValueError) as exc:
                return unavailable_excursions(
                    f"fold {fold.fold_index} の取引 {trade.trade_seq} の 1 分足を読む区間を"
                    f"決められない: {exc}"
                )
            read = minute_bars.minute_bars(variant, facts.run_interval, window)
            if not isinstance(read, MinuteBars):
                return unavailable_excursions(
                    f"fold {fold.fold_index} の取引 {trade.trade_seq} の 1 分足を読めない:"
                    f" {read.reason}"
                )
            try:
                measured.append(_measure(fold, trade, timing, row, read))
            except (KernelValueError, ValueError) as exc:
                return unavailable_excursions(
                    f"fold {fold.fold_index} の取引 {trade.trade_seq} の値動きを測れない: {exc}"
                )
    try:
        return available_excursions(measured)
    except KernelValueError as exc:
        return unavailable_excursions(f"最大含み益などの表を組めない: {exc}")


def _measure(
    fold: _FoldTrades,
    trade: TradeRecord,
    timing: FillTiming,
    row: TradeDiagnosticRow,
    read: MinuteBars,
) -> TradeExcursionRow:
    return trade_excursion(
        fold_index=fold.fold_index,
        trade_seq=trade.trade_seq,
        outcome=trade.outcome,
        side=trade.side,
        entry_price=trade.entry_price,
        exit_price=trade.exit_price,
        timing=timing,
        price_r=row.price_r,
        run_end=fold.facts.run_interval.end,
        bars=read.bars,
        unrecorded=read.unrecorded,
        published_at=read.published_at,
        spread_model=read.spread_model,
        pip_size=read.pip_size,
    )
