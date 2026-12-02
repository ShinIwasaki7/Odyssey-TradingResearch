"""測定の結果の `report.json`（版管理する）と `report.html`（版管理の外。人間がブラウザで見る）。

D29 §6.2 の 5・§6.3.6、D29-18 (a)【決定】（統計は版管理し、エージェントも開く）、仮置き 69・77。
中身は統計と件数と注だけで、日ごとの値・日ごとの差・価格・金利・2024 年以降の値・成績を含まない。
"""

from __future__ import annotations

import html
import json
from collections.abc import Mapping
from typing import Any, Final

from tools.ops.swap_discrepancy.compute import Measurement
from tools.ops.swap_discrepancy.config import Config

__all__ = ["REPORT_SCHEMA", "notes", "report_html", "report_payload", "usd_assumed_note"]

REPORT_SCHEMA: Final = "odyssey.swap_discrepancy.report.v1"

_STYLE: Final = (
    ":root{--bg:#fff;--fg:#111;--line:#bbb;--head:#f2f2f2;--mark:#fff4cc}"
    "@media (prefers-color-scheme: dark){:root{--bg:#111;--fg:#eee;--line:#555;--head:#333;"
    "--mark:#4a3f10}}"
    "body{font-family:sans-serif;margin:16px;background:var(--bg);color:var(--fg)}"
    "table{border-collapse:collapse;margin:8px 0}th,td{border:1px solid var(--line);"
    "padding:2px 6px;text-align:right}th{background:var(--head)}td.l,th.l{text-align:left}"
    "tr.assumed td{background:var(--mark)}.wrap{overflow-x:auto}"
)
_SYMBOL_NAMES: Final = {
    "EURUSD": "ユーロ/米ドル",
    "GBPUSD": "英ポンド/米ドル",
    "AUDUSD": "豪ドル/米ドル",
    "USDCHF": "米ドル/スイスフラン",
    "USDJPY": "米ドル/円",
    "EURJPY": "ユーロ/円",
    "GBPJPY": "英ポンド/円",
    "AUDJPY": "豪ドル/円",
}


def usd_assumed_note(config: Config) -> str:
    """米ドル建てとみなした通貨ペアの注（仮置き 77【決定】の (2)。ページの先頭と行に出す）。"""
    names = "・".join(_SYMBOL_NAMES.get(s, s) for s in config.usd_assumed_symbols)
    return (
        f"くりっく 365 の {names} の値は、米ドル建て（決済通貨建て）と「みなし」た。手順 C "
        "で確かめた"
        "のは米ドル/スイスフランの桁（1 より小さい小数）だけで、"
        "この通貨ペアの単位は確かめていない。"
        "桁が合わなければ、この表の C の行で分かる（D29 仮置き 77【決定】）"
    )


def notes(config: Config, *, bis_unit_checked: bool) -> list[str]:
    """表の下に出す注（D29 §6.3.6）。"""
    items = [
        "差 = 作り方の値 − OANDA 証券の公開の値（1 万通貨あたり・決済通貨建て）。日ごとの値・価格・"
        "金利はこの表に入れていない。",
        "公開の値が 0 の日（値が無い・0 で、D29-4 で 0 にした日）は差から除き、「0 "
        "として除いた日」に"
        "数えた（D29 仮置き 68）。",
        "C（くりっく 365）: 同じ取引日で突き合わせた（3 日分の値が載る行は水曜の取引日で、OANDA "
        "の 3 日"
        "分と同じ曜日。日付はずらしていない）。値は決済通貨建てとして扱い、円に直していない。買いは公表"
        "の値、売りは符号を逆にした値（D29 仮置き 77【決定】）。",
        usd_assumed_note(config) + "。",
        f"R（政策金利の差）: 10,000 × P × 金利差（%）÷ 100 × 日数 ÷ {config.year_days}。"
        "業者の上乗せは"
        f" {config.markup_percent}（年率 %。D29-19 (a)【決定】）。日数は曜日の規則だけ（水曜"
        f" {config.wednesday_days}、ほか {config.other_days}。祝日は数えない。D29-20 "
        "(a)【決定】）。P は"
        "日替わり（NY 17 時）までの最後の 1 分足（bid）の終値で、前 "
        f"{config.price_window_minutes} 分の"
        "中に足が無い日は作らない（D29 仮置き 66【決定】）。"
        "金利はその日の値（無ければ前の最も近い日"
        "の値）。",
        "R の「差の年率」= 差 × 年の日数 ÷（日数 × 10,000 × P）× 100。"
        "公開の値に含まれる業者の上乗せ"
        "の大きさの目安（D29-19 (a)【決定】）。",
        "この測定は 2017-01〜2019-03 の値の作り方を選ぶためだけのもので、"
        "作り方の値はバックテストの値"
        "ではない（ADR-0047 第3項の 4）。2024 年以降の値は入っていない。",
    ]
    if not bis_unit_checked:
        items.append(
            "BIS の値の単位の列は設定に未設定のため、検査の段で確かめていない（年率 % とみなした。"
            "D29 §6.3.9 の B-3）。"
        )
    return items


def attribution(config: Config, swap_table_id: str) -> list[str]:
    """出典の表示（BIS の規約は出典の引用を条件にする。D29 仮置き 63・69）。"""
    return [
        config.bis.attribution,
        config.tfx.attribution,
        f"出典: OANDA 証券の公開のスワップの値（承認済みの値の版 {swap_table_id}）",
    ]


def report_payload(
    *,
    measure_id: str,
    identity: Mapping[str, Any],
    measurement: Measurement,
    config: Config,
    bis_unit_checked: bool,
) -> dict[str, Any]:
    """`report.json` の中身。"""
    return {
        "schema": REPORT_SCHEMA,
        "measure_id": measure_id,
        "inputs": dict(identity),
        "measured": {
            "trading_day_ends": measurement.measured_days,
            "first_day": measurement.first_day,
            "last_day": measurement.last_day,
            "public_value_missing": measurement.public_missing,
        },
        "usd_assumed_symbols": list(config.usd_assumed_symbols),
        "groups": [
            {
                "symbol": g.symbol,
                "side": g.side,
                "method": g.method,
                "segment": g.segment,
                "days": g.days,
                "zero_excluded": g.zero_excluded,
                "not_made": g.not_made,
                "median": g.median,
                "p10": g.p10,
                "p90": g.p90,
                "max_abs": g.max_abs,
                "sign_agreement": g.sign_agreement,
                "annualized_median_percent": g.annualized_median_percent,
                "usd_assumed": g.usd_assumed,
            }
            for g in measurement.groups
        ],
        "yearly_medians": [
            {"symbol": s, "side": side, "method": m, "year": y, "median": med}
            for s, side, m, y, med in measurement.yearly
        ],
        "notes": notes(config, bis_unit_checked=bis_unit_checked),
        "attribution": attribution(config, str(identity.get("swap_table", {}).get("id", ""))),
    }


def report_json_bytes(payload: Mapping[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def _cell(value: object) -> str:
    return "—" if value is None else html.escape(str(value))


def report_html(payload: Mapping[str, Any], config: Config) -> str:
    """`report.html` の本文（中身は `report.json` と同じ）。"""
    head = (
        "<tr><th class='l'>通貨ペア</th><th class='l'>向き</th><th class='l'>作り方</th>"
        "<th class='l'>期間の区分</th><th>日数</th><th>0 として除いた日</th><th>作れなかった日</th>"
        "<th>差の中央値</th><th>10% 点</th><th>90% "
        "点</th><th>最大の絶対値</th><th>符号の一致率</th>"
        "<th>差の年率の中央値（%）</th><th class='l'>注</th></tr>"
    )
    rows = []
    for g in payload["groups"]:
        mark = "米ドル建てとみなした" if g["usd_assumed"] else ""
        rows.append(
            f"<tr class='{'assumed' if g['usd_assumed'] else ''}'>"
            f"<td class='l'>{_cell(g['symbol'])}</td><td class='l'>{_cell(g['side'])}</td>"
            f"<td class='l'>{_cell(g['method'])}</td><td class='l'>{_cell(g['segment'])}</td>"
            f"<td>{g['days']}</td><td>{g['zero_excluded']}</td><td>{g['not_made']}</td>"
            f"<td>{_cell(g['median'])}</td><td>{_cell(g['p10'])}</td><td>{_cell(g['p90'])}</td>"
            f"<td>{_cell(g['max_abs'])}</td><td>{_cell(g['sign_agreement'])}</td>"
            f"<td>{_cell(g['annualized_median_percent'])}</td><td class='l'>{mark}</td></tr>"
        )
    years = sorted({row["year"] for row in payload["yearly_medians"]})
    by_key: dict[tuple[str, str, str], dict[int, object]] = {}
    for row in payload["yearly_medians"]:
        by_key.setdefault((row["symbol"], row["side"], row["method"]), {})[row["year"]] = row[
            "median"
        ]
    yearly_rows = "".join(
        f"<tr><td class='l'>{_cell(s)}</td><td class='l'>{_cell(side)}</td>"
        f"<td class='l'>{_cell(m)}</td>"
        + "".join(f"<td>{_cell(values.get(y))}</td>" for y in years)
        + "</tr>"
        for (s, side, m), values in by_key.items()
    )
    measured = payload["measured"]
    note_items = "".join(f"<li>{html.escape(n)}</li>" for n in payload["notes"])
    sources = "".join(f"<li>{html.escape(a)}</li>" for a in payload["attribution"])
    return (
        "<!doctype html><html lang='ja'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>スワップのズレの測定</title><style>{_STYLE}</style></head><body>"
        "<h1>スワップのズレの測定（2017-01〜2019-03 の作り方 R・C・Z を選ぶため）</h1>"
        f"<p><strong>{html.escape(usd_assumed_note(config))}。</strong>"
        "該当する行（作り方 C）は色を付け、注の列に「米ドル建てとみなした」と出した。</p>"
        f"<p>測定の識別子: {html.escape(str(payload['measure_id']))}。測った取引日の終わり: "
        f"{measured['trading_day_ends']} 日（{_cell(measured['first_day'])}〜"
        f"{_cell(measured['last_day'])}）。公開の値が引けなかった行: "
        f"{measured['public_value_missing']}。</p>"
        "<h2>差の統計（1 万通貨あたり・決済通貨建て。差 = 作り方の値 − 公開の値）</h2>"
        f"<div class='wrap'><table>{head}{''.join(rows)}</table></div>"
        "<h2>年ごとの差の中央値</h2>"
        "<div class='wrap'><table><tr><th class='l'>通貨ペア</th><th class='l'>向き</th>"
        "<th class='l'>作り方</th>"
        + "".join(f"<th>{y}</th>" for y in years)
        + f"</tr>{yearly_rows}</table></div>"
        f"<h2>注</h2><ul>{note_items}</ul><h2>出典</h2><ul>{sources}</ul>"
        "</body></html>\n"
    )
