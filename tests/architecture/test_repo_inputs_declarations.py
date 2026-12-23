"""テストの入力の申告（マーカー `repo_inputs`）の書き方（D52 第4.3節）。

書き方を誤った申告（区切りの抜け、関数に付けたもの）は、どのパスにも当たらないか読まれない。
守りのフックが拾えない読みを手で申告した所では、誤りがほかの検査で見つからないので、字句で
確かめる。
"""

from __future__ import annotations

import ast
from pathlib import Path

from tools.ci.repo_inputs import MARKER, declaration_problem

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_ROOTS = ("tests", ".claude/skills")


def _marker_calls(tree: ast.AST) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and ast.unparse(node.func) in (f"pytest.mark.{MARKER}", f"mark.{MARKER}")
    ]


def _module_level_calls(tree: ast.Module) -> list[ast.Call]:
    return [
        call
        for statement in tree.body
        if isinstance(statement, ast.Assign)
        and [ast.unparse(target) for target in statement.targets] == ["pytestmark"]
        for call in _marker_calls(statement)
    ]


def _problems(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    calls = _marker_calls(tree)
    found = []
    if len(calls) > 1:
        found.append("申告が 2 つ以上ある（1 つにまとめる）")
    if len(_module_level_calls(tree)) != len(calls):
        found.append("申告がモジュールの pytestmark の外にある（単位はテストファイル）")
    for call in calls:
        if not call.args or call.keywords:
            found.append("申告にはパスを 1 つ以上、位置引数で書く")
        for argument in call.args:
            value = argument.value if isinstance(argument, ast.Constant) else None
            problem = declaration_problem(value)
            if problem is not None:
                found.append(f"{ast.unparse(argument)}: {problem}")
                continue
            declared = str(value)
            if not declared.endswith("/") and (REPO_ROOT / declared).is_dir():
                found.append(f"{ast.unparse(argument)}: ディレクトリは `/` で終える")
            elif declared.endswith("/") and (REPO_ROOT / declared).is_file():
                found.append(f"{ast.unparse(argument)}: ファイルは `/` で終えない")
    return found


def test_every_declaration_is_written_in_the_agreed_form() -> None:
    files = [path for root in TEST_ROOTS for path in sorted((REPO_ROOT / root).rglob("*.py"))]
    problems = {
        str(path.relative_to(REPO_ROOT)): found for path in files if (found := _problems(path))
    }
    assert problems == {}


def test_a_wrong_declaration_is_reported(tmp_path: Path) -> None:
    sample = tmp_path / "test_sample.py"
    sample.write_text(
        "import pytest\n"
        'pytestmark = pytest.mark.repo_inputs("docs/design", "configs/")\n'
        '@pytest.mark.repo_inputs("docs/design/")\n'
        "def test_x() -> None: ...\n",
        encoding="utf-8",
    )
    assert _problems(sample) == [
        "申告が 2 つ以上ある（1 つにまとめる）",
        "申告がモジュールの pytestmark の外にある（単位はテストファイル）",
        "'docs/design': ディレクトリは `/` で終える",
        "'configs/': `docs/` か `research/` の下のパスだけを書く",
    ]
