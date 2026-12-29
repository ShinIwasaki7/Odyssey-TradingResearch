"""ズレの測定のツール: R・C の値・統計・読む口・出力（D29 §6.3.7 の U10〜U14・U16）。

値・価格・金利・日付はすべて人工（実際の値と一致させない）。価格は偽物の読み方で渡し、snapshot は
読まない（読む前の守りは partition の記録と偽物の store で確かめる）。
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.access import AccessClass
from odyssey_fx.marketdata.domain.snapshot import PartitionId, PartitionRecord
from odyssey_fx.marketdata.domain.swap_table import (
    EARLY_PERIOD_UNSELECTED,
    SwapTable,
    SwapTableRef,
    SwapValue,
)
from tests.fixtures.backtest.conversion import minute_series
from tests.fixtures.swap_discrepancy import CONFIG, REPO_ROOT, trading_days
from tools.ops.swap_discrepancy.compute import (
    GroupStats,
    Measurement,
    RateSeries,
    c_value,
    measure,
    r_value,
)
from tools.ops.swap_discrepancy.config import Config, load_config
from tools.ops.swap_discrepancy.prices import (
    MinuteCloses,
    PriceRefused,
    parse_snapshot_args,
    pick_close,
    read_minute_closes,
)
from tools.ops.swap_discrepancy.report import report_html, report_payload

_REF = SwapTableRef(version_id="a" * 64, research_part_digest="b" * 64)
_RATES = {
    "US": RateSeries((date(2019, 1, 1),), (Decimal("2.00"),)),
    "JP": RateSeries((date(2019, 1, 1),), (Decimal("0.00"),)),
}


@pytest.fixture(scope="module")
def config() -> Config:
    return load_config(REPO_ROOT / CONFIG)


def _table(values: dict[tuple[date, str, str], tuple[str, bool]]) -> SwapTable:
    return SwapTable(
        ref=_REF,
        early_period_method=EARLY_PERIOD_UNSELECTED,
        values={
            key: SwapValue(trade_date=key[0], value=Decimal(v), assumed=a)
            for key, (v, a) in values.items()
        },
    )


def _group(result: Measurement, symbol: str, side: str, method: str, segment: str) -> GroupStats:
    (found,) = [
        g
        for g in result.groups
        if (g.symbol, g.side, g.method, g.segment) == (symbol, side, method, segment)
    ]
    return found


# --- U10: R の計算 ----------------------------------------------------------------------------


def test_u10_r_matches_the_hand_calculation(config: Config) -> None:
    long = r_value(
        side="LONG",
        price=Decimal("100.00"),
        base_rate=Decimal("2.00"),
        quote_rate=Decimal("0.00"),
        days=3,
        config=config,
    )
    short = r_value(
        side="SHORT",
        price=Decimal("100.00"),
        base_rate=Decimal("2.00"),
        quote_rate=Decimal("0.00"),
        days=3,
        config=config,
    )
    assert long.quantize(Decimal("0.0001")) == Decimal("164.3836")
    assert str(long).startswith("164.3835")
    assert short == -long


def test_u10_wednesday_counts_three_days_and_a_missing_price_is_not_made(
    config: Config,
) -> None:
    days = trading_days(date(2019, 4, 1), date(2019, 4, 5))
    wednesday = date(2019, 4, 3)
    assert wednesday in days
    public = {(d, "USDJPY", side): ("1", False) for d in days for side in ("LONG", "SHORT")}
    expected = {d: Decimal(3 if d == wednesday else 1) * 1000000 * 2 / 100 / 365 for d in days}
    prices = {("USDJPY", d): Decimal("100") for d in days if d != date(2019, 4, 5)}
    result = measure(
        config=config, days=days, table=_table(public), rates=_RATES, prices=prices, tfx={}
    )
    seg = "2019-04-01〜2020-05-01"
    group = _group(result, "USDJPY", "LONG", "R", seg)
    assert group.days == len(days) - 1
    assert group.not_made == 1
    diffs = sorted(expected[d] - 1 for d in days if d != date(2019, 4, 5))
    assert Decimal(group.max_abs or "0") == max(diffs).quantize(Decimal("0.0001"))


# --- U11・U16: C は換算せず、同じ取引日で、売りは符号を逆 ----------------------------------------


def test_u16_c_uses_the_same_trading_day_and_flips_the_sign_for_short(config: Config) -> None:
    days = trading_days(date(2019, 4, 1), date(2019, 4, 5))
    wednesday = date(2019, 4, 3)
    published = {d: Decimal("30" if d == wednesday else "10") for d in days}
    public = {}
    for d in days:
        public[(d, "USDJPY", "LONG")] = (str(published[d]), False)
        public[(d, "USDJPY", "SHORT")] = (str(-published[d]), False)
    tfx = {(d, "USDJPY"): published[d] for d in days}
    result = measure(config=config, days=days, table=_table(public), rates={}, prices={}, tfx=tfx)
    seg = "2019-04-01〜2020-05-01"
    for side in ("LONG", "SHORT"):
        group = _group(result, "USDJPY", side, "C", seg)
        assert group.days == len(days)
        assert group.max_abs == "0.0000"
        assert group.sign_agreement == "1.0000"
    assert c_value("LONG", Decimal("2.5")) == Decimal("2.5")
    assert c_value("SHORT", Decimal("2.5")) == Decimal("-2.5")


def test_u11_c_is_not_converted_and_usd_quoted_pairs_are_marked(config: Config) -> None:
    day = date(2019, 4, 2)
    public = {
        (day, "EURUSD", "LONG"): ("0.4", False),
        (day, "EURUSD", "SHORT"): ("-0.4", False),
        (day, "USDJPY", "LONG"): ("10", False),
        (day, "USDJPY", "SHORT"): ("-10", False),
    }
    tfx = {(day, "EURUSD"): Decimal("0.5"), (day, "USDJPY"): Decimal("11")}
    result = measure(config=config, days=[day], table=_table(public), rates={}, prices={}, tfx=tfx)
    seg = "2019-04-01〜2020-05-01"
    eur = _group(result, "EURUSD", "LONG", "C", seg)
    assert (eur.days, eur.median, eur.usd_assumed) == (1, "0.1000", True)
    assert _group(result, "EURUSD", "LONG", "R", seg).usd_assumed is False
    assert _group(result, "USDJPY", "LONG", "C", seg).usd_assumed is False
    assert {g.symbol for g in result.groups if g.usd_assumed} == {"EURUSD", "GBPUSD", "AUDUSD"}
    payload = report_payload(
        measure_id="c" * 64,
        identity={"swap_table": {"id": "a" * 64}},
        measurement=result,
        config=config,
        bis_unit_checked=False,
    )
    page = report_html(payload, config)
    assert "米ドル建てとみなした" in page
    assert "ユーロ/米ドル・英ポンド/米ドル・豪ドル/米ドル" in page
    assert any("みなし" in note for note in payload["notes"])
    assert payload["usd_assumed_symbols"] == ["EURUSD", "GBPUSD", "AUDUSD"]


# --- U12: 統計 --------------------------------------------------------------------------------


def test_u12_statistics_match_the_hand_calculation(config: Config) -> None:
    days = trading_days(date(2019, 4, 1), date(2019, 4, 5))[:4]
    zero_day = date(2019, 4, 5)
    late = date(2020, 5, 4)
    public: dict[tuple[date, str, str], tuple[str, bool]] = {}
    tfx: dict[tuple[date, str], Decimal] = {}
    for offset, d in enumerate(days, start=1):
        # 2019-04-01〜2020-05-01 は仮定付きだが、0 でない値は除かない（仮置き 68）
        public[(d, "USDJPY", "LONG")] = ("10", True)
        public[(d, "USDJPY", "SHORT")] = ("-10", True)
        tfx[(d, "USDJPY")] = Decimal(10 + offset)
    public[(zero_day, "USDJPY", "LONG")] = ("0", True)
    public[(zero_day, "USDJPY", "SHORT")] = ("0", True)
    tfx[(zero_day, "USDJPY")] = Decimal("99")
    public[(late, "USDJPY", "LONG")] = ("10", False)
    public[(late, "USDJPY", "SHORT")] = ("-10", False)
    tfx[(late, "USDJPY")] = Decimal("-5")
    result = measure(
        config=config,
        days=[*days, zero_day, late],
        table=_table(public),
        rates={},
        prices={},
        tfx=tfx,
    )
    first = _group(result, "USDJPY", "LONG", "C", "2019-04-01〜2020-05-01")
    assert (first.days, first.zero_excluded, first.not_made) == (4, 1, 0)
    assert (first.median, first.p10, first.p90, first.max_abs, first.sign_agreement) == (
        "2.5000",
        "1.3000",
        "3.7000",
        "4.0000",
        "1.0000",
    )
    assert first.annualized_median_percent is None
    short = _group(result, "USDJPY", "SHORT", "C", "2019-04-01〜2020-05-01")
    assert (short.median, short.p10, short.p90) == ("-2.5000", "-3.7000", "-1.3000")
    second = _group(result, "USDJPY", "LONG", "C", "2020-05-02〜2023-12-31")
    assert (second.days, second.median, second.sign_agreement) == (1, "-15.0000", "0.0000")
    r_first = _group(result, "USDJPY", "LONG", "R", "2019-04-01〜2020-05-01")
    assert (r_first.days, r_first.zero_excluded, r_first.not_made) == (0, 1, 4)
    yearly = {(s, side, m, y): v for s, side, m, y, v in result.yearly}
    assert yearly[("USDJPY", "LONG", "C", 2019)] == "2.5000"
    assert yearly[("USDJPY", "LONG", "C", 2020)] == "-15.0000"


def test_u12_r_reports_the_annualized_difference(config: Config) -> None:
    day = date(2019, 4, 2)  # 火曜（日数 1）
    public = {(day, "USDJPY", "LONG"): ("5", False), (day, "USDJPY", "SHORT"): ("-5", False)}
    prices = {("USDJPY", day): Decimal("100")}
    result = measure(
        config=config, days=[day], table=_table(public), rates=_RATES, prices=prices, tfx={}
    )
    group = _group(result, "USDJPY", "LONG", "R", "2019-04-01〜2020-05-01")
    r = Decimal(1000000) * 2 / 100 / 365
    diff = r - 5
    assert group.median == diff.quantize(Decimal("0.0001")).to_eng_string()
    annual = diff * 365 / (Decimal(10000) * 100) * 100
    assert group.annualized_median_percent == format(annual.quantize(Decimal("0.0001")), "f")


def test_rate_series_uses_the_nearest_earlier_day() -> None:
    series = RateSeries((date(2019, 1, 1), date(2019, 3, 1)), (Decimal("1"), Decimal("2")))
    assert series.on(date(2018, 12, 31)) is None
    assert series.on(date(2019, 2, 28)) == Decimal("1")
    assert series.on(date(2019, 3, 1)) == Decimal("2")


# --- U13: 価格を読む前の守り ---------------------------------------------------------------------


def _record(access: AccessClass, end: str, period: str | None = None) -> PartitionRecord:
    return PartitionRecord(
        partition_id=PartitionId(
            series=minute_series(Symbol("USDJPY")),
            access_class=access,
            period_start=None if period is None else UtcTime.parse(period),
        ),
        interval=Interval(start=UtcTime.parse("2017-01-01T22:00:00Z"), end=UtcTime.parse(end)),
        bar_count=1,
        digest=ContentDigest(algorithm="sha256", hex="0" * 64),
    )


class _Store:
    def __init__(self, record: PartitionRecord) -> None:
        series = SimpleNamespace(series_id=record.partition_id.series)
        self.readable = SimpleNamespace(
            manifest=SimpleNamespace(series=[series], partitions=[record])
        )

    def open_readable(self, snapshot_id: str) -> Any:
        return self.readable

    def partition_file(self, snapshot_dir: str, partition_id: Any) -> Path:
        return Path("/nonexistent/bars.parquet")


@pytest.mark.parametrize(
    "record",
    [
        _record(AccessClass.HOLDOUT_SINCE_2024, "2024-02-01T00:00:00Z", "2024-01-01T00:00:00Z"),
        _record(AccessClass.RESEARCH_HISTORY, "2024-01-02T00:00:00Z"),
    ],
)
def test_u13_non_research_or_2024_partitions_are_refused_before_reading(
    record: PartitionRecord,
) -> None:
    calls: list[str] = []

    def read(path: Path, columns: Any) -> Any:
        calls.append(str(path))
        raise AssertionError("must not read")

    with pytest.raises(PriceRefused):
        read_minute_closes(_Store(record), "snap", "USDJPY", read)
    assert calls == []


def test_u13_a_research_partition_is_read_by_time_and_close_only() -> None:
    record = _record(AccessClass.RESEARCH_HISTORY, "2024-01-01T00:00:00Z")
    seen: list[tuple[str, ...]] = []

    def read(path: Path, columns: Any) -> Any:
        seen.append(tuple(columns))
        return {
            "bar_start": ["2019-04-01T20:59:00Z", "2019-04-01T20:58:00Z"],
            "bar_end": ["2019-04-01T21:00:00Z", "2019-04-01T20:59:00Z"],
            "close": ["1.5", "1.4"],
        }

    bars = read_minute_closes(_Store(record), "snap", "USDJPY", read)
    assert seen == [("bar_start", "bar_end", "close")]
    assert bars.closes == ("1.4", "1.5")


def test_pick_close_takes_the_last_bar_ending_by_the_day_end_inside_the_window() -> None:
    def t(text: str) -> UtcTime:
        return UtcTime.parse(f"2019-04-01T{text}:00Z")

    bars = MinuteCloses(
        starts=(t("20:58"), t("20:59"), t("21:00")),
        ends=(t("20:59"), t("21:00"), t("21:01")),
        closes=("1", "2", "3"),
    )
    window = timedelta(minutes=15)
    assert pick_close(bars, t("21:00"), window) == Decimal("2")
    assert pick_close(bars, t("21:20"), window) is None
    assert pick_close(bars, t("20:00"), window) is None


def test_snapshot_arguments_need_all_eight_pairs(config: Config) -> None:
    items = [f"{s}={'d' * 64}" for s in config.symbols]
    assert set(parse_snapshot_args(items, config.symbols)) == set(config.symbols)
    with pytest.raises(ValueError):
        parse_snapshot_args(items[:-1], config.symbols)
    with pytest.raises(ValueError):
        parse_snapshot_args([*items, items[0]], config.symbols)


def test_the_report_payload_is_plain_json(config: Config) -> None:
    result = measure(
        config=config,
        days=[],
        table=_table({(date(2019, 4, 2), "USDJPY", "LONG"): ("1", False)}),
        rates={},
        prices={},
        tfx={},
    )
    payload = report_payload(
        measure_id="c" * 64,
        identity={"swap_table": {"id": "a" * 64}},
        measurement=result,
        config=config,
        bis_unit_checked=True,
    )
    assert json.loads(json.dumps(payload)) == payload
