"""封印の部分の検査と区切り（`marketdata.application.swap_sealed_intake`。D29 §3.9.5・§3.9.6）。

人工の CSV だけを使う（値の列には目印の値）。第3.9.10節の W4（区切り）・W6（値を出さない。検査の失敗
の結果と例外の文）・W10（通信）と、検査 1・2・3・10 の失敗で何も作らないこと、検査 7・9 は警告の有無
だけを出すことを確かめる。研究の期間の検査が移す前と同じことはツールのテスト（`test_swap_ingest_*.py`）。
"""

from __future__ import annotations

import ast
import hashlib
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from odyssey_fx.app.config.calendars import load_calendar
from odyssey_fx.common.time import UtcTime
from odyssey_fx.marketdata.application.swap_sealed_intake import (
    CHECK_FAIL,
    CHECK_PASS,
    SealedBuild,
    build_sealed_part,
)
from odyssey_fx.marketdata.domain.access import SealedAccessBoundaries
from odyssey_fx.marketdata.domain.errors import SealedSwapStop
from odyssey_fx.marketdata.domain.swap_checks import trading_day_end_moments
from odyssey_fx.marketdata.domain.swap_source import parse_source
from tests.fixtures.swap_ingest import SEALED_MARKER, SPELLING, SYMBOLS, csv_bytes

REPO_ROOT = Path(__file__).resolve().parents[3]
CALENDAR_V2 = load_calendar(REPO_ROOT / "configs" / "calendars" / "fx_ny17_oanda_v2.yaml")
#: 人工の取得の開始時点（2024-01-14 の日曜 17:00 ニューヨーク = 22:00Z）。
BOUNDARIES = SealedAccessBoundaries(acquisition_start=UtcTime.parse("2024-01-14T22:00:00Z"))
LIMITS = {s: Decimal("1000") for s in SYMBOLS}
RESEARCH_ROW = ["2023-12-29", "USD/JPY", "1.25", "-1.5"]


def _days(first: date, last: date) -> list[date]:
    return [day for day, _ in trading_day_end_moments(CALENDAR_V2, first, last)]


def _rows(first: date, last: date, value: str = SEALED_MARKER) -> list[list[str]]:
    return [[d.isoformat(), s, value, value] for d in _days(first, last) for s in SPELLING]


def _sealed_hash(data: bytes) -> str:
    return parse_source(data).sealed_sha256


def _build(data: bytes, **overrides: object) -> SealedBuild:
    kwargs: dict[str, object] = {
        "expected_sealed_sha256": _sealed_hash(data),
        "symbols": SYMBOLS,
        "symbol_map": dict(SPELLING),
        "abs_limits": LIMITS,
        "assumed_until": date(2020, 5, 1),
        "calendar": CALENDAR_V2,
        "boundaries": BOUNDARIES,
    }
    kwargs.update(overrides)
    return build_sealed_part(data, **kwargs)  # type: ignore[arg-type]


def _weeks(build: SealedBuild, symbol: str = "USDJPY") -> list[tuple[str, str, int]]:
    assert build.ingested is not None
    return [
        (e.access_class, e.week_start, e.rows)
        for e in build.ingested.partitions
        if e.symbol == symbol
    ]


# --- W4 区切り ----------------------------------------------------------------------------------


def test_rows_are_split_by_class_and_trading_week_like_the_price_partitions() -> None:
    data = csv_bytes([RESEARCH_ROW, *_rows(date(2024, 1, 2), date(2024, 1, 26))])
    build = _build(data)
    assert build.checks.passed
    # 最初の partition は 2024-01-01T00:00Z に切る。取得の開始時点（日曜 17:00）で区分が変わる。
    assert _weeks(build) == [
        ("FORWARD_HOLDOUT", "20240114T2200Z", 10),
        ("FORWARD_HOLDOUT", "20240121T2200Z", 10),
        ("HOLDOUT_SINCE_2024", "20240101T0000Z", 8),  # 1/1 は休場（版 2）。1/2〜1/5 の 4 日
        ("HOLDOUT_SINCE_2024", "20240107T2200Z", 10),
    ]
    assert len(build.files) == 8 * 4


def test_the_friday_rollover_stays_in_its_week_and_the_dst_week_starts_at_21z() -> None:
    data = csv_bytes([RESEARCH_ROW, *_rows(date(2024, 3, 4), date(2024, 3, 15))])
    build = _build(data)
    weeks = {w for _, w, _ in _weeks(build)}
    # 夏時間の切り替え（2024-03-10）の後の週の始まりは日曜 17:00 EDT = 21:00Z。行は 2024-01-01 から
    # 数える（無い日は 0 で埋める）ので、CSV の最後の日の週で終わる。
    assert {"20240303T2200Z", "20240310T2100Z"} <= weeks
    assert max(weeks) == "20240310T2100Z"
    # 金曜（3/8）の日替わり（22:00Z）はその週に入る（価格の partition の週の始まりと同じ関数）。
    moment = dict(trading_day_end_moments(CALENDAR_V2, date(2024, 3, 8), date(2024, 3, 8)))[
        date(2024, 3, 8)
    ]
    period = BOUNDARIES.partition_period(
        BOUNDARIES.classify(UtcTime.parse("2024-03-08T21:59:00Z"), moment), moment
    )
    assert period.start == UtcTime.parse("2024-03-03T22:00:00Z")


def test_missing_and_zero_values_are_filled_and_the_last_week_ends_with_the_csv() -> None:
    rows = _rows(date(2024, 1, 2), date(2024, 1, 12))
    rows = [r for r in rows if not (r[0] == "2024-01-09" and r[1] == "EUR/USD")]  # 検査 4
    rows = [r if r[0] != "2024-01-10" else [r[0], r[1], "0", r[3]] for r in rows]  # 検査 6
    data = csv_bytes([RESEARCH_ROW, *rows])
    build = _build(data)
    assert build.checks.passed
    # 行の数は取引日の終わり × 2 のまま（0 で埋めた行も行）。CSV の最後の日（1/12）の週で終わる。
    assert _weeks(build, "EURUSD") == [
        ("HOLDOUT_SINCE_2024", "20240101T0000Z", 8),
        ("HOLDOUT_SINCE_2024", "20240107T2200Z", 10),
    ]
    body = next(
        f.data for f in build.files if f.entry.symbol == "EURUSD" and "0107" in f.entry.week_start
    )
    assert b"2024-01-09,EURUSD,LONG,0,true\n" in body
    assert b"2024-01-10,EURUSD,LONG,0,true\n" in body
    assert build.files[0].entry.sha256 == hashlib.sha256(build.files[0].data).hexdigest()


# --- 片方の向きだけが空欄の行（D29 §3.3 の 2027-01-01 の注記）------------------------------------


def _with_texts(long_text: str, short_text: str) -> bytes:
    """2024-01-09 の EUR/USD の値の欄だけを差し替えた人工の CSV。"""
    rows = _rows(date(2024, 1, 2), date(2024, 1, 12))
    return csv_bytes(
        [RESEARCH_ROW]
        + [
            [*r[:2], long_text, short_text] if r[:2] == ["2024-01-09", "EUR/USD"] else r
            for r in rows
        ]
    )


@pytest.mark.parametrize(
    ("blank", "zero", "lines"),
    [
        (("", "-2.5"), ("0", "-2.5"), ("LONG,0,true", "SHORT,-2.5,false")),
        (("2.5", ""), ("2.5", "0"), ("LONG,2.5,false", "SHORT,0,true")),
    ],
    ids=["long", "short"],
)
def test_one_blank_side_is_filled_like_a_zero_without_any_trace_in_the_checks(
    blank: tuple[str, str], zero: tuple[str, str], lines: tuple[str, str]
) -> None:
    build = _build(_with_texts(*blank))
    assert build.checks.passed
    body = b"".join(f.data for f in build.files if f.entry.symbol == "EURUSD").decode()
    for line in lines:
        assert f"2024-01-09,EURUSD,{line}\n" in body
    # 出してよい結果も書き出すファイルも、0 と書かれた CSV と同じ（空欄の件数・日付は出ない）。
    same = _build(_with_texts(*zero))
    assert (build.checks, build.ingested, build.files) == (same.checks, same.ingested, same.files)
    shown = repr(build) + str(build.checks.record())
    assert "2024-01-09" not in shown and "2.5" not in shown


# --- 検査 7・9（警告の有無だけ。D29-25 (a)）------------------------------------------------------


def test_the_warning_checks_give_only_a_yes_or_no() -> None:
    plain = _build(csv_bytes([RESEARCH_ROW, *_rows(date(2024, 1, 2), date(2024, 1, 5), "-2.5")]))
    assert (plain.checks.check7, plain.checks.check9) == ("NO_WARNING", "NO_WARNING")
    big = _build(csv_bytes([RESEARCH_ROW, *_rows(date(2024, 1, 2), date(2024, 1, 5), "5000")]))
    assert (big.checks.check7, big.checks.check9) == ("WARNING", "WARNING")
    assert big.checks.passed  # 警告では止めない
    assert set(big.checks.record()) == {"1", "2", "3", "7", "9", "10"}


# --- 失敗の検査（何も作らない。値・日付・行番号・形を出さない）----------------------------------


def _failing_cases() -> dict[str, bytes]:
    rows = _rows(date(2024, 1, 2), date(2024, 1, 12))
    bad_value = [
        r if r[0] != "2024-01-09" or r[1] != "USD/JPY" else [r[0], r[1], "9x.5", r[3]] for r in rows
    ]
    texts = {  # 両方の空欄と、片方が空欄で残りが読めない値・空白の文字だけの欄
        "check1_both_blank": ("", ""),
        "check1_space": (" ", SEALED_MARKER),
        "check1_blank_and_space": ("", " "),
        "check1_blank_and_bad": ("", "9x.5"),
    }
    duplicated = [*rows, ["2024-01-09", "USD/JPY", SEALED_MARKER, SEALED_MARKER]]
    missing_pair = [r for r in rows if r[1] != "GBP/USD"]
    extra_column = [r if r[0] != "2024-01-09" or r[1] != "USD/JPY" else [*r, "1"] for r in rows]
    return {
        "check1_value": csv_bytes([RESEARCH_ROW, *bad_value]),
        "check1_columns": csv_bytes([RESEARCH_ROW, *extra_column]),
        "check3": csv_bytes([RESEARCH_ROW, *duplicated]),
        "check10": csv_bytes([RESEARCH_ROW, *missing_pair]),
        **{name: _with_texts(*pair) for name, pair in texts.items()},
    }


@pytest.mark.parametrize("case", sorted(_failing_cases()))
def test_a_failed_check_builds_nothing_and_names_only_the_check(case: str) -> None:
    data = _failing_cases()[case]
    build = _build(data)
    assert build.ingested is None and build.files == ()
    expected = int(case.split("_")[0].removeprefix("check"))
    assert expected in build.checks.failed_checks()
    shown = repr(build) + str(build.checks.record())
    for leak in (SEALED_MARKER, "2024-01-09", "9x.5", "99.9", "line"):
        assert leak not in shown


def test_the_check_of_the_symbol_map_fails_without_building() -> None:
    data = csv_bytes([RESEARCH_ROW, *_rows(date(2024, 1, 2), date(2024, 1, 5))])
    mapping = dict(SPELLING)
    mapping.pop("AUD/USD")
    build = _build(data, symbol_map=mapping)
    assert build.checks.check2 == CHECK_FAIL and build.ingested is None


def test_a_sealed_row_hash_other_than_the_record_stops_before_any_check() -> None:
    data = csv_bytes([RESEARCH_ROW, *_rows(date(2024, 1, 2), date(2024, 1, 5))])
    with pytest.raises(SealedSwapStop) as caught:
        _build(data, expected_sealed_sha256="0" * 64)
    assert SEALED_MARKER not in str(caught.value)
    for day in ("2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"):
        assert day not in str(caught.value)


def test_a_passing_build_never_shows_values_in_its_representation() -> None:
    build = _build(csv_bytes([RESEARCH_ROW, *_rows(date(2024, 1, 2), date(2024, 1, 5))]))
    assert build.checks.check1 == CHECK_PASS
    assert SEALED_MARKER not in repr(build)
    assert SEALED_MARKER not in repr(build.files[0])
    assert SEALED_MARKER not in repr(
        parse_source(csv_bytes(_rows(date(2024, 1, 2), date(2024, 1, 2))), sealed_values=True)
    )


def test_the_tool_path_keeps_no_sealed_values() -> None:
    """ツールの既定（`sealed_values=False`）は封印の部分の値の列を持たない（移す前と同じ）。"""
    parsed = parse_source(csv_bytes(_rows(date(2024, 1, 2), date(2024, 1, 2))))
    assert all(row.long_text is None and row.short_text is None for row in parsed.sealed_rows)


# --- W10 通信 ------------------------------------------------------------------------------------

_NETWORK_ROOTS = {
    "socket",
    "ssl",
    "http",
    "urllib",
    "ftplib",
    "smtplib",
    "requests",
    "httpx",
    "aiohttp",
    "urllib3",
    "websocket",
    "websockets",
}
_NEW_MODULES = (
    "app/swap_sealed.py",
    "app/config/swap_rules.py",
    "marketdata/application/swap_sealed_intake.py",
    "marketdata/adapters/swap_table_store.py",
    "marketdata/domain/swap_checks.py",
    "marketdata/domain/swap_source.py",
    "marketdata/domain/swap_table.py",
)


@pytest.mark.parametrize("relative", _NEW_MODULES)
def test_the_new_modules_import_no_network_module(relative: str) -> None:
    tree = ast.parse((REPO_ROOT / "src" / "odyssey_fx" / relative).read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    assert [n for n in names if n.split(".")[0] in _NETWORK_ROOTS] == []
