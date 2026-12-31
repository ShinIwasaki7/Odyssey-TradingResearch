"""計算機の係と手で 1 本出すツールのテストに使う偽物（D37 §10 の 4、仮置き 59）。AWS を呼ばない。

- `FakeObjectStore`: 研究の保存先の偽物（手元の辞書）。物ごとに中身・ETag（書くたびに変わる）・
  付記を持ち、「無ければ作る」・一覧（名前の順）・写す・消すを真似る。指定の回数だけ操作を
  `StoreError` で失敗させられる（上げ込みのやり直しのテスト）。呼んだ操作の名前を順に記録する。
- `FakeSystem`: 計算機の上の操作の偽物。時計は `sleep` で進み、電源を切る予約を記録する
  （`fail_shutdown` で予約の置き直しを失敗させられる）。
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tools.cloud.compute_agent.store import (
    SHA256_METADATA,
    ObjectHead,
    ObjectInfo,
    StoreError,
    file_sha256,
)

BUCKET = "odyssey-research-test"
BOOT = datetime(2026, 12, 6, 0, 0, 0, tzinfo=UTC)


@dataclass(slots=True)
class StoredObject:
    data: bytes
    etag: str
    metadata: dict[str, str] = field(default_factory=dict)


class FakeObjectStore:
    """研究の保存先の偽物（上の説明）。"""

    def __init__(self) -> None:
        self.objects: dict[str, StoredObject] = {}
        self.calls: list[tuple[str, str]] = []
        #: 操作の名前 → あと何回失敗させるか（`*` はすべての書く操作）。
        self.fail: dict[str, int] = {}
        self._writes = 0

    # --- テストの補助 ---------------------------------------------------------------------------

    def seed(self, key: str, data: bytes, metadata: Mapping[str, str] | None = None) -> None:
        meta = {SHA256_METADATA: hashlib.sha256(data).hexdigest(), **(metadata or {})}
        self._store(key, data, meta)

    def text(self, key: str) -> str:
        return self.objects[key].data.decode("utf-8")

    def keys(self, prefix: str = "") -> list[str]:
        return sorted(key for key in self.objects if key.startswith(prefix))

    def written(self) -> list[str]:
        """書いた物の名前（書いた順。写す・消すを含む）。"""
        return [key for op, key in self.calls if op in ("put", "copy", "delete")]

    def _store(self, key: str, data: bytes, metadata: Mapping[str, str]) -> None:
        self._writes += 1
        etag = hashlib.md5(data + str(self._writes).encode(), usedforsecurity=False).hexdigest()
        self.objects[key] = StoredObject(data=data, etag=f'"{etag}"', metadata=dict(metadata))

    def _maybe_fail(self, op: str, key: str) -> None:
        for name in (op, "*") if op in ("put", "copy", "delete") else (op,):
            remaining = self.fail.get(name, 0)
            if remaining > 0:
                self.fail[name] = remaining - 1
                raise StoreError(f"偽物の失敗（{op} {key}）")

    # --- 保存先の口 ---------------------------------------------------------------------------

    def list(self, prefix: str) -> list[ObjectInfo]:
        self.calls.append(("list", prefix))
        self._maybe_fail("list", prefix)
        return [
            ObjectInfo(key=key, size=len(self.objects[key].data), etag=self.objects[key].etag)
            for key in self.keys(prefix)
        ]

    def head(self, key: str) -> ObjectHead | None:
        self.calls.append(("head", key))
        self._maybe_fail("head", key)
        stored = self.objects.get(key)
        if stored is None:
            return None
        return ObjectHead(etag=stored.etag, metadata=dict(stored.metadata))

    def read(self, key: str) -> bytes | None:
        self.calls.append(("read", key))
        self._maybe_fail("read", key)
        stored = self.objects.get(key)
        return None if stored is None else stored.data

    def download(self, key: str, path: Path) -> str:
        self.calls.append(("download", key))
        self._maybe_fail("download", key)
        stored = self.objects.get(key)
        if stored is None:
            raise StoreError(f"無い物を取ってこようとした: {key}")
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(stored.data)
        return hashlib.sha256(stored.data).hexdigest()

    def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        if_none_match: bool = False,
        metadata: Mapping[str, str] | None = None,
    ) -> bool:
        self.calls.append(("put", key))
        self._maybe_fail("put", key)
        if if_none_match and key in self.objects:
            return False
        meta = {**(metadata or {}), SHA256_METADATA: hashlib.sha256(data).hexdigest()}
        self._store(key, data, meta)
        return True

    def put_file(
        self,
        key: str,
        path: Path,
        sha256: str,
        *,
        if_none_match: bool = False,
        metadata: Mapping[str, str] | None = None,
    ) -> bool:
        self.calls.append(("put", key))
        self._maybe_fail("put", key)
        if if_none_match and key in self.objects:
            return False
        assert file_sha256(path) == sha256
        self._store(key, Path(path).read_bytes(), {**(metadata or {}), SHA256_METADATA: sha256})
        return True

    def copy(self, source: str, target: str) -> None:
        self.calls.append(("copy", target))
        self._maybe_fail("copy", target)
        stored = self.objects.get(source)
        if stored is None:
            raise StoreError(f"無い物を写そうとした: {source}")
        self._store(target, stored.data, stored.metadata)

    def delete(self, key: str) -> None:
        self.calls.append(("delete", key))
        self._maybe_fail("delete", key)
        self.objects.pop(key, None)


class FakeSystem:
    """計算機の上の操作の偽物（上の説明）。"""

    def __init__(self, *, tags: Mapping[str, str] | None = None) -> None:
        self.clock = 0.0
        self.shutdowns: list[int] = []
        self.tags = dict(tags or {})
        self.fail_boot = False
        self.fail_shutdown = False

    def now(self) -> datetime:
        return BOOT + timedelta(seconds=self.clock)

    def monotonic(self) -> float:
        return self.clock

    def sleep(self, seconds: float) -> None:
        time.sleep(min(seconds, 0.01))  # 本物の子のプロセスが進む間を少し与える
        self.clock += seconds

    def boot_time(self) -> datetime:
        if self.fail_boot:
            from tools.cloud.compute_agent.system import SystemError_

            raise SystemError_("偽物の失敗")
        return BOOT

    def schedule_shutdown(self, minutes: int) -> None:
        if self.fail_shutdown:
            from tools.cloud.compute_agent.system import SystemError_

            raise SystemError_("偽物の失敗（shutdown）")
        self.shutdowns.append(minutes)

    def instance_facts(self) -> dict[str, str]:
        return {
            "instance_id": "i-0123456789abcdef0",
            "instance_type": "m7i.xlarge",
            "image_id": "ami-0123456789abcdef0",
        }

    def tag(self, name: str) -> str:
        from tools.cloud.compute_agent.system import SystemError_

        if name not in self.tags:
            raise SystemError_(f"タグ {name} が無い")
        return self.tags[name]
