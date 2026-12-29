"""正本から「求められた部品の一覧」のページ（HTML 1 ファイル）を作る（決定 D49-4、
PR 2 の選択 1・9・14）。

- 字句と形は、人間が確かめた見本（`docs/design/D49_mockup/request_list_sample.html`、
  D49 付録 D の設計 1 / 8）と、実装 PR 2 の確認ページの見本の上の段（選択 14）のとおり。
  結論（いま選ぶとよい候補と理由 1 行）が先・次に「どこまで・誰の番・止めているもの」・表は 1 つ。
- 同じ正本と同じ日付からは同じ HTML ができる（AI が文を作らない）。外のファイルを読まない。
- 文は正本の検査に通った物だけを使う（自由文に数字は無い）。数は求めた回数と週の番号だけで、成績の
  数値は出さない。
"""

from __future__ import annotations

import html
from datetime import date
from typing import Final

from tools.ops.components.requests import SHOWN_STATES, STATES, Item, RequestList, candidate

__all__ = ["render_page", "week_label"]

#: 状態ごとの「誰の番」（選択 9）。
_TURN: Final = {
    "requested": "あなた（選ぶ）",
    "selected": "設計役",
    "spec_review": "あなた（go）",
    "implementing": "実装担当",
    "long_road": "設計役（長い道の設計）",
}
_SUB: Final = (
    "発想役・分析役・カードの書き手・あなたが「この部品があれば書けた」と残した求めを集めた"
    "一覧です。成績の数値は出しません。"
)
_FOOT: Final = (
    "並び: 求めた回数の多い順。同じ回数なら早く求められた順。使えるようになった・見送った・"
    "ほかの項目にまとめた部品は、この表に出しません（正本には残ります）。"
)
_CSS: Final = """
:root { --ink: #1f2933; --muted: #6b7280; --line: #d9dee5; --code: #f3f5f8; --bg: #ffffff; }
* { box-sizing: border-box; }
body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Hiragino Sans", "Noto Sans JP",
  sans-serif; color: var(--ink); background: #f7f8fa; line-height: 1.6; }
.wrap { max-width: 920px; margin: 0 auto; padding: 24px 16px 48px; }
h1 { font-size: 20px; margin: 0 0 4px; }
.sub { color: var(--muted); font-size: 13px; margin-bottom: 16px; }
.box { background: var(--bg); border: 1px solid var(--line); border-radius: 8px; padding: 12px 16px;
  margin-bottom: 14px; }
.box .pick { font-size: 18px; font-weight: 700; }
.box .why { margin-top: 2px; }
.state { display: grid; grid-template-columns: 8em 1fr; gap: 2px 12px; font-size: 14px; margin: 0; }
.state dt { color: var(--muted); }
.state dd { margin: 0; }
.table-wrap { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; font-size: 13px; min-width: 600px;
  background: var(--bg); }
th, td { border: 1px solid var(--line); padding: 6px 8px; text-align: left; vertical-align: top; }
thead th { background: var(--code); white-space: nowrap; }
td.num { text-align: right; white-space: nowrap; }
.foot { color: var(--muted); font-size: 12px; margin-top: 6px; }
""".strip()


def week_label(as_of: date) -> str:
    """週の見出し（ISO の週。例: 「2026 年 第 52 週」）。"""
    year, week, _ = as_of.isocalendar()
    return f"{year} 年 第 {week} 週"


def _e(text: str) -> str:
    return html.escape(text, quote=True)


def _reason(requests: RequestList, picked: Item) -> str:
    count = requests.count(picked)
    waiting = [item for item in requests.items if item.state == "requested"]
    if all(requests.count(item) <= count for item in waiting):
        return f"理由: 求めが一番多く（{count} 回）、今のカタログだけで足せる見込みです。"
    return (
        "理由: 今のカタログだけで足せる見込みで、止めているもののない部品のうち、"
        f"求めが一番多い部品です（{count} 回）。"
    )


def render_page(requests: RequestList, *, as_of: date) -> str:
    """ページの HTML（決まった規則。同じ入力から同じ出力）。"""
    label = week_label(as_of)
    shown = sorted(
        (item for item in requests.items if item.state in SHOWN_STATES), key=requests.order_key
    )
    picked = candidate(requests)
    if picked is None:
        pick = "いま選ぶとよい候補: なし"
        why = (
            "理由: 求めがあり、今のカタログだけで足せる見込みで、止めているもののない部品が"
            "ありません。"
        )
    else:
        pick = f"いま選ぶとよい候補: {picked.name}"
        why = _reason(requests, picked)
    choosing = any(item.state == "requested" for item in requests.items)
    blocked = "、".join(f"{item.name}は、{item.blocked_by}" for item in shown if item.blocked_by)
    rows = "\n".join(
        "      <tr>"
        f"<td>{_e(item.name)}</td>"
        f'<td class="num">{requests.count(item)}</td>'
        f"<td>{_e(STATES[item.state])}</td>"
        f"<td>{_e(_TURN[item.state])}</td>"
        f"<td>{_e(item.blocked_by or 'なし')}</td>"
        "</tr>"
        for item in shown
    )
    if shown:
        table = (
            '  <div class="table-wrap">\n  <table>\n'
            "    <thead><tr><th>部品</th><th>求めた回数</th><th>どこまで</th><th>誰の番</th>"
            "<th>止めているもの</th></tr></thead>\n"
            f"    <tbody>\n{rows}\n    </tbody>\n  </table>\n  </div>\n"
        )
    else:
        table = "  <p>表に出す部品はまだありません。</p>\n"
    search = (
        f"足りない部品の一覧のページ（{label}）。発想役・分析役・カードの書き手・人間が求めた部品と、"
        "求めた回数・どこまで・誰の番・止めているものを並べる。成績の数値は無い。"
    )
    return (
        "<!doctype html>\n"
        '<html lang="ja">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>求められた部品の一覧（{_e(label)}）</title>\n"
        f'<meta name="claude:search" content="{_e(search)}">\n'
        f"<style>\n{_CSS}\n</style>\n</head>\n<body>\n"
        '<div class="wrap">\n'
        f"  <h1>求められた部品の一覧（{_e(label)}）</h1>\n"
        f'  <div class="sub">{_e(_SUB)}</div>\n'
        '  <div class="box">\n'
        f'    <div class="pick">{_e(pick)}</div>\n'
        f'    <div class="why">{_e(why)}</div>\n'
        "  </div>\n"
        '  <div class="box">\n    <dl class="state">\n'
        f"      <dt>どこまで</dt><dd>{'選ぶ前' if choosing else '選ぶ物なし'}</dd>\n"
        f"      <dt>誰の番</dt><dd>{'あなた（作る部品を選ぶ）' if choosing else '—'}</dd>\n"
        f"      <dt>止めているもの</dt><dd>{_e(blocked or 'なし')}</dd>\n"
        "    </dl>\n  </div>\n"
        f"{table}"
        f'  <div class="foot">{_e(_FOOT)}</div>\n'
        "</div>\n</body>\n</html>\n"
    )
