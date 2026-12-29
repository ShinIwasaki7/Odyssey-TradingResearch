"""Voyager Research Engine のコマンド `launchd-plist` のテスト（定義の検索の道筋 PATH）。

launchd の既定の PATH には `uv`・`gh`・`claude` が無いので、定義は `EnvironmentVariables` の
`PATH` を持つ（通しの検証の手入れ 1 件目）。
"""

from __future__ import annotations

import plistlib
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from tools.ops.research_runner import cli
from tools.ops.research_runner.cli import (
    LABEL,
    RUNNER_TOOLS,
    SYSTEM_PATH,
    launchd_path,
    plist_text,
)

SYSTEM = ":".join(SYSTEM_PATH)


def _which(found: dict[str, str]) -> Callable[[str], str | None]:
    return found.get


def test_runner_tools_cover_uv_and_allowed_programs() -> None:
    assert set(RUNNER_TOOLS) == {"uv", "git", "gh", "claude"}
    assert RUNNER_TOOLS[0] == "uv"


def test_launchd_path_puts_system_dirs_first_without_duplicates() -> None:
    found = {
        "uv": "/usr/local/bin/uv",
        "gh": "/usr/local/bin/gh",
        "claude": "/Users/u/.nvm/versions/node/v20/bin/claude",
        "git": "/usr/bin/git",
    }
    path, missing = launchd_path(_which(found))
    assert missing == ()
    # システムの場所が先（人間の決定 2026-12-01）。/usr/bin は 2 度書かない。
    assert path == SYSTEM + ":/usr/local/bin:/Users/u/.nvm/versions/node/v20/bin"
    assert path.split(":")[: len(SYSTEM_PATH)] == list(SYSTEM_PATH)


def test_launchd_path_reports_missing_tools() -> None:
    path, missing = launchd_path(_which({"uv": "/opt/homebrew/bin/uv", "git": "/usr/bin/git"}))
    assert set(missing) == {"gh", "claude"}
    assert path == SYSTEM + ":/opt/homebrew/bin"


def test_launchd_path_with_no_tools_is_system_path() -> None:
    path, missing = launchd_path(_which({}))
    assert path == SYSTEM
    assert set(missing) == set(RUNNER_TOOLS)


@pytest.mark.parametrize("relative", ["./gh", "gh", "bin/gh"])
def test_launchd_path_treats_relative_result_as_missing(relative: str) -> None:
    found = {tool: f"/t/{tool}" for tool in RUNNER_TOOLS} | {"gh": relative}
    path, missing = launchd_path(_which(found))
    assert missing == ("gh",)
    assert path == SYSTEM + ":/t"
    assert all(part.startswith("/") for part in path.split(":"))


def test_plist_text_is_a_plist_with_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo & <x>"
    text = plist_text(repo, path=SYSTEM + ":/a/b")
    data = plistlib.loads(text.encode())
    assert data["Label"] == LABEL
    assert data["EnvironmentVariables"] == {"PATH": SYSTEM + ":/a/b"}
    assert data["ProgramArguments"][:2] == ["/usr/bin/env", "uv"]
    assert data["ProgramArguments"][-1] == str(repo)
    assert data["WorkingDirectory"] == str(repo)
    assert data["StartInterval"] == 300


def test_plist_text_escapes_special_characters_in_path(tmp_path: Path) -> None:
    path = SYSTEM + ":/Users/a & b/<bin>"
    text = plist_text(tmp_path, path=path)
    assert "&amp;" in text and "&lt;bin&gt;" in text
    assert plistlib.loads(text.encode())["EnvironmentVariables"]["PATH"] == path


@pytest.mark.parametrize(
    "found",
    [
        {"uv": "/usr/local/bin/uv", "git": "/usr/bin/git"},
        {"uv": "/usr/local/bin/uv", "git": "/usr/bin/git", "gh": "./gh", "claude": "claude"},
    ],
)
def test_main_stops_without_plist_on_missing_tools(
    found: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(shutil, "which", _which(found))
    assert cli.main(["launchd-plist", "--repo", str(tmp_path)]) == 2
    out, err = capsys.readouterr()
    assert out == ""
    lines = err.strip().splitlines()
    assert len(lines) == 1
    assert "claude" in lines[0] and "gh" in lines[0]
    assert "uv" not in lines[0] and "git" not in lines[0]


def test_main_writes_plist_and_is_silent_on_stderr_when_all_tools_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    found = {tool: f"/t/{tool}" for tool in RUNNER_TOOLS}
    monkeypatch.setattr(shutil, "which", _which(found))
    assert cli.main(["launchd-plist", "--repo", str(tmp_path)]) == 0
    out, err = capsys.readouterr()
    assert err == ""
    assert plistlib.loads(out.encode())["EnvironmentVariables"]["PATH"] == SYSTEM + ":/t"
