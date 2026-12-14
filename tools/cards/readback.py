"""仮説カードの読み戻し（D30 §4、実装 PR 5）: カードから機械的に日本語の説明と配線の図を作る。

人間はカードの YAML を読まずに、この画面だけでカードを確かめる。**AI を呼ばない**。同じカード
からはいつも同じバイト列の HTML を作る（時刻などを埋め込まない。試験 R1）。

章立て（D30 §4.3。上から読む順）:

0. 規則の図（D41 §4.6、仮置き 24。D41 実装 PR 4）: 最初の章の前（`#figures`）に、規則の模式図
   3 つ（市場の状態・入る合図・出口）と番号つきの説明を出す。図の中身（台本）は AI の作業役（図の
   書き手）が書き、実行器が `<figures-dir>/<カード>.figure.yaml` に置く。ここでは台本を描く前に
   機械の検査（`tools.cards.figure_script.check`。台本の `card_sha256` は書き換えず、今のカードと
   比べる）に通し、通ったものだけを決まった描く道具（`tools.cards.figures`）で SVG にする。描けない
   ときは理由の 1 文を出す（D41 表 2-2）: 台本が無い → 「図はまだ無い（作成を待っている）」、
   台本の後にカードが変わった → 「カードが台本の後に変わった。作り直しを待っている」、検査に
   落ちた → 「検査に落ちた: <落ちた項目の名前>」。台本が無いときは、図の作成の記録（実行器が
   書く `<カード>.status.json`。D41 の仮置き 27。読み方は実装 PR 3 の
   `tools.ops.research_runner.figure_store`）に応じて、作成中 → 「図を作っている」、諦めた →
   「作るのを諦めた: <理由の識別子>。作り直しは figures-reset」、それ以外（記録が無い・やり直しを
   待つ・読めない記録）→ 「図はまだ無い（作成を待っている）」（D41 §4.6・表 2-2 の「台本が無い」の
   行・表 2-4）。台本があるときは記録を見ず、台本の状態（一致・不一致・検査に落ちた）だけで決める。
1. ひとことで: 部品の短い名前の並び・通貨・向き・時間足と、「Entry の条件」「Exit の条件」。
2. 役割ごとの文: 役割の部品から配線を遡り、部品ごとの文とパラメータの説明。交差を見る部品は
   決まった言い換えを並べる（仮置き 12）。
3. 待ち・期限・同時の数。
4. 探索する値: 格子の軸と全試行の組み合わせ。
5. 配線の図（§4.6）。
6. 人間の原文（`request`。版 1 なら「原文の項目が無い」）と、カードに書かれた文（機械の文では
   ない）。
7. `rule` の数の対応（§4.4）と機械の検査の結果（`--check` のときだけ呼ぶ。既定は「未実行」）。

使い方（リポジトリの根で）::

    uv run python -m tools.cards.readback research/hypotheses/queue/<カード>.yaml
    uv run python -m tools.cards.readback --all --runs-root <置き場>

- 台本の置き場: `--figures-dir`（既定は `<repo-root>/runs/runner/figures`。D41 の仮置き 10・24）。
  台本は読むだけで書き換えない。同じカードと同じ台本からは同じバイト列（R1）。
- 出力: 既定は `<runs-root>/runs/viewer/cards/<カード>.html`（git 管理外。仮置き 10）。
  `--all` は `<repo-root>/research/hypotheses/` の `queue/`・`taken/`・`done/` の全カードと、
  一覧のページ `cards/index.html`（仮置き 9）を書く。カードのページの上と下に、一覧へ戻る
  リンク（同じフォルダの `index.html`）を置く。
- 研究の画面へ戻るリンク（D30 §13.3、仮置き 37・38。実装 PR 8）: カードのページの上と下に
  「← 研究の画面へ戻る」（行き先は研究の画面のそのカードの実験の版 1 の「戦略」）、一覧のページの
  上と下にも「← 研究の画面へ戻る」（研究の画面の先頭）。行き先は研究の画面の既定の置き場
  （`runs/viewer/index.html`。このページの 1 つ上のフォルダ）を前提にした相対のパスで、研究の画面や
  このページを `--out` で別の場所に書いたときは届かない。別窓で開いた（タブの履歴が 1 つ）ときは
  タブを閉じて元の研究の画面に戻し、閉じられないとき・同じタブ・埋め込みの中では研究の画面へ移る
  （`target="_top"`。小さなスクリプト 1 つで、外部へ通信しない）。同じカードから同じバイト列（R1）は
  保つ。作業用の写しの画面の分（`--runs-root runs/viewer_store`。D41 の仮置き 16）も同じ相対の
  パスで、写しの画面（`runs/viewer_store/runs/viewer/index.html`）に戻る。
- 一覧のページの行き来の行（D41 の仮置き 9・§6、実装 PR 6）: 研究の画面とカードの一覧は 1 つの
  研究の画面の分を指す。写しの画面があれば、手元の分の一覧からも写しの画面とその一覧を指す（手元の
  画面は行き来の行に出さない）。進行状況の画面は手元の画面の隣を指す
  （`tools.viewer.style.screen_links`。ページは**あるかどうかだけ**を見る）。上の「← 研究の画面へ
  戻る」は行き来の行ではないので変えない（その一覧の置き場の研究の画面に戻る）。
- 終了コード: 0 = 作れた、1 = 説明が無い部品（カタログに無い部品を含む）がある（推測の文は
  書かない。仮置き 11）、2 = 入力の誤り（カードが無い・書式に合わない）。
- 標準出力は置き場と件数だけ。カードと部品の説明だけを読み、成績を読まない（ADR-0041 第2項。
  読み戻しは誰が開いてもよい。D30 §6）。
"""

from __future__ import annotations

import argparse
import html
import itertools
import re
import sys
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Final
from urllib.parse import quote

from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ComponentRegistry
from tools.cards.figure_script import ITEM_LABELS, card_sha256, check
from tools.cards.figures import FIGURES_CSS, figures_html
from tools.cards.sentences import (
    ComponentText,
    ConditionTexts,
    Line,
    StrategyText,
    describe_strategy,
    entry_exit_conditions,
)
from tools.cards.wiring import wiring_svg
from tools.ops.hypothesis_cards.card import (
    CARD_ID_PATTERN,
    Card,
    CardFormatError,
    parse_card,
    strategy_values,
)
from tools.ops.hypothesis_cards.repo import CARD_PLACES, HYPOTHESES_DIR, ToolFailure
from tools.ops.research_runner.figure_store import GAVE_UP, RESULTS, RUNNING, FigureStore
from tools.viewer import style
from tools.viewer.style import NavLink, nav_row

__all__ = [
    "CARDS_DIR",
    "FIGURES_DIR",
    "FIGURE_FAILED",
    "FIGURE_GAVE_UP",
    "FIGURE_MISMATCH",
    "FIGURE_RUNNING",
    "FIGURE_SUFFIX",
    "FIGURE_WAITING",
    "INDEX_FILE",
    "VIEWER_PAGE",
    "FigureInput",
    "Readback",
    "build",
    "card_conditions",
    "card_page",
    "figure_status_reason",
    "figures_section",
    "index_page",
    "load_figure",
    "main",
    "rule_numbers",
    "viewer_href",
]

#: 読み戻しの置き場（`<runs-root>` からの相対。研究の画面 `runs/viewer/index.html` の隣）。
CARDS_DIR: Final = "runs/viewer/cards"
_NUMBER: Final = re.compile(r"[0-9]+(?:\.[0-9]+)?")
#: 口の表示（人間の画面の感想 2026-12-01 で「AI の口」→「AI」。カードの値 `mouth` は変えない）。
_MOUTH_NAMES: Final[Mapping[str, str]] = {"human": "人間", "ai": "AI"}
#: カードのページから一覧へ戻るリンク（一覧 `index.html` は同じフォルダ。`--all` が書く）。
INDEX_FILE: Final = "index.html"
#: 研究の画面（既定の置き場 `runs/viewer/index.html`。このページの 1 つ上のフォルダ）。仮置き 38。
VIEWER_PAGE: Final = "../index.html"
_TO_INDEX: Final = f"<a href='{INDEX_FILE}'>← カードの一覧へ戻る</a>"
#: 規則の模式図の台本の置き場（`<repo-root>` からの相対。実行器が置く。D41 の仮置き 10）と、
#: 台本のファイル名の末尾（`<カード>.figure.yaml`）。
FIGURES_DIR: Final = "runs/runner/figures"
FIGURE_SUFFIX: Final = ".figure.yaml"
#: 図を描けないときに図の場所に出す理由の 1 文（D41 §4.6・表 2-2）。
FIGURE_WAITING: Final = "図はまだ無い（作成を待っている）"
FIGURE_MISMATCH: Final = "カードが台本の後に変わった。作り直しを待っている"
FIGURE_FAILED: Final = "検査に落ちた: {items}"
#: 台本が無いときに、図の作成の記録（`<カード>.status.json`）に応じて出す理由の 1 文（D41 §4.6）。
FIGURE_RUNNING: Final = "図を作っている"
FIGURE_GAVE_UP: Final = "作るのを諦めた: {result}。作り直しは figures-reset"
#: 諦めた記録の結果の識別子が `figure_store.RESULTS` に無いときに出す語。
_UNKNOWN_RESULT: Final = "不明"
_SHA256_FORM: Final = re.compile(r"[0-9a-f]{64}")


def _to_viewer(href: str) -> str:
    """研究の画面へ戻るリンク。`data-back` は別窓のときにタブを閉じる印（仮置き 37）。"""
    return f"<a href='{_esc(href)}' target='_top' data-back>← 研究の画面へ戻る</a>"


def viewer_href(experiment_id: str) -> str:
    """カードのページから、研究の画面のそのカードの実験の版 1 の「戦略」への相対のリンク。"""
    return f"{VIEWER_PAGE}#{quote(experiment_id, safe='')}/1/strategy"


_CHECK_NOT_RUN: Final = (
    "未実行（読み戻しは既定では機械の検査を呼ばない。`--check` を付けると、"
    "`check` コマンドと同じ検査を当てて合否と理由の識別子を出す）"
)

#: 機械の検査を当てる関数（カードのバイト列とリポジトリの中のパス → 合否の文の並び）。
Checker = Callable[[bytes, str | None], tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class FigureInput:
    """カード 1 枚の規則の模式図の材料（D41 の仮置き 24）。

    `script` は台本のバイト列（無ければ `None`）。`unreadable` は台本の場所に何かがあるのに
    ふつうのファイルとして読めない（ディレクトリ・シンボリックリンク・読み込みの誤り）印で、
    「検査に落ちた: 台本の形」として出す。`status_reason` は図の作成の記録から作った理由の 1 文
    （`figure_status_reason`。台本が無いときだけ使う）。
    """

    script: bytes | None = None
    unreadable: bool = False
    status_reason: str | None = None


@dataclass(frozen=True, slots=True)
class Readback:
    """カード 1 枚の読み戻し。`problems` が空でなければ終了コード 1（仮置き 11）。"""

    card: Card
    text: StrategyText
    html: str

    @property
    def problems(self) -> tuple[str, ...]:
        return self.text.problems


def _esc(value: object) -> str:
    return html.escape(str(value))


def _axes(card: Card) -> dict[tuple[str, str], tuple[object, ...]]:
    return {(axis.instance, axis.parameter): tuple(axis.values) for axis in card.axes}


def card_conditions(card: Card, *, catalog: ComponentRegistry = INITIAL_CATALOG) -> ConditionTexts:
    """章 1 の「Entry の条件」「Exit の条件」と同じ文（トレードの図の規則の欄が使う。試験 R7）。

    読み戻しと同じ入力（カードの戦略と格子の軸）から同じ関数で作るので、図と読み戻しで文が
    食い違わない。図の側で文を作り足さない。
    """
    return entry_exit_conditions(card.strategy, axes=_axes(card), catalog=catalog)


# --- 章 7: `rule` の数の対応（D30 §4.4） --------------------------------------------------


def _parameter_targets(card: Card) -> list[tuple[str, str, object, str]]:
    """数を持つ値の一覧: (使用箇所, パラメータ, 値, どこに書いたか)。"""
    found: list[tuple[str, str, object, str]] = []
    for component in card.strategy.get("components") or ():
        instance = str(component.get("instance_id"))
        for name, spec in (component.get("parameters") or {}).items():
            if isinstance(spec, Mapping) and "value" in spec:
                found.append((instance, str(name), spec["value"], "戦略"))
    for axis in card.axes:
        for value in axis.values:
            found.append((axis.instance, axis.parameter, value, "格子"))
    return found


def rule_numbers(card: Card) -> list[tuple[str, list[str], bool]]:
    """`rule` の数ごとに、同じ値を持つパラメータ・格子の軸を並べる（D30 §4.4）。

    返す行は (数, 当たる先の一覧, どれを指すか決まらないか)。当たる先は（使用箇所.パラメータ）
    ごとにまとめ、2 つ以上なら「どれを指すか文からは決まらない」の印を立てる。数は文に出た順。
    """
    rows: list[tuple[str, list[str], bool]] = []
    seen: set[Decimal] = set()
    targets = _parameter_targets(card)
    for token in _NUMBER.findall(unicodedata.normalize("NFKC", card.rule)):
        try:
            number = Decimal(token).normalize()
        except InvalidOperation:  # pragma: no cover - 正規表現が数だけを拾う
            continue
        if number in seen:
            continue
        seen.add(number)
        hits: dict[str, list[str]] = {}
        for instance, name, value, where in targets:
            if number in strategy_values(value):
                places = hits.setdefault(f"{instance}.{name}", [])
                if where not in places:
                    places.append(where)
        listed = [f"{target}（{'・'.join(places)}）" for target, places in hits.items()]
        rows.append((token, listed, len(hits) >= 2))
    return rows


# --- HTML ----------------------------------------------------------------------------------


def _line_html(line: Line) -> str:
    alternatives = "".join(
        f"<div class='alt'>言い換え（同じ意味）: {_esc(text)}</div>" for text in line.alternatives
    )
    return (
        f"<tr data-key='{_esc(line.key)}'><th>{_esc(line.label)}</th>"
        f"<td><div class='machine'>{_esc(line.text)}</div>{alternatives}</td></tr>"
    )


def _lines_table(lines: Sequence[Line], css: str) -> str:
    if not lines:
        return "<p class='muted'>なし</p>"
    return (
        f"<table class='kv {css}'><tbody>"
        + "".join(_line_html(line) for line in lines)
        + "</tbody></table>"
    )


def _component_html(item: ComponentText) -> str:
    name = item.name if item.name is not None else "〔説明が無い部品〕"
    alternatives = "".join(
        f"<div class='alt'>言い換え（同じ意味）: {_esc(text)}</div>" for text in item.alternatives
    )
    parameters = "".join(
        f"<li><code>{_esc(param)}</code> = {_esc(value)}"
        + (f" <span class='muted'>— {_esc(note)}</span>" if note else "")
        + "</li>"
        for param, value, note in item.parameters
    )
    return (
        f"<div class='component' data-instance='{_esc(item.instance)}'>"
        f"<div class='component-head'><strong>{_esc(name)}</strong> "
        f"<code>{_esc(item.instance)}</code> <span class='muted'>{_esc(item.component)} 版 "
        f"{_esc(item.version)}</span></div>"
        f"<div class='machine'>{_esc(item.text)}</div>{alternatives}"
        + (f"<ul class='params'>{parameters}</ul>" if parameters else "")
        + "</div>"
    )


def _summary_html(card: Card, text: StrategyText) -> str:
    timeframes = "・".join(text.timeframes) or "部品からは決まらない"
    return (
        "<section id='summary'><h2>1. ひとことで</h2>"
        f"<p class='headline machine'>{_esc(text.headline)}</p>"
        "<table class='kv'><tbody>"
        f"<tr><th>通貨</th><td>{_esc(card.symbol)}</td></tr>"
        f"<tr><th>向き</th><td>{_esc(text.side)}</td></tr>"
        f"<tr><th>使う時間足</th><td>{_esc(timeframes)}</td></tr>"
        "</tbody></table>"
        "<h3>Entry の条件</h3>"
        f"{_lines_table(text.conditions.entry, 'entry-conditions')}"
        "<h3>Exit の条件</h3>"
        f"{_lines_table(text.conditions.exit, 'exit-conditions')}"
        "</section>"
    )


def _roles_html(text: StrategyText) -> str:
    out = ["<section id='roles'><h2>2. 役割ごとの文</h2>"]
    for line, components in text.roles:
        out.append(
            f"<div class='role-block' data-role='{_esc(line.key)}'><h3>{_esc(line.label)}</h3>"
            + "".join(_component_html(item) for item in components)
            + "</div>"
        )
    if text.unreached:
        out.append(
            "<div class='role-block' data-role=''><h3>どの役割からも辿れない部品</h3>"
            + "".join(_component_html(item) for item in text.unreached)
            + "</div>"
        )
    out.append("</section>")
    return "".join(out)


def _grid_html(card: Card) -> str:
    axes = card.axes
    head = "".join(f"<th><code>{_esc(a.instance)}.{_esc(a.parameter)}</code></th>" for a in axes)
    rows = "".join(
        f"<tr><td>{index}</td>"
        + "".join(f"<td>{_esc(_value(value))}</td>" for value in values)
        + "</tr>"
        for index, values in enumerate(itertools.product(*(a.values for a in axes)), start=1)
    )
    return (
        "<section id='grid'><h2>4. 探索する値</h2>"
        "<p class='muted'>格子の軸の値の組み合わせを、軸の順に全部並べた。</p>"
        f"<table><thead><tr><th>組み合わせ</th>{head}</tr></thead><tbody>{rows}</tbody></table>"
        "</section>"
    )


def _value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _texts_html(card: Card) -> str:
    if card.request is None:
        request = "<p class='missing'>原文の項目が無い（書式の版 1 のカード）。</p>"
    else:
        request = f"<pre class='request'>{_esc(card.request)}</pre>"
    regimes = "、".join(card.favored_regimes) if card.favored_regimes else "書かれていない"
    rows = [
        ("規則の文（rule）", card.rule),
        ("予想（prediction）", card.prediction),
        ("発想のもと（inspiration）", card.inspiration),
        ("好む局面（favored_regimes）", regimes),
        ("取引の頻度の見込み（evidence_estimate.frequency_band）", card.frequency_band),
        ("証拠の要件に届く見込み（evidence_estimate.reaches_floor）", card.reaches_floor),
    ]
    body = "".join(f"<tr><th>{_esc(k)}</th><td>{_esc(v)}</td></tr>" for k, v in rows)
    return (
        "<section id='texts'><h2>6. 人間の原文と、カードに書かれた文</h2>"
        f"<h3>人間の原文（request）</h3>{request}"
        "<h3>カードに書かれた文（カードを書いた人・AI の文。機械の文ではない）</h3>"
        f"<table class='kv written'><tbody>{body}</tbody></table></section>"
    )


def _numbers_html(card: Card, check: tuple[str, ...] | None) -> str:
    rows = []
    for token, targets, ambiguous in rule_numbers(card):
        mark = "<span class='badge warn'>どれを指すか文からは決まらない</span>" if ambiguous else ""
        listed = "<br>".join(_esc(item) for item in targets) or "当たる値が無い"
        rows.append(
            f"<tr{' class=ambiguous' if ambiguous else ''}><td>{_esc(token)}</td>"
            f"<td>{listed}</td><td>{mark}</td></tr>"
        )
    table = (
        "<table><thead><tr><th>rule の数</th><th>同じ値のパラメータ・格子の軸</th><th></th></tr>"
        f"</thead><tbody>{''.join(rows)}</tbody></table>"
        if rows
        else "<p class='muted'>rule に数が無い。</p>"
    )
    checked = (
        "<ul>" + "".join(f"<li>{_esc(item)}</li>" for item in check) + "</ul>"
        if check is not None
        else f"<p class='muted'>{_esc(_CHECK_NOT_RUN)}</p>"
    )
    return (
        "<section id='numbers'><h2>7. 数の対応と機械の検査</h2>"
        "<p class='muted'>意味が合っているかは機械では判定しない。章 2 と章 6 を並べて見る"
        "（D30-4）。</p>"
        f"{table}<h3>機械の検査の結果</h3>{checked}</section>"
    )


# --- 章の前: 規則の模式図（D41 §4.6、仮置き 24） -----------------------------------------


def _figure_reason(text: str) -> str:
    return f"<p class='figure-reason'>{_esc(text)}</p>"


def _failed_items(labels: Sequence[str]) -> str:
    """落ちた項目の名前を、検査の項目の順に重ねずに並べる（「台本の形・番号の対応」）。"""
    order = list(ITEM_LABELS.values())
    unique = sorted(set(labels), key=lambda label: order.index(label) if label in order else 99)
    return "・".join(unique)


def figures_section(
    card_raw: bytes,
    figure: FigureInput,
    *,
    card_id: str,
    catalog: ComponentRegistry = INITIAL_CATALOG,
) -> str:
    """規則の図の章（`#figures`。D41 §4.6・表 2-2）。同じカードと同じ台本から同じ文字列。

    台本は描く前に機械の検査（`fill_sha=False`: 台本の `card_sha256` を今のカードと比べる。
    D41 §4.4 の (3)）に通す。台本の `card_sha256` が形の正しい別の値なら「不一致」（カードが
    台本の後に変わった）を、ほかの不合格より先に出す（カードが変わると網羅や数の照らし合わせも
    落ちうるため、理由を 1 つに絞る）。
    """
    if figure.unreadable:
        body = _figure_reason(FIGURE_FAILED.format(items=ITEM_LABELS["form"]))
    elif figure.script is None:
        body = _figure_reason(figure.status_reason or FIGURE_WAITING)
    else:
        result = check(figure.script, card_raw, fill_sha=False, catalog=catalog)
        script = result.script
        if (
            script is not None
            and script.card == card_id
            and _SHA256_FORM.fullmatch(script.card_sha256)
            and script.card_sha256 != card_sha256(card_raw)
        ):
            body = _figure_reason(FIGURE_MISMATCH)
        elif not result.ok or script is None:
            items = _failed_items([failure.label for failure in result.failures])
            body = _figure_reason(FIGURE_FAILED.format(items=items or ITEM_LABELS["form"]))
        else:
            body = (
                "<p class='note'>この章の図と説明の文は、AI の作業役（図の書き手）が書いた台本を、"
                "機械の検査に通してから決まった道具が描いた。値動きはすべて架空（足の番号と "
                "0〜100 の目盛り）で、実在の値を使っていない。</p>"
                f"{figures_html(script)}"
            )
    return f"<section id='figures'><h2>規則の図</h2>{body}</section>"


def card_page(
    card: Card,
    text: StrategyText,
    *,
    catalog: ComponentRegistry = INITIAL_CATALOG,
    check: tuple[str, ...] | None = None,
    figures: str = "",
) -> str:
    """カード 1 枚の読み戻しの HTML（同じ入力から同じバイト列）。

    `figures` は最初の章の前に置く規則の図の章（`figures_section` の出力）。
    """
    problems = (
        "<div class='problems'><strong>説明を出せない部品がある（推測の文は書かない）</strong><ul>"
        + "".join(f"<li>{_esc(item)}</li>" for item in text.problems)
        + "</ul></div>"
        if text.problems
        else ""
    )
    back = f"<nav class='back'>{_TO_INDEX}{_to_viewer(viewer_href(card.experiment_id))}</nav>"
    body = "".join(
        [
            back,
            f"<header><h1>読み戻し <code>{_esc(card.card_id)}</code></h1>"
            f"<p class='muted'>口: {_esc(_MOUTH_NAMES.get(card.mouth, card.mouth))}・"
            f"書式の版 {card.schema_version}・実験の名前 "
            f"<code>{_esc(card.experiment_id)}</code></p>"
            "<p class='note'>この画面の 1〜5 の文と図は、カードと部品の説明から機械が作った"
            "（AI は書いていない）。同じカードからは同じ文が出る。章の前の「規則の図」だけは、"
            "AI の作業役が書いた台本を機械の検査に通してから描いた。</p>"
            f"{problems}</header>",
            figures,
            _summary_html(card, text),
            _roles_html(text),
            "<section id='waiting'><h2>3. 待ち・期限・同時の数</h2>"
            f"{_lines_table(text.waiting, 'waiting')}</section>",
            _grid_html(card),
            "<section id='wiring'><h2>5. 配線の図</h2><div class='wiring-wrap'>"
            f"{wiring_svg(card.strategy, catalog=catalog)}</div></section>",
            _texts_html(card),
            _numbers_html(card, check),
            back,
        ]
    )
    return _PAGE.replace("__TITLE__", _esc(f"読み戻し {card.card_id}")).replace("__BODY__", body)


def build(
    raw: bytes,
    *,
    path: str | None = None,
    catalog: ComponentRegistry = INITIAL_CATALOG,
    check: tuple[str, ...] | None = None,
    figure: FigureInput | None = None,
) -> Readback:
    """カードのバイト列から読み戻しを作る（書式に合わなければ `CardFormatError`）。

    `figure` は規則の模式図の材料（`load_figure`）。`None` は台本が無いのと同じ。
    """
    card = parse_card(raw, path=path)
    text = describe_strategy(card.strategy, axes=_axes(card), catalog=catalog)
    figures = figures_section(raw, figure or FigureInput(), card_id=card.card_id, catalog=catalog)
    return Readback(
        card, text, card_page(card, text, catalog=catalog, check=check, figures=figures)
    )


@dataclass(frozen=True, slots=True)
class IndexRow:
    """一覧のページの 1 行。読めなかったカードは `readback` が `None` で `reason` を持つ。"""

    place: str
    name: str
    readback: Readback | None
    reason: str | None = None


def index_page(
    rows: Sequence[IndexRow],
    *,
    progress_href: str | None = None,
    screens: Sequence[NavLink] | None = None,
) -> str:
    """一覧のページ（置き場ごと。D30 §4.5、仮置き 9）。

    上に進行状況・研究の画面・カードの一覧の行き来の行を置く（D41 の仮置き 9）。`progress_href`
    は進行状況の画面へのリンク（まだ無ければ `None`）。`screens` は研究の画面とカードの一覧の
    項目（既定は同じ置き場の研究の画面と、今の画面の印の付いたこの一覧。1 つの研究の画面は
    D41 §6、`tools.viewer.style.screen_links`）。
    """
    back = f"<nav class='back'>{_to_viewer(VIEWER_PAGE)}</nav>"
    default = [
        NavLink(style.SCREEN_LABEL, VIEWER_PAGE),
        NavLink(style.CARDS_LABEL, None, current=True),
    ]
    nav = nav_row(
        [NavLink("進行状況", progress_href), *(screens if screens is not None else default)]
    )
    out = [
        nav,
        back,
        "<header><h1>カードの読み戻しの一覧</h1><p class='note'>カードと部品の説明から機械が"
        "作った。成績は含まない。</p></header>",
    ]
    for place in CARD_PLACES:
        items = [row for row in rows if row.place == place]
        out.append(f"<section><h2>{_esc(place)}/</h2>")
        if not items:
            out.append("<p class='muted'>カードが無い。</p></section>")
            continue
        body = []
        for row in items:
            if row.readback is None:
                body.append(
                    f"<tr><td><code>{_esc(row.name)}</code></td><td colspan='3'>"
                    f"<span class='missing'>読めない: {_esc(row.reason)}</span></td></tr>"
                )
                continue
            card = row.readback.card
            warn = (
                " <span class='badge warn'>説明が無い部品がある</span>"
                if row.readback.problems
                else ""
            )
            body.append(
                f"<tr><td><a href='{_esc(card.card_id)}.html'><code>{_esc(card.card_id)}</code>"
                f"</a></td><td>{_esc(_MOUTH_NAMES.get(card.mouth, card.mouth))}</td>"
                f"<td>{_esc(card.symbol)}</td>"
                f"<td>{_esc(row.readback.text.headline)}{warn}</td></tr>"
            )
        out.append(
            "<table><thead><tr><th>カード</th><th>口</th><th>通貨</th><th>ひとことで</th></tr>"
            f"</thead><tbody>{''.join(body)}</tbody></table></section>"
        )
    out.append(back)
    return _PAGE.replace("__TITLE__", "カードの読み戻しの一覧").replace("__BODY__", "".join(out))


# --- コマンド ----------------------------------------------------------------------------------


def _screen_checker(repo_root: Path) -> Checker:
    """`check` コマンドと同じ検査（D25 §3.5 の検査 1〜7）を当てる関数。"""
    from tools.ops.hypothesis_cards.repo import DirView, ToolFailure
    from tools.ops.hypothesis_cards.screening import screen_card

    def checker(raw: bytes, relative: str | None) -> tuple[str, ...]:
        try:
            result = screen_card(DirView(repo_root), raw, path=relative)
        except ToolFailure as exc:
            return (f"検査を呼べなかった（TOOL_FAILURE: {exc}）",)
        if result.passed:
            return ("合格",)
        return (f"不合格: {result.reason}", *result.problems)

    return checker


def figure_status_reason(figures_dir: Path, card_id: str) -> str | None:
    """図の作成の記録から、台本が無いときの理由の 1 文を作る（D41 §4.6・表 2-2・表 2-4）。

    記録（実行器が書く `<figures-dir>/<カード>.status.json`。D41 の仮置き 27）は実装 PR 3 の
    `FigureStore.load` で読む（ここで別の形を作らない）。作成中（`running`）→ 「図を作っている」、
    諦めた（`gave_up`）→ 「作るのを諦めた: <最後の試みの結果の識別子>。作り直しは figures-reset」
    （識別子が `RESULTS` に無ければ「不明」）。それ以外（記録が無い・やり直しを待つ `needed`・
    できた `done` なのに台本が無い）と、読めない・形の違う記録・置き場がディレクトリでない・
    カードの識別子が置き場の名前でないときは `None`（読み戻しは「図はまだ無い（作成を待って
    いる）」を出す）。読み戻しを止めない（例外を外へ出さない）。
    """
    try:
        record = FigureStore(figures_dir).load(card_id)
    except (ToolFailure, OSError, RecursionError):
        return None
    if record is None:
        return None
    if record.state == RUNNING:
        return FIGURE_RUNNING
    if record.state == GAVE_UP:
        known = isinstance(record.result, str) and record.result in RESULTS
        return FIGURE_GAVE_UP.format(result=record.result if known else _UNKNOWN_RESULT)
    return None


def load_figure(figures_dir: Path, card_id: str) -> FigureInput:
    """台本 `<figures-dir>/<カード>.figure.yaml` を読む（書き換えない）。

    無ければ図の作成の記録の理由（`figure_status_reason`）を添える。シンボリックリンクや
    ディレクトリは読まず「読めない」とする（カードの読み込みと同じく、ふつうのファイルだけを読む）。
    """
    path = figures_dir / f"{card_id}{FIGURE_SUFFIX}"
    if not path.exists() and not path.is_symlink():
        return FigureInput(status_reason=figure_status_reason(figures_dir, card_id))
    if path.is_symlink() or not path.is_file():
        return FigureInput(unreadable=True)
    try:
        return FigureInput(script=path.read_bytes())
    except OSError:
        return FigureInput(unreadable=True)


def _card_id_of_file(path: Path) -> str:
    """カードのファイル名（`<カードの識別子>.yaml`）の識別子の部分（名前は読み込みが確かめる）。"""
    return path.name[: -len(".yaml")] if path.name.endswith(".yaml") else path.stem


def _figures_dir(args: argparse.Namespace) -> Path:
    figures_dir: Path | None = args.figures_dir
    return figures_dir if figures_dir is not None else args.repo_root / FIGURES_DIR


def _relative(path: Path, root: Path) -> str | None:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _one(card_path: Path, out: Path | None, args: argparse.Namespace) -> int:
    if not card_path.is_file():
        print(f"カードが無い: {card_path}", file=sys.stderr)
        return 2
    raw = card_path.read_bytes()
    relative = _relative(card_path, args.repo_root)
    check = _screen_checker(args.repo_root)(raw, relative) if args.check else None
    figure = load_figure(_figures_dir(args), _card_id_of_file(card_path))
    try:
        readback = build(raw, path=card_path.name, check=check, figure=figure)
    except CardFormatError as exc:
        print(f"カードが書式に合わない（CARD_FORMAT）: {card_path}", file=sys.stderr)
        for problem in exc.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 2
    target = out or args.runs_root / CARDS_DIR / f"{readback.card.card_id}.html"
    _write(target, readback.html)
    print(f"読み戻しを書き出した: {target.resolve()}（説明が無い部品 {len(readback.problems)} 件）")
    return 1 if readback.problems else 0


def is_card_file_name(name: str) -> bool:
    """カードのファイル名（`<カードの識別子>.yaml`）か。終了記録 `<カード>.outcome.yaml` は違う。"""
    return name.endswith(".yaml") and CARD_ID_PATTERN.fullmatch(name[: -len(".yaml")]) is not None


def _all(args: argparse.Namespace) -> int:
    rows: list[IndexRow] = []
    checker = _screen_checker(args.repo_root) if args.check else None
    out_dir = args.runs_root / CARDS_DIR
    figures_dir = _figures_dir(args)
    for place in CARD_PLACES:
        directory = args.repo_root / HYPOTHESES_DIR / place
        for path in sorted(directory.glob("*.yaml")):
            # カードは `<カードの識別子>.yaml` だけ。`done/` の終了記録 `<カード>.outcome.yaml`
            # （`queue.outcome_path`）などカードでないファイルは読まない（Codex 1 巡目）。
            if not is_card_file_name(path.name):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            raw = path.read_bytes()
            relative = f"{HYPOTHESES_DIR}/{place}/{path.name}"
            check = checker(raw, relative) if checker is not None else None
            figure = load_figure(figures_dir, _card_id_of_file(path))
            try:
                readback = build(raw, path=path.name, check=check, figure=figure)
            except CardFormatError as exc:
                rows.append(IndexRow(place, path.name, None, "; ".join(exc.problems)))
                continue
            _write(out_dir / f"{readback.card.card_id}.html", readback.html)
            rows.append(IndexRow(place, path.name, readback))
    viewer_dir = out_dir.parent
    _write(
        out_dir / INDEX_FILE,
        index_page(
            rows,
            progress_href=style.progress_href(viewer_dir, out_dir),
            screens=style.screen_links(viewer_dir, out_dir, page="cards"),
        ),
    )
    written = sum(1 for row in rows if row.readback is not None)
    unreadable = sum(1 for row in rows if row.readback is None)
    missing = sum(1 for row in rows if row.readback is not None and row.readback.problems)
    print(
        f"読み戻しを書き出した: {out_dir.resolve()}（カード {written} 枚・"
        f"読めない {unreadable} 枚・"
        f"説明が無い部品のあるカード {missing} 枚）"
    )
    if unreadable:
        return 2
    return 1 if missing else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.cards.readback",
        description="仮説カードの読み戻し（機械の文と配線の図。D30 §4）",
    )
    parser.add_argument("card", type=Path, nargs="?", help="カードの YAML")
    parser.add_argument("--all", action="store_true", help="置き場の全カードと一覧を作る")
    parser.add_argument("--out", type=Path, help="出力の HTML（カード 1 枚のときだけ）")
    parser.add_argument(
        "--runs-root",
        type=Path,
        default=Path("."),
        help="出力の置き場の根（その下の runs/viewer/cards/ に書く）",
    )
    parser.add_argument(
        "--repo-root", type=Path, default=Path("."), help="カードの置き場を持つリポジトリの根"
    )
    parser.add_argument(
        "--figures-dir",
        type=Path,
        default=None,
        help="規則の模式図の台本の置き場（既定: <repo-root>/runs/runner/figures。D41 の仮置き 24）",
    )
    parser.add_argument(
        "--check", action="store_true", help="機械の検査（check と同じ）を当てて章 7 に出す"
    )
    args = parser.parse_args(argv)
    if args.all == (args.card is not None) or (args.all and args.out is not None):
        print(
            "カード 1 枚か --all のどちらか 1 つを指定する（--out はカード 1 枚のとき）",
            file=sys.stderr,
        )
        return 2
    if args.all:
        return _all(args)
    return _one(args.card, args.out, args)


_PAGE: Final = """<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root {
  --bg: #f6f7f9; --panel: #ffffff; --text: #1d2330; --muted: #677085; --line: #dfe3ea;
  --accent: #2f6fdb; --accent-soft: #e8f0fd; --code: #f0f2f5; --warn: #9a5b00;
  --warn-soft: #fdf1dc; --bad: #b42318; --bad-soft: #fde8e6; --machine: #f3f7ff;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #14171d; --panel: #1c2028; --text: #e4e7ee; --muted: #9aa3b5; --line: #2e3442;
    --accent: #7aa7ff; --accent-soft: #22304a; --code: #262b35; --warn: #f0b860;
    --warn-soft: #3a2d14; --bad: #ff8a80; --bad-soft: #3d1d1b; --machine: #1f2736;
  }
}
* { box-sizing: border-box; }
html, body { margin: 0; background: var(--bg); color: var(--text); }
body { font: 14px/1.7 -apple-system, BlinkMacSystemFont, "Hiragino Sans",
  "Hiragino Kaku Gothic ProN", "Noto Sans JP", sans-serif; padding: 16px; max-width: 1100px;
  margin: 0 auto; }
code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px; }
code { background: var(--code); padding: 1px 4px; border-radius: 4px; }
h1 { font-size: 19px; margin: 4px 0; } h2 { font-size: 16px; margin: 0 0 10px; }
h3 { font-size: 14px; margin: 14px 0 6px; }
header, section { background: var(--panel); border: 1px solid var(--line); border-radius: 10px;
  padding: 14px 18px; margin-bottom: 14px; }
.muted { color: var(--muted); }
.note { margin: 6px 0 0; }
.machine { background: var(--machine); border-left: 3px solid var(--accent); padding: 4px 10px;
  border-radius: 4px; }
.headline { font-weight: 600; }
.alt { color: var(--muted); padding: 2px 10px 0 13px; }
.problems { background: var(--bad-soft); color: var(--bad); border-radius: 8px;
  padding: 8px 12px; margin-top: 10px; }
.missing { color: var(--bad); }
nav.screens { display: flex; flex-wrap: wrap; gap: 4px 18px; margin: 0 0 6px; }
nav.screens a, nav.screens span { color: var(--muted); text-decoration: none; padding-block: 6px; }
nav.screens [aria-current] { color: var(--text); font-weight: 700;
  box-shadow: inset 0 -2px var(--text); }
nav.screens span.off { opacity: .6; }
nav.back { margin: 0 0 12px; display: flex; gap: 16px; flex-wrap: wrap; }
nav.back:last-child { margin: 12px 0 0; }
.badge { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 12px;
  font-weight: 600; }
.badge.warn { background: var(--warn-soft); color: var(--warn); }
table { border-collapse: collapse; font-size: 13px; width: 100%; }
th, td { border: 1px solid var(--line); padding: 5px 9px; text-align: left; vertical-align: top; }
thead th { background: var(--code); }
table.kv th { background: var(--code); white-space: nowrap; width: 1%; }
.component { border-top: 1px dashed var(--line); padding: 8px 0; }
.component-head { margin-bottom: 4px; }
ul.params { margin: 6px 0 0; padding-left: 20px; }
pre.request { background: var(--code); padding: 10px; border-radius: 8px; white-space: pre-wrap; }
.wiring-wrap { overflow-x: auto; }
svg.wiring rect { fill: var(--panel); stroke: var(--line); stroke-width: 1.5; }
svg.wiring .comp rect { stroke: var(--accent); }
svg.wiring .role rect { fill: var(--accent-soft); stroke: var(--accent); }
svg.wiring .source rect { fill: var(--code); }
svg.wiring text { fill: var(--text); font-size: 12px; }
svg.wiring .box-sub { fill: var(--muted); font-size: 11px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
svg.wiring line { stroke: var(--muted); stroke-width: 1.2; }
svg.wiring .role-wire line { stroke: var(--accent); stroke-dasharray: 4 3; }
svg.wiring .arrowhead { fill: var(--muted); }
svg.wiring .edge-label { fill: var(--muted); font-size: 10.5px; }
#figures { --sub: var(--muted); --rail: var(--line); }
#figures .figure-reason { margin: 0; color: var(--warn); background: var(--warn-soft);
  border-radius: 8px; padding: 8px 12px; }
#figures .note { margin: 0 0 12px; color: var(--muted); }
__FIGURES_CSS__</style>
<script>
// 研究の画面へ戻る（D30 の仮置き 37）: 別窓で開いた（タブの履歴が 1 つ）ときはタブを閉じて元の
// 研究の画面に戻す。閉じられないとき・同じタブで開いたとき・埋め込みの中では研究の画面へ移る。
document.addEventListener("click", (event) => {
  const link = event.target instanceof Element ? event.target.closest("a[data-back]") : null;
  if (!link || window.top !== window.self || window.history.length > 1) return;
  event.preventDefault();
  window.close();
  setTimeout(() => { window.location.href = link.href; }, 200);
});
</script>
</head>
<body>
__BODY__
</body>
</html>
""".replace("__FIGURES_CSS__", FIGURES_CSS.lstrip("\n"))


if __name__ == "__main__":
    raise SystemExit(main())
