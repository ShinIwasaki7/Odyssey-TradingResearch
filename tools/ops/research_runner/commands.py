"""実行器が起動してよいコマンドの許可の一覧（D25 §4.6 の `COST_RISK`、§2.2・§2.5）。

D25 §4.6 の表: 「実行器が起動するコマンドは許可の一覧（第2.2節の表のコマンドと `git`・`gh`・
`claude`）だけで、一覧に無いコマンドが要る段に来た」なら全体の停止（`COST_RISK`）。費用 0・費用の
発生は人間の go（D25 §2.5 の表）を、起動の手前で機械的に守る。

- 段が組み立てて切り離して起動する処理（審査・固定の前の確かめ・最終検証・再現）は、起動の直前に
  この一覧で確かめる（`Runner._spawn`）。一覧に無ければ起動せず、当たったカードを添えて全体の停止。
- 一覧の `odyssey-fx experiment` の部分命令は、D25 §2.2 の表の `run`（実行の包みの中）・`report`・
  `ledger`・`reproduce`・`review`・`final-validate` と、D25 §6.5（D25-17 (a)、PR #190）で実行器が
  起動する固定のコマンド `fix`、D46（前さばき。実装 PR 4）で実行器が起動する `screen`。
- 一覧の道具のモジュール（`ALLOWED_TOOL_MODULES`）は、`odyssey-fx` の頭から最後の `odyssey-fx` を
  除いた頭（既定 `uv run --frozen`）に `python -m <モジュール>` を続けた形だけを許す。いまは
  Mac で走った比較の基準の実験を研究の置き場の共有の写しへ一度だけ上げる道具
  `tools.ops.baselines.share` だけ（D45 第18節の仮置き 3。研究の置き場への書き込みだけで、
  計算機を起こさない）。
- 中身は読まない（コマンドの形だけを見る）。費用を発生させない・外に問い合わせない。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

__all__ = [
    "ALLOWED_EXPERIMENT_COMMANDS",
    "ALLOWED_PROGRAMS",
    "ALLOWED_TOOL_MODULES",
    "unlisted_command",
]

#: `odyssey-fx experiment` の許可した部分命令（D25 §2.2・§6.5、D46 §8.2）。
ALLOWED_EXPERIMENT_COMMANDS: Final = frozenset(
    {"run", "report", "ledger", "reproduce", "review", "final-validate", "fix", "screen"}
)
#: `odyssey-fx` の外で許可したプログラム（D25 §4.6 の表の `git`・`gh`・`claude`）。
ALLOWED_PROGRAMS: Final = frozenset({"git", "gh", "claude"})
#: `python -m` で起動してよい道具のモジュール（D45 第18節の仮置き 3。基準の実験の共有の写しを
#: 上げる道具だけ）。
ALLOWED_TOOL_MODULES: Final = frozenset({"tools.ops.baselines.share"})


def unlisted_command(command: Sequence[str], odyssey: Sequence[str]) -> str | None:
    """`command` が許可の一覧に無ければ、その名前（問いの背景に書く短い文字列）を返す。

    `odyssey` は `odyssey-fx` を走らせるコマンドの頭（既定 `uv run --frozen odyssey-fx`）。
    道具のモジュールは、その頭の最後を除いた頭（既定 `uv run --frozen`）に
    `python -m <モジュール>` を続けた形で確かめる。一覧にあれば `None`。
    """
    parts = list(command)
    head = list(odyssey)
    if not parts:
        return "（空のコマンド）"
    runner = head[:-1]
    if (
        runner
        and parts[: len(runner)] == runner
        and parts[len(runner) : len(runner) + 2]
        == [
            "python",
            "-m",
        ]
    ):
        module = parts[len(runner) + 2] if len(parts) > len(runner) + 2 else ""
        return None if module in ALLOWED_TOOL_MODULES else f"python -m {module}".rstrip()
    if head and parts[: len(head)] == head:
        rest = parts[len(head) :]
        if len(rest) >= 2 and rest[0] == "experiment" and rest[1] in ALLOWED_EXPERIMENT_COMMANDS:
            return None
        return "odyssey-fx " + " ".join(rest[:2])
    if parts[0] in ALLOWED_PROGRAMS:
        return None
    return parts[0]
