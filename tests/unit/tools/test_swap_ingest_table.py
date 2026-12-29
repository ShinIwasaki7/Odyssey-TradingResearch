"""値の版の識別子と承認のテスト（D29 §3.8.7 の T9・T12、D29-16 (a)【決定】の固定値。人工データ）。

形と識別子の計算は PR 3 で `tools/ops/swap_ingest/table.py` から
`odyssey_fx.marketdata.domain.swap_table` へ移した。下の固定値（`FIXED_RESEARCH_PART_DIGEST`・
`FIXED_VERSION_ID`）は移す前に PR 2 で固定した値のままで、移した後も同じ値になることを確かめる。
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from odyssey_fx.marketdata.domain.swap_table import (
    TableRow,
    identity_material,
    period_table,
    research_part_digest,
    table_csv_bytes,
    version_id,
)
from tests.fixtures.swap_ingest import (
    NOW,
    Workspace,
    complete,
    csv_bytes,
    research_days,
    rows_for,
    sealed_rows,
)
from tools.ops.swap_ingest.stages import approve, ingest, receive

FIRST = date(2023, 10, 2)
LAST = date(2023, 12, 29)


def _ingest(ws: Workspace, tmp_path: Path, data: bytes) -> Path:
    source = tmp_path / "saved.csv"
    source.write_bytes(data)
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
    versions = [p for p in ws.layout.tables().iterdir() if not p.name.startswith(("_", "."))]
    assert len(versions) == 1
    return versions[0]


def _manifest(version: Path) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads((version / "manifest.json").read_text(encoding="utf-8"))
    return payload


def _research_rows() -> list[list[str]]:
    return list(rows_for(research_days(FIRST, LAST)).values())


# --- 移す前後で識別子が変わらないことの固定値（D29-16 (a)【決定】） -------------------------------


def _fixed_rows() -> list[TableRow]:
    return [
        TableRow(date(2023, 12, 27), "USDJPY", "LONG", Decimal("3.75"), False),
        TableRow(date(2023, 12, 27), "USDJPY", "SHORT", Decimal("0"), True),
        TableRow(date(2023, 12, 28), "USDJPY", "LONG", Decimal("1.25"), False),
        TableRow(date(2023, 12, 28), "USDJPY", "SHORT", Decimal("-1.50"), False),
    ]


def test_table_shape_and_identity_are_fixed() -> None:
    """PR 3 で `src/` へ移した後も、同じ人工の値の版で同じバイト列・識別子になること。"""
    rows = _fixed_rows()
    assert table_csv_bytes(reversed(rows)) == (
        b"trade_date,symbol,side,value,assumed\n"
        b"2023-12-27,USDJPY,LONG,3.75,false\n"
        b"2023-12-27,USDJPY,SHORT,0,true\n"
        b"2023-12-28,USDJPY,LONG,1.25,false\n"
        b"2023-12-28,USDJPY,SHORT,-1.50,false\n"
    )
    periods = period_table(date(2019, 4, 1), date(2020, 5, 1))
    identity = identity_material(
        rows,
        source_sha256="0" * 64,
        rules_id="oanda_tokyo",
        rules_version=1,
        calendar_id="fx_ny17_oanda",
        calendar_version=1,
        symbol_map={"USD/JPY": "USDJPY"},
        periods=periods,
        early_period_method="UNSELECTED",
        sealed_status="NOT_INGESTED",
    )
    assert identity["zero_filled_rows"] == [["2023-12-27", "USDJPY", "SHORT"]]
    assert identity["research_part_digest"] == FIXED_RESEARCH_PART_DIGEST
    assert version_id(identity) == FIXED_VERSION_ID


FIXED_RESEARCH_PART_DIGEST = "db86b1f40d0b40648a0588671d722a4585aa3d711f921ae1a49d2c019b750c8e"
FIXED_VERSION_ID = "deecfa0f2f86e4b86d02e39001cdbd2d6ab9aad9df8b8c87f0eedc28a9a1ad18"


def test_research_part_digest_ignores_rows_after_2023() -> None:
    rows = _fixed_rows()
    later = [*rows, TableRow(date(2024, 1, 3), "USDJPY", "LONG", Decimal("9"), False)]
    kwargs: dict[str, Any] = {
        "rules_id": "oanda_tokyo",
        "rules_version": 1,
        "symbol_map": {"USD/JPY": "USDJPY"},
        "periods": period_table(date(2019, 4, 1), date(2020, 5, 1)),
        "early_period_method": "UNSELECTED",
    }
    assert research_part_digest(rows, **kwargs) == research_part_digest(later, **kwargs)


# --- T9: 識別子 -----------------------------------------------------------------------------------


def test_same_file_and_rules_give_the_same_identifier(tmp_path: Path) -> None:
    data = csv_bytes(_research_rows())
    first = _ingest(complete(tmp_path / "a"), tmp_path / "a", data)
    second = _ingest(complete(tmp_path / "b"), tmp_path / "b", data)
    assert first.name == second.name
    assert _manifest(first)["id"] == first.name
    assert version_id(_manifest(first)["identity"]) == first.name


def test_different_zero_filled_rows_give_a_different_identifier(tmp_path: Path) -> None:
    rows = rows_for(research_days(FIRST, LAST))
    base = _ingest(complete(tmp_path / "a"), tmp_path / "a", csv_bytes(rows.values()))
    del rows[(date(2023, 11, 14), "USD/JPY")]
    other = _ingest(complete(tmp_path / "b"), tmp_path / "b", csv_bytes(rows.values()))
    assert base.name != other.name
    assert _manifest(base)["research_part_digest"] != _manifest(other)["research_part_digest"]


def test_adding_sealed_rows_keeps_the_research_part_digest(tmp_path: Path) -> None:
    research = _research_rows()
    without = _ingest(complete(tmp_path / "a"), tmp_path / "a", csv_bytes(research))
    sealed = sealed_rows(date(2024, 1, 2), date(2024, 1, 12))
    with_sealed = _ingest(complete(tmp_path / "b"), tmp_path / "b", csv_bytes([*research, *sealed]))
    assert without.name != with_sealed.name  # 原ファイルのハッシュが違う
    assert (
        _manifest(without)["research_part_digest"] == _manifest(with_sealed)["research_part_digest"]
    )
    assert _manifest(with_sealed)["sealed_part"]["status"] == "NOT_INGESTED"


# --- T12: 承認 ------------------------------------------------------------------------------------


def test_approval_once_and_only_with_matching_report(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    version = _ingest(ws, tmp_path, csv_bytes(_research_rows()))
    vid = version.name
    assert _manifest(version)["approval"] is None
    assert approve(ws.layout, version=vid, by="tester", comment="ok", now=NOW, out=print) == 0
    approved = _manifest(version)
    assert approved["approval"] == {
        "by": "tester",
        "at_utc": "2026-12-01T03:00:00Z",
        "comment": "ok",
    }
    assert approved["id"] == vid == version_id(approved["identity"])  # 承認で識別子は変わらない
    assert approve(ws.layout, version=vid, by="tester", comment=None, now=NOW, out=print) == 1


def test_approval_refuses_a_changed_check_report(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    version = _ingest(ws, tmp_path, csv_bytes(_research_rows()))
    report = version / "check_report.json"
    report.write_bytes(report.read_bytes() + b" ")
    assert (
        approve(ws.layout, version=version.name, by="tester", comment=None, now=NOW, out=print) == 1
    )
    assert _manifest(version)["approval"] is None


def test_approval_refuses_a_manifest_without_the_report_or_table_record(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    version = _ingest(ws, tmp_path, csv_bytes(_research_rows()))
    original = (version / "manifest.json").read_bytes()
    for key, broken in (("check_report", None), ("table", None), ("table", {"file": "table.csv"})):
        manifest = json.loads(original)
        if broken is None:
            del manifest[key]
        else:
            manifest[key] = broken
        (version / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        lines: list[str] = []
        result = approve(
            ws.layout, version=version.name, by="tester", comment=None, now=NOW, out=lines.append
        )
        assert result == 1, key
        assert lines == [f"manifest に {key} のファイル名とダイジェストの記録が無い。承認しない"]
        assert _manifest(version).get("approval") is None


def test_approval_of_an_unknown_version_fails(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    assert approve(ws.layout, version="a" * 64, by="tester", comment=None, now=NOW, out=print) == 2
    assert approve(ws.layout, version="../x", by="tester", comment=None, now=NOW, out=print) == 2


# --- 封印の部分のハッシュは受け取ったままのバイト列から（仮置き 56【決定】の読み。記録の第39節）


def _csv_with_newlines(newline: str, *, trailing: bool) -> tuple[bytes, bytes]:
    """人工の CSV と、その中の封印の部分の行（行末を含む）をそのまま連結したバイト列。

    最後の行を封印の部分の行にして、末尾の改行の有無がハッシュに効くようにする。
    """
    research = [",".join(r) for r in sorted(_research_rows())]
    sealed = [",".join(r) for r in sorted(sealed_rows(date(2024, 1, 2), date(2024, 1, 5)))]
    lines = ["TradeDate,Symbol,SwapLong,SwapShort", *research, *sealed]
    data = (newline.join(lines) + (newline if trailing else "")).encode("utf-8")
    endings = [newline] * (len(sealed) - 1) + [newline if trailing else ""]
    sealed_bytes = "".join(line + end for line, end in zip(sealed, endings, strict=True))
    assert sealed_bytes.encode("utf-8") in data
    return data, sealed_bytes.encode("utf-8")


NEWLINE_VARIANTS = {
    "lf": ("\n", True),
    "crlf": ("\r\n", True),
    "lf_without_trailing_newline": ("\n", False),
}


def test_sealed_part_hash_is_taken_from_the_bytes_as_received(tmp_path: Path) -> None:
    digests = set()
    for name, (newline, trailing) in NEWLINE_VARIANTS.items():
        data, sealed_bytes = _csv_with_newlines(newline, trailing=trailing)
        expected = hashlib.sha256(sealed_bytes).hexdigest()
        version = _ingest(complete(tmp_path / name), tmp_path / name, data)
        manifest = _manifest(version)
        report = json.loads((version / "check_report.json").read_text(encoding="utf-8"))
        assert manifest["sealed_part"]["sha256"] == expected, name
        assert report["sealed_part"]["sha256"] == expected, name
        # 封印の部分のハッシュは値の版の識別の材料に入らない
        assert expected not in json.dumps(manifest["identity"]), name
        digests.add(expected)
    assert len(digests) == len(NEWLINE_VARIANTS)  # 改行の形が違えば、記録するハッシュも違う


def test_newline_style_does_not_change_the_research_part_digest(tmp_path: Path) -> None:
    research_digests = set()
    for name, (newline, trailing) in NEWLINE_VARIANTS.items():
        data, _ = _csv_with_newlines(newline, trailing=trailing)
        version = _ingest(complete(tmp_path / name), tmp_path / name, data)
        manifest = _manifest(version)
        assert version_id(manifest["identity"]) == version.name
        research_digests.add(manifest["research_part_digest"])
    assert len(research_digests) == 1
