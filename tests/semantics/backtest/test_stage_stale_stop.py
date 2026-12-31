"""損切りの元の値が古い段・まだ無い段の動き（D45 §4.1・§20.4、決定 B1-9・B1-14）。

段は入る条件を外すので、条件が守っていた「損切りの元の値が新しいこと」も外れる。押し目の戦略の配線
（`tests/fixtures/strategy/pullback_path.py`。窓を小さくした宣言）から入る条件を全部外した段 0 を、
本番のツール（`draft_stages`）で作り、人工の 1 分足から run の記録まで通す。

値動きは、15 分足の戻り高値の上抜け（入る合図）を 3 回作る:

- `no_wave`: 1 時間足の上昇の波がまだ 1 つも無い（押しの最安値がまだ出ていない）。
- `stale`: 波の後に大きく下げ、押しの最安値が今の価格より上の古い値のまま。
- `fresh`: 新しい波の押しの後（押しの最安値が今の価格より下）。

上げの途中でも、直近の戻り高値を上抜けて合図が出る（名前を付けていない合図）。

値はすべて人工（実データ・成績ではない）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from odyssey_fx.backtest.trace.recorder import TraceTable, flatten_row
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.application.ports import TableReadResult, TraceColumnSpec
from odyssey_fx.evaluation.application.stage_execution import open_opportunities
from odyssey_fx.evaluation.domain.stage_run import OpenOpportunities
from tests.fixtures.mt5 import market as m5
from tests.fixtures.mt5.run import Mt5RunOutput, run_mt5
from tests.fixtures.strategy import pullback_path as pp
from tests.fixtures.synthetic import market
from tools.ops.hypothesis_cards.screening import stage_strategy_file
from tools.ops.hypothesis_cards.stage_format import parse_stages
from tools.ops.hypothesis_cards.stages import draft_stages

CALENDAR = market.calendar()
STARTS = pp.hour_starts(CALENDAR)

#: 入る条件を全部外した段（D45 §4.1 の表の段 0）。
BREAKOUT_ONLY = {
    "name": "高値の突破",
    "reason": "条件が何を足すかを見るため",
    "operations": [
        {
            "op": "add_component",
            "component": {
                "instance_id": "always",
                "component": "constant_condition",
                "component_version": 1,
                "parameters": {"value": {"type": "BOOL", "value": True}},
                "triggers": [{"name": "m15", "when": "bar_close", "series": pp.M15}],
            },
        },
        {
            "op": "rewire_input",
            "instance": "market_state",
            "input": "long_allowed",
            "sources": ["output:always.condition"],
        },
        *(
            {"op": "remove_component", "instance": name}
            for name in ("long_ok", "band_upper", "band_lower")
        ),
    ],
}


def _path() -> pp.PricePath:
    path = pp.PricePath()
    path.add(pp.DOWN, 40).bounce("no_wave").add(pp.DOWN, 20)
    path.add(pp.UP, 30).mark("top").add(pp.DOWN, 52).bounce("stale").add(pp.DOWN, 12)
    path.add(pp.UP, 30).add(pp.DOWN, 12).bounce("fresh").add(pp.UP, 6)
    return path


PATH = _path()


def _signal(name: str) -> UtcTime:
    """戻り高値を上抜ける 15 分足（`BOUNCE` の 4 本目の最初の 15 分足）の確定。"""
    return STARTS[PATH.marks[name]] + timedelta(minutes=15)


@pytest.fixture(scope="module")
def run_from(tmp_path_factory: pytest.TempPathFactory) -> Callable[..., Mt5RunOutput]:
    """段 0 を、1 時間足の番号 `first` から `end`（省くと値動きの終わりの前）まで実行する。"""
    root = tmp_path_factory.mktemp("stage_stop")
    table = m5.write_rule_files(root)
    rows = m5.minute_rows(CALENDAR, pp.data_for(PATH), prices=pp.minute_prices(CALENDAR, PATH))
    months = ((2025, 12), (2026, 1))
    pending = m5.build_pending(CALENDAR, table, [m5.MonthSpec(y, m, rows) for y, m in months])
    strategy = pp.card_data(windows=pp.SMALL_WINDOWS)["strategy"]
    (stage,) = draft_stages(strategy, (), parse_stages([BREAKOUT_ONLY]), experiment_id="c_x")
    assert stage.strategy is not None, stage.problems
    assert stage.stale_sources == ("h1_wave", "h4_trend")
    definition = pp.definition(stage_strategy_file(stage.strategy_id, stage.strategy))

    def run(first: int, end: UtcTime | None = None) -> Mt5RunOutput:
        interval = Interval(start=STARTS[first], end=end or STARTS[len(PATH.hours) - 2])
        place: Path = tmp_path_factory.mktemp("run")
        m5.write_rule_files(place)
        return run_mt5(
            m5.readable(pending), pending, CALENDAR, interval, place, definition=definition
        )

    return run


def _rows(output: Mt5RunOutput, table: TraceTable) -> list[dict[str, object]]:
    return [flatten_row(row) for row in output.rows(table)]


@dataclass(frozen=True)
class _Tables:
    """run の判断履歴を、保存先の読み口（`read_table`）の形で読ませる。"""

    output: Mt5RunOutput

    def read_table(
        self, run_id: object, table: TraceTable, columns: tuple[TraceColumnSpec, ...]
    ) -> TableReadResult:
        def text(value: object) -> str | None:
            return None if value is None else str(value)

        return TableReadResult(
            table=table,
            table_present=True,
            rows=tuple(
                tuple(text(row[item.column]) for item in columns)
                for row in _rows(self.output, table)
            ),
        )


def _open(output: Mt5RunOutput) -> OpenOpportunities:
    repository = cast(Any, _Tables(output))
    return open_opportunities(repository, output.result.run_id, "initial_stop")


def test_a_stale_stop_above_the_price_only_refuses_that_order(
    run_from: Callable[..., Mt5RunOutput],
) -> None:
    """古い損切りの水準が今の価格以上なら、その注文だけを断り、計算は続いて次の合図で入る。"""
    output = run_from(PATH.marks["top"] - 10)
    assert output.result.status is RunStatus.COMPLETED
    entries = {
        row["created_at_time"]: row["attempt_id"]
        for row in _rows(output, TraceTable.ORDER_REQUESTS)
        if row["payload_kind"] == "ENTRY_REQUEST"
    }
    decisions = {
        row["attempt_id"]: (row["kind"], row["reason_code"])
        for row in _rows(output, TraceTable.ATTEMPT_DECISIONS)
    }
    assert decisions[entries[str(_signal("stale"))]] == ("REJECTED", "PROTECTION_INVALID")
    assert decisions[entries[str(_signal("fresh"))]] == ("ACCEPTED", None)
    assert _open(output) == OpenOpportunities(without_stop=0, other=0)


def test_a_missing_stop_leaves_the_opportunity_open_and_blocks_the_later_signals(
    run_from: Callable[..., Mt5RunOutput],
) -> None:
    """損切りの元の値がまだ無い合図は注文にならず、計算は止まらない。

    ただし、取引機会は開いたまま残る。同時の数が 1 で「新しい合図は見送り」のカードでは、値が
    出た後の合図も run の終わりまで全部見送られる（今の計算の動きの記録。D45 §20.4）。
    """
    output = run_from(30)
    assert output.result.status is RunStatus.COMPLETED
    assert _rows(output, TraceTable.ORDER_REQUESTS) == []
    transitions = [
        (row["opportunity_id"], row["to_state"], row["at_time"], row["reason_code"])
        for row in _rows(output, TraceTable.OPPORTUNITY_TRANSITIONS)
    ]
    first = transitions[0][0]
    assert transitions[0][1:] == ("OPEN", str(_signal("no_wave")), None)
    later = {item[2]: (item[1], item[3]) for item in transitions[1:-1]}
    assert set(later.values()) == {("TERMINATED", "CONCURRENCY_LIMIT_REACHED")}
    assert {str(_signal("stale")), str(_signal("fresh"))} <= set(later)
    assert (transitions[-1][0], transitions[-1][3]) == (first, "RUN_END")
    # 段の結果のファイルには、ストップロスの値が無いために残った数として書く（決定 B2-23）。
    assert _open(output) == OpenOpportunities(without_stop=1, other=0)
