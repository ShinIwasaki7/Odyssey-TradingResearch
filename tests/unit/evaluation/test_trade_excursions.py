"""最大含み益・最大含み損・入場の後の値動き（D44 実装 PR 2。§3.3 の 2・3・4・§9 のテスト）。

人工の 1 分足と人工の取引だけを使い、値を手計算と照合する。値はすべて架空で、本物の結果ではない。

- 向き: 買いは bid、売りは bid に固定の幅（0.02）を足した ask で測る（`exit_price_for` と同じ）。
- 決済の分足: 時刻の決まる決済と 1 分の足の区間の決済は、その分足を使わない。1 分より長い足の
  区間の決済は「決済の分足が決まらない」とし、区間の始まりの前までで測る。
- 記録の無い分: 飛ばして、保有中の範囲の分だけを数える。
- 区間の終わり: 時点が run の区間の終わりを越えれば「測れない」。公開時刻（遅延）で足を選ぶ。
- 読む区間と読みの制限（先読みを持ち込まないことの確かめの 2 の domain の側）。
- 表と件数の守り（29 件と 30 件の境目）、成果物の保存と読み戻し（形式の版 1 の成果物も読める）、
  レポートの小見出しの表示、application の組み立て（ポートに渡す区間・読みの制限を捕まえない）。
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest

from odyssey_fx.backtest.domain.orders import CloseCause, OrderSide
from odyssey_fx.backtest.domain.policies import FixedSpread
from odyssey_fx.common.canonical import digest, encode
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import FillId, PositionId, RunId
from odyssey_fx.common.money import (
    CurrencyCode,
    Money,
    Price,
    PriceOffset,
    Quantity,
    decimal_from_str,
)
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import Interval, PhaseRank, ProcessingPoint, UtcTime
from odyssey_fx.evaluation.adapters import search_report
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemExperimentStore,
    read_trade_diagnostics,
    search_directory,
)
from odyssey_fx.evaluation.application import trade_diagnostics as stage
from odyssey_fx.evaluation.application.evaluate_run import DiagnosticTradeFacts, TradeRiskFacts
from odyssey_fx.evaluation.application.manifest import RunEvaluationId
from odyssey_fx.evaluation.application.ports import (
    MinuteBars,
    MinuteBarSource,
    MinuteBarsUnavailable,
)
from odyssey_fx.evaluation.domain.metrics import (
    TradeOutcome,
    TradeRecord,
    trade_outcome,
    trade_profit,
)
from odyssey_fx.evaluation.domain.trade_diagnostics import (
    MIN_SEGMENT_TRADES,
    TradeDiagnosticRow,
    TradeDiagnosticsReport,
    build_trade_diagnostics,
    diagnostic_row,
    trade_diagnostics_digest,
)
from odyssey_fx.evaluation.domain.trade_excursions import (
    MIN_EXCURSION_TRADES,
    POST_ENTRY_HORIZON_MINUTES,
    ExcursionGroup,
    ExcursionStatus,
    FillTiming,
    MinuteWindowViolation,
    PostEntryMove,
    PostEntryStatus,
    TradeExcursionRow,
    available_excursions,
    excursion_tables,
    minute_read_window,
    require_minute_window,
    trade_excursion,
    unavailable_excursions,
)
from odyssey_fx.evaluation.domain.trade_funnel import unavailable_funnel
from odyssey_fx.evaluation.domain.trade_segments import unavailable_segments
from odyssey_fx.evaluation.domain.trade_widths import WidthStatus, unavailable_widths
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.marketdata.domain.bar import Bar, Provenance, ProvenanceKind
from odyssey_fx.marketdata.domain.errors import HoldoutAccessViolation
from tests.fixtures.synthetic import market

_JPY: Final = CurrencyCode("JPY")
_MINUTE_SERIES: Final = market.series(timeframe_id="1m")
_SPREAD: Final = FixedSpread(offset=PriceOffset(decimal_from_str("0.02")))
_PIP: Final = decimal_from_str("0.01")
_ENTRY: Final = UtcTime.parse("2019-03-04T01:00:00Z")
_RUN_END: Final = UtcTime.parse("2019-03-04T12:00:00Z")
_RUN: Final = RunId(ContentDigest.sha256("cd" * 32))
_PHASE: Final = PhaseRank(rank=0, name="EXECUTION_OPEN")


def _d(text: str) -> Decimal:
    return decimal_from_str(text)


def _at(minutes: int) -> UtcTime:
    return _ENTRY + timedelta(minutes=minutes)


def _bar(
    minute: int,
    high: str,
    low: str,
    close: str,
    *,
    delay: timedelta = timedelta(0),
    length: timedelta = timedelta(minutes=1),
) -> Bar:
    """入場から `minute` 分後に始まる bid の足（始値 = 安値。人工の値）。"""
    start = _at(minute)
    interval = Interval(start=start, end=start + length)
    return Bar(
        series=_MINUTE_SERIES,
        interval=interval,
        open=Price(_d(low)),
        high=Price(_d(high)),
        low=Price(_d(low)),
        close=Price(_d(close)),
        volume=Decimal(0),
        available_at=interval.end + delay,
        provenance=Provenance(kind=ProvenanceKind.HISTDATA, source_ref="test"),
    )


def _measure(
    *,
    side: OrderSide = OrderSide.BUY,
    entry: str = "150.02",
    exit_price: str = "149.84",
    exit_at: UtcTime | Interval = _ENTRY + timedelta(minutes=3),
    price_r: str | None = "0.5",
    bars: tuple[Bar, ...] = (),
    unrecorded: tuple[UtcTime, ...] = (),
    outcome: TradeOutcome = TradeOutcome.LOSS,
    run_end: UtcTime = _RUN_END,
) -> TradeExcursionRow:
    return trade_excursion(
        fold_index=0,
        trade_seq=1,
        outcome=outcome,
        side=side,
        entry_price=Price(_d(entry)),
        exit_price=Price(_d(exit_price)),
        timing=FillTiming(entry=_ENTRY, exit=exit_at),
        price_r=None if price_r is None else _d(price_r),
        run_end=run_end,
        bars=bars,
        unrecorded=unrecorded,
        published_at=lambda bar: bar.available_at,
        spread_model=_SPREAD,
        pip_size=_PIP,
    )


#: 買いの例の 1 分足（bid）。01:03 は決済の分足（時刻の決まる決済。使わない）。
_BUY_BARS: Final = (
    _bar(0, "150.10", "149.90", "150.05"),
    _bar(1, "150.30", "150.00", "150.20"),
    _bar(2, "150.25", "149.80", "149.85"),
    _bar(3, "151.00", "149.00", "149.50"),
    _bar(14, "150.45", "150.30", "150.40"),
    _bar(15, "151.10", "150.90", "151.00"),
)


# --- 取引 1 件の値（手計算と照合）------------------------------------------------------------


def test_a_buy_is_measured_on_the_bid_up_to_the_minute_before_the_exit() -> None:
    """手計算（買い。入場 150.02、価格の R 0.5、pip 0.01）。

    保有中の分足は 01:00〜01:02（01:03 は決済の分足で使わない）と決済の価格 149.84。
    一番有利 = max(150.10, 150.30, 150.25, 149.84) = 150.30 → MFE 0.28 = 0.56 R = 28 pips。
    一番不利 = min(149.90, 150.00, 149.80, 149.84) = 149.80 → MAE 0.22 = 0.44 R = 22 pips。
    """
    row = _measure(bars=_BUY_BARS)
    assert (row.mfe, row.mfe_r, row.mfe_pips) == (_d("0.28"), _d("0.56"), _d("28"))
    assert (row.mae, row.mae_r, row.mae_pips) == (_d("0.22"), _d("0.44"), _d("22"))
    assert not row.exit_undetermined and row.unrecorded_minutes == 0


def test_the_moves_after_the_entry_use_the_last_published_minute_bar() -> None:
    """手計算（買い。入場 01:00、run の区間の終わり 12:00）。

    15 分（01:15）: 公開済みの最後は 01:14 の足（公開 01:15）の終値 150.40 → +0.38 = 0.76 R。
    1 時間・4 時間: 01:15 の足の終値 151.00（01:16〜 の分は記録が無いので飛ばす）→ +0.98 = 1.96 R。
    24 時間（翌 01:00）: run の区間の終わり 12:00 を越える → 測れない。
    """
    moves = {move.horizon_minutes: move for move in _measure(bars=_BUY_BARS).post_entry}
    assert (moves[15].status, moves[15].move, moves[15].move_r) == (
        PostEntryStatus.MEASURED,
        _d("0.38"),
        _d("0.76"),
    )
    assert moves[15].move_pips == _d("38")
    for minutes in (60, 240):
        assert (moves[minutes].move, moves[minutes].move_r) == (_d("0.98"), _d("1.96"))
    assert moves[1440].status is PostEntryStatus.PAST_RUN_END
    assert moves[1440].move is None and moves[1440].move_r is None


def test_a_bar_is_used_only_after_its_publication_time() -> None:
    """01:14 の足の公開が 30 秒遅れると、01:15 の時点では 01:03 の足（終値 149.50）が最後。"""
    delayed = tuple(
        replace(bar, available_at=bar.bar_end + timedelta(seconds=30))
        if bar.bar_start == _at(14)
        else bar
        for bar in _BUY_BARS
    )
    moves = {move.horizon_minutes: move for move in _measure(bars=delayed).post_entry}
    assert moves[15].move == _d("-0.52")
    assert moves[15].move_r == _d("-1.04")


def test_a_sell_is_measured_on_the_ask_built_from_the_bid() -> None:
    """手計算（売り。入場 150.00、価格の R 0.4、幅 0.02。1 分の足の区間の利確 [01:02, 01:03)）。

    ask の高値 150.12・150.22、安値 149.72・149.62。決済の価格 149.62。
    一番有利 = min(149.72, 149.62, 149.62) = 149.62 → MFE 0.38 = 0.95 R。
    一番不利 = max(150.12, 150.22, 149.62) = 150.22 → MAE 0.22 = 0.55 R。01:02 の足は使わない。
    """
    bars = (
        _bar(0, "150.10", "149.70", "149.80"),
        _bar(1, "150.20", "149.60", "149.65"),
        _bar(2, "150.50", "149.00", "149.40"),
    )
    row = _measure(
        side=OrderSide.SELL,
        entry="150.00",
        exit_price="149.62",
        exit_at=Interval(_at(2), _at(3)),
        price_r="0.4",
        bars=bars,
        outcome=TradeOutcome.WIN,
    )
    assert (row.mfe, row.mfe_r) == (_d("0.38"), _d("0.95"))
    assert (row.mae, row.mae_r) == (_d("0.22"), _d("0.55"))
    assert not row.exit_undetermined
    # 15 分の時点の公開済みの最後は 01:02 の足の終値 149.40 → ask 149.42 → 売りで +0.58。
    assert row.post_entry[0].move == _d("0.58")


def test_an_exit_whose_minute_is_not_decided_stops_before_its_bar_interval() -> None:
    """15 分の足の区間 [01:00, 01:15) の決済: 保有中の分足は無く、決済の価格だけで測る。

    買い・入場 150.02・決済 149.52（ストップロス）→ MFE −0.50（ずっと不利）、MAE 0.50 = 1 R。
    """
    row = _measure(exit_price="149.52", exit_at=Interval(_at(0), _at(15)), bars=_BUY_BARS[:3])
    assert row.exit_undetermined
    assert (row.mfe, row.mae, row.mae_r) == (_d("-0.50"), _d("0.50"), _d("1"))


def test_unrecorded_minutes_are_skipped_and_counted_only_in_the_holding_range() -> None:
    """記録の無い分 01:01（保有中）と 01:05（決済の後）: 保有中の 1 分だけを数える。"""
    bars = tuple(bar for bar in _BUY_BARS if bar.bar_start != _at(1))
    row = _measure(bars=bars, unrecorded=(_at(1), _at(5)))
    assert row.unrecorded_minutes == 1
    # 01:01 の足が無いので一番有利は 150.25（01:02）→ MFE 0.23。
    assert row.mfe == _d("0.23")


def test_no_published_bar_after_the_entry_is_not_measured() -> None:
    """入場の分足の公開が 20 分遅れると、15 分の時点には入場の後の足が無い（記録が無い）。"""
    bars = (_bar(0, "150.10", "149.90", "150.05", delay=timedelta(minutes=20)),)
    moves = _measure(exit_at=_at(1), bars=bars).post_entry
    assert moves[0].status is PostEntryStatus.NO_RECORD
    assert moves[1].status is PostEntryStatus.MEASURED and moves[1].move == _d("0.03")


def test_a_trade_without_r_keeps_its_pips_and_has_no_r_values() -> None:
    row = _measure(bars=_BUY_BARS, price_r=None)
    assert row.mfe_r is None and row.mae_r is None and row.mfe_pips == _d("28")
    assert all(move.move_r is None for move in row.post_entry)


def test_values_that_cannot_be_measured_are_refused() -> None:
    with pytest.raises(KernelValueError, match="1-minute bars"):
        _measure(bars=(_bar(0, "150.1", "149.9", "150", length=timedelta(minutes=15)),))
    with pytest.raises(KernelValueError, match="ascending"):
        _measure(bars=(_BUY_BARS[1], _BUY_BARS[0]))
    with pytest.raises(KernelValueError, match="exact execution time"):
        FillTiming(entry=Interval(_at(0), _at(1)), exit=_at(3)).entry_time  # noqa: B018


# --- 読む区間と読みの制限（D44 §6.2・§6.4）-------------------------------------------------


def test_the_read_window_covers_the_holding_and_24_hours_inside_the_run() -> None:
    run = Interval(UtcTime.parse("2019-03-01T00:00:00Z"), UtcTime.parse("2019-03-09T00:00:00Z"))
    short = FillTiming(entry=_ENTRY, exit=_at(180))
    assert minute_read_window(short, run) == Interval(_ENTRY, _at(1440))
    # 24 時間を超えて持った時刻の決まる決済は、決済の分足の終わりまで読む（2026-12-17 の人間の
    # 決定。幅の近似が決済の分足の始値を窓開けの判定に使う）。
    long = FillTiming(entry=_ENTRY + timedelta(seconds=0), exit=_at(2880))
    assert minute_read_window(long, run) == Interval(_ENTRY, _at(2881))
    # 決済の時刻が分の途中でも、その分足の終わりまで。
    inside = FillTiming(entry=_ENTRY, exit=_at(2880) + timedelta(seconds=20))
    assert minute_read_window(inside, run) == Interval(_ENTRY, _at(2881))
    # run の区間の終わりは越えない。
    assert minute_read_window(long, Interval(run.start, _at(2880))) == Interval(_ENTRY, _at(2880))
    bar_exit = FillTiming(entry=_ENTRY, exit=Interval(_at(1500), _at(1560)))
    assert minute_read_window(bar_exit, run) == Interval(_ENTRY, _at(1560))
    ending = Interval(run.start, _RUN_END)
    assert minute_read_window(short, ending) == Interval(_ENTRY, _RUN_END)


def test_reading_outside_the_run_or_the_research_period_is_a_structural_error() -> None:
    """先読みを持ち込まないことの確かめの 2（domain の側。ポートの側は結合テスト）。"""
    run = Interval(_ENTRY, _RUN_END)
    require_minute_window(run, Interval(_ENTRY, _at(60)))
    with pytest.raises(MinuteWindowViolation, match="outside the run interval"):
        require_minute_window(run, Interval(_ENTRY, _RUN_END + timedelta(minutes=1)))
    with pytest.raises(MinuteWindowViolation, match="outside the run interval"):
        require_minute_window(run, Interval(_ENTRY - timedelta(minutes=1), _at(60)))
    sealed = Interval(UtcTime.parse("2023-12-31T00:00:00Z"), UtcTime.parse("2024-01-01T00:01:00Z"))
    with pytest.raises(MinuteWindowViolation, match="outside the research period"):
        require_minute_window(sealed, Interval(sealed.start, sealed.end))
    assert issubclass(MinuteWindowViolation, HoldoutAccessViolation)


# --- 表と件数の守り ---------------------------------------------------------------------------


def _row(
    seq: int,
    outcome: TradeOutcome,
    *,
    mfe_r: str | None = "1",
    mae_r: str = "0.5",
    move_r: str = "0.1",
) -> TradeExcursionRow:
    moves = tuple(
        PostEntryMove(
            horizon_minutes=minutes,
            status=PostEntryStatus.MEASURED if minutes < 1440 else PostEntryStatus.PAST_RUN_END,
            move=_d(move_r) if minutes < 1440 else None,
            move_pips=_d(move_r) * 100 if minutes < 1440 else None,
            move_r=_d(move_r) if minutes < 1440 and mfe_r is not None else None,
        )
        for minutes in POST_ENTRY_HORIZON_MINUTES
    )
    return TradeExcursionRow(
        fold_index=0,
        trade_seq=seq,
        outcome=outcome,
        exit_undetermined=seq == 1,
        unrecorded_minutes=1 if seq == 2 else 0,
        mfe=_d("0.5"),
        mae=_d("0.25"),
        mfe_pips=_d("50"),
        mae_pips=_d("25"),
        mfe_r=None if mfe_r is None else _d(mfe_r),
        mae_r=None if mfe_r is None else _d(mae_r),
        post_entry=moves,
    )


def test_the_tables_show_values_from_30_trades_and_only_counts_below() -> None:
    """勝ち 30 件（MFE 1 R・MAE 0.5 R）と負け 29 件（MFE 2 R）。勝ちだけ値を出す（決定 D44-4）。"""
    assert MIN_EXCURSION_TRADES == MIN_SEGMENT_TRADES == 30
    rows = [_row(seq, TradeOutcome.WIN) for seq in range(1, 31)]
    rows += [_row(seq, TradeOutcome.LOSS, mfe_r="2") for seq in range(31, 60)]
    tables = excursion_tables(rows)
    win, loss = tables.segments
    assert (win.trade_count, win.r_count, win.mfe_median_r) == (30, 30, _d("1"))
    assert win.mfe_shares == (_d("1"), _d("1"), _d("0"))
    assert win.mae_median_r == _d("0.5")
    assert win.mae_shares == (_d("1"), _d("1"), _d("0"))
    assert win.mfe_median_pips == _d("50") and win.mae_median_pips == _d("25")
    assert (loss.trade_count, loss.mfe_median_r, loss.mfe_shares) == (29, None, None)
    assert loss.mfe_median_pips is None and not loss.r_values_shown
    # 負けの 29 件はすべて MFE 2 R ≥ 1 R。件数は出し、割合は件数の守りで出さない。
    assert (tables.mfe_reached_loss_count, tables.mfe_reached_loss_share) == (29, None)
    assert (tables.exit_undetermined_count, tables.unrecorded_trade_count) == (1, 1)
    by_key = {(row.horizon_minutes, row.group): row for row in tables.post_entry}
    whole = by_key[(15, ExcursionGroup.ALL)]
    assert (whole.measured_count, whole.r_count, whole.mean_r, whole.median_r) == (
        59,
        59,
        _d("0.1"),
        _d("0.1"),
    )
    assert whole.favorable_share == _d("1") and whole.median_pips == _d("10")
    assert by_key[(15, ExcursionGroup.LOSS)].mean_r is None
    assert by_key[(1440, ExcursionGroup.ALL)].past_run_end_count == 59
    assert by_key[(1440, ExcursionGroup.ALL)].mean_r is None


def test_the_loss_share_of_the_reached_mfe_appears_from_30_losses() -> None:
    rows = [_row(seq, TradeOutcome.LOSS, mfe_r="0.5") for seq in range(1, 21)]
    rows += [_row(seq, TradeOutcome.LOSS, mfe_r="1") for seq in range(21, 31)]
    tables = excursion_tables(rows)
    assert tables.mfe_reached_loss_count == 10
    assert tables.mfe_reached_loss_share == _d("10") / _d("30")


def test_trades_without_r_count_for_pips_but_not_for_r() -> None:
    """30 件のうち R が決まらない取引 1 件: pips の中央値は出し、R の値は出さない（仮置き 21）。"""
    rows = [_row(seq, TradeOutcome.WIN) for seq in range(1, 30)]
    rows.append(_row(30, TradeOutcome.WIN, mfe_r=None))
    win = excursion_tables(rows).segments[0]
    assert (win.trade_count, win.r_count) == (30, 29)
    assert win.mfe_median_pips == _d("50") and win.mfe_median_r is None


# --- 成果物（項目 1 と一緒の診断の成果物。形式の版 2）-----------------------------------------


def _trade(seq: int, *, realized: str = "700") -> TradeRecord:
    gross = Money(_d(realized), _JPY)
    commission = Money(_d("100"), _JPY)
    profit = trade_profit(gross, commission)
    return TradeRecord(
        trade_seq=seq,
        position_id=PositionId(seq=seq),
        opportunity_id=None,
        symbol=Symbol("USDJPY"),
        side=OrderSide.BUY,
        quantity=Quantity(_d("10000")),
        entry_fill_id=FillId(seq=2 * seq - 1),
        entry_price=Price(_d("150.02")),
        entry_at=ProcessingPoint(time=_ENTRY, phase=_PHASE, sequence=0),
        close_fill_id=FillId(seq=2 * seq),
        exit_price=Price(_d("149.84")),
        exit_at=ProcessingPoint(time=_at(3), phase=_PHASE, sequence=0),
        close_cause=CloseCause.STRATEGY_EXIT,
        realized=gross,
        holding=timedelta(minutes=3),
        outcome=trade_outcome(profit),
        entry_commission=commission,
        entry_slippage_in_price=None,
        entry_spread_in_price=None,
        close_commission=None,
        close_slippage_in_price=None,
        close_spread_in_price=None,
        trade_profit=profit,
        swap_total=None,
        swap_accrual_count=None,
        swap_assumed_count=None,
    )


def _diagnostic(trade: TradeRecord) -> TradeDiagnosticRow:
    return diagnostic_row(
        fold_index=0,
        run_id=_RUN,
        trade=trade,
        risk=Money(_d("5000"), _JPY),
        initial_stop=Price(_d("149.52")),
    )


def _report(count: int = 3) -> TradeDiagnosticsReport:
    trades = [_trade(seq, realized="700" if seq % 2 else "-300") for seq in range(1, count + 1)]
    measured = [
        replace(
            _measure(bars=_BUY_BARS, outcome=trade.outcome),
            trade_seq=trade.trade_seq,
        )
        for trade in trades
    ]
    return build_trade_diagnostics(
        variant=Variant.STANDARD,
        folds=(0,),
        trades=[_diagnostic(trade) for trade in trades],
        excursions=available_excursions(measured),
        segments=unavailable_segments("試験: 区分を決めない"),
        funnel=unavailable_funnel("試験: 集計を読まない"),
        widths=unavailable_widths("試験: 幅の近似を計算しない"),
    )


def test_the_report_holds_the_excursions_of_the_same_trades() -> None:
    report = _report()
    assert report.schema_version == 4
    assert report.excursions is not None
    assert report.excursions.status is ExcursionStatus.AVAILABLE
    assert [row.key for row in report.excursions.trades] == [(0, 1), (0, 2), (0, 3)]
    assert trade_diagnostics_digest(report) == digest(report)


def test_excursions_that_disagree_with_item_1_are_refused() -> None:
    report = _report()
    assert report.excursions is not None
    with pytest.raises(KernelValueError, match="same trades"):
        replace(report, excursions=available_excursions(report.excursions.trades[:-1]))
    wrong = [replace(row, outcome=TradeOutcome.WIN) for row in report.excursions.trades]
    with pytest.raises(KernelValueError, match="outcome"):
        replace(report, excursions=available_excursions(wrong))
    with pytest.raises(KernelValueError, match="carries the\\s+excursions"):
        replace(report, excursions=None)
    with pytest.raises(KernelValueError, match="schema version 1 has no excursions"):
        replace(report, schema_version=1, diagnostics_version=1, widths=None)


def _store(tmp_path: Path) -> FileSystemExperimentStore:
    return FileSystemExperimentStore(
        root=tmp_path,
        experiment_name="excursions",
        experiment_version=1,
        identity_of=lambda manifest: manifest.experiment_id,
    )


@pytest.mark.parametrize("unavailable", [False, True])
def test_the_report_round_trips_with_its_excursions(tmp_path: Path, unavailable: bool) -> None:
    store = _store(tmp_path)
    report = _report()
    if unavailable:
        report = replace(report, excursions=unavailable_excursions("1 分足が無い（試験）"))
    store.write_trade_diagnostics(report)
    read = read_trade_diagnostics(store.directory, Variant.STANDARD)
    assert read == report
    assert trade_diagnostics_digest(read) == digest(report)


def test_a_schema_1_report_of_implementation_pr_1_is_still_read(tmp_path: Path) -> None:
    """実装 PR 1 のコードが書いた成果物（形式の版 1。`excursions` の項目が無い）を読み、結末記録の
    ダイジェスト（版 1 の保存した形の値）と照合できる。"""
    store = _store(tmp_path)
    payload = json.loads(encode(_report()))
    for name in ("excursions", "segments", "funnel", "widths"):
        del payload[name]
    payload["schema_version"] = 1
    payload["diagnostics_version"] = 1
    path = search_directory(store.directory) / "trade_diagnostics_standard.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode(payload))
    read = read_trade_diagnostics(store.directory, Variant.STANDARD)
    assert read is not None and read.schema_version == 1 and read.excursions is None
    assert trade_diagnostics_digest(read) == digest(payload)
    assert trade_diagnostics_digest(read) != digest(read)
    payload["excursions"] = None
    path.write_bytes(encode(payload))
    with pytest.raises(KernelValueError, match="not a valid trade diagnostics report"):
        read_trade_diagnostics(store.directory, Variant.STANDARD)


# --- レポートの小見出し（成果物を写すだけ）---------------------------------------------------


def _lines(report: TradeDiagnosticsReport) -> str:
    inputs: Any = SimpleNamespace(stopped=False, trade_diagnostics=report)
    return "\n".join(search_report._trade_diagnostics_lines(inputs))


def test_the_subsection_shows_the_excursion_tables_after_item_1() -> None:
    text = _lines(_report())
    head, tail = text.split("##### 2・3. 最大含み益（MFE）と最大含み損（MAE）")
    assert "##### 1. 費用の前と後の損益" in head
    assert "##### 4. 入場の後の値動き（取引の向きに符号をそろえた値）" in tail
    few = "件数が少ない（30 件未満）"
    assert f"| 勝ち | 2 | {few} |" in tail
    assert "| 15 分 | 全取引 | 3 | 0 | 0 | " + few in tail
    assert "| 24 時間 | 全取引 | 0 | 3 | 0 | " in tail
    assert "MFE が 1 R 以上に届いたのに負けた取引: 0 件" in tail
    assert "決済の分足が 1 本に決まらない取引: 0 件" in tail


def test_the_subsection_shows_the_values_from_30_trades() -> None:
    text = _lines(_report(60))
    assert (
        "| 勝ち | 30 | 0.56 | 100.0% | 0.0% | 0.0% | 0.44 | 100.0% | 0.0% | 0.0% | 28 | 22 |"
        in text
    )
    assert "| 15 分 | 全取引 | 60 | 0 | 0 | 0.76 | 0.76 | 38 | 100.0% |" in text


def test_the_subsection_says_why_the_excursions_are_missing() -> None:
    report = _report()
    gone = replace(report, excursions=unavailable_excursions("1 分足が無い（試験）"))
    assert "最大含み益・最大含み損・入場の後の値動きを出せない: 1 分足が無い（試験）" in _lines(
        gone
    )
    old = replace(
        report,
        schema_version=1,
        diagnostics_version=1,
        excursions=None,
        segments=None,
        funnel=None,
        widths=None,
    )
    assert "取引の診断の実装 PR 2 より前に実行した版" in _lines(old)


# --- application の組み立て（ポートに渡す区間・読みの制限）-----------------------------------


class _Source:
    """人工の 1 分足を返し、受けた要求を控える読み出し（`MinuteBarSource`）。"""

    def __init__(self, result: MinuteBars | MinuteBarsUnavailable | Exception) -> None:
        self.result = result
        self.calls: list[tuple[Variant, Interval, Interval]] = []

    def minute_bars(
        self, variant: Variant, bounds: Interval, window: Interval
    ) -> MinuteBars | MinuteBarsUnavailable:
        self.calls.append((variant, bounds, window))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _fold(count: int = 2) -> Any:
    trades = tuple(_trade(seq) for seq in range(1, count + 1))
    facts = DiagnosticTradeFacts(
        closed_trades=trades,
        risks=tuple(
            TradeRiskFacts(
                position_id=trade.position_id,
                risk=Money(_d("5000"), _JPY),
                initial_stop=Price(_d("149.52")),
            )
            for trade in trades
        ),
        timings=tuple(FillTiming(entry=_ENTRY, exit=_at(3)) for _ in trades),
        run_interval=Interval(UtcTime.parse("2019-03-01T00:00:00Z"), _RUN_END),
        position_count=len(trades),
        swaps=None,
    )
    return stage._FoldTrades(
        fold_index=0,
        run_id=_RUN,
        facts=facts,
        rows=tuple(_diagnostic(trade) for trade in trades),
        run_evaluation_id=RunEvaluationId(ContentDigest.sha256("ef" * 32)),
    )


def test_the_stage_asks_the_port_for_each_trade_inside_its_run() -> None:
    source = _Source(
        MinuteBars(
            bars=_BUY_BARS,
            unrecorded=(),
            published_at=lambda bar: bar.available_at,
            spread_model=_SPREAD,
            pip_size=_PIP,
        )
    )
    assert isinstance(source, MinuteBarSource)
    fold = _fold()
    excursions, widths = stage._minute_measures(Variant.CANDIDATE, [fold], source)
    assert excursions.status is ExcursionStatus.AVAILABLE
    assert widths.status is WidthStatus.AVAILABLE
    assert [row.mfe_r for row in excursions.trades] == [_d("0.56"), _d("0.56")]
    expected = (Variant.CANDIDATE, fold.facts.run_interval, Interval(_ENTRY, _RUN_END))
    assert source.calls == [expected, expected]


def test_unreadable_minute_bars_make_only_the_excursions_unavailable() -> None:
    source = _Source(MinuteBarsUnavailable("1 分足の系列が無い（試験）"))
    excursions, widths = stage._minute_measures(Variant.STANDARD, [_fold()], source)
    assert excursions.status is ExcursionStatus.UNAVAILABLE
    assert "1 分足の系列が無い（試験）" in (excursions.reason or "")
    assert widths.status is WidthStatus.UNAVAILABLE and widths.reason == excursions.reason
    assert len(source.calls) == 1
    wired, wired_widths = stage._minute_measures(Variant.STANDARD, [_fold()], None)
    assert wired.reason == wired_widths.reason == "1 分足の読み出しが結線されていない"


def test_a_read_outside_the_limits_is_not_caught_by_the_stage() -> None:
    """読みの制限の外への要求は「出せない」にせず、構造エラーのまま止まる（D44 §6.2 の E5）。"""
    source = _Source(MinuteWindowViolation("試験の読みの制限"))
    with pytest.raises(MinuteWindowViolation):
        stage._minute_measures(Variant.STANDARD, [_fold()], source)
    source = _Source(HoldoutAccessViolation("試験の封印"))
    with pytest.raises(HoldoutAccessViolation):
        stage._minute_measures(Variant.STANDARD, [_fold()], source)
