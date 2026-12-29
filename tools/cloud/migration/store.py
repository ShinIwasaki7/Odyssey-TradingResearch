"""移すツールが研究の保存先（S3）を呼ぶ口（D37 §6.2）。

名乗りは移す係の役割 `odyssey-migrator`（型板 `MigratorRole`。D37 §4.4）。名乗りの元の鍵は、
この役割を名乗ることだけができる移す係専用の利用者 `odyssey-migrator-user`（型板 `MigratorUser`。
D37 §6.4 の 2「案 1」）のもので、管理者の鍵を使わない。役割の名乗りは最長 12 時間で、期限が
近づくと boto3 がプロファイルの設定（`role_arn`・`source_profile`）でその利用者の鍵から自動で
名乗り直す。この役割は `sealed/`・`data/`・`runs/`・`migration/` に書くと読み直し（照合）と、
途中で切れた分割の上げ込みの取り消しだけができ、**消せない**。この口も消す操作を持たない。
呼ぶ S3 の操作は `ALLOWED_S3_OPERATIONS` の 8 つだけで、テスト（botocore の Stubber）で固定する
（D37 の仮置き 59・61 と同じ考え方）。

- 書く物には、中身の SHA-256 を物の付記（`x-amz-meta-sha256`）として持たせ、S3 にも SHA-256 の
  照合（`ChecksumSHA256`・`ChecksumAlgorithm=SHA256`）をさせる。
- 書くのは「無ければ作る」（`IfNoneMatch: *`）だけ。既にある物を上書きしない。
- 16 MiB を超えるファイルは 16 MiB ずつの分割の上げ込みにする（回線が遅くても、やり直しが部分の
  単位で済む）。ファイルのバイト列は上げながら数え、一覧の SHA-256 と違えば完成させずに取り消す
  （一覧を作った後に手元のファイルが変わった場合）。
- 物があるかは一覧（`list_objects_v2`）で見る。移す係は `s3:prefix` の条件つきの一覧の権限しか
  持たないので、無い物の頭を読むと 404 でなく 403 が返る（無いと区別できない）。頭は、一覧に
  あった物だけに読む。

計算機の係の保存先の口（実装 PR 3 の `tools/cloud/compute_agent/store.py`）と形の近い部分があるが、
この PR では写さない（後でまとめる。PR 本文の仮置き）。
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, BinaryIO, Final

from botocore.exceptions import BotoCoreError, ClientError

__all__ = [
    "ALLOWED_S3_OPERATIONS",
    "DEFAULT_PROFILE",
    "MAX_PARTS",
    "PART_SIZE",
    "REGION",
    "SHA256_METADATA",
    "LocalChanged",
    "MigrationStore",
    "StoreError",
    "aws_session",
    "s3_client",
]

#: 東京リージョン（D37 の決定 1）。
REGION: Final = "ap-northeast-1"
#: 移す係の役割を名乗るプロファイルの名前（人間が `~/.aws/config` に作る。名乗りの元は
#: `source_profile = odyssey-migrator-user`。README）。
DEFAULT_PROFILE: Final = "odyssey-migrator"
#: 物の付記の名前（中身の SHA-256。16 進 64 文字）。
SHA256_METADATA: Final = "sha256"
#: 分割の上げ込みの 1 部分の大きさ（これを超えるファイルを分割する）。
PART_SIZE: Final = 16 * 1024 * 1024
#: 分割の数の上限（S3 の上限）。1 ファイル 160 GiB まで。
MAX_PARTS: Final = 10_000
#: この口が呼ぶ S3 の操作（テストで固定する）。消す・写す・決まりを変える操作は無い。
ALLOWED_S3_OPERATIONS: Final = frozenset(
    {
        "list_objects_v2",
        "head_object",
        "get_object",
        "put_object",
        "create_multipart_upload",
        "upload_part",
        "complete_multipart_upload",
        "abort_multipart_upload",
    }
)

_READ_CHUNK: Final = 8 * 1024 * 1024
_CONDITION_FAILED: Final = frozenset({"PreconditionFailed", "ConditionalRequestConflict"})


class StoreError(Exception):
    """保存先に届かない・断られた（同じ一覧でやり直してよい）。"""


class LocalChanged(Exception):
    """手元のファイルが一覧を作った後に変わった（大きさか SHA-256 が違う）。"""


@dataclass(frozen=True, slots=True)
class Listed:
    """一覧の 1 行（物の名前と大きさ）。"""

    key: str
    size: int


def aws_session(*, profile: str) -> Any:
    """プロファイルを名指しした session（環境変数の鍵より、名指しのプロファイルが先に使われる）。"""
    import boto3

    return boto3.session.Session(profile_name=profile, region_name=REGION)


def s3_client(session: Any) -> Any:
    """遅い回線に合わせた時間の上限と、標準の再試行（5 回まで）の S3 の client。"""
    from botocore.config import Config

    return session.client(
        "s3",
        region_name=REGION,
        config=Config(
            retries={"mode": "standard", "max_attempts": 5},
            connect_timeout=20,
            read_timeout=300,
        ),
    )


def _code(error: ClientError) -> tuple[str, int | None]:
    response = getattr(error, "response", None) or {}
    code = str(response.get("Error", {}).get("Code", ""))
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code, status if isinstance(status, int) else None


def _condition_failed(error: ClientError) -> bool:
    code, status = _code(error)
    return code in _CONDITION_FAILED or status in (409, 412)


def _describe(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


def _b64(digest: bytes) -> str:
    return base64.b64encode(digest).decode("ascii")


class MigrationStore:
    """研究の保存先の S3 の口（boto3 の client を受け取る）。"""

    __slots__ = ("_bucket", "_client")

    def __init__(self, *, bucket: str, client: Any) -> None:
        self._bucket = bucket
        self._client = client

    @property
    def bucket(self) -> str:
        return self._bucket

    def _call(self, operation: str, **request: Any) -> Any:
        if operation not in ALLOWED_S3_OPERATIONS:
            raise StoreError(f"このツールが呼ばない操作: {operation}")
        return getattr(self._client, operation)(Bucket=self._bucket, **request)

    def list(self, prefix: str) -> dict[str, int]:
        """接頭辞の下の物の名前と大きさ。"""
        found: dict[str, int] = {}
        token: str | None = None
        try:
            while True:
                request: dict[str, Any] = {"Prefix": prefix}
                if token is not None:
                    request["ContinuationToken"] = token
                response = self._call("list_objects_v2", **request)
                for item in response.get("Contents", []):
                    found[str(item["Key"])] = int(item.get("Size", 0))
                if not response.get("IsTruncated"):
                    break
                token = str(response["NextContinuationToken"])
        except (ClientError, BotoCoreError, OSError, KeyError) as exc:
            raise StoreError(f"一覧を読めない（{prefix}）: {_describe(exc)}") from exc
        return found

    def list_many(self, prefixes: Iterable[str]) -> dict[str, int]:
        found: dict[str, int] = {}
        for prefix in sorted(set(prefixes)):
            found.update(self.list(prefix))
        return found

    def head_sha256(self, key: str) -> str | None:
        """在る物の付記の SHA-256（付記が無ければ `None`）。一覧にあった物にだけ使う。"""
        try:
            response = self._call("head_object", Key=key)
        except (ClientError, BotoCoreError, OSError) as exc:
            raise StoreError(f"物の頭を読めない（{key}）: {_describe(exc)}") from exc
        metadata = {str(k).lower(): str(v) for k, v in (response.get("Metadata") or {}).items()}
        return metadata.get(SHA256_METADATA)

    def stream_sha256(self, key: str) -> tuple[int, str]:
        """物を読み直して、大きさと SHA-256 を数える（手元に書かない。中身を解釈しない）。"""
        digest = hashlib.sha256()
        size = 0
        try:
            body = self._call("get_object", Key=key)["Body"]
            while chunk := body.read(_READ_CHUNK):
                digest.update(chunk)
                size += len(chunk)
        except (ClientError, BotoCoreError, OSError, KeyError) as exc:
            raise StoreError(f"物を読み直せない（{key}）: {_describe(exc)}") from exc
        return size, digest.hexdigest()

    def put_new(
        self,
        key: str,
        handle: BinaryIO,
        *,
        size: int,
        sha256: str,
        on_part: Callable[[int, int], None] | None = None,
    ) -> bool:
        """`handle` の `size` バイトを、無ければ作る。既にあれば書かずに `False`。

        読んだバイト列の SHA-256 が `sha256` と違えば、完成させずに `LocalChanged`。
        """
        if size <= PART_SIZE:
            return self._put_single(key, handle, size=size, sha256=sha256)
        return self._put_multipart(key, handle, size=size, sha256=sha256, on_part=on_part)

    def _put_single(self, key: str, handle: BinaryIO, *, size: int, sha256: str) -> bool:
        data = handle.read(size + 1)
        digest = hashlib.sha256(data)
        if len(data) != size or digest.hexdigest() != sha256:
            raise LocalChanged(key)
        try:
            self._call(
                "put_object",
                Key=key,
                Body=data,
                IfNoneMatch="*",
                Metadata={SHA256_METADATA: sha256},
                ChecksumSHA256=_b64(digest.digest()),
            )
        except ClientError as exc:
            if _condition_failed(exc):
                return False
            raise StoreError(f"物を書けない（{key}）: {_describe(exc)}") from exc
        except (BotoCoreError, OSError) as exc:
            raise StoreError(f"物を書けない（{key}）: {_describe(exc)}") from exc
        return True

    def _put_multipart(
        self,
        key: str,
        handle: BinaryIO,
        *,
        size: int,
        sha256: str,
        on_part: Callable[[int, int], None] | None,
    ) -> bool:
        count = -(-size // PART_SIZE)
        if count > MAX_PARTS:
            raise StoreError(f"大きすぎて分割できない（{key}、{size} バイト）")
        try:
            upload_id = str(
                self._call(
                    "create_multipart_upload",
                    Key=key,
                    Metadata={SHA256_METADATA: sha256},
                    ChecksumAlgorithm="SHA256",
                )["UploadId"]
            )
        except (ClientError, BotoCoreError, OSError, KeyError) as exc:
            raise StoreError(f"分割の上げ込みを始められない（{key}）: {_describe(exc)}") from exc
        try:
            return self._send_parts(key, upload_id, handle, size, sha256, count, on_part)
        except BaseException:
            self._abort(key, upload_id)
            raise

    def _send_parts(
        self,
        key: str,
        upload_id: str,
        handle: BinaryIO,
        size: int,
        sha256: str,
        count: int,
        on_part: Callable[[int, int], None] | None,
    ) -> bool:
        whole = hashlib.sha256()
        parts: list[dict[str, Any]] = []
        sent = 0
        for number in range(1, count + 1):
            data = handle.read(min(PART_SIZE, size - sent))
            if not data:
                raise LocalChanged(key)
            whole.update(data)
            sent += len(data)
            try:
                response = self._call(
                    "upload_part",
                    Key=key,
                    UploadId=upload_id,
                    PartNumber=number,
                    Body=data,
                    ChecksumAlgorithm="SHA256",
                    ChecksumSHA256=_b64(hashlib.sha256(data).digest()),
                )
                parts.append(
                    {
                        "ETag": str(response["ETag"]),
                        "PartNumber": number,
                        "ChecksumSHA256": str(response["ChecksumSHA256"]),
                    }
                )
            except (ClientError, BotoCoreError, OSError, KeyError) as exc:
                raise StoreError(
                    f"部分 {number} を上げられない（{key}）: {_describe(exc)}"
                ) from exc
            if on_part is not None:
                on_part(number, count)
        if sent != size or handle.read(1) or whole.hexdigest() != sha256:
            raise LocalChanged(key)
        try:
            self._call(
                "complete_multipart_upload",
                Key=key,
                UploadId=upload_id,
                IfNoneMatch="*",
                MultipartUpload={"Parts": parts},
            )
        except ClientError as exc:
            if _condition_failed(exc):
                self._abort(key, upload_id)
                return False
            raise StoreError(f"分割の上げ込みを完成できない（{key}）: {_describe(exc)}") from exc
        except (BotoCoreError, OSError) as exc:
            raise StoreError(f"分割の上げ込みを完成できない（{key}）: {_describe(exc)}") from exc
        return True

    def _abort(self, key: str, upload_id: str) -> None:
        # 取り消せなくても、研究の保存先の規則が 7 日で消す（`abort-incomplete-multipart-7d`）。
        try:
            self._call("abort_multipart_upload", Key=key, UploadId=upload_id)
        except (ClientError, BotoCoreError, OSError):
            pass
