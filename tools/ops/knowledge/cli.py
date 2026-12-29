"""外部知識の要約集の検査のコマンド（D47 §4.3 の 3・§4.4、実装 PR 2）。

使い方（リポジトリのルートディレクトリで）::

    uv run python -m tools.ops.knowledge check

- `check`: 保存先 `research/knowledge/` の全部（要約 1 本ずつの書式と、全体の本数・合計の字数）を
  検査し、合否と食い違いを表示する。要約の書き手が書いた要約を検査するときも、保存先の全部を
  当てる（CI のテストと同じ関数。全体の上限は足した後の保存先で見る）。引数は取らない。

終了コード: 0 = 合格、1 = 不合格、2 = 入力の誤り。成績の数値は扱わない。
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from tools.ops.knowledge.summary import (
    KNOWLEDGE_DIR,
    MAX_SUMMARIES,
    MAX_TOTAL_CHARS,
    check_place,
)


def _check(repo: Path) -> int:
    result = check_place(repo / KNOWLEDGE_DIR)
    if result.passed:
        print(
            f"合格（要約 {result.summaries} 本／{MAX_SUMMARIES} 本、"
            f"合計 {result.total_chars} 字／{MAX_TOTAL_CHARS} 字）"
        )
        return 0
    print("不合格")
    for name, problems in sorted(result.problems.items()):
        for problem in problems:
            print(f"  - {KNOWLEDGE_DIR}/{name}: {problem}")
    for problem in result.overall:
        print(f"  - 全体: {problem}")
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.ops.knowledge",
        description="外部知識の要約集の検査（D47 §4.4）",
    )
    parser.add_argument("--repo", default=".", help="リポジトリのルートディレクトリ")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="research/knowledge/ の全部を検査する")
    arguments = parser.parse_args(argv)
    repo = Path(arguments.repo)
    if not repo.is_dir():
        print(f"リポジトリのルートディレクトリが無い: {repo}", file=sys.stderr)
        return 2
    return _check(repo)
