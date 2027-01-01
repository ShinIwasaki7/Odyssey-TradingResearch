"""研究が使うディスクの量の目安と、1 日 1 回の測定（D70 §3.2 の 6・§3.3、仮決定 6）。

Voyager Research Engine の本体（`runner.py` の `_storage_notices`）が使う部品だけを置く。

- **設定**: `configs/runner/storage.yaml`（`origin/main` の時点）。ファイルが無ければ測らない。形が
  違えば `ToolFailure`（本体が、測らずに知らせの issue に 1 行書く。研究は止めない。仮決定 26）。
- **測る物**: 研究全体（リポジトリのフォルダの全部）、残している run の詳細（`runs/<run_id>/` の
  うち、進行中のカードの版だけが使う物を除く）、版のディレクトリの数。
- **大きさ**: ディスクの上で使っている量（`st_blocks`。`du` と同じ）。ファイルシステムの圧縮の後の
  値で、内蔵 SSD の空きに効く量に合わせる。リンクの先は数えず、ハードリンクは 1 回だけ数える。
- **測れない**: 読めないフォルダがある・`runs/` がリンクのときは、小さい値を返さずに `None`。数えて
  いる間に消えたファイルは飛ばす。
- **時間の上限**（仮決定 27）: 測るのは 1 歩の中なので、設定の `measure_seconds` を超えたらやめる。
  終わらなかった項目は `None` で、名前を `timed_out` に残す。早く終わる順（版の数 → run の詳細 →
  研究全体）に測る。

ファイルの名前と大きさだけを見る。中身・成績・判定の値は読まない。
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
from collections.abc import Callable, Collection, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from tools.ops.hypothesis_cards.repo import ToolFailure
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
_KEYS: Final = ("total_gb", "run_details_gb", "version_dirs", "measure_seconds")
_VERSION_DIR: Final = re.compile(r"v[1-9][0-9]*")
#: `st_blocks` の 1 つの大きさ（POSIX の慣習。macOS・Linux とも 512 バイト）。
_BLOCK: Final = 512
#: 設定の値の上の端（書き誤りの大きすぎる値を断る）。
_MAX: Final = 1_000_000_000


@dataclass(frozen=True, slots=True)
class StorageLimits:
    """目安（大きさはバイト）と、測る時間の上限（秒）。"""

    total: int
    run_details: int
    version_dirs: int
    measure_seconds: int


@dataclass(frozen=True, slots=True)
class StorageUsage:
    """ある日（日本時間）に測った値。測れなかった項目は `None`。時間の上限で測れなかった項目は、
    名前を `timed_out` にも持つ。"""

    day: str
    total: int | None
    run_details: int | None
    version_dirs: int | None
    timed_out: tuple[str, ...] = ()


class _TimeUp(Exception):
    """測る時間の上限を超えた。"""


def storage_limits(raw: bytes) -> StorageLimits:
    """`configs/runner/storage.yaml` の中身の目安。形が違えば `ToolFailure`。"""
    try:
        data = load_yaml_mapping(Path(STORAGE_PATH), text=raw.decode("utf-8"))
    except (ConfigError, ValueError, TypeError, RecursionError) as exc:
        # 実在しない日付・長すぎる整数・深すぎる入れ子は、YAML の誤りとは別の型で返る。
        raise ToolFailure(f"{STORAGE_PATH} を読めない: {exc}") from exc
    version = data["schema_version"]
    if set(data) != {"schema_version", *_KEYS} or type(version) is not int or version != 1:
        raise ToolFailure(f"{STORAGE_PATH} の項目が違う")
    values: list[int] = []
    for key in _KEYS:
        value = data[key]
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= _MAX:
            raise ToolFailure(f"{STORAGE_PATH} の {key} が 1〜{_MAX:,} の整数でない")
        values.append(value)
    total, details, versions, seconds = values
    return StorageLimits(total * 1000**3, details * 1000**3, versions, seconds)


def _no_limit() -> None:
    """時間の上限を見ない。"""


def _tree(path: Path, check: Callable[[], None]) -> Iterator[os.stat_result]:
    """`path` とその下の全部の `lstat`（リンクの先はたどらない）。途中で消えた物は飛ばし、読めない
    物は `OSError` のまま上げる。1 つごとに時間の上限（`check`）を見る。"""
    left = [path]
    while left:
        check()
        current = left.pop()
        try:
            info = current.lstat()
            names = os.listdir(current) if stat.S_ISDIR(info.st_mode) else []
        except (FileNotFoundError, NotADirectoryError):
            continue
        yield info
        left += [current / name for name in names]


def allocated_bytes(path: Path, check: Callable[[], None] = _no_limit) -> int:
    """`path` の下がディスクの上で使っている量。読めない物があれば `OSError`。"""
    total = 0
    linked: set[tuple[int, int]] = set()
    for info in _tree(path, check):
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


def _run_details(runs: Path, active: Collection[str], check: Callable[[], None]) -> int:
    return sum(
        allocated_bytes(child, check)
        for child in _children(runs)
        if is_run_id(child.name) and child.name not in active
    )


def _version_dirs(runs: Path, check: Callable[[], None]) -> int:
    _children(runs)  # `runs/` がリンクなら数えない
    count = 0
    for experiment in _children(runs / "experiments"):
        check()
        if experiment.is_symlink() or not experiment.is_dir():
            continue
        for child in _children(experiment):
            check()
            count += _VERSION_DIR.fullmatch(child.name) is not None and child.is_dir()
    return count


def _total(repo: Path, check: Callable[[], None]) -> int:
    _children(repo / "runs")  # `runs/` がリンクなら、研究全体も測れない
    return allocated_bytes(repo, check)


def measure(
    repo: Path,
    *,
    day: str,
    active: Collection[str] | None,
    limit_seconds: float,
    clock: Callable[[], float] = time.monotonic,
) -> StorageUsage:
    """研究が使う量を測る。`active` は進行中のカードの版だけが使う run の識別子（分からなければ
    `None`。残している run の詳細は測れない）。全部の項目を合わせて `limit_seconds` を超えたら
    やめる。"""
    runs = repo / "runs"
    deadline = clock() + limit_seconds
    late: list[str] = []

    def check() -> None:
        if clock() > deadline:
            raise _TimeUp

    def one(name: str, count: Callable[[], int]) -> int | None:
        try:
            check()
            return count()
        except _TimeUp:
            late.append(name)
        except OSError:
            pass
        return None

    versions = one("version_dirs", lambda: _version_dirs(runs, check))
    details = (
        None if active is None else one("run_details", lambda: _run_details(runs, active, check))
    )
    total = one("total", lambda: _total(repo, check))
    return StorageUsage(day, total, details, versions, tuple(late))


def load_usage(path: Path) -> StorageUsage | None:
    """最後に測った値（無い・読めない・形が違うなら `None`。測り直す）。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        late = data.pop("timed_out")
        usage = StorageUsage(**data, timed_out=tuple(str(name) for name in late))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None
    values = (usage.total, usage.run_details, usage.version_dirs)
    good = all(value is None or (type(value) is int and 0 <= value < 2**63) for value in values)
    return usage if good and isinstance(usage.day, str) else None


def save_usage(path: Path, usage: StorageUsage) -> None:
    write_json(path, asdict(usage))
