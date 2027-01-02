"""研究画面（`tools/viewer/`）と運用のツール（`tools/ops/`。Voyager Research Engine を含む）が、
AWS を使うコードを import しないこと（D71 第3.11.5節の (2)）。

import の契約（`lint-imports`）は `src/` の中だけを見るので、`tools/` はここで見る。import の文を
構文木で読む（関数の中の import も見る。別のモジュールを通した import は見ない）。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FOLDERS = (ROOT / "tools" / "viewer", ROOT / "tools" / "ops")
FORBIDDEN = ("boto3", "botocore", "tools.cloud", "tools.ops.research_runner.cloud")


def _imported(source: str, package: str) -> set[str]:
    """import の文が指す名前（`from a import b` は `a` と `a.b`。相対の import は直す）。"""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".")
                base = ".".join([*parts[: len(parts) - node.level + 1], *filter(None, [base])])
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return names


def _forbidden(names: set[str]) -> set[str]:
    return {name for name in names for top in FORBIDDEN if f"{name}.".startswith(f"{top}.")}


@pytest.mark.parametrize("folder", FOLDERS, ids=["viewer", "ops"])
def test_the_tools_do_not_import_aws_code(folder: Path) -> None:
    files = sorted(folder.rglob("*.py"))
    names = {path.relative_to(folder).as_posix() for path in files}
    expected = {
        "viewer": {"progress_page.py"},
        "ops": {"research_runner/runner.py", "baselines/prereg.py"},
    }
    assert expected[folder.name] <= names
    found = {
        path.relative_to(ROOT).as_posix(): bad
        for path in files
        if (
            bad := _forbidden(
                _imported(
                    path.read_text(encoding="utf-8"),
                    ".".join(path.parent.relative_to(ROOT).parts),
                )
            )
        )
    }
    assert found == {}


@pytest.mark.parametrize(
    "source",
    [
        "import boto3",
        "def f():\n    from botocore.config import Config",
        "from tools.ops.research_runner import cloud",
        "from tools.ops.research_runner.cloud import JobStore",
        "from tools.cloud.compute_agent import job",
        "from ..cloud import spread_transfer",
        "from .. import cloud",
    ],
)
def test_the_check_sees_every_form_of_import(source: str) -> None:
    assert _forbidden(_imported(source, "tools.viewer"))


def test_the_check_allows_the_place_records() -> None:
    allowed = "from tools.ops.research_runner.compute import PLACE_AWS, PlaceStore"
    assert not _forbidden(_imported(allowed, "tools.viewer"))
