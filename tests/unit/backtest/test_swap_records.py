"""スワップの計上の記録と識別子のテスト（D29 §3.6・§5.1・§5.4・§7.4・§9.3。人工データ。PR 3）。

- 値の版の参照は計上する run だけが `ConfigDigest` の材料に入れる（計上しない run の識別子は今と
  同じ）。値の版の参照だけが違う 2 つの run の `RunId` は違う。
- スワップの付与の表（表23）は計上する run だけが書き、結果に載せる。列の形と型は行の
  有無で変わらない。
- run manifest と結果は保存と読み戻しで往復する。計上しない run の `result.json` に新しい
  項目は無い。
- 計上の入力が揃っていない組み立ては例外にする（`swap_modeled` の拒否を置き換えた検査）。
"""

from __future__ import annotations

import json
from dataclasses import fields, replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest

from odyssey_fx.backtest.trace.manifest import config_mapping
from odyssey_fx.backtest.trace.recorder import (
    SWAP_ONLY_TABLES,
    SwapAccrualRow,
    TraceTable,
    flatten_row,
    table_column_kinds,
    table_columns,
    trace_tables_for,
)
from odyssey_fx.backtest.trace.result import BacktestResult
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.time import Interval
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemResultWriter,
    FileSystemTraceSink,
    manifest_from_payload,
    result_from_payload,
    run_directory,
)
from odyssey_fx.marketdata.domain.swap_table import (
    SwapTable,
    SwapTableRef,
    SwapTableUnavailable,
    SwapValue,
)
from tests.fixtures.backtest.harness import COST_MODEL, build_run, run_backtest
from tests.unit.backtest.test_swap_accrual import (
    TUESDAY_0900,
    _at,
    _execution,
    _january,
    _signal,
)

_END = _at(2023, 1, 11, 12)


def _inputs() -> dict[str, object]:
    return {
        "signal_bars": _signal(TUESDAY_0900),
        "execution_bars": _execution(TUESDAY_0900, _END),
        "run_interval": Interval(start=TUESDAY_0900, end=_END),
    }


# --- 識別子（D29 §3.6・§9.3） -----------------------------------------------------------------


def test_the_reference_enters_the_config_only_for_a_run_that_models_swap() -> None:
    plain = build_run(**_inputs())  # type: ignore[arg-type]
    assert plain.config.swap_table_ref is None
    assert "swap_table_ref" not in config_mapping(plain.config)
    table = _january()
    swap = build_run(**_inputs(), swap_table=table)  # type: ignore[arg-type]
    assert config_mapping(swap.config)["swap_table_ref"] == table.ref
    names = [item.name for item in fields(swap.config)]
    # 項目は最後に足した（既存の項目の並びを変えない）。後に幅の表の版の参照（D50 の PR 3）。
    assert names[-2:] == ["swap_table_ref", "spread_table_ref"]


def test_runs_that_differ_only_in_the_swap_table_have_different_run_ids() -> None:
    first = run_backtest(**_inputs(), swap_table=_january())  # type: ignore[arg-type]
    second = run_backtest(
        **_inputs(),  # type: ignore[arg-type]
        swap_table=_january({date(2023, 1, 10): ("11", "-20")}),
    )
    plain = run_backtest(**_inputs())  # type: ignore[arg-type]
    assert len({first.result.run_id, second.result.run_id, plain.result.run_id}) == 3


# --- 表23 の形（D29 §5.1） --------------------------------------------------------------------


def test_the_swap_accrual_table_is_written_only_for_a_run_that_models_swap() -> None:
    assert SWAP_ONLY_TABLES == frozenset({TraceTable.SWAP_ACCRUALS})
    assert TraceTable.SWAP_ACCRUALS not in trace_tables_for(swap_modeled=False)
    assert len(trace_tables_for(swap_modeled=False)) == 22
    assert trace_tables_for(swap_modeled=True)[-1] is TraceTable.SWAP_ACCRUALS


def test_the_swap_accrual_columns_match_the_rows_and_keep_their_types(tmp_path: Path) -> None:
    output = run_backtest(**_inputs(), swap_table=_january())  # type: ignore[arg-type]
    rows = output.rows(TraceTable.SWAP_ACCRUALS)
    assert rows
    for row in rows:
        assert isinstance(row, SwapAccrualRow)
        assert set(flatten_row(row)) | {"run_id"} == set(table_columns(TraceTable.SWAP_ACCRUALS))
    assert not any("reason" in name for name in table_columns(TraceTable.SWAP_ACCRUALS))
    populated = FileSystemTraceSink(root=tmp_path / "a", run_id="RUN")
    populated.write(TraceTable.SWAP_ACCRUALS, rows)
    empty = FileSystemTraceSink(root=tmp_path / "b", run_id="RUN")
    empty.write(TraceTable.SWAP_ACCRUALS, ())
    left = pl.read_parquet(run_directory(tmp_path / "a", "RUN") / "SWAP_ACCRUALS.parquet")
    right = pl.read_parquet(run_directory(tmp_path / "b", "RUN") / "SWAP_ACCRUALS.parquet")
    assert dict(left.schema) == dict(right.schema)
    expected = {"string": pl.String, "int": pl.Int64, "bool": pl.Boolean}
    for name, kind in table_column_kinds(TraceTable.SWAP_ACCRUALS).items():
        assert left.schema[name] == expected[kind], name
    assert left["value"].to_list() == ["10"]
    assert left["assumed"].to_list() == [False]


# --- 保存と読み戻し（run manifest・結果） ----------------------------------------------------


def _save(output: object, root: Path) -> Path:
    result = output.result  # type: ignore[attr-defined]
    sink = FileSystemTraceSink(root=root, run_id=result.run_id)
    for table in result.trace_tables:
        sink.write(table, output.rows(table))  # type: ignore[attr-defined]
    FileSystemResultWriter(root=root).write(result, output.manifest)  # type: ignore[attr-defined]
    return run_directory(root, result.run_id)


def test_a_modelled_run_round_trips_through_the_files(tmp_path: Path) -> None:
    table = _january()
    output = run_backtest(**_inputs(), swap_table=table)  # type: ignore[arg-type]
    directory = _save(output, tmp_path)
    assert (directory / "SWAP_ACCRUALS.parquet").is_file()
    manifest_payload = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    result_payload = json.loads((directory / "result.json").read_text(encoding="utf-8"))
    assert manifest_payload["swap_modeled"] is True
    assert result_payload["swap_modeled"] is True
    assert result_payload["swap_assumed_count"] == 0
    assert "SWAP_ACCRUALS" in result_payload["trace_tables"]
    manifest = manifest_from_payload(manifest_payload)
    assert manifest.config.swap_table_ref == table.ref
    assert manifest.config_digest == output.manifest.config_digest
    timeframes = {ref.id: ref for ref in manifest.timeframe_def_refs}
    restored = result_from_payload(result_payload, timeframes)
    assert restored.swap_modeled is True
    assert restored.swap_assumed_count == 0


def test_a_plain_run_writes_no_new_items(tmp_path: Path) -> None:
    """計上しない run の `result.json`・`manifest.json` と表の並びは、項目を足す前と同じ。"""
    output = run_backtest(**_inputs())  # type: ignore[arg-type]
    directory = _save(output, tmp_path)
    assert not (directory / "SWAP_ACCRUALS.parquet").exists()
    result_payload = json.loads((directory / "result.json").read_text(encoding="utf-8"))
    manifest_payload = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert "swap_assumed_count" not in result_payload
    assert result_payload["swap_modeled"] is False
    assert "SWAP_ACCRUALS" not in result_payload["trace_tables"]
    assert "swap_table_ref" not in manifest_payload["config"]
    timeframes = {ref.id: ref for ref in manifest_from_payload(manifest_payload).timeframe_def_refs}
    assert result_from_payload(result_payload, timeframes).swap_assumed_count is None


# --- 計上の入力が揃っていること（D29 §5.4 の検査） ------------------------------------------


def test_a_modelled_run_needs_a_cost_model_that_models_swap() -> None:
    table = _january()
    setup = build_run(**_inputs(), swap_table=table)  # type: ignore[arg-type]
    mismatched = replace(setup.config, swap_table_ref=None)
    with pytest.raises(KernelValueError, match="CostModel.swap_modeled"):
        setup.use_case.run(mismatched, setup.compiled)


def test_a_plain_run_refuses_a_cost_model_that_models_swap() -> None:
    setup = build_run(**_inputs(), cost_model=replace(COST_MODEL, swap_modeled=True))  # type: ignore[arg-type]
    with pytest.raises(KernelValueError, match="CostModel.swap_modeled"):
        setup.use_case.run(setup.config, setup.compiled)


def test_the_supplied_table_must_be_the_referenced_version() -> None:
    table = _january()
    other = _january({date(2023, 1, 10): ("11", "-20")})
    setup = build_run(**_inputs(), swap_table=table)  # type: ignore[arg-type]
    wrong = replace(setup.config, swap_table_ref=other.ref)
    with pytest.raises(KernelValueError, match="not the version the run config refers to"):
        setup.use_case.run(wrong, setup.compiled)


def test_the_result_names_the_swap_table_only_when_modelled() -> None:
    output = run_backtest(**_inputs())  # type: ignore[arg-type]
    tables = dict(output.result.trace_tables)
    tables[TraceTable.SWAP_ACCRUALS] = "runs/x/SWAP_ACCRUALS.parquet"
    with pytest.raises(KernelValueError, match="swap accrual table only"):
        replace(output.result, trace_tables=tables)
    with pytest.raises(KernelValueError, match="swap_assumed_count"):
        replace(output.result, swap_assumed_count=0)
    with pytest.raises(KernelValueError, match="swap_modeled must be True exactly"):
        replace(output.manifest, swap_modeled=True)
    assert isinstance(output.result, BacktestResult)


# --- 値の版の型（D29 §4.6） -------------------------------------------------------------------


def test_a_swap_table_refuses_a_zero_value_without_the_assumed_mark() -> None:
    ref = SwapTableRef(version_id="a" * 64, research_part_digest="b" * 64)
    day = date(2023, 1, 10)
    with pytest.raises(KernelValueError, match="assumed"):
        SwapTable(
            ref=ref,
            early_period_method="UNSELECTED",
            values={(day, "USDJPY", "LONG"): SwapValue(day, Decimal("0"), False)},
        )
    with pytest.raises(KernelValueError, match="64 lowercase hex"):
        SwapTableRef(version_id="A" * 64, research_part_digest="b" * 64)
    with pytest.raises(KernelValueError, match="cause"):
        SwapTableUnavailable(ref=ref, cause="")


def test_a_swap_table_keeps_a_read_only_copy_of_its_values() -> None:
    """構築の後に元の辞書を書き換えても、値の版の値は変わらない（同じ参照で違う付与額を返さない）。"""
    ref = SwapTableRef(version_id="a" * 64, research_part_digest="b" * 64)
    day = date(2023, 1, 10)
    source = {(day, "USDJPY", "LONG"): SwapValue(day, Decimal("1"), False)}
    table = SwapTable(ref=ref, early_period_method="UNSELECTED", values=source)
    source[(day, "USDJPY", "LONG")] = SwapValue(day, Decimal("999"), False)
    found = table.lookup(day, "USDJPY", "LONG")
    assert isinstance(found, SwapValue)
    assert found.value == Decimal("1")
    with pytest.raises(TypeError):
        table.values[(day, "USDJPY", "SHORT")] = SwapValue(  # type: ignore[index]
            day, Decimal("2"), False
        )
