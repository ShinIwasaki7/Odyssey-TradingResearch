"""取り込みの検査 1〜10 と値の版の表の行の作成（D29 §3.3・§3.8.4、仮置き 20・21・22・40【決定】）。

研究の期間の部分（2023-12-31 以前）だけで値を十進数として読み、表の行と検査の報告を作る。封印の部分
（2024-01-01 以後）は、値の列を使わない検査（検査 1 の形・検査 3 の重なり・検査 10 のペアの有無）の
合否と、行の数・日付の範囲・ハッシュだけを報告に入れる（D29-14 (a)【決定】、D29 §3.8.5）。

検査 8 の比（仮置き 40【決定】）: 通貨ペア × 向きごとに、公開の値の期間の取引週ごとに「その週の水曜
の値 ÷同じ週の水曜以外の取引日の値の中央値」を出す。水曜かほかの日に値が無い・0 の週と、水曜とほか
の日で符号が違う週は除き、除いた週の数を報告する。判定はその週ごとの比の中央値で行う。2019-04-01〜
2020-05-01 の週は別の区分として報告する（判定は全体）。
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext

from odyssey_fx.common.money import kernel_context
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.domain.metrics import trading_day_ends
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.swap_table import (
    RESEARCH_PART_END,
    SEALED_NOT_INGESTED,
    SIDES,
    TableRow,
)
from tools.ops.swap_ingest.report import (
    CheckReport,
    DatedCount,
    RatioVerdict,
    ResearchPart,
    SealedPart,
)
from tools.ops.swap_ingest.rules import Rules
from tools.ops.swap_ingest.source import LineProblem, ParsedSource

__all__ = [
    "CheckRun",
    "Measurements",
    "decimal_median",
    "run_checks",
    "trading_dates",
]

_DECIMAL_TEXT = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")

PairSide = tuple[str, str]


@dataclass(frozen=True, slots=True)
class Measurements:
    """「測るだけ」の回の HTML（版管理の外）だけが使う材料（D29-17 (a)・仮置き 41【決定】）。

    `abs_values` は研究の期間の値の絶対値で、**値そのもの**である。報告（`CheckReport`）・標準出力
    ・manifest には渡さない。
    """

    ratios: Mapping[PairSide, tuple[Decimal, ...]]
    early_ratios: Mapping[PairSide, tuple[Decimal, ...]]
    weeks_excluded: Mapping[PairSide, int]
    abs_values: Mapping[PairSide, tuple[Decimal, ...]]


@dataclass(frozen=True, slots=True)
class CheckRun:
    """検査の結果。`rows` は検査 1〜3・10 を通ったときだけ埋まる（検査 8 の判定は
    `report.verdict`）。"""

    report: CheckReport
    rows: tuple[TableRow, ...]
    measurements: Measurements | None


def decimal_median(values: list[Decimal]) -> Decimal:
    """十進数の中央値（偶数個は真ん中の 2 つの平均）。

    呼び出し側の Decimal のコンテキストによらず、カーネルの固定のコンテキスト（`kernel_context`。精
    度 28・偶数丸め）で計算する。
    """
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        raise ValueError("median of an empty sequence")
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    with localcontext(kernel_context()):
        return (ordered[mid - 1] + ordered[mid]) / 2


def trading_dates(calendar: TradingCalendar, first: date, last: date) -> tuple[date, ...]:
    """`first`〜`last`（両端を含む）の取引日の終わりの日付（ニューヨークの暦）。

    `trading_day_ends`（D07 §5.5。週末と取引日単位の休場は数えない）と同じ数え方（D29 仮置き 2【決
    定】）。
    """
    start = UtcTime(datetime(first.year, first.month, first.day, tzinfo=UTC) - timedelta(days=1))
    end = UtcTime(datetime(last.year, last.month, last.day, tzinfo=UTC) + timedelta(days=2))
    ends = trading_day_ends(calendar, Interval(start, end))
    if ends is None:
        raise ValueError("calendar has no single trading-day boundary")
    days = sorted({e.value.astimezone(calendar.tz).date() for e in ends})
    return tuple(d for d in days if first <= d <= last)


def _iso(d: date | None) -> str | None:
    return None if d is None else d.isoformat()


def _sealed_part(parsed: ParsedSource, check1: str, check3: str, check10: str) -> SealedPart:
    dates = [r.trade_date for r in parsed.sealed_rows]
    return SealedPart(
        rows=len(parsed.sealed_rows) + parsed.sealed_problem_count,
        first_date=_iso(min(dates)) if dates else None,
        last_date=_iso(max(dates)) if dates else None,
        sha256=parsed.sealed_sha256,
        check1=check1,
        check3=check3,
        check10=check10,
        ingestion=SEALED_NOT_INGESTED,
    )


def _empty_research(rules: Rules, problems: tuple[LineProblem, ...]) -> ResearchPart:
    return ResearchPart(
        rows=0,
        first_date=None,
        last_date=None,
        period_start=rules.public_period_start.isoformat(),
        period_end=None,
        trading_day_ends=0,
        before_period_rows=0,
        other_symbol_rows=0,
        check1_problems=problems,
        check3_duplicates=(),
        check10_missing=(),
        check4=(),
        check5_rows=0,
        check5_dates=(),
        check6=(),
        check7_status="NOT_RUN",
        check7=(),
        check8_status="NOT_RUN",
        check8=(),
        check9=(),
    )


def run_checks(
    parsed: ParsedSource,
    rules: Rules,
    symbol_map: Mapping[str, str],
    *,
    source_sha256: str,
    fetch_date: str,
    calendar_label: str,
    dates_for: Callable[[date, date], tuple[date, ...]],
    measure_only: bool,
) -> CheckRun:
    """検査 1〜10 を当てる。`symbol_map` は規則の対応の表（未設定なら呼び出し側が先に止める）。

    十進数の演算（絶対値・比・中央値）は、呼び出し側の Decimal のコンテキストによらず、カーネルの固
    定のコンテキスト（`kernel_context`）で行う。同じ CSV と規則なら、いつも同じ合否と報告になる。
    """
    with localcontext(kernel_context()):
        return _run_checks(
            parsed,
            rules,
            symbol_map,
            source_sha256=source_sha256,
            fetch_date=fetch_date,
            calendar_label=calendar_label,
            dates_for=dates_for,
            measure_only=measure_only,
        )


def _run_checks(
    parsed: ParsedSource,
    rules: Rules,
    symbol_map: Mapping[str, str],
    *,
    source_sha256: str,
    fetch_date: str,
    calendar_label: str,
    dates_for: Callable[[date, date], tuple[date, ...]],
    measure_only: bool,
) -> CheckRun:

    def report(
        verdict: str,
        failed: tuple[int, ...],
        research: ResearchPart,
        sealed: SealedPart,
        unmapped: tuple[str, ...],
    ) -> CheckReport:
        return CheckReport(
            source_sha256=source_sha256,
            fetch_date=fetch_date,
            rules_id=rules.rules_id,
            rules_version=rules.version,
            calendar=calendar_label,
            verdict=verdict,
            failed_checks=failed,
            encoding_ok=parsed.encoding_ok,
            header_ok=parsed.header_ok,
            unclassified_problem_count=parsed.unclassified_problem_count,
            check2_unmapped=unmapped,
            research=research,
            sealed=sealed,
        )

    if not parsed.encoding_ok or not parsed.header_ok:
        sealed = _sealed_part(parsed, "FAIL", "NOT_RUN", "NOT_RUN")
        return CheckRun(
            report=report("FAILED", (1,), _empty_research(rules, ()), sealed, ()),
            rows=(),
            measurements=None,
        )

    # --- 検査 1（研究の期間の部分の値の書式）。封印の部分の値の列は見ない。 ---
    problems = list(parsed.research_problems)
    values: dict[int, tuple[Decimal, Decimal]] = {}
    for row in parsed.research_rows:
        if not _DECIMAL_TEXT.fullmatch(row.long_text) or not _DECIMAL_TEXT.fullmatch(
            row.short_text
        ):
            problems.append(LineProblem(line=row.line, kind="VALUE_FORMAT"))
            continue
        values[row.line] = (Decimal(row.long_text), Decimal(row.short_text))
    problems.sort(key=lambda p: (p.line, p.kind))
    failed: list[int] = []
    if (
        problems
        or parsed.sealed_problem_count
        or parsed.unclassified_problem_count
        or not parsed.check1_passed
    ):
        failed.append(1)

    # --- 検査 2（通貨ペアの対応の表） ---
    targets = set(rules.symbols)
    mapped_targets = list(symbol_map.values())
    unmapped = sorted(targets - set(mapped_targets))
    unknown = sorted({f"unknown:{t}" for t in mapped_targets if t not in targets})
    doubled = sorted({f"duplicated:{t}" for t in mapped_targets if mapped_targets.count(t) > 1})
    check2_problems = tuple(unmapped + unknown + doubled)
    if check2_problems:
        failed.append(2)

    # --- 検査 3（同じ日付・同じ通貨ペアの行が 2 つ以上無い） ---
    seen: set[tuple[date, str]] = set()
    duplicates: set[tuple[str, str]] = set()
    for r in parsed.research_rows:
        key = (r.trade_date, r.symbol)
        if key in seen:
            duplicates.add((r.trade_date.isoformat(), r.symbol))
        seen.add(key)
    sealed_seen: set[tuple[date, str]] = set()
    sealed_duplicate = False
    for s in parsed.sealed_rows:
        key = (s.trade_date, s.symbol)
        if key in sealed_seen:
            sealed_duplicate = True
        sealed_seen.add(key)
    if duplicates or sealed_duplicate:
        failed.append(3)

    # --- 期間と、使う行 ---
    start = rules.public_period_start
    research_dates = [r.trade_date for r in parsed.research_rows]
    if parsed.sealed_rows:
        period_end: date | None = RESEARCH_PART_END
    else:
        in_period = [d for d in research_dates if d >= start]
        period_end = max(in_period) if in_period else None
    before_period = sum(1 for d in research_dates if d < start)
    used: dict[tuple[date, str], tuple[Decimal, Decimal]] = {}
    other_rows = 0
    for r in parsed.research_rows:
        if r.trade_date < start:
            continue
        base = symbol_map.get(r.symbol)
        if base is None or base not in targets:
            other_rows += 1
            continue
        if r.line in values:
            used[(r.trade_date, base)] = values[r.line]

    # --- 検査 10（通貨ペアの行が公開の値の期間に 1 行も無い） ---
    present = {base for (_, base) in used}
    present |= {
        symbol_map[r.symbol]
        for r in parsed.research_rows
        if r.trade_date >= start and symbol_map.get(r.symbol) in targets
    }
    missing = tuple(sorted(targets - present))
    if missing:
        failed.append(10)
    if parsed.sealed_rows:
        sealed_present = {symbol_map.get(s.symbol) for s in parsed.sealed_rows}
        sealed_check10 = "PASS" if targets <= sealed_present else "FAIL"
        if sealed_check10 == "FAIL" and 10 not in failed:
            failed.append(10)
    else:
        sealed_check10 = "NOT_APPLICABLE"

    sealed_check1 = (
        "FAIL"
        if parsed.sealed_problem_count
        else ("PASS" if parsed.sealed_rows else "NOT_APPLICABLE")
    )
    sealed_check3 = (
        "FAIL" if sealed_duplicate else ("PASS" if parsed.sealed_rows else "NOT_APPLICABLE")
    )
    sealed = _sealed_part(parsed, sealed_check1, sealed_check3, sealed_check10)
    research_first = min(research_dates) if research_dates else None
    research_last = max(research_dates) if research_dates else None

    if failed:
        research = replace(
            _empty_research(rules, tuple(problems)),
            rows=len(parsed.research_rows) + len(parsed.research_problems),
            first_date=_iso(research_first),
            last_date=_iso(research_last),
            period_end=_iso(period_end),
            before_period_rows=before_period,
            other_symbol_rows=other_rows,
            check3_duplicates=tuple(sorted(duplicates)),
            check10_missing=missing,
        )
        return CheckRun(
            report=report("FAILED", tuple(sorted(failed)), research, sealed, check2_problems),
            rows=(),
            measurements=None,
        )

    assert period_end is not None  # noqa: S101 - 検査 10 を通れば期間に行がある
    days = dates_for(start, period_end)
    day_set = set(days)

    # --- 検査 5（取引日の終わりでない日付の行は使わない） ---
    unused_keys = [(d, base) for (d, base) in used if d not in day_set]
    unused_dates = sorted({d.isoformat() for (d, _) in unused_keys})

    # --- 表の行と、検査 4・6・7・9 ---
    rows: list[TableRow] = []
    c4: dict[PairSide, list[str]] = defaultdict(list)
    c6: dict[PairSide, list[str]] = defaultdict(list)
    c7: dict[PairSide, list[str]] = defaultdict(list)
    c9: dict[str, list[str]] = defaultdict(list)
    abs_values: dict[PairSide, list[Decimal]] = defaultdict(list)
    limits = rules.abs_limits
    zero = Decimal(0)
    for d in days:
        for base in rules.symbols:
            pair = used.get((d, base))
            if pair is None:
                for side in SIDES:
                    c4[(base, side)].append(d.isoformat())
                    rows.append(TableRow(d, base, side, zero, True))
                continue
            if pair[0] > 0 and pair[1] > 0:
                c9[base].append(d.isoformat())
            for side, value in zip(SIDES, pair, strict=True):
                if value.is_zero():
                    c6[(base, side)].append(d.isoformat())
                    rows.append(TableRow(d, base, side, zero, True))
                    continue
                abs_values[(base, side)].append(abs(value))
                if limits is not None and abs(value) > limits[base]:
                    c7[(base, side)].append(d.isoformat())
                rows.append(TableRow(d, base, side, value, d <= rules.assumed_period_end))

    def dated(source: Mapping[PairSide, list[str]]) -> tuple[DatedCount, ...]:
        return tuple(
            DatedCount(
                base, side, len(source.get((base, side), [])), tuple(source.get((base, side), []))
            )
            for base in rules.symbols
            for side in SIDES
        )

    # --- 検査 8（水曜の比。仮置き 40【決定】） ---
    weeks: dict[tuple[int, int], list[date]] = defaultdict(list)
    for d in days:
        iso = d.isocalendar()
        weeks[(iso.year, iso.week)].append(d)
    ratios: dict[PairSide, list[Decimal]] = defaultdict(list)
    early: dict[PairSide, list[Decimal]] = defaultdict(list)
    excluded: dict[PairSide, int] = defaultdict(int)
    for base in rules.symbols:
        for index, side in enumerate(SIDES):
            for week_days in weeks.values():
                wednesdays = [d for d in week_days if d.weekday() == 2]
                others = [d for d in week_days if d.weekday() != 2]
                if len(wednesdays) != 1 or not others:
                    excluded[(base, side)] += 1
                    continue
                wed_pair = used.get((wednesdays[0], base))
                other_pairs = [used.get((d, base)) for d in others]
                if wed_pair is None or any(p is None for p in other_pairs):
                    excluded[(base, side)] += 1
                    continue
                wed = wed_pair[index]
                rest = [p[index] for p in other_pairs if p is not None]
                if wed.is_zero() or any(v.is_zero() for v in rest):
                    excluded[(base, side)] += 1
                    continue
                if any((v > 0) != (wed > 0) for v in rest):
                    excluded[(base, side)] += 1
                    continue
                ratio = wed / decimal_median(rest)
                ratios[(base, side)].append(ratio)
                if wednesdays[0] <= rules.assumed_period_end:
                    early[(base, side)].append(ratio)

    band = rules.ratio_band
    verdicts: list[RatioVerdict] = []
    for base in rules.symbols:
        for side in SIDES:
            sample = ratios.get((base, side), [])
            early_sample = early.get((base, side), [])
            median = decimal_median(sample) if sample else None
            if band is None:
                verdict = "BAND_UNSET"
            elif median is None:
                verdict = "UNDETERMINED"
            elif band.low <= median <= band.high:
                verdict = "PASS"
            else:
                verdict = "MISMATCH"
            verdicts.append(
                RatioVerdict(
                    symbol=base,
                    side=side,
                    weeks_used=len(sample),
                    weeks_excluded=excluded.get((base, side), 0),
                    median=median,
                    early_weeks_used=len(early_sample),
                    early_median=decimal_median(early_sample) if early_sample else None,
                    verdict=verdict,
                )
            )
    mismatch = any(v.verdict in ("MISMATCH", "UNDETERMINED") for v in verdicts)
    if measure_only:
        verdict_all = "MEASURED"
        failed_checks: tuple[int, ...] = ()
    elif band is None or mismatch:
        verdict_all = "MISMATCH"
        failed_checks = (8,)
    else:
        verdict_all = "PASSED"
        failed_checks = ()

    research = ResearchPart(
        rows=len(parsed.research_rows),
        first_date=_iso(research_first),
        last_date=_iso(research_last),
        period_start=start.isoformat(),
        period_end=period_end.isoformat(),
        trading_day_ends=len(days),
        before_period_rows=before_period,
        other_symbol_rows=other_rows,
        check1_problems=(),
        check3_duplicates=(),
        check10_missing=(),
        check4=dated(c4),
        check5_rows=len(unused_keys),
        check5_dates=tuple(unused_dates),
        check6=dated(c6),
        check7_status="LIMITS_UNSET" if limits is None else "EVALUATED",
        check7=dated(c7) if limits is not None else (),
        check8_status="BAND_UNSET" if band is None else "EVALUATED",
        check8=tuple(verdicts),
        check9=tuple(
            DatedCount(base, None, len(c9.get(base, [])), tuple(c9.get(base, [])))
            for base in rules.symbols
        ),
    )
    measurements = Measurements(
        ratios={k: tuple(v) for k, v in ratios.items()},
        early_ratios={k: tuple(v) for k, v in early.items()},
        weeks_excluded=dict(excluded),
        abs_values={k: tuple(v) for k, v in abs_values.items()},
    )
    return CheckRun(
        report=report(verdict_all, failed_checks, research, sealed, ()),
        rows=tuple(rows) if verdict_all == "PASSED" else (),
        measurements=measurements,
    )
