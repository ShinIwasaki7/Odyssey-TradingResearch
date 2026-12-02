"""R と C の値と、公開の値との差の統計（D29 §6.2 の 3・5、§6.3.5・§6.3.6、
仮置き 66・68・77【決定】）。

- R（仮置き 66【決定】、D29-19 (a)・D29-20 (a)【決定】）: 日替わり `d` ごとに、1 万通貨
  あたり・決済通貨建てで `10,000 × P × (金利差 − 上乗せ) ÷ 100 × 日数 ÷ 年の日数`。
  金利差は買いが「基準通貨の金利 − 決済通貨の金利」、売りはその逆。金利は `d` の日の値
  （無ければ `d` より前の最も近い日の値）。日数は曜日の規則だけ（水曜は 3、ほかは 1）。
  上乗せは測定では 0。年の日数は 365。
- C（仮置き 77【決定】）: くりっく 365 の公表の値を、同じ取引日 `d` で突き合わせる（日付を
  ずらさない）。値は決済通貨建てで、円に直さない。買いは公表の値、売りは符号を逆にした値。
- 差は「作り方の値 − 公開の値」。公開の値が 0 の日（D29-4 で 0 にした日）は差から除き、
  件数だけを数える（仮置き 68。仮定付きの印ではなく、値が 0 かで除く）。
- 統計は通貨ペア × 向き × 作り方 × 期間の区分ごとに、日数・0 として除いた日数・作れなかった
  日数・差の中央値・10% 点・90% 点（並べた値の間を直線で補う）・最大の絶対値・符号の一致率。
  R は差を年率（%）に直した値の中央値も（D29-19 (a)【決定】）。別に年ごとの差の中央値。

日ごとの値・日ごとの差・価格・金利は返さない（統計だけ。仮置き 69）。
"""

from __future__ import annotations

import bisect
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, localcontext
from typing import Final

from odyssey_fx.common.money import kernel_context
from odyssey_fx.marketdata.domain.swap_table import SIDES, SwapTable, SwapValue
from tools.ops.swap_discrepancy.config import Config
from tools.ops.swap_ingest.measure import quantile

__all__ = [
    "METHODS",
    "GroupStats",
    "Measurement",
    "RateSeries",
    "c_value",
    "measure",
    "r_value",
    "segment_of",
]

METHODS: Final = ("R", "C")
_WEDNESDAY: Final = 2
_TEN_THOUSAND: Final = Decimal(10000)
_HUNDRED: Final = Decimal(100)
_DISPLAY: Final = Decimal("0.0001")


@dataclass(frozen=True, slots=True)
class RateSeries:
    """1 つの経済の日次の政策金利（年率 %。日付の昇順）。"""

    dates: tuple[date, ...]
    rates: tuple[Decimal, ...]

    def on(self, day: date) -> Decimal | None:
        """`day` の値（無ければ `day` より前の最も近い日の値。それも無ければ `None`）。"""
        index = bisect.bisect_right(self.dates, day) - 1
        return None if index < 0 else self.rates[index]


def day_count(day: date, config: Config) -> int:
    """日替わりの日数（D29-20 (a)【決定】: 曜日の規則だけ）。"""
    return config.wednesday_days if day.weekday() == _WEDNESDAY else config.other_days


def r_value(
    *,
    side: str,
    price: Decimal,
    base_rate: Decimal,
    quote_rate: Decimal,
    days: int,
    config: Config,
) -> Decimal:
    """R の値（1 万通貨あたり・決済通貨建て）。"""
    with localcontext(kernel_context()):
        spread = base_rate - quote_rate if side == "LONG" else quote_rate - base_rate
        return (
            _TEN_THOUSAND
            * price
            * (spread - config.markup_percent)
            / _HUNDRED
            * Decimal(days)
            / Decimal(config.year_days)
        )


def c_value(side: str, published: Decimal) -> Decimal:
    """C の値（仮置き 77【決定】: 買いは公表の値、売りは符号を逆にした値。換算しない）。"""
    return published if side == "LONG" else -published


def annualized_percent(diff: Decimal, price: Decimal, days: int, config: Config) -> Decimal:
    """差を年率（%）に直した値（D29 §6.3.6: 差 × 年の日数 ÷（日数 × 10,000 × P）× 100）。"""
    with localcontext(kernel_context()):
        return diff * Decimal(config.year_days) / (Decimal(days) * _TEN_THOUSAND * price) * _HUNDRED


def segment_of(day: date, config: Config) -> str:
    """期間の区分（仮置き 11【決定】の 2019-04-01〜2020-05-01 と、その後）。"""
    if day <= config.assumed_period_end:
        return f"{config.measure_start.isoformat()}〜{config.assumed_period_end.isoformat()}"
    first = date.fromordinal(config.assumed_period_end.toordinal() + 1)
    return f"{first.isoformat()}〜{config.measure_end.isoformat()}"


def _sign(value: Decimal) -> int:
    return (value > 0) - (value < 0)


@dataclass
class _Bucket:
    diffs: list[Decimal] = field(default_factory=list)
    annual: list[Decimal] = field(default_factory=list)
    zero_excluded: int = 0
    not_made: int = 0
    sign_agree: int = 0


@dataclass(frozen=True, slots=True)
class GroupStats:
    """1 行（通貨ペア × 向き × 作り方 × 期間の区分）の統計。値は表示の桁（小数 4 桁）の文字列。"""

    symbol: str
    side: str
    method: str
    segment: str
    days: int
    zero_excluded: int
    not_made: int
    median: str | None
    p10: str | None
    p90: str | None
    max_abs: str | None
    sign_agreement: str | None
    annualized_median_percent: str | None
    usd_assumed: bool


@dataclass(frozen=True, slots=True)
class Measurement:
    """測定の結果（統計と件数だけ）。"""

    groups: tuple[GroupStats, ...]
    yearly: tuple[tuple[str, str, str, int, str | None], ...]
    measured_days: int
    public_missing: int
    first_day: str | None
    last_day: str | None


def _text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    with localcontext(kernel_context()):
        return format(value.quantize(_DISPLAY), "f")


def _stats(bucket: _Bucket, *, with_annual: bool) -> dict[str, str | None]:
    diffs = bucket.diffs
    with localcontext(kernel_context()):
        agreement = Decimal(bucket.sign_agree) / Decimal(len(diffs)) if diffs else None
    return {
        "median": _text(quantile(diffs, Decimal("0.5"))),
        "p10": _text(quantile(diffs, Decimal("0.1"))),
        "p90": _text(quantile(diffs, Decimal("0.9"))),
        "max_abs": _text(max((abs(d) for d in diffs), default=None)),
        "sign_agreement": _text(agreement),
        "annualized_median_percent": (
            _text(quantile(bucket.annual, Decimal("0.5"))) if with_annual else None
        ),
    }


def measure(
    *,
    config: Config,
    days: Sequence[date],
    table: SwapTable,
    rates: Mapping[str, RateSeries],
    prices: Mapping[tuple[str, date], Decimal],
    tfx: Mapping[tuple[date, str], Decimal],
) -> Measurement:
    """測る日 `days`（取引日の終わり。測定の期間の中だけ）ごとに差を作り、統計にまとめる。"""
    buckets: dict[tuple[str, str, str, str], _Bucket] = defaultdict(_Bucket)
    yearly: dict[tuple[str, str, str, int], list[Decimal]] = defaultdict(list)
    public_missing = 0
    used = [d for d in days if config.measure_start <= d <= config.measure_end]
    for day in used:
        segment = segment_of(day, config)
        n_days = day_count(day, config)
        for symbol in config.symbols:
            base_area, quote_area = config.areas_of(symbol)
            base_series, quote_series = rates.get(base_area), rates.get(quote_area)
            base_rate = None if base_series is None else base_series.on(day)
            quote_rate = None if quote_series is None else quote_series.on(day)
            price = prices.get((symbol, day))
            published = tfx.get((day, symbol))
            for side in SIDES:
                found = table.lookup(day, symbol, side)
                if not isinstance(found, SwapValue):
                    public_missing += 1
                    continue
                public = found.value
                for method in METHODS:
                    bucket = buckets[(symbol, side, method, segment)]
                    if public.is_zero():
                        bucket.zero_excluded += 1
                        continue
                    if method == "R":
                        if price is None or base_rate is None or quote_rate is None:
                            bucket.not_made += 1
                            continue
                        value = r_value(
                            side=side,
                            price=price,
                            base_rate=base_rate,
                            quote_rate=quote_rate,
                            days=n_days,
                            config=config,
                        )
                    else:
                        if published is None:
                            bucket.not_made += 1
                            continue
                        value = c_value(side, published)
                    with localcontext(kernel_context()):
                        diff = value - public
                    bucket.diffs.append(diff)
                    if _sign(value) == _sign(public):
                        bucket.sign_agree += 1
                    if method == "R" and price is not None:
                        bucket.annual.append(annualized_percent(diff, price, n_days, config))
                    yearly[(symbol, side, method, day.year)].append(diff)

    segments = sorted({segment_of(d, config) for d in used})
    groups: list[GroupStats] = []
    for symbol in config.symbols:
        for side in SIDES:
            for method in METHODS:
                for segment in segments:
                    bucket = buckets.get((symbol, side, method, segment), _Bucket())
                    stats = _stats(bucket, with_annual=method == "R")
                    groups.append(
                        GroupStats(
                            symbol=symbol,
                            side=side,
                            method=method,
                            segment=segment,
                            days=len(bucket.diffs),
                            zero_excluded=bucket.zero_excluded,
                            not_made=bucket.not_made,
                            median=stats["median"],
                            p10=stats["p10"],
                            p90=stats["p90"],
                            max_abs=stats["max_abs"],
                            sign_agreement=stats["sign_agreement"],
                            annualized_median_percent=stats["annualized_median_percent"],
                            usd_assumed=method == "C" and symbol in config.usd_assumed_symbols,
                        )
                    )
    years = sorted({d.year for d in used})
    half = Decimal("0.5")
    yearly_rows = tuple(
        (
            symbol,
            side,
            method,
            year,
            _text(quantile(yearly.get((symbol, side, method, year), []), half)),
        )
        for symbol in config.symbols
        for side in SIDES
        for method in METHODS
        for year in years
    )
    return Measurement(
        groups=tuple(groups),
        yearly=yearly_rows,
        measured_days=len(used),
        public_missing=public_missing,
        first_day=used[0].isoformat() if used else None,
        last_day=used[-1].isoformat() if used else None,
    )
