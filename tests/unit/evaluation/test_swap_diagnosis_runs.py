"""探索のレポートの診断のスワップの行を run ごとの印で出す（D34 §8・§12 の PV6-13。実装 PR 6-2）。

計上したかは取引の有無ではなく、run の取引表にスワップの 3 列があるか（0 行でも列はある。D29 §5.2）
で決める（仮置き 13【決定】）。

- 計上した run で取引 0 件: 「0・0 回・0 回（取引 0 件）」の行を出す。
- 計上しない run で取引 0 件: 行を出さない（今と同じ）。
- 混ざる: 計上した分だけを合計した行と、計上しない run の本数・取引の件数の注記。

取引表は `test_swap_evaluation.py` の S1（人工の値の版と人工の価格で作った run を評価したもの）を
使い、0 件の場合は同じ取引表の 0 行の写しで作る（列はそのまま）。
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.adapters.search_report import (
    _range_trades,
    _read_trades,
    _RunTrades,
    _trade_diagnosis_rows,
)
from odyssey_fx.evaluation.application.evaluate_run import EvaluationReport
from odyssey_fx.evaluation.application.manifest import TRADE_SWAP_COLUMNS
from odyssey_fx.evaluation.domain.diagnostics import swap_summary
from tests.unit.evaluation.test_swap_evaluation import _directory, _s1

_LABEL = "独立口座の fold（検証区間）"


def _read(root: Path, report: EvaluationReport, *, empty: bool = False) -> _RunTrades:
    if empty:
        path = _directory(root, report) / "TRADES.parquet"
        pl.read_parquet(path).head(0).write_parquet(path)
    read = _read_trades(root, report.manifest.run_id, report.manifest.run_evaluation_id.digest)
    assert not isinstance(read, str), read
    return read


def _swap_texts(reads: list[_RunTrades]) -> list[object]:
    rows = _trade_diagnosis_rows(_LABEL, _range_trades(reads), None)
    return [row[2] for row in rows if "スワップ" in str(row[1])]


def test_pv6_13_a_modeled_run_without_trades_shows_a_zero_row(tmp_path: Path) -> None:
    _, swap, _ = _s1(tmp_path)
    read = _read(tmp_path / "swap", swap, empty=True)
    schema = pl.read_parquet_schema(_directory(tmp_path / "swap", swap) / "TRADES.parquet")
    assert all(name in schema for name in TRADE_SWAP_COLUMNS)  # 0 行でも列はある
    assert (read.trades, read.modeled) == ((), True)
    assert _swap_texts([read]) == ["0・0 回・0 回（取引 0 件）"]


def test_pv6_13_an_unmodeled_run_without_trades_shows_no_row(tmp_path: Path) -> None:
    plain, _, _ = _s1(tmp_path)
    read = _read(tmp_path / "plain", plain, empty=True)
    assert (read.trades, read.modeled) == ((), False)
    assert _swap_texts([read]) == []
    assert _swap_texts([]) == []  # 取引表を読めた run が無いときも行を出さない


def test_pv6_13_mixed_runs_sum_the_modeled_part_with_a_note(tmp_path: Path) -> None:
    plain, swap, _ = _s1(tmp_path)
    plain_read = _read(tmp_path / "plain", plain)
    swap_read = _read(tmp_path / "swap", swap)
    assert _swap_texts([swap_read, plain_read]) == [
        "80・1 回・0 回（計上した run 1 本の取引 1 件だけ。計上しない run 1 本の取引 1 件を"
        "含まない）"
    ]
    assert _swap_texts([swap_read]) == ["80・1 回・0 回"]  # 計上した run だけなら注記なし
    empty_swap = _read(tmp_path / "swap", swap, empty=True)
    assert _swap_texts([empty_swap, plain_read]) == [
        "0・0 回・0 回（取引 0 件。計上した run 1 本の取引 0 件だけ。計上しない run 1 本の取引"
        " 1 件を含まない）"
    ]


def test_the_swap_summary_counts_runs_not_trades() -> None:
    summary = swap_summary((), modeled_runs=2, unmodeled_runs=0)
    assert summary is not None
    assert (summary.total, summary.accruals, summary.assumed) == (Decimal(0), 0, 0)
    assert (summary.modeled, summary.modeled_runs) == (0, 2)
    assert swap_summary((), modeled_runs=0, unmodeled_runs=3) is None
    with pytest.raises(KernelValueError):
        swap_summary((), modeled_runs=-1, unmodeled_runs=0)
