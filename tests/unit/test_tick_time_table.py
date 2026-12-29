"""tick の CSV 用の時刻の規則の表のツール（D50 第5.2.1節）の単体テスト。

人工のデータだけを使う（値は架空）。
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.app.config.loader import load_yaml_mapping
from odyssey_fx.app.config.time_rules import load_time_rule_table
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.access import AccessClass
from odyssey_fx.marketdata.domain.snapshot import PartitionId, PartitionRecord
from odyssey_fx.marketdata.domain.time_rule import TimeRuleTable
from tests.fixtures.backtest.conversion import minute_series
from tools.survey import tick_time_table as tt

pytestmark = pytest.mark.repo_inputs(
    "docs/decisions/0013-data-layout-and-gitignore.md",
    "docs/design/D50_time_varying_spread.md",
    "docs/design/time_rules/",
)

REPO = Path(__file__).resolve().parents[2]
HOUR = 3600
HEADER = "<DATE>\t<TIME>\t<BID>\t<ASK>\t<LAST>\t<VOLUME>\t<FLAGS>\n"


# --- 人工のデータ ---------------------------------------------------------------------------


def _price(utc_minute: int) -> str:
    """UTC の分ごとに違う架空の売値（3 桁）。"""
    return f"{100 + (utc_minute // 60 * 7919) % 1000 / 1000:.3f}"


def _session_minutes(friday: date) -> range:
    """その週の開場から閉場までの UTC の分（秒）。"""
    w = tt.Week(friday)
    open_utc = int((w.close_utc - timedelta(days=5)).timestamp())
    close_utc = int(w.close_utc.timestamp())
    return range(open_utc, close_utc, 60)


def _write_month(
    root: Path,
    pair: str,
    year: int,
    month: int,
    rule: str | Callable[[tt.Week], int] = "US",
    stop_early_min: int = 0,
) -> Path:
    """日本時間の 1 か月の tick の CSV（1 分に 1 つ。時刻は規則 ``rule`` のずれの生の時刻）。"""
    tf = tt.TickFile(
        pair, year, month, root / pair / f"ticks_{pair}-oj5k_{year:04d}-{month:02d}.csv"
    )
    tf.path.parent.mkdir(parents=True, exist_ok=True)
    lo, hi = tf.start_utc.timestamp(), tf.end_utc.timestamp()
    rows = [HEADER]
    for w in tt.weeks() + [tt.Week(date(2024, 1, 5))]:
        offset = rule(w) if callable(rule) else w.offsets()[rule]
        for t in _session_minutes(w.friday):
            if not lo <= t < hi:
                continue
            if t + stop_early_min * 60 >= int(w.close_utc.timestamp()):
                continue
            raw = t + offset * HOUR + 30
            stamp = datetime.fromtimestamp(raw, UTC)
            rows.append(
                f"{stamp:%Y.%m.%d}\t{stamp:%H:%M:%S}.000\t{_price(t)}\t{_price(t)}\t\t0\t6\n"
            )
    tf.path.write_text("".join(rows), encoding="utf-8")
    return tf.path


def _mt5_reader(
    mt5_shift: int = 0, bump: str = "0", calls: list[str] | None = None
) -> Callable[[TimeRuleTable], tt.MinuteReader]:
    """MT5 の 1 分足の口（人工）。UTC の分の値は tick と同じ価格の道（``bump`` だけずらせる）。

    ``mt5_shift`` は MT5 の時刻の誤り（時間）。0 なら tick を正しい規則で直した UTC と同じ分に並ぶ。
    """

    def factory(_table: TimeRuleTable) -> tt.MinuteReader:
        def read(pair: str, windows: Sequence[tuple[int, int]]) -> dict[int, tt.Ohlc]:
            if calls is not None:
                calls.append(pair)
            out: dict[int, tt.Ohlc] = {}
            for lo, hi in windows:
                for t in range(lo - lo % 60, hi, 60):
                    v = Decimal(_price(t - mt5_shift * HOUR)) + Decimal(bump)
                    out[t] = (v, v, v, v)
            return out

        return read

    return factory


def _run(tmp_path: Path, reader: Callable[[TimeRuleTable], tt.MinuteReader]) -> dict[str, Any]:
    return tt.run(
        tmp_path / "csv",
        tmp_path / "work",
        tmp_path / "table.yaml",
        reader,
        repo_root=REPO,
        log=lambda _m: None,
    )


def _week(summary: dict[str, Any], pair: str, friday: str) -> dict[str, Any]:
    return next(w for w in summary["weeks"] if w["pair"] == pair and w["friday"] == friday)


# --- 週と規則 ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("friday", "us", "eu"),
    [
        ("2019-03-08", 2, 2),  # 両方冬
        ("2019-03-15", 3, 2),  # 春の米欧の間
        ("2019-03-29", 3, 2),  # 春の米欧の間（日曜が欧州の切替日の前の週）
        ("2019-07-12", 3, 3),  # 両方夏
        ("2019-11-01", 3, 2),  # 秋の米欧の間
        ("2019-11-08", 2, 2),
    ],
)
def test_week_offsets(friday: str, us: int, eu: int) -> None:
    w = tt.Week(date.fromisoformat(friday))
    assert w.offsets() == {"US": us, "EU": eu}
    assert w.discriminating() is (us != eu)


def test_offsets_do_not_change_inside_any_week() -> None:
    """夏時間の切替は週末の休場の中なので、日曜の開場と金曜の閉場で変換が同じ。"""
    for w in tt.weeks():
        opening = w.close_utc - timedelta(days=5) + timedelta(minutes=1)
        assert {r: tt.rule_offset(r, opening) for r in tt.CANDIDATES} == w.offsets()


def test_weeks_cover_the_research_period_by_sundays() -> None:
    ws = tt.weeks()
    assert ws[0].sunday == date(2017, 1, 1)
    assert ws[-1].sunday == date(2023, 12, 31)
    assert all(b.sunday - a.sunday == timedelta(days=7) for a, b in zip(ws, ws[1:], strict=False))


# --- 2024 年以降を開かない ------------------------------------------------------------------


def test_tick_files_choose_research_months_by_name_only(tmp_path: Path) -> None:
    d = tmp_path / "USDJPY"
    d.mkdir()
    for name in (
        "ticks_USDJPY-oj5k_2016-12.csv",
        "ticks_USDJPY-oj5k_2019-03.csv",
        "ticks_USDJPY-oj5k_2024-01.csv",
        "ticks_EURJPY-oj5k_2019-03.csv",
        "notes.txt",
    ):
        (d / name).write_text("x", encoding="utf-8")
    chosen, skipped = tt.tick_files(tmp_path, "USDJPY")
    assert [c.path.name for c in chosen] == ["ticks_USDJPY-oj5k_2019-03.csv"]
    assert "ticks_USDJPY-oj5k_2024-01.csv" in skipped
    assert "ticks_USDJPY-oj5k_2016-12.csv" in skipped


def test_read_raw_ticks_stops_at_a_row_from_2024(tmp_path: Path) -> None:
    path = tmp_path / "t.csv"
    path.write_text(
        HEADER + "2023.12.31\t23:59:59.000\t1.0\t1.1\t\t\n2024.01.01\t00:00:00.000\t1.0\t1.1\t\t\n",
        encoding="utf-8",
    )
    with pytest.raises(tt.RawTimeOutOfRange):
        list(tt.read_raw_ticks(path, hashlib.sha256()))


def test_read_raw_ticks_reads_raw_times_and_hashes_every_byte(tmp_path: Path) -> None:
    path = tmp_path / "t.csv"
    text = HEADER + "2019.03.15\t23:59:58.250\t100.001\t100.004\t\t\nshort\n"
    path.write_text(text, encoding="utf-8")
    sha = hashlib.sha256()
    rows = list(tt.read_raw_ticks(path, sha))
    raw = int(datetime(2019, 3, 15, 23, 59, 58, 250000, tzinfo=UTC).timestamp() * 1000)
    assert rows == [(raw, "100.001")]
    assert sha.hexdigest() == hashlib.sha256(text.encode()).hexdigest()


def _record(access_class: AccessClass, end: str) -> PartitionRecord:
    return PartitionRecord(
        partition_id=PartitionId(
            series=minute_series(Symbol("USDJPY")),
            access_class=access_class,
            period_start=None,
        ),
        interval=Interval(start=UtcTime.parse("2017-01-01T22:00:00Z"), end=UtcTime.parse(end)),
        bar_count=1,
        digest=ContentDigest(algorithm="sha256", hex="0" * 64),
    )


def test_mt5_partition_guard_refuses_partitions_after_2023() -> None:
    with pytest.raises(tt.ScanRefused):
        tt.require_research_partition(_record(AccessClass.RESEARCH_HISTORY, "2024-01-02T00:00:00Z"))
    tt.require_research_partition(_record(AccessClass.RESEARCH_HISTORY, "2023-12-29T22:00:00Z"))


def test_mt5_snapshots_are_the_standard_set_of_research_policy_v6() -> None:
    policy = load_yaml_mapping(REPO / "configs/policies/research/research_policy_v6.yaml")
    text = json.dumps(policy)
    for pair, snapshot in tt.MT5_SNAPSHOTS.items():
        assert snapshot in text, pair


# --- 閉場の読み -----------------------------------------------------------------------------


def _bars(raw_ms: Sequence[int]) -> tuple[list[int], dict[int, tt.MinuteBar]]:
    bars = tt.aggregate_minutes((r, "100.000") for r in raw_ms)
    return sorted(bars), bars


FRI = date(2019, 3, 15)
#: どの tick も覆うファイルの区間（1 つのファイルの中の場面）。
WHOLE = [(0, 4_000_000_000_000)]


def _close_ms(offset_h: int, extra_s: int = -2) -> int:
    return int((tt.Week(FRI).close_utc.timestamp() + offset_h * HOUR + extra_s) * 1000)


@pytest.mark.parametrize(("offset", "rules"), [(3, ("US",)), (2, ("EU",))])
def test_read_close_reads_the_rule_from_the_last_tick(offset: int, rules: tuple[str, ...]) -> None:
    last = _close_ms(offset)
    keys, bars = _bars([last - 60_000, last, last + 49 * HOUR * 1000])
    r = tt.read_close(tt.Week(FRI), keys, bars, WHOLE)
    assert r.readable and r.offset_h == offset and r.rules == rules


def test_read_close_needs_a_weekend_gap_and_a_sharp_boundary() -> None:
    # 週の最後の tick（土曜 6 時の生の時刻）から次の週の最初の tick まで 19 時間（休場が短い）。
    late = _close_ms(9)
    keys, bars = _bars([late, late + 19 * HOUR * 1000])
    assert tt.read_close(tt.Week(FRI), keys, bars, WHOLE).reason == "no_weekend_gap"
    # ファイルが最後の tick の後 5 時間で終わる（その先が休場かを確かめられない）。
    last = _close_ms(3)
    keys, bars = _bars([last, last + 30 * 86_400_000])
    early_end = [(0, last + 3 * HOUR * 1000)]
    assert tt.read_close(tt.Week(FRI), keys, bars, early_end).reason == "no_weekend_gap"
    blurred = _close_ms(3, extra_s=-20 * 60)
    keys, bars = _bars([blurred, blurred + 49 * HOUR * 1000])
    assert tt.read_close(tt.Week(FRI), keys, bars, WHOLE).reason == "boundary_blurred"
    keys, bars = _bars([])
    assert tt.read_close(tt.Week(FRI), keys, bars, WHOLE).reason == "no_ticks"


def test_read_close_at_the_end_of_a_file_uses_the_file_span() -> None:
    last = _close_ms(3)
    keys, bars = _bars([last])
    lo = last - 30 * 86_400_000
    assert tt.read_close(tt.Week(FRI), keys, bars, [(lo, last + 40 * HOUR * 1000)]).readable
    short = tt.read_close(tt.Week(FRI), keys, bars, [(lo, last + 5 * HOUR * 1000)])
    assert short.reason == "no_weekend_gap"


# --- 比べ -----------------------------------------------------------------------------------


def _ohlc(v: str) -> tt.Ohlc:
    d = Decimal(v)
    return (d, d, d, d)


def _paths(shift: int, bump: str = "0") -> tuple[dict[int, tt.Ohlc], dict[int, tt.Ohlc]]:
    base = 1_552_000_000 // 60 * 60
    tick = {base + 60 * i + shift * HOUR: _ohlc(_price(base + 60 * i)) for i in range(300)}
    mt5 = {
        base + 60 * i: _ohlc(str(Decimal(_price(base + 60 * i)) + Decimal(bump)))
        for i in range(-400, 700)
    }
    return tick, mt5


def test_compare_week_finds_the_exact_shift() -> None:
    tick, mt5 = _paths(3)
    c = tt.compare_week(tick, mt5, Decimal("0.001"))
    assert (c.evidence, c.shift_hours, c.exact_ratio) == ("exact", 3, 1.0)


def test_compare_week_falls_back_to_the_smallest_difference() -> None:
    tick, mt5 = _paths(2, bump="0.002")
    c = tt.compare_week(tick, mt5, Decimal("0.001"))
    assert (c.evidence, c.shift_hours, c.exact_ratio) == ("diff_only", 2, 0.0)
    best = next(s for s in c.stats if s.shift_hours == 2)
    assert best.median_abs_close_diff_points == 2.0


def test_compare_week_without_overlap_or_with_a_tie_is_not_discriminating() -> None:
    assert tt.compare_week({}, {}, Decimal("0.001")).evidence == "none"
    flat = {1_552_000_000 + 60 * i: _ohlc("100.000") for i in range(600)}
    assert tt.compare_week(flat, dict(flat), Decimal("0.001")).evidence == "ambiguous"


# --- 判定 -----------------------------------------------------------------------------------


def _obs(
    friday: date = FRI,
    close: tt.CloseReading | None = None,
    comp: tt.Comparison | None = None,
    partner: tt.Partner | None = None,
) -> tt.WeekObservation:
    return tt.WeekObservation(
        "USDJPY",
        friday.isoformat(),
        100,
        close or tt.CloseReading(True, "", "x", 3, -0.0, ("US",)),
        comp or tt.Comparison("diff_only", 3, 0.0, ()),
        partner or tt.Partner(1, "assumed_differs", 2, False),
    )


WINTER = tt.CloseReading(True, "", "x", 2, 0.0, ("US", "EU"))


def test_c2a_confirms_with_the_partner_assumed_mark() -> None:
    j = tt.judge_week(tt.Week(FRI), "USDJPY", _obs(), [WINTER])
    assert (j.status, j.rule, j.offset, j.candidate_offsets) == ("確認済み", "US", 3, ())
    assert j.partner_assumed is True and j.mark == "confirmed"


@pytest.mark.parametrize(
    ("controls", "comp", "why"),
    [
        ([], None, "C3"),
        ([tt.CloseReading(True, "", "x", 3, 0.0, ("US",))], None, "C3"),
        ([tt.CloseReading(False, "boundary_blurred")], None, "C3"),
        ([WINTER], tt.Comparison("diff_only", 2, 0.0, ()), "C7"),
        ([WINTER], tt.Comparison("ambiguous", None, None, ()), "C8"),
        ([WINTER], tt.Comparison("none", None, None, ()), "C8"),
    ],
)
def test_c2a_needs_c3_and_c7(
    controls: list[tt.CloseReading], comp: tt.Comparison | None, why: str
) -> None:
    j = tt.judge_week(tt.Week(FRI), "USDJPY", _obs(comp=comp), controls)
    assert j.status == "仮定付き" and j.mark == "assumed_differs"
    assert j.offset == 3 and j.candidate_offsets == (2,)
    assert any(why in d for d in j.detail)


def test_c2b_confirms_even_without_a_readable_close() -> None:
    obs = _obs(
        close=tt.CloseReading(False, "no_weekend_gap"),
        comp=tt.Comparison("exact", 2, 0.95, ()),
    )
    j = tt.judge_week(tt.Week(FRI), "USDJPY", obs, [])
    assert (j.status, j.rule, j.offset) == ("確認済み", "EU", 2)


def test_conflicting_evidence_keeps_the_week_assumed() -> None:
    obs = _obs(comp=tt.Comparison("exact", 2, 0.95, ()))  # 閉場は米国式 +3、一致は +2
    j = tt.judge_week(tt.Week(FRI), "USDJPY", obs, [WINTER])
    assert j.status == "仮定付き" and "食い違う" in j.reason


def test_circular_partner_week_stays_assumed() -> None:
    obs = _obs(comp=tt.Comparison("exact", 3, 1.0, ()), partner=tt.Partner(3, "confirmed", 3, True))
    j = tt.judge_week(tt.Week(FRI), "USDJPY", obs, [WINTER])
    assert j.status == "仮定付き" and "循環" in j.reason


def test_same_conversion_week_stays_assumed_even_with_an_exact_match() -> None:
    winter = date(2019, 3, 8)
    obs = _obs(
        friday=winter,
        close=WINTER,
        comp=tt.Comparison("exact", 2, 1.0, ()),
    )
    j = tt.judge_week(tt.Week(winter), "USDJPY", obs, [WINTER])
    assert (j.status, j.mark, j.candidate_offsets) == ("仮定付き", "assumed_same", ())
    assert "D12-53 (b)" in j.reason


def test_week_without_ticks_is_assumed_for_lack_of_material() -> None:
    j = tt.judge_week(tt.Week(FRI), "EURJPY", None, [])
    assert j.status == "仮定付き" and j.reason.startswith("C8 (i)")


# --- 通しの流れ（人工の CSV と人工の MT5 の口） ------------------------------------------


def test_end_to_end_table_is_loadable_and_resumes_from_the_work_record(tmp_path: Path) -> None:
    csv = tmp_path / "csv"
    _write_month(csv, "USDJPY", 2019, 3)  # 米国式の時刻
    _write_month(csv, "USDJPY", 2023, 3)  # 比べ相手が循環になる週を含む
    _write_month(csv, "EURJPY", 2019, 3, rule="EU")  # 欧州式の時刻
    # 研究期間の外の名前のファイルは、読めないファイルにしておく（開けば止まる）。
    late = csv / "USDJPY" / "ticks_USDJPY-oj5k_2024-01.csv"
    late.write_text("x", encoding="utf-8")
    os.chmod(late, 0)
    calls: list[str] = []
    try:
        summary = _run(tmp_path, _mt5_reader(calls=calls))
    finally:
        os.chmod(late, 0o600)
    assert "ticks_USDJPY-oj5k_2024-01.csv" in summary["skipped_files_not_opened"]["USDJPY"]
    # USDJPY 2019 の米欧の間の 3 週は確認済み（米国式 +3）。比べ相手（MT5 の行 1）は仮定付き。
    for friday in ("2019-03-15", "2019-03-22", "2019-03-29"):
        w = _week(summary, "USDJPY", friday)
        assert (w["status"], w["rule"], w["offset"]) == ("確認済み", "US", 3), friday
        assert w["partner_assumed"] is True
    # 両方冬の週は証拠があっても仮定付き。
    assert _week(summary, "USDJPY", "2019-03-08")["mark"] == "assumed_same"
    # 2023 の米欧の間は循環で仮定付き。
    assert "循環" in _week(summary, "USDJPY", "2023-03-17")["reason"]
    # EURJPY は欧州式の時刻なので、閉場は +2。比べ相手の MT5 の標準も欧州式なので比べも +2。
    w = _week(summary, "EURJPY", "2019-03-15")
    assert (w["status"], w["rule"], w["offset"]) == ("確認済み", "EU", 2)
    c = summary["counts"]
    assert c["USDJPY"]["2019"]["confirmed"] == 3
    assert c["EURUSD"]["2019"]["confirmed"] == 0
    assert c["EURUSD"]["2019"]["assumed_with_ticks"] == 0
    # 表は MT5 の表と同じ読込で読める（承認済みの一覧はテストの中だけの人工のもの）。
    table_path = tmp_path / "table.yaml"
    sha = hashlib.sha256(table_path.read_bytes()).hexdigest()
    assert sha == summary["table_sha256"]
    approved = tmp_path / "approved.yaml"
    approved.write_text(
        "schema_version: 1\ntables:\n  - id: oanda_tick_csv_time_rules\n    version: 1\n"
        f"    file: x\n    sha256: {sha}\n    judgment_criteria_version: 2\n"
        "    approved_by: [test]\n    file_recorded_by: test\n    revoked: null\n",
        encoding="utf-8",
    )
    table = load_time_rule_table(table_path, approved)
    row = table.row_for("USDJPY", date(2019, 3, 12))
    assert row is not None and row.mark.value == "confirmed" and row.standard_offset_hours == 3
    assert table.row_for("GBPJPY", date(2021, 6, 1)) is not None
    text = table_path.read_text(encoding="utf-8")
    assert tt.PARTNER_ASSUMED in text
    assert "100." not in text  # 価格の水準を書かない
    # 2 回目は途中の記録を使い、MT5 の口を呼ばない。表は同じバイト列。
    assert calls == ["USDJPY", "EURJPY"]
    again = _run(tmp_path, _mt5_reader(calls=calls))
    assert calls == ["USDJPY", "EURJPY"]
    assert again["table_sha256"] == sha


def test_shifted_partner_does_not_confirm(tmp_path: Path) -> None:
    """比べ相手の時刻が 1 時間ずれていれば、売値の比べが閉場と別のずれを示し、確認済みにしない。"""
    _write_month(tmp_path / "csv", "USDJPY", 2019, 3)
    summary = _run(tmp_path, _mt5_reader(mt5_shift=1))
    w = _week(summary, "USDJPY", "2019-03-15")
    assert w["status"] == "仮定付き"


def test_blurred_closes_without_exact_match_stay_assumed(tmp_path: Path) -> None:
    """閉場が読めず（最後の tick が 40 分早い）、完全一致も無い週は確認済みにならない。"""
    _write_month(tmp_path / "csv", "USDJPY", 2019, 3, stop_early_min=40)
    summary = _run(tmp_path, _mt5_reader(bump="0.002"))
    w = _week(summary, "USDJPY", "2019-03-15")
    assert w["status"] == "仮定付き"


# --- 版管理の中の表と、ハッシュの 3 か所の記録 ------------------------------------------

TABLE = REPO / "docs/design/time_rules/tick_time_rule_table_v1.yaml"
TICK_APPROVED = REPO / "docs/design/time_rules/approved_time_rule_tables_tick.yaml"


def test_committed_table_is_loadable_and_its_hash_is_recorded_in_three_places() -> None:
    sha = hashlib.sha256(TABLE.read_bytes()).hexdigest()
    table = load_time_rule_table(TABLE, TICK_APPROVED)
    assert table.table_id == "oanda_tick_csv_time_rules" and table.version == 1
    assert table.pairs == tt.PAIRS
    adr = (REPO / "docs/decisions/0013-data-layout-and-gitignore.md").read_text(encoding="utf-8")
    d50 = (REPO / "docs/design/D50_time_varying_spread.md").read_text(encoding="utf-8")
    assert sha in adr and sha in d50


def test_research_list_of_approved_tables_does_not_name_the_tick_table() -> None:
    """研究ポリシーの前提の一覧は変えない（別の一覧に置く）。"""
    text = (REPO / "docs/design/time_rules/approved_time_rule_tables.yaml").read_text(
        encoding="utf-8"
    )
    assert "oanda_tick_csv_time_rules" not in text


def test_existing_table_with_other_content_is_not_overwritten(tmp_path: Path) -> None:
    _write_month(tmp_path / "csv", "USDJPY", 2019, 3)
    out = tmp_path / "table.yaml"
    out.write_text("recorded\n", encoding="utf-8")
    with pytest.raises(tt.ScanRefused):
        _run(tmp_path, _mt5_reader())
    assert out.read_text(encoding="utf-8") == "recorded\n"


def test_work_record_is_not_reused_when_an_input_file_changes(tmp_path: Path) -> None:
    """同じ名前でも中身の違う tick の CSV なら、途中の記録を使わずに読み直す。"""
    path = _write_month(tmp_path / "csv", "USDJPY", 2019, 3)
    calls: list[str] = []
    first = _run(tmp_path, _mt5_reader(calls=calls))
    assert _week(first, "USDJPY", "2019-03-15")["status"] == "確認済み"
    (tmp_path / "table.yaml").unlink()
    _write_month(tmp_path / "csv", "USDJPY", 2019, 3, rule="EU")  # 同じ名前、別の中身
    assert path.exists()
    second = _run(tmp_path, _mt5_reader(calls=calls))
    assert calls == ["USDJPY", "USDJPY"]
    w = _week(second, "USDJPY", "2019-03-15")
    assert (w["status"], w["rule"]) == ("確認済み", "EU")


def test_read_close_does_not_read_the_end_of_a_middle_file_as_the_close() -> None:
    """途中のファイルの終わり（次の tick は次のファイル）を、週末の閉場として読まない。"""
    file_end = _close_ms(0, extra_s=-6 * HOUR)  # 金曜の閉場より前にファイルが終わる
    last = file_end + 2 * HOUR * 1000 - 60_000  # 生の時刻（UTC + 2 時間）で終わりの直前
    later = last + 700 * 86_400_000  # 次のファイル（約 2 年後）の最初の tick
    keys, bars = _bars([last, later])
    spans = [(file_end - 30 * 86_400_000, file_end), (later - 3 * HOUR * 1000, later + 86_400_000)]
    assert tt.read_close(tt.Week(FRI), keys, bars, spans).reason == "no_weekend_gap"


# --- 循環の名指し（PR #510 の仮置き 8 = B） ---------------------------------------------


def _mt5_table() -> TimeRuleTable:
    return load_time_rule_table(REPO / tt.MT5_TABLE, REPO / tt.MT5_APPROVED)


def test_named_circular_row_is_circular() -> None:
    p = tt.partner_of(_mt5_table(), "USDJPY", tt.Week(date(2023, 3, 17)))
    assert (p.row, p.mark, p.circular) == (3, "confirmed", True)


def test_assumed_partner_row_is_not_circular_even_without_a_name() -> None:
    p = tt.partner_of(_mt5_table(), "USDJPY", tt.Week(FRI), circular_rows={})
    assert (p.row, p.mark, p.circular) == (1, "assumed_differs", False)


def test_confirmed_row_outside_the_names_of_a_listed_version_is_not_circular() -> None:
    names = {("oanda_mt5_time_rules", 1): frozenset[int]()}
    p = tt.partner_of(_mt5_table(), "USDJPY", tt.Week(date(2023, 3, 17)), circular_rows=names)
    assert (p.row, p.circular) == (3, False)


def test_confirmed_row_of_an_unlisted_version_stops() -> None:
    names = {("oanda_mt5_time_rules", 2): frozenset({3})}
    with pytest.raises(tt.UnlistedConfirmedRow, match="名指し"):
        tt.partner_of(_mt5_table(), "USDJPY", tt.Week(date(2023, 3, 17)), circular_rows=names)


def test_circular_names_cover_exactly_the_confirmed_rows_of_the_approved_mt5_table() -> None:
    table = _mt5_table()
    confirmed = {r.row for r in table.rows if r.mark.value == "confirmed"}
    assert confirmed == {3}
    assert tt.CIRCULAR_MT5_ROWS[(table.table_id, table.version)] == frozenset({3})
