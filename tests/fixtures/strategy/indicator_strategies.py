"""D49 の速い道で足した指標を 1 つだけつないだ最小の戦略（試験の材料。値はすべて人工）。

検証戦略 A（`strategy_a`）の「抜けるかを見る水準」だけを、指標の線に差し替える。ほかの部品
（ブレイクアウト・成行注文・ストップロス・利確）はそのまま使う。

| 関数 | 差し替えた水準 | 入る合図 |
|---|---|---|
| `sma_strategy` | 単純移動平均 | 終値が平均の線を上に抜けたら買う |
| `lower_band_strategy` | ボリンジャーバンドの下の線 | 終値が下の線を下から上へ戻ったら買う |
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Final

from odyssey_fx.strategy.catalog.features import bollinger_bands, sma
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.digest import contract_ref_for
from odyssey_fx.strategy.declarations.evaluation import EvaluationSchedule, OnBarClose
from odyssey_fx.strategy.declarations.instance import ComponentInstance
from odyssey_fx.strategy.declarations.refs import MarketDataField, MarketDataRef, OutputRef
from odyssey_fx.strategy.declarations.specs import (
    FloatValue,
    InputBinding,
    IntValue,
    ParameterValue,
)
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES, strategy_a

__all__ = ["INDICATOR", "lower_band_strategy", "sma_strategy"]

#: 指標の使用箇所の名前。
INDICATOR: Final = "indicator"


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
