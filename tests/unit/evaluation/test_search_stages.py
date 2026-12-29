"""1 つの組の計算の段を 2 つの子へ分ける部品の単体テスト（D68 第3.2節・第4.2節、D26 第3.5節）。

子は起こさず、子の代わりに決まった値を返す `_Returned` を渡す。確かめること:

- 選定の区間の分け方: 期間と設定の番号の和の偶奇。同じ `RunId` の単位は、偶奇が違っても同じ側へ。
- 子が返した物の取り違え（頼んだ単位と違う・ほかの組の記録や行）は、構造エラーで止まる。

準備した探索（`PreparedSearch`）と子の結果は、部品が読む項目だけを持つ代わりの物で作る。
"""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

import pytest

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.evaluation.application.reproduction import reproduce_search
from odyssey_fx.evaluation.application.search_execution import variant_run
from odyssey_fx.evaluation.application.search_stages import (
    StagedFold,
    StagedVariant,
    StagePart,
    StagesInTwo,
    TrainingPart,
    ValidationPart,
    training_parts,
)
from odyssey_fx.evaluation.domain.search import (
    FoldSelection,
    TrialPhase,
    TrialUnitKey,
    select_trial,
)
from odyssey_fx.evaluation.domain.variant import RunVariants, Variant
from tests.fixtures.evaluation.search_units import (
    digest_for,
    in_fold,
    make_fold,
    standard,
    train_unit,
)

STANDARD, CANDIDATE = Variant.STANDARD, Variant.CANDIDATE


def _unit(fold: int, trial: int, phase: TrialPhase = TrialPhase.TRAIN) -> TrialUnitKey:
    return TrialUnitKey(variant=STANDARD, fold_index=fold, phase=phase, trial_index=trial)


def _prepared(
    folds: int, trials: int, same_run: dict[tuple[int, int], tuple[int, int]] | None = None
) -> Any:
    """`same_run` は、`RunId` がほかの単位と同じ選定の区間の単位（(期間, 設定) → 相手）。"""
    shared = same_run or {}

    def run_id(unit: TrialUnitKey) -> RunId:
        key = (unit.fold_index, unit.trial_index)
        fold, trial = shared.get(key, key)
        return RunId(digest_for(fold * 100 + trial))

    return SimpleNamespace(
        split=SimpleNamespace(folds=tuple(make_fold(index) for index in range(folds))),
        manifest=SimpleNamespace(evaluation_standard=standard()),
        trials=tuple(
            SimpleNamespace(
                plan=SimpleNamespace(trial_index=index, compiled=True), expected_run_id=run_id
            )
            for index in range(trials)
        ),
    )


# --- 選定の区間の分け方 --------------------------------------------------------------------


def test_the_training_units_are_split_by_the_parity_of_fold_and_trial() -> None:
    first, second = training_parts(_prepared(2, 2), STANDARD)
    assert first.units == (_unit(0, 0), _unit(1, 1))
    assert second.units == (_unit(0, 1), _unit(1, 0))


def test_units_of_the_same_run_go_to_the_same_child() -> None:
    """偶奇の違う 2 つの単位が同じ `RunId` なら、先に出た単位と同じ側に入る。"""
    prepared = _prepared(3, 2, same_run={(1, 0): (0, 0), (2, 0): (0, 1)})
    first, second = training_parts(prepared, STANDARD)
    assert first.units == (_unit(0, 0), _unit(1, 0), _unit(1, 1))
    assert second.units == (_unit(0, 1), _unit(2, 0), _unit(2, 1))


# --- 子が返した物の取り違え -----------------------------------------------------------------


class _Returned:
    """`PartRunner` の代わり。頼まれたとおりの結果を作り、`damage` で 1 つの段だけ壊す。"""

    def __init__(self, stage: type[StagePart] | None = None, damage: str = "") -> None:
        self.stage, self.damage = stage, damage

    def run_parts(self, variant: Variant, parts: Sequence[StagePart]) -> tuple[object, ...]:
        return tuple(self._result(part) for part in parts)

    def _result(self, part: StagePart) -> object:
        if isinstance(part, TrainingPart):
            return self._units(part, part.units)
        if isinstance(part, ValidationPart):
            units = tuple(
                _unit(item.fold_index, item.selected_trial_index, TrialPhase.VALIDATION)
                for item in part.selections
                if item.selected_trial_index is not None
            )
            return self._units(part, units), "validation"
        return "path"

    def _units(self, part: StagePart, units: Sequence[TrialUnitKey]) -> dict[TrialUnitKey, object]:
        done = {unit: _result_of(unit) for unit in units}
        if self.stage is type(part):
            last = units[-1]
            extra = _unit(last.fold_index + 7, last.trial_index, last.phase)
            if self.damage in ("missing", "other"):
                del done[last]
            if self.damage in ("extra", "other"):
                done[extra] = _result_of(extra)
        return done


def _result_of(unit: TrialUnitKey) -> object:
    (training,) = in_fold([train_unit(unit.trial_index)], unit.fold_index)
    return SimpleNamespace(unit=unit, training=training)


def _run_in_two(returned: _Returned) -> tuple[StagedVariant[Any, Any, Any], list[FoldSelection]]:
    recorded: list[FoldSelection] = []
    stages: StagesInTwo[Any, Any, Any] = StagesInTwo(
        parts=returned, record_selection=lambda variant, selection: recorded.append(selection)
    )
    return stages.run(_prepared(2, 2), STANDARD), recorded


def test_the_results_of_the_children_are_joined_by_fold() -> None:
    staged, recorded = _run_in_two(_Returned())
    assert [fold.selection for fold in staged.folds] == recorded
    for index, fold in enumerate(staged.folds):
        assert [done.unit for done in fold.trained] == [_unit(index, 0), _unit(index, 1)]
        chosen = fold.selection.selected_trial_index
        assert chosen is not None and fold.validated is not None
        assert fold.validated.unit == _unit(index, chosen, TrialPhase.VALIDATION)
    assert (staged.validation, staged.path) == ("validation", "path")


@pytest.mark.parametrize("damage", ["missing", "extra", "other"])
@pytest.mark.parametrize("stage", [TrainingPart, ValidationPart])
def test_a_child_that_returns_other_units_stops_the_run(
    stage: type[StagePart], damage: str
) -> None:
    with pytest.raises(KernelValueError, match="other units than it was given"):
        _run_in_two(_Returned(stage, damage))


def _staged(
    *, trained: object, validated: object, validation: object, path: object
) -> StagedVariant[Any, Any, Any]:
    """標準の組の、期間 1 つの結果。"""
    fold = make_fold(0)
    units = (train_unit(0),)
    return StagedVariant(
        variant=STANDARD,
        folds=(
            StagedFold(
                fold=fold,
                trained=(trained,),
                train_units=units,
                selection=select_trial(0, standard().selection, units),
                validated=validated,
            ),
        ),
        validation=validation,
        path=path,
    )


@pytest.mark.parametrize("wrong", ["trained", "validated", "segment", "regimes", "diagnostics"])
def test_records_of_another_variant_stop_the_execution(wrong: str) -> None:
    def of(name: str) -> Variant:
        return CANDIDATE if name == wrong else STANDARD

    def unit(name: str) -> object:
        return SimpleNamespace(record=SimpleNamespace(unit=SimpleNamespace(variant=of(name))))

    ends = (SimpleNamespace(key=SimpleNamespace(variant=of("segment"))),)
    staged = _staged(
        trained=unit("trained"),
        validated=unit("validated"),
        validation=SimpleNamespace(variant=of("diagnostics")),
        path=SimpleNamespace(
            run=SimpleNamespace(ends=ends), regimes=SimpleNamespace(variant=of("regimes"))
        ),
    )
    with pytest.raises(KernelValueError, match="carries records of another variant"):
        variant_run(staged)


@pytest.mark.parametrize("wrong", ["trained", "validated", "segment"])
def test_rows_of_another_variant_stop_the_reproduction(wrong: str) -> None:
    def row(name: str) -> object:
        return SimpleNamespace(variant=CANDIDATE if name == wrong else STANDARD)

    staged = _staged(
        trained=SimpleNamespace(row=row("trained")),
        validated=SimpleNamespace(row=row("validated")),
        validation=None,
        path=(row("segment"),),
    )
    stages: Any = SimpleNamespace(run=lambda prepared, variant: staged)
    record: Any = SimpleNamespace(selections={}, outcome_selections={})
    with pytest.raises(KernelValueError, match="carries rows of another variant"):
        reproduce_search(_prepared(1, 1), RunVariants(standard=record, candidate=None), stages)
