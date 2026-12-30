"""作業用の写しのテスト（D37 §5.3.1・§5.3.4、仮置き 43・53、§10 の 2「研究の画面の作業用の写しが
ETag の変わった物だけ取ってくること」）。AWS を呼ばない。中身は人工の文字列だけ。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.fixtures.research_store import MemoryS3, memory_store
from tools.ops.research_runner.store import LocalStore, StoreUnavailable, VersionDir
from tools.ops.research_runner.workcopy import (
    WORKCOPY_MANIFEST,
    BindingConflict,
    binding_tree,
    fetch_version_dir,
    fetched_at,
    is_binding_record,
    local_binding_keys,
    mirror_bindings,
    sync_tree,
)

V1 = "runs/experiments/e/v1"
V2 = "runs/experiments/e/v2"


def _clock(hour: int) -> datetime:
    return datetime(2026, 12, 6, hour, 0, 0, tzinfo=UTC)


def _gets(client: MemoryS3) -> int:
    return sum(1 for name, _ in client.calls if name == "get_object")


def _seeded() -> MemoryS3:
    client = MemoryS3(page_size=2)
    store = memory_store(client)
    store.write(f"{V1}/launch.json", b"{}")
    store.write(f"{V1}/report.md", b"report")
    store.write(f"{V1}/console.log", b"never copied")
    store.write(f"{V2}/launch.json", b"{}")
    return client


def test_sync_fetches_only_objects_whose_etag_changed(tmp_path: Path) -> None:
    client = _seeded()
    store = memory_store(client)
    dest = tmp_path / "copy"
    first = sync_tree(store, "runs/experiments", dest, now=lambda: _clock(1))
    assert (first.fetched, first.removed) == (3, 0)
    assert (dest / V1 / "report.md").read_bytes() == b"report"
    assert not (dest / V1 / "console.log").exists()
    assert fetched_at(dest) == "2026-12-06T01:00:00Z"
    gets = _gets(client)
    second = sync_tree(store, "runs/experiments", dest, now=lambda: _clock(2))
    assert (second.fetched, second.unchanged) == (0, 3)
    assert _gets(client) == gets
    store.write(f"{V1}/report.md", b"report 2")
    store.delete(f"{V2}/launch.json")
    third = sync_tree(store, "runs/experiments", dest, now=lambda: _clock(3))
    assert (third.fetched, third.removed) == (1, 1)
    assert _gets(client) == gets + 1
    assert (dest / V1 / "report.md").read_bytes() == b"report 2"
    assert not (dest / V2 / "launch.json").exists()


def test_syncing_one_version_does_not_remove_the_others(tmp_path: Path) -> None:
    """同じ写しのルートディレクトリに、版のディレクトリ 1 つ（評価のコマンドに渡す分）と全体（研究の
    画面の分）を交互に写しても、互いの物を消さず、取り直しもしない。"""
    client = _seeded()
    store = memory_store(client)
    dest = tmp_path / "copy"
    sync_tree(store, "runs/experiments", dest)
    gets = _gets(client)
    sync_tree(store, V1, dest)
    assert (dest / V2 / "launch.json").is_file()
    sync_tree(store, "runs/experiments", dest)
    assert _gets(client) == gets
    manifest = json.loads((dest / WORKCOPY_MANIFEST).read_text(encoding="utf-8"))
    assert sorted(manifest["objects"]) == [
        f"{V1}/launch.json",
        f"{V1}/report.md",
        f"{V2}/launch.json",
    ]


def test_an_unreachable_store_leaves_the_last_copy(tmp_path: Path) -> None:
    client = _seeded()
    store = memory_store(client)
    dest = tmp_path / "copy"
    sync_tree(store, "runs/experiments", dest, now=lambda: _clock(1))
    store.write(f"{V1}/report.md", b"report 2")
    client.fail("get_object")
    with pytest.raises(StoreUnavailable):
        sync_tree(store, "runs/experiments", dest, now=lambda: _clock(2))
    assert (dest / V1 / "report.md").read_bytes() == b"report"
    assert fetched_at(dest) == "2026-12-06T01:00:00Z"
    client.fail("list_objects_v2")
    with pytest.raises(StoreUnavailable):
        sync_tree(store, "runs/experiments", dest, now=lambda: _clock(3))
    assert fetched_at(dest) == "2026-12-06T01:00:00Z"


def test_sync_does_not_touch_files_it_did_not_place(tmp_path: Path) -> None:
    client = _seeded()
    dest = tmp_path / "copy"
    (dest / V2).mkdir(parents=True)
    (dest / V2 / "mine.txt").write_text("kept", encoding="utf-8")
    sync_tree(memory_store(client), "runs/experiments", dest)
    assert (dest / V2 / "mine.txt").read_text(encoding="utf-8") == "kept"


def test_fetching_a_version_dir_returns_the_baseline(tmp_path: Path) -> None:
    client = _seeded()
    source = VersionDir(memory_store(client), V1)
    baseline = fetch_version_dir(source, tmp_path / "w")
    assert sorted(baseline.objects) == ["launch.json", "report.md"]
    assert baseline.sha256("report.md") is not None
    assert not (tmp_path / "w" / "console.log").exists()
    with pytest.raises(ValueError, match="空でない"):
        fetch_version_dir(source, tmp_path / "w")


def test_an_object_gone_between_listing_and_reading_stops_the_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一覧にあった物が読む前に消えたら、記録から落とさずに取ってくるのをやめる（落とすと、反映の
    前の検査で消えたことを見つけられない。Codex の取り込み後 4 巡目の指摘）。"""
    client = _seeded()
    source = VersionDir(memory_store(client), V1)
    original = client.get_object

    def get_object(**kwargs: object) -> object:
        if str(kwargs["Key"]).endswith("report.md"):
            client.objects.pop(str(kwargs["Key"]), None)  # ほかの書き手が消した
        return original(**kwargs)

    monkeypatch.setattr(client, "get_object", get_object)
    with pytest.raises(StoreUnavailable, match="一覧の後に消えた"):
        fetch_version_dir(source, tmp_path / "w")
    assert not (tmp_path / "w").exists()


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("runs/experiments/e/v1/search/ledger_execution.json", True),
        ("runs/experiments/e/v12/search.3/ledger_execution.json", True),
        ("runs/experiments/e/v0/search/ledger_execution.json", False),
        ("runs/experiments/e/v1/search.0/ledger_execution.json", False),
        ("runs/experiments/e/v1/search/units/ledger_execution.json", False),
        ("runs/experiments/e/v1/ledger_execution.json", False),
    ],
)
def test_binding_record_names(key: str, expected: bool) -> None:
    assert is_binding_record(key) is expected


def _local_binding(
    root: Path, version: str, generation: str = "search", data: bytes = b"b"
) -> None:
    path = root / version / generation / "ledger_execution.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_without_a_research_store_the_ledger_check_reads_the_repository(tmp_path: Path) -> None:
    local = LocalStore(tmp_path / "repo")
    assert binding_tree(local, None, tmp_path / "cache", tmp_path / "tree") == tmp_path / "repo"
    assert not (tmp_path / "tree").exists()


def test_the_binding_tree_merges_both_stores_and_local_versions_win(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _local_binding(repo, "runs/experiments/mac/v1", "search.1", b"mac current")
    (repo / "runs/experiments/mac/v1/search.1/units.parquet").write_bytes(b"not copied")
    client = MemoryS3()
    remote = memory_store(client)
    remote.write("runs/experiments/aws/v1/search/ledger_execution.json", b"aws")
    remote.write("runs/experiments/aws/v1/search/units.parquet", b"not copied")
    # Mac のカードの写しが退避の前の古い世代のまま S3 に残っている。
    remote.write("runs/experiments/mac/v1/search/ledger_execution.json", b"mac stale")
    tree = binding_tree(LocalStore(repo), remote, tmp_path / "cache", tmp_path / "tree")
    found = {
        path.relative_to(tree).as_posix(): path.read_bytes()
        for path in tree.rglob("*")
        if path.is_file()
    }
    assert found == {
        "runs/experiments/aws/v1/search/ledger_execution.json": b"aws",
        "runs/experiments/mac/v1/search.1/ledger_execution.json": b"mac current",
    }


def test_local_binding_keys_do_not_walk_the_search_records(tmp_path: Path) -> None:
    _local_binding(tmp_path, V1)
    _local_binding(tmp_path, V1, "search.2")
    (tmp_path / V1 / "search" / "units").mkdir()
    (tmp_path / V1 / "search" / "units" / "ledger_execution.json").write_bytes(b"x")
    assert local_binding_keys(LocalStore(tmp_path)) == (
        f"{V1}/search.2/ledger_execution.json",
        f"{V1}/search/ledger_execution.json",
    )


def test_mirroring_mac_bindings_to_the_research_store(tmp_path: Path) -> None:
    """Mac のカードの束縛の記録の写しを S3 に置き続ける（仮置き 43）。"""
    repo = tmp_path / "repo"
    local = LocalStore(repo)
    client = MemoryS3()
    remote = memory_store(client)
    manifest = tmp_path / "state" / "cloud" / "mirrored_bindings.json"
    _local_binding(repo, V1, data=b"one")
    _local_binding(repo, V2, data=b"two")
    assert mirror_bindings(local, remote, manifest) == (2, 0)
    assert remote.read(f"{V1}/search/ledger_execution.json") == b"one"
    puts = sum(1 for name, _ in client.calls if name == "put_object")
    assert mirror_bindings(local, remote, manifest) == (0, 0)
    assert sum(1 for name, _ in client.calls if name == "put_object") == puts
    # 実行し直しの退避で search/ が search.1/ へ移った: 古い名前の写しを消し、新しい名前で置く。
    (repo / V1 / "search").rename(repo / V1 / "search.1")
    assert mirror_bindings(local, remote, manifest) == (1, 1)
    assert remote.read(f"{V1}/search/ledger_execution.json") is None
    assert remote.read(f"{V1}/search.1/ledger_execution.json") == b"one"
    # 版のディレクトリごと手元から無くなった（移すツールで S3 に移した後など）: S3 の物は消さない。
    import shutil

    shutil.rmtree(repo / V2)
    assert mirror_bindings(local, remote, manifest) == (0, 0)
    assert remote.read(f"{V2}/search/ledger_execution.json") == b"two"
    # 自分が写していない物（AWS のカードの束縛の記録）には触れない。
    remote.write("runs/experiments/aws/v1/search/ledger_execution.json", b"aws")
    mirror_bindings(local, remote, manifest)
    assert remote.read("runs/experiments/aws/v1/search/ledger_execution.json") == b"aws"


# --- 人間の決定 2026-12-07（D37 §5.3.6 の B と 8） --------------------------------------------


def _puts(client: MemoryS3) -> int:
    return sum(1 for name, _ in client.calls if name == "put_object")


@pytest.mark.parametrize("sha256_tag", [True, False], ids=["tagged", "untagged"])
def test_mirroring_does_not_overwrite_a_binding_record_it_did_not_copy(
    tmp_path: Path, sha256_tag: bool
) -> None:
    """B: S3 に自分が写していない（記録に無い）別の中身の物があれば、何も書かずに止める。"""
    repo = tmp_path / "repo"
    _local_binding(repo, V1, data=b"local")
    _local_binding(repo, V2, data=b"two")
    client = MemoryS3()
    key = f"{V1}/search/ledger_execution.json"
    if sha256_tag:
        memory_store(client).write(key, b"moved by the migration tool")
    else:
        client.objects[key] = (b"moved by the migration tool", {})
    manifest = tmp_path / "state" / "cloud" / "mirrored_bindings.json"
    with pytest.raises(BindingConflict) as caught:
        mirror_bindings(LocalStore(repo), memory_store(client), manifest)
    assert caught.value.keys == (key,)
    assert client.objects[key][0] == b"moved by the migration tool"
    assert memory_store(client).read(f"{V2}/search/ledger_execution.json") is None
    assert not manifest.exists()


def test_mirroring_adopts_an_identical_binding_record_without_writing(tmp_path: Path) -> None:
    """B: 記録が失われても、S3 の物が同じ中身なら止めずに書かず、自分の写しとして記録する。"""
    repo = tmp_path / "repo"
    _local_binding(repo, V1, data=b"same")
    client = MemoryS3()
    client.objects[f"{V1}/search/ledger_execution.json"] = (b"same", {})
    manifest = tmp_path / "state" / "cloud" / "mirrored_bindings.json"
    assert mirror_bindings(LocalStore(repo), memory_store(client), manifest) == (0, 0)
    assert _puts(client) == 0
    assert set(json.loads(manifest.read_text(encoding="utf-8"))) == {
        f"{V1}/search/ledger_execution.json"
    }
    # 以後は自分の写し: 手元が変われば書く。
    _local_binding(repo, V1, data=b"changed")
    assert mirror_bindings(LocalStore(repo), memory_store(client), manifest) == (1, 0)


def test_the_binding_tree_stops_when_the_same_record_differs(tmp_path: Path) -> None:
    """8: 手元に版がある版で、同じ名前の物の中身が手元と S3 で違えば、木を作らずに止める。"""
    repo = tmp_path / "repo"
    _local_binding(repo, V1, data=b"local")
    remote = memory_store(MemoryS3())
    remote.write(f"{V1}/search/ledger_execution.json", b"remote")
    remote.write("runs/experiments/aws/v1/search/ledger_execution.json", b"aws")
    tree = tmp_path / "tree"
    with pytest.raises(BindingConflict) as caught:
        binding_tree(LocalStore(repo), remote, tmp_path / "cache", tree)
    assert caught.value.keys == (f"{V1}/search/ledger_execution.json",)
    assert not tree.exists()


def test_the_binding_tree_does_not_stop_on_identical_or_one_sided_records(tmp_path: Path) -> None:
    """8: 中身が同じなら止めない。片方にしか無い物・版はいまのまま（手元の版は手元の分だけ）。"""
    repo = tmp_path / "repo"
    _local_binding(repo, V1, data=b"same")
    _local_binding(repo, V1, "search.1", data=b"older")
    remote = memory_store(MemoryS3())
    remote.write(f"{V1}/search/ledger_execution.json", b"same")
    remote.write(f"{V1}/search.2/ledger_execution.json", b"only on s3")
    remote.write("runs/experiments/aws/v1/search/ledger_execution.json", b"aws")
    tree = binding_tree(LocalStore(repo), remote, tmp_path / "cache", tmp_path / "tree")
    found = {
        path.relative_to(tree).as_posix(): path.read_bytes()
        for path in tree.rglob("*")
        if path.is_file()
    }
    assert found == {
        f"{V1}/search/ledger_execution.json": b"same",
        f"{V1}/search.1/ledger_execution.json": b"older",
        "runs/experiments/aws/v1/search/ledger_execution.json": b"aws",
    }
