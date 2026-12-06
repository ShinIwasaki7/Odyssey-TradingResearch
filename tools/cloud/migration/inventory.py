"""移すものの一覧（D37 §6.2 の手順 2）。手元だけで作り、AWS を呼ばない。

一覧は、移すファイルごとに、置き先（研究の場所か `sealed/` か。`classify.py`）・研究の置き場の物の
名前・大きさ・SHA-256 を持つ。SHA-256 はファイルのバイト列をそのまま数えるだけで、中身を解釈しない
（人間の決定: 中身を解釈しない写しと照合は「読む」に当たらない。D37 §6.3 の ADR との整合）。

並び（上げる順）: 完成の印になるファイルを、同じまとまりの最後に置く（D37 §5.2 の手順 7 と同じ
考え方。途中で止まっても、印の無いまとまりは「無い」と読まれる）。

- `runs/<run_id>/` のまとまり: `eval/<評価の識別子>/evaluation.json` を、その後に
  `runs/<run_id>/manifest.json` を最後に。
- `data/snapshots/<id>/`・`data/swap_tables/<id>/` のまとまり: 直下の `manifest.json` を最後に。

手元に残すもの（`keep_on_mac`）: 版管理のファイル（消すと作業木が変わる）と、研究期間の snapshot・
スワップの版の研究の場所への物（決定 16・仮置き 31。Mac の段 2・固定のコマンドが読む）。照合の
報告は、これらを「消してよい一覧」に入れない。**道具は手元のファイルを消さない。**
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from tools.cloud.migration.classify import (
    RESEARCH,
    SEALED,
    ClassifyError,
    Skip,
    SwapTableReader,
    classify,
    has_symlink,
    local_file,
    validate_relative,
)

__all__ = [
    "SCHEMA",
    "Entry",
    "Inventory",
    "InventoryError",
    "Skipped",
    "build_inventory",
    "file_sha256",
    "group_of",
    "load_inventory",
    "marker_rank",
    "save_inventory",
]

#: 一覧の書式の名前。
SCHEMA: Final = "odyssey.d37.migration.inventory.v1"
_CHUNK: Final = 8 * 1024 * 1024
_KEEP_RESEARCH_PREFIXES: Final = ("data/snapshots/", "data/swap_tables/")
_RUN_SIDE_DIRS: Final = frozenset({"experiments", "reproductions", "runner"})


class InventoryError(Exception):
    """一覧を作れない・読めない（何も上げない）。"""


@dataclass(frozen=True, slots=True)
class Entry:
    """一覧の 1 行（1 つのファイルの 1 つの置き先）。"""

    path: str
    key: str
    area: str
    rule: str
    size: int
    sha256: str
    keep_on_mac: bool

    def payload(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "key": self.key,
            "area": self.area,
            "rule": self.rule,
            "size": self.size,
            "sha256": self.sha256,
            "keep_on_mac": self.keep_on_mac,
        }


@dataclass(frozen=True, slots=True)
class Skipped:
    """移さないファイル（理由つき）。"""

    path: str
    rule: str
    reason: str

    def payload(self) -> dict[str, Any]:
        return {"path": self.path, "rule": self.rule, "reason": self.reason}


@dataclass(frozen=True, slots=True)
class Inventory:
    """移すものの一覧。"""

    created_at_utc: str
    sources: tuple[str, ...]
    entries: tuple[Entry, ...]
    skipped: tuple[Skipped, ...]

    @property
    def stamp(self) -> str:
        """`migration/<日時>/` の日時（作った時刻。UTC）。"""
        moment = datetime.fromisoformat(self.created_at_utc.replace("Z", "+00:00"))
        return moment.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")

    @property
    def migration_prefix(self) -> str:
        return f"migration/{self.stamp}/"

    def total_bytes(self) -> int:
        return sum(entry.size for entry in self.entries)

    def payload(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "created_at_utc": self.created_at_utc,
            "sources": list(self.sources),
            "entries": [entry.payload() for entry in self.entries],
            "skipped": [item.payload() for item in self.skipped],
        }

    def to_bytes(self) -> bytes:
        text = json.dumps(self.payload(), ensure_ascii=False, indent=1, sort_keys=True)
        return (text + "\n").encode("utf-8")


def file_sha256(path: Path) -> tuple[int, str]:
    """ファイルの大きさと SHA-256（バイト列を数えるだけ。中身を解釈しない）。"""
    digest = hashlib.sha256()
    size = 0
    with Path(path).open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def group_of(path: str) -> str | None:
    """完成の印を最後に置くまとまり（`runs/<run_id>/`・snapshot・スワップの版）か `None`。"""
    parts = path.split("/")
    if len(parts) >= 3 and parts[0] == "runs" and parts[1] not in _RUN_SIDE_DIRS:
        return f"runs/{parts[1]}/"
    if len(parts) >= 4 and parts[0] == "data" and parts[1] in ("snapshots", "swap_tables"):
        return f"data/{parts[1]}/{parts[2]}/"
    return None


def marker_rank(path: str) -> int:
    """まとまりの中の順（0 = ふつう、1 = 評価の印、2 = まとまりの印）。"""
    group = group_of(path)
    if group is None:
        return 0
    rest = path[len(group) :].split("/")
    if rest == ["manifest.json"]:
        return 2
    if group.startswith("runs/") and len(rest) == 3 and rest[0] == "eval":
        return 1 if rest[2] == "evaluation.json" else 0
    return 0


def _order(entry: Entry) -> tuple[str, int, str, int]:
    group = group_of(entry.path)
    return (
        group if group is not None else entry.path,
        marker_rank(entry.path),
        entry.path,
        0 if entry.area == RESEARCH else 1,
    )


def _normalize_source(root: Path, source: str) -> str:
    name = source.strip().rstrip("/")
    if name.startswith("./"):
        name = name[2:]
    try:
        validate_relative(name)
    except ClassifyError as exc:
        raise InventoryError(str(exc)) from exc
    if name.split("/")[0] not in ("data", "runs"):
        raise InventoryError(f"data/ か runs/ の下だけを指定できる: {source!r}")
    path = local_file(root, name)
    if has_symlink(root, name):
        raise InventoryError(f"途中か末尾にシンボリックリンクがあるものは指定できない: {name}")
    if not path.exists():
        raise InventoryError(f"手元に無い: {name}")
    real_root = Path(root).resolve()
    if not path.resolve().is_relative_to(real_root):
        raise InventoryError(f"リポジトリの外を指すもの・シンボリックリンクは指定できない: {name}")
    return name


def _walk_failed(error: OSError) -> None:
    """走査できないディレクトリがあれば一覧を作らない（黙って飛ばすと中のファイルが一覧から消える）。"""
    where = error.filename if error.filename is not None else "?"
    raise InventoryError(
        f"ディレクトリを走査できない（一覧を作らない）: {where}: {error.strerror or error}"
    ) from error


def _walk(root: Path, name: str) -> Iterable[tuple[str, bool]]:
    """`name` の下のファイルを名前の順に（相対の名前, シンボリックリンクか）で出す。

    走査できないディレクトリ（権限・I/O の誤り）があれば `InventoryError` で止める。
    `os.walk` は既定でその誤りを無視するので、`onerror` で必ず止める。
    """
    path = local_file(root, name)
    if path.is_file():
        yield name, False
        return
    for current, dirs, files in os.walk(path, onerror=_walk_failed, followlinks=False):
        base = Path(current)
        relative_base = base.relative_to(root).as_posix()
        kept_dirs: list[str] = []
        for directory in sorted(dirs):
            if (base / directory).is_symlink():
                yield f"{relative_base}/{directory}", True
            else:
                kept_dirs.append(directory)
        dirs[:] = kept_dirs
        for file in sorted(files):
            full = base / file
            rel = f"{relative_base}/{file}"
            if full.is_symlink():
                yield rel, True
            elif full.is_file():
                yield rel, False
            else:
                yield rel, True


def build_inventory(
    root: Path,
    sources: Sequence[str],
    *,
    tracked: frozenset[str],
    swap_table: SwapTableReader,
    now: datetime,
) -> Inventory:
    """`sources`（`data/`・`runs/` の下の相対の名前）の下のファイルの一覧を作る。何も消さない。"""
    if not sources:
        raise InventoryError("移すものを 1 つ以上指定する")
    names = sorted({_normalize_source(root, source) for source in sources})
    seen: set[str] = set()
    pending: list[tuple[str, str, str, str]] = []  # (path, key, area, rule)
    skipped: list[Skipped] = []
    digests: dict[str, tuple[int, str]] = {}
    for name in names:
        for rel, is_link in _walk(root, name):
            if rel in seen:
                continue
            seen.add(rel)
            if is_link:
                skipped.append(
                    Skipped(rel, "symlink", "シンボリックリンクか特別なファイル（たどらない）")
                )
                continue
            try:
                routes = classify(rel, swap_table=swap_table)
            except ClassifyError as exc:
                raise InventoryError(str(exc)) from exc
            if isinstance(routes, Skip):
                skipped.append(Skipped(rel, routes.rule, routes.reason))
                continue
            try:
                digests[rel] = file_sha256(local_file(root, rel))
            except OSError as exc:
                raise InventoryError(
                    f"ファイルを数えられない（一覧を作らない）: {rel}: {exc.strerror or exc}"
                ) from exc
            for route in routes:
                pending.append((rel, route.key, route.area, route.rule))
    keep = {
        path
        for path, _key, area, _rule in pending
        if path in tracked or (area == RESEARCH and path.startswith(_KEEP_RESEARCH_PREFIXES))
    }
    entries = [
        Entry(
            path=path,
            key=key,
            area=area,
            rule=rule,
            size=digests[path][0],
            sha256=digests[path][1],
            keep_on_mac=path in keep,
        )
        for path, key, area, rule in pending
    ]
    keys = [entry.key for entry in entries]
    if len(set(keys)) != len(keys):
        raise InventoryError("同じ物の名前に 2 つのファイルが当たった（指定を見直す）")
    created = now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return Inventory(
        created_at_utc=created,
        sources=tuple(names),
        entries=tuple(sorted(entries, key=_order)),
        skipped=tuple(sorted(skipped, key=lambda item: item.path)),
    )


def save_inventory(inventory: Inventory, out: Path) -> None:
    """一覧をファイルに書く（既にあれば書かない）。"""
    target = Path(out)
    if target.exists():
        raise InventoryError(f"一覧のファイルが既にある（上書きしない）: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as handle:
        handle.write(inventory.to_bytes())


def _require(mapping: Mapping[str, Any], name: str, kind: type) -> Any:
    value = mapping.get(name)
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise InventoryError(f"一覧の項目 {name!r} の形が違う")
    return value


def load_inventory(path: Path) -> Inventory:
    """一覧のファイルを読み、形を確かめる。"""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InventoryError(f"一覧を読めない: {path}: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
        raise InventoryError(f"一覧の書式が違う: {path}")
    entries: list[Entry] = []
    for raw in _require(payload, "entries", list):
        if not isinstance(raw, dict):
            raise InventoryError("一覧の行の形が違う")
        entry = Entry(
            path=_require(raw, "path", str),
            key=_require(raw, "key", str),
            area=_require(raw, "area", str),
            rule=_require(raw, "rule", str),
            size=_require(raw, "size", int),
            sha256=_require(raw, "sha256", str),
            keep_on_mac=_require(raw, "keep_on_mac", bool),
        )
        if entry.area not in (RESEARCH, SEALED) or len(entry.sha256) != 64 or entry.size < 0:
            raise InventoryError(f"一覧の行の値が違う: {entry.path}")
        try:
            validate_relative(entry.path)
            validate_relative(entry.key)
        except ClassifyError as exc:
            raise InventoryError(str(exc)) from exc
        entries.append(entry)
    skipped = [
        Skipped(
            path=_require(raw, "path", str),
            rule=_require(raw, "rule", str),
            reason=_require(raw, "reason", str),
        )
        for raw in _require(payload, "skipped", list)
        if isinstance(raw, dict)
    ]
    sources = _require(payload, "sources", list)
    inventory = Inventory(
        created_at_utc=_require(payload, "created_at_utc", str),
        sources=tuple(str(item) for item in sources),
        entries=tuple(entries),
        skipped=tuple(skipped),
    )
    try:
        _ = inventory.stamp
    except ValueError as exc:
        raise InventoryError(f"一覧の時刻の形が違う: {exc}") from exc
    if [entry.key for entry in inventory.entries] != [
        entry.key for entry in sorted(inventory.entries, key=_order)
    ]:
        raise InventoryError("一覧の並びが違う（作り直す）")
    if len({entry.key for entry in inventory.entries}) != len(inventory.entries):
        raise InventoryError("一覧に同じ物の名前が 2 回ある")
    return inventory
