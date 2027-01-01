"""判断履歴と結果の保存（D06 §9.1、ADR-0027）。

`TraceSink` と `ResultWriter`（`backtest.application.ports`）を実装する。ポート定義は
import せず、構造的に満たす（D01 §2.2 規則7）。保存先は `runs/<run_id>/` で、表形式データは
Parquet、manifest は JSON である。

**平坦化の規則は `backtest.trace.recorder` が持つ**（D06 §9.1 が決めたのは backtest 側の
責務）。ここは受け取った行を `flatten_row` で列の辞書にしてから書くだけで、規則を持たない。
DataFrame はこのモジュールの外へ出さない（D01 §2.2 規則1）。

十進数はすべて**文字列列**として保存する。二進浮動小数へ落とすと再現性が壊れる
（ADR-0012）。
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from dataclasses import fields as dataclass_fields
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any, Final, Protocol

import polars as pl

from odyssey_fx.backtest.domain.account import AccountSpec
from odyssey_fx.backtest.domain.fills import CostKind
from odyssey_fx.backtest.domain.orders import CloseCause, OrderSide
from odyssey_fx.backtest.domain.policies import (
    HierarchyCheckResult,
    ResolutionHierarchy,
    RunConfig,
    RunEndMode,
)
from odyssey_fx.backtest.trace.failed_unit import FailedRunDiagnostics
from odyssey_fx.backtest.trace.hierarchy_summary import (
    HierarchyCheckCount,
    HierarchyLevelSummary,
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
    SeriesCoverageReport,
    config_digest_of,
    config_mapping,
    legacy_config_digest_of,
)
from odyssey_fx.backtest.trace.recorder import (
    TraceTable,
    canonical_text,
    column_kinds,
    column_names,
    flatten_row,
    table_column_kinds,
    table_columns,
)
from odyssey_fx.backtest.trace.result import (
    BacktestResult,
    FinalSummaries,
    HypotheticalCloseLine,
    RunStatus,
    SpreadMaterialCounts,
)
from odyssey_fx.common.canonical import digest, encode
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import AccountId, ExperimentId, PositionId, RunId, SnapshotId
from odyssey_fx.common.money import (
    CurrencyCode,
    Money,
    Price,
    PriceOffset,
    Quantity,
    decimal_from_str,
    kernel_context,
)
from odyssey_fx.common.reason import DataErrorDetail, Reason, ReasonCode
from odyssey_fx.common.refs import (
    CodeDigest,
    CompiledStrategyRef,
    ConfigDigest,
    ContentDigest,
    EnvDigest,
    LockDigest,
    PolicyRef,
    SnapshotRef,
    StrategyRef,
)
from odyssey_fx.common.symbol import Symbol, SymbolSpecRef
from odyssey_fx.common.time import Interval, PhaseRank, PhaseSet, UtcTime
from odyssey_fx.common.timeframe import TimeframeRef

# 読み戻しの検査補助 4 つは `adapters/_decode.py` に、台帳のロックの中身は
# `adapters/_ledger_lock.py` に寄せた（D35 の PR 3-3。ロックは決定 3）。元の名前を別名で残す。
from odyssey_fx.evaluation.adapters._decode import int_of as _int_of
from odyssey_fx.evaluation.adapters._decode import keys as _keys
from odyssey_fx.evaluation.adapters._decode import list_of as _list_of
from odyssey_fx.evaluation.adapters._decode import str_of as _str_of
from odyssey_fx.evaluation.adapters._ledger_lock import lock_text as _lock_text
from odyssey_fx.evaluation.application.evaluate_run import EvaluationReport
from odyssey_fx.evaluation.application.manifest import (
    EvaluationManifest,
    EvaluationTable,
    RunEvaluationId,
    evaluation_row_columns,
    evaluation_table_columns,
)
from odyssey_fx.evaluation.application.ports import (
    ColumnValueKind,
    EvaluationReadFailure,
    ManifestReadFailure,
    ManifestSaveResult,
    ResultReadFailure,
    StoredEvaluation,
    TableReadResult,
    TraceColumnSpec,
    TrialLedgerAppendRefused,
    TrialLedgerContents,
    TrialLedgerReadFailure,
    TrialLedgerRefusal,
)
from odyssey_fx.evaluation.domain.baseline_comparison import (
    COMPARED_METRICS,
    BaselineComparisonReport,
    BaselineKeyView,
    BaselineState,
    ComparedValue,
    DailyComparison,
    FoldComparison,
)
from odyssey_fx.evaluation.domain.deflated_downside import DeflatedDownsideDetail
from odyssey_fx.evaluation.domain.errors import ArtifactAlreadyExists
from odyssey_fx.evaluation.domain.experiment import (
    BaselineComparisonDigest,
    ExperimentManifest,
    ExperimentOutcome,
    ExperimentStatus,
    RegimeDigest,
    ResolvedFile,
    SpreadTableMark,
    TradeDiagnosticsDigest,
    require_experiment_name,
)
from odyssey_fx.evaluation.domain.metrics import (
    AmountValue,
    CategoryCount,
    CategoryKind,
    CountValue,
    DurationValue,
    FillDiagnostic,
    MetricCaveat,
    MetricId,
    MetricKind,
    MetricRecord,
    MetricUnavailableReason,
    MetricValue,
    PriceOffsetValue,
    RatioValue,
    TradeOutcome,
    TradeRecord,
    Unavailable,
)
from odyssey_fx.evaluation.domain.path import (
    PathEnd,
    PathSegmentEnd,
    PathSegmentKey,
    PathSegmentRow,
    PathSegmentStart,
    PathSummary,
    PathSummaryV5,
    PathTradeKind,
    PathTradeTotals,
)
from odyssey_fx.evaluation.domain.policy_basis import (
    FixedComparisonBasis,
    PerSymbolComparisonBasis,
    PerSymbolComparisonBasisV6,
    PerSymbolComparisonBasisV7,
    PerSymbolPolicyBasis,
    PolicyBasis,
    PremiseFile,
    SpreadTableBasis,
    SwapBasis,
    SymbolCosts,
    SymbolCostsV7,
    SymbolSnapshots,
)
from odyssey_fx.evaluation.domain.regimes import (
    FavoredRegimeCheck,
    RegimeDay,
    RegimeDayRow,
    RegimeDirectionRule,
    RegimeLabel,
    RegimeLabelAt,
    RegimeReport,
    RegimeReportStatus,
    RegimeRole,
    RegimeSpec,
    RegimeTableRow,
    RegimeTimeframe,
    RegimeTradeRow,
    RegimeVolatilityRule,
    UnlabeledReason,
)
from odyssey_fx.evaluation.domain.research_policy import (
    ComplexityLimits,
    ComplexityMeasures,
    PolicyCheck,
    PolicyCheckResult,
    PolicyCheckStage,
)
from odyssey_fx.evaluation.domain.search import (
    LEDGER_ENTRY_TYPES,
    AggregateCondition,
    CandidateStatus,
    ChangeKind,
    CombinedVerdict,
    Comparator,
    ComparisonBasis,
    ComparisonBasisV6,
    ConditionOutcome,
    ConditionResult,
    ConditionScope,
    DeflatedDownsideResult,
    DeflatedDownsideRule,
    DeflationMethod,
    EvaluationStandard,
    EvaluationStandardV5,
    EvidenceAxis,
    FoldSelection,
    FoldStatistic,
    FoldVerdict,
    FrequencyAssessment,
    FrequencyClass,
    LedgerResults,
    LedgerRowKind,
    Lineage,
    LineageSource,
    LossConcentrationDetail,
    LossConcentrationResult,
    LossConcentrationRule,
    MetricCondition,
    NeighborConditionResult,
    NeighborFloorRule,
    Neighborhood,
    NeighborInterval,
    ParameterAssignment,
    ParameterAxis,
    PathBoundary,
    PathRule,
    PathRuleV5,
    ProfitabilityAxis,
    ProfitFactorResult,
    ScreeningLedgerResult,
    SearchOutcome,
    SearchPlan,
    SearchPlanKind,
    SearchVerdict,
    SelectionDirection,
    SelectionRule,
    StageLedgerResult,
    StandardPurpose,
    SufficiencyRule,
    SufficiencyShortfall,
    SufficiencyShortfallKind,
    TrialCorrelation,
    TrialLedgerBinding,
    TrialLedgerDefect,
    TrialLedgerEntry,
    TrialLedgerEntryV3,
    TrialLedgerEntryV5,
    TrialLedgerEvent,
    TrialLedgerLine,
    TrialPhase,
    TrialPlan,
    TrialRunRecord,
    TrialStartRecord,
    TrialStatus,
    TrialUnitKey,
    ValidationRule,
    ValidationRuleV5,
    VariantLedgerResult,
    VariantOutcome,
    last_digest,
    ledger_basis_type,
    ledger_defect,
    ledger_line_digest,
)
from odyssey_fx.evaluation.domain.splits import (
    FinalHoldoutSpec,
    Fold,
    PartialFold,
    SplitKind,
    SplitSpec,
    SplitStandard,
    SplitWindow,
)
from odyssey_fx.evaluation.domain.status import (
    CheckOutcome,
    ConsistencyCheckResult,
    EvaluationStatus,
)
from odyssey_fx.evaluation.domain.trade_diagnostics import (
    CostComparison,
    CostRow,
    CostRowKind,
    RUnavailableReason,
    TradeDiagnosticRow,
    TradeDiagnosticsReport,
    TradeDiagnosticsStatus,
    fields_absent_in_schema,
    trade_diagnostics_digest,
)
from odyssey_fx.evaluation.domain.trade_excursions import (
    ExcursionDiagnostics,
    ExcursionGroup,
    ExcursionSegment,
    ExcursionStatus,
    ExcursionTables,
    PostEntryMove,
    PostEntrySegment,
    PostEntryStatus,
    TradeExcursionRow,
)
from odyssey_fx.evaluation.domain.trade_funnel import (
    ConditionCount,
    ConditionCounts,
    FunnelDiagnostics,
    FunnelStatus,
    KeyCount,
)
from odyssey_fx.evaluation.domain.trade_segments import (
    SegmentDiagnostics,
    SegmentKind,
    SegmentRow,
    SegmentStatus,
    SegmentTable,
    TradeSegmentRow,
    TradingSession,
    TradingWeekday,
)
from odyssey_fx.evaluation.domain.trade_widths import (
    TradeWidthResult,
    TradeWidthRow,
    WidthCondition,
    WidthDiagnostics,
    WidthOutcome,
    WidthRow,
    WidthStatus,
)
from odyssey_fx.evaluation.domain.variant import VARIANTS, Paired, RunVariants, Variant
from odyssey_fx.marketdata.domain.access import AccessClass
from odyssey_fx.marketdata.domain.bar import BarKey
from odyssey_fx.marketdata.domain.final_grant import GrantedRead
from odyssey_fx.marketdata.domain.integrity import (
    CheckKind,
    CheckResult,
    IntegrityReport,
    Severity,
)
from odyssey_fx.marketdata.domain.series import PriceBasis, SeriesId
from odyssey_fx.marketdata.domain.snapshot import PartitionId, SourceFile
from odyssey_fx.marketdata.domain.spread_table import SpreadTableRef
from odyssey_fx.marketdata.domain.swap_table import SwapTableRef
from odyssey_fx.marketdata.domain.time_rule import TimeRuleTableRef, TimeRuleVariant
from odyssey_fx.strategy.declarations.specs import (
    BoolValue,
    FloatValue,
    IntValue,
    ParameterValue,
    StrValue,
)

__all__ = [
    "EXPERIMENT_MANIFEST_FILE",
    "EXPERIMENT_OUTCOME_FILE",
    "LEDGER_BINDING_FILE",
    "REGIMES_FILE_PREFIX",
    "TRADE_DIAGNOSTICS_FILE_PREFIX",
    "REPORT_FILE",
    "REPRODUCTION_FILE",
    "RETREAT_MARKER_FILE",
    "SEARCH_DIRECTORY",
    "TRIAL_LEDGER_LOCK_PATH",
    "TRIAL_LEDGER_PATH",
    "TRIAL_METRICS_TABLE",
    "TRIAL_UNITS_TABLE",
    "UNITS_DIRECTORY",
    "UNIT_NAME",
    "FileSystemExperimentStore",
    "FileSystemResultRepository",
    "FAILED_UNIT_FILE",
    "FileSystemResultWriter",
    "FileSystemTraceSink",
    "TrialLedgerPlace",
    "create_artifact_directory",
    "ensure_experiment_directory",
    "evaluation_directory",
    "experiment_directory",
    "experiment_manifest_from_payload",
    "experiment_manifest_payload",
    "experiment_outcome_from_payload",
    "experiment_outcome_payload",
    "append_trial_ledger_file",
    "keep_previous_records",
    "keep_previous_report",
    "keep_previous_search_records",
    "BASELINE_COMPARISON_FILE_PREFIX",
    "baseline_comparison_name",
    "read_baseline_comparison",
    "read_regime_report",
    "read_trade_diagnostics",
    "trade_diagnostics_name",
    "regimes_name",
    "ledger_bytes_with",
    "ledger_entry_of",
    "ledger_line_bytes",
    "manifest_from_payload",
    "next_kept_number",
    "read_experiment_manifest",
    "read_experiment_outcome",
    "read_ledger_binding",
    "read_ledger_binding_records",
    "read_selections",
    "parse_trial_ledger_bytes",
    "read_trial_ledger_file",
    "read_trial_metrics",
    "read_unit_records",
    "replaced_manifest_name",
    "reproduction_path",
    "reproduction_payload",
    "require_absent",
    "require_plain_experiment_path",
    "require_run_directory_absent",
    "reserve_run_directory",
    "result_from_payload",
    "run_directory",
    "search_directory",
    "trial_units_rows",
    "unit_name",
    "unit_of_name",
    "write_new_file",
    "write_reproduction",
]

#: 記録票・結末記録を読めなかったときの例外（形の違い・項目の欠け・JSON の壊れ）。
_READ_ERRORS = (ValueError, KeyError, TypeError, AttributeError, ArithmeticError)


def run_directory(root: Path, run_id: object) -> Path:
    """`runs/<run_id>/`（ADR-0027）。"""
    return Path(root) / "runs" / str(run_id)


def _columns(
    rows: Sequence[Mapping[str, object]], declared: Sequence[str]
) -> dict[str, list[object]]:
    """行の並びを保ったまま、列ごとの値へ組み替える。

    行ごとに列が欠けることは無い（平坦化の規則が「その行の変種に無い列は `None`」と定めて
    いる）。**行が1件も無い表でも列は落とさない**。取引が1件も無かった正常な run と、必須の
    列を欠いた壊れた表とを読む側が区別できなくなるためである。
    """
    names: list[str] = list(declared)
    for row in rows:
        for name in row:
            if name not in names:
                names.append(name)
    return {name: [row.get(name) for row in rows] for name in names}


def _already_exists(directory: Path, remedy: str) -> ArtifactAlreadyExists:
    """書き出し先が既にあることの例外（R4）。文言は検査の場所によらず1つにする。"""
    return ArtifactAlreadyExists(
        f"{directory} already exists; artifacts are never overwritten, and nothing was"
        f" written. {remedy} (R4)"
    )


def require_absent(directory: Path, *, remedy: str) -> None:
    """書き出し先がまだ無いことを確かめる（R4。作らない）。

    書き出しより前に、無駄な計算を始める前に止めたいときに使う。作ること自体で確かめる
    `create_artifact_directory` の代わりにはならない（確かめた後に別の実行が作る隙間が
    残る）ので、書き出しの直前には必ずそちらを通す。壊れたシンボリックリンクも「ある」と
    数える。
    """
    if directory.exists() or directory.is_symlink():
        raise _already_exists(directory, remedy)


def _nearest_existing(path: Path) -> Path | None:
    """`path` とその祖先のうち、最初に「ある」もの（リンクは辿らずに判定）。無ければ None。"""
    for candidate in (path, *path.parents):
        if candidate.is_symlink() or candidate.exists():
            return candidate
    return None


def _require_root_is_directory(base: Path) -> None:
    """成果物のルートディレクトリ（`runs/`）と、それが無いときはその最も近い既存の祖先（`--out`
    など）が、（リンクの先が）ディレクトリでなければならない。

    ルートディレクトリは利用者が指す保存先の一部なので、別ディスクへのリンクでもよい（D06 §9.1、
    2026-09-28 の人間の決定）。ただし通常ファイルや先の無いリンクなら、その下に成果物は
    書けない。ルートディレクトリがまだ無いときは、ルートディレクトリを作るときに通る最初の既存の
    祖先を同じ条件で見る（`--out` そのものが通常ファイルなら、ルートディレクトリの作成が失敗する）。
    ここで型付きに止めないと、実行前の検査は子の保存先を「無い」と判定して run を最後まで実行し、
    書き出しで未捕捉の例外になる（D06 §10.6）。
    """
    existing = _nearest_existing(base)
    if existing is not None and not existing.is_dir():
        raise _root_not_a_directory(existing)


def _root_not_a_directory(path: Path) -> ArtifactAlreadyExists:
    return ArtifactAlreadyExists(
        f"{path} exists but is not a directory (or links to none); artifacts are written"
        " only under a directory, and nothing was written. Move or delete it first"
        " (D06 §9.1, R4)"
    )


def _make_root(base: Path) -> None:
    """成果物のルートディレクトリを（無ければ祖先ごと）作る。作れなければ型付きで失敗する。

    種類は `_require_root_is_directory` で先に見ているが、確かめた後に別のプロセスが
    祖先へファイルを置いた場合も未捕捉の例外にはしない。
    """
    _require_root_is_directory(base)
    try:
        base.mkdir(parents=True, exist_ok=True)
    except (FileExistsError, NotADirectoryError) as error:
        raise _root_not_a_directory(_nearest_existing(base) or base) from error


def _make_plain_parents(base: Path, directory: Path, error: ArtifactAlreadyExists) -> None:
    """`base` から `directory` の親までの要素を、リンクでない実ディレクトリとして用意する。

    `base`（成果物のルートディレクトリ `runs/`。利用者が指す保存先の一部で、別ディスクへのリンク
    でもよい。D06 §9.1、2026-09-28 の人間の決定）そのものは検査しない。その下の要素
    （`<run_id>`・`eval` など）がリンクや別の種類なら、リンク先やルートディレクトリの外に成果物が
    書かれるので、何も作らずに `error` で失敗する。無い要素は作る。
    """
    relative = directory.relative_to(base)
    current = base
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            raise error
    current = base
    for part in relative.parts[:-1]:
        current = current / part
        current.mkdir(exist_ok=True)


def create_artifact_directory(directory: Path, *, base: Path, remedy: str) -> Path:
    """成果物の書き出し先を新しく作る（R4。D06 §9.1、D07 §8.2）。

    成果物の書き込みは「**存在すれば、何も書かずに失敗する**」。空のディレクトリでも、
    前の実行が途中で落ちて残した書きかけのディレクトリでも同じに扱う。中身を見て
    「書きかけなら続きを書く」とすると、新旧の成果物が混ざる。

    確かめてから作ると、確かめた後に別の実行が同じディレクトリを作る隙間が残るので、
    **作ること自体で確かめる**（既にあれば作成が失敗する）。
    `base` から `directory` の親までの要素は、リンクでない実ディレクトリでなければ
    ならない（無ければ作る）。`base` そのものは利用者が指す場所なので検査しない。
    `remedy` は利用者が取れる手当て（置換の指示、または人間による移動・削除）の説明。
    """
    _make_root(base)
    _make_plain_parents(
        base,
        directory,
        ArtifactAlreadyExists(
            f"a directory between {base} and {directory} is a symbolic link or not a"
            " directory; artifacts are never written through links, and nothing was written."
            " Replace it with a plain directory first (R4)"
        ),
    )
    try:
        directory.mkdir()
    except FileExistsError:
        raise _already_exists(directory, remedy) from None
    return directory


#: run の成果物が既にあるときの手当て（ADR-0006。置換の指示を持つのは run だけ）。
_RUN_REMEDY = (
    "It already holds artifacts for this run (re-running the same complete input produces"
    " the same RunId), or was left by an earlier attempt that stopped halfway."
    " Pass replace=True (`odyssey-fx run --replace`) to replace it; the previous manifest"
    " is kept as manifest.replaced.<NNN>.json, one file per replacement (ADR-0006)"
)

#: 置換で残した旧 manifest の名前（世代番号は 001 から欠番なく増える。D06 §9.3）。
#: 番号の無い `manifest.replaced.json` は v1.12 より前の置換が残したもので、消さずに残す。
_REPLACED_MANIFEST = re.compile(r"manifest\.replaced(?:\.(\d{3,}))?\.json")

#: 世代の候補として数える名前の接頭辞と、世代に数えない旧形式の名前。
_REPLACED_PREFIX = "manifest.replaced"
_LEGACY_REPLACED_MANIFEST = "manifest.replaced.json"


def replaced_manifest_name(generation: int) -> str:
    """置換の第 `generation` 世代で残す旧 manifest の名前（D06 §9.3）。"""
    if generation < 1:
        raise KernelValueError(f"replacement generations start at 1, got {generation}")
    return f"manifest.replaced.{generation:03d}.json"


def _kept_generations(directory: Path) -> int:
    """置換で残した旧 manifest の世代が 001 から欠番なく並ぶことを確かめ、その数を返す。

    **置換の手順の先頭で、現在の manifest の有無に依らず必ず1回行う**（D06 §9.3）。
    manifest の無い書きかけの run でも、欠番のある並びの上に置換を重ねない。

    `manifest.replaced` で始まる名前は、正しい世代名でなくても（`01`・`abc` など）すべて
    世代の候補として数える。正規の名前だけを数えると、表記の崩れた旧 manifest が並びの
    検査をすり抜けて、そのあと消されてしまう。番号の無い旧形式 `manifest.replaced.json`
    だけは世代に数えず、消さずに残す。
    """
    kept = sorted(
        path.name
        for path in directory.iterdir()
        if path.name.startswith(_REPLACED_PREFIX) and path.name != _LEGACY_REPLACED_MANIFEST
    )
    expected = sorted(replaced_manifest_name(number) for number in range(1, len(kept) + 1))
    if kept != expected:
        # 欠番・重複表記（`0001` など）のある並びに次の世代を足すと、壊れた履歴のまま
        # 置換が成功する。**何も作らず何も消さずに**止める。
        raise ArtifactAlreadyExists(
            f"{directory} keeps replaced manifests {kept}, which do not run from 001 without"
            " gaps; nothing was replaced. Restore that order before replacing again"
            " (D06 §9.3, R4)"
        )
    return len(kept)


def _require_plain_entries(directory: Path) -> None:
    """置換が読む・残す・消す・畳む項目が、想定した種類の本物であることを確かめる（D06 §9.3）。

    置換の手順の先頭で、何かを作る・消す前に1回行う。**run ディレクトリ直下のすべての項目**
    を見る（名前を知っている項目だけを見ると、知らない名前の穴が毎回1つずつ残る）。
    許すのは、リンクでない通常のファイル（旧 manifest・残した世代・番号の無い旧形式
    `manifest.replaced.json`・19表の Parquet・`result.json` など、置換が残すか消すもの）と、
    リンクでないディレクトリの評価の成果物（`eval`。置換が畳むもの）だけである。
    それ以外（リンク、`eval` 以外のディレクトリ、その他の種類）が1つでもあれば、何も作らず
    何も消さずに失敗する。受け入れると、実体の無い世代を残したり、リンク先を消したり畳んだり、
    途中で書き込みが失敗して新旧の成果物が混ざった run が残る。
    """
    for path in sorted(directory.iterdir()):
        if path.is_symlink():
            plain, kind = False, "a regular file or the eval directory"
        elif path.name == _EVALUATION_DIRECTORY:
            plain, kind = path.is_dir(), "a directory"
        else:
            plain, kind = path.is_file(), "a regular file"
        if not plain:
            raise ArtifactAlreadyExists(
                f"{path} must be {kind} that is not a symbolic link; nothing was replaced."
                " Move or delete it first (D06 §9.3, R4)"
            )


def _keep_replaced_manifest(directory: Path, previous: Path, generation: int) -> Path:
    """旧 manifest を第 `generation` 世代の名前で残す（ADR-0006、D06 §9.3、R4）。

    世代の並びは `_kept_generations` が先に確かめている。その名前のファイルが既にあるのは、
    確かめた後に別の置換が作ったときだけで（同じ run の同時置換は設計の対象外）、
    **そのときも上書きせずに失敗する**。作成と存在の確認は排他的な作成1回で行う。
    """
    target = directory / replaced_manifest_name(generation)
    content = previous.read_text(encoding="utf-8")
    try:
        with target.open("x", encoding="utf-8") as handle:
            handle.write(content)
    except FileExistsError:
        raise ArtifactAlreadyExists(
            f"{target} already exists; the manifests kept by earlier replacements are never"
            " overwritten, and nothing was replaced. The kept generations are expected to run"
            " from 001 without gaps; restore that order before replacing again"
            " (D06 §9.3, R4)"
        ) from None
    return target


#: 評価の成果物が既にあるときの手当て（評価は置換の指示を持たない。D07 §8.2）。
_EVALUATION_REMEDY = (
    "Evaluations are never replaced; move or delete that directory first if this"
    " evaluation should be written again (D07 §8.2)"
)


def require_run_directory_absent(root: Path, run_id: object) -> None:
    """run を始める前に、`runs/<run_id>/` がまだ無いことを確かめる（D06 §10.6、R4）。

    run の識別子は実行前に決まるので、実行してから書き出しで失敗するより先に止める。
    置換を指示した run では呼ばない。書き出しの直前の確保（`reserve_run_directory`）は
    これとは別にもう一度行う。
    """
    _require_root_is_directory(Path(root) / "runs")
    require_absent(run_directory(root, run_id), remedy=_RUN_REMEDY)


def reserve_run_directory(root: Path, run_id: object, *, replace: bool = False) -> Path:
    """成果物の保存先を確保する（ADR-0006、D06 §9.1、R4）。

    同じ完全入力の再実行は同じ `RunId` になるので、`runs/<run_id>/` が既にあることは
    ふつうに起こる。**既定は「存在すれば、何も書かずに失敗する」**（R4。空のディレクトリ
    でも失敗する）。置換は明示的な指示があるときだけ行い、置換したときも**旧 manifest を
    記録に残す**（ADR-0006）。

    途中まで書いたところで失敗すると新旧の表が混ざるので、書き始める前にここで判断する。
    """
    directory = run_directory(root, run_id)
    # ルートディレクトリの種類は置換の有無に依らず先に見る（置換経路で未捕捉の例外にしない）。
    _require_root_is_directory(Path(root) / "runs")
    if not replace:
        return create_artifact_directory(directory, base=Path(root) / "runs", remedy=_RUN_REMEDY)
    if directory.is_symlink():
        # 置換はリンクを辿らない。辿ると、リンク先（別の run やルートディレクトリの外）を
        # 消してしまう。
        raise ArtifactAlreadyExists(
            f"{directory} is a symbolic link; a replacement never follows links, and nothing"
            " was replaced. Remove the link first (D06 §9.3, R4)"
        )
    if directory.exists() and not directory.is_dir():
        # ディレクトリでないもの（ファイルなど）は置換の対象にしない。
        raise ArtifactAlreadyExists(
            f"{directory} exists but is not a directory; nothing was replaced. Move or delete"
            " it first (D06 §9.3, R4)"
        )
    existing = sorted(directory.glob("*")) if directory.exists() else []
    if existing:
        # 何かを作る・消す前に、残した世代の並びを1回だけ確かめる（現在の manifest の
        # 有無に依らない。D06 §9.3）。
        _require_plain_entries(directory)
        generations = _kept_generations(directory)
        previous = directory / "manifest.json"
        if previous.exists():
            # 置換しても旧成果物の manifest は記録に残す（ADR-0006）。**世代ごとに別名で
            # 残し、既存の世代は上書きしない**（D06 §9.3、R4）。消す前に残すので、残せな
            # ければ何も消さずに失敗する。
            _keep_replaced_manifest(directory, previous, generations + 1)
        for path in existing:
            if path.is_file() and not _REPLACED_MANIFEST.fullmatch(path.name):
                path.unlink()
            elif path.is_dir() and path.name == _EVALUATION_DIRECTORY:
                # **評価の成果物も一緒に畳む**。判断履歴だけを書き直すと、同じ実行の
                # 識別子の下に「前の判断履歴から作った指標」と「新しい判断履歴」が並ぶ。
                # 置換を頼むのは成果物が壊れているときなので、古い指標が信用できる値として
                # 残るのがいちばん危うい（ADR-0006）。
                shutil.rmtree(path)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


@dataclass(slots=True)
class FileSystemTraceSink:
    """19表を `runs/<run_id>/<TABLE>.parquet` へ書く（D06 §9.1・§9.2）。

    最初の書き出しの前に保存先を確保し、書き出し先が既にあれば何も書かずに失敗する
    （ADR-0006、R4）。
    """

    root: Path
    run_id: object
    replace: bool = False
    #: 保存先を確保したかどうか。run のはじめに1度だけ検査するための覚えで、
    #: 書き出し口の同一性には関わらない。
    _reserved: bool = field(default=False, repr=False, compare=False)

    def write(self, table: TraceTable, rows: tuple[object, ...]) -> None:
        """1つの表を書き出す。書き出し専用で、検索元にはならない。

        **全行が `run_id` を持つ**（上位設計書 §4.7.15）。連番 ID は run 内でのみ一意なので、
        永続参照は `(run_id, ID)` の組になる。行そのものが `run_id` を持たない表でも、
        ここで必ず列として足す。
        """
        if not self._reserved:
            reserve_run_directory(self.root, self.run_id, replace=self.replace)
            self._reserved = True
        directory = run_directory(self.root, self.run_id)
        run_id = str(self.run_id)
        kinds = table_column_kinds(table)
        # 全部の行を一度に列の辞書へ開くと、行そのものの数倍のメモリが要る（D67 第3.2節の 2）。
        frames = []
        for start in range(0, max(len(rows), 1), _TRACE_ROWS):  # 0 行の表も 1 回は通す
            chunk = rows[start : start + _TRACE_ROWS]
            columns = _columns(
                [{"run_id": run_id, **flatten_row(row)} for row in chunk], table_columns(table)
            )
            frames.append(
                pl.DataFrame(
                    columns,
                    schema={name: _dtype_of(kinds.get(name, "string")) for name in columns},
                    strict=False,
                )
            )
        # つながずに書くと、大きい表でファイルのバイト列が変わる。
        frame = pl.concat(frames, how="diagonal", rechunk=True)
        frame.write_parquet(directory / f"{table.value}.parquet")


#: 確定単位の検査に落ちた run の失敗診断の名前（D06 §4.4。番号は 001 から）。
FAILED_UNIT_FILE: Final = re.compile(r"failed_unit\.\d{3,}\.json")

#: 判断履歴の表を書くとき、一度に列へ開く行の数。
_TRACE_ROWS: Final = 5_000

#: 列の物理的な型（`backtest.trace.recorder` が宣言した名前から引く）。
_DTYPES: Mapping[str, pl.DataType] = {
    "string": pl.String(),
    "int": pl.Int64(),
    "bool": pl.Boolean(),
    "list": pl.List(pl.String()),
}


def _dtype_of(kind: str) -> pl.DataType:
    """宣言された型に対応する物理的な型。

    行の有無で型が変わらないよう、**推論せず宣言に従う**。十進数は文字列で保存する決まり
    なので（ADR-0012）、実際に文字列以外になるのは整数・真偽・`list` の列だけである。
    """
    return _DTYPES.get(kind, pl.String())


@dataclass(frozen=True, slots=True)
class FileSystemResultWriter:
    """run manifest と結果 DTO を JSON で書く（ADR-0027）。"""

    root: Path

    def write(self, result: BacktestResult, manifest: RunManifest) -> None:
        """`manifest.json` と `result.json` を書き出す。

        保存先の確保（既存成果物の検査）は判断履歴の書き出し口が run のはじめに行う
        （ADR-0006）。ここで作り直すと、同じ run の途中でもう一度検査することになる。
        """
        directory = run_directory(self.root, manifest.run_id)
        directory.mkdir(parents=True, exist_ok=True)
        manifest_payload = _manifest_payload(manifest)
        (directory / "manifest.json").write_text(
            json.dumps(manifest_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        # 能力検査の結果は manifest と結果の両方に入れる（D06 §9.4）。両方が同じ報告
        # （同じオブジェクト）なら、manifest 用に作った正規化エンコードの文字列をそのまま結果にも
        # 使う（D26 §2.1 の 1）。別の報告なら従来どおり結果の側でも作る。
        capability = (
            manifest_payload["capability_report"]
            if result.capability_report is manifest.capability_report
            else None
        )
        (directory / "result.json").write_text(
            json.dumps(_result_payload(result, capability), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def write_failed_unit(self, diagnostics: FailedRunDiagnostics) -> str:
        """`runs/<run_id>/failed_unit.<NNN>.json` を新しく書く（D06 §4.4）。

        前からある成果物（置換を指示した run の旧い成果物、前の失敗診断）は消さず、上書きもしない。
        書けなければ、ここで作った空のディレクトリを残さない（残すと、同じ run の再実行が
        「成果物が既にある」で止まる）。
        """
        text = _json_text(_failed_unit_payload(diagnostics))
        base = Path(self.root) / "runs"
        directory = run_directory(self.root, diagnostics.run_id)
        created = not directory.exists()
        _ensure_plain_directory(base, directory)
        number = 1
        try:
            while True:
                name = f"failed_unit.{number:03d}.json"
                try:
                    write_new_file(directory / name, text)
                except FileExistsError:
                    number += 1
                    continue
                return (Path("runs") / directory.name / name).as_posix()
        except BaseException:
            if created:
                with contextlib.suppress(OSError):
                    directory.rmdir()
            raise


def _failed_unit_payload(diagnostics: FailedRunDiagnostics) -> dict[str, Any]:
    """失敗診断の JSON（D06 §4.4）。台帳の中身は、判断履歴の表と同じ列の名前と書き方にする。"""
    payload: dict[str, Any] = {
        "schema_version": 1,
        "run_id": str(diagnostics.run_id),
        "config_digest": diagnostics.config_digest.digest.hex,
        "code_digest": diagnostics.code_digest.digest.hex,
        "lock_digest": diagnostics.lock_digest.digest.hex,
        "env_digest": diagnostics.env_digest.digest.hex,
        "git_commit": diagnostics.git_commit,
        "git_dirty": diagnostics.git_dirty,
        "commit_unit": diagnostics.unit.value,
        "error_type": diagnostics.error_type,
        "error_frames": list(diagnostics.error_frames),
        # 真なら、封印の期間を読みうる run なので、下の 3 項目（値の入りうる物）を書いていない。
        "values_withheld": diagnostics.details is None,
    }
    failure = diagnostics.details
    if failure is None or diagnostics.run_interval is None:
        return payload
    ledger = failure.ledger

    def rows(items: Mapping[Any, object]) -> list[dict[str, object]]:
        return [
            flatten_row(item) for _, item in sorted(items.items(), key=lambda pair: pair[0].seq)
        ]

    return {
        **payload,
        "run_interval": _interval_payload(diagnostics.run_interval),
        "failure": {
            "at": flatten_row(failure.at),
            "error_message": str(failure.error),
            "run_failure": (
                None
                if failure.run_failure is None
                else {
                    "code": failure.run_failure.code.value,
                    "detail": (
                        None
                        if failure.run_failure.detail is None
                        else canonical_text(failure.run_failure.detail)
                    ),
                }
            ),
        },
        "state_before": {
            "account_id": str(ledger.account_id),
            "balance": flatten_row(ledger.balance),
            "last_equity": flatten_row(failure.last_equity),
            "last_snapshot_at": (
                None if failure.last_snapshot_at is None else flatten_row(failure.last_snapshot_at)
            ),
            "swap_accrued": {
                str(position_id): flatten_row(amount)
                for position_id, amount in sorted(
                    failure.swap_accrued.items(), key=lambda pair: pair[0].seq
                )
            },
            "orders": rows(ledger.orders),
            "order_states": rows(ledger.order_states),
            "positions": rows(ledger.positions),
            "allocations": rows(ledger.allocations),
            "reservations": rows(ledger.reservations),
            "reservation_states": rows(ledger.reservation_states),
            "processed_event_ids": [
                str(item) for item in sorted(ledger.processed_event_ids, key=lambda i: i.seq)
            ],
        },
    }


def _failed_units(directory: Path) -> list[str]:
    """run のディレクトリにある失敗診断のファイルの名前（番号の順）。"""
    if directory.is_symlink() or not directory.is_dir():
        return []
    names = [path.name for path in directory.iterdir() if FAILED_UNIT_FILE.fullmatch(path.name)]
    return sorted(names, key=lambda name: (len(name), name))


def _missing_detail(directory: Path) -> str:
    """run manifest・結果が無い理由の書き添え（失敗診断があるときだけ。D06 §4.4）。"""
    names = _failed_units(directory)
    if not names:
        return ""
    return f"; the run stopped at a failed commit unit, see {names[-1]} (D06 §4.4)"


#: 失敗した run の理由の種類（run manifest の `reason_kind`）のうち、換算が原因の物の頭。後ろは
#: `backtest.portfolio.conversion.ConversionFailure` の値（D06 §9.3 の 2027-01-01 の注記）。
CONVERSION_REASON_PREFIX = "CONVERSION_"
#: 換算のほかの原因。
OTHER_REASON_KIND = "OTHER"
#: 換算の失敗の理由の文の頭（`backtest.engine.loop` の `_conversion_reason`）。
_CONVERSION_CAUSE = re.compile(r"conversion ([A-Z_]+): ")


def _reason_kind(manifest: RunManifest) -> str:
    """データの誤りで失敗した run の理由の種類（換算の種類か `OTHER`。時刻・長さは含まない）。"""
    detail = None if manifest.reason is None else manifest.reason.detail
    cause = detail.cause if isinstance(detail, DataErrorDetail) else ""
    found = _CONVERSION_CAUSE.match(cause)
    return OTHER_REASON_KIND if found is None else f"{CONVERSION_REASON_PREFIX}{found.group(1)}"


def _manifest_payload(manifest: RunManifest) -> dict[str, Any]:
    """run manifest の7群を JSON へ落とす（D06 §9.3）。

    入れ子のレコードは D02 §9.3 の正規化エンコード文字列にし、外部ツールが同じ文字列から
    ダイジェストを再計算できるようにする。
    """
    payload: dict[str, Any] = {
        "run_id": str(manifest.run_id),
        "config_digest": str(manifest.config_digest.digest),
        "code_digest": manifest.code_digest.digest.hex,
        "lock_digest": manifest.lock_digest.digest.hex,
        "env_digest": manifest.env_digest.digest.hex,
        "git_commit": manifest.git_commit,
        "git_dirty": manifest.git_dirty,
        # 封印の並びは空でないときだけ書く（D06 v1.18 案 §9.3 の 4、仮置き R4b-5）。
        "config": canonical_text(config_mapping(manifest.config)),
        "phases": [{"rank": phase.rank, "name": phase.name} for phase in manifest.phases.ordered()],
        "id_allocator_snapshot": dict(manifest.id_allocator_snapshot),
        "symbol_spec_ref": canonical_text(manifest.symbol_spec_ref),
        "calendar_ref": manifest.calendar_ref,
        "timeframe_def_refs": [str(ref) for ref in manifest.timeframe_def_refs],
        "resolution_hierarchy": [str(level) for level in manifest.resolution_hierarchy.levels],
        "unresolved_intrabar_count": manifest.unresolved_intrabar_count,
        "unresolved_intrabar_ratio": str(manifest.unresolved_intrabar_ratio),
        "swap_modeled": manifest.swap_modeled,
        "capability_report": _capability_payload(manifest.capability_report),
        "status": manifest.status,
        "reason": None if manifest.reason is None else manifest.reason.code.value,
        "warnings": list(manifest.warnings),
        # MT5 経路の入力群と「再開」群（D06 §18.10）。HistData の経路では表の参照が null で、
        # 件数は 0（表の形を経路で変えない）。
        "time_rule_table_ref": None
        if manifest.time_rule_table_ref is None
        else dict(manifest.time_rule_table_ref.payload()),
        "resumption_counts": _resumption_payload(manifest.resumption_counts),
    }
    if manifest.status == RunStatus.FAILED_DATA_ERROR.value:
        # データの誤りで失敗した run だけが書く（ほかの run の manifest の形は変えない）。
        payload["reason_kind"] = _reason_kind(manifest)
    return payload


_RESUMPTION_KEYS = (
    "resumptions",
    "stop_gap_fills",
    "take_profit_gap_fills",
    "deferred_fills",
    "expired_in_unrecorded",
    "history_resets",
)


def _resumption_payload(counts: ResumptionCounts) -> dict[str, int]:
    return {key: getattr(counts, key) for key in _RESUMPTION_KEYS}


def _resumption_of(payload: Mapping[str, Any] | None) -> ResumptionCounts:
    if payload is None:
        return ResumptionCounts()
    return ResumptionCounts(**{key: int(payload[key]) for key in _RESUMPTION_KEYS})


def _table_ref_of(payload: Mapping[str, Any] | None) -> TimeRuleTableRef | None:
    if payload is None:
        return None
    return TimeRuleTableRef(
        table_id=str(payload["table_id"]),
        version=int(payload["version"]),
        sha256=str(payload["sha256"]),
        variant=TimeRuleVariant(str(payload["variant"])),
    )


def _interval_payload(interval: Interval) -> dict[str, str]:
    return {"start": str(interval.start), "end": str(interval.end)}


def _coverage_payload(coverage: CoverageCapability | None) -> dict[str, Any] | None:
    """MT5 経路の被覆の報告（D06 §18.9 の 3・4）。件数・時刻・ハッシュだけで価格を含めない。"""
    if coverage is None:
        return None
    return {
        "time_rule_table": dict(coverage.time_rule_table.payload()),
        "approved_list_sha256": coverage.approved_list_sha256,
        "table_approved": coverage.table_approved,
        "mark_days": [{"mark": mark, "days": days} for mark, days in coverage.mark_days],
        "series": [
            {
                "series": str(item.series),
                "interval": _interval_payload(item.interval),
                "unrecorded_minutes": item.unrecorded_minutes,
                "unrecorded_runs": item.unrecorded_runs,
                "longest_unrecorded_minutes": item.longest_unrecorded_minutes,
                "longest_unrecorded": None
                if item.longest_unrecorded is None
                else _interval_payload(item.longest_unrecorded),
                "partial_bars": item.partial_bars,
                "no_record_bars": item.no_record_bars,
                "min_coverage": item.min_coverage,
                "shortfall": [
                    {"interval": _interval_payload(interval), "reasons": reasons}
                    for interval, reasons in item.shortfall
                ],
            }
            for item in coverage.series
        ],
    }


def _coverage_of(
    payload: Mapping[str, Any] | None, timeframes: Mapping[str, TimeframeRef]
) -> CoverageCapability | None:
    if payload is None:
        return None
    table = _table_ref_of(payload["time_rule_table"])
    assert table is not None  # noqa: S101 - 被覆の報告は必ず表の参照を持つ
    return CoverageCapability(
        time_rule_table=table,
        approved_list_sha256=str(payload["approved_list_sha256"]),
        table_approved=bool(payload["table_approved"]),
        mark_days=tuple((str(item["mark"]), int(item["days"])) for item in payload["mark_days"]),
        series=tuple(
            SeriesCoverageReport(
                series=_series_of(item["series"], timeframes),
                interval=_interval_of(item["interval"]),
                unrecorded_minutes=int(item["unrecorded_minutes"]),
                unrecorded_runs=int(item["unrecorded_runs"]),
                longest_unrecorded_minutes=int(item["longest_unrecorded_minutes"]),
                longest_unrecorded=None
                if item["longest_unrecorded"] is None
                else _interval_of(item["longest_unrecorded"]),
                partial_bars=int(item["partial_bars"]),
                no_record_bars=int(item["no_record_bars"]),
                min_coverage=item["min_coverage"],
                shortfall=tuple(
                    (_interval_of(entry["interval"]), str(entry["reasons"]))
                    for entry in item["shortfall"]
                ),
            )
            for item in payload["series"]
        ),
    )


#: 能力検査の報告の書式の番号（D65 第4.6節）。番号の無い報告は、階層の検査の全件を
#: `hierarchy_checks` に持つ古い書式。3 は、2 に原ファイルの記録 `sources` を足した書式（D06 §3）。
_CAPABILITY_SCHEMA_VERSION: Final = 3
_CAPABILITY_VERSION_WITHOUT_SOURCES: Final = 2


def _capability_payload(report: DataCapabilityReport) -> dict[str, Any]:
    """データ能力検査の結果を JSON へ落とす（D06 §9.3 の能力検査の群）。

    合格・不合格のどちらでも残し、不合格の個別結果を落とさない。階層の検査の合格の記録だけは、
    件数とハッシュ値に畳んである（D65 第4.6節）。run manifest と結果 DTO の両方が同じ内容を
    持つのは、`FAILED_CAPABILITY` の run では判断履歴の表が空になりうるため、結果からも
    直接読めるようにするという D06 §9.4 の要求による。
    """
    payload: dict[str, Any] = {
        "schema_version": _CAPABILITY_SCHEMA_VERSION,
        "compiled_match": report.compiled_match,
        "runnable": report.runnable,
        "reason": None if report.reason is None else report.reason.code.value,
        "integrity": [canonical_text(result) for result in report.integrity.results],
        "hierarchy_summary": _hierarchy_summary_payload(report.hierarchy_summary),
        "hierarchy_failures": [canonical_text(check) for check in report.hierarchy_failures],
        "diagnostics": list(report.diagnostics),
        "coverage": _coverage_payload(report.coverage),
        "sources": [_source_file_payload(source) for source in report.sources],
    }
    # 換算の能力検査は決済通貨が口座通貨と違う run だけが持ち、`None` のときは書かない
    # （D06 v1.20 案 §19.8、仮置き C1-11。既存の run manifest の形を変えない）。
    if report.conversion is not None:
        payload["conversion"] = _conversion_payload(report.conversion)
    return payload


def _source_file_payload(source: SourceFile) -> dict[str, Any]:
    """原ファイル 1 件の記録。snapshot の manifest の `sources` の要素と同じ形（D06 §3）。"""
    return {
        "declared_basis": source.declared_basis.value,
        "path": source.path,
        "provenance_counts": [
            {"count": count, "source": name} for name, count in source.provenance_counts
        ],
        "rows": source.rows,
        "sha256": source.sha256,
        "symbol": str(source.symbol),
        "timeframe": str(source.timeframe),
    }


def _source_file_of(payload: Mapping[str, Any]) -> SourceFile:
    label = "capability_report.sources"
    return SourceFile(
        path=_str_of(payload["path"], f"{label}.path"),
        sha256=_str_of(payload["sha256"], f"{label}.sha256"),
        rows=_int_of(payload["rows"], f"{label}.rows"),
        symbol=Symbol(_str_of(payload["symbol"], f"{label}.symbol")),
        timeframe=TimeframeRef.parse(_str_of(payload["timeframe"], f"{label}.timeframe")),
        declared_basis=PriceBasis(payload["declared_basis"]),
        provenance_counts=tuple(
            (_str_of(entry["source"], f"{label}.source"), _int_of(entry["count"], f"{label}.count"))
            for entry in payload["provenance_counts"]
        ),
    )


def _capability_sources_of(payload: Mapping[str, Any]) -> tuple[SourceFile, ...]:
    """能力検査の報告の `sources`。この項目を足す前の書式（番号なし・2）では空。"""
    if payload.get("schema_version") in (None, _CAPABILITY_VERSION_WITHOUT_SOURCES):
        return ()
    items = payload["sources"]
    if not isinstance(items, list):
        raise KernelValueError("capability_report.sources must be a list")
    return tuple(_source_file_of(item) for item in items)


def _hierarchy_summary_payload(summary: HierarchySummary) -> dict[str, Any]:
    """階層の検査の件数とハッシュ値（D65 第4.6節）。"""
    return {
        "levels": [
            {
                "parent_series": level.parent_series,
                "child_series": level.child_series,
                "checks": [
                    {"check": item.check, "count": item.count, "passed": item.passed}
                    for item in level.checks
                ],
                "parent_bars": level.parent_bars,
                "first_parent_bar": level.first_parent_bar,
                "last_parent_bar": level.last_parent_bar,
                "child_bars": level.child_bars,
            }
            for level in summary.levels
        ],
        "digest": summary.digest.hex,
    }


def _hierarchy_summary_of(payload: Mapping[str, Any]) -> HierarchySummary:
    label = "hierarchy_summary"
    return HierarchySummary(
        levels=tuple(
            HierarchyLevelSummary(
                parent_series=_str_of(level["parent_series"], f"{label}.parent_series"),
                child_series=_str_of(level["child_series"], f"{label}.child_series"),
                checks=tuple(
                    HierarchyCheckCount(
                        check=_str_of(item["check"], f"{label}.check"),
                        count=_int_of(item["count"], f"{label}.count"),
                        passed=_int_of(item["passed"], f"{label}.passed"),
                    )
                    for item in level["checks"]
                ),
                parent_bars=_int_of(level["parent_bars"], f"{label}.parent_bars"),
                first_parent_bar=_str_of(level["first_parent_bar"], f"{label}.first_parent_bar"),
                last_parent_bar=_str_of(level["last_parent_bar"], f"{label}.last_parent_bar"),
                child_bars=_int_of(level["child_bars"], f"{label}.child_bars"),
            )
            for level in payload["levels"]
        ),
        digest=_digest_of(payload["digest"], f"{label}.digest"),
    )


def _conversion_payload(report: ConversionCapability) -> dict[str, Any]:
    """換算の能力検査（D06 v1.20 案 §19.8）。系列・snapshot・区間だけで価格を含めない。"""
    return {
        "settlement": report.settlement.code,
        "account": report.account.code,
        "route_found": report.route_found,
        "legs": [
            {
                "series": str(leg.series),
                "snapshot_id": str(leg.snapshot_ref.snapshot_id),
                "inverted": leg.inverted,
                "present": leg.present,
                "shortfall": [
                    {"interval": _interval_payload(interval), "reasons": reasons}
                    for interval, reasons in leg.shortfall
                ],
            }
            for leg in report.legs
        ],
    }


def _conversion_of(
    payload: Mapping[str, Any] | None, timeframes: Mapping[str, TimeframeRef]
) -> ConversionCapability | None:
    if payload is None:
        return None
    return ConversionCapability(
        settlement=CurrencyCode(str(payload["settlement"])),
        account=CurrencyCode(str(payload["account"])),
        route_found=bool(payload["route_found"]),
        legs=tuple(
            ConversionLegCapability(
                series=_series_of(item["series"], timeframes),
                snapshot_ref=SnapshotRef(
                    snapshot_id=SnapshotId(_digest_of(item["snapshot_id"], "conversion leg"))
                ),
                inverted=bool(item["inverted"]),
                present=bool(item["present"]),
                shortfall=tuple(
                    (_interval_of(entry["interval"]), str(entry["reasons"]))
                    for entry in item["shortfall"]
                ),
            )
            for item in payload["legs"]
        ),
    )


def _result_payload(
    result: BacktestResult, capability: dict[str, Any] | None = None
) -> dict[str, Any]:
    """結果 DTO を JSON へ落とす（D06 §9.4）。

    `capability` は、同じ能力検査の報告から manifest 用に作った JSON（D26 §2.1 の 1）。`None` なら
    ここで作る。
    """
    summaries = result.summaries
    payload: dict[str, Any] = {
        "run_id": str(result.run_id),
        "status": result.status.value,
        "manifest_ref": result.manifest_ref,
        "trace_tables": {table.value: path for table, path in result.trace_tables.items()},
        "capability_report": _capability_payload(result.capability_report)
        if capability is None
        else capability,
        "swap_modeled": result.swap_modeled,
        "unresolved_intrabar_count": result.unresolved_intrabar_count,
        "trade_count": result.trade_count,
        "opportunity_count": result.opportunity_count,
        "summaries": None
        if summaries is None
        else {
            "realized": canonical_text(summaries.realized),
            "equity_with_mtm": canonical_text(summaries.equity_with_mtm),
            "hypothetical_closed": canonical_text(summaries.hypothetical_closed),
            "cost_breakdown": {
                kind.value: canonical_text(amount)
                for kind, amount in summaries.cost_breakdown.items()
            },
            # 仮決済の明細（2026-10-21 改訂。区間の終わりの決済の方式 (ii)。仮置き 45）。
            "hypothetical_close_lines": [
                canonical_text(line) for line in summaries.hypothetical_close_lines
            ],
        },
    }
    if result.swap_assumed_count is not None:
        # スワップを計上する run だけが書く（D29 §5.4。計上しない run の result.json は変えない）。
        payload["swap_assumed_count"] = result.swap_assumed_count
    if result.spread_table_fill_count is not None:
        # 幅の表を使う run だけが書く（D50 第6.1節。固定の幅の run の result.json は変えない）。
        payload["spread_table_fill_count"] = result.spread_table_fill_count
    if result.spread_table_materials is not None:
        # 表を読めた表を使う run だけが書く（D50 第6.1節。2 回目の答え 3 = B。PR 4 の仮置き 17）。
        payload["spread_table_materials"] = _materials_payload(result.spread_table_materials)
    return payload


def _materials_payload(counts: SpreadMaterialCounts) -> dict[str, int]:
    """材料ごとの件数の JSON（tick だけ・列だけ・両方。マスと取引日の組の数。値ではない）。"""
    return {"tick": counts.tick, "column": counts.column, "both": counts.both}


def _materials_of(value: object) -> SpreadMaterialCounts | None:
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value) != {"tick", "column", "both"}:
        raise KernelValueError("spread_table_materials must have exactly tick, column and both")
    return SpreadMaterialCounts(
        tick=int(value["tick"]), column=int(value["column"]), both=int(value["both"])
    )


def _close_line_of(text: object) -> HypotheticalCloseLine:
    """仮決済の明細1件を読み戻す（`_result_payload` と対）。"""
    item = _loads(text, "FinalSummaries.hypothetical_close_lines")
    return HypotheticalCloseLine(
        position_id=PositionId.parse(item["position_id"]),
        side=OrderSide(item["side"]),
        quantity=Quantity(decimal_from_str(item["quantity"]["units"])),
        reference_bid=Price(decimal_from_str(item["reference_bid"]["value"])),
        exit_price=Price(decimal_from_str(item["exit_price"]["value"])),
        commission=_money_of(item["commission"]),
        slippage=_money_of(item["slippage"]),
        profit=_money_of(item["profit"]),
    )


# --- run 成果物の読み戻し（D07 §4.1・§4.3）-----------------------------------


#: `runs/<run_id>/` の下で評価の成果物を置くディレクトリ（D07 §8.2、Q4 決定）。
_EVALUATION_DIRECTORY = "eval"


def evaluation_directory(root: Path, run_id: RunId, run_evaluation_id: RunEvaluationId) -> Path:
    """`runs/<run_id>/eval/<run_evaluation_id>/`（D07 §8.2、Q4 決定）。

    識別子が違う成果物を同じ場所へ書かない。評価コードを変えて評価し直した結果は
    `RunEvaluationId` が別の値になるので、前の成果物を上書きしない。
    """
    return run_directory(root, run_id) / _EVALUATION_DIRECTORY / str(run_evaluation_id)


def _digest_of(hex_value: object, label: str) -> ContentDigest:
    if not isinstance(hex_value, str):
        raise KernelValueError(f"{label} must be a hexadecimal string, got {hex_value!r}")
    return ContentDigest.sha256(hex_value)


def _loads(text: object, label: str) -> Any:
    """保存された正規化エンコード文字列を構造へ戻す（D02 §9.3）。

    正規化エンコードは JSON 互換のテキストなので（同節）、そのまま読み戻せる。数値は
    十進の文字列として入っているので、`Decimal` へは文字列から作る（ADR-0012）。
    """
    if not isinstance(text, str):
        raise KernelValueError(f"{label} must be a canonical-encoded string, got {text!r}")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise KernelValueError(f"{label} is not canonical-encoded JSON: {exc}") from exc


def _interval_of(payload: Mapping[str, Any]) -> Interval:
    return Interval(start=UtcTime.parse(payload["start"]), end=UtcTime.parse(payload["end"]))


def _series_of(text: str, timeframes: Mapping[str, TimeframeRef]) -> SeriesId:
    """`USDJPY/15m/bid` から系列を組み立てる（D03 §3.1）。

    系列の文字列は時間足の**版を持たない**（同節: 「版は manifest の `conversion` と
    `series` が別に保持する」）。run manifest が記録している時間足定義の版参照から引く。
    引けない系列は、manifest が使った定義を特定できないということなので拒否する。
    """
    parts = text.split("/")
    if len(parts) != 3:
        raise KernelValueError(f"invalid series literal in the run manifest: {text!r}")
    symbol, timeframe_id, basis = parts
    timeframe = timeframes.get(timeframe_id)
    if timeframe is None:
        raise KernelValueError(
            f"the run manifest records the series {text!r} but declares no timeframe definition"
            f" for {timeframe_id!r}; the version of the definition cannot be recovered"
            " (D03 §3.1)"
        )
    return SeriesId(symbol=Symbol(symbol), timeframe=timeframe, basis=PriceBasis(basis))


def _policy_ref_of(payload: Mapping[str, Any]) -> PolicyRef:
    return PolicyRef(
        policy_kind=payload["policy_kind"],
        policy_id=payload["policy_id"],
        version=int(payload["version"]),
        digest=_digest_of(payload["digest"]["hex"], "PolicyRef.digest"),
    )


def _money_of(payload: Mapping[str, Any]) -> Money:
    return Money(decimal_from_str(payload["amount"]), CurrencyCode(payload["currency"]))


def _reason_of(code: object) -> Reason | None:
    """理由コードだけを読み戻す（D02 §8.2）。

    **型付き詳細（`detail`）は復元しない**。run manifest は理由コードだけを記録しており
    （D06 §9.3 の保存形式）、詳細は判断履歴の `*_detail` 列に正規化エンコード文字列として
    残る。無い値を作って埋めないため、ここでは詳細なしの `Reason` を返す。
    """
    if code is None:
        return None
    if not isinstance(code, str):
        raise KernelValueError(f"a reason code must be a string, got {code!r}")
    return Reason(ReasonCode(code))


def _check_result_of(text: str, timeframes: Mapping[str, TimeframeRef]) -> CheckResult:
    payload = _loads(text, "IntegrityReport entry")
    return CheckResult(
        kind=CheckKind(payload["kind"]),
        severity=Severity(payload["severity"]),
        series=_series_of(payload["series"], timeframes),
        interval=_interval_of(payload["interval"]),
        detail=tuple((key, value) for key, value in payload.get("detail", ())),
    )


def _bar_key_of(
    payload: Mapping[str, Any] | None, timeframes: Mapping[str, TimeframeRef]
) -> BarKey | None:
    if payload is None:
        return None
    return BarKey(
        series=_series_of(payload["series"], timeframes),
        bar_start=UtcTime.parse(payload["bar_start"]),
    )


def _hierarchy_check_of(text: str, timeframes: Mapping[str, TimeframeRef]) -> HierarchyCheckResult:
    payload = _loads(text, "HierarchyCheckResult entry")

    def series(key: str) -> SeriesId | None:
        value = payload.get(key)
        return None if value is None else _series_of(value, timeframes)

    def interval(key: str) -> Interval | None:
        value = payload.get(key)
        return None if value is None else _interval_of(value)

    def moment(key: str) -> UtcTime | None:
        value = payload.get(key)
        return None if value is None else UtcTime.parse(value)

    def basis(key: str) -> PriceBasis | None:
        value = payload.get(key)
        return None if value is None else PriceBasis(value)

    parent = series("parent_series")
    if parent is None:  # pragma: no cover - 構築時に必須の項目
        raise KernelValueError("HierarchyCheckResult.parent_series is missing from the manifest")
    return HierarchyCheckResult(
        check=payload["check"],
        passed=bool(payload["passed"]),
        parent_series=parent,
        child_series=series("child_series"),
        parent_bar=_bar_key_of(payload.get("parent_bar"), timeframes),
        child_bar=_bar_key_of(payload.get("child_bar"), timeframes),
        expected_interval=interval("expected_interval"),
        child_intervals=tuple(_interval_of(item) for item in payload.get("child_intervals", ())),
        coverage_gaps=tuple(_interval_of(item) for item in payload.get("coverage_gaps", ())),
        coverage_overlaps=tuple(
            _interval_of(item) for item in payload.get("coverage_overlaps", ())
        ),
        expected_boundary=moment("expected_boundary"),
        observed_boundary=moment("observed_boundary"),
        expected_basis=basis("expected_basis"),
        observed_basis=basis("observed_basis"),
        expected_available_at=moment("expected_available_at"),
        observed_available_at=moment("observed_available_at"),
    )


def _hierarchy_of(
    payload: Mapping[str, Any], timeframes: Mapping[str, TimeframeRef]
) -> tuple[HierarchySummary, tuple[HierarchyCheckResult, ...]]:
    """階層の検査の件数・ハッシュ値と、不合格の記録（D65 第4.6節）。

    書式の番号の無い報告は、検査の全件を持つ古い書式として読み、書くときと同じ関数で畳む。合格の
    記録は型に戻さない。知らない番号は、古い書式と読み替えずに拒否する。
    """
    if "schema_version" not in payload:
        checks = _list_of(payload["hierarchy_checks"], "capability_report.hierarchy_checks")
        summary, failed = summarize_hierarchy_checks(checks)
        texts = [checks[position] for position in failed]
    else:
        version = _int_of(payload["schema_version"], "capability_report.schema_version")
        if version not in (_CAPABILITY_VERSION_WITHOUT_SOURCES, _CAPABILITY_SCHEMA_VERSION):
            raise KernelValueError(f"unknown capability_report.schema_version {version}")
        summary = _hierarchy_summary_of(payload["hierarchy_summary"])
        texts = _list_of(payload["hierarchy_failures"], "capability_report.hierarchy_failures")
    return summary, tuple(_hierarchy_check_of(text, timeframes) for text in texts)


def _capability_report_of(
    payload: Mapping[str, Any], timeframes: Mapping[str, TimeframeRef]
) -> DataCapabilityReport:
    hierarchy_summary, hierarchy_failures = _hierarchy_of(payload, timeframes)
    return DataCapabilityReport(
        compiled_match=bool(payload["compiled_match"]),
        integrity=IntegrityReport(
            results=tuple(
                _check_result_of(item, timeframes) for item in payload.get("integrity", ())
            )
        ),
        hierarchy_summary=hierarchy_summary,
        hierarchy_failures=hierarchy_failures,
        runnable=bool(payload["runnable"]),
        reason=_reason_of(payload.get("reason")),
        diagnostics=tuple(payload.get("diagnostics", ())),
        coverage=_coverage_of(payload.get("coverage"), timeframes),
        conversion=_conversion_of(payload.get("conversion"), timeframes),
        sources=_capability_sources_of(payload),
    )


def _run_config_of(payload: Mapping[str, Any], timeframes: Mapping[str, TimeframeRef]) -> RunConfig:
    account = payload["account"]
    return RunConfig(
        run_interval=_interval_of(payload["run_interval"]),
        snapshot_ref=SnapshotRef(
            snapshot_id=SnapshotId(_digest_of(payload["snapshot_ref"]["snapshot_id"], "SnapshotId"))
        ),
        compiled_ref=CompiledStrategyRef(
            digest=_digest_of(payload["compiled_ref"]["digest"]["hex"], "CompiledStrategyRef")
        ),
        account=AccountSpec(
            account_id=AccountId(account["account_id"]),
            currency=CurrencyCode(account["currency"]),
            initial_balance=_money_of(account["initial_balance"]),
        ),
        risk_policy_ref=_policy_ref_of(payload["risk_policy_ref"]),
        execution_policy_ref=_policy_ref_of(payload["execution_policy_ref"]),
        cost_model_ref=_policy_ref_of(payload["cost_model_ref"]),
        conversion_policy_ref=_policy_ref_of(payload["conversion_policy_ref"]),
        delay_scenario_ref=_policy_ref_of(payload["delay_scenario_ref"]),
        execution_series=_series_of(payload["execution_series"], timeframes),
        seed=int(payload["seed"]),
        # 終わり方の項目の無い旧い run manifest（2026-10-21 改訂の前）は今の振る舞いの
        # `MARK_TO_MARKET` と読む。識別子は保存値のまま（実装 PR の仮置き 62）。
        run_end=RunEndMode(payload.get("run_end", RunEndMode.MARK_TO_MARKET.value)),
        # 封印の並びの無い run manifest は空の並びと読む（D06 v1.18 案 §9.3 の帰結 (3)）。
        sealed_reads=tuple(
            _granted_read_of(item, timeframes) for item in payload.get("sealed_reads", ())
        ),
        # 換算の snapshot の無い run manifest は `None` と読む（D06 v1.20 案 §19.2。仮置き C1-1）。
        conversion_snapshot_ref=None
        if payload.get("conversion_snapshot_ref") is None
        else SnapshotRef(
            snapshot_id=SnapshotId(
                _digest_of(
                    payload["conversion_snapshot_ref"]["snapshot_id"], "conversion SnapshotId"
                )
            )
        ),
        # スワップの値の版の参照の無い run manifest は `None`（計上しない run）と読む
        # （D29 §3.6、仮置き 10【決定】。実装 PR 3）。
        swap_table_ref=None
        if payload.get("swap_table_ref") is None
        else SwapTableRef(
            version_id=str(payload["swap_table_ref"]["version_id"]),
            research_part_digest=str(payload["swap_table_ref"]["research_part_digest"]),
        ),
        # 幅の表の版の参照の無い run manifest は `None`（固定の幅の run）と読む（D50 第6.1節。
        # 実装 PR 3）。
        spread_table_ref=None
        if payload.get("spread_table_ref") is None
        else SpreadTableRef(
            version_id=str(payload["spread_table_ref"]["version_id"]),
            research_part_digest=str(payload["spread_table_ref"]["research_part_digest"]),
        ),
    )


def _granted_read_of(
    payload: Mapping[str, Any], timeframes: Mapping[str, TimeframeRef]
) -> GrantedRead:
    """封印の並びの要素（`{partition_id: <partition のディレクトリ>, snapshot_id}`）を読む。"""
    return GrantedRead(
        snapshot_id=str(payload["snapshot_id"]),
        partition_id=partition_id_of(str(payload["partition_id"]), timeframes),
    )


def partition_id_of(text: str, timeframes: Mapping[str, TimeframeRef]) -> PartitionId:
    """partition のディレクトリの文字列（`USDJPY_1m_bid/HOLDOUT_SINCE_2024/20240107T2200Z`）から
    識別子を組み立てる（`PartitionId.canonical_str` の逆。時間足の版は `timeframes` から引く）。"""
    parts = text.split("/")
    if len(parts) not in (2, 3):
        raise KernelValueError(f"invalid partition literal: {text!r}")
    # 銘柄に `_` は無く、時間足の識別子には `_` がありうる（`1d_ny17`）。
    symbol, _, rest = parts[0].partition("_")
    timeframe_id, _, basis = rest.rpartition("_")
    if not symbol or not timeframe_id or not basis:
        raise KernelValueError(f"invalid partition literal: {text!r}")
    series = _series_of(f"{symbol}/{timeframe_id}/{basis}", timeframes)
    start = (
        None
        if len(parts) == 2
        else UtcTime(datetime.strptime(parts[2], "%Y%m%dT%H%MZ").replace(tzinfo=UTC))
    )
    partition_id = PartitionId(
        series=series, access_class=AccessClass(parts[1]), period_start=start
    )
    if str(partition_id) != text:
        raise KernelValueError(f"the partition literal {text!r} is not in its canonical form")
    return partition_id


def _timeframes_of(payload: Mapping[str, Any]) -> dict[str, TimeframeRef]:
    """manifest が記録した時間足定義の版参照を `id` で引けるようにする（D03 §3.1）。"""
    return {
        ref.id: ref for ref in (TimeframeRef.parse(item) for item in payload["timeframe_def_refs"])
    }


def manifest_from_payload(payload: Mapping[str, Any]) -> RunManifest:
    """保存した run manifest を読み戻す（D06 §9.3、D07 §4.1 の入力2）。

    `FileSystemResultWriter.write` が書いた JSON と対になる。入れ子のレコードは正規化
    エンコード文字列で保存されており（同節）、その表現は JSON 互換なのでそのまま読める。
    """
    timeframes = _timeframes_of(payload)
    raw_config = _loads(payload["config"], "RunManifest.config")
    config = _run_config_of(raw_config, timeframes)
    symbol_spec = _loads(payload["symbol_spec_ref"], "RunManifest.symbol_spec_ref")
    symbol_spec_ref = SymbolSpecRef(
        symbol=Symbol(symbol_spec["symbol"]),
        version=int(symbol_spec["version"]),
        digest=_digest_of(symbol_spec["digest"]["hex"], "SymbolSpecRef.digest"),
    )
    timeframe_def_refs = tuple(TimeframeRef.parse(item) for item in payload["timeframe_def_refs"])
    stored_digest = ConfigDigest(_digest_of(payload["config_digest"], "ConfigDigest"))
    # 終わり方の項目の無い旧い manifest は、その項目が入る前の形で照合する（仮置き 62）。
    digest_of = legacy_config_digest_of if "run_end" not in raw_config else config_digest_of
    recomputed = digest_of(
        config,
        symbol_spec_ref=symbol_spec_ref,
        calendar_ref=payload["calendar_ref"],
        timeframe_def_refs=timeframe_def_refs,
    )
    if recomputed != stored_digest:
        # **設定の中身と、その指紋を別々に信じない**（D06 §9.3、ADR-0006）。`RunManifest` は
        # 実行の識別子が4つのダイジェストから来ていることを確かめるが、設定の中身がその
        # ダイジェストと合っているかは見ない。中身だけを書き換えた manifest を通すと、
        # たとえば run 区間を変えるだけで指標（保有時間の割合など）が変わるのに、整合検査
        # 8件はすべて合格し、実行と評価の識別子も同じままになる。
        raise KernelValueError(
            f"the run manifest records the config digest {stored_digest.digest.hex} but its"
            f" config hashes to {recomputed.digest.hex}; the recorded settings and their"
            " fingerprint disagree (D06 §9.3)"
        )
    return RunManifest(
        run_id=RunId(_digest_of(payload["run_id"], "RunId")),
        config=config,
        config_digest=stored_digest,
        code_digest=CodeDigest(_digest_of(payload["code_digest"], "CodeDigest")),
        lock_digest=LockDigest(_digest_of(payload["lock_digest"], "LockDigest")),
        env_digest=EnvDigest(_digest_of(payload["env_digest"], "EnvDigest")),
        phases=PhaseSet(
            tuple(
                PhaseRank(rank=int(item["rank"]), name=item["name"]) for item in payload["phases"]
            )
        ),
        id_allocator_snapshot={
            key: int(value) for key, value in payload["id_allocator_snapshot"].items()
        },
        capability_report=_capability_report_of(payload["capability_report"], timeframes),
        resolution_hierarchy=ResolutionHierarchy(
            levels=tuple(_series_of(item, timeframes) for item in payload["resolution_hierarchy"])
        ),
        unresolved_intrabar_count=int(payload["unresolved_intrabar_count"]),
        unresolved_intrabar_ratio=decimal_from_str(payload["unresolved_intrabar_ratio"]),
        swap_modeled=bool(payload["swap_modeled"]),
        status=payload["status"],
        symbol_spec_ref=symbol_spec_ref,
        calendar_ref=payload["calendar_ref"],
        timeframe_def_refs=timeframe_def_refs,
        git_commit=payload["git_commit"],
        git_dirty=bool(payload["git_dirty"]),
        reason=_reason_of(payload.get("reason")),
        warnings=tuple(payload.get("warnings", ())),
        time_rule_table_ref=_table_ref_of(payload.get("time_rule_table_ref")),
        resumption_counts=_resumption_of(payload.get("resumption_counts")),
    )


def result_from_payload(
    payload: Mapping[str, Any], timeframes: Mapping[str, TimeframeRef]
) -> BacktestResult:
    """保存した結果 DTO を読み戻す（D06 §9.4、D07 §4.1 の入力1）。"""
    summaries = payload["summaries"]
    return BacktestResult(
        run_id=RunId(_digest_of(payload["run_id"], "RunId")),
        status=RunStatus(payload["status"]),
        trace_tables={TraceTable(name): path for name, path in payload["trace_tables"].items()},
        capability_report=_capability_report_of(payload["capability_report"], timeframes),
        manifest_ref=payload["manifest_ref"],
        swap_modeled=bool(payload["swap_modeled"]),
        unresolved_intrabar_count=int(payload["unresolved_intrabar_count"]),
        trade_count=int(payload["trade_count"]),
        opportunity_count=int(payload["opportunity_count"]),
        swap_assumed_count=None
        if payload.get("swap_assumed_count") is None
        else int(payload["swap_assumed_count"]),
        spread_table_fill_count=None
        if payload.get("spread_table_fill_count") is None
        else int(payload["spread_table_fill_count"]),
        spread_table_materials=_materials_of(payload.get("spread_table_materials")),
        summaries=None
        if summaries is None
        else FinalSummaries(
            realized=_money_of(_loads(summaries["realized"], "FinalSummaries.realized")),
            equity_with_mtm=_money_of(
                _loads(summaries["equity_with_mtm"], "FinalSummaries.equity_with_mtm")
            ),
            hypothetical_closed=_money_of(
                _loads(summaries["hypothetical_closed"], "FinalSummaries.hypothetical_closed")
            ),
            cost_breakdown={
                CostKind(name): _money_of(_loads(amount, "FinalSummaries.cost_breakdown"))
                for name, amount in summaries["cost_breakdown"].items()
            },
            # 明細の無い旧い結果（2026-10-21 改訂の前）は空として読む。
            hypothetical_close_lines=tuple(
                _close_line_of(text) for text in summaries.get("hypothetical_close_lines", ())
            ),
        ),
    )


#: 評価結果の5表と、その行の型（D07 §8.1）。行が1件も無くても列は落とさない。
_EVALUATION_ROW_TYPES: Mapping[EvaluationTable, type] = {
    EvaluationTable.METRICS: MetricRecord,
    EvaluationTable.CATEGORY_COUNTS: CategoryCount,
    EvaluationTable.TRADES: TradeRecord,
    EvaluationTable.FILL_DIAGNOSTICS: FillDiagnostic,
    EvaluationTable.CONSISTENCY_CHECKS: ConsistencyCheckResult,
}


def _list_column(value: object) -> str | None:
    """`list` 列の値を1つの文字列にする（D07 §4.3 の `LIST_STRING`）。

    判断履歴の可変長の列は正規化エンコード文字列の `list` として保存されている
    （D06 §9.1）。読み出しの口は文字列（または `None`）の行を返す約束なので、要素の列を
    JSON の配列として1つの文字列に畳む。要素そのものは触らない。
    """
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, Sequence):
        return json.dumps(list(value), ensure_ascii=False, separators=(",", ":"))
    raise KernelValueError(
        f"a LIST_STRING column must hold a sequence of canonical-encoded strings, got {value!r}"
    )


def _linked_run_path(directory: Path) -> Path | None:
    """run のディレクトリ（と、あればその `eval`）のうち、リンクまたはディレクトリでないもの。

    成果物のルートディレクトリ `runs/` の下はリンクを辿らない（R4。D06 §9.1）。評価の書き込み
    （`create_artifact_directory`）は `<run_id>` と `eval` がリンクなら失敗するので、読む側も
    同じ境界で「読めない」とする。
    """
    for candidate in (directory, directory / _EVALUATION_DIRECTORY):
        if candidate.is_symlink() or (candidate.exists() and not candidate.is_dir()):
            return candidate
    return None


@dataclass(frozen=True, slots=True)
class FileSystemResultRepository:
    """run の成果物の読み書き（D01 §4、D07 §4.3・§8.2）。

    `ResultRepository`（`evaluation.application.ports`）を構造的に満たす。Parquet を開くのは
    このモジュールだけで、`domain` と `application` には表形式ライブラリを入れない
    （D01 §5・ADR-0025）。

    `read_result` は D07 v2.0 §4.1 でポートの操作になった（段階4 の `RunExperiment` が既存の
    run 成果物を再利用するときに読むため。実装 PR 3）。
    """

    root: Path

    def read_manifest(self, run_id: RunId) -> RunManifest | ManifestReadFailure:
        """`runs/<run_id>/manifest.json` を読む（D06 §9.3）。

        **読めないとき（ファイルが無い・JSON として壊れている・項目が欠けている・設定と
        その指紋が食い違う）は例外にせず `ManifestReadFailure` を返す**（D07 v2.0 §3、
        §10.1.1 の R1-D07-4）。評価はそれを整合検査 C11 の不合格として残す。
        """
        path = run_directory(self.root, run_id) / "manifest.json"
        if not path.is_file():
            return ManifestReadFailure(
                run_id=run_id,
                detail=canonical_text(
                    f"{path.name} does not exist; this run has no manifest"
                    + _missing_detail(path.parent)
                ),
            )
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, Mapping):
                raise KernelValueError("the run manifest must be a JSON object")
            return manifest_from_payload(payload)
        except OSError as exc:
            # **絶対パスを観測値に入れない**（D07 §9.1 の条件4）。`OSError` の文字列表現は
            # パスを含むので、理由の文言だけを残す。入れると同じ run の成果物を別の場所に
            # 置いただけで結果のダイジェストが変わる。
            return ManifestReadFailure(
                run_id=run_id,
                detail=canonical_text(f"{type(exc).__name__}: {exc.strerror} ({path.name})"),
            )
        except _READ_ERRORS as exc:
            # `KernelValueError` と JSON の読み取りの失敗は `ValueError` の派生。項目の欠落は
            # `KeyError`、形の違う値は `TypeError` / `AttributeError`、桁あふれ（JSON の
            # `1e999` を整数にするなど）は `ArithmeticError` として来る。
            return ManifestReadFailure(
                run_id=run_id, detail=canonical_text(f"{type(exc).__name__}: {exc}")
            )

    def read_result(self, run_id: RunId) -> BacktestResult | ResultReadFailure:
        """`runs/<run_id>/result.json` を読む（D06 §9.4、D07 v2.0 §4.1）。

        **読めないとき（ファイルが無い・壊れている・中身の `run_id` が引数と違う）は例外に
        せず `ResultReadFailure` を返す**（D07 v2.0 §3・§4.1。`read_manifest` と同じ扱い）。
        """
        directory = run_directory(self.root, run_id)
        result_path = directory / "result.json"
        manifest_path = directory / "manifest.json"
        linked = _linked_run_path(directory)
        if linked is not None:
            # リンク越しの run は「読めない」とする。読めても、その run の評価は書き込みの
            # 検査（R4。ルートディレクトリの下のリンクを辿らない）で必ず止まるので、再利用や評価の
            # 対象に選んでから失敗させない（D07 §19.6 の手順1〜3・5。PR #47 第2巡）。
            return ResultReadFailure(
                run_id=run_id,
                detail=(
                    f"{linked} is a symbolic link or not a directory; run artifacts are never"
                    " read or written through links (D06 §9.1, R4)"
                ),
            )
        if not result_path.is_file():
            return ResultReadFailure(
                run_id=run_id,
                detail=(
                    f"{result_path} does not exist; this run has no result to read"
                    + _missing_detail(directory)
                ),
            )
        if not manifest_path.is_file():
            return ResultReadFailure(
                run_id=run_id,
                detail=(
                    f"{manifest_path} does not exist; the timeframe definitions recorded there"
                    " are needed to read the series of the result (D03 §3.1)"
                ),
            )
        try:
            timeframes = _timeframes_of(json.loads(manifest_path.read_text(encoding="utf-8")))
            result = result_from_payload(
                json.loads(result_path.read_text(encoding="utf-8")), timeframes
            )
        except OSError as exc:
            return ResultReadFailure(
                run_id=run_id, detail=f"{type(exc).__name__}: {exc.strerror} ({result_path})"
            )
        except _READ_ERRORS as exc:
            return ResultReadFailure(
                run_id=run_id, detail=f"{result_path}: {type(exc).__name__}: {exc}"
            )
        if result.run_id != run_id:
            # **読んだ場所と中身の実行の識別子が食い違ったまま進めない**。評価はこのあと
            # 結果 DTO の識別子で manifest と判断履歴を引くので、食い違ったまま通すと、
            # 利用者が指した run とは**別の run** の指標を、しかも別の場所へ書いてしまう。
            # 整合検査 C2 はその別の run の中では辻褄が合うので気付けない。
            return ResultReadFailure(
                run_id=run_id,
                detail=(
                    f"{result_path} holds the result of run {result.run_id} but it was read as"
                    f" {run_id}; evaluating it would produce metrics for a different run"
                    " (D07 §4.1・§10.2 の C2)"
                ),
            )
        return result

    def run_exists(self, run_id: RunId) -> bool:
        """`runs/<run_id>/` があるか（D07 §19.6 の手順1。空・書きかけ・リンクも「ある」）。"""
        directory = run_directory(self.root, run_id)
        return directory.exists() or directory.is_symlink()

    def read_evaluation(
        self, run_id: RunId, run_evaluation_id: RunEvaluationId
    ) -> StoredEvaluation | EvaluationReadFailure | None:
        """評価 manifest を読む（D07 §19.6 の手順2・5）。保存先が無ければ `None`。"""
        directory = evaluation_directory(self.root, run_id, run_evaluation_id)
        if not (directory.exists() or directory.is_symlink()):
            return None
        path = directory / "evaluation.json"
        try:
            if directory.is_symlink() or not directory.is_dir():
                raise KernelValueError("the evaluation directory is not a plain directory")
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, Mapping):
                raise KernelValueError("the evaluation manifest must be a JSON object")
            return StoredEvaluation(
                run_id=RunId(_digest_of(payload["run_id"], "run_id")),
                run_evaluation_id=RunEvaluationId(
                    _digest_of(payload["run_evaluation_id"], "run_evaluation_id")
                ),
                metric_set_version=payload["metric_set_version"],
                status=EvaluationStatus(payload["status"]),
                result_digest=_digest_of(payload["result_digest"], "result_digest"),
            )
        except OSError as exc:
            return EvaluationReadFailure(
                run_id=run_id, detail=f"{type(exc).__name__}: {exc.strerror} ({path})"
            )
        except _READ_ERRORS as exc:
            return EvaluationReadFailure(
                run_id=run_id, detail=f"{path}: {type(exc).__name__}: {exc}"
            )

    def read_evaluation_metrics(
        self, run_id: RunId, run_evaluation_id: RunEvaluationId
    ) -> tuple[MetricRecord, ...] | EvaluationReadFailure:
        """保存済みの評価の `METRICS` 表を読む（D07 v2.11 §3・§19.6、D09 §17.7.4 の2）。

        行を保存された順（`MetricId` の宣言順）の `MetricRecord` として返す。0行の表は空の組。
        保存先か表が無い・読めない・`MetricRecord` の形で読めない・同じ保存先の評価 manifest の
        識別子が引数と合わないときは `EvaluationReadFailure` を返す。**評価をやり直して補わない**。
        """

        def records_of(frame: pl.DataFrame) -> tuple[MetricRecord, ...]:
            records = tuple(_metric_record_of(row) for row in frame.iter_rows(named=True))
            order = [_METRIC_ORDER[record.metric_id.value] for record in records]
            if order != sorted(set(order)):
                raise KernelValueError(
                    "the metric rows are not in the MetricId declaration order without repeats"
                )
            return records

        return self._read_evaluation_table(
            run_id, run_evaluation_id, EvaluationTable.METRICS, MetricRecord, records_of
        )

    def read_evaluation_categories(
        self, run_id: RunId, run_evaluation_id: RunEvaluationId
    ) -> tuple[CategoryCount, ...] | EvaluationReadFailure:
        """保存済みの評価の `CATEGORY_COUNTS` 表を読む（取引の診断の通過件数。D44 §3.3 の 8）。

        行を保存された順の `CategoryCount` として返す。0行の表は空の組。保存先か表が無い・読めない・
        `CategoryCount` の形で読めない・同じ保存先の評価 manifest の識別子が引数と合わないときは
        `EvaluationReadFailure` を返す（`read_evaluation_metrics` と同じ扱い）。**評価をやり直して
        補わない**。
        """

        def records_of(frame: pl.DataFrame) -> tuple[CategoryCount, ...]:
            return tuple(
                CategoryCount(
                    category=CategoryKind(_str_of(row["category"], "category")),
                    key=_str_of(row["key"], "key"),
                    count=_int_of(row["count"], "count"),
                )
                for row in frame.iter_rows(named=True)
            )

        return self._read_evaluation_table(
            run_id, run_evaluation_id, EvaluationTable.CATEGORY_COUNTS, CategoryCount, records_of
        )

    def _read_evaluation_table[T](
        self,
        run_id: RunId,
        run_evaluation_id: RunEvaluationId,
        table: EvaluationTable,
        row_type: type,
        records_of: Callable[[pl.DataFrame], tuple[T, ...]],
    ) -> tuple[T, ...] | EvaluationReadFailure:
        """保存済みの評価の 1 表を読む（評価 manifest の識別子を確かめ、列の並びを照合する）。"""
        directory = evaluation_directory(self.root, run_id, run_evaluation_id)
        path = directory / f"{table.value}.parquet"
        try:
            if directory.is_symlink() or not directory.is_dir():
                raise KernelValueError(
                    "the evaluation directory is missing or not a plain directory"
                )
            stored = self.read_evaluation(run_id, run_evaluation_id)
            if stored is None or isinstance(stored, EvaluationReadFailure):
                detail = "missing" if stored is None else stored.detail
                raise KernelValueError(f"the evaluation manifest cannot be read: {detail}")
            if stored.run_id != run_id or stored.run_evaluation_id != run_evaluation_id:
                raise KernelValueError(
                    f"the evaluation manifest records {stored.run_evaluation_id} of the run"
                    f" {stored.run_id}, not {run_evaluation_id} of {run_id}"
                )
            if path.is_symlink() or not path.is_file():
                raise KernelValueError(f"{path.name} is missing or not a plain file")
            frame = pl.read_parquet(path)
            expected = column_names(row_type)
            if tuple(frame.columns) != expected:
                raise KernelValueError(
                    f"the columns {list(frame.columns)} are not the {table.value} columns"
                    f" {list(expected)}"
                )
            return records_of(frame)
        except OSError as exc:
            return EvaluationReadFailure(
                run_id=run_id, detail=f"{type(exc).__name__}: {exc.strerror} ({path})"
            )
        except _READ_ERRORS as exc:
            return EvaluationReadFailure(
                run_id=run_id, detail=f"{path}: {type(exc).__name__}: {exc}"
            )
        except pl.exceptions.PolarsError as exc:
            return EvaluationReadFailure(
                run_id=run_id, detail=f"{path}: {type(exc).__name__}: {exc}"
            )

    def read_table(
        self, run_id: RunId, table: TraceTable, columns: tuple[TraceColumnSpec, ...]
    ) -> TableReadResult:
        """判断履歴の表から、要求した列だけを読む（D07 §4.3）。

        **列が無いことと行が0件であることを戻り値で区別する**。表が無ければ
        `table_present=False`、要求した列のうち表に無いものは `missing_columns` に入れ、
        `rows` は空にする。読み出しの時点では例外にしない（評価は「なぜ評価できなかったか」を
        残すのが仕事であり、ここで落ちると理由が残らない）。

        開くのは要求した列だけで、**要求しない列の破損には気づかない**（D65 §3.2 の 9）。
        """
        names = tuple(spec.column for spec in columns)
        kinds = tuple(spec.value_kind for spec in columns)
        path = run_directory(self.root, run_id) / f"{table.value}.parquet"
        if not path.is_file():
            return TableReadResult(table=table, table_present=False)
        written = pl.read_parquet_schema(path)
        # 足りない列があっても、要求した列のうちある物は開く（壊れていれば読取りの例外が先に出る）。
        frame = pl.read_parquet(path, columns=[name for name in names if name in written])
        missing = tuple(name for name in names if name not in written)
        if missing:
            return TableReadResult(table=table, table_present=True, missing_columns=missing)
        rows: list[tuple[str | None, ...]] = []
        for record in frame.select(list(names)).iter_rows():
            rows.append(
                tuple(
                    _list_column(value)
                    if kind is ColumnValueKind.LIST_STRING
                    else (None if value is None else str(value))
                    for value, kind in zip(record, kinds, strict=True)
                )
            )
        return TableReadResult(table=table, table_present=True, rows=tuple(rows))

    def write_evaluation(
        self, report: EvaluationReport, rows: Mapping[EvaluationTable, tuple[object, ...]]
    ) -> None:
        """評価結果の5表と評価 manifest を書く（D07 §8.1・§8.2）。

        保存先は `runs/<run_id>/eval/<run_evaluation_id>/`（Q4 決定）。**どの状態でも5表
        すべてを書く**。表の有無で状態を表すと、書き出しが途中で落ちた成果物と区別できない。
        保存先が既にあれば、何も書かずに `ArtifactAlreadyExists` で失敗する（R4）。
        """
        manifest = report.manifest
        if dict(rows) != report.rows:
            # 結果のダイジェストは `EvaluationReport.rows` から作られている（D07 §9.2）。
            # 別の行を書くと、ダイジェストと保存された表が食い違う成果物ができる。
            raise KernelValueError(
                "write_evaluation must save the same rows the result digest was built from"
                " (D07 §9.2); the report and the rows given disagree"
            )
        directory = evaluation_directory(self.root, manifest.run_id, manifest.run_evaluation_id)
        # 書き出し先は新しく作る。既にあれば何も書かずに失敗する（D07 §8.2、R4）。評価は
        # 置換の指示を持たない（置換を許すのは run の成果物だけ。ADR-0006）。
        create_artifact_directory(
            directory, base=Path(self.root) / "runs", remedy=_EVALUATION_REMEDY
        )
        for table in EvaluationTable:
            row_type = _EVALUATION_ROW_TYPES[table]
            # 計上しない run の取引表は swap の列を持たない今までの形（D29 §7.4、D07 §29）。
            declared = evaluation_table_columns(table, row_type, swap_modeled=manifest.swap_modeled)
            flattened = [evaluation_row_columns(row) for row in rows.get(table, ())]
            values = _columns(flattened, declared)
            kinds = column_kinds(row_type)
            frame = pl.DataFrame(
                values,
                schema={name: _dtype_of(kinds.get(name, "string")) for name in values},
                strict=False,
            )
            frame.write_parquet(directory / f"{table.value}.parquet")
        (directory / "evaluation.json").write_text(
            json.dumps(_evaluation_payload(manifest), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def read_evaluation_manifest(
        self, run_id: RunId, run_evaluation_id: RunEvaluationId
    ) -> dict[str, Any]:
        """保存した評価 manifest を読む（受入れ確認と再現性の比較に使う）。"""
        path = evaluation_directory(self.root, run_id, run_evaluation_id) / "evaluation.json"
        if not path.is_file():
            raise KernelValueError(f"{path} does not exist")
        payload: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return payload


def _evaluation_payload(manifest: EvaluationManifest) -> dict[str, Any]:
    """評価 manifest の6群を JSON へ落とす（D07 §8.3）。

    **実行時刻を入れない**。壁時計の時刻を入れると同じ判断履歴から同じ成果物が出なくなる。
    run manifest から写す5項目は、run manifest が読めなかったとき `null` になる
    （D07 §10.1.1 の R1-D07-4）。
    """
    reason = manifest.run_failure_reason
    calendar_id, calendar_version = manifest.calendar_ref
    return {
        "run_evaluation_id": str(manifest.run_evaluation_id),
        "run_id": str(manifest.run_id),
        "run_manifest_ref": None
        if manifest.run_manifest_ref is None
        else manifest.run_manifest_ref.hex,
        "metric_set_version": manifest.metric_set_version,
        "calendar_ref": {"id": calendar_id, "version": calendar_version},
        "evaluation_code_digest": manifest.evaluation_code_digest.digest.hex,
        "run_code_digest": None
        if manifest.run_code_digest is None
        else manifest.run_code_digest.digest.hex,
        "input_tables": [table.value for table in manifest.input_tables],
        "account_currency": None
        if manifest.account_currency is None
        else str(manifest.account_currency),
        "run_status": None if manifest.run_status is None else manifest.run_status.value,
        "run_failure_reason": None if reason is None else reason.code.value,
        "swap_modeled": manifest.swap_modeled,
        # 計上した run だけが持つ2項目（D29 §5.4・§5.5）。計上しない run はキーを書かない
        # （今までの評価 manifest と同じバイト列。D29 §7.4）。
        **_swap_payload(manifest),
        # 幅の表を使う run だけが持つ 2 項目（D50 第6.1節）。固定の幅の run はキーを書かない
        # （今までの評価 manifest と同じバイト列）。
        **_spread_table_payload(manifest),
        "status": manifest.status.value,
        "fatal_failure_count": manifest.fatal_failure_count,
        "warning_failure_count": manifest.warning_failure_count,
        "unreadable_check_count": manifest.unreadable_check_count,
        "result_digest": manifest.result_digest.hex,
        "time_rule_table_ref": None
        if manifest.time_rule_table_ref is None
        else dict(manifest.time_rule_table_ref.payload()),
    }


def _swap_payload(manifest: EvaluationManifest) -> dict[str, Any]:
    """評価 manifest の swap の2項目（計上した run だけ。D29 §5.4・§5.5、D07 §29）。"""
    if not manifest.swap_modeled:
        return {}
    ref = manifest.swap_table_ref
    return {
        "swap_table_ref": None
        if ref is None
        else {"version_id": ref.version_id, "research_part_digest": ref.research_part_digest},
        "swap_assumed_count": manifest.swap_assumed_count,
    }


def _spread_table_payload(manifest: EvaluationManifest) -> dict[str, Any]:
    """評価 manifest の幅の表の 2 項目（表を使う run だけ。D50 第6.1節・第14.4節）。"""
    if manifest.spread_table_fill_count is None:
        return {}
    ref = manifest.spread_table_ref
    return {
        "spread_table_ref": None
        if ref is None
        else {"version_id": ref.version_id, "research_part_digest": ref.research_part_digest},
        "spread_table_fill_count": manifest.spread_table_fill_count,
        **(
            {}
            if manifest.spread_table_materials is None
            else {"spread_table_materials": _materials_payload(manifest.spread_table_materials)}
        ),
    }


# --- 実験の記録票と結末記録（D07 §19.1・§19.3）-----------------------------------

#: 記録票・結末記録のファイル名（D07 §19.1）。
EXPERIMENT_MANIFEST_FILE = "experiment_manifest.json"
EXPERIMENT_OUTCOME_FILE = "experiment_outcome.json"

#: レポートのファイル名（D07 §22.1。本文は `evaluation.adapters.report` が作る）。
REPORT_FILE = "report.md"

#: 退避した旧い結末記録（`experiment_outcome.<n>.json`）と旧いレポート（`report.<n>.md`）。
#: n は 1 からの連番で、**2つで1つの連番を共有する**（D07 §19.3・§22.1）。
_KEPT_OUTCOME = re.compile(r"experiment_outcome\.([1-9][0-9]*)\.json")
_KEPT_REPORT = re.compile(r"report\.([1-9][0-9]*)\.md")


def next_kept_number(directory: Path) -> int:
    """次に退避する記録の連番（退避済みの結末記録・レポート・探索の記録の番号の最大 + 1）。

    探索の記録 `search.<n>/` の番号も数える（D09 §11.3。途中で止まった実行は探索の記録だけを
    残すので、数えないと同じ番号へ退避しようとして衝突する）。

    結末記録とレポートは同じ実行のものを同じ番号で退避する（D07 §22.1「結末記録と同じ連番」）。
    片方だけを退避するとき（`experiment report` がレポートだけを書き直すとき）も同じ連番から
    取り、番号が2つの系列で食い違わないようにする。
    """
    kept = [
        int(match.group(1))
        for entry in Path(directory).iterdir()
        if (
            match := _KEPT_OUTCOME.fullmatch(entry.name)
            or _KEPT_REPORT.fullmatch(entry.name)
            or _KEPT_SEARCH.fullmatch(entry.name)
        )
    ]
    return max(kept, default=0) + 1


def _present(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _keep_file(current: Path, target: Path) -> None:
    """`current` を `target` へ退避する。退避先は上書きしない（排他的な作成。R4）。"""
    if current.is_symlink() or not current.is_file():
        raise ArtifactAlreadyExists(
            f"{current} is not a plain file; it was left as is and nothing was written"
            " (D07 §19.3・§22.1)"
        )
    try:
        os.link(current, target)
    except FileExistsError:
        raise ArtifactAlreadyExists(
            f"{target} already exists; kept records are never overwritten, and nothing was"
            " written (D07 §19.3・§22.1, R4)"
        ) from None
    current.unlink()


def keep_previous_records(directory: Path) -> None:
    """同じ版にある結末記録とレポートを同じ連番で退避する（D07 §19.3・§22.1）。

    記録票の保存が成功した直後、run を始める前に呼ぶ。こうしておくと、今回の実行が途中で
    止まったときに「結末記録もレポートも無い＝途中で止まった」がそのまま成り立つ。
    """
    directory = Path(directory)
    outcome = directory / EXPERIMENT_OUTCOME_FILE
    report = directory / REPORT_FILE
    present = [path for path in (outcome, report) if _present(path)]
    if not present:
        return
    for path in present:
        if path.is_symlink() or not path.is_file():
            raise ArtifactAlreadyExists(
                f"{path} is not a plain file; it was left as is and nothing ran (D07 §19.3)"
            )
    number = next_kept_number(directory)
    if _present(outcome):
        _keep_file(outcome, directory / f"experiment_outcome.{number}.json")
    if _present(report):
        _keep_file(report, directory / f"report.{number}.md")


def keep_previous_report(directory: Path) -> None:
    """`report.md` だけを次の連番の `report.<n>.md` へ退避する（D07 §22.1）。

    `experiment report` が内容の違うレポートを書き直すときに使う。
    """
    directory = Path(directory)
    _keep_file(directory / REPORT_FILE, directory / f"report.{next_kept_number(directory)}.md")


def ensure_experiment_directory(artifacts_root: Path, directory: Path) -> Path:
    """実験の版のディレクトリがリンクを経由しない実ディレクトリであることを確かめる（R4）。"""
    return _ensure_plain_directory(Path(artifacts_root) / "runs", Path(directory))


def require_plain_experiment_path(artifacts_root: Path, directory: Path) -> bool:
    """`runs/` より下の要素にリンクや別の種類が無いかを、**何も作らずに**確かめる（R4）。

    要素がリンク（リンク切れを含む）か、ディレクトリでないものなら `ArtifactAlreadyExists`。
    途中が無ければ `False`（版のディレクトリが無い）、すべて実ディレクトリなら `True`。
    成果物のルートディレクトリ `runs/` そのものはリンクでもよい（D06 §9.1）。
    """
    base = Path(artifacts_root) / "runs"
    current = base
    for part in Path(directory).relative_to(base).parts:
        current = current / part
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            raise ArtifactAlreadyExists(
                f"{current} is a symbolic link or not a directory; experiment records are never"
                " written through links, and nothing was written (D07 §19.1・§22.2, R4)"
            )
        if not current.exists():
            return False
    return True


def experiment_directory(root: Path, experiment_name: str, experiment_version: int) -> Path:
    """`runs/experiments/<experiment_name>/v<experiment_version>/`（D07 §19.1、D01 §10.3）。"""
    require_experiment_name(experiment_name)
    return Path(root) / "runs" / "experiments" / experiment_name / f"v{experiment_version}"


def _ensure_plain_directory(base: Path, directory: Path) -> Path:
    """`base`（成果物のルートディレクトリ `runs/`）の下に、リンクでない実ディレクトリを（無ければ）
    作る。

    記録票の保存先は同じ版の再実行で使い回す（D07 §19.3）ので、`create_artifact_directory`
    と違って**あっても失敗しない**。ただしルートディレクトリの下の要素（`experiments`・名前・版）が
    リンクや別の種類なら、リンク先に書かずに `ArtifactAlreadyExists` で失敗する（R4 と同じ境界。
    ルートディレクトリそのものはリンクでもよい。D06 §9.1）。
    """
    _make_root(base)
    current = base
    for part in directory.relative_to(base).parts:
        current = current / part
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            raise ArtifactAlreadyExists(
                f"{current} is a symbolic link or not a directory; experiment records are never"
                " written through links, and nothing was written. Replace it with a plain"
                " directory first (D07 §19.3, R4)"
            )
        current.mkdir(exist_ok=True)
    return directory


def write_new_file(path: Path, text: str) -> None:
    """ファイルを**新しく**、原子的に書く（一時ファイル＋改名。D07 §19.4 の「保存を試みる」行）。

    既にあれば何も書かずに `FileExistsError`。途中で落ちても書きかけのファイルが本来の名前で
    残らない。改名には既存を上書きしない `os.link` を使う（`os.replace` は上書きする）。
    """
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _json_text(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


def _policy_check_payload(item: PolicyCheckResult) -> dict[str, str]:
    return {
        "check": item.check.value,
        "stage": item.stage.value,
        "outcome": item.outcome.value,
        "expected": item.expected,
        "observed": item.observed,
    }


def _policy_check_of(payload: Mapping[str, Any]) -> PolicyCheckResult:
    return PolicyCheckResult(
        check=PolicyCheck(payload["check"]),
        stage=PolicyCheckStage(payload["stage"]),
        outcome=CheckOutcome(payload["outcome"]),
        expected=payload["expected"],
        observed=payload["observed"],
    )


_MEASURES = ("component_kinds", "instances", "parameters", "decision_outputs")


def _snapshot_ids_payload(value: SnapshotId | Paired[SnapshotId]) -> object:
    """記録票の snapshot（探索の実験は組の写像 `{standard, candidate}`。2026-10-21 改訂）。"""
    if isinstance(value, Paired):
        return {variant.value: item.hex for variant, item in value.items()}
    return value.hex


def _partitions_list(partitions: Mapping[str, AccessClass]) -> list[dict[str, str]]:
    return [
        {"partition": partition, "access_class": access.value}
        for partition, access in partitions.items()
    ]


def _partitions_payload(
    value: Mapping[str, AccessClass] | Paired[Mapping[str, AccessClass]],
) -> object:
    """記録票の許可 partition（探索の実験は組の写像。2026-10-21 改訂）。"""
    if isinstance(value, Paired):
        return {variant.value: _partitions_list(item) for variant, item in value.items()}
    return _partitions_list(value)


def _partitions_of(payload: object) -> dict[str, AccessClass]:
    return {
        item["partition"]: AccessClass(item["access_class"])
        for item in _list_of(payload, "allowed_partitions")
    }


def _paired_of[ValueT](
    payload: object, decoder: Callable[[Any], ValueT], label: str
) -> Paired[ValueT]:
    """組の写像 `{standard, candidate}` を読む（キーはちょうど 2 組）。"""
    item = _keys(payload, tuple(variant.value for variant in VARIANTS), label)
    return Paired(
        standard=decoder(item[Variant.STANDARD.value]),
        candidate=decoder(item[Variant.CANDIDATE.value]),
    )


def _run_variants_of[ValueT](
    payload: object, decoder: Callable[[Any], ValueT], label: str
) -> RunVariants[ValueT]:
    """実行した組の写像 `{standard, candidate}` を読む（キーはちょうど 2 組。実行していない候補の
    組は `null`。D68 §3.3）。"""
    item = _keys(payload, tuple(variant.value for variant in VARIANTS), label)
    candidate = item[Variant.CANDIDATE.value]
    return RunVariants(
        standard=decoder(item[Variant.STANDARD.value]),
        candidate=None if candidate is None else decoder(candidate),
    )


def experiment_manifest_payload(manifest: ExperimentManifest) -> dict[str, Any]:
    """記録票を JSON へ落とす（D07 §19.2 の表の項目すべて。ADR-0027）。

    **実行時刻を入れない**（D07 §19.2）。本文（`resolved_files` の `text`）はそのまま入れる。

    **探索の実験の記録票**（D09 §10.2）は、`search_plan` / `split` を解決済みの形のまま正規化形
    （D02 §9.3）の JSON の値で持ち、`evaluation_standard`・`final_holdout`・`trials` を足す。単数の
    `compiled_ref` / `expected_config_digest` は `null`。単一実行の実験の記録票の形は変えない。
    """
    compiled_ref = manifest.compiled_ref
    expected_config_digest = manifest.expected_config_digest
    if not manifest.is_search and (compiled_ref is None or expected_config_digest is None):
        raise KernelValueError(  # pragma: no cover - 記録票の構築時に検査済み
            "a single-run manifest carries compiled_ref and its config digest"
        )
    policy = manifest.research_policy_ref
    strategy = manifest.strategy_ref
    payload = {
        "schema_version": manifest.schema_version,
        "experiment_id": manifest.experiment_id.hex,
        "experiment_name": manifest.experiment_name,
        "experiment_version": manifest.experiment_version,
        "hypothesis": manifest.hypothesis,
        "research_policy_ref": {
            "id": policy.policy_id,
            "version": policy.version,
            "digest": policy.digest.hex,
        },
        "metric_set_version": manifest.metric_set_version,
        "search_plan": _canonical_json(manifest.search_plan)
        if manifest.is_search
        else manifest.search_plan,
        "split": _canonical_json(manifest.split) if manifest.is_search else manifest.split,
        "resolved_files": [
            {"role": item.role, "sha256": item.sha256, "text": item.text}
            for item in sorted(manifest.resolved_files, key=lambda item: item.role)
        ],
        "strategy_ref": {
            "id": strategy.strategy_id,
            "version": strategy.version,
            "digest": strategy.digest.hex,
        },
        "compiled_ref": None if compiled_ref is None else compiled_ref.digest.hex,
        "expected_config_digest": None
        if expected_config_digest is None
        else expected_config_digest.digest.hex,
        "snapshot_id": _snapshot_ids_payload(manifest.snapshot_id),
        "allowed_partitions": _partitions_payload(manifest.allowed_partitions),
        "complexity": {name: getattr(manifest.complexity, name) for name in _MEASURES},
        "complexity_limits": {
            name: getattr(manifest.complexity_limits, name) for name in _MEASURES
        },
        "pre_run_checks": [_policy_check_payload(item) for item in manifest.pre_run_checks],
        "code_digest": manifest.code_digest.digest.hex,
        "lock_digest": manifest.lock_digest.digest.hex,
        "env_digest": manifest.env_digest.digest.hex,
        "git_commit": manifest.git_commit,
        "git_dirty": manifest.git_dirty,
    }
    if manifest.is_search:
        payload.update(_search_manifest_items(manifest))
    # 換算の snapshot は決済通貨が口座通貨と違う実験だけ書く（D07 §19.2 の v2.17 案）。
    if manifest.conversion_snapshot_id is not None:
        assert manifest.conversion_allowed_partitions is not None  # noqa: S101 - 対で持つ
        payload["conversion_snapshot_id"] = _snapshot_ids_payload(manifest.conversion_snapshot_id)
        payload["conversion_allowed_partitions"] = _partitions_payload(
            manifest.conversion_allowed_partitions
        )
    return payload


def experiment_manifest_from_payload(payload: Mapping[str, Any]) -> ExperimentManifest:
    """保存した記録票を読み戻す。項目の欠け・型の違いは例外（`KeyError` など）になる。

    `search_plan` が JSON のオブジェクトなら探索の実験の記録票（D09 §10.2）として読む。
    """
    policy = payload["research_policy_ref"]
    strategy = payload["strategy_ref"]
    if isinstance(payload["search_plan"], Mapping):
        search = _search_manifest_values(payload)
    else:
        search = {
            "search_plan": payload["search_plan"],
            "split": payload["split"],
            "compiled_ref": CompiledStrategyRef(
                _digest_of(payload["compiled_ref"], "compiled_ref")
            ),
            "expected_config_digest": ConfigDigest(
                _digest_of(payload["expected_config_digest"], "expected_config_digest")
            ),
        }
    return ExperimentManifest(
        experiment_id=ExperimentId(_digest_of(payload["experiment_id"], "experiment_id")),
        experiment_name=payload["experiment_name"],
        experiment_version=payload["experiment_version"],
        schema_version=payload["schema_version"],
        hypothesis=payload["hypothesis"],
        research_policy_ref=PolicyRef(
            policy_kind="research",
            policy_id=policy["id"],
            version=policy["version"],
            digest=_digest_of(policy["digest"], "research_policy_ref.digest"),
        ),
        metric_set_version=payload["metric_set_version"],
        resolved_files=tuple(
            ResolvedFile(role=item["role"], text=item["text"], sha256=item["sha256"])
            for item in payload["resolved_files"]
        ),
        strategy_ref=StrategyRef(
            strategy_id=strategy["id"],
            version=strategy["version"],
            digest=_digest_of(strategy["digest"], "strategy_ref.digest"),
        ),
        snapshot_id=_paired_of(
            payload["snapshot_id"],
            lambda raw: SnapshotId(_digest_of(raw, "snapshot_id")),
            "snapshot_id",
        )
        if isinstance(payload["snapshot_id"], Mapping)
        else SnapshotId(_digest_of(payload["snapshot_id"], "snapshot_id")),
        allowed_partitions=_paired_of(
            payload["allowed_partitions"], _partitions_of, "allowed_partitions"
        )
        if isinstance(payload["allowed_partitions"], Mapping)
        else _partitions_of(payload["allowed_partitions"]),
        complexity=ComplexityMeasures(**{name: payload["complexity"][name] for name in _MEASURES}),
        complexity_limits=ComplexityLimits(
            **{name: payload["complexity_limits"][name] for name in _MEASURES}
        ),
        pre_run_checks=tuple(_policy_check_of(item) for item in payload["pre_run_checks"]),
        code_digest=CodeDigest(_digest_of(payload["code_digest"], "code_digest")),
        lock_digest=LockDigest(_digest_of(payload["lock_digest"], "lock_digest")),
        env_digest=EnvDigest(_digest_of(payload["env_digest"], "env_digest")),
        git_commit=payload["git_commit"],
        git_dirty=payload["git_dirty"],
        **search,
        **_conversion_manifest_values(payload),
    )


def _conversion_manifest_values(payload: Mapping[str, Any]) -> dict[str, Any]:
    """記録票の換算の snapshot と許可 partition（無ければ空。D07 §19.2 の v2.17 案）。"""
    if "conversion_snapshot_id" not in payload:
        return {}
    raw_id = payload["conversion_snapshot_id"]
    raw_partitions = payload["conversion_allowed_partitions"]
    return {
        "conversion_snapshot_id": _paired_of(
            raw_id,
            lambda raw: SnapshotId(_digest_of(raw, "conversion_snapshot_id")),
            "conversion_snapshot_id",
        )
        if isinstance(raw_id, Mapping)
        else SnapshotId(_digest_of(raw_id, "conversion_snapshot_id")),
        "conversion_allowed_partitions": _paired_of(
            raw_partitions, _partitions_of, "conversion_allowed_partitions"
        )
        if isinstance(raw_id, Mapping)
        else _partitions_of(raw_partitions),
    }


def _optional_hex(value: ContentDigest | None) -> str | None:
    return None if value is None else value.hex


def experiment_outcome_payload(outcome: ExperimentOutcome) -> dict[str, Any]:
    """結末記録を JSON へ落とす（D07 §19.3 の表の項目すべて）。

    探索の実験の結末記録（D09 §10.6）は `expected_run_id` が `null` で、`search` に
    `SearchOutcome` の正規化形（D02 §9.3）の JSON の値（`REJECTED_BY_POLICY` なら `null`）を持つ。
    単一実行の実験の結末記録の形は変えない（`search` のキーを持たない）。
    """
    payload: dict[str, Any] = {
        "experiment_id": outcome.experiment_id.hex,
        "status": outcome.status.value,
        "expected_run_id": _optional_hex(
            None if outcome.expected_run_id is None else outcome.expected_run_id.digest
        ),
        "code_digest": outcome.code_digest.digest.hex,
        "lock_digest": outcome.lock_digest.digest.hex,
        "env_digest": outcome.env_digest.digest.hex,
        "git_commit": outcome.git_commit,
        "git_dirty": outcome.git_dirty,
        "run_id": None if outcome.run_id is None else outcome.run_id.hex,
        "run_status": None if outcome.run_status is None else outcome.run_status.value,
        "run_reused": outcome.run_reused,
        "run_evaluation_id": _optional_hex(outcome.run_evaluation_id),
        "evaluation_status": None
        if outcome.evaluation_status is None
        else outcome.evaluation_status.value,
        "result_digest": _optional_hex(outcome.result_digest),
        "outcome_checks": [_policy_check_payload(item) for item in outcome.outcome_checks],
        "failed_checks": [check.value for check in outcome.failed_checks],
    }
    if outcome.is_search:
        payload["search"] = _canonical_json(outcome.search)
    # 局面の成果物のダイジェストは、それを持つ結末記録だけ書く（D24 §9.3、仮置き 15）。
    if outcome.regimes:
        payload["regimes"] = [
            {"variant": item.variant.value, "digest": item.digest.hex} for item in outcome.regimes
        ]
    # 取引の診断の成果物のダイジェストも、それを持つ結末記録だけ書く（D44 §6.1。実装より前の版の
    # 結末記録の形を変えない）。
    if outcome.trade_diagnostics:
        payload["trade_diagnostics"] = [
            {"variant": item.variant.value, "digest": item.digest.hex}
            for item in outcome.trade_diagnostics
        ]
    # 基準との比べの成果物のダイジェストも、それを持つ結末記録だけ書く（D45 §7.1。実装より前の版の
    # 結末記録と、基準の実験そのものの結末記録の形を変えない）。
    if outcome.baseline_comparison:
        payload["baseline_comparison"] = [
            {"variant": item.variant.value, "digest": item.digest.hex}
            for item in outcome.baseline_comparison
        ]
    # 幅の表を使った版の仮定付きの印も、それを持つ結末記録だけ書く（D50 第14.4節。実装 PR 4 の
    # 確認ページ 2 回目の答え 2 = A。固定の幅の版の結末記録の形を変えない）。
    if outcome.spread_table is not None:
        payload["spread_table"] = {
            "version_id": outcome.spread_table.version_id,
            "fill_count": outcome.spread_table.fill_count,
        }
    return payload


def _optional_digest(value: object, label: str) -> ContentDigest | None:
    return None if value is None else _digest_of(value, label)


def experiment_outcome_from_payload(payload: Mapping[str, Any]) -> ExperimentOutcome:
    """保存した結末記録を読み戻す。"""
    run_id = _optional_digest(payload["run_id"], "run_id")
    run_status = payload["run_status"]
    evaluation_status = payload["evaluation_status"]
    expected = _optional_digest(payload["expected_run_id"], "expected_run_id")
    search = payload.get("search")
    if expected is None and "search" not in payload:
        raise KernelValueError("a search outcome (expected_run_id null) carries the search item")
    return ExperimentOutcome(
        experiment_id=ExperimentId(_digest_of(payload["experiment_id"], "experiment_id")),
        status=ExperimentStatus(payload["status"]),
        expected_run_id=None if expected is None else RunId(expected),
        code_digest=CodeDigest(_digest_of(payload["code_digest"], "code_digest")),
        lock_digest=LockDigest(_digest_of(payload["lock_digest"], "lock_digest")),
        env_digest=EnvDigest(_digest_of(payload["env_digest"], "env_digest")),
        git_commit=payload["git_commit"],
        git_dirty=payload["git_dirty"],
        run_id=None if run_id is None else RunId(run_id),
        run_status=None if run_status is None else RunStatus(run_status),
        run_reused=payload["run_reused"],
        run_evaluation_id=_optional_digest(payload["run_evaluation_id"], "run_evaluation_id"),
        evaluation_status=None
        if evaluation_status is None
        else EvaluationStatus(evaluation_status),
        result_digest=_optional_digest(payload["result_digest"], "result_digest"),
        outcome_checks=tuple(_policy_check_of(item) for item in payload["outcome_checks"]),
        failed_checks=tuple(PolicyCheck(name) for name in payload["failed_checks"]),
        search=None if search is None else _exact(search, _search_outcome_of, "search"),
        regimes=tuple(
            RegimeDigest(
                variant=Variant(_str_of(entry["variant"], "regimes.variant")),
                digest=_digest_of(entry["digest"], "regimes.digest"),
            )
            for entry in _list_of(payload["regimes"], "regimes")
        )
        if "regimes" in payload
        else (),
        trade_diagnostics=tuple(
            TradeDiagnosticsDigest(
                variant=Variant(_str_of(entry["variant"], "trade_diagnostics.variant")),
                digest=_digest_of(entry["digest"], "trade_diagnostics.digest"),
            )
            for entry in _list_of(payload["trade_diagnostics"], "trade_diagnostics")
        )
        if "trade_diagnostics" in payload
        else (),
        baseline_comparison=tuple(
            BaselineComparisonDigest(
                variant=Variant(_str_of(entry["variant"], "baseline_comparison.variant")),
                digest=_digest_of(entry["digest"], "baseline_comparison.digest"),
            )
            for entry in _list_of(payload["baseline_comparison"], "baseline_comparison")
        )
        if "baseline_comparison" in payload
        else (),
        spread_table=None
        if "spread_table" not in payload
        else SpreadTableMark(
            version_id=_str_of(payload["spread_table"]["version_id"], "spread_table.version_id"),
            fill_count=int(payload["spread_table"]["fill_count"]),
        ),
    )


def _read_json_object(path: Path, label: str) -> Mapping[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise KernelValueError(f"{path} is not a readable {label} file")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise KernelValueError(f"{path} cannot be read as JSON: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise KernelValueError(f"{path} must hold a JSON object")
    return payload


def read_experiment_manifest(directory: Path) -> ExperimentManifest:
    """実験の版のディレクトリの記録票を読む。無い・読めなければ `KernelValueError`。"""
    path = Path(directory) / EXPERIMENT_MANIFEST_FILE
    payload = _read_json_object(path, "experiment manifest")
    try:
        return experiment_manifest_from_payload(payload)
    except _READ_ERRORS as exc:
        raise KernelValueError(
            f"{path} is not a valid experiment manifest: {type(exc).__name__}: {exc}"
        ) from exc


def read_experiment_outcome(directory: Path) -> ExperimentOutcome | None:
    """実験の版のディレクトリの結末記録を読む。無ければ `None`、読めなければ `KernelValueError`。"""
    path = Path(directory) / EXPERIMENT_OUTCOME_FILE
    if not (path.exists() or path.is_symlink()):
        return None
    payload = _read_json_object(path, "experiment outcome")
    try:
        return experiment_outcome_from_payload(payload)
    except _READ_ERRORS as exc:
        raise KernelValueError(
            f"{path} is not a valid experiment outcome: {type(exc).__name__}: {exc}"
        ) from exc


class TrialLedgerPlace(Protocol):
    """試行台帳の手元のファイルでない保存先（D37 §5.4。実装は `s3_trial_ledger.S3TrialLedger`）。

    読込の検査（L1〜L10）・断る理由の種類・書いた後のバイトの形は手元のファイルと同じにする
    （D37 §5.4.2 の表）。
    """

    def read(self) -> TrialLedgerContents | TrialLedgerReadFailure: ...

    def append(self, line: TrialLedgerLine) -> TrialLedgerLine | TrialLedgerAppendRefused: ...


@dataclass(frozen=True, slots=True)
class FileSystemExperimentStore:
    """1つの実験の版の記録票と結末記録の保存（D01 §4、D07 §19.3）。

    `ExperimentStore`（`evaluation.application.ports`）を構造的に満たす。保存先は
    `runs/experiments/<experiment_name>/v<experiment_version>/`（D07 §19.1）。
    """

    root: Path
    experiment_name: str
    experiment_version: int
    #: 記録票の中身から識別子を再計算する関数（D07 §19.2 の「識別の入力」。合成が渡す）。
    #: 計算できなければ `ValueError` 系を送出する（その記録票は読めないものと同じに扱う）。
    identity_of: Callable[[ExperimentManifest], ExperimentId]
    #: 試行台帳を置くリポジトリのルートディレクトリ
    #: （`<ルートディレクトリ>/research/trial_ledger.jsonl`。D09 §10.10）。探索の実験だけが使う
    #: （単一実行の実験は台帳に書かない）。
    repo_root: Path | None = None
    #: 試行台帳の保存先が手元のファイルでないとき（S3 の台帳の保存先。D37 §5.4）の保存先。
    #: 渡すと試行台帳の読み（`read_trial_ledger`）と追記（`append_trial_ledger`）だけがそこへ向き、
    #: 手元の `research/trial_ledger.jsonl` は読みも書きもしない（D37 の仮置き 41）。省くと手元の
    #: ファイル（いまどおり）。束縛の記録（`read_ledger_bindings`）は保存先によらず `--out` を読む。
    trial_ledger: TrialLedgerPlace | None = None

    @property
    def directory(self) -> Path:
        """この実験の版のディレクトリ。"""
        return experiment_directory(self.root, self.experiment_name, self.experiment_version)

    def _require_own(self, manifest: ExperimentManifest) -> None:
        if (manifest.experiment_name, manifest.experiment_version) != (
            self.experiment_name,
            self.experiment_version,
        ):
            raise KernelValueError(
                f"this store keeps {self.experiment_name} v{self.experiment_version}, not"
                f" {manifest.experiment_name} v{manifest.experiment_version}"
            )

    def save_manifest(self, manifest: ExperimentManifest) -> ManifestSaveResult:
        """記録票を保存する（D07 §19.3）。

        - 無ければ書く（一時ファイル＋改名）→ `CREATED`。
        - あり、識別子が同じなら何もしない → `ALREADY_IDENTICAL`（同じ版の再実行は正当）。
        - あり、識別子が違う、**または読めない**なら書かない → `CONFLICT`（検査 P3 の不合格。
          既存の記録票は上書きしない。読めない記録票を上書きすると、事前固定の証拠を消して
          しまう）。

        保存が成功したら、run を始める前に、同じ版に既にある結末記録を退避する（同節）。
        """
        self._require_own(manifest)
        directory = _ensure_plain_directory(Path(self.root) / "runs", self.directory)
        path = directory / EXPERIMENT_MANIFEST_FILE
        result = self._compare_existing(path, manifest)
        if result is None:
            try:
                write_new_file(path, _json_text(experiment_manifest_payload(manifest)))
                result = ManifestSaveResult.CREATED
            except FileExistsError:
                # 確かめた後に別の実行が書いた。書いたものと比べ直す。
                result = self._compare_existing(path, manifest) or ManifestSaveResult.CONFLICT
        if result is not ManifestSaveResult.CONFLICT:
            if manifest.is_search:
                # 探索の実験は「退避中」の印の回復と、探索の記録を含む退避（D09 §11.3 の Q13）。
                keep_previous_search_records(directory)
            else:
                self._keep_previous_outcome(directory)
        return result

    def _compare_existing(
        self, path: Path, manifest: ExperimentManifest
    ) -> ManifestSaveResult | None:
        """既存の記録票と比べる。**記録された識別子を信じず、中身から再計算して比べる**。

        記録票の項目（仮説など）だけを書き換えて識別子を残した記録票を「同じ内容」と読むと、
        事前固定の検査 P3 が改変を見逃す（D07 §19.3 の「内容のダイジェストが同じ」）。本文の
        SHA-256 も照合する（識別子には本文ではなく SHA-256 が入るため）。識別子の再計算には
        実験設定の値（YAML の読込）が要るので、計算は合成が `identity_of` として渡す。
        """
        if not (path.exists() or path.is_symlink()):
            return None
        try:
            existing = read_experiment_manifest(path.parent)
        except KernelValueError:
            return ManifestSaveResult.CONFLICT
        if not all(item.intact for item in existing.resolved_files):
            return ManifestSaveResult.CONFLICT
        try:
            recomputed = self.identity_of(existing)
        except ValueError:
            return ManifestSaveResult.CONFLICT
        if recomputed != existing.experiment_id:
            return ManifestSaveResult.CONFLICT
        if existing.experiment_id == manifest.experiment_id:
            return ManifestSaveResult.ALREADY_IDENTICAL
        return ManifestSaveResult.CONFLICT

    @staticmethod
    def _keep_previous_outcome(directory: Path) -> None:
        """同じ版に既にある結末記録とレポートを退避する（D07 §19.3・§22.1）。

        結末記録は `experiment_outcome.<n>.json`、レポートは `report.<n>.md` へ、**同じ n**
        で退避する（n は `next_kept_number`）。旧い記録は消さず、既存の退避先は上書きしない。
        """
        keep_previous_records(directory)

    def read_manifest(self, path: str) -> ExperimentManifest:
        """実験の版のディレクトリ `path` の記録票を読む（読めなければ `KernelValueError`）。"""
        return read_experiment_manifest(Path(path))

    def write_outcome(self, outcome: ExperimentOutcome) -> None:
        """結末記録を書く（D07 §19.3）。前の結末記録は保存時に退避済みである。"""
        directory = self.directory
        manifest = read_experiment_manifest(directory)
        if manifest.experiment_id != outcome.experiment_id:
            raise KernelValueError(
                f"the outcome belongs to the experiment {outcome.experiment_id}, but"
                f" {directory} records {manifest.experiment_id} (D07 §19.3)"
            )
        try:
            write_new_file(
                directory / EXPERIMENT_OUTCOME_FILE,
                _json_text(experiment_outcome_payload(outcome)),
            )
        except FileExistsError:
            raise ArtifactAlreadyExists(
                f"{directory / EXPERIMENT_OUTCOME_FILE} already exists; outcomes are never"
                " overwritten (D07 §19.3, R4)"
            ) from None

    # --- 探索の記録（D09 §10.3・§11.1・§11.2）------------------------------------------

    def _search_path(self, *parts: str) -> Path:
        """`search/` の下の書き先。途中の要素はリンクでない実ディレクトリとして用意する（R4）。"""
        path = search_directory(self.directory).joinpath(*parts)
        _ensure_plain_directory(Path(self.root) / "runs", path.parent)
        return path

    def write_trial_start(self, record: TrialStartRecord) -> None:
        """開始記録を書く（D09 §10.3。既にあれば何も書かずに失敗する。R4）。

        保存先は組ごとの `search/<組>/units/`（2026-10-21 改訂。実装 PR の仮置き 47）。
        """
        path = self._search_path(
            record.unit.variant.value, UNITS_DIRECTORY, unit_name(record.unit) + _START_SUFFIX
        )
        _write_new_json(path, _canonical_json(record), "a start record")

    def write_trial_run(self, record: TrialRunRecord) -> None:
        """試行記録を書く（D09 §10.3。既にあれば何も書かずに失敗する。R4）。"""
        path = self._search_path(
            record.unit.variant.value, UNITS_DIRECTORY, unit_name(record.unit) + _RUN_SUFFIX
        )
        _write_new_json(path, _canonical_json(record), "a trial record")

    def write_selection(self, variant: Variant, selection: FoldSelection) -> None:
        """組の選定記録を書く（D09 §7.5。同じ実行の中で書き換えない。既にあれば失敗する。R4）。"""
        path = self._search_path(variant.value, f"selection_f{selection.fold_index}.json")
        _write_new_json(path, _canonical_json(selection), "a selection record")

    def write_path_segment_start(self, record: PathSegmentStart) -> None:
        """経路の区間の開始記録 `search/<組>/path/s<b>.start.json`（D13 §4.7。仮置き 48。R4）。"""
        key = record.key
        path = self._search_path(
            key.variant.value, PATH_DIRECTORY, segment_name(key.segment_index) + _START_SUFFIX
        )
        _write_new_json(path, _canonical_json(record), "a path segment start record")

    def write_path_segment_end(self, record: PathSegmentEnd) -> None:
        """経路の区間の終端の記録 `search/<組>/path/s<b>.json`（D13 §4.5 の「記録」。R4）。"""
        key = record.key
        path = self._search_path(
            key.variant.value, PATH_DIRECTORY, segment_name(key.segment_index) + _RUN_SUFFIX
        )
        _write_new_json(path, _canonical_json(record), "a path segment end record")

    def write_regimes(self, report: RegimeReport) -> None:
        """組の局面の成果物 `search/regimes_<組>.json` を書く（D24 §9.3、仮置き 15。R4）。

        正規化エンコードの JSON で書き、既にあれば何も書かずに失敗する。結末記録には
        その値のダイジェストだけが入る（`read_regime_report` で読み戻して照合できる）。
        """
        if not isinstance(report, RegimeReport):
            raise KernelValueError("write_regimes requires a RegimeReport")
        path = self._search_path(regimes_name(report.variant))
        _write_new_json(path, _canonical_json(report), "a regime report")

    def write_trade_diagnostics(self, report: TradeDiagnosticsReport) -> int:
        """組の取引の診断の成果物 `search/trade_diagnostics_<組>.json` を書く（D44 §6.1。R4）。

        局面の成果物と同じく、正規化エンコードの JSON を一時ファイル＋改名で書き、既にあれば何も
        書かずに失敗する（D44 §6.2）。結末記録にはその値のダイジェストだけが入る
        （`read_trade_diagnostics` で読み戻して照合できる）。書いたファイルのバイト数を返す（診断の
        段の大きさの記録。D44 §7.3）。
        """
        if not isinstance(report, TradeDiagnosticsReport):
            raise KernelValueError("write_trade_diagnostics requires a TradeDiagnosticsReport")
        path = self._search_path(trade_diagnostics_name(report.variant))
        _write_new_json(path, _canonical_json(report), "a trade diagnostics report")
        return path.stat().st_size

    def write_baseline_comparison(self, report: BaselineComparisonReport) -> None:
        """組の基準との比べの成果物 `search/baseline_comparison_<組>.json` を書く（D45 §7.1。R4）。

        取引の診断の成果物と同じく、正規化エンコードの JSON を一時ファイル＋改名で書き、既にあれば
        何も書かずに失敗する。結末記録にはその値のダイジェストだけが入る
        （`read_baseline_comparison` で読み戻して照合できる）。
        """
        if not isinstance(report, BaselineComparisonReport):
            raise KernelValueError("write_baseline_comparison requires a BaselineComparisonReport")
        path = self._search_path(baseline_comparison_name(report.variant))
        _write_new_json(path, _canonical_json(report), "a baseline comparison report")

    def write_ledger_binding(self, binding: TrialLedgerBinding) -> None:
        """束縛の記録を書く（D09 §10.12.3 の2。W2: 一時名から排他的に作成する）。"""
        path = self._search_path(LEDGER_BINDING_FILE)
        _write_new_json(path, _canonical_json(binding), "the ledger binding")

    def write_aggregate_tables(
        self,
        manifest: ExperimentManifest,
        variant: Variant,
        selections: tuple[FoldSelection, ...],
        records: tuple[TrialRunRecord, ...],
        metrics: Mapping[TrialUnitKey, tuple[MetricRecord, ...]],
    ) -> None:
        """集約表2つを書く（D09 §11.2）。0 行でも列と型を残し、指標の値は計算し直さない。

        指標の行は、選定・判定に使った値（`metrics`）を写す。評価の成果物をここで読まない
        （読み出しは `read_evaluation_metrics` の1経路。D07 v2.11 §3、D09 §17.7.4 の4）。
        """
        self._require_own(manifest)
        if set(metrics) != {record.unit for record in records} or len(metrics) != len(records):
            raise KernelValueError(
                "the metrics given for trial_metrics must cover exactly the units of the trial"
                " records (D09 §11.2)"
            )
        if any(record.unit.variant is not variant for record in records):
            raise KernelValueError("the trial records of another variant were given")
        rows = trial_units_rows(manifest, variant, selections, records)
        units = pl.DataFrame(
            {name: [row[name] for row in rows] for name in _TRIAL_UNITS_SCHEMA},
            schema=dict(_TRIAL_UNITS_SCHEMA),
        )
        schema = _metrics_schema()
        metric_rows: list[dict[str, object]] = []
        for record in sorted(records, key=lambda item: item.unit.order):
            unit = record.unit
            for metric in metrics[unit]:
                if not isinstance(metric, MetricRecord):
                    raise KernelValueError("trial_metrics rows must be MetricRecord values")
                metric_rows.append(
                    {
                        "fold_index": unit.fold_index,
                        "phase": unit.phase.value,
                        "trial_index": unit.trial_index,
                        **flatten_row(metric),
                    }
                )
        table = pl.DataFrame(
            {name: [row[name] for row in metric_rows] for name in schema},
            schema=schema,
        )
        order = [_METRIC_ORDER[value] for value in table.get_column("metric_id").to_list()]
        table = (
            table.with_columns(pl.Series("_order", order, dtype=pl.Int64()))
            .sort(["fold_index", "phase", "trial_index", "_order"])
            .drop("_order")
        )
        if table.select(["fold_index", "phase", "trial_index", "metric_id"]).is_duplicated().any():
            raise KernelValueError("trial_metrics has a duplicated primary key (D09 §11.2)")
        _write_new_parquet(self._search_path(variant.value, TRIAL_UNITS_TABLE), units)
        _write_new_parquet(self._search_path(variant.value, TRIAL_METRICS_TABLE), table)

    # --- 試行台帳（D09 §10.10・§10.12）-------------------------------------------------

    def _ledger_root(self) -> Path:
        if self.repo_root is None:
            raise KernelValueError(
                "the trial ledger lives under the repository root; this store was built without"
                " one (D09 §10.10)"
            )
        return Path(self.repo_root)

    def read_trial_ledger(self) -> TrialLedgerContents | TrialLedgerReadFailure:
        """試行台帳を読む（D09 §10.12.1・§10.12.2。ロックは取らない）。"""
        if self.trial_ledger is not None:
            return self.trial_ledger.read()
        return read_trial_ledger_file(self._ledger_root() / TRIAL_LEDGER_PATH)

    def append_trial_ledger(
        self, line: TrialLedgerLine
    ) -> TrialLedgerLine | TrialLedgerAppendRefused:
        """1行を台帳へ追記する（D09 §10.12.1 の操作の形。S3 の保存先は D37 §5.4.2）。"""
        if self.trial_ledger is not None:
            return self.trial_ledger.append(line)
        return append_trial_ledger_file(self._ledger_root(), line)

    def read_ledger_bindings(
        self, out_base: str
    ) -> tuple[tuple[str, TrialLedgerBinding | TrialLedgerReadFailure], ...]:
        """各実験の版の束縛の記録がある最も新しい世代の束縛の記録（D09 §10.12.2 の L11）。"""
        return read_ledger_binding_records(Path(out_base))


# --- 探索の実験の記録（D09 §10.2・§10.3・§10.6・§11.1〜§11.3。段階5 実装 PR 4）-----------------

#: 探索の記録のディレクトリ（D09 §11.1）と、その中の名前。
SEARCH_DIRECTORY = "search"
UNITS_DIRECTORY = "units"
#: 連続口座の検証経路の区間の記録（`search/<組>/path/`。2026-10-21 改訂。実装 PR の仮置き 48）。
PATH_DIRECTORY = "path"
LEDGER_BINDING_FILE = "ledger_execution.json"
#: 組の局面の成果物 `search/regimes_<組>.json` の名前の頭（D24 §5.4・§9.3、仮置き 15）。
REGIMES_FILE_PREFIX = "regimes_"
#: 組の取引の診断の成果物 `search/trade_diagnostics_<組>.json` の名前の頭（D44 §6.1、仮置き 8）。
TRADE_DIAGNOSTICS_FILE_PREFIX = "trade_diagnostics_"
#: 組の基準との比べの成果物 `search/baseline_comparison_<組>.json` の名前の頭（D45 §7.1）。
BASELINE_COMPARISON_FILE_PREFIX = "baseline_comparison_"
TRIAL_UNITS_TABLE = "trial_units.parquet"
TRIAL_METRICS_TABLE = "trial_metrics.parquet"
#: 「退避中」の印（D09 §11.3 の Q13。退避の途中にだけある）。
RETREAT_MARKER_FILE = "retreat_in_progress.json"

#: 単位の記録のファイル名の鍵の部分（D09 §11.1。先頭のゼロを許さない。照合は `fullmatch`）。
UNIT_NAME = re.compile(r"f(0|[1-9][0-9]*)_(TRAIN|VALIDATION)_t(0|[1-9][0-9]*)")
_SELECTION_NAME = re.compile(r"selection_f(0|[1-9][0-9]*)\.json")
#: 区間の記録のファイル名の鍵の部分（`s<b>`。先頭のゼロを許さない）。
SEGMENT_NAME = re.compile(r"s(0|[1-9][0-9]*)")
_KEPT_SEARCH = re.compile(r"search\.([1-9][0-9]*)")
_START_SUFFIX = ".start.json"
_RUN_SUFFIX = ".json"


def unit_name(unit: TrialUnitKey) -> str:
    """単位の鍵からファイル名の鍵の部分を作る（`f<k>_<局面>_t<i>`。D09 §11.1）。"""
    return f"f{unit.fold_index}_{unit.phase.value}_t{unit.trial_index}"


def segment_name(segment_index: int) -> str:
    """区間の番号からファイル名の鍵の部分を作る（`s<b>`。実装 PR の仮置き 48）。"""
    return f"s{segment_index}"


def variant_directory(directory: Path, variant: Variant) -> Path:
    """組の探索の記録の保存先 `search/<組>/`（2026-10-21 改訂。実装 PR の仮置き 47）。"""
    return search_directory(directory) / variant.value


def unit_of_name(name: str, variant: Variant) -> TrialUnitKey:
    """ファイル名の鍵の部分（と保存先の組）から単位の鍵を読む。一致しなければ構造エラー。"""
    match = UNIT_NAME.fullmatch(name)
    if match is None:
        raise KernelValueError(
            f"{name!r} is not a unit record name f<k>_<TRAIN|VALIDATION>_t<i> (D09 §11.1)"
        )
    return TrialUnitKey(
        variant=variant,
        fold_index=int(match.group(1)),
        phase=TrialPhase(match.group(2)),
        trial_index=int(match.group(3)),
    )


def _canonical_json(value: object) -> Any:
    """正規化エンコード（D02 §9.3）した JSON の値（保存はこの形で行い、読み戻しで照合する）。"""
    return json.loads(encode(value))


def _decimal_of(value: object, label: str) -> Decimal:
    return decimal_from_str(_str_of(value, label))


def _cdigest_of(payload: object, label: str) -> ContentDigest:
    item = _keys(payload, ("algorithm", "hex"), label)
    return ContentDigest(
        algorithm=_str_of(item["algorithm"], label), hex=_str_of(item["hex"], label)
    )


def _wrapped_digest(payload: object, label: str) -> ContentDigest:
    """`{"digest": {...}}`（`CompiledStrategyRef` / `ConfigDigest` / `CodeDigest` の正規化形）。"""
    return _cdigest_of(_keys(payload, ("digest",), label)["digest"], label)


def _hex_id(value: object, label: str) -> ContentDigest:
    """ID 型の正規化形（16進 64 文字。D02 §9.3: ID 型は `__str__`）。"""
    return ContentDigest.sha256(_str_of(value, label))


def _interval_c(payload: object, label: str) -> Interval:
    item = _keys(payload, ("start", "end"), label)
    return Interval(
        start=UtcTime.parse(_str_of(item["start"], label)),
        end=UtcTime.parse(_str_of(item["end"], label)),
    )


def _parameter_value_of(payload: object, label: str) -> ParameterValue:
    item = _keys(payload, ("kind", "value"), label)
    kind = item["kind"]
    value = item["value"]
    if kind == "INT":
        return IntValue(_int_of(value, label))
    if kind == "BOOL":
        if not isinstance(value, bool):
            raise KernelValueError(f"{label} must hold a bool")
        return BoolValue(value)
    if kind == "STR":
        return StrValue(_str_of(value, label))
    if kind == "FLOAT":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise KernelValueError(f"{label} must hold a number")
        return FloatValue(float(value))
    raise KernelValueError(f"{label} has an unknown parameter value kind {kind!r}")


def _unit_key_of(payload: object, label: str) -> TrialUnitKey:
    item = _keys(payload, ("variant", "fold_index", "phase", "trial_index"), label)
    return TrialUnitKey(
        variant=Variant(item["variant"]),
        fold_index=_int_of(item["fold_index"], label),
        phase=TrialPhase(item["phase"]),
        trial_index=_int_of(item["trial_index"], label),
    )


def _search_plan_of(payload: object) -> SearchPlan:
    item = _keys(payload, ("kind", "axes", "max_trials"), "search_plan")
    return SearchPlan(
        kind=SearchPlanKind(item["kind"]),
        axes=tuple(
            ParameterAxis(
                instance_id=_str_of(axis["instance_id"], "axis.instance_id"),
                parameter=_str_of(axis["parameter"], "axis.parameter"),
                values=tuple(
                    _parameter_value_of(value, "axis.values")
                    for value in _list_of(axis["values"], "axis.values")
                ),
            )
            for axis in (
                _keys(entry, ("instance_id", "parameter", "values"), "search_plan.axes")
                for entry in _list_of(item["axes"], "search_plan.axes")
            )
        ),
        max_trials=_int_of(item["max_trials"], "search_plan.max_trials"),
    )


def _fold_of(payload: object) -> Fold:
    item = _keys(payload, ("fold_index", "train", "validation", "partial"), "fold")
    partial = item["partial"]
    if not isinstance(partial, bool):
        raise KernelValueError("fold.partial must be a bool")
    return Fold(
        fold_index=_int_of(item["fold_index"], "fold.fold_index"),
        train=_interval_c(item["train"], "fold.train"),
        validation=_interval_c(item["validation"], "fold.validation"),
        partial=partial,
    )


def _split_spec_of(payload: object) -> SplitSpec:
    item = _keys(payload, ("kind", "folds", "purge_seconds"), "split")
    return SplitSpec(
        kind=SplitKind(item["kind"]),
        folds=tuple(_fold_of(entry) for entry in _list_of(item["folds"], "split.folds")),
        purge_seconds=_int_of(item["purge_seconds"], "split.purge_seconds"),
    )


def _metric_condition_of(payload: object) -> MetricCondition:
    item = _keys(payload, ("metric", "comparator", "threshold"), "condition")
    return MetricCondition(
        metric=MetricId(item["metric"]),
        comparator=Comparator(item["comparator"]),
        threshold=_decimal_of(item["threshold"], "condition.threshold"),
    )


def _evaluation_standard_of(payload: object) -> EvaluationStandard:
    # 研究ポリシーの版 5 以上の評価基準（`regimes` を持つ。D24 §2.1）は版 5 の型へ戻す。版 4 以下の
    # 記録票の形は変えない。
    v5 = isinstance(payload, Mapping) and "regimes" in payload
    item = _keys(
        payload,
        (
            "purpose",
            "split",
            "selection",
            "validation",
            "sufficiency",
            "basis",
            "comparison_basis",
            *(("regimes",) if v5 else ()),
        ),
        "evaluation_standard",
    )
    split = _keys(
        item["split"],
        (
            "range",
            "train_seconds",
            "validation_seconds",
            "window",
            "purge_seconds",
            "min_folds",
            "partial_fold",
        ),
        "evaluation_standard.split",
    )
    selection = _keys(
        item["selection"], ("metric", "direction", "eligibility"), "evaluation_standard.selection"
    )
    validation = _keys(
        item["validation"],
        ("fold_floors", "aggregate", "path", *(_V5_VALIDATION_KEYS if v5 else ())),
        "evaluation_standard.validation",
    )
    path_rule = _keys(validation["path"], ("boundary", "floors", "aggregate"), "validation.path")
    sufficiency = _keys(item["sufficiency"], ("classes",), "evaluation_standard.sufficiency")
    standard_type: type[EvaluationStandard] = EvaluationStandardV5 if v5 else EvaluationStandard
    validation_type: type[ValidationRule] = ValidationRuleV5 if v5 else ValidationRule
    path_type: type[PathRule] = PathRuleV5 if v5 else PathRule
    standard_extra: dict[str, Any] = {"regimes": _regimes_of(item["regimes"])} if v5 else {}
    validation_extra: dict[str, Any] = _v5_validation_of(validation) if v5 else {}
    return standard_type(
        **standard_extra,
        purpose=StandardPurpose(item["purpose"]),
        split=SplitStandard(
            range=_interval_c(split["range"], "split.range"),
            train_seconds=_int_of(split["train_seconds"], "split.train_seconds"),
            validation_seconds=_int_of(split["validation_seconds"], "split.validation_seconds"),
            window=SplitWindow(split["window"]),
            purge_seconds=_int_of(split["purge_seconds"], "split.purge_seconds"),
            min_folds=_int_of(split["min_folds"], "split.min_folds"),
            partial_fold=PartialFold(split["partial_fold"]),
        ),
        selection=SelectionRule(
            metric=MetricId(selection["metric"]),
            direction=SelectionDirection(selection["direction"]),
            eligibility=tuple(
                _metric_condition_of(entry)
                for entry in _list_of(selection["eligibility"], "eligibility")
            ),
        ),
        validation=validation_type(
            **validation_extra,
            fold_floors=tuple(
                _metric_condition_of(entry)
                for entry in _list_of(validation["fold_floors"], "fold_floors")
            ),
            aggregate=tuple(
                AggregateCondition(
                    metric=MetricId(entry["metric"]),
                    statistic=FoldStatistic(entry["statistic"]),
                    comparator=Comparator(entry["comparator"]),
                    threshold=_decimal_of(entry["threshold"], "aggregate.threshold"),
                )
                for entry in (
                    _keys(raw, ("metric", "statistic", "comparator", "threshold"), "aggregate")
                    for raw in _list_of(validation["aggregate"], "aggregate")
                )
            ),
            path=path_type(
                boundary=PathBoundary(path_rule["boundary"]),
                floors=tuple(
                    _metric_condition_of(entry)
                    for entry in _list_of(path_rule["floors"], "path.floors")
                ),
                aggregate=tuple(
                    _metric_condition_of(entry)
                    for entry in _list_of(path_rule["aggregate"], "path.aggregate")
                ),
            ),
        ),
        basis=_any_policy_basis_of(item["basis"]),
        comparison_basis=_any_comparison_of(item["comparison_basis"]),
        sufficiency=SufficiencyRule(
            classes=tuple(
                FrequencyClass(
                    name=_str_of(entry["name"], "class.name"),
                    min_train_trades_per_365d=_decimal_of(
                        entry["min_train_trades_per_365d"], "class.min_train_trades_per_365d"
                    ),
                    min_validation_trades_per_fold=_int_of(
                        entry["min_validation_trades_per_fold"],
                        "class.min_validation_trades_per_fold",
                    ),
                    min_validation_trades_total=_int_of(
                        entry["min_validation_trades_total"], "class.min_validation_trades_total"
                    ),
                )
                for entry in (
                    _keys(
                        raw,
                        (
                            "name",
                            "min_train_trades_per_365d",
                            "min_validation_trades_per_fold",
                            "min_validation_trades_total",
                        ),
                        "sufficiency.classes",
                    )
                    for raw in _list_of(sufficiency["classes"], "sufficiency.classes")
                )
            )
        ),
    )


#: 版 5 以上の検証の条件が足す 3 群（D24 §2.1）。
_V5_VALIDATION_KEYS = ("loss_concentration", "neighbor_floors", "deflated_downside_ratio")


def _v5_validation_of(validation: Mapping[str, Any]) -> dict[str, Any]:
    """版 5 以上の検証の条件の 3 群を型へ戻す（D24 §2.1・§3.4・§3.5・§4）。"""
    concentration = _keys(
        validation["loss_concentration"],
        (
            "worst_fold_metric",
            "max_multiple_of_path_net",
            "applies_when_path_net_return_at_least",
        ),
        "validation.loss_concentration",
    )
    neighbor = _keys(
        validation["neighbor_floors"],
        ("neighborhood", "interval", "floors"),
        "validation.neighbor_floors",
    )
    deflated = _keys(
        validation["deflated_downside_ratio"],
        ("method", "downside_target", "correlation", "min_probability"),
        "validation.deflated_downside_ratio",
    )
    return {
        "loss_concentration": LossConcentrationRule(
            worst_fold_metric=MetricId(concentration["worst_fold_metric"]),
            max_multiple_of_path_net=_decimal_of(
                concentration["max_multiple_of_path_net"], "loss_concentration.multiple"
            ),
            applies_when_path_net_return_at_least=_decimal_of(
                concentration["applies_when_path_net_return_at_least"],
                "loss_concentration.applies_when",
            ),
        ),
        "neighbor_floors": NeighborFloorRule(
            neighborhood=Neighborhood(neighbor["neighborhood"]),
            interval=NeighborInterval(neighbor["interval"]),
            floors=tuple(
                _metric_condition_of(entry)
                for entry in _list_of(neighbor["floors"], "neighbor_floors.floors")
            ),
        ),
        "deflated_downside_ratio": DeflatedDownsideRule(
            method=DeflationMethod(deflated["method"]),
            downside_target=_decimal_of(deflated["downside_target"], "deflated.downside_target"),
            correlation=TrialCorrelation(deflated["correlation"]),
            min_probability=_decimal_of(deflated["min_probability"], "deflated.min_probability"),
        ),
    }


def _regimes_of(payload: object) -> RegimeSpec:
    """局面の値を型へ戻す（D24 §2.1）。"""
    item = _keys(payload, ("role", "timeframe", "direction", "volatility", "label_at"), "regimes")
    direction = _keys(
        item["direction"],
        ("ema_bars", "slope_bars", "atr_bars", "dead_band_atr_multiple"),
        "regimes.direction",
    )
    volatility = _keys(item["volatility"], ("atr_bars", "median_window_bars"), "regimes.volatility")
    return RegimeSpec(
        role=RegimeRole(item["role"]),
        timeframe=RegimeTimeframe(item["timeframe"]),
        direction=RegimeDirectionRule(
            ema_bars=_int_of(direction["ema_bars"], "regimes.direction.ema_bars"),
            slope_bars=_int_of(direction["slope_bars"], "regimes.direction.slope_bars"),
            atr_bars=_int_of(direction["atr_bars"], "regimes.direction.atr_bars"),
            dead_band_atr_multiple=_decimal_of(
                direction["dead_band_atr_multiple"], "regimes.direction.dead_band_atr_multiple"
            ),
        ),
        volatility=RegimeVolatilityRule(
            atr_bars=_int_of(volatility["atr_bars"], "regimes.volatility.atr_bars"),
            median_window_bars=_int_of(
                volatility["median_window_bars"], "regimes.volatility.median_window_bars"
            ),
        ),
        label_at=RegimeLabelAt(item["label_at"]),
    )


def _any_policy_basis_of(payload: object) -> PolicyBasis | PerSymbolPolicyBasis:
    """前提の記録を読む。版 4 以上の形（`symbols` を持つ。D18 §3.1）と版 3 の形を鍵で分ける。"""
    if isinstance(payload, Mapping) and "symbols" in payload:
        return _per_symbol_basis_of(payload)
    return _policy_basis_of(payload)


def _any_comparison_of(payload: object) -> FixedComparisonBasis | PerSymbolComparisonBasis:
    """比較の前提を読む。版 4 以上の形（`symbols` を持つ。D18 §3.2）と版 3 の形を鍵で分ける。

    版 6 以上の形（`symbols` と `swap` を持つ。D34 §3.2・§6）は `PerSymbolComparisonBasisV6`。
    版 7 以上の形（通貨ごとの値が `spread_table` の鍵を持つ。D50 第6.1節）は
    `PerSymbolComparisonBasisV7`。
    """
    if isinstance(payload, Mapping) and "symbols" in payload:
        if "swap" in payload and _has_spread_tables(payload["symbols"]):
            return _per_symbol_comparison_v7_of(payload)
        if "swap" in payload:
            return _per_symbol_comparison_v6_of(payload)
        return _per_symbol_comparison_of(payload)
    return _fixed_comparison_of(payload)


def _per_symbol_comparison_v6_of(payload: Mapping[str, Any]) -> PerSymbolComparisonBasisV6:
    """版 6 以上の比較の前提（版 4 以上の形 ＋ スワップの値の版。D34 §3.2・§6）。"""
    common = _per_symbol_comparison_of(
        {key: value for key, value in payload.items() if key != "swap"}
    )
    swap = _keys(
        payload["swap"],
        ("version_id", "research_part_digest", "early_period_method"),
        "comparison_basis.swap",
    )
    return PerSymbolComparisonBasisV6(
        **{item.name: getattr(common, item.name) for item in dataclass_fields(common)},
        swap=SwapBasis(
            version_id=_str_of(swap["version_id"], "comparison_basis.swap.version_id"),
            research_part_digest=_str_of(
                swap["research_part_digest"], "comparison_basis.swap.research_part_digest"
            ),
            early_period_method=_str_of(
                swap["early_period_method"], "comparison_basis.swap.early_period_method"
            ),
        ),
    )


def _has_spread_tables(symbols: object) -> bool:
    """通貨ごとの値が版 7 以上の形（`spread_table` の鍵を持つ。D50 第6.1節）か。"""
    return isinstance(symbols, list) and any(
        isinstance(entry, Mapping) and "spread_table" in entry for entry in symbols
    )


def _symbol_costs_v7_of(payload: object) -> SymbolCostsV7:
    entry = _keys(
        payload,
        (
            "symbol",
            "spread_offset",
            "spread_table",
            "entry_slippage",
            "close_slippage",
            "adverse_fill_limit",
        ),
        "comparison_basis.symbols",
    )
    table: SpreadTableBasis | None = None
    if entry["spread_table"] is not None:
        written = _keys(
            entry["spread_table"],
            ("version_id", "research_part_digest"),
            "comparison_basis.symbols.spread_table",
        )
        table = SpreadTableBasis(
            version_id=_str_of(written["version_id"], "spread_table.version_id"),
            research_part_digest=_str_of(
                written["research_part_digest"], "spread_table.research_part_digest"
            ),
        )
    return SymbolCostsV7(
        symbol=_str_of(entry["symbol"], "comparison_basis.symbols.symbol"),
        spread_offset=None
        if entry["spread_offset"] is None
        else _decimal_of(entry["spread_offset"], "spread_offset"),
        spread_table=table,
        entry_slippage=_decimal_of(entry["entry_slippage"], "entry_slippage"),
        close_slippage=_decimal_of(entry["close_slippage"], "close_slippage"),
        adverse_fill_limit=_decimal_of(entry["adverse_fill_limit"], "adverse_fill_limit"),
    )


def _per_symbol_comparison_v7_of(payload: Mapping[str, Any]) -> PerSymbolComparisonBasisV7:
    """版 7 以上の比較の前提（版 6 の形の通貨ごとの値を `SymbolCostsV7` にしたもの。

    D50 第6.1節）。共通の欄は版 6 の読み方で読み、通貨ごとの値だけを版 7 の形で読み直す。
    """
    raws = _list_of(payload["symbols"], "comparison_basis.symbols")
    symbols = tuple(_symbol_costs_v7_of(raw) for raw in raws)
    common = _per_symbol_comparison_v6_of(
        {
            **payload,
            # 版 6 の読み方は固定の幅を必ず求めるので、表の通貨の欄には読むだけの値を置く
            # （使わない。通貨ごとの値は上で版 7 の形で読んだものに差し替える）。
            "symbols": [
                {
                    key: (
                        raw["entry_slippage"] if key == "spread_offset" and value is None else value
                    )
                    for key, value in raw.items()
                    if key != "spread_table"
                }
                for raw in raws
            ],
        }
    )
    values = {item.name: getattr(common, item.name) for item in dataclass_fields(common)}
    values["symbols"] = symbols
    return PerSymbolComparisonBasisV7(**values)


def _premises_of(payload: object) -> tuple[PremiseFile, ...]:
    premises: list[PremiseFile] = []
    for raw in _list_of(payload, "basis.premises"):
        entry = _keys(raw, ("name", "version", "path", "sha256"), "basis.premises")
        version = entry["version"]
        premises.append(
            PremiseFile(
                name=_str_of(entry["name"], "premise.name"),
                version=None if version is None else _int_of(version, "premise.version"),
                path=_str_of(entry["path"], "premise.path"),
                sha256=_str_of(entry["sha256"], "premise.sha256"),
            )
        )
    return tuple(premises)


def _snapshot_pair_of(payload: object, label: str) -> Paired[SnapshotId]:
    return _paired_of(payload, lambda raw: SnapshotId(_hex_id(raw, label)), label)


def _per_symbol_basis_of(payload: object) -> PerSymbolPolicyBasis:
    item = _keys(payload, ("symbols", "conversion_snapshots", "target_series", "premises"), "basis")
    symbols = tuple(
        SymbolSnapshots(
            symbol=_str_of(entry["symbol"], "basis.symbols.symbol"),
            snapshots=_snapshot_pair_of(entry["snapshots"], "basis.symbols.snapshots"),
        )
        for entry in (
            _keys(raw, ("symbol", "snapshots"), "basis.symbols")
            for raw in _list_of(item["symbols"], "basis.symbols")
        )
    )
    return PerSymbolPolicyBasis(
        symbols=symbols,
        conversion_snapshots=_snapshot_pair_of(
            item["conversion_snapshots"], "basis.conversion_snapshots"
        ),
        target_series=tuple(
            _str_of(text, "basis.target_series")
            for text in _list_of(item["target_series"], "basis.target_series")
        ),
        premises=_premises_of(item["premises"]),
    )


def _per_symbol_comparison_of(payload: object) -> PerSymbolComparisonBasis:
    item = _keys(
        payload,
        (
            "currency",
            "initial_balance",
            "trial_risk_rate",
            "account_risk_cap",
            "commission_per_unit",
            "entry_delay_bars",
            "pivot_currency",
            "max_observation_skew_seconds",
            "symbols",
        ),
        "comparison_basis",
    )
    symbols = tuple(
        SymbolCosts(
            symbol=_str_of(entry["symbol"], "comparison_basis.symbols.symbol"),
            spread_offset=_decimal_of(entry["spread_offset"], "spread_offset"),
            entry_slippage=_decimal_of(entry["entry_slippage"], "entry_slippage"),
            close_slippage=_decimal_of(entry["close_slippage"], "close_slippage"),
            adverse_fill_limit=_decimal_of(entry["adverse_fill_limit"], "adverse_fill_limit"),
        )
        for entry in (
            _keys(
                raw,
                (
                    "symbol",
                    "spread_offset",
                    "entry_slippage",
                    "close_slippage",
                    "adverse_fill_limit",
                ),
                "comparison_basis.symbols",
            )
            for raw in _list_of(item["symbols"], "comparison_basis.symbols")
        )
    )
    return PerSymbolComparisonBasis(
        currency=_str_of(item["currency"], "comparison_basis.currency"),
        initial_balance=_decimal_of(item["initial_balance"], "initial_balance"),
        trial_risk_rate=_decimal_of(item["trial_risk_rate"], "trial_risk_rate"),
        account_risk_cap=_decimal_of(item["account_risk_cap"], "account_risk_cap"),
        commission_per_unit=_decimal_of(item["commission_per_unit"], "commission_per_unit"),
        entry_delay_bars=_int_of(item["entry_delay_bars"], "entry_delay_bars"),
        pivot_currency=_str_of(item["pivot_currency"], "pivot_currency"),
        max_observation_skew_seconds=_int_of(
            item["max_observation_skew_seconds"], "max_observation_skew_seconds"
        ),
        symbols=symbols,
    )


def _policy_basis_of(payload: object) -> PolicyBasis:
    item = _keys(payload, ("snapshots", "target_series", "premises"), "basis")
    return PolicyBasis(
        snapshots=_snapshot_pair_of(item["snapshots"], "basis.snapshots"),
        target_series=tuple(
            _str_of(text, "basis.target_series")
            for text in _list_of(item["target_series"], "basis.target_series")
        ),
        premises=_premises_of(item["premises"]),
    )


def _fixed_comparison_of(payload: object) -> FixedComparisonBasis:
    item = _keys(
        payload,
        (
            "currency",
            "initial_balance",
            "trial_risk_rate",
            "account_risk_cap",
            "spread_offset",
            "commission_per_unit",
            "entry_slippage",
            "close_slippage",
            "entry_delay_bars",
            "adverse_fill_limits",
        ),
        "comparison_basis",
    )
    limits: list[tuple[str, Decimal]] = []
    for raw in _list_of(item["adverse_fill_limits"], "comparison_basis.adverse_fill_limits"):
        pair = _list_of(raw, "comparison_basis.adverse_fill_limits")
        if len(pair) != 2:
            raise KernelValueError("an adverse fill limit is (symbol, limit)")
        limits.append((_str_of(pair[0], "symbol"), _decimal_of(pair[1], "limit")))
    return FixedComparisonBasis(
        currency=_str_of(item["currency"], "comparison_basis.currency"),
        initial_balance=_decimal_of(item["initial_balance"], "initial_balance"),
        trial_risk_rate=_decimal_of(item["trial_risk_rate"], "trial_risk_rate"),
        account_risk_cap=_decimal_of(item["account_risk_cap"], "account_risk_cap"),
        spread_offset=_decimal_of(item["spread_offset"], "spread_offset"),
        commission_per_unit=_decimal_of(item["commission_per_unit"], "commission_per_unit"),
        entry_slippage=_decimal_of(item["entry_slippage"], "entry_slippage"),
        close_slippage=_decimal_of(item["close_slippage"], "close_slippage"),
        entry_delay_bars=_int_of(item["entry_delay_bars"], "entry_delay_bars"),
        adverse_fill_limits=tuple(limits),
    )


def _final_holdout_of(payload: object) -> FinalHoldoutSpec | None:
    if payload is None:
        return None
    item = _keys(payload, ("interval", "purpose"), "final_holdout")
    return FinalHoldoutSpec(
        interval=_interval_c(item["interval"], "final_holdout.interval"),
        purpose=_str_of(item["purpose"], "final_holdout.purpose"),
    )


def _trial_plan_of(payload: object) -> TrialPlan:
    item = _keys(
        payload,
        (
            "trial_index",
            "assignment",
            "compiled_ref",
            "compile_rejections",
            "expected_config_digests",
        ),
        "trial",
    )
    assignment = _keys(item["assignment"], ("values",), "trial.assignment")
    values: list[tuple[str, str, ParameterValue]] = []
    for entry in _list_of(assignment["values"], "trial.assignment.values"):
        triple = _list_of(entry, "trial.assignment.values")
        if len(triple) != 3:
            raise KernelValueError("an assignment value is (instance_id, parameter, value)")
        values.append(
            (
                _str_of(triple[0], "instance_id"),
                _str_of(triple[1], "parameter"),
                _parameter_value_of(triple[2], "assignment value"),
            )
        )
    digests: list[tuple[TrialUnitKey, ConfigDigest]] = []
    for entry in _list_of(item["expected_config_digests"], "trial.expected_config_digests"):
        pair = _list_of(entry, "trial.expected_config_digests")
        if len(pair) != 2:
            raise KernelValueError("an expected config digest is (unit, digest)")
        digests.append(
            (
                _unit_key_of(pair[0], "expected_config_digests.unit"),
                ConfigDigest(_wrapped_digest(pair[1], "expected_config_digests.digest")),
            )
        )
    compiled = item["compiled_ref"]
    return TrialPlan(
        trial_index=_int_of(item["trial_index"], "trial.trial_index"),
        assignment=ParameterAssignment(values=tuple(values)),
        compiled_ref=None
        if compiled is None
        else CompiledStrategyRef(_wrapped_digest(compiled, "trial.compiled_ref")),
        compile_rejections=tuple(
            _str_of(text, "compile_rejections")
            for text in _list_of(item["compile_rejections"], "trial.compile_rejections")
        ),
        expected_config_digests=tuple(digests),
    )


def _exact[ValueT](raw: object, decoder: Callable[[Any], ValueT], label: str) -> ValueT:
    """正規化形の値を型へ直し、型から作り直した正規化形が元と一致することを確かめる。

    表し方の違う値（例: 同じ十進数の別の書き方）を同じ値として通さない。保存した記録票から
    識別子を再計算したときに同じ値になることの保証でもある（D07 §19.2）。
    """
    typed = decoder(raw)
    if encode(typed) != encode(raw):
        raise KernelValueError(f"{label} is not in the canonical form it was saved in")
    return typed


def _fold_selection_of(payload: object) -> FoldSelection:
    item = _keys(
        payload,
        (
            "fold_index",
            "selected_trial_index",
            "selected_value",
            "selected_train_trade_count",
            "inputs",
        ),
        "selection",
    )
    inputs: list[tuple[int, ContentDigest | None, CandidateStatus]] = []
    for entry in _list_of(item["inputs"], "selection.inputs"):
        triple = _list_of(entry, "selection.inputs")
        if len(triple) != 3:
            raise KernelValueError("a selection input is (trial_index, digest, status)")
        inputs.append(
            (
                _int_of(triple[0], "selection.inputs.trial_index"),
                None if triple[1] is None else _cdigest_of(triple[1], "selection.inputs.digest"),
                CandidateStatus(triple[2]),
            )
        )
    value = item["selected_value"]
    trial = item["selected_trial_index"]
    count = item["selected_train_trade_count"]
    return FoldSelection(
        fold_index=_int_of(item["fold_index"], "selection.fold_index"),
        selected_trial_index=None if trial is None else _int_of(trial, "selected_trial_index"),
        selected_value=None if value is None else _decimal_of(value, "selected_value"),
        selected_train_trade_count=None if count is None else _int_of(count, "trade count"),
        inputs=tuple(inputs),
    )


_CONDITION_RESULT_KEYS: Final = (
    "scope",
    "fold_index",
    "metric",
    "statistic",
    "comparator",
    "threshold",
    "observed",
    "outcome",
    "unavailable_reason",
)

#: 版 5 以上の条件の結果の型ごとの追加の項目（D24 §9.3。正規化形は型名を持たないので項目名で選ぶ）。
_V5_RESULT_KEYS: Final = (
    "neighbor_trial_index",
    "profit_factor",
    "loss_concentration",
    "deflated_downside",
)


def _optional_decimal_c(value: object, label: str) -> Decimal | None:
    return None if value is None else _decimal_of(value, label)


def _path_trade_totals_of(payload: object) -> PathTradeTotals:
    item = _keys(
        payload,
        (
            "wins",
            "losses",
            "closed_count",
            "settlement_count",
            "win_count",
            "loss_count",
        ),
        "path trades",
    )
    return PathTradeTotals(
        wins=_money_c(item["wins"], "path.trades.wins"),
        losses=_money_c(item["losses"], "path.trades.losses"),
        closed_count=_int_of(item["closed_count"], "path.trades.closed_count"),
        settlement_count=_int_of(item["settlement_count"], "path.trades.settlement_count"),
        win_count=_int_of(item["win_count"], "path.trades.win_count"),
        loss_count=_int_of(item["loss_count"], "path.trades.loss_count"),
    )


def _loss_concentration_detail_of(payload: object) -> LossConcentrationDetail:
    item = _keys(
        payload,
        (
            "worst_fold_loss",
            "worst_fold_index",
            "path_net_return",
            "applies_when_at_least",
            "folds",
        ),
        "loss_concentration",
    )
    index = item["worst_fold_index"]
    return LossConcentrationDetail(
        worst_fold_loss=_optional_decimal_c(item["worst_fold_loss"], "worst_fold_loss"),
        worst_fold_index=None if index is None else _int_of(index, "worst_fold_index"),
        path_net_return=_optional_decimal_c(item["path_net_return"], "path_net_return"),
        applies_when_at_least=_decimal_of(item["applies_when_at_least"], "applies_when_at_least"),
        folds=_int_of(item["folds"], "loss_concentration.folds"),
    )


def _deflated_downside_detail_of(payload: object) -> DeflatedDownsideDetail:
    item = _keys(
        payload,
        (
            "trial_count",
            "observations",
            "ratio",
            "sigma",
            "mean_correlation",
            "correlation_pairs",
            "excluded_pairs",
            "effective_trials",
            "variance",
            "variance_folds",
            "benchmark",
            "probability",
            "unavailable_reason",
        ),
        "deflated_downside",
    )
    observations = item["observations"]
    reason = item["unavailable_reason"]
    return DeflatedDownsideDetail(
        trial_count=_int_of(item["trial_count"], "deflated_downside.trial_count"),
        observations=None
        if observations is None
        else _int_of(observations, "deflated_downside.observations"),
        ratio=_optional_decimal_c(item["ratio"], "deflated_downside.ratio"),
        sigma=_optional_decimal_c(item["sigma"], "deflated_downside.sigma"),
        mean_correlation=_optional_decimal_c(item["mean_correlation"], "mean_correlation"),
        correlation_pairs=_int_of(item["correlation_pairs"], "correlation_pairs"),
        excluded_pairs=_int_of(item["excluded_pairs"], "excluded_pairs"),
        effective_trials=_optional_decimal_c(item["effective_trials"], "effective_trials"),
        variance=_optional_decimal_c(item["variance"], "deflated_downside.variance"),
        variance_folds=_int_of(item["variance_folds"], "variance_folds"),
        benchmark=_optional_decimal_c(item["benchmark"], "deflated_downside.benchmark"),
        probability=_optional_decimal_c(item["probability"], "deflated_downside.probability"),
        unavailable_reason=None if reason is None else MetricUnavailableReason(reason),
    )


def _condition_result_of(payload: object) -> ConditionResult:
    """条件 1 件の結果（版 4 以下の形と、版 5 以上の 4 つの型。D24 §9.3）。"""
    if not isinstance(payload, Mapping):
        raise KernelValueError("condition_result must be a JSON object")
    extra = [key for key in _V5_RESULT_KEYS if key in payload]
    if len(extra) > 1:
        raise KernelValueError(f"condition_result has more than one v5 item: {extra}")
    item = _keys(payload, (*_CONDITION_RESULT_KEYS, *extra), "condition_result")
    fold = item["fold_index"]
    statistic = item["statistic"]
    observed = item["observed"]
    reason = item["unavailable_reason"]
    fields: dict[str, Any] = {
        "scope": ConditionScope(item["scope"]),
        "fold_index": None if fold is None else _int_of(fold, "condition_result.fold_index"),
        "metric": MetricId(item["metric"]),
        "statistic": None if statistic is None else FoldStatistic(statistic),
        "comparator": Comparator(item["comparator"]),
        "threshold": _decimal_of(item["threshold"], "condition_result.threshold"),
        "observed": None
        if observed is None
        else _decimal_of(observed, "condition_result.observed"),
        "outcome": ConditionOutcome(item["outcome"]),
        "unavailable_reason": None if reason is None else MetricUnavailableReason(reason),
    }
    if "neighbor_trial_index" in item:
        neighbor = item["neighbor_trial_index"]
        return NeighborConditionResult(
            **fields,
            neighbor_trial_index=None
            if neighbor is None
            else _int_of(neighbor, "condition_result.neighbor_trial_index"),
        )
    if "profit_factor" in item:
        return ProfitFactorResult(
            **fields, profit_factor=_path_trade_totals_of(item["profit_factor"])
        )
    if "loss_concentration" in item:
        return LossConcentrationResult(
            **fields,
            loss_concentration=_loss_concentration_detail_of(item["loss_concentration"]),
        )
    if "deflated_downside" in item:
        return DeflatedDownsideResult(
            **fields, deflated_downside=_deflated_downside_detail_of(item["deflated_downside"])
        )
    return ConditionResult(**fields)


def _shortfall_of(payload: object) -> SufficiencyShortfall:
    item = _keys(
        payload,
        ("kind", "fold_index", "trial_index", "metric", "reason", "required", "observed"),
        "shortfall",
    )

    def optional_int(key: str) -> int | None:
        value = item[key]
        return None if value is None else _int_of(value, f"shortfall.{key}")

    return SufficiencyShortfall(
        kind=SufficiencyShortfallKind(item["kind"]),
        fold_index=optional_int("fold_index"),
        trial_index=optional_int("trial_index"),
        metric=None if item["metric"] is None else MetricId(item["metric"]),
        reason=None if item["reason"] is None else MetricUnavailableReason(item["reason"]),
        required=optional_int("required"),
        observed=optional_int("observed"),
    )


def _money_c(payload: object, label: str) -> Money:
    item = _keys(payload, ("amount", "currency"), label)
    return Money(_decimal_of(item["amount"], label), CurrencyCode(_str_of(item["currency"], label)))


def _optional_money_c(payload: object, label: str) -> Money | None:
    return None if payload is None else _money_c(payload, label)


def _metric_value_c(payload: object, label: str) -> MetricValue:
    """経路の指標の値（比率か値なし）の正規化形を読む。"""
    if not isinstance(payload, Mapping):
        raise KernelValueError(f"{label} must be a JSON object")
    if "reason" in payload:
        item = _keys(payload, ("kind", "reason"), label)
        return Unavailable(
            kind=MetricKind(item["kind"]), reason=MetricUnavailableReason(item["reason"])
        )
    item = _keys(payload, ("kind", "ratio"), label)
    if MetricKind(item["kind"]) is not MetricKind.RATIO:
        raise KernelValueError(f"{label}: a path metric is a ratio")
    return RatioValue(ratio=_decimal_of(item["ratio"], label))


def _optional_bool(value: object, label: str) -> bool | None:
    if value is None or isinstance(value, bool):
        return value
    raise KernelValueError(f"{label} must be a bool or null")


def _path_row_of(payload: object) -> PathSegmentRow:
    item = _keys(
        payload,
        (
            "segment_index",
            "fold_indices",
            "trial_index",
            "interval",
            "initial_balance",
            "end_balance",
            "carried_boundaries",
            "settlement_count",
            "settlement_cost",
            "trade_count",
            "run_id",
            "run_reused",
        ),
        "path segment",
    )
    trial = item["trial_index"]
    trades = item["trade_count"]
    run_id = item["run_id"]
    return PathSegmentRow(
        segment_index=_int_of(item["segment_index"], "segment.segment_index"),
        fold_indices=tuple(
            _int_of(value, "segment.fold_indices")
            for value in _list_of(item["fold_indices"], "segment.fold_indices")
        ),
        trial_index=None if trial is None else _int_of(trial, "segment.trial_index"),
        interval=_interval_c(item["interval"], "segment.interval"),
        initial_balance=_money_c(item["initial_balance"], "segment.initial_balance"),
        end_balance=_optional_money_c(item["end_balance"], "segment.end_balance"),
        carried_boundaries=_int_of(item["carried_boundaries"], "segment.carried_boundaries"),
        settlement_count=_int_of(item["settlement_count"], "segment.settlement_count"),
        settlement_cost=_optional_money_c(item["settlement_cost"], "segment.settlement_cost"),
        trade_count=None if trades is None else _int_of(trades, "segment.trade_count"),
        run_id=None if run_id is None else RunId(_hex_id(run_id, "segment.run_id")),
        run_reused=_optional_bool(item["run_reused"], "segment.run_reused"),
    )


def _path_summary_of(payload: object) -> PathSummary:
    """経路の要約（版 4 以下の形と、取引の集合の要約 `trades` を持つ版 5 以上の形。D24 §9.3）。"""
    names = (
        "segments",
        "end",
        "end_segment",
        "end_reason",
        "metrics",
        "trade_count",
        "final_balance",
    )
    v5 = isinstance(payload, Mapping) and "trades" in payload
    item = _keys(payload, (*names, "trades") if v5 else names, "path")
    metrics: list[tuple[MetricId, MetricValue]] = []
    for raw in _list_of(item["metrics"], "path.metrics"):
        pair = _list_of(raw, "path.metrics")
        if len(pair) != 2:
            raise KernelValueError("a path metric is (metric, value)")
        metrics.append((MetricId(pair[0]), _metric_value_c(pair[1], "path.metrics")))
    end_segment = item["end_segment"]
    reason = item["end_reason"]
    trades = item["trade_count"]
    fields: dict[str, Any] = {
        "segments": tuple(_path_row_of(raw) for raw in _list_of(item["segments"], "path.segments")),
        "end": PathEnd(item["end"]),
        "end_segment": None if end_segment is None else _int_of(end_segment, "path.end_segment"),
        "end_reason": None if reason is None else _str_of(reason, "path.end_reason"),
        "metrics": tuple(metrics),
        "trade_count": None if trades is None else _int_of(trades, "path.trade_count"),
        "final_balance": _optional_money_c(item["final_balance"], "path.final_balance"),
    }
    if v5:
        totals = item["trades"]
        return PathSummaryV5(
            **fields, trades=None if totals is None else _path_trade_totals_of(totals)
        )
    return PathSummary(**fields)


def _variant_outcome_of(payload: object) -> VariantOutcome:
    item = _keys(
        payload,
        (
            "variant",
            "selections",
            "fold_verdicts",
            "verdict",
            "frequency",
            "condition_results",
            "shortfalls",
            "trial_counts",
            "purpose",
            "profitability",
            "evidence",
            "hold",
            "path",
        ),
        "search variant",
    )
    verdicts: list[tuple[int, FoldVerdict]] = []
    for entry in _list_of(item["fold_verdicts"], "search.fold_verdicts"):
        pair = _list_of(entry, "search.fold_verdicts")
        if len(pair) != 2:
            raise KernelValueError("a fold verdict is (fold_index, verdict)")
        verdicts.append((_int_of(pair[0], "fold_verdicts.fold_index"), FoldVerdict(pair[1])))
    counts: list[tuple[TrialStatus, int]] = []
    for entry in _list_of(item["trial_counts"], "search.trial_counts"):
        pair = _list_of(entry, "search.trial_counts")
        if len(pair) != 2:
            raise KernelValueError("a trial count is (status, count)")
        counts.append((TrialStatus(pair[0]), _int_of(pair[1], "trial_counts.count")))
    frequency = item["frequency"]
    if frequency is not None:
        found = _keys(frequency, ("class_name", "train_trade_count", "train_seconds"), "frequency")
        assessment: FrequencyAssessment | None = FrequencyAssessment(
            class_name=_str_of(found["class_name"], "frequency.class_name"),
            train_trade_count=_int_of(found["train_trade_count"], "frequency.train_trade_count"),
            train_seconds=_int_of(found["train_seconds"], "frequency.train_seconds"),
        )
    else:
        assessment = None
    return VariantOutcome(
        variant=Variant(item["variant"]),
        selections=tuple(
            _fold_selection_of(entry) for entry in _list_of(item["selections"], "selections")
        ),
        fold_verdicts=tuple(verdicts),
        verdict=SearchVerdict(item["verdict"]),
        frequency=assessment,
        condition_results=tuple(
            _condition_result_of(entry)
            for entry in _list_of(item["condition_results"], "condition_results")
        ),
        shortfalls=tuple(
            _shortfall_of(entry) for entry in _list_of(item["shortfalls"], "shortfalls")
        ),
        trial_counts=tuple(counts),
        purpose=StandardPurpose(item["purpose"]),
        profitability=ProfitabilityAxis(item["profitability"]),
        evidence=EvidenceAxis(item["evidence"]),
        hold=_optional_bool(item["hold"], "search.hold"),
        path=_path_summary_of(item["path"]),
    )


def _search_outcome_of(payload: object) -> SearchOutcome:
    item = _keys(payload, ("variants", "combined", "ledger_execution", "purpose"), "search")
    combined = _keys(item["combined"], ("verdict", "split", "hold"), "search.combined")
    split = combined["split"]
    if not isinstance(split, bool):
        raise KernelValueError("search.combined.split must be a bool")
    return SearchOutcome(
        variants=_run_variants_of(item["variants"], _variant_outcome_of, "search.variants"),
        combined=CombinedVerdict(
            verdict=SearchVerdict(combined["verdict"]),
            split=split,
            hold=_optional_bool(combined["hold"], "search.combined.hold"),
        ),
        ledger_execution=_int_of(item["ledger_execution"], "search.ledger_execution"),
        purpose=StandardPurpose(item["purpose"]),
    )


def _close_line_c(payload: object) -> HypotheticalCloseLine:
    item = _keys(
        payload,
        (
            "position_id",
            "side",
            "quantity",
            "reference_bid",
            "exit_price",
            "commission",
            "slippage",
            "profit",
        ),
        "settlement line",
    )
    quantity = _keys(item["quantity"], ("units",), "settlement.quantity")
    reference = _keys(item["reference_bid"], ("value",), "settlement.reference_bid")
    exit_price = _keys(item["exit_price"], ("value",), "settlement.exit_price")
    return HypotheticalCloseLine(
        position_id=PositionId.parse(_str_of(item["position_id"], "settlement.position_id")),
        side=OrderSide(item["side"]),
        quantity=Quantity(_decimal_of(quantity["units"], "settlement.quantity")),
        reference_bid=Price(_decimal_of(reference["value"], "settlement.reference_bid")),
        exit_price=Price(_decimal_of(exit_price["value"], "settlement.exit_price")),
        commission=_money_c(item["commission"], "settlement.commission"),
        slippage=_money_c(item["slippage"], "settlement.slippage"),
        profit=_money_c(item["profit"], "settlement.profit"),
    )


def _segment_key_of(payload: object, label: str) -> PathSegmentKey:
    item = _keys(payload, ("variant", "segment_index"), label)
    return PathSegmentKey(
        variant=Variant(item["variant"]),
        segment_index=_int_of(item["segment_index"], f"{label}.segment_index"),
    )


def _segment_start_of(payload: object) -> PathSegmentStart:
    item = _keys(
        payload,
        (
            "experiment_id",
            "key",
            "fold_indices",
            "trial_index",
            "compiled_ref",
            "interval",
            "initial_balance",
            "run_end",
            "config_digest",
            "expected_run_id",
        ),
        "segment start record",
    )
    return PathSegmentStart(
        experiment_id=ExperimentId(_hex_id(item["experiment_id"], "experiment_id")),
        key=_segment_key_of(item["key"], "segment start record.key"),
        fold_indices=tuple(
            _int_of(value, "fold_indices")
            for value in _list_of(item["fold_indices"], "fold_indices")
        ),
        trial_index=_int_of(item["trial_index"], "trial_index"),
        compiled_ref=CompiledStrategyRef(_wrapped_digest(item["compiled_ref"], "compiled_ref")),
        interval=_interval_c(item["interval"], "interval"),
        initial_balance=_money_c(item["initial_balance"], "initial_balance"),
        run_end=RunEndMode(item["run_end"]),
        config_digest=ConfigDigest(_wrapped_digest(item["config_digest"], "config_digest")),
        expected_run_id=RunId(_hex_id(item["expected_run_id"], "expected_run_id")),
    )


def _segment_end_of(payload: object) -> PathSegmentEnd:
    item = _keys(
        payload,
        (
            "experiment_id",
            "key",
            "expected_run_id",
            "run_id",
            "run_status",
            "run_reused",
            "run_evaluation_id",
            "evaluation_status",
            "result_digest",
            "final_balance",
            "final_equity",
            "settlement_lines",
            "settled_equity",
            "trade_count",
            "outcome_checks",
        ),
        "segment end record",
    )
    reused = item["run_reused"]
    if not isinstance(reused, bool):
        raise KernelValueError("segment end record.run_reused must be a bool")
    evaluation = item["run_evaluation_id"]
    evaluation_status = item["evaluation_status"]
    result_digest = item["result_digest"]
    trades = item["trade_count"]
    return PathSegmentEnd(
        experiment_id=ExperimentId(_hex_id(item["experiment_id"], "experiment_id")),
        key=_segment_key_of(item["key"], "segment end record.key"),
        expected_run_id=RunId(_hex_id(item["expected_run_id"], "expected_run_id")),
        run_id=RunId(_hex_id(item["run_id"], "run_id")),
        run_status=RunStatus(item["run_status"]),
        run_reused=reused,
        run_evaluation_id=None
        if evaluation is None
        else _cdigest_of(evaluation, "run_evaluation_id"),
        evaluation_status=None
        if evaluation_status is None
        else EvaluationStatus(evaluation_status),
        result_digest=None if result_digest is None else _cdigest_of(result_digest, "digest"),
        final_balance=_optional_money_c(item["final_balance"], "final_balance"),
        final_equity=_optional_money_c(item["final_equity"], "final_equity"),
        settlement_lines=tuple(
            _close_line_c(raw) for raw in _list_of(item["settlement_lines"], "settlement_lines")
        ),
        settled_equity=_optional_money_c(item["settled_equity"], "settled_equity"),
        trade_count=None if trades is None else _int_of(trades, "trade_count"),
        outcome_checks=tuple(
            _policy_check_c(entry) for entry in _list_of(item["outcome_checks"], "outcome_checks")
        ),
    )


def _policy_check_c(payload: object) -> PolicyCheckResult:
    item = _keys(payload, ("check", "stage", "outcome", "expected", "observed"), "check")
    return _policy_check_of(item)


def _start_record_of(payload: object) -> TrialStartRecord:
    item = _keys(payload, ("experiment_id", "unit", "expected_run_id"), "start record")
    return TrialStartRecord(
        experiment_id=ExperimentId(_hex_id(item["experiment_id"], "experiment_id")),
        unit=_unit_key_of(item["unit"], "start record.unit"),
        expected_run_id=RunId(_hex_id(item["expected_run_id"], "expected_run_id")),
    )


def _run_record_of(payload: object) -> TrialRunRecord:
    item = _keys(
        payload,
        (
            "experiment_id",
            "unit",
            "status",
            "expected_run_id",
            "run_id",
            "run_status",
            "run_reused",
            "run_evaluation_id",
            "evaluation_status",
            "result_digest",
            "outcome_checks",
        ),
        "trial record",
    )
    reused = item["run_reused"]
    if not isinstance(reused, bool):
        raise KernelValueError("trial record.run_reused must be a bool")
    return TrialRunRecord(
        experiment_id=ExperimentId(_hex_id(item["experiment_id"], "experiment_id")),
        unit=_unit_key_of(item["unit"], "trial record.unit"),
        status=TrialStatus(item["status"]),
        expected_run_id=RunId(_hex_id(item["expected_run_id"], "expected_run_id")),
        run_id=RunId(_hex_id(item["run_id"], "run_id")),
        run_status=RunStatus(item["run_status"]),
        run_reused=reused,
        run_evaluation_id=_cdigest_of(item["run_evaluation_id"], "run_evaluation_id"),
        evaluation_status=EvaluationStatus(item["evaluation_status"]),
        result_digest=_cdigest_of(item["result_digest"], "result_digest"),
        outcome_checks=tuple(
            _policy_check_c(entry) for entry in _list_of(item["outcome_checks"], "outcome_checks")
        ),
    )


def _binding_of(payload: object) -> TrialLedgerBinding:
    item = _keys(
        payload,
        ("schema_version", "experiment_id", "execution", "started_line_digest"),
        "ledger binding",
    )
    return TrialLedgerBinding(
        schema_version=_int_of(item["schema_version"], "ledger binding.schema_version"),
        experiment_id=ExperimentId(_hex_id(item["experiment_id"], "experiment_id")),
        execution=_int_of(item["execution"], "ledger binding.execution"),
        started_line_digest=_cdigest_of(item["started_line_digest"], "started_line_digest"),
    )


def _policy_ref_c(payload: object, label: str) -> PolicyRef:
    item = _keys(payload, ("policy_kind", "policy_id", "version", "digest"), label)
    return PolicyRef(
        policy_kind=_str_of(item["policy_kind"], label),
        policy_id=_str_of(item["policy_id"], label),
        version=_int_of(item["version"], label),
        digest=_cdigest_of(item["digest"], label),
    )


def _optional_table_ref_of[RefT: (SwapTableRef, SpreadTableRef)](
    payload: object, ref_type: type[RefT], label: str
) -> RefT | None:
    if payload is None:
        return None
    item = _keys(payload, ("version_id", "research_part_digest"), label)
    return ref_type(
        version_id=_str_of(item["version_id"], label),
        research_part_digest=_str_of(item["research_part_digest"], label),
    )


def _basis_of(payload: object, shape: type[ComparisonBasis]) -> ComparisonBasis:
    """比較の前提を、その行の形式版の型（`ledger_basis_type`）のまま読む（欄を補わない）。"""
    item = _keys(payload, tuple(shape.__dataclass_fields__), "basis")
    table = item["time_rule_table_ref"]
    table_ref: TimeRuleTableRef | None = None
    if table is not None:
        found = _keys(table, ("table_id", "version", "sha256", "variant"), "time_rule_table_ref")
        table_ref = TimeRuleTableRef(
            table_id=_str_of(found["table_id"], "time_rule_table_ref.table_id"),
            version=_int_of(found["version"], "time_rule_table_ref.version"),
            sha256=_str_of(found["sha256"], "time_rule_table_ref.sha256"),
            variant=TimeRuleVariant(found["variant"]),
        )
    timeframe_refs = tuple(
        TimeframeRef.parse(_str_of(text, "basis.timeframe_def_refs"))
        for text in _list_of(item["timeframe_def_refs"], "basis.timeframe_def_refs")
    )
    strategy = _keys(item["strategy_ref"], ("strategy_id", "version", "digest"), "strategy_ref")
    account = _keys(item["account"], ("account_id", "currency", "initial_balance"), "account")
    balance = _keys(account["initial_balance"], ("amount", "currency"), "initial_balance")
    symbol_spec = _keys(item["symbol_spec_ref"], ("symbol", "version", "digest"), "symbol_spec")
    snapshot = _keys(item["snapshot_ref"], ("snapshot_id",), "snapshot_ref")
    common: dict[str, Any] = dict(
        research_policy_ref=_policy_ref_c(item["research_policy_ref"], "research_policy_ref"),
        metric_set_version=_int_of(item["metric_set_version"], "basis.metric_set_version"),
        snapshot_ref=SnapshotRef(snapshot_id=SnapshotId(_hex_id(snapshot["snapshot_id"], "id"))),
        strategy_ref=StrategyRef(
            strategy_id=_str_of(strategy["strategy_id"], "strategy_ref.strategy_id"),
            version=_int_of(strategy["version"], "strategy_ref.version"),
            digest=_cdigest_of(strategy["digest"], "strategy_ref.digest"),
        ),
        execution_series=_series_of(
            _str_of(item["execution_series"], "basis.execution_series"),
            {ref.id: ref for ref in timeframe_refs},
        ),
        seed=_int_of(item["seed"], "basis.seed"),
        account=AccountSpec(
            account_id=AccountId(_str_of(account["account_id"], "account.account_id")),
            currency=CurrencyCode(_str_of(account["currency"], "account.currency")),
            initial_balance=Money(
                _decimal_of(balance["amount"], "initial_balance.amount"),
                CurrencyCode(_str_of(balance["currency"], "initial_balance.currency")),
            ),
        ),
        risk_policy_ref=_policy_ref_c(item["risk_policy_ref"], "risk_policy_ref"),
        execution_policy_ref=_policy_ref_c(item["execution_policy_ref"], "execution_policy_ref"),
        cost_model_ref=_policy_ref_c(item["cost_model_ref"], "cost_model_ref"),
        conversion_policy_ref=_policy_ref_c(item["conversion_policy_ref"], "conversion_policy_ref"),
        delay_scenario_ref=_policy_ref_c(item["delay_scenario_ref"], "delay_scenario_ref"),
        symbol_spec_ref=SymbolSpecRef(
            symbol=Symbol(_str_of(symbol_spec["symbol"], "symbol_spec_ref.symbol")),
            version=_int_of(symbol_spec["version"], "symbol_spec_ref.version"),
            digest=_cdigest_of(symbol_spec["digest"], "symbol_spec_ref.digest"),
        ),
        calendar_ref=_str_of(item["calendar_ref"], "basis.calendar_ref"),
        timeframe_def_refs=timeframe_refs,
        code_digest=CodeDigest(_wrapped_digest(item["code_digest"], "basis.code_digest")),
        lock_digest=LockDigest(_wrapped_digest(item["lock_digest"], "basis.lock_digest")),
        env_digest=EnvDigest(_wrapped_digest(item["env_digest"], "basis.env_digest")),
        variant=Variant(item["variant"]),
        time_rule_table_ref=table_ref,
        run_end=RunEndMode(item["run_end"]),
    )
    if not issubclass(shape, ComparisonBasisV6):
        return shape(**common)
    conversion = item["conversion_snapshot_ref"]
    if conversion is not None:
        found = _keys(conversion, ("snapshot_id",), "conversion_snapshot_ref")
        conversion = SnapshotRef(snapshot_id=SnapshotId(_hex_id(found["snapshot_id"], "id")))
    return shape(
        **common,
        conversion_snapshot_ref=conversion,
        swap_table_ref=_optional_table_ref_of(
            item["swap_table_ref"], SwapTableRef, "swap_table_ref"
        ),
        spread_table_ref=_optional_table_ref_of(
            item["spread_table_ref"], SpreadTableRef, "spread_table_ref"
        ),
    )


def _lineage_of(payload: object) -> Lineage | None:
    if payload is None:
        return None
    item = _keys(
        payload, ("derived_from", "change_kinds", "viewed_before", "note_digest"), "lineage"
    )
    source = item["derived_from"]
    derived: LineageSource | None = None
    if source is not None:
        found = _keys(source, ("experiment_id", "execution"), "lineage.derived_from")
        derived = LineageSource(
            experiment_id=ExperimentId(_hex_id(found["experiment_id"], "derived_from")),
            execution=_int_of(found["execution"], "lineage.derived_from.execution"),
        )
    note = item["note_digest"]
    return Lineage(
        derived_from=derived,
        change_kinds=tuple(
            ChangeKind(value) for value in _list_of(item["change_kinds"], "change_kinds")
        ),
        viewed_before=tuple(
            _interval_c(raw, "lineage.viewed_before")
            for raw in _list_of(item["viewed_before"], "lineage.viewed_before")
        ),
        note_digest=None if note is None else _cdigest_of(note, "lineage.note_digest"),
    )


def _variant_ledger_result_of(payload: object) -> VariantLedgerResult:
    item = _keys(
        payload,
        ("status", "verdict", "frequency_class", "profitability", "evidence", "hold"),
        "results.variant",
    )
    frequency_class = item["frequency_class"]
    return VariantLedgerResult(
        status=ExperimentStatus(item["status"]),
        verdict=SearchVerdict(item["verdict"]),
        frequency_class=None
        if frequency_class is None
        else _str_of(frequency_class, "results.frequency_class"),
        profitability=ProfitabilityAxis(item["profitability"]),
        evidence=EvidenceAxis(item["evidence"]),
        hold=_optional_bool(item["hold"], "results.hold"),
    )


def _ledger_results_of(payload: object) -> LedgerResults | None:
    if payload is None:
        return None
    item = _keys(payload, ("split", "hold", "variants"), "results")
    split = item["split"]
    if not isinstance(split, bool):
        raise KernelValueError("results.split must be a bool")
    return LedgerResults(
        split=split,
        hold=_optional_bool(item["hold"], "results.hold"),
        variants=_run_variants_of(item["variants"], _variant_ledger_result_of, "results.variants"),
    )


def ledger_entry_of(payload: object) -> TrialLedgerEntry:
    """台帳の行の `entry`（正規化形の JSON の値）を型に直す（D09 §10.12.2 の L4）。

    行は、書いたときの形式版の型のまま読む（`LEDGER_ENTRY_TYPES`。D46 の決定 D46-R7。古い版の行に
    欄を補わない）。未知のキー・欠けたキー・型の不一致・語彙外の値・読めない `schema_version`
    （形式版 1 の行は読込で止める。実装 PR の仮置き 55）は `KernelValueError`（`ValueError` 系）。
    行の種類ごとの形と判定と用途の組は見ない（L5・L10）。
    """
    version = _int_of(
        payload.get("schema_version") if isinstance(payload, dict) else None,
        "entry.schema_version",
    )
    shape = LEDGER_ENTRY_TYPES.get(version)
    if shape is None:
        raise KernelValueError(f"the ledger entry has the unknown schema_version {version}")
    item = _keys(payload, tuple(shape.__dataclass_fields__), "ledger entry")
    status = item["status"]
    verdict = item["verdict"]
    frequency_class = item["frequency_class"]
    common: dict[str, Any] = {
        "schema_version": version,
        "event": TrialLedgerEvent(item["event"]),
        "experiment_id": ExperimentId(_hex_id(item["experiment_id"], "entry.experiment_id")),
        "execution": _int_of(item["execution"], "entry.execution"),
        "execution_nonce": _str_of(item["execution_nonce"], "entry.execution_nonce"),
        "experiment_name": _str_of(item["experiment_name"], "entry.experiment_name"),
        "experiment_version": _int_of(item["experiment_version"], "entry.experiment_version"),
        "strategy_id": _str_of(item["strategy_id"], "entry.strategy_id"),
        "basis": _paired_of(
            item["basis"], lambda raw: _basis_of(raw, ledger_basis_type(version)), "entry.basis"
        ),
        "trial_count": _int_of(item["trial_count"], "entry.trial_count"),
        "search_plan_digest": _cdigest_of(item["search_plan_digest"], "entry.search_plan_digest"),
        "validation_intervals": tuple(
            _interval_c(raw, "entry.validation_intervals")
            for raw in _list_of(item["validation_intervals"], "entry.validation_intervals")
        ),
        "final_holdout": _final_holdout_of(item["final_holdout"]),
        "purpose": StandardPurpose(item["purpose"]),
        "lineage": _lineage_of(item["lineage"]),
        "status": None if status is None else ExperimentStatus(status),
        "verdict": None if verdict is None else SearchVerdict(verdict),
        "frequency_class": None
        if frequency_class is None
        else _str_of(frequency_class, "entry.frequency_class"),
        "results": _ledger_results_of(item["results"]),
    }
    if not issubclass(shape, TrialLedgerEntryV3):
        return shape(**common)
    screened = item["screening_result"]
    artifact = item["screening_artifact_digest"]
    if issubclass(shape, TrialLedgerEntryV5):
        ending, result = item["stage_result"], item["stage_result_digest"]
        common["stage_result"] = None if ending is None else StageLedgerResult(ending)
        common["stage_variants"] = tuple(
            Variant(_str_of(raw, "entry.stage_variants"))
            for raw in _list_of(item["stage_variants"], "entry.stage_variants")
        )
        common["stage_result_digest"] = (
            None if result is None else _cdigest_of(result, "entry.stage_result_digest")
        )
    return shape(
        **common,
        kind=LedgerRowKind(item["kind"]),
        screening_result=None if screened is None else ScreeningLedgerResult(screened),
        screening_artifact_digest=None
        if artifact is None
        else _cdigest_of(artifact, "entry.screening_artifact_digest"),
    )


def search_directory(directory: Path) -> Path:
    """実験の版のディレクトリの探索の記録の保存先 `search/`（D09 §11.1）。"""
    return Path(directory) / SEARCH_DIRECTORY


def _search_manifest_items(manifest: ExperimentManifest) -> dict[str, Any]:
    """探索の記録票に足す項目（D09 §10.2）を正規化形の JSON の値にする。"""
    return {
        "evaluation_standard": _canonical_json(manifest.evaluation_standard),
        "final_holdout": _canonical_json(manifest.final_holdout),
        "trials": [_canonical_json(trial) for trial in manifest.trials],
    }


def _search_manifest_values(payload: Mapping[str, Any]) -> dict[str, Any]:
    """探索の記録票の項目を型へ戻す（保存した正規化形と一致することも確かめる）。"""
    return {
        "search_plan": _exact(payload["search_plan"], _search_plan_of, "search_plan"),
        "split": _exact(payload["split"], _split_spec_of, "split"),
        "evaluation_standard": _exact(
            payload["evaluation_standard"], _evaluation_standard_of, "evaluation_standard"
        ),
        "final_holdout": _exact(payload["final_holdout"], _final_holdout_of, "final_holdout"),
        "trials": tuple(
            _exact(item, _trial_plan_of, "trials") for item in _list_of(payload["trials"], "trials")
        ),
        "compiled_ref": None,
        "expected_config_digest": None,
    }


def _write_new_json(path: Path, payload: Any, label: str) -> None:
    """JSON を新しく書く（既にあれば何も書かずに `ArtifactAlreadyExists`。R4）。"""
    try:
        write_new_file(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    except FileExistsError:
        raise ArtifactAlreadyExists(
            f"{path} already exists; {label} is never overwritten, and nothing was written"
            " (D09 §11.1, R4)"
        ) from None


def _read_json_value(path: Path, label: str) -> Any:
    if path.is_symlink() or not path.is_file():
        raise KernelValueError(f"{path} is not a readable {label} file")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise KernelValueError(f"{path} cannot be read as JSON: {exc}") from exc


def _read_record[ValueT](path: Path, decoder: Callable[[Any], ValueT], label: str) -> ValueT:
    payload = _read_json_value(path, label)
    try:
        return _exact(payload, decoder, label)
    except _READ_ERRORS as exc:
        raise KernelValueError(
            f"{path} is not a valid {label}: {type(exc).__name__}: {exc}"
        ) from exc


def read_unit_records(
    directory: Path, variant: Variant
) -> tuple[dict[TrialUnitKey, TrialStartRecord], dict[TrialUnitKey, TrialRunRecord]]:
    """実験の版のディレクトリの開始記録と試行記録を読む（D09 §10.3・§11.1）。

    `search/units/` の名前は正規表現 `f<k>_<TRAIN|VALIDATION>_t<i>` に完全一致する鍵に
    `.start.json` か `.json` を付けたものだけを読み、それ以外は構造エラーとする。ファイル名の鍵と
    中身の単位の鍵が違うものも構造エラー。`search/units/` が無ければ両方とも空。
    """
    units = variant_directory(directory, variant) / UNITS_DIRECTORY
    starts: dict[TrialUnitKey, TrialStartRecord] = {}
    runs: dict[TrialUnitKey, TrialRunRecord] = {}
    if not (units.exists() or units.is_symlink()):
        return starts, runs
    if units.is_symlink() or not units.is_dir():
        raise KernelValueError(f"{units} is not a plain directory (D09 §11.1)")
    for path in sorted(units.iterdir()):
        name = path.name
        if name.endswith(_START_SUFFIX):
            unit = unit_of_name(name.removesuffix(_START_SUFFIX), variant)
            start = _read_record(path, _start_record_of, "start record")
            if start.unit != unit:
                raise KernelValueError(f"{path} holds the start record of {start.unit}")
            starts[unit] = start
        elif name.endswith(_RUN_SUFFIX):
            unit = unit_of_name(name.removesuffix(_RUN_SUFFIX), variant)
            record = _read_record(path, _run_record_of, "trial record")
            if record.unit != unit:
                raise KernelValueError(f"{path} holds the trial record of {record.unit}")
            runs[unit] = record
        else:
            raise KernelValueError(f"{path} is not a unit record file (D09 §11.1)")
    return starts, runs


def read_selections(directory: Path, variant: Variant) -> dict[int, FoldSelection]:
    """実験の版のディレクトリの組の選定記録を fold の番号で読む（D09 §7.5・§11.1）。"""
    search = variant_directory(directory, variant)
    found: dict[int, FoldSelection] = {}
    if not search.is_dir() or search.is_symlink():
        return found
    for path in sorted(search.iterdir()):
        match = _SELECTION_NAME.fullmatch(path.name)
        if match is None:
            continue
        selection = _read_record(path, _fold_selection_of, "selection record")
        if selection.fold_index != int(match.group(1)):
            raise KernelValueError(f"{path} holds the selection of fold {selection.fold_index}")
        found[selection.fold_index] = selection
    return found


def read_path_records(
    directory: Path, variant: Variant
) -> tuple[dict[int, PathSegmentStart], dict[int, PathSegmentEnd]]:
    """組の経路の区間の開始記録と終端の記録を区間の番号で読む（D13 §4.7。仮置き 48）。

    `search/<組>/path/` の名前は `s<b>.start.json` か `s<b>.json` だけを読み、それ以外・ファイル名と
    中身の鍵の食い違いは構造エラー。保存先が無ければ両方とも空。
    """
    folder = variant_directory(directory, variant) / PATH_DIRECTORY
    starts: dict[int, PathSegmentStart] = {}
    ends: dict[int, PathSegmentEnd] = {}
    if not (folder.exists() or folder.is_symlink()):
        return starts, ends
    if folder.is_symlink() or not folder.is_dir():
        raise KernelValueError(f"{folder} is not a plain directory")
    for path in sorted(folder.iterdir()):
        name = path.name
        suffix = _START_SUFFIX if name.endswith(_START_SUFFIX) else _RUN_SUFFIX
        match = SEGMENT_NAME.fullmatch(name.removesuffix(suffix))
        if not name.endswith(suffix) or match is None:
            raise KernelValueError(f"{path} is not a path segment record file")
        index = int(match.group(1))
        record: PathSegmentStart | PathSegmentEnd
        if suffix == _START_SUFFIX:
            record = _read_record(path, _segment_start_of, "path segment start record")
            starts[index] = record
        else:
            record = _read_record(path, _segment_end_of, "path segment end record")
            ends[index] = record
        if record.key != PathSegmentKey(variant=variant, segment_index=index):
            raise KernelValueError(f"{path} holds the record of {record.key}")
    return starts, ends


def read_ledger_binding(directory: Path) -> TrialLedgerBinding | None:
    """今の世代の束縛の記録 `search/ledger_execution.json` を読む（無ければ `None`）。"""
    path = search_directory(directory) / LEDGER_BINDING_FILE
    if not (path.exists() or path.is_symlink()):
        return None
    return _read_record(path, _binding_of, "ledger binding")


# --- 集約表（D09 §11.2）------------------------------------------------------------

#: `trial_units` の列と型（D09 §11.2。宣言に従い、推論しない。十進数は無い）。
_TRIAL_UNITS_SCHEMA: Mapping[str, pl.DataType] = {
    "fold_index": pl.Int64(),
    "phase": pl.String(),
    "trial_index": pl.Int64(),
    "assignment": pl.String(),
    "compiled_ref": pl.String(),
    "status": pl.String(),
    "run_id": pl.String(),
    "run_status": pl.String(),
    "run_reused": pl.Boolean(),
    "run_evaluation_id": pl.String(),
    "evaluation_status": pl.String(),
    "candidate_status": pl.String(),
    "selected": pl.Boolean(),
}

#: `trial_metrics` の鍵の列（指標の列は評価の `METRICS` 表の列をそのまま写す。D07 §8.1）。
_TRIAL_METRICS_KEYS: Mapping[str, pl.DataType] = {
    "fold_index": pl.Int64(),
    "phase": pl.String(),
    "trial_index": pl.Int64(),
}


def _metrics_schema() -> dict[str, pl.DataType]:
    kinds = column_kinds(MetricRecord)
    return {
        **_TRIAL_METRICS_KEYS,
        **{name: _dtype_of(kinds.get(name, "string")) for name in column_names(MetricRecord)},
    }


def _write_new_parquet(path: Path, frame: pl.DataFrame) -> None:
    """Parquet を新しく書く（一時ファイル＋上書きしない改名。既にあれば失敗。R4）。"""
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    os.close(handle)
    try:
        frame.write_parquet(temporary)
        with open(temporary, "rb") as stream:
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            raise ArtifactAlreadyExists(
                f"{path} already exists; aggregate tables are never overwritten, and nothing was"
                " written (D09 §11.2, R4)"
            ) from None
    finally:
        Path(temporary).unlink(missing_ok=True)


_METRIC_ORDER: Mapping[str, int] = {metric.value: index for index, metric in enumerate(MetricId)}


#: `METRICS` 表の値の列（区分ごとに1列。D06 §9.1 の規則2 で値の無い列は `None`）。
_METRIC_VALUE_COLUMNS: Mapping[MetricKind, str] = {
    MetricKind.AMOUNT: "value_amount_amount",
    MetricKind.RATIO: "value_ratio",
    MetricKind.COUNT: "value_count",
    MetricKind.DURATION: "value_duration",
    MetricKind.PRICE_OFFSET: "value_offset",
}


def _metric_record_of(row: Mapping[str, object]) -> MetricRecord:
    """`METRICS` 表の1行を `MetricRecord` へ戻す（D07 §8.1・§8.2 の平坦化の逆）。

    区分に合わない列に値がある・値の列と値なしの理由が両方ある（または両方無い）行は、
    読み替えずに拒否する。
    """
    metric = MetricId(_str_of(row["metric_id"], "metric_id"))
    kind = MetricKind(_str_of(row["value_kind"], "value_kind"))
    reason = row["value_reason"]
    present = {
        column: row[column]
        for column in (*_METRIC_VALUE_COLUMNS.values(), "value_amount_currency")
        if row[column] is not None
    }
    value: MetricValue
    if reason is not None:
        if present:
            raise KernelValueError(
                f"{metric.value}: an unavailable value has value columns {present}"
            )
        value = Unavailable(
            kind=kind, reason=MetricUnavailableReason(_str_of(reason, "value_reason"))
        )
    else:
        allowed = {_METRIC_VALUE_COLUMNS[kind]}
        if kind is MetricKind.AMOUNT:
            allowed.add("value_amount_currency")
        if set(present) != allowed:
            raise KernelValueError(
                f"{metric.value}: a {kind.value} value must fill exactly {sorted(allowed)},"
                f" got {sorted(present)}"
            )
        column = _METRIC_VALUE_COLUMNS[kind]
        if kind is MetricKind.AMOUNT:
            value = AmountValue(
                amount=Money(
                    _decimal_of(row[column], column),
                    CurrencyCode(_str_of(row["value_amount_currency"], "value_amount_currency")),
                )
            )
        elif kind is MetricKind.RATIO:
            value = RatioValue(ratio=_decimal_of(row[column], column))
        elif kind is MetricKind.COUNT:
            value = CountValue(count=_int_of(row[column], column))
        elif kind is MetricKind.DURATION:
            seconds = _decimal_of(row[column], column)
            # 換算はカーネルの十進数設定の下で行う（プロセス全体の十進数設定に依存しない。
            # ADR-0012、D02。段階5 実装 PR 4 の残件）。
            with localcontext(kernel_context()):
                microseconds = int(seconds * 1_000_000)
            value = DurationValue(duration=timedelta(microseconds=microseconds))
        else:
            value = PriceOffsetValue(offset=PriceOffset(_decimal_of(row[column], column)))
    return MetricRecord(
        metric_id=metric,
        value=value,
        caveats=tuple(
            MetricCaveat(_str_of(item, "caveats")) for item in _list_of(row["caveats"], "caveats")
        ),
        observation_count=_int_of(row["observation_count"], "observation_count"),
        inputs=tuple(
            TraceTable(_str_of(item, "inputs")) for item in _list_of(row["inputs"], "inputs")
        ),
    )


def read_trial_metrics(
    directory: Path, variant: Variant
) -> dict[TrialUnitKey, tuple[MetricRecord, ...]]:
    """完了した実行の集約表 `search/trial_metrics.parquet` を単位ごとの指標の行として読む。

    D09 §11.2。

    行は保存の順（主キーの順）のまま単位ごとにまとめ、`MetricRecord` へ戻す（`_metric_record_of`。
    値を計算し直さない）。表が無い・リンク・列が足りない・行が読めない・主キーが重複するときは
    `KernelValueError`（レポートは「読めない」と表示する）。
    """
    path = variant_directory(directory, variant) / TRIAL_METRICS_TABLE
    if path.is_symlink() or not path.is_file():
        raise KernelValueError(f"{SEARCH_DIRECTORY}/{TRIAL_METRICS_TABLE} is missing or not a file")
    try:
        frame = pl.read_parquet(path)
    except (OSError, pl.exceptions.PolarsError) as exc:
        raise KernelValueError(
            f"{SEARCH_DIRECTORY}/{TRIAL_METRICS_TABLE} cannot be read: {type(exc).__name__}"
        ) from exc
    expected = tuple(_metrics_schema())
    if tuple(frame.columns) != expected:
        raise KernelValueError(
            f"{SEARCH_DIRECTORY}/{TRIAL_METRICS_TABLE} has the columns {list(frame.columns)},"
            f" not {list(expected)}"
        )
    found: dict[TrialUnitKey, list[MetricRecord]] = {}
    seen: set[tuple[TrialUnitKey, str]] = set()
    for row in frame.iter_rows(named=True):
        try:
            unit = TrialUnitKey(
                variant=variant,
                fold_index=_int_of(row["fold_index"], "fold_index"),
                phase=TrialPhase(_str_of(row["phase"], "phase")),
                trial_index=_int_of(row["trial_index"], "trial_index"),
            )
            record = _metric_record_of(row)
        except _READ_ERRORS as exc:
            raise KernelValueError(
                f"{SEARCH_DIRECTORY}/{TRIAL_METRICS_TABLE} has a row that cannot be read:"
                f" {type(exc).__name__}: {exc}"
            ) from exc
        key = (unit, record.metric_id.value)
        if key in seen:
            raise KernelValueError(
                f"{SEARCH_DIRECTORY}/{TRIAL_METRICS_TABLE} repeats the primary key {key}"
                " (D09 §11.2)"
            )
        seen.add(key)
        found.setdefault(unit, []).append(record)
    return {unit: tuple(records) for unit, records in found.items()}


def trial_units_rows(
    manifest: ExperimentManifest,
    variant: Variant,
    selections: Sequence[FoldSelection],
    records: Sequence[TrialRunRecord],
) -> list[dict[str, object]]:
    """`trial_units` の行（D09 §11.2）。失敗の試行は選定区間の fold ごとに1行、検証区間は選んだ
    試行の分だけ。主キー `(fold_index, phase, trial_index)` の順。重複は構造エラー。"""
    by_unit = {record.unit: record for record in records}
    if len(by_unit) != len(records):
        raise KernelValueError("two trial records share a unit (D09 §11.2: 主キーの重複)")
    plans = {trial.trial_index: trial for trial in manifest.trials}
    rows: list[dict[str, object]] = []
    for selection in sorted(selections, key=lambda item: item.fold_index):
        status_of = {entry[0]: entry[2] for entry in selection.inputs}
        units = [
            TrialUnitKey(
                variant=variant,
                fold_index=selection.fold_index,
                phase=TrialPhase.TRAIN,
                trial_index=index,
            )
            for index in sorted(plans)
        ]
        if selection.selected_trial_index is not None:
            units.append(
                TrialUnitKey(
                    variant=variant,
                    fold_index=selection.fold_index,
                    phase=TrialPhase.VALIDATION,
                    trial_index=selection.selected_trial_index,
                )
            )
        for unit in units:
            plan = plans[unit.trial_index]
            record = by_unit.get(unit)
            if plan.compiled and record is None:
                raise KernelValueError(
                    f"the unit {unit_name(unit)} has no trial record; the aggregate tables are"
                    " written only when the search has finished (D09 §11.2)"
                )
            rows.append(
                {
                    "fold_index": unit.fold_index,
                    "phase": unit.phase.value,
                    "trial_index": unit.trial_index,
                    "assignment": encode(plan.assignment).decode("utf-8"),
                    "compiled_ref": None
                    if plan.compiled_ref is None
                    else plan.compiled_ref.digest.hex,
                    "status": (
                        TrialStatus.COMPLETED if record is not None else TrialStatus.FAILED
                    ).value,
                    "run_id": None if record is None else record.run_id.hex,
                    "run_status": None if record is None else record.run_status.value,
                    "run_reused": None if record is None else record.run_reused,
                    "run_evaluation_id": None if record is None else record.run_evaluation_id.hex,
                    "evaluation_status": None if record is None else record.evaluation_status.value,
                    "candidate_status": status_of[unit.trial_index].value
                    if unit.phase is TrialPhase.TRAIN
                    else None,
                    "selected": unit.trial_index == selection.selected_trial_index,
                }
            )
    leftover = set(by_unit) - {
        TrialUnitKey(
            variant=variant,
            fold_index=row["fold_index"],  # type: ignore[arg-type]
            phase=TrialPhase(row["phase"]),
            trial_index=row["trial_index"],  # type: ignore[arg-type]
        )
        for row in rows
    }
    if leftover:
        raise KernelValueError(
            f"trial records {sorted(unit_name(unit) for unit in leftover)} belong to no unit of"
            " the selections (D09 §10.4)"
        )
    return rows


# --- 試行台帳（D09 §10.10・§10.12）----------------------------------------------------

#: 台帳とロックの保存先（リポジトリのルートディレクトリからの相対パス。D01 §10.4、
#: D09 §10.10・§10.12.1）。
TRIAL_LEDGER_PATH = Path("research") / "trial_ledger.jsonl"
TRIAL_LEDGER_LOCK_PATH = Path("research") / "trial_ledger.lock"


def ledger_line_bytes(line: TrialLedgerLine) -> bytes:
    """台帳の1行の符号化（D09 §10.12.6）: `{digest, entry, prev}` の正規化エンコード＋改行1つ。"""
    return (
        encode(
            {
                "digest": line.digest.hex,
                "entry": line.entry,
                "prev": None if line.prev is None else line.prev.hex,
            }
        )
        + b"\n"
    )


def _line_failure(
    kind: TrialLedgerDefect, number: int | None, detail: str
) -> TrialLedgerReadFailure:
    return TrialLedgerReadFailure(kind=kind, line_number=number, detail=detail)


def _raw_line(data: bytes) -> tuple[Mapping[str, Any], ContentDigest, ContentDigest | None] | str:
    """改行で終わる1行に L2 を当てる。合格なら `(包み, digest, prev)`、不合格なら理由。"""
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return f"the line is not UTF-8 JSON: {exc}"
    if not isinstance(payload, dict) or set(payload) != {"digest", "entry", "prev"}:
        return "the line is not an object with exactly digest / entry / prev"
    try:
        if encode(payload) != data:
            return "the line is not in the canonical encoding (D09 §10.12.6)"
        recorded = ContentDigest.sha256(_str_of(payload["digest"], "digest"))
        prev = payload["prev"]
        previous = None if prev is None else ContentDigest.sha256(_str_of(prev, "prev"))
        computed = digest({"entry": payload["entry"], "prev": prev})
    except _READ_ERRORS as exc:
        return f"the line cannot be checked: {type(exc).__name__}: {exc}"
    if computed != recorded:
        return f"digest {recorded.hex} does not match {{entry, prev}} ({computed.hex})"
    return payload, recorded, previous


def read_trial_ledger_file(path: Path) -> TrialLedgerContents | TrialLedgerReadFailure:
    """台帳のファイルを読み、読込の検査 L0〜L10 を当てる（D09 §10.12.2）。

    ファイルの先頭から行の順に当て、最初に当たった食い違いを1件返す。最後の改行より後の、改行で
    終わらない断片は書きかけ（L1）として行に入れず `torn_tail = true` にする（失敗にしない）。
    """
    if not (path.exists() or path.is_symlink()):
        return _line_failure(
            TrialLedgerDefect.FILE_MISSING,
            None,
            f"{TRIAL_LEDGER_PATH} does not exist; it is placed (empty) under version control and"
            " is never created by an append. Restore it from the history (D09 §10.12.2 の L0)",
        )
    try:
        data = path.read_bytes()
    except OSError as exc:
        return _line_failure(
            TrialLedgerDefect.FILE_UNREADABLE,
            None,
            f"{TRIAL_LEDGER_PATH} cannot be read: {type(exc).__name__}: {exc.strerror}",
        )
    return parse_trial_ledger_bytes(data)


def parse_trial_ledger_bytes(data: bytes) -> TrialLedgerContents | TrialLedgerReadFailure:
    """台帳の内容（worktree か origin の既定ブランチのもの）に読込の検査 L1〜L10 を当てる。

    最終検証の申請が origin の既定ブランチ上の台帳を読む（D09 §9.10.10 の 2）ときにも使う。
    """
    parts = data.split(b"\n")
    complete, fragment = parts[:-1], parts[-1]
    lines: list[TrialLedgerLine] = []
    stopped: TrialLedgerReadFailure | None = None
    previous: ContentDigest | None = None
    for number, raw in enumerate(complete, start=1):
        checked = _raw_line(raw)
        if isinstance(checked, str):
            stopped = _line_failure(TrialLedgerDefect.LINE_CORRUPT, number, checked)
            break
        payload, recorded, prev = checked
        try:
            entry = _exact(payload["entry"], ledger_entry_of, "the ledger entry")
            line = TrialLedgerLine(entry=entry, prev=prev, digest=recorded)
        except _READ_ERRORS as exc:
            if prev != previous:
                # 同じ行では検査の番号の順に当てる（L3 は L4 より先）。
                stopped = _line_failure(
                    TrialLedgerDefect.CHAIN_BROKEN,
                    number,
                    "prev does not equal the digest of the line before",
                )
            else:
                stopped = _line_failure(
                    TrialLedgerDefect.ENTRY_INVALID, number, f"{type(exc).__name__}: {exc}"
                )
            break
        lines.append(line)
        previous = recorded
    found = ledger_defect(lines)
    if found is not None:
        kind, number, detail = found
        return _line_failure(kind, number, detail)
    if stopped is not None:
        return stopped
    return TrialLedgerContents(lines=tuple(lines), torn_tail=bool(fragment))


def ledger_bytes_with(data: bytes, line: TrialLedgerLine) -> bytes | TrialLedgerAppendRefused:
    """台帳の中身に 1 行を足した後の中身（末尾の書きかけは切り詰める）。まだ書かない。

    足した後の中身に読込の検査を当て、合わなければ断る。書いた行は後で消せないので、次の読込で
    台帳全体を止める行を、書く前に見つける。
    """
    after = data[: data.rfind(b"\n") + 1] + ledger_line_bytes(line)
    checked = parse_trial_ledger_bytes(after)
    if isinstance(checked, TrialLedgerReadFailure):
        return TrialLedgerAppendRefused(
            kind=TrialLedgerRefusal.LINE_INVALID,
            read_failure=None,
            detail=(
                "the new line would make the ledger unreadable"
                f" ({checked.kind.value}: {checked.detail}); nothing was written"
            ),
        )
    return after


def _append_bytes(path: Path, keep: int, data: bytes) -> None:
    """末尾の書きかけを切り詰め（`keep` バイトまで戻す）、行全体を1回で書いて同期する。

    書き込みか同期に失敗すれば `OSError`（呼び出し側が `WRITE_FAILED` にする）。
    """
    descriptor = os.open(path, os.O_WRONLY)
    try:
        os.ftruncate(descriptor, keep)
        os.lseek(descriptor, 0, os.SEEK_END)
        written = os.write(descriptor, data)
        if written != len(data):
            raise OSError(f"only {written} of {len(data)} bytes were written")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def append_trial_ledger_file(
    root: Path, line: TrialLedgerLine
) -> TrialLedgerLine | TrialLedgerAppendRefused:
    """1行を台帳へ追記する（D09 §10.12.1 の操作の形の (1)〜(6)）。

    (1) 台帳が無ければロックも作らずに `READ_FAILED`。あればロックを排他的に作る（できなければ
    `LOCKED`）。(2) ロックの下で読み直して検査し、(3) 最後の完全な行の `digest` と `line.prev` を
    照合し（違えば `TAIL_CHANGED`）、足した後の中身に読込の検査を当て（合わなければ
    `LINE_INVALID`）、(4) 末尾の書きかけを切り詰め、(5) 行を1回で書いて同期し、
    (6) ロックを消す。断るとき（(1) を除く）もロックを消してから返す。
    """
    if line.digest != ledger_line_digest(line.entry, line.prev):
        raise KernelValueError("the line digest does not match {entry, prev} (D09 §10.12.1)")
    path = Path(root) / TRIAL_LEDGER_PATH
    lock = Path(root) / TRIAL_LEDGER_LOCK_PATH
    if not (path.exists() or path.is_symlink()):
        failure = read_trial_ledger_file(path)
        assert isinstance(failure, TrialLedgerReadFailure)  # noqa: S101  無いので必ず読めない
        return TrialLedgerAppendRefused(
            kind=TrialLedgerRefusal.READ_FAILED, read_failure=failure, detail=failure.detail
        )
    try:
        write_new_file(lock, _lock_text())
    except FileExistsError:
        return TrialLedgerAppendRefused(
            kind=TrialLedgerRefusal.LOCKED,
            read_failure=None,
            detail=(
                f"{TRIAL_LEDGER_LOCK_PATH} exists: another append is running, or a stopped"
                " writer left it. It is never removed automatically; make sure no writer is"
                " running, then delete it (D09 §10.12.1 の W1)"
            ),
        )
    try:
        contents = read_trial_ledger_file(path)
        if isinstance(contents, TrialLedgerReadFailure):
            return TrialLedgerAppendRefused(
                kind=TrialLedgerRefusal.READ_FAILED, read_failure=contents, detail=contents.detail
            )
        tail = last_digest(contents.lines)
        if tail != line.prev:
            return TrialLedgerAppendRefused(
                kind=TrialLedgerRefusal.TAIL_CHANGED,
                read_failure=None,
                detail=(
                    "the last line of the ledger changed after it was read (its digest is"
                    f" {None if tail is None else tail.hex}); nothing was written"
                ),
            )
        after = ledger_bytes_with(path.read_bytes(), line)
        if isinstance(after, TrialLedgerAppendRefused):
            return after
        added = ledger_line_bytes(line)
        try:
            _append_bytes(path, len(after) - len(added), added)
        except OSError as exc:
            return TrialLedgerAppendRefused(
                kind=TrialLedgerRefusal.WRITE_FAILED,
                read_failure=None,
                detail=(
                    f"writing or syncing the line failed: {exc}. If the line was written in full"
                    " it is a valid line on the next read (D09 §10.12.1 の W3)"
                ),
            )
        return line
    finally:
        lock.unlink(missing_ok=True)


def _latest_binding_file(version: Path) -> Path | None:
    """束縛の記録がある最も新しい世代の束縛の記録（D09 §10.12.2 の L11。Q39）。"""
    current = version / SEARCH_DIRECTORY / LEDGER_BINDING_FILE
    if current.exists() or current.is_symlink():
        return current
    kept: list[tuple[int, Path]] = []
    for entry in version.iterdir():
        match = _KEPT_SEARCH.fullmatch(entry.name)
        if match is None:
            continue
        candidate = entry / LEDGER_BINDING_FILE
        if candidate.exists() or candidate.is_symlink():
            kept.append((int(match.group(1)), candidate))
    return max(kept)[1] if kept else None


def read_ledger_binding_records(
    out_base: Path,
) -> tuple[tuple[str, TrialLedgerBinding | TrialLedgerReadFailure], ...]:
    """成果物の基点の下の各実験の版の、束縛の記録がある最も新しい世代の束縛の記録を集める。

    `<基点>/runs/experiments/*/v*/` の各版について1つずつ、基点からの相対パス（POSIX の区切り）の
    辞書順に `(パス, 中身か読めない理由)` で返す（D09 §10.12.1・§10.12.2 の L11。Q38・Q39）。
    """
    base = Path(out_base)
    experiments = base / "runs" / "experiments"
    found: list[tuple[str, TrialLedgerBinding | TrialLedgerReadFailure]] = []
    if not experiments.is_dir():
        return ()
    for name in sorted(experiments.iterdir()):
        if not name.is_dir():
            continue
        for version in sorted(name.iterdir()):
            if not version.is_dir() or not re.fullmatch(r"v[1-9][0-9]*", version.name):
                continue
            path = _latest_binding_file(version)
            if path is None:
                continue
            relative = path.relative_to(base).as_posix()
            try:
                found.append((relative, _read_record(path, _binding_of, "ledger binding")))
            except KernelValueError as exc:
                found.append(
                    (
                        relative,
                        _line_failure(
                            TrialLedgerDefect.UNMATCHED_BINDING,
                            None,
                            f"{relative} cannot be read: {exc}",
                        ),
                    )
                )
    return tuple(sorted(found, key=lambda item: item[0]))


# --- 同じ版の再実行の退避（D09 §11.3 の Q13）--------------------------------------------


def _move_directory(current: Path, target: Path) -> None:
    """`current` を `target` へ移す。移し先が既にあれば何もせずに失敗する（R4）。"""
    if current.is_symlink() or not current.is_dir():
        raise ArtifactAlreadyExists(
            f"{current} is not a plain directory; it was left as is and nothing ran (D09 §11.3)"
        )
    if target.exists() or target.is_symlink():
        raise ArtifactAlreadyExists(
            f"{target} already exists; kept records are never overwritten (D09 §11.3, R4)"
        )
    current.rename(target)


def _retreat_pairs(directory: Path, number: int) -> tuple[tuple[Path, Path], ...]:
    return (
        (directory / EXPERIMENT_OUTCOME_FILE, directory / f"experiment_outcome.{number}.json"),
        (directory / REPORT_FILE, directory / f"report.{number}.md"),
        (directory / SEARCH_DIRECTORY, directory / f"search.{number}"),
    )


def _move_generation(directory: Path, number: int) -> None:
    for current, target in _retreat_pairs(directory, number):
        if not _present(current):
            continue
        if current.name == SEARCH_DIRECTORY:
            _move_directory(current, target)
        else:
            _keep_file(current, target)


def _read_marker(marker: Path) -> int:
    payload = _read_json_value(marker, "retreat marker")
    try:
        item = _keys(payload, ("schema_version", "n"), "retreat marker")
        if _int_of(item["schema_version"], "schema_version") != 1:
            raise KernelValueError("the retreat marker must have schema_version 1")
        number = _int_of(item["n"], "n")
    except _READ_ERRORS as exc:
        raise KernelValueError(
            f"{marker} cannot be read ({exc}); nothing was moved and it is kept. Inspect the"
            " directory by hand (D09 §11.3 の5)"
        ) from exc
    if number < 1:
        raise KernelValueError(f"{marker} has n {number}; nothing was moved (D09 §11.3 の5)")
    return number


def _same_plain_file(current: Path, target: Path) -> bool:
    """2 つの名前が同じ 1 つのファイルの実体を指すか（中身の文字の一致では決めない）。

    `_keep_file` が退避先を作った後、元の名前を消す前に止まった形である。探索の実験の回復だけが
    使う。シンボリックリンクはたどらない（たどると、元を指すリンクを同じ実体と読み、元を消して
    中身を失う）。
    """
    try:
        left, right = os.lstat(current), os.lstat(target)
    except FileNotFoundError:
        return False
    return (
        stat.S_ISREG(left.st_mode) and stat.S_ISREG(right.st_mode) and os.path.samestat(left, right)
    )


def keep_previous_search_records(directory: Path) -> None:
    """探索の実験の同じ版の再実行の退避（D09 §11.3 の Q13 の1〜5）。記録票の保存の直後に呼ぶ。

    「退避中」の印があれば印の `n` で前回の退避を回復し（元の場所にあるものだけを移す。元の場所と
    退避先の両方に別の実体があれば何も動かさず印も残して止める。同じ実体なら、退避先を作った後に
    止まった形なので元の名前だけを消す）、印を消す。そのうえで旧い結末記録・
    レポート・探索の記録があれば、連番 `n` を決めて印を書き、3つを移してから印を消す。
    """
    directory = Path(directory)
    marker = directory / RETREAT_MARKER_FILE
    if _present(marker):
        number = _read_marker(marker)
        both = [
            current.name
            for current, target in _retreat_pairs(directory, number)
            if _present(current) and _present(target) and not _same_plain_file(current, target)
        ]
        if both:
            raise ArtifactAlreadyExists(
                f"recovering the retreat {number} found {both} both in place and kept; nothing was"
                f" moved and {RETREAT_MARKER_FILE} is kept. Compare them, delete the unneeded"
                " side, and re-run without deleting the marker (D09 §11.3 の5)"
            )
        for current, target in _retreat_pairs(directory, number):
            if _same_plain_file(current, target):
                current.unlink()
        _move_generation(directory, number)
        marker.unlink()
    present = [current for current, _ in _retreat_pairs(directory, 0) if _present(current)]
    if not present:
        return
    number = next_kept_number(directory)
    try:
        write_new_file(marker, json.dumps({"schema_version": 1, "n": number}) + "\n")
    except FileExistsError:  # pragma: no cover - 直前に無いことを確かめた
        raise ArtifactAlreadyExists(f"{marker} appeared while retreating (D09 §11.3)") from None
    _move_generation(directory, number)
    marker.unlink()


# --- 別プロセスでの再現の報告（D07 §21.2）------------------------------------------

#: 再現の報告のファイル名（`--out` の直下。D07 §21.2 の手順5）。
REPRODUCTION_FILE = "reproduction.json"


def reproduction_payload(
    experiment_id: ExperimentId,
    verdict: str,
    expected_run_id: RunId,
    observed_run_id: RunId | None,
    expected_result_digest: ContentDigest,
    observed_result_digest: ContentDigest | None,
) -> dict[str, Any]:
    """再現の報告（`ReproductionReport`）の JSON。"""
    return {
        "experiment_id": experiment_id.hex,
        "verdict": verdict,
        "expected_run_id": expected_run_id.hex,
        "observed_run_id": None if observed_run_id is None else observed_run_id.hex,
        "expected_result_digest": expected_result_digest.hex,
        "observed_result_digest": _optional_hex(observed_result_digest),
    }


def search_reproduction_payload(
    experiment_id: ExperimentId, verdict: str, rows: Sequence[Any]
) -> dict[str, Any]:
    """探索の実験の再現の報告の JSON（実装 PR の仮置き 57）。

    全体の判定と、単位・選定・経路の区間ごとの照合の行（`items`。行の種類・組・鍵・照合した値の
    記録と再現・行の判定）を持つ。
    """
    return {
        "experiment_id": experiment_id.hex,
        "verdict": verdict,
        "items": [
            {
                "item": row.item.value,
                "variant": row.variant.value,
                "key": row.key,
                "expected": dict(row.expected),
                "observed": dict(row.observed),
                "verdict": row.verdict.value,
            }
            for row in rows
        ],
    }


def reproduction_path(out_root: Path) -> Path:
    """再現の報告の保存先（`--out` の直下）。"""
    return Path(out_root) / REPRODUCTION_FILE


def write_reproduction(out_root: Path, payload: Mapping[str, Any]) -> Path:
    """再現の報告を新しく書く。既にあれば何も書かずに `ArtifactAlreadyExists`（R4）。"""
    path = reproduction_path(out_root)
    _require_root_is_directory(Path(out_root))
    Path(out_root).mkdir(parents=True, exist_ok=True)
    try:
        write_new_file(path, _json_text(payload))
    except FileExistsError:
        raise _already_exists(
            path, "Choose another --out, or move the earlier reproduction away"
        ) from None
    return path


# --- 局面の成果物（研究ポリシー第 5 版の実装 PR 4-3。D24 §5.4・§9.3、仮置き 15）------------


def regimes_name(variant: Variant) -> str:
    """組の局面の成果物のファイル名 `regimes_<組>.json`（`search/` の直下。D24 の仮置き 15）。"""
    return f"{REGIMES_FILE_PREFIX}{variant.value}.json"


def read_regime_report(directory: Path, variant: Variant) -> RegimeReport | None:
    """組の局面の成果物を読む。無ければ `None`、読めない・正規化形でなければ `KernelValueError`。

    正規化形の往復（`_exact`）を確かめるので、読めた値の正規化エンコードのダイジェストは保存した
    ファイルの内容のダイジェストに等しい（結末記録のダイジェストと照合できる）。
    """
    path = search_directory(directory) / regimes_name(variant)
    if not (path.exists() or path.is_symlink()):
        return None
    raw = _read_json_value(path, "regime report")
    try:
        return _exact(raw, _regime_report_of, "the regime report")
    except _READ_ERRORS as exc:
        raise KernelValueError(
            f"{path} is not a valid regime report: {type(exc).__name__}: {exc}"
        ) from exc


def _optional_time_c(value: object, label: str) -> UtcTime | None:
    return None if value is None else UtcTime.parse(_str_of(value, label))


def _regime_label_of(value: object, label: str) -> RegimeLabel:
    return RegimeLabel(_str_of(value, label))


def _unlabeled_reason_of(value: object, label: str) -> UnlabeledReason | None:
    return None if value is None else UnlabeledReason(_str_of(value, label))


def _regime_day_of(payload: object) -> RegimeDay:
    item = _keys(payload, ("day", "label", "reason", "daily_bar_start"), "regime day")
    day = _keys(item["day"], ("start", "end"), "regime day.day")
    return RegimeDay(
        day=Interval(
            start=UtcTime.parse(_str_of(day["start"], "regime day.day.start")),
            end=UtcTime.parse(_str_of(day["end"], "regime day.day.end")),
        ),
        label=_regime_label_of(item["label"], "regime day.label"),
        reason=_unlabeled_reason_of(item["reason"], "regime day.reason"),
        daily_bar_start=_optional_time_c(item["daily_bar_start"], "regime day.daily_bar_start"),
    )


def _regime_trade_of(payload: object) -> RegimeTradeRow:
    item = _keys(
        payload,
        (
            "segment_index",
            "kind",
            "position_id",
            "entry_at",
            "profit",
            "label",
            "reason",
            "daily_bar_start",
        ),
        "regime trade",
    )
    return RegimeTradeRow(
        segment_index=_int_of(item["segment_index"], "regime trade.segment_index"),
        kind=PathTradeKind(_str_of(item["kind"], "regime trade.kind")),
        position_id=PositionId.parse(_str_of(item["position_id"], "regime trade.position_id")),
        entry_at=UtcTime.parse(_str_of(item["entry_at"], "regime trade.entry_at")),
        profit=_money_c(item["profit"], "regime trade.profit"),
        label=_regime_label_of(item["label"], "regime trade.label"),
        reason=_unlabeled_reason_of(item["reason"], "regime trade.reason"),
        daily_bar_start=_optional_time_c(item["daily_bar_start"], "regime trade.daily_bar_start"),
    )


def _regime_row_of(payload: object) -> RegimeTableRow:
    item = _keys(
        payload,
        (
            "label",
            "closed_count",
            "settled_count",
            "win_count",
            "loss_count",
            "total",
            "total_rate",
            "average_win_loss",
            "average_win_loss_unavailable",
        ),
        "regime table row",
    )
    ratio = item["average_win_loss"]
    unavailable = item["average_win_loss_unavailable"]
    return RegimeTableRow(
        label=_regime_label_of(item["label"], "regime table row.label"),
        closed_count=_int_of(item["closed_count"], "regime table row.closed_count"),
        settled_count=_int_of(item["settled_count"], "regime table row.settled_count"),
        win_count=_int_of(item["win_count"], "regime table row.win_count"),
        loss_count=_int_of(item["loss_count"], "regime table row.loss_count"),
        total=_money_c(item["total"], "regime table row.total"),
        total_rate=_decimal_of(item["total_rate"], "regime table row.total_rate"),
        average_win_loss=None
        if ratio is None
        else _decimal_of(ratio, "regime table row.average_win_loss"),
        average_win_loss_unavailable=None
        if unavailable is None
        else MetricUnavailableReason(
            _str_of(unavailable, "regime table row.average_win_loss_unavailable")
        ),
    )


def _regime_day_row_of(payload: object) -> RegimeDayRow:
    item = _keys(payload, ("label", "days", "share"), "regime day row")
    share = item["share"]
    return RegimeDayRow(
        label=_regime_label_of(item["label"], "regime day row.label"),
        days=_int_of(item["days"], "regime day row.days"),
        share=None if share is None else _decimal_of(share, "regime day row.share"),
    )


def _regime_labels_of(value: object, label: str) -> tuple[RegimeLabel, ...]:
    return tuple(
        _regime_label_of(item, f"{label}[{index}]")
        for index, item in enumerate(_list_of(value, label))
    )


def _favored_check_of(payload: object) -> FavoredRegimeCheck:
    item = _keys(
        payload,
        (
            "declared",
            "favored_count",
            "favored_total",
            "other_count",
            "other_total",
            "favored_total_positive",
        ),
        "favored regime check",
    )
    positive = item["favored_total_positive"]
    if not isinstance(positive, bool):
        raise KernelValueError("favored regime check.favored_total_positive must be a bool")
    return FavoredRegimeCheck(
        declared=_regime_labels_of(item["declared"], "favored regime check.declared"),
        favored_count=_int_of(item["favored_count"], "favored regime check.favored_count"),
        favored_total=_money_c(item["favored_total"], "favored regime check.favored_total"),
        other_count=_int_of(item["other_count"], "favored regime check.other_count"),
        other_total=_money_c(item["other_total"], "favored regime check.other_total"),
        favored_total_positive=positive,
    )


def _regime_report_of(payload: object) -> RegimeReport:
    """局面の成果物の正規化形を型へ戻す（D24 §9.3、仮置き 15）。"""
    item = _keys(
        payload,
        (
            "schema_version",
            "variant",
            "spec",
            "status",
            "reason",
            "daily_series",
            "favored_regimes",
            "initial_balance",
            "path_net",
            "regime_net",
            "days",
            "trades",
            "table",
            "day_table",
            "favored",
        ),
        "regime report",
    )
    reason = item["reason"]
    series = item["daily_series"]
    favored_regimes = item["favored_regimes"]
    favored = item["favored"]
    return RegimeReport(
        schema_version=_int_of(item["schema_version"], "regime report.schema_version"),
        variant=Variant(_str_of(item["variant"], "regime report.variant")),
        spec=_regimes_of(item["spec"]),
        status=RegimeReportStatus(_str_of(item["status"], "regime report.status")),
        reason=None if reason is None else _str_of(reason, "regime report.reason"),
        daily_series=None if series is None else _str_of(series, "regime report.daily_series"),
        favored_regimes=None
        if favored_regimes is None
        else _regime_labels_of(favored_regimes, "regime report.favored_regimes"),
        initial_balance=_optional_money_c(item["initial_balance"], "regime report.initial_balance"),
        path_net=_optional_money_c(item["path_net"], "regime report.path_net"),
        regime_net=_optional_money_c(item["regime_net"], "regime report.regime_net"),
        days=tuple(_regime_day_of(entry) for entry in _list_of(item["days"], "days")),
        trades=tuple(_regime_trade_of(entry) for entry in _list_of(item["trades"], "trades")),
        table=tuple(_regime_row_of(entry) for entry in _list_of(item["table"], "table")),
        day_table=tuple(
            _regime_day_row_of(entry) for entry in _list_of(item["day_table"], "day_table")
        ),
        favored=None if favored is None else _favored_check_of(favored),
    )


# --- 取引の診断の成果物（D44 §6.1、仮置き 8。実装 PR 1）--------------------------------------


def trade_diagnostics_name(variant: Variant) -> str:
    """組の取引の診断の成果物のファイル名 `trade_diagnostics_<組>.json`（`search/` の直下）。"""
    return f"{TRADE_DIAGNOSTICS_FILE_PREFIX}{variant.value}.json"


def read_trade_diagnostics(directory: Path, variant: Variant) -> TradeDiagnosticsReport | None:
    """組の取引の診断の成果物を読む。

    無ければ `None`、読めない・正規化形でなければ `KernelValueError`。

    正規化形の往復（`_exact`）を確かめるので、読めた値の正規化エンコードのダイジェストは保存した
    値のダイジェストに等しい（結末記録のダイジェストと照合できる。局面の成果物と同じ扱い）。
    """
    path = search_directory(directory) / trade_diagnostics_name(variant)
    if not (path.exists() or path.is_symlink()):
        return None
    raw = _read_json_value(path, "trade diagnostics report")
    try:
        report = _trade_diagnostics_of(raw)
        # 正規化形の往復: 保存した形（形式の版 1 は版 2 で足した項目を持たない形）のダイジェストが、
        # 読んだ値のダイジェストに等しい（`_exact` と同じ検査。形式の版 1 も照合できる）。
        if trade_diagnostics_digest(report) != digest(raw):
            raise KernelValueError(
                "the trade diagnostics report is not in the canonical form it was saved in"
            )
        return report
    except _READ_ERRORS as exc:
        raise KernelValueError(
            f"{path} is not a valid trade diagnostics report: {type(exc).__name__}: {exc}"
        ) from exc


# --- 基準との比べの成果物（D45 §7.1。実装 A-3）------------------------------------------------


def baseline_comparison_name(variant: Variant) -> str:
    """組の基準との比べの成果物のファイル名 `baseline_comparison_<組>.json`（`search/` の直下）。"""
    return f"{BASELINE_COMPARISON_FILE_PREFIX}{variant.value}.json"


def read_baseline_comparison(directory: Path, variant: Variant) -> BaselineComparisonReport | None:
    """組の基準との比べの成果物を読む。

    無ければ `None`、読めない・正規化形でなければ `KernelValueError`。正規化形の往復（`_exact`）を
    確かめるので、読めた値のダイジェストは保存した値のダイジェストに等しい（結末記録と照合できる）。
    """
    path = search_directory(directory) / baseline_comparison_name(variant)
    if not (path.exists() or path.is_symlink()):
        return None
    raw = _read_json_value(path, "baseline comparison report")
    try:
        return _exact(raw, _baseline_comparison_of, "the baseline comparison report")
    except _READ_ERRORS as exc:
        raise KernelValueError(
            f"{path} is not a valid baseline comparison report: {type(exc).__name__}: {exc}"
        ) from exc


def _optional_str_c(value: object, label: str) -> str | None:
    return None if value is None else _str_of(value, label)


def _optional_int_c(value: object, label: str) -> int | None:
    return None if value is None else _int_of(value, label)


def _compared_value_of(payload: object) -> ComparedValue:
    label = "baseline comparison value"
    item = _keys(
        payload,
        ("metric", "card", "baseline", "difference", "card_missing", "baseline_missing"),
        label,
    )
    metric = MetricId(_str_of(item["metric"], f"{label}.metric"))
    if metric not in COMPARED_METRICS:
        raise KernelValueError(f"{label}.metric {metric.value} is not a compared metric")
    return ComparedValue(
        metric=metric,
        card=_optional_decimal_c(item["card"], f"{label}.card"),
        baseline=_optional_decimal_c(item["baseline"], f"{label}.baseline"),
        difference=_optional_decimal_c(item["difference"], f"{label}.difference"),
        card_missing=_optional_str_c(item["card_missing"], f"{label}.card_missing"),
        baseline_missing=_optional_str_c(item["baseline_missing"], f"{label}.baseline_missing"),
    )


def _daily_comparison_of(payload: object) -> DailyComparison:
    day = _keys(
        payload,
        (
            "common_days",
            "card_days_missing",
            "baseline_days_missing",
            "correlation",
            "correlation_missing",
            "both_held_days",
            "overlap_ratio",
            "overlap_missing",
        ),
        "baseline comparison daily",
    )
    return DailyComparison(
        common_days=_int_of(day["common_days"], "daily.common_days"),
        card_days_missing=_optional_str_c(day["card_days_missing"], "daily.card_days_missing"),
        baseline_days_missing=_optional_str_c(
            day["baseline_days_missing"], "daily.baseline_days_missing"
        ),
        correlation=_optional_decimal_c(day["correlation"], "daily.correlation"),
        correlation_missing=_optional_str_c(
            day["correlation_missing"], "daily.correlation_missing"
        ),
        both_held_days=_int_of(day["both_held_days"], "daily.both_held_days"),
        overlap_ratio=_optional_decimal_c(day["overlap_ratio"], "daily.overlap_ratio"),
        overlap_missing=_optional_str_c(day["overlap_missing"], "daily.overlap_missing"),
    )


def _baseline_key_of(payload: object) -> BaselineKeyView:
    key = _keys(
        payload,
        (
            "symbol",
            "research_policy_version",
            "standard_snapshot",
            "candidate_snapshot",
            "definition",
            "definition_version",
            "experiment_name",
        ),
        "baseline comparison key",
    )
    return BaselineKeyView(
        symbol=_str_of(key["symbol"], "key.symbol"),
        research_policy_version=_int_of(
            key["research_policy_version"], "key.research_policy_version"
        ),
        standard_snapshot=_str_of(key["standard_snapshot"], "key.standard_snapshot"),
        candidate_snapshot=_str_of(key["candidate_snapshot"], "key.candidate_snapshot"),
        definition=_optional_str_c(key["definition"], "key.definition"),
        definition_version=_optional_int_c(key["definition_version"], "key.definition_version"),
        experiment_name=_optional_str_c(key["experiment_name"], "key.experiment_name"),
    )


def _baseline_comparison_of(payload: object) -> BaselineComparisonReport:
    label = "baseline comparison report"
    item = _keys(
        payload,
        (
            "schema_version",
            "variant",
            "state",
            "detail",
            "key",
            "baseline_git_commit",
            "path",
            "folds",
            "daily",
        ),
        label,
    )
    folds: list[FoldComparison] = []
    for entry in _list_of(item["folds"], f"{label}.folds"):
        fold = _keys(entry, ("fold_index", "values"), f"{label}.folds")
        folds.append(
            FoldComparison(
                fold_index=_int_of(fold["fold_index"], "folds.fold_index"),
                values=tuple(
                    _compared_value_of(value) for value in _list_of(fold["values"], "folds.values")
                ),
            )
        )
    return BaselineComparisonReport(
        schema_version=_int_of(item["schema_version"], f"{label}.schema_version"),
        variant=Variant(_str_of(item["variant"], f"{label}.variant")),
        state=BaselineState(_str_of(item["state"], f"{label}.state")),
        detail=_optional_str_c(item["detail"], f"{label}.detail"),
        key=_baseline_key_of(item["key"]),
        baseline_git_commit=_optional_str_c(item["baseline_git_commit"], "baseline_git_commit"),
        path=tuple(_compared_value_of(value) for value in _list_of(item["path"], f"{label}.path")),
        folds=tuple(folds),
        daily=None if item["daily"] is None else _daily_comparison_of(item["daily"]),
    )


def _trade_diagnostic_row_of(payload: object) -> TradeDiagnosticRow:
    label = "trade diagnostic row"
    item = _keys(
        payload,
        (
            "fold_index",
            "run_id",
            "trade_seq",
            "position_id",
            "side",
            "close_cause",
            "entry_at",
            "exit_at",
            "trade_profit",
            "gross_profit",
            "commission",
            "spread",
            "slippage",
            "swap",
            "cost_missing",
            "one_r",
            "price_r",
            "r_unavailable",
        ),
        label,
    )
    cause = item["close_cause"]
    missing = item["cost_missing"]
    if not isinstance(missing, bool):
        raise KernelValueError(f"{label}.cost_missing must be a bool")
    reason = item["r_unavailable"]
    return TradeDiagnosticRow(
        fold_index=_int_of(item["fold_index"], f"{label}.fold_index"),
        run_id=RunId(_hex_id(item["run_id"], f"{label}.run_id")),
        trade_seq=_int_of(item["trade_seq"], f"{label}.trade_seq"),
        position_id=PositionId.parse(_str_of(item["position_id"], f"{label}.position_id")),
        side=OrderSide(_str_of(item["side"], f"{label}.side")),
        close_cause=None if cause is None else CloseCause(_str_of(cause, f"{label}.close_cause")),
        entry_at=UtcTime.parse(_str_of(item["entry_at"], f"{label}.entry_at")),
        exit_at=UtcTime.parse(_str_of(item["exit_at"], f"{label}.exit_at")),
        trade_profit=_money_c(item["trade_profit"], f"{label}.trade_profit"),
        gross_profit=_money_c(item["gross_profit"], f"{label}.gross_profit"),
        commission=_money_c(item["commission"], f"{label}.commission"),
        spread=_money_c(item["spread"], f"{label}.spread"),
        slippage=_money_c(item["slippage"], f"{label}.slippage"),
        swap=_optional_money_c(item["swap"], f"{label}.swap"),
        cost_missing=missing,
        one_r=_optional_money_c(item["one_r"], f"{label}.one_r"),
        price_r=_optional_decimal_c(item["price_r"], f"{label}.price_r"),
        r_unavailable=None
        if reason is None
        else RUnavailableReason(_str_of(reason, f"{label}.r_unavailable")),
    )


def _cost_row_of(payload: object) -> CostRow:
    item = _keys(payload, ("kind", "total", "mean_r"), "cost row")
    return CostRow(
        kind=CostRowKind(_str_of(item["kind"], "cost row.kind")),
        total=_optional_money_c(item["total"], "cost row.total"),
        mean_r=_optional_decimal_c(item["mean_r"], "cost row.mean_r"),
    )


def _cost_comparison_of(payload: object) -> CostComparison:
    label = "cost comparison"
    item = _keys(
        payload,
        (
            "trade_count",
            "r_count",
            "cost_missing_count",
            "swap_unmodeled_count",
            "flipped_count",
            "rows",
            "cost_median_r",
        ),
        label,
    )
    return CostComparison(
        trade_count=_int_of(item["trade_count"], f"{label}.trade_count"),
        r_count=_int_of(item["r_count"], f"{label}.r_count"),
        cost_missing_count=_int_of(item["cost_missing_count"], f"{label}.cost_missing_count"),
        swap_unmodeled_count=_int_of(item["swap_unmodeled_count"], f"{label}.swap_unmodeled_count"),
        flipped_count=_int_of(item["flipped_count"], f"{label}.flipped_count"),
        rows=tuple(_cost_row_of(entry) for entry in _list_of(item["rows"], f"{label}.rows")),
        cost_median_r=_optional_decimal_c(item["cost_median_r"], f"{label}.cost_median_r"),
    )


def _trade_diagnostics_of(payload: object) -> TradeDiagnosticsReport:
    """取引の診断の成果物の正規化形を型へ戻す（D44 §6.1）。

    形式の版 1（実装 PR 1 の形）は `excursions`・`segments`・`funnel`・`widths` の項目を、版 2
    （実装 PR 2 の形）は `segments`・`funnel`・`widths` の項目を、版 3（実装 PR 3 の形）は
    `widths` の項目を持たない。版 4 はすべて持つ。
    """
    label = "trade diagnostics report"
    if not isinstance(payload, Mapping):
        raise KernelValueError(f"{label} must be an object")
    version = payload.get("schema_version")
    absent = (
        fields_absent_in_schema(version)
        if isinstance(version, int) and not isinstance(version, bool)
        else frozenset()
    )
    names = tuple(
        name for name in TradeDiagnosticsReport.__dataclass_fields__ if name not in absent
    )
    item = _keys(payload, names, label)
    reason = item["reason"]
    costs = item["costs"]
    excursions = item.get("excursions")
    segments = item.get("segments")
    funnel = item.get("funnel")
    widths = item.get("widths")
    return TradeDiagnosticsReport(
        schema_version=_int_of(item["schema_version"], f"{label}.schema_version"),
        diagnostics_version=_int_of(item["diagnostics_version"], f"{label}.diagnostics_version"),
        variant=Variant(_str_of(item["variant"], f"{label}.variant")),
        status=TradeDiagnosticsStatus(_str_of(item["status"], f"{label}.status")),
        reason=None if reason is None else _str_of(reason, f"{label}.reason"),
        folds=tuple(
            _int_of(entry, f"{label}.folds") for entry in _list_of(item["folds"], f"{label}.folds")
        ),
        trades=tuple(
            _trade_diagnostic_row_of(entry) for entry in _list_of(item["trades"], f"{label}.trades")
        ),
        costs=None if costs is None else _cost_comparison_of(costs),
        excursions=None if excursions is None else _excursion_diagnostics_of(excursions),
        segments=None if segments is None else _segment_diagnostics_of(segments),
        funnel=None if funnel is None else _funnel_diagnostics_of(funnel),
        widths=None if widths is None else _width_diagnostics_of(widths),
    )


# --- 項目 2・3・4（最大含み益・最大含み損・入場の後の値動き。D44 §6.1。実装 PR 2）-------------


def _bool_c(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise KernelValueError(f"{label} must be a bool")
    return value


def _post_entry_move_of(payload: object) -> PostEntryMove:
    label = "post entry move"
    item = _keys(payload, ("horizon_minutes", "status", "move", "move_pips", "move_r"), label)
    return PostEntryMove(
        horizon_minutes=_int_of(item["horizon_minutes"], f"{label}.horizon_minutes"),
        status=PostEntryStatus(_str_of(item["status"], f"{label}.status")),
        move=_optional_decimal_c(item["move"], f"{label}.move"),
        move_pips=_optional_decimal_c(item["move_pips"], f"{label}.move_pips"),
        move_r=_optional_decimal_c(item["move_r"], f"{label}.move_r"),
    )


def _trade_excursion_row_of(payload: object) -> TradeExcursionRow:
    label = "trade excursion row"
    item = _keys(
        payload,
        (
            "fold_index",
            "trade_seq",
            "outcome",
            "exit_undetermined",
            "unrecorded_minutes",
            "mfe",
            "mae",
            "mfe_pips",
            "mae_pips",
            "mfe_r",
            "mae_r",
            "post_entry",
        ),
        label,
    )
    return TradeExcursionRow(
        fold_index=_int_of(item["fold_index"], f"{label}.fold_index"),
        trade_seq=_int_of(item["trade_seq"], f"{label}.trade_seq"),
        outcome=TradeOutcome(_str_of(item["outcome"], f"{label}.outcome")),
        exit_undetermined=_bool_c(item["exit_undetermined"], f"{label}.exit_undetermined"),
        unrecorded_minutes=_int_of(item["unrecorded_minutes"], f"{label}.unrecorded_minutes"),
        mfe=_decimal_of(item["mfe"], f"{label}.mfe"),
        mae=_decimal_of(item["mae"], f"{label}.mae"),
        mfe_pips=_decimal_of(item["mfe_pips"], f"{label}.mfe_pips"),
        mae_pips=_decimal_of(item["mae_pips"], f"{label}.mae_pips"),
        mfe_r=_optional_decimal_c(item["mfe_r"], f"{label}.mfe_r"),
        mae_r=_optional_decimal_c(item["mae_r"], f"{label}.mae_r"),
        post_entry=tuple(
            _post_entry_move_of(entry)
            for entry in _list_of(item["post_entry"], f"{label}.post_entry")
        ),
    )


def _optional_shares_of(value: object, label: str) -> tuple[Decimal, ...] | None:
    if value is None:
        return None
    return tuple(_decimal_of(entry, label) for entry in _list_of(value, label))


def _excursion_segment_of(payload: object) -> ExcursionSegment:
    label = "excursion segment"
    item = _keys(
        payload,
        (
            "group",
            "trade_count",
            "r_count",
            "mfe_median_r",
            "mfe_shares",
            "mae_median_r",
            "mae_shares",
            "mfe_median_pips",
            "mae_median_pips",
        ),
        label,
    )
    return ExcursionSegment(
        group=ExcursionGroup(_str_of(item["group"], f"{label}.group")),
        trade_count=_int_of(item["trade_count"], f"{label}.trade_count"),
        r_count=_int_of(item["r_count"], f"{label}.r_count"),
        mfe_median_r=_optional_decimal_c(item["mfe_median_r"], f"{label}.mfe_median_r"),
        mfe_shares=_optional_shares_of(item["mfe_shares"], f"{label}.mfe_shares"),
        mae_median_r=_optional_decimal_c(item["mae_median_r"], f"{label}.mae_median_r"),
        mae_shares=_optional_shares_of(item["mae_shares"], f"{label}.mae_shares"),
        mfe_median_pips=_optional_decimal_c(item["mfe_median_pips"], f"{label}.mfe_median_pips"),
        mae_median_pips=_optional_decimal_c(item["mae_median_pips"], f"{label}.mae_median_pips"),
    )


def _post_entry_segment_of(payload: object) -> PostEntrySegment:
    label = "post entry segment"
    item = _keys(
        payload,
        (
            "horizon_minutes",
            "group",
            "measured_count",
            "r_count",
            "past_run_end_count",
            "no_record_count",
            "mean_r",
            "median_r",
            "favorable_share",
            "median_pips",
        ),
        label,
    )
    return PostEntrySegment(
        horizon_minutes=_int_of(item["horizon_minutes"], f"{label}.horizon_minutes"),
        group=ExcursionGroup(_str_of(item["group"], f"{label}.group")),
        measured_count=_int_of(item["measured_count"], f"{label}.measured_count"),
        r_count=_int_of(item["r_count"], f"{label}.r_count"),
        past_run_end_count=_int_of(item["past_run_end_count"], f"{label}.past_run_end_count"),
        no_record_count=_int_of(item["no_record_count"], f"{label}.no_record_count"),
        mean_r=_optional_decimal_c(item["mean_r"], f"{label}.mean_r"),
        median_r=_optional_decimal_c(item["median_r"], f"{label}.median_r"),
        favorable_share=_optional_decimal_c(item["favorable_share"], f"{label}.favorable_share"),
        median_pips=_optional_decimal_c(item["median_pips"], f"{label}.median_pips"),
    )


def _excursion_tables_of(payload: object) -> ExcursionTables:
    label = "excursion tables"
    item = _keys(
        payload,
        (
            "trade_count",
            "r_count",
            "exit_undetermined_count",
            "unrecorded_trade_count",
            "break_even_count",
            "segments",
            "mfe_reached_loss_count",
            "mfe_reached_loss_share",
            "post_entry",
        ),
        label,
    )
    return ExcursionTables(
        trade_count=_int_of(item["trade_count"], f"{label}.trade_count"),
        r_count=_int_of(item["r_count"], f"{label}.r_count"),
        exit_undetermined_count=_int_of(
            item["exit_undetermined_count"], f"{label}.exit_undetermined_count"
        ),
        unrecorded_trade_count=_int_of(
            item["unrecorded_trade_count"], f"{label}.unrecorded_trade_count"
        ),
        break_even_count=_int_of(item["break_even_count"], f"{label}.break_even_count"),
        segments=tuple(
            _excursion_segment_of(entry)
            for entry in _list_of(item["segments"], f"{label}.segments")
        ),
        mfe_reached_loss_count=_int_of(
            item["mfe_reached_loss_count"], f"{label}.mfe_reached_loss_count"
        ),
        mfe_reached_loss_share=_optional_decimal_c(
            item["mfe_reached_loss_share"], f"{label}.mfe_reached_loss_share"
        ),
        post_entry=tuple(
            _post_entry_segment_of(entry)
            for entry in _list_of(item["post_entry"], f"{label}.post_entry")
        ),
    )


def _excursion_diagnostics_of(payload: object) -> ExcursionDiagnostics:
    label = "excursion diagnostics"
    item = _keys(payload, ("status", "reason", "trades", "tables"), label)
    reason = item["reason"]
    tables = item["tables"]
    return ExcursionDiagnostics(
        status=ExcursionStatus(_str_of(item["status"], f"{label}.status")),
        reason=None if reason is None else _str_of(reason, f"{label}.reason"),
        trades=tuple(
            _trade_excursion_row_of(entry) for entry in _list_of(item["trades"], f"{label}.trades")
        ),
        tables=None if tables is None else _excursion_tables_of(tables),
    )


# --- 項目 5〜9（区分ごとの損益と通過件数。D44 §6.1。実装 PR 3）--------------------------------


def _trade_segment_row_of(payload: object) -> TradeSegmentRow:
    label = "trade segment row"
    item = _keys(payload, ("fold_index", "trade_seq", "session", "weekday"), label)
    return TradeSegmentRow(
        fold_index=_int_of(item["fold_index"], f"{label}.fold_index"),
        trade_seq=_int_of(item["trade_seq"], f"{label}.trade_seq"),
        session=TradingSession(_str_of(item["session"], f"{label}.session")),
        weekday=TradingWeekday(_str_of(item["weekday"], f"{label}.weekday")),
    )


def _segment_row_of(payload: object) -> SegmentRow:
    label = "segment row"
    item = _keys(
        payload,
        (
            "key",
            "trade_count",
            "r_count",
            "total",
            "mean_r",
            "win_rate",
            "median_holding_seconds",
        ),
        label,
    )
    return SegmentRow(
        key=_str_of(item["key"], f"{label}.key"),
        trade_count=_int_of(item["trade_count"], f"{label}.trade_count"),
        r_count=_int_of(item["r_count"], f"{label}.r_count"),
        total=_optional_money_c(item["total"], f"{label}.total"),
        mean_r=_optional_decimal_c(item["mean_r"], f"{label}.mean_r"),
        win_rate=_optional_decimal_c(item["win_rate"], f"{label}.win_rate"),
        median_holding_seconds=_optional_decimal_c(
            item["median_holding_seconds"], f"{label}.median_holding_seconds"
        ),
    )


def _segment_table_of(payload: object) -> SegmentTable:
    label = "segment table"
    item = _keys(payload, ("kind", "rows"), label)
    return SegmentTable(
        kind=SegmentKind(_str_of(item["kind"], f"{label}.kind")),
        rows=tuple(_segment_row_of(entry) for entry in _list_of(item["rows"], f"{label}.rows")),
    )


def _segment_diagnostics_of(payload: object) -> SegmentDiagnostics:
    label = "segment diagnostics"
    item = _keys(payload, ("status", "reason", "trades", "tables"), label)
    reason = item["reason"]
    tables = item["tables"]
    return SegmentDiagnostics(
        status=SegmentStatus(_str_of(item["status"], f"{label}.status")),
        reason=None if reason is None else _str_of(reason, f"{label}.reason"),
        trades=tuple(
            _trade_segment_row_of(entry) for entry in _list_of(item["trades"], f"{label}.trades")
        ),
        tables=None
        if tables is None
        else tuple(_segment_table_of(entry) for entry in _list_of(tables, f"{label}.tables")),
    )


def _key_counts_of(payload: object, label: str) -> tuple[KeyCount, ...]:
    found: list[KeyCount] = []
    for entry in _list_of(payload, label):
        item = _keys(entry, ("key", "count"), label)
        found.append(
            KeyCount(
                key=_str_of(item["key"], f"{label}.key"),
                count=_int_of(item["count"], f"{label}.count"),
            )
        )
    return tuple(found)


def _condition_counts_of(payload: object) -> ConditionCounts:
    label = "condition counts"
    item = _keys(payload, ("status", "reason", "rows"), label)
    reason = item["reason"]
    rows: list[ConditionCount] = []
    for entry in _list_of(item["rows"], f"{label}.rows"):
        row = _keys(entry, ("condition", "evaluated", "satisfied", "satisfied_share"), label)
        rows.append(
            ConditionCount(
                condition=_str_of(row["condition"], f"{label}.condition"),
                evaluated=_int_of(row["evaluated"], f"{label}.evaluated"),
                satisfied=_int_of(row["satisfied"], f"{label}.satisfied"),
                satisfied_share=_optional_decimal_c(
                    row["satisfied_share"], f"{label}.satisfied_share"
                ),
            )
        )
    return ConditionCounts(
        status=FunnelStatus(_str_of(item["status"], f"{label}.status")),
        reason=None if reason is None else _str_of(reason, f"{label}.reason"),
        rows=tuple(rows),
    )


def _funnel_diagnostics_of(payload: object) -> FunnelDiagnostics:
    label = "funnel diagnostics"
    item = _keys(
        payload,
        (
            "status",
            "reason",
            "run_count",
            "request_outcomes",
            "opportunity_terminals",
            "entry_rejections",
            "filled_entries",
            "closed_trades",
            "conditions",
        ),
        label,
    )
    reason = item["reason"]
    conditions = item["conditions"]
    return FunnelDiagnostics(
        status=FunnelStatus(_str_of(item["status"], f"{label}.status")),
        reason=None if reason is None else _str_of(reason, f"{label}.reason"),
        run_count=_int_of(item["run_count"], f"{label}.run_count"),
        request_outcomes=_key_counts_of(item["request_outcomes"], f"{label}.request_outcomes"),
        opportunity_terminals=_key_counts_of(
            item["opportunity_terminals"], f"{label}.opportunity_terminals"
        ),
        entry_rejections=_key_counts_of(item["entry_rejections"], f"{label}.entry_rejections"),
        filled_entries=_int_of(item["filled_entries"], f"{label}.filled_entries"),
        closed_trades=_int_of(item["closed_trades"], f"{label}.closed_trades"),
        conditions=None if conditions is None else _condition_counts_of(conditions),
    )


# --- 項目 10（ストップロスと利確の幅の近似。D44 §6.1。実装 PR 4）----------------------------------


def _trade_width_row_of(payload: object) -> TradeWidthRow:
    label = "trade width row"
    item = _keys(payload, ("fold_index", "trade_seq", "actual_r", "results"), label)
    results: list[TradeWidthResult] = []
    for entry in _list_of(item["results"], f"{label}.results"):
        result = _keys(entry, ("condition", "outcome", "value_r"), f"{label}.results")
        results.append(
            TradeWidthResult(
                condition=WidthCondition(_str_of(result["condition"], f"{label}.condition")),
                outcome=WidthOutcome(_str_of(result["outcome"], f"{label}.outcome")),
                value_r=_optional_decimal_c(result["value_r"], f"{label}.value_r"),
            )
        )
    return TradeWidthRow(
        fold_index=_int_of(item["fold_index"], f"{label}.fold_index"),
        trade_seq=_int_of(item["trade_seq"], f"{label}.trade_seq"),
        actual_r=_optional_decimal_c(item["actual_r"], f"{label}.actual_r"),
        results=tuple(results),
    )


def _width_row_of(payload: object) -> WidthRow:
    label = "width row"
    item = _keys(
        payload,
        (
            "condition",
            "trade_count",
            "r_count",
            "touched_count",
            "unapproximable_count",
            "total_r",
            "mean_r",
        ),
        label,
    )
    condition = item["condition"]
    return WidthRow(
        condition=None
        if condition is None
        else WidthCondition(_str_of(condition, f"{label}.condition")),
        trade_count=_int_of(item["trade_count"], f"{label}.trade_count"),
        r_count=_int_of(item["r_count"], f"{label}.r_count"),
        touched_count=_int_of(item["touched_count"], f"{label}.touched_count"),
        unapproximable_count=_int_of(item["unapproximable_count"], f"{label}.unapproximable_count"),
        total_r=_optional_decimal_c(item["total_r"], f"{label}.total_r"),
        mean_r=_optional_decimal_c(item["mean_r"], f"{label}.mean_r"),
    )


def _width_diagnostics_of(payload: object) -> WidthDiagnostics:
    label = "width diagnostics"
    item = _keys(payload, ("status", "reason", "trades", "rows"), label)
    reason = item["reason"]
    rows = item["rows"]
    return WidthDiagnostics(
        status=WidthStatus(_str_of(item["status"], f"{label}.status")),
        reason=None if reason is None else _str_of(reason, f"{label}.reason"),
        trades=tuple(
            _trade_width_row_of(entry) for entry in _list_of(item["trades"], f"{label}.trades")
        ),
        rows=None
        if rows is None
        else tuple(_width_row_of(entry) for entry in _list_of(rows, f"{label}.rows")),
    )
