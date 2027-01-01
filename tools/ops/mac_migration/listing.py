"""写す前と後の一覧（名前・大きさ・SHA-256）と、その比べ（D70 第5節の 3、D71 の仮決定 12）。

名前は、2 つの基点（`repo` = リポジトリ、`home` = ホームフォルダ）からの相対で持つ。Mac Studio では
どちらも同じ場所にする（仮決定 10）が、一覧は絶対パスに頼らない。
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

__all__ = [
    "AFTER",
    "BEFORE",
    "HOME",
    "REPO",
    "Comparison",
    "Digest",
    "Found",
    "ListingError",
    "Roots",
    "compare",
    "file_digest",
    "linked",
    "load",
    "save",
    "walk",
]

REPO: Final = "repo"
HOME: Final = "home"
BEFORE: Final = "before"
AFTER: Final = "after"
SCHEMA: Final = "odyssey-mac-migration/1"
_CHUNK: Final = 8 * 1024**2

#: 一覧の鍵（基点と、そこからの相対の名前）。
Key = tuple[str, str]


class ListingError(ValueError):
    """一覧のファイルの誤りと、読めない・途中で変わったファイル。"""


@dataclass(frozen=True, slots=True)
class Roots:
    repo: Path
    home: Path

    def path(self, root: str, name: str) -> Path:
        parts = name.split("/")
        if root not in (REPO, HOME) or any(part in ("", ".", "..") for part in parts):
            raise ListingError(f"一覧の名前として扱えない: {root}:{name!r}")
        return (self.repo if root == REPO else self.home).joinpath(*parts)


@dataclass(frozen=True, slots=True)
class Found:
    """フォルダを調べて見つけた物 1 つ。`size` は中身の長さ、`disk` はディスクの上で使っている量
    （ファイルシステムの圧縮の後）。"""

    name: str
    kind: Literal["file", "link", "special"]
    size: int = 0
    disk: int = 0


@dataclass(frozen=True, slots=True)
class Digest:
    size: int
    sha256: str


def walk(base: Path, name: str, *, prune: Iterable[str] = ()) -> Iterator[Found]:
    """`base/name` の下の全部のファイルとリンク（名前は `base` からの相対）。リンクはたどらない。

    `prune` は、中に入らないフォルダの名前（`base` からの相対）。読めないフォルダは `OSError`
    （飛ばすと「無い」と区別できないため）。
    """
    top = base / name
    if not os.path.lexists(top):
        return
    yield from _walk(top, name, frozenset(prune))


def _walk(path: Path, name: str, prune: frozenset[str]) -> Iterator[Found]:
    if name in prune:
        return
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        yield Found(name, "link")
    elif stat.S_ISREG(info.st_mode):
        yield Found(name, "file", info.st_size, info.st_blocks * 512)
    elif stat.S_ISDIR(info.st_mode):
        for child in sorted(os.listdir(path)):
            yield from _walk(path / child, f"{name}/{child}", prune)
    else:
        yield Found(name, "special")


def linked(base: Path, name: str) -> Path | None:
    """`base` から `name` までの途中か末尾の、最初のシンボリックリンク（無ければ `None`）。"""
    current = base
    for part in name.split("/"):
        current = current / part
        if current.is_symlink():
            return current
    return None


def file_digest(path: Path) -> Digest:
    """大きさと SHA-256。読んでいる間に変わったら `ListingError`。"""
    hasher = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        before = os.fstat(handle.fileno())
        while chunk := handle.read(_CHUNK):
            hasher.update(chunk)
            size += len(chunk)
        after = os.fstat(handle.fileno())
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or (
        size != after.st_size
    ):
        raise ListingError(f"読んでいる間に変わった: {path}")
    return Digest(size, hasher.hexdigest())


def save(path: Path, side: str, entries: Mapping[Key, Digest], extra: Mapping[str, Any]) -> None:
    """一覧を書く（同じ名前があれば失敗。前の一覧を上書きしない）。"""
    payload = {
        "schema": SCHEMA,
        "side": side,
        **extra,
        "entries": [
            {"root": root, "path": name, "size": item.size, "sha256": item.sha256}
            for (root, name), item in sorted(entries.items())
        ],
    }
    with path.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=1)
        handle.write("\n")


def load(path: Path, side: str) -> tuple[dict[Key, Digest], dict[str, Any]]:
    """一覧を読む。形の違い・同じ名前の行の重なりは `ListingError`。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload["schema"] != SCHEMA or payload["side"] != side:
            raise ListingError(f"{side} の一覧でない: {path}")
        entries: dict[Key, Digest] = {}
        for item in payload["entries"]:
            key = (str(item["root"]), str(item["path"]))
            if key in entries:
                raise ListingError(f"同じ名前の行が 2 つある: {key[1]}")
            entries[key] = Digest(int(item["size"]), str(item["sha256"]))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, ListingError):
            raise
        raise ListingError(f"一覧を読めない: {path}（{type(exc).__name__}）") from exc
    return entries, payload


@dataclass(frozen=True, slots=True)
class Comparison:
    """写す前の一覧に対する、写した後の一覧の違い。"""

    same: int
    missing: Sequence[Key]
    different: Sequence[Key]

    @property
    def ok(self) -> bool:
        return self.same > 0 and not self.missing and not self.different


def compare(before: Mapping[Key, Digest], after: Mapping[Key, Digest]) -> Comparison:
    missing = sorted(key for key in before if key not in after)
    different = sorted(key for key in before if key in after and before[key] != after[key])
    return Comparison(len(before) - len(missing) - len(different), missing, different)
