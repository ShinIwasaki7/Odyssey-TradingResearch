"""段の比較の表の計算（D45 §4.6・§21）を、手で計算した人工の値と比べる。

値はどれも架空の数。結果のファイルと台帳を通す所は `tests/integration/app/test_stage_table.py`。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Final, cast

import pytest

from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId
from odyssey_fx.evaluation.domain.baseline_comparison import ValueMissing
from odyssey_fx.evaluation.domain.metrics import MetricId, RatioValue
from odyssey_fx.evaluation.domain.path import PathEnd
from odyssey_fx.evaluation.domain.stage_comparison import (
    NOT_BUILDABLE_WORDS,
    REGISTERED_DIFFERS,
    CardMeasured,
    CellMissing,
    DiagnosticColumn,
    ListedStage,
    RowFigures,
    RowFound,
    StageListing,
    StageRowState,
    StageTable,
    StageTableInputs,
    UnavailableReason,
    build_stage_table,
    card_figures,
    same_result,
    sum_open,
)
from odyssey_fx.evaluation.domain.stage_run import OpenOpportunities, StageRefusalReason
from odyssey_fx.evaluation.domain.trade_diagnostics import CostRowKind, TradeDiagnosticsStatus
from odyssey_fx.evaluation.domain.trade_excursions import ExcursionGroup, ExcursionStatus
from odyssey_fx.evaluation.domain.variant import Variant
from tests.fixtures.evaluation.search_units import path_summary
from tools.ops.hypothesis_cards.stages import STAGE_REASON_WORDS

FEW: Final = CellMissing.FEW_TRADES.value
NONE: Final = OpenOpportunities(0, 0)
MEASURED: Final = CardMeasured(Decimal("0.5"), NONE, NONE)
STOPPED: Final = UnavailableReason.STOPPED_MIDWAY.value


def _stage(number: int, not_buildable: str | None = None) -> ListedStage:
    known = None if not_buildable is not None else digest(f"stage {number}").hex
    return ListedStage(number, f"段の名前{'あいう'[number]}", ("条件",), known, not_buildable)


def _figures(count: int, *values: str) -> RowFigures:
    cells = tuple(Decimal(value) for value in values) or (FEW,) * 3
    return RowFigures(count, cells, (FEW,) * len(DiagnosticColumn), NONE, NONE)


def _row(count: int, *values: str) -> RowFound:
    return RowFound(StageRowState.AVAILABLE, figures=_figures(count, *values))


def _table(found: Sequence[RowFound], **changed: Any) -> StageTable:
    stages = tuple(
        _stage(number, item.reason if item.state is StageRowState.NOT_BUILDABLE else None)
        for number, item in enumerate(found[:-1])
    ) or (_stage(0),)
    given: dict[str, Any] = {
        "experiment_id": ExperimentId(digest("card")),
        "card_outcome": digest("outcome"),
        "variant": Variant.STANDARD,
        "inputs": StageTableInputs(StageListing("a-card", False, stages, ("条件",)), (), MEASURED),
        "rested_folds": 0,
        "found": found,
        "same_as_first": None,
    }
    return build_stage_table(**(given | changed))


def test_a_difference_is_the_row_minus_the_row_before() -> None:
    table = _table(
        [
            _row(40, "0.10", "0.20", "-0.5"),
            _row(35, "0.15", "0.12", "0.25"),
            _row(30, "0.05", "0.30", "0.25"),
        ]
    )
    first, second, card = table.rows
    assert first.differences == (CellMissing.FIRST_ROW.value,) * 3
    assert second.differences == (Decimal("0.05"), Decimal("-0.08"), Decimal("0.75"))
    # カードの行は最後の段と比べる（段 0 とではない）。
    assert card.differences == (Decimal("-0.10"), Decimal("0.18"), Decimal("0.00"))
    assert (card.number, table.difference_count) == (None, 6)


@pytest.mark.parametrize(
    "missing",
    [
        RowFound(StageRowState.NOT_BUILDABLE, "STAGE_SAME_AS_OTHER"),
        RowFound(StageRowState.UNAVAILABLE, STOPPED),
    ],
    ids=["not-buildable", "unavailable"],
)
def test_the_row_after_a_missing_row_has_no_difference(missing: RowFound) -> None:
    """1 つ飛ばして比べない（条件 2 つ分の差が混ざるため）。"""
    table = _table([_row(40, "0.1", "0.2", "0.3"), missing, _row(40, "0.2", "0.1", "0.5")])
    assert table.rows[1].differences == ()
    assert table.rows[2].differences == (CellMissing.PREVIOUS_MISSING.value,) * 3
    assert table.difference_count == 0


def test_a_row_with_few_trades_has_no_value_and_no_difference_on_either_side() -> None:
    table = _table([_row(40, "0.1", "0.2", "0.3"), _row(29), _row(40, "0.2", "0.1", "0.5")])
    assert table.rows[1].differences == table.rows[2].differences == (FEW,) * 3
    with pytest.raises(KernelValueError, match="取引が少ない行"):
        _figures(29, "0.1", "0.2", "0.3")


def _summary(count: int, net: str = "0.1") -> Any:
    metrics = {
        MetricId.NET_RETURN_RATE: RatioValue(Decimal(net)),
        MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK: RatioValue(Decimal("0.2")),
    }
    return SimpleNamespace(end=PathEnd.COMPLETED, trade_count=count, metric=metrics.get)


def _diagnostics(count: int) -> Any:
    """取引の診断の成果物のうち、表が写す所だけ（値は 30 件の決まりを当てた後の形）。"""
    shown = count >= 30

    def value(text: str) -> Decimal | None:
        return Decimal(text) if shown else None

    def moves(group: ExcursionGroup, mfe: str, mae: str) -> Any:
        return SimpleNamespace(
            group=group, r_count=count, mfe_median_r=value(mfe), mae_median_r=value(mae)
        )

    return SimpleNamespace(
        status=TradeDiagnosticsStatus.AVAILABLE,
        costs=SimpleNamespace(
            r_count=count,
            rows=(
                SimpleNamespace(kind=CostRowKind.GROSS, mean_r=value("0.11")),
                SimpleNamespace(kind=CostRowKind.SPREAD, mean_r=value("-0.99")),
                SimpleNamespace(kind=CostRowKind.NET, mean_r=value("0.07")),
            ),
        ),
        excursions=SimpleNamespace(
            status=ExcursionStatus.AVAILABLE,
            tables=SimpleNamespace(
                segments=(
                    moves(ExcursionGroup.WIN, "1.4", "0.3"),
                    moves(ExcursionGroup.LOSS, "0.2", "0.9"),
                ),
                post_entry=tuple(
                    SimpleNamespace(
                        horizon_minutes=minutes, group=group, r_count=count, mean_r=value(mean)
                    )
                    for minutes, group, mean in (
                        (15, ExcursionGroup.ALL, "0.01"),
                        (60, ExcursionGroup.ALL, "0.02"),
                        (60, ExcursionGroup.WIN, "0.03"),
                    )
                ),
            ),
        ),
    )


def test_the_columns_come_from_the_path_and_the_saved_diagnostics() -> None:
    found = card_figures(_summary(30), _diagnostics(30), MEASURED)
    assert found.path == (Decimal("0.1"), Decimal("0.2"), Decimal("0.5"))
    # 費用の前・費用の後・勝ちの最大含み益・負けの最大含み損・1 時間後（全取引）。
    assert found.diagnostics == tuple(map(Decimal, ("0.11", "0.07", "1.4", "0.9", "0.02")))


def test_few_trades_hide_the_values_but_not_the_counts() -> None:
    measured = CardMeasured(Decimal("0.5"), OpenOpportunities(2, 1), None)
    found = card_figures(_summary(29), _diagnostics(29), measured)
    assert found.path == (FEW,) * 3 and found.diagnostics == (FEW,) * 5
    assert (found.trade_count, found.path_open, found.validation_open) == (
        29,
        OpenOpportunities(2, 1),
        None,
    )


def test_missing_diagnostics_say_why() -> None:
    absent, unavailable = (
        ValueMissing.NOT_RECORDED.value,
        CellMissing.DIAGNOSTICS_UNAVAILABLE.value,
    )
    assert card_figures(_summary(30), None, MEASURED).diagnostics == (absent,) * 5
    report = _diagnostics(30)
    report.excursions = None
    assert card_figures(_summary(30), report, MEASURED).diagnostics[2:] == (absent,) * 3
    report.excursions = SimpleNamespace(status=ExcursionStatus.UNAVAILABLE, tables=None)
    assert card_figures(_summary(30), report, MEASURED).diagnostics[2:] == (unavailable,) * 3
    report.status = TradeDiagnosticsStatus.UNAVAILABLE
    assert card_figures(_summary(30), report, MEASURED).diagnostics == (unavailable,) * 5


def test_open_opportunities_are_added_only_when_all_are_known() -> None:
    assert sum_open([OpenOpportunities(1, 2), OpenOpportunities(3, 4)]) == OpenOpportunities(4, 6)
    assert sum_open([OpenOpportunities(1, 2), None]) is None
    assert sum_open([]) == NONE


def test_the_rerun_is_the_same_only_when_every_segment_is() -> None:
    first = path_summary(2)
    assert same_result(first, path_summary(2))
    changed = replace(first.segments[1], carried_boundaries=0, end_balance=first.final_balance)
    assert not same_result(first, replace(first, segments=(first.segments[0], changed)))
    assert not same_result(first, path_summary(2, final="1090000"))


def test_a_card_that_cannot_be_compared_has_no_rows() -> None:
    reason = StageRefusalReason.CARD_PATH_NOT_FINISHED.value
    listing = StageListing("a-card", False, (_stage(0),), ("条件",))
    table = _table(
        (), inputs=StageTableInputs(listing, (), None), refusal=reason, same_as_first=None
    )
    assert (table.rows, table.refusal) == ((), reason)
    with pytest.raises(KernelValueError, match="行も"):
        _table([_row(29), _row(29)], refusal=reason)


@pytest.mark.parametrize(
    "declared",
    [
        (("1", STOPPED),),  # 作れない段
        (("card", STOPPED),),  # 実行し直さないカードの行
        (("0", STOPPED), ("0", STOPPED)),
        (("0", UnavailableReason.CALCULATION_FAILED.value),),
        (("0", "OTHER"),),
    ],
    ids=["not-buildable", "card", "twice", "from-the-file-only", "unknown"],
)
def test_only_a_known_reason_for_a_row_without_a_result_is_taken(
    declared: tuple[tuple[str, str], ...],
) -> None:
    stages = (_stage(0), _stage(1, "STAGE_SAME_AS_OTHER"))
    listing = StageListing("a-card", False, stages, ("条件",))
    assert StageTableInputs(listing, (("0", STOPPED),), MEASURED).reason_for("0") == STOPPED
    with pytest.raises(KernelValueError, match="出せない"):
        StageTableInputs(listing, declared, MEASURED)


def test_the_words_of_the_stage_checks_match_the_card_tool() -> None:
    words = dict(NOT_BUILDABLE_WORDS)
    assert words.pop(REGISTERED_DIFFERS)
    assert words == dict(cast(Any, STAGE_REASON_WORDS))
