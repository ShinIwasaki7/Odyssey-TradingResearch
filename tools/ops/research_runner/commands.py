"""Voyager Research Engine が起動してよいコマンドの許可の一覧（D25 §4.6 の `COST_RISK`、
§2.2・§2.5）。

D25 §4.6 の表: 「実行器が起動するコマンドは許可の一覧（第2.2節の表のコマンドと `git`・`gh`・
`claude`）だけで、一覧に無いコマンドが要る段に来た」なら全体の停止（`COST_RISK`）。費用 0・費用の
発生は人間の go（D25 §2.5 の表）を、起動の手前で機械的に守る。

- 段が組み立てて切り離して起動する処理（審査・固定の前の検査・最終検証・再現）は、起動の直前に
  この一覧で確かめる（`Runner._spawn`）。一覧に無ければ起動せず、当たったカードを添えて全体の停止。
- 一覧の `odyssey-fx experiment` の部分命令は、D25 §2.2 の表の `run`（実行の包みの中）・`report`・
  `ledger`・`reproduce`・`review`・`final-validate` と、D25 §6.5（D25-17 (a)、PR #190）で
  Voyager Research Engine が起動する固定のコマンド `fix`、D46（事前スクリーニング。実装 PR 4）で
  Voyager Research Engine が起動する `screen`。
- 仮説カードのツール（`python -m tools.ops.hypothesis_cards`）は、段の比較の 2 つの固定の形だけを
  許す（D45 §21.1 の 1 = A、§22）: 段 1 つを実行する `run-stage <カード> --stage <番号>` と、表を
  作る `write-stage-table <カード>`。引数の並びまで一致したときだけ通し、`--card-rerun` と、同じ
  ツールのほかの命令は断る。`run-stage` に付ける `--ledger-switched`（試行台帳の版の切り替えの手順を
  踏んだ印）は、台帳の版の機械の検査に通った起動（`ledger_checked`）だけに許す。試行台帳の保存先が
  手元の間は、最後に `--ledger-root <実行用の worktree>` が付く（D71 §7.6）。付くか付かないかも、
  渡す場所も、起動する側が言った `ledger_root` と一致したときだけ通す。
- 中身は読まない（コマンドの形だけを見る）。費用を発生させない・外に問い合わせない。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

__all__ = [
    "ALLOWED_EXPERIMENT_COMMANDS",
    "ALLOWED_PROGRAMS",
    "CARD_TOOL",
    "LEDGER_ROOT",
    "PYTHON",
    "run_stage_command",
    "stage_table_command",
    "unlisted_command",
]

#: `odyssey-fx experiment` の許可した部分命令（D25 §2.2・§6.5、D46 §8.2）。
ALLOWED_EXPERIMENT_COMMANDS: Final = frozenset(
    {"run", "report", "ledger", "reproduce", "review", "final-validate", "fix", "screen"}
)
#: `odyssey-fx` の外で許可したプログラム（D25 §4.6 の表の `git`・`gh`・`claude`）。
ALLOWED_PROGRAMS: Final = frozenset({"git", "gh", "claude"})
#: Python を実行するコマンドの頭と、仮説カードのツールの呼び方。
PYTHON: Final = ("uv", "run", "--frozen", "python")
CARD_TOOL: Final = ("-m", "tools.ops.hypothesis_cards")
#: 台帳の版の切り替えの手順を踏んだ印（D45 §20.6.3）。
_LEDGER_SWITCHED: Final = "--ledger-switched"
#: 試行台帳の宣言と台帳だけを読み書きする場所を渡す引数（D71 §7.6）。
LEDGER_ROOT: Final = "--ledger-root"
_CARD_ID: Final = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_UNAVAILABLE: Final = re.compile(r"[0-2]=[A-Z_]+")


def run_stage_command(
    card_id: str, number: int, *, snapshots: str, out: str, ledger_root: str | None = None
) -> list[str]:
    """段 1 つを実行する固定の形（段の worktree のルートディレクトリで実行する）。`ledger_root` は
    試行台帳の保存先が手元のときの実行用の worktree。S3 のときは `None`（引数を付けない）。"""
    return [
        *PYTHON,
        *CARD_TOOL,
        "run-stage",
        card_id,
        "--stage",
        str(number),
        "--snapshots",
        snapshots,
        "--out",
        out,
        _LEDGER_SWITCHED,
        *_ledger_root_part(ledger_root),
    ]


def _ledger_root_part(ledger_root: str | None) -> list[str]:
    return [] if ledger_root is None else [LEDGER_ROOT, ledger_root]


def stage_table_command(card_id: str, *, out: str, unavailable: Sequence[str]) -> list[str]:
    """段の比較の表を作る固定の形（実行用の worktree のルートディレクトリで実行する）。"""
    declared = [part for item in unavailable for part in ("--unavailable", item)]
    return [*PYTHON, *CARD_TOOL, "write-stage-table", card_id, "--out", out, *declared]


def _is_run_stage(rest: Sequence[str], ledger_root: str | None) -> bool:
    return (
        len(rest) >= 9
        and rest[0] == "run-stage"
        and _CARD_ID.fullmatch(rest[1]) is not None
        and rest[2] == "--stage"
        and rest[3] in {"0", "1", "2"}
        and rest[4] == "--snapshots"
        and rest[6] == "--out"
        and not any(value.startswith("-") for value in (rest[5], rest[7]))
        and rest[8] == _LEDGER_SWITCHED
        and list(rest[9:]) == _ledger_root_part(ledger_root)
    )


def _is_stage_table(rest: Sequence[str]) -> bool:
    declared = rest[4:]
    return (
        len(rest) >= 4
        and rest[0] == "write-stage-table"
        and _CARD_ID.fullmatch(rest[1]) is not None
        and rest[2] == "--out"
        and not rest[3].startswith("-")
        and len(declared) % 2 == 0
        and all(name == "--unavailable" for name in declared[::2])
        and all(_UNAVAILABLE.fullmatch(value) for value in declared[1::2])
    )


def _unlisted_card_tool(
    rest: Sequence[str], *, ledger_checked: bool, ledger_root: str | None
) -> str | None:
    """仮説カードのツールの命令（`rest` は命令の名前から後ろ）。"""
    stage = _is_run_stage(rest, ledger_root)
    if _is_stage_table(rest) or (stage and ledger_checked):
        return None
    name = " ".join((*CARD_TOOL[1:], *rest[:1]))
    if stage:
        return f"{name}（台帳の版の検査に通っていない {_LEDGER_SWITCHED}）"
    return name


def unlisted_command(
    command: Sequence[str],
    odyssey: Sequence[str],
    *,
    ledger_checked: bool = False,
    ledger_root: str | None = None,
) -> str | None:
    """`command` が許可の一覧に無ければ、その名前（問いの背景に書く短い文字列）を返す。

    `odyssey` は `odyssey-fx` を実行するコマンドの頭（既定 `uv run --frozen odyssey-fx`）。
    `ledger_checked` は、起動の直前に台帳の版の機械の検査に通ったこと（D45 §22）。`ledger_root` は、
    段のコマンドに付いていなければならない台帳の場所（`None` なら、付いていれば断る）。一覧にあれば
    `None`。
    """
    parts = list(command)
    head = list(odyssey)
    tool = [*PYTHON, *CARD_TOOL]
    if parts[: len(tool)] == tool:
        return _unlisted_card_tool(
            parts[len(tool) :], ledger_checked=ledger_checked, ledger_root=ledger_root
        )
    if not parts:
        return "（空のコマンド）"
    if head and parts[: len(head)] == head:
        rest = parts[len(head) :]
        if len(rest) >= 2 and rest[0] == "experiment" and rest[1] in ALLOWED_EXPERIMENT_COMMANDS:
            return None
        return "odyssey-fx " + " ".join(rest[:2])
    if parts[0] in ALLOWED_PROGRAMS:
        return None
    return parts[0]
