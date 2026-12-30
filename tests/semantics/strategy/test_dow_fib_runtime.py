"""ダウ理論のトレンドとフィボナッチ・リトレースメントをランタイムに通す（D36 §7 の 7・8・12）。

検証戦略 A の損切り水準（直近 20 本の安値の最小）を、新しい部品の価格の出力（守っている押し
安値 `key_level`、押しの最安値 `pullback_extreme`）に差し替えた宣言で、コンパイルからランタイム
の評価までを通す。確かめるのは次のとおり。

| 何を確かめるか | 状態×出来事表（D36 §4.2.1） |
|---|---|
| コンパイルが通る（高値・安値・終値の 3 つの窓、向き・比率のパラメータ） | — |
| 窓とパラメータの関係・比率の関係を破る設定はコンパイルが拒否する（D36 §7 の 8） | — |
| run の開始時は宣言の初期値。履歴が足りず見送った評価では覚えたものを変えない | E1・E7 |
| 準備と追いつきが、部品を直接呼んだ結果と同じ（終値の窓・足の区間・比率の 10 進数） | E2・E3 |

値はすべて人工の値（D36 §3.1 の例。`tests.fixtures.strategy.swing`）である。4 時間足の通し・
古い値を読まないこと・開始位置の一致の通し・手仕舞いの経路（D36 §6・§7 の 6・9・11(2)・13）は
実装 PR 4 が受け持つ。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta

import pytest

from odyssey_fx.common.ids import EventId, IdAllocator, RunId
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.strategy.catalog.conditions import dow
from odyssey_fx.strategy.catalog.features import fib
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ComponentOutputs
from odyssey_fx.strategy.compiler.compiled import (
    CompileFailed,
    CompileRejection,
    CompileSucceeded,
    ResolvedParameter,
)
from odyssey_fx.strategy.compiler.validate import compile_strategy
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.digest import contract_ref_for
from odyssey_fx.strategy.declarations.evaluation import EvaluationSchedule, OnBarClose
from odyssey_fx.strategy.declarations.refs import MarketDataField, MarketDataRef, OutputRef
from odyssey_fx.strategy.declarations.specs import (
    FloatValue,
    InputBinding,
    IntValue,
    ParameterValue,
    StrValue,
)
from odyssey_fx.strategy.records.payloads import SwingMemory
from odyssey_fx.strategy.records.records import Observation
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
from tests.fixtures.strategy.swing import (
    DOW_EXAMPLE_ROWS,
    FIB_EXAMPLE_ROWS,
    FIRST_END,
    Row,
    inputs_at,
    parameters,
    ratio_parameter,
    text_parameter,
)

#: 足 0 の始まり（テストのツールの足 0 と同じ区間にして、部品を直接呼んだ結果と時刻まで比べる）。
FIRST_START = FIRST_END - timedelta(hours=1)

#: 左右の本数と窓（登録の関係 4 ×（2 × 1 ＋ 1）＝ 12 本ちょうど）。
STRENGTH = 1
WINDOW_BARS = 12


def _bars(rows: tuple[Row, ...]) -> tuple[Bar, ...]:
    return hourly_bars(
        SIGNAL_SERIES, FIRST_START, [(close, high, low, close) for high, low, close in rows]
    )


def _definition(
    contract: ComponentContract, output: str, extra: Mapping[str, ParameterValue]
) -> StrategyDefinition:
    """損切り水準を、1 時間足の新しい部品の価格の出力にした検証戦略 A。"""

    def market(field: MarketDataField) -> InputBinding:
        return InputBinding(sources=(MarketDataRef(SIGNAL_SERIES, field),))

    definition = _swap_component(
        strategy_a(),
        "stop_level",
        contract_ref=contract_ref_for(contract),
        inputs={
            "highs": market(MarketDataField.HIGH),
            "lows": market(MarketDataField.LOW),
            "closes": market(MarketDataField.CLOSE),
        },
        parameters={"strength": IntValue(STRENGTH), **extra},
        evaluation=EvaluationSchedule(triggers=(OnBarClose("h1", SIGNAL_SERIES),)),
    )
    return _swap_component(
        definition,
        "initial_stop",
        inputs={
            **dict(
                next(c for c in definition.components if c.instance_id == "initial_stop").inputs
            ),
            "level": InputBinding(sources=(OutputRef("stop_level", output),)),
        },
    )


def _dow_definition(window_bars: int = WINDOW_BARS) -> StrategyDefinition:
    return _definition(
        dow.CONTRACT,
        "key_level",
        {"window_bars": IntValue(window_bars), "direction": StrValue("UP")},
    )


def _fib_definition(
    window_bars: int = WINDOW_BARS, shallow: float = 0.382, deep: float = 0.618
) -> StrategyDefinition:
    return _definition(
        fib.CONTRACT,
        "pullback_extreme",
        {
            "window_bars": IntValue(window_bars),
            "direction": StrValue("UP"),
            "shallow_ratio": FloatValue(shallow),
            "deep_ratio": FloatValue(deep),
        },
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


@pytest.mark.parametrize(
    "definition",
    [
        _dow_definition(WINDOW_BARS - 1),
        _fib_definition(WINDOW_BARS - 1),
        _fib_definition(shallow=0.618, deep=0.382),
        _fib_definition(shallow=0.5, deep=0.5),
    ],
    ids=["dow_window", "fib_window", "fib_ratios_reversed", "fib_ratios_equal"],
)
def test_the_compiler_rejects_settings_that_break_the_relations(
    definition: StrategyDefinition,
) -> None:
    """D36 §7 の 8: 仮置き 8（窓と N）・仮置き 9（浅い比率 < 深い比率）の関係を破る設定。"""
    rejected = compile_strategy(definition, INITIAL_CATALOG, TIMEFRAMES)

    assert isinstance(rejected, CompileFailed)
    assert [(error.check_id, error.rejection) for error in rejected.errors] == [
        ("#12", CompileRejection.PARAMETER_INVALID)
    ]


def _run_and_compare(
    definition: StrategyDefinition,
    rows: tuple[Row, ...],
    evaluate: object,
    extra: Mapping[str, ResolvedParameter],
) -> SwingMemory:
    compiled = compile_strategy(definition, INITIAL_CATALOG, TIMEFRAMES)
    assert isinstance(compiled, CompileSucceeded), compiled
    bars = _bars(rows)
    evaluator = StrategyEvaluator(
        compiled=compiled.compiled,
        registry=INITIAL_CATALOG,
        market_data=FakeMarketDataView({SIGNAL_SERIES: bars}),
        context=FakeContextView(),
        sink=CollectingSink(),
        allocator=IdAllocator(RunId(ContentDigest.sha256("d" * 64))),
    )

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
    closes = [bar.close for bar in bars]
    resolved = {**parameters(strength=STRENGTH, window_bars=WINDOW_BARS), **extra}
    expected: object = SwingMemory(ready=False)
    for index in range(WINDOW_BARS - 1, len(bars)):
        result = evaluator.step(_close(bars[index], index + 1))
        assert isinstance(_outcome(result, "stop_level"), Evaluated)
        assert callable(evaluate)
        direct = evaluate(inputs_at(highs, lows, index, WINDOW_BARS, closes), resolved, expected)
        assert isinstance(direct, ComponentOutputs)
        expected = direct.new_state
        assert evaluator.state.component_states["stop_level"] == expected
        # 出した出力は、ランタイムが厳密な 10 進数に直した比率でも同じ値になる（D05 §4.4）。
        for name, payload in direct.outputs.items():
            record = evaluator.state.latest_outputs[OutputRef("stop_level", name)]
            assert record.decision_time == bars[index].bar_end
            assert isinstance(record.payload, Observation)
            assert record.payload.value == payload
    assert isinstance(expected, SwingMemory)
    return expected


def test_the_trend_moves_through_the_runtime_like_a_direct_call() -> None:
    memory = _run_and_compare(
        _dow_definition(), DOW_EXAMPLE_ROWS, dow.evaluate, text_parameter("direction", "UP")
    )
    assert memory.key_level is not None, "the example should keep a pullback low"


def test_the_band_moves_through_the_runtime_like_a_direct_call() -> None:
    memory = _run_and_compare(
        _fib_definition(),
        FIB_EXAMPLE_ROWS,
        fib.evaluate,
        {
            **text_parameter("direction", "UP"),
            **ratio_parameter("shallow_ratio", "0.382"),
            **ratio_parameter("deep_ratio", "0.618"),
        },
    )
    assert memory.points, "the example should produce a wave"
