"""移すものの一覧（D37 §6.2 の手順 2）。手元だけで作り、AWS を呼ばない。

一覧は、移すファイルごとに、置き先（研究の場所か `sealed/` か。`classify.py`）・研究の保存先の物の
名前・大きさ・SHA-256 を持つ。SHA-256 はファイルのバイト列をそのまま数えるだけで、中身を解釈しない
（人間の決定: 中身を解釈しない写しと照合は「読む」に当たらない。D37 §6.3 の ADR との整合）。

並び（上げる順）: 完成の印になるファイルを、同じまとまりの最後に置く（D37 §5.2 の手順 7 と同じ
考え方。途中で止まっても、印の無いまとまりは「無い」と読まれる）。

- `runs/<run_id>/` のまとまり: `eval/<評価の識別子>/evaluation.json` を、その後に
  `runs/<run_id>/manifest.json` を最後に。
- `data/snapshots/<id>/`・`data/swap_tables/<id>/`・`data/spread_tables/<id>/` のまとまり
  （`<id>` は 16 進 64 文字）: 直下の `manifest.json` を最後に。

まとまりは丸ごと移す（D37 §6.4 の 7・B）: 下見（plan）で、まとまりの一部だけの指定と、移さない物
（シンボリックリンクなど）を含むまとまりは、一覧を作らずに止める。上げる前にも、まとまりの手元の
ファイルの集まりが一覧と同じかを確かめる（`check_local`）。幅の表の版の補正の値だけは、移さない物として
まとまりに残してよい（`classify.left_in_group`。D37 §6.5.1）。

名前の一致: 指定した名前（`plan`）と一覧の名前（上げる前・照合の前・各ファイルを上げる直前）が、
手元の実際の名前と一字ずつ同じでなければ止まる（`classify.require_exact_name`）。

置き先の整合（D37 §6.4 の A）: 一覧を読むとき（`load_inventory` に事実を渡したとき）と上げる前に、
各ファイルの置き先を振り分けの規則（`classify.classify` の 1 か所）で判定し直し、一覧と食い違えば
止める（`RouteMismatch`）。

手元に残すもの（`keep_on_mac`）: 版管理のファイル（消すと worktree が変わる）と、
研究期間の snapshot・スワップの版の研究の場所への物（決定 16・仮置き 31。
Mac の段 2・固定のコマンドが読む）。照合の報告は、これらを「消してよい一覧」に入れない。
**ツールは手元のファイルを消さない。**
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any, Final

from tools.cloud.migration.classify import (
    RESEARCH,
    RUN_SIDE_DIRS,
    SEALED,
    SPREAD_CORRECTION_RULE,
    ClassifyError,
    RouteFacts,
    Skip,
    classify,
    has_symlink,
    left_in_group,
    local_file,
    require_exact_name,
    validate_relative,
)

__all__ = [
    "SCHEMA",
    "Entry",
    "Inventory",
    "InventoryError",
    "RouteMismatch",
    "Skipped",
    "build_inventory",
    "check_local",
    "check_names",
    "check_routes",
    "entry_route_matches",
    "file_sha256",
    "group_of",
    "load_inventory",
    "marker_rank",
    "save_inventory",
]

#: 一覧の書式の名前。
SCHEMA: Final = "odyssey.d37.migration.inventory.v1"
_CHUNK: Final = 8 * 1024 * 1024
_KEEP_RESEARCH_PREFIXES: Final = ("data/snapshots/", "data/swap_tables/", "data/spread_tables/")
_HEX64_LENGTH: Final = 64
_HEX: Final = frozenset("0123456789abcdef")


class InventoryError(Exception):
    """一覧を作れない・読めない（何も上げない）。"""


class RouteMismatch(InventoryError):
    """一覧の置き先が、振り分けの規則で判定し直した置き先と違う（上げずに止まる）。"""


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


def _is_hex64(text: str) -> bool:
    return len(text) == _HEX64_LENGTH and set(text) <= _HEX


def group_of(path: str) -> str | None:
    """完成の印を最後に置くまとまり（`runs/<run_id>/`・snapshot・スワップの版・幅の表の版）か
    `None`。"""
    parts = path.split("/")
    if len(parts) >= 3 and parts[0] == "runs" and parts[1] not in RUN_SIDE_DIRS:
        return f"runs/{parts[1]}/"
    if (
        len(parts) >= 4
        and parts[0] == "data"
        and parts[1] in ("snapshots", "swap_tables", "spread_tables")
        and _is_hex64(parts[2])
    ):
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
    _exact_name(root, name)
    group = group_of(name)
    if group is not None and name + "/" != group:
        raise InventoryError(
            f"まとまりの一部だけは指定できない（まとまり {group} ごと指定する）: {name}"
        )
    path = local_file(root, name)
    if has_symlink(root, name):
        raise InventoryError(f"途中か末尾にシンボリックリンクがあるものは指定できない: {name}")
    if not path.exists():
        raise InventoryError(f"手元に無い: {name}")
    real_root = Path(root).resolve()
    if not path.resolve().is_relative_to(real_root):
        raise InventoryError(f"リポジトリの外を指すもの・シンボリックリンクは指定できない: {name}")
    return name


def _exact_name(
    root: Path, name: str, listing: Callable[[Path], Collection[str]] = os.listdir
) -> None:
    try:
        require_exact_name(root, name, listing=listing)
    except ClassifyError as exc:
        raise InventoryError(str(exc)) from exc


def check_names(inventory: Inventory, root: Path) -> None:
    """一覧の全部の名前が、手元の実際の名前と一字ずつ同じか（手元に無い物は見ない）。"""

    @cache
    def listing(folder: Path) -> frozenset[str]:
        return frozenset(os.listdir(folder))

    for path in sorted({entry.path for entry in inventory.entries}):
        _exact_name(root, path, listing)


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
    facts: RouteFacts,
    now: datetime,
) -> Inventory:
    """`sources`（`data/`・`runs/` の下の相対の名前）の下のファイルの一覧を作る。何も消さない。

    まとまりの一部だけの指定と、移さない物を含むまとまりは `InventoryError`（D37 §6.4 の 7・B）。
    """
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
                routes = classify(rel, facts=facts)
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
    _refuse_incomplete_groups({path for path, _k, _a, _r in pending}, skipped)
    created = now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return Inventory(
        created_at_utc=created,
        sources=tuple(names),
        entries=tuple(sorted(entries, key=_order)),
        skipped=tuple(sorted(skipped, key=lambda item: item.path)),
    )


def _refuse_incomplete_groups(paths: set[str], skipped: Sequence[Skipped]) -> None:
    """移す物と移さない物が同じまとまりに混じれば止める（完成の印を付けない。7・B）。"""
    groups = {group for group in map(group_of, paths) if group is not None}
    mixed = sorted(
        item.path
        for item in skipped
        if group_of(item.path) in groups
        and not (item.rule == SPREAD_CORRECTION_RULE and left_in_group(item.path))
    )
    if mixed:
        raise InventoryError(
            f"移さない物（{len(mixed)} 件。例: {mixed[0]}）を含むまとまりがある（完成の印を"
            "付けられないので一覧を作らない。リンクなどを除いてから作り直す）"
        )


def entry_route_matches(entry: Entry, facts: RouteFacts) -> bool:
    """1 行の置き先が、振り分けの規則でいま判定し直した置き先の 1 つと同じか。"""
    try:
        routes = classify(entry.path, facts=facts)
    except ClassifyError:
        return False
    if isinstance(routes, Skip):
        return False
    return any(
        (route.area, route.key, route.rule) == (entry.area, entry.key, entry.rule)
        for route in routes
    )


def check_routes(inventory: Inventory, facts: RouteFacts) -> None:
    """各ファイルの置き先の集まりが、振り分けの規則で判定し直したものと同じか（A）。

    違えば `RouteMismatch`。最終検証の run の識別子が読めないなどの判定の誤りは `InventoryError`。
    """
    rows: dict[str, set[tuple[str, str, str]]] = {}
    for entry in inventory.entries:
        rows.setdefault(entry.path, set()).add((entry.area, entry.key, entry.rule))
    for path, listed in rows.items():
        try:
            routes = classify(path, facts=facts)
        except ClassifyError as exc:
            raise InventoryError(f"置き先を判定し直せない（上げない）: {path}: {exc}") from exc
        expected = (
            set()
            if isinstance(routes, Skip)
            else {(route.area, route.key, route.rule) for route in routes}
        )
        if listed != expected:
            raise RouteMismatch(
                f"一覧の置き先が振り分けの規則と違う（上げない。一覧を作り直す）: {path}"
            )


def check_local(inventory: Inventory, root: Path) -> None:
    """まとまりごとに、手元のファイルの集まりが一覧と同じか（上げる前。7・B）。

    一覧に無いファイル・一覧にあって手元に無いファイル・リンク・実際と違う綴りの名前があれば
    `InventoryError`。
    """
    check_names(inventory, root)
    listed: dict[str, set[str]] = {}
    for entry in inventory.entries:
        group = group_of(entry.path)
        if group is not None:
            listed.setdefault(group, set()).add(entry.path)
    for group, paths in sorted(listed.items()):
        name = group.rstrip("/")
        if has_symlink(root, name) or not local_file(root, name).is_dir():
            raise InventoryError(f"まとまりが手元に無いかリンク（上げない）: {group}")
        local: set[str] = set()
        for rel, is_link in _walk(root, name):
            if is_link:
                raise InventoryError(f"まとまりの中に移さない物がある（上げない）: {rel}")
            if not left_in_group(rel):
                local.add(rel)
        if local != paths:
            raise InventoryError(
                f"まとまりの手元のファイルが一覧と違う（上げない。一覧を作り直す）: {group}"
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


def load_inventory(path: Path, *, facts: RouteFacts | None) -> Inventory:
    """一覧のファイルを読み、形を確かめる。

    `facts` を渡すと、各ファイルの置き先を振り分けの規則で判定し直して整合を確かめる（A）。
    `None` は形だけを確かめる（送り出しの速さの見積りの量を読むときだけ。上げ込み・照合には
    必ず事実を渡す）。
    """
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
    if facts is not None:
        check_routes(inventory, facts)
    return inventory
