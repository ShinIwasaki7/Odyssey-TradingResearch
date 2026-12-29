"""ズレの測定のツール: 検査の段（D29 §6.3.7 の U9、仮置き 65【決定】）。値はすべて人工。"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from tests.fixtures.swap_discrepancy import (
    NOW,
    PRODUCTS,
    RATE_MARKER,
    SAVED_AT,
    TFX_URL,
    Workspace,
    bis_csv,
    ok,
    tfx_year_csv,
    workspace,
    write_tfx_files,
)
from tools.ops.swap_discrepancy.stages import check, fetch_bis, receive_tfx

FETCH_DATE = "2026-12-02"


def _fetch(ws: Workspace, body: bytes) -> None:
    code = fetch_bis(
        ws.layout,
        ws.config,
        go="試験",
        refetch=False,
        now=NOW,
        transport=ok(body),
        out=ws.capture(),
    )
    assert code == 0


def _check(ws: Workspace, source: str) -> int:
    return check(ws.layout, ws.config, source=source, fetch_date=FETCH_DATE, out=ws.capture())


def _inputs(ws: Workspace, source: str) -> list[Path]:
    root = ws.layout.discrepancy() / "inputs" / source
    return sorted(root.iterdir()) if root.exists() else []


def test_bis_check_writes_a_normalized_input_with_counts(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    rates = {a: RATE_MARKER for a in ("AU", "CH", "GB", "JP", "US", "XM")}
    _fetch(ws, bis_csv(rates, extra_lines=["D,US,2019-04-20,NaN"]))
    assert _check(ws, "bis") == 0
    (directory,) = _inputs(ws, "bis")
    manifest_text = (directory / "manifest.json").read_text(encoding="utf-8")
    manifest = json.loads(manifest_text)
    assert manifest["digest"] == directory.name
    assert manifest["table"]["rows"] == 26 * 6
    assert manifest["check"]["missing_value_rows"] == {"US": 1}
    unit = {"column": "UNIT_MEASURE", "expected": "368", "checked": True}
    assert manifest["check"]["unit"] == unit
    days = (date(2023, 12, 31) - date(2017, 1, 1)).days + 1
    assert manifest["check"]["calendar_days_without_value"]["JP"] == days - 26
    assert RATE_MARKER not in manifest_text + ws.stdout
    lines = (directory / "table.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "date,area,rate"
    # やり直しても同じ識別子で、何も変えない
    assert _check(ws, "bis") == 0
    assert _inputs(ws, "bis") == [directory]


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        (["D,US,2016-12-30,1"], "OUT_OF_PERIOD"),
        (["D,US,2019-04-01,1"], "DUPLICATE"),
        (["D,NZ,2019-04-01,1"], "UNKNOWN_AREA"),
        (["D,US,2019-04-21,1e2"], "VALUE_FORMAT"),
    ],
)
def test_u9_bis_check_failures_write_nothing(
    tmp_path: Path, extra: list[str], expected: str
) -> None:
    ws = workspace(tmp_path)
    _fetch(ws, bis_csv(extra_lines=extra))
    assert _check(ws, "bis") == 1
    assert expected in ws.stdout
    assert _inputs(ws, "bis") == []


def test_u9_bis_missing_column_or_area_fails(tmp_path: Path) -> None:
    ws = workspace(tmp_path / "a")
    body = bis_csv().replace(b"REF_AREA", b"AREA")
    _fetch(ws, body)
    assert _check(ws, "bis") == 1
    assert "REF_AREA" in ws.stdout
    ws2 = workspace(tmp_path / "b")
    lines = [line for line in bis_csv().decode().splitlines() if ",CH," not in line]
    _fetch(ws2, ("\n".join(lines) + "\n").encode())
    assert _check(ws2, "bis") == 1
    assert "AREA_WITHOUT_VALUES" in ws2.stdout


def test_u9_a_tampered_raw_file_is_refused(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    _fetch(ws, bis_csv())
    raw = ws.layout.bis_raw(FETCH_DATE)
    raw.write_bytes(raw.read_bytes() + b"D,US,2019-04-22,1\n")
    assert _check(ws, "bis") == 2
    assert _inputs(ws, "bis") == []


def _receive(ws: Workspace, contents: dict[int, bytes] | None = None) -> None:
    files = write_tfx_files(ws.root.parent / "saved", contents)
    code = receive_tfx(
        ws.layout, ws.config, files=files, saved_at=SAVED_AT, url=TFX_URL, now=NOW, out=ws.capture()
    )
    assert code == 0


def test_tfx_check_normalizes_and_counts_pairs_without_values(tmp_path: Path) -> None:
    products = {k: v for k, v in PRODUCTS.items() if v != "USDCHF"}
    ws = workspace(tmp_path, product_map=products)
    contents = {y: tfx_year_csv(y, products=products) for y in range(2017, 2024)}
    contents[2018] = tfx_year_csv(
        2018,
        products=products,
        values={(date(2018, 1, 4), "USDJPY"): "", (date(2018, 1, 5), "EURJPY"): "-1.5"},
    )
    _receive(ws, contents)
    assert _check(ws, "tfx") == 0
    (directory,) = _inputs(ws, "tfx")
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["check"]["symbols_without_values"] == ["USDCHF"]
    assert manifest["check"]["missing_value_rows"] == {"USDJPY": 1}
    table = (directory / "table.csv").read_text(encoding="utf-8").splitlines()
    assert table[0] == "trade_date,symbol,value"
    assert "2018-01-05,EURJPY,-1.5" in table


def test_u9_tfx_value_format_fails(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    _receive(ws, {2019: tfx_year_csv(2019, values={(date(2019, 1, 4), "USDJPY"): "abc"})})
    assert _check(ws, "tfx") == 1
    assert "VALUE_FORMAT" in ws.stdout
    assert _inputs(ws, "tfx") == []
