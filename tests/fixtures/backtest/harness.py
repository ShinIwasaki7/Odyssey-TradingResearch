"""バックテストを人工データで通すための組み立て（T01 の8経路が使う）。

実データも I/O も使わない。15分足（執行系列）と1時間足（評価系列）を明示的に与え、そこから
公開イベント（D03 §7.1 の4種）を機械的に作る。カレンダーは既存の人工データ生成器
（`tests/fixtures/synthetic/market.py`）と同じニューヨーク 17 時基準のものを使う。

数値は T01 の値であり、手計算で検算できることだけを目的にしている（全体計画 §8.2）。
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import timedelta
from decimal import Decimal

from odyssey_fx.app.mt5_run import publication_rows
from odyssey_fx.app.volume_reads import volume_bars_of
from odyssey_fx.backtest.application.run_backtest import RunBacktest
from odyssey_fx.backtest.domain.account import AccountSpec
from odyssey_fx.backtest.domain.policies import (
    ConversionPolicy,
    CostModel,
    ExecutionPolicy,
    FixedSpread,
    ResolutionHierarchy,
    RiskPolicy,
    RunConfig,
    TimeTableSpread,
)
from odyssey_fx.backtest.engine.loop import EngineContext, MinuteObservation, TraceOutputSink
from odyssey_fx.backtest.trace.failed_unit import FailedRunDiagnostics
from odyssey_fx.backtest.trace.manifest import RunManifest, config_digest_of
from odyssey_fx.backtest.trace.recorder import TraceTable, flatten_row
from odyssey_fx.backtest.trace.result import BacktestResult
from odyssey_fx.common.ids import AccountId, IdAllocator, RunId, SnapshotId
from odyssey_fx.common.money import (
    CurrencyCode,
    Money,
    Price,
    PriceOffset,
    decimal_from_str,
)
from odyssey_fx.common.refs import (
    CodeDigest,
    ContentDigest,
    EnvDigest,
    LockDigest,
    PolicyRef,
    SnapshotRef,
    run_id,
)
from odyssey_fx.common.symbol import SymbolSpec, SymbolSpecRef
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.timeframe import TimeframeRef
from odyssey_fx.marketdata.domain.bar import Bar, BarKey, Provenance, ProvenanceKind
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.integrity import IntegrityReport
from odyssey_fx.marketdata.domain.schedule import SeriesSchedule
from odyssey_fx.marketdata.domain.series import PriceBasis, SeriesId
from odyssey_fx.marketdata.domain.snapshot import SourceFile
from odyssey_fx.marketdata.domain.spread_table import SpreadTable, SpreadTableUnavailable
from odyssey_fx.marketdata.domain.swap_table import SwapTable, SwapTableUnavailable
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.compiler.compiled import CompiledStrategy, CompileSucceeded
from odyssey_fx.strategy.compiler.validate import compile_strategy
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.runtime.evaluator import StrategyEvaluator
from tests.fixtures.strategy.fakes import FakeMarketDataView
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES, TIMEFRAMES, strategy_a
from tests.fixtures.synthetic import market
from tests.fixtures.synthetic.market import TF_15M, USDJPY, series
from tests.fixtures.synthetic.market import calendar as build_calendar

__all__ = [
    "ACCOUNT",
    "CALENDAR",
    "CONVERSION_POLICY",
    "COST_MODEL",
    "EXECUTION_POLICY",
    "EXECUTION_SCHEDULE",
    "EXECUTION_SERIES",
    "JPY",
    "RISK_POLICY",
    "RunOutput",
    "RunSetup",
    "SYMBOL_SPEC",
    "bars",
    "build_run",
    "flatten_all",
    "run_backtest",
]

JPY = CurrencyCode("JPY")

#: 執行系列（T01 §1.1）。
EXECUTION_SERIES = series(USDJPY, "15m", PriceBasis.BID)

#: 既定のカレンダー（休場の宣言なし。T01 の8経路はこれで足りる）。
CALENDAR = build_calendar()

#: 執行系列の足スケジュール（D03 §3.5）。候補の始値はここから決まり、実ファイルに足が
#: あるかどうかは見ない（D06 §5.3）。
EXECUTION_SCHEDULE = SeriesSchedule(
    series=EXECUTION_SERIES, timeframe_def=TF_15M, calendar=CALENDAR
)

#: 口座（T01 §1.1）。
ACCOUNT = AccountSpec(
    account_id=AccountId("ACC1"),
    currency=JPY,
    initial_balance=Money(decimal_from_str("1000000"), JPY),
)

#: 銘柄仕様（T01 §1.1）。
SYMBOL_SPEC = SymbolSpec(
    symbol=USDJPY,
    version=1,
    price_tick=decimal_from_str("0.001"),
    pip_size=decimal_from_str("0.01"),
    quantity_step=decimal_from_str("1000"),
    min_quantity=decimal_from_str("1000"),
)

#: ポリシー（T01 §1.2）。
RISK_POLICY = RiskPolicy(
    trial_risk_rate=decimal_from_str("0.02"), account_risk_cap=decimal_from_str("0.20")
)
COST_MODEL = CostModel(
    commission_per_unit=Money(decimal_from_str("0.001"), JPY),
    entry_slippage=PriceOffset(decimal_from_str("0.01")),
    close_slippage=PriceOffset(decimal_from_str("0.01")),
    spread_model=FixedSpread(offset=PriceOffset(decimal_from_str("0.02"))),
)
EXECUTION_POLICY = ExecutionPolicy(
    adverse_fill_limits={USDJPY: PriceOffset(decimal_from_str("0.05"))},
    entry_valid_for=timedelta(minutes=20),
    close_valid_for=timedelta(minutes=20),
    resolution_hierarchy=ResolutionHierarchy(levels=(EXECUTION_SERIES,)),
)
CONVERSION_POLICY = ConversionPolicy(
    pivot_currency=CurrencyCode("USD"), max_observation_skew=timedelta(minutes=15)
)


def _digest(seed: str) -> ContentDigest:
    """テスト用の固定ダイジェスト（16進64文字）。"""
    return ContentDigest.sha256(hashlib.sha256(seed.encode("utf-8")).hexdigest())


def _policy_ref(kind: str, seed: str) -> PolicyRef:
    return PolicyRef(policy_kind=kind, policy_id=f"{kind}_v1", version=1, digest=_digest(seed))


#: 銘柄仕様・カレンダー・時間足定義の版参照（`ConfigDigest` の対象、D06 §9.3）。
SYMBOL_SPEC_REF = SymbolSpecRef(symbol=USDJPY, version=1, digest=_digest("s"))


def calendar_ref_of(source: TradingCalendar) -> str:
    """カレンダーの版参照（`ConfigDigest` の対象、D06 §9.3）。

    休場を足したカレンダーで run を組むと版が変わるので、参照も同じ値から導く。固定の
    文字列にすると、中身の違うカレンダーが同じ `RunId` を指してしまう。
    """
    return f"{source.id}@v{source.version}"


CALENDAR_REF = calendar_ref_of(CALENDAR)
TIMEFRAME_REFS = (TimeframeRef("15m", 1), TimeframeRef("1h", 1))

#: 実行の出どころ（D06 §9.3 の識別の群）。テストでは固定値にする。
CODE_DIGEST = CodeDigest(digest=_digest("code"))
LOCK_DIGEST = LockDigest(digest=_digest("lock"))
ENV_DIGEST = EnvDigest(digest=_digest("env"))


def bars(
    series_id: SeriesId,
    first_start: UtcTime,
    step: timedelta,
    specs: Sequence[tuple[str, str, str, str]],
) -> tuple[Bar, ...]:
    """始値・高値・安値・終値を明示した足を連続して作る（利用可能時刻は足の終了時刻）。"""
    made: list[Bar] = []
    start = first_start
    for open_value, high_value, low_value, close_value in specs:
        interval = Interval(start=start, end=start + step)
        made.append(
            Bar(
                series=series_id,
                interval=interval,
                open=Price(decimal_from_str(open_value)),
                high=Price(decimal_from_str(high_value)),
                low=Price(decimal_from_str(low_value)),
                close=Price(decimal_from_str(close_value)),
                volume=decimal_from_str("1000"),
                available_at=interval.end,
                provenance=Provenance(
                    kind=ProvenanceKind.HISTDATA, source_ref="tests/fixtures/backtest"
                ),
            )
        )
        start = interval.end
    return tuple(made)


@dataclass(frozen=True, slots=True)
class _Kind:
    """公開イベントの種別（`marketdata.application` の列挙と同じ構造）。"""

    value: str


@dataclass(frozen=True, slots=True)
class _Event:
    """公開イベント1件（D03 §7.1）。"""

    kind: _Kind
    series: SeriesId
    bar_key: BarKey
    at: UtcTime


class FakeFeed:
    """足の列から公開イベントを作るフィード（D03 §7.1 の4種）。"""

    def __init__(self, signal: Sequence[Bar], execution: Sequence[Bar]) -> None:
        events: list[_Event] = []
        for bar in signal:
            events.append(_Event(_Kind("PUBLICATION"), bar.series, bar.key, bar.available_at))
            events.append(_Event(_Kind("SCHEDULED_BOUNDARY"), bar.series, bar.key, bar.bar_end))
        for bar in execution:
            events.append(_Event(_Kind("EXECUTION_OPEN"), bar.series, bar.key, bar.bar_start))
            events.append(_Event(_Kind("EXECUTION_BAR_COMPLETE"), bar.series, bar.key, bar.bar_end))
            events.append(_Event(_Kind("PUBLICATION"), bar.series, bar.key, bar.available_at))
            events.append(_Event(_Kind("SCHEDULED_BOUNDARY"), bar.series, bar.key, bar.bar_end))
        self._events = tuple(sorted(events, key=lambda event: event.at.value))

    def __iter__(self) -> Iterator[_Event]:
        """イベントを時刻順に反復する（`marketdata.application` の公開フィードと同じ形）。"""
        return iter(self._events)


class FakeExecutionSeries:
    """執行系列のビュー（D03 §6.3 の4操作）。

    `next_scheduled_open_after` は**実在する足を見ない**。予定はカレンダーと時間足定義
    だけから決まり、実ファイルの欠損は候補選択に影響しない（D06 §5.3）。
    """

    def __init__(
        self,
        execution: Sequence[Bar],
        schedule: SeriesSchedule | None = None,
    ) -> None:
        self._bars = tuple(sorted(execution, key=lambda bar: bar.bar_start.value))
        self._schedule = EXECUTION_SCHEDULE if schedule is None else schedule

    def bar(self, bar_key: BarKey) -> Bar | None:
        for bar in self._bars:
            if bar.key == bar_key:
                return bar
        return None

    def open_of(self, bar_key: BarKey) -> Price | None:
        found = self.bar(bar_key)
        return None if found is None else found.open

    def next_bar_key_after(self, moment: UtcTime) -> BarKey | None:
        for bar in self._bars:
            if moment < bar.bar_start:
                return bar.key
        return None

    def next_scheduled_open_after(self, moment: UtcTime) -> BarKey | None:
        definition = self._schedule.timeframe_def
        probe = definition.boundaries(moment).end
        for _ in range(5000):
            interval = definition.expected_interval(self._schedule.calendar, probe)
            if interval is not None and moment < interval.start:
                return BarKey(series=self._schedule.series, bar_start=interval.start)
            probe = definition.boundaries(probe).end
        return None


class FakeIntrabarSeries:
    """下位足の供給（D06 §7.4 の階層が2段以上のときだけ使う）。"""

    def __init__(self, by_series: Mapping[SeriesId, Sequence[Bar]]) -> None:
        self._by_series = {key: tuple(value) for key, value in by_series.items()}

    def bars_in(self, target: SeriesId, interval: Interval) -> tuple[Bar, ...]:
        return tuple(
            bar
            for bar in sorted(self._by_series.get(target, ()), key=lambda bar: bar.bar_start.value)
            if interval.start <= bar.bar_start and bar.bar_end <= interval.end
        )


@dataclass
class CollectingTraceSink:
    """表ごとの行をそのまま貯める書き出し口。"""

    tables: dict[TraceTable, tuple[object, ...]] = field(default_factory=dict)

    def write(self, table: TraceTable, rows: tuple[object, ...]) -> None:
        self.tables[table] = rows


@dataclass
class CollectingResultWriter:
    """結果と manifest を貯める保存口。"""

    result: BacktestResult | None = None
    manifest: RunManifest | None = None

    failed_units: list[FailedRunDiagnostics] = field(default_factory=list)

    def write(self, result: BacktestResult, manifest: RunManifest) -> None:
        self.result = result
        self.manifest = manifest

    def write_failed_unit(self, diagnostics: FailedRunDiagnostics) -> str:
        self.failed_units.append(diagnostics)
        return f"collected/{len(self.failed_units)}"


@dataclass(frozen=True, slots=True)
class RunOutput:
    """1回の run の成果（テストが読む）。"""

    result: BacktestResult
    manifest: RunManifest
    tables: Mapping[TraceTable, tuple[object, ...]]
    context: EngineContext

    def rows(self, table: TraceTable) -> tuple[object, ...]:
        """表の行。"""
        return self.tables[table]


def compiled_strategy(definition: StrategyDefinition | None = None) -> CompiledStrategy:
    """検証戦略 A をコンパイルする。"""
    outcome = compile_strategy(
        strategy_a() if definition is None else definition, INITIAL_CATALOG, TIMEFRAMES
    )
    assert isinstance(outcome, CompileSucceeded), outcome
    return outcome.compiled


@dataclass(frozen=True, slots=True)
class RunSetup:
    """まだ実行していない run 一式（実行前の検査を確かめるテストが使う）。"""

    use_case: RunBacktest
    config: RunConfig
    compiled: CompiledStrategy
    trace_sink: CollectingTraceSink
    result_writer: CollectingResultWriter
    context: EngineContext


def build_run(
    *,
    signal_bars: Sequence[Bar],
    execution_bars: Sequence[Bar],
    run_interval: Interval,
    definition: StrategyDefinition | None = None,
    execution_policy: ExecutionPolicy = EXECUTION_POLICY,
    cost_model: CostModel = COST_MODEL,
    risk_policy: RiskPolicy = RISK_POLICY,
    account: AccountSpec = ACCOUNT,
    intrabar: Mapping[SeriesId, Sequence[Bar]] | None = None,
    execution_view_bars: Sequence[Bar] | None = None,
    allocator_run_id: RunId | None = None,
    calendar: TradingCalendar = CALENDAR,
    context: EngineContext | None = None,
    swap_table: SwapTable | SwapTableUnavailable | None = None,
    spread_table: SpreadTable | SpreadTableUnavailable | None = None,
    minutes: MinuteObservation | None = None,
    sources: tuple[SourceFile, ...] = (),
) -> RunSetup:
    """run を組み立てるだけで実行はしない。

    `allocator_run_id` を渡すと、採番器の `RunId` を完全入力から作らない値に差し替えられる
    （ADR-0006 の検査が**何かを書き出す前に**効くことの確認に使う）。

    `calendar` を差し替えると、休場（祝日・短縮セッション）を宣言したカレンダーで run を
    組める。足のスケジュールと受付の判定が同じカレンダーを見ることを保つため、執行系列の
    ビューにも同じものを渡す（D03 §3.5・§6.3）。

    `context` を渡すと、エンジンと戦略ランタイムが共有する実行コンテキストを差し替えられる。
    台帳の差し替えを1回ずつ観測するテスト（D06 §4.4 の確定単位）と、受付を経由しない注文を
    台帳に置いてから実行する表現可能性のテスト（D08 §6.2）が使う。

    `swap_table` を渡すと、スワップを計上する run になる（D29。設定に値の版の参照を入れ、費用
    モデルを `swap_modeled=True` にする）。渡さなければ今までと同じ計上しない run。

    `spread_table` を渡すと、幅の表を使う run になる（D50。設定に表の版の参照を入れ、費用モデルの
    幅を同じ参照の `TimeTableSpread` にする）。渡さなければ今までと同じ固定の幅の run。`minutes` は
    MT5 経路の 1 分足（渡さなければ今までと同じ HistData の経路）。
    """
    compiled = compiled_strategy(definition)
    swap_ref = None if swap_table is None else swap_table.ref
    if swap_table is not None:
        cost_model = replace(cost_model, swap_modeled=True)
    spread_ref = None if spread_table is None else spread_table.ref
    if spread_ref is not None:
        cost_model = replace(cost_model, spread_model=TimeTableSpread(ref=spread_ref))
    config = RunConfig(
        run_interval=run_interval,
        snapshot_ref=SnapshotRef(snapshot_id=SnapshotId(_digest("n"))),
        compiled_ref=compiled.compiled_ref,
        account=account,
        risk_policy_ref=_policy_ref("risk", "r"),
        execution_policy_ref=_policy_ref("execution", "e"),
        cost_model_ref=_policy_ref("cost", "c"),
        conversion_policy_ref=_policy_ref("conversion", "v"),
        delay_scenario_ref=_policy_ref("delay", "d"),
        execution_series=EXECUTION_SERIES,
        swap_table_ref=swap_ref,
        spread_table_ref=spread_ref,
    )
    # `RunId = digest(ConfigDigest, CodeDigest, LockDigest, EnvDigest)`（ADR-0006）。
    # manifest がこの関係を検査するので、テストでも同じ組み立て方で作る。
    calendar_ref = calendar_ref_of(calendar)
    config_digest = config_digest_of(
        config,
        symbol_spec_ref=SYMBOL_SPEC_REF,
        calendar_ref=calendar_ref,
        timeframe_def_refs=TIMEFRAME_REFS,
    )
    allocator = IdAllocator(
        run_id(config_digest, CODE_DIGEST, LOCK_DIGEST, ENV_DIGEST)
        if allocator_run_id is None
        else allocator_run_id
    )
    sink = TraceOutputSink()
    context = EngineContext(account) if context is None else context
    evaluator = StrategyEvaluator(
        compiled=compiled,
        registry=INITIAL_CATALOG,
        market_data=FakeMarketDataView({SIGNAL_SERIES: tuple(signal_bars)}),
        context=context,
        sink=sink,
        allocator=allocator,
    )
    trace_sink = CollectingTraceSink()
    result_writer = CollectingResultWriter()
    feed = FakeFeed(signal_bars, execution_bars)
    schedules = {
        SIGNAL_SERIES: SeriesSchedule(
            series=SIGNAL_SERIES, timeframe_def=market.TF_1H, calendar=calendar
        ),
        EXECUTION_SERIES: SeriesSchedule(
            series=EXECUTION_SERIES, timeframe_def=TF_15M, calendar=calendar
        ),
    }
    # 表20（公開記録。D06 §9.2 v1.11）は本番の合成と同じ関数で作る。
    published = publication_rows(
        feed,
        {bar.key: bar for bar in (*signal_bars, *execution_bars)},
        schedules,
        run_interval,
    )
    use_case = RunBacktest(
        runtime=evaluator,
        context=context,
        output_sink=sink,
        allocator=allocator,
        feed=feed,
        execution_series=FakeExecutionSeries(
            execution_bars if execution_view_bars is None else execution_view_bars,
            schedule=SeriesSchedule(
                series=EXECUTION_SERIES, timeframe_def=TF_15M, calendar=calendar
            ),
        ),
        calendar=calendar,
        risk_policy=risk_policy,
        execution_policy=execution_policy,
        cost_model=cost_model,
        conversion_policy=CONVERSION_POLICY,
        symbol_spec=SYMBOL_SPEC,
        symbol_spec_ref=SYMBOL_SPEC_REF,
        calendar_ref=calendar_ref,
        integrity=IntegrityReport(),
        trace_sink=trace_sink,
        result_writer=result_writer,
        code_digest=CODE_DIGEST,
        lock_digest=LOCK_DIGEST,
        env_digest=ENV_DIGEST,
        git_commit="0" * 40,
        git_dirty=False,
        timeframe_refs=TIMEFRAME_REFS,
        intrabar_series=None if intrabar is None else FakeIntrabarSeries(intrabar),
        publication_rows=published,
        swap_table=swap_table,
        spread_table=spread_table,
        minutes=minutes,
        # 出来高を読む入力の範囲は、本番の合成と同じ関数で作る（D06 §10.5 の手順2b）。
        volume_bars=volume_bars_of(
            {SIGNAL_SERIES: tuple(signal_bars), EXECUTION_SERIES: tuple(execution_bars)}, schedules
        ),
        sources=sources,
    )
    return RunSetup(
        use_case=use_case,
        config=config,
        compiled=compiled,
        trace_sink=trace_sink,
        result_writer=result_writer,
        context=context,
    )


def run_backtest(
    *,
    signal_bars: Sequence[Bar],
    execution_bars: Sequence[Bar],
    run_interval: Interval,
    definition: StrategyDefinition | None = None,
    execution_policy: ExecutionPolicy = EXECUTION_POLICY,
    cost_model: CostModel = COST_MODEL,
    risk_policy: RiskPolicy = RISK_POLICY,
    account: AccountSpec = ACCOUNT,
    intrabar: Mapping[SeriesId, Sequence[Bar]] | None = None,
    execution_view_bars: Sequence[Bar] | None = None,
    calendar: TradingCalendar = CALENDAR,
    context: EngineContext | None = None,
    swap_table: SwapTable | SwapTableUnavailable | None = None,
    spread_table: SpreadTable | SpreadTableUnavailable | None = None,
    sources: tuple[SourceFile, ...] = (),
) -> RunOutput:
    """人工データで1回の run を通す。

    `execution_view_bars` に別の列を渡すと、公開フィードは足の到着を知らせるのに執行系列に
    その足が無い状態を作れる（実行中のデータ不整合の検証に使う）。`calendar` に休場を宣言
    したカレンダーを渡すと、祝日・短縮セッションのある run を組める。`context` は
    `build_run` と同じ。
    """
    setup = build_run(
        signal_bars=signal_bars,
        execution_bars=execution_bars,
        run_interval=run_interval,
        definition=definition,
        execution_policy=execution_policy,
        cost_model=cost_model,
        risk_policy=risk_policy,
        account=account,
        intrabar=intrabar,
        execution_view_bars=execution_view_bars,
        calendar=calendar,
        context=context,
        swap_table=swap_table,
        spread_table=spread_table,
        sources=sources,
    )
    result = setup.use_case.run(setup.config, setup.compiled)
    assert setup.result_writer.manifest is not None
    return RunOutput(
        result=result,
        manifest=setup.result_writer.manifest,
        tables=dict(setup.trace_sink.tables),
        context=setup.context,
    )


def _snapshot_id() -> SnapshotId:

    return SnapshotId(_digest("n"))


def flatten_all(output: RunOutput) -> dict[str, list[dict[str, object]]]:
    """全表の行を平坦化する（再実行の一致を比べるために使う）。"""
    return {
        table.value: [flatten_row(row) for row in rows] for table, rows in output.tables.items()
    }


def amount(value: Money) -> Decimal:
    """金額の数値だけを取り出す（検算の比較に使う）。"""
    return value.amount
