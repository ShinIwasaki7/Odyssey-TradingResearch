"""リポジトリの中のパスを、イメージの中を指すシンボリックリンクにする（D71 第3.12節の 3・4）。

**ツールは、元のファイルを消さない**（ADR-0051 第2項の 4 が引き継ぐ、D37 第6.2節の 6「人間が名前で
消す（道具は消さない）」のとおり）。

- `make_links`: 元の場所に何も無い所にだけ、リンクを張る。
- `originals_to_remove`・`removal_commands`: 新しく受け入れて写した物の元を、その場で写しと比べ
  直し、人間が自分で実行する、消す命令の文を作る。初回に写した物と、承認の前の幅の表の版には作らない。
- `link_problem`: 今あるリンクが、イメージの中の正しい場所を指しているか。
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from shlex import quote

from tools.ops.sealed_image.copying import (
    FileEntry,
    ImageRecord,
    file_sha256,
    inside,
    unit_files,
)
from tools.ops.sealed_image.places import (
    SealedImageError,
    Unit,
    checked_name,
    local_path,
)

__all__ = [
    "LinkResult",
    "Originals",
    "link_problem",
    "make_links",
    "originals_to_remove",
    "removal_commands",
]


def _require_target(mount: Path, unit: Unit) -> Path:
    """リンクの先（イメージの中の、リンクでないフォルダ。違えば止める）。"""
    target = inside(mount, unit.name)
    if not target.is_dir() or target.resolve() != mount.resolve().joinpath(*Path(unit.name).parts):
        raise SealedImageError(f"リンクの先が、イメージの中のフォルダでない: {target}")
    return target


def link_problem(place: Path, mount: Path, name: str) -> str | None:
    """`place` が、イメージの中の `name` を指すリンクか（違えば理由。先の有無は見ない）。"""
    if not place.is_symlink():
        return "リンクでない"
    if Path(os.readlink(place)) != inside(mount, name):
        return "イメージの中の、同じ名前の場所を指していない"
    return None


@dataclass(frozen=True, slots=True)
class LinkResult:
    """リンクを張った結果。"""

    made: tuple[str, ...]
    present: tuple[str, ...]
    #: 張らずに残した物と、次にすること。
    left: tuple[tuple[str, str], ...]


def make_links(
    record: ImageRecord,
    *,
    mount: Path,
    repo: Path,
    home: Path,
    committed: Callable[[Path, str], bytes | None],
) -> LinkResult:
    """元の場所に何も無い物にだけ、リンクを張る（何も消さない）。

    実体が残っている物と、承認の前の幅の表の版は、張らずに残して、次にすることを返す。ほかの場所を
    指すリンク・途中のフォルダのリンクが 1 つでもあれば、何も張らずに止める。
    """
    wanted: list[tuple[str, Path, Path]] = []
    present: list[str] = []
    left: list[tuple[str, str]] = []
    problems: list[str] = []
    for unit in record.units:
        if not unit.linked:
            continue
        target = _require_target(mount, unit)
        place = local_path(unit.name, repo=repo, home=home)
        base = home if unit.name.startswith("home/") else repo
        if linked := _linked_parent(place, base):
            problems.append(f"{unit.name}: 途中のフォルダがリンク（{linked}）")
        elif place.is_symlink():
            problem = link_problem(place, mount, unit.name)
            if problem is None:
                present.append(unit.name)
            else:
                problems.append(f"{unit.name}: {problem}")
        elif (record.arrived_later(unit.name) or not os.path.lexists(place)) and (
            spread := _spread_problem(unit, repo, committed)
        ):
            left.append((unit.name, spread))
        elif os.path.lexists(place):
            left.append((unit.name, _what_to_do(record, unit)))
        else:
            wanted.append((unit.name, place, target))
    if problems:
        raise SealedImageError("リンクを張れない（何も変えていない）:\n  " + "\n  ".join(problems))
    for _name, place, target in wanted:
        place.parent.mkdir(parents=True, exist_ok=True)
        place.symlink_to(target, target_is_directory=True)
    return LinkResult(
        made=tuple(name for name, _place, _target in wanted),
        present=tuple(present),
        left=tuple(left),
    )


def _what_to_do(record: ImageRecord, unit: Unit) -> str:
    """元の場所に実体が残っている物の、次にすること。"""
    if record.arrived_later(unit.name):
        return (
            f"実体がある。removal-commands --unit {unit.name} で写しと比べ直し、出た命令で人間が"
            "消してから、もう一度 link を実行する"
        )
    return (
        "実体がある。初回に写した物なので、ツールは消す命令も出さない。引っ越しの前の Mac では、"
        "このままにする（元を消すことは、D71 では決めていない）。引っ越し先に残った空のフォルダなど"
        "は、人間が中を見て手で消してから、もう一度 link を実行する"
    )


def _linked_parent(place: Path, base: Path) -> Path | None:
    current = base
    for part in place.relative_to(base).parts[:-1]:
        current = current / part
        if current.is_symlink():
            return current
    return None


def _original(unit: Unit, *, mount: Path, repo: Path, home: Path) -> Path:
    """人間が消してよい元の場所（イメージの外にある、実体のフォルダ。違えば止める）。

    途中のフォルダがイメージの中を指すリンクだと、元と写しが同じ物になる。照合は通るので、消すと
    ただ 1 つの写しが消える。途中のリンクと、解いた先がイメージの中にある場所を、どちらも断る。
    """
    place = local_path(unit.name, repo=repo, home=home)
    base = home if unit.name.startswith("home/") else repo
    if linked := _linked_parent(place, base):
        raise SealedImageError(f"元の途中のフォルダがリンク: {linked}")
    if place.is_symlink() or not place.is_dir():
        raise SealedImageError(
            f"元が、実体のフォルダでない: {place}\n"
            "もう消し終えた物なら、--unit から外して、もう一度実行する"
        )
    if place.resolve().is_relative_to(mount.resolve()):
        raise SealedImageError(f"元が、イメージの中にある: {place}")
    return place


def _spread_problem(
    unit: Unit, repo: Path, committed: Callable[[Path, str], bytes | None]
) -> str | None:
    """幅の表の版の封印の部分なら、その版が承認済みか（違えば理由。D71 第7.4節の 90）。

    承認のときの検査は、封印の部分のフォルダがリンクだと断る。承認の前にリンクへ置き換えると、承認
    できなくなる。承認は、今のコミットに入っている版の記録で見る。
    """
    parts = checked_name(unit.name).parts
    if parts[:2] != ("data", "spread_tables"):
        return None
    name = "/".join((*parts[:3], "manifest.json"))
    data = committed(repo, name)
    try:
        if data is None or (repo / name).read_bytes() != data:
            raise ValueError("not committed")
        manifest = json.loads(data)
        approval = manifest["approval"]
        written = (manifest["id"], approval["by"], approval["at_utc"])
        approved = written[0] == parts[2] and all(
            isinstance(item, str) and item.strip() for item in written
        )
    except (OSError, ValueError, KeyError, TypeError):
        approved = False
    if approved:
        return None
    return "幅の表の版が承認済みと確かめられない。承認の記録をコミットしてから、もう一度実行する"


@dataclass(frozen=True, slots=True)
class Originals:
    """人間が消してよい元（イメージの中の写しと、今 SHA-256 が同じと確かめた物だけ）。"""

    places: tuple[Path, ...]
    files: tuple[FileEntry, ...]


def originals_to_remove(
    names: Sequence[str],
    record: ImageRecord,
    *,
    mount: Path,
    repo: Path,
    home: Path,
    committed: Callable[[Path, str], bytes | None],
) -> Originals:
    """人間が名前で指したまとまりの元と、イメージの中の写しを比べ直す（何も消さない）。

    元と写しのファイルを両方読み直し、どちらも一覧の SHA-256 と同じであることを確かめる。
    元にだけあるファイルが 1 つでもあれば止める。元のファイルが写しより少ないのは、消す途中で
    止まった場合なので通す（フォルダごと消し終えた物は断る。指す名前から外す）。
    初回に写した物（引っ越しの前の Mac の元）と、承認済みと確かめられない幅の表の版は断る。
    """
    known = {unit.name: unit for unit in record.units}
    places: list[Path] = []
    files: list[FileEntry] = []
    for name in dict.fromkeys(names):
        unit = known.get(name)
        if unit is None:
            raise SealedImageError(f"イメージの一覧に無い（先に copy を実行する）: {name}")
        if not unit.linked:
            raise SealedImageError(f"リンクにしない物には、消す命令を出さない: {name}")
        if not record.arrived_later(name):
            raise SealedImageError(
                "初回に写した物（引っ越しの前の Mac の元）か、そうでないと見分けられない物には、"
                f"消す命令を出さない: {name}"
            )
        if spread := _spread_problem(unit, repo, committed):
            raise SealedImageError(f"{spread}: {name}")
        _require_target(mount, unit)
        place = _original(unit, mount=mount, repo=repo, home=home)
        recorded = {item.name: item for item in record.files_of(unit)}
        for file, path in unit_files(place, unit).items():
            entry = recorded.get(file)
            if entry is None:
                raise SealedImageError(f"イメージに無いファイルが元にある: {file}")
            _require_same(entry, path, inside(mount, file))
            files.append(entry)
        places.append(place)
    return Originals(places=tuple(places), files=tuple(sorted(files)))


def removal_commands(originals: Originals) -> list[str]:
    """人間が自分で実行する、消す命令の文（指した物ごとに 1 つ。ツールは実行しない）。"""
    return [f"rm -r {quote(str(place))}" for place in originals.places]


def _require_same(entry: FileEntry, source: Path, copy: Path) -> None:
    """元と写しが、別々のファイルで、どちらも一覧と同じか（違えば止める）。"""
    if source.samefile(copy):
        raise SealedImageError(f"元と写しが同じファイル: {entry.name}")
    wanted = (entry.size, entry.sha256)
    if file_sha256(copy) != wanted:
        raise SealedImageError(f"イメージの中の物が一覧と合わない: {entry.name}")
    if file_sha256(source) != wanted:
        raise SealedImageError(f"元がイメージの中の物と合わない: {entry.name}")
