"""4 つの段（BIS の取得・くりっく 365 の受け取り・検査・測定）の本体（D29 §6.3.3〜§6.3.6）。

標準出力（`out`）に出すのは、段の結果・件数・日付の範囲・合否・識別子・パス・列名・商品名だけで、値
（金利・スワップ・価格・差）は出さない。2024-01-01 以後の行は、件数だけ（仮置き 61【決定】）。

終了コード: 0 = 成功、1 = 検査で止まった（人間に問う。受け取り・検査の段は何も書かない）、2 = 入力・
ツールの誤り（何も書かない・何も送らない）。

BIS へ接続するのは `fetch_bis` に渡す `transport` だけ（既定はコマンドの入口が
`fetch.https_get` を渡す）。ほかの段は接続しない（テスト U3）。
"""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo

from odyssey_fx.app.config.calendars import load_calendar
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.adapters.swap_table_store import load_swap_table
from odyssey_fx.marketdata.domain.calendar import TradingCalendar, trading_day_ends
from odyssey_fx.marketdata.domain.swap_table import SwapTable, SwapTableRef
from tools.ops.swap_discrepancy.compute import RateSeries, measure
from tools.ops.swap_discrepancy.config import REQUEST_END_LIMIT, Config

# ハッシュと時刻の補助は `tools/ops/swap_discrepancy/helpers.py` に寄せた（D35 の PR 3-4）。
# 元の名前を別名で残す。
from tools.ops.swap_discrepancy.helpers import sha256_hex as _sha256
from tools.ops.swap_discrepancy.helpers import utc_text as _utc_text
from tools.ops.swap_discrepancy.report import report_html, report_json_bytes, report_payload
from tools.ops.swap_discrepancy.sources import HttpResult, TfxFile, read_tfx, split_bis
from tools.ops.swap_discrepancy.store import Layout
from tools.ops.swap_ingest.store import json_bytes, write_atomic, write_once

__all__ = [
    "SHAPES_SHOWN",
    "SHAPE_MAX_CHARS",
    "UNREADABLE_ROWS_SHOWN",
    "PricesFor",
    "Transport",
    "Unreadable",
    "bis_url",
    "check",
    "fetch_bis",
    "load_input",
    "measure_stage",
    "receive_tfx",
    "snapshot_prices_for",
    "tfx_value",
    "trading_day_end_times",
    "unreadable_lines",
    "value_shape",
]

Out = Callable[[str], None]
#: 1 本の GET（URL・見出し・待ち時間の上限）→ 結果。既定は `fetch.https_get`。
Transport = Callable[[str, Mapping[str, str], float], HttpResult]
#: 日替わりの時刻 → （通貨ペア, 日付）ごとの価格 `P`。既定は承認済みの snapshot から読む。
PricesFor = Callable[[Mapping[date, UtcTime]], Mapping[tuple[str, date], Decimal]]

BIS_FETCH_SCHEMA: Final = "odyssey.swap_discrepancy.bis_fetch.v1"
BIS_FAILURE_SCHEMA: Final = "odyssey.swap_discrepancy.bis_fetch_failure.v1"
BIS_ATTEMPT_SCHEMA: Final = "odyssey.swap_discrepancy.bis_fetch_attempt.v1"
TFX_RECEIVE_SCHEMA: Final = "odyssey.swap_discrepancy.tfx_receive.v1"
INPUT_SCHEMA: Final = "odyssey.swap_discrepancy.input.v1"
MEASURE_SCHEMA: Final = "odyssey.swap_discrepancy.measure.v1"
USER_AGENT: Final = "odyssey-swap-discrepancy-tool/1"

_JST: Final = ZoneInfo("Asia/Tokyo")
_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_FETCH_DATE: Final = re.compile(r"\d{4}-\d{2}-\d{2}")
#: 十進数として読む値の形。数字は半角の 0〜9 だけ（全角の数字などは読まない。PR の仮置き）。
_DECIMAL_TEXT: Final = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")
#: くりっく 365 の値の桁区切りの正しい形: 1〜3 桁 +（コンマ + 3 桁）のくり返し、符号と小数部分も
#: 許す（人間の答えの記録の第75節）。コンマは半角だけ。
_GROUPED_TEXT: Final = re.compile(r"[+-]?[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]*)?")
_MISSING_VALUES: Final = frozenset({"", "NaN", "nan", "NA"})
_BOM: Final = b"\xef\xbb\xbf"
#: 読めない値の「形」の最大の長さ（字。超えた分は切る）と、画面に出す行・形の種類の上限
#: （人間の答えの記録の第73節）。
SHAPE_MAX_CHARS: Final = 20
UNREADABLE_ROWS_SHOWN: Final = 50
SHAPES_SHOWN: Final = 20


def _iso(day: date | None) -> str | None:
    return None if day is None else day.isoformat()


# --- 段 1: BIS の取得 ---------------------------------------------------------------------------


def bis_url(config: Config) -> str:
    """BIS への要求の URL（要求 1 本。人間の答えの記録の第57節の A2 の形。終わりの日はコードの定数で
    上限）。"""
    end = min(config.input_end, REQUEST_END_LIMIT)
    query = (
        f"startPeriod={config.input_start.isoformat()}&endPeriod={end.isoformat()}"
        f"&format={config.bis.response_format}"
    )
    return f"{config.bis.url_base}{config.bis.key}?{query}"


def _existing_bis_records(layout: Layout) -> list[Path]:
    root = layout.repo / "docs" / "data"
    if not root.is_dir():
        return []
    return sorted(
        path
        for path in root.glob("bis_cbpol_fetch_*/*.json")
        if path.name == "manifest.json" or path.name.startswith(("failed_", "attempt_"))
    )


def fetch_bis(
    layout: Layout,
    config: Config,
    *,
    go: str,
    refetch: bool,
    now: datetime,
    transport: Transport,
    out: Out,
) -> int:
    """段 1: BIS に要求を 1 本だけ送り、2024-01-01 以後の行を捨てた原ファイルと取得の記録を書く。"""
    if not go.strip():
        out("--go（人間の go の記録の節）が無い。何も送っていない（D29 仮置き 74）")
        return 2
    if config.input_end > REQUEST_END_LIMIT:  # 読込で止まるが、送る直前にも確かめる
        out(f"要求の終わりの日が {REQUEST_END_LIMIT} より後。何も送っていない")
        return 2
    url = bis_url(config)
    if not url.startswith("https://"):
        out("https 以外の URL は送らない。何も送っていない（D29 仮置き 62）")
        return 2
    existing = _existing_bis_records(layout)
    if existing and not refetch:
        out(
            "BIS の取得の記録が既にある（1 回だけ。D29 §6.3.4）: "
            + "、".join(layout.relative(p) for p in existing)
            + "。何も送っていない。取り直しは人間の新しい go の下で --refetch を付ける"
        )
        return 2
    fetch_date = now.astimezone(_JST).date().isoformat()
    raw = layout.bis_raw(fetch_date)
    record_dir = layout.bis_record_dir(fetch_date)
    manifest_path = record_dir / "manifest.json"
    if raw.exists() or manifest_path.exists():
        out(
            f"取得日 {fetch_date} の保存先に既にファイルがある。"
            "何も送っていない（一度書いたら変えない）"
        )
        return 2

    sent_at = _utc_text(now)
    stamp = f"{now.astimezone(UTC):%Y%m%dT%H%M%SZ}"
    # 送る前に「送ろうとした」記録を書く。送った後に何が起きても（途中の切断・ツールの停止）、
    # この記録が残るので、次の実行は `--refetch`（人間の新しい go）なしでは送らない
    # （1 回だけ。D29 §6.3.4）。
    attempt = {"schema": BIS_ATTEMPT_SCHEMA, "url": url, "sent_at_utc": sent_at, "go": go}
    write_once(record_dir / f"attempt_{stamp}.json", json_bytes(attempt))
    try:
        result = transport(
            url,
            {"User-Agent": USER_AGENT, "Accept": "text/csv"},
            float(config.bis.timeout_seconds),
        )
    except Exception as exc:  # noqa: BLE001 - どの失敗も応答の中身を書かずに記録して止める
        result = HttpResult(status=None, body=None, error=type(exc).__name__)
    base: dict[str, Any] = {
        "url": url,
        "sent_at_utc": sent_at,
        "status": result.status,
        "go": go,
    }
    if result.status != 200 or result.body is None:
        failure = {
            "schema": BIS_FAILURE_SCHEMA,
            **base,
            "error": result.error or "HTTP_STATUS",
            "note": "応答の中身は書いていない。自動の再試行はしない（D29 仮置き 62）",
        }
        path = record_dir / f"failed_{stamp}.json"
        write_once(path, json_bytes(failure))
        out(
            f"BIS の取得に失敗（状態 {result.status}、{failure['error']}）。記録: "
            f"{layout.relative(path)}"
        )
        return 1

    split = split_bis(result.body, config.bis.date_column)
    if not split.encoding_ok or not split.date_column_found:
        failure = {
            "schema": BIS_FAILURE_SCHEMA,
            **base,
            "error": "ENCODING" if not split.encoding_ok else "DATE_COLUMN_NOT_FOUND",
            "response": {"bytes": len(result.body), "sha256": _sha256(result.body)},
            "columns": list(split.columns),
            "note": (
                "見出しの行の列名だけを書いた（値の行は書いていない）。原ファイルは保存していない。"
                "設定の bis.columns.date を直し、取り直しは人間の新しい go の下で（D29 仮置き 62）"
            ),
        }
        path = record_dir / f"failed_{stamp}.json"
        write_once(path, json_bytes(failure))
        out(
            f"BIS の応答の見出しに日付の列 {config.bis.date_column!r} が無い（列: "
            f"{list(split.columns)}）。"
            f"何も保存していない。記録: {layout.relative(path)}"
        )
        return 1

    manifest = {
        "schema": BIS_FETCH_SCHEMA,
        "source": "bis",
        "fetch_date": fetch_date,
        "request": {
            **base,
            "params": {
                "startPeriod": config.input_start.isoformat(),
                "endPeriod": min(config.input_end, REQUEST_END_LIMIT).isoformat(),
                "format": config.bis.response_format,
            },
            "user_agent": USER_AGENT,
        },
        "response": {"bytes": len(result.body), "sha256": _sha256(result.body)},
        "rows": {
            "total": split.rows_total,
            "kept": split.rows_kept,
            "dropped_from_2024_01_01": split.dropped_from_2024,
            "dropped_unreadable_date": split.dropped_unreadable,
            "first_date": _iso(split.first_date),
            "last_date": _iso(split.last_date),
        },
        "out_of_range_rows": split.out_of_range,
        "columns": list(split.columns),
        "encoding": "utf-8",
        "raw_copy": {
            "path": layout.relative(raw),
            "sha256": _sha256(split.kept),
            "bytes": len(split.kept),
        },
        "attribution": config.bis.attribution,
        "terms": dict(config.bis.terms),
        "config": {"id": config.config_id, "version": config.version, "sha256": config.sha256},
    }
    write_once(raw, split.kept)
    write_once(manifest_path, json_bytes(manifest))
    out(f"BIS の取得: 取得日 {fetch_date}、状態 {result.status}、{len(result.body)} バイト")
    out(
        f"  行 {split.rows_total}（残した {split.rows_kept}、捨てた 2024-01-01 以後"
        f" {split.dropped_from_2024}、捨てた日付の読めない行 {split.dropped_unreadable}）、"
        f"日付 {_iso(split.first_date)}〜{_iso(split.last_date)}"
    )
    out(f"  列: {list(split.columns)}")
    out(f"  原ファイル: {layout.relative(raw)}、記録: {layout.relative(manifest_path)}")
    if split.out_of_range:
        out(
            "  要求の外の行があった（捨てて件数だけ記録した）。検査の段は止まる。"
            "人間に扱いを問うこと"
            "（D29 仮置き 61【決定】）"
        )
        return 1
    return 0


# --- 段 2: くりっく 365 の受け取り ---------------------------------------------------------------


def _expected_years(config: Config) -> list[int]:
    return list(range(config.input_start.year, config.input_end.year + 1))


def trading_day_end_times(
    calendar: TradingCalendar, first: date, last: date
) -> dict[date, UtcTime]:
    """`first`〜`last`（両端を含む）の取引日の終わり（ニューヨークの暦の日付 → 時刻）。

    `trading_day_ends`（D07 §5.5。週末と取引日単位の休場は数えない。D29 仮置き 2【決定】）。
    """
    start = UtcTime(datetime(first.year, first.month, first.day, tzinfo=UTC) - timedelta(days=1))
    end = UtcTime(datetime(last.year, last.month, last.day, tzinfo=UTC) + timedelta(days=2))
    ends = trading_day_ends(calendar, Interval(start, end))
    if ends is None:
        raise ValueError("calendar has no single trading-day boundary")
    found: dict[date, UtcTime] = {}
    for moment in ends:
        day = moment.value.astimezone(calendar.tz).date()
        if first <= day <= last:
            found[day] = moment
    return dict(sorted(found.items()))


@dataclass(frozen=True, slots=True)
class _Received:
    name: str
    data: bytes
    mtime: datetime
    parsed: TfxFile


def _masked(field_text: str) -> str:
    """見出しの違いを出すとき、数字を含む欄は伏せる（見出しの位置の行が値の行かもしれないので、
    値・日付を失敗の文に出さない。列名は数字を含まない）。"""
    return "<数字を含む欄>" if any(ch.isdigit() for ch in field_text) else field_text


def _period_shown(period: tuple[date, date]) -> str:
    """失敗の文に出す期間。読めた日付だけから作る（受け取った文字列はそのまま出さない）。"""
    return f"'{period[0]:%Y/%m/%d}～{period[1]:%Y/%m/%d}'"


def _tfx_problems(
    received: Sequence[_Received], config: Config
) -> tuple[list[str], dict[int, int], list[tuple[str, str]]]:
    """受け取りの検査（仮置き 76【決定】）。失敗の説明の並び・ファイルの年・商品名の一覧を返す。"""
    problems: list[str] = []
    years: dict[int, int] = {}  # 渡された順の位置 → 年（同じ名前のファイルでも区別する）
    products = sorted({(row.product, row.product_type) for r in received for row in r.parsed.rows})
    for index, item in enumerate(received):
        parsed = item.parsed
        if parsed.encoding is None:
            problems.append(f"{item.name}: 文字コードが UTF-8 でも Shift_JIS でも読めない")
            continue
        if parsed.preamble_problem == "PREAMBLE_FORM":
            # 前置きの行の中身は出さない（値かもしれない）
            problems.append(
                f"{item.name}: 前置きの行が「期間指定」（1 行目）→「通貨ペア」（2 行目）の 2 行の"
                "形でない（1 行だけ・順が逆を含む。前置きの行の中身は出さない。"
                "人間の答えの記録の第69節）"
            )
            continue
        if parsed.preamble_problem == "PAIRS_FORMAT":
            problems.append(
                f"{item.name}: 2 行目の「通貨ペア」の行の並びが 'AAA/BBB,CCC/DDD,…' の形で読めない"
                "（欄は 2 つであること。読めなかった欄の中身は出さない。人間の答えの記録の第69節）"
            )
            continue
        if parsed.preamble_problem is not None:
            if parsed.period is None:
                # 読めなかった欄は日付と確かめられないので中身を出さない（値かもしれない）
                problems.append(
                    f"{item.name}: 1 行目の「期間指定」の行の期間が 'YYYY/MM/DD～YYYY/MM/DD' の"
                    "形で読めない（欄は 2 つであること。読めなかった欄の中身は出さない。"
                    "人間の答えの記録の第66節）"
                )
            else:
                shown = _period_shown(parsed.period)
                problems.append(
                    f"{item.name}: 1 行目の「期間指定」の期間 {shown} が 1 月 1 日〜12 月 31 日の"
                    " 1 年でない（人間の答えの記録の第66節）"
                )
            continue
        if not parsed.header_ok:
            problems.append(
                f"{item.name}: {parsed.header_line} 行目の見出しが {list(config.tfx.columns)} "
                f"でない（見出し: {[_masked(f) for f in parsed.header]}。前置きの 2 行の後の"
                "未知の行もここで止まる。人間の答えの記録の第66節・第69節）"
            )
            continue
        kinds = Counter(kind for _line, kind in parsed.problems)
        for kind, count in sorted(kinds.items()):
            label = {"COLUMN_COUNT": "欄の数が違う行", "DATE": "取引日が読めない行"}[kind]
            problems.append(f"{item.name}: {label} {count}")
        file_years = {row.trade_date.year for row in parsed.rows}
        if len(file_years) != 1:
            problems.append(
                f"{item.name}: 1 つの暦年の中に収まらない（年の数 {len(file_years)}。2024-01-01 "
                "以後"
                f"の行は捨てた後で数えた）"
            )
            continue
        year = next(iter(file_years))
        if parsed.period is not None and parsed.period[0].year != year:
            shown = _period_shown(parsed.period)
            problems.append(
                f"{item.name}: 1 行目の「期間指定」の期間 {shown} の年と、取引日の年 {year} が"
                "合わない（人間の答えの記録の第66節）"
            )
            continue
        years[index] = year
    expected = _expected_years(config)
    counted = Counter(years.values())
    duplicated = sorted(y for y, n in counted.items() if n > 1)
    if duplicated:
        problems.append(f"年が重なるファイルがある: {duplicated}")
    if len(received) == len(years) and sorted(counted) != expected:
        problems.append(
            f"7 本で {expected[0]}〜{expected[-1]} の各年がそろわない（そろった年: "
            f"{sorted(counted)}）"
        )
    seen = Counter((row.product, row.trade_date) for r in received for row in r.parsed.rows)
    overlaps = sum(1 for n in seen.values() if n > 1)
    if overlaps:
        problems.append(f"同じ商品名と取引日の行が 2 つ以上ある: {overlaps} 組")
    out_of_period = sum(
        1
        for r in received
        for row in r.parsed.rows
        if not config.input_start <= row.trade_date <= config.input_end
    )
    if out_of_period:
        problems.append(f"期間 {config.input_start}〜{config.input_end} の外の行: {out_of_period}")
    product_map = config.tfx.product_map
    if product_map is None:
        problems.append(
            "設定の tfx.product_map（商品名 → 銘柄名）が未設定。下の商品名の一覧を見て書く（D29 "
            "仮置き 76）"
        )
    else:
        unmapped = sorted({p for p, _t in products if p not in product_map})
        if unmapped:
            problems.append(f"対応の表に無い商品名（ラージを含む。D29 仮置き 75）: {unmapped}")
    return problems, years, products


def receive_tfx(
    layout: Layout,
    config: Config,
    *,
    files: Sequence[Path],
    saved_at: str,
    url: str,
    now: datetime,
    out: Out,
) -> int:
    """段 2: 人間が保存した 7 本を 1 回で受け取る。1 本でも検査に通らなければ何も書かない。"""
    try:
        saved = datetime.fromisoformat(saved_at)
    except ValueError:
        out("--saved-at は時差つきの ISO 8601（例: 2026-12-02T09:30:00+09:00）で渡すこと")
        return 2
    if saved.tzinfo is None:
        out("--saved-at に時差が無い（例: 2026-12-02T09:30:00+09:00）")
        return 2
    if not url.strip():
        out("--url が空")
        return 2
    if not files:
        out("--file が無い")
        return 2
    if len({f.resolve() for f in files}) != len(files):
        out("同じファイルが 2 回渡された。何も書いていない")
        return 2
    received: list[_Received] = []
    for file in files:
        if not file.is_file():
            out(f"ファイルが無い: {file}")
            return 2
        try:
            data = file.read_bytes()
            mtime = datetime.fromtimestamp(file.stat().st_mtime, tz=UTC)
        except OSError as exc:
            out(f"ファイルが読めない: {file}（{exc.strerror}）")
            return 2
        received.append(
            _Received(
                name=file.name, data=data, mtime=mtime, parsed=read_tfx(data, config.tfx.columns)
            )
        )

    problems, years, products = _tfx_problems(received, config)
    dropped = sum(r.parsed.dropped_from_2024 for r in received)
    out(f"くりっく 365 の受け取り: {len(received)} 本、捨てた 2024-01-01 以後の行 {dropped}")
    out(f"  商品名の一覧（商品名, 商品タイプ。値ではない）: {products}")
    if problems:
        out(
            "受け取りの検査に通らなかった。何も書いていない（保存し直すか設定を直す。D29 仮置き "
            "76）:"
        )
        for problem in problems:
            out(f"  - {problem}")
        return 1

    fetch_date = saved.astimezone(_JST).date().isoformat()
    record_dir = layout.tfx_record_dir(fetch_date)
    manifest_path = record_dir / "manifest.json"
    planned: list[tuple[Path, bytes]] = [
        (layout.tfx_raw(fetch_date, years[i]), r.parsed.kept) for i, r in enumerate(received)
    ]
    for path, data in planned:
        if path.exists() and path.read_bytes() != data:
            out(f"保存先に中身の違うファイルが既にある: {layout.relative(path)}。何も書いていない")
            return 2

    assert config.tfx.product_map is not None  # noqa: S101 - 未設定は _tfx_problems が問題に挙げ、上で返す
    product_map = config.tfx.product_map
    calendar = load_calendar(layout.repo / config.calendar)
    trading_days = set(trading_day_end_times(calendar, config.input_start, config.input_end))
    present: dict[str, set[date]] = defaultdict(set)
    for r in received:
        for row in r.parsed.rows:
            present[product_map[row.product]].add(row.trade_date)
    missing_days = {s: len(trading_days - present[s]) for s in config.symbols}
    off_calendar = {s: len(present[s] - trading_days) for s in config.symbols}

    manifest: dict[str, Any] = {
        "schema": TFX_RECEIVE_SCHEMA,
        "source": "tfx",
        "fetch_date": fetch_date,
        "saved": {
            "url": url,
            "url_note": "文字列として記録しただけで、ツールは接続していない（D29 §6.3.3、"
            "人間の答えの記録の第58節）",
            "saved_at": {"value": saved.isoformat(), "kind": "HUMAN_DECLARED"},
            "received_at_utc": _utc_text(now),
        },
        "files": [
            {
                "original_file_name": r.name,
                "year": years[i],
                "received": {"sha256": _sha256(r.data), "bytes": len(r.data)},
                "file_mtime_utc": _utc_text(r.mtime),
                "encoding": r.parsed.encoding,
                # 前置きの 2 行目「通貨ペア」の並び（検査には使わず、記録だけ。人間の答えの記録の
                # 第69節。前置きの無いファイルは null）
                "listed_pairs": (
                    None if r.parsed.listed_pairs is None else list(r.parsed.listed_pairs)
                ),
                "rows": {
                    "total": r.parsed.rows_total,
                    "kept": len(r.parsed.rows),
                    "dropped_from_2024_01_01": r.parsed.dropped_from_2024,
                },
                "first_date": _iso(min((row.trade_date for row in r.parsed.rows), default=None)),
                "last_date": _iso(max((row.trade_date for row in r.parsed.rows), default=None)),
                "raw_copy": {
                    "path": layout.relative(path),
                    "sha256": _sha256(data),
                    "bytes": len(data),
                },
            }
            for i in sorted(range(len(received)), key=years.__getitem__)
            for r, (path, data) in [(received[i], planned[i])]
        ],
        "columns": list(config.tfx.columns),
        "products": [
            {"name": name, "type": kind, "symbol": product_map[name]} for name, kind in products
        ],
        "out_of_range_rows": dropped > 0,
        "rows_dropped_from_2024_01_01": dropped,
        # くりっく 365 に行の無い通貨ペア（失敗にせず「C 無し」。仮置き 65【決定】）
        "symbols_without_rows": sorted(s for s in config.symbols if not present[s]),
        "trading_days_without_row": missing_days,
        "rows_on_non_trading_days": off_calendar,
        "attribution": config.tfx.attribution,
        "terms": dict(config.tfx.terms),
        "config": {"id": config.config_id, "version": config.version, "sha256": config.sha256},
    }
    data = json_bytes(manifest)
    if manifest_path.exists():
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        same = [f["raw_copy"]["sha256"] for f in existing.get("files", [])] == [
            f["raw_copy"]["sha256"] for f in manifest["files"]
        ]
        if not same:
            out(
                f"受け取りの記録が既にあり中身が違う: {layout.relative(manifest_path)}。"
                "何も書いていない"
            )
            return 2
        out(f"受け取り済み（何も書いていない）: 取得日 {fetch_date}")
        return 1 if dropped else 0
    for path, raw in planned:
        write_once(path, raw)
    write_atomic(manifest_path, data)
    out(f"受け取った: 取得日 {fetch_date}、記録 {layout.relative(manifest_path)}")
    for entry in manifest["files"]:
        out(
            f"  {entry['year']}: {entry['original_file_name']} → {entry['raw_copy']['path']}"
            f"（行 {entry['rows']['kept']}、{entry['encoding']}）"
        )
    out(f"  行の無い取引日（通貨ペアごと。件数だけ）: {missing_days}")
    if dropped:
        out(
            "  2024-01-01 以後の行があった（捨てて件数だけ記録した）。検査の段は止まる。"
            "人間に扱いを"
            "問うこと（D29 仮置き 61【決定】）"
        )
        return 1
    return 0


# --- 段 3: 取り込みと検査 ------------------------------------------------------------------------


def _read_record(layout: Layout, source: str, fetch_date: str) -> tuple[dict[str, Any], bytes]:
    path = layout.record_dir(source, fetch_date) / "manifest.json"
    data = path.read_bytes()
    payload = json.loads(data.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} が JSON の object でない")
    return payload, data


def value_shape(text: str) -> tuple[str, int]:
    """数値として読めない値の「形」と、元の字数を返す（人間の答えの記録の第73節）。

    数字（`str.isdigit` が真の字。半角の 0〜9・全角の ０〜９ などを含む）をすべて「9」に置き換え、
    それ以外の字はそのまま残す。`SHAPE_MAX_CHARS` 字を超えた分は切る。値そのものは返さない。
    """
    shaped = "".join("9" if ch.isdigit() else ch for ch in text)
    return shaped[:SHAPE_MAX_CHARS], len(shaped)


@dataclass(frozen=True, slots=True)
class Unreadable:
    """数値として読めない値の行の場所と形（値は持たない。標準出力に出すだけで記録には書かない）。"""

    where: str  # くりっく 365 は写しのファイル名（年）、BIS は「BIS」
    key: str  # 通貨ペアか経済
    day: date
    shape: str
    length: int


def unreadable_lines(found: Sequence[Unreadable]) -> list[str]:
    """読めない値の行を標準出力に出す行にする（上限つき。値は出さない）。"""
    if not found:
        return []
    ordered = sorted(found, key=lambda u: (u.where, u.day, u.key))
    lines = [
        f"  数値として読めない値の行: {len(ordered)} 行（場所と「形」だけ。形は数字をすべて 9 に"
        f"置き換えた文字列で、{SHAPE_MAX_CHARS} 字を超えた分は切る。値は出さない。"
        "人間の答えの記録の第73節）"
    ]
    for u in ordered[:UNREADABLE_ROWS_SHOWN]:
        cut = (
            f"（全 {u.length} 字のうち先頭 {SHAPE_MAX_CHARS} 字）"
            if u.length > SHAPE_MAX_CHARS
            else ""
        )
        lines.append(f"    {u.where} {u.key} {u.day.isoformat()} 形 {u.shape!r}{cut}")
    if len(ordered) > UNREADABLE_ROWS_SHOWN:
        lines.append(f"    …ほか {len(ordered) - UNREADABLE_ROWS_SHOWN} 行（出していない）")
    counted = Counter((u.shape, u.length > SHAPE_MAX_CHARS) for u in ordered)
    kinds = sorted(counted.items(), key=lambda item: (-item[1], item[0]))
    shown = ", ".join(
        f"{shape!r}{'（切った）' if cut else ''} {count}"
        for (shape, cut), count in kinds[:SHAPES_SHOWN]
    )
    rest = f"、ほか {len(kinds) - SHAPES_SHOWN} 種類" if len(kinds) > SHAPES_SHOWN else ""
    lines.append(f"  形ごとの行の数（{len(kinds)} 種類）: {shown}{rest}")
    return lines


def _decimal(text: str) -> Decimal | None:
    return Decimal(text) if _DECIMAL_TEXT.fullmatch(text) else None


def tfx_value(text: str) -> tuple[Decimal | None, bool]:
    """くりっく 365 の値を十進数として読む（読めなければ `None`）。2 つ目は桁区切りのコンマを
    取り除いて読んだか（人間の答えの記録の第75節）。

    中の半角の空白は今までどおり取り除く。コンマは「1〜3 桁 +（,3 桁）のくり返し」の正しい形の
    ときだけ取り除き、崩れた形（`1,23`・`12,3456`・`,123` など）は読まない。
    """
    compact = text.replace(" ", "")
    if _GROUPED_TEXT.fullmatch(compact):
        return _decimal(compact.replace(",", "")), True
    return _decimal(compact), False


def _decimal_text(value: Decimal) -> str:
    return "0" if value.is_zero() else format(value.normalize(), "f")


def _check_bis(
    raw: bytes, config: Config, unreadable: list[Unreadable] | None = None
) -> tuple[dict[str, Any], list[tuple[str, str, str]], bool]:
    """BIS の原ファイルの検査（仮置き 65【決定】）。報告・正規化した行・合否を返す。

    `unreadable` を渡すと、数値として読めない値の行の場所と形を足す（報告には入れない）。
    """
    text = raw[len(_BOM) :].decode("utf-8") if raw.startswith(_BOM) else raw.decode("utf-8")
    reader = csv.reader(io.StringIO(text, newline=""))
    header = next(reader, [])
    bis = config.bis
    needed = [bis.date_column, bis.area_column, bis.value_column]
    if bis.unit_column is not None:
        needed.append(bis.unit_column)
    missing_columns = [c for c in needed if c not in header]
    report: dict[str, Any] = {"columns": list(header), "missing_columns": missing_columns}
    if missing_columns:
        return report, [], False
    index = {c: header.index(c) for c in needed}
    areas = set(config.currency_areas.values())
    failures: Counter[str] = Counter()
    missing_values: Counter[str] = Counter()
    seen: set[tuple[str, date]] = set()
    rows: list[tuple[str, str, str]] = []
    for fields in reader:
        if not fields:
            continue
        if len(fields) != len(header):
            failures["COLUMN_COUNT"] += 1
            continue
        try:
            day = date.fromisoformat(fields[index[bis.date_column]].strip())
        except ValueError:
            failures["DATE_FORMAT"] += 1
            continue
        if not config.input_start <= day <= config.input_end:
            failures["OUT_OF_PERIOD"] += 1
            continue
        area = fields[index[bis.area_column]].strip()
        if area not in areas:
            failures["UNKNOWN_AREA"] += 1
            continue
        if (area, day) in seen:
            failures["DUPLICATE"] += 1
            continue
        seen.add((area, day))
        if (
            bis.unit_column is not None
            and fields[index[bis.unit_column]].strip() != bis.unit_expected
        ):
            failures["UNIT"] += 1
            continue
        value_text = fields[index[bis.value_column]].strip()
        if value_text in _MISSING_VALUES:
            missing_values[area] += 1
            continue
        value = _decimal(value_text)
        if value is None:
            failures["VALUE_FORMAT"] += 1
            if unreadable is not None:
                shape, length = value_shape(value_text)
                unreadable.append(Unreadable("BIS", area, day, shape, length))
            continue
        rows.append((day.isoformat(), area, _decimal_text(value)))
    present: dict[str, set[str]] = defaultdict(set)
    for day_text, area, _value in rows:
        present[area].add(day_text)
    calendar_days = (config.input_end - config.input_start).days + 1
    absent_areas = sorted(a for a in areas if not present[a])
    if absent_areas:
        failures["AREA_WITHOUT_VALUES"] += len(absent_areas)
    report.update(
        {
            "failures": dict(sorted(failures.items())),
            "areas_without_values": absent_areas,
            "rows_used": len(rows),
            "missing_value_rows": dict(sorted(missing_values.items())),
            "calendar_days_without_value": {
                a: calendar_days - len(present[a]) for a in sorted(areas)
            },
            "unit": (
                {"column": bis.unit_column, "expected": bis.unit_expected, "checked": True}
                if bis.unit_column is not None
                else {"checked": False, "note": "設定に単位の列が未設定（D29 §6.3.9 の B-3）"}
            ),
        }
    )
    return report, sorted(rows), not failures


def _check_tfx(
    files: Sequence[tuple[str, bytes]],
    config: Config,
    calendar: TradingCalendar,
    unreadable: list[Unreadable] | None = None,
) -> tuple[dict[str, Any], list[tuple[str, str, str]], bool]:
    """くりっく 365 の写しの検査（仮置き 65・76【決定】）。報告・正規化した行・合否を返す。

    `unreadable` を渡すと、数値として読めない値の行の場所（写しのファイル名・通貨ペア・取引日）と
    形を足す（報告には入れない。人間の答えの記録の第73節）。
    """
    failures: Counter[str] = Counter()
    missing_values: Counter[str] = Counter()
    grouped_rows: Counter[str] = Counter()
    rows: list[tuple[str, str, str]] = []
    seen: set[tuple[str, date]] = set()
    product_map = config.tfx.product_map
    if product_map is None:
        return {"failures": {"PRODUCT_MAP_UNSET": 1}}, [], False
    for name, data in files:
        parsed = read_tfx(data, config.tfx.columns)
        if parsed.encoding is None or not parsed.header_ok:
            failures["HEADER_OR_ENCODING"] += 1
            continue
        if parsed.problems:
            failures["ROW_FORMAT"] += len(parsed.problems)
        if parsed.dropped_from_2024:
            failures["ROWS_FROM_2024"] += parsed.dropped_from_2024
        if parsed.period is not None:
            # 「期間指定」の年と取引日の年が合わない行（受け取りの検査と同じ。人間の答えの記録の
            # 第66節）
            other_year = sum(
                1 for row in parsed.rows if row.trade_date.year != parsed.period[0].year
            )
            if other_year:
                failures["PERIOD_YEAR"] += other_year
        for row in parsed.rows:
            if not config.input_start <= row.trade_date <= config.input_end:
                failures["OUT_OF_PERIOD"] += 1
                continue
            symbol = product_map.get(row.product)
            if symbol is None:
                failures["UNKNOWN_PRODUCT"] += 1
                continue
            if (symbol, row.trade_date) in seen:
                failures["DUPLICATE"] += 1
                continue
            seen.add((symbol, row.trade_date))
            if row.value_text in _MISSING_VALUES:
                missing_values[symbol] += 1
                continue
            value, grouped = tfx_value(row.value_text)
            if value is None:
                failures["VALUE_FORMAT"] += 1
                if unreadable is not None:
                    shape, length = value_shape(row.value_text)
                    where = Path(name).name
                    unreadable.append(Unreadable(where, symbol, row.trade_date, shape, length))
                continue
            if grouped:
                grouped_rows[symbol] += 1
            rows.append((row.trade_date.isoformat(), symbol, _decimal_text(value)))
    trading_days = {
        d.isoformat() for d in trading_day_end_times(calendar, config.input_start, config.input_end)
    }
    present: dict[str, set[str]] = defaultdict(set)
    for day_text, symbol, _value in rows:
        present[symbol].add(day_text)
    absent = sorted(s for s in config.symbols if not present[s])
    if not rows:
        failures["NO_ROWS"] += 1
    report = {
        "failures": dict(sorted(failures.items())),
        "rows_used": len(rows),
        "missing_value_rows": dict(sorted(missing_values.items())),
        # 桁区切りのコンマを取り除いて読んだ行の数（通貨ペアごと。人間の答えの記録の第75節）
        "thousands_separator_rows": dict(sorted(grouped_rows.items())),
        "symbols_without_values": absent,
        "trading_days_without_value": {s: len(trading_days - present[s]) for s in config.symbols},
        "rows_on_non_trading_days": {s: len(present[s] - trading_days) for s in config.symbols},
    }
    # くりっく 365 に無い通貨ペアは失敗にせず「C 無し」として件数を出す（仮置き 65【決定】）
    return report, sorted(rows), not failures


def _table_bytes(header: str, rows: Sequence[tuple[str, str, str]]) -> bytes:
    return ("\n".join([header, *(",".join(r) for r in rows)]) + "\n").encode("utf-8")


def _publish(layout: Layout, final: Path, files: Mapping[str, bytes]) -> bool:
    """`files` を保存先に書く。

    既にあれば中身を比べ、同じなら何もせず真、違えば偽（上書きしない）。
    """
    if final.exists():
        return all(
            (final / name).is_file() and (final / name).read_bytes() == data
            for name, data in files.items()
        ) and sorted(p.name for p in final.iterdir()) == sorted(files)
    staging = layout.staging() / uuid.uuid4().hex
    staging.mkdir(parents=True)
    try:
        for name, data in files.items():
            write_atomic(staging / name, data)
        final.parent.mkdir(parents=True, exist_ok=True)
        staging.rename(final)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return True


def check(layout: Layout, config: Config, *, source: str, fetch_date: str, out: Out) -> int:
    """段 3: 原ファイルを検査し、正規化した入力を書く。

    人間の承認の段は置かない（仮置き 65【決定】）。
    """
    if source not in ("bis", "tfx"):
        out("--source は bis か tfx")
        return 2
    if not _FETCH_DATE.fullmatch(fetch_date):
        out("--fetch-date は YYYY-MM-DD")
        return 2
    try:
        record, record_bytes = _read_record(layout, source, fetch_date)
    except (OSError, ValueError) as exc:
        out(f"取得・受け取りの記録が読めない（{type(exc).__name__}）。何も書いていない")
        return 2
    if record.get("out_of_range_rows"):
        out(
            "取得・受け取りの記録に「要求の外の行あり」の印がある。値を読まずに止まった。人間に扱い"
            "を問うこと（D29 仮置き 61【決定】）"
        )
        return 1
    try:
        entries = (
            [record["raw_copy"]]
            if source == "bis"
            else [entry["raw_copy"] for entry in record["files"]]
        )
        if not entries or not all(isinstance(e.get("path"), str) for e in entries):
            raise ValueError("no raw copies")
    except (KeyError, TypeError, AttributeError, ValueError):
        out("取得・受け取りの記録に原ファイルの記録が無い。何も書いていない")
        return 2
    raws: list[tuple[str, bytes]] = []
    for entry in entries:
        path = (
            layout.repo / entry["path"]
            if not Path(entry["path"]).is_absolute()
            else Path(entry["path"])
        )
        try:
            data = path.read_bytes()
        except OSError:
            out(f"原ファイルが無い・読めない: {entry['path']}。何も書いていない")
            return 2
        if _sha256(data) != entry["sha256"]:
            out(f"原ファイルの SHA-256 が記録と違う: {entry['path']}。何も書いていない")
            return 2
        raws.append((entry["path"], data))

    unreadable: list[Unreadable] = []
    if source == "bis":
        report, rows, passed = _check_bis(raws[0][1], config, unreadable)
        header = "date,area,rate"
    else:
        calendar = load_calendar(layout.repo / config.calendar)
        report, rows, passed = _check_tfx(raws, config, calendar, unreadable)
        header = "trade_date,symbol,value"
    out(f"検査（{source}、取得日 {fetch_date}）: {'合格' if passed else '不合格'}")
    out(f"  {json.dumps(report, ensure_ascii=False, sort_keys=True)}")
    for line in unreadable_lines(unreadable):
        out(line)
    if not passed:
        out("  何も書いていない（D29 §6.3.3 の段 3）")
        return 1
    table = _table_bytes(header, rows)
    identity = {
        "schema": INPUT_SCHEMA,
        "source": source,
        "fetch_record_sha256": _sha256(record_bytes),
        "raw_sha256": [entry["sha256"] for entry in entries],
        "config": {"id": config.config_id, "version": config.version, "sha256": config.sha256},
        "table_sha256": _sha256(table),
    }
    input_digest = digest(identity).hex
    manifest = {
        "schema": INPUT_SCHEMA,
        "digest": input_digest,
        "identity": identity,
        "fetch_date": fetch_date,
        "table": {"file": "table.csv", "sha256": _sha256(table), "rows": len(rows)},
        "check": report,
    }
    final = layout.input_dir(source, input_digest)
    if not _publish(layout, final, {"table.csv": table, "manifest.json": json_bytes(manifest)}):
        out(f"保存先に中身の違うファイルが既にある: {layout.relative(final)}。何も書いていない")
        return 2
    out(f"  正規化した入力: {layout.relative(final)}（識別子 {input_digest}、行 {len(rows)}）")
    return 0


# --- 段 4: 測定 ---------------------------------------------------------------------------------


def load_input(
    layout: Layout, source: str, input_digest: str
) -> tuple[dict[str, Any], list[list[str]]]:
    if not _HEX64.fullmatch(input_digest):
        raise ValueError(f"入力の識別子は 16 進 64 文字: {input_digest!r}")
    directory = layout.input_dir(source, input_digest)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    table = (directory / "table.csv").read_bytes()
    identity = manifest.get("identity")
    if (
        not isinstance(identity, dict)
        or manifest.get("digest") != input_digest
        or digest(identity).hex != input_digest
        or identity.get("source") != source
        or identity.get("table_sha256") != _sha256(table)
    ):
        raise ValueError(f"入力 {source}/{input_digest} の識別子と中身が合わない")
    rows = list(csv.reader(io.StringIO(table.decode("utf-8"), newline="")))
    return manifest, rows[1:]


def _swap_table_ref(layout: Layout, version: str) -> SwapTableRef:
    if not _HEX64.fullmatch(version):
        raise ValueError(f"値の版の識別子は 16 進 64 文字: {version!r}")
    manifest = json.loads(
        (layout.swap_tables() / version / "manifest.json").read_text(encoding="utf-8")
    )
    return SwapTableRef(
        version_id=version, research_part_digest=str(manifest.get("research_part_digest"))
    )


def measure_stage(
    layout: Layout,
    config: Config,
    *,
    swap_table: str,
    bis_input: str,
    tfx_input: str,
    snapshots: Mapping[str, str],
    prices_for: PricesFor,
    out: Out,
) -> int:
    """段 4: 公開の値と R・C の差の統計を `data/swap_discrepancy/measure/<識別子>/` に書く。"""
    try:
        ref = _swap_table_ref(layout, swap_table)
        bis_manifest, bis_rows = load_input(layout, "bis", bis_input)
        tfx_manifest, tfx_rows = load_input(layout, "tfx", tfx_input)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        out(f"入力が読めない（{type(exc).__name__}: {exc}）。何も書いていない")
        return 2
    loaded = load_swap_table(layout.swap_tables(), ref)
    if not isinstance(loaded, SwapTable):
        out(
            f"値の版が読めない（承認前・識別子と中身が合わないなど）: {loaded.cause}。"
            "何も書いていない"
        )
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
    tfx = {(date.fromisoformat(d), s): Decimal(v) for d, s, v in tfx_rows}
    calendar = load_calendar(layout.repo / config.calendar)
    day_ends = trading_day_end_times(calendar, config.measure_start, config.measure_end)
    try:
        prices = prices_for(day_ends)
    except Exception as exc:  # noqa: BLE001 - 価格を読めなければ何も書かずに止める
        out(f"価格が読めない（{type(exc).__name__}: {exc}）。何も書いていない")
        return 2
    measurement = measure(
        config=config, days=list(day_ends), table=loaded, rates=rates, prices=prices, tfx=tfx
    )
    identity = {
        "schema": MEASURE_SCHEMA,
        "swap_table": {"id": ref.version_id, "research_part_digest": ref.research_part_digest},
        "bis_input": bis_input,
        "tfx_input": tfx_input,
        "price_snapshots": dict(sorted(snapshots.items())),
        "config": {"id": config.config_id, "version": config.version, "sha256": config.sha256},
        "calendar": {"id": calendar.id, "version": calendar.version},
    }
    measure_id = digest(identity).hex
    bis_unit_checked = bool(bis_manifest.get("check", {}).get("unit", {}).get("checked"))
    payload = report_payload(
        measure_id=measure_id,
        identity=identity,
        measurement=measurement,
        config=config,
        bis_unit_checked=bis_unit_checked,
    )
    report_bytes = report_json_bytes(payload)
    html_bytes = report_html(payload, config).encode("utf-8")
    manifest = {
        "schema": MEASURE_SCHEMA,
        "measure_id": measure_id,
        "identity": identity,
        "inputs": {
            "bis": {"table_rows": bis_manifest.get("table", {}).get("rows")},
            "tfx": {"table_rows": tfx_manifest.get("table", {}).get("rows")},
            "price_days": len(prices),
        },
        "measured_trading_day_ends": measurement.measured_days,
        "public_value_missing": measurement.public_missing,
        "files": {
            "report.json": _sha256(report_bytes),
            "report.html": _sha256(html_bytes),
        },
    }
    final = layout.measure_dir(measure_id)
    files = {
        "report.json": report_bytes,
        "report.html": html_bytes,
        "manifest.json": json_bytes(manifest),
    }
    if not _publish(layout, final, files):
        out(f"保存先に中身の違うファイルが既にある: {layout.relative(final)}。何も書いていない")
        return 2
    out(f"測定: 識別子 {measure_id}")
    out(
        f"  測った取引日の終わり {measurement.measured_days}（{measurement.first_day}〜"
        f"{measurement.last_day}）、公開の値が引けなかった行 {measurement.public_missing}、"
        f"価格のある（通貨ペア, 日）{len(prices)}"
    )
    out(f"  結果: {layout.relative(final / 'report.html')}（人間がブラウザで見る）")
    out(
        f"  版管理に足すもの: {layout.relative(final / 'report.json')}、"
        f"{layout.relative(final / 'manifest.json')}"
    )
    return 0


def snapshot_prices_for(layout: Layout, config: Config, snapshots: Mapping[str, str]) -> PricesFor:
    """既定の価格の読み方（承認済みの snapshot の研究履歴の 1 分足。`prices.snapshot_prices`）。"""

    def read(day_ends: Mapping[date, UtcTime]) -> Mapping[tuple[str, date], Decimal]:
        from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
        from tools.ops.swap_discrepancy.prices import snapshot_prices

        store = ParquetSnapshotStore(root=layout.snapshots())
        return snapshot_prices(
            store, snapshots, day_ends, timedelta(minutes=config.price_window_minutes)
        )

    return read
