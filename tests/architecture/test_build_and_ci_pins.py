"""組み立てのツールと、CI が使う部品・uv の版が固定されていること。

決めは D01 §11・D02 §9.4・D08 §12 の【2026-12-27 注記】にある。

`uv.lock` が固定するのは、実行と開発に使う部品だけである。このリポジトリ自身を組み立てるツール
（`[build-system]`）と、CI が取り込む部品・uv は固定しないので、書いた所で版を決めておかないと、同じ
コミットでも実行した日によって違う版が選ばれる。

CI の静的検査は、`uv.lock` が `pyproject.toml` と合っていることも確かめる（D02 §9.4）。
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((REPO_ROOT / ".github" / "workflows").glob("*.y*ml"))

#: 組み立てのツール（hatchling）、それが引く部品、uv が `src/` を直接指す形で入れるときに要る部品。
BUILD_TOOLS = {
    "editables",
    "hatchling",
    "packaging",
    "pathspec",
    "pluggy",
    "tomlkit",
    "trove-classifiers",
}

#: `名前==版` だけを許す（範囲・`==1.*` のような曖昧な版・印つきの書き方は固定に数えない）。
_PINNED = re.compile(r"(?P<name>[a-z0-9]+(?:-[a-z0-9]+)*)==[0-9]+(?:\.[0-9]+)*")
#: `部品@40 桁のコミット # v1.2.3`。横の注記は、人間がどの版かを読むためのもの。
_PINNED_PART = re.compile(r"(?P<part>[\w.-]+/[\w./-]+)@(?P<commit>[0-9a-f]{40}) # v\d+\.\d+\.\d+")

each_workflow = pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)


def _workflow(path: Path) -> dict[str, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _steps(path: Path) -> list[dict[str, Any]]:
    return [step for job in _workflow(path)["jobs"].values() for step in job["steps"]]


def _uses(path: Path) -> list[str]:
    """`uses:` に書いた文（横の注記も含む）。注記は YAML の読み手が捨てるので、行のまま読む。"""
    text = path.read_text(encoding="utf-8")
    found = [match.strip() for match in re.findall(r"^\s*(?:- )?uses:(.*)$", text, re.MULTILINE)]
    assert len(found) == sum("uses" in step for step in _steps(path))
    return found


def test_every_build_requirement_is_pinned() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    requires = pyproject["build-system"]["requires"]
    matches = {entry: _PINNED.fullmatch(entry) for entry in requires}
    assert [entry for entry, match in matches.items() if match is None] == []
    assert {match["name"] for match in matches.values() if match is not None} == BUILD_TOOLS


def test_every_workflow_is_checked() -> None:
    assert [path.name for path in WORKFLOWS] == ["ci.yml", "ledger.yml", "macos-arm64.yml"]


def test_every_ci_part_is_pinned_to_one_commit() -> None:
    commits: dict[str, set[str]] = {}
    for path in WORKFLOWS:
        for entry in _uses(path):
            match = _PINNED_PART.fullmatch(entry)
            assert match is not None, f"{path.name}: {entry}"
            commits.setdefault(match["part"], set()).add(match["commit"])
    assert commits.keys() == {"actions/checkout", "astral-sh/setup-uv"}
    assert {part: len(found) for part, found in commits.items()} == dict.fromkeys(commits, 1)


def test_every_ci_step_uses_the_same_exact_uv() -> None:
    """uv を入れる段は、どれも同じ 1 つの正確な版（`1.2.3` の形）を使う。"""
    setups = [
        (path.name, str(step.get("with", {}).get("version")))
        for path in WORKFLOWS
        for step in _steps(path)
        if "/setup-uv@" in step.get("uses", "")
    ]
    assert {name for name, _ in setups} == {path.name for path in WORKFLOWS}
    versions = {version for _, version in setups}
    assert len(versions) == 1, setups
    (version,) = versions
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), version


@each_workflow
def test_the_workflows_can_only_read_the_repository(path: Path) -> None:
    workflow = _workflow(path)
    assert workflow["permissions"] == {"contents": "read"}
    assert [name for name, job in workflow["jobs"].items() if "permissions" in job] == []


def test_the_static_job_rejects_a_stale_lock_file() -> None:
    (ci,) = [path for path in WORKFLOWS if path.name == "ci.yml"]
    runs = [step.get("run", "") for step in _workflow(ci)["jobs"]["static"]["steps"]]
    assert [run for run in runs if run.startswith("uv sync")] == ["uv sync --locked"]


@each_workflow
def test_uv_run_never_rewrites_the_lock_file(path: Path) -> None:
    """付け忘れた `uv run` は、`uv.lock` を黙って作り直し、確かめていない版で実行される。"""
    found = [
        line.strip()
        for step in _steps(path)
        for line in step.get("run", "").splitlines()
        if re.search(r"\buv run\b", line)
    ]
    assert found
    assert [line for line in found if not re.search(r"uv run --(frozen|no-project)\b", line)] == []
