"""4 時間足（`4h_ny17`）を入力にした戦略の通し（D36 §6。実装 PR 4 の前半 4a）。

4 時間足を本物の戦略で使うのは初めて（D36 §2 の事実 5）。研究の経路と同じ作り方（人工の 1 分足 →
本番の受入れ `build_mt5_pending` で 15 分足・1 時間足・4 時間足・日足を 1 分足から直接作る。
D03 §15.4）で snapshot を作り、本番の部品（as-of ビュー・公開フィード・`RunBacktest`）で
4 時間足・1 時間足・15 分足を使う人工の戦略（`tests/fixtures/strategy/h4_path.py`）を通す。

D36 §6 の表の項目との対応（覚える部品・ダウ理論のトレンドに依る部分は後半 4b の範囲）:

- 2 確定の時刻: 4 時間足が NY 17・21・1・5・9・13 時に確定し、その時刻に 1 時間足・15 分足も
  確定する。
- 3 同じ判断時点の順番: 4 時間足の確定の判断時点で、15 分足の部品と 1 時間足の手仕舞いの部品が
  新しい判定を読む。
- 4 作りかけの足を読まない: 4 時間足の途中の 15 分足・1 時間足の判断は、前に確定した 4 時間足の
  判定を読む。
- 5 夏時間の切替週: 切替は週末の休場の中にあり、3 時間・5 時間の足は現れない。区切りの UTC が
  1 時間ずれ、窓の本数は正しい。
- 6 週の始まりと休場: 週明けの最初の 4 時間足、休場をまたぐ窓で足が正しく並ぶ。記録の無い
  4 時間足は作られず、窓から出るまで見送る。
- 7 実験の経路（run の部分）: run の始まりの前の足で 4 時間足の窓が満ち、run の最初の 4 時間足の
  確定から判定が出る。
- 9 手仕舞い: 4 時間足の区切りと重なる 1 時間足の確定で全数量決済が出て、同じ判断時点の受付に
  回り、次の執行足の始値で約定する。
- （遅延）: 4 時間足の公開が遅れると、下位足の判断は公開の前に 4 時間足の新しい判定を使わない
  （先読みなし）。

カード → 事前登録 → `experiment run` の経路と道具（図・読み戻し）は
`tests/integration/app/test_h4_research_path.py`。

値はすべて人工（D36 §7）。
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from odyssey_fx.backtest.trace.recorder import (
    CompositeRow,
    HistoryResetRow,
    TraceTable,
    flatten_row,
)
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.ids import IdAllocator, RunId
from odyssey_fx.common.reason import MissingInputReason
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.application.acceptance import PendingSnapshot
from odyssey_fx.marketdata.application.asof import AsOfView, BarsWindow
from odyssey_fx.marketdata.domain.bar import Bar, ProvenanceKind
from odyssey_fx.marketdata.domain.integrity import CheckKind
from odyssey_fx.marketdata.domain.schedule import DelayScenario, FixedSeriesDelay, SeriesSchedule
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.compiler.compiled import CompileSucceeded
from odyssey_fx.strategy.compiler.validate import compile_strategy
from odyssey_fx.strategy.records.payloads import (
    ClosePosition,
    ConditionState,
    MarketPermission,
)
from odyssey_fx.strategy.records.records import Observation, OutputRecord
from odyssey_fx.strategy.runtime.evaluator import StrategyEvaluator
from odyssey_fx.strategy.runtime.requests import (
    Evaluated,
    EvaluationRecord,
    Skipped,
    Waiting,
)
from tests.fixtures.mt5 import market as m5
from tests.fixtures.mt5.run import Mt5RunOutput, run_mt5
from tests.fixtures.strategy import h4_path as hp
from tests.fixtures.strategy.fakes import CollectingSink, FakeContextView
from tests.fixtures.strategy.runtime_harness import asof_view, batches
from tests.fixtures.synthetic import market

CALENDAR = market.calendar()
NEW_YORK = ZoneInfo("America/New_York")
H4 = market.series(market.USDJPY, "4h_ny17")
H1 = market.series(market.USDJPY, "1h")
M15 = market.series(market.USDJPY, "15m")

#: 時間足の定義（コンパイルの引数）。
TIMEFRAMES = {definition.ref: definition for definition in market.TIMEFRAME_DEFS.values()}

#: NY の現地時刻での 4 時間足の区切り（D03 §3.2）。
NY_ANCHOR_HOURS = frozenset({17, 21, 1, 5, 9, 13})

#: 4 時間足が下がった水準で確定する時刻（`DROP_BAR` の終わり）。
DROP_CLOSE = hp.DROP_BAR + timedelta(hours=4)


def _t(text: str) -> UtcTime:
    return UtcTime.parse(text)


@dataclass(frozen=True, slots=True)
class _Built:
    pending: PendingSnapshot
    output: Mt5RunOutput


def _build(
    root: Path,
    *,
    data: Interval = hp.DATA,
    run: Interval = hp.RUN,
    months: tuple[tuple[int, int], ...] = ((2026, 1),),
    prices: Mapping[UtcTime, tuple[str, str, str, str]] | None = None,
    unrecorded: tuple[Interval, ...] = (),
    coverage: tuple[str, str] | None = None,
) -> _Built:
    table = m5.write_rule_files(root, coverage=coverage)
    rows = m5.minute_rows(CALENDAR, data, prices=prices, unrecorded=unrecorded)
    specs = [m5.MonthSpec(year, month, rows) for year, month in months]
    pending = m5.build_pending(CALENDAR, table, specs)
    output = run_mt5(m5.readable(pending), pending, CALENDAR, run, root, definition=hp.definition())
    return _Built(pending=pending, output=output)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> _Built:
    """基本の run（欠けも遅れも無い。`DROP_BAR` の確定で手仕舞う）。"""
    return _build(tmp_path_factory.mktemp("h4_base"), prices=hp.minute_prices(CALENDAR))


#: 記録の無い 4 時間足 1 本（金曜 01:00〜05:00 NY）と、部分観測の 4 時間足を作る 30 分の無記録。
NO_RECORD_BAR = Interval(start=_t("2026-01-09T06:00:00Z"), end=_t("2026-01-09T10:00:00Z"))
PARTIAL_HOLE = Interval(start=_t("2026-01-13T11:00:00Z"), end=_t("2026-01-13T11:30:00Z"))


@pytest.fixture(scope="module")
def gap(tmp_path_factory: pytest.TempPathFactory) -> _Built:
    """記録の無い 4 時間足 1 本と、部分観測の 4 時間足 1 本を含む run。"""
    return _build(
        tmp_path_factory.mktemp("h4_gap"),
        prices=hp.minute_prices(CALENDAR),
        unrecorded=(NO_RECORD_BAR, PARTIAL_HOLE),
    )


#: 夏時間の切替（2026-03-08 02:00 NY）をはさむ区間。価格は既定の人工の 4 値。
DST_DATA = Interval(start=_t("2026-03-01T22:00:00Z"), end=_t("2026-03-11T21:00:00Z"))
DST_RUN = Interval(start=_t("2026-03-04T00:00:00Z"), end=_t("2026-03-11T00:00:00Z"))


@pytest.fixture(scope="module")
def dst(tmp_path_factory: pytest.TempPathFactory) -> _Built:
    return _build(
        tmp_path_factory.mktemp("h4_dst"),
        data=DST_DATA,
        run=DST_RUN,
        months=((2026, 3),),
        coverage=("2026-02-28", "2026-04-01"),
    )


# --- 読む補助 ---------------------------------------------------------------------------


def _bars(pending: PendingSnapshot, series: SeriesId) -> list[Bar]:
    found = [
        bar
        for partition, bars in pending.partition_bars.items()
        if partition.series == series
        for bar in bars
    ]
    return sorted(found, key=lambda bar: bar.bar_start.value)


def _view(pending: PendingSnapshot) -> AsOfView:
    """run と同じ形の as-of ビュー（`tests/fixtures/mt5/run.py` と同じ組み立て）。"""
    partition_bars = dict(pending.partition_bars)
    schedules = {
        partition.series: SeriesSchedule(
            series=partition.series,
            timeframe_def=m5.TIMEFRAME_DEFS[partition.series.timeframe.id],
            calendar=CALENDAR,
        )
        for partition in partition_bars
    }
    return AsOfView(
        snapshot=m5.readable(pending),
        allowed_partitions=frozenset(partition_bars),
        schedules=schedules,
        partition_bars=partition_bars,
    )


def _evaluations(output: Mt5RunOutput, instance_id: str) -> list[EvaluationRecord]:
    found: list[EvaluationRecord] = []
    for row in output.rows(TraceTable.EVALUATIONS):
        record = row.primary if isinstance(row, CompositeRow) else row
        if isinstance(record, EvaluationRecord) and record.instance_id == instance_id:
            found.append(record)
    return sorted(found, key=lambda record: record.decision_time.value)


def _records(output: Mt5RunOutput, instance_id: str) -> Iterator[OutputRecord[object]]:
    for record in output.rows(TraceTable.OUTPUTS):
        if isinstance(record, OutputRecord) and record.producer.instance_id == instance_id:
            yield record


def _observed(output: Mt5RunOutput, instance_id: str) -> dict[UtcTime, Observation[object]]:
    """値の出力（観測の包み）を判断時点で引く。"""
    found: dict[UtcTime, Observation[object]] = {}
    for record in _records(output, instance_id):
        assert isinstance(record.payload, Observation), record
        found[record.decision_time] = record.payload
    return found


def _actions(output: Mt5RunOutput, instance_id: str) -> dict[UtcTime, object]:
    return {record.decision_time: record.payload for record in _records(output, instance_id)}


def _closes_in(bars: list[Bar], interval: Interval) -> list[UtcTime]:
    """`interval` の中（始まりを含まず終わりを含む）で確定する足の終わり。"""
    return [bar.bar_end for bar in bars if interval.start < bar.bar_end <= interval.end]


# --- D36 §6 の 2: 確定の時刻 ------------------------------------------------------------


def test_the_4h_bars_are_built_from_minutes_and_close_at_the_new_york_anchors(
    built: _Built,
) -> None:
    """1 分足から直接作った 4 時間足が、NY 17・21・1・5・9・13 時に確定する（D03 §15.4）。"""
    h4 = _bars(built.pending, H4)
    assert h4, "4 時間足が snapshot に無い"
    for bar in h4:
        assert bar.provenance.kind is ProvenanceKind.AGGREGATED
        assert bar.provenance.source_ref == str(market.series(market.USDJPY, "1m"))
        assert bar.bar_end - bar.bar_start == timedelta(hours=4)
        assert bar.available_at == bar.bar_end
        assert bar.bar_end.value.astimezone(NEW_YORK).hour in NY_ANCHOR_HOURS
        assert bar.coverage is not None and bar.coverage.recorded_minutes == 240
    # 週の最初の 4 時間足は日曜の NY 17 時に始まり、最後の足は金曜の NY 17 時に確定する。
    assert h4[0].bar_start == _t("2026-01-04T22:00:00Z")
    week_ends = [bar.bar_end for bar in h4 if bar.bar_end.value.weekday() == 4]
    assert max(week_ends) == _t("2026-01-09T22:00:00Z")


def test_the_1h_and_15m_bars_also_close_at_every_4h_close(built: _Built) -> None:
    """4 時間足の区切りは 1 時間足・15 分足の区切りと重なる（D36 §2 の事実 5）。"""
    h1_ends = {bar.bar_end for bar in _bars(built.pending, H1)}
    m15_ends = {bar.bar_end for bar in _bars(built.pending, M15)}
    for bar in _bars(built.pending, H4):
        assert bar.bar_end in h1_ends
        assert bar.bar_end in m15_ends


def test_the_4h_parts_are_evaluated_exactly_at_the_4h_closes_of_the_run(built: _Built) -> None:
    """4 時間足の部品は 4 時間足の確定の時刻にだけ動く。1 時間足・15 分足の部品も同じ時刻に動く。"""
    closes = _closes_in(_bars(built.pending, H4), hp.RUN)
    assert [record.decision_time for record in _evaluations(built.output, "h4_ema")] == closes
    h1_times = {record.decision_time for record in _evaluations(built.output, "h1_atr")}
    m15_times = {record.decision_time for record in _evaluations(built.output, "m15_high")}
    assert set(closes) <= h1_times
    assert set(closes) <= m15_times


# --- D36 §6 の 7（run の部分）: 準備 -------------------------------------------------------


def test_the_4h_window_is_filled_by_bars_before_the_run_start(built: _Built) -> None:
    """窓 12 本（48 時間）は run の前の足で満ち、run の最初の 4 時間足の確定から判定が出る。"""
    first = _evaluations(built.output, "h4_ema")[0]
    assert first.decision_time == _t("2026-01-07T02:00:00Z")
    assert isinstance(first.outcome, Evaluated)
    assert all(
        isinstance(record.outcome, Evaluated) for record in _evaluations(built.output, "h4_ema")
    )
    up = _observed(built.output, "h4_up")
    assert up[first.decision_time].value == ConditionState(satisfied=True)


# --- D36 §6 の 3・4: 同じ判断時点の順番と、作りかけの足 --------------------------------------


def test_lower_timeframes_read_the_new_4h_judgement_at_a_shared_close(built: _Built) -> None:
    """4 時間足の確定の判断時点では、4 時間足の部品が先に動き、15 分足の部品が新しい判定を読む。

    取引の許可（15 分足）の出力の鮮度は、読んだ 4 時間足の判定の鮮度（その足の終わり）である。
    """
    permissions = _observed(built.output, "market_state")
    up = _observed(built.output, "h4_up")
    closes = _closes_in(_bars(built.pending, H4), hp.RUN)
    for close in closes:
        assert close in up, close
        assert permissions[close].freshness_time == close, close
        allowed = permissions[close].value
        assert isinstance(allowed, MarketPermission)
        condition = up[close].value
        assert isinstance(condition, ConditionState)
        assert allowed.allow_long is condition.satisfied, close


def test_lower_timeframes_inside_a_4h_bar_read_the_previous_close(built: _Built) -> None:
    """4 時間足の途中の 15 分足の判断は、前に確定した 4 時間足の判定を読む（作りかけは読まない）。

    途中の判断の出力の鮮度は、いつもその時点より前の最後の 4 時間足の確定の時刻である。
    """
    closes = _closes_in(_bars(built.pending, H4), hp.RUN)
    permissions = _observed(built.output, "market_state")
    checked = 0
    for moment, observation in permissions.items():
        if moment in closes:
            continue
        previous = max(close for close in closes if close < moment)
        assert observation.freshness_time == previous, moment
        checked += 1
    assert checked > 100


def test_the_drop_inside_a_4h_bar_is_not_read_before_the_4h_close(built: _Built) -> None:
    """`DROP_BAR` の最初の分から 1 時間足・15 分足は下がるが、4 時間足の確定まで判定は変わらない。

    下がった 1 時間足が確定する 03:00・04:00・05:00 の手仕舞いの部品は全数量決済を出さず、
    15 分足の取引の許可は買いを許したまま。4 時間足が確定する 06:00 にそろって変わる。
    """
    h1 = {bar.bar_end: bar for bar in _bars(built.pending, H1)}
    before = h1[hp.DROP_BAR].close
    for hour in (3, 4, 5):
        moment = hp.DROP_BAR + timedelta(hours=hour - 2)
        assert h1[moment].close < before, moment
    exits = _actions(built.output, "exit")
    permissions = _observed(built.output, "market_state")
    inside = Interval(start=hp.DROP_BAR, end=DROP_CLOSE)
    for moment, action in exits.items():
        if inside.start < moment < inside.end:
            assert not isinstance(action, ClosePosition), moment
    for moment, observation in permissions.items():
        if inside.start < moment < inside.end:
            assert observation.value == MarketPermission(allow_long=True, allow_short=False)
    assert _observed(built.output, "h4_up")[DROP_CLOSE].value == ConditionState(satisfied=False)
    assert permissions[DROP_CLOSE].value == MarketPermission(allow_long=False, allow_short=False)
    assert exits[DROP_CLOSE] == ClosePosition()


# --- D36 §6 の 9: 手仕舞いの経路 -------------------------------------------------------------


def test_the_exit_at_the_4h_close_is_admitted_at_once_and_fills_at_the_next_open(
    built: _Built,
) -> None:
    """全数量決済は同じ判断時点の受付（rank 10）で注文になり、次の執行足の始値で約定する。

    次の執行足は 06:00 に始まる 15 分足で、その始値は下げた後の水準（人工の値）。
    """
    output = built.output
    assert output.result.status is RunStatus.COMPLETED
    assert output.result.trade_count == 1
    assert output.manifest.phases.by_name("ADMISSION").rank == 10
    requests = [flatten_row(row) for row in output.rows(TraceTable.ORDER_REQUESTS)]
    (close_request,) = [row for row in requests if row["payload_kind"] == "CLOSE_REQUEST"]
    assert close_request["created_at_time"] == str(DROP_CLOSE)
    assert close_request["created_at_phase"] == "ADMISSION"
    assert close_request["payload_cause"] == "STRATEGY_EXIT"
    fills = [flatten_row(row) for row in output.rows(TraceTable.FILLS)]
    assert [row["processed_at_time"] for row in fills] == [
        "2026-01-07T02:15:00Z",
        str(DROP_CLOSE),
    ]
    assert fills[1]["processed_at_phase"] == "EXECUTION_OPEN"
    m15_open = {bar.bar_start: bar.open.value for bar in _bars(built.pending, M15)}[DROP_CLOSE]
    starts = hp.four_hour_starts(CALENDAR)
    assert m15_open == hp.level_of(starts.index(hp.DROP_BAR), starts)
    (position,) = [flatten_row(row) for row in output.rows(TraceTable.POSITIONS)]
    assert position["status"] == "CLOSED"
    assert position["close_fill_id"] == fills[1]["fill_id"]


# --- D36 §6 の 6: 週の始まりと休場、欠けた足 -------------------------------------------------


def test_the_first_4h_bar_of_the_week_reads_a_window_across_the_weekend(built: _Built) -> None:
    """週明けの最初の 4 時間足（日曜 NY 17 時に始まる）の判断で、窓は金曜の足に続けて並ぶ。"""
    monday = _t("2026-01-12T02:00:00Z")
    window = _view(built.pending).history(H4, BarsWindow(7), monday)
    assert isinstance(window, tuple), window
    assert [str(bar.bar_start) for bar in window] == [
        "2026-01-08T22:00:00Z",
        "2026-01-09T02:00:00Z",
        "2026-01-09T06:00:00Z",
        "2026-01-09T10:00:00Z",
        "2026-01-09T14:00:00Z",
        "2026-01-09T18:00:00Z",
        "2026-01-11T22:00:00Z",
    ]
    (first,) = [
        record for record in _evaluations(built.output, "h4_ema") if record.decision_time == monday
    ]
    assert isinstance(first.outcome, Evaluated)


def test_a_4h_bar_without_records_is_not_built(gap: _Built) -> None:
    """全分が無記録の 4 時間足は作らない（D03 §15.4）。部分観測の足は作り、被覆の属性を持つ。"""
    no_record = [
        result.interval
        for result in gap.pending.report.results
        if result.kind is CheckKind.NO_RECORD_BAR and result.series == H4
    ]
    assert NO_RECORD_BAR in no_record
    starts = {bar.bar_start: bar for bar in _bars(gap.pending, H4)}
    assert NO_RECORD_BAR.start not in starts
    partial = starts[_t("2026-01-13T10:00:00Z")]
    assert partial.coverage is not None
    assert (partial.coverage.expected_minutes, partial.coverage.recorded_minutes) == (240, 210)


def test_the_4h_parts_skip_until_the_missing_bar_leaves_the_window(gap: _Built) -> None:
    """記録の無い足を窓に含む間（窓 12 本）、4 時間足の EMA は準備不足で見送り、出たら再び動く。

    見送りの間、15 分足の取引の許可は最後に出た 4 時間足の判定を読み続ける（鮮度は 01-09 06:00）。
    """
    records = {
        record.decision_time: record.outcome for record in _evaluations(gap.output, "h4_ema")
    }
    closes = _closes_in(_bars(gap.pending, H4), hp.RUN)
    resumed = _t("2026-01-13T10:00:00Z")
    skipping = [close for close in closes if NO_RECORD_BAR.end <= close < resumed]
    # 記録の無い足の終わり 10:00 も予定の境界として起動し、準備不足で見送る（その後の足 11 本）。
    assert len(skipping) == 11
    for close in [NO_RECORD_BAR.end, *skipping]:
        outcome = records[close]
        assert isinstance(outcome, Skipped), close
        assert {item.reason for item in outcome.diagnoses} == {
            MissingInputReason.WARMUP_INSUFFICIENT
        }
    assert isinstance(records[resumed], Evaluated)
    assert isinstance(records[_t("2026-01-13T14:00:00Z")], Evaluated)  # 部分観測の足を含む窓
    last_good = NO_RECORD_BAR.start
    permissions = _observed(gap.output, "market_state")
    frozen = [
        observation.freshness_time
        for moment, observation in permissions.items()
        if NO_RECORD_BAR.end < moment < resumed
    ]
    assert frozen and set(frozen) == {last_good}
    assert permissions[resumed].freshness_time == resumed
    resets = [
        row
        for row in gap.output.rows(TraceTable.HISTORY_RESETS)
        if isinstance(row, HistoryResetRow) and row.series == H4 and row.window_bars == 12
    ]
    assert [(str(row.insufficient_from), str(row.ready_at)) for row in resets] == [
        (str(NO_RECORD_BAR.end), str(resumed))
    ]


def test_the_4h_comparison_reads_the_last_ema_output_while_the_ema_skips(gap: _Built) -> None:
    """既存の規則の確かめ（D36 §2 の事実 4）: EMA が見送る回、比較は最後に出た EMA の値を読む。

    比較の出力の鮮度は読んだ EMA の鮮度（記録の無い足の前の確定 06:00）になり、古さが見える。
    D36 のカードの 4 時間足の判定（ダウ理論のトレンド）は 4 時間足を直接読むので、この形にならない。
    """
    moment = _t("2026-01-09T14:00:00Z")
    (record,) = [
        record for record in _evaluations(gap.output, "h4_up") if record.decision_time == moment
    ]
    assert isinstance(record.outcome, Evaluated)
    assert _observed(gap.output, "h4_up")[moment].freshness_time == NO_RECORD_BAR.start


# --- D36 §6 の 5: 夏時間の切替週 -------------------------------------------------------------


def test_the_dst_switch_falls_inside_the_weekend_closure() -> None:
    """切替日の 4 時間足は区切りの上では 3 時間・5 時間になるが、週末の休場の中にあり存在しない。"""
    spring = market.TF_4H_NY17.boundaries(_t("2026-03-08T08:00:00Z"))
    autumn = market.TF_4H_NY17.boundaries(_t("2026-11-01T07:00:00Z"))
    assert spring.end - spring.start == timedelta(hours=3)
    assert autumn.end - autumn.start == timedelta(hours=5)
    assert market.TF_4H_NY17.expected_interval(CALENDAR, spring.start) is None
    assert market.TF_4H_NY17.expected_interval(CALENDAR, autumn.start) is None


def test_the_4h_closes_shift_by_one_utc_hour_across_the_dst_weekend(dst: _Built) -> None:
    """切替の前は UTC 22・2・6・10・14・18 時、後は 21・1・5・9・13・17 時に確定する。

    足はすべて 4 時間で、4 時間足の部品は切替の前後どちらでも確定の時刻にだけ動く。
    """
    h4 = _bars(dst.pending, H4)
    assert all(bar.bar_end - bar.bar_start == timedelta(hours=4) for bar in h4)
    assert all(bar.bar_end.value.astimezone(NEW_YORK).hour in NY_ANCHOR_HOURS for bar in h4)
    friday = [bar.bar_end.value.hour for bar in h4 if bar.bar_end.value.day == 6]
    monday = [bar.bar_end.value.hour for bar in h4 if bar.bar_end.value.day == 9]
    assert friday == [2, 6, 10, 14, 18, 22]
    assert monday == [1, 5, 9, 13, 17, 21]
    sunday_open = next(bar for bar in h4 if bar.bar_start.value.day == 8)
    assert str(sunday_open.bar_start) == "2026-03-08T21:00:00Z"
    closes = _closes_in(h4, DST_RUN)
    assert [record.decision_time for record in _evaluations(dst.output, "h4_ema")] == closes
    assert all(
        isinstance(record.outcome, Evaluated) for record in _evaluations(dst.output, "h4_ema")
    )


def test_a_window_across_the_dst_weekend_reads_the_bars_in_order(dst: _Built) -> None:
    window = _view(dst.pending).history(H4, BarsWindow(3), _t("2026-03-09T01:00:00Z"))
    assert isinstance(window, tuple), window
    assert [str(bar.bar_start) for bar in window] == [
        "2026-03-06T14:00:00Z",
        "2026-03-06T18:00:00Z",
        "2026-03-08T21:00:00Z",
    ]


# --- 遅延のシナリオ: 公開の後にだけ読む -----------------------------------------------------


#: 4 時間足だけを 2 秒遅らせるシナリオ（D03 §3.6）と、遅れの無いシナリオ。
LATE_H4 = DelayScenario(
    id="h4_2s", version=1, rules=(FixedSeriesDelay(series=H4, delay=timedelta(seconds=2)),)
)
ON_TIME = DelayScenario(id="none", version=1, rules=())


@dataclass(frozen=True, slots=True)
class _Steps:
    """戦略ランタイムだけを動かした結果（建玉は無いので手仕舞いの部品は動かない）。"""

    outputs: list[OutputRecord[object]]
    evaluations: list[EvaluationRecord]

    def values(self, instance_id: str) -> dict[UtcTime, object]:
        return {
            record.decision_time: (
                record.payload.value if isinstance(record.payload, Observation) else record.payload
            )
            for record in self.outputs
            if record.producer.instance_id == instance_id
        }


def _runtime(pending: PendingSnapshot, scenario: DelayScenario, end: UtcTime) -> _Steps:
    """足に遅延を当て、`RUN` の始まりから `end` まで戦略ランタイムを判断時点ごとに動かす。"""
    bars = {
        series: market.apply_delay(_bars(pending, series), scenario) for series in (H4, H1, M15)
    }
    outcome = compile_strategy(hp.definition(), INITIAL_CATALOG, TIMEFRAMES)
    assert isinstance(outcome, CompileSucceeded), outcome
    sink = CollectingSink()
    evaluator = StrategyEvaluator(
        compiled=outcome.compiled,
        registry=INITIAL_CATALOG,
        market_data=asof_view(bars),
        context=FakeContextView(),
        sink=sink,
        allocator=IdAllocator(RunId(ContentDigest.sha256("4" * 64))),
    )
    evaluations: list[EvaluationRecord] = []
    for batch in batches(bars, hp.RUN.start, end):
        evaluations.extend(evaluator.step(batch).evaluations)
    return _Steps(outputs=sink.records, evaluations=evaluations)


def test_a_late_4h_bar_is_not_read_before_its_publication(built: _Built) -> None:
    """4 時間足が 2 秒遅れると、確定の時刻の 15 分足の判断は 4 時間足の新しい判定を使わない。

    4 時間足の部品（版 2）は確定の時刻に待機に入り、公開の時刻（06:00:02）に判定を出す。待って
    いる間、取引の許可（版 1）は 4 時間足の判定を「まだ出ていない」として見送る（D05 §6.8 の待機の
    伝播）。次の 15 分足（06:15）から新しい判定を読む。遅れの無い run では 06:00 に読む。
    """
    end = DROP_CLOSE + timedelta(minutes=30)
    delayed = _runtime(built.pending, LATE_H4, end)
    (waiting,) = [
        record
        for record in delayed.evaluations
        if record.instance_id == "h4_ema" and record.decision_time == DROP_CLOSE
    ]
    assert isinstance(waiting.outcome, Waiting)
    up = delayed.values("h4_up")
    permissions = delayed.values("market_state")
    assert DROP_CLOSE not in up
    assert up[DROP_CLOSE + timedelta(seconds=2)] == ConditionState(satisfied=False)
    assert DROP_CLOSE not in permissions
    assert permissions[DROP_CLOSE - timedelta(minutes=15)] == MarketPermission(
        allow_long=True, allow_short=False
    )
    assert permissions[DROP_CLOSE + timedelta(minutes=15)] == MarketPermission(
        allow_long=False, allow_short=False
    )

    timely = _runtime(built.pending, ON_TIME, end)
    assert timely.values("h4_up")[DROP_CLOSE] == ConditionState(satisfied=False)
    assert timely.values("market_state")[DROP_CLOSE] == MarketPermission(
        allow_long=False, allow_short=False
    )
