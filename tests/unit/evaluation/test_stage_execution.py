"""run の終わりまで注文にならずに残った取引機会を、理由で分けて数える（D45 §20.6、決定 B2-23）。

判断履歴の表は、終わり方ごとに手で書いた行（人工）。実際の run の記録で数える所は
`tests/semantics/backtest/test_stage_stale_stop.py`。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

import pytest

from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.evaluation.application.ports import TableReadResult
from odyssey_fx.evaluation.application.stage_execution import open_opportunities
from odyssey_fx.evaluation.domain.stage_run import OpenOpportunities

RUN = RunId(digest("run"))
#: 取引機会 → 状態の動き（前・後・理由）。
_TRANSITIONS: dict[str, list[tuple[str | None, ...]]] = {
    "no_stop": [(None, "OPEN", None), ("OPEN", "TERMINATED", "RUN_END")],
    "no_stop_after_the_confirmation": [
        (None, "OPEN", None),
        ("OPEN", "CONFIRMED", None),
        ("CONFIRMED", "TERMINATED", "RUN_END"),
    ],
    "waiting_for_the_confirmation": [(None, "OPEN", None), ("OPEN", "TERMINATED", "RUN_END")],
    "ordered": [
        (None, "OPEN", None),
        ("OPEN", "ORDER_PENDING", None),
        ("ORDER_PENDING", "TERMINATED", "RUN_END"),
    ],
    "expired_without_a_stop": [(None, "OPEN", None), ("OPEN", "TERMINATED", "DEADLINE_EXPIRED")],
    "blocked": [(None, "TERMINATED", "CONCURRENCY_LIMIT_REACHED")],
}
#: 評価の行（取引機会・部品・結果）。
_EVALUATIONS: list[tuple[str | None, ...]] = [
    ("no_stop", "stop", "SKIPPED"),
    ("no_stop", "order", "EVALUATED"),
    ("no_stop_after_the_confirmation", "stop", "SKIPPED"),
    ("waiting_for_the_confirmation", "filter", "SKIPPED"),
    ("ordered", "stop", "EVALUATED"),
    ("expired_without_a_stop", "stop", "SKIPPED"),
    (None, "stop", "SKIPPED"),
]


@dataclass(frozen=True)
class _Tables:
    present: bool = True

    def read_table(self, run_id: RunId, table: TraceTable, columns: object) -> TableReadResult:
        if not self.present:
            return TableReadResult(table=table, table_present=False)
        rows: list[tuple[str | None, ...]] = (
            [(name, *step) for name, steps in _TRANSITIONS.items() for step in steps]
            if table is TraceTable.OPPORTUNITY_TRANSITIONS
            else [*_EVALUATIONS]
        )
        return TableReadResult(table=table, table_present=True, rows=tuple(rows))


def test_the_open_opportunities_are_split_by_the_missing_stop() -> None:
    found = open_opportunities(cast(Any, _Tables()), RUN, "stop")
    assert found == OpenOpportunities(without_stop=2, other=1)


def test_a_trace_that_cannot_be_read_stops_the_stage() -> None:
    with pytest.raises(KernelValueError, match="表を読めない"):
        open_opportunities(cast(Any, _Tables(present=False)), RUN, "stop")


@pytest.mark.parametrize("value", [-1, True, "1"])
def test_the_counts_are_not_negative(value: Any) -> None:
    with pytest.raises(KernelValueError):
        OpenOpportunities(without_stop=value, other=0)
