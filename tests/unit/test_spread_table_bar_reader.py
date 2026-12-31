"""幅の表のツールの 1 分足の読み口（`snapshot_bar_reader`。D50 第5.2節の 2）の単体テスト。

人工のデータだけを使う（研究用 snapshot の保存先を偽の物に差し替え、架空のスプレッドの列を書いた
parquet を読ませる）。本物の snapshot と 1 分足は開かない。2024 年以降の partition は開く前に断る
こと（ADR-0037・ADR-0046）を確かめる。D50 の実装 PR 2 で、PR 1 の設計適合レビューの指摘により
足した。
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import polars as pl
import pytest

from odyssey_fx.app.config.time_rules import load_time_rule_table
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.access import AccessClass
from odyssey_fx.marketdata.domain.snapshot import PartitionId, PartitionRecord
from tests.fixtures.backtest.conversion import minute_series
from tools.survey import spread_table as st
from tools.survey import tick_time_table as tt

pytestmark = pytest.mark.repo_inputs("docs/design/time_rules/")

REPO = Path(__file__).resolve().parents[2]


def _record(access_class: AccessClass, end: str, symbol: str = "USDJPY") -> PartitionRecord:
    return PartitionRecord(
        partition_id=PartitionId(
            series=minute_series(Symbol(symbol)),
            access_class=access_class,
            period_start=None,
        ),
        interval=Interval(start=UtcTime.parse("2016-12-30T22:00:00Z"), end=UtcTime.parse(end)),
        bar_count=1,
        digest=ContentDigest(algorithm="sha256", hex="0" * 64),
    )


class _FakeStore:
    """`ParquetSnapshotStore` の代わり（開いた snapshot と partition のファイルを記録する）。"""

    def __init__(
        self,
        root: Path,
        *,
        records: list[PartitionRecord],
        file: Path,
        variant: str = "standard",
        sha256: str | None = None,
    ) -> None:
        self.root = root
        self.records = records
        self.file = file
        self.variant = variant
        self.sha256 = sha256
        self.opened: list[str] = []
        self.files: list[Any] = []

    def open_readable(self, snapshot_id: str) -> Any:
        self.opened.append(snapshot_id)
        table = SimpleNamespace(variant=SimpleNamespace(value=self.variant), sha256=self.sha256)
        manifest = SimpleNamespace(
            conversion=SimpleNamespace(mt5=SimpleNamespace(time_rule_table=table)),
            partitions=self.records,
        )
        return SimpleNamespace(manifest=manifest)

    def partition_file(self, snapshot_id: str, partition_id: PartitionId) -> Path:
        self.files.append(partition_id)
        return self.file


def _mt5_sha() -> str:
    return load_time_rule_table(REPO / tt.MT5_TABLE, REPO / tt.MT5_APPROVED).sha256


def _parquet(path: Path, rows: list[tuple[str, int]]) -> Path:
    pl.DataFrame(
        {
            "bar_start": [r[0] for r in rows],
            "spread": [r[1] for r in rows],
            "open": [1.0] * len(rows),
        }
    ).write_parquet(path)
    return path


def _install(monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> list[_FakeStore]:
    made: list[_FakeStore] = []

    def factory(root: Path) -> _FakeStore:
        store = _FakeStore(root, **kwargs)
        made.append(store)
        return store

    monkeypatch.setattr(st, "ParquetSnapshotStore", factory)
    return made


def _epoch(text: str) -> int:
    return int(datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp())


def test_reads_only_the_time_and_spread_columns_of_the_research_period(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 架空の列の値。研究期間（2017-01-01〜2023-12-31）の外の行は読まない。
    file = _parquet(
        tmp_path / "bars.parquet",
        [
            ("2016-12-31T23:59:00Z", 9),
            ("2017-01-01T00:00:00Z", 4),
            ("2019-03-12T10:00:00Z", -1),
            ("2023-12-31T23:59:00Z", 3),
        ],
    )
    made = _install(
        monkeypatch,
        records=[_record(AccessClass.RESEARCH_HISTORY, "2023-12-29T22:00:00Z")],
        file=file,
        sha256=_mt5_sha(),
    )
    frame = st.snapshot_bar_reader(tmp_path / "snapshots", REPO)("USDJPY")
    assert frame.columns == ["minute", "spread"]
    assert frame.rows() == [
        (_epoch("2017-01-01T00:00:00Z"), 4),
        (_epoch("2019-03-12T10:00:00Z"), -1),
        (_epoch("2023-12-31T23:59:00Z"), 3),
    ]
    (store,) = made
    assert store.opened == [st.MT5_SNAPSHOTS["USDJPY"]]
    assert len(store.files) == 1


@pytest.mark.parametrize(
    ("access_class", "end"),
    [
        # 研究履歴でも終わりが 2024-01-01T00:00Z より後の partition（2024 年以降を含む）。
        (AccessClass.RESEARCH_HISTORY, "2024-01-02T00:00:00Z"),
        # 研究履歴でない区分。
        (AccessClass.LEGACY_HOLDOUT, "2023-12-29T22:00:00Z"),
    ],
)
def test_refuses_partitions_from_2024_or_outside_the_research_history_before_opening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, access_class: AccessClass, end: str
) -> None:
    file = _parquet(tmp_path / "bars.parquet", [("2019-03-12T10:00:00Z", 4)])
    made = _install(monkeypatch, records=[_record(access_class, end)], file=file, sha256=_mt5_sha())
    with pytest.raises(st.ScanRefused):
        st.snapshot_bar_reader(tmp_path / "snapshots", REPO)("USDJPY")
    # partition のファイルの保存先を引く前に止まる（開かない）。
    assert made[0].files == []


@pytest.mark.parametrize(
    ("variant", "sha256"),
    [("standard", "f" * 64), ("candidate", None)],
)
def test_refuses_a_snapshot_not_on_the_approved_standard_mt5_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variant: str, sha256: str | None
) -> None:
    file = _parquet(tmp_path / "bars.parquet", [("2019-03-12T10:00:00Z", 4)])
    made = _install(
        monkeypatch,
        records=[_record(AccessClass.RESEARCH_HISTORY, "2023-12-29T22:00:00Z")],
        file=file,
        variant=variant,
        sha256=_mt5_sha() if sha256 is None else sha256,
    )
    with pytest.raises(st.ScanRefused, match="MT5"):
        st.snapshot_bar_reader(tmp_path / "snapshots", REPO)("USDJPY")
    assert made[0].files == []


def test_refuses_when_the_minute_partition_is_not_exactly_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = _parquet(tmp_path / "bars.parquet", [("2019-03-12T10:00:00Z", 4)])
    two = [
        _record(AccessClass.RESEARCH_HISTORY, "2023-12-29T22:00:00Z"),
        _record(AccessClass.RESEARCH_HISTORY, "2022-12-30T22:00:00Z"),
    ]
    for records in (two, [_record(AccessClass.RESEARCH_HISTORY, "2023-12-29T22:00:00Z", "EURJPY")]):
        made = _install(monkeypatch, records=records, file=file, sha256=_mt5_sha())
        with pytest.raises(st.ScanRefused, match="1 分足の partition"):
            st.snapshot_bar_reader(tmp_path / "snapshots", REPO)("USDJPY")
        assert made[0].files == []
