"""値をどの出力にも出さないことの試験（D29 §3.8.7 の T10・T11、D29-14 (a)【決定】）。

人工データだけを使う。

封印の部分（2024-01-01 以後）の人工の行には、目印の値・解釈できない文字列・0 を置く。道具は封印の部
分の値の列を解釈しないので、解釈できない文字列でも止まらず、目印の値も、その行から作る数（0 で埋め
た件数・比・警告の件数）も、どの出力にも現れない。
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.swap_ingest import (
    NOW,
    RESEARCH_MARKER,
    SEALED_MARKER,
    Workspace,
    complete,
    csv_bytes,
    research_days,
    rows_for,
    sealed_rows,
)
from tools.ops.swap_ingest.stages import approve, ingest, receive

FETCH_DATE = "2026-12-01"


def _artificial_csv() -> bytes:
    research = rows_for(research_days(date(2023, 10, 2), date(2023, 12, 29)))
    research[(date(2023, 11, 7), "EUR/USD")][2] = RESEARCH_MARKER  # 研究の期間の目印（火曜）
    sealed = [
        *sealed_rows(date(2024, 1, 2), date(2024, 1, 12)),
        *sealed_rows(date(2024, 1, 15), date(2024, 1, 19), value="NOT_A_NUMBER"),
        *sealed_rows(date(2024, 1, 22), date(2024, 1, 26), value="0"),
    ]
    return csv_bytes([*research.values(), *sealed])


def _run_all(ws: Workspace, tmp_path: Path) -> None:
    source = tmp_path / "saved.csv"
    source.write_bytes(_artificial_csv())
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
    assert ingest(ws.layout, ws.rules, fetch_date=FETCH_DATE, measure_only=True, out=out) == 0
    assert ingest(ws.layout, ws.rules, fetch_date=FETCH_DATE, measure_only=False, out=out) == 0
    version = next(p for p in ws.layout.tables().iterdir() if not p.name.startswith(("_", ".")))
    assert (
        approve(ws.layout, version=version.name, by="tester", comment=None, now=NOW, out=out) == 0
    )


def _outputs(ws: Workspace, *, include_measure: bool) -> dict[str, str]:
    """道具が書いた出力（原ファイルの写しと table.csv を除く）と標準出力。"""
    found = {"stdout": ws.stdout}
    roots: Iterable[Path] = (ws.layout.data_root, ws.root / "docs")
    for root in roots:
        for path in root.rglob("*"):
            if not path.is_file() or path.name in ("table.csv", "Tokyo-mt4-and-mt5swaps.csv"):
                continue
            if path.name == "measure.html" and not include_measure:
                continue
            found[str(path.relative_to(ws.root))] = path.read_text(encoding="utf-8")
    return found


@pytest.fixture
def ran(tmp_path: Path) -> Workspace:
    ws = complete(tmp_path)
    _run_all(ws, tmp_path)
    return ws


def test_sealed_values_never_appear_anywhere(ran: Workspace) -> None:
    outputs = _outputs(ran, include_measure=True)
    assert any(name.endswith("measure.html") for name in outputs)
    assert any(name.endswith("check_report.json") for name in outputs)
    assert any(name.startswith("docs/") for name in outputs)
    for name, text in outputs.items():
        assert SEALED_MARKER not in text, name
        assert "NOT_A_NUMBER" not in text, name
    table = next(ran.layout.tables().glob("*/table.csv")).read_text(encoding="utf-8")
    assert SEALED_MARKER not in table
    assert "2024-" not in table  # 値の版は 2023-12-31 以前の行だけ（仮置き 45【決定】）


def test_research_values_appear_only_in_the_table(ran: Workspace) -> None:
    for name, text in _outputs(ran, include_measure=False).items():
        assert RESEARCH_MARKER not in text, name
    table = next(ran.layout.tables().glob("*/table.csv")).read_text(encoding="utf-8")
    assert RESEARCH_MARKER in table


def test_sealed_part_reports_only_counts_range_hash_and_pass_fail(ran: Workspace) -> None:
    version = next(p for p in ran.layout.tables().iterdir() if not p.name.startswith(("_", ".")))
    report: dict[str, Any] = json.loads((version / "check_report.json").read_text(encoding="utf-8"))
    sealed = report["sealed_part"]
    assert set(sealed) == {
        "rows",
        "first_date",
        "last_date",
        "sha256",
        "check1",
        "check3",
        "check10",
        "ingestion",
    }
    assert sealed["first_date"] == "2024-01-02"
    assert sealed["last_date"] == "2024-01-26"
    assert sealed["check1"] == "PASS"  # 値の列を解釈しないので、解釈できない文字列でも通る
    assert sealed["ingestion"] == "NOT_INGESTED"
    # 研究の期間の部分の日付だけが、検査ごとの日付の欄に現れる（封印の部分の 0 は数えない）
    research = json.dumps(report["research_part"])
    assert "2024-" not in research
    manifest = json.loads((version / "manifest.json").read_text(encoding="utf-8"))
    assert "2024-" not in json.dumps(manifest["zero_filled_counts"])
    assert set(manifest["sealed_part"]) == {"status", "rows", "first_date", "last_date", "sha256"}
