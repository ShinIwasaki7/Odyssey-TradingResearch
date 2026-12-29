"""1 つの組の計算を 2 つの子に分ける探索の実験の結合テスト（人工データ。D68 第3.2節・第5.2節）。

T02 の人工データの作業場で、同じ実験を順番と並列で実行して比べる。期間の分け方（`SPLIT`）は、検証の
区間が別の期間の選定の区間と重ならない物にする（重なる版は並列にしない。D68 第3.2節の 4）。

確かめること:

1. 順番と並列で、`runs/` 配下の全ファイル（`search/`・結末記録・レポート・run と評価の成果物）の
   バイト列と、試行台帳の行が一致する（実行ごとの乱数の文字列は固定する）。研究ポリシー版 5 の
   実験では、子が書く局面の成果物も一致する。選べる設定が無い期間がある版も一致する（指標が条件に
   届かない場面と、計算の検査に合格しない場面）。候補の組を計算しない版（標準の組が満たさない版。
   D68 §3.1）も一致する。
2. `experiment reproduce` でも 1. と同じ一致（D26-3 (a)）。
3. 終わりの書き込みの失敗（結末の行・レポート）と、同じ版の実行中の印のロックが取れないとき。
4. 空きメモリが足りないときと、検証の区間が別の期間の選定の区間と同じ版は、順番で実行し、
   その旨を表示
   する。
5. 2 つの子が、同じ識別子の計算を持たない。

計算の段の途中で止まる場面（D68 第4.1節の表）は `test_search_stage_faults.py`、親と子の状態機械その
ものは `tests/unit/app/test_parallel_search.py`。

人工データだけを使う（実価格・成績の値は確かめない。バイト列・件数・識別子・構造だけを見る）。
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import secrets
import shutil
from collections.abc import Iterator
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app import composition, parallel_search
from odyssey_fx.app.cli.main import main
from odyssey_fx.app.config.experiment_v2 import load_experiment_v2
from odyssey_fx.app.parallel_search import EXECUTION_LOCK_FILE, execution_lock
from odyssey_fx.evaluation.adapters.fs_store import (
    read_experiment_outcome,
    read_path_records,
    read_selections,
    read_trial_ledger_file,
    read_unit_records,
)
from odyssey_fx.evaluation.application.ports import TrialLedgerContents
from odyssey_fx.evaluation.application.run_experiment import RunExperiment, TrialLedgerStop
from odyssey_fx.evaluation.application.search_stages import training_parts
from odyssey_fx.evaluation.domain.experiment import ExperimentStatus
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_VERSIONS
from odyssey_fx.evaluation.domain.search import (
    LEDGER_BASELINE_PREFIX,
    CandidateStatus,
    FoldSelection,
    TrialLedgerEvent,
    TrialPhase,
)
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from tests.fixtures.acceptance.t02_workspace import T02Workspace, accept_candidate, build_workspace
from tests.fixtures.evaluation import search_faults
from tests.fixtures.evaluation.research_policies import (
    append_registry_entry,
    policy_v3_text,
    write_policy,
)
from tests.fixtures.evaluation.search_experiments import (
    TWO_FOLD_SPLIT,
    write_search_experiment,
)

#: 1 試行（両軸とも値 1 つ）。両 fold で同じ試行が選ばれ、経路は 1 区間になる。
ONE_TRIAL: Final = (
    "    - {instance: m15_ema, parameter: period, values: [10]}\n"
    "    - {instance: stop_level, parameter: lookback, values: [10]}"
)
#: 局面の窓を人工データに合わせて短くしたテスト用の値（`test_search_v5_regimes.py` と同じ）。
SHORT_REGIMES: Final = (
    "  regimes:\n"
    "    role: DISPLAY_ONLY\n"
    '    timeframe: "1d"\n'
    '    direction: {ema_bars: 2, slope_bars: 1, atr_bars: 2, dead_band_atr_multiple: "0.5"}\n'
    "    volatility: {atr_bars: 2, median_window_bars: 3}\n"
    "    label_at: LATEST_AVAILABLE_DAILY_BAR_AT_ENTRY"
)
#: 2 fold の分け方（選定 6 日・検証 3 日。並列で実行できる）。
SPLIT: Final = TWO_FOLD_SPLIT.replace('train_length: "4d"', 'train_length: "6d"').replace(
    'validation_length: "4d"', 'validation_length: "3d"'
)
#: 足切りを通る試行が無い評価基準（どの期間でも設定を選べない）。
NO_CANDIDATE: Final = (
    "  selection:\n    metric: NET_RETURN_RATE\n    direction: MAXIMIZE\n"
    '    eligibility:\n      - {metric: NET_RETURN_RATE, comparator: GT, threshold: "1000"}'
)


@dataclass(frozen=True)
class _Workspace:
    workspace: T02Workspace
    experiment: Path
    name: str
    root: Path

    @property
    def ledger(self) -> Path:
        return self.workspace.repo / "research" / "trial_ledger.jsonl"

    def directory(self, out: Path) -> Path:
        return out / "runs" / "experiments" / self.name / "v1"


def _workspace(
    root: Path,
    *,
    policy_version: int,
    both: bool,
    split: str = SPLIT,
    selection: str | None = None,
) -> _Workspace:
    """探索の実験の作業場。この人工データでは、標準の組は条件を満たさない。

    `both` なら比較の基準の実験にする（名前の頭 `baseline_`。判定によらず、必ず両方の組を計算する。
    D68 §3.1 の 4）。
    """
    workspace = build_workspace(root)
    candidate = accept_candidate(workspace, root / "candidate")
    name = f"{LEDGER_BASELINE_PREFIX if both else ''}par_v{policy_version}"
    replace: dict[str, str | None] = {"split": split}
    if policy_version >= 5:
        replace["regimes"] = SHORT_REGIMES
    if selection is not None:
        replace["selection"] = selection
    text = policy_v3_text(version=policy_version, replace=replace)
    write_policy(workspace.repo, "research_policy", policy_version, text)
    append_registry_entry(workspace.repo, "research_policy", policy_version)
    ledger = workspace.repo / "research" / "trial_ledger.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_bytes(b"")
    experiment = write_search_experiment(
        workspace.repo,
        f"{name}.yaml",
        experiment_id=name,
        policy_version=policy_version,
        axes=ONE_TRIAL,
        max_trials=1,
        candidate_snapshot=candidate,
    )
    return _Workspace(workspace=workspace, experiment=experiment, name=name, root=root)


@pytest.fixture(scope="module")
def v3(tmp_path_factory: pytest.TempPathFactory) -> _Workspace:
    return _workspace(tmp_path_factory.mktemp("parallel-v3"), policy_version=3, both=True)


@pytest.fixture(scope="module")
def v5(tmp_path_factory: pytest.TempPathFactory) -> _Workspace:
    return _workspace(tmp_path_factory.mktemp("parallel-v5"), policy_version=5, both=True)


@pytest.fixture(autouse=True)
def _fixed(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """実行ごとの乱数を固定し（D26 §3.6 の 1）、空きメモリは足りることにする（S0 + E1）。"""
    monkeypatch.setattr(secrets, "token_hex", lambda size: "ab" * size)
    monkeypatch.setattr(parallel_search, "free_memory_bytes", lambda: 1 << 50)
    yield


def _call(argv: list[str]) -> tuple[int, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = main(argv)
    return code, stdout.getvalue() + stderr.getvalue()


def _run_argv(setup: _Workspace, out: Path, mode: str) -> list[str]:
    return [
        "experiment",
        "run",
        "--experiment",
        str(setup.experiment),
        "--snapshots",
        str(setup.workspace.repo / "data/snapshots"),
        "--out",
        str(out),
        "--repo-root",
        str(setup.workspace.repo),
        "--variant-mode",
        mode,
    ]


def _run(setup: _Workspace, out: Path, mode: str) -> tuple[int, str]:
    return _call(_run_argv(setup, out, mode))


def _reproduce(setup: _Workspace, directory: Path, out: Path, mode: str) -> tuple[int, str]:
    return _call(
        [
            "experiment",
            "reproduce",
            "--experiment-dir",
            str(directory),
            "--snapshots",
            str(setup.workspace.repo / "data/snapshots"),
            "--out",
            str(out),
            "--repo-root",
            str(setup.workspace.repo),
            "--variant-mode",
            mode,
        ]
    )


def _tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _ledger_events(setup: _Workspace) -> list[TrialLedgerEvent]:
    contents = read_trial_ledger_file(setup.ledger)
    assert isinstance(contents, TrialLedgerContents), contents
    return [line.entry.event for line in contents.lines]


def _same_bytes_in_both_modes(
    setup: _Workspace, expected_code: int = 0
) -> tuple[dict[str, str], Path]:
    """順番 → 並列の順に同じ保存先で実行し、両方の成果物の木（相対パス → SHA-256）を比べる。"""
    out = setup.root / "out-compare"
    setup.ledger.write_bytes(b"")
    code, output = _run(setup, out, "serial")
    assert code == expected_code, output
    serial_tree, serial_ledger = _tree(out), setup.ledger.read_bytes()
    shutil.move(out, setup.root / "out-compare-serial")
    setup.ledger.write_bytes(b"")
    code, output = _run(setup, out, "parallel")
    assert code == expected_code, output
    assert "2 つの子プロセスで並列に実行する" in output
    parallel_tree = _tree(out)
    assert parallel_tree == serial_tree
    assert setup.ledger.read_bytes() == serial_ledger
    return parallel_tree, out


def _selections(setup: _Workspace, out: Path, variant: Variant) -> list[FoldSelection]:
    return list(read_selections(setup.directory(out), variant).values())


# --- 1・2・5: 順番と並列でバイト列が一致する ------------------------------------------------


def test_parallel_and_serial_write_the_same_bytes(v3: _Workspace) -> None:
    tree, out = _same_bytes_in_both_modes(v3)
    directory = f"runs/experiments/{v3.name}/v1"
    for variant in Variant:
        assert any(key.startswith(f"{directory}/search/{variant.value}/") for key in tree)
    assert f"{directory}/experiment_outcome.json" in tree
    assert f"{directory}/{EXECUTION_LOCK_FILE}" in tree
    assert _ledger_events(v3) == [TrialLedgerEvent.STARTED, TrialLedgerEvent.FINISHED]
    results = [
        json.loads(path.read_text(encoding="utf-8")) for path in out.glob("runs/*/result.json")
    ]
    assert {result["status"] for result in results} == {"COMPLETED"}
    # 終わった後はロックが外れている（子が残っていない）。
    with execution_lock(v3.directory(out)):
        pass


def test_the_children_write_the_same_regime_artifacts(v5: _Workspace) -> None:
    """研究ポリシー版 5: 局面の成果物を子が書き、結末記録のダイジェストも一致する（§3.8 の 4）。"""
    tree, _ = _same_bytes_in_both_modes(v5)
    directory = f"runs/experiments/{v5.name}/v1/search"
    assert {f"{directory}/regimes_standard.json", f"{directory}/regimes_candidate.json"} <= set(
        tree
    )


def test_a_version_that_does_not_need_the_candidate_writes_the_same_bytes(tmp_path: Path) -> None:
    """標準の組が満たさない版: 候補の組の計算もファイルも無く、結末記録と台帳の欄が空になる。"""
    setup = _workspace(tmp_path, policy_version=5, both=False)
    tree, out = _same_bytes_in_both_modes(setup)
    assert [path for path in tree if Variant.CANDIDATE.value in path] == []
    outcome = read_experiment_outcome(setup.directory(out))
    assert outcome is not None and outcome.search is not None
    assert outcome.search.variants.candidate is None
    assert outcome.search.verdict is outcome.search.variants.standard.verdict
    contents = read_trial_ledger_file(setup.ledger)
    assert isinstance(contents, TrialLedgerContents), contents
    results = contents.lines[-1].entry.results
    assert results is not None and results.variants.candidate is None


@pytest.mark.parametrize("both", [False, True])
def test_a_version_without_a_selectable_trial_writes_the_same_bytes(
    tmp_path: Path, both: bool
) -> None:
    """どの期間でも設定を選べない版（指標が条件に届かない）: 検証も経路も実行せずに終わる。"""
    setup = _workspace(tmp_path, policy_version=5, both=both, selection=NO_CANDIDATE)
    _, out = _same_bytes_in_both_modes(setup)
    for variant in Variant if both else (Variant.STANDARD,):
        assert {item.selected_trial_index for item in _selections(setup, out, variant)} == {None}
        assert read_path_records(setup.directory(out), variant) == ({}, {})


def test_a_version_whose_units_fail_their_check_writes_the_same_bytes(
    v5: _Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """計算が検査に合格しない版: 同じく設定を選べず、終わり方は終了コード 4（順番と同じ）。
    候補の組の不合格も、選定記録・台帳・レポートに標準の組と同じ形で残る。"""
    fault = search_faults.Fault(place="", variant="standard", how="failed check")
    search_faults.install(monkeypatch, fault)
    setup = dataclasses.replace(v5, root=v5.root / "failed-check")
    setup.root.mkdir()
    _, out = _same_bytes_in_both_modes(setup, expected_code=4)
    contents = read_trial_ledger_file(setup.ledger)
    assert isinstance(contents, TrialLedgerContents), contents
    results = contents.lines[-1].entry.results
    assert results is not None and results.variants.candidate is not None
    report = (setup.directory(out) / "report.md").read_text(encoding="utf-8")
    for variant, result in results.variants.items():
        selections = _selections(setup, out, variant)
        assert {item.selected_trial_index for item in selections} == {None}
        reasons = {entry[2] for item in selections for entry in item.inputs}
        assert reasons == {CandidateStatus.EXCLUDED_POST_RUN_CHECK}
        assert result.status is ExperimentStatus.FAILED_POST_RUN_CHECK
        assert f"| {variant.value} f0_TRAIN_t0 | evaluation_rule_matches | FAILED |" in report


def test_the_two_children_of_a_stage_never_share_a_run(v3: _Workspace) -> None:
    """選定の区間の 2 つの子・検証の子と経路の子の `RunId` が重ならない。"""
    loaded = load_experiment_v2(
        v3.experiment,
        repo_root=v3.workspace.repo,
        registry=INITIAL_CATALOG,
        metric_set_versions=METRIC_SET_VERSIONS,
    )
    prepared = composition.prepare_search(
        loaded=loaded,
        snapshots_root=v3.workspace.repo / "data/snapshots",
        repo_root=v3.workspace.repo,
    )
    out = v3.root / "out-shared"
    v3.ledger.write_bytes(b"")
    code, output = _run(v3, out, "parallel")
    assert code == 0, output
    for variant in Variant:
        first, second = (
            {prepared.trials[unit.trial_index].expected_run_id(unit) for unit in part.units}
            for part in training_parts(prepared, variant)
        )
        assert first and second and not first & second
        _, runs = read_unit_records(v3.directory(out), variant)
        _, ends = read_path_records(v3.directory(out), variant)
        validated = {
            record.run_id for unit, record in runs.items() if unit.phase is TrialPhase.VALIDATION
        }
        segments = {end.run_id for end in ends.values()}
        assert validated and segments and not validated & segments


def test_a_parallel_reproduction_writes_the_same_report(v3: _Workspace) -> None:
    """D26-3 (a): 並列の再現の記録と run の成果物は、順番の再現と同じバイト列。"""
    out = v3.root / "out-reproduce-source"
    v3.ledger.write_bytes(b"")
    code, output = _run(v3, out, "serial")
    assert code == 0, output
    serial_out = v3.root / "reproduce"
    code, output = _reproduce(v3, v3.directory(out), serial_out, "serial")
    assert code == 0, output
    serial_tree = _tree(serial_out)
    shutil.move(serial_out, v3.root / "reproduce-serial")
    code, output = _reproduce(v3, v3.directory(out), serial_out, "parallel")
    assert code == 0, output
    assert "並列に再現する" in output
    assert _tree(serial_out) == serial_tree
    assert "reproduction.json" in serial_tree
    assert json.loads((serial_out / "reproduction.json").read_text("utf-8"))["verdict"] == (
        "REPRODUCED"
    )
    # 元の版の実行中の印のロックが取れなければ、再現も何も書かずに拒否する（仮置き 11）。
    with execution_lock(v3.directory(out)):
        code, output = _reproduce(v3, v3.directory(out), v3.root / "reproduce-locked", "serial")
    assert code == 10, output
    assert not (v3.root / "reproduce-locked").exists()


# --- 4: 並列にしない版 ---------------------------------------------------------------------


def test_too_little_free_memory_falls_back_to_the_serial_order(
    v3: _Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(parallel_search, "free_memory_bytes", lambda: 1024)
    out = v3.root / "out-memory"
    v3.ledger.write_bytes(b"")
    code, output = _run(v3, out, "parallel")
    assert code == 0, output
    assert "空きメモリが足りない" in output and "順番に実行する" in output
    assert "2 つの子プロセスで並列に実行する" not in output


def test_a_version_that_revalidates_a_training_interval_runs_in_the_serial_order(
    tmp_path: Path,
) -> None:
    """検証の区間が別の期間の選定の区間と同じ版は、実行も再現も順番になる（D68 第3.2節の 4）。"""
    setup = _workspace(tmp_path, policy_version=3, both=True, split=TWO_FOLD_SPLIT)
    out = tmp_path / "out"
    code, output = _run(setup, out, "parallel")
    assert code == 0, output
    assert "1 つのプロセスで順番に実行する" in output
    assert "2 つの子プロセスで並列に実行する" not in output
    # 順番の計算では、検証が先に実行され、次の期間の選定の区間が使い回す。
    _, runs = read_unit_records(setup.directory(out), Variant.STANDARD)
    reused = {(unit.fold_index, unit.phase) for unit, record in runs.items() if record.run_reused}
    assert reused == {(1, TrialPhase.TRAIN)}
    code, output = _reproduce(setup, setup.directory(out), tmp_path / "again", "parallel")
    assert code == 0, output
    assert "1 つのプロセスで順番に実行する" in output and "並列に再現する" not in output
    assert "判定: REPRODUCED" in output


# --- 3: 表の遷移 -------------------------------------------------------------------------


def test_a_held_execution_lock_refuses_without_writing(v3: _Workspace) -> None:
    """E11: 同じ版の実行中の印のロックが取れなければ、何も書かずに専用の終了コード 10。"""
    out = v3.root / "out-locked"
    directory = v3.directory(out)
    v3.ledger.write_bytes(b"")
    with execution_lock(directory):
        code, output = _run(v3, out, "parallel")
        assert code == 10, output
        assert "拒否" in output and "still running" in output
        assert sorted(path.name for path in directory.iterdir()) == [EXECUTION_LOCK_FILE]
        assert v3.ledger.read_bytes() == b""
        code, output = _run(v3, out, "serial")
        assert code == 10, output


def test_a_ledger_stop_after_the_outcome_keeps_the_outcome(
    v3: _Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S4 + E9 → S7: 結末記録は残り、台帳の結末の行は無い（終了コード 1。今と同じ）。"""

    def refuse(self: RunExperiment, *args: object, **kwargs: object) -> None:
        raise TrialLedgerStop("injected ledger refusal (test)")

    monkeypatch.setattr(RunExperiment, "_finish_ledger", refuse)
    out = v3.root / "out-ledger"
    v3.ledger.write_bytes(b"")
    code, output = _run(v3, out, "parallel")
    assert code == 1, output
    assert "injected ledger refusal" in output
    assert read_experiment_outcome(v3.directory(out)) is not None
    assert _ledger_events(v3) == [TrialLedgerEvent.STARTED]


def test_a_failed_report_keeps_the_outcome_and_the_finished_line(
    v3: _Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S4 + E9 → S8: 結末記録と台帳の結末の行は残り、レポートだけが無い（終了コード 1）。"""

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("injected report failure (test)")

    monkeypatch.setattr(composition, "write_search_report", fail)
    out = v3.root / "out-report"
    v3.ledger.write_bytes(b"")
    code, output = _run(v3, out, "parallel")
    assert code == 1, output
    assert "レポートを書けなかった" in output
    assert read_experiment_outcome(v3.directory(out)) is not None
    assert not (v3.directory(out) / "report.md").exists()
    assert _ledger_events(v3) == [TrialLedgerEvent.STARTED, TrialLedgerEvent.FINISHED]
