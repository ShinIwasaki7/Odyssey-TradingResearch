"""足のファイルの中身を、足に直さずに manifest と照合すること（D67 第3.1節の 1〜3）。

- 列の文字列のまま計算した本数と内容ダイジェストは、足から計算した物と同じになる（保存形式の 3 種類
  の列の形と、空の partition。1 度に読む行の数によらない）。
- 壊れたファイルは、どの壊れ方でも、どのファイルが・なぜ使えないかを書いた例外 1 つで止まる。
- 引いたときに読む対応表は、作るときも、壊れたファイルの扱いも、同じ決まりに従う。
- 換算の脚のために読む 1 分足の開始の時刻と終値は、足から取った物と同じで、読みながら同じ照合を行う
  （D67 第3.3節）。
- 封印の区分の partition は、許可が無ければファイルを開かない。

人工の足だけを使う。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

import polars as pl
import pytest

from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.adapters import parquet_store
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.application.partition_digest import (
    COVERAGE_COLUMNS,
    MINUTE_COLUMNS,
    PARTITION_COLUMNS,
    partition_digest_hex,
)
from odyssey_fx.marketdata.application.snapshot_access import in_start_order
from odyssey_fx.marketdata.domain.access import AccessClass
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.errors import HoldoutAccessViolation, PartitionFileDamaged
from odyssey_fx.marketdata.domain.snapshot import PartitionId, PartitionRecord
from tests.fixtures.mt5 import market as m5
from tests.fixtures.synthetic import market
from tests.fixtures.synthetic.bar_reads import no_bar_reads
from tests.fixtures.synthetic.counted import CountedBars
from tests.fixtures.synthetic.damaged_bars import DAMAGES, damage

CALENDAR: Final = market.calendar()
WINDOW: Final = Interval(
    start=UtcTime.parse("2026-01-06T00:00:00Z"), end=UtcTime.parse("2026-01-07T00:00:00Z")
)
DIRECTORY: Final = "snap"

Stored = tuple[ParquetSnapshotStore, PartitionRecord, tuple[Bar, ...]]


@pytest.fixture(scope="module")
def shapes(tmp_path_factory: pytest.TempPathFactory) -> dict[str, tuple[Bar, ...]]:
    """保存形式の列の形ごとの足（HistData 経路・MT5 経路の上位足・MT5 経路の 1 分足）。"""
    rules = m5.write_rule_files(tmp_path_factory.mktemp("rules"))
    start = UtcTime.parse("2026-01-06T10:00:00Z")
    # 4 本値がどれも違う足を 1 本置く（別の列の値と取り違えれば分かるように）。
    prices = {start: ("150.010", "150.040", "149.980", "150.020")}
    rows = m5.minute_rows(CALENDAR, WINDOW, prices=prices, spreads={start: -2})
    pending = m5.build_pending(CALENDAR, rules, [m5.MonthSpec(2026, 1, rows)])
    by_timeframe = {
        partition.series.timeframe.id: tuple(bars)
        for partition, bars in pending.partition_bars.items()
    }
    return {
        "plain": market.make_bars(market.series(), market.TF_1H, CALENDAR, WINDOW),
        "coverage": by_timeframe["15m"],
        "minute": by_timeframe["1m"],
    }


def _store(root: Path, bars: tuple[Bar, ...]) -> Stored:
    """足を書いた保存先と、その partition の manifest の記録。"""
    partition = PartitionId(series=bars[0].series, access_class=AccessClass.RESEARCH_HISTORY)
    store = ParquetSnapshotStore(root=root)
    record = PartitionRecord(
        partition_id=partition,
        interval=Interval(start=bars[0].bar_start, end=bars[-1].bar_end),
        bar_count=len(bars),
        digest=ContentDigest.sha256(store.write_partition(DIRECTORY, partition, bars)),
    )
    return store, record, bars


@pytest.fixture
def minute(tmp_path: Path, shapes: dict[str, tuple[Bar, ...]]) -> Stored:
    return _store(tmp_path, shapes["minute"])


@pytest.mark.parametrize("rows_at_once", [7, 96, 20_000])
@pytest.mark.parametrize(
    ("shape", "columns"),
    [
        ("plain", PARTITION_COLUMNS),
        ("coverage", PARTITION_COLUMNS + COVERAGE_COLUMNS),
        ("minute", PARTITION_COLUMNS + MINUTE_COLUMNS),
    ],
)
def test_the_stored_text_has_the_count_and_digest_of_the_bars(
    tmp_path: Path,
    shapes: dict[str, tuple[Bar, ...]],
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    columns: tuple[str, ...],
    rows_at_once: int,
) -> None:
    store, record, bars = _store(tmp_path, shapes[shape])
    path = store.partition_file(DIRECTORY, record.partition_id)
    assert tuple(pl.read_parquet(path).columns) == columns
    assert record.digest.hex == partition_digest_hex(bars)
    monkeypatch.setattr(parquet_store, "_READ_ROWS", rows_at_once)
    store.require_recorded_file(DIRECTORY, record)
    assert store.read_partition(DIRECTORY, record.partition_id) == bars


@pytest.mark.parametrize("rows_at_once", [7, 20_000])
def test_the_minute_closes_are_the_times_and_closes_of_the_bars(
    minute: Stored, monkeypatch: pytest.MonkeyPatch, rows_at_once: int
) -> None:
    store, record, bars = minute
    monkeypatch.setattr(parquet_store, "_READ_ROWS", rows_at_once)
    with no_bar_reads():
        closes = store.read_minute_closes(DIRECTORY, [record])
    assert len(closes) == len(bars)
    for position, bar in enumerate(bars):
        found = closes[position]
        assert (found.bar_start, found.bar_end, found.close) == (
            bar.bar_start,
            bar.bar_end,
            bar.close,
        )
        assert str(found.close) == str(bar.close)
    assert len(store.read_minute_closes(DIRECTORY, [])) == 0


def test_a_bar_that_does_not_last_one_minute_has_no_minute_close(
    tmp_path: Path, shapes: dict[str, tuple[Bar, ...]]
) -> None:
    """終わりの時刻は持たないので、1 分でない足を黙って 1 分足として読まない。"""
    store, record, _ = _store(tmp_path, shapes["plain"])
    store.require_recorded_file(DIRECTORY, record)
    with pytest.raises(PartitionFileDamaged, match="does not last one minute"):
        store.read_minute_closes(DIRECTORY, [record])


def test_an_empty_partition_matches_its_record(tmp_path: Path) -> None:
    partition = PartitionId(series=market.series(), access_class=AccessClass.RESEARCH_HISTORY)
    store = ParquetSnapshotStore(root=tmp_path)
    digest = store.write_partition(DIRECTORY, partition, ())
    assert digest == partition_digest_hex(())
    record = PartitionRecord(partition, WINDOW, 0, ContentDigest.sha256(digest))
    store.require_recorded_file(DIRECTORY, record)


#: 壊れ方ごとの、理由の文の目印。
_REASONS: Final = {
    "truncated": "ComputeError",
    "a column is missing": "the columns are",
    "an old form without the mark": "the columns are",
    "a flipped mark": "hashing to",
    "a row is missing": "it holds",
    "a row is repeated": "it holds",
    "another price": "hashing to",
    "an impossible bar": "hashing to",
    "an empty cell": "1 row\\(s\\) have an empty cell",
}


def _check(store: ParquetSnapshotStore, record: PartitionRecord) -> None:
    store.require_recorded_file(DIRECTORY, record)


def _read_closes(store: ParquetSnapshotStore, record: PartitionRecord) -> None:
    store.read_minute_closes(DIRECTORY, [record])


@pytest.mark.parametrize("use", [_check, _read_closes])
@pytest.mark.parametrize("kind", DAMAGES)
def test_a_damaged_file_is_named_with_the_reason(
    minute: Stored, kind: str, use: Callable[[ParquetSnapshotStore, PartitionRecord], None]
) -> None:
    store, record, _ = minute
    path = store.partition_file(DIRECTORY, record.partition_id)
    damage(path, kind)
    if kind == "missing":
        with pytest.raises(FileNotFoundError) as missing:
            use(store, record)
        assert str(path) in str(missing.value)
        return
    with pytest.raises(PartitionFileDamaged, match=_REASONS[kind]) as damaged:
        use(store, record)
    assert str(path) in str(damaged.value)


def test_bars_in_another_order_are_not_the_recorded_file(minute: Stored) -> None:
    """書き出しはいつも開始の時刻の順なので、照合は行を並べ替えない。"""
    store, record, _ = minute
    path = store.partition_file(DIRECTORY, record.partition_id)
    pl.read_parquet(path).reverse().write_parquet(path)
    with pytest.raises(PartitionFileDamaged, match="hashing to"):
        store.require_recorded_file(DIRECTORY, record)


def test_an_internal_stop_of_the_file_library_is_reported_as_damage(
    minute: Stored, monkeypatch: pytest.MonkeyPatch
) -> None:
    """表を読むツールの内部の停止は `Exception` の仲間ではないが、同じ例外にまとめる。"""
    store, record, _ = minute

    def stop(*args: Any, **kwargs: Any) -> Any:
        raise pl.exceptions.PanicException("internal stop")

    monkeypatch.setattr(pl, "scan_parquet", stop)
    with pytest.raises(PartitionFileDamaged, match="PanicException: internal stop"):
        store.require_recorded_file(DIRECTORY, record)
    with pytest.raises(PartitionFileDamaged, match="PanicException: internal stop"):
        store.bars_on_demand(DIRECTORY, [record.partition_id])[record.partition_id]


def test_bars_on_demand_are_read_each_time_they_are_asked_for(
    minute: Stored, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, record, bars = minute
    reads: list[Path] = []
    read = parquet_store._read_bars

    def spy(path: Path, *args: Any) -> tuple[Bar, ...]:
        reads.append(path)
        return read(path, *args)

    monkeypatch.setattr(parquet_store, "_read_bars", spy)
    lazy = store.bars_on_demand(DIRECTORY, [record.partition_id])
    assert list(lazy) == [record.partition_id] and len(lazy) == 1
    assert reads == []
    assert dict(lazy.items()) == {record.partition_id: bars}
    assert lazy[record.partition_id] == bars
    assert len(reads) == 2
    other = PartitionId(series=market.series(), access_class=AccessClass.RESEARCH_HISTORY)
    with pytest.raises(KeyError):
        lazy[other]


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("truncated", "ComputeError"),
        ("a column is missing", "KeyError: 'close'"),
        ("an old form without the mark", "no negative_spread column"),
        ("a flipped mark", "does not match spread"),
        ("an impossible bar", "low <= min"),
        ("an empty cell", "None"),
    ],
)
def test_a_file_damaged_after_the_check_is_named_when_its_bars_are_asked_for(
    minute: Stored, kind: str, reason: str
) -> None:
    store, record, _ = minute
    lazy = store.bars_on_demand(DIRECTORY, [record.partition_id])
    path = store.partition_file(DIRECTORY, record.partition_id)
    damage(path, kind)
    with pytest.raises(PartitionFileDamaged, match=reason) as damaged:
        lazy[record.partition_id]
    assert str(path) in str(damaged.value)
    path.unlink()
    with pytest.raises(FileNotFoundError):
        lazy[record.partition_id]


def test_a_sealed_partition_is_refused_before_its_file_is_opened(tmp_path: Path) -> None:
    week = UtcTime.parse("2024-01-07T22:00:00Z")
    sealed = PartitionId(market.series(), AccessClass.HOLDOUT_SINCE_2024, week)
    store = ParquetSnapshotStore(root=tmp_path)
    path = store.partition_file(DIRECTORY, sealed)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not a parquet file")  # 開けば別の例外になる
    record = PartitionRecord(sealed, WINDOW, 1, ContentDigest.sha256("0" * 64))
    with pytest.raises(HoldoutAccessViolation, match="no permit was given"):
        store.require_recorded_file(DIRECTORY, record)
    with pytest.raises(HoldoutAccessViolation, match="no permit was given"):
        store.read_minute_closes(DIRECTORY, [record])
    with pytest.raises(HoldoutAccessViolation, match="no permit was given"):
        store.bars_on_demand(DIRECTORY, [sealed])[sealed]


def test_bars_already_in_order_are_not_copied(shapes: dict[str, tuple[Bar, ...]]) -> None:
    bars = shapes["plain"]
    assert in_start_order(bars) is bars
    assert in_start_order(list(bars)) == bars
    assert type(in_start_order(CountedBars(bars))) is tuple
    assert in_start_order(bars[::-1]) == bars
