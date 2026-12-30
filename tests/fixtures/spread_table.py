"""人工の承認済みの幅の表の版を書く（D50 の実装 PR 3 のテスト用。値はすべて作り話）。

表を作るツール（`tools/survey/spread_table.py` の `build`）と同じ識別子の計算で、保存先
（`<tables_root>/<表の版の識別子>/`）に `manifest.json` と `table.csv` を書く。本物の材料は
読まない。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Final

from odyssey_fx.marketdata.domain import spread_table as sp
from odyssey_fx.marketdata.domain.spread_sealed import (
    IngestedSpreadPart,
    RequiredDays,
    SeriesFileEntry,
    SufficiencyRow,
    successor_identity,
)

__all__ = ["write_spread_successor", "write_spread_version"]

#: 作り方の引数と材料の指紋（人工の値）。
PARAMS: Final = {"delta": "11/200", "z": "2", "p": "1/2", "n": 331, "representative": "first"}
INPUTS: Final = {"calendar": {"sha256": "c" * 64}, "tool_sha256": "d" * 64}


def write_spread_version(
    tables_root: Path,
    *,
    symbol: str = "USDJPY",
    default: str = "0.02",
    values: Mapping[tuple[str, int], str] | None = None,
) -> sp.SpreadTableRef:
    """全期間 1 つ × 曜日の種類 3 つの全部のマスを持つ、人工の承認済みの表の版を書く。

    どのマスも `default`（`values` で `(曜日の種類, 区分)` ごとに替えられる）。観測のある取引日の
    数は人工の 1（tick だけ）。
    """
    rows = [
        sp.TableRow(
            symbol, "all", kind, slot, Decimal((values or {}).get((kind, slot), default)), 1, 0, 0
        )
        for kind in sp.KIND_SETS["3"]
        for slot in range(sp.SLOTS_PER_DAY)
    ]
    partitions = {symbol: sp.SymbolPartition("all", "3")}
    identity = sp.identity_material(rows, partitions, PARAMS, INPUTS)
    ref = sp.SpreadTableRef(
        version_id=sp.version_id(identity), research_part_digest=identity["research_part_digest"]
    )
    directory = tables_root / ref.version_id
    directory.mkdir(parents=True)
    table = sp.table_csv_bytes(rows)
    (directory / sp.TABLE_FILE).write_bytes(table)
    manifest = {
        "schema": sp.MANIFEST_SCHEMA,
        "id": ref.version_id,
        "research_part_digest": ref.research_part_digest,
        "identity": identity,
        "table": {
            "file": sp.TABLE_FILE,
            "sha256": hashlib.sha256(table).hexdigest(),
            "rows": len(rows),
        },
        "approval": {"by": "人工の承認者", "at_utc": "2026-12-21T00:00:00Z"},
    }
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return ref


def write_spread_successor(tables_root: Path, base: sp.SpreadTableRef) -> sp.SpreadTableRef:
    """`base` に人工の封印の部分を足した、承認済みの後継の版を書く（系列の中身は印だけ）。"""
    body = b"artificial sealed series\n"
    entry = SeriesFileEntry(
        symbol="USDJPY",
        access_class="HOLDOUT_SINCE_2024",
        week_start="20240101T0000Z",
        sha256=hashlib.sha256(body).hexdigest(),
    )
    half = Fraction(1, 2)
    part = IngestedSpreadPart(
        tool="artificial",
        tool_version="1",
        calendar_id="artificial",
        calendar_version=1,
        required=RequiredDays(days=4, delta=half, z=Fraction(2), p=half),
        source_digest="e" * 64,
        files=(entry,),
        sufficiency=(
            SufficiencyRow(entry.symbol, entry.access_class, entry.week_start, sufficient=True),
        ),
    )
    source = tables_root / base.version_id
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    identity = successor_identity(manifest["identity"], part)
    ref = sp.SpreadTableRef(
        version_id=sp.version_id(identity), research_part_digest=base.research_part_digest
    )
    directory = tables_root / ref.version_id
    series = directory / entry.relative_path
    series.parent.mkdir(parents=True)
    series.write_bytes(body)
    (directory / sp.TABLE_FILE).write_bytes((source / sp.TABLE_FILE).read_bytes())
    (directory / "manifest.json").write_text(
        json.dumps({**manifest, "id": ref.version_id, "identity": identity}), encoding="utf-8"
    )
    return ref
