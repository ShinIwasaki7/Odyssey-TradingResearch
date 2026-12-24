"""承認済みの幅の表の版を読む口（D50 第6.1節・決定 P8・P9。第11節の PR 2）。

置き場は表を作る道具（`tools/survey/spread_table.py` の `build`）が書く
`data/spread_tables/<識別子>/` で、`manifest.json`（版管理）と `table.csv`（版管理の外）を読む。
読めるのは承認済みの表の版だけ。形はスワップの値の版を読む口（`swap_table_store`）と同じ。

読めないとき（表の版が無い・承認前・識別子と中身が合わない・表のハッシュが合わない）は
`SpreadTableUnavailable` を返す（例外にしない）。表を使う run はそれを実行不可にする（PR 3）。
理由の文には値を書かない（識別子・件数・行の番号だけ。決定 P9）。

確かめること:

1. `manifest.json` の `id` が参照の識別子と同じで、識別の材料から計算し直した値とも同じ。
2. 研究の期間の部分のダイジェストが、参照・manifest・識別の材料で同じ。
3. 承認の欄があり、承認者と時刻を持つ（承認前は読めない。表の版の承認は PR 5 の merge）。
4. `table.csv` の SHA-256 が manifest の記録と同じ。
5. `table.csv` の行と識別の材料の分け方・作り方の引数から研究の期間の部分のダイジェストを
   作り直すと、同じ値になる（行が分け方に合わない・同じマスが 2 行あるときも読めない）。

封印の部分を足した後継の版（D50 第6.3.1節の B6。実装 PR 7）も、研究期間の部分は同じ口で読める。
**この読む口は `sealed/` の下を開かない**（B5。封印の部分を読むのは最終検証の run だけで、
その口は PR 8）。
後継の版を書く口（`stage_version`・`publish_version`・`discard_version`）も本モジュールに置く。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.marketdata.domain.errors import SealedSpreadStop
from odyssey_fx.marketdata.domain.spread_table import (
    IDENTITY_SCHEMA,
    MANIFEST_SCHEMA,
    SpreadCell,
    SpreadTable,
    SpreadTableRef,
    SpreadTableUnavailable,
    SymbolPartition,
    TableRow,
    research_part_digest,
    rows_from_csv,
    version_id,
)

__all__ = [
    "discard_version",
    "load_spread_table",
    "publish_version",
    "read_recorded_file",
    "stage_version",
]


class _Refused(Exception):
    """読めない理由（`SpreadTableUnavailable` の `cause` になる）。"""


def load_spread_table(
    tables_root: Path, ref: SpreadTableRef
) -> SpreadTable | SpreadTableUnavailable:
    """`tables_root`（`data/spread_tables`）から承認済みの表の版を読む。"""
    try:
        return _load(Path(tables_root) / ref.version_id, ref)
    except _Refused as refused:
        return SpreadTableUnavailable(ref=ref, cause=str(refused))
    except OSError as error:
        # 置き場のどのファイルの読み取りの失敗（権限・I/O）も、読めない表の版として返す。
        return SpreadTableUnavailable(
            ref=ref,
            cause=f"the spread table version {ref.version_id} cannot be read"
            f" ({type(error).__name__})",
        )


def _load(directory: Path, ref: SpreadTableRef) -> SpreadTable:
    manifest = _manifest(directory, ref)
    identity = manifest.get("identity")
    if not isinstance(identity, dict) or identity.get("schema") != IDENTITY_SCHEMA:
        raise _Refused(f"the manifest of {ref.version_id} has no identity material")
    if manifest.get("id") != ref.version_id or version_id(identity) != ref.version_id:
        raise _Refused(
            f"the manifest of {ref.version_id} does not hash to its identifier (D50 §6.1)"
        )
    research = manifest.get("research_part_digest")
    if research != ref.research_part_digest or identity.get("research_part_digest") != research:
        raise _Refused(
            f"the research-period digest of {ref.version_id} differs from the reference"
            " (D50 §6.1, 決定 P8)"
        )
    _require_approval(manifest.get("approval"), ref)
    partitions = _partitions_of(identity, ref)
    params = identity.get("params")
    if not isinstance(params, dict):
        raise _Refused(f"the manifest of {ref.version_id} has no build parameters")
    rows = _read_rows(directory, manifest, ref)
    if identity.get("rows") != len(rows):
        raise _Refused(f"the table file of {ref.version_id} does not have the recorded row count")
    try:
        rebuilt = research_part_digest(rows, partitions, params)
    except KernelValueError as error:
        raise _Refused(f"the table file of {ref.version_id} is malformed: {error}") from None
    if rebuilt != research:
        raise _Refused(
            f"the rows of the table file of {ref.version_id} do not reproduce its"
            " research-period digest"
        )
    try:
        return SpreadTable(
            ref=ref,
            partitions=partitions,
            cells={
                row.key: SpreadCell(
                    value=row.value,
                    tick_days=row.tick_days,
                    column_days=row.column_days,
                    both_days=row.both_days,
                )
                for row in rows
            },
        )
    except KernelValueError as error:  # pragma: no cover - 上の作り直しで確かめ済み
        raise _Refused(f"the spread table version {ref.version_id} is malformed") from error


def _manifest(directory: Path, ref: SpreadTableRef) -> dict[str, Any]:
    path = directory / "manifest.json"
    if not path.is_file():
        raise _Refused(f"the spread table version {ref.version_id} does not exist")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise _Refused(f"the manifest of {ref.version_id} cannot be read as JSON") from None
    if not isinstance(manifest, dict) or manifest.get("schema") != MANIFEST_SCHEMA:
        raise _Refused(f"the manifest of {ref.version_id} is not a spread table manifest")
    return manifest


def _require_approval(approval: object, ref: SpreadTableRef) -> None:
    if approval is None:
        raise _Refused(
            f"the spread table version {ref.version_id} is not approved yet; a run reads"
            " approved versions only (D50 §5.5 の 4)"
        )
    if (
        not isinstance(approval, dict)
        or not isinstance(approval.get("by"), str)
        or not approval["by"].strip()
        or not isinstance(approval.get("at_utc"), str)
        or not approval["at_utc"].strip()
    ):
        raise _Refused(f"the approval of {ref.version_id} is malformed")


def _partitions_of(identity: dict[str, Any], ref: SpreadTableRef) -> dict[str, SymbolPartition]:
    written = identity.get("partitions")
    if not isinstance(written, dict) or not written:
        raise _Refused(f"the manifest of {ref.version_id} has no partitions")
    partitions: dict[str, SymbolPartition] = {}
    for symbol, item in written.items():
        if not isinstance(item, dict) or set(item) != {"period_split", "kind_set"}:
            raise _Refused(f"the partition of {symbol} in {ref.version_id} is malformed")
        try:
            partitions[symbol] = SymbolPartition(
                period_split=item["period_split"], kind_set=item["kind_set"]
            )
        except KernelValueError:
            raise _Refused(f"the partition of {symbol} in {ref.version_id} is malformed") from None
    return partitions


def _read_rows(directory: Path, manifest: dict[str, Any], ref: SpreadTableRef) -> list[TableRow]:
    entry = manifest.get("table")
    if (
        not isinstance(entry, dict)
        or not isinstance(entry.get("file"), str)
        or not isinstance(entry.get("sha256"), str)
    ):
        raise _Refused(f"the manifest of {ref.version_id} has no table record")
    name = entry["file"]
    if "/" in name or "\\" in name or name in ("", ".", ".."):
        raise _Refused(f"the table file name of {ref.version_id} is not a plain file name")
    path = directory / name
    if not path.is_file():
        raise _Refused(f"the table file of {ref.version_id} is missing")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise _Refused(f"the table file of {ref.version_id} does not match its recorded digest")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _Refused(f"the table file of {ref.version_id} is not UTF-8") from None
    try:
        return rows_from_csv(text)
    except KernelValueError as error:
        # 理由の文は行の番号と形だけ（値を書かない。決定 P9）。
        raise _Refused(f"the table file of {ref.version_id}: {error}") from None


# --- 後継の版を書く口（D50 の実装 PR 7） ----------------------------------------------------


def read_recorded_file(directory: Path, record: object) -> bytes:
    """表の版の置き場のファイルを、manifest の記録（`file` と `sha256`）と照らして読む。"""
    if not isinstance(record, Mapping):
        raise SealedSpreadStop("the manifest of the base version lacks a file record")
    name, expected = record.get("file"), record.get("sha256")
    if not isinstance(name, str) or Path(name).name != name or not isinstance(expected, str):
        raise SealedSpreadStop("a file record of the base version is malformed")
    try:
        data = (Path(directory) / name).read_bytes()
    except OSError as error:
        raise SealedSpreadStop(
            f"the file {name} of the base version cannot be read ({type(error).__name__})"
        ) from None
    if hashlib.sha256(data).hexdigest() != expected:
        raise SealedSpreadStop(f"the file {name} of the base version differs from its record")
    return data


def stage_version(tables_root: Path, version: str, files: Mapping[str, bytes]) -> Path:
    """表の版のファイル（相対パス → 中身）を組み立ての途中の置き場に書く（上書きしない）。"""
    root = Path(tables_root)
    if (root / version).exists():
        raise SealedSpreadStop(f"the spread table version {version} already exists")
    staging = root / f".staging-{version}-{os.getpid()}"
    staging.mkdir(parents=True, exist_ok=False)
    try:
        for relative, body in sorted(files.items()):
            target = staging / relative
            if not target.resolve().is_relative_to(staging.resolve()):
                raise SealedSpreadStop("a file lies outside the version directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
    except BaseException:
        discard_version(staging)
        raise
    return staging


def publish_version(staging: Path, final: Path) -> None:
    """組み立てた置き場を最終の名前に移す。既にあれば失敗（上書きしない）。"""
    if final.exists():
        discard_version(staging)
        raise SealedSpreadStop(f"the spread table version {final.name} already exists")
    os.rename(staging, final)


def discard_version(staging: Path) -> None:
    """組み立ての途中の置き場を消す（結果を出さないとき）。"""
    shutil.rmtree(staging, ignore_errors=True)
