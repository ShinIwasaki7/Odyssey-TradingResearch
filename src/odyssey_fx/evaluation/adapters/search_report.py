"""探索の実験のレポートと試行台帳の一覧（D09 §11.5・§10.4・§8・§10.12.3・§11.4、D07 §22）。

探索の実験の版のディレクトリの保存済みの成果物（記録票・結末記録・開始記録・試行記録・選定記録・
束縛の記録・集約表 `trial_metrics`・評価の成果物・run の成果物）と、試行台帳と研究ポリシーの版の
登録簿**だけ**から、9つの見出し（D09 §11.5 の表）を同じ順・同じ見出し語で並べたレポートを作る。
**評価を求め直さない**（指標の値・条件の結果・判定は保存済みのものを写す。表示のための導出値
（最長の無取引期間・中央値・最小・最大）だけを domain の純粋関数で求める）。

- 単一実行の実験のレポート（`evaluation.adapters.report`）とは別の書式であり、あちらの出力は
  変えない。書き込みの規則（同じなら何もしない・違えば `report.<n>.md` へ退避してから書く）は
  同じ関数（`write_report_text`）を使う。
- **決定論**: 壁時計の時刻・絶対パスを入れない。読み出しの失敗の理由に絶対パスが含まれうる
  ものは、成果物のルートディレクトリを `<成果物のルートディレクトリ>` に置き換えて出す
  （D07 §22.1）。
- 読めない表は例外にせず「読めない（理由）」と書く。ただし、同じ世代の記録が食い違う場合
  （束縛の照合の R2・R4。D09 §10.12.3）は記録を一世代として読めないので
  `SearchReportReadError`（読込の誤り。合成が終了コード 2 にする）で止める。
- 研究ポリシーの版の登録簿は合成が読んで照合し、要素を渡す（`app.config` は `evaluation` から
  参照できない。D01 §3）。

Parquet を開くのは `fs_store`・`report` とこのモジュールだけである（D01 §5・ADR-0025）。
"""

from __future__ import annotations

import dataclasses
import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from pathlib import Path
from typing import Final

import polars as pl

from odyssey_fx.backtest.domain.account import AccountSpec
from odyssey_fx.backtest.domain.orders import CloseCause, OrderSide
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.money import Money, decimal_from_str, kernel_context
from odyssey_fx.common.refs import (
    CodeDigest,
    ContentDigest,
    EnvDigest,
    LockDigest,
    PolicyRef,
    SnapshotRef,
    StrategyRef,
)
from odyssey_fx.common.symbol import SymbolSpecRef
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.timeframe import TimeframeRef
from odyssey_fx.evaluation.adapters.fs_store import (
    EXPERIMENT_OUTCOME_FILE,
    TRIAL_LEDGER_PATH,
    FileSystemResultRepository,
    TrialLedgerPlace,
    evaluation_directory,
    read_baseline_comparison,
    read_experiment_manifest,
    read_experiment_outcome,
    read_ledger_binding,
    read_path_records,
    read_regime_report,
    read_selections,
    read_trade_diagnostics,
    read_trial_ledger_file,
    read_trial_metrics,
    read_unit_records,
    run_directory,
    unit_name,
)

# 表の部品 `_code`・`_cell` は `report.py` の定義に寄せた（D35 の PR 3-3）。同じ名前で import する。
from odyssey_fx.evaluation.adapters.report import (
    ReportWrite,
    _cell,
    _code,
    spread_material_note,
    write_report_text,
)
from odyssey_fx.evaluation.adapters.screening_artifact import (
    SCREENING_JSON_NAME,
    SCREENING_MARKDOWN_NAME,
    StoredScreening,
    read_stored_screening,
)
from odyssey_fx.evaluation.adapters.stage_artifact import STAGES_DIRECTORY
from odyssey_fx.evaluation.adapters.stage_table import (
    CheckedStageTable,
    StageTableSources,
    checked_stage_table,
    has_stage_table,
    read_stage_card,
)
from odyssey_fx.evaluation.application.evaluate_run import equity_points
from odyssey_fx.evaluation.application.manifest import EvaluationTable, RunEvaluationId
from odyssey_fx.evaluation.application.ports import (
    EvaluationReadFailure,
    ManifestReadFailure,
    TrialLedgerContents,
    TrialLedgerReadFailure,
)
from odyssey_fx.evaluation.domain.baseline_comparison import (
    COMPARED_METRICS,
    NO_RECORDED_VERSION,
    BaselineComparisonReport,
    BaselineState,
    ComparedValue,
    ValueMissing,
    baseline_comparison_digest,
    is_baseline_experiment,
)
from odyssey_fx.evaluation.domain.diagnostics import (
    SwapFact,
    TradeFact,
    concentration,
    holding_summary,
    reward_summary,
    statistics_summary,
    swap_summary,
    timing_summary,
    yearly_counts,
)
from odyssey_fx.evaluation.domain.experiment import (
    ExperimentManifest,
    ExperimentOutcome,
    ExperimentStatus,
)
from odyssey_fx.evaluation.domain.metrics import (
    METRIC_KINDS,
    AmountValue,
    CountValue,
    DurationValue,
    MetricId,
    MetricKind,
    MetricRecord,
    MetricUnavailableReason,
    MetricValue,
    PriceOffsetValue,
    RatioValue,
    Unavailable,
    annualized_return,
    annualized_sharpe_ratio,
    trading_day_ends,
)
from odyssey_fx.evaluation.domain.path import (
    PathEnd,
    PathSegmentEnd,
    PathSegmentStart,
    PathSummaryV5,
)
from odyssey_fx.evaluation.domain.regimes import (
    RegimeLabel,
    RegimeReport,
    RegimeReportStatus,
    UnlabeledReason,
)
from odyssey_fx.evaluation.domain.research_policy import RegistryEntry, current_standard_version
from odyssey_fx.evaluation.domain.search import (
    CandidateStatus,
    ComparisonBasis,
    ComparisonBasisV6,
    ConditionOutcome,
    ConditionResult,
    ConditionScope,
    DeflatedDownsideResult,
    EvaluationStandard,
    EvaluationStandardV5,
    EvidenceAxis,
    FoldSelection,
    FoldVerdict,
    LedgerRowKind,
    LossConcentrationResult,
    MetricCondition,
    NeighborConditionResult,
    ParameterAssignment,
    ProfitabilityAxis,
    ProfitFactorResult,
    ScreeningLedgerResult,
    SearchOutcome,
    SearchPlan,
    SearchVerdict,
    StageLedgerResult,
    StandardPurpose,
    SufficiencyShortfallKind,
    TrialLedgerBinding,
    TrialLedgerEntry,
    TrialLedgerEvent,
    TrialLedgerLine,
    TrialPhase,
    TrialPlan,
    TrialRunRecord,
    TrialStatus,
    TrialUnitKey,
    ValidationRuleV5,
    ValidationUnitEvaluation,
    VariantOutcome,
    count_prior_executions,
    count_trial_statuses,
    derive_trial_status,
    finished_line_of,
    frequency_class_of,
    grid_neighbors,
    interim_floor_results,
    ledger_kind,
    longest_idle_period,
    median_of,
    screening_result_of,
    stage_result_of,
    started_line_of,
)
from odyssey_fx.evaluation.domain.splits import Fold, SplitSpec, check_full_coverage
from odyssey_fx.evaluation.domain.stage_comparison import (
    NOT_BUILDABLE_WORDS,
    PATH_COLUMNS,
    CellMissing,
    DiagnosticColumn,
    StageCaution,
    StageRowState,
    StageTable,
    StageTableRow,
    UnavailableReason,
)
from odyssey_fx.evaluation.domain.stage_run import OpenOpportunities, StageRefusalReason
from odyssey_fx.evaluation.domain.status import CheckOutcome, EvaluationStatus
from odyssey_fx.evaluation.domain.trade_diagnostics import (
    MIN_SEGMENT_TRADES,
    CostRowKind,
    RUnavailableReason,
    TradeDiagnosticsReport,
    TradeDiagnosticsStatus,
    trade_diagnostics_digest,
)
from odyssey_fx.evaluation.domain.trade_excursions import (
    MAE_THRESHOLDS_R,
    MFE_LOSS_THRESHOLD_R,
    MFE_THRESHOLDS_R,
    ExcursionDiagnostics,
    ExcursionGroup,
    ExcursionSegment,
    ExcursionStatus,
    PostEntrySegment,
)
from odyssey_fx.evaluation.domain.trade_funnel import (
    ACCEPTED_KEY,
    EVALUATED_KEY,
    REJECTED_ATTEMPT_KEY,
    ConditionCounts,
    FunnelDiagnostics,
    FunnelStatus,
    KeyCount,
)
from odyssey_fx.evaluation.domain.trade_segments import (
    NOT_RECORDED_CAUSE,
    SegmentKind,
    SegmentRow,
    SegmentStatus,
    SegmentTable,
    TradingSession,
    TradingWeekday,
)
from odyssey_fx.evaluation.domain.trade_widths import (
    LevelKind,
    WidthCondition,
    WidthDiagnostics,
    WidthRow,
    WidthStatus,
    condition_setting,
)
from odyssey_fx.evaluation.domain.variant import VARIANTS, RunVariants, Variant
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.integrity import CheckKind
from odyssey_fx.marketdata.domain.spread_table import SpreadTableRef
from odyssey_fx.marketdata.domain.swap_table import SwapTableRef

__all__ = [
    "SEARCH_REPORT_HEADINGS",
    "SearchReportReadError",
    "basis_items",
    "build_search_report",
    "ledger_listing",
    "policy_standing",
    "write_search_report",
]

#: 探索の実験のレポートの見出し（D09 §11.5 の表。同じ順・同じ見出し語）。
SEARCH_REPORT_HEADINGS: Final = (
    "## 1. 判定",
    "## 2. 判定の理由",
    "## 3. fold ごとの成績",
    "## 4. 指標の計算可否",
    "## 5. fold 全体の水準",
    "## 6. 証拠の十分さ",
    "## 7. 比較の前提",
    "## 8. 試行台帳",
    "## 9. 診断（判定に使わない）",
)


class SearchReportReadError(KernelValueError):
    """記録を一世代として読めない（読込の誤り。終了コード 2。D09 §10.12.3 の R2・R4）。"""


# --- 語彙の表示 ---------------------------------------------------------------------

_VERDICT_NAMES: Final[Mapping[SearchVerdict, str]] = {
    SearchVerdict.MEETS_STANDARD: "共通基準を満たす",
    SearchVerdict.BELOW_STANDARD: "共通基準を満たさない",
    SearchVerdict.INSUFFICIENT_EVIDENCE: "証拠不足",
    SearchVerdict.INCOMPLETE: "判定できない",
    SearchVerdict.MET_IN_MECHANISM_CHECK: "条件をすべて満たした",
}

#: 事前スクリーニングの結果の名前（初めの 4 つは `screening.md` の分類と同じ字。D46 第9.1節）。
_SCREENING_RESULT_NAMES: Final[Mapping[ScreeningLedgerResult, str]] = {
    ScreeningLedgerResult.DISPLAY_ONLY: "表示だけ",
    ScreeningLedgerResult.PASS: "通す",
    ScreeningLedgerResult.UNDECIDABLE: "判定できない",
    ScreeningLedgerResult.DROP: "落とす",
    ScreeningLedgerResult.UNAVAILABLE: "出せない",
}

_FOLD_VERDICT_NAMES: Final[Mapping[FoldVerdict, str]] = {
    FoldVerdict.FLOORS_MET: "最低条件をすべて満たした",
    FoldVerdict.FLOOR_BREACHED: "最低条件を割った",
    FoldVerdict.INSUFFICIENT_EVIDENCE: "証拠不足",
    FoldVerdict.NO_ELIGIBLE_TRIAL: "足切りを通る試行が無い",
    FoldVerdict.INCOMPLETE: "判定できない",
}

_STATUS_NAMES: Final[Mapping[TrialStatus, str]] = {
    TrialStatus.NOT_STARTED: "未試行",
    TrialStatus.COMPLETED: "試行済み",
    TrialStatus.FAILED: "失敗",
    TrialStatus.ABORTED: "中断",
}

#: 用途の1行目（D09 §11.5 の順1）。
_PURPOSE_LINES: Final[Mapping[StandardPurpose, str]] = {
    StandardPurpose.STANDARD: "用途: 共通基準の判定",
    StandardPurpose.MECHANISM_CHECK: (
        "用途: 機構の確認（共通基準の判定ではない。最終検証に進めない）"
    ),
}

#: 判定の直後の定型の注記（D09 §11.5 の順1 の文言そのまま）。
_FIXED_NOTES: Final[Mapping[StandardPurpose, str]] = {
    StandardPurpose.STANDARD: (
        "この判定は研究履歴の中の検証区間で共通基準を満たしたかどうかを示すもので、"
        "実運用で利益が出ることを示すものではない"
    ),
    StandardPurpose.MECHANISM_CHECK: (
        "この判定は仕組みの動作を確かめたもので、共通基準の判定ではなく、"
        "実運用で利益が出ることも示さない"
    ),
}

#: 順3 の表に出す指標（D09 §11.5 の順3）。
_TABLE_METRICS: Final = (
    MetricId.TRADE_COUNT,
    MetricId.EXPOSURE_RATE,
    MetricId.NET_PROFIT,
    MetricId.MAX_DRAWDOWN_MTM,
    MetricId.MAX_DRAWDOWN_MTM_RATE,
    MetricId.COST_CHARGED_TOTAL,
    MetricId.COST_PRICE_EMBEDDED_TOTAL,
)

#: 比率の表示の桁（小数第6位。D07 §22.1）。
_QUANTUM: Final = decimal_from_str("0.000001")
_SECONDS_PER_DAY: Final = 86_400

_STOPPED: Final = "未確定（途中で止まった）"
_NOT_SEARCHED: Final = "探索を行っていない（事前検査で止めた）。"


def _table(header: Sequence[str], rows: Sequence[Sequence[object]]) -> list[str]:
    lines = [
        "| " + " | ".join(_cell(item) for item in header) + " |",
        "|" + "|".join("---" for _ in header) + "|",
    ]
    lines.extend("| " + " | ".join(_cell(item) for item in row) + " |" for row in rows)
    return lines


def _fixed(value: Decimal) -> str:
    """表示の丸め（小数第6位まで `ROUND_HALF_EVEN`。保存値は変えない）。末尾の 0 は落とす。"""
    context = kernel_context()
    context.prec = max(context.prec, value.adjusted() + 1 + 6 + 1)
    shown = value.quantize(_QUANTUM, rounding=ROUND_HALF_EVEN, context=context)
    text = format(shown, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _days(duration: timedelta) -> str:
    """期間を単位を明示した表記で（例: `12日3時間15分`。D09 §11.5 の表の下の注記）。

    値が 0 の単位は省き、全部 0 なら `0秒`。秒未満があれば秒を小数で出す。表示だけの変換で、
    保存値は変えない（2026-10-05 の人間の決定。D09 §17.7.5 の7）。
    """
    micro = (duration.days * _SECONDS_PER_DAY + duration.seconds) * 1_000_000 + (
        duration.microseconds
    )
    sign = "-" if micro < 0 else ""
    whole, fraction = divmod(abs(micro), 1_000_000)
    days, rest = divmod(whole, _SECONDS_PER_DAY)
    hours, rest = divmod(rest, 3_600)
    minutes, seconds = divmod(rest, 60)
    parts = [
        f"{amount}{unit}"
        for amount, unit in ((days, "日"), (hours, "時間"), (minutes, "分"))
        if amount
    ]
    if fraction:
        parts.append(f"{seconds}.{fraction:06d}".rstrip("0") + "秒")
    elif seconds:
        parts.append(f"{seconds}秒")
    return sign + ("".join(parts) or "0秒")


def _value_text(value: MetricValue) -> str:
    """指標の値の表示（金額は保存値のまま、比率は小数第6位まで。値なしは理由つき）。"""
    if isinstance(value, Unavailable):
        return f"値なし（{value.reason.value}）"
    if isinstance(value, AmountValue):
        return f"{format(value.amount.amount, 'f')} {value.amount.currency}"
    if isinstance(value, RatioValue):
        return _fixed(value.ratio)
    if isinstance(value, CountValue):
        return str(value.count)
    if isinstance(value, DurationValue):
        return _days(value.duration)
    if isinstance(value, PriceOffsetValue):
        return str(value.offset)
    return str(value)  # pragma: no cover - 値の区分は上で尽くしている


def _decimal_text(metric: MetricId, value: Decimal) -> str:
    """条件・選定の数値（比率は小数第6位まで、金額は保存値のまま）。"""
    if METRIC_KINDS[metric] is MetricKind.RATIO:
        return _fixed(value)
    return format(value, "f")


def _assignment_text(assignment: ParameterAssignment) -> str:
    return "、".join(
        f"{instance}.{parameter}={json.dumps(value.value, ensure_ascii=False)}"
        for instance, parameter, value in assignment.values
    )


def _verdict_text(verdict: SearchVerdict, purpose: StandardPurpose) -> str:
    """判定の表示（D09 §11.5 の順1。機構の確認では「機構の確認: 」を前に付ける）。"""
    prefix = "機構の確認: " if purpose is StandardPurpose.MECHANISM_CHECK else ""
    return f"{prefix}{_VERDICT_NAMES[verdict]}（{_code(verdict.value)}）"


def _ledger_verdict_text(verdict: SearchVerdict | None) -> str:
    """台帳の節と台帳の一覧の判定（日本語名とコード。D09 §11.4・§11.5 の順8。§17.7.5 の7）。"""
    if verdict is None:
        return "結末の行なし"
    return f"{_VERDICT_NAMES[verdict]}（{_code(verdict.value)}）"


def _stage_result_text(result: StageLedgerResult | None) -> str:
    """段の行の判定の所の表示（終わりの行が無ければ「結末の行なし」。D45 §20.6.3）。"""
    if result is None:
        return "段の比較: 結末の行なし"
    ending = "結果がある" if result is StageLedgerResult.AVAILABLE else "出せない"
    return f"段の比較: {ending}（判定しない）"


def _screening_result_text(result: ScreeningLedgerResult | None) -> str:
    """事前スクリーニングの行の「判定」の所に出す文（種類と結果。判定そのものは空。D46 の軽い確認
    d）。"""
    if result is None:
        return "事前スクリーニング: 結末の行なし"
    return f"事前スクリーニング: {_SCREENING_RESULT_NAMES[result]}"


def _fold_verdict_text(verdict: FoldVerdict, floor_breached_with_few_trades: bool) -> str:
    if floor_breached_with_few_trades:
        return f"証拠不足（最低条件を割った）（{_code(verdict.value)}）"
    return f"{_FOLD_VERDICT_NAMES[verdict]}（{_code(verdict.value)}）"


def _status_text(status: TrialStatus) -> str:
    return f"{_STATUS_NAMES[status]}（{_code(status.value)}）"


def _condition_label(condition: MetricCondition) -> str:
    return (
        f"{condition.metric.value} {condition.comparator.value}"
        f" {_decimal_text(condition.metric, condition.threshold)}"
    )


def _result_text(result: ConditionResult) -> str:
    if result.outcome is ConditionOutcome.UNCOMPUTABLE:
        reason = None if result.unavailable_reason is None else result.unavailable_reason.value
        return f"値なし（{reason}）→ {_code(result.outcome.value)}"
    if result.outcome is ConditionOutcome.NOT_JUDGED:
        reason = None if result.unavailable_reason is None else result.unavailable_reason.value
        return f"判定できない（{reason}）→ {_code(result.outcome.value)}"
    if isinstance(result, DeflatedDownsideResult) and result.observed is not None:
        # 確率は保存値のまま出す（閾値の近くで表示の丸めが結果と食い違わないように）。
        return f"{format(result.observed, 'f')} → {_code(result.outcome.value)}"
    if isinstance(result, ProfitFactorResult) and result.observed is None:
        return f"負け取引なし → {_code(result.outcome.value)}"
    observed = "" if result.observed is None else _decimal_text(result.metric, result.observed)
    if result.outcome is ConditionOutcome.NOT_APPLICABLE:
        prefix = f"{observed}（観測値）" if observed else ""
        return f"{prefix}当てない → {_code(result.outcome.value)}"
    return f"{observed} → {_code(result.outcome.value)}"


def _is_v5(inputs: _Inputs) -> bool:
    """研究ポリシーの版 5 以上の評価基準か（D24。版 4 以下の表示は変えない）。"""
    return isinstance(inputs.standard.validation, ValidationRuleV5)


def _scope_label(result: ConditionResult) -> str:
    """結果の範囲（fold・近傍の試行・全体）の表示。"""
    if isinstance(result, NeighborConditionResult):
        neighbor = (
            "近傍なし"
            if result.neighbor_trial_index is None
            else f"近傍の試行 {result.neighbor_trial_index}"
        )
        return f"fold {result.fold_index}（{neighbor}）"
    return "全体" if result.fold_index is None else str(result.fold_index)


def _scrub(text: str, roots: Sequence[Path]) -> str:
    """読み出しの失敗の理由から絶対パスを除く（決定論。D07 §22.1）。"""
    for root in roots:
        for form in {str(Path(root).resolve()), str(Path(root).absolute()), str(root)}:
            if form and form != ".":
                text = text.replace(form, "<成果物のルートディレクトリ>")
    return text


def policy_standing(
    manifest_policy: PolicyRef, purpose: StandardPurpose, registry: Sequence[RegistryEntry]
) -> str:
    """「現行／旧版／機構確認用」（D09 §10.11 の2。レポートを作った時点の登録簿での表示）。"""
    if purpose is StandardPurpose.MECHANISM_CHECK:
        return "機構確認用"
    current = current_standard_version(registry, manifest_policy.policy_id)
    return "現行" if current == manifest_policy.version else "旧版"


# --- 比較の前提の表示（レポートの順7 と台帳の一覧で共有。D09 §11.5・§11.4）-----------------


def _basis_value_text(value: object) -> str:
    if isinstance(value, PolicyRef):
        return f"{value.policy_kind}:{value.policy_id} v{value.version}（{value.digest.hex}）"
    if isinstance(value, SnapshotRef):
        return str(value.snapshot_id)
    if isinstance(value, StrategyRef):
        return f"{value.strategy_id} v{value.version}（{value.digest.hex}）"
    if isinstance(value, SymbolSpecRef):
        return f"{value.symbol} v{value.version}（{value.digest.hex}）"
    if isinstance(value, AccountSpec):
        amount = format(value.initial_balance.amount, "f")
        return f"{value.account_id}・{value.currency}・{amount} {value.initial_balance.currency}"
    if isinstance(value, (CodeDigest, LockDigest, EnvDigest)):
        return value.digest.hex
    if isinstance(value, (SwapTableRef, SpreadTableRef)):
        return f"{value.version_id}（研究の期間の部分 {value.research_part_digest}）"
    if isinstance(value, tuple) and all(isinstance(item, TimeframeRef) for item in value):
        return "、".join(f"{item.id} v{item.version}" for item in value)
    return str(value)


#: 比較の前提の全項目の名前と順（レポートと台帳の一覧で同じ）。
_BASIS_NAMES: Final[tuple[str, ...]] = tuple(
    field.name for field in dataclasses.fields(ComparisonBasisV6)
)

#: 前の形の行（形式版 2〜5）に欄が無い項目の表示。値が無い（使っていない）とは別の文にする。
BASIS_NOT_RECORDED: Final = "記録に無い"
_BASIS_NOT_USED: Final = "なし（使っていない）"
#: `ComparisonBasisV6` が足した項目（`None` は「使っていない」）。
_BASIS_ADDED: Final = frozenset(_BASIS_NAMES) - {
    field.name for field in dataclasses.fields(ComparisonBasis)
}


def basis_items(basis: ComparisonBasis) -> tuple[tuple[str, str], ...]:
    """比較の前提の全項目を、固定の名前（`ComparisonBasisV6` のフィールド名）と順で並べる。

    前の形の行に欄が無い項目は `BASIS_NOT_RECORDED`、欄があって値が無い項目は
    「なし（使っていない）」と書き分ける（D09 §11.4）。
    """

    def text(name: str) -> str:
        if name in _BASIS_ADDED:
            if not isinstance(basis, ComparisonBasisV6):
                return BASIS_NOT_RECORDED
            if getattr(basis, name) is None:
                return _BASIS_NOT_USED
        return _basis_value_text(getattr(basis, name))

    return tuple((name, text(name)) for name in _BASIS_NAMES)


# --- 読み出し ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Holdings:
    """検証区間の単位の保有区間（完了取引と未決済の建玉）。"""

    spans: tuple[tuple[UtcTime, UtcTime | None], ...]
    open_positions: int


def _read_holdings(root: Path, record: TrialRunRecord) -> _Holdings | str:
    """評価の取引表（入場・決済時刻）と run の建玉の表（未決済の建玉）を読む。

    D09 §11.5 の注記（最長の無取引期間と未決済の建玉の併記）。
    """
    evaluation = evaluation_directory(
        root, record.run_id, RunEvaluationId(record.run_evaluation_id)
    )
    trades_path = evaluation / f"{EvaluationTable.TRADES.value}.parquet"
    positions_path = run_directory(root, record.run_id) / "POSITIONS.parquet"
    relative = f"runs/{record.run_id.hex}"
    spans: list[tuple[UtcTime, UtcTime | None]] = []
    try:
        for path, label in ((trades_path, "取引表"), (positions_path, "建玉の表")):
            if path.is_symlink() or not path.is_file():
                return f"{label}（{relative} の下）が無い"
        trades = pl.read_parquet(trades_path, columns=["entry_at_time", "exit_at_time"])
        for start, end in trades.iter_rows():
            spans.append((UtcTime.parse(str(start)), UtcTime.parse(str(end))))
        positions = pl.read_parquet(positions_path, columns=["opened_at_time", "status"])
        open_count = 0
        for opened, status in positions.iter_rows():
            if status == "OPEN":
                open_count += 1
                spans.append((UtcTime.parse(str(opened)), None))
    except (OSError, ValueError, KernelValueError, pl.exceptions.PolarsError) as exc:
        return f"取引表か建玉の表（{relative} の下）を読めない: {type(exc).__name__}"
    return _Holdings(spans=tuple(spans), open_positions=open_count)


@dataclass(frozen=True, slots=True)
class _LedgerView:
    """順7・順8 の材料（D09 §10.12.3 の R1〜R7 のうち例外にしない状況）。"""

    case: str
    text: str
    binding: TrialLedgerBinding | None
    contents: TrialLedgerContents | None
    started: TrialLedgerLine | None


def _ledger_view(
    directory: Path,
    manifest: ExperimentManifest,
    outcome: ExperimentOutcome | None,
    has_starts: bool,
    read_ledger: Callable[[], TrialLedgerContents | TrialLedgerReadFailure],
) -> _LedgerView:
    """束縛の記録と台帳を照合する（D09 §10.12.3 の4。上から順に最初に当たったもの）。

    台帳は照合が台帳に進んだときだけ `read_ledger` で 1 回読む（R1・R3 では読まない）。
    R2・R4（同じ世代の記録が食い違う）は `SearchReportReadError`。
    """
    if outcome is not None and outcome.status is ExperimentStatus.REJECTED_BY_POLICY:
        return _LedgerView(
            "R1", "事前検査で止めたので台帳に書いていない（照合しない）。", None, None, None
        )
    try:
        binding = read_ledger_binding(directory)
    except KernelValueError as exc:
        raise SearchReportReadError(
            f"実行番号の束縛の記録が読めない（同じ世代の記録が食い違う。D09 §10.12.3 の R4）: {exc}"
        ) from exc
    if binding is None:
        if has_starts:
            raise SearchReportReadError(
                "束縛の記録 search/ledger_execution.json が無いのに開始記録がある（世代が混ざった"
                "構造の誤り。D09 §10.12.3 の R2）"
            )
        return _LedgerView(
            "R3",
            "この実行と台帳の行を対応付けられない（実行番号の記録が無い）。"
            "数え方 (a)(b) は出さない。",
            None,
            None,
            None,
        )
    if binding.experiment_id != manifest.experiment_id:
        raise SearchReportReadError(
            f"束縛の記録の experiment_id {binding.experiment_id} が記録票の"
            f" {manifest.experiment_id} と違う（D09 §10.12.3 の R4）"
        )
    search = None if outcome is None else outcome.search
    if search is not None and search.ledger_execution != binding.execution:
        raise SearchReportReadError(
            f"束縛の記録の実行番号 {binding.execution} が結末記録の search.ledger_execution"
            f" {search.ledger_execution} と違う（D09 §10.12.3 の R4）"
        )
    contents = read_ledger()
    if isinstance(contents, TrialLedgerReadFailure):
        line = "なし" if contents.line_number is None else str(contents.line_number)
        return _LedgerView(
            "R5",
            f"台帳が読めない（種類 {_code(contents.kind.value)}・行 {line}・{contents.detail}）。"
            "数え方 (a)(b) は出さない。",
            binding,
            None,
            None,
        )
    started = started_line_of(contents.lines, binding.experiment_id, binding.execution)
    if started is None:
        return _LedgerView(
            "R6",
            "台帳にこの実行の開始の行が無い。数え方 (a)(b) は出さない。",
            binding,
            contents,
            None,
        )
    if started.digest != binding.started_line_digest:
        return _LedgerView(
            "R6",
            "台帳のこの実行の開始の行が成果物の記録と違う。数え方 (a)(b) は出さない。",
            binding,
            contents,
            None,
        )
    return _LedgerView("R7", "", binding, contents, started)


# --- 本文の材料 -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Inputs:
    """組 1 つ分のレポートの材料（2026-10-21 改訂: 探索の記録は組ごと。実装 PR の仮置き 47）。"""

    variant: Variant
    manifest: ExperimentManifest
    standard: EvaluationStandard
    folds: tuple[Fold, ...]
    plan: SearchPlan
    trials: Mapping[int, TrialPlan]
    outcome: ExperimentOutcome | None
    starts: frozenset[TrialUnitKey]
    runs: Mapping[TrialUnitKey, TrialRunRecord]
    selections: Mapping[int, FoldSelection]
    #: 単位ごとの指標の行（読めなければ理由）。完了した実行は集約表、途中で止まった実行は評価の
    #: `METRICS` 表から読む。
    metrics: Mapping[TrialUnitKey, tuple[MetricRecord, ...] | str]
    holdings: Mapping[int, _Holdings | str]
    ledger: _LedgerView
    standing: str
    roots: tuple[Path, ...]
    artifacts_root: Path
    #: 経路の区間の開始記録と終端の記録（区間の番号ごと。D13 §4.7）。
    segment_starts: Mapping[int, PathSegmentStart]
    segment_ends: Mapping[int, PathSegmentEnd]
    #: 取引カレンダー（診断の年率化・日替わりの数え方に使う。無ければ `None`）。
    calendar: TradingCalendar | None
    #: 局面の成果物（研究ポリシーの版 5 以上を指す実験だけ。結末記録のダイジェストと照合済み。
    #: 表示できなければ理由。版 4 以下は `None` で、局面の小見出しを出さない。D24 §5.4）。
    regimes: RegimeReport | str | None = None
    #: 取引の診断の成果物（結末記録のダイジェストと照合済み。表示できなければ理由。D44 §6.1）。
    trade_diagnostics: TradeDiagnosticsReport | str | None = None
    #: 基準との比べの成果物（結末記録のダイジェストと照合済み。表示できなければ理由。D45 §7.1）。
    baseline_comparison: BaselineComparisonReport | str | None = None
    #: 段の比較の表（材料から作り直して同じだった物。表示できなければ理由、無ければ `None`。
    #: D45 §21）。
    stage_table: CheckedStageTable | str | None = None
    #: 事前スクリーニングの結果（標準の組だけ。無ければ `None`、表示できなければ理由。D46 §9.1）。
    screening: StoredScreening | str | None = None

    @property
    def purpose(self) -> StandardPurpose:
        return self.standard.purpose

    @property
    def whole(self) -> SearchOutcome | None:
        """結末記録の探索の項目（組ごとの結果と組の判定）。"""
        return None if self.outcome is None else self.outcome.search

    @property
    def search(self) -> VariantOutcome | None:
        """この組の結果（`VariantOutcome`）。"""
        whole = self.whole
        return None if whole is None else whole.variants.of(self.variant)

    @property
    def stopped(self) -> bool:
        """結末記録が無い＝途中で止まった実行（D07 §19.4）。"""
        return self.outcome is None

    @property
    def rejected(self) -> bool:
        return (
            self.outcome is not None and self.outcome.status is ExperimentStatus.REJECTED_BY_POLICY
        )


_VARIANT_LABELS: Final[Mapping[Variant, str]] = {
    Variant.STANDARD: "標準の組（standard）",
    Variant.CANDIDATE: "候補の組（candidate）",
}

#: 実行していない候補の組の欄と節に出す文（D68 §3.3）。
_CANDIDATE_NOT_RUN: Final = "標準の組が満たさなかったので、実行していない"

_PROFITABILITY_NAMES: Final[Mapping[ProfitabilityAxis, str]] = {
    ProfitabilityAxis.MET: "条件を満たす側",
    ProfitabilityAxis.NOT_MET: "条件に届かない側",
    ProfitabilityAxis.NOT_JUDGED: "判定できない",
}

_EVIDENCE_NAMES: Final[Mapping[EvidenceAxis, str]] = {
    EvidenceAxis.SUFFICIENT: "足りる",
    EvidenceAxis.INSUFFICIENT: "足りない",
}

#: 判定の欄の直後の定型の注記（D09 §11.5 の順1 の改訂。D13 §3.3・§5.2）。
_PROCEDURE_NOTE: Final = (
    "全体の結果は fold ごとに選び直す手続きの結果で、最後に選んだ試行を 4.8 年運用した結果ではない"
)
_MINIMUM_NOTE: Final = (
    "方針上の最低件数は「この件数より少ない結果は研究候補として扱わない」という研究の方針の条件で"
    "あり、統計的な十分性の保証ではない"
)

#: 判定の欄の定型の注記（D13 §7.3 の文言そのまま）。系譜の先行の実行が既に見た検証区間
#: （台帳の開始の行の `lineage.viewed_before`）が、この実行の検証区間と重なるときに出す。
_NOT_INDEPENDENT_NOTE: Final = (
    "この判定の検証区間は、系譜の先行の実行が既に見た区間を含む（独立した確認ではない）"
)
#: 台帳のこの実行の開始の行と照合できず、上の注記を出すかを決められないときの1行
#: （照合の R3・R5・R6。D09 §10.12.3 の4）。
_LINEAGE_UNKNOWN_NOTE: Final = (
    "台帳のこの実行の開始の行と照合できないので、この判定の検証区間を系譜の先行の実行が"
    "既に見たかを示せない（理由は「8. 試行台帳」）"
)


_HOLD_TEXT: Final = "保留（証拠不足。収益性とリスクは条件を満たす側）"
_HOLD_UNDETERMINED_TEXT: Final = "値なし（収益性は判定できない（観測不足））"


def _hold_text(search: VariantOutcome) -> str:
    """組の保留の印の表示（D13 §5.5、要決定 3。2026-10-22。実装 PR の仮置き 73）。

    「収益性は条件に届かない側」は純収益率の条件を満たさないときだけ出す。それ以外の条件を
    満たさずに保留にしないときは、その旨を出す。
    """
    if search.verdict is not SearchVerdict.INSUFFICIENT_EVIDENCE:
        return "なし（判定が証拠不足でない）"
    if search.hold is None:
        return _HOLD_UNDETERMINED_TEXT
    if search.hold:
        return _HOLD_TEXT
    if any(
        item.metric is MetricId.NET_RETURN_RATE and item.outcome is ConditionOutcome.NOT_MET
        for item in search.condition_results
    ):
        return "証拠不足（収益性は条件に届かない側）"
    return "証拠不足（保留にしない。純収益率以外の条件を満たさない側）"


def _combined_hold_text(hold: bool | None) -> str:
    """組の判定の保留の印の表示（実装 PR の仮置き 72・73）。"""
    if hold is None:
        return "値なし（収益性を判定できない組がある（観測不足））"
    if hold:
        return _HOLD_TEXT
    return "保留にしない（組ごとの保留の印を参照）"


@dataclass(frozen=True, slots=True)
class _Report:
    """レポート全体の材料（実行した組ごとの材料と、組をまたぐ値）。"""

    variants: RunVariants[_Inputs]

    @property
    def first(self) -> _Inputs:
        return self.variants.standard


def _unit(variant: Variant, fold: int, phase: TrialPhase, trial: int) -> TrialUnitKey:
    return TrialUnitKey(variant=variant, fold_index=fold, phase=phase, trial_index=trial)


def _metric(inputs: _Inputs, unit: TrialUnitKey, metric: MetricId) -> MetricValue | str:
    """単位の指標の値。行が無ければ理由を返す（空欄にしない）。"""
    rows = inputs.metrics.get(unit)
    if rows is None:
        record = inputs.runs.get(unit)
        if record is None:
            return "値なし（試行記録が無い）"
        return f"値なし（評価の状態 {record.evaluation_status.value} で指標の行が無い）"
    if isinstance(rows, str):
        return f"読めない（{rows}）"
    for item in rows:
        if item.metric_id is metric:
            return item.value
    record = inputs.runs.get(unit)
    status = "不明" if record is None else record.evaluation_status.value
    return f"値なし（評価の状態 {status} で指標の行が無い）"


def _metric_text(inputs: _Inputs, unit: TrialUnitKey, metric: MetricId) -> str:
    value = _metric(inputs, unit, metric)
    return value if isinstance(value, str) else _value_text(value)


def _units_of(inputs: _Inputs) -> tuple[TrialUnitKey, ...]:
    """数える単位（D09 §10.4: 選定区間は全試行、検証区間は選んだ試行の分だけ）。"""
    units: list[TrialUnitKey] = []
    for fold in inputs.folds:
        units.extend(
            _unit(inputs.variant, fold.fold_index, TrialPhase.TRAIN, index)
            for index in inputs.trials
        )
        selection = inputs.selections.get(fold.fold_index)
        if selection is not None and selection.selected_trial_index is not None:
            units.append(
                _unit(
                    inputs.variant,
                    fold.fold_index,
                    TrialPhase.VALIDATION,
                    selection.selected_trial_index,
                )
            )
    return tuple(units)


def _derived_statuses(inputs: _Inputs) -> tuple[tuple[TrialUnitKey, TrialStatus], ...]:
    units = _units_of(inputs)
    extra = (set(inputs.starts) | set(inputs.runs)) - set(units)
    if extra:
        raise SearchReportReadError(
            f"単位として数えない記録がある: {sorted(unit_name(unit) for unit in extra)}"
            "（D09 §10.4。選定記録の無い fold の検証区間の記録など）"
        )
    return tuple(
        (
            unit,
            derive_trial_status(
                compile_rejected=not inputs.trials[unit.trial_index].compiled,
                started=unit in inputs.starts,
                recorded=unit in inputs.runs,
            ),
        )
        for unit in units
    )


def _valid(record: TrialRunRecord | None) -> bool:
    """検証結果のある単位か（D09 §7.3 の用語）。"""
    return (
        record is not None
        and record.run_status is RunStatus.COMPLETED
        and record.evaluation_status is EvaluationStatus.COMPLETED
        and record.post_run_checks_passed
    )


def _invalid_cause(record: TrialRunRecord | None) -> str:
    if record is None:
        return "検証区間の試行記録が無い"
    if record.run_status is not RunStatus.COMPLETED:
        if record.run_status is RunStatus.FAILED_CAPABILITY:
            return (
                f"run が正常完走していない（{_code(record.run_status.value)}。"
                "実行前の能力検査で止まった）"
            )
        return f"run が正常完走していない（{_code(record.run_status.value)}）"
    if record.evaluation_status is not EvaluationStatus.COMPLETED:
        return f"評価の状態が COMPLETED でない（{_code(record.evaluation_status.value)}）"
    if not record.post_run_checks_passed:
        return "事後検査（P4・P5）が合格でない"
    return ""


def _status_counts(selection: FoldSelection) -> str:
    counts = Counter(entry[2] for entry in selection.inputs)
    return "、".join(
        f"{status.value} {counts[status]} 件" for status in CandidateStatus if counts[status]
    )


def _selected_unit(inputs: _Inputs, fold: int) -> TrialUnitKey | None:
    selection = inputs.selections.get(fold)
    if selection is None or selection.selected_trial_index is None:
        return None
    return _unit(inputs.variant, fold, TrialPhase.VALIDATION, selection.selected_trial_index)


def _fold_verdicts(inputs: _Inputs) -> Mapping[int, FoldVerdict]:
    search = inputs.search
    return {} if search is None else dict(search.fold_verdicts)


def _few_trades_breach(inputs: _Inputs) -> frozenset[int]:
    search = inputs.search
    if search is None:
        return frozenset()
    return frozenset(
        item.fold_index
        for item in search.shortfalls
        if item.kind is SufficiencyShortfallKind.FLOOR_NOT_MET_TRADES_BELOW
        and item.fold_index is not None
    )


def _floors_of(inputs: _Inputs, fold: int) -> tuple[ConditionResult, ...]:
    search = inputs.search
    if search is None:
        return ()
    return tuple(
        item
        for item in search.condition_results
        if item.scope is ConditionScope.FOLD_FLOOR and item.fold_index == fold
    )


# --- 順1 判定 ------------------------------------------------------------------------


def _final_validation_line(inputs: _Inputs) -> str:
    """最終検証に進める条件（D09 §9.3 の原則2）を満たすかの1行。"""
    tail = "（レポートを作った時点の登録簿での表示であり、最終検証の申請の判断ではない）"
    label = "最終検証に進める条件（実験の状態 COMPLETED・判定 MEETS_STANDARD・現行の版。D09 §9.3）"
    outcome = inputs.outcome
    if outcome is None:
        return f"{label}: 満たさない（結末記録が無い＝途中で止まった）{tail}"
    search = outcome.search
    reasons: list[str] = []
    if outcome.status is not ExperimentStatus.COMPLETED:
        reasons.append(f"実験の状態が {outcome.status.value}")
    if search is None or search.verdict is not SearchVerdict.MEETS_STANDARD:
        reasons.append("判定が無い" if search is None else f"判定が {search.verdict.value}")
    if inputs.standing != "現行":
        reasons.append(f"研究ポリシーの版が{inputs.standing}")
    if not reasons:
        return f"{label}: 満たす{tail}"
    return f"{label}: 満たさない（{'・'.join(reasons)}）{tail}"


def _lineage_note(ledger: _LedgerView) -> str | None:
    """判定の欄の「独立した確認ではない」の注記（D13 §7.3）。出さないなら `None`。

    台帳のこの実行の開始の行の系譜の `viewed_before` が、同じ行の検証区間のどれかと重なれば
    注記を出す（機械的な判定。保存済みの台帳の行を読むだけで、成果物も結末記録も変えない）。
    事前検査で止めた実行（R1。台帳に書いていない）は出さない。開始の行と照合できない
    （R3・R5・R6）ときは、注記の有無を決められない旨を出す。
    """
    if ledger.case == "R1":
        return None
    started = ledger.started
    if started is None:
        return _LINEAGE_UNKNOWN_NOTE
    entry = started.entry
    lineage = entry.lineage
    if lineage is None:
        return None
    seen = any(
        ours.overlaps(theirs)
        for ours in entry.validation_intervals
        for theirs in lineage.viewed_before
    )
    return _NOT_INDEPENDENT_NOTE if seen else None


def _combined_lines(report: _Report) -> list[str]:
    """順1 の先頭: 組の判定と組をまたぐ表示（D09 §11.5 の順1 の改訂。改訂 PR の仮置き 41）。"""
    inputs = report.first
    manifest = inputs.manifest
    policy = manifest.research_policy_ref
    outcome = inputs.outcome
    post_run_failed = (
        outcome is not None and outcome.status is ExperimentStatus.FAILED_POST_RUN_CHECK
    )
    # 1行目は用途。ただし拒否・不合格の実験は1行目にその旨、2行目に用途（D09 §11.5 の順1・
    # §10.6 の「先頭に出す」。2026-10-05 の人間の決定。§17.7.5 の3）。
    lines: list[str] = []
    if inputs.rejected and outcome is not None:
        lines.extend(["**探索は行っていない（事前検査で止めた）**", ""])
    elif post_run_failed:
        lines.extend(["**記録の検査（事後検査）に合格でない単位がある**", ""])
    lines.extend([_PURPOSE_LINES[inputs.purpose], ""])
    if inputs.rejected and outcome is not None:
        lines.append("合格でない事前検査:")
        lines.append("")
        lines.extend(
            _table(
                ["検査", "期待値", "観測値"],
                [
                    [item.check.value, item.expected, item.observed]
                    for item in manifest.pre_run_checks
                    if item.outcome is not CheckOutcome.PASSED
                ],
            )
        )
        lines.append("")
    if post_run_failed:
        lines.append("合格でない記録の検査（単位・経路の区間ごと）:")
        lines.append("")
        rows: list[list[object]] = []
        for _, item in report.variants.items():
            for unit, record in sorted(item.runs.items(), key=lambda pair: pair[0].order):
                for check in record.outcome_checks:
                    if check.outcome is not CheckOutcome.PASSED:
                        rows.append(
                            [
                                f"{unit.variant.value} {unit_name(unit)}",
                                check.check.value,
                                check.outcome.value,
                                check.expected,
                                check.observed,
                            ]
                        )
            for index, end in sorted(item.segment_ends.items()):
                for check in end.outcome_checks:
                    if check.outcome is not CheckOutcome.PASSED:
                        rows.append(
                            [
                                f"{item.variant.value} 経路の区間 {index}",
                                check.check.value,
                                check.outcome.value,
                                check.expected,
                                check.observed,
                            ]
                        )
        lines.extend(_table(["単位・区間", "検査", "結果", "期待値", "観測値"], rows))
        lines.append("")
    whole = inputs.whole
    if inputs.stopped:
        lines.append(f"- 組の判定: {_STOPPED}")
    elif whole is None:
        lines.append("- 組の判定: なし（探索を行っていないので判定は無い。「満たさない」ではない）")
    else:
        combined = whole.combined
        if whole.variants.candidate is None:
            tail = "（標準の組だけで決めた）"
            hold = "値なし（候補の組を実行していない。標準の組の保留の印を参照）"
        else:
            tail = "（組の間で割れた）" if combined.split else ""
            hold = _combined_hold_text(combined.hold)
        lines.append(f"- 組の判定: {_verdict_text(combined.verdict, whole.purpose)}{tail}")
        if combined.verdict is SearchVerdict.INSUFFICIENT_EVIDENCE:
            lines.append(f"- 組の保留の印: {hold}")
        for variant in VARIANTS:
            outcome_of = whole.variants.of(variant)
            text = (
                _CANDIDATE_NOT_RUN
                if outcome_of is None
                else _verdict_text(outcome_of.verdict, outcome_of.purpose)
            )
            lines.append(f"- {_VARIANT_LABELS[variant]}の判定: {text}")
    lines.append(
        f"- 研究ポリシー: {_code(policy.policy_id)} 版 {policy.version}（{inputs.standing}）"
    )
    lines.append(f"- {_FIXED_NOTES[inputs.purpose]}。")
    lineage_note = _lineage_note(inputs.ledger)
    if lineage_note is not None:
        lines.append(f"- {lineage_note}。")
    lines.append(f"- {_PROCEDURE_NOTE}。")
    lines.append(f"- {_MINIMUM_NOTE}。")
    lines.append(f"- {_final_validation_line(inputs)}")
    return lines


def _verdict_lines(inputs: _Inputs) -> list[str]:
    """順1 の組ごとの判定・2 軸・保留の印・件数不足のままの違反（D09 §11.5 の順1 の改訂）。"""
    search = inputs.search
    if inputs.rejected:
        return [_NOT_SEARCHED]
    if inputs.stopped or search is None:
        return [f"- 判定: {_STOPPED}"]
    lines = [
        f"- 判定: {_verdict_text(search.verdict, search.purpose)}",
        f"- 収益性・リスクの軸: {_PROFITABILITY_NAMES[search.profitability]}"
        f"（{_code(search.profitability.value)}）",
        f"- 証拠の軸: {_EVIDENCE_NAMES[search.evidence]}（{_code(search.evidence.value)}）",
        f"- 保留の印: {_hold_text(search)}",
    ]
    breached = sorted(_few_trades_breach(inputs))
    if breached:
        lines.append("")
        lines.append("**最低条件を割った fold がある（取引が少ないため判定は証拠不足）**:")
        lines.append("")
        rows = []
        for item in search.shortfalls:
            if item.kind is not SufficiencyShortfallKind.FLOOR_NOT_MET_TRADES_BELOW:
                continue
            for result in _floors_of(inputs, item.fold_index or 0):
                if result.outcome is not ConditionOutcome.NOT_MET:
                    continue
                observed = (
                    "" if result.observed is None else _decimal_text(result.metric, result.observed)
                )
                rows.append(
                    [
                        item.fold_index,
                        result.metric.value,
                        observed,
                        f"{result.comparator.value}"
                        f" {_decimal_text(result.metric, result.threshold)}",
                        item.observed,
                        item.required,
                    ]
                )
        lines.extend(
            _table(["fold", "指標", "観測値", "閾値", "検証区間の取引件数", "取引件数の要件"], rows)
        )
    total_breaches = [
        item
        for item in search.shortfalls
        if item.kind is SufficiencyShortfallKind.FLOOR_BREACHED_TOTAL_TRADES_BELOW
    ]
    if total_breaches:
        lines.append("")
        lines.append(
            "**検証の合計の取引件数が最低件数に届かないまま、損失の床（ドローダウン・区間末の評価を"
            "含む純損失・近傍の床）を割った（判定は証拠不足。D13-14 (a)、D24 §3.6）**:"
            if _is_v5(inputs)
            else "**検証の合計の取引件数が最低件数に届かないまま、ドローダウンの条件を割った"
            "（判定は証拠不足。D13-14 (a)）**:"
        )
        lines.append("")
        rows = []
        for item in total_breaches:
            scope = (
                ConditionScope.PATH_FLOOR
                if item.fold_index is None
                else (ConditionScope.FOLD_FLOOR)
            )
            found = [
                result
                for result in search.condition_results
                if result.scope is scope
                and result.fold_index == item.fold_index
                and result.metric is item.metric
                and result.outcome is ConditionOutcome.NOT_MET
                and (
                    not _is_v5(inputs)
                    or result.fold_index is None
                    or inputs.selections[result.fold_index].selected_trial_index == item.trial_index
                )
            ]
            found.extend(
                result
                for result in search.condition_results
                if isinstance(result, NeighborConditionResult)
                and result.fold_index == item.fold_index
                and result.neighbor_trial_index == item.trial_index
                and result.metric is item.metric
                and result.outcome is ConditionOutcome.NOT_MET
            )
            for result in found:
                rows.append(
                    [
                        "経路"
                        if item.fold_index is None
                        else (
                            f"fold {item.fold_index}（近傍の試行 {item.trial_index}）"
                            if isinstance(result, NeighborConditionResult)
                            else f"fold {item.fold_index}"
                        ),
                        result.metric.value,
                        ""
                        if result.observed is None
                        else _decimal_text(result.metric, result.observed),
                        f"{result.comparator.value}"
                        f" {_decimal_text(result.metric, result.threshold)}",
                        item.observed,
                        item.required,
                    ]
                )
        lines.extend(
            _table(["範囲", "指標", "観測値", "閾値", "検証の合計の取引件数", "最低件数"], rows)
        )
    return lines


# --- 順2 判定の理由 -------------------------------------------------------------------


def _capability_lines(inputs: _Inputs, record: TrialRunRecord) -> list[str]:
    """能力検査で止まった run の、run 区間と重なった欠落の区間（D09 §7.11 の表示）。"""
    read = FileSystemResultRepository(root=inputs.artifacts_root).read_manifest(record.run_id)
    label = f"単位 {unit_name(record.unit)}（run {_code(record.run_id.hex)}）"
    if isinstance(read, ManifestReadFailure):
        return [f"- {label}: run manifest を読めない（{_scrub(read.detail, inputs.roots)}）"]
    interval = read.config.run_interval
    # その run を止めた能力検査の対象系列（執行系列と解像度階層の各段。D06 §10.5 の手順2）に
    # 限り、その中では run 区間と重なる欠落を全件出す。無関係な系列の欠落は停止の原因として
    # 出さない（2026-10-05 の人間の決定。D09 §11.5 の順2・§17.7.5 の6）。
    checked = {read.config.execution_series, *read.resolution_hierarchy.levels}
    gaps = [
        result
        for result in read.capability_report.integrity.results
        if result.kind is CheckKind.MISSING_EXPECTED_BAR
        and result.series in checked
        and result.interval.overlaps(interval)
    ]
    lines = [
        f"- {label}: 実行前の能力検査で止まった。能力検査の対象系列"
        f"（{'、'.join(sorted(str(series) for series in checked))}）の、run 区間 {interval} と"
        f"重なった欠落の区間 {len(gaps)} 件:"
    ]
    lines.extend(f"  - {result.series}: {result.interval}" for result in gaps)
    return lines


def _reason_lines(inputs: _Inputs) -> list[str]:
    if inputs.rejected:
        return [_NOT_SEARCHED]
    search = inputs.search
    if search is None:
        return [_STOPPED + "。"]
    lines = ["### 満たさなかった条件", ""]
    few = _few_trades_breach(inputs)
    failed = [
        [
            item.scope.value,
            _scope_label(item),
            item.metric.value,
            "" if item.observed is None else _decimal_text(item.metric, item.observed),
            f"{item.comparator.value} {_decimal_text(item.metric, item.threshold)}",
            "取引が少ないため証拠不足として扱った" if item.fold_index in few else "なし",
        ]
        for item in search.condition_results
        if item.outcome is ConditionOutcome.NOT_MET
    ]
    if failed:
        lines.extend(_table(["範囲", "fold", "指標", "値", "閾値", "注記"], failed))
    else:
        lines.append("なし。")
    if _is_v5(inputs):
        lines.extend(_v5_reason_lines(search))
    lines.extend(["", "### 証拠不足の理由", ""])
    if search.shortfalls:
        lines.extend(
            _table(
                ["種類", "fold", "試行", "指標", "値なしの理由", "要件", "観測値"],
                [
                    [
                        item.kind.value,
                        "全体" if item.fold_index is None else item.fold_index,
                        "なし" if item.trial_index is None else item.trial_index,
                        "なし" if item.metric is None else item.metric.value,
                        "なし" if item.reason is None else item.reason.value,
                        "なし" if item.required is None else item.required,
                        "なし" if item.observed is None else item.observed,
                    ]
                    for item in search.shortfalls
                ],
            )
        )
    else:
        lines.append("なし。")
    lines.extend(["", "### 判定できない fold とその原因", ""])
    verdicts = _fold_verdicts(inputs)
    incomplete = [
        fold for fold in inputs.folds if verdicts.get(fold.fold_index) is FoldVerdict.INCOMPLETE
    ]
    if not incomplete:
        lines.append("なし。")
    for fold in incomplete:
        index = fold.fold_index
        selection = inputs.selections[index]
        if selection.selected_trial_index is None:
            statuses = {entry[2] for entry in selection.inputs}
            if statuses & {
                CandidateStatus.EXCLUDED_NOT_COMPLETED,
                CandidateStatus.EXCLUDED_POST_RUN_CHECK,
            }:
                cause = "候補なし: run・評価・事後検査の失敗で結果が欠けた試行がある"
            else:
                cause = "候補なしで全試行が失敗（コンパイル拒否）"
            lines.append(f"- fold {index}: {cause}（{_status_counts(selection)}）")
            for entry in selection.inputs:
                if entry[2] is not CandidateStatus.EXCLUDED_NOT_COMPLETED:
                    continue
                record = inputs.runs.get(_unit(inputs.variant, index, TrialPhase.TRAIN, entry[0]))
                if record is not None and record.run_status is RunStatus.FAILED_CAPABILITY:
                    lines.extend("  " + line for line in _capability_lines(inputs, record))
            continue
        unit = _unit(inputs.variant, index, TrialPhase.VALIDATION, selection.selected_trial_index)
        record = inputs.runs.get(unit)
        cause = _invalid_cause(record)
        failed_neighbors = sorted(
            {
                item.neighbor_trial_index
                for item in search.condition_results
                if isinstance(item, NeighborConditionResult)
                and item.fold_index == index
                and item.outcome is ConditionOutcome.NOT_JUDGED
                and item.neighbor_trial_index is not None
            }
        )
        if not cause and failed_neighbors:
            cause = (
                f"近傍の試行 {'、'.join(str(item) for item in failed_neighbors)} の選定区間の"
                "run・評価・事後検査の結果が欠けた（近傍の床を判定できない。D24 §3.5）"
            )
        if not cause:
            missing = [
                metric.value
                for metric in _judged_metrics(inputs.standard)
                if isinstance(value := _metric(inputs, unit, metric), Unavailable)
                and value.reason is MetricUnavailableReason.INPUT_NOT_AVAILABLE
            ]
            cause = f"判定に使う指標が入力の無いことによる値なし（{'、'.join(missing)}）"
        lines.append(f"- fold {index}: {cause}")
        if record is not None and record.run_status is RunStatus.FAILED_CAPABILITY:
            lines.extend("  " + line for line in _capability_lines(inputs, record))
    if inputs.standard.validation.aggregate and not any(
        item.scope is ConditionScope.AGGREGATE for item in search.condition_results
    ):
        lines.extend(
            [
                "",
                "集約条件は判定していない（理由: 実験の判定が手順1〜3 で決まったため。D09 §7.3）。",
            ]
        )
    return lines


def _v5_reason_lines(search: VariantOutcome) -> list[str]:
    """版 5 以上の「当てない」と「判定できない」の条件（D24 §3.6・§9.2。仮置き 17）。"""
    lines = ["", "### 当てなかった条件（D24 §3.4・§3.5。「満たす」とは書かない）", ""]
    skipped = [
        [
            item.scope.value,
            _scope_label(item),
            item.metric.value,
            "経路の純利益が当てる閾に届かない"
            if isinstance(item, LossConcentrationResult)
            else "判定に使える近傍が無い",
        ]
        for item in search.condition_results
        if item.outcome is ConditionOutcome.NOT_APPLICABLE
    ]
    if skipped:
        lines.extend(_table(["範囲", "fold", "指標", "理由"], skipped))
    else:
        lines.append("なし。")
    lines.extend(["", "### 判定できなかった条件（D24 §3.6 の手順 2）", ""])
    unjudged = [
        [
            item.scope.value,
            _scope_label(item),
            item.metric.value,
            "なし" if item.unavailable_reason is None else item.unavailable_reason.value,
        ]
        for item in search.condition_results
        if item.outcome is ConditionOutcome.NOT_JUDGED
    ]
    if unjudged:
        lines.extend(_table(["範囲", "fold", "指標", "値なしの理由"], unjudged))
    else:
        lines.append("なし。")
    return lines


def _judged_metrics(standard: EvaluationStandard) -> tuple[MetricId, ...]:
    rule = standard.validation
    return tuple(
        dict.fromkeys(
            (*(item.metric for item in rule.fold_floors), *(item.metric for item in rule.aggregate))
        )
    )


# --- 順3 fold ごとの成績 -------------------------------------------------------------


def _exposure_text(inputs: _Inputs, unit: TrialUnitKey, fold: int) -> str:
    text = _metric_text(inputs, unit, MetricId.EXPOSURE_RATE)
    holdings = inputs.holdings.get(fold)
    if isinstance(holdings, _Holdings) and holdings.open_positions:
        text += (
            f"（区間の終わりに未決済の建玉 {holdings.open_positions} 件が残っている。"
            "この値に入らない）"
        )
    elif isinstance(holdings, str):
        text += f"（未決済の建玉の有無は読めない: {holdings}）"
    return text


def _idle_text(inputs: _Inputs, fold: Fold) -> str:
    holdings = inputs.holdings.get(fold.fold_index)
    if holdings is None:
        return "値なし（検証区間の試行記録が無い）"
    if isinstance(holdings, str):
        return f"読めない（{holdings}）"
    return _days(longest_idle_period(fold.validation, holdings.spans))


def _fold_rows(inputs: _Inputs) -> list[list[str]]:
    verdicts = _fold_verdicts(inputs)
    few = _few_trades_breach(inputs)
    floors = inputs.standard.validation.fold_floors
    rows: list[list[str]] = []
    for fold in inputs.folds:
        index = fold.fold_index
        selection = inputs.selections[index]
        verdict = verdicts.get(index)
        verdict_text = "なし" if verdict is None else _fold_verdict_text(verdict, index in few)
        # 端数の fold には印を付ける（D13 §2.3 の手順 5。判定の規則は fold の種類で変えない）。
        label = f"{index}（端数）" if fold.partial else str(index)
        head = [label, str(fold.train), str(fold.validation)]
        if selection.selected_trial_index is None:
            rows.append(
                [
                    *head,
                    f"候補なし（{_status_counts(selection)}）",
                    verdict_text,
                    *(["候補なし"] * (7 + len(floors))),
                ]
            )
            continue
        trial = selection.selected_trial_index
        unit = _unit(inputs.variant, index, TrialPhase.VALIDATION, trial)
        results = {(item.metric, item.comparator): item for item in _floors_of(inputs, index)}
        floor_cells = []
        for condition in floors:
            result = results.get((condition.metric, condition.comparator))
            floor_cells.append(
                "判定していない（fold は判定できない）" if result is None else _result_text(result)
            )
        rows.append(
            [
                *head,
                f"試行 {trial}（{_assignment_text(inputs.trials[trial].assignment)}）",
                verdict_text,
                _metric_text(inputs, unit, MetricId.TRADE_COUNT),
                _days(fold.validation.duration),
                _idle_text(inputs, fold),
                _exposure_text(inputs, unit, index),
                _metric_text(inputs, unit, MetricId.NET_PROFIT),
                f"{_metric_text(inputs, unit, MetricId.MAX_DRAWDOWN_MTM)} / "
                f"{_metric_text(inputs, unit, MetricId.MAX_DRAWDOWN_MTM_RATE)}",
                f"{_metric_text(inputs, unit, MetricId.COST_CHARGED_TOTAL)}（参考: "
                f"{_metric_text(inputs, unit, MetricId.COST_PRICE_EMBEDDED_TOTAL)}）",
                *floor_cells,
            ]
        )
    return rows


def _fold_lines(inputs: _Inputs) -> list[str]:
    if inputs.rejected:
        return [_NOT_SEARCHED]
    if inputs.stopped:
        return _stopped_fold_lines(inputs)
    floors = inputs.standard.validation.fold_floors
    header = [
        "fold",
        "選定区間",
        "検証区間",
        "選んだ試行（割当）",
        "fold の判定",
        "検証区間の取引件数",
        "観測期間",
        "取引しなかった期間（最長）",
        "完了取引の保有割合（EXPOSURE_RATE）",
        "損益（NET_PROFIT）",
        "最大ドローダウン（MAX_DRAWDOWN_MTM / MAX_DRAWDOWN_MTM_RATE）",
        "費用（COST_CHARGED_TOTAL。参考: COST_PRICE_EMBEDDED_TOTAL）",
        *(f"最低条件 {_condition_label(condition)}" for condition in floors),
    ]
    lines = _table(header, _fold_rows(inputs))
    if _is_v5(inputs):
        lines.extend(["", "### 近傍の床（選定区間。判定に使う。D24 §3.5）", ""])
        lines.extend(_neighbor_floor_lines(inputs))
    lines.extend(
        [
            "",
            "取引しなかった期間は、検証区間の中の保有区間（完了取引の入場から決済まで、未決済の建玉は"
            "建てた時刻から区間の終わりまで）の和集合の補集合のうち最長の長さで、表示のための導出値で"
            "ある（指標ではなく、判定に使わない。D09 §11.5）。完了取引の保有割合は完了取引だけの値"
            "であり、1 から引いた値を「建玉を持っていなかった割合」として読まない。",
        ]
    )
    return lines


def _neighbor_floor_lines(inputs: _Inputs) -> list[str]:
    """近傍の床の結果（fold・近傍の試行・条件ごと）とコンパイル拒否で外した近傍（D24 §3.5）。"""
    search = inputs.search
    if search is None:
        return [_STOPPED + "。"]
    neighbors = grid_neighbors(inputs.plan)
    rows: list[list[object]] = []
    for fold in inputs.folds:
        selection = inputs.selections.get(fold.fold_index)
        if selection is None or selection.selected_trial_index is None:
            continue
        status_of = {entry[0]: entry[2] for entry in selection.inputs}
        for trial in neighbors[selection.selected_trial_index]:
            if status_of.get(trial) is CandidateStatus.EXCLUDED_TRIAL_FAILED:
                rows.append(
                    [fold.fold_index, trial, "なし", "判定から外した（コンパイル拒否）", "なし"]
                )
        for item in search.condition_results:
            if isinstance(item, NeighborConditionResult) and item.fold_index == fold.fold_index:
                rows.append(
                    [
                        fold.fold_index,
                        "近傍なし"
                        if item.neighbor_trial_index is None
                        else item.neighbor_trial_index,
                        item.metric.value,
                        _result_text(item),
                        f"{item.comparator.value} {_decimal_text(item.metric, item.threshold)}",
                    ]
                )
    if not rows:
        return [
            "近傍の床の結果は無い（検証結果のある fold が無い、または fold の判定の前に止まった）。"
        ]
    return _table(["fold", "近傍の試行", "指標", "値 → 結果", "閾値"], rows)


def _fold_state(inputs: _Inputs, fold: int) -> str:
    """途中で止まった実行の fold の状態（D09 §6.6 の導出）。"""
    selection = inputs.selections.get(fold)
    if selection is not None:
        if selection.selected_trial_index is None:
            return "候補なし"
        unit = _unit(inputs.variant, fold, TrialPhase.VALIDATION, selection.selected_trial_index)
        return "検証済み" if unit in inputs.runs else "中断"
    touched = any(unit.fold_index == fold for unit in (*inputs.starts, *inputs.runs))
    return "中断" if touched else "未着手"


def _interim_cells(inputs: _Inputs, fold: int) -> tuple[str, str]:
    """検証済みの fold の最低条件の結果と検証区間の取引件数（D09 §10.4。Q36 決定）。"""
    unit = _selected_unit(inputs, fold)
    if unit is None:  # pragma: no cover - 検証済みの fold は選んだ試行を持つ
        return ("対象外", "対象外")
    record = inputs.runs[unit]
    trades = _metric_text(inputs, unit, MetricId.TRADE_COUNT)
    rows = inputs.metrics.get(unit)
    if record.evaluation_status is not EvaluationStatus.COMPLETED:
        return (
            f"比べられない（評価の状態 {_code(record.evaluation_status.value)} で指標が無い）",
            trades,
        )
    if not isinstance(rows, tuple):
        return (f"読めない（{rows}）", trades)
    try:
        evaluation = ValidationUnitEvaluation(
            fold_index=fold,
            trial_index=unit.trial_index,
            status=TrialStatus.COMPLETED,
            run_status=record.run_status,
            run_evaluation_id=record.run_evaluation_id,
            evaluation_status=record.evaluation_status,
            post_run_checks_passed=record.post_run_checks_passed,
            metrics=rows,
        )
        results = interim_floor_results(fold, inputs.standard.validation, evaluation)
    except KernelValueError as exc:
        return (f"読めない（{exc}）", trades)
    parts = []
    for condition, result in results:
        if isinstance(result, ConditionResult):
            parts.append(f"{_condition_label(condition)}: {_result_text(result)}")
        else:
            parts.append(f"{_condition_label(condition)}: 値なし（{result.value}）")
    return ("；".join(parts), trades)


def _stopped_fold_lines(inputs: _Inputs) -> list[str]:
    lines = [
        "結末記録が無い＝途中で止まった実行である（D07 §19.4）。記録票・開始記録・試行記録・選定"
        "記録から各 fold と各単位の状態を導いて表示する（D09 §10.4・§6.6）。"
        "fold の判定は出さない。",
        "",
        "### 各 fold の状態",
        "",
    ]
    rows = []
    for fold in inputs.folds:
        index = fold.fold_index
        state = _fold_state(inputs, index)
        selection = inputs.selections.get(index)
        chosen = "対象外"
        if selection is not None:
            if selection.selected_trial_index is None:
                chosen = f"候補なし（{_status_counts(selection)}）"
            else:
                trial = selection.selected_trial_index
                chosen = f"試行 {trial}（{_assignment_text(inputs.trials[trial].assignment)}）"
        if state == "検証済み":
            floors, trades = _interim_cells(inputs, index)
            note = "証拠の要件は未確定（頻度区分が決まっていない）"
        else:
            floors, trades, note = "対象外", "対象外", "なし"
        rows.append([index, fold.train, fold.validation, state, chosen, floors, trades, note])
    lines.extend(
        _table(
            [
                "fold",
                "選定区間",
                "検証区間",
                "状態",
                "選んだ試行（割当）",
                "最低条件の結果",
                "検証区間の取引件数（TRADE_COUNT の写し）",
                "注記",
            ],
            rows,
        )
    )
    lines.extend(["", "### 各単位の状態", ""])
    unit_rows = []
    for unit, status in _derived_statuses(inputs):
        record = inputs.runs.get(unit)
        if status is TrialStatus.ABORTED:
            evaluation = _code(EvaluationStatus.ABORTED.value)
        elif record is not None:
            evaluation = _code(record.evaluation_status.value)
        else:
            evaluation = "なし"
        unit_rows.append(
            [
                unit_name(unit),
                _assignment_text(inputs.trials[unit.trial_index].assignment),
                _status_text(status),
                evaluation,
            ]
        )
    lines.extend(_table(["単位", "割当", "状態", "評価の状態"], unit_rows))
    return lines


# --- 順4〜6 ---------------------------------------------------------------------------


def _availability_lines(inputs: _Inputs) -> list[str]:
    if inputs.rejected:
        return [_NOT_SEARCHED]
    metrics = tuple(dict.fromkeys((*_judged_metrics(inputs.standard), *_TABLE_METRICS)))
    lines: list[str] = []
    rows = []
    for fold in inputs.folds:
        index = fold.fold_index
        if inputs.stopped:
            # 途中で止まった実行は fold の状態（D09 §6.6）で分ける。選定記録の無い fold（未着手・
            # 中断）を候補なしの終端と取り違えない。
            state = _fold_state(inputs, index)
            if state == "候補なし":
                lines.append(f"- fold {index}: 候補なし（検証区間の単位が無い）")
                continue
            if state != "検証済み":
                lines.append(f"- fold {index}: 検証区間の単位が終わっていない（{_STOPPED}）")
                continue
        unit = _selected_unit(inputs, index)
        if unit is None:
            lines.append(f"- fold {index}: 候補なし（検証区間の単位が無い）")
            continue
        for metric in metrics:
            value = _metric(inputs, unit, metric)
            if isinstance(value, str):
                rows.append([index, metric.value, value])
            elif isinstance(value, Unavailable):
                rows.append([index, metric.value, value.reason.value])
    if rows:
        lines.extend(["", *_table(["fold", "指標", "値なしの理由"], rows)])
    else:
        lines.append("値なしの指標は無い（判定に使う指標と順3 の表の指標）。")
    return lines


def _aggregate_lines(inputs: _Inputs) -> list[str]:
    if inputs.rejected:
        return [_NOT_SEARCHED]
    search = inputs.search
    if search is None:
        return [_STOPPED + "。"]
    lines: list[str] = ["#### fold 全体の水準（fold の集約条件）", ""]
    conditions = inputs.standard.validation.aggregate
    if not conditions:
        lines.append("なし（版 3。評価基準の fold の集約条件 aggregate が空。D13 §6.1）。")
    else:
        results = [
            item for item in search.condition_results if item.scope is ConditionScope.AGGREGATE
        ]
        rows = []
        for index, condition in enumerate(conditions):
            threshold = (
                f"{condition.comparator.value}"
                f" {_decimal_text(condition.metric, condition.threshold)}"
            )
            if index < len(results):
                result = results[index]
                observed = (
                    "" if result.observed is None else _decimal_text(result.metric, result.observed)
                )
                rows.append(
                    [
                        condition.metric.value,
                        condition.statistic.value,
                        observed,
                        threshold,
                        result.outcome.value,
                    ]
                )
            else:
                rows.append(
                    [
                        condition.metric.value,
                        condition.statistic.value,
                        "判定していない",
                        threshold,
                        "判定していない（実験の判定が手順1〜3 で決まったため）",
                    ]
                )
        lines.extend(_table(["指標", "統計", "値", "閾値", "結果"], rows))
    lines.extend(["", "#### 連続口座の検証経路の条件（D13 §4.4・§6.1）", ""])
    path = search.path
    lines.append(f"- 経路の終わり方: {_PATH_END_NAMES[path.end]}（{_code(path.end.value)}）")
    if path.end_segment is not None:
        lines.append(f"- 終えた区間: {path.end_segment}（理由: {path.end_reason}）")
    path_results = [
        item
        for item in search.condition_results
        if item.scope in (ConditionScope.PATH_FLOOR, ConditionScope.PATH_AGGREGATE)
    ]
    if path.end is PathEnd.INCOMPLETE:
        lines.append("- 経路の条件は判定していない（経路が判定できないで終わった。D09 §7.3）。")
        return lines
    rows = [
        [
            "最低条件" if item.scope is ConditionScope.PATH_FLOOR else "全体の水準",
            item.metric.value,
            _result_text(item),
            f"{item.comparator.value} {_decimal_text(item.metric, item.threshold)}",
        ]
        for item in path_results
    ]
    lines.append("")
    if rows:
        lines.extend(_table(["区分", "指標", "値 → 結果", "閾値"], rows))
    else:
        lines.append("経路の条件は無い（評価基準の validation.path が空）。")
    if _is_v5(inputs):
        lines.extend(_v5_overall_lines(search))
    return lines


def _v5_overall_lines(search: VariantOutcome) -> list[str]:
    """版 5 以上の経路の全体の水準の材料（PROFIT_FACTOR・損失の集中・割り引いた確率。D24 §3.3・
    §3.4・§4。値は結末記録の写しで、計算し直さない）。"""
    lines: list[str] = ["", "#### 経路の取引の集合と PROFIT_FACTOR（D24 §3.3。乗算の形）", ""]
    path = search.path
    totals = path.trades if isinstance(path, PathSummaryV5) else None
    if totals is None:
        lines.append("経路の取引の集合の要約が無い。")
    else:
        lines.extend(
            _table(
                [
                    "勝ちの合計 W",
                    "負けの合計の絶対値 L",
                    "完了取引",
                    "区間の終わりの仮決済",
                    "勝ち",
                    "負け",
                ],
                [
                    [
                        _money_text(totals.wins.amount),
                        _money_text(totals.losses.amount),
                        totals.closed_count,
                        totals.settlement_count,
                        totals.win_count,
                        totals.loss_count,
                    ]
                ],
            )
        )
        lines.append("")
        lines.append(
            "- 判定は「W ≥ 閾値 × L」で比べる（負けの取引が無い経路は満たす。決定 166）。経路の"
            "条件の表の値 W ÷ L は表示で、比べ方には使わない。"
        )
    lines.extend(["", "#### 損失の集中（D24 §3.4）", ""])
    concentration = [
        item for item in search.condition_results if isinstance(item, LossConcentrationResult)
    ]
    for item in concentration:
        detail = item.loss_concentration
        lines.extend(
            _table(
                [
                    "最悪の fold の損失 Lw",
                    "最悪の fold",
                    "経路の純収益率 P",
                    "当てる閾",
                    "倍数",
                    "結果",
                ],
                [
                    [
                        _optional_fixed(detail.worst_fold_loss),
                        "なし" if detail.worst_fold_index is None else detail.worst_fold_index,
                        _optional_fixed(detail.path_net_return),
                        _fixed(detail.applies_when_at_least),
                        _fixed(item.threshold),
                        _result_text(item),
                    ]
                ],
            )
        )
    lines.extend(["", "#### 試行数で割り引いた確率（D24 §4。台帳の累計は使わない）", ""])
    deflated = [
        item for item in search.condition_results if isinstance(item, DeflatedDownsideResult)
    ]
    for result in deflated:
        found = result.deflated_downside
        lines.extend(
            _table(
                ["材料", "値"],
                [
                    ["試行の数 M（コンパイル拒否を除く）", found.trial_count],
                    [
                        "経路の取引日の数 T",
                        "なし" if found.observations is None else found.observations,
                    ],
                    ["経路の下側偏差の比率 S（日次）", _optional_fixed(found.ratio)],
                    ["推定量の標準誤差 σ（デルタ法）", _optional_fixed(found.sigma)],
                    [
                        "試行どうしの平均の相関 ρ̄（0〜1 に切る）",
                        _optional_fixed(found.mean_correlation),
                    ],
                    [
                        "相関に入れた対・外した対",
                        f"{found.correlation_pairs}・{found.excluded_pairs}",
                    ],
                    ["有効な試行の数 N", _optional_fixed(found.effective_trials)],
                    [
                        "試行どうしの比率のばらつき V（fold の数）",
                        f"{_optional_fixed(found.variance)}（{found.variance_folds}）",
                    ],
                    ["基準値 S*", _optional_fixed(found.benchmark)],
                    [
                        "確率 P_d",
                        "定まらない"
                        if found.probability is None
                        else format(found.probability, "f"),
                    ],
                    [
                        "結果",
                        f"{_result_text(result)}"
                        f"（閾値 {result.comparator.value} {_fixed(result.threshold)}）",
                    ],
                ],
            )
        )
        lines.append("")
        lines.append(
            "- 仮定（D24 §4.5）: 日次の収益率が独立同分布（自己相関があると σ を過小に見積もる）。"
            "選定区間での試行どうしのばらつきと相関が、選んだ試行の経路にも当てはまる。Z(N) は"
            "独立な試行の最大の近似。取引が少なく大半の日が建玉なしだと σ が大きく、確率は下がる。"
        )
    return lines


_PATH_END_NAMES: Final[Mapping[PathEnd, str]] = {
    PathEnd.COMPLETED: "全区間を実行し終えた",
    PathEnd.INCOMPLETE: "判定できない（区間の run が失敗した）",
    PathEnd.CAPITAL_LOST: "資金喪失（区間の終わりの残高が 0 以下）",
}


def _evidence_lines(inputs: _Inputs) -> list[str]:
    if inputs.rejected:
        return [_NOT_SEARCHED]
    search = inputs.search
    if search is None:
        return [f"{_STOPPED}（頻度区分が決まっていない）。"]
    frequency = search.frequency
    if frequency is None:
        return ["頻度区分は無い（選んだ試行のある fold が無い。D09 §7.8）。"]
    requirement = frequency_class_of(frequency, inputs.standard.sufficiency)
    lines = [
        f"- 頻度区分: {_code(frequency.class_name)}",
        f"- 根拠: 選んだ試行の選定区間の取引件数の合計 {frequency.train_trade_count}、選定区間の"
        f"長さの合計 {_days(timedelta(seconds=frequency.train_seconds))}、365 日あたりの頻度"
        f" {_fixed(frequency.trades_per_365d)}",
        f"- 区分の要件: fold ごとの検証区間の取引件数 {requirement.min_validation_trades_per_fold}"
        f" 以上、合計 {requirement.min_validation_trades_total} 以上",
        "",
    ]
    rows = []
    total = 0
    for fold in inputs.folds:
        if not _floors_of(inputs, fold.fold_index):
            continue
        unit = _selected_unit(inputs, fold.fold_index)
        if unit is None:  # pragma: no cover - 最低条件の結果がある fold は選んだ試行を持つ
            continue
        value = _metric(inputs, unit, MetricId.TRADE_COUNT)
        if isinstance(value, CountValue):
            total += value.count
        rows.append([fold.fold_index, value if isinstance(value, str) else _value_text(value)])
    if rows:
        lines.extend(_table(["fold（検証結果のある fold）", "検証区間の取引件数"], rows))
        lines.append("")
        lines.append(f"- 合計: {total}")
    else:
        lines.append("検証結果のある fold が無い。")
    trade_kinds = {
        SufficiencyShortfallKind.FOLD_TRADES_BELOW,
        SufficiencyShortfallKind.FLOOR_NOT_MET_TRADES_BELOW,
        SufficiencyShortfallKind.TOTAL_TRADES_BELOW,
    }
    shortfalls = [item for item in search.shortfalls if item.kind in trade_kinds]
    lines.append(
        "- 不足の理由: "
        + (
            "、".join(
                f"{item.kind.value}（fold {'全体' if item.fold_index is None else item.fold_index}"
                f"・要件 {item.required}・観測 {item.observed}）"
                for item in shortfalls
            )
            or "なし"
        )
    )
    return lines


# --- 順7・順8 ------------------------------------------------------------------------


def _basis_lines(inputs: _Inputs, fill_total: int | None = None) -> list[str]:
    if inputs.rejected:
        return [_NOT_SEARCHED]
    view = inputs.ledger
    if view.started is None:
        return [
            f"台帳のこの実行の開始の行と照合できないので出せない（理由: {view.text}）",
            *_spread_table_basis_lines(inputs, fill_total),
        ]
    lines = [
        "台帳のこの実行の開始の行の、この組の比較の前提（D09 §12 の伝播。項目名と順序は固定。"
        "2026-10-21 改訂で組ごとの写像）:",
        "",
    ]
    lines.extend(_table(["項目", "値"], basis_items(view.started.entry.basis.of(inputs.variant))))
    lines.extend(_spread_table_basis_lines(inputs, fill_total))
    return lines


@dataclass(frozen=True, slots=True)
class _SpreadTableRuns:
    """組の単位の run の評価の記録から集めた、幅の表の印の材料（D50 第6.1節・第14.4節）。"""

    versions: tuple[str, ...]
    table_runs: int
    fixed_runs: int
    #: 表の材料ごとの件数（評価の記録の `spread_table_materials`。同じ表と通貨なので run によらず
    #: 同じ。違う値が混ざるか、どの run も持たなければ `None`）。
    materials: Mapping[str, object] | None
    #: 表を使った run の間で材料の件数が違うか（違えば `materials` は `None`）。
    materials_differ: bool = False
    #: 表を使った run の、表で幅を付けた約定の件数の和（評価の記録の `spread_table_fill_count`）。
    fill_total: int = 0


def _spread_table_runs(inputs: _Inputs) -> _SpreadTableRuns:
    """組の単位の run の評価 manifest から、幅の表の版の識別子（重複なし・昇順）・表を使った run と
    固定の幅の run の本数・材料ごとの件数を集める（D50 第6.1節・第14.4節。表の値は読まない）。

    評価 manifest が無い・読めない run は数えない（表示だけ。判定は変わらない）。
    """
    versions: set[str] = set()
    materials: list[Mapping[str, object]] = []
    table_runs = 0
    fixed_runs = 0
    fill_total = 0
    # 取引の診断の小見出しだけを組み立てる呼び出し（研究の画面の見本のツールとテスト）は、単位の run
    # を持たない形の入力を渡す。その形は表を使った run の無い版（固定の幅の版）として扱う。
    runs: Mapping[TrialUnitKey, TrialRunRecord] = getattr(inputs, "runs", None) or {}
    for record in runs.values():
        path = (
            evaluation_directory(
                inputs.artifacts_root, record.run_id, RunEvaluationId(record.run_evaluation_id)
            )
            / "evaluation.json"
        )
        if path.is_symlink() or not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("spread_table_fill_count") is None:
            fixed_runs += 1
            continue
        table_runs += 1
        count = payload.get("spread_table_fill_count")
        if isinstance(count, int) and not isinstance(count, bool):
            fill_total += count
        ref = payload.get("spread_table_ref")
        if isinstance(ref, dict) and isinstance(ref.get("version_id"), str):
            versions.add(ref["version_id"])
        found = payload.get("spread_table_materials")
        if isinstance(found, dict) and found not in materials:
            materials.append(found)
    return _SpreadTableRuns(
        versions=tuple(sorted(versions)),
        table_runs=table_runs,
        fixed_runs=fixed_runs,
        materials=materials[0] if len(materials) == 1 else None,
        materials_differ=len(materials) > 1,
        fill_total=fill_total,
    )


#: 探索の実験の版で、表を使った run の間で材料の件数が違うときの文（同じ実験設定の run は同じ表と
#: 通貨を使うので、ふつうは起きない）。
SPREAD_MATERIALS_DIFFER: Final = (
    "材料の件数が run によって違う（同じ版の run が同じ表の版と通貨を使っていない）。"
)


def _basis_material_note(found: _SpreadTableRuns) -> str:
    """印の段の材料の行（件数が run によって違うときは、その理由の文。D50 第6.1節）。"""
    if found.materials_differ:
        return spread_material_note(None, absent=SPREAD_MATERIALS_DIFFER)
    return spread_material_note(found.materials)


def version_spread_fill_total(report: _Report) -> int:
    """版の単位の run（実行した組の試行 × fold × 区間。経路の区間の run は含めない）の、表で幅を
    付けた約定の件数の和（D50 の実装 PR 4 の確認ページ 3 回目の軽い確認 a の数え方。5 回目の答え
    21 = A）。
    """
    return sum(_spread_table_runs(item).fill_total for _, item in report.variants.items())


def _spread_table_basis_lines(inputs: _Inputs, fill_total: int | None = None) -> list[str]:
    """「7. 比較の前提」の節の、幅の表の仮定付きの印の段（D50 第6.1節。表を使う版だけ）。

    実装 PR 4 の確認ページ 1 回目の答え 1 = A（詳しい形）・2 = A（「7. 比較の前提」の節）、2 回目の
    答え 3 = B（材料の行は表の材料ごとの件数から書く。文は単一実行のレポートと同じ
    `spread_material_note`）。表を使った run が 1 本も無い版（固定の幅の版）には何も足さない。
    """
    found = _spread_table_runs(inputs)
    if found.table_runs == 0:
        return []
    shown = "・".join(_code(item) for item in found.versions) or "不明（run manifest を読めない）"
    lines = [
        "",
        "### 費用の前提: スプレッドの幅の表（仮定付き）",
        "",
        f"- この版の run は、スプレッドを時刻と曜日で変わる幅の表（表の版 {shown}）で計算した。",
        # 件数の行（確認ページ 5 回目の答え 21 = A。Codex の 1 巡目の指摘）。数え方は結末記録の
        # 件数と同じ版の単位の run の合計（3 回目の軽い確認 a）。組の材料だけで呼ばれたときは
        # 組の和。
        f"- 表で幅を付けた約定: {found.fill_total if fill_total is None else fill_total} 件"
        "（版の単位の run の合計。評価の記録）",
        f"- {_basis_material_note(found)}",
        "- 固定の幅で実行した版とは費用の前提が違うので、並べて比べない。",
    ]
    if found.fixed_runs:
        lines.append(
            f"- 表を使った run {found.table_runs} 本と、固定の幅の run {found.fixed_runs} 本が"
            "混ざっている（同じ版の中で費用の前提が違う）。"
        )
    return lines


def _ledger_lines(inputs: _Inputs) -> list[str]:
    view = inputs.ledger
    lines: list[str] = []
    plan_digest = digest(inputs.plan).hex
    if view.case == "R1":
        return [view.text]
    binding = view.binding
    lines.append(
        "- 実行番号: " + ("なし（束縛の記録が無い）" if binding is None else str(binding.execution))
    )
    lines.append(f"- 探索計画のダイジェスト（search_plan_digest）: {_code(plan_digest)}")
    if view.case != "R7" or view.started is None or view.contents is None:
        lines.append(f"- 照合: {view.text}")
        return lines
    contents = view.contents
    entry = view.started.entry
    closing = finished_line_of(contents.lines, entry.experiment_id, entry.execution)
    if closing is None or closing.entry.verdict is None:
        lines.append("- この番号の結末の行: なし（結末の行なし）")
    else:
        lines.append(
            f"- この番号の結末の行: あり（判定 {_ledger_verdict_text(closing.entry.verdict)}）"
        )
    counts = count_prior_executions(contents.lines, view.started)
    lines.append(
        f"- (a) この実行より前に同じ検証区間を見た実行: {counts.overlapping_executions} 件、"
        f"試行の累計 {counts.overlapping_trials}（用途によらず数える。D09 §10.10）"
    )
    lines.append(f"- (b) 同じ戦略（{_code(entry.strategy_id)}）の先行の実行:")
    if counts.same_strategy:
        lines.append("")
        lines.extend(
            _table(
                [
                    "実験",
                    "版",
                    "実行番号",
                    "研究ポリシーの版",
                    "用途",
                    "探索計画のダイジェスト",
                    "判定",
                ],
                [
                    [
                        item.experiment_name,
                        item.experiment_version,
                        item.execution,
                        f"{item.research_policy_ref.policy_id}"
                        f" 版 {item.research_policy_ref.version}",
                        item.purpose.value,
                        item.search_plan_digest.hex,
                        _screening_result_text(item.screening_result)
                        if item.kind is LedgerRowKind.SCREENING
                        else _stage_result_text(item.stage_result)
                        if item.kind is LedgerRowKind.STAGE
                        else _ledger_verdict_text(item.verdict),
                    ]
                    for item in counts.same_strategy
                ],
            )
        )
    else:
        lines.append("  なし。")
    if contents.torn_tail:
        lines.append("")
        lines.append("末尾に書きかけの行がある（数えていない。次の追記で切り詰められる）。")
    lines.append("")
    lines.append("数えるのはこの実行の開始の行より前の完全な行だけである（D09 §10.10）。")
    return lines


# --- 順9 診断 ------------------------------------------------------------------------


def _spread_lines(inputs: _Inputs) -> list[str]:
    """fold 間のばらつき（D09 §8 の1）。"""
    selection_metric = inputs.standard.selection.metric
    metrics = tuple(dict.fromkeys((selection_metric, *_judged_metrics(inputs.standard))))
    valid: list[int] = []
    excluded: Counter[str] = Counter()
    for fold in inputs.folds:
        unit = _selected_unit(inputs, fold.fold_index)
        if unit is None:
            continue
        record = inputs.runs.get(unit)
        if _valid(record):
            valid.append(fold.fold_index)
            continue
        if record is None or record.run_status is not RunStatus.COMPLETED:
            excluded["run が正常完走していない"] += 1
        elif record.evaluation_status is not EvaluationStatus.COMPLETED:
            excluded["評価の状態が COMPLETED でない"] += 1
        else:
            excluded["事後検査が合格でない"] += 1
    lines = [
        f"値の計算に使った fold（検証結果のある fold）: {', '.join(map(str, valid)) or 'なし'}。"
        "除いた fold: "
        + ("、".join(f"{cause} {count} 件" for cause, count in sorted(excluded.items())) or "なし")
        + "。",
        "",
    ]
    rows = []
    for metric in metrics:
        for phase, label in (
            (TrialPhase.TRAIN, "選定区間（選んだ試行）"),
            (TrialPhase.VALIDATION, "検証区間"),
        ):
            values: list[Decimal] = []
            missing: Counter[str] = Counter()
            for index in valid:
                selection = inputs.selections[index]
                trial = selection.selected_trial_index
                if trial is None:  # pragma: no cover - valid は選んだ試行のある fold だけ
                    continue
                value = _metric(inputs, _unit(inputs.variant, index, phase, trial), metric)
                if isinstance(value, (RatioValue, AmountValue)):
                    values.append(
                        value.ratio if isinstance(value, RatioValue) else value.amount.amount
                    )
                elif isinstance(value, Unavailable):
                    missing[value.reason.value] += 1
                else:
                    missing[str(value)] += 1
            if values:
                low, mid, high = (
                    _decimal_text(metric, min(values)),
                    _decimal_text(metric, median_of(values)),
                    _decimal_text(metric, max(values)),
                )
            else:
                low = mid = high = "値なし"
            rows.append(
                [
                    metric.value,
                    label,
                    low,
                    mid,
                    high,
                    "、".join(f"{reason} {count} 件" for reason, count in sorted(missing.items()))
                    or "なし",
                ]
            )
    lines.extend(
        _table(["指標", "区間", "最小", "中央値", "最大", "値なしの fold（理由ごと）"], rows)
    )
    return lines


def _neighbour_lines(inputs: _Inputs) -> list[str]:
    """選んだ試行の近傍（D09 §8 の2。書いた順で直前・直後の値）。"""
    by_assignment = {digest(trial.assignment).hex: trial for trial in inputs.trials.values()}
    metric = inputs.standard.selection.metric
    rows = []
    for fold in inputs.folds:
        selection = inputs.selections[fold.fold_index]
        trial_index = selection.selected_trial_index
        if trial_index is None:
            continue
        status_of = {entry[0]: entry[2] for entry in selection.inputs}
        chosen = inputs.trials[trial_index].assignment
        current = {(item[0], item[1]): item[2] for item in chosen.values}
        for axis in inputs.plan.axes:
            values = axis.values
            position = next(
                index
                for index, value in enumerate(values)
                if digest(value) == digest(current[axis.key])
            )
            for offset, side in ((-1, "直前"), (1, "直後")):
                neighbour_position = position + offset
                if not 0 <= neighbour_position < len(values):
                    continue
                neighbour_value = values[neighbour_position]
                assignment = ParameterAssignment(
                    values=tuple(
                        (key[0], key[1], neighbour_value if key == axis.key else value)
                        for key, value in current.items()
                    )
                )
                trial = by_assignment.get(digest(assignment).hex)
                if trial is None:  # pragma: no cover - 格子の点は全部列挙されている
                    continue
                status = status_of.get(trial.trial_index)
                if not trial.compiled:
                    shown = _code(CandidateStatus.EXCLUDED_TRIAL_FAILED.value)
                else:
                    shown = _metric_text(
                        inputs,
                        _unit(inputs.variant, fold.fold_index, TrialPhase.TRAIN, trial.trial_index),
                        metric,
                    )
                rows.append(
                    [
                        fold.fold_index,
                        f"{axis.instance_id}.{axis.parameter}",
                        f"{side}: {json.dumps(neighbour_value.value, ensure_ascii=False)}",
                        trial.trial_index,
                        shown,
                        "なし" if status is None else status.value,
                    ]
                )
    if not rows:
        return ["近傍の試行は無い（選んだ試行のある fold が無い、または軸の値が1つだけ）。"]
    return _table(
        ["fold", "軸", "隣の値", "試行", f"選定区間の選定の指標（{metric.value}）", "候補の区分"],
        rows,
    )


def _selection_rows(inputs: _Inputs) -> list[str]:
    metric = inputs.standard.selection.metric
    rows = []
    for fold in inputs.folds:
        selection = inputs.selections.get(fold.fold_index)
        if selection is None:
            rows.append([fold.fold_index, "選定記録なし", "なし", "なし"])
            continue
        if selection.selected_trial_index is None or selection.selected_value is None:
            rows.append([fold.fold_index, "候補なし", "なし", _status_counts(selection)])
            continue
        rows.append(
            [
                fold.fold_index,
                selection.selected_trial_index,
                _decimal_text(metric, selection.selected_value),
                _status_counts(selection),
            ]
        )
    return _table(
        ["fold", "選んだ試行", f"選定の指標（{metric.value}）の値", "候補の区分の件数"], rows
    )


@dataclass(frozen=True, slots=True)
class _RunTrades:
    """1 本の run の取引表から読んだ診断の入力と、その run がスワップを計上したかの印。

    `modeled` は取引表にスワップの 3 列があるか（計上した run の取引表は 0 行でも列を持つ。
    D29 §5.2）。取引の有無ではなくこの印で計上を決める（D34 §8、仮置き 13【決定】）。
    """

    trades: tuple[TradeFact, ...]
    modeled: bool


@dataclass(frozen=True, slots=True)
class _RangeTrades:
    """範囲（独立口座の fold・連続口座の経路）の取引と、取引表を読めた run の計上の本数。"""

    trades: tuple[TradeFact, ...]
    modeled_runs: int
    unmodeled_runs: int


def _range_trades(reads: Sequence[_RunTrades]) -> _RangeTrades:
    modeled = sum(1 for read in reads if read.modeled)
    return _RangeTrades(
        trades=tuple(trade for read in reads for trade in read.trades),
        modeled_runs=modeled,
        unmodeled_runs=len(reads) - modeled,
    )


def _read_trades(root: Path, run_id: RunId, evaluation: ContentDigest) -> _RunTrades | str:
    """評価の取引表から診断の入力（入場・決済の時刻と取引損益）を読む（実装 PR の仮置き 59）。

    swap / rollover を計上した run の取引表（swap の列を持つ。D29 §5.2）からは、スワップの
    3項目も読む（D29 §5.4 の診断の表示）。計上しない run の取引表は今と同じ3列だけを読む。
    取引の行と一緒に、この run が計上したか（スワップの列の有無）を返す（D34 §8）。
    """
    path = evaluation_directory(root, run_id, RunEvaluationId(evaluation)) / (
        f"{EvaluationTable.TRADES.value}.parquet"
    )
    if path.is_symlink() or not path.is_file():
        return f"取引表（runs/{run_id.hex} の下）が無い"
    try:
        schema = pl.read_parquet_schema(path)
        present = [name in schema for name in _SWAP_TRADE_COLUMNS]
        if any(present) and not all(present):
            # 計上した run の取引表は swap の列をすべて持つ（D07 §29.3）。一部だけなら壊れている。
            raise ValueError("the trades table carries only some of the swap columns")
        modeled = all(present)
        columns = ["entry_at_time", "exit_at_time", "trade_profit_amount"]
        if modeled:
            columns.extend(_SWAP_TRADE_COLUMNS)
        frame = pl.read_parquet(path, columns=columns)
        trades = tuple(
            TradeFact(
                entry_at=UtcTime.parse(str(row[0])),
                exit_at=UtcTime.parse(str(row[1])),
                profit=decimal_from_str(str(row[2])),
                swap=SwapFact(
                    total=decimal_from_str(str(row[3])),
                    accruals=int(row[4]),
                    assumed=int(row[5]),
                )
                if modeled
                else None,
            )
            for row in frame.iter_rows()
        )
        return _RunTrades(trades=trades, modeled=modeled)
    except (
        OSError,
        ValueError,
        TypeError,
        ArithmeticError,
        KernelValueError,
        pl.exceptions.PolarsError,
    ) as exc:
        return f"取引表（runs/{run_id.hex} の下）を読めない: {type(exc).__name__}"


def _fold_trades(inputs: _Inputs) -> tuple[_RangeTrades, list[str]]:
    """独立口座の検証区間の run の取引（読めない fold は理由を返す）。"""
    reads: list[_RunTrades] = []
    problems: list[str] = []
    for fold in inputs.folds:
        unit = _selected_unit(inputs, fold.fold_index)
        record = None if unit is None else inputs.runs.get(unit)
        if record is None or record.evaluation_status is not EvaluationStatus.COMPLETED:
            continue
        read = _read_trades(inputs.artifacts_root, record.run_id, record.run_evaluation_id)
        if isinstance(read, str):
            problems.append(f"fold {fold.fold_index}: {_scrub(read, inputs.roots)}")
        else:
            reads.append(read)
    return _range_trades(reads), problems


def _path_trades(inputs: _Inputs) -> tuple[_RangeTrades, list[str]]:
    """連続口座の検証経路の区間の run の取引（区間の終わりの決済は取引表に無い。仮置き 45）。"""
    reads: list[_RunTrades] = []
    problems: list[str] = []
    for index, end in sorted(inputs.segment_ends.items()):
        if end.run_evaluation_id is None or end.evaluation_status is not EvaluationStatus.COMPLETED:
            continue
        read = _read_trades(inputs.artifacts_root, end.run_id, end.run_evaluation_id)
        if isinstance(read, str):
            problems.append(f"区間 {index}: {_scrub(read, inputs.roots)}")
        else:
            reads.append(read)
    return _range_trades(reads), problems


def _optional_fixed(value: Decimal | None) -> str:
    return "定まらない" if value is None else _fixed(value)


def _money_text(value: Decimal) -> str:
    return format(value, "f")


#: 取引表のうち、診断が読むスワップの列（D29 §5.2。計上した run の取引表だけが持つ）。
_SWAP_TRADE_COLUMNS: Final = ("swap_total_amount", "swap_accrual_count", "swap_assumed_count")


def _swap_diagnosis_rows(label: str, runs: _RangeTrades) -> list[list[object]]:
    """保有期間の行の後に置くスワップの行（D29 §5.4）。

    計上したかは run ごとの印で決める（D34 §8、仮置き 13【決定】）。計上した run が 1 本も無ければ
    行を出さない（計上しない run の診断は今と同じ）。計上した run が 1 本でもあれば、取引が 0 件
    でも「0・0 回・0 回（取引 0 件）」の行を出す。計上しない run が混ざれば、計上した分だけを
    合計したことを注記する。
    """
    summary = swap_summary(
        runs.trades, modeled_runs=runs.modeled_runs, unmodeled_runs=runs.unmodeled_runs
    )
    if summary is None:
        return []
    text = f"{_money_text(summary.total)}・{summary.accruals} 回・{summary.assumed} 回"
    notes: list[str] = []
    if not summary.modeled:
        notes.append("取引 0 件")
    if summary.unmodeled_runs:
        notes.append(
            f"計上した run {summary.modeled_runs} 本の取引 {summary.modeled} 件だけ。"
            f"計上しない run {summary.unmodeled_runs} 本の取引 {summary.unmodeled} 件を含まない"
        )
    if notes:
        text += f"（{'。'.join(notes)}）"
    return [
        [
            label,
            "スワップの合計・付与の回数・仮定付きの付与の回数（完了取引。費用の合計には入れない）",
            text,
        ]
    ]


def _trade_diagnosis_rows(
    label: str, runs: _RangeTrades, day_ends: Sequence[UtcTime] | None
) -> list[list[object]]:
    trades = runs.trades
    concentration_ = concentration(trades)
    timing = timing_summary(trades)
    holding = holding_summary(trades, day_ends)
    reward = reward_summary(trades)
    return [
        [label, "取引件数", len(trades)],
        [
            label,
            "利益の集中度（上位 1 件・上位 3 件の割合）",
            f"{_optional_fixed(concentration_.top1_share)}・"
            f"{_optional_fixed(concentration_.top3_share)}",
        ],
        [
            label,
            "最大の利益の 1 件・上位 3 件を除いた純損益",
            f"{_money_text(concentration_.net_without_top1)}・"
            f"{_money_text(concentration_.net_without_top3)}",
        ],
        [
            label,
            "最も件数の多い連続 12 か月に入る取引の割合",
            _optional_fixed(timing.max_12_months_share),
        ],
        [
            label,
            "取引どうしの最長の間隔（入場の間）",
            "定まらない" if timing.longest_gap is None else _days(timing.longest_gap),
        ],
        [
            label,
            "保有期間（最小・中央値・最大）",
            "取引が無い"
            if holding.shortest is None or holding.median is None or holding.longest is None
            else f"{_days(holding.shortest)}・{_days(holding.median)}・{_days(holding.longest)}",
        ],
        [
            label,
            "取引日の終わり（NY17）をまたいだ回数",
            "数えられない（取引カレンダーが無い）"
            if holding.day_end_crossings is None
            else holding.day_end_crossings,
        ],
        *_swap_diagnosis_rows(label, runs),
        [
            label,
            "リスクリワード（平均利益 ÷ 平均損失）・勝率",
            f"{_optional_fixed(reward.reward_ratio)}・{_optional_fixed(reward.win_rate)}",
        ],
        [
            label,
            "月ごとの件数（UTC。0 件の月は省く）",
            "、".join(f"{month} {count}" for month, count in timing.monthly) or "なし",
        ],
    ]


_STATISTICS_FOOTNOTES: Final = (
    "平均損益と標準誤差・t 値は、取引の損益が互いに独立で同じ分布に従い分散が有限であることを"
    "仮定する。件数が少ない（目安 30 件未満）、少数の大きな利益に依る歪んだ分布、取引が時期で"
    "固まる（自己相関）ときは粗く、誤差を過小に見積もる（D13 §5.3）。",
    "符号検定は取引が独立で勝ち負けの確率が一定であることを仮定する。勝率が低く 1 回の利益が"
    "大きい戦略では、平均がプラスでも勝ちは半分未満なので使えない（D13 §5.3）。",
    "ブロック・ブートストラップは表示しない（未実装。乱数とブロックの長さの選び方が要るため。"
    "実装 PR の仮置き 58）。試行数で割り引いたシャープレシオは順 6 の審査の診断で扱う（"
    "D13-17 (a)）。",
    "どれも判定に使わない（D13-12 (a)）。",
)


def _statistics_rows(label: str, trades: Sequence[TradeFact]) -> list[list[object]]:
    stats = statistics_summary(trades)
    return [
        [
            label,
            stats.count,
            "定まらない" if stats.mean is None else _money_text(stats.mean),
            "定まらない" if stats.standard_error is None else _money_text(stats.standard_error),
            _optional_fixed(stats.t_value),
            stats.wins,
            _optional_fixed(stats.sign_test_p),
        ]
    ]


def _annualized_lines(inputs: _Inputs) -> list[str]:
    """年率化リターン（#16）・年率化シャープレシオ（#17）を fold ごと（端数の印付き）と経路で。"""
    rows: list[list[object]] = []
    for fold in inputs.folds:
        unit = _selected_unit(inputs, fold.fold_index)
        mark = f"{fold.fold_index}（端数）" if fold.partial else str(fold.fold_index)
        if unit is None:
            rows.append([f"fold {mark}", "候補なし", "候補なし"])
            continue
        rows.append(
            [
                f"fold {mark}",
                _metric_text(inputs, unit, MetricId.ANNUALIZED_RETURN),
                _metric_text(inputs, unit, MetricId.ANNUALIZED_SHARPE_RATIO),
            ]
        )
    rows.append(["経路", *_path_annualized(inputs)])
    return _table(
        ["範囲", "年率化（260 取引日）リターン", "年率化（260 取引日）シャープレシオ"], rows
    )


def _path_annualized(inputs: _Inputs) -> tuple[str, str]:
    """経路の年率化（D07 §5.5 の #16・#17 の式を経路の資産の系列に当てた表示。判定に使わない）。"""
    search = inputs.search
    if search is None or search.path.end is PathEnd.INCOMPLETE or not search.path.segments:
        return ("定まらない（経路が判定できない）", "定まらない（経路が判定できない）")
    if inputs.calendar is None:
        return ("数えられない（取引カレンダーが無い）", "数えられない（取引カレンダーが無い）")
    path = search.path
    interval = Interval(start=path.segments[0].interval.start, end=path.segments[-1].interval.end)
    day_ends = trading_day_ends(inputs.calendar, interval)
    net = path.metric(MetricId.NET_RETURN_RATE)
    if day_ends is None or not isinstance(net, RatioValue):
        return ("定まらない", "定まらない")
    annual = annualized_return(net.ratio, len(day_ends))
    repository = FileSystemResultRepository(root=inputs.artifacts_root)
    points: list[tuple[UtcTime, Decimal]] = []
    for index, end in sorted(inputs.segment_ends.items()):
        read = equity_points(repository, end.run_id)
        if isinstance(read, str):
            return (_optional_fixed(annual), f"読めない（区間 {index}: {read}）")
        points.extend(read)
        if end.settled_equity is not None:
            points.append((path.segments[index].interval.end, end.settled_equity.amount))
    points.sort(key=lambda item: item[0])
    initial = path.segments[0].initial_balance.amount
    equities = [initial]
    position = 0
    current = initial
    for day_end in day_ends:
        while position < len(points) and points[position][0] <= day_end:
            current = points[position][1]
            position += 1
        equities.append(current)
    sharpe = annualized_sharpe_ratio(equities)
    return (
        _optional_fixed(annual),
        f"値なし（{sharpe.value}）"
        if isinstance(sharpe, MetricUnavailableReason)
        else _fixed(sharpe),
    )


def _path_diagnosis_lines(inputs: _Inputs) -> list[str]:
    """経路の診断（区間の列・持ち越した境目・区間の終わりの決済・経路の取引件数。D13 §4.5）。"""
    search = inputs.search
    if search is None:
        return []
    path = search.path
    rows = []
    for row in path.segments:
        rows.append(
            [
                row.segment_index,
                "、".join(str(item) for item in row.fold_indices),
                "候補なし（現金で保つ）" if row.trial_index is None else row.trial_index,
                row.interval,
                _money_text(row.initial_balance.amount),
                "なし（失敗）" if row.end_balance is None else _money_text(row.end_balance.amount),
                row.carried_boundaries,
                row.settlement_count,
                "なし" if row.settlement_cost is None else _money_text(row.settlement_cost.amount),
                "なし" if row.trade_count is None else row.trade_count,
                "なし" if row.run_reused is None else ("再利用" if row.run_reused else "新規"),
            ]
        )
    lines = _table(
        [
            "区間",
            "fold",
            "試行",
            "実行区間",
            "初期残高",
            "終わりの残高（費用を引いた後）",
            "持ち越した境目",
            "区間の終わりの決済の件数",
            "決済の費用",
            "取引件数",
            "run",
        ],
        rows,
    )
    lines.append("")
    lines.append(
        "- 経路の取引件数（区間の和。区間の終わりの決済は取引表に入らない）: "
        + ("なし" if path.trade_count is None else str(path.trade_count))
        + "。証拠の要件には使わない（D13-20 (a)）。"
    )
    chain: Decimal | None = decimal_from_str("1")
    for fold in inputs.folds:
        unit = _selected_unit(inputs, fold.fold_index)
        if unit is None:
            continue
        value = _metric(inputs, unit, MetricId.NET_RETURN_RATE)
        if not isinstance(value, RatioValue) or chain is None:
            chain = None
            continue
        with localcontext(kernel_context()):
            chain = chain * (decimal_from_str("1") + value.ratio)
    lines.append(
        "- 参考: 独立口座の連鎖（fold ごとの純収益率 r の (1 + r) の積 − 1。正式条件に使わない。"
        "D13 §3.2）: " + ("定まらない" if chain is None else _fixed(chain - decimal_from_str("1")))
    )
    return lines


def _evaluation_diagnosis_lines(inputs: _Inputs) -> list[str]:
    """D13 §5.4 の診断の一覧（独立口座の fold と連続口座の経路の両方。判定に使わない）。"""
    lines: list[str] = ["### 選ばれた試行の変遷", ""]
    previous: int | None = None
    rows = []
    for fold in inputs.folds:
        selection = inputs.selections.get(fold.fold_index)
        chosen = None if selection is None else selection.selected_trial_index
        rows.append(
            [
                fold.fold_index,
                "候補なし" if chosen is None else chosen,
                "続いた" if chosen is not None and chosen == previous else "続いていない",
            ]
        )
        previous = chosen
    lines.extend(_table(["fold", "選んだ試行", "前の fold と同じ試行"], rows))
    distinct = {row[1] for row in rows if row[1] != "候補なし"}
    lines.extend(["", f"- 異なる試行の数: {len(distinct)}", ""])
    lines.extend(["### 年ごと・fold ごとの取引件数と純損益", ""])
    fold_rows = []
    for fold in inputs.folds:
        unit = _selected_unit(inputs, fold.fold_index)
        mark = f"{fold.fold_index}（端数）" if fold.partial else str(fold.fold_index)
        if unit is None:
            fold_rows.append([mark, _days(fold.validation.duration), "候補なし", "候補なし"])
            continue
        trades = _metric(inputs, unit, MetricId.TRADE_COUNT)
        trades_text = (
            "無取引"
            if isinstance(trades, CountValue) and trades.count == 0
            else (trades if isinstance(trades, str) else _value_text(trades))
        )
        fold_rows.append(
            [
                mark,
                _days(fold.validation.duration),
                trades_text,
                _metric_text(inputs, unit, MetricId.NET_PROFIT),
            ]
        )
    lines.extend(_table(["fold", "検証の日数", "取引件数", "純損益（NET_PROFIT）"], fold_rows))
    path_trades, path_problems = _path_trades(inputs)
    fold_trades, fold_problems = _fold_trades(inputs)
    search = inputs.search
    if search is not None and search.path.segments:
        span = Interval(
            start=search.path.segments[0].interval.start,
            end=search.path.segments[-1].interval.end,
        )
        lines.extend(["", "経路の暦年（UTC）ごと（決済の時刻で数える）:", ""])
        lines.extend(
            _table(
                ["年", "取引件数", "純損益（取引損益の和）"],
                [
                    [year, "無取引" if count == 0 else count, _money_text(total)]
                    for year, count, total in yearly_counts(path_trades.trades, span)
                ],
            )
        )
    for problem in (*fold_problems, *path_problems):
        lines.append(f"- 読めない取引表: {problem}")
    day_ends: tuple[UtcTime, ...] | None = None
    if inputs.calendar is not None and inputs.folds:
        whole = Interval(
            start=inputs.folds[0].validation.start, end=inputs.folds[-1].validation.end
        )
        day_ends = trading_day_ends(inputs.calendar, whole)
    lines.extend(["", "### 集中度・時期・保有期間・リスクリワード", ""])
    lines.extend(
        _table(
            ["範囲", "項目", "値"],
            [
                *_trade_diagnosis_rows("独立口座の fold（検証区間）", fold_trades, day_ends),
                *_trade_diagnosis_rows("連続口座の経路", path_trades, day_ends),
            ],
        )
    )
    lines.extend(["", "### 年率化", ""])
    lines.extend(_annualized_lines(inputs))
    lines.extend(["", "### fold の純収益率の中央値（旧 Q29。正式条件ではない）", ""])
    values: list[Decimal] = []
    for fold in inputs.folds:
        unit = _selected_unit(inputs, fold.fold_index)
        if unit is None:
            continue
        value = _metric(inputs, unit, MetricId.NET_RETURN_RATE)
        if isinstance(value, RatioValue):
            values.append(value.ratio)
    lines.append(
        "- 中央値（検証結果のある fold。端数の fold も同じ重みで数える）: "
        + (_fixed(median_of(values)) if values else "定まらない")
    )
    lines.extend(["", "### 統計の診断（判定に使わない）", ""])
    lines.extend(
        _table(
            [
                "範囲",
                "件数",
                "1 件あたりの平均損益",
                "標準誤差",
                "t 値",
                "勝ちの件数",
                "符号検定の片側の確率",
            ],
            [
                *_statistics_rows("独立口座の fold（検証区間）", fold_trades.trades),
                *_statistics_rows("連続口座の経路", path_trades.trades),
            ],
        )
    )
    lines.append("")
    lines.extend(f"- {note}" for note in _STATISTICS_FOOTNOTES)
    lines.extend(["", "### 連続口座の検証経路", ""])
    lines.extend(_path_diagnosis_lines(inputs))
    return lines


_INDEPENDENT_RUN_NOTE: Final = (
    "fold の独立な run という方式の注記: 各 fold の選定区間と検証区間は、それぞれ独立な run として"
    "実行した。run の中で積み上がる状態（取引機会・Trigger の記憶・評価要求）は各 run の開始時に"
    "空であり、採点区間の最初のしばらくは、区間の外から続く連続した run と違う判断をしうる"
    "（D09 §6.5・§6.4）。"
)


def _screening_lines(inputs: _Inputs) -> list[str]:
    """順9 の小見出し「事前スクリーニング（判定に使わない）」（D46 §9.1・§9.2、決定 D46-P18・
    D46-N3〜N6）。

    結果がある版の標準の組だけに出す（無ければ何も書かない）。`screening.md` の表をそのまま写し、
    題を外して見出しの段だけを下げる。計算し直さない。
    """
    stored = inputs.screening
    if stored is None:
        return []
    lines = ["", "### 事前スクリーニング（判定に使わない）", ""]
    if isinstance(stored, str):
        return [*lines, f"事前スクリーニングの結果を表示できない（{stored}）"]
    lines.extend(
        [
            f"- 結果のファイルの要約値（SHA-256）: {_code(SCREENING_JSON_NAME)}"
            f" {_code(stored.json_sha256)}、{_code(SCREENING_MARKDOWN_NAME)}"
            f" {_code(stored.markdown_sha256)}",
            "",
        ]
    )
    body = stored.markdown.splitlines()
    if body and body[0].startswith("# "):
        body = body[1:]
    for line in body:
        marks = len(line) - len(line.lstrip("#"))
        if 1 <= marks <= 6 and line[marks : marks + 1] == " ":
            line = "#" * min(marks + 3, 6) + line[marks:]
        lines.append(line)
    while lines[-1] == "":
        lines.pop()
    return lines


def _diagnosis_lines(inputs: _Inputs) -> list[str]:
    if inputs.rejected:
        # 棄却された版にも、取引の診断の小見出しと理由の 1 行を出す（D44 §6.2 の S0 × E10）。
        return [
            _NOT_SEARCHED,
            "",
            _TRADE_DIAGNOSTICS_HEADING,
            "",
            _TRADE_DIAGNOSTICS_REJECTED,
            *_screening_lines(inputs),
        ]
    lines = ["判定には使わない表示である（D09 §8・§7.10）。", ""]
    if inputs.stopped:
        lines.append(f"頑健性の表（fold 間のばらつき・近傍）: {_STOPPED}。頑健性の表は出さない。")
        counts = count_trial_statuses(status for _, status in _derived_statuses(inputs))
    else:
        search = inputs.search
        if search is None:  # pragma: no cover - 結末記録のある探索の実験は判定を持つ
            return [_NOT_SEARCHED]
        lines.extend(["### fold 間のばらつき", ""])
        lines.extend(_spread_lines(inputs))
        lines.extend(["", "### 選んだ試行の近傍", ""])
        lines.extend(_neighbour_lines(inputs))
        lines.append("")
        lines.extend(_evaluation_diagnosis_lines(inputs))
        counts = search.trial_counts
    lines.extend(["", "### 試行の状態の件数（単位で数える）", ""])
    lines.extend(
        _table(["状態", "件数"], [[_status_text(status), count] for status, count in counts])
    )
    lines.extend(["", "### fold ごとの選定", ""])
    lines.extend(_selection_rows(inputs))
    lines.extend(["", _INDEPENDENT_RUN_NOTE])
    # 取引の診断は局面の小見出しの前に置く（D44 §6.1、見本 `D44_mockup/diagnostics_sample.html`）。
    lines.extend(["", _TRADE_DIAGNOSTICS_HEADING, ""])
    whole = inputs.whole
    candidate_ran = whole is None or whole.variants.candidate is not None
    lines.extend(_trade_diagnostics_lines(inputs, candidate_ran=candidate_ran))
    # 段の比較は取引の診断の後、基準との比べの前に置く（D45 §7.1、見本 `D45_mockup/`。実装 B-3）。
    lines.extend(["", "### 段の比較（判定に使わない）", ""])
    lines.extend(_stage_lines(inputs, candidate_ran=candidate_ran))
    # 基準との比べは段の比較の後、局面の前に置く（D45 §7.1、仮置き 7 の決定。実装 A-3）。
    lines.extend(["", "### 基準との比べ（判定に使わない）", ""])
    lines.extend(_baseline_lines(inputs))
    # 事前スクリーニングは基準との比べの後、局面の前に置く（決定 D46-N4）。
    lines.extend(_screening_lines(inputs))
    if inputs.regimes is not None and not inputs.stopped:
        lines.extend(["", "### 局面（判定に使わない）", ""])
        lines.extend(_regime_lines(inputs.regimes))
    return lines


# --- 順9 診断の小見出し「取引の診断」（D44 §3・§5.3・§6.1。実装 PR 1）--------------------------

_TRADE_DIAGNOSTICS_HEADING: Final = "### 取引の診断（判定に使わない）"
#: 事前検査で棄却された版の、取引の診断が無い理由（D44 §6.2）。
_TRADE_DIAGNOSTICS_REJECTED: Final = (
    "この版には取引の診断が無い（事前検査で棄却した版。探索を行っていない。D44 §6.2）"
)
#: 取引の診断の小見出しの定型の注記（D44 §5.1・§5.3、決定 D44-4）。
_TRADE_DIAGNOSTICS_NOTE: Final = (
    "取引の診断は、負けた原因を切り分けて次の仮説を作る材料で、判定には使わない。表と決まりの値"
    "（件数の下限など）は結果を見る前に決めたもので、結果を見て変えない（D44 §5.1）"
)
_FEW_TRADES: Final = f"件数が少ない（{MIN_SEGMENT_TRADES} 件未満）"

_COST_ROW_NAMES: Final[Mapping[CostRowKind, str]] = {
    CostRowKind.GROSS: "費用の前（参照の価格どうしの差）",
    CostRowKind.COMMISSION: "手数料",
    CostRowKind.SPREAD: "スプレッド",
    CostRowKind.SLIPPAGE: "スリッページ",
    CostRowKind.SWAP: "スワップ",
    CostRowKind.NET: "費用の後（取引損益）",
}

_R_UNAVAILABLE_NAMES: Final[Mapping[RUnavailableReason, str]] = {
    RUnavailableReason.NO_RISK_MEASUREMENT: "入場のときの実リスクの記録が無い",
    RUnavailableReason.NO_INITIAL_STOP: "最初のストップロスの記録が無い",
    RUnavailableReason.NON_POSITIVE_RISK: "最初のストップロスが入場価格と同じか不利な側に無い",
}


def _trade_diagnostics_absent(inputs: _Inputs) -> str | None:
    """取引の診断を出さない理由（D44 §6.2 の E10・E6、決定 D44-7）。出すなら `None`。"""
    if inputs.stopped:
        return (
            "この版には取引の診断が無い（実行が途中で止まった。結末記録の無い成果物は表示しない。"
            "D44 §6.2）"
        )
    if inputs.trade_diagnostics is None:
        return (
            "この版の run には取引の診断が無い（取引の診断の実装より前に実行した版。過去の版は"
            "作り直さない。D44 §8.1、決定 D44-7）"
        )
    return None


def _r_reasons(report: TradeDiagnosticsReport) -> str:
    counts = Counter(row.r_unavailable for row in report.trades if row.r_unavailable is not None)
    if not counts:
        return ""
    return (
        "（"
        + "、".join(
            f"{_R_UNAVAILABLE_NAMES[reason]} {counts[reason]} 件"
            for reason in RUnavailableReason
            if counts[reason]
        )
        + "）"
    )


def _cost_premise_note(found: _SpreadTableRuns) -> str:
    """費用の前と後の損益の表に添える、費用の前提の文（D48 第9.6節の決定 1 と仮決定 e）。"""
    if found.table_runs == 0:
        return "費用はペアごとの固定値で、時間帯で変わる費用は入っていない"
    note = (
        "スプレッドは時刻と曜日で変わる幅の表の値（仮定付き）。スリッページはペアごとの固定値、"
        "手数料は全ペア共通の固定値"
    )
    return note + "。固定の幅の実行も混ざっている" if found.fixed_runs else note


def _trade_diagnostics_lines(inputs: _Inputs, *, candidate_ran: bool = True) -> list[str]:
    """順9 の小見出し「取引の診断（判定に使わない）」の本文（D44 §3.3 の 1・§5.3・§6.1）。

    保存済みの成果物を写すだけで、計算し直さない（D44 §6.1）。`candidate_ran` は候補の組も
    実行した版か（偽なら、もう 1 つの組の表に触れない。D68 §3.3）。
    """
    lines = [_TRADE_DIAGNOSTICS_NOTE + "。", ""]
    absent = _trade_diagnostics_absent(inputs)
    if absent is not None:
        lines.append(absent)
        return lines
    report = inputs.trade_diagnostics
    if isinstance(report, str):
        lines.append(f"取引の診断の成果物を表示できない: {report}")
        return lines
    if report is None:  # pragma: no cover - 上の `_trade_diagnostics_absent` で返した
        return lines
    if report.status is TradeDiagnosticsStatus.UNAVAILABLE:
        lines.append(f"- 取引の診断を出せない: {report.reason}（判定は変わらない。D44 §6.2）")
        return lines
    costs = report.costs
    if costs is None:  # pragma: no cover - AVAILABLE の成果物は項目 1 の表を持つ
        return lines
    folds = "、".join(str(fold) for fold in report.folds) if report.folds else "なし"
    lines.extend(
        [
            f"- 対象: fold {folds} の選ばれた試行の、検証区間の run の完了取引"
            f" {costs.trade_count} 件（選ばれた試行が無い fold と、評価が完了していない run は"
            "数えない）",
            "- 単位: R = その取引の入場のときの、入場価格から最初のストップロスまでの損失の見込みの"
            "額（円）。損益を「最初に取ったリスクの何倍か」でそろえる",
            f"- R が決まらない取引: {costs.trade_count - costs.r_count} 件{_r_reasons(report)}。"
            "R の列から外す（0 や平均で埋めない）",
            f"- 診断の版: {report.diagnostics_version}（件数の下限などの決まりの値の版）",
            f"- 件数の守り: 件数が {MIN_SEGMENT_TRADES} 件未満の区分は、平均・割合・合計・中央値を"
            f"出さず「{_FEW_TRADES}」とだけ書く（決定 D44-4）",
            "",
            "##### 1. 費用の前と後の損益",
            "",
        ]
    )

    def total_text(row_total: Money | None) -> str:
        if not costs.totals_shown:
            return _FEW_TRADES
        return "値なし" if row_total is None else _money_text(row_total.amount)

    def mean_text(value: Decimal | None) -> str:
        if not costs.r_values_shown:
            return _FEW_TRADES
        return "値なし" if value is None else _fixed(value)

    lines.extend(
        _table(
            ["列", "合計（円）", "1 件あたり平均（R）"],
            [
                [_COST_ROW_NAMES[row.kind], total_text(row.total), mean_text(row.mean_r)]
                for row in costs.rows
            ],
        )
    )
    lines.append("")
    lines.append(f"- 費用の前は勝ちで、費用の後は負けになった取引: {costs.flipped_count} 件")
    lines.append(
        "- 費用（手数料＋スプレッド＋スリッページ）の 1 件あたりの中央値: "
        + (
            f"{_fixed(costs.cost_median_r)} R"
            if costs.r_values_shown and costs.cost_median_r is not None
            else _FEW_TRADES
        )
    )
    lines.append(
        f"- 費用の列の記録が無い取引: {costs.cost_missing_count} 件（記録の無い列は 0 として"
        "足した）"
    )
    if costs.swap_unmodeled_count:
        lines.append(
            f"- スワップを計上しない run の取引: {costs.swap_unmodeled_count} 件（スワップの行には"
            " 0 として足した）"
        )
    # 幅の表を使った版は、費用の前提の文を替え（D48 第9.6節の決定 1）、説明の文の幅を「その 1 分足の
    # 時刻のマスの幅」と書く（D50 第8.1節。実装 PR 4 の確認ページ 1 回目の軽い確認）。固定の幅の
    # 版の文は変えない。
    spread_runs = _spread_table_runs(inputs)
    table = spread_runs.table_runs > 0
    lines.append(
        "- 各行は損益への寄与（費用は負、受け取ったスワップは正）で、上の 5 行の和が費用の後の"
        f"損益。{_cost_premise_note(spread_runs)}"
    )
    lines.extend(_excursion_lines(report.excursions, table=table))
    lines.extend(_segment_and_funnel_lines(report, candidate_ran=candidate_ran))
    lines.extend(_width_lines(report.widths, missing_old=report.schema_version < 4))
    return lines


# --- 項目 2・3・4（最大含み益・最大含み損・入場の後の値動き。D44 §3.3 の 2・3・4。実装 PR 2）---

_GROUP_NAMES: Final[Mapping[ExcursionGroup, str]] = {
    ExcursionGroup.ALL: "全取引",
    ExcursionGroup.WIN: "勝ち",
    ExcursionGroup.LOSS: "負け",
}

_PERCENT_QUANTUM: Final = decimal_from_str("0.1")


def _percent(value: Decimal) -> str:
    """割合（0〜1）を百分率の文字列にする（表示の丸め。小数第 1 位、保存値は変えない）。"""
    with localcontext(kernel_context()):
        shown = (value * 100).quantize(_PERCENT_QUANTUM, rounding=ROUND_HALF_EVEN)
    return f"{format(shown, 'f')}%"


def _horizon_name(minutes: int) -> str:
    if minutes % 60:
        return f"{minutes} 分"
    return f"{minutes // 60} 時間"


def _guarded(shown: bool, value: Decimal | None, render: Callable[[Decimal], str] = _fixed) -> str:
    if not shown:
        return _FEW_TRADES
    return "値なし" if value is None else render(value)


def _segment_cells(segment: ExcursionSegment) -> list[object]:
    shown = segment.r_values_shown
    mfe = segment.mfe_shares or ()
    mae = segment.mae_shares or ()
    return [
        _GROUP_NAMES[segment.group],
        segment.trade_count,
        _guarded(shown, segment.mfe_median_r),
        *(
            _guarded(shown, mfe[index] if index < len(mfe) else None, _percent)
            for index in range(len(MFE_THRESHOLDS_R))
        ),
        _guarded(shown, segment.mae_median_r),
        *(
            _guarded(shown, mae[index] if index < len(mae) else None, _percent)
            for index in range(len(MAE_THRESHOLDS_R))
        ),
        _guarded(segment.pips_shown, segment.mfe_median_pips),
        _guarded(segment.pips_shown, segment.mae_median_pips),
    ]


def _post_entry_cells(row: PostEntrySegment) -> list[object]:
    return [
        _horizon_name(row.horizon_minutes),
        _GROUP_NAMES[row.group],
        row.measured_count,
        row.past_run_end_count,
        row.no_record_count,
        _guarded(row.r_values_shown, row.mean_r),
        _guarded(row.r_values_shown, row.median_r),
        _guarded(row.counts_shown, row.median_pips),
        _guarded(row.counts_shown, row.favorable_share, _percent),
    ]


def _excursion_lines(excursions: ExcursionDiagnostics | None, *, table: bool = False) -> list[str]:
    """項目 2・3・4 の表（D44 §3.3 の 2・3・4、見本 `D44_mockup/diagnostics_sample.html`）。

    保存済みの成果物を写すだけで、計算し直さない（D44 §6.1）。形式の版 1 の成果物（実装 PR 2 より
    前の版）は「無い」と出す。
    """
    lines = ["", "##### 2・3. 最大含み益（MFE）と最大含み損（MAE）", ""]
    if excursions is None:
        lines.append(
            "- この版の取引の診断には、最大含み益・最大含み損・入場の後の値動きが無い（取引の診断の"
            "実装 PR 2 より前に実行した版。過去の版は作り直さない。決定 D44-7）"
        )
        return lines
    tables = excursions.tables
    if excursions.status is ExcursionStatus.UNAVAILABLE or tables is None:
        lines.append(
            f"- 最大含み益・最大含み損・入場の後の値動きを出せない: {excursions.reason}（判定は"
            "変わらない。D44 §6.2）"
        )
        return lines
    spread = "その 1 分足の時刻のマスの幅（時刻で変わる幅の表）" if table else "提示価格の幅"
    lines.extend(
        [
            f"決済する側の価格（買いは bid、売りは bid に{spread}を足した ask）で、入場の分足"
            "から決済の分足の 1 つ前までと、決済の約定の価格で測る。MFE は保有中に一番有利だった"
            "値、MAE は一番不利だった値（不利な向きを正）と入場価格の差を、その取引の価格の R（入場"
            "価格と最初のストップロスの差）の倍数にしたもの。",
            "",
            f"- R が決まる取引: {tables.r_count} 件（R の列は R が決まる取引だけで数える。pips の"
            "列は区分の全取引で数える）",
            f"- 保有中に記録の無い 1 分足がある取引: {tables.unrecorded_trade_count} 件（記録の無い"
            "分は飛ばした。足を作らない）",
            f"- 決済の分足が 1 本に決まらない取引: {tables.exit_undetermined_count} 件（決済の足の"
            "区間の前までと決済の価格で測った）",
        ]
    )
    if tables.break_even_count:
        lines.append(
            f"- 取引損益が 0 の取引: {tables.break_even_count} 件（勝ち・負けの行に入れない）"
        )
    lines.append("")
    lines.extend(
        _table(
            [
                "区分",
                "件数",
                "MFE の中央値（R）",
                *(f"MFE ≥ {_fixed(item)} R" for item in MFE_THRESHOLDS_R),
                "MAE の中央値（R）",
                *(f"MAE ≥ {_fixed(item)} R" for item in MAE_THRESHOLDS_R),
                "MFE の中央値（pips）",
                "MAE の中央値（pips）",
            ],
            [_segment_cells(segment) for segment in tables.segments],
        )
    )
    lines.append("")
    share = (
        f"負けの {_percent(tables.mfe_reached_loss_share)}"
        if tables.mfe_reached_loss_share is not None
        else f"負けに対する割合は{_FEW_TRADES}ので出さない"
    )
    lines.append(
        f"- MFE が {_fixed(MFE_LOSS_THRESHOLD_R)} R 以上に届いたのに負けた取引:"
        f" {tables.mfe_reached_loss_count} 件（{share}。R が決まる負けの取引から数える）"
    )
    lines.extend(
        [
            "",
            "##### 4. 入場の後の値動き（取引の向きに符号をそろえた値）",
            "",
            "入場の約定の時刻から各時点までに公開済みの最後の 1 分足の終値（決済する側の価格）と"
            "入場価格の差。正が有利な向き。決済の後も測る（出口と切り離して入場だけを見る）。",
            "時点が run の区間の終わりを越える取引は「測れない（区間の終わり）」、その時点までに"
            "入場の後の 1 分足が公開されていない取引は「測れない（記録が無い）」として件数だけ"
            "数える。",
            "",
        ]
    )
    lines.extend(
        _table(
            [
                "時点",
                "区分",
                "測れた件数",
                "測れない（区間の終わり）",
                "測れない（記録が無い）",
                "平均（R）",
                "中央値（R）",
                "中央値（pips）",
                "有利な向きに動いた割合",
            ],
            [_post_entry_cells(row) for row in tables.post_entry],
        )
    )
    return lines


# --- 項目 5〜9（区分ごとの損益と通過件数。D44 §3.3 の 5〜9・§5.3。実装 PR 3）--------------------

_SESSION_NAMES: Final[Mapping[str, str]] = {
    TradingSession.TOKYO.value: "東京（9:00〜15:00 東京時刻）",
    TradingSession.LONDON.value: "ロンドン（8:00〜16:30 ロンドン時刻。重なりを除く）",
    TradingSession.LONDON_NEW_YORK.value: "ロンドン・ニューヨークの重なり",
    TradingSession.NEW_YORK.value: "ニューヨーク（8:00〜17:00 ニューヨーク時刻。重なりを除く）",
    TradingSession.OTHER.value: "どれにも入らない",
}

_CLOSE_CAUSE_NAMES: Final[Mapping[str, str]] = {
    CloseCause.STOP_LOSS.value: "ストップロス",
    CloseCause.TAKE_PROFIT.value: "利確",
    CloseCause.STRATEGY_EXIT.value: "戦略の出口",
    CloseCause.EMERGENCY.value: "緊急",
    NOT_RECORDED_CAUSE: "原因の記録なし",
}

_SIDE_NAMES: Final[Mapping[str, str]] = {
    OrderSide.BUY.value: "買い",
    OrderSide.SELL.value: "売り",
}

_WEEKDAY_NAMES: Final[Mapping[str, str]] = {
    TradingWeekday.MONDAY.value: "月",
    TradingWeekday.TUESDAY.value: "火",
    TradingWeekday.WEDNESDAY.value: "水",
    TradingWeekday.THURSDAY.value: "木",
    TradingWeekday.FRIDAY.value: "金",
    TradingWeekday.SATURDAY.value: "土",
    TradingWeekday.SUNDAY.value: "日",
}

#: 0 件なら行を出さない区分（どの戦略にもある区分ではないもの。表には 0 件の行として持つ）。
_HIDDEN_WHEN_EMPTY: Final[frozenset[str]] = frozenset(
    {NOT_RECORDED_CAUSE, TradingWeekday.SATURDAY.value, TradingWeekday.SUNDAY.value}
)

#: 切り口ごとの見出し・列の名前・区分の表示名。
_SEGMENT_HEADINGS: Final[Mapping[SegmentKind, tuple[str, str, Mapping[str, str]]]] = {
    SegmentKind.SESSION: (
        "5. 時間帯ごとの損益（入場の時刻。各市場の現地時刻の窓。夏時間に従う）",
        "時間帯",
        _SESSION_NAMES,
    ),
    SegmentKind.CLOSE_CAUSE: ("6. 決済の理由ごとの損益", "決済の理由", _CLOSE_CAUSE_NAMES),
    SegmentKind.SIDE: ("7. 売買の向きごとの損益", "向き", _SIDE_NAMES),
    SegmentKind.WEEKDAY: (
        "9. 曜日ごとの損益（入場の取引日。取引日はニューヨーク 17 時で区切り、終わりの日の曜日で"
        "呼ぶ）",
        "曜日",
        _WEEKDAY_NAMES,
    ),
}

_TERMINAL_NAMES: Final[Mapping[str, str]] = {
    "RUN_END": "run の終わり",
    "EXPIRED": "期限切れ",
    "MARKET_STATE_INVALIDATED": "市場の状態で無効",
    "SUPERSEDED": "新しい機会に置き換えられた",
    "CLOSED_BY_ORDER_ACCEPTANCE": "ほかの機会の注文の受付で閉じた",
    "CONCURRENCY_LIMIT_REACHED": "同時に持てる機会の上限",
    "ORDER_ATTEMPT_REJECTED": "注文が受付の前に拒否された",
    ACCEPTED_KEY: "注文が受け付けられた",
}

_ADMISSION_NAMES: Final[Mapping[str, str]] = {
    "RISK": "リスク",
    "NO_CANDIDATE": "候補なし",
    "RUN_END": "run の終わり",
    "DATA_ERROR": "データの誤り",
    "CARRY_NOT_ALLOWED": "週末の持ち越しの禁止",
    "PROTECTION_INVALID": "保護（ストップロス）の不正",
}

_REQUEST_NAMES: Final[Mapping[str, str]] = {
    EVALUATED_KEY: "評価した",
    "SKIPPED": "見送り（入力の不足）",
    "FAILED": "失敗",
    "WAITING": "待機のまま",
    "SUPERSEDED": "追い越し",
}


def _named(names: Mapping[str, str], key: str) -> str:
    return names.get(key, key)


def _holding_text(seconds: Decimal) -> str:
    """保有の中央値（秒）を日・時間・分の表記にする（表示だけの変換。保存値は変えない）。"""
    with localcontext(kernel_context()):
        micro = int((seconds * 1_000_000).to_integral_value(rounding=ROUND_HALF_EVEN))
    return _days(timedelta(microseconds=micro))


def _segmented_cells(row: SegmentRow, names: Mapping[str, str]) -> list[object]:
    """区分の表の 1 行（4 つの表で同じ列。D44 §3.3 の共通の列、D44 §0.7 の 5）。"""
    return [
        _named(names, row.key),
        row.trade_count,
        _guarded(
            row.counts_shown,
            None if row.total is None else row.total.amount,
            _money_text,
        ),
        _guarded(row.r_values_shown, row.mean_r),
        _guarded(row.counts_shown, row.win_rate, _percent),
        _guarded(row.counts_shown, row.median_holding_seconds, _holding_text),
    ]


def _segment_header(label: str) -> list[str]:
    return [label, "件数", "合計（円）", "平均（R）", "勝率", "保有時間の中央値"]


def _segment_table_lines(table: SegmentTable) -> tuple[list[str], int]:
    """1 つの切り口の表の行と、並べた区分の数。"""
    heading, label, names = _SEGMENT_HEADINGS[table.kind]
    shown = [row for row in table.rows if row.trade_count or row.key not in _HIDDEN_WHEN_EMPTY]
    lines = ["", f"##### {heading}", ""]
    lines.extend(
        _table(
            _segment_header(label),
            [_segmented_cells(row, names) for row in shown],
        )
    )
    return lines, len(shown)


def _segment_missing(report: TradeDiagnosticsReport) -> str | None:
    segments = report.segments
    if segments is None:
        return (
            "- この版の取引の診断には、区分ごとの損益と通過件数の表が無い（取引の診断の実装 PR 3"
            " より前に実行した版。過去の版は作り直さない。決定 D44-7）"
        )
    if segments.status is SegmentStatus.UNAVAILABLE or segments.tables is None:
        return f"- 区分ごとの損益を出せない: {segments.reason}（判定は変わらない。D44 §6.2）"
    return None


def _segment_and_funnel_lines(report: TradeDiagnosticsReport, *, candidate_ran: bool) -> list[str]:
    """項目 5・6・7・8・9 の表（D44 §3.3 の 5〜9・§5.3。見本は `D44_mockup/`）。

    保存済みの成果物を写すだけで、計算し直さない（D44 §6.1）。区分の表の下に、並べた区分の数を
    書く（D44 §5.3）。
    """
    missing = _segment_missing(report)
    tables = (
        {}
        if missing is not None or report.segments is None
        else {table.kind: table for table in report.segments.tables or ()}
    )
    lines: list[str] = []
    counted: dict[SegmentKind, int] = {}
    for kind in (SegmentKind.SESSION, SegmentKind.CLOSE_CAUSE, SegmentKind.SIDE):
        if missing is not None:
            lines.extend(["", f"##### {_SEGMENT_HEADINGS[kind][0]}", "", missing])
            continue
        if kind is SegmentKind.SESSION:
            lines.extend(
                [
                    "",
                    "区分ごとの表は、取引の表の入場の時刻・決済の理由・向きで取引を分ける。平均"
                    "（R）は区分の R が決まる取引で、合計（円）・勝率・保有時間の中央値は区分の"
                    "全取引で数える。勝率の分母には損益 0 の取引も入る。保有時間は入場から決済"
                    "まで。",
                ]
            )
        found, count = _segment_table_lines(tables[kind])
        lines.extend(found)
        counted[kind] = count
    lines.extend(_funnel_lines(report.funnel, missing_old=report.segments is None))
    if missing is not None:
        lines.extend(["", f"##### {_SEGMENT_HEADINGS[SegmentKind.WEEKDAY][0]}", "", missing])
        return lines
    found, count = _segment_table_lines(tables[SegmentKind.WEEKDAY])
    lines.extend(found)
    counted[SegmentKind.WEEKDAY] = count
    total = sum(counted.values())
    other = "もう 1 つの組にも同じ表がある。" if candidate_ran else ""
    lines.extend(
        [
            "",
            f"- この組の表 5・6・7・9 に並べた区分は計 {total} 個（時間帯"
            f" {counted[SegmentKind.SESSION]}・決済の理由 {counted[SegmentKind.CLOSE_CAUSE]}・向き"
            f" {counted[SegmentKind.SIDE]}・曜日 {counted[SegmentKind.WEEKDAY]}）。{other}"
            "区分が多いほど、たまたま良い・悪い区分が 1 つ以上見つかりやすい。"
            "偶然かどうかは研究期間の中では決められず、封印した期間の最終検証で初めて分かる（D44"
            " §5.3・§5.4）",
        ]
    )
    return lines


def _key_list(values: Sequence[KeyCount], names: Mapping[str, str], skip: str = "") -> str:
    return "・".join(
        f"{_named(names, item.key)} {item.count}" for item in values if item.key != skip
    )


def _difference(upper: int, lower: int) -> str:
    if upper < lower:
        return f"{upper - lower}（前の段より多い。数え方の違い）"
    return str(upper - lower)


def _funnel_lines(funnel: FunnelDiagnostics | None, *, missing_old: bool) -> list[str]:
    """項目 8 の表（D44 §3.3 の 8、仮置き 14）。"""
    lines = ["", "##### 8. 取引機会から約定までの通過件数（組の検証区間の run の和）", ""]
    if funnel is None:
        lines.append(
            "- この版の取引の診断には、通過件数の表が無い（取引の診断の実装 PR 3 より前に"
            "実行した版。過去の版は作り直さない。決定 D44-7）"
            if missing_old
            else "- 通過件数が無い"
        )
        return lines
    if funnel.status is FunnelStatus.UNAVAILABLE:
        lines.append(f"- 通過件数を出せない: {funnel.reason}（判定は変わらない。D44 §6.2）")
        return lines
    rejected = _count_of(funnel.opportunity_terminals, REJECTED_ATTEMPT_KEY)
    lines.extend(
        [
            f"足し合わせた run: {funnel.run_count} 本（項目 1 と同じ run）。件数だけの表で、件数の"
            "守りは当てない。",
            "",
        ]
    )
    lines.extend(
        _table(
            ["段", "件数", "次の段へ進まなかった件数と理由"],
            [
                [
                    "評価された回数",
                    funnel.evaluated,
                    "（1 回の評価が作る取引機会の数は決まっていないので、差は出さない）",
                ],
                [
                    "取引機会ができた",
                    funnel.opportunities,
                    _key_list(funnel.opportunity_terminals, _TERMINAL_NAMES, skip=ACCEPTED_KEY),
                ],
                [
                    "注文が受け付けられた",
                    funnel.accepted,
                    "受け付けられたが約定しなかった（期限切れ・run の終わりなど） "
                    + _difference(funnel.accepted, funnel.filled_entries),
                ],
                [
                    "約定した",
                    funnel.filled_entries,
                    "完了取引にならなかった（run の終わりで未決済の建玉など） "
                    + _difference(funnel.filled_entries, funnel.closed_trades),
                ],
                ["完了取引", funnel.closed_trades, ""],
            ],
        )
    )
    lines.extend(
        [
            "",
            "- 評価の要求ごとの最後の結果: " + _key_list(funnel.request_outcomes, _REQUEST_NAMES),
            f"- 注文が受付の前に拒否された機会（{rejected} 件）の、入場の注文の受付の前の拒否の理由"
            "（注文の試みごとに数える）: " + _key_list(funnel.entry_rejections, _ADMISSION_NAMES),
        ]
    )
    lines.extend(_condition_lines(funnel.conditions))
    return lines


def _count_of(values: Sequence[KeyCount], key: str) -> int:
    return sum(item.count for item in values if item.key == key)


def _condition_lines(conditions: ConditionCounts | None) -> list[str]:
    """部品の条件ごとの「満たした回数」（仮置き 14）。"""
    lines = [
        "",
        "部品の条件ごとの「満たした回数」（判断履歴の部品の出力のうち、条件の成否の出力を数え直した"
        "もの。評価の回数は、その条件が評価された回数）:",
        "",
    ]
    if conditions is None or conditions.status is FunnelStatus.UNAVAILABLE:
        reason = "記録が無い" if conditions is None else conditions.reason
        lines.append(f"- 条件ごとの回数を出せない: {reason}")
        return lines
    if not conditions.rows:
        lines.append("- 条件の成否を出力する部品が無い")
        return lines
    lines.extend(
        _table(
            ["条件（部品の使用箇所.出力の名前）", "評価の回数", "満たした回数", "満たした割合"],
            [
                [
                    _code(row.condition),
                    row.evaluated,
                    row.satisfied,
                    _guarded(row.satisfied_share is not None, row.satisfied_share, _percent)
                    if row.evaluated >= MIN_SEGMENT_TRADES
                    else _FEW_TRADES,
                ]
                for row in conditions.rows
            ],
        )
    )
    return lines


# --- 項目 10（ストップロスと利確の幅の近似。D44 §3.3 の 10。実装 PR 4）---------------------------

#: 項目 10 の表の下に必ず出す、近似の限界（D44 §3.3 の 10 の方針 5 と、実装 PR 4 の前の人間の
#: 決定 2026-12-17 の注記: 換算の率の差・建玉の丸めなど・決済の分足の中だけで届いた可能性）。
_WIDTH_LIMITS: Final[tuple[str, ...]] = (
    "後の取引との重なり（早く決済していれば、次の取引機会に入れた可能性）を入れていない",
    "複利（残高の変化）を入れていない。1 R の円の額はどの行でも実際の取引と同じとして数えた",
    "戦略の出口の動きの変化（例: R で決める追従ストップの位置）を入れていない。幅を変えると"
    "戦略の出口の動きも変わりうる",
    "換算の率の差を入れていない（決済の通貨が円でない通貨ペアでは、1 R の円の額は入場のときの"
    "率、費用とスワップは約定と付与のときの率で記録されている。すべて R にして計算した）",
    "建玉の丸め・上限・証拠金の制約を入れていない（ストップロスを k 倍の距離に狭めた行は、建玉を"
    "そのまま 1/k 倍とした）",
    "決済の分足の中だけで新しい水準に届いた可能性を見ていない（決済の分足の高値・安値は、決済の"
    "後の値動きを含むので読まない）",
)


def _width_condition_name(condition: WidthCondition | None) -> str:
    if condition is None:
        return "実際の損益（今のまま）"
    kind, value = condition_setting(condition)
    if kind is LevelKind.STOP_LOSS:
        return f"ストップロスを {_fixed(value)} 倍の距離に狭める"
    return f"利確を入場から {_fixed(value)} R に置く"


def _width_cells(row: WidthRow) -> list[object]:
    actual = row.condition is None
    if not row.enough_trades:
        values: list[object] = [_FEW_TRADES, _FEW_TRADES]
    elif row.unapproximable_count:
        shown = f"近似できない取引がある（{row.unapproximable_count} 件）ので出さない"
        values = [shown, shown]
    else:
        values = [
            "値なし" if row.total_r is None else _fixed(row.total_r),
            "値なし" if row.mean_r is None else _fixed(row.mean_r),
        ]
    return [
        _width_condition_name(row.condition),
        row.trade_count,
        row.r_count,
        "—" if actual else row.touched_count,
        "—" if actual else row.unapproximable_count,
        *values,
    ]


def _width_lines(widths: WidthDiagnostics | None, *, missing_old: bool) -> list[str]:
    """項目 10 の表（D44 §3.3 の 10、§9.1 の人間の決定）。保存済みの成果物を写すだけ。

    形式の版 1〜3 の成果物（実装 PR 4 より前の版）は「無い」と出す。表を出すときは、近似の限界の
    注記を必ず出す（方針 5）。
    """
    lines = [
        "",
        "##### 10. ストップロスと利確の幅の近似（狭める向きだけ。再実行の代わりではない）",
        "",
    ]
    if widths is None:
        lines.append(
            "- この版の取引の診断には、幅の近似の表が無い（取引の診断の実装 PR 4 より前に"
            "実行した版。過去の版は作り直さない。決定 D44-7）"
            if missing_old
            else "- 幅の近似が無い"
        )
        return lines
    if widths.status is WidthStatus.UNAVAILABLE or widths.rows is None:
        lines.append(f"- 幅の近似を出せない: {widths.reason}（判定は変わらない。D44 §6.2）")
        return lines
    lines.extend(
        [
            "実際に起きた取引について、ストップロスを今より近くに置いた場合と、利確を入場から近くに"
            "置いた場合に、損益が R の何倍に変わったかを、保有中の 1 分足から近似した表。1 行で"
            "変える幅は 1 つだけで、広げる向きは作らない。**値を選ぶためではなく、どちらの向きに"
            "動かすと良さそうかの材料**で、値は格子の軸（4〜6 試行）で試す。判定には使わない。",
            "",
            "- 「ストップロスを狭める」は、エントリーの時点で最初からストップロスを近くに置いた"
            "場合のこと（保有中にストップロスを動かすトレーリングの話ではない）。1 回のリスク額"
            "（1 R）は同じなので、建玉はその分大きくなる",
            "- 触れの判定: 保有中の 1 分足（入場の分足から決済の分足の 1 つ前まで）を入場から順に"
            "見て、決済する側の価格（買いは bid、売りは ask）が新しい水準に届いたら、その水準で決済"
            "したとみなす。始値が新しいストップロスを越えて始まった分足（窓開け）は始値で、利確を"
            "越えて始まった分足は水準で決済したとみなす（エンジンと同じ向き）。同じ分足で"
            "ストップロスと利確の両方に触れたらストップロスが先",
            "- 保有中に届かず、実際の決済の価格が新しい水準を越えていれば、決済の分足で届いたと"
            "みなして水準で決済する（決済の分足の始値が新しいストップロスを越えていれば始値）。"
            "届かなかった取引は実際の決済のまま",
            "- 近似できない取引: 利確（または決済の原因の記録なし）で決済した取引に、実際の決済の"
            "価格より遠い利確を当てる行（決済の後の値動きを読まないと分からない）。値で埋めない",
            "- 損益は R で数える。ストップロスを k 倍の距離に狭めた行は建玉を 1/k 倍とし、損益・"
            "費用・スワップも 1/k 倍になる（1 R の円の額は同じ。新しいストップロスに触れなかった"
            "取引も、決済の価格と時刻は実際のまま、建玉に合わせて数える）。新しい水準で決済した"
            "取引からは、"
            "価格に入っていない費用（実際の記録の決済のスリッページと、入場と決済の手数料）だけを"
            "引き、スワップは新しい決済までの付与だけを足す",
            "- R が決まらない取引は近似しない（件数だけ）。R が決まる取引が"
            f" {MIN_SEGMENT_TRADES} 件未満の行と、近似できない取引が 1 件でもある行は、合計と"
            "平均を出さない",
            "",
        ]
    )
    lines.extend(
        _table(
            [
                "条件",
                "取引の件数",
                "R が決まる件数",
                "新しい水準に触れた件数",
                "近似できない件数",
                "合計（R）",
                "平均（R）",
            ],
            [_width_cells(row) for row in widths.rows],
        )
    )
    lines.extend(["", "近似の限界（この表が入れていないこと）:"])
    lines.extend(f"- {item}" for item in _WIDTH_LIMITS)
    lines.append("- **再実行の代わりではない**")
    return lines


def _trade_diagnostics_of(
    directory: Path,
    outcome: ExperimentOutcome | None,
    variant: Variant,
    roots: tuple[Path, ...],
) -> TradeDiagnosticsReport | str | None:
    """組の取引の診断の成果物を読み、結末記録のダイジェストと照合する（D44 §6.1・§6.2）。

    結末記録にダイジェストが無く成果物も無ければ `None`（取引の診断の実装より前の版。決定 D44-7）。
    読めない・ダイジェストが無い・一致しないときは理由（局面の成果物と同じ扱い。判定の節は結末記録
    から作るので変わらない）。結末記録が無い（途中で止まった）版の成果物は信じない（D44 §6.2 の
    S1 × E6。呼び出し側は表示しない）。
    """
    recorded = (
        {} if outcome is None else {item.variant: item.digest for item in outcome.trade_diagnostics}
    )
    expected = recorded.get(variant)
    try:
        report = read_trade_diagnostics(directory, variant)
    except KernelValueError as exc:
        return f"取引の診断の成果物を読めない（{_scrub(str(exc), roots)}）"
    if report is None:
        return None if expected is None else "取引の診断の成果物が無い"
    if outcome is None:
        return None
    if expected is None:
        return "結末記録に取引の診断の成果物のダイジェストが無い"
    if trade_diagnostics_digest(report) != expected:
        return "取引の診断の成果物が結末記録のダイジェストと一致しない（成果物が書き換わった）"
    return report


def _baseline_comparison_of(
    directory: Path,
    outcome: ExperimentOutcome | None,
    variant: Variant,
    roots: tuple[Path, ...],
) -> BaselineComparisonReport | str | None:
    """組の基準との比べの成果物を読み、結末記録のダイジェストと照合する（D45 §7.1）。

    結末記録にダイジェストが無く成果物も無ければ `None`（基準との比べの実装より前の版か、基準の
    実験そのもの。仮置き 16 の決定）。読めない・ダイジェストが無い・一致しないときは理由（取引の
    診断の成果物と同じ扱い。判定の節は結末記録から作るので変わらない）。結末記録が無い（途中で
    止まった）版の成果物は信じない。
    """
    recorded = (
        {}
        if outcome is None
        else {item.variant: item.digest for item in outcome.baseline_comparison}
    )
    expected = recorded.get(variant)
    try:
        report = read_baseline_comparison(directory, variant)
    except KernelValueError as exc:
        return f"基準との比べの成果物を読めない（{_scrub(str(exc), roots)}）"
    if report is None:
        return None if expected is None else "基準との比べの成果物が無い"
    if outcome is None:
        return None
    if expected is None:
        return "結末記録に基準との比べの成果物のダイジェストが無い"
    if baseline_comparison_digest(report) != expected:
        return "基準との比べの成果物が結末記録のダイジェストと一致しない（成果物が書き換わった）"
    return report


# --- 順9 診断の小見出し「段の比較」（D45 §4.6・§7.1・§21。実装 B-3）------------------------------


def _stage_table_of(
    directory: Path,
    root: Path,
    outcome: ExperimentOutcome | None,
    variant: Variant,
    calendar: TradingCalendar | None,
    read_ledger: Callable[[], TrialLedgerContents | TrialLedgerReadFailure],
    sources: Callable[[], StageTableSources] | None,
    roots: tuple[Path, ...],
) -> CheckedStageTable | str | None:
    """組の段の比較の表を読み、段の結果・試行台帳・事前登録の記録と照らす（D45 §21）。

    表が無ければ `None`。読めない・照らせない・一致しないときは理由（表は出さない。判定の節は結末
    記録から作るので変わらない）。
    """
    if outcome is None or not (directory / STAGES_DIRECTORY).is_dir():
        return None
    try:
        card = read_stage_card(root, directory)
        if card is None or not has_stage_table(card, variant):
            return None
        contents = read_ledger()
        if isinstance(contents, TrialLedgerReadFailure):
            return f"試行台帳を読めないので照合できない（{contents.kind.value}）"
        if sources is None:
            return "このレポートは事前登録の記録を読まずに作ったので照合できない"
        return checked_stage_table(
            card, variant, lines=contents.lines, calendar=calendar, sources=sources()
        )
    except KernelValueError as exc:
        return f"段の結果か記録と一致しない（{_scrub(str(exc), roots)}）"


_STAGE_NOTE: Final = (
    "カードの戦略から入る条件だけを減らした戦略（段）を、カードと同じ期間・同じ費用で実行して並べた"
    "表で、判定には使わない（D45 §4.8、決定 D45-8）。差は「その行 − 1 つ前の段」"
)
_CELL_MISSING_NAMES: Final[Mapping[str, str]] = {
    CellMissing.FEW_TRADES.value: _FEW_TRADES,
    CellMissing.FIRST_ROW.value: "―",
    CellMissing.PREVIOUS_MISSING.value: "値なし（前の段の値が無い）",
    CellMissing.DIAGNOSTICS_UNAVAILABLE.value: "値なし（取引の診断を出せない）",
    CellMissing.UNREADABLE.value: "値なし（計算の詳細を読めない）",
}
_UNAVAILABLE_NAMES: Final[Mapping[str, str]] = {
    StageRefusalReason.CARD_PATH_NOT_FINISHED.value: "最初の版の経路が終わっていない",
    StageRefusalReason.CARD_POST_RUN_CHECK_FAILED.value: "最初の版の事後検査が不合格",
    StageRefusalReason.SELECTION_RECORDS_DIFFER.value: (
        "最初の版の結末の記録と選定の記録が違うか、選定の記録が足りない"
    ),
    StageRefusalReason.NOTHING_SELECTED.value: "どの期間でも設定を選べなかった",
    StageRefusalReason.PROGRAM_DIFFERS.value: "環境が違う",
    StageRefusalReason.CARD_NOT_REBUILT.value: (
        "今のプログラムで組み立て直したカードの設定が、最初の版の記録票と違う"
    ),
    StageRefusalReason.CARD_RERUN_MISSING.value: "カードの行をまだ実行し直していない",
    StageRefusalReason.CARD_RERUN_FAILED.value: "実行し直したカードの行が出せない",
    StageRefusalReason.CARD_RERUN_NOT_RECORDED.value: (
        "実行し直したカードの行に合う終わりの行が、試行台帳に無い"
    ),
    UnavailableReason.CALCULATION_FAILED.value: "計算が失敗した",
    UnavailableReason.STOPPED_MIDWAY.value: "計算が途中で止まった",
    UnavailableReason.RESULT_NOT_RECORDED.value: (
        "結果のファイルに合う終わりの行が、試行台帳に無い"
    ),
    UnavailableReason.TURNED_OFF.value: "段の自動の起動を、設定で止めている",
    UnavailableReason.LAUNCH_HALTED.value: "段の失敗が続いたので、段の起動を止めている",
    UnavailableReason.PROGRAM_UNAVAILABLE.value: "最初の版と同じプログラムで段を実行できない",
    UnavailableReason.TOOL_FAILED.value: "ツールの失敗で、段の結果が無い",
}
_DIAGNOSTIC_COLUMN_NAMES: Final[Mapping[DiagnosticColumn, str]] = {
    DiagnosticColumn.BEFORE_COSTS: "費用の前の平均（R）",
    DiagnosticColumn.AFTER_COSTS: "費用の後の平均（R）",
    DiagnosticColumn.WIN_FAVORABLE: "勝ちの最大含み益の中央値（R）",
    DiagnosticColumn.LOSS_ADVERSE: "負けの最大含み損の中央値（R）",
    DiagnosticColumn.AFTER_ONE_HOUR: "入場から 1 時間後の平均（R）",
}
_CAUTION_NAMES: Final[Mapping[StageCaution, str]] = {
    StageCaution.STALE_SOURCES: "損切りか決済の元の値が古いことがある",
    StageCaution.CONFIRMATION_CHANGED: (
        "注文の前の確認が取れる時点と、損切りが元の値を読む時点が、カードと違うことがある"
    ),
}


def _stage_absent(inputs: _Inputs) -> str | None:
    """段の比較を出さない理由（D45 §7.2 の T0 と、版 2・版 3）。出すなら `None`。"""
    if is_baseline_experiment(inputs.manifest.experiment_name):
        return "段の比較なし（この実験は比較の基準そのものなので、段を作らない。D45 §5）"
    if inputs.manifest.experiment_version != 1:
        return (
            "段の比較は、カードの最初の版の戦略についてだけ作る。版 1 のレポートの同じ小見出しを"
            "見る（D45 §4.4）"
        )
    if inputs.stopped:
        return "段の比較なし（実行が途中で止まった）"
    if inputs.stage_table is None:
        return "段の比較なし（この版の表が無い。段の一覧の無いカードか、まだ表を作っていない版）"
    return None


def _stage_cell(value: Decimal | str, *, signed: bool = False) -> str:
    if isinstance(value, str):
        return _CELL_MISSING_NAMES.get(value) or _missing_text(value)
    text = _fixed(value)
    return f"+{text}" if signed and value > 0 and text != "0" else text


def _stage_row_name(row: StageTableRow) -> str:
    return "カード（版 1）" if row.number is None else f"段 {row.number}「{row.name}」"


def _stage_row_state(row: StageTableRow) -> str:
    found = row.found
    if found.state is StageRowState.NOT_BUILDABLE:
        words = NOT_BUILDABLE_WORDS.get(found.reason or "", found.reason)
        return f"作れない（{words}）"
    words = _UNAVAILABLE_NAMES.get(found.reason or "", found.reason)
    return f"出せない（{words}{'' if found.detail is None else f': {found.detail}'}）"


def _open_cells(found: OpenOpportunities | None) -> list[object]:
    if found is None:
        return ["記録に無い", "記録に無い"]
    mark = "（注意）" if found.without_stop else ""
    return [f"{found.without_stop}{mark}", found.other]


def _stage_path_row(row: StageTableRow) -> list[object]:
    head: list[object] = [_stage_row_name(row), "、".join(row.added)]
    figures = row.found.figures
    if figures is None:
        return [*head, _stage_row_state(row), *["―"] * (2 * len(PATH_COLUMNS) + 2)]
    values = [
        cell
        for value, difference in zip(figures.path, row.differences, strict=True)
        for cell in (_stage_cell(value), _stage_cell(difference, signed=True))
    ]
    count = "記録に無い" if figures.trade_count is None else figures.trade_count
    return [*head, count, *values, *_open_cells(figures.path_open)]


def _stage_open_notes(table: StageTable) -> list[str]:
    """注文にならずに残った取引機会の注意（決定 B2-23）。"""
    notes = []
    shown = [(row, row.found.figures) for row in table.rows]
    if any(
        figures and figures.path_open and figures.path_open.without_stop for _, figures in shown
    ):
        notes.append(
            "「（注意）」の行は、ストップロスの値がまだ無いために、注文にならずに残った取引機会がある。"
            "後の合図が見送られ、取引が実際より少ない可能性がある"
        )
    counts = [
        f"{_stage_row_name(row)} {figures.validation_open.without_stop} 件・"
        f"{figures.validation_open.other} 件"
        if figures.validation_open is not None
        else f"{_stage_row_name(row)} 記録に無い"
        for row, figures in shown
        if figures is not None
    ]
    if counts:
        notes.append(
            "検証区間の run に残った取引機会（ストップロスの値が無い・それ以外）: "
            + "、".join(counts)
        )
    return notes


def _stage_card_notes(checked: CheckedStageTable) -> list[str]:
    """カードの行と、段の一覧の出どころの注記。"""
    table = checked.table
    if table.same_as_first is not None or table.inputs.listing.rerun:
        notes = [
            "カードの行も実行し直した（最初の版は、段の仕組みができる前のプログラムで実行したため。"
            "決定 B2-1）",
            "段の一覧は、最初の版の結果が出た後に書いた（D45 §9）",
        ]
        if table.same_as_first is not None:
            same = "同じ" if table.same_as_first else "違う"
            notes.insert(1, f"実行し直したカードの経路の結果は、最初の版と{same}")
        return notes
    notes = ["段の一覧は、結果を見る前にカードと一緒に書いた"]
    if checked.withheld:
        notes.append(
            "カードの行の、年率化下側偏差比率か残った取引機会の数の「記録に無い」は、最初の版の"
            "計算の詳細が片づけられて、計算し直して確かめられない値"
        )
    return notes


def _stage_lines(inputs: _Inputs, *, candidate_ran: bool) -> list[str]:
    """順9 の小見出し「段の比較（判定に使わない）」の本文（D45 §4.6・§21）。

    保存済みの表を写す。写す前に、材料から作り直した表と同じことを確かめてある
    （`_stage_table_of`）。
    """
    absent = _stage_absent(inputs)
    if absent is not None:
        return [absent]
    checked = inputs.stage_table
    if checked is None or isinstance(checked, str):
        return [f"段の比較を出せない: {checked}（判定は変わらない）"]
    table = checked.table
    lines = [_STAGE_NOTE + "。", ""]
    if table.refusal is not None:
        lines.append(f"- 出せない（{_UNAVAILABLE_NAMES.get(table.refusal, table.refusal)}）")
        return lines
    lines.extend(
        [
            "- 軽い形: 段は、カードの版 1 が fold ごとに選んだ設定のまま、検証区間と経路だけを"
            "実行した。設定はカードのために選んだ物なので、段に不利な比べになりうる",
            "- 率と比率は小数で出す（0.01 = 1%）。値が無い項目は 0 で埋めず、理由を書く",
            f"- 経路の値の表では、経路の取引が {MIN_SEGMENT_TRADES} 件未満の行は、件数と残った取引"
            "機会の数だけを出す（取引の診断の表は、検証区間の取引の件数で別に決める）",
            "",
            "##### 経路の値と、1 つ前の段との差",
            "",
        ]
    )
    header = ["行", "1 つ前の段から足した条件", "取引件数"]
    for metric in PATH_COLUMNS:
        header.extend([_COMPARED_NAMES[metric], "差"])
    header.extend(["残った取引機会: ストップロスの値が無い", "残った取引機会: それ以外"])
    lines.extend(_table(header, [_stage_path_row(row) for row in table.rows]))
    lines.extend(["", "##### 取引の診断の要約（検証区間の run の取引）", ""])
    lines.extend(
        _table(
            ["行", *(_DIAGNOSTIC_COLUMN_NAMES[column] for column in DiagnosticColumn)],
            [
                [
                    _stage_row_name(row),
                    *(
                        [_stage_row_state(row), *["―"] * (len(DiagnosticColumn) - 1)]
                        if row.found.figures is None
                        else [_stage_cell(value) for value in row.found.figures.diagnostics]
                    ),
                ]
                for row in table.rows
            ],
        )
    )
    notes = _stage_open_notes(table)
    notes += [
        f"段 {stage.number} の注意: {_CAUTION_NAMES[caution]}"
        for stage in table.inputs.listing.stages
        for caution in stage.cautions
    ]
    if table.rested_folds:
        notes.append(
            f"カードが設定を選べなかった {table.rested_folds} 個の期間（fold）は、段もカードと同じ"
            "に取引を休んだ"
        )
    notes.append(
        "段の経路は、カードが選んだ試行の番号が変わる境目で区切る（段で使わない設定だけが違う境目"
        "でも、建玉を閉じる）"
    )
    if not candidate_ran:
        notes.append("候補の組: 最初の版が実行していないので、段も実行していない")
    notes += _stage_card_notes(checked)
    notes.append(
        "「1 つ前の段から足した条件」の文、「出せない」の理由（試行台帳か結果のファイルから"
        "確かめられる物を除く）、作れない理由の「事前登録と違う」とその段の注意の印は、"
        "表を作った時に書いた物で、レポートを作る時に照合していない"
    )
    notes += [
        f"並べた差の数: {table.difference_count} 個。並べる数が多いほど、偶然の差が 1 つ以上大きく"
        "見えやすい",
        "段もカードも同じ研究期間で実行している。ここで効いていないと見えた条件を外した版は、独立した"
        "確認にならない（D45 §6.2）",
    ]
    lines.append("")
    lines.extend(f"- {note}" for note in notes)
    return lines


# --- 順9 診断の小見出し「基準との比べ」（D45 §5.3・§5.4・§6.3・§7.1。実装 A-3）--------------------

#: 基準との比べの小見出しの定型の注記（D45 §5.4・§5.6・§6.3、決定 D45-7・D45-8）。
_BASELINE_NOTE: Final = (
    "同じ通貨・同じ期間（fold）・同じ費用とリスク量で実行した単純なブレイクアウトの戦略（基準）と、"
    "この版を同じ組どうしで並べた表で、判定には使わない（D45 §5.6、決定 D45-8）。基準との差は"
    "「この版 − 基準」"
)
_BASELINE_READING: Final = (
    "似すぎの印を付ける線は置かず、値だけを出す（決定 D45-7）。相関と重なりの割合がともに高く、"
    "差の表で基準より良い点が無い版は、基準とほぼ同じ動きかもしれないものとして読む",
    "取引の少ない案は建玉の無い日が多く、相関が低く出やすい。相関が低いことは別の案である証拠に"
    "ならない。両方に建玉のある日の割合と合わせて読む",
    "基準に勝ったことは、優位性がある証拠ではない。基準は相場の流れに乗る戦略の 1 種類だけである",
    "基準もこの版も同じ研究期間で実行している。ここでの差は独立した確認ではない（D45 §6.2）",
)
_COMPARED_NAMES: Final[Mapping[MetricId, str]] = {
    MetricId.NET_RETURN_RATE: "純収益率",
    MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK: "最大ドローダウン率",
    MetricId.ANNUALIZED_DOWNSIDE_RATIO: "年率化下側偏差比率",
    MetricId.PROFIT_FACTOR: "プロフィットファクター",
    MetricId.TRADE_COUNT: "取引件数",
}
_MISSING_NAMES: Final[Mapping[str, str]] = {
    MetricUnavailableReason.NO_TRADES.value: "取引が無い",
    MetricUnavailableReason.NO_OBSERVATIONS.value: "日数が足りない",
    MetricUnavailableReason.UNDEFINED_DENOMINATOR.value: (
        "分母が 0（負けが無い・ばらつきが無いなど）"
    ),
    MetricUnavailableReason.INPUT_NOT_AVAILABLE.value: "入力が無い",
    ValueMissing.PATH_INCOMPLETE.value: "経路が終わっていない",
    ValueMissing.NO_SELECTION.value: "選ばれた試行が無い",
    ValueMissing.NOT_RECORDED.value: "記録に無い",
}
_BASELINE_STATE_TEXT: Final[Mapping[BaselineState, str]] = {
    BaselineState.NO_BASELINE: "基準がまだ無い",
    BaselineState.IN_PROGRESS: "基準がまだ無い（作っている途中）",
    BaselineState.NOT_MADE: "基準が作れない",
    BaselineState.UNAVAILABLE: "基準との比べを出せない",
}


def _missing_text(code: str | None) -> str:
    name = _MISSING_NAMES.get(code or "", None)
    return f"値なし（{name if name is not None else code}）"


def _compared_cell(metric: MetricId, value: Decimal | None, missing: str | None) -> str:
    if value is None:
        return _missing_text(missing)
    if metric is MetricId.TRADE_COUNT:
        return format(value, "f")
    return _fixed(value)


def _difference_cell(item: ComparedValue) -> str:
    if item.difference is None:
        sides = [
            f"{label}: {_MISSING_NAMES.get(code, code)}"
            for label, code in (("この版", item.card_missing), ("基準", item.baseline_missing))
            if code is not None
        ]
        return f"値なし（{'、'.join(sides)}）"
    text = _compared_cell(item.metric, item.difference, None)
    return text if text.startswith("-") or text == "0" else f"+{text}"


def _baseline_absent(inputs: _Inputs) -> str | None:
    """基準との比べを出さない理由（D45 §9・仮置き 16 の決定）。出すなら `None`。"""
    if is_baseline_experiment(inputs.manifest.experiment_name):
        return "この実験は比較の基準そのものなので、基準との比べは出さない（D45 §5）"
    if inputs.stopped:
        return (
            "この版には基準との比べが無い（実行が途中で止まった。結末記録の無い成果物は表示しない）"
        )
    if inputs.baseline_comparison is None:
        return (
            "この版の run には基準との比べが無い（基準との比べの実装より前に実行した版。過去の版は"
            "作り直さない。D45 §9、仮置き 16 の決定）"
        )
    return None


def _baseline_lines(inputs: _Inputs) -> list[str]:
    """順9 の小見出し「基準との比べ（判定に使わない）」の本文（D45 §5.3・§5.4・§6.3・§7.1）。

    保存済みの成果物を写すだけで、計算し直さない。
    """
    lines = [_BASELINE_NOTE + "。", ""]
    absent = _baseline_absent(inputs)
    if absent is not None:
        lines.append(absent)
        return lines
    report = inputs.baseline_comparison
    if isinstance(report, str):
        lines.append(f"基準との比べの成果物を表示できない: {report}")
        return lines
    if report is None:  # pragma: no cover - 上の `_baseline_absent` で返した
        return lines
    key = report.key
    no_recorded_version = (
        report.state is BaselineState.UNAVAILABLE and report.detail == NO_RECORDED_VERSION
    )
    definition = (
        "基準の定義の版が事前登録の記録に無い"
        if no_recorded_version
        else "基準の定義が無い"
        if key.definition is None
        else f"基準の定義 {_code(key.definition)} の版 {key.definition_version}"
    )
    lines.append(
        f"- 基準の鍵: 通貨 {key.symbol}、研究ポリシーの版 {key.research_policy_version}、"
        f"研究用 snapshot の組（標準 {_code(key.standard_snapshot[:12])}・候補"
        f" {_code(key.candidate_snapshot[:12])}）、{definition}（鍵が完全に一致する基準とだけ"
        "比べる。D45 §5.2）"
    )
    if key.experiment_name is not None:
        lines.append(f"- 基準の実験: {_code(key.experiment_name)}")
    if report.state is not BaselineState.COMPARED:
        detail = _scrub(report.detail or "", inputs.roots)
        lines.append(f"- {_BASELINE_STATE_TEXT[report.state]}: {detail}（判定は変わらない）")
        return lines
    commit = report.baseline_git_commit or ""
    lines.extend(
        [
            f"- 基準を作ったコードの版: {_code(commit[:12]) if commit else '記録に無い'}"
            "（研究ポリシーの版・基準の定義の版・"
            "snapshot が変わったときだけ作り直す。コードの変更だけでは作り直さない）",
            "- 率と比率は小数で出す（0.01 = 1%）。値が無い項目は 0 で埋めず、理由を括弧に書く",
            "",
            "##### 経路の差（この版 − 基準）",
            "",
        ]
    )
    lines.extend(
        _table(
            ["項目", "この版", "基準", "差（この版 − 基準）"],
            [
                [
                    "経路の" + _COMPARED_NAMES[item.metric],
                    _compared_cell(item.metric, item.card, item.card_missing),
                    _compared_cell(item.metric, item.baseline, item.baseline_missing),
                    _difference_cell(item),
                ]
                for item in report.path
            ],
        )
    )
    lines.extend(
        [
            "",
            "経路は各 fold の検証区間を選ばれた試行で口座をつないで実行した連続の資産の並び。"
            "年率化下側偏差比率は経路の取引日ごとの資産に #23 の式を当てた値、プロフィット"
            "ファクターは経路の取引の集合の勝ちの合計 ÷ 負けの合計（研究ポリシーの経路の条件と"
            "同じ値）。",
            "",
            "##### fold ごとの差（各 fold の選ばれた試行の検証区間の run。この版 − 基準）",
            "",
        ]
    )
    header = ["fold", *(f"{_COMPARED_NAMES[metric]}の差" for metric in COMPARED_METRICS[:-1])]
    header.append("取引件数（この版 / 基準）")
    rows: list[list[object]] = []
    for fold in report.folds:
        row: list[object] = [fold.fold_index]
        for item in fold.values:
            if item.metric is MetricId.TRADE_COUNT:
                row.append(
                    f"{_compared_cell(item.metric, item.card, item.card_missing)} / "
                    f"{_compared_cell(item.metric, item.baseline, item.baseline_missing)}"
                )
            else:
                row.append(_difference_cell(item))
        rows.append(row)
    lines.extend(_table(header, rows) if rows else ["fold が無い。"])
    daily = report.daily
    if daily is None:  # pragma: no cover - 比べた成果物は日ごとの比べを持つ
        return lines
    sides = [
        f"{label}の日次の系列が作れない（{_MISSING_NAMES.get(code, code)}）"
        for label, code in (
            ("この版", daily.card_days_missing),
            ("基準", daily.baseline_days_missing),
        )
        if code is not None
    ]
    correlation = (
        _missing_text(daily.correlation_missing)
        if daily.correlation is None
        else _fixed(daily.correlation)
    )
    overlap = (
        _missing_text(daily.overlap_missing)
        if daily.overlap_ratio is None
        else f"{_fixed(daily.overlap_ratio)}"
        f"（{daily.common_days} 日のうち {daily.both_held_days} 日）"
    )
    lines.extend(
        [
            "",
            "##### 日ごとの損益の相関と、両方に建玉のある日の割合",
            "",
            f"- 両方の経路の日次の収益率が揃う取引日: {daily.common_days} 日"
            + (f"（{'、'.join(sides)}）" if sides else ""),
            f"- 日ごとの損益の相関（揃う取引日の日次の収益率のピアソンの相関）: {correlation}",
            f"- 両方に建玉のある日の割合（重なりの割合）: {overlap}",
            "",
            f"- 並べた差の数: 経路 {len(report.path)} 個 ＋ fold ごと"
            f" {sum(len(fold.values) for fold in report.folds)} 個。並べる数が多いほど、偶然の差が "
            "1 つ以上大きく見えやすい",
        ]
    )
    lines.extend(f"- {note}" for note in _BASELINE_READING)
    return lines


# --- 順9 診断の小見出し「局面」（研究ポリシー第 5 版。D24 §5.4、決定 141・165）----------------

#: 局面の表示名（D24 §5.1 の 6 局面と付けられないとき。仮置き 13 の名前を括弧書きする）。
_REGIME_NAMES: Final[Mapping[RegimeLabel, str]] = {
    RegimeLabel.UP_HIGH: "上昇・値動き大（UP_HIGH）",
    RegimeLabel.UP_LOW: "上昇・値動き小（UP_LOW）",
    RegimeLabel.FLAT_HIGH: "横ばい・値動き大（FLAT_HIGH）",
    RegimeLabel.FLAT_LOW: "横ばい・値動き小（FLAT_LOW）",
    RegimeLabel.DOWN_HIGH: "下降・値動き大（DOWN_HIGH）",
    RegimeLabel.DOWN_LOW: "下降・値動き小（DOWN_LOW）",
    RegimeLabel.UNLABELED: "付けられない（UNLABELED）",
}

_UNLABELED_NAMES: Final[Mapping[UnlabeledReason, str]] = {
    UnlabeledReason.WARMUP_INSUFFICIENT: "準備の日足が足りない",
    UnlabeledReason.ZERO_ATR: "ATR が 0",
    UnlabeledReason.NO_PUBLISHED_BAR: "公開済みの日足が無い",
}

#: 局面の小見出しの定型の注記（D24 §5.4 の表の「定型の注記」）。
_REGIME_NOTE: Final = (
    "局面は判定に使わない。局面の定義は研究ポリシーの `regimes` の値で、結果を見て変えない"
)


def _regime_reasons(report: RegimeReport) -> str:
    """付けられない取引日・取引の理由の件数（D24 §9.2 の局面の行の「理由つき」）。"""
    counts: Counter[UnlabeledReason] = Counter()
    for day in report.days:
        if day.reason is not None:
            counts[day.reason] += 1
    trade_counts: Counter[UnlabeledReason] = Counter()
    for trade in report.trades:
        if trade.reason is not None:
            trade_counts[trade.reason] += 1
    if not counts and not trade_counts:
        return "なし"
    parts = [
        f"{_UNLABELED_NAMES[reason]}（取引日 {counts[reason]} 日・取引 {trade_counts[reason]} 件）"
        for reason in UnlabeledReason
        if counts[reason] or trade_counts[reason]
    ]
    return "、".join(parts)


def _regime_lines(regimes: RegimeReport | str) -> list[str]:
    """順9 の小見出し「局面（判定に使わない）」の本文（D24 §5.4。保存済みの成果物を写す）。"""
    lines = [_REGIME_NOTE + "（D24 §5.4、決定 134・141）。", ""]
    if isinstance(regimes, str):
        lines.append(f"局面の成果物を表示できない: {regimes}")
        return lines
    spec = regimes.spec
    direction = spec.direction
    volatility = spec.volatility
    lines.append(
        f"- 局面の値: 向きは日足の終値の EMA {direction.ema_bars} 本の {direction.slope_bars} 本の"
        f"変化を ATR {direction.atr_bars} 本で割り、±{_fixed(direction.dead_band_atr_multiple)}"
        f" で区切る。値動きは ATR {volatility.atr_bars} 本 ÷ 終値を、その日を含む直前"
        f" {volatility.median_window_bars} 個の中央値と比べる"
    )
    if regimes.status is RegimeReportStatus.UNAVAILABLE:
        lines.append(f"- 局面を出せない: {regimes.reason}（判定は変わらない。D24 §5.2）")
        return lines
    lines.append(
        f"- 日足の系列: {_code(regimes.daily_series)}（取引は入場の時点に公開済みの最後の日足の"
        "局面、取引日はその取引日の始まりの時点に公開済みの最後の日足の局面で付ける）"
    )
    lines.append(f"- 付けられない取引日・取引の理由: {_regime_reasons(regimes)}")
    lines.append("")
    if regimes.status is RegimeReportStatus.NOT_RECONCILED:
        lines.append(f"局面ごとの損益の表は出さない: {regimes.reason}")
    else:
        lines.append(
            "局面ごとの損益（連続口座の検証経路の取引。区間の終わりに仮に閉じた建玉を含む。"
            "率は経路の初期資金に対する率）:"
        )
        lines.append("")
        lines.extend(
            _table(
                [
                    "局面",
                    "完了取引",
                    "区間末の仮決済",
                    "勝ち",
                    "負け",
                    "損益の合計",
                    "初期資金に対する率",
                    "平均利益 ÷ 平均損失",
                ],
                [
                    [
                        _REGIME_NAMES[row.label],
                        row.closed_count,
                        row.settled_count,
                        row.win_count,
                        row.loss_count,
                        _money_text(row.total.amount),
                        _fixed(row.total_rate),
                        _fixed(row.average_win_loss)
                        if row.average_win_loss is not None
                        else f"値なし（{_code(row.average_win_loss_unavailable.value)}）"
                        if row.average_win_loss_unavailable is not None
                        else "値なし",
                    ]
                    for row in regimes.table
                ],
            )
        )
        if regimes.regime_net is not None and regimes.path_net is not None:
            # 末尾だけ違う 2 つの合計を「一致」とだけ書かない（D57 §3.4）。
            match = (
                " と一致" if regimes.regime_net == regimes.path_net else " と、丸めの差を除いて一致"
            )
            lines.append("")
            lines.append(
                f"- 局面の損益の和 {_money_text(regimes.regime_net.amount)}"
                f"（経路の純損益 {_money_text(regimes.path_net.amount)}{match}）"
            )
    lines.extend(["", "局面の時間の割合（経路の取引日。件数と時間の表示で、成績ではない）:", ""])
    lines.extend(
        _table(
            ["局面", "日数", "割合"],
            [
                [_REGIME_NAMES[row.label], row.days, _optional_fixed(row.share)]
                for row in regimes.day_table
            ],
        )
    )
    lines.append("")
    if regimes.favored_regimes is None:
        lines.append("- 得意な局面の検証: 宣言なし")
    elif regimes.favored is None:
        lines.append("- 得意な局面の検証: 局面ごとの損益の表を出さないので確かめない")
    else:
        check = regimes.favored
        declared = "、".join(_REGIME_NAMES[label] for label in check.declared)
        lines.append(
            f"- 得意な局面の検証（実験設定の `favored_regimes`。判定に使わない。決定 141）:"
            f" 宣言した局面 {declared}"
        )
        lines.append(
            f"  - 宣言した局面の損益の合計 {_money_text(check.favored_total.amount)}"
            f"（{check.favored_count} 件）、それ以外の局面（付けられないを含む）の合計"
            f" {_money_text(check.other_total.amount)}（{check.other_count} 件）"
        )
        lines.append(
            "  - 宣言した局面の合計は正か: "
            + ("正" if check.favored_total_positive else "正でない")
        )
    return lines


def _regimes_of(
    directory: Path,
    outcome: ExperimentOutcome | None,
    variant: Variant,
    standard: EvaluationStandard,
    roots: tuple[Path, ...],
) -> RegimeReport | str | None:
    """組の局面の成果物を読み、結末記録のダイジェストと照合する（D24 §5.4・§9.3、仮置き 15）。

    研究ポリシーの版 5 以上を指す実験でなければ `None`（局面の小見出しを出さない）。読めない・
    ダイジェストが一致しないときは理由（判定の節は結末記録から作るので変わらない。RP5-16）。
    """
    if not isinstance(standard, EvaluationStandardV5):
        return None
    try:
        report = read_regime_report(directory, variant)
    except KernelValueError as exc:
        return f"局面の成果物を読めない（{_scrub(str(exc), roots)}）"
    if report is None:
        return "局面の成果物が無い"
    if outcome is None:
        return report
    recorded = {item.variant: item.digest for item in outcome.regimes}
    expected = recorded.get(variant)
    if expected is None:
        return "結末記録に局面の成果物のダイジェストが無い"
    if digest(report) != expected:
        return "局面の成果物が結末記録のダイジェストと一致しない（成果物が書き換わった）"
    return report


# --- 組み立て ------------------------------------------------------------------------


def _variant_block(report: _Report, body: Callable[[_Inputs], list[str]]) -> list[str]:
    """組ごとに出す節の本文（組の名前の見出しの下に、組の本文。中の見出しは 1 段下げる）。

    実行していない候補の組は、本文の代わりにその旨の 1 行だけを出す（D68 §3.3）。
    """
    lines: list[str] = []
    for variant in VARIANTS:
        inputs = report.variants.of(variant)
        lines.extend([f"### {_VARIANT_LABELS[variant]}", ""])
        for line in [f"{_CANDIDATE_NOT_RUN}。"] if inputs is None else body(inputs):
            lines.append("#" + line if line.startswith("### ") else line)
        lines.append("")
    return lines


def _render(report: _Report) -> str:
    inputs = report.first
    manifest = inputs.manifest
    bodies = (
        [*_combined_lines(report), "", *_variant_block(report, _verdict_lines)],
        _variant_block(report, _reason_lines),
        [*_split_lines(inputs), "", *_variant_block(report, _fold_lines)],
        _variant_block(report, _availability_lines),
        _variant_block(report, _aggregate_lines),
        _variant_block(report, _evidence_lines),
        _variant_block(
            report,
            lambda inputs: _basis_lines(inputs, version_spread_fill_total(report)),
        ),
        _ledger_lines(inputs),
        _variant_block(report, _diagnosis_lines),
    )
    scope = (
        "標準の組が満たさなかったので、候補の組は実行していない。順 1 の組の判定は、標準の組だけで"
        "決めた（D68 §3.3）。"
        if report.variants.candidate is None
        else "1 回の実行で標準・候補の両組を評価し、順 1 に組の判定、順 2〜7・9 は組ごとに出す"
        "（D09 §11.5 の2026-10-21 改訂。改訂 PR の仮置き 41 (a)）。"
    )
    sections: list[list[str]] = [
        [
            f"# 実験レポート: {manifest.experiment_name} 版 {manifest.experiment_version}",
            "",
            "保存済みの成果物だけから作った表示である（記録票・結末記録・探索の記録・評価と run の"
            "成果物と、試行台帳・研究ポリシーの版の登録簿。D09 §11.5、D07 §22）。正本はそれらの"
            "成果物であり、このファイルは結果のダイジェストに入らない。比率は小数第6位まで、期間は"
            f"日・時間・分・秒の単位を明示して表示する（保存値は丸めていない）。{scope}",
        ]
    ]
    for heading, body in zip(SEARCH_REPORT_HEADINGS, bodies, strict=True):
        sections.append([heading, "", *body])
    text = "\n\n".join("\n".join(section).rstrip("\n") for section in sections)
    return text + "\n"


def _split_lines(inputs: _Inputs) -> list[str]:
    """分割と全期間の使用の確認（D13 §2.4 の U1・U2。実装 PR の仮置き 60。分割は両組で共通）。"""
    standard = inputs.standard.split
    lines = [
        f"- 評価範囲: {standard.range}（fold {len(inputs.folds)} 個。分割は両組で共通）",
    ]
    partial = [fold.fold_index for fold in inputs.folds if fold.partial]
    lines.append(
        "- 端数の fold: "
        + (
            "、".join(f"fold {index}（端数）" for index in partial)
            if partial
            else "なし（範囲が検証区間の長さで割り切れる）"
        )
    )
    try:
        check_full_coverage(inputs.folds, standard)
        verdict = "一致"
    except KernelValueError as exc:
        verdict = f"一致しない（{exc}）"
    lines.append(
        f"- 全期間の使用の確認（D13 §2.4 の U1: 選定区間・空白・検証区間の和集合が評価範囲に"
        f"等しい／U2: 検証区間の和が最初の選定区間の後ろの全体に等しく重ならない）: {verdict}"
    )
    return lines


def _metrics_of(
    directory: Path,
    root: Path,
    outcome: ExperimentOutcome | None,
    variant: Variant,
    runs: Mapping[TrialUnitKey, TrialRunRecord],
    roots: tuple[Path, ...],
) -> dict[TrialUnitKey, tuple[MetricRecord, ...] | str]:
    """単位の指標の行（完了した実行は集約表、途中で止まった実行は評価の `METRICS` 表）。"""
    found: dict[TrialUnitKey, tuple[MetricRecord, ...] | str] = {}
    if outcome is not None:
        try:
            table = read_trial_metrics(directory, variant)
        except KernelValueError as exc:
            reason = _scrub(str(exc), roots)
            return {
                unit: reason
                for unit, record in runs.items()
                if record.evaluation_status is EvaluationStatus.COMPLETED
            }
        found.update(table)
        return found
    repository = FileSystemResultRepository(root=root)
    for unit, record in runs.items():
        if record.evaluation_status is not EvaluationStatus.COMPLETED:
            continue
        read = repository.read_evaluation_metrics(
            record.run_id, RunEvaluationId(record.run_evaluation_id)
        )
        found[unit] = (
            _scrub(read.detail, roots) if isinstance(read, EvaluationReadFailure) else read
        )
    return found


def build_search_report(
    experiment_dir: Path,
    artifacts_root: Path,
    *,
    repo_root: Path,
    registry: Sequence[RegistryEntry],
    calendar: TradingCalendar | None = None,
    trial_ledger: TrialLedgerPlace | None = None,
    stage_sources: Callable[[], StageTableSources] | None = None,
) -> str:
    """探索の実験の版のディレクトリの保存済みの成果物からレポートの本文を作る（D09 §11.5）。

    `artifacts_root` は run と評価の成果物のルートディレクトリ、`repo_root` は試行台帳を置く
    リポジトリのルートディレクトリ、`registry` は合成が読んで記録票の版参照と照合した研究ポリシーの
    版の登録簿の要素、`calendar` は記録票の取引カレンダー（診断の年率化と日替わりの数え方に使う。
    無ければその表示を「数えられない」にする）。`trial_ledger` は試行台帳の手元のファイルでない
    保存先（S3 の台帳の保存先。`experiment run` の最後のレポートが、計算が台帳を書いたのと同じ
    保存先から読むために渡す。D37 §5.4.1、人間の決定 2026-12-06）。省くと
    `<repo_root>/research/trial_ledger.jsonl` を読む（いまどおり）。読めないときの扱いは
    保存先によらず同じ（照合の R5）。`stage_sources` は、段の比較の表を事前登録の記録と照らす材料を
    読む口（`experiment report` が渡す。D45 §21。省くと、表があっても「照合できない」とする）。
    記録票・結末記録・探索の記録が読めない・食い違うときは
    `KernelValueError`（R2・R4 は `SearchReportReadError`）。
    """
    directory = Path(experiment_dir)
    root = Path(artifacts_root)
    roots = (root, Path(repo_root))
    ledger_path = Path(repo_root) / TRIAL_LEDGER_PATH
    manifest = read_experiment_manifest(directory)
    outcome = read_experiment_outcome(directory)
    if outcome is not None and outcome.experiment_id != manifest.experiment_id:
        raise KernelValueError(
            f"{EXPERIMENT_OUTCOME_FILE} belongs to the experiment {outcome.experiment_id}, not to"
            f" the manifest {manifest.experiment_id}; the report would mix two experiments"
        )
    standard = manifest.evaluation_standard
    split = manifest.split
    plan = manifest.search_plan
    if standard is None or not isinstance(split, SplitSpec) or not isinstance(plan, SearchPlan):
        raise KernelValueError("build_search_report requires a search experiment (D09 §10.2)")
    records = {variant: read_unit_records(directory, variant) for variant in VARIANTS}
    read_ledger = (
        (lambda: read_trial_ledger_file(ledger_path)) if trial_ledger is None else trial_ledger.read
    )
    ledger = _ledger_view(
        directory,
        manifest,
        outcome,
        any(bool(starts) for starts, _ in records.values()),
        read_ledger,
    )
    standing = policy_standing(manifest.research_policy_ref, standard.purpose, registry)
    screening = read_stored_screening(
        directory,
        experiment_name=manifest.experiment_name,
        experiment_version=manifest.experiment_version,
    )

    ran = None if outcome is None or outcome.search is None else outcome.search.variants

    def inputs_of(variant: Variant) -> _Inputs:
        starts, runs = records[variant]
        concluded = None if ran is None else ran.of(variant)
        if concluded is not None:
            selections = {item.fold_index: item for item in concluded.selections}
        else:
            selections = read_selections(directory, variant)
        segment_starts, segment_ends = read_path_records(directory, variant)
        holdings: dict[int, _Holdings | str] = {}
        for fold in split.folds:
            selection = selections.get(fold.fold_index)
            if selection is None or selection.selected_trial_index is None:
                continue
            record = runs.get(
                _unit(
                    variant, fold.fold_index, TrialPhase.VALIDATION, selection.selected_trial_index
                )
            )
            if record is not None and record.evaluation_status is EvaluationStatus.COMPLETED:
                read = _read_holdings(root, record)
                holdings[fold.fold_index] = (
                    read if isinstance(read, _Holdings) else _scrub(read, roots)
                )
            elif record is not None:
                holdings[fold.fold_index] = (
                    f"評価の状態 {record.evaluation_status.value} で取引表が無い"
                )
        return _Inputs(
            variant=variant,
            manifest=manifest,
            standard=standard,
            folds=split.folds,
            plan=plan,
            trials={trial.trial_index: trial for trial in manifest.trials},
            outcome=outcome,
            starts=frozenset(starts),
            runs=runs,
            selections=selections,
            metrics=_metrics_of(directory, root, outcome, variant, runs, roots),
            holdings=holdings,
            ledger=ledger,
            standing=standing,
            roots=roots,
            artifacts_root=root,
            segment_starts=segment_starts,
            segment_ends=segment_ends,
            calendar=calendar,
            regimes=_regimes_of(directory, outcome, variant, standard, roots),
            trade_diagnostics=_trade_diagnostics_of(directory, outcome, variant, roots),
            baseline_comparison=_baseline_comparison_of(directory, outcome, variant, roots),
            stage_table=_stage_table_of(
                directory, root, outcome, variant, calendar, read_ledger, stage_sources, roots
            ),
            screening=screening if variant is Variant.STANDARD else None,
        )

    # 途中で止まった版と事前検査で止めた版（結果が無い）は、両組の進み具合を出す。
    report = _Report(
        variants=RunVariants(
            standard=inputs_of(Variant.STANDARD),
            candidate=None
            if ran is not None and ran.candidate is None
            else inputs_of(Variant.CANDIDATE),
        )
    )
    for _, inputs in report.variants.items():
        if inputs.stopped:
            _derived_statuses(
                inputs
            )  # 単位として数えない記録があれば読込の誤り（表示の前に止める）
    return _render(report)


def write_search_report(
    experiment_dir: Path,
    artifacts_root: Path,
    *,
    repo_root: Path,
    registry: Sequence[RegistryEntry],
    calendar: TradingCalendar | None = None,
    trial_ledger: TrialLedgerPlace | None = None,
    stage_sources: Callable[[], StageTableSources] | None = None,
) -> ReportWrite:
    """探索の実験のレポートを書く（D07 §22.1 の書き込み規則。D09 §10.7 の終端の書き込みの (4)）。

    `trial_ledger`・`stage_sources` は `build_search_report` と同じ。
    """
    directory = Path(experiment_dir)
    text = build_search_report(
        directory,
        artifacts_root,
        repo_root=repo_root,
        registry=registry,
        calendar=calendar,
        trial_ledger=trial_ledger,
        stage_sources=stage_sources,
    )
    return write_report_text(directory, text)


# --- 試行台帳の一覧（`experiment ledger`。D09 §11.4）--------------------------------------

_NOT_RECORDED_NOTE: Final = (
    f"「{BASIS_NOT_RECORDED}」は、欄が無い前の形の行（形式版 5 以下）。同じか違うかは台帳からは"
    "分からないので、印を付けない。ほかの行は、その項目を記録した最初の行と比べる。"
)


def ledger_listing(
    contents: TrialLedgerContents,
    registry: Sequence[RegistryEntry],
    *,
    strategy: str | None = None,
) -> list[str]:
    """試行台帳を研究ポリシーの版ごとにまとめた一覧の行（D09 §11.4。標準出力に出す）。

    1行が1つの実行（開始の行と、同じ番号の結末の行）。まとまりは `(id, 版)` の昇順、まとまりの
    中は台帳の順。比較の前提（組ごと。2026-10-21 改訂）がまとまりの最初の行と違うセルの先頭に
    `*` を付ける。前の形の行に欄が無い項目は「記録に無い」と書いて印を付けず、ほかの行は、その項目を
    記録した最初の行と比べる。判定は組の判定と組ごとの判定・頻度区分（行の形式版 2 以上の
    `results`。実装 PR の仮置き 55）。事前スクリーニングの行（D46 第6.3節）は、判定の所に
    種類と結果を出す。段の行（D45 第20.6節）は、判定の所に種類と終わり方を出す。累計は
    表示するだけで、実験を止めたり判定を変えたりしない（Q17 決定）。
    """
    lines = ["# 試行台帳の一覧", ""]
    groups: dict[tuple[str, int], list[TrialLedgerLine]] = {}
    for line in contents.lines:
        entry = line.entry
        if entry.event is not TrialLedgerEvent.STARTED:
            continue
        if strategy is not None and entry.strategy_id != strategy:
            continue
        policy = entry.basis.standard.research_policy_ref
        groups.setdefault((policy.policy_id, policy.version), []).append(line)
    if not groups:
        lines.append(
            "台帳に行が無い。"
            if strategy is None
            else f"台帳に行が無い（戦略 {_code(strategy)} の実行が無い）。"
        )
    basis_names = [f"{variant.value}.{name}" for variant in VARIANTS for name in _BASIS_NAMES]
    header = [
        "実験",
        "版",
        "実行番号",
        "戦略",
        "組の判定",
        "標準の組の判定（頻度区分）",
        "候補の組の判定（頻度区分）",
        "試行の数",
        "探索計画のダイジェスト",
        *basis_names,
    ]

    def basis_cells(entry: TrialLedgerEntry) -> list[tuple[str, str]]:
        return [
            (f"{variant.value}.{name}", value)
            for variant, basis in entry.basis.items()
            for name, value in basis_items(basis)
        ]

    for (policy_id, version), members in sorted(groups.items()):
        first = members[0].entry
        if first.purpose is StandardPurpose.MECHANISM_CHECK:
            standing = "機構確認用"
        else:
            current = current_standard_version(registry, policy_id)
            standing = "現行" if current == version else "旧版"
        lines.extend([f"## 研究ポリシー {policy_id} 版 {version}（{standing}）", ""])
        reference: dict[str, str] = {}
        unrecorded = False
        for member in members:
            for name, value in basis_cells(member.entry):
                if value == BASIS_NOT_RECORDED:
                    unrecorded = True
                else:
                    reference.setdefault(name, value)
        rows = []
        for member in members:
            entry = member.entry
            closing = finished_line_of(contents.lines, entry.experiment_id, entry.execution)
            results = None if closing is None else closing.entry.results
            if ledger_kind(entry) is LedgerRowKind.SCREENING:
                verdict = _screening_result_text(screening_result_of(closing))
                per_standard = per_candidate = "なし"
            elif ledger_kind(entry) is LedgerRowKind.STAGE:
                verdict = _stage_result_text(stage_result_of(closing))
                per_standard = per_candidate = "なし"
            elif closing is None or closing.entry.verdict is None or results is None:
                verdict = per_standard = per_candidate = "結末の行なし"
            else:
                verdict = _ledger_verdict_text(closing.entry.verdict)
                if results.split:
                    verdict += "（組の間で割れた）"
                per_standard, per_candidate = (
                    "実行していない"
                    if item is None
                    else f"{_ledger_verdict_text(item.verdict)}（{item.frequency_class or 'なし'}）"
                    for item in (results.variants.standard, results.variants.candidate)
                )
            cells = [
                ("*" if value not in (BASIS_NOT_RECORDED, reference.get(name)) else "") + value
                for name, value in basis_cells(entry)
            ]
            rows.append(
                [
                    entry.experiment_name,
                    entry.experiment_version,
                    entry.execution,
                    entry.strategy_id,
                    verdict,
                    per_standard,
                    per_candidate,
                    entry.trial_count,
                    entry.search_plan_digest.hex,
                    *cells,
                ]
            )
        lines.extend(_table(header, rows))
        lines.extend(["", "`*` はまとまりの最初の行と比較の前提が違う項目。", ""])
        if unrecorded:
            lines.extend([_NOT_RECORDED_NOTE, ""])
    if contents.torn_tail:
        lines.append("末尾に書きかけの行がある（数えていない。次の追記で切り詰められる）。")
    lines.append(
        "累計は表示するだけで、実験を止めたり判定を変えたりしない（D09 §10.10。Q17 決定）。"
    )
    return lines
