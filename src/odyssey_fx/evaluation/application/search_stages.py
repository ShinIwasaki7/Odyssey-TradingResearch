"""探索の実験の、1 つの組の計算の段（D68 第3.1節・第3.2節）。

段は、選定区間 → 選定 → 検証と経路 の 3 つ。実行（`search_execution`。記録を書く）も再現
（`reproduction`。記録と照らす）も、ここの進め方で実行される。段の中身は `StageWork` の実装が持つ。

進め方は 2 つで、結果は同じになる。

- `StagesInOrder`: 1 つのプロセスで、期間ごとに選定区間 → 選定 → 検証、最後に経路（D09 §5.4）。
- `StagesInTwo`: 段ごとに、2 つの子へ分ける。全部の期間の選定がそろってから、検証と経路へ進む。

ある検証区間が別の期間の選定区間とちょうど同じ版は、同じ計算が 2 つの段に出る。`StagesInTwo` では
先に実行される側が入れ替わり、「使い回した」の印が変わるので、使ってはいけない
（`training_is_revalidated` で先に見分ける。D68 第3.2節の 4）。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.evaluation.application.prepared_search import PreparedSearch, PreparedTrial
from odyssey_fx.evaluation.domain.search import (
    FoldSelection,
    TrainUnitEvaluation,
    TrialPhase,
    TrialStatus,
    TrialUnitKey,
    select_trial,
)
from odyssey_fx.evaluation.domain.splits import Fold, SplitSpec
from odyssey_fx.evaluation.domain.variant import Variant

__all__ = [
    "Boundary",
    "PartRunner",
    "PathPart",
    "StagePart",
    "StageStopped",
    "StageUnit",
    "StageWork",
    "StagedFold",
    "StagedVariant",
    "StagesInOrder",
    "StagesInTwo",
    "TrainingPart",
    "ValidationPart",
    "VariantStages",
    "run_part",
    "training_is_revalidated",
    "training_parts",
]

#: 単位の境目の検査（D26 §3.4 の子の表の K2）。止めるときは `StageStopped` を送出する。
type Boundary = Callable[[], None]


class StageStopped(Exception):
    """単位の境目で、残りの単位・区間を始めずに止めたこと（1 つのプロセスで進めるときは出ない）。"""


def _no_boundary() -> None:
    """1 つのプロセスで進めるときの境目の検査（何もしない）。"""


# --- 段の中身の口 ------------------------------------------------------------------------------


class StageUnit(Protocol):
    """単位 1 つの結果。選定に要る値を出せること。"""

    @property
    def training(self) -> TrainUnitEvaluation:
        """選定の関数の入力。"""
        ...


class StageWork[UnitT: StageUnit, ValidationT, PathT](Protocol):
    """段の中で行う仕事（実行か再現）。"""

    def run_unit(self, trial: PreparedTrial, unit: TrialUnitKey) -> UnitT:
        """独立口座の単位 1 つ。"""
        ...

    def record_selection(self, variant: Variant, selection: FoldSelection) -> None:
        """期間 1 つの選定を残す（検証区間の単位より前に呼ぶ。D09 §7.5）。"""
        ...

    def finish_validation(
        self, variant: Variant, selections: Sequence[FoldSelection], validated: Sequence[UnitT]
    ) -> ValidationT:
        """全部の期間の検証の後の仕事（検証の結果だけを読む）。"""
        ...

    def run_path(
        self, variant: Variant, selections: Sequence[FoldSelection], boundary: Boundary
    ) -> PathT:
        """連続口座の検証経路（選定だけを読み、検証の結果は読まない）。"""
        ...


# --- 結果 --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StagedFold[UnitT]:
    """期間 1 つの結果。"""

    fold: Fold
    #: 実行した選定区間の単位（試行の順。コンパイルが拒否した試行は無い）。
    trained: tuple[UnitT, ...]
    #: 選定の関数に渡した全部の試行の評価（コンパイルが拒否した試行は失敗として入る）。
    train_units: tuple[TrainUnitEvaluation, ...]
    selection: FoldSelection
    #: 検証区間の単位（選べる試行が無かった期間は `None`）。
    validated: UnitT | None


@dataclass(frozen=True, slots=True)
class StagedVariant[UnitT, ValidationT, PathT]:
    """1 つの組の全部の段の結果。"""

    variant: Variant
    folds: tuple[StagedFold[UnitT], ...]
    validation: ValidationT
    path: PathT


class VariantStages[UnitT, ValidationT, PathT](Protocol):
    """1 つの組の全部の段を進める口（`StagesInOrder` か `StagesInTwo`）。"""

    def run(
        self, prepared: PreparedSearch, variant: Variant
    ) -> StagedVariant[UnitT, ValidationT, PathT]:
        """組の全部の段を進め、結果を返す。"""
        ...


# --- 段の部品（2 つの進め方に共通）---------------------------------------------------------------


def _training_units(
    prepared: PreparedSearch, variant: Variant, fold: Fold
) -> tuple[TrialUnitKey, ...]:
    """期間 1 つの選定区間の単位（コンパイルが拒否した試行は単位を持たない。D09 §10.5）。"""
    return tuple(
        TrialUnitKey(
            variant=variant,
            fold_index=fold.fold_index,
            phase=TrialPhase.TRAIN,
            trial_index=trial.plan.trial_index,
        )
        for trial in prepared.trials
        if trial.plan.compiled
    )


def _validation_units(
    variant: Variant, selections: Sequence[FoldSelection]
) -> tuple[TrialUnitKey, ...]:
    """選んだ試行の検証区間の単位（選べる試行が無かった期間の分は無い）。"""
    return tuple(
        TrialUnitKey(
            variant=variant,
            fold_index=selection.fold_index,
            phase=TrialPhase.VALIDATION,
            trial_index=selection.selected_trial_index,
        )
        for selection in selections
        if selection.selected_trial_index is not None
    )


def _run_units[UnitT: StageUnit](
    work: StageWork[UnitT, Any, Any],
    prepared: PreparedSearch,
    units: Sequence[TrialUnitKey],
    boundary: Boundary,
) -> dict[TrialUnitKey, UnitT]:
    done: dict[TrialUnitKey, UnitT] = {}
    for unit in units:
        done[unit] = work.run_unit(prepared.trials[unit.trial_index], unit)
        boundary()
    return done


def _select[UnitT: StageUnit](
    prepared: PreparedSearch, fold: Fold, trained: Mapping[TrialUnitKey, UnitT]
) -> tuple[tuple[TrainUnitEvaluation, ...], FoldSelection]:
    """選定区間の結果だけから、期間 1 つの設定を選ぶ（D09 §7.2〜§7.4）。"""
    standard = prepared.manifest.evaluation_standard
    if standard is None:  # pragma: no cover - 探索の記録票は評価基準を持つ
        raise KernelValueError("a search manifest carries its evaluation standard")
    done = {unit.trial_index: result.training for unit, result in trained.items()}
    evaluations = tuple(
        done[trial.plan.trial_index]
        if trial.plan.compiled
        else TrainUnitEvaluation(
            fold_index=fold.fold_index,
            trial_index=trial.plan.trial_index,
            status=TrialStatus.FAILED,
            run_status=None,
            run_evaluation_id=None,
            evaluation_status=None,
            post_run_checks_passed=False,
            metrics=(),
        )
        for trial in prepared.trials
    )
    return evaluations, select_trial(fold.fold_index, standard.selection, evaluations)


# --- 1 つのプロセスで順番に ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StagesInOrder[UnitT: StageUnit, ValidationT, PathT]:
    """1 つのプロセスで、期間ごとに選定区間 → 選定 → 検証、最後に経路の順に進める（D09 §5.4）。"""

    work: StageWork[UnitT, ValidationT, PathT]

    def run(
        self, prepared: PreparedSearch, variant: Variant
    ) -> StagedVariant[UnitT, ValidationT, PathT]:
        folds: list[StagedFold[UnitT]] = []
        for fold in prepared.split.folds:
            units = _training_units(prepared, variant, fold)
            trained = _run_units(self.work, prepared, units, _no_boundary)
            evaluations, selection = _select(prepared, fold, trained)
            self.work.record_selection(variant, selection)
            validated = _run_units(
                self.work, prepared, _validation_units(variant, (selection,)), _no_boundary
            )
            folds.append(
                StagedFold(
                    fold=fold,
                    trained=tuple(trained.values()),
                    train_units=evaluations,
                    selection=selection,
                    validated=next(iter(validated.values()), None),
                )
            )
        selections = tuple(item.selection for item in folds)
        path = self.work.run_path(variant, selections, _no_boundary)
        validation = self.work.finish_validation(
            variant, selections, [item.validated for item in folds if item.validated is not None]
        )
        return StagedVariant(variant=variant, folds=tuple(folds), validation=validation, path=path)


# --- 段ごとに 2 つの子へ -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TrainingPart:
    """子 1 つが受け持つ、選定区間の単位。"""

    units: tuple[TrialUnitKey, ...]


@dataclass(frozen=True, slots=True)
class ValidationPart:
    """子 1 つが受け持つ、全部の期間の検証と、その後の仕事。"""

    selections: tuple[FoldSelection, ...]


@dataclass(frozen=True, slots=True)
class PathPart:
    """子 1 つが受け持つ、連続口座の検証経路。"""

    selections: tuple[FoldSelection, ...]


type StagePart = TrainingPart | ValidationPart | PathPart


class PartRunner(Protocol):
    """段の分担を別々のプロセスで同時に実行する口（合成が渡す）。

    全部が終わったときだけ、`run_part` の戻り値を分担の順に返す。どれかが失敗・停止したら、動いて
    いる分がすべて終わってから例外を送出する（D26-4 (a)）。
    """

    def run_parts(self, variant: Variant, parts: Sequence[StagePart]) -> tuple[object, ...]:
        """組の段 1 つの分担を同時に実行する。"""
        ...


def run_part(
    work: StageWork[Any, Any, Any],
    prepared: PreparedSearch,
    variant: Variant,
    part: StagePart,
    boundary: Boundary,
) -> object:
    """子の仕事: 分担 1 つを実行する。`boundary` は始める前と、単位・区間を終えるごとに呼ぶ。"""
    boundary()
    if isinstance(part, TrainingPart):
        return _run_units(work, prepared, part.units, boundary)
    if isinstance(part, ValidationPart):
        units = _validation_units(variant, part.selections)
        validated = _run_units(work, prepared, units, boundary)
        finished = work.finish_validation(variant, part.selections, tuple(validated.values()))
        return validated, finished
    return work.run_path(variant, part.selections, boundary)


def training_parts(prepared: PreparedSearch, variant: Variant) -> tuple[TrainingPart, ...]:
    """選定区間の単位を、期間と設定の番号の和の偶奇で 2 つに分ける（D68 第3.2節の 1）。

    計算の結果にも時計にもよらない。同じ `RunId` の単位は、2 つの子が同じ成果物を書かないように、
    先に出た単位と同じ側に入れる。受け持つ単位の無い側は作らない。
    """
    halves: tuple[list[TrialUnitKey], list[TrialUnitKey]] = ([], [])
    side_of: dict[RunId, int] = {}
    for fold in prepared.split.folds:
        for unit in _training_units(prepared, variant, fold):
            run_id = prepared.trials[unit.trial_index].expected_run_id(unit)
            side = side_of.setdefault(run_id, (unit.fold_index + unit.trial_index) % 2)
            halves[side].append(unit)
    return tuple(TrainingPart(units=tuple(units)) for units in halves if units)


def training_is_revalidated(split: SplitSpec) -> bool:
    """ある期間の検証区間が、別の期間の選定区間とちょうど同じか（D68 第3.2節の 4）。"""
    trained = {fold.train for fold in split.folds}
    return any(fold.validation in trained for fold in split.folds)


@dataclass(frozen=True, slots=True)
class StagesInTwo[UnitT: StageUnit, ValidationT, PathT]:
    """段ごとに 2 つの子へ分けて進める（D68 第3.2節）。選定と、その記録は親が行う。"""

    parts: PartRunner
    record_selection: Callable[[Variant, FoldSelection], None]

    def run(
        self, prepared: PreparedSearch, variant: Variant
    ) -> StagedVariant[UnitT, ValidationT, PathT]:
        trained = self._train(prepared, variant)
        folds: list[StagedFold[UnitT]] = []
        for fold in prepared.split.folds:
            own = {unit: trained[unit] for unit in _training_units(prepared, variant, fold)}
            evaluations, selection = _select(prepared, fold, own)
            self.record_selection(variant, selection)
            folds.append(
                StagedFold(
                    fold=fold,
                    trained=tuple(own.values()),
                    train_units=evaluations,
                    selection=selection,
                    validated=None,
                )
            )
        selections = tuple(item.selection for item in folds)
        confirmed: Any
        path: Any
        confirmed, path = self.parts.run_parts(
            variant, (ValidationPart(selections=selections), PathPart(selections=selections))
        )
        done, validation = confirmed
        validated = {
            unit.fold_index: result
            for unit, result in _expected_units(
                done, _validation_units(variant, selections)
            ).items()
        }
        return StagedVariant(
            variant=variant,
            folds=tuple(
                replace(item, validated=validated.get(item.fold.fold_index)) for item in folds
            ),
            validation=validation,
            path=path,
        )

    def _train(self, prepared: PreparedSearch, variant: Variant) -> dict[TrialUnitKey, UnitT]:
        parts = training_parts(prepared, variant)
        trained: dict[TrialUnitKey, UnitT] = {}
        # コンパイルできた設定が 1 つも無ければ、子を起こさない。
        returned = self.parts.run_parts(variant, parts) if parts else ()
        for part, value in zip(parts, returned, strict=True):
            trained.update(_expected_units(value, part.units))
        return trained


def _expected_units(value: Any, units: Sequence[TrialUnitKey]) -> dict[TrialUnitKey, Any]:
    """子が返した単位の結果。頼んだ単位とちょうど同じでなければ、取り違えとして止める。"""
    if not isinstance(value, dict) or tuple(value) != tuple(units):
        raise KernelValueError("a stage child returned other units than it was given (D68 第3.2節)")
    return value
