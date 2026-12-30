"""戦略定義の一部を差し替えて作り直す補助（コンパイラのテストが共有する）。

宣言は不変なので、差し替えは項目を写して作り直す。`test_compiler.py` と `test_compiler_stage3.py`
に同じ本体で複製されていたものを 1 つにした（D35 の PR 2-3）。
"""

from __future__ import annotations

from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.instance import ComponentInstance


def _replace(definition: StrategyDefinition, **overrides: object) -> StrategyDefinition:
    """戦略定義の一部を差し替える（宣言は不変なので作り直す）。"""
    fields: dict[str, object] = {
        "strategy_id": definition.strategy_id,
        "version": definition.version,
        "components": definition.components,
        "market_state": definition.market_state,
        "trigger": definition.trigger,
        "execution_filter": definition.execution_filter,
        "order": definition.order,
        "protection": definition.protection,
        "exit": definition.exit,
        "entry_policy": definition.entry_policy,
        "opportunity_validity": definition.opportunity_validity,
        "opportunity_concurrency": definition.opportunity_concurrency,
    }
    fields.update(overrides)
    return StrategyDefinition(**fields)  # type: ignore[arg-type]


def _swap_component(
    definition: StrategyDefinition, instance_id: str, **overrides: object
) -> StrategyDefinition:
    """1つの使用箇所を差し替えた戦略定義を作る。"""
    components = []
    for item in definition.components:
        if item.instance_id != instance_id:
            components.append(item)
            continue
        fields: dict[str, object] = {
            "instance_id": item.instance_id,
            "contract_ref": item.contract_ref,
            "inputs": dict(item.inputs),
            "parameters": dict(item.parameters),
            "evaluation": item.evaluation,
        }
        fields.update(overrides)
        components.append(ComponentInstance(**fields))  # type: ignore[arg-type]
    return _replace(definition, components=tuple(components))
