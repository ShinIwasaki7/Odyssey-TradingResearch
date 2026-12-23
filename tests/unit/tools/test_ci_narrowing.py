"""変更の範囲でテストを絞る規則と、pytest の中の選ぶ仕組み、`ci.yml` の渡し方（D52 第6.3節の 1）。

規則の表（D52 第4.1節）の行のうち、main への push とラベル `ci-full` の行は、`ci.yml` が引数を
渡さないことで守るので、テストの段の命令を取り出し、偽の `gh`・`uv` を置いて走らせて確かめる。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tools.ci import narrowing
from tools.ci.narrowing import changed_paths, decide, is_selected

REPO_ROOT = Path(__file__).resolve().parents[3]


# --- 規則の表（第4.1節） -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changed", "branch", "reason"),
    [
        # 1 行目: 変更の一覧が空・取れない、枝の名前が取れない
        (None, "docs/x", "変更の一覧"),
        ((), "docs/x", "変更の一覧"),
        (None, "runner/exec", "変更の一覧"),
        (("docs/a.md",), "", "枝の名前"),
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
        # 7 行目: それ以外のパス
        *(
            (("docs/a.md", path), "feat/x", "docs/ と research/ の外")
            for path in (
                "src/a.py",
                "tools/a.py",
                "tests/a.py",
                "configs/a.yaml",
                ".github/workflows/ci.yml",
                ".claude/skills/x/SKILL.md",
                "pyproject.toml",
                "uv.lock",
                "conftest.py",
                "CLAUDE.md",
                "docs_old/a.md",
                "tools/docs/a.md",
            )
        ),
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
    # 3 行目。表は上の行を先に当てるので、枝の名前によらない。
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


# --- 絞った実行で走るテスト（第4.2節） -----------------------------------------------------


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


def _run_ci_step(tmp_path: Path, event: str, branch: str, gh: str) -> tuple[str, list[str]]:
    """`ci.yml` のテストの段を偽の道具で走らせ、出力と pytest に渡った引数を返す。"""
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    (step,) = [step for step in workflow["jobs"]["checks"]["steps"] if step["name"] == "pytest"]
    tools = {"nproc": "echo 4", "gh": gh, "uv": f'printf "%s\\n" "$@" > "{tmp_path}/args"'}
    for name, body in tools.items():
        path = tmp_path / name
        path.write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
    completed = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "GITHUB_EVENT_NAME": event,
            "GITHUB_REPOSITORY": "owner/repo",
            "PR_NUMBER": "1",
            "PR_BRANCH": branch,
        },
        capture_output=True,
        text=True,
        check=True,
    )
    args = (tmp_path / "args").read_text(encoding="utf-8").splitlines()
    assert args[args.index("pytest") : args.index("pytest") + 5] == [
        "pytest",
        "-n",
        "4",
        "--dist",
        "loadfile",
    ]
    return completed.stdout, [arg for arg in args if arg.startswith("--narrow")]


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
def test_ci_passes_no_argument_when_everything_must_run(
    tmp_path: Path, event: str, gh: str, message: str, branch: str
) -> None:
    output, narrow = _run_ci_step(tmp_path, event, branch, gh)
    assert message in output
    assert narrow == []


@pytest.mark.parametrize("labels", ["true", "echo other", "echo ci-full-old; echo not-ci-full"])
def test_ci_passes_the_base_and_the_branch_for_a_pull_request(tmp_path: Path, labels: str) -> None:
    _, narrow = _run_ci_step(tmp_path, "pull_request", "docs/a b$(x)", labels)
    assert narrow == ["--narrow-to-changes=HEAD^1:docs/a b$(x)"]
