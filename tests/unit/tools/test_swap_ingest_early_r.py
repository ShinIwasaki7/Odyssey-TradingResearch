"""R の値を足した値の版を作る段 `early-r` のテスト（D29 §6.4.9 の V1〜V12）。

値・日付・金利・価格はすべてテストのための人工のもので、実際の金利・スワップ・価格と一致させない。
BIS は偽物の `transport`、価格は偽物の読み方、既存の値の版は人工の承認済みの値の版。
どこにも接続しない。

人工の値の組み立て: 価格 `P` = 100、米ドルの金利 2.0%・円の金利 0%。公開の値は、買いが
10 × 日数、売りが −10 × 日数（水曜は日数 3）。公開の値を年率に直すと
10 × 365 ÷（10,000 × 100）× 100 = 0.365% なので、上乗せ（差の年率の中央値）は
買い = 金利差 − 0.365、売り = −金利差 + 0.365 になり、上乗せを引いた R は買い 10 × 日数・
売り −10 × 日数になる（D29 §6.4.4 の式）。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import socket
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from odyssey_fx.common.time import UtcTime
from odyssey_fx.marketdata.adapters.swap_table_store import load_swap_table
from odyssey_fx.marketdata.domain.swap_table import (
    EARLY_PERIOD_UNSELECTED,
    SEALED_NOT_INGESTED,
    SwapTable,
    SwapTableRef,
    SwapTableUnavailable,
    SwapValue,
    TableRow,
    identity_material,
    period_table,
    table_csv_bytes,
    version_id,
)
from tests.fixtures.swap_discrepancy import (
    NOW,
    PRICE_MARKER,
    RATE_MARKER,
    REPO_ROOT,
    SYMBOLS,
    Workspace,
    bis_csv,
    day_end_times,
    ok,
    trading_days,
    workspace,
)
from tools.ops.swap_discrepancy.prices import MinuteCloses, PriceRefused
from tools.ops.swap_discrepancy.stages import check, fetch_bis
from tools.ops.swap_ingest.cli import main
from tools.ops.swap_ingest.early_r import (
    EarlyRConfigError,
    early_r,
    load_early_r_config,
)
from tools.ops.swap_ingest.stages import approve
from tools.ops.swap_ingest.store import Layout

EARLY_CONFIG = "configs/swap/early_r_v1.yaml"
RULES = "configs/swap/oanda_tokyo_v1.yaml"
FETCH_DATE = "2026-12-02"
OVERLAP = (date(2019, 4, 1), date(2019, 4, 19))
RATES = {"AU": "1.5", "CH": "-0.75", "GB": "0.75", "JP": "0", "US": "2.0", "XM": "0"}
TOLERANCE = Decimal("1e-18")

BarsFor = Callable[[str], MinuteCloses]
#: 人工の 1 分足を置く取引日の終わり（R の期間の前の取引日から重なる期間の終わりまで）。
BAR_DAYS = day_end_times(date(2016, 12, 15), OVERLAP[1])


def _days(day: date) -> int:
    return 3 if day.weekday() == 2 else 1


def _public_rows(
    days: list[date], *, short_sign: int = -1, zero_symbol: str | None = None
) -> list[TableRow]:
    rows = []
    for day in days:
        for symbol in SYMBOLS:
            value = Decimal(10 * _days(day))
            if symbol == zero_symbol:
                rows.append(TableRow(day, symbol, "LONG", Decimal(0), True))
                rows.append(TableRow(day, symbol, "SHORT", Decimal(0), True))
                continue
            rows.append(TableRow(day, symbol, "LONG", value, False))
            short = value if (short_sign > 0 and symbol == "EURUSD") else -value
            rows.append(TableRow(day, symbol, "SHORT", short, False))
    return rows


def _write_base(
    data_root: Path,
    rows: list[TableRow],
    *,
    source: str = "0",
    method: str = EARLY_PERIOD_UNSELECTED,
    approved: bool = True,
) -> str:
    """人工の既存の値の版（取り込みのツールと同じ識別子の作り方）。"""
    identity = identity_material(
        rows,
        source_sha256=source * 64,
        rules_id="test_rules",
        rules_version=1,
        calendar_id="fx_ny17_oanda",
        calendar_version=1,
        symbol_map={s: s for s in SYMBOLS},
        periods=period_table(date(2019, 4, 1), date(2020, 5, 1)),
        early_period_method=method,
        sealed_status=SEALED_NOT_INGESTED,
    )
    vid = version_id(identity)
    table = table_csv_bytes(rows)
    directory = data_root / "swap_tables" / vid
    directory.mkdir(parents=True)
    (directory / "table.csv").write_bytes(table)
    manifest = {
        "id": vid,
        "identity": identity,
        "research_part_digest": identity["research_part_digest"],
        "approval": (
            {"by": "tester", "at_utc": "2026-12-02T00:00:00Z", "comment": None}
            if approved
            else None
        ),
        "table": {"file": "table.csv", "sha256": hashlib.sha256(table).hexdigest()},
        "source": {"fetch_date": "2026-12-01", "sha256": source * 64},
        "sealed_part": {"status": SEALED_NOT_INGESTED},
    }
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return vid


def _bars(
    price: str = "100",
    *,
    drop: frozenset[tuple[str, date]] = frozenset(),
    early: Mapping[tuple[str, date], str] | None = None,
) -> BarsFor:
    """人工の 1 分足: 取引日の終わりごとに、NY17 時に終わる足を 1 本（終値 `price`）。

    `drop` の（通貨ペア, 日）には足を置かない。`early` の（通貨ペア, 日）には、NY17 時の 60 分前に
    終わる足を 1 本だけ置く（15 分の窓の外。値はその終値）。
    """

    def read(symbol: str) -> MinuteCloses:
        starts: list[UtcTime] = []
        ends: list[UtcTime] = []
        closes: list[str] = []
        for day, end in BAR_DAYS.items():
            if (symbol, day) in drop:
                continue
            close = price
            bar_end = end.value
            if early is not None and (symbol, day) in early:
                close = early[(symbol, day)]
                bar_end = end.value - timedelta(minutes=60)
            starts.append(UtcTime(bar_end - timedelta(minutes=1)))
            ends.append(UtcTime(bar_end))
            closes.append(close)
        return MinuteCloses(starts=tuple(starts), ends=tuple(ends), closes=tuple(closes))

    return read


def _snapshot_args() -> list[str]:
    return [f"{s}={i:064x}" for i, s in enumerate(SYMBOLS, start=1)]


def _setup(
    tmp_path: Path,
    *,
    rates: Mapping[str, str] = RATES,
    rows: list[TableRow] | None = None,
    source: str = "0",
    method: str = EARLY_PERIOD_UNSELECTED,
    approved: bool = True,
    edit_rules: Callable[[dict[str, Any]], None] | None = None,
    bis_first: date = date(2017, 1, 1),
) -> tuple[Workspace, Layout, str, str]:
    """設定・カレンダー・BIS の整えた入力・既存の値の版を置く。"""
    ws = workspace(tmp_path)
    shutil.copyfile(REPO_ROOT / RULES, ws.root / RULES)
    if edit_rules is not None:
        payload = yaml.safe_load((ws.root / RULES).read_text(encoding="utf-8"))
        edit_rules(payload)
        (ws.root / RULES).write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
    early = yaml.safe_load((REPO_ROOT / EARLY_CONFIG).read_text(encoding="utf-8"))
    early["markup"]["overlap"] = {"start": OVERLAP[0].isoformat(), "end": OVERLAP[1].isoformat()}
    (ws.root / EARLY_CONFIG).write_text(yaml.safe_dump(early, allow_unicode=True), encoding="utf-8")
    out = ws.capture()
    transport = ok(bis_csv(dict(rates), first=bis_first, last=OVERLAP[1]))
    assert (
        fetch_bis(
            ws.layout, ws.config, go="試験", refetch=False, now=NOW, transport=transport, out=out
        )
        == 0
    )
    assert check(ws.layout, ws.config, source="bis", fetch_date=FETCH_DATE, out=out) == 0
    bis_input = next((ws.layout.discrepancy() / "inputs" / "bis").iterdir()).name
    layout = Layout(repo=ws.root, data_root=ws.root / "data")
    base_rows = rows if rows is not None else _public_rows(trading_days(*OVERLAP))
    base = _write_base(layout.data_root, base_rows, source=source, method=method, approved=approved)
    ws.lines.clear()
    return ws, layout, base, bis_input


def _run(
    ws: Workspace, layout: Layout, base: str, bis_input: str, bars: BarsFor | None = None
) -> int:
    return early_r(
        layout,
        config_path=ws.root / EARLY_CONFIG,
        base=base,
        bis_input=bis_input,
        snapshot_args=_snapshot_args(),
        out=ws.capture(),
        minute_bars=bars or _bars(),
    )


def _versions(layout: Layout, base: str) -> list[Path]:
    return [
        p for p in layout.tables().iterdir() if not p.name.startswith(("_", ".")) and p.name != base
    ]


def _manifest(directory: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    return loaded


def _r_entry(manifest: Mapping[str, Any]) -> dict[str, Any]:
    (entry,) = [p for p in manifest["period_table"] if p["from"] == "2017-01-01"]
    return dict(entry)


def _close(value: Decimal, expected: Decimal) -> bool:
    return abs(value - expected) < TOLERANCE


# --- 設定 ---------------------------------------------------------------------------------------


def test_the_repository_config_loads() -> None:
    config = load_early_r_config(REPO_ROOT / EARLY_CONFIG)
    assert (config.early_start, config.early_end) == (date(2017, 1, 1), date(2019, 3, 31))
    assert (config.overlap_start, config.overlap_end) == (date(2019, 4, 1), date(2023, 12, 31))
    assert config.measurement_config == "configs/swap/discrepancy_v1.yaml"


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("early_period", "end"), "2019-04-30"),
        (("markup", "overlap", "end"), "2024-01-01"),
        (("markup", "rule"), "zero"),
        (("method",), "C"),
    ],
)
def test_a_config_outside_the_decisions_is_refused(
    tmp_path: Path, path: tuple[str, ...], value: str
) -> None:
    payload = yaml.safe_load((REPO_ROOT / EARLY_CONFIG).read_text(encoding="utf-8"))
    target = payload
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    config = tmp_path / "early.yaml"
    config.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
    with pytest.raises(EarlyRConfigError):
        load_early_r_config(config)


# --- V1・V2・V6・V12: 式・上乗せ・読む口・承認 ---------------------------------------


def test_v1_v2_v6_v12_markups_and_r_values_match_the_hand_calculation(tmp_path: Path) -> None:
    ws, layout, base, bis_input = _setup(tmp_path)
    assert _run(ws, layout, base, bis_input) == 0
    (directory,) = _versions(layout, base)
    manifest = _manifest(directory)
    assert manifest["early_period_method"] == "R"
    assert manifest["approval"] is None
    assert manifest["base"]["id"] == base
    entry = _r_entry(manifest)
    assert entry["status"] == "ASSUMED" and entry["method"] == "R"
    markup = entry["markup_annual_percent"]
    # V2: 上乗せ = 金利差 − 0.365（買い）、−金利差 + 0.365（売り）。
    assert _close(Decimal(markup["USDJPY"]["LONG"]), Decimal("1.635"))
    assert _close(Decimal(markup["USDJPY"]["SHORT"]), Decimal("-1.635"))
    assert _close(Decimal(markup["AUDJPY"]["LONG"]), Decimal("1.135"))
    assert _close(Decimal(markup["EURUSD"]["SHORT"]), Decimal("2.365"))

    # V6: 承認の前は読めない。V12: 承認は 1 回だけで、識別子は変わない。
    ref = SwapTableRef(
        version_id=directory.name, research_part_digest=manifest["research_part_digest"]
    )
    assert isinstance(load_swap_table(layout.tables(), ref), SwapTableUnavailable)
    out = ws.capture()
    assert approve(layout, version=directory.name, by="tester", comment=None, now=NOW, out=out) == 0
    assert approve(layout, version=directory.name, by="tester", comment=None, now=NOW, out=out) == 1
    table = load_swap_table(layout.tables(), ref)
    assert isinstance(table, SwapTable)
    assert table.early_period_method == "R"

    # V1: 上乗せを引いた R は買い 10 × 日数・売り −10 × 日数。すべて仮定付き。
    for day in (date(2017, 1, 3), date(2018, 3, 13), date(2018, 3, 14), date(2019, 3, 29)):
        for symbol in SYMBOLS:
            long_value = table.lookup(day, symbol, "LONG")
            short_value = table.lookup(day, symbol, "SHORT")
            assert isinstance(long_value, SwapValue) and isinstance(short_value, SwapValue)
            assert long_value.assumed and short_value.assumed
            assert _close(long_value.value, Decimal(10 * _days(day)))
            assert _close(short_value.value, Decimal(-10 * _days(day)))
    # 境目の後は公開の値のまま（確認済みの印も変わらない）。
    after = table.lookup(date(2019, 4, 3), "USDJPY", "LONG")
    assert isinstance(after, SwapValue) and after.value == Decimal(30) and not after.assumed
    early_days = trading_days(date(2017, 1, 1), date(2019, 3, 31))
    assert manifest["early_period"]["rows"] == len(early_days) * len(SYMBOLS) * 2
    assert manifest["early_period"]["first_date"] == early_days[0].isoformat()
    assert manifest["early_period"]["last_date"] == "2019-03-29"

    report = json.loads((directory / "check_report.json").read_text(encoding="utf-8"))
    assert report["verdict"] == "PASSED"
    assert report["checks"]["check8"] == "NOT_APPLIED"
    fit = {(f["symbol"], f["side"]): f for f in report["fit_after_markup"]}
    assert fit[("USDJPY", "LONG")]["median_difference"] == "0.0000"
    assert fit[("USDJPY", "LONG")]["sign_agreement"] == "1.0000"
    assert len(report["markup_annual_percent"]) == len(SYMBOLS) * 2


def test_the_hand_example_of_the_design() -> None:
    """D29 §6.4.4 の手計算の例（P = 100、米ドル 2.00%、円 0.00%、水曜、上乗せ 0.50）。"""
    from tools.ops.swap_discrepancy.compute import RateSeries
    from tools.ops.swap_discrepancy.config import load_config
    from tools.ops.swap_ingest.early_r import _Inputs, _r

    wednesday = date(2018, 3, 14)
    inputs = _Inputs(
        measurement=load_config(REPO_ROOT / "configs/swap/discrepancy_v1.yaml"),
        rates={
            "US": RateSeries((wednesday,), (Decimal("2.00"),)),
            "JP": RateSeries((wednesday,), (Decimal("0.00"),)),
        },
        prices={("USDJPY", wednesday): Decimal("100.00")},
    )
    long_value = _r(inputs, "USDJPY", "LONG", wednesday, Decimal("0.50"))
    short_value = _r(inputs, "USDJPY", "SHORT", wednesday, Decimal("0.50"))
    assert long_value is not None and short_value is not None
    assert str(long_value).startswith("123.2876")
    assert str(short_value).startswith("-205.4794")


# --- V3・V4・V9: 止まる場合 -----------------------------------------------------------------------


def test_v3_a_price_that_cannot_be_filled_stops_without_a_version(tmp_path: Path) -> None:
    """その日にも前の取引日にも足が無ければ、埋めずに止める（記録の第81節。仮置き 144）。"""
    ws, layout, base, bis_input = _setup(tmp_path)
    missing_day = date(2018, 1, 10)
    drop = frozenset({("USDJPY", missing_day), ("USDJPY", date(2018, 1, 9))})
    code = _run(ws, layout, base, bis_input, _bars(drop=drop))
    assert code == 1
    assert _versions(layout, base) == []
    (failed,) = (layout.tables() / "_failed" / base).iterdir()
    report = json.loads((failed / "check_report.json").read_text(encoding="utf-8"))
    assert report["verdict"] == "FAILED"
    assert {"date": missing_day.isoformat(), "symbol": "USDJPY", "cause": "price"} in report[
        "not_made"
    ]
    assert "2018-01-10 USDJPY" in ws.stdout


@pytest.mark.parametrize(
    "variant",
    ["early_row", "method_selected", "unapproved"],
)
def test_v4_the_base_must_be_approved_unselected_and_without_early_rows(
    tmp_path: Path, variant: str
) -> None:
    rows = _public_rows(trading_days(*OVERLAP))
    if variant == "early_row":
        rows.append(TableRow(date(2019, 3, 29), "USDJPY", "LONG", Decimal(10), False))
        rows.append(TableRow(date(2019, 3, 29), "USDJPY", "SHORT", Decimal(-10), False))
    ws, layout, base, bis_input = _setup(
        tmp_path,
        rows=rows,
        method="R" if variant == "method_selected" else EARLY_PERIOD_UNSELECTED,
        approved=variant != "unapproved",
    )
    assert _run(ws, layout, base, bis_input) == 2
    assert _versions(layout, base) == []
    assert not (layout.tables() / "_failed").exists()


def test_v9_refused_prices_stop_before_writing(tmp_path: Path) -> None:
    ws, layout, base, bis_input = _setup(tmp_path)

    def refuse(_symbol: str) -> MinuteCloses:
        raise PriceRefused("2024 年以降の partition")

    assert _run(ws, layout, base, bis_input, refuse) == 2
    assert _versions(layout, base) == []
    assert "E3" in ws.stdout


def test_a_pair_without_overlap_values_cannot_get_a_markup(tmp_path: Path) -> None:
    rows = _public_rows(trading_days(*OVERLAP), zero_symbol="GBPUSD")
    ws, layout, base, bis_input = _setup(tmp_path, rows=rows)
    assert _run(ws, layout, base, bis_input) == 1
    assert _versions(layout, base) == []
    (failed,) = (layout.tables() / "_failed" / base).iterdir()
    report = json.loads((failed / "check_report.json").read_text(encoding="utf-8"))
    assert {(m["symbol"], m["side"]) for m in report["markup_unavailable"]} == {
        ("GBPUSD", "LONG"),
        ("GBPUSD", "SHORT"),
    }


# --- V5: 識別子 ---------------------------------------------------------------------------------


def _made(tmp_path: Path, **kwargs: Any) -> dict[str, Any]:
    ws, layout, base, bis_input = _setup(tmp_path, **kwargs)
    assert _run(ws, layout, base, bis_input) == 0
    (directory,) = _versions(layout, base)
    return _manifest(directory)


def test_v5_the_identifier_follows_the_inputs_and_not_the_base_source(tmp_path: Path) -> None:
    first = _made(tmp_path / "a")
    same = _made(tmp_path / "b")
    assert (same["id"], same["research_part_digest"]) == (
        first["id"],
        first["research_part_digest"],
    )
    # 原ファイルだけが違う既存の値の版（取り直した後継）: 研究の期間の部分のダイジェストは同じ。
    refetched = _made(tmp_path / "c", source="1")
    assert refetched["id"] != first["id"]
    assert refetched["research_part_digest"] == first["research_part_digest"]
    # 金利が違えば両方が変わる。
    other = _made(tmp_path / "d", rates={**RATES, "AU": "1.25"})
    assert other["id"] != first["id"]
    assert other["research_part_digest"] != first["research_part_digest"]


def test_v5_the_same_run_twice_does_not_overwrite(tmp_path: Path) -> None:
    ws, layout, base, bis_input = _setup(tmp_path)
    assert _run(ws, layout, base, bis_input) == 0
    (directory,) = _versions(layout, base)
    before = (directory / "manifest.json").read_bytes()
    assert _run(ws, layout, base, bis_input) == 2
    assert (directory / "manifest.json").read_bytes() == before


def test_the_outputs_do_not_depend_on_the_callers_decimal_context(tmp_path: Path) -> None:
    """呼び出し側が Decimal の精度を変えても、値の版と検査の報告は同じ（固定の文脈で計算する）。"""
    import decimal

    def made(root: Path, precision: int | None) -> tuple[bytes, bytes]:
        ws, layout, base, bis_input = _setup(root)
        if precision is None:
            assert _run(ws, layout, base, bis_input) == 0
        else:
            with decimal.localcontext() as context:
                context.prec = precision
                assert _run(ws, layout, base, bis_input) == 0
        (directory,) = _versions(layout, base)
        return (directory / "manifest.json").read_bytes(), (
            directory / "check_report.json"
        ).read_bytes()

    assert made(tmp_path / "low", 2) == made(tmp_path / "default", None)


# --- V8: 値を出さない ---------------------------------------------------------------------------


def test_v8_values_prices_and_rates_appear_only_in_the_table(tmp_path: Path) -> None:
    ws, layout, base, bis_input = _setup(tmp_path, rates={**RATES, "JP": RATE_MARKER})
    assert _run(ws, layout, base, bis_input, _bars(PRICE_MARKER)) == 0
    (directory,) = _versions(layout, base)
    table = (directory / "table.csv").read_text(encoding="utf-8").splitlines()[1:]
    values = [line.split(",")[3] for line in table if line < "2019-04-01"]
    outputs = "\n".join(
        [
            ws.stdout,
            (directory / "check_report.json").read_text(encoding="utf-8"),
            (directory / "check_report.html").read_text(encoding="utf-8"),
            (directory / "manifest.json").read_text(encoding="utf-8"),
        ]
    )
    assert PRICE_MARKER not in outputs
    assert RATE_MARKER not in outputs
    for value in values[:200]:
        assert value[:10] not in outputs


# --- V10: 警告 ----------------------------------------------------------------------------------


def test_v10_check7_and_both_positive_are_warnings_only(tmp_path: Path) -> None:
    def low_limit(payload: dict[str, Any]) -> None:
        # 人工の値（10・30）に合わせた上限。USDJPY だけを超えさせる。
        payload["check7_abs_limits"] = {s: "1000" for s in SYMBOLS} | {"USDJPY": "5"}

    rows = _public_rows(trading_days(*OVERLAP), short_sign=1)
    ws, layout, base, bis_input = _setup(tmp_path, rows=rows, edit_rules=low_limit)
    assert _run(ws, layout, base, bis_input) == 0
    (directory,) = _versions(layout, base)
    report = json.loads((directory / "check_report.json").read_text(encoding="utf-8"))
    assert report["checks"]["E6"] == "WARNING"
    assert {w["symbol"] for w in report["check7_warnings"]} == {"USDJPY"}
    assert report["checks"]["E7"] == "WARNING"
    assert {w["symbol"] for w in report["check9_warnings"]} == {"EURUSD"}


# --- V11: 通信しない・コマンドの入口 ------------------------------------------------


def test_v11_the_stage_runs_with_sockets_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, layout, base, bis_input = _setup(tmp_path)

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the early-r stage must not open a network connection")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    assert _run(ws, layout, base, bis_input) == 0


def test_the_command_refuses_incomplete_snapshots_and_writes_nothing(tmp_path: Path) -> None:
    ws, layout, base, bis_input = _setup(tmp_path)
    code = main(
        [
            "--repo",
            str(ws.root),
            "early-r",
            "--base",
            base,
            "--bis",
            bis_input,
            "--snapshot",
            f"USDJPY={'1' * 64}",
        ]
    )
    assert code == 2
    assert _versions(layout, base) == []


# --- 近い値で埋める（記録の第81節。D29 仮置き 143〜146） -------------------------------------


def _filled_version(
    tmp_path: Path, bars: BarsFor, **kwargs: Any
) -> tuple[Workspace, Layout, Path, dict[str, Any]]:
    ws, layout, base, bis_input = _setup(tmp_path, **kwargs)
    assert _run(ws, layout, base, bis_input, bars) == 0
    (directory,) = _versions(layout, base)
    report = json.loads((directory / "check_report.json").read_text(encoding="utf-8"))
    return ws, layout, directory, report


def _approved_table(layout: Layout, directory: Path) -> SwapTable:
    manifest = _manifest(directory)
    out: list[str] = []
    assert (
        approve(layout, version=directory.name, by="tester", comment=None, now=NOW, out=out.append)
        == 0
    )
    ref = SwapTableRef(
        version_id=directory.name, research_part_digest=manifest["research_part_digest"]
    )
    table = load_swap_table(layout.tables(), ref)
    assert isinstance(table, SwapTable)
    return table


def test_a_price_outside_the_window_is_filled_with_the_same_trading_day_bar(
    tmp_path: Path,
) -> None:
    """15 分の窓の外でも、同じ取引日の NY17 時までの最後の足の終値で埋める（値は 2 倍の価格）。"""
    day = date(2018, 3, 14)  # 水曜（日数 3）
    ws, layout, directory, report = _filled_version(tmp_path, _bars(early={("USDJPY", day): "200"}))
    assert report["checks"]["gap_fill"] == "FILLED"
    assert report["gap_fill"]["items"] == [
        {"date": day.isoformat(), "symbol": "USDJPY", "reasons": ["price_same_trading_day_bar"]}
    ]
    assert report["gap_fill"]["by_reason"] == {"price_same_trading_day_bar": 1}
    assert _manifest(directory)["early_period"]["gap_filled"] == 1
    assert "近い値で埋めた（通貨ペア, 日）1 件" in ws.stdout
    table = _approved_table(layout, directory)
    value = table.lookup(day, "USDJPY", "LONG")
    assert isinstance(value, SwapValue) and value.assumed
    # R は価格に比例する: 価格 200 なら 10 × 3 × 2 = 60。
    assert _close(value.value, Decimal(60))


def test_a_day_without_any_bar_is_filled_with_the_previous_trading_day(tmp_path: Path) -> None:
    day = date(2018, 3, 14)
    _ws, layout, directory, report = _filled_version(
        tmp_path, _bars(drop=frozenset({("EURUSD", day)}))
    )
    assert report["gap_fill"]["items"] == [
        {"date": day.isoformat(), "symbol": "EURUSD", "reasons": ["price_previous_trading_day"]}
    ]
    table = _approved_table(layout, directory)
    value = table.lookup(day, "EURUSD", "SHORT")
    assert isinstance(value, SwapValue) and _close(value.value, Decimal(-30))


def test_a_rate_before_the_first_publication_uses_the_first_published_value(
    tmp_path: Path,
) -> None:
    """BIS の入力が 2017-01-03 からなら、2017-01-02 は入力の中の最初の公表値で埋める。"""
    _ws, layout, directory, report = _filled_version(tmp_path, _bars(), bis_first=date(2017, 1, 3))
    items = [i for i in report["gap_fill"]["items"] if i["date"] == "2017-01-02"]
    assert len(items) == len(SYMBOLS)
    usdjpy = next(i for i in items if i["symbol"] == "USDJPY")
    assert usdjpy["reasons"] == ["rate_first_published:US", "rate_first_published:JP"]
    table = _approved_table(layout, directory)
    value = table.lookup(date(2017, 1, 2), "USDJPY", "LONG")
    assert isinstance(value, SwapValue) and _close(value.value, Decimal(10))


def test_the_markup_does_not_use_filled_prices(tmp_path: Path) -> None:
    """重なる期間の窓の外の足は、上乗せの計算に使わない（測定と同じ入力）。"""
    day = date(2019, 4, 3)
    _ws, _layout, _directory, report = _filled_version(
        tmp_path, _bars(early={("USDJPY", day): "200"})
    )
    days = {(m["symbol"], m["side"]): m["overlap_days"] for m in report["markup_annual_percent"]}
    full = len(trading_days(*OVERLAP))
    assert days[("USDJPY", "LONG")] == full - 1
    assert days[("EURUSD", "LONG")] == full
    assert report["gap_fill"]["filled"] == 0
