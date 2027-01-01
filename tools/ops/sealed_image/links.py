"""リポジトリの中のパスを、イメージの中を指すシンボリックリンクにする（D71 第3.12節の 3・4）。

- `make_links`: 元の場所に何も無いときに、リンクを張る（引っ越しの後）。何も消さない。
- `removal_list`・`replace_with_link`: 新しく受け入れた封印の物の元を消して、リンクに置き換える。
  **消すのは、照合が一致し、人間が一覧を見て承認の入力をした後だけ**（ADR-0051 第2項の 4、D71
  第3.12節の 4）。初回に写した物と、承認の前の幅の表の版には使えない。
- `link_problem`: 今あるリンクが、イメージの中の正しい場所を指しているか。
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from tools.ops.sealed_image.copying import (
    FileEntry,
    ImageRecord,
    file_sha256,
    inside,
    unit_files,
)
from tools.ops.sealed_image.places import (
    IGNORED_NAMES,
    SealedImageError,
    Unit,
    checked_name,
    local_path,
)

__all__ = ["RemovalList", "link_problem", "make_links", "removal_list", "replace_with_link"]

#: 承認の入力で打つ文字数（一覧のハッシュ値の先頭）。
_APPROVAL_LENGTH: Final = 12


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


def make_links(
    units: Sequence[Unit], *, mount: Path, repo: Path, home: Path
) -> tuple[list[str], list[str]]:
    """リンクを張る（張った物, もう張ってあった物）。

    1 つでも張れない物があれば、何も張らずに止める。
    """
    wanted: list[tuple[str, Path, Path]] = []
    present: list[str] = []
    problems: list[str] = []
    for unit in units:
        if not unit.linked:
            continue
        target = _require_target(mount, unit)
        place = local_path(unit.name, repo=repo, home=home)
        base = home if unit.name.startswith("home/") else repo
        if linked := _linked_parent(place, base):
            problems.append(f"{unit.name}: 途中のフォルダがリンク（{linked}）")
        elif not os.path.lexists(place):
            wanted.append((unit.name, place, target))
        elif place.is_symlink():
            problem = link_problem(place, mount, unit.name)
            if problem is None:
                present.append(unit.name)
            else:
                problems.append(f"{unit.name}: {problem}")
        else:
            problems.append(f"{unit.name}: 実体がある（消さない。replace で人間が置き換える）")
    if problems:
        raise SealedImageError("リンクを張れない（何も変えていない）:\n  " + "\n  ".join(problems))
    for _name, place, target in wanted:
        place.parent.mkdir(parents=True, exist_ok=True)
        place.symlink_to(target, target_is_directory=True)
    return [name for name, _place, _target in wanted], present


def _linked_parent(place: Path, base: Path) -> Path | None:
    current = base
    for part in place.relative_to(base).parts[:-1]:
        current = current / part
        if current.is_symlink():
            return current
    return None


def _removable(unit: Unit, *, mount: Path, repo: Path, home: Path) -> Path:
    """消してよい元の場所（イメージの外にある、実体のフォルダ。違えば止める）。

    途中のフォルダがイメージの中を指すリンクだと、元と写しが同じ物になる。照合は通るので、消すと
    ただ 1 つの写しが消える。途中のリンクと、解いた先がイメージの中にある場所を、どちらも断る。
    """
    place = local_path(unit.name, repo=repo, home=home)
    base = home if unit.name.startswith("home/") else repo
    if linked := _linked_parent(place, base):
        raise SealedImageError(f"元の途中のフォルダがリンク（何も消していない）: {linked}")
    if place.is_symlink() or not place.is_dir():
        raise SealedImageError(f"元が、実体のフォルダでない: {place}")
    if place.resolve().is_relative_to(mount.resolve()):
        raise SealedImageError(f"元が、イメージの中にある（何も消していない）: {place}")
    return place


@dataclass(frozen=True, slots=True)
class RemovalList:
    """消してリンクに置き換える元の一覧（イメージの中の物と SHA-256 が同じと確かめた物だけ）。"""

    units: tuple[Unit, ...]
    files: tuple[FileEntry, ...]

    @property
    def approval(self) -> str:
        """承認の入力で打つ文字（一覧が変わると変わるので、前の一覧の文字では通らない）。"""
        text = "".join(f"{item.name}\t{item.size}\t{item.sha256}\n" for item in self.files)
        names = "".join(f"{unit.name}\n" for unit in self.units)
        return hashlib.sha256((names + text).encode("utf-8")).hexdigest()[:_APPROVAL_LENGTH]


def _require_approved_spread(
    unit: Unit, repo: Path, committed: Callable[[Path, str], bytes | None]
) -> None:
    """幅の表の版の封印の部分なら、その版が承認済みか（D71 第7.3節の 90）。

    承認のときの検査は、封印の部分のフォルダがリンクだと断る。承認の前にリンクへ置き換えると、承認
    できなくなる。承認は、今のコミットに入っている版の記録で見る。
    """
    parts = checked_name(unit.name).parts
    if parts[:2] != ("data", "spread_tables"):
        return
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
    if not approved:
        raise SealedImageError(
            "幅の表の版が承認済みと確かめられない（承認の記録をコミットしてから実行する）:"
            f" {unit.name}"
        )


def removal_list(
    names: Sequence[str],
    record: ImageRecord,
    *,
    mount: Path,
    repo: Path,
    home: Path,
    committed: Callable[[Path, str], bytes | None],
) -> RemovalList:
    """人間が名前で指したまとまりの、消す元の一覧を作る（何も消さない）。

    元のファイルとイメージの中のファイルを両方読み直し、どちらも一覧の SHA-256 と同じであることを
    確かめる。元にだけあるファイルが 1 つでもあれば止める。初回に写した物（引っ越しの前の Mac の元）
    と、承認済みと確かめられない幅の表の版は断る。
    """
    known = {unit.name: unit for unit in record.units}
    units: list[Unit] = []
    files: list[FileEntry] = []
    for name in dict.fromkeys(names):
        unit = known.get(name)
        if unit is None:
            raise SealedImageError(f"イメージの一覧に無い（先に copy を実行する）: {name}")
        if not unit.linked:
            raise SealedImageError(f"リンクにしない物は、このツールでは消さない: {name}")
        if not record.initial_done or name not in record.later:
            raise SealedImageError(
                "初回に写した物（引っ越しの前の Mac の元）か、そうでないと見分けられない物は、この"
                f"ツールでは消さない: {name}"
            )
        _require_approved_spread(unit, repo, committed)
        _require_target(mount, unit)
        place = _removable(unit, mount=mount, repo=repo, home=home)
        recorded = {item.name: item for item in record.files_of(unit)}
        for file, path in unit_files(place, unit).items():
            entry = recorded.get(file)
            if entry is None:
                raise SealedImageError(f"イメージに無いファイルが元にある: {file}")
            _require_same(entry, path, inside(mount, file))
            files.append(entry)
        units.append(unit)
    return RemovalList(units=tuple(units), files=tuple(sorted(files)))


def _require_same(entry: FileEntry, source: Path, copy: Path) -> None:
    """元と写しが、別々のファイルで、どちらも一覧と同じか（違えば止める）。"""
    if source.samefile(copy):
        raise SealedImageError(f"元と写しが同じファイル: {entry.name}")
    wanted = (entry.size, entry.sha256)
    if file_sha256(copy) != wanted:
        raise SealedImageError(f"イメージの中の物が一覧と合わない: {entry.name}")
    if file_sha256(source) != wanted:
        raise SealedImageError(f"元がイメージの中の物と合わない: {entry.name}")


def replace_with_link(
    removal: RemovalList,
    *,
    mount: Path,
    repo: Path,
    home: Path,
    ask: Callable[[str], str],
    interactive: bool,
) -> bool:
    """人間の承認の入力の後に、元を消してリンクに置き換える。

    承認が無ければ、何も消さずに `False`。端末からの入力でなければ受け付けない（誤操作の歯止め。
    端末を持たせて起動したプログラムは通るので、人間だけが承認できることの保証ではない）。1 つずつ、
    消す直前にもう一度 SHA-256 を照合する。途中で止まったら、残りは消さない。同じ命令をもう一度
    実行すると、残りの一覧を出して続きから行う。
    """
    if not interactive:
        raise SealedImageError("承認の入力は、人間が端末で行う（端末でないので、何も消していない）")
    typed = ask("上の元を消してリンクに置き換えるなら、一覧の最後の行の承認の文字を打つ: ")
    if typed.strip() != removal.approval:
        return False
    for unit in removal.units:  # 1 つでも消せない物があれば、どれも消さない
        _removable(unit, mount=mount, repo=repo, home=home)
    for unit in removal.units:
        target = _require_target(mount, unit)
        place = _removable(unit, mount=mount, repo=repo, home=home)
        listed = {
            item.name: item for item in removal.files if item.name.startswith(f"{unit.name}/")
        }
        present = unit_files(place, unit)
        if set(present) != set(listed):
            raise SealedImageError(f"一覧を見せた後に、元のファイルが変わった: {unit.name}")
        for name, path in present.items():
            _require_same(listed[name], path, inside(mount, name))
            path.unlink()
        _remove_empty(place)
        place.symlink_to(target, target_is_directory=True)
    return True


def _remove_empty(folder: Path) -> None:
    """空になったフォルダを消す（macOS の表示の記録だけは一緒に消す。ほかの物があれば失敗する）。"""
    for current, _folders, names in os.walk(folder, topdown=False, followlinks=False):
        here = Path(current)
        for name in names:
            if name in IGNORED_NAMES:
                (here / name).unlink()
        here.rmdir()
