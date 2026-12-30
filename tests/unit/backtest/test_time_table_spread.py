"""時刻で変わる幅（幅の表）をエンジンが使うテスト（D50 第4.3節・第7.1節の 2・3。実装 PR 3）。

表の値・価格はすべてテストのための人工の値で、実際のスプレッドではない（架空の通貨の値ではなく
USDJPY の名前を使うが、値は作り話）。研究期間の中の 2023-01（冬時間。NY = UTC−5）の足で実行する。

確かめること:

- すべてのマスが同じ値の表の run は、その値の固定の幅の run と、取引・損益・費用が一致する
  （第7.1節の 2 (c)。記録の形で違うのは run の識別子だけ）。
- 約定の分のマスだけ広い表では、その約定の価格と幅の費用だけが変わる（第7.1節の 3）。
- 実行前の能力検査 (1)〜(4) で、表が無い・読めない・期間の外・マスに値が無い・足がマスを
  またぐ run を実行不可にする（固定の幅に落とさない）。
- 固定の幅の run の識別子と run manifest は変わらない（表の版の参照が無いときは材料から除く）。
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from odyssey_fx.backtest.domain.fills import CostKind, FillRecord
from odyssey_fx.backtest.domain.policies import (
    CostModel,
    FixedSpread,
    RunConfig,
    TimeTableSpread,
)
from odyssey_fx.backtest.execution.spread import RunSpread
from odyssey_fx.backtest.trace.manifest import config_mapping
from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price, PriceOffset
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.trading_slot import kind_of, trading_slot_of
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.spread_table import (
    KIND_SETS,
    SLOTS_PER_DAY,
    SpreadCell,
    SpreadTable,
    SpreadTableRef,
    SpreadTableUnavailable,
    SymbolPartition,
)
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.refs import MarketDataField, MarketDataRef
from odyssey_fx.strategy.declarations.specs import InputBinding, StrValue
from tests.fixtures.backtest.harness import (
    CALENDAR,
    COST_MODEL,
    EXECUTION_SERIES,
    RunOutput,
    bars,
    build_run,
    flatten_all,
    run_backtest,
)
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES, strategy_a

_FIFTEEN = timedelta(minutes=15)
_FIXED = Decimal("0.02")  # 既定の費用モデルの固定の幅（人工の値）
_REF = SpreadTableRef(version_id="a" * 64, research_part_digest="b" * 64)

# 人工の 4 本値（検証戦略 A の買いの経路。`test_swap_accrual.py` と同じ形）。
_REFERENCE = ("150.040", "150.060", "150.040", "150.040")
_ENTRY = ("150.050", "150.120", "150.020", "150.100")
_QUIET = ("150.100", "150.200", "150.050", "150.150")
_TAKE_PROFIT = ("151.000", "151.300", "151.000", "151.200")

#: 2023-01-10 は火曜。09:00 UTC = 04:00 NY（月曜 17:00 に始まる取引日の番号 44）。
DECISION = UtcTime.from_components(2023, 1, 10, 9)
END = UtcTime.from_components(2023, 1, 10, 12)


def _signal(decision: UtcTime) -> tuple[Bar, ...]:
    """判断時刻に終わる 1 時間足 21 本（20 本の窓 ＋ 突破した足）。"""
    specs = [("149.505", "150.000", "149.500", "149.505")] * 20
    specs.append(("149.900", "150.100", "149.800", "150.040"))
    return bars(SIGNAL_SERIES, decision - timedelta(hours=21), timedelta(hours=1), specs)


def _execution(
    decision: UtcTime, end: UtcTime, *, take_profit_at: UtcTime | None = None
) -> tuple[Bar, ...]:
    made: list[Bar] = []
    start = decision - _FIFTEEN
    moment = start
    while moment < end:
        if moment == start:
            spec = _REFERENCE
        elif moment == decision:
            spec = _ENTRY
        elif moment == take_profit_at:
            spec = _TAKE_PROFIT
        else:
            spec = _QUIET
        made.extend(bars(EXECUTION_SERIES, moment, _FIFTEEN, [spec]))
        moment = moment + _FIFTEEN
    return tuple(made)


def _table(
    values: dict[tuple[str, int], str] | None = None,
    *,
    symbol: str = "USDJPY",
    skip: tuple[tuple[str, int], ...] = (),
    ref: SpreadTableRef = _REF,
) -> SpreadTable:
    """全期間 1 つ × 曜日の種類 3 つの人工の表（既定はどのマスも固定の幅と同じ値）。"""
    cells = {
        (symbol, "all", kind, slot): SpreadCell(
            value=Decimal((values or {}).get((kind, slot), str(_FIXED))),
            tick_days=1,
            column_days=0,
            both_days=0,
        )
        for kind in KIND_SETS["3"]
        for slot in range(SLOTS_PER_DAY)
        if (kind, slot) not in skip
    }
    return SpreadTable(ref=ref, partitions={symbol: SymbolPartition("all", "3")}, cells=cells)


def _cell_of(moment: UtcTime) -> tuple[str, int]:
    slot = trading_slot_of(moment)
    kind = kind_of("3", slot)
    assert kind is not None
    return kind, slot.slot


def _run(table: SpreadTable | SpreadTableUnavailable | None, **extra: object) -> RunOutput:
    return run_backtest(
        signal_bars=_signal(DECISION),
        execution_bars=_execution(DECISION, END, **extra),  # type: ignore[arg-type]
        run_interval=Interval(start=DECISION, end=END),
        spread_table=table,
    )


def _without_run_id(output: RunOutput) -> str:
    text = json.dumps(flatten_all(output), default=str, sort_keys=True)
    return text.replace(str(output.result.run_id), "<run>")


def _entry_fill(output: RunOutput) -> FillRecord:
    fills = output.tables[TraceTable.FILLS]
    assert fills
    fill = fills[0]
    assert isinstance(fill, FillRecord)
    return fill


# --- 一致と差 -----------------------------------------------------------------------------------


def test_a_flat_table_matches_the_fixed_spread_run() -> None:
    fixed = _run(None, take_profit_at=DECISION + 2 * _FIFTEEN)
    flat = _run(_table(), take_profit_at=DECISION + 2 * _FIFTEEN)
    assert fixed.result.status is RunStatus.COMPLETED
    assert flat.result.status is RunStatus.COMPLETED
    assert fixed.result.trade_count == flat.result.trade_count == 1
    assert fixed.result.summaries == flat.result.summaries
    # 記録の行は、run の識別子を除いてすべて同じ（取引・損益・費用・根拠の記録）。
    assert _without_run_id(fixed) == _without_run_id(flat)
    assert fixed.result.run_id != flat.result.run_id
    # 表で幅を付けた約定の件数（軽い確認 問い 8）: 買いの入場の 1 件（利確の決済は幅を通さない）。
    assert fixed.result.spread_table_fill_count is None
    assert flat.result.spread_table_fill_count == 1


def test_only_the_entry_cell_changes_the_entry_price_and_its_spread_cost() -> None:
    entry_cell = _cell_of(DECISION)
    assert entry_cell == ("middle", 44)
    fixed = _run(None)
    wide = _run(_table({entry_cell: "0.04"}))
    assert wide.result.status is RunStatus.COMPLETED
    fixed_fill, wide_fill = _entry_fill(fixed), _entry_fill(wide)
    # 買いの約定は始値 ＋ 幅 ＋ 滑り（150.050 ＋ 0.02 ＋ 0.01 と 150.050 ＋ 0.04 ＋ 0.01）。
    assert fixed_fill.price == Price(Decimal("150.080"))
    assert wide_fill.price == Price(Decimal("150.100"))
    assert fixed_fill.quantity == wide_fill.quantity
    quantity = wide_fill.quantity.units

    def spread_cost(fill: FillRecord) -> Decimal:
        return next(
            entry.native.amount for entry in fill.costs if entry.kind is CostKind.SPREAD_IN_PRICE
        )

    assert spread_cost(fixed_fill) == _FIXED * quantity
    assert spread_cost(wide_fill) == Decimal("0.04") * quantity


def test_the_reference_quote_uses_the_cell_of_its_bar() -> None:
    # 参照価格の足（08:45〜09:00 UTC）のマスだけ広い表。受付の参照価格の ask が広がり、約定の分の
    # マス（09:00）は固定の幅と同じなので、約定の価格は変わらない。
    reference_cell = _cell_of(DECISION - _FIFTEEN)
    assert reference_cell == ("middle", 43)
    fixed = _run(None)
    wide = _run(_table({reference_cell: "0.03"}))
    assert _entry_fill(wide).price == _entry_fill(fixed).price
    assert _without_run_id(fixed) != _without_run_id(wide)


# --- 実行前の能力検査（第4.3節の (1)〜(4)） --------------------------------------------------


def _diagnostics(output: RunOutput) -> tuple[str, ...]:
    report = output.manifest.capability_report
    assert not report.runnable
    assert output.result.status is RunStatus.FAILED_CAPABILITY
    return report.diagnostics


def test_a_table_without_the_symbol_is_not_runnable() -> None:
    reasons = _diagnostics(_run(_table(symbol="EURUSD")))
    assert any("no partition for USDJPY" in reason for reason in reasons)


def test_an_unreadable_table_is_not_runnable() -> None:
    output = _run(SpreadTableUnavailable(ref=_REF, cause="not approved"))
    reasons = _diagnostics(output)
    assert any("cannot be read: not approved" in reason for reason in reasons)
    # 表を使う run なので、件数の欄は「無し」ではなく 0（固定の幅の run と区別する。Codex 2 巡目）。
    assert output.result.spread_table_fill_count == 0


def test_a_table_run_stopped_by_the_capability_check_keeps_a_zero_fill_count() -> None:
    output = _run(_table(skip=(("middle", 45),)))
    assert output.result.status is RunStatus.FAILED_CAPABILITY
    assert output.result.spread_table_fill_count == 0
    assert _run(None).result.spread_table_fill_count is None


def test_a_missing_cell_is_not_runnable_and_no_value_is_written() -> None:
    reasons = _diagnostics(_run(_table({("middle", 44): "0.777"}, skip=(("middle", 45),))))
    assert any("have no value" in reason and "(4)" in reason for reason in reasons)
    assert not any("0.777" in reason for reason in reasons)


def test_a_run_outside_the_periods_of_the_table_is_not_runnable() -> None:
    # 研究期間（UTC の 2017-01-01〜2024-01-01）の外の run。
    decision = UtcTime.from_components(2026, 1, 6, 9)
    output = run_backtest(
        signal_bars=_signal(decision),
        execution_bars=_execution(decision, decision + timedelta(hours=3)),
        run_interval=Interval(start=decision, end=decision + timedelta(hours=3)),
        spread_table=_table(),
    )
    reasons = _diagnostics(output)
    assert any("outside the periods" in reason for reason in reasons)


def test_a_bar_that_straddles_a_cell_is_not_runnable() -> None:
    execution = list(_execution(DECISION, END))
    # 30 分の長さの足（マスを 2 つまたぐ）を 1 本混ぜる。
    last = execution.pop()
    execution.extend(bars(EXECUTION_SERIES, last.bar_start, timedelta(minutes=30), [_QUIET]))
    output = run_backtest(
        signal_bars=_signal(DECISION),
        execution_bars=execution,
        run_interval=Interval(start=DECISION, end=END),
        spread_table=_table(),
    )
    reasons = _diagnostics(output)
    assert any("straddle" in reason and "(3)" in reason for reason in reasons)


def test_the_calendar_open_minutes_need_cells_even_without_bars() -> None:
    # 足の無い開場の時間（11:00〜12:00 UTC）のマスも値が要る。
    execution = tuple(
        bar for bar in _execution(DECISION, END) if bar.bar_start < END - 4 * _FIFTEEN
    )
    hole = _cell_of(END - _FIFTEEN)
    output = run_backtest(
        signal_bars=_signal(DECISION),
        execution_bars=execution,
        run_interval=Interval(start=DECISION, end=END),
        spread_table=_table(skip=(hole,)),
    )
    reasons = _diagnostics(output)
    assert any("have no value" in reason for reason in reasons)
    assert CALENDAR.is_open(END - _FIFTEEN)


# --- 組み立ての決まりと識別子 ---------------------------------------------------------------


def test_the_fixed_spread_run_config_has_no_spread_table_key() -> None:
    setup = build_run(
        signal_bars=_signal(DECISION),
        execution_bars=_execution(DECISION, END),
        run_interval=Interval(start=DECISION, end=END),
    )
    assert "spread_table_ref" not in config_mapping(setup.config)
    table_setup = build_run(
        signal_bars=_signal(DECISION),
        execution_bars=_execution(DECISION, END),
        run_interval=Interval(start=DECISION, end=END),
        spread_table=_table(),
    )
    assert config_mapping(table_setup.config)["spread_table_ref"] == _REF


def test_a_table_for_a_fixed_spread_run_or_another_version_is_an_assembly_error() -> None:
    setup = build_run(
        signal_bars=_signal(DECISION),
        execution_bars=_execution(DECISION, END),
        run_interval=Interval(start=DECISION, end=END),
        spread_table=_table(),
    )
    other = RunConfig(
        **{
            **{name: getattr(setup.config, name) for name in setup.config.__slots__},
            "spread_table_ref": SpreadTableRef(version_id="c" * 64, research_part_digest="b" * 64),
        }
    )
    with pytest.raises(KernelValueError, match="time-table spread"):
        setup.use_case.run(other, setup.compiled)


def test_run_spread_keeps_the_fixed_cost_model_itself() -> None:
    spread = RunSpread(COST_MODEL)
    assert spread.cost_at(DECISION) is COST_MODEL
    assert spread.at(DECISION) is COST_MODEL.spread_model
    assert not spread.uses_table


def test_run_spread_reads_the_cell_of_the_moment() -> None:
    model = CostModel(
        commission_per_unit=COST_MODEL.commission_per_unit,
        entry_slippage=COST_MODEL.entry_slippage,
        close_slippage=COST_MODEL.close_slippage,
        spread_model=TimeTableSpread(ref=_REF),
    )
    spread = RunSpread(model, _table({("middle", 44): "0.05"}), "USDJPY")
    assert spread.at(DECISION) == FixedSpread(offset=PriceOffset(Decimal("0.05")))
    assert spread.at(DECISION + timedelta(minutes=14)) == spread.at(DECISION)
    assert spread.at(DECISION + _FIFTEEN) == FixedSpread(offset=PriceOffset(_FIXED))
    with pytest.raises(KernelValueError, match="resolved"):
        model.fixed_spread()
    with pytest.raises(KernelValueError):
        RunSpread(
            model,
            _table(ref=SpreadTableRef(version_id="d" * 64, research_part_digest="b" * 64)),
            "USDJPY",
        )
    with pytest.raises(KernelValueError):
        RunSpread(COST_MODEL, _table(), "USDJPY")


# --- 売りの建玉の損切りは ask で判定する（第4.3節の保護水準の到達判定） ------------------------


def _short_strategy() -> StrategyDefinition:
    """検証戦略 A を売りにした宣言（窓の安値を下抜けて売り、窓の高値に損切り）。"""
    base = strategy_a(signal_series=SIGNAL_SERIES)
    components = []
    for instance in base.components:
        if instance.instance_id == "breakout_level":
            instance = replace(
                instance,
                inputs={
                    "prices": InputBinding(
                        sources=(MarketDataRef(SIGNAL_SERIES, MarketDataField.LOW),)
                    )
                },
                parameters={**instance.parameters, "mode": StrValue("MIN")},
            )
        elif instance.instance_id == "stop_level":
            instance = replace(
                instance,
                inputs={
                    "prices": InputBinding(
                        sources=(MarketDataRef(SIGNAL_SERIES, MarketDataField.HIGH),)
                    )
                },
                parameters={**instance.parameters, "mode": StrValue("MAX")},
            )
        elif instance.instance_id == "entry_trigger":
            instance = replace(
                instance, parameters={**instance.parameters, "direction": StrValue("SHORT")}
            )
        components.append(instance)
    return replace(base, components=tuple(components))


def _short_run(table: SpreadTable | None, near_stop_at: UtcTime) -> RunOutput:
    signal = [("150.495", "150.500", "150.000", "150.495")] * 20
    signal.append(("150.100", "150.200", "149.900", "149.960"))
    execution: list[Bar] = []
    moment = DECISION - _FIFTEEN
    while moment < END:
        if moment == DECISION - _FIFTEEN:
            spec = ("149.960", "149.980", "149.940", "149.960")
        elif moment == DECISION:
            spec = ("149.950", "149.980", "149.900", "149.920")
        elif moment == near_stop_at:
            # bid の高値は窓の高値（損切り）に届かないが、幅を足した ask は広いマスでだけ届く。
            spec = ("149.950", "150.470", "149.900", "149.950")
        else:
            spec = ("149.900", "149.950", "149.850", "149.900")
        execution.extend(bars(EXECUTION_SERIES, moment, _FIFTEEN, [spec]))
        moment = moment + _FIFTEEN
    return run_backtest(
        signal_bars=bars(SIGNAL_SERIES, DECISION - timedelta(hours=21), timedelta(hours=1), signal),
        execution_bars=execution,
        run_interval=Interval(start=DECISION, end=END),
        definition=_short_strategy(),
        spread_table=table,
    )


def test_a_wide_cell_lets_the_ask_reach_the_stop_of_a_short_position() -> None:
    near = DECISION + 2 * _FIFTEEN
    flat = _short_run(_table(), near)
    wide = _short_run(_table({_cell_of(near): "0.05"}), near)
    assert flat.result.status is RunStatus.COMPLETED
    assert wide.result.status is RunStatus.COMPLETED
    # 固定の幅と同じマスでは ask（150.490）は損切りに届かず、建玉は区間の終わりまで残る。
    assert flat.result.trade_count == 0
    # 広いマス（ask 150.520）では、その足で損切りに届いて決済される。
    assert wide.result.trade_count == 1


def test_the_run_manifest_config_round_trips_the_spread_table_ref() -> None:
    from odyssey_fx.common.canonical import encode
    from odyssey_fx.evaluation.adapters.fs_store import _run_config_of
    from tests.fixtures.backtest.harness import TIMEFRAME_REFS

    timeframes = {ref.id: ref for ref in TIMEFRAME_REFS}
    for table in (None, _table()):
        setup = build_run(
            signal_bars=_signal(DECISION),
            execution_bars=_execution(DECISION, END),
            run_interval=Interval(start=DECISION, end=END),
            spread_table=table,
        )
        payload = json.loads(encode(config_mapping(setup.config)))
        assert _run_config_of(payload, timeframes) == setup.config


def test_the_fill_count_is_written_only_for_a_table_run() -> None:
    from odyssey_fx.evaluation.adapters.fs_store import _result_payload, result_from_payload
    from tests.fixtures.backtest.harness import TIMEFRAME_REFS

    timeframes = {ref.id: ref for ref in TIMEFRAME_REFS}
    fixed = _run(None)
    table = _run(_table())
    fixed_payload = json.loads(json.dumps(_result_payload(fixed.result), default=str))
    table_payload = json.loads(json.dumps(_result_payload(table.result), default=str))
    assert "spread_table_fill_count" not in fixed_payload
    assert table_payload["spread_table_fill_count"] == table.result.spread_table_fill_count == 1
    assert result_from_payload(table_payload, timeframes).spread_table_fill_count == 1
    assert result_from_payload(fixed_payload, timeframes).spread_table_fill_count is None
