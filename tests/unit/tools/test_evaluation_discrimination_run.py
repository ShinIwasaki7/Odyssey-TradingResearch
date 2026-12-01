"""見分ける力の検査の格子の実行と 5 つのファイル（D31 §4.2・§6.1）。

小さな格子（3 組 × 2 回）だけを一時ディレクトリへ走らせる（D31 の仮置き 14）。本物の
`runs/`・`research/`・`data/` と既定の置き場 `checks/` には書かない。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from tools.evaluation_checks.grid import GridScenario, Mode, decision_grid
from tools.evaluation_checks.output_guard import OutputLocationError
from tools.evaluation_checks.run import OutputExistsError, RunResult, config_hash, execute

REPO_ROOT = Path(__file__).resolve().parents[3]
_NAMES = ("main-s0.3-f50-t6", "main-s0.2-f12-t6", "decline-fold4")


def _grid() -> list[GridScenario]:
    return [item for item in decision_grid() if item.name in _NAMES]


def _clock() -> datetime:
    return datetime(2026, 12, 1, 3, 0, tzinfo=UTC)


def _execute(out: Path, *, base_seed: int = 0) -> RunResult:
    return execute(
        repo_root=REPO_ROOT,
        mode=Mode.PILOT,
        policy_version=5,
        base_seed=base_seed,
        out=out,
        grid=_grid(),
        replicates=2,
        now=_clock,
    )


def test_a_small_grid_writes_the_five_files_and_reproduces(tmp_path: Path) -> None:
    first = _execute(tmp_path / "first")
    names = sorted(path.name for path in first.out.iterdir())
    assert names == [
        "config.yaml",
        "index.html",
        "provenance.json",
        "replicates.jsonl",
        "summary.json",
    ]
    lines = (first.out / "replicates.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines]
    assert [(row["scenario"], row["replicate"]) for row in rows] == [
        (item.name, index) for item in _grid() for index in range(2)
    ]
    config = yaml.safe_load((first.out / "config.yaml").read_text(encoding="utf-8"))
    assert config["replicates_per_scenario"] == 2
    assert config["policy"]["version"] == 5
    assert [item["name"] for item in config["scenarios"]] == [item.name for item in _grid()]
    assert config_hash(config) == first.summary["config_hash"]
    summary = json.loads((first.out / "summary.json").read_text(encoding="utf-8"))
    assert summary == first.summary
    assert [entry["replicates"] for entry in summary["scenarios"]] == [2, 2, 2]
    provenance = json.loads((first.out / "provenance.json").read_text(encoding="utf-8"))
    assert provenance["policy"]["digest"] == summary["policy"]["digest"]
    assert set(provenance["scenario_seconds"]) == set(_NAMES)
    assert provenance["verdict_hash"] == summary["verdict_hash"]
    page = (first.out / "index.html").read_text(encoding="utf-8")
    assert "参考で、固定した基準ではありません" in page

    # 同じ設定と seed なら要約（判定の列のハッシュを含む）が一致する（D31 の仮置き 15）。
    second = _execute(tmp_path / "second")
    assert second.summary == first.summary
    other = _execute(tmp_path / "other", base_seed=1)
    assert other.summary["config_hash"] != first.summary["config_hash"]


def test_the_run_refuses_to_overwrite_or_to_write_into_real_places(tmp_path: Path) -> None:
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "keep.txt").write_text("x", encoding="utf-8")
    with pytest.raises(OutputExistsError):
        _execute(busy)
    assert sorted(path.name for path in busy.iterdir()) == ["keep.txt"]
    with pytest.raises(OutputLocationError):
        _execute(REPO_ROOT / "research" / "evaluation_discrimination_test")
    assert not (REPO_ROOT / "research" / "evaluation_discrimination_test").exists()
