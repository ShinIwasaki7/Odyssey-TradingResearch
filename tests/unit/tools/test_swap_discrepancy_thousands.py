"""くりっく 365 の値の桁区切りのコンマ（控えの第75節、D29 §6.3.7 の U19）。

「1〜3 桁 +（,3 桁）のくり返し」の正しい形のコンマだけを取り除いて十進数として読み、崩れた形は
今までどおり VALUE_FORMAT の失敗にする。取り除いた行の数を入力の記録に書く。値はすべて人工。
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from tests.fixtures.swap_discrepancy import (
    BIS_UNIT,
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
from tools.ops.swap_discrepancy.stages import check, fetch_bis, receive_tfx, tfx_value

FETCH_DATE = "2026-12-02"


# --- 読み方 ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value", "grouped"),
    [
        ("1,234", "1234", True),
        ("12,345", "12345", True),
        ("123,456,789", "123456789", True),
        ("-1,234", "-1234", True),
        ("+1,234", "1234", True),
        ("1,234.56", "1234.56", True),
        ("-12,345.5", "-12345.5", True),
        ("1,234.", "1234", True),
        ("1, 234", "1234", True),  # 中の半角の空白は今までどおり取り除く
        ("999", "999", False),
        ("-0.25", "-0.25", False),
        ("1234", "1234", False),
    ],
)
def test_the_correct_grouping_is_read(text: str, value: str, grouped: bool) -> None:
    assert tfx_value(text) == (Decimal(value), grouped)


@pytest.mark.parametrize(
    "text",
    [
        "1,23",  # 3 桁でない組
        "12,3456",
        "1,2345",
        ",123",  # 先頭のコンマ
        "1,234,",  # 末尾のコンマ
        "1,,234",
        "1234,567",  # 先頭の組が 4 桁
        "1,234,56",
        "1,234.5,6",
        "1.234,5",  # 小数部分の後のコンマ
        "-,123",
        "1，234",  # 全角のコンマ
        "１,２３４",  # 全角の数字
        "６５",  # 全角の数字だけ（読まないことにした。PR の仮置き）
        "－1,234",  # 全角のマイナス
        "1,234円",
    ],
)
def test_a_broken_grouping_is_not_read(text: str) -> None:
    assert tfx_value(text) == (None, False)


# --- 検査の段 ----------------------------------------------------------------------------------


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


def test_u19_grouped_values_are_read_and_counted_in_the_record(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    values = {(date(2019, 12, 26), s): "1" for s in SYMBOLS}
    values[(date(2019, 12, 26), "USDJPY")] = '"1,234"'
    values[(date(2019, 12, 26), "GBPJPY")] = '"-2,345.5"'
    values[(date(2019, 12, 27), "GBPJPY")] = '"12,345"'
    contents = {2019: tfx_year_csv(2019, values=values, preamble=real_preamble(2019))}
    _receive(ws, contents)
    assert _check(ws, "tfx") == 0
    (directory,) = _inputs(ws, "tfx")
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["check"]["thousands_separator_rows"] == {"GBPJPY": 2, "USDJPY": 1}
    assert manifest["check"]["failures"] == {}
    table = (directory / "table.csv").read_text(encoding="utf-8").splitlines()
    assert "2019-12-26,USDJPY,1234" in table
    assert "2019-12-26,GBPJPY,-2345.5" in table
    assert "2019-12-27,GBPJPY,12345" in table


def test_u19_without_grouped_values_the_count_is_empty(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    _receive(ws, {2019: tfx_year_csv(2019)})
    assert _check(ws, "tfx") == 0
    (directory,) = _inputs(ws, "tfx")
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["check"]["thousands_separator_rows"] == {}


@pytest.mark.parametrize(
    ("value", "shape"),
    [
        ('"1,23"', "'9,99'"),
        ('"12,3456"', "'99,9999'"),
        ('"１,２３４"', "'9,999'"),
        ("1，234", "'9，999'"),
    ],
)
def test_u19_a_broken_grouping_still_fails_with_its_shape(
    tmp_path: Path, value: str, shape: str
) -> None:
    ws = workspace(tmp_path)
    values = {(date(2019, 1, 4), s): "1" for s in SYMBOLS}
    values[(date(2019, 1, 4), "USDJPY")] = value
    _receive(ws, {2019: tfx_year_csv(2019, values=values)})
    assert _check(ws, "tfx") == 1
    assert "何も書いていない" in ws.stdout
    assert f"2019.csv USDJPY 2019-01-04 形 {shape}" in ws.stdout
    assert json.loads(next(x for x in ws.lines if x.startswith("  {")))["failures"] == {
        "VALUE_FORMAT": 1
    }
    assert _inputs(ws, "tfx") == []


# --- BIS（桁区切りは読まない。PR の仮置き） -----------------------------------------------------


@pytest.mark.parametrize("value", ['"1,234"', "２.０", "1，234"])
def test_bis_does_not_read_grouped_or_full_width_values(tmp_path: Path, value: str) -> None:
    ws = workspace(tmp_path)
    body = bis_csv(extra_lines=[f"D,AU,2019-04-20,{value},{BIS_UNIT}"])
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
    assert "VALUE_FORMAT" in ws.stdout and _inputs(ws, "bis") == []
