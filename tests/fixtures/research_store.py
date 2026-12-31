"""保存先の口のテストに使う、手元のメモリの偽物の S3（D37 §10 の 2「置き場の口の偽物」）。

AWS を呼ばない。研究の保存先（版の保持なし）の物の読み書き・一覧（ページ分け）・「無ければ作る」
（`IfNoneMatch="*"` で既にあれば 412）・消す・写す（付記を写す）を真似る。ETag は中身の MD5（1 回で
上げた物の S3 の形）。呼ばれた操作を `calls` に残し、決まった操作に失敗を差し込める。要求の中身の
形は `botocore` の Stubber のテストで別に確かめる。

`deny_missing=True` は、一覧の権限に名前の頭の条件が付いた Voyager Research Engine の利用者
（`RunnerPolicy`）の見え方を真似る: 無い物を読む・頭を読む・写すと 404 でなく 403
（`AccessDenied`）が返る（D37 §5.3.6）。
"""

from __future__ import annotations

import hashlib
import io
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from botocore.exceptions import ClientError, EndpointConnectionError

from tools.ops.research_runner.store import S3Store

BUCKET = "odyssey-research-test"


def client_error(code: str, status: int, operation: str) -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": code}, "ResponseMetadata": {"HTTPStatusCode": status}},
        operation,
    )


def unreachable() -> EndpointConnectionError:
    return EndpointConnectionError(endpoint_url="https://s3.ap-northeast-1.amazonaws.com")


def _etag(data: bytes) -> str:
    return f'"{hashlib.md5(data, usedforsecurity=False).hexdigest()}"'


class MemoryS3:
    """S3 の client の偽物（`store.S3Client` の形）。物は `objects`（名前 → (中身, 付記)）。"""

    def __init__(self, *, page_size: int = 1000, deny_missing: bool = False) -> None:
        self.objects: dict[str, tuple[bytes, dict[str, str]]] = {}
        self.page_size = page_size
        self.deny_missing = deny_missing
        self.calls: list[tuple[str, dict[str, Any]]] = []
        #: 操作の名前 → 次に投げる失敗の列（順に 1 つずつ使う）。
        self.faults: dict[str, list[BaseException]] = {}

    def _enter(self, operation: str, kwargs: Mapping[str, Any]) -> None:
        self.calls.append((operation, dict(kwargs)))
        assert kwargs.get("Bucket") == BUCKET, kwargs
        queue = self.faults.get(operation)
        if queue:
            raise queue.pop(0)

    def fail(self, operation: str, error: BaseException | None = None, times: int = 1) -> None:
        self.faults.setdefault(operation, []).extend([error or unreachable()] * times)

    def operations(self) -> set[str]:
        return {name for name, _ in self.calls}

    def get_object(self, **kwargs: Any) -> Mapping[str, Any]:
        self._enter("get_object", kwargs)
        found = self.objects.get(kwargs["Key"])
        if found is None:
            if self.deny_missing:
                raise client_error("AccessDenied", 403, "GetObject")
            raise client_error("NoSuchKey", 404, "GetObject")
        return {"Body": io.BytesIO(found[0]), "ETag": _etag(found[0])}

    def head_object(self, **kwargs: Any) -> Mapping[str, Any]:
        self._enter("head_object", kwargs)
        found = self.objects.get(kwargs["Key"])
        if found is None:
            if self.deny_missing:
                raise client_error("403", 403, "HeadObject")
            raise client_error("404", 404, "HeadObject")
        return {"ContentLength": len(found[0]), "ETag": _etag(found[0]), "Metadata": found[1]}

    def put_object(self, **kwargs: Any) -> Mapping[str, Any]:
        self._enter("put_object", kwargs)
        assert set(kwargs) <= {"Bucket", "Key", "Body", "Metadata", "IfNoneMatch"}, kwargs
        key = kwargs["Key"]
        if kwargs.get("IfNoneMatch") == "*" and key in self.objects:
            raise client_error("PreconditionFailed", 412, "PutObject")
        data = bytes(kwargs["Body"])
        self.objects[key] = (data, dict(kwargs.get("Metadata") or {}))
        return {"ETag": _etag(data)}

    def list_objects_v2(self, **kwargs: Any) -> Mapping[str, Any]:
        self._enter("list_objects_v2", kwargs)
        prefix = kwargs.get("Prefix", "")
        keys = sorted(key for key in self.objects if key.startswith(prefix))
        start = int(kwargs.get("ContinuationToken") or 0)
        page = keys[start : start + self.page_size]
        response: dict[str, Any] = {
            "Contents": [
                {"Key": key, "Size": len(self.objects[key][0]), "ETag": _etag(self.objects[key][0])}
                for key in page
            ],
            "IsTruncated": start + self.page_size < len(keys),
        }
        if response["IsTruncated"]:
            response["NextContinuationToken"] = str(start + self.page_size)
        return response

    def delete_object(self, **kwargs: Any) -> Mapping[str, Any]:
        self._enter("delete_object", kwargs)
        self.objects.pop(kwargs["Key"], None)
        return {}

    def copy_object(self, **kwargs: Any) -> Mapping[str, Any]:
        self._enter("copy_object", kwargs)
        assert kwargs.get("MetadataDirective") == "COPY", kwargs
        source = kwargs["CopySource"]
        assert source["Bucket"] == BUCKET, source
        found = self.objects.get(source["Key"])
        if found is None:
            if self.deny_missing:
                raise client_error("AccessDenied", 403, "CopyObject")
            raise client_error("NoSuchKey", 404, "CopyObject")
        self.objects[kwargs["Key"]] = (found[0], dict(found[1]))
        return {"CopyObjectResult": {"ETag": _etag(found[0])}}


def memory_store(client: MemoryS3 | None = None, *, prefix: str = "") -> S3Store:
    made = client or MemoryS3()
    return S3Store(bucket=BUCKET, client_factory=lambda: made, prefix=prefix)


def upload_tree(client: MemoryS3, root: Path, *, prefix: str = "") -> None:
    """手元の木 `root` のファイルを、同じ相対の名前で偽物の S3 に置く（付記の SHA-256 つき）。"""
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            data = path.read_bytes()
            key = f"{prefix}{path.relative_to(root).as_posix()}"
            client.objects[key] = (data, {"sha256": hashlib.sha256(data).hexdigest()})
