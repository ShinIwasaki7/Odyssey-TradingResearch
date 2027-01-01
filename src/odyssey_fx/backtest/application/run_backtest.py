"""1回の run を実行するユースケース（D06 §4.2・§9.3・§9.4・§10.5）。

入力はコンパイル済み戦略と実行設定、出力は `BacktestResult`・run manifest・判断履歴である。
手順は3段ある。

1. 実行前のデータ能力検査（D06 §10.5）。解決済み戦略と設定の参照の照合、銘柄別ポリシーの
   照合、解像度階層の適合検査を行い、不合格なら `FAILED_CAPABILITY` で開始しない。
2. エンジンで判断時点を進める（D06 §4）。
3. 判断履歴を `TraceSink` へ、結果と manifest を `ResultWriter` へ渡す。

**解決済みのポリシーは構築時に受け取る**。`RunConfig` は版参照（`PolicyRef`）だけを持ち、
参照を解決するのは合成の責務（`app`）だからである（D06 §3）。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, localcontext

from odyssey_fx.backtest.application.ports import (
    Calendar,
    ExecutionSeries,
    IntrabarSeries,
    PublicationFeed,
    ResultWriter,
    TraceSink,
)
from odyssey_fx.backtest.application.spread_capability import spread_table_reasons
from odyssey_fx.backtest.application.volume_capability import VolumeBars, unknown_volume_reasons
from odyssey_fx.backtest.domain.fills import GapKind
from odyssey_fx.backtest.domain.policies import (
    ConversionPolicy,
    CostModel,
    ExecutionPolicy,
    HierarchyCheckResult,
    RiskPolicy,
    RunConfig,
    TimeTableSpread,
)
from odyssey_fx.backtest.engine.loop import (
    BacktestEngine,
    EngineContext,
    MinuteObservation,
    TraceOutputSink,
)
from odyssey_fx.backtest.engine.phases import BACKTEST_PHASES
from odyssey_fx.backtest.execution.protection_hits import ExcusedSpans, hierarchy_checks
from odyssey_fx.backtest.portfolio.conversion import ConversionQuotes, resolve_route
from odyssey_fx.backtest.trace.failed_unit import FailedRunDiagnostics
from odyssey_fx.backtest.trace.hierarchy_summary import (
    HierarchySummary,
    summarize_hierarchy_checks,
)
from odyssey_fx.backtest.trace.manifest import (
    ConversionCapability,
    ConversionLegCapability,
    CoverageCapability,
    DataCapabilityReport,
    ResumptionCounts,
    RunManifest,
    config_digest_of,
)
from odyssey_fx.backtest.trace.recorder import (
    HistoryResetRow,
    PublicationRow,
    TraceTable,
    canonical_text,
    trace_tables_for,
)
from odyssey_fx.backtest.trace.result import BacktestResult, RunStatus, SpreadMaterialCounts
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import IdAllocator
from odyssey_fx.common.money import decimal_from_int, kernel_context
from odyssey_fx.common.reason import Reason, ReasonCode
from odyssey_fx.common.refs import CodeDigest, ConfigDigest, EnvDigest, LockDigest
from odyssey_fx.common.refs import run_id as run_id_of
from odyssey_fx.common.symbol import SymbolSpec, SymbolSpecRef
from odyssey_fx.common.time import Interval
from odyssey_fx.common.timeframe import TimeframeRef
from odyssey_fx.marketdata.domain.access import SEALED_RESEARCH_UNTIL
from odyssey_fx.marketdata.domain.integrity import CheckKind, IntegrityReport
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.snapshot import SourceFile
from odyssey_fx.marketdata.domain.spread_table import SpreadTable, SpreadTableUnavailable
from odyssey_fx.marketdata.domain.swap_table import SwapTable, SwapTableUnavailable
from odyssey_fx.strategy.compiler.compiled import CompiledStrategy
from odyssey_fx.strategy.runtime.ports import StrategyRuntime

__all__ = ["ConversionSupply", "Mt5Capability", "RunBacktest", "capability_report"]

_ZERO = decimal_from_int(0)


#: 「判断時刻と同じ時刻に始まる足も候補に含める」ための最小の後戻り（`engine.loop` と同じ）。
_TINY = timedelta(microseconds=1)


@dataclass(frozen=True, slots=True)
class ConversionSupply:
    """換算の脚の供給と、その能力検査の材料（D06 v1.20 案 §19.3・§19.8）。合成（`app`）が作る。

    - `quotes`: 脚の 1 分足の供給（`ConversionQuotes`。経路を探す集合を含む）。
    - `present`: 経路の脚に使える 1 分足の系列（snapshot に系列があるもの）。
    - `shortfall`: 系列と区間から、その区間と重なる取得不足の区間と理由を返す関数（検査報告から。
      D03 §15.6 の `ACQUISITION_SHORTFALL`）。
    """

    quotes: ConversionQuotes
    present: frozenset[SeriesId]
    shortfall: Callable[[SeriesId, Interval], tuple[tuple[Interval, str], ...]]


@dataclass(frozen=True, slots=True)
class Mt5Capability:
    """MT5 経路の能力検査の材料（D06 §18.9）。合成（`app`）が snapshot と規則のファイルから作る。

    - `coverage`: 被覆の報告（系列ごとの無記録・部分観測・無記録の足・取得不足、表の参照と承認の
      照合の結果、区分の印ごとの日数）。系列ごとの区間は執行に使う系列なら run 区間、戦略が読む系列
      なら履歴の分を含む区間（D06 §18.9 の 2）。
    - `excused`: 解像度階層の適合検査で欠けに数えない区間（無記録の分と休場の分）を返す関数。
    """

    coverage: CoverageCapability
    excused: ExcusedSpans


def _first_scheduled_open_is_missing(config: RunConfig, series: ExecutionSeries) -> bool:
    """run 区間の最初の予定の執行足が実データに無いか（D06 §10.5）。

    予定はカレンダーと時間足定義から決まり、実データを見ない（D03 §6.3）。両者を突き合わ
    せることで、系列が空・run 区間の先頭が丸ごと欠けている、といった「完全性検査に1件も
    載らない欠落」を実行前に捕まえる。
    """
    first = series.next_scheduled_open_after(config.run_interval.start - _TINY)
    if first is None or first.bar_start >= config.run_interval.end:
        # run 区間に予定の執行足が1本も無い場合（区間全体が休場のときなど）は、実行する
        # ものが無いだけで欠落ではない。受け付けた注文は末尾で取り消される（D06 §5.3）。
        return False
    return series.open_of(first) is None


def capability_report(
    config: RunConfig,
    compiled: CompiledStrategy,
    *,
    integrity: IntegrityReport,
    execution_policy: ExecutionPolicy,
    cost_model: CostModel,
    symbol_spec: SymbolSpec,
    intrabar_series: IntrabarSeries | None = None,
    execution_series: ExecutionSeries | None = None,
    mt5: Mt5Capability | None = None,
    conversion_policy: ConversionPolicy | None = None,
    conversion: ConversionSupply | None = None,
    spread_table: SpreadTable | SpreadTableUnavailable | None = None,
    calendar: Calendar | None = None,
    minutes: MinuteObservation | None = None,
    volume_bars: VolumeBars | None = None,
    sources: tuple[SourceFile, ...] = (),
) -> DataCapabilityReport:
    """実行前のデータ能力検査（D06 §10.5、MT5 経路は §18.9）。合格・
    不合格のどちらでも保存する（階層の検査の合格の記録は、件数とハッシュ値に畳む。D65 第4.6節）。

    MT5 経路（`mt5` を渡したとき）の読み方（D06 §18.9）:

    - 「存在すべき足の欠落」の代わりに**取得不足**を照合する。無記録の分・無記録の足・部分観測の足
      では実行不可にしない。取得不足を無記録に読み替えない（D12-80）。
    - 時刻の規則の表が承認済みの一覧に無い（または取り消された）snapshot は実行不可（D12-48）。
    - 「run 区間の最初の予定の執行足が実データにあること」は「run 区間に取得不足が無いこと」と
      読む（最初の執行足が無記録の足であることは正当にありうる。作られた足が 0 本でも実行可能）。
    - 解像度階層の適合検査は無記録の分・休場の分を欠けに数えない（D06 §18.2）。
    """
    reasons: list[str] = []
    compiled_match = compiled.compiled_ref == config.compiled_ref
    if not compiled_match:
        reasons.append("the compiled strategy does not match the reference in the run config")
    if compiled.symbol != config.execution_series.symbol:
        reasons.append("the compiled strategy and the execution series use different symbols")
    if execution_policy.adverse_fill_limit(config.execution_series.symbol) is None:
        reasons.append(
            f"the execution policy has no adverse fill limit for {config.execution_series.symbol}"
        )
    if symbol_spec.symbol != config.execution_series.symbol:
        reasons.append("the symbol spec does not describe the traded symbol")
    if execution_policy.resolution_hierarchy.levels[0] != config.execution_series:
        reasons.append("the first level of the resolution hierarchy is not the execution series")
    if integrity.has_errors():
        reasons.append("the snapshot integrity report contains errors")
    # 執行に使う系列（執行系列と解像度階層の各段）の足が1本でも欠けていれば実行できない。
    # 完全性検査は「カレンダー上存在すべき足の欠落」を**警告**として分類するが（受入れの
    # 段では人間が休場かデータ欠損かを分ける、D03 §3.9）、執行モデルはそれらの系列の足を
    # 1本ずつ読んで保護水準の到達を決めるので、欠落は run を続けられる状態ではない。
    # 重大度だけを見ていると、欠落を知りながら実行可能と判定し、建玉が開いたまま欠落区間の
    # 高値・安値が判定されず、古い評価価格のまま run が完走してしまう（D06 §10.5 の手順2）。
    #
    # **照合するのは要求した期間（run 区間）と重なる欠落だけ**である（D06 §10.5 の手順2
    # 「要求した期間・系列…をカレンダーと照合する」）。完全性検査の報告は snapshot 全体
    # （封印期間・隔離期間を含む）のものなので、区間を限らないと、run 区間の外（読めない
    # 期間を含む）の欠落で、欠落の無い区間の run まで止まる（段階4 実装 PR 4 の仮置き。
    # D07 §23.2 の Q9 決定は「欠落の無い 2018 年で完走する」ことを前提にしている）。
    executed_series = {config.execution_series, *execution_policy.resolution_hierarchy.levels}
    missing = tuple(
        result
        for result in integrity.results
        if result.kind is CheckKind.MISSING_EXPECTED_BAR
        and result.series in executed_series
        and result.interval.overlaps(config.run_interval)
    )
    if missing:
        reasons.append(
            "the snapshot is missing expected bars on the series the execution model reads:"
            f" {', '.join(sorted({str(result.series) for result in missing}))}"
        )
    if mt5 is not None:
        coverage = mt5.coverage
        if not coverage.table_approved:
            reasons.append(
                f"the time rule table {coverage.time_rule_table.table_id}"
                f" v{coverage.time_rule_table.version} ({coverage.time_rule_table.sha256}) is not"
                " in the approved list or was revoked (D12-48, D06 §18.9 の 3)"
            )
        for report in coverage.series:
            for interval, reasons_text in report.shortfall:
                reasons.append(
                    f"acquisition shortfall on {report.series} in {interval} ({reasons_text});"
                    " a shortfall is not read as unrecorded minutes (D12-80, D06 §18.9 の 2)"
                )
    elif execution_series is not None and _first_scheduled_open_is_missing(
        config, execution_series
    ):
        # 系列そのものが空でも、完全性検査に欠落が1件も載らないことがある（比べる相手の
        # 足が無いため）。run 区間の最初の予定の足が実データに無ければ、そもそも1本も
        # 執行できない。
        reasons.append(
            "the execution series has no bar at the first scheduled open of the run interval"
        )
    conversion_report = _conversion_capability(config, conversion_policy, conversion, reasons)
    if cost_model.commission_per_unit.currency != config.account.currency:
        # 手数料は原通貨のまま口座へ計上される（D06 §7.6）。口座通貨と違う通貨で与えられると、
        # 換算の経路を通さないまま数字だけが口座通貨として扱われ、予約額・費用・残高・末尾の
        # 集計が静かにずれる。段階2 は恒等換算だけを通すので、実行する前に止める。
        reasons.append(
            "stage 2 charges commission in the account currency;"
            f" the cost model gives it in {cost_model.commission_per_unit.currency}"
            f" but the account is {config.account.currency}"
        )

    hierarchy = execution_policy.resolution_hierarchy
    hierarchy_summary = HierarchySummary()
    hierarchy_failures: tuple[HierarchyCheckResult, ...] = ()
    if len(hierarchy.levels) > 1:
        if intrabar_series is None:
            # 下位足を宣言しているのに走査する手段が無ければ、検査1〜4 を1件も実行できない。
            # 黙って親足の4本値へ落とさず実行不可にする（ADR-0030）。
            reasons.append(
                "the resolution hierarchy declares child levels but no series to scan them"
            )
        else:
            # 親足を渡さないと検査が1件も実行されず、被覆の欠けや価格基準の食い違いを
            # 見逃したまま実行可能と報告してしまう（D06 §7.4 の検査1〜4）。
            hierarchy_summary, hierarchy_failures = _tally(
                hierarchy_checks(
                    hierarchy,
                    intrabar_series.bars_in(hierarchy.levels[0], config.run_interval),
                    intrabar_series.bars_in,
                    excused=None if mt5 is None else mt5.excused,
                )
            )
            if not hierarchy_summary.levels and mt5 is None:
                reasons.append(
                    "the execution series has no bars in the run interval to check the hierarchy"
                )
    if hierarchy_failures:
        reasons.append("the resolution hierarchy does not fit the data")
    # 幅の表を使う run の能力検査（D50 第4.3節の (1)〜(4)。固定の幅の run では何もしない）。
    reasons.extend(
        spread_table_reasons(
            config,
            cost_model,
            spread_table,
            calendar=calendar,
            execution_series=execution_series,
            intrabar_series=intrabar_series,
            hierarchy_levels=hierarchy.levels[1:],
            minutes=minutes,
        )
    )
    # 出来高不明の足の出来高を読む戦略を止める（D06 §10.5 の手順2b。読まない戦略では何もしない）。
    reasons.extend(unknown_volume_reasons(compiled, config.run_interval, volume_bars))
    runnable = not reasons
    return DataCapabilityReport(
        compiled_match=compiled_match,
        integrity=integrity,
        hierarchy_summary=hierarchy_summary,
        hierarchy_failures=hierarchy_failures,
        runnable=runnable,
        reason=None if runnable else Reason(ReasonCode.DATA_ERROR),
        diagnostics=tuple(reasons),
        coverage=None if mt5 is None else mt5.coverage,
        conversion=conversion_report,
        sources=sources,
    )


def _tally(
    checks: Iterable[HierarchyCheckResult],
) -> tuple[HierarchySummary, tuple[HierarchyCheckResult, ...]]:
    """階層の検査を 1 件ずつ数えて捨て、件数・ハッシュ値と不合格の記録だけを残す（D67 第3.2節の
    1）。"""
    failures: list[HierarchyCheckResult] = []

    def texts() -> Iterator[str]:
        for check in checks:
            if not check.passed:
                failures.append(check)
            yield canonical_text(check)

    summary, _ = summarize_hierarchy_checks(texts())
    return summary, tuple(failures)


def _conversion_capability(
    config: RunConfig,
    policy: ConversionPolicy | None,
    supply: ConversionSupply | None,
    reasons: list[str],
) -> ConversionCapability | None:
    """換算の能力検査（D06 v1.20 案 §19.8 の手順 2d。仮置き C1-11）。

    決済通貨が口座通貨と同じなら検査しない（`None`）。違えば、執行の snapshot と換算の
    snapshot の系列の集合から経路を組めること（§19.3）、各脚の 1 分足の系列があること、その系列に
    run 区間と重なる取得不足が無いこと（§18.9 の 2 を換算に使う系列にも当てる）を確かめる。
    無記録の分では実行不可にしない（古さは run の中で規則 9 が測る）。今までの「決済通貨が口座通貨と
    違えば一律に実行不可」はこの検査に置き換えた。
    """
    settlement = config.execution_series.symbol.quote
    account = config.account.currency
    if settlement == account:
        return None
    available = frozenset() if supply is None else supply.quotes.symbols
    route = None if policy is None else resolve_route(settlement, account, available, policy)
    if route is None or supply is None:
        reasons.append(
            f"no conversion path from {settlement} to {account} in the series of the execution"
            " and conversion snapshots (D06 §19.3, §19.8 の 1)"
        )
        return ConversionCapability(settlement=settlement, account=account, route_found=False)
    legs: list[ConversionLegCapability] = []
    for hop in route:
        series = supply.quotes.series_of(hop.symbol)
        present = series in supply.present
        shortfall = supply.shortfall(series, config.run_interval) if present else ()
        if not present:
            reasons.append(
                f"the conversion leg {series} is not in the snapshot it is read from"
                " (D06 §19.4, §19.8 の 1)"
            )
        for interval, text in shortfall:
            reasons.append(
                f"acquisition shortfall on the conversion series {series} in {interval}"
                f" ({text}); a shortfall is not read as unrecorded minutes (D06 §19.8 の 2)"
            )
        legs.append(
            ConversionLegCapability(
                series=series,
                snapshot_ref=supply.quotes.snapshot_of(hop.symbol),
                inverted=hop.inverted,
                present=present,
                shortfall=shortfall,
            )
        )
    return ConversionCapability(
        settlement=settlement, account=account, route_found=True, legs=tuple(legs)
    )


class RunBacktest:
    """`run(config, compiled) -> BacktestResult`（D06 §3・§4.2）。"""

    def __init__(
        self,
        *,
        runtime: StrategyRuntime,
        context: EngineContext,
        output_sink: TraceOutputSink,
        allocator: IdAllocator,
        feed: PublicationFeed,
        execution_series: ExecutionSeries,
        calendar: Calendar,
        risk_policy: RiskPolicy,
        execution_policy: ExecutionPolicy,
        cost_model: CostModel,
        conversion_policy: ConversionPolicy,
        symbol_spec: SymbolSpec,
        symbol_spec_ref: SymbolSpecRef,
        calendar_ref: str,
        integrity: IntegrityReport,
        trace_sink: TraceSink,
        result_writer: ResultWriter,
        code_digest: CodeDigest,
        lock_digest: LockDigest,
        env_digest: EnvDigest,
        git_commit: str = "",
        git_dirty: bool = False,
        intrabar_series: IntrabarSeries | None = None,
        timeframe_refs: tuple[TimeframeRef, ...] = (),
        strategy_priority: int = 0,
        minutes: MinuteObservation | None = None,
        mt5_capability: Mt5Capability | None = None,
        publication_rows: tuple[PublicationRow, ...] = (),
        history_resets: tuple[HistoryResetRow, ...] = (),
        conversion: ConversionSupply | None = None,
        swap_table: SwapTable | SwapTableUnavailable | None = None,
        spread_table: SpreadTable | SpreadTableUnavailable | None = None,
        volume_bars: VolumeBars | None = None,
        sources: tuple[SourceFile, ...] = (),
    ) -> None:
        """実行に要るポートとポリシー、そして**実行の出どころ**を受け取る。

        `sources` は読む snapshot の manifest の `sources`（能力検査の報告に写す。D06 §3）。
        `volume_bars` は出来高を読む入力が読みうる足を返す関数（D06 §10.5 の手順2b）。渡さないと、
        出来高を読む戦略は確かめられないので実行不可になる。

        `spread_table` は幅の表を使う run が読む表の版（D50 第4.3節。実装 PR 3）。合成（`app`）が
        run の設定の表の版の参照から読み込んで渡す。読めなかったときは `SpreadTableUnavailable` を
        渡す（実行前の能力検査で実行不可になる。D50 第4.3節の (1)）。固定の幅の run では `None`。

        `swap_table` はスワップを計上する run が読む値の版（D29 §4.6。実装 PR 3）。合成（`app`）が
        run の設定の値の版の参照から読み込んで渡す。読めなかったときは `SwapTableUnavailable` を
        渡す（run の失敗になる。D29 §4.6 の (4)）。計上しない run では `None`。

        コード・依存 lock・環境のダイジェストと git の状態は、実行環境の事実であって設定では
        ない（D06 §9.3 の識別の群）。合成（`app`）が解決して渡す。これが無いと、成果物から
        「どのコード・どの依存・どの環境で作られたか」を後から確かめられず、`RunId` が
        ADR-0006 の4つのダイジェストから来ていることも検証できない。
        """
        self._runtime = runtime
        self._context = context
        self._sink = output_sink
        self._allocator = allocator
        self._feed = feed
        self._execution_series = execution_series
        self._calendar = calendar
        self._risk_policy = risk_policy
        self._execution_policy = execution_policy
        self._cost_model = cost_model
        self._conversion_policy = conversion_policy
        self._symbol_spec = symbol_spec
        self._symbol_spec_ref = symbol_spec_ref
        self._calendar_ref = calendar_ref
        self._integrity = integrity
        self._trace_sink = trace_sink
        self._result_writer = result_writer
        self._code_digest = code_digest
        self._lock_digest = lock_digest
        self._env_digest = env_digest
        self._git_commit = git_commit
        self._git_dirty = git_dirty
        self._intrabar = intrabar_series
        self._timeframe_refs = timeframe_refs
        self._priority = strategy_priority
        self._minutes = minutes
        self._mt5 = mt5_capability
        self._publication_rows = publication_rows
        self._history_resets = history_resets
        self._conversion = conversion
        self._swap_table = swap_table
        self._spread_table = spread_table
        self._volume_bars = volume_bars
        self._sources = sources

    def config_digest(self, config: RunConfig) -> ConfigDigest:
        """この実行の `ConfigDigest`（D06 §9.3）。

        合成（`app`）が `RunId` を組み立てるときにも同じ値が要るので、外から呼べるように
        している。銘柄仕様・カレンダー・時間足定義の版参照も対象に含む。
        """
        return config_digest_of(
            config,
            symbol_spec_ref=self._symbol_spec_ref,
            calendar_ref=self._calendar_ref,
            timeframe_def_refs=self._timeframe_refs,
        )

    def run(self, config: RunConfig, compiled: CompiledStrategy) -> BacktestResult:
        """1回の run を実行し、結果 DTO を返す。"""
        if not isinstance(config, RunConfig):
            raise KernelValueError("RunBacktest.run requires a RunConfig")
        self._require_swap_inputs(config)
        self._require_spread_inputs(config)
        # 識別子の検査は**何かを書き出す前に**行う。manifest を作る段になって初めて気付くと、
        # 表だけが書かれて manifest の無いディレクトリが残り、既存成果物の検査（ADR-0006）
        # のせいで直した再実行まで塞がれてしまう。
        config_digest = self.config_digest(config)
        expected = run_id_of(config_digest, self._code_digest, self._lock_digest, self._env_digest)
        if expected != self._allocator.run_id:
            raise KernelValueError(
                "the allocator's RunId must be digest(ConfigDigest, CodeDigest, LockDigest,"
                f" EnvDigest) = {expected}, got {self._allocator.run_id} (ADR-0006)"
            )
        report = capability_report(
            config,
            compiled,
            integrity=self._integrity,
            execution_policy=self._execution_policy,
            cost_model=self._cost_model,
            symbol_spec=self._symbol_spec,
            intrabar_series=self._intrabar,
            execution_series=self._execution_series,
            mt5=self._mt5,
            conversion_policy=self._conversion_policy,
            conversion=self._conversion,
            spread_table=self._spread_table,
            calendar=self._calendar,
            minutes=self._minutes,
            volume_bars=self._volume_bars,
            sources=self._sources,
        )
        engine = BacktestEngine(
            config=config,
            compiled=compiled,
            runtime=self._runtime,
            context=self._context,
            output_sink=self._sink,
            allocator=self._allocator,
            feed=self._feed,
            execution_series=self._execution_series,
            calendar=self._calendar,
            risk_policy=self._risk_policy,
            execution_policy=self._execution_policy,
            cost_model=self._cost_model,
            conversion_policy=self._conversion_policy,
            symbol_spec=self._symbol_spec,
            capability_report=report,
            intrabar_series=self._intrabar,
            strategy_priority=self._priority,
            minutes=self._minutes,
            conversion_quotes=None if self._conversion is None else self._conversion.quotes,
            swap_table=self._swap_table,
            # 読めた表だけを渡す（読めなければ能力検査で止まり、エンジンは幅を引かない）。
            spread_table=self._spread_table
            if isinstance(self._spread_table, SpreadTable)
            else None,
        )
        try:
            engine.execute()
        except KernelValueError as error:
            # 確定単位の検査に落ちたときだけ、直前の状態と理由を残す（D06 §4.4）。**例外はそのまま
            # 送出する**ので、画面の文と終了コードは変わらず、結果・manifest・判断履歴も書かない。
            self._save_failed_unit(engine, error, config, config_digest)
            raise
        swap_modeled = config.swap_table_ref is not None
        # スワップの付与の表（表23）は計上する run だけが書き・載せる（D29 §5.1）。
        tables = trace_tables_for(swap_modeled=swap_modeled)

        rows = dict(engine.rows)
        # 表20（公開記録）と表22（準備のやり直し）は run の開始の時に snapshot と戦略の宣言から
        # 決定的に作ったもの（D06 §9.2 v1.11・§18.10）。能力検査で止まった run には書かない。
        if report.runnable:
            rows[TraceTable.PUBLICATIONS] = self._publication_rows
            rows[TraceTable.HISTORY_RESETS] = self._history_resets
        for table in tables:
            self._trace_sink.write(table, rows[table])
        gaps = engine.gap_counts
        counts = ResumptionCounts(
            resumptions=engine.resumption_count,
            stop_gap_fills=gaps[GapKind.STOP_GAP],
            take_profit_gap_fills=gaps[GapKind.TAKE_PROFIT_GAP],
            deferred_fills=gaps[GapKind.DEFERRED_FILL],
            expired_in_unrecorded=engine.expired_in_unrecorded_count,
            history_resets=len(rows[TraceTable.HISTORY_RESETS]),
        )

        manifest = RunManifest(
            run_id=self._allocator.run_id,
            config=config,
            config_digest=config_digest,
            code_digest=self._code_digest,
            lock_digest=self._lock_digest,
            env_digest=self._env_digest,
            git_commit=self._git_commit,
            git_dirty=self._git_dirty,
            phases=BACKTEST_PHASES,
            id_allocator_snapshot=self._allocator.snapshot(),
            capability_report=report,
            resolution_hierarchy=self._execution_policy.resolution_hierarchy,
            unresolved_intrabar_count=engine.unresolved_intrabar_count,
            unresolved_intrabar_ratio=_ratio(
                engine.unresolved_intrabar_count, engine.intrabar_conflict_count
            ),
            swap_modeled=swap_modeled,
            status=engine.status.value,
            symbol_spec_ref=self._symbol_spec_ref,
            calendar_ref=self._calendar_ref,
            timeframe_def_refs=self._timeframe_refs,
            reason=engine.failure_reason,
            warnings=engine.warnings,
            time_rule_table_ref=None if self._mt5 is None else self._mt5.coverage.time_rule_table,
            resumption_counts=counts,
        )
        result = BacktestResult(
            run_id=self._allocator.run_id,
            status=engine.status,
            trace_tables={
                table: f"runs/{self._allocator.run_id}/{table.value}.parquet" for table in tables
            },
            capability_report=report,
            manifest_ref=f"runs/{self._allocator.run_id}/manifest.json",
            swap_modeled=swap_modeled,
            unresolved_intrabar_count=engine.unresolved_intrabar_count,
            trade_count=engine.trade_count,
            opportunity_count=engine.opportunity_count,
            summaries=engine.summaries if engine.status is RunStatus.COMPLETED else None,
            swap_assumed_count=engine.swap_assumed_count,
            spread_table_fill_count=engine.spread_table_fill_count,
            spread_table_materials=self._spread_materials(config, engine.spread_table_fill_count),
        )
        self._result_writer.write(result, manifest)
        return result

    def _save_failed_unit(
        self,
        engine: BacktestEngine,
        error: KernelValueError,
        config: RunConfig,
        config_digest: ConfigDigest,
    ) -> None:
        """落ちた確定単位の失敗診断を保存し、保存先（または保存の失敗）を `error` に書き添える。

        保存に失敗しても、元の失敗 `error` を別の例外で置き換えない。
        """
        failure = engine.failed_unit
        if failure is None or failure.error is not error:
            return  # 確定単位の外で出た例外。何も書かない。
        # 封印の期間を読まないと言えるときだけ、値の入りうる物を渡す（D06 §4.4 の注記 9）。
        open_period = _reads_only_research_history(config)
        try:
            saved = self._result_writer.write_failed_unit(
                FailedRunDiagnostics(
                    run_id=self._allocator.run_id,
                    config_digest=config_digest,
                    code_digest=self._code_digest,
                    lock_digest=self._lock_digest,
                    env_digest=self._env_digest,
                    git_commit=self._git_commit,
                    git_dirty=self._git_dirty,
                    unit=failure.unit,
                    error_type=type(error).__name__,
                    error_frames=failure.error_frames(),
                    run_interval=config.run_interval if open_period else None,
                    details=failure if open_period else None,
                )
            )
        except Exception as problem:  # noqa: BLE001 - 元の失敗の理由を消さない
            error.add_note(
                f"確定単位の検査（{failure.unit.value}）で run が止まった。直前の状態と理由は"
                f"保存できなかった: {_problem_text(problem)}"
            )
            return
        error.add_note(
            f"確定単位の検査（{failure.unit.value}）で run が止まった。直前の状態と理由: {saved}"
        )

    def _spread_materials(
        self, config: RunConfig, fill_count: int | None
    ) -> SpreadMaterialCounts | None:
        """幅の表の材料ごとの件数（D50 第6.1節。実装 PR 4 の確認ページ 2 回目の答え 3 = B）。

        表を読めた表を使う run だけ。執行の通貨の全部のマスの和（PR 4 の仮置き 14）。最終検証の run
        でも研究期間の部分だけを数え、封印の期間の件数は入れない（PR 4 の仮置き 12。表の封印の期間の
        部分は件数を持たない）。
        """
        table = self._spread_table
        if fill_count is None or not isinstance(table, SpreadTable):
            return None
        tick, column, both = table.material_days(str(config.execution_series.symbol))
        return SpreadMaterialCounts(tick=tick, column=column, both=both)

    def _require_swap_inputs(self, config: RunConfig) -> None:
        """スワップの計上の入力が揃っていること（D29 §5.4 の検査。組み立ての誤りは例外）。

        計上する run は、設定が値の版の参照を持ち、費用モデルが `swap_modeled=True` で、合成が
        同じ参照の値の版（読めなかったときは `SwapTableUnavailable`）を渡している。計上しない run
        は、参照も値の版も持たず、費用モデルは `swap_modeled=False`。
        """
        ref = config.swap_table_ref
        modeled = ref is not None
        if self._cost_model.swap_modeled != modeled:
            raise KernelValueError(
                "CostModel.swap_modeled must be True exactly when the run config refers to a"
                " swap table version (D29 §5.4)"
            )
        supplied = self._swap_table
        if not modeled:
            if supplied is not None:
                raise KernelValueError(
                    "a swap table was supplied to a run that does not model swap (D29 §5.4)"
                )
            return
        if supplied is None:
            raise KernelValueError(
                "a run that models swap needs the swap table (or why it is unavailable)"
            )
        if supplied.ref != ref:
            raise KernelValueError(
                "the supplied swap table is not the version the run config refers to (D29 §3.6)"
            )

    def _require_spread_inputs(self, config: RunConfig) -> None:
        """幅の表の入力が揃っていること（D50 第6.1節。組み立ての誤りは例外。スワップと同じ形）。

        表を使う run は、設定が表の版の参照を持ち、費用モデルの幅が同じ参照の `TimeTableSpread`
        で、合成が同じ参照の表（読めなかったときは `SpreadTableUnavailable`）を渡している。固定の
        幅の run は、参照も表も持たない。
        """
        ref = config.spread_table_ref
        model = self._cost_model.spread_model
        declared = model.ref if isinstance(model, TimeTableSpread) else None
        if declared != ref:
            raise KernelValueError(
                "the cost model must use a time-table spread of exactly the table version the run"
                " config refers to (D50 §6.1)"
            )
        supplied = self._spread_table
        if ref is None:
            if supplied is not None:
                raise KernelValueError("a spread table was supplied to a fixed-spread run")
            return
        if supplied is None:
            raise KernelValueError(
                "a run that uses a spread table needs the table (or why it is unavailable)"
            )
        if supplied.ref != ref:
            raise KernelValueError(
                "the supplied spread table is not the version the run config refers to (D50 §6.1)"
            )


def _reads_only_research_history(config: RunConfig) -> bool:
    """研究履歴（2024-01-01 より前）だけを読む run と言えるか（言えなければ偽）。

    最終検証の run は封印の partition の並び（`sealed_reads`）を持つ。並びが空でも、run 区間が
    研究履歴の境界を越えれば、言えない側にする。
    """
    return not config.sealed_reads and config.run_interval.end <= SEALED_RESEARCH_UNTIL


def _problem_text(problem: Exception) -> str:
    """保存の失敗の説明。例外の文は値を含みうるので、OS の理由の文のほかは型の名前だけにする。"""
    name = type(problem).__name__
    if isinstance(problem, OSError) and problem.strerror:
        return f"{name}: {problem.strerror}"
    return name


def _ratio(count: int, total: int) -> Decimal:
    """全競合に対する割合（ADR-0030）。競合が無ければ 0。"""
    if total <= 0:
        return _ZERO
    with localcontext(kernel_context()):
        return decimal_from_int(count) / decimal_from_int(total)
