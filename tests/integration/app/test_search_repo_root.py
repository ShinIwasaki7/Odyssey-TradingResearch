"""探索の実験の run が、承認済みの時刻の規則の表の一覧を `--repo-root` から読むことの結合テスト。

MT5 経路の run は、実行前の能力検査で承認済みの表の一覧
（`docs/design/time_rules/approved_time_rule_tables.yaml`）を読む（D06 §18.9 の 3）。探索の実験と
事前スクリーニングの run は、この基点を渡し忘れて、コマンドを打った場所（今のディレクトリ）の下を
読んでいた。リポジトリのルートディレクトリの外から打つと、一覧が無くて止まるか、別の一覧を読んで
全部の run が `FAILED_CAPABILITY` になった。このテストは、作業場のルートディレクトリから打った
実行と、何も無い別の場所から打った実行の保存物が、全ファイルのバイト列まで同じことを確かめる。

探索の単位を実行する経路ごとに見る: 順番の実行・並列の子・並列の再現・採用審査の結線・
事前スクリーニング。順番の再現は、準備（`_prepare_search`）と runner が順番の実行と同じなので省く
（テストの時間のため）。

場面は、人工の 1 分足の snapshot（標準の組と、30 分だけ無記録の候補の組）と、検証戦略 A の 1 試行・
1 fold（選定と検証が半日ずつ）。人工データだけを使う（実価格・成績は読まない。値の中身は比べず、
バイト列と状態だけを見る）。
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
from datetime import timedelta
from multiprocessing import process
from pathlib import Path
from typing import Final

import polars as pl
import pytest

from odyssey_fx.app import composition, parallel_search
from odyssey_fx.app.cli.main import main
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.adapters.fs_store import read_experiment_manifest
from tests.fixtures.acceptance.t02_workspace import SNAPSHOT_PLACEHOLDER
from tests.fixtures.evaluation.search_experiments import (
    BASE_EXPERIMENT,
    install_policy_v3,
    write_search_experiment,
)
from tests.fixtures.mt5.workspace import REPO_ROOT, build_mt5_workspace
from tests.fixtures.strategy.pullback_path import PricePath

_NAME: Final = "repo_root_search"
#: 評価範囲（人工。選定と検証が半日ずつ）。取得の要求の月（12 月）の終わりに寄せて、足の無い残りの
#: 日の無記録の計算を短くする。
_RANGE: Final = Interval(
    start=UtcTime.parse("2022-12-28T22:00:00Z"), end=UtcTime.parse("2022-12-29T22:00:00Z")
)
#: 足の区間（前の 1 日は、検証戦略 A の 1 時間足 20 本の窓を満たす分）。
_DATA: Final = Interval(start=_RANGE.start - timedelta(days=1), end=_RANGE.end)
#: 候補の組だけ無記録にする 30 分（組の足を違う物にする）。
_HOLE: Final = Interval(
    start=UtcTime.parse("2022-12-29T06:00:00Z"), end=UtcTime.parse("2022-12-29T06:30:00Z")
)


def _prices() -> dict[UtcTime, tuple[str, str, str, str]]:
    """毎日 13 時間上げて 11 時間下げる値動き（前の日の高値を 1 回上抜ける）。"""
    path = PricePath()
    for _ in range(2):
        path.add((10, 10, 10, 10), 13).add((-10, -10, -10, -10), 11)
    prices: dict[UtcTime, tuple[str, str, str, str]] = {}
    for index, value in enumerate(path.values()):  # 15 分足 1 本の値 = その 15 分の 1 分足の 4 値
        text = f"{value:.3f}"
        for minute in range(15):
            prices[_DATA.start + timedelta(minutes=15 * index + minute)] = (text,) * 4
    return prices


@dataclass(frozen=True)
class _Scene:
    """作業場と、作業場のルートディレクトリから打った順番の実行の保存物。"""

    repo: Path
    experiment: Path
    #: 何も無い別の場所（この下に承認済みの一覧は無い）。
    elsewhere: Path
    #: どの実行も同じ保存先に書く（保存物に保存先の違いを出さない）。
    out: Path
    from_root: Path
    ledger_from_root: bytes

    @property
    def ledger(self) -> Path:
        return self.repo / "research/trial_ledger.jsonl"

    @property
    def snapshots(self) -> Path:
        return self.repo / "data/snapshots"

    @property
    def version_directory(self) -> Path:
        return self.from_root / "runs/experiments" / _NAME / "v1"


def _command(name: str, repo: Path, out: Path, *extra: str) -> tuple[int, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    argv = ["experiment", name, "--snapshots", str(repo / "data/snapshots"), "--out", str(out)]
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = main([*argv, "--repo-root", str(repo), *extra])
    return code, stdout.getvalue() + stderr.getvalue()


def _tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _statuses(root: Path) -> set[str]:
    """`root` の下の全部の run の状態（run が 1 つも無ければ空）。"""
    return {
        json.loads(path.read_text(encoding="utf-8"))["status"]
        for path in root.glob("runs/*/result.json")
    }


def _start_from(patch: pytest.MonkeyPatch, directory: Path) -> None:
    """コマンドを `directory` で打った形にする（並列の子は、親を起動した場所へ移ってから動く）。"""
    patch.chdir(directory)
    patch.setattr(process, "ORIGINAL_DIR", str(directory))


@pytest.fixture(scope="module", autouse=True)
def _fixed() -> Iterator[None]:
    """実行ごとの乱数を固定し、空きメモリは並列に足りることにする。"""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(secrets, "token_hex", lambda size: "ab" * size)
        patch.setattr(parallel_search, "free_memory_bytes", lambda: 1 << 50)
        yield


@pytest.fixture(scope="module")
def scene(_fixed: None, tmp_path_factory: pytest.TempPathFactory) -> _Scene:
    root = tmp_path_factory.mktemp("search-repo-root")
    standard, candidate = (
        build_mt5_workspace(
            root / name,
            data=_DATA,
            run=_RANGE,
            unrecorded=unrecorded,
            prices=_prices(),
            rule_coverage=("2022-11-27", "2023-01-29"),
        )
        for name, unrecorded in (("standard", ()), ("candidate", (_HOLE,)))
    )
    repo = standard.repo
    shutil.copytree(
        candidate.snapshots / candidate.snapshot_id, standard.snapshots / candidate.snapshot_id
    )
    text = (REPO_ROOT / BASE_EXPERIMENT).read_text(encoding="utf-8")
    levels = 'resolution_hierarchy:\n  - "USDJPY/15m/bid"\n'
    for old, new in (
        (SNAPSHOT_PLACEHOLDER, standard.snapshot_id),
        (
            'strategy: "configs/strategies/strategy_b_v1',
            'strategy: "configs/strategies/strategy_a_v1',
        ),
        ("timeframes_v1.yaml", "timeframes_v2.yaml"),
        (levels, f'{levels}  - "USDJPY/1m/bid"\n'),
    ):
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    (repo / BASE_EXPERIMENT).write_text(text, encoding="utf-8")
    install_policy_v3(
        repo,
        meets=True,
        split=(
            "  split:\n"
            f'    range: {{start: "{_RANGE.start}", end: "{_RANGE.end}"}}\n'
            '    train_length: "12h"\n'
            '    validation_length: "12h"\n'
            "    window: ROLLING\n"
            '    purge: "0s"\n'
            "    partial_fold: AT_START\n"
            "    min_folds: 1"
        ),
    )
    experiment = write_search_experiment(
        repo,
        f"{_NAME}.yaml",
        experiment_id=_NAME,
        axes="    - {instance: stop_level, parameter: lookback, values: [10]}",
        max_trials=1,
        candidate_snapshot=candidate.snapshot_id,
    )
    ledger = repo / "research/trial_ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_bytes(b"")
    elsewhere, out, from_root = root / "elsewhere", root / "out", root / "from-root"
    elsewhere.mkdir()
    with pytest.MonkeyPatch.context() as patch:
        _start_from(patch, repo)
        code, output = _command("run", repo, out, "--experiment", str(experiment))
    assert code == 0, output
    assert (out / "runs/experiments" / _NAME / "v1/search/candidate").is_dir()
    out.rename(from_root)
    return _Scene(
        repo=repo,
        experiment=experiment,
        elsewhere=elsewhere,
        out=out,
        from_root=from_root,
        ledger_from_root=ledger.read_bytes(),
    )


@pytest.fixture
def started_elsewhere(scene: _Scene, monkeypatch: pytest.MonkeyPatch) -> _Scene:
    """何も無い別の場所でコマンドを打つ。試行台帳と保存先は空に戻す。"""
    _start_from(monkeypatch, scene.elsewhere)
    scene.ledger.write_bytes(b"")
    shutil.rmtree(scene.out, ignore_errors=True)
    return scene


def test_the_scene_completes_and_trades_when_started_from_the_root(scene: _Scene) -> None:
    """比べる相手が空でないこと: 作業場のルートディレクトリから打つと全部の run が完走し、
    約定がある。"""
    assert _statuses(scene.from_root) == {RunStatus.COMPLETED.value}
    fills = [pl.read_parquet(path) for path in scene.from_root.glob("runs/*/FILLS.parquet")]
    assert sum(table.height for table in fills) > 0


@pytest.mark.parametrize("mode", ["serial", "parallel"])
def test_a_search_started_elsewhere_writes_the_same_files(
    started_elsewhere: _Scene, mode: str
) -> None:
    scene = started_elsewhere
    code, output = _command(
        "run",
        scene.repo,
        scene.out,
        "--experiment",
        str(scene.experiment),
        "--variant-mode",
        mode,
    )
    assert _statuses(scene.out) == {RunStatus.COMPLETED.value}, output
    assert code == 0, output
    assert ("2 つの子プロセスで並列に実行する" in output) is (mode == "parallel")
    assert _tree(scene.out) == _tree(scene.from_root)
    assert scene.ledger.read_bytes() == scene.ledger_from_root


def test_a_parallel_reproduction_started_elsewhere_reproduces(started_elsewhere: _Scene) -> None:
    scene = started_elsewhere
    code, output = _command(
        "reproduce",
        scene.repo,
        scene.out,
        "--experiment-dir",
        str(scene.version_directory),
        "--variant-mode",
        "parallel",
    )
    assert _statuses(scene.out) == {RunStatus.COMPLETED.value}, output
    assert code == 0, output
    assert "判定: REPRODUCED" in output
    # 再現は試行台帳を読みも書きもしない。
    assert scene.ledger.read_bytes() == b""


def test_a_review_run_started_elsewhere_completes(started_elsewhere: _Scene) -> None:
    """採用審査の固定した試行の run（`review_run_wiring` の runner）を 1 単位だけ実行する。"""
    scene = started_elsewhere
    wiring = composition.review_run_wiring(
        manifest=read_experiment_manifest(scene.version_directory),
        snapshots_root=scene.snapshots,
        repo_root=scene.repo,
        artifacts_root=scene.out,
    )
    assert isinstance(wiring, composition.ReviewRunWiring), wiring
    trial = wiring.prepared.trials[0]
    assert trial.compiled is not None
    _, config = trial.run_configs[0]
    assert wiring.runner.run(config, trial.compiled).status is RunStatus.COMPLETED


def test_a_screening_started_elsewhere_reads_the_signals(started_elsewhere: _Scene) -> None:
    """事前スクリーニングの run が完走し、合図を読める（完走しなければ `trials` は空になる）。"""
    scene = started_elsewhere
    code, output = _command(
        "screen",
        scene.repo,
        scene.out,
        "--experiment",
        str(scene.experiment),
        "--card",
        "c_test_repo_root",
    )
    assert code == 0, output
    screened = json.loads((scene.out / "screening.json").read_text(encoding="utf-8"))
    assert [trial["entry_request_count"] for trial in screened["trials"]] == [1], screened


def test_a_run_plan_without_the_repository_root_cannot_be_made() -> None:
    """渡し忘れは、今のディレクトリの一覧を黙って読む代わりに、組み立ての時に止まる。"""
    (field,) = [
        item for item in dataclasses.fields(composition._RunPlan) if item.name == "repo_root"
    ]
    assert field.default is dataclasses.MISSING
    assert field.default_factory is dataclasses.MISSING
