"""スイングハイ・スイングローをランタイムに通したときの覚えたもの（D36 §4.2.1・§7 の 7・8・12）。

検証戦略 A の損切り水準（直近 20 本の安値の最小）を、スイングハイ・スイングローの直近の谷に
差し替えた宣言で、コンパイルからランタイムの評価までを通す。確かめるのは次のとおり。

| 何を確かめるか | 状態×出来事表（D36 §4.2.1） |
|---|---|
| コンパイルが通る。窓とパラメータの関係を破る設定はコンパイルが拒否する（D36 §7 の 8） | — |
| run の開始時の覚えたものは宣言の初期値（準備が済んでいない） | E1 |
| 履歴が足りず見送った評価では覚えたものを変えない | E7 |
| 履歴がそろった最初の評価で準備し、以後は 1 本ずつ追いつく。ランタイムが渡す窓の足の区間で
  足を見分ける（部品を直接呼んだ結果と同じ） | E2・E3 |
| run の末尾では覚えたものを変えない | E8 |

値はすべて人工の値である。4 時間足の通しと開始位置の一致の通し（D36 §6・§7 の 9・11(2)）は
実装 PR 4 が受け持つ。
"""

from __future__ import annotations

from datetime import timedelta

from odyssey_fx.common.ids import EventId, IdAllocator, RunId
from odyssey_fx.common.money import decimal_from_str
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.strategy.catalog.features import swing
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.compiler.compiled import CompileFailed, CompileRejection, CompileSucceeded
from odyssey_fx.strategy.compiler.validate import compile_strategy
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.digest import contract_ref_for
from odyssey_fx.strategy.declarations.evaluation import EvaluationSchedule, OnBarClose
from odyssey_fx.strategy.declarations.refs import MarketDataField, MarketDataRef, OutputRef
from odyssey_fx.strategy.declarations.specs import InputBinding, IntValue
from odyssey_fx.strategy.records.payloads import SwingMemory
from odyssey_fx.strategy.runtime.evaluator import StrategyEvaluator
from odyssey_fx.strategy.runtime.ports import BarClosure, PublicationBatch
from odyssey_fx.strategy.runtime.requests import Evaluated, RuntimeStepResult, Skipped
from tests.fixtures.strategy.definitions import _swap_component
from tests.fixtures.strategy.fakes import (
    CollectingSink,
    FakeContextView,
    FakeMarketDataView,
    hourly_bars,
)
from tests.fixtures.strategy.phases import BACKTEST_PHASES
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES, TIMEFRAMES, strategy_a
from tests.fixtures.strategy.swing import FIRST_END, inputs_at, parameters

#: 足 0 の始まり。テストのツール（`tests.fixtures.strategy.swing`）の足 0 と同じ区間にして、
#: 部品を直接呼んだ結果と覚えたものの時刻まで比べる。
FIRST_START = FIRST_END - timedelta(hours=1)

#: 左右の本数と窓（登録の関係 4 ×（2 × 1 ＋ 1）＝ 12 本ちょうど）。
STRENGTH = 1
WINDOW_BARS = 12

#: 人工の 1 時間足の高値（安値は高値より 0.200 低い）。山と谷が交互に出る。
HIGHS = (
    "149.900", "150.100", "149.950", "149.800", "150.000", "149.850", "150.200", "149.900",
    "149.700", "149.950", "149.750", "150.050", "149.850", "149.950", "149.650", "149.900",
)  # fmt: skip


def _bars() -> tuple[Bar, ...]:
    specs = []
    for high in HIGHS:
        low = str(decimal_from_str(high) - decimal_from_str("0.200"))
        specs.append((low, high, low, high))
    return hourly_bars(SIGNAL_SERIES, FIRST_START, specs)


def _definition(window_bars: int = WINDOW_BARS) -> StrategyDefinition:
    """損切り水準を、1 時間足のスイングハイ・スイングローの直近の谷にした検証戦略 A。"""
    definition = _swap_component(
        strategy_a(),
        "stop_level",
        contract_ref=contract_ref_for(swing.CONTRACT),
        inputs={
            "highs": InputBinding(sources=(MarketDataRef(SIGNAL_SERIES, MarketDataField.HIGH),)),
            "lows": InputBinding(sources=(MarketDataRef(SIGNAL_SERIES, MarketDataField.LOW),)),
        },
        parameters={"strength": IntValue(STRENGTH), "window_bars": IntValue(window_bars)},
        evaluation=EvaluationSchedule(triggers=(OnBarClose("h1", SIGNAL_SERIES),)),
    )
    return _swap_component(
        definition,
        "initial_stop",
        inputs={
            **dict(
                next(c for c in definition.components if c.instance_id == "initial_stop").inputs
            ),
            "level": InputBinding(sources=(OutputRef("stop_level", "last_low"),)),
        },
    )


def _evaluator(bars: tuple[Bar, ...]) -> StrategyEvaluator:
    result = compile_strategy(_definition(), INITIAL_CATALOG, TIMEFRAMES)
    assert isinstance(result, CompileSucceeded), result
    return StrategyEvaluator(
        compiled=result.compiled,
        registry=INITIAL_CATALOG,
        market_data=FakeMarketDataView({SIGNAL_SERIES: bars}),
        context=FakeContextView(),
        sink=CollectingSink(),
        allocator=IdAllocator(RunId(ContentDigest.sha256("d" * 64))),
    )


def _close(bar: Bar, batch_id: int) -> PublicationBatch:
    return PublicationBatch(
        batch_id=EventId(batch_id),
        decision_time=bar.bar_end,
        phases=BACKTEST_PHASES,
        available_bars=(bar.key,),
        scheduled_closes=(BarClosure(bar_key=bar.key, interval=bar.interval),),
    )


def _outcome(result: RuntimeStepResult, instance_id: str) -> object:
    (record,) = (item for item in result.evaluations if item.instance_id == instance_id)
    return record.outcome


def test_the_declaration_compiles_and_the_relation_is_checked_by_the_compiler() -> None:
    """D36 §7 の 7・8: 登録の検査を通った部品がコンパイルを通り、関係を破る設定は拒否される。"""
    assert isinstance(
        compile_strategy(_definition(), INITIAL_CATALOG, TIMEFRAMES), CompileSucceeded
    )

    rejected = compile_strategy(_definition(WINDOW_BARS - 1), INITIAL_CATALOG, TIMEFRAMES)

    assert isinstance(rejected, CompileFailed)
    assert [(error.check_id, error.rejection) for error in rejected.errors] == [
        ("#12", CompileRejection.PARAMETER_INVALID)
    ]


def test_the_memory_moves_through_the_runtime_like_a_direct_call() -> None:
    """E1・E7・E2・E3・E8 を 1 つの run で通る。"""
    bars = _bars()
    evaluator = _evaluator(bars)

    # E1: run の開始時は宣言の初期値。
    assert evaluator.state.component_states["stop_level"] == SwingMemory(ready=False)

    # E7: 履歴が 12 本に満たない足では見送り、覚えたものは変えない。
    for index in range(WINDOW_BARS - 1):
        result = evaluator.step(_close(bars[index], index + 1))
        assert isinstance(_outcome(result, "stop_level"), Skipped)
        assert evaluator.state.component_states["stop_level"] == SwingMemory(ready=False)

    # E2・E3: 12 本目で準備し、以後は 1 本ずつ追いつく。部品を直接呼んだ結果と同じ。
    highs = [bar.high for bar in bars]
    lows = [bar.low for bar in bars]
    expected: object = SwingMemory(ready=False)
    for index in range(WINDOW_BARS - 1, len(bars)):
        result = evaluator.step(_close(bars[index], index + 1))
        assert isinstance(_outcome(result, "stop_level"), Evaluated)
        direct = swing.evaluate(
            inputs_at(highs, lows, index, WINDOW_BARS),
            parameters(strength=STRENGTH, window_bars=WINDOW_BARS),
            expected,
        )
        expected = direct.new_state
        state = evaluator.state.component_states["stop_level"]
        assert isinstance(state, SwingMemory)
        assert state == expected
        assert state.ready
        assert state.last_bar_end == bars[index].bar_end
    assert isinstance(expected, SwingMemory)
    assert expected.points, "the series should produce swing points"

    # E8: run の末尾では部品を呼ばず、覚えたものを変えない。
    evaluator.step(
        PublicationBatch(
            batch_id=EventId(len(bars) + 1),
            decision_time=bars[-1].bar_end,
            phases=BACKTEST_PHASES,
            is_run_end=True,
        )
    )
    assert evaluator.state.component_states["stop_level"] == expected
