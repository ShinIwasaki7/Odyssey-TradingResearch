"""取引の診断の成果物と表示の結合テスト（人工データ。D44 §6・§9 の実装 PR 1）。

T02 の人工データの作業場（足の 4 本値は、取引が起きる人工の価格表 `trending_bars` に差し替える。
`test_search_artifact_identity_trending.py` と同じ）に候補の組の snapshot を足し、試験用の研究
ポリシー版 3（2 fold。**テスト用であり研究ポリシーではない**）を指す探索の実験を 1 試行で走らせる。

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

人工データだけを使う（実価格・成績の値は確かめない。件数・識別子・構造だけを見る）。
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import polars as pl
import pytest

from odyssey_fx.app import composition
from odyssey_fx.common.canonical import digest
from odyssey_fx.evaluation.adapters.fs_store import (
    evaluation_directory,
    read_experiment_manifest,
    read_experiment_outcome,
    read_trade_diagnostics,
    read_unit_records,
    search_directory,
)
from odyssey_fx.evaluation.adapters.search_report import build_search_report
from odyssey_fx.evaluation.application import trade_diagnostics as diagnostics_stage
from odyssey_fx.evaluation.application.manifest import EvaluationTable, RunEvaluationId
from odyssey_fx.evaluation.domain.search import TrialPhase, TrialUnitKey
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.evaluation.domain.trade_diagnostics import TradeDiagnosticsStatus
from odyssey_fx.evaluation.domain.variant import VARIANTS, Variant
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
    install_policy_v3(workspace.repo)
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
    for selection in outcome.search.variants.of(variant).selections:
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
    """実装より前に走った版（成果物も結末記録のダイジェストも無い）の表示（決定 D44-7）。"""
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
    assert diagnosis.count("取引の診断の実装より前に走った版") == 2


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
