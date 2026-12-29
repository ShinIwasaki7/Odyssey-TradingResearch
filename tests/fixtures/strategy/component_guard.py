"""すべての部品に当たる共通の守りのテストのツール（D49 §5.4、決定 D49-P4。実装 PR 1）。

部品のカタログの全登録に、次の守りを自動で当てるためのツールを置く。テストの本体は
`tests/unit/strategy/test_component_guards.py` と `test_existing_strategies_guard.py`。

守り（D49 §5.4）ごとのツール:

- 1 先読みが無い: 人工の足の列（`BASE_SERIES`）、足 t より後を書き換えた列
  （`rewrite_after`）、部品を足ごとに呼ぶ `run`、3 通りを比べる `lookahead_problems`。
- 2 既存の版が変わらない: 契約の指紋の固定の一覧の読み込み（`load_contract_pins`）と
  突き合わせ（`contract_pin_problems`）。
- 3 既存の戦略が変わらない: 戦略の宣言の固定の一覧の読み込み（`load_strategy_pins`）。
- 5 形の守り: 2 回呼んで同じ・10 進数の文脈に依らない（`determinism_problems`）、NumPy を
  使わない（`numpy_problems`）。

部品ごとの「人工の入力の作り方」（材料）は `component_materials.py` の `MATERIALS` に、
登録 1 件につき 1 つ置く（D49 §8.1 の 1）。材料の無い登録は `material_problems` が落とす。

材料の約束: 材料の `inputs_at(series, t)` は、足 t を今の足として、部品がその足の評価で
受け取る入力を作る。読んでよいのは `series[0..t]` だけで、ランタイムの読み方（最新の値・
履歴窓・今の足を除く本数）を契約どおりに写す。入力がそろわない足（準備の足りない足、
合図の無い足）は `None` を返す（その足では部品を呼ばない）。

価格はすべて人工の値で、相場のデータは読まない（ADR-0037、ADR-0041 第2項）。足の時刻は
2015 年の人工の時刻で、意味は無い。
"""

from __future__ import annotations

import ast
import importlib.util
import os
import subprocess
from collections.abc import Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_FLOOR, Context, Decimal, localcontext
from pathlib import Path
from typing import Final, Protocol

from odyssey_fx.common.money import Price, decimal_from_str
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.strategy.catalog.registry import (
    ComponentOutputs,
    ComponentRegistration,
    ContractKey,
    StatefulImplementation,
)
from odyssey_fx.strategy.compiler.compiled import ResolvedParameter
from odyssey_fx.strategy.declarations.read_spec import (
    BarsWindow,
    CurrentContext,
    DeliveredEvent,
    HistoryWindow,
    LatestAvailable,
    ParameterRef,
)
from odyssey_fx.strategy.declarations.specs import (
    BoolValue,
    FloatValue,
    InputSpec,
    IntValue,
    StrValue,
    UnitRef,
)
from odyssey_fx.strategy.declarations.state_spec import StateSpec
from odyssey_fx.strategy.records.payloads import payload_type_for
from odyssey_fx.strategy.runtime.requests import (
    ContextSnapshot,
    EventDelivery,
    ResolvedInputs,
    ValueSample,
    ValueWindow,
)

__all__ = [
    "BASE_SERIES",
    "CONTRACT_PINS",
    "UPSTREAM",
    "BaseUnreadable",
    "FIRST_END",
    "STRATEGY_PINS",
    "ContractPin",
    "GuardBar",
    "InputsAt",
    "Material",
    "StepResult",
    "PinRow",
    "StrategyPin",
    "bar_end",
    "bar_interval",
    "bool_param",
    "build_inputs",
    "comparison_base",
    "contract_pin_problems",
    "determinism_problems",
    "evaluate_steps",
    "implementation_modules",
    "initial_state",
    "int_param",
    "kept_row_problems",
    "load_contract_pins",
    "load_strategy_pins",
    "lookahead_problems",
    "material_contract_problems",
    "material_problems",
    "module_closure",
    "numpy_imports",
    "numpy_problems",
    "parse_contract_pins",
    "parse_strategy_pins",
    "ratio_param",
    "read_base_text",
    "rewrite_after",
    "run",
    "str_param",
]

HERE: Final = Path(__file__).resolve().parent

#: 契約の指紋の固定の一覧（D49 §5.4 の 2。行を足すことだけができる）。
CONTRACT_PINS: Final = HERE / "component_contract_pins.txt"

#: 今ある戦略の宣言の固定の一覧（D49 §5.4 の 3）。
STRATEGY_PINS: Final = HERE / "strategy_pins.txt"

#: 足 0 の区間の終わりの時刻（人工）。足 i の区間は [FIRST_END + (i − 1) 時間, FIRST_END + i 時間)。
FIRST_END: Final = UtcTime.from_components(2015, 1, 5, 1, 0)


def bar_end(index: int) -> UtcTime:
    """足 `index` の区間の終わりの時刻。"""
    return FIRST_END + timedelta(hours=index)


def bar_interval(index: int) -> Interval:
    """足 `index` の区間。"""
    end = bar_end(index)
    return Interval(start=end - timedelta(hours=1), end=end)


# --- 人工の足の列 -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GuardBar:
    """人工の足 1 本（始値・高値・安値・終値）。"""

    open: Price
    high: Price
    low: Price
    close: Price


def _d(text: str) -> Decimal:
    return decimal_from_str(text)


#: 列の形（向きと本数）。上げ下げを繰り返し、前半は高値と安値が切り上がり、後半は切り下がる。
#: 山と谷を覚える部品・ダウ理論・フィボナッチが、どちらの向きの形も通るようにしてある。
_SEGMENTS: Final[tuple[tuple[int, int], ...]] = (
    (1, 5),
    (-1, 3),
    (1, 6),
    (-1, 4),
    (1, 4),
    (-1, 6),
    (1, 3),
    (-1, 5),
    (1, 2),
    (-1, 6),
    (1, 4),
)

#: 1 本の動きの大きさ（順に繰り返す）。
_STEPS: Final[tuple[str, ...]] = ("0.30", "0.20", "0.40", "0.15", "0.35", "0.25")


def _make_series() -> tuple[GuardBar, ...]:
    """人工の足の列を作る。始値は前の足の終値、高値と安値は胴の外へ少しはみ出す。"""
    bars: list[GuardBar] = []
    close = _d("100.00")
    bars.append(
        GuardBar(
            open=Price(close),
            high=Price(close + _d("0.10")),
            low=Price(close - _d("0.10")),
            close=Price(close),
        )
    )
    index = 1
    for direction, count in _SEGMENTS:
        for _ in range(count):
            step = _d(_STEPS[index % len(_STEPS)])
            open_ = close
            close = open_ + step if direction > 0 else open_ - step
            wick_up = _d("0.10") + _d("0.05") * (index % 3)
            wick_down = _d("0.10") + _d("0.05") * (index % 2)
            bars.append(
                GuardBar(
                    open=Price(open_),
                    high=Price(max(open_, close) + wick_up),
                    low=Price(min(open_, close) - wick_down),
                    close=Price(close),
                )
            )
            index += 1
    return tuple(bars)


#: 守りのテストが使う人工の足の列（49 本）。
BASE_SERIES: Final[tuple[GuardBar, ...]] = _make_series()

#: 書き換えの鏡の軸（人工の価格 100 の近くを 200 − 価格 に映す）。
_MIRROR: Final = _d("200")


def _mirror(bar: GuardBar) -> GuardBar:
    """価格を上下に映す（上げは下げに、高値は安値になる）。どの値も元と違う値になる。"""
    return GuardBar(
        open=Price(_MIRROR - bar.open.value + _d("0.05")),
        high=Price(_MIRROR - bar.low.value + _d("0.05")),
        low=Price(_MIRROR - bar.high.value + _d("0.05")),
        close=Price(_MIRROR - bar.close.value + _d("0.05")),
    )


def rewrite_after(series: Sequence[GuardBar], t: int) -> tuple[GuardBar, ...]:
    """足 t より後の足を、すべて別の値に書き換えた列（足 0..t はそのまま）。"""
    return (*series[: t + 1], *(_mirror(bar) for bar in series[t + 1 :]))


# --- 材料と、部品を足ごとに呼ぶツール ---------------------------------------------------

#: 足 t の評価で部品が受け取る入力を作る（`None` はその足では呼ばない）。
InputsAt = Callable[[Sequence[GuardBar], int], ResolvedInputs | None]


@dataclass(frozen=True, slots=True)
class Material:
    """部品 1 つの守りのテストの材料（D49 §5.4 の 1・§8.1 の 1）。

    `parameters` は解決済みのパラメータ（コンパイラが作る形）。`inputs_at` は足ごとの入力。
    """

    parameters: Mapping[str, ResolvedParameter]
    inputs_at: InputsAt


def int_param(name: str, value: int) -> ResolvedParameter:
    """整数のパラメータ（本数など）。"""
    return ResolvedParameter(name=name, value=IntValue(value), unit=None, decimal_value=None)


def str_param(name: str, value: str) -> ResolvedParameter:
    """文字列のパラメータ（向きなど）。"""
    return ResolvedParameter(name=name, value=StrValue(value), unit=None, decimal_value=None)


def bool_param(name: str, value: bool) -> ResolvedParameter:
    """真偽のパラメータ。"""
    return ResolvedParameter(name=name, value=BoolValue(value), unit=None, decimal_value=None)


def ratio_param(name: str, text: str) -> ResolvedParameter:
    """比率のパラメータ（ランタイムと同じく厳密な 10 進数つき。D05 §4.4）。"""
    return ResolvedParameter(
        name=name, value=FloatValue(float(text)), unit=UnitRef.RATIO, decimal_value=_d(text)
    )


def initial_state(state_spec: StateSpec) -> object:
    """状態の初期値を宣言から作る（ランタイムの組み立てと同じ。D04 §9.1、D05 §6.5）。"""
    payload_type = payload_type_for(state_spec.state_type)[0]
    values = {
        name: value.value if isinstance(value, (BoolValue, IntValue, StrValue)) else value
        for name, value in state_spec.initial.values.items()
    }
    return payload_type(**values)


@dataclass(frozen=True, slots=True)
class StepResult:
    """足 1 本の評価の結果。

    `called` が偽なら、その足では部品を呼ばなかった（入力がそろわない）。`error` は、入力を
    作るか部品を呼ぶかで例外が出たときの型と文（そこで run を打ち切る）。
    """

    t: int
    called: bool
    outputs: Mapping[str, object] | None = None
    state: object | None = None
    error: str | None = None


def _call(
    registration: ComponentRegistration,
    inputs: ResolvedInputs,
    parameters: Mapping[str, ResolvedParameter],
    state: object | None,
) -> ComponentOutputs:
    implementation = registration.implementation
    if isinstance(implementation, StatefulImplementation):
        return implementation.evaluate(inputs, parameters, state)
    return implementation.evaluate(inputs, parameters)


def build_inputs(
    material: Material, series: Sequence[GuardBar], last: int
) -> list[ResolvedInputs | None | BaseException]:
    """足 0..last の入力を作る（例外はその足の値として残し、そこで打ち切る）。"""
    built: list[ResolvedInputs | None | BaseException] = []
    for t in range(last + 1):
        try:
            built.append(material.inputs_at(series, t))
        except Exception as error:
            built.append(error)
            break
    return built


def evaluate_steps(
    registration: ComponentRegistration,
    material: Material,
    built: Sequence[ResolvedInputs | None | BaseException],
    *,
    twice: bool = False,
) -> list[StepResult]:
    """作った入力で部品を足ごとに順に呼ぶ（状態は run の最初の初期値からつなぐ）。

    `twice` が真なら、各足で同じ入力・同じ状態のまま 2 回呼び、違えばその足を誤りとする。
    """
    state_spec = registration.contract.state_spec
    state: object | None = None if state_spec is None else initial_state(state_spec)
    steps: list[StepResult] = []
    for t, inputs in enumerate(built):
        if isinstance(inputs, BaseException):
            steps.append(StepResult(t=t, called=False, error=_describe(inputs)))
            break
        if inputs is None:
            steps.append(StepResult(t=t, called=False, state=state))
            continue
        try:
            result = _call(registration, inputs, material.parameters, state)
            if twice:
                again = _call(registration, inputs, material.parameters, state)
                if (dict(again.outputs), again.new_state) != (
                    dict(result.outputs),
                    result.new_state,
                ):
                    steps.append(
                        StepResult(t=t, called=True, error="a second call gave another result")
                    )
                    break
        except Exception as error:
            steps.append(StepResult(t=t, called=True, error=_describe(error)))
            break
        if state_spec is not None:
            state = result.new_state
        steps.append(StepResult(t=t, called=True, outputs=dict(result.outputs), state=state))
    return steps


def _describe(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


def run(
    registration: ComponentRegistration,
    material: Material,
    series: Sequence[GuardBar],
    last: int,
) -> list[StepResult]:
    """足 0..last で部品を順に呼ぶ。"""
    return evaluate_steps(registration, material, build_inputs(material, series, last))


# --- 材料が契約の読み方どおりか --------------------------------------------------------


def _window_count(spec: HistoryWindow, parameters: Mapping[str, ResolvedParameter]) -> int | None:
    window = spec.window
    if not isinstance(window, BarsWindow):
        return None
    if isinstance(window.count, ParameterRef):
        value = parameters[window.count.parameter_name].value
        assert isinstance(value, IntValue)
        return value.value
    return window.count


def _element_problems(
    name: str,
    element: object,
    spec: InputSpec,
    parameters: Mapping[str, ResolvedParameter],
    t: int,
) -> list[str]:
    """入力 1 件が、契約の読み方どおりで、足 t より後に観測した値を含まないか。"""
    now = bar_end(t)
    read = spec.read_spec
    where = f"bar {t} input {name!r}"
    if isinstance(read, LatestAvailable):
        if not isinstance(element, ValueSample):
            return [f"{where}: a latest-value input must be one value sample"]
        if element.freshness_time > now:
            return [f"{where}: the value was observed after bar {t}"]
        return []
    if isinstance(read, HistoryWindow):
        if not isinstance(element, ValueWindow):
            return [f"{where}: a history-window input must be a value window"]
        times = [sample.freshness_time for sample in element.samples]
        problems = []
        if any(later <= earlier for earlier, later in zip(times, times[1:], strict=False)):
            problems.append(f"{where}: the window is not in time order")
        count = _window_count(read, parameters)
        if count is not None and len(times) != count:
            problems.append(
                f"{where}: the window has {len(times)} bars, the contract reads {count}"
            )
        if times and times[-1] != bar_end(t - read.exclude_latest_bars):
            problems.append(
                f"{where}: the window must end at bar {t - read.exclude_latest_bars}"
                f" (exclude_latest_bars={read.exclude_latest_bars})"
            )
        return problems
    if isinstance(read, DeliveredEvent):
        return [] if isinstance(element, EventDelivery) else [f"{where}: must be a delivery"]
    if isinstance(read, CurrentContext):
        if not isinstance(element, ContextSnapshot):
            return [f"{where}: a current-context input must be a context snapshot"]
        return [] if element.read_at <= now else [f"{where}: the context was read after bar {t}"]
    return [f"{where}: the guard does not know the read spec {read!r}"]


def material_contract_problems(
    registration: ComponentRegistration,
    material: Material,
    *,
    series: Sequence[GuardBar] = BASE_SERIES,
) -> list[str]:
    """材料の入力が契約の読み方どおりか（D49 §5.4 の 1 の前提）。

    入力の名前と接続の数が契約のとおり、最新の値・文脈は足 t までに観測した値、履歴窓は
    契約の本数で、今の足から `exclude_latest_bars` 本を除いた足で終わる。材料が読み方を
    写し違えると、先読みのテストが本物の入力の形を確かめないことになるため。
    """
    contract = registration.contract
    problems: list[str] = []
    for t in range(len(series)):
        inputs = material.inputs_at(series, t)
        if inputs is None:
            continue
        extra = set(inputs.by_name) - set(contract.inputs)
        problems.extend(f"bar {t}: input {name!r} is not in the contract" for name in extra)
        for name, spec in contract.inputs.items():
            elements = inputs.by_name.get(name, ())
            arity = spec.arity
            if len(elements) < arity.min_count or (
                arity.max_count is not None and len(elements) > arity.max_count
            ):
                problems.append(f"bar {t}: input {name!r} has {len(elements)} sources")
            for element in elements:
                problems.extend(_element_problems(name, element, spec, material.parameters, t))
    return problems


# --- 守り 1: 先読みが無い --------------------------------------------------------------


def _first_difference(left: Sequence[StepResult], right: Sequence[StepResult]) -> str:
    for a, b in zip(left, right, strict=False):
        if a != b:
            return f"bar {a.t}: {a!r} != {b!r}"
    return f"length {len(left)} != {len(right)}"


def lookahead_problems(
    registration: ComponentRegistration,
    material: Material,
    *,
    series: Sequence[GuardBar] = BASE_SERIES,
    cuts: Sequence[int] | None = None,
) -> list[str]:
    """時点 t より後の足を書き換えても、t までの出力（と状態）が変わらないか（D49 §5.4 の 1）。

    列を t で切ったもの・t より後を書き換えたもの・全部の 3 通りで足 0..t を呼び、結果が完全に
    同じことを確かめる。全部の列で 1 度も出力が無い材料は、検証にならないので誤りにする。
    """
    last = len(series) - 1
    full = run(registration, material, series, last)
    problems: list[str] = []
    errors = [step for step in full if step.error is not None]
    if errors:
        problems.append(f"the full run stopped with an error at bar {errors[0].t}: {errors[0]}")
        return problems
    if not any(step.outputs for step in full):
        problems.append("the material never produced an output on the full series")
        return problems
    for t in range(last) if cuts is None else cuts:
        cut = run(registration, material, series[: t + 1], t)
        if cut != full[: t + 1]:
            problems.append(
                f"cut after bar {t}: the outputs up to bar {t} changed"
                f" ({_first_difference(cut, full[: t + 1])})"
            )
        rewritten = run(registration, material, rewrite_after(series, t), t)
        if rewritten != full[: t + 1]:
            problems.append(
                f"bars after {t} rewritten: the outputs up to bar {t} changed"
                f" ({_first_difference(rewritten, full[: t + 1])})"
            )
    return problems


# --- 守り 5: 2 回呼んで同じ・10 進数の文脈に依らない ------------------------------------

#: 実行時の 10 進数の文脈に依っていれば結果が変わるように選んだ文脈（有効桁 3・切り捨て）。
_OTHER_DECIMAL_CONTEXT: Final = Context(prec=3, rounding=ROUND_FLOOR)


def determinism_problems(
    registration: ComponentRegistration,
    material: Material,
    *,
    series: Sequence[GuardBar] = BASE_SERIES,
) -> list[str]:
    """同じ入力から同じ出力・実行時の 10 進数の文脈に依らないか（D49 §5.4 の 5）。

    入力は先に作っておき（材料の計算は文脈の外）、部品の呼び出しだけを別の文脈で行う。
    """
    built = build_inputs(material, series, len(series) - 1)
    first = evaluate_steps(registration, material, built, twice=True)
    problems: list[str] = []
    errors = [step for step in first if step.error is not None]
    if errors:
        return [f"the run stopped with an error at bar {errors[0].t}: {errors[0].error}"]
    second = evaluate_steps(registration, material, built)
    if second != first:
        problems.append(f"a second run differs ({_first_difference(second, first)})")
    with localcontext(_OTHER_DECIMAL_CONTEXT):
        other = evaluate_steps(registration, material, built)
    if other != first:
        problems.append(
            f"the result depends on the decimal context ({_first_difference(other, first)})"
        )
    return problems


# --- 守り 5: NumPy を使わない --------------------------------------------------------


def numpy_imports(source: str) -> list[str]:
    """ソースの中の NumPy の import（`import numpy` と `from numpy... import`）を返す。"""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names if alias.name.split(".")[0] == "numpy")
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module is not None
            and node.module.split(".")[0] == "numpy"
        ):
            found.append(node.module)
    return found


def _source_of(module: str) -> str | None:
    spec = importlib.util.find_spec(module)
    if spec is None or spec.origin is None or not spec.origin.endswith(".py"):
        return None
    return Path(spec.origin).read_text(encoding="utf-8")


def _is_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:
        return False


def _imported_modules(module: str, source: str) -> set[str]:
    """ソースが import する `odyssey_fx` のモジュール（相対 import も絶対名に直す）。"""
    package = module if _is_package(module) else module.rpartition(".")[0]
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".")
                anchor = ".".join(parts[: len(parts) - node.level + 1])
                base = f"{anchor}.{base}" if base else anchor
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return {name for name in names if name.startswith("odyssey_fx") and _is_module(name)}


def _is_package(module: str) -> bool:
    spec = importlib.util.find_spec(module)
    return spec is not None and spec.submodule_search_locations is not None


def module_closure(roots: Sequence[str]) -> set[str]:
    """`roots` から import をたどって届く `odyssey_fx` のモジュールの全部（`roots` を含む）。"""
    seen: set[str] = set()
    pending = list(roots)
    while pending:
        module = pending.pop()
        if module in seen:
            continue
        seen.add(module)
        source = _source_of(module)
        if source is None:
            continue
        pending.extend(_imported_modules(module, source) - seen)
    return seen


def implementation_modules(registration: ComponentRegistration) -> tuple[str, ...]:
    """登録の実装（評価の関数とパラメータの関係の関数）が置かれたモジュール。"""
    modules = [registration.implementation.evaluate.__module__]
    if registration.parameter_constraint is not None:
        modules.append(registration.parameter_constraint.check.__module__)
    return tuple(modules)


def numpy_problems(registration: ComponentRegistration) -> list[str]:
    """登録の実装と、そこから import でたどれる `odyssey_fx` のモジュールが NumPy を使わないか。"""
    problems: list[str] = []
    for module in sorted(module_closure(implementation_modules(registration))):
        source = _source_of(module)
        if source is None:
            continue
        problems.extend(f"{module} imports {name}" for name in numpy_imports(source))
    return problems


# --- 材料がそろっているか ------------------------------------------------------------


def material_problems(
    keys: Sequence[ContractKey] | set[ContractKey] | frozenset[ContractKey],
    materials: Mapping[ContractKey, Material],
) -> list[str]:
    """カタログの全登録に材料があり、材料が登録の無い鍵を指していないか（D49 §5.4）。"""
    problems = [
        f"{key} has no guard material" for key in sorted(set(keys) - set(materials), key=str)
    ]
    problems.extend(
        f"the guard material for {key} has no registration"
        for key in sorted(set(materials) - set(keys), key=str)
    )
    return problems


# --- 守り 2: 契約の指紋の固定の一覧 --------------------------------------------------


@dataclass(frozen=True, slots=True)
class ContractPin:
    """固定の一覧の 1 行（部品の名前・版・契約の指紋）。"""

    line: int
    component_id: str
    version: int
    digest: str

    @property
    def key(self) -> ContractKey:
        return ContractKey(self.component_id, self.version)

    @property
    def pinned(self) -> str:
        """固定した値（契約の指紋）。"""
        return self.digest


def _data_lines_of(content: str) -> list[tuple[int, list[str]]]:
    rows: list[tuple[int, list[str]]] = []
    for number, raw in enumerate(content.splitlines(), start=1):
        text = raw.strip()
        if not text or text.startswith("#"):
            continue
        rows.append((number, text.split()))
    return rows


def _data_lines(path: Path) -> list[tuple[int, list[str]]]:
    return _data_lines_of(path.read_text(encoding="utf-8"))


def parse_contract_pins(content: str, name: str) -> tuple[ContractPin, ...]:
    """固定の一覧の文を読む（`#` で始まる行と空行は注記）。行の形が違えば例外にする。"""
    pins: list[ContractPin] = []
    for number, fields in _data_lines_of(content):
        if len(fields) != 3 or not fields[1].isdigit():
            raise ValueError(f"{name}:{number}: expected '<component> <version> <digest>'")
        pins.append(ContractPin(number, fields[0], int(fields[1]), fields[2]))
    return tuple(pins)


def load_contract_pins(path: Path = CONTRACT_PINS) -> tuple[ContractPin, ...]:
    """固定の一覧のファイルを読む。"""
    return parse_contract_pins(path.read_text(encoding="utf-8"), path.name)


# --- 守り 2 の続き: 固定の一覧の今ある行が main から変わっていない（D49 §8.2 の仮置き 1 = B）---

#: 手元で比べる相手の main（手元の作業と main の分かれ目を求めるのに使う）。
UPSTREAM: Final = "origin/main"


class BaseUnreadable(Exception):
    """比べる相手の main の一覧を git から読めない。"""


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=repo_root, capture_output=True, text=True, check=False
    )


def comparison_base(
    repo_root: Path,
    *,
    upstream: str = UPSTREAM,
    environ: Mapping[str, str] | None = None,
) -> str:
    """比べる相手の main のコミットを返す。

    - GitHub Actions の中（環境変数 `GITHUB_ACTIONS` が `true`）: 取り出したコミットの最初の親
      （`HEAD^1`）。PR の検査では、取り出すのは PR を main に重ねた merge 用のコミットで、その
      最初の親は「PR を重ねる先の main」である。main への push の検査では 1 つ前の main。取り出しを
      2 世代にしてあるので（`.github/workflows/ci.yml`）、検査の後に main が進んでも同じ答えになる。
    - 手元: 今の作業と `upstream` の分かれ目（merge-base）。

    求められなければ `BaseUnreadable` で止める。黙って比べずに通すと、守りに穴が開くため。
    """
    env = os.environ if environ is None else environ
    if env.get("GITHUB_ACTIONS") == "true":
        found = _git(repo_root, "rev-parse", "--verify", "--quiet", "HEAD^1^{commit}")
        where = "the first parent of HEAD (the CI checkout must fetch 2 generations)"
    else:
        found = _git(repo_root, "merge-base", "HEAD", upstream)
        where = f"where HEAD and {upstream} part (run `git fetch origin main`)"
    if found.returncode != 0 or not found.stdout.strip():
        detail = found.stderr.strip() or "no output"
        raise BaseUnreadable(f"cannot find {where}: {detail}")
    return found.stdout.strip()


def read_base_text(
    repo_root: Path,
    relative: str,
    *,
    upstream: str = UPSTREAM,
    environ: Mapping[str, str] | None = None,
) -> str:
    """比べる相手の main（`comparison_base`）にあるファイルの中身を読む。

    main にファイルが無いときも `BaseUnreadable` で止める。一覧は main にあるので、無いのは
    ファイルの名前や保存先が変わったときで、そのまま通すと比べずに通ってしまうため。
    """
    base = comparison_base(repo_root, upstream=upstream, environ=environ)
    shown = _git(repo_root, "show", f"{base}:{relative}")
    if shown.returncode != 0:
        raise BaseUnreadable(
            f"cannot read {relative} at {base} (main has no such file?): {shown.stderr.strip()}"
        )
    return shown.stdout


class PinRow(Protocol):
    """固定の一覧の 1 行の形（契約の指紋の一覧と、戦略の宣言の一覧の両方が満たす）。"""

    @property
    def line(self) -> int: ...

    @property
    def key(self) -> Hashable: ...

    @property
    def pinned(self) -> str: ...


def kept_row_problems(base: Sequence[PinRow], head: Sequence[PinRow]) -> list[str]:
    """main の一覧の行が、今の一覧にそのまま残っているか（行を足すのは良い。並びは見ない）。

    main の行が今の一覧に無ければ「消した」、同じ鍵（部品と版、または戦略のファイル名）で固定の
    値が違えば「書き換えた」として落とす。契約の指紋の一覧と戦略の宣言の一覧の両方に当てる
    （D49 §8.2 の仮置き 1 = B、PR #506 の仮置き 3 = B）。
    """
    now = {pin.key: pin for pin in head}
    problems: list[str] = []
    for pin in base:
        current = now.get(pin.key)
        if current is None:
            problems.append(f"{pin.key}: the row of main was removed")
        elif current.pinned != pin.pinned:
            problems.append(
                f"{pin.key}: the row of main was rewritten (main {pin.pinned},"
                f" now {current.pinned} at line {current.line})"
            )
    return problems


def contract_pin_problems(
    digests: Mapping[ContractKey, str], pins: Sequence[ContractPin]
) -> list[str]:
    """カタログの契約の指紋と固定の一覧を突き合わせる（D49 §5.4 の 2）。

    - 一覧の行の指紋が今の契約の指紋と違えば落とす（今ある版を変えた）。
    - 一覧にあってカタログに無い行は落とす（今ある版を消した）。
    - カタログにあって一覧に行の無い登録は落とす（新しい登録は、同じ PR で行を足す）。
    - 同じ鍵の行が 2 つあれば落とす。
    """
    problems: list[str] = []
    seen: dict[ContractKey, int] = {}
    for pin in pins:
        if pin.key in seen:
            problems.append(
                f"line {pin.line}: {pin.key} is pinned twice (also line {seen[pin.key]})"
            )
            continue
        seen[pin.key] = pin.line
        current = digests.get(pin.key)
        if current is None:
            problems.append(f"line {pin.line}: {pin.key} is pinned but no longer registered")
        elif current != pin.digest:
            problems.append(
                f"line {pin.line}: the contract of {pin.key} changed"
                f" (pinned {pin.digest}, now {current})"
            )
    problems.extend(
        f"{key} is registered but has no row in the pinned list"
        for key in sorted(set(digests) - set(seen), key=str)
    )
    return problems


# --- 守り 3: 今ある戦略の宣言の固定の一覧 ---------------------------------------------


@dataclass(frozen=True, slots=True)
class StrategyPin:
    """戦略の宣言の固定の 1 行（ファイル名・戦略定義のハッシュ・コンパイル済みの指紋）。"""

    line: int
    file_name: str
    strategy_digest: str
    compiled_digest: str

    @property
    def key(self) -> str:
        return self.file_name

    @property
    def pinned(self) -> str:
        """固定した値（戦略定義のハッシュとコンパイル済みの指紋）。"""
        return f"{self.strategy_digest} {self.compiled_digest}"


def parse_strategy_pins(content: str, name: str) -> tuple[StrategyPin, ...]:
    """戦略の宣言の固定の一覧の文を読む（`#` で始まる行と空行は注記）。"""
    pins: list[StrategyPin] = []
    for number, fields in _data_lines_of(content):
        if len(fields) != 3:
            raise ValueError(
                f"{name}:{number}: expected '<file> <strategy digest> <compiled digest>'"
            )
        pins.append(StrategyPin(number, fields[0], fields[1], fields[2]))
    return tuple(pins)


def load_strategy_pins(path: Path = STRATEGY_PINS) -> tuple[StrategyPin, ...]:
    """戦略の宣言の固定の一覧のファイルを読む。"""
    return parse_strategy_pins(path.read_text(encoding="utf-8"), path.name)
