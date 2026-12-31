"""判断時点のフェーズ順と、公開フィード駆動のイベントループ（D06 §4）。

`RunBacktest` は公開フィードのイベント列を `available_at` 順に読み、**同じ時刻のイベントを
1つの判断時点にまとめて** D06 §4.1 の15フェーズを因果順に実行する。戦略ランタイムを呼ぶのは
1つの判断時点で最大2回（run 末尾では最大3回）で、2回目・3回目は**新しい `EventId` を持つ
別の公開バッチ**として渡す（同じ `batch_id` での再呼び出しはランタイムが拒む）。

台帳の現在状態は `AccountLedger` 1つの不変値で表し、エンジンは可変参照を1つだけ持つ。
確定単位は `portfolio.ledger` の関数が組み立て、参照の差し替えは1文で行う（D06 §4.4）。

**ポートの置き場所の差異**: D06 §3 は公開フィード・執行系列・カレンダーの `Protocol` を
`application.ports` に置くとしているが、それらを使うのは1つ下の層の `engine` であり、
`engine` は `application` を import できない（D01 §3.3 の契約 L2c）。そこで構造の定義を
ここに置き、`application.ports` が同じ名前で公開する（記録の書き出し口 `TraceSink` と
`ResultWriter` は `application` だけが使うので `application.ports` にそのまま置く）。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal, localcontext
from typing import Protocol, runtime_checkable

from odyssey_fx.backtest.admission.admission import (
    AdmissionOutcome,
    AttemptAccepted,
    AttemptDecision,
    AttemptRejected,
    decide_close,
    decide_entry,
)
from odyssey_fx.backtest.admission.request_assembly import (
    build_close_payload,
    build_entry_payload,
    build_request,
    entry_output_ids,
    order_payloads,
)
from odyssey_fx.backtest.domain.account import AccountLedger, AccountSpec
from odyssey_fx.backtest.domain.events import OrderEvent
from odyssey_fx.backtest.domain.fills import (
    BarExecutionInterval,
    CostEntry,
    CostKind,
    ExactExecutionTime,
    ExecutionTime,
    FillRecord,
    GapKind,
)
from odyssey_fx.backtest.domain.orders import (
    AcceptedCloseTerms,
    AcceptedEntryTerms,
    AcceptedOrder,
    CloseCause,
    CloseRequest,
    EntryRequest,
    ImmediateAfterFill,
    OrderPayload,
    OrderSide,
    OrderStatus,
    ProtectionHit,
    ReferenceQuote,
    RequestOrigin,
    ScheduledOpen,
)
from odyssey_fx.backtest.domain.policies import (
    ConversionPath,
    ConversionPolicy,
    CostModel,
    ExecutionPolicy,
    FixedSpread,
    RiskPolicy,
    RunConfig,
    SpreadModel,
)
from odyssey_fx.backtest.domain.positions import (
    Position,
    PositionRiskAllocation,
    PositionStatus,
    ProtectionState,
    RiskMeasurement,
)
from odyssey_fx.backtest.domain.reservations import ReservationState
from odyssey_fx.backtest.engine.clock import PhaseClock
from odyssey_fx.backtest.engine.phases import (
    BACKTEST_PHASES,
    PHASE_ADMISSION,
    PHASE_EXECUTION_BAR_COMPLETE,
    PHASE_EXECUTION_OPEN,
    PHASE_LEDGER_UPDATE,
    PHASE_ORDER_EXPIRY,
    PHASE_P5_ORDER_INTENT,
    PHASE_POST_FILL_ADMISSION,
    PHASE_POST_FILL_EVALUATION,
    PHASE_RUN_END,
)
from odyssey_fx.backtest.engine.run_end import final_summaries
from odyssey_fx.backtest.execution.cost_model import FillPurpose, cost_entries
from odyssey_fx.backtest.execution.emergency import (
    gap_breaches_stop,
    needs_emergency_close,
    protection_base_price,
)
from odyssey_fx.backtest.execution.fill_model import fill_price
from odyssey_fx.backtest.execution.protection_hits import (
    ChildBars,
    IntrabarResolution,
    ResolutionMethod,
    resolve_intrabar,
    touches,
)
from odyssey_fx.backtest.execution.spread import RunSpread
from odyssey_fx.backtest.portfolio.conversion import (
    ConversionFailure,
    ConversionQuotes,
    ConversionUnavailable,
    RouteHop,
    identity_path,
    observe_path,
    rate_of,
    require_usable,
    resolve_route,
)
from odyssey_fx.backtest.portfolio.ledger import (
    LedgerSnapshot,
    commit_close_acceptance,
    commit_close_fill,
    commit_entry_acceptance,
    commit_entry_fill,
    commit_immediate_close,
    commit_order_termination,
    snapshot_of,
)
from odyssey_fx.backtest.portfolio.mtm import unrealized
from odyssey_fx.backtest.trace.failed_unit import CommitUnit, FailedCommitUnit
from odyssey_fx.backtest.trace.manifest import DataCapabilityReport
from odyssey_fx.backtest.trace.recorder import (
    CompositeRow,
    EvidenceKind,
    EvidenceRecord,
    ManagementApplication,
    MarketObservationRef,
    ResumptionRow,
    SubstitutionOwner,
    SwapAccrualRow,
    TraceTable,
)
from odyssey_fx.backtest.trace.result import FinalSummaries, RunStatus
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import (
    AllocationId,
    AttemptId,
    EvaluationId,
    EventId,
    EvidenceId,
    FillId,
    IdAllocator,
    OpportunityId,
    OutputId,
    PositionId,
)
from odyssey_fx.common.money import (
    ConversionRate,
    CurrencyCode,
    Money,
    Price,
    Quantity,
    RoundingDirection,
    decimal_from_int,
    kernel_context,
)
from odyssey_fx.common.reason import (
    CarryNotAllowedDetail,
    DataErrorDetail,
    PositionClosedDetail,
    Reason,
    ReasonCode,
    RunEndDetail,
)
from odyssey_fx.common.refs import EvidenceRef, PolicyRef
from odyssey_fx.common.symbol import SymbolSpec
from odyssey_fx.common.time import Interval, PhaseSet, ProcessingPoint, UtcTime
from odyssey_fx.marketdata.domain.bar import Bar, BarKey
from odyssey_fx.marketdata.domain.calendar import TradingCalendar, trading_day_ends
from odyssey_fx.marketdata.domain.series import PriceBasis, SeriesId
from odyssey_fx.marketdata.domain.spread_table import SpreadTable
from odyssey_fx.marketdata.domain.swap_table import (
    SwapLookupMiss,
    SwapTable,
    SwapTableUnavailable,
)
from odyssey_fx.strategy.compiler.compiled import CompiledStrategy
from odyssey_fx.strategy.declarations.evaluation import RuntimeEventKind
from odyssey_fx.strategy.declarations.refs import MarketDataField
from odyssey_fx.strategy.records.payloads import (
    AccountContext,
    ClosePosition,
    PositionContext,
    SetTakeProfit,
    TradeDirection,
    UpdateStop,
)
from odyssey_fx.strategy.records.records import OutputRecord
from odyssey_fx.strategy.runtime.confirmation import ConfirmationAttempt
from odyssey_fx.strategy.runtime.opportunities import (
    OpportunityTransition,
    ValidityRecheck,
    ValidityRecheckOutcome,
)
from odyssey_fx.strategy.runtime.ports import (
    AdmissionNotice,
    BarClosure,
    PublicationBatch,
    RuntimeEventNotice,
    StrategyRuntime,
)
from odyssey_fx.strategy.runtime.requests import (
    EntryProposal,
    Failed,
    ManagementRequest,
    RuntimeStepResult,
    SubstitutedInput,
)
from odyssey_fx.strategy.runtime.waiting import WaitEvent

__all__ = [
    "BacktestEngine",
    "Calendar",
    "EngineContext",
    "ExecutionSeries",
    "IntrabarSeries",
    "MinuteObservation",
    "PublicationFeed",
    "PublicationEventView",
    "TraceOutputSink",
    "decision_times",
    "mid_bar_resumption_minutes",
]

_ZERO = decimal_from_int(0)

#: 「判断時刻と同じ時刻に始まる執行足も候補に含める」ための最小の後戻り。
#: 執行系列の足を探す操作は**より後**に始まる足を返すため、判断時点と同時刻に
#: 始まる足（因果順序上まだ到来していない最初の始値）を候補にするにはここだけ1マイクロ秒
#: 手前から探す（D06 §7.1・§5.3）。
_TINY = timedelta(microseconds=1)

#: 直前の週の終わりを探す窓（診断に載せる `session_close` を求めるためだけに使う）。
_ONE_WEEK = timedelta(days=7)

#: 換算の脚（1 分足）の長さ。
_ONE_MINUTE = timedelta(minutes=1)

#: スワップの値の単位の数量（0.1 Lot = 1 万通貨。D29 §4.2、K4）。
_SWAP_UNITS = decimal_from_int(10000)


# --- ポート（構造） ----------------------------------------------------------


@runtime_checkable
class _KindView(Protocol):
    """公開イベントの種別（`marketdata.application` の列挙を値として読む）。"""

    @property
    def value(self) -> str: ...


@runtime_checkable
class PublicationEventView(Protocol):
    """公開イベント1件（D03 §7.1 の4種）。

    種別の列挙そのものは `marketdata.application` にあり `backtest` から import できない
    （契約 F6）。そこで**値として読める種別**と、系列・足・発生時刻だけを構造として要求する。
    """

    @property
    def kind(self) -> _KindView: ...

    @property
    def series(self) -> SeriesId: ...

    @property
    def bar_key(self) -> BarKey: ...

    @property
    def at(self) -> UtcTime: ...


@runtime_checkable
class PublicationFeed(Protocol):
    """`available_at` 順の公開イベント列（D06 §3・§4.3）。

    **形の差異**: D06 §3 の表は `events(interval)` という操作を挙げているが、この口を実装
    するのは `marketdata.application` の公開フィード（D01 §4）であり、そちらは `events` を
    **タプルの項目**として持ち、反復できる値になっている。操作として要求すると本物の
    フィードが構造的に満たさなくなり、合成のためだけの薄い適合層が1つ増える。そこで
    **反復できること**だけを要求し、run 区間で絞るのはエンジン側で行う（区間の外の
    イベントを処理しないという規則は変わらない）。
    """

    def __iter__(self) -> Iterator[PublicationEventView]: ...


@runtime_checkable
class ExecutionSeries(Protocol):
    """執行用系列（D03 §6.3 の4操作）。

    `next_bar_key_after` が**実在する足**を返すのに対し、`next_scheduled_open_after` は
    カレンダーと時間足定義から決まる**予定上の足**を返す。候補の始値は後者から決める
    （D06 §5.3。実ファイルの欠損を候補選択に使わない）。前者は、実際に読んだ足を根拠記録
    へ載せるときだけ使う。
    """

    def bar(self, bar_key: BarKey) -> Bar | None: ...

    def open_of(self, bar_key: BarKey) -> Price | None: ...

    def next_bar_key_after(self, moment: UtcTime) -> BarKey | None: ...

    def next_scheduled_open_after(self, moment: UtcTime) -> BarKey | None: ...


@runtime_checkable
class IntrabarSeries(Protocol):
    """足内競合を解決する下位足の供給（D06 §7.4）。

    D06 §3 の `ExecutionSeries` は単一系列の3操作しか持たず、下位足を時系列順に走査する
    操作が無い。階層が2段以上のときだけ使う。
    """

    def bars_in(self, series: SeriesId, interval: Interval) -> tuple[Bar, ...]: ...


@runtime_checkable
class ResumptionView(Protocol):
    """再開の分 1 つ（D06 §18.4）。"""

    @property
    def minute(self) -> UtcTime: ...

    @property
    def unrecorded_from(self) -> UtcTime: ...

    @property
    def unrecorded_minutes(self) -> int: ...


@runtime_checkable
class MinuteObservation(Protocol):
    """MT5 経路の執行系列の銘柄の 1 分足と無記録の分（D06 §18.3〜§18.5）。

    渡されたとき（MT5 経路の snapshot の run）だけ、エンジンは無記録の分では判定せず、再開の分で
    ギャップ・待っていた成行を処理し、無記録の分を含む執行足を 1 分足で走査する。HistData の経路では
    渡さない（`None`）ので、第7節の規則のまま動く（D06 §18.1）。
    """

    @property
    def minute_series(self) -> SeriesId: ...

    def minute_bars_in(self, interval: Interval) -> tuple[Bar, ...]: ...

    def minute_bar_at(self, minute: UtcTime) -> Bar | None: ...

    def last_bar_before(self, moment: UtcTime) -> Bar | None: ...

    def resumption_at(self, minute: UtcTime) -> ResumptionView | None: ...

    def resumptions_in(self, interval: Interval) -> Sequence[ResumptionView]: ...

    def is_unrecorded(self, minute: UtcTime) -> bool: ...


#: カレンダーは `marketdata.domain` の型をそのまま受ける（D01 §4）。使う操作は
#: `sessions`（休場を取り除いた取引セッション）と `weekly_session_at`（休場を適用する前の
#: 週の開場区間。週末持ち越し禁止の判定だけに使う。D03 §3.4、D06 §5.3）。
Calendar = TradingCalendar


class TraceOutputSink:
    """戦略ランタイムからの出力記録の受け口（D05 §6.1 の `OutputSink`）。

    出力記録は**ここで受け取った分だけ**を表1 へ書き、`RuntimeStepResult.outputs` を再送
    しない（同じ `output_id` の行が二重に入り、出力件数が水増しになる。D06 §4.2）。
    """

    __slots__ = ("_records",)

    def __init__(self) -> None:
        self._records: list[OutputRecord[object]] = []

    def emit(self, records: tuple[OutputRecord[object], ...]) -> None:
        """ランタイムが送出した出力記録を貯める。"""
        self._records.extend(records)

    def drain(self) -> tuple[OutputRecord[object], ...]:
        """貯めた記録を取り出して空にする。"""
        drained = tuple(self._records)
        self._records.clear()
        return drained


class EngineContext:
    """建玉・口座の時点情報をランタイムへ供給する（D05 §6.1 の `RuntimeContextView`）。

    エンジンが1 run に1つ持つ**可変の実行コンテキスト**であり、台帳への参照を1つだけ持つ
    （D06 §1 の例外）。読み取り時点より後に確定した値は含めない。段階2の項目はいずれも
    約定または管理要求の適用で確定済みの値である。
    """

    __slots__ = ("equity", "ledger")

    def __init__(self, spec: AccountSpec) -> None:
        self.ledger = AccountLedger.opened(spec)
        self.equity = spec.initial_balance

    def position_context(self, at: UtcTime, position_id: PositionId | None) -> object | None:
        """建玉の時点情報（`position_id` が `None` なら開いている唯一の建玉）。"""
        del at
        if position_id is None:
            positions = self.ledger.open_positions()
            if len(positions) != 1:
                return None
            position = positions[0]
        else:
            found = self.ledger.positions.get(position_id)
            if found is None or not found.is_open:
                return None
            position = found
        return PositionContext(
            position_id=position.position_id,
            symbol=position.symbol,
            direction=(
                TradeDirection.LONG if position.side is OrderSide.BUY else TradeDirection.SHORT
            ),
            quantity=position.quantity,
            entry_price=position.entry_price,
            effective_stop_loss=position.protection.stop_loss,
            effective_take_profit=position.protection.take_profit,
            opened_at=position.opened_at,
        )

    def account_context(self, at: UtcTime) -> object:
        """口座の時点情報（段階2の部品は読まない）。"""
        del at
        return AccountContext(
            account_id=self.ledger.account_id,
            currency=self.ledger.currency,
            balance=self.ledger.balance,
            equity=self.equity,
            consumed_risk=self.ledger.consumed(),
        )


@dataclass(frozen=True, slots=True)
class _DecisionEvents:
    """1つの判断時点に属する公開イベント（D06 §4.2・§4.3）。"""

    bar_complete: BarKey | None = None
    publications: tuple[BarKey, ...] = ()
    boundaries: tuple[tuple[BarKey, UtcTime], ...] = ()
    execution_open: BarKey | None = None
    #: MT5 経路の執行足の途中の再開の分（D12-115: 再開の分の判断時点で既存の建玉のギャップを処理し、
    #: 建玉だけでも判断時点を作る）。
    resumption: UtcTime | None = None


class _RunFailure(Exception):
    """run を止める失敗（D06 §4.2・§10.4）。

    例外で運ぶのは、失敗が「その判断時点の残りのフェーズをすべて飛ばす」性質のもので、
    戻り値で運ぶとフェーズごとに分岐が増えるためである。捕まえるのは `execute` だけで、
    そこで第10.4節の実行失敗として扱う。

    **どのフェーズで検出したか**を一緒に運ぶ。未約定注文の取消をそのフェーズの処理点で
    刻まないと、受付（rank 10）より前の順位で取消が記録され、判断履歴を処理点の順に
    読み直したときに取消が受付より先に来てしまう（D06 §5.1 の遷移5 はどのフェーズでも
    起こりうる）。
    """

    def __init__(self, reason: Reason, phase: str) -> None:
        super().__init__(f"{reason} in {phase}")
        self.reason = reason
        self.phase = phase


class BacktestEngine:
    """1つの run を決定論的に実行する参照実装（D06 §4）。"""

    def __init__(
        self,
        *,
        config: RunConfig,
        compiled: CompiledStrategy,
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
        capability_report: DataCapabilityReport,
        intrabar_series: IntrabarSeries | None = None,
        strategy_priority: int = 0,
        phases: PhaseSet = BACKTEST_PHASES,
        minutes: MinuteObservation | None = None,
        conversion_quotes: ConversionQuotes | None = None,
        swap_table: SwapTable | SwapTableUnavailable | None = None,
        spread_table: SpreadTable | None = None,
    ) -> None:
        self._config = config
        # 時刻で変わる幅（D50 第4.3節。実装 PR 3）。幅の表を使う run だけが表を持つ。固定の幅の run
        # では `RunSpread` が費用モデルそのものを返すので、今までと同じ値で動く。作るのは最初に
        # 使うとき（能力検査で止まる run では作らない）。
        self._spread_table = spread_table
        self._run_spread: RunSpread | None = None
        #: 幅の表で幅を付けた約定の件数（表を使う run だけが数える。D50 第6.1節）。表を使う run
        #: かは、読み込めた表の有無ではなく run の設定の参照で決める（表が読めずに能力検査で止まった
        #: run も件数 0 を残し、固定の幅の run の「無し」と区別する。PR 3 の仮置き 18）。
        self._spread_table_fills = 0
        self._uses_spread_table = config.spread_table_ref is not None
        # スワップの付与（D29 §4。実装 PR 3）。計上する run（設定が値の版の参照を持つ run）だけが
        # 使う。計上しない run では何も読まず、処理点も採番も増やさない（D29 §7.4）。
        self._swap = swap_table
        self._swap_modeled = config.swap_table_ref is not None
        #: 日替わり（取引日の終わり）の列と、付与を済ませた次の位置（D29 §4.4 の `R`）。
        self._swap_rollovers: tuple[UtcTime, ...] | None = (
            trading_day_ends(calendar, config.run_interval) if self._swap_modeled else ()
        )
        self._swap_next = 0
        #: 開いている建玉ごとの付与の累計（口座通貨。D29 §4.5。決済で確定損益へ足して消す）。
        self._swap_accrued: dict[PositionId, Money] = {}
        self._swap_assumed = 0
        self._minutes = minutes
        # 換算の経路（D06 v1.20 案 §19.3）。決済通貨が口座通貨と同じなら恒等（空のタプル）で、
        # 脚の供給（`conversion_quotes`）を読まない。組めなければ `None`（能力検査で止まる）。
        self._quotes = conversion_quotes
        self._settlement = config.execution_series.symbol.quote
        self._route: tuple[RouteHop, ...] | None = resolve_route(
            self._settlement,
            config.account.currency,
            frozenset() if conversion_quotes is None else conversion_quotes.symbols,
            conversion_policy,
        )
        # 執行足の途中の分で開いた建玉の、約定の分（D06 §18.5。その足では約定の分から判定する）。
        self._entry_minute: dict[PositionId, UtcTime] = {}
        #: 執行足の途中の再開の分の判断時点で、ギャップまで処理し終えた分（建玉ごと。D12-115）。
        self._scanned_through: dict[PositionId, UtcTime] = {}
        #: 損切りの更新で置き換えられ、新しい水準が有効になるまで有効な保護水準（建玉ごと。D06 §8.3:
        #: 更新は次の執行足から有効なので、それまでの足は前の水準で判定する）。
        self._prior_protection: dict[PositionId, ProtectionState] = {}
        # 「再開」群の件数（D06 §18.10）。
        self._gap_counts: dict[GapKind, int] = dict.fromkeys(GapKind, 0)
        self._expired_in_unrecorded = 0
        self._compiled = compiled
        self._runtime = runtime
        self._context = context
        self._sink = output_sink
        self._allocator = allocator
        self._feed = feed
        self._execution = execution_series
        self._calendar = calendar
        self._risk_policy = risk_policy
        self._execution_policy = execution_policy
        self._cost_model = cost_model
        self._conversion_policy = conversion_policy
        self._symbol_spec = symbol_spec
        self._capability = capability_report
        self._intrabar = intrabar_series
        self._priority = strategy_priority
        self._phases = phases

        self._rows: dict[TraceTable, list[object]] = {table: [] for table in TraceTable}
        self._last_complete: Bar | None = None
        #: 始値を処理し終えた最新の執行足。約定後の受付の候補から外す（D06 §5.3）。
        self._last_opened: BarKey | None = None
        self._status = RunStatus.COMPLETED
        self._failure: Reason | None = None
        self._failed_unit: FailedCommitUnit | None = None
        self._unresolved = 0
        self._conflicts = 0
        self._trade_count = 0
        self._opportunities: set[OpportunityId] = set()
        self._summaries: FinalSummaries | None = None
        self._cost_totals: dict[CostKind, Money] = {}
        self._measurements: dict[PositionId, RiskMeasurement] = {}
        self._entry_opportunities: dict[AttemptId, OpportunityId] = {}
        self._clock: PhaseClock | None = None
        self._last_snapshot_at: ProcessingPoint | None = None
        self._output_evaluations: dict[OutputId, EvaluationId] = {}
        # 表18（確認試行）の主キー `(opportunity_id, bar_key)` から、その行の位置へ。
        # ランタイムは `step` ごとに作った・書き換えた試行だけを返すので、同じ鍵の2件目は
        # 行を足さずに置き換える（D06 §9.2、Q26 決定）。
        self._attempt_rows: dict[tuple[OpportunityId, BarKey], int] = {}
        self._warnings: list[str] = []
        #: 直前の台帳 snapshot の時価評価に使った換算の経路（建玉が無ければ `None`）。run の末尾の
        #: 3 集計が同じ率 `X_end` を使う（D06 v1.20 案 §19.6 の (3)）。
        self._end_path: ConversionPath | None = None

    # --- 読み出し -----------------------------------------------------------

    @property
    def rows(self) -> dict[TraceTable, tuple[object, ...]]:
        """表ごとに集めた行（`TraceSink` へ渡す）。"""
        return {table: tuple(values) for table, values in self._rows.items()}

    @property
    def warnings(self) -> tuple[str, ...]:
        """run 中に残した診断（run manifest の警告群、D06 §7.5 の手順6）。

        結果を変えない出来事のうち、後から監査するために残す必要があるものを入れる。
        理由コード（D02 §8.1）の語彙には当てはまらないので、文章として残す。
        """
        return tuple(self._warnings)

    @property
    def status(self) -> RunStatus:
        """run の結末。"""
        return self._status

    @property
    def failure_reason(self) -> Reason | None:
        """失敗した場合の理由。"""
        return self._failure

    @property
    def failed_unit(self) -> FailedCommitUnit | None:
        """検査に落ちた確定単位（D06 §4.4）。`execute` が例外で止まったときだけありうる。"""
        return self._failed_unit

    @property
    def summaries(self) -> FinalSummaries | None:
        """末尾の3集計（正常完走のときだけ）。"""
        return self._summaries

    @property
    def unresolved_intrabar_count(self) -> int:
        """順序を観測できないまま損切りを採った件数（ADR-0030）。"""
        return self._unresolved

    @property
    def intrabar_conflict_count(self) -> int:
        """足内で両側に触れた件数（割合の分母）。"""
        return self._conflicts

    @property
    def trade_count(self) -> int:
        """決済まで終わった建玉の数。"""
        return self._trade_count

    @property
    def opportunity_count(self) -> int:
        """判断履歴に現れた取引機会の総数。"""
        return len(self._opportunities)

    @property
    def ledger(self) -> AccountLedger:
        """現在の台帳（テストと最終集計が読む）。"""
        return self._context.ledger

    @property
    def gap_counts(self) -> dict[GapKind, int]:
        """再開の分での約定の区分ごとの件数（D06 §18.10 の「再開」群）。"""
        return dict(self._gap_counts)

    @property
    def spread_table_fill_count(self) -> int | None:
        """幅の表で幅を付けた約定の件数（固定の幅の run は `None`。D50 第6.1節）。

        表を使う run（run の設定が表の版の参照を持つ run）は、表が読めずに能力検査で止まっても
        件数（0）を返す。
        """
        return self._spread_table_fills if self._uses_spread_table else None

    @property
    def expired_in_unrecorded_count(self) -> int:
        """無記録の中で期限切れになった注文の数（D06 §18.10）。"""
        return self._expired_in_unrecorded

    @property
    def swap_assumed_count(self) -> int | None:
        """仮定付きの値を使った付与の件数（D29 §5.4）。計上しない run では `None`。"""
        return self._swap_assumed if self._swap_modeled else None

    @property
    def resumption_count(self) -> int:
        """表21 の行数（run 区間の執行系列の再開の分の数）。"""
        return len(self._rows[TraceTable.RESUMPTIONS])

    # --- 実行 ---------------------------------------------------------------

    def execute(self) -> None:
        """run 区間のイベントを読み、判断時点ごとに15フェーズを実行する（D06 §4.2）。"""
        if not self._capability.runnable:
            self._status = RunStatus.FAILED_CAPABILITY
            self._failure = self._capability.reason
            return
        unavailable = self._swap_unavailable()
        if unavailable is not None:
            # 計上する run が参照する値の版を読めない（無い・承認前など）か、日替わりを数えられ
            # ないカレンダー。架空の値で埋めずに run の失敗にする（D29 §4.6 の (4)、D06 §10.4）。
            self._status = RunStatus.FAILED_DATA_ERROR
            self._failure = self._swap_reason(unavailable)
            self._finalize_tables()
            return
        run_end = self._config.run_interval.end
        self._seed_last_complete()
        grouped = self._grouped_decision_events()
        # 末尾の判断時点（`run_end`）は最後に別に処理する（D06 §10.1）。
        for decision_time in decision_times(grouped, self._config.run_interval)[:-1]:
            events = grouped[decision_time]
            if events == _DecisionEvents(resumption=decision_time) and not (
                self._context.ledger.open_positions()
            ):
                # 執行足の途中の再開の分だけの判断時点は、建玉があるときだけ作る（D12-115）。
                continue
            try:
                self._decision_point(decision_time, grouped[decision_time], is_run_end=False)
            except _RunFailure as failure:
                self._fail(decision_time, failure)
                self._finalize_tables()
                return
        try:
            self._decision_point(run_end, grouped.get(run_end, _DecisionEvents()), is_run_end=True)
        except _RunFailure as failure:
            self._fail(run_end, failure)
        self._finalize_tables()

    def decision_times(self) -> tuple[UtcTime, ...]:
        """run 区間の判断時点の列挙（時刻順。末尾の判断時点 `run_end` を最後に含む）。

        公開イベントの時刻と執行足の途中の再開の分（D06 §18.5）から作る。建玉の無いときに
        執行足の途中の再開の分だけの判断時点を飛ばすこと（D12-115）は含めない（建玉の有無に
        よらない列挙。古さとずれの集計（D18 §4.2）の処理点の集合 (1) と照合するため）。
        """
        return decision_times(self._grouped_decision_events(), self._config.run_interval)

    def _grouped_decision_events(self) -> dict[UtcTime, _DecisionEvents]:
        """判断時刻ごとのイベント（公開イベントと執行足の途中の再開の分）。"""
        grouped = self._group_events()
        self._add_mid_bar_resumptions(grouped)
        return grouped

    def _seed_last_complete(self) -> None:
        """MT5 経路: run の開始の直前の執行足が全分無記録なら、
        最後に作られた執行足を「最新の執行足」に
        する（D06 §18.9 の 5、D12-91 (a)）。

        run の開始と同時に終わる執行足が作られていれば、その `ExecutionBarComplete` が run の最初の
        判断時点で `_last_complete` を埋める（HistData の経路と同じ）。
        作られていない（全分無記録）と、
        参照価格・評価価格の出どころが無いまま受付が `DATA_ERROR` になるので、
        最後に記録のある分を含む
        執行足（終値はその分の終値、観測時刻はその分の開始）を使う。約定には使わない。
        """
        if self._minutes is None:
            return
        start = self._config.run_interval.start
        # 補うのは run の開始の直前の分が無記録のときだけ。休場（週末など）の後では補わない（足が
        # 存在しない区間であり、全分無記録の執行足ではない。D03 §15.4）。
        if not self._minutes.is_unrecorded(start - timedelta(minutes=1)):
            return
        last_minute = self._minutes.last_bar_before(start)
        if last_minute is None:
            return
        probe = last_minute.bar_start - timedelta(days=1)
        for _ in range(200):
            key = self._execution.next_bar_key_after(probe)
            if key is None or key.bar_start > last_minute.bar_start:
                return
            bar = self._execution.bar(key)
            if bar is not None and bar.bar_start <= last_minute.bar_start < bar.bar_end:
                if bar.bar_end < start:
                    self._last_complete = bar
                return
            probe = key.bar_start

    def _add_mid_bar_resumptions(self, grouped: dict[UtcTime, _DecisionEvents]) -> None:
        """MT5 経路: 執行足の途中の再開の分を判断時点に足す（D06 §18.5、D12-115）。

        執行足の最初の観測の分（`ExecutionOpen` の分）は始値の段で処理するので足さない。それ以外の
        再開の分で、既存の建玉のギャップをその分の判断時点で処理する（人間の決定「再開の分の判断
        時点で処理する（建玉だけでも判断時点を作る）」。原文は D12 §0.1.30）。
        """
        if self._minutes is None:
            return
        run = self._config.run_interval
        for minute in mid_bar_resumption_minutes(
            (resumption.minute for resumption in self._minutes.resumptions_in(run)),
            self._first_observed_containing,
            run,
        ):
            grouped[minute] = replace(grouped.get(minute, _DecisionEvents()), resumption=minute)

    def _first_observed_containing(self, minute: UtcTime) -> UtcTime | None:
        """`minute` を含む作られた執行足の最初の観測の分（足が無ければ `None`）。"""
        bar = self._execution_bar_containing(minute)
        return None if bar is None else bar.first_observed_at

    def _execution_bar_containing(self, minute: UtcTime) -> Bar | None:
        """`minute` を含む作られた執行足（無ければ `None`）。"""
        probe = minute - timedelta(days=1)
        found: Bar | None = None
        for _ in range(2000):
            key = self._execution.next_bar_key_after(probe)
            if key is None or key.bar_start > minute:
                break
            bar = self._execution.bar(key)
            if bar is not None and bar.bar_start <= minute < bar.bar_end:
                found = bar
            probe = key.bar_start
        return found

    def _group_events(self) -> dict[UtcTime, _DecisionEvents]:
        """公開イベントを判断時刻ごとにまとめる（D06 §4.2・§4.3）。"""
        buckets: dict[UtcTime, dict[str, object]] = {}
        execution_series = self._config.execution_series
        run_interval = self._config.run_interval
        for event in self._feed:
            if not _event_in_run(event.at, run_interval):
                # run 区間の外のイベントは処理しない。末尾の時刻ちょうどのイベントは
                # 末尾の判断時点が使うので残す（D06 §10.1 の手順1・2）。
                continue
            bucket = buckets.setdefault(event.at, {"publications": [], "boundaries": []})
            kind = event.kind.value
            if kind == "EXECUTION_BAR_COMPLETE" and event.series == execution_series:
                bucket["bar_complete"] = event.bar_key
            elif kind == "EXECUTION_OPEN" and event.series == execution_series:
                bucket["execution_open"] = event.bar_key
            elif kind == "PUBLICATION":
                publications = bucket["publications"]
                assert isinstance(publications, list)  # noqa: S101 - 直前で list を置いている
                publications.append(event.bar_key)
            elif kind == "SCHEDULED_BOUNDARY":
                boundaries = bucket["boundaries"]
                assert isinstance(boundaries, list)  # noqa: S101 - 直前で list を置いている
                boundaries.append((event.bar_key, event.at))
        grouped: dict[UtcTime, _DecisionEvents] = {}
        for moment, bucket in buckets.items():
            publications = bucket["publications"]
            boundaries = bucket["boundaries"]
            assert isinstance(publications, list)  # noqa: S101
            assert isinstance(boundaries, list)  # noqa: S101
            bar_complete = bucket.get("bar_complete")
            execution_open = bucket.get("execution_open")
            grouped[moment] = _DecisionEvents(
                bar_complete=bar_complete if isinstance(bar_complete, BarKey) else None,
                publications=tuple(publications),
                boundaries=tuple(boundaries),
                execution_open=execution_open if isinstance(execution_open, BarKey) else None,
            )
        return grouped

    def _fail(self, decision_time: UtcTime, failure: _RunFailure) -> None:
        """実行失敗（D06 §10.4）。未約定注文を取消し、予約を解放する。

        取消は**失敗を検出したフェーズ**の処理点で刻む（D06 §5.1 の遷移5）。常に期限の
        フェーズで刻むと、同じ判断時点で受け付けた注文の取消が受付より前の順位になり、
        判断履歴を処理点の順に読み直したときに因果順が逆転する。
        """
        self._status = RunStatus.FAILED_DATA_ERROR
        self._failure = failure.reason
        # 同じ判断時点の時計をそのまま使う。作り直すと通し番号が 0 に戻り、その判断時点で
        # 既に刻んだ処理点と同じ値になってしまう（D02 §3.3 の全順序が壊れる）。
        clock = self._clock
        if clock is None or clock.decision_time != decision_time:  # pragma: no cover - 防御
            clock = PhaseClock(self._phases, decision_time)
        detail = failure.reason.detail if failure.reason.code is ReasonCode.DATA_ERROR else None
        cancel_reason = Reason(ReasonCode.DATA_ERROR, detail)
        for order in self._context.ledger.pending_orders():
            self._terminate_order(
                order, OrderStatus.CANCELED, cancel_reason, clock.next(failure.phase)
            )
        # 取消で予約が解放された状態を最後の台帳 snapshot に残す（D06 §8.1）。残さないと、
        # 予約の表は `RELEASED` なのに最後の snapshot はその額を消費済みとして数えたままに
        # なり、失敗した run の記録が口座の状態について食い違う。
        # 失敗の原因が時価評価の換算不可なら、同じ処理点では換算できないので、資産は直前に
        # 評価できた値のまま残す（建玉を架空の率で評価しない。D06 v1.20 案 §19.9。仮置き）。
        self._record_snapshot(clock.next(failure.phase), fallback_equity=True)

    # --- 確定単位 ------------------------------------------------------------

    @contextmanager
    def _commit_unit(self, unit: CommitUnit, at: ProcessingPoint) -> Iterator[None]:
        """1つの確定単位（D06 §4.4）を囲み、その中で検査に落ちたら直前の状態と理由を残す。

        囲むのは、単位に入れる記録を作り始めてから台帳を差し替えるまで。受けるのは不変条件の違反
        （`KernelValueError`）だけで、**同じ例外をそのまま送出し直す**。データの不整合による run の
        失敗（`_RunFailure`）とほかの例外には触れない。差し替えが済んだ後（記録の行を出す所）で出た
        例外も、その単位の検査の失敗とは呼ばない（`before` がもう直前の状態でないため）。
        """
        before = self._context.ledger
        accrued = dict(self._swap_accrued)
        try:
            yield
        except KernelValueError as error:
            if self._context.ledger is before:
                self._failed_unit = FailedCommitUnit(
                    unit=unit,
                    at=at,
                    error=error,
                    ledger=before,
                    last_equity=self._context.equity,
                    last_snapshot_at=self._last_snapshot_at,
                    swap_accrued=accrued,
                    run_failure=self._failure,
                )
            raise

    def _terminate_order(
        self,
        order: AcceptedOrder,
        to_status: OrderStatus,
        reason: Reason,
        at: ProcessingPoint,
        *,
        expired_in_unrecorded: bool | None = None,
    ) -> None:
        """未約定注文の終端（期限・取消）を1つの確定単位で行い、記録する（D06 §4.4）。"""
        with self._commit_unit(CommitUnit.ORDER_TERMINATION, at):
            event = OrderEvent(
                event_id=self._allocator.next(EventId),
                order_id=order.order_id,
                from_status=OrderStatus.PENDING,
                to_status=to_status,
                at=at,
                reason=reason,
                expired_in_unrecorded=expired_in_unrecorded,
            )
            self._context.ledger = commit_order_termination(self._context.ledger, event=event)
        self._emit(TraceTable.ORDER_EVENTS, event)

    # --- 1つの判断時点 -------------------------------------------------------

    def _decision_point(
        self, decision_time: UtcTime, events: _DecisionEvents, *, is_run_end: bool
    ) -> None:
        clock = PhaseClock(self._phases, decision_time)
        # 失敗したときの取消も同じ時計で刻む（`_fail` が読む）。
        self._clock = clock

        # 予定した候補の足が来ないまま過ぎた注文は、**期限切れ（rank 2）より前に**見つける
        # （D06 §10.4）。期限の後に検査すると、候補の足が無いまま期限を過ぎた注文が普通の
        # `EXPIRED` として畳まれ、データの欠損が「取引が成立しなかっただけ」として静かに
        # 通ってしまう。末尾の判断時点でも行う（末尾だけ飛ばすと、最後の公開イベントと
        # run_end のあいだで欠けた足が検査されないまま `RUN_END` の取消で終わる）。
        self._require_scheduled_opens_arrived(
            decision_time, events.execution_open, is_run_end=is_run_end
        )

        self._phase_bar_complete(clock, events)
        self._phase_ledger_update(clock)
        self._phase_order_expiry(clock)

        first = self._phase_publication(clock, events)
        proposals: tuple[EntryProposal, ...] = ()
        management: tuple[ManagementRequest, ...] = ()
        if first is not None:
            proposals = first.proposals
            management = first.management_requests

        # rank 10 の直前: 第1回の `step` が返した損切り水準の更新を建玉へ適用する（D06 §4.2 の
        # 手順6・§8.3、Q25 決定）。受付のリスク審査は適用し終えた保護水準を読む。
        self._apply_protection_updates(
            clock, management, phase=PHASE_ADMISSION, is_run_end=is_run_end
        )
        notices = self._phase_admission(clock, proposals, management, is_run_end=is_run_end)

        opened: list[RuntimeEventNotice] = []
        if not is_run_end:
            if events.execution_open is not None:
                opened = self._phase_execution_open(clock, events.execution_open)
            elif events.resumption is not None:
                self._phase_mid_bar_resumption(clock, events.resumption)

        post = self._phase_post_fill_evaluation(
            clock, notices, tuple(opened), is_run_end=is_run_end
        )
        if post is not None:
            self._phase_post_fill_admission(clock, post, is_run_end=is_run_end)

        if is_run_end:
            self._phase_run_end(clock)

    # --- rank 0: 執行足の終了 ------------------------------------------------

    def _phase_bar_complete(self, clock: PhaseClock, events: _DecisionEvents) -> None:
        if events.bar_complete is None:
            # 完了した執行足の無い判断時点でも、未処理の日替わり（`r ≤ T`）を済ませる
            # （D29 §4.4）。
            self._accrue_swaps(clock, through=clock.decision_time)
            return
        bar = self._execution.bar(events.bar_complete)
        if bar is None:
            raise _RunFailure(
                self._data_error(events.bar_complete, "execution bar is missing"),
                PHASE_EXECUTION_BAR_COMPLETE,
            )
        # D29 §4.4 の手順 1: 足の開始までの未処理の日替わり（`r ≤ s`）。足が欠けて判断時点が
        # 飛んだときに複数ありうる。
        self._accrue_swaps(clock, through=bar.bar_start)
        self._last_complete = bar
        for current in self._context.ledger.open_positions():
            # その足の開始前に有効だった保護水準だけを判定の対象にする（D06 §7.3）。更新が次の足
            # から有効なら、この足は前の水準で判定する（D06 §8.3）。
            position = self._effective_view(current, bar.bar_start)
            if position is None:
                continue
            if self._needs_minute_scan(position, bar):
                self._scan_minutes(clock, position, bar)
                continue
            self._resolve_protection(clock, position, bar)
        # D29 §4.4 の手順 3: 足の中の日替わり（`s < r ≤ T`）。手順 2（保護水準）で閉じた建玉
        # は日替わりより前に閉じたので付けない（仮置き 3【決定】）。
        self._accrue_swaps(clock, through=clock.decision_time)

    # --- rank 0 の中: スワップの付与（D29 §4。計上する run だけ） --------------------------

    def _swap_unavailable(self) -> str | None:
        """計上する run が付与を始められない理由（無ければ `None`）。"""
        if not self._swap_modeled:
            return None
        if isinstance(self._swap, SwapTableUnavailable):
            return f"the swap table cannot be read: {self._swap.cause}"
        if self._swap is None:  # pragma: no cover - RunBacktest が組み立てで確かめる
            return "the run models swap but no swap table was supplied"
        if self._swap_rollovers is None:
            return (
                "the trading calendar has no single trading-day boundary, so rollovers cannot"
                " be counted (D29 §4.1)"
            )
        return None

    def _swap_reason(self, cause: str) -> Reason:
        """スワップの付与の失敗の理由（値を書かない。日付・通貨ペア・識別子だけ）。"""
        series = self._config.execution_series
        return Reason(
            ReasonCode.DATA_ERROR,
            DataErrorDetail(
                symbol=series.symbol,
                timeframe=series.timeframe,
                field="swap",
                expected_interval=None,
                observed_interval=None,
                cause=cause,
            ),
        )

    def _accrue_swaps(self, clock: PhaseClock, *, through: UtcTime) -> None:
        """`through` までの未処理の日替わりごとに、開いている建玉へ付与する（D29 §4.4）。

        日替わり `r` の対象は約定の実行時刻で `入場 < r` の建玉（ここで開いている建玉は
        `r` より後に閉じる。D29 §4.1、仮置き 3【決定】）。済ませた日替わりは二度と付けない。
        """
        if not self._swap_modeled:
            return
        rollovers = self._swap_rollovers
        table = self._swap
        if rollovers is None or not isinstance(table, SwapTable):  # pragma: no cover
            return
        while self._swap_next < len(rollovers) and rollovers[self._swap_next] <= through:
            rollover = rollovers[self._swap_next]
            for position in self._context.ledger.open_positions():
                if position.opened_at.time < rollover:
                    self._accrue_one(clock, table, position, rollover)
            self._swap_next += 1

    def _accrue_one(
        self, clock: PhaseClock, table: SwapTable, position: Position, rollover: UtcTime
    ) -> None:
        """1 つの建玉 × 1 回の日替わりの付与（D29 §4.2・§4.3・§4.5）。

        金額（決済通貨建て）= 数量 ÷ 10,000 × 値（仮置き 4・5【決定】）。付与の処理点の率で
        口座通貨に直して固定する（仮置き 6【決定】）。丸めない（仮置き 7【決定】）。0 の行
        （仮定付き）も同じ経路を通す。`balance` は変えず、建玉の付与の累計に積む（D29-5）。
        """
        trade_date = rollover.value.astimezone(self._calendar.tz).date()
        side = "LONG" if position.side is OrderSide.BUY else "SHORT"
        found = table.lookup(trade_date, str(position.symbol), side)
        if isinstance(found, SwapLookupMiss):
            raise _RunFailure(
                self._swap_reason(
                    f"no swap value for {position.symbol} {side} on {trade_date.isoformat()}"
                    f" in the swap table version {table.ref.version_id} ({found.value};"
                    " D29 §4.6)"
                ),
                PHASE_EXECUTION_BAR_COMPLETE,
            )
        at = clock.next(PHASE_EXECUTION_BAR_COMPLETE)
        path = self._path_or_fail(at.time, PHASE_EXECUTION_BAR_COMPLETE)
        account = self._config.account.currency
        with localcontext(kernel_context()):
            settlement = position.quantity.units / _SWAP_UNITS * found.value
            converted = settlement * path.rate
        evidence: EvidenceId | None = None
        if not path.is_identity:
            evidence = self._evidence(
                at,
                EvidenceKind.SWAP_ACCRUAL,
                position_id=position.position_id,
                conversion_paths=(path,),
                market_refs=self._leg_market_refs(path),
                policy_refs=(self._config.conversion_policy_ref,),
            ).evidence_id
        amount = Money(converted, account)
        previous = self._swap_accrued.get(position.position_id)
        self._swap_accrued[position.position_id] = amount if previous is None else previous + amount
        if found.assumed:
            self._swap_assumed += 1
        self._emit(
            TraceTable.SWAP_ACCRUALS,
            SwapAccrualRow(
                position_id=position.position_id,
                rollover_at=rollover,
                side=position.side,
                quantity=position.quantity,
                table_date=trade_date.isoformat(),
                value=found.value,
                assumed=found.assumed,
                amount_settlement=Money(settlement, self._settlement),
                amount_account=amount,
                at=at,
                conversion_evidence_id=evidence,
            ),
        )

    def _phase_mid_bar_resumption(self, clock: PhaseClock, minute: UtcTime) -> None:
        """執行足の途中の再開の分の判断時点（D06 §18.4 の順 1・§18.5、D12-115）。

        その分より前の 1 分足を時刻の順に走査して到達を見て（高値・安値。既に確定した分だけ）、
        到達が無ければ再開の分の始値のギャップを見る。処理点は始値の段（rank 11）。その分の
        高値・安値はまだ確定していないので、執行足の終わりの走査で見る。
        """
        bar = self._execution_bar_containing(minute)
        if bar is None:  # pragma: no cover - 判断時点を足すときに確かめている
            return
        for current in self._context.ledger.open_positions():
            position = self._effective_view(current, bar.bar_start)
            if position is None:
                continue
            self._scan_minutes(clock, position, bar, until=minute, phase=PHASE_EXECUTION_OPEN)
        self._record_snapshot(clock.next(PHASE_EXECUTION_OPEN))

    def _resolve_protection(self, clock: PhaseClock, position: Position, bar: Bar) -> None:
        fill_id = self._allocator.next(FillId)
        visited: list[Bar] = []
        resolution = resolve_intrabar(
            position_id=position.position_id,
            side=position.side,
            protection=position.protection,
            parent=bar,
            hierarchy=self._execution_policy.resolution_hierarchy,
            # 親足と子足は同じマスに入る（足はマスをまたがない。D50 第4.2節・P4）。
            spread_model=self._spread_at(bar.bar_start),
            fill_id=fill_id,
            child_bars=self._child_bars(),
            visited=visited,
        )
        if resolution is None:
            return
        if resolution.method is not ResolutionMethod.SINGLE_HIT:
            self._conflicts += 1
            if resolution.method is ResolutionMethod.UNRESOLVED_SL_PRIORITY:
                self._unresolved += 1
        level = (
            position.protection.stop_loss
            if resolution.verdict is CloseCause.STOP_LOSS
            else position.protection.take_profit
        )
        if level is None:  # pragma: no cover - 利確が無ければ利確には触れない
            raise KernelValueError("a take profit verdict requires a take profit level")
        self._engine_close(
            clock,
            position=position,
            cause=resolution.verdict,
            phase=PHASE_EXECUTION_BAR_COMPLETE,
            base_price=level,
            spread_applied=False,
            execution_time=BarExecutionInterval(bar_key=bar.key, interval=bar.interval),
            eligibility=ProtectionHit(
                position_id=position.position_id,
                protection_version=position.protection.version,
                execution_bar_key=bar.key,
            ),
            fill_id=fill_id,
            scanned=tuple(visited),
        )
        self._emit(TraceTable.INTRABAR_RESOLUTIONS, resolution)

    def _needs_minute_scan(self, position: Position, bar: Bar) -> bool:
        """執行足を 1 分足で走査するか（D06 §18.5）。

        執行足に無記録の分が 1 つでもあるとき、またはその足の中で再開の分（始値の分より後）の約定が
        あったときは、親の 4 本値の高値・安値で始めず 1 分足を時刻の順に走査する（親の高値・安値は
        無記録の分の前後の飛びを含み、どちらに先に届いたかもギャップの始値も表せない。ADR-0030）。
        """
        if self._minutes is None or bar.coverage is None:
            return False
        if not bar.coverage.is_fully_observed:
            return True
        entry = self._entry_minute.get(position.position_id)
        return entry is not None and bar.bar_start < entry < bar.bar_end

    def _scan_minutes(
        self,
        clock: PhaseClock,
        position: Position,
        bar: Bar,
        *,
        until: UtcTime | None = None,
        phase: str = PHASE_EXECUTION_BAR_COMPLETE,
    ) -> None:
        """1 分足を時刻の順に走査して保護水準の到達を決める（D06 §18.4 の順 6・§18.5・§18.6）。

        - 再開の分（無記録の直後の最初の記録のある分）では、まず始値のギャップを見る（順 1）。
        損切りを
          越えていれば始値で（決済側の滑りを不利に）、利確を越えていれば利確の水準で決済する。ただし
          執行足の最初の観測の分（`ExecutionOpen` の分）のギャップは始値の段で処理済みなので見ない。
        - その他の分では高値・安値で到達を見る。同じ分で両方に届けば損切り
          （`UNRESOLVED_SL_PRIORITY`。ADR-0030）。
        - 執行足の途中で開いた建玉は、約定した分から判定する（約定より前の分は見ない）。
        - `until` を渡したとき（執行足の途中の再開の分の判断時点。D12-115）は、
        その分より前の分だけを
          走査し、到達が無ければ `until` の分の始値のギャップを見る。ギャップを処理し終えた分は
          執行足の終わりの走査でギャップを見直さない。到達の方法の印は、その時点で確定している分
          だけから決める（未来の分を読まない）。
        """
        assert self._minutes is not None  # noqa: S101 - _needs_minute_scan が保証する
        entry = self._entry_minute.get(position.position_id)
        start = entry if entry is not None and bar.bar_start < entry else bar.bar_start
        end = bar.bar_end if until is None else until
        scanned = self._minutes.minute_bars_in(Interval(start=start, end=end))
        through = self._scanned_through.get(position.position_id)
        if not scanned and until is None:
            return
        protection = position.protection
        any_stop = any(
            touches(position.side, protection, item, self._spread_at(item.bar_start))[0]
            for item in scanned
        )
        any_take = any(
            touches(position.side, protection, item, self._spread_at(item.bar_start))[1]
            for item in scanned
        )
        open_minute = bar.first_observed_at
        visited: list[Bar] = []
        for minute_bar in scanned:
            visited.append(minute_bar)
            if (
                minute_bar.bar_start != open_minute
                and minute_bar.bar_start != entry
                and (through is None or through < minute_bar.bar_start)
            ):
                resumption = self._minutes.resumption_at(minute_bar.bar_start)
                if resumption is not None and self._gap_close(
                    clock,
                    position,
                    bar,
                    minute_bar,
                    resumption.unrecorded_minutes,
                    phase=phase,
                ):
                    return
            stop_hit, take_hit = touches(
                position.side, protection, minute_bar, self._spread_at(minute_bar.bar_start)
            )
            if not stop_hit and not take_hit:
                continue
            if stop_hit and take_hit:
                method = ResolutionMethod.UNRESOLVED_SL_PRIORITY
                verdict = CloseCause.STOP_LOSS
            else:
                method = (
                    ResolutionMethod.RESOLVED_BY_CHILD
                    if any_stop and any_take
                    else ResolutionMethod.SINGLE_HIT
                )
                verdict = CloseCause.STOP_LOSS if stop_hit else CloseCause.TAKE_PROFIT
            if method is not ResolutionMethod.SINGLE_HIT:
                self._conflicts += 1
                if method is ResolutionMethod.UNRESOLVED_SL_PRIORITY:
                    self._unresolved += 1
            level = (
                protection.stop_loss if verdict is CloseCause.STOP_LOSS else protection.take_profit
            )
            if level is None:  # pragma: no cover - 利確が無ければ利確には触れない
                raise KernelValueError("a take profit verdict requires a take profit level")
            fill_id = self._allocator.next(FillId)
            self._engine_close(
                clock,
                position=position,
                cause=verdict,
                phase=phase,
                base_price=level,
                spread_applied=False,
                execution_time=BarExecutionInterval(
                    bar_key=minute_bar.key, interval=minute_bar.interval
                ),
                eligibility=ProtectionHit(
                    position_id=position.position_id,
                    protection_version=protection.version,
                    execution_bar_key=bar.key,
                ),
                fill_id=fill_id,
                scanned=tuple(visited),
            )
            self._emit(
                TraceTable.INTRABAR_RESOLUTIONS,
                IntrabarResolution(
                    position_id=position.position_id,
                    parent_bar_key=bar.key,
                    method=method,
                    series_used=(bar.series, self._minutes.minute_series),
                    verdict=verdict,
                    fill_id=fill_id,
                    resolved_child_bar_key=(
                        minute_bar.key if method is ResolutionMethod.RESOLVED_BY_CHILD else None
                    ),
                ),
            )
            return
        if until is None:
            return
        # 再開の分の始値のギャップ（D06 §18.4 の順 1）。
        self._scanned_through[position.position_id] = until
        resumed = self._minutes.minute_bar_at(until)
        resumption = self._minutes.resumption_at(until)
        if resumed is None or resumption is None or until in (open_minute, entry):
            return  # pragma: no cover - 判断時点は記録のある再開の分にだけ作る
        self._gap_close(clock, position, bar, resumed, resumption.unrecorded_minutes, phase=phase)

    def _gap_close(
        self,
        clock: PhaseClock,
        position: Position,
        bar: Bar,
        minute_bar: Bar,
        unrecorded_minutes: int,
        *,
        phase: str,
    ) -> bool:
        """再開の分の始値のギャップで決済する（D06 §18.4 の順 1、§18.7）。決済したら真。

        損切りを越えた始値はその始値を基準に（決済側の滑りを不利な向きに）、利確を越えた始値は
        利確の水準を基準価格にする（有利な側の滑りは取らない。D12-77 (a)）。始値は 1 つの側にしか
        無いので、損切りと利確を同時に越えることは無い。
        """
        protection = position.protection
        open_price = minute_bar.open
        spread = self._spread_at(minute_bar.bar_start)
        side = OrderSide.SELL if position.side is OrderSide.BUY else OrderSide.BUY
        if gap_breaches_stop(position.side, protection, open_price, spread):
            base, spread_applied = protection_base_price(
                side, protection.stop_loss, open_price, spread
            )
            cause = CloseCause.STOP_LOSS
            kind = GapKind.STOP_GAP
        elif protection.take_profit is not None and _gap_reaches_take_profit(
            position.side, protection.take_profit, open_price, spread
        ):
            base, spread_applied = protection.take_profit, False
            cause = CloseCause.TAKE_PROFIT
            kind = GapKind.TAKE_PROFIT_GAP
        else:
            return False
        self._engine_close(
            clock,
            position=position,
            cause=cause,
            phase=phase,
            base_price=base,
            spread_applied=spread_applied,
            execution_time=ExactExecutionTime(time=minute_bar.bar_start),
            eligibility=ProtectionHit(
                position_id=position.position_id,
                protection_version=protection.version,
                execution_bar_key=bar.key,
            ),
            fill_id=self._allocator.next(FillId),
            gap=(kind, unrecorded_minutes),
        )
        return True

    def _child_bars(self) -> ChildBars | None:
        if self._intrabar is None:
            return None
        series = self._intrabar
        return lambda child, interval: series.bars_in(child, interval)

    # --- rank 1: 台帳更新 ----------------------------------------------------

    def _phase_ledger_update(self, clock: PhaseClock) -> None:
        at = clock.next(PHASE_LEDGER_UPDATE)
        self._record_snapshot(at)

    def _record_snapshot(self, at: ProcessingPoint, *, fallback_equity: bool = False) -> None:
        path: ConversionPath | None = None
        try:
            equity, path = self._equity(at)
        except _RunFailure:
            if not fallback_equity:
                raise
            equity = self._context.equity
        self._context.equity = equity
        snapshot: LedgerSnapshot = snapshot_of(self._context.ledger, at, equity)
        self._emit(TraceTable.LEDGER_SNAPSHOTS, snapshot)
        # 根拠記録が「どの時点の口座 snapshot を見たか」を指せるようにする。
        self._last_snapshot_at = at
        if path is not None and not path.is_identity:
            # 時価評価の換算の経路を根拠記録に残す（D06 v1.20 案 §19.6 の (3)、規則8。恒等換算
            # だけの処理点では行を作らない。仮置き C1-10）。
            self._evidence(
                at,
                EvidenceKind.MARK_TO_MARKET,
                conversion_paths=(path,),
                market_refs=self._leg_market_refs(path),
                policy_refs=(self._config.conversion_policy_ref,),
            )
        self._end_path = path

    def _equity(self, at: ProcessingPoint) -> tuple[Money, ConversionPath | None]:
        """含み損益込みの資産と、評価に使った換算の経路（D06 §8.1・Q13 決定、v1.20 案 §19.6 (3)）。

        建玉が無ければ換算しない（経路は `None`。D06 §19.5）。含み損益は決済通貨の価格の差に
        処理点の率 `X_m` を掛けて口座通貨にする。換算できなければ run の失敗。
        """
        phase = at.phase.name
        ledger = self._context.ledger
        equity = ledger.balance
        positions = ledger.open_positions()
        if not positions:
            return equity, None
        if self._last_complete is None:
            raise _RunFailure(
                Reason(
                    ReasonCode.DATA_ERROR,
                    DataErrorDetail(
                        symbol=self._config.execution_series.symbol,
                        timeframe=self._config.execution_series.timeframe,
                        field="close",
                        expected_interval=None,
                        observed_interval=None,
                        cause="no completed execution bar is available to value open positions",
                    ),
                ),
                phase,
            )
        path = self._path_or_fail(at.time, phase)
        for position in positions:
            equity = equity + unrealized(
                position,
                self._last_complete.close,
                self._spread_at(_close_cell_time(self._last_complete)),
                ledger.currency,
                rate=None if path.is_identity else path.rate,
            )
            # スワップの付与の累計は含み損益として資産に入る（D29 §4.5。計上する run だけ）。
            accrued = self._swap_accrued.get(position.position_id)
            if accrued is not None:
                equity = equity + accrued
        return equity, path

    # --- rank 2: 期限 --------------------------------------------------------

    def _phase_order_expiry(self, clock: PhaseClock) -> None:
        decision_time = clock.decision_time
        for order in self._context.ledger.pending_orders():
            if order.expires_at > decision_time:
                continue
            in_unrecorded: bool | None = None
            if self._minutes is not None:
                # 期限が来た直前の分が無記録か（D06 §18.10 の表8 の列。D12-86 の記録）。
                in_unrecorded = self._minutes.is_unrecorded(_minute_floor(order.expires_at - _TINY))
                if in_unrecorded:
                    self._expired_in_unrecorded += 1
            self._terminate_order(
                order,
                OrderStatus.EXPIRED,
                Reason(ReasonCode.EXPIRED),
                clock.next(PHASE_ORDER_EXPIRY),
                expired_in_unrecorded=in_unrecorded,
            )

    # --- rank 3〜9: 公開と第1回の評価 ----------------------------------------

    def _phase_publication(
        self, clock: PhaseClock, events: _DecisionEvents
    ) -> RuntimeStepResult | None:
        if not events.publications and not events.boundaries:
            return None
        closes = tuple(
            BarClosure(bar_key=key, interval=self._interval_of(key, end))
            for key, end in events.boundaries
        )
        batch = PublicationBatch(
            batch_id=self._allocator.next(EventId),
            decision_time=clock.decision_time,
            phases=self._phases,
            available_bars=events.publications,
            scheduled_closes=closes,
        )
        # 第1回の `step` は rank 4〜9 を担う。失敗したらその最後のフェーズで刻む。
        return self._step(batch, PHASE_P5_ORDER_INTENT, clock)

    def _interval_of(self, bar_key: BarKey, bar_end: UtcTime) -> Interval:
        """足の実際の区間（名目の長さから再計算しない、D06 §4.3）。"""
        return Interval(start=bar_key.bar_start, end=bar_end)

    def _step(self, batch: PublicationBatch, phase: str, clock: PhaseClock) -> RuntimeStepResult:
        """戦略ランタイムを1回呼び、記録を判断履歴へ移す（D06 §4.2）。

        取引機会の遷移が持つ処理点は、**エンジンの時計で番号を振り直す**（D02 §3.3）。
        ランタイムは自分の `step` の中で 0 から数えるため、そのまま残すとエンジンが同じ
        フェーズで刻んだ記録（受付の判断、保護水準の適用、台帳 snapshot）と
        `(時刻, フェーズ, 通し番号)` が重なり、判断履歴を処理点の順に読み直したときに
        どちらが先だったのかが決まらない。フェーズはランタイムが選んだものをそのまま使い、
        番号だけを engine の採番列へ載せ替える。
        """
        result = self._runtime.step(batch)
        self._record_step(result, clock)
        # 停止判定（D06 §4.2 の「停止判定」段落が正本）。記録を判断履歴へ移した後に行う
        # （失敗の診断を判断履歴から消さない）。失敗した `step` の提案と管理要求は一切
        # 使わない。
        # (a) 評価の失敗（`Failed`）が1件以上ある。
        failed = next(
            (record.outcome for record in result.evaluations if isinstance(record.outcome, Failed)),
            None,
        )
        if failed is not None:
            raise _RunFailure(failed.reason, phase)
        # (b) 有効性の再検査が「読めず失敗した」（`MISSING_FAILED`）。再検査は評価の外側で
        # 実行されるので評価記録を作らず、この列にしか失敗が現れない（D05 §7.3）。
        missing = next(
            (
                recheck
                for recheck in result.validity_rechecks
                if recheck.outcome is ValidityRecheckOutcome.MISSING_FAILED
            ),
            None,
        )
        if missing is not None:
            assert missing.reason is not None  # noqa: S101 - `ValidityRecheck` の不変条件
            raise _RunFailure(missing.reason, phase)
        return result

    def _record_step(
        self, result: RuntimeStepResult, clock: PhaseClock, *, phase: str | None = None
    ) -> None:
        """1回の `step` の記録を判断履歴へ移す（D06 §4.2 の手順5・9・11、§9.2）。

        - 表1: `OutputSink` で受け取った出力記録（戻り値の `outputs` は再送しない）。
        - 表2: 評価記録。表17: 評価記録が持つ遡った入力を、その評価の `evaluation_id` と
          組み合わせて1件ずつ（D06 §9.2 の「＋ その要求の `evaluation_id`」）。
        - 表3・16・19: 取引機会の遷移・待機の出来事・有効性の再検査。**処理点の番号をエンジン
          の時計で振り直す**（D06 §4.4）。3種類はランタイムの `step` 内で1本の通し番号を
          共有している（D05 §6.6）ので、ランタイムが刻んだ処理点の順に並べてから振り直し、
          3種類をまたいだ前後関係を保つ。フェーズはランタイムが選んだものをそのまま使う
          （`phase` を渡したときだけ、そのフェーズで刻む。run 末尾の第3回）。
        - 表18: 確認試行。主キー `(opportunity_id, bar_key)` で既存の行を置き換える。
        """
        for record in self._sink.drain():
            # 出力から評価へ辿れるようにしておく（根拠記録の `evaluation_ids`）。
            self._output_evaluations[record.output_id] = record.evaluation_id
            self._emit(TraceTable.OUTPUTS, record)
        for evaluation in result.evaluations:
            self._emit(TraceTable.EVALUATIONS, evaluation)
            for substitution in evaluation.substitutions:
                self._emit(
                    TraceTable.INPUT_SUBSTITUTIONS,
                    CompositeRow(
                        primary=SubstitutionOwner(evaluation_id=evaluation.evaluation_id),
                        parts=(("", SubstitutedInput, substitution),),
                    ),
                )
        stamped: list[OpportunityTransition | WaitEvent | ValidityRecheck] = [
            *result.transitions,
            *result.wait_events,
            *result.validity_rechecks,
        ]
        stamped.sort(key=lambda stamp: (stamp.at.phase.rank, stamp.at.sequence))
        for stamp in stamped:
            at = clock.next(stamp.at.phase.name if phase is None else phase)
            if isinstance(stamp, OpportunityTransition):
                self._opportunities.add(stamp.opportunity_id)
                self._emit(
                    TraceTable.OPPORTUNITY_TRANSITIONS,
                    replace(stamp, at=at, phase=at.phase),
                )
            elif isinstance(stamp, WaitEvent):
                self._emit(TraceTable.WAIT_EVENTS, replace(stamp, at=at))
            else:
                self._emit(TraceTable.VALIDITY_RECHECKS, replace(stamp, at=at))
        for attempt in result.confirmation_attempts:
            self._record_attempt(attempt)

    def _record_attempt(self, attempt: ConfirmationAttempt) -> None:
        """確認試行を表18 へ書く。同じ主キーの行があれば置き換える（D06 §9.2、Q26 決定）。"""
        rows = self._rows[TraceTable.CONFIRMATION_ATTEMPTS]
        index = self._attempt_rows.get(attempt.key)
        if index is None:
            self._attempt_rows[attempt.key] = len(rows)
            rows.append(attempt)
        else:
            rows[index] = attempt

    # --- rank 10: 受付 -------------------------------------------------------

    def _phase_admission(
        self,
        clock: PhaseClock,
        proposals: Sequence[EntryProposal],
        management: Sequence[ManagementRequest],
        *,
        is_run_end: bool,
    ) -> tuple[AdmissionNotice, ...]:
        payloads: list[OrderPayload] = []
        for proposal in proposals:
            payloads.append(
                build_entry_payload(
                    proposal,
                    compiled_ref=self._compiled.compiled_ref,
                    exit_instance_id=self._exit_instance_id(),
                    default_valid_for=self._execution_policy.entry_valid_for,
                )
            )
        for request in management:
            if isinstance(request.action, ClosePosition):
                payloads.append(
                    build_close_payload(
                        request, close_valid_for=self._execution_policy.close_valid_for
                    )
                )
        if not payloads:
            return ()
        return self._admit(
            clock,
            order_payloads(payloads, strategy_priority=self._priority),
            phase=PHASE_ADMISSION,
            is_run_end=is_run_end,
        )

    def _exit_instance_id(self) -> str | None:
        exit_ref = self._compiled.roles.exit
        return None if exit_ref is None else exit_ref.instance_id

    def _admit(
        self,
        clock: PhaseClock,
        payloads: Sequence[OrderPayload],
        *,
        phase: str,
        is_run_end: bool,
    ) -> tuple[AdmissionNotice, ...]:
        """全順序に並んだ要求を1件ずつ逐次確定する（D06 §6.3）。"""
        notices: list[AdmissionNotice] = []
        for payload in payloads:
            unit = (
                CommitUnit.ENTRY_ACCEPTANCE
                if isinstance(payload, EntryRequest)
                else CommitUnit.CLOSE_ACCEPTANCE
            )
            with self._commit_unit(unit, clock.peek(phase)):
                outcome = self._admit_one(clock, payload, phase=phase, is_run_end=is_run_end)
            if not isinstance(payload, EntryRequest):
                # 決済要求は取引機会を持たないので通知しない（D06 §6.6）。
                continue
            decision = outcome.decision
            notices.append(
                AdmissionNotice(
                    opportunity_id=payload.opportunity_id,
                    attempt_id=decision.attempt_id,
                    accepted=isinstance(decision, AttemptAccepted),
                    reason=None if isinstance(decision, AttemptAccepted) else decision.reason,
                )
            )
        return tuple(notices)

    def _admit_one(
        self, clock: PhaseClock, payload: OrderPayload, *, phase: str, is_run_end: bool
    ) -> AdmissionOutcome:
        decision_time = clock.decision_time
        origin = RequestOrigin.STRATEGY
        evidence_ref = self._evidence(
            clock.peek(phase),
            EvidenceKind.ORDER_REQUEST,
            output_ids=entry_output_ids(payload),
            market_refs=self._reference_market_refs(),
        )
        request = build_request(
            payload,
            allocator=self._allocator,
            run_id=self._allocator.run_id,
            account_id=self._config.account.account_id,
            strategy_id=self._compiled.strategy_ref.strategy_id,
            created_at=clock.next(phase),
            origin=origin,
            evidence_ref=evidence_ref,
        )
        self._emit(TraceTable.ORDER_REQUESTS, request)
        if isinstance(payload, EntryRequest):
            self._entry_opportunities[request.attempt_id] = payload.opportunity_id
        expires_at = decision_time + payload.valid_for
        candidate, carry = self._candidate(
            decision_time,
            expires_at,
            is_entry=isinstance(payload, EntryRequest),
            after_open=phase == PHASE_POST_FILL_ADMISSION,
        )
        run_end = self._config.run_interval.end if is_run_end else None
        accepted_at = clock.next(phase)

        path: ConversionPath | None = None
        if isinstance(payload, EntryRequest):
            quote, decision_bid = self._reference_quote(payload.side)
            conversion: ConversionRate | None
            conversion_failure: Reason | None = None
            try:
                path = self._path_at(decision_time)
            except ConversionUnavailable as error:
                # 受付で換算できない: 受付前拒否（DATA_ERROR）。経路まで組めていれば根拠記録に残す
                # （D06 v1.20 案 §19.6 の (1)、仮置き C1-8）。
                path = error.path
                conversion = None
                conversion_failure = self._conversion_reason(error)
            else:
                conversion = rate_of(path, self._settlement, self._config.account.currency)
            outcome = decide_entry(
                request,
                ledger=self._context.ledger,
                allocator=self._allocator,
                accepted_at=accepted_at,
                expires_at=expires_at,
                candidate=candidate,
                execution_series=self._config.execution_series,
                execution_policy_ref=self._config.execution_policy_ref,
                risk_policy=self._risk_policy,
                risk_policy_ref=self._config.risk_policy_ref,
                # 参照価格の足のマスの幅（受付の保護水準の向きの検査。D50 第4.3節）。
                cost_model=self._cost_at_last_close(),
                symbol_spec=self._symbol_spec,
                reference_quote=quote,
                decision_bid=decision_bid,
                adverse_fill_limit=self._execution_policy.adverse_fill_limit(payload.symbol),
                conversion=conversion,
                new_assessment_id=lambda: self._allocator.next(EvidenceId),
                evidence_ref=evidence_ref,
                run_end=run_end,
                carry_not_allowed=carry,
                conversion_failure=conversion_failure,
            )
        else:
            outcome = decide_close(
                request,
                ledger=self._context.ledger,
                allocator=self._allocator,
                accepted_at=accepted_at,
                expires_at=expires_at,
                eligibility=candidate,
                execution_series=self._config.execution_series,
                execution_policy_ref=self._config.execution_policy_ref,
                evidence_ref=evidence_ref,
                run_end=run_end,
                carry_not_allowed=carry,
            )
        self._record_outcome(outcome, clock, phase, path=path)
        return outcome

    def _record_outcome(
        self,
        outcome: AdmissionOutcome,
        clock: PhaseClock,
        phase: str,
        *,
        path: ConversionPath | None = None,
    ) -> None:
        self._emit(TraceTable.ATTEMPT_DECISIONS, _decision_row(outcome.decision))
        if outcome.assessment is not None:
            self._emit(TraceTable.RISK_ASSESSMENTS, outcome.assessment)
            # 受付の換算の経路（D06 v1.20 案 §19.6 の (1)）。恒等換算の run は今までどおり恒等の
            # 経路を 1 件入れる。円以外で経路まで組めなかった（観測が無い）なら空。
            if self._route == ():
                paths: tuple[ConversionPath, ...] = (identity_path(clock.decision_time),)
            else:
                paths = () if path is None else (path,)
            self._evidence(
                clock.peek(phase),
                EvidenceKind.ADMISSION,
                attempt_id=outcome.assessment.attempt_id,
                evidence_id=outcome.assessment.assessment_id,
                conversion_paths=paths,
                policy_refs=(self._config.risk_policy_ref, self._config.execution_policy_ref),
                market_refs=(
                    *self._reference_market_refs(),
                    *(self._leg_market_refs(path) if path is not None else ()),
                ),
            )
        if not outcome.accepted or outcome.order is None or outcome.acceptance_event is None:
            return
        ledger = self._context.ledger
        if outcome.reservation is not None:
            self._context.ledger = commit_entry_acceptance(
                ledger,
                order=outcome.order,
                event=outcome.acceptance_event,
                reservation=outcome.reservation,
            )
        else:
            self._context.ledger = commit_close_acceptance(
                ledger, order=outcome.order, event=outcome.acceptance_event
            )
        self._emit(TraceTable.ORDERS, outcome.order)
        self._emit(TraceTable.ORDER_EVENTS, outcome.acceptance_event)

    def _candidate(
        self,
        decision_time: UtcTime,
        expires_at: UtcTime,
        *,
        is_entry: bool,
        after_open: bool = False,
    ) -> tuple[ScheduledOpen | None, CarryNotAllowedDetail | None]:
        """候補の始値を固定する（D06 §5.3・§7.1）。

        `entry_delay_bars` のぶんだけ最初の適格 open を見送るのは**新規エントリーだけ**で、
        決済要求には適用しない（D06 §7.1）。決済まで遅らせると、戦略が求めた時点より後の
        価格で約定し、建玉がその間だけ余計に晒される。

        候補は**カレンダーと執行系列の足スケジュール**から決め、将来価格も実ファイルの欠損も
        候補選択に使わない（D06 §5.3）。実在する足から探すと、休場でない区間で足が欠けて
        いるだけで候補が先へずれ、欠損の有無が受付結果を変えてしまう。

        `after_open` は約定後の受付（rank 13）で立てる。rank 11 で始値を処理し終えた足は候補にせず、
        次の執行足から選ぶ（D06 §5.3）。MT5 経路で始値の分が無記録なら、同じ時刻に始まる足の
        始値はまだ来ていないので、候補に残す。
        """
        key = self._first_candidate_key(decision_time)
        if after_open and key is not None and key == self._last_opened:
            key = self._execution.next_scheduled_open_after(key.bar_start)
        delay = self._execution_policy.entry_delay_bars if is_entry else 0
        for _ in range(delay):
            if key is None:
                break
            key = self._execution.next_scheduled_open_after(key.bar_start)
        if key is None:
            return None, None
        open_time = key.bar_start
        carry = self._carry_not_allowed(decision_time, open_time)
        if carry is not None:
            return None, carry
        if open_time >= expires_at:
            return None, None
        return ScheduledOpen(bar_key=key, open_time=open_time), None

    def _first_candidate_key(self, decision_time: UtcTime) -> BarKey | None:
        """因果順序上まだ到来していない最初の**予定上の**執行足（同時刻の足を含む）。"""
        return self._execution.next_scheduled_open_after(decision_time - _TINY)

    def _carry_not_allowed(
        self, decision_time: UtcTime, open_time: UtcTime
    ) -> CarryNotAllowedDetail | None:
        """候補が**週末**をまたぐか（D06 §5.3）。UTC の土日判定には置き換えない。

        判定にはカレンダーの「休場を適用する前の週の開場区間」を使う（D03 §3.4 の
        `weekly_session_at`）。休場を取り除いた取引セッション（`sessions`）で判定すると、
        祝日や短縮セッションをまたぐ候補まで週末持ち越しとして拒否される。この規則が
        禁じているのは**週末の持ち越し**であり、平日の休場は有効時間の問題（`NO_CANDIDATE`）
        として扱う（2026-09-22 の人間の決定。PR #19）。
        """
        if open_time <= decision_time:
            return None
        week = self._calendar.weekly_session_at(decision_time)
        if week is not None:
            if open_time <= week.end:
                return None
            session_close = week.end
        else:
            # 判断時点がどの週の開場区間にも入らない（週の終わりちょうど、または週と週の
            # あいだ）場合。診断に載せる週の終わりは、観測できる直前のセッション終端を使う。
            session_close = self._last_session_close(decision_time)
        return CarryNotAllowedDetail(next_candidate=open_time, session_close=session_close)

    def _last_session_close(self, moment: UtcTime) -> UtcTime:
        """`moment` 以前で最後に観測できる週の終わり（診断に載せる）。"""
        window = Interval(start=moment - _ONE_WEEK, end=moment)
        closes = [
            session.end for session in self._calendar.sessions(window) if session.end <= moment
        ]
        return closes[-1] if closes else moment

    def _reference_quote(self, side: OrderSide) -> tuple[ReferenceQuote | None, Price | None]:
        """受付時の参照価格（D06 §6.4 の手順3、Q10 決定）。

        直前に完了した執行足の終値（bid）から取る。**買いは ask、売りは bid** であり
        （上位設計書 §4.7.9 C）、bid のみの系列では買いのときだけ spread モデルで ask を
        導く。戻り値の2つ目はその足の bid そのもので、保護水準の妥当性検査（手順4）が
        売却側・購入側の価格を作るのに使う。

        戦略向けのビューは期待足が未到着なら古い足へ戻らないため、そこからは引けない。
        """
        bar = self._last_complete
        if bar is None:
            return None, None
        bid = bar.close
        derived = side is OrderSide.BUY
        price = self._spread_at(_close_cell_time(bar)).ask_from_bid(bid) if derived else bid
        return (
            ReferenceQuote(
                price=price,
                basis=PriceBasis.ASK if derived else PriceBasis.BID,
                observed_at=bar.close_observed_at,  # MT5 経路は最後に記録のある分（D12-91 (a)）
                derived_from_spread=derived,
                source_bar=bar.key,
            ),
            bid,
        )

    def _path_at(self, at: UtcTime) -> ConversionPath:
        """処理点の時刻 `at` の換算の経路（D06 v1.20 案 §19.3〜§19.5）。

        決済通貨が口座通貨と同じなら恒等換算。違えば各脚を 1 分足から引き、ずれと古さ（休場を
        除いて測る）の上限を確かめる。MT5 経路の run では、執行系列の通貨ペア（取引の通貨ペア）の
        1 分足に記録の無い分も数えない（決定 (31) (a)。v1.22 案 §19.5、仮置き C4-1・C4-2・C4-6）。
        換算できなければ `ConversionUnavailable`。
        """
        route = self._route
        if route is None:
            raise ConversionUnavailable(
                ConversionFailure.NO_ROUTE,
                f"no conversion path from {self._settlement} to {self._config.account.currency}"
                " in the series the run reads (D06 §19.3)",
            )
        path = observe_path(route, at, self._quotes)
        require_usable(path, at, self._conversion_policy, self._calendar, self._minutes)
        return path

    def _path_or_fail(self, at: UtcTime, phase: str) -> ConversionPath:
        """費用の計上・決済の確定損益・時価評価の換算の経路。換算できなければ run の失敗。"""
        try:
            return self._path_at(at)
        except ConversionUnavailable as error:
            raise _RunFailure(self._conversion_reason(error), phase) from error

    def _conversion_reason(self, error: ConversionUnavailable) -> Reason:
        """換算不可の理由（系列・観測時刻・長さだけ。価格を書かない。仮置き C1-20）。"""
        series = error.series if error.series is not None else self._config.execution_series
        return Reason(
            ReasonCode.DATA_ERROR,
            DataErrorDetail(
                symbol=series.symbol,
                timeframe=series.timeframe,
                field="close",
                expected_interval=None,
                observed_interval=None,
                cause=f"conversion {error.failure.value}: {error}",
            ),
        )

    def _fill_rates(
        self, path: ConversionPath, at: UtcTime, evidence: EvidenceRef
    ) -> tuple[ConversionRate, ConversionRate | None]:
        """約定の費用の率（滑り・スプレッドの `X_f`）と、手数料の恒等の率（仮置き C1-9）。

        決済通貨が口座通貨と同じなら手数料も同じ率を使う（今までと同じ記録。`None`）。
        """
        account = self._config.account.currency
        rate = rate_of(path, self._settlement, account, evidence)
        if self._settlement == account:
            return rate, None
        return rate, rate_of(identity_path(at), account, account, evidence)

    def _fill_path(self, path: ConversionPath, at: UtcTime) -> ConversionPath:
        """約定の根拠記録に入れる経路。恒等換算は約定の処理点の時刻の恒等の経路（今までと同じ）。"""
        return identity_path(at) if path.is_identity else path

    def _leg_market_refs(self, path: ConversionPath) -> tuple[MarketObservationRef, ...]:
        """換算の脚の観測の参照（D06 v1.20 案 §19.7。脚の 1 分足の終値）。"""
        if self._quotes is None or not path.legs:
            return ()
        quotes = self._quotes
        return tuple(
            MarketObservationRef(
                snapshot_ref=quotes.snapshot_of(leg.series.symbol),
                series=leg.series,
                interval=Interval(
                    start=leg.bar_key.bar_start, end=leg.bar_key.bar_start + _ONE_MINUTE
                ),
                field=MarketDataField.CLOSE,
            )
            for leg in path.legs
        )

    # --- rank 11: 始値処理 ---------------------------------------------------

    def _require_scheduled_opens_arrived(
        self, decision_time: UtcTime, arriving: BarKey | None, *, is_run_end: bool
    ) -> None:
        """予定した候補の足が実データに無いまま過ぎたら実行失敗にする（D06 §10.4）。

        候補の始値は足のスケジュールから決める（D06 §5.3）ので、実データにその足が無い
        組み合わせが起こりうる。公開フィードは存在しない足の始値を知らせないため、rank 11
        の「始値が無い」検査には**到達しない**。放っておくと注文は期限切れか末尾の取消で
        終わり、データの欠損が「取引が成立しなかっただけ」として静かに通ってしまう。
        欠損は実行失敗であり（D06 §10.4）、成果物を正常完走と同じ扱いにしない。

        **判断時点の先頭で呼ぶ**。期限切れ（rank 2）や末尾の取消より後に検査すると、検査の
        対象になるはずの注文が先に畳まれて欠損が見えなくなる。

        末尾の判断時点では始値を実行しない（D06 §10.1）ので、候補が run_end **ちょうど**の
        注文は欠損ではなく末尾の取消（`RUN_END`）で終わる。末尾で欠損として扱うのは、候補が
        run_end より**前**なのに `PENDING` のまま残っている注文だけである。

        **MT5 経路では検査しない**（D06 §18.1・§18.3、D12-85）。候補の足が無いのは全分無記録の足
        （作られない足）か、始値の分が無記録で `ExecutionOpen` が最初の観測の時刻に来る足であり、
        どちらも欠損ではない。取得不足は実行前の能力検査で止まっている（D06 §18.9）。待っている
        注文は次に記録のある分で約定するか、期限で切れる（D06 §18.4）。
        """
        if self._minutes is not None:
            return
        for order in self._context.ledger.pending_orders():
            eligibility = order.execution.eligibility
            if not isinstance(eligibility, ScheduledOpen):
                continue
            if is_run_end:
                if eligibility.open_time >= decision_time:
                    continue
            elif eligibility.open_time > decision_time:
                continue
            if arriving is not None and eligibility.bar_key == arriving:
                continue
            raise _RunFailure(
                self._data_error(eligibility.bar_key, "scheduled execution bar never arrived"),
                PHASE_EXECUTION_OPEN,
            )

    def _phase_execution_open(self, clock: PhaseClock, bar_key: BarKey) -> list[RuntimeEventNotice]:
        open_price = self._execution.open_of(bar_key)
        if open_price is None:
            raise _RunFailure(
                self._data_error(bar_key, "execution bar open is missing"), PHASE_EXECUTION_OPEN
            )
        self._last_opened = bar_key
        # MT5 経路では始値の時刻は最初の観測の分（D03 §15.5）。それが再開の分なら、第18.4節の
        # 順で処理する（ギャップの利確、待っていた成行の記録）。
        open_time = bar_key.bar_start
        resumed: int | None = None
        if self._minutes is not None:
            bar = self._execution.bar(bar_key)
            if bar is not None:
                open_time = bar.first_observed_at
            resumption = self._minutes.resumption_at(open_time)
            resumed = None if resumption is None else resumption.unrecorded_minutes

        # 手順1: 既存建玉の gap 決済。
        for current in self._context.ledger.open_positions():
            position = self._effective_view(current, bar_key.bar_start)
            if position is None:
                continue
            if gap_breaches_stop(
                position.side, position.protection, open_price, self._spread_at(open_time)
            ):
                self._close_at_open(
                    clock,
                    position,
                    bar_key,
                    open_price,
                    CloseCause.STOP_LOSS,
                    open_time=open_time,
                    gap=None if resumed is None else (GapKind.STOP_GAP, resumed),
                )
            elif (
                resumed is not None
                and position.protection.take_profit is not None
                and _gap_reaches_take_profit(
                    position.side,
                    position.protection.take_profit,
                    open_price,
                    self._spread_at(open_time),
                )
            ):
                # 再開の分の始値が利確を越えた（D06 §18.4 の順 1・§18.7）。利確の水準で約定。
                minute_bar = self._minutes.minute_bar_at(open_time) if self._minutes else None
                bar = self._execution.bar(bar_key)
                if minute_bar is not None and bar is not None:
                    self._gap_close(
                        clock, position, bar, minute_bar, resumed, phase=PHASE_EXECUTION_OPEN
                    )

        opened: list[RuntimeEventNotice] = []
        # 手順2・3: 適格な成行注文の約定と建玉の初期化。
        for order in self._context.ledger.pending_orders():
            eligibility = order.execution.eligibility
            if not isinstance(eligibility, ScheduledOpen):
                continue
            if self._minutes is None:
                if eligibility.bar_key != bar_key:
                    continue
            elif eligibility.open_time > open_time:
                # 受付時に固定した候補の始値より前の分では約定しない（D06 §18.4 の順 2）。
                continue
            gap = (
                (GapKind.DEFERRED_FILL, resumed)
                if resumed is not None and eligibility.open_time < open_time
                else None
            )
            if order.is_entry:
                notice = self._fill_entry(
                    clock, order, bar_key, open_price, open_time=open_time, gap=gap
                )
                if notice is not None:
                    opened.append(notice)
            else:
                self._fill_strategy_close(
                    clock, order, bar_key, open_price, open_time=open_time, gap=gap
                )
        self._record_snapshot(clock.next(PHASE_EXECUTION_OPEN))
        return opened

    def _fill_entry(
        self,
        clock: PhaseClock,
        order: AcceptedOrder,
        bar_key: BarKey,
        open_price: Price,
        *,
        open_time: UtcTime | None = None,
        gap: tuple[GapKind, int] | None = None,
    ) -> RuntimeEventNotice | None:
        open_time = bar_key.bar_start if open_time is None else open_time
        terms = order.terms
        if not isinstance(terms, AcceptedEntryTerms):  # pragma: no cover - is_entry が保証する
            raise KernelValueError("an entry fill requires entry terms")
        with self._commit_unit(CommitUnit.ENTRY_FILL, clock.peek(PHASE_EXECUTION_OPEN)):
            # 約定の分（始値の分）のマスの幅（D50 第4.3節）。
            cost = self._cost_at(open_time)
            price = fill_price(open_price, order.side, FillPurpose.ENTRY, cost)
            at = clock.next(PHASE_EXECUTION_OPEN)
            position_id = self._allocator.next(PositionId)
            fill_id = self._allocator.next(FillId)
            event_id = self._allocator.next(EventId)
            # 約定の根拠記録の識別子を先に採番し、費用の換算率からその記録へ辿れるようにする
            # （上位設計書 §4.7.9 C）。
            fill_evidence_id = self._allocator.next(EvidenceId)
            path = self._path_or_fail(clock.decision_time, PHASE_EXECUTION_OPEN)
            conversion, commission_rate = self._fill_rates(
                path, clock.decision_time, EvidenceRef(evidence_id=fill_evidence_id)
            )
            costs = self._count_table_spread(
                cost,
                purpose=FillPurpose.ENTRY,
                side=order.side,
                quantity=order.quantity,
                currency=self._config.account.currency,
                conversion=conversion,
                commission_conversion=commission_rate,
            )
            fill = FillRecord(
                run_id=order.run_id,
                fill_id=fill_id,
                event_id=event_id,
                order_id=order.order_id,
                position_id=position_id,
                processed_at=at,
                execution_time=ExactExecutionTime(time=open_time),
                price=price,
                quantity=order.quantity,
                costs=costs,
                evidence_ref=self._evidence(
                    at,
                    EvidenceKind.FILL,
                    evidence_id=fill_evidence_id,
                    position_id=position_id,
                    conversion_paths=(self._fill_path(path, at.time),),
                    policy_refs=(self._config.execution_policy_ref, self._config.cost_model_ref),
                    market_refs=(
                        *self._open_market_refs(bar_key, open_time),
                        *self._leg_market_refs(path),
                    ),
                ),
                resumed_after_unrecorded_minutes=None if gap is None else gap[1],
                gap_kind=None if gap is None else gap[0],
            )
            protection = ProtectionState(
                version=1,
                stop_loss=terms.initial_stop,
                effective_from=bar_key,
                owner_instance_id=terms.exit_plan_ref.exit_instance_id,
            )
            position = Position(
                position_id=position_id,
                account_id=self._config.account.account_id,
                strategy_id=self._compiled.strategy_ref.strategy_id,
                symbol=order.symbol,
                side=order.side,
                quantity=order.quantity,
                entry_fill_id=fill_id,
                entry_price=price,
                opened_at=at,
                protection=protection,
            )
            allocation = PositionRiskAllocation(
                allocation_id=self._allocator.next(AllocationId),
                position_id=position_id,
                source_reservation_id=terms.reservation_id,
                amount=self._context.ledger.reservations[terms.reservation_id].amount,
                created_event_id=event_id,
            )
            event = OrderEvent(
                event_id=event_id,
                order_id=order.order_id,
                from_status=OrderStatus.PENDING,
                to_status=OrderStatus.FILLED,
                at=at,
                fill_id=fill_id,
            )
            balance = self._apply_costs(self._context.ledger.balance, costs)
            # 実リスクの記録も同じ確定単位に入る（D06 §4.4）ので、差し替えより前に作る。
            measurement = self._risk_measurement(position, allocation, at, rate=path.rate)
            self._context.ledger = commit_entry_fill(
                self._context.ledger,
                order=order,
                event=event,
                position=position,
                allocation=allocation,
                balance=balance,
            )
        self._measurements[position_id] = measurement
        self._emit(TraceTable.FILLS, fill)
        self._emit(TraceTable.ORDER_EVENTS, event)
        if gap is not None:
            self._gap_counts[gap[0]] += 1
        if open_time != bar_key.bar_start:
            # 執行足の途中の分で開いた建玉は、その足では約定の分から判定する（D06 §18.5）。
            self._entry_minute[position_id] = open_time

        # 手順4: 約定直後の gap は損切り到達として処理する（緊急決済に分類しない）。
        if gap_breaches_stop(position.side, protection, open_price, self._spread_at(open_time)):
            # 手順6: 手順4 と手順5 が同時に成立したら手順4 だけを実行する。ただし
            # **約定ずれ超過は診断として残す**（D06 §7.5 の手順6）。残さないと、ふつうの
            # gap 損切りと見分けがつかず、執行モデルの逸脱を後から監査できない。
            if needs_emergency_close(price, terms.adverse_fill_limit, order.side):
                self._warnings.append(
                    f"{position_id}: the entry fill {price} exceeded the committed adverse-fill"
                    f" limit {terms.adverse_fill_limit} at {at.time}, but the gap stop-loss close"
                    " was executed instead of a second, emergency close (D06 §7.5 の手順6)"
                )
            self._close_at_open(
                clock, position, bar_key, open_price, CloseCause.STOP_LOSS, open_time=open_time
            )
            return None
        # 手順5: 約定ずれ超過なら緊急決済。比べるのは受付時に固定した許容不利価格で、
        # 実行ポリシーの Δ を読み直さない（丸める前の広い幅で比べることになる）。
        if needs_emergency_close(price, terms.adverse_fill_limit, order.side):
            self._emergency_close(
                clock, position, bar_key, open_price, fill_id, event_id, open_time=open_time
            )
            return None
        opportunity_id = self._opportunity_of(order)
        if opportunity_id is None:  # pragma: no cover - エントリーは必ず機会を持つ
            return None
        return RuntimeEventNotice(
            kind=RuntimeEventKind.POSITION_OPENED,
            position_id=position_id,
            opportunity_id=opportunity_id,
        )

    def _opportunity_of(self, order: AcceptedOrder) -> OpportunityId | None:
        """約定した注文の発端になった取引機会（D06 §4.2）。

        受付済み注文から `attempt_id` で要求を辿る。通知はどの機会から生まれた建玉かを
        判断履歴に残すためのもので、既に終端した機会の状態を再び変えるものではない。
        """
        return self._entry_opportunities.get(order.attempt_id)

    def _risk_measurement(
        self,
        position: Position,
        allocation: PositionRiskAllocation,
        at: ProcessingPoint,
        *,
        rate: Decimal,
    ) -> RiskMeasurement:
        """入場約定の実リスク（D06 §8.1）。価格の差の項に入場の費用と同じ率 `X_e` を掛ける
        （D06 v1.20 案 §19.6 の「入場約定の実リスクの記録」）。"""
        with localcontext(kernel_context()):
            span = (
                position.entry_price.value - position.protection.stop_loss.value
                if position.side is OrderSide.BUY
                else position.protection.stop_loss.value - position.entry_price.value
            )
            measured = Money(span * position.quantity.units * rate, self._config.account.currency)
        return RiskMeasurement(
            position_id=position.position_id,
            at=at,
            measured=measured,
            allocated=allocation.amount,
            basis="entry_price - initial_stop",
        )

    def _apply_costs(self, balance: Money, costs: Sequence[CostEntry]) -> Money:
        """残高に反映する費用だけを差し引く（D06 §7.6）。

        価格に反映済みの滑りと提示価格の幅は**金額として控除しない**（二重計上になる）。
        集計のための合計だけは区分ごとに貯める。
        """
        updated = balance
        for entry in costs:
            self._cost_totals[entry.kind] = (
                self._cost_totals.get(entry.kind, self._zero()) + entry.account
            )
            if entry.kind.reflected_in_balance:
                updated = updated - entry.account
        return updated

    def _zero(self) -> Money:
        return Money(_ZERO, self._config.account.currency)

    def _fill_strategy_close(
        self,
        clock: PhaseClock,
        order: AcceptedOrder,
        bar_key: BarKey,
        open_price: Price,
        *,
        open_time: UtcTime | None = None,
        gap: tuple[GapKind, int] | None = None,
    ) -> None:
        open_time = bar_key.bar_start if open_time is None else open_time
        terms = order.terms
        if not isinstance(terms, AcceptedCloseTerms):  # pragma: no cover
            raise KernelValueError("a close fill requires close terms")
        position = self._context.ledger.positions.get(terms.position_id)
        if position is None or not position.is_open:
            # 同じ始値で先に約定した別の決済注文が建玉を閉じた場合（D06 §5.1 の遷移6）。
            # エンジン生成の決済で閉じた場合は、`_engine_close` が先に取り消している。
            self._cancel_for_closed_position(clock, order, terms.position_id, PHASE_EXECUTION_OPEN)
            return
        with self._commit_unit(CommitUnit.CLOSE_FILL, clock.peek(PHASE_EXECUTION_OPEN)):
            price = fill_price(open_price, order.side, FillPurpose.CLOSE, self._cost_at(open_time))
            at = clock.next(PHASE_EXECUTION_OPEN)
            self._settle(
                order=order,
                position=position,
                price=price,
                at=at,
                execution_time=ExactExecutionTime(time=open_time),
                spread_applied=True,
                gap=gap,
            )

    def _cancel_for_closed_position(
        self, clock: PhaseClock, order: AcceptedOrder, position_id: PositionId, phase: str
    ) -> None:
        """対象建玉が先に閉じた決済注文を `POSITION_CLOSED` で取り消す（D06 §5.1 の遷移6）。"""
        at = clock.next(phase)
        reason = Reason(
            ReasonCode.POSITION_CLOSED, PositionClosedDetail(position_id=position_id, closed_at=at)
        )
        self._terminate_order(order, OrderStatus.CANCELED, reason, at)

    def _close_at_open(
        self,
        clock: PhaseClock,
        position: Position,
        bar_key: BarKey,
        open_price: Price,
        cause: CloseCause,
        *,
        open_time: UtcTime | None = None,
        gap: tuple[GapKind, int] | None = None,
    ) -> None:
        """始値が保護水準を飛び越えた場合の決済（D06 §7.5 の手順1・4、MT5 経路は §18.4 の順 1・
        4）。"""
        open_time = bar_key.bar_start if open_time is None else open_time
        side = OrderSide.SELL if position.side is OrderSide.BUY else OrderSide.BUY
        base, spread_applied = protection_base_price(
            side, position.protection.stop_loss, open_price, self._spread_at(open_time)
        )
        self._engine_close(
            clock,
            position=position,
            cause=cause,
            phase=PHASE_EXECUTION_OPEN,
            base_price=base,
            spread_applied=spread_applied,
            execution_time=ExactExecutionTime(time=open_time),
            eligibility=ProtectionHit(
                position_id=position.position_id,
                protection_version=position.protection.version,
                execution_bar_key=bar_key,
            ),
            fill_id=self._allocator.next(FillId),
            gap=gap,
        )

    def _emergency_close(
        self,
        clock: PhaseClock,
        position: Position,
        bar_key: BarKey,
        open_price: Price,
        trigger_fill_id: FillId,
        open_event_id: EventId,
        *,
        open_time: UtcTime | None = None,
    ) -> None:
        """約定ずれ超過による緊急決済（D06 §7.5 の手順5）。

        `open_event_id` は**建玉を開いたその注文イベント**の識別子である。ここで新しく
        採番すると、`ORDER_EVENTS` に存在しない識別子を指すことになり、緊急決済から
        「どの約定が引き金だったか」を辿れなくなる。
        """
        self._engine_close(
            clock,
            position=position,
            cause=CloseCause.EMERGENCY,
            phase=PHASE_EXECUTION_OPEN,
            base_price=open_price,
            spread_applied=True,
            execution_time=ExactExecutionTime(
                time=bar_key.bar_start if open_time is None else open_time
            ),
            eligibility=ImmediateAfterFill(
                trigger_fill_id=trigger_fill_id, open_event_id=open_event_id
            ),
            fill_id=self._allocator.next(FillId),
        )

    def _engine_close(
        self,
        clock: PhaseClock,
        *,
        position: Position,
        cause: CloseCause,
        phase: str,
        base_price: Price,
        spread_applied: bool,
        execution_time: ExecutionTime,
        eligibility: ProtectionHit | ImmediateAfterFill,
        fill_id: FillId,
        scanned: tuple[Bar, ...] = (),
        gap: tuple[GapKind, int] | None = None,
    ) -> None:
        """エンジンが生成する即時決済（D06 §4.4・§6.2・§7.3・§7.5）。

        受付と約定を**1つの差し替え**にまとめる。候補の始値を探す規則は通さない。約定の後、同じ
        建玉を対象に待っている戦略の決済注文を、同じフェーズで取り消す（D06 §5.1 の遷移6）。
        """
        decision_time = clock.decision_time
        side = OrderSide.SELL if position.side is OrderSide.BUY else OrderSide.BUY
        with self._commit_unit(CommitUnit.IMMEDIATE_CLOSE, clock.peek(phase)):
            payload = CloseRequest(
                position_id=position.position_id,
                cause=cause,
                valid_for=self._execution_policy.close_valid_for,
            )
            evidence_ref = self._evidence(
                clock.peek(phase), EvidenceKind.ORDER_REQUEST, position_id=position.position_id
            )
            request = build_request(
                payload,
                allocator=self._allocator,
                run_id=self._allocator.run_id,
                account_id=self._config.account.account_id,
                strategy_id=self._compiled.strategy_ref.strategy_id,
                created_at=clock.next(phase),
                origin=RequestOrigin.ENGINE,
                evidence_ref=evidence_ref,
            )
            self._emit(TraceTable.ORDER_REQUESTS, request)
            outcome = decide_close(
                request,
                ledger=self._context.ledger,
                allocator=self._allocator,
                accepted_at=clock.next(phase),
                expires_at=decision_time + payload.valid_for,
                eligibility=eligibility,
                execution_series=self._config.execution_series,
                execution_policy_ref=self._config.execution_policy_ref,
                evidence_ref=evidence_ref,
            )
            self._emit(TraceTable.ATTEMPT_DECISIONS, _decision_row(outcome.decision))
            if not outcome.accepted or outcome.order is None or outcome.acceptance_event is None:
                return
            # 注文と受付イベントの行は `_settle` が台帳を差し替えた**後**に出す。受付と約定を
            # 1つの確定単位にまとめる経路（D06 §4.4）でも、他の受付経路（`_record_outcome`）と
            # 「確定してから記録する」順序を揃えるため。
            price = fill_price(
                base_price,
                side,
                FillPurpose.CLOSE,
                # 約定の分（または判定した足）のマスの幅（D50 第4.3節）。
                self._cost_at(_execution_moment(execution_time)),
                use_spread=spread_applied,
            )
            self._settle(
                order=outcome.order,
                position=position,
                price=price,
                at=clock.next(phase),
                execution_time=execution_time,
                spread_applied=spread_applied,
                acceptance_event=outcome.acceptance_event,
                fill_id=fill_id,
                scanned=scanned,
                gap=gap,
            )
        for order in self._context.ledger.pending_orders():
            if (
                isinstance(order.terms, AcceptedCloseTerms)
                and order.terms.position_id == position.position_id
            ):
                self._cancel_for_closed_position(clock, order, position.position_id, phase)

    def _settle(
        self,
        *,
        order: AcceptedOrder,
        position: Position,
        price: Price,
        at: ProcessingPoint,
        execution_time: ExecutionTime,
        spread_applied: bool,
        acceptance_event: OrderEvent | None = None,
        fill_id: FillId | None = None,
        scanned: tuple[Bar, ...] = (),
        gap: tuple[GapKind, int] | None = None,
    ) -> None:
        """決済の約定を確定する（D06 §4.4 の確定単位4・5）。"""
        fill_id = self._allocator.next(FillId) if fill_id is None else fill_id
        event_id = self._allocator.next(EventId)
        # 約定の根拠記録の識別子を先に採番し、費用の換算率からその記録へ辿れるようにする
        # （上位設計書 §4.7.9 C）。
        fill_evidence_id = self._allocator.next(EvidenceId)
        # 決済の費用と確定損益は同じ確定単位・同じ率 `X_c` で換算する（D06 v1.20 案 §19.6 (2)(4)）。
        path = self._path_or_fail(at.time, at.phase.name)
        conversion, commission_rate = self._fill_rates(
            path, at.time, EvidenceRef(evidence_id=fill_evidence_id)
        )
        costs = self._count_table_spread(
            self._cost_at(_execution_moment(execution_time)),
            purpose=FillPurpose.CLOSE,
            side=order.side,
            quantity=order.quantity,
            currency=self._config.account.currency,
            conversion=conversion,
            spread_applied=spread_applied,
            commission_conversion=commission_rate,
        )
        fill = FillRecord(
            run_id=order.run_id,
            fill_id=fill_id,
            event_id=event_id,
            order_id=order.order_id,
            position_id=position.position_id,
            processed_at=at,
            execution_time=execution_time,
            price=price,
            quantity=order.quantity,
            costs=costs,
            evidence_ref=self._evidence(
                at,
                EvidenceKind.FILL,
                evidence_id=fill_evidence_id,
                position_id=position.position_id,
                conversion_paths=(self._fill_path(path, at.time),),
                policy_refs=(self._config.execution_policy_ref, self._config.cost_model_ref),
                market_refs=(
                    *self._execution_market_refs(execution_time, scanned),
                    *self._leg_market_refs(path),
                ),
            ),
            resumed_after_unrecorded_minutes=None if gap is None else gap[1],
            gap_kind=None if gap is None else gap[0],
        )
        if gap is not None:
            self._gap_counts[gap[0]] += 1
        with localcontext(kernel_context()):
            direction = decimal_from_int(1 if position.side is OrderSide.BUY else -1)
            gross = Money(
                (price.value - position.entry_price.value)
                * position.quantity.units
                * direction
                * path.rate,
                self._config.account.currency,
            )
        # スワップの付与の累計は決済の確定単位で確定損益に足して balance へ入れる（D29 §4.5、
        # D29-5【決定】）。計上しない run では累計が無く、今までと同じ式。
        accrued = self._swap_accrued.pop(position.position_id, None)
        if accrued is not None:
            gross = gross + accrued
        balance = self._apply_costs(self._context.ledger.balance + gross, costs)
        commission = next(
            (entry.account for entry in costs if entry.kind is CostKind.COMMISSION), self._zero()
        )
        closed = Position(
            position_id=position.position_id,
            account_id=position.account_id,
            strategy_id=position.strategy_id,
            symbol=position.symbol,
            side=position.side,
            quantity=position.quantity,
            entry_fill_id=position.entry_fill_id,
            entry_price=position.entry_price,
            opened_at=position.opened_at,
            # 判定に使った水準ではなく、台帳の最新の保護水準を残す（建玉の表の最終状態）。
            protection=self._context.ledger.positions[position.position_id].protection,
            status=PositionStatus.CLOSED,
            close_fill_id=fill_id,
            realized=gross - commission,
        )
        allocation = self._allocation_for(position.position_id)
        released = None
        if allocation is not None:
            released = PositionRiskAllocation(
                allocation_id=allocation.allocation_id,
                position_id=allocation.position_id,
                source_reservation_id=allocation.source_reservation_id,
                amount=allocation.amount,
                created_event_id=allocation.created_event_id,
                released_event_id=event_id,
            )
        fill_event = OrderEvent(
            event_id=event_id,
            order_id=order.order_id,
            from_status=OrderStatus.PENDING,
            to_status=OrderStatus.FILLED,
            at=at,
            fill_id=fill_id,
        )
        if released is None:  # pragma: no cover - 段階2は必ず割当がある
            raise KernelValueError("a close fill must release the position's risk allocation")
        if acceptance_event is None:
            self._context.ledger = commit_close_fill(
                self._context.ledger,
                order=order,
                event=fill_event,
                position=closed,
                allocation=released,
                balance=balance,
            )
        else:
            self._context.ledger = commit_immediate_close(
                self._context.ledger,
                order=order,
                acceptance_event=acceptance_event,
                fill_event=fill_event,
                position=closed,
                allocation=released,
                balance=balance,
            )
        self._trade_count += 1
        if acceptance_event is not None:
            # エンジン生成の即時決済は受付と約定が1つの確定単位なので、注文と受付イベントの
            # 行もここで出す（D06 §4.4）。差し替えより前に出すと、確定しなかった注文が判断
            # 履歴に残る経路ができてしまう。
            self._emit(TraceTable.ORDERS, order)
            self._emit(TraceTable.ORDER_EVENTS, acceptance_event)
        self._emit(TraceTable.FILLS, fill)
        self._emit(TraceTable.ORDER_EVENTS, fill_event)

    def _allocation_for(self, position_id: PositionId) -> PositionRiskAllocation | None:
        for allocation in self._context.ledger.allocations.values():
            if allocation.position_id == position_id and not allocation.is_released:
                return allocation
        return None

    # --- rank 12: 約定後の評価 -----------------------------------------------

    def _phase_post_fill_evaluation(
        self,
        clock: PhaseClock,
        notices: Sequence[AdmissionNotice],
        opened: Sequence[RuntimeEventNotice],
        *,
        is_run_end: bool,
    ) -> RuntimeStepResult | None:
        if not notices and not opened:
            return None
        batch = PublicationBatch(
            batch_id=self._allocator.next(EventId),
            decision_time=clock.decision_time,
            phases=self._phases,
            runtime_events=tuple(opened),
            admissions=tuple(notices),
        )
        result = self._step(batch, PHASE_POST_FILL_EVALUATION, clock)
        # 第2回の `step` が返した保護水準の更新は、約定後の評価起動点で適用する（D06 §4.2 の
        # 手順9・§8.3）。
        self._apply_protection_updates(
            clock,
            result.management_requests,
            phase=PHASE_POST_FILL_EVALUATION,
            is_run_end=is_run_end,
        )
        return result

    # --- 保護水準の更新（D06 §8.3） -----------------------------------------

    def _apply_protection_updates(
        self,
        clock: PhaseClock,
        requests: Sequence[ManagementRequest],
        *,
        phase: str,
        is_run_end: bool,
    ) -> None:
        """1回の `step` が返した保護水準の更新（利確の設定・損切りの更新）を建玉へ適用する。

        **適用フェーズはその要求を返した `step` で決まる**（D06 §8.3、Q25 決定）。第1回の
        `step` の要求は受付（rank 10）の直前に `ADMISSION` の処理点で、第2回の要求は
        `POST_FILL_EVALUATION` の処理点で適用する。全数量決済はここでは扱わない（受付へ
        渡す。第1回は rank 10、第2回は rank 13）。

        同じ判断時点で同じ建玉への決済要求が返っていれば、決済を優先し、保護水準の更新は
        理由を記録して破棄する（上位設計書 §4.7.6、D06 §8.3）。理由は `SUPERSEDED_BY_EXIT`
        （D02 §8.1、上位設計書 §4.7.14）。建玉が決済される以上、その更新は一度も有効に
        ならないので、適用して直後に捨てるのではなく適用そのものを行わない。この競合は
        適用より前に解決する（D06 §4.2 の手順6）。
        """
        closing = {
            request.position_id for request in requests if isinstance(request.action, ClosePosition)
        }
        for request in requests:
            if isinstance(request.action, ClosePosition):
                continue
            # run 末尾では、衝突があってもなくても更新は `RUN_END` で適用しない
            # （D06 §10.1 の手順3 の表）。末尾では決済要求も `RUN_END` で受付前拒否される
            # ので、そこで更新を `SUPERSEDED_BY_EXIT` にすると「押しのけた決済」が存在
            # しないまま記録が残る。末尾の規則を先に見る。
            if request.position_id in closing and not is_run_end:
                self._discard_protection_update(clock, request, phase=phase)
                continue
            if isinstance(request.action, UpdateStop):
                self._apply_stop_update(clock, request, phase=phase, is_run_end=is_run_end)
            else:
                self._apply_take_profit(clock, request, phase=phase, is_run_end=is_run_end)

    def _record_application(
        self, request: ManagementRequest, application: ManagementApplication
    ) -> None:
        """管理要求と適用結果を表12 へ1行残す（D06 §9.2）。"""
        self._emit(
            TraceTable.MANAGEMENT_APPLICATIONS,
            CompositeRow(
                primary=request,
                parts=(("application", ManagementApplication, application),),
            ),
        )

    def _discard_protection_update(
        self, clock: PhaseClock, request: ManagementRequest, *, phase: str
    ) -> None:
        """決済要求に押しのけられた保護水準の更新を、適用せずに記録する（D06 §8.3）。"""
        self._record_application(
            request,
            ManagementApplication(
                at=clock.next(phase),
                applied=False,
                reason=Reason(ReasonCode.SUPERSEDED_BY_EXIT),
            ),
        )

    def _not_applicable(
        self, request: ManagementRequest, at: ProcessingPoint, *, is_run_end: bool
    ) -> ManagementApplication | None:
        """適用の前に決まる「適用しない」理由（run 末尾・閉じた建玉。D06 §8.3・§10.1）。

        run 末尾では保護水準の更新を**記録するが適用しない**（D06 §10.1 の手順3 の表、
        上位設計書 §4.7.13 D）。終了だから未公開の判断を建玉へ反映することはしない。
        """
        if is_run_end:
            return ManagementApplication(
                at=at,
                applied=False,
                reason=Reason(
                    ReasonCode.RUN_END, RunEndDetail(run_end=self._config.run_interval.end)
                ),
            )
        position = self._context.ledger.positions.get(request.position_id)
        if position is None or not position.is_open:
            return ManagementApplication(
                at=at,
                applied=False,
                reason=Reason(
                    ReasonCode.POSITION_CLOSED,
                    PositionClosedDetail(position_id=request.position_id, closed_at=at),
                ),
            )
        return None

    def _update_data_error(self, at: ProcessingPoint, cause: str) -> ManagementApplication:
        """参照価格か次の執行足が無く、保護水準の更新を適用しなかった結果（D06 §8.3）。"""
        return ManagementApplication(
            at=at,
            applied=False,
            reason=Reason(
                ReasonCode.DATA_ERROR,
                DataErrorDetail(
                    symbol=self._config.execution_series.symbol,
                    timeframe=self._config.execution_series.timeframe,
                    field="close",
                    expected_interval=None,
                    observed_interval=None,
                    cause=cause,
                ),
            ),
        )

    def _effective_view(self, position: Position, bar_start: UtcTime) -> Position | None:
        """`bar_start` に始まる執行足の判定に使う保護水準を持つ建玉（無ければ `None`）。

        台帳の保護水準が次の足から有効（損切りの更新。D06 §8.3）なら、置き換えられる前の水準を
        その足まで使う（判定から外さない。§18.4 の順 1・§18.5）。
        """
        current = position.protection
        if current.effective_from.bar_start <= bar_start:
            return position
        prior = self._prior_protection.get(position.position_id)
        if prior is not None and prior.effective_from.bar_start <= bar_start:
            return replace(position, protection=prior)
        return None

    def _replace_protection(self, position: Position, protection: ProtectionState) -> None:
        """建玉の保護水準を差し替えた台帳へ参照を移す（D06 §4.4 の1文の差し替え）。

        新しい水準が今の水準より後の足から有効なら、今の水準を有効になるまで残す（D06 §8.3）。
        """
        previous = position.protection
        if previous.effective_from.bar_start < protection.effective_from.bar_start:
            self._prior_protection[position.position_id] = previous
        updated = Position(
            position_id=position.position_id,
            account_id=position.account_id,
            strategy_id=position.strategy_id,
            symbol=position.symbol,
            side=position.side,
            quantity=position.quantity,
            entry_fill_id=position.entry_fill_id,
            entry_price=position.entry_price,
            opened_at=position.opened_at,
            protection=protection,
            status=position.status,
        )
        self._context.ledger = self._context.ledger.committed(
            positions={updated.position_id: updated}
        )

    def _apply_stop_update(
        self,
        clock: PhaseClock,
        request: ManagementRequest,
        *,
        phase: str,
        is_run_end: bool,
    ) -> None:
        """損切り水準の更新（`UpdateStop`）を建玉へ適用する（D06 §8.3 の適用意味論の表）。

        1. 参照価格は受付と同じ `ReferenceQuote` の出どころ（その判断時点までに rank 0 で
           処理し終えた最新の執行足の終値）で、買いの損切りは bid、売りの損切りは ask と
           比べる。完了した執行足が無ければ適用せず `DATA_ERROR`。
        2. 価格刻みへ**建玉にとって不利にならない側**へ丸める（買いは切り下げ、売りは切り
           上げ。D06 §6.5）。
        3. 買いなら `丸めた水準 < bid`、売りなら `ask < 丸めた水準`。丸めた結果が現在の
           水準より不利になる更新も適用しない。どちらも `PROTECTION_INVALID` で残し、run
           は止めない。
        4. `effective_from` は**次の執行足**（初期の保護水準の例外は当たらない。上位設計書
           §4.7.7）。既存の利確は触らない。
        """
        at = clock.next(phase)
        action = request.action
        if not isinstance(action, UpdateStop):  # pragma: no cover - 呼び出し側が絞る
            return
        skipped = self._not_applicable(request, at, is_run_end=is_run_end)
        if skipped is not None:
            self._record_application(request, skipped)
            return
        position = self._context.ledger.positions[request.position_id]
        bar = self._last_complete
        effective_from = self._first_candidate_key(clock.decision_time)
        if bar is None or effective_from is None:
            self._record_application(
                request,
                self._update_data_error(
                    at,
                    "no completed execution bar is available to check the stop update"
                    if bar is None
                    else "no scheduled execution bar follows the stop update",
                ),
            )
            return
        is_buy = position.side is OrderSide.BUY
        rounded = action.stop_loss.round_to_tick(
            self._symbol_spec.price_tick,
            RoundingDirection.DOWN if is_buy else RoundingDirection.UP,
        )
        current = position.protection.stop_loss
        if is_buy:
            valid = rounded < bar.close and not rounded < current
        else:
            ask = self._spread_at(_close_cell_time(bar)).ask_from_bid(bar.close)
            valid = ask < rounded and not current < rounded
        if not valid:
            self._record_application(
                request,
                ManagementApplication(
                    at=at, applied=False, reason=Reason(ReasonCode.PROTECTION_INVALID)
                ),
            )
            return
        with self._commit_unit(CommitUnit.PROTECTION_UPDATE, at):
            protection = ProtectionState(
                version=position.protection.version + 1,
                stop_loss=rounded,
                effective_from=effective_from,
                take_profit=position.protection.take_profit,
                owner_instance_id=position.protection.owner_instance_id,
            )
            self._replace_protection(position, protection)
        self._evidence(
            at,
            EvidenceKind.PROTECTION_UPDATE,
            position_id=position.position_id,
            output_ids=(request.source_output_id,),
            market_refs=self._reference_market_refs(),
            policy_refs=(self._config.execution_policy_ref,),
        )
        self._record_application(
            request,
            ManagementApplication(
                at=at,
                applied=True,
                protection_version=protection.version,
                rounded_stop_loss=rounded,
            ),
        )

    def _apply_take_profit(
        self,
        clock: PhaseClock,
        request: ManagementRequest,
        *,
        phase: str = PHASE_POST_FILL_EVALUATION,
        is_run_end: bool = False,
    ) -> None:
        """利確の設定（`SetTakeProfit`）を建玉へ適用する（D06 §8.3）。

        `effective_from` は §8.3 の区分表で分ける。同じ判断時点の `EXECUTION_OPEN` で約定した
        建玉の最初の利確だけは約定した執行足から、それ以外は次の執行足から有効にする（求め方と、
        次の執行足が予定に無いときの扱いは `_apply_stop_update` と同じ）。

        run 末尾では保護水準の更新を**記録するが適用しない**（D06 §10.1 の手順3 の表、
        上位設計書 §4.7.13 D）。終了だから未公開の判断を建玉へ反映することはしない。
        """
        at = clock.next(phase)
        action = request.action
        if not isinstance(action, SetTakeProfit):  # pragma: no cover - 呼び出し側が絞る
            return
        skipped = self._not_applicable(request, at, is_run_end=is_run_end)
        if skipped is not None:
            self._record_application(request, skipped)
            return
        position = self._context.ledger.positions[request.position_id]
        # 約定直後の建玉の `effective_from` は、約定した執行足である（`_fill_entry`）。
        effective_from = (
            position.protection.effective_from
            if position.opened_at.time == clock.decision_time
            and position.protection.take_profit is None
            else self._first_candidate_key(clock.decision_time)
        )
        if effective_from is None:
            self._record_application(
                request,
                self._update_data_error(at, "no scheduled execution bar follows the take profit"),
            )
            return
        direction = (
            RoundingDirection.DOWN if position.side is OrderSide.BUY else RoundingDirection.UP
        )
        rounded = action.price.round_to_tick(self._symbol_spec.price_tick, direction)
        valid = (
            position.entry_price < rounded
            if position.side is OrderSide.BUY
            else rounded < position.entry_price
        )
        if not valid:
            application = ManagementApplication(
                at=at, applied=False, reason=Reason(ReasonCode.PROTECTION_INVALID)
            )
        else:
            with self._commit_unit(CommitUnit.PROTECTION_UPDATE, at):
                protection = ProtectionState(
                    version=position.protection.version + 1,
                    stop_loss=position.protection.stop_loss,
                    effective_from=effective_from,
                    take_profit=rounded,
                    owner_instance_id=position.protection.owner_instance_id,
                )
                self._replace_protection(position, protection)
            with localcontext(kernel_context()):
                risk = abs(position.entry_price.value - position.protection.stop_loss.value)
                reward = abs(rounded.value - position.entry_price.value)
                ratio: Decimal | None = reward / risk if risk != _ZERO else None
            application = ManagementApplication(
                at=at,
                applied=True,
                protection_version=protection.version,
                rounded_take_profit=rounded,
                realized_reward_risk=ratio,
            )
            self._evidence(
                at,
                EvidenceKind.PROTECTION_UPDATE,
                position_id=position.position_id,
                output_ids=(request.source_output_id,),
                policy_refs=(self._config.execution_policy_ref,),
            )
        self._record_application(request, application)

    # --- rank 13: 約定後の受付 -----------------------------------------------

    def _phase_post_fill_admission(
        self, clock: PhaseClock, result: RuntimeStepResult, *, is_run_end: bool
    ) -> None:
        payloads: list[OrderPayload] = [
            build_close_payload(request, close_valid_for=self._execution_policy.close_valid_for)
            for request in result.management_requests
            if isinstance(request.action, ClosePosition)
        ]
        if not payloads:
            return
        self._admit(
            clock,
            order_payloads(payloads, strategy_priority=self._priority),
            phase=PHASE_POST_FILL_ADMISSION,
            is_run_end=is_run_end,
        )

    # --- rank 14: 末尾処理 ---------------------------------------------------

    def _phase_run_end(self, clock: PhaseClock) -> None:
        """末尾の手順5〜7（D06 §10.1）。取消 → 機会の終端 → 最終 snapshot の順で行う。"""
        run_end = self._config.run_interval.end
        for order in self._context.ledger.pending_orders():
            self._terminate_order(
                order,
                OrderStatus.CANCELED,
                Reason(ReasonCode.RUN_END, RunEndDetail(run_end=run_end)),
                clock.next(PHASE_RUN_END),
            )

        batch = PublicationBatch(
            batch_id=self._allocator.next(EventId),
            decision_time=run_end,
            phases=self._phases,
            is_run_end=True,
        )
        result = self._runtime.step(batch)
        if result.outputs or result.proposals or result.management_requests:
            raise KernelValueError(
                "the end-of-run step must not produce new judgements; only the terminal"
                " transitions of the remaining opportunities and the closing of the waiting"
                " requests belong there (D06 §10.2, D05 §6.1)"
            )
        # 残っていた待機要求は見送りで決着する（D05 §6.1）。その評価記録を表2 へ、段階3 の
        # 3列（待機の出来事・有効性の再検査・確認試行）も判断履歴へ渡す（D06 §4.2 の手順11。
        # 閉じた確認要求の試行は `WAITING` から `SKIPPED` へ置き換わる）。
        # 末尾の処理点だけは**エンジンとランタイムが同じフェーズを使う**。ランタイムは
        # 自分の `step` の中で 0 から数えるので、そのまま残すと取消・最終 snapshot と
        # 同じ `(時刻, RUN_END, 通し番号)` になり、D06 §10.1 が定めた順（取消 → 機会の
        # 終端 → 最終 snapshot）を処理点の順で読み直せない。番号だけ振り直す。
        self._record_step(result, clock, phase=PHASE_RUN_END)

        self._record_snapshot(clock.next(PHASE_RUN_END))
        self._summaries = self._final_summaries()

    def _final_summaries(self) -> FinalSummaries | None:
        """末尾の3集計（D06 §10.3）。最終評価価格が無ければ組み立てない。"""
        summaries = final_summaries(
            ledger=self._context.ledger,
            initial_balance=self._config.account.initial_balance,
            equity=self._context.equity,
            last_close=None if self._last_complete is None else self._last_complete.close,
            # 最後の終値を取った足のマスの幅（D50 第4.3節）。
            cost_model=self._cost_at_last_close(),
            cost_totals=self._cost_totals,
            # 末尾の時価評価と仮決済は run の末尾の率 `X_end`（D06 v1.20 案 §19.6 の (3)）。
            rate=None
            if self._end_path is None or self._end_path.is_identity
            else self._end_path.rate,
            # 残存建玉の付与の累計を仮決済の損益に含める（D29 §4.5。計上する run だけ）。
            swap_accrued=dict(self._swap_accrued) if self._swap_modeled else None,
        )
        if summaries is None:
            self._status = RunStatus.FAILED_DATA_ERROR
            self._failure = Reason(ReasonCode.DATA_ERROR)
        return summaries

    # --- 記録 ---------------------------------------------------------------

    # --- 時刻で変わる幅（D50 第4.3節。実装 PR 3） -----------------------------------------

    def _spread(self) -> RunSpread:
        if self._run_spread is None:
            self._run_spread = RunSpread(
                self._cost_model,
                self._spread_table,
                str(self._config.execution_series.symbol),
            )
        return self._run_spread

    def _spread_at(self, moment: UtcTime) -> FixedSpread:
        """その時刻（bid を取った足・約定の分の開始）のマスの幅。固定の幅の run は今までの幅。"""
        return self._spread().at(moment)

    def _cost_at(self, moment: UtcTime) -> CostModel:
        """その時刻のマスの幅にした費用モデル。固定の幅の run は費用モデルそのもの。"""
        return self._spread().cost_at(moment)

    def _count_table_spread(
        self,
        cost: CostModel,
        *,
        purpose: str,
        side: OrderSide,
        quantity: Quantity,
        currency: CurrencyCode,
        conversion: ConversionRate,
        spread_applied: bool = True,
        commission_conversion: ConversionRate | None = None,
    ) -> tuple[CostEntry, ...]:
        """約定の費用の記録を作り、幅の表を使う run では表の幅の費用が立った約定を数える。"""
        entries = cost_entries(
            cost,
            purpose=purpose,
            side=side,
            quantity=quantity,
            currency=currency,
            conversion=conversion,
            spread_applied=spread_applied,
            commission_conversion=commission_conversion,
        )
        if self._spread_table is not None and any(
            entry.kind is CostKind.SPREAD_IN_PRICE for entry in entries
        ):
            self._spread_table_fills += 1
        return entries

    def _cost_at_last_close(self) -> CostModel:
        """直前に完了した執行足（参照価格・評価価格の足）のマスの幅にした費用モデル。"""
        bar = self._last_complete
        return self._cost_model if bar is None else self._cost_at(_close_cell_time(bar))

    def _emit(self, table: TraceTable, row: object) -> None:
        self._rows[table].append(row)

    def _finalize_tables(self) -> None:
        """主キーが1件ずつになる表を最終状態から作る（D06 §9.2）。

        予約（表10、主キー `reservation_id`）と建玉（表11、主キー `position_id`）は、
        状態が変わるたびに行を足すと同じ主キーの行が複数できてしまう。run の終わりに
        最終状態を1件ずつ書く。
        """
        self._emit_resumptions()
        ledger = self._context.ledger
        for reservation_id, reservation in sorted(
            ledger.reservations.items(), key=lambda item: item[0].seq
        ):
            self._emit(
                TraceTable.RESERVATIONS,
                CompositeRow(
                    primary=reservation,
                    parts=(
                        (
                            "reservation_state",
                            ReservationState,
                            ledger.reservation_states.get(reservation_id),
                        ),
                    ),
                ),
            )
        for position_id, position in sorted(ledger.positions.items(), key=lambda item: item[0].seq):
            allocation = next(
                (
                    value
                    for value in ledger.allocations.values()
                    if value.position_id == position_id
                ),
                None,
            )
            self._emit(
                TraceTable.POSITIONS,
                CompositeRow(
                    primary=position,
                    parts=(
                        ("position_risk_allocation", PositionRiskAllocation, allocation),
                        (
                            "risk_measurement",
                            RiskMeasurement,
                            self._measurements.get(position_id),
                        ),
                    ),
                ),
            )

    def _emit_resumptions(self) -> None:
        """表21: run 区間の執行系列の再開の分をすべて載せる（D06 §18.10）。

        建玉・注文が無かった分も載せる（後から件数を数え直せるようにする）。
        """
        if self._minutes is None:
            return
        interval = self._config.run_interval
        for resumption in self._minutes.resumptions_in(interval):
            minute_bar = self._minutes.minute_bar_at(resumption.minute)
            if minute_bar is None:  # pragma: no cover - resumptions_in は記録のある分だけ返す
                continue
            previous = self._minutes.last_bar_before(resumption.unrecorded_from)
            gap: Decimal | None = None
            if previous is not None:
                with localcontext(kernel_context()):
                    gap = minute_bar.open.value - previous.close.value
            self._emit(
                TraceTable.RESUMPTIONS,
                ResumptionRow(
                    series=self._minutes.minute_series,
                    minute=resumption.minute,
                    unrecorded_from=resumption.unrecorded_from,
                    unrecorded_minutes=resumption.unrecorded_minutes,
                    resume_open=minute_bar.open,
                    previous_close=None if previous is None else previous.close,
                    gap=gap,
                ),
            )

    def _evidence(
        self,
        at: ProcessingPoint,
        kind: EvidenceKind,
        *,
        evidence_id: EvidenceId | None = None,
        output_ids: Sequence[OutputId] = (),
        attempt_id: AttemptId | None = None,
        position_id: PositionId | None = None,
        conversion_paths: Sequence[ConversionPath] = (),
        policy_refs: Sequence[PolicyRef] = (),
        market_refs: Sequence[MarketObservationRef] = (),
    ) -> EvidenceRef:
        """根拠記録を1件残し、その参照を返す（D06 §9.2 の表15）。

        上位設計書 §4.7.15 が根拠記録に求める内容（入力の出力 ID、市場データの snapshot・
        系列・区間・項目、読取時点、口座 snapshot、使用した設定の版）をすべて埋める。
        `evaluation_ids` は出力 ID から辿り、`ledger_snapshot_at` は直前に残した台帳
        snapshot の処理点を入れる。空のまま並べると、型としては在るのに中身が無い記録に
        なってしまう。
        """
        identifier = self._allocator.next(EvidenceId) if evidence_id is None else evidence_id
        record = EvidenceRecord(
            evidence_id=identifier,
            at=at,
            kind=kind,
            output_ids=tuple(output_ids),
            evaluation_ids=tuple(
                self._output_evaluations[output_id]
                for output_id in output_ids
                if output_id in self._output_evaluations
            ),
            attempt_id=attempt_id,
            position_id=position_id,
            market_refs=tuple(market_refs),
            conversion_paths=tuple(conversion_paths),
            ledger_snapshot_at=self._last_snapshot_at,
            policy_refs=tuple(policy_refs),
        )
        self._emit(TraceTable.EVIDENCE, record)
        return EvidenceRef(evidence_id=identifier)

    def _open_market_refs(
        self, bar_key: BarKey, open_time: UtcTime
    ) -> tuple[MarketObservationRef, ...]:
        """始値で約定したときの根拠。MT5 経路で始値の分が足の途中なら、その 1 分足の始値。"""
        if self._minutes is not None and open_time != bar_key.bar_start:
            minute_bar = self._minutes.minute_bar_at(open_time)
            if minute_bar is not None:
                return (self._market_ref(minute_bar, MarketDataField.OPEN),)
        return self._fill_market_refs(bar_key, MarketDataField.OPEN)

    def _fill_market_refs(
        self, bar_key: BarKey, field: MarketDataField
    ) -> tuple[MarketObservationRef, ...]:
        """始値で約定したときの根拠（その執行足のどの項目を見たか）。"""
        bar = self._execution.bar(bar_key)
        return () if bar is None else (self._market_ref(bar, field),)

    def _execution_market_refs(
        self,
        execution_time: ExecutionTime,
        scanned: tuple[Bar, ...] = (),
    ) -> tuple[MarketObservationRef, ...]:
        """決済の根拠（始値約定なら始値、足の中の到達なら高値と安値）。

        足内の競合を下位足まで降りて決めた場合は、**実際に読んだ下位足**も根拠に入れる。
        `INTRABAR_RESOLUTIONS` が残すのは決め手になった子足1本だけで、どの観測を見て
        その裁定になったかは根拠記録にしか残せない。走査を打ち切った先の足は読んでいない
        ので載せない。
        """
        if isinstance(execution_time, ExactExecutionTime):
            if self._minutes is not None:
                minute_bar = self._minutes.minute_bar_at(execution_time.time)
                if minute_bar is not None:
                    return (self._market_ref(minute_bar, MarketDataField.OPEN),)
            key = self._execution.next_bar_key_after(execution_time.time - _TINY)
            return () if key is None else self._fill_market_refs(key, MarketDataField.OPEN)
        if (
            self._minutes is not None
            and execution_time.bar_key.series == self._minutes.minute_series
        ):
            # MT5 経路の 1 分足の走査で決まった到達（D06 §18.5）。根拠は走査した 1 分足。
            minute_refs = [
                self._market_ref(child, field)
                for child in scanned
                for field in (MarketDataField.HIGH, MarketDataField.LOW)
            ]
            return tuple(minute_refs)
        bar = self._execution.bar(execution_time.bar_key)
        if bar is None:  # pragma: no cover - 到達判定はその足を読んでいる
            return ()
        refs = [
            self._market_ref(bar, MarketDataField.HIGH),
            self._market_ref(bar, MarketDataField.LOW),
        ]
        for child in scanned:
            refs.append(self._market_ref(child, MarketDataField.HIGH))
            refs.append(self._market_ref(child, MarketDataField.LOW))
        return tuple(refs)

    def _reference_market_refs(self) -> tuple[MarketObservationRef, ...]:
        """受付の根拠になった市場データ（直前に完了した執行足の終値、D06 §6.4 の手順3）。"""
        if self._last_complete is None:
            return ()
        return (self._market_ref(self._last_complete, MarketDataField.CLOSE),)

    def _market_ref(self, bar: Bar, field: MarketDataField) -> MarketObservationRef:
        """その足のどの項目を根拠にしたか（D06 §9.2 の `MarketObservationRef`）。"""
        return MarketObservationRef(
            snapshot_ref=self._config.snapshot_ref,
            series=bar.series,
            interval=bar.interval,
            field=field,
        )

    def _data_error(self, bar_key: BarKey, cause: str) -> Reason:
        return Reason(
            ReasonCode.DATA_ERROR,
            DataErrorDetail(
                symbol=bar_key.series.symbol,
                timeframe=bar_key.series.timeframe,
                field="ohlc",
                expected_interval=None,
                observed_interval=None,
                cause=cause,
            ),
        )


def _decision_row(decision: AttemptDecision) -> CompositeRow:
    """試行の結末を表5 の行にする（D06 §9.1 の規則2）。

    行そのものが区分タグ付き union なので、列は**全変種のフィールドの和集合**になる。
    受け付けた行でも拒否理由の列が（`None` として）並ぶようにする。
    """
    return CompositeRow(primary=decision, variants=(AttemptAccepted, AttemptRejected))


def _event_in_run(at: UtcTime, run: Interval) -> bool:
    """公開イベントを判断時点に使うか（run 区間の中。末尾の時刻ちょうどを含む。D06 §10.1）。"""
    return run.start <= at <= run.end


def mid_bar_resumption_minutes(
    minutes: Iterable[UtcTime],
    first_observed_of: Callable[[UtcTime], UtcTime | None],
    run: Interval,
) -> tuple[UtcTime, ...]:
    """執行足の途中の再開の分（D06 §18.5、D12-115）。**時刻だけを受け取る**（D18 §4.2）。

    `minutes` は執行系列の通貨ペアの再開の分（無記録の後の最初の記録のある分）、
    `first_observed_of(minute)` はその分を含む作られた執行足の最初の観測の分（足が無ければ
    `None`）。run 区間の中（終端を含まない）で、執行足の最初の観測の分でない再開の分を返す
    （最初の観測の分は始値の段で処理する）。エンジンと古さとずれの集計のツールが同じ関数を呼ぶ。
    """
    found: list[UtcTime] = []
    for minute in minutes:
        if not (run.start <= minute < run.end):
            continue
        first = first_observed_of(minute)
        if first is None or first == minute:
            continue
        found.append(minute)
    return tuple(found)


def _close_cell_time(bar: Bar) -> UtcTime:
    """終値を取った足のマスを引く時刻（D50 第4.3節。第11.1節の (1) の 12）。

    足は 1 つのマスに収まる（第4.2節の制限。実行前の能力検査 (3)）ので、足の開始の時刻で引く。
    MT5 経路の終値は足の中の最後に記録のある分の値（D06 §18.9 の 5）で、同じマスに入る。全分
    無記録の足の代わりに使う足（`_seed_last_complete`）も、最後に記録のある分を含む足である。
    """
    return bar.bar_start


def _execution_moment(execution_time: ExecutionTime) -> UtcTime:
    """約定の価格の出どころのマスを引く時刻（約定の分か、到達を判定した足の開始）。"""
    if isinstance(execution_time, ExactExecutionTime):
        return execution_time.time
    return execution_time.interval.start


def decision_times(times: Iterable[UtcTime], run: Interval) -> tuple[UtcTime, ...]:
    """判断時点の列挙（D06 §4.2・§10.1）。**時刻だけを受け取る**（D18 §4.2）。

    `times` は公開イベントの時刻と執行足の途中の再開の分。run 区間の中（`run_end` より前）の
    時刻を重複なく時刻順に並べ、最後に末尾の判断時点 `run_end` を 1 つ置く。
    """
    inside = {moment for moment in times if _event_in_run(moment, run) and moment < run.end}
    return (*sorted(inside, key=lambda moment: moment.value), run.end)


def _minute_floor(moment: UtcTime) -> UtcTime:
    """その時刻を含む 1 分の開始。"""
    return UtcTime(moment.value.replace(second=0, microsecond=0))


def _gap_reaches_take_profit(
    side: OrderSide, take_profit: Price, open_bid: Price, spread_model: SpreadModel
) -> bool:
    """始値が利確を越えているか（D06 §18.4 の順 1）。買い建玉は bid、売り建玉は ask で比べる。"""
    if side is OrderSide.BUY:
        return open_bid >= take_profit
    return spread_model.ask_from_bid(open_bid) <= take_profit
