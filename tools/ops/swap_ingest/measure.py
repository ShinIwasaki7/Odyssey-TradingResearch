"""「測るだけ」の回の HTML（D29-17 (a)・仮置き 40・41【決定】、D29 §3.8.3 の段 2'）。

値の版は作らない。研究の期間（公開の値の期間〜2023-12-31）について、通貨ペア × 向きごとに

- 検査 8 の週ごとの比の散らばり（週の数・除いた週の数・中央値・10% 点・90% 点・最小・最大。
  2019-04-01〜2020-05-01 の週は別の区分）
- 検査 7 のための値の絶対値の散らばり（99% 点と最大。値が無い日と 0 の日は除く）

を、人間がブラウザで見る HTML（`data/swap_tables/_measure/<原ファイルの SHA-256>/measure.html`。版
管理の外）に書く。人間はこれを見て検査 8 の幅と検査 7 の上限を決め、取り込みの規則に書く。

**このファイルは値の絶対値の散らばり（値そのもの）を含む**ので、エージェントは開かない（仮置き 46【
決定】の「開いてよいもの」に入らない）。標準出力にはパスと件数だけを出す。封印の部分の値はここにも
入らない。
"""

from __future__ import annotations

import html
from collections.abc import Sequence
from decimal import Decimal, localcontext
from typing import Final

from odyssey_fx.common.money import kernel_context
from odyssey_fx.marketdata.domain.swap_table import SIDES
from tools.ops.swap_ingest.checks import Measurements
from tools.ops.swap_ingest.report import CheckReport, ratio_text

__all__ = ["measure_html", "quantile"]

_STYLE: Final = (
    "body{font-family:sans-serif;margin:16px;background:#fff;color:#111}"
    "table{border-collapse:collapse;margin:8px 0}th,td{border:1px solid #bbb;padding:2px 6px;"
    "text-align:right}th{background:#f2f2f2}td.l,th.l{text-align:left}"
    "@media (prefers-color-scheme: dark){body{background:#111;color:#eee}th{background:#333}}"
)


def quantile(values: Sequence[Decimal], q: Decimal) -> Decimal | None:
    """分位点（並べた値の間を直線で補う形。`q` は 0〜1）。空なら `None`。"""
    if not values:
        return None
    with localcontext(kernel_context()):
        ordered = sorted(values)
        position = q * (len(ordered) - 1)
        lower = int(position)
        upper = min(lower + 1, len(ordered) - 1)
        fraction = position - lower
        return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def _cell(value: Decimal | None) -> str:
    text = ratio_text(value)
    return "—" if text is None else html.escape(text)


def _ratio_row(symbol: str, side: str, sample: Sequence[Decimal], excluded: int | None) -> str:
    stats = [
        quantile(sample, Decimal("0.5")),
        quantile(sample, Decimal("0.1")),
        quantile(sample, Decimal("0.9")),
        min(sample) if sample else None,
        max(sample) if sample else None,
    ]
    excluded_cell = "" if excluded is None else f"<td>{excluded}</td>"
    return (
        f"<tr><td class='l'>{html.escape(symbol)}</td><td class='l'>{side}</td>"
        f"<td>{len(sample)}</td>{excluded_cell}"
        + "".join(f"<td>{_cell(s)}</td>" for s in stats)
        + "</tr>"
    )


def measure_html(report: CheckReport, measurements: Measurements, symbols: Sequence[str]) -> str:
    """「測るだけ」の回の HTML の本文。"""
    research = report.research
    head = (
        "<tr><th class='l'>通貨ペア</th><th class='l'>向き</th><th>使った週</th>{excluded}"
        "<th>中央値</th><th>10% 点</th><th>90% 点</th><th>最小</th><th>最大</th></tr>"
    )
    all_rows = "".join(
        _ratio_row(
            s,
            side,
            measurements.ratios.get((s, side), ()),
            measurements.weeks_excluded.get((s, side), 0),
        )
        for s in symbols
        for side in SIDES
    )
    early_rows = "".join(
        _ratio_row(s, side, measurements.early_ratios.get((s, side), ()), None)
        for s in symbols
        for side in SIDES
    )
    abs_rows = "".join(
        _abs_row(s, side, measurements.abs_values.get((s, side), ()))
        for s in symbols
        for side in SIDES
    )
    title = "スワップの取り込み: 測るだけの回（検査 8 の幅と検査 7 の上限を決めるための散らばり）"
    return (
        "<!doctype html><html lang='ja'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>スワップの測るだけの回</title><style>{_STYLE}</style></head><body>"
        f"<h1>{html.escape(title)}</h1>"
        f"<p>原ファイルの SHA-256: {html.escape(report.source_sha256)}。取得日: "
        f"{html.escape(report.fetch_date)}。研究の期間: {html.escape(research.period_start)}〜"
        f"{html.escape(research.period_end or '—')}"
        f"（取引日の終わり {research.trading_day_ends} 日）。"
        "値の版は作っていない。封印の部分（2024-01-01 以後）の値はこの表に入っていない。</p>"
        "<p><strong>このページは値の絶対値の散らばりを含む。版管理に入れない・エージェントに渡さない。</strong></p>"
        "<h2>検査 8: 週ごとの比（その週の水曜の値 ÷ 同じ週の水曜以外の取引日の値の中央値）</h2>"
        "<p>値が無い・0 の週と、水曜とほかの日で符号が違う週は除いた。判定に使うのは「中央値」の列"
        "（幅は取り込みの規則の <code>check8_ratio_band</code> に書く）。</p>"
        f"<table>{head.format(excluded='<th>除いた週</th>')}{all_rows}</table>"
        "<h3>うち 2019-04-01〜2020-05-01 の週（別の区分。判定は全体で行う）</h3>"
        f"<table>{head.format(excluded='')}{early_rows}</table>"
        "<h2>検査 7: 値の絶対値（1 万通貨あたり・決済通貨建て。値が無い日と 0 の日は除く）</h2>"
        "<p>上限は取り込みの規則の <code>check7_abs_limits</code> に通貨ペアごとに書く。</p>"
        "<table><tr><th class='l'>通貨ペア</th><th class='l'>向き</th><th>日数</th>"
        f"<th>99% 点</th><th>最大</th></tr>{abs_rows}</table>"
        "</body></html>\n"
    )


def _abs_row(symbol: str, side: str, sample: Sequence[Decimal]) -> str:
    p99 = _abs_cell(quantile(sample, Decimal("0.99")))
    top = _abs_cell(max(sample, default=None))
    return (
        f"<tr><td class='l'>{html.escape(symbol)}</td><td class='l'>{side}</td>"
        f"<td>{len(sample)}</td><td>{p99}</td><td>{top}</td></tr>"
    )


def _abs_cell(value: Decimal | None) -> str:
    if value is None:
        return "—"
    return html.escape(format(value.quantize(Decimal("0.0001"), context=kernel_context()), "f"))
