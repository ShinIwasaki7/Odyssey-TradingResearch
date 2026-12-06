"""移す道具の振り分け（D37 §6.3、仮置き 32）。名前・場所・版の manifest だけで決まること。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.cloud.migration.classify import (
    RESEARCH,
    SEALED,
    ClassifyError,
    Route,
    Skip,
    classify,
    swap_table_reader,
)

SNAP = "c" * 64
SWAP = "d" * 64


def _never(_version: str) -> bool:
    raise AssertionError("スワップの表でないものに manifest を読みに行った")


def _routes(name: str, *, swap_ok: bool = False) -> tuple[Route, ...]:
    result = classify(name, swap_table=lambda _v: swap_ok)
    assert not isinstance(result, Skip)
    return result


@pytest.mark.parametrize(
    "name",
    [
        f"data/snapshots/{SNAP}/manifest.json",
        f"data/snapshots/{SNAP}/integrity_report.json",
        f"data/snapshots/{SNAP}/integrity_report_provisional.json",
        f"data/snapshots/{SNAP}/access_log.jsonl",
    ],
)
def test_snapshot_meta_goes_to_research_and_sealed_copy(name: str) -> None:
    assert _routes(name) == (
        Route(RESEARCH, name, "snapshot-meta"),
        Route(SEALED, "sealed/" + name, "snapshot-meta"),
    )


def test_snapshot_research_partition_goes_to_research() -> None:
    name = f"data/snapshots/{SNAP}/XXXYYY_15m@v1_bid/RESEARCH_HISTORY/bars.parquet"
    assert _routes(name) == (Route(RESEARCH, name, "snapshot-research"),)


@pytest.mark.parametrize(
    "name",
    [
        f"data/snapshots/{SNAP}/XXXYYY_1h_bid/LEGACY_HOLDOUT/bars.parquet",
        f"data/snapshots/{SNAP}/XXXYYY_1h_bid/QUARANTINED_UNASSIGNED/bars.parquet",
        f"data/snapshots/{SNAP}/XXXYYY_1h_bid/HOLDOUT_SINCE_2024/bars.parquet",
        f"data/snapshots/{SNAP}/XXXYYY_15m@v1_bid/FORWARD_HOLDOUT/20261101T2200Z/bars.parquet",
        f"data/snapshots/{SNAP}/XXXYYY_1h_bid/UNKNOWN_CLASS/bars.parquet",
        f"data/snapshots/{SNAP}/XXXYYY_1h_bid/research_history/bars.parquet",
        f"data/snapshots/{SNAP}/XXXYYY_1h_bid/RESEARCH_HISTORY",
        f"data/snapshots/{SNAP}/other_file.json",
        f"data/snapshots/{SNAP}/.hidden/RESEARCH_HISTORY/bars.parquet",
        f"data/snapshots/_pending/{SNAP}/XXXYYY_1h_bid/RESEARCH_HISTORY/bars.parquet",
        "data/snapshots/not-an-id/XXXYYY_1h_bid/RESEARCH_HISTORY/bars.parquet",
        "data/snapshots/README",
    ],
)
def test_other_snapshot_names_go_to_sealed(name: str) -> None:
    assert _routes(name) == (Route(SEALED, "sealed/" + name, "default-sealed"),)


def test_swap_version_goes_whole_by_the_version_judgement() -> None:
    for file in ("manifest.json", "check_report.json", "check_report.html", "table.csv"):
        name = f"data/swap_tables/{SWAP}/{file}"
        assert _routes(name, swap_ok=True) == (Route(RESEARCH, name, "swap-research"),)
        assert _routes(name, swap_ok=False) == (Route(SEALED, "sealed/" + name, "default-sealed"),)


@pytest.mark.parametrize(
    "name",
    [
        f"data/swap_tables/{SWAP}/sealed/XXXYYY/HOLDOUT_SINCE_2024/20240101.csv",
        f"data/swap_tables/{SWAP}/sub/table.csv",
        "data/swap_tables/not-an-id/table.csv",
        "data/swap_tables/README",
    ],
)
def test_other_swap_names_go_to_sealed_without_reading_manifest(name: str) -> None:
    assert classify(name, swap_table=_never) == (Route(SEALED, "sealed/" + name, "default-sealed"),)


@pytest.mark.parametrize(
    "name",
    [
        "data/raw/oanda_mt5/2026-10-16/XXXYYY/XXXYYY_2017-01_m1.csv.gz",
        "data/raw/oanda_mt5/2026-10-16/XXXYYY/XXXYYY_2023-12_m1.csv.gz",
        "data/raw/oanda_mt5/2026-10-16/manifest.json",
    ],
)
def test_research_mt5_fetch_goes_to_research(name: str) -> None:
    assert classify(name, swap_table=_never) == (Route(RESEARCH, name, "raw-mt5-research"),)


@pytest.mark.parametrize(
    "name",
    [
        # 2024 年以降の名前の月・名前の通貨とディレクトリが違う・形が違う・ほかの取得の日
        "data/raw/oanda_mt5/2026-10-16/XXXYYY/XXXYYY_2024-01_m1.csv.gz",
        "data/raw/oanda_mt5/2026-10-16/XXXYYY/ZZZWWW_2019-01_m1.csv.gz",
        "data/raw/oanda_mt5/2026-10-16/XXXYYY/XXXYYY_2019-13_m1.csv.gz",
        "data/raw/oanda_mt5/2026-10-16/XXXYYY/XXXYYY_2019-01_m1.csv",
        "data/raw/oanda_mt5/2026-10-16/fetch_log.jsonl",
        "data/raw/oanda_mt5/2026-11-30/XXXYYY/XXXYYY_2019-01_m1.csv.gz",
        "data/raw/oanda_mt5_sealed/2026-11-10/XXXYYY/XXXYYY_2024-01_m1.csv.gz",
        # 旧データの CSV（名前の年にかかわらず。2024 年以降を含みうる。人間の決定）
        "data/raw/oanda/XXXYYY/ticks_XXXYYY-oj5k_2019-03.csv",
        "data/raw/histdata/XXXYYY/DAT_ASCII_XXXYYY_M1_2018.csv",
        "data/raw/market/XXXYYY_15m_merged.csv",
        "data/raw/market/refill/abc/refill_manifest.json",
        "data/raw/something_new/file.bin",
        "data/swap_discrepancy/inputs/bis/abc/manifest.json",
        "data/unknown.bin",
    ],
)
def test_everything_else_under_data_goes_to_sealed(name: str) -> None:
    assert classify(name, swap_table=_never) == (Route(SEALED, "sealed/" + name, "default-sealed"),)


def test_runs_go_to_research_and_runner_state_is_skipped() -> None:
    for name in (
        "runs/run-1/manifest.json",
        "runs/experiments/exp/v1/launch.json",
        "runs/reproductions/exp/v1/report.json",
    ):
        assert classify(name, swap_table=_never) == (Route(RESEARCH, name, "runs"),)
    skipped = classify("runs/runner/state/global.json", swap_table=_never)
    assert isinstance(skipped, Skip)
    assert skipped.rule == "runner-state"


@pytest.mark.parametrize(
    "name",
    ["", "/data/x", "data/../x", "data//x", "./data/x", "src/x.py", "data", "runs", "README.md"],
)
def test_names_outside_data_and_runs_are_refused(name: str) -> None:
    with pytest.raises(ClassifyError):
        classify(name, swap_table=_never)


def _write_manifest(root: Path, payload: object) -> None:
    path = root / "data" / "swap_tables" / SWAP / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


_NOT_INGESTED = {"status": "NOT_INGESTED"}


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {
                "table": {"file": "table.csv", "last_date": "2023-12-31"},
                "sealed_part": _NOT_INGESTED,
            },
            True,
        ),
        (
            {
                "table": {"file": "table.csv", "last_date": "2019-06-30"},
                "sealed_part": _NOT_INGESTED,
            },
            True,
        ),
        (
            {
                "table": {"file": "table.csv", "last_date": "2023-12-31"},
                "sealed_part": {"status": "INGESTED"},
            },
            False,
        ),
        ({"table": {"file": "table.csv", "last_date": "2023-12-31"}}, False),
        (
            {
                "table": {"file": "table.csv", "last_date": "2024-01-01"},
                "sealed_part": _NOT_INGESTED,
            },
            False,
        ),
        (
            {
                "table": {"file": "other.csv", "last_date": "2023-12-31"},
                "sealed_part": _NOT_INGESTED,
            },
            False,
        ),
        ({"table": {"file": "table.csv"}, "sealed_part": _NOT_INGESTED}, False),
        (
            {
                "table": {"file": "table.csv", "last_date": "not a date"},
                "sealed_part": _NOT_INGESTED,
            },
            False,
        ),
        ({"table": "x", "sealed_part": _NOT_INGESTED}, False),
        (["not", "a", "dict"], False),
    ],
)
def test_swap_table_reader_uses_manifest_dates_and_status(
    tmp_path: Path, payload: object, expected: bool
) -> None:
    _write_manifest(tmp_path, payload)
    assert swap_table_reader(tmp_path)(SWAP) is expected


def test_swap_version_with_sealed_directory_is_not_research(tmp_path: Path) -> None:
    _write_manifest(
        tmp_path,
        {"table": {"file": "table.csv", "last_date": "2023-12-31"}, "sealed_part": _NOT_INGESTED},
    )
    assert swap_table_reader(tmp_path)(SWAP) is True
    (tmp_path / "data" / "swap_tables" / SWAP / "sealed").mkdir()
    assert swap_table_reader(tmp_path)(SWAP) is False


def test_swap_table_reader_without_manifest_is_false(tmp_path: Path) -> None:
    assert swap_table_reader(tmp_path)(SWAP) is False
    broken = tmp_path / "data" / "swap_tables" / SWAP / "manifest.json"
    broken.parent.mkdir(parents=True)
    broken.write_text("{not json", encoding="utf-8")
    assert swap_table_reader(tmp_path)(SWAP) is False
