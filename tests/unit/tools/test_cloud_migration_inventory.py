"""移すものの一覧（D37 §6.2 の手順 2・§6.4）。人工のファイルだけで試す。手元を消さないこと。"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.fixtures.cloud_migration import (
    SEALED_SWAP_ID,
    SNAPSHOT_ID,
    SWAP_ID,
    artificial_tree,
    write_file,
    write_final_execution,
)
from tools.cloud.migration.classify import FINAL_RUN_RULE, RESEARCH, SEALED, local_facts
from tools.cloud.migration.inventory import (
    Entry,
    Inventory,
    InventoryError,
    RouteMismatch,
    build_inventory,
    check_local,
    check_routes,
    group_of,
    load_inventory,
    marker_rank,
    save_inventory,
)

NOW = datetime(2026, 12, 6, 1, 2, 3, tzinfo=UTC)


def _build(root: Path, sources: list[str], tracked: frozenset[str] = frozenset()) -> Inventory:
    return build_inventory(root, sources, tracked=tracked, facts=local_facts(root), now=NOW)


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
    twice = _build(tmp_path, ["runs", "runs/run-1/", "./runs/run-1"])
    assert [entry.key for entry in once.entries] == [entry.key for entry in twice.entries]


def test_save_and_load_round_trip_and_no_overwrite(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    artificial_tree(root)
    inventory = _build(root, ["data", "runs"])
    out = tmp_path / "out" / "inventory.json"
    save_inventory(inventory, out)
    assert load_inventory(out, facts=local_facts(root)) == inventory
    assert load_inventory(out, facts=None) == inventory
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
            load_inventory(path, facts=None)
    with pytest.raises(InventoryError):
        load_inventory(tmp_path / "absent.json", facts=None)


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
    # 上の段から指定しても、リンクを含むまとまりは一覧を作らずに止める（D37 §6.4 の 7・B）
    with pytest.raises(InventoryError, match="移さない物"):
        _build(tmp_path, ["data/snapshots"])
    # まとまりの外でも、祖先のリンクの下は指定できない
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    write_file(outside, "XXXYYY/old_2024.csv", b"outside")
    (tmp_path / "data" / "raw" / "linked").symlink_to(outside, target_is_directory=True)
    with pytest.raises(InventoryError, match="シンボリックリンク"):
        _build(tmp_path, ["data/raw/linked/XXXYYY"])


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


# --- まとまりは丸ごと（D37 §6.4 の 7・B） ---


@pytest.mark.parametrize(
    "source",
    [
        "runs/run-1/eval",
        "runs/run-1/manifest.json",
        f"data/snapshots/{SNAPSHOT_ID}/XXXYYY_1h_bid",
        f"data/swap_tables/{SWAP_ID}/table.csv",
    ],
)
def test_part_of_a_group_is_refused_at_plan(tmp_path: Path, source: str) -> None:
    artificial_tree(tmp_path)
    with pytest.raises(InventoryError, match="まとまりの一部"):
        _build(tmp_path, [source])


def test_group_with_a_symlink_or_special_file_is_refused_at_plan(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    write_file(outside, "x.bin", b"outside")
    (tmp_path / "runs" / "run-1" / "link.bin").symlink_to(outside / "x.bin")
    with pytest.raises(InventoryError, match="移さない物"):
        _build(tmp_path, ["runs"])
    with pytest.raises(InventoryError, match="移さない物"):
        _build(tmp_path, ["runs/run-1"])
    # リンクの無いまとまりと、まとまりの外のリンクは今までどおり
    (tmp_path / "runs" / "run-1" / "link.bin").unlink()
    (tmp_path / "runs" / "experiments").mkdir()
    (tmp_path / "runs" / "experiments" / "link.bin").symlink_to(outside / "x.bin")
    inventory = _build(tmp_path, ["runs"])
    assert "runs/experiments/link.bin" in {item.path for item in inventory.skipped}


def test_pending_snapshots_are_not_groups(tmp_path: Path) -> None:
    pending = f"data/snapshots/_pending/{SNAPSHOT_ID}"
    write_file(tmp_path, f"{pending}/manifest.json", b'{"artificial": "pending"}')
    write_file(tmp_path, f"{pending}/XXXYYY_1h_bid/SEALED/bars.parquet", b"pending-1")
    assert group_of(f"{pending}/manifest.json") is None
    inventory = _build(tmp_path, [pending])
    assert {entry.area for entry in inventory.entries} == {SEALED}


def test_check_local_finds_group_changes_after_plan(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    inventory = _build(tmp_path, ["data", "runs"])
    check_local(inventory, tmp_path)
    added = write_file(tmp_path, "runs/run-1/eval/e-1/late.json", b"late")
    with pytest.raises(InventoryError, match="一覧と違う"):
        check_local(inventory, tmp_path)
    added.unlink()
    (tmp_path / "runs" / "run-1" / "trades.parquet").unlink()
    with pytest.raises(InventoryError, match="一覧と違う"):
        check_local(inventory, tmp_path)
    write_file(tmp_path, "runs/run-1/trades.parquet", b"run-1-trades")
    (tmp_path / "runs" / "run-1" / "link.bin").symlink_to(tmp_path / "runs" / "run-1" / "x")
    with pytest.raises(InventoryError, match="移さない物"):
        check_local(inventory, tmp_path)


# --- 置き先の判定し直し（D37 §6.4 の A） ---


def _tamper(tmp_path: Path, inventory: Inventory, entries: list[dict[str, object]]) -> Path:
    path = tmp_path / "tampered.json"
    path.write_text(json.dumps({**inventory.payload(), "entries": entries}), encoding="utf-8")
    return path


def test_load_with_facts_refuses_routes_that_differ_from_the_rules(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    artificial_tree(root)
    inventory = _build(root, ["data", "runs"])
    entries = inventory.payload()["entries"]
    holdout = f"data/snapshots/{SNAPSHOT_ID}/XXXYYY_1h_bid/LEGACY_HOLDOUT/bars.parquet"
    research = f"data/snapshots/{SNAPSHOT_ID}/XXXYYY_1h_bid/RESEARCH_HISTORY/bars.parquet"
    meta = f"data/snapshots/{SNAPSHOT_ID}/manifest.json"
    cases = {
        # 封印の区分を研究の場所へ書き換えた
        "moved": [
            {**row, "area": RESEARCH, "key": holdout} if row["path"] == holdout else row
            for row in entries
        ],
        # 2 つの置き先の片方を消した
        "dropped": [row for row in entries if row["key"] != f"sealed/{meta}"],
        # 規則の名前を書き換えた
        "renamed": [{**row, "rule": "runs"} if row["path"] == research else row for row in entries],
    }
    for rows in cases.values():
        path = _tamper(tmp_path, inventory, rows)
        load_inventory(path, facts=None)  # 形だけなら通る
        with pytest.raises(RouteMismatch):
            load_inventory(path, facts=local_facts(root))
    # 「移さない」もの（Voyager Research Engine の状態）が行にあっても止める
    extra = Entry(
        path="runs/runner/state/global.json",
        key="runs/runner/state/global.json",
        area=RESEARCH,
        rule="runs",
        size=1,
        sha256="0" * 64,
        keep_on_mac=False,
    )
    check_routes(inventory, local_facts(root))
    with pytest.raises(RouteMismatch):
        check_routes(replace(inventory, entries=(*inventory.entries, extra)), local_facts(root))


def test_load_with_facts_sees_a_swap_version_that_changed_after_plan(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    artificial_tree(root)
    out = tmp_path / "inventory.json"
    save_inventory(_build(root, ["data/swap_tables"]), out)
    load_inventory(out, facts=local_facts(root))
    write_file(
        root,
        f"data/swap_tables/{SWAP_ID}/manifest.json",
        b'{"table": {"file": "table.csv", "last_date": "2023-12-31"},'
        b' "sealed_part": {"status": "INGESTED"}}',
    )
    with pytest.raises(RouteMismatch):
        load_inventory(out, facts=local_facts(root))


# --- 最終検証の計算の詳細（D37 §6.4 の C） ---

FINAL_RUN = "f" * 64
OTHER_RUN = "c" * 64


def _final_tree(root: Path) -> None:
    artificial_tree(root)
    for run in (FINAL_RUN, OTHER_RUN):
        write_file(root, f"runs/{run}/manifest.json", b'{"artificial": "run"}')
        write_file(root, f"runs/{run}/eval/e-1/evaluation.json", b'{"artificial": "eval"}')
    execution = write_final_execution(
        root, permit_ids={"standard": FINAL_RUN}, evaluation_ids={"standard": FINAL_RUN}
    )
    write_file(root, f"{execution.relative_to(root).as_posix()}/report.md", b"artificial report")
    attempt = f"{execution.relative_to(root).as_posix()}/attempts/1/runs/{'9' * 64}"
    write_file(root, f"{attempt}/partial.bin", b"partial")


def test_plan_keeps_final_run_details_on_mac_and_moves_the_records(tmp_path: Path) -> None:
    _final_tree(tmp_path)
    inventory = _build(tmp_path, ["runs"])
    paths = {entry.path for entry in inventory.entries}
    final_skips = {item.path for item in inventory.skipped if item.rule == FINAL_RUN_RULE}
    assert final_skips == {
        f"runs/{FINAL_RUN}/manifest.json",
        f"runs/{FINAL_RUN}/eval/e-1/evaluation.json",
        f"runs/experiments/exp-x/v1/final/1/attempts/1/runs/{'9' * 64}/partial.bin",
    }
    assert not any(FINAL_RUN in path for path in paths)
    assert f"runs/{OTHER_RUN}/manifest.json" in paths
    for record in ("permit.json", "final_evaluation.json", "report.md"):
        assert f"runs/experiments/exp-x/v1/final/1/{record}" in paths
    # 最終検証の run を名指ししても、移さない（まとまりごと残る）
    alone = _build(tmp_path, [f"runs/{FINAL_RUN}"])
    assert alone.entries == ()
    assert len(alone.skipped) == 2


def test_plan_stops_when_final_run_identifiers_cannot_be_read(tmp_path: Path) -> None:
    _final_tree(tmp_path)
    write_file(tmp_path, "runs/experiments/exp-x/v2/final/1/permit.json", b'{"predicted": 1}')
    with pytest.raises(InventoryError, match="最終検証"):
        _build(tmp_path, ["runs"])
    # data/ だけを移すときは run を見分けないので止まらない
    _build(tmp_path, ["data"])


def test_load_with_facts_sees_a_run_that_became_final_after_plan(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _final_tree(root)
    out = tmp_path / "inventory.json"
    save_inventory(_build(root, [f"runs/{OTHER_RUN}"]), out)
    load_inventory(out, facts=local_facts(root))
    write_final_execution(root, execution="2", permit_ids={"standard": OTHER_RUN})
    with pytest.raises(RouteMismatch):
        load_inventory(out, facts=local_facts(root))
