"""段を軽い形で実行する計画と、結果のファイル（D45 §20）。

最初の版の記録は人工の値で組み立てる（成績も snapshot も読まない）。fold 5 つで、カードが選んだ
試行は 0・0・1・なし・1。試行 0 と 1 は軸 `trend.period` だけが違い、段はその軸の部品を外す。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest

from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId, RunId
from odyssey_fx.common.money import Money
from odyssey_fx.common.refs import (
    CodeDigest,
    CompiledStrategyRef,
    ConfigDigest,
    EnvDigest,
    LockDigest,
)
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.adapters.fs_store import (
    experiment_directory,
    experiment_outcome_payload,
    read_experiment_outcome,
)
from odyssey_fx.evaluation.adapters.stage_artifact import (
    _payload,
    card_outcome_digest,
    read_stage_result,
    stage_result_path,
    write_stage_result,
)
from odyssey_fx.evaluation.domain.errors import ArtifactAlreadyExists
from odyssey_fx.evaluation.domain.experiment import ExperimentOutcome, ExperimentStatus
from odyssey_fx.evaluation.domain.metrics import MetricId, MetricUnavailableReason
from odyssey_fx.evaluation.domain.path import (
    PathEnd,
    PathSegmentEnd,
    PathSegmentKey,
    PathSegmentRow,
    PathSummary,
    path_metrics,
)
from odyssey_fx.evaluation.domain.research_policy import (
    PolicyCheck,
    check_evaluation_rule,
    check_preregistration,
    check_run_matches,
)
from odyssey_fx.evaluation.domain.search import (
    FoldSelection,
    ParameterAssignment,
    TrialPhase,
    TrialPlan,
    TrialRunRecord,
    TrialStatus,
    TrialUnitKey,
    VariantOutcome,
    build_search_outcome,
    trial_units,
)
from odyssey_fx.evaluation.domain.splits import Fold
from odyssey_fx.evaluation.domain.stage_run import (
    CARD_RERUN,
    OpenOpportunities,
    ProgramDigests,
    StageFoldResult,
    StagePlan,
    StageRefusal,
    StageRefusalReason,
    StageRow,
    StageRunResult,
    StageVariantPlan,
    StageVariantResult,
    plan_stage,
    stage_assignment,
)
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.evaluation.domain.trade_diagnostics import unavailable_trade_diagnostics
from odyssey_fx.evaluation.domain.variant import VARIANTS, Variant
from odyssey_fx.strategy.declarations.specs import FloatValue, IntValue
from tests.fixtures.evaluation.experiments import make_manifest
from tests.fixtures.evaluation.search_units import (
    evidence,
    judge,
    make_fold,
    metric_rows,
    path_summary,
    standard,
    train_unit,
    validation_unit,
)
from tests.fixtures.evaluation.traces import JPY

SELECTED: Final = (0, 0, 1, None, 1)
FOLDS: Final = tuple(make_fold(index) for index in range(len(SELECTED)))
DROPPED: Final = (("trend", "period"),)
MANIFEST: Final = make_manifest()
NAME: Final = MANIFEST.experiment_name
NET: Final = MetricId.NET_RETURN_RATE
SECOND: Final = StageRow(1)


def _trial(index: int, period: int, multiplier: float = 1.5) -> TrialPlan:
    return TrialPlan(
        trial_index=index,
        assignment=ParameterAssignment(
            (
                ("stop", "multiplier", FloatValue(multiplier)),
                ("trend", "period", IntValue(period)),
            )
        ),
        compiled_ref=CompiledStrategyRef(digest(f"compiled {index}")),
        compile_rejections=(),
        expected_config_digests=tuple(
            (unit, ConfigDigest(digest(f"config {unit}")))
            for unit in trial_units(len(SELECTED), index)
        ),
    )


TRIALS: Final = (_trial(0, 20), _trial(1, 50))


def _variant(
    variant: Variant,
    selected: Sequence[int | None] = SELECTED,
    end: PathEnd = PathEnd.COMPLETED,
) -> VariantOutcome:
    """fold ごとに `selected` の試行が選ばれた組の判定（選ばない fold は両方の試行が失敗）。"""
    rule = standard()
    folds = []
    for fold, chosen in zip(FOLDS, selected, strict=True):
        trains = [
            train_unit(index, status=TrialStatus.FAILED)
            if chosen is None
            else train_unit(index, {NET: Decimal("0.2" if index == chosen else "0.1")})
            for index in range(2)
        ]
        checked = None if chosen is None else validation_unit(chosen)
        folds.append(evidence(rule, fold, trains, checked))
    return judge(rule, folds, path_summary(len(FOLDS), end=end), variant=variant)


def _outcome(
    standard_side: VariantOutcome | None = None,
    candidate_side: VariantOutcome | None = None,
    execution: int = 1,
) -> ExperimentOutcome:
    return ExperimentOutcome(
        experiment_id=MANIFEST.experiment_id,
        status=ExperimentStatus.COMPLETED,
        expected_run_id=None,
        code_digest=CodeDigest(digest("code")),
        lock_digest=LockDigest(digest("lock")),
        env_digest=EnvDigest(digest("env")),
        git_commit="0" * 40,
        git_dirty=False,
        run_id=None,
        run_status=None,
        run_reused=None,
        run_evaluation_id=None,
        evaluation_status=None,
        result_digest=None,
        outcome_checks=(check_preregistration(MANIFEST.experiment_id.hex, None),),
        failed_checks=(),
        search=build_search_outcome(
            standard_side or _variant(Variant.STANDARD),
            candidate_side or _variant(Variant.CANDIDATE),
            execution,
        ),
    )


def _recorded(outcome: ExperimentOutcome) -> dict[Variant, dict[int, FoldSelection]]:
    assert outcome.search is not None
    return {
        variant: {item.fold_index: item for item in side.selections}
        for variant, side in outcome.search.variants.items()
    }


def _plan(outcome: ExperimentOutcome, **changed: Any) -> StagePlan | StageRefusal:
    given: dict[str, Any] = {
        "recorded": _recorded(outcome),
        "folds": FOLDS,
        "trials": TRIALS,
        "dropped_axes": DROPPED,
    }
    return plan_stage(outcome, **(given | changed))


def _good_plan() -> StagePlan:
    plan = _plan(_outcome())
    assert isinstance(plan, StagePlan), plan
    return plan


# --- 計画 -----------------------------------------------------------------------------------


def test_the_stage_uses_the_trials_and_the_segments_of_the_card() -> None:
    plan = _good_plan()
    assert [item.variant for item in plan.variants] == list(VARIANTS)
    for item in plan.variants:
        assert item.selected == SELECTED
        assert item.rested_folds == (3,)
        assert item.validations == tuple(
            (index, trial, FOLDS[index].validation)
            for index, trial in enumerate(SELECTED)
            if trial is not None
        )
        # 軸を外すと試行 0 と 1 は同じ設定になるが、区切りはカードの番号のまま（決定 B2-4）。
        # 休んだ fold は単独の区間で、前後はつながらない（決定 B2-19）。
        assert [(part.fold_indices, part.trial_index) for part in item.segments] == [
            ((0, 1), 0),
            ((2,), 1),
            ((3,), None),
            ((4,), 1),
        ]
        first, second = (values for _, values in item.assignments)
        assert first == second == ParameterAssignment((("stop", "multiplier", FloatValue(1.5)),))


def test_a_rerun_of_the_card_keeps_every_axis() -> None:
    plan = _plan(_outcome(), dropped_axes=())
    assert isinstance(plan, StagePlan)
    assert plan.variants[0].assignments == tuple(
        (trial.trial_index, trial.assignment) for trial in TRIALS
    )


def test_an_axis_the_card_does_not_have_is_a_structural_error() -> None:
    with pytest.raises(KernelValueError, match="外した軸"):
        stage_assignment(TRIALS[0].assignment, [("trend", "other")])


def test_only_the_variants_the_card_ran_are_run() -> None:
    """標準の組だけの版（高速化の第3段の後の記録の形）なら、段も標準の組だけ（決定 B2-2）。"""
    side = _variant(Variant.STANDARD)
    only = SimpleNamespace(
        status=ExperimentStatus.COMPLETED,
        search=SimpleNamespace(variants=SimpleNamespace(items=lambda: ((Variant.STANDARD, side),))),
    )
    recorded = {Variant.STANDARD: {item.fold_index: item for item in side.selections}}
    plan = plan_stage(only, recorded, FOLDS, TRIALS, DROPPED)  # type: ignore[arg-type]
    assert isinstance(plan, StagePlan)
    assert [item.variant for item in plan.variants] == [Variant.STANDARD]


def test_a_card_whose_path_stopped_has_no_stage() -> None:
    stopped = _outcome(candidate_side=_variant(Variant.CANDIDATE, end=PathEnd.INCOMPLETE))
    refused = _plan(stopped)
    assert isinstance(refused, StageRefusal)
    assert refused.reason is StageRefusalReason.CARD_PATH_NOT_FINISHED
    rejected = SimpleNamespace(status=ExperimentStatus.REJECTED_BY_POLICY, search=None)
    again = plan_stage(rejected, {}, FOLDS, TRIALS, DROPPED)  # type: ignore[arg-type]
    assert isinstance(again, StageRefusal)
    assert again.reason is StageRefusalReason.CARD_PATH_NOT_FINISHED


def test_a_card_that_failed_the_post_run_check_is_refused_with_its_own_reason() -> None:
    """経路が終わっていても「出せない」。経路も途中で止まっていれば、理由は経路の方。"""
    failed: dict[str, Any] = {
        "status": ExperimentStatus.FAILED_POST_RUN_CHECK,
        "failed_checks": (PolicyCheck.RUN_MATCHES_PREREGISTRATION,),
    }
    refused = _plan(replace(_outcome(), **failed))
    assert isinstance(refused, StageRefusal)
    assert refused.reason is StageRefusalReason.CARD_POST_RUN_CHECK_FAILED
    assert "事後検査が不合格" in refused.detail
    stopped = _outcome(candidate_side=_variant(Variant.CANDIDATE, end=PathEnd.INCOMPLETE))
    both = _plan(replace(stopped, **failed))
    assert isinstance(both, StageRefusal)
    assert both.reason is StageRefusalReason.CARD_PATH_NOT_FINISHED


def test_a_card_that_lost_its_capital_still_has_stages() -> None:
    """資金を失って途中で終わった経路は終端している。段は自分の経路を実行する。"""
    lost = _outcome(standard_side=_variant(Variant.STANDARD, end=PathEnd.CAPITAL_LOST))
    assert isinstance(_plan(lost), StagePlan)


def test_the_two_records_of_the_selection_must_agree() -> None:
    outcome = _outcome()
    other = _recorded(_outcome(_variant(Variant.STANDARD, (0, 1, 1, None, 1))))
    short = _recorded(outcome)
    del short[Variant.CANDIDATE][4]
    for recorded in (other, short, {}):
        refused = _plan(outcome, recorded=recorded)
        assert isinstance(refused, StageRefusal)
        assert refused.reason is StageRefusalReason.SELECTION_RECORDS_DIFFER


def test_a_version_that_selected_nothing_has_no_stage() -> None:
    nothing = (None,) * len(FOLDS)
    empty = _outcome(_variant(Variant.STANDARD, nothing), _variant(Variant.CANDIDATE, nothing))
    refused = _plan(empty)
    assert isinstance(refused, StageRefusal)
    assert refused.reason is StageRefusalReason.NOTHING_SELECTED
    # 片方の組だけが何も選べなかった版は実行する（その組は全部の期間を休む）。
    one = _plan(_outcome(candidate_side=_variant(Variant.CANDIDATE, nothing)))
    assert isinstance(one, StagePlan)
    assert one.variants[1].validations == ()


def test_a_period_from_2024_is_a_structural_error() -> None:
    def fold(index: int, start: str, middle: str, end: str) -> Fold:
        begin, cut, stop = (UtcTime.parse(f"{day}T00:00:00Z") for day in (start, middle, end))
        return Fold(index, Interval(begin, cut), Interval(cut, stop))

    side = _variant(Variant.STANDARD)
    folds = [
        fold(index, "2018-01-01", f"{2020 + index}-01-01", f"{2021 + index}-01-01")
        for index in range(len(FOLDS))
    ]
    assert folds[-1].validation.end == UtcTime.parse("2025-01-01T00:00:00Z")
    outcome = _outcome(side)
    with pytest.raises(KernelValueError, match="2024-01-01"):
        _plan(outcome, folds=folds)


def test_the_program_the_lock_and_the_environment_are_compared() -> None:
    first = ProgramDigests.of_outcome(_outcome())
    assert first.differences(first) == ()
    other = replace(first, env=EnvDigest(digest("aws")), code=CodeDigest(digest("later")))
    assert first.differences(other) == ("code", "env")


@pytest.mark.parametrize("number", [-1, 3, True, "0"])
def test_a_stage_number_is_zero_to_two(number: Any) -> None:
    with pytest.raises(KernelValueError):
        StageRow(number)


# --- 結果のファイル ---------------------------------------------------------------------------


def _checks(run_id: RunId) -> tuple[Any, ...]:
    same = digest("config").hex
    return (
        check_run_matches(
            expected_config_digest_hex=same,
            expected_run_id_hex=run_id.hex,
            observed_config_digest_hex=same,
            observed_run_id_hex=run_id.hex,
        ),
        check_evaluation_rule(4, 4),
    )


def _variant_result(plan: StageVariantPlan) -> StageVariantResult:
    money = Money(Decimal("1000000"), JPY)
    folds = []
    for index, trial in enumerate(plan.selected):
        if trial is None:
            folds.append(StageFoldResult(index, None, None, (), None))
            continue
        run_id = RunId(digest(f"unit {plan.variant.value} {index}"))
        record = TrialRunRecord(
            experiment_id=MANIFEST.experiment_id,
            unit=TrialUnitKey(plan.variant, index, TrialPhase.VALIDATION, trial),
            status=TrialStatus.COMPLETED,
            expected_run_id=run_id,
            run_id=run_id,
            run_status=RunStatus.COMPLETED,
            run_reused=False,
            run_evaluation_id=digest("evaluation"),
            evaluation_status=EvaluationStatus.COMPLETED,
            result_digest=digest("result"),
            outcome_checks=_checks(run_id),
        )
        # 値の種類の全部と、値なしを 1 件含む。
        rows = metric_rows({NET: MetricUnavailableReason.UNDEFINED_DENOMINATOR})
        folds.append(StageFoldResult(index, trial, record, rows, OpenOpportunities(index, 1)))
    ends, rows_of_path = [], []
    for part in plan.segments:
        run = None
        if part.trial_index is not None:
            run = RunId(digest(f"segment {plan.variant.value} {part.segment_index}"))
            ends.append(
                PathSegmentEnd(
                    experiment_id=MANIFEST.experiment_id,
                    key=PathSegmentKey(plan.variant, part.segment_index),
                    expected_run_id=run,
                    run_id=run,
                    run_status=RunStatus.COMPLETED,
                    run_reused=False,
                    run_evaluation_id=digest("evaluation"),
                    evaluation_status=EvaluationStatus.COMPLETED,
                    result_digest=digest("result"),
                    final_balance=money,
                    final_equity=money,
                    settlement_lines=(),
                    settled_equity=money,
                    trade_count=0,
                    outcome_checks=_checks(run),
                )
            )
        rows_of_path.append(
            PathSegmentRow(
                segment_index=part.segment_index,
                fold_indices=part.fold_indices,
                trial_index=part.trial_index,
                interval=part.interval,
                initial_balance=money,
                end_balance=money,
                carried_boundaries=part.carried_boundaries,
                settlement_count=0,
                settlement_cost=None,
                trade_count=None if run is None else 0,
                run_id=run,
                run_reused=None if run is None else False,
            )
        )
    path = PathSummary(
        segments=tuple(rows_of_path),
        end=PathEnd.COMPLETED,
        end_segment=None,
        end_reason=None,
        metrics=path_metrics(money, [money.amount], money),
        trade_count=0,
        final_balance=money,
    )
    return StageVariantResult(
        plan.variant,
        tuple(folds),
        tuple(ends),
        tuple(OpenOpportunities(0, 1) for _ in ends),
        path,
        unavailable_trade_diagnostics(variant=plan.variant, reason="人工の理由"),
        Decimal("-0.25"),
    )


def _result(directory: Path, row: StageRow = SECOND) -> StageRunResult:
    return StageRunResult(
        experiment_id=MANIFEST.experiment_id,
        card_outcome=card_outcome_digest(directory),
        row=row,
        strategy_digest=digest("stage strategy"),
        program=ProgramDigests.of_outcome(_outcome()),
        variants=tuple(_variant_result(item) for item in _good_plan().variants),
    )


def _write_card(root: Path, execution: int = 1) -> Path:
    """最初の版の結末の記録とレポート（人工）を置く。"""
    directory = experiment_directory(root, NAME, 1)
    directory.mkdir(parents=True, exist_ok=True)
    text = json.dumps(experiment_outcome_payload(_outcome(execution=execution)))
    (directory / "experiment_outcome.json").write_text(text, encoding="utf-8")
    (directory / "report.md").write_text("架空のレポート\n", encoding="utf-8")
    return directory


def test_a_result_is_read_back_and_the_card_records_do_not_change(tmp_path: Path) -> None:
    directory = _write_card(tmp_path)
    before = {path: path.read_bytes() for path in directory.iterdir()}
    results = [_result(directory, row) for row in (StageRow(0), StageRow(1), CARD_RERUN)]
    paths = [write_stage_result(tmp_path, NAME, item) for item in results]
    assert [path.parent.name for path in paths] == ["stage0", "stage1", "card_rerun"]
    assert [read_stage_result(directory, item.row) for item in results] == results
    assert read_stage_result(directory, StageRow(2)) is None
    # 最初の版の記録は 1 バイトも変わらず、今までどおり読める。
    assert {path: path.read_bytes() for path in before} == before
    assert read_experiment_outcome(directory) == _outcome()


def test_a_result_is_never_overwritten(tmp_path: Path) -> None:
    directory = _write_card(tmp_path)
    path = write_stage_result(tmp_path, NAME, _result(directory))
    body = path.read_bytes()
    with pytest.raises(ArtifactAlreadyExists):
        write_stage_result(tmp_path, NAME, _result(directory))
    assert path.read_bytes() == body


def test_a_rerun_of_the_card_leaves_the_old_result_unused(tmp_path: Path) -> None:
    directory = _write_card(tmp_path)
    old = _result(directory)
    kept = write_stage_result(tmp_path, NAME, old)
    _write_card(tmp_path, execution=2)
    assert read_stage_result(directory, old.row) is None
    with pytest.raises(KernelValueError, match="今の最初の版"):
        write_stage_result(tmp_path, NAME, old)
    fresh = _result(directory)
    write_stage_result(tmp_path, NAME, fresh)
    assert read_stage_result(directory, old.row) == fresh
    assert kept.is_file()


def _other_experiment(result: StageRunResult) -> StageRunResult:
    """同じ結末の記録のハッシュ値を持つ、別の実験の結果（中の run の記録も別の実験の物）。"""
    other = ExperimentId(digest("another experiment"))

    def moved(side: StageVariantResult) -> StageVariantResult:
        folds = tuple(
            fold if fold.run is None else replace(fold, run=replace(fold.run, experiment_id=other))
            for fold in side.folds
        )
        segments = tuple(replace(item, experiment_id=other) for item in side.segments)
        return replace(side, folds=folds, segments=segments)

    variants = tuple(moved(side) for side in result.variants)
    return replace(result, experiment_id=other, variants=variants)


def _other_selection(result: StageRunResult) -> StageRunResult:
    """最初の版と違う試行を選んだ計画から作った結果。"""
    chosen = (0, 0, 0, None, 1)
    plan = _plan(_outcome(_variant(Variant.STANDARD, chosen), _variant(Variant.CANDIDATE, chosen)))
    assert isinstance(plan, StagePlan)
    return replace(result, variants=tuple(_variant_result(item) for item in plan.variants))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_other_experiment, "段の結果は実験"),
        (_other_selection, "試行の番号が、最初の版と違う"),
        (lambda result: replace(result, variants=result.variants[:1]), "段の結果の組か"),
    ],
    ids=["experiment", "selection", "variants"],
)
def test_a_result_of_another_card_is_neither_written_nor_read(
    tmp_path: Path, change: Callable[[StageRunResult], StageRunResult], message: str
) -> None:
    directory = _write_card(tmp_path)
    right = _result(directory)
    wrong = change(right)
    with pytest.raises(KernelValueError, match=message):
        write_stage_result(tmp_path, NAME, wrong)
    # 断ったときは何も残さないので、正しい結果は後から書ける。
    assert not (directory / "stages").exists()
    path = write_stage_result(tmp_path, NAME, right)
    assert read_stage_result(directory, right.row) == right
    # 書く側を通らずに置かれた物も、読み出しで断る。
    path.write_text(json.dumps(_payload(wrong)), encoding="utf-8")
    with pytest.raises(KernelValueError, match=message):
        read_stage_result(directory, right.row)


def test_an_edited_or_misplaced_result_is_not_read(tmp_path: Path) -> None:
    directory = _write_card(tmp_path)
    path = write_stage_result(tmp_path, NAME, _result(directory))
    payload = json.loads(path.read_text(encoding="utf-8"))
    edits: list[dict[str, Any]] = [
        payload | {"schema_version": 1},
        payload | {"schema_version": 3},
        payload | {"extra": 1},
        payload | {"stage": 2},
        payload | {"variants": {"candidate": payload["variants"]["candidate"]}},
    ]
    for edited in edits:
        path.write_text(json.dumps(edited), encoding="utf-8")
        with pytest.raises(KernelValueError):
            read_stage_result(directory, StageRow(1))
    # 十進数の別の書き方（同じ値）も、保存した形と違うので読まない。
    path.write_text(json.dumps(payload).replace('"1e-1"', '"0.1"'), encoding="utf-8")
    with pytest.raises(KernelValueError, match="form it was saved in"):
        read_stage_result(directory, StageRow(1))


def _first_schema(result: StageRunResult) -> StageRunResult:
    """書式の番号 1 の結果（経路の年率化下側偏差比率が無い）。"""
    sides = tuple(replace(side, path_downside_ratio=None) for side in result.variants)
    return replace(result, variants=sides)


def test_a_result_of_the_first_schema_is_read_but_not_written(tmp_path: Path) -> None:
    """段は最初の版と同じコミットで実行するので、古いコミットの段は番号 1 で書かれる（D45 §21）。"""
    directory = _write_card(tmp_path)
    now = _result(directory)
    old = _first_schema(now)
    with pytest.raises(KernelValueError, match="新しく書かない"):
        write_stage_result(tmp_path, NAME, old)
    payload = _payload(old)
    assert payload["schema_version"] == 1 and _payload(now)["schema_version"] == 2
    assert all("path_downside_ratio" not in side for side in payload["variants"].values())
    path = stage_result_path(directory, old.row, old.card_outcome)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert read_stage_result(directory, old.row) == old
    with pytest.raises(KernelValueError, match="全部の組"):
        replace(now, variants=(old.variants[0], now.variants[1]))


def test_a_missing_ratio_keeps_its_reason(tmp_path: Path) -> None:
    directory = _write_card(tmp_path)
    reason = MetricUnavailableReason.UNDEFINED_DENOMINATOR.value
    result = _result(directory)
    sides = tuple(replace(side, path_downside_ratio=reason) for side in result.variants)
    write_stage_result(tmp_path, NAME, replace(result, variants=sides))
    found = read_stage_result(directory, result.row)
    assert found is not None and found.variants[0].path_downside_ratio == reason


def test_a_result_is_not_written_through_a_link(tmp_path: Path) -> None:
    directory = _write_card(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (directory / "stages").symlink_to(elsewhere)
    result = _result(directory)
    with pytest.raises(ArtifactAlreadyExists):
        write_stage_result(tmp_path, NAME, result)
    assert list(elsewhere.iterdir()) == []
    assert not stage_result_path(directory, result.row, result.card_outcome).exists()


def test_the_result_must_match_its_own_records(tmp_path: Path) -> None:
    result = _result(_write_card(tmp_path))
    side = result.variants[0]
    with pytest.raises(KernelValueError, match="終端の記録"):
        replace(side, segments=side.segments[1:])
    with pytest.raises(KernelValueError, match="並びが区間と違う"):
        replace(side, segment_open_opportunities=side.segment_open_opportunities[1:])
    with pytest.raises(KernelValueError, match="取引の診断"):
        replace(side, trade_diagnostics=result.variants[1].trade_diagnostics)
    with pytest.raises(KernelValueError, match="完了した run だけ"):
        replace(side.folds[0], open_opportunities=None)
    with pytest.raises(KernelValueError, match="run のある期間だけ"):
        replace(side.folds[3], open_opportunities=OpenOpportunities(0, 0))
    with pytest.raises(KernelValueError, match="試行の番号"):
        replace(side, folds=(*side.folds[:2], replace_trial(side.folds[2]), *side.folds[3:]))
    with pytest.raises(KernelValueError, match="別の組"):
        replace(side, folds=result.variants[1].folds)
    with pytest.raises(KernelValueError, match="標準の組だけか"):
        replace(result, variants=result.variants[1:])
    with pytest.raises(KernelValueError, match="評価が完了した"):
        replace(side.folds[0], metrics=())


def test_a_result_whose_calculation_failed_says_so(tmp_path: Path) -> None:
    """検証か経路の計算が失敗した結果は、比べに使えない理由を持つ（値は入れない）。"""
    result = _result(_write_card(tmp_path))
    assert result.failure is None
    side = result.variants[0]
    fold = side.folds[0]
    assert fold.run is not None
    failed = replace(
        fold,
        run=replace(
            fold.run,
            run_status=RunStatus.FAILED_DATA_ERROR,
            evaluation_status=EvaluationStatus.REJECTED,
        ),
        metrics=(),
        open_opportunities=None,
    )
    changed = replace(side, folds=(failed, *side.folds[1:]))
    found = replace(result, variants=(changed, result.variants[1])).failure
    assert found is not None and "期間 0 の検証の計算が失敗した" in found


def replace_trial(fold: StageFoldResult) -> StageFoldResult:
    """fold の試行の番号だけを 0 に替えた結果。"""
    assert fold.run is not None
    run = replace(fold.run, unit=replace(fold.run.unit, trial_index=0))
    return replace(fold, trial_index=0, run=run)
