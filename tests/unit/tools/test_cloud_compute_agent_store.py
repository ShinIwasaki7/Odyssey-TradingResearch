"""研究の置き場の口（S3 の実装）。botocore の Stubber で要求の中身を確かめる（AWS を呼ばない）。"""

from __future__ import annotations

import ast
import hashlib
import io
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import botocore.session
import pytest
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber

from tools.cloud.compute_agent import store as stores

BUCKET = "odyssey-research-test"
TOOLS = Path(__file__).resolve().parents[3] / "tools" / "cloud"


@pytest.fixture(autouse=True)
def no_local_aws_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """手元の AWS の設定（`~/.aws/`）を読まない。"""
    for name in ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "absent-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "absent-credentials"))
    yield


def _store() -> tuple[stores.S3ObjectStore, Stubber]:
    client = botocore.session.get_session().create_client(
        "s3",
        region_name="ap-northeast-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )
    return stores.S3ObjectStore(bucket=BUCKET, client=client), Stubber(client)


def _body(data: bytes) -> StreamingBody:
    return StreamingBody(io.BytesIO(data), len(data))


def test_list_follows_pages_and_sorts() -> None:
    store, stub = _store()
    stub.add_response(
        "list_objects_v2",
        {
            "Contents": [{"Key": "jobs/j/b", "Size": 2, "ETag": '"e2"'}],
            "IsTruncated": True,
            "NextContinuationToken": "t1",
        },
        {"Bucket": BUCKET, "Prefix": "jobs/j/"},
    )
    stub.add_response(
        "list_objects_v2",
        {"Contents": [{"Key": "jobs/j/a", "Size": 1, "ETag": '"e1"'}], "IsTruncated": False},
        {"Bucket": BUCKET, "Prefix": "jobs/j/", "ContinuationToken": "t1"},
    )
    with stub:
        items = store.list("jobs/j/")
    assert [(i.key, i.size, i.etag) for i in items] == [
        ("jobs/j/a", 1, '"e1"'),
        ("jobs/j/b", 2, '"e2"'),
    ]
    stub.assert_no_pending_responses()


def test_head_and_read_missing_are_none() -> None:
    store, stub = _store()
    stub.add_client_error("head_object", "404", http_status_code=404)
    stub.add_client_error("get_object", "NoSuchKey", http_status_code=404)
    with stub:
        assert store.head("jobs/j/x") is None
        assert store.read("jobs/j/x") is None


def test_head_lowercases_metadata() -> None:
    store, stub = _store()
    stub.add_response(
        "head_object",
        {"ETag": '"e"', "Metadata": {"SHA256": "f" * 64}},
        {"Bucket": BUCKET, "Key": "k"},
    )
    with stub:
        head = store.head("k")
    assert head is not None and head.sha256 == "f" * 64


def test_other_errors_are_store_errors() -> None:
    store, stub = _store()
    stub.add_client_error("get_object", "AccessDenied", http_status_code=403)
    stub.add_client_error("delete_object", "AccessDenied", http_status_code=403)
    with stub, pytest.raises(stores.StoreError, match="読めない"):
        store.read("sealed/x")
    with stub, pytest.raises(stores.StoreError, match="消せない"):
        store.delete("runs/x")


def test_put_bytes_sends_sha256_and_if_none_match() -> None:
    store, stub = _store()
    data = b"hello"
    sha = hashlib.sha256(data).hexdigest()
    stub.add_response(
        "put_object",
        {"ETag": '"e"'},
        {
            "Bucket": BUCKET,
            "Key": "jobs/j/job.json",
            "Body": data,
            "Metadata": {"sha256": sha},
            "IfNoneMatch": "*",
        },
    )
    stub.add_client_error(
        "put_object", "PreconditionFailed", http_status_code=412, expected_params=None
    )
    with stub:
        assert store.put_bytes("jobs/j/job.json", data, if_none_match=True) is True
        assert store.put_bytes("jobs/j/job.json", data, if_none_match=True) is False


def test_put_without_condition_raises_on_412() -> None:
    store, stub = _store()
    stub.add_client_error("put_object", "PreconditionFailed", http_status_code=412)
    with stub, pytest.raises(stores.StoreError):
        store.put_bytes("k", b"x")


def test_put_file_and_download(tmp_path: Path) -> None:
    store, stub = _store()
    source = tmp_path / "a.bin"
    source.write_bytes(b"abc" * 10)
    sha = stores.file_sha256(source)
    stub.add_response(
        "put_object",
        {"ETag": '"e"'},
        {
            "Bucket": BUCKET,
            "Key": "runs/r/a.bin",
            "Body": ANY,
            "Metadata": {"sha256": sha, "odyssey-result-digest": "d"},
        },
    )
    stub.add_response(
        "get_object",
        {"Body": _body(b"abc" * 10), "ETag": '"e"'},
        {"Bucket": BUCKET, "Key": "runs/r/a.bin"},
    )
    target = tmp_path / "out" / "a.bin"
    with stub:
        assert store.put_file("runs/r/a.bin", source, sha, metadata={"odyssey-result-digest": "d"})
        assert store.download("runs/r/a.bin", target) == sha
    assert target.read_bytes() == b"abc" * 10
    assert not (tmp_path / "out" / "a.bin.partial").exists()


def test_download_failure_leaves_no_partial(tmp_path: Path) -> None:
    store, stub = _store()
    stub.add_client_error("get_object", "InternalError", http_status_code=500)
    target = tmp_path / "x"
    with stub, pytest.raises(stores.StoreError):
        store.download("k", target)
    assert list(tmp_path.iterdir()) == []


def test_copy_keeps_metadata() -> None:
    store, stub = _store()
    stub.add_response(
        "copy_object",
        {},
        {
            "Bucket": BUCKET,
            "Key": "runs/r/manifest.json",
            "CopySource": {"Bucket": BUCKET, "Key": "jobs/j/staging/runs/r/manifest.json"},
            "MetadataDirective": "COPY",
        },
    )
    with stub:
        store.copy("jobs/j/staging/runs/r/manifest.json", "runs/r/manifest.json")


def _called_operations(path: Path) -> set[str]:
    """`self._client.<操作>(` と `ec2.<操作>(` の形で呼ぶ AWS の操作の名前。"""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        owner = node.func.value
        if isinstance(owner, ast.Attribute) and owner.attr == "_client":
            names.add(node.func.attr)
        if isinstance(owner, ast.Name) and owner.id == "ec2":
            names.add(node.func.attr)
    return names


def test_called_operations_are_the_allowed_list() -> None:
    """呼ぶ AWS の操作を一覧で固定する（D37 の仮置き 61 と同じ考え方）。"""
    from tools.cloud import one_job

    assert _called_operations(TOOLS / "compute_agent" / "store.py") == set(
        stores.ALLOWED_S3_OPERATIONS
    )
    assert _called_operations(TOOLS / "one_job.py") == set(one_job.ALLOWED_EC2_OPERATIONS)
    for path in sorted(TOOLS.rglob("*.py")):
        if path.name in ("store.py", "one_job.py"):
            continue
        assert _called_operations(path) == set(), path


def test_environ_without_aws_credentials() -> None:
    environ = {"AWS_PROFILE": "p", "AWS_ACCESS_KEY_ID": "k", "PATH": "/bin", "HOME": "/root"}
    assert stores.environ_without_aws_credentials(environ) == {"PATH": "/bin", "HOME": "/root"}


def test_client_factory_uses_region_and_profile(tmp_path: Path, monkeypatch: Any) -> None:
    config = tmp_path / "config"
    config.write_text("[profile odyssey-runner]\nregion = us-east-1\n", encoding="utf-8")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    session = stores.aws_session(profile="odyssey-runner")
    client = stores.s3_client(session)
    assert session.profile_name == "odyssey-runner"
    assert client.meta.region_name == stores.REGION
