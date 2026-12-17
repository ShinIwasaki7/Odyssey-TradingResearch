"""コンパイルの手順（D05 §5.1、D04 §12）。

宣言（戦略の「形」）を、ランタイムがそのまま実行できる `CompiledStrategy` へ変換する。

段は次の順に走り、**前段が失敗したら後段を実行しない**。存在しない参照の型を比較しようと
して二次的な誤りを出さないためである。ただし**同じ段の中では全件を検査**し、まとめて返す
（1件ずつ直す往復を減らす）。

| 段 | 内容 | D04 §12 の検査 |
|---|---|---|
| 1 | 契約の解決（レジストリ参照、版と内容ハッシュの照合） | #1 |
| 2 | 参照の解決（出力参照・役割フィールド・有効性束縛・確認部品の開始足の宣言） | #1・#5・#8 |
| 3 | パラメータの解決（型・範囲・列挙値・パラメータ参照）と、パラメータどうしの関係 | #3・#12 |
| 4 | 銘柄の伝播と単一銘柄の検査 | #2 |
| 5 | 型と接続の検査（データ型・口の区分・接続数・読み方の組合せ） | #2 |
| 6 | 出力仕様の付随条件 | #6b |
| 7 | 評価スケジュールの検査（確認足・決済部品・待機期限の起動系列を含む） | #4・#9・#14・#15 |
| 8 | 依存グラフの構築と循環検出（市場状態の因果辺を含む）、評価順の導出 | #6・#11 |
| 9 | 能力検査と、待機・遡り・出力の履歴窓の組合せ検査 | #7・#10・#13 |
| 10 | ハッシュ計算と組み立て（確認の計画・出力の保持本数の計画を含む） | — |

検査項目そのものの正本は D04 §12 であり、本モジュールは実行順と失敗時の扱いを足している
（D05 §5.1）。段階3 で足した検査 a〜h（D05 §5.6）と D04 §12 の番号の対応は次のとおり。

| D05 §5.6 | D04 §12 | 段 | 拒否の区分 |
|---|---|---|---|
| a 確認部品が開始足の扱いを宣言している | #8 | 2 | `ROLE_MISMATCH` |
| b 確認足の系列がただ1つ | #9 | 7 | `SCHEDULE_NOT_ALLOWED` |
| c 待機・遡りと読み方・接続元の組合せ | #10 | 9 | `UNSUPPORTED_CONFIGURATION` |
| d 市場状態の因果辺を含めた循環検出 | #11 | 8 | `DEPENDENCY_CYCLE` |
| e パラメータどうしの関係 | #12 | 3 | `PARAMETER_INVALID` |
| f 出力参照を履歴窓で読む接続の保持本数と主キー | #13 | 9 | `UNSUPPORTED_CONFIGURATION` |
| g 決済部品の起動系列がただ1つ | #14 | 7 | `SCHEDULE_NOT_ALLOWED` |
| h 出力参照だけの入力の本数の待機期限を数える系列がただ1つ | #15 | 7 | `SCHEDULE_NOT_ALLOWED` |
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import MISSING
from dataclasses import fields as dataclass_fields
from decimal import Decimal
from typing import Final

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import decimal_from_str
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.timeframe import TimeframeRef
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.timeframe_def import TimeframeDefinition
from odyssey_fx.strategy.catalog.registry import (
    ComponentRegistration,
    ComponentRegistry,
    ContractKey,
)
from odyssey_fx.strategy.compiler import capability
from odyssey_fx.strategy.compiler.compiled import (
    CompiledComponent,
    CompiledRoles,
    CompiledStrategy,
    CompileError,
    CompileFailed,
    CompileRejection,
    CompileResult,
    CompileSucceeded,
    ConfirmationPlan,
    DeclarationLocation,
    InputPlan,
    OutputRetentionPlan,
    ResolvedContextSource,
    ResolvedMarketSource,
    ResolvedOutputSource,
    ResolvedParameter,
    ResolvedSource,
)
from odyssey_fx.strategy.compiler.graph import EdgeKind, build_dependency_graph
from odyssey_fx.strategy.compiler.hashing import compiled_strategy_ref
from odyssey_fx.strategy.declarations import datatypes
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.datatypes import DataTypeRef
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.digest import contract_digest, strategy_ref_for
from odyssey_fx.strategy.declarations.entry_policy import AwaitConfirmation, BarsDeadline
from odyssey_fx.strategy.declarations.evaluation import (
    AllowedBarClose,
    AllowedInputEvent,
    AllowedRuntimeEvent,
    AllowedTrigger,
    EvaluationTrigger,
    OnBarClose,
    OnInputEvent,
    OnRuntimeEvent,
)
from odyssey_fx.strategy.declarations.instance import ComponentInstance
from odyssey_fx.strategy.declarations.missing import UsePrevious, WaitForInput
from odyssey_fx.strategy.declarations.read_spec import (
    BarsWindow,
    CurrentContext,
    DeliveredEvent,
    DurationWindow,
    HistoryWindow,
    LatestAvailable,
    ParameterRef,
)
from odyssey_fx.strategy.declarations.refs import (
    MarketDataRef,
    OutputRef,
    RuntimeInputRef,
)
from odyssey_fx.strategy.declarations.specs import (
    BoolValue,
    FloatValue,
    InputSpec,
    IntValue,
    OutputSpec,
    ParameterType,
    ParameterValue,
    PortKind,
    RetriggerMode,
    StrValue,
    UnitRef,
    parameter_value_of,
)
from odyssey_fx.strategy.declarations.state_spec import LiteralInitialState
from odyssey_fx.strategy.records.payloads import payload_type_for

__all__ = ["INCLUDE_START_BAR", "ROLE_DATA_TYPES", "ROLE_PORT_KINDS", "compile_strategy"]

#: 役割フィールドが要求する出力のデータ型（D04 §12 #5）。
ROLE_DATA_TYPES: Mapping[str, DataTypeRef] = {
    "market_state": datatypes.MARKET_PERMISSION_V1,
    "trigger": datatypes.OPPORTUNITY_V1,
    "execution_filter": datatypes.CONFIRMATION_RESULT_V1,
    "order": datatypes.ORDER_INTENT_V1,
    "protection": datatypes.PROTECTION_LEVELS_V1,
    "exit": datatypes.MANAGEMENT_ACTION_V1,
}

#: 役割フィールドが要求する出力の口の区分（D05 §4.2）。
ROLE_PORT_KINDS: Mapping[str, PortKind] = {
    "market_state": PortKind.VALUE,
    "trigger": PortKind.EVENT,
    "execution_filter": PortKind.EVENT,
    "order": PortKind.COMMAND,
    "protection": PortKind.COMMAND,
    "exit": PortKind.COMMAND,
}

#: 確認部品が開始足の扱いを宣言するパラメータの名前（D04 §12 #8、D05 §4.8）。
INCLUDE_START_BAR = "include_start_bar"

#: 単位ごとに、部品へ渡す前に厳密な10進数へ変換するかどうか（D05 §4.4）。
_DECIMAL_UNITS = frozenset({UnitRef.RATIO, UnitRef.PRICE, UnitRef.PIPS})

#: 状態の初期値の型検査に使う対応（D04 §10.4）。
#:
#: 鍵は内容型のフィールドの型の**名前**である。内容型は `from __future__ import annotations`
#: のもとで定義されているため、`dataclasses.fields()` が返す型は文字列であり、型オブジェクト
#: として比較できない。名前で引くことで、注釈の評価（`typing.get_type_hints`）を持ち込まずに
#: 済む。
_INITIAL_VALUE_TYPES: Mapping[str, type[ParameterValue]] = {
    "bool": BoolValue,
    "int": IntValue,
    "float": FloatValue,
    "str": StrValue,
}


def _error(
    check_id: str,
    rejection: CompileRejection,
    instance_id: str | None,
    field_path: str,
    message: str,
) -> CompileError:
    return CompileError(
        check_id=check_id,
        rejection=rejection,
        location=DeclarationLocation(instance_id=instance_id, field_path=field_path),
        message=message,
    )


def compile_strategy(
    definition: StrategyDefinition,
    registry: ComponentRegistry,
    timeframes: Mapping[TimeframeRef, TimeframeDefinition],
) -> CompileResult:
    """宣言をコンパイルする（D05 §5.1）。

    `timeframes` は足の細かさの能力検査（D04 §12 の「15m より細かい足」）に使う。時間足の
    名目の長さは `TimeframeRef` ではなく定義本体が持つため（D03 §3.2）、定義を渡せないと
    この検査を黙って飛ばすことになる。
    """
    resolved, errors = _stage1_contracts(definition, registry)
    if errors:
        return CompileFailed(errors=errors)

    errors = _stage2_references(definition, resolved)
    if errors:
        return CompileFailed(errors=errors)

    parameters, errors = _stage3_parameters(definition, resolved)
    if errors:
        return CompileFailed(errors=errors)

    symbols, errors = _stage4_symbols(definition, resolved)
    if errors:
        return CompileFailed(errors=errors)

    input_plans, errors = _stage5_types(definition, resolved, parameters)
    if errors:
        return CompileFailed(errors=errors)

    errors = _stage6_output_specs(definition, resolved)
    if errors:
        return CompileFailed(errors=errors)

    errors = _stage7_schedules(definition, resolved)
    if errors:
        return CompileFailed(errors=errors)

    evaluation_order, errors = _stage8_graph(definition)
    if errors:
        return CompileFailed(errors=errors)

    contracts = {instance_id: item.contract for instance_id, item in resolved.items()}
    errors = capability.check_capabilities(definition, timeframes)
    errors += capability.check_temporal_constraints(contracts)
    errors += capability.check_missing_policies(definition, contracts)
    errors += capability.check_output_history_windows(definition, input_plans)
    errors += _check_definition_hashable(definition)
    if errors:
        return CompileFailed(errors=errors)

    return _stage10_assemble(
        definition, resolved, parameters, symbols, input_plans, evaluation_order
    )


def _unhashable(
    instance_id: str | None, field_path: str, what: str, exc: KernelValueError
) -> CompileError:
    """指紋を計算できない宣言の拒否（D05 §5.5・§9.2、D04 §13.2）。

    期間値（`timedelta`）は正規化エンコード（D02 §9.3）が符号化しないので、期間値を含む宣言は
    契約・戦略定義・解決済み設定のどの指紋も計算できない。段階3 でも期間で書く期限や窓は
    書けないまま（D05 §9.2）なので、実行できない構成として能力検査の番号で拒否する。例外の
    まま外へ出すと、「失敗は `CompileFailed` で返す」（D05 §5.1）が崩れる。
    """
    return _error(
        "#7",
        CompileRejection.UNSUPPORTED_CONFIGURATION,
        instance_id,
        field_path,
        f"the {what} cannot be fingerprinted, so it cannot be run as a fixed experiment;"
        " durations (timedelta) are not encodable yet, so write deadlines and windows in bars"
        f" (D05 §5.5・§9.2): {exc}",
    )


def _check_definition_hashable(definition: StrategyDefinition) -> tuple[CompileError, ...]:
    """戦略定義の指紋を計算できることを、組み立て（段10）の前に確かめる（D05 §5.5）。

    段階3 で後続確認の期限（`DurationDeadline`）や有効性束縛の待機・遡りを解除したため、
    期間値を含む戦略定義が段10 まで届きうる。
    """
    try:
        strategy_ref_for(definition)
    except KernelValueError as exc:
        return (_unhashable(None, "strategy", "strategy definition", exc),)
    return ()


# --- 段1: 契約の解決 ---------------------------------------------------------


def _stage1_contracts(
    definition: StrategyDefinition, registry: ComponentRegistry
) -> tuple[dict[str, ComponentRegistration], tuple[CompileError, ...]]:
    resolved: dict[str, ComponentRegistration] = {}
    errors: list[CompileError] = []
    for instance in definition.components:
        ref = instance.contract_ref
        key = ContractKey(ref.component_id, ref.version)
        registration = registry.get(key)
        if registration is None:
            errors.append(
                _error(
                    "#1",
                    CompileRejection.REFERENCE_NOT_FOUND,
                    instance.instance_id,
                    "contract_ref",
                    f"no component {key} is registered in the catalog",
                )
            )
            continue
        try:
            expected = contract_digest(registration.contract)
        except KernelValueError as exc:
            errors.append(_unhashable(instance.instance_id, "contract_ref", "contract", exc))
            continue
        if ref.digest != expected:
            errors.append(
                _error(
                    "#1",
                    CompileRejection.REFERENCE_NOT_FOUND,
                    instance.instance_id,
                    "contract_ref.digest",
                    f"the contract digest does not match the registered {key}"
                    f" (declared {ref.digest.hex[:12]}…, registered {expected.hex[:12]}…)",
                )
            )
            continue
        resolved[instance.instance_id] = registration
    return resolved, tuple(errors)


# --- 段2: 参照の解決 ---------------------------------------------------------


def _output_spec(
    resolved: Mapping[str, ComponentRegistration], ref: OutputRef
) -> OutputSpec | None:
    registration = resolved.get(ref.instance_id)
    if registration is None:
        return None
    return registration.contract.outputs.get(ref.output_name)


def _stage2_references(
    definition: StrategyDefinition, resolved: Mapping[str, ComponentRegistration]
) -> tuple[CompileError, ...]:
    errors: list[CompileError] = []

    for instance in definition.components:
        contract = resolved[instance.instance_id].contract
        for input_name, binding in instance.inputs.items():
            if input_name not in contract.inputs:
                errors.append(
                    _error(
                        "#1",
                        CompileRejection.REFERENCE_NOT_FOUND,
                        instance.instance_id,
                        f"inputs.{input_name}",
                        f"the contract {contract.component_id}@v{contract.version} declares no"
                        f" input named {input_name!r}",
                    )
                )
                continue
            for index, source in enumerate(binding.sources):
                if not isinstance(source, OutputRef):
                    continue
                if source.instance_id not in resolved:
                    errors.append(
                        _error(
                            "#1",
                            CompileRejection.REFERENCE_NOT_FOUND,
                            instance.instance_id,
                            f"inputs.{input_name}.sources[{index}]",
                            f"no component instance named {source.instance_id!r} exists",
                        )
                    )
                elif _output_spec(resolved, source) is None:
                    errors.append(
                        _error(
                            "#1",
                            CompileRejection.REFERENCE_NOT_FOUND,
                            instance.instance_id,
                            f"inputs.{input_name}.sources[{index}]",
                            f"{source.instance_id!r} has no output named {source.output_name!r}",
                        )
                    )

    errors.extend(_check_roles(definition, resolved))
    errors.extend(_check_validity_bindings(definition, resolved))
    return tuple(errors)


def _check_roles(
    definition: StrategyDefinition, resolved: Mapping[str, ComponentRegistration]
) -> list[CompileError]:
    errors: list[CompileError] = []
    for role, expected_type in ROLE_DATA_TYPES.items():
        ref = getattr(definition, role)
        if ref is None:
            continue
        spec = _output_spec(resolved, ref)
        if spec is None:
            errors.append(
                _error(
                    "#5",
                    CompileRejection.REFERENCE_NOT_FOUND,
                    None,
                    role,
                    f"the role points at {ref}, which does not exist",
                )
            )
            continue
        if spec.data_type != expected_type:
            errors.append(
                _error(
                    "#5",
                    CompileRejection.ROLE_MISMATCH,
                    None,
                    role,
                    f"the role requires an output of type {expected_type}, but {ref} produces"
                    f" {spec.data_type}",
                )
            )
        expected_kind = ROLE_PORT_KINDS[role]
        if spec.kind is not expected_kind:
            errors.append(
                _error(
                    "#5",
                    CompileRejection.ROLE_MISMATCH,
                    None,
                    role,
                    f"the role requires a {expected_kind.value} output, but {ref} is"
                    f" {spec.kind.value} (D05 §4.2)",
                )
            )

    has_filter = definition.execution_filter is not None
    wants_confirmation = isinstance(definition.entry_policy, AwaitConfirmation)
    if has_filter != wants_confirmation:
        errors.append(
            _error(
                "#5",
                CompileRejection.ROLE_MISMATCH,
                None,
                "entry_policy",
                "execution_filter and entry_policy must agree: no filter means ImmediateEntry,"
                " a filter means AwaitConfirmation"
                f" (filter={'set' if has_filter else 'none'},"
                f" policy={type(definition.entry_policy).__name__})",
            )
        )
    errors.extend(_check_start_bar_declaration(definition, resolved))
    return errors


def _check_start_bar_declaration(
    definition: StrategyDefinition, resolved: Mapping[str, ComponentRegistration]
) -> list[CompileError]:
    """確認部品が開始足の扱いを宣言していることを確かめる（D04 §12 #8、D05 §5.6 の検査 a）。

    `execution_filter` 役割が指す出力の持ち主の契約が `include_start_bar`（真偽値、既定値
    なし）を持ち、使用箇所がその値を明示していなければならない。開始足で確認を始めるかどうか
    は戦略の意図であり、契約の既定値や実装の既定に委ねない（上位設計書 §4.3.13）。値の型は
    段3 のパラメータの解決が確かめる。
    """
    ref = definition.execution_filter
    if ref is None or ref.instance_id not in resolved:
        return []
    contract = resolved[ref.instance_id].contract
    spec = contract.parameters.get(INCLUDE_START_BAR)
    if spec is None or spec.value_type is not ParameterType.BOOL or spec.default is not None:
        return [
            _error(
                "#8",
                CompileRejection.ROLE_MISMATCH,
                None,
                "execution_filter",
                f"the confirmation component {contract.component_id}@v{contract.version} must"
                f" declare a boolean parameter {INCLUDE_START_BAR!r} without a default, so that"
                " each use states whether the start bar counts (D05 §4.8)",
            )
        ]
    instance = next(item for item in definition.components if item.instance_id == ref.instance_id)
    if INCLUDE_START_BAR not in instance.parameters:
        return [
            _error(
                "#8",
                CompileRejection.ROLE_MISMATCH,
                ref.instance_id,
                f"parameters.{INCLUDE_START_BAR}",
                f"the confirmation component must state {INCLUDE_START_BAR!r} explicitly"
                " (D05 §4.8)",
            )
        ]
    return []


def _check_validity_bindings(
    definition: StrategyDefinition, resolved: Mapping[str, ComponentRegistration]
) -> list[CompileError]:
    """有効性束縛が条件の成否を出す出力を指すことを確かめる（D04 §10.2・§12 #5）。"""
    errors: list[CompileError] = []
    for index, binding in enumerate(definition.opportunity_validity.bindings):
        spec = _output_spec(resolved, binding.source)
        field_path = f"opportunity_validity.bindings[{index}].source"
        if spec is None:
            errors.append(
                _error(
                    "#5",
                    CompileRejection.REFERENCE_NOT_FOUND,
                    None,
                    field_path,
                    f"the validity binding points at {binding.source}, which does not exist",
                )
            )
            continue
        if spec.data_type != datatypes.CONDITION_STATE_V1:
            errors.append(
                _error(
                    "#5",
                    CompileRejection.ROLE_MISMATCH,
                    None,
                    field_path,
                    "a validity binding must point at an output of type"
                    f" {datatypes.CONDITION_STATE_V1}, but {binding.source} produces"
                    f" {spec.data_type}",
                )
            )
        elif spec.kind is not PortKind.VALUE:
            # ランタイムが読み直せるのは繰り返し参照する値の最新出力だけである（D05 §6.5）。
            # 配送イベントの出力を束縛に書くと、宣言は通るのに条件がいちども効かない。
            errors.append(
                _error(
                    "#5",
                    CompileRejection.ROLE_MISMATCH,
                    None,
                    field_path,
                    "a validity binding must point at a VALUE output; the runtime keeps only"
                    f" the latest VALUE output per reference, so a {spec.kind.value} output"
                    " would never constrain an opportunity (D05 §6.5)",
                )
            )
    # 段階2 は発注要求まで有効であり続けることを求める束縛に `Error` を書いた宣言をここで
    # 拒否していた（D04 §6.3 v1.8）。段階3 で再検査の記録（`ValidityRecheck`、D05 §7.3）が
    # 失敗の書き先になったので解除した（D05 §5.6）。
    return errors


# --- 段3: パラメータの解決 ---------------------------------------------------


def _stage3_parameters(
    definition: StrategyDefinition, resolved: Mapping[str, ComponentRegistration]
) -> tuple[dict[str, dict[str, ResolvedParameter]], tuple[CompileError, ...]]:
    table: dict[str, dict[str, ResolvedParameter]] = {}
    errors: list[CompileError] = []
    for instance in definition.components:
        contract = resolved[instance.instance_id].contract
        resolved_for_instance, instance_errors = _resolve_instance_parameters(instance, contract)
        table[instance.instance_id] = resolved_for_instance
        errors.extend(instance_errors)
    if errors:
        return table, tuple(errors)
    errors.extend(_resolve_parameter_refs(definition, resolved, table))
    if errors:
        return table, tuple(errors)
    errors.extend(_check_parameter_constraints(definition, resolved, table))
    return table, tuple(errors)


def _check_parameter_constraints(
    definition: StrategyDefinition,
    resolved: Mapping[str, ComponentRegistration],
    parameters: Mapping[str, Mapping[str, ResolvedParameter]],
) -> list[CompileError]:
    """パラメータどうしの関係を確かめる（D04 §12 #12、D05 §4.1・§5.6 の検査 e、Q22 決定）。

    各パラメータが自分の範囲を満たし、パラメータ参照が解決できたあとに、部品の登録が持つ
    検証の純粋関数を**1回だけ**呼ぶ。`True` 以外が返った場合も、関数が例外で終わった場合も
    拒否する。黙って通す経路を作らない（D05 §5.2）。
    """
    errors: list[CompileError] = []
    for instance in definition.components:
        constraint = resolved[instance.instance_id].parameter_constraint
        if constraint is None:
            continue
        values = parameters[instance.instance_id]
        shown = ", ".join(
            f"{name}={values[name].value.value!r}" for name in constraint.reads if name in values
        )
        try:
            holds = constraint.check(values)
        except Exception as exc:  # noqa: BLE001 - 関数の失敗はすべて拒否に変える（D05 §5.6 の検査 e）
            errors.append(
                _error(
                    "#12",
                    CompileRejection.PARAMETER_INVALID,
                    instance.instance_id,
                    "parameters",
                    f"{constraint.message} (the relation could not be checked for {shown}:"
                    f" {type(exc).__name__}: {exc})",
                )
            )
            continue
        if holds is not True:
            errors.append(
                _error(
                    "#12",
                    CompileRejection.PARAMETER_INVALID,
                    instance.instance_id,
                    "parameters",
                    f"{constraint.message} (got {shown})",
                )
            )
    return errors


def _resolve_instance_parameters(
    instance: ComponentInstance, contract: ComponentContract
) -> tuple[dict[str, ResolvedParameter], list[CompileError]]:
    errors: list[CompileError] = []
    resolved: dict[str, ResolvedParameter] = {}

    for name in instance.parameters:
        if name not in contract.parameters:
            errors.append(
                _error(
                    "#3",
                    CompileRejection.PARAMETER_INVALID,
                    instance.instance_id,
                    f"parameters.{name}",
                    f"the contract {contract.component_id}@v{contract.version} declares no"
                    f" parameter named {name!r}",
                )
            )

    for name, spec in contract.parameters.items():
        value = instance.parameters.get(name, spec.default)
        field_path = f"parameters.{name}"
        if value is None:
            errors.append(
                _error(
                    "#3",
                    CompileRejection.PARAMETER_INVALID,
                    instance.instance_id,
                    field_path,
                    f"parameter {name!r} has no value and the contract declares no default",
                )
            )
            continue
        if parameter_value_of(value) is not spec.value_type:
            errors.append(
                _error(
                    "#3",
                    CompileRejection.PARAMETER_INVALID,
                    instance.instance_id,
                    field_path,
                    f"parameter {name!r} must be a {spec.value_type.value} value, got {value!r}",
                )
            )
            continue
        if spec.allowed_values is not None and value not in spec.allowed_values:
            allowed = ", ".join(repr(item.value) for item in spec.allowed_values)
            errors.append(
                _error(
                    "#3",
                    CompileRejection.PARAMETER_INVALID,
                    instance.instance_id,
                    field_path,
                    f"parameter {name!r} must be one of {allowed}, got {value.value!r}",
                )
            )
            continue
        if spec.bounds is not None and isinstance(value, (IntValue, FloatValue)):
            if not spec.bounds.contains(value.value):
                errors.append(
                    _error(
                        "#3",
                        CompileRejection.PARAMETER_INVALID,
                        instance.instance_id,
                        field_path,
                        f"parameter {name!r} must lie in {spec.bounds}, got {value.value}",
                    )
                )
                continue
        resolved[name] = ResolvedParameter(
            name=name,
            value=value,
            unit=spec.unit,
            decimal_value=_decimal_value(value, spec.unit),
        )
    return resolved, errors


def _decimal_value(value: ParameterValue, unit: UnitRef | None) -> Decimal | None:
    """比率・価格・pips の浮動小数を厳密な10進数へ変換する（D05 §4.4）。

    `repr` の最短往復表現を経由するのは、`Decimal(float)` が二進浮動小数の誤差をそのまま
    持ち込むためである（ADR-0012・D02 §4.6）。
    """
    if unit is None or unit not in _DECIMAL_UNITS:
        return None
    if isinstance(value, FloatValue):
        return decimal_from_str(repr(value.value))
    if isinstance(value, IntValue):
        return decimal_from_str(str(value.value))
    return None


def _resolve_parameter_refs(
    definition: StrategyDefinition,
    resolved: Mapping[str, ComponentRegistration],
    parameters: Mapping[str, Mapping[str, ResolvedParameter]],
) -> list[CompileError]:
    """窓とウォームアップのパラメータ参照を具体値へ解決できることを確かめる（D04 §12 #3）。"""
    errors: list[CompileError] = []
    for instance in definition.components:
        contract = resolved[instance.instance_id].contract
        for input_name, spec in contract.inputs.items():
            on_missing = getattr(spec.read_spec, "on_missing", None)
            if isinstance(on_missing, UsePrevious):
                lookback = on_missing.max_lookback
                if isinstance(lookback, BarsWindow) and isinstance(lookback.count, ParameterRef):
                    error = _resolve_bars_reference(
                        instance.instance_id,
                        f"inputs.{input_name}.read_spec.on_missing.max_lookback.count",
                        lookback.count,
                        parameters[instance.instance_id],
                    )
                    if error is not None:
                        errors.append(error)
            if not isinstance(spec.read_spec, HistoryWindow):
                continue
            window = spec.read_spec.window
            if isinstance(window, BarsWindow) and isinstance(window.count, ParameterRef):
                error = _resolve_bars_reference(
                    instance.instance_id,
                    f"inputs.{input_name}.window.count",
                    window.count,
                    parameters[instance.instance_id],
                )
                if error is not None:
                    errors.append(error)
        warmup = contract.temporal_constraints.warmup
        if warmup is not None and isinstance(warmup.bars, ParameterRef):
            error = _resolve_bars_reference(
                instance.instance_id,
                "temporal_constraints.warmup.bars",
                warmup.bars,
                parameters[instance.instance_id],
            )
            if error is not None:
                errors.append(error)
    return errors


def _resolve_bars_reference(
    instance_id: str,
    field_path: str,
    reference: ParameterRef,
    parameters: Mapping[str, ResolvedParameter],
) -> CompileError | None:
    parameter = parameters.get(reference.parameter_name)
    if parameter is None:
        return _error(
            "#3",
            CompileRejection.PARAMETER_INVALID,
            instance_id,
            field_path,
            f"parameter reference {reference} cannot be resolved",
        )
    if not isinstance(parameter.value, IntValue) or parameter.value.value < 1:
        return _error(
            "#3",
            CompileRejection.PARAMETER_INVALID,
            instance_id,
            field_path,
            f"parameter reference {reference} must resolve to an integer of at least 1,"
            f" got {parameter.value!r}",
        )
    return None


# --- 段4: 銘柄の伝播 ---------------------------------------------------------


def _stage4_symbols(
    definition: StrategyDefinition, resolved: Mapping[str, ComponentRegistration]
) -> tuple[dict[str, Symbol | None], tuple[CompileError, ...]]:
    """銘柄をグラフ上に伝播させ、使用箇所ごとに1つに定まることを確かめる（D04 §5）。"""
    errors: list[CompileError] = []
    found: dict[str, set[Symbol]] = {}
    for instance in definition.components:
        contract = resolved[instance.instance_id].contract
        symbols: set[Symbol] = set()
        for binding in instance.inputs.values():
            for source in binding.sources:
                if isinstance(source, MarketDataRef):
                    symbols.add(source.series.symbol)
        for trigger in instance.evaluation.triggers:
            if isinstance(trigger, OnBarClose):
                symbols.add(trigger.series.symbol)
        warmup = contract.temporal_constraints.warmup
        if warmup is not None:
            symbols.add(warmup.series.symbol)
        found[instance.instance_id] = symbols

    # 上流から下流へ伝播させる。辺の本数は有限なので、変化が止まるまで繰り返せば収束する。
    changed = True
    while changed:
        changed = False
        for instance in definition.components:
            for binding in instance.inputs.values():
                for source in binding.sources:
                    if not isinstance(source, OutputRef):
                        continue
                    upstream = found.get(source.instance_id, set())
                    if not upstream.issubset(found[instance.instance_id]):
                        found[instance.instance_id] |= upstream
                        changed = True

    symbols_by_instance: dict[str, Symbol | None] = {}
    for instance_id, symbols in found.items():
        if len(symbols) > 1:
            names = ", ".join(sorted(str(item) for item in symbols))
            errors.append(
                _error(
                    "#2",
                    CompileRejection.TYPE_MISMATCH,
                    instance_id,
                    "inputs",
                    f"a component instance must resolve to a single symbol, got {names}"
                    " (multi-symbol strategies are stage 6 / D10)",
                )
            )
            symbols_by_instance[instance_id] = None
            continue
        symbols_by_instance[instance_id] = next(iter(symbols), None)

    errors.extend(_check_priceless_instances(definition, resolved, symbols_by_instance))
    if errors:
        return symbols_by_instance, tuple(errors)

    all_symbols = {symbol for symbol in symbols_by_instance.values() if symbol is not None}
    if len(all_symbols) != 1:
        names = ", ".join(sorted(str(item) for item in all_symbols)) or "none"
        errors.append(
            _error(
                "#2",
                CompileRejection.TYPE_MISMATCH,
                None,
                "components",
                f"a strategy must resolve to exactly one symbol, got {names}",
            )
        )
    return symbols_by_instance, tuple(errors)


def _check_priceless_instances(
    definition: StrategyDefinition,
    resolved: Mapping[str, ComponentRegistration],
    symbols: Mapping[str, Symbol | None],
) -> list[CompileError]:
    """銘柄の決まらない使用箇所は価格の出力を持てない（D04 §5）。"""
    price_types = {datatypes.PRICE_V1, datatypes.PRICE_OFFSET_V1}
    errors: list[CompileError] = []
    for instance in definition.components:
        if symbols.get(instance.instance_id) is not None:
            continue
        contract = resolved[instance.instance_id].contract
        for output_name, spec in contract.outputs.items():
            if spec.data_type in price_types:
                errors.append(
                    _error(
                        "#2",
                        CompileRejection.TYPE_MISMATCH,
                        instance.instance_id,
                        f"outputs.{output_name}",
                        f"no symbol reaches this component instance, so it cannot produce"
                        f" {spec.data_type} (D04 §5)",
                    )
                )
    return errors


# --- 段5: 型と接続 -----------------------------------------------------------

#: 口の区分と参照元ごとに許す読み方（D04 §6.1）。
_ALLOWED_READ_SPECS: Mapping[tuple[PortKind, str], tuple[type, ...]] = {
    (PortKind.VALUE, "OUTPUT"): (LatestAvailable, HistoryWindow),
    (PortKind.VALUE, "MARKET_DATA"): (LatestAvailable, HistoryWindow),
    (PortKind.VALUE, "RUNTIME_INPUT"): (CurrentContext,),
    (PortKind.EVENT, "OUTPUT"): (DeliveredEvent,),
}


def _stage5_types(
    definition: StrategyDefinition,
    resolved: Mapping[str, ComponentRegistration],
    parameters: Mapping[str, Mapping[str, ResolvedParameter]],
) -> tuple[dict[str, dict[str, InputPlan]], tuple[CompileError, ...]]:
    plans: dict[str, dict[str, InputPlan]] = {}
    errors: list[CompileError] = []
    for instance in definition.components:
        contract = resolved[instance.instance_id].contract
        instance_plans: dict[str, InputPlan] = {}
        for input_name, spec in contract.inputs.items():
            binding = instance.inputs.get(input_name)
            if binding is None:
                errors.append(
                    _error(
                        "#2",
                        CompileRejection.TYPE_MISMATCH,
                        instance.instance_id,
                        f"inputs.{input_name}",
                        f"input {input_name!r} is declared by the contract but has no binding"
                        f" (arity requires at least {spec.arity.min_count})",
                    )
                )
                continue
            if not spec.arity.allows(len(binding.sources)):
                errors.append(
                    _error(
                        "#2",
                        CompileRejection.TYPE_MISMATCH,
                        instance.instance_id,
                        f"inputs.{input_name}",
                        f"input {input_name!r} accepts {spec.arity} sources,"
                        f" got {len(binding.sources)}",
                    )
                )
                continue
            sources, source_errors = _resolve_sources(
                instance.instance_id, input_name, spec, binding.sources, resolved
            )
            errors.extend(source_errors)
            if source_errors:
                continue
            instance_plans[input_name] = InputPlan(
                input_name=input_name,
                data_type=spec.data_type,
                kind=spec.kind,
                read_spec=spec.read_spec,
                sources=sources,
                resolved_window=_resolved_window(spec, parameters[instance.instance_id]),
                resolved_max_lookback=_resolved_max_lookback(
                    spec, parameters[instance.instance_id]
                ),
            )
        plans[instance.instance_id] = instance_plans
    return plans, tuple(errors)


def _resolve_sources(
    instance_id: str,
    input_name: str,
    spec: InputSpec,
    sources: tuple[object, ...],
    resolved: Mapping[str, ComponentRegistration],
) -> tuple[tuple[ResolvedSource, ...], list[CompileError]]:
    errors: list[CompileError] = []
    out: list[ResolvedSource] = []
    for index, source in enumerate(sources):
        field_path = f"inputs.{input_name}.sources[{index}]"
        if isinstance(source, OutputRef):
            upstream = _output_spec(resolved, source)
            if upstream is None:  # pragma: no cover - 段2 が先に拒否する
                continue
            if upstream.data_type != spec.data_type:
                errors.append(
                    _error(
                        "#2",
                        CompileRejection.TYPE_MISMATCH,
                        instance_id,
                        field_path,
                        f"input {input_name!r} reads {spec.data_type}, but {source} produces"
                        f" {upstream.data_type}",
                    )
                )
            if upstream.kind is not spec.kind:
                errors.append(
                    _error(
                        "#2",
                        CompileRejection.TYPE_MISMATCH,
                        instance_id,
                        field_path,
                        f"input {input_name!r} is a {spec.kind.value} port, but {source} is"
                        f" {upstream.kind.value} (D04 §5)",
                    )
                )
            out.append(ResolvedOutputSource(source.instance_id, source.output_name))
        elif isinstance(source, MarketDataRef):
            expected = datatypes.MARKET_DATA_FIELD_TYPES[source.field]
            if expected != spec.data_type:
                errors.append(
                    _error(
                        "#2",
                        CompileRejection.TYPE_MISMATCH,
                        instance_id,
                        field_path,
                        f"input {input_name!r} reads {spec.data_type}, but market data field"
                        f" {source.field.value} is {expected}",
                    )
                )
            if spec.kind is not PortKind.VALUE:
                errors.append(
                    _error(
                        "#2",
                        CompileRejection.TYPE_MISMATCH,
                        instance_id,
                        field_path,
                        "market data is a VALUE source, so it cannot feed a"
                        f" {spec.kind.value} port (D04 §5)",
                    )
                )
            out.append(ResolvedMarketSource(source.series, source.field))
        elif isinstance(source, RuntimeInputRef):
            expected = datatypes.RUNTIME_TARGET_TYPES[source.target]
            if expected != spec.data_type:
                errors.append(
                    _error(
                        "#2",
                        CompileRejection.TYPE_MISMATCH,
                        instance_id,
                        field_path,
                        f"input {input_name!r} reads {spec.data_type}, but"
                        f" {source.target.value} supplies {expected}",
                    )
                )
            out.append(ResolvedContextSource(source.target))
        else:  # pragma: no cover - 宣言型が3区分に限っている
            continue

        allowed = _ALLOWED_READ_SPECS.get((spec.kind, str(getattr(source, "kind", ""))))
        if allowed is None or not isinstance(spec.read_spec, allowed):
            errors.append(
                _error(
                    "#2",
                    CompileRejection.TYPE_MISMATCH,
                    instance_id,
                    field_path,
                    f"a {spec.kind.value} port fed by {getattr(source, 'kind', '?')} may not be"
                    f" read as {type(spec.read_spec).__name__} (D04 §6.1)",
                )
            )
    return tuple(out), errors


def _resolved_window(
    spec: InputSpec, parameters: Mapping[str, ResolvedParameter]
) -> BarsWindow | DurationWindow | None:
    """パラメータ参照を解決した窓を返す（D05 §5.3）。窓を使わない読み方では `None`。"""
    if not isinstance(spec.read_spec, HistoryWindow):
        return None
    return _resolve_window(spec.read_spec.window, parameters)


def _resolved_max_lookback(
    spec: InputSpec, parameters: Mapping[str, ResolvedParameter]
) -> BarsWindow | DurationWindow | None:
    """遡り（`UsePrevious`）の上限をパラメータ参照を解決した窓で返す（D05 §5.3・§6.9）。

    2026-09-24 の人間の決定により、解決値をコンパイル結果（入力の計画）に載せる。ランタイムは
    これを読み、パラメータを読み直さない。遡りでない欠損方針では `None`。
    """
    on_missing = getattr(spec.read_spec, "on_missing", None)
    if not isinstance(on_missing, UsePrevious):
        return None
    return _resolve_window(on_missing.max_lookback, parameters)


def _resolve_window(
    window: BarsWindow | DurationWindow, parameters: Mapping[str, ResolvedParameter]
) -> BarsWindow | DurationWindow:
    """本数のパラメータ参照を具体値へ置き換えた窓を返す。解決できることは段3 が確かめ済み。"""
    if isinstance(window, BarsWindow) and isinstance(window.count, ParameterRef):
        parameter = parameters[window.count.parameter_name]
        assert isinstance(parameter.value, IntValue)  # noqa: S101 - 段3 が保証する
        return BarsWindow(count=parameter.value.value)
    return window


# --- 段6: 出力仕様の付随条件 -------------------------------------------------


def _stage6_output_specs(
    definition: StrategyDefinition, resolved: Mapping[str, ComponentRegistration]
) -> tuple[CompileError, ...]:
    errors: list[CompileError] = []
    for instance in definition.components:
        contract = resolved[instance.instance_id].contract
        produces_opportunity = False
        for output_name, spec in contract.outputs.items():
            field_path = f"outputs.{output_name}"
            is_opportunity = spec.data_type == datatypes.OPPORTUNITY_V1
            produces_opportunity = produces_opportunity or is_opportunity
            if is_opportunity:
                if spec.retrigger_mode is None:
                    errors.append(
                        _error(
                            "#6b",
                            CompileRejection.OUTPUT_SPEC_INVALID,
                            instance.instance_id,
                            field_path,
                            "an opportunity output must declare a retrigger mode (EDGE or LEVEL)",
                        )
                    )
                elif spec.retrigger_mode is RetriggerMode.EDGE:
                    errors.extend(_check_edge_state(instance.instance_id, field_path, contract))
            else:
                if spec.retrigger_mode is not None:
                    errors.append(
                        _error(
                            "#6b",
                            CompileRejection.OUTPUT_SPEC_INVALID,
                            instance.instance_id,
                            field_path,
                            "only an opportunity output may declare a retrigger mode, got"
                            f" {spec.retrigger_mode.value}",
                        )
                    )
                if spec.reference_schema:
                    errors.append(
                        _error(
                            "#6b",
                            CompileRejection.OUTPUT_SPEC_INVALID,
                            instance.instance_id,
                            field_path,
                            "only an opportunity output may declare a reference schema, got"
                            f" {sorted(spec.reference_schema)}",
                        )
                    )
        if produces_opportunity:
            errors.extend(_check_opportunity_triggers(definition, instance))
        errors.extend(_check_state_initializer(instance.instance_id, contract))
    return tuple(errors)


#: `EDGE` の出力を持つ契約が状態に使えるデータ型（D04 §10.4・§12 #6b）。
_EDGE_STATE_TYPES: Final = frozenset(
    {datatypes.CONDITION_STATE_V1, datatypes.SIDE_CONDITION_STATE_V1}
)


def _check_edge_state(
    instance_id: str, field_path: str, contract: ComponentContract
) -> list[CompileError]:
    """`EDGE` の契約が直前の成立を保持できる状態を宣言していることを確かめる（D04 §10.4）。

    初期値の項目と型そのものの検査は `_check_state_initializer` が全契約に対して行う。
    ここで見るのは「`EDGE` には条件の成否を表す状態が要る」という追加の要求だけである。
    条件の成否を表す型は、真偽 1 つの `condition_state@v1` と、買いと売りの成否を別々に持つ
    `side_condition_state@v1`（D04 §10.4 v1.19、D45 §5.1.1）の 2 つ。
    """
    state_spec = contract.state_spec
    if state_spec is None or state_spec.state_type not in _EDGE_STATE_TYPES:
        return [
            _error(
                "#6b",
                CompileRejection.OUTPUT_SPEC_INVALID,
                instance_id,
                field_path,
                "an EDGE opportunity output requires a state of type"
                f" {' or '.join(sorted(str(item) for item in _EDGE_STATE_TYPES))}"
                " to remember the previous evaluation"
                f" (got {state_spec.state_type if state_spec else 'no state'})",
            )
        ]
    if not isinstance(state_spec.initial, LiteralInitialState):
        return [
            _error(
                "#6b",
                CompileRejection.OUTPUT_SPEC_INVALID,
                instance_id,
                field_path,
                "an EDGE opportunity output requires its initial state to be written out"
                " in the declaration",
            )
        ]
    return []


def _check_state_initializer(instance_id: str, contract: ComponentContract) -> list[CompileError]:
    """宣言した初期値が状態型の項目と型に一致することを確かめる（D04 §9.1）。

    再武装の宣言（`EDGE`）に限らず、**状態を宣言するすべての契約**に適用する。初期値は宣言に
    書き切り、実装側の既定値に委ねないと決めているので（D04 §9.1）、書き間違いは run が
    始まる前に分かるほうがよい。ここで見なければ、ランタイムの組み立て時に状態を作ろうと
    した時点で落ちる。

    **内容型が既定値を持つ項目は省いてよい**（D04 §9.1 v1.18。2026-12-04 の人間の決定
    「検査を少し緩める」、D36 §4.2）。既定値は `records` の型の定義に1つだけあり、部品の
    実装には無いので、同じ宣言から同じ初期状態になる性質は保たれる。既定値の無い項目は
    今までどおり必ず宣言し、内容型に無い項目の宣言は拒否する。素の値で書けない型の項目
    （並び・時刻など）を宣言に書いた場合も拒否する（内容型を作れず run の開始で落ちるため）。
    """
    state_spec = contract.state_spec
    if state_spec is None:
        return []
    field_path = "state_spec.initial"
    payload_types = payload_type_for(state_spec.state_type)
    if not payload_types:
        return [
            _error(
                "#6b",
                CompileRejection.OUTPUT_SPEC_INVALID,
                instance_id,
                "state_spec.state_type",
                f"state type {state_spec.state_type} has no runtime payload type (D05 §4.2)",
            )
        ]
    content_fields = dataclass_fields(payload_types[0])
    expected = {
        item.name: _INITIAL_VALUE_TYPES.get(_type_name(item.type)) for item in content_fields
    }
    required = {
        item.name
        for item in content_fields
        if item.default is MISSING and item.default_factory is MISSING
    }
    values = state_spec.initial.values
    if not required <= set(values) <= set(expected):
        return [
            _error(
                "#6b",
                CompileRejection.OUTPUT_SPEC_INVALID,
                instance_id,
                field_path,
                f"the initial state must declare {sorted(required)} and may also declare"
                f" {sorted(set(expected) - required)} (fields with a default),"
                f" got {sorted(values)}",
            )
        ]
    errors: list[CompileError] = []
    for name, value_type in expected.items():
        if name not in values:
            continue
        if value_type is None:
            # 素の値（真偽値・整数・小数・文字列）で書けない項目（並び・時刻・点など）は、
            # 宣言に書いても内容型を作れない。省いて既定値に任せるほかない（D04 §9.1 v1.18）。
            errors.append(
                _error(
                    "#6b",
                    CompileRejection.OUTPUT_SPEC_INVALID,
                    instance_id,
                    field_path,
                    f"the initial state field {name!r} cannot be written as a literal;"
                    " leave it out so that it takes its default",
                )
            )
            continue
        if not isinstance(values[name], value_type):
            errors.append(
                _error(
                    "#6b",
                    CompileRejection.OUTPUT_SPEC_INVALID,
                    instance_id,
                    field_path,
                    f"the initial state field {name!r} must be a {value_type.__name__},"
                    f" got {values[name]!r}",
                )
            )
    return errors


def _type_name(annotation: object) -> str:
    """フィールドの型注釈から素の型名を取り出す。"""
    if isinstance(annotation, type):
        return annotation.__name__
    return str(annotation)


def _check_opportunity_triggers(
    definition: StrategyDefinition, instance: ComponentInstance
) -> list[CompileError]:
    """取引機会を出す使用箇所が対象区間を決められることを確かめる（D05 §6.2 の手順3）。

    対象区間の出どころは起動条件で決まる（D05 §6.2 の手順3）。足の確定は自分の区間を持ち、
    実行時イベントは区間を持たず（約定は足の区間に属さない）、**入力イベントは上流の要求から
    引き継ぐ**。したがって「区間を持たない」性質は入力イベントの連鎖を伝って下流へ伝わる。
    起動条件が**1つでも**区間を持たなければ、その起動から出た取引機会は対象区間を決められず、
    実行時に必ず失敗する。宣言から読めない失敗を残さないよう、ここで拒否する。
    """
    provenance = _IntervalProvenance(definition)
    errors: list[CompileError] = []
    for trigger in instance.evaluation.triggers:
        origin = provenance.missing_origin(instance.instance_id, trigger)
        if origin is None:
            continue
        via = (
            "starts from a runtime event"
            if origin == instance.instance_id
            else f"starts from an input event whose upstream {origin!r} has no signal interval"
        )
        errors.append(
            _error(
                "#6b",
                CompileRejection.OUTPUT_SPEC_INVALID,
                instance.instance_id,
                f"evaluation.{trigger.name}",
                f"a component that produces opportunities cannot be started this way: it {via};"
                " the opportunity would have no signal interval (D05 §6.2)",
            )
        )
    return errors


class _IntervalProvenance:
    """対象区間を持つ起動かどうかを、入力イベントの連鎖をたどって判定する（D05 §6.2 の手順3）。

    閉路は依存グラフの段が拒否する（D05 §5.4）。ここでは閉路に入ったら「判定できない」として
    扱い、同じ閉路を二重に報告しない。
    """

    def __init__(self, definition: StrategyDefinition) -> None:
        self._instances = {item.instance_id: item for item in definition.components}
        self._resolved: dict[str, str | None] = {}

    def missing_origin(self, instance_id: str, trigger: EvaluationTrigger) -> str | None:
        """区間を持たない起点の使用箇所 ID。区間を持つなら `None`。"""
        return self._for_trigger(instance_id, trigger, frozenset())

    def _for_trigger(
        self, instance_id: str, trigger: EvaluationTrigger, visiting: frozenset[str]
    ) -> str | None:
        if isinstance(trigger, OnRuntimeEvent):
            return instance_id
        if not isinstance(trigger, OnInputEvent):
            return None
        instance = self._instances.get(instance_id)
        if instance is None:  # pragma: no cover - 段2 が参照の存在を先に検査する
            return None
        binding = instance.inputs.get(trigger.input_name)
        if binding is None:  # pragma: no cover - 段2 が接続の存在を先に検査する
            return None
        for source in binding.sources:
            if not isinstance(source, OutputRef):
                continue
            origin = self._for_instance(source.instance_id, visiting | {instance_id})
            if origin is not None:
                return origin
        return None

    def _for_instance(self, instance_id: str, visiting: frozenset[str]) -> str | None:
        if instance_id in visiting:
            return None
        if instance_id in self._resolved:
            return self._resolved[instance_id]
        instance = self._instances.get(instance_id)
        if instance is None:  # pragma: no cover - 段2 が参照の存在を先に検査する
            return None
        origin: str | None = None
        for trigger in instance.evaluation.triggers:
            found = self._for_trigger(instance_id, trigger, visiting)
            if found is not None:
                origin = found
                break
        self._resolved[instance_id] = origin
        return origin


# --- 段7: 評価スケジュール ---------------------------------------------------


def _matches(trigger: EvaluationTrigger, allowed: AllowedTrigger) -> bool:
    if isinstance(trigger, OnBarClose) and isinstance(allowed, AllowedBarClose):
        return allowed.allows_timeframe(trigger.series.timeframe)
    if isinstance(trigger, OnInputEvent) and isinstance(allowed, AllowedInputEvent):
        return trigger.input_name in allowed.input_names
    if isinstance(trigger, OnRuntimeEvent) and isinstance(allowed, AllowedRuntimeEvent):
        return trigger.event in allowed.events
    return False


def _stage7_schedules(
    definition: StrategyDefinition, resolved: Mapping[str, ComponentRegistration]
) -> tuple[CompileError, ...]:
    errors: list[CompileError] = []
    for instance in definition.components:
        contract = resolved[instance.instance_id].contract
        spec = contract.evaluation_spec
        for trigger in instance.evaluation.triggers:
            if not any(_matches(trigger, allowed) for allowed in spec.allowed):
                errors.append(
                    _error(
                        "#4",
                        CompileRejection.SCHEDULE_NOT_ALLOWED,
                        instance.instance_id,
                        f"evaluation.{trigger.name}",
                        f"the contract does not allow this trigger ({trigger.kind})",
                    )
                )
        if spec.fixed and len(instance.evaluation.triggers) != 1:
            errors.append(
                _error(
                    "#4",
                    CompileRejection.SCHEDULE_NOT_ALLOWED,
                    instance.instance_id,
                    "evaluation",
                    "the contract fixes its evaluation condition, so exactly one trigger may be"
                    f" declared, got {len(instance.evaluation.triggers)}",
                )
            )
        errors.extend(_check_required_inputs(instance, contract))
        errors.extend(_check_output_only_wait_series(instance, contract))
    errors.extend(_check_role_series(definition))
    return tuple(errors)


def _bar_close_series(instance: ComponentInstance) -> set[SeriesId]:
    triggers = instance.evaluation.triggers
    return {trigger.series for trigger in triggers if isinstance(trigger, OnBarClose)}


def _describe_series(series: set[SeriesId]) -> str:
    return ", ".join(sorted(str(item) for item in series)) or "none"


#: 足の確定の系列をただ1つに限る役割（D05 §5.6 の検査 b・g）。
#: （役割, D04 §12 の番号, 足の確定を1件以上要求するか, 理由）
_SINGLE_SERIES_ROLES: tuple[tuple[str, str, bool, str], ...] = (
    (
        "execution_filter",
        "#9",
        True,
        "the confirmation series decides the start bar and the deadline (D05 §7.7)",
    ),
    (
        "exit",
        "#14",
        False,
        "two series closing at the same decision time would issue two stop updates for the"
        " same position, and the final stop would depend on processing order (D05 §5.6)",
    ),
)


def _check_role_series(definition: StrategyDefinition) -> list[CompileError]:
    """確認部品と決済部品の足の確定の系列がただ1つであることを確かめる（D04 §12 #9・#14）。

    確認部品（検査 b）は足の確定の起動条件を1件以上持ち、その系列が1つでなければならない。
    決済部品（検査 g）は、足の確定で起動するなら、その系列が1つでなければならない。
    """
    instances = {instance.instance_id: instance for instance in definition.components}
    errors: list[CompileError] = []
    for role, check_id, required, reason in _SINGLE_SERIES_ROLES:
        ref = getattr(definition, role)
        if ref is None or ref.instance_id not in instances:
            continue
        series = _bar_close_series(instances[ref.instance_id])
        if not series and not required:
            continue
        if len(series) != 1:
            errors.append(
                _error(
                    check_id,
                    CompileRejection.SCHEDULE_NOT_ALLOWED,
                    ref.instance_id,
                    "evaluation",
                    f"the {role} component must start from bar closes of exactly one series,"
                    f" got {_describe_series(series)}; {reason}",
                )
            )
    return errors


def _check_output_only_wait_series(
    instance: ComponentInstance, contract: ComponentContract
) -> list[CompileError]:
    """出力参照だけの入力の本数の待機期限を数える系列がただ1つであることを確かめる（#15）。

    D05 §5.6 の検査 h。出力参照の入力には系列が無いため、本数で数える待機期限はその使用箇所の
    足の確定の系列で数える（D05 §6.8、Q28 決定）。系列が1つでなければ、期限に到達する判断
    時点が処理順や系列名の並びで変わる（Q30 決定）。
    """
    series = _bar_close_series(instance)
    if len(series) == 1:
        return []
    errors: list[CompileError] = []
    for input_name, spec in contract.inputs.items():
        on_missing = getattr(spec.read_spec, "on_missing", None)
        if not isinstance(on_missing, WaitForInput):
            continue
        if not isinstance(on_missing.deadline, BarsDeadline):
            continue
        binding = instance.inputs.get(input_name)
        if binding is None or not binding.sources:
            continue
        if not all(isinstance(source, OutputRef) for source in binding.sources):
            continue
        errors.append(
            _error(
                "#15",
                CompileRejection.SCHEDULE_NOT_ALLOWED,
                instance.instance_id,
                f"inputs.{input_name}",
                "an input fed only by other components' outputs waits with a deadline counted"
                " in bars, which is counted on this component's bar-close series; it must start"
                f" from bar closes of exactly one series, got {_describe_series(series)}"
                " (D05 §6.8)",
            )
        )
    return errors


def _check_required_inputs(
    instance: ComponentInstance, contract: ComponentContract
) -> list[CompileError]:
    """起動条件ごとの必須入力が、宣言済みで接続済みであることを確かめる（D04 §12 #4）。

    検査の向きは片方向である（D04 §8 v1.8）。**`required_inputs` のキーはすべて、使用箇所が
    宣言した起動条件名のどれかを指していなければならない**（余計なキーを許さない）が、逆向き
    （すべての起動条件名がキーに現れること）は求めない。`required_inputs` を持つのは契約で、
    起動条件の名前を選ぶのは使用箇所であり（D04 §3.1）、必須入力を1件も宣言しない契約
    （段階2の5部品がそうである。D05 §4.3）を使えなくしないためである。
    """
    errors: list[CompileError] = []
    trigger_names = set(instance.evaluation.names)
    for trigger_name, input_names in contract.evaluation_spec.required_inputs.items():
        if trigger_name not in trigger_names:
            errors.append(
                _error(
                    "#4",
                    CompileRejection.SCHEDULE_NOT_ALLOWED,
                    instance.instance_id,
                    "evaluation",
                    f"the contract declares required inputs for a trigger named"
                    f" {trigger_name!r}, which this instance does not declare"
                    f" (declared: {sorted(trigger_names)})",
                )
            )
            continue
        for input_name in input_names:
            if input_name not in contract.inputs:
                errors.append(
                    _error(
                        "#4",
                        CompileRejection.SCHEDULE_NOT_ALLOWED,
                        instance.instance_id,
                        f"evaluation.{trigger_name}",
                        f"required input {input_name!r} is not declared by the contract",
                    )
                )
            elif input_name not in instance.inputs:
                errors.append(
                    _error(
                        "#4",
                        CompileRejection.SCHEDULE_NOT_ALLOWED,
                        instance.instance_id,
                        f"evaluation.{trigger_name}",
                        f"required input {input_name!r} is not connected",
                    )
                )
    return errors


# --- 段8: 依存グラフ ---------------------------------------------------------


def _stage8_graph(
    definition: StrategyDefinition,
) -> tuple[tuple[str, ...], tuple[CompileError, ...]]:
    """依存グラフを組み立て、循環を検出し、評価順を導く（D04 §12 #6・#11、D05 §5.4）。

    市場状態の役割がある戦略では、市場状態から取引機会を出す使用箇所への因果辺を含めて循環を
    検出する（D05 §5.6 の検査 d）。閉路がその辺を通るなら検査の番号は #11 とする。
    """
    graph = build_dependency_graph(
        definition,
        order_role=definition.order,
        market_state_role=definition.market_state,
        trigger_role=definition.trigger,
    )
    cycle = graph.find_cycle()
    if cycle is None:
        return graph.evaluation_order(), ()
    path = " -> ".join(str(edge) for edge in cycle)
    through_market_state = any(edge.kind is EdgeKind.MARKET_STATE for edge in cycle)
    return (), (
        _error(
            "#11" if through_market_state else "#6",
            CompileRejection.DEPENDENCY_CYCLE,
            None,
            "components",
            f"the dependency graph has a cycle: {path}",
        ),
    )


# --- 段10: 組み立て ----------------------------------------------------------


def _stage10_assemble(
    definition: StrategyDefinition,
    resolved: Mapping[str, ComponentRegistration],
    parameters: Mapping[str, Mapping[str, ResolvedParameter]],
    symbols: Mapping[str, Symbol | None],
    input_plans: Mapping[str, Mapping[str, InputPlan]],
    evaluation_order: tuple[str, ...],
) -> CompileResult:
    by_id = {instance.instance_id: instance for instance in definition.components}
    components = tuple(
        CompiledComponent(
            instance_id=instance_id,
            contract_ref=by_id[instance_id].contract_ref,
            implementation_ref=resolved[instance_id].implementation_ref,
            parameters=dict(parameters[instance_id]),
            input_plans=dict(input_plans[instance_id]),
            triggers=by_id[instance_id].evaluation.triggers,
            required_inputs=dict(resolved[instance_id].contract.evaluation_spec.required_inputs),
            state_spec=resolved[instance_id].contract.state_spec,
            symbol=symbols[instance_id],
        )
        for instance_id in evaluation_order
    )
    strategy_ref = strategy_ref_for(definition)
    compiled_ref = compiled_strategy_ref(strategy_ref, evaluation_order, components)
    strategy_symbol = next(symbol for symbol in symbols.values() if symbol is not None)
    roles = CompiledRoles(
        trigger=definition.trigger,
        order=definition.order,
        protection=definition.protection,
        market_state=definition.market_state,
        execution_filter=definition.execution_filter,
        exit=definition.exit,
        confirmation=_confirmation_plan(definition, by_id, parameters),
    )
    compiled = CompiledStrategy(
        schema_version=definition.schema_version,
        strategy_ref=strategy_ref,
        compiled_ref=compiled_ref,
        symbol=strategy_symbol,
        components=components,
        evaluation_order=evaluation_order,
        roles=roles,
        entry_policy=definition.entry_policy,
        opportunity_validity=definition.opportunity_validity,
        opportunity_concurrency=definition.opportunity_concurrency,
        output_retention=_output_retention_plan(input_plans),
    )
    return CompileSucceeded(compiled=compiled)


def _confirmation_plan(
    definition: StrategyDefinition,
    by_id: Mapping[str, ComponentInstance],
    parameters: Mapping[str, Mapping[str, ResolvedParameter]],
) -> ConfirmationPlan | None:
    """検査 a・b で読んだ値を確認の計画にまとめる（D05 §5.3・§5.6・§7.7）。

    確認部品が無い戦略では `None`。ある戦略では、段2 が発注方針との整合と開始足の宣言を、
    段3 が値の型を、段7 が確認足の系列がただ1つであることを確かめ済みである。
    """
    ref = definition.execution_filter
    if ref is None:
        return None
    policy = definition.entry_policy
    assert isinstance(policy, AwaitConfirmation)  # noqa: S101 - 段2 の #5 が保証する
    (series,) = _bar_close_series(by_id[ref.instance_id])  # 段7 の #9 が保証する
    include_start_bar = parameters[ref.instance_id][INCLUDE_START_BAR].value
    assert isinstance(include_start_bar, BoolValue)  # noqa: S101 - 段2 の #8 と段3 が保証する
    return ConfirmationPlan(
        filter_instance=ref.instance_id,
        series=series,
        include_start_bar=include_start_bar.value,
        deadline=policy.deadline,
        on_deadline=policy.on_deadline,
    )


def _output_retention_plan(
    input_plans: Mapping[str, Mapping[str, InputPlan]],
) -> OutputRetentionPlan:
    """出力参照ごとの保持本数を、読み手の入力の計画から導く（D05 §6.12）。

    | 読み方 | その読み手が要求する本数 |
    |---|---|
    | 本数で数える履歴窓（`BarsWindow(n)`、当該足を除く本数 `k`） | `n + k` |
    | 最新1件（`LatestAvailable`） | 1 |

    出力参照ごとに**最大値**を採る。保持するのは繰り返し参照する値（`VALUE`）の出力だけで、
    配送イベントの読み手（`DeliveredEvent`）は数えない（D05 §6.5・§6.12）。読み手が1つも無い
    出力参照は載せない。経過時間の窓は段9 の検査 f が拒否済みなので、ここには来ない。
    """
    by_output: dict[OutputRef, int] = {}
    for plans in input_plans.values():
        for plan in plans.values():
            refs = [
                source.ref for source in plan.sources if isinstance(source, ResolvedOutputSource)
            ]
            if not refs:
                # 市場データだけを読む入力は出力を保持させない（窓の本数は市場データビューが読む）。
                continue
            if isinstance(plan.read_spec, LatestAvailable):
                wanted = 1
            elif isinstance(plan.read_spec, HistoryWindow):
                window = plan.resolved_window
                assert isinstance(window, BarsWindow)  # noqa: S101 - 段9 の #13 が保証する
                assert isinstance(window.count, int)  # noqa: S101 - 入力の計画が保証する
                wanted = window.count + plan.read_spec.exclude_latest_bars
            else:
                continue
            for ref in refs:
                by_output[ref] = max(by_output.get(ref, 0), wanted)
    return OutputRetentionPlan(by_output=by_output)
