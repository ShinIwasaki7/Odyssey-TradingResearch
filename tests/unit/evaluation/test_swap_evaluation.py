"""スワップを計上した run の評価（D29 §5.2〜§5.5・§9.1 の S1・S8・S10、§9.3。実装 PR 4）。

計上する run は、テストの中で run の設定と人工の値の版を直接渡して作る（実装 PR 3 のテストと同じ
作り方。`tests/unit/backtest/test_swap_accrual.py` の人工の入力を使う）。値の版の値・価格は
すべてテストのための人工の値で、実際のスワップの値ではない。

同じ入力の「計上しない run」と並べ、計上しない run の評価の成果物（取引表・評価 manifest・
注記・読む表）に新しい項目が混ざらないことも確かめる（D29 §7.4）。
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest

from odyssey_fx.app.cli import summary
from odyssey_fx.backtest.trace.recorder import TraceTable, flatten_row
from odyssey_fx.backtest.trace.result import BacktestResult
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import CurrencyCode, Money
from odyssey_fx.common.refs import CodeDigest, ContentDigest
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemResultRepository,
    FileSystemResultWriter,
    FileSystemTraceSink,
    evaluation_directory,
)
from odyssey_fx.evaluation.adapters.report import _Evaluation, _swap_lines
from odyssey_fx.evaluation.adapters.search_report import (
    _range_trades,
    _read_trades,
    _trade_diagnosis_rows,
)
from odyssey_fx.evaluation.application.evaluate_run import (
    COLUMN_SPECS,
    INPUT_TABLES,
    EvaluateRun,
    EvaluationReport,
    _Rows,
    _swap_by_position,
)
from odyssey_fx.evaluation.application.manifest import (
    METRIC_SET_VERSION,
    TRADE_SWAP_COLUMNS,
    EvaluationTable,
    evaluation_row_columns,
    evaluation_table_columns,
)
from odyssey_fx.evaluation.application.ports import TableReadResult
from odyssey_fx.evaluation.domain.diagnostics import SwapFact, TradeFact, swap_summary
from odyssey_fx.evaluation.domain.metrics import (
    MetricCaveat,
    MetricId,
    TradeRecord,
    metric_caveats,
)
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.marketdata.domain.swap_table import SwapTableRef
from tests.fixtures.backtest.harness import CALENDAR, RunOutput
from tests.unit.backtest.test_swap_accrual import (
    _BALANCE_LONG_10000,
    _FIFTEEN,
    _TAKE_PROFIT,
    TUESDAY_0900,
    TUESDAY_1600,
    WEDNESDAY_1000,
    _at,
    _january,
    _pair,
)

_CODE = CodeDigest(digest=ContentDigest.sha256("e" * 64))
_JPY = CurrencyCode("JPY")

#: 計上しない run の評価 manifest（`evaluation.json`）のキー（この PR の前と同じ並び）。
_PLAIN_MANIFEST_KEYS = [
    "run_evaluation_id",
    "run_id",
    "run_manifest_ref",
    "metric_set_version",
    "calendar_ref",
    "evaluation_code_digest",
    "run_code_digest",
    "input_tables",
    "account_currency",
    "run_status",
    "run_failure_reason",
    "swap_modeled",
    "status",
    "fatal_failure_count",
    "warning_failure_count",
    "unreadable_check_count",
    "result_digest",
    "time_rule_table_ref",
]


def _evaluate(output: RunOutput, root: Path) -> EvaluationReport:
    """run を `root` の下へ保存し、保存した表から評価して評価の成果物も書く（D07 §4.1・§8.2）。"""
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


def _directory(root: Path, report: EvaluationReport) -> Path:
    manifest = report.manifest
    return evaluation_directory(root, manifest.run_id, manifest.run_evaluation_id)


def _caveated(report: EvaluationReport, caveat: MetricCaveat) -> set[MetricId]:
    return {record.metric_id for record in report.metrics if caveat in record.caveats}


def _s1(root: Path) -> tuple[EvaluationReport, EvaluationReport, SwapTableRef]:
    """S1: USDJPY 買い 10,000 通貨、火曜 16:00 入場・水曜 10:00 決済。火曜の値（買い）80。"""
    table = _january({date(2023, 1, 10): ("80", "-90")})
    plain, swap = _pair(
        TUESDAY_1600,
        _at(2023, 1, 11, 16),
        table,
        overrides={WEDNESDAY_1000 - _FIFTEEN: _TAKE_PROFIT},
        balance=_BALANCE_LONG_10000,
    )
    return _evaluate(plain, root / "plain"), _evaluate(swap, root / "swap"), table.ref


# --- 取引の記録・注記・評価 manifest（D29 §5.2〜§5.5） -----------------------------------------


def test_s1_the_trade_of_a_modelled_run_carries_the_swap_total(tmp_path: Path) -> None:
    """S1: 計上した run の取引の記録に付与の合計 80 円・付与 1 回・仮定付き 0 回が入る。

    取引損益（入場費用込み）は、同じ設定の計上しない run よりちょうど 80 円多い（付与の累計は
    決済で確定損益に入る。D29 §4.5・§5.2）。計上しない run の3項目は `None`（0 と区別）。
    """
    plain, swap, ref = _s1(tmp_path)
    assert plain.status is EvaluationStatus.COMPLETED
    assert swap.status is EvaluationStatus.COMPLETED, [
        (check.check, check.observed) for check in swap.checks if not check.passed
    ]
    (plain_trade,) = plain.trades
    (swap_trade,) = swap.trades
    assert swap_trade.swap_total == Money(Decimal("80"), _JPY)
    assert swap_trade.swap_accrual_count == 1
    assert swap_trade.swap_assumed_count == 0
    assert swap_trade.trade_profit.amount - plain_trade.trade_profit.amount == Decimal("80")
    assert swap_trade.realized.amount - plain_trade.realized.amount == Decimal("80")
    assert (plain_trade.swap_total, plain_trade.swap_accrual_count) == (None, None)
    assert plain_trade.swap_assumed_count is None

    # 評価 manifest（D29 §5.4・§5.5）。
    assert plain.manifest.swap_modeled is False
    assert plain.manifest.swap_table_ref is None
    assert plain.manifest.swap_assumed_count is None
    assert plain.manifest.input_tables == INPUT_TABLES
    assert swap.manifest.swap_modeled is True
    assert swap.manifest.swap_table_ref == ref
    assert swap.manifest.swap_assumed_count == 0
    assert swap.manifest.input_tables == (*INPUT_TABLES, TraceTable.SWAP_ACCRUALS)

    # 注記: 計上した run は `SWAP_NOT_MODELED` を付けず、仮定付きが無いので
    # `SWAP_ASSUMED_PERIOD` も付けない（D29 §5.3）。計上しない run は今のまま。
    assert _caveated(plain, MetricCaveat.SWAP_NOT_MODELED)
    assert not _caveated(swap, MetricCaveat.SWAP_NOT_MODELED)
    assert not _caveated(swap, MetricCaveat.SWAP_ASSUMED_PERIOD)
    assert not _caveated(plain, MetricCaveat.SWAP_ASSUMED_PERIOD)


def test_s8_an_assumed_accrual_marks_the_metrics_and_the_trade(tmp_path: Path) -> None:
    """S8: 値が無い日（0 の行・仮定付き）をまたぐ。付与 0・仮定付き 1 回、注記あり。

    注記 `SWAP_ASSUMED_PERIOD` は、計上しない run で `SWAP_NOT_MODELED` が付く指標と同じ指標に
    付く（仮置き 13【決定】）。
    """
    table = _january({date(2023, 1, 10): ("0", "0")})
    plain_output, swap_output = _pair(
        TUESDAY_0900,
        _at(2023, 1, 11, 12),
        table,
        overrides={_at(2023, 1, 11, 10): _TAKE_PROFIT},
    )
    plain = _evaluate(plain_output, tmp_path / "plain")
    swap = _evaluate(swap_output, tmp_path / "swap")
    assert swap.status is EvaluationStatus.COMPLETED
    (trade,) = swap.trades
    assert trade.swap_total == Money(Decimal("0"), _JPY)
    assert (trade.swap_accrual_count, trade.swap_assumed_count) == (1, 1)
    assert swap.manifest.swap_assumed_count == 1
    marked = _caveated(swap, MetricCaveat.SWAP_ASSUMED_PERIOD)
    assert marked
    assert marked == _caveated(plain, MetricCaveat.SWAP_NOT_MODELED)
    assert not _caveated(swap, MetricCaveat.SWAP_NOT_MODELED)


def test_s10_an_open_position_counts_in_the_manifest_but_not_in_the_trades(
    tmp_path: Path,
) -> None:
    """S10: 未決済のまま末尾。完了取引は無く、仮定付きの件数は run 全体（評価 manifest）に出る。

    完了取引が 0 件の計上した run でも、取引表は swap の列を持つ（表の形は計上の有無で決まる）。
    """
    table = _january({date(2023, 1, 10): ("0", "0")})
    _, swap_output = _pair(TUESDAY_0900, _at(2023, 1, 11, 12), table)
    report = _evaluate(swap_output, tmp_path)
    assert report.status is EvaluationStatus.COMPLETED
    assert report.trades == ()
    assert report.manifest.swap_assumed_count == 1
    assert _caveated(report, MetricCaveat.SWAP_ASSUMED_PERIOD)
    frame = pl.read_parquet(_directory(tmp_path, report) / "TRADES.parquet")
    assert frame.height == 0
    assert all(name in frame.columns for name in TRADE_SWAP_COLUMNS)


# --- 保存した成果物（D29 §7.4: 計上しない run は変わらない） ---------------------------------


def test_the_saved_artifacts_carry_swap_items_only_for_a_modelled_run(tmp_path: Path) -> None:
    """評価 manifest のキーと取引表の列は、計上しない run では今と同じ（D29 §7.4）。"""
    plain, swap, ref = _s1(tmp_path)
    plain_dir = _directory(tmp_path / "plain", plain)
    swap_dir = _directory(tmp_path / "swap", swap)

    plain_json = json.loads((plain_dir / "evaluation.json").read_text(encoding="utf-8"))
    assert list(plain_json) == _PLAIN_MANIFEST_KEYS
    assert plain_json["swap_modeled"] is False
    swap_json = json.loads((swap_dir / "evaluation.json").read_text(encoding="utf-8"))
    assert swap_json["swap_modeled"] is True
    assert swap_json["swap_table_ref"] == {
        "version_id": ref.version_id,
        "research_part_digest": ref.research_part_digest,
    }
    assert swap_json["swap_assumed_count"] == 0
    assert [key for key in swap_json if key not in _PLAIN_MANIFEST_KEYS] == [
        "swap_table_ref",
        "swap_assumed_count",
    ]

    plain_trades = pl.read_parquet(plain_dir / "TRADES.parquet")
    assert not any(name.startswith("swap_") for name in plain_trades.columns)
    assert list(plain_trades.columns) == list(
        evaluation_table_columns(EvaluationTable.TRADES, TradeRecord, swap_modeled=False)
    )
    swap_trades = pl.read_parquet(swap_dir / "TRADES.parquet")
    assert [name for name in swap_trades.columns if name.startswith("swap_")] == list(
        TRADE_SWAP_COLUMNS
    )
    assert swap_trades["swap_total_amount"].to_list() == ["80"]

    # 計上しない run の取引の記録の保存の形（と結果のダイジェストの材料）は、swap の項目を
    # 除いた平坦化そのもの（この PR の前と同じ列と値）。
    (trade,) = plain.trades
    expected = {
        key: value for key, value in flatten_row(trade).items() if key not in TRADE_SWAP_COLUMNS
    }
    assert evaluation_row_columns(trade) == expected
    assert list(evaluation_row_columns(trade)) == list(plain_trades.columns)


def test_the_unmodelled_evaluation_reads_and_checks_the_same_tables(tmp_path: Path) -> None:
    """計上しない run の評価は表23 を読まず、整合検査の期待値も今と同じ（D29 §7.4）。"""
    plain, swap, _ = _s1(tmp_path)
    plain_c1 = next(check for check in plain.checks if check.check == swap.checks[0].check)
    assert TraceTable.SWAP_ACCRUALS.value not in plain_c1.expected
    assert TraceTable.SWAP_ACCRUALS.value in swap.checks[0].expected
    assert [check.check for check in plain.checks] == [check.check for check in swap.checks]


def test_a_modelled_run_without_its_swap_table_is_not_evaluated_as_complete(
    tmp_path: Path,
) -> None:
    """計上した run の表23 が無ければ、必須の表が無いことで評価は完了しない（D07 §10.2 の C1）。"""
    _, swap, _ = _s1(tmp_path)
    root = tmp_path / "swap"
    run_dir = root / "runs" / swap.manifest.run_id.hex
    (run_dir / f"{TraceTable.SWAP_ACCRUALS.value}.parquet").unlink()
    repository = FileSystemResultRepository(root=root)
    result = repository.read_result(swap.manifest.run_id)
    assert isinstance(result, BacktestResult)
    report = EvaluateRun(evaluation_code_digest=_CODE).evaluate(
        result, repository.read_manifest(result.run_id), repository, METRIC_SET_VERSION, CALENDAR
    )
    assert report.status is EvaluationStatus.FAILED
    assert report.trades == ()


def test_a_swap_row_of_another_run_fails_the_run_id_check(tmp_path: Path) -> None:
    """表23 にも run の識別子の一致の検査（C2）が当たる（D07 §29.5。Codex 2 巡目）。"""
    _, swap, _ = _s1(tmp_path)
    root = tmp_path / "swap"
    path = root / "runs" / swap.manifest.run_id.hex / f"{TraceTable.SWAP_ACCRUALS.value}.parquet"
    frame = pl.read_parquet(path)
    frame.with_columns(pl.lit("f" * 64).alias("run_id")).write_parquet(path)
    repository = FileSystemResultRepository(root=root)
    result = repository.read_result(swap.manifest.run_id)
    assert isinstance(result, BacktestResult)
    report = EvaluateRun(evaluation_code_digest=_CODE).evaluate(
        result, repository.read_manifest(result.run_id), repository, METRIC_SET_VERSION, CALENDAR
    )
    assert report.status is EvaluationStatus.FAILED
    (check,) = [item for item in report.checks if "f" * 64 in item.observed]
    assert not check.passed


def test_a_result_and_manifest_that_disagree_on_swap_are_refused(tmp_path: Path) -> None:
    """結果と run manifest が計上の有無で食い違えば、評価を始めない（仮置き S4-4）。"""
    _, swap, _ = _s1(tmp_path)
    repository = FileSystemResultRepository(root=tmp_path / "swap")
    result = repository.read_result(swap.manifest.run_id)
    assert isinstance(result, BacktestResult)
    forged = replace(
        result,
        swap_modeled=False,
        swap_assumed_count=None,
        trace_tables={
            table: path
            for table, path in result.trace_tables.items()
            if table is not TraceTable.SWAP_ACCRUALS
        },
    )
    with pytest.raises(KernelValueError, match="disagree on whether the run modelled swap"):
        EvaluateRun(evaluation_code_digest=_CODE).evaluate(
            forged,
            repository.read_manifest(forged.run_id),
            repository,
            METRIC_SET_VERSION,
            CALENDAR,
        )


# --- 型の検査 ----------------------------------------------------------------------------------


def test_the_evaluation_manifest_ties_the_swap_items_to_swap_modeled(tmp_path: Path) -> None:
    """計上する run では値の版の参照が必ずあり、計上しない run では無い（D29 §5.4）。"""
    plain, swap, ref = _s1(tmp_path)
    with pytest.raises(KernelValueError):
        replace(plain.manifest, swap_table_ref=ref)
    with pytest.raises(KernelValueError):
        replace(plain.manifest, swap_assumed_count=0)
    with pytest.raises(KernelValueError):
        replace(swap.manifest, swap_table_ref=None)
    with pytest.raises(KernelValueError):
        replace(swap.manifest, swap_assumed_count=None)
    with pytest.raises(KernelValueError):
        replace(swap.manifest, swap_assumed_count=-1)
    with pytest.raises(KernelValueError):
        replace(plain.manifest, swap_modeled=None)  # type: ignore[arg-type]
    # run manifest が読めない評価（ほかの写す項目も `None`）だけは、参照なしを許す（S4-3）。
    unreadable = replace(swap.manifest, run_manifest_ref=None, swap_table_ref=None)
    assert unreadable.swap_table_ref is None


def test_the_trade_record_keeps_the_three_swap_items_together(tmp_path: Path) -> None:
    """3項目は揃って在るか揃って無い。仮定付きの回数は付与の回数を超えない（D29 §5.2・§5.4）。"""
    _, swap, _ = _s1(tmp_path)
    (trade,) = swap.trades
    with pytest.raises(KernelValueError):
        replace(trade, swap_accrual_count=None)
    with pytest.raises(KernelValueError):
        replace(trade, swap_assumed_count=2)
    with pytest.raises(KernelValueError):
        replace(trade, swap_total=Money(Decimal("80"), CurrencyCode("USD")))
    with pytest.raises(KernelValueError):
        replace(trade, swap_accrual_count=True)


def test_the_assumed_caveat_needs_a_modelled_run() -> None:
    """`SWAP_ASSUMED_PERIOD` は計上した run だけ。計上しない run の注記は今と同じ（D29 §5.3）。"""
    for metric_id in MetricId:
        assert metric_caveats(metric_id, unresolved_intrabar=False) == metric_caveats(
            metric_id, unresolved_intrabar=False, swap_modeled=False, swap_assumed=False
        )
    with pytest.raises(KernelValueError):
        metric_caveats(MetricId.NET_PROFIT, unresolved_intrabar=False, swap_assumed=True)
    assert metric_caveats(
        MetricId.NET_PROFIT, unresolved_intrabar=True, swap_modeled=True, swap_assumed=True
    ) == (MetricCaveat.SWAP_ASSUMED_PERIOD, MetricCaveat.UNRESOLVED_INTRABAR_PRESENT)
    assert metric_caveats(MetricId.TRADE_COUNT, unresolved_intrabar=False, swap_modeled=True) == ()


# --- 表示（診断・レポート。D29 §5.4。表示だけ） ----------------------------------------------


def test_the_diagnosis_shows_the_swap_row_only_for_a_modelled_run(tmp_path: Path) -> None:
    """探索のレポートの診断: 保有期間の行の後にスワップの行（計上した run だけ。D13 §5.4）。"""
    plain, swap, _ = _s1(tmp_path)
    plain_trades = _read_trades(
        tmp_path / "plain", plain.manifest.run_id, plain.manifest.run_evaluation_id.digest
    )
    swap_trades = _read_trades(
        tmp_path / "swap", swap.manifest.run_id, swap.manifest.run_evaluation_id.digest
    )
    assert not isinstance(plain_trades, str) and not isinstance(swap_trades, str)
    assert [trade.swap for trade in plain_trades.trades] == [None]
    assert [trade.swap for trade in swap_trades.trades] == [SwapFact(Decimal("80"), 1, 0)]
    assert (plain_trades.modeled, swap_trades.modeled) == (False, True)
    plain_rows = _trade_diagnosis_rows("fold", _range_trades([plain_trades]), None)
    swap_rows = _trade_diagnosis_rows("fold", _range_trades([swap_trades]), None)
    assert len(swap_rows) == len(plain_rows) + 1
    assert not any("スワップ" in str(row[1]) for row in plain_rows)
    (added,) = [row for row in swap_rows if "スワップ" in str(row[1])]
    assert added[2] == "80・1 回・0 回"
    assert [row[1] for row in swap_rows].index(added[1]) == [row[1] for row in plain_rows].index(
        "取引日の終わり（NY17）をまたいだ回数"
    ) + 1


def test_the_swap_summary_names_unmodelled_trades_when_mixed() -> None:
    """計上した run と計上しない run の取引が混ざれば、計上した側だけを合計し件数を添える。"""
    moment = _at(2023, 1, 10, 9)
    later = _at(2023, 1, 11, 9)
    trades = [
        TradeFact(moment, later, Decimal("1"), SwapFact(Decimal("80"), 1, 0)),
        TradeFact(moment, later, Decimal("1"), SwapFact(Decimal("-20"), 2, 1)),
        TradeFact(moment, later, Decimal("1")),
    ]
    summary = swap_summary(trades, modeled_runs=2, unmodeled_runs=1)
    assert summary is not None
    assert (summary.total, summary.accruals, summary.assumed) == (Decimal("60"), 3, 1)
    assert (summary.modeled, summary.unmodeled) == (2, 1)
    assert (summary.modeled_runs, summary.unmodeled_runs) == (2, 1)
    assert swap_summary(trades[2:], modeled_runs=0, unmodeled_runs=1) is None


def test_the_report_adds_the_swap_block_only_for_a_modelled_run(tmp_path: Path) -> None:
    """単一実行のレポートの指標の節: 費用の指標の後にスワップの小見出し（計上した run だけ）。"""
    plain, swap, ref = _s1(tmp_path)
    swap_dir = _directory(tmp_path / "swap", swap)
    manifest = json.loads((swap_dir / "evaluation.json").read_text(encoding="utf-8"))
    trades = tuple(
        {name: None if value is None else str(value) for name, value in row.items()}
        for row in pl.read_parquet(swap_dir / "TRADES.parquet").iter_rows(named=True)
    )
    evaluation = _Evaluation(manifest=manifest, tables={EvaluationTable.TRADES: trades})
    lines = _swap_lines(SimpleNamespace(evaluation=evaluation))  # type: ignore[arg-type]
    text = "\n".join(lines)
    assert ref.version_id in text
    assert "スワップの合計: 80 JPY" in text
    assert "付与の回数: 1 回（うち仮定付きの値の付与 0 回）" in text
    plain_dir = _directory(tmp_path / "plain", plain)
    plain_manifest = json.loads((plain_dir / "evaluation.json").read_text(encoding="utf-8"))
    plain_evaluation = _Evaluation(manifest=plain_manifest, tables={})
    assert _swap_lines(SimpleNamespace(evaluation=plain_evaluation)) == []  # type: ignore[arg-type]


def test_the_screen_shows_the_swap_only_for_a_modelled_run(tmp_path: Path) -> None:
    """画面: 「あり（値の版 <識別子>、仮定付きの付与 n 件）」。計上しない run の行は今と同じ。"""
    plain, swap, ref = _s1(tmp_path)
    assert summary.swap_modeled_text(ref.version_id, 2) == (
        f"あり（値の版 {ref.version_id}、仮定付きの付与 2 件）"
    )
    assert summary.swap_modeled_text(None, 0) == "あり（仮定付きの付与 0 件）"
    (plain_line,) = summary.trade_lines(plain.trades)[1:]
    (swap_line,) = summary.trade_lines(swap.trades)[1:]
    assert "スワップ" not in plain_line
    assert plain_line.endswith(f"保有 {plain.trades[0].holding}")
    assert swap_line.endswith("スワップ 80 JPY（付与 1 回・仮定付き 0 回）")


def test_the_swap_total_does_not_depend_on_the_stored_row_order() -> None:
    """付与を主キーの順に足すので、保存された表の行の並びで合計の末尾の桁が変わらない（D07 §9.1）。

    28 桁で足すと 80・0.1234567890123456789012345678・−80 は足す順で末尾が違う（Codex 1 巡目）。
    """
    specs = COLUMN_SPECS[TraceTable.SWAP_ACCRUALS]
    amounts = (
        ("2023-01-10T22:00:00Z", "80"),
        ("2023-01-11T22:00:00Z", "0.1234567890123456789012345678"),
        ("2023-01-12T22:00:00Z", "-80"),
    )

    def total(order: tuple[int, ...]) -> Money:
        rows = tuple(
            tuple(
                {
                    "run_id": "r",
                    "position_id": "POS:00000001",
                    "rollover_at": amounts[index][0],
                    "amount_account_amount": amounts[index][1],
                    "amount_account_currency": "JPY",
                    "assumed": "False",
                }[spec.column]
                for spec in specs
            )
            for index in order
        )
        read = TableReadResult(table=TraceTable.SWAP_ACCRUALS, table_present=True, rows=rows)
        sums = _swap_by_position({TraceTable.SWAP_ACCRUALS: _Rows(read, specs)})
        assert sums is not None
        return sums["POS:00000001"].total

    # 80 と −80 を先に足す並び（0, 2, 1）だけ、並べ替えなしなら末尾が違う。
    assert total((0, 2, 1)) == total((0, 1, 2)) == total((2, 0, 1)) == total((1, 2, 0))
