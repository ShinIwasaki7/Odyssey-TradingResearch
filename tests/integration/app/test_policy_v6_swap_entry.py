"""研究ポリシー第 6 版の実験設定の入口と run を作る経路（D34 §4.2・§5・§6・§9・§12 の
PV6-3〜PV6-10。実装 PR 6-1）。

- PV6-3・PV6-4: 照合 C8（第 6 版を指す探索の実験の `swap_table` は必須で、比較の前提と一致する。
  第 5 版の形の版を指す探索の実験には書けない）。
- PV6-5: 第 5 版の形のテスト用の版を指す探索の実験の記録票の識別子と、全単位の予測
  `ConfigDigest` が、6-1 の前の main（4073d37）で同じ組み立てから記録した固定値と一致する
  （計上しない実験の識別子は変わらない。
  run の識別子・判断履歴・結果のダイジェストの固定値は `test_mt5_run_identity.py`）。
- PV6-6: 単一実行の実験に `swap_table` を書けば計上し（表 23 を書く）、書かなければ今と同じ。2 つの
  `RunId` は違う。
- PV6-7: 計上する探索の実験の run を作る経路（探索の単位・経路の区間・再現・採用審査の固定した試行の
  結線・並列の子の結線・MT5 の経路の単一の run）で、値の版の参照・費用モデルの計上の印・読んだ値の版
  が揃う。
- PV6-8: 手数料 0 の第 6 版の実験が照合 C4 を通り、run が完走する。
- PV6-9: 値の版の保存先の既定（`--snapshots` の親の下の `swap_tables`）と `--swap-tables` の上書き。
  保存先に無い版は run の失敗。
- PV6-10: 最終検証の run の設定（`_unit_run_config`）が実験設定の値の版の参照を持つ（PR #285 の
  計画の段の検査が働く前提。検査そのもののテストは `test_final_run.py` の W9）。

**人工データだけ**: T02・MT5 の人工の snapshot と、テストの中で作る人工の値の版（値はすべて `1`。
取り込みのツールと同じ識別子の計算で組み立て、作業場の保存先に書く）。本物の値の版も
`data/swap_tables` も読まない。
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
from collections.abc import Iterator
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.app import composition
from odyssey_fx.app.cli.main import main
from odyssey_fx.app.config import ConfigError
from odyssey_fx.app.config.experiment_v2 import ExperimentV2, load_experiment_v2
from odyssey_fx.app.parallel_search import dumps as parallel_dumps
from odyssey_fx.backtest.trace.manifest import RunManifest
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemResultRepository,
    read_experiment_manifest,
)
from odyssey_fx.evaluation.application.reproduction import SearchReproduction
from odyssey_fx.evaluation.application.search_execution import SearchExecution
from odyssey_fx.evaluation.application.search_stages import PathPart
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_VERSIONS
from odyssey_fx.evaluation.domain.variant import VARIANTS
from odyssey_fx.marketdata.domain.swap_table import (
    SwapTable,
    SwapTableRef,
    SwapTableUnavailable,
    TableRow,
    identity_material,
    period_table,
    table_csv_bytes,
    version_id,
)
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from tests.fixtures.acceptance.t02_workspace import (
    T02Workspace,
    build_workspace,
    install_candidate,
)
from tests.fixtures.backtest.harness import CODE_DIGEST, ENV_DIGEST, LOCK_DIGEST
from tests.fixtures.evaluation.research_policies import (
    TEST_BASIS_V4,
    TEST_COMPARISON_BASIS_V6,
    TEST_SWAP_RESEARCH_PART_DIGEST,
    TEST_SWAP_VERSION_ID,
    append_registry_entry,
    meeting_lines,
    policy_v3_text,
    write_policy,
)
from tests.fixtures.evaluation.search_experiments import TWO_FOLD_SPLIT, write_search_experiment
from tests.fixtures.mt5.workspace import Mt5Workspace

#: 4 試行ともコンパイルが通る 2 軸（`test_search_report.py` と同じ）。
AXES: Final = (
    "    - {instance: m15_ema, parameter: period, values: [10, 20]}\n"
    "    - {instance: stop_level, parameter: lookback, values: [10, 20]}"
)

#: PV6-5 の固定値（モジュールの説明）。6-1 の前の main（4073d37）の木で、同じ作業場の組み立て
#: （変換コード版・コード・環境・`uv.lock` のダイジェストを下の固定値にする）から記録した。
#: snapshot の識別子は変換コード版（パッケージの `.py` のダイジェスト）を含むので、固定しないと
#: どのコード変更でも変わる。
V5_EXPERIMENT_ID: Final = "715c55108ef626806f26cee3cdb17693d5a30f9af313c28ab7e6ab992019fbf6"
V5_CONFIG_DIGESTS: Final = "07fb44516163968f18090de69a0bb0e5bc56b24b5a3b86eecf9f8039da09d2fc"
#: 作業場の snapshot の変換コード版の固定値（PV6-5。人工の値）。
FIXED_CODE_VERSION: Final = "c" * 64

_SWAP_TABLES: Final = "data/swap_tables"
_SWAP_SUFFIX: Final = '\nswap_table:\n  version_id: "{0}"\n  research_part_digest: "{1}"\n'
_COMMISSION: Final = 'commission_per_unit: "0.001"'


def _cli(argv: list[str]) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue() + err.getvalue()


def write_swap_version(tables_root: Path, first: date, last: date) -> SwapTableRef:
    """人工の承認済みの値の版を `tables_root` に書く（取り込みのツールと同じ識別子の計算）。

    `first`〜`last` の毎日、USDJPY の買い・売りとも値 1（仮定付きでない）。作り方は「R」。
    """
    rows: list[TableRow] = []
    day = first
    while day <= last:
        rows.extend(TableRow(day, "USDJPY", side, Decimal(1), False) for side in ("LONG", "SHORT"))
        day += timedelta(days=1)
    identity = identity_material(
        rows,
        source_sha256="0" * 64,
        rules_id="test_rules",
        rules_version=1,
        calendar_id="fx_ny17",
        calendar_version=1,
        symbol_map={"USD/JPY": "USDJPY"},
        periods=period_table(date(2019, 4, 1), date(2020, 5, 1)),
        early_period_method="R",
        sealed_status="NOT_INGESTED",
    )
    ref = SwapTableRef(
        version_id=version_id(identity), research_part_digest=identity["research_part_digest"]
    )
    directory = tables_root / ref.version_id
    directory.mkdir(parents=True)
    table = table_csv_bytes(rows)
    (directory / "table.csv").write_bytes(table)
    manifest = {
        "id": ref.version_id,
        "identity": identity,
        "research_part_digest": ref.research_part_digest,
        "approval": {"by": "tester", "at_utc": "2026-12-03T00:00:00Z"},
        "table": {"file": "table.csv", "sha256": hashlib.sha256(table).hexdigest()},
    }
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return ref


@dataclass(frozen=True)
class _Setup:
    workspace: T02Workspace
    ref: SwapTableRef

    @property
    def repo(self) -> Path:
        return self.workspace.repo

    @property
    def snapshots(self) -> Path:
        return self.workspace.repo / "data/snapshots"


def build_setup(root: Path, *, meets: bool = False) -> _Setup:
    """T02 の作業場に、用途が共通基準の判定のテスト用の版 5（第 5 版の形）と版 6（第 6 版の形。
    比較の前提の `swap` は作業場の保存先に書いた人工の値の版）を足したもの（実装 PR 6-2 の
    テスト `test_policy_v6_review.py` も同じ作業場を使う）。`meets` なら、版 6 の条件の線を緩める
    （`meeting_lines`）。"""
    patch = pytest.MonkeyPatch()
    patch.setattr(composition, "code_version", lambda: FIXED_CODE_VERSION)
    try:
        built = build_workspace(root)
        candidate = install_candidate(built, root / "candidate")
    finally:
        patch.undo()
    ref = write_swap_version(built.repo / _SWAP_TABLES, date(2014, 12, 1), date(2015, 2, 28))
    basis = TEST_BASIS_V4.replace("1" * 64, built.snapshot_id).replace("2" * 64, candidate)
    common = {"split": TWO_FOLD_SPLIT, "purpose": "  purpose: STANDARD", "basis": basis}
    write_policy(built.repo, "research_policy", 5, policy_v3_text(version=5, replace=dict(common)))
    append_registry_entry(built.repo, "research_policy", 5)
    comparison = TEST_COMPARISON_BASIS_V6.replace(TEST_SWAP_VERSION_ID, ref.version_id).replace(
        TEST_SWAP_RESEARCH_PART_DIGEST, ref.research_part_digest
    )
    lines = meeting_lines(6) if meets else {}
    v6 = policy_v3_text(version=6, replace={**lines, **common, "comparison_basis": comparison})
    write_policy(built.repo, "research_policy", 6, v6)
    append_registry_entry(built.repo, "research_policy", 6)
    # 用途が共通基準の判定の探索は試行台帳に書く（台帳は版管理の下に空で置く。D09 §10.12.2）。
    (built.repo / "research").mkdir(exist_ok=True)
    (built.repo / "research/trial_ledger.jsonl").write_bytes(b"")
    return _Setup(workspace=built, ref=ref)


@pytest.fixture(scope="module")
def setup(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Setup]:
    yield build_setup(tmp_path_factory.mktemp("policy-v6-entry"))


def _load(path: Path, repo: Path) -> ExperimentV2:
    return load_experiment_v2(
        path, repo_root=repo, registry=INITIAL_CATALOG, metric_set_versions=METRIC_SET_VERSIONS
    )


def _swap_text(ref: SwapTableRef) -> str:
    return _SWAP_SUFFIX.format(ref.version_id, ref.research_part_digest)


def _search(
    setup: _Setup,
    name: str,
    *,
    policy_version: int = 6,
    swap: SwapTableRef | None = None,
    write_swap: bool = True,
    commission: str = "0",
) -> Path:
    """探索の実験設定を書く。第 6 版の既定は手数料 0 と作業場の値の版の参照（`setup.ref`）。"""
    path = write_search_experiment(
        setup.repo, f"{name}.yaml", experiment_id=name, axes=AXES, policy_version=policy_version
    )
    text = path.read_text(encoding="utf-8")
    assert text.count(_COMMISSION) == 1
    text = text.replace(_COMMISSION, f'commission_per_unit: "{commission}"')
    if write_swap:
        text += _swap_text(setup.ref if swap is None else swap)
    path.write_text(text, encoding="utf-8")
    return path


def _refused(path: Path, repo: Path) -> str:
    with pytest.raises(ConfigError) as caught:
        _load(path, repo)
    return str(caught.value)


def _run_ids(artifacts: Path) -> list[str]:
    return sorted(
        path.name
        for path in (artifacts / "runs").iterdir()
        if path.is_dir() and len(path.name) == 64
    )


def _manifest(artifacts: Path, run_id: str) -> RunManifest:
    manifest = FileSystemResultRepository(root=artifacts).read_manifest(
        RunId(ContentDigest.sha256(run_id))
    )
    assert isinstance(manifest, RunManifest), manifest
    return manifest


def _assert_modeled(artifacts: Path, run_id: str, ref: SwapTableRef) -> None:
    manifest = _manifest(artifacts, run_id)
    assert manifest.config.swap_table_ref == ref
    assert manifest.swap_modeled is True
    assert manifest.status == "COMPLETED", manifest.reason
    assert (artifacts / "runs" / run_id / "SWAP_ACCRUALS.parquet").is_file()


# --- PV6-3・PV6-4・PV6-8: 照合 C8 と手数料 0 ---------------------------------------------------


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("missing", "照合 C8: 比較の前提にスワップの値の版を持つ版"),
        ("version_id", "照合 C8 swap_table.version_id"),
        ("research_part_digest", "照合 C8 swap_table.research_part_digest"),
    ],
)
def test_pv6_3_a_v6_search_needs_the_swap_table_written_in_the_policy(
    setup: _Setup, case: str, expected: str
) -> None:
    ref = setup.ref
    other = {
        "version_id": SwapTableRef(
            version_id="a" * 64, research_part_digest=ref.research_part_digest
        ),
        "research_part_digest": SwapTableRef(
            version_id=ref.version_id, research_part_digest="b" * 64
        ),
    }
    path = _search(setup, f"c8_{case}", swap=other.get(case), write_swap=case != "missing")
    message = _refused(path, setup.repo)
    assert expected in message
    # 理由に研究ポリシーの側の値（違う項目、書かなければ両方）を書く。
    shown = ("version_id",) if case == "version_id" else ("research_part_digest",)
    for name in ("version_id", "research_part_digest") if case == "missing" else shown:
        assert getattr(ref, name) in message


def test_pv6_4_a_v5_search_cannot_write_a_swap_table(setup: _Setup) -> None:
    path = _search(setup, "c8_on_v5", policy_version=5, commission="0.001")
    message = _refused(path, setup.repo)
    assert "照合 C8" in message and "`swap_table`" in message


def test_pv6_8_a_v6_search_with_zero_commission_loads_with_the_swap_reference(
    setup: _Setup,
) -> None:
    loaded = _load(_search(setup, "c8_ok"), setup.repo)
    body = loaded.body
    assert body.swap_table_ref == setup.ref
    assert body.cost_model.swap_modeled is True
    assert body.cost_model.commission_per_unit.amount == Decimal(0)
    for variant in VARIANTS:
        assert loaded.body_of(variant).swap_table_ref == setup.ref


def test_pv6_8_a_v6_search_with_the_old_commission_is_refused_by_c4(setup: _Setup) -> None:
    message = _refused(_search(setup, "c4_old", commission="0.001"), setup.repo)
    assert "照合 C4" in message and "commission_per_unit" in message


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("\nswap_table: null\n", "null は書けない"),
        ('\nswap_table: {version_id: "A", research_part_digest: "b"}\n', "16 進 64 文字"),
    ],
)
def test_a_malformed_swap_table_is_refused(setup: _Setup, written: str, expected: str) -> None:
    path = _search(setup, "malformed", write_swap=False)
    path.write_text(path.read_text(encoding="utf-8") + written, encoding="utf-8")
    assert expected in _refused(path, setup.repo)


# --- PV6-5: 第 5 版の形の版を指す探索の実験の識別子は変わらない ---------------------------------


def test_pv6_5_the_identity_of_a_v5_search_is_unchanged(
    setup: _Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(composition, "code_digest", lambda: CODE_DIGEST)
    monkeypatch.setattr(composition, "env_digest", lambda: ENV_DIGEST)
    monkeypatch.setattr(composition, "lock_digest", lambda root: LOCK_DIGEST)
    path = write_search_experiment(
        setup.repo, "v5_identity.yaml", experiment_id="v5_identity", axes=AXES, policy_version=5
    )
    loaded = _load(path, setup.repo)
    assert loaded.body.swap_table_ref is None
    assert loaded.body.cost_model.swap_modeled is False
    assert "swap_table" not in path.read_text(encoding="utf-8")
    prepared = composition.prepare_search(
        loaded=loaded, snapshots_root=setup.snapshots, repo_root=setup.repo
    )
    digests = sorted(
        str(config_digest)
        for trial in prepared.manifest.trials
        for _, config_digest in trial.expected_config_digests
    )
    observed = (prepared.manifest.experiment_id.hex, digest(digests).hex)
    assert observed == (V5_EXPERIMENT_ID, V5_CONFIG_DIGESTS), observed


# --- PV6-7・PV6-10: 計上する探索の実験の run を作る経路 -----------------------------------------


@dataclass(frozen=True)
class _Searched:
    out: Path
    directory: Path
    unit_configs: tuple[Any, ...]


@pytest.fixture(scope="module")
def searched(setup: _Setup, tmp_path_factory: pytest.TempPathFactory) -> _Searched:
    """計上する探索の実験を `experiment run`（順番）で 1 回通す（保存先は既定）。比較の基準の名前に
    して、両方の組を計算させる。

    最終検証と同じ単位の `RunConfig` の組み立て（`_unit_run_config`）の結果も
    記録しておく（PV6-10）。
    """
    out = tmp_path_factory.mktemp("v6-search")
    path = _search(setup, "baseline_swap_search")
    captured: list[Any] = []
    real = composition._unit_run_config

    def unit(experiment: Any, compiled: Any, interval: Any) -> Any:
        config = real(experiment, compiled, interval)
        captured.append(config)
        return config

    patch = pytest.MonkeyPatch()
    patch.setattr(composition, "_unit_run_config", unit)
    try:
        code, output = _cli(
            [
                "experiment",
                "run",
                "--experiment",
                str(path),
                "--snapshots",
                str(setup.snapshots),
                "--out",
                str(out),
                "--repo-root",
                str(setup.repo),
            ]
        )
    finally:
        patch.undo()
    assert code == 0, output
    return _Searched(
        out=out,
        directory=out / "runs/experiments/baseline_swap_search/v1",
        unit_configs=tuple(captured),
    )


def test_pv6_7_every_unit_and_path_run_of_a_v6_search_models_swaps(
    setup: _Setup, searched: _Searched
) -> None:
    run_ids = _run_ids(searched.out)
    assert len(run_ids) == 22  # 両方の組の単位と経路の区間（1 組 11 本）
    for run_id in run_ids:
        _assert_modeled(searched.out, run_id, setup.ref)


def test_pv6_10_the_final_run_config_carries_the_reference_of_the_entry(
    setup: _Setup, searched: _Searched
) -> None:
    """最終検証の run の設定も同じ `_unit_run_config` で作るので、PR #285 の計画の段の検査
    （`base.swap_table_ref` があれば後継の版を確かめる）が実験設定から効く（記録の第97節）。"""
    assert searched.unit_configs
    assert {config.swap_table_ref for config in searched.unit_configs} == {setup.ref}


def test_pv6_7_the_reproduction_reads_the_same_swap_table(
    setup: _Setup, searched: _Searched, tmp_path: Path
) -> None:
    code, output = _cli(
        [
            "experiment",
            "reproduce",
            "--experiment-dir",
            str(searched.directory),
            "--snapshots",
            str(setup.snapshots),
            "--out",
            str(tmp_path / "reproduced"),
            "--repo-root",
            str(setup.repo),
        ]
    )
    assert code == 0, output
    assert "判定: REPRODUCED" in output


def test_pv6_7_the_review_wiring_reads_the_swap_table(
    setup: _Setup, searched: _Searched, tmp_path: Path
) -> None:
    wiring = composition.review_run_wiring(
        manifest=read_experiment_manifest(searched.directory),
        snapshots_root=setup.snapshots,
        repo_root=setup.repo,
        artifacts_root=tmp_path,
    )
    assert isinstance(wiring, composition.ReviewRunWiring), wiring
    table = wiring.runner.swap_table
    assert isinstance(table, SwapTable) and table.ref == setup.ref
    missing = composition.review_run_wiring(
        manifest=read_experiment_manifest(searched.directory),
        snapshots_root=setup.snapshots,
        repo_root=setup.repo,
        artifacts_root=tmp_path,
        swap_tables_root=tmp_path / "empty",
    )
    assert isinstance(missing, composition.ReviewRunWiring)
    assert isinstance(missing.runner.swap_table, SwapTableUnavailable)


@pytest.mark.parametrize("work", ["search", "reproduce"])
def test_pv6_7_a_parallel_child_rebuilds_the_swap_table_from_its_task(
    setup: _Setup, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, work: str
) -> None:
    """並列の子（`search_stage_work`）は、親から渡された保存先（`_SearchTask.swap_tables_root`。子の
    入力の写しを通す）から値の版を読み直す。子の仕事の後半（計算と記録）は差し替え、子が組み立てた
    runner だけを確かめる（同じプロセスで動かす）。"""
    loaded = _load(_search(setup, f"parallel_{work}"), setup.repo)
    parts = composition._prepare_search(
        loaded=loaded,
        snapshots_root=setup.snapshots,
        repo_root=setup.repo,
        registry=INITIAL_CATALOG,
    )
    tables = tmp_path / "tables"
    shutil.copytree(setup.repo / _SWAP_TABLES, tables)
    task = composition._SearchTask(
        loaded=loaded,
        spec=parts.spec,
        refs=parts.refs,
        snapshots_root=setup.snapshots,
        artifacts_root=tmp_path / "out",
        repo_root=setup.repo,
        swap_tables_root=tables,
    )
    seen: list[Any] = []
    monkeypatch.setattr(composition, "run_part", lambda stage_work, *rest: seen.append(stage_work))
    for variant in VARIANTS:
        payload = parallel_dumps(
            composition._StageInput(
                task=task,
                prepared=parts.prepared,
                variant=variant,
                part=PathPart(selections=()),
                recorded=None if work == "search" else object(),  # type: ignore[arg-type]
            )
        )
        composition.search_stage_work(payload, lambda: None)
    expected = SearchExecution if work == "search" else SearchReproduction
    assert [type(item) for item in seen] == [expected] * len(VARIANTS)
    for item in seen:
        table = item.runner.swap_table
        assert isinstance(table, SwapTable) and table.ref == setup.ref


# --- PV6-6・PV6-9: 単一実行の実験と値の版の保存先 ------------------------------------------------


def _single(setup: _Setup, name: str, *, swap: bool) -> Path:
    base = setup.workspace.experiment("none")
    text = base.read_text(encoding="utf-8").replace("id: strategy_b_t02_none\n", f"id: {name}\n")
    if swap:
        text += _swap_text(setup.ref)
    path = base.parent / f"{name}.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _run_single(
    setup: _Setup, path: Path, out: Path, extra: list[str] | None = None
) -> tuple[int, str]:
    return _cli(
        [
            "run",
            "--experiment",
            str(path),
            "--snapshots",
            str(setup.snapshots),
            "--out",
            str(out),
            "--repo-root",
            str(setup.repo),
            *(extra or []),
        ]
    )


def test_pv6_6_a_single_run_models_swaps_only_when_it_writes_the_swap_table(
    setup: _Setup, tmp_path: Path
) -> None:
    with_swap, without = tmp_path / "with", tmp_path / "without"
    code, output = _run_single(setup, _single(setup, "single_swap", swap=True), with_swap)
    assert code == 0, output
    code, output = _run_single(setup, _single(setup, "single_plain", swap=False), without)
    assert code == 0, output
    (modeled,) = _run_ids(with_swap)
    (plain,) = _run_ids(without)
    _assert_modeled(with_swap, modeled, setup.ref)
    manifest = _manifest(without, plain)
    assert manifest.config.swap_table_ref is None and manifest.swap_modeled is False
    assert not (without / "runs" / plain / "SWAP_ACCRUALS.parquet").exists()
    assert modeled != plain


def test_pv6_9_the_swap_tables_option_overrides_the_default_place(
    setup: _Setup, tmp_path: Path
) -> None:
    other = tmp_path / "elsewhere"
    shutil.copytree(setup.repo / _SWAP_TABLES, other)
    out = tmp_path / "out"
    path = _single(setup, "single_override", swap=True)
    code, output = _run_single(setup, path, out, ["--swap-tables", str(other)])
    assert code == 0, output
    (run_id,) = _run_ids(out)
    _assert_modeled(out, run_id, setup.ref)
    assert composition.default_swap_tables_root(setup.snapshots) == setup.repo / _SWAP_TABLES


def test_pv6_9_a_version_missing_from_the_place_fails_the_run(
    setup: _Setup, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    empty = tmp_path / "empty"
    empty.mkdir()
    path = _single(setup, "single_missing", swap=True)
    _run_single(setup, path, out, ["--swap-tables", str(empty)])
    (run_id,) = _run_ids(out)
    manifest = _manifest(out, run_id)
    assert manifest.config.swap_table_ref == setup.ref
    assert manifest.status.startswith("FAILED")
    assert manifest.reason is not None and manifest.reason.code.value == "DATA_ERROR"


# --- PV6-7: MT5 の経路の単一の run --------------------------------------------------------------


def test_pv6_7_an_mt5_run_models_swaps_from_the_experiment(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    from odyssey_fx.common.time import Interval, UtcTime
    from tests.fixtures.mt5.workspace import build_mt5_workspace

    decision = UtcTime.parse("2026-01-23T20:00:00Z")
    workspace: Mt5Workspace = build_mt5_workspace(
        tmp_path_factory.mktemp("v6-mt5"),
        data=Interval(
            start=UtcTime.parse("2026-01-22T22:00:00Z"),
            end=UtcTime.parse("2026-01-23T22:00:00Z"),
        ),
        run=Interval(start=decision, end=UtcTime.parse("2026-01-23T21:00:00Z")),
    )
    day = date(2026, 1, 23)
    tables = workspace.repo / "elsewhere"
    ref = write_swap_version(tables, day - timedelta(days=7), day + timedelta(days=7))
    workspace.experiment.write_text(
        workspace.experiment.read_text(encoding="utf-8") + _swap_text(ref), encoding="utf-8"
    )
    out = tmp_path_factory.mktemp("v6-mt5-out")
    code, output = _cli([*workspace.run_argv(out), "--swap-tables", str(tables)])
    assert code == 0, output
    (run_id,) = _run_ids(out)
    _assert_modeled(out, run_id, ref)
