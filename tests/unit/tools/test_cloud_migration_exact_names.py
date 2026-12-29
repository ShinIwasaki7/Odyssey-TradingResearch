"""写す道具は、指定した名前が手元の実際の名前と一字ずつ同じときだけ進む（D37 §6.5.1 の「名前」）。

大文字小文字を区別するファイルシステム（CI）では、綴りの違う名前は「手元に無い」で止まる。区別しない
ファイルシステムでの確かめは、名前があると答える偽物を差し込んで、どちらの上でも同じように試す。
人工のファイルだけを使い、AWS を呼ばない。
"""

from __future__ import annotations

import io
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.fixtures.cloud_migration import (
    SNAPSHOT_ID,
    SWAP_ID,
    FakeS3,
    artificial_tree,
    write_file,
    write_final_execution,
)
from tests.fixtures.spread_table import write_spread_successor, write_spread_version
from tools.cloud.migration import classify as classify_module
from tools.cloud.migration.classify import (
    ClassifyError,
    RouteFacts,
    classify,
    local_facts,
    require_exact_name,
)
from tools.cloud.migration.inventory import (
    Inventory,
    InventoryError,
    build_inventory,
    check_local,
    load_inventory,
    save_inventory,
)
from tools.cloud.migration.store import MigrationStore
from tools.cloud.migration.transfer import upload, verify

NOW = datetime(2026, 12, 29, tzinfo=UTC)
FINAL = "ab" * 32


@pytest.fixture
def root(tmp_path: Path) -> Path:
    made = tmp_path / "main"
    artificial_tree(made)
    tables = made / "data" / "spread_tables"
    write_spread_successor(tables, write_spread_version(tables))
    write_file(made, f"runs/{FINAL}/manifest.json", b"{}")
    write_final_execution(made, permit_ids={"standard": FINAL})
    return made


@pytest.fixture(params=["real", "insensitive"])
def filesystem(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """`insensitive`: 大文字小文字だけが違う名前も「ある」と答えるファイルシステムを真似る。"""
    if request.param == "insensitive":
        monkeypatch.setattr(classify_module, "_present", lambda _path: True)
    return str(request.param)


def _build(root: Path, *sources: str) -> Inventory:
    return build_inventory(root, sources, tracked=frozenset(), facts=local_facts(root), now=NOW)


def _table_names(root: Path) -> list[str]:
    return sorted(item.name for item in (root / "data" / "spread_tables").iterdir())


def _respelled(root: Path) -> list[str]:
    tables = [f"data/spread_tables/{name.upper()}" for name in _table_names(root)]
    return [
        "data/SPREAD_TABLES",
        *(f"data/Spread_Tables/{name}" for name in _table_names(root)),
        *(name for name in tables if name != name.lower()),
        f"runs/{FINAL.upper()}",
        "runs/Runner",
        "runs/Experiments",
        "runs/experiments/exp-x/v1/Final",
        f"data/Snapshots/{SNAPSHOT_ID}",
        f"data/swap_tables/{SWAP_ID.upper()}",
    ]


def test_a_name_spelled_differently_stops_the_plan(root: Path, filesystem: str) -> None:
    for source in _respelled(root):
        with pytest.raises(InventoryError) as caught:
            _build(root, source)
        if filesystem == "insensitive":
            assert "実際の名前" in str(caught.value), source


def test_the_right_names_still_work(root: Path) -> None:
    sources = [f"data/snapshots/{SNAPSHOT_ID}", f"data/swap_tables/{SWAP_ID}", "runs", "data/raw"]
    inventory = _build(root, *sources)
    assert {entry.path.split("/")[0] for entry in inventory.entries} == {"data", "runs"}
    assert not any(FINAL in entry.path for entry in inventory.entries)
    check_local(inventory, root)
    for name in [*sources, "data/raw/oldcsv/XXXYYY/old_2019.csv", "./runs", "runs/"]:
        assert _build(root, name).entries


def test_a_missing_name_keeps_its_own_message(root: Path) -> None:
    with pytest.raises(InventoryError, match="手元に無い"):
        _build(root, "data/absent")
    require_exact_name(root, "data/absent/file")


def _edited(root: Path, tmp_path: Path) -> Path:
    """手で直されて、実際と違う綴りの名前を持つ一覧（人工）。"""
    inventory = _build(root, "data/raw/oldcsv")
    (entry,) = inventory.entries
    other = entry.path.replace("oldcsv", "OldCsv")
    path = tmp_path / "edited.json"
    save_inventory(
        replace(inventory, entries=(replace(entry, path=other, key=f"sealed/{other}"),)), path
    )
    return path


def test_an_edited_inventory_stops_before_the_store_is_called(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _edited(root, tmp_path)
    monkeypatch.setattr(classify_module, "_present", lambda _path: True)
    facts = local_facts(root)
    inventory = load_inventory(path, facts=facts)
    s3 = FakeS3()
    store = MigrationStore(bucket=s3.bucket, client=s3)
    with pytest.raises(InventoryError, match="実際の名前"):
        check_local(inventory, root)
    with pytest.raises(InventoryError, match="実際の名前"):
        upload(inventory, root, store, facts=facts, out=io.StringIO())
    with pytest.raises(InventoryError, match="実際の名前"):
        verify(inventory, root, store, out=io.StringIO())
    assert s3.calls == [] and s3.objects == {}


def test_a_name_that_changed_during_the_upload_is_not_put(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """置き場を呼ぶ前の確かめの後に綴りが変わっても、上げる直前の確かめで止まる。"""
    inventory = _build(root, "data/raw/oldcsv")
    s3 = FakeS3()
    store = MigrationStore(bucket=s3.bucket, client=s3)
    listed = s3.list_objects_v2

    def renamed(**kwargs: str) -> dict[str, object]:
        folder = root / "data" / "raw" / "oldcsv"
        if folder.exists():
            folder.rename(folder.with_name("moving"))
            folder.with_name("moving").rename(folder.with_name("OLDCSV"))
        return listed(**kwargs)

    monkeypatch.setattr(s3, "list_objects_v2", renamed)
    monkeypatch.setattr(classify_module, "_present", lambda _path: True)
    with pytest.raises(InventoryError, match="実際の名前"):
        upload(inventory, root, store, facts=local_facts(root), out=io.StringIO())
    assert not any(key.startswith("sealed/") for key in s3.objects)


@pytest.mark.parametrize("name", ["Spread_Tables", "SPREAD_TABLES", "spread_tableS"])
def test_the_routing_rule_refuses_other_spellings_of_the_spread_tables(name: str) -> None:
    """指定の確かめとは別に、分ける規則も、綴りだけが違う幅の表の置き場を扱わない。"""
    facts = RouteFacts(
        swap_table=lambda _v: True, final_run=lambda _r: False, spread_table=lambda _v: None
    )
    for rest in ("table.csv", f"{'a' * 64}/table.csv"):
        with pytest.raises(ClassifyError):
            classify(f"data/{name}/{rest}", facts=facts)


def test_a_folder_really_spelled_differently_stops_the_whole_plan(tmp_path: Path) -> None:
    write_file(tmp_path, "data/Spread_Tables/x/table.csv", json.dumps("artificial").encode())
    with pytest.raises(InventoryError):
        _build(tmp_path, "data")
