"""研究の画面の群で共有する見た目（D41 §7.1、仮置き 17）。

2026-12-13 に人間が見本（路線図の形）を見て「この方針で進める」と決めた方針:

- **形**: カード 1 枚を 1 本の路線にし、5 つの大きな段を駅にする（進行状況の画面）。
- **色**: 色は意味だけに使う。青 = Mac、橙 = AWS（場所）、赤 = 止まっている・実行器が来ていない
  （異常）。ほかは墨と灰だけ。
- **文字**: Mac の標準の日本語の書体（Hiragino Sans）。数字は等幅の数字（表で桁がそろう）。
- **外部へ通信しない**: Web フォント・外部の CSS を使わない（研究の画面の決まり）。

明るい画面と暗い画面の両方を持つ（`prefers-color-scheme`。`data-theme` で固定もできる）。
研究の画面と模式図への当てはめは後の PR で行う（D41 §10.2）。本 PR は進行状況の画面と、
3 つの画面の行き来のリンクの行（仮置き 9）で使う。
"""

from __future__ import annotations

import html
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

__all__ = ["BASE_CSS", "NAV_CSS", "TOKENS_CSS", "NavLink", "nav_row"]

#: 色の決まり。`--mac`・`--aws` は場所、`--red` は異常だけに使う。
TOKENS_CSS: Final = """
:root {
  --bg: #ffffff; --ink: #14181f; --sub: #5c6370; --rail: #d5d9e0; --soft: #f2f4f7;
  --mac: #1f5fd1; --aws: #c77700; --aws-ink: #1d1300; --red: #c8231b; --red-soft: #fdecea;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #10141b; --ink: #e7eaf0; --sub: #a3abb9; --rail: #323a48; --soft: #171c25;
    --mac: #79a4ff; --aws: #ffb84d; --aws-ink: #1d1300; --red: #ff7a70; --red-soft: #3a1715;
  }
}
:root[data-theme="dark"] {
  --bg: #10141b; --ink: #e7eaf0; --sub: #a3abb9; --rail: #323a48; --soft: #171c25;
  --mac: #79a4ff; --aws: #ffb84d; --aws-ink: #1d1300; --red: #ff7a70; --red-soft: #3a1715;
}
"""

#: 書体と土台。
BASE_CSS: Final = """
*, ::before, ::after { box-sizing: border-box; min-width: 0; }
html, body { margin: 0; background: var(--bg); color: var(--ink); }
body {
  font: 16px/1.55 "Hiragino Sans", "Hiragino Kaku Gothic ProN", "Noto Sans JP", system-ui,
    sans-serif;
  font-variant-numeric: tabular-nums; overflow-x: clip;
}
a:focus-visible { outline: 2px solid var(--mac); outline-offset: 2px; }
"""

#: 行き来のリンクの行（仮置き 9）。
NAV_CSS: Final = """
nav.screens { display: flex; flex-wrap: wrap; gap: 4px 22px; padding-block: 14px;
  font-size: 15px; }
nav.screens a, nav.screens span { color: var(--sub); text-decoration: none; padding-block: 10px; }
nav.screens [aria-current] { color: var(--ink); font-weight: 700;
  box-shadow: inset 0 -3px var(--ink); }
nav.screens span.off { opacity: .55; }
"""


@dataclass(frozen=True, slots=True)
class NavLink:
    """行き来の行の 1 つ。`href` が `None` なら行き先がまだ無い（灰色の文字だけ）。"""

    label: str
    href: str | None
    current: bool = False


def nav_row(links: Sequence[NavLink], *, tag: str = "nav") -> str:
    """行き来のリンクの行の HTML（今の画面は `aria-current` の印）。

    `tag` は囲みの要素（研究の画面は左の欄が `nav` なので、その中では `div` にする）。
    """
    parts: list[str] = []
    for link in links:
        label = html.escape(link.label)
        if link.current:
            parts.append(f"<span aria-current='page'>{label}</span>")
        elif link.href is None:
            parts.append(f"<span class='off'>{label}（まだ無い）</span>")
        else:
            parts.append(f"<a href='{html.escape(link.href, quote=True)}'>{label}</a>")
    return f"<{tag} class='screens' aria-label='画面の行き来'>{''.join(parts)}</{tag}>"
