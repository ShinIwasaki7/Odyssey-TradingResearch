"""唯一の構成ルート（D01 §7・§7.2）。

設定ディレクトリと `data/` の位置から、原データの読込（`CsvRawBarSource`）・snapshot の
保存（`ParquetSnapshotStore`）・設定済みの受入れユースケース（`AcceptanceService`）を
組み立てる。

**業務ロジックは持たない**（D01 §7）。ここにあるのは「どの実装をどの設定で結線するか」
だけで、何を検査し何を識別子に含めるかは `marketdata.application` が決める。

設定ファイルの解析は `odyssey_fx.app.config` の責務であり、ここでは行わない（D01 §6 の
契約 "F5c: config parsers only in app.config"）。本モジュールは読み込み済みの
domain 型を受け取る。

受入れの実行時刻（`created_at`）は `app` が `datetime.now(UTC)` から作る。識別子の計算
対象ではないので、実行のたびに違っても同じ原ファイル・設定・コード版・分類なら同じ
snapshot になる（D03 §3.7.1）。
"""

from __future__ import annotations

import bisect
import platform
import secrets
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from importlib import metadata
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Protocol

import odyssey_fx
from odyssey_fx.app.baseline_source import baseline_source_for
from odyssey_fx.app.config import ConfigError, DataSourceConfig
from odyssey_fx.app.config.calendars import load_calendar
from odyssey_fx.app.config.experiment import ExperimentConfig, RunBody
from odyssey_fx.app.config.experiment_v2 import (
    TEXT_ROLES,
    ExperimentV2,
    SearchSetting,
    experiment_v2_from_texts,
)
from odyssey_fx.app.config.loader import load_yaml_mapping
from odyssey_fx.app.config.refill import calendar_from_ref
from odyssey_fx.app.config.research_policy import (
    load_research_policy_registry,
    research_policy_registry_path,
)
from odyssey_fx.app.config.trial_ledger_store import load_trial_ledger_store
from odyssey_fx.app.conversion import (
    ConversionSource,
    conversion_supply,
    require_conversion_pairing,
)
from odyssey_fx.app.final_pending import pending_final_validation
from odyssey_fx.app.mt5_run import (
    DEFAULT_APPROVED_LIST,
    Mt5BarParts,
    build_mt5_run_parts,
    publication_rows,
)
from odyssey_fx.app.parallel_search import (
    ChildJob,
    ExecutionLock,
    ExecutionLocked,
    ParallelRunFailed,
    VariantMode,
    execution_lock,
    parallel_memory_shortfall,
    run_jobs,
)
from odyssey_fx.app.parallel_search import dumps as parallel_dumps
from odyssey_fx.app.parallel_search import loads as parallel_loads
from odyssey_fx.app.stage_registration import stage_table_sources
from odyssey_fx.app.volume_reads import volume_bars_of
from odyssey_fx.backtest.application.run_backtest import ConversionSupply, RunBacktest
from odyssey_fx.backtest.domain.policies import (
    CostModel,
    FixedSpread,
    RunConfig,
    RunEndMode,
    TimeTableSpread,
)
from odyssey_fx.backtest.engine.loop import EngineContext, TraceOutputSink
from odyssey_fx.backtest.execution.spread import RunSpread
from odyssey_fx.backtest.portfolio.conversion import IndexedMinutes
from odyssey_fx.backtest.trace.manifest import config_digest_of
from odyssey_fx.backtest.trace.result import BacktestResult
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId, IdAllocator, RunId
from odyssey_fx.common.money import Money
from odyssey_fx.common.refs import (
    CodeDigest,
    ConfigDigest,
    ContentDigest,
    EnvDigest,
    LockDigest,
    PolicyRef,
    SnapshotRef,
    StrategyRef,
)
from odyssey_fx.common.refs import run_id as run_id_of
from odyssey_fx.common.symbol import Symbol, SymbolSpec, SymbolSpecRef
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.timeframe import TimeframeRef
from odyssey_fx.evaluation.adapters.fs_store import (
    REPORT_FILE,
    RETREAT_MARKER_FILE,
    TRIAL_LEDGER_PATH,
    FileSystemExperimentStore,
    FileSystemResultRepository,
    FileSystemResultWriter,
    FileSystemTraceSink,
    TrialLedgerPlace,
    ensure_experiment_directory,
    evaluation_directory,
    experiment_directory,
    read_experiment_manifest,
    read_experiment_outcome,
    read_ledger_binding_records,
    read_path_records,
    read_selections,
    read_trial_ledger_file,
    read_unit_records,
    reproduction_path,
    reproduction_payload,
    require_absent,
    require_plain_experiment_path,
    require_run_directory_absent,
    run_directory,
    search_reproduction_payload,
    write_reproduction,
)
from odyssey_fx.evaluation.adapters.report import ReportWrite, write_report
from odyssey_fx.evaluation.adapters.s3_trial_ledger import S3TrialLedger, s3_client
from odyssey_fx.evaluation.adapters.search_report import ledger_listing, write_search_report
from odyssey_fx.evaluation.application.evaluate_run import EvaluateRun, EvaluationReport
from odyssey_fx.evaluation.application.manifest import METRIC_SET_VERSION
from odyssey_fx.evaluation.application.ports import (
    DailyBarsUnavailable,
    MinuteBars,
    MinuteBarsUnavailable,
    ResultReadFailure,
    SegmentRunPlan,
    TrialLedgerContents,
    TrialLedgerReadFailure,
)
from odyssey_fx.evaluation.application.prepared_search import PreparedSearch, PreparedTrial
from odyssey_fx.evaluation.application.reproduction import (
    RecordedSearch,
    ReproducedUnit,
    ReproductionReport,
    ReproductionRow,
    ReproductionVerdict,
    SearchReproduction,
    judge_reproduction,
    overall_reproduction,
    reproduce_search,
)
from odyssey_fx.evaluation.application.run_experiment import (
    ExperimentRefusal,
    LineageRequest,
    PreparedExperiment,
    RefusalKind,
    RunExperiment,
    TrialLedgerStop,
)
from odyssey_fx.evaluation.application.search_execution import (
    ExecutedPath,
    SearchExecution,
    StageTiming,
)
from odyssey_fx.evaluation.application.search_stages import (
    Boundary,
    StagePart,
    StagesInOrder,
    StagesInTwo,
    TrainingPart,
    ValidationPart,
    VariantStages,
    run_part,
    training_is_revalidated,
)
from odyssey_fx.evaluation.application.unit_runs import RunEvaluations, UnitResult
from odyssey_fx.evaluation.domain.errors import ArtifactAlreadyExists
from odyssey_fx.evaluation.domain.experiment import (
    EXPERIMENT_SCHEMA_VERSION,
    ROLE_CALENDAR,
    ExperimentManifest,
    ExperimentOutcome,
    ResolvedFile,
    TradeDiagnosticsDigest,
    experiment_id_of,
    file_sha256,
    require_experiment_name,
)
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_VERSIONS
from odyssey_fx.evaluation.domain.regimes import RegimeTimeframe
from odyssey_fx.evaluation.domain.research_policy import (
    ComplexityMeasures,
    InstanceProfile,
    RegistryEntry,
    check_complexity,
    check_hypothesis,
    check_research_history_only,
    check_trial_count,
    measure_complexity,
    search_complexity,
)
from odyssey_fx.evaluation.domain.search import (
    SCREENING_EXPERIMENT_PREFIX,
    STAGE_EXPERIMENT_PREFIX,
    ComparisonBasis,
    ComparisonBasisV6,
    EvaluationStandardV5,
    LedgerRowKind,
    ParameterAssignment,
    TrialPhase,
    TrialPlan,
    TrialUnitKey,
    VariantOutcome,
    compile_rejections_of,
    enumerate_assignments,
    ledger_kind,
    started_line_of,
    trial_units,
    unmatched_binding,
)
from odyssey_fx.evaluation.domain.splits import SplitSpec
from odyssey_fx.evaluation.domain.trade_excursions import require_minute_window
from odyssey_fx.evaluation.domain.variant import Paired, Variant
from odyssey_fx.marketdata.adapters.csv_source import CsvRawBarSource
from odyssey_fx.marketdata.adapters.dukascopy_source import DukascopyTickSource
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore, manifest_payload
from odyssey_fx.marketdata.adapters.refill_store import FsRefillStore
from odyssey_fx.marketdata.adapters.spread_table_store import load_spread_table
from odyssey_fx.marketdata.adapters.swap_table_store import load_swap_table
from odyssey_fx.marketdata.application.acceptance import (
    PendingSnapshot,
    RawFile,
    build_pending_snapshot,
    correction_record,
    merge_refill_bars,
    normalize_rows,
    normalize_rows_with_correction,
    recheck_corrected_bars,
)
from odyssey_fx.marketdata.application.aggregation import AGGREGATION_RULE_VERSION, aggregate
from odyssey_fx.marketdata.application.asof import AsOfView, ExecutionSeriesView
from odyssey_fx.marketdata.application.minute_closes import MinuteClose, MinuteCloses
from odyssey_fx.marketdata.application.mt5_observation import Mt5Observation
from odyssey_fx.marketdata.application.ports import RawBarSource, SnapshotStore
from odyssey_fx.marketdata.application.publication import (
    PublicationFeed,
    bars_in_reach,
    build_feed,
    build_publication_log,
)
from odyssey_fx.marketdata.application.refill_finalize import (
    REFILL_SOURCE_ROOT,
    FinalizeReport,
    finalize_plan,
    require_refill_set,
    verify_refill_directory,
)
from odyssey_fx.marketdata.application.refill_plan import (
    build_plan,
    derive_target_bars,
    load_raw_bars,
)
from odyssey_fx.marketdata.application.snapshot_access import (
    ReadableSnapshot,
    VerifiedPartitionBars,
    readable_surface,
    require_allowed_partitions,
)
from odyssey_fx.marketdata.domain.access import (
    INITIAL_ACCESS_BOUNDARIES,
    AccessBoundaries,
    AccessClass,
)
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.errors import (
    HoldoutAccessViolation,
    MarketDataValueError,
    PartitionContentMismatch,
    RefillStoreInconsistent,
    TimeLabelCorrectionFailed,
)
from odyssey_fx.marketdata.domain.integrity import CheckResult, IntegrityReport
from odyssey_fx.marketdata.domain.publication_log import PublicationLog
from odyssey_fx.marketdata.domain.refill import (
    CalendarRef,
    ProviderRef,
    RefillFilter,
    RefillPlan,
    require_hex_digest,
)
from odyssey_fx.marketdata.domain.refill_manifest import RefillFileRecord, RefillManifest
from odyssey_fx.marketdata.domain.schedule import DelayScenario, SeriesSchedule
from odyssey_fx.marketdata.domain.series import PriceBasis, SeriesId
from odyssey_fx.marketdata.domain.snapshot import (
    ConversionRecord,
    PartitionId,
    PartitionRecord,
    SnapshotManifest,
    SourceFile,
)
from odyssey_fx.marketdata.domain.spread_table import (
    SpreadTable,
    SpreadTableRef,
    SpreadTableUnavailable,
)
from odyssey_fx.marketdata.domain.swap_table import (
    SwapTable,
    SwapTableRef,
    SwapTableUnavailable,
)
from odyssey_fx.marketdata.domain.time_label_correction import (
    TimeLabelCorrectionRecord,
    TimeLabelCorrectionRule,
    correction_rule_of,
    verify_correction_weeks,
)
from odyssey_fx.marketdata.domain.time_rule import TimeRuleTableRef
from odyssey_fx.marketdata.domain.timeframe_def import TimeframeDefinition
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ComponentRegistry, ContractKey
from odyssey_fx.strategy.compiler.compiled import (
    CompiledStrategy,
    CompileFailed,
    CompileSucceeded,
)
from odyssey_fx.strategy.compiler.validate import compile_strategy
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.digest import strategy_ref_for
from odyssey_fx.strategy.declarations.specs import ParameterValue
from odyssey_fx.strategy.runtime.evaluator import StrategyEvaluator

__all__ = [
    "AcceptanceService",
    "ConversionInputs",
    "EvaluationOutcome",
    "ExecutionLocked",
    "ExperimentRunOutcome",
    "ParallelRunFailed",
    "ReproductionOutcome",
    "ReviewRunWiring",
    "RunOutcome",
    "SnapshotInputs",
    "TrialLedgerStop",
    "VariantMode",
    "acceptance_service",
    "build_conversion_record",
    "build_experiment_manifest",
    "calendar_ref_of",
    "code_digest",
    "code_version",
    "compile_experiment_strategy",
    "complexity_profiles",
    "env_digest",
    "evaluate_saved_run",
    "execute_run",
    "experiment_ledger",
    "git_state",
    "lock_digest",
    "now_utc",
    "open_snapshot_inputs",
    "require_recorded_files",
    "raw_bar_source",
    "recompute_experiment_id",
    "report_experiment",
    "reproduce_experiment",
    "review_run_wiring",
    "run_experiment",
    "snapshot_store",
    "symbol_spec_ref_of",
]

#: 上位足を生成する組（D03 §5.1）。1時間足からだけ作る。15分足は執行系列なので
#: 集約元にしない。
AGGREGATION_TARGETS: tuple[tuple[str, str], ...] = (("1h", "4h_ny17"), ("1h", "1d_ny17"))


def now_utc() -> UtcTime:
    """受入れ実行時刻（D03 §3.7）。

    `created_at` は記録のみで識別には使わない（D03 §3.7.1）。時刻を取る場所を `app` の
    1関数に閉じ込めるのは、application 層が現在時刻を読まない（＝決定論的である）ことを
    保つためである。
    """
    return UtcTime(datetime.now(UTC))


def code_version() -> str:
    """変換コード版（D03 §3.7 の `conversion.code_version`）。

    import されたパッケージ配下の `.py` の内容から決まるダイジェストを使う（D02 §9.4）。
    git のコミットや作業ツリーの状態からは決めない。コードが変われば snapshot の識別子も
    変わるので、「どのコードが作った snapshot か」が内容だけから分かる。
    """
    package_dir = Path(str(odyssey_fx.__file__)).resolve().parent
    return CodeDigest.from_package_dir(package_dir).digest.hex


def raw_bar_source(raw_root: Path, time_column: str) -> CsvRawBarSource:
    """原 CSV の読込を組み立てる（D03 §8）。

    `time_column` は列対応の宣言が指す名前。原 CSV の先頭列は無名なので、読込時に
    この名前を与える。
    """
    return CsvRawBarSource(root=raw_root, time_column=time_column)


def snapshot_store(snapshots_root: Path) -> ParquetSnapshotStore:
    """snapshot の保存・読込を組み立てる（D03 §8）。"""
    return ParquetSnapshotStore(root=snapshots_root)


def snapshot_manifest_payload(manifest: SnapshotManifest) -> Mapping[str, Any]:
    """検算済みの snapshot の manifest を `manifest.json` と同じ形にする（D03 §3.7.1）。

    報告（`tools/ops/refill_report.py`）が集計に使う。`snapshot_store(...).read_manifest` が
    識別子を計算し直して確かめた型から作るので、ファイルを別に読み直さない。
    """
    return manifest_payload(manifest)


def build_conversion_record(
    calendar: TradingCalendar,
    time_convention: str,
    *,
    time_label_correction: TimeLabelCorrectionRecord | None = None,
) -> ConversionRecord:
    """変換の版の記録を作る（D03 §3.7）。

    コード版・時刻規約・集約規則の版・カレンダーの識別と版をまとめる。これらはすべて
    snapshot の識別子の計算対象なので、どれか1つでも変われば別の snapshot になる。列対応の宣言に
    時刻ラベルの補正規則があれば、当てた規則と動かした本数・再検査の結果も記録する（D03 §4 の
    v1.19）。
    """
    return ConversionRecord(
        code_version=code_version(),
        time_convention=time_convention,
        aggregation_rule_version=AGGREGATION_RULE_VERSION,
        calendar_id=calendar.id,
        calendar_version=calendar.version,
        time_label_correction=time_label_correction,
    )


@dataclass(frozen=True, slots=True)
class AcceptanceService:
    """設定済みの受入れユースケース（D03 §4 の 1〜8）。

    原データの読込ポート・snapshot の保存ポート・設定（列対応、カレンダー、時間足定義、
    期間境界）を結線した状態で持ち、「原ファイルの列を渡せば暫定 snapshot ができる」
    ところまでを1つにまとめる。

    検査・分類・識別子の計算はすべて `marketdata.application` が行う。本型が足すのは
    結線と、ポート越しの入出力（読み・書き）の順序だけである。
    """

    source: RawBarSource
    store: SnapshotStore
    datasource: DataSourceConfig
    calendar: TradingCalendar
    timeframe_defs: Mapping[str, TimeframeDefinition]
    boundaries: AccessBoundaries = INITIAL_ACCESS_BOUNDARIES
    #: 補充した足のファイルの読込（リポジトリの基点から `data/raw/market/refill/…` を読む。
    #: D03 §14.11）。補充分を渡さない受入れでは使わない。
    refill_source: RawBarSource | None = None

    def timeframe_definition(self, timeframe_id: str) -> TimeframeDefinition:
        """設定から時間足定義を引く。定義の無い時間足は拒否する（D03 §3.2）。

        後段で引けずに失敗するより、どの時間足が足りないかが分かる位置で止める。
        """
        definition = self.timeframe_defs.get(timeframe_id)
        if definition is None:
            raise MarketDataValueError(
                f"時間足 {timeframe_id!r} の定義が設定に無い（D03 §3.2）。"
                f" 設定にあるのは {sorted(self.timeframe_defs)}"
            )
        return definition

    def timeframe_ref(self, timeframe_id: str) -> TimeframeRef:
        """時間足の参照を設定の定義から作る（D03 §3.2）。

        **版は設定ファイルが宣言したもの**を使う。ここで版を固定すると、時間足定義の版を
        上げても系列の参照が古い版のままになり、manifest に記録した系列と実際に使った
        定義が食い違う。
        """
        return self.timeframe_definition(timeframe_id).ref

    def read_source_file(
        self, symbol: Symbol, timeframe_id: str
    ) -> tuple[RawFile, tuple[Bar, ...]]:
        """原ファイルを**1回読んで**、その登録と正規化した足を作る（D03 §4 の 1〜3）。

        列対応の宣言に時刻ラベルの補正規則があれば当てる（D03 §4 の v1.19）。補正した足が要る
        ときは `read_source_file_with_correction` を使う。
        """
        raw_file, bars, _ = self.read_source_file_with_correction(symbol, timeframe_id)
        return raw_file, bars

    def read_source_file_with_correction(
        self, symbol: Symbol, timeframe_id: str
    ) -> tuple[RawFile, tuple[Bar, ...], tuple[Bar, ...]]:
        """原ファイルを**1回読んで**、登録・正規化した足・時刻ラベルを補正した足を作る（D03 §4）。

        内容の sha256 と行を同じ読込から得る。別々に読むと、その間にファイルが差し替わった
        ときに manifest の出所の記録（sha256・行数）が実データと食い違い、「記録どおりで
        ない snapshot」ができてしまう（D03 §3.7.1）。

        `source` 列の値が宣言に無ければ拒否する。宣言していない出所の行を黙って取り込むと、
        manifest の出所の記録が実データと食い違う（D03 §3.7 の `provenance_counts`）。
        """
        name = self.datasource.file_name(symbol, timeframe_id)
        content = self.source.read_file(name)
        raw_file = RawFile(
            path=f"{self.datasource.root}/{name}",
            sha256=content.sha256,
            symbol=symbol,
            timeframe=self.timeframe_ref(timeframe_id),
            declared_basis=self.datasource.basis_declaration.value,
        )

        for index, row in enumerate(content.rows):
            value = row.get(self.datasource.mapping.source_column, "")
            if value not in self.datasource.allowed_sources:
                raise MarketDataValueError(
                    f"{raw_file.path} row {index}: 出所 {value!r} は宣言に無い"
                    f"（{sorted(self.datasource.allowed_sources)}）。"
                    " 宣言していない出所の行は受け入れない（D03 §4 の 2）"
                )

        bars, corrected = normalize_rows_with_correction(
            raw_file,
            content.rows,
            self.datasource.mapping,
            self.timeframe_definition(timeframe_id),
            self.calendar,
            correction=self.datasource.time_label_correction,
        )
        return raw_file, bars, corrected

    def read_refill_file(
        self, manifest: RefillManifest, record: RefillFileRecord
    ) -> tuple[RawFile, tuple[Bar, ...]]:
        """補充した足のファイルを**1回読んで**、その登録と正規化した足を作る（D03 §4 の v1.15）。

        系列はファイル名からではなく補充の manifest の記録（`(ファイル名, 銘柄, 時間足)`）から
        決める。読んだ内容の sha256 と行数が manifest の記録と一致しなければ、何も書かずに
        食い違いとして止める（D03 §14.11.1 の W5。検算の後に差し替わった場合を含む）。
        `source` 列の値は列対応の宣言の `allowed_sources` に入っていなければならない（補充分を
        受け入れるのは `dukascopy_refill` を足した宣言の版 2。D03 §9）。
        """
        if self.refill_source is None or record.series is None or record.rows is None:
            raise MarketDataValueError("refill files are read only by a refill-aware acceptance")
        path = f"{REFILL_SOURCE_ROOT}/{manifest.refill_id}/{record.name}"
        content = self.refill_source.read_file(path)
        if content.sha256 != record.sha256 or len(content.rows) != record.rows:
            raise RefillStoreInconsistent(
                f"{path}: sha256 {content.sha256} / {len(content.rows)} rows differ from the refill"
                f" manifest ({record.sha256} / {record.rows} rows). Nothing was written"
                " (D03 §14.11.1 W5・W6)"
            )
        series = record.series
        definition = self.timeframe_definition(series.timeframe.id)
        if definition.ref != series.timeframe:
            raise MarketDataValueError(
                f"{path}: the refill records {series.timeframe}, but the timeframe definition is"
                f" {definition.ref} (D03 §3.2)"
            )
        if series.basis is not self.datasource.basis_declaration.value:
            raise MarketDataValueError(
                f"{path}: the refill basis {series.basis.value} differs from the declared basis"
                f" {self.datasource.basis_declaration.value.value} (D03 §2)"
            )
        for index, row in enumerate(content.rows):
            value = row.get(self.datasource.mapping.source_column, "")
            if value not in self.datasource.allowed_sources:
                raise MarketDataValueError(
                    f"{path} row {index}: 出所 {value!r} は宣言に無い"
                    f"（{sorted(self.datasource.allowed_sources)}）。補充分を受け入れるには"
                    " `dukascopy_refill` を足した列対応の宣言のうち、補充分の入力 snapshot と同じ"
                    "補正規則のもの（補正後の snapshot なら legacy_merged_csv_v3.yaml、補正なしなら"
                    " legacy_merged_csv_v2.yaml）を使う（D03 §4・§9）"
                )
        raw_file = RawFile(
            path=path,
            sha256=content.sha256,
            symbol=series.symbol,
            timeframe=series.timeframe,
            declared_basis=series.basis,
        )
        bars = normalize_rows(
            raw_file, content.rows, self.datasource.mapping, definition, self.calendar
        )
        return raw_file, bars

    def aggregate_all(
        self, bars_by_series: Mapping[SeriesId, tuple[Bar, ...]]
    ) -> tuple[dict[SeriesId, tuple[Bar, ...]], tuple[CheckResult, ...]]:
        """上位足を生成する（D03 §4 の 6、§5）。

        1時間足から 4時間足・日足を作る。生成できなかった区間（構成足が欠けている区間）
        の報告も返す。渡さないと「生成されなかった」事実が記録から消える。
        """
        generated: dict[SeriesId, tuple[Bar, ...]] = {}
        findings: list[CheckResult] = []
        for source_id, target_id in AGGREGATION_TARGETS:
            source_def = self.timeframe_definition(source_id)
            target_def = self.timeframe_definition(target_id)
            for series, bars in sorted(bars_by_series.items(), key=lambda pair: str(pair[0])):
                if series.timeframe.id != source_id:
                    continue
                target_series = SeriesId(
                    symbol=series.symbol,
                    timeframe=TimeframeRef(id=target_id, version=target_def.ref.version),
                    basis=series.basis,
                )
                result = aggregate(
                    bars,
                    source_timeframe_def=source_def,
                    target_series=target_series,
                    target_timeframe_def=target_def,
                    calendar=self.calendar,
                )
                # 1本も生成できなかった系列は**記録しない**（構成足がすべて不完全な
                # とき）。空の系列を入れると、覆う区間も partition も決められず manifest の
                # 組み立てが壊れる。生成できなかった事実は `findings` が伝える（D03 §5.2）。
                if result.bars:
                    generated[target_series] = result.bars
                findings.extend(result.findings)
        return generated, tuple(findings)

    def accept(
        self,
        targets: Sequence[tuple[Symbol, str]],
        *,
        created_at: UtcTime,
        refills: Sequence[RefillManifest] = (),
    ) -> PendingSnapshot:
        """原ファイルを受け入れて暫定 snapshot を組み立てる（D03 §4 の 1〜8）。

        `targets` は `(銘柄, 時間足の id)` の列。読む順は呼び出し側が決めるが、識別子は
        列挙順に依存しない（各列を正規順序へ整列するため、D03 §3.7.1）。

        `refills` は検算を済ませた補充分の manifest（`data accept --refill`。D03 §4 の v1.15・
        §14.11）。補充した足のファイルも `SourceFile` として登録し、同じ系列の原ファイルの足と
        合わせて 1 つの原系列にする。渡さなければ従来と同じ受入れである。

        実体（partition の Parquet）と検査報告の書き出しは行わない。書く場所は暫定か確定
        かで変わるので、呼び出し側（`app.cli`）が決める。
        """
        rule = self.datasource.time_label_correction
        if rule is not None:
            # 列挙した週を夏時間の暦から検算してから当てる（D03 §4 の v1.19。人間の決定 DST-1）。
            verify_correction_weeks(rule, self.calendar)
        raw_files: list[RawFile] = []
        bars_by_file: dict[str, tuple[Bar, ...]] = {}
        bars_by_series: dict[SeriesId, tuple[Bar, ...]] = {}
        corrected_by_series: dict[SeriesId, tuple[Bar, ...]] = {}
        for symbol, timeframe_id in targets:
            raw_file, bars, corrected = self.read_source_file_with_correction(symbol, timeframe_id)
            raw_files.append(raw_file)
            bars_by_file[raw_file.path] = bars
            bars_by_series[raw_file.series] = bars
            corrected_by_series[raw_file.series] = corrected
        correction: TimeLabelCorrectionRecord | None = None
        if rule is not None:
            # 補正の後の再検査（重複・休場帯の足。D03 §4 の v1.19、人間の決定 DST-2）は、補充分を
            # 合わせる前の原ファイルの足に対して行う（補充した足には補正を当てない）。
            recheck_corrected_bars(
                bars_by_series,
                corrected_by_series,
                timeframe_defs=self.timeframe_defs,
                calendar=self.calendar,
            )
            correction = correction_record(rule, bars_by_series.keys(), corrected_by_series)
        refill_files: list[tuple[RawFile, tuple[Bar, ...]]] = []
        for manifest in refills:
            for record in manifest.bar_files:
                raw_file, bars = self.read_refill_file(manifest, record)
                refill_files.append((raw_file, bars))
                raw_files.append(raw_file)
                bars_by_file[raw_file.path] = bars
        if refill_files:
            bars_by_series = merge_refill_bars(bars_by_series, refill_files)

        aggregated, findings = self.aggregate_all(bars_by_series)
        return build_pending_snapshot(
            created_at=created_at,
            raw_files=tuple(raw_files),
            bars_by_file=bars_by_file,
            timeframe_defs=self.timeframe_defs,
            calendar=self.calendar,
            boundaries=self.boundaries,
            basis_declaration=self.datasource.basis_declaration,
            conversion=build_conversion_record(
                self.calendar,
                self.datasource.mapping.time_convention,
                time_label_correction=correction,
            ),
            aggregated_bars=aggregated,
            aggregated_findings=findings,
        )


def acceptance_service(
    *,
    repo_root: Path,
    snapshots_root: Path,
    datasource: DataSourceConfig,
    calendar: TradingCalendar,
    timeframe_defs: Mapping[str, TimeframeDefinition],
    boundaries: AccessBoundaries = INITIAL_ACCESS_BOUNDARIES,
) -> AcceptanceService:
    """受入れユースケースを結線する（D01 §7）。

    `repo_root` はリポジトリの基点。原データの基点は、そこに設定の `root`
    （`data/raw/market`）を継いだ位置になる。`snapshots_root` は snapshot の基点
    （`data/snapshots/`）で、暫定・確定のどちらのディレクトリもこの下に作る。
    """
    return AcceptanceService(
        source=raw_bar_source(repo_root / datasource.root, datasource.mapping.time_column),
        store=snapshot_store(snapshots_root),
        datasource=datasource,
        calendar=calendar,
        timeframe_defs=timeframe_defs,
        boundaries=boundaries,
        refill_source=raw_bar_source(repo_root, datasource.mapping.time_column),
    )


# --- 単一 run の実行と評価（D06 §4.2、D07 §4）---------------------------------


#: 段階2で読める期間の分類（D03 §3.8、ADR-0014）。
#:
#: 研究履歴だけを読む。封印期間（`LEGACY_HOLDOUT`）は探索から隔離する対象であり、閲覧は
#: 記録と許可の手続き（段階4・D07 v0.2 の `holdout_gate`）を通ってからでないと行えない。
#: 未分類の隔離期間（`QUARANTINED_UNASSIGNED`）は**いかなる経路でも読めない**（同節）。
_READABLE_ACCESS_CLASSES: frozenset[AccessClass] = frozenset({AccessClass.RESEARCH_HISTORY})


def lock_digest(repo_root: Path) -> LockDigest:
    """`uv.lock` の内容ダイジェスト（D02 §9.4）。"""
    return LockDigest.from_lock_file(Path(repo_root) / "uv.lock")


def code_digest() -> CodeDigest:
    """import されたパッケージのソース内容のダイジェスト（D02 §9.4）。"""
    package_dir = Path(str(odyssey_fx.__file__)).resolve().parent
    return CodeDigest.from_package_dir(package_dir)


def env_digest() -> EnvDigest:
    """実行環境のダイジェスト（D02 §9.4）。

    同じ `uv.lock` でも環境が違えば別の wheel が選ばれ数値結果が変わりうるため、実行の
    識別子に含める（ADR-0006）。`odyssey_fx` 自身はソース内容のダイジェストが識別するので
    配布物の一覧から外す。
    """
    distributions: dict[str, str] = {}
    for distribution in metadata.distributions():
        name = distribution.metadata["Name"]
        if not name or name.replace("_", "-").lower() == "odyssey-trading-research":
            continue
        distributions[name] = distribution.version or ""
    return EnvDigest.from_environment(
        python_implementation=platform.python_implementation(),
        python_version=".".join(str(part) for part in sys.version_info[:3]),
        sys_platform=sys.platform,
        machine=platform.machine(),
        distributions=distributions,
    )


def git_state(repo_root: Path) -> tuple[str, bool]:
    """git のコミットと作業ツリーの汚れ（D06 §9.3 の識別の群）。

    識別子の算出には使わない（D02 §9.4）。成果物から「どのコミットで実行したか」を人が
    辿れるようにするための記録である。git が使えない環境では空のコミットと `dirty=True`
    を返す（実際の状態が分からないことを「きれい」と記録しない）。
    """
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return ("", True)
    return (commit, bool(status.strip()))


def symbol_spec_ref_of(spec: SymbolSpec) -> SymbolSpecRef:
    """銘柄仕様の版参照（D06 §9.3 の `ConfigDigest` の対象）。

    価格刻み・数量刻みを変えた実行は丸めが変わるので、内容から作ったダイジェストを参照に
    する。固定の文字列にすると、中身の違う仕様が同じ `ConfigDigest` になる。
    """
    return SymbolSpecRef(symbol=spec.symbol, version=spec.version, digest=digest(spec))


def calendar_ref_of(calendar: TradingCalendar) -> str:
    """カレンダーの版参照（D06 §9.3）。休場を足すと版が上がるので参照も変わる。"""
    return f"{calendar.id}@v{calendar.version}"


@dataclass(frozen=True, slots=True)
class _IntrabarBars:
    """下位足の供給（D06 §7.4）。解像度階層が2段以上のときだけ使う。

    `IntrabarSeries`（`backtest.application.ports`）を構造的に満たす。読めるのは許可された
    partition の足だけで、関門は `PartitionedBars` が持つ（D03 §6.1）。
    """

    bars: Mapping[SeriesId, tuple[Bar, ...]]
    #: 系列ごとの足の開始時刻（`bars` と同じ並び）。二分探索の索引で、構築時に1度だけ作る。
    _starts: Mapping[SeriesId, tuple[datetime, ...]] = field(
        init=False, repr=False, compare=False, default_factory=dict
    )

    def __post_init__(self) -> None:
        # 二分探索は足が開始時刻の昇順に並んでいることを前提にする。読み出し層
        # （`PartitionedBars`）が並べているが、崩れていれば間違った足を黙って返すことになるので、
        # 構築時に1度だけ確かめ、崩れていれば止める（同じ開始時刻が並ぶことは妨げない）。
        frozen = MappingProxyType(dict(self.bars))
        starts: dict[SeriesId, tuple[datetime, ...]] = {}
        for series, bars in frozen.items():
            values = tuple(bar.bar_start.value for bar in bars)
            for index in range(1, len(values)):
                if values[index] < values[index - 1]:
                    raise MarketDataValueError(
                        f"the bars of {series} are not in ascending order of bar_start"
                        f" ({bars[index].bar_start} follows {bars[index - 1].bar_start});"
                        " the intrabar series needs them sorted (D06 §7.4)"
                    )
            starts[series] = values
        object.__setattr__(self, "bars", frozen)
        object.__setattr__(self, "_starts", MappingProxyType(starts))

    def bars_in(self, series: SeriesId, interval: Interval) -> tuple[Bar, ...]:
        """区間に**収まる**下位足（D06 §7.4）。

        開始時刻が区間の始まり以上・区間の終わり未満の足を二分探索で切り出し、その中で終わりが
        区間の終わり以下の足を返す。足は開始時刻の昇順で、終わりは開始より後（`Interval`）なので、
        開始が区間の終わり以上の足は区間に収まらない。返す足と並びは、全件を先頭から走査して
        「始まりが区間の始まり以上かつ終わりが区間の終わり以下」で選ぶのと同じである。
        """
        bars = self.bars.get(series, ())
        starts = self._starts.get(series, ())
        low = bisect.bisect_left(starts, interval.start.value)
        high = bisect.bisect_left(starts, interval.end.value, lo=low)
        return tuple(bar for bar in bars[low:high] if bar.bar_end <= interval.end)


@dataclass(frozen=True, slots=True)
class SnapshotInputs:
    """承認済み snapshot から読む、run の入力一式（D03 §6・§7）。"""

    snapshot: ReadableSnapshot
    allowed_partitions: frozenset[PartitionId]
    #: 研究の run では、引くたびにファイルから読む対応表（`open_snapshot_inputs`）。足を覚えるのは
    #: `verified_bars` だけ。
    partition_bars: Mapping[PartitionId, tuple[Bar, ...]]
    schedules: Mapping[SeriesId, SeriesSchedule]
    _verified: VerifiedPartitionBars | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def verified_bars(self, label: str) -> VerifiedPartitionBars:
        """読み取りの関門を通した足の写し（D03 §3.7.1・§6.1）。

        **最初に使う読み取り経路で1度だけ**照合する。

        as-of ビュー・執行系列ビュー・公開フィード（遅延シナリオがあれば公開記録も）は同じ
        snapshot・許可集合・足を受け取り、以前はそれぞれが同じ内容照合を行っていた。照合は
        最初にこれを呼んだ経路（従来と同じく、遅延シナリオがあれば公開記録の組み立て、
        なければ as-of ビューの構築）で行い、以後の経路は結果を共有する。照合の失敗は
        従来と同じ時点・同じ型で起き、文言の頭に snapshot の識別子を足す（標準と候補の組は
        partition の名前が同じなので、名前だけではどちらのファイルか分からない。D67 第4.2節）。
        失敗した照合は覚えないので、次に呼べば同じ失敗になる。`label` は照合を行う経路の名前
        （型の検査の失敗の文言に載る）。
        """
        cached = self._verified
        # 覚えた写しは、この入力一式の snapshot・許可集合で関門を通ったものに限って使う。
        # そうでなければ（外から差し替えられたものを含む）照合し直す。
        if cached is not None and cached.verified_for(self.snapshot, self.allowed_partitions):
            return cached
        try:
            verified = VerifiedPartitionBars(
                self.snapshot, self.allowed_partitions, self.partition_bars, label=label
            )
        except PartitionContentMismatch as exc:
            raise PartitionContentMismatch(f"snapshot {self.snapshot.snapshot_id}: {exc}") from exc
        object.__setattr__(self, "_verified", verified)
        return verified


@dataclass(frozen=True, slots=True)
class ConversionInputs:
    """承認済みの換算の snapshot から読む、run の入力一式（D06 §19.2・§19.4）。

    読むのは、脚に使う 1 分足の開始の時刻と終値だけで、足は作らない（D67 第3.3節）。ほかの系列の
    ファイルは、準備の照合（`require_recorded_files`）だけが見る。
    """

    snapshot: ReadableSnapshot
    allowed_partitions: frozenset[PartitionId]
    store: ParquetSnapshotStore
    _closes: dict[SeriesId, MinuteCloses] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def minute_closes(self, series: SeriesId) -> IndexedMinutes[MinuteClose]:
        """系列の、許可された 1 分足（開始時刻の昇順。無ければ空）。

        最初に使うときに 1 度だけ、照合しながら読んで覚える。失敗は覚えないので、次に呼べば同じ失敗
        になる（`SnapshotInputs.verified_bars` と同じ）。
        """
        found = self._closes.get(series)
        if found is None:
            require_allowed_partitions(self.snapshot, self.allowed_partitions)
            records = _readable_records(self, series)
            found = self.store.read_minute_closes(str(self.snapshot.snapshot_id), records)
            self._closes[series] = found
        return found


def _readable_records(
    inputs: SnapshotInputs | ConversionInputs, series: SeriesId
) -> tuple[PartitionRecord, ...]:
    """系列の、許可された partition の記録（区間の始まりの昇順）。"""
    found = (
        record
        for record in inputs.snapshot.manifest.partitions
        if record.partition_id.series == series and record.partition_id in inputs.allowed_partitions
    )
    return tuple(sorted(found, key=lambda record: record.interval.start.value))


def _require_matching_calendar(
    manifest: SnapshotManifest, calendar: TradingCalendar, snapshot_id: str
) -> None:
    """snapshot が記録したカレンダーと同じものを使うことを確かめる（D03 §3.7）。

    承認済みの足と完全性検査の報告は、受入れのときのカレンダーで作られている
    （`SnapshotManifest.conversion` が版を記録している）。別の版のカレンダーで run を
    組むと、休場・夏時間・セッション境界の違いが公開イベントの予定と入力不足の判定を
    変えてしまう。**受入れをやり直さないまま結果の意味だけが変わる**ので、実行する前に
    止める。

    カレンダーを変えたいときは、そのカレンダーで受入れからやり直す（D03 §4 の 9 が
    分類の段でそれを行う）。
    """
    recorded = manifest.conversion
    if recorded.calendar_id == calendar.id and recorded.calendar_version == calendar.version:
        return
    raise MarketDataValueError(
        f"snapshot {snapshot_id} was accepted with the calendar"
        f" {recorded.calendar_id}@v{recorded.calendar_version} but the run was given"
        f" {calendar.id}@v{calendar.version}; a different calendar changes the publication"
        " schedule and the missing-input decisions without re-running acceptance (D03 §3.7)"
    )


def require_recorded_files(snapshots_root: Path, snapshot: ReadableSnapshot) -> None:
    """足のファイルの中身が目録どおりであることを、足に直さずに確かめる（D67 第3.1節の 3）。

    探索・再現・採用審査・事前スクリーニング・事前登録の検査・単一の実験の**準備**で、試行台帳
    （単一の実験では記録票）に書く前に行う。見るのは、`open_snapshot_inputs` が読める partition の
    全部。使えないファイルは `PartitionFileDamaged`、無いファイルは `FileNotFoundError`。並列の子
    （親が済ませている）と最終検証では行わない。

    使う前の照合（`SnapshotInputs.verified_bars`・`ConversionInputs.minute_closes`）は、これとは別に
    行う。準備の後に替わったファイルと、足に直す所の誤りは、そちらで見つかる。
    """
    store = snapshot_store(snapshots_root)
    snapshot_id = str(snapshot.snapshot_id)
    for record in snapshot.manifest.partitions:
        if record.partition_id.access_class in _READABLE_ACCESS_CLASSES:
            store.require_recorded_file(snapshot_id, record)


def open_snapshot_inputs(
    *,
    snapshots_root: Path,
    snapshot_id: str,
    calendar: TradingCalendar,
    timeframe_defs: Mapping[str, TimeframeDefinition],
) -> SnapshotInputs:
    """承認済み snapshot を開き、読める partition と公開予定を揃える（D03 §3.7.1）。

    **読めるのは研究履歴の partition だけ**である（`_READABLE_ACCESS_CLASSES`）。封印期間と
    未分類の隔離期間を許可集合へ入れないので、段階2の実行と評価は封印されたデータへ触れる
    経路を1本も持たない（D07 §14）。

    **足のファイルには触らない**。足は、`partition_bars` を引いたときに読む（D67 第3.1節の 2）。
    """
    store = snapshot_store(snapshots_root)
    return _snapshot_inputs(store, store.open_readable(snapshot_id), calendar, timeframe_defs)


def _snapshot_inputs(
    store: ParquetSnapshotStore,
    snapshot: ReadableSnapshot,
    calendar: TradingCalendar,
    timeframe_defs: Mapping[str, TimeframeDefinition],
) -> SnapshotInputs:
    """`open_snapshot_inputs` の、目録を読んだ後の部分。"""
    manifest = snapshot.manifest
    snapshot_id = str(snapshot.snapshot_id)
    _require_matching_calendar(manifest, calendar, snapshot_id)
    allowed = frozenset(
        record.partition_id
        for record in manifest.partitions
        if record.partition_id.access_class in _READABLE_ACCESS_CLASSES
    )
    if not allowed:
        raise MarketDataValueError(
            f"snapshot {snapshot_id} has no research-history partition;"
            " stage 2 reads only RESEARCH_HISTORY data (D03 §3.8)"
        )
    schedules: dict[SeriesId, SeriesSchedule] = {}
    for record in manifest.series:
        series = record.series_id
        definition = timeframe_defs.get(series.timeframe.id)
        if definition is None:
            raise MarketDataValueError(
                f"the snapshot records the series {series} but the configuration has no"
                f" definition for the timeframe {series.timeframe.id!r} (D03 §3.2)"
            )
        if definition.ref != series.timeframe:
            # **版まで揃っていることを確かめる**（D03 §3.1・§3.2）。系列の記録は定義の版を
            # 持っており、承認済みの足はその版の整列規則で作られている。名前だけで引くと、
            # 版を上げた定義で公開イベントの予定と足境界が変わり、**受入れをやり直さない
            # まま評価の対象が変わる**。執行系列だけを見ていても、評価系列の定義が
            # 差し替わっていれば戦略の判断が変わる。
            raise MarketDataValueError(
                f"the snapshot records the series {series} with the timeframe definition"
                f" {series.timeframe} but the configuration supplies {definition.ref};"
                " a different definition changes the bar boundaries the approved bars were"
                " accepted with (D03 §3.1・§3.2)"
            )
        schedules[series] = SeriesSchedule(
            series=series, timeframe_def=definition, calendar=calendar
        )
    return SnapshotInputs(
        snapshot=snapshot,
        allowed_partitions=allowed,
        partition_bars=store.bars_on_demand(snapshot_id, sorted(allowed, key=str)),
        schedules=schedules,
    )


def compile_experiment_strategy(
    experiment: ExperimentConfig, timeframe_defs: Mapping[str, TimeframeDefinition]
) -> CompiledStrategy:
    """実験設定の戦略宣言を解決済み設定へコンパイルする（D04 §12、D05 §5）。

    失敗を結果として返す型（`CompileFailed`）をそのまま外へ出さず、設定の誤りとして
    言い換える。宣言の書き誤りは人間が直すものであり、run を開始する前に止める。
    """
    timeframes = {definition.ref: definition for definition in timeframe_defs.values()}
    outcome = compile_strategy(experiment.strategy, INITIAL_CATALOG, timeframes)
    if not isinstance(outcome, CompileSucceeded):
        raise MarketDataValueError(
            f"the strategy declaration of {experiment.experiment_id!r} does not compile: {outcome}"
        )
    return outcome.compiled


def _publication_log(inputs: SnapshotInputs, scenario: DelayScenario | None) -> PublicationLog:
    """遅延シナリオを当てた実現公開時刻の記録（D07 §18.3、D03 §3.6）。

    遅延の計算そのものは市場データの規則（`build_publication_log` と `DelayScenario`）が持ち、
    ここは「実験設定の遅延シナリオをどの足に当てるか」を結線するだけである。当てる足は
    as-of ビュー・公開フィードと同じ、許可された partition の足である。
    """
    if scenario is None:
        return PublicationLog()
    return build_publication_log(
        inputs.snapshot,
        inputs.allowed_partitions,
        inputs.verified_bars("build_publication_log"),
        inputs.schedules,
        scenario,
    )


@dataclass(frozen=True, slots=True)
class RunOutcome:
    """1回の run の成果（CLI が表示に使う）。"""

    result: BacktestResult
    run_id: RunId
    directory: Path


@dataclass(frozen=True, slots=True)
class _RunPlan:
    """run を始める前に決まるもの一式（実行条件・識別子・結線済みの市場データ）。

    `execute_run`（`run` コマンド）と実験の経路（`experiment run` / `experiment reproduce`）が
    同じ組み立てを使う。`RunId` は run の前に決まる（ADR-0006）ので、実験の経路はここで予測
    した識別子で既存の成果物を確かめ、記録票に `ConfigDigest` を固定する（D07 §19.2・§19.6）。
    """

    experiment: ExperimentConfig
    calendar: TradingCalendar
    inputs: SnapshotInputs
    spec: SymbolSpec
    compiled: CompiledStrategy
    config: RunConfig
    config_digest: ConfigDigest
    symbol_spec_ref: SymbolSpecRef
    calendar_ref: str
    timeframe_refs: tuple[TimeframeRef, ...]
    code: CodeDigest
    lock: LockDigest
    environment: EnvDigest
    run_id: RunId
    git_commit: str
    git_dirty: bool
    publication_log: PublicationLog
    #: リポジトリの基点（MT5 経路の run が承認済みの時刻の規則の表の一覧を読む。D06 §18.9 の 3）。
    #: 既定は置かない（渡し忘れると、今のディレクトリの別の一覧を黙って読む）。
    repo_root: Path
    #: 最終検証の run だけが渡す物（研究の run は `None`）。最終検証の run の目印でもある。
    final: FinalInputs | None = None
    #: 換算の snapshot の入力一式（決済通貨が口座通貨と違う run だけ。D06 v1.20 案 §19.2）。
    conversion_inputs: ConversionInputs | None = None
    #: スワップを計上する研究の run が読む値の版（実験設定の `swap_table` が指す版を保存先から
    #: 読んだもの。読めなければ `SwapTableUnavailable` で、エンジンが run の失敗にする。計上しない
    #: run は `None`。D34 §5.2、仮置き 8【決定】）。最終検証の run は `final.swap_table` を使う。
    swap_table: SwapTable | SwapTableUnavailable | None = None
    #: 幅の表を使う研究の run が読む表の版（run の設定の表の版の参照が指す版を保存先から読んだもの。
    #: 読めなければ `SpreadTableUnavailable` で、実行前の能力検査が実行不可にする。固定の幅の run は
    #: `None`。D50 第4.3節。実装 PR 3）。
    spread_table: SpreadTable | SpreadTableUnavailable | None = None


#: 幅の表の版の保存先のディレクトリの名前（スワップの値の版の保存先と同じ親の下。D50 第6.1節・
#: 決定 P8。実装 PR 3 の仮置き: 保存先を指す画面の入口はまだ作らない）。
SPREAD_TABLES_DIRECTORY_NAME: Final = "spread_tables"


def default_spread_tables_root(snapshots_root: Path) -> Path:
    """幅の表の版の保存先の既定（`--snapshots` の親の下の `spread_tables`。表を作るツールが書く
    `data/spread_tables/` と同じ）。"""
    return Path(snapshots_root).parent / SPREAD_TABLES_DIRECTORY_NAME


def _spread_table_of(
    ref: SpreadTableRef | None, spread_tables_root: Path
) -> SpreadTable | SpreadTableUnavailable | None:
    """run の設定の表の版の参照が指す版を読む（固定の幅の run は `None`。D50 第6.1節）。

    読めない（保存先に無い・承認前・中身が参照と合わない）ときは `SpreadTableUnavailable` を返し、
    実行前の能力検査が実行不可にする（D50 第4.3節の (1)）。
    """
    return None if ref is None else load_spread_table(spread_tables_root, ref)


#: スワップの値の版の保存先のディレクトリの名前（`--snapshots` の親の下。D34 §5.3、仮置き 7
#: 【決定】）。
SWAP_TABLES_DIRECTORY_NAME: Final = "swap_tables"


def default_swap_tables_root(snapshots_root: Path) -> Path:
    """値の版の保存先の既定（`--snapshots` の親の下の `swap_tables`。D34 §5.3、仮置き 7【決定】）。

    Voyager Research Engine の基点 `data/snapshots` なら `data/swap_tables`。画面の入口は
    `--swap-tables` で上書きできる。
    """
    return Path(snapshots_root).parent / SWAP_TABLES_DIRECTORY_NAME


def _swap_tables_root(snapshots_root: Path, swap_tables_root: Path | None) -> Path:
    return (
        default_swap_tables_root(snapshots_root) if swap_tables_root is None else swap_tables_root
    )


def _swap_table_of(
    ref: SwapTableRef | None, swap_tables_root: Path
) -> SwapTable | SwapTableUnavailable | None:
    """実行の本体の値の版の参照が指す版を読む（計上しない実験は `None`。D34 §5.2）。

    読めない（保存先に無い・承認前・中身が参照と合わない）ときは `SwapTableUnavailable` を返し、
    エンジンが run の失敗にする（D29 §4.6 の (4)、D34 §4.2）。
    """
    return None if ref is None else load_swap_table(swap_tables_root, ref)


@dataclass(frozen=True, slots=True)
class BarSurfaces:
    """足から作った読み取りの面（D65 第3.2節の 10、仮置き 8【決定】）。

    中身は組（読む snapshot・許可された partition・公開記録・執行系列・解像度階層）だけから決まり、
    run の区間・試行・口座によらない。組ごとに 1 回だけ作り、その組の全部の run に引数で渡す。
    封印の許可を入れる欄は無い（最終検証の run だけの物は `FinalInputs`。最終検証の run のビューが
    自分の中に持つ許可の並びは、今までどおり `app.final_run` だけが渡す）。

    **使い回してよい理由**: どの部品も、run の前と後で答えが変わらない。

    - `verified`: 照合を通した足の写し。付け替えられない。系列ごとに並べた面（`readable_for`）は、
      作った後に最初に要るときに 1 度だけ作るが、答えは足と許可集合だけで決まる。
    - `market_data`: 不変。系列ごとの索引（`_visibility`）だけは、run がその系列を初めて読むときに
      1 度だけ足される。答えは足・公開予定・公開記録だけで決まり、読んだ時刻によらない（失敗した
      索引は残らない）。窓の開始時刻の覚え書き（`window_starts`。D26 §2.2 の 3）は、使い回す前から
      プロセスで 1 つで、時間足の定義とカレンダーだけで決まる。
    - `execution_view`・`intrabar`・`mt5`: 不変。索引は構築時に全部作る。
    - `bars_of`: 読み取り専用の対応表と、足の組（`tuple`）。
    """

    verified: VerifiedPartitionBars
    market_data: AsOfView
    execution_view: ExecutionSeriesView
    #: 公開予定を持つ系列ごとの足（時刻順。`verified` から並べ直さずに引いた物）。
    bars_of: Mapping[SeriesId, tuple[Bar, ...]]
    #: 下位足の供給（解像度階層が 1 段なら `None`）。
    intrabar: _IntrabarBars | None
    #: MT5 経路の 1 分足の面と、表22 の材料（HistData の経路では `None`。D06 §18.1）。
    mt5: Mt5BarParts | None

    @classmethod
    def of(
        cls,
        *,
        verified: VerifiedPartitionBars,
        market_data: AsOfView,
        execution_view: ExecutionSeriesView,
        observation: Mt5Observation | None,
        levels: Sequence[SeriesId],
    ) -> BarSurfaces:
        """照合済みの足とビューから、残りの面と索引を作る。`levels` は解像度階層。"""
        schedules = market_data.schedules
        surface = readable_surface(verified, market_data.allowed_partitions)
        bars_of = {series: surface.bars_or_empty(series) for series in schedules}
        return cls(
            verified=verified,
            market_data=market_data,
            execution_view=execution_view,
            bars_of=MappingProxyType(bars_of),
            mt5=None
            if observation is None
            else Mt5BarParts.of(
                observation=observation,
                execution_series=execution_view.series,
                schedules=schedules,
                bars_of=bars_of,
                publication_log=market_data.publication_log,
            ),
            intrabar=None
            if len(levels) < 2
            else _IntrabarBars(bars={level: surface.bars_or_empty(level) for level in levels}),
        )


def _research_surfaces(plan: _RunPlan) -> BarSurfaces:
    """研究の run の、足から作った読み取りの面（封印の許可は渡さない）。

    計画のうち、組で決まる物（入力一式・公開記録・執行系列・解像度階層）だけを使う。

    読み取りの関門の内容照合はここで 1 度だけ行い、全部の読み取り経路で共有する
    （`SnapshotInputs.verified_bars`）。照合の失敗の時機を変えないために、run の計画の時ではなく、
    最初の run の直前に呼ぶ。
    """
    inputs = plan.inputs
    execution_series = plan.experiment.execution_series
    verified = inputs.verified_bars("AsOfView")
    return BarSurfaces.of(
        verified=verified,
        market_data=AsOfView(
            snapshot=inputs.snapshot,
            allowed_partitions=inputs.allowed_partitions,
            schedules=inputs.schedules,
            partition_bars=verified,
            publication_log=plan.publication_log,
        ),
        execution_view=ExecutionSeriesView(
            snapshot=inputs.snapshot,
            series=execution_series,
            allowed_partitions=inputs.allowed_partitions,
            partition_bars=verified,
            schedule=inputs.schedules[execution_series],
        ),
        observation=Mt5Observation.from_snapshot(inputs.snapshot),
        levels=plan.experiment.execution_policy.resolution_hierarchy.levels,
    )


@dataclass(frozen=True, slots=True)
class FinalInputs:
    """最終検証の run（`app.final_run`）だけが渡す物（R4b の番号付きの仮置き）。"""

    #: 公開フィードの組み立て（関所の許可の並びを渡した `build_feed`。D09 §9.10.3 の 4）。
    feed: Callable[..., PublicationFeed]
    #: 能力検査に渡す検査報告（研究履歴と封印の snapshot の分を合わせたもの）。
    integrity: IntegrityReport
    #: 承認済みの時刻の規則の表の一覧。
    approved_list: Path
    #: 換算の脚の供給（決済通貨が口座通貨と違う run だけ。D06 v1.20 案 §19.14）。
    conversion: ConversionSupply | None
    #: スワップを計上する run が読む値の版（後継の版の研究の期間の行と、関所の許可の週の封印の行。
    #: D29 §3.9.7。計上しない run は `None`）。
    swap_table: SwapTable | SwapTableUnavailable | None
    #: 幅の表を使う run が読む表（後継の版の研究期間の部分と、関所の許可の週から集計した封印の期間の
    #: 部分。D50 第6.3節の P13。固定の幅の run は `None`）。
    spread_table: SpreadTable | SpreadTableUnavailable | None
    #: 能力検査の報告に写す原ファイルの記録（研究履歴と封印の snapshot の分。`integrity` と同じ
    #: 合わせ方。D06 §3 の `sources`）。
    sources: tuple[SourceFile, ...]


def _plan_run(
    *,
    experiment: ExperimentConfig,
    calendar: TradingCalendar,
    timeframe_defs: Mapping[str, TimeframeDefinition],
    symbol_specs: Mapping[Symbol, SymbolSpec],
    snapshots_root: Path,
    repo_root: Path,
    swap_tables_root: Path | None = None,
) -> _RunPlan:
    """snapshot を開き、戦略をコンパイルし、実行条件と識別子を計算する（run はまだ始めない）。

    スワップを計上する実験（`experiment.swap_table_ref` がある）は、値の版の参照を `RunConfig` に
    入れ（`ConfigDigest` の材料。D29 仮置き 10【決定】）、`swap_tables_root`（省くと
    `default_swap_tables_root(snapshots_root)`）から値の版を読む（D34 §5.2・§5.3）。
    """
    inputs = open_snapshot_inputs(
        snapshots_root=snapshots_root,
        snapshot_id=str(experiment.snapshot_ref.snapshot_id),
        calendar=calendar,
        timeframe_defs=timeframe_defs,
    )
    symbol = experiment.execution_series.symbol
    spec = symbol_specs.get(symbol)
    if spec is None:
        raise MarketDataValueError(
            f"the configuration has no symbol specification for {symbol} (D02 §5.2)"
        )

    compiled = compile_experiment_strategy(experiment, timeframe_defs)
    if inputs.schedules.get(experiment.execution_series) is None:
        raise MarketDataValueError(
            f"the snapshot does not carry the execution series {experiment.execution_series}"
            " (D03 §6.3)"
        )
    conversion_inputs = (
        None
        if experiment.conversion_snapshot_ref is None
        else open_conversion_inputs(
            snapshots_root=snapshots_root,
            conversion_ref=experiment.conversion_snapshot_ref,
            execution=inputs,
            calendar=calendar,
            timeframe_defs=timeframe_defs,
        )
    )

    for opened in (inputs, conversion_inputs):
        if opened is not None:
            require_recorded_files(snapshots_root, opened.snapshot)

    # 遅延シナリオを市場データへ当てる（D07 §18.3、D03 §3.6）。公開フィードと as-of ビューへ
    # 渡す前に、実現した公開時刻（`available_at`）を計算しておく。遅延なし（書式 v1、または
    # 書式 v2 で `delay_scenario` を書かない形）では記録を作らず、通常の公開予定を使う。
    publication_log = _publication_log(inputs, experiment.delay_scenario)

    symbol_spec_ref = symbol_spec_ref_of(spec)
    calendar_ref = calendar_ref_of(calendar)
    timeframe_refs = tuple(
        sorted((definition.ref for definition in timeframe_defs.values()), key=str)
    )
    config = RunConfig(
        run_interval=experiment.run_interval,
        snapshot_ref=experiment.snapshot_ref,
        compiled_ref=compiled.compiled_ref,
        account=experiment.account,
        risk_policy_ref=experiment.policy_ref("risk"),
        execution_policy_ref=experiment.policy_ref("execution"),
        cost_model_ref=experiment.policy_ref("cost"),
        conversion_policy_ref=experiment.policy_ref("conversion"),
        delay_scenario_ref=experiment.policy_ref("delay"),
        execution_series=experiment.execution_series,
        seed=experiment.seed,
        conversion_snapshot_ref=experiment.conversion_snapshot_ref,
        swap_table_ref=experiment.swap_table_ref,
        spread_table_ref=experiment.spread_table_ref,
    )
    config_digest = config_digest_of(
        config,
        symbol_spec_ref=symbol_spec_ref,
        calendar_ref=calendar_ref,
        timeframe_def_refs=timeframe_refs,
    )
    swap_table = _swap_table_of(
        experiment.swap_table_ref, _swap_tables_root(snapshots_root, swap_tables_root)
    )
    spread_table = _spread_table_of(
        experiment.spread_table_ref, default_spread_tables_root(snapshots_root)
    )
    code = code_digest()
    lock = lock_digest(repo_root)
    environment = env_digest()
    commit, dirty = git_state(repo_root)
    return _RunPlan(
        experiment=experiment,
        calendar=calendar,
        inputs=inputs,
        spec=spec,
        compiled=compiled,
        config=config,
        config_digest=config_digest,
        symbol_spec_ref=symbol_spec_ref,
        calendar_ref=calendar_ref,
        timeframe_refs=timeframe_refs,
        code=code,
        lock=lock,
        environment=environment,
        run_id=run_id_of(config_digest, code, lock, environment),
        git_commit=commit,
        git_dirty=dirty,
        publication_log=publication_log,
        repo_root=repo_root,
        conversion_inputs=conversion_inputs,
        swap_table=swap_table,
        spread_table=spread_table,
    )


def open_conversion_inputs(
    *,
    snapshots_root: Path,
    conversion_ref: SnapshotRef,
    execution: SnapshotInputs,
    calendar: TradingCalendar,
    timeframe_defs: Mapping[str, TimeframeDefinition],
) -> ConversionInputs:
    """換算の snapshot を照合してから開く（D06 v1.20 案 §19.2。仮置き C1-4）。

    run の保存先を作る前、足を読む前に、2 つの snapshot の manifest（価格を含まない）を照合する。
    食い違えば `ConversionSnapshotMismatch` で何も書かずに止まる。照合に通れば、執行の snapshot と
    同じく研究履歴の partition だけを読める入力一式にする（封印・隔離の partition は読まない）。
    """
    conversion_id = str(conversion_ref.snapshot_id)
    store = snapshot_store(snapshots_root)
    readable = store.open_readable(conversion_id)
    require_conversion_pairing(
        execution.snapshot.manifest,
        readable.manifest,
        calendar_id=calendar.id,
        calendar_version=calendar.version,
        execution_id=str(execution.snapshot.manifest.snapshot_id()),
        conversion_id=conversion_id,
    )
    opened = _snapshot_inputs(store, readable, calendar, timeframe_defs)
    return ConversionInputs(
        snapshot=opened.snapshot, allowed_partitions=opened.allowed_partitions, store=store
    )


def _conversion_supply(plan: _RunPlan, surfaces: BarSurfaces) -> ConversionSupply | None:
    """run の換算の脚の供給（D06 v1.20 案 §19.3・§19.4）。換算の snapshot が無ければ `None`。"""
    if plan.final is not None:
        return plan.final.conversion
    conversion = plan.conversion_inputs
    if conversion is None:
        return None
    inputs = plan.inputs
    minute = next(
        (ref for ref in plan.timeframe_refs if ref.id == "1m"),
        plan.experiment.execution_series.timeframe,
    )
    return conversion_supply(
        execution=ConversionSource(
            snapshot=inputs.snapshot,
            minutes_of=readable_surface(surfaces.verified, inputs.allowed_partitions).bars_or_empty,
            observation=None if surfaces.mt5 is None else surfaces.mt5.minutes.observation,
        ),
        conversion=ConversionSource(
            snapshot=conversion.snapshot, minutes_of=conversion.minute_closes
        ),
        fallback_timeframe=minute,
    )


def _run_use_case(
    plan: _RunPlan, surfaces: BarSurfaces, artifacts_root: Path, *, replace: bool
) -> RunBacktest:
    """計画と、足から作った読み取りの面から、実行ユースケースを結線する。

    状態を持つ物（戦略ランタイム・記録の受け口・採番）は 1 回の run ごとに作り直す。`surfaces` は
    組の全部の run で同じ物を渡してよい（`BarSurfaces`）。
    """
    experiment = plan.experiment
    inputs = plan.inputs
    final = plan.final
    # MT5 経路の snapshot なら、被覆の報告・表22 を組み立てる（D06 §18.2・§18.9・§18.10）。
    # HistData の経路では何も足さない（D06 §18.1）。
    mt5_parts = (
        None
        if surfaces.mt5 is None
        else build_mt5_run_parts(
            surfaces.mt5,
            compiled=plan.compiled,
            execution_series=experiment.execution_series,
            hierarchy=experiment.execution_policy.resolution_hierarchy.levels,
            schedules=inputs.schedules,
            bars_of=surfaces.bars_of,
            calendar=plan.calendar,
            run_interval=experiment.run_interval,
            repo_root=plan.repo_root,
            approved_list=DEFAULT_APPROVED_LIST if final is None else final.approved_list,
        )
    )
    internal_series = frozenset() if mt5_parts is None else mt5_parts.internal_series
    # 取得不足のある MT5 経路の run は能力検査で止まる（D06 §18.9 の 2）。取得不足の区間へは公開
    # フィードの覆いを広げない（D12-113）ので、フィードは組み立てず空にする（実行しない）。
    feed = (
        PublicationFeed(events=())
        if mt5_parts is not None and mt5_parts.has_shortfall
        else (build_feed if final is None else final.feed)(
            inputs.snapshot,
            inputs.allowed_partitions,
            surfaces.verified,
            inputs.schedules,
            experiment.run_interval,
            execution_series=frozenset({experiment.execution_series}),
            publication_log=plan.publication_log,
            internal_series=internal_series,
            # 受入れ（`data accept-mt5`・`data accept`）が partition を分けたときと同じ境界
            # （D12-113）。
            access_boundaries=INITIAL_ACCESS_BOUNDARIES,
        )
    )
    # 公開された足は、フィードと同じ切り出しの中にある（全部の足の索引を run ごとに作らない）。
    published = publication_rows(
        feed,
        {
            bar.key: bar
            for series, bars in surfaces.bars_of.items()
            if series not in internal_series
            for bar in bars_in_reach(
                bars, inputs.schedules[series], experiment.run_interval, plan.publication_log
            )
        },
        inputs.schedules,
        experiment.run_interval,
    )
    allocator = IdAllocator(plan.run_id)
    output_sink = TraceOutputSink()
    context = EngineContext(experiment.account)
    # 戦略ランタイムへは as-of ビューをそのまま渡す（D05 §6.3 v1.4、D03 §6.2 v1.5）。
    # 履歴窓は受け口が構造だけを要求するので、合成が層をまたいで言い換える必要はない。
    runtime = StrategyEvaluator(
        compiled=plan.compiled,
        registry=INITIAL_CATALOG,
        market_data=surfaces.market_data,
        context=context,
        sink=output_sink,
        allocator=allocator,
    )
    return RunBacktest(
        runtime=runtime,
        context=context,
        output_sink=output_sink,
        allocator=allocator,
        feed=feed,
        execution_series=surfaces.execution_view,
        calendar=plan.calendar,
        risk_policy=experiment.risk_policy,
        execution_policy=experiment.execution_policy,
        cost_model=experiment.cost_model,
        conversion_policy=experiment.conversion_policy,
        symbol_spec=plan.spec,
        symbol_spec_ref=plan.symbol_spec_ref,
        calendar_ref=plan.calendar_ref,
        integrity=inputs.snapshot.report if final is None else final.integrity,
        trace_sink=FileSystemTraceSink(root=artifacts_root, run_id=plan.run_id, replace=replace),
        result_writer=FileSystemResultWriter(root=artifacts_root),
        code_digest=plan.code,
        lock_digest=plan.lock,
        env_digest=plan.environment,
        git_commit=plan.git_commit,
        git_dirty=plan.git_dirty,
        intrabar_series=surfaces.intrabar,
        timeframe_refs=plan.timeframe_refs,
        minutes=None if surfaces.mt5 is None else surfaces.mt5.minutes,
        mt5_capability=None if mt5_parts is None else mt5_parts.capability,
        publication_rows=published,
        history_resets=() if mt5_parts is None else mt5_parts.history_resets,
        conversion=_conversion_supply(plan, surfaces),
        swap_table=plan.swap_table if final is None else final.swap_table,
        spread_table=plan.spread_table if final is None else final.spread_table,
        volume_bars=volume_bars_of(surfaces.bars_of, inputs.schedules),
        sources=inputs.snapshot.manifest.sources if final is None else final.sources,
    )


def _single_run(plan: _RunPlan, artifacts_root: Path, *, replace: bool) -> BacktestResult:
    """1 本だけの run（単一の実験と `run` コマンド）。読み取りの面も、この 1 本のために作る。"""
    use_case = _run_use_case(plan, _research_surfaces(plan), artifacts_root, replace=replace)
    return use_case.run(plan.config, plan.compiled)


def execute_run(
    *,
    experiment: ExperimentConfig,
    calendar: TradingCalendar,
    timeframe_defs: Mapping[str, TimeframeDefinition],
    symbol_specs: Mapping[Symbol, SymbolSpec],
    snapshots_root: Path,
    artifacts_root: Path,
    repo_root: Path,
    replace: bool = False,
    swap_tables_root: Path | None = None,
) -> RunOutcome:
    """実験設定から1回の run を実行し、判断履歴・manifest・結果を保存する（D06 §4.2）。

    **業務ロジックは持たない**（D01 §7）。ここにあるのは「どの実装をどの設定で結線するか」
    だけで、実行の意味論は `backtest.application.run_backtest` が決める。

    識別の4群（コード・依存 lock・環境のダイジェストと git の状態）は**この層が計算する**
    （D06 §9.3）。実行環境の事実であって設定ではないためである。

    `swap_tables_root` はスワップの値の版の保存先（省くと `--snapshots` の親の下の
    `swap_tables`。D34 §5.3）。
    """
    plan = _plan_run(
        experiment=experiment,
        calendar=calendar,
        timeframe_defs=timeframe_defs,
        symbol_specs=symbol_specs,
        snapshots_root=snapshots_root,
        repo_root=repo_root,
        swap_tables_root=swap_tables_root,
    )
    if not replace:
        # 保存先が既にあれば、run を始める前に何も書かずに失敗する（D06 §10.6、R4）。
        # 書き出しの直前にもう一度、作ること自体で確かめる（`reserve_run_directory`）。
        require_run_directory_absent(artifacts_root, plan.run_id)
    result = _single_run(plan, artifacts_root, replace=replace)
    return RunOutcome(
        result=result,
        run_id=plan.run_id,
        directory=run_directory(artifacts_root, plan.run_id),
    )


@dataclass(frozen=True, slots=True)
class EvaluationOutcome:
    """1回の評価の成果（CLI が表示に使う）。"""

    report: EvaluationReport
    directory: Path


def evaluate_saved_run(
    *,
    run_id: RunId,
    artifacts_root: Path,
    calendar: TradingCalendar,
    metric_set_version: int = METRIC_SET_VERSION,
) -> EvaluationOutcome | ResultReadFailure:
    """保存済みの run を評価し、5表と評価 manifest を保存する（D07 §4・§8）。

    評価時のコードのダイジェストは**この層が算出して渡す**（D07 §9.2、Q5 決定）。
    パッケージのソース内容を読むのは入出力であり、`application` は入出力を持たない。

    保存済みの結果 DTO が読めなければ評価を始めず、`ResultReadFailure` を返す（D07 §4.1 の
    `read_result` の段落 (a)。コマンドは読込の誤りとして終了コード 2 で終わる）。

    取引カレンダーは呼び出し側が読み込んで渡す（D07 §4.1 v2.0 のカレンダーの渡し方 (a)）。
    run manifest は `calendar_ref`（識別と版）だけを持ち本文を持たないためである。一致しない
    カレンダーは整合検査 C10 で不合格になり、評価は `FAILED` になる。
    """
    repository = FileSystemResultRepository(root=artifacts_root)
    result = repository.read_result(run_id)
    if isinstance(result, ResultReadFailure):
        # 結果 DTO は評価の入力1そのものなので、読めなければ評価を始めない（D07 §4.1 (a)）。
        return result
    use_case = EvaluateRun(evaluation_code_digest=code_digest())
    report = use_case.evaluate(
        result, repository.read_manifest(run_id), repository, metric_set_version, calendar
    )
    repository.write_evaluation(report, report.rows)
    return EvaluationOutcome(
        report=report,
        directory=evaluation_directory(artifacts_root, run_id, report.manifest.run_evaluation_id),
    )


# --- 実験の経路（D07 §19〜§21）-------------------------------------------------


@dataclass(frozen=True, slots=True)
class _SnapshotManifestCatalog:
    """`SnapshotCatalog`（`evaluation.application.ports`）を snapshot の manifest で満たす。

    アクセス分類は snapshot の manifest が partition ごとに記録している（D03 §3.8）。記録に
    無い partition は許可集合に入りえないので、構造エラーにする。
    """

    manifest: SnapshotManifest

    def access_classes(
        self, snapshot: SnapshotRef, partitions: frozenset[PartitionId]
    ) -> Mapping[PartitionId, AccessClass]:
        recorded = {record.partition_id for record in self.manifest.partitions}
        missing = sorted(str(partition) for partition in partitions if partition not in recorded)
        if missing:
            raise MarketDataValueError(
                f"the snapshot {snapshot.snapshot_id} does not record the partitions {missing}"
                " (D03 §3.8)"
            )
        return {partition: partition.access_class for partition in partitions}


@dataclass(slots=True)
class _PlannedRunner:
    """`BacktestRunner`（`evaluation.application.ports`）を満たす。

    置換の指示を持たない（常に「存在すれば失敗」で書く。D07 §19.6 の手順4）。実行条件は
    計画と同じものでなければならない（記録票に固定した `ConfigDigest` の run だけを行う）。
    """

    plan: _RunPlan
    artifacts_root: Path

    def run(self, config: RunConfig, compiled: CompiledStrategy) -> BacktestResult:
        if config != self.plan.config or compiled.compiled_ref != self.plan.compiled.compiled_ref:
            raise KernelValueError(
                "the runner only runs the configuration it was planned for (D07 §19.4)"
            )
        return _single_run(self.plan, self.artifacts_root, replace=False)


def complexity_profiles(
    compiled: CompiledStrategy, registry: ComponentRegistry
) -> tuple[tuple[InstanceProfile, ...], tuple[str, ...], tuple[str, ...]]:
    """複雑性の計測の材料（使用箇所ごとの `InstanceProfile`）を作る（D07 §20.4）。

    評価は部品カタログを参照できない（D01 §3.2 の契約 F8）ので、合成が組み立てて渡す。
    部品の登録が見つからない使用箇所は出力のデータ型を知り得ないので、計測できなかった
    使用箇所と原因として返す（判断を出す使用箇所の数を 0 で埋めない。D07 §20.3）。
    """
    profiles: list[InstanceProfile] = []
    unmeasured: list[str] = []
    causes: list[str] = []
    for component in compiled.components:
        contract = component.contract_ref
        registration = registry.get(ContractKey(contract.component_id, contract.version))
        if registration is None:
            unmeasured.append(component.instance_id)
            causes.append(
                f"{component.instance_id}: the registry has no {contract.component_id}"
                f"@v{contract.version}, so its output data types are unknown"
            )
            output_types: tuple[str, ...] = ()
        else:
            output_types = tuple(
                sorted({spec.data_type.type_id for spec in registration.contract.outputs.values()})
            )
        profiles.append(
            InstanceProfile(
                instance_id=component.instance_id,
                component_id=contract.component_id,
                parameter_count=len(component.parameters),
                output_data_types=output_types,
            )
        )
    return tuple(profiles), tuple(unmeasured), tuple(causes)


def _resolved_files(loaded: ExperimentV2, symbols: Sequence[Symbol]) -> tuple[ResolvedFile, ...]:
    """記録票の `resolved_files`（D07 §19.2）。

    銘柄仕様は、run が仕様を読む銘柄（実行する銘柄）のものだけを入れる。決済通貨が口座通貨と違う
    run の換算は USDJPY の 1 分足の終値だけを使い、USDJPY の仕様を読まないので、換算の経路だけに
    現れる銘柄の仕様は入れない（D07 §19.2 の 2026-12-31 の注記）。
    """
    files = [ResolvedFile.of(role, loaded.texts[role]) for role in TEXT_ROLES]
    for symbol in symbols:
        text = loaded.symbol_texts.get(symbol)
        if text is None:
            raise ConfigError(f"銘柄 {symbol} の仕様の本文が読まれていない（D07 §19.2）")
        files.append(ResolvedFile.of(f"symbol:{symbol}", text))
    return tuple(files)


@dataclass(frozen=True, slots=True)
class ExperimentRunOutcome:
    """`experiment run` の成果（CLI が表示と終了コードに使う）。

    `report` は書いたレポート（`report.md`）の保存先。結末記録を書かずに拒否した場合
    （`ExperimentRefusal`）は何も書かないので `None`（D07 §19.4）。探索の実験は単数の予測
    `RunId` を持たない（`expected_run_id` は `None`。D09 §10.6）。

    `report_error` は、探索の実験で結末記録と台帳の行を書き終えた後にレポートを作れなかった原因
    （登録簿が読めない・入力が読めない・書き込みに失敗したなど。D09 §11.4。§17.7.5 の8）。
    CLI は成果を表示した後に原因を出し、終了コード 1 で終える（結末記録と台帳の行は取り消さず、
    レポートは `experiment report` で作り直す）。
    """

    manifest: ExperimentManifest
    result: ExperimentOutcome | ExperimentRefusal
    directory: Path
    expected_run_id: RunId | None
    report: Path | None = None
    report_error: str | None = None


def build_experiment_manifest(
    loaded: ExperimentV2,
    plan: _RunPlan,
    registry: ComponentRegistry,
) -> ExperimentManifest:
    """記録票を組み立てる（D07 §19.2）。事前検査 P1・P2・P6 はここで行って記録票に入れる。"""
    experiment = loaded.experiment
    try:
        require_experiment_name(experiment.experiment_id)
    except KernelValueError as exc:
        raise ConfigError(f"実験設定の `id` を保存先の名前に使えない: {exc}") from exc
    catalog = _SnapshotManifestCatalog(plan.inputs.snapshot.manifest)
    access = catalog.access_classes(experiment.snapshot_ref, plan.inputs.allowed_partitions)
    allowed = {str(partition): access_class for partition, access_class in access.items()}
    conversion_allowed = (
        None
        if plan.conversion_inputs is None or experiment.conversion_snapshot_ref is None
        else _allowed_of(plan.conversion_inputs, experiment.conversion_snapshot_ref)
    )
    profiles, unmeasured, causes = complexity_profiles(plan.compiled, registry)
    measures = measure_complexity(profiles, unmeasured_outputs=unmeasured)
    limits = loaded.policy.limits
    pre_run_checks = (
        check_hypothesis(loaded.hypothesis),
        # 換算の snapshot の許可 partition も研究履歴だけであることを確かめる（D06 §19.2）。
        check_research_history_only({**allowed, **(conversion_allowed or {})}),
        check_complexity(measures, limits, unmeasured_causes=causes),
    )
    policy = loaded.policy
    draft = ExperimentManifest(
        experiment_id=ExperimentId(digest("draft")),
        experiment_name=experiment.experiment_id,
        experiment_version=experiment.version,
        schema_version=EXPERIMENT_SCHEMA_VERSION,
        hypothesis=loaded.hypothesis,
        research_policy_ref=PolicyRef(
            policy_kind="research",
            policy_id=policy.policy_id,
            version=policy.version,
            digest=policy.digest,
        ),
        metric_set_version=loaded.metric_set_version,
        search_plan=loaded.search_plan,
        split=loaded.split,
        resolved_files=_resolved_files(loaded, (experiment.execution_series.symbol,)),
        strategy_ref=plan.compiled.strategy_ref,
        compiled_ref=plan.compiled.compiled_ref,
        expected_config_digest=plan.config_digest,
        snapshot_id=experiment.snapshot_ref.snapshot_id,
        allowed_partitions=allowed,
        complexity=measures,
        complexity_limits=limits,
        pre_run_checks=pre_run_checks,
        code_digest=plan.code,
        lock_digest=plan.lock,
        env_digest=plan.environment,
        git_commit=plan.git_commit,
        git_dirty=plan.git_dirty,
        conversion_snapshot_id=None
        if experiment.conversion_snapshot_ref is None
        else experiment.conversion_snapshot_ref.snapshot_id,
        conversion_allowed_partitions=conversion_allowed,
    )
    return replace(draft, experiment_id=experiment_id_of(draft, loaded.values))


def _allowed_of(
    inputs: SnapshotInputs | ConversionInputs, ref: SnapshotRef
) -> dict[str, AccessClass]:
    """snapshot の許可 partition の文字列からアクセス分類への対応（記録票の項目）。"""
    catalog = _SnapshotManifestCatalog(inputs.snapshot.manifest)
    access = catalog.access_classes(ref, inputs.allowed_partitions)
    return {str(partition): access_class for partition, access_class in access.items()}


def run_experiment(
    *,
    loaded: ExperimentV2,
    snapshots_root: Path,
    artifacts_root: Path,
    repo_root: Path,
    variant_mode: VariantMode = VariantMode.SERIAL,
    notify: Callable[[str], None] | None = None,
    swap_tables_root: Path | None = None,
    baseline_root: Path | None = None,
) -> ExperimentRunOutcome:
    """書式 v2 の実験設定から1つの実験を進める（D07 §19.4、`experiment run`）。

    記録票を組み立て（事前検査を含む）、`RunExperiment` に渡す。記録票の保存・run・評価・
    事後検査の順序と拒否の判断は `RunExperiment` が持つ（ここは結線だけ）。

    `swap_tables_root` はスワップの値の版の保存先（省くと `--snapshots` の親の下の
    `swap_tables`。D34 §5.3）。

    探索の実験（`search_plan` / `split` が `NONE` でない）は `run_search_experiment` へ渡す
    （D09 §4.1・§10.7）。`variant_mode` は探索の実験の組の実行方法（D26-2 (a)）で、単一実行の
    実験には意味を持たない（組が無い）。`baseline_root` も探索の実験だけが使う（基準との比べで
    基準の実験を探すルートディレクトリ。D45 第18節）。
    """
    if loaded.search is not None:
        return run_search_experiment(
            loaded=loaded,
            snapshots_root=snapshots_root,
            artifacts_root=artifacts_root,
            repo_root=repo_root,
            variant_mode=variant_mode,
            notify=notify,
            swap_tables_root=swap_tables_root,
            baseline_root=baseline_root,
        )
    environment = loaded.environment
    plan = _plan_run(
        experiment=loaded.experiment,
        calendar=environment.calendar,
        timeframe_defs=environment.timeframe_defs,
        symbol_specs=environment.symbol_specs,
        snapshots_root=snapshots_root,
        repo_root=repo_root,
        swap_tables_root=swap_tables_root,
    )
    manifest = build_experiment_manifest(loaded, plan, INITIAL_CATALOG)
    store = FileSystemExperimentStore(
        root=artifacts_root,
        experiment_name=manifest.experiment_name,
        experiment_version=manifest.experiment_version,
        identity_of=recompute_experiment_id,
    )
    use_case = RunExperiment(
        store=store,
        runner=_PlannedRunner(plan=plan, artifacts_root=artifacts_root),
        repository=FileSystemResultRepository(root=artifacts_root),
        evaluator=EvaluateRun(evaluation_code_digest=plan.code),
    )
    prepared = PreparedExperiment(
        manifest=manifest,
        run_config=plan.config,
        compiled=plan.compiled,
        calendar=plan.calendar,
        expected_run_id=plan.run_id,
        code_digest=plan.code,
        lock_digest=plan.lock,
        env_digest=plan.environment,
        git_commit=plan.git_commit,
        git_dirty=plan.git_dirty,
    )
    result = use_case.execute(prepared)
    report: Path | None = None
    if isinstance(result, ExperimentOutcome):
        # **`experiment run` の最後にレポートを作る**（D07 §22.1）。保存済みの成果物だけから
        # 作るので、結末記録を書いた後に呼ぶ。拒否（結末記録を書かない経路）では何も書かない
        # （D07 §19.4 の「検査済み」「保存を試みる」行）。
        write_report(store.directory, artifacts_root)
        report = store.directory / REPORT_FILE
    return ExperimentRunOutcome(
        manifest=manifest,
        result=result,
        directory=store.directory,
        expected_run_id=plan.run_id,
        report=report,
    )


# --- 探索の実験の準備（D09 §5・§6.2・§10.2・§10.7。実装 PR 2）----------------------------


def trial_strategy(
    strategy: StrategyDefinition, assignment: ParameterAssignment
) -> StrategyDefinition:
    """割当の値で戦略ファイルのパラメータを置き換えた戦略宣言（D09 §5.1）。

    軸に挙げたパラメータだけを試行の値で置き換え、軸に無いパラメータは戦略ファイルの値のまま
    （書かれていなければ契約の既定値のまま）にする。置き換えた宣言をコンパイルすると、割当を
    含む解決済み設定の識別 `CompiledStrategyRef` が得られる（D02 §9.2、D05 §5.5）。
    """
    overrides: dict[str, dict[str, ParameterValue]] = {}
    for instance_id, parameter, value in assignment.values:
        overrides.setdefault(instance_id, {})[parameter] = value
    known = {instance.instance_id for instance in strategy.components}
    unknown = sorted(set(overrides) - known)
    if unknown:
        raise KernelValueError(f"the assignment names instances {unknown} absent from the strategy")
    return replace(
        strategy,
        components=tuple(
            replace(instance, parameters={**instance.parameters, **overrides[instance.instance_id]})
            if instance.instance_id in overrides
            else instance
            for instance in strategy.components
        ),
    )


def _unit_run_config(
    experiment: RunBody, compiled: CompiledStrategy, interval: Interval
) -> RunConfig:
    """単位の `RunConfig`（D09 §6.2）。同じ組の単位どうしで違うのは `compiled_ref` と区間だけ。

    `interval` は単位の実行区間（fold の選定区間か検証区間）で、評価範囲ではない。`experiment` は
    組の実行の本体（snapshot が組で違う。2026-10-21 改訂）。run の終わり方は `MARK_TO_MARKET`
    （独立口座の run。D06 §3 の改訂）。

    スワップを計上する実験は、実行の本体の値の版の参照を入れる（両組・全単位・経路の区間・最終
    検証の run の設定がここを通る。D34 §5.2、仮置き 8【決定】）。最終検証は、この参照を持つ候補で
    だけ後継の値の版の検査（D29 §3.9.7、仮置き 160）に進む（D34 §9.2。人間の答えの記録の第97節）。
    """
    return RunConfig(
        run_interval=interval,
        snapshot_ref=experiment.snapshot_ref,
        compiled_ref=compiled.compiled_ref,
        account=experiment.account,
        risk_policy_ref=experiment.policy_ref("risk"),
        execution_policy_ref=experiment.policy_ref("execution"),
        cost_model_ref=experiment.policy_ref("cost"),
        conversion_policy_ref=experiment.policy_ref("conversion"),
        delay_scenario_ref=experiment.policy_ref("delay"),
        execution_series=experiment.execution_series,
        seed=experiment.seed,
        run_end=RunEndMode.MARK_TO_MARKET,
        conversion_snapshot_ref=experiment.conversion_snapshot_ref,
        swap_table_ref=experiment.swap_table_ref,
        spread_table_ref=experiment.spread_table_ref,
    )


def _distinct(items: Sequence[str]) -> tuple[str, ...]:
    """順序を保って重複を除く（試行ごとに同じ原因が出る計測不能の原因をまとめる）。"""
    return tuple(dict.fromkeys(items))


def _research_policy_ref(loaded: ExperimentV2) -> PolicyRef:
    """実験設定が指す研究ポリシーの版の参照。"""
    policy = loaded.policy
    return PolicyRef(
        policy_kind="research",
        policy_id=policy.policy_id,
        version=policy.version,
        digest=policy.digest,
    )


def build_search_manifest(
    loaded: ExperimentV2,
    inputs: Paired[SnapshotInputs],
    trials: Sequence[PreparedTrial],
    measures: Sequence[ComplexityMeasures],
    unmeasured_causes: Sequence[str],
    environment: tuple[CodeDigest, LockDigest, EnvDigest, str, bool],
    conversion_inputs: Paired[ConversionInputs] | None = None,
) -> ExperimentManifest:
    """探索の実験の記録票を組み立てる（D09 §10.2）。事前検査 P1・P2・P6・P7 もここで行う。

    - P2 は両組の全単位の許可集合の和（2026-10-21 改訂: 組ごとに snapshot が違う）。
    - P6 はコンパイルが通った全試行の計測値の最大（`search_complexity`）。1件も通らなければ
      計測できなかった（`UNREADABLE`）。
    - P7 は列挙した試行の数（コンパイル拒否の試行を含む）と研究ポリシーの試行数の上限。

    記録票の `snapshot_id` と `allowed_partitions` は組の写像（改訂 PR の仮置き 38 (a)）。
    """
    search = loaded.search
    if search is None:
        raise KernelValueError("build_search_manifest requires a search experiment")
    experiment = loaded.body
    try:
        require_experiment_name(experiment.experiment_id)
    except KernelValueError as exc:
        raise ConfigError(f"実験設定の `id` を保存先の名前に使えない: {exc}") from exc
    policy = loaded.policy
    if policy.trial_limit is None:  # pragma: no cover - 版 3 以上は試行数の上限を持つ
        raise ConfigError("探索の実験は試行数の上限を持つ研究ポリシーの版しか指せない（D09 §10.9）")

    def allowed_of(variant: Variant) -> dict[str, AccessClass]:
        catalog = _SnapshotManifestCatalog(inputs.of(variant).snapshot.manifest)
        access = catalog.access_classes(
            search.snapshots.of(variant), inputs.of(variant).allowed_partitions
        )
        return {str(partition): access_class for partition, access_class in access.items()}

    allowed = Paired.build(allowed_of)
    union = {**allowed.standard, **allowed.candidate}
    conversion_refs = search.conversion_snapshots
    conversion_allowed: Paired[dict[str, AccessClass]] | None = None
    if conversion_refs is not None and conversion_inputs is not None:
        conversion_allowed = Paired.build(
            lambda variant: _allowed_of(conversion_inputs.of(variant), conversion_refs.of(variant))
        )
        # 換算の snapshot の許可 partition も研究履歴だけであることを確かめる（D06 §19.2）。
        union = {**union, **conversion_allowed.standard, **conversion_allowed.candidate}
    complexity = search_complexity(measures)
    causes = list(unmeasured_causes)
    if not measures:
        causes.append("no trial compiled, so there is nothing to measure (D09 §10.2)")
    pre_run_checks = (
        check_hypothesis(loaded.hypothesis),
        check_research_history_only(union),
        check_complexity(complexity, policy.limits, unmeasured_causes=_distinct(causes)),
        check_trial_count(len(trials), policy.trial_limit),
    )
    code, lock, env, commit, dirty = environment
    draft = ExperimentManifest(
        experiment_id=ExperimentId(digest("draft")),
        experiment_name=experiment.experiment_id,
        experiment_version=experiment.version,
        schema_version=EXPERIMENT_SCHEMA_VERSION,
        hypothesis=loaded.hypothesis,
        research_policy_ref=_research_policy_ref(loaded),
        metric_set_version=loaded.metric_set_version,
        search_plan=search.plan,
        split=search.split,
        resolved_files=_resolved_files(loaded, (experiment.execution_series.symbol,)),
        strategy_ref=strategy_ref_for(experiment.strategy),
        compiled_ref=None,
        expected_config_digest=None,
        snapshot_id=search.snapshots.map(lambda _, ref: ref.snapshot_id),
        allowed_partitions=allowed,
        complexity=complexity,
        complexity_limits=policy.limits,
        pre_run_checks=pre_run_checks,
        code_digest=code,
        lock_digest=lock,
        env_digest=env,
        git_commit=commit,
        git_dirty=dirty,
        evaluation_standard=search.standard,
        final_holdout=search.final_holdout,
        trials=tuple(trial.plan for trial in trials),
        conversion_snapshot_id=None
        if conversion_refs is None
        else conversion_refs.map(lambda _, ref: ref.snapshot_id),
        conversion_allowed_partitions=conversion_allowed,
    )
    return replace(draft, experiment_id=experiment_id_of(draft, loaded.values))


def _prepare_trial(
    *,
    index: int,
    assignment: ParameterAssignment,
    search: SearchSetting,
    loaded: ExperimentV2,
    timeframes: Mapping[TimeframeRef, TimeframeDefinition],
    registry: ComponentRegistry,
    refs: tuple[SymbolSpecRef, str, tuple[TimeframeRef, ...]],
    environment: tuple[CodeDigest, LockDigest, EnvDigest],
) -> PreparedTrial:
    """試行1つをコンパイルし、両組の全単位の `RunConfig`・予測 `ConfigDigest`・予測 `RunId` を作る。

    コンパイルが拒否した割当は試行の失敗（`FAILED`）として拒否の区分を残し、run を作らない
    （D09 §5.2・§10.2）。設定の誤りとして止めない（探索空間の中の「実行できない点」）。
    """
    definition = trial_strategy(loaded.body.strategy, assignment)
    outcome = compile_strategy(definition, registry, timeframes)
    if isinstance(outcome, CompileFailed):
        plan = TrialPlan(
            trial_index=index,
            assignment=assignment,
            compiled_ref=None,
            compile_rejections=compile_rejections_of(outcome.errors),
            expected_config_digests=(),
        )
        return PreparedTrial(plan=plan, compiled=None, run_configs=(), expected_run_ids=())
    if not isinstance(outcome, CompileSucceeded):  # pragma: no cover - 区分は2つだけ
        raise KernelValueError("compile_strategy returned an unexpected value")
    compiled = outcome.compiled
    symbol_spec_ref, calendar_ref, timeframe_refs = refs
    code, lock, env = environment
    folds = search.split.folds
    configs: list[tuple[TrialUnitKey, RunConfig]] = []
    digests: list[tuple[TrialUnitKey, ConfigDigest]] = []
    run_ids: list[tuple[TrialUnitKey, RunId]] = []
    for unit in trial_units(len(folds), index):
        fold = folds[unit.fold_index]
        interval = fold.train if unit.phase is TrialPhase.TRAIN else fold.validation
        config = _unit_run_config(loaded.body_of(unit.variant), compiled, interval)
        config_digest = config_digest_of(
            config,
            symbol_spec_ref=symbol_spec_ref,
            calendar_ref=calendar_ref,
            timeframe_def_refs=timeframe_refs,
        )
        configs.append((unit, config))
        digests.append((unit, config_digest))
        run_ids.append((unit, run_id_of(config_digest, code, lock, env)))
    plan = TrialPlan(
        trial_index=index,
        assignment=assignment,
        compiled_ref=compiled.compiled_ref,
        compile_rejections=(),
        expected_config_digests=tuple(digests),
    )
    return PreparedTrial(
        plan=plan, compiled=compiled, run_configs=tuple(configs), expected_run_ids=tuple(run_ids)
    )


class _PerVariant[ValueT](Protocol):
    """組ごとの値を組で引く口（両組の `Paired` か、並列の子の組 1 つの `_OneVariant`）。"""

    def of(self, variant: Variant) -> ValueT:
        """組の値。"""
        ...


@dataclass(frozen=True, slots=True)
class _OneVariant[ValueT]:
    """組 1 つだけの値（並列の子が自分の組の読み取り面だけを持つ。D26 §3.2 の 2）。

    ほかの組を引けば構造エラー（子は自分の組の単位しか実行しない）。
    """

    variant: Variant
    value: ValueT

    def of(self, variant: Variant) -> ValueT:
        """組の値（自分の組だけ）。"""
        if variant is not self.variant:
            raise KernelValueError(
                f"this process holds the {self.variant.value} variant only, not {variant.value}"
                " (D26 §3.2)"
            )
        return self.value


@dataclass(frozen=True, slots=True)
class _SearchParts:
    """探索の実験の準備の結果と、単位の run の結線に使う材料（snapshot は組ごとに1回だけ開く）。"""

    prepared: PreparedSearch
    inputs: _PerVariant[SnapshotInputs]
    spec: SymbolSpec
    refs: tuple[SymbolSpecRef, str, tuple[TimeframeRef, ...]]
    #: リポジトリの基点（単位の run が承認済みの時刻の規則の表の一覧を読む。D06 §18.9 の 3）。
    repo_root: Path
    #: 組ごとの換算の snapshot の入力一式（決済通貨が口座通貨と違う実験だけ。D06 §19.2）。
    conversion_inputs: _PerVariant[ConversionInputs] | None = None


def prepare_search(
    *,
    loaded: ExperimentV2,
    snapshots_root: Path,
    repo_root: Path,
    registry: ComponentRegistry = INITIAL_CATALOG,
) -> PreparedSearch:
    """探索の実験の1回分の入力を組み立てる（D09 §4.1 の手順1・2、§10.2・§10.7）。

    両組の snapshot を開いて足のファイルの中身を照合し（足は作らない。`require_recorded_files`）、
    試行を列挙し（`enumerate_assignments`）、試行ごとにコンパイルし、
    コンパイルが通った試行は両組の全 fold の選定区間と検証区間の単位の `RunConfig`・予測
    `ConfigDigest`・予測 `RunId` を作る。記録票（事前検査 P1・P2・P6・P7 を含む）を組み立てて
    `PreparedSearch` に束ねる。**run はしない**。`registry` はコンパイルと複雑性の計測の両方に
    使う部品の登録（読込に使ったものと同じものを渡す）。
    """
    return _prepare_search(
        loaded=loaded, snapshots_root=snapshots_root, repo_root=repo_root, registry=registry
    ).prepared


def _open_variant_inputs(
    loaded: ExperimentV2, snapshots_root: Path, variant: Variant
) -> SnapshotInputs:
    """組の snapshot を開く（研究履歴の partition だけを読める入力一式。D03 §6.3）。"""
    search = loaded.search
    if search is None:  # pragma: no cover - 呼び出し側が探索の実験だけを渡す
        raise ConfigError("組の snapshot は探索の実験だけが持つ")
    experiment = loaded.body
    environment = loaded.environment
    opened = open_snapshot_inputs(
        snapshots_root=snapshots_root,
        snapshot_id=str(search.snapshots.of(variant).snapshot_id),
        calendar=environment.calendar,
        timeframe_defs=environment.timeframe_defs,
    )
    if opened.schedules.get(experiment.execution_series) is None:
        raise MarketDataValueError(
            f"the {variant.value} snapshot does not carry the execution series"
            f" {experiment.execution_series} (D03 §6.3)"
        )
    return opened


def _open_variant_conversion(
    loaded: ExperimentV2, snapshots_root: Path, variant: Variant, execution: SnapshotInputs
) -> ConversionInputs:
    """組の換算の snapshot を開く（決済通貨が口座通貨と違う実験だけ。D06 §19.2）。"""
    search = loaded.search
    if search is None or search.conversion_snapshots is None:  # pragma: no cover
        raise ConfigError("組の換算の snapshot は換算を持つ探索の実験だけが持つ")
    environment = loaded.environment
    return open_conversion_inputs(
        snapshots_root=snapshots_root,
        conversion_ref=search.conversion_snapshots.of(variant),
        execution=execution,
        calendar=environment.calendar,
        timeframe_defs=environment.timeframe_defs,
    )


def _search_refs(
    loaded: ExperimentV2,
) -> tuple[SymbolSpec, tuple[SymbolSpecRef, str, tuple[TimeframeRef, ...]]]:
    """執行の銘柄仕様と、run の設定のダイジェストの材料の参照（銘柄仕様・カレンダー・時間足）。"""
    environment = loaded.environment
    symbol = loaded.body.execution_series.symbol
    spec = environment.symbol_specs.get(symbol)
    if spec is None:
        raise MarketDataValueError(
            f"the configuration has no symbol specification for {symbol} (D02 §5.2)"
        )
    refs = (
        symbol_spec_ref_of(spec),
        calendar_ref_of(environment.calendar),
        tuple(sorted((d.ref for d in environment.timeframe_defs.values()), key=str)),
    )
    return spec, refs


def _prepare_search(
    *,
    loaded: ExperimentV2,
    snapshots_root: Path,
    repo_root: Path,
    registry: ComponentRegistry,
) -> _SearchParts:
    search = loaded.search
    if search is None:
        raise ConfigError("prepare_search は探索の実験（search_plan が NONE でない）だけを受ける")
    environment = loaded.environment
    inputs = Paired.build(lambda variant: _open_variant_inputs(loaded, snapshots_root, variant))
    conversion_inputs = (
        None
        if search.conversion_snapshots is None
        else Paired.build(
            lambda variant: _open_variant_conversion(
                loaded, snapshots_root, variant, inputs.of(variant)
            )
        )
    )
    for opened in (inputs, conversion_inputs):
        if opened is not None:
            for _, item in opened.items():
                require_recorded_files(snapshots_root, item.snapshot)
    spec, refs = _search_refs(loaded)
    code = code_digest()
    lock = lock_digest(repo_root)
    env = env_digest()
    commit, dirty = git_state(repo_root)
    timeframes = {definition.ref: definition for definition in environment.timeframe_defs.values()}
    trials: list[PreparedTrial] = []
    measures: list[ComplexityMeasures] = []
    causes: list[str] = []
    for index, assignment in enumerate(enumerate_assignments(search.plan)):
        trial = _prepare_trial(
            index=index,
            assignment=assignment,
            search=search,
            loaded=loaded,
            timeframes=timeframes,
            registry=registry,
            refs=refs,
            environment=(code, lock, env),
        )
        trials.append(trial)
        if trial.compiled is not None:
            profiles, unmeasured, trial_causes = complexity_profiles(trial.compiled, registry)
            measures.append(measure_complexity(profiles, unmeasured_outputs=unmeasured))
            causes.extend(trial_causes)
    manifest = build_search_manifest(
        loaded,
        inputs,
        trials,
        measures,
        causes,
        (code, lock, env, commit, dirty),
        conversion_inputs=conversion_inputs,
    )
    prepared = PreparedSearch(
        manifest=manifest,
        trials=tuple(trials),
        calendar=environment.calendar,
        code_digest=code,
        lock_digest=lock,
        env_digest=env,
        git_commit=commit,
        git_dirty=dirty,
        favored_regimes=search.favored_regimes,
    )
    return _SearchParts(
        prepared=prepared,
        inputs=inputs,
        spec=spec,
        refs=refs,
        repo_root=repo_root,
        conversion_inputs=conversion_inputs,
    )


def comparison_basis(
    prepared: PreparedSearch,
    refs: tuple[SymbolSpecRef, str, tuple[TimeframeRef, ...]],
    inputs: _PerVariant[SnapshotInputs],
) -> Paired[ComparisonBasis] | None:
    """組ごとの比較の前提を組み立てる（D09 §3・§10.10 の 2026-10-21 改訂。仮置き 27）。

    各組の値は、その組の独立口座の単位の `RunConfig`（run manifest の「入力」と「ポリシー」の群の
    材料。D06 §9.3）から `compiled_ref` と `run_interval` を除いた全項目に、変換の組・時刻の規則の
    表の参照・run の終わり方（`MARK_TO_MARKET`）、銘柄仕様・カレンダー・時間足定義の参照、記録票の
    研究ポリシーの版参照・指標集合の版・戦略ファイルの戦略の識別、**この実行**の環境の
    ダイジェストを足す（実装 PR の仮置き 61）。経路の区間の run は使わない。コンパイルが通った
    試行が無ければ `None`（その実験は事前検査 P6 で止まり、台帳に書かない）。
    """
    manifest = prepared.manifest

    def table_ref_of(variant: Variant) -> TimeRuleTableRef | None:
        observation = Mt5Observation.from_snapshot(inputs.of(variant).snapshot)
        return None if observation is None else observation.table_ref

    return _basis_of_trials(
        prepared.trials,
        refs=refs,
        research_policy_ref=manifest.research_policy_ref,
        metric_set_version=manifest.metric_set_version,
        strategy_ref=manifest.strategy_ref,
        environment=(prepared.code_digest, prepared.lock_digest, prepared.env_digest),
        table_ref_of=table_ref_of,
    )


def screening_comparison_basis(
    loaded: ExperimentV2,
    trials: Sequence[PreparedTrial],
    *,
    refs: tuple[SymbolSpecRef, str, tuple[TimeframeRef, ...]],
    environment: tuple[CodeDigest, LockDigest, EnvDigest],
    snapshots_root: Path,
) -> Paired[ComparisonBasis] | None:
    """事前スクリーニングの台帳の行の比較の前提（D46 の決定 D46-Q3。両方の組に本当の前提を書く）。

    値の作り方は本番の `comparison_basis` と同じ。時刻の規則の表の参照は、組の snapshot の目録
    （manifest）だけを読んで取る（候補の組の足は開かない。候補の組は実行しない）。環境の要約値は
    事前スクリーニングを実行した時点の値。
    """
    search = loaded.search
    if search is None:  # pragma: no cover - 事前スクリーニングは探索の実験だけを受ける
        raise ConfigError("事前スクリーニングの比較の前提は探索の実験だけが持つ")
    store = snapshot_store(snapshots_root)

    def table_ref_of(variant: Variant) -> TimeRuleTableRef | None:
        manifest = store.read_manifest(str(search.snapshots.of(variant).snapshot_id))
        mt5 = manifest.conversion.mt5
        return None if mt5 is None else mt5.time_rule_table

    return _basis_of_trials(
        trials,
        refs=refs,
        research_policy_ref=_research_policy_ref(loaded),
        metric_set_version=loaded.metric_set_version,
        strategy_ref=strategy_ref_for(loaded.body.strategy),
        environment=environment,
        table_ref_of=table_ref_of,
    )


def _basis_of_trials(
    trials: Sequence[PreparedTrial],
    *,
    refs: tuple[SymbolSpecRef, str, tuple[TimeframeRef, ...]],
    research_policy_ref: PolicyRef,
    metric_set_version: int,
    strategy_ref: StrategyRef,
    environment: tuple[CodeDigest, LockDigest, EnvDigest],
    table_ref_of: Callable[[Variant], TimeRuleTableRef | None],
) -> Paired[ComparisonBasis] | None:
    """組ごとの比較の前提の本体（コンパイルが通った試行が無ければ `None`）。"""
    if not any(trial.run_configs for trial in trials):
        return None
    symbol_spec_ref, calendar_ref, timeframe_refs = refs
    code, lock, env = environment

    def basis_of(variant: Variant) -> ComparisonBasis:
        config = next(
            config
            for trial in trials
            for unit, config in trial.run_configs
            if unit.variant is variant
        )
        return ComparisonBasisV6(
            research_policy_ref=research_policy_ref,
            metric_set_version=metric_set_version,
            snapshot_ref=config.snapshot_ref,
            strategy_ref=strategy_ref,
            execution_series=config.execution_series,
            seed=config.seed,
            account=config.account,
            risk_policy_ref=config.risk_policy_ref,
            execution_policy_ref=config.execution_policy_ref,
            cost_model_ref=config.cost_model_ref,
            conversion_policy_ref=config.conversion_policy_ref,
            delay_scenario_ref=config.delay_scenario_ref,
            symbol_spec_ref=symbol_spec_ref,
            calendar_ref=calendar_ref,
            timeframe_def_refs=timeframe_refs,
            code_digest=code,
            lock_digest=lock,
            env_digest=env,
            variant=variant,
            time_rule_table_ref=table_ref_of(variant),
            run_end=config.run_end,
            conversion_snapshot_ref=config.conversion_snapshot_ref,
            swap_table_ref=config.swap_table_ref,
            spread_table_ref=config.spread_table_ref,
        )

    return Paired.build(basis_of)


@dataclass(slots=True)
class _VariantBars:
    """1 つの組の足と、足から作った物（どれも、最初に要るときに作って覚える）。

    `inputs` は照合済みの足の写しを、`conversion_inputs` は換算の 1 分足の値を、自分の中に覚える
    （`SnapshotInputs.verified_bars`・`ConversionInputs.minute_closes`）。足から作る物を新しく覚える
    ときは、ここに欄を足す（そうすれば、組を移るときに一緒に手放される。`_CurrentVariant`）。
    """

    inputs: SnapshotInputs
    #: 換算の snapshot の入力一式（円建ての実験は `None`）。
    conversion_inputs: ConversionInputs | None
    delay_scenario: DelayScenario | None
    _publication_log: PublicationLog | None = None
    _surfaces: BarSurfaces | None = None
    _minutes: dict[SeriesId, _MinuteSeries | MinuteBarsUnavailable] = field(default_factory=dict)

    def publication_log(self) -> PublicationLog:
        """公開の記録（遅延の設定が無ければ空の記録で、足は読まない）。"""
        if self._publication_log is None:
            self._publication_log = _publication_log(self.inputs, self.delay_scenario)
        return self._publication_log

    def surfaces(self, plan: _RunPlan) -> BarSurfaces:
        """この組の全部のバックテストに渡す読み取りの面（D65 第3.2節の 10）。"""
        if self._surfaces is None:
            self._surfaces = _research_surfaces(plan)
        return self._surfaces

    def release_surfaces(self) -> None:
        """この組のバックテストは全部終わった（照合済みの足は、まだ使うので残す）。"""
        self._surfaces = None

    def minutes(self, series: SeriesId) -> _MinuteSeries | MinuteBarsUnavailable:
        """取引の診断が読む系列の、読み口の材料。"""
        found = self._minutes.get(series)
        if found is None:
            found = self._minutes[series] = _minute_series(self, series)
        return found


@dataclass(slots=True)
class _CurrentVariant:
    """「いまの組」の足と、足から作った物を持つ、ただ 1 つの入れ物（D67 第3.1節の 4・第4.2節）。

    足を読む口（バックテスト・公開の記録・局面の日足・取引の診断の 1 分足）は、どれもここから引いた
    `_VariantBars` で読む。違う組を引くと、前の組の中身を全部手放してから移るので、2 つの組の足を
    同時に持たない。1 つのプロセスに 1 つだけ作る。
    """

    loaded: ExperimentV2
    #: 組ごとの、開いた snapshot（目録と公開予定。足は持たせない）。
    opened: _PerVariant[SnapshotInputs]
    opened_conversion: _PerVariant[ConversionInputs] | None
    _held: tuple[Variant, _VariantBars] | None = field(default=None, init=False, repr=False)

    def of(self, variant: Variant) -> _VariantBars:
        """組の足を読む口（同じ組なら、持っている物をそのまま返す）。"""
        if self._held is not None and self._held[0] is variant:
            return self._held[1]
        # 開いた snapshot の写しに足を覚えさせるので、写しを捨てれば足も消える。
        held = _VariantBars(
            inputs=replace(self.opened.of(variant)),
            conversion_inputs=None
            if self.opened_conversion is None
            else replace(self.opened_conversion.of(variant)),
            delay_scenario=self.loaded.body.delay_scenario,
        )
        self._held = (variant, held)  # 前の組の中身は、ここで全部消える（次の組の足はまだ無い）。
        return held

    def release(self) -> None:
        """いまの組の足と、足から作った物を全部手放す。"""
        self._held = None


@dataclass(slots=True)
class _SearchRunner:
    """探索の単位と経路の区間の run を行う `BacktestRunner`（`evaluation.application.ports`）。

    記録票に固定した単位の `RunConfig` と、経路の区間の開始記録の直前に組み立てた区間の
    `RunConfig`（`_SegmentPlanner` が登録する）だけを run する（D07 §19.4、D09 §10.2、D13 §4.7）。
    組は `RunConfig.snapshot_ref` で決まり、区間の run は口座の初期残高と終わり方も違う。
    置換の指示を持たない（常に「存在すれば失敗」で書く。D07 §19.6 の手順4）。

    足と、足から作った読み取りの面（`BarSurfaces`）は `current` が持ち、組の全部の run で使い回す。
    次の組へ移る前か、探索・再現・審査の終わりに手放す。
    """

    loaded: ExperimentV2
    parts: _SearchParts
    artifacts_root: Path
    current: _CurrentVariant
    planned: dict[RunConfig, CompiledStrategy]
    #: スワップを計上する実験が読む値の版（両組・全単位・経路の区間で同じ。計上しない実験は
    #: `None`。D34 §5.2、仮置き 8【決定】）。
    swap_table: SwapTable | SwapTableUnavailable | None = None
    #: 幅の表を使う実験が読む表の版（両組・全単位・経路の区間で同じ。固定の幅の実験は `None`。
    #: D50 第4.3節）。
    spread_table: SpreadTable | SpreadTableUnavailable | None = None

    def release(self) -> None:
        """持っている足と、足から作った物を手放す（組の仕事は全部終わった）。"""
        self.current.release()

    def variant_of(self, config: RunConfig) -> Variant:
        search = self.loaded.search
        if search is None:  # pragma: no cover - 探索の実験だけを扱う
            raise KernelValueError("the search runner requires a search experiment")
        for variant, ref in search.snapshots.items():
            if ref == config.snapshot_ref:
                return variant
        raise KernelValueError("the run configuration names no snapshot of the experiment")

    def run(self, config: RunConfig, compiled: CompiledStrategy) -> BacktestResult:
        expected = self.planned.get(config)
        if expected is None or expected.compiled_ref != compiled.compiled_ref:
            raise KernelValueError(
                "the runner only runs the unit configurations fixed in the manifest and the path"
                " segment configurations fixed by their start records (D09 §10.2, D13 §4.7)"
            )
        prepared = self.parts.prepared
        variant = self.variant_of(config)
        symbol_spec_ref, calendar_ref, timeframe_refs = self.parts.refs
        config_digest = config_digest_of(
            config,
            symbol_spec_ref=symbol_spec_ref,
            calendar_ref=calendar_ref,
            timeframe_def_refs=timeframe_refs,
        )
        # 実行の本体は組の本体に、区間の run の口座（初期残高）を当てたもの（D13 §4.5）。
        experiment = replace(
            self.loaded.body_of(variant).with_run_interval(config.run_interval),
            account=config.account,
        )
        held = self.current.of(variant)
        plan = _RunPlan(
            experiment=experiment,
            calendar=prepared.calendar,
            inputs=held.inputs,
            spec=self.parts.spec,
            compiled=compiled,
            config=config,
            config_digest=config_digest,
            symbol_spec_ref=symbol_spec_ref,
            calendar_ref=calendar_ref,
            timeframe_refs=timeframe_refs,
            code=prepared.code_digest,
            lock=prepared.lock_digest,
            environment=prepared.env_digest,
            run_id=run_id_of(
                config_digest, prepared.code_digest, prepared.lock_digest, prepared.env_digest
            ),
            git_commit=prepared.git_commit,
            git_dirty=prepared.git_dirty,
            publication_log=held.publication_log(),
            repo_root=self.parts.repo_root,
            conversion_inputs=held.conversion_inputs,
            swap_table=self.swap_table,
            spread_table=self.spread_table,
        )
        return _run_use_case(plan, held.surfaces(plan), self.artifacts_root, replace=False).run(
            config, compiled
        )


@dataclass(slots=True)
class _SegmentPlanner:
    """経路の区間の run の設定を組み立てる（`SegmentPlanner`。D13 §4.5・§4.7）。

    組の独立口座の単位と同じ材料から、実行区間・口座の初期残高（前の区間の終わりの費用を
    引いた後の残高）・run の終わり方 `CLOSE_ALL` だけを変えた `RunConfig` を作り、その
    `ConfigDigest`・予測 `RunId` を返し、runner に実行してよい設定として登録する。
    """

    loaded: ExperimentV2
    parts: _SearchParts
    runner: _SearchRunner

    def plan(
        self,
        variant: Variant,
        compiled: CompiledStrategy,
        interval: Interval,
        initial_balance: Money,
    ) -> SegmentRunPlan:
        body = self.loaded.body_of(variant)
        base = _unit_run_config(body, compiled, interval)
        config = replace(
            base,
            account=replace(base.account, initial_balance=initial_balance),
            run_end=RunEndMode.CLOSE_ALL,
        )
        symbol_spec_ref, calendar_ref, timeframe_refs = self.parts.refs
        config_digest = config_digest_of(
            config,
            symbol_spec_ref=symbol_spec_ref,
            calendar_ref=calendar_ref,
            timeframe_def_refs=timeframe_refs,
        )
        prepared = self.parts.prepared
        self.runner.planned[config] = compiled
        return SegmentRunPlan(
            config=config,
            config_digest=config_digest,
            expected_run_id=run_id_of(
                config_digest, prepared.code_digest, prepared.lock_digest, prepared.env_digest
            ),
        )


#: 局面を付ける日足の時間足（研究ポリシーの `regimes.timeframe` の語彙 → 時間足定義の `id`）。
#: `1d`（ニューヨーク 17 時の日足）は時間足定義の `1d_ny17`（D03 §5.1。D24 §2.1。本 PR の仮置き）。
_REGIME_TIMEFRAME_IDS: Final[Mapping[RegimeTimeframe, str]] = {RegimeTimeframe.DAILY: "1d_ny17"}


@dataclass(slots=True)
class _SearchDailyBars:
    """局面の付与に使う日足の読み出し（`DailyBarSource`。D24 §5.2、決定 164）。

    組の snapshot の、執行系列の通貨の日足（bid）を、組の単位の run と同じ読める partition
    （研究履歴だけ。`open_snapshot_inputs`）と同じ公開記録（遅延シナリオ）から読む。各日足の
    `available_at` は as-of ビューの公開時刻（`AsOfView.publication_time`）に置き換えて返す。

    **読みの制限**（RP5-15）: 足を読む前に、`until` より前に始まる日足の系列の partition に、
    許可集合の外（封印・隔離）のものが無いことを snapshot の manifest で確かめ、あれば
    `HoldoutAccessViolation` で止める（足を 1 本も読まない）。
    """

    loaded: ExperimentV2
    current: _CurrentVariant
    timeframe_id: str

    def daily_bars(
        self, variant: Variant, until: UtcTime
    ) -> tuple[Bar, ...] | DailyBarsUnavailable:
        held = self.current.of(variant)
        inputs = held.inputs
        symbol = self.loaded.body_of(variant).execution_series.symbol
        series = next(
            (
                item
                for item in inputs.schedules
                if item.symbol == symbol
                and item.basis is PriceBasis.BID
                and item.timeframe.id == self.timeframe_id
            ),
            None,
        )
        if series is None:
            return DailyBarsUnavailable(
                f"the snapshot has no {symbol}/{self.timeframe_id}/bid series (D24 §5.2)"
            )
        outside = sorted(
            str(record.partition_id)
            for record in inputs.snapshot.manifest.partitions
            if record.partition_id.series == series
            and record.partition_id not in inputs.allowed_partitions
            and record.interval.start < until
        )
        if outside:
            raise HoldoutAccessViolation(
                f"the regime labels up to {until} would read the partitions {outside} outside the"
                " research history; nothing was read (D24 §5.2, D03 §6.1)"
            )
        verified = inputs.verified_bars("DailyBarSource")
        view = AsOfView(
            snapshot=inputs.snapshot,
            allowed_partitions=inputs.allowed_partitions,
            schedules=inputs.schedules,
            partition_bars=verified,
            publication_log=held.publication_log(),
        )
        bars = readable_surface(verified, inputs.allowed_partitions).bars_or_empty(series)
        found = tuple(
            replace(bar, available_at=view.publication_time(bar))
            for bar in bars
            if bar.bar_start < until
        )
        if not found:
            return DailyBarsUnavailable(f"the snapshot has no {series} bar before {until}")
        return found


#: 取引の診断の 1 分足の時間足の識別（D44 §3.1。MT5 経路の snapshot の 1 分足の系列）。
_DIAGNOSTIC_MINUTE_TIMEFRAME: Final = "1m"
_ONE_MINUTE: Final = timedelta(minutes=1)


@dataclass(frozen=True, slots=True)
class _MinuteSeries:
    """組の 1 分足の系列の読み口の材料（最初の要求で 1 回だけ組み立てる。足は持たない）。

    `partitions` は系列の許可された partition の記録（区間の始まりの昇順）。足は要求ごとに、読む
    区間に重なる partition の足（snapshot の入力一式が持つ照合済みの写し）から、区間に収まる分だけを
    取り出す（D44 §6.2。系列の全部の足を 1 本の列にまとめ直さない）。
    """

    series: SeriesId
    calendar: TradingCalendar
    partitions: tuple[PartitionRecord, ...]
    verified: VerifiedPartitionBars
    view: AsOfView


def _minute_series(held: _VariantBars, series: SeriesId) -> _MinuteSeries | MinuteBarsUnavailable:
    """組の 1 分足の系列の読み口の材料を組み立てる（読める partition が無ければ「読めない」）。"""
    inputs = held.inputs
    partitions = _readable_records(inputs, series)
    if not partitions:
        return MinuteBarsUnavailable(
            f"the snapshot has no readable partition of {series} (D44 §6.2)"
        )
    verified = inputs.verified_bars("MinuteBarSource")
    return _MinuteSeries(
        series=series,
        calendar=inputs.schedules[series].calendar,
        partitions=partitions,
        verified=verified,
        view=AsOfView(
            snapshot=inputs.snapshot,
            allowed_partitions=inputs.allowed_partitions,
            schedules=inputs.schedules,
            partition_bars=verified,
            publication_log=held.publication_log(),
        ),
    )


def _minute_start(moment: UtcTime) -> UtcTime:
    return UtcTime(moment.value.replace(second=0, microsecond=0))


def _bar_start(bar: Bar) -> UtcTime:
    return bar.bar_start


def _open_minutes(calendar: TradingCalendar, gap: Interval, window_end: UtcTime) -> list[UtcTime]:
    """隙間 `gap` の中で、取引カレンダーでは開いている分の始まり（区間の終わりまでに収まる分）。"""
    found: list[UtcTime] = []
    for part in calendar.sessions(gap):
        minute = _minute_start(part.start)
        while minute < part.end:
            if minute + _ONE_MINUTE <= window_end:
                found.append(minute)
            minute = minute + _ONE_MINUTE
    return found


def _unrecorded_minutes(
    calendar: TradingCalendar, bars: Sequence[Bar], window: Interval
) -> tuple[UtcTime, ...]:
    """区間の中で、取引カレンダーでは開いているのに 1 分足の無い分の始まり（D44 §3.1）。

    `bars` は区間に収まる足（始まりの昇順）。区間の頭・足と足の隙間・区間の尻だけを調べる（全部の
    分を 1 つずつ調べない）。
    """
    gaps: list[Interval] = []
    cursor = window.start
    for bar in bars:
        if cursor < bar.bar_start:
            gaps.append(Interval(cursor, bar.bar_start))
        cursor = bar.bar_end
    if cursor < window.end:
        gaps.append(Interval(cursor, window.end))
    found = [minute for gap in gaps for minute in _open_minutes(calendar, gap, window.end)]
    return tuple(sorted(set(found)))


def _minute_spread_of(
    cost_model: CostModel,
    symbol: str,
    spread_table: SpreadTable | SpreadTableUnavailable | None,
) -> FixedSpread | RunSpread | MinuteBarsUnavailable:
    """1 分足を価格にする幅（D50 第8.1節・第8.3節、決定 P10・P11）。

    固定の幅の実験は費用モデルの固定の幅（今と同じ物）。幅の表を使う実験は、run と同じ表の版から
    1 分足の始まりの時刻のマスの幅を引く物（`RunSpread`。エンジンと同じ規則）。表が読めない・
    参照と違う版のときは「読めない（理由）」にする（固定の幅に落とさない。理由に値は書かない）。
    """
    model = cost_model.spread_model
    if not isinstance(model, TimeTableSpread):
        return cost_model.fixed_spread()
    if not isinstance(spread_table, SpreadTable):
        reason = (
            "no table was loaded"
            if spread_table is None
            else f"the table is unavailable: {spread_table.cause}"
        )
        return MinuteBarsUnavailable(
            f"the spread table {model.ref.version_id} cannot be read ({reason}; D50 §8.1)"
        )
    if spread_table.ref != model.ref:
        return MinuteBarsUnavailable(
            f"the loaded spread table {spread_table.ref.version_id} is not the version"
            f" {model.ref.version_id} the experiment refers to (D50 §6.1)"
        )
    return RunSpread(cost_model, spread_table, symbol)


@dataclass(slots=True)
class _SearchMinuteBars:
    """取引の診断に使う 1 分足の読み出し（`MinuteBarSource`。D44 §6.2、決定 D44-1）。

    組の snapshot の、執行系列の通貨の bid の 1 分足を、組の単位の run と同じ読める partition
    （研究履歴だけ）から、**取引ごとに読む区間に収まる分だけ**読む（読む区間に重なる partition の
    足だけを開き、区間の外の足は返さない。系列の全部の足をまとめ直さない。D44 §6.2）。足の公開時刻
    は、run と同じ公開記録（遅延シナリオ）の as-of ビューの公開時刻（`AsOfView.publication_time`）を
    返す関数として渡す（入場の後の値動きの足を選ぶときだけ呼ばれる。足を作り直さない）。提示価格の
    幅のモデルは組の実験の費用のモデル、pip の大きさは銘柄仕様の値（run と同じ）。

    **読みの制限**（D44 §6.4）: 足を読む前に、(1) 読む区間が取引の run の区間の中・研究期間の中に
    あること（`require_minute_window`。外れれば `MinuteWindowViolation`）、(2) 読む区間に重なる
    1 分足の系列の partition に許可集合の外（封印・隔離）のものが無いこと（あれば
    `HoldoutAccessViolation`）を確かめる。どちらも足を 1 本も読まずに止める。
    """

    loaded: ExperimentV2
    #: 執行の銘柄仕様（pip の大きさ）。
    spec: SymbolSpec
    current: _CurrentVariant
    timeframe_id: str = _DIAGNOSTIC_MINUTE_TIMEFRAME
    #: 幅の表を使う実験が読む表の版（run と同じ保存先から読んだもの。固定の幅の実験は `None`。
    #: D50 第8.1節・第8.3節、決定 P10・P11）。読めなければ 1 分足を「読めない（理由）」にする。
    spread_table: SpreadTable | SpreadTableUnavailable | None = None

    def minute_bars(
        self, variant: Variant, bounds: Interval, window: Interval
    ) -> MinuteBars | MinuteBarsUnavailable:
        require_minute_window(bounds, window)
        held = self.current.of(variant)
        inputs = held.inputs
        body = self.loaded.body_of(variant)
        series = next(
            (
                item
                for item in inputs.schedules
                if item.symbol == body.execution_series.symbol
                and item.basis is PriceBasis.BID
                and item.timeframe.id == self.timeframe_id
            ),
            None,
        )
        if series is None:
            return MinuteBarsUnavailable(
                f"the snapshot has no {body.execution_series.symbol}/{self.timeframe_id}/bid"
                " series (D44 §6.2)"
            )
        outside = sorted(
            str(record.partition_id)
            for record in inputs.snapshot.manifest.partitions
            if record.partition_id.series == series
            and record.partition_id not in inputs.allowed_partitions
            and record.interval.start < window.end
            and window.start < record.interval.end
        )
        if outside:
            raise HoldoutAccessViolation(
                f"the minute bars [{window.start}, {window.end}) would read the partitions"
                f" {outside} outside the research history; nothing was read (D44 §6.4, D03 §6.1)"
            )
        loaded = held.minutes(series)
        if isinstance(loaded, MinuteBarsUnavailable):
            return loaded
        spread = _minute_spread_of(
            body.cost_model, str(body.execution_series.symbol), self.spread_table
        )
        if isinstance(spread, MinuteBarsUnavailable):
            return spread
        bars: list[Bar] = []
        for record in loaded.partitions:
            if not (record.interval.start < window.end and window.start < record.interval.end):
                continue
            stored = loaded.verified.get(record.partition_id, ())
            low = bisect.bisect_left(stored, window.start, key=_bar_start)
            high = bisect.bisect_left(stored, window.end, key=_bar_start)
            bars.extend(bar for bar in stored[low:high] if bar.bar_end <= window.end)
        return MinuteBars(
            bars=tuple(bars),
            unrecorded=_unrecorded_minutes(loaded.calendar, bars, window),
            published_at=loaded.view.publication_time,
            spread_model=spread,
            pip_size=self.spec.pip_size,
        )


def _search_wiring(
    loaded: ExperimentV2,
    parts: _SearchParts,
    artifacts_root: Path,
    swap_tables_root: Path,
) -> tuple[_SearchRunner, _SegmentPlanner]:
    """探索の実験の runner と経路の区間の設定の組み立てを結線する（足はまだ読まない）。

    スワップを計上する実験は、値の版を `swap_tables_root` から 1 回だけ読み、全単位・経路の区間の
    run に渡す（D34 §5.2）。
    """
    prepared = parts.prepared
    runner = _SearchRunner(
        loaded=loaded,
        parts=parts,
        artifacts_root=artifacts_root,
        current=_CurrentVariant(
            loaded=loaded, opened=parts.inputs, opened_conversion=parts.conversion_inputs
        ),
        planned={
            config: trial.compiled
            for trial in prepared.trials
            if trial.compiled is not None
            for _, config in trial.run_configs
        },
        swap_table=_swap_table_of(loaded.body.swap_table_ref, swap_tables_root),
        # 幅の表の版の保存先は、スワップの値の版の保存先と同じ親の下（実装 PR 3 の仮置き）。
        spread_table=_spread_table_of(
            loaded.body.spread_table_ref, swap_tables_root.parent / SPREAD_TABLES_DIRECTORY_NAME
        ),
    )
    return runner, _SegmentPlanner(loaded=loaded, parts=parts, runner=runner)


def _daily_bars_of(
    loaded: ExperimentV2, parts: _SearchParts, runner: _SearchRunner
) -> _SearchDailyBars | None:
    """局面の付与に使う日足の読み出し（研究ポリシーの版 5 以上を指す実験だけ。D24 §5.2）。"""
    standard = parts.prepared.manifest.evaluation_standard
    if not isinstance(standard, EvaluationStandardV5):
        return None
    return _SearchDailyBars(
        loaded=loaded,
        current=runner.current,
        timeframe_id=_REGIME_TIMEFRAME_IDS[standard.regimes.timeframe],
    )


def _minute_bars_of(
    loaded: ExperimentV2, parts: _SearchParts, runner: _SearchRunner
) -> _SearchMinuteBars:
    """取引の診断に使う 1 分足の読み出し（研究ポリシーの版によらず。D44 §6.2）。"""
    return _SearchMinuteBars(
        loaded=loaded,
        spec=parts.spec,
        current=runner.current,
        spread_table=runner.spread_table,
    )


def _stage_notice(text: str) -> None:
    """取引の診断の段の時間と成果物の大きさの 1 行を標準エラーに出す（D44 §7.3）。

    Voyager Research Engine はこの行を実行の記録（`output.log`）から読む（成績の値は含まない）。
    """
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


#: 取引の診断の段の時間の計測（D44 §7.3）。時計は合成（`app`）だけが読む（D01 §2.2 規則 2）。
_STAGE_TIMING: Final = StageTiming(clock=time.perf_counter, notice=_stage_notice)


def _run_evaluations(parts: _SearchParts, artifacts_root: Path) -> RunEvaluations:
    return RunEvaluations(
        repository=FileSystemResultRepository(root=artifacts_root),
        evaluator=EvaluateRun(evaluation_code_digest=parts.prepared.code_digest),
    )


def _execution_work(
    parts: _SearchParts,
    runner: _SearchRunner,
    planner: _SegmentPlanner,
    store: FileSystemExperimentStore,
) -> SearchExecution:
    """探索の実行の、計算の段の中身（順番の実行と、並列の子が使う）。"""
    return SearchExecution(
        prepared=parts.prepared,
        store=store,
        runner=runner,
        runs=_run_evaluations(parts, runner.artifacts_root),
        segments=planner,
        daily_bars=_daily_bars_of(runner.loaded, parts, runner),
        minute_bars=_minute_bars_of(runner.loaded, parts, runner),
        stage_timing=_STAGE_TIMING,
    )


def _reproduction_work(
    parts: _SearchParts,
    runner: _SearchRunner,
    planner: _SegmentPlanner,
    recorded: Mapping[Variant, RecordedSearch],
) -> SearchReproduction:
    """再現の、計算の段の中身（順番の再現と、並列の子が使う）。"""
    return SearchReproduction(
        prepared=parts.prepared,
        runner=runner,
        runs=_run_evaluations(parts, runner.artifacts_root),
        segments=planner,
        recorded=recorded,
    )


# --- 計算の段を 2 つの子に分ける（D26 §3、D68 第3.2節）--------------------------------------------


def _splits_into_children(
    mode: VariantMode, split: SplitSpec, notify: Callable[[str], None] | None
) -> bool:
    """1 つの組の中を 2 つの子に分けるか（D26 §3.4 の S0。何も書く前に 1 回だけ確かめる）。

    並列を頼まれても、できない理由があれば表示して、順番に切り替える。
    """
    if mode is VariantMode.SERIAL:
        return False
    reason = (
        "検証の期間が、別の期間の設定を選ぶ区間とちょうど同じなので、1 つのプロセスで順番に"
        "実行する（並列では、同じ計算をどちらが使い回したかの記録が変わる。D68 第3.2節の 4）"
        if training_is_revalidated(split)
        else parallel_memory_shortfall()
    )
    if reason is not None:
        _notify(notify, reason)
    return reason is None


@dataclass(frozen=True, slots=True)
class _SearchTask:
    """子へ渡す、実験に共通の入力（足は持たない。D26 §3.5 の「子の入力」）。

    `artifacts_root` は子が run と評価の成果物を書く基点（再現では別の基点）。
    """

    loaded: ExperimentV2
    spec: SymbolSpec
    refs: tuple[SymbolSpecRef, str, tuple[TimeframeRef, ...]]
    snapshots_root: Path
    artifacts_root: Path
    repo_root: Path
    #: スワップの値の版の保存先（子が値の版を読み直す。D34 §5.3）。
    swap_tables_root: Path


@dataclass(frozen=True, slots=True)
class _StageInput:
    """子 1 つの入力。`recorded` は再現のときの、その組の保存済みの記録（D26 §3.2 の 6）。"""

    task: _SearchTask
    prepared: PreparedSearch
    variant: Variant
    part: StagePart
    recorded: RecordedSearch | None = None


def _child_parts(given: _StageInput) -> _SearchParts:
    """子が自分の組の読み取り面を組み立て直す（D26 §3.4 の子の表の K0）。"""
    task, variant = given.task, given.variant
    loaded = task.loaded
    search = loaded.search
    if search is None:  # pragma: no cover - 親が探索の実験だけを渡す
        raise KernelValueError("a stage child requires a search experiment")
    inputs = _open_variant_inputs(loaded, task.snapshots_root, variant)
    conversion = (
        None
        if search.conversion_snapshots is None
        else _OneVariant(
            variant, _open_variant_conversion(loaded, task.snapshots_root, variant, inputs)
        )
    )
    return _SearchParts(
        prepared=given.prepared,
        inputs=_OneVariant(variant, inputs),
        spec=task.spec,
        refs=task.refs,
        repo_root=task.repo_root,
        conversion_inputs=conversion,
    )


def search_stage_work(payload: bytes, boundary: Boundary) -> object:
    """子の仕事: 1 つの組の、計算の段の分担 1 つ（実行と再現の両方）。"""
    given = parallel_loads(payload)
    if not isinstance(given, _StageInput):
        raise KernelValueError("a stage child was given an unexpected input")
    task, manifest = given.task, given.prepared.manifest
    parts = _child_parts(given)
    runner, planner = _search_wiring(task.loaded, parts, task.artifacts_root, task.swap_tables_root)
    work: SearchExecution | SearchReproduction
    if given.recorded is None:
        store = FileSystemExperimentStore(
            root=task.artifacts_root,
            experiment_name=manifest.experiment_name,
            experiment_version=manifest.experiment_version,
            identity_of=recompute_experiment_id,
            repo_root=task.repo_root,
        )
        work = _execution_work(parts, runner, planner, store)
    else:
        work = _reproduction_work(parts, runner, planner, {given.variant: given.recorded})
    return run_part(work, given.prepared, given.variant, given.part, boundary)


#: 画面の文に出す組の名前。
_VARIANT_LABELS: Final[Mapping[Variant, str]] = {
    Variant.STANDARD: "標準の組",
    Variant.CANDIDATE: "候補の組",
}


def _part_label(variant: Variant, part: StagePart, place: int) -> str:
    """画面の文に出す、子の仕事の名前。"""
    if isinstance(part, TrainingPart):
        name = f"設定を選ぶ区間（{place + 1} つ目）"
    else:
        name = "検証" if isinstance(part, ValidationPart) else "連続口座の検証経路"
    return f"{_VARIANT_LABELS[variant]}の{name}"


@dataclass(frozen=True, slots=True)
class _StageChildren:
    """`PartRunner`: 段の分担ごとに子を 1 つずつ起こす。"""

    task: _SearchTask
    prepared: PreparedSearch
    lock: ExecutionLock
    notify: Callable[[str], None] | None
    #: 再現のときの、組ごとの保存済みの記録。
    recorded: Mapping[Variant, RecordedSearch] | None = None

    def run_parts(self, variant: Variant, parts: Sequence[StagePart]) -> tuple[object, ...]:
        jobs = [
            ChildJob(
                label=_part_label(variant, part, place),
                work=search_stage_work,
                payload=parallel_dumps(
                    _StageInput(
                        task=self.task,
                        prepared=self.prepared,
                        variant=variant,
                        part=part,
                        recorded=None if self.recorded is None else self.recorded[variant],
                    )
                ),
            )
            for place, part in enumerate(parts)
        ]
        return run_jobs(jobs, lock=self.lock, notify=self.notify)


def _lineage_request(
    loaded: ExperimentV2, store: FileSystemExperimentStore
) -> LineageRequest | None:
    """実験設定の系譜を台帳と照合し、開始の行に書く系譜の材料にする（D13 §7.1。仮置き 56）。

    `derived_from` が台帳の開始の行を指さなければ設定の誤り（`ConfigError`、終了コード 2）。
    事前スクリーニングの行を指すときも同じ（人間の決定 2026-12-25。D46 の決定 D46-T1）。
    台帳が読めないときはここでは止めず、実行の採番の読込（`TrialLedgerStop`、終了コード 1）に
    任せる。
    """
    search = loaded.search
    if search is None or search.lineage is None:
        return None
    lineage = search.lineage
    source = lineage.derived_from
    if source is not None:
        contents = store.read_trial_ledger()
        if isinstance(contents, TrialLedgerContents):
            origin = started_line_of(contents.lines, source.experiment_id, source.execution)
            if origin is None:
                raise ConfigError(
                    f"`lineage.derived_from` の実行 ({source.experiment_id}, {source.execution})"
                    " は試行台帳に無い。台帳にある実行だけを元にできる（D13 §7.1。実装 PR の"
                    "仮置き 56）"
                )
            if ledger_kind(origin.entry) is LedgerRowKind.SCREENING:
                raise ConfigError(
                    f"`lineage.derived_from` の実行 ({source.experiment_id}, {source.execution})"
                    " は事前スクリーニングの行である。元にできるのは本番の実験の実行だけ"
                    "（D13 §7.1、D46 第6.3節の決定 D46-T1）"
                )
            if ledger_kind(origin.entry) is LedgerRowKind.STAGE:
                raise ConfigError(
                    f"`lineage.derived_from` の実行 ({source.experiment_id}, {source.execution})"
                    " は段の比較の行である。元にできるのは本番の実験の実行だけ"
                    "（D13 §7.1、D45 第20.6節）"
                )
    return LineageRequest(
        derived_from=source,
        change_kinds=lineage.change_kinds,
        note_digest=ContentDigest.sha256(file_sha256(lineage.note)),
    )


def run_search_experiment(
    *,
    loaded: ExperimentV2,
    snapshots_root: Path,
    artifacts_root: Path,
    repo_root: Path,
    variant_mode: VariantMode = VariantMode.SERIAL,
    notify: Callable[[str], None] | None = None,
    swap_tables_root: Path | None = None,
    baseline_root: Path | None = None,
) -> ExperimentRunOutcome:
    """探索の実験の1回の実行（D09 §4.1・§10.7・§10.12、`experiment run`）。

    `swap_tables_root` はスワップの値の版の保存先（省くと `--snapshots` の親の下の
    `swap_tables`。D34 §5.3）。`baseline_root` は基準との比べで基準の実験を探すルートディレクトリ
    （省くと `artifacts_root`。Voyager Research Engine が AWS で実行した基準の使い捨ての写しを渡す。
    D45 第18節）。

    合成は結線だけを行う: 準備（両組の snapshot・試行の列挙・コンパイル・記録票）、組ごとの
    比較の前提、系譜、実行ごとの乱数（`execution_nonce`。128 ビット。D09 §10.12.1 の W3）、試行
    台帳を置くリポジトリのルートディレクトリ、成果物の基点と実行中の版のディレクトリ（逆照合 L11 に
    使う）、計算の段の進め方を `RunExperiment.execute_search` へ渡す。台帳が読めない・追記が
    断られたときは `TrialLedgerStop`（終了コード 1）が上がる。

    結末記録を書いた実行（`REJECTED_BY_POLICY` を含む）は、最後に探索の実験のレポート
    （`report.md`。D09 §11.5）を書く（D09 §10.7 の終端の書き込みの (4)）。拒否
    （`ExperimentRefusal`）では書かない。レポートを作れなければ（研究ポリシーの版の登録簿が
    読めない（Q37）に限らず、入力の読込の失敗と書き込みの失敗の全般）、結末記録と台帳の行は
    そのままでレポートを書かず、原因を `report_error` に入れて返す（CLI が終了コード 1 にする。
    D09 §11.4。§17.7.5 の8）。

    **実行方法**（D26 §3、D68 第3.2節）: `variant_mode` が `PARALLEL` なら、何も書く前に、1 つの組の
    中を 2 つの子に分けてよいかを確かめる（`_splits_into_children`。よくなければ順番に切り替える）。
    版のディレクトリの実行中の印のロックを取り（取れなければ何も書かずに `ExecutionLocked`。順番の
    ときも取る。D26 仮置き 11）、束縛の記録の後に、計算の段ごとに子を起こす。結果は変わらない。
    """
    if loaded.body.experiment_id.startswith(SCREENING_EXPERIMENT_PREFIX):
        # 試行台帳の行の種類を名前の頭で確かめるので、本番の実験は事前スクリーニングの頭を使えない。
        raise ConfigError(
            f"実験設定の `id` の頭 `{SCREENING_EXPERIMENT_PREFIX}` は事前スクリーニングの台帳の行の"
            f"ために予約している（D46 第6.3節）: {loaded.body.experiment_id}"
        )
    if loaded.body.experiment_id.startswith(STAGE_EXPERIMENT_PREFIX):
        raise ConfigError(
            f"実験設定の `id` の頭 `{STAGE_EXPERIMENT_PREFIX}` は段の比較の台帳の行のために予約して"
            f"いる（D45 第20.6節）: {loaded.body.experiment_id}"
        )
    if loaded.search is None:
        raise ConfigError("run_search_experiment は探索の実験だけを受ける")
    split_up = _splits_into_children(variant_mode, loaded.search.split, notify)
    try:
        require_experiment_name(loaded.body.experiment_id)
    except KernelValueError as exc:
        raise ConfigError(f"実験設定の `id` を保存先の名前に使えない: {exc}") from exc
    directory = ensure_experiment_directory(
        artifacts_root,
        experiment_directory(artifacts_root, loaded.body.experiment_id, loaded.body.version),
    )
    with execution_lock(directory) as lock:
        if split_up:
            _notify(
                notify,
                "標準の組 → 必要なら候補の組の順に、1 つの組の計算を 2 つの子プロセスで並列に"
                "実行する（D68 第3.2節）",
            )
        return _run_search_locked(
            loaded=loaded,
            snapshots_root=snapshots_root,
            artifacts_root=artifacts_root,
            repo_root=repo_root,
            parallel=(lock, notify) if split_up else None,
            swap_tables_root=_swap_tables_root(snapshots_root, swap_tables_root),
            baseline_root=baseline_root,
        )


def trial_ledger_place(repo_root: Path) -> TrialLedgerPlace | None:
    """`experiment run` が追記する試行台帳の保存先（D37 §5.4、仮置き 41・63）。

    台帳の保存先の宣言 `configs/ledger/trial_ledger_store.yaml` が手元のファイルなら `None`（保存が
    `<repo_root>/research/trial_ledger.jsonl` を使う。いまどおり）。S3 なら台帳の保存先の物で、
    その間は手元のファイルを読みも書きもしない（仮置き 41）。宣言が読めなければ `ConfigError`
    （記録票の保存の前に止まる）。boto3 は `evaluation.adapters` の中だけで使う（仮置き 58）ので、
    ここは宣言の文字（バケットとプロファイルの名前）を渡すだけ。
    """
    declaration = load_trial_ledger_store(repo_root)
    if declaration.s3 is None:
        return None
    profile = declaration.s3.profile
    return S3TrialLedger(
        bucket=declaration.s3.bucket,
        client_factory=lambda: s3_client(profile=profile),
    )


def _notify(notify: Callable[[str], None] | None, text: str) -> None:
    if notify is not None:
        notify(text)


def _run_search_locked(
    *,
    loaded: ExperimentV2,
    snapshots_root: Path,
    artifacts_root: Path,
    repo_root: Path,
    parallel: tuple[ExecutionLock, Callable[[str], None] | None] | None,
    swap_tables_root: Path,
    baseline_root: Path | None = None,
) -> ExperimentRunOutcome:
    """実行中の印のロックを取った後の探索の実験の 1 回の実行（`run_search_experiment` の本体）。"""
    parts = _prepare_search(
        loaded=loaded,
        snapshots_root=snapshots_root,
        repo_root=repo_root,
        registry=INITIAL_CATALOG,
    )
    prepared = parts.prepared
    manifest = prepared.manifest
    store = FileSystemExperimentStore(
        root=artifacts_root,
        experiment_name=manifest.experiment_name,
        experiment_version=manifest.experiment_version,
        identity_of=recompute_experiment_id,
        repo_root=repo_root,
        trial_ledger=trial_ledger_place(repo_root),
    )
    # 同じ版の最終検証の申請が状態 B・C の間は、記録票の保存の前に拒否する（終了コード 5。D09
    # 仮置き R2-29 の (1)・R4b-9。再実行の退避でやり直しの再計算の材料が動かないようにする）。
    # 手元の `final/` と worktree の最終検証の台帳だけを見る（関所・origin の消費の記録は
    # 読まない）。
    pending = pending_final_validation(store.directory, repo_root)
    if pending is not None:
        return ExperimentRunOutcome(
            manifest=manifest,
            result=ExperimentRefusal(
                kind=RefusalKind.FINAL_VALIDATION_PENDING,
                experiment_id=manifest.experiment_id,
                detail=(
                    f"{pending}; resume it (--resume) or close it (--close-failed) with"
                    " `experiment final-validate` before running this version again (D09"
                    " 仮置き R2-29 の (1))"
                ),
            ),
            directory=store.directory,
            expected_run_id=None,
        )
    lineage = _lineage_request(loaded, store)
    basis = comparison_basis(prepared, parts.refs, parts.inputs)
    runner: _SearchRunner | None = None
    stages: VariantStages[UnitResult, TradeDiagnosticsDigest, ExecutedPath]
    if parallel is None:
        runner, planner = _search_wiring(loaded, parts, artifacts_root, swap_tables_root)
        stages = StagesInOrder(_execution_work(parts, runner, planner, store))
    else:
        lock, notify = parallel
        # 親は単位も経路も実行しない（子が実行する）ので、足を読まない。
        children = _StageChildren(
            task=_SearchTask(
                loaded=loaded,
                spec=parts.spec,
                refs=parts.refs,
                snapshots_root=snapshots_root,
                artifacts_root=artifacts_root,
                repo_root=repo_root,
                swap_tables_root=swap_tables_root,
            ),
            prepared=prepared,
            lock=lock,
            notify=notify,
        )
        stages = StagesInTwo(parts=children, record_selection=store.write_selection)
    use_case = RunExperiment(
        store=store,
        repository=FileSystemResultRepository(root=artifacts_root),
        evaluator=EvaluateRun(evaluation_code_digest=prepared.code_digest),
    )
    result = use_case.execute_search(
        prepared,
        basis=basis,
        execution_nonce=secrets.token_hex(16),
        out_base=str(artifacts_root),
        running=store.directory.relative_to(artifacts_root).as_posix(),
        stages=stages,
        lineage=lineage,
        # 基準との比べ（D45 §7.1、実装 A-3）。基準の実験そのものには `None`（比べを作らない）。
        # 鍵の基準の定義の版は事前登録の時点の版（実験設定の `baseline_definition`。D45 §5.2、
        # 実装 A-3b）。`baseline_root` があれば基準の実験はそのルートディレクトリの下で探す
        # （D45 第18節）。
        baseline=baseline_source_for(
            repo_root=repo_root,
            artifacts_root=artifacts_root,
            manifest=manifest,
            symbol=str(loaded.body.execution_series.symbol),
            recorded=None if loaded.search is None else loaded.search.baseline_definition,
            baseline_root=baseline_root,
        ),
    )
    if runner is not None:
        runner.release()  # 最後の組の仕事が終わった。レポートを書く間は持たない。
    report: Path | None = None
    report_error: str | None = None
    if isinstance(result, ExperimentOutcome):
        try:
            registry = search_registry(repo_root, manifest)
            # 台帳は、この実行が台帳を書いたのと同じ保存先から読む（宣言が手元のファイルなら
            # `None` でいまどおり。D37 §5.4.1、人間の決定 2026-12-06）。
            write_search_report(
                store.directory,
                artifacts_root,
                repo_root=repo_root,
                registry=registry,
                calendar=loaded.environment.calendar,
                trial_ledger=store.trial_ledger,
            )
            report = store.directory / REPORT_FILE
        except (ConfigError, KernelValueError, OSError, ValueError) as exc:
            # 読込に限らず書き込みの失敗も同じ扱い。結末記録と台帳の行は取り消さず、原因を
            # 返して CLI が終了コード 1 にする（D09 §11.4。2026-10-05 の人間の決定。§17.7.5 の8）。
            report_error = f"{type(exc).__name__}: {exc}"
    return ExperimentRunOutcome(
        manifest=manifest,
        result=result,
        directory=store.directory,
        expected_run_id=None,
        report=report,
        report_error=report_error,
    )


def manifest_calendar(manifest: ExperimentManifest) -> TradingCalendar | None:
    """記録票の取引カレンダーの本文を読む（探索の実験のレポートの診断に使う。D13 §5.4）。

    読めなければ `None`（レポートの診断の該当の表示を「数えられない」にする）。
    """
    try:
        return load_calendar(
            Path("resolved_files[calendar]"), text=manifest.file(ROLE_CALENDAR).text
        )
    except (ConfigError, KernelValueError):
        return None


def search_registry(repo_root: Path, manifest: ExperimentManifest) -> tuple[RegistryEntry, ...]:
    """探索の実験のレポートに使う研究ポリシーの版の登録簿を読み、記録票の版参照と照合する。

    D09 §11.4 の Q37: 登録簿が読めない（無い・形式の誤り・主キーの重複・要素の用途の誤り）、
    または記録票の `research_policy_ref` の `(id, version)` の要素が無い・ダイジェストが違うときは
    `ConfigError`（`experiment report` は終了コード 2、`experiment run` の最後は終了コード 1）。
    """
    entries = load_research_policy_registry(research_policy_registry_path(Path(repo_root)))
    policy = manifest.research_policy_ref
    entry = next(
        (
            item
            for item in entries
            if (item.policy_id, item.version) == (policy.policy_id, policy.version)
        ),
        None,
    )
    if entry is None:
        raise ConfigError(
            f"研究ポリシーの版の登録簿に、記録票の研究ポリシー {policy.policy_id} 版"
            f" {policy.version} の要素が無い。レポートを書かない（D09 §11.4。Q37 決定）"
        )
    if entry.digest != policy.digest:
        raise ConfigError(
            f"研究ポリシーの版の登録簿の {policy.policy_id} 版 {policy.version} のダイジェスト"
            f" {entry.digest.hex} が記録票の {policy.digest.hex} と違う。レポートを書かない"
            "（D09 §11.4。Q37 決定）"
        )
    standard = manifest.evaluation_standard
    if standard is not None and entry.purpose is not standard.purpose:
        # 読込の照合 (5) と同じ食い違い（要素の用途の誤り）。用途は「現行／旧版／機構確認用」の
        # 表示に効くので、登録簿なしに出さないのと同じく止める（D09 §10.9 の (5)・§11.4。Q37）。
        registered = None if entry.purpose is None else entry.purpose.value
        raise ConfigError(
            f"研究ポリシーの版の登録簿の {policy.policy_id} 版 {policy.version} の用途"
            f" {registered} が記録票の評価基準の用途 {standard.purpose.value} と違う。レポートを"
            "書かない（D09 §10.9 の照合 (5)・§11.4。Q37 決定）"
        )
    return entries


@dataclass(frozen=True, slots=True)
class ExperimentReportOutcome:
    """`experiment report` の成果（CLI が表示に使う）。"""

    path: Path
    written: ReportWrite


def report_experiment(
    *, experiment_dir: Path, repo_root: Path | None = None
) -> ExperimentReportOutcome:
    """保存済みの成果物だけからレポートを作り直す（D07 §22.1、`experiment report`）。

    run と評価の成果物は、実験の版のディレクトリ
    `<ルートディレクトリ>/runs/experiments/<名前>/v<版>` と同じルートディレクトリの `runs/` から
    読む。引数・読込の誤り（版のディレクトリの形でない、記録票が無い・読めない、結末記録があるのに
    読めない、名前と版がディレクトリと合わない）は `ConfigError`（終了コード 2）。

    探索の実験（D09 §11.4・§11.5）は `repo_root`（`--repo-root`）が必須で、試行台帳と研究
    ポリシーの版の登録簿をそこから読む。順序は、経路の検査 → 記録票・結末記録 → `--repo-root` →
    「退避中」の印（あれば読込の誤り。D09 §11.3 の6）→ 登録簿（Q37）→ 束縛の照合 R2・R4 →
    作って書く。どれかで止まればレポートを書かず、既存のレポートの退避もしない。単一実行の
    実験の経路は変えない（`repo_root` は使わない）。
    """
    # **リンクを解決する前の経路で形と要素を確かめる**（PR #48 の Codex 第2系列の第1巡）。
    # `resolve()` するとリンクの存在が消え、`runs/` より下の `experiments`・名前・版が
    # リンクでも、リンク先を実ディレクトリとして書いてしまう（D07 §19.1 の境界。R4）。
    # 経路は絶対化だけ行い、`..` を含む指定は拒否する（字面の形と実体がずれるため）。
    directory = experiment_dir.absolute()
    if ".." in directory.parts:
        raise ConfigError(f"`--experiment-dir` に `..` を含めない: {experiment_dir}")
    parents = directory.parents
    if len(parents) < 4 or parents[1].name != "experiments" or parents[2].name != "runs":
        raise ConfigError(
            f"`--experiment-dir` は runs/experiments/<名前>/v<版> の形のディレクトリを指す"
            "（run と評価の成果物を同じルートディレクトリの runs/ から読むため。D07 §19.1）:"
            f" {experiment_dir}"
        )
    root = parents[3]
    # 途中がリンク（リンク切れを含む）なら、何も作らず何も書かずに `ArtifactAlreadyExists`
    # （終了コード 1。D07 §22.2）。存在の検査（終了コード 2）より先に行う（PR #48 の
    # Codex 第2系列の第2巡。リンク切れは存在しないように見えるため）。
    if not require_plain_experiment_path(root, directory):
        raise ConfigError(f"`--experiment-dir` が実験の版のディレクトリではない: {experiment_dir}")
    try:
        manifest = read_experiment_manifest(directory)
        outcome = read_experiment_outcome(directory)
    except KernelValueError as exc:
        raise ConfigError(f"記録票か結末記録を読めない: {exc}") from exc
    if outcome is not None and outcome.experiment_id != manifest.experiment_id:
        # 別の実験の結末記録を混ぜたレポートは作らない。読込の誤り（終了コード 2。D07 §22.2）。
        raise ConfigError(
            f"{experiment_dir} の結末記録は実験 {outcome.experiment_id} のもので、記録票の"
            f" {manifest.experiment_id} と一致しない"
        )
    if (directory.parent.name, directory.name) != (
        manifest.experiment_name,
        f"v{manifest.experiment_version}",
    ):
        raise ConfigError(
            f"{experiment_dir} の記録票は {manifest.experiment_name} 版"
            f" {manifest.experiment_version} のもので、ディレクトリの名前と版に合わない"
            "（D07 §19.1）"
        )
    if not manifest.is_search:
        written = write_report(directory, root)
        return ExperimentReportOutcome(path=directory / REPORT_FILE, written=written)
    if repo_root is None:
        raise ConfigError(
            f"{experiment_dir} は探索の実験の版のディレクトリである。試行台帳と研究ポリシーの版の"
            "登録簿を読むリポジトリのルートディレクトリを `--repo-root` で指す（D09 §11.4）"
        )
    marker = directory / RETREAT_MARKER_FILE
    if marker.exists() or marker.is_symlink():
        raise ConfigError(
            f"{experiment_dir}: 退避の途中で止まった。同じ版を `experiment run` で再実行すると"
            "回復する（D09 §11.3 の6。レポートは作らない）"
        )
    registry = search_registry(repo_root, manifest)
    try:
        written = write_search_report(
            directory,
            root,
            repo_root=repo_root,
            registry=registry,
            calendar=manifest_calendar(manifest),
            stage_sources=lambda: stage_table_sources(repo_root, manifest),
        )
    except ArtifactAlreadyExists:
        raise
    except KernelValueError as exc:
        # 束縛の照合の R2・R4（同じ世代の記録が食い違う）と、探索の記録が読めない構造の誤りは
        # 読込の誤り（終了コード 2。D09 §10.12.3）。レポートは書いていない。
        raise ConfigError(f"{experiment_dir} の探索の記録を一世代として読めない: {exc}") from exc
    return ExperimentReportOutcome(path=directory / REPORT_FILE, written=written)


def experiment_ledger(*, repo_root: Path, out_base: Path, strategy: str | None) -> list[str]:
    """試行台帳を研究ポリシーの版ごとにまとめた一覧の行（D09 §11.4、`experiment ledger`）。

    台帳を読み（読めなければ `ConfigError`。終了コード 2）、成果物の基点 `out_base` の下の束縛の
    記録と逆照合 L11 を当て（数え直し待ちの版があれば `ConfigError`）、研究ポリシーの版の登録簿の
    ファイル自体を読む（読めなければ `ConfigError`。記録票の版参照の照合はしない）。ファイルは
    書かない。
    """
    contents = read_trial_ledger_file(Path(repo_root) / TRIAL_LEDGER_PATH)
    if isinstance(contents, TrialLedgerReadFailure):
        line = "" if contents.line_number is None else f"・行 {contents.line_number}"
        raise ConfigError(
            f"試行台帳が読めない（{contents.kind.value}{line}: {contents.detail}。D09 §10.12.2）"
        )
    bindings = tuple(
        (path, record.detail if isinstance(record, TrialLedgerReadFailure) else record)
        for path, record in read_ledger_binding_records(Path(out_base))
    )
    pending = unmatched_binding(contents.lines, bindings, None)
    if pending is not None:
        path, reason = pending
        raise ConfigError(
            f"試行台帳が読めない（UNMATCHED_BINDING: {path}: {reason}）。その実験の版は数え直し"
            "待ちである。同じ版を `experiment run` で再実行して数え直す（D09 §10.12.2 の L11。"
            "Q38・Q39）"
        )
    registry = load_research_policy_registry(research_policy_registry_path(Path(repo_root)))
    return ledger_listing(contents, registry, strategy=strategy)


@dataclass(frozen=True, slots=True)
class ReproductionOutcome:
    """`experiment reproduce` の成果（CLI が表示と終了コードに使う）。"""

    report: ReproductionReport
    path: Path
    detail: str


def _original_root(experiment_dir: Path) -> Path | None:
    """実験の版のディレクトリ `<ルートディレクトリ>/runs/experiments/<名前>/v<版>` から元の成果物の
    ルートディレクトリを引く。"""
    resolved = experiment_dir.resolve()
    if len(resolved.parents) < 4:
        return None
    if resolved.parents[1].name != "experiments" or resolved.parents[2].name != "runs":
        return None
    return resolved.parents[3]


def _same_place(left: Path, right: Path) -> bool:
    return left.resolve() == right.resolve()


def reproduce_experiment(
    *,
    experiment_dir: Path,
    snapshots_root: Path,
    out_root: Path,
    repo_root: Path,
    variant_mode: VariantMode = VariantMode.SERIAL,
    notify: Callable[[str], None] | None = None,
    swap_tables_root: Path | None = None,
) -> ReproductionOutcome:
    """記録票と結末記録だけから run と評価をやり直し、判定を書く（D07 §21.2）。

    `swap_tables_root` はスワップの値の版の保存先（省くと `--snapshots` の親の下の
    `swap_tables`。D34 §5.3）。値の版の参照は記録票の実験設定の本文から取る。

    探索の実験は `variant_mode` で実行方法を選ぶ（D26-3 (a)。既定は今の順番）。探索の実験の
    再現は、元の版のディレクトリの実行中の印のロックを取ってからやり直す（D26 仮置き 11）。

    受け取るのは実験の版のディレクトリ・snapshot の基点・出力の基点（と、現在の環境の lock を
    読むリポジトリの位置）だけで、元の実験設定ファイル・戦略ファイルは読まない（D07 §21.1）。
    引数・読込の誤り（結末記録が無い、run が行われていない、記録票・結末記録が読めない、
    `--out` が元の成果物と同じ基点）は `ConfigError` で止め、`reproduction.json` を書かない。
    """
    if not experiment_dir.is_dir():
        raise ConfigError(f"`--experiment-dir` が実験の版のディレクトリではない: {experiment_dir}")
    original = _original_root(experiment_dir)
    if original is not None and (
        _same_place(out_root, original) or _same_place(out_root / "runs", original / "runs")
    ):
        raise ConfigError(
            f"`--out` が元の成果物と同じ基点 {original} を指している。再現は元の `runs/` を"
            " 上書きしないよう、別の基点に書く（D07 §21.2 の手順4）"
        )
    require_absent(
        reproduction_path(out_root),
        remedy="Choose another --out, or move the earlier reproduction away",
    )

    # 手順1: 記録票と結末記録を読み、改変と取り違えを確かめる。
    try:
        manifest = read_experiment_manifest(experiment_dir)
        outcome = read_experiment_outcome(experiment_dir)
    except KernelValueError as exc:
        raise ConfigError(f"記録票か結末記録を読めない: {exc}") from exc
    if manifest.is_search:
        concluded = None if outcome is None else outcome.search
        if concluded is not None and concluded.variants.candidate is None:
            _notify(notify, "この版は候補の組を実行していないので、標準の組だけを再現する")
        if not isinstance(manifest.split, SplitSpec):  # pragma: no cover - 記録票が検査済み
            raise ConfigError(f"{experiment_dir} の記録票は期間分割を持たない")
        split_up = _splits_into_children(variant_mode, manifest.split, notify)
        with execution_lock(experiment_dir) as lock:
            if split_up:
                _notify(
                    notify,
                    "1 つの組の計算を 2 つの子プロセスで並列に再現する（D68 第3.2節）",
                )
            return _reproduce_search(
                experiment_dir=experiment_dir,
                manifest=manifest,
                outcome=outcome,
                snapshots_root=snapshots_root,
                out_root=out_root,
                repo_root=repo_root,
                parallel=(lock, notify) if split_up else None,
                swap_tables_root=_swap_tables_root(snapshots_root, swap_tables_root),
            )
    if outcome is None:
        raise ConfigError(
            f"{experiment_dir} に結末記録が無い。途中で止まった実験には再現する結果が無い"
            "（D07 §21.2 の手順1）"
        )
    if outcome.run_id is None or outcome.result_digest is None:
        raise ConfigError(
            f"{experiment_dir} の結末記録は run と評価を持たない（{outcome.status.value}）。"
            "再現する結果が無い（D07 §21.2 の手順1）"
        )
    expected_run_id = outcome.run_id
    expected_digest = outcome.result_digest

    def report(
        verdict: ReproductionVerdict,
        detail: str,
        observed_run_id: RunId | None = None,
        observed_digest: ContentDigest | None = None,
    ) -> ReproductionOutcome:
        result = ReproductionReport(
            experiment_id=manifest.experiment_id,
            verdict=verdict,
            expected_run_id=expected_run_id,
            observed_run_id=observed_run_id,
            expected_result_digest=expected_digest,
            observed_result_digest=observed_digest,
        )
        path = write_reproduction(
            out_root,
            reproduction_payload(
                result.experiment_id,
                result.verdict.value,
                expected_run_id,
                result.observed_run_id,
                expected_digest,
                result.observed_result_digest,
            ),
        )
        return ReproductionOutcome(report=result, path=path, detail=detail)

    tampered = _tampering(manifest, outcome)
    if tampered is not None:
        return report(ReproductionVerdict.MANIFEST_TAMPERED, tampered)

    # 手順2: 現在の環境を結末記録と比べる（違えば run しない。Q12 決定）。
    current = (code_digest(), lock_digest(repo_root), env_digest())
    recorded = (outcome.code_digest, outcome.lock_digest, outcome.env_digest)
    if current != recorded:
        names = [
            name
            for name, now, then in zip(("code", "lock", "env"), current, recorded, strict=True)
            if now != then
        ]
        return report(
            ReproductionVerdict.ENVIRONMENT_MISMATCH,
            f"the current {', '.join(names)} digest differs from the outcome; not run",
        )

    # 手順3: 記録票の本文から設定を組み立て、ConfigDigest と RunId を確かめる。
    loaded = experiment_v2_from_texts(
        {role: manifest.file(role).text for role in TEXT_ROLES},
        {item.role.removeprefix("symbol:"): item.text for item in manifest.symbol_files()},
        registry=INITIAL_CATALOG,
        metric_set_versions=METRIC_SET_VERSIONS,
    )
    environment = loaded.environment
    plan = _plan_run(
        experiment=loaded.experiment,
        calendar=environment.calendar,
        timeframe_defs=environment.timeframe_defs,
        symbol_specs=environment.symbol_specs,
        snapshots_root=snapshots_root,
        repo_root=repo_root,
        swap_tables_root=swap_tables_root,
    )
    if plan.config_digest != manifest.expected_config_digest or plan.run_id != expected_run_id:
        return report(
            ReproductionVerdict.RUN_ID_MISMATCH,
            "the configuration rebuilt from the manifest does not reach the recorded run; not run",
            observed_run_id=plan.run_id,
        )

    # 手順4: 別の基点で run と評価を行う。
    require_run_directory_absent(out_root, plan.run_id)
    result = _single_run(plan, out_root, replace=False)
    repository = FileSystemResultRepository(root=out_root)
    evaluation = EvaluateRun(evaluation_code_digest=plan.code).evaluate(
        result,
        repository.read_manifest(result.run_id),
        repository,
        manifest.metric_set_version,
        plan.calendar,
    )
    repository.write_evaluation(evaluation, evaluation.rows)

    # 手順5: 記録と比べる。
    observed_digest = evaluation.manifest.result_digest
    verdict = judge_reproduction(
        expected_run_id=expected_run_id,
        observed_run_id=result.run_id,
        expected_result_digest=expected_digest,
        observed_result_digest=observed_digest,
    )
    return report(
        verdict,
        "re-ran in a separate artifacts root and compared run_id and result_digest",
        observed_run_id=result.run_id,
        observed_digest=observed_digest,
    )


def _reproduce_search(
    *,
    experiment_dir: Path,
    manifest: ExperimentManifest,
    outcome: ExperimentOutcome | None,
    snapshots_root: Path,
    out_root: Path,
    repo_root: Path,
    swap_tables_root: Path,
    parallel: tuple[ExecutionLock, Callable[[str], None] | None] | None = None,
) -> ReproductionOutcome:
    """探索の実験の別プロセスでの再現（D07 §21 の 2026-10-21 改訂。D13-25 (a)、仮置き 20、
    実装 PR の仮置き 57）。

    `parallel` を渡すと、実行と同じ分け方（D68 第3.2節）で、計算の段ごとに 2 つの子がやり直して
    照合の行を親へ返す。親は順番の再現と同じ並びの行と、同じ再現の記録を書く。

    手順1（記録票の改変・取り違え）と手順2（環境）は実験全体に 1 回当て、手順3〜5 を独立口座の
    単位・選定・経路の区間ごとに当てる。全体の判定は今の 5 値で、全行が一致すれば `REPRODUCED`
    （終了コード 0）、それ以外は優先順で最初の不一致（終了コード 6）。候補の組を実行していない版は、
    標準の組だけをやり直して照らす（D68 §8 の仮決定 6）。
    """
    if outcome is None:
        raise ConfigError(
            f"{experiment_dir} に結末記録が無い。途中で止まった実験には再現する結果が無い"
            "（D07 §21.2 の手順1）"
        )
    search = outcome.search
    if search is None:
        raise ConfigError(
            f"{experiment_dir} の結末記録は探索の結果を持たない（{outcome.status.value}）。"
            "再現する結果が無い（D07 §21.2 の手順1）"
        )

    def report(
        verdict: ReproductionVerdict, detail: str, rows: tuple[ReproductionRow, ...] = ()
    ) -> ReproductionOutcome:
        path = write_reproduction(
            out_root, search_reproduction_payload(manifest.experiment_id, verdict.value, rows)
        )
        summary = ReproductionReport(
            experiment_id=manifest.experiment_id,
            verdict=verdict,
            expected_run_id=None,
            observed_run_id=None,
            expected_result_digest=None,
            observed_result_digest=None,
        )
        return ReproductionOutcome(report=summary, path=path, detail=detail)

    tampered = _tampering(manifest, outcome)
    if tampered is not None:
        return report(ReproductionVerdict.MANIFEST_TAMPERED, tampered)
    current = (code_digest(), lock_digest(repo_root), env_digest())
    recorded_env = (outcome.code_digest, outcome.lock_digest, outcome.env_digest)
    if current != recorded_env:
        names = [
            name
            for name, now, then in zip(("code", "lock", "env"), current, recorded_env, strict=True)
            if now != then
        ]
        return report(
            ReproductionVerdict.ENVIRONMENT_MISMATCH,
            f"the current {', '.join(names)} digest differs from the outcome; not run",
        )
    loaded = experiment_v2_from_texts(
        {role: manifest.file(role).text for role in TEXT_ROLES},
        {item.role.removeprefix("symbol:"): item.text for item in manifest.symbol_files()},
        registry=INITIAL_CATALOG,
        metric_set_versions=METRIC_SET_VERSIONS,
    )
    parts = _prepare_search(
        loaded=loaded, snapshots_root=snapshots_root, repo_root=repo_root, registry=INITIAL_CATALOG
    )
    prepared = parts.prepared
    if prepared.manifest.trials != manifest.trials:
        return report(
            ReproductionVerdict.RUN_ID_MISMATCH,
            "the trials rebuilt from the manifest do not reach the recorded units; not run",
        )
    rebuilt = replace(prepared, manifest=manifest)
    parts = replace(parts, prepared=rebuilt)

    def recorded_of(variant: Variant, concluded: VariantOutcome) -> RecordedSearch:
        _, runs = read_unit_records(experiment_dir, variant)
        starts, ends = read_path_records(experiment_dir, variant)
        return RecordedSearch(
            runs=runs,
            selections=read_selections(experiment_dir, variant),
            segment_starts=starts,
            segment_ends=ends,
            outcome_selections={item.fold_index: item for item in concluded.selections},
            outcome_path=concluded.path,
        )

    try:
        recorded = search.variants.map(recorded_of)
    except KernelValueError as exc:
        raise ConfigError(f"探索の記録を読めない: {exc}") from exc
    runner: _SearchRunner | None = None
    stages: VariantStages[ReproducedUnit, None, tuple[ReproductionRow, ...]]
    if parallel is None:
        runner, planner = _search_wiring(loaded, parts, out_root, swap_tables_root)
        stages = StagesInOrder(_reproduction_work(parts, runner, planner, dict(recorded.items())))
    else:
        lock, notify = parallel
        children = _StageChildren(
            task=_SearchTask(
                loaded=loaded,
                spec=parts.spec,
                refs=parts.refs,
                snapshots_root=snapshots_root,
                artifacts_root=out_root,
                repo_root=repo_root,
                swap_tables_root=swap_tables_root,
            ),
            prepared=rebuilt,
            lock=lock,
            notify=notify,
            recorded=dict(recorded.items()),
        )
        # 再現は選定記録を書かない（照合の行にする）。
        stages = StagesInTwo(parts=children, record_selection=lambda variant, selection: None)
    rows = reproduce_search(rebuilt, recorded, stages)
    if runner is not None:
        runner.release()
    detail = (
        "re-ran every recorded unit and path segment in a separate artifacts root and compared"
        " run_id, result_digest, the selections and the passed balances"
    )
    if recorded.candidate is None:
        detail += "（候補の組は元の実験で走らせていないので、標準の組だけを照らした）"
    return report(overall_reproduction(rows), detail, rows)


@dataclass(frozen=True, slots=True)
class ReviewRunWiring:
    """採用審査の固定した試行の run の結線（D16 §4.2。R3）。

    `prepared` は記録票の本文から組み立て直した探索の準備（記録票は保存済みのもの）、`runner` は
    記録票に固定した単位の `RunConfig` だけを実行する runner（成果物は `artifacts_root` に書く）。
    """

    prepared: PreparedSearch
    runner: _SearchRunner


def review_run_wiring(
    *,
    manifest: ExperimentManifest,
    snapshots_root: Path,
    repo_root: Path,
    artifacts_root: Path,
    swap_tables_root: Path | None = None,
) -> ReviewRunWiring | str:
    """記録票の本文だけから探索の準備を組み立て直し、固定した試行の run を結線する（D16 §4.2）。

    別プロセスでの再現（`_reproduce_search`）と同じ手順で、元の実験設定ファイルは読まない。試行の
    計画（割当・コンパイルの結果・予測 `ConfigDigest`）が記録票と食い違えば理由の文字列を返す
    （審査はその組の検査を「判定できない」にする。run はしない）。`swap_tables_root` は
    スワップの値の版の保存先（省くと `--snapshots` の親の下の `swap_tables`。D34 §5.3）。
    """
    loaded = experiment_v2_from_texts(
        {role: manifest.file(role).text for role in TEXT_ROLES},
        {item.role.removeprefix("symbol:"): item.text for item in manifest.symbol_files()},
        registry=INITIAL_CATALOG,
        metric_set_versions=METRIC_SET_VERSIONS,
    )
    parts = _prepare_search(
        loaded=loaded, snapshots_root=snapshots_root, repo_root=repo_root, registry=INITIAL_CATALOG
    )
    if parts.prepared.manifest.trials != manifest.trials:
        return "the trials rebuilt from the manifest do not reach the recorded units"
    rebuilt = replace(parts.prepared, manifest=manifest)
    parts = replace(parts, prepared=rebuilt)
    runner, _ = _search_wiring(
        loaded, parts, artifacts_root, _swap_tables_root(snapshots_root, swap_tables_root)
    )
    return ReviewRunWiring(prepared=rebuilt, runner=runner)


def _tampering(manifest: ExperimentManifest, outcome: ExperimentOutcome) -> str | None:
    """手順1 の改変・取り違えの検出（D07 §21.2）。見つからなければ `None`。

    - 結末記録が別の記録票のもの（識別子が違う）。
    - 記録票の本文の改変（本文の SHA-256 が記録された値と違う）。識別子の入力には本文では
      なく SHA-256 が入る（D07 §19.2 の入力 3）ので、本文だけの改変は識別子の再計算では
      見つからない。
    - 記録票の項目の改変（識別子を再計算すると記録された値と違う）。
    """
    if outcome.experiment_id != manifest.experiment_id:
        return (
            f"the outcome belongs to the experiment {outcome.experiment_id}, not to the manifest"
            f" {manifest.experiment_id}"
        )
    altered = sorted(item.role for item in manifest.resolved_files if not item.intact)
    if altered:
        return f"the text of {altered} does not match its recorded SHA-256"
    if recompute_experiment_id(manifest) != manifest.experiment_id:
        return "the experiment id recomputed from the manifest does not match the recorded one"
    return None


def recompute_experiment_id(manifest: ExperimentManifest) -> ExperimentId:
    """保存済みの記録票の中身から識別子を再計算する（D07 §19.2 の「識別の入力」）。

    入力 2（実験設定の値）は記録票の `experiment` の本文を読み込んで作る。読めなければ
    `ConfigError`（`ValueError` 系）を送出する。記録票の保存時の比較（検査 P3）と再現の手順1 が
    使う（記録された識別子をそのまま信じない）。
    """
    values = load_yaml_mapping(
        Path("resolved_files[experiment]"), text=manifest.file("experiment").text
    )
    return experiment_id_of(manifest, values)


# --- 元データの再取得（補充）（D03 §14、D01 §4 v2.9）--------------------------------


def refill_store(refill_root: Path) -> FsRefillStore:
    """補充の保存先の読み書きを組み立てる（D03 §14.11）。`refill_root` は
    `data/raw/market/refill/`。"""
    return FsRefillStore(root=refill_root)


def tick_archive_source() -> DukascopyTickSource:
    """提供元の時間ファイルの取得を組み立てる（D03 §14.3・§14.9）。"""
    return DukascopyTickSource()


def prepare_refill_plan(
    *,
    snapshot_id: str,
    snapshots_root: Path,
    repo_root: Path,
    datasource: DataSourceConfig,
    timeframe_defs: Mapping[str, TimeframeDefinition],
    calendar: TradingCalendar,
    calendar_ref: CalendarRef,
    provider: ProviderRef,
    refill_filter: RefillFilter,
) -> RefillPlan:
    """承認済み snapshot から取得計画を組み立てる（D03 §14.4・§14.10。まだ書かない）。

    manifest を読み、識別子がディレクトリ名と一致し承認済みであることを確かめてから、対象足の
    ある銘柄の原データだけを読む（sha256 と行数を manifest と照合する）。計画の作成と書き出し
    の規則は `marketdata.application.refill_plan` にある。
    """
    require_hex_digest(snapshot_id, "--snapshot")
    store = snapshot_store(snapshots_root)
    manifest = store.read_manifest(snapshot_id)
    if str(manifest.snapshot_id()) != snapshot_id:
        raise MarketDataValueError(
            f"the manifest under {snapshot_id} describes the snapshot {manifest.snapshot_id()};"
            " only a settled and approved snapshot can be the input of a refill plan (D03 §14.4)"
        )
    targets = derive_target_bars(
        manifest, calendar, timeframe_defs, INITIAL_ACCESS_BOUNDARIES, refill_filter
    )
    symbols = {target.series.symbol for target in targets}
    raw_bars = load_raw_bars(
        manifest,
        raw_bar_source(repo_root, datasource.mapping.time_column),
        datasource.mapping,
        timeframe_defs,
        calendar,
        symbols,
    )
    return build_plan(
        manifest=manifest,
        raw_bars=raw_bars,
        calendar=calendar,
        calendar_ref=calendar_ref,
        timeframe_defs=timeframe_defs,
        boundaries=INITIAL_ACCESS_BOUNDARIES,
        provider=provider,
        refill_filter=refill_filter,
    )


class _FinalizeInputs:
    """書き出し（`finalize`）が計画から読むもの（D03 §14.4・§14.7）。

    計画の入力 snapshot の manifest を読み（識別子がディレクトリ名と一致すること）、対象足の
    ある銘柄の原データを読む（sha256 と行数を manifest の `sources` と照合する）。カレンダーは
    計画に記録した正規化内容から組み立て直す。
    """

    def __init__(
        self,
        *,
        snapshots_root: Path,
        repo_root: Path,
        datasource: DataSourceConfig,
        timeframe_defs: Mapping[str, TimeframeDefinition],
    ) -> None:
        self._snapshots_root = snapshots_root
        self._repo_root = repo_root
        self._datasource = datasource
        self._timeframe_defs = timeframe_defs

    def calendar(self, plan: RefillPlan) -> TradingCalendar:
        return calendar_from_ref(plan.calendar)

    def raw_bars(
        self, plan: RefillPlan
    ) -> tuple[tuple[SeriesId, ...], Mapping[SeriesId, Sequence[Bar]]]:
        manifest = snapshot_store(self._snapshots_root).read_manifest(plan.snapshot_id)
        if str(manifest.snapshot_id()) != plan.snapshot_id:
            raise MarketDataValueError(
                f"the manifest under {plan.snapshot_id} describes the snapshot"
                f" {manifest.snapshot_id()}; the plan's input snapshot cannot be read (D03 §14.4)"
            )
        originals = tuple(
            sorted(
                {
                    SeriesId(
                        symbol=record.symbol,
                        timeframe=record.timeframe,
                        basis=record.declared_basis,
                    )
                    for record in manifest.sources
                },
                key=str,
            )
        )
        symbols = {target.series.symbol for target in plan.target_bars}
        bars = load_raw_bars(
            manifest,
            raw_bar_source(self._repo_root, self._datasource.mapping.time_column),
            self._datasource.mapping,
            self._timeframe_defs,
            self.calendar(plan),
            symbols,
        )
        return originals, bars


def finalize_refill_plan(
    *,
    plan_id: str,
    refill_root: Path,
    snapshots_root: Path,
    repo_root: Path,
    datasource: DataSourceConfig,
    timeframe_defs: Mapping[str, TimeframeDefinition],
) -> FinalizeReport:
    """検証して補充分を書き出す（D03 §14.7・§14.11・§14.12 の出来事10・11）。

    規則は `marketdata.application.refill_finalize` にある。ここでは保存先・原データの読込・
    変換コード版・実時計を結線するだけである。
    """
    require_hex_digest(plan_id, "--plan")
    return finalize_plan(
        plan_id,
        store=refill_store(refill_root),
        inputs=_FinalizeInputs(
            snapshots_root=snapshots_root,
            repo_root=repo_root,
            datasource=datasource,
            timeframe_defs=timeframe_defs,
        ),
        boundaries=INITIAL_ACCESS_BOUNDARIES,
        code_version=code_version(),
        clock=now_utc,
    )


def _rule_label(rule: TimeLabelCorrectionRule | None) -> str:
    """補正規則の表示（無ければ「補正なし」）。"""
    if rule is None:
        return "none"
    return f"{rule.rule_id} version {rule.rule_version}"


def load_refills_for_acceptance(
    *,
    refill_dirs: Sequence[Path],
    repo_root: Path,
    snapshots_root: Path,
    correction: TimeLabelCorrectionRule | None = None,
) -> tuple[RefillManifest, ...]:
    """受入れに渡された補充分を検算して manifest を返す（D03 §14.11・§14.11.1 の W5）。

    1. 保存先: 引数のパスをシンボリックリンクを解いて正規化したものが、リポジトリの
       `data/raw/market/refill/<名前>` と一致すること（所定の場所の外へ写したものを受けない）。
    2. 補充分の検算: 完成の印、`plan_id`・`refill_id`（計算し直してディレクトリ名と一致）、
       ファイルの集合と sha256・行数。
    3. 集合の検査: 同じ計画の補充分を 2 つ以上渡していない。各補充分の入力 snapshot が含む
       補充分（補充を重ねた前の補充分）をすべて渡している。
    4. 補正規則の一致（D03 §4 の v1.19「補充分と合わせる受入れ」）: 各補充分の入力 snapshot の
       manifest に記録された時刻ラベルの補正規則（記録が無ければ「補正なし」）が、今回の受入れの
       宣言の補正規則 `correction` と同じである。補充分の対象足は入力 snapshot のラベルで決まって
       いるので、補正の違う原系列と合わせると同じ足を別のラベルで 2 度持つか、補充した足と欠落が
       ずれるためである（`TimeLabelCorrectionFailed`、構造エラー）。

    どれかが合わなければ何も書かずに失敗する。
    """
    expected_root = (repo_root / REFILL_SOURCE_ROOT).resolve()
    store = refill_store(repo_root / REFILL_SOURCE_ROOT)
    manifests: list[RefillManifest] = []
    seen: set[str] = set()
    for directory in refill_dirs:
        resolved = Path(directory).resolve()
        if resolved.parent != expected_root:
            raise RefillStoreInconsistent(
                f"--refill {directory} resolves to {resolved}, which is not directly under the"
                f" refill root {expected_root}; a refill is read only from its own place"
                " (D03 §14.11). Nothing was written"
            )
        name = resolved.name
        try:
            require_hex_digest(name, "--refill directory name")
        except MarketDataValueError as exc:
            raise RefillStoreInconsistent(f"--refill {directory}: {exc} (D03 §14.11)") from exc
        if name in seen:
            raise MarketDataValueError(f"--refill {name} was given twice")
        seen.add(name)
        manifests.append(
            verify_refill_directory(
                name, store.read_refill_manifest(name), store.list_refill_files(name)
            )
        )
    snapshots = snapshot_store(snapshots_root)
    input_sources: dict[str, tuple[str, ...]] = {}
    for manifest in manifests:
        if manifest.snapshot_id in input_sources:
            continue
        try:
            source_manifest = snapshots.read_manifest(manifest.snapshot_id)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # 読めない manifest は入力の構造エラー。渡し漏れ（`RefillChainIncomplete`）は、読めた
            # 記録から欠けた補充分が分かったときだけに使う（D03 v1.17 §14.11。PR #59 の仮置き 10
            # への決定 2026-10-01）。
            raise MarketDataValueError(
                f"the manifest of the input snapshot {manifest.snapshot_id} of the refill"
                f" {manifest.refill_id} cannot be read ({exc}); the input is structurally broken"
                " (D03 §14.11). Nothing was written"
            ) from exc
        if str(source_manifest.snapshot_id()) != manifest.snapshot_id:
            raise MarketDataValueError(
                f"the directory of the input snapshot {manifest.snapshot_id} of the refill"
                f" {manifest.refill_id} holds the manifest of {source_manifest.snapshot_id()};"
                " the input is structurally broken (D03 §3.7.1, §14.11). Nothing was written"
            )
        recorded = correction_rule_of(source_manifest.conversion.time_label_correction)
        if recorded != correction:
            raise TimeLabelCorrectionFailed(
                f"the input snapshot {manifest.snapshot_id} of the refill {manifest.refill_id}"
                f" was accepted with the time-label correction {_rule_label(recorded)}, but this"
                f" acceptance declares {_rule_label(correction)}; a refill is merged only with raw"
                " series corrected the same way (D03 §4 v1.19). Nothing was written"
            )
        input_sources[manifest.snapshot_id] = tuple(
            record.path for record in source_manifest.sources
        )
    require_refill_set(manifests, input_sources)
    return tuple(sorted(manifests, key=lambda item: item.refill_id))
