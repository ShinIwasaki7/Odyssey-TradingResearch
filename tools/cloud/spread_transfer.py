"""幅の表の版を AWS に渡してよいかの判定（D37 §6.5.1。規則はここの 1 か所）。

渡してよいのは、研究期間だけの承認済みの版の `manifest.json`（版の記録）と `table.csv`（値の
ファイル）だけ。2024 年以降の部分を持つ後継の版は、Voyager Research Engine・手で 1 本出すツール・
計算機の係のどれも、この判定で断る（移行のツールも使っていた。消した。D71 第3.11.5節）。

**値のファイルの中身は解釈しない**（SHA-256 を数えるだけ）。理由の文には識別子・ファイルの名前だけを
書き、値も、封印の部分の週や通貨の名前も書かない（D50 の決定 P9）。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Final

import yaml

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.marketdata.domain.spread_table import (
    IDENTITY_SCHEMA,
    MANIFEST_SCHEMA,
    SEALED_NOT_INGESTED,
    TABLE_FILE,
    version_id,
)
from tools.cloud.compute_agent.store import file_sha256

__all__ = [
    "CORRECTION_FILE",
    "MANIFEST_FILE",
    "SPREAD_TABLES_PREFIX",
    "TRANSFER_FILES",
    "SpreadTransferRefused",
    "experiment_spread_tables",
    "local_table_problem",
    "pinned_versions",
    "require_local_version",
    "require_transfer_names",
    "transferable_table_sha256",
]

#: 幅の表の版の保存先（リポジトリのルートディレクトリからも、研究の保存先でも同じ名前）。
SPREAD_TABLES_PREFIX: Final = "data/spread_tables/"
#: 版の記録（版管理の中。値を含まない）。
MANIFEST_FILE: Final = "manifest.json"
#: 渡す物の全部。
TRANSFER_FILES: Final = frozenset({MANIFEST_FILE, TABLE_FILE})
#: 補正の値。研究の計算は読まないので渡さない（`tools/survey/spread_table.py` の同じ名前）。
CORRECTION_FILE: Final = "correction.json"
#: 研究ポリシーのファイルの保存先（リポジトリのルートディレクトリから）。
POLICIES_DIRECTORY: Final = Path("configs") / "policies" / "research"

_HEX64: Final = re.compile(r"[0-9a-f]{64}")


class SpreadTransferRefused(ValueError):
    """この幅の表の版は渡せない（理由の文に値を書かない）。"""


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and _HEX64.fullmatch(value) is not None


def _manifest(version: str, data: bytes) -> dict[str, Any]:
    try:
        manifest = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SpreadTransferRefused(f"幅の表の版 {version} の記録を JSON として読めない") from None
    if not isinstance(manifest, dict) or manifest.get("schema") != MANIFEST_SCHEMA:
        raise SpreadTransferRefused(f"幅の表の版 {version} の記録の書式が違う")
    return manifest


def _table_sha256(version: str, manifest: Mapping[str, Any]) -> str:
    table = manifest.get("table")
    sha = table.get("sha256") if isinstance(table, dict) else None
    if not isinstance(table, dict) or table.get("file") != TABLE_FILE or not _is_hex64(sha):
        raise SpreadTransferRefused(f"幅の表の版 {version} の記録に {TABLE_FILE} の SHA-256 が無い")
    return str(sha)


def transferable_table_sha256(version: str, manifest_data: bytes) -> str:
    """版の記録が渡してよい版の物かを確かめ、`table.csv` のあるべき SHA-256 を返す。

    封印の部分の状態は識別の材料に入っているので、識別子を計算し直してから見る（後継の版の記録を
    書き換えても通らない）。外れたら `SpreadTransferRefused`。
    """
    if not _is_hex64(version):
        raise SpreadTransferRefused("幅の表の版の識別子が 16 進 64 文字でない")
    manifest = _manifest(version, manifest_data)
    identity = manifest.get("identity")
    if not isinstance(identity, dict) or identity.get("schema") != IDENTITY_SCHEMA:
        raise SpreadTransferRefused(f"幅の表の版 {version} の記録に識別の材料が無い")
    try:
        computed = version_id(identity)
    except KernelValueError:
        computed = ""
    if manifest.get("id") != version or computed != version:
        raise SpreadTransferRefused(f"幅の表の版 {version} の記録が識別子と合わない")
    if identity.get("sealed_part") != {"status": SEALED_NOT_INGESTED}:
        raise SpreadTransferRefused(
            f"幅の表の版 {version} は 2024 年以降の部分を持つ（AWS に渡さない。D37 §6.5.1）"
        )
    approval = manifest.get("approval")
    if not isinstance(approval, dict) or not all(
        isinstance(approval.get(name), str) and approval[name].strip() for name in ("by", "at_utc")
    ):
        raise SpreadTransferRefused(f"幅の表の版 {version} は承認されていない")
    return _table_sha256(version, manifest)


def require_transfer_names(version: str, names: Iterable[str]) -> None:
    """版のフォルダの物の名前（相対）が、渡す 2 つだけか。違えば `SpreadTransferRefused`。

    余りの名前は数だけを書く（封印の部分の通貨・週を文に出さない）。
    """
    found = set(names)
    missing = sorted(TRANSFER_FILES - found)
    if missing:
        raise SpreadTransferRefused(f"幅の表の版 {version} の {'・'.join(missing)} が無い")
    extra = len(found - TRANSFER_FILES)
    if extra:
        raise SpreadTransferRefused(
            f"幅の表の版 {version} に渡す物でない名前が {extra} 件ある（2024 年以降の部分かも"
            "しれないので扱わない）"
        )


def require_local_version(directory: Path) -> None:
    """手元の版のフォルダ（名前が識別子）が、丸ごと渡してよい版か。

    移行のツールが使った判定。ツールは消したので、今は使う所が無い（D71 §7.9 の 161）。
    """
    version = directory.name
    try:
        entries = list(directory.iterdir())
        if directory.is_symlink() or any(
            item.is_symlink() or not item.is_file() for item in entries
        ):
            raise SpreadTransferRefused(
                f"幅の表の版 {version} の中にフォルダかリンクがある（2024 年以降の部分かもしれない"
                "ので扱わない）"
            )
        require_transfer_names(version, (item.name for item in entries if not _correction(item)))
        expected = transferable_table_sha256(version, (directory / MANIFEST_FILE).read_bytes())
        same = file_sha256(directory / TABLE_FILE) == expected
    except OSError as exc:
        raise SpreadTransferRefused(
            f"幅の表の版 {version} を読めない（{type(exc).__name__}）"
        ) from None
    if not same:
        raise SpreadTransferRefused(f"幅の表の版 {version} の {TABLE_FILE} が記録の SHA-256 と違う")


def _correction(path: Path) -> bool:
    return path.name == CORRECTION_FILE


def local_table_problem(directory: Path) -> str | None:
    """手元の版の記録と値のファイルがそろい、SHA-256 が合うか（Mac の起動の前の検査。§6.5.4）。

    足りない点の短い文を返す（合えば `None`）。渡してよい版かは見ない（Mac の外に出さないため）。
    """
    version = directory.name
    try:
        manifest = _manifest(version, (directory / MANIFEST_FILE).read_bytes())
        if file_sha256(directory / TABLE_FILE) == _table_sha256(version, manifest):
            return None
    except FileNotFoundError:
        return "記録か値のファイルが無い"
    except OSError as exc:
        return f"読めない（{type(exc).__name__}）"
    except SpreadTransferRefused:
        return "記録の形が違う"
    return "値のファイルが記録の SHA-256 と違う"


def experiment_spread_tables(config: Mapping[Any, Any]) -> tuple[str, ...]:
    """実験設定が使う幅の表の版（最上位の `spread_table`。書いていなければ空）。

    書いてあるのに版の識別子が読めなければ `SpreadTransferRefused`（表なしで実行しない）。
    """
    if "spread_table" not in config:
        return ()
    written = config["spread_table"]
    version = written.get("version_id") if isinstance(written, Mapping) else None
    if not _is_hex64(version):
        raise SpreadTransferRefused("実験設定の spread_table の version_id が 16 進 64 文字でない")
    return (str(version),)


def pinned_versions(root: Path) -> frozenset[str]:
    """手元の研究ポリシーのファイルが固定する幅の表の版（通貨ごとの `spread_table`）。

    移行のツールが使った。ツールは消したので、今は使う所が無い（D71 §7.9 の 161）。
    """
    found: set[str] = set()
    for path in sorted((root / POLICIES_DIRECTORY).glob("research_policy_v*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            raise SpreadTransferRefused(f"研究ポリシーのファイル {path.name} を読めない") from None
        standard = data.get("evaluation_standard") if isinstance(data, dict) else None
        basis = standard.get("comparison_basis") if isinstance(standard, dict) else None
        symbols = basis.get("symbols") if isinstance(basis, dict) else None
        for costs in symbols.values() if isinstance(symbols, dict) else ():
            if isinstance(costs, dict):
                found.update(experiment_spread_tables(costs))
    return frozenset(found)
