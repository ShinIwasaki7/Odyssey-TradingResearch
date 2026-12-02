"""くりっく 365 の CSV の 1 行目の前置きの行「期間指定」（控えの第66節、D29 §6.3.7 の U17）。

実物の CSV は 1 行目が「期間指定」とその年の期間で、見出しは 2 行目。前置きの行が「期間指定」の
ときだけ読み飛ばし、期間が 1 月 1 日〜12 月 31 日の 1 年で、取引日の年と合うかを検査する。ほかの
形の前置きは止まる。値・日付・商品名はすべて人工。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from odyssey_fx.app.config.calendars import load_calendar
from tests.fixtures.swap_discrepancy import (
    CALENDAR,
    NOW,
    REPO_ROOT,
    SAVED_AT,
    SEALED_MARKER,
    SYMBOLS,
    TFX_MARKER,
    TFX_URL,
    Workspace,
    period_line,
    tfx_year_csv,
    workspace,
    write_tfx_files,
)
from tools.ops.swap_discrepancy.sources import read_tfx
from tools.ops.swap_discrepancy.stages import _check_tfx, check, receive_tfx

COLUMNS = ("商品名", "商品タイプ", "取引日", "スワップポイント")
YEARS = range(2017, 2024)


def _receive(ws: Workspace, files: list[Path]) -> int:
    return receive_tfx(
        ws.layout, ws.config, files=files, saved_at=SAVED_AT, url=TFX_URL, now=NOW, out=ws.capture()
    )


def _nothing_written(ws: Workspace) -> bool:
    return not (ws.root / "data").exists() and not (ws.root / "docs").exists()


def _with_period(tilde: str = "～") -> dict[int, bytes]:
    return {y: tfx_year_csv(y, preamble=period_line(y, tilde=tilde)) for y in YEARS}


# --- 読み分け ----------------------------------------------------------------------------------


@pytest.mark.parametrize("tilde", ["～", "~"])
def test_the_period_line_is_read_with_either_tilde(tilde: str) -> None:
    """区切りは全角の「～」（cp932 の 0x8160）と半角の「~」のどちらも読む。"""
    data = tfx_year_csv(2019, preamble=period_line(2019, tilde=tilde))
    parsed = read_tfx(data, COLUMNS)
    assert parsed.header_ok and parsed.preamble_problem is None
    assert parsed.period == (date(2019, 1, 1), date(2019, 12, 31))
    assert parsed.period_text == f"2019/01/01{tilde}2019/12/31"
    assert len(parsed.rows) == len(SYMBOLS)
    # 写しは前置きの行も含めて受け取ったまま
    assert parsed.kept == data


def test_spaces_around_the_period_and_a_utf8_bom_are_allowed() -> None:
    body = tfx_year_csv(2019, preamble="期間指定, 2019/01/01 ～ 2019/12/31", encoding="utf-8")
    data = b"\xef\xbb\xbf" + body
    parsed = read_tfx(data, COLUMNS)
    assert parsed.encoding == "utf-8" and parsed.header_ok
    assert parsed.period == (date(2019, 1, 1), date(2019, 12, 31))
    assert parsed.kept == data


def test_line_numbers_count_the_period_line_and_rows_from_2024_are_dropped() -> None:
    data = tfx_year_csv(
        2023,
        preamble=period_line(2023),
        extra_lines=[
            "テストUSDJPY,通常,2023/01/05",
            f"テストUSDJPY,通常,2024/01/04,{SEALED_MARKER}",
        ],
        encoding="utf-8",
    )
    parsed = read_tfx(data, COLUMNS)
    # 1 行目は期間、2 行目は見出し、3〜10 行目は 8 通貨の行、11 行目が欄の数の違う行
    assert parsed.problems == ((3 + len(SYMBOLS), "COLUMN_COUNT"),)
    assert parsed.dropped_from_2024 == 1
    assert parsed.kept.startswith(period_line(2023).encode() + b"\r\n")
    assert SEALED_MARKER.encode() not in parsed.kept


def test_a_file_without_the_period_line_is_read_as_before() -> None:
    """前置きの無いファイル（見出しが 1 行目）は今までどおり読む（PR 本文の仮置き 1）。"""
    parsed = read_tfx(tfx_year_csv(2019), COLUMNS)
    assert parsed.header_ok and parsed.period is None and parsed.period_text is None


# --- 受け取りの段 ------------------------------------------------------------------------------


def test_seven_files_with_the_period_line_are_received_and_pass_the_check(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    contents = _with_period()
    assert _receive(ws, write_tfx_files(tmp_path / "saved", contents)) == 0
    manifest = json.loads(
        (ws.layout.tfx_record_dir("2026-12-02") / "manifest.json").read_text(encoding="utf-8")
    )
    assert [f["year"] for f in manifest["files"]] == list(YEARS)
    for year in YEARS:
        assert ws.layout.tfx_raw("2026-12-02", year).read_bytes() == contents[year]
    assert check(ws.layout, ws.config, source="tfx", fetch_date="2026-12-02", out=ws.capture()) == 0


def test_files_with_and_without_the_period_line_can_be_mixed(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    contents = {2017: tfx_year_csv(2017, preamble=period_line(2017, tilde="~"))}
    assert _receive(ws, write_tfx_files(tmp_path / "saved", contents)) == 0


_BROKEN: dict[str, tuple[bytes, str]] = {
    "the period year differs from the trade dates": (
        tfx_year_csv(2019, preamble=period_line(2018)),
        "'2018/01/01～2018/12/31' の年と、取引日の年 2019 が合わない",
    ),
    "half a year": (
        tfx_year_csv(2019, preamble="期間指定,2019/01/01～2019/06/30"),
        "'2019/01/01～2019/06/30' が 1 月 1 日〜12 月 31 日の 1 年でない",
    ),
    "not from january 1": (
        tfx_year_csv(2019, preamble="期間指定,2019/01/02～2019/12/31"),
        "1 年でない",
    ),
    "two years": (
        tfx_year_csv(2019, preamble="期間指定,2019/01/01～2020/12/31"),
        "1 年でない",
    ),
    "no period": (tfx_year_csv(2019, preamble="期間指定"), "の形で読めない"),
    "another separator": (
        tfx_year_csv(2019, preamble="期間指定,2019/01/01-2019/12/31"),
        "読めなかった欄の中身は出さない",
    ),
    "the wave dash U+301C": (
        tfx_year_csv(2019, preamble="期間指定,2019/01/01〜2019/12/31", encoding="utf-8"),
        "読めなかった欄の中身は出さない",
    ),
    "an impossible date": (
        tfx_year_csv(2019, preamble="期間指定,2019/01/01～2019/12/32"),
        "の形で読めない",
    ),
    "an extra field": (
        tfx_year_csv(2019, preamble="期間指定,2019/01/01～2019/12/31,x"),
        "欄は 2 つであること",
    ),
    "an unknown preamble": (
        tfx_year_csv(2019, preamble="作成日,2026/12/02"),
        "1 行目の見出しが",
    ),
    "a second preamble line after the period": (
        tfx_year_csv(2019, preamble=period_line(2019) + "\r\n通貨,8 通貨"),
        "2 行目の見出しが",
    ),
    "a wrong header after the period": (
        tfx_year_csv(2019, preamble=period_line(2019), header="商品名,取引日,スワップポイント,x"),
        "2 行目の見出しが",
    ),
}


@pytest.mark.parametrize("case", sorted(_BROKEN))
def test_u17_a_broken_or_unknown_preamble_writes_nothing(tmp_path: Path, case: str) -> None:
    data, message = _BROKEN[case]
    ws = workspace(tmp_path)
    contents = _with_period()
    contents[2019] = data
    assert _receive(ws, write_tfx_files(tmp_path / "saved", contents)) == 1
    assert "何も書いていない" in ws.stdout
    assert message in ws.stdout
    if "中身は出さない" in message:
        assert "2019/01/01" not in ws.stdout
    assert _nothing_written(ws)


def test_u17_failure_messages_show_no_values(tmp_path: Path) -> None:
    """失敗の文は期間の文字列と列名だけを出し、値・日付を出さない。"""
    ws = workspace(tmp_path)
    values = {(date(2019, 1, 4), s): TFX_MARKER for s in SYMBOLS}
    contents = _with_period()
    # 前置きの位置に値の行がある（見出しの違いとして止まり、数字を含む欄は伏せる）
    contents[2019] = tfx_year_csv(
        2019, values=values, preamble=f"テストUSDJPY,通常,2019/01/04,{TFX_MARKER}"
    )
    # 期間の欄に値が入っている（読めなかった欄の中身は出さない。Codex の 1 巡目の指摘）
    contents[2021] = tfx_year_csv(2021, preamble=f"期間指定,{TFX_MARKER}")
    # 期間の年が合わない（期間の文字列だけを出す）
    contents[2020] = tfx_year_csv(
        2020,
        values={(date(2020, 1, 6), s): TFX_MARKER for s in SYMBOLS},
        preamble=period_line(2021),
    )
    assert _receive(ws, write_tfx_files(tmp_path / "saved", contents)) == 1
    assert TFX_MARKER not in ws.stdout
    assert "2019/01/04" not in ws.stdout
    assert "['テストUSDJPY', '通常', '<数字を含む欄>', '<数字を含む欄>']" in ws.stdout
    assert "'2021/01/01～2021/12/31'" in ws.stdout
    assert "saved_2021.csv: 1 行目の「期間指定」の行の期間が" in ws.stdout
    assert _nothing_written(ws)


# --- 検査の段（写しを読み直すとき） -------------------------------------------------------------


def test_the_check_stage_counts_rows_whose_year_differs_from_the_period(tmp_path: Path) -> None:
    """受け取りを通った写しは検査の段でも同じく読める。年が合わない行は検査の段でも失敗に数える。"""
    ws = workspace(tmp_path)
    calendar = load_calendar(REPO_ROOT / CALENDAR)
    ok_report, ok_rows, ok = _check_tfx(
        [("2019.csv", tfx_year_csv(2019, preamble=period_line(2019)))], ws.config, calendar
    )
    assert ok and "PERIOD_YEAR" not in ok_report["failures"] and len(ok_rows) == len(SYMBOLS)
    report, _rows, passed = _check_tfx(
        [("2019.csv", tfx_year_csv(2019, preamble=period_line(2018)))], ws.config, calendar
    )
    assert not passed
    assert report["failures"]["PERIOD_YEAR"] == len(SYMBOLS)
