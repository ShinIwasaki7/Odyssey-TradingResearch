"""組の取引の診断の成果物の組み立て（D44 §3・§6。実装 PR 1〜4）。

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
- ストップロスと利確の幅の近似（項目 10。実装 PR 4）は、同じ取引の同じ 1 分足（読み直さない）と、
  取引の費用・スワップの付与の記録から計算する（D44 §3.3 の 10、§9.1 の人間の決定）。1 分足が
  読めない・値動きを測れない取引が 1 件でもあれば、項目 2・3・4 と同じく「出せない（理由）」に
  する。
- 時間帯・決済の理由・向き・曜日ごとの損益（項目 5・6・7・9。実装 PR 3）は、取引の表の入場の時刻と
  記録票の取引カレンダー（取引日の区切り）から区分を決める。取引日が決まらないときは項目 5・6・7・9
  に「出せない（理由）」を書く。
- 取引機会から約定までの通過件数（項目 8。実装 PR 3）は、同じ run の保存済みの評価の集計
  （`CATEGORY_COUNTS`）と建玉の表の行の数を足し合わせる。部品の条件ごとの「満たした回数」は、判断
  履歴の表 1（部品の出力）の条件の成否の出力を数え直す（仮置き 14）。集計が読めないときは項目 8 に、
  表 1 が読めないときは条件の回数だけに「出せない（理由）」を書く。
- **診断の失敗は判定を変えない**（D44 §6.2 の E3・E4。D24 §5.2 と同じ扱い）: 取引が読めない・解釈
  できないときは成果物全体に、1 分足が読めない・値動きが解釈できないときは項目 2・3・4 に「出せない
  （理由）」を書く。**読みの制限の外への要求**（run の区間の外・研究期間の外・封印の partition）は
  捕まえず、構造エラーのまま止める（D44 §6.2 の E5・§6.4）。

診断は判定・選定・戦略に使わない（D44 §5.1）。本モジュールの結果は診断の成果物にだけ入り、判定の
関数（`domain.search`）へは渡らない。
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, fields
from typing import Final

from odyssey_fx.backtest.trace.recorder import TraceTable, canonical_text
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.evaluation.application.evaluate_run import (
    DiagnosticTradeFacts,
    diagnostic_trade_facts,
)
from odyssey_fx.evaluation.application.manifest import RunEvaluationId
from odyssey_fx.evaluation.application.ports import (
    ColumnValueKind,
    EvaluationReadFailure,
    MinuteBars,
    MinuteBarSource,
    ResultRepository,
    TraceColumnSpec,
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
    segmented_trade,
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
from odyssey_fx.evaluation.domain.trade_funnel import (
    ConditionTally,
    FunnelDiagnostics,
    RunFunnelFacts,
    build_funnel,
    unavailable_funnel,
)
from odyssey_fx.evaluation.domain.trade_segments import (
    SegmentDiagnostics,
    TradeSegmentRow,
    available_segments,
    trading_day_weekday,
    trading_session,
    unavailable_segments,
)
from odyssey_fx.evaluation.domain.trade_widths import (
    SwapAccrual,
    TradeWidthRow,
    WidthDiagnostics,
    available_widths,
    trade_widths,
    unavailable_widths,
)
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.errors import MarketDataValueError
from odyssey_fx.strategy.records.payloads import ConditionState
from odyssey_fx.strategy.records.records import Observation

__all__ = ["CONDITION_OUTPUT_COLUMNS", "condition_tallies", "variant_trade_diagnostics"]

#: 判断履歴の表 1（部品の出力）から読む列（仮置き 14）: 部品の使用箇所・出力の名前・出力の中身。
CONDITION_OUTPUT_COLUMNS: Final[tuple[TraceColumnSpec, ...]] = tuple(
    TraceColumnSpec(table=TraceTable.OUTPUTS, column=name, value_kind=ColumnValueKind.STRING)
    for name in ("producer_instance_id", "producer_output_name", "payload")
)

#: 出力の中身の列は、出力の値の正規化エンコード（判断履歴の書き手。D06 §9.1）で、型の名前を
#: 持たない。市場の観測の出力は観測の包み（`Observation`。値・観測した足・対象区間・鮮度基準）ごと
#: 書かれる。包みを外した値が条件の成否の型（`ConditionState`。項目は `satisfied` の 1 つだけ）の
#: 形のものだけを、条件の出力として数える。
_OBSERVATION_FIELDS: Final = frozenset(item.name for item in fields(Observation))
_CONDITION_FIELDS: Final = frozenset(item.name for item in fields(ConditionState))
#: 条件の成否の値に必ず現れる文字列（JSON として読む前の絞り込み。読む量を減らすため）。
_CONDITION_MARK: Final = canonical_text(ConditionState(satisfied=True)).split(":")[0] + ":"


@dataclass(frozen=True, slots=True)
class _FoldTrades:
    """1 つの fold の検証区間の run の取引（項目 1 の値と、項目 2・3・4 の材料）。"""

    fold_index: int
    run_id: RunId
    facts: DiagnosticTradeFacts
    rows: tuple[TradeDiagnosticRow, ...]
    run_evaluation_id: RunEvaluationId


def variant_trade_diagnostics(
    *,
    variant: Variant,
    selections: Sequence[FoldSelection],
    records: Sequence[TrialRunRecord],
    repository: ResultRepository,
    calendar: TradingCalendar | None,
    minute_bars: MinuteBarSource | None = None,
) -> TradeDiagnosticsReport:
    """組の取引の診断の成果物を組み立てる（D44 §3.1・§6.1、仮置き 2・8・9）。

    `selections` は組の fold の選定記録、`records` は組の単位の試行記録（選定区間と検証区間）。
    `calendar` は記録票の取引カレンダー（項目 9 の取引日。無ければ項目 5・6・7・9 は「出せない
    （理由）」）。`minute_bars` は 1 分足の読み出し（結線されていなければ項目 2・3・4 は「出せない
    （理由）」）。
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
                fold_index=selection.fold_index,
                run_id=record.run_id,
                facts=facts,
                rows=rows,
                run_evaluation_id=RunEvaluationId(record.run_evaluation_id),
            )
        )
    excursions, widths = _minute_measures(variant, folds, minute_bars)
    trades = [row for fold in folds for row in fold.rows]
    try:
        return build_trade_diagnostics(
            variant=variant,
            folds=[fold.fold_index for fold in folds],
            trades=trades,
            excursions=excursions,
            segments=_segments(trades, calendar),
            funnel=_funnel(folds, repository),
            widths=widths,
        )
    except KernelValueError as exc:
        return unavailable_trade_diagnostics(
            variant=variant, reason=f"取引の診断の表を組めない: {exc}"
        )


def _minute_measures(
    variant: Variant, folds: Sequence[_FoldTrades], minute_bars: MinuteBarSource | None
) -> tuple[ExcursionDiagnostics, WidthDiagnostics]:
    """組の項目 2・3・4（最大含み益・最大含み損・入場の後の値動き）と項目 10（幅の近似）。

    どちらも取引ごとに同じ 1 分足を 1 回だけ読んで測る（D44 §3.3 の 2・3・4・10）。1 分足のポートの
    呼び出しは捕まえない（読みの制限の外への要求は構造エラーのまま止める。D44 §6.2 の E5）。1 分足が
    読めない・値動きを測れない取引が 1 件でもあれば、両方とも理由だけを返す（D44 §6.2 の E4、人間の
    決定 追加 2）。幅の近似だけが計算できないときは、項目 10 だけを理由にする。
    """
    if minute_bars is None:
        reason = "1 分足の読み出しが結線されていない"
        return unavailable_excursions(reason), unavailable_widths(reason)
    measured: list[TradeExcursionRow] = []
    approximated: list[TradeWidthRow] = []
    width_failure: str | None = None
    for fold in folds:
        facts = fold.facts
        swaps: Sequence[Sequence[SwapAccrual] | None] = (
            [None] * len(facts.closed_trades) if facts.swaps is None else facts.swaps
        )
        for trade, timing, row, accruals in zip(
            facts.closed_trades, facts.timings, fold.rows, swaps, strict=True
        ):
            try:
                window = minute_read_window(timing, facts.run_interval)
            except (KernelValueError, ValueError) as exc:
                reason = (
                    f"fold {fold.fold_index} の取引 {trade.trade_seq} の 1 分足を読む区間を"
                    f"決められない: {exc}"
                )
                return unavailable_excursions(reason), unavailable_widths(reason)
            read = minute_bars.minute_bars(variant, facts.run_interval, window)
            if not isinstance(read, MinuteBars):
                reason = (
                    f"fold {fold.fold_index} の取引 {trade.trade_seq} の 1 分足を読めない:"
                    f" {read.reason}"
                )
                return unavailable_excursions(reason), unavailable_widths(reason)
            try:
                measured.append(_measure(fold, trade, timing, row, read))
            except (KernelValueError, ValueError) as exc:
                reason = (
                    f"fold {fold.fold_index} の取引 {trade.trade_seq} の値動きを測れない: {exc}"
                )
                return unavailable_excursions(reason), unavailable_widths(reason)
            if width_failure is not None:
                continue
            try:
                approximated.append(_approximate(fold, trade, timing, row, accruals, read))
            except (KernelValueError, ValueError) as exc:
                width_failure = (
                    f"fold {fold.fold_index} の取引 {trade.trade_seq} の幅の近似を計算できない:"
                    f" {exc}"
                )
    try:
        excursions = available_excursions(measured)
    except KernelValueError as exc:
        reason = f"最大含み益などの表を組めない: {exc}"
        return unavailable_excursions(reason), unavailable_widths(reason)
    if width_failure is not None:
        return excursions, unavailable_widths(width_failure)
    try:
        return excursions, available_widths(approximated)
    except KernelValueError as exc:
        return excursions, unavailable_widths(f"幅の近似の表を組めない: {exc}")


def _approximate(
    fold: _FoldTrades,
    trade: TradeRecord,
    timing: FillTiming,
    row: TradeDiagnosticRow,
    swaps: Sequence[SwapAccrual] | None,
    read: MinuteBars,
) -> TradeWidthRow:
    return trade_widths(
        fold_index=fold.fold_index,
        trade_seq=trade.trade_seq,
        side=trade.side,
        close_cause=trade.close_cause,
        entry_price=trade.entry_price,
        exit_price=trade.exit_price,
        timing=timing,
        price_r=row.price_r,
        one_r=row.one_r,
        trade_profit=row.trade_profit,
        commission=row.commission,
        close_slippage=trade.close_slippage_in_price,
        swaps=swaps,
        bars=read.bars,
        spread_model=read.spread_model,
    )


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


def _segments(
    trades: Sequence[TradeDiagnosticRow], calendar: TradingCalendar | None
) -> SegmentDiagnostics:
    """組の項目 5・6・7・9（時間帯・決済の理由・向き・曜日ごとの損益。D44 §3.3）。

    区分は取引の表の入場の時刻で決める（D44 §3.2 の材料。仮置き 20）。取引日が決まらない（取引
    カレンダーが無い・取引日の境界が 1 つに決まらない）ときや、時間帯が決まらないときは理由だけを
    返す（判定は変わらない）。
    """
    if calendar is None:
        return unavailable_segments("取引カレンダーが渡されていない（取引日の曜日を決められない）")
    lookup = {(row.fold_index, row.trade_seq): row for row in trades}
    try:
        rows = [
            TradeSegmentRow(
                fold_index=row.fold_index,
                trade_seq=row.trade_seq,
                session=trading_session(row.entry_at),
                weekday=trading_day_weekday(row.entry_at, calendar),
            )
            for row in trades
        ]
        return available_segments(
            rows, lambda segment: segmented_trade(lookup[segment.key], segment)
        )
    except (KernelValueError, MarketDataValueError, ValueError) as exc:
        return unavailable_segments(f"取引の区分を決められない: {exc}")


def condition_tallies(
    repository: ResultRepository, run_id: RunId
) -> tuple[ConditionTally, ...] | str:
    """run の判断履歴の表 1 から、条件の出力ごとの評価の回数と満たした回数を数える（仮置き 14）。

    条件の成否の出力（中身が `ConditionState` の形の値。観測の包みに入っていれば包みを外す）だけを、
    部品の使用箇所と出力の名前ごとに数える。表 1 が読めない・列が無い・中身が読めないときは理由の
    文字列を返す。
    """
    try:
        read = repository.read_table(run_id, TraceTable.OUTPUTS, CONDITION_OUTPUT_COLUMNS)
    except Exception as exc:  # noqa: BLE001 - 読めない表は条件の回数だけを「出せない」にする
        # 読み出しの口は、表が壊れている・読む権限が無いときに保存先の種類ごとの例外（ファイルの
        # 誤り・表の形式の誤り）を送出する。診断の失敗は判定と実験の完了を変えない（D44 §6.2 の
        # E3）ので、理由の文字列にする。表 1 は 1 分足の読み口と違い、読みの制限の構造エラーを
        # 送出しない。
        return f"{run_id} の部品の出力の表を読めない: {type(exc).__name__}: {exc}"
    if not read.table_present or read.missing_columns:
        missing = "、".join(read.missing_columns) if read.missing_columns else "表そのもの"
        return f"{run_id} の部品の出力の表を読めない（無いもの: {missing}）"
    evaluated: Counter[str] = Counter()
    satisfied: Counter[str] = Counter()
    for instance, output, payload in read.rows:
        if payload is None or _CONDITION_MARK not in payload:
            continue
        try:
            state = _condition_state(json.loads(payload))
        except ValueError as exc:
            return f"{run_id} の部品の出力の中身を読めない: {exc}"
        if state is None:
            continue
        if not instance or not output:
            return f"{run_id} の部品の出力の表に、出力元の名前の無い条件の行がある"
        name = f"{instance}.{output}"
        evaluated[name] += 1
        if state:
            satisfied[name] += 1
    return tuple(
        ConditionTally(condition=name, evaluated=evaluated[name], satisfied=satisfied[name])
        for name in sorted(evaluated)
    )


def _condition_state(value: object) -> bool | None:
    """出力の値が条件の成否なら、その成否。条件の成否でなければ `None`。

    観測の包み（項目が `Observation` の項目と同じ集合の写像）は外してから見る。
    """
    if isinstance(value, dict) and set(value) == _OBSERVATION_FIELDS:
        value = value["value"]
    if isinstance(value, dict) and set(value) == _CONDITION_FIELDS:
        flag = value["satisfied"]
        if isinstance(flag, bool):
            return flag
    return None


def _funnel(folds: Sequence[_FoldTrades], repository: ResultRepository) -> FunnelDiagnostics:
    """組の項目 8（取引機会から約定までの通過件数。D44 §3.3 の 8、仮置き 14）。

    項目 1 と同じ run（各 fold の選ばれた試行の検証区間の run）の保存済みの評価の集計を読み、
    足し合わせる。集計が読めない・語彙と合わないときは理由だけを返す（判定は変わらない）。
    """
    runs: list[RunFunnelFacts] = []
    for fold in folds:
        categories = repository.read_evaluation_categories(fold.run_id, fold.run_evaluation_id)
        if isinstance(categories, EvaluationReadFailure):
            return unavailable_funnel(
                f"fold {fold.fold_index} の検証区間の run の評価の集計を読めない:"
                f" {categories.detail}"
            )
        runs.append(
            RunFunnelFacts(
                categories=categories,
                filled_entries=fold.facts.position_count,
                closed_trades=len(fold.facts.closed_trades),
                conditions=condition_tallies(repository, fold.run_id),
            )
        )
    try:
        return build_funnel(runs)
    except KernelValueError as exc:
        return unavailable_funnel(f"通過件数を組めない: {exc}")
