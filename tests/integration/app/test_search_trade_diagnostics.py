"""取引の診断の成果物と表示の結合テスト（人工データ。D44 §6・§9 の実装 PR 1〜3）。

T02 の人工データの作業場（足の 4 本値は、取引が起きる人工の価格表 `trending_bars` に差し替える。
`test_search_artifact_identity_trending.py` と同じ）に候補の組の snapshot を足し、テスト用の研究
ポリシー版 3（2 fold。**テスト用であり研究ポリシーではない**）を指す探索の実験を 1 試行で実行する。

確かめること:

- 組ごとの取引の診断の成果物 `search/trade_diagnostics_<組>.json` が書かれ、結末記録はその
  ダイジェストだけを持つ（D44 §6.1、仮置き 8）。対象は各 fold の選ばれた試行の検証区間の run の
  完了取引（仮置き 2）。
- 1 R と価格の R が、判断履歴の建玉の表の実リスクと受付の記録の最初のストップロスから読まれる。
- 診断の段の時間（秒）と成果物の大きさ（バイト）の 1 行が標準エラーに出る（D44 §7.3）。
- レポートの順 9 に小見出し「取引の診断（判定に使わない）」が局面の前に出て、判定の節（順 1〜8）には
  出ない。人工データの取引は 30 件未満なので、値は出さず件数だけになる（決定 D44-4）。
- 成果物を壊しても・診断が出せなくても、判定の値と判定の節は変わらない（D44 §5.1・§6.2）。
- 成果物とダイジェストの無い版（実装より前の版）は「取引の診断が無い」と出す（決定 D44-7）。
- 実装 PR 2: 最大含み益・最大含み損・入場の後の値動きを、判断履歴の約定の時刻と 1 分足から測る。
  T02 の snapshot には 1 分足の系列が無いので、主の実行では 1 分足の読み出しを「15 分足を読んで
  1 分ごとに同じ 4 本値の足に分けたもの」に差し替える（人工。読みの制限は本物の読み口を通る）。
  先読みを持ち込まないことの検査の 1（診断を作る実行と作らない実行で選定・判定・run の識別子・
  結果のダイジェストが同じ）と 2（1 分足の読み口に run の区間の外・研究期間の外・封印の partition を
  要求すると、足を読む前に構造エラー）。
- 実装 PR 3: 区分ごとの損益（項目 5・6・7・9）と通過件数（項目 8）が項目 1 と同じ取引・同じ run を
  覆い、通過件数は保存済みの評価の集計を直に足した値と一致する。区分と通過件数を出せない実行でも
  判定が同じ（先読みを持ち込まないことの検査の 1 を実装 PR 3 の型に当てる）。

人工データだけを使う（実価格・成績の値は確かめない。件数・識別子・構造だけを見る）。
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Final

import polars as pl
import pytest

from odyssey_fx.app import composition
from odyssey_fx.app.config.experiment_v2 import ExperimentV2, load_experiment_v2
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemResultRepository,
    evaluation_directory,
    read_experiment_manifest,
    read_experiment_outcome,
    read_trade_diagnostics,
    read_unit_records,
    search_directory,
)
from odyssey_fx.evaluation.adapters.search_report import build_search_report
from odyssey_fx.evaluation.application import trade_diagnostics as diagnostics_stage
from odyssey_fx.evaluation.application.evaluate_run import (
    DiagnosticTradeFacts,
    diagnostic_trade_facts,
)
from odyssey_fx.evaluation.application.manifest import EvaluationTable, RunEvaluationId
from odyssey_fx.evaluation.application.ports import (
    EvaluationReadFailure,
    MinuteBars,
    MinuteBarsUnavailable,
)
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_VERSIONS
from odyssey_fx.evaluation.domain.search import TrialPhase, TrialUnitKey
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.evaluation.domain.trade_diagnostics import TradeDiagnosticsStatus
from odyssey_fx.evaluation.domain.trade_excursions import (
    ExcursionStatus,
    MinuteWindowViolation,
)
from odyssey_fx.evaluation.domain.trade_funnel import FunnelStatus
from odyssey_fx.evaluation.domain.trade_segments import SegmentStatus
from odyssey_fx.evaluation.domain.trade_widths import WIDTH_CONDITIONS, WidthStatus
from odyssey_fx.evaluation.domain.variant import VARIANTS, Variant
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.errors import HoldoutAccessViolation
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from tests.fixtures.acceptance import t02_workspace
from tests.fixtures.acceptance.t02_run import raw_bars
from tests.fixtures.acceptance.t02_workspace import T02Workspace, accept_candidate, build_workspace
from tests.fixtures.evaluation.search_experiments import (
    _run,
    install_policy_v3,
    write_search_experiment,
)
from tests.integration.app.test_search_artifact_identity_trending import trending_bars

#: 1 試行（両軸とも値 1 つ）。両 fold で同じ試行が選ばれる。
ONE_TRIAL: Final = (
    "    - {instance: m15_ema, parameter: period, values: [10]}\n"
    "    - {instance: stop_level, parameter: lookback, values: [10]}"
)
_NAME: Final = "trade_diagnostics"


_ONE_MINUTE: Final = timedelta(minutes=1)
_REAL_MINUTE_BARS: Final = composition._SearchMinuteBars.minute_bars


def _split(bar: Bar, published: UtcTime) -> tuple[Bar, ...]:
    """15 分足を、同じ 4 本値の 1 分足 15 本に分ける（人工。公開の遅れは元の足と同じ）。"""
    delay = published - bar.bar_end
    count = (bar.bar_end - bar.bar_start) // _ONE_MINUTE
    made: list[Bar] = []
    for index in range(count):
        start = bar.bar_start + _ONE_MINUTE * index
        interval = Interval(start, start + _ONE_MINUTE)
        made.append(replace(bar, interval=interval, available_at=interval.end + delay))
    return tuple(made)


def _split_minute_bars(
    self: composition._SearchMinuteBars, variant: Variant, bounds: Interval, window: Interval
) -> MinuteBars | MinuteBarsUnavailable:
    """本物の読み口で 15 分足を読み（読みの制限も本物）、1 分足に分けて返す。

    T02 の snapshot には 1 分足の系列が無いため（人工の差し替え）。
    """
    self.timeframe_id = "15m"
    read = _REAL_MINUTE_BARS(self, variant, bounds, window)
    if not isinstance(read, MinuteBars):
        return read
    minutes = tuple(minute for bar in read.bars for minute in _split(bar, read.published_at(bar)))
    published = {minute.bar_start: minute.available_at for minute in minutes}
    return replace(
        read,
        bars=minutes,
        unrecorded=(),
        published_at=lambda bar: published[bar.bar_start],
    )


@dataclass(frozen=True)
class _Setup:
    workspace: T02Workspace
    experiment: Path
    out: Path
    code: int
    output: str


@pytest.fixture(scope="module")
def setup(tmp_path_factory: pytest.TempPathFactory) -> _Setup:
    root = tmp_path_factory.mktemp("search-trade-diagnostics")
    sealed = t02_workspace.sealed_raw_bars
    with pytest.MonkeyPatch.context() as patch:
        # 検証区間に取引が入る人工の価格表にする（T02 の値では検証区間の取引が 0 件）。
        patch.setattr(t02_workspace, "raw_bars", lambda: trending_bars(raw_bars()))
        patch.setattr(t02_workspace, "sealed_raw_bars", lambda: trending_bars(sealed()))
        workspace = build_workspace(root)
        candidate = accept_candidate(workspace, root / "candidate")
    install_policy_v3(workspace.repo, meets=True)
    ledger = workspace.repo / "research" / "trial_ledger.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_bytes(b"")
    experiment = write_search_experiment(
        workspace.repo,
        f"{_NAME}.yaml",
        experiment_id=_NAME,
        policy_version=3,
        axes=ONE_TRIAL,
        max_trials=1,
        candidate_snapshot=candidate,
    )
    out = root / "out"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(composition._SearchMinuteBars, "minute_bars", _split_minute_bars)
        code, output = _run(workspace, experiment, out)
    return _Setup(workspace=workspace, experiment=experiment, out=out, code=code, output=output)


def _directory(out: Path) -> Path:
    return out / f"runs/experiments/{_NAME}/v1"


def _trade_count(setup: _Setup, variant: Variant) -> tuple[tuple[int, ...], int]:
    """各 fold の選ばれた試行の検証区間の run の取引表の行数の和（人工データ。件数だけを見る）。"""
    directory = _directory(setup.out)
    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.search is not None
    _, runs = read_unit_records(directory, variant)
    folds: list[int] = []
    total = 0
    for selection in dict(outcome.search.variants.items())[variant].selections:
        if selection.selected_trial_index is None:
            continue
        record = runs.get(
            TrialUnitKey(
                variant=variant,
                fold_index=selection.fold_index,
                phase=TrialPhase.VALIDATION,
                trial_index=selection.selected_trial_index,
            )
        )
        if record is None or record.evaluation_status is not EvaluationStatus.COMPLETED:
            continue
        path = evaluation_directory(
            setup.out, record.run_id, RunEvaluationId(record.run_evaluation_id)
        ) / (f"{EvaluationTable.TRADES.value}.parquet")
        total += pl.read_parquet(path).height
        folds.append(selection.fold_index)
    return tuple(folds), total


def test_the_diagnostics_are_written_and_the_outcome_holds_their_digests(setup: _Setup) -> None:
    assert setup.code == 0, setup.output
    directory = _directory(setup.out)
    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.search is not None
    assert [item.variant for item in outcome.trade_diagnostics] == list(VARIANTS)
    for item in outcome.trade_diagnostics:
        name = f"trade_diagnostics_{item.variant.value}.json"
        assert (search_directory(directory) / name).is_file()
        report = read_trade_diagnostics(directory, item.variant)
        assert report is not None
        assert digest(report) == item.digest
    saved = json.loads((directory / "experiment_outcome.json").read_text(encoding="utf-8"))
    assert set(saved["trade_diagnostics"][0]) == {"variant", "digest"}
    # 版 3 の実験は局面の成果物を持たない（取引の診断は研究ポリシーの版によらず作る）。
    assert outcome.regimes == ()


def test_the_targets_are_the_validation_trades_of_the_selected_trials(setup: _Setup) -> None:
    directory = _directory(setup.out)
    for variant in VARIANTS:
        report = read_trade_diagnostics(directory, variant)
        assert report is not None
        assert report.status is TradeDiagnosticsStatus.AVAILABLE, report.reason
        folds, count = _trade_count(setup, variant)
        assert report.folds == folds
        assert report.costs is not None and report.costs.trade_count == count == len(report.trades)
        assert count > 0
        # 検証戦略 B はストップロスを置いて入るので、1 R と価格の R は決まる。
        assert all(row.one_r is not None and row.price_r is not None for row in report.trades)
        assert report.costs.r_count == count


def test_the_stage_time_and_size_are_written_to_standard_error(setup: _Setup) -> None:
    """D44 §7.3: 診断の段の時間（秒）と成果物の大きさ（バイト）だけを出す。"""
    directory = _directory(setup.out)
    for variant in VARIANTS:
        name = f"trade_diagnostics_{variant.value}.json"
        size = (search_directory(directory) / name).stat().st_size
        assert f"取引の診断の段（{variant.value} の組）: " in setup.output
        assert f"秒、成果物 {size} バイト（D44 §7.3）" in setup.output


def test_the_report_shows_the_diagnostics_only_in_the_diagnosis(setup: _Setup) -> None:
    text = (_directory(setup.out) / "report.md").read_text(encoding="utf-8")
    judged, diagnosis = text.split("## 9. 診断（判定に使わない）")
    assert "取引の診断" not in judged
    assert diagnosis.count("#### 取引の診断（判定に使わない）") == 2
    assert diagnosis.count("##### 1. 費用の前と後の損益") == 2
    # 人工データの取引は 30 件未満なので、合計・平均・中央値は出さない（決定 D44-4）。
    assert "件数が少ない（30 件未満）" in diagnosis
    assert "費用の前は勝ちで、費用の後は負けになった取引:" in diagnosis


def _report_of(out: Path, setup: _Setup) -> str:
    directory = _directory(out)
    registry = composition.search_registry(
        setup.workspace.repo, read_experiment_manifest(directory)
    )
    return build_search_report(directory, out, repo_root=setup.workspace.repo, registry=registry)


def test_a_broken_artifact_changes_only_the_diagnostics_subsection(
    setup: _Setup, tmp_path: Path
) -> None:
    copied = tmp_path / "copied"
    shutil.copytree(setup.out, copied)
    before = _report_of(copied, setup)
    path = search_directory(_directory(copied)) / "trade_diagnostics_standard.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    # 形として正しいまま値だけを書き換える（決済の時刻を入場の時刻にする）。
    payload["trades"][0]["exit_at"] = payload["trades"][0]["entry_at"]
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    after = _report_of(copied, setup)
    head_before, _ = before.split("## 9. 診断（判定に使わない）")
    head_after, diagnosis = after.split("## 9. 診断（判定に使わない）")
    assert head_after == head_before
    assert "取引の診断の成果物が結末記録のダイジェストと一致しない" in diagnosis
    # 形の壊れた成果物は「読めない」（判定の節は同じ）。
    payload["trades"] = []
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    broken = _report_of(copied, setup)
    head_broken, diagnosis = broken.split("## 9. 診断（判定に使わない）")
    assert head_broken == head_before
    assert "取引の診断の成果物を表示できない: 取引の診断の成果物を読めない" in diagnosis


def test_a_version_without_diagnostics_says_so(setup: _Setup, tmp_path: Path) -> None:
    """実装より前に実行された版（成果物も結末記録のダイジェストも無い）の表示（決定 D44-7）。"""
    copied = tmp_path / "older"
    shutil.copytree(setup.out, copied)
    directory = _directory(copied)
    for variant in VARIANTS:
        (search_directory(directory) / f"trade_diagnostics_{variant.value}.json").unlink()
    path = directory / "experiment_outcome.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    del saved["trade_diagnostics"]
    path.write_text(json.dumps(saved, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    text = _report_of(copied, setup)
    _, diagnosis = text.split("## 9. 診断（判定に使わない）")
    assert diagnosis.count("取引の診断の実装より前に実行した版") == 2


def test_unavailable_diagnostics_do_not_change_the_judgement(
    setup: _Setup, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """取引が読めず診断が出せない実行でも、組の判定・2 軸・経路の要約は同じ（D44 §6.2 の E3）。"""
    original = read_experiment_outcome(_directory(setup.out))
    assert original is not None and original.search is not None
    copied = tmp_path / "workspace"
    shutil.copytree(setup.workspace.repo, copied)
    (copied / "research/trial_ledger.jsonl").write_bytes(b"")
    monkeypatch.setattr(
        diagnostics_stage,
        "diagnostic_trade_facts",
        lambda repository, run_id: "試験のために読めなくした",
    )
    workspace = T02Workspace(repo=copied, snapshot_id=setup.workspace.snapshot_id)
    out = tmp_path / "out"
    code, output = _run(workspace, copied / f"configs/experiments/{_NAME}.yaml", out)
    assert code == 0, output
    rerun = read_experiment_outcome(_directory(out))
    assert rerun is not None and rerun.search is not None
    assert rerun.search.variants == original.search.variants
    assert rerun.search.combined == original.search.combined
    report = read_trade_diagnostics(_directory(out), Variant.STANDARD)
    assert report is not None and report.status is TradeDiagnosticsStatus.UNAVAILABLE
    assert "試験のために読めなくした" in (report.reason or "")
    text = (_directory(out) / "report.md").read_text(encoding="utf-8")
    assert "取引の診断を出せない: fold" in text


# --- 実装 PR 2: 最大含み益・最大含み損・入場の後の値動き -------------------------------------


def test_the_excursions_are_measured_for_every_target_trade(setup: _Setup) -> None:
    directory = _directory(setup.out)
    for variant in VARIANTS:
        report = read_trade_diagnostics(directory, variant)
        assert report is not None and report.excursions is not None
        excursions = report.excursions
        assert excursions.status is ExcursionStatus.AVAILABLE, excursions.reason
        assert [row.key for row in excursions.trades] == [
            (row.fold_index, row.trade_seq) for row in report.trades
        ]
        assert excursions.tables is not None
        assert excursions.tables.trade_count == len(report.trades)
        # 15 分の執行足のストップロス・利確は足の区間の決済（決済の分足が 1 本に決まらない）。
        assert excursions.tables.exit_undetermined_count > 0


def test_the_fill_times_are_read_from_the_fills_table(setup: _Setup) -> None:
    """入場は始値の約定（時刻）、ストップロスと利確は足の区間（判断履歴の約定の表 9）。"""
    directory = _directory(setup.out)
    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.search is not None
    _, runs = read_unit_records(directory, Variant.STANDARD)
    repository = FileSystemResultRepository(root=setup.out)
    seen = 0
    for record in runs.values():
        if record.unit.phase is not TrialPhase.VALIDATION:
            continue
        facts = diagnostic_trade_facts(repository, record.run_id)
        assert isinstance(facts, DiagnosticTradeFacts), facts
        for trade, timing in zip(facts.closed_trades, facts.timings, strict=True):
            assert isinstance(timing.entry, UtcTime)
            assert timing.entry <= trade.entry_at.time
            assert timing.exit_end <= trade.exit_at.time
            seen += 1
        assert facts.run_interval.start <= min(
            (timing.entry_time for timing in facts.timings), default=facts.run_interval.start
        )
    assert seen > 0


def test_the_report_shows_items_2_to_4_in_the_diagnosis(setup: _Setup) -> None:
    text = (_directory(setup.out) / "report.md").read_text(encoding="utf-8")
    judged, diagnosis = text.split("## 9. 診断（判定に使わない）")
    assert "最大含み益" not in judged
    assert diagnosis.count("##### 2・3. 最大含み益（MFE）と最大含み損（MAE）") == 2
    assert diagnosis.count("##### 4. 入場の後の値動き（取引の向きに符号をそろえた値）") == 2
    assert "MFE が 1 R 以上に届いたのに負けた取引:" in diagnosis


def test_no_lookahead_1_the_judgement_is_the_same_with_and_without_the_excursions(
    setup: _Setup, tmp_path: Path
) -> None:
    """先読みを持ち込まないことの検査の 1（D44 §9）。

    主の実行（項目 2・3・4 を測った）と、1 分足を読まない実行（T02 に 1 分足が無いので「出せない」）
    で、選定・判定・単位の run の識別子・結果のダイジェストが同じ。
    """
    original = read_experiment_outcome(_directory(setup.out))
    assert original is not None and original.search is not None
    copied = tmp_path / "workspace"
    shutil.copytree(setup.workspace.repo, copied)
    (copied / "research/trial_ledger.jsonl").write_bytes(b"")
    workspace = T02Workspace(repo=copied, snapshot_id=setup.workspace.snapshot_id)
    out = tmp_path / "out"
    code, output = _run(workspace, copied / f"configs/experiments/{_NAME}.yaml", out)
    assert code == 0, output
    rerun = read_experiment_outcome(_directory(out))
    assert rerun is not None and rerun.search is not None
    assert rerun.search.variants == original.search.variants
    assert rerun.search.combined == original.search.combined
    for variant in VARIANTS:
        before = read_unit_records(_directory(setup.out), variant)[1]
        after = read_unit_records(_directory(out), variant)[1]
        assert {key: record.run_id for key, record in after.items()} == {
            key: record.run_id for key, record in before.items()
        }
        assert {key: record.result_digest for key, record in after.items()} == {
            key: record.result_digest for key, record in before.items()
        }
        made = read_trade_diagnostics(_directory(setup.out), variant)
        missing = read_trade_diagnostics(_directory(out), variant)
        assert made is not None and made.excursions is not None
        assert made.excursions.status is ExcursionStatus.AVAILABLE
        assert missing is not None and missing.excursions is not None
        assert missing.excursions.status is ExcursionStatus.UNAVAILABLE
        assert "1m/bid series" in (missing.excursions.reason or "")
        # 項目 10（幅の近似。実装 PR 4）も 1 分足が読めなければ同じ理由で出さない。
        assert made.widths is not None and made.widths.status is WidthStatus.AVAILABLE
        assert missing.widths is not None and missing.widths.status is WidthStatus.UNAVAILABLE
        assert missing.widths.reason == missing.excursions.reason
        # 項目 1 は 1 分足によらず同じ。
        assert missing.costs == made.costs


def _loaded(setup: _Setup) -> ExperimentV2:
    return load_experiment_v2(
        setup.experiment,
        repo_root=setup.workspace.repo,
        registry=INITIAL_CATALOG,
        metric_set_versions=METRIC_SET_VERSIONS,
    )


def _minute_source(setup: _Setup, timeframe_id: str) -> composition._SearchMinuteBars:
    loaded = _loaded(setup)
    parts = composition._prepare_search(
        loaded=loaded,
        snapshots_root=setup.workspace.repo / "data/snapshots",
        repo_root=setup.workspace.repo,
        registry=INITIAL_CATALOG,
    )
    runner, _ = composition._search_wiring(
        loaded, parts, setup.out, setup.workspace.repo / "data/swap_tables"
    )
    return composition._SearchMinuteBars(
        loaded=loaded,
        spec=parts.spec,
        current=runner.current,
        timeframe_id=timeframe_id,
    )


def test_no_lookahead_2_the_minute_port_stops_before_reading_outside_its_limits(
    setup: _Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """先読みを持ち込まないことの検査の 2（D44 §9）。T02 の 15 分足で読み口の守りを試す。

    候補の組の snapshot は `2015-01-18T22:00Z` から封印期間。run の区間の外・研究期間の外
    （2024-01-01 以降）・封印の partition への要求は、足を 1 本も読まずに構造エラーで止まる。
    """
    t = UtcTime.parse
    source = _minute_source(setup, "15m")
    bounds = Interval(t("2015-01-12T00:00:00Z"), t("2015-01-25T00:00:00Z"))
    inside = source.minute_bars(
        Variant.CANDIDATE, bounds, Interval(t("2015-01-14T00:00:00Z"), t("2015-01-15T00:00:00Z"))
    )
    assert isinstance(inside, MinuteBars) and inside.bars
    assert all(inside.published_at(bar) >= bar.bar_end for bar in inside.bars)
    assert all(
        t("2015-01-14T00:00:00Z") <= bar.bar_start and bar.bar_end <= t("2015-01-15T00:00:00Z")
        for bar in inside.bars
    )
    # 1 分足の系列が無い snapshot（T02）は「読めない（理由）」で、構造エラーではない。
    plain = _minute_source(setup, "1m").minute_bars(
        Variant.CANDIDATE, bounds, Interval(t("2015-01-14T00:00:00Z"), t("2015-01-15T00:00:00Z"))
    )
    assert isinstance(plain, MinuteBarsUnavailable)

    fresh = _minute_source(setup, "15m")

    def no_read(*args: object, **kwargs: object) -> object:
        raise AssertionError("the minute bars were read before the access check")

    monkeypatch.setattr(composition, "readable_surface", no_read)
    monkeypatch.setattr(composition.SnapshotInputs, "verified_bars", no_read)
    with pytest.raises(MinuteWindowViolation, match="outside the run interval"):
        fresh.minute_bars(
            Variant.CANDIDATE,
            bounds,
            Interval(t("2015-01-11T00:00:00Z"), t("2015-01-13T00:00:00Z")),
        )
    with pytest.raises(MinuteWindowViolation, match="outside the research period"):
        fresh.minute_bars(
            Variant.CANDIDATE,
            Interval(t("2023-12-30T00:00:00Z"), t("2024-01-02T00:00:00Z")),
            Interval(t("2023-12-31T00:00:00Z"), t("2024-01-01T00:01:00Z")),
        )
    with pytest.raises(HoldoutAccessViolation, match="outside the research history"):
        fresh.minute_bars(
            Variant.CANDIDATE,
            bounds,
            Interval(t("2015-01-16T22:00:00Z"), t("2015-01-21T22:00:00Z")),
        )


# --- 実装 PR 3: 区分ごとの損益と通過件数 -------------------------------------------------------


def _saved_categories(setup: _Setup, variant: Variant) -> dict[tuple[str, str], int]:
    """各 fold の選ばれた試行の検証区間の run の保存済みの集計の和（人工データ。件数だけ）。"""
    directory = _directory(setup.out)
    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.search is not None
    _, runs = read_unit_records(directory, variant)
    totals: dict[tuple[str, str], int] = {}
    for selection in dict(outcome.search.variants.items())[variant].selections:
        if selection.selected_trial_index is None:
            continue
        record = runs[
            TrialUnitKey(
                variant=variant,
                fold_index=selection.fold_index,
                phase=TrialPhase.VALIDATION,
                trial_index=selection.selected_trial_index,
            )
        ]
        path = evaluation_directory(
            setup.out, record.run_id, RunEvaluationId(record.run_evaluation_id)
        ) / (f"{EvaluationTable.CATEGORY_COUNTS.value}.parquet")
        for row in pl.read_parquet(path).iter_rows(named=True):
            key = (str(row["category"]), str(row["key"]))
            totals[key] = totals.get(key, 0) + int(row["count"])
    return totals


def test_the_segments_and_the_funnel_cover_the_same_trades_as_item_1(setup: _Setup) -> None:
    directory = _directory(setup.out)
    for variant in VARIANTS:
        report = read_trade_diagnostics(directory, variant)
        assert report is not None and report.segments is not None and report.funnel is not None
        segments = report.segments
        assert segments.status is SegmentStatus.AVAILABLE, segments.reason
        assert [row.key for row in segments.trades] == [
            (row.fold_index, row.trade_seq) for row in report.trades
        ]
        assert segments.tables is not None
        for table in segments.tables:
            assert sum(row.trade_count for row in table.rows) == len(report.trades), table.kind
        funnel = report.funnel
        assert funnel.status is FunnelStatus.AVAILABLE, funnel.reason
        assert funnel.run_count == len(report.folds)
        assert funnel.closed_trades == len(report.trades)
        assert funnel.opportunities >= funnel.accepted >= funnel.filled_entries
        assert funnel.filled_entries >= funnel.closed_trades
        # 保存済みの評価の集計（`CATEGORY_COUNTS` の表）を直に足した値と一致する。
        saved = _saved_categories(setup, variant)
        assert funnel.evaluated == saved[("EVALUATION_REQUEST_FINAL_OUTCOME", "EVALUATED")]
        assert (
            funnel.accepted
            == saved[("OPPORTUNITY_TERMINAL_REASON", "FULFILLED_BY_ORDER_ACCEPTANCE")]
        )
        assert funnel.opportunities == sum(
            count
            for (category, _), count in saved.items()
            if category == "OPPORTUNITY_TERMINAL_REASON"
        )
        # 検証戦略 B は条件の成否を出力する部品を持たないので、条件の行は無い（数え直しは読めた）。
        assert funnel.conditions is not None
        assert funnel.conditions.status is FunnelStatus.AVAILABLE, funnel.conditions.reason


def test_the_saved_category_counts_are_read_only_from_a_matching_evaluation(
    setup: _Setup, tmp_path: Path
) -> None:
    """保存済みの評価の集計の読み出し（`read_evaluation_categories`）は、評価の指標の読み出しと
    同じく、評価 manifest の識別子が合わない・表が無いときは読まずに理由を返す。"""
    copied = tmp_path / "copied"
    shutil.copytree(setup.out, copied)
    _, runs = read_unit_records(_directory(copied), Variant.STANDARD)
    record = next(
        item
        for item in runs.values()
        if item.unit.phase is TrialPhase.VALIDATION
        and item.evaluation_status is EvaluationStatus.COMPLETED
    )
    evaluation_id = RunEvaluationId(record.run_evaluation_id)
    repository = FileSystemResultRepository(root=copied)
    read = repository.read_evaluation_categories(record.run_id, evaluation_id)
    assert isinstance(read, tuple)
    path = evaluation_directory(copied, record.run_id, evaluation_id) / (
        f"{EvaluationTable.CATEGORY_COUNTS.value}.parquet"
    )
    assert [(item.category.value, item.key, item.count) for item in read] == [
        (row["category"], row["key"], row["count"])
        for row in pl.read_parquet(path).iter_rows(named=True)
    ]
    manifest = path.parent / "evaluation.json"
    original = manifest.read_text(encoding="utf-8")
    payload = json.loads(original)
    payload["run_evaluation_id"] = "0" * 64
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    assert isinstance(
        repository.read_evaluation_categories(record.run_id, evaluation_id), EvaluationReadFailure
    )
    manifest.write_text(original, encoding="utf-8")
    path.unlink()
    missing = repository.read_evaluation_categories(record.run_id, evaluation_id)
    assert isinstance(missing, EvaluationReadFailure)
    assert "CATEGORY_COUNTS.parquet" in missing.detail


def test_the_report_shows_items_5_to_9_only_in_the_diagnosis(setup: _Setup) -> None:
    text = (_directory(setup.out) / "report.md").read_text(encoding="utf-8")
    judged, diagnosis = text.split("## 9. 診断（判定に使わない）")
    assert "時間帯ごとの損益" not in judged and "通過件数" not in judged
    for heading in (
        "##### 5. 時間帯ごとの損益",
        "##### 6. 決済の理由ごとの損益",
        "##### 7. 売買の向きごとの損益",
        "##### 8. 取引機会から約定までの通過件数",
        "##### 9. 曜日ごとの損益",
    ):
        assert diagnosis.count(heading) == 2, heading
    assert diagnosis.count("この組の表 5・6・7・9 に並べた区分は計") == 2


def test_no_lookahead_1_the_judgement_is_the_same_without_the_segments_and_the_funnel(
    setup: _Setup, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """先読みを持ち込まないことの検査の 1（D44 §9）を実装 PR 3 の型にも当てる。

    区分と通過件数を出せない実行（区分と通過件数の組み立てを失敗させた）でも、選定・判定・単位の
    run の識別子・結果のダイジェストが主の実行と同じ。
    """
    original = read_experiment_outcome(_directory(setup.out))
    assert original is not None and original.search is not None
    copied = tmp_path / "workspace"
    shutil.copytree(setup.workspace.repo, copied)
    (copied / "research/trial_ledger.jsonl").write_bytes(b"")

    def refuse(*args: object, **kwargs: object) -> object:
        raise KernelValueError("試験のために区分と通過件数を作らない")

    monkeypatch.setattr(diagnostics_stage, "trading_session", refuse)
    monkeypatch.setattr(diagnostics_stage, "build_funnel", refuse)
    workspace = T02Workspace(repo=copied, snapshot_id=setup.workspace.snapshot_id)
    out = tmp_path / "out"
    code, output = _run(workspace, copied / f"configs/experiments/{_NAME}.yaml", out)
    assert code == 0, output
    rerun = read_experiment_outcome(_directory(out))
    assert rerun is not None and rerun.search is not None
    assert rerun.search.variants == original.search.variants
    assert rerun.search.combined == original.search.combined
    for variant in VARIANTS:
        before = read_unit_records(_directory(setup.out), variant)[1]
        after = read_unit_records(_directory(out), variant)[1]
        assert {key: (record.run_id, record.result_digest) for key, record in after.items()} == {
            key: (record.run_id, record.result_digest) for key, record in before.items()
        }
        missing = read_trade_diagnostics(_directory(out), variant)
        assert missing is not None and missing.segments is not None and missing.funnel is not None
        assert missing.segments.status is SegmentStatus.UNAVAILABLE
        assert missing.funnel.status is FunnelStatus.UNAVAILABLE
        made = read_trade_diagnostics(_directory(setup.out), variant)
        assert made is not None and missing.costs == made.costs


# --- 実装 PR 4: ストップロスと利確の幅の近似 ----------------------------------------------------


def test_the_widths_are_approximated_for_every_target_trade(setup: _Setup) -> None:
    """幅の近似は項目 1 と同じ取引について、R が決まる取引だけが 6 つの条件の値を持つ。"""
    directory = _directory(setup.out)
    for variant in VARIANTS:
        report = read_trade_diagnostics(directory, variant)
        assert report is not None and report.widths is not None
        widths = report.widths
        assert widths.status is WidthStatus.AVAILABLE, widths.reason
        assert [row.key for row in widths.trades] == [
            (row.fold_index, row.trade_seq) for row in report.trades
        ]
        for row, approximated in zip(report.trades, widths.trades, strict=True):
            assert approximated.actual_r == row.in_r(row.trade_profit)
            expected = () if row.price_r is None else WIDTH_CONDITIONS
            assert tuple(item.condition for item in approximated.results) == expected
        assert widths.rows is not None and len(widths.rows) == 1 + len(WIDTH_CONDITIONS)
        assert all(item.trade_count == len(report.trades) for item in widths.rows)


def test_the_report_shows_item_10_only_in_the_diagnosis(setup: _Setup) -> None:
    text = (_directory(setup.out) / "report.md").read_text(encoding="utf-8")
    judged, diagnosis = text.split("## 9. 診断（判定に使わない）")
    assert "幅の近似" not in judged
    heading = "##### 10. ストップロスと利確の幅の近似（狭める向きだけ。再実行の代わりではない）"
    assert diagnosis.count(heading) == 2
    assert diagnosis.count("- **再実行の代わりではない**") == 2
    assert "| 実際の損益（今のまま） |" in diagnosis
