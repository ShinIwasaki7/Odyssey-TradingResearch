"""スワップの付与の意味論のテスト S15（D29 §9.1・§4.4。MT5 経路の人工の 1 分足。実装 PR 3）。

16:45〜17:00 と 17:00〜17:15（ニューヨーク時刻）の執行足が全分無記録（17:00 と 17:15 は完了した
足の無い判断時点）で、17:15〜17:30 の足の途中の 17:22 に再開し、その始値のギャップで損切り
する。17:00 の付与は、完了した足の無い判断時点の rank 0 で 1 回だけ付き、17:22 の決済の確定
損益に入る（`R` が 17:00 に進んでいるので 2 回付かない）。

1 月のニューヨークは標準時なので、17:00 は UTC 22:00。値・価格はすべて人工の値。
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from odyssey_fx.backtest.domain.fills import ExactExecutionTime, FillRecord, GapKind
from odyssey_fx.backtest.trace.recorder import SwapAccrualRow, TraceTable
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.swap_table import (
    SwapTable,
    SwapTableRef,
    SwapValue,
    TableRow,
    identity_material,
    period_table,
    version_id,
)
from tests.fixtures.mt5 import market as m5
from tests.fixtures.mt5.run import Mt5RunOutput, run_mt5
from tests.fixtures.synthetic import market

CALENDAR = market.calendar()
#: 2026-01-22 は木曜。判断時刻 20:00 UTC（15:00 ニューヨーク）。
DECISION = UtcTime.parse("2026-01-22T20:00:00Z")
ROLLOVER = UtcTime.parse("2026-01-22T22:00:00Z")
RUN = Interval(start=DECISION, end=UtcTime.parse("2026-01-22T23:00:00Z"))
DATA = Interval(
    start=UtcTime.parse("2026-01-21T22:00:00Z"), end=UtcTime.parse("2026-01-23T00:00:00Z")
)
FLAT = ("149.005", "149.005", "149.005", "149.005")


def _at(text: str) -> UtcTime:
    return UtcTime.parse(f"2026-01-22T{text}:00Z")


def _signal_prices() -> dict[UtcTime, tuple[str, str, str, str]]:
    """20:00 より前の 1 分足の 4 値（1 時間足の窓と突破の足）。

    `tests/acceptance/test_tick_record_model.py` と同じ形を木曜にずらした。
    """
    prices: dict[UtcTime, tuple[str, str, str, str]] = {}
    moment = DATA.start
    while moment < DECISION:
        prices[moment] = FLAT
        moment = moment + timedelta(minutes=1)
    hour = UtcTime.parse("2026-01-21T23:00:00Z")
    while hour < _at("19:00"):
        prices[hour] = ("149.005", "150.000", "149.000", "149.005")
        hour = hour + timedelta(hours=1)
    moment = _at("19:00")
    while moment < DECISION:
        prices[moment] = ("149.900", "149.900", "149.900", "149.900")
        moment = moment + timedelta(minutes=1)
    prices[_at("19:00")] = ("149.900", "150.100", "149.800", "149.900")
    prices[_at("19:59")] = ("149.900", "150.040", "149.900", "150.040")
    return prices


def _table() -> SwapTable:
    """2026-01 の平日の人工の値（買い 50。2026-01-22 だけ買い 80）。"""
    rows: list[TableRow] = []
    day = date(2026, 1, 1)
    while day <= date(2026, 1, 31):
        if day.weekday() < 5:
            long_value = Decimal("80") if day == date(2026, 1, 22) else Decimal("50")
            rows.append(TableRow(day, "USDJPY", "LONG", long_value, False))
            rows.append(TableRow(day, "USDJPY", "SHORT", Decimal("-60"), False))
        day = day + timedelta(days=1)
    identity = identity_material(
        rows,
        source_sha256="2" * 64,
        rules_id="test_rules",
        rules_version=1,
        calendar_id="fx_ny17",
        calendar_version=1,
        symbol_map={"USD/JPY": "USDJPY"},
        periods=period_table(date(2019, 4, 1), date(2020, 5, 1)),
        early_period_method="UNSELECTED",
        sealed_status="NOT_INGESTED",
    )
    return SwapTable(
        ref=SwapTableRef(
            version_id=version_id(identity), research_part_digest=identity["research_part_digest"]
        ),
        early_period_method="UNSELECTED",
        values={
            (row.trade_date, row.symbol, row.side): SwapValue(
                row.trade_date, row.value, row.assumed
            )
            for row in rows
        },
    )


def _run(tmp_path: Path, swap_table: SwapTable | None) -> Mt5RunOutput:
    table = m5.write_rule_files(tmp_path)
    prices = _signal_prices()
    # 17:22（UTC 22:22）の再開の分の始値は損切り（149.000）より下。
    prices[_at("22:22")] = ("148.620", "148.700", "148.600", "148.650")
    rows = m5.minute_rows(
        CALENDAR,
        DATA,
        unrecorded=(Interval(start=_at("21:45"), end=_at("22:22")),),
        prices=prices,
    )
    pending = m5.build_pending(CALENDAR, table, [m5.MonthSpec(2026, 1, rows)])
    return run_mt5(m5.readable(pending), pending, CALENDAR, RUN, tmp_path, swap_table=swap_table)


def _fills(output: Mt5RunOutput) -> list[FillRecord]:
    return [row for row in output.rows(TraceTable.FILLS) if isinstance(row, FillRecord)]


def test_s15_a_resumption_after_unrecorded_bars_accrues_once_and_settles_it(
    tmp_path: Path,
) -> None:
    plain = _run(tmp_path / "plain", None)
    swap = _run(tmp_path / "swap", _table())
    assert plain.result.status is RunStatus.COMPLETED, plain.manifest.reason
    assert swap.result.status is RunStatus.COMPLETED, swap.manifest.reason
    _, close = _fills(swap)
    assert close.gap_kind is GapKind.STOP_GAP
    assert close.execution_time == ExactExecutionTime(time=_at("22:22"))

    rows = swap.rows(TraceTable.SWAP_ACCRUALS)
    assert len(rows) == 1  # 2 回付かない
    (accrual,) = rows
    assert isinstance(accrual, SwapAccrualRow)
    assert accrual.rollover_at == ROLLOVER
    assert accrual.table_date == "2026-01-22"
    # 完了した足の無い判断時点（17:22 まで）の rank 0 で付く。決済（17:22 の始値の段）より前。
    assert ROLLOVER <= accrual.at.time <= _at("22:22")
    assert accrual.at.phase.name == "EXECUTION_BAR_COMPLETE"
    assert accrual.at < close.processed_at
    expected = accrual.quantity.units / Decimal(10000) * Decimal("80")
    assert accrual.amount_account.amount == expected
    # 17:22 の決済の確定損益に入る（balance の差 = 付与）。
    gap = swap.context.ledger.balance.amount - plain.context.ledger.balance.amount
    assert gap == expected
