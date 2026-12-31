"""両方の組を計算する版の保存物を固定値と比べる（D68 第5.2節の「『満たす』の場面」）。

標準の組が「満たす」の版と、比較の基準の版は、候補の組も計算する。その 2 つの保存物が、いつも両方の
組を計算していたとき（main e1ff5374）と同じであることを固定する。変わってよいのは、試行台帳の行の
形式版だけである。

- `meets`: 用途が共通基準の判定の研究ポリシー（条件の線は `meeting_lines` のとおり緩める）で、標準の
  組も候補の組も「満たす」。
- `baseline_case`: 比較の基準の実験。標準の組は満たさないが、候補の組も計算する。

期間の分け方は並列で実行できる物なので、`meets` は並列の実行とも比べる。場面の足は、取引が起きる
人工の価格表（`trending_workspaces`）。比べ方は `test_search_artifact_identity.py` と同じで、
期待値は `tests/golden/search/expected_both/`。採用審査から最終検証の前の再計算までは
`test_final_run.py` が、同じく本当に「満たす」になる版で通す。

人工データだけを使う（実価格・成績は読まない）。
"""

from __future__ import annotations

import difflib
import json
import secrets
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app import composition, parallel_search
from tests.fixtures.acceptance.t02_workspace import (
    T02Workspace,
    build_workspace,
    install_candidate,
)
from tests.fixtures.backtest.harness import CODE_DIGEST, ENV_DIGEST, LOCK_DIGEST
from tests.fixtures.evaluation.research_policies import (
    TEST_BASIS_V4,
    append_registry_entry,
    meeting_lines,
    policy_v3_text,
    write_policy,
)
from tests.fixtures.evaluation.search_experiments import (
    TWO_FOLD_SPLIT,
    install_policy_v3,
    write_search_experiment,
)
from tests.integration.app.test_search_artifact_identity import (
    AXES_ONE,
    FIXED_CODE_VERSION,
    FIXED_NONCE_BYTE,
    _cli,
    _observe,
    _Observed,
    _reset_ledger,
    _tree_problems,
    _version,
)
from tests.integration.app.test_search_artifact_identity_trending import (
    _FOLD_HEADER,
    _rows_after,
    trending_workspaces,
)

GOLDEN: Final = Path(__file__).resolve().parents[2] / "golden/search/expected_both"

#: 2 fold の分け方（選定 6 日・検証 3 日。検証の区間が別の fold の選定の区間と重ならない）。
SPLIT: Final = TWO_FOLD_SPLIT.replace('train_length: "4d"', 'train_length: "6d"').replace(
    'validation_length: "4d"', 'validation_length: "3d"'
)
#: 場面の名前（実験の名前と同じ）と、研究ポリシーの版。
SCENES: Final[Mapping[str, int]] = {"meets": 5, "baseline_case": 3}
#: 場面ごとの、レポートの組の判定の行。
VERDICTS: Final[Mapping[str, tuple[str, ...]]] = {
    "meets": (
        "- 組の判定: 共通基準を満たす（`MEETS_STANDARD`）",
        "- 標準の組（standard）の判定: 共通基準を満たす（`MEETS_STANDARD`）",
        "- 候補の組（candidate）の判定: 共通基準を満たす（`MEETS_STANDARD`）",
    ),
    "baseline_case": (
        "- 標準の組（standard）の判定: 機構の確認: 証拠不足（`INSUFFICIENT_EVIDENCE`）",
        "- 候補の組（candidate）の判定: 機構の確認: 証拠不足（`INSUFFICIENT_EVIDENCE`）",
    ),
}


@dataclass(frozen=True)
class _Scenes:
    workspace: T02Workspace
    root: Path
    observed: Mapping[str, _Observed]


def _workspace(root: Path) -> T02Workspace:
    with trending_workspaces(), pytest.MonkeyPatch.context() as patch:
        patch.setattr(composition, "code_version", lambda: FIXED_CODE_VERSION)
        built = build_workspace(root / "workspace")
        candidate = install_candidate(built, root / "candidate")
    install_policy_v3(built.repo, split=SPLIT)
    basis = TEST_BASIS_V4.replace("1" * 64, built.snapshot_id).replace("2" * 64, candidate)
    common = {"split": SPLIT, "purpose": "  purpose: STANDARD", "basis": basis}
    text = policy_v3_text(version=5, replace={**meeting_lines(5), **common})
    write_policy(built.repo, "research_policy", 5, text)
    append_registry_entry(built.repo, "research_policy", 5)
    for name, version in SCENES.items():
        write_search_experiment(
            built.repo,
            f"{name}.yaml",
            experiment_id=name,
            axes=AXES_ONE,
            max_trials=2,
            policy_version=version,
        )
    (built.repo / "research").mkdir(exist_ok=True)
    return built


def _run(workspace: T02Workspace, name: str, out: Path, mode: str) -> _Observed:
    _reset_ledger(workspace)
    argv = ["experiment", "run"]
    argv += ["--experiment", str(workspace.repo / "configs/experiments" / f"{name}.yaml")]
    argv += ["--snapshots", str(workspace.repo / "data/snapshots"), "--out", str(out)]
    argv += ["--repo-root", str(workspace.repo), "--variant-mode", mode]
    assert _cli(argv) == 0, name
    return _observe(workspace, _version(out, name))


@pytest.fixture(scope="module")
def fixed() -> Iterator[None]:
    """実行ごと・環境ごとに変わる値を固定し、空きメモリは並列に足りることにする。"""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(composition, "code_digest", lambda: CODE_DIGEST)
        patch.setattr(composition, "env_digest", lambda: ENV_DIGEST)
        patch.setattr(composition, "lock_digest", lambda repo_root: LOCK_DIGEST)
        patch.setattr(secrets, "token_hex", lambda size: FIXED_NONCE_BYTE * size)
        patch.setattr(parallel_search, "free_memory_bytes", lambda: 1 << 50)
        yield


@pytest.fixture(scope="module")
def scenes(fixed: None, tmp_path_factory: pytest.TempPathFactory) -> _Scenes:
    root = tmp_path_factory.mktemp("search-both")
    workspace = _workspace(root)
    observed = {name: _run(workspace, name, root / name, "serial") for name in SCENES}
    return _Scenes(workspace=workspace, root=root, observed=observed)


def _expected(name: str) -> dict[str, object]:
    loaded: dict[str, object] = json.loads(
        (GOLDEN / f"search_{name}.json").read_text(encoding="utf-8")
    )
    return loaded


@pytest.mark.parametrize("name", SCENES)
def test_the_version_directory_and_the_ledger_match_the_golden(name: str, scenes: _Scenes) -> None:
    seen, expected = scenes.observed[name].golden(), _expected(name)
    if seen != expected:
        lines = [f"探索の実験の保存物が期待値（expected_both/search_{name}.json）と違う:"]
        lines += _tree_problems(seen, expected)
        lines += ["観測値:", json.dumps(seen, ensure_ascii=False, indent=2, sort_keys=True)]
        pytest.fail("\n".join(lines))


@pytest.mark.parametrize("name", SCENES)
def test_the_report_matches_the_golden_text(name: str, scenes: _Scenes) -> None:
    seen = scenes.observed[name].report.decode("utf-8")
    assert [line for line in VERDICTS[name] if line not in seen.splitlines()] == []
    expected = (GOLDEN / f"search_{name}_report.md").read_text(encoding="utf-8")
    difference = "\n".join(
        difflib.unified_diff(expected.splitlines(), seen.splitlines(), lineterm="")
    )
    assert seen == expected, difference


@pytest.mark.parametrize("name", SCENES)
def test_the_golden_has_trades_in_both_variants(name: str) -> None:
    """期待値の報告で、両方の組の検証区間（2 組 × 2 fold）に取引があり、純損益が 0 でない。"""
    text = (GOLDEN / f"search_{name}_report.md").read_text(encoding="utf-8")
    rows = list(_rows_after(text, _FOLD_HEADER))
    assert len(rows) == 4 and all(row[2].isdigit() and int(row[2]) >= 1 for row in rows), rows
    assert all(Decimal(row[3].removesuffix(" JPY")) != 0 for row in rows), rows


def test_the_parallel_run_writes_the_same_files(scenes: _Scenes) -> None:
    """標準の組の判定の後に、候補の組も 2 つの子プロセスへ分けて計算する。"""
    parallel = _run(scenes.workspace, "meets", scenes.root / "parallel", "parallel")
    assert parallel.golden() == _expected("meets")
    assert parallel.report == scenes.observed["meets"].report
