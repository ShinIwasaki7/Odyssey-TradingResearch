"""判定の関数は基準との比べを入力に取らない（D45 §4.8・§5.6・§10 の先読みの確かめ、決定 D45-8）。

取引の診断（`test_trade_diagnostics_not_judged.py`）と同じ形。基準との比べの型（項目ごとの差・fold
ごとの差・日ごとの比べ・成果物・成果物のダイジェスト・比べの材料）は、判定・選定の関数
（`evaluation.domain.search`）の引数の型にも、戻り値の型にも、判定の結果の型の項目にも現れない。
判定・選定と研究ポリシーのモジュールは基準との比べのモジュールを import しない。

比べは保存済みの run の成果物だけを読み、市場データ（足・snapshot）を読む口を持たない。だから比べが
2024-01-01 以降の値を求めることは起きない（読みの制限の外の要求は、市場データを読む口の側で構造
エラーになる。比べはその口を通らない）。
"""

from __future__ import annotations

import ast
import inspect
import re
from dataclasses import fields, is_dataclass
from typing import Any, Final

from odyssey_fx.evaluation.application import baseline_comparison as comparison_stage
from odyssey_fx.evaluation.domain import baseline_comparison, research_policy, search
from odyssey_fx.evaluation.domain.experiment import BaselineComparisonDigest

#: 基準との比べの型（判定の関数が受け取ってはならないもの）の名前。
COMPARISON_TYPES: Final[frozenset[str]] = frozenset(
    kind.__name__
    for kind in (
        baseline_comparison.BaselineComparisonReport,
        baseline_comparison.BaselineKeyView,
        baseline_comparison.BaselineState,
        baseline_comparison.ComparedValue,
        baseline_comparison.DailyComparison,
        baseline_comparison.DayPoint,
        baseline_comparison.FoldComparison,
        baseline_comparison.PathProfile,
        baseline_comparison.ValueMissing,
        BaselineComparisonDigest,
        comparison_stage.BaselineFound,
        comparison_stage.BaselineMissing,
    )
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
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_no_judgement_function_takes_or_returns_a_comparison() -> None:
    functions = [
        (name, member)
        for name, member in vars(search).items()
        if inspect.isfunction(member) and member.__module__ == search.__name__
    ]
    assert {"build_variant_outcome", "build_search_outcome", "select_trial"} <= {
        name for name, _ in functions
    }
    for name, function in functions:
        signature = inspect.signature(function)
        annotations = [item.annotation for item in signature.parameters.values()]
        for annotation in (*annotations, signature.return_annotation):
            assert not (_names_in(annotation) & COMPARISON_TYPES), (name, annotation)


def test_no_judgement_record_holds_a_comparison() -> None:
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
            assert not (found & COMPARISON_TYPES), (name, item.name)
            pending.extend(found)
    assert {"SearchOutcome", "VariantOutcome"} <= seen


def test_the_judgement_and_policy_modules_never_import_the_comparison() -> None:
    for module in (search, research_policy):
        for imported in _imports(module):
            assert "baseline_comparison" not in imported, (module.__name__, imported)
        assert "BaselineComparisonDigest" not in inspect.getsource(module), module.__name__


def test_the_comparison_reads_no_market_data_and_no_real_clock() -> None:
    """比べは市場データを読む口（足の読み出し）も実時計も使わない。"""
    for module in (baseline_comparison, comparison_stage):
        imports = _imports(module)
        assert not ({"time", "datetime", "random", "secrets"} & imports), module.__name__
        for name in ("DailyBarSource", "MinuteBarSource", "SnapshotStore", "Bar"):
            assert not any(item.endswith(f".{name}") for item in imports), (module.__name__, name)
        source = inspect.getsource(module)
        for call in (".now(", ".utcnow(", ".today(", "perf_counter", "monotonic", "float("):
            assert call not in source, (module.__name__, call)
