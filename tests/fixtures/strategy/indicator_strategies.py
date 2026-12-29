"""D49 の速い道で足した指標を 1 つだけつないだ最小の戦略（テストの材料。値はすべて人工）。

`sma_strategy` と `lower_band_strategy` は、検証戦略 A（`strategy_a`）の「抜けるかを見る水準」
だけを、指標の線に差し替える。ほかの部品（ブレイクアウト・成行注文・ストップロス・利確）はそのまま使う。

| 関数 | 差し替えた水準 | 入る合図 |
|---|---|---|
| `sma_strategy` | 単純移動平均 | 終値が平均の線を上に抜けたら買う |
| `lower_band_strategy` | ボリンジャーバンドの下の線 | 終値が下の線を下から上へ戻ったら買う |

`rsi_filter_strategy` は、検証戦略 A の水準（直近の高値）はそのままに、入る前の確認を足す: 高値を
抜けた足で「RSI がしきい値より大きい（など）」が成り立っていれば買う（RSI → 値としきい値の比較
→ 条件による確認）。確認を通すため、成行注文とストップロスは確認の結果を受ける版 2 を使う。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Final

from odyssey_fx.strategy.catalog.conditions import threshold as threshold_compare
from odyssey_fx.strategy.catalog.features import bollinger_bands, rsi, sma
from odyssey_fx.strategy.catalog.filters import condition_filter
from odyssey_fx.strategy.catalog.orders import market
from odyssey_fx.strategy.catalog.protection import level_stop
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.digest import contract_ref_for
from odyssey_fx.strategy.declarations.entry_policy import (
    AwaitConfirmation,
    BarsDeadline,
    DeadlineAction,
)
from odyssey_fx.strategy.declarations.evaluation import (
    EvaluationSchedule,
    OnBarClose,
    OnInputEvent,
)
from odyssey_fx.strategy.declarations.instance import ComponentInstance
from odyssey_fx.strategy.declarations.refs import (
    MarketDataField,
    MarketDataRef,
    OutputRef,
    RuntimeInputRef,
    RuntimeTarget,
)
from odyssey_fx.strategy.declarations.specs import (
    BoolValue,
    FloatValue,
    InputBinding,
    IntValue,
    ParameterValue,
    StrValue,
)
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES, strategy_a

__all__ = [
    "CONDITION",
    "INDICATOR",
    "lower_band_strategy",
    "rsi_filter_strategy",
    "sma_strategy",
]

#: 指標の使用箇所の名前。
INDICATOR: Final = "indicator"

#: 値としきい値の比較の使用箇所の名前。
CONDITION: Final = "indicator_condition"


def _with_level(
    contract: ComponentContract, parameters: Mapping[str, ParameterValue], output: str
) -> StrategyDefinition:
    base = strategy_a()
    indicator = ComponentInstance(
        instance_id=INDICATOR,
        contract_ref=contract_ref_for(contract),
        inputs={
            "prices": InputBinding(sources=(MarketDataRef(SIGNAL_SERIES, MarketDataField.CLOSE),))
        },
        parameters=dict(parameters),
        evaluation=EvaluationSchedule(triggers=(OnBarClose("h1", SIGNAL_SERIES),)),
    )
    components = []
    for item in base.components:
        if item.instance_id == "breakout_level":
            components.append(indicator)
        elif item.instance_id == "entry_trigger":
            level = InputBinding(sources=(OutputRef(INDICATOR, output),))
            components.append(replace(item, inputs={**item.inputs, "level": level}))
        else:
            components.append(item)
    return replace(
        base, strategy_id=f"minimal_{contract.component_id}", components=tuple(components)
    )


def sma_strategy(*, period: int = 3) -> StrategyDefinition:
    """終値が単純移動平均を上に抜けたら買う。"""
    return _with_level(sma.CONTRACT, {"period": IntValue(period)}, "value")


def lower_band_strategy(*, period: int = 4, multiplier: float = 1.0) -> StrategyDefinition:
    """終値がボリンジャーバンドの下の線を下から上へ戻ったら買う。"""
    return _with_level(
        bollinger_bands.CONTRACT,
        {"period": IntValue(period), "multiplier": FloatValue(multiplier)},
        "lower",
    )


def rsi_filter_strategy(
    *,
    period: int = 2,
    window_bars: int = 4,
    operator: str = "GT",
    threshold: float = 70.0,
) -> StrategyDefinition:
    """終値が直近の高値を上に抜けた足で、RSI としきい値の比べが成り立っていれば買う。"""
    base = strategy_a()
    on_close = EvaluationSchedule(triggers=(OnBarClose("h1", SIGNAL_SERIES),))
    on_confirmation = EvaluationSchedule(triggers=(OnInputEvent("conf", "confirmation"),))
    opportunity = InputBinding(sources=(RuntimeInputRef(RuntimeTarget.OPPORTUNITY),))
    confirmation = InputBinding(sources=(OutputRef("entry_filter", "confirmation"),))
    added = (
        ComponentInstance(
            instance_id=INDICATOR,
            contract_ref=contract_ref_for(rsi.CONTRACT),
            inputs={
                "prices": InputBinding(
                    sources=(MarketDataRef(SIGNAL_SERIES, MarketDataField.CLOSE),)
                )
            },
            parameters={"period": IntValue(period), "window_bars": IntValue(window_bars)},
            evaluation=on_close,
        ),
        ComponentInstance(
            instance_id=CONDITION,
            contract_ref=contract_ref_for(threshold_compare.CONTRACT),
            inputs={"value": InputBinding(sources=(OutputRef(INDICATOR, "value"),))},
            parameters={"operator": StrValue(operator), "threshold": FloatValue(threshold)},
            evaluation=on_close,
        ),
        ComponentInstance(
            instance_id="entry_filter",
            contract_ref=contract_ref_for(condition_filter.CONTRACT),
            inputs={
                "condition": InputBinding(sources=(OutputRef(CONDITION, "condition"),)),
                "opportunity": opportunity,
            },
            parameters={"include_start_bar": BoolValue(True)},
            evaluation=on_close,
        ),
        ComponentInstance(
            instance_id="entry_order",
            contract_ref=contract_ref_for(market.CONTRACT_V2),
            inputs={"confirmation": confirmation, "opportunity": opportunity},
            parameters={},
            evaluation=on_confirmation,
        ),
        ComponentInstance(
            instance_id="initial_stop",
            contract_ref=contract_ref_for(level_stop.CONTRACT_V2),
            inputs={
                "confirmation": confirmation,
                "level": InputBinding(sources=(OutputRef("stop_level", "level"),)),
            },
            parameters={},
            evaluation=on_confirmation,
        ),
    )
    kept = tuple(
        item for item in base.components if item.instance_id not in ("entry_order", "initial_stop")
    )
    return replace(
        base,
        strategy_id="minimal_rsi_filter",
        components=(*kept, *added),
        execution_filter=OutputRef("entry_filter", "confirmation"),
        entry_policy=AwaitConfirmation(
            deadline=BarsDeadline(bars=1), on_deadline=DeadlineAction.EXPIRE
        ),
    )
