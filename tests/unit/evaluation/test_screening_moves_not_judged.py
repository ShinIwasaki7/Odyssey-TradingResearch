"""判定の関数は事前スクリーニングの実装 PR 2 の型も入力に取らない（D46 §3.8 の 4・5。実装 PR 2）。

実装 PR 1 の `test_screening_not_judged.py` と同じ形を、実装 PR 2 が足した型（1 分足の帯・1 時間足の
ATR・合図の読み取り・成果物の中身）に当てる。判定・選定と研究ポリシーのモジュールは、これらの
モジュールを import しない。値動きの材料の計算は実時計と乱数を読まない。
"""

from __future__ import annotations

import ast
import inspect
import re
from dataclasses import fields, is_dataclass
from typing import Any, Final

from odyssey_fx.evaluation.application import screening_stage
from odyssey_fx.evaluation.domain import research_policy, screening_moves, search

#: 実装 PR 2 の型（判定の関数が受け取ってはならないもの）の名前。
NEW_TYPES: Final[frozenset[str]] = frozenset(
    name
    for module in (screening_moves, screening_stage)
    for name in module.__all__
    if isinstance(getattr(module, name), type) and is_dataclass(getattr(module, name))
)

_NAME: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _names_in(annotation: object) -> set[str]:
    text = annotation if isinstance(annotation, str) else getattr(annotation, "__name__", "")
    return set(_NAME.findall(str(text)))


def _imports(module: Any) -> set[str]:
    tree = ast.parse(inspect.getsource(module))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module is not None:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_the_new_types_are_all_listed() -> None:
    assert {
        "MinuteTape",
        "HourlyAtr",
        "EntrySignal",
        "TrialSignals",
        "ScreeningTrialFacts",
        "ScreeningArtifact",
        "ScreeningMeta",
    } <= NEW_TYPES


def test_no_judgement_function_takes_or_returns_a_new_screening_value() -> None:
    for name, function in vars(search).items():
        if not (inspect.isfunction(function) and function.__module__ == search.__name__):
            continue
        signature = inspect.signature(function)
        annotations = [item.annotation for item in signature.parameters.values()]
        for annotation in (*annotations, signature.return_annotation):
            assert not (_names_in(annotation) & NEW_TYPES), (name, annotation)


def test_no_judgement_record_holds_a_new_screening_value() -> None:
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
            assert not (found & NEW_TYPES), (name, item.name)
            pending.extend(found)
    assert {"SearchOutcome", "VariantOutcome"} <= seen


def test_the_judgement_and_policy_modules_never_import_the_new_modules() -> None:
    for module in (search, research_policy):
        imports = _imports(module)
        assert screening_moves.__name__ not in imports, module.__name__
        assert screening_stage.__name__ not in imports, module.__name__


def test_the_moves_read_no_real_clock_and_no_library_random() -> None:
    imports = _imports(screening_moves)
    assert not ({"time", "random", "secrets", "os"} & imports)
    source = inspect.getsource(screening_moves)
    for call in (".now(", ".utcnow(", ".today(", "perf_counter", "monotonic", "float("):
        assert call not in source, call
