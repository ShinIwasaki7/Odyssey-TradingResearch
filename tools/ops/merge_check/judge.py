"""条件 1〜7 の合否（方針 §7.1）と、確かめの結果の表（方針 §4.6.3）のどの行に当たるか。

読めない物は `Unreadable` のまま呼び手に渡す（合格にも不合格にもしない）。推測で補わない。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Final

from tools.ops.merge_check.github import GitHub, Pull, Unreadable, same_input
from tools.ops.merge_check.records import (
    Cancellation,
    ConformanceReview,
    Entry,
    FormatError,
    IndependentReview,
    Kind,
    Reservation,
    parse_provisional,
    read_entries,
    show_time,
)
from tools.ops.research_runner.adapters import REQUIRED_CHECKS, required_checks_from_rollup
from tools.ops.research_runner.main_ci import MainCi, read_runs
from tools.ops.research_runner.ports import RequiredCheck

__all__ = [
    "Condition",
    "LIFETIME",
    "MainRule",
    "Problem",
    "Report",
    "Row",
    "Scene",
    "check_reservable",
    "judge",
    "outside",
]

#: 予約の期限（D54 の仮置き 5・14）。
LIFETIME: Final = timedelta(hours=24)
#: 手元の時計と GitHub の時計のずれとして許す長さ。
_CLOCK_SLACK: Final = timedelta(minutes=5)
#: この道具を当てない PR の枝（D54 第1節・第3.3節）。
_OUTSIDE: Final = {
    "runner/": "研究の実行器が作る定型 PR",
    "candidate-fix/": "候補の固定の記録の PR",
}
#: 予約の対象にしない PR が変えるパス（D54-8）。
_NOT_RESERVABLE: Final = {
    "docs/decisions/": "決定記録",
    "configs/policies/": "研究ポリシー",
}
_MAIN_BRANCH: Final = "main"
_FULL_LABEL: Final = "ci-full"
_JOB_URL: Final = re.compile(r"/actions/runs/[0-9]+/job/([0-9]+)$")
_RANGE_LINE: Final = re.compile(r"^\S+ テストの範囲: (全部の実行|絞った実行)（", re.MULTILINE)


class Scene(Enum):
    """道具を当てる場面（方針 §7.1）。"""

    RESERVATION = "reservation"
    ORDINARY = "ordinary"


class MainRule(Enum):
    """条件 7 の当て方（方針 §7・§7.1）。どちらの例外も、司令塔の申告で選ぶ。"""

    NORMAL = "normal"
    #: 落ちた main を直す PR。
    FIXES_MAIN = "fixes-main"
    #: ふつうの merge で、人間が main の落ちを知って「merge してよい」と答えた。
    ACKNOWLEDGED = "acknowledged"


class Row(Enum):
    """確かめの結果。並びは、2 つ以上に当たるときに先に取る順。

    `CI_FAILED` から `OTHER` までは方針 §4.6.3 の表の行。その前の 3 つは、表を当てる状態（予約の印が
    ある状態12）に居ないと分かったとき（当てない PR、契機H2、契機L）で、表の行より先に取る。
    """

    NOT_COVERED = "この道具を当てない PR"
    PROVISIONAL_ADDED = "予約の後に仮置きが増えた"
    LAPSED = "予約が有効でない"
    CI_FAILED = "CI が落ちた"
    CONFLICT = "main とぶつかった"
    CI_PENDING = "必須の検査がまだ終わっていないか、GitHub がまだ答えを出していない"
    MAIN_FAILED = "main の全部のテストが落ちている"
    RECORD = "記録の書式の誤りか書き漏れ"
    OTHER = "不合格（方針 §4.6.3 の表の「上のどれでもない」）"
    READY = "すべてそろった"
    UNREADABLE = "読めない"


@dataclass(frozen=True, slots=True)
class Problem:
    """条件がそろわない理由 1 つと、それが当たる行。"""

    row: Row
    text: str


@dataclass(frozen=True, slots=True)
class Condition:
    """条件 1 つの結果。`applied` が偽なら、この場面では当てない。"""

    number: int
    title: str
    problems: tuple[Problem, ...] = ()
    notes: tuple[str, ...] = ()
    applied: bool = True


@dataclass(frozen=True, slots=True)
class Report:
    scene: Scene
    head: str
    conditions: tuple[Condition, ...]

    @property
    def row(self) -> Row:
        """当たる行（1 つに決まる）。"""
        found = {problem.row for item in self.conditions for problem in item.problems}
        return next((row for row in Row if row in found), Row.READY)


# --- 記録の読み ------------------------------------------------------------------------


def _latest(entries: Sequence[Entry], *kinds: Kind) -> Entry | None:
    """その種類の、いちばん新しい記録。種類を読めない壊れた記録は、どの種類でもありうる物として数える
    （後に正しい記録を書けば、それが新しい記録になる）。"""
    found = [entry for entry in entries if entry.kind is None or entry.kind in kinds]
    return found[-1] if found else None


def _reservation(entries: Sequence[Entry], now: datetime) -> Reservation | Problem:
    """有効な予約。無ければ、その理由。"""
    entry = _latest(entries, Kind.RESERVATION, Kind.CANCELLATION)
    if entry is None:
        return Problem(
            Row.RECORD,
            "予約の記録が PR に無い（予約を受けていて書き漏れたなら書く。受けていないなら、"
            "予約の場面では当てられない）",
        )
    if entry.record is None:
        return Problem(Row.RECORD, f"予約の記録を読めない。{entry.problem}")
    if isinstance(entry.record, Cancellation):
        return Problem(Row.LAPSED, f"予約は無効になっている（理由: {entry.record.reason.text}）")
    if not isinstance(entry.record, Reservation):  # pragma: no cover - 種類で選んでいる
        raise TypeError(entry.record)
    booked = entry.record
    if booked.received_at > entry.created_at + _CLOCK_SLACK:
        return Problem(Row.RECORD, "予約を受けた時刻が、記録を書いた時刻より後になっている")
    cancelled = [item.record for item in entries if isinstance(item.record, Cancellation)]
    if any(item.at >= booked.received_at for item in cancelled):
        return Problem(Row.LAPSED, "予約を受けた後に、取り消し（無効）の記録がある")
    if now < entry.created_at - _CLOCK_SLACK:
        raise Unreadable("手元の時計が GitHub の時計より遅れていて、予約の期限を確かめられない")
    if now - booked.received_at >= LIFETIME:
        return Problem(Row.LAPSED, "予約を受けてから 24 時間たった")
    return booked


def _review_problem(
    entries: Sequence[Entry], kind: Kind, head: str, labels: Collection[str] | None
) -> Problem | None:
    """そのレビューが、最終の形に対して直しなしで終わっていなければ、その理由（条件 4・5）。

    見るのは、渡した記録の中でいちばん新しい 1 件。設計適合レビューは、見た仮置きの番号も `labels`
    （今の一覧。読めなければ `None`）と同じでなければならない。
    """
    last = _latest(entries, kind)
    if last is None:
        why = "分類の記録が PR に無い"
    elif last.record is None:
        why = f"分類の記録を読めない。{last.problem}"
    elif isinstance(last.record, IndependentReview | ConformanceReview):
        record = last.record
        if record.head != head:
            why = "いちばん新しい分類の記録が、最終の形とは別のコミットを見ている"
        elif isinstance(record, IndependentReview):
            serious = record.p0 + record.p1
            return Problem(Row.OTHER, f"重大な指摘が {serious} 件ある") if serious else None
        elif labels is None or set(record.provisional) != set(labels):
            why = "いちばん新しい分類の記録が、今の仮置きの一覧とは別の一覧を見ている"
        else:
            text = f"直しを生む指摘が {record.fixes} 件ある"
            return Problem(Row.OTHER, text) if record.fixes else None
    else:  # pragma: no cover - 種類で選んでいる
        raise TypeError(last.record)
    hint = "レビューが済んでいて書き漏れたなら書く。済んでいないなら、先にレビューを通す"
    return Problem(Row.RECORD, f"{why}（{hint}）")


# --- 条件 ------------------------------------------------------------------------------

_TITLES: Final = {
    0: "この道具を当ててよい PR（開いている・main 向け・下書きでない）",
    1: "予約があり、取り消されておらず、受けてから 24 時間以内",
    2: "予約の対象にしない PR に当たらない",
    3: "人間が決めていない仮置きが 0 件",
    4: "独立レビューが、最終の形に対して重大な指摘 0 件で終わっている",
    5: "設計適合レビューが、最終の形で新しい直しを生んでいない",
    6: "必須の検査 2 つが最終の形で合格し、main とぶつかっていない",
    7: "main の全部のテストが落ちていない",
}


def _condition(
    number: int, problems: Sequence[Problem], notes: Sequence[str] = (), *, title: str = ""
) -> Condition:
    return Condition(number, title or _TITLES[number], tuple(problems), tuple(notes))


def _not_applied(number: int) -> Condition:
    return Condition(number, _TITLES[number], applied=False)


def outside(branch: str) -> str | None:
    """この道具を当てない PR なら、その種類（実行器の定型 PR・候補の固定の記録の PR）。"""
    return next((what for prefix, what in _OUTSIDE.items() if branch.startswith(prefix)), None)


def _usable(pull: Pull) -> Condition:
    problems: list[Problem] = []
    if pull.state != "OPEN":
        problems.append(Problem(Row.NOT_COVERED, f"PR が開いていない（{pull.state}）"))
    if pull.base != _MAIN_BRANCH:
        problems.append(Problem(Row.NOT_COVERED, f"main 向けの PR でない（{pull.base} 向け）"))
    if pull.draft:
        problems.append(Problem(Row.OTHER, "PR が下書きのまま"))
    return _condition(0, problems)


def _not_reservable(paths: Sequence[str]) -> list[str]:
    return sorted(
        {
            what
            for path in paths
            for prefix, what in _NOT_RESERVABLE.items()
            if path.startswith(prefix)
        }
    )


def check_reservable(
    paths: Sequence[str], entries: Sequence[Entry], booked: Reservation, head: str
) -> str | None:
    """条件 2。予約の対象にしない PR なら、その理由。レビューがすべて終わった後に、最終の形に対して
    受けた答えには当てない（D54 の仮置き 27）。終わっていたかは、答えを受けた時刻までの記録だけで、
    条件 4・5 と同じに読む。"""
    kinds = _not_reservable(paths)
    if not kinds:
        return None
    before = [entry for entry in entries if entry.created_at <= booked.received_at]
    if booked.head == head and not any(
        _review_problem(before, kind, head, booked.provisional)
        for kind in (Kind.INDEPENDENT, Kind.CONFORMANCE)
    ):
        return None
    return (
        f"{'と'.join(kinds)}を変える PR は、予約の対象にしない（最終の形に対する 2 つのレビューの"
        "記録より後に受けた答えだけを使える）"
    )


def _provisional(
    pull: Pull, scene: Scene, booked: Reservation | None
) -> tuple[Condition, tuple[str, ...] | None]:
    """条件 3 と、今の仮置きの番号（読めなければ `None`）。"""
    try:
        items = parse_provisional(pull.body)
    except FormatError as exc:
        return _condition(3, [Problem(Row.RECORD, str(exc))]), None
    problems: list[Problem] = []
    if items.open:
        problems.append(
            Problem(
                Row.OTHER,
                f"未回答の仮置きが {len(items.open)} 件ある（{', '.join(items.open)}）",
            )
        )
    if scene is Scene.RESERVATION and booked is not None:
        added = [label for label in items.all if label not in booked.provisional]
        gone = [label for label in booked.provisional if label not in items.all]
        if added:
            problems.append(
                Problem(Row.PROVISIONAL_ADDED, f"予約の後に仮置きが増えた（{', '.join(added)}）")
            )
        if gone:
            problems.append(
                Problem(Row.RECORD, f"予約の時の仮置きが、一覧から消えている（{', '.join(gone)}）")
            )
    return _condition(3, problems, [f"仮置きは全部で {len(items.all)} 件"]), items.all


_CHECK_WORDS: Final = {
    RequiredCheck.PENDING: (Row.CI_PENDING, "まだ終わっていない"),
    RequiredCheck.MISSING: (Row.CI_PENDING, "まだ始まっていない（検査の一覧に名前が無い）"),
    RequiredCheck.FAILED: (Row.CI_FAILED, "合格していない"),
    RequiredCheck.STALE_FAILURE: (
        Row.CI_FAILED,
        "いちばん新しい実行は合格だが、同じコミットに落ちた実行が残っている",
    ),
}


def _checks(pull: Pull) -> Condition:
    problems = [
        Problem(row, f"「{name}」が{words}")
        for name, verdict in required_checks_from_rollup(pull.checks)
        if verdict is not RequiredCheck.READY
        for row, words in [_CHECK_WORDS[verdict]]
    ]
    if pull.mergeable == "CONFLICTING":
        problems.append(Problem(Row.CONFLICT, "main とぶつかっている"))
    elif pull.mergeable == "UNKNOWN":
        problems.append(Problem(Row.CI_PENDING, "main とぶつかるかを GitHub が調べている途中"))
    return _condition(6, problems)


def _ran_everything(github: GitHub, pull: Pull) -> bool:
    """最終の形の CI が「全部の実行」だったか（ログの `テストの範囲:` の行。D52 第4.10.4節）。

    読むのは、必須の検査「本体の CI」のいちばん新しい実行（合格を確かめた後に呼ぶ）。
    """
    runs = [item for item in pull.checks if item.get("name") == REQUIRED_CHECKS[0]]
    newest = max(
        enumerate(runs),
        key=lambda pair: (
            str(pair[1].get("startedAt") or pair[1].get("completedAt") or ""),
            pair[0],
        ),
    )[1]
    job = _JOB_URL.search(str(newest.get("detailsUrl") or ""))
    if job is None:
        raise Unreadable("本体の CI のログの場所（ジョブの番号）を読めない")
    found = _RANGE_LINE.findall(github.job_log(int(job[1])))
    if not found:
        raise Unreadable("本体の CI のログに「テストの範囲:」の行が無い")
    return set(found) == {"全部の実行"}


_PASS_FIRST: Final = Problem(
    Row.CI_PENDING, "全部の実行だったかは、必須の検査が合格してから確かめる"
)


def _passed(checks: Condition) -> bool:
    """必須の検査が合格しているか（main とぶつかっているかは、ここでは見ない）。"""
    return all(problem.row is Row.CONFLICT for problem in checks.problems)


def _main_state(
    github: GitHub, pull: Pull, *, acknowledged: bool, checks: Condition, now: datetime
) -> Condition:
    """条件 7。`acknowledged` は、人間が main の落ちを知って答えたという司令塔の申告。"""
    head = github.main_head()
    reading = read_runs(github.main_runs(), now=now, main=head)
    run = reading.run
    if run is None:
        raise Unreadable("main の全部のテストの、終わった結果を 1 つも読めない")
    state = f"main の全部のテスト: {reading.kind.value}（実行の番号 {run.number}、{run.url}）"
    if reading.kind is not MainCi.FAIL:
        waiting = "いまの main の先頭は結果待ち（最後に終わった結果は落ちでない）"
        return _condition(7, [], [state, waiting] if run.head != head else [state])
    if not acknowledged:
        return _condition(7, [Problem(Row.MAIN_FAILED, "main が直るのを待つ")], [state])
    if not _passed(checks):
        return _condition(7, [_PASS_FIRST], [state])
    if not _ran_everything(github, pull):
        text = "テストを絞った実行の PR なので、main が落ちている間は merge できない"
        return _condition(7, [Problem(Row.MAIN_FAILED, text)], [state])
    return _condition(7, [], [state, "人間が main の落ちを知って答えたことは、司令塔の申告による"])


def _fixes_main(github: GitHub, pull: Pull, checks: Condition) -> Condition:
    """落ちた main を直す PR で、条件 7 の代わりに確かめる物（main の結果は読まない）。"""
    problems: list[Problem] = []
    if _FULL_LABEL not in pull.labels:
        problems.append(Problem(Row.RECORD, f"ラベル {_FULL_LABEL} が付いていない（付ける）"))
    if not _passed(checks):
        problems.append(_PASS_FIRST)
    elif not _ran_everything(github, pull):
        text = f"テストを絞った実行だった（ラベル {_FULL_LABEL} を付け、全部のジョブを走らせ直す）"
        problems.append(Problem(Row.RECORD, text))
    return _condition(
        7,
        problems,
        ["落ちた main を直す PR であることは、司令塔の申告による"],
        title="落ちた main を直す PR が、全部のテストの合格を確かめている（条件 7 の代わり）",
    )


# --- 全体 ------------------------------------------------------------------------------


def judge(
    github: GitHub,
    number: int,
    *,
    scene: Scene,
    rule: MainRule,
    clock: Callable[[], datetime],
) -> Report:
    """条件 1〜7 を当てる。読めなければ `Unreadable`。"""
    first = github.pull(number)
    kind = outside(first.branch)
    if kind is not None:
        text = f"{kind}（枝 {first.branch}）には、この道具を当てない。今の別の決まりで進める"
        return Report(scene, first.head, (_condition(0, [Problem(Row.NOT_COVERED, text)]),))
    author = github.login()
    entries = read_entries(github.comments(number), author)
    reserved = scene is Scene.RESERVATION
    paths = github.paths(number) if reserved else ()
    pull = github.pull(number)
    if not same_input(first, pull):
        raise Unreadable("読んでいる間に PR が変わった")
    now = clock()

    one, two, booked = _not_applied(1), _not_applied(2), None
    if reserved:
        found = _reservation(entries, now)
        if isinstance(found, Problem):
            one = _condition(1, [found])
            kinds = "と".join(_not_reservable(paths))
            text = f"{kinds}を変える PR。有効な予約が無いので、使える答えかを確かめられない"
            two = _condition(2, [Problem(Row.OTHER, text)] if kinds else [])
        else:
            booked = found
            one = _condition(1, [], [f"期限: {show_time(booked.received_at + LIFETIME)}"])
            reason = check_reservable(paths, entries, booked, pull.head)
            two = _condition(2, [] if reason is None else [Problem(Row.LAPSED, reason)])
    three, labels = _provisional(pull, scene, booked)
    independent = _review_problem(entries, Kind.INDEPENDENT, pull.head, labels)
    conformance = _review_problem(entries, Kind.CONFORMANCE, pull.head, labels)
    checks = _checks(pull)
    if rule is MainRule.FIXES_MAIN:
        seven = _fixes_main(github, pull, checks)
    else:
        acknowledged = rule is MainRule.ACKNOWLEDGED
        seven = _main_state(github, pull, acknowledged=acknowledged, checks=checks, now=now)
    return Report(
        scene,
        pull.head,
        (
            _usable(pull),
            one,
            two,
            three,
            _condition(4, [] if independent is None else [independent]),
            _condition(5, [] if conformance is None else [conformance]),
            checks,
            seven,
        ),
    )
