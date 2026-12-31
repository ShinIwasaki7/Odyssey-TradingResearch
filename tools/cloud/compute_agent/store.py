"""研究の保存先（S3）の物を読み書きする小さな口（計算機の係と、手で 1 本出すツールが使う）。

D37 §4.3 の研究の保存先のうち、`data/`・`runs/`・`jobs/` だけを扱う（`sealed/` には触れない。
バケットの決まりの明示の拒否で読めない）。呼ぶ S3 の操作は `ALLOWED_S3_OPERATIONS` の 6 つだけで、
テスト（botocore の Stubber）で固定する（D37 の仮置き 59・61 と同じ考え方）。

書く物には、中身の SHA-256 を物の付記（`x-amz-meta-sha256`）として持たせる（D37 §5.3.3）。

Voyager Research Engine の保存先の口（D37 §5.3、実装 PR 5。`tools/ops/research_runner/` の中）とは別
の、計算機の係のための口（本 PR の仮置き）。PR 5 の保存先の口が入った後に、
同じ形の操作をそちらに寄せる。
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Protocol

from botocore.exceptions import BotoCoreError, ClientError

__all__ = [
    "ALLOWED_S3_OPERATIONS",
    "REGION",
    "SHA256_METADATA",
    "ObjectHead",
    "ObjectInfo",
    "ObjectStore",
    "S3ObjectStore",
    "StoreError",
    "aws_session",
    "environ_without_aws_credentials",
    "file_sha256",
    "local_path",
    "s3_client",
]

#: 東京リージョン（D37 の決定 1）。
REGION: Final = "ap-northeast-1"
#: 物の付記の名前（中身の SHA-256。16 進 64 文字）。
SHA256_METADATA: Final = "sha256"
#: この口が呼ぶ S3 の操作（テストで固定する）。
ALLOWED_S3_OPERATIONS: Final = frozenset(
    {"list_objects_v2", "head_object", "get_object", "put_object", "copy_object", "delete_object"}
)

_CHUNK: Final = 8 * 1024 * 1024
_MISSING: Final = frozenset({"NoSuchKey", "404", "NotFound"})
_CONDITION_FAILED: Final = frozenset({"PreconditionFailed"})


class StoreError(Exception):
    """保存先に届かない・断られた（呼び手は間隔を空けてやり直してよい）。"""


@dataclass(frozen=True, slots=True)
class ObjectInfo:
    """一覧の 1 行（物の名前・大きさ・ETag）。"""

    key: str
    size: int
    etag: str


@dataclass(frozen=True, slots=True)
class ObjectHead:
    """物の頭（ETag と付記）。"""

    etag: str
    metadata: Mapping[str, str] = field(default_factory=dict)

    @property
    def sha256(self) -> str | None:
        return self.metadata.get(SHA256_METADATA)


class ObjectStore(Protocol):
    """研究の保存先の物の読み書き（S3 の実装と、テストの偽物が満たす）。"""

    def list(self, prefix: str) -> list[ObjectInfo]: ...

    def head(self, key: str) -> ObjectHead | None: ...

    def read(self, key: str) -> bytes | None: ...

    def download(self, key: str, path: Path) -> str: ...

    def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        if_none_match: bool = False,
        metadata: Mapping[str, str] | None = None,
    ) -> bool: ...

    def put_file(
        self,
        key: str,
        path: Path,
        sha256: str,
        *,
        if_none_match: bool = False,
        metadata: Mapping[str, str] | None = None,
    ) -> bool: ...

    def copy(self, source: str, target: str) -> None: ...

    def delete(self, key: str) -> None: ...


def local_path(root: Path, name: str) -> Path:
    """物の相対の名前（`/` 区切り）を `root` の下の手元のパスにする。

    空・絶対・`.`・`..` の部分を含む名前は `ValueError`（`root` の外に書かない）。
    """
    parts = name.split("/")
    if not name or name.startswith("/") or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"物の名前を手元のパスにできない: {name!r}")
    return Path(root).joinpath(*parts)


def file_sha256(path: Path) -> str:
    """ファイルの中身の SHA-256（16 進 64 文字）。"""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def aws_session(*, profile: str | None) -> Any:
    """名乗りの session（`profile` が `None` なら既定の名乗りの順。計算機の上では計算機の役割）。"""
    import boto3

    return boto3.session.Session(profile_name=profile, region_name=REGION)


def s3_client(session: Any) -> Any:
    """標準の再試行（3 回まで）と、接続 10 秒・読み 60 秒の時間の上限の S3 の client。"""
    from botocore.config import Config

    return session.client(
        "s3",
        region_name=REGION,
        config=Config(
            retries={"mode": "standard", "max_attempts": 3}, connect_timeout=10, read_timeout=60
        ),
    )


def _code(error: ClientError) -> tuple[str, int | None]:
    response = getattr(error, "response", None) or {}
    code = str(response.get("Error", {}).get("Code", ""))
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code, status if isinstance(status, int) else None


def _is_missing(error: ClientError) -> bool:
    code, status = _code(error)
    return code in _MISSING or status == 404


def _is_condition_failed(error: ClientError) -> bool:
    code, status = _code(error)
    return code in _CONDITION_FAILED or status == 412


def _describe(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


class S3ObjectStore:
    """研究の保存先の S3 の実装（boto3 の client を受け取る）。"""

    __slots__ = ("_bucket", "_client")

    def __init__(self, *, bucket: str, client: Any) -> None:
        self._bucket = bucket
        self._client = client

    @property
    def bucket(self) -> str:
        return self._bucket

    def list(self, prefix: str) -> list[ObjectInfo]:
        """接頭辞の下の物の一覧（名前の順）。"""
        items: list[ObjectInfo] = []
        token: str | None = None
        try:
            while True:
                request: dict[str, Any] = {"Bucket": self._bucket, "Prefix": prefix}
                if token is not None:
                    request["ContinuationToken"] = token
                response = self._client.list_objects_v2(**request)
                for entry in response.get("Contents", []):
                    items.append(
                        ObjectInfo(
                            key=str(entry["Key"]),
                            size=int(entry.get("Size", 0)),
                            etag=str(entry.get("ETag", "")),
                        )
                    )
                if not response.get("IsTruncated"):
                    break
                token = str(response["NextContinuationToken"])
        except (ClientError, BotoCoreError, OSError, KeyError) as exc:
            raise StoreError(f"一覧を読めない（{prefix}）: {_describe(exc)}") from exc
        return sorted(items, key=lambda item: item.key)

    def head(self, key: str) -> ObjectHead | None:
        """物の頭。無ければ `None`。"""
        try:
            response = self._client.head_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if _is_missing(exc):
                return None
            raise StoreError(f"物の頭を読めない（{key}）: {_describe(exc)}") from exc
        except (BotoCoreError, OSError) as exc:
            raise StoreError(f"物の頭を読めない（{key}）: {_describe(exc)}") from exc
        metadata = {str(k).lower(): str(v) for k, v in (response.get("Metadata") or {}).items()}
        return ObjectHead(etag=str(response.get("ETag", "")), metadata=metadata)

    def read(self, key: str) -> bytes | None:
        """物の中身。無ければ `None`。"""
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
            data = response["Body"].read()
        except ClientError as exc:
            if _is_missing(exc):
                return None
            raise StoreError(f"物を読めない（{key}）: {_describe(exc)}") from exc
        except (BotoCoreError, OSError, KeyError) as exc:
            raise StoreError(f"物を読めない（{key}）: {_describe(exc)}") from exc
        if not isinstance(data, bytes):
            raise StoreError(f"物を読めない（{key}）: 中身がバイト列でない")
        return data

    def download(self, key: str, path: Path) -> str:
        """物をファイルに取ってくる（書きかけの名前から置き換える）。中身の SHA-256 を返す。"""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".partial")
        digest = hashlib.sha256()
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
            body = response["Body"]
            with partial.open("wb") as handle:
                while chunk := body.read(_CHUNK):
                    digest.update(chunk)
                    handle.write(chunk)
            partial.replace(target)
        except (ClientError, BotoCoreError, OSError, KeyError) as exc:
            partial.unlink(missing_ok=True)
            raise StoreError(f"物を取ってこられない（{key}）: {_describe(exc)}") from exc
        return digest.hexdigest()

    def _put(self, key: str, body: Any, metadata: Mapping[str, str], if_none_match: bool) -> bool:
        request: dict[str, Any] = {
            "Bucket": self._bucket,
            "Key": key,
            "Body": body,
            "Metadata": dict(metadata),
        }
        if if_none_match:
            request["IfNoneMatch"] = "*"
        try:
            self._client.put_object(**request)
        except ClientError as exc:
            if if_none_match and _is_condition_failed(exc):
                return False
            raise StoreError(f"物を書けない（{key}）: {_describe(exc)}") from exc
        except (BotoCoreError, OSError) as exc:
            raise StoreError(f"物を書けない（{key}）: {_describe(exc)}") from exc
        return True

    def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        if_none_match: bool = False,
        metadata: Mapping[str, str] | None = None,
    ) -> bool:
        """バイト列を書く。`if_none_match` で既にあれば書かずに `False`。"""
        meta = {**(metadata or {}), SHA256_METADATA: hashlib.sha256(data).hexdigest()}
        return self._put(key, data, meta, if_none_match)

    def put_file(
        self,
        key: str,
        path: Path,
        sha256: str,
        *,
        if_none_match: bool = False,
        metadata: Mapping[str, str] | None = None,
    ) -> bool:
        """ファイルを書く（1 回の書き込み。5 GB まで）。`if_none_match` で既にあれば `False`。"""
        meta = {**(metadata or {}), SHA256_METADATA: sha256}
        try:
            with Path(path).open("rb") as handle:
                return self._put(key, handle, meta, if_none_match)
        except OSError as exc:
            raise StoreError(f"ファイルを読めない（{path}）: {_describe(exc)}") from exc

    def copy(self, source: str, target: str) -> None:
        """同じ保存先の中で写す（付記も写る。5 GB まで）。"""
        try:
            self._client.copy_object(
                Bucket=self._bucket,
                Key=target,
                CopySource={"Bucket": self._bucket, "Key": source},
                MetadataDirective="COPY",
            )
        except (ClientError, BotoCoreError, OSError) as exc:
            raise StoreError(f"物を写せない（{source} → {target}）: {_describe(exc)}") from exc

    def delete(self, key: str) -> None:
        """物を消す（無くても成功）。"""
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except (ClientError, BotoCoreError, OSError) as exc:
            raise StoreError(f"物を消せない（{key}）: {_describe(exc)}") from exc


def environ_without_aws_credentials(environ: Mapping[str, str]) -> dict[str, str]:
    """環境変数から AWS の名乗りに関わるものを除いた写し（子のプロセスに渡す）。"""
    drop = {
        "AWS_PROFILE",
        "AWS_DEFAULT_PROFILE",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_SECURITY_TOKEN",
        "AWS_CONFIG_FILE",
        "AWS_SHARED_CREDENTIALS_FILE",
    }
    return {key: value for key, value in environ.items() if key not in drop}
