"""変更の範囲でテストを絞る規則と、pytest の中の選ぶ仕組み、`ci.yml` の渡し方（D52 第6.3節の 1）。

規則の表（D52 第4.1節）の行のうち、main への push とラベル `ci-full` の行は、`ci.yml` の
範囲を決める係が規則を当てないことで守るので、その段の命令を取り出し、偽の `gh`・`uv` を置いて
実行して確かめる。テストの台に絞る引数を渡す条件も、同じやり方で確かめる。

ツールだけの PR の行（D52 第4.10節）のうち、届くテストの求め方は `test_ci_reach.py` が確かめる。

このファイルでは、ツールの架空のパスを `TOOLS` から組み立てる。そのまま書くと、文字の中のパスとして
たどられ、このファイルが全部のツールに届く。すると「どのテストも届かないツール」が無くなり、全部の
実行に倒す守り（D52 第4.10.3節）が働かなくなる。
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tools.ci import narrowing
from tools.ci.narrowing import changed_paths, decide, is_selected, plan

REPO_ROOT = Path(__file__).resolve().parents[3]
TOOLS = "tools"
TOOL = f"{TOOLS}/a.py"


# --- 規則の表（第4.1節） -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changed", "branch", "reason"),
    [
        # 1 行目: 変更の一覧が空・取れない、ブランチの名前が取れない
        (None, "docs/x", "変更の一覧"),
        ((), "docs/x", "変更の一覧"),
        (None, "runner/exec", "変更の一覧"),
        (("docs/a.md",), "", "ブランチの名前"),
        # 5 行目: 定型 PR ではなく、research/ を含む
        (("research/a",), "candidate-fix/x", "定型 PR ではない"),
        (("docs/a.md", "research/a"), "docs/x", "定型 PR ではない"),
        (("research/a", "src/a.py"), "feat/x", "定型 PR ではない"),
        (("research/a",), "feat/runner/x", "定型 PR ではない"),
        # 6 行目: 定型 PR が research/ の外を含む
        (("research/a", "configs/a.yaml"), "runner/prereg-x", "research/ の外"),
        # 事前登録の定型 PR は、カードと一緒に configs/ の生成物も足す（D52 の決定 10）
        (
            ("configs/experiments/x.yaml", "configs/strategies/x.yaml", "research/hypotheses/x"),
            "runner/prereg-x-v1",
            "research/ の外",
        ),
        (("configs/experiments/x.yaml", "research/baselines/x"), "runner/baseline-x", "の外"),
        (("research/a", "research_old/a"), "runner/exec", "research/ の外"),
        (("research/a", "docs/a.md"), "runner/exec", "research/ の外"),
        (("src/a.py",), "runner/x", "research/ の外"),
        (("research/a", TOOL), "feat/x", "定型 PR ではない"),
        ((TOOL,), "runner/x", "research/ の外"),
        # 最後の行: それ以外のパス。ツールと一緒でも同じ
        *(
            (("docs/a.md", TOOL, path), "feat/x", f"tests/ の外のパスを含む: {path}")
            for path in (
                "src/a.py",
                "configs/a.yaml",
                ".github/workflows/ci.yml",
                ".claude/skills/x/SKILL.md",
                "pyproject.toml",
                "uv.lock",
                "conftest.py",
                "CLAUDE.md",
                "docs_old/a.md",
                "tools_old/a.py",
            )
        ),
        # ツールだけの PR の条件（第4.10.1節の表）のうち、パスだけで外れる行
        *(
            (("docs/a.md", TOOL, path), "feat/x", reason)
            for path, reason in (
                (f"{TOOLS}/ops/research_runner/a.py", "Voyager Research Engine のツール"),
                (f"{TOOLS}/ops/a.py", "Voyager Research Engine のツール"),
                (f"{TOOLS}/ops/a.json", "Voyager Research Engine のツール"),
                (f"{TOOLS}/ci/a.py", "絞る仕組み"),
                (f"{TOOLS}/a.sh", "Python でない"),
                (f"{TOOLS}/docs/a.md", "Python でない"),
                ("tests/golden/a.json", "Python でない"),
                ("tests/conftest.py", "conftest.py を変えた"),
                ("tests/acceptance/conftest.py", "conftest.py を変えた"),
                (f"{TOOLS}/conftest.py", "conftest.py を変えた"),
            )
        ),
        (("tests/unit/test_a.py",), "feat/x", f"{TOOLS}/ のパスが無く"),
        (("docs/a.md", "tests/a.py"), "feat/x", f"{TOOLS}/ のパスが無く"),
        ((f"{TOOLS}/a.sh",), "feat/x", "Python でない"),
    ],
)
@pytest.mark.parametrize("switch", [False, True])
def test_these_changes_run_everything(
    monkeypatch: pytest.MonkeyPatch,
    changed: tuple[str, ...] | None,
    branch: str,
    reason: str,
    switch: bool,
) -> None:
    monkeypatch.setattr(narrowing, "NARROW_ROUTINE_RESEARCH", switch)
    decision = decide(changed, branch)
    assert not decision.narrow
    assert reason in decision.reason


@pytest.mark.parametrize("branch", ["docs/x", "feat/x", "runner/x"])
def test_a_change_only_under_docs_is_narrowed(branch: str) -> None:
    # 3 行目。表は上の行を先に当てるので、ブランチの名前によらない。
    assert decide(("docs/a.md", "docs/design/b.md"), branch).narrow


@pytest.mark.parametrize("switch", [False, True])
def test_a_routine_research_change_follows_the_switch(
    monkeypatch: pytest.MonkeyPatch, switch: bool
) -> None:
    monkeypatch.setattr(narrowing, "NARROW_ROUTINE_RESEARCH", switch)
    assert decide(("research/a", "research/b/c"), "runner/exec").narrow is switch


@pytest.mark.parametrize("branch", ["runner/exec", "runner/report-x", "runner/cards-x"])
def test_a_routine_change_only_under_research_is_narrowed(branch: str) -> None:
    # 4 行目。本物の切り替えの値のまま確かめる（D52 の決定 2。実装 PR 3b で入れた）。
    decision = decide(("research/a", "research/b/c"), branch)
    assert decision.narrow
    assert decision.reason == "定型 PR で、すべてのパスが research/ の下"


@pytest.mark.parametrize("switch", [False, True])
@pytest.mark.parametrize(
    "changed", [(TOOL,), (TOOL, "tests/unit/test_a.py"), (TOOL, "tests/x.py", "docs/a.json")]
)
def test_a_tools_only_change_follows_the_switch(
    monkeypatch: pytest.MonkeyPatch, changed: tuple[str, ...], switch: bool
) -> None:
    monkeypatch.setattr(narrowing, "NARROW_TOOLS_ONLY", switch)
    decision = decide(changed, "feat/x")
    assert decision.narrow is switch
    assert "道具だけの PR" in decision.reason
    # 届くテストを求める前は、外してよいテストを 1 つも知らない。
    assert decision.unrelated == (frozenset() if switch else None)


def test_tools_only_narrowing_is_on() -> None:
    assert narrowing.NARROW_TOOLS_ONLY


# --- 絞った実行で実行するテスト（第4.2節） -----------------------------------------------------


@pytest.mark.parametrize(
    ("test_file", "declared", "expected"),
    [
        ("tests/architecture/test_a.py", (), True),
        ("tests/unit/test_a.py", (), False),
        ("tests/unit/test_a.py", ("docs/design/",), True),
        ("tests/unit/test_a.py", ("docs/design/a.md",), True),
        ("tests/unit/test_a.py", ("docs/data/", "docs/design/"), True),
        ("tests/unit/test_a.py", ("docs/design/b.md",), False),
        ("tests/unit/test_a.py", ("docs/data/",), False),
    ],
)
def test_is_selected(test_file: str, declared: tuple[str, ...], expected: bool) -> None:
    assert is_selected(test_file, declared, ("docs/README.md", "docs/design/a.md")) is expected


def test_a_tools_only_run_drops_only_the_tests_known_to_be_unrelated() -> None:
    def selected(test_file: str, *declared: str) -> bool:
        return is_selected(test_file, declared, ("docs/a.md", TOOL), frozenset({"tests/test_a.py"}))

    assert not selected("tests/test_a.py")
    assert selected("tests/test_a.py", "docs/a.md")  # 一緒に変えた文書を読む（決定 18）
    assert selected("tests/test_b.py")
    assert is_selected("tests/architecture/a.py", (), (), frozenset({"tests/architecture/a.py"}))


# --- 変更の一覧と、pytest の中の選ぶ仕組み（第4.5節） ----------------------------------------


def _git(repo: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(
        ["git", *identity, "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """本物の `conftest.py` と、申告の違う 4 つのテストファイルを持つ小さな git のリポジトリ。"""
    root = tmp_path / "repo"
    files = {
        "docs/a.md": "a",
        "docs/sub/日本語.md": "b\n" * 20,
        "docs/gone.md": "c",
        "research/r.md": "r",
        "pytest.ini": "[pytest]\ntestpaths = tests\nmarkers =\n    repo_inputs(*paths): x\n",
        "tests/architecture/test_always.py": "def test_x(): ...\n",
        "tests/test_plain.py": "def test_x(): ...\n",
    }
    for name, declared in {"a": "docs/a.md", "sub": "docs/sub/", "gone": "docs/gone.md"}.items():
        files[f"tests/test_{name}.py"] = (
            f'import pytest\npytestmark = pytest.mark.repo_inputs("{declared}")\n'
            "def test_x(): ...\ndef test_y(): ...\n"
        )
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    shutil.copyfile(REPO_ROOT / "conftest.py", root / "conftest.py")
    _git(root, "init", "-q")
    _commit(root)
    return root


def _commit(repo: Path) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "x")


def _pytest(repo: Path, *args: str) -> tuple[int, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args],
        cwd=repo,
        env={**env, "PYTHONPATH": str(REPO_ROOT), "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode, completed.stdout + completed.stderr


def test_changed_paths_cover_added_changed_deleted_and_both_names_of_a_rename(repo: Path) -> None:
    (repo / "docs/new.md").write_text("new", encoding="utf-8")
    (repo / "docs/a.md").write_text("changed", encoding="utf-8")
    (repo / "docs/gone.md").unlink()
    (repo / "docs/sub/日本語.md").rename(repo / "docs/moved.md")
    _commit(repo)
    assert set(changed_paths(repo, "HEAD^1") or ()) == {
        "docs/new.md",
        "docs/a.md",
        "docs/gone.md",
        "docs/sub/日本語.md",
        "docs/moved.md",
    }


def test_changed_paths_tell_an_empty_list_from_an_unreadable_one(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert changed_paths(repo, "HEAD^1") is None  # 最初の親が無い
    _commit(repo)
    assert changed_paths(repo, "HEAD^1") == ()
    monkeypatch.setenv("PATH", str(tmp_path / "none"))
    assert changed_paths(repo, "HEAD^1") is None  # git が無い


def test_a_docs_change_runs_only_the_tests_that_declare_it(repo: Path) -> None:
    (repo / "docs/a.md").write_text("changed", encoding="utf-8")
    (repo / "docs/sub/日本語.md").rename(repo / "docs/moved.md")
    _commit(repo)
    code, output = _pytest(repo, "--narrow-to-changes=HEAD^1:docs/x")
    assert code == 0, output
    assert "テストの範囲: 絞った実行（理由: すべてのパスが docs/ の下。変更のパス 3 件）" in output
    assert (
        "選ばれたテストファイル: 3 件\n"
        "  tests/architecture/test_always.py\n"
        "  tests/test_a.py\n"
        "  tests/test_sub.py\n"
    ) in output
    assert "5 passed, 3 deselected" in output


def test_a_routine_research_change_runs_only_the_tests_that_declare_it(repo: Path) -> None:
    (repo / "tests/test_research.py").write_text(
        'import pytest\npytestmark = pytest.mark.repo_inputs("research/")\ndef test_x(): ...\n',
        encoding="utf-8",
    )
    _commit(repo)
    (repo / "research/r.md").write_text("changed", encoding="utf-8")
    _commit(repo)
    code, output = _pytest(repo, "--narrow-to-changes=HEAD^1:runner/exec")
    assert code == 0, output
    assert (
        "テストの範囲: 絞った実行"
        "（理由: 定型 PR で、すべてのパスが research/ の下。変更のパス 1 件）"
    ) in output
    assert (
        "選ばれたテストファイル: 2 件\n"
        "  tests/architecture/test_always.py\n"
        "  tests/test_research.py\n"
    ) in output
    assert "2 passed, 7 deselected" in output


@pytest.fixture
def tools_repo(repo: Path) -> Path:
    """`repo` に、Voyager Research Engine の本体・ツール 3 つ・それぞれを名指しするテストを
    足したもの。"""
    files = {
        f"{TOOLS}/ops/research_runner/runner.py": f"from {TOOLS} import used\n",
        f"{TOOLS}/ops/runner_ci/cli.py": "",
        f"{TOOLS}/used.py": "",
        f"{TOOLS}/a.py": "",
        f"{TOOLS}/lonely.py": "",
        "tests/test_tool_a.py": f'NAME = "{TOOLS}.a"\ndef test_x(): ...\n',
        "tests/test_used.py": f'NAME = "{TOOLS}.used"\ndef test_x(): ...\n',
    }
    # 直下の `conftest.py` が import する、絞る仕組みそのもの。
    shutil.copytree(REPO_ROOT / TOOLS / "ci", repo / TOOLS / "ci")
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _commit(repo)
    return repo


@pytest.mark.parametrize(
    "parallel",
    [
        (),
        pytest.param(
            ("-n", "2", "--dist", "loadfile"),
            marks=pytest.mark.skipif(
                importlib.util.find_spec("xdist") is None, reason="並列の道具は CI だけで足す"
            ),
        ),
    ],
)
def test_a_tools_only_change_runs_the_tests_that_reach_it(
    tools_repo: Path, parallel: tuple[str, ...]
) -> None:
    for name in (f"{TOOLS}/a.py", "docs/a.md", "tests/test_plain.py"):
        with (tools_repo / name).open("a", encoding="utf-8") as file:
            file.write("\n# changed\n")
    _commit(tools_repo)
    code, output = _pytest(tools_repo, "--narrow-to-changes=HEAD^1:feat/x", *parallel)
    assert code == 0, output
    assert "テストの範囲: 絞った実行（理由: 道具だけの PR。変更のパス 3 件）" in output
    assert "届くテストを求めた時間: " in output
    assert (
        "選ばれたテストファイル: 4 件\n"
        "  tests/architecture/test_always.py\n"
        "  tests/test_a.py\n"
        "  tests/test_plain.py\n"
        "  tests/test_tool_a.py\n"
    ) in output
    assert "5 passed" in output


@pytest.mark.parametrize(
    ("name", "text", "reason"),
    [
        (
            f"{TOOLS}/used.py",
            "x = 1\n",
            "Voyager Research Engine の本体が import するツールを変えた",
        ),
        (f"{TOOLS}/lonely.py", "x = 1\n", "どのテストも届かないファイルを変えた"),
        ("tests/helper.py", "x = 1\n", "どのテストも届かないファイルを変えた: tests/helper.py"),
        (f"{TOOLS}/a.py", "def broken(:\n", "届くテストを求められない: SyntaxError"),
    ],
)
def test_a_tools_only_change_in_doubt_runs_everything(
    tools_repo: Path, name: str, text: str, reason: str
) -> None:
    (tools_repo / name).write_text(text, encoding="utf-8")
    (tools_repo / TOOL).open("a", encoding="utf-8").write("\n")
    _commit(tools_repo)
    code, output = _pytest(tools_repo, "--narrow-to-changes=HEAD^1:feat/x")
    assert code == 0, output
    assert f"テストの範囲: 全部の実行（理由: {reason}" in output
    assert "deselected" not in output


def test_a_deleted_test_file_needs_no_test_but_a_deleted_tool_does(tools_repo: Path) -> None:
    gone_test, gone_tool = "tests/test_gone_now.py", f"{TOOLS}/gone.py"
    unrelated = plan(tools_repo, (TOOL, gone_test), "feat/x").unrelated
    assert unrelated is not None
    assert "tests/test_tool_a.py" not in unrelated
    assert "tests/test_used.py" in unrelated
    assert not plan(tools_repo, (TOOL, gone_tool), "feat/x").narrow
    # 消したツールをまだ使っているテストは選ばれる。
    (tools_repo / "tests/test_user.py").write_text(f"import {TOOLS}.gone\n", encoding="utf-8")
    unrelated = plan(tools_repo, (gone_tool,), "feat/x").unrelated
    assert unrelated is not None
    assert "tests/test_user.py" not in unrelated


def test_an_unreadable_repository_runs_everything(tmp_path: Path) -> None:
    decision = plan(tmp_path, (TOOL,), "feat/x")
    assert not decision.narrow
    assert "届くテストを求められない" in decision.reason


@pytest.mark.parametrize(
    ("changed", "option"),
    [
        ("docs/a.md", None),  # 引数なし（main への push とラベル ci-full）
        ("docs/a.md", "--narrow-to-changes=HEAD^1:"),
        ("docs/a.md", "--narrow-to-changes=HEAD^1"),
        ("docs/a.md", "--narrow-to-changes=no-such-commit:docs/x"),
        (None, "--narrow-to-changes=HEAD^1:docs/x"),
        ("research/r.md", "--narrow-to-changes=HEAD^1:docs/x"),
        ("research/r.md", "--narrow-to-changes=no-such-commit:runner/exec"),
        ("other.md", "--narrow-to-changes=HEAD^1:runner/exec"),  # research/ の外
    ],
)
def test_otherwise_every_test_runs(repo: Path, changed: str | None, option: str | None) -> None:
    if changed is not None:
        (repo / changed).write_text("changed", encoding="utf-8")
    _commit(repo)
    code, output = _pytest(repo, *([option] if option else []))
    assert code == 0, output
    assert "テストの範囲: 全部の実行" in output
    assert "選ばれたテストファイル" not in output
    assert "8 passed" in output
    assert "deselected" not in output


# --- `ci.yml` の渡し方（main への push の列と、ラベル `ci-full` の行） -----------------------


#: 偽の `uv` の呼び出し 1 回の終わりの印。
_END = "== uv =="


def _run_ci_step(
    tmp_path: Path, job: str, name: str, env: dict[str, str], gh: str = ""
) -> list[list[str]]:
    """`ci.yml` の段を偽のツールで実行し、`uv` の呼び出しごとの引数を、呼ばれた順に返す。

    偽の `uv` は、自分の引数を標準出力にも書く（どこへ書き出されたかを確かめるため）。
    """
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    (step,) = [step for step in workflow["jobs"][job]["steps"] if step["name"] == name]
    calls = tmp_path / "calls"
    uv = f'printf "%s\\n" "$@" | tee -a "{calls}"; echo "{_END}" >> "{calls}"'
    tools = {"nproc": "echo 4", "gh": gh, "uv": uv}
    for tool, body in tools.items():
        path = tmp_path / tool
        path.write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
    subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path), **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return [call.splitlines() for call in calls.read_text("utf-8").split(f"{_END}\n")[:-1]]


def _run_scope_step(tmp_path: Path, event: str, branch: str, gh: str) -> str:
    """範囲を決める係の段が、ツールに渡した引数。"""
    env = {
        "GITHUB_EVENT_NAME": event,
        "GITHUB_REPOSITORY": "owner/repo",
        "PR_NUMBER": "1",
        "PR_BRANCH": branch,
    }
    (args,) = _run_ci_step(tmp_path, "scope", "decide", env, gh)
    assert args[args.index("-m") + 1 : -1] == [f"{TOOLS}.ci.shards", "scope"]
    return args[-1]


@pytest.mark.parametrize(
    ("event", "gh", "message"),
    [
        ("push", "exit 1", "PR の実行ではない"),
        ("pull_request", "echo other; echo ci-full", "ラベル ci-full が付いている"),
        ("pull_request", "exit 1", "ラベルを読めなかった"),
        ("pull_request", "echo other; exit 1", "ラベルを読めなかった"),
    ],
)
@pytest.mark.parametrize("branch", ["docs/x", "runner/exec"])
def test_ci_asks_for_a_full_run_when_everything_must_run(
    tmp_path: Path, event: str, gh: str, message: str, branch: str
) -> None:
    scope = _run_scope_step(tmp_path, event, branch, gh)
    assert scope.startswith("--full=")
    assert message in scope


@pytest.mark.parametrize("labels", ["true", "echo other", "echo ci-full-old; echo not-ci-full"])
def test_ci_passes_the_base_and_the_branch_for_a_pull_request(tmp_path: Path, labels: str) -> None:
    scope = _run_scope_step(tmp_path, "pull_request", "docs/a b$(x)", labels)
    assert scope == "--narrow-to-changes=HEAD^1:docs/a b$(x)"


@pytest.mark.parametrize(
    ("narrow", "passed"),
    [
        ("true", ["--narrow-to-changes=HEAD^1:docs/a b$(x)"]),
        # 範囲を決める係が「絞る」と言わなければ、引数を渡さない（この台のファイルを全部実行する）
        ("false", []),
        ("", []),
        ("True", []),
    ],
)
def test_a_shard_narrows_only_when_the_scope_job_said_so(
    tmp_path: Path, narrow: str, passed: list[str]
) -> None:
    env = {"NARROW": narrow, "PR_BRANCH": "docs/a b$(x)", "SHARD": "2", "SHARD_COUNT": "3"}
    _, args = _run_ci_step(tmp_path, "tests", "pytest", env)
    assert args[args.index("pytest") :] == [
        *("pytest", "-n", "4", "--dist", "loadfile", "--durations=25", "--file-times"),
        *passed,
        f"@{tmp_path}/files.txt",
    ]


@pytest.mark.parametrize(("shard", "count"), [("2", "3"), ("1", "1")])
def test_a_shard_lists_its_own_files_before_running_them(
    tmp_path: Path, shard: str, count: str
) -> None:
    """番号か台数が固定の値になると、どの台も実行しないテストが出ても CI は合格になる。"""
    env = {"NARROW": "false", "PR_BRANCH": "feat/x", "SHARD": shard, "SHARD_COUNT": count}
    listing, running = _run_ci_step(tmp_path, "tests", "pytest", env)
    assert listing == [
        *("run", "--frozen", "python", "-m", f"{TOOLS}.ci.shards", "files"),
        *("--shard", shard, "--count", count),
    ]
    # 作った一覧が、そのまま pytest に渡るファイルになる。
    assert (tmp_path / "files.txt").read_text(encoding="utf-8").splitlines() == listing
    assert running[-1] == f"@{tmp_path}/files.txt"
