"""移すものの一覧（D37 §6.2 の手順 2）。人工のファイルだけで試す。手元を消さないこと。"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.fixtures.cloud_migration import (
    SEALED_SWAP_ID,
    SNAPSHOT_ID,
    SWAP_ID,
    artificial_tree,
    write_file,
)
from tools.cloud.migration.classify import RESEARCH, SEALED, swap_table_reader
from tools.cloud.migration.inventory import (
    Inventory,
    InventoryError,
    build_inventory,
    group_of,
    load_inventory,
    marker_rank,
    save_inventory,
)

NOW = datetime(2026, 12, 6, 1, 2, 3, tzinfo=UTC)


def _build(root: Path, sources: list[str], tracked: frozenset[str] = frozenset()) -> Inventory:
    return build_inventory(
        root, sources, tracked=tracked, swap_table=swap_table_reader(root), now=NOW
    )


def _snapshot_files(root: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_inventory_routes_sizes_and_digests(tmp_path: Path) -> None:
    files = artificial_tree(tmp_path)
    before = _snapshot_files(tmp_path)
    inventory = _build(tmp_path, ["data", "runs"])
    by_key = {entry.key: entry for entry in inventory.entries}
    for entry in inventory.entries:
        data = files[entry.path]
        assert entry.size == len(data)
        assert entry.sha256 == hashlib.sha256(data).hexdigest()
    snap = f"data/snapshots/{SNAPSHOT_ID}"
    assert by_key[f"{snap}/XXXYYY_1h_bid/RESEARCH_HISTORY/bars.parquet"].area == RESEARCH
    assert by_key[f"sealed/{snap}/XXXYYY_1h_bid/LEGACY_HOLDOUT/bars.parquet"].area == SEALED
    assert by_key[f"sealed/{snap}/manifest.json"].area == SEALED
    assert by_key[f"{snap}/manifest.json"].area == RESEARCH
    assert by_key[f"data/swap_tables/{SWAP_ID}/table.csv"].rule == "swap-research"
    assert by_key[f"data/swap_tables/{SWAP_ID}/manifest.json"].area == RESEARCH
    # 2024 年以降を含む値の版はまるごと sealed/ へ（研究の場所に何も置かない）
    sealed_swap = sorted(key for key in by_key if SEALED_SWAP_ID in key)
    assert len(sealed_swap) == 3
    assert all(key.startswith("sealed/data/swap_tables/") for key in sealed_swap)
    assert "sealed/data/raw/oldcsv/XXXYYY/old_2019.csv" in by_key
    assert [item.path for item in inventory.skipped] == ["runs/runner/state/global.json"]
    assert inventory.stamp == "20261206T010203Z"
    assert inventory.migration_prefix == "migration/20261206T010203Z/"
    # 手元のファイルは 1 つも変わらない・消えない
    assert _snapshot_files(tmp_path) == before


def test_markers_come_last_in_their_group(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    inventory = _build(tmp_path, ["data", "runs"])
    paths = [entry.path for entry in inventory.entries]
    run = [p for p in paths if p.startswith("runs/run-1/")]
    assert run[-1] == "runs/run-1/manifest.json"
    assert run.index("runs/run-1/eval/e-1/evaluation.json") > run.index(
        "runs/run-1/eval/e-1/metrics.json"
    )
    snap = [p for p in paths if p.startswith(f"data/snapshots/{SNAPSHOT_ID}/")]
    assert snap[-2:] == [f"data/snapshots/{SNAPSHOT_ID}/manifest.json"] * 2
    assert group_of("runs/experiments/x/v1/a.json") is None
    assert marker_rank("runs/run-1/manifest.json") == 2
    assert marker_rank("runs/run-1/eval/e/evaluation.json") == 1
    assert marker_rank("runs/run-1/eval/e/sub/evaluation.json") == 0
    assert marker_rank(f"data/swap_tables/{SWAP_ID}/manifest.json") == 2


def test_keep_on_mac_for_tracked_and_research_snapshots(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    tracked = frozenset({"runs/run-1/manifest.json"})
    inventory = _build(tmp_path, ["data", "runs"], tracked)
    keep = {entry.path for entry in inventory.entries if entry.keep_on_mac}
    assert f"data/snapshots/{SNAPSHOT_ID}/XXXYYY_1h_bid/RESEARCH_HISTORY/bars.parquet" in keep
    assert f"data/snapshots/{SNAPSHOT_ID}/manifest.json" in keep
    assert f"data/swap_tables/{SWAP_ID}/table.csv" in keep
    assert "runs/run-1/manifest.json" in keep
    assert f"data/snapshots/{SNAPSHOT_ID}/XXXYYY_1h_bid/LEGACY_HOLDOUT/bars.parquet" not in keep
    assert "data/raw/oldcsv/XXXYYY/old_2019.csv" not in keep
    assert "runs/run-1/trades.parquet" not in keep


def test_symlinks_are_not_followed(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    write_file(outside, "secret.bin", b"outside")
    os.symlink(outside / "secret.bin", tmp_path / "data" / "raw" / "link.bin")
    os.symlink(outside, tmp_path / "data" / "raw" / "linkdir")
    inventory = _build(tmp_path, ["data"])
    assert {item.path for item in inventory.skipped} == {
        "data/raw/link.bin",
        "data/raw/linkdir",
    }
    assert not any("secret" in entry.path for entry in inventory.entries)


@pytest.mark.parametrize("source", ["src", "../x", "/data", "data/absent", "configs"])
def test_sources_must_be_under_data_or_runs_and_exist(tmp_path: Path, source: str) -> None:
    artificial_tree(tmp_path)
    (tmp_path / "src").mkdir()
    with pytest.raises(InventoryError):
        _build(tmp_path, [source])


def test_empty_sources_are_refused(tmp_path: Path) -> None:
    with pytest.raises(InventoryError):
        _build(tmp_path, [])


def test_overlapping_sources_are_listed_once(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    once = _build(tmp_path, ["runs"])
    twice = _build(tmp_path, ["runs", "runs/run-1/", "./runs/run-1/trades.parquet"])
    assert [entry.key for entry in once.entries] == [entry.key for entry in twice.entries]


def test_save_and_load_round_trip_and_no_overwrite(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    artificial_tree(root)
    inventory = _build(root, ["data", "runs"])
    out = tmp_path / "out" / "inventory.json"
    save_inventory(inventory, out)
    assert load_inventory(out) == inventory
    with pytest.raises(InventoryError):
        save_inventory(inventory, out)


def test_load_refuses_broken_or_reordered_inventory(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    artificial_tree(root)
    inventory = _build(root, ["data", "runs"])
    payload = inventory.payload()
    cases = {
        "schema": {**payload, "schema": "other"},
        "order": {**payload, "entries": list(reversed(payload["entries"]))},
        "area": {**payload, "entries": [{**payload["entries"][0], "area": "elsewhere"}]},
        "key": {**payload, "entries": [{**payload["entries"][0], "key": "../x"}]},
        "size": {**payload, "entries": [{**payload["entries"][0], "size": True}]},
        "time": {**payload, "created_at_utc": "yesterday"},
    }
    for name, broken in cases.items():
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(broken), encoding="utf-8")
        with pytest.raises(InventoryError):
            load_inventory(path)
    with pytest.raises(InventoryError):
        load_inventory(tmp_path / "absent.json")


def test_sources_behind_an_ancestor_symlink_are_refused(tmp_path: Path) -> None:
    # Codex 1 巡目: 研究の区分の名前をリンクにして封印のファイルを指しても、研究として扱わない
    artificial_tree(tmp_path)
    series = tmp_path / "data" / "snapshots" / SNAPSHOT_ID / "XXXYYY_1h_bid"
    research = series / "RESEARCH_HISTORY"
    for child in research.iterdir():
        child.unlink()
    research.rmdir()
    research.symlink_to(series / "LEGACY_HOLDOUT", target_is_directory=True)
    name = f"data/snapshots/{SNAPSHOT_ID}/XXXYYY_1h_bid/RESEARCH_HISTORY"
    for source in (name, f"{name}/bars.parquet"):
        with pytest.raises(InventoryError):
            _build(tmp_path, [source])
    # 上の段から指定したときは、リンクをたどらずに「移さない」に出す
    inventory = _build(tmp_path, ["data/snapshots"])
    assert name in {item.path for item in inventory.skipped}
    assert not any(entry.path.startswith(name + "/") for entry in inventory.entries)


def test_unreadable_directory_stops_the_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Codex（main 向けの 1 巡目）: 走査できないディレクトリを黙って飛ばすと、中の評価の物が
    # 一覧から消えたまま完成の印だけが上がる。一覧を作らずに止める
    artificial_tree(tmp_path)
    unreadable = tmp_path / "runs" / "run-1" / "eval"
    real_scandir = os.scandir

    def scandir(path: object) -> object:
        if Path(os.fsdecode(path)) == unreadable:  # type: ignore[arg-type]
            raise PermissionError(13, "Permission denied", os.fspath(unreadable))
        return real_scandir(path)  # type: ignore[call-overload]

    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(InventoryError, match="走査できない"):
        _build(tmp_path, ["runs"])


def test_unreadable_file_stops_the_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artificial_tree(tmp_path)
    import tools.cloud.migration.inventory as inventory_module

    real = inventory_module.file_sha256

    def file_sha256(path: Path) -> tuple[int, str]:
        if path.name == "evaluation.json":
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(inventory_module, "file_sha256", file_sha256)
    with pytest.raises(InventoryError, match="数えられない"):
        _build(tmp_path, ["runs"])
