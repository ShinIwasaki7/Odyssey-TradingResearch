"""決済注文と利確の設定の時点（D06 §5.1 の遷移4・6、§5.3、§8.3 の区分表）。

今の部品だけの run では通らない経路を確かめる。検証戦略 A の run はそのまま実行し、戦略
ランタイムが返した結果に、決めた判断時点だけ管理要求を 1 件足す（値はすべて人工）。

| 規則 | 正本 |
|---|---|
| 約定後の受付（rank 13）の決済は、次の執行足の始値で約定する | D06 §5.3 |
| 建玉が先に閉じたら、待っている決済注文を閉じたフェーズで取り消す | D06 §5.1 の遷移6 |
| 開いている建玉への利確の設定は、次の執行足から有効 | D06 §8.3 の区分表 |
| 約定した判断時点の最初の利確は、約定した執行足から有効 | D06 §8.3 の区分表 |
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta

import pytest

from odyssey_fx.backtest.domain.events import OrderEvent
from odyssey_fx.backtest.domain.fills import FillRecord
from odyssey_fx.backtest.domain.orders import (
    AcceptedOrder,
    CloseCause,
    CloseRequest,
    OrderRequest,
    OrderStatus,
    ProtectionHit,
    ScheduledOpen,
)
from odyssey_fx.backtest.engine.clock import PhaseClock
from odyssey_fx.backtest.trace.recorder import CompositeRow, ManagementApplication, TraceTable
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.ids import OutputId, PositionId
from odyssey_fx.common.reason import ReasonCode
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.bar import Bar, BarKey
from odyssey_fx.strategy.records.payloads import ClosePosition, SetTakeProfit
from odyssey_fx.strategy.runtime.ports import PublicationBatch, StrategyRuntime
from odyssey_fx.strategy.runtime.requests import ManagementRequest, RuntimeStepResult
from tests.fixtures.backtest.harness import EXECUTION_SERIES, RunOutput, bars, build_run
from tests.fixtures.backtest.paths import DECISION_TIME, QUIET_BAR, execution_bars, signal_bars
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES
from tests.fixtures.synthetic.market import _price
from tests.semantics.backtest.test_stage3_engine_semantics import (
    _apply,
    _engine,
    _last_complete,
    _position,
    _Scripted,
)

_P1 = PositionId(1)
_M15 = timedelta(minutes=15)


def _at(hour: int, minute: int) -> UtcTime:
    return UtcTime.from_components(2026, 1, 6, hour, minute)


class _Adding:
    """本物のランタイムの結果に、決めた `step` だけ管理要求を 1 件足す。"""

    def __init__(
        self,
        inner: StrategyRuntime,
        action: ClosePosition | SetTakeProfit,
        when: Callable[[PublicationBatch], bool],
    ) -> None:
        self._inner = inner
        self._action = action
        self._when = when

    def step(self, batch: PublicationBatch) -> RuntimeStepResult:
        result = self._inner.step(batch)
        if not self._when(batch):
            return result
        added = ManagementRequest(
            position_id=_P1,
            action=self._action,
            decision_time=batch.decision_time,
            source_output_id=OutputId(1),
        )
        # 建玉には決済か更新のどちらか 1 件だけを返す（`exit` は 1 件。D04 §11.3）。
        return replace(result, management_requests=(added,))


def _after_fill(batch: PublicationBatch) -> bool:
    """約定の通知で起動した第2回の `step`（rank 12）か。"""
    return bool(batch.runtime_events)


def _first_step_at(moment: UtcTime) -> Callable[[PublicationBatch], bool]:
    """`moment` の第1回の `step`（rank 4〜9）か。"""
    return lambda batch: (
        batch.decision_time == moment
        and not batch.runtime_events
        and not batch.admissions
        and not batch.is_run_end
    )


def _run(
    action: ClosePosition | SetTakeProfit,
    when: Callable[[PublicationBatch], bool],
    *,
    execution: tuple[Bar, ...],
    end: UtcTime,
    signal: tuple[Bar, ...] | None = None,
) -> RunOutput:
    setup = build_run(
        signal_bars=signal_bars() if signal is None else signal,
        execution_bars=execution,
        run_interval=Interval(start=DECISION_TIME, end=end),
    )
    setup.use_case._runtime = _Adding(setup.use_case._runtime, action, when)
    result = setup.use_case.run(setup.config, setup.compiled)
    assert setup.result_writer.manifest is not None
    return RunOutput(
        result=result,
        manifest=setup.result_writer.manifest,
        tables=dict(setup.trace_sink.tables),
        context=setup.context,
    )


def _with_bar(index: int, spec: tuple[str, str, str, str]) -> tuple[Bar, ...]:
    """既定の執行足（`[08:45, 09:00)` が 0 番）の 1 本だけを差し替える。"""
    made = list(execution_bars(conflict=QUIET_BAR))
    (made[index],) = bars(EXECUTION_SERIES, made[index].bar_start, _M15, [spec])
    return tuple(made)


def _strategy_close(output: RunOutput) -> tuple[AcceptedOrder, OrderEvent]:
    """戦略の決済注文（候補の始値を待つ注文）と、その終端のイベント。"""
    attempts = {
        row.attempt_id
        for row in output.rows(TraceTable.ORDER_REQUESTS)
        if isinstance(row, OrderRequest) and isinstance(row.payload, CloseRequest)
    }
    (order,) = [
        row
        for row in output.rows(TraceTable.ORDERS)
        if isinstance(row, AcceptedOrder)
        and row.attempt_id in attempts
        and isinstance(row.execution.eligibility, ScheduledOpen)
    ]
    *_, last = [
        row
        for row in output.rows(TraceTable.ORDER_EVENTS)
        if isinstance(row, OrderEvent) and row.order_id == order.order_id
    ]
    return order, last


def _late_signal() -> tuple[Bar, ...]:
    """09:00 の 1 時間足の公開を 5 分遅らせ、判断時点を執行足の途中（10:05）に作る。"""
    (late,) = bars(
        SIGNAL_SERIES,
        _at(9, 0),
        timedelta(hours=1),
        [("150.040", "150.060", "149.900", "149.950")],
    )
    return (*signal_bars(), replace(late, available_at=_at(10, 5)))


# --- 約定後の受付の候補（D06 §5.3） ---------------------------------------------------


def test_a_close_admitted_after_the_fill_waits_for_the_next_execution_open() -> None:
    """09:00 に約定した判断時点の rank 13 で受け付けた決済は、09:15 の始値で約定する。

    09:00 の始値は同じ判断時点の rank 11 で処理し終えているので、候補にならない。
    """
    output = _run(
        ClosePosition(), _after_fill, execution=execution_bars(conflict=QUIET_BAR), end=_at(12, 0)
    )

    assert output.result.status is RunStatus.COMPLETED
    order, last = _strategy_close(output)
    assert order.accepted_at.phase.name == "POST_FILL_ADMISSION"
    assert order.execution.eligibility == ScheduledOpen(
        bar_key=BarKey(series=EXECUTION_SERIES, bar_start=_at(9, 15)), open_time=_at(9, 15)
    )
    assert last.to_status is OrderStatus.FILLED
    assert (last.at.time, last.at.phase.name) == (_at(9, 15), "EXECUTION_OPEN")


def test_only_a_bar_whose_open_was_processed_is_left_out_of_the_candidates() -> None:
    """始値がまだ来ていない足は、約定後の受付でも候補に残す（D06 §5.3）。

    MT5 経路で 09:00 の分が無記録なら、09:00 の判断時点では `[09:00, 09:15)` の始値を処理して
    いない。その足が候補のままで、始値を処理し終えた後は次の足になる。
    """
    engine = _engine(_Scripted())
    _last_complete(engine)

    def candidate() -> ScheduledOpen | None:
        found, _ = engine._candidate(
            DECISION_TIME, DECISION_TIME + timedelta(minutes=20), is_entry=False, after_open=True
        )
        return found

    waiting = candidate()
    first = BarKey(series=EXECUTION_SERIES, bar_start=DECISION_TIME)
    engine._phase_execution_open(PhaseClock(engine._phases, DECISION_TIME), first)
    processed = candidate()

    assert waiting is not None and waiting.bar_key == first
    assert processed is not None and processed.open_time == _at(9, 15)


def test_a_close_whose_candidate_is_the_run_end_is_canceled_there() -> None:
    """候補が run_end と一致した決済は、受け付けて末尾で `RUN_END` の取消にする（遷移4）。"""
    output = _run(
        ClosePosition(), _after_fill, execution=execution_bars(conflict=QUIET_BAR), end=_at(9, 15)
    )

    assert output.result.status is RunStatus.COMPLETED
    _, last = _strategy_close(output)
    assert last.to_status is OrderStatus.CANCELED
    assert last.reason is not None and last.reason.code is ReasonCode.RUN_END


# --- 建玉が先に閉じた決済注文（D06 §5.1 の遷移6） ---------------------------------------


@pytest.mark.parametrize("end", [_at(9, 15), _at(12, 0)])
def test_a_waiting_close_is_canceled_when_the_stop_closes_the_position_first(
    end: UtcTime,
) -> None:
    """`[09:00, 09:15)` の安値が損切りに届いたら、待っている決済注文を rank 0 で取り消す。

    候補の始値（09:15）が run_end と一致する run でも、理由は `RUN_END` ではなく
    `POSITION_CLOSED` になる。取消は決済の約定より後の処理点に刻む。
    """
    execution = _with_bar(1, ("150.050", "150.120", "149.400", "149.450"))
    output = _run(ClosePosition(), _after_fill, execution=execution, end=end)

    assert output.result.status is RunStatus.COMPLETED
    _, last = _strategy_close(output)
    assert last.to_status is OrderStatus.CANCELED
    assert last.reason is not None and last.reason.code is ReasonCode.POSITION_CLOSED
    assert (last.at.time, last.at.phase.name) == (_at(9, 15), "EXECUTION_BAR_COMPLETE")
    closing = output.rows(TraceTable.FILLS)[-1]
    assert isinstance(closing, FillRecord)
    assert closing.processed_at.sequence < last.at.sequence
    assert output.context.ledger.pending_orders() == ()
    assert len(output.rows(TraceTable.FILLS)) == 2


@pytest.mark.parametrize("end", [_at(10, 15), _at(12, 0)])
def test_a_close_requested_inside_a_bar_is_canceled_when_that_bar_hits_the_stop(
    end: UtcTime,
) -> None:
    """公開の遅れで執行足の途中（10:05）に出た決済も、その足で損切りに届けば rank 0 で取り消す。

    今の部品（条件で手仕舞いするトレーリングストップ）でも起こりうる場面。
    """
    execution = _with_bar(5, ("150.100", "150.200", "149.400", "149.450"))
    output = _run(
        ClosePosition(),
        _first_step_at(_at(10, 5)),
        execution=execution,
        end=end,
        signal=_late_signal(),
    )

    assert output.result.status is RunStatus.COMPLETED
    order, last = _strategy_close(output)
    assert order.accepted_at.phase.name == "ADMISSION"
    assert last.reason is not None and last.reason.code is ReasonCode.POSITION_CLOSED
    assert (last.at.time, last.at.phase.name) == (_at(10, 15), "EXECUTION_BAR_COMPLETE")


def test_a_close_is_canceled_when_the_same_open_gaps_through_the_stop() -> None:
    """同じ始値で損切りの gap が先に成立したら、rank 10 の決済注文を rank 11 で取り消す。"""
    execution = _with_bar(3, ("149.300", "149.350", "149.200", "149.250"))
    output = _run(ClosePosition(), _first_step_at(_at(9, 30)), execution=execution, end=_at(12, 0))

    assert output.result.status is RunStatus.COMPLETED
    order, last = _strategy_close(output)
    assert order.accepted_at.phase.name == "ADMISSION"
    assert last.reason is not None and last.reason.code is ReasonCode.POSITION_CLOSED
    assert (last.at.time, last.at.phase.name) == (_at(9, 30), "EXECUTION_OPEN")


# --- 利確の設定の有効になる足（D06 §8.3 の区分表） ---------------------------------------


def test_a_take_profit_set_inside_a_bar_does_not_apply_to_that_bar() -> None:
    """執行足の途中（10:05）で置いた利確は、`[10:15, 10:30)` から有効になる。

    `[10:00, 10:15)` の高値 150.900 は新しい利確 150.500 を越えるが、いつ付いた高値かは
    10:05 の時点で分からない。次の足の高値 150.600 で初めて決済する。
    """
    execution = list(execution_bars(conflict=QUIET_BAR))
    execution[5:7] = bars(
        EXECUTION_SERIES,
        _at(10, 0),
        _M15,
        [
            ("150.100", "150.900", "150.050", "150.150"),
            ("150.150", "150.600", "150.100", "150.200"),
        ],
    )
    output = _run(
        SetTakeProfit(price=_price("150.500")),
        _first_step_at(_at(10, 5)),
        execution=tuple(execution),
        end=_at(12, 0),
        signal=_late_signal(),
    )

    assert output.result.status is RunStatus.COMPLETED
    order = output.rows(TraceTable.ORDERS)[-1]
    assert isinstance(order, AcceptedOrder)
    assert order.terms.cause is CloseCause.TAKE_PROFIT  # type: ignore[union-attr]
    eligibility = order.execution.eligibility
    assert isinstance(eligibility, ProtectionHit)
    assert eligibility.execution_bar_key.bar_start == _at(10, 15)


def test_the_first_take_profit_of_the_fill_applies_from_the_filled_bar() -> None:
    """約定した判断時点の最初の利確は、約定した足 `[09:00, 09:15)` の高値で決済する。

    今の部品が利確を置くのはこの場面だけである（`fixed_rr_take_profit`）。
    """
    execution = _with_bar(1, ("150.050", "151.300", "150.020", "150.100"))
    output = _run(
        SetTakeProfit(price=_price("151.000")), _after_fill, execution=execution, end=_at(12, 0)
    )

    order = output.rows(TraceTable.ORDERS)[-1]
    assert isinstance(order, AcceptedOrder)
    eligibility = order.execution.eligibility
    assert isinstance(eligibility, ProtectionHit)
    assert eligibility.execution_bar_key.bar_start == _at(9, 0)
    assert order.terms.cause is CloseCause.TAKE_PROFIT  # type: ignore[union-attr]


def _take_profit(price: str) -> ManagementRequest:
    return ManagementRequest(
        position_id=_P1,
        action=SetTakeProfit(price=_price(price)),
        decision_time=DECISION_TIME,
        source_output_id=OutputId(7),
    )


def test_replacing_a_take_profit_at_the_fill_decision_applies_from_the_next_bar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """約定と同じ判断時点でも、利確がもう置かれていれば区分表の「それ以降の更新」になる。

    「次の執行足」の答えを 09:15 に差し替え、2 件目がその答えを使うことだけを見る。
    """
    engine = _engine(_Scripted())
    _last_complete(engine)
    _apply(engine, _take_profit("151.000"))
    first = _position(engine).protection
    following = BarKey(series=EXECUTION_SERIES, bar_start=_at(9, 15))
    monkeypatch.setattr(engine, "_first_candidate_key", lambda moment: following)
    _apply(engine, _take_profit("151.200"))
    second = _position(engine).protection

    assert first.effective_from.bar_start == DECISION_TIME
    assert second.effective_from.bar_start == _at(9, 15)
    assert second.take_profit == _price("151.200")


def test_a_take_profit_without_a_following_bar_is_recorded_as_not_applied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """次の執行足が予定に無ければ、損切りの更新と同じく適用せず `DATA_ERROR` で残す。"""
    engine = _engine(_Scripted())
    _apply(engine, _take_profit("151.000"))
    monkeypatch.setattr(engine, "_first_candidate_key", lambda moment: None)
    *_, application = _apply(engine, _take_profit("151.200"))

    assert isinstance(application, ManagementApplication)
    assert application.applied is False
    assert application.reason is not None
    assert application.reason.code is ReasonCode.DATA_ERROR
    assert _position(engine).protection.take_profit == _price("151.000")
    assert all(
        isinstance(row, CompositeRow) for row in engine.rows[TraceTable.MANAGEMENT_APPLICATIONS]
    )
