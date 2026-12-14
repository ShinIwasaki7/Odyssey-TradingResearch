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

**1 つの研究の画面**（D41 §6、仮置き 15・16。実装 PR 6）: 研究の画面のファイルは 2 つある。手元の
画面（`runs/viewer/index.html`。実行の包みと 5 分ごとの処理が作り続ける）と、作業用の写しから
作る写しの画面（`runs/viewer_store/runs/viewer/index.html`）。行き来の行の「研究の画面」と
「カードの一覧」は、どのページからも **1 つの研究の画面**（写しの画面があれば写しの画面とその
カードの一覧。無ければ手元の画面とそのカードの一覧）を指し、手元の画面は行き来の行に出さない
（`one_screen_dir`・`screen_links`）。どのページも**あるかどうかだけ**を見る（中身は読まない）。
置き場の形はページのフォルダの名前から決める（`screen_dirs`。形が違えば、そのページのフォルダを
1 つの研究の画面として扱う）。
"""

from __future__ import annotations

import html
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

__all__ = [
    "BASE_CSS",
    "CARDS_LABEL",
    "CARDS_PAGE",
    "NAV_CSS",
    "PROGRESS_PAGE",
    "SCREEN_LABEL",
    "SCREEN_PAGE",
    "STORE_ROOT",
    "TOKENS_CSS",
    "VIEWER_DIR",
    "NavLink",
    "ScreenDirs",
    "nav_row",
    "one_screen_dir",
    "progress_href",
    "screen_dirs",
    "screen_links",
]

#: 研究の画面のフォルダ（置き場の根からの相対。進行状況の画面も同じフォルダ。D41 の仮置き 9）。
VIEWER_DIR: Final = Path("runs") / "viewer"
#: 作業用の写しから作る画面の置き場の根（主の作業木からの相対。D41 の仮置き 16）。その下を
#: 手元と同じ形にする（研究の画面は `runs/viewer_store/runs/viewer/index.html`）。
STORE_ROOT: Final = Path("runs") / "viewer_store"
#: 研究の画面のファイルの名前と、進行状況の画面のファイルの名前（研究の画面の隣）。
SCREEN_PAGE: Final = "index.html"
PROGRESS_PAGE: Final = "progress.html"
#: 研究の画面のカードの一覧（研究の画面のフォルダからの相対。読み戻しの一覧のページ）。
CARDS_PAGE: Final = Path("cards") / "index.html"
#: 行き来の行の名前（D41 の仮置き 9。研究の画面は 1 つ。D41 §6、実装 PR 6）。
SCREEN_LABEL: Final = "研究の画面"
CARDS_LABEL: Final = "カードの一覧"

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


# --- 研究の画面の置き場（D41 §6、仮置き 16。行き来の行は 1 つの研究の画面。実装 PR 6） ----


@dataclass(frozen=True, slots=True)
class ScreenDirs:
    """手元の画面と写しの画面のフォルダ。`is_store` は与えたフォルダが写しの画面のものか。"""

    local: Path
    store: Path
    is_store: bool


def screen_dirs(viewer_dir: Path) -> ScreenDirs | None:
    """研究の画面のフォルダから、手元と写しの 2 つの研究の画面のファイルのフォルダを決める（名前の
    形だけで決める）。

    `<根>/runs/viewer_store/runs/viewer` なら写しの画面、`<根>/runs/viewer` なら手元の画面。
    どちらの形でもなければ `None`（そのページのフォルダを 1 つの研究の画面として扱う）。
    """
    parts = viewer_dir.parts
    store = (*STORE_ROOT.parts, *VIEWER_DIR.parts)
    if len(parts) >= len(store) and parts[-len(store) :] == store:
        root = Path(*parts[: -len(store)])
        return ScreenDirs(local=root / VIEWER_DIR, store=viewer_dir, is_store=True)
    local = VIEWER_DIR.parts
    if len(parts) >= len(local) and parts[-len(local) :] == local:
        root = Path(*parts[: -len(local)])
        return ScreenDirs(local=viewer_dir, store=root / STORE_ROOT / VIEWER_DIR, is_store=False)
    return None


def _href(target: Path, here: Path) -> str:
    return Path(os.path.relpath(target, here)).as_posix()


def progress_href(viewer_dir: Path, here: Path) -> str | None:
    """進行状況の画面（手元の画面の隣）へのリンク。無ければ `None`。

    `viewer_dir` はページの属する研究の画面のフォルダ、`here` はページを書くフォルダ。置き場の形が
    分からなければ `viewer_dir` の隣を見る（いまと同じ）。
    """
    dirs = screen_dirs(viewer_dir)
    page = (viewer_dir if dirs is None else dirs.local) / PROGRESS_PAGE
    return _href(page, here) if page.is_file() else None


def one_screen_dir(viewer_dir: Path) -> Path:
    """行き来の行が指す 1 つの研究の画面のフォルダ（D41 §6、実装 PR 6）。

    写しの側のページなら写しの画面（その画面を今作っていて、まだファイルが無くても）。手元の側の
    ページなら、写しの画面があれば写しの画面、無ければ手元の画面。置き場の形が分からなければ
    `viewer_dir` そのもの。
    """
    dirs = screen_dirs(viewer_dir)
    if dirs is None:
        return viewer_dir
    if dirs.is_store or (dirs.store / SCREEN_PAGE).is_file():
        return dirs.store
    return dirs.local


def screen_links(
    viewer_dir: Path, here: Path, *, page: Literal["screen", "cards"] | None
) -> list[NavLink]:
    """行き来の行の「研究の画面」と「カードの一覧」（1 つの研究の画面の分。D41 §6、実装 PR 6）。

    `viewer_dir` はページの属する研究の画面のフォルダ（進行状況の画面は手元の画面のフォルダ）、
    `here` はページを書くフォルダ。`page` はページが研究の画面のどのページか（`"screen"` = 研究の
    画面、`"cards"` = カードの一覧、`None` = どちらでもない: 進行状況の画面）。ページが 1 つの
    研究の画面に属さない（写しの画面があるときの手元の画面とその一覧）なら、どちらの項目も今の
    画面の印を持たず、写しの画面の分を指す。

    今の画面の印の付かない項目は、ページがあるときだけリンクにする。ただしカードの一覧から同じ
    研究の画面へのリンクは、いまと同じく常に張る（一覧は研究の画面より先に作るため）。
    """
    one = one_screen_dir(viewer_dir)
    own = page is not None and one == viewer_dir
    screen, cards = one / SCREEN_PAGE, one / CARDS_PAGE
    if own and page == "screen":
        screen_link = NavLink(SCREEN_LABEL, None, current=True)
    elif own or screen.is_file():
        screen_link = NavLink(SCREEN_LABEL, _href(screen, here))
    else:
        screen_link = NavLink(SCREEN_LABEL, None)
    if own and page == "cards":
        cards_link = NavLink(CARDS_LABEL, None, current=True)
    else:
        cards_link = NavLink(CARDS_LABEL, _href(cards, here) if cards.is_file() else None)
    return [screen_link, cards_link]
