"""承認済みのスワップの値の版を読む口のテスト（D29 §3.7・§4.6 の (4)・§9.2。人工データ。PR 3）。

値の版は取り込みのツール（`tools/ops/swap_ingest`）で人工の CSV から作る（ツールと読む口が同じ形と
識別子の計算を使うことの検証を兼ねる。D29-16 (a)【決定】）。実物の CSV・値の版は使わない。
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.marketdata.adapters.swap_table_store import load_swap_table
from odyssey_fx.marketdata.domain.swap_table import (
    SwapLookupMiss,
    SwapTable,
    SwapTableRef,
    SwapTableUnavailable,
)
from tests.fixtures.swap_ingest import (
    NOW,
    Workspace,
    complete,
    csv_bytes,
    research_days,
    rows_for,
)
from tools.ops.swap_ingest.stages import approve, ingest, receive

FIRST = date(2023, 10, 2)
LAST = date(2023, 12, 29)


def _ingest(ws: Workspace, tmp_path: Path) -> tuple[Path, SwapTableRef]:
    source = tmp_path / "saved.csv"
    source.write_bytes(csv_bytes(list(rows_for(research_days(FIRST, LAST)).values())))
    out = ws.capture()
    assert (
        receive(
            ws.layout,
            ws.rules,
            file=source,
            saved_at="2026-12-01T09:30:00+09:00",
            url="https://example.invalid/swap.csv",
            now=NOW,
            out=out,
        )
        == 0
    )
    assert ingest(ws.layout, ws.rules, fetch_date="2026-12-01", measure_only=False, out=out) == 0
    (version,) = [p for p in ws.layout.tables().iterdir() if not p.name.startswith(("_", "."))]
    manifest = json.loads((version / "manifest.json").read_text(encoding="utf-8"))
    return version, SwapTableRef(
        version_id=version.name, research_part_digest=manifest["research_part_digest"]
    )


def _approve(ws: Workspace, version: Path) -> None:
    assert (
        approve(ws.layout, version=version.name, by="tester", comment=None, now=NOW, out=print) == 0
    )


def test_an_approved_version_is_read_with_its_rows(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    version, ref = _ingest(ws, tmp_path)
    _approve(ws, version)
    loaded = load_swap_table(ws.layout.tables(), ref)
    assert isinstance(loaded, SwapTable)
    assert loaded.ref == ref
    assert loaded.early_period_method == "UNSELECTED"
    assert loaded.first_date == FIRST
    assert loaded.last_date == LAST
    text = (version / "table.csv").read_text(encoding="utf-8").splitlines()
    assert len(loaded.values) == len(text) - 1
    trade_date, symbol, side, value, assumed = text[1].split(",")
    found = loaded.lookup(date.fromisoformat(trade_date), symbol, side)
    assert not isinstance(found, SwapLookupMiss)
    assert found.value == Decimal(value)
    assert found.assumed is (assumed == "true")
    assert loaded.lookup(date(2023, 9, 29), symbol, side) is SwapLookupMiss.BEFORE_FIRST_DATE
    assert loaded.lookup(date(2024, 1, 2), symbol, side) is SwapLookupMiss.AFTER_LAST_DATE


def test_an_unapproved_version_is_not_readable(tmp_path: Path) -> None:
    """承認前の値の版は run が読めない（D29 §3.7）。"""
    ws = complete(tmp_path)
    _, ref = _ingest(ws, tmp_path)
    loaded = load_swap_table(ws.layout.tables(), ref)
    assert isinstance(loaded, SwapTableUnavailable)
    assert "not approved" in loaded.cause


def test_a_missing_version_is_not_readable(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    ref = SwapTableRef(version_id="a" * 64, research_part_digest="b" * 64)
    loaded = load_swap_table(ws.layout.tables(), ref)
    assert isinstance(loaded, SwapTableUnavailable)
    assert "does not exist" in loaded.cause


def test_a_reference_with_another_research_digest_is_refused(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    version, ref = _ingest(ws, tmp_path)
    _approve(ws, version)
    other = SwapTableRef(version_id=ref.version_id, research_part_digest="c" * 64)
    loaded = load_swap_table(ws.layout.tables(), other)
    assert isinstance(loaded, SwapTableUnavailable)
    assert "research-period digest" in loaded.cause


def test_a_changed_table_file_is_refused(tmp_path: Path) -> None:
    """表のファイルを 1 バイト変えると、記録したダイジェストと合わず読めない。"""
    ws = complete(tmp_path)
    version, ref = _ingest(ws, tmp_path)
    _approve(ws, version)
    table = version / "table.csv"
    table.write_bytes(table.read_bytes().replace(b",false\n", b",true\n", 1))
    loaded = load_swap_table(ws.layout.tables(), ref)
    assert isinstance(loaded, SwapTableUnavailable)
    assert "digest" in loaded.cause


def test_rows_that_do_not_reproduce_the_identifier_are_refused(tmp_path: Path) -> None:
    """表のファイルと manifest の記録を両方書き換えても、識別子を作り直すと合わないので読めない。"""
    ws = complete(tmp_path)
    version, ref = _ingest(ws, tmp_path)
    _approve(ws, version)
    table = version / "table.csv"
    lines = table.read_text(encoding="utf-8").splitlines()
    head, *rows = lines
    first = rows[0].split(",")
    first[3] = "0"
    first[4] = "true"  # 0 で埋めた行に見せかける（識別の材料の 0 で埋めた行が変わる）
    data = ("\n".join([head, ",".join(first), *rows[1:]]) + "\n").encode("utf-8")
    table.write_bytes(data)
    manifest_path = version / "manifest.json"
    manifest: dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
    import hashlib

    manifest["table"]["sha256"] = hashlib.sha256(data).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    loaded = load_swap_table(ws.layout.tables(), ref)
    assert isinstance(loaded, SwapTableUnavailable)
    assert "reproduce" in loaded.cause


def test_a_manifest_whose_identity_was_edited_is_refused(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    version, ref = _ingest(ws, tmp_path)
    _approve(ws, version)
    manifest_path = version / "manifest.json"
    manifest: dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["identity"]["early_period_method"] = "Z"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    loaded = load_swap_table(ws.layout.tables(), ref)
    assert isinstance(loaded, SwapTableUnavailable)
    assert "identifier" in loaded.cause


def test_an_io_error_while_reading_is_reported_as_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """表のファイルの読み取りの失敗（権限など）も、例外にせず読めない値の版として返す。"""
    ws = complete(tmp_path)
    version, ref = _ingest(ws, tmp_path)
    _approve(ws, version)
    original = Path.read_bytes

    def refuse(self: Path) -> bytes:
        if self.name == "table.csv":
            raise PermissionError("denied")
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", refuse)
    loaded = load_swap_table(ws.layout.tables(), ref)
    assert isinstance(loaded, SwapTableUnavailable)
    assert "cannot be read" in loaded.cause
