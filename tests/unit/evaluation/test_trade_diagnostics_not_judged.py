"""判定の関数は取引の診断を入力に取らない（D44 §5.1・§9 の先読みの確かめの 3）。

局面の RP5-16 と同じ形。取引の診断の型（取引ごとの診断の値・項目 1 の表・診断の成果物・成果物の
ダイジェスト）は、判定・選定の関数（`evaluation.domain.search`）の引数の型にも、戻り値の型にも、
判定の結果の型の項目にも現れない。
判定・選定のモジュールは取引の診断のモジュールを import しない。研究ポリシーの値の型にも、診断の値を
条件として書く語彙が無い（研究ポリシーのモジュールも取引の診断を import しない）。

診断の成果物を壊しても判定の節が変わらないことは、結合テスト
`tests/integration/app/test_search_trade_diagnostics.py` が確かめる。
"""

from __future__ import annotations

import ast
import inspect
import re
from dataclasses import fields, is_dataclass
from typing import Any, Final

from odyssey_fx.evaluation.application import search_execution
from odyssey_fx.evaluation.application import trade_diagnostics as diagnostics_stage
from odyssey_fx.evaluation.domain import (
    research_policy,
    search,
    trade_diagnostics,
    trade_excursions,
    trade_funnel,
    trade_segments,
    trade_widths,
)
from odyssey_fx.evaluation.domain.experiment import TradeDiagnosticsDigest

#: 取引の診断の型（判定の関数が受け取ってはならないもの）の名前。
DIAGNOSTIC_TYPES: Final[frozenset[str]] = frozenset(
    kind.__name__
    for kind in (
        trade_diagnostics.TradeDiagnosticRow,
        trade_diagnostics.CostRow,
        trade_diagnostics.CostRowKind,
        trade_diagnostics.CostComparison,
        trade_diagnostics.RUnavailableReason,
        trade_diagnostics.TradeDiagnosticsReport,
        trade_diagnostics.TradeDiagnosticsStatus,
        TradeDiagnosticsDigest,
        # 実装 PR 2: 最大含み益・最大含み損・入場の後の値動き。
        trade_excursions.ExcursionDiagnostics,
        trade_excursions.ExcursionGroup,
        trade_excursions.ExcursionSegment,
        trade_excursions.ExcursionStatus,
        trade_excursions.ExcursionTables,
        trade_excursions.FillTiming,
        trade_excursions.PostEntryMove,
        trade_excursions.PostEntrySegment,
        trade_excursions.PostEntryStatus,
        trade_excursions.TradeExcursionRow,
        # 実装 PR 3: 区分ごとの損益と通過件数。
        trade_segments.SegmentDiagnostics,
        trade_segments.SegmentKind,
        trade_segments.SegmentRow,
        trade_segments.SegmentStatus,
        trade_segments.SegmentTable,
        trade_segments.SegmentedTrade,
        trade_segments.SessionWindow,
        trade_segments.TradeSegmentRow,
        trade_segments.TradingSession,
        trade_segments.TradingWeekday,
        trade_funnel.ConditionCount,
        trade_funnel.ConditionCounts,
        trade_funnel.ConditionTally,
        trade_funnel.FunnelDiagnostics,
        trade_funnel.FunnelStatus,
        trade_funnel.KeyCount,
        trade_funnel.RunFunnelFacts,
        # 実装 PR 4: ストップロスと利確の幅の近似。
        trade_widths.LevelKind,
        trade_widths.LevelTouch,
        trade_widths.SwapAccrual,
        trade_widths.TradeWidthResult,
        trade_widths.TradeWidthRow,
        trade_widths.WidthCondition,
        trade_widths.WidthDiagnostics,
        trade_widths.WidthOutcome,
        trade_widths.WidthRow,
        trade_widths.WidthStatus,
    )
)

_NAME: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _names_in(annotation: object) -> set[str]:
    """注釈（`from __future__ import annotations` の文字列）に現れる名前。"""
    text = annotation if isinstance(annotation, str) else getattr(annotation, "__name__", "")
    return set(_NAME.findall(str(text)))


def _functions(module: Any) -> list[tuple[str, Any]]:
    return [
        (name, member)
        for name, member in vars(module).items()
        if inspect.isfunction(member) and member.__module__ == module.__name__
    ]


def test_no_judgement_function_takes_or_returns_a_trade_diagnosis() -> None:
    functions = _functions(search)
    assert {"build_variant_outcome", "build_search_outcome", "select_trial"} <= {
        name for name, _ in functions
    }
    for name, function in functions:
        signature = inspect.signature(function)
        annotations = [item.annotation for item in signature.parameters.values()]
        for annotation in (*annotations, signature.return_annotation):
            assert not (_names_in(annotation) & DIAGNOSTIC_TYPES), (name, annotation)


def test_no_judgement_record_holds_a_trade_diagnosis() -> None:
    """判定の結果の型（結末記録の探索の項目とその中身）の項目に取引の診断の型が無い。"""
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
            assert not (found & DIAGNOSTIC_TYPES), (name, item.name)
            pending.extend(found)
    assert {"SearchOutcome", "VariantOutcome"} <= seen


def _imports(module: Any) -> set[str]:
    tree = ast.parse(inspect.getsource(module))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module is not None:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_the_judgement_and_policy_modules_never_import_the_trade_diagnoses() -> None:
    for module in (search, research_policy):
        for diagnosis in (
            trade_diagnostics,
            trade_excursions,
            trade_segments,
            trade_funnel,
            trade_widths,
        ):
            assert diagnosis.__name__ not in _imports(module), module.__name__
        assert "TradeDiagnosticsDigest" not in inspect.getsource(module), module.__name__


def test_the_diagnostics_stage_reads_no_real_clock() -> None:
    """診断の段の時間は合成が渡した時計で測る（application は実時計を読まない。D01 §2.2）。"""
    for module in (search_execution, diagnostics_stage, trade_diagnostics):
        assert not ({"time", "datetime"} & _imports(module)), module.__name__


def test_the_excursions_read_no_real_clock() -> None:
    """最大含み益などの計算は経過時間の定数（`timedelta`）だけを使い、実時計を読まない。

    実装 PR 2。
    """
    assert "time" not in _imports(trade_excursions)
    source = inspect.getsource(trade_excursions)
    for call in (".now(", ".utcnow(", ".today(", "perf_counter", "monotonic"):
        assert call not in source, call


def test_the_segments_and_the_funnel_read_no_real_clock() -> None:
    """区分（時間帯・曜日）は入場の時刻と時刻帯の規則だけで決め、実時計を読まない（実装 PR 3）。

    幅の近似（実装 PR 4）も、1 分足と取引の記録だけで決め、実時計を読まない。
    """
    for module in (trade_segments, trade_funnel, trade_widths):
        assert "time" not in _imports(module), module.__name__
        source = inspect.getsource(module)
        for call in (".now(", ".utcnow(", ".today(", "perf_counter", "monotonic"):
            assert call not in source, (module.__name__, call)
