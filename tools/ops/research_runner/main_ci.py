"""main の全部のテスト（`ci.yml` の main への push の実行）の読み（D33 第14.5節）。

実行の一覧から「いちばん新しく終わった実行」を選び、合格で新しい・落ち・合格だが古い・無い・読めない
の 5 つに分ける。状態の移り（K0 通す・K1 待つ・K2 止まり）と知らせの issue は `runner` が行う。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Final

from tools.ops.research_runner.ports import MainRun
from tools.ops.research_runner.state import format_time, parse_time

__all__ = [
    "LONG_WAIT",
    "STALE_AFTER",
    "MainCi",
    "Reading",
    "is_stale",
    "read_runs",
    "record_of",
]

#: 古さの上限（D33 の決定 14）。結果が出た時刻（決定 15）からこの長さ以上たち、その後に main が
#: 進んでいれば「古い」。main の全部の実行の所要がこの半分（30 分）を超えたら、この値を人間に
#: 問い直す（決定 22。確かめるのは司令塔。Voyager Research Engine は測らない）。
STALE_AFTER: Final = timedelta(minutes=60)
#: 待ち（K1）に入った歩から、知らせの issue を作るまでの長さ（D33 の決定 17・21）。
LONG_WAIT: Final = timedelta(hours=2)

#: 合格と読む結論（仮置き 19。PR の検査の読みと同じ）。
_PASSED: Final = frozenset({"success", "neutral", "skipped"})
#: 飛ばす結論（D52 の決定 12。取り消しを落ちと読まない）。
_CANCELLED: Final = "cancelled"
_COMPLETED: Final = "completed"


class MainCi(Enum):
    """1 歩の読み（D33 第14.5節の 5 つ）。"""

    PASS = "合格で新しい"
    FAIL = "落ち"
    STALE = "合格の結果が古い"
    NONE = "終わった実行が 1 本も無い"
    UNREADABLE = "GitHub から読めない"


@dataclass(frozen=True, slots=True)
class Reading:
    kind: MainCi
    #: 読んだ実行 R（無い・読めないときは `None`）。
    run: MainRun | None = None


def is_stale(*, finished_at: str, head: str, now: datetime, main: str) -> bool:
    """結果が古いか: 結果が出てから `STALE_AFTER` 以上たち、かつ main が確かめた版から進んだ。"""
    return head != main and now - parse_time(finished_at) >= STALE_AFTER


def read_runs(runs: Iterable[MainRun], *, now: datetime, main: str) -> Reading:
    """終わっていて取り消しでない実行のうち、番号がいちばん大きいもの（仮置き 18）を読む。"""
    finished = [run for run in runs if run.status == _COMPLETED and run.conclusion != _CANCELLED]
    if not finished:
        return Reading(MainCi.NONE)
    run = max(finished, key=lambda item: item.number)
    if run.conclusion not in _PASSED:
        return Reading(MainCi.FAIL, run)
    stale = is_stale(finished_at=run.updated_at, head=run.head, now=now, main=main)
    return Reading(MainCi.STALE if stale else MainCi.PASS, run)


def record_of(run: MainRun, now: datetime) -> dict[str, Any]:
    """状態のファイルに残す「読んだ実行」（D33 第14.9節）。"""
    return {
        "number": run.number,
        "id": run.identifier,
        "conclusion": run.conclusion,
        "head": run.head,
        "finished_at": run.updated_at,
        "url": run.url,
        "read_at": format_time(now),
    }
