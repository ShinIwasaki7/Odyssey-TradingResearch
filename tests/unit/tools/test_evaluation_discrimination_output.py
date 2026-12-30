"""見分ける力の検査の出力先の守りと保存先のフォルダ（D31 §6.1。受入テスト DC-8
と `.gitignore` の 1 行）。

一時ディレクトリを人工のリポジトリのルートディレクトリにして確かめる。
本物の `runs/`・`research/`・`data/` には
触れない。
"""

from __future__ import annotations

import shutil
import subprocess
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from tools.evaluation_checks.output_guard import (
    OUTPUT_ROOT,
    OutputLocationError,
    check_output_dir,
    default_output_dir,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    "relative",
    [
        "runs/experiments",
        "runs/experiments/card-x/v1",
        "research",
        "research/hypotheses/x",
        "data",
        "data/snapshots/s1",
        "checks/../data/x",
    ],
)
def test_dc8_outputs_under_the_real_ledgers_and_artifacts_are_refused(
    tmp_path: Path, relative: str
) -> None:
    with pytest.raises(OutputLocationError):
        check_output_dir(Path(relative), tmp_path)
    with pytest.raises(OutputLocationError):
        check_output_dir(tmp_path / relative, tmp_path)


def test_dc8_a_symbolic_link_into_data_is_refused(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "checks").mkdir()
    link = tmp_path / "checks" / "link"
    link.symlink_to(tmp_path / "data", target_is_directory=True)
    with pytest.raises(OutputLocationError):
        check_output_dir(link / "x", tmp_path)


@pytest.mark.parametrize(
    "relative",
    [
        "checks/evaluation_discrimination/20261201T000000Z_0123abcd",
        "runs/other",
        "runs/experimentsX",
        "database",
    ],
)
def test_dc8_other_outputs_are_accepted(tmp_path: Path, relative: str) -> None:
    assert check_output_dir(Path(relative), tmp_path) == (tmp_path / relative).resolve()


def test_default_output_dir_names_the_utc_time_and_the_hash(tmp_path: Path) -> None:
    now = datetime(2026, 12, 1, 9, 30, 5, tzinfo=timezone(timedelta(hours=9)))
    found = default_output_dir(tmp_path, config_hash="0123456789abcdef" * 4, now=now)
    assert found == (tmp_path / OUTPUT_ROOT / "20261201T003005Z_01234567").resolve()
    with pytest.raises(ValueError):
        default_output_dir(tmp_path, config_hash="XYZ", now=now)
    with pytest.raises(ValueError):
        default_output_dir(tmp_path, config_hash="0123abcd", now=datetime(2026, 12, 1))
    assert default_output_dir(
        tmp_path, config_hash="0123abcd", now=datetime(2026, 12, 1, tzinfo=UTC)
    )


def test_default_output_dir_is_the_same_for_a_relative_repo_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "repo").mkdir()
    monkeypatch.chdir(tmp_path)
    now = datetime(2026, 12, 1, tzinfo=UTC)
    relative = default_output_dir(Path("repo"), config_hash="0123abcd", now=now)
    absolute = default_output_dir(tmp_path / "repo", config_hash="0123abcd", now=now)
    assert relative == absolute
    assert absolute == (tmp_path / "repo" / OUTPUT_ROOT / "20261201T000000Z_0123abcd").resolve()


def _ignored(path: str) -> bool:
    found = subprocess.run(
        ["git", "check-ignore", "--no-index", "-v", path],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if found.returncode == 1:
        return False
    assert found.returncode == 0, found.stderr
    rule = found.stdout.split("\t", 1)[0].split(":", 2)[2]
    return not rule.startswith("!")


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not available")
def test_the_results_are_outside_version_control() -> None:
    assert _ignored("checks/evaluation_discrimination/20261201T000000Z_0123abcd/summary.json")
    # リポジトリのルートディレクトリの checks/ だけを指し、他の階層の checks/ を巻き込まない。
    assert not _ignored("tests/unit/checks/test_x.py")
