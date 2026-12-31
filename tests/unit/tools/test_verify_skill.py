"""動作確認の Skill（`.claude/skills/verify/SKILL.md`）の命令が、正本と食い違わないことのテスト。

- ガードテストの一覧が、正本（PR レビューの方針 §4 の 2026-12-24 の注記）と同じで、
  挙げたファイルがある。
- 並列の命令が、正本の 2026-12-22 の注記と同じ。
- 静的検査 4 つがそろっている。
- `&` で並べた命令でも、`SIGINT` が無視されない（中断を確かめるテストが、並べても落ちない）。
- 命令の中のツールと、案内するファイルがある。
- 名前が `verify` のままで、Claude が自分から使える（Claude Code がコミットの前に促す条件）。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Final

import pytest

pytestmark = pytest.mark.repo_inputs("docs/pr_review_policy.md", "docs/design/D43_mockup/")

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
SKILL: Final = REPO_ROOT / ".claude" / "skills" / "verify" / "SKILL.md"
POLICY: Final = REPO_ROOT / "docs" / "pr_review_policy.md"

_TEST_PATH: Final = re.compile(r"tests/[\w/]+(?:\.py)?")


def _skill() -> str:
    return SKILL.read_text(encoding="utf-8")


def _guards_in_policy() -> set[str]:
    text = POLICY.read_text(encoding="utf-8")
    start = text.index("3. **ガードテスト**")
    block = re.search(r"```\n(?P<body>.*?)```", text[start:], re.DOTALL)
    assert block is not None
    return set(_TEST_PATH.findall(block["body"]))


def _guards_in_skill() -> set[str]:
    lines = [line for line in _skill().splitlines() if line.startswith("run guard")]
    return {path for line in lines for path in _TEST_PATH.findall(line)}


def test_claude_code_asks_for_this_skill_before_commits() -> None:
    # この名前で、Claude が自分から使える設定のときだけ、コミットの前に使うよう促される。
    front = _skill().split("---\n")[1]
    assert "name: verify\n" in front
    assert "disable-model-invocation" not in front


def test_guard_tests_match_the_policy() -> None:
    guards = _guards_in_policy()
    assert guards
    assert _guards_in_skill() == guards
    for path in guards:
        assert (REPO_ROOT / path).exists(), path


def test_parallel_command_matches_the_policy() -> None:
    command = (
        "uv run --frozen --with pytest-xdist==3.9.0 --with execnet==2.1.2 pytest{}"
        " -n 4 --dist loadfile"
    )
    assert command.format("") in POLICY.read_text(encoding="utf-8")
    assert command.format(" -q") in _skill()


def test_all_four_static_checks_are_run() -> None:
    skill = _skill()
    for command in ("ruff check .", "ruff format --check .", "lint-imports", "mypy"):
        assert f" uv run {command} &" in skill


def _run_function() -> str:
    lines = [line for line in _skill().splitlines() if line.startswith("run() {")]
    assert len(lines) == 1
    return lines[0]


@pytest.mark.parametrize("shell", ["sh", "bash", "zsh"])
def test_background_commands_do_not_ignore_sigint(tmp_path: Path, shell: str) -> None:
    # シェルは `&` で並べた命令に `SIGINT` を無視させる。`run` がそれを元に戻さないと、
    # `SIGINT` で中断を確かめるテストが、Skill の命令で実行したときだけ落ちる。
    if shutil.which(shell) is None:
        pytest.skip(f"{shell} が無い")
    probe = "import signal; print(signal.getsignal(signal.SIGINT) is signal.default_int_handler)"
    script = "\n".join(
        [
            'O="$1"',
            _run_function(),
            'run probe "$2" -c "$3" &',
            "run failing sh -c 'exit 7' &",
            "wait",
        ]
    )
    done = subprocess.run(
        [shell, "-c", script, shell, str(tmp_path), sys.executable, probe],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert (tmp_path / "probe.txt").read_text(encoding="utf-8").strip() == "True"
    # 終了コードは、元の命令の物がそのまま出る。
    assert sorted(done.stdout.split("\n")) == ["", "failing exit=7", "probe exit=0"]


def test_every_command_block_sets_its_output_folder() -> None:
    # 別々の呼び出しで打つので、`$O` を使う命令のまとまりは、その中で `O` を決める。
    blocks = re.findall(r"^```\n(.*?)^```", _skill(), re.DOTALL | re.MULTILINE)
    using = [block for block in blocks if "$O" in block]
    assert len(using) == 2
    assert all(block.startswith("O=<O>") for block in using)


def test_files_the_skill_points_to_exist() -> None:
    skill = _skill()
    for path in (
        "tests/golden/README.md",
        "tests/fixtures/research_runner.py",
        "tools/ci/test_times.tsv",
        "tools/viewer/demo_screens.py",
        "docs/design/D43_mockup/",
    ):
        assert path in skill
        assert (REPO_ROOT / path).exists(), path
    assert "from tools.ci.reach import ReachGraph" in skill
    assert (REPO_ROOT / "tools" / "ci" / "reach.py").exists()
