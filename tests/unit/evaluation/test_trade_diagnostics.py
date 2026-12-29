"""取引の診断の値（D44 実装 PR 1: 1 R と価格の R、費用の前と後の損益、件数の守り）。

人工の取引だけを使い、式の値を手計算と照合する（D44 §9 の PR 1 のテスト）。値はすべて架空で、
本物の結果ではない。

- 費用の前の損益 = 取引損益 ＋ 手数料 ＋ スプレッド ＋ スリッページ − スワップ（D44 §3.3 の 1）。
- 1 R が決まらない取引は R の列から外し、理由を持つ（D44 §3.1）。
- 費用の列に記録の無い取引の件数（0 円と「記録が無い」を区別する）。
- 件数の守り: 29 件では合計・平均・中央値を出さず、30 件で出す（決定 D44-4、仮置き 21）。
- 成果物の保存と読み戻しで、値とダイジェストが変わらない（D44 §6.1）。
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest

from odyssey_fx.backtest.domain.orders import CloseCause, OrderSide
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import FillId, PositionId, RunId
from odyssey_fx.common.money import CurrencyCode, Money, Price, Quantity, decimal_from_str
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import PhaseRank, ProcessingPoint, UtcTime
from odyssey_fx.evaluation.adapters import search_report
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemExperimentStore,
    read_trade_diagnostics,
    search_directory,
)
from odyssey_fx.evaluation.domain.metrics import TradeRecord, trade_outcome, trade_profit
from odyssey_fx.evaluation.domain.trade_diagnostics import (
    COST_ROW_ORDER,
    MIN_SEGMENT_TRADES,
    CostRowKind,
    RUnavailableReason,
    TradeDiagnosticRow,
    TradeDiagnosticsReport,
    TradeDiagnosticsStatus,
    build_trade_diagnostics,
    cost_comparison,
    diagnostic_row,
    unavailable_trade_diagnostics,
)
from odyssey_fx.evaluation.domain.trade_excursions import unavailable_excursions
from odyssey_fx.evaluation.domain.trade_funnel import unavailable_funnel
from odyssey_fx.evaluation.domain.trade_segments import unavailable_segments
from odyssey_fx.evaluation.domain.trade_widths import unavailable_widths
from odyssey_fx.evaluation.domain.variant import Variant

_JPY: Final = CurrencyCode("JPY")
_PHASE: Final = PhaseRank(rank=0, name="EXECUTION_OPEN")
_RUN: Final = RunId(ContentDigest.sha256("ab" * 32))


def _d(text: str) -> Decimal:
    return decimal_from_str(text)


def _yen(text: str | None) -> Money | None:
    return None if text is None else Money(_d(text), _JPY)


def _trade(
    seq: int = 1,
    *,
    side: OrderSide = OrderSide.BUY,
    entry_price: str = "150.000",
    realized: str = "700",
    entry_commission: str | None = "100",
    close_commission: str | None = "50",
    entry_spread: str | None = "200",
    close_spread: str | None = "150",
    entry_slippage: str | None = "30",
    close_slippage: str | None = "20",
    swap: str | None = "-40",
    cause: CloseCause | None = CloseCause.TAKE_PROFIT,
) -> TradeRecord:
    """人工の完了取引 1 件（費用は口座の通貨の円。正 = 払った額、スワップは正 = 受け取った額）。"""
    entry = UtcTime.parse("2019-03-04T01:00:00Z")
    close = UtcTime.parse("2019-03-04T05:00:00Z")
    gross_realized = Money(_d(realized), _JPY)
    commission = _yen(entry_commission)
    profit = trade_profit(gross_realized, commission)
    return TradeRecord(
        trade_seq=seq,
        position_id=PositionId(seq=seq),
        opportunity_id=None,
        symbol=Symbol("USDJPY"),
        side=side,
        quantity=Quantity(_d("10000")),
        entry_fill_id=FillId(seq=2 * seq - 1),
        entry_price=Price(_d(entry_price)),
        entry_at=ProcessingPoint(time=entry, phase=_PHASE, sequence=0),
        close_fill_id=FillId(seq=2 * seq),
        exit_price=Price(_d("150.100")),
        exit_at=ProcessingPoint(time=close, phase=_PHASE, sequence=0),
        close_cause=cause,
        realized=gross_realized,
        holding=timedelta(hours=4),
        outcome=trade_outcome(profit),
        entry_commission=commission,
        entry_slippage_in_price=_yen(entry_slippage),
        entry_spread_in_price=_yen(entry_spread),
        close_commission=_yen(close_commission),
        close_slippage_in_price=_yen(close_slippage),
        close_spread_in_price=_yen(close_spread),
        trade_profit=profit,
        swap_total=_yen(swap),
        swap_accrual_count=None if swap is None else 1,
        swap_assumed_count=None if swap is None else 0,
    )


def _row(
    trade: TradeRecord,
    *,
    risk: str | None = "5000",
    stop: str | None = "149.500",
    fold: int = 0,
) -> TradeDiagnosticRow:
    return diagnostic_row(
        fold_index=fold,
        run_id=_RUN,
        trade=trade,
        risk=_yen(risk),
        initial_stop=None if stop is None else Price(_d(stop)),
    )


# --- 取引 1 件の値 -------------------------------------------------------------------------


def test_a_trade_row_matches_the_hand_computed_values() -> None:
    """手計算: 取引損益 600、手数料 150、スプレッド 350、スリッページ 50、スワップ −40。

    費用の前 = 600 ＋ 150 ＋ 350 ＋ 50 −（−40）= 1,190。1 R = 5,000 円、価格の R = 150.000 −
    149.500 = 0.5。
    """
    row = _row(_trade())
    assert row.trade_profit == Money(_d("600"), _JPY)
    assert row.commission == Money(_d("150"), _JPY)
    assert row.spread == Money(_d("350"), _JPY)
    assert row.slippage == Money(_d("50"), _JPY)
    assert row.swap == Money(_d("-40"), _JPY)
    assert row.gross_profit == Money(_d("1190"), _JPY)
    assert row.cost == Money(_d("550"), _JPY)
    assert row.one_r == Money(_d("5000"), _JPY)
    assert row.price_r == _d("0.5")
    assert row.r_unavailable is None
    assert not row.cost_missing
    assert row.in_r(row.gross_profit) == _d("0.238")
    assert row.side is OrderSide.BUY and row.close_cause is CloseCause.TAKE_PROFIT


def test_the_price_r_of_a_sell_is_the_stop_above_the_entry() -> None:
    row = _row(_trade(side=OrderSide.SELL, entry_price="150.000"), stop="150.400")
    assert row.price_r == _d("0.4")


def test_missing_cost_columns_are_added_as_zero_and_counted() -> None:
    """記録の無い費用の列は 0 として足し、`cost_missing` を真にする（D07 §7.3）。"""
    row = _row(_trade(close_commission=None, entry_slippage=None))
    assert row.cost_missing
    assert row.commission == Money(_d("100"), _JPY)
    assert row.slippage == Money(_d("20"), _JPY)
    # 600 ＋ 100 ＋ 350 ＋ 20 −（−40）= 1,110
    assert row.gross_profit == Money(_d("1110"), _JPY)


def test_a_run_without_swap_has_no_swap_and_adds_none_back() -> None:
    row = _row(_trade(swap=None))
    assert row.swap is None
    assert row.gross_profit == Money(_d("1150"), _JPY)


@pytest.mark.parametrize(
    ("risk", "stop", "reason"),
    [
        (None, "149.500", RUnavailableReason.NO_RISK_MEASUREMENT),
        ("5000", None, RUnavailableReason.NO_INITIAL_STOP),
        ("5000", "150.000", RUnavailableReason.NON_POSITIVE_RISK),
        ("5000", "150.200", RUnavailableReason.NON_POSITIVE_RISK),
        ("0", "149.500", RUnavailableReason.NON_POSITIVE_RISK),
    ],
)
def test_an_undecided_r_is_left_out_with_its_reason(
    risk: str | None, stop: str | None, reason: RUnavailableReason
) -> None:
    row = _row(_trade(), risk=risk, stop=stop)
    assert row.r_unavailable is reason
    assert row.one_r is None and row.price_r is None
    assert row.in_r(row.gross_profit) is None


def test_a_cost_in_another_currency_is_refused() -> None:
    trade = _trade()
    with pytest.raises(KernelValueError, match="account currency"):
        diagnostic_row(
            fold_index=0,
            run_id=_RUN,
            trade=trade,
            risk=Money(_d("5000"), CurrencyCode("USD")),
            initial_stop=Price(_d("149.500")),
        )


# --- 項目 1 の表と件数の守り -------------------------------------------------------------------


def _flipped() -> TradeRecord:
    """費用の前は勝ち（+200）、費用の後は負け（−200）の取引（スプレッド 300・手数料 100）。"""
    return _trade(
        realized="-100",
        entry_commission="100",
        close_commission="0",
        entry_spread="150",
        close_spread="150",
        entry_slippage="0",
        close_slippage="0",
        swap="0",
    )


def test_the_cost_table_matches_the_hand_computed_totals_and_means() -> None:
    """同じ取引 30 件: 合計は 1 件の 30 倍、平均（R）は 1 件の値、上の 5 行の和が費用の後。"""
    rows = [_row(_trade(seq)) for seq in range(1, 31)]
    table = cost_comparison(rows)
    assert (table.trade_count, table.r_count, table.flipped_count) == (30, 30, 0)
    assert table.totals_shown and table.r_values_shown
    totals = {row.kind: row.total for row in table.rows}
    means = {row.kind: row.mean_r for row in table.rows}
    expected_totals = {
        CostRowKind.GROSS: "35700",
        CostRowKind.COMMISSION: "-4500",
        CostRowKind.SPREAD: "-10500",
        CostRowKind.SLIPPAGE: "-1500",
        CostRowKind.SWAP: "-1200",
        CostRowKind.NET: "18000",
    }
    expected_means = {
        CostRowKind.GROSS: "0.238",
        CostRowKind.COMMISSION: "-0.03",
        CostRowKind.SPREAD: "-0.07",
        CostRowKind.SLIPPAGE: "-0.01",
        CostRowKind.SWAP: "-0.008",
        CostRowKind.NET: "0.12",
    }
    for kind in COST_ROW_ORDER:
        assert totals[kind] == Money(_d(expected_totals[kind]), _JPY), kind
        assert means[kind] == _d(expected_means[kind]), kind
    parts = [totals[kind] for kind in COST_ROW_ORDER[:-1]]
    assert sum((part.amount for part in parts if part is not None), _d("0")) == _d("18000")
    assert table.cost_median_r == _d("0.11")


def test_flipped_trades_and_missing_cost_columns_are_counted() -> None:
    rows = [
        _row(_flipped(), fold=0),
        _row(_trade(2, close_commission=None), fold=0),
        _row(_trade(3, swap=None), fold=1),
    ]
    table = cost_comparison(rows)
    assert table.flipped_count == 1
    assert table.cost_missing_count == 1
    assert table.swap_unmodeled_count == 1
    assert rows[0].gross_profit == Money(_d("200"), _JPY)
    assert rows[0].trade_profit == Money(_d("-200"), _JPY)


def test_29_trades_show_only_counts_and_30_show_the_values() -> None:
    """件数の守りの境目（決定 D44-4）: 29 件は件数だけ、30 件で合計・平均・中央値を出す。"""
    assert MIN_SEGMENT_TRADES == 30
    few = cost_comparison([_row(_trade(seq)) for seq in range(1, 30)])
    assert few.trade_count == 29 and not few.totals_shown and not few.r_values_shown
    assert all(row.total is None and row.mean_r is None for row in few.rows)
    assert few.cost_median_r is None
    enough = cost_comparison([_row(_trade(seq)) for seq in range(1, 31)])
    assert enough.totals_shown and enough.r_values_shown
    assert all(row.total is not None and row.mean_r is not None for row in enough.rows)
    assert enough.cost_median_r is not None


def test_the_r_values_are_guarded_by_the_trades_whose_r_is_decided() -> None:
    """30 件のうち R が決まる取引が 29 件: 合計は出し、平均（R）と中央値は出さない（仮置き 21）。"""
    rows = [_row(_trade(seq)) for seq in range(1, 30)]
    rows.append(_row(_trade(30), risk=None))
    table = cost_comparison(rows)
    assert (table.trade_count, table.r_count) == (30, 29)
    assert table.totals_shown and not table.r_values_shown
    assert all(row.total is not None and row.mean_r is None for row in table.rows)
    assert table.cost_median_r is None


def test_the_median_of_an_even_count_is_the_mean_of_the_middle_two() -> None:
    rows = [_row(_trade(seq)) for seq in range(1, 31)]
    rows[0] = _row(_trade(1, entry_spread="0", close_spread="0"))  # 費用 200 円 = 0.04 R
    rows[1] = _row(_trade(2, entry_spread="1000", close_spread="1000"))  # 費用 2,200 円 = 0.44 R
    table = cost_comparison(rows)
    assert table.cost_median_r == _d("0.11")
    rows = [_row(_trade(seq, entry_spread=str(seq), close_spread="0")) for seq in range(1, 31)]
    # 費用 = 手数料 150 ＋ スプレッド seq ＋ スリッページ 50 = 200 ＋ seq 円。中央は 15 番と 16 番
    # （215・216 円）の平均 215.5 円 = 215.5 ÷ 5,000 = 0.0431 R。
    assert cost_comparison(rows).cost_median_r == _d("0.0431")


# --- 成果物 -----------------------------------------------------------------------------------


def _report(count: int = 30) -> TradeDiagnosticsReport:
    rows = [_row(_trade(seq), fold=seq % 2) for seq in range(1, count + 1)]
    return build_trade_diagnostics(
        variant=Variant.STANDARD,
        folds=(0, 1),
        trades=rows,
        excursions=unavailable_excursions("試験: 1 分足を読まない"),
        segments=unavailable_segments("試験: 区分を決めない"),
        funnel=unavailable_funnel("試験: 集計を読まない"),
        widths=unavailable_widths("試験: 1 分足を読まない"),
    )


def test_the_report_orders_the_trades_and_holds_the_table_built_from_them() -> None:
    report = _report()
    assert report.status is TradeDiagnosticsStatus.AVAILABLE
    assert [(row.fold_index, row.trade_seq) for row in report.trades] == sorted(
        (seq % 2, seq) for seq in range(1, 31)
    )
    assert report.costs == cost_comparison(report.trades)


def test_a_report_whose_table_disagrees_with_its_trades_is_refused() -> None:
    report = _report()
    other = cost_comparison(report.trades[:-1])
    with pytest.raises(KernelValueError, match="一致する"):
        TradeDiagnosticsReport(
            schema_version=report.schema_version,
            diagnostics_version=report.diagnostics_version,
            variant=report.variant,
            status=report.status,
            reason=None,
            folds=report.folds,
            trades=report.trades,
            costs=other,
        )


def test_an_unavailable_report_carries_only_its_reason() -> None:
    report = unavailable_trade_diagnostics(variant=Variant.CANDIDATE, reason="試験の理由")
    assert report.status is TradeDiagnosticsStatus.UNAVAILABLE
    assert report.trades == () and report.costs is None
    with pytest.raises(KernelValueError):
        unavailable_trade_diagnostics(variant=Variant.CANDIDATE, reason="")


def _store(tmp_path: Path) -> FileSystemExperimentStore:
    return FileSystemExperimentStore(
        root=tmp_path,
        experiment_name="diagnostics",
        experiment_version=1,
        identity_of=lambda manifest: manifest.experiment_id,
    )


@pytest.mark.parametrize("count", [0, 3, 30])
def test_the_report_round_trips_through_the_file_with_the_same_digest(
    tmp_path: Path, count: int
) -> None:
    store = _store(tmp_path)
    report = _report(count)
    size = store.write_trade_diagnostics(report)
    path = search_directory(store.directory) / "trade_diagnostics_standard.json"
    assert path.is_file() and size == path.stat().st_size
    read = read_trade_diagnostics(store.directory, Variant.STANDARD)
    assert read == report
    assert digest(read) == digest(report)
    assert read_trade_diagnostics(store.directory, Variant.CANDIDATE) is None


def test_the_report_file_is_never_overwritten(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.write_trade_diagnostics(_report(3))
    with pytest.raises(Exception, match="never overwritten"):
        store.write_trade_diagnostics(_report(3))


# --- レポートの小見出し（成果物を写すだけ。件数の守りの文）------------------------------------


def _lines(report: TradeDiagnosticsReport | str | None, *, stopped: bool = False) -> str:
    inputs: Any = SimpleNamespace(stopped=stopped, trade_diagnostics=report)
    return "\n".join(search_report._trade_diagnostics_lines(inputs))


def test_the_subsection_shows_the_cost_table_for_30_trades() -> None:
    text = _lines(_report(30))
    assert "##### 1. 費用の前と後の損益" in text
    assert "| 費用の前（参照の価格どうしの差） | 35700 | 0.238 |" in text
    assert "| 費用の後（取引損益） | 18000 | 0.12 |" in text
    assert "費用（手数料＋スプレッド＋スリッページ）の 1 件あたりの中央値: 0.11 R" in text
    assert "件数が少ない" not in text.split("##### 1.")[1]
    assert "判定には使わない" in text


def test_the_subsection_shows_only_counts_for_29_trades() -> None:
    text = _lines(_report(29))
    table = text.split("##### 1.")[1]
    few = "件数が少ない（30 件未満）"
    assert f"| 費用の前（参照の価格どうしの差） | {few} | {few} |" in table
    assert "中央値: 件数が少ない（30 件未満）" in table
    assert "費用の前は勝ちで、費用の後は負けになった取引: 0 件" in table
    assert "完了取引 29 件" in text


def test_the_subsection_says_why_there_is_no_diagnosis() -> None:
    assert "取引の診断の実装より前に実行した版" in _lines(None)
    assert "実行が途中で止まった" in _lines(_report(3), stopped=True)
    assert "表示できない: 壊れた" in _lines("壊れた")
    unavailable = unavailable_trade_diagnostics(variant=Variant.STANDARD, reason="読めない取引")
    assert "取引の診断を出せない: 読めない取引（判定は変わらない" in _lines(unavailable)
