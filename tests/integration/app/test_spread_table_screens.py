"""幅の表を使う run の画面の配線（D50 第6.1節・第6.4節。実装 PR 4 の確認ページ 1 回目の軽い確認 b、
2 回目の答え 1 = B）。

- `run` の画面: run の結果が表で幅を付けた約定の件数を持つときだけ、1 行を出す（T02 の人工の作業場で
  run を 1 回通し、件数だけを人工に足した結果で確かめる。固定の幅の run の画面には出ない）。
- `evaluate` の画面: 表を使う run（人工の表。どのマスも固定の幅と同じ値）の評価で 1 行を出す。
- 採用審査の画面: 行 2 が表で合った組だけ、注記の 1 行を出す（`_review_lines`）。

値・識別子・件数はすべて人工の値で、本物の結果ではない。
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from odyssey_fx.app import composition
from odyssey_fx.app.cli.main import _review_lines, main
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.ids import ExperimentId
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemResultWriter,
    FileSystemTraceSink,
)
from odyssey_fx.evaluation.domain.adoption_review import (
    CostModelRow,
    FitOutcome,
    ReviewResult,
    SpreadTableFitRow,
)
from odyssey_fx.evaluation.domain.variant import Paired
from tests.fixtures.acceptance.t02_workspace import build_workspace
from tests.fixtures.evaluation.adoption_review import review_entry, rules_ref
from tests.unit.backtest.test_time_table_spread import _FIFTEEN, _REF, DECISION, _run, _table

_CALENDAR = str(Path(__file__).resolve().parents[3] / "configs/calendars/fx_ny17_v1.yaml")


def _call(argv: list[str]) -> str:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        main(argv)
    return out.getvalue()


def test_the_run_screen_shows_the_table_line_only_for_a_table_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = build_workspace(tmp_path / "ws")
    plain = _call(workspace.run_argv("none", tmp_path / "plain"))
    assert "スプレッドの幅" not in plain

    real = composition.execute_run

    def with_count(**kwargs: Any) -> Any:
        outcome = real(**kwargs)
        return replace(outcome, result=replace(outcome.result, spread_table_fill_count=2))

    monkeypatch.setattr(composition, "execute_run", with_count)
    marked = _call(workspace.run_argv("none", tmp_path / "marked"))
    # 実験設定は表の版を書いていないので、表の版の無い形の 1 行（件数だけ）。
    assert "スプレッドの幅: 時刻で変わる幅の表（表で幅を付けた約定 2 件。仮定付き）" in marked


def test_the_evaluate_screen_shows_the_table_line(tmp_path: Path) -> None:
    output = _run(_table(), take_profit_at=DECISION + 2 * _FIFTEEN)
    sink = FileSystemTraceSink(root=tmp_path, run_id=output.result.run_id)
    for table in output.result.trace_tables:
        sink.write(table, output.rows(table))
    FileSystemResultWriter(root=tmp_path).write(output.result, output.manifest)
    shown = _call(
        [
            "evaluate",
            "--run",
            output.result.run_id.hex,
            "--calendar",
            _CALENDAR,
            "--out",
            str(tmp_path),
        ]
    )
    assert (
        f"スプレッドの幅: 時刻で変わる幅の表（表の版 {_REF.version_id}、表で幅を付けた約定 1 件。"
        "仮定付き）"
    ) in shown


def test_the_review_screen_shows_the_note_only_for_a_table_row() -> None:
    base = review_entry(ExperimentId(digest("exp")), ref=rules_ref(4), result=ReviewResult.PROCEED)
    row = SpreadTableFitRow(
        row=CostModelRow.FIXED_SPREAD,
        outcome=FitOutcome.FITS,
        capabilities=(),
        spread_table=True,
        spread_table_version_id=_REF.version_id,
        spread_table_fill_total=5,
    )
    rows = tuple(
        row if item.row is CostModelRow.FIXED_SPREAD else item
        for item in base.cost_model_fit.standard
    )
    entry = replace(
        base, cost_model_fit=Paired(standard=rows, candidate=base.cost_model_fit.candidate)
    )

    def lines_of(value: Any) -> list[str]:
        outcome = SimpleNamespace(
            result=ReviewResult.PROCEED,
            reasons=(),
            entry=value,
            record_directory=Path("review"),
            line_digest=None,
        )
        return _review_lines(outcome)  # type: ignore[arg-type]

    notes = [line for line in lines_of(entry) if line.startswith("注記（")]
    assert notes == [
        "注記（standard）: 行 2（固定のスプレッド）は、時刻で変わる幅の表（仮定付き。表の版 "
        f"{_REF.version_id}）で実行したので一律に合う（表で幅を付けた約定 5 件。"
        "2-1・2-2 の測った値は数値の記録に残る）"
    ]
    assert not [line for line in lines_of(base) if line.startswith("注記（standard）")]
