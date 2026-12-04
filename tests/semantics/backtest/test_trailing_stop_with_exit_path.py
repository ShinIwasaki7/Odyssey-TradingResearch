"""条件で手仕舞いするトレーリングストップの、ランタイムとエンジンを通す経路（D36 §7 の 13）。

足の確定で全数量決済（`ClosePosition`）を返す部品は `trailing_stop_with_exit` が初めてである
（D36 §2 の事実 15）。基盤には経路があるが本物の戦略で使った前例が無いので、人工データの run で
次を確かめる。

1. 保有を続ける条件が成り立つ 1 時間足の確定では、損切りの更新（`UpdateStop`）が出て、受付
   （rank 10）の直前に建玉へ適用される（既存の `trailing_stop` と同じ経路）。
2. 条件が崩れた 1 時間足の確定では全数量決済が出て、同じ判断時点の受付で決済の注文になり、
   次の執行足の始値で約定する（D06 §4.2 の手順 6・§6.2）。
3. 手仕舞う回は、損切りを引き上げられる水準があっても損切りの更新を出さない（手仕舞いが優先）。
4. 損切りの水準は ATR バッファ（`buffered_level`）が作り、手計算の値（10 進数・丸めなし）で
   部品から出る。

戦略は検証戦略 A（T01 §1.3）の入る側をそのまま使い、決済の役割だけを差し替える。4 時間足の
通しと D36 の最初のカードの配線での確かめは実装 PR 4 の範囲（D36 §9）。

**値はすべて人工**（D36 §7）。1 時間足（評価系列）と 15 分足（執行系列）は別々の入力として
与える（T01 と同じ。同じ時刻の終値が一致する保証は無い）。

手計算（1 時間足。先頭の 20 本は 149.505 / 150.000 / 149.500 / 149.505）:

| 足（開始） | 始値 | 高値 | 安値 | 終値 | 真の値幅 |
|---|---|---|---|---|---|
| 08:00 | 149.900 | 150.100 | 149.800 | 150.040 | 0.595 |
| 09:00 | 150.040 | 150.300 | 149.900 | 150.250 | 0.400 |
| 10:00 | 150.250 | 150.260 | 149.945 | 149.950 | 0.315 |

- 09:00 の確定（08:00 の足）: 終値 150.040 が直近 20 本の高値の最大 150.000 を上抜けて買い。
  最初の損切りは直近 20 本の安値の最小 149.500。15 分足 `[09:00, 09:15)` の始値で約定。
- 10:00 の確定: ATR（周期 2・窓 4 本）= ((0.500 + 0.595) / 2 + 0.400) / 2 = 0.47375。
  追従の水準 = 149.900 − 0.47375 × 0.5 = 149.663125（丸めない）。保有を続ける条件
  （終値 150.250 > 直近 2 本の終値の最小 149.505）は成り立つので、損切りを 149.663125 に
  引き上げる要求が出る（受付で刻みに丸めて 149.663）。
- 11:00 の確定: ATR = ((0.595 + 0.400) / 2 + 0.315) / 2 = 0.40625。追従の水準 =
  149.945 − 0.203125 = 149.741875 は今の損切り 149.663 より高いが、保有を続ける条件
  （終値 149.950 > 直近 2 本の終値の最小 150.040）が成り立たないので、全数量決済だけが出る。
  15 分足 `[11:00, 11:15)` の始値で約定する。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from odyssey_fx.backtest.trace.recorder import CompositeRow, TraceTable, flatten_row
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.money import decimal_from_str
from odyssey_fx.common.time import UtcTime
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.strategy.catalog.conditions import compare
from odyssey_fx.strategy.catalog.exits import trailing_exit
from odyssey_fx.strategy.catalog.features import atr, buffered_level, extreme
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.compiler.compiled import CompileFailed, CompileRejection, CompileSucceeded
from odyssey_fx.strategy.compiler.validate import compile_strategy
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.digest import contract_ref_for
from odyssey_fx.strategy.declarations.evaluation import EvaluationSchedule, OnBarClose
from odyssey_fx.strategy.declarations.instance import ComponentInstance
from odyssey_fx.strategy.declarations.refs import (
    MarketDataField,
    MarketDataRef,
    OutputRef,
    RuntimeInputRef,
    RuntimeTarget,
)
from odyssey_fx.strategy.declarations.specs import (
    FloatValue,
    InputBinding,
    IntValue,
    ParameterValue,
    StrValue,
)
from odyssey_fx.strategy.records.payloads import ClosePosition, UpdateStop
from odyssey_fx.strategy.records.records import Observation, OutputRecord
from odyssey_fx.strategy.runtime.requests import ManagementRequest
from tests.fixtures.backtest.harness import RunOutput, bars, run_backtest
from tests.fixtures.backtest.paths import QUIET_BAR, RUN_INTERVAL, execution_bars
from tests.fixtures.backtest.paths import signal_bars as strategy_a_signal_bars
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES, TIMEFRAMES, strategy_a
from tests.fixtures.synthetic.market import _price, _t

#: 追従の水準の倍率（ATR の何倍だけ下にずらすか）。
MULTIPLIER: ParameterValue = FloatValue(0.5)

#: 追従の水準をずらす向き。
BELOW: ParameterValue = StrValue("BELOW")


def _on_h1_close() -> EvaluationSchedule:
    return EvaluationSchedule(triggers=(OnBarClose("h1", SIGNAL_SERIES),))


def _market(field: MarketDataField) -> InputBinding:
    return InputBinding(sources=(MarketDataRef(SIGNAL_SERIES, field),))


def _output(instance_id: str, name: str) -> InputBinding:
    return InputBinding(sources=(OutputRef(instance_id, name),))


def exit_strategy(
    *,
    multiplier: ParameterValue = MULTIPLIER,
    side: ParameterValue = BELOW,
) -> StrategyDefinition:
    """検証戦略 A の決済の役割を、条件で手仕舞いするトレーリングストップに差し替えた宣言。

    | 使用箇所 | 部品 | 中身 |
    |---|---|---|
    | `h1_atr` | 平均の値幅 | 周期 2・窓 4 本 |
    | `trail_level` | ATR バッファ | 1 時間足の安値 − ATR × 倍率 |
    | `hold_floor` | 高値・安値の抽出（最小） | 直近 2 本の終値の最小（今の足を除く） |
    | `hold` | 価格の比較 | 終値 > `hold_floor` |
    | `exit` | 条件で手仕舞いするトレーリングストップ | 建玉・`trail_level`・`hold` |
    """
    base = strategy_a()
    added = (
        ComponentInstance(
            instance_id="h1_atr",
            contract_ref=contract_ref_for(atr.CONTRACT),
            inputs={
                "highs": _market(MarketDataField.HIGH),
                "lows": _market(MarketDataField.LOW),
                "closes": _market(MarketDataField.CLOSE),
            },
            parameters={"period": IntValue(2), "window_bars": IntValue(4)},
            evaluation=_on_h1_close(),
        ),
        ComponentInstance(
            instance_id="trail_level",
            contract_ref=contract_ref_for(buffered_level.CONTRACT),
            inputs={
                "level": _market(MarketDataField.LOW),
                "offset": _output("h1_atr", "value"),
            },
            parameters={"multiplier": multiplier, "side": side},
            evaluation=_on_h1_close(),
        ),
        ComponentInstance(
            instance_id="hold_floor",
            contract_ref=contract_ref_for(extreme.CONTRACT),
            inputs={"prices": _market(MarketDataField.CLOSE)},
            parameters={"lookback": IntValue(2), "mode": StrValue("MIN")},
            evaluation=_on_h1_close(),
        ),
        ComponentInstance(
            instance_id="hold",
            contract_ref=contract_ref_for(compare.CONTRACT),
            inputs={
                "left": _market(MarketDataField.CLOSE),
                "right": _output("hold_floor", "level"),
            },
            parameters={"operator": StrValue("GT")},
            evaluation=_on_h1_close(),
        ),
        ComponentInstance(
            instance_id="exit",
            contract_ref=contract_ref_for(trailing_exit.CONTRACT),
            inputs={
                "position": InputBinding(sources=(RuntimeInputRef(RuntimeTarget.POSITION),)),
                "level": _output("trail_level", "level"),
                "hold": _output("hold", "condition"),
            },
            parameters={},
            evaluation=_on_h1_close(),
        ),
    )
    kept = tuple(item for item in base.components if item.instance_id != "take_profit")
    return StrategyDefinition(
        strategy_id="trailing_exit_path",
        version=1,
        components=(*kept, *added),
        market_state=base.market_state,
        trigger=base.trigger,
        execution_filter=base.execution_filter,
        order=base.order,
        protection=base.protection,
        exit=OutputRef("exit", "action"),
        entry_policy=base.entry_policy,
        opportunity_validity=base.opportunity_validity,
        opportunity_concurrency=base.opportunity_concurrency,
    )


def _signal_bars(last_close: str = "149.950") -> tuple[Bar, ...]:
    """T01 の 21 本（窓 20 本＋突破した足）に、建玉を持っている間の 1 時間足 2 本を足す。

    `last_close` は 10:00 の足の終値。既定の 149.950 は保有を続ける条件を崩し、150.100 は
    崩さない（直近 2 本の終値の最小 150.040 との比較）。真の値幅はどちらも 0.315。
    """
    after_entry = bars(
        SIGNAL_SERIES,
        UtcTime.from_components(2026, 1, 6, 9, 0),
        timedelta(hours=1),
        [
            ("150.040", "150.300", "149.900", "150.250"),
            ("150.250", "150.260", "149.945", last_close),
        ],
    )
    return (*strategy_a_signal_bars(), *after_entry)


def _run(last_close: str) -> RunOutput:
    return run_backtest(
        signal_bars=_signal_bars(last_close),
        execution_bars=execution_bars(conflict=QUIET_BAR),
        run_interval=RUN_INTERVAL,
        definition=exit_strategy(),
    )


@pytest.fixture(scope="module")
def run() -> RunOutput:
    """11:00 の確定で保有を続ける条件が崩れる run。"""
    return _run("149.950")


@pytest.fixture(scope="module")
def held() -> RunOutput:
    """同じ入力で、11:00 の確定でも条件が成り立ったままの run（比べる相手）。"""
    return _run("150.100")


def _outputs(run: RunOutput, instance_id: str, decision_time: str) -> list[object]:
    """使用箇所がその判断時点に出した出力の中身（値の出力は観測を外す）。"""
    found: list[object] = []
    for record in run.rows(TraceTable.OUTPUTS):
        if not isinstance(record, OutputRecord):
            continue
        if record.producer.instance_id != instance_id or record.decision_time != _t(decision_time):
            continue
        payload = record.payload
        found.append(payload.value if isinstance(payload, Observation) else payload)
    return found


def _management(run: RunOutput) -> list[ManagementRequest]:
    found: list[ManagementRequest] = []
    for row in run.rows(TraceTable.MANAGEMENT_APPLICATIONS):
        assert isinstance(row, CompositeRow)
        assert isinstance(row.primary, ManagementRequest)
        found.append(row.primary)
    return found


# --- コンパイル（D36 §7 の 8） ------------------------------------------------------


def test_the_exit_strategy_compiles() -> None:
    outcome = compile_strategy(exit_strategy(), INITIAL_CATALOG, TIMEFRAMES)
    assert isinstance(outcome, CompileSucceeded), outcome


@pytest.mark.parametrize(
    ("label", "overrides"),
    [
        ("multiplier zero", {"multiplier": FloatValue(0.0)}),
        ("multiplier above ten", {"multiplier": FloatValue(10.5)}),
        ("multiplier negative", {"multiplier": FloatValue(-1.0)}),
        ("unknown side", {"side": StrValue("LEFT")}),
    ],
)
def test_the_compiler_rejects_parameters_outside_the_buffer_contract(
    label: str, overrides: dict[str, ParameterValue]
) -> None:
    """D36 仮置き 8: 倍率は 0 より大きく 10 以下。向きは BELOW か ABOVE だけ。"""
    outcome = compile_strategy(exit_strategy(**overrides), INITIAL_CATALOG, TIMEFRAMES)
    assert isinstance(outcome, CompileFailed), label
    assert [error.rejection for error in outcome.errors] == [CompileRejection.PARAMETER_INVALID]


def test_the_multiplier_ten_is_accepted() -> None:
    """上限の 10 は含む。"""
    outcome = compile_strategy(
        exit_strategy(multiplier=FloatValue(10.0)), INITIAL_CATALOG, TIMEFRAMES
    )
    assert isinstance(outcome, CompileSucceeded), outcome


# --- ランタイムとエンジンを通す経路（D36 §7 の 13） ---------------------------------


def test_the_run_completes(run: RunOutput) -> None:
    assert run.result.status is RunStatus.COMPLETED


def test_the_buffer_outputs_the_hand_computed_levels_without_rounding(run: RunOutput) -> None:
    """D36 §4.7・仮置き 10: 10 進数で計算し、価格の刻みに丸めない。"""
    assert _outputs(run, "trail_level", "2026-01-06T10:00:00Z") == [_price("149.663125")]
    assert _outputs(run, "trail_level", "2026-01-06T11:00:00Z") == [_price("149.741875")]


def test_the_stop_is_raised_while_the_hold_condition_stays_true(run: RunOutput) -> None:
    """条件が成り立つ間は既存の `trailing_stop` と同じ更新を出し、受付の直前に適用される。"""
    assert _outputs(run, "exit", "2026-01-06T10:00:00Z") == [
        UpdateStop(stop_loss=_price("149.663125"))
    ]
    update = _management(run)[0]
    assert update.action == UpdateStop(stop_loss=_price("149.663125"))
    assert update.decision_time == _t("2026-01-06T10:00:00Z")
    (row, *_) = run.rows(TraceTable.MANAGEMENT_APPLICATIONS)
    columns = flatten_row(row)
    assert columns["application_applied"] is True
    assert columns["application_at_phase"] == "ADMISSION"
    assert decimal_from_str(str(columns["application_rounded_stop_loss"])) == decimal_from_str(
        "149.663"
    )


def _exit_output_id(run: RunOutput, decision_time: str) -> str:
    (record,) = [
        record
        for record in run.rows(TraceTable.OUTPUTS)
        if isinstance(record, OutputRecord)
        and record.producer.instance_id == "exit"
        and record.decision_time == _t(decision_time)
    ]
    return str(flatten_row(record)["output_id"])


def test_the_broken_condition_closes_the_whole_position_without_a_stop_update(
    run: RunOutput,
) -> None:
    """条件が崩れた足の確定では全数量決済だけを出す（引き上げられる水準 149.741875 があっても）。

    損切りの更新の適用の記録（表12）は 10:00 の 1 行だけで、11:00 の更新は作られない。
    """
    assert _outputs(run, "exit", "2026-01-06T11:00:00Z") == [ClosePosition()]
    actions = [(request.decision_time, request.action) for request in _management(run)]
    assert actions == [(_t("2026-01-06T10:00:00Z"), UpdateStop(stop_loss=_price("149.663125")))]


def test_the_close_is_admitted_at_the_same_decision_and_fills_at_the_next_open(
    run: RunOutput,
) -> None:
    """D06 §4.2 の手順 6・§6.2: 同じ判断時点の受付（rank 10）で注文になり、次の執行足の始値で約定。

    15 分足 `[11:00, 11:15)` の始値 150.600 から決済の滑り 0.01 を引いた 150.590 で約定する。
    """
    assert run.manifest.phases.by_name("ADMISSION").rank == 10
    requests = [flatten_row(row) for row in run.rows(TraceTable.ORDER_REQUESTS)]
    close_requests = [row for row in requests if row["payload_kind"] == "CLOSE_REQUEST"]
    assert len(close_requests) == 1, requests
    (close_request,) = close_requests
    assert close_request["created_at_time"] == "2026-01-06T11:00:00Z"
    assert close_request["created_at_phase"] == "ADMISSION"
    assert close_request["payload_cause"] == "STRATEGY_EXIT"
    assert close_request["payload_source_output_id"] == _exit_output_id(run, "2026-01-06T11:00:00Z")

    orders = [flatten_row(row) for row in run.rows(TraceTable.ORDERS)]
    (close_order,) = [row for row in orders if row["terms_kind"] == "CLOSE_TERMS"]
    assert close_order["accepted_at_time"] == "2026-01-06T11:00:00Z"
    assert close_order["execution_eligibility_open_time"] == "2026-01-06T11:00:00Z"

    (entry_fill, exit_fill) = [flatten_row(row) for row in run.rows(TraceTable.FILLS)]
    assert entry_fill["processed_at_time"] == "2026-01-06T09:00:00Z"
    assert exit_fill["order_id"] == close_order["order_id"]
    assert exit_fill["processed_at_time"] == "2026-01-06T11:00:00Z"
    assert exit_fill["processed_at_phase"] == "EXECUTION_OPEN"
    assert decimal_from_str(str(exit_fill["price"])) == decimal_from_str("150.590")

    (position,) = [flatten_row(row) for row in run.rows(TraceTable.POSITIONS)]
    assert position["status"] == "CLOSED"
    assert position["close_fill_id"] == exit_fill["fill_id"]
    assert decimal_from_str(str(position["protection_stop_loss"])) == decimal_from_str("149.663")
    assert run.result.trade_count == 1


def test_the_same_bar_raises_the_stop_when_the_condition_still_holds(held: RunOutput) -> None:
    """比べる相手: 条件が成り立てば、11:00 は手仕舞わずに 149.741875 まで引き上げる。

    条件だけが違う 2 つの run で、11:00 の出力が「全数量決済」と「損切りの更新」に分かれる。
    """
    assert held.result.status is RunStatus.COMPLETED
    assert _outputs(held, "exit", "2026-01-06T11:00:00Z") == [
        UpdateStop(stop_loss=_price("149.741875"))
    ]
    actions = [(request.decision_time, request.action) for request in _management(held)]
    assert actions == [
        (_t("2026-01-06T10:00:00Z"), UpdateStop(stop_loss=_price("149.663125"))),
        (_t("2026-01-06T11:00:00Z"), UpdateStop(stop_loss=_price("149.741875"))),
    ]
    requests = [flatten_row(row) for row in held.rows(TraceTable.ORDER_REQUESTS)]
    assert [row["payload_kind"] for row in requests] == ["ENTRY_REQUEST"]
