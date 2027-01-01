"""探索の評価基準の型（D09 §3・§7.1〜§7.3・§7.8・§7.11。v0.2）。

研究ポリシーの版 3 以上は、評価基準の群 `evaluation_standard`（用途・期間分割の標準規則・
選定規則・検証の条件・証拠の要件）を持つ（D09 §7.6・§10.9）。本モジュールはその**型と、
研究ポリシーを読むときの検査 E1〜E4** を持つ（E5 の「用途の省略は拒否」は読込が、語彙は
`StandardPurpose` が強制する）。検査は各型の構築時に当て、違反は構造エラー
（`KernelValueError`）として読込側（`app.config`）が設定の誤りに言い換える。

- E1（`MetricCondition`・`AggregateCondition`・`SelectionRule`）: 選定・足切り・最低条件・
  集約条件の指標は、種類が比率か金額の**採用指標**。参考値（#7・#8・#11・#13・#14）、
  取引件数（#3）、時間・価格差の指標は書けない。
- E2（`ValidationRule`）: 各 fold の最低条件（`fold_floors`）が空でない。
- E3（`SelectionRule`・`ValidationRule`）: 同じ一覧の中に `(metric, comparator)`（集約条件は
  `(metric, statistic, comparator)`）が同じ条件を2つ書かない。
- E4（`FrequencyClass`・`SufficiencyRule`）: 頻度区分は1つ以上、名前が一意で
  `[A-Z][A-Z0-9_]*`、下限が厳密に降順、最後の下限が 0、要件の整数が 0 以上。

閾値は `Decimal` で持つ（D09 §7.1。`float` を使わない。ADR-0012）。

**研究ポリシーの版 5 以上の型**（研究ポリシー第 5 版の設計 D24 §2・§8.1。実装 PR 4-1）: 版 4 の
型を継承した `EvaluationStandardV5`・`ValidationRuleV5`・`PathRuleV5` が、損失の集中
（`LossConcentrationRule`）・近傍の床（`NeighborFloorRule`）・試行数で割り引いた下側偏差の比率
（`DeflatedDownsideRule`）・局面の値（`regimes.RegimeSpec`）を持つ。版 4 以下の型・値・ダイジェスト
は変えない（新しい項目は版 5 の型にだけあり、版 4 以下の正規化形に現れない）。構築時に当てる検査:

- E7（`NeighborFloorRule`・`ValidationRuleV5`）: 近傍の床と fold の床の指標は採用指標の比率で、
  ドローダウンの率は `LE`、純収益率は `GE`。`neighborhood`・`interval` は語彙の 1 値。
- E8（`LossConcentrationRule`）: `worst_fold_metric` は採用指標の比率、倍数は正、閾は 0 以上。
- E9（`DeflatedDownsideRule` と全条件）: 方式・相関は語彙の 1 値、確率は 0 より大きく 1 より小さい、
  目標値は十進数。#23（`ANNUALIZED_DOWNSIDE_RATIO`）は選定・条件のどこにも書けない。
- E10（`regimes.RegimeSpec`）。E6（版ごとのキーの形）は読込（`app.config`）が強制する。
- 経路の `PROFIT_FACTOR`（`PathRuleV5`）: 経路の取引の集合（D24 §3.3）から乗算の形で当てる条件と
  して `validation.path.aggregate` に `GE` で書ける（版 4 以下の `PathRule` は従来どおり書けない）。
  判定の関数は実装 PR 4-2。

**選定・判定・頻度区分の純粋関数**（D09 §7.2〜§7.5・§7.8・§10.4。段階5 実装 PR 3）:

- 試行の状態の導出（`derive_trial_status`・`count_trial_statuses`。§10.4）。
- 候補の区分と選定（`candidate_status`・`select_trial`。§7.2・§7.4）。入力は選定区間の単位の
  結果（`TrainUnitEvaluation`）だけで、検証区間の結果（`ValidationUnitEvaluation`）は型として
  渡せない（段階5 の完了条件1「選定が train 内で閉じる」）。
- 頻度区分（`assess_frequency`。§7.8。Q15 決定）。入力は選定記録と fold の区間だけ。
- fold の判定と実験の判定（`build_search_outcome`。§7.3 の手順。Q16・Q33 決定）。
- 表示用の導出値（`longest_idle_period`。§11.5 の最長の無取引期間。指標ではない）。

どれも実時計・乱数・ファイルを読まず、同じ入力から同じ出力を返す（D01 §2.2）。D07 の指標を
計算し直さない（D07 §14）。

**探索計画と試行の列挙**（D09 §5.1・§5.2・§6.2・§10.2。実装 PR 2）: 探索計画 `SearchPlan` は
格子（`GRID`）だけを持ち（Q6 決定）、軸 `ParameterAxis` を `(instance_id, parameter)` の昇順に
並べ、各軸の値は書いた順のまま、**後ろの軸ほど速く変わる**直積の順に試行を列挙する
（`enumerate_assignments`。先頭が `trial_index = 0`）。試行は割当 `ParameterAssignment` 1つで、
fold × 局面（選定区間 `TRAIN` / 検証区間 `VALIDATION`）ごとに実行単位 `TrialUnitKey` を持つ。
記録票には試行ごとの `TrialPlan`（割当、コンパイル結果の識別かコンパイル拒否、単位ごとの予測
`ConfigDigest`）を全試行ぶん入れる。
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Context, Decimal, localcontext
from enum import Enum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from odyssey_fx.backtest.domain.account import AccountSpec
from odyssey_fx.backtest.domain.policies import RunEndMode
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.canonical import digest, encode
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId, RunId
from odyssey_fx.common.money import decimal_from_int, kernel_context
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
from odyssey_fx.common.symbol import SymbolSpecRef
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.timeframe import TimeframeRef
from odyssey_fx.evaluation.domain.deflated_downside import (
    DeflatedDownsideDetail,
    DeflatedDownsideInputs,
    deflated_downside,
)
from odyssey_fx.evaluation.domain.metrics import (
    METRIC_KINDS,
    METRIC_SET_VERSIONS,
    AmountValue,
    CountValue,
    MetricId,
    MetricKind,
    MetricRecord,
    MetricUnavailableReason,
    MetricValue,
    RatioValue,
    Unavailable,
    metric_ids_of,
)
from odyssey_fx.evaluation.domain.path import (
    PATH_METRICS,
    PathEnd,
    PathSummary,
    PathSummaryV5,
    PathTradeTotals,
)
from odyssey_fx.evaluation.domain.policy_basis import (
    FixedComparisonBasis,
    PerSymbolComparisonBasis,
    PerSymbolPolicyBasis,
    PolicyBasis,
)
from odyssey_fx.evaluation.domain.regimes import RegimeSpec
from odyssey_fx.evaluation.domain.splits import FinalHoldoutSpec, Fold, SplitStandard
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.evaluation.domain.variant import VARIANTS, Paired, RunVariants, Variant
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.spread_table import SpreadTableRef
from odyssey_fx.marketdata.domain.swap_table import SwapTableRef
from odyssey_fx.marketdata.domain.time_rule import TimeRuleTableRef
from odyssey_fx.strategy.compiler.compiled import CompileError
from odyssey_fx.strategy.declarations.specs import (
    BoolValue,
    FloatValue,
    IntValue,
    ParameterValue,
    StrValue,
)

if TYPE_CHECKING:  # pragma: no cover - 型検査のためだけの参照（実行時は循環を避けて使う時点で引く）
    from odyssey_fx.evaluation.domain.experiment import ExperimentStatus
    from odyssey_fx.evaluation.domain.research_policy import PolicyCheckResult

__all__ = [
    "CONDITION_EXCLUDED_METRICS",
    "DRAWDOWN_RATE_METRICS",
    "NET_RETURN_RATE_METRICS",
    "OBSERVATION_SHORTFALL_REASONS",
    "PATH_TRADE_METRICS",
    "REFERENCE_METRICS",
    "SCREENING_EXPERIMENT_PREFIX",
    "STAGE_EXPERIMENT_PREFIX",
    "SECONDS_PER_365_DAYS",
    "SELECTABLE_METRIC_KINDS",
    "TRIAL_LEDGER_SCHEMA_VERSION",
    "TRIAL_LEDGER_SCHEMA_VERSION_2",
    "TRIAL_LEDGER_SCHEMA_VERSION_3",
    "TRIAL_LEDGER_SCHEMA_VERSION_4",
    "TRIAL_LEDGER_SCHEMA_VERSION_5",
    "TRIAL_LEDGER_SCHEMA_VERSION_7",
    "AggregateCondition",
    "CandidateStatus",
    "ChangeKind",
    "CombinedVerdict",
    "ComparisonBasis",
    "ComparisonBasisV6",
    "Comparator",
    "ConditionOutcome",
    "DeflatedDownsideResult",
    "DeflatedDownsideRule",
    "DeflationMethod",
    "ConditionResult",
    "ConditionScope",
    "EvaluationStandard",
    "EvaluationStandardV5",
    "EvidenceAxis",
    "FoldEvidence",
    "FoldSelection",
    "FoldStatistic",
    "FoldVerdict",
    "FrequencyAssessment",
    "FrequencyClass",
    "LEDGER_BASELINE_PREFIX",
    "LEDGER_ENTRY_TYPES",
    "LedgerCounts",
    "LedgerResults",
    "LedgerRowKind",
    "Lineage",
    "LineageSource",
    "LossConcentrationDetail",
    "LossConcentrationResult",
    "LossConcentrationRule",
    "LossSideEvidence",
    "MetricCondition",
    "NeighborConditionResult",
    "NeighborFloorRule",
    "NeighborInterval",
    "Neighborhood",
    "ParameterAssignment",
    "ParameterAxis",
    "PathBoundary",
    "PathRule",
    "PathRuleV5",
    "PriorExecution",
    "ProfitFactorResult",
    "ProfitabilityAxis",
    "ScreeningLedgerResult",
    "SearchOutcome",
    "SearchPlan",
    "SearchPlanKind",
    "SearchVerdict",
    "SelectionDirection",
    "SelectionRule",
    "StageLedgerResult",
    "StandardPurpose",
    "SufficiencyRule",
    "SufficiencyShortfall",
    "SufficiencyShortfallKind",
    "TrainUnitEvaluation",
    "TrialLedgerBinding",
    "TrialLedgerDefect",
    "TrialLedgerEntry",
    "TrialLedgerEntryV3",
    "TrialLedgerEntryV4",
    "TrialLedgerEntryV5",
    "TrialLedgerEntryV6",
    "TrialLedgerEntryV7",
    "TrialLedgerEvent",
    "TrialLedgerLine",
    "TrialPhase",
    "TrialPlan",
    "TrialRunRecord",
    "TrialStartRecord",
    "TrialStatus",
    "TrialCorrelation",
    "TrialUnitKey",
    "ValidationRule",
    "ValidationRuleV5",
    "ValidationUnitEvaluation",
    "VariantLedgerResult",
    "VariantOutcome",
    "assess_frequency",
    "binding_mismatch",
    "build_search_outcome",
    "build_variant_outcome",
    "candidate_is_needed",
    "candidate_status",
    "combine_verdicts",
    "compile_rejections_of",
    "count_prior_executions",
    "count_trial_statuses",
    "derive_trial_status",
    "enumerate_assignments",
    "finished_entry",
    "finished_line_of",
    "finished_screening_entry",
    "frequency_class_of",
    "grid_neighbors",
    "has_finished_line",
    "hold_mark_of",
    "path_condition_results",
    "path_condition_results_v5",
    "interim_floor_results",
    "is_selectable_metric",
    "last_digest",
    "ledger_basis_type",
    "ledger_defect",
    "ledger_kind",
    "ledger_kind_of_names",
    "lineage_of",
    "ledger_line_digest",
    "longest_idle_period",
    "median_of",
    "next_execution",
    "screening_ledger_experiment_id",
    "screening_result_of",
    "select_trial",
    "started_line_of",
    "trades_per_365d",
    "trial_units",
    "unmatched_binding",
]

#: 参考値（D07 §5.3・§22.2 の #7・#8・#11・#13・#14 と、指標集合 v4 の #22。D24 §6・決定 138）。
#: 採否の判断に使わない（D09 §7.1）。
REFERENCE_METRICS: Final[frozenset[MetricId]] = frozenset(
    {
        MetricId.MAX_DRAWDOWN_BALANCE,
        MetricId.MAX_DRAWDOWN_BALANCE_RATE,
        MetricId.COST_PRICE_EMBEDDED_TOTAL,
        MetricId.END_EQUITY_MTM,
        MetricId.HYPOTHETICAL_CLOSED_PROFIT,
        MetricId.AVERAGE_WIN_LOSS_RATIO,
    }
)

#: 採用指標だが、研究ポリシーの選定・条件のどこにも書けない指標（D24 §6・§8.1 の検査 E9）。
#: #23 は割り引いた指標の材料で、判定には割り引いた確率の条件（`DeflatedDownsideRule`）を通して
#: だけ効く。
CONDITION_EXCLUDED_METRICS: Final[frozenset[MetricId]] = frozenset(
    {MetricId.ANNUALIZED_DOWNSIDE_RATIO}
)

#: ドローダウンの率の採用指標（D24 §8.1 の検査 E7。床は `LE` で書く）。
DRAWDOWN_RATE_METRICS: Final[frozenset[MetricId]] = frozenset(
    {MetricId.MAX_DRAWDOWN_MTM_RATE, MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK}
)

#: 純収益率の採用指標（D24 §8.1 の検査 E7。床は `GE` で書く）。
NET_RETURN_RATE_METRICS: Final[frozenset[MetricId]] = frozenset(
    {MetricId.NET_RETURN_RATE, MetricId.NET_RETURN_RATE_CLOSED_OUT}
)

#: 版 5 以上の経路の全体の水準に、経路の取引の集合（D24 §3.3）から当てる指標（決定 137）。
PATH_TRADE_METRICS: Final[frozenset[MetricId]] = frozenset({MetricId.PROFIT_FACTOR})

#: 条件と選定に使える指標の種類（D09 §7.1。比率と金額だけ）。
SELECTABLE_METRIC_KINDS: Final[frozenset[MetricKind]] = frozenset(
    {MetricKind.RATIO, MetricKind.AMOUNT}
)

#: 頻度区分の名前の字種（D09 §7.8 の検査 E4）。照合は `fullmatch`。
_CLASS_NAME: Final = re.compile(r"[A-Z][A-Z0-9_]*")


def is_selectable_metric(metric: MetricId) -> bool:
    """選定と条件に書ける指標か（D09 §7.1 の検査 E1）。

    採用指標（参考値でない）で、種類が比率か金額のもの。取引件数（#3。件数）は成績の条件に
    書けず、証拠の要件でだけ使う。時間と価格差の指標も書けない。
    """
    return metric not in REFERENCE_METRICS and METRIC_KINDS[metric] in SELECTABLE_METRIC_KINDS


def _require_selectable(metric: object, label: str) -> None:
    if not isinstance(metric, MetricId):
        raise KernelValueError(f"{label} must be a MetricId")
    if metric in CONDITION_EXCLUDED_METRICS:
        raise KernelValueError(
            f"{label}: {metric.value} — 年率化下側偏差比率（#23）は割り引いた指標の材料で、"
            "研究ポリシーの選定・条件には書けない（D24 §6・§8.1 の検査 E9）"
        )
    if not is_selectable_metric(metric):
        if metric is MetricId.TRADE_COUNT:
            reason = (
                "取引件数（#3）は成績の条件に書けない。証拠の要件（sufficiency）でだけ使う"
                "（D09 §7.1 の検査 E1・§7.8）"
            )
        elif metric in REFERENCE_METRICS:
            reason = "参考値は選定と判定に使わない（D09 §7.1 の検査 E1。D07 §5.3）"
        else:
            reason = (
                f"種類が {METRIC_KINDS[metric].value} の指標は書けない。書けるのは比率か金額の"
                "採用指標だけ（D09 §7.1 の検査 E1）"
            )
        raise KernelValueError(f"{label}: {metric.value} — {reason}")


def _require_decimal(value: object, label: str) -> None:
    if not isinstance(value, Decimal):
        raise KernelValueError(f"{label} must be a Decimal")
    if not value.is_finite():
        raise KernelValueError(f"{label} must be a finite Decimal, got {value}")


def _require_count(value: object, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise KernelValueError(f"{label} must be an int, got {value!r}")
    if value < 0:
        raise KernelValueError(f"{label} must be >= 0, got {value} (D09 §7.8 の検査 E4)")


def _require_ledger_execution(value: object) -> None:
    """試行台帳の実行番号の検査（2026-10-02 の人間の決定。D09 §17.7.3 の6）。

    実行番号は同じ実験の開始の行の数 + 1 で、1 以上の整数（D09 v0.3 §10.12.3 の採番）。
    未採番を 0 などの番号の値で表さない。採番の前には `SearchOutcome` を組み立てない。
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise KernelValueError(f"SearchOutcome.ledger_execution must be an int, got {value!r}")
    if value < 1:
        raise KernelValueError(
            "SearchOutcome.ledger_execution は 1 以上の実行番号（未採番を番号で表さない。"
            f"D09 §17.7.3 の6）: {value}"
        )


class StandardPurpose(Enum):
    """評価基準の用途（D09 §7.11・§10.9。2026-09-30 の人間の決定 Q33）。"""

    #: 共通基準の判定。
    STANDARD = "STANDARD"
    #: 機構の確認。「共通基準を満たす」を出さず、最終検証に進めない。
    MECHANISM_CHECK = "MECHANISM_CHECK"


class SelectionDirection(Enum):
    """選定の向き（D09 §7.2）。"""

    MAXIMIZE = "MAXIMIZE"
    MINIMIZE = "MINIMIZE"


class Comparator(Enum):
    """条件の比較（D09 §7.2・§7.3）。観測値 `比較` 閾値 が成り立てば満たす。"""

    GE = "GE"
    GT = "GT"
    LE = "LE"
    LT = "LT"


class FoldStatistic(Enum):
    """fold 全体の集約の語彙（D09 §7.3。v0.2 は `MEDIAN` だけ）。"""

    MEDIAN = "MEDIAN"


@dataclass(frozen=True, slots=True)
class MetricCondition:
    """指標の条件1件（D09 §7.2 の足切り・§7.3 の各 fold の最低条件）。"""

    metric: MetricId
    comparator: Comparator
    threshold: Decimal

    def __post_init__(self) -> None:
        _require_selectable(self.metric, "MetricCondition.metric")
        if not isinstance(self.comparator, Comparator):
            raise KernelValueError("MetricCondition.comparator must be a Comparator")
        _require_decimal(self.threshold, "MetricCondition.threshold")


@dataclass(frozen=True, slots=True)
class AggregateCondition:
    """fold 全体の水準の条件1件（D09 §7.3。v0.2）。"""

    metric: MetricId
    statistic: FoldStatistic
    comparator: Comparator
    threshold: Decimal

    def __post_init__(self) -> None:
        _require_selectable(self.metric, "AggregateCondition.metric")
        if not isinstance(self.statistic, FoldStatistic):
            raise KernelValueError("AggregateCondition.statistic must be a FoldStatistic")
        if not isinstance(self.comparator, Comparator):
            raise KernelValueError("AggregateCondition.comparator must be a Comparator")
        _require_decimal(self.threshold, "AggregateCondition.threshold")


def _require_conditions[ConditionT](
    items: object, item_type: type[ConditionT], label: str
) -> tuple[ConditionT, ...]:
    if not isinstance(items, tuple) or not all(isinstance(item, item_type) for item in items):
        raise KernelValueError(f"{label} must be a tuple of {item_type.__name__}")
    return items


def _reject_duplicates(keys: list[tuple[str, ...]], label: str) -> None:
    """同じ一覧の中で同じ鍵の条件を2つ書かない（D09 §7.1 の検査 E3）。"""
    seen: set[tuple[str, ...]] = set()
    for key in keys:
        if key in seen:
            raise KernelValueError(
                f"{label}: 同じ条件 {'/'.join(key)} が2つある。同じ指標と比較を2通りの閾値で"
                "書かない（D09 §7.1 の検査 E3）"
            )
        seen.add(key)


@dataclass(frozen=True, slots=True)
class SelectionRule:
    """選定規則（D09 §7.2）。`eligibility` は選定区間での成績の足切り（空を許す）。"""

    metric: MetricId
    direction: SelectionDirection
    eligibility: tuple[MetricCondition, ...]

    def __post_init__(self) -> None:
        _require_selectable(self.metric, "SelectionRule.metric")
        if not isinstance(self.direction, SelectionDirection):
            raise KernelValueError("SelectionRule.direction must be a SelectionDirection")
        conditions = _require_conditions(
            self.eligibility, MetricCondition, "SelectionRule.eligibility"
        )
        _reject_duplicates(
            [(item.metric.value, item.comparator.value) for item in conditions],
            "selection.eligibility",
        )


class PathBoundary(Enum):
    """連続口座の検証経路の境目の扱い（研究ポリシーの `validation.path.boundary`。D13-5 (b)、
    仮置き 17）。同じ試行が続く境目は持ち越し、試行が変わる境目は全決済する。"""

    CARRY_IF_SAME_TRIAL = "CARRY_IF_SAME_TRIAL"


@dataclass(frozen=True, slots=True)
class PathRule:
    """連続口座の検証経路の条件（研究ポリシーの `validation.path`。D13 §6.1、D09 §7.3 の
    2026-10-21 改訂。実装 PR の仮置き 50・52・64）。

    `floors` は経路に当てる最低条件、`aggregate` は経路の全体の水準の条件（統計を持たない）。
    どちらも空を許し（仮置き 52）、指標は採用指標（E1）で、経路で計れる指標（`PATH_METRICS`。
    仮置き 64）だけ。同じ一覧に同じ `(metric, comparator)` を2つ書かない（E3）。
    """

    boundary: PathBoundary
    floors: tuple[MetricCondition, ...]
    aggregate: tuple[MetricCondition, ...]

    def __post_init__(self) -> None:
        _check_path_rule(self, aggregate_metrics=PATH_METRICS)

    @property
    def conditions(self) -> tuple[MetricCondition, ...]:
        """経路の条件すべて（最低条件 → 全体の水準の順）。"""
        return (*self.floors, *self.aggregate)


def _check_path_rule(rule: PathRule, *, aggregate_metrics: frozenset[MetricId]) -> None:
    """経路の条件の検査（E1・E3 と、経路で計れる指標。実装 PR の仮置き 64）。"""
    if not isinstance(rule.boundary, PathBoundary):
        raise KernelValueError("PathRule.boundary must be a PathBoundary")
    for label, items, allowed in (
        ("floors", rule.floors, PATH_METRICS),
        ("aggregate", rule.aggregate, aggregate_metrics),
    ):
        conditions = _require_conditions(items, MetricCondition, f"PathRule.{label}")
        for item in conditions:
            if item.metric not in allowed:
                raise KernelValueError(
                    f"validation.path.{label} の指標 {item.metric.value} は経路で計れない。"
                    f"書けるのは {sorted(metric.value for metric in allowed)}"
                    "（D07 §5.6。実装 PR の仮置き 64、D24 §3.3）"
                )
        _reject_duplicates(
            [(item.metric.value, item.comparator.value) for item in conditions],
            f"validation.path.{label}",
        )


@dataclass(frozen=True, slots=True)
class PathRuleV5(PathRule):
    """研究ポリシーの版 5 以上の経路の条件（D24 §2.1・§3.3、決定 137・166、仮置き 4）。

    版 4 の `PathRule` に加え、全体の水準（`aggregate`）に `PROFIT_FACTOR` を `GE` で書ける。その
    条件は単一の run の #18 ではなく、経路の取引の集合（各区間の完了取引と区間の終わりの仮決済。
    `domain.path.path_trade_set`）から乗算の形「勝ちの合計 ≥ 閾値 × 負けの合計の絶対値」で当てる
    （負けの取引が無い経路は満たす。決定 166）。型が `PathRuleV5` であることが、この規則で当てる
    ことの印である（D24 §2.1 の注）。判定の関数は実装 PR 4-2。
    """

    def __post_init__(self) -> None:
        _check_path_rule(self, aggregate_metrics=PATH_METRICS | PATH_TRADE_METRICS)
        for index, item in enumerate(self.aggregate):
            if item.metric in PATH_TRADE_METRICS and item.comparator is not Comparator.GE:
                raise KernelValueError(
                    f"validation.path.aggregate[{index}]: 経路の {item.metric.value} は下限の"
                    f"条件で、`GE` だけで書く（{item.comparator.value} は書けない。乗算の形で"
                    "当てる。D24 §2.1・§3.3）"
                )


class Neighborhood(Enum):
    """近傍の定義（D24 §2.1・§3.5。語彙はこの 1 つ。D09 §8 の 2）。

    選んだ試行と、格子の 1 つの軸だけが書いた順で 1 段隣（直前・直後）の試行。
    """

    ONE_STEP_IN_WRITTEN_ORDER = "ONE_STEP_IN_WRITTEN_ORDER"


class NeighborInterval(Enum):
    """近傍の床を当てる区間（D24 §2.1・§3.5。語彙はこの 1 つ。その fold の選定の区間）。"""

    TRAIN = "TRAIN"


class DeflationMethod(Enum):
    """割り引きの方式（D24 §4.3。決定 163（D24-6 (a)）。語彙はこの 1 つ）。

    割り引いたシャープ比（Bailey・López de Prado, 2014）の形を下側偏差の比率に当てる。
    """

    DEFLATED_SHARPE_RATIO_FORM = "DEFLATED_SHARPE_RATIO_FORM"


class TrialCorrelation(Enum):
    """試行どうしの相関の推定（D24 §4.3。決定 162（D24-5 (a)）。語彙はこの 1 つ）。

    各 fold の選定の区間で試行の対ごとの日次の収益率のピアソン相関を求め、全 fold・全対で単純
    平均し、0〜1 に切る。
    """

    MEAN_PAIRWISE_PEARSON = "MEAN_PAIRWISE_PEARSON"


def _require_loss_floor(item: MetricCondition, label: str) -> None:
    """損失の床の条件（D24 §8.1 の検査 E7）。採用指標の比率で、ドローダウンの率は `LE`、
    純収益率は `GE`（E1 は `MetricCondition` が当て済み）。"""
    if METRIC_KINDS[item.metric] is not MetricKind.RATIO:
        raise KernelValueError(
            f"{label}: {item.metric.value} は比率でない。損失の床に書けるのは採用指標の比率だけ"
            "（D24 §8.1 の検査 E7）"
        )
    if item.metric in DRAWDOWN_RATE_METRICS and item.comparator is not Comparator.LE:
        raise KernelValueError(
            f"{label}: ドローダウンの率 {item.metric.value} の床は `LE` で書く"
            f"（{item.comparator.value} は書けない。D24 §8.1 の検査 E7）"
        )
    if item.metric in NET_RETURN_RATE_METRICS and item.comparator is not Comparator.GE:
        raise KernelValueError(
            f"{label}: 純収益率 {item.metric.value} の床は `GE` で書く"
            f"（{item.comparator.value} は書けない。D24 §8.1 の検査 E7）"
        )


@dataclass(frozen=True, slots=True)
class LossConcentrationRule:
    """損失の集中（研究ポリシーの `validation.loss_concentration`。D24 §2.1・§3.4、決定 136）。

    経路の純収益率 `P` が `applies_when_path_net_return_at_least` 以上のときだけ、最悪の fold の
    損失 `max_k max(0, −R_k)`（`R_k` は独立口座の fold の run の `worst_fold_metric`）が
    `max_multiple_of_path_net × P` 以下であることを求める（判定の関数は実装 PR 4-2）。

    検査 E8（D24 §8.1）: `worst_fold_metric` は採用指標の比率、倍数は正、閾は 0 以上。
    """

    worst_fold_metric: MetricId
    max_multiple_of_path_net: Decimal
    applies_when_path_net_return_at_least: Decimal

    def __post_init__(self) -> None:
        label = "validation.loss_concentration"
        _require_selectable(self.worst_fold_metric, f"{label}.worst_fold_metric")
        if METRIC_KINDS[self.worst_fold_metric] is not MetricKind.RATIO:
            raise KernelValueError(
                f"{label}.worst_fold_metric: {self.worst_fold_metric.value} は比率でない"
                "（D24 §8.1 の検査 E8）"
            )
        _require_decimal(self.max_multiple_of_path_net, f"{label}.max_multiple_of_path_net")
        if self.max_multiple_of_path_net <= 0:
            raise KernelValueError(
                f"{label}.max_multiple_of_path_net は正の十進数で書く"
                f"（D24 §8.1 の検査 E8）: {self.max_multiple_of_path_net}"
            )
        _require_decimal(
            self.applies_when_path_net_return_at_least,
            f"{label}.applies_when_path_net_return_at_least",
        )
        if self.applies_when_path_net_return_at_least < 0:
            raise KernelValueError(
                f"{label}.applies_when_path_net_return_at_least は 0 以上の十進数で書く"
                f"（D24 §8.1 の検査 E8）: {self.applies_when_path_net_return_at_least}"
            )


@dataclass(frozen=True, slots=True)
class NeighborFloorRule:
    """近傍の損失の床（研究ポリシーの `validation.neighbor_floors`。D24 §2.1・§3.5、決定 139）。

    各 fold で選んだ試行の近傍の各試行の、その fold の選定の区間の独立口座の run に `floors` を
    当てる（判定の関数は実装 PR 4-2）。`floors` は空でなく（仮置き。床の無い近傍の床を作らない）、
    検査 E7（D24 §8.1）と E3（同じ `(metric, comparator)` を 2 つ書かない）を当てる。
    """

    neighborhood: Neighborhood
    interval: NeighborInterval
    floors: tuple[MetricCondition, ...]

    def __post_init__(self) -> None:
        label = "validation.neighbor_floors"
        if not isinstance(self.neighborhood, Neighborhood):
            raise KernelValueError(f"{label}.neighborhood must be a Neighborhood")
        if not isinstance(self.interval, NeighborInterval):
            raise KernelValueError(f"{label}.interval must be a NeighborInterval")
        floors = _require_conditions(self.floors, MetricCondition, f"{label}.floors")
        if not floors:
            raise KernelValueError(
                f"{label}.floors が空である。近傍の床は 1 つ以上の条件で書く（D24 §2.1・§8.1 の"
                "検査 E7）"
            )
        for index, item in enumerate(floors):
            _require_loss_floor(item, f"{label}.floors[{index}]")
        _reject_duplicates(
            [(item.metric.value, item.comparator.value) for item in floors], f"{label}.floors"
        )


@dataclass(frozen=True, slots=True)
class DeflatedDownsideRule:
    """試行数で割り引いた下側偏差の比率（研究ポリシーの `validation.deflated_downside_ratio`。
    D24 §2.1・§4、決定 140・161〜163）。

    経路の下側偏差の比率を、その実験の試行数と試行どうしの相関で割り引いた確率が
    `min_probability` 以上であることを求める（判定の関数は実装 PR 4-2）。

    検査 E9（D24 §8.1）: `method` と `correlation` は語彙の 1 値、`min_probability` は 0 より大きく
    1 より小さい、`downside_target` は十進数（日次の収益率の目標値）で、当面は 0 だけ（決定 161 の
    目標値 0。#23 の定義と揃える。0 以外を許すかは実装 PR 4-2 へ引き継ぐ）。
    """

    method: DeflationMethod
    downside_target: Decimal
    correlation: TrialCorrelation
    min_probability: Decimal

    def __post_init__(self) -> None:
        label = "validation.deflated_downside_ratio"
        if not isinstance(self.method, DeflationMethod):
            raise KernelValueError(f"{label}.method must be a DeflationMethod")
        if not isinstance(self.correlation, TrialCorrelation):
            raise KernelValueError(f"{label}.correlation must be a TrialCorrelation")
        _require_decimal(self.downside_target, f"{label}.downside_target")
        if self.downside_target != 0:
            # 決定 161（D24-4 (a)）は目標値 0。割り引きの材料の #23 も目標値 0 で定義している
            # ので、0 以外を書くと判定の比率と材料の比率が食い違う（0 以外を許すかは実装 PR 4-2）。
            raise KernelValueError(
                f"{label}.downside_target は 0 だけを書ける（決定 161 の目標値 0。#23 年率化下側"
                "偏差比率も目標値 0 で定義している。D24 §4.1・§8.1 の検査 E9）:"
                f" {self.downside_target}"
            )
        _require_decimal(self.min_probability, f"{label}.min_probability")
        if not 0 < self.min_probability < 1:
            raise KernelValueError(
                f"{label}.min_probability は 0 より大きく 1 より小さい十進数で書く"
                f"（D24 §8.1 の検査 E9）: {self.min_probability}"
            )


@dataclass(frozen=True, slots=True)
class ValidationRule:
    """検証の条件（D09 §7.3。v0.2）。

    `fold_floors` は各 fold の検証区間に当てる最低条件（空でない。E2）、`aggregate` は fold 全体
    の水準の条件（空を許す）。条件は書いた順に当て、結果も書いた順に並べる（E3 の注記）。
    `path` は連続口座の検証経路の条件（2026-10-21 改訂。版 3 以上は必須。改訂 PR の仮置き 36）。
    """

    fold_floors: tuple[MetricCondition, ...]
    aggregate: tuple[AggregateCondition, ...]
    path: PathRule

    def __post_init__(self) -> None:
        if not isinstance(self.path, PathRule):
            raise KernelValueError("ValidationRule.path must be a PathRule (D13 §6.1)")
        if isinstance(self.path, PathRuleV5) is not isinstance(self, ValidationRuleV5):
            raise KernelValueError(
                "版 5 以上の経路の条件（PathRuleV5）は版 5 以上の検証の条件（ValidationRuleV5）と"
                "だけ組む（D24 §2.1）"
            )
        floors = _require_conditions(
            self.fold_floors, MetricCondition, "ValidationRule.fold_floors"
        )
        aggregate = _require_conditions(
            self.aggregate, AggregateCondition, "ValidationRule.aggregate"
        )
        if not floors:
            raise KernelValueError(
                "validation.fold_floors が空である。最低条件の無い評価基準は、重大な損失を出した"
                " fold を落とせない（D09 §7.1 の検査 E2・§7.3）"
            )
        _reject_duplicates(
            [(item.metric.value, item.comparator.value) for item in floors],
            "validation.fold_floors",
        )
        _reject_duplicates(
            [
                (item.metric.value, item.statistic.value, item.comparator.value)
                for item in aggregate
            ],
            "validation.aggregate",
        )


@dataclass(frozen=True, slots=True)
class ValidationRuleV5(ValidationRule):
    """研究ポリシーの版 5 以上の検証の条件（D24 §2.1・§2.2。決定 133・136・137・139・140）。

    版 4 の `ValidationRule` の 3 項目（`fold_floors` は区間末の評価を含む純収益率の床を足して書く。
    `path` は `PathRuleV5`）に、損失の集中・近傍の床・試行数で割り引いた下側偏差の比率を足す。
    3 つとも必須（既定値を置かない。D24 §2.1）。`fold_floors` には検査 E7（D24 §8.1）を当てる。
    """

    loss_concentration: LossConcentrationRule
    neighbor_floors: NeighborFloorRule
    deflated_downside_ratio: DeflatedDownsideRule

    def __post_init__(self) -> None:
        ValidationRule.__post_init__(self)
        if not isinstance(self.path, PathRuleV5):  # pragma: no cover - 基底の検査が拒否済み
            raise KernelValueError("ValidationRuleV5.path must be a PathRuleV5 (D24 §2.1)")
        for label, value, expected in (
            ("loss_concentration", self.loss_concentration, LossConcentrationRule),
            ("neighbor_floors", self.neighbor_floors, NeighborFloorRule),
            ("deflated_downside_ratio", self.deflated_downside_ratio, DeflatedDownsideRule),
        ):
            if not isinstance(value, expected):
                raise KernelValueError(
                    f"validation.{label} must be a {expected.__name__}（D24 §2.1・§8.1 の検査 E6）"
                )
        for index, item in enumerate(self.fold_floors):
            _require_loss_floor(item, f"validation.fold_floors[{index}]")


@dataclass(frozen=True, slots=True)
class FrequencyClass:
    """取引頻度の区分1つと、その区分の証拠の要件（D09 §7.8。v0.2）。

    区分が持つのは証拠の要件だけで、成績の基準は持てない（区分によって成績の基準は緩まない）。
    """

    name: str
    min_train_trades_per_365d: Decimal
    min_validation_trades_per_fold: int
    min_validation_trades_total: int

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _CLASS_NAME.fullmatch(self.name):
            raise KernelValueError(
                f"頻度区分の名前 {self.name!r} は `[A-Z][A-Z0-9_]*` で書くこと"
                "（D09 §7.8 の検査 E4）"
            )
        _require_decimal(self.min_train_trades_per_365d, "FrequencyClass.min_train_trades_per_365d")
        if self.min_train_trades_per_365d < 0:
            raise KernelValueError(
                f"頻度区分 {self.name} の下限が負である（D09 §7.8 の検査 E4）:"
                f" {self.min_train_trades_per_365d}"
            )
        _require_count(
            self.min_validation_trades_per_fold, "FrequencyClass.min_validation_trades_per_fold"
        )
        _require_count(
            self.min_validation_trades_total, "FrequencyClass.min_validation_trades_total"
        )


@dataclass(frozen=True, slots=True)
class SufficiencyRule:
    """証拠の要件（D09 §7.8。v0.2）。区分は選定区間の取引頻度の下限の降順に並ぶ。"""

    classes: tuple[FrequencyClass, ...]

    def __post_init__(self) -> None:
        classes = _require_conditions(self.classes, FrequencyClass, "SufficiencyRule.classes")
        if not classes:
            raise KernelValueError("sufficiency.classes が空である（D09 §7.8 の検査 E4）")
        names = [item.name for item in classes]
        if len(set(names)) != len(names):
            raise KernelValueError(
                f"sufficiency.classes の区分名が重複している: {names}（D09 §7.8 の検査 E4）"
            )
        for previous, current in zip(classes, classes[1:], strict=False):
            if not current.min_train_trades_per_365d < previous.min_train_trades_per_365d:
                raise KernelValueError(
                    "sufficiency.classes の min_train_trades_per_365d は厳密に降順に並べること:"
                    f" {previous.name} の {previous.min_train_trades_per_365d} の次が"
                    f" {current.name} の {current.min_train_trades_per_365d}（D09 §7.8 の検査 E4）"
                )
        if classes[-1].min_train_trades_per_365d != 0:
            raise KernelValueError(
                f"sufficiency.classes の最後の区分 {classes[-1].name} の下限が"
                f" {classes[-1].min_train_trades_per_365d} で 0 でない。どの頻度もいずれかの区分に"
                "入るよう、最後の下限は 0 にする（D09 §7.8 の検査 E4）"
            )


def _require_same_symbols(basis: PerSymbolPolicyBasis, fixed: PerSymbolComparisonBasis) -> None:
    """版 4 以上: 前提の記録と比較の前提の通貨がそろい、換算の snapshot の組が換算の率を取る
    通貨ペアの組と同じであること（D18 §3.4 の読込の検査、RP4-4・RP4-5）。"""
    in_basis = [item.symbol for item in basis.symbols]
    in_costs = [item.symbol for item in fixed.symbols]
    if in_basis != in_costs:
        raise KernelValueError(
            f"basis.symbols の通貨 {in_basis} と comparison_basis.symbols の通貨 {in_costs} が"
            "違う（D18 §3.4 の読込の検査）"
        )
    source = fixed.conversion_symbol
    pair = basis.snapshots_of(source)
    if pair is None:
        raise KernelValueError(
            f"換算の率を取る通貨ペア {source}（中継の通貨 {fixed.pivot_currency}・口座の通貨"
            f" {fixed.currency}）が basis.symbols に無い（D18 §3.1、D17-3a (a)）"
        )
    if basis.conversion_snapshots != pair:
        raise KernelValueError(
            f"basis.conversion_snapshots が {source} の snapshot の組と違う。換算の snapshot は"
            f" 同じ組の {source} の承認済み snapshot（D18 §3.1・仮置き 4、D17-3a (a)）"
        )


@dataclass(frozen=True, slots=True)
class EvaluationStandard:
    """研究ポリシーの版 3 以上の評価基準の群（D09 §3・§7.6・§10.9。v0.2）。"""

    purpose: StandardPurpose
    split: SplitStandard
    selection: SelectionRule
    validation: ValidationRule
    sufficiency: SufficiencyRule
    #: 前提の記録（2026-10-21 改訂。D13 §6.4。版 3 以上は必須。改訂 PR の仮置き 36）。版 3 は
    #: `PolicyBasis`、版 4 以上は通貨ごとの `PerSymbolPolicyBasis`（D18 §3.1、仮置き 7）。
    basis: PolicyBasis | PerSymbolPolicyBasis
    #: 比較の前提の固定（2026-10-21 改訂。D13 §6.6。版 3 以上は必須）。版 3 は
    #: `FixedComparisonBasis`、版 4 以上は `PerSymbolComparisonBasis`（D18 §3.2、仮置き 6・7）。
    comparison_basis: FixedComparisonBasis | PerSymbolComparisonBasis

    def __post_init__(self) -> None:
        per_symbol = isinstance(self.basis, PerSymbolPolicyBasis)
        if not isinstance(self.basis, (PolicyBasis, PerSymbolPolicyBasis)):
            raise KernelValueError(
                "EvaluationStandard.basis must be a PolicyBasis or a PerSymbolPolicyBasis"
                " (D13 §6.4, D18 §3.1)"
            )
        expected = PerSymbolComparisonBasis if per_symbol else FixedComparisonBasis
        if not isinstance(self.comparison_basis, expected):
            raise KernelValueError(
                f"EvaluationStandard.comparison_basis must be a {expected.__name__} with a"
                f" {type(self.basis).__name__} (D13 §6.6, D18 §3.2)"
            )
        if isinstance(self.basis, PerSymbolPolicyBasis) and isinstance(
            self.comparison_basis, PerSymbolComparisonBasis
        ):
            _require_same_symbols(self.basis, self.comparison_basis)
        if not isinstance(self.purpose, StandardPurpose):
            raise KernelValueError("EvaluationStandard.purpose must be a StandardPurpose")
        if not isinstance(self.split, SplitStandard):
            raise KernelValueError("EvaluationStandard.split must be a SplitStandard")
        if not isinstance(self.selection, SelectionRule):
            raise KernelValueError("EvaluationStandard.selection must be a SelectionRule")
        if not isinstance(self.validation, ValidationRule):
            raise KernelValueError("EvaluationStandard.validation must be a ValidationRule")
        if isinstance(self.validation, ValidationRuleV5) is not isinstance(
            self, EvaluationStandardV5
        ):
            raise KernelValueError(
                "版 5 以上の検証の条件（ValidationRuleV5）は版 5 以上の評価基準"
                "（EvaluationStandardV5）とだけ組む（D24 §2.1）"
            )
        if not isinstance(self.sufficiency, SufficiencyRule):
            raise KernelValueError("EvaluationStandard.sufficiency must be a SufficiencyRule")


@dataclass(frozen=True, slots=True)
class EvaluationStandardV5(EvaluationStandard):
    """研究ポリシーの版 5 以上の評価基準の群（D24 §2.1・§2.2）。

    版 4 の `EvaluationStandard` の群（前提の記録・比較の前提は通貨ごとの形。D24 の仮置き 10 で
    第 4 版と同じ値）に、局面の値 `regimes`（表示・分析用だけ。決定 131・132・134）を足す。
    `validation` は `ValidationRuleV5`。新しい群はすべてダイジェストの入力に入る（D09 §10.9）。
    局面の値は判定の関数の入力にしない（判定の関数は `regimes` を読まない。実装 PR 4-2・4-3）。
    """

    regimes: RegimeSpec

    def __post_init__(self) -> None:
        EvaluationStandard.__post_init__(self)
        if not isinstance(self.basis, PerSymbolPolicyBasis):
            raise KernelValueError(
                "EvaluationStandardV5.basis must be a PerSymbolPolicyBasis (版 5 は版 4 の形。"
                "D24 §2.1)"
            )
        if not isinstance(self.regimes, RegimeSpec):
            raise KernelValueError("regimes must be a RegimeSpec（D24 §2.1・§8.1 の検査 E6）")


# --- 探索計画と試行の列挙（D09 §5.1・§5.2・§6.2・§10.2。実装 PR 2）-------------------


def _require_name(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise KernelValueError(f"{label} must be a non-empty str")
    return value


def _require_index(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise KernelValueError(f"{label} must be an int, got {value!r}")
    if value < 0:
        raise KernelValueError(f"{label} must be >= 0, got {value}")
    return value


def _is_parameter_value(value: object) -> bool:
    return isinstance(value, (BoolValue, IntValue, FloatValue, StrValue))


class SearchPlanKind(Enum):
    """探索計画の語彙（D09 §3・§5.1。段階5 は格子だけ。2026-09-29 の人間の決定 Q6）。"""

    #: 探索しない（単一実行の実験）。
    NONE = "NONE"
    #: 全軸の値の直積をすべて試す。
    GRID = "GRID"


@dataclass(frozen=True, slots=True)
class ParameterAxis:
    """探索の軸1本（D09 §3・§5.1）。

    戦略ファイルの使用箇所 `instance_id` のパラメータ `parameter` について、試す値を**書いた順**に
    並べる。値は D04 §7 の `ParameterValue` で、空の列・同じ値の2回（正規化エンコードで比べる。
    D02 §9.3）・区分の混在は拒否する（D09 §5.5 の2）。値の型が部品の契約の `value_type` と合うか
    は、契約を引ける読込（`app.config`）が確かめる。
    """

    instance_id: str
    parameter: str
    values: tuple[ParameterValue, ...]

    def __post_init__(self) -> None:
        _require_name(self.instance_id, "ParameterAxis.instance_id")
        _require_name(self.parameter, "ParameterAxis.parameter")
        if not isinstance(self.values, tuple) or not all(
            _is_parameter_value(value) for value in self.values
        ):
            raise KernelValueError("ParameterAxis.values must be a tuple of ParameterValue")
        label = f"{self.instance_id}.{self.parameter}"
        if not self.values:
            raise KernelValueError(f"軸 {label} の値の列が空である（D09 §5.5 の2）")
        if len({type(value) for value in self.values}) != 1:
            raise KernelValueError(f"軸 {label} の値の型が混在している（D09 §5.5 の2）")
        encoded = [encode(value) for value in self.values]
        if len(set(encoded)) != len(encoded):
            raise KernelValueError(f"軸 {label} に同じ値が2回ある（D09 §5.5 の2）")

    @property
    def key(self) -> tuple[str, str]:
        """軸の鍵 `(instance_id, parameter)`（並べる順と重複の判定に使う）。"""
        return (self.instance_id, self.parameter)


@dataclass(frozen=True, slots=True)
class SearchPlan:
    """探索計画（D09 §3・§5.1）。

    軸は `(instance_id, parameter)` の文字列の昇順に並べ直して持つ（列挙の順序の規則。D09 §5.2）。
    各軸の値の書き順はそのまま残す（番号と同点の解き方を決める事前固定の一部）。`max_trials` は
    実験が自分で書く探索空間の大きさの上限で、列挙した試行の数がこれを超えれば構造エラー
    （読込が設定の誤りとして示す。D09 §5.5 の3）。下回るのは許す。
    """

    kind: SearchPlanKind
    axes: tuple[ParameterAxis, ...]
    max_trials: int

    def __post_init__(self) -> None:
        if not isinstance(self.kind, SearchPlanKind):
            raise KernelValueError("SearchPlan.kind must be a SearchPlanKind")
        if not isinstance(self.axes, tuple) or not all(
            isinstance(axis, ParameterAxis) for axis in self.axes
        ):
            raise KernelValueError("SearchPlan.axes must be a tuple of ParameterAxis")
        if isinstance(self.max_trials, bool) or not isinstance(self.max_trials, int):
            raise KernelValueError("max_trials は整数で書くこと（D09 §5.5 の3）")
        if self.max_trials < 1:
            raise KernelValueError(
                f"max_trials は正の整数で書くこと（{self.max_trials}。D09 §5.5 の3）"
            )
        if self.kind is SearchPlanKind.GRID and not self.axes:
            raise KernelValueError("GRID の探索計画の axes が空である（D09 §5.5 の1）")
        if self.kind is SearchPlanKind.NONE and self.axes:
            raise KernelValueError("NONE の探索計画に axes がある（D09 §5.5 の1）")
        keys = [axis.key for axis in self.axes]
        if len(set(keys)) != len(keys):
            duplicated = sorted({key for key in keys if keys.count(key) > 1})
            raise KernelValueError(
                f"同じ使用箇所とパラメータの軸が2つある: {duplicated}（D09 §5.5 の2）"
            )
        object.__setattr__(self, "axes", tuple(sorted(self.axes, key=lambda axis: axis.key)))
        if self.trial_count > self.max_trials:
            raise KernelValueError(
                f"列挙した試行の数 {self.trial_count} が max_trials {self.max_trials} を超える。"
                "超えた分を切り捨てて一部だけ試すことはしない（D09 §5.1・§5.5 の3）"
            )

    @property
    def trial_count(self) -> int:
        """列挙する試行の数（全軸の値の数の積。軸が無ければ 1）。"""
        count = 1
        for axis in self.axes:
            count *= len(axis.values)
        return count


@dataclass(frozen=True, slots=True)
class ParameterAssignment:
    """試行1つのパラメータ割当（D09 §3・§5.2）。

    `values` は `(instance_id, parameter, 値)` を `(instance_id, parameter)` の昇順に並べたもの
    （構築時に並べ直す）。同じ鍵の2回は拒否する。
    """

    values: tuple[tuple[str, str, ParameterValue], ...]

    def __post_init__(self) -> None:
        if not isinstance(self.values, tuple):
            raise KernelValueError("ParameterAssignment.values must be a tuple")
        for item in self.values:
            if (
                not isinstance(item, tuple)
                or len(item) != 3
                or not isinstance(item[0], str)
                or not item[0]
                or not isinstance(item[1], str)
                or not item[1]
                or not _is_parameter_value(item[2])
            ):
                raise KernelValueError(
                    "ParameterAssignment.values holds (instance_id, parameter, ParameterValue)"
                )
        keys = [(item[0], item[1]) for item in self.values]
        if len(set(keys)) != len(keys):
            raise KernelValueError("ParameterAssignment assigns the same parameter twice")
        object.__setattr__(
            self, "values", tuple(sorted(self.values, key=lambda item: (item[0], item[1])))
        )


def enumerate_assignments(plan: SearchPlan) -> tuple[ParameterAssignment, ...]:
    """探索計画から試行の割当を列挙する（D09 §5.2）。

    軸は `(instance_id, parameter)` の昇順（`SearchPlan` が並べ済み）、各軸の値は書いた順のまま、
    **後ろの軸ほど速く変わる**直積の順に並べる。戻り値の位置がそのまま `trial_index`（先頭が 0）。
    同じ計画からは常に同じ列が出る（乱数を使わない。D09 §5.4）。
    """
    if not isinstance(plan, SearchPlan):
        raise KernelValueError("enumerate_assignments requires a SearchPlan")
    if plan.kind is not SearchPlanKind.GRID:
        raise KernelValueError("only a GRID search plan enumerates trials (D09 §5.3)")
    return tuple(
        ParameterAssignment(
            values=tuple(
                (axis.instance_id, axis.parameter, value)
                for axis, value in zip(plan.axes, combination, strict=True)
            )
        )
        for combination in itertools.product(*(axis.values for axis in plan.axes))
    )


class TrialPhase(Enum):
    """単位の局面（D09 §3・§6.2）。宣言順が実行の順（選定区間 → 検証区間。D09 §5.4）。"""

    TRAIN = "TRAIN"
    VALIDATION = "VALIDATION"


#: 局面の実行の順（D09 §5.4）。
_PHASE_ORDER: Final = {phase: index for index, phase in enumerate(TrialPhase)}


@dataclass(frozen=True, slots=True)
class TrialUnitKey:
    """試行の実行単位の鍵 `(variant, fold_index, phase, trial_index)`（D09 §3・§6.2。2026-10-21
    改訂で組 `variant` を足した。R-18 の (2)）。"""

    variant: Variant
    fold_index: int
    phase: TrialPhase
    trial_index: int

    def __post_init__(self) -> None:
        if not isinstance(self.variant, Variant):
            raise KernelValueError("TrialUnitKey.variant must be a Variant")
        _require_index(self.fold_index, "TrialUnitKey.fold_index")
        if not isinstance(self.phase, TrialPhase):
            raise KernelValueError("TrialUnitKey.phase must be a TrialPhase")
        _require_index(self.trial_index, "TrialUnitKey.trial_index")

    @property
    def order(self) -> tuple[int, int, int, int]:
        """実行の順の鍵（組 → fold の昇順 → 局面 → 試行番号の昇順。D09 §5.4 の改訂）。"""
        return (
            VARIANTS.index(self.variant),
            self.fold_index,
            _PHASE_ORDER[self.phase],
            self.trial_index,
        )


def trial_units(fold_count: int, trial_index: int) -> tuple[TrialUnitKey, ...]:
    """1つの試行が記録票に予測ダイジェストを持つ単位（D09 §10.2・§10.5 の注記）。

    コンパイルが通った試行は、両組（2026-10-21 改訂）の全 fold の選定区間の単位と、**選ばれるか
    どうかによらず**全 fold の検証区間の単位を持つ。組の順（標準 → 候補）、fold の昇順、局面は
    選定区間 → 検証区間の順に並べる。
    """
    _require_index(fold_count, "fold_count")
    _require_index(trial_index, "trial_index")
    return tuple(
        TrialUnitKey(variant=variant, fold_index=fold, phase=phase, trial_index=trial_index)
        for variant in VARIANTS
        for fold in range(fold_count)
        for phase in TrialPhase
    )


def _rejection_sort_key(error: CompileError) -> tuple[bool, str, str, str, str]:
    """`(location, check_id)` の昇順の鍵。location は使用箇所 → フィールド経路の順に比べ、
    使用箇所を持たない拒否（戦略全体の宣言の拒否）を先に置く。"""
    location = error.location
    return (
        location.instance_id is not None,
        location.instance_id or "",
        location.field_path,
        error.check_id,
        error.rejection.value,
    )


def compile_rejections_of(errors: Sequence[CompileError]) -> tuple[str, ...]:
    """コンパイル拒否を記録票の `TrialPlan.compile_rejections` の形にする（D09 §3・§5.2）。

    1件ごとに `check_id`・拒否の区分（`CompileRejection`）・`location`（使用箇所とフィールド経路）
    の3つを正規化エンコードした文字列にし、`(location, check_id)` の昇順に並べる（D02 §9.3）。
    拒否の文言（`message`）は入れない（文言の書き換えで記録票の識別子が変わらないようにする）。
    """
    if not all(isinstance(error, CompileError) for error in errors):
        raise KernelValueError("compile_rejections_of requires CompileError values")
    return tuple(
        encode(
            {
                "check_id": error.check_id,
                "rejection": error.rejection.value,
                "location": {
                    "instance_id": error.location.instance_id,
                    "field_path": error.location.field_path,
                },
            }
        ).decode("utf-8")
        for error in sorted(errors, key=_rejection_sort_key)
    )


@dataclass(frozen=True, slots=True)
class TrialPlan:
    """試行1つの事前固定の内容（D09 §3・§5.2・§10.2）。

    - コンパイルが通った試行: `compiled_ref` を持ち、`compile_rejections` は空、
      `expected_config_digests` は全単位（`trial_units`）の予測 `ConfigDigest`。
    - コンパイルが拒否した試行（`FAILED`）: `compiled_ref = None`、`compile_rejections` は空でない、
      `expected_config_digests` は空（`RunConfig` を組み立てられないため）。

    `expected_config_digests` は単位の実行の順（`TrialUnitKey.order`）に並べ直して持つ。
    """

    trial_index: int
    assignment: ParameterAssignment
    compiled_ref: CompiledStrategyRef | None
    compile_rejections: tuple[str, ...]
    expected_config_digests: tuple[tuple[TrialUnitKey, ConfigDigest], ...]

    def __post_init__(self) -> None:
        _require_index(self.trial_index, "TrialPlan.trial_index")
        if not isinstance(self.assignment, ParameterAssignment):
            raise KernelValueError("TrialPlan.assignment must be a ParameterAssignment")
        if self.compiled_ref is not None and not isinstance(self.compiled_ref, CompiledStrategyRef):
            raise KernelValueError("TrialPlan.compiled_ref must be a CompiledStrategyRef or None")
        if not isinstance(self.compile_rejections, tuple) or not all(
            isinstance(item, str) and item for item in self.compile_rejections
        ):
            raise KernelValueError("TrialPlan.compile_rejections must be a tuple of str")
        if not isinstance(self.expected_config_digests, tuple) or not all(
            isinstance(item, tuple)
            and len(item) == 2
            and isinstance(item[0], TrialUnitKey)
            and isinstance(item[1], ConfigDigest)
            for item in self.expected_config_digests
        ):
            raise KernelValueError(
                "TrialPlan.expected_config_digests must hold (TrialUnitKey, ConfigDigest) pairs"
            )
        if (self.compiled_ref is None) == (not self.compile_rejections):
            raise KernelValueError(
                "a trial either compiles (compiled_ref) or is rejected (compile_rejections),"
                " not both and not neither (D09 §5.2)"
            )
        if self.compiled_ref is None and self.expected_config_digests:
            raise KernelValueError(
                "a trial rejected by the compiler has no expected config digests (D09 §10.2)"
            )
        if self.compiled_ref is not None and not self.expected_config_digests:
            raise KernelValueError(
                "a compiled trial carries the expected config digest of every unit (D09 §10.2)"
            )
        units = [unit for unit, _ in self.expected_config_digests]
        if any(unit.trial_index != self.trial_index for unit in units):
            raise KernelValueError("TrialPlan.expected_config_digests holds another trial's units")
        if len(set(units)) != len(units):
            raise KernelValueError("TrialPlan.expected_config_digests holds a unit twice")
        object.__setattr__(
            self,
            "expected_config_digests",
            tuple(sorted(self.expected_config_digests, key=lambda item: item[0].order)),
        )

    @property
    def compiled(self) -> bool:
        """コンパイルが通った試行か（拒否された試行は `FAILED`。D09 §10.4）。"""
        return self.compiled_ref is not None

    def expected_config_digest(self, unit: TrialUnitKey) -> ConfigDigest:
        """単位の予測 `ConfigDigest`。無い単位は構造エラー。"""
        for key, value in self.expected_config_digests:
            if key == unit:
                return value
        raise KernelValueError(f"the trial {self.trial_index} has no unit {unit}")


# ---------------------------------------------------------------------------
# 選定・判定・頻度区分・試行の状態の導出（D09 §7.2〜§7.5・§7.8・§10.4。段階5 実装 PR 3）
# ---------------------------------------------------------------------------

#: 365 日の秒数（D09 §7.8 の頻度 `r` の換算）。
SECONDS_PER_365_DAYS: Final = 31_536_000

#: 観測が足りないことによる値なしの理由（D09 §7.3 の値なしの理由の分け方）。証拠の不足に数える。
OBSERVATION_SHORTFALL_REASONS: Final[frozenset[MetricUnavailableReason]] = frozenset(
    {
        MetricUnavailableReason.NO_TRADES,
        MetricUnavailableReason.NO_OBSERVATIONS,
        MetricUnavailableReason.UNDEFINED_DENOMINATOR,
    }
)

_ONE_SECOND: Final = timedelta(seconds=1)


class TrialStatus(Enum):
    """試行の実行単位の状態（D09 §10.4）。宣言順が `SearchOutcome.trial_counts` の並び。"""

    #: 未試行（開始記録も試行記録も無い）。
    NOT_STARTED = "NOT_STARTED"
    #: 試行済み（試行記録がある）。
    COMPLETED = "COMPLETED"
    #: 失敗（記録票の `compile_rejections` が空でない試行の全単位）。
    FAILED = "FAILED"
    #: 中断（開始記録はあるが試行記録が無い）。
    ABORTED = "ABORTED"


def derive_trial_status(*, compile_rejected: bool, started: bool, recorded: bool) -> TrialStatus:
    """単位の状態を記録から導く（D09 §10.4 の表。上の行から順に最初に当てはまるもの）。

    `compile_rejected` は記録票の `TrialPlan.compile_rejections` が空でないこと、`started` は
    開始記録があること、`recorded` は試行記録があること。コンパイル拒否の試行は `RunConfig`
    を組み立てられない（D09 §5.2）ので開始記録も試行記録も持たず、持てば構造エラー。
    """
    for name, value in (
        ("compile_rejected", compile_rejected),
        ("started", started),
        ("recorded", recorded),
    ):
        if not isinstance(value, bool):
            raise KernelValueError(f"derive_trial_status.{name} must be a bool")
    if compile_rejected:
        if started or recorded:
            raise KernelValueError(
                "コンパイル拒否の試行の単位に開始記録か試行記録がある（D09 §10.4。"
                "コンパイル拒否の試行は run を始めない）"
            )
        return TrialStatus.FAILED
    if recorded:
        return TrialStatus.COMPLETED
    if started:
        return TrialStatus.ABORTED
    return TrialStatus.NOT_STARTED


def count_trial_statuses(statuses: Iterable[TrialStatus]) -> tuple[tuple[TrialStatus, int], ...]:
    """単位の状態の件数を `TrialStatus` の宣言順に、0 件も含めて数える（D09 §3）。"""
    items = tuple(statuses)
    if not all(isinstance(item, TrialStatus) for item in items):
        raise KernelValueError("count_trial_statuses requires TrialStatus values")
    return tuple((status, sum(1 for item in items if item is status)) for status in TrialStatus)


class CandidateStatus(Enum):
    """選定の入力での試行の区分（D09 §7.4）。上から順に最初に当てはまるもの。"""

    CANDIDATE = "CANDIDATE"
    EXCLUDED_TRIAL_FAILED = "EXCLUDED_TRIAL_FAILED"
    EXCLUDED_NOT_COMPLETED = "EXCLUDED_NOT_COMPLETED"
    EXCLUDED_POST_RUN_CHECK = "EXCLUDED_POST_RUN_CHECK"
    EXCLUDED_METRIC_UNAVAILABLE = "EXCLUDED_METRIC_UNAVAILABLE"
    EXCLUDED_INELIGIBLE = "EXCLUDED_INELIGIBLE"


@dataclass(frozen=True, slots=True)
class _UnitEvaluation:
    """試行の実行単位1つの、実行と評価の結果（選定と判定の入力。D09 §7.2〜§7.4）。

    `status` は単位の状態（D09 §10.4）。試行済み（`COMPLETED`）の単位だけが run と評価の
    項目を持ち、それ以外は `None`・`False`・空の指標を持つ。`post_run_checks_passed` は単位の
    事後検査（P4・P5。D09 §10.8）がすべて合格したか。`metrics` は評価の `METRICS` 表の行
    （D07 §8.1）で、評価が `COMPLETED` のときだけ行を持つ（`REJECTED` / `FAILED` は0行）。

    `run_evaluation_id` は D07 §9.2 の評価の識別子のダイジェスト（`RunEvaluationId.digest`）で
    ある。`RunEvaluationId` は `evaluation.application` にあり domain から参照できない
    （D01 §3 の層の規則。結末記録の `ExperimentOutcome.run_evaluation_id` と同じ扱い）。

    `fold_index` は単位がどの fold のものかを表す。選定と判定は、渡された fold の番号と
    単位の `fold_index` が一致することを確かめ、別の fold の結果を混ぜられないようにする。
    """

    fold_index: int
    trial_index: int
    status: TrialStatus
    run_status: RunStatus | None
    run_evaluation_id: ContentDigest | None
    evaluation_status: EvaluationStatus | None
    post_run_checks_passed: bool
    metrics: tuple[MetricRecord, ...]

    def __post_init__(self) -> None:
        _require_index(self.fold_index, "unit fold_index")
        _require_index(self.trial_index, "unit trial_index")
        if not isinstance(self.status, TrialStatus):
            raise KernelValueError("unit status must be a TrialStatus")
        if not isinstance(self.post_run_checks_passed, bool):
            raise KernelValueError("unit post_run_checks_passed must be a bool")
        if not isinstance(self.metrics, tuple) or not all(
            isinstance(item, MetricRecord) for item in self.metrics
        ):
            raise KernelValueError("unit metrics must be a tuple of MetricRecord")
        ids = [item.metric_id for item in self.metrics]
        if len(set(ids)) != len(ids):
            raise KernelValueError(
                f"unit {self.trial_index} の指標の行が重複している（D07 §8.1 の主キー）"
            )
        if self.status is TrialStatus.COMPLETED:
            if not isinstance(self.run_status, RunStatus):
                raise KernelValueError("a COMPLETED unit must carry its RunStatus")
            if not isinstance(self.run_evaluation_id, ContentDigest):
                raise KernelValueError("a COMPLETED unit must carry its run evaluation digest")
            if not isinstance(self.evaluation_status, EvaluationStatus):
                raise KernelValueError("a COMPLETED unit must carry its EvaluationStatus")
            if self.evaluation_status is EvaluationStatus.ABORTED:
                raise KernelValueError(
                    "評価の状態 ABORTED は試行記録に現れない（D09 §10.4。評価 manifest は"
                    " COMPLETED / REJECTED / FAILED のどれか）"
                )
            if self.evaluation_status is not EvaluationStatus.COMPLETED and self.metrics:
                raise KernelValueError(
                    "評価が COMPLETED でない単位は指標の行を持たない（D07 §10.1）"
                )
            if self.evaluation_status is EvaluationStatus.COMPLETED and not any(
                set(ids) == set(metric_ids_of(version)) for version in METRIC_SET_VERSIONS
            ):
                raise KernelValueError(
                    f"unit {self.trial_index} の評価は COMPLETED なのに指標の行が、どの指標集合"
                    f"の版の指標とも一致しない: {sorted(item.value for item in ids)}"
                    "（D07 §8.1・§5.6。値なしも行として残す）"
                )
        elif (
            self.run_status is not None
            or self.run_evaluation_id is not None
            or self.evaluation_status is not None
            or self.metrics
            or self.post_run_checks_passed
        ):
            raise KernelValueError(
                f"試行済みでない単位（{self.status.value}）は run と評価の結果を持たない"
                "（D09 §10.4）"
            )

    @property
    def has_valid_result(self) -> bool:
        """試行済み・run が正常完走・評価が `COMPLETED`・事後検査に合格（D09 §7.3 の用語）。"""
        return (
            self.status is TrialStatus.COMPLETED
            and self.run_status is RunStatus.COMPLETED
            and self.evaluation_status is EvaluationStatus.COMPLETED
            and self.post_run_checks_passed
        )

    def value_of(self, metric: MetricId) -> MetricValue:
        """指標の値（評価が `COMPLETED` の単位は全指標の行を持つ。無ければ構造エラー）。"""
        for item in self.metrics:
            if item.metric_id is metric:
                return item.value
        raise KernelValueError(
            f"unit {self.trial_index} の評価に指標 {metric.value} の行が無い（D07 §8.1）"
        )


@dataclass(frozen=True, slots=True)
class TrainUnitEvaluation(_UnitEvaluation):
    """選定区間の単位の結果。**選定の関数はこの型だけを受け取る**（D09 §7.2。完了条件1）。"""


@dataclass(frozen=True, slots=True)
class ValidationUnitEvaluation(_UnitEvaluation):
    """検証区間の単位の結果。選定と頻度区分の関数には渡せない（D09 §7.2・§7.8）。"""


@dataclass(frozen=True, slots=True)
class FoldSelection:
    """fold の選定記録（D09 §3・§7.2・§7.5・§7.8）。

    `inputs` は `(trial_index, 選定区間の評価の識別子のダイジェスト, 候補の区分)` を
    `trial_index` の昇順に全試行（評価の識別子が無い単位は `None`）。
    """

    fold_index: int
    selected_trial_index: int | None
    selected_value: Decimal | None
    selected_train_trade_count: int | None
    inputs: tuple[tuple[int, ContentDigest | None, CandidateStatus], ...]

    def __post_init__(self) -> None:
        _require_index(self.fold_index, "FoldSelection.fold_index")
        selected = (
            self.selected_trial_index,
            self.selected_value,
            self.selected_train_trade_count,
        )
        if any(item is None for item in selected) and not all(item is None for item in selected):
            raise KernelValueError(
                "FoldSelection: 選んだ試行・値・取引件数は、そろって値を持つかそろって None"
            )
        if not isinstance(self.inputs, tuple):
            raise KernelValueError("FoldSelection.inputs must be a tuple")
        indices: list[int] = []
        for entry in self.inputs:
            if (
                not isinstance(entry, tuple)
                or len(entry) != 3
                or isinstance(entry[0], bool)
                or not isinstance(entry[0], int)
                or not (entry[1] is None or isinstance(entry[1], ContentDigest))
                or not isinstance(entry[2], CandidateStatus)
            ):
                raise KernelValueError(
                    "FoldSelection.inputs must be (trial_index, ContentDigest | None,"
                    " CandidateStatus) triples"
                )
            indices.append(entry[0])
        if indices != sorted(set(indices)):
            raise KernelValueError("FoldSelection.inputs は trial_index の昇順で重複なし（D09 §3）")
        if self.selected_trial_index is not None:
            _require_index(self.selected_trial_index, "FoldSelection.selected_trial_index")
            _require_decimal(self.selected_value, "FoldSelection.selected_value")
            _require_count(
                self.selected_train_trade_count, "FoldSelection.selected_train_trade_count"
            )
            status_of = {entry[0]: entry[2] for entry in self.inputs}
            if status_of.get(self.selected_trial_index) is not CandidateStatus.CANDIDATE:
                raise KernelValueError(
                    "FoldSelection: 選んだ試行は inputs の中で候補（CANDIDATE）でなければならない"
                )
        elif any(entry[2] is CandidateStatus.CANDIDATE for entry in self.inputs):
            raise KernelValueError(
                "FoldSelection: 候補（CANDIDATE）があるのに選んだ試行が無い（D09 §7.2）"
            )


class ConditionScope(Enum):
    """条件の当て先（D09 §7.3。v0.2。2026-10-21 改訂で経路の 2 値を足した。改訂 PR の仮置き 43、
    実装 PR の仮置き 49）。"""

    FOLD_FLOOR = "FOLD_FLOOR"
    AGGREGATE = "AGGREGATE"
    #: 連続口座の検証経路の最低条件（`validation.path.floors`）。
    PATH_FLOOR = "PATH_FLOOR"
    #: 連続口座の検証経路の全体の水準（`validation.path.aggregate`）。
    PATH_AGGREGATE = "PATH_AGGREGATE"
    #: 版 5 以上: 各 fold で選んだ試行の近傍の、その fold の選定の区間の床（D24 §3.5。決定 139）。
    NEIGHBOR_FLOOR = "NEIGHBOR_FLOOR"
    #: 版 5 以上: 損失の集中（最悪の fold の損失と経路の純利益。D24 §3.4。決定 136）。
    LOSS_CONCENTRATION = "LOSS_CONCENTRATION"
    #: 版 5 以上: 試行数で割り引いた下側偏差の比率の確率（D24 §4。決定 140）。
    DEFLATED_DOWNSIDE_RATIO = "DEFLATED_DOWNSIDE_RATIO"


class ConditionOutcome(Enum):
    """条件1件の結果（D09 §7.3。v0.2。版 5 で 2 値を足した。D24 §3.6・§9.2、仮置き 17）。"""

    MET = "MET"
    NOT_MET = "NOT_MET"
    #: 観測が足りないことによる値なしで比べられない（理由は `unavailable_reason`）。
    UNCOMPUTABLE = "UNCOMPUTABLE"
    #: 版 5 以上: 当てない（損失の集中で経路の純利益が当てる閾に届かない、判定に使える近傍が無い
    #: fold。D24 の仮置き 17）。「満たす」と書かない（値なしを成功値に置き換えない考え方）。
    NOT_APPLICABLE = "NOT_APPLICABLE"
    #: 版 5 以上: 判定できない（入力が無い値なし・近傍の run の失敗。理由は `INPUT_NOT_AVAILABLE`。
    #: D24 §3.6 の手順 2・§9.2）。
    NOT_JUDGED = "NOT_JUDGED"


#: 版 5 以上の結果の値（版 5 の条件の結果の型だけが持つ。D24 の仮置き 17）。
_V5_OUTCOMES: Final = frozenset({ConditionOutcome.NOT_APPLICABLE, ConditionOutcome.NOT_JUDGED})


def _exact_product(left: Decimal, right: Decimal) -> Decimal:
    """2 つの十進数の積を丸めずに求める（乗算の形の比較に使う。D24 §3.3・§3.4）。

    積の桁数は両方の桁数の和を超えないので、その精度のコンテキストで掛ければ厳密である。
    """
    digits = len(left.as_tuple().digits) + len(right.as_tuple().digits) + 2
    with localcontext(Context(prec=digits)):
        return left * right


@dataclass(frozen=True, slots=True)
class ConditionResult:
    """条件1件の結果（D09 §3・§7.3。v0.2）。

    版 5 以上の条件（D24 §3・§4）は、この型を継承した専用の型で記録する（近傍の床
    `NeighborConditionResult`、経路の `PROFIT_FACTOR` の `ProfitFactorResult`、損失の集中
    `LossConcentrationResult`、割り引いた確率 `DeflatedDownsideResult`）。版 4 以下の結果はこの型の
    まま（結末記録の形を変えない）。
    """

    scope: ConditionScope
    fold_index: int | None
    metric: MetricId
    statistic: FoldStatistic | None
    comparator: Comparator
    threshold: Decimal
    observed: Decimal | None
    outcome: ConditionOutcome
    unavailable_reason: MetricUnavailableReason | None

    def __post_init__(self) -> None:
        self._check_shape()
        if not isinstance(self.outcome, ConditionOutcome):
            raise KernelValueError("ConditionResult.outcome must be a ConditionOutcome")
        self._check_outcome()

    def _check_shape(self) -> None:
        if not isinstance(self.scope, ConditionScope):
            raise KernelValueError("ConditionResult.scope must be a ConditionScope")
        expected = {
            ConditionScope.NEIGHBOR_FLOOR: NeighborConditionResult,
            ConditionScope.LOSS_CONCENTRATION: LossConcentrationResult,
            ConditionScope.DEFLATED_DOWNSIDE_RATIO: DeflatedDownsideResult,
        }.get(self.scope)
        if expected is not None and not isinstance(self, expected):
            raise KernelValueError(
                f"a {self.scope.value} ConditionResult is a {expected.__name__} (D24 §9.3)"
            )
        if expected is None and isinstance(
            self, (NeighborConditionResult, LossConcentrationResult, DeflatedDownsideResult)
        ):
            raise KernelValueError(f"{type(self).__name__} の scope が違う: {self.scope.value}")
        if self.scope in (ConditionScope.FOLD_FLOOR, ConditionScope.NEIGHBOR_FLOOR):
            _require_index(self.fold_index, "ConditionResult.fold_index")
            if self.statistic is not None:
                raise KernelValueError(f"a {self.scope.value} ConditionResult has no statistic")
        elif self.scope is ConditionScope.AGGREGATE:
            if self.fold_index is not None:
                raise KernelValueError("an AGGREGATE ConditionResult has no fold_index")
            if not isinstance(self.statistic, FoldStatistic):
                raise KernelValueError("an AGGREGATE ConditionResult needs a FoldStatistic")
        elif self.fold_index is not None or self.statistic is not None:
            raise KernelValueError(
                "a path ConditionResult has no fold_index and no statistic (D09 §7.3 の改訂)"
            )
        if not isinstance(self.metric, MetricId):
            raise KernelValueError("ConditionResult.metric must be a MetricId")
        if not isinstance(self.comparator, Comparator):
            raise KernelValueError("ConditionResult.comparator must be a Comparator")
        _require_decimal(self.threshold, "ConditionResult.threshold")

    def _check_outcome(self) -> None:
        if self.outcome in _V5_OUTCOMES:
            raise KernelValueError(
                f"{self.outcome.value} は版 5 以上の条件の結果の型だけが持つ（D24 の仮置き 17）"
            )
        self._check_compared()

    def _check_unjudged(self) -> None:
        """「判定できない」の形（観測値なし・理由は入力が無い値なし。D24 §9.2）。"""
        if self.observed is not None:
            raise KernelValueError("a NOT_JUDGED ConditionResult has no observed value")
        if self.unavailable_reason is not MetricUnavailableReason.INPUT_NOT_AVAILABLE:
            raise KernelValueError(
                "a NOT_JUDGED ConditionResult carries INPUT_NOT_AVAILABLE (D24 §9.2)"
            )

    def _check_uncomputable(self) -> None:
        if self.observed is not None:
            raise KernelValueError("an UNCOMPUTABLE ConditionResult has no observed value")
        if self.unavailable_reason not in OBSERVATION_SHORTFALL_REASONS:
            raise KernelValueError(
                "an UNCOMPUTABLE ConditionResult carries an observation-shortfall reason (D09 §7.3)"
            )

    def _check_compared(self) -> None:
        if self.outcome is ConditionOutcome.UNCOMPUTABLE:
            if self.observed is not None:
                raise KernelValueError("an UNCOMPUTABLE ConditionResult has no observed value")
            if self.unavailable_reason not in OBSERVATION_SHORTFALL_REASONS:
                raise KernelValueError(
                    "an UNCOMPUTABLE ConditionResult carries an observation-shortfall reason"
                    " (D09 §7.3)"
                )
        else:
            _require_decimal(self.observed, "ConditionResult.observed")
            if self.unavailable_reason is not None:
                raise KernelValueError("a MET / NOT_MET ConditionResult has no unavailable_reason")
            assert self.observed is not None  # noqa: S101  直前で確かめた
            met = _compare(self.observed, self.comparator, self.threshold)
            if met is not (self.outcome is ConditionOutcome.MET):
                raise KernelValueError(
                    f"ConditionResult.outcome {self.outcome.value} contradicts"
                    f" {self.observed} {self.comparator.value} {self.threshold}"
                )


@dataclass(frozen=True, slots=True)
class NeighborConditionResult(ConditionResult):
    """近傍の床 1 件の結果（D24 §3.5・§9.3。決定 139、仮置き 5・17）。

    `scope` は `NEIGHBOR_FLOOR`、`fold_index` はその fold、`neighbor_trial_index` は近傍の試行
    （判定に使える近傍が無い fold の「当てない」は `None`）。`metric`・`comparator`・`threshold` は
    `neighbor_floors.floors` の 1 件（書いた順）。結果の値: 比べて `MET` / `NOT_MET`、観測不足の
    値なしは `UNCOMPUTABLE`、近傍の run の失敗や入力が無い値なしは `NOT_JUDGED`、近傍が無い fold は
    `NOT_APPLICABLE`。主キーは組ごとに `(scope, fold_index, neighbor_trial_index, 条件の書いた順)`。
    """

    neighbor_trial_index: int | None

    def _check_outcome(self) -> None:
        if self.outcome is ConditionOutcome.NOT_APPLICABLE:
            if (
                self.neighbor_trial_index is not None
                or self.observed is not None
                or self.unavailable_reason is not None
            ):
                raise KernelValueError(
                    "近傍の床の「当てない」は近傍の試行・観測値・理由を持たない（D24 §3.5）"
                )
            return
        _require_index(self.neighbor_trial_index, "NeighborConditionResult.neighbor_trial_index")
        if self.outcome is ConditionOutcome.NOT_JUDGED:
            self._check_unjudged()
            return
        self._check_compared()


@dataclass(frozen=True, slots=True)
class ProfitFactorResult(ConditionResult):
    """経路の `PROFIT_FACTOR` の条件の結果（D24 §3.3。決定 137・166、仮置き 4）。

    経路の取引の集合の要約 `profit_factor`（`W`・`L`・件数）から、乗算の形「`W ≥ 閾値 × L`」で
    当てる（割り算の丸めで結果が変わらないように比べる）。負けの取引が無い経路（`L = 0`）は満たす
    （決定 166）。取引も仮決済も 0 件なら観測不足（`UNCOMPUTABLE`・`NO_TRADES`）。`observed` は
    表示用の `W ÷ L`（カーネルの精度で 1 回割る。`L = 0` なら `None`）。
    `scope` は `PATH_AGGREGATE`。
    """

    profit_factor: PathTradeTotals

    def _check_outcome(self) -> None:
        if self.scope is not ConditionScope.PATH_AGGREGATE or self.metric not in PATH_TRADE_METRICS:
            raise KernelValueError("ProfitFactorResult は経路の全体の水準の PROFIT_FACTOR の結果")
        if self.comparator is not Comparator.GE:
            raise KernelValueError("ProfitFactorResult は下限の条件（GE）だけ（D24 §2.1）")
        totals = self.profit_factor
        if not isinstance(totals, PathTradeTotals):
            raise KernelValueError("ProfitFactorResult.profit_factor must be a PathTradeTotals")
        if self.outcome is ConditionOutcome.UNCOMPUTABLE:
            if totals.trade_count != 0:
                raise KernelValueError("取引のある経路の PROFIT_FACTOR は値を持つ（D24 §3.3）")
            self._check_uncomputable()
            if self.unavailable_reason is not MetricUnavailableReason.NO_TRADES:
                raise KernelValueError("取引も仮決済も無い経路の PROFIT_FACTOR は NO_TRADES")
            return
        if self.outcome not in (ConditionOutcome.MET, ConditionOutcome.NOT_MET):
            raise KernelValueError(f"ProfitFactorResult は {self.outcome.value} を持たない")
        if totals.trade_count == 0:
            raise KernelValueError("取引も仮決済も無い経路の PROFIT_FACTOR は値なし（D24 §3.3）")
        if self.unavailable_reason is not None:
            raise KernelValueError("a MET / NOT_MET ConditionResult has no unavailable_reason")
        wins = totals.wins.amount
        losses = totals.losses.amount
        if losses == 0:
            if self.observed is not None:
                raise KernelValueError("負けの取引が無い経路の PROFIT_FACTOR は表示の値を持たない")
            met = True
        else:
            with localcontext(kernel_context()):
                shown = wins / losses
            if self.observed != shown:
                raise KernelValueError("ProfitFactorResult.observed は W ÷ L（カーネルの精度）")
            met = wins >= _exact_product(self.threshold, losses)
        if met is not (self.outcome is ConditionOutcome.MET):
            raise KernelValueError(
                f"ProfitFactorResult.outcome {self.outcome.value} contradicts"
                f" W {wins} >= {self.threshold} × L {losses}"
            )


@dataclass(frozen=True, slots=True)
class LossConcentrationDetail:
    """損失の集中の材料（D24 §3.4・§9.3。決定 136・160、仮置き 3）。

    - `worst_fold_loss`: 最悪の fold の損失 `Lw = max_k max(0, −R_k)`（`R_k` は検証結果のある
      fold の独立口座の run の `worst_fold_metric`。求まらなければ `None`）。
    - `worst_fold_index`: `Lw > 0` のときその fold（同じ値なら番号の小さい fold）。それ以外は
      `None`。
    - `path_net_return`: 経路の全体の純収益率 `P`（値なしなら `None`）。
    - `applies_when_at_least`: 当てる閾（`applies_when_path_net_return_at_least`）。
    - `folds`: `Lw` に入れた fold の数。
    """

    worst_fold_loss: Decimal | None
    worst_fold_index: int | None
    path_net_return: Decimal | None
    applies_when_at_least: Decimal
    folds: int

    def __post_init__(self) -> None:
        for label in ("worst_fold_loss", "path_net_return"):
            value = getattr(self, label)
            if value is not None:
                _require_decimal(value, f"LossConcentrationDetail.{label}")
        if self.worst_fold_loss is not None and self.worst_fold_loss < 0:
            raise KernelValueError("LossConcentrationDetail.worst_fold_loss は 0 以上")
        _require_decimal(
            self.applies_when_at_least, "LossConcentrationDetail.applies_when_at_least"
        )
        _require_count(self.folds, "LossConcentrationDetail.folds")
        if self.worst_fold_index is not None:
            _require_index(self.worst_fold_index, "LossConcentrationDetail.worst_fold_index")
            if self.worst_fold_loss is None or self.worst_fold_loss == 0:
                raise KernelValueError("最悪の fold は損失が正のときだけ持つ")


@dataclass(frozen=True, slots=True)
class LossConcentrationResult(ConditionResult):
    """損失の集中の結果（D24 §3.4。決定 136・160）。

    `scope` は `LOSS_CONCENTRATION`、`metric` は `worst_fold_metric`、`comparator` は `LE`、
    `threshold` は倍数（`max_multiple_of_path_net`）、`observed` は `Lw`。比べ方は乗算の形
    「`Lw ≤ 倍数 × P`」（丸めない）。`P` が当てる閾に届かなければ `NOT_APPLICABLE`（理由「経路の
    純利益が当てる閾に届かない」。仮置き 17）。`P` か `R_k` の値なしは、その理由に従う
    （観測不足は `UNCOMPUTABLE`、入力が無ければ `NOT_JUDGED`）。
    """

    loss_concentration: LossConcentrationDetail

    def _check_outcome(self) -> None:
        detail = self.loss_concentration
        if not isinstance(detail, LossConcentrationDetail):
            raise KernelValueError("LossConcentrationResult.loss_concentration の型が違う")
        if self.comparator is not Comparator.LE:
            raise KernelValueError("損失の集中は LE で比べる（D24 §3.4）")
        if self.observed != detail.worst_fold_loss and not (
            self.outcome in (ConditionOutcome.UNCOMPUTABLE, ConditionOutcome.NOT_JUDGED)
            and self.observed is None
        ):
            raise KernelValueError("LossConcentrationResult.observed は最悪の fold の損失")
        if self.outcome is ConditionOutcome.NOT_APPLICABLE:
            if self.unavailable_reason is not None:
                raise KernelValueError("損失の集中の「当てない」は値なしの理由を持たない")
            net = detail.path_net_return
            if net is None or net >= detail.applies_when_at_least:
                raise KernelValueError(
                    "損失の集中を当てないのは経路の純収益率が当てる閾に届かないときだけ（D24 §3.4）"
                )
            return
        if self.outcome is ConditionOutcome.NOT_JUDGED:
            self._check_unjudged()
            return
        if self.outcome is ConditionOutcome.UNCOMPUTABLE:
            self._check_uncomputable()
            return
        if self.unavailable_reason is not None:
            raise KernelValueError("a MET / NOT_MET ConditionResult has no unavailable_reason")
        loss = detail.worst_fold_loss
        net = detail.path_net_return
        if loss is None or net is None or net < detail.applies_when_at_least:
            raise KernelValueError("損失の集中を比べるのは Lw と P があり P が閾以上のときだけ")
        met = loss <= _exact_product(self.threshold, net)
        if met is not (self.outcome is ConditionOutcome.MET):
            raise KernelValueError(
                f"LossConcentrationResult.outcome {self.outcome.value} contradicts"
                f" Lw {loss} <= {self.threshold} × P {net}"
            )


@dataclass(frozen=True, slots=True)
class DeflatedDownsideResult(ConditionResult):
    """試行数で割り引いた確率の結果（D24 §4。決定 140・161〜163、仮置き 6〜10）。

    `scope` は `DEFLATED_DOWNSIDE_RATIO`、`metric` は材料の指標 `ANNUALIZED_DOWNSIDE_RATIO`（#23。
    条件には書けない指標で、ここでは材料の名前として持つ）、`comparator` は `GE`、`threshold` は
    `min_probability`、`observed` は確率 `P_d`。`deflated_downside` は材料と結果（M・ρ̄・外した対の
    数・N・V・S・σ・S*・P_d）。
    """

    deflated_downside: DeflatedDownsideDetail

    def _check_outcome(self) -> None:
        detail = self.deflated_downside
        if not isinstance(detail, DeflatedDownsideDetail):
            raise KernelValueError("DeflatedDownsideResult.deflated_downside の型が違う")
        if self.metric is not MetricId.ANNUALIZED_DOWNSIDE_RATIO or self.comparator is not (
            Comparator.GE
        ):
            raise KernelValueError("割り引いた確率の結果は #23 を材料に GE で比べる（D24 §4.4）")
        if self.outcome is ConditionOutcome.NOT_APPLICABLE:
            raise KernelValueError("割り引いた確率は「当てない」を持たない（D24 §9.2）")
        if self.unavailable_reason is not detail.unavailable_reason:
            raise KernelValueError("DeflatedDownsideResult の値なしの理由が材料と違う")
        if self.outcome is ConditionOutcome.NOT_JUDGED:
            self._check_unjudged()
            return
        if self.observed != detail.probability:
            raise KernelValueError("DeflatedDownsideResult.observed は確率 P_d")
        self._check_compared()


class SufficiencyShortfallKind(Enum):
    """証拠不足の理由の種類（D09 §3・§7.8。v0.2）。"""

    FOLD_TRADES_BELOW = "FOLD_TRADES_BELOW"
    #: 取引が少ない fold で最低条件を割ったが、観測不足のため判定できない（Q16 決定）。
    FLOOR_NOT_MET_TRADES_BELOW = "FLOOR_NOT_MET_TRADES_BELOW"
    TOTAL_TRADES_BELOW = "TOTAL_TRADES_BELOW"
    METRIC_UNCOMPUTABLE = "METRIC_UNCOMPUTABLE"
    NO_CANDIDATE_METRIC_UNAVAILABLE = "NO_CANDIDATE_METRIC_UNAVAILABLE"
    #: 検証の合計の取引件数が方針上の最低件数に届かないまま、fold か経路の最低条件（ドローダウン）
    #: を割った（D13 §5.5 の手順 3、D13-14 (a)、仮置き 13、実装 PR の仮置き 50）。`fold_index` と
    #: `trial_index` は fold の違反ならその fold と試行、経路の違反なら `None`。`metric` は割った
    #: 条件の指標、`required` / `observed` は検証の合計の件数の要件と観測。
    FLOOR_BREACHED_TOTAL_TRADES_BELOW = "FLOOR_BREACHED_TOTAL_TRADES_BELOW"


_TRADE_SHORTFALLS: Final = frozenset(
    {
        SufficiencyShortfallKind.FOLD_TRADES_BELOW,
        SufficiencyShortfallKind.FLOOR_NOT_MET_TRADES_BELOW,
        SufficiencyShortfallKind.TOTAL_TRADES_BELOW,
    }
)

#: 経路について記録しうる（`fold_index` が `None` でよい）理由（2026-10-21 改訂）。
_PATH_CAPABLE_SHORTFALLS: Final = frozenset(
    {
        SufficiencyShortfallKind.METRIC_UNCOMPUTABLE,
        SufficiencyShortfallKind.FLOOR_BREACHED_TOTAL_TRADES_BELOW,
    }
)


@dataclass(frozen=True, slots=True)
class SufficiencyShortfall:
    """証拠不足の理由1件（D09 §3・§7.8。v0.2）。

    主キーは `(kind, fold_index, trial_index, metric, reason)`（D09 §12）。件数の不足は
    `required` と `observed` を、指標の値なしは `metric` と `reason` を持つ。
    """

    kind: SufficiencyShortfallKind
    fold_index: int | None
    trial_index: int | None
    metric: MetricId | None
    reason: MetricUnavailableReason | None
    required: int | None
    observed: int | None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, SufficiencyShortfallKind):
            raise KernelValueError("SufficiencyShortfall.kind must be a SufficiencyShortfallKind")
        if self.kind is SufficiencyShortfallKind.TOTAL_TRADES_BELOW:
            if self.fold_index is not None or self.trial_index is not None:
                raise KernelValueError("TOTAL_TRADES_BELOW has no fold_index / trial_index")
        elif self.kind in _PATH_CAPABLE_SHORTFALLS and self.fold_index is None:
            # 経路の条件・指標の不足（2026-10-21 改訂）は fold と試行を持たない。
            if self.trial_index is not None:
                raise KernelValueError(f"a path {self.kind.value} has no trial_index")
        else:
            _require_index(self.fold_index, "SufficiencyShortfall.fold_index")
            _require_index(self.trial_index, "SufficiencyShortfall.trial_index")
        if self.kind is SufficiencyShortfallKind.FLOOR_BREACHED_TOTAL_TRADES_BELOW:
            if not isinstance(self.metric, MetricId) or self.reason is not None:
                raise KernelValueError(
                    "FLOOR_BREACHED_TOTAL_TRADES_BELOW carries the breached metric and no reason"
                )
            _require_count(self.required, "SufficiencyShortfall.required")
            _require_count(self.observed, "SufficiencyShortfall.observed")
            assert self.required is not None and self.observed is not None  # noqa: S101
            if not self.observed < self.required:
                raise KernelValueError(
                    "FLOOR_BREACHED_TOTAL_TRADES_BELOW: the total is not below the requirement"
                )
        elif self.kind in _TRADE_SHORTFALLS:
            if self.metric is not None or self.reason is not None:
                raise KernelValueError(f"{self.kind.value} has no metric / reason")
            _require_count(self.required, "SufficiencyShortfall.required")
            _require_count(self.observed, "SufficiencyShortfall.observed")
            assert self.required is not None and self.observed is not None  # noqa: S101
            if not self.observed < self.required:
                raise KernelValueError(
                    f"{self.kind.value}: observed {self.observed} is not below the requirement"
                    f" {self.required}"
                )
        else:
            if not isinstance(self.metric, MetricId):
                raise KernelValueError(f"{self.kind.value} needs a MetricId")
            if self.reason not in OBSERVATION_SHORTFALL_REASONS:
                raise KernelValueError(
                    f"{self.kind.value} needs an observation-shortfall reason (D09 §7.3)"
                )
            if self.required is not None or self.observed is not None:
                raise KernelValueError(f"{self.kind.value} has no required / observed count")

    @property
    def key(self) -> tuple[int, int, int, int, int]:
        """主キーの整列鍵（D09 §12）。列挙は宣言順、`None` は先頭。"""
        return (
            _ordinal(self.kind),
            -1 if self.fold_index is None else self.fold_index,
            -1 if self.trial_index is None else self.trial_index,
            -1 if self.metric is None else _ordinal(self.metric),
            -1 if self.reason is None else _ordinal(self.reason),
        )


@dataclass(frozen=True, slots=True)
class FrequencyAssessment:
    """頻度区分の結果（D09 §3・§7.8。v0.2）。"""

    class_name: str
    train_trade_count: int
    train_seconds: int

    def __post_init__(self) -> None:
        if not isinstance(self.class_name, str) or not _CLASS_NAME.fullmatch(self.class_name):
            raise KernelValueError("FrequencyAssessment.class_name must be a frequency class name")
        _require_count(self.train_trade_count, "FrequencyAssessment.train_trade_count")
        _require_count(self.train_seconds, "FrequencyAssessment.train_seconds")
        if self.train_seconds == 0:
            raise KernelValueError("FrequencyAssessment.train_seconds must be > 0")

    @property
    def trades_per_365d(self) -> Decimal:
        """365 日あたりの取引頻度 `r`（D09 §7.8。カーネル精度で1回割る）。"""
        return trades_per_365d(self.train_trade_count, self.train_seconds)


class FoldVerdict(Enum):
    """fold の判定（D09 §3・§7.3。v0.2）。"""

    FLOORS_MET = "FLOORS_MET"
    FLOOR_BREACHED = "FLOOR_BREACHED"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    NO_ELIGIBLE_TRIAL = "NO_ELIGIBLE_TRIAL"
    INCOMPLETE = "INCOMPLETE"


class SearchVerdict(Enum):
    """実験の判定（D09 §0.2・§3・§7.3。v0.2）。「合格」と呼ばない。"""

    #: 共通基準を満たす（用途が `STANDARD` のときだけ）。
    MEETS_STANDARD = "MEETS_STANDARD"
    #: 共通基準を満たさない。
    BELOW_STANDARD = "BELOW_STANDARD"
    #: 証拠不足。
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    #: 判定できない。
    INCOMPLETE = "INCOMPLETE"
    #: 機構の確認で条件をすべて満たした（用途が `MECHANISM_CHECK` のときだけ。Q33 決定）。
    MET_IN_MECHANISM_CHECK = "MET_IN_MECHANISM_CHECK"


class ProfitabilityAxis(Enum):
    """収益性・リスクの軸（D13 §5.5、D09 §7.3 の 2026-10-21 改訂。仮置き 7・実装 PR の 50）。"""

    #: 正式条件の観測値がすべて満たす側（全体の純収益率 > 0、全体と各 fold の最大ドローダウン率
    #: ≤ 0.30 など。研究ポリシーの条件の結果がすべて `MET`）。
    MET = "MET"
    #: どれかの条件の観測値が満たさない側。
    NOT_MET = "NOT_MET"
    #: 判定できない（fold か経路が「判定できない」、または条件の観測値が無い）。
    NOT_JUDGED = "NOT_JUDGED"


class EvidenceAxis(Enum):
    """証拠の軸（D13 §5.5。仮置き 7・実装 PR の 50）。理由は `SufficiencyShortfall` に残す。"""

    SUFFICIENT = "SUFFICIENT"
    INSUFFICIENT = "INSUFFICIENT"


@dataclass(frozen=True, slots=True)
class VariantOutcome:
    """組ごとの結末記録の探索の項目（D09 §3・§10.6 の 2026-10-21 改訂。実装 PR の仮置き 63）。

    v0.2 の `SearchOutcome` の組ごとの値（選定・fold の判定・実験の判定・頻度区分・条件ごとの
    結果・証拠不足の理由・試行の状態の件数）に、2 軸の値と保留の印（D13 §5.5）と経路の要約
    （D13 §4.6 の表 3）を足したもの。`hold` は保留の印で、判定が「証拠不足」でなければ `None`。
    判定が「証拠不足」のときは収益性・リスクの軸から 3 状態になる（要決定 3。2026-10-22）:
    軸が `MET` なら `True`（保留）、`NOT_MET` なら `False`（保留にしない）、`NOT_JUDGED`（経路の
    指標か、fold・近傍の床が値なし）なら `None`（値なし。収益性は判定できない（観測不足））。
    判定の 4 値は変えない。
    """

    variant: Variant
    selections: tuple[FoldSelection, ...]
    fold_verdicts: tuple[tuple[int, FoldVerdict], ...]
    verdict: SearchVerdict
    frequency: FrequencyAssessment | None
    condition_results: tuple[ConditionResult, ...]
    shortfalls: tuple[SufficiencyShortfall, ...]
    trial_counts: tuple[tuple[TrialStatus, int], ...]
    purpose: StandardPurpose
    profitability: ProfitabilityAxis
    evidence: EvidenceAxis
    hold: bool | None
    path: PathSummary

    def __post_init__(self) -> None:
        if not isinstance(self.variant, Variant):
            raise KernelValueError("VariantOutcome.variant must be a Variant")
        if not isinstance(self.selections, tuple) or not all(
            isinstance(item, FoldSelection) for item in self.selections
        ):
            raise KernelValueError("VariantOutcome.selections must be a tuple of FoldSelection")
        fold_indices = [item.fold_index for item in self.selections]
        if not fold_indices or fold_indices != list(range(len(fold_indices))):
            raise KernelValueError("VariantOutcome.selections は fold_index 0 からの連番")
        if not isinstance(self.fold_verdicts, tuple) or not all(
            isinstance(entry, tuple) and len(entry) == 2 and isinstance(entry[1], FoldVerdict)
            for entry in self.fold_verdicts
        ):
            raise KernelValueError("VariantOutcome.fold_verdicts must be (int, FoldVerdict) pairs")
        if [entry[0] for entry in self.fold_verdicts] != fold_indices:
            raise KernelValueError("VariantOutcome.fold_verdicts は selections と同じ fold の順")
        if not isinstance(self.verdict, SearchVerdict):
            raise KernelValueError("VariantOutcome.verdict must be a SearchVerdict")
        if not isinstance(self.purpose, StandardPurpose):
            raise KernelValueError("VariantOutcome.purpose must be a StandardPurpose")
        _require_verdict_purpose(self.verdict, self.purpose)
        has_selected = any(item.selected_trial_index is not None for item in self.selections)
        if self.frequency is None:
            if has_selected:
                raise KernelValueError(
                    "VariantOutcome.frequency は選んだ試行のある fold があれば値を持つ（D09 §3）"
                )
        elif not isinstance(self.frequency, FrequencyAssessment) or not has_selected:
            raise KernelValueError(
                "VariantOutcome.frequency は選んだ試行のある fold が無ければ None（D09 §3）"
            )
        if not isinstance(self.condition_results, tuple) or not all(
            isinstance(item, ConditionResult) for item in self.condition_results
        ):
            raise KernelValueError("VariantOutcome.condition_results must be ConditionResult")
        if not isinstance(self.shortfalls, tuple) or not all(
            isinstance(item, SufficiencyShortfall) for item in self.shortfalls
        ):
            raise KernelValueError("VariantOutcome.shortfalls must be SufficiencyShortfall")
        keys = [item.key for item in self.shortfalls]
        if keys != sorted(set(keys)):
            raise KernelValueError(
                "VariantOutcome.shortfalls は主キー (kind, fold_index, trial_index, metric,"
                " reason) の昇順で重複なし（D09 §12）"
            )
        if not isinstance(self.trial_counts, tuple) or not all(
            isinstance(entry, tuple) and len(entry) == 2 for entry in self.trial_counts
        ):
            raise KernelValueError("VariantOutcome.trial_counts must be (TrialStatus, int) pairs")
        if [entry[0] for entry in self.trial_counts] != list(TrialStatus):
            raise KernelValueError(
                "VariantOutcome.trial_counts は TrialStatus の宣言順に全状態（0件も出す。D09 §3）"
            )
        for entry in self.trial_counts:
            _require_count(entry[1], "VariantOutcome.trial_counts")
        if not isinstance(self.profitability, ProfitabilityAxis):
            raise KernelValueError("VariantOutcome.profitability must be a ProfitabilityAxis")
        if not isinstance(self.evidence, EvidenceAxis):
            raise KernelValueError("VariantOutcome.evidence must be an EvidenceAxis")
        if (self.evidence is EvidenceAxis.INSUFFICIENT) != bool(self.shortfalls):
            raise KernelValueError("証拠の軸は理由があるときだけ INSUFFICIENT（D13 §5.5）")
        if self.verdict is SearchVerdict.INSUFFICIENT_EVIDENCE:
            if self.hold is not hold_mark_of(self.profitability):
                raise KernelValueError(
                    "保留の印は、証拠不足で収益性・リスクの軸が MET なら True・NOT_MET なら False・"
                    "NOT_JUDGED なら None（D13 §5.5、要決定 3）"
                )
        elif self.hold is not None:
            raise KernelValueError("保留の印は判定が証拠不足のときだけ値を持つ（D13 §5.5）")
        if not isinstance(self.path, PathSummary):
            raise KernelValueError("VariantOutcome.path must be a PathSummary")
        covered = [fold for row in self.path.segments for fold in row.fold_indices]
        if covered != fold_indices[: len(covered)]:
            raise KernelValueError("経路の区間の fold が選定記録の fold の先頭からの並びと合わない")
        if self.path.end is PathEnd.COMPLETED and covered != fold_indices:
            raise KernelValueError("完了した経路は全 fold を区間に持つ（D13 §4.6）")


@dataclass(frozen=True, slots=True)
class CombinedVerdict:
    """組の判定（標準・候補の 2 組の判定の合わせ方。D09 §7.12、D13 §6.4。仮置き 8、実装 PR の
    仮置き 50）。

    `split` は「組の間で割れた」（両組とも判定が出て片方だけが満たす）とき `True`。`hold` は組の
    保留の印で、組の判定が「証拠不足」でなければ `None`。「証拠不足」のときは `True`（保留）・
    `False`（保留にしない）・`None`（値なし。収益性を判定できない組がある（要決定 3）か、候補の組を
    実行していない（D68 §8 の仮決定 4））。
    """

    verdict: SearchVerdict
    split: bool
    hold: bool | None

    def __post_init__(self) -> None:
        if not isinstance(self.verdict, SearchVerdict):
            raise KernelValueError("CombinedVerdict.verdict must be a SearchVerdict")
        if not isinstance(self.split, bool):
            raise KernelValueError("CombinedVerdict.split must be a bool")
        if self.split and self.verdict is not SearchVerdict.INSUFFICIENT_EVIDENCE:
            raise KernelValueError("組の間で割れた組の判定は証拠不足（D09 §7.12 の 3）")
        if self.verdict is not SearchVerdict.INSUFFICIENT_EVIDENCE and self.hold is not None:
            raise KernelValueError("組の保留の印は組の判定が証拠不足のときだけ値を持つ")
        if self.hold is not None and not isinstance(self.hold, bool):
            raise KernelValueError("CombinedVerdict.hold must be a bool or None")


_MET_VERDICTS: Final = frozenset(
    {SearchVerdict.MEETS_STANDARD, SearchVerdict.MET_IN_MECHANISM_CHECK}
)


def hold_mark_of(profitability: ProfitabilityAxis) -> bool | None:
    """判定が「証拠不足」のときの保留の印（D13 §5.5、要決定 3。2026-10-22）。

    収益性・リスクの軸が `MET` なら `True`（保留）、`NOT_MET` なら `False`（保留にしない）、
    `NOT_JUDGED` なら `None`（値なし。収益性は判定できない（観測不足））。
    """
    if profitability is ProfitabilityAxis.MET:
        return True
    if profitability is ProfitabilityAxis.NOT_MET:
        return False
    return None


def _combined_hold(items: Sequence[VariantOutcome]) -> bool | None:
    """「満たす」でない組の保留の印から組の保留の印を作る（実装 PR の仮置き 72）。

    「満たさない」の組か、保留の印が `False` の組があれば `False`。それ以外で印が値なしの組が
    あれば `None`（値なし）。すべて `True` なら `True`。
    """
    marks = [False if item.verdict is SearchVerdict.BELOW_STANDARD else item.hold for item in items]
    if any(mark is False for mark in marks):
        return False
    if any(mark is None for mark in marks):
        return None
    return True


def combine_verdicts(standard: VariantOutcome, candidate: VariantOutcome | None) -> CombinedVerdict:
    """組の判定（D09 §7.12 の順。最初に当てはまるもの）。

    0. 候補の組を実行していない（`None`。D68 §3.3）→ 標準の組の区分のまま。割れたとはせず、組の
       保留の印は値なし。標準の組が「満たす」なら、候補の組の結果が要るので構造エラー。

    1. どちらかの組が「判定できない」→ 判定できない。
    2. 両組が「満たす」（用途が機構の確認なら「機構の確認で条件をすべて満たした」）→ 満たす。
    3. 片方の組だけが「満たす」→ 証拠不足（組の間で割れた）。
    4. どちらかの組が「満たさない」→ 満たさない。
    5. それ以外（両組が「証拠不足」）→ 証拠不足。

    組の保留の印: 組の判定が証拠不足で、どちらの組も「満たさない」でなく、「満たす」でない組が
    すべて保留の印を持つとき `True`。印が値なしの組があり、`False` の組が無ければ `None`（値なし。
    要決定 3、実装 PR の仮置き 72）。
    """
    if not isinstance(standard, VariantOutcome) or not isinstance(candidate, VariantOutcome | None):
        raise KernelValueError("combine_verdicts requires VariantOutcome values")
    if standard.variant is not Variant.STANDARD or (
        candidate is not None and candidate.variant is not Variant.CANDIDATE
    ):
        raise KernelValueError("combine_verdicts requires the standard and the candidate outcome")
    if candidate is None:
        if standard.verdict in _MET_VERDICTS:
            raise KernelValueError("標準の組が「満たす」なら、候補の組の結果も要る（D68 §3.3）")
        return CombinedVerdict(verdict=standard.verdict, split=False, hold=None)
    if standard.purpose is not candidate.purpose:
        raise KernelValueError("both variants are judged against the same research policy")
    pair = (standard, candidate)
    verdicts = (standard.verdict, candidate.verdict)
    if SearchVerdict.INCOMPLETE in verdicts:
        return CombinedVerdict(verdict=SearchVerdict.INCOMPLETE, split=False, hold=None)
    met = [item.verdict in _MET_VERDICTS for item in pair]
    if all(met):
        return CombinedVerdict(verdict=standard.verdict, split=False, hold=None)
    if any(met):
        other = pair[1] if met[0] else pair[0]
        return CombinedVerdict(
            verdict=SearchVerdict.INSUFFICIENT_EVIDENCE, split=True, hold=_combined_hold((other,))
        )
    if SearchVerdict.BELOW_STANDARD in verdicts:
        return CombinedVerdict(verdict=SearchVerdict.BELOW_STANDARD, split=False, hold=None)
    return CombinedVerdict(
        verdict=SearchVerdict.INSUFFICIENT_EVIDENCE,
        split=False,
        hold=_combined_hold(pair),
    )


def _require_verdict_purpose(verdict: SearchVerdict, purpose: StandardPurpose) -> None:
    if verdict is SearchVerdict.MEETS_STANDARD and purpose is not StandardPurpose.STANDARD:
        raise KernelValueError(
            "MEETS_STANDARD は用途が STANDARD の評価基準でだけ出る（D09 §7.3 の手順4。Q33）"
        )
    if (
        verdict is SearchVerdict.MET_IN_MECHANISM_CHECK
        and purpose is not StandardPurpose.MECHANISM_CHECK
    ):
        raise KernelValueError(
            "MET_IN_MECHANISM_CHECK は用途が MECHANISM_CHECK の評価基準でだけ出る（Q33）"
        )


@dataclass(frozen=True, slots=True)
class SearchOutcome:
    """結末記録の探索の項目（D09 §3・§10.6。2026-10-21 改訂: 組ごとの値と組の判定を持つ）。

    `variants` は組ごとの値（`VariantOutcome`。実行していない候補の組は `None`。D68 §3.3）、
    `combined` は組の判定（1 実行に 1 つ。D09 §7.12）、`ledger_execution` は試行台帳の実行番号、
    `purpose` は評価基準の用途。
    """

    variants: RunVariants[VariantOutcome]
    combined: CombinedVerdict
    ledger_execution: int
    purpose: StandardPurpose

    def __post_init__(self) -> None:
        if not isinstance(self.variants, RunVariants):
            raise KernelValueError("SearchOutcome.variants must be RunVariants[VariantOutcome]")
        self.variants.require(VariantOutcome, "SearchOutcome.variants")
        for variant, item in self.variants.items():
            if item.variant is not variant:
                raise KernelValueError("SearchOutcome.variants の組と中身の組が違う")
        if not isinstance(self.combined, CombinedVerdict):
            raise KernelValueError("SearchOutcome.combined must be a CombinedVerdict")
        if not isinstance(self.purpose, StandardPurpose):
            raise KernelValueError("SearchOutcome.purpose must be a StandardPurpose")
        if any(item.purpose is not self.purpose for _, item in self.variants.items()):
            raise KernelValueError("SearchOutcome: 組の用途が実験の用途と違う")
        if self.combined != combine_verdicts(self.variants.standard, self.variants.candidate):
            raise KernelValueError("SearchOutcome.combined は組の判定から導いた値（D09 §7.12）")
        _require_ledger_execution(self.ledger_execution)

    @property
    def verdict(self) -> SearchVerdict:
        """組の判定（実験全体の判定。D09 §7.12）。"""
        return self.combined.verdict


@dataclass(frozen=True, slots=True)
class FoldEvidence:
    """fold 1つの判定の入力（D09 §7.3）。全 fold が終端した後に組み立てる。

    `selection` は保存済みの選定記録、`train_units` はその fold の選定区間の全試行の結果
    （候補なしの fold の証拠不足の理由に、観測不足の指標と理由を出すために使う）、
    `validation` は選んだ試行の検証区間の単位の結果（候補なしの fold は `None`）。
    """

    fold: Fold
    selection: FoldSelection
    train_units: tuple[TrainUnitEvaluation, ...]
    validation: ValidationUnitEvaluation | None

    def __post_init__(self) -> None:
        if not isinstance(self.fold, Fold):
            raise KernelValueError("FoldEvidence.fold must be a Fold")
        if not isinstance(self.selection, FoldSelection):
            raise KernelValueError("FoldEvidence.selection must be a FoldSelection")
        if self.selection.fold_index != self.fold.fold_index:
            raise KernelValueError("FoldEvidence: 選定記録と fold の番号が違う")
        if not isinstance(self.train_units, tuple) or not all(
            isinstance(item, TrainUnitEvaluation) for item in self.train_units
        ):
            raise KernelValueError("FoldEvidence.train_units must be TrainUnitEvaluation")
        selected = self.selection.selected_trial_index
        if selected is None:
            if self.validation is not None:
                raise KernelValueError("候補なしの fold は検証区間の単位を持たない（D09 §10.4）")
        elif not isinstance(self.validation, ValidationUnitEvaluation):
            raise KernelValueError("選んだ試行のある fold は検証区間の単位の結果を持つ（D09 §7.7）")
        elif self.validation.trial_index != selected:
            raise KernelValueError("検証区間の単位は選んだ試行のもの（D09 §7.7）")
        units: tuple[_UnitEvaluation, ...] = (
            *self.train_units,
            *(() if self.validation is None else (self.validation,)),
        )
        if any(item.fold_index != self.fold.fold_index for item in units):
            raise KernelValueError(
                f"FoldEvidence: fold {self.fold.fold_index} に別の fold の単位の結果がある"
            )

    @property
    def unit_statuses(self) -> tuple[TrialStatus, ...]:
        """この fold の全単位の状態（選定区間の全試行と、選んだ試行の検証区間。D09 §10.4）。"""
        validation = () if self.validation is None else (self.validation.status,)
        return (*(item.status for item in self.train_units), *validation)


@dataclass(frozen=True, slots=True)
class LossSideEvidence:
    """研究ポリシーの版 5 以上の判定の追加の入力（D24 §3.5・§4。実装 PR 4-2）。

    - `neighbors`: 試行ごとの近傍の試行の番号（添字が `trial_index`。`grid_neighbors` の値）。
    - `deflated`: 割り引いた確率の入力（経路の日次の収益率・試行の数・選定の区間の試行ごとの日次の
      収益率）。経路が判定できないで終えた組は `None`（経路の条件を作らない）。

    **局面を持たない**（D24 の仮置き 15、RP5-16）。判定の関数はこの型と評価基準・fold の入力・経路の
    要約だけを受け取り、局面の付与の結果を渡す経路が無い。
    """

    neighbors: tuple[tuple[int, ...], ...]
    deflated: DeflatedDownsideInputs | None

    def __post_init__(self) -> None:
        if not isinstance(self.neighbors, tuple) or not self.neighbors:
            raise KernelValueError("LossSideEvidence.neighbors must be a non-empty tuple")
        count = len(self.neighbors)
        for index, entry in enumerate(self.neighbors):
            if not isinstance(entry, tuple):
                raise KernelValueError("LossSideEvidence.neighbors holds tuples of trial indices")
            for item in entry:
                _require_index(item, "LossSideEvidence.neighbors")
                if item >= count or item == index:
                    raise KernelValueError(f"試行 {index} の近傍 {item} が試行の範囲の外か自分自身")
            if len(set(entry)) != len(entry):
                raise KernelValueError(f"試行 {index} の近傍に同じ試行が 2 回ある")
        if self.deflated is not None and not isinstance(self.deflated, DeflatedDownsideInputs):
            raise KernelValueError("LossSideEvidence.deflated must be DeflatedDownsideInputs")


def grid_neighbors(plan: SearchPlan) -> tuple[tuple[int, ...], ...]:
    """格子の試行ごとの近傍（D09 §8 の 2、D24 §3.5。決定 139）。

    近傍は、選んだ試行と格子の 1 つの軸だけが書いた順で 1 段隣（直前・直後）の試行（値の大小では
    並べない。端の値は隣が 1 つ）。並びは軸の順（`(instance_id, parameter)` の昇順）に、各軸で
    直前 → 直後。試行の番号は `enumerate_assignments` と同じ直積の順（後ろの軸ほど速く変わる）から
    計算する。
    探索しない計画（`NONE`）は試行 1 つで近傍を持たない。
    """
    if not isinstance(plan, SearchPlan):
        raise KernelValueError("grid_neighbors requires a SearchPlan")
    sizes = [len(axis.values) for axis in plan.axes]
    strides: list[int] = []
    stride = 1
    for size in reversed(sizes):
        strides.append(stride)
        stride *= size
    strides.reverse()
    found: list[tuple[int, ...]] = []
    for index in range(plan.trial_count):
        positions = [(index // step) % size for step, size in zip(strides, sizes, strict=True)]
        neighbors: list[int] = []
        for position, size, step in zip(positions, sizes, strides, strict=True):
            if position > 0:
                neighbors.append(index - step)
            if position < size - 1:
                neighbors.append(index + step)
        found.append(tuple(neighbors))
    return tuple(found)


# --- 内部の補助関数 -------------------------------------------------------------


def _ordinal(member: Enum) -> int:
    return list(type(member)).index(member)


def _compare(observed: Decimal, comparator: Comparator, threshold: Decimal) -> bool:
    """`observed comparator threshold` が成り立つか（D09 §7.2・§7.3。`Decimal` で比べる）。"""
    if comparator is Comparator.GE:
        return observed >= threshold
    if comparator is Comparator.GT:
        return observed > threshold
    if comparator is Comparator.LE:
        return observed <= threshold
    return observed < threshold


def _numeric(value: MetricValue) -> Decimal | None:
    """比較に使う数値（D09 §7.1）。比率はその値、金額は金額の数値。値なしは `None`。"""
    if isinstance(value, RatioValue):
        return value.ratio
    if isinstance(value, AmountValue):
        return value.amount.amount
    if isinstance(value, Unavailable):
        return None
    # E1 で比率か金額の指標しか条件と選定に書けないので、ここには来ない。
    raise KernelValueError(f"the metric kind {value.kind.value} cannot be compared (D09 §7.1)")


def _trade_count(unit: _UnitEvaluation) -> int:
    value = unit.value_of(MetricId.TRADE_COUNT)
    if not isinstance(value, CountValue):
        raise KernelValueError(f"unit {unit.trial_index} の TRADE_COUNT が件数でない（D07 §5.2）")
    return value.count


def _unavailable_reason(value: MetricValue) -> MetricUnavailableReason | None:
    return value.reason if isinstance(value, Unavailable) else None


def _selection_metrics(rule: SelectionRule) -> tuple[MetricId, ...]:
    """選定の `metric` と足切りの指標（書いた順。重複なし）。"""
    return tuple(dict.fromkeys((rule.metric, *(item.metric for item in rule.eligibility))))


def _judged_metrics(rule: ValidationRule) -> tuple[MetricId, ...]:
    """判定に使う指標（最低条件と集約条件に現れる指標。書いた順。重複なし。D09 §7.3）。"""
    return tuple(
        dict.fromkeys(
            (*(item.metric for item in rule.fold_floors), *(item.metric for item in rule.aggregate))
        )
    )


def median_of(values: Sequence[Decimal]) -> Decimal:
    """中央値（D09 §7.3 の `MEDIAN`）。偶数個なら中央の2つの平均をカーネル精度で1回割る。

    判定の集約条件と、レポートの頑健性の表（D09 §8。fold 間のばらつきの中央値）が同じ規則を
    使う。値が無ければ構造エラー（値なしの扱いは呼び出し側が決める）。
    """
    items = tuple(values)
    if not items:
        raise KernelValueError("median_of requires at least one value")
    if not all(isinstance(item, Decimal) for item in items):
        raise KernelValueError("median_of requires Decimal values")
    return _median(items)


def _median(values: Sequence[Decimal]) -> Decimal:
    """中央値（D09 §7.3 の `MEDIAN`）。偶数個なら中央の2つの平均をカーネル精度で1回割る。"""
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[middle]
    with localcontext(kernel_context()):
        return (ordered[middle - 1] + ordered[middle]) / decimal_from_int(2)


def _whole_seconds(interval: Interval) -> int:
    seconds, remainder = divmod(interval.duration, _ONE_SECOND)
    if remainder:
        raise KernelValueError(
            f"fold の区間 {interval} の長さが秒の整数でない（D09 §6.1。長さは秒数で持つ）"
        )
    return int(seconds)


# --- 選定（D09 §7.2・§7.4） -----------------------------------------------------


def candidate_status(rule: SelectionRule, unit: TrainUnitEvaluation) -> CandidateStatus:
    """選定の入力での試行の区分（D09 §7.4 の表。足切りの前の区分）。

    足切り（`eligibility`）で外れる `EXCLUDED_INELIGIBLE` はここでは出さず、`select_trial` が
    `CANDIDATE` の試行に足切りを当てて決める（D09 §7.2 の手順2）。
    """
    if not isinstance(rule, SelectionRule):
        raise KernelValueError("candidate_status requires a SelectionRule")
    if not isinstance(unit, TrainUnitEvaluation):
        raise KernelValueError("candidate_status requires a TrainUnitEvaluation (D09 §7.2)")
    if unit.status is TrialStatus.FAILED:
        return CandidateStatus.EXCLUDED_TRIAL_FAILED
    if (
        unit.status is not TrialStatus.COMPLETED
        or unit.run_status is not RunStatus.COMPLETED
        or unit.evaluation_status is not EvaluationStatus.COMPLETED
    ):
        return CandidateStatus.EXCLUDED_NOT_COMPLETED
    reasons = [_unavailable_reason(unit.value_of(metric)) for metric in _selection_metrics(rule)]
    if MetricUnavailableReason.INPUT_NOT_AVAILABLE in reasons:
        return CandidateStatus.EXCLUDED_NOT_COMPLETED
    if not unit.post_run_checks_passed:
        return CandidateStatus.EXCLUDED_POST_RUN_CHECK
    if any(reason is not None for reason in reasons):
        return CandidateStatus.EXCLUDED_METRIC_UNAVAILABLE
    return CandidateStatus.CANDIDATE


def select_trial(
    fold_index: int, rule: SelectionRule, units: Sequence[TrainUnitEvaluation]
) -> FoldSelection:
    """fold の選定（D09 §7.2）。入力はその fold の**選定区間の単位の結果だけ**である。

    1. 全試行を候補の区分に分ける（D09 §7.4）。
    2. 候補のうち足切りの条件をすべて満たすものだけを残す（満たさないものは
       `EXCLUDED_INELIGIBLE`）。
    3. 残った候補の `metric` の値が最大（`MAXIMIZE`）か最小（`MINIMIZE`）のものを選ぶ。
    4. 同点（`Decimal` として等しい）は `trial_index` の最も小さいものを選ぶ。

    入力の並び順によらず同じ結果になる（`trial_index` の昇順に並べ直してから当てる）。
    """
    _require_index(fold_index, "select_trial.fold_index")
    if not isinstance(rule, SelectionRule):
        raise KernelValueError("select_trial requires a SelectionRule")
    items = tuple(units)
    if not all(isinstance(item, TrainUnitEvaluation) for item in items):
        raise KernelValueError(
            "select_trial は選定区間の単位の結果（TrainUnitEvaluation）だけを受け取る"
            "（D09 §7.2。選定は train 内で閉じる）"
        )
    foreign = sorted({item.fold_index for item in items if item.fold_index != fold_index})
    if foreign:
        raise KernelValueError(
            f"select_trial: fold {fold_index} の選定に別の fold {foreign} の結果が渡された"
            "（D09 §7.2。選定はその fold の選定区間の結果だけを入力にする）"
        )
    ordered = sorted(items, key=lambda item: item.trial_index)
    indices = [item.trial_index for item in ordered]
    if len(set(indices)) != len(indices):
        raise KernelValueError(f"select_trial: trial_index が重複している: {indices}")

    statuses: dict[int, CandidateStatus] = {}
    best: tuple[Decimal, TrainUnitEvaluation] | None = None
    for unit in ordered:
        status = candidate_status(rule, unit)
        if status is CandidateStatus.CANDIDATE:
            if not all(
                _compare(_present(unit, item.metric), item.comparator, item.threshold)
                for item in rule.eligibility
            ):
                status = CandidateStatus.EXCLUDED_INELIGIBLE
            else:
                value = _present(unit, rule.metric)
                better = (
                    best is None
                    or (rule.direction is SelectionDirection.MAXIMIZE and value > best[0])
                    or (rule.direction is SelectionDirection.MINIMIZE and value < best[0])
                )
                if better:
                    # 昇順に見ているので、同点は先に見た（番号の小さい）試行が残る。
                    best = (value, unit)
        statuses[unit.trial_index] = status

    inputs = tuple(
        (unit.trial_index, unit.run_evaluation_id, statuses[unit.trial_index]) for unit in ordered
    )
    if best is None:
        return FoldSelection(
            fold_index=fold_index,
            selected_trial_index=None,
            selected_value=None,
            selected_train_trade_count=None,
            inputs=inputs,
        )
    value, chosen = best
    return FoldSelection(
        fold_index=fold_index,
        selected_trial_index=chosen.trial_index,
        selected_value=value,
        selected_train_trade_count=_trade_count(chosen),
        inputs=inputs,
    )


def _present(unit: _UnitEvaluation, metric: MetricId) -> Decimal:
    """候補の試行の指標の数値（候補は選定の指標と足切りの指標に値なしを持たない）。"""
    value = _numeric(unit.value_of(metric))
    if value is None:
        raise KernelValueError(f"unit {unit.trial_index} の {metric.value} が値なし")
    return value


# --- 頻度区分（D09 §7.8） ---------------------------------------------------------


def trades_per_365d(train_trade_count: int, train_seconds: int) -> Decimal:
    """365 日あたりの取引頻度 `r = (件数 × 31536000) ÷ 秒数`（D09 §7.8。カーネル精度で1回割る）。"""
    _require_count(train_trade_count, "train_trade_count")
    _require_count(train_seconds, "train_seconds")
    if train_seconds == 0:
        raise KernelValueError("train_seconds must be > 0")
    with localcontext(kernel_context()):
        return decimal_from_int(train_trade_count * SECONDS_PER_365_DAYS) / decimal_from_int(
            train_seconds
        )


def assess_frequency(
    selections: Sequence[FoldSelection], folds: Sequence[Fold], rule: SufficiencyRule
) -> FrequencyAssessment | None:
    """頻度区分を選定記録と fold の区間だけから決める（D09 §7.8。Q15 決定）。

    選んだ試行のある fold について、選定区間の取引件数と選定区間の長さを合計し、頻度 `r` が
    `r >= min_train_trades_per_365d` を満たす最初の区分にする。選んだ試行のある fold が
    1つも無ければ `None`。**検証区間の結果は型として受け取らない**。
    """
    if not isinstance(rule, SufficiencyRule):
        raise KernelValueError("assess_frequency requires a SufficiencyRule")
    chosen = tuple(selections)
    if not all(isinstance(item, FoldSelection) for item in chosen):
        raise KernelValueError(
            "assess_frequency は選定記録（FoldSelection）だけを受け取る（D09 §7.8）"
        )
    fold_by_index: dict[int, Fold] = {}
    for fold in folds:
        if not isinstance(fold, Fold):
            raise KernelValueError("assess_frequency requires Fold values")
        if fold.fold_index in fold_by_index:
            raise KernelValueError(f"assess_frequency: fold {fold.fold_index} が重複している")
        fold_by_index[fold.fold_index] = fold
    chosen_indices = [item.fold_index for item in chosen]
    if len(set(chosen_indices)) != len(chosen_indices) or set(chosen_indices) != set(fold_by_index):
        raise KernelValueError("assess_frequency: 選定記録と fold の番号の集合が違う")
    trade_count = 0
    seconds = 0
    for selection in chosen:
        if selection.selected_train_trade_count is None:
            continue
        trade_count += selection.selected_train_trade_count
        seconds += _whole_seconds(fold_by_index[selection.fold_index].train)
    if seconds == 0:
        return None
    rate = trades_per_365d(trade_count, seconds)
    for item in rule.classes:
        if rate >= item.min_train_trades_per_365d:
            return FrequencyAssessment(
                class_name=item.name, train_trade_count=trade_count, train_seconds=seconds
            )
    # 最後の区分の下限は 0（検査 E4）なので、ここには来ない。
    raise KernelValueError("no frequency class matched; the last lower bound must be 0")


def frequency_class_of(assessment: FrequencyAssessment, rule: SufficiencyRule) -> FrequencyClass:
    """頻度区分の結果から、その区分の証拠の要件を引く（D09 §7.8）。"""
    for item in rule.classes:
        if item.name == assessment.class_name:
            return item
    raise KernelValueError(f"the frequency class {assessment.class_name} is not in the rule")


# --- 判定（D09 §7.3） -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _FoldJudgement:
    verdict: FoldVerdict
    conditions: tuple[ConditionResult, ...]
    shortfalls: tuple[SufficiencyShortfall, ...]
    #: 検証結果のある fold の検証区間の取引件数（手順1・2 で決まった fold は `None`）。
    validation_trades: int | None


def _floor_result(
    fold_index: int, condition: MetricCondition, unit: ValidationUnitEvaluation
) -> ConditionResult:
    value = unit.value_of(condition.metric)
    observed = _numeric(value)
    if observed is None:
        outcome = ConditionOutcome.UNCOMPUTABLE
    elif _compare(observed, condition.comparator, condition.threshold):
        outcome = ConditionOutcome.MET
    else:
        outcome = ConditionOutcome.NOT_MET
    return ConditionResult(
        scope=ConditionScope.FOLD_FLOOR,
        fold_index=fold_index,
        metric=condition.metric,
        statistic=None,
        comparator=condition.comparator,
        threshold=condition.threshold,
        observed=observed,
        outcome=outcome,
        unavailable_reason=_unavailable_reason(value),
    )


def _floor_results(
    fold_index: int, rule: ValidationRule, unit: ValidationUnitEvaluation
) -> tuple[ConditionResult, ...]:
    return tuple(_floor_result(fold_index, condition, unit) for condition in rule.fold_floors)


def interim_floor_results(
    fold_index: int, rule: ValidationRule, unit: ValidationUnitEvaluation
) -> tuple[tuple[MetricCondition, ConditionResult | MetricUnavailableReason], ...]:
    """途中で止まった実行の検証済みの fold の最低条件の結果（D09 §10.4。Q36 決定）。

    判定（`build_search_outcome`）と同じ比べ方で、最低条件を書いた順に1件ずつ返す。値があれば
    `MET` / `NOT_MET`、観測が足りないことによる値なしなら `UNCOMPUTABLE` の `ConditionResult`。
    **入力が無いことによる値なし（`INPUT_NOT_AVAILABLE`）は比べず、その理由をそのまま返す**
    （`ConditionResult` は観測不足の理由だけを持つ。判定ではその fold は「判定できない」になる
    が、途中で止まった実行は fold の判定を出さない）。fold の判定・証拠の要件は当てない。
    評価が `COMPLETED` でない単位（指標の行が無い）は構造エラー（呼び出し側が表示を分ける）。
    """
    _require_index(fold_index, "interim_floor_results.fold_index")
    if not isinstance(rule, ValidationRule):
        raise KernelValueError("interim_floor_results requires a ValidationRule")
    if not isinstance(unit, ValidationUnitEvaluation):
        raise KernelValueError("interim_floor_results requires a ValidationUnitEvaluation")
    if unit.fold_index != fold_index:
        raise KernelValueError("interim_floor_results: the unit belongs to another fold")
    if unit.evaluation_status is not EvaluationStatus.COMPLETED:
        raise KernelValueError(
            "interim_floor_results requires a unit whose evaluation is COMPLETED (D07 §10.1)"
        )
    results: list[tuple[MetricCondition, ConditionResult | MetricUnavailableReason]] = []
    for condition in rule.fold_floors:
        reason = _unavailable_reason(unit.value_of(condition.metric))
        if reason is MetricUnavailableReason.INPUT_NOT_AVAILABLE:
            results.append((condition, reason))
            continue
        results.append((condition, _floor_result(fold_index, condition, unit)))
    return tuple(results)


def _uncomputable_shortfalls(
    fold_index: int, rule: ValidationRule, unit: ValidationUnitEvaluation
) -> tuple[SufficiencyShortfall, ...]:
    """判定に使う指標のうち観測不足で値なしのもの（指標と理由ごとに1件。D09 §7.3 の手順3・5）。"""
    found: list[SufficiencyShortfall] = []
    for metric in _judged_metrics(rule):
        reason = _unavailable_reason(unit.value_of(metric))
        if reason in OBSERVATION_SHORTFALL_REASONS:
            found.append(
                SufficiencyShortfall(
                    kind=SufficiencyShortfallKind.METRIC_UNCOMPUTABLE,
                    fold_index=fold_index,
                    trial_index=unit.trial_index,
                    metric=metric,
                    reason=reason,
                    required=None,
                    observed=None,
                )
            )
    return tuple(found)


def _no_candidate_shortfalls(
    evidence: FoldEvidence, rule: SelectionRule
) -> tuple[SufficiencyShortfall, ...]:
    """候補なしの fold で観測不足により除外された試行ごと・指標ごと・理由ごとに1件（D09 §7.8）。"""
    status_of = {entry[0]: entry[2] for entry in evidence.selection.inputs}
    found: list[SufficiencyShortfall] = []
    for unit in sorted(evidence.train_units, key=lambda item: item.trial_index):
        if status_of[unit.trial_index] is not CandidateStatus.EXCLUDED_METRIC_UNAVAILABLE:
            continue
        for metric in _selection_metrics(rule):
            reason = _unavailable_reason(unit.value_of(metric))
            if reason in OBSERVATION_SHORTFALL_REASONS:
                found.append(
                    SufficiencyShortfall(
                        kind=SufficiencyShortfallKind.NO_CANDIDATE_METRIC_UNAVAILABLE,
                        fold_index=evidence.fold.fold_index,
                        trial_index=unit.trial_index,
                        metric=metric,
                        reason=reason,
                        required=None,
                        observed=None,
                    )
                )
    return tuple(found)


def _neighbor_results(
    evidence: FoldEvidence, rule: NeighborFloorRule, neighbors: tuple[int, ...]
) -> tuple[NeighborConditionResult, ...]:
    """選んだ試行の近傍の、その fold の選定の区間の床（D24 §3.5。決定 139、仮置き 5）。

    近傍の区分（D09 §7.4）で扱いを分ける: コンパイル拒否（`EXCLUDED_TRIAL_FAILED`）は判定から外す
    （表示はレポート）。完走していない・事後検査が合格でない（`EXCLUDED_NOT_COMPLETED`・
    `EXCLUDED_POST_RUN_CHECK`）は「判定できない」（`NOT_JUDGED`）。それ以外は床を当てる（選定の指標
    が値なしでもドローダウン率と #21 は値を持つ）。判定に使える近傍が無い fold は床ごとに
    「当てない」（`NOT_APPLICABLE`）を 1 件ずつ記録する。利益の側（近傍も稼ぐこと）は求めない。
    """
    fold_index = evidence.fold.fold_index
    status_of = {entry[0]: entry[2] for entry in evidence.selection.inputs}
    units = {item.trial_index: item for item in evidence.train_units}
    results: list[NeighborConditionResult] = []
    used = False
    for trial in neighbors:
        status = status_of.get(trial)
        if status is None:
            raise KernelValueError(
                f"fold {fold_index} の選定記録に近傍の試行 {trial} が無い（D24 §3.5）"
            )
        if status is CandidateStatus.EXCLUDED_TRIAL_FAILED:
            continue
        used = True
        unit = units.get(trial)
        failed = (
            status
            in (CandidateStatus.EXCLUDED_NOT_COMPLETED, CandidateStatus.EXCLUDED_POST_RUN_CHECK)
            or unit is None
            or not unit.has_valid_result
        )
        for condition in rule.floors:
            observed: Decimal | None = None
            reason: MetricUnavailableReason | None = MetricUnavailableReason.INPUT_NOT_AVAILABLE
            outcome = ConditionOutcome.NOT_JUDGED
            if not failed:
                assert unit is not None  # noqa: S101  直前で確かめた
                value = unit.value_of(condition.metric)
                observed = _numeric(value)
                reason = _unavailable_reason(value)
                if observed is not None:
                    outcome = (
                        ConditionOutcome.MET
                        if _compare(observed, condition.comparator, condition.threshold)
                        else ConditionOutcome.NOT_MET
                    )
                elif reason in OBSERVATION_SHORTFALL_REASONS:
                    outcome = ConditionOutcome.UNCOMPUTABLE
            results.append(
                NeighborConditionResult(
                    scope=ConditionScope.NEIGHBOR_FLOOR,
                    fold_index=fold_index,
                    metric=condition.metric,
                    statistic=None,
                    comparator=condition.comparator,
                    threshold=condition.threshold,
                    observed=observed,
                    outcome=outcome,
                    unavailable_reason=reason,
                    neighbor_trial_index=trial,
                )
            )
    if not used:
        results.extend(
            NeighborConditionResult(
                scope=ConditionScope.NEIGHBOR_FLOOR,
                fold_index=fold_index,
                metric=condition.metric,
                statistic=None,
                comparator=condition.comparator,
                threshold=condition.threshold,
                observed=None,
                outcome=ConditionOutcome.NOT_APPLICABLE,
                unavailable_reason=None,
                neighbor_trial_index=None,
            )
            for condition in rule.floors
        )
    return tuple(results)


def _neighbor_shortfalls(
    results: Sequence[ConditionResult],
) -> tuple[SufficiencyShortfall, ...]:
    """近傍の床の観測不足の値なし（近傍の試行・指標・理由ごとに 1 件。D24 §3.7）。"""
    return tuple(
        SufficiencyShortfall(
            kind=SufficiencyShortfallKind.METRIC_UNCOMPUTABLE,
            fold_index=item.fold_index,
            trial_index=item.neighbor_trial_index,
            metric=item.metric,
            reason=item.unavailable_reason,
            required=None,
            observed=None,
        )
        for item in results
        if isinstance(item, NeighborConditionResult)
        and item.outcome is ConditionOutcome.UNCOMPUTABLE
    )


def _judge_fold(
    evidence: FoldEvidence,
    standard: EvaluationStandard,
    requirement: FrequencyClass | None,
    loss_side: LossSideEvidence | None,
) -> _FoldJudgement:
    """fold の判定（D09 §7.3 の fold の判定の手順1〜6。最初に当てはまるもの）。

    版 5 以上は、検証結果のある fold に近傍の床（D24 §3.5）を足す。近傍の床の違反は fold の床の
    違反と同じ扱い（手順 3・4）。近傍の run の失敗（`NOT_JUDGED`）は、床の違反が無ければその fold を
    「判定できない」にする（手順 3 の前。実装 PR 4-2 の仮置き）。観測不足の近傍は手順 5。
    """
    fold_index = evidence.fold.fold_index
    selection = evidence.selection
    rule = standard.validation
    # 手順1: 候補なし。
    if selection.selected_trial_index is None:
        statuses = {entry[2] for entry in selection.inputs}
        if statuses & {
            CandidateStatus.EXCLUDED_NOT_COMPLETED,
            CandidateStatus.EXCLUDED_POST_RUN_CHECK,
        }:
            return _FoldJudgement(FoldVerdict.INCOMPLETE, (), (), None)
        if CandidateStatus.EXCLUDED_METRIC_UNAVAILABLE in statuses:
            return _FoldJudgement(
                FoldVerdict.INSUFFICIENT_EVIDENCE,
                (),
                _no_candidate_shortfalls(evidence, standard.selection),
                None,
            )
        if CandidateStatus.EXCLUDED_INELIGIBLE in statuses:
            return _FoldJudgement(FoldVerdict.NO_ELIGIBLE_TRIAL, (), (), None)
        return _FoldJudgement(FoldVerdict.INCOMPLETE, (), (), None)
    # 手順2: 検証結果のある fold でない、または判定に使う指標が入力の無いことによる値なし。
    unit = evidence.validation
    if unit is None:  # FoldEvidence が保証する
        raise KernelValueError("a fold with a selected trial needs its validation unit")
    if not unit.has_valid_result or any(
        _unavailable_reason(unit.value_of(metric)) is MetricUnavailableReason.INPUT_NOT_AVAILABLE
        for metric in _judged_metrics(rule)
    ):
        return _FoldJudgement(FoldVerdict.INCOMPLETE, (), (), None)
    if requirement is None:
        raise KernelValueError("選んだ試行のある fold があるのに頻度区分が無い（D09 §7.8）")
    neighbor: tuple[NeighborConditionResult, ...] = ()
    if isinstance(rule, ValidationRuleV5):
        if loss_side is None:  # build_variant_outcome が確かめる
            raise KernelValueError("a v5 fold judgement needs its LossSideEvidence")
        selected = selection.selected_trial_index
        if selected >= len(loss_side.neighbors):
            raise KernelValueError(f"試行 {selected} の近傍が LossSideEvidence に無い")
        neighbor = _neighbor_results(evidence, rule.neighbor_floors, loss_side.neighbors[selected])
    floors: tuple[ConditionResult, ...] = (*_floor_results(fold_index, rule, unit), *neighbor)
    trades = _trade_count(unit)
    uncomputable = (
        *_uncomputable_shortfalls(fold_index, rule, unit),
        *_neighbor_shortfalls(neighbor),
    )
    breached = any(item.outcome is ConditionOutcome.NOT_MET for item in floors)
    if not breached and any(item.outcome is ConditionOutcome.NOT_JUDGED for item in neighbor):
        # 近傍の run の失敗を証拠不足と呼ばない（D09 §7.3、D24 §3.5 の表。仮置き 5）。検証の run は
        # 有効なので、その取引件数は検証の合計に数える（D13-20 (a)。手順 1 の件数の判定に使う）。
        return _FoldJudgement(FoldVerdict.INCOMPLETE, floors, (), trades)
    # 手順3: 取引が少ない fold（Q16 決定。最低条件を割っても証拠不足。結果は NOT_MET のまま残す）。
    if trades < requirement.min_validation_trades_per_fold:
        shortfall = SufficiencyShortfall(
            kind=(
                SufficiencyShortfallKind.FLOOR_NOT_MET_TRADES_BELOW
                if breached
                else SufficiencyShortfallKind.FOLD_TRADES_BELOW
            ),
            fold_index=fold_index,
            trial_index=unit.trial_index,
            metric=None,
            reason=None,
            required=requirement.min_validation_trades_per_fold,
            observed=trades,
        )
        return _FoldJudgement(
            FoldVerdict.INSUFFICIENT_EVIDENCE, floors, (shortfall, *uncomputable), trades
        )
    # 手順4: 最低条件を割った（取引件数が要件以上の fold だけがここに来る）。
    if breached:
        return _FoldJudgement(FoldVerdict.FLOOR_BREACHED, floors, (), trades)
    # 手順5: 判定に使う指標が観測不足で値なし。
    if uncomputable:
        return _FoldJudgement(FoldVerdict.INSUFFICIENT_EVIDENCE, floors, uncomputable, trades)
    # 手順6。
    return _FoldJudgement(FoldVerdict.FLOORS_MET, floors, (), trades)


def _path_results(rule: PathRule, path: PathSummary) -> tuple[ConditionResult, ...]:
    """経路の条件の結果（D09 §7.3 の改訂の「経路の条件の結果の記録」）。

    経路が「判定できない」で終わった組は結果を作らない。資金喪失で終えた経路は、その区間までの
    系列で計った指標で比べる（仮置き 29）。
    """
    if path.end is PathEnd.INCOMPLETE:
        return ()
    return path_condition_results(rule, path.metric)


#: 実験の判定の手順 4（全体の水準）で当てる経路の条件の当て先（D24 §3.6 の手順 4）。
_OVERALL_SCOPES: Final = frozenset(
    {
        ConditionScope.PATH_AGGREGATE,
        ConditionScope.LOSS_CONCENTRATION,
        ConditionScope.DEFLATED_DOWNSIDE_RATIO,
    }
)


def _profit_factor_result(
    condition: MetricCondition, totals: PathTradeTotals
) -> ProfitFactorResult:
    """`PROFIT_FACTOR` の条件（D24 §3.3。乗算の形、負け無しは満たす。決定 166）。

    `totals` は経路の取引の集合の要約（探索の経路）か、最終検証の 1 本の run の完了取引と run の
    終わりの仮決済の集合の要約（D09 §9.10.16。決定 214）。
    """
    if not isinstance(totals, PathTradeTotals):
        raise KernelValueError("the PROFIT_FACTOR condition requires a PathTradeTotals")
    observed: Decimal | None = None
    reason: MetricUnavailableReason | None = None
    if totals.trade_count == 0:
        outcome = ConditionOutcome.UNCOMPUTABLE
        reason = MetricUnavailableReason.NO_TRADES
    elif totals.losses.amount == 0:
        outcome = ConditionOutcome.MET
    else:
        with localcontext(kernel_context()):
            observed = totals.wins.amount / totals.losses.amount
        met = totals.wins.amount >= _exact_product(condition.threshold, totals.losses.amount)
        outcome = ConditionOutcome.MET if met else ConditionOutcome.NOT_MET
    return ProfitFactorResult(
        scope=ConditionScope.PATH_AGGREGATE,
        fold_index=None,
        metric=condition.metric,
        statistic=None,
        comparator=condition.comparator,
        threshold=condition.threshold,
        observed=observed,
        outcome=outcome,
        unavailable_reason=reason,
        profit_factor=totals,
    )


def _loss_concentration_result(
    rule: LossConcentrationRule, evidence: Sequence[FoldEvidence], path: PathSummary
) -> LossConcentrationResult:
    """損失の集中（D24 §3.4。決定 136・160、仮置き 3・17）。

    `Lw` は検証結果のある fold（選んだ試行のある fold）の独立口座の run の `worst_fold_metric` から
    作る。`P` は経路の全体の純収益率。`P` の値なしはその理由に従い、`P` が閾に届かなければ
    「当てない」、閾以上で `R_k` が値なしならその理由に従い、そろえば `Lw ≤ 倍数 × P` で比べる。
    """
    net_value = path.metric(MetricId.NET_RETURN_RATE)
    if net_value is None:  # 判定できない経路はここに来ない
        raise KernelValueError("the path has no NET_RETURN_RATE (D24 §3.4)")
    net = _numeric(net_value)
    net_reason = _unavailable_reason(net_value)
    losses: list[tuple[int, Decimal]] = []
    fold_reasons: list[MetricUnavailableReason] = []
    for item in evidence:
        if item.selection.selected_trial_index is None:
            continue
        unit = item.validation
        if unit is None or not unit.has_valid_result:
            fold_reasons.append(MetricUnavailableReason.INPUT_NOT_AVAILABLE)
            continue
        value = unit.value_of(rule.worst_fold_metric)
        observed = _numeric(value)
        if observed is None:
            fold_reasons.append(
                _unavailable_reason(value) or MetricUnavailableReason.INPUT_NOT_AVAILABLE
            )
            continue
        losses.append((item.fold.fold_index, observed))
    worst: Decimal | None = None
    worst_index: int | None = None
    if not fold_reasons:
        worst = decimal_from_int(0)
        for fold_index, rate in losses:
            # 符号の反転は呼び出し側の精度で丸めない（`copy_negate` は厳密。D07 §5.5）。
            loss = rate.copy_negate() if rate < 0 else decimal_from_int(0)
            if loss > worst:
                worst = loss
                worst_index = fold_index
    detail = LossConcentrationDetail(
        worst_fold_loss=worst,
        worst_fold_index=worst_index,
        path_net_return=net,
        applies_when_at_least=rule.applies_when_path_net_return_at_least,
        folds=len(losses),
    )
    reason: MetricUnavailableReason | None = None
    observed_loss: Decimal | None = worst
    if net is None:
        reason = net_reason or MetricUnavailableReason.INPUT_NOT_AVAILABLE
    elif net < rule.applies_when_path_net_return_at_least:
        outcome = ConditionOutcome.NOT_APPLICABLE
    elif worst is None:
        reason = (
            MetricUnavailableReason.INPUT_NOT_AVAILABLE
            if MetricUnavailableReason.INPUT_NOT_AVAILABLE in fold_reasons
            else fold_reasons[0]
        )
    else:
        met = worst <= _exact_product(rule.max_multiple_of_path_net, net)
        outcome = ConditionOutcome.MET if met else ConditionOutcome.NOT_MET
    if reason is not None:
        outcome = (
            ConditionOutcome.NOT_JUDGED
            if reason is MetricUnavailableReason.INPUT_NOT_AVAILABLE
            else ConditionOutcome.UNCOMPUTABLE
        )
        observed_loss = None
    return LossConcentrationResult(
        scope=ConditionScope.LOSS_CONCENTRATION,
        fold_index=None,
        metric=rule.worst_fold_metric,
        statistic=None,
        comparator=Comparator.LE,
        threshold=rule.max_multiple_of_path_net,
        observed=observed_loss,
        outcome=outcome,
        unavailable_reason=reason,
        loss_concentration=detail,
    )


def _deflated_result(
    rule: DeflatedDownsideRule, inputs: DeflatedDownsideInputs
) -> DeflatedDownsideResult:
    """試行数で割り引いた確率（D24 §4。決定 140）。`P_d ≥ min_probability` で満たす。"""
    detail = deflated_downside(inputs)
    reason = detail.unavailable_reason
    if reason is MetricUnavailableReason.INPUT_NOT_AVAILABLE:
        outcome = ConditionOutcome.NOT_JUDGED
    elif reason is not None:
        outcome = ConditionOutcome.UNCOMPUTABLE
    else:
        assert detail.probability is not None  # noqa: S101  値なしの理由が無ければ値がある
        outcome = (
            ConditionOutcome.MET
            if detail.probability >= rule.min_probability
            else ConditionOutcome.NOT_MET
        )
    return DeflatedDownsideResult(
        scope=ConditionScope.DEFLATED_DOWNSIDE_RATIO,
        fold_index=None,
        metric=MetricId.ANNUALIZED_DOWNSIDE_RATIO,
        statistic=None,
        comparator=Comparator.GE,
        threshold=rule.min_probability,
        observed=detail.probability,
        outcome=outcome,
        unavailable_reason=reason,
        deflated_downside=detail,
    )


def _path_results_v5(
    rule: ValidationRuleV5,
    evidence: Sequence[FoldEvidence],
    path: PathSummaryV5,
    loss_side: LossSideEvidence,
) -> tuple[ConditionResult, ...]:
    """版 5 以上の経路の条件（最低条件 → 全体の水準 → 損失の集中 → 割り引いた確率。D24 §3.1）。

    経路が「判定できない」で終わった組は結果を作らない（版 4 と同じ）。全体の水準の
    `PROFIT_FACTOR` は経路の取引の集合から乗算の形で当て（`PathRuleV5` の印。D24 §2.1 の注）、他の
    指標は版 4 と同じく経路の指標の値で比べる。
    """
    if path.end is PathEnd.INCOMPLETE:
        return ()
    if loss_side.deflated is None:  # build_variant_outcome が確かめる
        raise KernelValueError("a judged v5 path needs its deflated inputs")
    totals = path.trades
    if totals is None:  # PathSummaryV5 が保証する（判定できない経路はここに来ない）
        raise KernelValueError("the path has no trade totals (D24 §3.3)")
    return (
        *path_condition_results_v5(rule.path, path.metric, totals),
        _loss_concentration_result(rule.loss_concentration, evidence, path),
        _deflated_result(rule.deflated_downside_ratio, loss_side.deflated),
    )


def path_condition_results_v5(
    rule: PathRule,
    metric_of: Callable[[MetricId], MetricValue | None],
    totals: PathTradeTotals,
) -> tuple[ConditionResult, ...]:
    """版 5 以上の経路の条件（最低条件 → 全体の水準）を当てる（D24 §3.1・§3.3）。

    全体の水準の `PROFIT_FACTOR` は取引の集合の要約 `totals` から乗算の形で当て（負け無しは満たす。
    決定 166）、他の条件は `path_condition_results` と同じく指標の値で比べる。結果は書いた順。
    探索の経路（`_path_results_v5`）と、版 5 を指す候補の最終検証の 1 本の run（D09 §9.10.16。
    決定 214。取引の集合は run の完了取引と run の終わりの仮決済）が共有する。
    """
    if not isinstance(rule, PathRuleV5):
        raise KernelValueError("path_condition_results_v5 requires a PathRuleV5 (D24 §2.1)")
    generic = path_condition_results(
        replace(
            rule,
            aggregate=tuple(
                item for item in rule.aggregate if item.metric not in PATH_TRADE_METRICS
            ),
        ),
        metric_of,
    )
    floors = [item for item in generic if item.scope is ConditionScope.PATH_FLOOR]
    plain = iter(item for item in generic if item.scope is ConditionScope.PATH_AGGREGATE)
    overall: list[ConditionResult] = []
    for condition in rule.aggregate:
        if condition.metric in PATH_TRADE_METRICS:
            overall.append(_profit_factor_result(condition, totals))
        else:
            overall.append(next(plain))
    return (*floors, *overall)


def path_condition_results(
    rule: PathRule, metric_of: Callable[[MetricId], MetricValue | None]
) -> tuple[ConditionResult, ...]:
    """経路の条件（最低条件 → 全体の水準）を、指標の値の引き方 `metric_of` に当てる。

    探索の連続口座の経路（`_path_results`）と、最終検証の 1 本の連続口座の run（D09 §9.10.11 の
    判定の規則。要決定 R2-7 (a)）が共有する。
    """
    results: list[ConditionResult] = []
    for scope, conditions in (
        (ConditionScope.PATH_FLOOR, rule.floors),
        (ConditionScope.PATH_AGGREGATE, rule.aggregate),
    ):
        for condition in conditions:
            value = metric_of(condition.metric)
            if value is None:  # PATH_METRICS の検査（PathRule）で来ない
                raise KernelValueError(f"the path has no metric {condition.metric.value}")
            observed = _numeric(value)
            if observed is None:
                outcome = ConditionOutcome.UNCOMPUTABLE
            elif _compare(observed, condition.comparator, condition.threshold):
                outcome = ConditionOutcome.MET
            else:
                outcome = ConditionOutcome.NOT_MET
            results.append(
                ConditionResult(
                    scope=scope,
                    fold_index=None,
                    metric=condition.metric,
                    statistic=None,
                    comparator=condition.comparator,
                    threshold=condition.threshold,
                    observed=observed,
                    outcome=outcome,
                    unavailable_reason=_unavailable_reason(value),
                )
            )
    return tuple(results)


def build_variant_outcome(
    standard: EvaluationStandard,
    variant: Variant,
    folds: Sequence[FoldEvidence],
    path: PathSummary,
    loss_side: LossSideEvidence | None,
) -> VariantOutcome:
    """組ごとに、頻度区分・fold の判定・経路の条件・実験の判定・2 軸・保留の印を決める。

    D09 §7.3（2026-10-21 改訂）・D13 §5.5。実験の判定は次の順で最初に当てはまるもの:

    1. `NO_ELIGIBLE_TRIAL` の fold がある、または fold（`FLOOR_BREACHED`）か経路の最低条件を割り、
       かつ検証の合計の取引件数が `min_validation_trades_total` 以上: `BELOW_STANDARD`。
    2. `INCOMPLETE` の fold がある、または経路が「判定できない」で終わった: `INCOMPLETE`。
    3. 証拠不足の fold がある（候補なしの fold を含む。D13-24 (a)）、検証の合計の件数が要件未満
       （`TOTAL_TRADES_BELOW`）、判定に使う経路の指標が観測不足で値なし（`METRIC_UNCOMPUTABLE`）、
       または件数が要件未満のまま最低条件を割った（`FLOOR_BREACHED_TOTAL_TRADES_BELOW`。
       D13-14 (a)）: `INSUFFICIENT_EVIDENCE`。
    4. 集約条件（fold の集約条件と経路の全体の水準）を当て、1 つでも `NOT_MET` なら
       `BELOW_STANDARD`。すべて `MET` なら、用途が `STANDARD` なら `MEETS_STANDARD`、
       `MECHANISM_CHECK` なら `MET_IN_MECHANISM_CHECK`（用途を見るのはここだけ。Q33）。

    数える取引件数は独立口座の fold の run の検証区間の件数の合計（D13-20 (a)）。経路の条件の
    結果は経路が判定できないで終わったとき以外は常に記録し（手順 3 で止まっても収益性の軸の
    観測値として残す。R-16 (4)）、fold の集約条件は手順 4 に来たときだけ結果を作る。

    **研究ポリシーの版 5 以上**（D24 §3.6、仮置き 17・18。`loss_side` が必須で、版 4 以下は
    `None`）: fold の純損失の床（`fold_floors` の #21）と近傍の床は手順 1（件数不足なら手順 3 で
    違反の事実を残す）。経路の `PROFIT_FACTOR`（乗算の形）・損失の集中・割り引いた確率は経路の条件と
    して常に記録し、手順 4 で当てる（「当てない」は満たさない側に数えない）。入力が無い値なし
    （`NOT_JUDGED`）は手順 2、観測不足（`UNCOMPUTABLE`）は手順 3。収益性・リスクの軸は全条件が
    「満たす」か「当てない」のときだけ `MET`。**局面は入力に取らない**（RP5-16）。
    """
    if not isinstance(standard, EvaluationStandard):
        raise KernelValueError("build_variant_outcome requires an EvaluationStandard")
    if not isinstance(variant, Variant):
        raise KernelValueError("build_variant_outcome requires a Variant")
    if not isinstance(path, PathSummary):
        raise KernelValueError("build_variant_outcome requires a PathSummary")
    v5 = isinstance(standard.validation, ValidationRuleV5)
    if v5:
        if not isinstance(loss_side, LossSideEvidence):
            raise KernelValueError(
                "研究ポリシーの版 5 以上の判定は LossSideEvidence を受け取る（D24 §3・§4）"
            )
        if not isinstance(path, PathSummaryV5):
            raise KernelValueError(
                "研究ポリシーの版 5 以上の経路の要約は PathSummaryV5（D24 §3.3）"
            )
        if (loss_side.deflated is None) is not (path.end is PathEnd.INCOMPLETE):
            raise KernelValueError(
                "割り引いた確率の入力は、判定できないで終えた経路のほかは必ず持つ（D24 §4）"
            )
    elif loss_side is not None or isinstance(path, PathSummaryV5):
        raise KernelValueError("版 4 以下の判定は版 5 の入力を受け取らない（D24 §2.1）")
    items = tuple(folds)
    if not all(isinstance(item, FoldEvidence) for item in items):
        raise KernelValueError("build_variant_outcome requires FoldEvidence values")
    evidence = tuple(sorted(items, key=lambda item: item.fold.fold_index))
    if not evidence or [item.fold.fold_index for item in evidence] != list(range(len(evidence))):
        raise KernelValueError("build_variant_outcome: fold は 0 からの連番で1つ以上")
    for item in evidence:
        recomputed = select_trial(item.fold.fold_index, standard.selection, item.train_units)
        if recomputed != item.selection:
            raise KernelValueError(
                f"fold {item.fold.fold_index} の選定記録が、選定区間の結果から作り直した値と違う"
                "（D09 §7.2・§7.5）"
            )
    selections = tuple(item.selection for item in evidence)
    frequency = assess_frequency(
        selections, tuple(item.fold for item in evidence), standard.sufficiency
    )
    requirement = None if frequency is None else frequency_class_of(frequency, standard.sufficiency)
    judgements = [_judge_fold(item, standard, requirement, loss_side) for item in evidence]
    verdicts = [item.verdict for item in judgements]
    conditions: list[ConditionResult] = [c for item in judgements for c in item.conditions]
    shortfalls: list[SufficiencyShortfall] = [s for item in judgements for s in item.shortfalls]
    path_conditions = (
        _path_results_v5(standard.validation, evidence, path, loss_side)
        if isinstance(standard.validation, ValidationRuleV5)
        and isinstance(path, PathSummaryV5)
        and loss_side is not None
        else _path_results(standard.validation.path, path)
    )

    total = sum(item.validation_trades or 0 for item in judgements)
    total_short = requirement is not None and total < requirement.min_validation_trades_total
    if total_short:
        assert requirement is not None  # noqa: S101  直前で確かめた
        shortfalls.append(
            SufficiencyShortfall(
                kind=SufficiencyShortfallKind.TOTAL_TRADES_BELOW,
                fold_index=None,
                trial_index=None,
                metric=None,
                reason=None,
                required=requirement.min_validation_trades_total,
                observed=total,
            )
        )
    # 最低条件の違反（fold の `FLOOR_BREACHED` と経路の最低条件）。
    breaches: list[tuple[int | None, int | None, MetricId]] = []
    for item, judgement in zip(evidence, judgements, strict=True):
        if judgement.verdict is FoldVerdict.FLOOR_BREACHED and item.validation is not None:
            for result in judgement.conditions:
                if result.outcome is ConditionOutcome.NOT_MET:
                    trial = (
                        result.neighbor_trial_index
                        if isinstance(result, NeighborConditionResult)
                        else item.validation.trial_index
                    )
                    breaches.append((item.fold.fold_index, trial, result.metric))
    for result in path_conditions:
        if result.scope is ConditionScope.PATH_FLOOR and result.outcome is ConditionOutcome.NOT_MET:
            breaches.append((None, None, result.metric))
    if breaches and total_short:
        assert requirement is not None  # noqa: S101
        for fold_index, trial_index, metric in breaches:
            shortfalls.append(
                SufficiencyShortfall(
                    kind=SufficiencyShortfallKind.FLOOR_BREACHED_TOTAL_TRADES_BELOW,
                    fold_index=fold_index,
                    trial_index=trial_index,
                    metric=metric,
                    reason=None,
                    required=requirement.min_validation_trades_total,
                    observed=total,
                )
            )
    path_uncomputable = [
        result for result in path_conditions if result.outcome is ConditionOutcome.UNCOMPUTABLE
    ]
    for result in path_uncomputable:
        shortfalls.append(
            SufficiencyShortfall(
                kind=SufficiencyShortfallKind.METRIC_UNCOMPUTABLE,
                fold_index=None,
                trial_index=None,
                metric=result.metric,
                reason=result.unavailable_reason,
                required=None,
                observed=None,
            )
        )
    # 同じ指標と理由の経路の値なしが最低条件と全体の水準の両方に出たときは 1 件にする。
    shortfalls = list({item.key: item for item in shortfalls}.values())

    verdict: SearchVerdict
    aggregate_conditions: list[ConditionResult] = []
    if FoldVerdict.NO_ELIGIBLE_TRIAL in verdicts or (breaches and not total_short):
        verdict = SearchVerdict.BELOW_STANDARD
    elif (
        FoldVerdict.INCOMPLETE in verdicts
        or path.end is PathEnd.INCOMPLETE
        or any(item.outcome is ConditionOutcome.NOT_JUDGED for item in path_conditions)
        # 床を割った fold の近傍の run が失敗していて、検証の合計が最低件数に届かないとき
        # （手順 1 に入らない）は、手順 2 の「判定できない」が手順 3 より先（D24 §3.6）。
        or any(item.outcome is ConditionOutcome.NOT_JUDGED for item in conditions)
    ):
        verdict = SearchVerdict.INCOMPLETE
    elif (
        FoldVerdict.INSUFFICIENT_EVIDENCE in verdicts
        or total_short
        or path_uncomputable
        or breaches
    ):
        verdict = SearchVerdict.INSUFFICIENT_EVIDENCE
    else:
        verdict = _aggregate_verdict(standard, evidence, aggregate_conditions, path_conditions)
    all_conditions = (*conditions, *aggregate_conditions, *path_conditions)

    profitability: ProfitabilityAxis
    if verdict is SearchVerdict.INCOMPLETE or path.end is PathEnd.INCOMPLETE:
        profitability = ProfitabilityAxis.NOT_JUDGED
    elif any(item.outcome is ConditionOutcome.UNCOMPUTABLE for item in path_conditions):
        profitability = ProfitabilityAxis.NOT_JUDGED
    elif any(item.outcome is ConditionOutcome.NOT_MET for item in all_conditions):
        profitability = ProfitabilityAxis.NOT_MET
    elif all(
        item.outcome in (ConditionOutcome.MET, ConditionOutcome.NOT_APPLICABLE)
        for item in all_conditions
    ):
        profitability = ProfitabilityAxis.MET
    else:
        # fold か近傍の床を確かめられていない（値なし）。満たす側と言い切らない（D24 §3.6）。
        profitability = ProfitabilityAxis.NOT_JUDGED
    hold = hold_mark_of(profitability) if verdict is SearchVerdict.INSUFFICIENT_EVIDENCE else None
    ordered_shortfalls = tuple(sorted(shortfalls, key=lambda item: item.key))
    return VariantOutcome(
        variant=variant,
        selections=selections,
        fold_verdicts=tuple(
            (item.fold.fold_index, judgement.verdict)
            for item, judgement in zip(evidence, judgements, strict=True)
        ),
        verdict=verdict,
        frequency=frequency,
        condition_results=all_conditions,
        shortfalls=ordered_shortfalls,
        trial_counts=count_trial_statuses(s for item in evidence for s in item.unit_statuses),
        purpose=standard.purpose,
        profitability=profitability,
        evidence=EvidenceAxis.INSUFFICIENT if ordered_shortfalls else EvidenceAxis.SUFFICIENT,
        hold=hold,
        path=path,
    )


def build_search_outcome(
    standard: VariantOutcome,
    candidate: VariantOutcome | None,
    ledger_execution: int,
) -> SearchOutcome:
    """組ごとの結果から結末記録の探索の項目を作る（組の判定は `combine_verdicts`。D09 §7.12）。

    `candidate` は、候補の組を実行していなければ `None`（D68 §3.3）。`ledger_execution` は試行台帳の
    実行番号（1 以上）で、呼び出し側が採番してから渡す。
    """
    return SearchOutcome(
        variants=RunVariants(standard=standard, candidate=candidate),
        combined=combine_verdicts(standard, candidate),
        ledger_execution=ledger_execution,
        purpose=standard.purpose,
    )


def _aggregate_verdict(
    standard: EvaluationStandard,
    evidence: Sequence[FoldEvidence],
    conditions: list[ConditionResult],
    path_conditions: Sequence[ConditionResult],
) -> SearchVerdict:
    """実験の判定の手順4（D09 §7.3）。この時点で全 fold が `FLOORS_MET`。

    fold の集約条件（`MEDIAN`）の結果を `conditions` に足し、経路の全体の水準（記録済みの
    `path_conditions` の `PATH_AGGREGATE`）と合わせて判定する。
    """
    all_met = True
    for condition in standard.validation.aggregate:
        values: list[Decimal] = []
        for item in evidence:
            if item.validation is None:  # 全 fold が FLOORS_MET なので来ない
                raise KernelValueError("every fold must have a validation unit at step 4")
            values.append(_present(item.validation, condition.metric))
        median = _median(values)
        met = _compare(median, condition.comparator, condition.threshold)
        all_met = all_met and met
        conditions.append(
            ConditionResult(
                scope=ConditionScope.AGGREGATE,
                fold_index=None,
                metric=condition.metric,
                statistic=condition.statistic,
                comparator=condition.comparator,
                threshold=condition.threshold,
                observed=median,
                outcome=ConditionOutcome.MET if met else ConditionOutcome.NOT_MET,
                unavailable_reason=None,
            )
        )
    for result in path_conditions:
        if result.scope in _OVERALL_SCOPES:
            # 「当てない」は満たさない側に数えない（D24 §3.6 の手順 4、仮置き 17）。
            all_met = all_met and result.outcome in (
                ConditionOutcome.MET,
                ConditionOutcome.NOT_APPLICABLE,
            )
    if not all_met:
        return SearchVerdict.BELOW_STANDARD
    # 用途を見るのはこの1か所だけ（D09 §7.3 の手順4。Q33 決定）。
    if standard.purpose is StandardPurpose.STANDARD:
        return SearchVerdict.MEETS_STANDARD
    return SearchVerdict.MET_IN_MECHANISM_CHECK


# --- 表示用の導出値（D09 §11.5 の順3。指標ではない） ---------------------------------


def longest_idle_period(
    interval: Interval, holdings: Sequence[tuple[UtcTime, UtcTime | None]]
) -> timedelta:
    """最長の無取引期間（建玉を1つも持っていなかった最長の連続期間。D09 §11.5 の注記）。

    `interval` の中の**保有区間の和集合の補集合**のうち最長の区間の長さ。保有区間は
    `(始まり, 終わり)` で、未決済の建玉は終わりを `None` として区間の終わりまでとする。
    区間の外にはみ出す部分は切り落とし、区間と重ならない保有は計算から除く。建玉が0件なら区間の長さそのもの。判定に使わない
    表示のための導出値であり、D07 の指標を作り直さない。
    """
    if not isinstance(interval, Interval):
        raise KernelValueError("longest_idle_period requires an Interval")
    spans: list[tuple[UtcTime, UtcTime]] = []
    for entry in holdings:
        if not isinstance(entry, tuple) or len(entry) != 2:
            raise KernelValueError("holdings must be (start, end | None) pairs")
        start, end = entry
        if not isinstance(start, UtcTime) or not (end is None or isinstance(end, UtcTime)):
            raise KernelValueError("holdings must be (UtcTime, UtcTime | None) pairs")
        if end is not None and end < start:
            raise KernelValueError(f"a holding ends before it starts: [{start}, {end})")
        # 区間と重ならない保有（区間の終わり以後に始まる未決済の建玉を含む）は計算から除く
        # （2026-10-02 の人間の決定。D09 §17.7.3 の9）。
        stop = interval.end if end is None else end
        clipped_start = max(start, interval.start)
        clipped_stop = min(stop, interval.end)
        if clipped_start < clipped_stop:
            spans.append((clipped_start, clipped_stop))
    spans.sort(key=lambda span: (span[0], span[1]))
    longest = timedelta(0)
    cursor = interval.start
    for start, stop in spans:
        if start > cursor:
            longest = max(longest, start - cursor)
        cursor = max(cursor, stop)
    return max(longest, interval.end - cursor)


# ---------------------------------------------------------------------------
# 試行記録・比較の前提・試行台帳（D09 §3・§10.3・§10.10・§10.12。段階5 実装 PR 4）
# ---------------------------------------------------------------------------


def _policy_result_type() -> type:
    """`PolicyCheckResult`（`domain.research_policy` は本モジュールを import するので、循環を
    避けて使う時点で引く）。"""
    from odyssey_fx.evaluation.domain.research_policy import PolicyCheckResult

    return PolicyCheckResult


#: 単位の事後検査（D09 §10.8: P4・P5 を単位ごと）の検査名（`PolicyCheck` の値）。
_UNIT_POST_RUN_CHECKS: Final = ("run_matches_preregistration", "evaluation_rule_matches")


@dataclass(frozen=True, slots=True)
class TrialStartRecord:
    """単位の開始記録（D09 §3・§10.3）。単位の run を始める直前（再利用の読み出しの前も）に書く。"""

    experiment_id: ExperimentId
    unit: TrialUnitKey
    expected_run_id: RunId

    def __post_init__(self) -> None:
        if not isinstance(self.experiment_id, ExperimentId):
            raise KernelValueError("TrialStartRecord.experiment_id must be an ExperimentId")
        if not isinstance(self.unit, TrialUnitKey):
            raise KernelValueError("TrialStartRecord.unit must be a TrialUnitKey")
        if not isinstance(self.expected_run_id, RunId):
            raise KernelValueError("TrialStartRecord.expected_run_id must be a RunId")


@dataclass(frozen=True, slots=True)
class TrialRunRecord:
    """単位の試行記録（D09 §3・§10.3）。run と評価の後、事後検査 P4・P5 を当ててから書く。

    `status` は常に `COMPLETED`（試行済み）で、run と評価の成否は `run_status` /
    `evaluation_status` が表す。`run_evaluation_id` は評価の識別子のダイジェスト
    （`RunEvaluationId.digest`。`domain` から `application` の型を参照しないため。D09 §17.7.3 の2
    と同じ持ち方で、元の評価識別子と同じ値を指す）。`outcome_checks` は P4・P5 の2件で、合格でない
    検査も詳細（期待値と観測値）ごと残す（D09 §10.8・§17.7.3 の3）。
    """

    experiment_id: ExperimentId
    unit: TrialUnitKey
    status: TrialStatus
    expected_run_id: RunId
    run_id: RunId
    run_status: RunStatus
    run_reused: bool
    run_evaluation_id: ContentDigest
    evaluation_status: EvaluationStatus
    result_digest: ContentDigest
    outcome_checks: tuple[PolicyCheckResult, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.experiment_id, ExperimentId):
            raise KernelValueError("TrialRunRecord.experiment_id must be an ExperimentId")
        if not isinstance(self.unit, TrialUnitKey):
            raise KernelValueError("TrialRunRecord.unit must be a TrialUnitKey")
        if self.status is not TrialStatus.COMPLETED:
            raise KernelValueError("TrialRunRecord.status は COMPLETED だけを書く（D09 §10.3）")
        for label, expected in (
            ("expected_run_id", RunId),
            ("run_id", RunId),
            ("run_status", RunStatus),
            ("run_evaluation_id", ContentDigest),
            ("evaluation_status", EvaluationStatus),
            ("result_digest", ContentDigest),
        ):
            if not isinstance(getattr(self, label), expected):
                raise KernelValueError(f"TrialRunRecord.{label} must be a {expected.__name__}")
        if not isinstance(self.run_reused, bool):
            raise KernelValueError("TrialRunRecord.run_reused must be a bool")
        if self.evaluation_status is EvaluationStatus.ABORTED:
            raise KernelValueError("評価の状態 ABORTED は試行記録に書かない（D09 §10.4）")
        result_type = _policy_result_type()
        checks = self.outcome_checks
        if not isinstance(checks, tuple) or not all(isinstance(c, result_type) for c in checks):
            raise KernelValueError("TrialRunRecord.outcome_checks must be PolicyCheckResult")
        if tuple(item.check.value for item in checks) != _UNIT_POST_RUN_CHECKS:
            raise KernelValueError(
                "TrialRunRecord.outcome_checks は単位の事後検査 P4・P5 の2件をこの順に持つ"
                "（D09 §10.8）"
            )

    @property
    def post_run_checks_passed(self) -> bool:
        """単位の事後検査 P4・P5 がすべて合格か（選定・判定の関数へ渡す真偽値。D09 §10.8）。"""
        return all(item.passed for item in self.outcome_checks)


@dataclass(frozen=True, slots=True)
class ComparisonBasis:
    """比較の前提（D09 §3・§10.10・§11.5）。

    run manifest（D06 §9.3）の「入力」と「ポリシー」の群から、単位ごとに違う `compiled_ref` と
    `run_interval` を除いた全項目に、実験の側の値（研究ポリシーの版参照・指標集合の版・戦略
    ファイルの戦略の識別）と**この実行**の環境のダイジェストを足したもの。合成が組み立てる。

    この型そのものは、形式版 2〜5 の台帳の行が持つ形である（もう書いてある行を、書いたときの形の
    まま読む）。これから書く行は `ComparisonBasisV6`。
    """

    research_policy_ref: PolicyRef
    metric_set_version: int
    snapshot_ref: SnapshotRef
    strategy_ref: StrategyRef
    execution_series: SeriesId
    seed: int
    account: AccountSpec
    risk_policy_ref: PolicyRef
    execution_policy_ref: PolicyRef
    cost_model_ref: PolicyRef
    conversion_policy_ref: PolicyRef
    delay_scenario_ref: PolicyRef
    symbol_spec_ref: SymbolSpecRef
    calendar_ref: str
    timeframe_def_refs: tuple[TimeframeRef, ...]
    code_digest: CodeDigest
    lock_digest: LockDigest
    env_digest: EnvDigest
    #: 変換の組（2026-10-21 改訂。R-11、実装 PR の仮置き 61）。
    variant: Variant
    #: 時刻の規則の表の参照（run manifest の `time_rule_table_ref`。HistData の経路は `None`）。
    time_rule_table_ref: TimeRuleTableRef | None
    #: run の終わり方（独立口座の単位から作るので `MARK_TO_MARKET`。R-11・D06 §9.3 の改訂）。
    run_end: RunEndMode

    def __post_init__(self) -> None:
        if not isinstance(self.variant, Variant):
            raise KernelValueError("ComparisonBasis.variant must be a Variant")
        if self.time_rule_table_ref is not None and not isinstance(
            self.time_rule_table_ref, TimeRuleTableRef
        ):
            raise KernelValueError("ComparisonBasis.time_rule_table_ref must be a TimeRuleTableRef")
        if not isinstance(self.run_end, RunEndMode):
            raise KernelValueError("ComparisonBasis.run_end must be a RunEndMode")
        for label, expected in (
            ("research_policy_ref", PolicyRef),
            ("snapshot_ref", SnapshotRef),
            ("strategy_ref", StrategyRef),
            ("execution_series", SeriesId),
            ("account", AccountSpec),
            ("risk_policy_ref", PolicyRef),
            ("execution_policy_ref", PolicyRef),
            ("cost_model_ref", PolicyRef),
            ("conversion_policy_ref", PolicyRef),
            ("delay_scenario_ref", PolicyRef),
            ("symbol_spec_ref", SymbolSpecRef),
            ("code_digest", CodeDigest),
            ("lock_digest", LockDigest),
            ("env_digest", EnvDigest),
        ):
            if not isinstance(getattr(self, label), expected):
                raise KernelValueError(f"ComparisonBasis.{label} must be a {expected.__name__}")
        for label in ("metric_set_version", "seed"):
            value = getattr(self, label)
            if isinstance(value, bool) or not isinstance(value, int):
                raise KernelValueError(f"ComparisonBasis.{label} must be an int")
        if not isinstance(self.calendar_ref, str) or not self.calendar_ref:
            raise KernelValueError("ComparisonBasis.calendar_ref must be a non-empty str")
        if not isinstance(self.timeframe_def_refs, tuple) or not all(
            isinstance(item, TimeframeRef) for item in self.timeframe_def_refs
        ):
            raise KernelValueError("ComparisonBasis.timeframe_def_refs must be TimeframeRef")


@dataclass(frozen=True, slots=True)
class ComparisonBasisV6(ComparisonBasis):
    """形式版 6・7 の台帳の行が持つ比較の前提（人間の決定 2026-12-31。D09 §3）。

    run manifest の「入力」と「ポリシー」の群に後から足された 3 項目を、同じ名前・同じ型で持つ。
    `None` は「その実行が使っていない」。`ComparisonBasis` には欄が無く、「記録に無い」を表す
    （使ったかどうかは、台帳の行からは分からない）。
    """

    #: 円への換算に使うデータの snapshot（決済通貨と口座通貨が同じ実行は `None`）。
    conversion_snapshot_ref: SnapshotRef | None
    #: スワップの値の版（スワップを計上しない実行は `None`）。
    swap_table_ref: SwapTableRef | None
    #: 幅の表の版（固定の幅の実行は `None`）。
    spread_table_ref: SpreadTableRef | None

    def __post_init__(self) -> None:
        ComparisonBasis.__post_init__(self)
        for label, expected in (
            ("conversion_snapshot_ref", SnapshotRef),
            ("swap_table_ref", SwapTableRef),
            ("spread_table_ref", SpreadTableRef),
        ):
            value = getattr(self, label)
            if value is not None and not isinstance(value, expected):
                raise KernelValueError(
                    f"ComparisonBasisV6.{label} must be a {expected.__name__} or None"
                )


class TrialLedgerEvent(Enum):
    """試行台帳の行の種類（D09 §3・§10.10）。"""

    STARTED = "STARTED"
    FINISHED = "FINISHED"


#: 台帳の行の形式版（D09 §10.12.6。v0.3 で 1。2026-10-21 改訂で 2 に上げた: 行の `basis` を組
#: ごとの写像にし、開始の行に系譜、結末の行に組ごとの結果を足した。R-11。版 1 の行は読込の検査
#: L4 で止める。改訂 PR の仮置き 42 (a)）。もう書いてある版 2 の行は、版 2 の形のまま読む
#: （人間の決定 2026-12-24。D46 の決定 D46-R7）。新しく書く行には使わない。
TRIAL_LEDGER_SCHEMA_VERSION_2: Final = 2
#: 版 2 の全項目に、行の種類・事前スクリーニングの結果・事前スクリーニングの結果のファイルの
#: ハッシュ値を足した行の形式版（人間の決定 2026-12-24。D46 の決定 D46-Q4・D46-R1）。
#: もう書いてある行を読むためだけに残す。
TRIAL_LEDGER_SCHEMA_VERSION_3: Final = 3
#: 項目は版 3 と同じで、実行していない候補の組の結果を空にできる行の形式版（D68 の決定
#: D68-2 = A。`TrialLedgerEntryV4`）。もう書いてある行を読むためだけに残す。
TRIAL_LEDGER_SCHEMA_VERSION_4: Final = 4
#: 段の比較の行だけが使う行の形式版（D45 の決定 B2-3・B2-20）。版 4 の全項目に、実行した組と段の
#: 結果のファイルのハッシュ値を足す（`TrialLedgerEntryV5`）。もう書いてある行を読むためだけに残す。
TRIAL_LEDGER_SCHEMA_VERSION_5: Final = 5
#: これから書く、探索・比較の基準・事前スクリーニングの行の形式版（人間の決定
#: 2026-12-31・2027-01-01。D09 §3・§10.12.6）。版 4 との違いは、比較の前提が
#: `ComparisonBasisV6` であることだけ。
TRIAL_LEDGER_SCHEMA_VERSION: Final = 6
#: これから書く、段の比較の行の形式版。版 5 との違いは、版 6 と同じ。
TRIAL_LEDGER_SCHEMA_VERSION_7: Final = 7


class LedgerRowKind(Enum):
    """試行台帳の行の種類（形式版 3 以上の `kind`。D46 の決定 D46-R1、D45 の決定 D45-9）。"""

    #: 探索の実験。
    SEARCH = "SEARCH"
    #: 比較の基準の実験（名前の頭 `baseline_`。D45 §5）。
    BASELINE = "BASELINE"
    #: 事前スクリーニング（実験の名前の頭 `screening_`。D46）。
    SCREENING = "SCREENING"
    #: 段の比較の段 1 つ（実験の名前の頭 `stage_`。D45 §4.7・§20.6）。
    STAGE = "STAGE"


#: 段の比較の行の実験の名前の頭（事前スクリーニングの頭と同じ役目。D45 §20.6）。
STAGE_EXPERIMENT_PREFIX: Final = "stage_"


#: 事前スクリーニングの行の実験の名前の頭（D46 の 1 回目の軽い確認 a）。
SCREENING_EXPERIMENT_PREFIX: Final = "screening_"


#: 比較の基準の実験の名前の頭（`baseline_comparison.BASELINE_EXPERIMENT_PREFIX` と同じ字。判定の
#: 部品は比べの部品を import しないので値を写す。テストが同じことを確かめる）。
LEDGER_BASELINE_PREFIX: Final = "baseline_"


def _baseline_names(experiment_name: str, strategy_id: str) -> bool:
    return any(name.startswith(LEDGER_BASELINE_PREFIX) for name in (experiment_name, strategy_id))


def ledger_kind_of_names(experiment_name: str, strategy_id: str) -> LedgerRowKind:
    """実験と戦略の名前の頭から決まる行の種類（D45 の決定 A2-Q3、D46 の軽い確認 a）。

    事前スクリーニングと段の比較は実験の名前の頭だけで見る（事前スクリーニングの行の戦略の名前は
    本番と同じ。決定 D46-Q6）。
    """
    if experiment_name.startswith(STAGE_EXPERIMENT_PREFIX):
        return LedgerRowKind.STAGE
    if experiment_name.startswith(SCREENING_EXPERIMENT_PREFIX):
        return LedgerRowKind.SCREENING
    if _baseline_names(experiment_name, strategy_id):
        return LedgerRowKind.BASELINE
    return LedgerRowKind.SEARCH


class ScreeningLedgerResult(Enum):
    """事前スクリーニングの終わりの行に書く結果（決定 D46-Q4・D46-R2）。

    初めの 4 つは `ScreeningVerdict` と同じ値。`UNAVAILABLE`（出せない）の理由の文は台帳に書かず、
    事前スクリーニングの結果のファイルで見る。
    """

    DISPLAY_ONLY = "DISPLAY_ONLY"
    PASS = "PASS"
    UNDECIDABLE = "UNDECIDABLE"
    DROP = "DROP"
    UNAVAILABLE = "UNAVAILABLE"


class StageLedgerResult(Enum):
    """段の終わりの行に書く、段の終わり方（D45 §20.6.3）。理由の文は、段の結果のファイルで見る。"""

    #: 計算が最後まで正しく終わり、比べに使える結果がある。
    AVAILABLE = "AVAILABLE"
    #: 計算が途中で失敗し、比べに使えない（出せない）。
    UNAVAILABLE = "UNAVAILABLE"


class ChangeKind(Enum):
    """系譜の変更の種類（D13 §7.1、仮置き 9）。"""

    HYPOTHESIS = "HYPOTHESIS"
    PARAMETERS = "PARAMETERS"
    STRATEGY_CODE = "STRATEGY_CODE"
    RETRY = "RETRY"
    POLICY_REVISION = "POLICY_REVISION"
    DATA = "DATA"


@dataclass(frozen=True, slots=True)
class LineageSource:
    """系譜の元の実行 `(experiment_id, execution)`（D13 §7.1 の `derived_from`）。"""

    experiment_id: ExperimentId
    execution: int

    def __post_init__(self) -> None:
        if not isinstance(self.experiment_id, ExperimentId):
            raise KernelValueError("LineageSource.experiment_id must be an ExperimentId")
        if isinstance(self.execution, bool) or not isinstance(self.execution, int):
            raise KernelValueError("LineageSource.execution must be an int")
        if self.execution < 1:
            raise KernelValueError("LineageSource.execution must be >= 1")


@dataclass(frozen=True, slots=True)
class Lineage:
    """開始の行の系譜（D13 §7.1・§7.3、D09 §10.10 の 2026-10-21 改訂。仮置き 9、実装 PR の
    仮置き 56）。

    - `derived_from`: 元の実行（無ければ `None`）。
    - `change_kinds`: 変更の種類（書いた順、重複なし）。
    - `viewed_before`: 元の実行までに見た検証区間（元の実行の検証区間と、その元の実行の
      `viewed_before` の和。開始の順に重複を除く）。元の実行が無ければ空。
    - `note_digest`: 理由の文の SHA-256（本文は実験の版のディレクトリの記録票の実験設定に残る）。
    """

    derived_from: LineageSource | None
    change_kinds: tuple[ChangeKind, ...]
    viewed_before: tuple[Interval, ...]
    note_digest: ContentDigest | None

    def __post_init__(self) -> None:
        if self.derived_from is not None and not isinstance(self.derived_from, LineageSource):
            raise KernelValueError("Lineage.derived_from must be a LineageSource or None")
        if not isinstance(self.change_kinds, tuple) or not all(
            isinstance(item, ChangeKind) for item in self.change_kinds
        ):
            raise KernelValueError("Lineage.change_kinds must be a tuple of ChangeKind")
        if len(set(self.change_kinds)) != len(self.change_kinds):
            raise KernelValueError("Lineage.change_kinds に同じ種類が 2 つある")
        if not isinstance(self.viewed_before, tuple) or not all(
            isinstance(item, Interval) for item in self.viewed_before
        ):
            raise KernelValueError("Lineage.viewed_before must be a tuple of Interval")
        if len(set(self.viewed_before)) != len(self.viewed_before):
            raise KernelValueError("Lineage.viewed_before に同じ区間が 2 つある")
        if self.derived_from is None and self.viewed_before:
            raise KernelValueError("元の実行の無い系譜は見た検証区間を持たない")
        if self.note_digest is not None and not isinstance(self.note_digest, ContentDigest):
            raise KernelValueError("Lineage.note_digest must be a ContentDigest or None")


@dataclass(frozen=True, slots=True)
class VariantLedgerResult:
    """結末の行の組ごとの結果（D09 §10.10・§10.12 の 2026-10-21 改訂。実装 PR の仮置き 55）。"""

    status: ExperimentStatus
    verdict: SearchVerdict
    frequency_class: str | None
    profitability: ProfitabilityAxis
    evidence: EvidenceAxis
    hold: bool | None

    def __post_init__(self) -> None:
        from odyssey_fx.evaluation.domain.experiment import ExperimentStatus

        if not isinstance(self.status, ExperimentStatus):
            raise KernelValueError("VariantLedgerResult.status must be an ExperimentStatus")
        if not isinstance(self.verdict, SearchVerdict):
            raise KernelValueError("VariantLedgerResult.verdict must be a SearchVerdict")
        if self.frequency_class is not None and (
            not isinstance(self.frequency_class, str)
            or not _CLASS_NAME.fullmatch(self.frequency_class)
        ):
            raise KernelValueError("VariantLedgerResult.frequency_class must be a class name")
        if not isinstance(self.profitability, ProfitabilityAxis):
            raise KernelValueError("VariantLedgerResult.profitability must be a ProfitabilityAxis")
        if not isinstance(self.evidence, EvidenceAxis):
            raise KernelValueError("VariantLedgerResult.evidence must be an EvidenceAxis")
        if self.hold is not None and not isinstance(self.hold, bool):
            raise KernelValueError("VariantLedgerResult.hold must be a bool or None")


@dataclass(frozen=True, slots=True)
class LedgerResults:
    """結末の行の組の結果（組の判定の印と組ごとの結果。実装 PR の仮置き 55）。

    組の判定そのものは行の最上位の `verdict` に置く（最上位は実験の状態と組の判定）。実行して
    いない候補の組の結果は `None`（空でよい行かどうかは、読込の検査 L5 が見る。D68 §3.3）。
    """

    split: bool
    hold: bool | None
    variants: RunVariants[VariantLedgerResult]

    def __post_init__(self) -> None:
        if not isinstance(self.split, bool):
            raise KernelValueError("LedgerResults.split must be a bool")
        if self.hold is not None and not isinstance(self.hold, bool):
            raise KernelValueError("LedgerResults.hold must be a bool or None")
        if not isinstance(self.variants, RunVariants):
            raise KernelValueError(
                "LedgerResults.variants must be RunVariants[VariantLedgerResult]"
            )
        self.variants.require(VariantLedgerResult, "LedgerResults.variants")


#: 実行ごとの乱数（16進で 32 文字以上＝128 ビット以上。D09 §10.12.1 の W3）。
_NONCE: Final = re.compile(r"[0-9a-f]{32,}")


@dataclass(frozen=True, slots=True)
class TrialLedgerEntry:
    """試行台帳の1行（D09 §3・§10.10）。

    構築時に検査するのは**項目ごとの型だけ**である。行の種類ごとの形（L5）・判定と用途の組
    （L10）は読込の検査が台帳の行の列に当てる（`ledger_defect`）。構築で拒否すると、それらの
    食い違いが「型に合わない（L4）」として報告され、種類が分からなくなる（D09 §10.12.2）。

    この型そのものは形式版 2 の行である（もう書いてある行を、書いたときの形のまま読む）。
    これから書く行は `TrialLedgerEntryV6`（段の行は `TrialLedgerEntryV7`）。
    """

    schema_version: int
    event: TrialLedgerEvent
    experiment_id: ExperimentId
    execution: int
    execution_nonce: str
    experiment_name: str
    experiment_version: int
    strategy_id: str
    basis: Paired[ComparisonBasis]
    trial_count: int
    search_plan_digest: ContentDigest
    validation_intervals: tuple[Interval, ...]
    final_holdout: FinalHoldoutSpec | None
    purpose: StandardPurpose
    lineage: Lineage | None
    status: ExperimentStatus | None
    verdict: SearchVerdict | None
    frequency_class: str | None
    results: LedgerResults | None

    def __post_init__(self) -> None:
        from odyssey_fx.evaluation.domain.experiment import ExperimentStatus

        if LEDGER_ENTRY_TYPES.get(self.schema_version) is not type(self):
            raise KernelValueError(
                f"{type(self).__name__} does not hold the schema_version {self.schema_version!r}"
            )
        if not isinstance(self.event, TrialLedgerEvent):
            raise KernelValueError("TrialLedgerEntry.event must be a TrialLedgerEvent")
        if not isinstance(self.experiment_id, ExperimentId):
            raise KernelValueError("TrialLedgerEntry.experiment_id must be an ExperimentId")
        for label in ("execution", "experiment_version", "trial_count"):
            value = getattr(self, label)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise KernelValueError(f"TrialLedgerEntry.{label} must be an int >= 1")
        if not isinstance(self.execution_nonce, str) or not _NONCE.fullmatch(self.execution_nonce):
            raise KernelValueError(
                "TrialLedgerEntry.execution_nonce must be at least 32 lowercase hex characters"
                " (128 bits. D09 §10.12.1 の W3)"
            )
        _require_name(self.experiment_name, "TrialLedgerEntry.experiment_name")
        _require_name(self.strategy_id, "TrialLedgerEntry.strategy_id")
        if not isinstance(self.basis, Paired):
            raise KernelValueError("TrialLedgerEntry.basis must be Paired[ComparisonBasis]")
        self.basis.require(ComparisonBasis, "TrialLedgerEntry.basis")
        if any(item.variant is not variant for variant, item in self.basis.items()):
            raise KernelValueError("TrialLedgerEntry.basis の組と比較の前提の組が違う")
        basis_type = ledger_basis_type(self.schema_version)
        if any(type(item) is not basis_type for _, item in self.basis.items()):
            raise KernelValueError(
                f"the schema_version {self.schema_version} holds a {basis_type.__name__}"
            )
        if self.lineage is not None and not isinstance(self.lineage, Lineage):
            raise KernelValueError("TrialLedgerEntry.lineage must be a Lineage or None")
        if self.results is not None and not isinstance(self.results, LedgerResults):
            raise KernelValueError("TrialLedgerEntry.results must be LedgerResults or None")
        if not isinstance(self.search_plan_digest, ContentDigest):
            raise KernelValueError("TrialLedgerEntry.search_plan_digest must be a ContentDigest")
        if (
            not isinstance(self.validation_intervals, tuple)
            or not self.validation_intervals
            or not all(isinstance(item, Interval) for item in self.validation_intervals)
        ):
            raise KernelValueError(
                "TrialLedgerEntry.validation_intervals must be a non-empty tuple of Interval"
            )
        if self.final_holdout is not None and not isinstance(self.final_holdout, FinalHoldoutSpec):
            raise KernelValueError("TrialLedgerEntry.final_holdout must be a FinalHoldoutSpec")
        if not isinstance(self.purpose, StandardPurpose):
            raise KernelValueError("TrialLedgerEntry.purpose must be a StandardPurpose")
        if self.status is not None and not isinstance(self.status, ExperimentStatus):
            raise KernelValueError("TrialLedgerEntry.status must be an ExperimentStatus or None")
        if self.verdict is not None and not isinstance(self.verdict, SearchVerdict):
            raise KernelValueError("TrialLedgerEntry.verdict must be a SearchVerdict or None")
        if self.frequency_class is not None and (
            not isinstance(self.frequency_class, str)
            or not _CLASS_NAME.fullmatch(self.frequency_class)
        ):
            raise KernelValueError("TrialLedgerEntry.frequency_class must be a class name or None")

    @property
    def key(self) -> tuple[ExperimentId, int, TrialLedgerEvent]:
        """台帳の行の主キー `(experiment_id, execution, event)`（D09 §10.10。L6）。"""
        return (self.experiment_id, self.execution, self.event)


@dataclass(frozen=True, slots=True)
class TrialLedgerEntryV3(TrialLedgerEntry):
    """形式版 3 の行（人間の決定 2026-12-24。D46 の決定 D46-Q4・D46-R1〜D46-R3）。

    - `kind`: 行の種類。名前の頭と食い違う行は読込の検査 L5 で止める。
    - `screening_result`・`screening_artifact_digest`: 事前スクリーニングの終わりの行だけが持つ
      結果と、結果のファイル `screening.json` の SHA-256。ほかの行では空。
    """

    kind: LedgerRowKind
    screening_result: ScreeningLedgerResult | None
    screening_artifact_digest: ContentDigest | None

    def __post_init__(self) -> None:
        TrialLedgerEntry.__post_init__(self)
        if not isinstance(self.kind, LedgerRowKind):
            raise KernelValueError("TrialLedgerEntryV3.kind must be a LedgerRowKind")
        if self.screening_result is not None and not isinstance(
            self.screening_result, ScreeningLedgerResult
        ):
            raise KernelValueError(
                "TrialLedgerEntryV3.screening_result must be a ScreeningLedgerResult or None"
            )
        if self.screening_artifact_digest is not None and not isinstance(
            self.screening_artifact_digest, ContentDigest
        ):
            raise KernelValueError(
                "TrialLedgerEntryV3.screening_artifact_digest must be a ContentDigest or None"
            )


@dataclass(frozen=True, slots=True)
class TrialLedgerEntryV4(TrialLedgerEntryV3):
    """形式版 4 の行（D68 の決定 D68-2 = A）。項目は版 3 と同じで、結末の行の候補の組の結果を
    空にできる（空でよい条件は読込の検査 L5。D68 §3.3）。"""


@dataclass(frozen=True, slots=True)
class TrialLedgerEntryV5(TrialLedgerEntryV4):
    """形式版 5 の行（段の比較の行だけ。D45 の決定 B2-3・B2-20、§20.6）。

    - `stage_variants`: 段が実行した組（標準の組だけか、標準と候補の順）。始めと終わりの両方の行が
      持つ。`basis` には、実行しない組の値も書く。
    - `stage_result`: 段の終わり方（結果がある・出せない）。終わりの行だけが持つ。
    - `stage_result_digest`: 段の結果のファイルの SHA-256。終わりの行だけが持つ。
    """

    stage_variants: tuple[Variant, ...]
    stage_result: StageLedgerResult | None
    stage_result_digest: ContentDigest | None

    def __post_init__(self) -> None:
        TrialLedgerEntryV4.__post_init__(self)
        if self.stage_variants not in (VARIANTS, (Variant.STANDARD,)):
            raise KernelValueError(
                "TrialLedgerEntryV5.stage_variants は、標準の組だけか、標準と候補の順"
            )
        if self.stage_result is not None and not isinstance(self.stage_result, StageLedgerResult):
            raise KernelValueError(
                "TrialLedgerEntryV5.stage_result must be a StageLedgerResult or None"
            )
        if self.stage_result_digest is not None and not isinstance(
            self.stage_result_digest, ContentDigest
        ):
            raise KernelValueError(
                "TrialLedgerEntryV5.stage_result_digest must be a ContentDigest or None"
            )


@dataclass(frozen=True, slots=True)
class TrialLedgerEntryV6(TrialLedgerEntryV4):
    """形式版 6 の行。項目は版 4 と同じで、比較の前提が `ComparisonBasisV6`（D09 §10.12.6）。"""


@dataclass(frozen=True, slots=True)
class TrialLedgerEntryV7(TrialLedgerEntryV5):
    """形式版 7 の行（段の比較の行だけ）。項目は版 5 と同じで、比較の前提が `ComparisonBasisV6`
    （D09 §10.12.6）。"""


#: 読める行の形式版と、その型（形式版 1 の行は読込で止める）。
LEDGER_ENTRY_TYPES: Final[Mapping[int, type[TrialLedgerEntry]]] = MappingProxyType(
    {
        TRIAL_LEDGER_SCHEMA_VERSION_2: TrialLedgerEntry,
        TRIAL_LEDGER_SCHEMA_VERSION_3: TrialLedgerEntryV3,
        TRIAL_LEDGER_SCHEMA_VERSION_4: TrialLedgerEntryV4,
        TRIAL_LEDGER_SCHEMA_VERSION_5: TrialLedgerEntryV5,
        TRIAL_LEDGER_SCHEMA_VERSION: TrialLedgerEntryV6,
        TRIAL_LEDGER_SCHEMA_VERSION_7: TrialLedgerEntryV7,
    }
)


def ledger_basis_type(schema_version: int) -> type[ComparisonBasis]:
    """その形式版の行が持つ比較の前提の型（版 6 以上は 3 項目を足した型。D09 §10.12.6）。"""
    if schema_version >= TRIAL_LEDGER_SCHEMA_VERSION:
        return ComparisonBasisV6
    return ComparisonBasis


def candidate_is_needed(kind: LedgerRowKind, standard: SearchVerdict) -> bool:
    """標準の組の判定の後に、候補の組も計算するか（D68 §3.1 の 4、§8 の仮決定 5）。

    標準の組が「満たす」（機構の確認で条件をすべて満たしたときを含む）か、比較の基準の実験なら
    計算する。ほかは、候補の組の結果によらず版の判定が「満たす」にならないので計算しない。
    """
    return kind is LedgerRowKind.BASELINE or standard in _MET_VERDICTS


def ledger_kind(entry: TrialLedgerEntry) -> LedgerRowKind:
    """行の種類。形式版 3 以上は欄から、形式版 2 は名前の頭から読む（決定 D46-R7）。

    形式版 2 の行に事前スクリーニングは無い（事前スクリーニングの行は版 3 以上でだけ書く）ので、
    版 2 の行の名前が `screening_` で始まっていても探索（か基準）として読む。
    """
    if isinstance(entry, TrialLedgerEntryV3):
        return entry.kind
    if _baseline_names(entry.experiment_name, entry.strategy_id):
        return LedgerRowKind.BASELINE
    return LedgerRowKind.SEARCH


def screening_ledger_experiment_id(
    *,
    experiment_name: str,
    experiment_version: int,
    screening_version: int,
    plan: SearchPlan,
    period: Interval,
) -> ExperimentId:
    """事前スクリーニング専用の実験の識別子（決定 D46-Q1）。

    カードの実験の名前（頭を付ける前）・版・事前スクリーニングの版・探索の計画・見た区間から
    計算する。同じ事前スクリーニングのやり直しは同じ識別子になり、2 回目の実行と数える。本番の識別子
    （記録票から計算する。D07 §19.2）とは材料の形が違うので同じ値にならない。
    """
    return ExperimentId(
        digest(
            {
                "ledger_row_kind": LedgerRowKind.SCREENING.value,
                "experiment_name": experiment_name,
                "experiment_version": experiment_version,
                "screening_version": screening_version,
                "search_plan": plan,
                "period": period,
            }
        )
    )


def stage_ledger_experiment_id(
    *, card: ExperimentId, card_outcome: ContentDigest, stage: str, strategy: StrategyRef
) -> ExperimentId:
    """段の行の実験の識別子（D45 §20.6）。

    カードの最初の版の実験・その結末の記録のファイルの SHA-256・段の名前・段の戦略から計算する。
    同じ段のやり直しは同じ識別子になり、2 回目の実行と数える。
    """
    return ExperimentId(
        digest(
            {
                "ledger_row_kind": LedgerRowKind.STAGE.value,
                "card_experiment_id": card,
                "card_outcome": card_outcome,
                "stage": stage,
                "strategy": strategy,
            }
        )
    )


def ledger_line_digest(entry: TrialLedgerEntry, prev: ContentDigest | None) -> ContentDigest:
    """台帳の行のダイジェスト `digest({entry, prev})`（D09 §10.12.6。`digest` 自身は入れない）。

    `prev` は直前の行のダイジェストの16進文字列（最初の行は `null`）として入れる。
    """
    return digest({"entry": entry, "prev": None if prev is None else prev.hex})


@dataclass(frozen=True, slots=True)
class TrialLedgerLine:
    """台帳のファイルの1行（D09 §3・§10.12.1・§10.12.6）: 台帳の行・直前の行のダイジェスト・この行の
    ダイジェスト。`digest` は `{entry, prev}` から計算し直した値と一致しなければならない。"""

    entry: TrialLedgerEntry
    prev: ContentDigest | None
    digest: ContentDigest

    def __post_init__(self) -> None:
        if not isinstance(self.entry, TrialLedgerEntry):
            raise KernelValueError("TrialLedgerLine.entry must be a TrialLedgerEntry")
        if self.prev is not None and not isinstance(self.prev, ContentDigest):
            raise KernelValueError("TrialLedgerLine.prev must be a ContentDigest or None")
        if not isinstance(self.digest, ContentDigest):
            raise KernelValueError("TrialLedgerLine.digest must be a ContentDigest")
        if self.digest != ledger_line_digest(self.entry, self.prev):
            raise KernelValueError(
                "TrialLedgerLine.digest は {entry, prev} から計算し直した値と一致しなければならない"
                "（D09 §10.12.6）"
            )

    @classmethod
    def of(cls, entry: TrialLedgerEntry, prev: ContentDigest | None) -> TrialLedgerLine:
        """行の包みを組み立てる（ダイジェストはここで計算する）。"""
        return cls(entry=entry, prev=prev, digest=ledger_line_digest(entry, prev))


@dataclass(frozen=True, slots=True)
class TrialLedgerBinding:
    """実行番号を成果物へ束縛する記録 `search/ledger_execution.json`（D09 §3・§10.12.3）。"""

    schema_version: int
    experiment_id: ExperimentId
    execution: int
    started_line_digest: ContentDigest

    def __post_init__(self) -> None:
        if isinstance(self.schema_version, bool) or self.schema_version != 1:
            raise KernelValueError("TrialLedgerBinding.schema_version must be 1")
        if not isinstance(self.experiment_id, ExperimentId):
            raise KernelValueError("TrialLedgerBinding.experiment_id must be an ExperimentId")
        if isinstance(self.execution, bool) or not isinstance(self.execution, int):
            raise KernelValueError("TrialLedgerBinding.execution must be an int")
        if self.execution < 1:
            raise KernelValueError("TrialLedgerBinding.execution must be >= 1")
        if not isinstance(self.started_line_digest, ContentDigest):
            raise KernelValueError("TrialLedgerBinding.started_line_digest must be a ContentDigest")


class TrialLedgerDefect(Enum):
    """読込で台帳を読めないとする理由（D09 §3・§10.12.2 の L0・L2〜L11）。"""

    FILE_MISSING = "FILE_MISSING"
    FILE_UNREADABLE = "FILE_UNREADABLE"
    LINE_CORRUPT = "LINE_CORRUPT"
    CHAIN_BROKEN = "CHAIN_BROKEN"
    ENTRY_INVALID = "ENTRY_INVALID"
    EVENT_SHAPE = "EVENT_SHAPE"
    DUPLICATE_KEY = "DUPLICATE_KEY"
    EXECUTION_GAP = "EXECUTION_GAP"
    ORPHAN_FINISHED = "ORPHAN_FINISHED"
    INVARIANT_MISMATCH = "INVARIANT_MISMATCH"
    VERDICT_PURPOSE = "VERDICT_PURPOSE"
    UNMATCHED_BINDING = "UNMATCHED_BINDING"


#: 結末の行の不変項目から外す項目（D09 §10.12.2 の L9）。
_VARIANT_FIELDS: Final = frozenset(
    {
        "event",
        "status",
        "verdict",
        "frequency_class",
        "results",
        "screening_result",
        "screening_artifact_digest",
        "stage_result",
        "stage_result_digest",
    }
)


def _invariants(entry: TrialLedgerEntry) -> dict[str, object]:
    return {
        name: getattr(entry, name)
        for name in type(entry).__dataclass_fields__
        if name not in _VARIANT_FIELDS
    }


def _shape_defect(entry: TrialLedgerEntry) -> str | None:
    """L5: 行の種類ごとの形。合っていれば `None`、違えば理由。"""
    from odyssey_fx.evaluation.domain.experiment import ExperimentStatus

    if isinstance(entry, TrialLedgerEntryV3):
        named = ledger_kind_of_names(entry.experiment_name, entry.strategy_id)
        if entry.kind is not named:
            return f"the kind {entry.kind.value} does not match the names ({named.value})"
        screened = (entry.screening_result, entry.screening_artifact_digest)
        if (entry.kind is LedgerRowKind.STAGE) is not isinstance(entry, TrialLedgerEntryV5):
            return "the lines of a stage, and only those, have the schema version 5 or 7"
        if entry.kind is LedgerRowKind.SCREENING and entry.event is TrialLedgerEvent.FINISHED:
            return _screening_finish_defect(entry)
        if any(item is not None for item in screened):
            return "only the FINISHED line of a screening has a screening result and its digest"
        if isinstance(entry, TrialLedgerEntryV5):
            return _stage_defect(entry)
    if entry.event is TrialLedgerEvent.STARTED:
        if (
            entry.status is not None
            or entry.verdict is not None
            or entry.frequency_class is not None
            or entry.results is not None
        ):
            return "a STARTED line has status / verdict / frequency_class / results all null"
        return None
    if entry.status not in (ExperimentStatus.COMPLETED, ExperimentStatus.FAILED_POST_RUN_CHECK):
        return "a FINISHED line has the status COMPLETED or FAILED_POST_RUN_CHECK"
    if entry.verdict is None:
        return "a FINISHED line has a verdict (the combined verdict)"
    # 形式版 2（実装 PR の仮置き 55）: 頻度区分は組ごと（`results`）に置き、最上位は空。
    if entry.frequency_class is not None:
        return "a FINISHED line keeps frequency_class null; the classes are per variant in results"
    if entry.results is None:
        return "a FINISHED line has the results of the variants"
    if entry.results.variants.candidate is None:
        return _candidate_not_run_defect(entry, entry.results)
    return None


def _candidate_not_run_defect(entry: TrialLedgerEntry, results: LedgerResults) -> str | None:
    """L5 の候補の組の結果が空の行: 空でよいのは、形式版 4 以上の、比較の基準でも「満たす」でもない
    行だけ（D68 §3.3）。版の判定は標準の組の区分のままで、割れた・保留の印は付かない。"""
    if not isinstance(entry, TrialLedgerEntryV4):
        return "only a line of the schema version 4 or later may leave the candidate variant null"
    if entry.kind is LedgerRowKind.BASELINE:
        return "a baseline line always has the results of the candidate variant"
    if entry.verdict in _MET_VERDICTS:
        return "a line that meets the standard has the results of the candidate variant"
    if entry.verdict is not results.variants.standard.verdict:
        return "without the candidate variant the verdict is that of the standard variant"
    if results.split or results.hold is not None:
        return "without the candidate variant split is false and hold is null"
    return None


def _screening_finish_defect(entry: TrialLedgerEntryV3) -> str | None:
    """L5 の事前スクリーニングの終わりの行: 判定の欄は空で、結果と結果のファイルの要約値を持つ。"""
    from odyssey_fx.evaluation.domain.experiment import ExperimentStatus

    if entry.status is not ExperimentStatus.COMPLETED:
        return "the FINISHED line of a screening has the status COMPLETED"
    if any(item is not None for item in (entry.verdict, entry.frequency_class, entry.results)):
        return "a screening is not judged: verdict / frequency_class / results are null"
    if entry.screening_result is None or entry.screening_artifact_digest is None:
        return "the FINISHED line of a screening has its result and the digest of screening.json"
    return None


def _stage_defect(entry: TrialLedgerEntryV5) -> str | None:
    """L5 の段の行: 判定の欄は空で、終わりの行だけが状態・終わり方・結果のファイルのハッシュ値を
    持つ。"""
    from odyssey_fx.evaluation.domain.experiment import ExperimentStatus

    if any(item is not None for item in (entry.verdict, entry.frequency_class, entry.results)):
        return "a stage is not judged: verdict / frequency_class / results are null"
    if entry.trial_count != 1 or entry.lineage is not None:
        return "a line of a stage has the trial_count 1 and no lineage"
    ending = (entry.stage_result, entry.stage_result_digest)
    if entry.event is TrialLedgerEvent.STARTED:
        if entry.status is not None or any(item is not None for item in ending):
            return "the STARTED line of a stage has no status, no result and no result digest"
        return None
    if entry.status is not ExperimentStatus.COMPLETED or any(item is None for item in ending):
        return "the FINISHED line of a stage has the status COMPLETED, its result and the digest"
    return None


def _verdict_purpose_defect(entry: TrialLedgerEntry) -> str | None:
    """L10: 判定と用途の組が実験の判定の手順4 で作れる組か（D09 §7.3。Q33）。

    組の判定（最上位の `verdict`）と、実行した組ごとの判定の両方に当てる（実装 PR の仮置き 55）。
    """
    verdicts = [entry.verdict]
    if entry.results is not None:
        verdicts.extend(item.verdict for _, item in entry.results.variants.items())
    for verdict in verdicts:
        if (
            verdict is SearchVerdict.MEETS_STANDARD
            and entry.purpose is not StandardPurpose.STANDARD
        ):
            return "MEETS_STANDARD is made only when the purpose is STANDARD"
        if (
            verdict is SearchVerdict.MET_IN_MECHANISM_CHECK
            and entry.purpose is not StandardPurpose.MECHANISM_CHECK
        ):
            return "MET_IN_MECHANISM_CHECK is made only when the purpose is MECHANISM_CHECK"
    return None


def ledger_defect(
    lines: Sequence[TrialLedgerLine],
) -> tuple[TrialLedgerDefect, int, str] | None:
    """台帳の行の列に読込の検査 L3・L5〜L10 を当てる（D09 §10.12.2）。

    ファイルの先頭から行の順に当て、同じ行では検査の番号の順に当て、最初に当たった食い違いを
    `(種類, 行番号（1 始まり）, 理由)` で返す。食い違いが無ければ `None`。L1・L2・L4（バイト列
    から行を取り出す検査）は読込（アダプタ）が先に当て、型に直せた行だけをここへ渡す。
    """
    started: dict[tuple[ExperimentId, int], TrialLedgerEntry] = {}
    executions: dict[ExperimentId, int] = {}
    keys: set[tuple[ExperimentId, int, TrialLedgerEvent]] = set()
    previous: ContentDigest | None = None
    for number, line in enumerate(lines, start=1):
        if not isinstance(line, TrialLedgerLine):
            raise KernelValueError("ledger_defect requires TrialLedgerLine values")
        entry = line.entry
        if line.prev != previous:
            expected = "null" if previous is None else previous.hex
            observed = "null" if line.prev is None else line.prev.hex
            return (
                TrialLedgerDefect.CHAIN_BROKEN,
                number,
                f"prev {observed} does not equal the digest of the line before ({expected})",
            )
        previous = line.digest
        shape = _shape_defect(entry)
        if shape is not None:
            return (TrialLedgerDefect.EVENT_SHAPE, number, shape)
        if entry.key in keys:
            return (
                TrialLedgerDefect.DUPLICATE_KEY,
                number,
                f"(experiment_id, execution, event) = ({entry.experiment_id}, {entry.execution},"
                f" {entry.event.value}) appears twice",
            )
        keys.add(entry.key)
        pair = (entry.experiment_id, entry.execution)
        if entry.event is TrialLedgerEvent.STARTED:
            expected_execution = executions.get(entry.experiment_id, 0) + 1
            if entry.execution != expected_execution:
                return (
                    TrialLedgerDefect.EXECUTION_GAP,
                    number,
                    f"the STARTED line of {entry.experiment_id} has the execution"
                    f" {entry.execution}, expected {expected_execution}",
                )
            executions[entry.experiment_id] = entry.execution
            started[pair] = entry
            continue
        opening = started.get(pair)
        if opening is None:
            return (
                TrialLedgerDefect.ORPHAN_FINISHED,
                number,
                f"no STARTED line of ({entry.experiment_id}, {entry.execution}) comes before",
            )
        mine, theirs = _invariants(entry), _invariants(opening)
        if mine != theirs:
            differing = sorted(name for name, value in mine.items() if value != theirs.get(name))
            return (
                TrialLedgerDefect.INVARIANT_MISMATCH,
                number,
                f"the FINISHED line differs from its STARTED line in {differing}",
            )
        mismatch = _verdict_purpose_defect(entry)
        if mismatch is not None:
            return (TrialLedgerDefect.VERDICT_PURPOSE, number, mismatch)
    return None


def next_execution(lines: Sequence[TrialLedgerLine], experiment_id: ExperimentId) -> int:
    """実行番号の採番: 同じ `experiment_id` の開始の行の数 + 1（D09 §10.12.3 の1）。"""
    if not isinstance(experiment_id, ExperimentId):
        raise KernelValueError("next_execution requires an ExperimentId")
    return 1 + sum(
        1
        for line in lines
        if line.entry.experiment_id == experiment_id
        and line.entry.event is TrialLedgerEvent.STARTED
    )


def last_digest(lines: Sequence[TrialLedgerLine]) -> ContentDigest | None:
    """最後の完全な行のダイジェスト（行が無ければ `None`）。新しい行の `prev` に入れる。"""
    return lines[-1].digest if lines else None


def finished_entry(
    started: TrialLedgerEntry,
    *,
    status: ExperimentStatus,
    verdict: SearchVerdict,
    results: LedgerResults,
) -> TrialLedgerEntry:
    """結末の行: 開始の行の項目を写し、`status`（実験の状態）/ `verdict`（組の判定）/ `results`
    （組ごとの結果）だけを結末記録の値にする（D09 §10.12.3 の3。形式版 2 では `frequency_class` は
    空。実装 PR の仮置き 55。L9 に当たる行を作らない）。"""
    if not isinstance(started, TrialLedgerEntry) or started.event is not TrialLedgerEvent.STARTED:
        raise KernelValueError("finished_entry requires the STARTED entry of the execution")
    return replace(
        started,
        event=TrialLedgerEvent.FINISHED,
        status=status,
        verdict=verdict,
        frequency_class=None,
        results=results,
    )


def finished_screening_entry(
    started: TrialLedgerEntryV3,
    *,
    result: ScreeningLedgerResult,
    artifact_digest: ContentDigest,
) -> TrialLedgerEntryV3:
    """事前スクリーニングの終わりの行: 開始の行の項目を写し、結果と `screening.json` の要約値だけを
    足す（決定 D46-Q4・D46-R2・D46-R3。判定の欄は空のまま）。"""
    from odyssey_fx.evaluation.domain.experiment import ExperimentStatus

    if (
        not isinstance(started, TrialLedgerEntryV3)
        or started.event is not TrialLedgerEvent.STARTED
        or started.kind is not LedgerRowKind.SCREENING
    ):
        raise KernelValueError("finished_screening_entry requires the STARTED entry of a screening")
    return replace(
        started,
        event=TrialLedgerEvent.FINISHED,
        status=ExperimentStatus.COMPLETED,
        screening_result=result,
        screening_artifact_digest=artifact_digest,
    )


def finished_stage_entry(
    started: TrialLedgerEntryV5, *, result: StageLedgerResult, result_digest: ContentDigest
) -> TrialLedgerEntryV5:
    """段の終わりの行: 始めの行の項目を写し、状態・終わり方・結果のファイルの SHA-256 だけを足す
    （決定 B2-3。判定の欄は空のまま）。"""
    from odyssey_fx.evaluation.domain.experiment import ExperimentStatus

    if (
        not isinstance(started, TrialLedgerEntryV5)
        or started.event is not TrialLedgerEvent.STARTED
        or started.kind is not LedgerRowKind.STAGE
    ):
        raise KernelValueError("finished_stage_entry requires the STARTED entry of a stage")
    return replace(
        started,
        event=TrialLedgerEvent.FINISHED,
        status=ExperimentStatus.COMPLETED,
        stage_result=result,
        stage_result_digest=result_digest,
    )


def started_line_of(
    lines: Sequence[TrialLedgerLine], experiment_id: ExperimentId, execution: int
) -> TrialLedgerLine | None:
    """`(experiment_id, execution)` の開始の行（無ければ `None`）。"""
    for line in lines:
        entry = line.entry
        if (
            entry.event is TrialLedgerEvent.STARTED
            and entry.experiment_id == experiment_id
            and entry.execution == execution
        ):
            return line
    return None


def has_finished_line(
    lines: Sequence[TrialLedgerLine], experiment_id: ExperimentId, execution: int
) -> bool:
    """同じ番号の結末の行がもうあるか（D09 §10.12.3 の3 の (b)）。"""
    return any(
        line.entry.event is TrialLedgerEvent.FINISHED
        and line.entry.experiment_id == experiment_id
        and line.entry.execution == execution
        for line in lines
    )


def finished_line_of(
    lines: Sequence[TrialLedgerLine], experiment_id: ExperimentId, execution: int
) -> TrialLedgerLine | None:
    """`(experiment_id, execution)` の結末の行（無ければ `None`。D09 §10.12.3 の R7）。"""
    for line in lines:
        entry = line.entry
        if (
            entry.event is TrialLedgerEvent.FINISHED
            and entry.experiment_id == experiment_id
            and entry.execution == execution
        ):
            return line
    return None


@dataclass(frozen=True, slots=True)
class PriorExecution:
    """同じ戦略の先行の実行1件（D09 §10.10 の数え方 (b)）。

    `verdict` は、この実行の開始の行より前にある同じ番号の結末の行の判定（無ければ `None`）。
    """

    experiment_name: str
    experiment_version: int
    execution: int
    research_policy_ref: PolicyRef
    purpose: StandardPurpose
    search_plan_digest: ContentDigest
    verdict: SearchVerdict | None
    kind: LedgerRowKind = LedgerRowKind.SEARCH
    #: 事前スクリーニングの結果（事前スクリーニングの終わりの行があるときだけ。決定 D46-Q6 と軽い
    #: 確認 d）。
    screening_result: ScreeningLedgerResult | None = None
    #: 段の終わり方（段の終わりの行があるときだけ。D45 §20.6.3）。
    stage_result: StageLedgerResult | None = None


def stage_result_of(line: TrialLedgerLine | None) -> StageLedgerResult | None:
    """終わりの行の段の終わり方（行が無い・段でなければ `None`）。"""
    entry = None if line is None else line.entry
    return entry.stage_result if isinstance(entry, TrialLedgerEntryV5) else None


def screening_result_of(line: TrialLedgerLine | None) -> ScreeningLedgerResult | None:
    """終わりの行の事前スクリーニングの結果（行が無い・事前スクリーニングでなければ `None`）。"""
    entry = None if line is None else line.entry
    return entry.screening_result if isinstance(entry, TrialLedgerEntryV3) else None


@dataclass(frozen=True, slots=True)
class LedgerCounts:
    """レポートの台帳の節の数え方（D09 §10.10 の (a)(b)）。

    `overlapping_executions` と `overlapping_trials` は (a)（同じ検証区間を見た先行の実行の数と
    試行の数の合計。用途によらない）、`same_strategy` は (b)（同じ `strategy_id` の先行の実行。
    台帳の順）。
    """

    overlapping_executions: int
    overlapping_trials: int
    same_strategy: tuple[PriorExecution, ...]


def count_prior_executions(
    lines: Sequence[TrialLedgerLine], started: TrialLedgerLine
) -> LedgerCounts:
    """ある実行の開始の行より前の完全な行だけで数え方 (a)(b) を数える。

    D09 §10.10・§10.12.3 の R7。

    `started` は台帳の中のこの実行の開始の行（`lines` の要素として現れなければ構造エラー）。
    後から台帳が伸びても、数える範囲（開始の行より前）は変わらない（D07 §22.1 の決定論）。

    - (a) 先行の開始の行のうち、`validation_intervals` のどれかがこの実行の検証区間のどれかと
      重なる行の数と、それらの `trial_count` の合計。戦略・実験の名前・用途によらない。
    - (b) 先行の開始の行のうち `strategy_id` が同じものを台帳の順に。判定は、開始の行より前に
      ある同じ番号の結末の行から写す（無ければ `None`）。
    """
    if not isinstance(started, TrialLedgerLine) or started.entry.event is not (
        TrialLedgerEvent.STARTED
    ):
        raise KernelValueError("count_prior_executions requires the STARTED line of an execution")
    position = next(
        (index for index, line in enumerate(lines) if line.digest == started.digest), None
    )
    if position is None:
        raise KernelValueError("count_prior_executions: the STARTED line is not in the ledger")
    prior = tuple(lines[:position])
    mine = started.entry
    overlapping = 0
    trials = 0
    same: list[PriorExecution] = []
    for line in prior:
        entry = line.entry
        if entry.event is not TrialLedgerEvent.STARTED:
            continue
        if any(
            theirs.overlaps(ours)
            for theirs in entry.validation_intervals
            for ours in mine.validation_intervals
        ):
            overlapping += 1
            trials += entry.trial_count
        if entry.strategy_id == mine.strategy_id:
            closing = finished_line_of(prior, entry.experiment_id, entry.execution)
            same.append(
                PriorExecution(
                    experiment_name=entry.experiment_name,
                    experiment_version=entry.experiment_version,
                    execution=entry.execution,
                    research_policy_ref=entry.basis.standard.research_policy_ref,
                    purpose=entry.purpose,
                    search_plan_digest=entry.search_plan_digest,
                    verdict=None if closing is None else closing.entry.verdict,
                    kind=ledger_kind(entry),
                    screening_result=screening_result_of(closing),
                    stage_result=stage_result_of(closing),
                )
            )
    return LedgerCounts(
        overlapping_executions=overlapping,
        overlapping_trials=trials,
        same_strategy=tuple(same),
    )


def binding_mismatch(lines: Sequence[TrialLedgerLine], binding: TrialLedgerBinding) -> str | None:
    """束縛の記録の開始の行が台帳にあり、その `digest` が `started_line_digest` と一致するか。

    一致すれば `None`、しなければ理由（D09 §10.12.2 の L11・§10.12.3 の3 の (a)）。
    """
    if not isinstance(binding, TrialLedgerBinding):
        raise KernelValueError("binding_mismatch requires a TrialLedgerBinding")
    line = started_line_of(lines, binding.experiment_id, binding.execution)
    if line is None:
        return f"the ledger has no STARTED line of ({binding.experiment_id}, {binding.execution})"
    if line.digest != binding.started_line_digest:
        return (
            f"the STARTED line of ({binding.experiment_id}, {binding.execution}) has the digest"
            f" {line.digest.hex}, not {binding.started_line_digest.hex}"
        )
    return None


def unmatched_binding(
    lines: Sequence[TrialLedgerLine],
    bindings: Sequence[tuple[str, TrialLedgerBinding | str]],
    running: str | None,
) -> tuple[str, str] | None:
    """成果物からの逆照合 L11 と数え直し待ちの判定（D09 §10.12.2。Q38・Q39 決定）。

    `bindings` は各実験の版の「束縛の記録がある最も新しい世代」の束縛の記録を
    `(パス, 中身か読めない理由)` で並べたもの（`ExperimentStore.read_ledger_bindings`）。パスは
    実験の版のディレクトリのパスから始まる。`running` は実行中の実験の版のディレクトリの
    パス（`experiment run` の採番の読込のとき。`experiment ledger` では `None`）。

    台帳と合わない記録（読めない記録を含む）がある版を**数え直し待ち**と呼ぶ。数え直し待ちが
    無ければ `None`。実行中の版自身が数え直し待ちなら、ほかの版が数え直し待ちでも `None`
    （その版の再実行だけを通す）。それ以外は、パスの辞書順で最初の数え直し待ちを
    `(パス, 理由)` で返す。
    """
    pending: list[tuple[str, str]] = []
    for path, record in sorted(bindings, key=lambda item: item[0]):
        if isinstance(record, TrialLedgerBinding):
            reason = binding_mismatch(lines, record)
        elif isinstance(record, str):
            reason = f"the binding record cannot be read: {record}"
        else:
            raise KernelValueError("unmatched_binding requires TrialLedgerBinding or a reason")
        if reason is not None:
            pending.append((path, reason))
    if not pending:
        return None
    if running is not None:
        prefix = running.rstrip("/") + "/"
        if any(path.startswith(prefix) for path, _ in pending):
            return None
    return pending[0]


def lineage_of(
    lines: Sequence[TrialLedgerLine],
    derived_from: LineageSource | None,
    change_kinds: tuple[ChangeKind, ...],
    note_digest: ContentDigest | None,
) -> Lineage | str:
    """開始の行に書く系譜を台帳から組み立てる（D13 §7.1・§7.3。実装 PR の仮置き 56）。

    `viewed_before` は、元の実行の開始の行の検証区間と、その行の系譜の `viewed_before` の和
    （元の実行の側を先に、重複を除く）。元の実行の開始の行が台帳に無ければ理由の文字列を返す
    （台帳にある実行だけを指せる。読込で確かめた後に台帳が変わった場合）。事前スクリーニングの行は
    元の実行にできないので、同じく理由の文字列を返す（人間の決定 2026-12-25。D46 の決定 D46-T1）。
    段の比較の行も、実験ではないので同じ（D45 §20.6）。
    """
    if derived_from is None:
        return Lineage(
            derived_from=None, change_kinds=change_kinds, viewed_before=(), note_digest=note_digest
        )
    origin = started_line_of(lines, derived_from.experiment_id, derived_from.execution)
    if origin is None:
        return (
            f"the trial ledger has no STARTED line of ({derived_from.experiment_id},"
            f" {derived_from.execution}) that lineage.derived_from names (D13 §7.1)"
        )
    if ledger_kind(origin.entry) is LedgerRowKind.SCREENING:
        return (
            f"lineage.derived_from names ({derived_from.experiment_id}, {derived_from.execution}),"
            " which is a screening, not an experiment (D13 §7.1, D46 §6.3)"
        )
    if ledger_kind(origin.entry) is LedgerRowKind.STAGE:
        return (
            f"lineage.derived_from names ({derived_from.experiment_id}, {derived_from.execution}),"
            " which is a stage of a card, not an experiment (D13 §7.1, D45 §20.6)"
        )
    viewed = list(origin.entry.validation_intervals)
    if origin.entry.lineage is not None:
        viewed.extend(origin.entry.lineage.viewed_before)
    return Lineage(
        derived_from=derived_from,
        change_kinds=change_kinds,
        viewed_before=tuple(dict.fromkeys(viewed)),
        note_digest=note_digest,
    )
