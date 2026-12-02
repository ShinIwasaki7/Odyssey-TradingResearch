"""くりっく 365 の CSV の前置きの 2 行「期間指定」→「通貨ペア」（控えの第66節・第69節、U17）。

実物の CSV は 1 行目が「期間指定」とその年の期間、2 行目が「通貨ペア」と引用符で囲んだ並びで、
見出しは 3 行目。前置きはこの 2 行の形だけを許し、期間が 1 月 1 日〜12 月 31 日の 1 年で、取引日の
年と合うかを検査する。通貨ペアの並びは検査に使わず、受け取りの記録に書くだけ。ほかの形の前置きは
止まる。前置きの無いファイル（見出しが 1 行目）は今までどおり通す（D29 の仮置き 93【決定】）。
値・日付・商品名はすべて人工。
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
    PAIRS_LINE,
    REPO_ROOT,
    SAVED_AT,
    SEALED_MARKER,
    SYMBOLS,
    TFX_MARKER,
    TFX_URL,
    Workspace,
    period_line,
    real_preamble,
    tfx_year_csv,
    workspace,
    write_tfx_files,
)
from tools.ops.swap_discrepancy.sources import read_tfx
from tools.ops.swap_discrepancy.stages import _check_tfx, check, receive_tfx

COLUMNS = ("商品名", "商品タイプ", "取引日", "スワップポイント")
YEARS = range(2017, 2024)
LISTED = ["USD/JPY", "EUR/JPY", "GBP/JPY", "AUD/JPY"]


def _receive(ws: Workspace, files: list[Path]) -> int:
    return receive_tfx(
        ws.layout, ws.config, files=files, saved_at=SAVED_AT, url=TFX_URL, now=NOW, out=ws.capture()
    )


def _nothing_written(ws: Workspace) -> bool:
    return not (ws.root / "data").exists() and not (ws.root / "docs").exists()


def _with_preamble(tilde: str = "～") -> dict[int, bytes]:
    return {y: tfx_year_csv(y, preamble=real_preamble(y, tilde=tilde)) for y in YEARS}


def _manifest(ws: Workspace) -> dict[str, object]:
    path = ws.layout.tfx_record_dir("2026-12-02") / "manifest.json"
    loaded: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


# --- 読み分け ----------------------------------------------------------------------------------


@pytest.mark.parametrize("tilde", ["～", "~"])
def test_the_two_preamble_lines_are_read_with_either_tilde(tilde: str) -> None:
    """区切りは全角の「～」（cp932 の 0x8160）と半角の「~」のどちらも読む。見出しは 3 行目。"""
    data = tfx_year_csv(2019, preamble=real_preamble(2019, tilde=tilde))
    parsed = read_tfx(data, COLUMNS)
    assert parsed.header_ok and parsed.preamble_problem is None
    assert parsed.header_line == 3
    assert parsed.period == (date(2019, 1, 1), date(2019, 12, 31))
    assert parsed.period_text == f"2019/01/01{tilde}2019/12/31"
    assert parsed.listed_pairs == tuple(LISTED)
    assert len(parsed.rows) == len(SYMBOLS)
    # 写しは前置きの 2 行も含めて受け取ったまま
    assert parsed.kept == data


def test_spaces_around_the_period_and_the_pairs_and_a_utf8_bom_are_allowed() -> None:
    preamble = '期間指定, 2019/01/01 ～ 2019/12/31\r\n通貨ペア,"USD/JPY, EUR/JPY "'
    data = b"\xef\xbb\xbf" + tfx_year_csv(2019, preamble=preamble, encoding="utf-8")
    parsed = read_tfx(data, COLUMNS)
    assert parsed.encoding == "utf-8" and parsed.header_ok
    assert parsed.period == (date(2019, 1, 1), date(2019, 12, 31))
    assert parsed.listed_pairs == ("USD/JPY", "EUR/JPY")
    assert parsed.kept == data


def test_line_numbers_count_the_preamble_and_rows_from_2024_are_dropped() -> None:
    data = tfx_year_csv(
        2023,
        preamble=real_preamble(2023),
        extra_lines=[
            "テストUSDJPY,通常,2023/01/05",
            f"テストUSDJPY,通常,2024/01/04,{SEALED_MARKER}",
        ],
        encoding="utf-8",
    )
    parsed = read_tfx(data, COLUMNS)
    # 1・2 行目は前置き、3 行目は見出し、4〜11 行目は 8 通貨の行、12 行目が欄の数の違う行
    assert parsed.problems == ((4 + len(SYMBOLS), "COLUMN_COUNT"),)
    assert parsed.dropped_from_2024 == 1
    assert parsed.kept.startswith(real_preamble(2023).encode() + b"\r\n")
    assert SEALED_MARKER.encode() not in parsed.kept


def test_a_file_without_a_preamble_is_read_as_before() -> None:
    """前置きの無いファイル（見出しが 1 行目）は今までどおり読む（D29 の仮置き 93【決定】）。"""
    parsed = read_tfx(tfx_year_csv(2019), COLUMNS)
    assert parsed.header_ok and parsed.header_line == 1
    assert parsed.period is None and parsed.listed_pairs is None


# --- 受け取りの段 ------------------------------------------------------------------------------


def test_seven_files_with_the_preamble_are_received_and_pass_the_check(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    contents = _with_preamble()
    assert _receive(ws, write_tfx_files(tmp_path / "saved", contents)) == 0
    manifest = _manifest(ws)
    files = manifest["files"]
    assert isinstance(files, list)
    assert [f["year"] for f in files] == list(YEARS)
    # 通貨ペアの並びは記録に書くだけ（クロス通貨が並びに無くても失敗にしない。控えの第69節）
    assert all(f["listed_pairs"] == LISTED for f in files)
    assert manifest["symbols_without_rows"] == []
    for year in YEARS:
        assert ws.layout.tfx_raw("2026-12-02", year).read_bytes() == contents[year]
    assert check(ws.layout, ws.config, source="tfx", fetch_date="2026-12-02", out=ws.capture()) == 0


def test_files_with_and_without_the_preamble_can_be_mixed(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    contents = {2017: tfx_year_csv(2017, preamble=real_preamble(2017, tilde="~"))}
    assert _receive(ws, write_tfx_files(tmp_path / "saved", contents)) == 0
    files = _manifest(ws)["files"]
    assert isinstance(files, list)
    assert [f["listed_pairs"] for f in files] == [LISTED] + [None] * 6


def _period_only(text: str) -> str:
    return f"{text}\r\n{PAIRS_LINE}"


_BROKEN: dict[str, tuple[bytes, str]] = {
    # 期間（控えの第66節）
    "the period year differs from the trade dates": (
        tfx_year_csv(2019, preamble=real_preamble(2018)),
        "'2018/01/01～2018/12/31' の年と、取引日の年 2019 が合わない",
    ),
    "half a year": (
        tfx_year_csv(2019, preamble=_period_only("期間指定,2019/01/01～2019/06/30")),
        "'2019/01/01～2019/06/30' が 1 月 1 日〜12 月 31 日の 1 年でない",
    ),
    "not from january 1": (
        tfx_year_csv(2019, preamble=_period_only("期間指定,2019/01/02～2019/12/31")),
        "1 年でない",
    ),
    "two years": (
        tfx_year_csv(2019, preamble=_period_only("期間指定,2019/01/01～2020/12/31")),
        "1 年でない",
    ),
    "no period": (tfx_year_csv(2019, preamble=_period_only("期間指定")), "の形で読めない"),
    "another separator": (
        tfx_year_csv(2019, preamble=_period_only("期間指定,2019/01/01-2019/12/31")),
        "読めなかった欄の中身は出さない",
    ),
    "the wave dash U+301C": (
        tfx_year_csv(
            2019, preamble=_period_only("期間指定,2019/01/01〜2019/12/31"), encoding="utf-8"
        ),
        "読めなかった欄の中身は出さない",
    ),
    "an impossible date": (
        tfx_year_csv(2019, preamble=_period_only("期間指定,2019/01/01～2019/12/32")),
        "の形で読めない",
    ),
    "an extra field in the period line": (
        tfx_year_csv(2019, preamble=_period_only("期間指定,2019/01/01～2019/12/31,x")),
        "欄は 2 つであること",
    ),
    # 前置きの形（控えの第69節）
    "only the period line": (
        tfx_year_csv(2019, preamble=period_line(2019)),
        "の 2 行の形でない",
    ),
    "only the pairs line": (tfx_year_csv(2019, preamble=PAIRS_LINE), "の 2 行の形でない"),
    "the two lines reversed": (
        tfx_year_csv(2019, preamble=f"{PAIRS_LINE}\r\n{period_line(2019)}"),
        "の 2 行の形でない",
    ),
    "another line instead of the pairs": (
        tfx_year_csv(2019, preamble=f"{period_line(2019)}\r\n通貨,8 通貨"),
        "の 2 行の形でない",
    ),
    "a period line and nothing else": (period_line(2019).encode("cp932"), "の 2 行の形でない"),
    "an unknown third preamble line": (
        tfx_year_csv(2019, preamble=f"{real_preamble(2019)}\r\n作成日,2026/12/02"),
        "3 行目の見出しが",
    ),
    "a wrong header after the preamble": (
        tfx_year_csv(2019, preamble=real_preamble(2019), header="商品名,取引日,スワップポイント,x"),
        "3 行目の見出しが",
    ),
    "an unknown first line": (
        tfx_year_csv(2019, preamble="作成日,2026/12/02"),
        "1 行目の見出しが",
    ),
    # 通貨ペアの並び
    "the pairs not quoted": (
        tfx_year_csv(2019, preamble=real_preamble(2019, pairs="通貨ペア,USD/JPY,EUR/JPY")),
        "「通貨ペア」の行の並びが",
    ),
    "an empty pairs field": (
        tfx_year_csv(2019, preamble=real_preamble(2019, pairs="通貨ペア,")),
        "「通貨ペア」の行の並びが",
    ),
    "a pair in another form": (
        tfx_year_csv(2019, preamble=real_preamble(2019, pairs='通貨ペア,"USD/JPY,ドル円"')),
        "「通貨ペア」の行の並びが",
    ),
}


@pytest.mark.parametrize("case", sorted(_BROKEN))
def test_u17_a_broken_or_unknown_preamble_writes_nothing(tmp_path: Path, case: str) -> None:
    data, message = _BROKEN[case]
    ws = workspace(tmp_path)
    contents = _with_preamble()
    contents[2019] = data
    assert _receive(ws, write_tfx_files(tmp_path / "saved", contents)) == 1
    assert "何も書いていない" in ws.stdout
    assert message in ws.stdout
    if "中身は出さない" in message:
        assert "2019/01/01" not in ws.stdout
    assert _nothing_written(ws)


def test_u17_failure_messages_show_no_values(tmp_path: Path) -> None:
    """失敗の文は読めた期間と列名だけを出し、値・日付・前置きの中身を出さない。"""
    ws = workspace(tmp_path)
    values = {(date(2019, 1, 4), s): TFX_MARKER for s in SYMBOLS}
    contents = _with_preamble()
    # 前置きの位置に値の行がある（見出しの違いとして止まり、数字を含む欄は伏せる）
    contents[2019] = tfx_year_csv(
        2019, values=values, preamble=f"テストUSDJPY,通常,2019/01/04,{TFX_MARKER}"
    )
    # 期間の欄に値が入っている（読めなかった欄の中身は出さない）
    contents[2021] = tfx_year_csv(2021, preamble=_period_only(f"期間指定,{TFX_MARKER}"))
    # 通貨ペアの並びに値が入っている（読めなかった欄の中身は出さない）
    contents[2022] = tfx_year_csv(
        2022, preamble=real_preamble(2022, pairs=f'通貨ペア,"USD/JPY,{TFX_MARKER}"')
    )
    # 2 行目に値の行がある（前置きの形の違い。中身は出さない）
    contents[2023] = tfx_year_csv(
        2023, preamble=f"{period_line(2023)}\r\nテストUSDJPY,通常,2023/01/04,{TFX_MARKER}"
    )
    # 期間の年が合わない（読めた期間だけを出す）
    contents[2020] = tfx_year_csv(
        2020,
        values={(date(2020, 1, 6), s): TFX_MARKER for s in SYMBOLS},
        preamble=real_preamble(2021),
    )
    assert _receive(ws, write_tfx_files(tmp_path / "saved", contents)) == 1
    assert TFX_MARKER not in ws.stdout
    assert "2019/01/04" not in ws.stdout and "2023/01/04" not in ws.stdout
    assert "['テストUSDJPY', '通常', '<数字を含む欄>', '<数字を含む欄>']" in ws.stdout
    assert "'2021/01/01～2021/12/31'" in ws.stdout
    assert "saved_2021.csv: 1 行目の「期間指定」の行の期間が" in ws.stdout
    assert "saved_2022.csv: 2 行目の「通貨ペア」の行の並びが" in ws.stdout
    assert "saved_2023.csv: 前置きの行が" in ws.stdout
    assert _nothing_written(ws)


# --- 検査の段（写しを読み直すとき） -------------------------------------------------------------


def test_the_check_stage_counts_rows_whose_year_differs_from_the_period(tmp_path: Path) -> None:
    """受け取りを通った写しは検査の段でも同じく読める。年が合わない行は検査の段でも失敗に数える。"""
    ws = workspace(tmp_path)
    calendar = load_calendar(REPO_ROOT / CALENDAR)
    ok_report, ok_rows, ok = _check_tfx(
        [("2019.csv", tfx_year_csv(2019, preamble=real_preamble(2019)))], ws.config, calendar
    )
    assert ok and "PERIOD_YEAR" not in ok_report["failures"] and len(ok_rows) == len(SYMBOLS)
    report, _rows, passed = _check_tfx(
        [("2019.csv", tfx_year_csv(2019, preamble=real_preamble(2018)))], ws.config, calendar
    )
    assert not passed
    assert report["failures"]["PERIOD_YEAR"] == len(SYMBOLS)


def test_the_check_stage_refuses_a_copy_with_only_the_period_line(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    calendar = load_calendar(REPO_ROOT / CALENDAR)
    report, _rows, passed = _check_tfx(
        [("2019.csv", tfx_year_csv(2019, preamble=period_line(2019)))], ws.config, calendar
    )
    assert not passed and report["failures"]["HEADER_OR_ENCODING"] == 1
