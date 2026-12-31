"""スワップの付与の意味論のテスト（D29 §9.1。人工データ。手計算と照らす。実装 PR 3）。

値の版の値・価格・率はすべてテストのための人工の値で、実際のスワップ・換算率の値ではない。

数え方の前提（D29 §4）:

- 日替わりはニューヨーク 17 時（1 月は標準時なので UTC 22:00）。週末（金曜の終わり〜日曜）と
  休場は数えない（`trading_day_ends`）。日替わり `r` の値の版の行の日付は、`r` のニューヨークの
  暦の日付（K2）。
- 付与の金額（決済通貨建て）= 数量 ÷ 10,000 × 値。円の通貨ペアは口座通貨（円）と同じで率 1。
- 付与の対象は約定の実行時刻で `入場 < r ≤ 決済`（未決済なら `入場 < r`）の建玉。

手計算は「同じ設定の計上しない run」との差で確かめる。計上する run と計上しない run は、付与に
よる差（建玉の確定損益・`balance`・`equity`・末尾の 3 集計）だけが違い、ほかの判断（約定の
時刻・価格・数量）は同じになる（受付の予約額にスワップを入れない。仮置き 8【決定】）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from odyssey_fx.app.config.calendars import load_calendar
from odyssey_fx.backtest.domain.account import AccountSpec
from odyssey_fx.backtest.domain.fills import FillRecord
from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.backtest.domain.positions import Position
from odyssey_fx.backtest.portfolio.ledger import LedgerSnapshot
from odyssey_fx.backtest.trace.recorder import (
    CompositeRow,
    EvidenceKind,
    EvidenceRecord,
    SwapAccrualRow,
    TraceTable,
    flatten_row,
    trace_tables_for,
)
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.money import Money
from odyssey_fx.common.reason import DataErrorDetail, ReasonCode
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.swap_table import (
    SwapTable,
    SwapTableRef,
    SwapTableUnavailable,
    SwapValue,
    TableRow,
    identity_material,
    period_table,
    version_id,
)
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.refs import MarketDataField, MarketDataRef
from odyssey_fx.strategy.declarations.specs import InputBinding, StrValue
from tests.fixtures.backtest.conversion import (
    EURUSD,
    FakeQuotes,
    minute_rates,
    relabel,
    run_converted,
)
from tests.fixtures.backtest.harness import (
    ACCOUNT,
    CALENDAR,
    EXECUTION_SERIES,
    RunOutput,
    bars,
    run_backtest,
)
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES, strategy_a

_FIFTEEN = timedelta(minutes=15)

# 人工の 4 本値（T01 の経路の値。`tests/fixtures/backtest/paths.py` と同じ）。
_REFERENCE = ("150.040", "150.060", "150.040", "150.040")
_ENTRY = ("150.050", "150.120", "150.020", "150.100")
_QUIET = ("150.100", "150.200", "150.050", "150.150")
_TAKE_PROFIT = ("151.000", "151.300", "151.000", "151.200")
_STOP_LOSS = ("150.100", "150.900", "149.400", "149.500")

# 売り建玉の人工の 4 本値（買いの経路を上下に写したもの）。
_SHORT_REFERENCE = ("149.960", "149.980", "149.940", "149.960")
_SHORT_ENTRY = ("149.950", "149.980", "149.900", "149.920")
_SHORT_QUIET = ("149.900", "149.950", "149.850", "149.900")


def _at(year: int, month: int, day: int, hour: int, minute: int = 0) -> UtcTime:
    return UtcTime.from_components(year, month, day, hour, minute)


# 2023-01-10 は火曜。ニューヨーク 17 時は UTC 22:00（標準時）。
TUESDAY_0900 = _at(2023, 1, 10, 9)
TUESDAY_ROLLOVER = _at(2023, 1, 10, 22)
WEDNESDAY_ROLLOVER = _at(2023, 1, 11, 22)
FRIDAY_ROLLOVER = _at(2023, 1, 13, 22)


# --- 人工の入力 -------------------------------------------------------------------------------


def _signal(decision: UtcTime, *, short: bool = False) -> tuple[Bar, ...]:
    """判断時刻に終わる 1 時間足 21 本（20 本の窓 ＋ 突破した足）。"""
    if short:
        specs = [("150.495", "150.500", "150.000", "150.495")] * 20
        specs.append(("150.100", "150.200", "149.900", "149.960"))
    else:
        specs = [("149.505", "150.000", "149.500", "149.505")] * 20
        specs.append(("149.900", "150.100", "149.800", "150.040"))
    return bars(SIGNAL_SERIES, decision - timedelta(hours=21), timedelta(hours=1), specs)


def _execution(
    decision: UtcTime,
    end: UtcTime,
    *,
    overrides: Mapping[UtcTime, tuple[str, str, str, str]] | None = None,
    holes: Sequence[UtcTime] = (),
    short: bool = False,
    calendar: TradingCalendar = CALENDAR,
) -> tuple[Bar, ...]:
    """判断時刻の 15 分前から `end` までの開場中の 15 分足（`holes` の足は作らない）。"""
    reference, entry, quiet = (
        (_SHORT_REFERENCE, _SHORT_ENTRY, _SHORT_QUIET) if short else (_REFERENCE, _ENTRY, _QUIET)
    )
    made: list[Bar] = []
    start = decision - _FIFTEEN
    moment = start
    while moment < end:
        if calendar.is_open(moment) and moment not in holes:
            if overrides is not None and moment in overrides:
                spec = overrides[moment]
            elif moment == start:
                spec = reference
            elif moment == decision:
                spec = entry
            else:
                spec = quiet
            made.extend(bars(EXECUTION_SERIES, moment, _FIFTEEN, [spec]))
        moment = moment + _FIFTEEN
    return tuple(made)


def _short_strategy(signal_series: SeriesId = SIGNAL_SERIES) -> StrategyDefinition:
    """検証戦略 A を売りにした宣言（窓の安値を下抜けて売り、窓の高値に損切り）。"""
    base = strategy_a(signal_series=signal_series)
    components = []
    for instance in base.components:
        if instance.instance_id == "breakout_level":
            instance = replace(
                instance,
                inputs={
                    "prices": InputBinding(
                        sources=(MarketDataRef(signal_series, MarketDataField.LOW),)
                    )
                },
                parameters={**instance.parameters, "mode": StrValue("MIN")},
            )
        elif instance.instance_id == "stop_level":
            instance = replace(
                instance,
                inputs={
                    "prices": InputBinding(
                        sources=(MarketDataRef(signal_series, MarketDataField.HIGH),)
                    )
                },
                parameters={**instance.parameters, "mode": StrValue("MAX")},
            )
        elif instance.instance_id == "entry_trigger":
            instance = replace(
                instance, parameters={**instance.parameters, "direction": StrValue("SHORT")}
            )
        components.append(instance)
    return replace(base, components=tuple(components))


def _weekdays(first: date, last: date) -> list[date]:
    days: list[date] = []
    day = first
    while day <= last:
        if day.weekday() < 5:
            days.append(day)
        day = day + timedelta(days=1)
    return days


def _rows(
    first: date,
    last: date,
    *,
    symbol: str = "USDJPY",
    values: Mapping[date, tuple[str, str]] | None = None,
) -> list[TableRow]:
    """平日ごとの人工の値（既定は買い 10・売り −20）。値 0 の向きは仮定付き（D29-4）。"""
    rows: list[TableRow] = []
    for day in _weekdays(first, last):
        long_text, short_text = (values or {}).get(day, ("10", "-20"))
        for side, text in (("LONG", long_text), ("SHORT", short_text)):
            value = Decimal(text)
            rows.append(TableRow(day, symbol, side, value, value.is_zero()))
    return rows


def _table(rows: Sequence[TableRow], *, source: str = "0", method: str = "UNSELECTED") -> SwapTable:
    """人工の行から、識別子つきの承認済みの値の版を組み立てる（ツールと同じ識別子の計算）。

    `source` は原ファイルの SHA-256 の代わりの 1 文字（取り直した原ファイルは別のハッシュ）。
    `method` は 2017-01〜2019-03 の作り方（D29-3。既定は未選択）。
    """
    identity = identity_material(
        rows,
        source_sha256=source * 64,
        rules_id="test_rules",
        rules_version=1,
        calendar_id="fx_ny17",
        calendar_version=1,
        symbol_map={"USD/JPY": "USDJPY", "EUR/USD": "EURUSD"},
        periods=period_table(date(2019, 4, 1), date(2020, 5, 1)),
        early_period_method=method,
        sealed_status="NOT_INGESTED",
    )
    ref = SwapTableRef(
        version_id=version_id(identity), research_part_digest=identity["research_part_digest"]
    )
    return SwapTable(
        ref=ref,
        early_period_method=method,
        values={
            (row.trade_date, row.symbol, row.side): SwapValue(
                trade_date=row.trade_date, value=row.value, assumed=row.assumed
            )
            for row in rows
        },
    )


def _january(values: Mapping[date, tuple[str, str]] | None = None) -> SwapTable:
    return _table(_rows(date(2023, 1, 2), date(2023, 1, 31), values=values))


def _pair(
    decision: UtcTime,
    end: UtcTime,
    table: SwapTable,
    *,
    overrides: Mapping[UtcTime, tuple[str, str, str, str]] | None = None,
    holes: Sequence[UtcTime] = (),
    short: bool = False,
    balance: str | None = None,
    calendar: TradingCalendar = CALENDAR,
) -> tuple[RunOutput, RunOutput]:
    """同じ入力で、計上しない run と計上する run を 1 回ずつ通す。

    `balance` は口座の初期残高（数量を D29 §9.1 の表の値にそろえるために変える）。`calendar` は
    run の取引カレンダー（休場をまたぐ場面で差し替える）。
    """
    kwargs = {
        "signal_bars": _signal(decision, short=short),
        "execution_bars": _execution(
            decision, end, overrides=overrides, holes=holes, short=short, calendar=calendar
        ),
        "run_interval": Interval(start=decision, end=end),
        "definition": _short_strategy() if short else None,
        "calendar": calendar,
    }
    if balance is not None:
        kwargs["account"] = _account(balance)
    plain = run_backtest(**kwargs)  # type: ignore[arg-type]
    swap = run_backtest(**kwargs, swap_table=table)  # type: ignore[arg-type]
    return plain, swap


def _account(balance: str) -> AccountSpec:
    """初期残高だけを変えた口座。

    数量はリスク枠（残高 × 2%）÷ 1 通貨あたりのリスクから決まる（D06 §6.4）。下の残高は、
    人工の足で数量が D29 §9.1 の表の値（10,000・20,000 通貨）になるように選んだ値で、
    テストは数量そのものも確かめる。
    """
    return replace(ACCOUNT, initial_balance=Money(Decimal(balance), ACCOUNT.currency))


#: 買い 10,000 通貨になる残高（円の通貨ペア）と、売り 20,000 通貨になる残高。
_BALANCE_LONG_10000 = "320000"
_BALANCE_SHORT_20000 = "620000"
#: EURUSD 売り 20,000 通貨になる残高（数量の刻みが 1 通貨の人工の銘柄仕様。率 140.00）。
_BALANCE_EURUSD_SHORT_20000 = "84004000"

#: 火曜 16:00・水曜 10:00・木曜 10:00・金曜 16:00・月曜 10:00（ニューヨーク時刻。UTC は +5 時間）。
TUESDAY_1600 = _at(2023, 1, 10, 21)
WEDNESDAY_1000 = _at(2023, 1, 11, 15)
THURSDAY_1000 = _at(2023, 1, 12, 15)
FRIDAY_1600 = _at(2023, 1, 13, 21)
MONDAY_1000 = _at(2023, 1, 16, 15)


def _jpy(text: str) -> Money:
    return Money(Decimal(text), ACCOUNT.currency)


# --- 読み出し ---------------------------------------------------------------------------------


def _accruals(output: RunOutput) -> list[SwapAccrualRow]:
    rows = output.tables[TraceTable.SWAP_ACCRUALS]
    assert all(isinstance(row, SwapAccrualRow) for row in rows)
    return list(rows)  # type: ignore[arg-type]


def _positions(output: RunOutput) -> list[Position]:
    found: list[Position] = []
    for row in output.rows(TraceTable.POSITIONS):
        assert isinstance(row, CompositeRow)
        assert isinstance(row.primary, Position)
        found.append(row.primary)
    return found


def _snapshots(output: RunOutput) -> list[LedgerSnapshot]:
    rows = output.rows(TraceTable.LEDGER_SNAPSHOTS)
    assert all(isinstance(row, LedgerSnapshot) for row in rows)
    return list(rows)  # type: ignore[arg-type]


def _amount(quantity: Decimal, value: str) -> Decimal:
    """手計算: 数量 ÷ 10,000 × 値（D29 §4.2）。"""
    return quantity / Decimal(10000) * Decimal(value)


def _same_except_swap(plain: RunOutput, swap: RunOutput) -> None:
    """付与で変わる表（建玉・台帳 snapshot）と表23 を除き、判断履歴が同じ（run_id の列を除く）。"""
    skip = {TraceTable.POSITIONS, TraceTable.LEDGER_SNAPSHOTS}
    for table in trace_tables_for(swap_modeled=False):
        if table in skip:
            continue
        left = [_without_run_id(flatten_row(row)) for row in plain.rows(table)]
        right = [_without_run_id(flatten_row(row)) for row in swap.rows(table)]
        assert left == right, table.value


def _without_run_id(columns: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in columns.items() if key != "run_id"}


# --- S1・S2: 付与の回数と金額 -----------------------------------------------------------------


def test_s1_one_rollover_adds_the_value_to_balance_and_equity() -> None:
    """S1: USDJPY 買い 10,000 通貨、火曜 16:00 入場、水曜 10:00 決済。火曜の値（買い）80。

    手計算: 10,000 ÷ 10,000 × 80 = 80 円。付与 1 回。`balance` は決済で +80、`equity` は
    火曜 17:00 の後 +80。
    """
    table = _january({date(2023, 1, 10): ("80", "-90")})
    plain, swap = _pair(
        TUESDAY_1600,
        _at(2023, 1, 11, 16),
        table,
        # 水曜 9:45〜10:00 の足で利確に到達し、10:00 の判断時点で決済する。
        overrides={WEDNESDAY_1000 - _FIFTEEN: _TAKE_PROFIT},
        balance=_BALANCE_LONG_10000,
    )
    assert plain.result.status is RunStatus.COMPLETED
    assert swap.result.status is RunStatus.COMPLETED
    (position,) = _positions(swap)
    assert position.side is OrderSide.BUY
    assert position.quantity.units == Decimal("10000")
    assert position.opened_at.time == TUESDAY_1600
    accruals = _accruals(swap)
    assert len(accruals) == 1
    accrual = accruals[0]
    assert accrual.rollover_at == TUESDAY_ROLLOVER
    assert accrual.table_date == "2023-01-10"
    assert accrual.side is OrderSide.BUY
    assert accrual.value == Decimal("80")
    assert accrual.assumed is False
    assert accrual.amount_settlement == _jpy("80")
    assert accrual.amount_account == _jpy("80")
    assert accrual.conversion_evidence_id is None  # 円の通貨ペアは恒等換算（根拠の行を作らない）
    assert accrual.at.time == TUESDAY_ROLLOVER
    assert accrual.at.phase.name == "EXECUTION_BAR_COMPLETE"

    # balance は決済で +80。建玉の確定損益にも入る（D29-5【決定】）。
    assert swap.context.ledger.balance - plain.context.ledger.balance == _jpy("80")
    (plain_position,) = _positions(plain)
    assert plain_position.realized is not None and position.realized is not None
    assert position.realized.amount - plain_position.realized.amount == Decimal("80")
    assert position.close_fill_id is not None
    assert swap.result.summaries is not None and plain.result.summaries is not None
    assert swap.result.summaries.realized - plain.result.summaries.realized == _jpy("80")

    # equity は火曜 17:00 の後から +80（決済までは含み損益として。balance は決済まで同じ）。
    for left, right in zip(_snapshots(plain), _snapshots(swap), strict=True):
        assert left.at == right.at
        after = TUESDAY_ROLLOVER <= left.at.time
        assert right.equity.amount - left.equity.amount == (
            Decimal("80") if after else Decimal(0)
        ), left.at
        if left.open_position_ids:
            assert right.balance == left.balance
    _same_except_swap(plain, swap)
    assert swap.result.swap_assumed_count == 0
    assert plain.result.swap_assumed_count is None


def test_s2_two_rollovers_include_the_three_day_wednesday_value() -> None:
    """S2: S1 の建玉で水曜 17:00 もまたぎ、木曜 10:00 に決済。水曜の値（3 日分を含む）240。

    手計算: 付与 2 回、80 + 240 = 320 円。
    """
    table = _january({date(2023, 1, 10): ("80", "-90"), date(2023, 1, 11): ("240", "-270")})
    plain, swap = _pair(
        TUESDAY_1600,
        _at(2023, 1, 12, 16),
        table,
        overrides={THURSDAY_1000 - _FIFTEEN: _TAKE_PROFIT},
        balance=_BALANCE_LONG_10000,
    )
    (position,) = _positions(swap)
    assert position.quantity.units == Decimal("10000")
    accruals = _accruals(swap)
    assert [row.rollover_at for row in accruals] == [TUESDAY_ROLLOVER, WEDNESDAY_ROLLOVER]
    assert [row.value for row in accruals] == [Decimal("80"), Decimal("240")]
    assert [row.amount_account for row in accruals] == [_jpy("80"), _jpy("240")]
    assert swap.context.ledger.balance - plain.context.ledger.balance == _jpy("320")


# --- S3: 日をまたがない取引 -------------------------------------------------------------------


def test_s3_a_trade_inside_one_trading_day_has_no_accrual_and_the_same_records() -> None:
    """S3: 火曜 09:00〜11:15 の取引。付与の表は空で、判断履歴は計上しない run と同じ。"""
    plain, swap = _pair(
        TUESDAY_0900,
        _at(2023, 1, 10, 12),
        _january(),
        overrides={_at(2023, 1, 10, 11): _TAKE_PROFIT},
    )
    assert _accruals(swap) == []
    for table in trace_tables_for(swap_modeled=False):
        left = [_without_run_id(flatten_row(row)) for row in plain.rows(table)]
        right = [_without_run_id(flatten_row(row)) for row in swap.rows(table)]
        assert left == right, table.value
    assert swap.context.ledger.balance == plain.context.ledger.balance
    # 計上する run だけが表23 を書き、結果に載せる（D29 §5.1）。
    assert TraceTable.SWAP_ACCRUALS in swap.result.trace_tables
    assert TraceTable.SWAP_ACCRUALS not in plain.result.trace_tables
    assert TraceTable.SWAP_ACCRUALS not in plain.tables
    assert swap.result.swap_modeled is True
    assert plain.result.swap_modeled is False
    assert swap.manifest.swap_modeled is True
    # 値の版の参照だけが違うので run の識別子は違う（D29 §9.3）。
    assert swap.result.run_id != plain.result.run_id


# --- S4・S12: 売り建玉と片方の向きだけ 0 -----------------------------------------------------


def test_s4_a_short_position_uses_the_short_value() -> None:
    """S4: USDJPY 売り建玉。値（売り）−120、数量 20,000。

    手計算: 20,000 ÷ 10,000 × (−120) = −240 円（支払い）。買いの値（50）は使わない。
    """
    table = _january({date(2023, 1, 10): ("50", "-120")})
    plain, swap = _pair(
        TUESDAY_1600, _at(2023, 1, 11, 16), table, short=True, balance=_BALANCE_SHORT_20000
    )
    assert plain.result.status is RunStatus.COMPLETED
    (position,) = _positions(swap)
    assert position.side is OrderSide.SELL
    assert position.quantity.units == Decimal("20000")
    (accrual,) = _accruals(swap)
    assert accrual.side is OrderSide.SELL
    assert accrual.value == Decimal("-120")
    assert accrual.amount_settlement == _jpy("-240")
    assert accrual.amount_account == _jpy("-240")
    assert swap.result.summaries is not None and plain.result.summaries is not None
    assert swap.result.summaries.equity_with_mtm - plain.result.summaries.equity_with_mtm == _jpy(
        "-240"
    )


def test_s12_only_the_missing_side_is_assumed() -> None:
    """S12: 売りだけ 0（仮定付き）の日。売り建玉は付与 0・仮定付き、買い建玉は確認済み。"""
    table = _january({date(2023, 1, 10): ("70", "0")})
    _, short = _pair(TUESDAY_0900, _at(2023, 1, 11, 12), table, short=True)
    (short_accrual,) = _accruals(short)
    assert short_accrual.assumed is True
    assert short_accrual.amount_account.amount == 0
    assert short.result.swap_assumed_count == 1
    _, long = _pair(TUESDAY_0900, _at(2023, 1, 11, 12), table)
    (long_accrual,) = _accruals(long)
    assert long_accrual.assumed is False
    assert long_accrual.amount_account.amount == _amount(long_accrual.quantity.units, "70")
    assert long.result.swap_assumed_count == 0


# --- S5: 円以外の決済通貨 ---------------------------------------------------------------------


def test_s5_a_dollar_value_is_converted_at_the_accrual_and_leaves_evidence() -> None:
    """S5: EURUSD 売り 20,000 通貨、値（売り）−0.40 米ドル、USDJPY の率 140.00。

    手計算: 20,000 ÷ 10,000 × (−0.40) = −0.80 米ドル → × 140.00 = −112 円（付与の時点の率で
    固定する。仮置き 6【決定】）。売りの建玉が売りの値（買いの値 0.10 ではない）を使い、決済
    通貨（米ドル）から円へ換算される。換算の根拠が表15 に残る。
    """
    decision = TUESDAY_1600
    end = _at(2023, 1, 11, 16)
    rows = _rows(
        date(2023, 1, 2),
        date(2023, 1, 31),
        symbol="EURUSD",
        values={date(2023, 1, 10): ("0.10", "-0.40")},
    )
    table = _table(rows)
    quotes = FakeQuotes(
        symbols=frozenset({EURUSD, _USDJPY}),
        bars={
            _USDJPY: minute_rates(
                _USDJPY, Interval(start=decision - timedelta(hours=2), end=end), "140.00"
            )
        },
    )
    output = run_converted(
        symbol=EURUSD,
        signal_bars=relabel(_signal(decision, short=True), EURUSD),
        execution_bars=relabel(_execution(decision, end, short=True), EURUSD),
        run_interval=Interval(start=decision, end=end),
        quotes=quotes,
        account=_account(_BALANCE_EURUSD_SHORT_20000),
        definition=_short_strategy,
        swap_table=table,
    )
    assert output.result.status is RunStatus.COMPLETED, output.manifest.reason
    (position,) = _positions(output)
    assert position.side is OrderSide.SELL
    assert position.quantity.units == Decimal("20000")
    (accrual,) = _accruals(output)
    assert accrual.side is OrderSide.SELL
    assert accrual.value == Decimal("-0.40")
    assert accrual.amount_settlement.amount == Decimal("-0.80")
    assert str(accrual.amount_settlement.currency) == "USD"
    assert accrual.amount_account.amount == Decimal("-112")
    assert str(accrual.amount_account.currency) == "JPY"
    evidence = [
        row
        for row in output.rows(TraceTable.EVIDENCE)
        if isinstance(row, EvidenceRecord) and row.kind is EvidenceKind.SWAP_ACCRUAL
    ]
    assert len(evidence) == 1
    assert evidence[0].evidence_id == accrual.conversion_evidence_id
    assert evidence[0].position_id == accrual.position_id
    assert evidence[0].conversion_paths[0].rate == Decimal("140.00")


# --- S6・S7: 17:00 の足の中の決済と、17:00 ちょうどの入場 --------------------------------------


def test_s6_a_stop_inside_the_bar_ending_at_17_gets_no_accrual() -> None:
    """S6: 損切りが 16:45〜17:00 の足の中で到達。17:00 の付与なし（D29 §4.4 の手順 3）。"""
    plain, swap = _pair(
        TUESDAY_0900,
        _at(2023, 1, 11, 12),
        _january(),
        overrides={_at(2023, 1, 10, 21, 45): _STOP_LOSS},
    )
    assert _accruals(swap) == []
    assert swap.context.ledger.balance == plain.context.ledger.balance


def test_s6b_a_stop_inside_the_bar_starting_at_17_gets_the_accrual() -> None:
    """S6 の対: 17:00〜17:15 の足の中の損切り（決済は 17:00 より後）には 17:00 の付与あり。"""
    table = _january({date(2023, 1, 10): ("80", "-90")})
    plain, swap = _pair(
        TUESDAY_0900,
        _at(2023, 1, 11, 12),
        table,
        overrides={TUESDAY_ROLLOVER: _STOP_LOSS},
    )
    (accrual,) = _accruals(swap)
    assert accrual.rollover_at == TUESDAY_ROLLOVER
    expected = _amount(accrual.quantity.units, "80")
    gap = swap.context.ledger.balance.amount - plain.context.ledger.balance.amount
    assert gap == expected


def test_s7_an_entry_exactly_at_17_gets_no_accrual_for_that_rollover() -> None:
    """S7: 入場が 17:00 ちょうど（その足の始値）。17:00 の付与なし、次の日替わりから付く。"""
    table = _january({date(2023, 1, 10): ("80", "-90"), date(2023, 1, 11): ("30", "-40")})
    plain, swap = _pair(TUESDAY_ROLLOVER, _at(2023, 1, 12, 3), table)
    assert plain.result.status is RunStatus.COMPLETED
    (entry,) = _positions(swap)
    assert entry.opened_at.time == TUESDAY_ROLLOVER
    accruals = _accruals(swap)
    assert [row.rollover_at for row in accruals] == [WEDNESDAY_ROLLOVER]
    assert accruals[0].value == Decimal("30")


# --- S8: 値が無い日（0 の行・仮定付き） -------------------------------------------------------


def test_s8_a_zero_filled_day_is_an_assumed_accrual_of_zero() -> None:
    """S8: 公開の値の期間の中で値が無い日（値の版では 0 の行・仮定付き）をまたぐ。"""
    table = _january({date(2023, 1, 10): ("0", "0")})
    plain, swap = _pair(
        TUESDAY_0900,
        _at(2023, 1, 11, 12),
        table,
        overrides={_at(2023, 1, 11, 10): _TAKE_PROFIT},
    )
    (accrual,) = _accruals(swap)
    assert accrual.assumed is True
    assert accrual.amount_account.amount == 0
    assert swap.result.swap_assumed_count == 1
    assert swap.context.ledger.balance == plain.context.ledger.balance
    columns = flatten_row(accrual)
    assert not any("reason" in name for name in columns)  # 理由の列は無い（仮置き 24【決定】）


# --- S9: 足の欠けで 17:00 の判断時点が無い ----------------------------------------------------


def test_s9_a_missing_bar_at_17_defers_the_accrual_to_the_next_decision_point() -> None:
    """S9: 16:45〜17:15 の足が無い。17:00 の付与は次の判断時点（17:15）の rank 0 で 1 回だけ。"""
    table = _january({date(2023, 1, 10): ("80", "-90")})
    holes = (_at(2023, 1, 10, 21, 45), TUESDAY_ROLLOVER)
    plain, swap = _pair(TUESDAY_0900, _at(2023, 1, 11, 12), table, holes=holes)
    assert plain.result.status is RunStatus.COMPLETED
    (accrual,) = _accruals(swap)
    assert accrual.rollover_at == TUESDAY_ROLLOVER
    assert accrual.at.time == _at(2023, 1, 10, 22, 15)
    assert accrual.at.phase.name == "EXECUTION_BAR_COMPLETE"


# --- S10: run の末尾に未決済 ------------------------------------------------------------------


def test_s10_an_open_position_at_the_run_end_keeps_the_accrual_in_the_summaries() -> None:
    """S10: 未決済のまま末尾。付与の累計を含めて時価評価し、仮に閉じた損益にも含める。"""
    table = _january({date(2023, 1, 10): ("80", "-90")})
    plain, swap = _pair(TUESDAY_0900, _at(2023, 1, 11, 12), table)
    (accrual,) = _accruals(swap)
    expected = _amount(accrual.quantity.units, "80")
    left = plain.result.summaries
    right = swap.result.summaries
    assert left is not None and right is not None
    assert right.realized == left.realized  # 未決済なので balance は同じ
    assert right.equity_with_mtm.amount - left.equity_with_mtm.amount == expected
    assert right.hypothetical_closed.amount - left.hypothetical_closed.amount == expected
    (left_line,) = left.hypothetical_close_lines
    (right_line,) = right.hypothetical_close_lines
    assert right_line.profit.amount - left_line.profit.amount == expected
    assert swap.context.ledger.balance == plain.context.ledger.balance


# --- S11: 金曜の付与は 1 日分 -----------------------------------------------------------------


def test_s11_a_weekend_hold_gets_only_the_friday_value() -> None:
    """S11: USDJPY 買い 10,000 通貨、金曜 16:00 入場、月曜 10:00 決済。金曜の値（買い）80。

    手計算: 付与 1 回（金曜の終わり）、10,000 ÷ 10,000 × 80 = 80 円。日数を掛けない。週末の
    2 日分は水曜の値（3 日分）に入っている（仮置き 4【決定】）。
    """
    table = _january({date(2023, 1, 13): ("80", "-90"), date(2023, 1, 11): ("240", "-270")})
    plain, swap = _pair(
        FRIDAY_1600,
        _at(2023, 1, 16, 16),
        table,
        overrides={MONDAY_1000 - _FIFTEEN: _TAKE_PROFIT},
        balance=_BALANCE_LONG_10000,
    )
    assert plain.result.status is RunStatus.COMPLETED
    (position,) = _positions(swap)
    assert position.quantity.units == Decimal("10000")
    accruals = _accruals(swap)
    assert [row.rollover_at for row in accruals] == [FRIDAY_ROLLOVER]
    assert accruals[0].amount_account == _jpy("80")
    assert swap.context.ledger.balance - plain.context.ledger.balance == _jpy("80")


# --- S17・S18: 年末年始と、冬時間への戻りをまたぐ付与（D52 §3.4.4） --------------------------


def test_s17_a_new_year_hold_skips_the_closed_trading_day() -> None:
    """S17: USDJPY 買い 10,000 通貨、2019-12-31（火）16:00 入場、2020-01-03（金）10:00 決済
    （ニューヨーク時刻）。カレンダーは `fx_ny17_oanda` 版 1 で、2020-01-01 は取引日単位の休場。

    手計算: 付与 2 回。12-31 の終わり（標準時なので 22:00Z）の値 80 → 80 円、01-02 の終わり
    （22:00Z）の値 240 → 240 円。合計 320 円。01-01 の終わりは数えない（値の版にも行が無い）。
    """
    repo = Path(__file__).resolve().parents[3]
    calendar = load_calendar(repo / "configs" / "calendars" / "fx_ny17_oanda_v1.yaml")
    closed = date(2020, 1, 1)
    values = {date(2019, 12, 31): ("80", "-90"), date(2020, 1, 2): ("240", "-270")}
    rows = _rows(date(2019, 12, 2), date(2020, 1, 31), values=values)
    table = _table([row for row in rows if row.trade_date != closed])
    entry, close = _at(2019, 12, 31, 21), _at(2020, 1, 3, 15)
    plain, swap = _pair(
        entry,
        close + timedelta(hours=1),
        table,
        overrides={close - _FIFTEEN: _TAKE_PROFIT},
        balance=_BALANCE_LONG_10000,
        calendar=calendar,
    )
    _check_two_accruals(
        plain,
        swap,
        entry=entry,
        close=close,
        expected=(
            (_at(2019, 12, 31, 22), "2019-12-31", "80"),
            (_at(2020, 1, 2, 22), "2020-01-02", "240"),
        ),
        total="320",
    )


def test_s18_a_hold_over_the_end_of_daylight_time_moves_the_rollover_by_one_hour() -> None:
    """S18: USDJPY 買い 10,000 通貨、2019-11-01（金）16:00 入場、2019-11-05（火）10:00 決済
    （ニューヨーク時刻）。2019-11-03（日）に冬時間へ戻る。

    手計算: 付与 2 回。11-01 の終わり（夏時間なので 21:00Z）の値 80 → 80 円、11-04 の終わり
    （標準時なので 22:00Z）の値 90 → 90 円。合計 170 円。土曜・日曜の終わりは数えない。
    """
    values = {date(2019, 11, 1): ("80", "-90"), date(2019, 11, 4): ("90", "-100")}
    table = _table(_rows(date(2019, 10, 1), date(2019, 11, 29), values=values))
    entry, close = _at(2019, 11, 1, 20), _at(2019, 11, 5, 15)
    plain, swap = _pair(
        entry,
        close + timedelta(hours=1),
        table,
        overrides={close - _FIFTEEN: _TAKE_PROFIT},
        balance=_BALANCE_LONG_10000,
    )
    _check_two_accruals(
        plain,
        swap,
        entry=entry,
        close=close,
        expected=(
            (_at(2019, 11, 1, 21), "2019-11-01", "80"),
            (_at(2019, 11, 4, 22), "2019-11-04", "90"),
        ),
        total="170",
    )


def _check_two_accruals(
    plain: RunOutput,
    swap: RunOutput,
    *,
    entry: UtcTime,
    close: UtcTime,
    expected: Sequence[tuple[UtcTime, str, str]],
    total: str,
) -> None:
    """買い 10,000 通貨の付与の時刻・値の日付・金額・回数と、決済の後の残高の差を確かめる。"""
    assert plain.result.status is RunStatus.COMPLETED
    assert swap.result.status is RunStatus.COMPLETED
    (position,) = _positions(swap)
    assert position.side is OrderSide.BUY
    assert position.quantity.units == Decimal("10000")
    assert position.opened_at.time == entry
    (closing,) = [
        row
        for row in swap.rows(TraceTable.FILLS)
        if isinstance(row, FillRecord) and row.fill_id == position.close_fill_id
    ]
    assert closing.processed_at.time == close
    accruals = _accruals(swap)
    assert [(row.rollover_at, row.table_date) for row in accruals] == [
        (rollover, day) for rollover, day, _ in expected
    ]
    # 数量 10,000 なので、付与の金額（円）は値と同じ数になる。
    assert [row.value for row in accruals] == [Decimal(value) for _, _, value in expected]
    assert [row.amount_account for row in accruals] == [_jpy(value) for _, _, value in expected]
    assert swap.context.ledger.balance - plain.context.ledger.balance == _jpy(total)
    _same_except_swap(plain, swap)


# --- S13・S14: 値の版の外の日替わり（run の失敗） ---------------------------------------------


def test_a_rollover_before_the_first_date_fails_the_run() -> None:
    """値の版の最初の日より前の付与は失敗（D29 §4.6。S13 の本体は作り方が未選択のテスト）。"""
    table = _table(_rows(date(2023, 1, 11), date(2023, 1, 31)))
    _, swap = _pair(TUESDAY_0900, _at(2023, 1, 11, 12), table)
    assert swap.result.status is RunStatus.FAILED_DATA_ERROR
    assert swap.result.summaries is None
    assert _accruals(swap) == []


def test_s14_a_rollover_after_the_last_date_fails_the_run() -> None:
    """S14: 値の版の最後の日より後の付与は失敗（D29-12【決定】。架空の値で埋めない）。"""
    table = _table(_rows(date(2023, 1, 2), date(2023, 1, 9)))
    _, swap = _pair(TUESDAY_0900, _at(2023, 1, 11, 12), table)
    assert swap.result.status is RunStatus.FAILED_DATA_ERROR
    assert swap.result.summaries is None


def test_a_rollover_with_no_row_for_the_symbol_fails_the_run() -> None:
    """値の版にその通貨ペアの行が無い（期間の中）ときも、値を埋めずに失敗する。"""
    table = _table(_rows(date(2023, 1, 2), date(2023, 1, 31), symbol="EURUSD"))
    _, swap = _pair(TUESDAY_0900, _at(2023, 1, 11, 12), table)
    assert swap.result.status is RunStatus.FAILED_DATA_ERROR


def test_s13_an_unselected_early_period_fails_even_with_rows_for_it() -> None:
    """D29 §4.6 の (1): 2017-01〜2019-03 の作り方が「未選択」の値の版は、その期間の行があっても
    使わず、その期間の日替わりの付与が要る run は失敗する。作り方を選んだ版では付与が付く。

    2019-03-12（火）。夏時間なのでニューヨーク 17 時は UTC 21:00。
    """
    rows = _rows(date(2019, 3, 1), date(2019, 3, 29))
    decision = _at(2019, 3, 12, 9)
    end = _at(2019, 3, 13, 12)
    _, unselected = _pair(decision, end, _table(rows))
    assert unselected.result.status is RunStatus.FAILED_DATA_ERROR
    reason = unselected.manifest.reason
    assert reason is not None and isinstance(reason.detail, DataErrorDetail)
    assert "EARLY_PERIOD_UNSELECTED" in reason.detail.cause
    assert _accruals(unselected) == []
    _, selected = _pair(decision, end, _table(rows, method="R"))
    assert selected.result.status is RunStatus.COMPLETED
    (accrual,) = _accruals(selected)
    assert accrual.rollover_at == _at(2019, 3, 12, 21)
    assert accrual.table_date == "2019-03-12"


def test_the_table_date_is_the_new_york_date_of_the_rollover() -> None:
    """値の版の行の日付は日替わりのニューヨークの暦の日付（D29 §2.3 の K2）。

    エンジンは run の取引カレンダーの時間帯で日付を出すので、run が使うカレンダー（人工の
    カレンダーと、研究の期間・封印の部分の取引カレンダーの設定 版 1・版 2）の時間帯が
    ニューヨークであることをここで固定する。
    """
    new_york = ZoneInfo("America/New_York")
    assert CALENDAR.tz == new_york
    repo = Path(__file__).resolve().parents[3]
    for name in ("fx_ny17_oanda_v1.yaml", "fx_ny17_oanda_v2.yaml"):
        assert load_calendar(repo / "configs" / "calendars" / name).tz == new_york, name
    # 夏時間（UTC 21:00）と標準時（UTC 22:00）のどちらでも、行の日付はニューヨークの日付。
    for rollover in (_at(2019, 3, 12, 21), TUESDAY_ROLLOVER):
        assert rollover.value.astimezone(new_york).hour == 17
    _, swap = _pair(TUESDAY_0900, _at(2023, 1, 11, 12), _january())
    (accrual,) = _accruals(swap)
    assert accrual.table_date == accrual.rollover_at.value.astimezone(new_york).date().isoformat()


# --- S16: 取り直した値の版 --------------------------------------------------------------------


def test_s16_a_refetched_version_keeps_the_research_part_digest_and_runs() -> None:
    """S16: 研究の期間の行が同じで後の日付の行を足した値の版。全体の識別子は違い、研究の期間の
    部分のダイジェストは同じ。S14 で失敗した run が、取り直した値の版では付与まで進む。"""
    research = _rows(date(2023, 12, 1), date(2023, 12, 29))
    first = _table(research)
    # 取り直した原ファイルはハッシュが違う（後の日付の行が足された）。
    refetched = _table([*research, *_rows(date(2024, 1, 2), date(2024, 1, 31))], source="1")
    assert first.ref.version_id != refetched.ref.version_id
    assert first.ref.research_part_digest == refetched.ref.research_part_digest
    # 2024-01-09（火）09:00 UTC 入場・翌日まで。日替わりは 2024-01-09 の 17:00（UTC 22:00）。
    decision = _at(2024, 1, 9, 9)
    _, failed = _pair(decision, _at(2024, 1, 10, 12), first)
    assert failed.result.status is RunStatus.FAILED_DATA_ERROR
    _, ran = _pair(decision, _at(2024, 1, 10, 12), refetched)
    assert ran.result.status is RunStatus.COMPLETED
    (accrual,) = _accruals(ran)
    assert accrual.table_date == "2024-01-09"
    # 研究の期間の部分のダイジェストだけを違えた値の版は別の研究の期間（照合で拒む材料）。
    changed = _table(
        _rows(date(2023, 12, 1), date(2023, 12, 29), values={date(2023, 12, 5): ("11", "-20")})
    )
    assert changed.ref.research_part_digest != first.ref.research_part_digest


# --- 値の版が読めないとき（D29 §4.6 の (4)） --------------------------------------------------


def test_an_unavailable_swap_table_fails_the_run_before_any_decision() -> None:
    """値の版が無い・承認前のときは、run の失敗（`FAILED_DATA_ERROR`）。判断は 1 つも行わない。"""
    table = _january()
    unavailable = SwapTableUnavailable(ref=table.ref, cause="not approved yet")
    output = run_backtest(
        signal_bars=_signal(TUESDAY_0900),
        execution_bars=_execution(TUESDAY_0900, _at(2023, 1, 11, 12)),
        run_interval=Interval(start=TUESDAY_0900, end=_at(2023, 1, 11, 12)),
        swap_table=unavailable,
    )
    assert output.result.status is RunStatus.FAILED_DATA_ERROR
    reason = output.manifest.reason
    assert reason is not None and reason.code is ReasonCode.DATA_ERROR
    assert isinstance(reason.detail, DataErrorDetail)
    assert reason.detail.field == "swap"
    assert "not approved yet" in reason.detail.cause
    assert output.rows(TraceTable.FILLS) == ()
    assert output.rows(TraceTable.LEDGER_SNAPSHOTS) == ()
    assert output.result.swap_assumed_count == 0


_USDJPY = EXECUTION_SERIES.symbol
