"""幅の表を作るツール（D50 第5節・第11節の PR 1）の単体テスト。

人工のデータだけを使う（値はすべて架空。本物の tick の CSV と 1 分足は開かない）。
期待値は手計算で、各テストの注釈に計算を書いた。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import UTC, date, datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from odyssey_fx.app.config.calendars import load_calendar
from odyssey_fx.app.config.time_rules import load_time_rule_table
from odyssey_fx.common.time import UtcTime
from odyssey_fx.marketdata.adapters.spread_table_store import load_spread_table
from odyssey_fx.marketdata.domain import spread_table as sp
from odyssey_fx.marketdata.domain.time_rule import TimeRuleMark, TimeRuleTable
from tools.survey import spread_table as st
from tools.survey import tick_time_table as tt

pytestmark = pytest.mark.repo_inputs("docs/design/time_rules/")

REPO = Path(__file__).resolve().parents[2]
HEADER = "<DATE>\t<TIME>\t<BID>\t<ASK>\t<LAST>\t<VOLUME>\t<FLAGS>\n"
JPY_POINT = Decimal("0.001")


def _ts(y: int, mo: int, d: int, h: int = 0, mi: int = 0, s: int = 0) -> int:
    return int(datetime(y, mo, d, h, mi, s, tzinfo=UTC).timestamp())


def _tick_table() -> TimeRuleTable:
    return load_time_rule_table(REPO / st.TICK_TABLE, REPO / st.TICK_APPROVED)


def _write_ticks(root: Path, pair: str, ym: str, rows: list[tuple[str, str, str]]) -> Path:
    """tick の CSV（生の時刻 "YYYY.MM.DD HH:MM:SS.mmm", 売値, 買値）を書く。"""
    folder = root / pair
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"ticks_{pair}-oj5k_{ym}.csv"
    lines = [HEADER]
    for stamp, bid, ask in rows:
        day, clock = stamp.split(" ")
        lines.append(f"{day}\t{clock}\t{bid}\t{ask}\t\t0\t6\n")
    path.write_text("".join(lines), encoding="utf-8")
    return path


def _bars(rows: list[tuple[int, int]]) -> pl.DataFrame:
    return pl.DataFrame(
        {"minute": [m for m, _ in rows], "spread": [s for _, s in rows]},
        schema={"minute": pl.Int64, "spread": pl.Int64},
    )


_SESSIONS: list[tuple[int, int]] = []


def _collect(
    pair: str,
    bars: pl.DataFrame,
    point: Decimal,
    tick: st.TickRead | None,
    marks: dict[date, TimeRuleMark],
) -> st.Material:
    """カレンダーの開場の区間（研究期間。カレンダーの宣言だけ）を渡して集計する。"""
    if not _SESSIONS:
        _SESSIONS.extend(st.open_sessions(load_calendar(REPO / st.CALENDAR)))
    return st.collect(pair, bars, point, tick, marks, sessions=_SESSIONS)


# --- マス（第4.2節） -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("utc", "start_date", "slot", "kind"),
    [
        # 2019-03-03 は日曜。冬時間（NY = UTC−5）。日曜 17:00 NY = 22:00 UTC。
        (_ts(2019, 3, 3, 22, 0), date(2019, 3, 3), 0, "first"),
        (_ts(2019, 3, 3, 22, 14), date(2019, 3, 3), 0, "first"),
        (_ts(2019, 3, 3, 22, 15), date(2019, 3, 3), 1, "first"),
        # 月曜 16:59 NY は週の最初の取引日の最後の 15 分（番号 95）。
        (_ts(2019, 3, 4, 21, 59), date(2019, 3, 3), 95, "first"),
        # 月曜 17:00 NY から週の中の取引日。
        (_ts(2019, 3, 4, 22, 0), date(2019, 3, 4), 0, "middle"),
        (_ts(2019, 3, 6, 22, 0), date(2019, 3, 6), 0, "middle"),
        # 木曜 17:00 NY から週の最後の取引日。金曜 16:45 NY が最後の 15 分。
        (_ts(2019, 3, 7, 22, 0), date(2019, 3, 7), 0, "last"),
        (_ts(2019, 3, 8, 21, 45), date(2019, 3, 7), 95, "last"),
        # 2019-03-10（日曜 2 時）に夏時間が始まる。日曜 17:00 EDT = 21:00 UTC。
        (_ts(2019, 3, 10, 21, 0), date(2019, 3, 10), 0, "first"),
        (_ts(2019, 3, 11, 20, 59), date(2019, 3, 10), 95, "first"),
    ],
)
def test_slot_of_counts_trading_days_from_ny_17(
    utc: int, start_date: date, slot: int, kind: str
) -> None:
    s = st.slot_of(utc)
    assert (s.start_date, s.slot) == (start_date, slot)
    assert st.kind_of("3", s.start_weekday) == kind


def test_friday_close_and_saturday_are_outside_every_kind() -> None:
    # 金曜 17:00 NY（22:00 UTC。冬時間）は金曜に始まる取引日 → どの種類にも入らない。
    assert st.kind_of("3", st.slot_of(_ts(2019, 3, 8, 22, 0)).start_weekday) is None
    assert st.kind_of("5", st.slot_of(_ts(2019, 3, 9, 12, 0)).start_weekday) is None


def test_slot_of_agrees_with_the_calendar_trading_day_and_the_polars_columns() -> None:
    calendar = load_calendar(REPO / st.CALENDAR)
    minutes = list(range(_ts(2019, 3, 1), _ts(2019, 4, 8), 7 * 60))  # 夏時間の切替の週を含む
    frame = st.with_slots(pl.DataFrame({"minute": minutes}, schema={"minute": pl.Int64}))
    for minute, start_date, slot, wd in frame.select(
        "minute", "start_date", "slot", "start_wd"
    ).iter_rows():
        s = st.slot_of(minute)
        assert (s.start_date, s.slot, s.start_weekday) == (start_date, slot, wd)
        if st.kind_of("3", s.start_weekday) is None:
            continue  # 週末の取引日（夏時間の切替で 23 時間になりうる）はマスに使わない
        day = calendar.trading_day_of(UtcTime(datetime.fromtimestamp(minute, UTC)))
        assert day.end.value.astimezone(st.NEW_YORK).date() == s.label
        assert int(day.start.value.timestamp()) + s.slot * 900 <= minute
        assert minute < int(day.start.value.timestamp()) + (s.slot + 1) * 900


def test_week_sunday_of_each_kind() -> None:
    for start in (date(2019, 3, 3), date(2019, 3, 4), date(2019, 3, 6), date(2019, 3, 7)):
        assert st.Slot(start, 0).week_sunday == date(2019, 3, 3)


def test_calendar_slots_of_one_week() -> None:
    calendar = load_calendar(REPO / st.CALENDAR)
    # 2019-03-03（日曜）17:00 NY から 03-08（金曜）17:00 NY まで: 5 取引日 × 96 = 480 個。
    slots = st.calendar_slots(calendar, _ts(2019, 3, 2), _ts(2019, 3, 10))
    assert len(slots) == 480
    assert {s.start_date for s in slots} == {date(2019, 3, d) for d in (3, 4, 5, 6, 7)}


# --- tick の CSV（第5.2節の 1） ------------------------------------------------------------


def test_tick_minutes_build_the_five_representatives_and_convert_by_the_week_row(
    tmp_path: Path,
) -> None:
    # 2019-03-10 の週は確認済み（米国式、+3 時間）、2019-03-03 の週は両方冬（+2 時間）。
    _write_ticks(
        tmp_path,
        "USDJPY",
        "2019-03",
        [
            # 生の時刻 2019-03-12 13:00 → UTC 10:00。幅（ポイント）は 3・5・2。
            ("2019.03.12 13:00:10.000", "110.000", "110.003"),
            ("2019.03.12 13:00:20.000", "110.000", "110.005"),
            ("2019.03.12 13:00:40.000", "110.000", "110.002"),
            # 生の時刻 2019-03-05 12:00 → UTC 10:00（両方冬の週は +2 時間）。幅 4。
            ("2019.03.05 12:00:05.000", "110.000", "110.004"),
        ],
    )
    read = st.tick_minutes(tmp_path, "USDJPY", _tick_table(), JPY_POINT)
    m = read.minutes[_ts(2019, 3, 12, 10, 0)]
    # 最初 3、最後 2、最小 2、最大 5、平均 (3 + 5 + 2) / 3 = 10/3。
    assert [m.rep(r) for r in st.REPRESENTATIVES] == [3, 2, 2, 5, Fraction(10, 3)]
    assert read.minutes[_ts(2019, 3, 5, 10, 0)].rep("first") == 4
    assert read.ticks_used == 4
    assert read.files[0]["file"] == "USDJPY/ticks_USDJPY-oj5k_2019-03.csv"


def test_ticks_of_a_week_whose_candidates_differ_are_not_used(tmp_path: Path) -> None:
    # USDJPY の 2023-03-12 の週は仮定付き（候補の間で変換が違う）。tick は使わない。
    _write_ticks(tmp_path, "USDJPY", "2023-03", [("2023.03.14 12:00:00.000", "130.000", "130.004")])
    read = st.tick_minutes(tmp_path, "USDJPY", _tick_table(), JPY_POINT)
    assert read.minutes == {}
    assert read.ticks_other_weeks == 1


@pytest.mark.parametrize(
    ("bid", "ask"),
    [("110.000", ""), ("", "110.001"), ("110.005", "110.001")],
)
def test_empty_or_inverted_quotes_stop_the_tool(tmp_path: Path, bid: str, ask: str) -> None:
    _write_ticks(tmp_path, "USDJPY", "2019-03", [("2019.03.12 13:00:10.000", bid, ask)])
    with pytest.raises(st.TickProblem):
        st.tick_minutes(tmp_path, "USDJPY", _tick_table(), JPY_POINT)


def test_tick_files_from_2024_are_not_opened(tmp_path: Path) -> None:
    # 名前が 2024-01 のファイルは開かない（中身は読めない形にしてある）。
    folder = tmp_path / "USDJPY"
    folder.mkdir()
    (folder / "ticks_USDJPY-oj5k_2024-01.csv").write_text("not a csv\x00", encoding="utf-8")
    read = st.tick_minutes(tmp_path, "USDJPY", _tick_table(), JPY_POINT)
    assert read.skipped_files == ["ticks_USDJPY-oj5k_2024-01.csv"]
    assert read.files == []


def test_a_tick_row_from_2024_stops_the_tool(tmp_path: Path) -> None:
    _write_ticks(tmp_path, "USDJPY", "2023-12", [("2024.01.01 00:00:00.000", "141.0", "141.1")])
    with pytest.raises(tt.RawTimeOutOfRange):
        st.tick_minutes(tmp_path, "USDJPY", _tick_table(), JPY_POINT)


def test_weeks_that_use_ticks_in_the_approved_table() -> None:
    # 手元のファイルの月（D50 第0.5節）にかかる週で、tick を使う週は USDJPY 13・ほか各 5。
    table = _tick_table()
    months = {
        "USDJPY": [(2017, 3), (2019, 3), (2023, 3)],
        "EURJPY": [(2019, 3)],
        "EURUSD": [(2019, 3)],
        "GBPJPY": [(2019, 3)],
    }
    usable = {}
    differs = {}
    for pair, yms in months.items():
        files = [tt.TickFile(pair, y, m, Path("unused")) for y, m in yms]
        marks = st.tick_weeks(table, pair, st.file_sundays(files))
        usable[pair] = sum(1 for v in marks.values() if v in st.TICK_USABLE)
        differs[pair] = sum(1 for v in marks.values() if v is TimeRuleMark.ASSUMED_DIFFERS)
    assert usable == {"USDJPY": 13, "EURJPY": 5, "EURUSD": 5, "GBPJPY": 5}
    assert differs == {"USDJPY": 2, "EURJPY": 0, "EURUSD": 0, "GBPJPY": 0}


# --- 系列と欠けの扱い（第5.2節〜第5.3節） --------------------------------------------------


def _usdjpy_material(tmp_path: Path) -> st.Material:
    _write_ticks(
        tmp_path,
        "USDJPY",
        "2019-03",
        [
            ("2019.03.12 13:00:10.000", "110.000", "110.003"),  # UTC 10:00、幅 3
            ("2019.03.12 13:02:10.000", "110.000", "110.006"),  # UTC 10:02、幅 6
            ("2019.03.12 13:05:10.000", "110.000", "110.007"),  # UTC 10:05（足が無い分）
        ],
    )
    table = _tick_table()
    tick = st.tick_minutes(tmp_path, "USDJPY", table, JPY_POINT)
    files, _ = tt.tick_files(tmp_path, "USDJPY")
    marks = st.tick_weeks(table, "USDJPY", st.file_sundays(files))
    bars = _bars(
        [
            (_ts(2019, 3, 12, 10, 0), 4),  # tick の分（幅 3）。列 4 と重なる
            (_ts(2019, 3, 12, 10, 1), 4),  # tick を使う週で tick の無い分 → 観測に入れない
            (_ts(2019, 3, 12, 10, 2), -1),  # tick の分だが列が負 → 観測に入れない
            (_ts(2019, 2, 28, 10, 0), 5),  # tick を使う週だがファイルの外（P19 (a)）→ 列
            (_ts(2019, 4, 10, 10, 0), -2),  # ファイルの無い月。列が負 → 観測に入れない
            (_ts(2019, 4, 10, 10, 1), 0),  # 列が 0 → 観測に入れる
            (_ts(2016, 12, 30, 10, 0), 9),  # 研究期間の前 → 使わない
        ]
    )
    return _collect("USDJPY", bars, JPY_POINT, tick, marks)


def test_collect_splits_each_minute_into_its_material(tmp_path: Path) -> None:
    mat = _usdjpy_material(tmp_path)
    assert mat.counts == {
        "records": 6,
        "before_research_not_used": 1,
        "missing_calendar_closed": 0,
        "column_minutes": 2,
        "tick_minutes": 1,
        "missing_negative_column": 2,
        "missing_no_tick": 1,
        "overlap_minutes": 1,
        "observed_day_slots": 3,
    }
    tick_cell = mat.days[st.slot_of(_ts(2019, 3, 12, 10, 0))]
    # 10:00〜10:02 は同じマス（10:00〜10:15 UTC）。tick は 10:00 の 1 分（幅 3）だけ。
    # 10:01 は tick が無く、10:02 は列が負なので、どちらも観測に入れない。
    assert (tick_cell.records, tick_cell.n_tick, tick_cell.n_col) == (3, 1, 0)
    assert tick_cell.sum_rep["first"] == 3
    outside_file = mat.days[st.slot_of(_ts(2019, 2, 28, 10, 0))]
    assert (outside_file.n_col, outside_file.sum_col, outside_file.n_tick) == (1, 5, 0)
    zero = mat.days[st.slot_of(_ts(2019, 4, 10, 10, 0))]
    assert (zero.records, zero.n_col, zero.sum_col) == (2, 1, 0)
    # 足の無い分（10:05）の tick は観測にならない。
    assert all(d.n_tick == 0 for s, d in mat.days.items() if s != st.slot_of(_ts(2019, 3, 12, 10)))
    (overlap,) = mat.overlaps
    assert (overlap.column, overlap.reps[0]) == (4, Fraction(3))
    # 2019-02-24・03-03 の週（両方冬）は tick の分が無い。tick を使ったのは 03-10 の週だけ。
    assert mat.weeks == {
        "tick_weeks_confirmed": 1,
        "tick_weeks_assumed_same": 0,
        "weeks_with_ticks_but_column": 0,
    }


def test_pairs_without_ticks_use_the_column_only() -> None:
    bars = _bars([(_ts(2019, 3, 12, 10, 0), 7), (_ts(2019, 3, 12, 10, 1), 3)])
    mat = _collect("AUDJPY", bars, JPY_POINT, None, {})
    cell = mat.days[st.slot_of(_ts(2019, 3, 12, 10, 0))]
    assert (cell.n_col, cell.sum_col, cell.n_tick) == (2, 10, 0)
    assert mat.overlaps == []


def test_bars_from_2024_stop_the_tool() -> None:
    bars = _bars([(_ts(2023, 12, 29, 10), 3), (_ts(2024, 1, 1, 0), 3)])
    with pytest.raises(st.ScanRefused, match="2024-01-01"):
        _collect("AUDJPY", bars, JPY_POINT, None, {})


def test_a_record_outside_every_kind_stops_the_tool() -> None:
    bars = _bars([(_ts(2019, 3, 9, 12, 0), 3)])  # 土曜
    with pytest.raises(st.OutsideWeekRecord):
        _collect("AUDJPY", bars, JPY_POINT, None, {})


# --- 件数の決まり（第5.4節） ---------------------------------------------------------------


def test_required_count_formula_with_fictional_values() -> None:
    # 第5.4節の人工の例: δ = 0.05、z = 2、p = 0.5 → N = 4 × 0.25 / 0.0025 = 400。
    assert st.required_count(Fraction(1, 20), Fraction(2), Fraction(1, 2)) == 400
    # 4 × 0.25 / 0.09 = 11.1… → 切り上げて 12。
    assert st.required_count(Fraction(3, 10), Fraction(2), Fraction(1, 2)) == 12
    with pytest.raises(ValueError):
        st.required_count(Fraction(0), Fraction(2), Fraction(1, 2))
    with pytest.raises(ValueError):
        st.required_count(Fraction(1, 20), Fraction(2), Fraction(1))


def test_partition_counts_count_calendar_and_observed_days_and_record_only_cells() -> None:
    mon, tue = date(2019, 3, 4), date(2019, 3, 5)
    days = {
        st.Slot(mon, 0): st.DaySlot(records=1, n_col=1, sum_col=3),
        st.Slot(tue, 0): st.DaySlot(records=1),  # 記録はあるが観測が無い（例: 列が負）
        st.Slot(tue, 5): st.DaySlot(records=1),  # カレンダーで閉場の 15 分に記録だけがある
    }
    cal = {st.Slot(mon, 0), st.Slot(tue, 0)}
    counts = st.partition_counts(days, cal, "all", "3")
    assert counts[("all", "middle", 0)] == st.CellCounts(2, 1, True)
    assert counts[("all", "middle", 5)] == st.CellCounts(0, 0, True)
    assert counts[("all", "middle", 5)].required
    by_kind5 = st.partition_counts(days, cal, "year", "5")
    assert by_kind5[("2019", "mon", 0)] == st.CellCounts(1, 1, True)
    assert by_kind5[("2019", "tue", 0)] == st.CellCounts(1, 0, True)


def _cands(
    all3: int, year3: int, all5: int, year5: int
) -> dict[tuple[str, str], dict[st.Cell, st.CellCounts]]:
    def one(n: int) -> dict[st.Cell, st.CellCounts]:
        return {("x", "k", 0): st.CellCounts(n, n, True), ("x", "k", 1): st.CellCounts(9, 9, True)}

    return {
        ("all", "3"): one(all3),
        ("year", "3"): one(year3),
        ("all", "5"): one(all5),
        ("year", "5"): one(year5),
    }


def test_choose_partition_boundaries() -> None:
    n = 4
    # 最も粗い分け方の最小が N ちょうどなら作る。N − 1 なら止める。
    assert st.choose_partition(_cands(4, 1, 1, 1), n) == ("all", "3")
    with pytest.raises(st.InsufficientMaterial):
        st.choose_partition(_cands(3, 3, 3, 3), n)
    assert st.choose_partition(_cands(8, 4, 1, 1), n) == ("year", "3")
    assert st.choose_partition(_cands(8, 4, 4, 4), n) == ("year", "5")
    # 年ごとも 5 つもそれぞれ満たすが、両方では満たさない → 年ごとを先に決める（仮置き）。
    assert st.choose_partition(_cands(8, 4, 4, 3), n) == ("year", "3")
    assert st.choose_partition(_cands(8, 3, 4, 3), n) == ("all", "5")


def test_choose_partition_stops_when_a_required_cell_has_no_observation() -> None:
    cands = _cands(9, 9, 9, 9)
    cands[("all", "3")][("x", "k", 2)] = st.CellCounts(0, 0, True)
    with pytest.raises(st.InsufficientMaterial):
        st.choose_partition(cands, 1)


# --- 補正と比べの表（第5.2節の 3） ---------------------------------------------------------


def _ov(pair: str, start: date, slot: int, column: int, reps: tuple[Fraction, ...]) -> st.Overlap:
    return st.Overlap(pair, st.Slot(start, slot), column, reps)


def _same(x: int) -> tuple[Fraction, ...]:
    return tuple(Fraction(x) for _ in st.REPRESENTATIVES)


def test_correction_is_measured_by_trading_day() -> None:
    # 取引日ごとにまとめてから測る（2026-12-19 の答え: 仮置き 7 = B）。取引日は通貨 × 取引日。
    mon, sun = date(2019, 3, 4), date(2019, 3, 3)
    overlaps = [
        _ov("USDJPY", mon, 0, 3, _same(5)),  # USDJPY 月: 2 分。差 2 と 4 → 日の差 3
        _ov("USDJPY", mon, 1, 2, _same(6)),
        _ov("EURJPY", mon, 0, 5, _same(7)),  # EURJPY 月: 差 2
        _ov("USDJPY", sun, 0, 2, _same(8)),  # USDJPY 日: 差 6
    ]
    # 差（全体）: 日ごとの差 3・2・6 の平均 = 11/3（分ごとなら (2+4+2+6)/4 = 7/2）。
    fit = st.correction(overlaps, "diff_global", "first", "3")
    assert fit.value("AUDJPY", None) == Fraction(11, 3)
    # 倍率（全体）: 日ごとの比の平均 = (11/5 + 7/5 + 4)/3 = 38/15。
    # 日ごとの平均の比 = 平均(11/2, 7, 8) ÷ 平均(5/2, 5, 2) = (41/2) / (19/2) = 41/19。
    assert st.correction(overlaps, "ratio_global", "first", "3", ratio_agg="day_ratio_mean").value(
        "USDJPY", None
    ) == Fraction(38, 15)
    assert st.correction(overlaps, "ratio_global", "first", "3", ratio_agg="day_mean_ratio").value(
        "USDJPY", None
    ) == Fraction(41, 19)
    # マスごと（曜日の種類 × 15 分）: 週の中の 0 番は USDJPY 月の差 2 と EURJPY 月の差 2 → 2。
    cell = st.correction(overlaps, "diff_cell", "first", "3")
    assert cell.value("USDJPY", ("middle", 0)) == Fraction(2)
    assert cell.value("USDJPY", ("middle", 1)) == Fraction(4)
    assert cell.value("USDJPY", ("first", 0)) == Fraction(6)
    with pytest.raises(st.InsufficientMaterial):
        cell.value("USDJPY", ("last", 0))
    with pytest.raises(st.InsufficientMaterial):
        st.correction(
            [_ov("USDJPY", mon, 0, 0, _same(1))],
            "ratio_global",
            "first",
            "3",
            ratio_agg="day_ratio_mean",
        )
    with pytest.raises(ValueError):
        st.correction(overlaps, "ratio_global", "first", "3")  # 倍率のまとめ方が要る


def test_correction_poolings_by_hand() -> None:
    # まとめ方（2026-12-19 の答え: 仮置き 6 は 2 回目で決める）。
    mon, tue = date(2019, 3, 4), date(2019, 3, 5)
    overlaps = [
        _ov("USDJPY", mon, 0, 3, _same(5)),  # 差 2
        _ov("USDJPY", tue, 0, 3, _same(5)),  # 差 2
        _ov("USDJPY", date(2019, 3, 6), 0, 3, _same(5)),  # 差 2
        _ov("EURUSD", mon, 0, 3, _same(9)),  # 差 6
    ]
    # まとめて 1 つ: 4 取引日の平均 (2+2+2+6)/4 = 3。
    pooled = st.correction(overlaps, "diff_global", "first", "3", pooling="pooled")
    assert pooled.value("EURUSD", None) == 3
    # 通貨ごと: tick のある通貨は自分の値、tick の無い通貨はまとめた値。
    per_pair = st.correction(overlaps, "diff_global", "first", "3", pooling="per_pair")
    assert per_pair.value("USDJPY", None) == 2
    assert per_pair.value("EURUSD", None) == 6
    assert per_pair.value("AUDUSD", None) == 3
    # 同じ重み: 通貨ごとの 2 と 6 の平均 = 4。
    equal = st.correction(overlaps, "diff_global", "first", "3", pooling="equal_weight")
    assert equal.value("AUDUSD", None) == 4


def test_correction_keys_and_material_days() -> None:
    # 鍵（2026-12-19 の答え: 仮置き 19 は 2 回目で決める）。取引日は通貨 × 取引日で数える。
    mon, sun = date(2019, 3, 4), date(2019, 3, 3)
    overlaps = [
        _ov("USDJPY", mon, 0, 3, _same(5)),
        _ov("EURJPY", mon, 0, 5, _same(7)),
        _ov("USDJPY", sun, 0, 2, _same(8)),
    ]
    assert st.overlap_days(overlaps, "diff_cell", "3") == {("middle", 0): 2, ("first", 0): 1}
    assert st.overlap_days(overlaps, "diff_cell", "3", "slot") == {(0,): 3}
    # 年の鍵は取引日の名前（終わりの日付）の年。
    assert st.overlap_days(overlaps, "diff_cell", "3", "period_kind_slot") == {
        (2019, "middle", 0): 2,
        (2019, "first", 0): 1,
    }
    slot_fit = st.correction(overlaps, "diff_cell", "first", "3", key="slot")
    # 15 分だけの鍵: 3 取引日の差 2・2・6 の平均 = 10/3。
    assert slot_fit.value("AUDJPY", (0,)) == Fraction(10, 3)


def test_comparison_table_by_hand() -> None:
    mon = date(2019, 3, 4)
    reps1 = (Fraction(3), Fraction(2), Fraction(2), Fraction(5), Fraction(10, 3))
    overlaps = [_ov("USDJPY", mon, 0, 2, reps1), _ov("USDJPY", mon, 1, 4, _same(4))]
    table = st.comparison_table(overlaps)
    pooled = table["pooled"]
    # 一致: 最初 1/2、最後 2/2、最小 2/2、最大 1/2、平均 1/2。
    assert pooled["match_percent"] == {
        "first": "50.0",
        "last": "100.0",
        "min": "100.0",
        "max": "50.0",
        "mean": "50.0",
    }
    first = pooled["mean_abs_residual_points"]["first"]
    # 補正なし: (|3−2| + |4−4|)/2 = 0.5。差（全体）: 1 取引日の差の平均 (1 + 0)/2 = 1/2 →
    # (|3−2.5| + |4−4.5|)/2 = 0.5。差（マスごと）: 各マスで残差 0。
    assert first["none"] == "0.50"
    assert first["diff_global|pooled"] == "0.50"
    assert first["diff_cell|pooled"] == "0.00"
    # 3 つのまとめ方と、倍率の 2 つのまとめ方が並ぶ。
    assert {"diff_global|per_pair", "diff_global|equal_weight"} <= set(first)
    assert {"ratio_global|pooled|day_ratio_mean", "ratio_global|pooled|day_mean_ratio"} <= set(
        first
    )
    assert table["USDJPY"]["mean_abs_residual_points"]["first"]["none"] == "0.50"
    assert table["EURJPY"] == {"overlap_minutes": 0, "overlap_days": 0}
    material = table["correction_material"]
    assert material["global"] == {"keys_with_material": 1, "min_days": 1, "max_days": 1}
    assert material["kind_slot3"] == {"keys_with_material": 2, "min_days": 1, "max_days": 1}
    assert material["slot"]["keys_with_material"] == 2
    assert material["period_kind_slot3"]["keys_with_material"] == 2
    assert material["pair_kind_slot3|USDJPY"]["keys_with_material"] == 2
    assert material["pair_kind_slot3|EURJPY"]["keys_with_material"] == 0


# --- 段（survey・build） -------------------------------------------------------------------


def _toy_inputs() -> st.Inputs:
    """1 通貨・2 取引日・1 マスの人工の材料（幅はポイント。値は架空）。"""
    mon, tue = date(2019, 3, 11), date(2019, 3, 12)
    days = {
        # 月曜に始まる日: 列 2 分（和 6）と tick 1 分（最初の幅 5）。
        st.Slot(mon, 0): st.DaySlot(
            records=3,
            n_col=2,
            sum_col=6,
            n_tick=1,
            sum_rep={r: Fraction(5) for r in st.REPRESENTATIVES},
        ),
        # 火曜に始まる日: 列 1 分（4）。
        st.Slot(tue, 0): st.DaySlot(records=1, n_col=1, sum_col=4),
    }
    overlaps = [
        _ov("USDJPY", mon, 0, 3, _same(5)),
        _ov("USDJPY", mon, 0, 5, _same(7)),
    ]
    mat = st.Material(pair="USDJPY", point=JPY_POINT, days=days, overlaps=overlaps)
    mat.counts = {
        "records": 4,
        "column_minutes": 3,
        "tick_minutes": 1,
        "missing_negative_column": 0,
        "missing_no_tick": 0,
        "overlap_minutes": 2,
    }
    return st.Inputs(
        materials={"USDJPY": mat},
        calendar={st.Slot(mon, 0), st.Slot(tue, 0)},
        hashes={"tool_sha256": "x"},
        built_from={"git_commit": "人工のコミット"},
    )


def _build(
    inputs: st.Inputs, params: st.BuildParams, out_dir: Path, tables: Path
) -> dict[str, Any]:
    # 記録と系列は out_dir の下の別々のフォルダ。表の版の保存先はそれらの外（呼ぶ側が渡す）。
    return st.build(inputs, params, out_dir / "record", tables, out_dir / "series")


def _version_dir(tables: Path) -> Path:
    (version,) = [p for p in tables.iterdir() if not p.name.startswith(".")]
    return version


def _rows(tables: Path) -> list[sp.TableRow]:
    """作った表の版の値の表（人工の値。テストだけが読む）。"""
    return sp.rows_from_csv((_version_dir(tables) / sp.TABLE_FILE).read_text(encoding="utf-8"))


def _params(
    form: str,
    n_delta: Fraction,
    min_days: int = 1,
    pooling: str = "pooled",
    key: str = "kind_slot",
) -> st.BuildParams:
    # z = 2、p = 1/2 のとき N = 1/δ²（切り上げ）。δ = 1 → N = 1、δ = 3/4 → N = 2。
    agg = "day_ratio_mean" if form.startswith("ratio") else None
    return st.BuildParams(
        n_delta, Fraction(2), Fraction(1, 2), "first", form, min_days, pooling, key, agg
    )


def test_build_values_by_hand_with_the_difference_correction(tmp_path: Path) -> None:
    tables = tmp_path / "tables"
    manifest = _build(
        _toy_inputs(), _params("diff_global", Fraction(3, 4)), tmp_path / "out", tables
    )
    # N = 2: 年ごと（2019 の 1 年で 2 日）は満たす。曜日 5 つ（月 1 日・火 1 日）は満たさない。
    assert manifest["params"]["n"] == 2
    assert manifest["pairs"]["USDJPY"]["partition"] == {"period": "year", "kinds": "3"}
    (row,) = _rows(tables)
    # 差 d = 1 取引日の ((5−3) + (7−5))/2 = 2。月: (5 + 6 + 2×2)/3 = 5、火: (4 + 2)/1 = 6。
    # マスの値 = (5 + 6)/2 = 5.5 ポイント = 0.0055（4 桁細かく）。
    assert (row.symbol, row.period, row.kind, row.slot, st._slot_clock(row.slot)) == (
        "USDJPY",
        "2019",
        "middle",
        0,
        "17:00",
    )
    assert sp.value_text(row.value) == "0.0055000"
    assert (row.tick_days, row.column_days, row.both_days) == (0, 1, 1)
    # 記録（作りの manifest）と表の版の manifest に、値は無い。
    table_manifest = (_version_dir(tables) / "manifest.json").read_text(encoding="utf-8")
    for text in (json.dumps(manifest, ensure_ascii=False), table_manifest):
        assert "0.0055" not in text
    assert manifest["table_version"]["id"] == _version_dir(tables).name


def test_build_values_by_hand_with_the_ratio_correction(tmp_path: Path) -> None:
    tables = tmp_path / "tables"
    manifest = _build(_toy_inputs(), _params("ratio_global", Fraction(1)), tmp_path, tables)
    # N = 1: 年ごとも曜日 5 つも満たす。
    assert manifest["pairs"]["USDJPY"]["partition"] == {"period": "year", "kinds": "5"}
    cells = {(r.kind, r.slot): sp.value_text(r.value) for r in _rows(tables)}
    # 倍率 k = 1 取引日の比 12/8 = 3/2。月: (5 + 6 × 3/2)/3 = 14/3 = 4.6666…、火: 6。
    assert cells == {("mon", 0): "0.0046667", ("tue", 0): "0.0060000"}


def test_build_stops_when_the_correction_material_is_short(tmp_path: Path) -> None:
    with pytest.raises(st.InsufficientMaterial, match="補正の材料"):
        _build(
            _toy_inputs(),
            _params("diff_global", Fraction(1), min_days=2),
            tmp_path,
            tmp_path / "tables",
        )
    assert not (tmp_path / "tables").exists()


def test_build_stops_when_cells_are_short(tmp_path: Path) -> None:
    # δ = 1/2 → N = 4。マスの観測のある取引日は 2 なので止める。
    with pytest.raises(st.InsufficientMaterial, match="最も粗い"):
        _build(_toy_inputs(), _params("diff_global", Fraction(1, 2)), tmp_path, tmp_path / "v.json")


def test_build_does_not_overwrite_a_table_version(tmp_path: Path) -> None:
    tables = tmp_path / "tables"
    _build(_toy_inputs(), _params("diff_global", Fraction(1)), tmp_path / "a", tables)
    version = _version_dir(tables)
    before = {p.name: p.read_bytes() for p in version.iterdir()}
    # 同じ材料と引数からは同じ識別子になるので、2 回目は書かずに止まる。
    with pytest.raises(st.ScanRefused, match="既にある"):
        _build(_toy_inputs(), _params("diff_global", Fraction(1)), tmp_path / "b", tables)
    assert {p.name: p.read_bytes() for p in version.iterdir()} == before
    assert not (tmp_path / "b" / "record").exists()


@pytest.mark.parametrize(
    ("rep", "form", "min_days", "pooling", "key", "agg"),
    [
        ("median", "diff_global", 1, "pooled", "kind_slot", None),
        ("first", "diff_week", 1, "pooled", "kind_slot", None),
        ("first", "diff_global", 0, "pooled", "kind_slot", None),
        ("first", "diff_global", 1, "by_quote", "kind_slot", None),
        ("first", "diff_cell", 1, "pooled", "hour", None),
        ("first", "ratio_global", 1, "pooled", "kind_slot", None),
        ("first", "diff_global", 1, "pooled", "kind_slot", "day_ratio_mean"),
    ],
)
def test_build_params_have_no_defaults_and_reject_unknown_names(
    rep: str, form: str, min_days: int, pooling: str, key: str, agg: str | None
) -> None:
    with pytest.raises(ValueError):
        st.BuildParams(
            Fraction(1), Fraction(2), Fraction(1, 2), rep, form, min_days, pooling, key, agg
        )


def test_build_with_the_per_pair_pooling_and_the_slot_key(tmp_path: Path) -> None:
    tables = tmp_path / "tables"
    manifest = _build(
        _toy_inputs(),
        _params("diff_cell", Fraction(3, 4), pooling="per_pair", key="slot"),
        tmp_path / "out",
        tables,
    )
    assert manifest["params"]["correction_pooling"] == "per_pair"
    assert manifest["params"]["correction_key"] == "slot"
    # 補正は USDJPY の自分の材料（鍵 15 分の 0 番。1 取引日で差 2）。値は差の補正のときと同じ。
    assert sp.value_text(_rows(tables)[0].value) == "0.0055000"
    correction = json.loads((_version_dir(tables) / st.CORRECTION_FILE).read_text(encoding="utf-8"))
    assert correction["correction"]["3"]["USDJPY"] == [{"key": [0], "value": "2/1"}]


def test_survey_writes_counts_only(tmp_path: Path) -> None:
    summary = st.survey(_toy_inputs(), tmp_path)
    # 件数だけの実行の記録にも、何から作ったかの手がかりが残る。
    written = json.loads((tmp_path / "survey.json").read_text(encoding="utf-8"))
    assert written["built_from"] == {"git_commit": "人工のコミット"}
    cands = summary["pairs"]["USDJPY"]["candidates"]
    assert cands["all_3"] == {
        "required_cells": 1,
        "record_only_cells": 0,
        "min_calendar_days": 2,
        "min_observed_days": 2,
    }
    assert cands["year_5"]["min_observed_days"] == 1
    cells = json.loads((tmp_path / "cells_USDJPY_all_3.json").read_text(encoding="utf-8"))
    assert cells == [
        {
            "period": "all",
            "kind": "middle",
            "slot": 0,
            "calendar_days": 2,
            "observed_days": 2,
            "has_record": True,
        }
    ]
    assert "value" not in json.dumps(summary, ensure_ascii=False)
    text = st.survey_markdown(summary)
    assert "| USDJPY | all_3 | 1 | 0 | 2 | 2 |" in text


def test_load_inputs_and_survey_end_to_end_with_artificial_material(tmp_path: Path) -> None:
    _write_ticks(tmp_path, "USDJPY", "2019-03", [("2019.03.12 13:00:10.000", "110.000", "110.003")])

    def reader(pair: str) -> pl.DataFrame:
        return _bars([(_ts(2019, 3, 12, 10, 0), 4), (_ts(2019, 3, 13, 10, 0), 2)])

    inputs = st.load_inputs(tmp_path, reader, REPO, pairs=("USDJPY", "AUDJPY"))
    assert inputs.materials["USDJPY"].counts["tick_minutes"] == 1
    assert inputs.materials["AUDJPY"].counts["column_minutes"] == 2
    assert inputs.hashes["tick_time_table"]["sha256"] == (
        "8609b163b371baecfd4235045b77e5ec25fa01ed765e89c3a82efa27bca0b3c6"
    )
    assert set(inputs.hashes["tick_files"]) == {"USDJPY"}
    assert {key: inputs.hashes[key] for key in st.code_hashes()} == st.code_hashes()
    assert set(inputs.built_from) == {"git_commit", "uncommitted_changes", "dependency_lock"}
    # 7 年のカレンダーの開場のマスに対して観測は 2 日だけ → 表は作らずに止まる。
    with pytest.raises(st.InsufficientMaterial):
        _build(inputs, _params("diff_global", Fraction(1)), tmp_path / "o", tmp_path / "v.json")
    summary = st.survey(inputs, tmp_path / "s")
    assert summary["comparison"]["pooled"]["overlap_minutes"] == 1


def test_mt5_snapshots_are_the_standard_set_of_research_policy_v6() -> None:
    text = (REPO / "configs/policies/research/research_policy_v6.yaml").read_text(encoding="utf-8")
    assert set(st.MT5_SNAPSHOTS) == set(st.PAIRS)
    for pair, snapshot in st.MT5_SNAPSHOTS.items():
        assert f'standard: "{snapshot}"' in text, pair


def test_slot_clock_and_kind_names() -> None:
    assert st._slot_clock(0) == "17:00"
    assert st._slot_clock(28) == "00:00"
    assert st._slot_clock(95) == "16:45"
    assert set(st.KIND_NAMES) == {k for ks in st.KIND_SETS.values() for k in ks.values()}


def test_frac_to_decimal_rounds_half_to_even() -> None:
    q = Decimal("0.01")
    assert st._frac_to_decimal(Fraction(1, 200), q) == Decimal("0.00")
    assert st._frac_to_decimal(Fraction(3, 200), q) == Decimal("0.02")
    assert st._frac_to_decimal(Fraction(1, 3), q) == Decimal("0.33")
    assert st._frac_to_decimal(Fraction(-1, 3), q) == Decimal("-0.33")


def test_file_coverage_boundary_is_the_tokyo_month_start(tmp_path: Path) -> None:
    # ファイル 2019-03 が覆うのは日本時間 3 月 1 日 0:00 = UTC 2 月 28 日 15:00 から（P20 (i)）。
    # 14:59 の分は列（補正つき。P19 (a)）、15:00 の分は tick（tick が無いので観測に入れない）。
    _write_ticks(tmp_path, "USDJPY", "2019-03", [("2019.03.12 13:00:10.000", "110.000", "110.003")])
    table = _tick_table()
    tick = st.tick_minutes(tmp_path, "USDJPY", table, JPY_POINT)
    files, _ = tt.tick_files(tmp_path, "USDJPY")
    marks = st.tick_weeks(table, "USDJPY", st.file_sundays(files))
    bars = _bars([(_ts(2019, 2, 28, 14, 59), 4), (_ts(2019, 2, 28, 15, 0), 4)])
    mat = _collect("USDJPY", bars, JPY_POINT, tick, marks)
    assert (mat.counts["column_minutes"], mat.counts["missing_no_tick"]) == (1, 1)
    assert mat.days[st.slot_of(_ts(2019, 2, 28, 14, 59))].n_col == 1
    assert not mat.days[st.slot_of(_ts(2019, 2, 28, 15, 0))].observed


def test_survey_and_build_refuse_to_overwrite_earlier_outputs(tmp_path: Path) -> None:
    st.survey(_toy_inputs(), tmp_path / "s")
    with pytest.raises(st.ScanRefused, match="survey.json"):
        st.survey(_toy_inputs(), tmp_path / "s")
    _build(_toy_inputs(), _params("diff_global", Fraction(1)), tmp_path / "b", tmp_path / "v1")
    before = (tmp_path / "b" / "record" / "manifest.json").read_text(encoding="utf-8")
    with pytest.raises(st.ScanRefused, match="manifest.json"):
        _build(_toy_inputs(), _params("diff_global", Fraction(1)), tmp_path / "b", tmp_path / "v2")
    assert not (tmp_path / "v2").exists()
    assert (tmp_path / "b" / "record" / "manifest.json").read_text(encoding="utf-8") == before


def test_build_writes_the_minute_series_outside_the_record(tmp_path: Path) -> None:
    # 分ごとの系列（第5.2節の 4）: 材料と欠けの印を分ごとに残す。記録にはハッシュだけ。
    mat = _collect(
        "AUDJPY",
        _bars([(_ts(2019, 3, 12, 10, 0), 7), (_ts(2019, 3, 12, 10, 1), -1)]),
        JPY_POINT,
        None,
        {},
    )
    assert mat.series is not None
    rows = mat.series.select("minute", "material", "missing", "column_points").rows()
    assert rows == [
        (_ts(2019, 3, 12, 10, 0), "column", "", 7),
        (_ts(2019, 3, 12, 10, 1), "none", "negative_column", -1),
    ]
    manifest = _build(_toy_inputs(), _params("diff_global", Fraction(1)), tmp_path, tmp_path / "v")
    assert set(manifest["series_files_sha256"]) == {"USDJPY"}
    assert (tmp_path / "series" / "series_USDJPY.parquet").is_file()


def test_tick_rows_of_the_series_keep_the_five_representatives(tmp_path: Path) -> None:
    mat = _usdjpy_material(tmp_path)
    assert mat.series is not None
    tick_rows = mat.series.filter(pl.col("material") == "tick")
    assert tick_rows.select("tick_first", "tick_mean").rows() == [("3/1", "3/1")]
    missing = dict(
        mat.series.filter(pl.col("material") == "none").select("minute", "missing").rows()
    )
    assert missing[_ts(2019, 3, 12, 10, 1)] == "no_tick"
    assert missing[_ts(2019, 3, 12, 10, 2)] == "negative_column"


def test_tables_root_must_be_outside_the_record_and_series_folders(tmp_path: Path) -> None:
    out = tmp_path / "out"
    for tables in (out, tmp_path / "series"):
        with pytest.raises(st.ScanRefused, match="同じフォルダ"):
            st.build(
                _toy_inputs(),
                _params("diff_global", Fraction(1)),
                out,
                tables,
                tmp_path / "series",
            )
    assert not out.exists()
    assert not (tmp_path / "series").exists()


def test_built_table_version_is_read_by_the_store_after_approval(tmp_path: Path) -> None:
    # ツールが書く表の版（D50 の実装 PR 2 の形）を、run が読む口で読めること。承認前は読めない。
    tables = tmp_path / "tables"
    manifest = _build(
        _toy_inputs(), _params("diff_global", Fraction(3, 4)), tmp_path / "out", tables
    )
    version = manifest["table_version"]
    ref = sp.SpreadTableRef(
        version_id=version["id"], research_part_digest=version["research_part_digest"]
    )
    unapproved = load_spread_table(tables, ref)
    assert isinstance(unapproved, sp.SpreadTableUnavailable)
    assert "not approved" in unapproved.cause
    path = _version_dir(tables) / "manifest.json"
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["approval"] is None
    assert written["table"]["sha256"] == version["table_sha256"]
    written["approval"] = {"by": "人工の承認者", "at_utc": "2026-12-20T00:00:00Z"}
    path.write_text(json.dumps(written, ensure_ascii=False), encoding="utf-8")
    table = load_spread_table(tables, ref)
    assert isinstance(table, sp.SpreadTable)
    assert table.partitions == {"USDJPY": sp.SymbolPartition("year", "3")}
    cell = table.cell("USDJPY", "2019", "middle", 0)
    assert cell is not None
    assert sp.value_text(cell.value) == "0.0055000"
    assert (cell.tick_days, cell.column_days, cell.both_days) == (0, 1, 1)


def test_pooled_correction_does_not_measure_each_pair() -> None:
    # まとめて 1 つの倍率は、通貨ごとの列の平均が 0 でも測れる（Codex の指摘）。
    # 同じ取引日・同じ鍵に USDJPY（列 2、tick 4）と EURUSD（列 0、tick 2）: まとめた倍率は
    # 日ごとの平均の比 = (4 + 2) / (2 + 0) = 3。
    mon = date(2019, 3, 4)
    overlaps = [_ov("USDJPY", mon, 0, 2, _same(4)), _ov("EURUSD", mon, 0, 0, _same(2))]
    fit = st.correction(overlaps, "ratio_global", "first", "3", ratio_agg="day_mean_ratio")
    assert fit.value("AUDJPY", None) == 3
    # 通貨ごとに測るまとめ方では、EURUSD の倍率を測れないので止まる。
    for pooling in ("per_pair", "equal_weight"):
        with pytest.raises(st.InsufficientMaterial):
            st.correction(
                overlaps,
                "ratio_global",
                "first",
                "3",
                pooling=pooling,
                ratio_agg="day_mean_ratio",
            )


def test_short_session_keeps_the_ny_17_boundary_of_the_trading_day() -> None:
    # 短縮のセッション（カレンダー fx_ny17_oanda 版 1: 2018-12-25 の 17:00〜17:10 は東京サーバーの
    # 再開の遅れで閉場）。取引日の境目は休場と短縮によらず NY 17:00
    # （D50 第4.2節、第0.3節の v0.7 の注記）。
    calendar = load_calendar(REPO / st.CALENDAR)
    # 2018-12-25 17:00 NY = 22:00 UTC（冬時間）。17:05 は閉場、17:10 から開場。
    closed, opened = _ts(2018, 12, 25, 22, 5), _ts(2018, 12, 25, 22, 10)
    assert not calendar.is_open(UtcTime(datetime.fromtimestamp(closed, UTC)))
    assert calendar.is_open(UtcTime(datetime.fromtimestamp(opened, UTC)))
    # どちらの分も、火曜 17:00 に始まる取引日の 17:00〜17:15 のマス（番号 0）に入る。
    for minute in (closed, opened):
        s = st.slot_of(minute)
        assert (s.start_date, s.slot, st.kind_of("3", s.start_weekday)) == (
            date(2018, 12, 25),
            0,
            "middle",
        )
    # カレンダーの件数: 番号 0 のマスは 17:10〜17:15 の開場の分を含むので数える。
    # 12-24 に始まる取引日（12-25 の取引日単位の休場）はどのマスにも入らない。
    slots = st.calendar_slots(calendar, _ts(2018, 12, 23), _ts(2018, 12, 29))
    assert st.Slot(date(2018, 12, 25), 0) in slots
    assert not any(s.start_date == date(2018, 12, 24) for s in slots)
    # 日曜・火曜・水曜・木曜に始まる 4 取引日 × 96。
    assert len(slots) == 4 * 96
    # 閉場の分に 1 分足の記録があれば、同じマスの記録として数えるが、観測には入れない
    # （第4.2節「休場の分はどのマスの観測にもならない」。Codex の指摘）。
    mat = _collect("AUDJPY", _bars([(closed, 3), (opened, 4)]), JPY_POINT, None, {})
    cell = mat.days[st.Slot(date(2018, 12, 25), 0)]
    assert (cell.records, cell.n_col, cell.sum_col) == (2, 1, 4)
    assert mat.counts["missing_calendar_closed"] == 1
    assert mat.series is not None
    assert dict(mat.series.select("minute", "missing").rows())[closed] == "calendar_closed"
    # 取引日単位の休場（12-24 17:00〜12-25 17:00）の記録だけがある日は、観測のある日にならない。
    holiday = _ts(2018, 12, 25, 12, 0)
    only = _collect("AUDJPY", _bars([(holiday, 5)]), JPY_POINT, None, {})
    (day,) = only.days.values()
    assert (day.records, day.observed) == (1, False)


def test_per_pair_correction_stops_for_a_tick_pair_without_material(tmp_path: Path) -> None:
    # 通貨ごとのまとめ方で、tick のある通貨に重なりの分が無いときは、まとめた値に代えずに止める
    # （Codex の指摘。2 回目の答え 4 = B・8 = A）。
    mon = date(2019, 3, 4)
    fit = st.correction(
        [_ov("USDJPY", mon, 0, 2, _same(4))],
        "ratio_global",
        "first",
        "3",
        pooling="per_pair",
        ratio_agg="day_mean_ratio",
    )
    assert fit.value("USDJPY", None) == 2
    assert fit.value("AUDJPY", None) == 2  # tick の無い通貨はまとめた値
    with pytest.raises(st.InsufficientMaterial):
        fit.value("EURUSD", None)  # tick のある通貨で材料が無い
    inputs = _toy_inputs()
    eurusd = st.Material(
        pair="EURUSD", point=Decimal("0.00001"), days=dict(inputs.materials["USDJPY"].days)
    )
    inputs.materials["EURUSD"] = eurusd
    with pytest.raises(st.InsufficientMaterial, match="補正の材料"):
        _build(
            inputs,
            _params("ratio_global", Fraction(3, 4), pooling="per_pair"),
            tmp_path / "out",
            tmp_path / "v.json",
        )


def test_the_record_holds_the_code_in_the_identity_and_the_clue_outside_it(tmp_path: Path) -> None:
    # D50 第6.3.1節の v0.15 の注記。表の値を決めるコードのハッシュは識別の材料に、作ったコミットと
    # 依存を固定するファイルのハッシュは外側の欄に残る。
    def built(
        name: str, hashes: dict[str, Any], clue: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        inputs = _toy_inputs()
        inputs.hashes, inputs.built_from = hashes, clue
        tables = tmp_path / name / "tables"
        record = _build(inputs, _params("diff_global", Fraction(1)), tmp_path / name, tables)
        text = (_version_dir(tables) / "manifest.json").read_text(encoding="utf-8")
        return json.loads(text), record

    code = st.code_hashes()
    clue = {"git_commit": "人工のコミット 1"}
    one, record = built("one", code, clue)
    assert one["identity"]["inputs"] == record["inputs"] == code
    assert one["built_from"] == record["built_from"] == clue
    # コミットだけが違えば、同じ表の版。
    two, _ = built("two", code, {"git_commit": "人工のコミット 2"})
    assert two["id"] == one["id"]
    # 共通のコードが 1 つでも違えば、値が同じでも別の表の版（研究期間の部分は同じ）。
    shared = {**code["shared_code_sha256"], "tools/survey/tick_time_table.py": "a" * 64}
    three, _ = built("three", {**code, "shared_code_sha256": shared}, clue)
    assert three["id"] != one["id"]
    assert three["research_part_digest"] == one["research_part_digest"]


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def test_built_from_names_the_commit_and_the_lock_file(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    with pytest.raises(st.ScanRefused, match="材料を読む前に止めた"):
        st.built_from(tmp_path)  # コミットが無い
    lock = tmp_path / st.LOCK_FILE
    lock.write_text("人工の依存 1\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "人工")
    clue = st.built_from(tmp_path)
    assert clue == {
        "git_commit": _git(tmp_path, "rev-parse", "HEAD"),
        "uncommitted_changes": False,
        "dependency_lock": {
            "path": "uv.lock",
            "sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
        },
    }
    # 版管理に入っていないファイルは、直しの有無に数えない。
    (tmp_path / "untracked.txt").write_text("人工\n", encoding="utf-8")
    assert st.built_from(tmp_path) == clue
    lock.write_text("人工の依存 2\n", encoding="utf-8")
    assert st.built_from(tmp_path)["uncommitted_changes"] is True
    lock.unlink()
    with pytest.raises(st.ScanRefused, match="材料を読む前に止めた"):
        st.built_from(tmp_path)


def test_the_tool_stops_before_reading_when_the_clue_cannot_be_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_root: Path) -> dict[str, Any]:
        raise st.ScanRefused("人工")

    def reader(_pair: str) -> pl.DataFrame:
        raise AssertionError("1 分足を読んだ")

    monkeypatch.setattr(st, "built_from", refuse)
    with pytest.raises(st.ScanRefused, match="人工"):
        st.load_inputs(tmp_path, reader, REPO, pairs=("AUDJPY",))
