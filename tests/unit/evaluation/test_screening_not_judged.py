"""判定の関数は事前スクリーニングの型を入力に取らない（D46 §3.8 の 4・5。実装 PR 1）。

取引の診断（`test_trade_diagnostics_not_judged.py`）と同じ形。事前スクリーニングの型（合図の材料・候補・
段・試行と カードの結果・扱いの形・線・分類）は、判定・選定の関数（`evaluation.domain.search`）の
引数の型にも、戻り値の型にも、判定の結果の型の項目にも現れない。判定・選定と研究ポリシーの
モジュールは事前スクリーニングのモジュールを import しない。
事前スクリーニングの計算は実時計を読まない。
"""

from __future__ import annotations

import ast
import inspect
import re
from dataclasses import fields, is_dataclass
from enum import Enum
from typing import Any, Final

from odyssey_fx.evaluation.domain import research_policy, screening, search

#: 事前スクリーニングの型（判定の関数が受け取ってはならないもの）の名前。
#: モジュールが公開する型を全部数える。
SCREENING_TYPES: Final[frozenset[str]] = frozenset(
    name
    for name in screening.__all__
    if isinstance(getattr(screening, name), type)
    and (is_dataclass(getattr(screening, name)) or issubclass(getattr(screening, name), Enum))
)

_NAME: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _names_in(annotation: object) -> set[str]:
    text = annotation if isinstance(annotation, str) else getattr(annotation, "__name__", "")
    return set(_NAME.findall(str(text)))


def _functions(module: Any) -> list[tuple[str, Any]]:
    return [
        (name, member)
        for name, member in vars(module).items()
        if inspect.isfunction(member) and member.__module__ == module.__name__
    ]


def _imports(module: Any) -> set[str]:
    tree = ast.parse(inspect.getsource(module))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module is not None:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_the_screening_types_are_all_listed() -> None:
    assert {
        "ScreeningSignal",
        "CandidateMoves",
        "CandidatePool",
        "TrialScreening",
        "HorizonScreening",
        "ScreeningResult",
        "ScreeningVerdict",
        "ScreeningMode",
        "ScreeningLine",
        "Stratum",
        "TierBounds",
    } <= SCREENING_TYPES


def test_no_judgement_function_takes_or_returns_a_screening_value() -> None:
    functions = _functions(search)
    assert {"build_variant_outcome", "build_search_outcome", "select_trial"} <= {
        name for name, _ in functions
    }
    for name, function in functions:
        signature = inspect.signature(function)
        annotations = [item.annotation for item in signature.parameters.values()]
        for annotation in (*annotations, signature.return_annotation):
            assert not (_names_in(annotation) & SCREENING_TYPES), (name, annotation)


def test_no_judgement_record_holds_a_screening_value() -> None:
    seen: set[str] = set()
    pending: list[str] = ["SearchOutcome"]
    while pending:
        name = pending.pop()
        kind = vars(search).get(name)
        if name in seen or not (isinstance(kind, type) and is_dataclass(kind)):
            continue
        seen.add(name)
        for item in fields(kind):
            found = _names_in(item.type)
            assert not (found & SCREENING_TYPES), (name, item.name)
            pending.extend(found)
    assert {"SearchOutcome", "VariantOutcome"} <= seen


def test_the_judgement_and_policy_modules_never_import_the_screening() -> None:
    for module in (search, research_policy):
        assert screening.__name__ not in _imports(module), module.__name__


def test_the_screening_reads_no_real_clock_and_no_library_random() -> None:
    imports = _imports(screening)
    assert not ({"time", "random", "secrets", "os"} & imports)
    source = inspect.getsource(screening)
    for call in (".now(", ".utcnow(", ".today(", "perf_counter", "monotonic", "float("):
        assert call not in source, call
