"""1 分足の小さな探索の保存物の全ファイルを固定値と比べ、並列の実行とも比べる
（D65 第5.5節の表の 3 行目。高速化の守り）。

組（標準・候補）ごとに 1 回だけ作った読み取りの部品を、同じ組の全部のバックテストで使い回す直し
（D65 第3.2節の 10）を守る。今ある探索のテストの人工データは 15 分足までで、2 つの組の足の値も同じ
なので、組を取り違えても・前のバックテストの状態が残っても、気づけない。この場面
（`tests/fixtures/mt5/guard_scenes.py` の `build_search`）は次の全部を持つ。

- 1 分足から作った snapshot（MT5 経路）と、執行足の中を解く 1 分足の階層。
- 1 本まるごと無記録の足（どのバックテストでも、表22 に行が出る）。
- 2 試行 × 2 fold と、連続口座の検証経路。経路は、最後の fold の後に前の区間へ戻って実行されるので、
  後の区間まで進んだ状態が次のバックテストに残る間違いも出る（fold を 1 つに減らさない理由）。
- 標準と候補で、足の値も無記録の足も違う snapshot。

比べる物は、`--out` の下の全ファイル（バックテスト・評価・版のディレクトリ）と試行台帳。比べ方は
`test_search_artifact_identity.py` と同じ。

**比べないファイル**: バックテストごとの記録票 `runs/<run_id>/manifest.json` と結果
`runs/<run_id>/result.json` は、固定値とは中身を比べず、あることだけを確かめる（理由は
`test_artifact_tree_identity_guard.py` と同じ。D65 の実装 PR 3 が書式を変えたため）。並列の実行と
比べるときは、この 2 つも含めて全ファイルのバイト列を比べる。

期待値の取り直しの決まりは `test_artifact_tree_identity_guard.py` と同じ。

人工データだけを使う（実価格・成績は読まない。値の中身は比べず、ダイジェストと行数だけを見る）。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import polars as pl
import pytest

from odyssey_fx.app import parallel_search
from odyssey_fx.evaluation.adapters.fs_store import read_unit_records
from odyssey_fx.evaluation.domain.search import TrialPhase, TrialUnitKey
from odyssey_fx.evaluation.domain.variant import VARIANTS, Variant
from tests.fixtures.mt5 import guard_scenes as scenes
from tests.integration.app.test_search_artifact_identity import FIXED_NONCE_BYTE, artifact_tree

GOLDEN: Final = Path(__file__).resolve().parents[2] / "golden/search/expected_mt5/search_tree.json"
_LEDGER: Final = "research/trial_ledger.jsonl"


def _bytes_of(root: Path) -> dict[str, str]:
    """`root` の下の全ファイルのバイト列のダイジェスト（どのファイルも外さない）。"""
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@dataclass(frozen=True)
class _Searched:
    """1 本ずつの実行で通した探索。成果物は `serial` へ移してある。"""

    workspace: scenes.SearchWorkspace
    out: Path
    serial: Path
    ledger: bytes

    def run_directory(self, variant: Variant, unit: TrialUnitKey) -> Path:
        records = read_unit_records(self.version_directory, variant)[1]
        return self.serial / "runs" / str(records[unit].run_id)

    @property
    def version_directory(self) -> Path:
        return self.serial / "runs/experiments" / scenes.SEARCH_EXPERIMENT_ID / "v1"

    @property
    def run_directories(self) -> list[Path]:
        return [path.parent for path in sorted(self.serial.glob("runs/*/HISTORY_RESETS.parquet"))]


@pytest.fixture(scope="module")
def fixed(tmp_path_factory: pytest.TempPathFactory) -> Iterator[pytest.MonkeyPatch]:
    """実行ごと・環境ごとに変わる値を固定し、空きメモリは並列に足りることにする。"""
    with scenes.fixed_fingerprints() as patch:
        patch.setattr(secrets, "token_hex", lambda size: FIXED_NONCE_BYTE * size)
        patch.setattr(parallel_search, "free_memory_bytes", lambda: 1 << 50)
        yield patch


@pytest.fixture(scope="module")
def searched(fixed: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> _Searched:
    root = tmp_path_factory.mktemp("guard-search")
    workspace = scenes.build_search(root)
    out, serial = root / "out", root / "serial"
    scenes.run_command(workspace.run_argv(out, "serial"))
    # 並列を頼んだ実行を同じ保存先で実行するために移す（保存物に保存先の違いを出さない）。
    out.rename(serial)
    return _Searched(
        workspace=workspace, out=out, serial=serial, ledger=workspace.ledger.read_bytes()
    )


def test_the_search_writes_the_same_files_as_the_golden(searched: _Searched) -> None:
    observed = scenes.without_run_records(artifact_tree(searched.serial))
    assert list(observed.values()).count(scenes.NOT_COMPARED) == 2 * len(searched.run_directories)
    observed[_LEDGER] = hashlib.sha256(searched.ledger).hexdigest()
    difference = scenes.tree_difference(observed, GOLDEN)
    if difference is not None:
        pytest.fail(difference)


def test_every_backtest_of_the_search_reads_missing_bars_and_some_trade(
    searched: _Searched,
) -> None:
    """確認の対象が空でないこと: どのバックテストも完走して表22 に行があり、約定がある物もある。"""
    fills = 0
    for directory in searched.run_directories:
        result = json.loads((directory / "result.json").read_text(encoding="utf-8"))
        assert result["status"] == "COMPLETED", directory.name
        assert pl.read_parquet(directory / "HISTORY_RESETS.parquet").height > 0, directory.name
        fills += pl.read_parquet(directory / "FILLS.parquet").height
    assert fills > 0


def test_the_two_variants_read_different_bars(searched: _Searched) -> None:
    """標準と候補の同じ単位（2 試行 × 2 fold と検証）の公開記録が違う（組の取り違えに気づける）。"""
    assert searched.workspace.standard != searched.workspace.candidate
    units = {
        variant: set(read_unit_records(searched.version_directory, variant)[1])
        for variant in VARIANTS
    }
    keys = {
        variant: {(unit.fold_index, unit.phase, unit.trial_index) for unit in found}
        for variant, found in units.items()
    }
    train = {(fold, TrialPhase.TRAIN, trial) for fold in (0, 1) for trial in (0, 1)}
    for variant in VARIANTS:
        assert keys[variant] >= train
        assert Counter(phase for _, phase, _ in keys[variant])[TrialPhase.VALIDATION] == 2
    for fold, phase, trial in train:
        tables = [
            pl.read_parquet(
                searched.run_directory(
                    variant,
                    TrialUnitKey(variant=variant, fold_index=fold, phase=phase, trial_index=trial),
                )
                / "PUBLICATIONS.parquet"
            ).drop("run_id")
            for variant in VARIANTS
        ]
        assert not tables[0].equals(tables[1])


@pytest.mark.parametrize("symbol", ["USDJPY", "EURUSD"])
def test_the_parallel_search_writes_the_same_bytes_as_the_serial_one(
    fixed: pytest.MonkeyPatch, tmp_path: Path, symbol: str
) -> None:
    """2 つの子プロセスに分けても、全ファイル（記録票と結果も）と試行台帳のバイト列が同じ。

    並列にしない重なり（D68 第3.2節の 4）の無い分け方で、順番と並列の両方を実行する。EURUSD の
    場面では、子が円に直すための足も読み、遅れて届く足もある（D68 第5.2節）。
    """
    if symbol == "USDJPY":
        workspace = scenes.build_search(tmp_path, lengths=scenes.PARALLEL_LENGTHS)
    else:
        workspace = scenes.build_converted_search(tmp_path)
    out, serial = tmp_path / "out", tmp_path / "serial"
    scenes.run_command(workspace.run_argv(out, "serial"))
    ledger = workspace.ledger.read_bytes()
    out.rename(serial)
    workspace.empty_ledger()
    output = scenes.run_command(workspace.run_argv(out, "parallel"))
    assert "2 つの子プロセスで並列に実行する" in output
    assert _bytes_of(out) == _bytes_of(serial)
    assert workspace.ledger.read_bytes() == ledger
    # 確認の対象が空でないこと: 全部のバックテストが完走し、検証の区間に約定がある。
    results = [json.loads(item.read_text("utf-8")) for item in out.glob("runs/*/result.json")]
    assert {result["status"] for result in results} == {"COMPLETED"}
    records = read_unit_records(
        out / "runs/experiments" / scenes.SEARCH_EXPERIMENT_ID / "v1", Variant.STANDARD
    )[1]
    fills = [
        pl.read_parquet(out / "runs" / str(record.run_id) / "FILLS.parquet").height
        for unit, record in records.items()
        if unit.phase is TrialPhase.VALIDATION
    ]
    assert len(fills) == 3 and sum(fills) > 0


def test_a_search_that_revalidates_a_training_interval_is_not_split(searched: _Searched) -> None:
    """検証の区間が別の fold の選定の区間と同じ版は、並列を頼んでも順番で実行される。"""
    searched.workspace.empty_ledger()
    output = scenes.run_command(searched.workspace.run_argv(searched.out, "parallel"))
    assert "1 つのプロセスで順番に実行する" in output
    assert "2 つの子プロセスで並列に実行する" not in output
    assert _bytes_of(searched.out) == _bytes_of(searched.serial)
    assert searched.workspace.ledger.read_bytes() == searched.ledger
