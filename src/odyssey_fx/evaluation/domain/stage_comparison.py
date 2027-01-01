"""段の比較の表の型と計算（D45 §4.6・§21、実装 B-3。判定に使わない）。

段（カードの戦略から入る条件だけを減らした戦略）とカードを、同じ期間・同じ設定で実行した結果を、組
（標準・候補）ごとに 1 つの表に並べる。行は段 0 → … → カード。

- **差**は「その行 − 1 つ前の段」。前の段が「作れない」「出せない」なら差を出さない（1 つ飛ばして
  比べると、条件 2 つ分の差が混ざる）。
- **件数の守り**: 経路の取引が 30 件未満の行は、件数だけを出し、率と比率の値と、その行が関わる差を
  出さない。取引の診断の列は、診断の成果物が持つ同じ守りの値をそのまま使う。
- **値が無い理由**は、文字の符号（`CellMissing`・`ValueMissing`・`MetricUnavailableReason` の値）で
  持つ。0 や平均で埋めない。

表は、材料（`StageTableInputs`・段の結果・最初の版の記録）だけから決まる。だから、レポートは同じ
材料から作り直して、保存した表と同じかを確かめられる。

**判定に使わない**（決定 D45-8）: 判定・選定の関数は、このモジュールの型を受け取らない（テスト
`test_stage_run_not_judged.py`）。実時計・乱数・ファイルを読まない純粋関数だけを持つ。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
from enum import Enum
from types import MappingProxyType
from typing import Final

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId
from odyssey_fx.common.money import kernel_context
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.evaluation.domain.baseline_comparison import ProfileValue, ValueMissing
from odyssey_fx.evaluation.domain.metrics import (
    MetricId,
    MetricUnavailableReason,
    RatioValue,
    Unavailable,
)
from odyssey_fx.evaluation.domain.path import PathEnd, PathSummary
from odyssey_fx.evaluation.domain.stage_run import (
    MAX_STAGES,
    OpenOpportunities,
    StageRefusalReason,
    StageVariantResult,
)
from odyssey_fx.evaluation.domain.trade_diagnostics import (
    MIN_SEGMENT_TRADES,
    CostRowKind,
    TradeDiagnosticsReport,
    TradeDiagnosticsStatus,
)
from odyssey_fx.evaluation.domain.trade_excursions import ExcursionGroup, ExcursionStatus
from odyssey_fx.evaluation.domain.variant import Variant

__all__ = [
    "CARD_ROW_KEY",
    "DECLARABLE_REASONS",
    "NOT_BUILDABLE_WORDS",
    "PATH_COLUMNS",
    "REGISTERED_DIFFERS",
    "STAGE_TABLE_SCHEMA_VERSION",
    "CardMeasured",
    "CellMissing",
    "DiagnosticColumn",
    "ListedStage",
    "RowFigures",
    "RowFound",
    "StageCaution",
    "StageListing",
    "StageRowState",
    "StageTable",
    "StageTableInputs",
    "StageTableRow",
    "UnavailableReason",
    "build_stage_table",
    "card_figures",
    "same_result",
    "stage_figures",
    "sum_open",
]

#: 表の成果物の書式の番号。
STAGE_TABLE_SCHEMA_VERSION: Final = 1
#: 「出せない」と書く行の指し方のうち、カードの行（段は番号）。
CARD_ROW_KEY: Final = "card"
#: 経路の値の列（この順）。
PATH_COLUMNS: Final[tuple[MetricId, ...]] = (
    MetricId.NET_RETURN_RATE,
    MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK,
    MetricId.ANNUALIZED_DOWNSIDE_RATIO,
)
#: 取引の診断の「入場から 1 時間後の平均」の時点（分）。
_ONE_HOUR: Final = 60


class CellMissing(Enum):
    """表のセルに値が無い理由のうち、この表だけのもの。"""

    #: 経路の取引か、診断の区分の取引が 30 件未満。
    FEW_TRADES = "FEW_TRADES"
    #: 最初の行なので、比べる前の段が無い。
    FIRST_ROW = "FIRST_ROW"
    #: 1 つ前の段が「作れない」か「出せない」。
    PREVIOUS_MISSING = "PREVIOUS_MISSING"
    #: 取引の診断か、最大含み益などの表が「出せない」。
    DIAGNOSTICS_UNAVAILABLE = "DIAGNOSTICS_UNAVAILABLE"
    #: 計算の詳細はあるが、読めない。
    UNREADABLE = "UNREADABLE"


_MISSING_CODES: Final = frozenset(
    item.value for kind in (CellMissing, ValueMissing, MetricUnavailableReason) for item in kind
)

#: 事前登録の記録と、作り直した段が違う（決定 B1-3。仮決定 f）。
REGISTERED_DIFFERS: Final = "REGISTERED_DIFFERS"
#: 作れない理由の識別子 → 人に見せる言葉。段の検査の識別子と言葉は、仮説カードのツールの
#: `stages.STAGE_REASON_WORDS` と同じ（テストが同じことを確かめる。`src` はツールを読み込まない）。
NOT_BUILDABLE_WORDS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "STAGE_NOT_APPLICABLE": "書かれた操作をカードの戦略に当てられません",
        "STAGE_NOT_ENTRY_ONLY": "入口・注文・損切り・決済のどれかがカードと違います",
        "STAGE_ENTRY_WIDENED": "カードに無い売買の向きか、入る条件が増えています",
        "STAGE_CONDITION_REWIRED": "残した条件の部品が、カードと違う物を読んでいます",
        "STAGE_SAME_AS_OTHER": "カードか前の段とまったく同じです",
        "STAGE_COMPONENT_UNKNOWN": "部品が部品のカタログに無いか、部品の版が合いません",
        "STAGE_COMPONENT_UNCONNECTED": (
            "どこにもつながらない部品が残っています（要らない部品は外します）"
        ),
        "STAGE_HISTORY_TOO_LONG": "部品が見る過去の長さ（履歴窓）が長すぎるか、測れません",
        "STAGE_BUILD_REJECTED": "段の戦略が、読み込み・組み立て・複雑さの検査を通りません",
        REGISTERED_DIFFERS: "事前登録と違います",
    }
)


class UnavailableReason(Enum):
    """行が「出せない」理由のうち、段を実行しない理由（`StageRefusalReason`）でないもの。"""

    #: 計算は終わったが、期間か経路の計算が失敗していた（結果のファイルから分かる）。
    CALCULATION_FAILED = "CALCULATION_FAILED"
    #: 計算が途中で止まり、結果のファイルが無い。
    STOPPED_MIDWAY = "STOPPED_MIDWAY"
    #: 結果のファイルはあるが、合う終わりの行が試行台帳に無い。
    RESULT_NOT_RECORDED = "RESULT_NOT_RECORDED"
    #: 段の自動の起動を、人間が設定で止めている間に、起動する番が来た（D45 §22）。
    TURNED_OFF = "TURNED_OFF"
    #: 段の失敗が続いたので、段の起動を止めて人間に問うている間に、起動する番が来た（D45 §22）。
    LAUNCH_HALTED = "LAUNCH_HALTED"
    #: 最初の版のコミットのプログラムで実行できない（main の履歴に無い・未コミットの変更があった・
    #: 段のコマンドを含まない。D45 §22）。
    PROGRAM_UNAVAILABLE = "PROGRAM_UNAVAILABLE"
    #: ツールの失敗で、台帳の始めの行も結果のファイルも無い（D45 §22）。
    TOOL_FAILED = "TOOL_FAILED"


#: 表を作る者が「出せない」と書ける理由（`CALCULATION_FAILED` は、結果のファイルだけから決める）。
DECLARABLE_REASONS: Final = frozenset(
    {item.value for item in StageRefusalReason}
    | ({item.value for item in UnavailableReason} - {UnavailableReason.CALCULATION_FAILED.value})
)


class StageCaution(Enum):
    """機械が付けた、段の注意の印（決定 B1-9・B1-19）。"""

    #: 損切りか決済の元の値が古いことがある。
    STALE_SOURCES = "STALE_SOURCES"
    #: 注文の前の確認の条件が、カードと違う。
    CONFIRMATION_CHANGED = "CONFIRMATION_CHANGED"


# --- 材料 ----------------------------------------------------------------------------------


def _texts(value: object, label: str) -> None:
    if not isinstance(value, tuple) or not all(isinstance(item, str) and item for item in value):
        raise KernelValueError(f"{label} must be a tuple of non-empty str")


@dataclass(frozen=True, slots=True)
class ListedStage:
    """段の一覧の 1 つ（事前登録の記録と照らした物）。

    `added` は 1 つ前の行から足した条件と外した条件の文、`strategy_digest` は事前登録の要約値（作れ
    ない段は `None`）、`not_buildable` は作れない理由の識別子。
    """

    number: int
    name: str
    added: tuple[str, ...]
    strategy_digest: str | None
    not_buildable: str | None
    cautions: tuple[StageCaution, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.number, bool) or not isinstance(self.number, int):
            raise KernelValueError("ListedStage.number must be an int")
        if not isinstance(self.name, str) or not self.name.strip():
            raise KernelValueError("ListedStage.name must be a non-empty str")
        _texts(self.added, "ListedStage.added")
        if (self.strategy_digest is None) == (self.not_buildable is None):
            raise KernelValueError("ListedStage: 要約値か作れない理由の、どちらか一方だけを持つ")
        if self.strategy_digest is not None:
            ContentDigest.sha256(self.strategy_digest)
        if self.not_buildable is not None and self.not_buildable not in NOT_BUILDABLE_WORDS:
            raise KernelValueError(f"知らない作れない理由: {self.not_buildable!r}")


@dataclass(frozen=True, slots=True)
class StageListing:
    """カードの段の一覧（`rerun` は、カードの行も実行し直して比べるカードか。決定 B2-1）。"""

    card_id: str
    rerun: bool
    stages: tuple[ListedStage, ...]
    card_added: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.card_id, str) or not self.card_id:
            raise KernelValueError("StageListing.card_id must be a non-empty str")
        if not isinstance(self.rerun, bool):
            raise KernelValueError("StageListing.rerun must be a bool")
        if not 1 <= len(self.stages) <= MAX_STAGES or [item.number for item in self.stages] != list(
            range(len(self.stages))
        ):
            raise KernelValueError(f"StageListing.stages は段 0 からの 1〜{MAX_STAGES} 個")
        _texts(self.card_added, "StageListing.card_added")


@dataclass(frozen=True, slots=True)
class CardMeasured:
    """カードの行の値のうち、最初の版の計算の詳細（判断履歴）からだけ分かるもの。

    詳細が片づけられていれば、年率化下側偏差比率は「記録に無い」、取引機会の数は `None`。
    """

    downside_ratio: ProfileValue
    path_open: OpenOpportunities | None
    validation_open: OpenOpportunities | None

    def __post_init__(self) -> None:
        _require_cell(self.downside_ratio, "CardMeasured.downside_ratio")


@dataclass(frozen=True, slots=True)
class StageTableInputs:
    """表の材料のうち、段の結果と最初の版の記録からは決まらないもの（表の成果物に一緒に残す）。

    - `declared`: 結果の無い行（段の番号か `card`）と、「出せない」理由の識別子。
    - `measured`: 実行し直さないカードの行の値（実行し直すカードと、版の全体が「出せない」ときは
      `None`）。
    """

    listing: StageListing
    declared: tuple[tuple[str, str], ...]
    measured: CardMeasured | None

    def __post_init__(self) -> None:
        keys = [key for key, _ in self.declared]
        known = [str(item.number) for item in self.listing.stages if item.not_buildable is None]
        if self.listing.rerun:
            known.append(CARD_ROW_KEY)
        if len(set(keys)) != len(keys) or set(keys) - set(known):
            raise KernelValueError(
                "「出せない」と書けるのは、作れる段と、実行し直すカードの行だけ（1 行に 1 回）"
            )
        if wrong := sorted({reason for _, reason in self.declared} - DECLARABLE_REASONS):
            raise KernelValueError(f"知らない「出せない」理由: {wrong}")

    def reason_for(self, key: str) -> str | None:
        return dict(self.declared).get(key)


# --- 行 ------------------------------------------------------------------------------------


def _require_cell(value: object, label: str) -> None:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise KernelValueError(f"{label} must be finite")
    elif value not in _MISSING_CODES:
        raise KernelValueError(f"{label} must be a Decimal or a known missing-value code")


class DiagnosticColumn(Enum):
    """取引の診断から写す列（D44 の表の行。どれも R の倍数）。"""

    #: 費用の前の平均。
    BEFORE_COSTS = "BEFORE_COSTS"
    #: 費用の後の平均。
    AFTER_COSTS = "AFTER_COSTS"
    #: 勝ちの取引の最大含み益の中央値。
    WIN_FAVORABLE = "WIN_FAVORABLE"
    #: 負けの取引の最大含み損の中央値。
    LOSS_ADVERSE = "LOSS_ADVERSE"
    #: 入場から 1 時間後の値動きの平均。
    AFTER_ONE_HOUR = "AFTER_ONE_HOUR"


@dataclass(frozen=True, slots=True)
class RowFigures:
    """行の値（`path` は `PATH_COLUMNS` の順、`diagnostics` は `DiagnosticColumn` の順）。

    `path_open`・`validation_open` は、注文にならずに残った取引機会の数の合計（決定 B2-23。記録に
    無ければ `None`）。件数の少ない行でも持つ。
    """

    trade_count: int | None
    path: tuple[ProfileValue, ...]
    diagnostics: tuple[ProfileValue, ...]
    path_open: OpenOpportunities | None
    validation_open: OpenOpportunities | None

    def __post_init__(self) -> None:
        if len(self.path) != len(PATH_COLUMNS) or len(self.diagnostics) != len(DiagnosticColumn):
            raise KernelValueError("RowFigures: 列の数が違う")
        for value in (*self.path, *self.diagnostics):
            _require_cell(value, "RowFigures")
        few = self.trade_count is None or self.trade_count < MIN_SEGMENT_TRADES
        if few and any(isinstance(value, Decimal) for value in self.path):
            raise KernelValueError("RowFigures: 取引が少ない行は、経路の値を持たない")


class StageRowState(Enum):
    """行の状態（D45 §7.2 の「全段の決着」の 3 つ）。"""

    AVAILABLE = "AVAILABLE"
    NOT_BUILDABLE = "NOT_BUILDABLE"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True, slots=True)
class RowFound:
    """行 1 つについて見つかった物（結果のファイルを読む側が作る）。"""

    state: StageRowState
    reason: str | None = None
    detail: str | None = None
    result_sha256: str | None = None
    figures: RowFigures | None = None

    def __post_init__(self) -> None:
        available = self.state is StageRowState.AVAILABLE
        if available != (self.figures is not None) or available != (self.reason is None):
            raise KernelValueError("RowFound: 値か理由の、どちらか一方だけを持つ")


@dataclass(frozen=True, slots=True)
class StageTableRow:
    """表の 1 行（`number` は段の番号。カードの行は `None`）。`differences` は 1 つ前の段との差。"""

    number: int | None
    name: str
    added: tuple[str, ...]
    found: RowFound
    differences: tuple[ProfileValue, ...]


@dataclass(frozen=True, slots=True)
class StageTable:
    """組 1 つの段の比較の表。

    - `card_outcome`: 使った最初の版の結末の記録のファイルの SHA-256。
    - `refusal`: 最初の版そのものが比べに使えない理由（あれば行は無い）。
    - `rested_folds`: カードが設定を選べず、段も休んだ期間の数（決定 B2-19）。
    - `same_as_first`: 実行し直したカードの行が、最初の版と同じ結果か（実行し直さなければ `None`）。
    """

    experiment_id: ExperimentId
    card_outcome: ContentDigest
    variant: Variant
    inputs: StageTableInputs
    refusal: str | None
    rested_folds: int
    same_as_first: bool | None
    rows: tuple[StageTableRow, ...]

    @property
    def difference_count(self) -> int:
        """並べた差の数（値のある差だけ）。"""
        return sum(isinstance(value, Decimal) for row in self.rows for value in row.differences)


# --- 計算 ----------------------------------------------------------------------------------


def sum_open(counts: Sequence[OpenOpportunities | None]) -> OpenOpportunities | None:
    """残った取引機会の数の合計（1 つでも記録に無ければ `None`）。"""
    found = [item for item in counts if item is not None]
    if len(found) != len(counts):
        return None
    return OpenOpportunities(
        without_stop=sum(item.without_stop for item in found),
        other=sum(item.other for item in found),
    )


def _metric_cell(summary: PathSummary, metric: MetricId) -> ProfileValue:
    if summary.end is PathEnd.INCOMPLETE:
        return ValueMissing.PATH_INCOMPLETE.value
    value = summary.metric(metric)
    if isinstance(value, RatioValue):
        return value.ratio
    if isinstance(value, Unavailable):
        return value.reason.value
    return ValueMissing.NOT_RECORDED.value


def _guarded(count: int, value: Decimal | None) -> ProfileValue:
    if value is not None:
        return value
    return (
        CellMissing.FEW_TRADES.value
        if count < MIN_SEGMENT_TRADES
        else ValueMissing.NOT_RECORDED.value
    )


def _diagnostic_cells(
    report: TradeDiagnosticsReport | None,
) -> tuple[ProfileValue, ...]:
    """取引の診断の保存済みの値を写す（計算し直さない。件数の守りは診断の側で当たっている）。"""
    absent = ValueMissing.NOT_RECORDED.value
    if report is None:
        return (absent,) * len(DiagnosticColumn)
    unavailable = CellMissing.DIAGNOSTICS_UNAVAILABLE.value
    if report.status is TradeDiagnosticsStatus.UNAVAILABLE or report.costs is None:
        return (unavailable,) * len(DiagnosticColumn)
    costs = report.costs
    means = {row.kind: row.mean_r for row in costs.rows}
    before, after = (
        _guarded(costs.r_count, means.get(kind)) for kind in (CostRowKind.GROSS, CostRowKind.NET)
    )
    excursions = report.excursions
    if excursions is None:
        return (before, after, absent, absent, absent)
    if excursions.status is ExcursionStatus.UNAVAILABLE or excursions.tables is None:
        return (before, after, unavailable, unavailable, unavailable)
    segments = {item.group: item for item in excursions.tables.segments}
    win, loss = segments[ExcursionGroup.WIN], segments[ExcursionGroup.LOSS]
    (hour,) = (
        item
        for item in excursions.tables.post_entry
        if (item.horizon_minutes, item.group) == (_ONE_HOUR, ExcursionGroup.ALL)
    )
    return (
        before,
        after,
        _guarded(win.r_count, win.mfe_median_r),
        _guarded(loss.r_count, loss.mae_median_r),
        _guarded(hour.r_count, hour.mean_r),
    )


def _figures(
    summary: PathSummary,
    downside_ratio: ProfileValue,
    diagnostics: TradeDiagnosticsReport | None,
    path_open: OpenOpportunities | None,
    validation_open: OpenOpportunities | None,
) -> RowFigures:
    count = summary.trade_count
    path: tuple[ProfileValue, ...] = (
        _metric_cell(summary, MetricId.NET_RETURN_RATE),
        _metric_cell(summary, MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK),
        downside_ratio,
    )
    if count is None:
        path = (ValueMissing.NOT_RECORDED.value,) * len(path)
    elif count < MIN_SEGMENT_TRADES:
        path = (CellMissing.FEW_TRADES.value,) * len(path)
    return RowFigures(count, path, _diagnostic_cells(diagnostics), path_open, validation_open)


def stage_figures(result: StageVariantResult) -> RowFigures:
    """段（か、実行し直したカードの行）の結果の組 1 つから、行の値を作る。"""
    ratio = result.path_downside_ratio
    return _figures(
        result.path,
        ValueMissing.NOT_RECORDED.value if ratio is None else ratio,
        result.trade_diagnostics,
        sum_open(result.segment_open_opportunities),
        sum_open([fold.open_opportunities for fold in result.folds if fold.run is not None]),
    )


def card_figures(
    summary: PathSummary, diagnostics: TradeDiagnosticsReport | None, measured: CardMeasured
) -> RowFigures:
    """最初の版の記録から、カードの行の値を作る。"""
    return _figures(
        summary,
        measured.downside_ratio,
        diagnostics,
        measured.path_open,
        measured.validation_open,
    )


def same_result(first: PathSummary, again: PathSummary) -> bool:
    """実行し直したカードの経路が、最初の版と同じ結果か（決定 B2-1、仮決定 m）。

    run の識別子と結果のダイジェストは、プログラムが変われば必ず変わるので比べない。区間ごとの
    期間・試行の番号・始めと終わりの残高・取引件数と、経路の指標・終わり方を比べる。
    """

    def content(summary: PathSummary) -> tuple[object, ...]:
        return (
            summary.end,
            summary.trade_count,
            summary.final_balance,
            summary.metric(MetricId.NET_RETURN_RATE),
            summary.metric(MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK),
            tuple(
                (
                    row.fold_indices,
                    row.trial_index,
                    row.interval,
                    row.initial_balance,
                    row.end_balance,
                    row.trade_count,
                )
                for row in summary.segments
            ),
        )

    return content(first) == content(again)


def _difference(value: ProfileValue, previous: ProfileValue) -> ProfileValue:
    if isinstance(value, Decimal) and isinstance(previous, Decimal):
        with localcontext(kernel_context()):
            return value - previous
    few = CellMissing.FEW_TRADES.value
    if few in (value, previous):
        return few
    return value if isinstance(value, str) else previous


def _differences(found: RowFound, previous: RowFound | None) -> tuple[ProfileValue, ...]:
    if found.figures is None:
        return ()
    if previous is None:
        return (CellMissing.FIRST_ROW.value,) * len(PATH_COLUMNS)
    if previous.figures is None:
        return (CellMissing.PREVIOUS_MISSING.value,) * len(PATH_COLUMNS)
    return tuple(
        _difference(value, before)
        for value, before in zip(found.figures.path, previous.figures.path, strict=True)
    )


def build_stage_table(
    *,
    experiment_id: ExperimentId,
    card_outcome: ContentDigest,
    variant: Variant,
    inputs: StageTableInputs,
    rested_folds: int,
    found: Sequence[RowFound],
    same_as_first: bool | None,
    refusal: str | None = None,
) -> StageTable:
    """行ごとに見つかった物（段の番号の順、最後がカード）から表を作る。

    `refusal` があれば、最初の版そのものが比べに使えないので、行を作らない。
    """
    listing = inputs.listing
    labels = [(item.number, item.name, item.added) for item in listing.stages]
    rows: list[StageTableRow] = []
    if refusal is None:
        previous: RowFound | None = None
        for (number, name, added), item in zip(
            [*labels, (None, "カード", listing.card_added)], found, strict=True
        ):
            rows.append(StageTableRow(number, name, added, item, _differences(item, previous)))
            previous = item
    elif found or inputs.declared:
        raise KernelValueError("最初の版が比べに使えない表は、行も「出せない」理由も持たない")
    return StageTable(
        experiment_id=experiment_id,
        card_outcome=card_outcome,
        variant=variant,
        inputs=inputs,
        refusal=refusal,
        rested_folds=rested_folds,
        same_as_first=same_as_first,
        rows=tuple(rows),
    )
