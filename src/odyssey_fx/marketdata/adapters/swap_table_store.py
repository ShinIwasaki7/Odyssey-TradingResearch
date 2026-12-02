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

**封印の部分**（D29 §3.9.6・W7。PR 2b-1）: 研究の run の読む口は `table.csv` だけを読み、封印の部分
を取り込んだ後継の版でも `sealed/` を開かない（識別の材料の封印の部分は、partition ごとの行の数と
ハッシュの記録のまま照らす）。後継の版の `table.csv` は元の版と同じ研究の期間の行なので、2024-01-01
以後の日替わりは今までどおり「最後の日より後」（run の失敗）になる。

封印の部分を取り込んだ後継の版を書く口（`stage_sealed_successor`・`publish_staged`）と、承認の前に
封印の部分のファイルのハッシュを manifest と照らす口（`sealed_partition_problems`。ファイルの中身を
解釈しない）もここに置く（D29 §3.9.5）。封印の部分の原ファイルを読むのは、関所の品質確認の許可を
受け取る `read_permitted_raw` だけ（D29 §3.9.4）。
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import os
import shutil
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import decimal_from_str
from odyssey_fx.marketdata.domain.errors import HoldoutAccessViolation, SealedSwapStop
from odyssey_fx.marketdata.domain.quality_access import QualityReadPermit
from odyssey_fx.marketdata.domain.swap_table import (
    SEALED_DIRECTORY,
    SIDES,
    TABLE_COLUMNS,
    SwapTable,
    SwapTableRef,
    SwapTableUnavailable,
    SwapValue,
    TableRow,
    identity_material,
    sealed_part_of,
    version_id,
)

__all__ = [
    "discard_staged",
    "load_swap_table",
    "publish_staged",
    "read_permitted_raw",
    "read_table_bytes",
    "sealed_partition_problems",
    "sealed_report_html",
    "stage_sealed_successor",
]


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
            # 封印の部分は識別の材料（ハッシュと行の数）だけで照らし、`sealed/` のファイルは開か
            # ない（研究の run の読む口。D29 §3.9.6、W7）。
            sealed_part=sealed_part_of(identity["sealed_part"]),
        )
    except (KeyError, TypeError, KernelValueError) as error:
        raise _Refused(f"the identity material of {ref.version_id} is incomplete") from error
    if version_id(rebuilt) != ref.version_id:
        raise _Refused(
            f"the rows of the table file of {ref.version_id} do not reproduce its identifier"
        )


# --- 封印の部分（D29 §3.9.4・§3.9.5。PR 2b-1）---------------------------------------------------


def read_permitted_raw(
    repository_root: Path, location: str, sha256: str, permit: QualityReadPermit
) -> bytes:
    """関所の品質確認の許可が覆う原ファイルだけを読む（D29 §3.9.4、ADR-0036 第9項の 2）。

    許可が置き場とハッシュの両方を覆うことを**読む前に**確かめ（覆わなければ開かない）、読んだバイト
    列の SHA-256 が記録と同じことを確かめる（違えば返さない）。文には置き場と種別だけを書く。
    """
    if not permit.covers_raw_file(location, sha256):
        raise HoldoutAccessViolation(
            f"the quality-check permit does not cover the raw file {location}; it was not opened"
            " (D29 §3.9.4, ADR-0036 第9項の 2)"
        )
    try:
        data = (Path(repository_root) / location).read_bytes()
    except OSError as error:
        raise SealedSwapStop(
            f"the raw file {location} cannot be read ({type(error).__name__})"
        ) from None
    if hashlib.sha256(data).hexdigest() != sha256:
        raise SealedSwapStop(
            f"the raw file {location} does not match its recorded SHA-256; nothing was built"
        )
    return data


def read_table_bytes(tables_root: Path, version: str, sha256: str) -> bytes:
    """値の版の `table.csv`（研究の期間の部分）のバイト列。記録のハッシュと違えば止める。"""
    path = Path(tables_root) / version / "table.csv"
    try:
        data = path.read_bytes()
    except OSError as error:
        raise SealedSwapStop(
            f"the table file of {version} cannot be read ({type(error).__name__})"
        ) from None
    if hashlib.sha256(data).hexdigest() != sha256:
        raise SealedSwapStop(f"the table file of {version} does not match its recorded digest")
    return data


def stage_sealed_successor(tables_root: Path, version: str, *, files: Mapping[str, bytes]) -> Path:
    """後継の版のファイルを組み立ての途中の置き場に書き、その置き場を返す（D29 §3.9.5）。

    `files` は値の版のディレクトリからの相対パス → 中身。同じ識別子の値の版が既にあれば書かない
    （確定済みは上書きしない。D29 §3.7）。最終の名前に移すのは `publish_staged`。
    """
    root = Path(tables_root)
    if (root / version).exists():
        raise SealedSwapStop(f"the swap table version {version} already exists; nothing written")
    staging = root / f".staging-{version}-{os.getpid()}"
    staging.mkdir(parents=True, exist_ok=False)
    try:
        for relative, body in sorted(files.items()):
            target = staging / relative
            if not target.resolve().is_relative_to(staging.resolve()):
                raise SealedSwapStop(f"the file {relative} is outside the version directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
    except BaseException:
        discard_staged(staging)
        raise
    return staging


def publish_staged(staging: Path, final: Path) -> None:
    """組み立てた置き場を最終の名前に移す。既にあれば失敗（上書きしない）。"""
    if final.exists():
        discard_staged(staging)
        raise SealedSwapStop(f"the swap table version {final.name} already exists")
    os.rename(staging, final)


def discard_staged(staging: Path) -> None:
    """組み立ての途中の置き場を消す（結果を出さないとき。D29 §3.9.10 の W2）。"""
    shutil.rmtree(staging, ignore_errors=True)


def sealed_partition_problems(directory: Path, identity_sealed: object) -> str | None:
    """封印の部分のファイルが識別の材料の記録と合うか（承認の前。ファイルの中身を解釈しない）。

    取り込み済みなら、`sealed/` の下のファイルの集合が記録の partition と同じで、各ファイルの
    SHA-256 が記録と同じこと（D29 §3.9.5 の承認、W11）。未取り込みなら `sealed/` が無いこと。
    合わない理由を返す（置き場と種別だけ。値を含めない）。合えば `None`。
    """
    try:
        ingested = sealed_part_of(identity_sealed)
    except KernelValueError:
        return "the sealed part of the identity material has an unexpected shape"
    base = Path(directory)
    sealed_dir = base / SEALED_DIRECTORY
    if ingested is None:
        if sealed_dir.exists():
            return f"a version without an ingested sealed part has a {SEALED_DIRECTORY}/ directory"
        return None
    expected = {entry.relative_path: entry.sha256 for entry in ingested.partitions}
    present: set[str] = set()
    if sealed_dir.is_dir():
        present = {
            path.relative_to(base).as_posix()
            for path in sealed_dir.rglob("*")
            if path.is_file() or path.is_symlink()
        }
    if present != set(expected):
        missing = len(set(expected) - present)
        extra = len(present - set(expected))
        return (
            f"the files under {SEALED_DIRECTORY}/ differ from the record"
            f" ({missing} missing, {extra} not recorded)"
        )
    for relative, digest_hex in sorted(expected.items()):
        path = base / relative
        if path.is_symlink():
            return f"{relative} is a symbolic link"
        try:
            data = path.read_bytes()
        except OSError as error:
            return f"{relative} cannot be read ({type(error).__name__})"
        if hashlib.sha256(data).hexdigest() != digest_hex:
            return f"{relative} does not match its recorded SHA-256"
    return None


def sealed_report_html(report: Mapping[str, Any]) -> str:
    """封印の部分の取り込みの検査の報告のページ（人間がブラウザで見る。D29 §3.9.6）。

    報告（`check_report.json`）と同じ中身（合否・警告の有無・件数・日付の範囲・ハッシュ・識別子）を
    表にするだけで、値は持たない。
    """

    def cell(value: object) -> str:
        return html.escape("—" if value is None else str(value))

    rows: list[str] = []

    def walk(prefix: str, value: object) -> None:
        if isinstance(value, Mapping):
            for key in sorted(value):
                walk(f"{prefix}.{key}" if prefix else str(key), value[key])
        else:
            rows.append(f"<tr><th>{cell(prefix)}</th><td>{cell(value)}</td></tr>")

    walk("", report)
    return (
        '<!doctype html>\n<html lang="ja"><head><meta charset="utf-8">'
        "<title>封印の部分の取り込みの検査の報告</title>"
        "<style>body{font-family:sans-serif;margin:16px}table{border-collapse:collapse}"
        "th,td{border:1px solid #999;padding:4px 8px;text-align:left}</style></head><body>"
        "<h1>スワップの値の封印の部分（2024-01-01 以後）の取り込みの検査の報告</h1>"
        "<p>値は載せていない（件数・日付の範囲・ハッシュ・合否・警告の有無だけ。D29 §3.9.6）。"
        "検査 7・9 が WARNING なら、承認の前に人間がブラウザで CSV を開いて確かめるかを"
        "決める。</p>"
        f"<table>{''.join(rows)}</table></body></html>\n"
    )
