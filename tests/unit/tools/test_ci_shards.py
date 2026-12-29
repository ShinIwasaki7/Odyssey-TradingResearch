"""テストを 3 台に配るツール・時間の表と、分けた `ci.yml` の形（D52 第3.5節、第6.6節の 1）。

範囲を決める係の段の命令（main への push とラベル `ci-full`）は `test_ci_narrowing.py`、まとめ役が
ほかの全部のジョブを待つことは `test_research_runner_main_ci.py` が確かめる。

このファイルには、ツールのパスを文字で書かない（書くと、このファイルがそのツールに届くテストに数え
られる。`test_ci_narrowing.py` の頭の説明と同じ理由）。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from tools.ci import shards
from tools.ci.reach import is_test_file
from tools.ci.shards import ShardError, distribute, read_times, suite_files, times_from_log

REPO_ROOT = Path(__file__).resolve().parents[3]

FILES = ("tests/test_a.py", "tests/test_b.py", "tests/test_c.py", "tests/test_d.py")


# --- 配り方（第3.5.3節） --------------------------------------------------------------------


def test_the_heaviest_file_goes_to_the_lightest_shard() -> None:
    times = {FILES[0]: 1.0, FILES[1]: 5.0, FILES[2]: 3.0, FILES[3]: 2.5}
    # b(5) → 台 1、c(3) → 台 2、d(2.5) → 台 2、a(1) → 台 1
    assert distribute(FILES, times, 2) == [[FILES[1], FILES[0]], [FILES[2], FILES[3]]]


def test_ties_go_by_name_and_then_by_shard_number() -> None:
    assert distribute(FILES[::-1], dict.fromkeys(FILES, 1.0), 3) == [
        [FILES[0], FILES[3]],
        [FILES[1]],
        [FILES[2]],
    ]


def test_a_file_missing_from_the_table_weighs_the_average_and_gone_rows_are_ignored() -> None:
    times = {FILES[0]: 9.0, FILES[1]: 1.0, "tests/test_gone.py": 2.0}  # 平均 4
    # a(9) → 台 1、c・d(4) → 台 2、b(1) → 台 2。無いファイルの行は置かれない。
    assert distribute(FILES, times, 2) == [[FILES[0]], [FILES[2], FILES[3], FILES[1]]]
    assert shards.unlisted(FILES, times) == [FILES[2], FILES[3]]


@pytest.mark.parametrize("count", [1, 2, 3, 4])
def test_the_real_files_are_all_placed_once(count: int) -> None:
    files = suite_files(REPO_ROOT)
    placed = distribute(files, read_times(REPO_ROOT), count)
    assert placed == distribute(files, read_times(REPO_ROOT), count)
    assert len(placed) == count and all(placed)
    assert sorted(name for shard in placed for name in shard) == files


@pytest.mark.parametrize(
    "placed",
    [
        [[FILES[0]], [FILES[1], FILES[2]]],  # 入らないファイルがある
        [[*FILES], [FILES[0]]],  # 2 度入る
        [[*FILES], []],  # 空の台
        [],
    ],
)
def test_a_wrong_distribution_is_refused(placed: list[list[str]]) -> None:
    with pytest.raises(ShardError):
        shards.check(FILES, placed)


def test_too_few_files_or_an_empty_table_is_refused() -> None:
    with pytest.raises(ShardError, match="1 つも無い台"):
        distribute(FILES[:2], {FILES[0]: 1.0}, 3)
    with pytest.raises(ShardError, match="表が空"):
        distribute(FILES, {}, 3)


# --- テストファイルの一覧（第3.5.3節の 1） --------------------------------------------------


def test_the_file_list_follows_testpaths_and_the_default_names(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["tests", "more"]\n', encoding="utf-8"
    )
    for name in ("tests/x/test_a.py", "more/b_test.py", "tests/helper.py", "other/test_c.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    assert suite_files(tmp_path) == ["more/b_test.py", "tests/x/test_a.py"]


def test_pytest_collects_by_the_default_names() -> None:
    """集めるファイルを変える設定が入ると、配る一覧と pytest が集める物が食い違う。"""
    config = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    options = config["tool"]["pytest"]["ini_options"]
    assert not {"python_files", "norecursedirs", "collect_ignore"} & options.keys()
    assert "--ignore" not in options["addopts"]
    assert not any((REPO_ROOT / name).exists() for name in ("pytest.ini", "tox.ini", "setup.cfg"))
    assert all(is_test_file(name) for name in suite_files(REPO_ROOT))


# --- ファイルごとの秒と、表の作り直し（第3.5.4節） --------------------------------------------


def _log(*rows: str, narrowed: bool = False) -> str:
    """`gh run view --log` の形（ジョブ・段・時刻と本文）。"""
    line = "絞った実行" if narrowed else "全部の実行"
    body = [f"テストの範囲: {line}（理由: x）", *rows]
    return "".join(f"tests\tpytest\t2026-12-24T00:00:00.0Z {row}\n" for row in body)


END = "FILETIME_END\t0"


def _shard(number: int, count: int = 2) -> str:
    return f"この台: {number}/{count}、ファイル 1 件"


def test_the_seconds_are_read_from_every_shard() -> None:
    log = _log(
        *(_shard(2), f"FILETIME\t{FILES[1]}\t0.500", END),
        *(_shard(1), f"FILETIME\t{FILES[0]}\t12.345", END),
    )
    assert times_from_log(log) == {FILES[0]: 12.345, FILES[1]: 0.5}


@pytest.mark.parametrize(
    ("log", "reason"),
    [
        (_log(f"FILETIME\t{FILES[0]}\t1.000"), "そろっていない"),
        (_log(_shard(1), f"FILETIME\t{FILES[0]}\t1.000"), "そろっていない"),
        (_log(_shard(1), _shard(2), _shard(2)), "そろっていない"),
        (_log(_shard(1), _shard(2), END, END), "行が無い"),
        (_log(_shard(1), _shard(2), *[f"FILETIME\t{FILES[0]}\t1.000"] * 2, END, END), "2 度ある"),
        # 途中で終わった台（終わりの印が無い）と、落ちて終わった台
        (_log(_shard(1), f"FILETIME\t{FILES[0]}\t1.000", END, _shard(2)), "合格で終わっていない"),
        (_log(_shard(1), _shard(2), END, "FILETIME_END\t1"), "合格で終わっていない"),
        (_log(_shard(1, 1), f"FILETIME\t{FILES[0]}\t1.000", narrowed=True), "絞った実行"),
    ],
)
def test_an_incomplete_log_is_refused(log: str, reason: str) -> None:
    with pytest.raises(ShardError, match=reason):
        times_from_log(log)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """本物の `conftest.py` と、テストファイル 4 つと時間の表を持つ小さなリポジトリ。"""
    root = tmp_path / "repo"
    texts = {
        "pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        shards.TIMES: f"{FILES[0]}\t9.000\n{FILES[1]}\t1.000\n",
        **dict.fromkeys(FILES, "def test_x(): ...\n"),
    }
    for name, text in texts.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    shutil.copyfile(REPO_ROOT / "conftest.py", root / "conftest.py")
    return root


def _pytest(repo: Path, *args: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args],
        cwd=repo,
        env={**env, "PYTHONPATH": str(REPO_ROOT), "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return completed.stdout


def test_a_shard_runs_only_its_files_and_the_table_is_rebuilt_from_the_logs(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = ""
    for number in (1, 2):
        assert shards.main(["files", "--shard", str(number), "--count", "2"], repo) == 0
        listed = capsys.readouterr()
        (repo / "files.txt").write_text(listed.out, encoding="utf-8")
        output = _pytest(repo, "--file-times", f"@{repo / 'files.txt'}")
        assert f"{len(listed.out.split())} passed" in output
        assert "時間の表に無いテストファイル: 2 件" in listed.err
        log += listed.err + output
    (repo / "run.log").write_text(log, encoding="utf-8")
    assert shards.main(["update-times", str(repo / "run.log")], repo) == 0
    assert tuple(read_times(repo)) == FILES
    assert "FILETIME" not in _pytest(repo)


@pytest.mark.parametrize(("shard", "count"), [(0, 3), (4, 3), (1, 5)])
def test_a_shard_that_cannot_be_filled_fails(
    repo: Path, capsys: pytest.CaptureFixture[str], shard: int, count: int
) -> None:
    assert shards.main(["files", "--shard", str(shard), "--count", str(count)], repo) == 1
    assert capsys.readouterr().out == ""


# --- 範囲を決める係が渡す値（第3.5.2節） ----------------------------------------------------


def _scope(repo: Path, monkeypatch: pytest.MonkeyPatch, option: str) -> dict[str, str]:
    target = repo / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(target))
    assert shards.main(["scope", option], repo) == 0
    return dict(line.split("=", 1) for line in target.read_text(encoding="utf-8").splitlines())


def test_a_full_run_uses_three_shards(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _scope(repo, monkeypatch, "--full=理由") == {
        "narrow": "false",
        "shards": "[1, 2, 3]",
        "line": "テストの範囲: 全部の実行（理由: 理由）",
        "unlisted": "2",
    }


@pytest.mark.parametrize(
    ("changed", "narrow", "numbers", "line"),
    [
        (
            ("docs/a.md",),
            "true",
            "[1]",
            "絞った実行（理由: すべてのパスが docs/ の下。変更のパス 1",
        ),
        (("src/a.py",), "false", "[1, 2, 3]", "全部の実行（理由: docs/・"),
        (None, "false", "[1, 2, 3]", "全部の実行（理由: 変更の一覧が空か、取れない"),
        # パスの中の改行で、別の出力の行を作れない
        (
            ("x\nnarrow=true",),
            "false",
            "[1, 2, 3]",
            "全部の実行（理由: docs/・",
        ),
    ],
)
def test_the_rules_decide_once_for_every_job(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    changed: tuple[str, ...] | None,
    narrow: str,
    numbers: str,
    line: str,
) -> None:
    given: list[str] = []

    def paths(root: Path, base: str) -> tuple[str, ...] | None:
        given.append(base)
        return changed

    monkeypatch.setattr(shards, "changed_paths", paths)
    outputs = _scope(repo, monkeypatch, "--narrow-to-changes=HEAD^1:docs/x")
    assert given == ["HEAD^1"]
    assert (outputs["narrow"], outputs["shards"]) == (narrow, numbers)
    assert outputs["line"].startswith(f"テストの範囲: {line}")
    assert outputs.keys() == {"narrow", "shards", "line", "unlisted"}


def test_the_number_of_machines() -> None:
    assert (shards.FULL_SHARDS, shards.NARROW_SHARDS) == (3, 1)  # D52 の決定 36・39


# --- `ci.yml` の形（第3.5.1節・第3.5.5節） ---------------------------------------------------


def _jobs() -> dict[str, Any]:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    jobs: dict[str, Any] = workflow["jobs"]
    return jobs


def _step(job: str, name: str) -> dict[str, Any]:
    (step,) = [step for step in _jobs()[job]["steps"] if step["name"] == name]
    return dict(step)


def test_the_shards_follow_the_scope_job() -> None:
    jobs = _jobs()
    tests = jobs["tests"]
    assert tests["needs"] == "scope"
    assert tests["strategy"] == {
        "fail-fast": False,
        "matrix": {"shard": "${{ fromJSON(needs.scope.outputs.shards) }}"},
    }
    assert _step("tests", "pytest")["env"] == {
        "NARROW": "${{ needs.scope.outputs.narrow }}",
        "PR_BRANCH": "${{ github.head_ref }}",
        "SHARD": "${{ matrix.shard }}",
        "SHARD_COUNT": "${{ strategy.job-total }}",
    }
    assert jobs["scope"]["outputs"] == {
        name: f"${{{{ steps.decide.outputs.{name} }}}}"
        for name in ("narrow", "shards", "line", "unlisted")
    }
    # 静的検査はテストを待たせない（仮置き 42）。
    assert "needs" not in jobs["scope"] and "needs" not in jobs["static"]


@pytest.mark.parametrize("job", ["scope", "tests"])
def test_the_previous_commit_is_checked_out(job: str) -> None:
    """1 世代だけだと、変更の一覧（HEAD^1 との差分）と、部品の固定の一覧の比べができない。"""
    assert _step(job, "Check out")["with"] == {"fetch-depth": 2}


def test_the_static_checks_are_the_same_four() -> None:
    runs = [step["run"] for step in _jobs()["static"]["steps"] if "run" in step]
    assert runs[-4:] == [
        "uv run --frozen ruff check .",
        "uv run --frozen ruff format --check .",
        "uv run --frozen mypy",
        "uv run --frozen lint-imports",
    ]


def test_no_job_or_step_may_fail_silently() -> None:
    for name, job in _jobs().items():
        assert "continue-on-error" not in job
        assert ("if" in job) == (name == "checks")
        for step in job["steps"]:
            assert not {"continue-on-error", "if"} & step.keys()


def _gather(tmp_path: Path, scope: str, static: str, tests: str) -> tuple[int, str, str]:
    summary = tmp_path / "summary"
    completed = subprocess.run(
        ["bash", "-e", "-c", _step("checks", "every job succeeded")["run"]],
        env={
            "PATH": os.environ["PATH"],
            "GITHUB_STEP_SUMMARY": str(summary),
            "SCOPE": scope,
            "STATIC": static,
            "TESTS": tests,
            "SCOPE_LINE": "テストの範囲: 全部の実行（理由: `x` $(y)）"
            if scope == "success"
            else "",
            "UNLISTED": "4" if scope == "success" else "",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode, completed.stdout, summary.read_text(encoding="utf-8")


def test_the_gathering_job_passes_when_every_job_succeeded(tmp_path: Path) -> None:
    code, output, summary = _gather(tmp_path, "success", "success", "success")
    assert code == 0
    assert output.startswith("テストの範囲: 全部の実行（理由: `x` $(y)）\n")
    assert "合格でないジョブ" not in output
    assert "時間の表に無いテストファイル: 4 件" in summary


@pytest.mark.parametrize("bad", ["failure", "cancelled", "skipped", "", "neutral", "Success"])
@pytest.mark.parametrize("place", [0, 1, 2])
def test_the_gathering_job_fails_otherwise(tmp_path: Path, place: int, bad: str) -> None:
    results = ["success"] * 3
    results[place] = bad
    code, output, _ = _gather(tmp_path, *results)
    assert code != 0
    assert f"合格でないジョブ: {('scope', 'static', 'tests')[place]}={bad}\n" in output
    assert output.count("合格でないジョブ") == 1


def test_the_gathering_job_names_every_failed_job(tmp_path: Path) -> None:
    code, output, _ = _gather(tmp_path, "failure", "cancelled", "skipped")
    assert code != 0
    assert output.count("合格でないジョブ") == 3
    assert "テストの範囲: 決まっていない" in output
