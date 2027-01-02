"""版のディレクトリなどの、手元のファイルの読み口（`store`）のテスト。中身は人工の文字列だけ。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tools.ops.research_runner.store import (
    LocalStore,
    StoreUnavailable,
    VersionDir,
    check_key,
    version_prefix,
)


def _put(root: Path, name: str, data: bytes = b"x") -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_a_file_is_read_by_its_name_from_the_root(tmp_path: Path) -> None:
    store = LocalStore(tmp_path)
    _put(tmp_path, "runs/experiments/e/v1/report.md", b"report")
    assert store.read("runs/experiments/e/v1/report.md") == b"report"
    assert store.read("runs/experiments/e/v1/absent.md") is None
    assert store.read("runs/experiments/e/v1") is None  # ディレクトリは物でない


def test_a_version_dir_uses_names_relative_to_the_version(tmp_path: Path) -> None:
    _put(tmp_path, "runs/experiments/e/v2/search/ledger_execution.json", b"b")
    _put(tmp_path, "runs/experiments/e/v2/launch.json", b"{}")
    _put(tmp_path, "runs/experiments/e/v20/launch.json", b"{}")
    version = LocalStore(tmp_path).version_dir("e", 2)
    assert version.path == tmp_path / "runs" / "experiments" / "e" / "v2"
    assert version.key("launch.json") == "runs/experiments/e/v2/launch.json"
    assert version.list() == ("launch.json", "search/ledger_execution.json")
    assert version.read("search/ledger_execution.json") == b"b"
    assert LocalStore(tmp_path).version_dir("e", 3).list() == ()


def test_a_path_in_the_state_is_read_inside_and_outside_the_root(tmp_path: Path) -> None:
    store = LocalStore(tmp_path / "repo")
    inside = store.at_path(tmp_path / "repo" / "runs" / "experiments" / "e" / "v1")
    assert inside == store.version_dir("e", 1)
    outside = store.at_path(tmp_path / "other")
    assert (outside.path, outside.key("a.txt")) == (tmp_path / "other", "a.txt")


def test_links_are_not_followed(tmp_path: Path) -> None:
    outside = _put(tmp_path, "outside/secret.txt")
    version: VersionDir = LocalStore(tmp_path).version_dir("e", 1)
    _put(version.path, "real.txt")
    os.symlink(outside, version.path / "link.txt")
    os.symlink(outside.parent, version.path / "folder")
    assert version.list() == ("real.txt",)
    with pytest.raises(StoreUnavailable, match="リンク"):
        version.read("link.txt")


@pytest.mark.parametrize(
    "key", ["", "/abs", "a/../b", "a//b", "a/./b", "a/", "..", "a\\b"], ids=repr
)
def test_bad_object_names_are_refused(key: str) -> None:
    with pytest.raises(ValueError, match="物の名前の形が違う"):
        check_key(key)
    with pytest.raises(ValueError, match="物の名前の形が違う"):
        version_prefix(f"{key}/", 1)
