"""見分ける力の検査の判定への通し（D31 §2。受入テスト DC-1〜DC-5）。

人工の値だけを使う。研究ポリシーは既存の読込で読む（本物のファイルと登録簿）。結果の判定は人工の
値から出たもので、戦略の成績ではない（D31 §6.2、人間の 2026-12-01 の決定）。テストの時間を短くする
ため、試行の数と繰り返しの回数は小さくする（D31 の仮置き 14）。
"""

from __future__ import annotations

import ast
import random
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pytest

from odyssey_fx.app.config.research_policy import load_research_policy, research_policy_path
from odyssey_fx.common.money import CurrencyCode
from odyssey_fx.evaluation.domain.metrics import (
    CountValue,
    MetricId,
    MetricRecord,
    RatioValue,
    Unavailable,
    metric_ids_of,
)
from odyssey_fx.evaluation.domain.search import (
    EvaluationStandardV5,
    SearchVerdict,
    ValidationRuleV5,
)
from odyssey_fx.evaluation.domain.splits import generate_folds
from tools.evaluation_checks import generator, judge
from tools.evaluation_checks.generator import Scenario
from tools.evaluation_checks.judge import (
    PolicyShapeError,
    judge_replicate,
    load_policy,
    replicate_seed,
    run_replicates,
    verdict_hash,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
_D = Decimal


@pytest.fixture(scope="module")
def standard() -> EvaluationStandardV5:
    return load_policy(REPO_ROOT, 5).standard


def _scenario(name: str, edge: str, *, frequency: str = "50", trials: int = 3) -> Scenario:
    return Scenario(
        name=name,
        trial_edges=tuple(_D(edge) for _ in range(trials)),
        reward_risk=_D("1"),
        cost=_D("0"),
        trades_per_year=_D(frequency),
        shared_ratio=_D("0.5"),
    )


STRONG = _scenario("strong-edge", "1")


# --- 研究ポリシーの読込 -------------------------------------------------------------------


def test_load_policy_reads_version_5_and_checks_the_registry() -> None:
    loaded = load_policy(REPO_ROOT, 5)
    assert loaded.version == 5
    assert len(loaded.digest) == 64
    assert isinstance(loaded.standard.validation, ValidationRuleV5)


def test_load_policy_refuses_a_version_without_the_loss_side_judgement() -> None:
    with pytest.raises(PolicyShapeError):
        load_policy(REPO_ROOT, 4)


# --- DC-1: 同じ設定と seed で判定の列のハッシュが一致する ------------------------------------


def test_dc1_the_same_settings_and_seed_reproduce_the_verdict_hash(
    standard: EvaluationStandardV5,
) -> None:
    scenario = _scenario("reproduce", "0.3", frequency="12")
    first = run_replicates(standard, scenario, scenario_index=3, replicates=2, base_seed=11)
    second = run_replicates(standard, scenario, scenario_index=3, replicates=2, base_seed=11)
    assert first == second
    assert verdict_hash(first) == verdict_hash(second)
    assert [item.seed for item in first] == [replicate_seed(11, 3, index) for index in range(2)]
    assert replicate_seed(11, 3, 0) != replicate_seed(11, 4, 0)


def test_verdict_hash_follows_the_order_of_the_verdicts(standard: EvaluationStandardV5) -> None:
    records = run_replicates(standard, STRONG, scenario_index=0, replicates=1)
    other = run_replicates(_weak_standard(standard), STRONG, scenario_index=0, replicates=1)
    assert verdict_hash(records + other) != verdict_hash(other + records)


# --- DC-2: 閾値は研究ポリシーから取る（ツールの中に数を持たない） -------------------------------


def _weak_standard(standard: EvaluationStandardV5) -> EvaluationStandardV5:
    """検証の合計の取引件数の要件だけを大きくした研究ポリシー（登録しないテスト用の文面）。"""
    path = research_policy_path(REPO_ROOT, "research_policy", 5)
    text = path.read_text(encoding="utf-8")
    old = "min_validation_trades_total: 8\n"
    assert text.count(old) == 1
    policy = load_research_policy(
        path,
        policy_id="research_policy",
        version=5,
        text=text.replace(old, "min_validation_trades_total: 100000\n"),
    )
    assert isinstance(policy.evaluation_standard, EvaluationStandardV5)
    return policy.evaluation_standard


def test_dc2_changing_the_policy_changes_the_verdict(standard: EvaluationStandardV5) -> None:
    seed = replicate_seed(0, 0, 0)
    met = judge_replicate(standard, STRONG, seed=seed)
    short = judge_replicate(_weak_standard(standard), STRONG, seed=seed)
    assert met.record.combined_verdict == SearchVerdict.MEETS_STANDARD.value
    assert short.record.combined_verdict == SearchVerdict.INSUFFICIENT_EVIDENCE.value
    assert "TOTAL_TRADES_BELOW" in short.record.shortfalls


def _policy_thresholds(standard: EvaluationStandardV5) -> set[Decimal]:
    rule = standard.validation
    assert isinstance(rule, ValidationRuleV5)
    values = {item.threshold for item in rule.fold_floors}
    values |= {item.threshold for item in rule.path.floors}
    values |= {item.threshold for item in rule.path.aggregate}
    values |= {item.threshold for item in rule.neighbor_floors.floors}
    values |= {
        rule.loss_concentration.max_multiple_of_path_net,
        rule.loss_concentration.applies_when_path_net_return_at_least,
        rule.deflated_downside_ratio.min_probability,
        standard.comparison_basis.trial_risk_rate,
        standard.comparison_basis.initial_balance,
    }
    return values


def test_dc2_the_tool_holds_no_threshold_of_the_policy(standard: EvaluationStandardV5) -> None:
    # 0 と 1 は区間の端・恒等の係数としてどこにでも出るので、照合から外す。
    thresholds = _policy_thresholds(standard) - {_D(0), _D(1)}
    assert thresholds
    found: list[str] = []
    for module in (judge, generator):
        assert module.__file__ is not None
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or isinstance(node.value, bool):
                continue
            if isinstance(node.value, (str, float)):
                try:
                    number = _D(str(node.value))
                except InvalidOperation:
                    continue
                if number.is_finite() and number in thresholds:
                    found.append(f"{module.__name__}:{node.lineno}:{node.value!r}")
    assert not found


# --- DC-3〜DC-5: 答えが分かっている組の判定 ------------------------------------------------


def test_dc3_a_very_large_frequent_edge_always_meets_the_standard(
    standard: EvaluationStandardV5,
) -> None:
    records = run_replicates(standard, STRONG, scenario_index=0, replicates=3)
    assert {item.combined_verdict for item in records} == {SearchVerdict.MEETS_STANDARD.value}
    for item in records:
        assert item.standard_verdict == item.candidate_verdict
        assert item.failed_conditions == ()
        assert item.deflated_probability is not None
        assert item.validation_trades >= 8
        assert all(trial is not None for trial in item.selected_trials)


def test_dc4_a_large_loss_per_trade_is_always_below_the_standard(
    standard: EvaluationStandardV5,
) -> None:
    records = run_replicates(
        standard, _scenario("large-loss", "-1"), scenario_index=1, replicates=3
    )
    assert {item.combined_verdict for item in records} == {SearchVerdict.BELOW_STANDARD.value}
    for item in records:
        assert "FOLD_FLOOR:NET_RETURN_RATE_CLOSED_OUT" in item.failed_conditions


def test_dc5_no_trades_is_insufficient_evidence(standard: EvaluationStandardV5) -> None:
    records = run_replicates(
        standard, _scenario("no-trades", "0.3", frequency="0"), scenario_index=2, replicates=2
    )
    assert {item.combined_verdict for item in records} == {
        SearchVerdict.INSUFFICIENT_EVIDENCE.value
    }
    for item in records:
        assert item.validation_trades == 0
        assert item.selected_trials == (None,) * 5


@pytest.mark.parametrize(
    "scenario",
    [
        Scenario(
            name="smooth-6-decline",
            trial_edges=generator.smooth_edges(
                _D("0.2"), 6, step=_D("0.3"), form=generator.DecayForm.GEOMETRIC
            ),
            reward_risk=_D("1"),
            cost=_D("0"),
            trades_per_year=_D("12"),
            shared_ratio=_D("0.5"),
            decline_from_fold=4,
        ),
        Scenario(
            name="spike-20-cost",
            trial_edges=generator.spike_edges(_D("0.2"), 20),
            reward_risk=_D("3"),
            cost=_D("0.05"),
            trades_per_year=_D("50"),
            shared_ratio=_D("0.5"),
        ),
    ],
    ids=lambda item: item.name,
)
def test_grid_shapes_pass_through_the_judgement(
    standard: EvaluationStandardV5, scenario: Scenario
) -> None:
    found = judge_replicate(standard, scenario, seed=5)
    outcome = found.outcome.variants.standard
    assert all(len(item.inputs) == scenario.trial_count for item in outcome.selections)
    assert found.record.combined_verdict in {item.value for item in SearchVerdict}
    assert found.record.combined_verdict != SearchVerdict.INCOMPLETE.value


def test_decline_must_name_a_fold(standard: EvaluationStandardV5) -> None:
    late = Scenario(
        name="late",
        trial_edges=(_D("0.2"),),
        reward_risk=_D("1"),
        cost=_D("0"),
        trades_per_year=_D("12"),
        shared_ratio=_D("0.5"),
        decline_from_fold=5,
    )
    with pytest.raises(ValueError):
        judge_replicate(standard, late, seed=0)


def test_drawdown_sees_every_settlement_within_a_day(standard: EvaluationStandardV5) -> None:
    """同じ日に負け → 勝ちと決済すると、日の終わりの資産は上がっても途中の下落 2% を数える。"""
    calendar = generator.SyntheticCalendar.of(standard.split.range)
    day = 10
    trades = (
        generator.SyntheticTrade(0, day - 2, day, False, True, _D("-1")),
        generator.SyntheticTrade(0, day - 2, day, True, False, _D("3")),
    )
    currency = CurrencyCode("JPY")
    run = judge._run(
        judge._by_exit(trades), range(0, 20), calendar, _D("100"), _D("0.02"), currency
    )
    assert run.final == _D("103.88")
    rows = {row.metric_id: row.value for row in judge._metric_rows(run, currency)}
    assert rows[MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK] == RatioValue(_D("0.02"))
    # 経路も決済ごとの点で下落を数える（同じ 2 件を 1 つの区間の経路に通す）。
    assert [value for _, value in run.points] == [_D("98"), _D("103.88")]


# --- 判定の入力の形 -----------------------------------------------------------------------


def test_units_carry_the_23_rows_with_the_judged_metrics_computed(
    standard: EvaluationStandardV5,
) -> None:
    found = judge_replicate(standard, STRONG, seed=1)
    outcome = found.outcome.variants.standard
    assert len(outcome.selections) == 5
    assert found.outcome.variants.standard.path.trade_count == found.record.validation_trades
    computed = {
        MetricId.ANNUALIZED_SHARPE_RATIO,
        MetricId.PROFIT_FACTOR,
        MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK,
        MetricId.NET_RETURN_RATE_CLOSED_OUT,
        MetricId.ANNUALIZED_DOWNSIDE_RATIO,
    }
    selection = outcome.selections[0]
    assert len(selection.inputs) == STRONG.trial_count
    record = found.record.as_row()
    assert record["scenario"] == "strong-edge"
    assert record["combined_verdict"] == SearchVerdict.MEETS_STANDARD.value
    # 単位の行は版 4 の 23 行で、判定に使う指標は値を持ち、他は入力が無い値なし（D31 の仮置き 12）。
    rows = _first_train_rows(standard)
    assert [row.metric_id for row in rows] == list(metric_ids_of(judge.METRIC_SET_VERSION))
    assert len(rows) == 23
    for row in rows:
        if row.metric_id in computed:
            assert isinstance(row.value, RatioValue)
        elif row.metric_id is MetricId.TRADE_COUNT:
            assert isinstance(row.value, CountValue)
            assert row.value.count > 0
        else:
            assert isinstance(row.value, Unavailable)


def _first_train_rows(standard: EvaluationStandardV5) -> tuple[MetricRecord, ...]:
    """fold 0 の試行 0 の選定の区間の単位の行（判定の関数に渡した入力を作り直して見る）。"""
    folds = generate_folds(standard.split)
    calendar = generator.SyntheticCalendar.of(standard.split.range)
    trials = generator.generate_trades(
        STRONG,
        calendar,
        boundaries=[
            moment
            for fold in folds
            for moment in (
                fold.train.start,
                fold.train.end,
                fold.validation.start,
                fold.validation.end,
            )
        ],
        change_point=None,
        rng=random.Random(1),
    )
    basis = standard.comparison_basis
    currency = CurrencyCode(basis.currency)
    run = judge._run(
        judge._by_exit(trials[0]),
        calendar.indices(folds[0].train),
        calendar,
        basis.initial_balance,
        basis.trial_risk_rate,
        currency,
    )
    return judge._metric_rows(run, currency)
