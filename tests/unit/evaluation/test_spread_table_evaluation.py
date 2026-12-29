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
import random
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from odyssey_fx.app.cli import summary
from odyssey_fx.backtest.domain.policies import RunConfig
from odyssey_fx.backtest.trace.manifest import RunManifest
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
from odyssey_fx.evaluation.application import run_experiment, unit_runs
from odyssey_fx.evaluation.application.evaluate_run import EvaluateRun, EvaluationReport
from odyssey_fx.evaluation.application.manifest import METRIC_SET_VERSION
from odyssey_fx.evaluation.application.ports import ManifestReadFailure
from odyssey_fx.evaluation.domain.experiment import SpreadTableMark
from odyssey_fx.marketdata.domain.spread_table import SpreadTableRef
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
        result, repository.read_manifest(result.run_id), repository, METRIC_SET_VERSION, CALENDAR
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
        "- 表で幅を付けた約定: 1 件（版の単位の run の合計。評価の記録）",
        f"- {spread_material_note({'tick': 288, 'column': 0, 'both': 0})}",
        "- 固定の幅で実行した版とは費用の前提が違うので、並べて比べない。",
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


# --- 直接のテスト（PR #524 の 1 巡目の小さい指摘）-----------------------------------------------


def test_material_days_sums_the_cells_of_one_symbol() -> None:
    from decimal import Decimal

    from odyssey_fx.marketdata.domain.spread_table import (
        KIND_SETS,
        SpreadCell,
        SpreadTable,
        SymbolPartition,
    )

    kind = KIND_SETS["3"][0]
    cells = {
        ("XXXJPY", "all", kind, 0): SpreadCell(Decimal("0.02"), 1, 2, 3),
        ("XXXJPY", "all", kind, 1): SpreadCell(Decimal("0.02"), 0, 5, 0),
        ("YYYJPY", "all", kind, 0): SpreadCell(Decimal("0.02"), 7, 7, 7),
    }
    table = SpreadTable(
        ref=_REF,
        partitions={"XXXJPY": SymbolPartition("all", "3"), "YYYJPY": SymbolPartition("all", "3")},
        cells=cells,
    )
    assert table.material_days("XXXJPY") == (1, 7, 3)
    assert table.material_days("ZZZJPY") == (0, 0, 0)


def test_the_run_writes_the_materials_only_when_it_read_the_table() -> None:
    from odyssey_fx.marketdata.domain.spread_table import SpreadTableUnavailable

    exit_at = DECISION + 2 * _FIFTEEN
    table = _run(_table(), take_profit_at=exit_at).result
    assert table.spread_table_materials == SpreadMaterialCounts(tick=288, column=0, both=0)
    fixed = _run(None, take_profit_at=exit_at).result
    assert fixed.spread_table_materials is None
    unreadable = _run(SpreadTableUnavailable(ref=_REF, cause="the version is absent")).result
    assert unreadable.spread_table_fill_count == 0
    assert unreadable.spread_table_materials is None


def _reference_mark(
    results: Mapping[int, object], manifests: Mapping[int, object], units: Sequence[int]
) -> SpreadTableMark | None:
    """直す前の算法の写し（D65 の PR 1 より前の `RunExperiment._search_spread_mark`）。

    版の終わりに、単位の run の結果と記録票を読み直して足す。`units` は単位ごとの run の番号。
    """
    total = 0
    versions: set[str] = set()
    for unit in units:
        result = results[unit]
        if not isinstance(result, BacktestResult) or result.spread_table_fill_count is None:
            continue
        total += result.spread_table_fill_count
        manifest = manifests[unit]
        if isinstance(manifest, RunManifest) and manifest.config.spread_table_ref is not None:
            versions.add(manifest.config.spread_table_ref.version_id)
    if not versions:
        return None
    if len(versions) != 1:
        raise KernelValueError(f"used {len(versions)} spread table versions")
    (version_id,) = versions
    return SpreadTableMark(version_id=version_id, fill_count=total)


def _carried_mark(
    results: Mapping[int, BacktestResult], configs: Mapping[int, RunConfig], units: Sequence[int]
) -> SpreadTableMark | None:
    """今の算法: 単位が終わるたびに持ち回った件数と表の版から作る（ファイルは読まない）。"""
    uses = [unit_runs.spread_table_use(results[unit], configs[unit]) for unit in units]
    return run_experiment._search_spread_mark([use for use in uses if use is not None])


def test_the_search_mark_equals_the_mark_read_back_from_every_file() -> None:
    """結末記録の印は、版の終わりに全部のファイルを読み直して数えた印と同じ（D65 §3.2 の 6）。

    固定の幅の run・件数 0 の run・2 つの表の版の混在・同じ run を共有する単位を、乱数で混ぜた
    500 通りで比べる（ファイルはすべて読める場合。読めない場合は下のテスト）。
    """
    exit_at = DECISION + 2 * _FIFTEEN
    table, fixed = _run(_table(), take_profit_at=exit_at), _run(None, take_profit_at=exit_at)
    second = SpreadTableRef(version_id="c" * 64, research_part_digest="d" * 64)
    other = _run(_table(ref=second), take_profit_at=exit_at)
    kinds: dict[str, RunOutput] = {"fixed": fixed, "table": table, "other": other}
    seen: Counter[str] = Counter()
    draw = random.Random(65)
    for _ in range(500):
        chosen = draw.choices(tuple(kinds), weights=(4, 10, draw.choice((0, 1))), k=6)
        results = {
            run: kinds[kind].result
            if kind == "fixed"
            else replace(kinds[kind].result, spread_table_fill_count=draw.randrange(4))
            for run, kind in enumerate(chosen)
        }
        manifests = {run: kinds[kind].manifest for run, kind in enumerate(chosen)}
        configs = {run: manifest.config for run, manifest in manifests.items()}
        units = [draw.randrange(len(chosen)) for _ in range(draw.randrange(12))]
        try:
            expected = _reference_mark(results, manifests, units)
        except KernelValueError:
            with pytest.raises(KernelValueError, match="used 2 spread table versions"):
                _carried_mark(results, configs, units)
            seen["mixed"] += 1
            continue
        assert _carried_mark(results, configs, units) == expected
        seen["none" if expected is None else "mark"] += 1
    assert min(seen[name] for name in ("mixed", "none", "mark")) >= 20, seen


def test_the_search_mark_counts_a_shared_run_once_per_unit() -> None:
    """同じ run を共有する 2 つの単位の件数は 2 度数える（手で数えた値）。"""
    use = unit_runs.SpreadTableUse(fill_count=3, version_id=_REF.version_id)
    mark = run_experiment._search_spread_mark([use, use])
    assert mark == SpreadTableMark(version_id=_REF.version_id, fill_count=6)
    assert run_experiment._search_spread_mark([]) is None


def test_the_search_mark_does_not_need_a_readable_manifest() -> None:
    """書いた記録票が 1 つも読めなくても、件数と表の版は残る（D65 §3.2 の 6）。

    件数は手元の結果から、表の版は run に渡した設定から取る。前の算法は、表の版を記録票から
    読み直していたので、印ごと消えた。
    """
    table = _run(_table(), take_profit_at=DECISION + 2 * _FIFTEEN)
    results = {0: replace(table.result, spread_table_fill_count=2)}
    broken = {0: ManifestReadFailure(run_id=table.result.run_id, detail="broken")}
    assert _reference_mark(results, broken, [0]) is None
    mark = _carried_mark(results, {0: table.manifest.config}, [0])
    assert mark == SpreadTableMark(version_id=_REF.version_id, fill_count=2)


def _write_evaluation(root: Path, seed: str, payload: dict[str, object]) -> SimpleNamespace:
    from odyssey_fx.common.ids import RunId
    from odyssey_fx.evaluation.application.manifest import RunEvaluationId

    run_id = RunId(ContentDigest.sha256(seed * 64))
    evaluation = ContentDigest.sha256(seed.upper() * 64 if seed.isalpha() else "f" * 64)
    directory = evaluation_directory(root, run_id, RunEvaluationId(evaluation))
    directory.mkdir(parents=True)
    (directory / "evaluation.json").write_text(json.dumps(payload), encoding="utf-8")
    return SimpleNamespace(run_id=run_id, run_evaluation_id=evaluation)


def test_the_basis_block_names_mixed_runs_and_differing_materials(tmp_path: Path) -> None:
    ref = {"version_id": _REF.version_id, "research_part_digest": _REF.research_part_digest}
    table_a = {
        "spread_table_fill_count": 1,
        "spread_table_ref": ref,
        "spread_table_materials": {"tick": 1, "column": 2, "both": 0},
    }
    table_b = dict(table_a, spread_table_materials={"tick": 9, "column": 9, "both": 9})
    runs = {
        "a": _write_evaluation(tmp_path, "1", table_a),
        "b": _write_evaluation(tmp_path, "2", {}),
    }
    mixed = _spread_table_basis_lines(SimpleNamespace(runs=runs, artifacts_root=tmp_path))  # type: ignore[arg-type]
    assert mixed[-1] == (
        "- 表を使った run 1 本と、固定の幅の run 1 本が混ざっている"
        "（同じ版の中で費用の前提が違う）。"
    )
    assert mixed[4] == "- 表で幅を付けた約定: 1 件（版の単位の run の合計。評価の記録）"
    assert "tick だけ 1・" in mixed[5]
    runs = {"a": runs["a"], "c": _write_evaluation(tmp_path, "3", table_b)}
    differ = _spread_table_basis_lines(SimpleNamespace(runs=runs, artifacts_root=tmp_path))  # type: ignore[arg-type]
    assert differ[5].endswith(
        "材料の件数が run によって違う（同じ版の run が同じ表の版と通貨を使っていない）。"
    )
    assert "表を読めずに止まった" not in differ[5]


def test_the_cost_premise_sentence_follows_the_runs_of_the_variant(tmp_path: Path) -> None:
    """費用の前と後の損益の表の下の文（D48 第9.6節の決定 1 と仮決定 e）。取引の診断の本文を
    丸ごと作り、固定の幅の版では前と同じ文、表を使った版だけ新しい文になることを見る。"""
    from odyssey_fx.evaluation.adapters.search_report import _trade_diagnostics_lines
    from odyssey_fx.evaluation.domain.variant import Variant
    from tests.unit.tools.d48_diagnostics_fixture import Trade, build_report

    ref = {"version_id": _REF.version_id, "research_part_digest": _REF.research_part_digest}
    table = _write_evaluation(
        tmp_path, "7", {"spread_table_fill_count": 0, "spread_table_ref": ref}
    )
    fixed = _write_evaluation(tmp_path, "8", {})
    report = build_report([Trade(100)] * 30, variant=Variant.STANDARD)

    def sentence(runs: dict[str, SimpleNamespace] | None) -> str:
        inputs = SimpleNamespace(stopped=False, trade_diagnostics=report, artifacts_root=tmp_path)
        if runs is not None:
            inputs.runs = runs
        lines = _trade_diagnostics_lines(inputs)  # type: ignore[arg-type]
        (line,) = (item for item in lines if item.startswith("- 各行は損益への寄与"))
        return line

    head = (
        "- 各行は損益への寄与（費用は負、受け取ったスワップは正）で、上の 5 行の和が費用の後の"
        "損益。"
    )
    old = head + "費用はペアごとの固定値で、時間帯で変わる費用は入っていない"
    new = head + (
        "スプレッドは時刻と曜日で変わる幅の表の値（仮定付き）。スリッページはペアごとの固定値、"
        "手数料は全ペア共通の固定値"
    )
    assert sentence(None) == sentence({"a": fixed}) == old
    assert sentence({"a": table}) == new
    assert sentence({"a": table, "b": fixed}) == new + "。固定の幅の実行も混ざっている"


@pytest.mark.parametrize("saved", [None, "{", "[]"])
def test_a_variant_without_a_readable_evaluation_keeps_the_fixed_sentence(
    tmp_path: Path, saved: str | None
) -> None:
    """実行はあるが評価の記録を 1 つも読めない組（無い・壊れている・形が違う）は、固定の幅の文の
    ままで、「7. 比較の前提」の印も出ない（D48 第9.6節の仮決定 10）。"""
    from odyssey_fx.evaluation.adapters.search_report import _trade_diagnostics_lines
    from odyssey_fx.evaluation.domain.variant import Variant
    from tests.unit.tools.d48_diagnostics_fixture import Trade, build_report

    record = _write_evaluation(tmp_path, "7", {"spread_table_fill_count": 1})
    (path,) = tmp_path.rglob("evaluation.json")
    if saved is None:
        path.unlink()
    else:
        path.write_text(saved, encoding="utf-8")
    inputs: Any = SimpleNamespace(
        stopped=False,
        trade_diagnostics=build_report([Trade(100)] * 30, variant=Variant.STANDARD),
        artifacts_root=tmp_path,
        runs={"a": record},
    )
    text = "\n".join(_trade_diagnostics_lines(inputs))
    assert "費用はペアごとの固定値で、時間帯で変わる費用は入っていない" in text
    assert "幅の表の値（仮定付き）" not in text
    assert _spread_table_basis_lines(inputs) == []


def test_the_screen_recognizes_the_mixed_line_of_the_report(tmp_path: Path) -> None:
    """研究の画面が混ざる版を見分ける行は、レポートの書き手の行と同じ字句（D48 第9.6節の e）。"""
    from odyssey_fx.evaluation.adapters.search_report import SEARCH_REPORT_HEADINGS
    from tools.viewer import diagnostics_data

    assert diagnostics_data._BASIS_SECTION in SEARCH_REPORT_HEADINGS
    ref = {"version_id": _REF.version_id, "research_part_digest": _REF.research_part_digest}
    runs = {
        "a": _write_evaluation(
            tmp_path, "9", {"spread_table_fill_count": 1, "spread_table_ref": ref}
        ),
        "b": _write_evaluation(tmp_path, "0", {}),
    }
    lines = _spread_table_basis_lines(SimpleNamespace(runs=runs, artifacts_root=tmp_path))  # type: ignore[arg-type]
    assert diagnostics_data._reports_mixed_runs("\n".join(["## 7. 比較の前提", *lines]))
    assert not diagnostics_data._reports_mixed_runs("\n".join(["## 7. 比較の前提", *lines[:-1]]))


def test_the_count_line_shows_the_version_total_of_both_variants(tmp_path: Path) -> None:
    """件数の行は版の単位の run（両組）の合計（5 回目の答え 21 = A。3 回目の軽い確認 a と同じ）。"""
    from odyssey_fx.evaluation.adapters.search_report import version_spread_fill_total
    from odyssey_fx.evaluation.domain.variant import Paired

    ref = {"version_id": _REF.version_id, "research_part_digest": _REF.research_part_digest}
    standard = SimpleNamespace(
        runs={
            "a": _write_evaluation(
                tmp_path, "4", {"spread_table_fill_count": 3, "spread_table_ref": ref}
            ),
            "b": _write_evaluation(
                tmp_path, "5", {"spread_table_fill_count": 4, "spread_table_ref": ref}
            ),
        },
        artifacts_root=tmp_path,
    )
    candidate = SimpleNamespace(
        runs={
            "c": _write_evaluation(
                tmp_path, "6", {"spread_table_fill_count": 5, "spread_table_ref": ref}
            )
        },
        artifacts_root=tmp_path,
    )
    report: Any = SimpleNamespace(variants=Paired(standard=standard, candidate=candidate))
    assert version_spread_fill_total(report) == 12
    lines = _spread_table_basis_lines(standard, version_spread_fill_total(report))  # type: ignore[arg-type]
    assert lines[4] == "- 表で幅を付けた約定: 12 件（版の単位の run の合計。評価の記録）"


def test_the_block_is_shown_even_without_metrics(tmp_path: Path) -> None:
    """表が読めずに能力検査で止まった run（指標の表が空）でも印の段は出る（PR #524 の 3 巡目）。"""
    from odyssey_fx.evaluation.adapters.report import _metric_lines
    from odyssey_fx.evaluation.application.manifest import EvaluationTable
    from odyssey_fx.marketdata.domain.spread_table import SpreadTableUnavailable

    stopped = _evaluate(
        _run(SpreadTableUnavailable(ref=_REF, cause="the version is absent")), tmp_path
    )
    saved = _saved(tmp_path, stopped)
    assert saved["spread_table_fill_count"] == 0 and "spread_table_materials" not in saved
    evaluation = _Evaluation(manifest=saved, tables={EvaluationTable.METRICS: ()})
    lines = _metric_lines(SimpleNamespace(outcome=object(), evaluation=evaluation))  # type: ignore[arg-type]
    assert lines[0].startswith("評価が指標を出していない")
    assert "- 表で幅を付けた約定: 0 件（run 全体。評価の記録）" in lines
    assert any(
        line.endswith("材料の件数は記録に無い（表を読めずに止まった run）。") for line in lines
    )
    fixed = _evaluate(_run(None), tmp_path / "fixed")
    fixed_evaluation = _Evaluation(
        manifest=_saved(tmp_path / "fixed", fixed), tables={EvaluationTable.METRICS: ()}
    )
    assert len(_metric_lines(SimpleNamespace(outcome=object(), evaluation=fixed_evaluation))) == 1  # type: ignore[arg-type]
