"""検査の段が、数値として読めない値の行の場所と「形」を出す（控えの第73節、D29 §6.3.7 の U18）。

形は数字（半角・全角など `str.isdigit` が真の字）をすべて「9」に置き換えた文字列で、値そのものは
出さない。値・日付・商品名はすべて人工。
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.fixtures.swap_discrepancy import (
    NOW,
    SAVED_AT,
    SYMBOLS,
    TFX_URL,
    Workspace,
    bis_csv,
    ok,
    real_preamble,
    tfx_year_csv,
    workspace,
    write_tfx_files,
)
from tools.ops.swap_discrepancy.stages import (
    SHAPE_MAX_CHARS,
    SHAPES_SHOWN,
    UNREADABLE_ROWS_SHOWN,
    check,
    fetch_bis,
    receive_tfx,
    value_shape,
)

FETCH_DATE = "2026-12-02"
#: Unicode の中で `str.isdigit` が真の字のすべて（半角・全角・ほかの文字の数字・上付きなど）。
ALL_DIGITS = "".join(chr(c) for c in range(0x110000) if chr(c).isdigit())


def _no_digit_but_nine(text: str) -> bool:
    return all(ch == "9" for ch in text if ch.isdigit())


# --- 形の作り方 --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "shape"),
    [
        ("－1.5", "－9.9"),  # 全角のマイナス
        ("1,234.5", "9,999.9"),  # 桁の区切りのコンマ
        ("△0.25", "△9.99"),  # 記号
        ("＋１２．３", "＋99．9"),  # 全角の数字と記号
        ("1　2", "9　9"),  # 全角の空白
        ("1\t2", "9\t9"),  # タブ
        ("12.5円", "99.9円"),
        ("-", "-"),
        ("―", "―"),
        ("abc", "abc"),
    ],
)
def test_the_shape_replaces_every_digit_with_nine(value: str, shape: str) -> None:
    assert value_shape(value) == (shape, len(value))


def test_every_unicode_digit_becomes_nine() -> None:
    """元の数字が 1 つも残らない: Unicode の数字のどれもが「9」になる。"""
    assert len(ALL_DIGITS) > 100 and "０" in ALL_DIGITS and "²" in ALL_DIGITS
    for ch in ALL_DIGITS:
        assert value_shape(ch) == ("9", 1)
    shape, length = value_shape(ALL_DIGITS[: SHAPE_MAX_CHARS - 2] + "-.")
    assert shape == "9" * (SHAPE_MAX_CHARS - 2) + "-." and length == SHAPE_MAX_CHARS


@given(st.text(max_size=60))
def test_no_original_digit_remains_in_any_shape(text: str) -> None:
    shape, length = value_shape(text)
    assert length == len(text)
    assert len(shape) == min(len(text), SHAPE_MAX_CHARS)
    assert _no_digit_but_nine(shape)
    # 数字でない字はそのまま、数字は位置を変えずに 9 になる
    for original, shaped in zip(text, shape, strict=False):
        assert shaped == ("9" if original.isdigit() else original)


def test_a_long_value_is_cut() -> None:
    shape, length = value_shape("－" + "1" * 30)
    assert shape == "－" + "9" * (SHAPE_MAX_CHARS - 1) and length == 31


# --- 検査の段（くりっく 365） -------------------------------------------------------------------


def _receive(ws: Workspace, contents: dict[int, bytes]) -> None:
    files = write_tfx_files(ws.root.parent / "saved", contents)
    code = receive_tfx(
        ws.layout, ws.config, files=files, saved_at=SAVED_AT, url=TFX_URL, now=NOW, out=ws.capture()
    )
    assert code == 0


def _check(ws: Workspace, source: str) -> int:
    return check(ws.layout, ws.config, source=source, fetch_date=FETCH_DATE, out=ws.capture())


def _inputs(ws: Workspace, source: str) -> list[Path]:
    root = ws.layout.discrepancy() / "inputs" / source
    return sorted(root.iterdir()) if root.exists() else []


def test_u18_tfx_unreadable_values_show_the_place_and_shape_but_no_value(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    values = {(date(2019, 1, 4), s): "1" for s in SYMBOLS}
    values[(date(2019, 1, 4), "USDJPY")] = "－4.3217"
    values[(date(2019, 1, 7), "EURJPY")] = '"5,67.1"'
    values[(date(2019, 1, 8), "GBPJPY")] = "＋６．５"
    values[(date(2019, 1, 9), "AUDJPY")] = "△0.7"
    contents = {2019: tfx_year_csv(2019, values=values, preamble=real_preamble(2019))}
    _receive(ws, contents)
    assert _check(ws, "tfx") == 1
    out = ws.stdout
    assert "何も書いていない" in out and _inputs(ws, "tfx") == []
    assert "数値として読めない値の行: 4 行" in out
    assert "2019.csv USDJPY 2019-01-04 形 '－9.9999'" in out
    assert "2019.csv EURJPY 2019-01-07 形 '9,99.9'" in out
    assert "2019.csv GBPJPY 2019-01-08 形 '＋9．9'" in out
    assert "2019.csv AUDJPY 2019-01-09 形 '△9.9'" in out
    assert "形ごとの行の数（4 種類）" in out
    # 値そのもの（元の数字の並び）はどこにも出ない
    for value in ("4.3217", "4,3217", "5,67", "67.1", "６．５", "0.7"):
        assert value not in out
    # 報告（JSON の行）には形を入れない（記録の形は変えない）
    report_line = next(line for line in ws.lines if line.startswith("  {"))
    assert "形" not in report_line and json.loads(report_line)["failures"]["VALUE_FORMAT"] == 4


def test_u18_the_rows_and_shapes_shown_are_capped(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    total = UNREADABLE_ROWS_SHOWN + 10
    first = date(2019, 1, 1)
    values = {
        (first + timedelta(days=i + 1), "USDJPY"): "－"
        + "1" * (1 + i % 13)
        + ("" if (i // 13) % 2 == 0 else "%")
        for i in range(total)
    }
    # 最初の日に長すぎる値（形は切って出す）
    values[(first, "USDJPY")] = "－" + "1" * 30
    contents = {2019: tfx_year_csv(2019, values=values)}
    _receive(ws, contents)
    assert _check(ws, "tfx") == 1
    out = ws.stdout
    assert f"数値として読めない値の行: {total + 1} 行" in out
    assert sum(1 for line in ws.lines if " 形 '" in line) == UNREADABLE_ROWS_SHOWN
    assert f"…ほか {total + 1 - UNREADABLE_ROWS_SHOWN} 行（出していない）" in out
    # 13 × 2 = 26 種類と、切った 1 種類
    assert "形ごとの行の数（27 種類）" in out and f"ほか {27 - SHAPES_SHOWN} 種類" in out
    assert "1" * 30 not in out
    cut = "9" * (SHAPE_MAX_CHARS - 1)
    assert f"2019-01-01 形 '－{cut}'（全 31 字のうち先頭 {SHAPE_MAX_CHARS} 字）" in out


def test_u18_a_passing_check_writes_the_same_record_as_before(tmp_path: Path) -> None:
    """読めない値が無ければ形の行を出さず、記録（manifest.json）に形を足さない。

    記録の項目は、桁区切りの行の数（控えの第75節で足した）のほかは今までどおり。
    """
    ws = workspace(tmp_path)
    _receive(ws, {2019: tfx_year_csv(2019, preamble=real_preamble(2019))})
    assert _check(ws, "tfx") == 0
    assert "数値として読めない値の行" not in ws.stdout
    (directory,) = _inputs(ws, "tfx")
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert sorted(manifest["check"]) == [
        "failures",
        "missing_value_rows",
        "rows_on_non_trading_days",
        "rows_used",
        "symbols_without_values",
        "thousands_separator_rows",
        "trading_days_without_value",
    ]


# --- 検査の段（BIS。同じ形で出す） -------------------------------------------------------------


def test_u18_bis_unreadable_values_show_the_place_and_shape(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    body = bis_csv(extra_lines=["D,AU,2019-04-20,－7.25", "D,US,2019-04-21,2.5%"])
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
    assert _check(ws, "bis") == 1
    out = ws.stdout
    assert "数値として読めない値の行: 2 行" in out
    assert "BIS AU 2019-04-20 形 '－9.99'" in out
    assert "BIS US 2019-04-21 形 '9.9%'" in out
    assert "7.25" not in out and "2.5%" not in out
    assert _inputs(ws, "bis") == []
