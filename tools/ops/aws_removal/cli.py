"""研究用の AWS の資源を消す命令を出すツールの入口（D71 §3.11.4、手順書の順 8b）。

使う順（数える命令と消す命令は、管理者の AWS CloudShell で実行する。Mac に管理者の鍵を置かない）::

    uv run python -m tools.ops.aws_removal count-commands --folder <前のフォルダ>
    uv run python -m tools.ops.aws_removal commands --folder <前のフォルダ>
    uv run python -m tools.ops.aws_removal count-commands --folder <後のフォルダ>
    uv run python -m tools.ops.aws_removal remaining --folder <後のフォルダ> --before <前のフォルダ>

- ``count-commands``: 口座にある物を数える命令と、出力を ``--folder`` へ持ち帰る手順を出す。
- ``commands``: 持ち帰った出力を読み、消す物の一覧と、始める条件を出す。人間が条件を確かめて
  ``--human-checked`` を付けたときだけ、残っている物を消す命令を、順番に出す。確かめられない物・
  一覧に無い物（人間が残すと決めて ``--seen`` で伝えた物を除く）があれば、命令を出さずに、
  その名前を出して止まる。
- ``remaining``: 消した後に持ち帰った出力を読み、消す物が全部 0 かを判定する。

終了コード: 0 = 出せた・全部 0、1 = 出していない・0 でない・確かめられない、2 = 引数の誤り。

**AWS を呼ばない。** 命令を実行するのは人間だけ。封印の取得用の物（名前に `odyssey-mt5-probe` が
入る物）を消す命令は出さない。
"""

from __future__ import annotations

import argparse
import re
import shlex
import sys
from collections.abc import Collection, Sequence
from datetime import datetime
from pathlib import Path
from typing import Final
from zoneinfo import ZoneInfo

from tools.ops.aws_removal.counting import Counted, count_commands, load
from tools.ops.aws_removal.deleting import delete_steps, failed_resources_command, orphans
from tools.ops.aws_removal.resources import (
    INSIDE,
    KINDS,
    LISTED,
    PROBE,
    PROFILES,
    PROJECT_TAG,
    S3_ENDPOINT,
    STACK,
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


def _show(counted: Counted, folder: Path, seen: Collection[str]) -> None:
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
    _names([one for one in counted.found if one.for_probe and one.kind not in INSIDE])
    kept = [one for one in counted.unlisted if one.kind not in INSIDE and one.label in seen]
    if kept:
        print("\n■ 人間が残すと決めた物（--seen）")
        _names(kept)


def _load(args: argparse.Namespace) -> tuple[Path, Counted]:
    folder = _existing(args.folder)
    counted = load(folder, None if args.before is None else _existing(args.before))
    _show(counted, folder, args.seen)
    return folder, counted


def _endpoint_hint(counted: Counted) -> None:
    """スタックが無く、どの VPC エンドポイントがスタックの物だったかが分からないときの見方。"""
    left = counted.of("endpoint", S3_ENDPOINT)
    if left and not counted.endpoint_known:
        print(
            "残っている VPC エンドポイントが研究用かは、確かめていない。スタックを消す前に数えた"
            "フォルダがあれば --before で渡す。無ければ、CloudFormation の画面で「削除済み」の"
            f" {STACK} の「リソース」を開き、{S3_ENDPOINT} の物理 ID と比べて、人間が決める。"
        )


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
    folder = _folder(args.folder)
    if folder.exists():
        raise InputError(f"もうあるフォルダには保存しない（前の出力と混ざるため）: {folder}")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", folder.name):
        raise InputError("フォルダの名前は、英数字と _ と - だけにする")
    archive = f"odyssey_aws_removal_{folder.name}.tar.gz"
    parent = shlex.quote(str(folder.parent))
    print("■ 1. 管理者の AWS CloudShell で、全部実行する（読むだけで、何も変えない）")
    print("スタックと利用者が無くなった後は、それを名前で読む命令が失敗してよい。\n")
    print(count_commands(folder.name))
    print("\n■ 2. CloudShell の「アクション」→「ファイルのダウンロード」に、次のパスを入れる\n")
    print(f"/home/cloudshell-user/{archive}")
    print("\n■ 3. この Mac のターミナルで、展開する\n")
    print(f"mkdir -p {parent} && tar -xzf ~/Downloads/{archive} -C {parent}")
    return EXIT_OK


def _commands(args: argparse.Namespace) -> int:
    folder, counted = _load(args)
    problems = _problems(counted, args.seen)
    running = counted.of("instance", PROJECT_TAG)
    if running:
        problems.append(f"AWS の計算機が 0 台でない（{len(running)} 台）")
    problems += [
        f"スタックが無いのに、型板の物が残っている（人間が見て決める）: {label}"
        for label in orphans(counted)
    ]
    if counted.stack_failed:
        problems.append("スタックの前の削除が失敗したまま残っている（状態 DELETE_FAILED）")
    if problems:
        code = _stop("消す命令は出していない", problems)
        _endpoint_hint(counted)
        if counted.stack_failed:
            print("失敗した物の名前と理由を見る（読むだけ。管理者の AWS CloudShell で実行する）。")
            print("その後は、人間が AWS の画面で見て決める。\n")
            print(failed_resources_command())
        return code
    if not any(one.listed for one in counted.found):
        print(f"\n消す物は残っていない。判定: {_TOOL} remaining --folder {folder}")
        return EXIT_OK
    print("\n■ 始める条件")
    print("- 【ツールが見た】数えた時刻に、AWS の計算機が 0 台")
    print("- 【ツールが見た】残すはずの、封印の取得用の利用者が、同じ出力に見えること")
    if counted.of("stack", STACK):
        print("- 【ツールが見た】実行した人が、型板の AdminPrincipalArn の管理者と同じこと")
    else:
        print("- 【ツールは見ていない】スタックが無いので、実行した人を、管理者と比べていない")
    for condition in _HUMAN_CONDITIONS:
        print(f"- 【人間が見る。ツールは確かめていない】{condition}")
    if not args.human_checked:
        print("\n消す命令は出していない。上の一覧と条件を全部確かめたら、--human-checked を付けて")
        print("もう一度実行する。1 つでも満たさなければ、消さない。")
        return EXIT_STOPPED
    print(
        "\n次の命令を、管理者の AWS CloudShell で、上から 1 段ずつ実行する。"
        "**消した物は戻せない。**"
    )
    print(
        "失敗した段があれば、次の段へ進まずに、新しいフォルダに数え直して、この命令からやり直す。"
    )
    for number, step in enumerate(delete_steps(counted), start=1):
        print(f"\n■ {number}. {step.title}")
        if step.note:
            print(step.note)
        print(f"\n{step.text}")
    print("\n■ 終わったら、残りを数える（別の新しいフォルダに保存する）\n")
    print(f"{_TOOL} count-commands --folder <新しいフォルダ>")
    return EXIT_OK


def _remaining(args: argparse.Namespace) -> int:
    folder, counted = _load(args)
    problems = [f"残っている: {one.label}" for one in counted.found if one.listed]
    problems += _problems(counted, args.seen)
    if problems:
        code = _stop("残りが 0 と確かめられない。Mac Studio で再開しない", problems)
        _endpoint_hint(counted)
        return code
    print("\n合格: 消す物の残りは、全部 0。")
    print(f"最後に、今の Mac の ~/.aws/ から、{'・'.join(PROFILES)} の行を、人間が消す。")
    print("結果の 1 行を D71 の追補に記録した後に、数えた出力を人間が消す（手順書の順 8b の 6）。")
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
    for command in (deleting, judging):
        command.add_argument(
            "--before",
            type=Path,
            help="スタックを消す前に数えた出力のフォルダ（VPC エンドポイントの見分けに使う）",
        )
        command.add_argument(
            "--seen",
            action="append",
            default=[],
            metavar="種類:名前",
            help="人間が確かめて、消さずに残すと決めた、一覧に無い物（繰り返してよい）",
        )
    for command in (counting, deleting, judging):
        command.add_argument(
            "--folder",
            type=Path,
            required=True,
            help="この Mac の、数えた出力のフォルダ（リポジトリの外）",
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
