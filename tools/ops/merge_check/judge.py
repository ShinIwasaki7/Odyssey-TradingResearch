"""条件 1〜7 の合否（方針 §7.1）と、検査の結果の表（方針 §4.6.3）のどの行に当たるか。

読めない物は `Unreadable` のまま呼び手に渡す（合格にも不合格にもしない）。推測で補わない。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace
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
from tools.ops.research_runner.ports import MainRun, RequiredCheck

__all__ = [
    "Condition",
    "LIFETIME",
    "MainRule",
    "Meanwhile",
    "Problem",
    "Report",
    "Row",
    "Scene",
    "check_reservable",
    "judge",
    "list_changes",
    "needs_newer_reply",
    "outside",
]

#: 予約の期限（D54 の仮置き 5・14）。
LIFETIME: Final = timedelta(hours=24)
#: 手元の時計と GitHub の時計のずれとして許す長さ。
_CLOCK_SLACK: Final = timedelta(minutes=5)
#: このツールを当てない PR のブランチ（D54 第1節・第3.3節）。
_OUTSIDE: Final = {
    "runner/": "Voyager Research Engine が作る定型 PR",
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
    """ツールを当てる場面（方針 §7.1）。"""

    RESERVATION = "reservation"
    ORDINARY = "ordinary"


@dataclass(frozen=True, slots=True)
class MainRule:
    """条件 7 の当て方（方針 §7・§7.1）。どちらの例外も、司令塔の申告による。"""

    #: 落ちた main を直す PR。
    fixes_main: bool = False
    #: ふつうの merge で、人間が知って「merge してよい」と答えた、main の落ちた実行の番号。
    acknowledged_run: int | None = None


class Row(Enum):
    """検査の結果。並びは、2 つ以上に当たるときに先に取る順。

    `CI_FAILED` から `OTHER` までは方針 §4.6.3 の表の行。その前の 3 つは、表を当てる状態（予約の印が
    ある状態12）に居ないと分かったとき（当てない PR、仮置きの一覧が変わった契機H2、予約が無効に
    なった契機L）で、表の行より先に取る。
    """

    NOT_COVERED = "このツールを当てない PR"
    LIST_CHANGED = "仮置きの一覧が変わった"
    LAPSED = "予約が有効でない"
    CI_FAILED = "CI が落ちた"
    CONFLICT = "main とぶつかった"
    CI_PENDING = "必須の検査がまだ終わっていないか、GitHub がまだ答えを出していない"
    MAIN_FAILED = "main の全部のテストが落ちている"
    RECORD = "記録の書式の誤りか書き漏れ"
    OTHER = "不合格（方針 §4.6.3 の表の「上のどれでもない」）"
    READY = "すべてそろった"
    UNREADABLE = "読めない"


class Meanwhile(Enum):
    """予約を外す・一覧が変わったと分かったとき、merge を問う前に行うこと（D54 の仮置き 56）。"""

    NOTHING = "無し"
    FIX_FIRST = "CI の落ちか、main とのぶつかりを直す"
    MAIN_BLOCKS = "main が落ちていて、テストを絞った PR なので待つ"
    MAIN_UNKNOWN = "main が落ちていて、テストを絞ったかを読めない"
    FULL_RUN_FIRST = "落ちた main を直す PR なので、全部の実行の合格を待つ"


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
    meanwhile: Meanwhile = Meanwhile.NOTHING

    @property
    def row(self) -> Row:
        """当たる行（1 つに決まる）。"""
        found = _rows(self.conditions)
        return next((row for row in Row if row in found), Row.READY)


def _rows(conditions: Iterable[Condition]) -> set[Row]:
    return {problem.row for item in conditions for problem in item.problems}


# --- 記録の読み ------------------------------------------------------------------------


def _latest(entries: Sequence[Entry], *kinds: Kind) -> Entry | None:
    """その種類の、いちばん新しい記録。種類を読めない壊れた記録は、どの種類でもありうる物として数える
    （後に正しい記録を書けば、それが新しい記録になる）。"""
    found = [entry for entry in entries if entry.kind is None or entry.kind in kinds]
    return found[-1] if found else None


def needs_newer_reply(earlier: Iterable[Entry], received_at: datetime) -> str | None:
    """`received_at` に受けた返信では予約を書けない（使えない）なら、その理由。

    同じ返信で予約を書き直せると、予約の後に起きた変化を「予約の時からあった」ことにできてしまう。
    そこで、前の予約より新しく、無効・取り消しの記録よりも後に受けた返信だけを使う。例外は、ツールの
    書いた物でない（編集もされていない）予約の記録が前にあるときだけで、その書式の誤りは直せる。
    """
    for entry in earlier:
        record = entry.record
        if isinstance(record, Reservation):
            since, what = record.received_at, "前の予約の返信"
        elif isinstance(record, Cancellation):
            since, what = max(record.at, entry.created_at), "予約が無効になった記録"
        elif record is None and entry.kind is Kind.RESERVATION and entry.edited:
            since, what = entry.updated_at, "予約の記録の編集（元の中身が分からない）"
        elif record is None and entry.kind in (None, Kind.CANCELLATION):
            since, what = entry.updated_at, "読めない記録（予約の取り消しかもしれない）"
        else:
            continue
        if received_at <= since:
            return f"{what}（{show_time(since)}）より後に受けた、新しい返信が要る"
    return None


def _reservation(entries: Sequence[Entry], now: datetime) -> Reservation | Problem:
    """有効な予約。無ければ、その理由。"""
    last = _latest(entries, Kind.RESERVATION, Kind.CANCELLATION)
    if last is None:
        return Problem(
            Row.RECORD,
            "予約の記録が PR に無い（予約を受けていて書き漏れたなら、受けた時の値で書く。"
            "受けていないなら、予約の場面では当てられない）",
        )
    booked = last.record
    if isinstance(booked, Cancellation):
        return Problem(Row.LAPSED, f"予約は無効になっている（理由: {booked.reason.text}）")
    if not isinstance(booked, Reservation):
        # 書式の誤りだけの予約の記録は、同じ返信で書き直せるので、予約を残す。
        fixable = last.kind is Kind.RESERVATION and not last.edited
        return Problem(
            Row.RECORD if fixable else Row.LAPSED, f"予約の記録を読めない。{last.problem}"
        )
    earlier = [entry for entry in entries if entry is not last]
    refused = needs_newer_reply(earlier, booked.received_at)
    if refused is not None:
        return Problem(Row.LAPSED, refused)
    if booked.received_at > last.created_at + _CLOCK_SLACK:
        return Problem(Row.LAPSED, "予約を受けた時刻が、記録を書いた時刻より後になっている")
    if now < last.created_at - _CLOCK_SLACK:
        raise Unreadable("手元の時計が GitHub の時計より遅れていて、予約の期限を確かめられない")
    if now - booked.received_at >= LIFETIME:
        return Problem(Row.LAPSED, "予約を受けてから 24 時間たった")
    return booked


def _serious(record: IndependentReview) -> int:
    return record.p0 + record.p1


def _rounds(entries: Sequence[Entry]) -> list[IndependentReview]:
    """独立レビューの巡ごとの分類を、初めて書いた順に。番号とコミットの両方が同じ記録は、同じ巡の
    書き直しとして、新しい方の中身を元の順の所で読む。"""
    found: dict[tuple[int, str], IndependentReview] = {}
    for entry in entries:
        if isinstance(entry.record, IndependentReview):
            found[entry.record.round, entry.record.head] = entry.record
    return list(found.values())


def _closing_round(rounds: Sequence[IndependentReview]) -> IndependentReview | None:
    """独立レビューを終わらせた、重大な指摘 0 件の巡（いちばん後の物）。無ければ `None`。

    重大な指摘が出た巡のどれと比べても、後に書かれ、番号が大きく、別のコミットを見ていなければ
    ならない。前の巡の書き直しも、直す前の版への遅れた応答も、終わりの巡にならない（方針 §4.6 の
    規則5）。記録の順と番号が食い違うときは、終わっていない側に倒す。
    """
    for place in range(len(rounds) - 1, -1, -1):
        clean = rounds[place]
        if not _serious(clean) and all(
            other < place and record.round < clean.round and record.head != clean.head
            for other, record in enumerate(rounds)
            if _serious(record)
        ):
            return clean
    return None


def _independent_problem(rounds: Sequence[IndependentReview]) -> Problem | None:
    """独立レビューが、重大な指摘 0 件の巡で終わっていなければ、その理由（条件 4）。"""
    if _closing_round(rounds) is not None:
        return None
    if _serious(rounds[-1]):
        return Problem(Row.OTHER, f"重大な指摘が {_serious(rounds[-1])} 件ある")
    found = "・".join(str(record.round) for record in rounds if _serious(record))
    return Problem(
        Row.RECORD,
        f"重大な指摘が出た巡（第 {found} 巡）の後に、直した版を見た 0 件の巡が無い"
        "（巡の番号は PR の通し番号で書く。レビューが済んでいて書き漏れたなら書く。"
        "済んでいないなら、先に直した版のレビューを通す。本文や範囲だけを直してコミットが同じなら、"
        "そのことを添えて人間に問う）",
    )


def _review_problem(
    entries: Sequence[Entry],
    kind: Kind,
    head: str,
    labels: Collection[str] | None,
    *,
    other_list: Row = Row.LIST_CHANGED,
) -> Problem | None:
    """そのレビューが終わっていなければ、その理由（条件 4・5）。

    独立レビューは、重大な指摘 0 件の巡で終わっていれば、見たコミットが最終の形と違ってもよい
    （その後の直しでは依頼し直さない。方針 §4.6 の規則4）。設計適合レビューは、いちばん新しい
    記録が最終の形を見ていて、見た仮置きの番号も `labels`（今の一覧。読めなければ `None`）と同じで
    なければならない。番号が違うときの行が `other_list`。
    """
    row = Row.RECORD
    last = _latest(entries, kind)
    if last is None:
        why = "分類の記録が PR に無い"
    elif last.record is None:
        why = f"分類の記録を読めない。{last.problem}"
    elif isinstance(last.record, IndependentReview):
        return _independent_problem(_rounds(entries))
    elif isinstance(last.record, ConformanceReview):
        record = last.record
        if record.head != head:
            why = "いちばん新しい分類の記録が、最終の形とは別のコミットを見ている"
        elif labels is None:
            why = "今の仮置きの一覧を読めないので、見た一覧と比べられない"
        elif set(record.provisional) != set(labels):
            row = other_list
            why = "いちばん新しい分類の記録が、今の仮置きの一覧とは別の一覧を見ている"
        else:
            text = f"直しを生む指摘が {record.fixes} 件ある"
            return Problem(Row.OTHER, text) if record.fixes else None
    else:  # pragma: no cover - 種類で選んでいる
        raise TypeError(last.record)
    hint = "レビューが済んでいて書き漏れたなら書く。済んでいないなら、先にレビューを通す"
    return Problem(row, f"{why}（{hint}）")


def _pushed_since(entries: Sequence[Entry], head: str) -> list[str]:
    """独立レビューの後に push があれば、司令塔が確かめること（ツールは push の中身を読まない）。"""
    closing = _closing_round(_rounds(entries))
    if closing is None or closing.head == head:
        return []
    return [
        f"独立レビューが見たのは {closing.head}。次の 2 つを司令塔が確かめる: "
        "(1) それが、依頼した時の版への応答だった。(2) その後の push が直しだけで、範囲の変更と、"
        "人間の答えによる作り直しが無い。どちらかが違えば、独立レビューをやり直す"
    ]


# --- 条件 ------------------------------------------------------------------------------

_TITLES: Final = {
    0: "このツールを当ててよい PR（開いている・main 向け・下書きでない）",
    1: "予約があり、取り消されておらず、受けてから 24 時間以内",
    2: "予約の対象にしない PR に当たらない",
    3: "人間が決めていない仮置きが 0 件",
    4: "独立レビューが、重大な指摘 0 件の巡で終わっている",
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
    """このツールを当てない PR なら、その種類（Voyager Research Engine の定型 PR・候補の固定の記録の
    PR）。"""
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
        f"{'と'.join(kinds)}を変える PR は、予約の対象にしない（2 つのレビューが終わった記録より"
        "後に、最終の形に対して受けた答えだけを使える）"
    )


def list_changes(labels: Sequence[str], booked: Reservation) -> list[str]:
    """予約の時に見せた仮置きの番号と、`labels` の番号の違い（無ければ空）。"""
    added = [label for label in labels if label not in booked.provisional]
    gone = [label for label in booked.provisional if label not in labels]
    texts = (
        (added, "予約の後に仮置きが増えた"),
        (gone, "予約の時の仮置きが、一覧から消えている"),
    )
    return [f"{text}（{', '.join(found)}）" for found, text in texts if found]


def _provisional(
    pull: Pull, entries: Sequence[Entry], booked: Reservation | None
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
    if booked is not None:
        changes = list_changes(items.all, booked)
        # 今は同じでも、予約の後に別の一覧を見たレビューの記録があれば、一度は変わっている
        # （記録は、書く時の一覧と同じ番号でしか書けない）。
        if not changes and any(
            isinstance(entry.record, ConformanceReview)
            and entry.created_at > booked.received_at
            and set(entry.record.provisional) != set(booked.provisional)
            for entry in entries
        ):
            changes = ["予約の後に、違う番号の一覧を見た設計適合レビューの記録がある"]
        problems += [Problem(Row.LIST_CHANGED, text) for text in changes]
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


def _main_result(github: GitHub, now: datetime) -> tuple[MainCi, MainRun, str]:
    """main のいちばん新しく終わった結果と、main の先頭（落ちのときは読まないので空）。"""
    runs = github.main_runs()
    # 落ちかどうかは main の先頭によらない。先頭を読めなくても、落ちは落ちと読む。
    failed = read_runs(runs, now=now, main="")
    if failed.run is None:
        raise Unreadable("main の全部のテストの、終わった結果を 1 つも読めない")
    if failed.kind is MainCi.FAIL:
        return failed.kind, failed.run, ""
    head = github.main_head()
    return read_runs(runs, now=now, main=head).kind, failed.run, head


def _main_state(
    github: GitHub, pull: Pull, main: MainRule, *, checks: Condition, now: datetime
) -> Condition:
    """条件 7。"""
    kind, run, head = _main_result(github, now)
    acknowledged = main.acknowledged_run
    state = f"main の全部のテスト: {kind.value}（実行の番号 {run.number}、{run.url}）"
    if kind is not MainCi.FAIL:
        waiting = "いまの main の先頭は結果待ち（最後に終わった結果は落ちでない）"
        return _condition(7, [], [state, waiting] if run.head != head else [state])
    if acknowledged is None:
        return _condition(7, [Problem(Row.MAIN_FAILED, "main が直るのを待つ")], [state])
    if acknowledged != run.number:
        text = f"人間が知って答えた落ち（実行の番号 {acknowledged}）と、今の落ちが違う"
        return _condition(7, [Problem(Row.OTHER, text)], [state])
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
        text = f"テストを絞った実行だった（ラベル {_FULL_LABEL} を付け、全部のジョブを実行し直す）"
        problems.append(Problem(Row.RECORD, text))
    return _condition(
        7,
        problems,
        ["落ちた main を直す PR であることは、司令塔の申告による"],
        title="落ちた main を直す PR が、全部のテストの合格を確かめている（条件 7 の代わり）",
    )


def _meanwhile(
    github: GitHub, pull: Pull, main: MainRule, conditions: Sequence[Condition]
) -> Meanwhile:
    """予約の行が先に当たって隠れる、CI・main の様子から、merge を問う前に行うことを決める。"""
    rows = _rows(conditions)
    if rows & {Row.CI_FAILED, Row.CONFLICT}:
        return Meanwhile.FIX_FIRST
    if main.fixes_main:
        # 直す PR だけは、CI の終わりを待たずに問う形を使わない（方針 §7.1）。
        waiting = any(item.number == 7 and item.problems for item in conditions)
        return Meanwhile.FULL_RUN_FIRST if waiting else Meanwhile.NOTHING
    if Row.MAIN_FAILED not in rows:
        return Meanwhile.NOTHING
    if (
        dict(required_checks_from_rollup(pull.checks))[REQUIRED_CHECKS[0]]
        is not RequiredCheck.READY
    ):
        return Meanwhile.MAIN_UNKNOWN
    try:
        everything = _ran_everything(github, pull)
    except Unreadable:
        return Meanwhile.MAIN_UNKNOWN
    return Meanwhile.NOTHING if everything else Meanwhile.MAIN_BLOCKS


# --- 全体 ------------------------------------------------------------------------------


def judge(
    github: GitHub,
    number: int,
    *,
    scene: Scene,
    main: MainRule,
    clock: Callable[[], datetime],
) -> Report:
    """条件 1〜7 を当てる。読めなければ `Unreadable`。"""
    first = github.pull(number)
    kind = outside(first.branch)
    if kind is not None:
        text = (
            f"{kind}（ブランチ {first.branch}）には、このツールを当てない。今の別の決まりで進める"
        )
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
    three, labels = _provisional(pull, entries, booked)
    independent = _review_problem(entries, Kind.INDEPENDENT, pull.head, labels)
    # 予約の場面では、一覧が変わって予約を外すかは条件 1・3 が決める。ここで足りないのは、今の一覧を
    # 見たレビューの記録だけなので、予約は残す。
    conformance = _review_problem(
        entries,
        Kind.CONFORMANCE,
        pull.head,
        labels,
        other_list=Row.RECORD if reserved else Row.LIST_CHANGED,
    )
    checks = _checks(pull)
    if main.fixes_main:
        seven = _fixes_main(github, pull, checks)
    else:
        seven = _main_state(github, pull, main, checks=checks, now=now)
    conditions = (
        _usable(pull),
        one,
        two,
        three,
        _condition(
            4,
            [] if independent is None else [independent],
            _pushed_since(entries, pull.head) if independent is None else (),
        ),
        _condition(5, [] if conformance is None else [conformance]),
        checks,
        seven,
    )
    report = Report(scene, pull.head, conditions)
    if report.row in (Row.LAPSED, Row.LIST_CHANGED):
        return replace(report, meanwhile=_meanwhile(github, pull, main, conditions))
    return report
