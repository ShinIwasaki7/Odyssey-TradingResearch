"""検査の報告の形と書き出し（D29 §3.3・§3.8.5、仮置き 38【決定】）。

**値を受け取らない形**（D29 §3.8.5）: 報告の型は、件数・日付・通貨ペア・向き・比・合否だけを持つ。
値（スワップの値の十進数）を持つ欄は無く、書き出しの関数（`report_json_bytes`・`report_html`）
は `CheckReport` だけを受け取る。封印の部分（2024-01-01 以後）は、行の数・日付の範囲・ハッシュ・合否
だけを持つ（`SealedPart`）。

`check_report.json` は版管理し（仮置き 38【決定】）、`check_report.html` は版管理の外で人間がブラウ
ザで見る。どちらも同じ中身で、時刻を含まない（同じ入力なら同じバイト列）。
"""

from __future__ import annotations

import html
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final

from odyssey_fx.common.money import kernel_context
from tools.ops.swap_ingest.source import LineProblem

__all__ = [
    "REPORT_SCHEMA",
    "CheckReport",
    "DatedCount",
    "RatioVerdict",
    "ResearchPart",
    "SealedPart",
    "ratio_text",
    "report_html",
    "report_json_bytes",
    "report_payload",
]

REPORT_SCHEMA: Final = "odyssey.swap_check_report.v1"
_RATIO_PLACES: Final = Decimal("0.0001")


def ratio_text(ratio: Decimal | None) -> str | None:
    """比の表示（小数 4 桁に丸めた文字列）。判定は丸める前の値で行う。"""
    if ratio is None:
        return None
    return str(ratio.quantize(_RATIO_PLACES, context=kernel_context()))


@dataclass(frozen=True, slots=True)
class DatedCount:
    """通貨ペア（と向き）ごとの件数と該当の日付。値は持たない。"""

    symbol: str
    side: str | None
    count: int
    dates: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RatioVerdict:
    """検査 8 の通貨ペア × 向きごとの結果（仮置き 40【決定】）。比は値から作った数で、
    値そのものではない。

    `verdict` は `PASS`（幅の中）・`MISMATCH`（幅の外）・`UNDETERMINED`（使える週が無い）
    ・`BAND_UNSET`（幅が未設定。「測るだけ」の回）。2019-04-01〜2020-05-01 の週は `early_*` に別に
    出す（判定は全体で行う）。
    """

    symbol: str
    side: str
    weeks_used: int
    weeks_excluded: int
    median: Decimal | None
    early_weeks_used: int
    early_median: Decimal | None
    verdict: str


@dataclass(frozen=True, slots=True)
class ResearchPart:
    """研究の期間の部分（2023-12-31 以前）の報告。"""

    rows: int
    first_date: str | None
    last_date: str | None
    period_start: str
    period_end: str | None
    trading_day_ends: int
    before_period_rows: int
    other_symbol_rows: int
    check1_problems: tuple[LineProblem, ...]
    check3_duplicates: tuple[tuple[str, str], ...]
    check10_missing: tuple[str, ...]
    check4: tuple[DatedCount, ...]
    check5_rows: int
    check5_dates: tuple[str, ...]
    check6: tuple[DatedCount, ...]
    check7_status: str
    check7: tuple[DatedCount, ...]
    check8_status: str
    check8: tuple[RatioVerdict, ...]
    check9: tuple[DatedCount, ...]


@dataclass(frozen=True, slots=True)
class SealedPart:
    """封印の部分（2024-01-01 以後）の報告。行の数・日付の範囲・ハッシュ・合否だけ（ADR-0046
    第 2 項の 2）。

    合否は値の列を使わない検査（見出し・日付の書式・列の数＝検査 1、重なり＝検査 3、ペアの有無＝検
    査 10）だけ（D29 §3.8.5）。`PASS`・`FAIL`・`NOT_APPLICABLE`（封印の部分の行が無い）。
    """

    rows: int
    first_date: str | None
    last_date: str | None
    sha256: str
    check1: str
    check3: str
    check10: str
    ingestion: str


@dataclass(frozen=True, slots=True)
class CheckReport:
    """検査の報告の全体。`verdict` は `PASSED`・`FAILED`（検査 1〜3・10）・`MISMATCH`（検査 8）・
    `MEASURED`（「測るだけ」の回）。"""

    source_sha256: str
    fetch_date: str
    rules_id: str
    rules_version: int
    calendar: str
    verdict: str
    failed_checks: tuple[int, ...]
    encoding_ok: bool
    header_ok: bool
    unclassified_problem_count: int
    check2_unmapped: tuple[str, ...]
    research: ResearchPart
    sealed: SealedPart


def _dated(items: tuple[DatedCount, ...]) -> list[dict[str, Any]]:
    return [
        {"symbol": i.symbol, "side": i.side, "count": i.count, "dates": list(i.dates)}
        for i in items
    ]


def report_payload(report: CheckReport) -> dict[str, Any]:
    """報告の JSON の中身（値を含まない）。"""
    r = report.research
    s = report.sealed
    return {
        "schema": REPORT_SCHEMA,
        "source_sha256": report.source_sha256,
        "fetch_date": report.fetch_date,
        "rules": {"id": report.rules_id, "version": report.rules_version},
        "calendar": report.calendar,
        "verdict": report.verdict,
        "failed_checks": list(report.failed_checks),
        "check1_file": {
            "encoding_ok": report.encoding_ok,
            "header_ok": report.header_ok,
            "unclassified_rows_with_problems": report.unclassified_problem_count,
        },
        "check2_unmapped_symbols": list(report.check2_unmapped),
        "research_part": {
            "rows": r.rows,
            "first_date": r.first_date,
            "last_date": r.last_date,
            "period_start": r.period_start,
            "period_end": r.period_end,
            "trading_day_ends": r.trading_day_ends,
            "rows_before_period": r.before_period_rows,
            "rows_of_other_symbols": r.other_symbol_rows,
            "check1_problems": [{"line": p.line, "kind": p.kind} for p in r.check1_problems],
            "check3_duplicates": [{"date": d, "csv_symbol": sym} for d, sym in r.check3_duplicates],
            "check10_missing_symbols": list(r.check10_missing),
            "check4_missing_rows_zero_filled": _dated(r.check4),
            "check5_unused_rows": {"rows": r.check5_rows, "dates": list(r.check5_dates)},
            "check6_zero_values_zero_filled": _dated(r.check6),
            "check7_magnitude_warnings": {"status": r.check7_status, "items": _dated(r.check7)},
            "check8_wednesday_ratio": {
                "status": r.check8_status,
                "items": [
                    {
                        "symbol": v.symbol,
                        "side": v.side,
                        "weeks_used": v.weeks_used,
                        "weeks_excluded": v.weeks_excluded,
                        "median_ratio": ratio_text(v.median),
                        "early_segment_weeks_used": v.early_weeks_used,
                        "early_segment_median_ratio": ratio_text(v.early_median),
                        "verdict": v.verdict,
                    }
                    for v in r.check8
                ],
            },
            "check9_both_positive_warnings": _dated(r.check9),
        },
        "sealed_part": {
            "rows": s.rows,
            "first_date": s.first_date,
            "last_date": s.last_date,
            "sha256": s.sha256,
            "check1": s.check1,
            "check3": s.check3,
            "check10": s.check10,
            "ingestion": s.ingestion,
        },
    }


def report_json_bytes(report: CheckReport) -> bytes:
    """`check_report.json` のバイト列（キーの順を整え、時刻を含まない）。"""
    text = json.dumps(report_payload(report), ensure_ascii=False, indent=2, sort_keys=True)
    return (text + "\n").encode("utf-8")


def _html_value(value: Any) -> str:
    if isinstance(value, dict):
        rows = "".join(
            f"<tr><th>{html.escape(str(k))}</th><td>{_html_value(v)}</td></tr>"
            for k, v in sorted(value.items())
        )
        return f"<table>{rows}</table>"
    if isinstance(value, list):
        if not value:
            return "（なし）"
        return "<ol>" + "".join(f"<li>{_html_value(v)}</li>" for v in value) + "</ol>"
    if value is None:
        return "—"
    return html.escape(str(value))


_STYLE: Final = (
    "body{font-family:sans-serif;margin:16px;background:#fff;color:#111}"
    "table{border-collapse:collapse;margin:4px 0}th,td{border:1px solid #bbb;padding:2px 6px;"
    "vertical-align:top;text-align:left}th{background:#f2f2f2}"
    "@media (prefers-color-scheme: dark){body{background:#111;color:#eee}th{background:#333}}"
)


def report_html(report: CheckReport, *, title: str = "スワップの取り込みの検査の報告") -> str:
    """`check_report.html`（版管理の外。中身は JSON と同じ）。"""
    payload = report_payload(report)
    return (
        "<!doctype html><html lang='ja'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{html.escape(title)}</title><style>{_STYLE}</style></head><body>"
        f"<h1>{html.escape(title)}</h1>"
        "<p>値（スワップの値）はこの報告に含まれない。"
        "封印の部分（2024-01-01 以後）は、行の数・日付の範囲・ハッシュ・合否だけ。</p>"
        f"{_html_value(payload)}</body></html>\n"
    )
