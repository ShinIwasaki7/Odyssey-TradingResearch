"""判定の関数は段の結果を入力に取らない（D45 §4.8・§10 の先読みの検証、決定 D45-8）。

基準との比べ（`test_baseline_comparison_not_judged.py`）と同じ形。段の計画と結果の型は、判定・選定の
関数の引数・戻り値にも、判定の結果の型の項目にも現れず、判定・探索の実行・研究ポリシーのモジュールは
段と段の比較の表のモジュールを import しない。だから、段の仕組みはカードの選定・判定・`run_id`・
結果の要約値を変えられない。
"""

from __future__ import annotations

import ast
import inspect
import re
from dataclasses import fields, is_dataclass
from typing import Any, Final

from odyssey_fx.evaluation.application import run_experiment
from odyssey_fx.evaluation.domain import (
    experiment,
    path,
    research_policy,
    search,
    stage_comparison,
    stage_run,
)

STAGE_TYPES: Final = frozenset(
    name
    for module in (stage_run, stage_comparison)
    for name in module.__all__
    if isinstance(getattr(module, name), type)
)
_NAME: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _imports(module: Any) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(inspect.getsource(module))):
        if isinstance(node, ast.ImportFrom) and node.module is not None:
            found |= {node.module, *(f"{node.module}.{alias.name}" for alias in node.names)}
        elif isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
    return found


def test_no_judgement_function_takes_or_returns_a_stage() -> None:
    assert {"StagePlan", "StageRunResult", "StageVariantResult", "StageTable"} <= STAGE_TYPES
    functions = [
        member
        for member in vars(search).values()
        if inspect.isfunction(member) and member.__module__ == search.__name__
    ]
    assert search.build_variant_outcome in functions
    for function in functions:
        signature = inspect.signature(function)
        annotations = [item.annotation for item in signature.parameters.values()]
        for annotation in (*annotations, signature.return_annotation):
            assert not set(_NAME.findall(str(annotation))) & STAGE_TYPES, function.__name__


def test_no_judgement_record_holds_a_stage() -> None:
    for module in (search, experiment, path):
        for kind in vars(module).values():
            if isinstance(kind, type) and is_dataclass(kind):
                for item in fields(kind):
                    assert not set(_NAME.findall(str(item.type))) & STAGE_TYPES, (kind, item.name)


def test_the_search_never_imports_the_stages() -> None:
    for module in (search, experiment, path, research_policy, run_experiment):
        names = _imports(module)
        assert not any("stage_run" in name or "stage_comparison" in name for name in names)


def test_the_stage_module_uses_no_real_clock_and_no_randomness() -> None:
    for module in (stage_run, stage_comparison):
        assert not {"time", "datetime", "random", "secrets", "os"} & _imports(module)
