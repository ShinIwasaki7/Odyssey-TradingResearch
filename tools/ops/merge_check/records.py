"""PR に残す記録と、PR の本文の仮置きの行の、書き方と読み方（D54 第3.4節・第3.6節）。

記録は PR のコメント 1 つに 1 件。1 行目が機械の読む行（HTML のコメント）、続きが人間の読む文で、
どちらも同じ値から `render` が作る。読むときは、読んだ値から作り直した文がコメントの本文と 1 字も
違わないことを確かめる。手で書いた・手で直した記録は「書式に合わない」になる（推測で補わない）。

人間の言葉の原文は写さない（D54 第3.4節）。自由に書ける欄は持たない。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from enum import Enum
from itertools import pairwise
from typing import Any, Final

__all__ = [
    "CancelReason",
    "Cancellation",
    "Comment",
    "ConformanceReview",
    "Entry",
    "FormatError",
    "IndependentReview",
    "Kind",
    "Lane",
    "ProvisionalList",
    "Record",
    "Reservation",
    "parse_provisional",
    "read_entries",
    "render",
    "render_provisional",
    "show_time",
    "split_labels",
]

_MARK: Final = "<!-- merge-check:"
_FIRST_LINE: Final = re.compile(r"<!-- merge-check:v1 (\{.*\}) -->")
_COMMIT: Final = re.compile(r"[0-9a-f]{40}")
_LABEL: Final = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")
#: 番号の終わりの部分（`-` で分けた 1 つ）。前後の文字の部分が同じなら、範囲の書き方と読む。
_NUMBERED: Final = re.compile(r"([A-Za-z]*)[0-9]+[A-Za-z]?")
_NONE: Final = "なし"
_JST: Final = timezone(timedelta(hours=9))
_FOOTER: Final = "（道具 `tools/ops/merge_check` が書いた記録。手で直さない・消さない）"


class FormatError(ValueError):
    """決まった書式に合わない。"""


class Kind(Enum):
    RESERVATION = "reservation"
    CANCELLATION = "cancellation"
    INDEPENDENT = "independent-review"
    CONFORMANCE = "conformance-review"


class Lane(Enum):
    """独立レビューをした者。"""

    CODEX = "codex"
    CLAUDE = "claude"


class CancelReason(Enum):
    """予約を無効にする理由（D54 第3.2節の「無効」の行と、第3.5節の「印を外す」）。値は命令の引数、
    `text` は記録に書く文。"""

    HUMAN = ("human", "人間が取り消した")
    DIFFERENT_ANSWER = ("different-answer", "推奨か、仮に作ってある形と違う答えを選んだ項目がある")
    LIST_CHANGED = ("list-changed", "仮置きの一覧が変わった（増えた・消えた）")
    DESIGN_DECISION = ("design-decision", "承認済みの設計を変える判断が要る")
    SAFETY_VALVE = ("safety-valve", "安全弁に当たったか、代わりのレビューも失敗した")
    SCOPE_CHANGED = ("scope-changed", "レビューの対象範囲を変えた")
    FREE_TEXT = ("free-text", "答えに、読み取りの要る自由記述がある")
    FIX_REQUESTED = ("fix-requested", "人間が直しを頼んだ")
    CHECK_FAILED = ("check-failed", "確かめの条件がそろわず、merge を問い直す")
    RECORD_ERROR = ("record-error", "予約の記録に誤りがあり、予約を問い直す")

    def __init__(self, code: str, text: str) -> None:
        self.code = code
        self.text = text


@dataclass(frozen=True, slots=True)
class Reservation:
    """merge の予約（返信を受けた時刻・その時のコミット・その時に見せた仮置きの番号）。

    コミットと番号は、記録を書く時の PR からは読まない（書くのが遅れると、後から起きた変化が
    「予約の時からあった」ことになる）。
    """

    received_at: datetime
    head: str
    provisional: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Cancellation:
    """予約が無効になったこと（人間の取り消しと、道具が読めない無効の理由）。"""

    at: datetime
    reason: CancelReason


@dataclass(frozen=True, slots=True)
class IndependentReview:
    """独立レビュー 1 巡の分類（見たコミットと、対象内の指摘の件数）。"""

    head: str
    lane: Lane
    round: int
    p0: int
    p1: int
    p2: int


@dataclass(frozen=True, slots=True)
class ConformanceReview:
    """設計適合レビュー 1 回の分類。

    `fixes` は、対象内の指摘のうち直しを生むものの件数。`provisional` は、見た仮置きの一覧の番号
    （一覧が変わったら、同じコミットでも結果は使えない。方針 §4.6 の契機H2・規則8）。
    """

    head: str
    p0: int
    p1: int
    p2: int
    fixes: int
    provisional: tuple[str, ...]


Record = Reservation | Cancellation | IndependentReview | ConformanceReview

_KINDS: Final[dict[type[Any], Kind]] = {
    Reservation: Kind.RESERVATION,
    Cancellation: Kind.CANCELLATION,
    IndependentReview: Kind.INDEPENDENT,
    ConformanceReview: Kind.CONFORMANCE,
}


# --- 値の読み方 ------------------------------------------------------------------------


def _time_text(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def show_time(value: datetime) -> str:
    """人間に見せる時刻（日本時間）。"""
    return f"{value.astimezone(_JST):%Y-%m-%d %H:%M:%S}（日本時間）"


def _time(value: object) -> datetime:
    try:
        return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError as exc:
        raise FormatError(f"時刻の形でない: {value!r}") from exc


def _commit(value: object) -> str:
    if not isinstance(value, str) or _COMMIT.fullmatch(value) is None:
        raise FormatError(f"コミットの全桁（40 字）でない: {value!r}")
    return value


def _count(value: object) -> int:
    if type(value) is not int or value < 0:
        raise FormatError(f"0 以上の整数でない: {value!r}")
    return value


def _is_range(label: str) -> bool:
    """`39-54`・`A1-A5` のような範囲の書き方か（`A2-Q1`・`D54-1` は 1 件の番号）。"""
    found = [_NUMBERED.fullmatch(part) for part in label.split("-")]
    return any(
        first is not None and second is not None and first[1] == second[1]
        for first, second in pairwise(found)
    )


def _labels(value: object) -> tuple[str, ...]:
    if not isinstance(value, list | tuple):
        raise FormatError("仮置きの番号の並びでない")
    for label in value:
        if not isinstance(label, str) or _LABEL.fullmatch(label) is None or _is_range(label):
            raise FormatError(f"仮置きの番号の形でない（範囲の書き方は使えない）: {label!r}")
    if len(set(value)) != len(value):
        raise FormatError("同じ仮置きの番号が 2 回ある")
    return tuple(value)


def _member[E: Enum](kind: type[E], value: object, key: Callable[[E], str]) -> E:
    for member in kind:
        if key(member) == value:
            return member
    raise FormatError(f"知らない値: {value!r}")


# --- 記録 ------------------------------------------------------------------------------


def _check(record: Record) -> None:
    """値どうしの決まり（書くときと読むときの両方で当てる）。"""
    if isinstance(record, IndependentReview) and record.round < 1:
        raise FormatError("巡は 1 から数える")
    if isinstance(record, ConformanceReview):
        must = record.p0 + record.p1
        if not must <= record.fixes <= must + record.p2:
            raise FormatError(
                "直しを生む件数が合わない（重大な指摘 P0・P1 は必ず直すので、P0 と P1 の合計以上、"
                "P2 まで足した合計以下になる）"
            )


def _data(record: Record) -> dict[str, Any]:
    kind = _KINDS[type(record)].value
    if isinstance(record, Reservation):
        return {
            "kind": kind,
            "received_at": _time_text(record.received_at),
            "head": record.head,
            "provisional": list(record.provisional),
        }
    if isinstance(record, Cancellation):
        return {"kind": kind, "at": _time_text(record.at), "reason": record.reason.code}
    counts = {"kind": kind, "head": record.head, "p0": record.p0, "p1": record.p1, "p2": record.p2}
    if isinstance(record, IndependentReview):
        return {**counts, "lane": record.lane.value, "round": record.round}
    return {**counts, "fixes": record.fixes, "provisional": list(record.provisional)}


def _label_text(labels: Sequence[str]) -> str:
    return "、".join(labels) or _NONE


def _sentence(record: Record) -> str:
    if isinstance(record, Reservation):
        return (
            f"**merge の予約を受けた**: {show_time(record.received_at)}。24 時間で切れる。"
            f"その時のコミット {record.head}。その時の仮置きの番号: "
            f"{_label_text(record.provisional)}。"
        )
    if isinstance(record, Cancellation):
        return (
            f"**merge の予約は無効になった**: {show_time(record.at)}。理由: {record.reason.text}。"
        )
    counts = (
        f"見たコミット {record.head}。対象内の指摘は、重大な指摘（P0・P1）が "
        f"{record.p0 + record.p1} 件（P0 {record.p0}・P1 {record.p1}）、軽微な指摘（P2）が "
        f"{record.p2} 件"
    )
    if isinstance(record, IndependentReview):
        who = "Codex" if record.lane is Lane.CODEX else "Claude の代わりのレビュー"
        return f"**独立レビュー 第 {record.round} 巡（{who}）の分類**: {counts}。"
    return (
        f"**設計適合レビューの分類**: {counts}。直しを生む指摘は {record.fixes} 件。"
        f"見た仮置きの番号: {_label_text(record.provisional)}。"
    )


def render(record: Record) -> str:
    """記録のコメントの本文。"""
    _check(record)
    data = json.dumps(_data(record), ensure_ascii=False, sort_keys=True)
    return f"{_MARK}v1 {data} -->\n\n{_sentence(record)}\n\n{_FOOTER}"


def _record(data: dict[str, Any]) -> Record:
    kind = _member(Kind, data.get("kind"), lambda item: str(item.value))
    try:
        record: Record
        if kind is Kind.RESERVATION:
            record = Reservation(
                _time(data["received_at"]), _commit(data["head"]), _labels(data["provisional"])
            )
        elif kind is Kind.CANCELLATION:
            record = Cancellation(
                _time(data["at"]),
                _member(CancelReason, data["reason"], lambda item: item.code),
            )
        else:
            head = _commit(data["head"])
            p0, p1, p2 = (_count(data[key]) for key in ("p0", "p1", "p2"))
            if kind is Kind.INDEPENDENT:
                lane = _member(Lane, data["lane"], lambda item: str(item.value))
                record = IndependentReview(head, lane, _count(data["round"]), p0, p1, p2)
            else:
                fixes, labels = _count(data["fixes"]), _labels(data["provisional"])
                record = ConformanceReview(head, p0, p1, p2, fixes, labels)
    except KeyError as exc:
        raise FormatError(f"欄が無い: {exc}") from exc
    _check(record)
    return record


@dataclass(frozen=True, slots=True)
class Comment:
    """PR のコメント 1 つ（GitHub から読んだまま）。"""

    identifier: int
    author: str
    body: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class Entry:
    """記録のコメント 1 つの読み。書式に合わなければ `record` は `None` で、`problem` に理由。
    `kind` は、種類まで読めたときだけ入る。"""

    created_at: datetime
    updated_at: datetime
    kind: Kind | None
    record: Record | None
    problem: str = ""

    @property
    def edited(self) -> bool:
        """書いた後に編集された（元の中身は分からない）。"""
        return self.created_at != self.updated_at


def _data_of(line: str) -> dict[str, Any] | None:
    matched = _FIRST_LINE.fullmatch(line)
    if matched is None:
        return None
    try:
        data = json.loads(matched.group(1))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _entry(comment: Comment) -> Entry | None:
    body = comment.body.replace("\r\n", "\n").strip()
    lines = [line.strip() for line in body.split("\n")]
    marked = [line for line in lines if line.startswith(_MARK)]
    if not marked:
        return None
    data = _data_of(marked[0]) or {}
    kind = next((kind for kind in Kind if kind.value == data.get("kind")), None)

    def entry(record: Record | None, problem: str = "") -> Entry:
        where = f"コメント {comment.identifier}: {problem}" if problem else ""
        return Entry(comment.created_at, comment.updated_at, kind, record, where)

    if comment.created_at != comment.updated_at:
        return entry(None, "書いた後に編集されている")
    if not data:
        return entry(None, "機械の読む行の形でない")
    try:
        record = _record(data)
    except FormatError as exc:
        return entry(None, str(exc))
    return entry(record) if render(record) == body else entry(None, "道具の書いた文と違う")


def read_entries(comments: Iterable[Comment], author: str) -> tuple[Entry, ...]:
    """`author`（`gh` で認証している本人）のコメントから記録を読む。書かれた順。

    ほかの人のコメントは、同じ形の文でも無視する。
    """
    own = [comment for comment in comments if comment.author == author]
    own.sort(key=lambda comment: (comment.created_at, comment.identifier))
    entries = (_entry(comment) for comment in own)
    return tuple(entry for entry in entries if entry is not None)


# --- PR の本文の仮置きの行 ---------------------------------------------------------------

_LINE_START: Final = "仮置きの一覧:"
_LINE: Final = re.compile(r"仮置きの一覧: 全部=(\S+) 未回答=(\S+)")


@dataclass(frozen=True, slots=True)
class ProvisionalList:
    """PR の仮置きの番号。`all` は答えの出た物も含む全部、`open` は人間がまだ決めていない物。"""

    all: tuple[str, ...]
    open: tuple[str, ...]


def _checked(items: ProvisionalList) -> ProvisionalList:
    _labels(items.all)
    _labels(items.open)
    extra = [label for label in items.open if label not in items.all]
    if extra:
        raise FormatError(f"未回答の番号が全部の中に無い: {', '.join(extra)}")
    return items


def split_labels(text: str) -> tuple[str, ...]:
    """`1,2,3` か `なし`。"""
    return () if text == _NONE else tuple(text.split(","))


def render_provisional(items: ProvisionalList) -> str:
    _checked(items)
    every, waiting = (",".join(labels) or _NONE for labels in (items.all, items.open))
    return f"{_LINE_START} 全部={every} 未回答={waiting}"


def parse_provisional(body: str) -> ProvisionalList:
    """PR の本文から、決まった行（ちょうど 1 行）を読む。"""
    lines: Sequence[str] = [line.strip() for line in body.splitlines()]
    found = [line for line in lines if line.startswith(_LINE_START)]
    if len(found) != 1:
        raise FormatError(
            f"PR の本文に「{_LINE_START}」で始まる行が {len(found)} 行ある（要るのは 1 行）"
        )
    matched = _LINE.fullmatch(found[0])
    if matched is None:
        raise FormatError(f"PR の本文の仮置きの行の形でない: {found[0]}")
    return _checked(ProvisionalList(split_labels(matched[1]), split_labels(matched[2])))
