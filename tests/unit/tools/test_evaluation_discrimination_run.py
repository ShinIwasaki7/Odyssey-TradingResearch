"""見分ける力の検査の格子の実行と 5 つのファイル（D31 §4.2・§6.1）。

小さな格子（3 組 × 2 回）だけを一時ディレクトリへ実行する（D31 の仮置き 14）。本物の
`runs/`・`research/`・`data/` と既定の保存先のフォルダ `checks/` には書かない。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from tools.evaluation_checks.grid import GridScenario, Mode, decision_grid, select_scenarios
from tools.evaluation_checks.judge import load_policy, run_replicates
from tools.evaluation_checks.output_guard import OutputLocationError
from tools.evaluation_checks.reference import (
    MATCH,
    MISMATCH,
    NOT_COMPARABLE,
    ReferenceLocationError,
    compare_with_reference,
    load_reference,
)
from tools.evaluation_checks.run import (
    OutputExistsError,
    RunResult,
    config_hash,
    execute,
    main,
)

# 存在の確認だけなので守りのフックは拾わない。手で申告する（D52 第4.4節）。
pytestmark = pytest.mark.repo_inputs("research/evaluation_discrimination_test/")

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


# --- 格子の一部だけの実行と前の実行との照合（D31-8 = (a)。D31 §5） ------------------------

_PARTIAL = ("main-s0.3-f50-t6", "decline-s0.3-f50-t6-fold2", "decline-s0.3-f50-t6-fold4")


def _partial(out: Path, *, reference: Path | None, base_seed: int = 0) -> RunResult:
    return execute(
        repo_root=REPO_ROOT,
        mode=Mode.PILOT,
        policy_version=5,
        base_seed=base_seed,
        out=out,
        grid=select_scenarios(_PARTIAL),
        replicates=2,
        reference=reference,
        now=_clock,
    )


def test_a_partial_run_matches_the_shared_scenario_of_an_earlier_run(tmp_path: Path) -> None:
    earlier = _execute(tmp_path / "earlier")
    result = _partial(tmp_path / "partial", reference=earlier.out)
    check = result.reference_check
    assert check is not None
    assert check["all_match"] is True
    assert [(row["name"], row["status"]) for row in check["scenarios"]] == [
        ("main-s0.3-f50-t6", MATCH)
    ]
    earlier_entry = next(
        entry for entry in earlier.summary["scenarios"] if entry["name"] == "main-s0.3-f50-t6"
    )
    assert check["scenarios"][0]["expected"] == earlier_entry["verdict_hash"]

    provenance = json.loads((result.out / "provenance.json").read_text(encoding="utf-8"))
    assert provenance["scenario_selection"] == list(_PARTIAL)
    assert provenance["reference_check"] == check
    assert [item["baseline"] for item in result.summary["declines"]] == [
        "main-s0.3-f50-t6",
        "main-s0.3-f50-t6",
    ]
    page = (result.out / "index.html").read_text(encoding="utf-8")
    assert "格子の一部だけの実行" in page
    assert "前の実行との照合" in page
    assert "一致" in page
    assert page.count("<code>main-s0.3-f50-t6</code>") >= 3

    # 全組の実行（既定の格子）は一部の実行の印を持たない。
    full = json.loads((earlier.out / "provenance.json").read_text(encoding="utf-8"))
    assert full["reference_check"] is None

    # 実行の設定が違えば「比べられない」で、全体は一致にならない。
    other = _partial(tmp_path / "other", reference=earlier.out, base_seed=1)
    assert other.reference_check is not None
    assert other.reference_check["all_match"] is False
    assert other.reference_check["scenarios"][0]["status"] == NOT_COMPARABLE

    # 前の実行の判定の列のハッシュが違えば「不一致」。
    summary_path = earlier.out / "summary.json"
    tampered = json.loads(summary_path.read_text(encoding="utf-8"))
    for entry in tampered["scenarios"]:
        entry["verdict_hash"] = "00" * 32
    summary_path.write_text(json.dumps(tampered), encoding="utf-8")
    config = yaml.safe_load((result.out / "config.yaml").read_text(encoding="utf-8"))
    found = compare_with_reference(
        load_reference(earlier.out, REPO_ROOT), document=config, summary=result.summary
    )
    assert found["scenarios"][0]["status"] == MISMATCH
    assert found["all_match"] is False


def test_the_strong_baseline_reproduces_the_first_v04_production_replicates() -> None:
    """比べる元は D31 v0.4 の本番と同じ seed・同じ判定（本番の `replicates.jsonl` の先頭 3 行）。"""
    (item,) = select_scenarios(["main-s0.3-f50-t6"])
    policy = load_policy(REPO_ROOT, 5)
    found = run_replicates(
        policy.standard, item.scenario, scenario_index=item.index, replicates=3, base_seed=0
    )
    assert [(row.seed, row.combined_verdict) for row in found] == [
        (4050222371995715642, "BELOW_STANDARD"),
        (11863618634295772147, "MEETS_STANDARD"),
        (13374191815733143825, "MEETS_STANDARD"),
    ]


def test_a_partial_run_needs_the_baseline_of_each_decline(tmp_path: Path) -> None:
    (decline,) = [item for item in decision_grid() if item.name == "decline-s0.3-f50-t6-fold4"]
    with pytest.raises(ValueError, match="baselines are not in the grid"):
        execute(
            repo_root=REPO_ROOT,
            mode=Mode.PILOT,
            policy_version=5,
            base_seed=0,
            out=tmp_path / "x",
            grid=[decline],
            replicates=1,
            now=_clock,
        )
    assert not (tmp_path / "x").exists()


def test_the_reference_run_is_never_read_from_real_places() -> None:
    for root in ("runs", "research", "data"):
        with pytest.raises(ReferenceLocationError):
            load_reference(REPO_ROOT / root / "anything", REPO_ROOT)


def test_the_command_line_refuses_unknown_scenarios(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["--mode", "pilot", "--scenarios", "nope"])
    assert stopped.value.code == 2
    assert "unknown scenario names" in capsys.readouterr().err
