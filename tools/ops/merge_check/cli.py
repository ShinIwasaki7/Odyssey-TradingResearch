"""命令と出力（D54 第3.6節）。

- `check`: 条件 1〜7 を当て、条件ごとの合否・確かめたコミット・当たる行・次の動きを出す。読むだけ。
- `reserve`・`cancel`・`review`・`conformance`: PR に記録のコメントを 1 つ書く（`--dry-run` なら
  書かずに文だけ出す）。
- `provisional-line`: PR の本文に貼る、仮置きの行を出す（PR は変えない）。

終了コード（`check`）: 0 すべてそろった ／ 1 読めない・`gh` の失敗 ／ 2 使い方の誤り ／ 3 待つ ／
4 直してから当て直す ／ 5 不合格（merge を問い直す） ／ 6 このツールを当てない PR。
書く命令は、書けたら 0、書かずに止めたら 5（`gh` の失敗は 1、当てない PR は 6）。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from tools.ops.merge_check.github import GhClient, GitHub, Pull, Unreadable
from tools.ops.merge_check.judge import (
    LIFETIME,
    Condition,
    MainRule,
    Meanwhile,
    Report,
    Row,
    Scene,
    check_reservable,
    judge,
    list_changes,
    needs_newer_reply,
    outside,
)
from tools.ops.merge_check.records import (
    Cancellation,
    CancelReason,
    ConformanceReview,
    FormatError,
    IndependentReview,
    Lane,
    ProvisionalList,
    Record,
    Reservation,
    parse_provisional,
    read_entries,
    render,
    render_provisional,
    split_labels,
)

_ROOT: Final = Path(__file__).resolve().parents[3]

EXIT_READY: Final = 0
EXIT_UNREADABLE: Final = 1
EXIT_WAIT: Final = 3
EXIT_FIX: Final = 4
EXIT_FAIL: Final = 5
EXIT_NOT_COVERED: Final = 6

_FIX_CI: Final = "直して push する（変更と関わりの無い偶然の失敗と確かめられたら、実行し直す）"
_ASK_AGAIN: Final = "予約を外し（命令 cancel で記録する）、落ちた条件を添えて merge を問う"
_REVIEW_AGAIN: Final = (
    "消えた未決定の仮置きを一覧に戻し、設計適合レビューをやり直してから、merge を問う"
    "（個別に問う項目は、merge の問いと同じ 1 通に入れる）"
)
_ASK: Final = "merge しない。落ちた条件を添えて人間に問う"
#: 行ごとの終了コードと、次の動き（予約の場面・ふつうの merge の場面）。
_NEXT: Final[dict[Row, tuple[int, str, str]]] = {
    Row.READY: (
        EXIT_READY,
        "条件 8・9 を司令塔が確かめ、そろっていれば、確かめたコミットを指定して merge する",
        "条件 8・9 を司令塔が確かめ、そろっていれば、確かめたコミットを指定して merge する",
    ),
    Row.CI_FAILED: (
        EXIT_FIX,
        f"予約は残す。{_FIX_CI}",
        _FIX_CI,
    ),
    Row.CONFLICT: (
        EXIT_FIX,
        "予約は残す。ぶつかりを直して push する",
        "ぶつかりを直して push する",
    ),
    Row.CI_PENDING: (
        EXIT_WAIT,
        "予約は残す。待って、終わったら当て直す",
        "待って、終わったら当て直す",
    ),
    Row.MAIN_FAILED: (
        EXIT_WAIT,
        "予約は残す。待って、main が直ったら当て直す",
        "main が直るのを待つ",
    ),
    Row.RECORD: (
        EXIT_FIX,
        "予約は残す。記録を事実のとおりに直して、当て直す",
        "記録を事実のとおりに直して、当て直す",
    ),
    Row.LIST_CHANGED: (
        EXIT_FAIL,
        f"予約を外し（命令 cancel で記録する）、{_REVIEW_AGAIN}",
        f"merge しない。{_REVIEW_AGAIN}",
    ),
    Row.LAPSED: (EXIT_FAIL, _ASK_AGAIN, _ASK),
    Row.OTHER: (EXIT_FAIL, _ASK_AGAIN, _ASK),
    Row.NOT_COVERED: (EXIT_NOT_COVERED, "このツールでは確かめない", "このツールでは確かめない"),
    Row.UNREADABLE: (
        EXIT_UNREADABLE,
        "合格ではない。当て直す。当て直しても読めなければ、予約を外して merge を問う",
        "合格ではない。当て直す。当て直しても読めなければ、理由を添えて人間に問う",
    ),
}
#: 予約の行に当たったとき、同時に起きていることに合わせた次の動き（D54 の仮置き 56）。
_FIX_FIRST: Final = (
    "先に直して push し、設計適合レビューをやり直してから merge を問う"
    "（変更と関わりの無い偶然の CI の失敗だと確かめられたら、push せずに実行し直し、"
    "合格を見てから問う）"
)
_MAIN_BLOCKS: Final = "main が直るまで merge を問わない（main が落ちていて、テストを絞った PR）"
_FULL_RUN_FIRST: Final = "落ちた main を直す PR なので、全部の実行の合格を見てから merge を問う"
_MAIN_UNKNOWN: Final = (
    "main の全部のテストが落ちている。この PR がテストを絞ったかを CI のログから読めないので、"
    "絞った PR なら、main が直るまで問わない"
)
_SCENES: Final = {Scene.RESERVATION: "予約した PR", Scene.ORDINARY: "ふつうの merge"}


class _Refused(Exception):
    """記録を書かずに止める。"""

    def __init__(self, text: str, code: int = EXIT_FAIL) -> None:
        super().__init__(text)
        self.code = code


# --- 出力 ------------------------------------------------------------------------------


def _next(scene: Scene, row: Row, meanwhile: Meanwhile) -> tuple[int, str]:
    code, reserved, ordinary = _NEXT[row]
    action = reserved if scene is Scene.RESERVATION else ordinary
    if meanwhile is Meanwhile.NOTHING:
        return code, action
    if meanwhile is Meanwhile.MAIN_UNKNOWN:
        return code, f"{action}。{_MAIN_UNKNOWN}"
    # merge を問う前に行うことがある。予約と一覧の始末だけを先に書き、その後に続ける。
    changed = row is Row.LIST_CHANGED
    if scene is Scene.RESERVATION:
        first = "予約を外す（命令 cancel で記録する）。"
    else:
        first = "merge しない。"
    if changed:
        first += "消えた未決定の仮置きを一覧に戻す。"
    if meanwhile is Meanwhile.FIX_FIRST:
        return code, first + _FIX_FIRST
    if changed:
        first += "設計適合レビューをやり直す。"
    blocks = meanwhile is Meanwhile.MAIN_BLOCKS
    return code, first + (_MAIN_BLOCKS if blocks else _FULL_RUN_FIRST)


def _word(item: Condition) -> str:
    if not item.applied:
        return "当てない"
    return "不合格" if item.problems else "合格"


def _payload(
    number: int, scene: Scene, row: Row, report: Report | None, why: str
) -> dict[str, Any]:
    meanwhile = Meanwhile.NOTHING if report is None else report.meanwhile
    code, action = _next(scene, row, meanwhile)
    return {
        "pr": number,
        "scene": scene.value,
        "head": None if report is None else report.head,
        "row": row.name,
        "result": row.value,
        "next": action,
        "exit_code": code,
        "error": why or None,
        "conditions": [
            {
                "number": item.number,
                "title": item.title,
                "result": _word(item),
                "problems": [
                    {"row": problem.row.name, "text": problem.text} for problem in item.problems
                ],
                "notes": list(item.notes),
            }
            for item in (() if report is None else report.conditions)
        ],
    }


def _text(data: dict[str, Any], scene: Scene) -> str:
    lines = [f"PR #{data['pr']}（場面: {_SCENES[scene]}）"]
    if data["head"] is not None:
        lines.append(f"確かめたコミット: {data['head']}")
    for item in data["conditions"]:
        lines.append(f"[{item['result']}] 条件 {item['number']}: {item['title']}")
        lines += [f"    - {problem['text']}" for problem in item["problems"]]
        lines += [f"    （{note}）" for note in item["notes"]]
    if data["error"]:
        lines.append(f"読めなかった物: {data['error']}")
    lines += [f"結果: {data['result']}", f"次の動き: {data['next']}"]
    return "\n".join(lines)


# --- 命令 ------------------------------------------------------------------------------


def _check(args: argparse.Namespace, github: GitHub, clock: Callable[[], datetime]) -> int:
    scene: Scene = Scene(args.scene)
    main_rule = MainRule(args.fixes_main, args.main_failure_acknowledged)
    report: Report | None = None
    row, why = Row.UNREADABLE, ""
    try:
        report = judge(github, args.pr, scene=scene, main=main_rule, clock=clock)
        row = report.row
    except Unreadable as exc:
        why = str(exc)
    data = _payload(args.pr, scene, row, report, why)
    print(json.dumps(data, ensure_ascii=False) if args.json else _text(data, scene))
    return int(data["exit_code"])


def _writable(github: GitHub, number: int) -> Pull:
    pull = github.pull(number)
    kind = outside(pull.branch)
    if kind is not None:
        raise _Refused(f"{kind}（ブランチ {pull.branch}）には記録を書かない", EXIT_NOT_COVERED)
    if pull.state != "OPEN":
        raise _Refused(f"PR が開いていない（{pull.state}）", EXIT_NOT_COVERED)
    return pull


def _full_commit(github: GitHub, number: int, given: str) -> str:
    """レビューが見たコミット（短い形でもよい）を、PR のコミットの全桁に直す。"""
    found = [commit for commit in github.commits(number) if commit.startswith(given.lower())]
    if len(found) != 1:
        raise _Refused(
            f"コミット {given} に当たる PR のコミットが {len(found)} 個ある（要るのは 1 個）"
        )
    return found[0]


def _reservation(
    args: argparse.Namespace, github: GitHub, clock: Callable[[], datetime]
) -> tuple[Reservation, list[str]]:
    """予約の記録と、書いた後に伝えること。コミットと番号は、引数で渡された物だけを使う。"""
    pull = _writable(github, args.pr)
    items = parse_provisional(pull.body)
    now = clock()
    if args.received_at > now:
        raise _Refused("予約を受けた時刻が、今より後になっている")
    if now - args.received_at >= LIFETIME:
        raise _Refused("予約を受けてから 24 時間たっている")
    entries = read_entries(github.comments(args.pr), github.login())
    refused = needs_newer_reply(entries, args.received_at)
    if refused is not None:
        raise _Refused(refused)
    head = _full_commit(github, args.pr, args.head)
    record = Reservation(args.received_at, head, split_labels(args.provisional))
    reason = check_reservable(github.paths(args.pr), entries, record, pull.head)
    if reason is not None:
        raise _Refused(reason)
    changes = list_changes(items.all, record)
    return record, [f"この予約は有効にならない。{text}" for text in changes]


def _record(
    args: argparse.Namespace, github: GitHub, clock: Callable[[], datetime]
) -> tuple[Record, list[str]]:
    if args.command == "reserve":
        return _reservation(args, github, clock)
    pull = _writable(github, args.pr)
    if args.command == "cancel":
        if args.at > clock():
            raise _Refused("無効になった時刻が、今より後になっている")
        reason = next(item for item in CancelReason if item.code == args.reason)
        return Cancellation(args.at, reason), []
    head = _full_commit(github, args.pr, args.head)
    if args.command == "review":
        review = IndependentReview(head, Lane(args.lane), args.round, args.p0, args.p1, args.p2)
        again = any(
            isinstance(entry.record, IndependentReview)
            and (entry.record.round, entry.record.head) == (review.round, review.head)
            for entry in read_entries(github.comments(args.pr), github.login())
        )
        text = "同じ番号・同じコミットの記録があるので、その巡の書き直しとして読む"
        return review, [f"{text}（新しい巡なら、次の番号で書く）"] if again else []
    labels = split_labels(args.provisional)
    if set(labels) != set(parse_provisional(pull.body).all):
        raise _Refused(
            "レビューが見た仮置きの番号と、今の PR の本文の番号が違う（見た後に一覧が変わった結果は"
            "使えない。今の一覧でやり直す）"
        )
    return ConformanceReview(head, args.p0, args.p1, args.p2, args.fixes, labels), []


def _write(args: argparse.Namespace, github: GitHub, clock: Callable[[], datetime]) -> int:
    try:
        record, notes = _record(args, github, clock)
        body = render(record)
        print(body)
        if args.dry_run:
            print("\n（--dry-run なので、PR には書いていない）")
        else:
            print(f"\n書いた所: {github.post_comment(args.pr, body)}")
        for note in notes:
            print(f"注意: {note}")
    except _Refused as exc:
        print(f"書かなかった: {exc}", file=sys.stderr)
        return exc.code
    except FormatError as exc:
        print(f"書かなかった: {exc}", file=sys.stderr)
        return EXIT_FAIL
    except Unreadable as exc:
        print(f"読めなかったか、書けなかった: {exc}", file=sys.stderr)
        return EXIT_UNREADABLE
    return EXIT_READY


def _line(args: argparse.Namespace) -> int:
    try:
        print(render_provisional(ProvisionalList(split_labels(args.all), split_labels(args.open))))
    except FormatError as exc:
        print(f"行を作れない: {exc}", file=sys.stderr)
        return EXIT_FAIL
    return EXIT_READY


# --- 引数 ------------------------------------------------------------------------------


def _moment(text: str) -> datetime:
    """時差つきの時刻（例: `2026-12-24T09:30:00+09:00`）。時差が無ければ受けない。"""
    try:
        value = datetime.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"時刻の形でない: {text}") from exc
    if value.tzinfo is None:
        raise argparse.ArgumentTypeError(f"時差が無い（例: +09:00 を付ける）: {text}")
    return value.astimezone(UTC).replace(microsecond=0)


def _hex(text: str) -> str:
    if len(text) < 7 or any(letter not in "0123456789abcdefABCDEF" for letter in text):
        raise argparse.ArgumentTypeError(f"コミットの形でない（7 字以上）: {text}")
    return text


def _count(text: str) -> int:
    if not (text.isascii() and text.isdigit()):
        raise argparse.ArgumentTypeError(f"0 以上の整数でない: {text}")
    return int(text)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.ops.merge_check",
        description="merge の前の確かめ（PR レビュー方針 §7.1 の条件 1〜7）。merge はしない。",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    check = commands.add_parser("check", help="条件 1〜7 を確かめる（読むだけ）")
    check.add_argument("--pr", type=int, required=True)
    check.add_argument(
        "--scene",
        choices=[scene.value for scene in Scene],
        required=True,
        help="reservation = 予約した PR、ordinary = 人間がその場で merge してよいと答えた PR",
    )
    main_rule = check.add_mutually_exclusive_group()
    main_rule.add_argument(
        "--fixes-main",
        action="store_true",
        help="落ちた main を直す PR（条件 7 の代わりに、ラベル ci-full と全部の実行を確かめる）",
    )
    main_rule.add_argument(
        "--main-failure-acknowledged",
        type=_count,
        metavar="RUN",
        help="人間が知って答えた、main の落ちた実行の番号。司令塔が確かめて渡す（ordinary だけ）",
    )
    check.add_argument("--json", action="store_true", help="機械の読む形で出す")

    def writer(name: str, text: str) -> argparse.ArgumentParser:
        command = commands.add_parser(name, help=text)
        command.add_argument("--pr", type=int, required=True)
        command.add_argument("--dry-run", action="store_true", help="PR に書かず、文だけ出す")
        return command

    def counts(command: argparse.ArgumentParser) -> None:
        command.add_argument("--head", type=_hex, required=True, help="レビューが見たコミット")
        for name in ("--p0", "--p1", "--p2"):
            command.add_argument(name, type=_count, required=True, help="対象内の指摘の件数")

    def seen(command: argparse.ArgumentParser, text: str) -> None:
        command.add_argument(
            "--provisional", required=True, help=f"{text}（例: 1,2,3。無ければ なし）"
        )

    reserve = writer("reserve", "予約の記録を書く（同じ返信で書き直すことはできない）")
    reserve.add_argument(
        "--received-at", type=_moment, required=True, help="予約の返信を受けた時刻"
    )
    reserve.add_argument("--head", type=_hex, required=True, help="予約を受けた時のコミット")
    seen(reserve, "予約を受けた時に人間に見せていた、仮置きの番号の全部")
    cancel = writer("cancel", "予約が無効になった記録を書く")
    cancel.add_argument("--at", type=_moment, required=True, help="無効になった時刻")
    cancel.add_argument("--reason", choices=[item.code for item in CancelReason], required=True)
    review = writer("review", "独立レビュー 1 巡の分類の記録を書く")
    review.add_argument("--lane", choices=[lane.value for lane in Lane], required=True)
    review.add_argument("--round", type=_count, required=True, help="PR の通しで第何巡か")
    counts(review)
    conformance = writer("conformance", "設計適合レビューの分類の記録を書く")
    counts(conformance)
    seen(conformance, "レビューが見た一覧の、仮置きの番号の全部")
    conformance.add_argument(
        "--fixes", type=_count, required=True, help="対象内の指摘のうち、直しを生む件数"
    )

    line = commands.add_parser("provisional-line", help="PR の本文に貼る、仮置きの行を出す")
    line.add_argument("--all", required=True, help="全部の番号（例: 1,2,3。無ければ なし）")
    line.add_argument("--open", required=True, help="未回答の番号（例: 2。無ければ なし）")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    github: GitHub | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "provisional-line":
        return _line(args)
    github = github or GhClient(_ROOT)
    if args.command == "check":
        if args.main_failure_acknowledged is not None and args.scene != Scene.ORDINARY.value:
            parser.error("--main-failure-acknowledged は ordinary の場面だけで使う")
        return _check(args, github, clock)
    return _write(args, github, clock)
