"""段の比べの段を、軽い形で実行するための計画と結果の型（D45 §4.5・§20）。

段は、カードの戦略から入る条件だけを減らした戦略。軽い形は、カードの最初の版が fold ごとに選んだ
試行の設定をそのまま使い、選び直しをせずに、検証区間の run と経路の run だけを実行する
（決定 D45-5）。ここは純粋関数と記録の型だけを持つ。計算は `application.stage_execution`、結線は
`app.stage_run`（D45 §20.6）。

- **実行する組**は、最初の版が実行した組だけ（決定 B2-2）。
- **経路の区切り**は、カードが選んだ試行の番号で決める（決定 B2-4）。段が軸を外して 2 つの試行が
  同じ設定になっても、カードが区切った所で区切る。
- **選んだ試行が無い fold** は、カードと同じに休む（決定 B2-19）。全部の組の全部の fold で選んだ
  試行が無い版は「出せない」。
- **選んだ試行の番号**は結末の記録から読み、選定の記録と同じかを確かめる（仮決定 e）。

結果は判定・選定・審査の入口のどれにも使わない（決定 D45-8）。判定の関数はこのモジュールの型を
受け取らない（テスト `test_stage_run_not_judged.py`）。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, fields
from decimal import Decimal
from enum import Enum
from typing import Final

from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId
from odyssey_fx.common.refs import CodeDigest, ContentDigest, EnvDigest, LockDigest
from odyssey_fx.common.time import Interval
from odyssey_fx.evaluation.domain.baseline_comparison import ProfileValue
from odyssey_fx.evaluation.domain.experiment import ExperimentOutcome, ExperimentStatus
from odyssey_fx.evaluation.domain.metrics import MetricRecord
from odyssey_fx.evaluation.domain.path import (
    PathEnd,
    PathSegmentEnd,
    PathSummary,
    PlannedSegment,
    plan_segments,
)
from odyssey_fx.evaluation.domain.search import (
    FoldSelection,
    ParameterAssignment,
    TrialPhase,
    TrialPlan,
    TrialRunRecord,
)
from odyssey_fx.evaluation.domain.splits import Fold
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.evaluation.domain.trade_diagnostics import TradeDiagnosticsReport
from odyssey_fx.evaluation.domain.variant import VARIANTS, Variant
from odyssey_fx.marketdata.domain.access import SEALED_RESEARCH_UNTIL

__all__ = [
    "CARD_RERUN",
    "MAX_STAGES",
    "OpenOpportunities",
    "ProgramDigests",
    "StageFoldResult",
    "StagePlan",
    "StageRefusal",
    "StageRefusalReason",
    "StageRow",
    "StageRunResult",
    "StageVariantPlan",
    "StageVariantResult",
    "plan_stage",
    "stage_assignment",
]

#: 1 枚のカードの段の数の上限（決定 D45-3）。
MAX_STAGES: Final = 3


@dataclass(frozen=True, slots=True)
class StageRow:
    """比べの表の行: 段（番号は 0 から）か、実行し直したカードの行（番号は `None`。決定 B2-1）。

    カードの行を実行し直すのは、固定済みの押し目の戦略だけ。最初の版の記録とは別の名前で置く
    （仮決定 m）。
    """

    number: int | None

    def __post_init__(self) -> None:
        if self.number is not None and (
            isinstance(self.number, bool)
            or not isinstance(self.number, int)
            or not 0 <= self.number < MAX_STAGES
        ):
            raise KernelValueError(f"段の番号は 0 から {MAX_STAGES - 1}（D45-3）: {self.number!r}")

    @property
    def name(self) -> str:
        """結果の保存先の名前。"""
        return "card_rerun" if self.number is None else f"stage{self.number}"


#: 実行し直したカードの行。
CARD_RERUN: Final = StageRow(None)


class StageRefusalReason(Enum):
    """最初の版の記録から分かる、段を実行しない理由。どれも表では「出せない（理由）」。"""

    #: 事前検査で止まって組の結果が無い、または経路が途中で止まった組がある。
    CARD_PATH_NOT_FINISHED = "CARD_PATH_NOT_FINISHED"
    #: 全部の組の経路は終わったが、事後検査が不合格だった（D45 §20.5 の 24）。
    CARD_POST_RUN_CHECK_FAILED = "CARD_POST_RUN_CHECK_FAILED"
    #: 結末の記録と選定の記録が違うか、選定の記録が足りない（仮決定 e）。
    SELECTION_RECORDS_DIFFER = "SELECTION_RECORDS_DIFFER"
    #: 実行した全部の組の全部の fold で、選んだ試行が無い（決定 B2-19）。
    NOTHING_SELECTED = "NOTHING_SELECTED"
    #: プログラム・依存・環境のどれかが、比べる相手と違う（仮決定 c。相手は、最初の版か、実行し
    #: 直したカードの行）。
    PROGRAM_DIFFERS = "PROGRAM_DIFFERS"
    #: 今のプログラムで組み立て直したカードの設定が、最初の版の記録票と違う（決定 B2-1 の前提）。
    CARD_NOT_REBUILT = "CARD_NOT_REBUILT"
    #: カードの行を実行し直して比べるカードなのに、その結果がまだ無い（D45 §20.6）。
    CARD_RERUN_MISSING = "CARD_RERUN_MISSING"
    #: 実行し直したカードの行の計算が失敗していて、比べる相手が無い（D45 §20.6）。
    CARD_RERUN_FAILED = "CARD_RERUN_FAILED"
    #: 実行し直したカードの行の結果のファイルに合う終わりの行が、試行台帳に無い（D45 §20.6）。
    CARD_RERUN_NOT_RECORDED = "CARD_RERUN_NOT_RECORDED"


@dataclass(frozen=True, slots=True)
class StageRefusal:
    """段を実行しないこと（`detail` は人に見せる文。成績の値は入れない）。"""

    reason: StageRefusalReason
    detail: str


@dataclass(frozen=True, slots=True)
class ProgramDigests:
    """run を作ったプログラム・依存・環境の要約値（再現が比べる 3 つと同じ。仮決定 c）。"""

    code: CodeDigest
    lock: LockDigest
    env: EnvDigest

    def __post_init__(self) -> None:
        for label, expected in (("code", CodeDigest), ("lock", LockDigest), ("env", EnvDigest)):
            if not isinstance(getattr(self, label), expected):
                raise KernelValueError(f"ProgramDigests.{label} must be a {expected.__name__}")

    @classmethod
    def of_outcome(cls, outcome: ExperimentOutcome) -> ProgramDigests:
        """結末の記録を書いた実行のもの。"""
        return cls(outcome.code_digest, outcome.lock_digest, outcome.env_digest)

    def differences(self, other: ProgramDigests) -> tuple[str, ...]:
        """違う物の名前（空なら 3 つとも同じ）。"""
        return tuple(
            item.name
            for item in fields(self)
            if getattr(self, item.name) != getattr(other, item.name)
        )


# --- 計画 --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StageVariantPlan:
    """組 1 つの計画（検証区間の run と、経路の区間）。

    `selected[k]` は、カードが fold k で選んだ試行の番号（選べなかった fold は `None`）。
    `validations` は実行する検証区間 `(fold の番号, 試行の番号, 区間)`、`segments` は経路の区間、
    `assignments` は使う試行の番号ごとの、段に入れる設定の値。
    """

    variant: Variant
    selected: tuple[int | None, ...]
    validations: tuple[tuple[int, int, Interval], ...]
    segments: tuple[PlannedSegment, ...]
    assignments: tuple[tuple[int, ParameterAssignment], ...]

    @property
    def rested_folds(self) -> tuple[int, ...]:
        """カードが何も選べず、段も休む fold の番号（表に数を注記する）。"""
        return tuple(index for index, trial in enumerate(self.selected) if trial is None)


@dataclass(frozen=True, slots=True)
class StagePlan:
    """段 1 つの計画（最初の版が実行した組だけを、組の順に持つ）。"""

    variants: tuple[StageVariantPlan, ...]


def stage_assignment(
    assignment: ParameterAssignment, dropped_axes: Collection[tuple[str, str]]
) -> ParameterAssignment:
    """カードの試行の設定から、段で外した部品の軸だけを除く（残りの値は変えない。決定 B1-8）。

    試行に無い軸を外そうとしたら、事前登録の記録と実験がかみ合っていないので構造エラー。
    """
    dropped = set(dropped_axes)
    if missing := dropped - {(instance, name) for instance, name, _ in assignment.values}:
        raise KernelValueError(f"外した軸がカードの試行に無い: {sorted(missing)}")
    return ParameterAssignment(
        tuple(item for item in assignment.values if (item[0], item[1]) not in dropped)
    )


def _variant_plan(
    variant: Variant,
    selections: Sequence[FoldSelection],
    folds: Sequence[Fold],
    trials: Mapping[int, TrialPlan],
    dropped_axes: Collection[tuple[str, str]],
) -> StageVariantPlan:
    selected = tuple(item.selected_trial_index for item in selections)
    used = sorted({trial for trial in selected if trial is not None})
    if unknown := [trial for trial in used if trial not in trials]:
        raise KernelValueError(f"選んだ試行が記録票の試行に無い: {unknown}")
    segments = plan_segments(folds, selected)
    # 市場データを読む口も止めるが、計画の時点でも研究履歴の外を求めない（ADR-0037、D45 §10）。
    if any(item.interval.end > SEALED_RESEARCH_UNTIL for item in segments):
        raise KernelValueError(f"段の区間は {SEALED_RESEARCH_UNTIL} より後を含めない")
    return StageVariantPlan(
        variant=variant,
        selected=selected,
        validations=tuple(
            (fold.fold_index, trial, fold.validation)
            for fold, trial in zip(folds, selected, strict=True)
            if trial is not None
        ),
        segments=segments,
        assignments=tuple(
            (trial, stage_assignment(trials[trial].assignment, dropped_axes)) for trial in used
        ),
    )


def plan_stage(
    outcome: ExperimentOutcome,
    recorded: Mapping[Variant, Mapping[int, FoldSelection]],
    folds: Sequence[Fold],
    trials: Sequence[TrialPlan],
    dropped_axes: Collection[tuple[str, str]],
) -> StagePlan | StageRefusal:
    """最初の版の記録から、段 1 つの計画を作る（実行できなければ理由を返す）。

    `outcome` は最初の版の結末の記録、`recorded` は組ごとの選定の記録（fold の番号 → 記録）、
    `folds`・`trials` は記録票の値、`dropped_axes` は段が外した軸（事前登録の記録の値）。
    実行し直すカードの行は、外す軸が無い計画になる。
    """
    ended = (ExperimentStatus.COMPLETED, ExperimentStatus.FAILED_POST_RUN_CHECK)
    if outcome.status not in ended or outcome.search is None:
        return StageRefusal(StageRefusalReason.CARD_PATH_NOT_FINISHED, "最初の版が完了していない")
    ran = outcome.search.variants.items()
    for variant, item in ran:
        if item.path.end is PathEnd.INCOMPLETE:
            return StageRefusal(
                StageRefusalReason.CARD_PATH_NOT_FINISHED,
                f"最初の版の経路が途中で止まった（組 {variant.value}）",
            )
    if outcome.status is ExperimentStatus.FAILED_POST_RUN_CHECK:
        return StageRefusal(
            StageRefusalReason.CARD_POST_RUN_CHECK_FAILED,
            "最初の版の経路は終わったが、事後検査が不合格だった",
        )
    for variant, item in ran:
        found = recorded.get(variant, {})
        if dict(found) != {selection.fold_index: selection for selection in item.selections}:
            return StageRefusal(
                StageRefusalReason.SELECTION_RECORDS_DIFFER,
                f"結末の記録と選定の記録が違うか、選定の記録が足りない（組 {variant.value}）",
            )
    by_index = {trial.trial_index: trial for trial in trials}
    plans = tuple(
        _variant_plan(variant, item.selections, folds, by_index, dropped_axes)
        for variant, item in ran
    )
    if not any(plan.validations for plan in plans):
        return StageRefusal(
            StageRefusalReason.NOTHING_SELECTED, "最初の版が、どの期間でも設定を選べなかった"
        )
    return StagePlan(plans)


# --- 結果 --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OpenOpportunities:
    """run の終わりまで注文にならずに残った取引機会の数（決定 B2-23、D45 §20.6）。

    - `without_stop`: ストップロスの部品が、入力の値が無いために計算できなかった取引機会。
    - `other`: それ以外（計算の終わりの直前の合図で、確認を待つ間に終わった物など。正しい動き）。
    """

    without_stop: int
    other: int

    def __post_init__(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise KernelValueError(f"OpenOpportunities.{item.name} must be an int >= 0")


def _require_open(run_status: RunStatus, found: OpenOpportunities | None, label: str) -> None:
    """残った取引機会の数は、終わりまで計算した run だけが、必ず持つ。"""
    if found is not None and not isinstance(found, OpenOpportunities):
        raise KernelValueError(f"{label}: 残った取引機会の数の型が違う")
    if (run_status is RunStatus.COMPLETED) != (found is not None):
        raise KernelValueError(f"{label}: 残った取引機会の数は、完了した run だけが持つ")


@dataclass(frozen=True, slots=True)
class StageFoldResult:
    """検証区間 1 つの結果（休んだ fold は `trial_index`・`run` が `None` で、指標が空）。

    `trial_index` はカードの試行の番号。指標は評価の `METRICS` 表の行をそのまま持つ（run の詳細は
    後で片づけられるため）。
    """

    fold_index: int
    trial_index: int | None
    run: TrialRunRecord | None
    metrics: tuple[MetricRecord, ...]
    open_opportunities: OpenOpportunities | None

    def __post_init__(self) -> None:
        if (self.trial_index is None) != (self.run is None):
            raise KernelValueError("StageFoldResult: 試行の番号と run はそろって持つか None")
        if not isinstance(self.metrics, tuple) or not all(
            isinstance(item, MetricRecord) for item in self.metrics
        ):
            raise KernelValueError("StageFoldResult.metrics must be a tuple of MetricRecord")
        completed = (
            self.run is not None and self.run.evaluation_status is EvaluationStatus.COMPLETED
        )
        if completed != bool(self.metrics):
            raise KernelValueError("StageFoldResult: 指標は、評価が完了した run だけが持つ")
        if self.run is not None and (
            self.run.unit.phase is not TrialPhase.VALIDATION
            or self.run.unit.fold_index != self.fold_index
            or self.run.unit.trial_index != self.trial_index
        ):
            raise KernelValueError("StageFoldResult: run の単位が、fold・試行・検証区間と違う")
        if self.run is not None:
            _require_open(self.run.run_status, self.open_opportunities, "StageFoldResult")
        elif self.open_opportunities is not None:
            raise KernelValueError(
                "StageFoldResult: 残った取引機会の数は、run のある期間だけが持つ"
            )


@dataclass(frozen=True, slots=True)
class StageVariantResult:
    """組 1 つの結果（検証区間・経路の区間の終端の記録・経路の要約・取引の診断）。

    `segment_open_opportunities` は `segments` と同じ並び。`path_downside_ratio` は経路の年率化下側
    偏差比率（値が無ければ理由の符号）。書式の番号 1 の結果のファイルには無く、`None` になる
    （D45 §21）。
    """

    variant: Variant
    folds: tuple[StageFoldResult, ...]
    segments: tuple[PathSegmentEnd, ...]
    segment_open_opportunities: tuple[OpenOpportunities | None, ...]
    path: PathSummary
    trade_diagnostics: TradeDiagnosticsReport
    path_downside_ratio: ProfileValue | None = None

    def __post_init__(self) -> None:
        ratio = self.path_downside_ratio
        if isinstance(ratio, Decimal) and not ratio.is_finite():
            raise KernelValueError("StageVariantResult.path_downside_ratio must be finite")
        if not self.folds or [item.fold_index for item in self.folds] != list(
            range(len(self.folds))
        ):
            raise KernelValueError("StageVariantResult.folds は fold 0 からの連番")
        if any(item.run and item.run.unit.variant is not self.variant for item in self.folds):
            raise KernelValueError("StageVariantResult: 別の組の run が混ざっている")
        covered = [
            (fold, row.trial_index) for row in self.path.segments for fold in row.fold_indices
        ]
        chosen = [(item.fold_index, item.trial_index) for item in self.folds]
        if covered != chosen[: len(covered)] or (
            self.path.end is PathEnd.COMPLETED and len(covered) != len(chosen)
        ):
            raise KernelValueError("StageVariantResult: 経路の区間と fold の試行の番号が違う")
        ran = [
            (self.variant, row.segment_index, row.run_id)
            for row in self.path.segments
            if row.trial_index is not None
        ]
        if ran != [
            (item.key.variant, item.key.segment_index, item.run_id) for item in self.segments
        ]:
            raise KernelValueError("StageVariantResult: 経路の要約と区間の終端の記録が違う")
        if len(self.segment_open_opportunities) != len(self.segments):
            raise KernelValueError("StageVariantResult: 残った取引機会の数の並びが区間と違う")
        for end, found in zip(self.segments, self.segment_open_opportunities, strict=True):
            _require_open(end.run_status, found, "StageVariantResult")
        if (
            not isinstance(self.trade_diagnostics, TradeDiagnosticsReport)
            or self.trade_diagnostics.variant is not self.variant
        ):
            raise KernelValueError("StageVariantResult: 取引の診断が、この組の物でない")

    @property
    def failure(self) -> str | None:
        """計算が最後まで正しく終わっていなければ、その理由（比べに使えない。値は入れない）。"""
        for fold in self.folds:
            run = fold.run
            if run is not None and (
                run.evaluation_status is not EvaluationStatus.COMPLETED
                or not run.post_run_checks_passed
            ):
                return f"期間 {fold.fold_index} の検証の計算が失敗した（組 {self.variant.value}）"
        if self.path.end is PathEnd.INCOMPLETE or any(
            not end.post_run_checks_passed for end in self.segments
        ):
            return f"経路の計算が途中で止まった（組 {self.variant.value}）"
        return None


@dataclass(frozen=True, slots=True)
class StageRunResult:
    """段 1 つの結果（結果のファイルの中身。D45 §20.2）。

    - `experiment_id`: カードの最初の版の実験。
    - `card_outcome`: 使った最初の版の結末の記録のファイルの SHA-256。最初の版が実行し直されて
      値が変われば、この結果は使わない（仮決定 k）。
    - `strategy_digest`: 段の戦略の要約値（事前登録の記録と比べた値。決定 B1-3・B1-16）。
    - `program`: この結果を作ったプログラム・依存・環境（後から実行し直すため。仮決定 b）。
    """

    experiment_id: ExperimentId
    card_outcome: ContentDigest
    row: StageRow
    strategy_digest: ContentDigest
    program: ProgramDigests
    variants: tuple[StageVariantResult, ...]

    def __post_init__(self) -> None:
        for label, expected in (
            ("experiment_id", ExperimentId),
            ("card_outcome", ContentDigest),
            ("row", StageRow),
            ("strategy_digest", ContentDigest),
            ("program", ProgramDigests),
        ):
            if not isinstance(getattr(self, label), expected):
                raise KernelValueError(f"StageRunResult.{label} must be a {expected.__name__}")
        listed = tuple(item.variant for item in self.variants)
        if listed not in (VARIANTS, (Variant.STANDARD,)):
            raise KernelValueError("StageRunResult.variants は、標準の組だけか、標準と候補の順")
        if len({item.path_downside_ratio is None for item in self.variants}) != 1:
            raise KernelValueError("StageRunResult: 年率化下側偏差比率は、全部の組が持つか持たない")
        records = [fold.run for item in self.variants for fold in item.folds if fold.run]
        ends = [end for item in self.variants for end in item.segments]
        owners = {*(item.experiment_id for item in records), *(item.experiment_id for item in ends)}
        if owners - {self.experiment_id}:
            raise KernelValueError("StageRunResult: 別の実験の run が混ざっている")

    @property
    def failure(self) -> str | None:
        """比べに使えない結果なら、その理由（表では「出せない（理由）」）。"""
        return next((item.failure for item in self.variants if item.failure is not None), None)
