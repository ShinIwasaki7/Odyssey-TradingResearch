"""幅の表を使う run の評価の記録・レポート・画面の仮定付きの印（D50 第6.1節・第14.4節。実装 PR 4。
確認ページ 1 回目の答え 1 = A・2 = A・3 = A と軽い確認 b・c）。

人工の値動きと人工の表（どのマスも固定の幅と同じ値。`tests/unit/backtest/test_time_table_spread.py`
の筋書き）だけを使う。値はすべて作り話で、実際のスプレッドでも本物の結果でもない。

確かめること:

- 評価の記録（evaluation.json）は、表を使う run にだけ表の版と表で幅を付けた約定の件数を書く
  （固定の幅の run はキーも書かない）。2 つの項目は一緒にある・無い。
- 指標の注記は表を使う run でも変えない（答え 3 = A）。
- 単一実行のレポートの「4. 指標」の段（答え 1 = A・軽い確認 a）と、探索の実験の版のレポートの
  「7. 比較の前提」の段（答え 2 = A）は、表を使う run だけに出る。
- コマンドの画面の 1 行（軽い確認 b）。
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from odyssey_fx.app.cli import summary
from odyssey_fx.backtest.trace.result import BacktestResult, SpreadMaterialCounts
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.refs import CodeDigest, ContentDigest
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemResultRepository,
    FileSystemResultWriter,
    FileSystemTraceSink,
    evaluation_directory,
)
from odyssey_fx.evaluation.adapters.report import (
    SPREAD_TABLE_COMPARE_NOTE,
    _Evaluation,
    _spread_table_lines,
    spread_material_note,
)
from odyssey_fx.evaluation.adapters.search_report import _spread_table_basis_lines
from odyssey_fx.evaluation.application.evaluate_run import EvaluateRun, EvaluationReport
from odyssey_fx.evaluation.application.manifest import METRIC_SET_VERSION
from tests.fixtures.backtest.harness import CALENDAR, RunOutput
from tests.unit.backtest.test_time_table_spread import _FIFTEEN, _REF, DECISION, _run, _table

_CODE = CodeDigest(digest=ContentDigest.sha256("e" * 64))


def _evaluate(output: RunOutput, root: Path) -> EvaluationReport:
    sink = FileSystemTraceSink(root=root, run_id=output.result.run_id)
    for table in output.result.trace_tables:
        sink.write(table, output.rows(table))
    FileSystemResultWriter(root=root).write(output.result, output.manifest)
    repository = FileSystemResultRepository(root=root)
    result = repository.read_result(output.result.run_id)
    assert isinstance(result, BacktestResult), result
    report = EvaluateRun(evaluation_code_digest=_CODE).evaluate(
        result, repository, METRIC_SET_VERSION, CALENDAR
    )
    repository.write_evaluation(report, report.rows)
    return report


def _saved(root: Path, report: EvaluationReport) -> dict[str, object]:
    manifest = report.manifest
    path = evaluation_directory(root, manifest.run_id, manifest.run_evaluation_id)
    loaded = json.loads((path / "evaluation.json").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _both(tmp_path: Path) -> tuple[EvaluationReport, EvaluationReport]:
    exit_at = DECISION + 2 * _FIFTEEN
    fixed = _evaluate(_run(None, take_profit_at=exit_at), tmp_path / "fixed")
    table = _evaluate(_run(_table(), take_profit_at=exit_at), tmp_path / "table")
    return fixed, table


def test_only_a_table_run_carries_the_table_and_the_fill_count(tmp_path: Path) -> None:
    fixed, table = _both(tmp_path)
    assert (fixed.manifest.spread_table_ref, fixed.manifest.spread_table_fill_count) == (None, None)
    assert (table.manifest.spread_table_ref, table.manifest.spread_table_fill_count) == (_REF, 1)
    fixed_saved = _saved(tmp_path / "fixed", fixed)
    table_saved = _saved(tmp_path / "table", table)
    assert "spread_table_ref" not in fixed_saved and "spread_table_fill_count" not in fixed_saved
    assert table_saved["spread_table_ref"] == {
        "version_id": _REF.version_id,
        "research_part_digest": _REF.research_part_digest,
    }
    assert table_saved["spread_table_fill_count"] == 1
    # 人工の表（どのマスも観測のある取引日 tick だけ 1）の材料ごとの件数: 3 種類 × 96 マス。
    assert table_saved["spread_table_materials"] == {"tick": 288, "column": 0, "both": 0}
    assert table.manifest.spread_table_materials == SpreadMaterialCounts(tick=288, column=0, both=0)
    # 表を使っても、ほかの項目は固定の幅と同じ形（増えたのは 3 つのキーだけ）。
    assert set(table_saved) - set(fixed_saved) == {
        "spread_table_ref",
        "spread_table_fill_count",
        "spread_table_materials",
    }


def test_the_two_items_are_present_together(tmp_path: Path) -> None:
    fixed, table = _both(tmp_path)
    with pytest.raises(KernelValueError):
        replace(fixed.manifest, spread_table_ref=_REF)
    with pytest.raises(KernelValueError):
        replace(table.manifest, spread_table_ref=None)
    with pytest.raises(KernelValueError):
        replace(table.manifest, spread_table_fill_count=-1)
    # run manifest が読めない評価だけは、参照なしを許す（スワップと同じ）。
    unreadable = replace(table.manifest, run_manifest_ref=None, spread_table_ref=None)
    assert unreadable.spread_table_fill_count == 1


def test_the_metric_caveats_do_not_change_with_a_table(tmp_path: Path) -> None:
    """指標の注記は付けない（答え 3 = A）。どのマスも固定の幅と同じ表なら、指標は値も注記も同じ。"""
    fixed, table = _both(tmp_path)
    assert fixed.metrics == table.metrics


def test_the_single_run_report_adds_the_block_only_for_a_table_run(tmp_path: Path) -> None:
    fixed, table = _both(tmp_path)
    table_lines = _spread_table_lines(
        SimpleNamespace(  # type: ignore[arg-type]
            evaluation=_Evaluation(manifest=_saved(tmp_path / "table", table), tables={})
        )
    )
    assert table_lines == [
        "",
        "### スプレッドの幅の表（時刻と曜日で変わる幅。仮定付き。D50 第6.1節）",
        "",
        f"- 幅: 時刻と曜日で変わる幅の表（表の版 `{_REF.version_id}`）",
        "- 表で幅を付けた約定: 1 件（run 全体。評価の記録）",
        "- 表のマスはすべて仮定付き（実際の取引との照合で確かめていない）。この通貨の表の材料"
        "（マスと取引日の組の数。値ではない）: tick だけ 288・1 分足のスプレッドの列（補正つき）"
        "だけ 0・両方 0。",
        f"- {SPREAD_TABLE_COMPARE_NOTE}",
    ]
    fixed_lines = _spread_table_lines(
        SimpleNamespace(  # type: ignore[arg-type]
            evaluation=_Evaluation(manifest=_saved(tmp_path / "fixed", fixed), tables={})
        )
    )
    assert fixed_lines == []


def _unit_inputs(root: Path, report: EvaluationReport) -> SimpleNamespace:
    record = SimpleNamespace(
        run_id=report.manifest.run_id, run_evaluation_id=report.manifest.run_evaluation_id.digest
    )
    return SimpleNamespace(runs={"unit": record}, artifacts_root=root)


def test_the_search_report_adds_the_basis_block_only_for_a_table_version(tmp_path: Path) -> None:
    fixed, table = _both(tmp_path)
    lines = _spread_table_basis_lines(_unit_inputs(tmp_path / "table", table))  # type: ignore[arg-type]
    assert lines == [
        "",
        "### 費用の前提: スプレッドの幅の表（仮定付き）",
        "",
        "- この版の run は、スプレッドを時刻と曜日で変わる幅の表"
        f"（表の版 `{_REF.version_id}`）で計算した。",
        f"- {spread_material_note({'tick': 288, 'column': 0, 'both': 0})}",
        "- 固定の幅で走った版とは費用の前提が違うので、並べて比べない。",
    ]
    assert _spread_table_basis_lines(_unit_inputs(tmp_path / "fixed", fixed)) == []  # type: ignore[arg-type]


def test_the_screen_line_for_a_table_run() -> None:
    assert summary.spread_table_text(_REF.version_id, 3) == (
        f"スプレッドの幅: 時刻で変わる幅の表（表の版 {_REF.version_id}、表で幅を付けた約定 3 件。"
        "仮定付き）"
    )
    assert summary.spread_table_text(None, 0) == (
        "スプレッドの幅: 時刻で変わる幅の表（表で幅を付けた約定 0 件。仮定付き）"
    )


def test_the_material_note_without_counts_says_so() -> None:
    assert spread_material_note(None).endswith(
        "材料の件数は記録に無い（表を読めずに止まった run）。"
    )
    assert "1,200" in spread_material_note({"tick": 0, "column": 1200, "both": 0})


def test_the_result_carries_the_materials_only_with_the_fill_count(tmp_path: Path) -> None:
    fixed, table = _both(tmp_path)
    with pytest.raises(KernelValueError):
        replace(
            fixed.manifest, spread_table_materials=SpreadMaterialCounts(tick=1, column=0, both=0)
        )
    with pytest.raises(KernelValueError):
        SpreadMaterialCounts(tick=-1, column=0, both=0)


def test_the_outcome_mark_is_written_only_for_a_table_version() -> None:
    from odyssey_fx.evaluation.adapters.fs_store import (
        experiment_outcome_from_payload,
        experiment_outcome_payload,
    )
    from odyssey_fx.evaluation.domain.experiment import SpreadTableMark
    from tests.unit.evaluation.test_fs_store_roundtrip import _single_outcome

    plain = _single_outcome()
    assert plain.spread_table is None
    assert "spread_table" not in experiment_outcome_payload(plain)
    marked = replace(plain, spread_table=SpreadTableMark(version_id=_REF.version_id, fill_count=3))
    payload = experiment_outcome_payload(marked)
    assert payload["spread_table"] == {"version_id": _REF.version_id, "fill_count": 3}
    assert experiment_outcome_from_payload(payload) == marked
    with pytest.raises(KernelValueError):
        SpreadTableMark(version_id="short", fill_count=0)
