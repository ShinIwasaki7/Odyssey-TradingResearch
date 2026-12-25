"""基準との比べの純粋関数と成果物の型（D45 §5.3・§7.1、実装 A-3）。

どの値も人工の値（実際の研究の結果ではない）。相関は手で書いた式（`Σdxdy ÷ √(Σdx²Σdy²)`）の
値と照合する。
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from odyssey_fx.common.canonical import encode
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.time import UtcTime
from odyssey_fx.evaluation.adapters.fs_store import (
    baseline_comparison_name,
    read_baseline_comparison,
    search_directory,
)
from odyssey_fx.evaluation.domain.baseline_comparison import (
    BASELINE_COMPARISON_SCHEMA_VERSION,
    COMPARED_METRICS,
    BaselineComparisonReport,
    BaselineKeyView,
    BaselineState,
    DayPoint,
    PathProfile,
    ValueMissing,
    baseline_comparison_digest,
    compare_profiles,
    compare_value,
    daily_comparison,
    is_baseline_experiment,
    pearson_correlation,
)
from odyssey_fx.evaluation.domain.metrics import MetricId, MetricUnavailableReason
from odyssey_fx.evaluation.domain.search import LEDGER_BASELINE_PREFIX
from odyssey_fx.evaluation.domain.variant import Variant

D = Decimal
KEY = BaselineKeyView(
    symbol="USDJPY",
    research_policy_version=6,
    standard_snapshot="1" * 64,
    candidate_snapshot="2" * 64,
    definition="breakout_both_h1",
    definition_version=1,
    experiment_name="baseline_breakout_both_h1_usdjpy_p6_d1_abcdef12",
)


def _day(day: int, value: str, held: bool) -> DayPoint:
    return DayPoint(
        day_end=UtcTime.parse(f"2020-01-{day:02d}T22:00:00Z"), daily_return=D(value), held=held
    )


def _profile(
    path: tuple[Decimal | str, ...],
    folds: dict[int, tuple[Decimal | str, ...]],
    days: tuple[DayPoint, ...] | str,
) -> PathProfile:
    return PathProfile(
        path=tuple(zip(COMPARED_METRICS, path, strict=True)),
        folds=tuple(
            (index, tuple(zip(COMPARED_METRICS, values, strict=True)))
            for index, values in sorted(folds.items())
        ),
        days=days,
    )


# --- 相関（仮置き 10 の決定）-------------------------------------------------------------------


def test_the_correlation_matches_the_hand_formula() -> None:
    """x = 0.01, 0.02, 0.03、y = 0.02, 0.04, 0.07（人工の値）。手計算: Σdxdy = 5e-4、
    Σdx² = 2e-4、Σdy² = (38/3)e-4。r = 5 ÷ √(2 × 38/3)。"""
    pairs = [(D("0.01"), D("0.02")), (D("0.02"), D("0.04")), (D("0.03"), D("0.07"))]
    found = pearson_correlation(pairs)
    assert isinstance(found, Decimal)
    expected = D(5) / (D(2) * D(38) / D(3)).sqrt()
    assert abs(found - expected) < D("1e-25")


def test_the_correlation_of_a_series_with_itself_and_its_mirror() -> None:
    xs = [D("0.01"), D("-0.02"), D("0.005"), D("0")]
    same = pearson_correlation([(x, x) for x in xs])
    mirror = pearson_correlation([(x, -x) for x in xs])
    assert isinstance(same, Decimal) and abs(same - 1) < D("1e-25")
    assert isinstance(mirror, Decimal) and abs(mirror + 1) < D("1e-25")


def test_the_correlation_has_no_value_without_variation_or_days() -> None:
    assert pearson_correlation([]) is MetricUnavailableReason.NO_OBSERVATIONS
    assert pearson_correlation([(D("0.01"), D("0.02"))]) is MetricUnavailableReason.NO_OBSERVATIONS
    flat = [(D("0"), D("0.01")), (D("0"), D("0.02"))]
    assert pearson_correlation(flat) is MetricUnavailableReason.UNDEFINED_DENOMINATOR


# --- 揃う取引日と重なりの割合 ------------------------------------------------------------------


def test_only_the_days_both_paths_have_are_used() -> None:
    """欠けた日は使わない（0 で埋めない）。揃うのは 2 日目と 3 日目だけ。"""
    card = (_day(1, "0.5", True), _day(2, "0.01", True), _day(3, "0.03", False))
    baseline = (_day(2, "0.02", True), _day(3, "0.04", True), _day(4, "0.9", True))
    found = daily_comparison(card, baseline)
    assert found.common_days == 2
    assert found.both_held_days == 1
    assert found.overlap_ratio == D("0.5")
    assert found.correlation is not None and abs(found.correlation - 1) < D("1e-25")
    assert found.card_days_missing is None and found.baseline_days_missing is None


def test_a_side_without_days_gives_no_correlation_and_no_overlap() -> None:
    card = (_day(1, "0.01", True), _day(2, "0.02", True))
    found = daily_comparison(card, ValueMissing.PATH_INCOMPLETE.value)
    assert found.common_days == 0
    assert found.baseline_days_missing == "PATH_INCOMPLETE"
    assert found.correlation is None and found.correlation_missing == "NO_OBSERVATIONS"
    assert found.overlap_ratio is None and found.overlap_missing == "NO_OBSERVATIONS"


# --- 差 ---------------------------------------------------------------------------------------


def test_the_difference_is_card_minus_baseline_and_needs_both_values() -> None:
    both = compare_value(MetricId.NET_RETURN_RATE, D("0.05"), D("0.02"))
    assert both.difference == D("0.03")
    one = compare_value(MetricId.PROFIT_FACTOR, D("1.2"), "UNDEFINED_DENOMINATOR")
    assert one.difference is None and one.baseline is None
    assert one.baseline_missing == "UNDEFINED_DENOMINATOR"


def test_the_profiles_are_compared_item_by_item_and_fold_by_fold() -> None:
    card = _profile(
        (D("0.05"), D("0.10"), D("0.8"), D("1.5"), D(40)),
        {0: (D("0.01"), D("0.04"), D("0.3"), D("1.1"), D(10)), 1: ("NO_SELECTION",) * 5},
        (_day(1, "0.01", True), _day(2, "0.02", False)),
    )
    baseline = _profile(
        (D("0.02"), D("0.15"), D("0.5"), "UNDEFINED_DENOMINATOR", D(300)),
        {0: (D("0.03"), D("0.05"), D("0.1"), D("0.9"), D(80))},
        (_day(1, "0.03", True), _day(2, "0.01", True)),
    )
    path, folds, daily = compare_profiles(card, baseline)
    assert [item.difference for item in path] == [D("0.03"), D("-0.05"), D("0.3"), None, D(-260)]
    assert [fold.fold_index for fold in folds] == [0, 1]
    assert folds[0].values[4].difference == D(-70)
    # 基準の側に無い fold は「記録に無い」。
    assert folds[1].values[0].card_missing == "NO_SELECTION"
    assert folds[1].values[0].baseline_missing == "NOT_RECORDED"
    assert daily.common_days == 2 and daily.both_held_days == 1


# --- 成果物の型と読み戻し ----------------------------------------------------------------------


def _compared() -> BaselineComparisonReport:
    card = _profile((D("0.05"),) * 5, {0: (D("0.01"),) * 5}, (_day(1, "0.01", True),))
    baseline = _profile((D("0.02"),) * 5, {0: (D("0.03"),) * 5}, (_day(1, "0.02", True),))
    path, folds, daily = compare_profiles(card, baseline)
    return BaselineComparisonReport(
        schema_version=BASELINE_COMPARISON_SCHEMA_VERSION,
        variant=Variant.STANDARD,
        state=BaselineState.COMPARED,
        detail=None,
        key=KEY,
        baseline_git_commit="a" * 40,
        path=path,
        folds=folds,
        daily=daily,
    )


def test_a_compared_report_needs_the_code_version_and_values() -> None:
    report = _compared()
    with pytest.raises(KernelValueError):
        BaselineComparisonReport(
            schema_version=BASELINE_COMPARISON_SCHEMA_VERSION,
            variant=Variant.STANDARD,
            state=BaselineState.COMPARED,
            detail=None,
            key=KEY,
            baseline_git_commit=None,
            path=report.path,
            folds=report.folds,
            daily=report.daily,
        )
    with pytest.raises(KernelValueError):
        BaselineComparisonReport(
            schema_version=BASELINE_COMPARISON_SCHEMA_VERSION,
            variant=Variant.STANDARD,
            state=BaselineState.NO_BASELINE,
            detail="基準がまだ無い",
            key=KEY,
            baseline_git_commit=None,
            path=report.path,
            folds=(),
            daily=None,
        )


@pytest.mark.parametrize("state", [BaselineState.COMPARED, BaselineState.IN_PROGRESS])
def test_the_saved_report_reads_back_to_the_same_value(
    tmp_path: Path, state: BaselineState
) -> None:
    report = (
        _compared()
        if state is BaselineState.COMPARED
        else BaselineComparisonReport(
            schema_version=BASELINE_COMPARISON_SCHEMA_VERSION,
            variant=Variant.CANDIDATE,
            state=state,
            detail="基準の実験の結末記録がまだ無い",
            key=KEY,
            baseline_git_commit=None,
            path=(),
            folds=(),
            daily=None,
        )
    )
    directory = tmp_path / "v1"
    path = search_directory(directory) / baseline_comparison_name(report.variant)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(json.loads(encode(report)), ensure_ascii=False), encoding="utf-8")
    read = read_baseline_comparison(directory, report.variant)
    assert read == report
    assert read is not None and baseline_comparison_digest(read) == baseline_comparison_digest(
        report
    )


def test_a_report_not_in_canonical_form_is_refused(tmp_path: Path) -> None:
    report = _compared()
    payload = json.loads(encode(report))
    payload["path"][0]["card"] = "0.050"  # 同じ値の別の書き方
    directory = tmp_path / "v1"
    path = search_directory(directory) / baseline_comparison_name(report.variant)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(KernelValueError):
        read_baseline_comparison(directory, report.variant)


def test_the_baseline_experiment_prefix_matches_the_prereg_tool() -> None:
    from tools.ops.baselines.prereg import EXPERIMENT_PREFIX

    assert EXPERIMENT_PREFIX == LEDGER_BASELINE_PREFIX  # 試行台帳の行の種類（D46 第6.3節）
    assert is_baseline_experiment(f"{EXPERIMENT_PREFIX}x")
    assert not is_baseline_experiment("c_20261218_card")
