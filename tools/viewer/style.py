"""研究の画面の群で共有する見た目（D41 §7.1、仮置き 17。D43 §3・§4.3）。

2026-12-13 に人間が見本（路線図の形）を見て「この方針で進める」と決めた方針:

- **形**: カード 1 枚を 1 本の路線にし、5 つの大きな段を駅にする（進行状況の画面）。
- **色**: 色は意味だけに使う。青 = Mac、橙 = AWS（場所）、赤 = 止まっている・研究の実行基盤が
  来ていない（異常）。ほかは墨と灰だけ。判定の色（緑・赤・橙）は戦略と結果のページの中でだけ使い、
  進行状況の画面には判定を出さない（D43 §4.3）。戦略と結果のページの中の青（`#1f5fd1`）は
  リンクと選んだタブ・版のボタン・図の番号の丸の印で、Mac の意味ではない（Mac の青は進行状況の
  画面の中だけ。D43 の仮置き 37）。
- **文字**: Mac の標準の日本語の書体（Hiragino Sans）。数字は等幅の数字（表で桁がそろう）。
- **外部へ通信しない**: Web フォント・外部の CSS を使わない（研究の画面の決まり）。

明るい画面と暗い画面の両方を持つ（`prefers-color-scheme`。`data-theme` で固定もできる）。

**上の帯**（D43 §3、仮置き 9〜11。実装 PR 1）: どのページ（進行状況の画面・戦略と結果・詳しい
説明のページ）も、`<body>` の直下・最上部に、ページ本体の容器の外で、同じ HTML と同じ CSS の帯
（`top_bar`・`TOP_BAR_CSS`）を置く。タブは「進行状況」「戦略と結果」の 2 つで、行き来は上の帯
だけ（戻る用のリンクを置かない。D43 の決定 10）。帯の色と書体は帯の中で決め、ページの CSS に
左右されない（タブの文字の位置がページごとにずれない。D43 §3.2）。

**1 つの研究の画面**（D41 §6、仮置き 15・16。実装 PR 6）: 研究の画面（戦略と結果）のファイルは
2 つある。手元の画面（`runs/viewer/index.html`。実行の包みと 5 分ごとの処理が作り続ける）と、
作業用の写しから作る写しの画面（`runs/viewer_store/runs/viewer/index.html`）。上の帯の「戦略と
結果」は、どのページからも **1 つの研究の画面**（写しの画面があれば写しの画面、無ければ手元の
画面）を指し、手元の画面は上の帯に出さない（`one_screen_dir`・`results_href`）。どのページも
**あるかどうかだけ**を見る（中身は読まない）。置き場の形はページのフォルダの名前から決める
（`screen_dirs`。形が違えば、そのページのフォルダを 1 つの研究の画面として扱う）。
"""

from __future__ import annotations

import html
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

__all__ = [
    "BASE_CSS",
    "PROGRESS_LABEL",
    "PROGRESS_PAGE",
    "RESULTS_LABEL",
    "SCREEN_PAGE",
    "STORE_ROOT",
    "TOKENS_CSS",
    "TOP_BAR_CSS",
    "VIEWER_DIR",
    "ScreenDirs",
    "one_screen_dir",
    "progress_href",
    "results_href",
    "screen_dirs",
    "top_bar",
]

#: 研究の画面のフォルダ（置き場の根からの相対。進行状況の画面も同じフォルダ。D41 の仮置き 9）。
VIEWER_DIR: Final = Path("runs") / "viewer"
#: 作業用の写しから作る画面の置き場の根（主の作業木からの相対。D41 の仮置き 16）。その下を
#: 手元と同じ形にする（研究の画面は `runs/viewer_store/runs/viewer/index.html`）。
STORE_ROOT: Final = Path("runs") / "viewer_store"
#: 研究の画面（戦略と結果）のファイルの名前と、進行状況の画面のファイルの名前（研究の画面の隣）。
SCREEN_PAGE: Final = "index.html"
PROGRESS_PAGE: Final = "progress.html"
#: 上の帯のタブの名前（D43 §3.1・§9。「研究の画面」「カードの一覧」は上の帯に出さない）。
PROGRESS_LABEL: Final = "進行状況"
RESULTS_LABEL: Final = "戦略と結果"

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

#: 上の帯（D43 §3.1、仮置き 9）。色と書体は帯の中で決める（ページの CSS の変数に頼らない）。
TOP_BAR_CSS: Final = """
nav.topbar {
  --tb-ink: #14181f; --tb-sub: #5c6370; --tb-rail: #d5d9e0; --tb-bg: #ffffff;
  box-sizing: border-box; display: flex; flex-wrap: wrap; align-items: center; gap: 4px 28px;
  margin: 0; padding: 0 32px; min-height: 56px; width: 100%;
  border-bottom: 1px solid var(--tb-rail); background: var(--tb-bg); color: var(--tb-sub);
  font: 15px/1.55 "Hiragino Sans", "Hiragino Kaku Gothic ProN", "Noto Sans JP", system-ui,
    sans-serif;
  font-variant-numeric: tabular-nums;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) nav.topbar {
    --tb-ink: #e7eaf0; --tb-sub: #a3abb9; --tb-rail: #323a48; --tb-bg: #10141b;
  }
}
:root[data-theme="dark"] nav.topbar {
  --tb-ink: #e7eaf0; --tb-sub: #a3abb9; --tb-rail: #323a48; --tb-bg: #10141b;
}
nav.topbar a, nav.topbar span.tab { padding: 16px 0; color: var(--tb-sub); text-decoration: none;
  font-weight: 400; }
nav.topbar a:hover { color: var(--tb-ink); }
nav.topbar [aria-current] { color: var(--tb-ink); font-weight: 700;
  box-shadow: inset 0 -3px var(--tb-ink); }
nav.topbar span.off { opacity: .55; }
nav.topbar .right { margin-left: auto; color: var(--tb-sub); font-size: 13px; }
nav.topbar a:focus-visible { outline: 2px solid var(--tb-ink); outline-offset: 2px; }
"""

#: 上の帯の今いるタブ（`None` はどちらでもない: 写しの画面があるときの手元の研究の画面）。
TopBarTab = Literal["progress", "results"]


def _tab(label: str, href: str | None, *, current: bool) -> str:
    text = html.escape(label)
    mark = " aria-current='page'" if current else ""
    if href is not None:
        return f"<a class='tab' href='{html.escape(href, quote=True)}'{mark}>{text}</a>"
    if current:
        return f"<span class='tab'{mark}>{text}</span>"
    return f"<span class='tab off'>{text}（まだ無い）</span>"


def top_bar(
    *,
    current: TopBarTab | None,
    progress: str | None,
    results: str | None,
    right: str = "",
    right_title: str | None = None,
) -> str:
    """上の帯の HTML（D43 §3.1）。全ページがこの関数で作る（タブの位置がそろう。§3.2）。

    `progress`・`results` は 2 つのタブの行き先（無ければ `None`: 今いるタブなら印だけの文字、
    ほかは灰色の「（まだ無い）」）。今いるタブに行き先があればリンクのまま今いる印を付ける
    （戦略のページ・詳しい説明のページの「戦略と結果」。見本どおり）。`right` は右端の文
    （進行状況の画面は「更新 HH:MM（5 分ごと）」、戦略と結果は「作成 HH:MM」、詳しい説明の
    ページは空。仮置き 10）、`right_title` はマウスを重ねたときの文。
    """
    title = "" if right_title is None else f" title='{html.escape(right_title, quote=True)}'"
    return (
        "<nav class='topbar' aria-label='画面の行き来'>"
        + _tab(PROGRESS_LABEL, progress, current=current == "progress")
        + _tab(RESULTS_LABEL, results, current=current == "results")
        + f"<span class='right'{title}>{html.escape(right)}</span></nav>"
    )


# --- 研究の画面の置き場（D41 §6、仮置き 16。上の帯は 1 つの研究の画面を指す。実装 PR 6） --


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
    """上の帯の「戦略と結果」が指す 1 つの研究の画面のフォルダ（D41 §6、実装 PR 6）。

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


def results_href(viewer_dir: Path, here: Path, *, own_always: bool = False) -> str | None:
    """上の帯の「戦略と結果」の行き先（1 つの研究の画面の `index.html`。D41 §6、D43 §3.1）。

    `viewer_dir` はページの属する研究の画面のフォルダ（進行状況の画面は手元の画面のフォルダ）、
    `here` はページを書くフォルダ。行き先のファイルがあるときだけリンクにする（無ければ `None`）。
    `own_always` が真で、ページが 1 つの研究の画面に属する（その画面の詳しい説明のページ）なら、
    ファイルがまだ無くても張る（詳しい説明のページは研究の画面より先に作るため。いまと同じ）。
    """
    one = one_screen_dir(viewer_dir)
    page = one / SCREEN_PAGE
    if page.is_file() or (own_always and one == viewer_dir):
        return _href(page, here)
    return None
