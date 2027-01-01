"""イメージへの写しと、SHA-256 の照合（D71 第3.12節の 5、D71-9 = A）。元のファイルは変えない。

イメージの中の物の一覧（名前・大きさ・SHA-256）は、イメージの中の `odyssey_sealed_image.json` に
置く。一覧は、写した後にイメージの中のファイルを読み直して作る。

一覧には、**初回に写した物**（引っ越しの前の Mac の元）と、その後に新しく受け入れて足した物の区別も
残す。初回の終わりは、引っ越した先で `link` が全部のリンクを張り終え、イメージの外に実体が 1 つも
残っていないときに書く。それより前に写した物は、何回に分けて写しても、全部初回の物である。初回の物
には、消す命令の文も出さない（D71 第7.1節: 今の Mac の元を消すことは決めていない）。
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any, Final

from tools.ops.sealed_image.places import (
    IGNORED_NAMES,
    SealedImageError,
    Unit,
    checked_name,
    local_path,
    unit_for,
)

__all__ = [
    "RECORD_FILE",
    "FileEntry",
    "ImageRecord",
    "copy_units",
    "file_sha256",
    "files_under",
    "finish_initial",
    "inside",
    "load_record",
    "unit_files",
    "verify_image",
]

#: イメージの中の一覧のファイル。
RECORD_FILE: Final = "odyssey_sealed_image.json"
_SCHEMA: Final = "odyssey.sealed_image.v1"
#: 写しかけのファイルの名前の終わり（写し終わると無くなる。残っていれば次の回に書き直す）。
_PARTIAL: Final = ".odyssey-partial"
_CHUNK: Final = 1024 * 1024

Say = Callable[[str], None]


@dataclass(frozen=True, slots=True, order=True)
class FileEntry:
    """ファイル 1 つの名前（`data/…`・`home/…`）・大きさ・SHA-256。"""

    name: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class ImageRecord:
    """イメージの中の一覧。"""

    units: tuple[Unit, ...]
    files: tuple[FileEntry, ...]
    #: 初回の写しが終わったか（`finish_initial`）。
    initial_done: bool = False
    #: 初回の写しが終わった後に足したまとまりの名前。ここに無い物は、全部初回の物として扱う。
    later: frozenset[str] = frozenset()

    def files_of(self, unit: Unit) -> tuple[FileEntry, ...]:
        return tuple(item for item in self.files if _belongs(item.name, unit))

    def arrived_later(self, name: str) -> bool:
        """初回の写しが終わった後に足したまとまりか（見分けられなければ `False`）。"""
        return self.initial_done and name in self.later

    def payload(self) -> dict[str, Any]:
        return {
            "schema": _SCHEMA,
            "initial_done": self.initial_done,
            "later": sorted(self.later),
            "units": [
                {
                    "name": unit.name,
                    "folder": unit.folder,
                    "linked": unit.linked,
                    "reason": unit.reason,
                }
                for unit in self.units
            ],
            "files": [
                {"name": item.name, "size": item.size, "sha256": item.sha256} for item in self.files
            ],
        }


def _belongs(name: str, unit: Unit) -> bool:
    return name.startswith(f"{unit.name}/") if unit.folder else name == unit.name


def inside(mount: Path, name: str) -> Path:
    """イメージの中の場所。"""
    return mount.joinpath(*checked_name(name).parts)


def file_sha256(path: Path) -> tuple[int, str]:
    """ファイルの大きさと SHA-256（バイト列を数えるだけ。中身を解釈しない）。"""
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def files_under(path: Path) -> list[PurePosixPath]:
    """フォルダの下のファイル（相対の名前。リンクやほかの種類の物があれば止める）。"""
    found: list[PurePosixPath] = []

    def failed(error: OSError) -> None:
        raise SealedImageError(f"フォルダを読めない: {error.filename}: {error.strerror}") from error

    for current, folders, names in os.walk(path, onerror=failed, followlinks=False):
        here = Path(current)
        for name in (*folders, *names):
            item = here / name
            if item.is_symlink() or not (item.is_dir() or item.is_file()):
                raise SealedImageError(f"リンクか、ファイルでない物がある: {item}")
        found.extend(
            PurePosixPath((here / name).relative_to(path).as_posix())
            for name in names
            if name not in IGNORED_NAMES
        )
    return sorted(found)


def unit_files(root: Path, unit: Unit) -> dict[str, Path]:
    """まとまりの中のファイル（名前 → `root` の下の実際の場所）。"""
    if not unit.folder:
        if root.is_symlink() or not root.is_file():
            raise SealedImageError(f"ファイルでない: {root}")
        return {unit.name: root}
    return {f"{unit.name}/{item}": root / item for item in files_under(root)}


def _copy_file(source: Path, target: Path) -> tuple[int, str]:
    """1 つ写し、元を読みながら計算した大きさと SHA-256 を返す（ある物は上書きしない）。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + _PARTIAL)
    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as reader, partial.open("wb") as writer:
        while chunk := reader.read(_CHUNK):
            digest.update(chunk)
            size += len(chunk)
            writer.write(chunk)
        writer.flush()
        os.fsync(writer.fileno())
    if os.path.lexists(target):
        raise SealedImageError(f"写している間に、同じ名前の物ができた: {target}")
    partial.rename(target)
    return size, digest.hexdigest()


def copy_units(
    units: Sequence[Unit], *, mount: Path, repo: Path, home: Path, say: Say
) -> ImageRecord:
    """まとまりを写して照合し、イメージの中の一覧を書き直す（元は消さない・変えない）。

    もうイメージにある物は、SHA-256 が元と同じなら飛ばし、違えば上書きせずに止める。
    """
    old = load_record(mount)
    for unit in units:
        source = local_path(unit.name, repo=repo, home=home)
        copied = 0
        files = unit_files(source, unit)
        for name, path in files.items():
            target = inside(mount, name)
            if os.path.lexists(target):
                if target.is_symlink() or not target.is_file():
                    raise SealedImageError(f"イメージの中の物がファイルでない: {target}")
                wanted = file_sha256(path)
            else:
                wanted = _copy_file(path, target)
                copied += 1
            if file_sha256(target) != wanted:
                raise SealedImageError(f"写した物の SHA-256 が元と合わない: {name}")
        say(f"照合した: {unit.name}（{len(files)} ファイル。うち今回写した物 {copied}）")
    record = _rebuild(
        {unit.name: unit for unit in (*(old.units if old else ()), *units)}, mount, old
    )
    if old is not None:
        now = set(record.files)
        changed = [item.name for item in old.files if item not in now]
        if changed:
            raise SealedImageError(
                f"イメージの中の物が、前の一覧から変わっている（{len(changed)} 件。"
                f"例: {changed[0]}）。一覧は書き直していない"
            )
    _save(record, mount)
    return record


def _rebuild(units: dict[str, Unit], mount: Path, old: ImageRecord | None) -> ImageRecord:
    """イメージの中の全部のファイルから、一覧を作り直す（ほかのまとまりの中のまとまりは除く）。

    `old` は前の一覧。初回の写しが終わった後に足したまとまりでも、前の一覧にあったファイルを
    1 つでも含むなら（フォルダのまとめ方が変わったときなど）、初回の物として扱う。
    """
    files: list[FileEntry] = []
    for top in ("data", "home"):
        root = mount / top
        if not root.is_dir():
            continue
        for item in files_under(root):
            name = f"{top}/{item}"
            if name.endswith(_PARTIAL):
                raise SealedImageError(f"写しかけのファイルが残っている: {name}")
            if not any(_belongs(name, unit) for unit in units.values()):
                # 元が手元に無い物（S3 から下ろした物）は、名前からまとまりを決める。
                unit = unit_for(name)
                units[unit.name] = unit
            files.append(FileEntry(name, *file_sha256(mount / top / item)))
    kept = [
        unit
        for unit in units.values()
        if not any(_belongs(unit.name, other) for other in units.values() if other.folder)
    ]
    later: frozenset[str] = frozenset()
    if old is not None and old.initial_done:
        later = frozenset(
            unit.name for unit in kept if unit.name in old.later or not old.files_of(unit)
        )
    return ImageRecord(
        units=tuple(sorted(kept)),
        files=tuple(sorted(files)),
        initial_done=old is not None and old.initial_done,
        later=later,
    )


def finish_initial(record: ImageRecord, mount: Path) -> None:
    """初回の写しが終わったことを、一覧に書く（書いた後に足す物からが、「後から足した物」になる）。"""
    _save(replace(record, initial_done=True), mount)


def _save(record: ImageRecord, mount: Path) -> None:
    path = mount / RECORD_FILE
    temporary = mount / (RECORD_FILE + _PARTIAL)
    text = json.dumps(record.payload(), ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def load_record(mount: Path) -> ImageRecord | None:
    """イメージの中の一覧（まだ無ければ `None`。形が違えば止める）。"""
    path = mount / RECORD_FILE
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload["schema"] != _SCHEMA:
            raise ValueError("schema")
        units = tuple(
            Unit(
                str(checked_name(item["name"])),
                folder=bool(item["folder"]),
                linked=bool(item["linked"]),
                reason=str(item["reason"]),
            )
            for item in payload["units"]
        )
        files = tuple(
            FileEntry(str(checked_name(item["name"])), int(item["size"]), str(item["sha256"]))
            for item in payload["files"]
        )
        initial_done = payload["initial_done"]
        later = frozenset(payload["later"])
        if not isinstance(initial_done, bool) or not later <= {unit.name for unit in units}:
            raise ValueError("initial_done, later")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SealedImageError(
            f"イメージの中の一覧を読めない（{type(error).__name__}）: {path}"
        ) from error
    return ImageRecord(units=units, files=files, initial_done=initial_done, later=later)


def verify_image(mount: Path) -> ImageRecord:
    """イメージの中の全部のファイルを読み直し、一覧と比べる（違えば止める）。"""
    record = load_record(mount)
    if record is None:
        raise SealedImageError("イメージの中に一覧が無い（copy をまだ実行していない）")
    now = _rebuild({unit.name: unit for unit in record.units}, mount, record)
    before, after = set(record.files), set(now.files)
    if before != after:
        names = sorted({item.name for item in before ^ after})
        raise SealedImageError(
            f"イメージの中の物が一覧と合わない（{len(names)} 件。例: {names[0]}）"
        )
    return record
