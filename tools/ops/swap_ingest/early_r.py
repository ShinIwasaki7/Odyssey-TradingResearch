"""2017-01〜2019-03 の R の値を足した値の版を作る段（`early-r`。D29 §6.4。実装 PR 5b）。

人間は答えの記録の第77節で、2017-01〜2019-03 の値の作り方に R（政策金利の差から計算）を選び、
答えの記録の第78節で D29-22 (a)（通貨ペア × 売買ごとに測った上乗せを引く）・D29-23 (a)（新しい
値の版を 1 つ作る）と仮置き 118〜133 を決めた。

段の流れ（D29 §6.4.3）:

1. 承認済みの既存の値の版（作り方「未選択」）を読む口で読む（E1・E2）。
2. BIS の整えた入力と、8 通貨の承認済みの価格の版（研究の区分・2024-01-01 より前の
   partition だけ）を
   読む（E3）。
3. 重なる期間（既定 2019-04-01〜2023-12-31）で、上乗せ 0 の R と公開の値の差を年率（%）に直し、
   通貨ペア × 売買ごとの中央値を上乗せとする（D29-22 (a)・仮置き 133）。
4. 2017-01-01〜2019-03-31 の取引日の終わり × 通貨ペア × 売買ごとに、上乗せを引いた R の値を作る
   （仮置き 120・123〜125）。作れない日が 1 つでもあれば値の版を作らない（E4）。
5. 既存の値の版の行をそのまま引き継ぎ（E5）、R の行を足した新しい値の版（確定・未承認）を書く。
   検査 7 の上限（E6）と、買い・売りがどちらも正の行（E7）は警告だけ。検査 8 は R の部分に当てない。

R の式・日数・金利の読み方・価格の読み方は、ズレの測定のツールの関数をそのまま使う（仮置き 118。
式を 2 か所に書かない）。値はどの出力（標準出力・検査の報告・manifest）にも出さない。値は
`table.csv`（版管理の外）だけに書く。検査の報告に出すのは件数・日付・通貨ペア・売買と、統計（上乗せ
の年率・上乗せを引いた後の差の中央値と符号の一致率。仮置き 127）だけ。

終了コード: 0 = 値の版を作った、1 = 検査で止まった（報告を `_failed/` に書いた）、2 = 入力・設定・
ツールの誤り（何も書かない）。
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any, Final

from odyssey_fx.app.config.calendars import load_calendar
from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import kernel_context
from odyssey_fx.common.time import UtcTime
from odyssey_fx.marketdata.adapters.swap_table_store import load_swap_table
from odyssey_fx.marketdata.domain.swap_table import (
    EARLY_PERIOD_FIRST,
    EARLY_PERIOD_LAST,
    EARLY_PERIOD_UNSELECTED,
    RESEARCH_PART_END,
    SIDES,
    SwapTable,
    SwapTableRef,
    SwapValue,
    TableRow,
    identity_material,
    table_csv_bytes,
    version_id,
)
from tools.ops.swap_discrepancy.compute import RateSeries, annualized_percent, day_count, r_value
from tools.ops.swap_discrepancy.config import Config, DiscrepancyConfigError, load_config

# ハッシュの補助は `tools/ops/swap_discrepancy/helpers.py` に寄せた（D35 の PR 3-4）。
# 元の名前を別名で残す。
from tools.ops.swap_discrepancy.helpers import sha256_hex as _sha256
from tools.ops.swap_discrepancy.prices import (
    MinuteCloses,
    parse_snapshot_args,
    pick_close,
    read_minute_closes,
)
from tools.ops.swap_discrepancy.stages import (
    load_input,
    trading_day_end_times,
)
from tools.ops.swap_discrepancy.store import Layout as DiscrepancyLayout
from tools.ops.swap_ingest.measure import quantile
from tools.ops.swap_ingest.rules import RulesError, load_rules
from tools.ops.swap_ingest.store import Layout, json_bytes, publish_dir, write_atomic, write_once

__all__ = [
    "CHECK_SCHEMA",
    "DEFAULT_CONFIG",
    "METHOD_R",
    "EarlyRConfig",
    "EarlyRConfigError",
    "GAP_FILL_RULE",
    "MinuteBarsFor",
    "early_r",
    "load_early_r_config",
]

Out = Callable[[str], None]

DEFAULT_CONFIG: Final = "configs/swap/early_r_v1.yaml"
#: 値の版の作り方の文字列（D29 仮置き 121【決定】。`src/` に定数を足さない）。
METHOD_R: Final = "R"
CHECK_SCHEMA: Final = "odyssey.swap_table.early_r_check.v1"
VERSION_MANIFEST_SCHEMA: Final = "odyssey.swap_table.manifest.v1"
_CONFIG_SCHEMA_VERSION: Final = 1
_MARKUP_RULE: Final = "measured_median_by_symbol_side"
_TOP_KEYS: Final = frozenset(
    {
        "schema_version",
        "id",
        "version",
        "method",
        "measurement_config",
        "ingest_rules",
        "early_period",
        "markup",
    }
)
_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_DISPLAY: Final = Decimal("0.0001")
_HALF: Final = Decimal("0.5")
#: R の行の穴を近い値で埋める規則（人間の答えの記録の第81節「近い値で埋める (Recommended)」。
#: D29 仮置き 143〜145）。
GAP_FILL_RULE: Final = "nearest_value_v1"
#: 価格を前の取引日の値で埋めるとき、遡る取引日の数の上限（D29 仮置き 144）。
PRICE_LOOKBACK_TRADING_DAYS: Final = 1
#: 埋めた理由（検査の報告と注記に出す）。
FILL_RATE_FIRST: Final = "rate_first_published"
FILL_PRICE_SAME_DAY: Final = "price_same_trading_day_bar"
FILL_PRICE_PREVIOUS_DAY: Final = "price_previous_trading_day"

#: 通貨ペアの 1 分足（bid）の時刻と終値を返す関数（テストの差し替え口。
#: 既定は承認済みの価格の版を読む）。
MinuteBarsFor = Callable[[str], MinuteCloses]
#: 期間ごとの表で、作り方を選ぶまで値の無い行の状態（`period_table()` の最初の行）。
_UNSELECTED_STATUS: Final = "NO_VALUES_UNTIL_METHOD_SELECTED"


class EarlyRConfigError(Exception):
    """設定のファイルの誤り（終了コード 2）。"""


@dataclass(frozen=True, slots=True)
class EarlyRConfig:
    """R の値を作る段の設定。`sha256` はファイルのバイト列の SHA-256（識別の材料に入る）。"""

    path: Path
    sha256: str
    config_id: str
    version: int
    measurement_config: str
    ingest_rules: str
    early_start: date
    early_end: date
    overlap_start: date
    overlap_end: date


def _fail(path: Path, message: str) -> EarlyRConfigError:
    return EarlyRConfigError(f"{path}: {message}")


def _mapping(value: object, keys: frozenset[str], path: Path, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _fail(path, f"{where} は mapping であること")
    unknown = sorted(set(value) - keys)
    missing = sorted(keys - set(value))
    if unknown or missing:
        raise _fail(path, f"{where} の未知のキー {unknown}・無いキー {missing}")
    return value


def _text(value: object, path: Path, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _fail(path, f"{where} は空でない文字列であること")
    return value


def _date(value: object, path: Path, where: str) -> date:
    if not isinstance(value, str):
        raise _fail(path, f"{where} は 'YYYY-MM-DD' の文字列で書くこと")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise _fail(path, f"{where} は 'YYYY-MM-DD' の文字列で書くこと") from None


def _period(value: object, path: Path, where: str) -> tuple[date, date]:
    period = _mapping(value, frozenset({"start", "end"}), path, where)
    return _date(period["start"], path, f"{where}.start"), _date(
        period["end"], path, f"{where}.end"
    )


def load_early_r_config(path: Path) -> EarlyRConfig:
    """設定のファイルを読む。形の誤りは `EarlyRConfigError`。"""
    try:
        data = path.read_bytes()
        payload = load_yaml_mapping(path)
    except OSError as exc:
        raise _fail(path, f"読めない（{exc.strerror}）") from None
    except ConfigError as exc:
        raise EarlyRConfigError(str(exc)) from None
    _mapping(payload, _TOP_KEYS, path, "最上位")
    if payload["schema_version"] != _CONFIG_SCHEMA_VERSION:
        raise _fail(path, f"schema_version は {_CONFIG_SCHEMA_VERSION} であること")
    version = payload["version"]
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise _fail(path, "version は 1 以上の整数であること")
    if payload["method"] != METHOD_R:
        raise _fail(path, f"method は {METHOD_R!r} であること（人間の答えの記録の第77節）")
    early_start, early_end = _period(payload["early_period"], path, "early_period")
    if (early_start, early_end) != (EARLY_PERIOD_FIRST, EARLY_PERIOD_LAST):
        raise _fail(
            path,
            f"early_period は {EARLY_PERIOD_FIRST}〜{EARLY_PERIOD_LAST} であること"
            "（作り方を選ぶ期間。D29-3）",
        )
    markup = _mapping(payload["markup"], frozenset({"rule", "overlap"}), path, "markup")
    if markup["rule"] != _MARKUP_RULE:
        raise _fail(path, f"markup.rule は {_MARKUP_RULE!r} であること（D29-22 (a)【決定】）")
    overlap_start, overlap_end = _period(markup["overlap"], path, "markup.overlap")
    if not (early_end < overlap_start <= overlap_end <= RESEARCH_PART_END):
        raise _fail(
            path,
            f"markup.overlap は {early_end} より後で、終わりが {RESEARCH_PART_END} 以前であること"
            "（2024-01-01 以後の値は使わない）",
        )
    return EarlyRConfig(
        path=path,
        sha256=hashlib.sha256(data).hexdigest(),
        config_id=_text(payload["id"], path, "id"),
        version=version,
        measurement_config=_text(payload["measurement_config"], path, "measurement_config"),
        ingest_rules=_text(payload["ingest_rules"], path, "ingest_rules"),
        early_start=early_start,
        early_end=early_end,
        overlap_start=overlap_start,
        overlap_end=overlap_end,
    )


# --- 計算 ---------------------------------------------------------------------------------------


PairSide = tuple[str, str]


@dataclass(frozen=True, slots=True)
class _Inputs:
    measurement: Config
    rates: Mapping[str, RateSeries]
    prices: Mapping[tuple[str, date], Decimal]


def _rates_on(inputs: _Inputs, symbol: str, day: date) -> tuple[Decimal | None, Decimal | None]:
    base_area, quote_area = inputs.measurement.areas_of(symbol)
    base_series, quote_series = inputs.rates.get(base_area), inputs.rates.get(quote_area)
    return (
        None if base_series is None else base_series.on(day),
        None if quote_series is None else quote_series.on(day),
    )


def _r(inputs: _Inputs, symbol: str, side: str, day: date, markup: Decimal) -> Decimal | None:
    """上乗せ `markup`（年率 %）を引いた R の値（作れなければ `None`）。式は測定のツールのもの。"""
    price = inputs.prices.get((symbol, day))
    base_rate, quote_rate = _rates_on(inputs, symbol, day)
    if price is None or base_rate is None or quote_rate is None:
        return None
    return r_value(
        side=side,
        price=price,
        base_rate=base_rate,
        quote_rate=quote_rate,
        days=day_count(day, inputs.measurement),
        config=replace(inputs.measurement, markup_percent=markup),
    )


def _r_from(
    inputs: _Inputs,
    side: str,
    day: date,
    markup: Decimal,
    price: Decimal,
    base_rate: Decimal,
    quote_rate: Decimal,
) -> Decimal:
    """与えた価格と金利での R の値（式は測定のツールのもの。埋めた値を使う R の行のため）。"""
    return r_value(
        side=side,
        price=price,
        base_rate=base_rate,
        quote_rate=quote_rate,
        days=day_count(day, inputs.measurement),
        config=replace(inputs.measurement, markup_percent=markup),
    )


# --- R の行の穴を近い値で埋める（人間の答えの記録の第81節） ---------------------------------------
# R の期間の行だけに使う。上乗せと当てはまりの計算には使わない。


@dataclass(frozen=True, slots=True)
class _Filled:
    """R の期間の（通貨ペア, 日）の価格・金利と、埋めた理由（埋めなければ空）。"""

    price: Decimal | None
    base_rate: Decimal | None
    quote_rate: Decimal | None
    reasons: tuple[str, ...]


def _rate_filled(series: RateSeries | None, day: date) -> tuple[Decimal | None, bool]:
    """その日以前の最後の公表値。無ければ入力の中の最初の公表値（埋めた印つき）。"""
    if series is None:
        return None, False
    value = series.on(day)
    if value is not None:
        return value, False
    if series.rates:
        return series.rates[0], True
    return None, False


def _early_prices(
    bars: MinuteCloses,
    symbol: str,
    ends: Sequence[tuple[date, UtcTime]],
    early_start: date,
    window: timedelta,
) -> tuple[dict[date, Decimal], dict[date, tuple[Decimal, str]]]:
    """R の期間の価格（窓の中の値）と、窓の中に足の無い日の埋めた価格と理由。

    `ends` は R の期間とその前の取引日の終わり（昇順）。埋め方（D29 仮置き 143・144）:
    1. その取引日の中（前の取引日の終わりより後に始まる足）で、NY17 時までに終わった最後の足の終値。
    2. それも無ければ、前の取引日（`PRICE_LOOKBACK_TRADING_DAYS` 日まで）の価格（窓の中の値か 1）。
    """
    standard: dict[date, Decimal] = {}
    same_day: dict[date, Decimal] = {}
    for index, (day, end) in enumerate(ends):
        price = pick_close(bars, end, window)
        if price is not None:
            standard[day] = price
        if index > 0:
            span = end.value - ends[index - 1][1].value
            later = pick_close(bars, end, span)
            if later is not None:
                same_day[day] = later
    filled: dict[date, tuple[Decimal, str]] = {}
    for index, (day, _end) in enumerate(ends):
        if day < early_start or day in standard:
            continue
        if day in same_day:
            filled[day] = (same_day[day], FILL_PRICE_SAME_DAY)
            continue
        for back in range(1, PRICE_LOOKBACK_TRADING_DAYS + 1):
            if index - back < 0:
                break
            previous = ends[index - back][0]
            value = standard.get(previous, same_day.get(previous))
            if value is not None:
                filled[day] = (value, FILL_PRICE_PREVIOUS_DAY)
                break
    return {d: p for d, p in standard.items() if d >= early_start}, filled


def _sign(value: Decimal) -> int:
    return (value > 0) - (value < 0)


def _display(value: Decimal | None) -> str | None:
    if value is None:
        return None
    with localcontext(kernel_context()):
        return format(value.quantize(_DISPLAY), "f")


def _markups(
    inputs: _Inputs, table: SwapTable, days: Sequence[date], symbols: Sequence[str]
) -> tuple[dict[PairSide, Decimal], dict[PairSide, int]]:
    """重なる期間の「差の年率」の中央値（D29-22 (a)・仮置き 133）。公開の値が 0 の日は除く。"""
    zero = Decimal(0)
    annual: dict[PairSide, list[Decimal]] = defaultdict(list)
    for day in days:
        for symbol in symbols:
            price = inputs.prices.get((symbol, day))
            for side in SIDES:
                found = table.lookup(day, symbol, side)
                if not isinstance(found, SwapValue) or found.value.is_zero() or price is None:
                    continue
                r0 = _r(inputs, symbol, side, day, zero)
                if r0 is None:
                    continue
                with localcontext(kernel_context()):
                    diff = r0 - found.value
                annual[(symbol, side)].append(
                    annualized_percent(
                        diff, price, day_count(day, inputs.measurement), inputs.measurement
                    )
                )
    medians: dict[PairSide, Decimal] = {}
    counts: dict[PairSide, int] = {}
    for key, values in annual.items():
        median = quantile(values, _HALF)
        if median is not None:
            medians[key] = median
            counts[key] = len(values)
    return medians, counts


def _fit(
    inputs: _Inputs,
    table: SwapTable,
    days: Sequence[date],
    markups: Mapping[PairSide, Decimal],
) -> list[dict[str, Any]]:
    """上乗せを引いた R と公開の値の差の中央値と符号の一致率。

    重なる期間の統計だけ（仮置き 127）。
    """
    rows: list[dict[str, Any]] = []
    for (symbol, side), markup in sorted(markups.items()):
        diffs: list[Decimal] = []
        agree = 0
        for day in days:
            found = table.lookup(day, symbol, side)
            if not isinstance(found, SwapValue) or found.value.is_zero():
                continue
            value = _r(inputs, symbol, side, day, markup)
            if value is None:
                continue
            with localcontext(kernel_context()):
                diffs.append(value - found.value)
            agree += _sign(value) == _sign(found.value)
        agreement: Decimal | None = None
        if diffs:
            # 除算も固定の文脈の中で行う（呼び出し側の精度の設定によらず報告を再現する）。
            with localcontext(kernel_context()):
                agreement = Decimal(agree) / Decimal(len(diffs))
        rows.append(
            {
                "symbol": symbol,
                "side": side,
                "days": len(diffs),
                "median_difference": _display(quantile(diffs, _HALF)),
                "sign_agreement": _display(agreement),
            }
        )
    return rows


# --- 報告 ---------------------------------------------------------------------------------------


def _check_report(
    *,
    verdict: str,
    base: str,
    inputs_record: Mapping[str, Any],
    checks: Mapping[str, str],
    missing: Sequence[Mapping[str, str]] = (),
    markups: Mapping[PairSide, Decimal] | None = None,
    markup_days: Mapping[PairSide, int] | None = None,
    markup_missing: Sequence[PairSide] = (),
    fit: Sequence[Mapping[str, Any]] = (),
    check7: Sequence[Mapping[str, Any]] = (),
    check9: Sequence[Mapping[str, Any]] = (),
    filled: Sequence[Mapping[str, Any]] = (),
    rows: int | None = None,
    first_date: str | None = None,
    last_date: str | None = None,
) -> dict[str, Any]:
    """検査の報告（値を含まない。件数・日付・通貨ペア・売買・合否と統計だけ）。"""
    return {
        "schema": CHECK_SCHEMA,
        "verdict": verdict,
        "base_version": base,
        "inputs": dict(inputs_record),
        "checks": dict(checks),
        "r_rows": {"rows": rows, "first_date": first_date, "last_date": last_date},
        "not_made": list(missing),
        "markup_unavailable": [{"symbol": s, "side": d} for s, d in markup_missing],
        "markup_annual_percent": [
            {
                "symbol": symbol,
                "side": side,
                "annual_percent": _display(value),
                "overlap_days": (markup_days or {}).get((symbol, side)),
            }
            for (symbol, side), value in sorted((markups or {}).items())
        ],
        "fit_after_markup": list(fit),
        "gap_fill": {
            "rule": GAP_FILL_RULE,
            "price_lookback_trading_days": PRICE_LOOKBACK_TRADING_DAYS,
            "filled": len(filled),
            "by_reason": _reason_counts(filled),
            "items": list(filled),
        },
        "check7_warnings": list(check7),
        "check9_warnings": list(check9),
        "notes": [
            "R の値 = 10,000 × P ×（金利差 − 上乗せ）÷ 100 × 日数 ÷ 365（D29 §6.4.4）。上乗せは"
            "重なる期間の「差の年率」の中央値（通貨ペア × 売買ごと。D29-22 (a)【決定】）。",
            "R の行はすべて仮定付き（D29 仮置き 123【決定】）。2019-04-01 以後の行は既存の値の版の"
            "まま（R で置き換えない。仮置き 124【決定】）。",
            "検査 8（曜日の比）は R の部分に当てない。R は式で水曜が 3 倍になる"
            "（仮置き 126【決定】）。",
            "ユーロ/円の買いは、測定で符号の一致率が低かった（0.03・0.37）。値は変えず注記だけ"
            "（仮置き 129【決定】）。上の「上乗せを引いた後」の符号の一致率で確かめる。",
            "R の期間で価格か金利の無い（通貨ペア, 日）は近い値で埋めた（控えの第81節）。金利は"
            "その日以前の最後の公表値（無ければ入力の中の最初の公表値）、価格はその取引日の NY17 時"
            "までの最後の 1 分足（15 分の窓の外でもよい）、無ければ前の取引日の値。"
            "埋めた件数と理由は"
            "gap_fill。埋めた行も仮定付き。上乗せと当てはまりの計算には埋めた値を使わない。",
            "日ごとの値・価格・金利はこの報告に入れていない。2024 年以降の値は入っていない。",
        ],
    }


def _reason_counts(filled: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for item in filled:
        for reason in item["reasons"]:
            counts[reason] += 1
    return dict(sorted(counts.items()))


def _html(report: Mapping[str, Any]) -> str:
    """人間がブラウザで見る検査の報告（版管理の外。中身は JSON と同じ）。"""

    def table(title: str, items: Sequence[Mapping[str, Any]]) -> str:
        if not items:
            return f"<h2>{html.escape(title)}</h2><p>なし</p>"
        keys = list(items[0])
        head = "".join(f"<th>{html.escape(str(k))}</th>" for k in keys)
        body = "".join(
            "<tr>" + "".join(f"<td>{html.escape(str(item.get(k)))}</td>" for k in keys) + "</tr>"
            for item in items
        )
        return f"<h2>{html.escape(title)}</h2><table><tr>{head}</tr>{body}</table>"

    checks = [{"check": k, "result": v} for k, v in sorted(report["checks"].items())]
    notes = "".join(f"<li>{html.escape(n)}</li>" for n in report["notes"])
    parts = [
        "<!doctype html><html lang='ja'><head><meta charset='utf-8'>",
        "<title>R の値の版の検査</title>",
        "<style>body{font-family:sans-serif;margin:16px}table{border-collapse:collapse}"
        "td,th{border:1px solid #999;padding:2px 6px;text-align:right}</style></head><body>",
        "<h1>2017-01〜2019-03 の R の値の版の検査</h1>",
        f"<p>判定: {html.escape(str(report['verdict']))}。"
        f"既存の値の版: {html.escape(str(report['base_version']))}</p>",
        f"<ul>{notes}</ul>",
        table("検査", checks),
        table("R の行", [report["r_rows"]]),
        table("作れなかった日", report["not_made"]),
        table(
            "近い値で埋めた（通貨ペア, 日）（控えの第81節）",
            [
                {"date": i["date"], "symbol": i["symbol"], "reasons": " / ".join(i["reasons"])}
                for i in report["gap_fill"]["items"]
            ],
        ),
        table("上乗せを計算できなかった組", report["markup_unavailable"]),
        table("上乗せ（年率 %）", report["markup_annual_percent"]),
        table("上乗せを引いた後の当てはまり（重なる期間）", report["fit_after_markup"]),
        table("検査 7 の警告（大きさの上限）", report["check7_warnings"]),
        table("買い・売りがどちらも正の行", report["check9_warnings"]),
        "</body></html>",
    ]
    return "\n".join(parts) + "\n"


def _write_failed(layout: Layout, base: str, key: str, report: Mapping[str, Any], out: Out) -> int:
    directory = layout.tables() / "_failed" / base / key
    try:
        write_once(directory / "check_report.json", json_bytes(report))
        write_once(directory / "check_report.html", _html(report).encode("utf-8"))
    except FileExistsError as exc:
        out(f"前に書いた検査の報告と中身が違う: {layout.relative(Path(str(exc)))}。上書きしない")
        return 2
    out(f"値の版を作らずに止めた: {layout.relative(directory)} に検査の報告を書いた")
    return 1


# --- 段 -----------------------------------------------------------------------------------------


def _load_base(layout: Layout, base: str) -> tuple[SwapTable, dict[str, Any]] | str:
    """E1・E2: 承認済みで、作り方が「未選択」で、2017-01〜2019-03 の行の無い既存の値の版。"""
    if not _HEX64.fullmatch(base):
        return "--base は値の版の識別子（16 進 64 文字）で渡すこと"
    manifest_path = layout.version_dir(base) / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return f"既存の値の版の manifest が読めない（E1）: {type(exc).__name__}"
    if not isinstance(manifest, dict):
        return "既存の値の版の manifest の形が違う（E1）"
    try:
        ref = SwapTableRef(
            version_id=base, research_part_digest=str(manifest.get("research_part_digest"))
        )
    except KernelValueError as exc:
        return f"既存の値の版の参照が作れない（E1）: {exc}"
    loaded = load_swap_table(layout.tables(), ref)
    if not isinstance(loaded, SwapTable):
        return f"既存の値の版が読めない（E1。承認前・識別子と中身が合わないなど）: {loaded.cause}"
    if loaded.early_period_method != EARLY_PERIOD_UNSELECTED:
        return (
            f"既存の値の版の作り方が「未選択」でない（E2）: {loaded.early_period_method}。"
            "R の行は作り方が未選択の値の版にだけ足す"
        )
    early = [key for key in loaded.values if key[0] <= EARLY_PERIOD_LAST]
    if early:
        return f"既存の値の版に 2019-03-31 以前の行が {len(early)} 行ある（E2）"
    return loaded, manifest


def _r_period_entry(
    config: EarlyRConfig,
    measurement: Config,
    calendar_record: Mapping[str, Any],
    bis_input: str,
    snapshots: Mapping[str, str],
    markups: Mapping[PairSide, Decimal],
) -> dict[str, Any]:
    """期間ごとの表の 2017-01-01〜2019-03-31 の行（D29 仮置き 121【決定】）。

    既存の値の版の識別子は入れない（研究の期間の部分のダイジェストに入るため。仮置き 25【決定】）。
    """
    by_symbol: dict[str, dict[str, str]] = defaultdict(dict)
    for (symbol, side), value in markups.items():
        by_symbol[symbol][side] = format(value, "f")
    return {
        "from": config.early_start.isoformat(),
        "to": config.early_end.isoformat(),
        "status": "ASSUMED",
        "method": METHOD_R,
        "inputs": {
            "bis_input": bis_input,
            "price_snapshots": dict(sorted(snapshots.items())),
            "config": {"id": config.config_id, "version": config.version, "sha256": config.sha256},
            "measurement_config": {
                "id": measurement.config_id,
                "version": measurement.version,
                "sha256": measurement.sha256,
            },
            "calendar": dict(calendar_record),
        },
        "markup_annual_percent": {s: dict(sorted(v.items())) for s, v in sorted(by_symbol.items())},
        "gap_fill": {
            "rule": GAP_FILL_RULE,
            "price_lookback_trading_days": PRICE_LOOKBACK_TRADING_DAYS,
        },
    }


def _early_inputs(
    inputs: _Inputs,
    price_fills: Mapping[tuple[str, date], tuple[Decimal, str]],
    symbol: str,
    day: date,
) -> _Filled:
    """R の期間の（通貨ペア, 日）の価格と金利（穴は近い値で埋め、理由を付ける）。"""
    reasons: list[str] = []
    price = inputs.prices.get((symbol, day))
    if price is None and (symbol, day) in price_fills:
        price, reason = price_fills[(symbol, day)]
        reasons.append(reason)
    base_area, quote_area = inputs.measurement.areas_of(symbol)
    base_rate, base_filled = _rate_filled(inputs.rates.get(base_area), day)
    quote_rate, quote_filled = _rate_filled(inputs.rates.get(quote_area), day)
    if base_filled:
        reasons.append(f"{FILL_RATE_FIRST}:{base_area}")
    if quote_filled:
        reasons.append(f"{FILL_RATE_FIRST}:{quote_area}")
    return _Filled(price=price, base_rate=base_rate, quote_rate=quote_rate, reasons=tuple(reasons))


def _snapshot_minute_bars(layout: DiscrepancyLayout, snapshots: Mapping[str, str]) -> MinuteBarsFor:
    """既定の 1 分足の読み方（承認済みの snapshot の研究履歴の partition だけ。測定と同じ守り）。"""

    def read(symbol: str) -> MinuteCloses:
        from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore

        store = ParquetSnapshotStore(root=layout.snapshots())
        return read_minute_closes(store, snapshots[symbol], symbol)

    return read


def early_r(
    layout: Layout,
    *,
    config_path: Path,
    base: str,
    bis_input: str,
    snapshot_args: Sequence[str],
    out: Out,
    minute_bars: MinuteBarsFor | None = None,
) -> int:
    """段 `early-r`: R の値を足した新しい値の版（確定・未承認）を書く（D29 §6.4.3 の段 1）。

    `minute_bars` はテストの差し替え口。`None` なら承認済みの価格の版の 1 分足を読む
    （測定と同じ守り）。上乗せと当てはまりの価格は測定と同じ読み方（NY17 時の前
    `price_window_minutes` 分の中の最後の足）。
    R の期間の価格の穴だけを近い値で埋める（人間の答えの記録の第81節）。
    """
    try:
        config = load_early_r_config(config_path)
        measurement = load_config(layout.repo / config.measurement_config)
        rules = load_rules(layout.repo / config.ingest_rules)
        calendar = load_calendar(layout.repo / measurement.calendar)
    except (EarlyRConfigError, DiscrepancyConfigError, RulesError, ConfigError) as exc:
        out(f"設定のファイルの誤り: {exc}（何も書いていない）")
        return 2
    symbols = measurement.symbols
    if set(symbols) != set(rules.symbols) or rules.abs_limits is None:
        out(
            "測定の設定と取り込みの規則の通貨ペアが合わないか、検査 7 の上限が未設定"
            "（何も書いていない）"
        )
        return 2
    if not (
        measurement.input_start <= config.early_start
        and config.overlap_end <= measurement.input_end
    ):
        out("R の期間か重なる期間が、測定の設定の入力の期間の外（何も書いていない）")
        return 2
    try:
        snapshots = parse_snapshot_args(snapshot_args, symbols)
    except ValueError as exc:
        out(f"{exc}（何も書いていない）")
        return 2

    found = _load_base(layout, base)
    if isinstance(found, str):
        out(f"{found}（何も書いていない）")
        return 2
    table, base_manifest = found
    identity = base_manifest["identity"]
    calendar_record = {"id": calendar.id, "version": calendar.version}
    if identity.get("calendar") != calendar_record:
        out("既存の値の版の取引カレンダーが、測定の設定の取引カレンダーと違う（何も書いていない）")
        return 2
    periods = identity.get("period_table")
    if not isinstance(periods, list) or [
        p.get("status") for p in periods if isinstance(p, dict) and p.get("from") == "2017-01-01"
    ] != [_UNSELECTED_STATUS]:
        out(
            "既存の値の版の期間ごとの表に、作り方を選ぶまで値の無い行が 1 つでない"
            "（E2。何も書いていない）"
        )
        return 2

    # E3: 入力（BIS の整えた入力・価格）。価格の守り（研究の区分・2024-01-01 より前）は読み方の側。
    discrepancy_layout = DiscrepancyLayout(repo=layout.repo, data_root=layout.data_root)
    try:
        _, bis_rows = load_input(discrepancy_layout, "bis", bis_input)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        out(f"BIS の入力が読めない（E3。{type(exc).__name__}: {exc}）。何も書いていない")
        return 2
    by_area: dict[str, list[tuple[date, Decimal]]] = defaultdict(list)
    for day_text, area, rate in bis_rows:
        by_area[area].append((date.fromisoformat(day_text), Decimal(rate)))
    rates = {
        area: RateSeries(
            dates=tuple(d for d, _ in sorted(items)), rates=tuple(r for _, r in sorted(items))
        )
        for area, items in by_area.items()
    }
    early_ends = trading_day_end_times(calendar, config.early_start, config.early_end)
    overlap_ends = trading_day_end_times(calendar, config.overlap_start, config.overlap_end)
    window = timedelta(minutes=measurement.price_window_minutes)
    # R の期間の前の取引日（前の取引日の値で埋めるため）も並べる。
    lead = config.early_start - timedelta(days=14)
    early_with_lead = list(trading_day_end_times(calendar, lead, config.early_end).items())
    reader = minute_bars or _snapshot_minute_bars(discrepancy_layout, snapshots)
    prices: dict[tuple[str, date], Decimal] = {}
    price_fills: dict[tuple[str, date], tuple[Decimal, str]] = {}
    try:
        for symbol in symbols:
            bars = reader(symbol)
            for day, end in overlap_ends.items():
                price = pick_close(bars, end, window)
                if price is not None:
                    prices[(symbol, day)] = price
            early_standard, early_filled = _early_prices(
                bars, symbol, early_with_lead, config.early_start, window
            )
            prices.update({(symbol, d): p for d, p in early_standard.items()})
            price_fills.update({(symbol, d): v for d, v in early_filled.items()})
    except Exception as exc:  # noqa: BLE001 - 価格を読めなければ何も書かずに止める
        out(f"価格が読めない（E3。{type(exc).__name__}: {exc}）。何も書いていない")
        return 2
    inputs = _Inputs(measurement=measurement, rates=rates, prices=prices)
    inputs_record = {
        "bis_input": bis_input,
        "price_snapshots": dict(sorted(snapshots.items())),
        "config": {"id": config.config_id, "version": config.version, "sha256": config.sha256},
        "measurement_config": {
            "id": measurement.config_id,
            "version": measurement.version,
            "sha256": measurement.sha256,
        },
        "calendar": calendar_record,
        "overlap": [config.overlap_start.isoformat(), config.overlap_end.isoformat()],
    }
    failed_key = digest({"inputs": inputs_record, "rules": _sha256(rules.path.read_bytes())}).hex
    checks = {"E1": "PASSED", "E2": "PASSED", "E3": "PASSED"}

    # 上乗せ（D29-22 (a)・仮置き 133）。
    overlap_days = list(overlap_ends)
    markups, markup_days = _markups(inputs, table, overlap_days, symbols)
    markup_missing = [(s, d) for s in symbols for d in SIDES if (s, d) not in markups]
    if markup_missing:
        checks["E4"] = "FAILED"
        out(
            f"上乗せを計算できない組が {len(markup_missing)} 組ある"
            "（重なる期間に公開の値と R の両方が無い）"
        )
        report = _check_report(
            verdict="FAILED",
            base=base,
            inputs_record=inputs_record,
            checks=checks,
            markups=markups,
            markup_days=markup_days,
            markup_missing=markup_missing,
        )
        return _write_failed(layout, base, failed_key, report, out)

    # R の行（仮置き 120・123〜125。穴は近い値で埋める。人間の答えの記録の第81節・仮置き
    # 143〜145）。
    r_rows: list[TableRow] = []
    missing: list[dict[str, str]] = []
    filled: list[dict[str, Any]] = []
    for day in early_ends:
        for symbol in symbols:
            got = _early_inputs(inputs, price_fills, symbol, day)
            if got.price is None or got.base_rate is None or got.quote_rate is None:
                cause = "price" if got.price is None else "rate"
                missing.append({"date": day.isoformat(), "symbol": symbol, "cause": cause})
                continue
            if got.reasons:
                filled.append(
                    {"date": day.isoformat(), "symbol": symbol, "reasons": list(got.reasons)}
                )
            for side in SIDES:
                value = _r_from(
                    inputs,
                    side,
                    day,
                    markups[(symbol, side)],
                    got.price,
                    got.base_rate,
                    got.quote_rate,
                )
                r_rows.append(TableRow(day, symbol, side, value, True))
    if missing:
        checks["E4"] = "FAILED"
        out(
            f"R を作れない（通貨ペア, 日）が {len(missing)} 件ある（E4。近い値でも埋められない。"
            "0 では埋めない）"
        )
        for item in missing[:20]:
            out(f"  {item['date']} {item['symbol']}（{item['cause']} が無い）")
        report = _check_report(
            verdict="FAILED",
            base=base,
            inputs_record=inputs_record,
            checks=checks,
            missing=missing,
            markups=markups,
            markup_days=markup_days,
            filled=filled,
        )
        return _write_failed(layout, base, failed_key, report, out)
    checks["E4"] = "PASSED"
    checks["gap_fill"] = "FILLED" if filled else "NONE"

    # E5: 2019-04-01 以後の行は既存の値の版と同じ（引き継ぐだけ）。R の行は R の期間の中だけ。
    base_rows = [
        TableRow(key[0], key[1], key[2], value.value, value.assumed)
        for key, value in table.values.items()
    ]
    rows = base_rows + r_rows
    later = [r for r in rows if r.trade_date > config.early_end]
    if table_csv_bytes(later) != table_csv_bytes(base_rows) or any(
        not (config.early_start <= r.trade_date <= config.early_end) for r in r_rows
    ):
        checks["E5"] = "FAILED"
        out("2019-04-01 以後の行が既存の値の版と違う（E5）")
        report = _check_report(
            verdict="FAILED", base=base, inputs_record=inputs_record, checks=checks
        )
        return _write_failed(layout, base, failed_key, report, out)
    checks["E5"] = "PASSED"

    # E6（検査 7 の上限）・E7（買いと売りがどちらも正）は警告だけ。
    limits = rules.abs_limits
    over: dict[PairSide, list[str]] = defaultdict(list)
    by_day: dict[tuple[date, str], dict[str, Decimal]] = defaultdict(dict)
    for row in r_rows:
        # copy_abs は文脈の精度で丸めない（abs() は丸める）。
        if row.value.copy_abs() > limits[row.symbol]:
            over[(row.symbol, row.side)].append(row.trade_date.isoformat())
        by_day[(row.trade_date, row.symbol)][row.side] = row.value
    both: dict[str, list[str]] = defaultdict(list)
    for (day, symbol), sides in sorted(by_day.items()):
        if all(sides.get(side, Decimal(0)) > 0 for side in SIDES):
            both[symbol].append(day.isoformat())
    check7 = [
        {"symbol": s, "side": d, "count": len(v), "dates": v} for (s, d), v in sorted(over.items())
    ]
    check9 = [{"symbol": s, "count": len(v), "dates": v} for s, v in sorted(both.items())]
    checks["E6"] = "WARNING" if check7 else "PASSED"
    checks["E7"] = "WARNING" if check9 else "PASSED"
    checks["check8"] = "NOT_APPLIED"
    fit = _fit(inputs, table, overlap_days, markups)

    # 新しい値の版（D29 §6.4.5）。
    new_periods = [
        _r_period_entry(config, measurement, calendar_record, bis_input, snapshots, markups)
        if isinstance(p, dict) and p.get("from") == "2017-01-01"
        else p
        for p in periods
    ]
    try:
        new_identity = identity_material(
            rows,
            source_sha256=identity["source_sha256"],
            rules_id=identity["rules"]["id"],
            rules_version=identity["rules"]["version"],
            calendar_id=calendar.id,
            calendar_version=calendar.version,
            symbol_map=identity["symbol_map"],
            periods=new_periods,
            early_period_method=METHOD_R,
            sealed_status=identity["sealed_part"]["status"],
        )
    except (KeyError, TypeError) as exc:
        out(f"既存の値の版の識別の材料が足りない（{type(exc).__name__}）。何も書いていない")
        return 2
    vid = version_id(new_identity)
    final = layout.version_dir(vid)
    if final.exists():
        out(f"同じ識別子の値の版が既にある: {layout.relative(final)}。何も書いていない")
        return 2
    r_dates = sorted({r.trade_date for r in r_rows})
    all_dates = sorted({r.trade_date for r in rows})
    report = _check_report(
        verdict="PASSED",
        base=base,
        inputs_record=inputs_record,
        checks=checks,
        markups=markups,
        markup_days=markup_days,
        fit=fit,
        check7=check7,
        check9=check9,
        filled=filled,
        rows=len(r_rows),
        first_date=r_dates[0].isoformat() if r_dates else None,
        last_date=r_dates[-1].isoformat() if r_dates else None,
    )
    table_bytes = table_csv_bytes(rows)
    report_bytes = json_bytes(report)
    manifest = {
        "schema": VERSION_MANIFEST_SCHEMA,
        "id": vid,
        "identity": new_identity,
        "research_part_digest": new_identity["research_part_digest"],
        "source": base_manifest.get("source"),
        "base": {"id": base, "research_part_digest": table.ref.research_part_digest},
        "table": {
            "file": "table.csv",
            "sha256": _sha256(table_bytes),
            "rows": len(rows),
            "first_date": all_dates[0].isoformat() if all_dates else None,
            "last_date": all_dates[-1].isoformat() if all_dates else None,
        },
        "zero_filled_counts": base_manifest.get("zero_filled_counts"),
        "period_table": new_periods,
        "early_period_method": METHOD_R,
        "early_period": {
            "method": METHOD_R,
            "rows": len(r_rows),
            "gap_filled": len(filled),
            "first_date": report["r_rows"]["first_date"],
            "last_date": report["r_rows"]["last_date"],
        },
        "sealed_part": base_manifest.get("sealed_part"),
        "check_report": {"file": "check_report.json", "sha256": _sha256(report_bytes)},
        "approval": None,
    }
    staging = layout.tables() / f".staging-{vid}-{os.getpid()}"
    staging.mkdir(parents=True, exist_ok=False)
    write_atomic(staging / "table.csv", table_bytes)
    write_atomic(staging / "check_report.json", report_bytes)
    write_atomic(staging / "check_report.html", _html(report).encode("utf-8"))
    write_atomic(staging / "manifest.json", json_bytes(manifest))
    try:
        publish_dir(staging, final)
    except FileExistsError:
        out(f"同じ識別子の値の版が既にある: {layout.relative(final)}。何も書いていない")
        return 2
    out(f"値の版を作った（確定・未承認。作り方 R）: {vid}")
    out(f"  保存先: {layout.relative(final)}")
    out(f"  研究の期間の部分のダイジェスト: {new_identity['research_part_digest']}")
    out(
        f"  R の行 {len(r_rows)}"
        f"（{report['r_rows']['first_date']}〜{report['r_rows']['last_date']}）、"
        f"引き継いだ行 {len(base_rows)}、上乗せ {len(markups)} 組"
    )
    out(
        f"  警告: 検査 7 の上限 {sum(len(v) for v in over.values())} 行、"
        f"買い・売りがどちらも正 {sum(len(v) for v in both.values())} 件"
    )
    counts = _reason_counts(filled)
    out(
        f"  近い値で埋めた（通貨ペア, 日）{len(filled)} 件"
        + (f"（{', '.join(f'{k} {v}' for k, v in counts.items())}）" if counts else "")
    )
    out(f"  検査の報告: {layout.relative(final / 'check_report.html')}（人間がブラウザで見る）")
    out(f"  承認: python -m tools.ops.swap_ingest approve --id {vid} --by <名前>")
    return 0
