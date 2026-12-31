"""保存先のパスと、途中で止まっても半端なファイルを残さない書き込み（D29 §3.2・§3.8.3）。"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "SOURCE_FILE_NAME",
    "Layout",
    "json_bytes",
    "publish_dir",
    "write_atomic",
    "write_once",
]

#: 原ファイルの写しの名前（D29 §3.2）。人間が保存したファイルの名前によらない。
SOURCE_FILE_NAME = "Tokyo-mt4-and-mt5swaps.csv"


@dataclass(frozen=True, slots=True)
class Layout:
    """保存先（D29 §3.2、仮置き 9・38【決定】）。`repo` はリポジトリのルートディレクトリ、
    `data_root` は `data`。"""

    repo: Path
    data_root: Path

    def raw_copy(self, fetch_date: str) -> Path:
        return self.data_root / "raw" / "oanda_swap" / fetch_date / SOURCE_FILE_NAME

    def fetch_manifest(self, fetch_date: str) -> Path:
        return self.repo / "docs" / "data" / f"oanda_swap_fetch_{fetch_date}" / "manifest.json"

    def tables(self) -> Path:
        return self.data_root / "swap_tables"

    def version_dir(self, version_id: str) -> Path:
        return self.tables() / version_id

    def failed_dir(self, source_sha256: str, rules_key: str) -> Path:
        """検査で止まった回の報告の保存先。原ファイルと規則（規則とカレンダーの中身）の組ごと。"""
        return self.tables() / "_failed" / source_sha256 / rules_key

    def measure_dir(self, source_sha256: str, rules_key: str) -> Path:
        """「測るだけ」の回の保存先。原ファイルと規則の組ごと。"""
        return self.tables() / "_measure" / source_sha256 / rules_key

    def relative(self, path: Path) -> str:
        """リポジトリのルートディレクトリからの相対パス（記録に書く形）。ルートディレクトリの外なら絶対パス。"""
        try:
            return path.resolve().relative_to(self.repo.resolve()).as_posix()
        except ValueError:
            return path.resolve().as_posix()


def json_bytes(payload: Any) -> bytes:
    """記録の JSON のバイト列（キーの順を整える）。"""
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def write_atomic(path: Path, data: bytes) -> None:
    """一時ファイルに書いてから名前を変える（途中で止まっても半端なファイルを残さない）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        temp.write_bytes(data)
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def write_once(path: Path, data: bytes) -> None:
    """一度書いたら変えない書き込み。同じ中身なら何もしない。違う中身があれば `FileExistsError`。"""
    if path.exists():
        if path.read_bytes() != data:
            raise FileExistsError(str(path))
        return
    write_atomic(path, data)


def publish_dir(staging: Path, final: Path) -> None:
    """組み立てたディレクトリを最終の名前に移す。既にあれば失敗（上書きしない）。"""
    if final.exists():
        shutil.rmtree(staging, ignore_errors=True)
        raise FileExistsError(str(final))
    final.parent.mkdir(parents=True, exist_ok=True)
    os.rename(staging, final)
