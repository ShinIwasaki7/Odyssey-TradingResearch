"""テストの入力の申告の読み方と、守りのフック（D52 第4.2〜4.4節・第6.2節の 2）。

守りのフックは、リポジトリの直下の `conftest.py` を一時の場所の小さなリポジトリに写し、別の
プロセスの pytest で人工のテストファイルを走らせて確かめる（監査フックは登録を取り消せないので、
このプロセスには足さない）。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tools.ci.repo_inputs import covers, declaration_problem, undeclared

REPO_ROOT = Path(__file__).resolve().parents[3]


# --- 当たり外れの規則 ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("declared", "path", "expected"),
    [
        ("docs/design/", "docs/design/a.md", True),
        ("docs/design/", "docs/design/sub/a.md", True),
        ("docs/design/", "docs/design/", True),
        ("docs/design/", "docs/design", True),
        ("docs/design/", "docs/", False),
        ("docs/design/", "docs/design_old/a.md", False),
        ("docs/a.md", "docs/a.md", True),
        ("docs/a.md", "docs/a.md.bak", False),
        ("docs/design", "docs/design/a.md", False),
    ],
)
def test_covers(declared: str, path: str, expected: bool) -> None:
    assert covers(declared, path) is expected


def test_undeclared_keeps_only_paths_without_a_declaration() -> None:
    paths = ["research/b", "docs/a/x", "research/b", "docs/c"]
    assert undeclared(paths, ["docs/a/"]) == ("docs/c", "research/b")


@pytest.mark.parametrize("path", ["docs/", "docs/a.md", "research/hypotheses/"])
def test_a_well_formed_declaration_has_no_problem(path: str) -> None:
    assert declaration_problem(path) is None


@pytest.mark.parametrize(
    "path",
    ["", "/", "docs", "/docs/a.md", "./docs/a.md", "docs/../src/", "docs//a", "configs/", None],
)
def test_a_malformed_declaration_is_reported(path: object) -> None:
    assert declaration_problem(path) is not None


# --- 守りのフック --------------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """本物の `conftest.py` と、`docs/`・`research/` を持つ小さなリポジトリ。"""
    root = tmp_path / "repo"
    (root / "docs/sub").mkdir(parents=True)
    (root / "research").mkdir()
    (root / "tests").mkdir()
    (root / "docs/sub/a.md").write_text("a", encoding="utf-8")
    (root / "research/b.jsonl").write_text("", encoding="utf-8")
    (root / "pytest.ini").write_text(
        "[pytest]\nmarkers =\n    repo_inputs(*paths): x\n", encoding="utf-8"
    )
    shutil.copyfile(REPO_ROOT / "conftest.py", root / "conftest.py")
    return root


def _pytest(repo: Path, source: str, *args: str) -> tuple[int, str]:
    """人工のテストファイルを 1 つ置いて走らせ、終了コードと出力を返す。"""
    header = "import os, shutil\nfrom pathlib import Path\nimport pytest\nROOT = Path.cwd()\n"
    (repo / "tests/test_sample.py").write_text(header + textwrap.dedent(source), encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-rA", *args],
        cwd=repo,
        env={**env, "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode, completed.stdout + completed.stderr


def test_an_undeclared_read_fails_and_names_the_path_to_add(repo: Path) -> None:
    code, output = _pytest(
        repo, 'def test_x(): assert (ROOT / "docs/sub/a.md").read_text() == "a"\n'
    )
    assert code == 1, output
    assert 'pytestmark = pytest.mark.repo_inputs("docs/sub/a.md")' in output


@pytest.mark.parametrize("declared", ["docs/sub/a.md", "docs/sub/", "docs/"])
def test_a_declared_read_passes(repo: Path, declared: str) -> None:
    code, output = _pytest(
        repo,
        f"""
        pytestmark = pytest.mark.repo_inputs("{declared}")
        def test_x(): (ROOT / "docs/sub/a.md").read_text()
        """,
    )
    assert code == 0, output


@pytest.mark.parametrize(
    "read",
    [
        'list((ROOT / "research").iterdir())',
        'os.listdir("research")',
        'list(ROOT.glob("research/*.jsonl"))',
        "list(os.walk('research'))",
    ],
)
def test_an_undeclared_listing_fails(repo: Path, read: str) -> None:
    code, output = _pytest(repo, f"def test_x(): {read}\n")
    assert code == 1, output
    assert 'repo_inputs("research/")' in output


def test_a_declaration_of_one_file_does_not_cover_a_listing(repo: Path) -> None:
    code, output = _pytest(
        repo,
        """
        pytestmark = pytest.mark.repo_inputs("research/b.jsonl")
        def test_x(): os.listdir("research")
        """,
    )
    assert code == 1, output


def test_the_same_names_in_a_temporary_place_are_not_checked(repo: Path) -> None:
    code, output = _pytest(
        repo,
        """
        def test_x(tmp_path, monkeypatch):
            (tmp_path / "docs/sub").mkdir(parents=True)
            (tmp_path / "docs/sub/a.md").write_text("x")
            os.listdir(tmp_path / "docs")
            monkeypatch.chdir(tmp_path)
            assert Path("docs/sub/a.md").read_text() == "x"

        def test_removing_the_temporary_place(tmp_path):
            (tmp_path / "work/docs/sub").mkdir(parents=True)
            shutil.rmtree(tmp_path / "work")
        """,
    )
    assert code == 0, output


def test_reads_in_setup_and_teardown_and_module_fixtures_are_checked(repo: Path) -> None:
    code, output = _pytest(
        repo,
        """
        @pytest.fixture(scope="module")
        def before(): return (ROOT / "docs/sub/a.md").read_text()

        @pytest.fixture
        def after():
            yield
            (ROOT / "research/b.jsonl").read_text()

        def test_before(before): ...
        def test_after(after): ...
        """,
    )
    assert code == 1, output
    assert "ERROR tests/test_sample.py::test_before" in output
    assert "ERROR tests/test_sample.py::test_after" in output


@pytest.mark.parametrize(
    "source",
    [
        """
        def test_skip():
            (ROOT / "docs/sub/a.md").read_text()
            pytest.skip("x")
        """,
        """
        @pytest.mark.xfail
        def test_expected_failure():
            (ROOT / "docs/sub/a.md").read_text()
            assert False
        """,
        """
        @pytest.mark.xfail
        def test_unexpected_pass():
            (ROOT / "docs/sub/a.md").read_text()
        """,
        """
        def test_missing_file():
            try:
                (ROOT / "docs/none.md").read_text()
            except Exception:
                pass
        """,
    ],
    ids=["skip", "xfail", "xpass", "swallowed"],
)
def test_the_outcome_of_the_test_does_not_hide_the_read(repo: Path, source: str) -> None:
    # 1 本だけで走らせる（ほかの失敗があると、終了コードが 0 になる誤りに気づけない）。
    code, output = _pytest(repo, source)
    assert code == 1, output
    assert "1 failed" in output


def test_a_failing_test_keeps_its_own_reason(repo: Path) -> None:
    code, output = _pytest(
        repo,
        """
        def test_x():
            (ROOT / "docs/sub/a.md").read_text()
            assert 1 == 2, "own reason"
        """,
    )
    assert code == 1, output
    assert "own reason" in output
    assert 'repo_inputs("docs/sub/a.md")' in output


def test_a_declaration_on_a_function_is_not_read(repo: Path) -> None:
    code, output = _pytest(
        repo,
        """
        @pytest.mark.repo_inputs("docs/")
        def test_x(): (ROOT / "docs/sub/a.md").read_text()
        """,
    )
    assert code == 1, output


def test_a_read_while_collecting_fails_the_whole_run_even_when_declared(repo: Path) -> None:
    (repo / "tests/test_other.py").write_text("def test_ok(): ...\n", encoding="utf-8")
    code, output = _pytest(
        repo,
        """
        pytestmark = pytest.mark.repo_inputs("docs/")
        TEXT = (ROOT / "docs/sub/a.md").read_text()
        def test_x(): ...
        """,
    )
    assert code == 2, output
    assert "docs/sub/a.md" in output
    assert "passed" not in output


def test_a_read_after_the_collection_reports_fails_the_whole_run(repo: Path) -> None:
    (repo / "tests/conftest.py").write_text(
        "from pathlib import Path\n"
        "def pytest_collection_modifyitems():\n"
        '    Path("docs/sub/a.md").read_text()\n',
        encoding="utf-8",
    )
    code, output = _pytest(repo, "def test_x(): ...\n")
    assert code == 4, output
    assert "docs/sub/a.md" in output


def test_searching_the_whole_repository_for_tests_is_not_a_read(repo: Path) -> None:
    code, output = _pytest(repo, "def test_x(): ...\n", ".")
    assert code == 0, output


@pytest.mark.parametrize(
    ("read", "path"),
    [
        ('pathlib.create_cleanup_lock(ROOT / "docs/sub")', "docs/sub/.lock"),
        ('pathlib.scandir(ROOT / "docs/sub")', "docs/sub/"),
        ('list(pathlib.visit(ROOT / "research", lambda entry: True))', "research/"),
    ],
)
def test_a_read_through_the_pytest_path_helpers_is_checked(
    repo: Path, read: str, path: str
) -> None:
    code, output = _pytest(repo, f"from _pytest import pathlib\ndef test_x(): {read}\n")
    assert code == 1, output
    assert f'repo_inputs("{path}")' in output


def test_removing_a_real_directory_is_checked(repo: Path) -> None:
    code, output = _pytest(repo, 'def test_x(): shutil.rmtree(ROOT / "docs/sub")\n')
    assert code == 1, output
    assert 'repo_inputs("docs/sub")' in output
