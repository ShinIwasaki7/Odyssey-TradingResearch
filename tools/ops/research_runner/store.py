"""版のディレクトリ（`runs/experiments/<実験>/v<版>/`）などの、手元のファイルの読み口。

リポジトリのルートディレクトリからの相対の名前（`/` で区切る）で、普通のファイルを読む
（`LocalStore`・`VersionDir`）。書く・消す操作は持たない。

研究の保存先（S3）を読み書きする実装と、カードごとに保存先を選ぶ仕組みは、研究の計算と記録を Mac
1 台にまとめたので消した（D71 §3.11.5。前の決まりは D37 §5.3）。
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from tools.ops.hypothesis_cards.repo import ToolFailure

__all__ = ["LocalStore", "StoreUnavailable", "VersionDir", "check_key", "version_prefix"]


class StoreUnavailable(ToolFailure):
    """物を読めない（物が無いのとは分ける）。Voyager Research Engine はツールの失敗として扱う。"""


def check_key(key: str) -> str:
    """物の名前の形を確かめる（空・絶対・`..`・空の区切りを断る）。"""
    if not key or key.startswith("/") or key.endswith("/"):
        raise ValueError(f"物の名前の形が違う: {key!r}")
    parts = key.split("/")
    if any(part in {"", ".", ".."} for part in parts) or "\\" in key:
        raise ValueError(f"物の名前の形が違う: {key!r}")
    return key


def version_prefix(experiment: str, version: int) -> str:
    """版のディレクトリの名前（リポジトリのルートディレクトリからの相対。D01 §10.3）。"""
    return check_key(f"runs/experiments/{experiment}/v{version}")


@dataclass(frozen=True, slots=True)
class LocalStore:
    """手元のディレクトリ（`root` はリポジトリのルートディレクトリ）。

    リンクは辿らない（一覧はリンクを飛ばす。読む物そのものがリンクなら `StoreUnavailable`）。
    """

    root: Path

    def read(self, key: str) -> bytes | None:
        """物の中身。無ければ `None`。読めなければ `StoreUnavailable`。"""
        path = self.root / check_key(key)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise StoreUnavailable(f"{key}: {type(exc).__name__}") from exc
        if stat.S_ISLNK(info.st_mode):
            raise StoreUnavailable(f"{key}: リンク")
        if not stat.S_ISREG(info.st_mode):
            return None
        try:
            return path.read_bytes()
        except OSError as exc:
            raise StoreUnavailable(f"{key}: {type(exc).__name__}") from exc

    def version_dir(self, experiment: str, version: int) -> VersionDir:
        return VersionDir(self, version_prefix(experiment, version))

    def at_path(self, path: Path) -> VersionDir:
        """状態に残したパス（`card.run["version_dir"]`）の版のディレクトリ。ルートディレクトリの
        外のパス（テストなど）は、そのパスをルートディレクトリにして扱う。"""
        try:
            relative = path.relative_to(self.root).as_posix()
        except ValueError:
            return VersionDir(LocalStore(path), "")
        return VersionDir(self, relative)


@dataclass(frozen=True, slots=True)
class VersionDir:
    """版のディレクトリ 1 つ（`prefix` は `runs/experiments/<実験>/v<版>`）。

    名前はこの版のディレクトリからの相対（`launch.json`・`search/ledger_execution.json` など）。
    """

    store: LocalStore
    prefix: str

    @property
    def path(self) -> Path:
        return self.store.root / self.prefix if self.prefix else self.store.root

    def key(self, name: str) -> str:
        return f"{self.prefix}/{check_key(name)}" if self.prefix else check_key(name)

    def read(self, name: str) -> bytes | None:
        return self.store.read(self.key(name))

    def list(self) -> tuple[str, ...]:
        """版のディレクトリの下の普通のファイルの名前（名前の順。リンクは辿らず、飛ばす）。"""
        base = self.path
        try:
            if not stat.S_ISDIR(os.lstat(base).st_mode):
                return ()
        except FileNotFoundError:
            return ()
        except OSError as exc:
            raise StoreUnavailable(f"{self.prefix}: {type(exc).__name__}") from exc
        found: list[str] = []
        for current, dirs, files in os.walk(base, followlinks=False):
            dirs[:] = sorted(name for name in dirs if not os.path.islink(Path(current) / name))
            for name in files:
                path = Path(current) / name
                try:
                    entry = os.lstat(path)
                except OSError:
                    continue
                if stat.S_ISREG(entry.st_mode):
                    found.append(path.relative_to(base).as_posix())
        return tuple(sorted(found))
