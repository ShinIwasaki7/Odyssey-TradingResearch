"""保存役（`evaluation/adapters/fs_store.py`）の記録の型ごとの往復の固定。

D35 §4.3 の PR 1-4 の「やること」の 1・1b。

リファクタリング（D35 の段階 2・3）の前後で、保存役が書く記録のバイト列と、読み戻した値が変わらない
ことを守る。型ごとに次の 3 つを確かめる。

1. 人工の値を保存役の書き口で書いたバイト列が、期待値のファイル
   （`tests/golden/records/expected/<名前>`）とバイト列で同じ（JSON の項目の並びも含む）。
2. 保存役の読み口で読み戻した値が、書いた値と同じ。
3. 読み戻した値を別の保存先へもう一度書いたバイト列が、1 と同じ。

対象の型（書き口 → 読み口）は `CASES` の表のとおり。探索の記録の読み戻しの部品（付録 A の EVAL-01 の
D）が読む型を、記録票・結末記録・単位の記録・選定記録・経路の区間の記録・局面の成果物・束縛の記録・
試行台帳の行の単位で固定する。研究ポリシーの第 6 版の比較の前提（`PerSymbolComparisonBasisV6`。
付録 A の SWAP-5 の (i)）は、第 6 版の形の評価基準を持つ探索の記録票の場面で固定する。

値はすべて人工で、実データ・成績・2024 年以降の市場の値を持たない。現在時刻・乱数・絶対パスに依存
しない（書いた記録は保存先の絶対パスを含まない。`test_the_bytes_do_not_depend_on_the_place` で
確かめる）。
コードの指紋は記録に入るが、人工の固定の値（`digest("code")` など）を渡すので、`src/` を変えても
期待値は変わらない。

期待値を作り直すときは、作り直す理由を PR 本文に書く（D35 §4.3 の共通の規則「既存の固定値を書き換え
ない」）。
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.backtest.domain.policies import RunEndMode
from odyssey_fx.backtest.trace.result import HypotheticalCloseLine, RunStatus
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId, PositionId, RunId, SnapshotId
from odyssey_fx.common.money import Money, Price, Quantity, decimal_from_str
from odyssey_fx.common.refs import (
    CodeDigest,
    CompiledStrategyRef,
    ConfigDigest,
    EnvDigest,
    LockDigest,
)
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.adapters.fs_store import (
    EXPERIMENT_MANIFEST_FILE,
    EXPERIMENT_OUTCOME_FILE,
    LEDGER_BINDING_FILE,
    TRIAL_LEDGER_PATH,
    FileSystemExperimentStore,
    append_trial_ledger_file,
    experiment_outcome_from_payload,
    experiment_outcome_payload,
    read_experiment_manifest,
    read_experiment_outcome,
    read_ledger_binding,
    read_path_records,
    read_regime_report,
    read_selections,
    read_trial_ledger_file,
    read_unit_records,
    regimes_name,
    search_directory,
    variant_directory,
)
from odyssey_fx.evaluation.application.ports import TrialLedgerContents
from odyssey_fx.evaluation.application.regimes import path_regime_report
from odyssey_fx.evaluation.domain.experiment import (
    ExperimentManifest,
    ExperimentOutcome,
    ExperimentStatus,
    RegimeDigest,
    experiment_id_of,
)
from odyssey_fx.evaluation.domain.metrics import MetricId
from odyssey_fx.evaluation.domain.path import (
    PathEnd,
    PathSegmentEnd,
    PathSegmentKey,
    PathSegmentRow,
    PathSegmentStart,
    PathSummary,
    path_metrics,
)
from odyssey_fx.evaluation.domain.policy_basis import PerSymbolComparisonBasisV6, SwapBasis
from odyssey_fx.evaluation.domain.regimes import (
    RegimeDirectionRule,
    RegimeLabel,
    RegimeLabelAt,
    RegimeReport,
    RegimeReportStatus,
    RegimeRole,
    RegimeSpec,
    RegimeTimeframe,
    RegimeVolatilityRule,
)
from odyssey_fx.evaluation.domain.research_policy import (
    check_evaluation_rule,
    check_preregistration,
    check_run_matches,
    check_trial_count,
)
from odyssey_fx.evaluation.domain.search import (
    EvaluationStandard,
    FoldSelection,
    ParameterAxis,
    ScreeningLedgerResult,
    SearchOutcome,
    SearchPlan,
    SearchPlanKind,
    SearchVerdict,
    StageLedgerResult,
    StandardPurpose,
    TrialLedgerBinding,
    TrialLedgerEntry,
    TrialLedgerEntryV5,
    TrialLedgerLine,
    TrialPhase,
    TrialPlan,
    TrialRunRecord,
    TrialStartRecord,
    TrialStatus,
    TrialUnitKey,
    VariantOutcome,
    build_search_outcome,
    compile_rejections_of,
    enumerate_assignments,
    finished_screening_entry,
    finished_stage_entry,
    select_trial,
    trial_units,
)
from odyssey_fx.evaluation.domain.splits import split_spec_of
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.evaluation.domain.variant import Paired, Variant
from odyssey_fx.marketdata.domain.bar import Bar, Provenance, ProvenanceKind
from odyssey_fx.strategy.compiler.compiled import (
    CompileError,
    CompileRejection,
    DeclarationLocation,
)
from odyssey_fx.strategy.declarations.specs import IntValue
from tests.fixtures.evaluation import trial_ledger
from tests.fixtures.evaluation.experiments import EXPERIMENT_VALUES, Workbench, make_manifest
from tests.fixtures.evaluation.loss_side_units import loss_side, v5_path, v5_standard
from tests.fixtures.evaluation.search_units import (
    evidence,
    judge,
    make_fold,
    standard,
    train_unit,
    validation_unit,
)
from tests.fixtures.evaluation.traces import CALENDAR, JPY, RUN_INTERVAL, repository_for
from tests.fixtures.synthetic import market

#: 期待値の保存先のフォルダ（PR 1-1・1-3 と同じく
#: `tests/golden/<領域>/expected/`。本 PR の仮置き）。
GOLDEN: Final = Path(__file__).resolve().parents[2] / "golden" / "records" / "expected"

_NET: Final = MetricId.NET_RETURN_RATE
_D = Decimal


# --- 人工の値 -----------------------------------------------------------------------------


def _single_manifest() -> ExperimentManifest:
    """単一実行の実験の記録票（`tests/fixtures/evaluation/experiments.make_manifest` のまま）。"""
    return make_manifest()


_PLAN: Final = SearchPlan(
    kind=SearchPlanKind.GRID,
    axes=(
        ParameterAxis(
            instance_id="ema", parameter="period", values=(IntValue(10), IntValue(20), IntValue(40))
        ),
    ),
    max_trials=3,
)


def _trials(folds: int) -> tuple[TrialPlan, ...]:
    """3 試行（試行 0・1 はコンパイルが通り、試行 2 はコンパイル拒否。予測の設定のダイジェストは
    単位ごとの人工の値）。"""
    rejection = CompileError(
        check_id="C12",
        rejection=CompileRejection.PARAMETER_INVALID,
        location=DeclarationLocation(instance_id="ema", field_path="parameters"),
        message="window_bars >= 2 * period",
    )
    return tuple(
        TrialPlan(
            trial_index=index,
            assignment=assignment,
            compiled_ref=None if index == 2 else CompiledStrategyRef(digest(f"compiled {index}")),
            compile_rejections=compile_rejections_of((rejection,)) if index == 2 else (),
            expected_config_digests=()
            if index == 2
            else tuple(
                (unit, ConfigDigest(digest(f"config {unit}"))) for unit in trial_units(folds, index)
            ),
        )
        for index, assignment in enumerate(enumerate_assignments(_PLAN))
    )


def _search_manifest(rule: EvaluationStandard, name: str) -> ExperimentManifest:
    """探索の実験の記録票（評価基準 `rule` を持つ。`test_search_manifest.py` と同じ組み立て）。"""
    single = make_manifest()
    partitions = single.allowed_partitions
    assert not isinstance(partitions, Paired)
    split = split_spec_of(rule.split)
    draft = replace(
        single,
        experiment_name=name,
        search_plan=_PLAN,
        split=split,
        compiled_ref=None,
        expected_config_digest=None,
        evaluation_standard=rule,
        final_holdout=None,
        trials=_trials(len(split.folds)),
        pre_run_checks=(*single.pre_run_checks, check_trial_count(3, 100)),
        snapshot_id=Paired(
            standard=SnapshotId(digest("standard snapshot")),
            candidate=SnapshotId(digest("candidate snapshot")),
        ),
        allowed_partitions=Paired(standard=partitions, candidate=partitions),
    )
    values = {
        **EXPERIMENT_VALUES,
        "id": name,
        "search_plan": {
            "kind": "GRID",
            "max_trials": 3,
            "axes": [{"instance": "ema", "parameter": "period", "values": [10, 20, 40]}],
        },
        "split": "STANDARD",
        "final_holdout": "NONE",
    }
    return replace(draft, experiment_id=experiment_id_of(draft, values))


def _v3_search_manifest() -> ExperimentManifest:
    """研究ポリシーの版 3 の形の評価基準（前提の記録 `PolicyBasis`・比較の前提の固定）。"""
    return _search_manifest(standard(purpose=StandardPurpose.MECHANISM_CHECK), "search_v3")


def _v6_rule() -> EvaluationStandard:
    """第 6 版の形の評価基準（版 5 の形に、比較の前提の第 6 版の型を当てたもの。SWAP-5 の (i)）。"""
    rule = v5_standard()
    fields = {
        field.name: getattr(rule.comparison_basis, field.name)
        for field in dataclasses.fields(rule.comparison_basis)
    }
    return replace(
        rule,
        comparison_basis=PerSymbolComparisonBasisV6(
            **fields,
            swap=SwapBasis(
                version_id="4" * 64, research_part_digest="5" * 64, early_period_method="R"
            ),
        ),
    )


def _v6_search_manifest() -> ExperimentManifest:
    return _search_manifest(_v6_rule(), "search_v6")


def _single_outcome() -> ExperimentOutcome:
    """単一実行の実験の結末記録（`RunExperiment` を偽物のポートで通した本物の値）。"""
    bench = Workbench()
    outcome = bench.use_case.execute(bench.prepared(make_manifest()))
    assert isinstance(outcome, ExperimentOutcome), outcome
    return outcome


def _trains() -> list[object]:
    """3 試行の選定区間の単位（試行 1 の純収益率が最も高く選ばれる）。"""
    rates = {0: "0.05", 1: "0.20", 2: "0.10"}
    return [train_unit(index, {_NET: _D(rates[index])}) for index in range(3)]


def _v5_judged(variant: Variant, final: str) -> VariantOutcome:
    """版 5 の形の組の判定（条件ごとの結果の 5 種と経路の取引の要約を持つ。`final` は経路の終わりの
    残高）。"""
    rule = v5_standard()
    trains = _trains()
    trains[2] = train_unit(2, status=TrialStatus.FAILED)
    folds = [
        evidence(rule, make_fold(index), trains, validation_unit(1))  # type: ignore[arg-type]
        for index in range(2)
    ]
    path = v5_path(2, final=final, series=("1000000", final))
    return judge(rule, folds, path, variant=variant, loss_side=loss_side())


def _search_outcome(manifest: ExperimentManifest, search: SearchOutcome) -> ExperimentOutcome:
    """探索の実験の結末記録（版 5 の形の判定と、組ごとの局面の成果物のダイジェスト）。"""
    return ExperimentOutcome(
        experiment_id=manifest.experiment_id,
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
        outcome_checks=(check_preregistration(manifest.experiment_id.hex, None),),
        failed_checks=(),
        search=search,
        regimes=tuple(
            RegimeDigest(variant=variant, digest=digest(f"regimes {variant.value}"))
            for variant, _ in search.variants.items()
        ),
    )


def _both_variants_outcome() -> ExperimentOutcome:
    """両組とも「満たす」の版の結末記録。"""
    judged, candidate = (_v5_judged(variant, "1050000") for variant in Variant)
    return _search_outcome(_v6_search_manifest(), build_search_outcome(judged, candidate, 1))


def _standard_only_outcome() -> ExperimentOutcome:
    """標準の組が「満たさない」ので、候補の組を実行していない版の結末記録（D68 §3.3）。"""
    standard_alone = _v5_judged(Variant.STANDARD, "950000")
    return _search_outcome(_v6_search_manifest(), build_search_outcome(standard_alone, None, 1))


_EXPERIMENT: Final = ExperimentId(digest("experiment search_v3"))
_UNIT: Final = TrialUnitKey(
    variant=Variant.CANDIDATE, fold_index=1, phase=TrialPhase.VALIDATION, trial_index=2
)
_RUN: Final = RunId(digest("run unit"))


def _unit_checks(run_id: RunId, *, run_matches: bool = True) -> tuple[object, ...]:
    """単位の事後検査 P4・P5 の 2 件（P4 は合格と不合格の両方の形を作れる）。"""
    return (
        check_run_matches(
            expected_config_digest_hex=digest("config").hex,
            expected_run_id_hex=run_id.hex,
            observed_config_digest_hex=digest("config").hex,
            observed_run_id_hex=run_id.hex if run_matches else digest("other run").hex,
        ),
        check_evaluation_rule(4, 4),
    )


def _start_record() -> TrialStartRecord:
    return TrialStartRecord(experiment_id=_EXPERIMENT, unit=_UNIT, expected_run_id=_RUN)


def _run_record() -> TrialRunRecord:
    """試行記録（事後検査 P4 が不合格の形。検査の詳細ごと残る）。"""
    return TrialRunRecord(
        experiment_id=_EXPERIMENT,
        unit=_UNIT,
        status=TrialStatus.COMPLETED,
        expected_run_id=_RUN,
        run_id=_RUN,
        run_status=RunStatus.COMPLETED,
        run_reused=True,
        run_evaluation_id=digest("evaluation unit"),
        evaluation_status=EvaluationStatus.COMPLETED,
        result_digest=digest("result unit"),
        outcome_checks=_unit_checks(_RUN, run_matches=False),  # type: ignore[arg-type]
    )


def _selection() -> FoldSelection:
    """fold 1 の選定記録（失敗した試行を含む 3 試行から選ぶ）。"""
    trains = _trains()
    trains[2] = train_unit(2, status=TrialStatus.FAILED)
    rule = standard()
    units = [replace(unit, fold_index=1) for unit in trains]  # type: ignore[type-var]
    return select_trial(1, rule.selection, units)  # type: ignore[arg-type]


_SEGMENT: Final = PathSegmentKey(variant=Variant.STANDARD, segment_index=1)
_INITIAL: Final = Money(decimal_from_str("1000000"), JPY)


def _segment_start() -> PathSegmentStart:
    return PathSegmentStart(
        experiment_id=_EXPERIMENT,
        key=_SEGMENT,
        fold_indices=(1, 2),
        trial_index=1,
        compiled_ref=CompiledStrategyRef(digest("compiled 1")),
        interval=Interval(start=make_fold(1).validation.start, end=make_fold(2).validation.end),
        initial_balance=_INITIAL,
        run_end=RunEndMode.CLOSE_ALL,
        config_digest=ConfigDigest(digest("config segment")),
        expected_run_id=_RUN,
    )


#: 区間の終わりに仮に閉じた残存建玉の仮決済の損益（人工。決済の費用を引いた後）。
_SETTLED: Final = Money(decimal_from_str("-5000"), JPY)


def _close_line(position: int) -> HypotheticalCloseLine:
    return HypotheticalCloseLine(
        position_id=PositionId(seq=position),
        side=OrderSide.BUY,
        quantity=Quantity(decimal_from_str("30000")),
        reference_bid=Price(decimal_from_str("150.80")),
        exit_price=Price(decimal_from_str("150.79")),
        commission=Money(decimal_from_str("30"), JPY),
        slippage=Money(decimal_from_str("300"), JPY),
        profit=_SETTLED,
    )


#: 区間の終わりの費用を引いた後の資産（人工）。
_SETTLED_EQUITY: Final = Money(decimal_from_str("1012345.5"), JPY)


def _segment_end(
    key: PathSegmentKey = _SEGMENT,
    run_id: RunId = _RUN,
    settled: Money = _SETTLED_EQUITY,
) -> PathSegmentEnd:
    """区間の終端の記録（仮決済の明細 1 行。事後検査はどちらも合格）。"""
    return PathSegmentEnd(
        experiment_id=_EXPERIMENT,
        key=key,
        expected_run_id=run_id,
        run_id=run_id,
        run_status=RunStatus.COMPLETED,
        run_reused=False,
        run_evaluation_id=digest("evaluation segment"),
        evaluation_status=EvaluationStatus.COMPLETED,
        result_digest=digest("result segment"),
        final_balance=settled,
        final_equity=settled,
        settlement_lines=(_close_line(2),),
        settled_equity=settled,
        trade_count=1,
        outcome_checks=_unit_checks(run_id),  # type: ignore[arg-type]
    )


_REGIME_SPEC: Final = RegimeSpec(
    role=RegimeRole.DISPLAY_ONLY,
    timeframe=RegimeTimeframe.DAILY,
    direction=RegimeDirectionRule(
        ema_bars=2, slope_bars=1, atr_bars=1, dead_band_atr_multiple=decimal_from_str("0.5")
    ),
    volatility=RegimeVolatilityRule(atr_bars=1, median_window_bars=1),
    label_at=RegimeLabelAt.LATEST_AVAILABLE_DAILY_BAR_AT_ENTRY,
)


def _daily_bar(index: int) -> Bar:
    """毎日 1 ずつ上がる人工の日足（2015 年の区間の前後だけ）。"""
    start = UtcTime.parse("2014-12-31T22:00:00Z") + timedelta(days=index)
    interval = Interval(start=start, end=start + timedelta(days=1))
    value = decimal_from_str(str(150 + index))
    return Bar(
        series=market.series(timeframe_id="1d_ny17"),
        interval=interval,
        open=Price(value),
        high=Price(value + 1),
        low=Price(value - 1),
        close=Price(value),
        volume=Decimal(0),
        available_at=interval.end,
        provenance=Provenance(kind=ProvenanceKind.HISTDATA, source_ref="test"),
    )


class _Daily:
    """日足の読み出しの偽物（`DailyBarSource`）。"""

    def daily_bars(self, variant: Variant, until: UtcTime) -> tuple[Bar, ...]:
        return tuple(bar for bar in map(_daily_bar, range(20)) if bar.bar_start < until)


def _regime_report() -> RegimeReport:
    """局面の表を出す形（`AVAILABLE`）の局面の成果物。

    紙上トレース T01 の run を区間 1 つとみなす。

    経路の終わりの残高は、局面の損益の和と経路の純損益が一致する値（完了取引の取引損益 + 仮決済の
    損益 − 残存建玉の入場の費用。`test_regimes_path.py` と同じ組み立て）。
    """
    repository = repository_for()
    run_id = repository.manifest.run_id
    from odyssey_fx.evaluation.application.evaluate_run import (  # noqa: PLC0415
        SegmentTradeFacts,
        segment_trade_facts,
    )

    facts = segment_trade_facts(repository, run_id)
    assert isinstance(facts, SegmentTradeFacts)
    entry_cost = facts.open_entries[0].entry_commission
    assert entry_cost is not None
    final = _INITIAL + facts.closed_trades[0].trade_profit + _SETTLED - entry_cost
    key = PathSegmentKey(variant=Variant.STANDARD, segment_index=0)
    summary = PathSummary(
        segments=(
            PathSegmentRow(
                segment_index=0,
                fold_indices=(0,),
                trial_index=0,
                interval=RUN_INTERVAL,
                initial_balance=_INITIAL,
                end_balance=final,
                carried_boundaries=0,
                settlement_count=1,
                settlement_cost=None,
                trade_count=1,
                run_id=run_id,
                run_reused=False,
            ),
        ),
        end=PathEnd.COMPLETED,
        end_segment=None,
        end_reason=None,
        metrics=path_metrics(_INITIAL, [_INITIAL.amount, final.amount], final),
        trade_count=1,
        final_balance=final,
    )
    report = path_regime_report(
        variant=Variant.STANDARD,
        spec=_REGIME_SPEC,
        favored_regimes=(RegimeLabel.UP_LOW,),
        summary=summary,
        ends=(_segment_end(key, run_id, final),),
        daily_bars=_Daily(),
        calendar=CALENDAR,
        repository=repository,
    )
    assert report.status is RegimeReportStatus.AVAILABLE, report.reason
    return report


def _binding() -> TrialLedgerBinding:
    return TrialLedgerBinding(
        schema_version=1,
        experiment_id=_EXPERIMENT,
        execution=2,
        started_line_digest=digest("started line"),
    )


def _ledger_lines_v2() -> tuple[TrialLedgerLine, ...]:
    """もう書いてある形（形式版 2）の試行台帳の 2 行（開始の行と、それに対応する結末の行）。"""
    opening = trial_ledger.started("roundtrip", purpose=StandardPurpose.STANDARD)
    entries = [opening, trial_ledger.finished(opening)]
    return tuple(trial_ledger.chain([trial_ledger.version_2(entry) for entry in entries]))


def _search_and_screening() -> tuple[TrialLedgerEntry, ...]:
    """事前スクリーニングの開始と終わり、探索の開始と結末の 4 行。"""
    opening = trial_ledger.started("roundtrip", purpose=StandardPurpose.STANDARD)
    screening = trial_ledger.screening_started("roundtrip")
    closing = finished_screening_entry(
        screening,
        result=ScreeningLedgerResult.DISPLAY_ONLY,
        artifact_digest=digest("screening.json"),
    )
    return (screening, closing, opening, trial_ledger.finished(opening))


def _ledger_lines_v3() -> tuple[TrialLedgerLine, ...]:
    """もう書いてある形（形式版 3）の 4 行（探索と事前スクリーニング）。"""
    return tuple(
        trial_ledger.chain([trial_ledger.version_3(item) for item in _search_and_screening()])
    )


def _ledger_lines_v4() -> tuple[TrialLedgerLine, ...]:
    """もう書いてある形（形式版 4）の 6 行（探索・事前スクリーニング・候補の組を実行していない
    探索）。"""
    return tuple(trial_ledger.chain([trial_ledger.version_4(item) for item in _written_now()]))


def _written_now() -> tuple[TrialLedgerEntry, ...]:
    """探索・事前スクリーニング・候補の組を実行していない探索の 6 行（いま書く形）。"""
    alone = trial_ledger.started("alone", purpose=StandardPurpose.STANDARD)
    closing = trial_ledger.without_candidate(trial_ledger.finished(alone))
    return (*_search_and_screening(), alone, closing)


def _stage() -> tuple[TrialLedgerEntryV5, TrialLedgerEntryV5]:
    """段の始めと終わりの 2 行（いま書く形）。"""
    opening = trial_ledger.stage_started("roundtrip")
    closing = finished_stage_entry(
        opening, result=StageLedgerResult.AVAILABLE, result_digest=digest("stage result")
    )
    return (opening, closing)


def _ledger_lines_v5() -> tuple[TrialLedgerLine, ...]:
    """もう書いてある形（形式版 5）の段の 2 行。"""
    return tuple(trial_ledger.chain([trial_ledger.version_5(item) for item in _stage()]))


def _ledger_lines_v6() -> tuple[TrialLedgerLine, ...]:
    """いま書く形の 10 行: 形式版 6 の 6 行と版 7 の段の 2 行（3 項目は使っていない）、換算・
    スワップ・幅の表を使った版 6 と版 7 の 1 行ずつ。"""
    used = trial_ledger.with_refs(trial_ledger.started("used", purpose=StandardPurpose.STANDARD))
    stage = trial_ledger.with_refs(trial_ledger.stage_started("used"))
    return tuple(trial_ledger.chain([*_written_now(), *_stage(), used, stage]))


# --- 書き口と読み口 -------------------------------------------------------------------------


def _store(root: Path, manifest: ExperimentManifest) -> FileSystemExperimentStore:
    return FileSystemExperimentStore(
        root=root,
        experiment_name=manifest.experiment_name,
        experiment_version=manifest.experiment_version,
        identity_of=lambda _: manifest.experiment_id,
        repo_root=root,
    )


#: 単位・選定・区間・局面・束縛の記録を置く実験の版（記録票の中身は問わない）。
_HOLDER: Final = _single_manifest()


@dataclass(frozen=True, slots=True)
class Case:
    """型 1 つの往復。

    `write` は値を保存先 `root` に書いて書いたファイルを返し、`read` はそのファイルから読み戻す。
    """

    name: str
    golden: str
    make: Callable[[], object]
    write: Callable[[Path, object], Path]
    read: Callable[[Path], object]


def _write_manifest(root: Path, value: object) -> Path:
    assert isinstance(value, ExperimentManifest)
    store = _store(root, value)
    store.save_manifest(value)
    return store.directory / EXPERIMENT_MANIFEST_FILE


def _read_manifest(path: Path) -> object:
    return read_experiment_manifest(path.parent)


def _write_outcome_of(manifest: Callable[[], ExperimentManifest]) -> Callable[[Path, object], Path]:
    def write(root: Path, value: object) -> Path:
        assert isinstance(value, ExperimentOutcome)
        store = _store(root, manifest())
        store.save_manifest(manifest())
        store.write_outcome(value)
        return store.directory / EXPERIMENT_OUTCOME_FILE

    return write


def _read_outcome(path: Path) -> object:
    return read_experiment_outcome(path.parent)


def _holder(root: Path) -> FileSystemExperimentStore:
    store = _store(root, _HOLDER)
    store.save_manifest(_HOLDER)
    return store


def _only_file(folder: Path) -> Path:
    (path,) = sorted(item for item in folder.rglob("*") if item.is_file())
    return path


def _write_start(root: Path, value: object) -> Path:
    assert isinstance(value, TrialStartRecord)
    store = _holder(root)
    store.write_trial_start(value)
    return _only_file(variant_directory(store.directory, value.unit.variant))


def _write_run(root: Path, value: object) -> Path:
    assert isinstance(value, TrialRunRecord)
    store = _holder(root)
    store.write_trial_run(value)
    return _only_file(variant_directory(store.directory, value.unit.variant))


def _read_start(path: Path) -> object:
    starts, runs = read_unit_records(_version_of(path), _UNIT.variant)
    assert not runs
    (value,) = starts.values()
    return value


def _read_run(path: Path) -> object:
    starts, runs = read_unit_records(_version_of(path), _UNIT.variant)
    assert not starts
    (value,) = runs.values()
    return value


def _version_of(path: Path) -> Path:
    """記録のファイルから実験の版のディレクトリ（`search/` の親）を探す。"""
    return next(parent.parent for parent in path.parents if parent.name == "search")


def _write_selection(root: Path, value: object) -> Path:
    assert isinstance(value, FoldSelection)
    store = _holder(root)
    store.write_selection(Variant.CANDIDATE, value)
    return _only_file(variant_directory(store.directory, Variant.CANDIDATE))


def _read_selection(path: Path) -> object:
    (value,) = read_selections(_version_of(path), Variant.CANDIDATE).values()
    return value


def _write_segment_start(root: Path, value: object) -> Path:
    assert isinstance(value, PathSegmentStart)
    store = _holder(root)
    store.write_path_segment_start(value)
    return _only_file(variant_directory(store.directory, value.key.variant))


def _write_segment_end(root: Path, value: object) -> Path:
    assert isinstance(value, PathSegmentEnd)
    store = _holder(root)
    store.write_path_segment_end(value)
    return _only_file(variant_directory(store.directory, value.key.variant))


def _read_segment(index: int) -> Callable[[Path], object]:
    def read(path: Path) -> object:
        starts, ends = read_path_records(_version_of(path), _SEGMENT.variant)
        found: list[PathSegmentStart | PathSegmentEnd] = [*starts.values(), *ends.values()]
        (value,) = found
        assert value.key.segment_index == index
        return value

    return read


def _write_regimes(root: Path, value: object) -> Path:
    assert isinstance(value, RegimeReport)
    store = _holder(root)
    store.write_regimes(value)
    return search_directory(store.directory) / regimes_name(value.variant)


def _read_regimes(path: Path) -> object:
    return read_regime_report(_version_of(path), Variant.STANDARD)


def _write_binding(root: Path, value: object) -> Path:
    assert isinstance(value, TrialLedgerBinding)
    store = _holder(root)
    store.write_ledger_binding(value)
    return search_directory(store.directory) / LEDGER_BINDING_FILE


def _read_binding(path: Path) -> object:
    return read_ledger_binding(_version_of(path))


def _write_ledger(root: Path, value: object) -> Path:
    assert isinstance(value, tuple)
    # 台帳は空のファイルを先に版管理に置く（追記は作らない。D09 §10.12.2 の L0）。
    path = root / TRIAL_LEDGER_PATH
    path.parent.mkdir(parents=True)
    path.write_bytes(b"")
    for line in value:
        appended = append_trial_ledger_file(root, line)
        assert isinstance(appended, TrialLedgerLine), appended
    return root / TRIAL_LEDGER_PATH


def _read_ledger(path: Path) -> object:
    contents = read_trial_ledger_file(path)
    assert isinstance(contents, TrialLedgerContents), contents
    return contents.lines


CASES: Final = (
    Case(
        "単一実行の実験の記録票",
        "experiment_manifest_single.json",
        _single_manifest,
        _write_manifest,
        _read_manifest,
    ),
    Case(
        "探索の実験の記録票（研究ポリシーの版 3 の形の評価基準）",
        "experiment_manifest_search_v3.json",
        _v3_search_manifest,
        _write_manifest,
        _read_manifest,
    ),
    Case(
        "探索の実験の記録票（第 6 版の形の評価基準。比較の前提 PerSymbolComparisonBasisV6）",
        "experiment_manifest_search_v6.json",
        _v6_search_manifest,
        _write_manifest,
        _read_manifest,
    ),
    Case(
        "単一実行の実験の結末記録",
        "experiment_outcome_single.json",
        _single_outcome,
        _write_outcome_of(_single_manifest),
        _read_outcome,
    ),
    Case(
        "探索の実験の結末記録（版 5 の形の判定・局面の成果物のダイジェスト）",
        "experiment_outcome_search.json",
        _both_variants_outcome,
        _write_outcome_of(_v6_search_manifest),
        _read_outcome,
    ),
    Case(
        "探索の実験の結末記録（候補の組を実行していない版）",
        "experiment_outcome_standard_only.json",
        _standard_only_outcome,
        _write_outcome_of(_v6_search_manifest),
        _read_outcome,
    ),
    Case(
        "単位の開始記録",
        "trial_start_record.json",
        _start_record,
        _write_start,
        _read_start,
    ),
    Case("単位の試行記録", "trial_run_record.json", _run_record, _write_run, _read_run),
    Case(
        "組の選定記録",
        "fold_selection.json",
        _selection,
        _write_selection,
        _read_selection,
    ),
    Case(
        "経路の区間の開始記録",
        "path_segment_start.json",
        _segment_start,
        _write_segment_start,
        _read_segment(1),
    ),
    Case(
        "経路の区間の終端の記録",
        "path_segment_end.json",
        _segment_end,
        _write_segment_end,
        _read_segment(1),
    ),
    Case(
        "組の局面の成果物",
        "regime_report.json",
        _regime_report,
        _write_regimes,
        _read_regimes,
    ),
    Case(
        "試行台帳の束縛の記録",
        "ledger_binding.json",
        _binding,
        _write_binding,
        _read_binding,
    ),
    Case(
        "試行台帳の形式版 2 の行（もう書いてある形。開始と結末の 2 行）",
        "trial_ledger.jsonl",
        _ledger_lines_v2,
        _write_ledger,
        _read_ledger,
    ),
    Case(
        "試行台帳の形式版 3 の行（前さばきと探索の、開始と結末の 4 行）",
        "trial_ledger_v3.jsonl",
        _ledger_lines_v3,
        _write_ledger,
        _read_ledger,
    ),
    Case(
        "試行台帳の形式版 4 の行（もう書いてある形。候補の組を実行していない探索の 2 行も持つ）",
        "trial_ledger_v4.jsonl",
        _ledger_lines_v4,
        _write_ledger,
        _read_ledger,
    ),
    Case(
        "試行台帳の形式版 5 の行（もう書いてある形。段の始めと終わりの 2 行）",
        "trial_ledger_v5.jsonl",
        _ledger_lines_v5,
        _write_ledger,
        _read_ledger,
    ),
    Case(
        "試行台帳の形式版 6・7 の行（いま書く形。比較の前提の 3 項目を使った行も持つ）",
        "trial_ledger_v6_v7.jsonl",
        _ledger_lines_v6,
        _write_ledger,
        _read_ledger,
    ),
)


# --- テスト -------------------------------------------------------------------------------


def _ids(case: Case) -> str:
    return case.golden


@pytest.mark.parametrize("case", CASES, ids=_ids)
def test_the_written_bytes_match_the_golden_and_read_back_to_the_same_value(
    case: Case, tmp_path: Path
) -> None:
    value = case.make()
    written = case.write(tmp_path / "first", value)
    data = written.read_bytes()
    assert data == (GOLDEN / case.golden).read_bytes(), case.name
    back = case.read(written)
    assert back == value, case.name
    again = case.write(tmp_path / "second", back)
    assert again.read_bytes() == data, case.name


def test_the_bytes_do_not_depend_on_the_place(tmp_path: Path) -> None:
    """書いた記録は保存先の絶対パスを含まない（期待値が一時ディレクトリに依らないことの検証）。"""
    for case in CASES:
        written = case.write(tmp_path / case.golden.replace(".", "_"), case.make())
        text = written.read_text(encoding="utf-8")
        assert str(tmp_path) not in text, case.name


def test_every_golden_file_belongs_to_a_case() -> None:
    """期待値の保存先のフォルダに、どの型の往復も指さないファイルを残さない（古い期待値の取り残しを防ぐ）。"""
    owned = {case.golden for case in CASES} | _OTHER_GOLDENS
    assert {path.name for path in GOLDEN.iterdir()} == owned


#: 同じ保存先のフォルダの、ほかのテスト（記録の往復の固定の他のファイル）が使う期待値。
_OTHER_GOLDENS: Final = frozenset(
    {
        "review_ledger.jsonl",
        "review_record.json",
    }
)


def test_the_v6_manifest_carries_the_swap_basis() -> None:
    """第 6 版の形の記録票の比較の前提は第 6 版の型で、`swap` を持つ（SWAP-5 の (i)）。"""
    manifest = _v6_search_manifest()
    rule = manifest.evaluation_standard
    assert rule is not None
    assert type(rule.comparison_basis) is PerSymbolComparisonBasisV6
    text = (GOLDEN / "experiment_manifest_search_v6.json").read_text(encoding="utf-8")
    assert '"swap": {' in text
    assert '"swap"' not in (GOLDEN / "experiment_manifest_search_v3.json").read_text(
        encoding="utf-8"
    )


# --- 候補の組を実行していない結末記録（D68 §3.3）-----------------------------------------------


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("variants", "standard", "verdict"), "MEETS_STANDARD"),
        (("combined", "verdict"), "INSUFFICIENT_EVIDENCE"),
        (("combined", "hold"), False),
        (("variants", "standard"), None),
    ],
)
def test_an_outcome_that_needs_the_candidate_is_refused(path: tuple[str, ...], value: Any) -> None:
    payload = json.loads(json.dumps(experiment_outcome_payload(_standard_only_outcome())))
    assert payload["search"]["combined"]["verdict"] == SearchVerdict.BELOW_STANDARD.value
    if value == "MEETS_STANDARD":
        payload["search"]["combined"]["verdict"] = value
    target = payload["search"]
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(KernelValueError):
        experiment_outcome_from_payload(payload)
