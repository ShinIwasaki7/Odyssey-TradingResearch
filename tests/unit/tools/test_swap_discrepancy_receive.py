"""ズレの測定のツール: くりっく 365 の受け取りの段（D29 §6.3.7 の U2・U7・U15、仮置き 75・76）。

人間が保存する 7 本の代わりに、人工の CSV をテストの中で作る。値と商品名はすべて人工。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest

from tests.fixtures.swap_discrepancy import (
    NOW,
    PRODUCTS,
    SAVED_AT,
    SEALED_MARKER,
    TFX_URL,
    Workspace,
    tfx_year_csv,
    workspace,
    write_tfx_files,
)
from tools.ops.swap_discrepancy.stages import check, receive_tfx


def _receive(ws: Workspace, files: list[Path]) -> int:
    return receive_tfx(
        ws.layout, ws.config, files=files, saved_at=SAVED_AT, url=TFX_URL, now=NOW, out=ws.capture()
    )


def _written(ws: Workspace) -> list[Path]:
    return sorted(p for p in (ws.root / "data").rglob("*") if p.is_file()) + sorted(
        p for p in (ws.root / "docs").rglob("*") if p.is_file()
    )


def test_seven_files_are_received_in_one_run(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    files = write_tfx_files(tmp_path / "saved")
    assert _receive(ws, list(reversed(files))) == 0
    manifest = json.loads(
        (ws.layout.tfx_record_dir("2026-12-02") / "manifest.json").read_text(encoding="utf-8")
    )
    assert [f["year"] for f in manifest["files"]] == list(range(2017, 2024))
    assert all(f["encoding"] == "cp932" for f in manifest["files"])
    assert manifest["saved"]["saved_at"]["kind"] == "HUMAN_DECLARED"
    assert manifest["saved"]["url"] == TFX_URL
    assert sorted(p["symbol"] for p in manifest["products"]) == sorted(PRODUCTS.values())
    assert manifest["symbols_without_rows"] == []
    for year in range(2017, 2024):
        assert ws.layout.tfx_raw("2026-12-02", year).read_bytes() == tfx_year_csv(year)
    # 同じ 7 本でやり直しても何も変えない
    assert _receive(ws, files) == 0


def test_an_unset_product_map_prints_the_names_and_writes_nothing(tmp_path: Path) -> None:
    ws = workspace(tmp_path, product_map=None)
    assert _receive(ws, write_tfx_files(tmp_path / "saved")) == 1
    assert "テストUSDJPY" in ws.stdout
    assert "product_map" in ws.stdout
    assert not (ws.root / "data").exists() and not (ws.root / "docs").exists()


def test_a_pair_missing_from_the_files_is_not_a_failure(tmp_path: Path) -> None:
    """くりっく 365 に無い通貨ペアは失敗にせず「C 無し」（仮置き 65【決定】）。"""
    products = {k: v for k, v in PRODUCTS.items() if v != "USDCHF"}
    ws = workspace(tmp_path, product_map=products)
    contents = {y: tfx_year_csv(y, products=products) for y in range(2017, 2024)}
    assert _receive(ws, write_tfx_files(tmp_path / "saved", contents)) == 0
    manifest = json.loads(
        (ws.layout.tfx_record_dir("2026-12-02") / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["symbols_without_rows"] == ["USDCHF"]


def _two_years() -> bytes:
    return tfx_year_csv(
        2019, values={(date(2019, 12, 30), "USDJPY"): "1", (date(2020, 1, 6), "USDJPY"): "1"}
    )


_BROKEN: dict[str, Callable[[], dict[int, bytes]]] = {
    "wrong header": lambda: {2018: tfx_year_csv(2018, header="商品名,取引日,スワップポイント,x")},
    "two years in one file": lambda: {2019: _two_years()},
    "a year is missing": lambda: {2021: tfx_year_csv(2020)},
    "duplicate product and date": lambda: {
        2017: tfx_year_csv(2017, extra_lines=["テストUSDJPY,通常,2017/01/04,2"])
    },
    "unmapped product (large)": lambda: {
        2022: tfx_year_csv(2022, extra_lines=["テストUSDJPYラージ,ラージ,2022/01/05,1"])
    },
    "unreadable date": lambda: {
        2023: tfx_year_csv(2023, extra_lines=["テストUSDJPY,通常,2023/13/40,1"])
    },
    "column count": lambda: {
        2020: tfx_year_csv(2020, extra_lines=["テストUSDJPY,通常,2020/01/06"])
    },
    "before 2017": lambda: {2017: tfx_year_csv(2017, values={(date(2016, 12, 30), "USDJPY"): "1"})},
}


@pytest.mark.parametrize("case", sorted(_BROKEN))
def test_u15_any_failed_check_writes_nothing(tmp_path: Path, case: str) -> None:
    ws = workspace(tmp_path)
    files = write_tfx_files(tmp_path / "saved", _BROKEN[case]())
    assert _receive(ws, files) == 1
    assert "何も書いていない" in ws.stdout
    assert not (ws.root / "data").exists() and not (ws.root / "docs").exists()


def test_u15_the_same_file_twice_is_refused(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    files = write_tfx_files(tmp_path / "saved")
    assert _receive(ws, [*files, files[0]]) == 2
    assert not (ws.root / "data").exists()


def test_u2_rows_from_2024_are_dropped_counted_and_stop_the_check(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    late = tfx_year_csv(
        2023, extra_lines=[f"テストUSDJPY,通常,2024/01/04,{SEALED_MARKER}"], encoding="utf-8"
    )
    files = write_tfx_files(tmp_path / "saved", {2023: late})
    assert _receive(ws, files) == 1
    copy = ws.layout.tfx_raw("2026-12-02", 2023).read_bytes()
    assert SEALED_MARKER.encode() not in copy and b"2024/" not in copy
    manifest_path = ws.layout.tfx_record_dir("2026-12-02") / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["out_of_range_rows"] is True
    assert manifest["rows_dropped_from_2024_01_01"] == 1
    assert SEALED_MARKER not in manifest_path.read_text(encoding="utf-8") + ws.stdout
    assert check(ws.layout, ws.config, source="tfx", fetch_date="2026-12-02", out=ws.capture()) == 1
    assert not ws.layout.discrepancy().exists()


def test_u7_an_existing_copy_with_other_content_is_not_overwritten(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    copy = ws.layout.tfx_raw("2026-12-02", 2019)
    copy.parent.mkdir(parents=True)
    copy.write_bytes(b"other")
    assert _receive(ws, write_tfx_files(tmp_path / "saved")) == 2
    assert copy.read_bytes() == b"other"
    assert [p.name for p in _written(ws)] == ["2019.csv"]


def test_saved_at_needs_an_offset(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    files = write_tfx_files(tmp_path / "saved")
    code = receive_tfx(
        ws.layout,
        ws.config,
        files=files,
        saved_at="2026-12-02T09:00:00",
        url=TFX_URL,
        now=NOW,
        out=ws.capture(),
    )
    assert code == 2


def test_files_with_the_same_name_in_different_folders_are_kept_apart(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    files = []
    for year in range(2017, 2024):
        folder = tmp_path / f"download_{year}"
        folder.mkdir()
        path = folder / "swap.csv"
        path.write_bytes(tfx_year_csv(year))
        files.append(path)
    assert _receive(ws, files) == 0
    for year in range(2017, 2024):
        assert ws.layout.tfx_raw("2026-12-02", year).read_bytes() == tfx_year_csv(year)
