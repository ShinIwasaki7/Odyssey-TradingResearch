"""保存した記録を読む 2 つの所が、直す前と同じ答えを返すこと（D65 §3.2 の 8・9。PR 1）。

- 判断履歴の表の読み出し（`FileSystemResultRepository.read_table`）は、要求した列だけを開く。直す
  前の算法（全部の列を開いてから選ぶ。`_reference_read`）と、人工の表・列の選び方・壊し方を変えて
  比べる。
  変わってよいのは、**要求しない列の破損に気づかない**ことだけである。
- 独立口座の run の日次の収益率（`run_daily_returns`）は、記録票を 1 回だけ読む。直す前の算法
  （記録票を 2 回読む。`_reference_returns`）と、答えと失敗の文を比べる。
"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Final

import polars as pl
import pytest

from odyssey_fx.backtest.trace.manifest import RunManifest
from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemResultRepository,
    _list_column,
    run_directory,
)
from odyssey_fx.evaluation.application.evaluate_run import equity_points
from odyssey_fx.evaluation.application.loss_side import run_daily_returns
from odyssey_fx.evaluation.application.ports import (
    ColumnValueKind,
    ManifestReadFailure,
    ResultRepository,
    TableReadResult,
    TraceColumnSpec,
)
from odyssey_fx.evaluation.domain.deflated_downside import DailyReturns
from odyssey_fx.evaluation.domain.deflated_sharpe import daily_returns
from odyssey_fx.evaluation.domain.metrics import MetricUnavailableReason, trading_day_ends
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from tests.fixtures.evaluation import traces

_TABLE: Final = TraceTable.EVALUATIONS
_RUN: Final = RunId(digest("a run of the reader test"))


# --- 要求した列だけを開く ------------------------------------------------------------------------


def _reference_read(path: Path, columns: tuple[TraceColumnSpec, ...]) -> TableReadResult:
    """直す前の `read_table` の写し（全部の列を開いてから選ぶ）。"""
    names = tuple(spec.column for spec in columns)
    kinds = tuple(spec.value_kind for spec in columns)
    if not path.is_file():
        return TableReadResult(table=_TABLE, table_present=False)
    frame = pl.read_parquet(path)
    missing = tuple(name for name in names if name not in frame.columns)
    if missing:
        return TableReadResult(table=_TABLE, table_present=True, missing_columns=missing)
    rows = [
        tuple(
            _list_column(value)
            if kind is ColumnValueKind.LIST_STRING
            else (None if value is None else str(value))
            for value, kind in zip(record, kinds, strict=True)
        )
        for record in frame.select(list(names)).iter_rows()
    ]
    return TableReadResult(table=_TABLE, table_present=True, rows=tuple(rows))


def _spec(column: str, kind: ColumnValueKind = ColumnValueKind.STRING) -> TraceColumnSpec:
    return TraceColumnSpec(table=_TABLE, column=column, value_kind=kind, required=True)


def _place(root: Path) -> Path:
    directory = run_directory(root, _RUN)
    directory.mkdir(parents=True)
    return directory / f"{_TABLE.value}.parquet"


def _answer(read: Callable[[], TableReadResult]) -> object:
    """読んだ結果か、送出した例外の型と文。"""
    try:
        return read()
    except (pl.exceptions.PolarsError, OSError) as exc:
        return type(exc), str(exc)


#: 人工の表の列の作り方（列の型ごと。どれも空の値を混ぜる）。
_COLUMNS: Final[Mapping[str, tuple[pl.DataType, Callable[[random.Random], object]]]] = {
    "text": (pl.String(), lambda draw: draw.choice(["", "あ", "x" * draw.randrange(40)])),
    "decimal_text": (pl.String(), lambda draw: f"{draw.randrange(10**9)}.{draw.randrange(1000)}"),
    "count": (pl.Int64(), lambda draw: draw.randrange(-5, 10**12)),
    "flag": (pl.Boolean(), lambda draw: draw.random() < 0.5),
    "ratio": (pl.Float64(), lambda draw: draw.random()),
    "items": (
        pl.List(pl.String()),
        lambda draw: [draw.choice("abc") for _ in range(draw.randrange(4))],
    ),
    "never": (pl.Null(), lambda draw: None),
}


def test_reading_only_the_requested_columns_gives_the_same_answer(tmp_path: Path) -> None:
    """列の型・行の数（0 行も）・列の順・無い列・型の合わない列を混ぜた 300 通り。"""
    path = _place(tmp_path)
    repository = FileSystemResultRepository(root=tmp_path)
    draw = random.Random(659)
    seen = {"rows": 0, "empty": 0, "missing": 0}
    for _ in range(300):
        height = draw.choice((0, 1, 3, 40))
        written = draw.sample(tuple(_COLUMNS), k=draw.randrange(1, len(_COLUMNS) + 1))
        pl.DataFrame(
            {
                name: [
                    None if draw.random() < 0.2 else _COLUMNS[name][1](draw) for _ in range(height)
                ]
                for name in written
            },
            schema={name: _COLUMNS[name][0] for name in written},
        ).write_parquet(path)
        pool = [*written, *draw.sample(("absent_1", "absent_2"), k=draw.choice((0, 0, 1, 2)))]
        specs = tuple(
            # 並びの列は並びとしてだけ読む（ほかの型の列は、宣言した型に合わなくても文字列で返す）。
            _spec(name, ColumnValueKind.LIST_STRING if name == "items" else ColumnValueKind.INT)
            for name in draw.sample(pool, k=draw.randrange(1, len(pool) + 1))
        )
        expected = _reference_read(path, specs)
        assert repository.read_table(_RUN, _TABLE, specs) == expected
        seen["missing" if expected.missing_columns else "rows" if expected.rows else "empty"] += 1
    assert min(seen.values()) >= 20, seen


@pytest.mark.parametrize("content", [None, b"", b"not a parquet file", b"PAR1PAR1", "truncated"])
def test_an_absent_or_broken_file_fails_as_before(
    tmp_path: Path, content: bytes | str | None
) -> None:
    path = _place(tmp_path)
    if content == "truncated":
        pl.DataFrame({"text": ["x"] * 100}).write_parquet(path)
        path.write_bytes(path.read_bytes()[:-12])
    elif isinstance(content, bytes):
        path.write_bytes(content)
    repository = FileSystemResultRepository(root=tmp_path)
    for specs in ((_spec("text"),), (_spec("absent"),), (_spec("absent"), _spec("text"))):
        expected = _answer(lambda specs=specs: _reference_read(path, specs))  # type: ignore[misc]
        assert _answer(lambda specs=specs: repository.read_table(_RUN, _TABLE, specs)) == expected  # type: ignore[misc]
        assert isinstance(expected, tuple) == (content is not None)


def test_a_broken_column_is_noticed_exactly_when_it_is_requested(tmp_path: Path) -> None:
    """要求した列の破損は直す前と同じ例外になり、要求しない列の破損には気づかない（D65 §3.2 の 9）。

    無い列と壊れた列を一緒に要求したときも、直す前と同じく例外が先に出る。
    """
    path = _place(tmp_path)
    draw = random.Random(7)
    first, last = ([f"{draw.getrandbits(256):064x}" for _ in range(2000)] for _ in range(2))
    pl.DataFrame({"first": first, "last": last}).write_parquet(path)
    whole = path.read_bytes()
    at = 3 * len(whole) // 4  # 後ろの列の中身の真ん中
    path.write_bytes(
        whole[:at] + bytes(255 - byte for byte in whole[at : at + 64]) + whole[at + 64 :]
    )
    repository = FileSystemResultRepository(root=tmp_path)

    for specs in ((_spec("last"),), (_spec("first"), _spec("last")), (_spec("no"), _spec("last"))):
        before = _answer(lambda specs=specs: _reference_read(path, specs))  # type: ignore[misc]
        assert isinstance(before, tuple) and before[0] is pl.exceptions.ComputeError
        assert _answer(lambda specs=specs: repository.read_table(_RUN, _TABLE, specs)) == before  # type: ignore[misc]

    read = repository.read_table(_RUN, _TABLE, (_spec("first"),))
    assert read.rows == tuple((value,) for value in first)
    assert repository.read_table(_RUN, _TABLE, (_spec("no"),)).missing_columns == ("no",)


# --- 日次の収益率 --------------------------------------------------------------------------------


def _reference_returns(
    repository: ResultRepository, run_id: RunId, calendar: TradingCalendar
) -> DailyReturns:
    """直す前の `run_daily_returns` の写し（資産の系列を読むときに、記録票をもう一度読む）。"""
    manifest = repository.read_manifest(run_id)
    if not isinstance(manifest, RunManifest):
        raise KernelValueError(f"the run manifest of {run_id} cannot be read (D24 §4)")
    points = equity_points(repository, run_id)
    if isinstance(points, str):
        raise KernelValueError(f"{points} (D24 §4)")
    ends = trading_day_ends(calendar, manifest.config.run_interval)
    if ends is None:
        return MetricUnavailableReason.INPUT_NOT_AVAILABLE
    found = daily_returns(manifest.config.account.initial_balance.amount, points, ends)
    return MetricUnavailableReason.UNDEFINED_DENOMINATOR if found is None else found


class _Counting(traces.FakeRepository):
    """記録票を読んだ回数を数える読み書き口。"""

    reads = 0

    def read_manifest(self, run_id: RunId) -> RunManifest | ManifestReadFailure:
        self.reads += 1
        return super().read_manifest(run_id)


def _broken_equity(run_id: str) -> dict[TraceTable, list[traces.Row]]:
    tables = traces.t01_tables(run_id)
    rows = tables[TraceTable.LEDGER_SNAPSHOTS]
    tables[TraceTable.LEDGER_SNAPSHOTS] = [{**rows[0], "equity_amount": "x"}, *rows[1:]]
    return tables


@pytest.mark.parametrize(
    "case", ["readable", "no_manifest", "no_table", "no_column", "broken_value"]
)
def test_the_daily_returns_read_the_manifest_once_and_give_the_same_answer(case: str) -> None:
    manifest = traces.manifest_for()
    run_id = manifest.run_id
    snapshots = TraceTable.LEDGER_SNAPSHOTS
    tables = (_broken_equity if case == "broken_value" else traces.t01_tables)(str(run_id))

    def repository() -> _Counting:
        return _Counting(
            manifest=manifest,
            tables=tables,
            absent=frozenset({snapshots}) if case == "no_table" else frozenset(),
            dropped_columns=(
                {snapshots: frozenset({"balance_amount"})} if case == "no_column" else {}
            ),
            manifest_failure="broken" if case == "no_manifest" else None,
        )

    now, before = repository(), repository()
    if case == "readable":
        found = run_daily_returns(now, run_id, traces.CALENDAR)
        assert found == _reference_returns(before, run_id, traces.CALENDAR)
        assert isinstance(found, tuple) and found
    else:
        with pytest.raises(KernelValueError) as expected:
            _reference_returns(before, run_id, traces.CALENDAR)
        with pytest.raises(KernelValueError) as caught:
            run_daily_returns(now, run_id, traces.CALENDAR)
        assert str(caught.value) == str(expected.value)
    assert now.reads == 1
    assert before.reads == (1 if case == "no_manifest" else 2)
