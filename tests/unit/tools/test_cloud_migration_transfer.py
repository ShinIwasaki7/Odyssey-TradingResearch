"""上げ込み・照合・速さの測り（D37 §6.2）。偽物の S3 と Stubber で試す（AWS を呼ばない）。"""

from __future__ import annotations

import base64
import hashlib
import io
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import botocore.session
import pytest
from botocore.stub import ANY, Stubber

from tests.fixtures.cloud_migration import (
    SNAPSHOT_ID,
    SWAP_ID,
    FakeS3,
    StoredObject,
    artificial_tree,
    client_error,
    write_file,
    write_final_execution,
)
from tools.cloud.migration import store as store_module
from tools.cloud.migration.classify import RouteFacts, local_facts
from tools.cloud.migration.inventory import (
    Inventory,
    InventoryError,
    RouteMismatch,
    build_inventory,
)
from tools.cloud.migration.store import (
    ALLOWED_S3_OPERATIONS,
    SHA256_METADATA,
    LocalChanged,
    MigrationStore,
    StoreError,
)
from tools.cloud.migration.transfer import (
    INVENTORY_NAME,
    list_prefixes,
    save_verify_record,
    speedtest,
    upload,
    verify,
    verify_report,
)

NOW = datetime(2026, 12, 6, 1, 2, 3, tzinfo=UTC)


def _inventory(root: Path) -> Inventory:
    return build_inventory(
        root,
        ["data", "runs"],
        tracked=frozenset(),
        facts=local_facts(root),
        now=NOW,
    )


def _local(root: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.fixture
def small_parts(monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(store_module, "PART_SIZE", 4)
    return 4


def test_upload_puts_every_entry_and_deletes_nothing(tmp_path: Path) -> None:
    files = artificial_tree(tmp_path)
    before = _local(tmp_path)
    inventory = _inventory(tmp_path)
    fake = FakeS3()
    out = io.StringIO()
    result = upload(
        inventory,
        tmp_path,
        MigrationStore(bucket=fake.bucket, client=fake),
        facts=local_facts(tmp_path),
        out=out,
    )
    assert result.complete
    assert result.counts()["uploaded"] == len(inventory.entries)
    for entry in inventory.entries:
        stored = fake.objects[entry.key]
        assert stored.data == files[entry.path]
        assert stored.metadata == {SHA256_METADATA: entry.sha256}
    assert fake.objects[inventory.migration_prefix + INVENTORY_NAME].data == inventory.to_bytes()
    assert set(fake.calls) <= ALLOWED_S3_OPERATIONS
    assert _local(tmp_path) == before
    # 封印の区分は sealed/ の下にだけある
    sealed_part = f"data/snapshots/{SNAPSHOT_ID}/XXXYYY_1h_bid/LEGACY_HOLDOUT/bars.parquet"
    assert "sealed/" + sealed_part in fake.objects
    assert sealed_part not in fake.objects


def test_upload_order_puts_markers_last(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    fake = FakeS3()
    upload(
        inventory,
        tmp_path,
        MigrationStore(bucket=fake.bucket, client=fake),
        facts=local_facts(tmp_path),
        out=io.StringIO(),
    )
    order = list(fake.objects)
    run_keys = [key for key in order if key.startswith("runs/run-1/")]
    assert run_keys[-1] == "runs/run-1/manifest.json"


def test_upload_again_skips_present_objects(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    fake = FakeS3()
    store = MigrationStore(bucket=fake.bucket, client=fake)
    upload(inventory, tmp_path, store, facts=local_facts(tmp_path), out=io.StringIO())
    fake.calls.clear()
    again = upload(inventory, tmp_path, store, facts=local_facts(tmp_path), out=io.StringIO())
    assert again.complete
    assert again.counts()["present"] == len(inventory.entries)
    assert "put_object" not in fake.calls
    assert "create_multipart_upload" not in fake.calls


def test_conflict_is_not_overwritten_and_holds_the_group_marker(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    fake = FakeS3()
    fake.objects["runs/run-1/trades.parquet"] = StoredObject(b"other", {SHA256_METADATA: "0" * 64})
    out = io.StringIO()
    result = upload(
        inventory,
        tmp_path,
        MigrationStore(bucket=fake.bucket, client=fake),
        facts=local_facts(tmp_path),
        out=out,
    )
    assert not result.complete
    assert result.statuses["runs/run-1/trades.parquet"] == "conflict"
    assert result.statuses["runs/run-1/manifest.json"] == "held"
    assert result.statuses["runs/run-1/eval/e-1/evaluation.json"] == "held"
    assert fake.objects["runs/run-1/trades.parquet"].data == b"other"
    assert "runs/run-1/manifest.json" not in fake.objects
    # ほかのまとまりは進む
    assert result.statuses[f"data/snapshots/{SNAPSHOT_ID}/manifest.json"] == "uploaded"


def test_race_on_create_compares_instead_of_overwriting(tmp_path: Path) -> None:
    files = artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    fake = FakeS3()
    same = hashlib.sha256(files["runs/run-1/trades.parquet"]).hexdigest()
    fake.put_race["runs/run-1/trades.parquet"] = StoredObject(
        files["runs/run-1/trades.parquet"], {SHA256_METADATA: same}
    )
    fake.put_race["runs/run-1/eval/e-1/metrics.json"] = StoredObject(b"x", {})
    result = upload(
        inventory,
        tmp_path,
        MigrationStore(bucket=fake.bucket, client=fake),
        facts=local_facts(tmp_path),
        out=io.StringIO(),
    )
    assert result.statuses["runs/run-1/trades.parquet"] == "present"
    assert result.statuses["runs/run-1/eval/e-1/metrics.json"] == "conflict"
    assert result.statuses["runs/run-1/eval/e-1/evaluation.json"] == "held"


def test_changed_local_file_is_not_uploaded(tmp_path: Path, small_parts: int) -> None:
    artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    write_file(tmp_path, "runs/run-1/trades.parquet", b"run-1-TRADES")  # 同じ大きさ・違う中身
    write_file(tmp_path, "runs/run-1/eval/e-1/metrics.json", b"short")  # 大きさが違う
    fake = FakeS3()
    result = upload(
        inventory,
        tmp_path,
        MigrationStore(bucket=fake.bucket, client=fake),
        facts=local_facts(tmp_path),
        out=io.StringIO(),
    )
    assert result.statuses["runs/run-1/trades.parquet"] == "changed"
    assert result.statuses["runs/run-1/eval/e-1/metrics.json"] == "changed"
    assert "runs/run-1/trades.parquet" not in fake.objects
    assert fake.uploads == {}  # 分割の上げ込みは取り消された
    assert "abort_multipart_upload" in fake.calls


def test_multipart_upload_reassembles_bytes(tmp_path: Path, small_parts: int) -> None:
    files = artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    fake = FakeS3()
    lines = io.StringIO()
    result = upload(
        inventory,
        tmp_path,
        MigrationStore(bucket=fake.bucket, client=fake),
        facts=local_facts(tmp_path),
        out=lines,
    )
    assert result.complete
    assert "complete_multipart_upload" in fake.calls
    for entry in inventory.entries:
        assert fake.objects[entry.key].data == files[entry.path]
    assert "部分 1/" in lines.getvalue()


def test_store_error_stops_the_upload(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    fake = FakeS3()
    fake.fail_on["list_objects_v2"] = client_error("SlowDown", 503, "ListObjectsV2")
    with pytest.raises(StoreError):
        upload(
            inventory,
            tmp_path,
            MigrationStore(bucket=fake.bucket, client=fake),
            facts=local_facts(tmp_path),
            out=io.StringIO(),
        )
    assert "put_object" not in fake.calls


def test_existing_different_inventory_record_stops(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    fake = FakeS3()
    fake.objects[inventory.migration_prefix + INVENTORY_NAME] = StoredObject(b"other", {})
    with pytest.raises(StoreError):
        upload(
            inventory,
            tmp_path,
            MigrationStore(bucket=fake.bucket, client=fake),
            facts=local_facts(tmp_path),
            out=io.StringIO(),
        )
    assert "put_object" not in fake.calls


def test_verify_ok_and_deletable_excludes_kept_files(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    fake = FakeS3()
    store = MigrationStore(bucket=fake.bucket, client=fake)
    upload(inventory, tmp_path, store, facts=local_facts(tmp_path), out=io.StringIO())
    fake.calls.clear()
    before = _local(tmp_path)
    result = verify(inventory, tmp_path, store, out=io.StringIO())
    assert result.complete
    assert fake.calls.count("get_object") == len(inventory.entries)
    assert "put_object" not in fake.calls
    assert f"data/snapshots/{SNAPSHOT_ID}/XXXYYY_1h_bid/LEGACY_HOLDOUT/bars.parquet" in (
        result.deletable
    )
    assert "runs/run-1/trades.parquet" in result.deletable
    assert f"data/snapshots/{SNAPSHOT_ID}/manifest.json" not in result.deletable
    assert (
        f"data/snapshots/{SNAPSHOT_ID}/XXXYYY_1h_bid/RESEARCH_HISTORY/bars.parquet"
        not in result.deletable
    )
    assert _local(tmp_path) == before
    report = verify_report(inventory, result, now=NOW)
    assert report["complete"] is True
    assert report["deletable_paths"] == result.deletable


def test_verify_finds_each_kind_of_mismatch(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    fake = FakeS3()
    store = MigrationStore(bucket=fake.bucket, client=fake)
    upload(inventory, tmp_path, store, facts=local_facts(tmp_path), out=io.StringIO())
    keys = [entry.key for entry in inventory.entries]
    missing, size, metadata, content = keys[0], keys[1], keys[2], keys[3]
    del fake.objects[missing]
    fake.objects[size] = StoredObject(fake.objects[size].data + b"!", fake.objects[size].metadata)
    fake.objects[metadata].metadata[SHA256_METADATA] = "f" * 64
    original = fake.objects[content].data
    fake.objects[content].data = bytes([original[0] ^ 1]) + original[1:]
    result = verify(inventory, tmp_path, store, out=io.StringIO())
    assert result.statuses[missing] == "missing"
    assert result.statuses[size] == "size_mismatch"
    assert result.statuses[metadata] == "metadata_mismatch"
    assert result.statuses[content] == "content_mismatch"
    assert not result.complete
    bad_paths = {
        entry.path for entry in inventory.entries if entry.key in {missing, size, metadata, content}
    }
    assert not bad_paths & set(result.deletable)


def test_save_verify_record_does_not_overwrite(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    fake = FakeS3()
    store = MigrationStore(bucket=fake.bucket, client=fake)
    key = save_verify_record(store, inventory, b"report", now=NOW)
    assert key == f"{inventory.migration_prefix}verify-20261206T010203Z.json"
    assert save_verify_record(store, inventory, b"report", now=NOW) == key
    with pytest.raises(StoreError):
        save_verify_record(store, inventory, b"other", now=NOW)


def test_speedtest_uploads_pattern_and_measures(small_parts: int) -> None:
    fake = FakeS3()
    ticks = iter([10.0, 14.0])
    result = speedtest(
        MigrationStore(bucket=fake.bucket, client=fake),
        size=10,
        now=NOW,
        out=io.StringIO(),
        clock=lambda: next(ticks),
    )
    assert result.key == "migration/20261206T010203Z/speedtest.bin"
    assert result.seconds == 4.0
    assert result.bytes_per_second == 2.5
    assert len(fake.objects[result.key].data) == 10
    assert result.hours_for(9000) == pytest.approx(1.0)
    with pytest.raises(StoreError):
        speedtest(
            MigrationStore(bucket=fake.bucket, client=fake), size=10, now=NOW, out=io.StringIO()
        )


def test_list_prefixes_are_few_and_allowed() -> None:
    keys = [
        "data/snapshots/x/a/b/c.parquet",
        "data/snapshots/x/manifest.json",
        "sealed/data/raw/histdata/X/a.csv",
        "runs/run-1/manifest.json",
        "runs/experiments/e/v1/a.json",
        "migration/20261206T010203Z/inventory.json",
    ]
    assert list_prefixes(keys) == [
        "data/snapshots/x/",
        "migration/20261206T010203Z/",
        "runs/experiments/e/",
        "runs/run-1/",
        "sealed/data/raw/histdata/",
    ]


def test_store_refuses_operations_outside_the_list() -> None:
    store = MigrationStore(bucket="b", client=FakeS3(bucket="b"))
    with pytest.raises(StoreError):
        store._call("delete_object", Key="x")  # noqa: SLF001 - 一覧の外を断ることの確かめ
    assert {"delete_object", "delete_objects", "copy_object"}.isdisjoint(ALLOWED_S3_OPERATIONS)


# --- botocore の Stubber で要求の中身を確かめる（仮置き 59）-----------------------------------


def _stubbed() -> tuple[Any, Stubber]:
    session = botocore.session.get_session()
    client = session.create_client(
        "s3",
        region_name="ap-northeast-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",  # noqa: S106 - 試験の偽の値
    )
    return client, Stubber(client)


def test_single_put_request_shape() -> None:
    client, stub = _stubbed()
    data = b"artificial"
    sha = hashlib.sha256(data).hexdigest()
    stub.add_response(
        "put_object",
        {"ETag": '"e"'},
        {
            "Bucket": "b",
            "Key": "data/x",
            "Body": ANY,
            "IfNoneMatch": "*",
            "Metadata": {"sha256": sha},
            "ChecksumSHA256": base64.b64encode(hashlib.sha256(data).digest()).decode(),
        },
    )
    stub.add_client_error(
        "put_object", service_error_code="PreconditionFailed", http_status_code=412
    )
    with stub:
        store = MigrationStore(bucket="b", client=client)
        assert store.put_new("data/x", io.BytesIO(data), size=len(data), sha256=sha) is True
        assert store.put_new("data/x", io.BytesIO(data), size=len(data), sha256=sha) is False
    stub.assert_no_pending_responses()


def test_multipart_request_shape_and_abort_on_mismatch(small_parts: int) -> None:
    client, stub = _stubbed()
    data = b"abcdefgh"  # 4 バイト × 2 部分
    sha = hashlib.sha256(data).hexdigest()
    stub.add_response(
        "create_multipart_upload",
        {"UploadId": "u1"},
        {
            "Bucket": "b",
            "Key": "sealed/x",
            "Metadata": {"sha256": sha},
            "ChecksumAlgorithm": "SHA256",
        },
    )
    for number, part in ((1, b"abcd"), (2, b"efgh")):
        stub.add_response(
            "upload_part",
            {"ETag": f'"p{number}"', "ChecksumSHA256": f"c{number}"},
            {
                "Bucket": "b",
                "Key": "sealed/x",
                "UploadId": "u1",
                "PartNumber": number,
                "Body": ANY,
                "ChecksumAlgorithm": "SHA256",
                "ChecksumSHA256": base64.b64encode(hashlib.sha256(part).digest()).decode(),
            },
        )
    stub.add_response(
        "complete_multipart_upload",
        {"ETag": '"x"'},
        {
            "Bucket": "b",
            "Key": "sealed/x",
            "UploadId": "u1",
            "IfNoneMatch": "*",
            "MultipartUpload": {
                "Parts": [
                    {"ETag": '"p1"', "PartNumber": 1, "ChecksumSHA256": "c1"},
                    {"ETag": '"p2"', "PartNumber": 2, "ChecksumSHA256": "c2"},
                ]
            },
        },
    )
    # 2 回目: 中身が一覧と違う → 完成させずに取り消す
    stub.add_response(
        "create_multipart_upload",
        {"UploadId": "u2"},
        {
            "Bucket": "b",
            "Key": "sealed/y",
            "Metadata": {"sha256": sha},
            "ChecksumAlgorithm": "SHA256",
        },
    )
    for number in (1, 2):
        stub.add_response(
            "upload_part",
            {"ETag": f'"p{number}"', "ChecksumSHA256": f"c{number}"},
            {
                "Bucket": "b",
                "Key": "sealed/y",
                "UploadId": "u2",
                "PartNumber": number,
                "Body": ANY,
                "ChecksumAlgorithm": "SHA256",
                "ChecksumSHA256": ANY,
            },
        )
    stub.add_response(
        "abort_multipart_upload", {}, {"Bucket": "b", "Key": "sealed/y", "UploadId": "u2"}
    )
    with stub:
        store = MigrationStore(bucket="b", client=client)
        assert store.put_new("sealed/x", io.BytesIO(data), size=len(data), sha256=sha) is True
        with pytest.raises(LocalChanged):
            store.put_new("sealed/y", io.BytesIO(b"ABCDEFGH"), size=len(data), sha256=sha)
    stub.assert_no_pending_responses()


def test_list_head_and_read_back_request_shapes() -> None:
    client, stub = _stubbed()
    stub.add_response(
        "list_objects_v2",
        {
            "Contents": [{"Key": "data/a", "Size": 3}],
            "IsTruncated": True,
            "NextContinuationToken": "t",
        },
        {"Bucket": "b", "Prefix": "data/"},
    )
    stub.add_response(
        "list_objects_v2",
        {"Contents": [{"Key": "data/b", "Size": 4}], "IsTruncated": False},
        {"Bucket": "b", "Prefix": "data/", "ContinuationToken": "t"},
    )
    stub.add_response(
        "head_object", {"Metadata": {"sha256": "ab"}}, {"Bucket": "b", "Key": "data/a"}
    )
    from botocore.response import StreamingBody

    stub.add_response(
        "get_object",
        {"Body": StreamingBody(io.BytesIO(b"abc"), 3), "ContentLength": 3},
        {"Bucket": "b", "Key": "data/a"},
    )
    stub.add_client_error("head_object", service_error_code="403", http_status_code=403)
    with stub:
        store = MigrationStore(bucket="b", client=client)
        assert store.list("data/") == {"data/a": 3, "data/b": 4}
        assert store.head_sha256("data/a") == "ab"
        assert store.stream_sha256("data/a") == (3, hashlib.sha256(b"abc").hexdigest())
        with pytest.raises(StoreError):
            store.head_sha256("data/absent")
    stub.assert_no_pending_responses()


def test_profile_wins_over_environment_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config"
    config.write_text(
        "[profile migrate-test]\n"
        "aws_access_key_id = AKIDFROMPROFILE\n"
        "aws_secret_access_key = secret-from-profile\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "absent"))
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDFROMENVIRONMENT")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret-from-environment")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    session = store_module.aws_session(profile="migrate-test")
    client = store_module.s3_client(session)
    assert session.get_credentials().access_key == "AKIDFROMPROFILE"
    assert client.meta.region_name == "ap-northeast-1"


def test_verify_keeps_locally_changed_files_out_of_deletable(tmp_path: Path) -> None:
    # Codex 1 巡目: 置き場は一覧と合っても、手元が後から変わったファイルを消してよい一覧に入れない
    artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    fake = FakeS3()
    store = MigrationStore(bucket=fake.bucket, client=fake)
    upload(inventory, tmp_path, store, facts=local_facts(tmp_path), out=io.StringIO())
    write_file(tmp_path, "runs/run-1/trades.parquet", b"run-1-TRADES")  # 同じ大きさ・違う中身
    (tmp_path / "data" / "raw" / "oldcsv" / "XXXYYY" / "old_2019.csv").unlink()
    result = verify(inventory, tmp_path, store, out=io.StringIO())
    assert result.complete
    assert "runs/run-1/trades.parquet" not in result.deletable
    assert "data/raw/oldcsv/XXXYYY/old_2019.csv" not in result.deletable
    assert result.local_changed == [
        "data/raw/oldcsv/XXXYYY/old_2019.csv",
        "runs/run-1/trades.parquet",
    ]
    report = verify_report(inventory, result, now=NOW)
    assert report["local_changed_paths"] == result.local_changed


def test_upload_refuses_files_behind_an_ancestor_symlink(tmp_path: Path) -> None:
    # 一覧を作った後に祖先のディレクトリがリンクに替わっても、リンクの先を上げない
    artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    run_dir = tmp_path / "runs" / "run-1"
    moved = tmp_path / "moved-run"
    run_dir.rename(moved)
    run_dir.symlink_to(moved, target_is_directory=True)
    fake = FakeS3()
    # まとまりの手元の確かめ（D37 §6.4 の 7・B）で、置き場を呼ぶ前に止まる
    with pytest.raises(InventoryError):
        upload(
            inventory,
            tmp_path,
            MigrationStore(bucket=fake.bucket, client=fake),
            facts=local_facts(tmp_path),
            out=io.StringIO(),
        )
    assert fake.calls == []
    assert not any(key.startswith("runs/run-1/") for key in fake.objects)


# --- 上げる直前の判定し直し（D37 §6.4 の A） ---


class _FlipOnFirstPut(FakeS3):
    """最初の書き込み（一覧の記録）の後に、スワップの版の判定を「研究期間だけでない」に変える。"""

    def __init__(self, state: dict[str, bool]) -> None:
        super().__init__()
        self._state = state

    def put_object(self, **request: Any) -> dict[str, Any]:
        response = super().put_object(**request)
        self._state["research"] = False
        return response


def test_route_is_judged_again_right_before_each_put(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    real = local_facts(tmp_path)
    state = {"research": True}

    def swap_table(version: str) -> bool:
        return state["research"] and real.swap_table(version)

    facts = RouteFacts(swap_table=swap_table, final_run=real.final_run)
    fake = _FlipOnFirstPut(state)
    out = io.StringIO()
    with pytest.raises(RouteMismatch):
        upload(
            inventory,
            tmp_path,
            MigrationStore(bucket=fake.bucket, client=fake),
            facts=facts,
            out=out,
        )
    # 置き場を呼ぶ前の判定は通り、上げる直前の判定で止まった（研究の場所に上げていない）
    assert f"data/swap_tables/{SWAP_ID}/table.csv" not in fake.objects
    assert f"data/swap_tables/{SWAP_ID}/manifest.json" not in fake.objects
    assert "stopped\t" in out.getvalue()
    # 止まる前の物（snapshot）は上がっている（走らせ直しで続きから）
    assert f"data/snapshots/{SNAPSHOT_ID}/manifest.json" in fake.objects


class _FinalAppearsOnFirstPut(FakeS3):
    """最初の書き込み（一覧の記録）の後に、人工の最終検証の控え（run の識別子だけ）が現れる。"""

    def __init__(self, root: Path, run_id: str) -> None:
        super().__init__()
        self._root = root
        self._run_id = run_id

    def put_object(self, **request: Any) -> dict[str, Any]:
        response = super().put_object(**request)
        write_final_execution(self._root, permit_ids={"standard": self._run_id})
        return response


def test_final_run_is_judged_again_right_before_its_group_is_put(tmp_path: Path) -> None:
    # 上げ込みの途中で最終検証の控えが現れたら、その run の詳細は上げずに止まる（D37 §6.4 の A・C）
    artificial_tree(tmp_path)
    run_id = "f" * 64
    write_file(tmp_path, f"runs/{run_id}/manifest.json", b'{"artificial": "run manifest"}')
    write_file(tmp_path, f"runs/{run_id}/trades.parquet", b"final-trades")
    inventory = _inventory(tmp_path)
    assert any(entry.path.startswith(f"runs/{run_id}/") for entry in inventory.entries)
    fake = _FinalAppearsOnFirstPut(tmp_path, run_id)
    out = io.StringIO()
    with pytest.raises(RouteMismatch):
        upload(
            inventory,
            tmp_path,
            MigrationStore(bucket=fake.bucket, client=fake),
            facts=local_facts(tmp_path),
            out=out,
        )
    assert not any(key.startswith(f"runs/{run_id}/") for key in fake.objects)
    assert "stopped\t" in out.getvalue()
    # 止まる前の物（snapshot）は上がっている（一覧を作り直すと、その run は移さない側に入る）
    assert f"data/snapshots/{SNAPSHOT_ID}/manifest.json" in fake.objects


def test_upload_refuses_a_tampered_inventory_before_calling_s3(tmp_path: Path) -> None:
    artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    holdout = f"data/snapshots/{SNAPSHOT_ID}/XXXYYY_1h_bid/LEGACY_HOLDOUT/bars.parquet"
    entries = tuple(
        replace(entry, area="research", key=holdout) if entry.path == holdout else entry
        for entry in inventory.entries
    )
    fake = FakeS3()
    with pytest.raises(RouteMismatch):
        upload(
            replace(inventory, entries=entries),
            tmp_path,
            MigrationStore(bucket=fake.bucket, client=fake),
            facts=local_facts(tmp_path),
            out=io.StringIO(),
        )
    assert fake.calls == []


# --- 在るかは一覧で（403 を「無い」と読まない） ---


def test_existence_comes_from_listing_and_403_is_never_read_as_absent(tmp_path: Path) -> None:
    # 移す係は s3:prefix の条件つきの一覧の権限しか無く、無い物の頭は 404 でなく 403 になる。
    # 道具は一覧に無い物の頭を読まない（偽物は無い物の頭に 403 を返すので、読めば StoreError）。
    artificial_tree(tmp_path)
    inventory = _inventory(tmp_path)
    fake = FakeS3()
    store = MigrationStore(bucket=fake.bucket, client=fake)
    upload(inventory, tmp_path, store, facts=local_facts(tmp_path), out=io.StringIO())
    assert "head_object" not in fake.calls
    gone = inventory.entries[0].key
    del fake.objects[gone]
    result = verify(inventory, tmp_path, store, out=io.StringIO())
    assert result.statuses[gone] == "missing"


# --- 移す係専用の利用者のプロファイルと、役割の名乗りの取り直し（D37 §6.4 の 2） ---


def test_role_profile_reassumes_when_the_session_nears_expiry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import botocore.credentials as credentials_module

    config = tmp_path / "config"
    config.write_text(
        "[profile odyssey-migrator-user]\n"
        "aws_access_key_id = AKIDMIGRATORUSER\n"
        "aws_secret_access_key = secret-of-the-migrator-user\n"
        "[profile odyssey-migrator]\n"
        "role_arn = arn:aws:iam::111122223333:role/odyssey-migrator\n"
        "source_profile = odyssey-migrator-user\n"
        "duration_seconds = 43200\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "absent"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    calls: list[int] = []

    def fetch_credentials(self: object) -> dict[str, str]:
        # AWS を呼ばない名乗りの偽物。1 回目は期限まで 5 分（取り直しの窓の中）、2 回目は 12 時間
        calls.append(1)
        minutes = 5 if len(calls) == 1 else 12 * 60
        expiry = datetime.now(UTC) + timedelta(minutes=minutes)
        return {
            "access_key": f"ASIAROLE{len(calls)}",
            "secret_key": "secret",
            "token": "token",
            "expiry_time": expiry.isoformat(),
        }

    monkeypatch.setattr(
        credentials_module.AssumeRoleCredentialFetcher, "fetch_credentials", fetch_credentials
    )
    session = store_module.aws_session(profile=store_module.DEFAULT_PROFILE)
    store_module.s3_client(session)
    creds = session.get_credentials()
    assert creds.method == "assume-role"
    assert creds.get_frozen_credentials().access_key == "ASIAROLE1"
    # 期限が近づいた名乗りは、次に使うときに役割を名乗り直す（長い上げ込みの途中で切れない）
    assert creds.get_frozen_credentials().access_key == "ASIAROLE2"
    assert len(calls) == 2
