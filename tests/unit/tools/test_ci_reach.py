"""変えたファイルに届くテストの求め方（D52 第4.10.3節、第6.5節の 1・2）。

ツールのパスと名前は、人工の木でも本物のリポジトリの見本でも、`§` を `tools` に読み替えて書く。その
まま書くと、文字の中の名前としてたどられ、このファイルがそのツールに届くテストに数えられる
（`test_ci_narrowing.py` の頭の説明と同じ理由）。本物のテストファイルの名前も、そこからツールへ
たどられるので、同じく組み立てて書く。
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from tools.ci.reach import ReachError, ReachGraph

REPO_ROOT = Path(__file__).resolve().parents[3]


def _tool(text: str) -> str:
    return text.replace("§", "tools")


def _test(name: str) -> str:
    return f"tests/{name}"


def _tree(root: Path, files: Mapping[str, str]) -> Path:
    for name, text in files.items():
        path = root / _tool(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_tool(text), encoding="utf-8")
    return root


def _reaches(root: Path, target: str, *changed: str) -> set[str]:
    named = [_tool(path) for path in (target, *changed)]
    return set(ReachGraph(root, named).tests_reaching(named[0]))


# --- (a)〜(e) のそれぞれ -------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        # (a) import の文
        "import §.p.a\n",
        "from §.p.a import name\n",
        "from §.p import a\n",
        "from § import p\nfrom §.p import a as b\n",
        "from §.p import *\n",
        "def f():\n    from §.p import a\n",
        "if True:\n    import §.p.a as x\n",
        # (b) 文字の中の名前
        'X = "§.p.a"\n',
        'X = "§.p.a.function"\n',
        'X = ["python", "-m", "§.p.a"]\n',
        'X = "import §.p.a; §.p.a.main()"\n',
        'X = "§.p"\n',
        'X = "§.p.no_such_name"\n',
        'X = f"§.p.{1}"\n',
        'X = f"§.{1}"\n',
        # (c) 文字の中のパスと、つないだパス
        'X = "§/p/a.py"\n',
        'X = "説明は§/p/a.py。"\n',
        'X = f"{1}/§/p/a.py"\n',
        'X = "§/p/"\n',
        'X = "§/p/no_such_file.py"\n',
        'X = "§/**/*.py"\n',
        'X = ROOT / "§" / "p" / "a.py"\n',
        'X = ROOT / "§" / "p"\n',
        'X = ROOT / "§" / "p" / name\n',
        'X = (ROOT / "§" / "p").glob("*.py")\n',
        'X = ROOT / "§/p" / "a.py"\n',
        'X = Path("§", "p", "a.py")\n',
        'X = ROOT.joinpath("§", "p/a.py")\n',
        'X = os.path.join(ROOT, "§", "p", "a.py")\n',
        'X = str(Path("§") / "p" / "a.py")\n',
        # (d) Python でないファイルを通す
        'X = "§/run.sh"\n',
        'X = ROOT / "§" / "run.sh"\n',
        # 台本だけがある保存先のフォルダを指す（D52 の仮置き 38）
        'X = "§/scripts/"\n',
        'X = ROOT / "§" / "scripts"\n',
    ],
)
def test_a_test_reaches_the_tool_it_names(tmp_path: Path, text: str) -> None:
    root = _tree(
        tmp_path,
        {
            "§/p/__init__.py": "",
            "§/p/a.py": "",
            "§/q/b.py": "",
            "§/run.sh": "python -m §.p.a\n",
            "§/scripts/run.sh": "python -m §.p.a\n",
            "tests/unit/test_x.py": text,
            "tests/unit/test_other.py": "import §.q.b\nimport json\n",
        },
    )
    assert "tests/unit/test_x.py" in _reaches(root, "§/p/a.py")
    assert _reaches(root, "§/p/a.py") <= {"tests/unit/test_x.py"}


@pytest.mark.parametrize(
    "text",
    [
        '"""説明: §/p/a.py と §.p.a。"""\n',
        "# §/p/a.py\n",
        'def f():\n    """§.p.a"""\n',
        'X = "§/q/b.py"\n',
        'X = ROOT / "§" / "q" / "b.py"\n',
        'X = "§.txt"\n',
        'X = "§: a"\n',
        'X = "my§.p.a"\n',
        "import json\n",
    ],
)
def test_a_test_does_not_reach_a_tool_it_only_describes(tmp_path: Path, text: str) -> None:
    root = _tree(tmp_path, {"§/p/a.py": "", "§/q/b.py": "", "tests/test_x.py": text})
    assert _reaches(root, "§/p/a.py") == set()


def test_imports_are_followed_through_every_kind_of_file(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "§/a.py": "",
            "§/b.py": "from . import a\n",
            "§/p/__init__.py": "from .inner import x\n",
            "§/p/inner.py": "from ..b import y\n",
            "§/p/leaf.py": "",
            "src/pkg/__init__.py": "",
            "src/pkg/m.py": "",
            "src/pkg/n.py": "from pkg import m\n",
            "tests/fixtures/f.py": "import §.p.leaf\n",
            "tests/unit/conftest.py": "import pkg.n\n",
            "tests/unit/test_x.py": "from tests.fixtures import f\n",
            "tests/unit/sub/test_y.py": "",
            "tests/other/test_z.py": "",
        },
    )
    # 途中の `__init__.py` の import も、相対の import もたどる。
    assert _reaches(root, "§/a.py") == {"tests/unit/test_x.py"}
    assert _reaches(root, "§/p/__init__.py") == {"tests/unit/test_x.py"}
    # 上の場所の `conftest.py` は、その下の全部のテストに効く。
    under_unit = {"tests/unit/test_x.py", "tests/unit/sub/test_y.py"}
    assert _reaches(root, "src/pkg/m.py") == under_unit


def test_strings_are_followed_in_tools_but_not_in_the_product(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "§/a.py": 'X = "§.b"\n',
            "§/b.py": "",
            "§/c.py": "",
            "src/pkg.py": 'X = "§.c"\n',
            "tests/test_x.py": "import §.a\nimport pkg\n",
        },
    )
    assert _reaches(root, "§/b.py") == {"tests/test_x.py"}
    assert _reaches(root, "§/c.py") == set()


def test_a_string_reaches_a_python_file_of_the_tests_but_not_a_directory(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "tests/fixtures/h.py": "",
            "tests/fixtures/g.py": "",
            "tests/test_name.py": 'X = "tests.fixtures.h"\n',
            "tests/test_path.py": 'X = ROOT / "tests" / "fixtures" / "h.py"\n',
            "tests/test_directory.py": 'X = "tests/fixtures/"\nY = "tests.fixtures"\n',
        },
    )
    assert _reaches(root, "tests/fixtures/h.py") == {"tests/test_name.py", "tests/test_path.py"}
    assert _reaches(root, "tests/fixtures/g.py") == set()


def test_a_changed_test_file_reaches_itself_and_a_deleted_file_still_resolves(
    tmp_path: Path,
) -> None:
    root = _tree(
        tmp_path,
        {"§/a.py": "", "tests/test_x.py": "from § import gone\n", "tests/test_y.py": ""},
    )
    assert _reaches(root, "tests/test_y.py") == {"tests/test_y.py"}
    assert _reaches(root, "§/gone.py") == {"tests/test_x.py"}
    assert _reaches(root, "§/a.py", "§/gone.py") == set()


def test_tests_of_skills_are_followed_too(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"§/a.py": "", ".claude/skills/s/tests/test_s.py": "import §.a\n"})
    assert _reaches(root, "§/a.py") == {".claude/skills/s/tests/test_s.py"}


# --- 絞る仕組み自身と、求められないとき ------------------------------------------------------


def test_the_narrowing_rules_are_not_read_as_references(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "conftest.py": "import §.ci.rules\n",
            "§/__init__.py": "",
            "§/ci/rules.py": 'X = "§/"\nfrom § .ci import more\n',
            "§/ci/more.py": "",
            "§/a.py": "",
            "tests/test_x.py": "",
            # テストを台に配る時間の表。テストの名前が並ぶが、テストへの道筋には数えない。
            "§/ci/times.tsv": "tests/test_x.py\t1.0\n",
            "tests/test_rules.py": 'import §.ci.rules\nX = "§/ci/times.tsv"\n',
        },
    )
    assert _reaches(root, "§/a.py") == set()
    assert _reaches(root, "tests/test_x.py") == {"tests/test_x.py"}
    assert _reaches(root, "§/ci/more.py") == {"tests/test_rules.py"}


def test_a_root_conftest_that_uses_another_tool_stops_the_narrowing(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "conftest.py": "def f():\n    import §.ci.rules\n",
            "§/ci/rules.py": "import §.a\n",
            "§/a.py": "",
        },
    )
    with pytest.raises(ReachError, match="conftest"):
        ReachGraph(root, ())


def test_a_file_with_broken_syntax_stops_the_narrowing(tmp_path: Path) -> None:
    with pytest.raises(SyntaxError):
        ReachGraph(_tree(tmp_path, {"§/a.py": "def broken(:\n"}), ())


# --- Voyager Research Engine の本体が import する外のツール（第4.10.1節） ------------------


def test_runner_tools_follow_imports_only(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "§/ops/research_runner/runner.py": (
                "from §.ops import inside\nfrom §.direct import x\n"
                'X = ["-m", "§.launched"]\ndef f():\n    from §.p.q import late\n'
            ),
            "§/ops/runner_ci/cli.py": "import §.checked\n",
            "§/ops/inside.py": "import §.via_ops\n",
            "§/ops/separate.py": "import §.unused\n",
            "§/direct.py": "from §.beyond import y\n",
            "§/beyond.py": "",
            "§/launched.py": "",
            "§/checked.py": "",
            "§/via_ops.py": "",
            "§/unused.py": "",
            "§/p/__init__.py": "",
            "§/p/q/__init__.py": "",
            "§/p/q/late.py": "",
            "§/p/q/other.py": "",
        },
    )
    names = {
        "direct",
        "beyond",
        "checked",
        "via_ops",
        "p/__init__",
        "p/q/__init__",
        "p/q/late",
    }
    expected = {_tool(f"§/{name}.py") for name in names}
    assert ReachGraph(root, ()).runner_tools() == expected


@pytest.mark.parametrize("missing", ["research_runner", "runner_ci"])
def test_a_missing_runner_stops_the_narrowing(tmp_path: Path, missing: str) -> None:
    files = {f"§/ops/{name}/a.py": "" for name in ("research_runner", "runner_ci")}
    del files[f"§/ops/{missing}/a.py"]
    with pytest.raises(ReachError, match=missing):
        ReachGraph(_tree(tmp_path, files), ()).runner_tools()


# --- 本物のリポジトリでの見本（第6.5節の 2） ------------------------------------------------


@pytest.fixture(scope="module")
def real() -> ReachGraph:
    return ReachGraph(REPO_ROOT, ())


def test_known_oversights_of_an_import_only_rule_are_reached(real: ReachGraph) -> None:
    # シェルの台本を通した起動
    probe = real.tests_reaching(_tool("§/survey/mt5_api_probe.py"))
    assert _test("unit/test_aws_probe_scripts.py") in probe
    # テスト用の部品を、別のプロセスとして名前で起動する
    for name in ("parallel_harness", "parallel_second_interrupt"):
        reaching = real.tests_reaching(f"tests/fixtures/evaluation/{name}.py")
        assert _test("unit/app/test_parallel_search.py") in reaching


def test_a_test_that_reads_the_runner_as_text_reaches_all_of_it(real: ReachGraph) -> None:
    runner = sorted((REPO_ROOT / _tool("§/ops/research_runner")).rglob("*.py"))
    assert runner
    for path in runner:
        reaching = real.tests_reaching(path.relative_to(REPO_ROOT).as_posix())
        assert _test(_tool("unit/§/test_research_runner_reason_literals.py")) in reaching


def test_the_runner_tools_of_the_repository(real: ReachGraph) -> None:
    tools = real.runner_tools()
    assert _tool("§/cloud/compute_agent/agent.py") in tools  # 直に import する物
    assert _tool("§/viewer/names.py") in tools  # その先の部品
    assert _tool("§/cards/figure_script.py") in tools  # 関数の中の import
    assert _tool("§/cloud/compute_agent/__init__.py") in tools
    # 別のプログラムとして起動するだけのツールは足さない（D52 の決定 31）。
    assert _tool("§/cards/figures.py") not in tools
    assert _tool("§/viewer/research_viewer.py") not in tools
    assert _tool("§/cloud/compute_agent/__main__.py") not in tools


def test_unrelated_tests_are_left_out(real: ReachGraph) -> None:
    reaching = real.tests_reaching(_tool("§/survey/spread_table.py"))
    assert _test("unit/test_spread_table.py") in reaching
    assert _test("unit/common/test_immutability.py") in real.tests
    assert _test("unit/common/test_immutability.py") not in reaching
    assert len(reaching) < len(real.tests) / 2


def test_a_tool_without_tests_is_reached_by_none() -> None:
    """全部のツールを指す文字がどこかに入ると、「どのテストも届かない」の守りが働かなくなる。"""
    nobody = _tool("§/no_test_names_this.py")
    assert ReachGraph(REPO_ROOT, [nobody]).tests_reaching(nobody) == set()


def test_the_tests_of_the_narrowing_do_not_count_as_tests_of_other_tools(real: ReachGraph) -> None:
    """判定のテストは、見本に挙げるツールを実行しない。届くと数えると、同じ守りが働かなくなる。"""
    names = ("narrowing", "reach", "shards")
    narrowing_tests = {f"tests/unit/tools/test_ci_{name}.py" for name in names}
    assert narrowing_tests <= real.tests
    others = [
        path.relative_to(REPO_ROOT).as_posix()
        for path in sorted((REPO_ROOT / _tool("§")).rglob("*.py"))
        if (REPO_ROOT / _tool("§/ci")) not in path.parents
        and path != REPO_ROOT / _tool("§/__init__.py")
    ]
    assert others
    assert [path for path in others if real.tests_reaching(path) & narrowing_tests] == []
