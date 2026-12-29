"""幅の表の後継の版を切り替える PR の本文に貼る、前後の違いの 3 行を書き出す（D50 の実装 PR 8）。

使い方（リポジトリのルートディレクトリで。版管理の記録 `manifest.json` だけを読む。値の表も系列も
開かない）::

    uv run python -m tools.ops.successor_differences --after <新しい版> [--before <前の版>]

`--before` を省くのは、最初の切り替えだけ。出すのはツールの版・必要な日数・元の表の版（確認ページ
3 回目の軽い c）。違ってよいかは、切り替えの PR を merge する人間が見て決める。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.marketdata.domain.spread_sealed import spread_sealed_part_of
from odyssey_fx.marketdata.domain.spread_table import version_id

_NONE: Final = "（前の版は無い）"


class Unreadable(ValueError):
    """記録が読めない・後継の版ではない。"""


def facts_of(tables_root: Path, version: str) -> dict[str, str]:
    """後継の版の記録から、並べる 3 つを読む。"""
    try:
        manifest: Any = json.loads(
            (tables_root / version / "manifest.json").read_text(encoding="utf-8")
        )
        identity = manifest["identity"]
        part = spread_sealed_part_of(identity)
        base = str(manifest["base"]["id"])
        same = version_id(identity) == version
    except (OSError, ValueError, KeyError, TypeError, KernelValueError) as error:
        raise Unreadable(f"版 {version} の記録が読めない（{type(error).__name__}）") from None
    if part is None or not same:
        raise Unreadable(f"版 {version} は後継の版の記録ではない")
    return {
        "ツールの版": f"{part.tool} {part.tool_version}",
        "必要な日数": str(part.required.days),
        "元の表の版": base,
    }


def lines(before: dict[str, str] | None, after: dict[str, str]) -> list[str]:
    out = []
    for name, new in after.items():
        old = _NONE if before is None else before[name]
        mark = "" if before is None else "（同じ）" if old == new else "（違う）"
        out.append(f"- {name}: {old} → {new}{mark}")
    return out


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.ops.successor_differences")
    parser.add_argument("--after", required=True, help="切り替えた後の後継の版")
    parser.add_argument("--before", help="切り替える前の後継の版（最初の切り替えでは省く）")
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    arguments = parser.parse_args(argv)
    root = arguments.repo_root / "data" / "spread_tables"
    try:
        before = None if arguments.before is None else facts_of(root, arguments.before)
        after = facts_of(root, arguments.after)
    except Unreadable as error:
        sys.stderr.write(f"{error}\n")
        return 2
    sys.stdout.write("\n".join(lines(before, after)) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
