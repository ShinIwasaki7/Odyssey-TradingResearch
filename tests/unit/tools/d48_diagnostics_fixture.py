"""D48 のテストの、人工の診断のファイルの作り手（実装 PR 1）。

値はすべて人工の値（架空の取引）。本物の `runs/`・版のディレクトリ・診断のファイルは開かない。

評価の側のテストの内部の補助関数（`tests/unit/evaluation/`）は借りない（D44 の実装 PR 4 が引数を
変えるため）。評価の側の公開の型と、表を組む公開の関数（`available_excursions`・
`available_segments` など）で作り、診断のファイルの形の版 1〜4 の形で書く。診断の版は、その形の
版のファイルを書いたコードの値を使う（形の版 1〜3 は診断の版 1、形の版 4 は D44 の実装 PR 4 の
診断の版 2。評価の側の今の版の定数ではない。後で版が上がっても、古い形のファイルはその版のまま
読める）。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from odyssey_fx.backtest.domain.orders import CloseCause, OrderSide
from odyssey_fx.common.canonical import encode
from odyssey_fx.common.ids import PositionId, RunId
from odyssey_fx.common.money import CurrencyCode, Money
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import UtcTime
from odyssey_fx.evaluation.domain.metrics import trade_outcome
from odyssey_fx.evaluation.domain.trade_diagnostics import (
    RUnavailableReason,
    TradeDiagnosticRow,
    TradeDiagnosticsReport,
    TradeDiagnosticsStatus,
    cost_comparison,
    fields_absent_in_schema,
    segmented_trade,
    trade_diagnostics_digest,
)
from odyssey_fx.evaluation.domain.trade_excursions import (
    POST_ENTRY_HORIZON_MINUTES,
    ExcursionDiagnostics,
    PostEntryMove,
    PostEntryStatus,
    TradeExcursionRow,
    available_excursions,
    unavailable_excursions,
)
from odyssey_fx.evaluation.domain.trade_funnel import unavailable_funnel
from odyssey_fx.evaluation.domain.trade_segments import (
    SegmentDiagnostics,
    TradeSegmentRow,
    TradingSession,
    TradingWeekday,
    available_segments,
    unavailable_segments,
)
from odyssey_fx.evaluation.domain.trade_widths import (
    WIDTH_CONDITIONS,
    TradeWidthResult,
    TradeWidthRow,
    WidthDiagnostics,
    WidthOutcome,
    available_widths,
    unavailable_widths,
)
from odyssey_fx.evaluation.domain.variant import Variant

JPY: Final = CurrencyCode("JPY")
_RUN: Final = RunId(ContentDigest.sha256("cd" * 32))
_START: Final = UtcTime.parse("2019-03-04T01:00:00Z")
#: 価格の R（入場価格と最初のストップロスの差。人工の値）。
_PRICE_R: Final = Decimal("0.5")
#: 形の版 1〜3 のファイルを書いたコードの診断の版（D44 の実装 PR 1〜3）。
OLD_DIAGNOSTICS_VERSION: Final = 1
#: 形の版ごとの、そのファイルを書いたコードの診断の版（形の版 4 は D44 の実装 PR 4）。
_DIAGNOSTICS_VERSION_OF: Final[dict[int, int]] = {1: 1, 2: 1, 3: 1, 4: 2}


@dataclass(frozen=True, slots=True)
class Trade:
    """人工の完了取引 1 件の材料。

    `profit` は取引損益（円）、`commission` は手数料（円。費用の前の損益 = 取引損益 ＋ 手数料）、
    `risk` は 1 R（円。`None` なら R が決まらない）。`mfe_r`・`mae_r`・`moves_r` は R の倍数。
    """

    profit: int
    risk: int | None = 1000
    commission: int = 100
    side: OrderSide = OrderSide.BUY
    cause: CloseCause | None = CloseCause.TAKE_PROFIT
    session: TradingSession = TradingSession.TOKYO
    weekday: TradingWeekday = TradingWeekday.MONDAY
    mfe_r: str = "1.5"
    mae_r: str = "0.3"
    moves_r: tuple[str, str, str, str] = ("0.1", "-0.2", "0.3", "0.4")


def _yen(amount: int) -> Money:
    return Money(Decimal(amount), JPY)


def diagnostic_rows(trades: Sequence[Trade]) -> tuple[TradeDiagnosticRow, ...]:
    rows: list[TradeDiagnosticRow] = []
    for index, trade in enumerate(trades):
        seq = index + 1
        entry = _START + timedelta(hours=seq)
        decided = trade.risk is not None
        rows.append(
            TradeDiagnosticRow(
                fold_index=0,
                run_id=_RUN,
                trade_seq=seq,
                position_id=PositionId(seq=seq),
                side=trade.side,
                close_cause=trade.cause,
                entry_at=entry,
                exit_at=entry + timedelta(minutes=90),
                trade_profit=_yen(trade.profit),
                gross_profit=_yen(trade.profit + trade.commission),
                commission=_yen(trade.commission),
                spread=_yen(0),
                slippage=_yen(0),
                swap=None,
                cost_missing=False,
                one_r=_yen(trade.risk) if trade.risk is not None else None,
                price_r=_PRICE_R if decided else None,
                r_unavailable=None if decided else RUnavailableReason.NO_RISK_MEASUREMENT,
            )
        )
    return tuple(rows)


def _excursions(
    trades: Sequence[Trade], rows: Sequence[TradeDiagnosticRow]
) -> ExcursionDiagnostics:
    measured: list[TradeExcursionRow] = []
    for trade, row in zip(trades, rows, strict=True):
        decided = row.price_r is not None
        moves = tuple(
            PostEntryMove(
                horizon_minutes=minutes,
                status=PostEntryStatus.MEASURED,
                move=Decimal(value) * _PRICE_R,
                move_pips=Decimal(value) * 50,
                move_r=Decimal(value) if decided else None,
            )
            for minutes, value in zip(POST_ENTRY_HORIZON_MINUTES, trade.moves_r, strict=True)
        )
        measured.append(
            TradeExcursionRow(
                fold_index=row.fold_index,
                trade_seq=row.trade_seq,
                outcome=trade_outcome(row.trade_profit),
                exit_undetermined=False,
                unrecorded_minutes=0,
                mfe=Decimal(trade.mfe_r) * _PRICE_R,
                mae=Decimal(trade.mae_r) * _PRICE_R,
                mfe_pips=Decimal(trade.mfe_r) * 50,
                mae_pips=Decimal(trade.mae_r) * 50,
                mfe_r=Decimal(trade.mfe_r) if decided else None,
                mae_r=Decimal(trade.mae_r) if decided else None,
                post_entry=moves,
            )
        )
    return available_excursions(measured)


def _segments(trades: Sequence[Trade], rows: Sequence[TradeDiagnosticRow]) -> SegmentDiagnostics:
    by_key = {(row.fold_index, row.trade_seq): row for row in rows}
    segment_rows = [
        TradeSegmentRow(
            fold_index=row.fold_index,
            trade_seq=row.trade_seq,
            session=trade.session,
            weekday=trade.weekday,
        )
        for trade, row in zip(trades, rows, strict=True)
    ]
    return available_segments(segment_rows, lambda item: segmented_trade(by_key[item.key], item))


def build_report(
    trades: Sequence[Trade],
    *,
    variant: Variant = Variant.STANDARD,
    schema: int = 3,
    excursions_reason: str | None = None,
    segments_reason: str | None = None,
) -> TradeDiagnosticsReport:
    """人工の取引から、形の版 `schema`（1〜4）の診断の値を作る。

    `excursions_reason`・`segments_reason` を渡すと、その表を「出せない（理由）」にする。形の版 4
    の幅の近似（項目 10）は、最大含み益などの表があるときだけ出す（評価の側の決まり）。
    """
    rows = diagnostic_rows(trades)
    widths: WidthDiagnostics | None = None
    if schema >= 4:
        widths = (
            _widths(rows)
            if excursions_reason is None
            else unavailable_widths("試験: 最大含み益などが無い")
        )
    excursions: ExcursionDiagnostics | None = None
    if schema >= 2:
        excursions = (
            _excursions(trades, rows)
            if excursions_reason is None
            else unavailable_excursions(excursions_reason)
        )
    segments: SegmentDiagnostics | None = None
    if schema >= 3:
        segments = (
            _segments(trades, rows)
            if segments_reason is None
            else unavailable_segments(segments_reason)
        )
    return TradeDiagnosticsReport(
        schema_version=schema,
        diagnostics_version=_DIAGNOSTICS_VERSION_OF[schema],
        variant=variant,
        status=TradeDiagnosticsStatus.AVAILABLE,
        reason=None,
        folds=(0,),
        trades=rows,
        costs=cost_comparison(rows),
        excursions=excursions,
        segments=segments,
        funnel=None if schema < 3 else unavailable_funnel("試験: 通過件数は使わない"),
        widths=widths,
    )


def _widths(rows: Sequence[TradeDiagnosticRow]) -> WidthDiagnostics:
    """幅の近似（項目 10）の人工の値: どの条件でも新しい水準に触れず、実際の決済のまま。"""
    found: list[TradeWidthRow] = []
    for row in rows:
        actual = row.in_r(row.trade_profit)
        results = (
            ()
            if actual is None
            else tuple(
                TradeWidthResult(condition=condition, outcome=WidthOutcome.ACTUAL, value_r=actual)
                for condition in WIDTH_CONDITIONS
            )
        )
        found.append(
            TradeWidthRow(
                fold_index=row.fold_index,
                trade_seq=row.trade_seq,
                actual_r=actual,
                results=results,
            )
        )
    return available_widths(found)


def unavailable_report(
    reason: str, *, variant: Variant = Variant.STANDARD
) -> TradeDiagnosticsReport:
    """「出せない（理由）」だけの診断の値（形の版 3）。"""
    return TradeDiagnosticsReport(
        schema_version=3,
        diagnostics_version=OLD_DIAGNOSTICS_VERSION,
        variant=variant,
        status=TradeDiagnosticsStatus.UNAVAILABLE,
        reason=reason,
        folds=(),
        trades=(),
        costs=None,
    )


def file_path(directory: Path, variant: Variant) -> Path:
    return directory / "search" / f"trade_diagnostics_{variant.value}.json"


def payload_of(report: TradeDiagnosticsReport) -> dict[str, Any]:
    """その形の版のコードが保存した形（後の版で足した項目を除く）の JSON の値。"""
    absent = fields_absent_in_schema(report.schema_version)
    saved = {
        name: getattr(report, name)
        for name in TradeDiagnosticsReport.__dataclass_fields__
        if name not in absent
    }
    loaded: dict[str, Any] = json.loads(encode(saved))
    return loaded


def write_payload(directory: Path, variant: Variant, payload: object) -> None:
    """評価の側の書き手と同じ見た目（字下げ 2・末尾の改行）で、JSON の値を書く。"""
    path = file_path(directory, variant)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_report(directory: Path, report: TradeDiagnosticsReport) -> str:
    """診断のファイルを書き、結末記録に入れるダイジェスト（16 進）を返す。"""
    write_payload(directory, report.variant, payload_of(report))
    return trade_diagnostics_digest(report).hex


def outcome_with(digests: dict[Variant, str]) -> dict[str, Any]:
    """結末記録（`experiment_outcome.json` の中身）のうち、診断のダイジェストの欄だけを持つ値。"""
    if not digests:
        return {"search": {}}
    return {
        "search": {},
        "trade_diagnostics": [
            {"variant": variant.value, "digest": digest} for variant, digest in digests.items()
        ],
    }
