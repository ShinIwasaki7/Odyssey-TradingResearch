"""スワップのズレの測定のツールのテストの人工データ（D29 §6.3.7、仮置き 71）。

値・日付・商品名はすべてテストのための人工のもので、実際の金利・スワップ・価格と一致させない。実物の
ファイルは使わず、テストの中で一時ディレクトリに作る。HTTP は偽物の `transport` だけで、どこにも接続
しない。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import yaml

from odyssey_fx.app.config.calendars import load_calendar
from odyssey_fx.common.time import UtcTime
from odyssey_fx.marketdata.domain.swap_table import (
    EARLY_PERIOD_UNSELECTED,
    SEALED_NOT_INGESTED,
    SwapTableRef,
    TableRow,
    identity_material,
    period_table,
    table_csv_bytes,
    version_id,
)
from tools.ops.swap_discrepancy.config import Config, load_config
from tools.ops.swap_discrepancy.sources import HttpResult
from tools.ops.swap_discrepancy.stages import trading_day_end_times
from tools.ops.swap_discrepancy.store import Layout

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG = "configs/swap/discrepancy_v1.yaml"
CALENDAR = "configs/calendars/fx_ny17_oanda_v1.yaml"
SYMBOLS = ("USDJPY", "USDCHF", "AUDJPY", "EURUSD", "EURJPY", "GBPJPY", "GBPUSD", "AUDUSD")
AREAS = ("AU", "CH", "GB", "JP", "US", "XM")
#: 人工の商品名（実際の商品名の綴りは知らない。D29 仮置き 76）。
PRODUCTS = {f"テスト{s}": s for s in SYMBOLS}
NOW = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)
SAVED_AT = "2026-12-02T09:00:00+09:00"
TFX_URL = "https://example.invalid/historical"
#: 人工の目印（どの出力にも現れてはならない値）。
RATE_MARKER = "7.654321"
TFX_MARKER = "43.21987"
PRICE_MARKER = "123.456789"
SEALED_MARKER = "98.76543"
#: テストの測定の期間（短くする。区分の境目を中に置く）。
MEASURE = {"start": "2019-04-01", "assumed_period_end": "2019-04-05", "end": "2019-04-19"}


@dataclass
class Workspace:
    """一時ディレクトリの中のリポジトリの形（設定・カレンダー・保存先）と標準出力の記録。"""

    root: Path
    layout: Layout
    config_path: Path
    lines: list[str] = field(default_factory=list)

    @property
    def config(self) -> Config:
        return load_config(self.config_path)

    def capture(self) -> Callable[[str], None]:
        return self.lines.append

    @property
    def stdout(self) -> str:
        return "\n".join(self.lines)


def workspace(
    tmp_path: Path,
    *,
    product_map: Mapping[str, str] | None = PRODUCTS,
    measure: Mapping[str, str] = MEASURE,
    edit: Callable[[dict[str, object]], None] | None = None,
) -> Workspace:
    """設定（本物の設定の写しに、人工の商品名と短い測定の期間を入れたもの）とカレンダーを置く。"""
    root = tmp_path / "repo"
    (root / "configs" / "calendars").mkdir(parents=True)
    (root / "configs" / "swap").mkdir(parents=True)
    shutil.copyfile(REPO_ROOT / CALENDAR, root / CALENDAR)
    payload = yaml.safe_load((REPO_ROOT / CONFIG).read_text(encoding="utf-8"))
    payload["tfx"]["product_map"] = None if product_map is None else dict(product_map)
    payload["measure"].update(measure)
    if edit is not None:
        edit(payload)
    config_path = root / CONFIG
    config_path.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
    return Workspace(
        root=root, layout=Layout(repo=root, data_root=root / "data"), config_path=config_path
    )


def trading_days(first: date, last: date) -> list[date]:
    calendar = load_calendar(REPO_ROOT / CALENDAR)
    return list(trading_day_end_times(calendar, first, last))


def day_end_times(first: date, last: date) -> dict[date, UtcTime]:
    calendar = load_calendar(REPO_ROOT / CALENDAR)
    return trading_day_end_times(calendar, first, last)


# --- BIS ------------------------------------------------------------------------------------------

BIS_UNIT = "368"


def bis_csv(
    rates: Mapping[str, str] | None = None,
    *,
    first: date = date(2019, 3, 25),
    last: date = date(2019, 4, 19),
    extra_lines: Iterable[str] = (),
) -> bytes:
    """人工の BIS の CSV（日次・暦日ごと）。`rates` は経済ごとの一定の金利（年率 %）。"""
    rates = rates or {
        "AU": "1.5",
        "CH": "-0.75",
        "GB": "0.75",
        "JP": "-0.1",
        "US": "2.0",
        "XM": "0",
    }
    # 単位の列（UNIT_MEASURE）は設定の bis.unit_column / unit_expected（符号 368）に合わせる。
    # 4 欄で書かれた extra_lines には同じ単位を足す（欄の数が違う行はテストの意図どおりそのまま）。
    lines = ["FREQ,REF_AREA,TIME_PERIOD,OBS_VALUE,UNIT_MEASURE"]
    day = first
    while day <= last:
        for area in AREAS:
            lines.append(f"D,{area},{day.isoformat()},{rates[area]},{BIS_UNIT}")
        day = date.fromordinal(day.toordinal() + 1)
    lines.extend(f"{line},{BIS_UNIT}" if line.count(",") == 3 else line for line in extra_lines)
    return ("\n".join(lines) + "\n").encode("utf-8")


@dataclass
class FakeTransport:
    """偽物の HTTP（呼ばれた URL と見出しを記録する。どこにも接続しない）。"""

    result: HttpResult
    calls: list[tuple[str, dict[str, str], float]] = field(default_factory=list)

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> HttpResult:
        self.calls.append((url, dict(headers), timeout))
        return self.result


def ok(body: bytes) -> FakeTransport:
    return FakeTransport(HttpResult(status=200, body=body, error=None))


# --- くりっく 365 ---------------------------------------------------------------------------------


def tfx_year_csv(
    year: int,
    *,
    values: Mapping[tuple[date, str], str] | None = None,
    header: str = "商品名,商品タイプ,取引日,スワップポイント",
    products: Mapping[str, str] = PRODUCTS,
    extra_lines: Iterable[str] = (),
    encoding: str = "cp932",
    preamble: str | None = None,
) -> bytes:
    """人工のくりっく 365 の 1 年の CSV。`values` が無ければ、その年の 1 月 4
    日の行を通貨ペアごとに 1 つ。`preamble` は見出しの前に置く 1 行（実物の形は
    `period_line(year)`。記録の第66節）。"""
    lines = [header] if preamble is None else [preamble, header]
    if values is None:
        values = {(date(year, 1, 4), s): "1" for s in SYMBOLS}
    by_symbol = {v: k for k, v in products.items()}
    for (day, symbol), value in sorted(values.items()):
        if symbol in by_symbol:
            lines.append(f"{by_symbol[symbol]},通常,{day:%Y/%m/%d},{value}")
    lines.extend(extra_lines)
    return ("\r\n".join(lines) + "\r\n").encode(encoding)


def period_line(year: int, *, tilde: str = "～") -> str:
    """実物の CSV の 1 行目の前置きの形（「期間指定」と、その年の 1 月 1 日〜12 月 31 日）。"""
    return f"期間指定,{year}/01/01{tilde}{year}/12/31"


#: 実物の CSV の 2 行目の前置きの形（「通貨ペア」と、引用符で囲んだ 1 欄の並び。記録の第68節）。
PAIRS_LINE = '通貨ペア,"USD/JPY,EUR/JPY,GBP/JPY,AUD/JPY"'


def real_preamble(year: int, *, tilde: str = "～", pairs: str = PAIRS_LINE) -> str:
    """実物の CSV の前置きの 2 行（「期間指定」→「通貨ペア」。見出しは 3 行目）。"""
    return f"{period_line(year, tilde=tilde)}\r\n{pairs}"


def write_tfx_files(directory: Path, contents: Mapping[int, bytes] | None = None) -> list[Path]:
    """7 本（2017〜2023）を書き、パスの並びを返す。`contents` で年ごとの中身を差し替える。"""
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for year in range(2017, 2024):
        data = (contents or {}).get(year) or tfx_year_csv(year)
        path = directory / f"saved_{year}.csv"
        path.write_bytes(data)
        paths.append(path)
    return paths


# --- 承認済みの値の版 -------------------------------------------------------------------------


def write_swap_table(
    data_root: Path, rows: Iterable[TableRow], *, approved: bool = True
) -> SwapTableRef:
    """人工の値の版を `data/swap_tables/<識別子>/` に書く
    （取り込みのツールと同じ識別子の作り方）。"""
    materialized = list(rows)
    symbol_map = {s: s for s in SYMBOLS}
    identity = identity_material(
        materialized,
        source_sha256="0" * 64,
        rules_id="test_rules",
        rules_version=1,
        calendar_id="fx_ny17_oanda",
        calendar_version=1,
        symbol_map=symbol_map,
        periods=period_table(date(2019, 4, 1), date(2020, 5, 1)),
        early_period_method=EARLY_PERIOD_UNSELECTED,
        sealed_status=SEALED_NOT_INGESTED,
    )
    vid = version_id(identity)
    table = table_csv_bytes(materialized)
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
    }
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return SwapTableRef(version_id=vid, research_part_digest=identity["research_part_digest"])


def public_rows(days: Iterable[date], value: str = "10") -> list[TableRow]:
    """通貨ペア × 向きごとに一定の公開の値（売りは符号を逆）の行。"""
    rows = []
    for day in days:
        for symbol in SYMBOLS:
            rows.append(TableRow(day, symbol, "LONG", Decimal(value), False))
            rows.append(TableRow(day, symbol, "SHORT", -Decimal(value), False))
    return rows


def constant_prices(
    price: str = PRICE_MARKER,
) -> Callable[[Mapping[date, UtcTime]], Mapping[tuple[str, date], Decimal]]:
    """どの通貨ペア・日にも同じ人工の価格を返す価格の読み方（snapshot を読まない）。"""

    def read(day_ends: Mapping[date, UtcTime]) -> Mapping[tuple[str, date], Decimal]:
        return {(s, d): Decimal(price) for s in SYMBOLS for d in day_ends}

    return read
