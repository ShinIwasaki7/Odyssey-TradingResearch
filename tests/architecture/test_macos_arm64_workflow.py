"""Apple シリコンの macOS で固定値のテストを実行するワークフローの形（D71 第3.7節の 1）。"""

from __future__ import annotations

import fnmatch
import functools
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from tools.ci.reach import ReachGraph
from tools.ops.research_runner.adapters import BODY_WORKFLOW, REQUIRED_CHECKS

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ".github/workflows/macos-arm64.yml"


def _workflow() -> dict[Any, Any]:
    loaded = yaml.safe_load((REPO_ROOT / WORKFLOW).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


@functools.cache
def _paths() -> list[str]:
    triggers = _workflow()[True]  # YAML は鍵の `on` を真偽値に読む
    assert triggers.keys() == {"push", "pull_request"}
    assert triggers["push"]["branches"] == ["main"]
    assert triggers["push"]["paths"] == triggers["pull_request"]["paths"]
    return list(triggers["pull_request"]["paths"])


def _starts(path: str) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in _paths())


def test_the_workflow_is_not_a_required_check() -> None:
    """本体の CI の行とも必須の検査とも読まれない名前を持つ。"""
    workflow = _workflow()
    assert workflow["name"] != BODY_WORKFLOW
    assert not {job["name"] for job in workflow["jobs"].values()} & set(REQUIRED_CHECKS)


def _tests() -> list[str]:
    """job が pytest に渡すファイルとフォルダ。"""
    (job,) = _workflow()["jobs"].values()
    commands = [step["run"] for step in job["steps"] if "run" in step]
    return str(commands[-1]).removeprefix("uv run --frozen pytest -q ").split()


def test_the_job_runs_the_same_tests_as_the_aws_self_check() -> None:
    tests = _tests()
    template = (REPO_ROOT / "tools/cloud/aws/odyssey_foundation.yaml").read_text(encoding="utf-8")
    (selfcheck,) = re.findall(r"pytest -q -p no:cacheprovider (.*?) > ", template)
    assert tests == selfcheck.split()
    assert all((REPO_ROOT / path).exists() for path in tests)


def test_no_failure_is_hidden() -> None:
    (job,) = _workflow()["jobs"].values()
    for part in (job, *job["steps"]):
        assert not {"continue-on-error", "if"} & part.keys()


@pytest.mark.parametrize(
    "path",
    [
        "research/trial_ledger.jsonl",
        "research/hypotheses/queue/some_card.yaml",
        "research/loops/some_card/prereg_v1.yaml",
        "research/candidate_fixes/some_card.yaml",
        "configs/experiments/some_card_usdjpy.yaml",
        "configs/strategies/some_card_usdjpy_v1.yaml",
        "configs/experiments/baseline_some_key.yaml",
        "research/baselines/baseline_some_key/prereg.yaml",
    ],
)
def test_routine_pull_requests_do_not_start_it(path: str) -> None:
    """Voyager Research Engine は、必須でない検査でも、落ちると定型 PR の merge を頼まない。"""
    assert not _starts(path)


@pytest.mark.parametrize(
    "path",
    [
        WORKFLOW,
        "uv.lock",
        "src/odyssey_fx/app/composition.py",
        "tests/golden/search/expected/search_v5.json",
        "conftest.py",
        "tools/ci/repo_inputs.py",
        "tools/ops/research_runner/state.py",
        "tools/ops/swap_ingest/stages.py",
        "tools/ops/swap_discrepancy/helpers.py",
        "configs/policies/research/research_policy_v1.yaml",
        "configs/experiments/strategy_b_t02_none.yaml",
    ],
)
def test_changes_that_can_move_the_results_start_it(path: str) -> None:
    assert _starts(path)


def test_every_module_the_tests_import_starts_it() -> None:
    """job のテストと `conftest.py` から import をたどって届くファイルが、全部 paths に当たる。"""
    graph = ReachGraph(REPO_ROOT, [])
    waiting = ["conftest.py", "tests/conftest.py"]
    for given in _tests():
        path = REPO_ROOT / given
        found = path.rglob("*.py") if path.is_dir() else [path]
        waiting += [item.relative_to(REPO_ROOT).as_posix() for item in found]
    reached = graph._closure(waiting, (graph._imports,))
    # 実行中に読み込まれたことを記録で確かめた物が、たどった結果にもある。
    assert {"tools/ci/reach.py", "tools/ops/research_runner/reasons.py"} <= reached
    assert sorted(path for path in reached if not _starts(path)) == []


def test_every_listed_path_exists() -> None:
    assert [pattern for pattern in _paths() if not any(REPO_ROOT.glob(pattern))] == []
