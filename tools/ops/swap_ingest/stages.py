"""3 つの段（受け取り・取り込み・承認）の本体（D29 §3.8.3、仮置き 34〜39・42〜45【決定】）。

どの段も業者のサイトに接続しない。標準出力（`out`）に出すのは、段の結果・件数・日付の範囲・合否・識
別子・パスだけで、値は出さない（D29 §3.8.5）。封印の部分（2024-01-01 以後）は行の数・日付の範囲・ハ
ッシュ・合否だけ。

終了コード: 0 = 成功、1 = 検査で止まった・承認を拒んだ（報告を書いた）、2 = 入力・ツールの誤り（何も
書かない）。
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from odyssey_fx.app.config.calendars import load_calendar
from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.marketdata.adapters.swap_table_store import sealed_partition_problems
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.swap_table import (
    EARLY_PERIOD_UNSELECTED,
    SEALED_NOT_INGESTED,
    identity_material,
    period_table,
    table_csv_bytes,
    version_id,
)

# ハッシュと時刻の補助は `tools/ops/swap_discrepancy/helpers.py` に寄せた（D35 の PR 3-4）。
# 元の名前を別名で残す。
from tools.ops.swap_discrepancy.helpers import sha256_hex as _sha256
from tools.ops.swap_discrepancy.helpers import utc_text as _utc_text
from tools.ops.swap_ingest.checks import CheckRun, run_checks, trading_dates
from tools.ops.swap_ingest.measure import measure_html
from tools.ops.swap_ingest.report import CheckReport, report_html, report_json_bytes
from tools.ops.swap_ingest.rules import Rules, load_rules
from tools.ops.swap_ingest.source import ParsedSource, parse_source
from tools.ops.swap_ingest.store import Layout, json_bytes, publish_dir, write_atomic, write_once

__all__ = ["approve", "ingest", "receive"]

Out = Callable[[str], None]

FETCH_MANIFEST_SCHEMA = "odyssey.swap_fetch.manifest.v1"
VERSION_MANIFEST_SCHEMA = "odyssey.swap_table.manifest.v1"
_JST = ZoneInfo("Asia/Tokyo")
_VERSION_ID = re.compile(r"[0-9a-f]{64}")
_FETCH_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _part(count: int, dates: list[date]) -> dict[str, Any]:
    return {
        "rows": count,
        "first_date": min(dates).isoformat() if dates else None,
        "last_date": max(dates).isoformat() if dates else None,
    }


def _row_parts(parsed: ParsedSource) -> dict[str, Any]:
    research_dates = [r.trade_date for r in parsed.research_rows]
    sealed_dates = [r.trade_date for r in parsed.sealed_rows]
    research_count = len(parsed.research_rows) + len(parsed.research_problems)
    sealed_count = len(parsed.sealed_rows) + parsed.sealed_problem_count
    return {
        "total": _part(
            research_count + sealed_count + parsed.unclassified_problem_count,
            research_dates + sealed_dates,
        ),
        "through_2023_12_31": _part(research_count, research_dates),
        "from_2024_01_01": _part(sealed_count, sealed_dates),
        "rows_with_unreadable_date": parsed.unclassified_problem_count,
    }


def _print_parts(out: Out, parts: dict[str, Any]) -> None:
    for key in ("total", "through_2023_12_31", "from_2024_01_01"):
        p = parts[key]
        out(f"  {key}: 行 {p['rows']}、日付 {p['first_date']}〜{p['last_date']}")
    if parts["rows_with_unreadable_date"]:
        out(f"  日付が読めない行: {parts['rows_with_unreadable_date']}")


def receive(
    layout: Layout,
    rules_path: Path,
    *,
    file: Path,
    saved_at: str,
    url: str,
    now: datetime,
    out: Out,
) -> int:
    """段 1: 人間が保存したファイルを保存先へ写し、取得の記録の写しを書く（仮置き 35〜37【決定】）
    。"""
    rules = load_rules(rules_path)
    try:
        saved = datetime.fromisoformat(saved_at)
    except ValueError:
        out("--saved-at は時差つきの ISO 8601（例: 2026-12-01T09:30:00+09:00）で渡すこと")
        return 2
    if saved.tzinfo is None:
        out("--saved-at に時差が無い（例: 2026-12-01T09:30:00+09:00）")
        return 2
    if not url.strip():
        out("--url が空")
        return 2
    if not file.is_file():
        out(f"ファイルが無い: {file}")
        return 2
    try:
        data = file.read_bytes()
        mtime = datetime.fromtimestamp(file.stat().st_mtime, tz=UTC)
    except OSError as exc:
        out(f"ファイルが読めない: {file}（{exc.strerror}）")
        return 2
    parsed = parse_source(data)
    if not parsed.encoding_ok:
        out("ファイルが UTF-8 として読めない。何も書いていない")
        return 2
    if not parsed.header_ok:
        out("見出しの行が 'TradeDate,Symbol,SwapLong,SwapShort' でない。何も書いていない")
        return 2

    fetch_date = saved.astimezone(_JST).date().isoformat()
    digest = _sha256(data)
    raw = layout.raw_copy(fetch_date)
    manifest_path = layout.fetch_manifest(fetch_date)
    raw_exists = raw.exists()
    if raw_exists and _sha256(raw.read_bytes()) != digest:
        out(
            f"取得日 {fetch_date} の保存先に中身の違うファイルが既にある: {layout.relative(raw)}。"
            "何も書いていない（扱いは人間に問う。仮置き 36）"
        )
        return 2
    manifest_exists = manifest_path.exists()
    if manifest_exists:
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        if existing.get("sha256") != digest:
            where = layout.relative(manifest_path)
            out(f"取得の記録の写しのハッシュが違う: {where}。何も書いていない")
            return 2

    parts = _row_parts(parsed)
    symbols = sorted(
        {r.symbol for r in parsed.research_rows} | {r.symbol for r in parsed.sealed_rows}
    )
    manifest = {
        "schema": FETCH_MANIFEST_SCHEMA,
        "fetch_date": fetch_date,
        "source": {
            "url": url,
            "url_note": "文字列として記録しただけで、ツールは接続していない（D29 §3.2）",
            "original_file_name": file.name,
            "saved_at": {"value": saved.isoformat(), "kind": "HUMAN_DECLARED"},
            "file_mtime_utc": _utc_text(mtime),
            "received_at_utc": _utc_text(now),
        },
        "raw_copy": layout.relative(raw),
        "sha256": digest,
        "bytes": len(data),
        "rows": parts,
        "symbols": symbols,
        "site_terms": dict(rules.site_terms),
    }
    if not raw_exists:
        write_atomic(raw, data)
    if not manifest_exists:
        write_atomic(manifest_path, json_bytes(manifest))
    state = "受け取り済み（何も書いていない）" if raw_exists and manifest_exists else "受け取った"
    out(f"{state}: 取得日 {fetch_date}")
    out(f"  SHA-256 {digest}、{len(data)} バイト")
    _print_parts(out, parts)
    out(f"  通貨ペアの綴り: {len(symbols)} 種類（一覧は {layout.relative(manifest_path)}）")
    out(f"  写し: {layout.relative(raw)}")
    return 0


def _print_report(out: Out, report: CheckReport) -> None:
    r = report.research
    s = report.sealed
    out(f"  判定: {report.verdict}（止めた検査: {list(report.failed_checks) or 'なし'}）")
    out(
        f"  研究の期間の部分: 行 {r.rows}、日付 {r.first_date}〜{r.last_date}、"
        f"期間 {r.period_start}〜{r.period_end}、取引日の終わり {r.trading_day_ends}"
    )
    if r.check4 or r.check6:
        out(
            f"    検査 4（行が無く 0 で埋めた）{sum(c.count for c in r.check4)}、"
            f"検査 5（使わない行）{r.check5_rows}、"
            f"検査 6（0 の値を 0 で埋めた）{sum(c.count for c in r.check6)}、"
            f"検査 7（{r.check7_status}）{sum(c.count for c in r.check7)}、"
            f"検査 9 {sum(c.count for c in r.check9)}"
        )
    for v in r.check8:
        if v.verdict != "PASS":
            out(f"    検査 8 {v.symbol} {v.side}: {v.verdict}（使った週 {v.weeks_used}）")
    out(
        f"  封印の部分: 行 {s.rows}、日付 {s.first_date}〜{s.last_date}、SHA-256 {s.sha256}、"
        f"検査 1 {s.check1}・検査 3 {s.check3}・検査 10 {s.check10}、取り込み {s.ingestion}"
    )


def _write_report(directory: Path, report: CheckReport) -> None:
    """止まった回の報告を書く。同じ原ファイルと規則の組で前に書いた報告は上書きしない。"""
    json_body = report_json_bytes(report)
    html_body = report_html(report).encode("utf-8")
    for name, body in (("check_report.json", json_body), ("check_report.html", html_body)):
        target = directory / name
        if target.exists() and target.read_bytes() != body:
            raise FileExistsError(str(target))
    write_once(directory / "check_report.json", json_body)
    write_once(directory / "check_report.html", html_body)


def _rules_key(rules_path: Path, calendar_path: Path) -> str:
    """規則の組の鍵（規則のファイルと取引カレンダーのファイルの中身の SHA-256）。"""
    return _sha256(rules_path.read_bytes() + b"\0" + calendar_path.read_bytes())


def _load_source(layout: Layout, fetch_date: str, out: Out) -> tuple[bytes, str] | None:
    if not _FETCH_DATE.fullmatch(fetch_date):
        out("--fetch-date は YYYY-MM-DD で渡すこと")
        return None
    manifest_path = layout.fetch_manifest(fetch_date)
    raw = layout.raw_copy(fetch_date)
    if not manifest_path.is_file() or not raw.is_file():
        out(f"取得日 {fetch_date} の受け取りの記録か写しが無い（先に receive を実行する）")
        return None
    recorded = json.loads(manifest_path.read_text(encoding="utf-8")).get("sha256")
    data = raw.read_bytes()
    digest = _sha256(data)
    if recorded != digest:
        out(f"写しのハッシュが取得の記録の写しと合わない: {layout.relative(raw)}")
        return None
    return data, digest


def ingest(
    layout: Layout,
    rules_path: Path,
    *,
    fetch_date: str,
    measure_only: bool,
    out: Out,
) -> int:
    """段 2（検査 → 確定・未承認）と段 2'（測るだけ）。"""
    rules = load_rules(rules_path)
    unset = rules.unset_items(measure_only=measure_only)
    if unset:
        what = "「測るだけ」の回" if measure_only else "値の版を作る取り込み"
        out(
            f"取り込みの規則に未設定の項目がある: {', '.join(unset)}。{what}は実行しない。"
            "何も書いていない（D29 §3.8.6）"
        )
        return 2
    assert rules.symbol_map is not None  # noqa: S101 - unset_items で確かめた
    calendar_path = layout.repo / rules.calendar
    try:
        calendar = load_calendar(calendar_path)
    except ConfigError as exc:
        out(f"取引カレンダーが読めない: {exc}")
        return 2
    loaded = _load_source(layout, fetch_date, out)
    if loaded is None:
        return 2
    data, digest = loaded
    run: CheckRun = run_checks(
        parse_source(data),
        rules,
        rules.symbol_map,
        source_sha256=digest,
        fetch_date=fetch_date,
        calendar_label=f"{calendar.id}@v{calendar.version}",
        dates_for=lambda first, last: trading_dates(calendar, first, last),
        measure_only=measure_only,
    )
    report = run.report
    rules_key = _rules_key(rules_path, calendar_path)
    if report.verdict in ("FAILED", "MISMATCH"):
        directory = layout.failed_dir(digest, rules_key)
        try:
            _write_report(directory, report)
        except FileExistsError as exc:
            out(
                f"前に書いた検査の報告と中身が違う: {layout.relative(Path(str(exc)))}。上書きしない"
            )
            return 2
        out(f"値の版を作らずに止めた: {layout.relative(directory)} に検査の報告を書いた")
        _print_report(out, report)
        return 1
    if measure_only:
        assert run.measurements is not None  # noqa: S101 - 検査 1〜3・10 を通った
        directory = layout.measure_dir(digest, rules_key)
        page = measure_html(report, run.measurements, rules.symbols)
        try:
            write_once(directory / "measure.html", page.encode("utf-8"))
        except FileExistsError as exc:
            out(f"前に書いたページと中身が違う: {layout.relative(Path(str(exc)))}。上書きしない")
            return 2
        page_path = layout.relative(directory / "measure.html")
        out(f"測るだけの回: 値の版は作っていない。{page_path} を書いた")
        out("  （このページは値の絶対値の散らばりを含む。人間がブラウザで見る。")
        out("   エージェントは開かない）")
        _print_report(out, report)
        return 0
    return _publish(layout, rules, rules.symbol_map, run, digest, fetch_date, calendar, out)


def _publish(
    layout: Layout,
    rules: Rules,
    symbol_map: Mapping[str, str],
    run: CheckRun,
    digest: str,
    fetch_date: str,
    calendar: TradingCalendar,
    out: Out,
) -> int:
    periods = period_table(rules.public_period_start, rules.assumed_period_end)
    identity = identity_material(
        run.rows,
        source_sha256=digest,
        rules_id=rules.rules_id,
        rules_version=rules.version,
        calendar_id=calendar.id,
        calendar_version=calendar.version,
        symbol_map=symbol_map,
        periods=periods,
        early_period_method=EARLY_PERIOD_UNSELECTED,
        sealed_status=SEALED_NOT_INGESTED,
    )
    vid = version_id(identity)
    final = layout.version_dir(vid)
    if final.exists():
        out(f"同じ識別子の値の版が既にある: {layout.relative(final)}。何も書いていない")
        return 2
    table = table_csv_bytes(run.rows)
    report_bytes = report_json_bytes(run.report)
    dates = sorted({r.trade_date for r in run.rows})
    zero_counts: dict[str, dict[str, dict[str, int]]] = {"check4": {}, "check6": {}}
    for key, items in (
        ("check4", run.report.research.check4),
        ("check6", run.report.research.check6),
    ):
        for item in items:
            zero_counts[key].setdefault(item.symbol, {})[str(item.side)] = item.count
    sealed = run.report.sealed
    manifest = {
        "schema": VERSION_MANIFEST_SCHEMA,
        "id": vid,
        "identity": identity,
        "research_part_digest": identity["research_part_digest"],
        "source": {
            "fetch_date": fetch_date,
            "sha256": digest,
            "fetch_manifest": layout.relative(layout.fetch_manifest(fetch_date)),
        },
        "table": {
            "file": "table.csv",
            "sha256": _sha256(table),
            "rows": len(run.rows),
            "first_date": dates[0].isoformat() if dates else None,
            "last_date": dates[-1].isoformat() if dates else None,
        },
        "zero_filled_counts": zero_counts,
        "period_table": periods,
        "early_period_method": EARLY_PERIOD_UNSELECTED,
        "sealed_part": {
            "status": SEALED_NOT_INGESTED,
            "rows": sealed.rows,
            "first_date": sealed.first_date,
            "last_date": sealed.last_date,
            "sha256": sealed.sha256,
        },
        "check_report": {"file": "check_report.json", "sha256": _sha256(report_bytes)},
        "approval": None,
    }
    staging = layout.tables() / f".staging-{vid}-{os.getpid()}"
    staging.mkdir(parents=True, exist_ok=False)
    write_atomic(staging / "table.csv", table)
    write_atomic(staging / "check_report.json", report_bytes)
    write_atomic(staging / "check_report.html", report_html(run.report).encode("utf-8"))
    write_atomic(staging / "manifest.json", json_bytes(manifest))
    try:
        publish_dir(staging, final)
    except FileExistsError:
        out(f"同じ識別子の値の版が既にある: {layout.relative(final)}。何も書いていない")
        return 2
    out(f"値の版を作った（確定・未承認）: {vid}")
    out(f"  保存先: {layout.relative(final)}")
    out(f"  研究の期間の部分のダイジェスト: {identity['research_part_digest']}")
    _print_report(out, run.report)
    return 0


def approve(
    layout: Layout,
    *,
    version: str,
    by: str,
    comment: str | None,
    now: datetime,
    out: Out,
) -> int:
    """段 3: 人間の承認の発言の後に 1 回だけ実行する（仮置き 42【決定】）。識別子は変わらない。"""
    if not _VERSION_ID.fullmatch(version):
        out("--id は値の版の識別子（16 進 64 文字）で渡すこと")
        return 2
    if not by.strip():
        out("--by（承認した人の名前）が空")
        return 2
    directory = layout.version_dir(version)
    manifest_path = directory / "manifest.json"
    if not manifest_path.is_file():
        out(f"値の版が無い: {layout.relative(directory)}")
        return 2
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("id") != version or version_id(manifest.get("identity", {})) != version:
        out("manifest の識別子が、識別の材料から計算し直した値と合わない。承認しない")
        return 1
    for key in ("check_report", "table"):
        entry = manifest.get(key)
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("file"), str)
            or not isinstance(entry.get("sha256"), str)
        ):
            out(f"manifest に {key} のファイル名とダイジェストの記録が無い。承認しない")
            return 1
        target = directory / entry["file"]
        if not target.is_file() or _sha256(target.read_bytes()) != entry["sha256"]:
            out(f"{entry['file']} のダイジェストが manifest と合わない。承認しない")
            return 1
    # 封印の部分（後継の版。D29 §3.9.5）: `sealed/` のファイルのハッシュを識別の材料の記録と照らす
    # （ファイルの中身を解釈しない）。未取り込みの版は `sealed/` を持たない。
    problem = sealed_partition_problems(directory, manifest["identity"].get("sealed_part"))
    if problem is not None:
        out(f"封印の部分のファイルが記録と合わない: {problem}。承認しない")
        return 1
    if manifest.get("approval") is not None:
        out("この値の版は承認済み。承認は 1 回だけ")
        return 1
    manifest["approval"] = {"by": by, "at_utc": _utc_text(now), "comment": comment}
    write_atomic(manifest_path, json_bytes(manifest))
    out(f"承認した: {version}（承認者 {by}）。識別子は変わらない")
    return 0
