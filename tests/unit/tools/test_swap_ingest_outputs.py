"""値をどの出力にも出さないことのテスト（D29 §3.8.7 の T10・T11、D29-14 (a)【決定】）。

人工データだけを使う。

封印の部分（2024-01-01 以後）の人工の行には、目印の値・解釈できない文字列・0 を置く。
ツールは封印の部
分の値の列を解釈しないので、解釈できない文字列でも止まらず、目印の値も、その行から作る数（0 で埋め
た件数・比・警告の件数）も、どの出力にも現れない。

検査で止まった経路（研究の期間の部分・封印の部分の検査 1・3・8・10、「測るだけ」の回を含む）でも、
止まった回の報告（`_failed/…/check_report.json`・`check_report.html`）と標準出力に目印の値が現れな
いことを確かめる。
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
from tools.ops.swap_ingest.cli import main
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
    """ツールが書いた出力（原ファイルの写しと table.csv を除く）と標準出力。"""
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


# --- 検査で止まった経路でも値が出ないこと（T10・T11 の失敗の経路。設計との突き合わせで足した） ---

#: 研究の期間の行に置く、検査 1 で止まる人工の値（止まった理由の報告にも値そのものは出さない）。
BAD_RESEARCH_TEXT = "4.5e1"


def _research_with_marker() -> dict[tuple[date, str], list[str]]:
    research = rows_for(research_days(date(2023, 10, 2), date(2023, 12, 29)))
    research[(date(2023, 11, 7), "EUR/USD")][2] = RESEARCH_MARKER
    return research


def _sealed_with_marker() -> list[list[str]]:
    return sealed_rows(date(2024, 1, 2), date(2024, 1, 12))


def _research_check1() -> bytes:
    research = _research_with_marker()
    research[(date(2023, 11, 8), "USD/JPY")][3] = BAD_RESEARCH_TEXT
    return csv_bytes([*research.values(), *_sealed_with_marker()])


def _research_check8() -> bytes:
    research = _research_with_marker()
    for (d, s), r in research.items():
        if s == "GBP/USD" and d.weekday() == 2:
            r[2] = "7.25"  # 1 日分と同じ（3 日分にしない）
    return csv_bytes([*research.values(), *_sealed_with_marker()])


def _sealed_check1_columns() -> bytes:
    sealed = _sealed_with_marker()
    sealed.append(["2024-01-15", "EUR/USD", SEALED_MARKER, SEALED_MARKER, SEALED_MARKER])
    return csv_bytes([*_research_with_marker().values(), *sealed])


def _sealed_check1_unreadable_date() -> bytes:
    sealed = _sealed_with_marker()
    sealed.append(["2024/01/15", "EUR/USD", SEALED_MARKER, SEALED_MARKER])
    return csv_bytes([*_research_with_marker().values(), *sealed])


def _sealed_check3_duplicate() -> bytes:
    sealed = _sealed_with_marker()
    sealed.append(list(sealed[0]))
    return csv_bytes([*_research_with_marker().values(), *sealed])


def _sealed_check10_missing_pair() -> bytes:
    sealed = [r for r in _sealed_with_marker() if r[1] != "AUD/USD"]
    return csv_bytes([*_research_with_marker().values(), *sealed])


FAILING_CASES = {
    "research_check1": (_research_check1, [1]),
    "research_check8": (_research_check8, [8]),
    "sealed_check1_columns": (_sealed_check1_columns, [1]),
    "sealed_check1_unreadable_date": (_sealed_check1_unreadable_date, [1]),
    "sealed_check3_duplicate": (_sealed_check3_duplicate, [3]),
    "sealed_check10_missing_pair": (_sealed_check10_missing_pair, [10]),
}


def _cli(ws: Workspace, *args: str) -> int:
    return main(["--repo", str(ws.root), "--rules", str(ws.rules), *args])


def _assert_no_values(outputs: dict[str, str]) -> None:
    for name, text in outputs.items():
        for marker in (RESEARCH_MARKER, SEALED_MARKER, BAD_RESEARCH_TEXT):
            assert marker not in text, (name, marker)


#: 測るだけの回は検査 1〜3・10 だけで止まる（検査 8 では止めない）。
_FAILING_RUNS = [
    pytest.param(case, measure_only, id=f"{case}-{'measure_only' if measure_only else 'ingest'}")
    for case in sorted(FAILING_CASES)
    for measure_only in (False, True)
    if not (measure_only and FAILING_CASES[case][1] == [8])
]


@pytest.mark.parametrize(("case", "measure_only"), _FAILING_RUNS)
def test_failed_runs_show_no_values_in_reports_or_stdout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str, measure_only: bool
) -> None:
    make, failed_checks = FAILING_CASES[case]
    ws = complete(tmp_path)
    source = tmp_path / "saved.csv"
    data = make()
    assert RESEARCH_MARKER.encode() in data and SEALED_MARKER.encode() in data
    source.write_bytes(data)
    receive_args = ["receive", "--file", str(source), "--saved-at", "2026-12-01T09:30:00+09:00"]
    assert _cli(ws, *receive_args, "--url", "https://example.invalid/swap.csv") == 0
    ingest_args = ["ingest", "--fetch-date", FETCH_DATE, *(["--measure-only"] * measure_only)]
    assert _cli(ws, *ingest_args) == 1
    # 同じ原ファイル・同じ規則でやり直しても止まり、報告は同じ中身
    assert _cli(ws, *ingest_args) == 1
    captured = capsys.readouterr()
    assert captured.out.count("値の版を作らずに止めた") == 2  # 標準出力を捕まえていること
    reports = sorted((ws.layout.tables() / "_failed").glob("*/*/check_report.*"))
    assert [p.name for p in reports] == ["check_report.html", "check_report.json"]
    assert json.loads(reports[1].read_text(encoding="utf-8"))["failed_checks"] == failed_checks
    assert not any(p.name == "table.csv" for p in ws.layout.data_root.rglob("*"))
    outputs = _outputs(ws, include_measure=False)
    outputs["captured stdout"] = captured.out
    outputs["captured stderr"] = captured.err
    _assert_no_values(outputs)


def test_refusing_to_overwrite_a_failed_report_shows_no_values(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    source = tmp_path / "saved.csv"
    source.write_bytes(_sealed_check1_columns())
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
    assert ingest(ws.layout, ws.rules, fetch_date=FETCH_DATE, measure_only=False, out=out) == 1
    report = next((ws.layout.tables() / "_failed").glob("*/*/check_report.json"))
    report.write_bytes(b"{}\n")
    assert ingest(ws.layout, ws.rules, fetch_date=FETCH_DATE, measure_only=False, out=out) == 2
    assert "上書きしない" in ws.stdout
    _assert_no_values(_outputs(ws, include_measure=False))
