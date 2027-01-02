"""幅の表（時間で変わるスプレッドの表）の版を、起動の前に手元で確かめる部品（D37 §6.5.4）。

実験設定が使う版の識別子を読み（`experiment_spread_tables`）、手元の版の記録と値のファイルが
そろって SHA-256 が合うかを見る（`local_table_problem`）。

**値のファイルの中身は解釈しない**（SHA-256 を数えるだけ）。理由の文には識別子・ファイルの名前だけを
書き、値は書かない（D50 の決定 P9）。判定は `tools/cloud/spread_transfer.py` から移した
（D71 §3.11.5）。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from odyssey_fx.marketdata.domain.spread_table import MANIFEST_SCHEMA, TABLE_FILE

__all__ = [
    "MANIFEST_FILE",
    "SpreadTableInvalid",
    "experiment_spread_tables",
    "local_table_problem",
]

#: 版の記録（版管理の中。値を含まない）。
MANIFEST_FILE: Final = "manifest.json"
_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_CHUNK: Final = 1024 * 1024


class SpreadTableInvalid(ValueError):
    """幅の表の版の識別子か記録の形が違う（理由の文に値を書かない）。"""


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and _HEX64.fullmatch(value) is not None


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _table_sha256(version: str, data: bytes) -> str:
    """版の記録に書いてある `table.csv` の SHA-256。"""
    try:
        manifest = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SpreadTableInvalid(f"幅の表の版 {version} の記録を JSON として読めない") from None
    if not isinstance(manifest, dict) or manifest.get("schema") != MANIFEST_SCHEMA:
        raise SpreadTableInvalid(f"幅の表の版 {version} の記録の書式が違う")
    table = manifest.get("table")
    sha = table.get("sha256") if isinstance(table, dict) else None
    if not isinstance(table, dict) or table.get("file") != TABLE_FILE or not _is_hex64(sha):
        raise SpreadTableInvalid(f"幅の表の版 {version} の記録に {TABLE_FILE} の SHA-256 が無い")
    return str(sha)


def local_table_problem(directory: Path) -> str | None:
    """手元の版の記録と値のファイルがそろい、SHA-256 が合うか（起動の前の検査。D37 §6.5.4）。

    足りない点の短い文を返す（合えば `None`）。
    """
    version = directory.name
    try:
        expected = _table_sha256(version, (directory / MANIFEST_FILE).read_bytes())
        if _file_sha256(directory / TABLE_FILE) == expected:
            return None
    except FileNotFoundError:
        return "記録か値のファイルが無い"
    except OSError as exc:
        return f"読めない（{type(exc).__name__}）"
    except SpreadTableInvalid:
        return "記録の形が違う"
    return "値のファイルが記録の SHA-256 と違う"


def experiment_spread_tables(config: Mapping[Any, Any]) -> tuple[str, ...]:
    """実験設定が使う幅の表の版（最上位の `spread_table`。書いていなければ空）。

    書いてあるのに版の識別子が読めなければ `SpreadTableInvalid`（表なしで実行しない）。
    """
    if "spread_table" not in config:
        return ()
    written = config["spread_table"]
    version = written.get("version_id") if isinstance(written, Mapping) else None
    if not _is_hex64(version):
        raise SpreadTableInvalid("実験設定の spread_table の version_id が 16 進 64 文字でない")
    return (str(version),)
