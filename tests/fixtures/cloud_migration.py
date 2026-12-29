"""移すツール（`tools/cloud/migration/`）のテストの材料: 偽物の S3 の client と人工のファイル。

偽物の client は、移す係の役割の振る舞いを真似る（D37 §4.4）:

- 一覧（`list_objects_v2`）は接頭辞が許された 4 つ（`sealed/`・`data/`・`runs/`・`migration/`）の
  下のときだけ。
- 無い物の頭を読むと 404 でなく 403（`s3:prefix` の条件つきの一覧の権限しか無いため）。
- 消す・写す操作を持たない（呼ぶと `AttributeError`）。
- 「無ければ作る」（`IfNoneMatch: *`）で既にある物は 412。

ファイルの中身は人工のバイト列（価格ではない）。AWS を呼ばない。
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from botocore.exceptions import ClientError
from botocore.response import StreamingBody

ALLOWED_LIST_PREFIXES = ("sealed/", "data/", "runs/", "migration/")


def client_error(code: str, status: int, operation: str) -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": code}, "ResponseMetadata": {"HTTPStatusCode": status}},
        operation,
    )


@dataclass
class StoredObject:
    data: bytes
    metadata: dict[str, str]


@dataclass
class FakeS3:
    """移す係の役割の S3 を真似る偽物の client（状態を持つ）。"""

    bucket: str = "research-bucket"
    objects: dict[str, StoredObject] = field(default_factory=dict)
    uploads: dict[str, dict[str, Any]] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    fail_on: dict[str, ClientError] = field(default_factory=dict)
    page_size: int = 1000
    put_race: dict[str, StoredObject] = field(default_factory=dict)

    def _check(self, operation: str, bucket: str) -> None:
        self.calls.append(operation)
        assert bucket == self.bucket
        if operation in self.fail_on:
            raise self.fail_on.pop(operation)

    def list_objects_v2(
        self, *, Bucket: str, Prefix: str, ContinuationToken: str | None = None
    ) -> dict[str, Any]:
        self._check("list_objects_v2", Bucket)
        if not Prefix.startswith(ALLOWED_LIST_PREFIXES):
            raise client_error("AccessDenied", 403, "ListObjectsV2")
        keys = sorted(key for key in self.objects if key.startswith(Prefix))
        start = int(ContinuationToken or 0)
        page = keys[start : start + self.page_size]
        response: dict[str, Any] = {
            "Contents": [{"Key": key, "Size": len(self.objects[key].data)} for key in page],
            "IsTruncated": start + self.page_size < len(keys),
        }
        if response["IsTruncated"]:
            response["NextContinuationToken"] = str(start + self.page_size)
        return response

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self._check("head_object", Bucket)
        if Key not in self.objects:
            raise client_error("403", 403, "HeadObject")
        return {"Metadata": dict(self.objects[Key].metadata), "ETag": '"e"'}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self._check("get_object", Bucket)
        if Key not in self.objects:
            raise client_error("AccessDenied", 403, "GetObject")
        data = self.objects[Key].data
        return {"Body": StreamingBody(io.BytesIO(data), len(data)), "ContentLength": len(data)}

    def _create(self, key: str, data: bytes, metadata: Mapping[str, str], operation: str) -> None:
        if key in self.put_race:
            self.objects[key] = self.put_race.pop(key)
        if key in self.objects:
            raise client_error("PreconditionFailed", 412, operation)
        self.objects[key] = StoredObject(data, dict(metadata))

    def put_object(
        self,
        *,
        Bucket: str,
        Key: str,
        Body: bytes,
        IfNoneMatch: str,
        Metadata: dict[str, str],
        ChecksumSHA256: str,
    ) -> dict[str, Any]:
        self._check("put_object", Bucket)
        assert IfNoneMatch == "*"
        assert ChecksumSHA256 == base64.b64encode(hashlib.sha256(Body).digest()).decode()
        self._create(Key, bytes(Body), Metadata, "PutObject")
        return {"ETag": '"e"'}

    def create_multipart_upload(
        self,
        *,
        Bucket: str,
        Key: str,
        Metadata: dict[str, str],
        ChecksumAlgorithm: str,
    ) -> dict[str, Any]:
        self._check("create_multipart_upload", Bucket)
        assert ChecksumAlgorithm == "SHA256"
        upload_id = f"upload-{len(self.uploads) + 1}"
        self.uploads[upload_id] = {"key": Key, "metadata": dict(Metadata), "parts": {}}
        return {"UploadId": upload_id}

    def upload_part(
        self,
        *,
        Bucket: str,
        Key: str,
        UploadId: str,
        PartNumber: int,
        Body: bytes,
        ChecksumAlgorithm: str,
        ChecksumSHA256: str,
    ) -> dict[str, Any]:
        self._check("upload_part", Bucket)
        upload = self.uploads[UploadId]
        assert upload["key"] == Key
        assert ChecksumAlgorithm == "SHA256"
        checksum = base64.b64encode(hashlib.sha256(Body).digest()).decode()
        assert ChecksumSHA256 == checksum
        upload["parts"][PartNumber] = bytes(Body)
        return {"ETag": f'"p{PartNumber}"', "ChecksumSHA256": checksum}

    def complete_multipart_upload(
        self,
        *,
        Bucket: str,
        Key: str,
        UploadId: str,
        IfNoneMatch: str,
        MultipartUpload: dict[str, Any],
    ) -> dict[str, Any]:
        self._check("complete_multipart_upload", Bucket)
        assert IfNoneMatch == "*"
        upload = self.uploads[UploadId]
        numbers = [part["PartNumber"] for part in MultipartUpload["Parts"]]
        assert numbers == sorted(upload["parts"])
        data = b"".join(upload["parts"][number] for number in numbers)
        self._create(Key, data, upload["metadata"], "CompleteMultipartUpload")
        del self.uploads[UploadId]
        return {"ETag": '"x"'}

    def abort_multipart_upload(self, *, Bucket: str, Key: str, UploadId: str) -> dict[str, Any]:
        self._check("abort_multipart_upload", Bucket)
        self.uploads.pop(UploadId, None)
        return {}


def write_file(root: Path, name: str, data: bytes) -> Path:
    """`root` の下に人工のファイルを書く（価格ではない中身）。"""
    path = root.joinpath(*name.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


SNAPSHOT_ID = "a" * 64
SWAP_ID = "b" * 64
SEALED_SWAP_ID = "e" * 64


def artificial_tree(root: Path) -> dict[str, bytes]:
    """研究の場所と封印の場所の両方に振り分けられる、人工のファイルの木を作る。"""
    files = {
        f"data/snapshots/{SNAPSHOT_ID}/manifest.json": b'{"artificial": "snapshot manifest"}',
        f"data/snapshots/{SNAPSHOT_ID}/integrity_report.json": b'{"artificial": "report"}',
        f"data/snapshots/{SNAPSHOT_ID}/XXXYYY_1h_bid/RESEARCH_HISTORY/bars.parquet": b"research-1",
        f"data/snapshots/{SNAPSHOT_ID}/XXXYYY_1h_bid/LEGACY_HOLDOUT/bars.parquet": b"holdout-1",
        f"data/snapshots/{SNAPSHOT_ID}/XXXYYY_1h_bid/FORWARD_HOLDOUT/20260101T0000Z/bars.parquet": (
            b"forward-1"
        ),
        f"data/swap_tables/{SWAP_ID}/manifest.json": (
            b'{"table": {"file": "table.csv", "last_date": "2023-12-31"},'
            b' "sealed_part": {"status": "NOT_INGESTED"}}'
        ),
        f"data/swap_tables/{SWAP_ID}/table.csv": b"artificial,table\n",
        f"data/swap_tables/{SEALED_SWAP_ID}/manifest.json": (
            b'{"table": {"file": "table.csv", "last_date": "2023-12-31"},'
            b' "sealed_part": {"status": "INGESTED"}}'
        ),
        f"data/swap_tables/{SEALED_SWAP_ID}/table.csv": b"artificial,table\n",
        f"data/swap_tables/{SEALED_SWAP_ID}/sealed/XXXYYY/HOLDOUT_SINCE_2024/20240101.csv": (
            b"sealed-swap"
        ),
        "data/raw/oldcsv/XXXYYY/old_2019.csv": b"old-csv",
        "runs/run-1/manifest.json": b'{"artificial": "run manifest"}',
        "runs/run-1/trades.parquet": b"run-1-trades",
        "runs/run-1/eval/e-1/evaluation.json": b'{"artificial": "evaluation"}',
        "runs/run-1/eval/e-1/metrics.json": b'{"artificial": "metrics"}',
        "runs/runner/state/global.json": b'{"artificial": "runner state"}',
    }
    for name, data in files.items():
        write_file(root, name, data)
    return files


FINAL_VERSION_DIR = "runs/experiments/exp-x/v1"


def write_final_execution(
    root: Path,
    *,
    version_dir: str = FINAL_VERSION_DIR,
    execution: str = "1",
    permit_ids: Mapping[str, str] | None = None,
    evaluation_ids: Mapping[str, str] | None = None,
) -> Path:
    """人工の最終検証の許可の記録と最終検証の記録（run の識別子だけ。値を含まない）を書き、
    実行の場所を返す。

    形は `odyssey_fx.app.final_validation` の許可の記録（`predicted.<組>.run_id`）と記録
    （`variants.<組>.run_id`）に合わせる。ほかの項目は人工の印だけ。
    """
    execution_dir = root.joinpath(*version_dir.split("/"), "final", execution)
    execution_dir.mkdir(parents=True, exist_ok=True)
    if permit_ids is not None:
        permit = {
            "permit_id": "artificial-permit",
            "predicted": {
                variant: {"config_digest": "artificial", "run_id": run_id}
                for variant, run_id in permit_ids.items()
            },
        }
        (execution_dir / "permit.json").write_text(json.dumps(permit), encoding="utf-8")
    if evaluation_ids is not None:
        record = {
            "permit_id": "artificial-permit",
            "variants": {
                variant: {"run_id": run_id, "verdict": "ARTIFICIAL"}
                for variant, run_id in evaluation_ids.items()
            },
        }
        (execution_dir / "final_evaluation.json").write_text(json.dumps(record), encoding="utf-8")
    return execution_dir
