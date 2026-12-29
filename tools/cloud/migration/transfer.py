"""上げ込み・照合・送り出しの速さの測り（D37 §6.2 の手順 1・3〜5）。

どれも手元のファイルを消さない（手順 6 の「手元を消す」は、照合の報告の一覧を見て人間が名前で
行う）。

上げ込み（`upload`）:

0. 保存先を呼ぶ前に、一覧の置き先を振り分けの規則で判定し直し（D37 §6.4 の A）、まとまりの手元の
   ファイルの集まりが一覧と同じかを確かめる（7・B）。違えば何も上げずに止まる。
1. 一覧の物の名前の接頭辞ごとに、研究の保存先の一覧を読む（在る物を知る）。
2. 一覧そのものを `migration/<日時>/inventory.json` に置く（既に同じ物があれば飛ばす。違う物が
   あれば止まる）。
3. 一覧の順に、ファイルを「無ければ作る」で上げる。**上げる直前に、その行の置き先を振り分けの規則で
   判定し直し**、食い違えば上げずに止まる（`RouteMismatch`。A）。最終検証の run の見分けは
   `runs/<run_id>/` のまとまりに入るごとに読み直す（最終検証の run になっていた物は上げずに
   止まる）。既に在る物は、付記の SHA-256 が同じなら飛ばす（`present`。やり直しで続きから
   進む）、違えば上書きせずに `conflict`。
4. 手元のファイルが一覧を作った後に変わっていたら上げない（`changed`。一覧を作り直す）。
5. まとまり（`runs/<run_id>/`・snapshot・スワップの版）の中で上げられなかった物があれば、その
   まとまりの完成の印（`manifest.json`・`evaluation.json`）を上げない（`held`）。
6. 保存先に届かない失敗は、そこで止まる（同じ一覧で実行し直すと、上げ済みの物は飛ばして続きから）。

照合（`verify`）: 一覧の各行について、物が在ること・大きさ・付記の SHA-256・**読み直して数えた
SHA-256** が一覧と同じかを確かめる。読み直したバイト列は数えるだけで、手元に書かない。全部の行が
`ok` で、手元に残すもの（`keep_on_mac`）でないファイルを「消してよい一覧」に出す。
"""

from __future__ import annotations

import hashlib
import io
import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, TextIO

from tools.cloud.migration.classify import (
    ClassifyError,
    RouteFacts,
    has_symlink,
    local_file,
    require_exact_name,
)
from tools.cloud.migration.inventory import (
    Entry,
    Inventory,
    RouteMismatch,
    check_local,
    check_names,
    check_routes,
    entry_route_matches,
    file_sha256,
    group_of,
    marker_rank,
)
from tools.cloud.migration.store import (
    PART_SIZE,
    LocalChanged,
    MigrationStore,
    StoreError,
)

__all__ = [
    "INVENTORY_NAME",
    "REPORT_SCHEMA",
    "SPEEDTEST_NAME",
    "UPLOAD_STATUSES",
    "VERIFY_STATUSES",
    "SpeedResult",
    "UploadResult",
    "VerifyResult",
    "list_prefixes",
    "speedtest",
    "upload",
    "verify",
]

#: 一覧を置く名前（`migration/<日時>/` の下）。
INVENTORY_NAME: Final = "inventory.json"
#: 送り出しの速さの測りの物の名前（`migration/<日時>/` の下。移す係は消せないので残る）。
SPEEDTEST_NAME: Final = "speedtest.bin"
#: 照合の報告の書式の名前。
REPORT_SCHEMA: Final = "odyssey.d37.migration.verify.v1"
#: 上げ込みの結果の種類。
UPLOAD_STATUSES: Final = ("uploaded", "present", "conflict", "changed", "held")
#: 照合の結果の種類。
VERIFY_STATUSES: Final = ("ok", "missing", "size_mismatch", "metadata_mismatch", "content_mismatch")

_PATTERN_BLOCK: Final = 1024 * 1024

Clock = Callable[[], float]


def list_prefixes(keys: Sequence[str]) -> list[str]:
    """一覧を読む接頭辞（先頭 3 段まで。`sealed/` の物は 4 段。少ない呼び出しで済む）。"""
    prefixes: set[str] = set()
    for key in keys:
        parts = key.split("/")
        depth = 4 if parts[0] == "sealed" else 3
        keep = min(depth, len(parts) - 1)
        prefixes.add("/".join(parts[:keep]) + "/")
    return sorted(prefixes)


def _ensure_record(store: MigrationStore, key: str, data: bytes, existing: dict[str, int]) -> None:
    """`migration/` の記録を無ければ置く。違う中身が既にあれば止まる。"""
    sha256 = hashlib.sha256(data).hexdigest()
    if key not in existing:
        created = store.put_new(key, io.BytesIO(data), size=len(data), sha256=sha256)
        if created:
            return
    if store.head_sha256(key) != sha256:
        raise StoreError(f"{key} に違う中身の記録が既にある（一覧を作り直す）")


@dataclass(slots=True)
class UploadResult:
    """上げ込みの結果（行ごとの種類と数）。"""

    statuses: dict[str, str] = field(default_factory=dict)
    uploaded_bytes: int = 0
    seconds: float = 0.0

    def counts(self) -> dict[str, int]:
        return {
            name: sum(1 for s in self.statuses.values() if s == name) for name in UPLOAD_STATUSES
        }

    @property
    def complete(self) -> bool:
        return all(status in ("uploaded", "present") for status in self.statuses.values())


def _line(out: TextIO, status: str, entry: Entry, note: str = "") -> None:
    suffix = f"\t{note}" if note else ""
    out.write(f"{status}\t{entry.area}\t{entry.key}\t{entry.size}{suffix}\n")
    out.flush()


def upload(
    inventory: Inventory,
    root: Path,
    store: MigrationStore,
    *,
    facts: RouteFacts,
    out: TextIO,
    clock: Clock = time.monotonic,
) -> UploadResult:
    """一覧の順に上げる。何も消さない。保存先に届かなければ `StoreError` で止まる。

    置き先が振り分けの規則と食い違えば `RouteMismatch`、まとまりの手元が一覧と違えば
    `InventoryError` で止まる（保存先を呼ぶ前と、各行を上げる直前に確かめる）。
    """
    check_routes(inventory, facts)
    check_local(inventory, root)
    started = clock()
    result = UploadResult()
    existing = store.list_many(
        list_prefixes([entry.key for entry in inventory.entries]) + [inventory.migration_prefix]
    )
    _ensure_record(
        store, inventory.migration_prefix + INVENTORY_NAME, inventory.to_bytes(), existing
    )
    broken_groups: set[str] = set()
    current = facts
    current_group: str | None = None
    try:
        for entry in inventory.entries:
            group = group_of(entry.path)
            if group != current_group and group is not None and group.startswith("runs/"):
                # run のまとまりに入るごとに、最終検証の run の見分けを読み直す（そのまとまりで
                # 最初に判定する物の直前に走査する。D37 §6.4 の A）
                current = facts.reread_final_runs()
            current_group = group
            status = _upload_one(entry, root, store, current, existing, group in broken_groups, out)
            result.statuses[entry.key] = status
            if status == "uploaded":
                result.uploaded_bytes += entry.size
            if status not in ("uploaded", "present") and group is not None:
                broken_groups.add(group)
    finally:
        result.seconds = clock() - started
    return result


def _upload_one(
    entry: Entry,
    root: Path,
    store: MigrationStore,
    facts: RouteFacts,
    existing: dict[str, int],
    group_broken: bool,
    out: TextIO,
) -> str:
    if group_broken and marker_rank(entry.path) > 0:
        _line(out, "held", entry, "同じまとまりに上げられなかった物がある（完成の印を上げない）")
        return "held"
    if entry.key in existing:
        return _compare_existing(entry, store, out)
    if not entry_route_matches(entry, facts):
        _line(out, "stopped", entry, "置き先が振り分けの規則と違う（上げずに止まる）")
        raise RouteMismatch(
            f"上げる直前の判定で置き先が一覧と違った（ここで止めた。一覧を作り直す）: {entry.path}"
        )
    try:
        require_exact_name(root, entry.path)
    except ClassifyError as exc:
        _line(out, "stopped", entry, "手元の実際の名前と違う（上げずに止まる）")
        raise RouteMismatch(str(exc)) from exc
    path = local_file(root, entry.path)
    try:
        if has_symlink(root, entry.path) or not path.is_file() or path.stat().st_size != entry.size:
            raise LocalChanged(entry.key)
        with path.open("rb") as handle:

            def progress(number: int, count: int) -> None:
                out.write(f"  部分 {number}/{count}\t{entry.key}\n")
                out.flush()

            created = store.put_new(
                entry.key, handle, size=entry.size, sha256=entry.sha256, on_part=progress
            )
    except (LocalChanged, OSError):
        _line(out, "changed", entry, "手元のファイルが一覧と違う（一覧を作り直す）")
        return "changed"
    if not created:
        return _compare_existing(entry, store, out)
    _line(out, "uploaded", entry)
    return "uploaded"


def _compare_existing(entry: Entry, store: MigrationStore, out: TextIO) -> str:
    if store.head_sha256(entry.key) == entry.sha256:
        _line(out, "present", entry)
        return "present"
    _line(out, "conflict", entry, "違う中身の物が既にある（上書きしない）")
    return "conflict"


@dataclass(slots=True)
class VerifyResult:
    """照合の結果。"""

    statuses: dict[str, str] = field(default_factory=dict)
    deletable: list[str] = field(default_factory=list)
    #: 保存先とは合ったが、手元のファイルがいま一覧と違う（無い・リンク・大きさか SHA-256 が違う）。
    local_changed: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        return {
            name: sum(1 for s in self.statuses.values() if s == name) for name in VERIFY_STATUSES
        }

    @property
    def complete(self) -> bool:
        return all(status == "ok" for status in self.statuses.values())


def verify(inventory: Inventory, root: Path, store: MigrationStore, *, out: TextIO) -> VerifyResult:
    """一覧の各行を研究の保存先と照らす。何も書かない・消さない。

    消してよい一覧には、保存先の全部の行が `ok` で、手元に残すものでなく、**手元のファイルが
    いまも一覧と同じ**（大きさと SHA-256 を数え直す）ものだけを入れる。一覧を作った後に手元が
    変わったファイルを消すと、保存先に無い新しい中身を失うため。
    """
    check_names(inventory, root)
    result = VerifyResult()
    existing = store.list_many(list_prefixes([entry.key for entry in inventory.entries]))
    for entry in inventory.entries:
        status = _verify_one(entry, store, existing)
        result.statuses[entry.key] = status
        _line(out, status, entry)
    paths: dict[str, list[Entry]] = {}
    for entry in inventory.entries:
        paths.setdefault(entry.path, []).append(entry)
    for path, rows in sorted(paths.items()):
        if not all(result.statuses[row.key] == "ok" and not row.keep_on_mac for row in rows):
            continue
        if _local_matches(root, rows[0]):
            result.deletable.append(path)
        else:
            result.local_changed.append(path)
            out.write(f"local_changed\t{path}\t手元が一覧と違う（消してよい一覧に入れない）\n")
    return result


def _local_matches(root: Path, entry: Entry) -> bool:
    path = local_file(root, entry.path)
    if has_symlink(root, entry.path) or not path.is_file():
        return False
    try:
        return file_sha256(path) == (entry.size, entry.sha256)
    except OSError:
        return False


def _verify_one(entry: Entry, store: MigrationStore, existing: dict[str, int]) -> str:
    if entry.key not in existing:
        return "missing"
    if existing[entry.key] != entry.size:
        return "size_mismatch"
    if store.head_sha256(entry.key) != entry.sha256:
        return "metadata_mismatch"
    size, sha256 = store.stream_sha256(entry.key)
    if size != entry.size or sha256 != entry.sha256:
        return "content_mismatch"
    return "ok"


def verify_report(inventory: Inventory, result: VerifyResult, *, now: datetime) -> dict[str, Any]:
    """照合の報告（物の名前・種類・数だけ。値や中身は書かない）。"""
    return {
        "schema": REPORT_SCHEMA,
        "checked_at_utc": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "inventory_created_at_utc": inventory.created_at_utc,
        "inventory_sha256": hashlib.sha256(inventory.to_bytes()).hexdigest(),
        "entries": len(inventory.entries),
        "counts": result.counts(),
        "complete": result.complete,
        "statuses": [
            {"key": entry.key, "path": entry.path, "status": result.statuses[entry.key]}
            for entry in inventory.entries
        ],
        "deletable_paths": list(result.deletable),
        "local_changed_paths": list(result.local_changed),
    }


def report_bytes(report: dict[str, Any]) -> bytes:
    return (json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode()


def save_verify_record(
    store: MigrationStore, inventory: Inventory, data: bytes, *, now: datetime
) -> str:
    """照合の報告を `migration/<日時>/verify-<照合の時刻>.json` に置き、物の名前を返す。"""
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    key = f"{inventory.migration_prefix}verify-{stamp}.json"
    existing = store.list(inventory.migration_prefix)
    _ensure_record(store, key, data, existing)
    return key


class _PatternReader(io.RawIOBase):
    """決まったバイト列（擬似乱数の 1 MiB の繰り返し）を `size` バイト出す（価格ではない）。"""

    def __init__(self, size: int) -> None:
        super().__init__()
        self._size = size
        self._offset = 0
        self._block = hashlib.shake_256(b"odyssey-d37-speedtest").digest(_PATTERN_BLOCK)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        view = memoryview(buffer).cast("B")
        remaining = self._size - self._offset
        count = min(len(view), remaining)
        written = 0
        while written < count:
            start = (self._offset + written) % _PATTERN_BLOCK
            step = min(count - written, _PATTERN_BLOCK - start)
            view[written : written + step] = self._block[start : start + step]
            written += step
        self._offset += count
        return count


def _pattern_sha256(size: int) -> str:
    digest = hashlib.sha256()
    reader = _PatternReader(size)
    while chunk := reader.read(PART_SIZE):
        digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class SpeedResult:
    """送り出しの速さ。"""

    key: str
    size: int
    seconds: float

    @property
    def bytes_per_second(self) -> float:
        return self.size / self.seconds if self.seconds > 0 else float("inf")

    def hours_for(self, size: int) -> float:
        rate = self.bytes_per_second
        return size / rate / 3600 if rate > 0 else float("inf")


def speedtest_key(now: datetime) -> str:
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"migration/{stamp}/{SPEEDTEST_NAME}"


def speedtest(
    store: MigrationStore,
    *,
    size: int,
    now: datetime,
    out: TextIO,
    clock: Clock = time.monotonic,
) -> SpeedResult:
    """人工のバイト列を `migration/<日時>/speedtest.bin` に上げ、かかった時間を測る（消さない）。"""
    key = speedtest_key(now)
    sha256 = _pattern_sha256(size)

    def progress(number: int, count: int) -> None:
        out.write(f"  部分 {number}/{count}\n")
        out.flush()

    started = clock()
    created = store.put_new(
        key, io.BufferedReader(_PatternReader(size)), size=size, sha256=sha256, on_part=progress
    )
    seconds = clock() - started
    if not created:
        raise StoreError(f"{key} が既にある（時刻を変えて実行し直す）")
    return SpeedResult(key=key, size=size, seconds=seconds)
