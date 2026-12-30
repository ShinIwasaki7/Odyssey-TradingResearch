"""保存先の口のテスト（D37 §5.3.1・§10 の 2・3、仮置き 51）。AWS を呼ばない。

手元のディレクトリの実装と S3 の実装（偽物の S3 と botocore の Stubber）に同じ表を当て、読む・
一覧・無ければ作る・書く・消す・移すの意味が同じであることと、S3 の実装が呼ぶ操作の一覧の外を
呼ばないことを確かめる。中身は人工の文字列だけ（成績を扱わない）。
"""

from __future__ import annotations

import io
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import botocore.session
import pytest
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber

from tests.fixtures.research_store import BUCKET, MemoryS3, client_error, memory_store
from tools.ops.research_runner.store import (
    RESEARCH_STORE_REGION,
    S3_OPERATIONS,
    SHA256_METADATA,
    LocalStore,
    ObjectStore,
    S3Store,
    StoreUnavailable,
    VersionDir,
    VersionStores,
    check_key,
    research_store_client,
    sha256_hex,
    version_prefix,
)


@pytest.fixture(autouse=True)
def no_local_aws_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """手元の AWS の設定（`~/.aws/`）を読まない。"""
    for name in ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "absent-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "absent-credentials"))
    yield


Maker = Callable[[Path], ObjectStore]


def _local(root: Path) -> ObjectStore:
    return LocalStore(root / "local")


def _s3(root: Path) -> ObjectStore:
    return memory_store(MemoryS3(page_size=2))


def _s3_prefixed(root: Path) -> ObjectStore:
    return memory_store(MemoryS3(page_size=2), prefix="lane/")


IMPLEMENTATIONS = pytest.mark.parametrize(
    "make", [_local, _s3, _s3_prefixed], ids=["local", "s3", "s3-prefixed"]
)


# --- 同じ表を両方の実装に当てる ------------------------------------------------------------


@IMPLEMENTATIONS
def test_read_write_and_info_mean_the_same_in_both_implementations(
    make: Maker, tmp_path: Path
) -> None:
    store = make(tmp_path)
    assert store.read("runs/experiments/e/v1/launch.json") is None
    assert store.info("runs/experiments/e/v1/launch.json") is None
    written = store.write("runs/experiments/e/v1/launch.json", b"{}")
    assert written.sha256 == sha256_hex(b"{}")
    assert store.read("runs/experiments/e/v1/launch.json") == b"{}"
    info = store.info("runs/experiments/e/v1/launch.json")
    assert info is not None
    assert (info.size, info.sha256) == (2, sha256_hex(b"{}"))
    store.write("runs/experiments/e/v1/launch.json", b'{"a": 1}')
    changed = store.info("runs/experiments/e/v1/launch.json")
    assert changed is not None
    assert changed.etag != info.etag
    assert changed.sha256 == sha256_hex(b'{"a": 1}')


@IMPLEMENTATIONS
def test_create_is_exclusive(make: Maker, tmp_path: Path) -> None:
    store = make(tmp_path)
    assert store.create("runs/experiments/e/v1/launch.json", b"first") is True
    assert store.create("runs/experiments/e/v1/launch.json", b"second") is False
    assert store.read("runs/experiments/e/v1/launch.json") == b"first"


@IMPLEMENTATIONS
def test_list_returns_only_objects_under_the_prefix_in_name_order(
    make: Maker, tmp_path: Path
) -> None:
    store = make(tmp_path)
    for key in (
        "runs/experiments/e/v1/search/ledger_execution.json",
        "runs/experiments/e/v1/exit_code.txt",
        "runs/experiments/e/v10/exit_code.txt",
        "runs/experiments/e/v1/analysis/analysis_memo.md",
        "runs/other.txt",
    ):
        store.write(key, key.encode())
    listed = [info.key for info in store.list("runs/experiments/e/v1")]
    assert listed == [
        "runs/experiments/e/v1/analysis/analysis_memo.md",
        "runs/experiments/e/v1/exit_code.txt",
        "runs/experiments/e/v1/search/ledger_execution.json",
    ]
    assert [info.key for info in store.list("runs/experiments/e/v1/")] == listed
    assert len(store.list("")) == 5
    assert store.list("runs/experiments/absent") == ()


@IMPLEMENTATIONS
def test_delete_and_move(make: Maker, tmp_path: Path) -> None:
    store = make(tmp_path)
    store.delete("runs/experiments/e/v1/absent.txt")  # 無くてもよい
    store.write("runs/experiments/e/v1/exit_code.txt", b"0\n")
    assert store.move(
        "runs/experiments/e/v1/exit_code.txt",
        "runs/experiments/e/v1/runner_attempts/1/exit_code.txt",
    )
    assert store.read("runs/experiments/e/v1/exit_code.txt") is None
    assert store.read("runs/experiments/e/v1/runner_attempts/1/exit_code.txt") == b"0\n"
    assert not store.move("runs/experiments/e/v1/absent.txt", "runs/experiments/e/v1/x.txt")
    store.delete("runs/experiments/e/v1/runner_attempts/1/exit_code.txt")
    assert store.list("runs/experiments/e/v1") == ()


@IMPLEMENTATIONS
def test_version_dir_uses_names_relative_to_the_version(make: Maker, tmp_path: Path) -> None:
    store = make(tmp_path)
    version = VersionDir(store, version_prefix("e", 2))
    assert version.key("search/ledger_execution.json") == (
        "runs/experiments/e/v2/search/ledger_execution.json"
    )
    assert version.create("launch.json", b"{}")
    version.write("search/ledger_execution.json", b"b")
    assert [info.key for info in version.list()] == ["launch.json", "search/ledger_execution.json"]
    assert [info.key for info in version.list("search")] == ["search/ledger_execution.json"]
    assert version.exists("launch.json")
    assert version.move("launch.json", "runner_attempts/1/launch.json")
    assert not version.exists("launch.json")


@pytest.mark.parametrize(
    "key", ["", "/abs", "a/../b", "a//b", "a/./b", "a/", "..", "a\\b"], ids=repr
)
def test_bad_object_names_are_refused(key: str) -> None:
    with pytest.raises(ValueError, match="物の名前の形が違う"):
        check_key(key)


# --- 手元のディレクトリの実装 ------------------------------------------------------------


def test_local_store_does_not_follow_links(tmp_path: Path) -> None:
    store = LocalStore(tmp_path / "root")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    store.write("runs/experiments/e/v1/real.txt", b"x")
    os.symlink(outside, tmp_path / "root" / "runs/experiments/e/v1/link.txt")
    assert [info.key for info in store.list("runs")] == ["runs/experiments/e/v1/real.txt"]
    with pytest.raises(StoreUnavailable, match="リンク"):
        store.read("runs/experiments/e/v1/link.txt")
    with pytest.raises(StoreUnavailable, match="リンク"):
        store.write("runs/experiments/e/v1/link.txt", b"y")
    assert outside.read_text(encoding="utf-8") == "secret"


def test_local_list_does_not_read_contents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """一覧は中身を読まない（版のディレクトリの探索の記録は大きいため。SHA-256 は `info` で）。"""
    store = LocalStore(tmp_path)
    store.write("runs/experiments/e/v1/big.parquet", b"x" * 10)
    monkeypatch.setattr(LocalStore, "read", lambda self, key: pytest.fail("一覧が中身を読んだ"))
    [info] = store.list("runs")
    assert (info.key, info.size, info.sha256) == ("runs/experiments/e/v1/big.parquet", 10, None)


def test_local_move_is_a_rename(tmp_path: Path) -> None:
    store = LocalStore(tmp_path)
    store.write("runs/experiments/e/v1/time.log", b"t")
    inode = os.stat(tmp_path / "runs/experiments/e/v1/time.log").st_ino
    assert store.move("runs/experiments/e/v1/time.log", "runs/experiments/e/v1/old/time.log")
    assert os.stat(tmp_path / "runs/experiments/e/v1/old/time.log").st_ino == inode


# --- S3 の実装 --------------------------------------------------------------------------


def test_s3_store_only_calls_the_listed_operations_and_tags_sha256() -> None:
    client = MemoryS3(page_size=1)
    store = memory_store(client)
    store.write("a/b.txt", b"1")
    store.create("a/c.txt", b"2")
    store.create("a/c.txt", b"3")
    store.list("a")
    store.info("a/b.txt")
    store.read("a/b.txt")
    store.move("a/b.txt", "a/d.txt")
    store.delete("a/d.txt")
    assert client.operations() <= S3_OPERATIONS
    assert client.operations() == S3_OPERATIONS
    assert client.objects["a/c.txt"][1] == {SHA256_METADATA: sha256_hex(b"2")}


def test_s3_store_reports_unreachable_and_server_errors_as_unavailable() -> None:
    client = MemoryS3()
    store = memory_store(client)
    store.write("a/b.txt", b"1")
    for operation, call in (
        ("get_object", lambda: store.read("a/b.txt")),
        ("head_object", lambda: store.info("a/b.txt")),
        ("list_objects_v2", lambda: store.list("a")),
        ("put_object", lambda: store.write("a/b.txt", b"2")),
        ("put_object", lambda: store.create("a/e.txt", b"2")),
        ("delete_object", lambda: store.delete("a/b.txt")),
        ("copy_object", lambda: store.move("a/b.txt", "a/c.txt")),
    ):
        client.fail(operation)
        with pytest.raises(StoreUnavailable):
            call()
        client.fail(operation, client_error("InternalError", 500, operation))
        with pytest.raises(StoreUnavailable, match="InternalError 500"):
            call()
    assert client.objects["a/b.txt"][0] == b"1"


@pytest.mark.parametrize("prefix", ["", "lane/"], ids=["root", "prefixed"])
def test_a_403_for_a_missing_object_is_read_as_missing_after_the_listing(prefix: str) -> None:
    """一覧の権限に名前の頭の条件が付くと、無い物の読みが 404 でなく 403 になる（`RunnerPolicy`。
    D37 §5.3.6）。「無い」は一覧で確かめ、届かないと取り違えない。"""
    client = MemoryS3(deny_missing=True)
    store = memory_store(client, prefix=prefix)
    store.write("runs/e/v1/launch.json", b"{}")
    store.write("runs/e/v1/exit_code.txt.bak", b"not the same name")
    version = VersionDir(store, "runs/e/v1")
    assert store.read("runs/e/v1/exit_code.txt") is None
    assert store.info("runs/e/v1/exit_code.txt") is None
    assert not version.exists("exit_code.txt")
    assert store.move("runs/e/v1/absent.txt", "runs/e/v1/moved.txt") is False
    assert version.exists("launch.json")
    lists = [kwargs for name, kwargs in client.calls if name == "list_objects_v2"]
    assert lists and all(
        kwargs["Prefix"] in {f"{prefix}runs/e/v1/exit_code.txt", f"{prefix}runs/e/v1/absent.txt"}
        for kwargs in lists
    )
    assert client.operations() <= S3_OPERATIONS


def test_a_403_for_a_listed_object_or_an_unlistable_name_is_unavailable() -> None:
    """一覧にある物の 403（読む権限が無い）と、一覧も拒まれる名前は「届かない」のまま。"""
    client = MemoryS3(deny_missing=True)
    store = memory_store(client)
    store.write("runs/e/v1/launch.json", b"{}")
    client.fail("get_object", client_error("AccessDenied", 403, "GetObject"))
    with pytest.raises(StoreUnavailable, match="AccessDenied 403"):
        store.read("runs/e/v1/launch.json")
    client.fail("list_objects_v2", client_error("AccessDenied", 403, "ListObjectsV2"))
    with pytest.raises(StoreUnavailable):
        store.read("sealed/absent.bin")


def test_s3_store_skips_directory_markers_in_listings() -> None:
    client = MemoryS3()
    client.objects["a/"] = (b"", {})
    client.objects["a/b.txt"] = (b"1", {})
    assert [info.key for info in memory_store(client).list("a")] == ["a/b.txt"]


def _stubbed() -> tuple[Any, Stubber]:
    client = botocore.session.get_session().create_client(
        "s3",
        region_name=RESEARCH_STORE_REGION,
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )
    return client, Stubber(client)


def test_s3_store_sends_the_expected_requests_to_botocore() -> None:
    """要求の中身と順（D37 §10 の 3）。本物の botocore の client を Stubber で止める。"""
    client, stubber = _stubbed()
    key = "runs/experiments/e/v1/launch.json"
    digest = sha256_hex(b"{}")
    stubber.add_response(
        "put_object",
        {"ETag": '"e1"'},
        {
            "Bucket": BUCKET,
            "Key": key,
            "Body": b"{}",
            "Metadata": {"sha256": digest},
            "IfNoneMatch": "*",
        },
    )
    stubber.add_client_error(
        "put_object",
        service_error_code="PreconditionFailed",
        http_status_code=412,
        expected_params={
            "Bucket": BUCKET,
            "Key": key,
            "Body": b"{}",
            "Metadata": {"sha256": digest},
            "IfNoneMatch": "*",
        },
    )
    stubber.add_response(
        "head_object",
        {"ContentLength": 2, "ETag": '"e1"', "Metadata": {"sha256": digest}},
        {"Bucket": BUCKET, "Key": key},
    )
    stubber.add_response(
        "get_object",
        {"Body": StreamingBody(io.BytesIO(b"{}"), 2), "ETag": '"e1"'},
        {"Bucket": BUCKET, "Key": key},
    )
    stubber.add_response(
        "list_objects_v2",
        {
            "Contents": [{"Key": key, "Size": 2, "ETag": '"e1"'}],
            "IsTruncated": True,
            "NextContinuationToken": "t1",
        },
        {"Bucket": BUCKET, "Prefix": "runs/experiments/e/v1/"},
    )
    stubber.add_response(
        "list_objects_v2",
        {"Contents": [], "IsTruncated": False},
        {"Bucket": BUCKET, "Prefix": "runs/experiments/e/v1/", "ContinuationToken": "t1"},
    )
    stubber.add_response(
        "copy_object",
        {},
        {
            "Bucket": BUCKET,
            "Key": "runs/experiments/e/v1/runner_attempts/1/launch.json",
            "CopySource": {"Bucket": BUCKET, "Key": key},
            "MetadataDirective": "COPY",
        },
    )
    stubber.add_response("delete_object", {}, {"Bucket": BUCKET, "Key": key})
    stubber.add_client_error(
        "get_object",
        service_error_code="NoSuchKey",
        http_status_code=404,
        expected_params={"Bucket": BUCKET, "Key": ANY},
    )
    store = S3Store(bucket=BUCKET, client_factory=lambda: client)
    with stubber:
        assert store.create(key, b"{}") is True
        assert store.create(key, b"{}") is False
        info = store.info(key)
        assert info is not None and info.sha256 == digest
        assert store.read(key) == b"{}"
        assert [item.key for item in store.list("runs/experiments/e/v1")] == [key]
        assert store.move(key, "runs/experiments/e/v1/runner_attempts/1/launch.json")
        assert store.read(key) is None
    stubber.assert_no_pending_responses()


def test_the_research_store_client_is_made_without_calling_aws() -> None:
    client = research_store_client(profile=None)
    assert client.meta.region_name == RESEARCH_STORE_REGION  # type: ignore[attr-defined]
    config = client.meta.config  # type: ignore[attr-defined]
    # 標準の再試行 3 回（最初の 1 回と合わせて 4 回）と、接続 10 秒・読み 60 秒。
    assert config.retries == {"mode": "standard", "total_max_attempts": 4}
    assert (config.connect_timeout, config.read_timeout) == (10, 60)


def test_the_client_is_made_once_and_only_when_used() -> None:
    made: list[MemoryS3] = []

    def factory() -> MemoryS3:
        made.append(MemoryS3())
        return made[-1]

    store = S3Store(bucket=BUCKET, client_factory=factory)
    assert made == []
    store.write("a.txt", b"1")
    store.read("a.txt")
    assert len(made) == 1


# --- カードごとの保存先の選び方 ------------------------------------------------------------


def test_version_stores_choose_the_store_by_card(tmp_path: Path) -> None:
    local = LocalStore(tmp_path)
    remote = memory_store()
    stores = VersionStores(local=local, remote=remote, is_remote=lambda card: card == "aws-card")
    assert stores.for_card("aws-card") is remote
    assert stores.for_card("mac-card") is local
    assert stores.for_card(None) is local
    assert VersionStores(local=local).for_card("aws-card") is local
    found = stores.at_path("aws-card", tmp_path / "runs" / "experiments" / "e" / "v3")
    assert (found.store, found.prefix) == (remote, "runs/experiments/e/v3")
    outside = stores.at_path("aws-card", tmp_path.parent / "elsewhere" / "v1")
    assert outside.local_path() == tmp_path.parent / "elsewhere" / "v1"
    assert stores.version_dir("mac-card", "e", 1).local_path() == tmp_path / "runs/experiments/e/v1"
