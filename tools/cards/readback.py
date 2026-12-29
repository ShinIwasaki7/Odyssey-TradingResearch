"""仮説カードの読み戻し（D30 §4、実装 PR 5）: カードから機械的に日本語の説明と配線の図を作る。

人間はカードの YAML を読まずに、この画面だけでカードを確かめる。**AI を呼ばない**。同じカード
からはいつも同じバイト列の HTML を作る（時刻などを埋め込まない。テスト R1）。

章立て（D30 §4.3。上から読む順）:

0. 規則の図（D41 §4.6、仮置き 24。D41 実装 PR 4）: 最初の章の前（`#figures`）に、規則の模式図
   3 つ（市場の状態・入る合図・出口）と番号つきの説明を出す。図の中身（台本）は AI のエージェント
   （図の書き手）が書き、Voyager Research Engine が `<figures-dir>/<カード>.figure.yaml` に置く。
   ここでは台本を描く前に機械の検査（`tools.cards.figure_script.check`。台本の `card_sha256` は
   書き換えず、今のカードと比べる）に通し、通ったものだけを決まった描くツール
   （`tools.cards.figures`）で SVG にする。描けないときは理由の 1 文を出す（D41 表 2-2）: 台本が
   無い → 「図はまだ無い（作成を待っている）」、台本の後にカードが変わった → 「カードが台本の後に
   変わった。作り直しを待っている」、検査に落ちた → 「検査に落ちた: <落ちた項目の名前>」。台本が
   無いときは、図の作成の記録（Voyager Research Engine が書く `<カード>.status.json`。D41 の仮置き
   27。読み方は実装 PR 3 の `tools.ops.research_runner.figure_store`）に応じて、作成中 → 「図を
   作っている」、諦めた → 「図を作るのを諦めた（理由: <理由の言葉>）。作り直すには、メインの
   worktree で次のコマンドを実行する: … figures-reset <カード>」（D43 §9 の決定 16・17）、それ以外
   （記録が無い・やり直しを待つ・読めない記録）→ 「図はまだ無い（作成を待っている）」（D41 §4.6・
   表 2-2 の「台本が無い」の行・表 2-4）。台本があるときは記録を見ず、台本の状態（一致・不一致・
   検査に落ちた）だけで決める。
1. ひとことで: 部品の短い名前の並び・通貨・向き・時間足と、「Entry の条件」「Exit の条件」。
2. 役割ごとの文: 役割の部品から配線を遡り、部品ごとの文とパラメータの説明。交差を見る部品は
   決まった言い換えを並べる（仮置き 12）。
3. 待ち・期限・同時の数。
4. 探索する値: 格子の軸と全試行の組み合わせ。
5. 配線の図（§4.6）。
6. 人間の原文（`request`。版 1 なら「原文の項目が無い」）と、カードに書かれた文（機械の文では
   ない）。「なぜ儲かるはずか」として種類の札と理由の欄の 3 つの文（版 3。版 1・2 は「理由の欄が
   無い」。D47 §3.5、決定 D47-1・D47-P11）。
7. `rule` の数の対応（§4.4）と機械の検査の結果（`--check` のときだけ呼ぶ。既定は「未実行」）。
   不合格の理由は識別子でなく言葉で出す（D43 §9.2 の決定 18・19。`_CHECK_REASON_WORDS`）。その下の
   細かい説明の行も、設計書の番号や英字の項目名を外した画面の言葉にする（D43 §9.3。決定 21。
   `_DETAIL_WORDS`）。検査のツールの文と `check` コマンドの出力は変えない。

段の一覧（D45 §4.2・§19）: 書式の版 4 のカードと、段の別のファイル
（`research/hypotheses/stages/<カード>.yaml`）のある固定済みのカードには、章 5 の後に章
「段の一覧」を出す。段の名前・理由と、カードの戦略からの差（操作の並び）を言葉にしたもの。段の欄も別のファイルも
無いカードのページは変わらない。

使い方（リポジトリのルートディレクトリで）::

    uv run python -m tools.cards.readback research/hypotheses/queue/<カード>.yaml
    uv run python -m tools.cards.readback --all --runs-root <保存先>

- 台本の保存先: `--figures-dir`（既定は `<repo-root>/runs/runner/figures`。D41 の仮置き 10・24）。
  台本は読むだけで書き換えない。同じカードと同じ台本からは同じバイト列（R1）。
- 出力: 既定は `<runs-root>/runs/viewer/cards/<カード>.html`（git 管理外。仮置き 10）。
  `--all` は `<repo-root>/research/hypotheses/` の `queue/`・`taken/`・`done/` の全カードを書く。
- **画面の呼び名は「詳しい説明」**（D43 §6.1、実装 PR 1）: 見出しは「詳しい説明 — <表示名>」
  （表示名は `英字の名前（通貨ペア）`。`tools.viewer.names`）で、その下に小さくカードの識別子と
  実験の名前を出す。口は「立案者: 岩﨑 / AI」と出す（カードの値 `mouth` は変えない）。章の中身は
  変えない（章 1 の見出し「ひとことで」も残す。D43 の仮置き 32）。
- **上の帯**（D43 §3・§6.1、実装 PR 1）: ページの最上部に全ページ共通の上の帯
  （`tools.viewer.style.top_bar`。今いるタブは「戦略と結果」）を置く。「戦略と結果」は 1 つの研究の
  画面（写しの画面があれば写しの画面。D41 §6）を、「進行状況」は手元の画面の隣を指し、ページは
  **あるかどうかだけ**を見る。右端は空（同じカードから同じバイト列を作る決まり R1 を保つため。
  D43 の仮置き 10）。戻る用のリンク（「← カードの一覧へ戻る」「← 研究の画面へ戻る」とタブを閉じる
  スクリプト）は置かない（D43 の決定 10）。
- **カードの一覧のページはやめた**（D43 §6.2、仮置き 31）: `--all` は一覧のページ
  （`cards/index.html`）を書かず、前に書いたそのファイルがあれば消す（ツールが自分で書いた出力
  だけを消す）。標準出力（保存先と件数）は今のまま。
- 終了コード: 0 = 作れた、1 = 説明が無い部品（カタログに無い部品を含む）がある（推測の文は
  書かない。仮置き 11）、2 = 入力の誤り（カードが無い・書式に合わない）。
- 標準出力は保存先と件数だけ。カードと部品の説明だけを読み、成績を読まない（ADR-0041 第2項。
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
    IDEA_KINDS,
    RATIONALE_LABELS,
    Card,
    CardFormatError,
    parse_card,
    strategy_values,
)
from tools.ops.hypothesis_cards.repo import CARD_PLACES, HYPOTHESES_DIR, ToolFailure
from tools.ops.hypothesis_cards.stage_format import Stage
from tools.ops.hypothesis_cards.stages import (
    CONFIRMATION_NOTE,
    STAGE_REASON_WORDS,
    STALE_NOTE,
    StageFileError,
    StageResult,
    parse_stage_file,
    stage_file_path,
)
from tools.ops.research_runner.figure_store import GAVE_UP, RESULTS, RUNNING, FigureStore
from tools.viewer import style
from tools.viewer.names import card_strategy_name, describe_ref

__all__ = [
    "CARDS_DIR",
    "FIGURES_DIR",
    "FIGURE_FAILED",
    "FIGURE_GAVE_UP",
    "FIGURE_MISMATCH",
    "FIGURE_RUNNING",
    "FIGURE_SUFFIX",
    "FIGURE_WAITING",
    "OLD_INDEX_FILE",
    "FigureInput",
    "Readback",
    "build",
    "card_conditions",
    "card_page",
    "figure_status_reason",
    "figures_section",
    "load_figure",
    "load_stage_file",
    "main",
    "page_bar",
    "rule_numbers",
]

#: 読み戻しの保存先（`<runs-root>` からの相対。研究の画面 `runs/viewer/index.html` の隣）。
CARDS_DIR: Final = "runs/viewer/cards"
_NUMBER: Final = re.compile(r"[0-9]+(?:\.[0-9]+)?")
#: やめたカードの一覧のページ（`--all` が前に書いたもの。今は書かず、あれば消す。D43 §6.2）。
OLD_INDEX_FILE: Final = "index.html"
#: 規則の模式図の台本の保存先（`<repo-root>` からの相対。Voyager Research Engine が置く。D41 の
#: 仮置き 10）と、台本のファイル名の末尾（`<カード>.figure.yaml`）。
FIGURES_DIR: Final = "runs/runner/figures"
FIGURE_SUFFIX: Final = ".figure.yaml"
#: 図を描けないときに図の場所に出す理由の 1 文（D41 §4.6・表 2-2）。
FIGURE_WAITING: Final = "図はまだ無い（作成を待っている）"
FIGURE_MISMATCH: Final = "カードが台本の後に変わった。作り直しを待っている"
FIGURE_FAILED: Final = "検査に落ちた: {items}"
#: 台本が無いときに、図の作成の記録（`<カード>.status.json`）に応じて出す理由の 1 文（D41 §4.6）。
FIGURE_RUNNING: Final = "図を作っている"
#: 諦めたときの文（D43 §9 の決定 16・17）。結果の識別子と作り直しのコマンドの名前だけを出さず、
#: 何が起きたか（理由の言葉）と、人間が次に打つコマンド（そのカードの識別子入り。手順は
#: `tools/ops/research_runner/cli.py` の `figures-reset`。D41 の仮置き 28）を書く。
FIGURE_GAVE_UP: Final = (
    "図を作るのを諦めた（理由: {reason}）。作り直すには、メインの worktree で次のコマンドを"
    "実行する: uv run python -m tools.ops.research_runner figures-reset {card}"
)
#: 諦めた記録の結果の識別子（`figure_store.RESULTS` の鍵）を画面に出す言葉。言葉は
#: `figure_store.RESULTS` の説明に合わせ、画面の言葉（プログラムの名前は「Voyager Research
#: Engine」、エージェントは「AI の図の書き手」。D43 §9・仮置き 18 と、人間の決定 2026-12-29）に
#: した。鍵は `RESULTS` と同じ（テストで確かめる）。
_GAVE_UP_WORDS: Final = {
    "FIGURE_DONE": "できた",
    "FIGURE_CHECK_FAILED": "台本が機械の検査に落ちた",
    "FIGURE_QUESTION": "規則の読み方が割れて、AI の図の書き手が台本を書かずに問いを返した",
    "FIGURE_WORKER_FAILED": (
        "AI の図の書き手が台本を出さずに終わった（時間切れ・回数の上限・出力の形など）"
    ),
    "FIGURE_WORKER_LOST": (
        "AI の図の書き手が結果を残さずに消えた（Voyager Research Engine の再起動など）"
    ),
    "FIGURE_BOUNDARY_BROKEN": "AI の図の書き手の後に、読むだけのはずの材料の写しが変わっていた",
    "FIGURE_LAUNCH_FAILED": "AI の図の書き手を起動できなかった",
}
#: 諦めた記録の結果の識別子が `figure_store.RESULTS` に無いときに出す語。
_UNKNOWN_RESULT: Final = "不明"
_SHA256_FORM: Final = re.compile(r"[0-9a-f]{64}")


#: 検査を当てずに作ったとき（`--check` なし。ふだんの画面）の文（D43 §9.2 の決定 19）。コマンドの
#: 名前と「理由の識別子」の語を出さない。後半は、Voyager Research Engine がカードを取り出した
#: 直後に同じ検査（`screen_card`。`research_runner/runner.py` の `_c1_screen`、D25 §3.5）を
#: 当てる事実。
_CHECK_NOT_RUN: Final = (
    "未実行（このページは、ふだんは機械の検査を当てずに作ります。カードを取り出すときに、"
    "Voyager Research Engine が同じ検査を当てます）"
)

#: カードの機械の検査（`tools.ops.hypothesis_cards.screening.screen_card`。D25 §3.5 の検査
#: 1〜7・5b）の不合格の理由の識別子を、7 章の「不合格: …」に出す言葉（D43 §9.2 の決定 18・19）。
#: 言葉は D25 §3.5 の表の検査の文に合わせ、決定 17 の決まり（識別子を添えない・「です・ます」で
#: 文末の「。」なし）にそろえた。鍵は `screening` の `CARD_*` と同じ（テストで確かめる。
#: 理由が足されたらテストが落ちる）。
#: 表に無い理由は識別子のまま出す。60 本と 4〜6 は `history.HISTORY_LIMIT_DAILY_BARS` と
#: `screening.GRID_TRIALS` の値（テストで照らす）。
_CHECK_REASON_WORDS: Final = {
    "CARD_FORMAT": (
        "カードの書き方が決まりに合わないか、同じ識別子のカード・実験・戦略が既にあります"
    ),
    "CARD_COMPONENT_UNKNOWN": "部品が部品のカタログに無いか、部品の版が合いません",
    "CARD_HISTORY_TOO_LONG": (
        "部品が見る過去の長さ（履歴窓）が、日足に直して 60 本を超えるか、日足に直せません"
    ),
    "CARD_GRID_SIZE": (
        "探索する値の組み合わせ（試行）の数が 4〜6 でないか、研究ポリシーが決める試行の上限を"
        "超えます"
    ),
    "CARD_EVIDENCE_UNLIKELY": "カード自身が、証拠の要件に届きそうにないと見込んでいます",
    "CARD_COMPONENT_UNCONNECTED": (
        "どの役割にも、取引機会を有効に保つ条件にもつながっていない部品があります"
    ),
    "CARD_DUPLICATE_RULE": "既にある戦略やカードと、規則（部品の組み合わせと接続）が同じです",
    "CARD_PREREG_REJECTED": (
        "カードから作った事前登録が、読み込み・照合・コンパイル・複雑さの上限の検査を通らないか、"
        "戦略の部品の接続が成り立ちません"
    ),
}
#: 検査のツールや環境が失敗して検査を呼べなかったとき（`ToolFailure`）の括弧の中の言葉（D43 §9.2 の
#: 決定 18・19）。ツールの文（例外の文）はこの後ろに今までどおり付ける。
_CHECK_TOOL_FAILURE: Final = "検査のツールか環境の失敗で、カードの中身の不合格ではありません"

#: 7 章の細かい説明の行（検査のツールが返す `problems`。「不合格: …」の行の下に 1 行ずつ）に出る
#: 文の型（検査のツールの元の文。`{名前}` はツールが埋める所）→ 画面に出す文（D43 §9.3。決定 21）。
#:
#: 7 章に出うるのは、書式の検査（検査 1。`card.py`）を通ったカードの、検査 1 の同じ識別子の照合と
#: 検査 2〜7・5b（`screening.py`）と、戦略の接続の文（`normalize.py`。「戦略の接続が成り立たない
#: （…）」の括弧の中）の文だけ（書式に合わないカードは、詳しい説明のツールがページを作らない。
#: `build`）。そのうち設計書・決定・仮置き・事前検査の番号や、英字の状態名・項目名を含む文だけを
#: 表に置き、決定 17 の決まり（「です・ます」・文末の「。」なし・番号を出さない）にそろえる。数・
#: パス・使用箇所の名前など文の中身は変えない。カードを直すときに要る英字の項目名と値
#: （`reaches_floor`・`UNLIKELY` など）は、言葉の後ろの括弧に添える。`{inner}` はこの表をもう一度
#: 当て、ほかはツールの値のまま入れる。
#: 内部の名前を含まない文と表に無い文は、元の文のまま出す（動きを変えない）。元の文の型がすべて
#: 表か「そのまま」にあることはテストが照らす（ツールの文が変わったらテストが落ちる）。検査の
#: ツールの文と `check` コマンドの出力は変えない。
_DETAIL_WORDS: Final[tuple[tuple[str, str], ...]] = (
    # --- 検査 3〜7・5b（`screening.py`） ---
    (
        "格子の試行の数が 4〜6 でない（決定 99）",
        "探索する値の組み合わせ（試行）の数が 4〜6 ではありません",
    ),
    (
        "試行の数が研究ポリシーの上限を超える（事前検査 P7）",
        "試行の数が研究ポリシーの上限を超えます",
    ),
    ("試行 {index} の複雑さが上限の外（事前検査 P6）", "試行 {index} の複雑さが上限の外です"),
    (
        "証拠の要件に届く見込みが UNLIKELY（仮置き 7）",
        "証拠の要件に届く見込み（reaches_floor）に「届きそうにない」（UNLIKELY）と書かれています",
    ),
    ("戦略の接続が成り立たない（{inner}）", "戦略の接続が成り立たない（{inner}）"),
    # --- 戦略の接続（`normalize.py`。上の行の括弧の中に出る） ---
    ("使用箇所に `instance_id` が無い", "使用箇所に識別子（instance_id）がありません"),
    (
        "使用箇所 {name} の `inputs` が mapping でない",
        "使用箇所 {name} の入力（inputs）が、項目と値の組の形ではありません",
    ),
    (
        "使用箇所 {name} の `triggers` が並びでない",
        "使用箇所 {name} の起動の合図（triggers）が並びではありません",
    ),
    (
        "`components` が mapping の並びでない",
        "部品の並び（components）が、項目と値の組の並びではありません",
    ),
    ("`roles` が mapping でない", "役割（roles）が、項目と値の組の形ではありません"),
)
_PLACEHOLDER: Final = re.compile(r"\{([a-z]+)\}")


def _detail_pattern(source: str) -> re.Pattern[str]:
    """元の文の型（`{名前}` の所にツールが値を埋める）を、文の全体に当てる正規表現にする。"""
    parts = _PLACEHOLDER.split(source)
    return re.compile(
        "".join(
            re.escape(part) if index % 2 == 0 else f"(?P<{part}>.+?)"
            for index, part in enumerate(parts)
        ),
        re.DOTALL,
    )


_DETAIL_RULES: Final = tuple((_detail_pattern(source), screen) for source, screen in _DETAIL_WORDS)


def _detail_words(problem: str) -> str:
    """検査のツールが返す細かい説明の 1 行を、画面の言葉にする（D43 §9.3。決定 21）。

    表（`_DETAIL_WORDS`）の型に当たらない文は、元の文のまま返す（動きを変えない）。
    """
    for pattern, screen in _DETAIL_RULES:
        matched = pattern.fullmatch(problem)
        if matched is not None:
            values = {
                name: _detail_words(value) if name == "inner" else value
                for name, value in matched.groupdict().items()
            }
            return screen.format(**values)
    return problem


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
    """章 1 の「Entry の条件」「Exit の条件」と同じ文（トレードの図の規則の欄が使う。テスト R7）。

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


#: 段の別のファイルを読めないときの 1 文。
STAGE_FILE_UNREADABLE: Final = "段の一覧のファイルを読めないか、このカードのものでない。"


def _stage_operation(operation: Mapping[str, object], names: Mapping[str, str]) -> str:
    """段の操作 1 つを言葉にする（部品の短い名前と使用箇所の名前）。"""

    def called(instance: object) -> str:
        name = names.get(str(instance))
        return f"「{name}」（{instance}）" if name else f"{instance}"

    def source(value: object) -> str:
        text = str(value)
        if text.startswith("output:"):
            instance, _, port = text[len("output:") :].partition(".")
            return f"{called(instance)}の出力 {port}"
        return describe_ref(text)

    kind = operation["op"]
    if kind == "remove_component":
        return f"{called(operation['instance'])}を外す"
    if kind == "rewire_input":
        sources = operation["sources"]
        listed = "、".join(source(item) for item in sources) if isinstance(sources, tuple) else ""
        return f"{called(operation['instance'])}の入力 {operation['input']} を {listed} につなぐ"
    if kind == "set_parameter":
        value = operation["value"]
        written = _value(value["value"]) if isinstance(value, Mapping) else ""
        return f"{called(operation['instance'])}の {operation['parameter']} を {written} にする"
    component = operation["component"]
    instance = component["instance_id"] if isinstance(component, Mapping) else ""
    return f"いつも成り立つ条件（{instance}）を足す"


def _stages_html(card: Card, text: StrategyText, stage_file: bytes | None) -> str:
    """章「段の一覧」（D45 §19）。段の欄も別のファイルも無いカードは空文字列。"""
    stages: tuple[Stage, ...] | None = card.stages
    body = ""
    if card.no_stages_reason is not None:
        body = f"<p>段は無い。理由: {_esc(card.no_stages_reason)}</p>"
    elif stages is None and stage_file is not None:
        try:
            listed = parse_stage_file(stage_file)
        except StageFileError:
            listed = None
        if (
            listed is None
            or listed.card_id != card.card_id
            or listed.card_sha256 != card_sha256(card.raw)
        ):
            body = f"<p class='missing'>{_esc(STAGE_FILE_UNREADABLE)}</p>"
        else:
            stages = listed.stages
    if stages is not None:
        components = [item for _, items in text.roles for item in items] + list(text.unreached)
        names = {item.instance: item.name for item in components if item.name is not None}
        rows = "".join(
            f"<tr><td>{number}</td><td>{_esc(stage.name)}</td><td>{_esc(stage.reason)}</td><td><ul>"
            + "".join(f"<li>{_esc(_stage_operation(op, names))}</li>" for op in stage.operations)
            + "</ul></td></tr>"
            for number, stage in enumerate(stages)
        )
        body = (
            "<table><thead><tr><th>段</th><th>名前</th><th>理由</th>"
            f"<th>カードの戦略からの差</th></tr></thead><tbody>{rows}</tbody></table>"
        )
    if not body:
        return ""
    return (
        "<section id='stages'><h2>段の一覧（入る条件を減らした、より単純な戦略）</h2>"
        "<p class='muted'>部品を 1 つずつ足すと何が変わるかを比べるための戦略。単純な段から順に"
        f"並ぶ。名前と理由は、カードを書いた者が結果を見る前に書いた文。判定には使わない。</p>{body}"
        "</section>"
    )


#: 章 6 の「なぜ儲かるはずか」の見出しと、理由の欄の無いカードの 1 文（D47 §3.5・§10）。
REASON_HEADING: Final = (
    "なぜ儲かるはずか（理由の欄と種類の札。結果を見る前に書いた文。判定には使わない）"
)
NO_REASON_TEXT: Final = "理由の欄が無い（書式の版 1・2 のカード）。"


def _reason_html(card: Card) -> str:
    """章 6 の「なぜ儲かるはずか」（D47 §3.5、決定 D47-1・D47-P11）。"""
    if card.rationale is None or card.idea_kind is None:
        return f"<h3>{_esc(REASON_HEADING)}</h3><p class='missing'>{_esc(NO_REASON_TEXT)}</p>"
    rows = [("案の種類（idea_kind）", IDEA_KINDS[card.idea_kind])] + [
        (f"{RATIONALE_LABELS[key]}（rationale.{key}）", text)
        for key, text in card.rationale.items()
    ]
    body = "".join(f"<tr><th>{_esc(k)}</th><td>{_esc(v)}</td></tr>" for k, v in rows)
    return (
        f"<h3>{_esc(REASON_HEADING)}</h3>"
        f"<table class='kv written reason'><tbody>{body}</tbody></table>"
    )


def _texts_html(card: Card) -> str:
    if card.request is not None:
        request = f"<pre class='request'>{_esc(card.request)}</pre>"
    elif card.schema_version == 1:
        request = "<p class='missing'>原文の項目が無い（書式の版 1 のカード）。</p>"
    else:
        # 版 3 の AI の口（原文は人間の口のカードだけの項目。D47 §3.2）。
        request = "<p class='missing'>原文の項目が無い（AI が書いたカード）。</p>"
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
        f"{_reason_html(card)}"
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
        "<p class='muted'>意味が合っているかは機械では判定しない。章 2「役割ごとの文」と章 6"
        "「人間の原文と、カードに書かれた文」を並べて、人が見比べる。</p>"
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
    absent_label: bool = False,
) -> str:
    """規則の図の章（`#figures`。D41 §4.6・表 2-2）。同じカードと同じ台本から同じ文字列。

    `absent_label` は `figures_html` に渡す（研究の画面の戦略のページだけが真。詳しい説明の
    ページは偽のまま）。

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
                "<p class='note'>この章の図と説明の文は、AI のエージェント（図の書き手）が"
                "書いた台本を、機械の検査に通してから決まったツールが描いた。値動きはすべて架空"
                "（足の番号と 0〜100 の目盛り）で、実在の値を使っていない。</p>"
                f"{figures_html(script, absent_label=absent_label)}"
            )
    return f"<section id='figures'><h2>規則の図</h2>{body}</section>"


def page_bar(progress: str | None = None, results: str | None = None) -> str:
    """詳しい説明のページの上の帯（今いるタブは「戦略と結果」、右端は空。D43 §6.1）。"""
    return style.top_bar(current="results", progress=progress, results=results)


def _bar_for(out_dir: Path) -> str:
    """`out_dir`（`<研究の画面のフォルダ>/cards`）に書くページの上の帯。行き先はあるかどうか
    だけを見る（D43 §3.1）。「戦略と結果」は、その画面が 1 つの研究の画面なら、まだファイルが
    無くても張る（研究の画面はこのページの後に作るため。D41 §6 の今の動きと同じ）。"""
    viewer_dir = out_dir.parent
    return page_bar(
        style.progress_href(viewer_dir, out_dir),
        style.results_href(viewer_dir, out_dir, own_always=True),
    )


def card_page(
    card: Card,
    text: StrategyText,
    *,
    catalog: ComponentRegistry = INITIAL_CATALOG,
    check: tuple[str, ...] | None = None,
    figures: str = "",
    bar: str | None = None,
    stage_file: bytes | None = None,
) -> str:
    """カード 1 枚の詳しい説明の HTML（同じ入力から同じバイト列）。

    `figures` は最初の章の前に置く規則の図の章（`figures_section` の出力）。`bar` は上の帯
    （`page_bar`。既定は行き先の無い帯）。
    """
    problems = (
        "<div class='problems'><strong>説明を出せない部品がある（推測の文は書かない）</strong><ul>"
        + "".join(f"<li>{_esc(item)}</li>" for item in text.problems)
        + "</ul></div>"
        if text.problems
        else ""
    )
    name = card_strategy_name(card.card_id, card.symbol)
    body = "".join(
        [
            f"<header><h1>詳しい説明 — {_esc(name.label)}</h1>"
            f"<p class='muted ids'>カードの識別子 <code>{_esc(card.card_id)}</code>・実験の名前 "
            f"<code>{_esc(card.experiment_id)}</code></p>"
            f"<p class='muted'>立案者: {_esc(name.planner)}・"
            f"書式の版 {card.schema_version}</p>"
            "<p class='note'>この画面の 1〜5 の文と図は、カードと部品の説明から機械が作った"
            "（AI は書いていない）。同じカードからは同じ文が出る。章の前の「規則の図」だけは、"
            "AI のエージェントが書いた台本を機械の検査に通してから描いた。</p>"
            f"{problems}</header>",
            figures,
            _summary_html(card, text),
            _roles_html(text),
            "<section id='waiting'><h2>3. 待ち・期限・同時の数</h2>"
            f"{_lines_table(text.waiting, 'waiting')}</section>",
            _grid_html(card),
            "<section id='wiring'><h2>5. 配線の図</h2><div class='wiring-wrap'>"
            f"{wiring_svg(card.strategy, catalog=catalog)}</div></section>",
            _stages_html(card, text, stage_file),
            _texts_html(card),
            _numbers_html(card, check),
        ]
    )
    return (
        _PAGE.replace("__TITLE__", _esc(f"詳しい説明 {name.label}"))
        .replace("__BAR__", page_bar() if bar is None else bar)
        .replace("__BODY__", body)
    )


def build(
    raw: bytes,
    *,
    path: str | None = None,
    catalog: ComponentRegistry = INITIAL_CATALOG,
    check: tuple[str, ...] | None = None,
    figure: FigureInput | None = None,
    bar: str | None = None,
    stage_file: bytes | None = None,
) -> Readback:
    """カードのバイト列から詳しい説明を作る（書式に合わなければ `CardFormatError`）。

    `figure` は規則の模式図の材料（`load_figure`）。`None` は台本が無いのと同じ。`bar` は上の帯
    （`page_bar`。`None` は行き先の無い帯）。`stage_file` は固定済みのカードの段の一覧の別の
    ファイル（`load_stage_file`。無ければ `None`）。
    """
    card = parse_card(raw, path=path)
    text = describe_strategy(card.strategy, axes=_axes(card), catalog=catalog)
    figures = figures_section(raw, figure or FigureInput(), card_id=card.card_id, catalog=catalog)
    page = card_page(
        card, text, catalog=catalog, check=check, figures=figures, bar=bar, stage_file=stage_file
    )
    return Readback(card, text, page)


# --- コマンド ----------------------------------------------------------------------------------


def _stage_check_words(stage: StageResult) -> str:
    """段 1 つの検査の結果（作れない段があっても、カードは合格のまま。D45 §19）。"""
    head = f"段 {stage.number}「{stage.name}」: "
    if stage.reason is not None:
        return f"{head}作れません（{STAGE_REASON_WORDS[stage.reason]}）"
    notes = [STALE_NOTE] if stage.stale_sources else []
    notes += [CONFIRMATION_NOTE] if stage.confirmation_changed else []
    return f"{head}作れます" + "".join(f"（注意: {note}）" for note in notes)


def load_stage_file(repo_root: Path, card_id: str) -> bytes | None:
    """固定済みのカードの段の一覧の別のファイル（ふつうのファイルが無ければ `None`）。"""
    path = repo_root / stage_file_path(card_id)
    return path.read_bytes() if path.is_file() and not path.is_symlink() else None


def _screen_checker(repo_root: Path) -> Checker:
    """`check` コマンドと同じ検査（D25 §3.5 の検査 1〜7・5b）を当てる関数。

    不合格の理由は識別子でなく言葉（`_CHECK_REASON_WORDS`。表に無ければ識別子のまま）で出し、
    検査のツールが返す細かい説明（`problems`）はその後ろに、画面の言葉（`_DETAIL_WORDS`。
    D43 §9.3。表に無い文は元の文のまま）にして並べる。検査を呼べなかったときも
    識別子（`TOOL_FAILURE`）を出さない（D43 §9.2 の決定 18・19）。検査そのものと合否は変えない。
    """
    from tools.ops.hypothesis_cards.repo import DirView, ToolFailure
    from tools.ops.hypothesis_cards.screening import screen_card

    def checker(raw: bytes, relative: str | None) -> tuple[str, ...]:
        try:
            result = screen_card(DirView(repo_root), raw, path=relative)
        except ToolFailure as exc:
            return (f"検査を呼べなかった（{_CHECK_TOOL_FAILURE}: {exc}）",)
        reason = result.reason
        if reason is None:
            return ("合格", *(_stage_check_words(stage) for stage in result.stages or ()))
        return (
            f"不合格: {_CHECK_REASON_WORDS.get(reason, reason)}",
            *(_detail_words(problem) for problem in result.problems),
        )

    return checker


def figure_status_reason(figures_dir: Path, card_id: str) -> str | None:
    """図の作成の記録から、台本が無いときの理由の 1 文を作る（D41 §4.6・表 2-2・表 2-4）。

    記録（Voyager Research Engine が書く `<figures-dir>/<カード>.status.json`。D41 の仮置き 27）は
    実装 PR 3 の `FigureStore.load` で読む（ここで別の形を作らない）。作成中（`running`）→
    「図を作っている」、諦めた（`gave_up`）→ 「図を作るのを諦めた（理由: <最後の試みの結果の
    言葉>）。作り直すには、メインの worktree で次のコマンドを実行する: uv run python -m
    tools.ops.research_runner figures-reset <カード>」（言葉は `_GAVE_UP_WORDS`。識別子が `RESULTS`
    に無ければ「不明」）。それ以外（記録が無い・やり直しを待つ `needed`・できた `done` なのに台本が
    無い）と、読めない・形の違う記録・保存先がディレクトリでない・カードの識別子が保存先の名前で
    ないときは `None`（読み戻しは「図はまだ無い（作成を待っている）」を出す）。読み戻しを
    止めない（例外を外へ出さない）。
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
        result = record.result
        reason = _UNKNOWN_RESULT
        if isinstance(result, str) and result in RESULTS:
            reason = _GAVE_UP_WORDS.get(result, _UNKNOWN_RESULT)
        return FIGURE_GAVE_UP.format(reason=reason, card=card_id)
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
    out_dir = (out.parent if out is not None else args.runs_root / CARDS_DIR).resolve()
    try:
        readback = build(
            raw,
            path=card_path.name,
            check=check,
            figure=figure,
            bar=_bar_for(out_dir),
            stage_file=load_stage_file(args.repo_root, _card_id_of_file(card_path)),
        )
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
    written = unreadable = missing = 0
    checker = _screen_checker(args.repo_root) if args.check else None
    out_dir = args.runs_root / CARDS_DIR
    bar = _bar_for(out_dir.resolve())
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
                stage_file = load_stage_file(args.repo_root, _card_id_of_file(path))
                readback = build(
                    raw,
                    path=path.name,
                    check=check,
                    figure=figure,
                    bar=bar,
                    stage_file=stage_file,
                )
            except CardFormatError as exc:
                unreadable += 1
                print(
                    f"カードが書式に合わない（CARD_FORMAT）: {relative}: "
                    + "; ".join(exc.problems),
                    file=sys.stderr,
                )
                continue
            _write(out_dir / f"{readback.card.card_id}.html", readback.html)
            written += 1
            missing += int(bool(readback.problems))
    # やめたカードの一覧のページ（D43 §6.2、仮置き 31）: 前に書いたものがあれば消す（ふつうの
    # ファイルだけ。古いページからの行き来を残さない）。
    old_index = out_dir / OLD_INDEX_FILE
    if old_index.is_file() and not old_index.is_symlink():
        old_index.unlink()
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
    parser.add_argument("--all", action="store_true", help="保存先の全カードの詳しい説明を作る")
    parser.add_argument("--out", type=Path, help="出力の HTML（カード 1 枚のときだけ）")
    parser.add_argument(
        "--runs-root",
        type=Path,
        default=Path("."),
        help="出力の保存先のルートディレクトリ（その下の runs/viewer/cards/ に書く）",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="カードの保存先を持つリポジトリのルートディレクトリ",
    )
    parser.add_argument(
        "--figures-dir",
        type=Path,
        default=None,
        help="規則の模式図の台本の保存先（既定: <repo-root>/runs/runner/figures。D41 の仮置き 24）",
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
  "Hiragino Kaku Gothic ProN", "Noto Sans JP", sans-serif; }
.page { padding: 16px; max-width: 1100px; margin: 0 auto; }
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
__FIGURES_CSS____TOP_BAR_CSS__</style>
</head>
<body>
__BAR__
<div class="page">
__BODY__
</div>
</body>
</html>
""".replace("__FIGURES_CSS__", FIGURES_CSS.lstrip("\n")).replace(
    "__TOP_BAR_CSS__", style.TOP_BAR_CSS.lstrip("\n")
)


if __name__ == "__main__":
    raise SystemExit(main())
