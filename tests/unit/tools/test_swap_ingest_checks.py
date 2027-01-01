"""取り込みの検査 1〜10・測るだけの回のテスト（D29 §3.8.7 の T4〜T8・T13・T14）。人工データだけ。"""

from __future__ import annotations

import csv
import io
import json
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.swap_ingest import (
    NOW,
    SPELLING,
    SYMBOLS,
    Workspace,
    complete,
    csv_bytes,
    research_days,
    rows_for,
    sealed_rows,
    workspace,
)
from tools.ops.swap_ingest.checks import decimal_median
from tools.ops.swap_ingest.report import ratio_text
from tools.ops.swap_ingest.stages import ingest, receive

FETCH_DATE = "2026-12-01"
FIRST = date(2023, 10, 2)
LAST = date(2023, 12, 29)


def _run(ws: Workspace, tmp_path: Path, data: bytes, *, measure_only: bool = False) -> int:
    source = tmp_path / "saved.csv"
    source.write_bytes(data)
    assert (
        receive(
            ws.layout,
            ws.rules,
            file=source,
            saved_at="2026-12-01T09:30:00+09:00",
            url="https://example.invalid/swap.csv",
            now=NOW,
            out=ws.capture(),
        )
        == 0
    )
    return ingest(
        ws.layout, ws.rules, fetch_date=FETCH_DATE, measure_only=measure_only, out=ws.capture()
    )


def _rows() -> dict[tuple[date, str], list[str]]:
    return rows_for(research_days(FIRST, LAST))


def _versions(ws: Workspace) -> list[Path]:
    tables = ws.layout.tables()
    if not tables.exists():
        return []
    return [p for p in tables.iterdir() if not p.name.startswith(("_", "."))]


def _only_version(ws: Workspace) -> Path:
    versions = _versions(ws)
    assert len(versions) == 1
    return versions[0]


def _failed_report(ws: Workspace) -> dict[str, Any]:
    reports = list((ws.layout.tables() / "_failed").glob("*/*/check_report.json"))
    assert len(reports) == 1
    payload: dict[str, Any] = json.loads(reports[0].read_text(encoding="utf-8"))
    return payload


def _version_report(ws: Workspace) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(
        (_only_version(ws) / "check_report.json").read_text(encoding="utf-8")
    )
    return payload


def _table(ws: Workspace) -> list[dict[str, str]]:
    text = (_only_version(ws) / "table.csv").read_text(encoding="utf-8")
    return list(csv.DictReader(io.StringIO(text)))


def _item(items: list[dict[str, Any]], symbol: str, side: str | None) -> dict[str, Any]:
    return next(i for i in items if i["symbol"] == symbol and i["side"] == side)


# --- 通る場合と、表の形（T13） --------------------------------------------------------------------


def test_a_clean_artificial_csv_makes_one_unapproved_version_without_reason_columns(
    tmp_path: Path,
) -> None:
    ws = complete(tmp_path)
    assert _run(ws, tmp_path, csv_bytes(_rows().values())) == 0
    version = _only_version(ws)
    manifest = json.loads((version / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["approval"] is None
    assert manifest["early_period_method"] == "UNSELECTED"
    assert manifest["sealed_part"]["status"] == "NOT_INGESTED"
    table = _table(ws)
    assert list(table[0]) == ["trade_date", "symbol", "side", "value", "assumed"]
    days = research_days(FIRST, LAST)
    assert len(table) == len(days) * 8 * 2
    # 理由の列は持たない（仮置き 24【決定】）
    assert "reason" not in (version / "table.csv").read_text(encoding="utf-8")
    assert "reason" not in json.dumps(manifest)
    report = _version_report(ws)
    assert report["verdict"] == "PASSED"
    assert all(
        i["verdict"] == "PASS" for i in report["research_part"]["check8_wednesday_ratio"]["items"]
    )


# --- T4: 検査 1〜3・10 の失敗 ---------------------------------------------------------------------


def test_check1_value_format_failure_makes_no_version(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    rows = _rows()
    rows[(date(2023, 11, 7), "EUR/USD")][2] = "1.5e3"  # 指数の表記は不可（仮置き 39【決定】）
    assert _run(ws, tmp_path, csv_bytes(rows.values())) == 1
    assert _versions(ws) == []
    report = _failed_report(ws)
    assert report["failed_checks"] == [1]
    assert [p["kind"] for p in report["research_part"]["check1_problems"]] == ["VALUE_FORMAT"]


def test_check2_unmapped_symbol_makes_no_version(tmp_path: Path) -> None:
    mapping = dict(SPELLING)
    del mapping["GBP/USD"]
    ws = complete(tmp_path, symbol_map=mapping)
    assert _run(ws, tmp_path, csv_bytes(_rows().values())) == 1
    assert _versions(ws) == []
    report = _failed_report(ws)
    assert 2 in report["failed_checks"]
    assert report["check2_unmapped_symbols"] == ["GBPUSD"]


def test_check3_duplicate_row_makes_no_version(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    rows = list(_rows().values())
    rows.append(list(rows[0]))
    assert _run(ws, tmp_path, csv_bytes(rows)) == 1
    assert _versions(ws) == []
    report = _failed_report(ws)
    assert report["failed_checks"] == [3]
    assert len(report["research_part"]["check3_duplicates"]) == 1


def test_check10_pair_without_any_row_makes_no_version(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    rows = [r for (d, s), r in _rows().items() if s != "AUD/USD"]
    assert _run(ws, tmp_path, csv_bytes(rows)) == 1
    assert _versions(ws) == []
    report = _failed_report(ws)
    assert report["failed_checks"] == [10]
    assert report["research_part"]["check10_missing_symbols"] == ["AUDUSD"]


# --- T5・T8: 検査 4・6、片方の向きだけ 0、仮定付きの期間 ------------------------------------------


def test_missing_rows_and_zero_values_are_zero_filled_and_counted_separately(
    tmp_path: Path,
) -> None:
    ws = complete(tmp_path)
    rows = _rows()
    del rows[(date(2023, 11, 14), "USD/JPY")]  # 検査 4: 行が無い
    rows[(date(2023, 11, 16), "EUR/JPY")][3] = "0"  # 検査 6: 売りだけ 0
    assert _run(ws, tmp_path, csv_bytes(rows.values())) == 0
    report = _version_report(ws)["research_part"]
    c4 = report["check4_missing_rows_zero_filled"]
    c6 = report["check6_zero_values_zero_filled"]
    assert _item(c4, "USDJPY", "LONG")["count"] == 1
    assert _item(c4, "USDJPY", "SHORT")["dates"] == ["2023-11-14"]
    assert sum(i["count"] for i in c4) == 2
    assert _item(c6, "EURJPY", "SHORT")["dates"] == ["2023-11-16"]
    assert _item(c6, "EURJPY", "LONG")["count"] == 0
    assert sum(i["count"] for i in c6) == 1
    table = {(r["trade_date"], r["symbol"], r["side"]): r for r in _table(ws)}
    assert table[("2023-11-14", "USDJPY", "LONG")]["value"] == "0"
    assert table[("2023-11-14", "USDJPY", "LONG")]["assumed"] == "true"
    # 片方の向きだけ 0 → その向きだけ仮定付き（仮置き 20【決定】）
    assert table[("2023-11-16", "EURJPY", "SHORT")] == {
        "trade_date": "2023-11-16",
        "symbol": "EURJPY",
        "side": "SHORT",
        "value": "0",
        "assumed": "true",
    }
    assert table[("2023-11-16", "EURJPY", "LONG")]["assumed"] == "false"
    # 2023-10-02〜2023-10-31 はテストの規則で仮定付きの期間（仮置き 11【決定】の形）
    assert table[("2023-10-03", "EURJPY", "LONG")]["assumed"] == "true"
    assert table[("2023-10-03", "EURJPY", "LONG")]["value"] != "0"
    manifest = json.loads((_only_version(ws) / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["zero_filled_counts"]["check4"]["USDJPY"] == {"LONG": 1, "SHORT": 1}
    assert manifest["zero_filled_counts"]["check6"]["EURJPY"] == {"LONG": 0, "SHORT": 1}


# --- 片方の向きだけが空欄の行（D29 §3.3 の 2027-01-01 の注記） ------------------------------------

BLANK_KEY = (date(2023, 11, 16), "EUR/JPY")


@pytest.mark.parametrize(("column", "side", "other"), [(2, "LONG", "SHORT"), (3, "SHORT", "LONG")])
def test_one_blank_side_is_filled_like_a_zero_and_the_other_side_stays_confirmed(
    tmp_path: Path, column: int, side: str, other: str
) -> None:
    made = {}
    for name, text in (("blank", ""), ("zero", "0")):
        ws = complete(tmp_path / name)
        rows = _rows()
        given = rows[BLANK_KEY][5 - column]
        rows[BLANK_KEY][column] = text
        assert _run(ws, tmp_path / name, csv_bytes(rows.values())) == 0
        made[name] = ws
        report = _version_report(ws)["research_part"]
        assert report["check1_problems"] == []
        # 件数は値 0 と同じ検査 6 に入り、行が無い日（検査 4）には入らない。
        assert sum(i["count"] for i in report["check4_missing_rows_zero_filled"]) == 0
        c6 = report["check6_zero_values_zero_filled"]
        assert _item(c6, "EURJPY", side)["dates"] == ["2023-11-16"]
        assert sum(i["count"] for i in c6) == 1
        table = {(r["trade_date"], r["symbol"], r["side"]): r for r in _table(ws)}
        filled = table[("2023-11-16", "EURJPY", side)]
        kept = table[("2023-11-16", "EURJPY", other)]
        assert (filled["value"], filled["assumed"]) == ("0", "true")
        assert (kept["value"], kept["assumed"]) == (given, "false")
    # 空欄で作った表は、0 と書かれた表と 1 バイトも違わない。
    blank, zero = ((_only_version(ws) / "table.csv").read_bytes() for ws in made.values())
    assert blank == zero


@pytest.mark.parametrize(
    ("long_text", "short_text"),
    [("", ""), (" ", "-5.5"), ("5.25", " "), ("", " "), ("", "abc"), ("-", ""), ("", '""')],
)
def test_both_blank_or_unreadable_values_still_fail_check1(
    tmp_path: Path, long_text: str, short_text: str
) -> None:
    """両方の空欄・読めない値（空白の文字だけの欄を含む）は、今までどおり版を作らない。"""
    ws = complete(tmp_path)
    rows = _rows()
    rows[BLANK_KEY][2:] = [long_text, short_text]
    assert _run(ws, tmp_path, csv_bytes(rows.values())) == 1
    assert _versions(ws) == []
    report = _failed_report(ws)
    assert report["failed_checks"] == [1]
    assert [p["kind"] for p in report["research_part"]["check1_problems"]] == ["VALUE_FORMAT"]


# --- T6: 検査 5・7・9 -----------------------------------------------------------------------------


def test_extra_dates_are_unused_and_warnings_do_not_stop(tmp_path: Path) -> None:
    limits = {s: "1000" for s in SYMBOLS}
    limits["GBPJPY"] = "2"  # 人工の小さい上限（検査 7 の警告を起こす）
    ws = complete(tmp_path, limits=limits)
    rows = list(_rows().values())
    for spelling in SPELLING:  # 土曜（取引日の終わりでない）に 8 通貨の行
        rows.append(["2023-11-11", spelling, "1.25", "-1.5"])
    for r in rows:
        if r[1] == "AUD/JPY" and r[0] == "2023-12-05":
            r[3] = "0.5"  # 検査 9: 買いと売りがどちらも正
    assert _run(ws, tmp_path, csv_bytes(rows)) == 0
    report = _version_report(ws)["research_part"]
    # 件数は日付の数ではなく使わない行の数（Codex の 1 巡目の指摘）
    assert report["check5_unused_rows"] == {"rows": 8, "dates": ["2023-11-11"]}
    assert report["check7_magnitude_warnings"]["status"] == "EVALUATED"
    assert _item(report["check7_magnitude_warnings"]["items"], "GBPJPY", "LONG")["count"] > 0
    assert _item(report["check9_both_positive_warnings"], "AUDJPY", None)["dates"] == ["2023-12-05"]


# --- T7: 検査 8 -----------------------------------------------------------------------------------


def test_check8_stops_a_pair_whose_wednesday_is_not_three_days(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    rows = _rows()
    for (d, s), r in rows.items():
        if s == "GBP/USD" and d.weekday() == 2:
            r[2] = "7.25"  # 1 日分と同じ（3 日分にしない）
    assert _run(ws, tmp_path, csv_bytes(rows.values())) == 1
    assert _versions(ws) == []
    report = _failed_report(ws)
    assert report["verdict"] == "MISMATCH"
    assert report["failed_checks"] == [8]
    items = report["research_part"]["check8_wednesday_ratio"]["items"]
    assert _item(items, "GBPUSD", "LONG")["verdict"] == "MISMATCH"
    assert _item(items, "GBPUSD", "SHORT")["verdict"] == "PASS"
    assert "MISMATCH" in ws.stdout


def test_check8_passes_with_an_irregular_holiday_week_inside_the_band(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    rows = _rows()
    # 人工の祝日の週: その週の水曜だけ 4 日分（比が 4）。週ごとの比の中央値は 3 のまま。
    rows[(date(2023, 11, 22), "USD/JPY")][2] = "5.0"
    assert _run(ws, tmp_path, csv_bytes(rows.values())) == 0
    items = _version_report(ws)["research_part"]["check8_wednesday_ratio"]["items"]
    usdjpy = _item(items, "USDJPY", "LONG")
    assert usdjpy["verdict"] == "PASS"
    assert usdjpy["median_ratio"] == "3.0000"
    # 2023-10-02〜2023-10-31 の週は別の区分（判定は全体）
    assert usdjpy["early_segment_weeks_used"] > 0


def test_ingest_without_band_or_limits_makes_no_version(tmp_path: Path) -> None:
    for unset in ({"band": None}, {"limits": None}):
        ws = complete(tmp_path / str(len(unset)) / next(iter(unset)), **unset)
        assert _run(ws, ws.root.parent, csv_bytes(_rows().values())) == 2
        assert not ws.layout.tables().exists()
        assert "未設定" in ws.stdout


def test_sealed_part_without_a_pair_fails_check10_without_counts(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    sealed = [r for r in sealed_rows(date(2024, 1, 2), date(2024, 1, 5)) if r[1] != "EUR/USD"]
    assert _run(ws, tmp_path, csv_bytes([*_rows().values(), *sealed])) == 1
    report = _failed_report(ws)
    assert report["failed_checks"] == [10]
    assert report["sealed_part"]["check10"] == "FAIL"
    assert report["research_part"]["check10_missing_symbols"] == []


# --- T14: 測るだけ --------------------------------------------------------------------------------


def test_measure_only_writes_only_the_html_even_with_band_and_limits_unset(tmp_path: Path) -> None:
    ws = workspace(tmp_path, symbol_map=dict(SPELLING))
    assert _run(ws, tmp_path, csv_bytes(_rows().values()), measure_only=True) == 0
    assert _versions(ws) == []
    pages = list((ws.layout.tables() / "_measure").glob("*/*/measure.html"))
    assert len(pages) == 1
    page = pages[0].read_text(encoding="utf-8")
    assert "検査 8" in page and "検査 7" in page
    assert "3.0000" in page  # 人工の値の比


def test_measure_only_needs_the_symbol_map(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    assert _run(ws, tmp_path, csv_bytes(_rows().values()), measure_only=True) == 2
    assert not ws.layout.tables().exists()
    assert "symbol_map" in ws.stdout


# --- 呼び出し側の Decimal のコンテキストによらないこと（Codex の 1 巡目の指摘） ---


def test_decimal_arithmetic_ignores_the_callers_context() -> None:
    with localcontext() as ctx:
        ctx.prec = 3
        assert decimal_median([Decimal("1.25"), Decimal("1.26")]) == Decimal("1.255")
        assert ratio_text(Decimal("3.1375") / Decimal("1.255")) is not None
        assert ratio_text(Decimal("123456.789")) == "123456.7890"


def test_reports_are_the_same_under_a_low_precision_caller(tmp_path: Path) -> None:
    rows = _rows()
    rows[(date(2023, 11, 8), "USD/JPY")][2] = "3.1375"  # 人工の値（比が中央値の精度に効く）
    rows[(date(2023, 11, 9), "USD/JPY")][2] = "1.26"
    rows[(date(2023, 11, 10), "USD/JPY")][2] = "1.26"  # ほかの日の中央値は 1.255（4 桁が要る）
    data = csv_bytes(rows.values())
    normal = complete(tmp_path / "a")
    assert _run(normal, tmp_path / "a", data, measure_only=True) == 0
    low = complete(tmp_path / "b")
    with localcontext() as ctx:
        ctx.prec = 3
        assert _run(low, tmp_path / "b", data, measure_only=True) == 0
    page_a = next((normal.layout.tables() / "_measure").glob("*/*/measure.html")).read_bytes()
    page_b = next((low.layout.tables() / "_measure").glob("*/*/measure.html")).read_bytes()
    assert page_a == page_b


# --- 前に書いた報告を上書きしないこと（Codex の 1 巡目の指摘） ---


def test_failed_reports_under_different_rules_are_kept_separately(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    rows = _rows()
    for (d, s), r in rows.items():
        if s == "GBP/USD" and d.weekday() == 2:
            r[2] = "7.25"
    assert _run(ws, tmp_path, csv_bytes(rows.values())) == 1
    first = list((ws.layout.tables() / "_failed").glob("*/*/check_report.json"))
    assert len(first) == 1
    before = first[0].read_bytes()
    # 同じ原ファイル・同じ規則でやり直しても、同じ中身なので通る（上書きはしない）
    assert ingest(ws.layout, ws.rules, fetch_date=FETCH_DATE, measure_only=False, out=print) == 1
    # 規則（幅）を変えてやり直すと、別の保存先に書き、前の報告は残る
    text = ws.rules.read_text(encoding="utf-8").replace('"high": "3.5"', '"high": "3.6"')
    ws.rules.write_text(text, encoding="utf-8")
    assert ingest(ws.layout, ws.rules, fetch_date=FETCH_DATE, measure_only=False, out=print) == 1
    reports = list((ws.layout.tables() / "_failed").glob("*/*/check_report.json"))
    assert len(reports) == 2
    assert first[0].read_bytes() == before


def test_a_different_report_at_the_same_place_is_not_overwritten(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    rows = list(_rows().values())
    rows.append(list(rows[0]))
    assert _run(ws, tmp_path, csv_bytes(rows)) == 1
    report = next((ws.layout.tables() / "_failed").glob("*/*/check_report.json"))
    report.write_bytes(b"{}\n")
    assert ingest(ws.layout, ws.rules, fetch_date=FETCH_DATE, measure_only=False, out=print) == 2
    assert report.read_bytes() == b"{}\n"
