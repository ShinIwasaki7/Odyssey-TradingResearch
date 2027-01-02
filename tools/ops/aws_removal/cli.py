"""研究用の AWS の資源を消す命令を出すツールの入口（D71 §3.11.4、手順書の順 8b）。

使う順::

    uv run python -m tools.ops.aws_removal count-commands --profile <管理者> --folder <前のフォルダ>
    uv run python -m tools.ops.aws_removal commands --profile <管理者> --folder <前のフォルダ>
    uv run python -m tools.ops.aws_removal count-commands --profile <管理者> --folder <後のフォルダ>
    uv run python -m tools.ops.aws_removal remaining --folder <後のフォルダ>

- ``count-commands``: 口座にある物を数えて、出力をフォルダに保存する命令を出す。
- ``commands``: 保存した出力を読み、消す物の一覧と、始める条件を出す。人間が条件を確かめて
  ``--human-checked`` を付けたときだけ、残っている物を消す命令を、順番に出す。一覧に無い物・
  確かめられない物があれば、命令を出さずに、その名前を出して止まる。
- ``remaining``: 消した後に保存した出力を読み、消す物が全部 0 かを判定する。

終了コード: 0 = 出せた・全部 0、1 = 出していない・0 でない・確かめられない、2 = 引数の誤り。

**AWS を呼ばない。** 命令を実行するのは人間だけ。封印の取得用の物（名前に `odyssey-mt5-probe` が
入る物）を消す命令は出さない。
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Collection, Sequence
from datetime import datetime
from pathlib import Path
from typing import Final
from zoneinfo import ZoneInfo

from tools.ops.aws_removal.counting import Counted, count_commands, load
from tools.ops.aws_removal.deleting import delete_steps, orphans, version_batches
from tools.ops.aws_removal.resources import (
    INSIDE,
    KINDS,
    LISTED,
    PROBE,
    PROFILES,
    PROJECT_TAG,
    Found,
)

__all__ = ["main"]

EXIT_OK: Final = 0
EXIT_STOPPED: Final = 1
EXIT_INPUT: Final = 2

_TOOL: Final = "uv run python -m tools.ops.aws_removal"
#: ツールが確かめられない、始める条件（D71 §3.11.1）。
_HUMAN_CONDITIONS: Final = (
    "順 7.4 の照合と、順 7.5 の写した後の検査が合格",
    "順 8 の 3 つ（固定値のテスト・全部のテスト・本物のデータの 1 本）が全部合格",
    "順 4 の `bring_home check` と、順 5b の `compare-s3` が、合格で終わっている"
    "（結果の記録を見る）",
    "予算 `odyssey-monthly` を消すと、AWS の費用の知らせが無くなる見込み。残す封印の取得用に、"
    "費用の予算を作るかを決めた（D71 の仮決定 146）",
)


class InputError(Exception):
    """引数の誤り（終了コード 2）。"""


def _profile(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.@+-]+", value):
        raise InputError("プロファイルの名前に、使えない文字がある")
    if value in PROFILES or PROBE in value:
        raise InputError(f"{value} は管理者のプロファイルでない")
    return value


def _folder(value: Path) -> Path:
    """出力は鍵の識別子を含むので、git のチェックアウトの外に置く。"""
    folder = value.expanduser().resolve()
    if any((place / ".git").exists() for place in (folder, *folder.parents)):
        raise InputError(f"リポジトリの外のフォルダを指定する: {folder}")
    if PROBE in str(folder):
        raise InputError(f"フォルダの名前に {PROBE} を入れない")
    return folder


def _existing(value: Path) -> Path:
    folder = _folder(value)
    if not folder.is_dir():
        raise InputError(f"数えた出力のフォルダが無い: {folder}")
    return folder


def _names(items: Sequence[Found]) -> None:
    for one in items:
        print(f"- {one.label}")


def _show(counted: Counted, folder: Path) -> None:
    """消す物の一覧と、今ある数。"""
    taken = max((path.stat().st_mtime for path in folder.glob("*.json")), default=None)
    if taken is not None:
        at = datetime.fromtimestamp(taken, tz=ZoneInfo("Asia/Tokyo"))
        print(f"数えた時刻: {at:%Y-%m-%d %H:%M} JST（{folder}）")
    print("■ 消す物の一覧（D71 第3.11.2節）と、今ある数")
    for kind, names in LISTED.items():
        if kind in INSIDE:
            continue
        for name in names:
            count = len(counted.of(kind, name))
            shown = "確かめられない" if kind in counted.unreadable else str(count)
            print(f"- {KINDS[kind]}: {name} … {shown}")
    print("\n■ 消さない物（封印の取得用）")
    _names([one for one in counted.found if one.for_probe])


def _problems(counted: Counted, seen: Collection[str]) -> list[str]:
    problems = [f"確かめられない: {KINDS[kind]}: {why}" for kind, why in counted.unreadable.items()]
    problems += counted.wrong_caller
    for one in counted.unlisted:
        if one.kind in INSIDE:
            problems.append(f"消す物の中に、一覧に無い物がある: {one.label}")
        elif one.label not in seen:
            problems.append(f"一覧に無い物: {one.label}")
    return problems


def _stop(what: str, problems: Sequence[str]) -> int:
    print(f"\n止めた: {what}（{len(problems)} 件）")
    for line in problems:
        print(f"- {line}")
    if any(line.startswith("一覧に無い物: ") for line in problems):
        print(
            "一覧に無い物は、人間が AWS の画面で何かを確かめる。消さずに残すと決めた物だけ、"
            "--seen '<種類:名前>' を 1 つずつ付けて、もう一度実行する。"
        )
    return EXIT_STOPPED


def _count_commands(args: argparse.Namespace) -> int:
    profile, folder = _profile(args.profile), _folder(args.folder)
    if folder.exists():
        raise InputError(f"もうあるフォルダには保存しない（前の出力と混ざるため）: {folder}")
    print("次の命令を、人間が全部実行する（読むだけで、何も変えない）。")
    print("スタック・利用者・バケットが無くなった後は、それを名前で読む命令が失敗してよい。\n")
    print(count_commands(profile, folder))
    return EXIT_OK


def _commands(args: argparse.Namespace) -> int:
    profile, folder = _profile(args.profile), _existing(args.folder)
    counted = load(folder)
    _show(counted, folder)
    problems = _problems(counted, args.seen)
    running = counted.of("instance", PROJECT_TAG)
    if running:
        problems.append(f"AWS の計算機が 0 台でない（{len(running)} 台）")
    problems += [
        f"スタックが無いのに、型板の物が残っている（人間が見て決める）: {label}"
        for label in orphans(counted)
    ]
    if problems:
        return _stop("消す命令は出していない", problems)
    if not any(one.listed for one in counted.found):
        print(f"\n消す物は残っていない。判定: {_TOOL} remaining --folder {folder}")
        return EXIT_OK
    print("\n■ 始める条件")
    print("- 【ツールが見た】数えた時刻に、AWS の計算機が 0 台。実行した人と口座も見た")
    for condition in _HUMAN_CONDITIONS:
        print(f"- 【人間が見る。ツールは確かめていない】{condition}")
    if not args.human_checked:
        print("\n消す命令は出していない。上の一覧と条件を全部確かめたら、--human-checked を付けて")
        print("もう一度実行する。1 つでも満たさなければ、消さない。")
        return EXIT_STOPPED
    files = []
    for number, batch in enumerate(version_batches(counted), start=1):
        files.append(folder / f"delete_versions_{number:03}.txt")
        files[-1].write_text(batch, encoding="utf-8")
    print("\n次の命令を、人間が上から 1 段ずつ実行する。**消した物は戻せない。**")
    print(
        "失敗した段があれば、次の段へ進まずに、新しいフォルダに数え直して、この命令からやり直す。"
    )
    for number, step in enumerate(delete_steps(counted, profile, files), start=1):
        print(f"\n■ {number}. {step.title}")
        if step.note:
            print(step.note)
        print(f"\n{step.text}")
    print("\n■ 終わったら、残りを数える（別の新しいフォルダに保存する）\n")
    print(f"{_TOOL} count-commands --profile {profile} --folder <新しいフォルダ>")
    return EXIT_OK


def _remaining(args: argparse.Namespace) -> int:
    folder = _existing(args.folder)
    counted = load(folder)
    _show(counted, folder)
    problems = [f"残っている: {one.label}" for one in counted.found if one.listed]
    problems += _problems(counted, args.seen)
    if problems:
        return _stop("残りが 0 と確かめられない。Mac Studio で再開しない", problems)
    print("\n合格: 消す物の残りは、全部 0。")
    print(f"最後に、今の Mac の ~/.aws/ から、{'・'.join(PROFILES)} の行を、人間が消す。")
    return EXIT_OK


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.ops.aws_removal",
        description="研究用の AWS の資源を消す命令を、文として出す（AWS を呼ばない）",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    counting = sub.add_parser("count-commands", help="数える命令を出す")
    counting.set_defaults(run=_count_commands)
    deleting = sub.add_parser("commands", help="数えた出力を読み、消す命令を順番に出す")
    deleting.add_argument(
        "--human-checked",
        action="store_true",
        help="消す物の一覧と始める条件を、人間が全部確かめた印",
    )
    deleting.set_defaults(run=_commands)
    judging = sub.add_parser("remaining", help="数えた出力を読み、残りが全部 0 かを判定する")
    judging.set_defaults(run=_remaining)
    for command in (counting, deleting):
        command.add_argument("--profile", required=True, help="人間が使う、管理者のプロファイル")
    for command in (deleting, judging):
        command.add_argument(
            "--seen",
            action="append",
            default=[],
            metavar="種類:名前",
            help="人間が確かめて、消さずに残すと決めた、一覧に無い物（繰り返してよい）",
        )
    for command in (counting, deleting, judging):
        command.add_argument(
            "--folder", type=Path, required=True, help="数えた出力のフォルダ（リポジトリの外）"
        )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        code: int = args.run(args)
    except InputError as error:
        print(f"エラー: {error}", file=sys.stderr)
        return EXIT_INPUT
    return code
