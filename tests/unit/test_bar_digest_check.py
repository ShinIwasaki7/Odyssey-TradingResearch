"""1 分足の中身を保存データの記録と照らすツール（D50 第5.5節。`tools/survey/bar_digest_check.py`）。

人工のデータだけを使う（一時フォルダに、作り話の値の 1 分足の snapshot を 8 通貨ぶん書く）。本物の
snapshot と 1 分足は開かない。確かめること: 合否と終了コード、表のツールと同じ partition だけを読む
こと、2024 年以降と研究履歴でない区分を開く前に止めること、どの場面でも目印の値が出力に出ないこと。
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from odyssey_fx.app.config.time_rules import load_time_rule_table
from odyssey_fx.common.money import Price
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.domain.access import AccessClass
from odyssey_fx.marketdata.domain.bar import Bar, MinuteSource, Provenance, ProvenanceKind
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.snapshot import (
    Approval,
    Mt5AcquisitionRecord,
    Mt5ConversionRecord,
    PartitionId,
    SeriesManifest,
)
from odyssey_fx.marketdata.domain.time_rule import TimeRuleTableRef, TimeRuleVariant
from tests.fixtures.backtest.conversion import minute_series
from tests.fixtures.synthetic import snapshots as synthetic
from tools.survey import bar_digest_check as check
from tools.survey import spread_table as st
from tools.survey import tick_time_table as tt

pytestmark = pytest.mark.repo_inputs("docs/design/time_rules/")

REPO = Path(__file__).resolve().parents[2]
#: 目印の値（あり得ない大きさの作り話。どの出力にも出てはいけない）。
OPEN, HIGH, LOW, CLOSE = "98761.111", "98764.444", "98760.222", "98762.333"
VOLUME = "8675309"
SPREAD = 7654321
SENTINELS = (OPEN, HIGH, LOW, CLOSE, VOLUME, str(SPREAD)[:-1])
START = UtcTime.parse("2019-03-12T10:00:00Z")


def _bars(series: SeriesId, start: UtcTime = START, count: int = 3) -> list[Bar]:
    out = []
    for i in range(count):
        begin: datetime = start.value + timedelta(minutes=i)
        end = UtcTime(begin + timedelta(minutes=1))
        out.append(
            Bar(
                series=series,
                interval=Interval(start=UtcTime(begin), end=end),
                open=Price(Decimal(OPEN)),
                high=Price(Decimal(HIGH)),
                low=Price(Decimal(LOW)),
                close=Price(Decimal(CLOSE)),
                volume=Decimal(VOLUME),
                available_at=end,
                provenance=Provenance(kind=ProvenanceKind.HISTDATA, source_ref="artificial"),
                coverage=None,
                minute=MinuteSource(
                    api_time=int(begin.timestamp()), time_rule_row=1, spread=SPREAD + i
                ),
            )
        )
    return out


def _write_snapshot(
    root: Path,
    pair: str,
    *,
    access_class: AccessClass = AccessClass.RESEARCH_HISTORY,
    start: UtcTime = START,
    variant: TimeRuleVariant = TimeRuleVariant.STANDARD,
) -> str:
    """1 通貨の 1 分足の partition 1 個を持つ、承認済みの人工の snapshot を書く。"""
    table = load_time_rule_table(REPO / tt.MT5_TABLE, REPO / tt.MT5_APPROVED)
    series = minute_series(Symbol(pair))
    partition = PartitionId(series=series, access_class=access_class, period_start=None)
    bars = _bars(series, start)
    record = synthetic.record_for(partition, bars)
    base = synthetic.manifest(
        partitions=(record,),
        series_records=(
            SeriesManifest(
                series_id=series,
                covered_interval=record.interval,
                bar_count=len(bars),
                partitions=(partition,),
            ),
        ),
        approval=Approval(
            approved_by="試験",
            approved_at=UtcTime.parse("2026-11-20T00:00:00Z"),
            comment="人工",
        ),
    )
    mt5 = Mt5ConversionRecord(
        route="oanda_mt5_m1",
        column_mapping="oanda_mt5_m1@1",
        fetch_manifest_sha256="a" * 64,
        time_rule_table=TimeRuleTableRef(
            table_id=table.table_id, version=table.version, sha256=table.sha256, variant=variant
        ),
        acquisitions=(
            Mt5AcquisitionRecord(
                symbol=Symbol(pair), data_interval=record.interval, acquired=(record.interval,)
            ),
        ),
    )
    manifest = replace(base, conversion=replace(synthetic.CONVERSION, mt5=mt5))
    snapshot_id = str(manifest.snapshot_id())
    store = ParquetSnapshotStore(root=root)
    store.write_manifest(snapshot_id, manifest)
    store.write_integrity_report(snapshot_id, synthetic.EMPTY_REPORT)
    store.write_partition(snapshot_id, partition, bars)
    return snapshot_id


@pytest.fixture
def snapshots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """8 通貨の人工の snapshot の保存先のフォルダ（表のツールの一覧を、その識別子に差し替える）。"""
    root = tmp_path / "snapshots"
    monkeypatch.setattr(st, "MT5_SNAPSHOTS", {p: _write_snapshot(root, p) for p in st.PAIRS})
    return root


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """開いた partition のファイル（ツールの読み口と、表のツールの読み口の両方）。"""
    paths: list[Path] = []

    def spy(name: str) -> None:
        original: Callable[..., Any] = getattr(pl, name)

        def wrapped(source: Path, *args: Any, **kwargs: Any) -> Any:
            paths.append(Path(source))
            return original(source, *args, **kwargs)

        monkeypatch.setattr(pl, name, wrapped)

    spy("read_parquet")
    spy("scan_parquet")
    return paths


def _file(root: Path, pair: str) -> Path:
    (path,) = (root / st.MT5_SNAPSHOTS[pair]).rglob("bars.parquet")
    return path


def _change(path: Path, column: str, value: str) -> None:
    """最初の足の 1 つの列だけを書き換える（記録は変えない）。"""
    frame = pl.read_parquet(path)
    values = frame.get_column(column).to_list()
    values[0] = value
    frame.with_columns(pl.Series(column, values, dtype=pl.String)).write_parquet(path)


def _run(
    root: Path, capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> tuple[int, str]:
    """ツールを実行し、終了コードと標準出力を返す。目印の値がどこにも出ないことを毎回確かめる。"""
    capfd.readouterr()
    code = check.main(["--snapshots", str(root)])
    out, err = capfd.readouterr()
    for sentinel in SENTINELS:
        assert sentinel not in out + err + caplog.text
    assert err == ""
    return code, out


def test_all_pairs_pass_and_the_output_carries_what_the_approval_pr_records(
    snapshots: Path, capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    code, out = _run(snapshots, capfd, caplog)
    assert code == 0
    clue = st.built_from(REPO)
    lines = out.splitlines()
    assert lines[0] == f"ツールのコミット: {clue['git_commit']}"
    assert lines[1].startswith("未コミットの直し: ")
    assert lines[2] == f"snapshot の保存先: {snapshots.resolve()}"
    assert lines[3:11] == [f"{p}: 合格（snapshot {st.MT5_SNAPSHOTS[p]}）" for p in st.PAIRS]
    assert lines[11:] == [
        "照らしたファイル: 8 個のうち 8 個",
        "結果: 合格（8 通貨のうち 8 通貨が記録と同じ）",
    ]


def test_reads_exactly_the_files_the_table_tool_reads(
    snapshots: Path,
    opened: list[Path],
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    reader = st.snapshot_bar_reader(snapshots, REPO)
    for pair in st.PAIRS:
        reader(pair)
    by_table_tool = list(opened)
    opened.clear()
    assert _run(snapshots, capfd, caplog)[0] == 0
    assert opened == by_table_tool
    assert len(opened) == 8


@pytest.mark.parametrize(
    ("column", "value"),
    [("close", "98763.000"), ("spread", str(SPREAD + 9)), ("volume", "8675310")],
)
def test_a_changed_value_fails_that_pair_and_the_rest_are_still_checked(
    snapshots: Path,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    column: str,
    value: str,
) -> None:
    path = _file(snapshots, "EURJPY")
    _change(path, column, value)
    code, out = _run(snapshots, capfd, caplog)
    assert code == 1
    assert value not in out
    where = path.relative_to(snapshots)
    assert f"EURJPY: 不合格 — 1 分足の中身が記録と違う（{where}）" in out
    assert out.count(": 合格（snapshot ") == 7
    assert "照らしたファイル: 8 個のうち 8 個" in out
    assert "結果: 不合格（8 通貨のうち 7 通貨が記録と同じ）" in out


def test_a_missing_bar_fails(
    snapshots: Path, capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    path = _file(snapshots, "USDCHF")
    pl.read_parquet(path).head(2).write_parquet(path)
    code, out = _run(snapshots, capfd, caplog)
    assert code == 1
    assert "USDCHF: 不合格 — 1 分足の中身が記録と違う" in out


@pytest.mark.parametrize(
    ("column", "value"),
    [
        # 印の列が spread と合わない（読む口の例外の文に spread の値が入る）。
        ("negative_spread", "true"),
        # 数として読めない価格・出来高・スプレッド（例外の文に元の文字列が入りうる）。
        ("open", OPEN + "x"),
        ("volume", VOLUME + "x"),
        ("spread", f"{SPREAD}x"),
        # 高値が始値より低い足（足の構築の検査で落ちる）。
        ("high", LOW),
    ],
)
def test_an_unreadable_bar_fails_without_showing_its_value(
    snapshots: Path,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    column: str,
    value: str,
) -> None:
    path = _file(snapshots, "GBPUSD")
    _change(path, column, value)
    code, out = _run(snapshots, capfd, caplog)
    assert code == 1
    assert "GBPUSD: 不合格 — 1 分足のファイルが読めない（" in out
    assert str(path.relative_to(snapshots)) in out
    assert "照らしたファイル: 8 個のうち 7 個" in out


def test_the_swallowed_error_really_carries_a_value(snapshots: Path) -> None:
    """上のテストが空振りでないことの検証: 読む口の例外の文には、スプレッドの値が入る。"""
    _change(_file(snapshots, "GBPUSD"), "negative_spread", "true")
    store = ParquetSnapshotStore(root=snapshots)
    snapshot_id = st.MT5_SNAPSHOTS["GBPUSD"]
    (record,) = store.read_manifest(snapshot_id).partitions
    with pytest.raises(Exception, match=str(SPREAD)):
        store.read_partition(snapshot_id, record.partition_id)


@pytest.mark.parametrize("damage", ["broken", "missing"])
def test_a_broken_or_missing_file_fails(
    snapshots: Path,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    damage: str,
) -> None:
    path = _file(snapshots, "USDJPY")
    if damage == "broken":
        path.write_bytes(f"broken {OPEN} {SPREAD}".encode())
    else:
        path.unlink()
    code, out = _run(snapshots, capfd, caplog)
    assert code == 1
    assert "USDJPY: 不合格 — 1 分足のファイルが読めない（" in out


def test_an_internal_stop_of_the_file_library_is_reported_as_unreadable(
    snapshots: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    def panic(*_args: Any, **_kwargs: Any) -> Any:
        raise pl.exceptions.PanicException(f"value {OPEN}")

    monkeypatch.setattr(pl, "scan_parquet", panic)
    code, out = _run(snapshots, capfd, caplog)
    assert code == 1
    assert out.count("1 分足のファイルが読めない（PanicException）") == 8


@pytest.mark.parametrize("fails", [False, True])
def test_text_written_straight_to_the_terminal_while_reading_is_discarded(
    snapshots: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    fails: bool,
) -> None:
    """外部の部品が Python を通さずに書く文も出ない。その前後のツールの行は欠けない。"""
    original = pl.scan_parquet

    def noisy(*args: Any, **kwargs: Any) -> Any:
        os.write(1, f"native {OPEN}\n".encode())
        os.write(2, f"native {SPREAD}\n".encode())
        print(f"buffered {CLOSE}")
        print(f"buffered {CLOSE}", file=sys.stderr)
        if fails:
            raise pl.exceptions.PanicException(f"value {OPEN}")
        return original(*args, **kwargs)

    monkeypatch.setattr(pl, "scan_parquet", noisy)
    code, out = _run(snapshots, capfd, caplog)
    assert code == (1 if fails else 0)
    assert "native" not in out
    assert "buffered" not in out
    lines = out.splitlines()
    assert len(lines) == 13
    assert [line.split(":")[0] for line in lines[3:11]] == list(st.PAIRS)
    assert lines[12].startswith("結果: ")


@pytest.mark.parametrize(
    ("access_class", "start"),
    [
        # 研究履歴でも、終わりが 2024-01-01T00:00Z より後（作り話の足）。
        (AccessClass.RESEARCH_HISTORY, "2023-12-31T23:59:00Z"),
        # 研究履歴でない区分。
        (AccessClass.LEGACY_HOLDOUT, "2019-03-12T10:00:00Z"),
    ],
)
def test_partitions_from_2024_or_outside_the_research_history_are_never_opened(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    opened: list[Path],
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    access_class: AccessClass,
    start: str,
) -> None:
    root = tmp_path / "snapshots"
    ids = {
        p: _write_snapshot(root, p, access_class=access_class, start=UtcTime.parse(start))
        for p in st.PAIRS
    }
    monkeypatch.setattr(st, "MT5_SNAPSHOTS", ids)
    code, out = _run(root, capfd, caplog)
    assert code == 1
    assert opened == []
    assert out.count("開く前に止めた（ScanRefused）") == 8
    assert "照らしたファイル: 8 個のうち 0 個" in out


def test_a_snapshot_not_on_the_standard_time_table_is_never_opened(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    opened: list[Path],
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    root = tmp_path / "snapshots"
    other = next(v for v in TimeRuleVariant if v is not TimeRuleVariant.STANDARD)
    ids = {p: _write_snapshot(root, p, variant=other) for p in st.PAIRS}
    monkeypatch.setattr(st, "MT5_SNAPSHOTS", ids)
    code, out = _run(root, capfd, caplog)
    assert code == 1
    assert opened == []
    assert out.count("標準の組ではないので、開く前に止めた") == 8


def test_an_altered_record_fails_before_opening_the_bars(
    snapshots: Path,
    opened: list[Path],
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """1 分足と記録を一緒に書き換えても、snapshot の識別子が合わないので合格にならない。"""
    manifest = snapshots / st.MT5_SNAPSHOTS["AUDUSD"] / "manifest.json"
    text = manifest.read_text(encoding="utf-8")
    assert text.count('"bar_count": 3') == 2
    manifest.write_text(text.replace('"bar_count": 3', '"bar_count": 2'), encoding="utf-8")
    code, out = _run(snapshots, capfd, caplog)
    assert code == 1
    assert "AUDUSD: 不合格 — snapshot の記録が読めない（MarketDataValueError）" in out
    assert len(opened) == 7


def test_a_failure_before_reading_is_a_failure(
    snapshots: Path,
    monkeypatch: pytest.MonkeyPatch,
    opened: list[Path],
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    def refuse(_root: Path) -> dict[str, Any]:
        raise st.ScanRefused("人工の失敗")

    monkeypatch.setattr(st, "built_from", refuse)
    code, out = _run(snapshots, capfd, caplog)
    assert code == 1
    assert out == "結果: 不合格（1 分足を読む前の準備で止まった: ScanRefused）\n"
    assert opened == []
