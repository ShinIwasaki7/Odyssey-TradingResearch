"""区分ごとの損益と通過件数（D44 実装 PR 3。§3.3 の 5〜9・§5.3・§9 のテスト）。

人工の取引と人工の集計だけを使い、値を手計算と照合する。値はすべて架空で、本物の結果ではない。

- 時間帯（決定 D44-3）: 各市場の現地時刻の窓。夏時間の切り替わりの週（米国が先に夏時間に入る
  2019 年 3 月の 2 週と、英国が先に冬時間に戻る 2019 年 10 月末〜11 月初め）と、窓の端の時刻
  （始まりは含み、終わりは含まない）。
- 曜日（仮置き 6）: 取引日の境目（ニューヨーク 17 時。夏時間でも冬時間でも）と、取引日を終わりの
  日の曜日で呼ぶこと（日曜 17 時〜月曜 17 時は月曜）。
- 区分の表: 件数 29 件と 30 件の境目（件数の守り。決定 D44-4、仮置き 21）、R が決まらない取引の
  扱い、勝率と保有の中央値。
- 通過件数（項目 8）と条件の回数（仮置き 14）: 集計の和、語彙と合わない集計の拒否、判断履歴の
  書き手が書く条件の出力の中身と数え直しの照合。
- 成果物の保存と読み戻し（形式の版 3。版 2 の成果物も読める）、レポートの小見出しの表示。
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
from odyssey_fx.backtest.trace.recorder import TraceTable, flatten_row
from odyssey_fx.common.canonical import digest, encode
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import EvaluationId, FillId, OutputId, PositionId, RunId
from odyssey_fx.common.money import CurrencyCode, Money, Price, Quantity, decimal_from_str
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
from odyssey_fx.evaluation.application.ports import TableReadResult
from odyssey_fx.evaluation.domain.metrics import (
    CATEGORY_KEYS,
    CategoryCount,
    CategoryKind,
    TradeRecord,
    trade_outcome,
    trade_profit,
)
from odyssey_fx.evaluation.domain.trade_diagnostics import (
    TradeDiagnosticRow,
    TradeDiagnosticsReport,
    build_trade_diagnostics,
    diagnostic_row,
    trade_diagnostics_digest,
)
from odyssey_fx.evaluation.domain.trade_excursions import unavailable_excursions
from odyssey_fx.evaluation.domain.trade_funnel import (
    ConditionTally,
    FunnelStatus,
    RunFunnelFacts,
    build_funnel,
    unavailable_funnel,
)
from odyssey_fx.evaluation.domain.trade_segments import (
    SegmentKind,
    SegmentStatus,
    TradingSession,
    TradingWeekday,
    trading_day_weekday,
    trading_session,
    unavailable_segments,
)
from odyssey_fx.evaluation.domain.trade_widths import unavailable_widths
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.marketdata.domain.bar import BarKey
from odyssey_fx.strategy.declarations.refs import OutputRef
from odyssey_fx.strategy.records.payloads import ConditionState, MarketPermission
from odyssey_fx.strategy.records.records import Observation, OutputRecord
from tests.fixtures.synthetic import market

_JPY: Final = CurrencyCode("JPY")
_PHASE: Final = PhaseRank(rank=0, name="EXECUTION_OPEN")
_RUN: Final = RunId(ContentDigest.sha256("ab" * 32))
_CALENDAR: Final = market.calendar()
_FEW: Final = "件数が少ない（30 件未満）"


def _d(text: str) -> Decimal:
    return decimal_from_str(text)


def _at(text: str) -> UtcTime:
    return UtcTime.parse(text)


# --- 時間帯（決定 D44-3）----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        # 米国だけが夏時間に入った週（2019-03-10〜03-31）: ニューヨーク 8:00 は UTC 12:00。
        ("2019-03-08T12:00:00Z", TradingSession.LONDON),  # 金曜。NY 7:00 EST（窓の前）
        ("2019-03-11T12:00:00Z", TradingSession.LONDON_NEW_YORK),  # 月曜。NY 8:00 EDT
        ("2019-03-11T11:59:59Z", TradingSession.LONDON),
        # 英国も夏時間に入った後（2019-03-31〜）: ロンドン 8:00 は UTC 7:00。
        ("2019-03-29T07:00:00Z", TradingSession.OTHER),  # ロンドン 7:00 GMT
        ("2019-04-01T07:00:00Z", TradingSession.LONDON),  # ロンドン 8:00 BST
        # 英国だけが冬時間に戻った週（2019-10-27〜11-03）: ロンドン 16:30 は UTC 16:30。
        ("2019-10-28T15:30:00Z", TradingSession.LONDON_NEW_YORK),  # ロンドン 15:30 GMT
        ("2019-10-28T16:29:59Z", TradingSession.LONDON_NEW_YORK),
        ("2019-10-28T16:30:00Z", TradingSession.NEW_YORK),  # ロンドン 16:30（窓の終わり）
        ("2019-11-04T16:29:59Z", TradingSession.LONDON_NEW_YORK),  # NY 11:29 EST
        # 窓の端: 東京 9:00 JST = UTC 0:00（含む）、15:00 JST = UTC 6:00（含まない）。
        ("2019-07-01T00:00:00Z", TradingSession.TOKYO),
        ("2019-06-30T23:59:59Z", TradingSession.OTHER),
        ("2019-07-01T05:59:59Z", TradingSession.TOKYO),
        ("2019-07-01T06:00:00Z", TradingSession.OTHER),
        # ニューヨーク 17:00 EDT = UTC 21:00（含まない）。
        ("2019-07-01T20:59:59Z", TradingSession.NEW_YORK),
        ("2019-07-01T21:00:00Z", TradingSession.OTHER),
        # ニューヨーク 17:00 EST = UTC 22:00。
        ("2019-01-07T21:59:59Z", TradingSession.NEW_YORK),
        ("2019-01-07T22:00:00Z", TradingSession.OTHER),
    ],
)
def test_the_session_follows_each_markets_local_time(moment: str, expected: TradingSession) -> None:
    assert trading_session(_at(moment)) is expected


# --- 曜日（取引日。ニューヨーク 17 時の区切り。仮置き 6）---------------------------------------


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        ("2019-03-03T22:00:00Z", TradingWeekday.MONDAY),  # 日曜 17:00 EST（週の始まり）
        ("2019-03-04T21:59:59Z", TradingWeekday.MONDAY),  # 月曜 16:59 EST
        ("2019-03-04T22:00:00Z", TradingWeekday.TUESDAY),  # 月曜 17:00 EST（取引日の境目）
        ("2019-03-08T21:59:59Z", TradingWeekday.FRIDAY),
        # 米国の夏時間の切り替わりの週: 境目は UTC 21:00 に動く。
        ("2019-03-11T20:59:59Z", TradingWeekday.MONDAY),  # 月曜 16:59 EDT
        ("2019-03-11T21:00:00Z", TradingWeekday.TUESDAY),  # 月曜 17:00 EDT
        ("2019-03-10T21:00:00Z", TradingWeekday.MONDAY),  # 日曜 17:00 EDT（切り替わりの日）
    ],
)
def test_the_weekday_is_that_of_the_trading_day_ending_at_ny_17(
    moment: str, expected: TradingWeekday
) -> None:
    assert trading_day_weekday(_at(moment), _CALENDAR) is expected


# --- 区分の表（件数の守り）-------------------------------------------------------------------


def _trade(
    seq: int,
    *,
    entry: str = "2019-03-04T12:00:00Z",
    side: OrderSide = OrderSide.BUY,
    cause: CloseCause | None = CloseCause.TAKE_PROFIT,
    realized: str = "700",
    hours: int = 4,
) -> TradeRecord:
    """人工の完了取引 1 件（費用は手数料 100 円だけ。取引損益 = 確定損益 − 100）。"""
    entry_at = _at(entry)
    exit_at = entry_at + timedelta(hours=hours)
    realized_money = Money(_d(realized), _JPY)
    commission = Money(_d("100"), _JPY)
    profit = trade_profit(realized_money, commission)
    return TradeRecord(
        trade_seq=seq,
        position_id=PositionId(seq=seq),
        opportunity_id=None,
        symbol=Symbol("USDJPY"),
        side=side,
        quantity=Quantity(_d("10000")),
        entry_fill_id=FillId(seq=2 * seq - 1),
        entry_price=Price(_d("150.000")),
        entry_at=ProcessingPoint(time=entry_at, phase=_PHASE, sequence=0),
        close_fill_id=FillId(seq=2 * seq),
        exit_price=Price(_d("150.100")),
        exit_at=ProcessingPoint(time=exit_at, phase=_PHASE, sequence=0),
        close_cause=cause,
        realized=realized_money,
        holding=timedelta(hours=hours),
        outcome=trade_outcome(profit),
        entry_commission=commission,
        entry_slippage_in_price=Money(_d("0"), _JPY),
        entry_spread_in_price=Money(_d("0"), _JPY),
        close_commission=Money(_d("0"), _JPY),
        close_slippage_in_price=Money(_d("0"), _JPY),
        close_spread_in_price=Money(_d("0"), _JPY),
        trade_profit=profit,
        swap_total=None,
        swap_accrual_count=None,
        swap_assumed_count=None,
    )


def _row(trade: TradeRecord, *, risk: str | None = "5000") -> TradeDiagnosticRow:
    side_stop = "149.500" if trade.side is OrderSide.BUY else "150.500"
    return diagnostic_row(
        fold_index=0,
        run_id=_RUN,
        trade=trade,
        risk=None if risk is None else Money(_d(risk), _JPY),
        initial_stop=Price(_d(side_stop)),
    )


def _table(rows: list[TradeDiagnosticRow], kind: SegmentKind) -> dict[str, Any]:
    segments = stage._segments(rows, _CALENDAR)
    assert segments.status is SegmentStatus.AVAILABLE, segments.reason
    assert segments.tables is not None
    (table,) = [table for table in segments.tables if table.kind is kind]
    return {row.key: row for row in table.rows}


def test_29_trades_in_a_segment_show_only_counts_and_30_show_the_values() -> None:
    """ロンドンの 29 件（取引損益 600 円）と、重なりの 30 件（勝ち 20 件 600 円・負け 10 件）。

    負けの取引損益は −400 円。

    手計算: 重なりの合計 = 20 × 600 + 10 ×（−400）= 8,000 円。平均（R）= 8,000 ÷ 30 ÷ 5,000
    = 0.0533…。勝率 = 20 ÷ 30。
    """
    london = [_row(_trade(seq, entry="2019-03-04T10:00:00Z")) for seq in range(1, 30)]
    overlap = [
        _row(_trade(seq, entry="2019-03-04T14:00:00Z", realized="700" if seq % 3 else "-300"))
        for seq in range(30, 60)
    ]
    table = _table(london + overlap, SegmentKind.SESSION)
    few = table[TradingSession.LONDON.value]
    assert few.trade_count == 29 and few.r_count == 29
    assert few.total is None and few.mean_r is None and few.win_rate is None
    shown = table[TradingSession.LONDON_NEW_YORK.value]
    assert shown.trade_count == 30
    assert shown.total == Money(_d("8000"), _JPY)
    assert shown.mean_r is not None and abs(shown.mean_r - _d("8000") / 30 / 5000) < _d("1e-20")
    assert shown.win_rate == _d("20") / _d("30")
    # 4 つの表は同じ列（設計の改訂: 人間の決定 2026-12-17）。保有は 4 時間 = 14,400 秒。
    assert shown.median_holding_seconds == _d("14400")
    assert table[TradingSession.TOKYO.value].trade_count == 0


def test_the_r_mean_is_guarded_by_the_trades_whose_r_is_decided() -> None:
    """30 件のうち 1 件の R が決まらない: 合計と勝率は出し、平均（R）は出さない。"""
    rows = [_row(_trade(seq), risk=None if seq == 1 else "5000") for seq in range(1, 31)]
    row = _table(rows, SegmentKind.SIDE)[OrderSide.BUY.value]
    assert row.trade_count == 30 and row.r_count == 29
    assert row.total == Money(_d("18000"), _JPY)
    assert row.mean_r is None
    assert row.win_rate == _d("1")


def test_the_close_cause_table_has_the_median_holding_and_a_row_without_cause() -> None:
    """ストップロス 30 件の保有は 1〜30 時間（中央値 15.5 時間 = 55,800 秒）。原因なし 2 件。"""
    rows = [
        _row(_trade(seq, cause=CloseCause.STOP_LOSS, realized="-300", hours=seq))
        for seq in range(1, 31)
    ] + [_row(_trade(seq, cause=None)) for seq in range(31, 33)]
    table = _table(rows, SegmentKind.CLOSE_CAUSE)
    assert list(table) == ["STOP_LOSS", "TAKE_PROFIT", "STRATEGY_EXIT", "EMERGENCY", "NOT_RECORDED"]
    stop = table["STOP_LOSS"]
    assert stop.median_holding_seconds == _d("55800")
    assert stop.win_rate == _d("0")  # 4 つの表は同じ列。30 件とも負け
    assert table["NOT_RECORDED"].trade_count == 2


def test_the_weekday_table_counts_the_trading_day_of_the_entry() -> None:
    rows = [
        _row(_trade(1, entry="2019-03-04T21:59:00Z")),  # 月曜 16:59 EST → 月
        _row(_trade(2, entry="2019-03-04T22:00:00Z")),  # 月曜 17:00 EST → 火
        _row(_trade(3, entry="2019-03-03T22:30:00Z")),  # 日曜 17:30 EST → 月
    ]
    table = _table(rows, SegmentKind.WEEKDAY)
    assert table["MONDAY"].trade_count == 2
    assert table["TUESDAY"].trade_count == 1
    assert table["SUNDAY"].trade_count == 0


def test_segments_without_a_calendar_are_unavailable_and_say_why() -> None:
    segments = stage._segments([_row(_trade(1))], None)
    assert segments.status is SegmentStatus.UNAVAILABLE
    assert "取引カレンダー" in (segments.reason or "")


# --- 通過件数と条件の回数（項目 8、仮置き 14）--------------------------------------------------


def _categories(**counts: int) -> tuple[CategoryCount, ...]:
    """通過件数の 3 つの集計の全部の鍵（指定の無い鍵は 0 件）。"""
    rows: list[CategoryCount] = []
    for kind in (
        CategoryKind.EVALUATION_REQUEST_FINAL_OUTCOME,
        CategoryKind.OPPORTUNITY_TERMINAL_REASON,
        CategoryKind.ENTRY_REJECTION_REASON,
    ):
        prefix = kind.value[:3]
        rows.extend(
            CategoryCount(category=kind, key=key, count=counts.get(f"{prefix}_{key}", 0))
            for key in CATEGORY_KEYS[kind]
        )
    rows.append(CategoryCount(category=CategoryKind.CLOSE_CAUSE, key="STOP_LOSS", count=9))
    return tuple(rows)


def _facts(
    *, evaluated: int, accepted: int, expired: int, rejected: int, filled: int, closed: int
) -> RunFunnelFacts:
    return RunFunnelFacts(
        categories=_categories(
            EVA_EVALUATED=evaluated,
            EVA_SKIPPED=2,
            OPP_FULFILLED_BY_ORDER_ACCEPTANCE=accepted,
            OPP_EXPIRED=expired,
            OPP_ORDER_ATTEMPT_REJECTED=rejected,
            ENT_RISK=rejected,
        ),
        filled_entries=filled,
        closed_trades=closed,
        conditions=(ConditionTally("h4_trend.condition", evaluated, evaluated // 4),),
    )


def test_the_funnel_sums_the_runs_of_the_variant() -> None:
    funnel = build_funnel(
        [
            _facts(evaluated=100, accepted=5, expired=20, rejected=1, filled=5, closed=4),
            _facts(evaluated=60, accepted=3, expired=10, rejected=0, filled=3, closed=3),
        ]
    )
    assert funnel.status is FunnelStatus.AVAILABLE
    assert funnel.run_count == 2
    assert funnel.evaluated == 160
    assert funnel.opportunities == 5 + 20 + 1 + 3 + 10
    assert funnel.accepted == 8
    assert (funnel.filled_entries, funnel.closed_trades) == (8, 7)
    assert [(item.key, item.count) for item in funnel.entry_rejections][0] == ("RISK", 1)
    assert funnel.conditions is not None
    (condition,) = funnel.conditions.rows
    assert (condition.evaluated, condition.satisfied) == (160, 25 + 15)
    assert condition.satisfied_share == _d("40") / _d("160")


def test_the_condition_share_needs_30_evaluations() -> None:
    funnel = build_funnel(
        [_facts(evaluated=29, accepted=0, expired=0, rejected=0, filled=0, closed=0)]
    )
    assert funnel.conditions is not None
    assert funnel.conditions.rows[0].satisfied_share is None


def test_a_run_whose_counts_miss_a_key_of_the_vocabulary_is_refused() -> None:
    facts = _facts(evaluated=1, accepted=0, expired=0, rejected=0, filled=0, closed=0)
    broken = replace(facts, categories=facts.categories[1:])
    with pytest.raises(KernelValueError, match="once for each"):
        build_funnel([broken])


def test_unreadable_condition_outputs_leave_only_the_conditions_unavailable() -> None:
    facts = _facts(evaluated=1, accepted=0, expired=0, rejected=0, filled=0, closed=0)
    funnel = build_funnel([replace(facts, conditions="試験の理由")])
    assert funnel.status is FunnelStatus.AVAILABLE
    assert funnel.conditions is not None
    assert funnel.conditions.status is FunnelStatus.UNAVAILABLE
    assert funnel.conditions.reason == "試験の理由"


def _output(name: str, output: str, payload: object, seq: int) -> dict[str, object]:
    record = OutputRecord(
        output_id=OutputId(seq=seq),
        evaluation_id=EvaluationId(seq=seq),
        producer=OutputRef(instance_id=name, output_name=output),
        decision_time=_at("2019-03-04T12:00:00Z"),
        available_at=_at("2019-03-04T12:00:00Z"),
        sequence=0,
        payload=payload,
    )
    return flatten_row(record)


class _Outputs:
    """判断履歴の書き手が書く形の表 1 の行を返す読み出し（`read_table` だけ）。"""

    def __init__(self, rows: list[dict[str, object]] | None) -> None:
        self.rows = rows

    def read_table(self, run_id: RunId, table: TraceTable, columns: Any) -> TableReadResult:
        assert table is TraceTable.OUTPUTS
        if self.rows is None:
            return TableReadResult(table=table, table_present=False)
        names = [spec.column for spec in columns]
        return TableReadResult(
            table=table,
            table_present=True,
            rows=tuple(
                tuple(None if row[name] is None else str(row[name]) for name in names)
                for row in self.rows
            ),
        )


def test_the_condition_outputs_written_by_the_recorder_are_recounted() -> None:
    """判断履歴の書き手（`flatten_row`）が書く条件の出力の中身を、数え直しが条件として読む。

    条件の成否（`ConditionState`。市場の観測の包み `Observation` に入ったものも）だけを数え、ほかの
    出力（取引許可・価格・包みに入った価格）は数えない。
    """

    def observed(value: object) -> Observation[object]:
        start = _at("2019-03-04T08:00:00Z")
        return Observation(
            value=value,
            subject=BarKey(series=market.series(timeframe_id="4h_ny17"), bar_start=start),
            observation_interval=Interval(start, _at("2019-03-04T12:00:00Z")),
            freshness_time=_at("2019-03-04T12:00:00Z"),
        )

    rows = [
        _output("h4_trend", "condition", observed(ConditionState(satisfied=True)), 1),
        _output("h4_trend", "condition", observed(ConditionState(satisfied=False)), 2),
        _output("h4_trend", "condition", ConditionState(satisfied=True), 3),
        _output("h1_wave", "valid", ConditionState(satisfied=False), 4),
        _output("permit", "permission", MarketPermission(allow_long=True, allow_short=False), 5),
        _output("stop", "level", Price(_d("150.1")), 6),
        _output("stop", "observed", observed(Price(_d("150.1"))), 7),
    ]
    assert '"value":{"satisfied":true}' in str(rows[0]["payload"])
    assert {row["producer_instance_id"] for row in rows} >= {"h4_trend", "h1_wave"}
    found = stage.condition_tallies(_Outputs(rows), _RUN)  # type: ignore[arg-type]
    assert found == (
        ConditionTally("h1_wave.valid", evaluated=1, satisfied=0),
        ConditionTally("h4_trend.condition", evaluated=3, satisfied=2),
    )
    missing = stage.condition_tallies(_Outputs(None), _RUN)  # type: ignore[arg-type]
    assert isinstance(missing, str) and "表そのもの" in missing
    broken = [{**rows[0], "payload": '{"satisfied":tru'}]
    unread = stage.condition_tallies(_Outputs(broken), _RUN)  # type: ignore[arg-type]
    assert isinstance(unread, str) and "中身を読めない" in unread


class _BrokenOutputs:
    """表 1 のファイルが壊れている・読む権限が無い読み出し（保存先の例外を送出する）。"""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def read_table(self, run_id: RunId, table: TraceTable, columns: Any) -> TableReadResult:
        raise self.error


@pytest.mark.parametrize(
    "error", [PermissionError(13, "Permission denied"), RuntimeError("壊れた Parquet（試験）")]
)
def test_an_unreadable_output_table_makes_only_the_conditions_unavailable(
    error: Exception,
) -> None:
    """表 1 の読み出しが例外で失敗しても実験は止めず、条件の回数だけを「出せない」にする。"""
    found = stage.condition_tallies(_BrokenOutputs(error), _RUN)  # type: ignore[arg-type]
    assert isinstance(found, str) and type(error).__name__ in found
    facts = _facts(evaluated=1, accepted=0, expired=0, rejected=0, filled=0, closed=0)
    funnel = build_funnel([replace(facts, conditions=found)])
    assert funnel.status is FunnelStatus.AVAILABLE
    assert funnel.conditions is not None
    assert funnel.conditions.status is FunnelStatus.UNAVAILABLE


# --- 成果物と表示 ---------------------------------------------------------------------------


def _report(count: int = 3, *, funnel_closed: int | None = None) -> TradeDiagnosticsReport:
    rows = [
        _row(_trade(seq, entry="2019-03-04T14:00:00Z", realized="700" if seq % 2 else "-300"))
        for seq in range(1, count + 1)
    ]
    closed = count if funnel_closed is None else funnel_closed
    funnel = build_funnel(
        [
            _facts(
                evaluated=200,
                accepted=closed + 1,
                expired=7,
                rejected=1,
                filled=closed + 1,
                closed=closed,
            )
        ]
    )
    return build_trade_diagnostics(
        variant=Variant.STANDARD,
        folds=(0,),
        trades=rows,
        excursions=unavailable_excursions("試験: 1 分足を読まない"),
        segments=stage._segments(rows, _CALENDAR),
        funnel=funnel,
        widths=unavailable_widths("試験: 1 分足を読まない"),
    )


def test_the_report_holds_segments_and_funnel_consistent_with_item_1() -> None:
    report = _report()
    assert report.schema_version == 4
    assert report.segments is not None and report.segments.status is SegmentStatus.AVAILABLE
    other = stage._segments(list(report.trades[:-1]), _CALENDAR)
    with pytest.raises(KernelValueError, match="same trades"):
        replace(report, segments=other)
    with pytest.raises(KernelValueError, match="closed trades"):
        _report(funnel_closed=2)
    with pytest.raises(KernelValueError, match="carries the segments"):
        replace(report, segments=None)
    with pytest.raises(KernelValueError, match="no segments nor funnel"):
        replace(report, schema_version=2, diagnostics_version=1, widths=None)
    assert trade_diagnostics_digest(report) == digest(report)


def _store(tmp_path: Path) -> FileSystemExperimentStore:
    return FileSystemExperimentStore(
        root=tmp_path,
        experiment_name="segments",
        experiment_version=1,
        identity_of=lambda manifest: manifest.experiment_id,
    )


@pytest.mark.parametrize("unavailable", [False, True])
def test_the_report_round_trips_with_segments_and_funnel(tmp_path: Path, unavailable: bool) -> None:
    store = _store(tmp_path)
    report = _report(30)
    if unavailable:
        report = replace(
            report,
            segments=unavailable_segments("取引日が決まらない（試験）"),
            funnel=unavailable_funnel("集計が読めない（試験）"),
        )
    store.write_trade_diagnostics(report)
    read = read_trade_diagnostics(store.directory, Variant.STANDARD)
    assert read == report
    assert trade_diagnostics_digest(read) == digest(report)


def test_a_schema_2_report_of_implementation_pr_2_is_still_read(tmp_path: Path) -> None:
    """実装 PR 2 のコードが書いた成果物（形式の版 2。`segments`・`funnel` が無い）を読める。"""
    store = _store(tmp_path)
    payload = json.loads(encode(_report()))
    del payload["segments"]
    del payload["funnel"]
    del payload["widths"]
    payload["schema_version"] = 2
    payload["diagnostics_version"] = 1
    path = search_directory(store.directory) / "trade_diagnostics_standard.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode(payload))
    read = read_trade_diagnostics(store.directory, Variant.STANDARD)
    assert read is not None and read.schema_version == 2
    assert read.segments is None and read.funnel is None
    assert trade_diagnostics_digest(read) == digest(payload)
    payload["segments"] = None
    path.write_bytes(encode(payload))
    with pytest.raises(KernelValueError, match="not a valid trade diagnostics report"):
        read_trade_diagnostics(store.directory, Variant.STANDARD)


def _lines(report: TradeDiagnosticsReport) -> str:
    inputs: Any = SimpleNamespace(stopped=False, trade_diagnostics=report)
    return "\n".join(search_report._trade_diagnostics_lines(inputs))


def test_the_subsection_shows_items_5_to_9_after_items_2_to_4() -> None:
    text = _lines(_report())
    tail = text.split("##### 2・3. 最大含み益（MFE）と最大含み損（MAE）")[1]
    headings = [
        "##### 5. 時間帯ごとの損益",
        "##### 6. 決済の理由ごとの損益",
        "##### 7. 売買の向きごとの損益",
        "##### 8. 取引機会から約定までの通過件数",
        "##### 9. 曜日ごとの損益",
    ]
    positions = [tail.index(heading) for heading in headings]
    assert positions == sorted(positions)
    header = "| 件数 | 合計（円） | 平均（R） | 勝率 | 保有時間の中央値 |"
    assert tail.count(header) == 4
    assert f"| ロンドン・ニューヨークの重なり | 3 | {_FEW} | {_FEW} | {_FEW} | {_FEW} |" in tail
    assert f"| 利確 | 3 | {_FEW} | {_FEW} | {_FEW} | {_FEW} |" in tail
    assert f"| 月 | 3 | {_FEW} | {_FEW} | {_FEW} | {_FEW} |" in tail
    assert "原因の記録なし" not in tail  # 0 件なら行を出さない
    assert "| 土 |" not in tail and "| 月 | 3 |" in tail
    assert "並べた区分は計 16 個（時間帯 5・決済の理由 4・向き 2・曜日 5）" in tail
    assert "| 評価された回数 | 200 |" in tail
    assert "| 取引機会ができた | 12 | run の終わり 0・期限切れ 7・" in tail
    assert "| 注文が受け付けられた | 4 | 受け付けられたが約定しなかった" in tail
    assert "| 完了取引 | 3 |  |" in tail
    assert "| `h4_trend.condition` | 200 | 50 | 25.0% |" in tail


def test_the_subsection_shows_the_values_of_30_trades() -> None:
    """30 件（勝ち 15 件 600 円・負け 15 件 −400 円）: 合計 3,000 円、平均 0.02 R、勝率 50%。"""
    text = _lines(_report(30))
    assert "| ロンドン・ニューヨークの重なり | 30 | 3000 | 0.02 | 50.0% | 4時間 |" in text
    assert "| 利確 | 30 | 3000 | 0.02 | 50.0% | 4時間 |" in text
    assert "| 買い | 30 | 3000 | 0.02 | 50.0% | 4時間 |" in text
    assert "| 月 | 30 | 3000 | 0.02 | 50.0% | 4時間 |" in text


def test_the_subsection_says_why_the_segments_are_missing() -> None:
    report = _report()
    gone = replace(
        report,
        segments=unavailable_segments("取引日が決まらない（試験）"),
        funnel=unavailable_funnel("集計が読めない（試験）"),
    )
    text = _lines(gone)
    assert text.count("区分ごとの損益を出せない: 取引日が決まらない（試験）") == 4
    assert "通過件数を出せない: 集計が読めない（試験）" in text
    old = replace(
        report, schema_version=2, diagnostics_version=1, segments=None, funnel=None, widths=None
    )
    assert "取引の診断の実装 PR 3 より前に実行した版" in _lines(old)
