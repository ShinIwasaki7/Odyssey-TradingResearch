"""台帳の行の識別子だけを読む小さな関数（起動し直したときの照合の (1)。D25 §2.4）。

審査台帳・最終検証の台帳に、ある実行（記録票の識別子と実行番号）の行があるかだけを見る。行の
判定の値・指標は読まない（審査の結果の語彙 `PROCEED`・`DO_NOT_PROCEED`・`DEFERRED` だけを返す）。
例外は自動の削除の検査（D25 §4.5 の 2）で、試行台帳の結末の行の判定の語彙だけを読む。

行の形: 審査台帳は `{digest, entry, prev}`（識別子と結果は `entry` の中。`review_store` の
`review_line_bytes`）、最終検証の台帳は最上位に `candidate`、消費の記録は最上位に `candidate`。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Final

__all__ = [
    "REVIEW_RESULTS",
    "LedgerLineage",
    "executed_versions",
    "finished_verdict",
    "has_candidate_row",
    "has_consumption_row",
    "latest_verdicts",
    "lineage_of_execution",
    "review_proceeded",
    "review_result",
    "review_row_count",
    "screening_experiments",
    "stage_experiments",
    "start_row_count",
]

REVIEW_RESULTS: Final = frozenset({"PROCEED", "DO_NOT_PROCEED", "DEFERRED"})
#: 事前スクリーニングの行の種類の値と、実験の名前の頭（`evaluation.domain.search` の
#: `LedgerRowKind.SCREENING`・`SCREENING_EXPERIMENT_PREFIX` と同じ値。Voyager Research Engine は
#: 評価の内側を import しないので値を写す。テストが同じ値を確かめる）。
SCREENING_KIND: Final = "SCREENING"
SCREENING_PREFIX: Final = "screening_"
#: 段の行の種類の値と、実験の名前の頭（`LedgerRowKind.STAGE`・`STAGE_EXPERIMENT_PREFIX` と同じ値。
#: 上と同じく値を写し、テストが同じ値を確かめる。D45 §20.6.3・§21）。
STAGE_KIND: Final = "STAGE"
STAGE_PREFIX: Final = "stage_"


def _rows(data: bytes) -> Iterator[Mapping[str, Any]]:
    for line in data.splitlines():
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(item, dict):
            yield item


def _result(row: Mapping[str, Any]) -> str | None:
    """審査台帳の行の結果の語彙（語彙に無い・文字列でないなら `None`）。"""
    value = _body(row).get("result")
    return value if isinstance(value, str) and value in REVIEW_RESULTS else None


def _body(row: Mapping[str, Any]) -> Mapping[str, Any]:
    """審査台帳の行なら `entry` の中、それ以外は行そのもの。"""
    entry = row.get("entry")
    return entry if isinstance(entry, Mapping) else row


def _matches(row: Mapping[str, Any], experiment_id: str, execution: int) -> bool:
    for holder in (row, _body(row), row.get("candidate")):
        if isinstance(holder, Mapping) and str(holder.get("experiment_id")) == experiment_id:
            if str(holder.get("execution")) == str(execution):
                return True
    return False


def has_candidate_row(data: bytes | None, experiment_id: str, execution: int) -> bool:
    """台帳のバイト列に、この実行の行があるか（審査台帳は最上位、最終検証の台帳は `candidate`）。"""
    if not data:
        return False
    return any(_matches(row, experiment_id, execution) for row in _rows(data))


def _review_results(data: bytes | None, experiment_id: str, execution: int) -> list[str]:
    """審査台帳のこの実行の行の結果の語彙を、台帳の順（古い順）に並べたもの。"""
    if not data:
        return []
    return [
        result
        for row in _rows(data)
        if _matches(row, experiment_id, execution) and (result := _result(row)) is not None
    ]


def review_row_count(data: bytes | None, experiment_id: str, execution: int) -> int:
    """審査台帳のこの実行の結果の行の数（審査を起動する前に数えて、起動の印に残す）。"""
    return len(_review_results(data, experiment_id, execution))


def review_result(
    data: bytes | None, experiment_id: str, execution: int, *, after: int = 0
) -> str | None:
    """審査台帳のこの実行の行のうち、先頭から `after` 行より後に書かれた**最新の**行の結果の語彙
    （無ければ `None`）。

    「保留」の後の審査のやり直し（D16 §9.3）では、同じ実行に古い「保留」の行が残る。照合は
    起動の前に数えた行の数（`after`）より後の行だけを見て、その最新を採る（古い「保留」を読んで
    止まらない。やり直しの審査が何も書かずに消えたなら `None`。Codex 7 巡目の指摘 1）。
    """
    results = _review_results(data, experiment_id, execution)[after:]
    return results[-1] if results else None


def review_proceeded(data: bytes | None, executions: Iterable[tuple[str, int]]) -> bool | None:
    """審査台帳で、`executions`（実験の識別子と実行番号）のどれかの最新の行が「進める」か。

    `None` は「決められない」: 台帳が無い・読めない（`data` が `None`）か、読めない行が 1 つでもある
    （その行が、どの実行の最新の行かを確かめられない）。ほかの関数は読めない行を飛ばすが、終わった
    カードの片づけは「行が無い」を消してよい根拠にするので、飛ばさない（D70 §4.2、仮決定 22）。
    """
    if data is None:
        return None
    if any(
        review_result(data, experiment_id, execution) == "PROCEED"
        for experiment_id, execution in executions
    ):
        return True
    lines = [line for line in data.splitlines() if line.strip()]
    return False if all(_readable_review(line) for line in lines) else None


def _readable_review(line: bytes) -> bool:
    """審査台帳の 1 行として、実験の識別子・実行番号・結果の語彙が読めるか。"""
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return False
    if not isinstance(row, dict):
        return False
    body = _body(row)
    return (
        isinstance(body.get("experiment_id"), str)
        and type(body.get("execution")) is int
        and _result(row) is not None
    )


def finished_verdict(data: bytes | None, experiment_id: str, execution: int) -> str | None:
    """試行台帳のこの実行の結末の行（`event` = `FINISHED`）のうち最新の行の判定の語彙（無ければ
    `None`）。自動の削除の「審査の入口を通りえない」の検査（D25 §4.5 の 2）だけに使う。判定の
    語彙のほかは読まない。"""
    found: str | None = None
    for row in _rows(data or b""):
        body = _body(row)
        if body.get("event") == "FINISHED" and _matches(row, experiment_id, execution):
            verdict = body.get("verdict")
            found = str(verdict) if isinstance(verdict, str) else None
    return found


def executed_versions(data: bytes) -> tuple[set[tuple[str, int]], int]:
    """試行台帳に行がある、実験の名前と版の組と、読めない行の数。

    研究の保存先からの持ち帰り（D71 §3.3）が、実行した版のディレクトリの欠けを見つけるために使った。
    持ち帰りのツールは消したので、今は使う所が無い（D71 §7.9 の 161）。
    読むのは実験の名前と版だけ（結果は読まない）。空の行は数えない。
    """
    found: set[tuple[str, int]] = set()
    broken = 0
    for line in data.splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):
            broken += 1
            continue
        body = _body(item) if isinstance(item, dict) else {}
        name, version = body.get("experiment_name"), body.get("experiment_version")
        if isinstance(name, str) and type(version) is int:
            found.add((name, version))
        else:
            broken += 1
    return found, broken


def latest_verdicts(data: bytes) -> tuple[dict[tuple[str, int], str | None], int]:
    """試行台帳の、実験の名前と版ごとの最新の結末の行の判定の語彙と、読めない行の数。

    後から当てた事前スクリーニングの突き合わせ（D46 §7.3、決定 D46-N16）だけに使う。読むのは実験の
    名前・版・行の種類・判定の語彙だけ。空の行は数えない。
    """
    found: dict[tuple[str, int], str | None] = {}
    broken = 0
    for line in data.splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):
            broken += 1
            continue
        body = _body(item) if isinstance(item, dict) else {}
        name, version = body.get("experiment_name"), body.get("experiment_version")
        if not isinstance(name, str) or isinstance(version, bool) or not isinstance(version, int):
            broken += 1
            continue
        if body.get("event") == "FINISHED":
            verdict = body.get("verdict")
            found[(name, version)] = verdict if isinstance(verdict, str) else None
    return found, broken


def _experiments_of(data: bytes, kind: str, prefix: str) -> tuple[str, ...]:
    """種類 `kind` の行の、もとの実験の名前（頭を外したもの。現れた順、重複なし）。

    読むのは行の種類と実験の名前だけ（結果は読まない）。
    """
    found: dict[str, None] = {}
    for row in _rows(data):
        body = _body(row)
        name = body.get("experiment_name")
        if body.get("kind") == kind and isinstance(name, str):
            found[name.removeprefix(prefix)] = None
    return tuple(found)


def screening_experiments(data: bytes) -> tuple[str, ...]:
    """事前スクリーニングの行の、本番の実験の名前（D46 第6.3節）。"""
    return _experiments_of(data, SCREENING_KIND, SCREENING_PREFIX)


def stage_experiments(data: bytes) -> tuple[str, ...]:
    """段の行の、カードの実験の名前（D45 §21）。"""
    return _experiments_of(data, STAGE_KIND, STAGE_PREFIX)


def start_row_count(data: bytes | None, experiment_name: str, experiment_version: int) -> int:
    """試行台帳のうち、この実験の名前と版の開始の行（`event` = `STARTED`）の数（D37 §5.8 の e9。
    外の仕事が消えたとき「この実行の開始の行があるか」を、起こす前の数と比べて見る）。識別子と
    行の種類のほかは読まない。"""
    return sum(
        1
        for row in _rows(data or b"")
        if (body := _body(row)).get("event") == "STARTED"
        and body.get("experiment_name") == experiment_name
        and str(body.get("experiment_version")) == str(experiment_version)
    )


def has_consumption_row(data: bytes | None, experiment_id: str, execution: int) -> bool:
    """消費の記録（`access_log.jsonl`）のバイト列に、この実行の最終検証の消費の行があるか
    （D09 §9.10.4 の書式の版 1。`kind` = `CONSUMED`・`reason` = `FINAL_EVALUATION`・`candidate`
    の識別子だけを見る。区分・時刻・目的は読まない）。"""
    if not data:
        return False
    return any(
        row.get("kind") == "CONSUMED"
        and row.get("reason") == "FINAL_EVALUATION"
        and isinstance(row.get("candidate"), Mapping)
        and _matches(row["candidate"], experiment_id, execution)
        for row in _rows(data)
    )


@dataclass(frozen=True, slots=True)
class LedgerLineage:
    """試行台帳のある実行の開始・結末の行の有無と、開始の行の系譜の識別子だけ（関門の機械の項目の
    2。D25 §5.5）。判定の値・指標・区間は読まない。"""

    started: bool
    finished: bool
    #: 系譜の元の実行 `(記録票の識別子, 実行番号)`（無ければ `None`）。
    derived_from: tuple[str, int] | None
    change_kinds: tuple[str, ...]
    has_note_digest: bool


def _has_digest(value: object) -> bool:
    """理由の文のダイジェストがあるか（台帳は `{"algorithm": "sha256", "hex": "…"}` の形で書く。
    `fs_store` の `_cdigest_of`。16 進の文字列だけの形も受ける）。"""
    if isinstance(value, Mapping):
        value = value.get("hex")
    return isinstance(value, str) and bool(value)


def lineage_of_execution(data: bytes | None, experiment_id: str, execution: int) -> LedgerLineage:
    """試行台帳のこの実行の行から、開始・結末の有無と系譜の識別子を読む。"""
    started = finished = False
    derived: tuple[str, int] | None = None
    kinds: tuple[str, ...] = ()
    note = False
    for row in _rows(data or b""):
        body = _body(row)
        if not _matches(row, experiment_id, execution):
            continue
        if body.get("event") == "FINISHED":
            finished = True
            continue
        if body.get("event") != "STARTED":
            continue
        started = True
        lineage = body.get("lineage")
        if not isinstance(lineage, Mapping):
            continue
        source = lineage.get("derived_from")
        if isinstance(source, Mapping) and source.get("experiment_id") is not None:
            try:
                derived = (str(source["experiment_id"]), int(source.get("execution", 0)))
            except (TypeError, ValueError):
                derived = None
        raw_kinds = lineage.get("change_kinds")
        if isinstance(raw_kinds, list):
            kinds = tuple(str(item) for item in raw_kinds)
        note = _has_digest(lineage.get("note_digest"))
    return LedgerLineage(started, finished, derived, kinds, note)
