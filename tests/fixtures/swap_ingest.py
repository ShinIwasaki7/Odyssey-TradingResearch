"""スワップの取り込みのツールのテストの人工データ（D29 §3.8.7）。

値と日付はすべてテストのための人工のもので、実際のスワップの値と一致させない。
実物の CSV は使わない。CSV はテストの中で一時ディレクトリに作る。
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from odyssey_fx.app.config.calendars import load_calendar
from tools.ops.swap_ingest.checks import trading_dates
from tools.ops.swap_ingest.store import Layout

REPO_ROOT = Path(__file__).resolve().parents[2]
CALENDAR = "configs/calendars/fx_ny17_oanda_v1.yaml"
SYMBOLS = ("USDJPY", "USDCHF", "AUDJPY", "EURUSD", "EURJPY", "GBPJPY", "GBPUSD", "AUDUSD")
#: 人工の綴り（CSV の `Symbol` の書き方が `USD/JPY` の形だとした場合。仮置き 47【決定】）。
SPELLING = {f"{s[:3]}/{s[3:]}": s for s in SYMBOLS}
#: テストの時刻（固定）。
NOW = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)
#: 人工の目印の値（研究の期間の行・封印の部分の行）。どの出力にも現れてはならない。
RESEARCH_MARKER = "123.456789"
SEALED_MARKER = "987.654321"


@dataclass
class Workspace:
    """一時ディレクトリの中のリポジトリの形（規則・カレンダー・保存先）。"""

    root: Path
    layout: Layout
    rules: Path
    lines: list[str] = field(default_factory=list)

    def capture(self) -> Callable[[str], None]:
        return self.lines.append

    @property
    def stdout(self) -> str:
        return "\n".join(self.lines)


def _yaml_value(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, dict):
        return "{" + ", ".join(f'"{k}": {_yaml_value(v)}' for k, v in value.items()) + "}"
    return f'"{value}"'


def workspace(
    tmp_path: Path,
    *,
    symbol_map: dict[str, str] | None = None,
    limits: dict[str, str] | None = None,
    band: dict[str, str] | None = None,
    public_start: str = "2023-10-02",
    assumed_end: str = "2023-10-31",
) -> Workspace:
    """規則（人工の対応の表・上限・幅）とカレンダーの写しを置いた一時のリポジトリ。"""
    root = tmp_path / "repo"
    (root / "configs" / "calendars").mkdir(parents=True)
    shutil.copyfile(REPO_ROOT / CALENDAR, root / CALENDAR)
    rules = root / "configs" / "swap" / "rules.yaml"
    rules.parent.mkdir(parents=True)
    rules.write_text(
        "\n".join(
            [
                "schema_version: 1",
                "id: test_rules",
                "version: 1",
                f"symbols: [{', '.join(SYMBOLS)}]",
                f"symbol_map: {_yaml_value(symbol_map)}",
                f"check7_abs_limits: {_yaml_value(limits)}",
                f"check8_ratio_band: {_yaml_value(band)}",
                f'public_period_start: "{public_start}"',
                f'assumed_period_end: "{assumed_end}"',
                f"calendar: {CALENDAR}",
                "site_terms: {checked_on: '2026-11-30'}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return Workspace(root=root, layout=Layout(repo=root, data_root=root / "data"), rules=rules)


def complete(tmp_path: Path, **overrides: object) -> Workspace:
    """対応の表・上限・幅をすべて設定した規則の一時のリポジトリ。"""
    kwargs: dict[str, object] = {
        "symbol_map": dict(SPELLING),
        "limits": {s: "1000" for s in SYMBOLS},
        "band": {"low": "2.5", "high": "3.5"},
    }
    kwargs.update(overrides)
    return workspace(tmp_path, **kwargs)  # type: ignore[arg-type]


def research_days(first: date, last: date) -> tuple[date, ...]:
    """人工の CSV に行を置く日（取引日の終わり。基盤の数え方と同じ）。"""
    return trading_dates(load_calendar(REPO_ROOT / CALENDAR), first, last)


def base_value(symbol: str, side: str) -> str:
    """人工の 1 日分の値（通貨ペアと向きで変える。実際の値とは無関係）。"""
    index = SYMBOLS.index(symbol) + 1
    return f"{index}.25" if side == "LONG" else f"-{index}.5"


def wednesday_value(symbol: str, side: str) -> str:
    """水曜の人工の値（3 日分＝ 1 日分の 3 倍）。"""
    index = SYMBOLS.index(symbol) + 1
    return f"{index * 3}.75" if side == "LONG" else f"-{index * 3 + 1}.5"


def rows_for(
    days: Iterable[date], spellings: Iterable[str] | None = None
) -> dict[tuple[date, str], list[str]]:
    """（日付, 綴り）→ [日付, 綴り, 買い, 売り] の人工の行。"""
    rows: dict[tuple[date, str], list[str]] = {}
    for d in days:
        for spelling in spellings or SPELLING:
            symbol = SPELLING.get(spelling, "USDJPY")
            pick = wednesday_value if d.weekday() == 2 else base_value
            rows[(d, spelling)] = [
                d.isoformat(),
                spelling,
                pick(symbol, "LONG"),
                pick(symbol, "SHORT"),
            ]
    return rows


def csv_bytes(
    rows: Iterable[list[str]], *, header: str = "TradeDate,Symbol,SwapLong,SwapShort"
) -> bytes:
    """人工の CSV のバイト列（新しい日付が先。実物の並びは知らないので順に意味を持たせない）。"""
    body = sorted((",".join(r) for r in rows), reverse=True)
    return ("\n".join([header, *body]) + "\n").encode("utf-8")


def sealed_rows(first: date, last: date, value: str = SEALED_MARKER) -> list[list[str]]:
    """封印の部分（2024-01-01 以後）の人工の行。値の列には目印の値を置く。"""
    return [
        [d.isoformat(), spelling, value, value]
        for d in research_days(first, last)
        for spelling in SPELLING
    ]
