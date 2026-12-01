"""承認済みのスワップの値の版を読む口（D29 §3.6・§3.7・§4.6 の (4)。実装 PR 3）。

置き場は取り込みの道具（`tools/ops/swap_ingest/`）が書く `data/swap_tables/<識別子>/` で、
`manifest.json`（版管理）と `table.csv`（版管理の外）を読む。読めるのは承認済みの値の版だけ。

読めないとき（値の版が無い・承認前・識別子と中身が合わない・表のダイジェストが合わない）は
`SwapTableUnavailable` を返す（例外にしない）。計上する run はそれを run の失敗にする。
理由の文には値を書かない（件数・日付・識別子だけ。D29 §3.8.5）。

確かめること:

1. `manifest.json` の `id` が参照の識別子と同じで、識別の材料から計算し直した値とも同じ。
2. 研究の期間の部分のダイジェストが、参照・manifest・識別の材料で同じ。
3. 承認の欄があり、承認者と時刻を持つ（承認前は読めない。D29 §3.7）。
4. `table.csv` の SHA-256 が manifest の記録と同じ。
5. `table.csv` の行から識別の材料を作り直すと、同じ識別子になる。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import date
from pathlib import Path
from typing import Any

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import decimal_from_str
from odyssey_fx.marketdata.domain.swap_table import (
    SIDES,
    TABLE_COLUMNS,
    SwapTable,
    SwapTableRef,
    SwapTableUnavailable,
    SwapValue,
    TableRow,
    identity_material,
    version_id,
)

__all__ = ["load_swap_table"]


class _Refused(Exception):
    """読めない理由（`SwapTableUnavailable` の `cause` になる）。"""


def load_swap_table(tables_root: Path, ref: SwapTableRef) -> SwapTable | SwapTableUnavailable:
    """`tables_root`（`data/swap_tables`）から承認済みの値の版を読む。"""
    try:
        return _load(tables_root / ref.version_id, ref)
    except _Refused as refused:
        return SwapTableUnavailable(ref=ref, cause=str(refused))
    except OSError as error:
        # 置き場のどのファイルの読み取りの失敗（権限・I/O）も、読めない値の版として返す
        # （run の失敗として記録できるようにする。例外で run の記録を残さずに止めない）。
        return SwapTableUnavailable(
            ref=ref, cause=f"the swap table version {ref.version_id} cannot be read: {error}"
        )


def _load(directory: Path, ref: SwapTableRef) -> SwapTable:
    manifest_path = directory / "manifest.json"
    if not manifest_path.is_file():
        raise _Refused(f"the swap table version {ref.version_id} does not exist")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise _Refused(f"the manifest of {ref.version_id} cannot be read: {error}") from error
    if not isinstance(manifest, dict):
        raise _Refused(f"the manifest of {ref.version_id} is not an object")
    identity = manifest.get("identity")
    if not isinstance(identity, dict):
        raise _Refused(f"the manifest of {ref.version_id} has no identity material")
    if manifest.get("id") != ref.version_id or version_id(identity) != ref.version_id:
        raise _Refused(
            f"the manifest of {ref.version_id} does not hash to its identifier (D29 §3.6)"
        )
    research = manifest.get("research_part_digest")
    if research != ref.research_part_digest or identity.get("research_part_digest") != research:
        raise _Refused(
            f"the research-period digest of {ref.version_id} differs from the reference"
            " (D29 §3.6, 仮置き 25)"
        )
    _require_approval(manifest.get("approval"), ref)
    rows = _read_rows(directory, manifest, ref)
    _require_same_identity(rows, identity, ref)
    method = identity.get("early_period_method")
    if not isinstance(method, str) or not method:
        raise _Refused(f"the manifest of {ref.version_id} has no early-period method")
    values = {
        (row.trade_date, row.symbol, row.side): SwapValue(
            trade_date=row.trade_date, value=row.value, assumed=row.assumed
        )
        for row in rows
    }
    if not values:
        raise _Refused(f"the swap table version {ref.version_id} has no rows")
    try:
        return SwapTable(ref=ref, early_period_method=method, values=values)
    except KernelValueError as error:
        raise _Refused(f"the swap table version {ref.version_id} is malformed: {error}") from error


def _require_approval(approval: object, ref: SwapTableRef) -> None:
    if approval is None:
        raise _Refused(
            f"the swap table version {ref.version_id} is not approved yet; a run reads"
            " approved versions only (D29 §3.7)"
        )
    if (
        not isinstance(approval, dict)
        or not isinstance(approval.get("by"), str)
        or not approval["by"].strip()
        or not isinstance(approval.get("at_utc"), str)
    ):
        raise _Refused(f"the approval of {ref.version_id} is malformed")


def _read_rows(directory: Path, manifest: dict[str, Any], ref: SwapTableRef) -> list[TableRow]:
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
    except UnicodeDecodeError as error:
        raise _Refused(f"the table file of {ref.version_id} is not UTF-8") from error
    reader = csv.reader(io.StringIO(text, newline=""))
    rows: list[TableRow] = []
    try:
        header = next(reader, None)
        if header is None or tuple(header) != TABLE_COLUMNS:
            raise _Refused(f"the table file of {ref.version_id} has an unexpected header")
        for number, record in enumerate(reader, start=2):
            rows.append(_row_of(record, number, ref))
    except csv.Error as error:
        raise _Refused(f"the table file of {ref.version_id} is not a readable CSV") from error
    return rows


def _row_of(record: list[str], number: int, ref: SwapTableRef) -> TableRow:
    where = f"line {number} of the table file of {ref.version_id}"
    if len(record) != len(TABLE_COLUMNS):
        raise _Refused(f"{where} does not have {len(TABLE_COLUMNS)} columns")
    trade_date_text, symbol, side, value_text, assumed_text = record
    try:
        trade_date = date.fromisoformat(trade_date_text)
        value = decimal_from_str(value_text)
    except (ValueError, KernelValueError) as error:
        raise _Refused(f"{where} cannot be read as a date and a decimal") from error
    if (
        not value.is_finite()
        or side not in SIDES
        or not symbol
        or assumed_text
        not in (
            "true",
            "false",
        )
    ):
        raise _Refused(f"{where} is malformed")
    return TableRow(
        trade_date=trade_date,
        symbol=symbol,
        side=side,
        value=value,
        assumed=assumed_text == "true",
    )


def _require_same_identity(
    rows: list[TableRow], identity: dict[str, Any], ref: SwapTableRef
) -> None:
    """表の行から識別の材料を作り直し、同じ識別子になることを確かめる（D29-16 の同じ関数）。"""
    try:
        rebuilt = identity_material(
            rows,
            source_sha256=identity["source_sha256"],
            rules_id=identity["rules"]["id"],
            rules_version=identity["rules"]["version"],
            calendar_id=identity["calendar"]["id"],
            calendar_version=identity["calendar"]["version"],
            symbol_map=identity["symbol_map"],
            periods=identity["period_table"],
            early_period_method=identity["early_period_method"],
            sealed_status=identity["sealed_part"]["status"],
        )
    except (KeyError, TypeError) as error:
        raise _Refused(f"the identity material of {ref.version_id} is incomplete") from error
    if version_id(rebuilt) != ref.version_id:
        raise _Refused(
            f"the rows of the table file of {ref.version_id} do not reproduce its identifier"
        )
