"""足りない部品の一覧のツールのコマンド（D49 §5.5、実装 PR 2 の選択 10）。

使い方（リポジトリのルートディレクトリで）::

    uv run python -m tools.ops.components check
    uv run python -m tools.ops.components page --as-of 2026-12-21 <出力の HTML>

- `check`: 正本 `docs/components/requests.yaml` を検査し、合否と食い違いを表示する（CI のテストと
  同じ関数）。
- `page`: 正本を検査し、通ったときだけ一覧のページの HTML を 1 ファイル書く。`--as-of` は
  見出しの週を決める日付（同じ正本と同じ日付から同じ HTML）。出力先に既にファイルがあれば
  上書きせずに止める。公開は司令塔が行う（決定 D49-4）。

終了コード: 0 = 合格（書いた）、1 = 不合格（書かない）、2 = 入力の誤り。成績の数値は扱わない。
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from tools.ops.components.page import render_page
from tools.ops.components.requests import REQUESTS_PATH, read_requests

__all__ = ["main"]

_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _check(repo: Path) -> int:
    requests, problems = read_requests(repo)
    if requests is None:
        print(f"不合格（{REQUESTS_PATH}）:")
        for problem in problems:
            print(f"- {problem}")
        return 1
    print(f"合格（{REQUESTS_PATH}。項目 {len(requests.items)} 件）")
    return 0


def _page(repo: Path, as_of: str, out: Path) -> int:
    try:
        day = date.fromisoformat(as_of) if _DAY.fullmatch(as_of) else None
    except ValueError:
        day = None
    if day is None:
        print(f"--as-of が日付（YYYY-MM-DD）でない: {as_of}", file=sys.stderr)
        return 2
    if out.exists():
        print(f"出力先に既にファイルがある（上書きしない）: {out}", file=sys.stderr)
        return 1
    requests, problems = read_requests(repo)
    if requests is None:
        print(f"不合格（{REQUESTS_PATH}。ページを作らない）:")
        for problem in problems:
            print(f"- {problem}")
        return 1
    try:
        out.write_text(render_page(requests, as_of=day), encoding="utf-8")
    except OSError as exc:
        print(f"出力先に書けない: {out}: {exc}", file=sys.stderr)
        return 1
    print(f"書いた: {out}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.ops.components")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="正本を検査する")
    page = commands.add_parser("page", help="正本から一覧のページの HTML を作る")
    page.add_argument("--as-of", required=True, help="見出しの週を決める日付（YYYY-MM-DD）")
    page.add_argument("out", type=Path, help="出力の HTML のパス")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    repo = Path.cwd()
    if args.command == "check":
        return _check(repo)
    return _page(repo, args.as_of, args.out)
