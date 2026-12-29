"""試行台帳の S3 の保存先のテストに使う、台帳の物 1 つだけの偽物の S3（D37 §10 の 1、仮置き 59）。

AWS を呼ばない。条件つきの書き込み（`IfMatch` が今の ETag と同じなら書く。違えば 412）、書いた直後に
読めること（強い整合）、版の保持のある保存先で最新が削除の印のとき「無い」と読むこと、を真似る。
応答が届かない書き込み（書かずに時間切れ・書いた後に時間切れ）と、再試行が自分の書き込みの後に 412
に当たる場合も作れる。要求の中身の形は `botocore` の Stubber のテストで別に確かめる。
"""

from __future__ import annotations

import hashlib
import io
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal

from botocore.exceptions import ClientError, ReadTimeoutError

BUCKET = "odyssey-ledger-test"
KEY = "trial_ledger.jsonl"

#: 書き込みの細工: 書かずに時間切れ・書いた後に時間切れ・書いた後に 412（再試行が当たった）。
PutFault = Literal["timeout_before", "timeout_after", "precondition_after"]


def client_error(code: str, status: int, operation: str) -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": code}, "ResponseMetadata": {"HTTPStatusCode": status}},
        operation,
    )


def _etag(data: bytes, version: int) -> str:
    return f'"{hashlib.md5(data + str(version).encode(), usedforsecurity=False).hexdigest()}"'


class FakeLedgerObject:
    """台帳の保存先の 1 つの物と、その版の履歴（`None` は削除の印）。"""

    def __init__(self, data: bytes | None = b"") -> None:
        self.versions: list[bytes | None] = [data]
        self.etags: list[str | None] = [None if data is None else _etag(data, 0)]
        self.lock = threading.Lock()

    @property
    def data(self) -> bytes | None:
        return self.versions[-1]

    @property
    def etag(self) -> str | None:
        return self.etags[-1]

    def store(self, data: bytes) -> str:
        etag = _etag(data, len(self.versions))
        self.versions.append(data)
        self.etags.append(etag)
        return etag

    def delete(self) -> None:
        """最新に削除の印を置く（管理者の操作だけで起きる。D37 §5.4.4）。"""
        self.versions.append(None)
        self.etags.append(None)


class FakeS3Client:
    """`S3ObjectClient` の偽物。呼ばれた操作を `calls` に残す。"""

    def __init__(
        self,
        target: FakeLedgerObject,
        *,
        name: str = "writer",
        gate: Callable[[str], None] | None = None,
    ) -> None:
        self.target = target
        self.name = name
        self.gate = gate
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.put_faults: list[PutFault | ClientError] = []
        #: 読みの細工（順に 1 つずつ使う。`None` はその回の読みを通す）。
        self.get_faults: list[BaseException | None] = []

    def _enter(self, operation: str, kwargs: Mapping[str, Any]) -> None:
        self.calls.append((operation, dict(kwargs)))
        if self.gate is not None:
            self.gate(f"{self.name}.{operation}")
        assert kwargs.get("Bucket") == BUCKET and kwargs.get("Key") == KEY, kwargs

    def get_object(self, **kwargs: Any) -> Mapping[str, Any]:
        self._enter("get_object", kwargs)
        assert set(kwargs) == {"Bucket", "Key"}, kwargs
        fault = self.get_faults.pop(0) if self.get_faults else None
        if fault is not None:
            raise fault
        with self.target.lock:
            data, etag = self.target.data, self.target.etag
        if data is None:
            raise client_error("NoSuchKey", 404, "GetObject")
        return {"Body": io.BytesIO(data), "ETag": etag}

    def put_object(self, **kwargs: Any) -> Mapping[str, Any]:
        self._enter("put_object", kwargs)
        assert set(kwargs) == {"Bucket", "Key", "Body", "IfMatch"}, kwargs
        fault = self.put_faults.pop(0) if self.put_faults else None
        if isinstance(fault, ClientError):
            raise fault
        if fault == "timeout_before":
            raise ReadTimeoutError(endpoint_url="https://s3.ap-northeast-1.amazonaws.com")
        with self.target.lock:
            if self.target.data is None:
                raise client_error("NoSuchKey", 404, "PutObject")
            if kwargs["IfMatch"] != self.target.etag:
                raise client_error("PreconditionFailed", 412, "PutObject")
            etag = self.target.store(bytes(kwargs["Body"]))
        if fault == "timeout_after":
            raise ReadTimeoutError(endpoint_url="https://s3.ap-northeast-1.amazonaws.com")
        if fault == "precondition_after":
            raise client_error("PreconditionFailed", 412, "PutObject")
        return {"ETag": etag}


class Turnstile:
    """複数の書き手の操作を決まった順に通す（並びにない操作はそのまま通す）。"""

    def __init__(self, order: Sequence[str]) -> None:
        self.remaining = list(order)
        self.condition = threading.Condition()

    def __call__(self, step: str) -> None:
        with self.condition:
            if step not in self.remaining:
                return
            while self.remaining[0] != step:
                if not self.condition.wait(timeout=10):
                    raise AssertionError(f"{step} waited for {self.remaining[0]} too long")
            self.remaining.pop(0)
            self.condition.notify_all()

    def skip(self, writer: str) -> None:
        """書き手が終わった（残りの操作を呼ばない）ので、その書き手の残りを並びから外す。"""
        with self.condition:
            self.remaining = [step for step in self.remaining if not step.startswith(f"{writer}.")]
            self.condition.notify_all()
