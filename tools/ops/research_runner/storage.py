"""研究が使うディスクの量の目安と、1 日 1 回の測定（D70 §3.2 の 6・§3.3、仮決定 6）。

Voyager Research Engine の本体（`runner.py` の `_storage_notices`）が使う部品だけを置く。

- **設定**: `configs/runner/storage.yaml`（`origin/main` の時点）。ファイルが無ければ測らない。形が
  違えば `ToolFailure`（知らせを出さず、1 歩のログに残る。研究は止めない）。
- **測る物**: 研究全体（リポジトリのフォルダの全部）、残している run の詳細（`runs/<run_id>/` の
  うち、進行中のカードの版だけが使う物を除く）、版のディレクトリの数。
- **大きさ**: ディスクの上で使っている量（`st_blocks`。`du` と同じ）。ファイルシステムの圧縮の後の
  値で、内蔵 SSD の空きに効く量に合わせる。リンクの先は数えず、ハードリンクは 1 回だけ数える。
- **測れない**: 読めないフォルダがある・`runs/` がリンクのときは、小さい値を返さずに `None`。数えて
  いる間に消えたファイルは飛ばす。

ファイルの名前と大きさだけを見る。中身・成績・判定の値は読まない。
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Collection, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from tools.ops.hypothesis_cards.repo import RepoView, ToolFailure
from tools.ops.research_runner.disk import is_run_id
from tools.ops.research_runner.state import write_json

__all__ = [
    "STORAGE_PATH",
    "StorageLimits",
    "StorageUsage",
    "allocated_bytes",
    "load_usage",
    "measure",
    "save_usage",
    "storage_limits",
]

STORAGE_PATH: Final = "configs/runner/storage.yaml"
_KEYS: Final = ("total_gb", "run_details_gb", "version_dirs")
_VERSION_DIR: Final = re.compile(r"v[1-9][0-9]*")
#: `st_blocks` の 1 つの大きさ（POSIX の慣習。macOS・Linux とも 512 バイト）。
_BLOCK: Final = 512


@dataclass(frozen=True, slots=True)
class StorageLimits:
    """目安（大きさはバイト）。"""

    total: int
    run_details: int
    version_dirs: int


@dataclass(frozen=True, slots=True)
class StorageUsage:
    """ある日（日本時間）に測った値。測れなかった項目は `None`。"""

    day: str
    total: int | None
    run_details: int | None
    version_dirs: int | None


def storage_limits(view: RepoView) -> StorageLimits | None:
    """`configs/runner/storage.yaml` の目安（無ければ `None`）。形が違えば `ToolFailure`。"""
    raw = view.read(STORAGE_PATH)
    if raw is None:
        return None
    try:
        data = load_yaml_mapping(Path(STORAGE_PATH), text=raw.decode("utf-8"))
    except (ConfigError, UnicodeDecodeError) as exc:
        raise ToolFailure(f"{STORAGE_PATH} を読めない: {exc}") from exc
    if set(data) != {"schema_version", *_KEYS} or data["schema_version"] != 1:
        raise ToolFailure(f"{STORAGE_PATH} の項目が違う")
    values: list[int] = []
    for key in _KEYS:
        value = data[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ToolFailure(f"{STORAGE_PATH} の {key} が 1 以上の整数でない")
        values.append(value)
    total, details, versions = values
    return StorageLimits(total * 1000**3, details * 1000**3, versions)


def _tree(path: Path) -> Iterator[os.stat_result]:
    """`path` とその下の全部の `lstat`（リンクの先はたどらない）。途中で消えた物は飛ばし、読めない
    物は `OSError` のまま上げる。"""
    try:
        info = path.lstat()
        yield info
        if not stat.S_ISDIR(info.st_mode):
            return
        names = os.listdir(path)
    except (FileNotFoundError, NotADirectoryError):
        return
    for name in names:
        yield from _tree(path / name)


def allocated_bytes(path: Path) -> int:
    """`path` の下がディスクの上で使っている量。読めない物があれば `OSError`。"""
    total = 0
    linked: set[tuple[int, int]] = set()
    for info in _tree(path):
        if info.st_nlink > 1 and not stat.S_ISDIR(info.st_mode):
            key = (info.st_dev, info.st_ino)
            if key in linked:
                continue
            linked.add(key)
        total += info.st_blocks * _BLOCK
    return total


def _children(path: Path) -> list[Path]:
    """フォルダの直下（無ければ空）。リンクなら `OSError`（先にある物を数え落とさない）。"""
    if path.is_symlink():
        raise OSError(f"リンクなので数えられない: {path.name}")
    return [path / name for name in sorted(os.listdir(path))] if path.exists() else []


def _run_details(runs: Path, active: Collection[str]) -> int:
    return sum(
        allocated_bytes(child)
        for child in _children(runs)
        if is_run_id(child.name) and child.name not in active
    )


def _version_dirs(runs: Path) -> int:
    _children(runs)  # `runs/` がリンクなら数えない
    return sum(
        1
        for experiment in _children(runs / "experiments")
        if experiment.is_dir() and not experiment.is_symlink()
        for child in _children(experiment)
        if _VERSION_DIR.fullmatch(child.name) and child.is_dir()
    )


def measure(repo: Path, *, day: str, active: Collection[str] | None) -> StorageUsage:
    """研究が使う量を測る。`active` は進行中のカードの版だけが使う run の識別子（分からなければ
    `None`。残している run の詳細は測れない）。"""
    runs = repo / "runs"
    total: int | None = None
    details: int | None = None
    versions: int | None = None
    try:
        _children(runs)  # `runs/` がリンクなら、研究全体も測れない
        total = allocated_bytes(repo)
    except OSError:
        pass
    if active is not None:
        try:
            details = _run_details(runs, active)
        except OSError:
            pass
    try:
        versions = _version_dirs(runs)
    except OSError:
        pass
    return StorageUsage(day, total, details, versions)


def load_usage(path: Path) -> StorageUsage | None:
    """最後に測った値（無い・読めない・形が違うなら `None`。測り直す）。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        usage = StorageUsage(**data)
    except (OSError, ValueError, TypeError):
        return None
    values = (usage.total, usage.run_details, usage.version_dirs)
    good = all(value is None or type(value) is int for value in values)
    return usage if good and isinstance(usage.day, str) else None


def save_usage(path: Path, usage: StorageUsage) -> None:
    write_json(path, asdict(usage))
