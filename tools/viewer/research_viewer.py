"""研究の画面（戦略と結果）: 一覧のページと、戦略ごとの戦略のページ（戦略・結果・診断・版の比較）を
書く。

2026-10-27 の人間の指示（設計書は作らず、画面を見ながら直す）による表示のツールで、成果物から
作る表示であり正本ではない。正本は実験の版のディレクトリの記録票・結末記録・`report.md`。
2026-12-14 の人間の決定で、一覧のページ → 戦略のページの形にした（D43 §5、実装 PR 2）。

- **読むもの**: `<runs-root>/runs/experiments/<名前>/v<版>/` の記録票（`experiment_manifest.json`。
  実行のときの実験設定と戦略宣言の全文を持つ）・結末記録（`experiment_outcome.json`）・レポート
  （`report.md`）・実行の包みが書く時刻と終了コードのファイル。まだ実行していない版は
  `<repo-root>/configs/experiments/` の実験設定（書式 v2）から、戦略の内容だけを出す。加えて
  （D43 §10）、メインの worktree `<main-root>`（`--main-root`。既定は `--repo-root`。実行の包みは
  実験の worktree を `--repo-root` に渡すので、メインの worktree を別に渡す）のカード
  （`research/hypotheses/` の `queue/`・`taken/`・`done/`）・規則の図の台本と図の作成の記録
  （`runs/runner/figures/`）・Voyager Research Engine の状態の段の名前と通貨（`runs/runner/state/`。
  読むだけ。`tools.viewer.card_states`）。終わり方の記録（`*.outcome.yaml`）・台帳・詳しい説明の
  ページの HTML は開かない。
- **計算し直さない**: 成績の数値は `report.md` を変換して出すだけで、成果物の表（Parquet）は
  開かない（Parquet を開くのは `report.py` と `fs_store` だけ。D01 §5・ADR-0025）。
- **診断の材料**（D48 §8。実装 PR 1 で材料の読み口、実装 PR 2 でタブと画面への組み込み）: 戦略の
  ページの「診断」のタブの材料は `tools.viewer.diagnostics_data` が作り、タブの HTML は
  `tools.viewer.diagnostics_tab` が作る。レポートのある版だけ、版のディレクトリの診断のファイル
  （`search/trade_diagnostics_<組>.json`）を評価の読み口（`fs_store.read_trade_diagnostics`）で
  読み、結末記録のダイジェストと照合する。読んだ材料のキャッシュは画面のフォルダ（`--out` の
  フォルダ）の `diagnostics_cache.json`（git 管理外）に置く。細かい表は `report.md` の「9. 診断」の
  組ごとの小見出し「取引の診断（判定に使わない）」を切り出して使う（画面で表を作り直さない）。
- **出力**（D43 §5.1、仮置き 12・24）: 一覧のページ `<runs-root>/runs/viewer/index.html`
  （`--out`）と、その隣の `strategies/<実験の名前>.html`（戦略ごとに 1 枚。git 管理外）。戦略の
  ページはまず `strategies.next/` に全部書いてから `strategies/` と置き換える（消えた戦略の
  ファイルを残さない）。5 分ごとの処理は `--strategies-next` で書きかけのフォルダを渡し、
  一覧のページと一緒に自分で置き換える。強制終了で残った書きかけ（このツールがプロセス番号を
  入れて作った名前で、そのプロセスがもう無いもの）は、次の公開のときに錠の中で消す
  （`sweep_leftovers`。D43 §5.1 の v0.13 の注記）。CSS と JS は埋め込み、外部へ通信しない。
  標準出力には保存先と件数だけを出し、成績の数値を出さない。
- **読み戻しを探すルートディレクトリ**（`--readback-root`。D41 の仮置き 16、実装 PR 5）: 詳しい説明
  （読み戻し）のファイルの有無は `<readback-root>/runs/viewer/cards/` で見る。既定は `--runs-root`
  と同じ。作業用の写しから作る写しの画面は、5 分ごとの処理（`tools.viewer.progress_page`）が
  `--runs-root <写しのルートディレクトリ> --readback-root runs/viewer_store --out
  runs/viewer_store/runs/viewer/index.next.html`
  で作る（写しの中には書かない）。リンクはページのフォルダからの相対で作る。

使い方（run の後に実行役が実行する。D14 §2.3 の 5）::

    uv run python -m tools.viewer.research_viewer \
        --runs-root <リポジトリ> --repo-root <worktree> --open

表示の決まりごと（PR #102 の仮置き 1〜8。2026-10-27 に人間が 1 件ずつ「このまま」と決定）。設計書を
作らない指示のため、この説明文と PR #102 の本文を記録先にする（仮置き 1 の決定）:

1. 記録先: この説明文と PR #102 の本文。run の手順だけを D14 §2.3 に置く。
2. 一覧に出す未実行の版: 既に実行のある実験名の、未実行の版だけ（新しい仮説の事前登録だけの実験は、
   最初の run まで出ない）。**D43 により（2026-12-14）**: カード（待ち・進行中・終わった）の実験の
   名前の事前登録の版も出す。待ち・進行中のカードは版が無くても一覧の行と戦略のページになる
   （D43 §5.3、仮置き 23）。カードからでも実行した版からでもない事前登録だけの実験は今のまま出ない。
3. 判定の印: 組の判定（結末記録の `search.combined.verdict`）だけ。両組で割れたら「両組で判定が
   割れた」を足す（一覧では判定の文の後ろに「（両組で割れた）」。D43 の仮置き 16）。色は満たす=緑、
   満たさない=赤、証拠不足・判定できない=橙。
4. 部品の入力・動くときの訳語: `describe_ref`・`_trigger_text` の訳（元の文字はマウスを重ねると
   出る）。
5. pip の大きさ: 執行の系列の銘柄が円の組なら 0.01、それ以外は 0.0001（銘柄仕様ファイルは
   読まない）。
6. 版の比較の章の対応付け: 章の見出しの文字が同じものを並べる。
7. 差分の取り方: 注記の行（`#`）と行末の注記を除いて比べる。
8. 出力の上書き: `runs/viewer/index.html` 1 つを毎回上書きする。**D43 により（2026-12-14）**:
   一覧のページ `index.html` を上書きし、戦略のページは `strategies/` をまるごと置き換える。

人間の指示で決めた表示（2026-10-27）: 選定区間・検証区間・実行区間の列は日付だけ
（`markdown_html.DATE_ONLY_COLUMNS`）、実験の条件の項目名（口座名・初期残高・1取引のリスク上限ほか）、
結果の欄に「保存済みの成果物だけから作った表示…」の前置きを出さない。

**一覧のページ**（D43 §5.2・§5.3、仮置き 12〜17）: 戦略を 1 行ずつ（表示名・通貨ペア・立案者・
版の数・状態と最新の版の判定・終わった日）並べる索引だけを埋め込んだ JSON で持ち、検索（表示名・
通貨・正式な識別子の部分一致）・絞り込み（通貨・立案者・状態と判定）・並び順・20 件ごとのページ送り
をページの中のスクリプトで行う。条件は URL の `#` と `sessionStorage` に残す。動作確認の実験
（`search_plan` が格子の探索でない実験。`names.is_research_experiment`）は出さない（D43 §4.4）。
行の状態は、Voyager Research Engine の状態の段（C1〜C13 → 進行中、C0 → 待ち）・カードの保存先
（`queue/` → 待ち）・最新の判定の順で決め、状態が読めなければカードの保存先から決めて件数の行に
注記を出す。

画面ごとの目的と粒度（D30 §13・D30-10〜D30-14 (a)、実装 PR 8。PR #260 の作り直し）は保つ: 詳細は
別窓のページ（詳しい説明）か閉じた折りたたみに置き、ほかのページの中身は読まずにファイルの
**有無だけ**を見てリンクを置く（D30 §5.6）。D43 により（人間の決定 2026-12-14）次を変えた。

- **最初に開くタブ**（D43 の決定 4。D30-13 (a) を置き換え）: どの版も「戦略」。URL の
  `#v<版>/<タブ>` でタブを指したときはそれを開く（D43 の仮置き 25。古い形
  `index.html#<実験>/<版>/<タブ>` は一覧のページが戦略のページへ移す）。タブの並びは「戦略」「結果」
  「診断」「版の比較」（D48 により 2026-12-17 に「診断」を足した。URL は `#v<版>/diagnostics`）。
  待ちのカード・結果の無い版では「結果」「診断」「版の比較」を押せない（「診断」を押せるのは
  「結果」を押せる版と同じ。D48 の前提の決定 4）。
- **「診断」**（D48 §3.3、決定 D48-1〜D48-4）: 選んだ版の負け方の要点（4 つの問いと診断の値を
  標準の組・候補の組の 2 列で）、一番良い・悪い区分の枠、組ごとの細かい表の閉じた折りたたみ。
  判定の言葉・印は付けず、色は要点と枠の中の負の値の赤い文字だけ（前提の決定 7）。スプレッドを
  時刻で変わる幅の表で計算した版だけ、見出しのすぐ下に費用の前提の注記を出す（D48 第9.6節）。
- **「戦略」**（D43 §5.4.1 の 6、仮置き 19〜22。D30-10 (a)・D41-3 (b) を置き換え）: 上から ルール
  （カードの `rule`）→ 規則の図（詳しい説明のツールと同じ `readback.figures_section`。3 つを横に
  並べ、幅が 1,100px 未満なら縦に積む）と注記（版 2 以降は「ルールと図は版 1 のカードのもの」）→
  「詳しい説明 ↗」（別窓。このタブから外へのリンクはこれ 1 つ。無ければ灰色と閉じた作り方）→ 閉じた
  折りたたみ「仮説」「前の版からの変更の要点」（版 1 は「探索する軸」）「詳しい中身」（戦略の説明・
  部品の組み合わせと役割・実験の条件と 2 つの全文・実行の記録を今の順で。D30 の仮置き 39）。カードの
  無い実験は「ルール」と「規則の図」の代わりに 1 文（仮置き 21）、カードがまだメインの worktree に
  無いときも 1 文（仮置き 38）。折りたたみ「仮説」の下には、カードの種類の札と理由の欄
  （なぜ儲かるはずか）を出す（D47 §3.5、決定 D47-1。版 1・2 のカードは「理由の欄が無い」。判定には
  使わない）。
- **「結果」**（D30-12 (a)・D30-13 (a)）: 報告の最初の 2 節（今の報告では「1. 判定」「2. 判定の
  理由」。見出しの字句では決めない。D30 の仮置き 44）を開き、その下に 3 節目からを閉じた
  折りたたみで並べる。「すべて開く／閉じる」は残す。図は出さない（D41 §4.6）。
- **トレードの図はやめた**（D41 §5 の 1、D41 の仮置き 2。人間の指示 2026-12-13）: 「結果」の
  「トレードの図」の章（縮小の図・別窓のリンク・作り方）を消した。版のフォルダに既にある
  `charts/` は消さず、画面から外すだけ（研究の画面は見ない）。
- **上の帯**（D43 §3、仮置き 9・10）: どのページも最上部に全ページ共通の上の帯（`style.top_bar`。
  「進行状況」「戦略と結果」）を置き、右端に「作成 HH:MM」を出す。戦略のページの「戦略と結果」は
  一覧へのリンク。作業用の写しから作った画面は取ってきた時刻を右端に埋め込み、見ている時刻より
  1 時間以上古ければ右端を橙の「データは M/D HH:MM 時点」にする（`style.STALE_SCRIPT`）。
- **「版の比較」**は変えない（D30 の仮置き 42）。前の版からの変更の要点は「戦略」と同じ HTML を
  使い、このタブでは戦略宣言の差分を開いて出す。
- **判定の節で出さない注記**（D30-15、D30 §13.3。2026-12-02 夜の人間の指示）: 報告の最初の節
  （今の報告では「1. 判定」）の箇条のうち、注記 5 つ（実運用の利益を示さない旨・独立した確認では
  ない旨・選び直しの手続きの結果である旨・方針上の最低件数の意味・最終検証に進める条件の行）を
  画面に出さない（`HIDDEN_VERDICT_NOTES`）。`report.md` には残る。「結果」と「版の比較」の両方に
  効く。
"""

from __future__ import annotations

import argparse
import difflib
import fcntl
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import yaml

from tools.cards import readback
from tools.cards.figures import FIGURES_CSS
from tools.ops.hypothesis_cards.card import (
    CARD_ID_PATTERN,
    IDEA_KINDS,
    RATIONALE_LABELS,
    SYMBOLS,
    CardFormatError,
    experiment_id_of,
    parse_card,
)
from tools.ops.hypothesis_cards.repo import CARD_PLACES, HYPOTHESES_DIR
from tools.ops.research_runner.screening import (
    ARTIFACT_JSON,
    ARTIFACT_MD,
    SCREENING_DIR,
    is_dropped,
)
from tools.ops.research_runner.workcopy import fetched_at
from tools.viewer.card_states import RUNNING, UNREADABLE, WAITING, RunnerCard, runner_cards
from tools.viewer.diagnostics_data import (
    DiagnosticsCache,
    cache_path,
    candidate_not_run,
    cost_premise,
    read_version_diagnostics,
    rejected_by_policy,
)
from tools.viewer.diagnostics_tab import DIAGNOSTICS_CSS, detail_tables, tab_html
from tools.viewer.markdown_html import Document, convert
from tools.viewer.names import (
    AI_PLANNER_LABEL,
    HUMAN_PLANNER_LABEL,
    StrategyName,
    experiment_strategy_name,
    is_research_experiment,
)

# 研究の画面の名前で呼ぶツールとテストのために、names の関数をそのまま公開する（D43 §5.4.2）。
from tools.viewer.names import card_id_of_experiment as card_id_of_experiment
from tools.viewer.names import describe_ref as describe_ref
from tools.viewer.names import timeframe_name as timeframe_name
from tools.viewer.siblings import Way, fold_html, recipe_of
from tools.viewer.style import (
    SCREEN_PAGE,
    STALE_SCRIPT,
    TOP_BAR_CSS,
    one_screen_dir,
    progress_href,
    results_href,
    top_bar,
)

# --- 語彙の表示 ---------------------------------------------------------------------

#: 実験の判定（`SearchVerdict` の値。表示名は `search_report.py` と同じ）。
VERDICT_NAMES: Mapping[str, str] = {
    "MEETS_STANDARD": "共通基準を満たす",
    "BELOW_STANDARD": "共通基準を満たさない",
    "INSUFFICIENT_EVIDENCE": "証拠不足",
    "INCOMPLETE": "判定できない",
    "MET_IN_MECHANISM_CHECK": "条件をすべて満たした",
}

#: 判定ごとの色の区分（画面の印の色。良し悪しの評価ではなく判定の種類を見分けるため）。
VERDICT_TONES: Mapping[str, str] = {
    "MEETS_STANDARD": "good",
    "MET_IN_MECHANISM_CHECK": "good",
    "BELOW_STANDARD": "bad",
    "INSUFFICIENT_EVIDENCE": "warn",
    "INCOMPLETE": "warn",
}

#: 系譜の変更の種類（D13 §7.1）。
CHANGE_KIND_NAMES: Mapping[str, str] = {
    "PARAMETERS": "格子の値・軸の変更",
    "STRATEGY_CODE": "戦略の宣言の変更",
    "HYPOTHESIS": "仮説の変更",
    "POLICY_REVISION": "評価基準の改訂",
    "DATA": "データの版の変更",
    "RETRY": "再試行",
}

ROLE_NAMES: Mapping[str, str] = {
    "market_state": "市場状態（取引してよい向き）",
    "trigger": "取引機会（入る合図）",
    "order": "発注",
    "protection": "損切り",
    "exit": "出口（利確など）",
}

#: 読み戻しの保存先（`<readback-root>`（既定は `<runs-root>`）からの相対。
#: `tools.cards.readback.CARDS_DIR` と同じ）。
READBACK_DIR = "runs/viewer/cards"
#: 「結果」で開いて出す報告の節の数（報告の最初の 2 節。D30 の仮置き 44）。
OPEN_REPORT_SECTIONS = 2


# --- 集めた内容 -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RunFacts:
    """実行の事実（成績ではない）。無いファイルは `None`。"""

    experiment_id: str | None = None
    git_commit: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    exit_code: str | None = None
    max_memory_bytes: int | None = None


@dataclass(frozen=True, slots=True)
class VersionView:
    """1 つの版。`report` は実行していない版では `None`。"""

    name: str
    version: int
    status: str
    status_label: str
    experiment: Mapping[str, Any]
    experiment_text: str
    strategy: Mapping[str, Any] | None
    strategy_text: str
    strategy_path: str
    facts: RunFacts = field(default_factory=RunFacts)
    verdict: str | None = None
    verdict_split: bool | None = None
    report: Document | None = None
    #: カードの識別子（カードから作った名前の実験だけ）と、読み戻しの HTML（あるときだけ）。
    card_id: str | None = None
    readback_file: Path | None = None
    #: 版のフォルダ（実行した版だけ）。
    directory: Path | None = None
    #: 「診断」のタブの中身（レポートのある版だけ。D48 §3.3。`tools.viewer.diagnostics_tab`）。
    diagnostics_html: str = ""
    #: 組ごとの経路の純損益の正負（1・-1・0、読めなければ `None`。結末記録の無い版は `None`）。
    #: 「同じ発想の作り方」の表の向きだけに使う（D47 §6.4、§11.5 の PR4-5。
    #: `tools.viewer.siblings`）。
    net_signs: tuple[int | None, ...] | None = None
    #: 候補の組を実行していない版か（標準の組が満たさなかった版。D68 §3.3）。
    candidate_not_run: bool = False


@dataclass(slots=True)
class ExperimentView:
    name: str
    versions: list[VersionView] = field(default_factory=list)


class ViewerInputError(Exception):
    """表示の材料が読めない（その版を飛ばさず、止めて理由を出す）。"""


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None


def _load_yaml(text: str, where: str) -> Mapping[str, Any]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ViewerInputError(f"{where} を YAML として読めない: {exc}") from exc
    if not isinstance(data, dict):
        raise ViewerInputError(f"{where} の中身が対応表ではない")
    return data


def _max_memory(time_log: str | None) -> int | None:
    """`/usr/bin/time -l` の記録から最大メモリ（バイト）を読む。"""
    if time_log is None:
        return None
    match = re.search(r"^\s*(\d+)\s+maximum resident set size", time_log, re.MULTILINE)
    return int(match.group(1)) if match else None


#: 結果の欄に出さない前置きの段落の書き出し（2026-10-27 の人間の指示「保存済みの成果物だけから
#: 作った表示である〜の表示は無くす」）。`report.md` そのものは変えない。
_HIDDEN_PREAMBLE_PREFIX = "<p>保存済みの成果物"


#: 「結果」の判定の節（報告の最初の節）に出さない注記の箇条の書き出し（2026-12-02 夜の人間の指示
#: 「判定における下記記述は不要なので削除してください」。D30-15、D30 §13.3）。`report.md` とその
#: 書き手（`search_report.py`）は変えない（D09・D13 が「レポートに出す」と決めた文で、Voyager
#: Research Engine の関門も読む）。画面に写すときだけ出さない。書き出しは書き手の定数の先頭と
#: 同じ字句で、数（4.8 年など）と、満たす・満たさないで変わる部分の手前で切る。書き手の字句が
#: 変わったらテストが落ちる（`tests/unit/test_research_viewer.py` と
#: `tests/integration/app/test_search_report.py`）。
HIDDEN_VERDICT_NOTES: tuple[str, ...] = (
    # 判定の直後の定型の注記（用途が共通基準の判定のときの文。`_FIXED_NOTES[STANDARD]`）。
    # 用途が機構の確認のときの文（「この判定は仕組みの動作を確かめたもので…」）は出す。
    "この判定は研究履歴の中の検証区間で共通基準を満たしたかどうかを示すもので",
    # 系譜の先行の実行が既に見た検証区間を含むときの注記（`_NOT_INDEPENDENT_NOTE`）。
    # 系譜を照合できないときの 1 行（「台帳のこの実行の開始の行と照合できないので…」）は出す。
    "この判定の検証区間は、系譜の先行の実行が既に見た区間を含む",
    # 全体の結果は選び直しの手続きの結果である旨（`_PROCEDURE_NOTE`。年数の手前で切る）。
    "全体の結果は fold ごとに選び直す手続きの結果で",
    # 方針上の最低件数の意味（`_MINIMUM_NOTE`）。
    "方針上の最低件数は「この件数より少ない結果は研究候補として扱わない」",
    # 最終検証に進める条件の行（`_final_validation_line`。満たす・満たさない・理由のすべての形）。
    "最終検証に進める条件（",
)


def without_hidden_notes(markdown: str) -> str:
    """報告の最初の節（`## ` の 1 つ目）から、`HIDDEN_VERDICT_NOTES` で始まる最上位の箇条を除く。

    除いた箇条の続きの行（字下げした行・入れ子の箇条）も一緒に除く。ほかの節・ほかの箇条・段落・
    表は変えない。箇条が 0 個になっても、形が思ったものと違っても落とさない（当てはまらなければ
    そのまま返す）。
    """
    out: list[str] = []
    sections = 0
    hiding = False
    for line in markdown.splitlines():
        if line.startswith("## "):
            sections += 1
            hiding = False
        elif sections == 1 and line.startswith("- "):
            hiding = line[2:].startswith(HIDDEN_VERDICT_NOTES)
            if hiding:
                continue
        elif hiding and line.startswith(" ") and line.strip():
            continue
        else:
            hiding = False
        out.append(line)
    return "\n".join(out)


def _report(text: str) -> Document:
    document = convert(without_hidden_notes(text))
    document.preamble = "\n".join(
        block
        for block in document.preamble.split("\n")
        if not block.startswith(_HIDDEN_PREAMBLE_PREFIX)
    )
    return document


def _run_version(directory: Path, diagnostics_cache: DiagnosticsCache | None = None) -> VersionView:
    """実行した（または実行を始めた）版を、版のディレクトリから読む。

    レポートのある版（「診断」のタブを押せる版。D48 の前提の決定 4）だけ、診断のファイルを読んで
    「診断」のタブの中身を作る（`diagnostics_cache` は読んだ材料のキャッシュ。D48 の前提の
    決定 12）。
    """
    manifest_path = directory / "experiment_manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ViewerInputError(f"{manifest_path} を読めない: {exc}") from exc
    texts = {item.get("role"): item.get("text", "") for item in manifest.get("resolved_files", [])}
    experiment_text = texts.get("experiment") or ""
    strategy_text = texts.get("strategy") or ""
    experiment = _load_yaml(experiment_text, f"{manifest_path} の実験設定")
    strategy = _load_yaml(strategy_text, f"{manifest_path} の戦略宣言") if strategy_text else None

    outcome_path = directory / "experiment_outcome.json"
    outcome: Mapping[str, Any] | None = None
    if outcome_path.exists():
        try:
            outcome = json.loads(outcome_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ViewerInputError(f"{outcome_path} を読めない: {exc}") from exc
    exit_code = _read_text(directory / "exit_code.txt")
    if outcome is not None:
        status, label = "done", "実行済み"
    elif exit_code is None:
        status, label = "running", "実行中、または途中で止まった"
    else:
        status, label = "stopped", f"途中で止まった（終了コード {exit_code}）"

    combined: Mapping[str, Any] = ((outcome or {}).get("search") or {}).get("combined") or {}
    report_text = _read_text(directory / "report.md")
    facts = RunFacts(
        experiment_id=manifest.get("experiment_id"),
        git_commit=manifest.get("git_commit"),
        started_at=_read_text(directory / "started_at_utc.txt"),
        finished_at=_read_text(directory / "finished_at_utc.txt"),
        exit_code=exit_code,
        max_memory_bytes=_max_memory(_read_text(directory / "time.log")),
    )
    version = int(manifest.get("experiment_version") or experiment.get("version") or 0)
    diagnostics_html = ""
    # 棄却された版にもレポートはあるが、「診断」は押せない（事前登録だけの版と同じ扱い。D48 §7.1）。
    if report_text and not (outcome is not None and rejected_by_policy(outcome)):
        diagnostics = read_version_diagnostics(directory, outcome, diagnostics_cache)
        diagnostics_html = tab_html(
            version,
            diagnostics,
            detail_tables(report_text),
            cost_premise(outcome, experiment, report_text),
        )
    return VersionView(
        name=str(manifest.get("experiment_name") or experiment.get("id")),
        version=version,
        status=status,
        status_label=label,
        experiment=experiment,
        experiment_text=experiment_text,
        strategy=strategy,
        strategy_text=strategy_text,
        strategy_path=str(experiment.get("strategy", "")),
        facts=facts,
        verdict=combined.get("verdict"),
        verdict_split=combined.get("split"),
        report=_report(report_text) if report_text else None,
        directory=directory,
        diagnostics_html=diagnostics_html,
        net_signs=None if outcome is None else net_signs(outcome),
        candidate_not_run=outcome is not None and candidate_not_run(outcome),
    )


#: 結末記録の組の順（標準 → 候補。D13 §6.4）と、経路の純損益の指標（D47 §11.5 の PR4-5）。
_VARIANTS = ("standard", "candidate")
_NET_METRIC = "NET_RETURN_RATE"


def _sign(value: object) -> int | None:
    if not isinstance(value, Mapping) or value.get("kind") != "RATIO":
        return None
    try:
        ratio = Decimal(str(value.get("ratio")))
    except InvalidOperation:
        return None
    if not ratio.is_finite():
        return None
    return (ratio > 0) - (ratio < 0)


def net_signs(outcome: Mapping[str, Any]) -> tuple[int | None, ...]:
    """結末記録の組ごとの経路の純損益の正負（D47 §6.4）。値そのものは持たない。

    読めない組（経路が判定できないで終わり指標が無い・値が無い・形が違う）は `None`。
    """
    search = outcome.get("search")
    variants = search.get("variants") if isinstance(search, Mapping) else None
    found: list[int | None] = []
    for name in _VARIANTS:
        variant = variants.get(name) if isinstance(variants, Mapping) else None
        path = variant.get("path") if isinstance(variant, Mapping) else None
        metrics = path.get("metrics") if isinstance(path, Mapping) else None
        sign = None
        for pair in metrics if isinstance(metrics, list) else []:
            if isinstance(pair, list) and len(pair) == 2 and pair[0] == _NET_METRIC:
                sign = _sign(pair[1])
        found.append(sign)
    return tuple(found)


#: 事前スクリーニングで終えた版の状態の文（D46 §9.2、決定 D46-P22）。
SCREENED_OUT_LABEL = "事前スクリーニングで終えた（未実行）"
#: `src/` の `screening.md`・レポートの見出しと同じ字句にそろえている（直すときは一緒に直す）。
_SCREENING_SECTION = "## 事前スクリーニング（判定に使わない）"


def _screened_out_report(directory: Path, name: str) -> Document | None:
    """事前スクリーニングで落ちた版 1 の「結果」（`screening.md`。決定 D46-P22・D46-N8）。落ちて
    いなければ `None`。呼ぶ側が、カードが終わっていることと、版 1 を実行していないことを先に
    確かめる。"""
    place = directory / SCREENING_DIR
    try:
        if not is_dropped((place / ARTIFACT_JSON).read_bytes(), name):
            return None
    except OSError:
        return None
    try:
        lines = (place / ARTIFACT_MD).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        lines = ["", "事前スクリーニングの結果を表示できない（`screening.md` を読めない）。"]
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    # 1 つの節にまとめて出すので、中の見出しを 1 段下げる。
    body = [f"#{line}" if line.startswith("## ") else line for line in lines]
    return convert("\n".join([_SCREENING_SECTION, *body]))


def _registered_versions(
    repo_root: Path,
    names: set[str],
    seen: set[tuple[str, int]],
    experiments_root: Path,
    ended: Collection[str],
) -> list[VersionView]:
    """まだ実行していない版（実験設定だけがある版）を集める。対象は `names` の実験だけ（既に実行の
    ある実験名と、カードの実験の名前）。`ended` は終わったカードの実験の名前で、版 1 が事前
    スクリーニングで落ちていれば「結果」に事前スクリーニングの表を出す（D46 §9.2）。"""
    found: list[VersionView] = []
    for path in sorted((repo_root / "configs" / "experiments").glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            continue
        if not isinstance(data, dict) or data.get("schema_version") != 2:
            continue
        name, version = data.get("id"), data.get("version")
        if name not in names or not isinstance(version, int) or (name, version) in seen:
            continue
        strategy_rel = str(data.get("strategy", ""))
        strategy_text = _read_text(repo_root / strategy_rel) or ""
        report = (
            _screened_out_report(experiments_root / str(name) / "v1", str(name))
            if version == 1 and name in ended
            else None
        )
        found.append(
            VersionView(
                name=str(name),
                version=version,
                status="registered",
                status_label=("事前登録のみ（未実行）" if report is None else SCREENED_OUT_LABEL),
                report=report,
                experiment=data,
                experiment_text=text,
                strategy=_load_yaml(strategy_text, strategy_rel) if strategy_text else None,
                strategy_text=strategy_text,
                strategy_path=strategy_rel,
            )
        )
    return found


def readback_file_of(cards_dir: Path, card_id: str) -> Path | None:
    """詳しい説明（読み戻し）の HTML が**あるかどうかだけ**を見る（中身は読まない。D30 §5.6）。"""
    path = cards_dir / f"{card_id}.html"
    return path if path.is_file() else None


def _with_readback(view: VersionView, cards_dir: Path) -> VersionView:
    card_id = card_id_of_experiment(view.name)
    if card_id is None:
        return view
    return replace(view, card_id=card_id, readback_file=readback_file_of(cards_dir, card_id))


def collect(
    runs_root: Path,
    repo_root: Path,
    readback_root: Path | None = None,
    *,
    also: Collection[str] = (),
    ended: Collection[str] = (),
    cards_dir: Path | None = None,
    diagnostics_cache: DiagnosticsCache | None = None,
) -> list[ExperimentView]:
    """実験の一覧を、名前の順・版の順に集める。読み戻しの有無は `readback_root`（既定は
    `runs_root`。D41 の仮置き 16）の下の `runs/viewer/cards/` で見る（`cards_dir` を渡せばそこ。
    見本を作るコマンドが使う）。`diagnostics_cache` は「診断」のタブの材料のキャッシュ
    （D48 §8.3。`None` ならキャッシュを使わずに毎回読む）。

    事前登録だけの版は、実行した版のある実験と、`also` の名前の実験（待ち・進行中・終わったカードの
    実験の名前。D43 §5.3 の (b)・(c)）の分を集める。`ended` は終わったカードの実験の名前（事前
    スクリーニングで終えた版の「結果」に使う。D46 §9.2）。
    """
    where = cards_dir or (readback_root or runs_root) / READBACK_DIR
    experiments: dict[str, ExperimentView] = {}
    base = runs_root / "runs" / "experiments"
    for directory in sorted(base.glob("*/v*")):
        if not (directory / "experiment_manifest.json").exists():
            continue
        view = _run_version(directory, diagnostics_cache)
        experiments.setdefault(view.name, ExperimentView(view.name)).versions.append(view)
    seen = {(view.name, view.version) for exp in experiments.values() for view in exp.versions}
    for view in _registered_versions(repo_root, set(experiments) | set(also), seen, base, ended):
        experiments.setdefault(view.name, ExperimentView(view.name)).versions.append(view)
    for exp in experiments.values():
        exp.versions = [_with_readback(view, where) for view in exp.versions]
        exp.versions.sort(key=lambda item: item.version)
    return [experiments[name] for name in sorted(experiments)]


# --- 戦略の内容の表示 -----------------------------------------------------------------


def _esc(value: object) -> str:
    return html.escape(str(value))


def _join_wrapped(previous: str, line: str) -> str:
    """折り返された行をつなぐ。日本語どうしは空白を入れない。"""
    if not previous:
        return line
    if previous[-1].isascii() and line[:1].isascii():
        return previous + " " + line
    return previous + line


def header_comment(text: str) -> list[str]:
    """YAML の先頭の注記（`#` の行）を、段落と箇条の並びにする（各要素は 1 つの段落か箇条）。"""
    blocks: list[str] = []
    current = ""
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped:
            if blocks or current:
                break
            continue
        if not stripped.startswith("#"):
            break
        body = stripped[1:]
        body = body[1:] if body.startswith(" ") else body
        if not body.strip():
            if current:
                blocks.append(current)
            current = ""
        elif body.startswith("- "):
            if current:
                blocks.append(current)
            current = body
        elif body.startswith(" ") and current:
            current = _join_wrapped(current, body.strip())
        else:
            current = _join_wrapped(current, body.strip())
    if current:
        blocks.append(current)
    return blocks


def _inline_code(text: str) -> str:
    parts = text.split("`")
    return "".join(
        f"<code>{_esc(part)}</code>" if index % 2 == 1 and index < len(parts) - 1 else _esc(part)
        for index, part in enumerate(parts)
    )


def _comment_html(text: str) -> str:
    blocks = header_comment(text)
    if not blocks:
        return ""
    out: list[str] = []
    items: list[str] = []
    for block in blocks:
        if block.startswith("- "):
            items.append(f"<li>{_inline_code(block[2:])}</li>")
            continue
        if items:
            out.append("<ul>" + "".join(items) + "</ul>")
            items = []
        out.append(f"<p>{_inline_code(block)}</p>")
    if items:
        out.append("<ul>" + "".join(items) + "</ul>")
    return "".join(out)


def _trigger_text(trigger: Mapping[str, Any]) -> str:
    when = trigger.get("when")
    if when == "bar_close":
        series = str(trigger.get("series", ""))
        parts = series.split("/")
        timeframe = timeframe_name(parts[1]) if len(parts) > 1 else series
        return f"{timeframe}が確定するたび"
    if when == "input_event":
        return f"入力 {trigger.get('input_name')} が届いたとき"
    if when == "runtime_event":
        return f"{trigger.get('event')} のとき"
    return str(trigger)


def _axis_values(experiment: Mapping[str, Any]) -> dict[tuple[str, str], list[Any]]:
    """格子の軸（部品, パラメータ）→ 値の並び。探索の実験でなければ空（`_grid_text` の形を参照）。

    形の違う軸（対応表でない・値が並びでない）は飛ばし、画面を落とさない。
    """
    plan = experiment.get("search_plan")
    if not isinstance(plan, Mapping):
        return {}
    axes = plan.get("axes")
    if not isinstance(axes, list):
        return {}
    found: dict[tuple[str, str], list[Any]] = {}
    for axis in axes:
        values = axis.get("values") if isinstance(axis, Mapping) else None
        if isinstance(values, list):
            found[(str(axis.get("instance")), str(axis.get("parameter")))] = list(values)
    return found


def _values_text(values: Sequence[Any]) -> str:
    return " / ".join(str(value) for value in values)


def _components_table(
    strategy: Mapping[str, Any], axes: Mapping[tuple[str, str], list[Any]]
) -> str:
    rows: list[str] = []
    for component in strategy.get("components") or []:
        instance = str(component.get("instance_id"))
        inputs = "".join(
            f"<div><span class='muted'>{_esc(port)}</span> ← "
            + "、".join(
                f"<span title='{_esc(ref)}'>{_esc(describe_ref(ref))}</span>" for ref in refs
            )
            + "</div>"
            for port, refs in (component.get("inputs") or {}).items()
        )
        params: list[str] = []
        for key, spec in (component.get("parameters") or {}).items():
            value = spec.get("value") if isinstance(spec, dict) else spec
            axis = axes.get((instance, str(key)))
            if axis is not None:
                params.append(
                    f"<div><span class='muted'>{_esc(key)}</span> = "
                    f"<span class='axis'>探索 {_esc(_values_text(axis))}</span></div>"
                )
            else:
                params.append(f"<div><span class='muted'>{_esc(key)}</span> = {_esc(value)}</div>")
        triggers = "".join(
            f"<div>{_esc(_trigger_text(item))}</div>" for item in component.get("triggers") or []
        )
        rows.append(
            "<tr>"
            f"<td><code>{_esc(instance)}</code></td>"
            f"<td>{_esc(component.get('component'))} <span class='muted'>v"
            f"{_esc(component.get('component_version'))}</span></td>"
            f"<td>{inputs or '<span class=muted>なし</span>'}</td>"
            f"<td>{''.join(params) or '<span class=muted>なし</span>'}</td>"
            f"<td>{triggers}</td>"
            "</tr>"
        )
    return (
        "<div class='table-wrap'><table><thead><tr><th>部品</th><th>種類</th><th>入力</th>"
        "<th>パラメータ</th><th>動くとき</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )


def _roles_table(strategy: Mapping[str, Any]) -> str:
    rows = "".join(
        f"<tr><td>{_esc(ROLE_NAMES.get(role, role))}</td><td><code>{_esc(output)}</code></td></tr>"
        for role, output in (strategy.get("roles") or {}).items()
    )
    return (
        "<div class='table-wrap'><table><thead><tr><th>役割</th><th>担う出力</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div>"
    )


#: 単一実行の実験の `search_plan`（書式 v2。`app.config.experiment_v2` の `SEARCH_PLAN_NONE`）。
_SEARCH_PLAN_NONE = "NONE"


def _grid_text(experiment: Mapping[str, Any]) -> str | None:
    """探索計画の 1 行。分からない形なら `None`（行を出さない。画面は落とさない）。

    実験設定の `search_plan` が取りうる形（`app.config.experiment_v2` の `_ExperimentV2Model`）:
    探索の実験は `{kind, max_trials, axes}` の対応表、単一実行の実験は文字列 `NONE`、書式 v1 の
    実験設定は項目が無い。
    """
    plan = experiment.get("search_plan")
    if plan == _SEARCH_PLAN_NONE:
        return "探索しない（単一実行）"
    if not isinstance(plan, Mapping):
        return None
    kind, trials = plan.get("kind"), plan.get("max_trials")
    if not isinstance(kind, str) or not isinstance(trials, int) or isinstance(trials, bool):
        return None
    return f"格子（{kind}）・試行数の上限 {trials}"


def _axes_table(experiment: Mapping[str, Any]) -> str:
    axes = _axis_values(experiment)
    if not axes:
        return "<p class='muted'>探索の軸はない。</p>"
    rows = "".join(
        f"<tr><td><code>{_esc(instance)}.{_esc(parameter)}</code></td>"
        f"<td>{_esc(_values_text(values))}</td></tr>"
        for (instance, parameter), values in axes.items()
    )
    grid = _grid_text(experiment)
    return (
        (f"<p>{_esc(grid)}</p>" if grid is not None else "")
        + "<div class='table-wrap'><table><thead><tr><th>軸（部品.パラメータ）</th><th>値</th></tr>"
        f"</thead><tbody>{rows}</tbody></table></div>"
    )


def _decimal_text(value: object) -> str:
    """設定の数の文字を、指数や末尾の 0 を付けずに出す（読めなければそのまま）。"""
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return str(value)
    return format(number.normalize(), "f")


def _grouped(value: object) -> str:
    """金額を 3 桁ごとに区切る（例: 1000000 → 1,000,000）。"""
    try:
        number = Decimal(str(value)).normalize()
    except InvalidOperation:
        return str(value)
    return f"{number:,f}"


def _percent(value: object) -> str:
    try:
        return _decimal_text(Decimal(str(value)) * 100) + "%"
    except InvalidOperation:
        return str(value)


def _duration_text(value: object) -> str:
    """ISO 8601 の時間の長さ（`PT20M` など）を日本語にする。"""
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", str(value))
    if not match or not any(match.groups()):
        return str(value)
    units = ("時間", "分", "秒")
    return " ".join(
        f"{number} {unit}" for number, unit in zip(match.groups(), units, strict=True) if number
    )


@dataclass(frozen=True, slots=True)
class _Market:
    """条件の表示に使う、執行の系列から読む値（通貨の表示と pip の大きさ）。"""

    timeframe: str
    price_unit: str
    pip: Decimal | None

    def price(self, value: object) -> str:
        text = f"{_decimal_text(value)} {self.price_unit}"
        if self.pip is None:
            return text
        try:
            pips = Decimal(str(value)) / self.pip
        except InvalidOperation:
            return text
        return f"{text}（{_decimal_text(pips)} pip）"


def _market(experiment: Mapping[str, Any]) -> _Market:
    parts = str(experiment.get("execution_series", "")).split("/")
    symbol = parts[0] if parts else ""
    timeframe = timeframe_name(parts[1]) if len(parts) > 1 else "執行足"
    quote = symbol[3:] if len(symbol) == 6 else ""
    # pip の大きさは円の組で 0.01、それ以外で 0.0001（銘柄仕様の `pip_size` と同じ慣行）。
    pip = Decimal("0.01") if quote == "JPY" else Decimal("0.0001") if quote else None
    return _Market(timeframe, "円" if quote == "JPY" else quote or "価格", pip)


#: 実験の条件の表（2026-10-27 に人間と確認した項目名と意味）。値の書き方は関数で決める。
_ConditionRow = tuple[str, str, Callable[[Any, Mapping[str, Any], _Market], tuple[str, str]]]


def _money(value: Any, account: Mapping[str, Any]) -> str:
    currency = account.get("currency")
    return f"{_grouped(value)} {'円' if currency == 'JPY' else currency}"


_CONDITION_ROWS: Mapping[str, Sequence[_ConditionRow]] = {
    "account": (
        ("account_id", "口座名", lambda v, a, m: (str(v), "記録上の識別用。結果には影響しない")),
        (
            "currency",
            "口座の通貨",
            lambda v, a, m: ("円（JPY）" if v == "JPY" else str(v), "損益と残高を数える通貨"),
        ),
        (
            "initial_balance",
            "初期残高",
            lambda v, a, m: (_money(v, a), "各 fold の開始時の口座残高"),
        ),
    ),
    "risk_policy": (
        (
            "trial_risk_rate",
            "1取引のリスク上限",
            lambda v, a, m: (
                f"残高の {_percent(v)}",
                "損切りまでに失ってよい額。これが取引量の上限を決める",
            ),
        ),
        (
            "account_risk_cap",
            "口座全体のリスク上限",
            lambda v, a, m: (f"残高の {_percent(v)}", "同時に抱えるリスクの合計の上限"),
        ),
    ),
    "cost_model": (
        (
            "commission_per_unit",
            "手数料",
            lambda v, a, m: (
                f"1 通貨あたり {_money(v, a)}（片道）",
                "入るときと出るときにそれぞれかかる。1 万通貨なら片道 "
                f"{_money(Decimal(str(v)) * 10000, a)}",
            ),
        ),
        (
            "spread_offset",
            "スプレッド",
            lambda v, a, m: (
                f"{m.price(v)}固定",
                f"買値＝売値＋{_decimal_text(v)} {m.price_unit}",
            ),
        ),
        (
            "entry_slippage",
            "入るときの約定ずれ",
            lambda v, a, m: (
                m.price(v),
                f"約定価格を不利な向きに {_decimal_text(v)} {m.price_unit}ずらす",
            ),
        ),
        (
            "close_slippage",
            "出るときの約定ずれ",
            lambda v, a, m: (
                m.price(v),
                f"決済・損切りの約定価格を不利な向きに {_decimal_text(v)} {m.price_unit}ずらす",
            ),
        ),
    ),
    "execution_policy": (
        (
            "entry_delay_bars",
            "約定の見送り本数",
            lambda v, a, m: (
                f"{v} 本",
                f"注文を受け付けた後、最初の{m.timeframe}の始値で約定する"
                if v == 0
                else f"注文を受け付けた後の始値を {v} 本見送ってから約定する",
            ),
        ),
        (
            "entry_valid_for",
            "新規注文の有効時間",
            lambda v, a, m: (_duration_text(v), "この時間内に約定しなければ注文は消える"),
        ),
        (
            "close_valid_for",
            "決済注文の有効時間",
            lambda v, a, m: (
                _duration_text(v),
                "この時間内に約定しなければ注文は消える（決済注文）",
            ),
        ),
        (
            "adverse_fill_limits",
            "不利な約定の見込み幅",
            lambda v, a, m: (
                "、".join(f"{symbol} {m.price(width)}" for symbol, width in dict(v).items())
                if isinstance(v, dict)
                else str(v),
                "注文時の価格からこの幅まで不利に約定しうると見込んで、取引量を決める",
            ),
        ),
        (
            "reference_quote_source",
            "注文時の基準価格",
            lambda v, a, m: (
                f"直前に確定した{m.timeframe}の終値"
                if v == "EXECUTION_SERIES_LAST_CLOSE"
                else str(v),
                "上の「不利な約定の見込み幅」を測る起点になる価格",
            ),
        ),
    ),
}

_CONDITION_GROUPS: Mapping[str, str] = {
    "account": "口座",
    "risk_policy": "リスク",
    "cost_model": "費用",
    "execution_policy": "執行",
}


def _conditions_table(experiment: Mapping[str, Any]) -> str:
    """口座・リスク・費用・執行など、比較の前提として全実験で揃える条件。"""
    policy = experiment.get("research_policy") or {}
    head_rows: list[tuple[str, str]] = [
        ("研究ポリシー", f"{policy.get('id')} 第 {policy.get('version')} 版"),
        ("執行の系列", str(experiment.get("execution_series"))),
        ("分割", str(experiment.get("split"))),
        ("最終検証", str(experiment.get("final_holdout"))),
    ]
    head = "".join(f"<tr><th>{_esc(k)}</th><td>{_esc(v)}</td></tr>" for k, v in head_rows)
    account = experiment.get("account") or {}
    market = _market(experiment)
    rows: list[str] = []
    for group, group_label in _CONDITION_GROUPS.items():
        values = experiment.get(group)
        if not isinstance(values, dict):
            continue
        known = {key for key, _, _ in _CONDITION_ROWS[group]}
        cells: list[tuple[str, str, str, str]] = []
        for key, label, describe in _CONDITION_ROWS[group]:
            if key in values:
                value, meaning = describe(values[key], account, market)
                cells.append((label, key, value, meaning))
        # 表に無い項目は、元の名前と値のまま出す（黙って落とさない）。
        cells.extend(
            (key, key, str(value), "") for key, value in values.items() if key not in known
        )
        for index, (label, key, value, meaning) in enumerate(cells):
            group_cell = (
                f"<th rowspan='{len(cells)}' class='group'>{_esc(group_label)}</th>"
                if index == 0
                else ""
            )
            rows.append(
                f"<tr>{group_cell}<td title='{_esc(key)}'>{_esc(label)}</td>"
                f"<td>{_esc(value)}</td><td class='muted'>{_esc(meaning)}</td></tr>"
            )
    return (
        f"<div class='table-wrap'><table class='kv'><tbody>{head}</tbody></table></div>"
        "<div class='table-wrap'><table class='conditions'><thead><tr><th>区分</th><th>項目</th>"
        f"<th>値</th><th>意味</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )


def _yaml_details(title: str, text: str) -> str:
    return f"<details class='raw'><summary>{_esc(title)}</summary><pre>{_esc(text)}</pre></details>"


READBACK_COMMAND = (
    "uv run python -m tools.cards.readback --all --repo-root <リポジトリ> --runs-root <保存先>"
)

#: 戦略タブの決まった文（D43 §5.4.1・§5.4.2、仮置き 19・21・38）。
NO_CARD_TEXT = "この戦略はカードより前の実験で、ルールの文と規則の図はない"
CARD_NOT_HERE_TEXT = "カードがまだ手元に無い（メインの worktree を main に進めると出る）"
CARD_UNREADABLE_TEXT = "カードを読めない（書式に合わない）。ルールの文と規則の図を出せない"
FIGURE_NOTE = "図は架空の値動きの上の模式図。"
LATER_VERSION_NOTE = (
    "ルールと図は版 1 のカードのもの。この版の変更は下の「前の版からの変更の要点」を見る。"
)
LINK_NOTE = "条件の全文・部品・数値の対応。このタブから外へのリンクはこの 1 つだけ。"


def _relative_href(path: Path, out_dir: Path | None, default: Path) -> str:
    """ページの HTML から `path` への相対のリンク。

    `out_dir` はページを書くフォルダ。`None` なら研究の画面の既定の保存先（`runs/viewer/`）から
    見た `default` を使う（ファイルの有無だけを見た後に、パスの文字だけで作る）。
    """
    if out_dir is None:
        return default.as_posix()
    return Path(os.path.relpath(path, out_dir)).as_posix()


def _how_to(command: str) -> str:
    """作り方のコマンド（閉じた折りたたみ）。"""
    return f"<details class='raw how'><summary>作り方</summary><pre>{_esc(command)}</pre></details>"


@dataclass(frozen=True, slots=True)
class CardInfo:
    """メインの worktree のカード 1 枚（`research/hypotheses/` の 3 つの保存先。D43 §5.4.2）。

    `raw`・`rule` は書式に合わないカードでは `None`（通貨はゆるく読んだ値。読めなければ空）。
    """

    card_id: str
    symbol: str
    place: str
    raw: bytes | None
    rule: str | None
    #: 発想の識別子（兄弟のカードだけ。D47 §6.2）。
    idea_id: str | None = None


@dataclass(frozen=True, slots=True)
class RuleFigures:
    """戦略タブの「ルール」と「規則の図」の HTML。`from_card` はカードから作ったか（図の下の注記を
    付けるか）。"""

    html: str
    from_card: bool


def _sentence(text: str) -> RuleFigures:
    return RuleFigures(f"<section class='rule'><p class='muted'>{_esc(text)}</p></section>", False)


def rule_figures(card_id: str | None, card: CardInfo | None, figures_dir: Path) -> RuleFigures:
    """戦略タブの「ルール」（カードの `rule`）と「規則の図」（D43 §5.4、仮置き 19〜21・26・38）。

    図は詳しい説明のツールと同じ関数（`readback.figures_section`・`load_figure`）で、カードの
    バイト列と台本と図の作成の記録から作る。詳しい説明のページの HTML は読まない。
    """
    if card_id is None:
        return _sentence(NO_CARD_TEXT)
    if card is None:
        return _sentence(CARD_NOT_HERE_TEXT)
    if card.raw is None or card.rule is None:
        return _sentence(CARD_UNREADABLE_TEXT)
    figure = readback.load_figure(figures_dir, card_id)
    figures = readback.figures_section(card.raw, figure, card_id=card_id, absent_label=True)
    return RuleFigures(
        f"<section class='rule'><h2>ルール</h2><p class='rule-text'>{_esc(card.rule)}</p>"
        f"</section><div class='strategy-figs'>{figures}</div>",
        True,
    )


def default_rule_figures(view: VersionView) -> RuleFigures:
    """カードの材料を渡さないときの「ルール」と「規則の図」の場所の 1 文（カードの無い実験は
    仮置き 21、カードから作った実験は仮置き 38）。"""
    return _sentence(NO_CARD_TEXT if view.card_id is None else CARD_NOT_HERE_TEXT)


def readback_link(card_id: str | None, readback_file: Path | None, out_dir: Path | None) -> str:
    """「詳しい説明 ↗」（別窓。D43 §5.4.1 の 6-4、仮置き 11）。ファイルの**有無だけ**を見る。

    無ければ灰色の「詳しい説明（まだ無い）」と閉じた作り方。カードの無い実験は空（仮置き 21）。
    """
    if card_id is None:
        return ""
    if readback_file is None:
        return (
            "<div class='more-link'><span class='btn off'>詳しい説明（まだ無い）</span>"
            f"{_how_to(READBACK_COMMAND)}</div>"
        )
    href = _relative_href(readback_file, out_dir, Path("cards") / f"{card_id}.html")
    return (
        f"<div class='more-link'><a class='btn' href='{_esc(href)}' target='_blank'"
        f" rel='noopener' title='カード {_esc(card_id)} の詳しい説明を別窓で開く'>"
        f"詳しい説明 ↗</a><span class='muted'>{_esc(LINK_NOTE)}</span></div>"
    )


def _details_html(view: VersionView) -> str:
    """「戦略」の閉じた「詳しい中身」（D30 の仮置き 39）。中身と字句と順は今までの章のまま。"""
    out = [
        "<details class='sec more'><summary>詳しい中身 <span class='muted'>部品・役割・戦略の説明・"
        "条件・全文・実行の記録</span></summary><div class='body'>"
    ]
    if view.strategy is not None:
        strategy = view.strategy
        out.append(
            "<h3>戦略の説明"
            f" <span class='muted'>{_esc(strategy.get('strategy_id'))} 版 "
            f"{_esc(strategy.get('version'))}</span></h3>"
            f"{_comment_html(view.strategy_text)}"
        )
        out.append(
            "<h3>部品の組み合わせ</h3>"
            f"{_components_table(strategy, _axis_values(view.experiment))}"
            f"<h4>役割</h4>{_roles_table(strategy)}"
        )
    else:
        out.append(f"<p class='muted'>戦略宣言 {_esc(view.strategy_path)} を読めなかった。</p>")
    out.append(
        "<h3>実験の条件（全実験で揃える前提）</h3>"
        f"{_conditions_table(view.experiment)}"
        f"{_yaml_details('戦略宣言の全文（' + view.strategy_path + '）', view.strategy_text)}"
        f"{_yaml_details('実験設定の全文', view.experiment_text)}"
    )
    out.append(f"<h3>実行の記録</h3>{facts_html(view)}</div></details>")
    return "".join(out)


def _fold(title: str, body: str) -> str:
    return (
        f"<details class='sec fold'><summary>{_esc(title)}</summary>"
        f"<div class='body'>{body}</div></details>"
    )


def _rule_part(rule: RuleFigures, version: int) -> str:
    """ルール・規則の図と、図の下の注記（版 2 以降は「版 1 のカードのもの」。仮置き 19）。"""
    if not rule.from_card:
        return rule.html
    note = FIGURE_NOTE + (LATER_VERSION_NOTE if version > 1 else "")
    return f"{rule.html}<p class='fig-note muted'>{_esc(note)}</p>"


#: 「仮説」の折りたたみの、カードの理由の欄の見出しと、無いときの 1 文（D47 §3.5・§10）。
REASON_TITLE = "なぜ儲かるはずか（カードの理由の欄。結果を見る前に書いた文。判定には使わない）"
NO_REASON_TEXT = "理由の欄が無い（書式の版 1・2 のカード）。"


def reason_html(card: CardInfo | None) -> str:
    """「仮説」の折りたたみに足すカードの種類の札と理由の欄（D47 §3.5、決定 D47-1・D47-P11）。

    カードが無い・読めないときは空（ルールの場所に既に 1 文が出る）。版 1・2 のカードは
    「理由の欄が無い」の 1 文。成績は含まない（カードの文だけ）。
    """
    if card is None or card.raw is None:
        return ""
    try:
        parsed = parse_card(card.raw)
    except CardFormatError:
        return ""
    if parsed.rationale is None or parsed.idea_kind is None:
        return f"<p class='reason muted'>{_esc(NO_REASON_TEXT)}</p>"
    rows = [("案の種類", IDEA_KINDS[parsed.idea_kind])] + [
        (RATIONALE_LABELS[key], text) for key, text in parsed.rationale.items()
    ]
    body = "".join(f"<tr><th>{_esc(k)}</th><td>{_esc(v)}</td></tr>" for k, v in rows)
    return (
        f"<h4 class='reason'>{_esc(REASON_TITLE)}</h4>"
        f"<table class='kv reason'><tbody>{body}</tbody></table>"
    )


def strategy_html(
    view: VersionView,
    out_dir: Path | None = None,
    previous: VersionView | None = None,
    *,
    rule: RuleFigures | None = None,
    reason: str = "",
    siblings: str = "",
) -> str:
    """「戦略」の欄（D43 §5.4.1 の 6。見本 `Strategy.dc.html`）。

    ルール → 規則の図（と注記）→ 「詳しい説明 ↗」1 つ → 閉じた折りたたみ「仮説」「前の版からの
    変更の要点」（版 1 は「探索する軸」）「詳しい中身」（仮置き 19〜22）。折りたたみの中身は今までの
    「戦略」の中身のまま。`rule` は `rule_figures` の出力（無ければ 1 文。`default_rule_figures`）。
    `reason` は「仮説」の下に足すカードの理由の欄（`reason_html`。D47 §3.5）。`siblings` は
    「仮説」の下の閉じた折りたたみ「同じ発想の作り方」（兄弟のカードだけ。D47 §6.4。
    `tools.viewer.siblings`）。
    """
    shown = rule if rule is not None else default_rule_figures(view)
    hypothesis = f"<p class='hypothesis'>{_esc(view.experiment.get('hypothesis', ''))}</p>"
    folds = [_fold("仮説", hypothesis + reason)]
    if siblings:
        folds.append(siblings)
    if previous is None:
        folds.append(_fold("探索する軸", _axes_table(view.experiment)))
    else:
        folds.append(_fold("前の版からの変更の要点", change_html(view, previous)))
    folds.append(_details_html(view))
    return (
        _rule_part(shown, view.version)
        + readback_link(view.card_id, view.readback_file, out_dir)
        + "<section class='folds'>"
        + "".join(folds)
        + "</section>"
    )


def pending_strategy_html(
    card_id: str,
    readback_file: Path | None,
    out_dir: Path | None,
    rule: RuleFigures,
    siblings: str = "",
) -> str:
    """版の無い待ち・進行中のカードの「戦略」（ルール・規則の図・詳しい説明のリンクだけ。
    D43 の仮置き 23）。兄弟のカードなら「同じ発想の作り方」の折りたたみも出す（D47 表 2 の I1）。"""
    folds = f"<section class='folds'>{siblings}</section>" if siblings else ""
    return _rule_part(rule, 1) + readback_link(card_id, readback_file, out_dir) + folds


# --- 版の違い -------------------------------------------------------------------------


def _without_comments(text: str) -> list[str]:
    lines: list[str] = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        body = line.split(" #", 1)[0].rstrip()
        if body:
            lines.append(body)
    return lines


def diff_html(before: str, after: str) -> str:
    """注記の行を除いた差分。同じなら空。"""
    lines = list(
        difflib.unified_diff(_without_comments(before), _without_comments(after), lineterm="", n=2)
    )[2:]
    if not lines:
        return ""
    out: list[str] = []
    for line in lines:
        kind = {"+": "add", "-": "del", "@": "hunk"}.get(line[:1], "ctx")
        out.append(f"<span class='{kind}'>{_esc(line)}</span>")
    return "<pre class='diff'>" + "\n".join(out) + "</pre>"


def change_html(view: VersionView, previous: VersionView | None) -> str:
    """「前の版から何を変えたか」。系譜と、軸・戦略宣言・実験設定の違い。"""
    if previous is None:
        return ""
    lineage = view.experiment.get("lineage")
    out = [f"<section class='card change'><h3>版 {previous.version} からの変更</h3>"]
    if isinstance(lineage, dict):
        kinds = "、".join(
            CHANGE_KIND_NAMES.get(str(kind), str(kind)) + f"（{kind}）"
            for kind in lineage.get("change_kinds") or []
        )
        source = lineage.get("derived_from")
        if isinstance(source, dict):
            source_text = (
                f"実験 {str(source.get('experiment_id', ''))[:12]}… の実行番号 "
                f"{source.get('execution')}"
            )
        else:
            source_text = str(source)
        out.append(
            "<table class='kv'><tbody>"
            f"<tr><th>変更の種類</th><td>{_esc(kinds)}</td></tr>"
            f"<tr><th>変更元</th><td>{_esc(source_text)}</td></tr>"
            f"<tr><th>理由</th><td>{_esc(lineage.get('note', ''))}</td></tr>"
            "</tbody></table>"
        )
    else:
        out.append("<p class='muted'>実験設定に系譜（変更元と理由）が書かれていない。</p>")
    before_axes, after_axes = _axis_values(previous.experiment), _axis_values(view.experiment)
    rows = []
    for key in list(dict.fromkeys([*before_axes, *after_axes])):
        old, new = before_axes.get(key), after_axes.get(key)
        mark = "" if old == new else " class='changed'"
        rows.append(
            f"<tr{mark}><td><code>{_esc(key[0])}.{_esc(key[1])}</code></td>"
            f"<td>{_esc(_values_text(old)) if old is not None else '―'}</td>"
            f"<td>{_esc(_values_text(new)) if new is not None else '―'}</td></tr>"
        )
    grid = _grid_text(view.experiment)
    out.append(
        "<h4>探索する軸</h4>"
        + (f"<p class='muted'>版 {view.version}: {_esc(grid)}</p>" if grid is not None else "")
        + "<div class='table-wrap'><table><thead><tr><th>軸</th>"
        f"<th>版 {previous.version}</th><th>版 {view.version}</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )
    # 戦略宣言の差分は閉じる（D30 の仮置き 39）。「版の比較」のタブでは画面のスクリプトが開く。
    strategy_diff = diff_html(previous.strategy_text, view.strategy_text)
    out.append(
        "<details class='raw strategy-diff'><summary>戦略宣言の差分（注記の行を除く）</summary>"
        f"{strategy_diff}</details>"
        if strategy_diff
        else "<p class='muted'>戦略宣言は変わっていない（注記の行を除いて同じ）。</p>"
    )
    experiment_diff = diff_html(previous.experiment_text, view.experiment_text)
    if experiment_diff:
        out.append(
            "<details class='raw'><summary>実験設定の差分（注記の行を除く）</summary>"
            f"{experiment_diff}</details>"
        )
    out.append("</section>")
    return "".join(out)


# --- 実行の事実・結果 ------------------------------------------------------------------


def _memory_text(value: int | None) -> str | None:
    return None if value is None else f"{value / 1024**3:.2f} GiB"


def facts_html(view: VersionView) -> str:
    facts = view.facts
    rows = [
        ("状態", view.status_label),
        ("実験の識別子", (facts.experiment_id or "")[:16] + "…" if facts.experiment_id else None),
        ("コード", (facts.git_commit or "")[:7] or None),
        ("開始（UTC）", facts.started_at),
        ("終了（UTC）", facts.finished_at),
        ("終了コード", facts.exit_code),
        ("最大メモリ", _memory_text(facts.max_memory_bytes)),
    ]
    body = "".join(
        f"<tr><th>{_esc(k)}</th><td>{_esc(v)}</td></tr>" for k, v in rows if v is not None
    )
    return f"<table class='kv'><tbody>{body}</tbody></table>"


def verdict_badge(view: VersionView) -> str:
    if view.verdict is None:
        return f"<span class='badge none'>{_esc(view.status_label)}</span>"
    tone = VERDICT_TONES.get(view.verdict, "warn")
    label = VERDICT_NAMES.get(view.verdict, view.verdict)
    split = "<span class='badge warn'>両組で判定が割れた</span>" if view.verdict_split else ""
    return f"<span class='badge {tone}'>{_esc(label)}</span>{split}"


# --- 戦略と結果: 一覧の行（D43 §5.3、仮置き 14〜17） --------------------------------------------

#: 戦略のページの保存先（一覧のページの隣）と、作り直しの書きかけの名前（D43 §5.1、仮置き 24）。
STRATEGIES_DIR = "strategies"
STRATEGIES_NEXT = "strategies.next"
#: 一覧の 1 ページの行数（D43 §5.2.1 の 8。limit = 20、offset = (p − 1) × 20）。
PAGE_SIZE = 20

#: 行の状態の鍵（一覧の索引の `st`・URL の `st=`・色の印の名前）。
STATE_RUNNING = "run"
STATE_WAITING = "wait"
STATE_NONE = "none"
#: 判定 → 行の状態の鍵（証拠不足と判定できないは 1 つのボタン。仮置き 15）。知らない判定は `warn`。
VERDICT_STATES: Mapping[str, str] = {
    "MEETS_STANDARD": "ok",
    "BELOW_STANDARD": "ng",
    "INSUFFICIENT_EVIDENCE": "warn",
    "INCOMPLETE": "warn",
    "MET_IN_MECHANISM_CHECK": "mech",
}
#: 状態・判定のボタン（凡例を兼ねる）の並びと言葉（D43 §4.3・仮置き 15）。
STATE_LABELS: Mapping[str, str] = {
    "ok": "共通基準を満たす",
    "ng": "共通基準を満たさない",
    "warn": "証拠不足・判定できない",
    STATE_RUNNING: "進行中",
    STATE_WAITING: "待ち",
    STATE_NONE: "結果なし",
    "mech": "条件をすべて満たした（機構の確認）",
}
#: いつも出すボタン（見本の 5 つ）。「結果なし」「機構の確認」はその行があるときだけ（仮置き 15）。
ALWAYS_STATES = ("ok", "ng", "warn", STATE_RUNNING, STATE_WAITING)
#: 両組で判定が割れた版の判定の文の後ろの添え書き（仮置き 16）。
SPLIT_NOTE = "（両組で割れた）"
#: Voyager Research Engine の状態が読めず、カードの保存先から決めたときの件数の行の後ろの注記
#: （D43 §5.3）。
FALLBACK_NOTE = "進行中かどうかはカードの保存先から決めた"
#: 版の数・終わった日が無いときの印。
DASH = "–"


@dataclass(frozen=True, slots=True)
class Strategy:
    """一覧の 1 行と戦略のページ 1 枚（実験の名前ごと）。`versions` は実行した版と事前登録だけの
    版。"""

    experiment: str
    name: StrategyName
    versions: tuple[VersionView, ...]
    card_id: str | None
    card: CardInfo | None
    state: str
    state_text: str
    finished: datetime | None
    readback_file: Path | None
    dup: bool = False

    @property
    def file(self) -> str:
        """一覧のページから見た戦略のページ（`strategies/<実験の名前>.html`）。"""
        return f"{STRATEGIES_DIR}/{self.experiment}.html"


def _loose_symbol(raw: bytes) -> str:
    """書式に合わないカードの通貨（読めなければ空）。"""
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError:
        return ""
    value = data.get("symbol") if isinstance(data, dict) else None
    return value if isinstance(value, str) else ""


def read_cards(repo_root: Path) -> dict[str, CardInfo]:
    """メインの worktree の `research/hypotheses/` の 3 つの保存先のカード（D43 §5.3 の (b)・
    §5.4.2）。

    ふつうのファイルの `<カードの識別子>.yaml` だけを読む（終わり方の記録 `*.outcome.yaml` は
    読まない。D43 §10）。同じカードが 2 か所にあれば後の保存先（`taken/` → `done/`）を使う。
    """
    found: dict[str, CardInfo] = {}
    for place in CARD_PLACES:
        directory = repo_root / HYPOTHESES_DIR / place
        if not directory.is_dir():
            continue
        for path in sorted(directory.iterdir()):
            if not readback.is_card_file_name(path.name) or path.is_symlink() or not path.is_file():
                continue
            card_id = path.name[: -len(".yaml")]
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            try:
                card = parse_card(raw, path=path.name)
            except CardFormatError:
                found[card_id] = CardInfo(card_id, _loose_symbol(raw), place, None, None)
                continue
            found[card_id] = CardInfo(card_id, card.symbol, place, raw, card.rule, card.idea_id)
    return found


def card_experiments(
    cards: Mapping[str, CardInfo], runner: Mapping[str, RunnerCard] | None
) -> dict[str, str]:
    """カードの実験の名前 → カードの識別子（カードの保存先と Voyager Research Engine の状態の
    両方から。通貨が分からないカードは名前を作れないので入れない）。"""
    found: dict[str, str] = {}
    symbols: dict[str, str] = {card_id: card.symbol for card_id, card in cards.items()}
    for card_id, item in (runner or {}).items():
        if symbols.get(card_id, "") not in SYMBOLS and item.symbol:
            symbols[card_id] = item.symbol
    for card_id, symbol in symbols.items():
        if symbol in SYMBOLS and CARD_ID_PATTERN.fullmatch(card_id) is not None:
            found[experiment_id_of(card_id, symbol)] = card_id
    return found


def _moment(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def day_text(moment: datetime | None, now: datetime) -> str:
    """終わった日（Mac の時刻帯。今年なら `M/D`、去年以前は `YYYY/M/D`。無ければ「–」。
    仮置き 17）。"""
    if moment is None:
        return DASH
    local, today = moment.astimezone(), now.astimezone()
    if local.year == today.year:
        return f"{local.month}/{local.day}"
    return f"{local.year}/{local.month}/{local.day}"


def _shown(exp: ExperimentView) -> bool:
    """動作確認の実験を外す決まり（D43 §4.4、仮置き 7）: 格子の探索の版が 1 つでもあれば出す。"""
    return any(is_research_experiment(view.experiment) for view in exp.versions)


def _series_pair(versions: Sequence[VersionView]) -> str | None:
    """「そのほか」の実験の通貨（最新の版の `execution_series` の先頭。仮置き 5）。"""
    for view in reversed(versions):
        pair = str(view.experiment.get("execution_series", "")).split("/")[0]
        if len(pair) == 6 and pair.isalpha():
            return pair.upper()
    return None


def _latest_verdict(versions: Sequence[VersionView]) -> VersionView | None:
    """実行した版のうち番号が最も大きく、判定のある版（仮置き 14）。"""
    judged = [view for view in versions if view.verdict is not None]
    return max(judged, key=lambda view: view.version) if judged else None


def _verdict_state(view: VersionView) -> tuple[str, str]:
    verdict = str(view.verdict)
    text = VERDICT_NAMES.get(verdict, verdict) + (SPLIT_NOTE if view.verdict_split else "")
    return VERDICT_STATES.get(verdict, "warn"), text


def build_strategies(
    experiments: Sequence[ExperimentView],
    cards: Mapping[str, CardInfo],
    runner: Mapping[str, RunnerCard] | None,
    cards_dir: Path,
) -> tuple[list[Strategy], bool]:
    """一覧の行と戦略のページの材料（D43 §5.3 の表）。2 つ目は、カードの保存先から進行中かどうかを
    決めた行があるか（Voyager Research Engine の状態が読めないとき。件数の行の注記）。

    行の状態は上から: 進行中（Voyager Research Engine の状態の段が C1〜C13）→ 待ち（`queue/` に
    あり状態に無い、または C0）→ 最新の判定 → 結果なし。状態が読めなければ `taken/` →
    進行中、`queue/` → 待ち。
    """
    by_name = {exp.name: exp for exp in experiments}
    from_cards = card_experiments(cards, runner)
    names = {exp.name for exp in experiments if _shown(exp)} | set(from_cards)
    fallback = False
    found: list[Strategy] = []
    for name in sorted(names):
        versions = tuple(by_name[name].versions) if name in by_name else ()
        card_id = card_id_of_experiment(name)
        card = cards.get(card_id) if card_id is not None else None
        state: str | None = None
        text = ""
        if card_id is not None:
            item = None if runner is None else runner.get(card_id)
            place = None if card is None else card.place
            if runner is None or (item is not None and item.kind == UNREADABLE):
                fallback = fallback or place in {"taken", "queue"}
                state = {"taken": STATE_RUNNING, "queue": STATE_WAITING}.get(place or "")
            elif item is not None and item.kind == RUNNING:
                state = STATE_RUNNING
            elif (item is not None and item.kind == WAITING) or (item is None and place == "queue"):
                state = STATE_WAITING
        judged = _latest_verdict(versions)
        finished: datetime | None = None
        if state is not None:
            text = STATE_LABELS[state]
        elif judged is not None:
            state, text = _verdict_state(judged)
            finished = _moment(judged.facts.finished_at)
        else:
            state, text = STATE_NONE, STATE_LABELS[STATE_NONE]
        label = experiment_strategy_name(name, series_pair=_series_pair(versions))
        readback_file = None if card_id is None else readback_file_of(cards_dir, card_id)
        found.append(
            Strategy(name, label, versions, card_id, card, state, text, finished, readback_file)
        )
    # 表示名が重なった戦略には、表示名の後ろに小さく正式な識別子を添える（仮置き 6）。
    labels = Counter(item.name.label for item in found)
    return [replace(item, dup=labels[item.name.label] > 1) for item in found], fallback


# --- 同じ発想の作り方（D47 §6.4。D47 実装 PR 4） ------------------------------------------------


def recipe_text(card: CardInfo | None) -> str:
    """作り方の要点: カードの戦略の部品の名前（D47 §11.5 の PR4-13。`siblings.recipe_of`）。
    読めなければ空。"""
    if card is None or card.raw is None:
        return ""
    try:
        parsed = parse_card(card.raw)
    except CardFormatError:
        return ""
    return recipe_of(parsed.strategy)


def sibling_groups(strategies: Sequence[Strategy]) -> dict[str, list[Strategy]]:
    """発想の識別子 → 兄弟の戦略（カードの識別子の順。D47 §6.2）。"""
    groups: dict[str, list[Strategy]] = {}
    for item in strategies:
        idea = None if item.card is None else item.card.idea_id
        if idea is not None and item.card_id is not None:
            groups.setdefault(idea, []).append(item)
    return {idea: sorted(items, key=lambda s: str(s.card_id)) for idea, items in groups.items()}


def _way(item: Strategy) -> Way:
    first = next((view for view in item.versions if view.version == 1), None)
    verdict = None if first is None else first.verdict
    return Way(
        card_id=str(item.card_id),
        label=item.name.label,
        file=f"{item.experiment}.html",
        place=None if item.card is None else item.card.place,
        ran=any(view.status != "registered" for view in item.versions),
        verdict=verdict,
        verdict_label=None if verdict is None else VERDICT_NAMES.get(verdict, verdict),
        signs=None if first is None else first.net_signs,
        candidate_not_run=first is not None and first.candidate_not_run,
        recipe=recipe_text(item.card),
    )


def sibling_fold(item: Strategy, groups: Mapping[str, Sequence[Strategy]]) -> str:
    """このページのカードが兄弟なら「同じ発想の作り方」の折りたたみ（D47 §6.4）。違えば空。"""
    idea = None if item.card is None else item.card.idea_id
    if idea is None or item.card_id is None:
        return ""
    return fold_html([_way(way) for way in groups.get(idea, ())], item.card_id)


# --- 戦略と結果: 一覧のページ（D43 §5.2） --------------------------------------------------------


def _row_payload(item: Strategy, now: datetime) -> dict[str, Any]:
    mouth = {HUMAN_PLANNER_LABEL: "human", AI_PLANNER_LABEL: "ai"}.get(item.name.planner, "")
    count = len(item.versions)
    return {
        "id": item.experiment,
        "label": item.name.label,
        "pair": item.name.pair or "",
        "who": mouth,
        "whoLabel": item.name.planner,
        "n": count if count and item.state != STATE_WAITING else None,
        "st": item.state,
        "text": item.state_text,
        "day": day_text(item.finished, now),
        "date": "" if item.finished is None else item.finished.astimezone().date().isoformat(),
        "file": item.file,
        "dup": item.dup,
    }


def _new_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """既定の並び: 進行中 → 待ち → 終わった日の新しい順（同じ日なら表示名の順）。日の無い行は
    同じ区分の最後（仮置き 17）。安定な並べ替えを 3 回重ねる。"""
    ordered = sorted(rows, key=lambda row: (row["label"], row["id"]))
    ordered.sort(key=lambda row: str(row["date"]), reverse=True)
    ordered.sort(key=lambda row: {STATE_RUNNING: 0, STATE_WAITING: 1}.get(str(row["st"]), 2))
    return ordered


def index_payload(strategies: Sequence[Strategy], now: datetime) -> dict[str, Any]:
    """一覧のページに埋め込む索引（1 戦略 1 件。D43 の仮置き 12）。行は既定の並び順で持ち、
    戦略名の順は位置の並び（`byName`）で持つ。"""
    rows = _new_order([_row_payload(item, now) for item in strategies])
    by_name = sorted(range(len(rows)), key=lambda i: (rows[i]["label"], rows[i]["id"]))
    present = {str(row["st"]) for row in rows}
    states = [key for key in STATE_LABELS if key in ALWAYS_STATES or key in present]
    pairs = sorted({str(row["pair"]) for row in rows if row["pair"]})
    return {"size": PAGE_SIZE, "states": states, "pairs": pairs, "rows": rows, "byName": by_name}


def _json(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def _fetched_parts(fetched: str | None) -> tuple[str | None, str]:
    """作業用の写しの取ってきた時刻（UTC の ISO 8601）と、Mac の時刻帯の「データは M/D HH:MM
    時点」。"""
    moment = _moment(fetched)
    if fetched is None or moment is None:
        return None, ""
    local = moment.astimezone()
    return fetched, f"データは {local.month}/{local.day} {local:%H:%M} 時点"


def screens_row(
    out_dir: Path | None,
    generated_at: str = "",
    *,
    fetched: str | None = None,
    here: Path | None = None,
) -> str:
    """上の帯（D43 §3。全ページ共通の `style.top_bar`）。ほかのページは**あるかどうかだけ**を見る
    （中身は読まない）。

    `out_dir` は一覧のページのフォルダ（研究の画面のフォルダ）、`here` はページを書くフォルダ
    （戦略のページは `strategies/`。既定は `out_dir`）。「戦略と結果」は 1 つの研究の画面を指す
    （D41 §6）: この画面がそれなら、一覧のページでは今いる印だけ（リンクにしない）、戦略のページでは
    一覧へのリンクに今いる印を付ける。写しの画面があるときの手元の画面なら、写しの画面へのリンクに
    して今いる印を付けない。右端は「作成 HH:MM」（マウスを重ねると日付つきの作成の時刻と、写しの
    取ってきた時刻。D43 の仮置き 10）。
    """
    clock = generated_at.rsplit(" ", 1)[-1]
    right = f"作成 {clock}" if generated_at else ""
    iso, stale_text = _fetched_parts(fetched)
    title = f"作成 {generated_at}" if generated_at else None
    if title is not None and iso is not None:
        title += f"。{stale_text}（研究の保存先から取得した時刻）"
    extra: dict[str, Any] = {"right": right, "right_title": title}
    if iso is not None:
        extra |= {"fetched": iso, "fetched_text": stale_text}
    if out_dir is None:
        return top_bar(current="results", progress=None, results=None, **extra)
    place = here or out_dir
    if one_screen_dir(out_dir) == out_dir:
        own = None if place == out_dir else _relative_href(out_dir / SCREEN_PAGE, place, Path())
        return top_bar(
            current="results", progress=progress_href(out_dir, place), results=own, **extra
        )
    return top_bar(
        current=None,
        progress=progress_href(out_dir, place),
        results=results_href(out_dir, place),
        **extra,
    )


#: 立案者の絞り込みの選択肢（値は URL の `who=ai`・`who=human`。言葉は `tools.viewer.names`）。
_WHO_OPTIONS = (
    "<option value=''>すべて</option>"
    f"<option value='ai'>{html.escape(AI_PLANNER_LABEL)}</option>"
    f"<option value='human'>{html.escape(HUMAN_PLANNER_LABEL)}</option>"
)


def _chips(states: Sequence[str]) -> str:
    return "".join(
        f"<button type='button' class='chip' id='st-{key}' data-st='{key}' aria-pressed='false'>"
        f"<span class='dot {key}'></span>{_esc(STATE_LABELS[key])}</button>"
        for key in states
    )


def render_list_page(
    strategies: Sequence[Strategy],
    generated_at: str,
    out_dir: Path | None = None,
    *,
    now: datetime,
    fetched: str | None = None,
    fallback: bool = False,
) -> str:
    """一覧のページ（`index.html`。D43 §5.2、見本 `Results.dc.html`）。索引は埋め込んだ JSON で
    持ち、検索・絞り込み・並び順・ページ送りはページの中のスクリプトで行う（`fetch` を
    使わない）。"""
    data = index_payload(strategies, now)
    pairs = "".join(f"<option value='{_esc(pair)}'>{_esc(pair)}</option>" for pair in data["pairs"])
    note = f"<span class='muted'>{_esc(FALLBACK_NOTE)}</span>" if fallback else ""
    return (
        _LIST_PAGE.replace("__CSS__", _COMMON_CSS + TOP_BAR_CSS + _LIST_CSS)
        .replace("__TOP_BAR__", screens_row(out_dir, generated_at, fetched=fetched))
        .replace("__PAIRS__", pairs)
        .replace("__WHO__", _WHO_OPTIONS)
        .replace("__CHIPS__", _chips(data["states"]))
        .replace("__FALLBACK__", note)
        .replace("__INDEX__", _json(data))
        .replace("__SCRIPT__", _LIST_SCRIPT)
        .replace("__STALE__", STALE_SCRIPT if fetched is not None else "")
    )


# --- 戦略と結果: 戦略のページ（D43 §5.4） --------------------------------------------------------


def _tone(view: VersionView) -> str:
    """版のボタンの丸の色（判定の色。判定の無い版は「結果なし」の白い丸）。"""
    return VERDICT_STATES.get(str(view.verdict), "warn") if view.verdict else STATE_NONE


def _head(item: Strategy, badge: str, finished: datetime | None, now: datetime) -> str:
    """見出しの下の行（判定の印・立案者・正式な識別子・終わった日。D43 §5.4.1 の 3）。"""
    parts = [
        badge,
        f"<span>立案者 {_esc(item.name.planner)}</span>",
        f"<span>正式な識別子 <code>{_esc(item.experiment)}</code></span>",
    ]
    if finished is not None:
        parts.append(f"<span>終わった日 {_esc(day_text(finished, now))}</span>")
    return "".join(parts)


def _version_payload(
    view: VersionView,
    previous: VersionView | None,
    out_dir: Path | None,
    rule: RuleFigures | None,
    reason: str = "",
    siblings: str = "",
) -> dict[str, Any]:
    report = view.report
    return {
        "version": view.version,
        "status": view.status,
        "statusLabel": view.status_label,
        "badge": verdict_badge(view),
        "tone": _tone(view),
        "verdict": VERDICT_NAMES.get(view.verdict, view.verdict) if view.verdict else None,
        "previous": previous.version if previous else None,
        "strategy": strategy_html(
            view, out_dir, previous, rule=rule, reason=reason, siblings=siblings
        ),
        "change": change_html(view, previous),
        "reportPreamble": report.preamble if report else "",
        "sections": [{"title": s.title, "html": s.html} for s in report.sections] if report else [],
        "diagnostics": view.diagnostics_html,
    }


def strategy_payload(
    item: Strategy,
    out_dir: Path | None,
    figures_dir: Path,
    now: datetime,
    siblings: str = "",
) -> dict[str, Any]:
    """戦略のページに埋め込む材料（全部の版）。`out_dir` は戦略のページを書くフォルダ。
    `siblings` は「同じ発想の作り方」の折りたたみ（`sibling_fold`）。"""
    rule = rule_figures(item.card_id, item.card, figures_dir)
    reason = reason_html(item.card) if item.card_id is not None else ""
    versions: list[dict[str, Any]] = []
    for index, view in enumerate(item.versions):
        previous = item.versions[index - 1] if index > 0 else None
        payload = _version_payload(view, previous, out_dir, rule, reason, siblings)
        payload["head"] = _head(item, payload["badge"], _moment(view.facts.finished_at), now)
        versions.append(payload)
    pending = None
    if not versions and item.card_id is not None:
        badge = f"<span class='badge {item.state}'>{_esc(item.state_text)}</span>"
        pending = {
            "head": _head(item, badge, None, now),
            "strategy": pending_strategy_html(
                item.card_id, item.readback_file, out_dir, rule, siblings
            ),
        }
    return {
        "id": item.experiment,
        "label": item.name.label,
        "dup": item.dup,
        "versions": versions,
        "pending": pending,
        "openSections": OPEN_REPORT_SECTIONS,
    }


def render_strategy_page(
    item: Strategy,
    generated_at: str,
    out_dir: Path | None,
    *,
    figures_dir: Path,
    now: datetime,
    fetched: str | None = None,
    siblings: str = "",
) -> str:
    """戦略のページ（`strategies/<実験の名前>.html`。D43 §5.4、見本 `Strategy.dc.html`）。
    `out_dir` は一覧のページのフォルダ（研究の画面のフォルダ）。`siblings` は「同じ発想の作り方」の
    折りたたみ（`sibling_fold`。兄弟のカードだけ）。"""
    here = None if out_dir is None else out_dir / STRATEGIES_DIR
    data = strategy_payload(item, here, figures_dir, now, siblings)
    bar = screens_row(out_dir, generated_at, fetched=fetched, here=here)
    if out_dir is None:
        bar = top_bar(current="results", progress=None, results=f"../{SCREEN_PAGE}", right="")
    return (
        _STRATEGY_PAGE.replace("__TITLE__", _esc(item.name.label))
        .replace(
            "__CSS__", _COMMON_CSS + TOP_BAR_CSS + FIGURES_CSS + _STRATEGY_CSS + DIAGNOSTICS_CSS
        )
        .replace("__FIGURE_MARK__", FIGURE_MARK_COLOR)
        .replace("__TOP_BAR__", bar)
        .replace("__DATA__", _json(data))
        .replace("__SCRIPT__", _STRATEGY_SCRIPT)
        .replace("__STALE__", STALE_SCRIPT if fetched is not None else "")
    )


# --- 書き出し ----------------------------------------------------------------------------------


#: 画面の公開（戦略のページのフォルダと一覧のページの置き換え）の排他の印のファイルの名前。研究の
#: 画面のフォルダに置き、消さない。
PUBLISH_LOCK = ".strategies.lock"


@contextmanager
def publish_lock(screen_dir: Path) -> Iterator[None]:
    """研究の画面のフォルダの公開の錠（`fcntl.flock`）。実行の包みと 5 分ごとの処理が同じ画面を
    同時に作り直しうるので、戦略のページのフォルダと一覧のページの置き換えを 1 組としてこの錠の中で
    行う（後に錠を取ったほうの組がそろって残る。一覧のリンク先が欠けない）。錠は処理が終われば
    （落ちても）外れる。"""
    screen_dir.mkdir(parents=True, exist_ok=True)
    with (screen_dir / PUBLISH_LOCK).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _staging_prefix() -> str:
    """ツールを単独で実行したときの戦略のページの書きかけのフォルダの名前の頭
    （`strategies.next.<プロセス番号>.<一時の名前>/`）。"""
    return f"{STRATEGIES_NEXT}.{os.getpid()}."


def _temp_page(out: Path) -> Path:
    """ツールを単独で実行したときの一覧のページの書きかけ（`.<一覧の名前>.<プロセス番号>.tmp`）。"""
    return out.with_name(f".{out.name}.{os.getpid()}.tmp")


def _old_dir(final: Path) -> Path:
    """置き換えで退けた前のフォルダ（`<フォルダの名前>.old.<プロセス番号>/`）。"""
    return final.with_name(f"{final.name}.old.{os.getpid()}")


def _process_ended(pid: int) -> bool:
    """プロセス番号 `pid` のプロセスがもう無いと確かめられたら真。自分・生きている・確かめられない
    ときは偽（消さない側に倒す）。"""
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False  # 権限が無い（別の利用者の生きているプロセス）など
    return False


def sweep_leftovers(screen_dir: Path, page_name: str = SCREEN_PAGE) -> list[str]:
    """強制終了された研究の画面のツールが画面のフォルダに残した書きかけを消し、消した名前を返す
    （PR #414 の設計適合レビューの軽い指摘。D43 §5.1 の v0.13 の注記）。

    消すのは、このツールがプロセス番号を入れて作る次の 3 つの名前に合い、かつそのプロセスが
    もう無いと確かめられたものだけ: 戦略のページの書きかけのフォルダ
    `strategies.next.<番号>.<一時の名前>/`・退けた前のフォルダ `strategies.old.<番号>/`・一覧の
    ページの書きかけ `.<page_name>.<番号>.tmp`。5 分ごとの処理の `strategies.next/` と
    `index.next.html`（番号が無い。次の作り直しが自分で消すか上書きする）、名前の合わないもの、
    リンク、種類の違うもの（フォルダの名前のファイルなど）には触れない。`publish_lock` の中で呼ぶ。
    """
    patterns = (
        (re.compile(rf"{re.escape(STRATEGIES_NEXT)}\.(\d+)\.[a-z0-9_]+"), True),
        (re.compile(rf"{re.escape(STRATEGIES_DIR)}\.old\.(\d+)"), True),
        (re.compile(rf"\.{re.escape(page_name)}\.(\d+)\.tmp"), False),
    )
    removed: list[str] = []
    try:
        entries = sorted(screen_dir.iterdir())
    except OSError:
        return removed
    for entry in entries:
        for pattern, is_dir in patterns:
            match = pattern.fullmatch(entry.name)
            if match is None:
                continue
            right_kind = entry.is_dir() if is_dir else entry.is_file()
            if entry.is_symlink() or not right_kind or not _process_ended(int(match.group(1))):
                break
            if is_dir:
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
            if not entry.exists():
                removed.append(entry.name)
            break
    return removed


def replace_dir(new: Path, final: Path) -> None:
    """書き終えた `new` のフォルダで `final` を置き換える（消えた戦略のファイルを残さない。D43 の
    仮置き 24）。前の `final` はこの処理だけの一時の名前に退けてから消す。呼ぶ側が
    `publish_lock` の中で呼ぶ。"""
    old = _old_dir(final)
    if final.exists():
        os.replace(final, old)
    os.replace(new, final)
    shutil.rmtree(old, ignore_errors=True)


@dataclass(frozen=True, slots=True)
class Screen:
    """戦略と結果の材料（一覧の行と、カードの保存先から決めた行があるか）。"""

    strategies: list[Strategy]
    fallback: bool


def collect_screen(
    runs_root: Path,
    repo_root: Path,
    readback_root: Path | None = None,
    *,
    cards_dir: Path | None = None,
    main_root: Path | None = None,
    diagnostics_cache: DiagnosticsCache | None = None,
) -> Screen:
    """版のディレクトリ・事前登録の実験設定・カード・Voyager Research Engine の状態から、戦略と
    結果の材料を集める（D43 §5.3、§10 の「開くもの」）。詳しい説明の有無は
    `<readback-root>/runs/viewer/cards/`（`cards_dir` を渡せばそこ）で見る。カードと Voyager
    Research Engine の状態はメインの worktree `main_root`（既定は `repo_root`。実行の包みは
    実験の worktree を `repo_root` に渡すので、メインの worktree を別に渡す）から読む。"""
    main = main_root or repo_root
    cards = read_cards(main)
    runner = runner_cards(main / "runs" / "runner" / "state")
    names = card_experiments(cards, runner)
    ended = {
        name
        for name, card_id in names.items()
        if card_id in cards and cards[card_id].place == "done"
    }
    where = cards_dir or (readback_root or runs_root) / READBACK_DIR
    experiments = collect(
        runs_root,
        repo_root,
        also=set(names),
        ended=ended,
        cards_dir=where,
        diagnostics_cache=diagnostics_cache,
    )
    strategies, fallback = build_strategies(experiments, cards, runner, where)
    return Screen(strategies, fallback)


def write_screen(
    screen: Screen,
    out: Path,
    *,
    figures_dir: Path,
    generated_at: str,
    now: datetime,
    fetched: str | None = None,
    strategies_next: Path | None = None,
) -> int:
    """一覧のページを `out` に、戦略のページを `<out のフォルダ>/strategies/` に書く。書いた戦略の
    ページの数を返す。

    戦略のページは、まず書きかけのフォルダ（既定は
    `<out のフォルダ>/strategies.next.<プロセス番号>.<一時の名前>/`。
    5 分ごとの処理の `strategies.next/` と重ならない）に全部書く。
    `strategies_next` を渡さないときは書き終えた後に `strategies/` と置き換える。渡したとき
    （5 分ごとの処理）は置き換えない（呼ぶ側が一覧のページと一緒に置き換える）。リンクはどちらでも
    最後の保存先（`strategies/`）から見た相対で作る。置き換える前に、錠の中で、強制終了された
    このツールの書きかけを消す（`sweep_leftovers`）。
    """
    screen_dir = out.parent
    if strategies_next is None:
        # 実行の包みと 5 分ごとの処理（`strategies.next/`）が同時に書いても重ならない名前。
        # プロセス番号を入れ、強制終了された後に書きかけと確かめて消せるようにする。
        staging = Path(tempfile.mkdtemp(prefix=_staging_prefix(), dir=screen_dir))
    else:
        staging = strategies_next
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)
    try:
        groups = sibling_groups(screen.strategies)
        for item in screen.strategies:
            page = render_strategy_page(
                item,
                generated_at,
                screen_dir,
                figures_dir=figures_dir,
                now=now,
                fetched=fetched,
                siblings=sibling_fold(item, groups),
            )
            (staging / f"{item.experiment}.html").write_text(page, encoding="utf-8")
        index = render_list_page(
            screen.strategies,
            generated_at,
            screen_dir,
            now=now,
            fetched=fetched,
            fallback=screen.fallback,
        )
        if strategies_next is not None:
            # 5 分ごとの処理: 一覧のページ（`index.next.html`）を書くだけ。置き換えは呼ぶ側が
            # 錠の中で行う。
            out.write_text(index, encoding="utf-8")
            return len(screen.strategies)
        # 一覧のページも一時の名前に書き、戦略のページのフォルダと 1 組で錠の中で置き換える。
        temp = _temp_page(out)
        temp.write_text(index, encoding="utf-8")
        with publish_lock(screen_dir):
            sweep_leftovers(screen_dir, out.name)
            replace_dir(staging, screen_dir / STRATEGIES_DIR)
            os.replace(temp, out)
    except BaseException:
        if strategies_next is None:
            shutil.rmtree(staging, ignore_errors=True)  # 書きかけを残さない（前の画面は残る）
            _temp_page(out).unlink(missing_ok=True)
        raise
    return len(screen.strategies)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument(
        "--runs-root",
        type=Path,
        default=Path("."),
        help="`experiment run --out` に渡した保存先（その下の runs/experiments/ を読む）",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="未実行の版の実験設定（configs/experiments/）を読むリポジトリ",
    )
    parser.add_argument(
        "--main-root",
        type=Path,
        default=None,
        help="カード・規則の図の台本・Voyager Research Engine の状態を読むメインの worktree"
        "（既定: --repo-root）",
    )
    parser.add_argument(
        "--readback-root",
        type=Path,
        default=None,
        help="読み戻しを探すルートディレクトリ（その下の runs/viewer/cards/ を見る。"
        "既定: --runs-root と同じ）",
    )
    parser.add_argument(
        "--out", type=Path, help="一覧のページの HTML（既定: <runs-root>/runs/viewer/index.html）"
    )
    parser.add_argument(
        "--strategies-next",
        type=Path,
        default=None,
        help="戦略のページの書きかけのフォルダ（渡すと置き換えない。5 分ごとの処理が使う）",
    )
    parser.add_argument("--open", action="store_true", help="書き出した後にブラウザで開く（macOS）")
    args = parser.parse_args(argv)

    out = args.out or args.runs_root / "runs" / "viewer" / "index.html"
    # 「診断」のタブの材料のキャッシュ（D48 §8.3・第9.4節の P4。画面のフォルダの直下。手元の画面と
    # 写しの画面で別のファイル）。読み直しが長いときは途中でも書き、最後にこの回に使った
    # 項目だけを書く。
    diagnostics_cache = DiagnosticsCache(cache_path(out.parent))
    try:
        screen = collect_screen(
            args.runs_root,
            args.repo_root,
            args.readback_root,
            main_root=args.main_root,
            diagnostics_cache=diagnostics_cache,
        )
    except ViewerInputError as exc:
        print(f"画面の材料を読めない: {exc}", file=sys.stderr)
        return 1
    diagnostics_cache.save()
    out.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    generated_at = now.astimezone().strftime("%Y-%m-%d %H:%M")
    # 研究の保存先（S3）の作業用の写しから作った画面は、取ってきた時刻を上の帯に埋め込む（D37 の
    # 仮置き 53、D43 の仮置き 10。保存先に届かないときは最後に取ってきた写しで作るため）。
    fetched = fetched_at(args.runs_root)
    pages = write_screen(
        screen,
        out,
        figures_dir=(args.main_root or args.repo_root) / readback.FIGURES_DIR,
        generated_at=generated_at,
        now=now,
        fetched=fetched,
        strategies_next=args.strategies_next,
    )
    count = sum(len(item.versions) for item in screen.strategies)
    # 成績の数値は出さない（保存先と件数だけ）。
    print(
        f"研究の画面を書き出した: {out.resolve()}（戦略 {len(screen.strategies)} 件・"
        f"版 {count} 件・"
        f"戦略のページ {pages} 枚）"
    )
    if args.open and sys.platform == "darwin":
        subprocess.run(["open", str(out)], check=False)
    return 0


#: 一覧のページと戦略のページに共通の色・書体・印（見本の色。判定の色は戦略と結果のページの中だけ、
#: 青はリンクと選んだタブ・版のボタンの印。D43 §4.3、仮置き 37）。
_COMMON_CSS = """
:root {
  --bg: #ffffff; --panel: #ffffff; --text: #14181f; --muted: #5c6370; --line: #d5d9e0;
  --soft: #f2f4f7; --code: #f2f4f7; --accent: #1f5fd1; --accent-soft: #e8f0fd;
  --good: #1f7a4d; --good-soft: #e3f4ea; --bad: #b42318; --bad-soft: #fde8e6;
  --warn: #9a5b00; --warn-dot: #c77700; --warn-soft: #fdf1dc; --none-soft: #eceff3;
  --hollow: #ffffff; --ring-run: #14181f; --ring-wait: #8a919e; --ring-none: #b9bfca;
  --add: #e3f4ea; --del: #fde8e6; --changed: #fff6d6; --sub: var(--muted); --rail: var(--line);
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #10141b; --panel: #171c25; --text: #e7eaf0; --muted: #a3abb9; --line: #323a48;
    --soft: #171c25; --code: #262b35; --accent: #79a4ff; --accent-soft: #22304a;
    --good: #6fd29b; --good-soft: #17352a; --bad: #ff8a80; --bad-soft: #3d1d1b;
    --warn: #f0b860; --warn-dot: #ffb84d; --warn-soft: #3a2d14; --none-soft: #2a2f3a;
    --hollow: #10141b; --ring-run: #e7eaf0; --ring-wait: #8a919e; --ring-none: #5c6370;
    --add: #17352a; --del: #3d1d1b; --changed: #3a3214;
  }
}
* { box-sizing: border-box; }
html, body { margin: 0; background: var(--bg); color: var(--text); }
body {
  font: 16px/1.55 "Hiragino Sans", "Hiragino Kaku Gothic ProN", "Noto Sans JP", system-ui,
    sans-serif;
  font-variant-numeric: tabular-nums;
}
code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px; }
code { background: var(--code); padding: 1px 4px; border-radius: 4px; }
.muted { color: var(--muted); }
[hidden] { display: none !important; }
.dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%; flex: none;
  box-sizing: border-box; background: var(--muted); }
.dot.ok, .dot.mech { background: var(--good); }
.dot.ng { background: var(--bad); }
.dot.warn { background: var(--warn-dot); }
.dot.run { background: var(--hollow); border: 2px solid var(--ring-run); }
.dot.wait { background: var(--hollow); border: 2px solid var(--ring-wait); }
.dot.none { background: var(--hollow); border: 2px solid var(--ring-none); }
"""

_LIST_CSS = """
.wrap { max-width: 1240px; margin: 0 auto; padding: 0 32px 56px; }
.head { padding: 26px 0 18px; }
.head h1 { font-size: 30px; line-height: 1.2; margin: 0 0 6px; font-weight: 800; }
.lead { margin: 0; color: var(--muted); font-size: 14px; }
.filters { display: flex; flex-wrap: wrap; gap: 12px 16px; align-items: flex-end; padding: 16px;
  background: var(--soft); border-radius: 6px; }
.filters label { flex: 1 1 140px; display: flex; flex-direction: column; gap: 4px; font-size: 13px;
  color: var(--muted); }
.filters label.f-q { flex: 2 1 280px; }
.filters input, .filters select { min-height: 44px; padding: 0 12px; border: 1px solid
  var(--ring-none); border-radius: 6px; background: var(--panel); color: var(--text);
  font: inherit; font-size: 15px; }
.chips { flex: 1 1 100%; display: flex; flex-wrap: wrap; gap: 8px; align-items: center;
  font-size: 13px; }
.chip { display: inline-flex; gap: 6px; align-items: center; min-height: 36px; padding: 0 12px;
  border-radius: 999px; font: inherit; font-size: 13px; border: 1px solid var(--ring-none);
  background: var(--panel); color: var(--text); cursor: pointer; }
.chip[aria-pressed="true"] { border-color: var(--text); background: var(--text); color: var(--bg);
  font-weight: 700; }
.clear { margin-left: auto; min-height: 36px; padding: 0 12px; border: 0; background: none;
  color: var(--accent); font: inherit; font-size: 13px; font-weight: 700; cursor: pointer; }
.count { display: flex; flex-wrap: wrap; gap: 8px 16px; align-items: center; margin: 18px 0 6px;
  font-size: 14px; }
.count .muted { font-size: 13px; }
.list { overflow-x: auto; }
table.t { width: 100%; min-width: 860px; border-collapse: separate; border-spacing: 0;
  font-size: 15px; }
.t th, .t td { padding: 12px 14px; text-align: left; border-bottom: 1px solid var(--line); }
.t thead th { color: var(--muted); font-weight: 600; font-size: 13px; }
.t thead th:nth-child(1) { width: 36%; } .t thead th:nth-child(2) { width: 11%; }
.t thead th:nth-child(3) { width: 10%; } .t thead th:nth-child(4) { width: 8%; }
.t thead th:nth-child(5) { width: 22%; } .t thead th:nth-child(6) { width: 13%; }
.t tbody tr:last-child td, .t tbody tr:last-child th { border-bottom: 0; }
.t tbody tr:hover td, .t tbody tr:hover th { background: var(--soft); }
.t tbody th a { color: var(--accent); font-weight: 700; text-decoration: none; }
.t tbody th a:hover { text-decoration: underline; }
.t .id { color: var(--muted); font-weight: 400; font-size: 12px; margin-left: 6px; }
.st { display: inline-flex; gap: 8px; align-items: center; }
.empty { margin: 24px 0; padding: 28px; text-align: center; color: var(--muted);
  background: var(--soft); border-radius: 6px; }
.pager { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: flex-end;
  margin-top: 16px; font-size: 14px; }
.pager button { min-height: 44px; padding: 0 16px; border: 1px solid var(--ring-none);
  border-radius: 6px; background: var(--panel); color: var(--text); font: inherit;
  cursor: pointer; }
.pager button:disabled { opacity: .4; cursor: default; }
@media (max-width: 800px) { .wrap { padding: 0 16px 40px; } }
"""

_LIST_PAGE = """<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>戦略と結果</title>
<style>
__CSS__</style>
</head>
<body>
__TOP_BAR__
<div class="wrap">
<header class="head"><h1>戦略と結果</h1>
<p class="lead">戦略の名前を押すと、その戦略のページ（戦略・結果・版の比較）を開きます。\
待ち・進行中のカードもここに並びます。</p></header>
<div class="filters">
<label class="f-q">検索（戦略名・通貨ペア）<input type="search" id="q" \
placeholder="例: pullback、GBPJPY" autocomplete="off"></label>
<label>通貨ペア<select id="pair"><option value="">すべて</option>__PAIRS__</select></label>
<label>立案者<select id="who">__WHO__</select></label>
<label>並び順<select id="sort"><option value="new">終わった日が新しい順</option>\
<option value="name">戦略名の順</option></select></label>
<div class="chips"><span class="muted">状態・判定（押して絞り込み。色の凡例を兼ねる）</span>\
__CHIPS__<button type="button" id="clear" class="clear">条件をクリア</button></div>
</div>
<div class="count"><b id="range"></b>__FALLBACK__</div>
<div id="list" class="list"><table class="t"><thead><tr><th scope="col">戦略</th>\
<th scope="col">通貨ペア</th><th scope="col">立案者</th><th scope="col">版の数</th>\
<th scope="col">状態・最新の版の判定</th><th scope="col">終わった日</th></tr></thead>\
<tbody id="rows"></tbody></table></div>
<p id="empty" class="empty" hidden>条件に合う戦略がありません。\
「条件をクリア」で全件に戻せます。</p>
<div class="pager"><button type="button" id="prev">‹ 前へ</button><span id="pagetext"></span>\
<button type="button" id="next">次へ ›</button></div>
<noscript><p class="empty">この一覧はページの中のスクリプトで出します。ブラウザのスクリプトを\
有効にしてください。</p></noscript>
</div>
<script id="index" type="application/json">__INDEX__</script>
<script>
__SCRIPT__</script>
__STALE__
</body>
</html>
"""

#: 一覧のページのスクリプト（D43 §5.2.2 の表 2-1、仮置き 12・13・25）。条件は URL の `#` に残し
#: （`#q=…&pair=…&who=…&st=…&sort=…&p=…`）、ブラウザのタブごとの記録（`sessionStorage`）にも
#: 書く。`#` の無い URL で開いたときだけ記録から戻す。古い形 `#<実験>/<版>/<タブ>` は戦略の
#: ページへ移す。
_LIST_SCRIPT = """(() => {
  const INDEX = JSON.parse(document.getElementById("index").textContent);
  const ROWS = INDEX.rows;
  const SIZE = INDEX.size;
  const STATES = INDEX.states;
  const PAIRS = INDEX.pairs;
  const STORE = "odyssey-results-conditions";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) =>
    ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  for (const row of ROWS) row.find = `${row.label} ${row.pair} ${row.id}`.toLowerCase();
  const blank = () => ({q: "", pair: "", who: "", st: [], sort: "new", p: 1});

  // `#` の条件を読む。知らない値は捨てる。条件が 1 つも無ければ null。
  function parse(text) {
    const c = blank();
    let any = false;
    for (const part of text.split("&")) {
      const at = part.indexOf("=");
      if (at < 0) continue;
      const key = part.slice(0, at);
      let value;
      try { value = decodeURIComponent(part.slice(at + 1).replace(/[+]/g, " ")); }
      catch (e) { continue; }
      if (key === "q" && value.trim()) { c.q = value; any = true; }
      else if (key === "pair" && PAIRS.includes(value)) { c.pair = value; any = true; }
      else if (key === "who" && (value === "ai" || value === "human")) {
        c.who = value; any = true;
      }
      else if (key === "st") {
        const picked = value.split(",");
        c.st = STATES.filter((s) => picked.includes(s));
        any = any || c.st.length > 0;
      }
      else if (key === "sort" && value === "name") { c.sort = value; any = true; }
      else if (key === "p" && /^[1-9][0-9]{0,5}$/.test(value)) { c.p = Number(value); any = true; }
    }
    return any ? c : null;
  }

  function encode(c) {
    const out = [];
    if (c.q) out.push("q=" + encodeURIComponent(c.q));
    if (c.pair) out.push("pair=" + c.pair);
    if (c.who) out.push("who=" + c.who);
    if (c.st.length) out.push("st=" + c.st.join(","));
    if (c.sort !== "new") out.push("sort=" + c.sort);
    if (c.p !== 1) out.push("p=" + c.p);
    return out.join("&");
  }

  function pick(c) {
    const order = c.sort === "name" ? INDEX.byName.map((i) => ROWS[i]) : ROWS;
    const needle = c.q.trim().toLowerCase();
    return order.filter((r) => (!needle || r.find.includes(needle)) &&
      (!c.pair || r.pair === c.pair) && (!c.who || r.who === c.who) &&
      (!c.st.length || c.st.includes(r.st)));
  }

  const rowHtml = (r) => `<tr><th scope="row"><a href="${esc(r.file)}">${esc(r.label)}</a>` +
    (r.dup ? `<small class="id">${esc(r.id)}</small>` : "") +
    `</th><td>${esc(r.pair || "–")}</td><td>${esc(r.whoLabel)}</td>` +
    `<td>${r.n === null ? "–" : r.n}</td><td><span class="st"><span class="dot ${esc(r.st)}">` +
    `</span>${esc(r.text)}</span></td><td>${esc(r.day)}</td></tr>`;

  let current = blank();

  function show(c) {
    const hit = pick(c);
    const pages = Math.max(1, Math.ceil(hit.length / SIZE));
    c.p = Math.min(Math.max(1, c.p), pages);
    current = c;
    const start = (c.p - 1) * SIZE;
    const page = hit.slice(start, start + SIZE);
    if ($("q").value !== c.q) $("q").value = c.q;
    $("pair").value = c.pair;
    $("who").value = c.who;
    $("sort").value = c.sort;
    for (const key of STATES) {
      $("st-" + key).setAttribute("aria-pressed", String(c.st.includes(key)));
    }
    $("range").textContent = hit.length
      ? `${start + 1}–${start + page.length} 件 / 全 ${hit.length} 件` : "0 件";
    $("rows").innerHTML = page.map(rowHtml).join("");
    $("list").hidden = page.length === 0;
    $("empty").hidden = page.length > 0;
    $("prev").disabled = c.p <= 1;
    $("next").disabled = c.p >= pages;
    $("pagetext").textContent = `${c.p} / ${pages} ページ`;
  }

  // 条件を表示し、URL の `#` と記録に書く。`push` が真ならブラウザの履歴に積む（「戻る」で戻る）。
  function go(c, push) {
    show(c);
    const text = encode(current);
    const url = text ? "#" + text : location.pathname + location.search;
    if ("#" + text !== location.hash || !text) {
      if (push) history.pushState(null, "", url); else history.replaceState(null, "", url);
    }
    try {
      if (text) sessionStorage.setItem(STORE, text); else sessionStorage.removeItem(STORE);
    } catch (e) { /* 記録できなくても表示は続ける */ }
  }

  // 古い形のリンク `#<実験>/<版>/<タブ>` は、その実験の戦略のページへ移す（仮置き 25）。
  function oldLink(raw) {
    const parts = raw.split("/");
    let name;
    try { name = decodeURIComponent(parts[0]); } catch (e) { return false; }
    const row = ROWS.find((r) => r.id === name);
    if (!row) return false;
    let target = row.file;
    if (/^[0-9]+$/.test(parts[1] || "")) {
      target += `#v${parts[1]}` + (/^[a-z]+$/.test(parts[2] || "") ? `/${parts[2]}` : "");
    }
    location.replace(target);
    return true;
  }

  function fromLocation(opening) {
    const raw = location.hash.slice(1);
    if (raw && !raw.includes("=") && oldLink(raw)) return;
    let c = raw.includes("=") ? parse(raw) : null;
    if (!raw && opening) {
      try {
        const saved = sessionStorage.getItem(STORE);
        if (saved) c = parse(saved);
      } catch (e) { c = null; }
    }
    go(c || blank(), false);
  }

  const change = (patch) => go(Object.assign({}, current, patch, {p: 1}), true);
  $("q").addEventListener("input", () =>
    go(Object.assign({}, current, {q: $("q").value, p: 1}), false));
  $("pair").addEventListener("change", () => change({pair: $("pair").value}));
  $("who").addEventListener("change", () => change({who: $("who").value}));
  $("sort").addEventListener("change", () => change({sort: $("sort").value}));
  for (const key of STATES) {
    $("st-" + key).addEventListener("click", () => {
      const on = current.st.includes(key);
      change({st: STATES.filter((s) => (s === key ? !on : current.st.includes(s)))});
    });
  }
  $("clear").addEventListener("click", () => {
    if (encode(current)) go(blank(), true);
  });
  $("prev").addEventListener("click", () =>
    go(Object.assign({}, current, {p: current.p - 1}), true));
  $("next").addEventListener("click", () =>
    go(Object.assign({}, current, {p: current.p + 1}), true));
  window.addEventListener("popstate", () => fromLocation(false));
  window.addEventListener("hashchange", () => fromLocation(false));
  fromLocation(true);
})();
"""

#: 規則の図の番号の丸の色（`tools.cards.figures` の紺。D41 §4.1）。戦略のページの中だけ、CSS で
#: 見本の青（`--accent`）に替える（D43 の仮置き 37。詳しい説明のページの図は変えない）。
FIGURE_MARK_COLOR = "#1d3557"

_STRATEGY_CSS = """
main { max-width: 1240px; margin: 0 auto; padding: 26px 32px 56px; min-width: 0; }
main h1 { margin: 0; font-size: 26px; line-height: 1.25; font-weight: 800;
  word-break: break-all; }
main h1 .ver { font-size: 17px; font-weight: 600; color: var(--muted); margin-left: 10px; }
main h1 .id { font-size: 13px; font-weight: 400; color: var(--muted); margin-left: 10px; }
.meta { display: flex; flex-wrap: wrap; gap: 6px 14px; align-items: center; margin: 8px 0 18px;
  font-size: 13px; color: var(--muted); }
.vers { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin: 0 0 18px;
  font-size: 14px; }
.vbtn { display: inline-flex; gap: 6px; align-items: center; padding: 8px 14px;
  border: 1px solid var(--line); border-radius: 999px; color: var(--text); text-decoration: none; }
.vbtn:hover { border-color: var(--accent); }
.vbtn.on { border-color: var(--text); background: var(--text); color: var(--bg);
  font-weight: 700; }
.tabs { display: flex; gap: 4px; border-bottom: 1px solid var(--line); margin-bottom: 22px; }
.tabs button { border: 0; background: none; color: var(--muted); font: inherit; font-size: 15px;
  font-weight: 700; padding: 10px 18px; min-height: 44px; cursor: pointer; }
.tabs button.active { color: var(--accent); box-shadow: inset 0 -3px var(--accent); }
.tabs button:disabled { opacity: .4; cursor: default; }
.badge { display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 12.5px;
  font-weight: 700; }
.badge.good { background: var(--good-soft); color: var(--good); }
.badge.bad { background: var(--bad-soft); color: var(--bad); }
.badge.warn { background: var(--warn-soft); color: var(--warn); }
.badge.none, .badge.run, .badge.wait { background: var(--none-soft); color: var(--muted); }
.badge.run { color: var(--text); }
.rule h2, .strategy-figs h2 { font-size: 16px; margin: 0 0 8px; font-weight: 800; }
.rule-text { margin: 0; max-width: 46em; }
.strategy-figs { margin-top: 26px; }
.strategy-figs .note { font-size: 13px; color: var(--muted); margin: 0 0 10px; }
.strategy-figs .rule-figs { grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; }
.strategy-figs .rule-fig { border: 1px solid var(--line); border-radius: 6px; padding: 14px; }
.strategy-figs .rule-fig figcaption { font-size: 14px; }
.strategy-figs .rule-fig-body { grid-template-columns: minmax(0, 1fr); gap: 8px; }
.strategy-figs .rule-steps { font-size: 13px; color: var(--muted); }
.strategy-figs .figure-reason { color: var(--muted); }
.strategy-figs .rule-fig.absent .absent-label { display: flex; height: 120px;
  align-items: center; justify-content: center; margin-bottom: 8px; background: var(--soft);
  border-radius: 4px; font-size: 14px; }
.strategy-figs .rule-fig.absent p { font-size: 13px; }
.strategy-figs .rule-steps li::before { background: var(--accent); }
.strategy-figs svg circle[fill="__FIGURE_MARK__"] { fill: var(--accent); }
@media (max-width: 1099px) { .strategy-figs .rule-figs { grid-template-columns: minmax(0, 1fr); } }
.fig-note { font-size: 13px; margin: 8px 0 0; }
.more-link { margin: 26px 0; display: flex; flex-wrap: wrap; gap: 8px 12px; align-items: center;
  font-size: 13px; }
.btn { display: inline-block; padding: 9px 16px; border: 1px solid var(--accent);
  border-radius: 6px; color: var(--accent); text-decoration: none; font-weight: 700;
  font-size: 14px; background: var(--panel); }
.btn:hover { background: var(--accent-soft); }
.btn.off { border-color: var(--line); color: var(--muted); font-weight: 400; }
.folds { display: flex; flex-direction: column; gap: 8px; }
.card { background: var(--panel); border: 1px solid var(--line); border-radius: 10px;
  padding: 16px 20px; margin-bottom: 16px; }
.card h3 { margin: 0 0 10px; font-size: 15px; }
.card h4 { margin: 16px 0 8px; font-size: 13.5px; }
.card.change { border-color: var(--accent); }
.hypothesis { font-size: 15px; margin: 0; }
h4.reason { margin: 12px 0 4px; font-size: 13.5px; }
p.reason { margin: 8px 0 0; }
.axis { background: var(--changed); padding: 0 6px; border-radius: 4px; font-weight: 600; }
.table-wrap { overflow-x: auto; margin: 8px 0; }
table { border-collapse: collapse; font-size: 13px; min-width: 50%; }
th, td { border: 1px solid var(--line); padding: 5px 9px; text-align: left; vertical-align: top; }
thead th { background: var(--code); position: sticky; top: 0; white-space: nowrap; }
tbody tr:nth-child(even) td { background: color-mix(in srgb, var(--code) 45%, transparent); }
td.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
table.kv th { background: var(--code); white-space: nowrap; width: 1%; }
table.conditions th.group { background: var(--code); white-space: nowrap; }
table.conditions td:nth-child(2), table.conditions td:first-child { white-space: nowrap; }
tr.changed td { background: var(--changed) !important; font-weight: 600; }
details.sec { background: var(--panel); border: 1px solid var(--line); border-radius: 6px;
  margin-bottom: 12px; }
.folds details.sec { margin-bottom: 0; }
details.sec > summary { cursor: pointer; padding: 12px 16px; font-weight: 700; font-size: 14px; }
details.sec > .body { padding: 0 16px 16px; }
details.sec h3 { font-size: 14.5px; margin: 18px 0 6px; padding-top: 10px;
  border-top: 1px dashed var(--line); }
details.sec h4, details.sec h5 { font-size: 13.5px; margin: 14px 0 6px; }
details.raw { margin-top: 12px; }
details.raw summary { cursor: pointer; color: var(--accent); }
details.how summary { color: var(--muted); }
details.more > summary .muted { font-weight: 400; font-size: 12.5px; }
pre { background: var(--code); padding: 12px; border-radius: 8px; overflow-x: auto; }
pre.diff span { display: block; } pre.diff .add { background: var(--add); }
pre.diff .del { background: var(--del); } pre.diff .hunk { color: var(--muted); }
.toc { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 16px; }
.toc a { font-size: 12.5px; padding: 3px 10px; border: 1px solid var(--line); border-radius: 999px;
  color: var(--text); text-decoration: none; background: var(--panel); }
.toc a:hover { border-color: var(--accent); color: var(--accent); }
.toolbar { display: flex; gap: 12px; align-items: center; margin-bottom: 16px; flex-wrap: wrap; }
.toolbar select, .toolbar button { font: inherit; padding: 4px 8px; border-radius: 6px;
  border: 1px solid var(--line); background: var(--panel); color: var(--text); }
.compare { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 12px; }
.compare > div { min-width: 0; }
.compare .colhead { font-weight: 700; margin-bottom: 4px; }
.empty { color: var(--muted); padding: 24px; text-align: center; }
@media (max-width: 800px) {
  main { padding: 16px; }
  .compare { grid-template-columns: 1fr; }
}
"""

_STRATEGY_PAGE = """<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__ — 戦略と結果</title>
<style>
__CSS__</style>
</head>
<body>
__TOP_BAR__
<main id="main"><noscript><p class="empty">このページはページの中のスクリプトで出します。\
ブラウザのスクリプトを有効にしてください。</p></noscript></main>
<script id="data" type="application/json">__DATA__</script>
<script>
__SCRIPT__</script>
__STALE__
</body>
</html>
"""

#: 戦略のページのスクリプト（D43 §5.4、仮置き 25）。版とタブは URL の `#v<版>/<タブ>` で指す
#: （既定は最新の版の「戦略」。最初に開くタブは「戦略」。D30-13 (a) を置き換え）。「結果」と
#: 「版の比較」の中身は今までの研究の画面のまま（D30 §13.3）。
_STRATEGY_SCRIPT = """(() => {
  const data = JSON.parse(document.getElementById("data").textContent);
  const main = document.getElementById("main");
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) =>
    ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const TABS = [["strategy", "戦略"], ["results", "結果"], ["diagnostics", "診断"],
    ["compare", "版の比較"]];
  const title = esc(data.label) + (data.dup ? `<small class="id">${esc(data.id)}</small>` : "");
  // 報告のある版だけ「結果」を開ける（D41 §5 の 1）。「診断」も同じ版だけ（D48 の前提の決定 4）。
  const hasResults = (ver) => ver.sections.length > 0;
  const hasDiagnostics = (ver) => hasResults(ver) && Boolean(ver.diagnostics);
  // 「版の比較」は、見ている版に報告があり、比べる相手の版があるときだけ（D43 §5.4.1 の 5）。
  const canCompare = (ver) => hasResults(ver) && data.versions.length > 1;

  // URL の `#v<版>/<タブ>` から版とタブを決める。開けないタブは「戦略」に替える。
  function pick(hash) {
    const matched = /^#v([0-9]+)(?:[/]([a-z]+))?$/.exec(hash || "");
    const versions = data.versions;
    const ver = (matched && versions.find((v) => String(v.version) === matched[1])) ||
      versions[versions.length - 1];
    let tab = matched && TABS.some(([key]) => key === matched[2]) ? matched[2] : "strategy";
    if ((tab === "results" && !hasResults(ver)) || (tab === "diagnostics" && !hasDiagnostics(ver))
      || (tab === "compare" && !canCompare(ver))) {
      tab = "strategy";
    }
    return {ver, tab};
  }

  const tabsHtml = (tab, enabled) => `<div class="tabs" role="tablist">${TABS.map(([key, label]) =>
    `<button type="button" role="tab" data-tab="${key}" class="${key === tab ? "active" : ""}"
      aria-selected="${key === tab}" ${enabled(key) ? "" : "disabled"}>${label}</button>`
  ).join("")}</div>`;

  function route() {
    if (!data.versions.length) { renderPending(); return; }
    const {ver, tab} = pick(location.hash);
    render(ver, tab);
  }

  // 版の無い待ち・進行中のカード: ルールと図だけ。「結果」「版の比較」は押せない（仮置き 23）。
  function renderPending() {
    const pending = data.pending || {head: "", strategy: ""};
    main.innerHTML = `<h1>${title}</h1><div class="meta">${pending.head}</div>` +
      tabsHtml("strategy", (key) => key === "strategy") +
      `<div id="pane">${pending.strategy}</div>`;
  }

  function render(ver, tab) {
    const buttons = data.versions.map((v) => v.version === ver.version
      ? `<span class="vbtn on" aria-current="true"><span class="dot ${esc(v.tone)}"></span>` +
        `版 ${v.version}</span>`
      : `<a class="vbtn" href="#v${v.version}/${tab}"><span class="dot ${esc(v.tone)}"></span>` +
        `版 ${v.version}</a>`).join("");
    main.innerHTML = `<h1>${title}<span class="ver">版 ${ver.version}</span></h1>` +
      `<div class="meta">${ver.head}</div>` +
      `<div class="vers"><span class="muted">版</span>${buttons}</div>` +
      tabsHtml(tab, (key) => key === "strategy" || (key === "results" && hasResults(ver)) ||
        (key === "diagnostics" && hasDiagnostics(ver)) || (key === "compare" && canCompare(ver))) +
      `<div id="pane"></div>`;
    for (const b of main.querySelectorAll(".tabs button")) {
      b.addEventListener("click", () => { location.hash = `#v${ver.version}/${b.dataset.tab}`; });
    }
    const pane = document.getElementById("pane");
    if (tab === "results") pane.innerHTML = resultsHtml(ver);
    else if (tab === "diagnostics") renderDiagnostics(pane, ver);
    else if (tab === "compare") renderCompare(pane, ver);
    else pane.innerHTML = ver.strategy;
    window.scrollTo(0, 0);
  }

  // 報告の節。`open` が真なら開いた形、偽なら閉じた形（D30-12 (a)）。
  function sectionsHtml(sections, offset, open) {
    return sections.map((s, k) => `<details class="sec" ${open ? "open" : ""}
      id="r-${offset + k}"><summary>${esc(s.title)}</summary>
      <div class="body">${s.html}</div></details>`).join("");
  }

  function resultsHtml(ver) {
    const toc = ver.sections.map((s, i) => `<a href="javascript:void(0)"
      data-target="r-${i}">${esc(s.title)}</a>`).join("");
    setTimeout(() => {
      for (const a of main.querySelectorAll(".toc a")) {
        a.addEventListener("click", () => {
          const el = document.getElementById(a.dataset.target);
          el.open = true; el.scrollIntoView({behavior: "smooth", block: "start"});
        });
      }
      const toggle = main.querySelector("#toggle-all");
      if (toggle) toggle.addEventListener("click", () => {
        const all = [...main.querySelectorAll("details.sec")];
        const open = !all.every((d) => d.open);
        all.forEach((d) => { d.open = open; });
      });
    });
    // 判定の要点（報告の最初の節。開く）→ ほかの節（閉じる）（D30-13 (a)・D30-12 (a)、
    // D30 の仮置き 44）。図は出さない（D41 §4.6）。
    if (!ver.sections.length) return "";
    const head = ver.sections.slice(0, data.openSections);
    const rest = ver.sections.slice(data.openSections);
    return `<div class="toolbar"><div class="toc">${toc}</div>
        <button id="toggle-all">すべて開く／閉じる</button></div>
      ${ver.reportPreamble ? `<div class="card">${ver.reportPreamble}</div>` : ""}
      ${sectionsHtml(head, 0, true)}${sectionsHtml(rest, head.length, false)}`;
  }

  // 「診断」のタブ（D48 §3.3）。中身は画面のツールが作った HTML。「表を開く」は、組の細かい表の
  // 閉じた折りたたみを開いて、その表の見出しへ移る（決定 D48-4）。その表がある組を標準の組・
  // 候補の組の順に探し、どちらの組にも表が無いときだけ、最初にある組の折りたたみへ移る。
  function renderDiagnostics(pane, ver) {
    pane.innerHTML = ver.diagnostics;
    pane.addEventListener("click", (event) => {
      const button = event.target.closest ? event.target.closest("[data-diag-open]") : null;
      if (!button) return;
      const found = ["standard", "candidate"]
        .map((group) => [document.getElementById(`diag-fold-${group}`),
          document.getElementById(`diag-${group}-${button.dataset.diagOpen}`)])
        .filter(([fold]) => fold);
      const [fold, table] = found.find(([, heading]) => heading) || found[0] || [];
      if (!fold) return;
      fold.open = true;
      (table || fold).scrollIntoView({behavior: "smooth", block: "start"});
    });
  }

  function renderCompare(pane, ver) {
    const versions = data.versions;
    const options = (selected) => versions.map((v) =>
      `<option value="${v.version}" ${v.version === selected ? "selected" : ""}>版 ${v.version}
       （${esc(v.verdict || v.statusLabel)}）</option>`).join("");
    const right = ver;
    const left = versions.find((v) => v.version === ver.previous) ||
      versions.find((v) => v.version !== ver.version);
    pane.innerHTML = `<div class="toolbar">
      左 <select id="cmp-left">${options(left.version)}</select>
      右 <select id="cmp-right">${options(right.version)}</select></div>
      <div id="cmp-body"></div>`;
    const choose = (id) => {
      const value = pane.querySelector(id).value;
      return versions.find((v) => String(v.version) === value);
    };
    const draw = () => {
      const a = choose("#cmp-left");
      const b = choose("#cmp-right");
      const titles = [...new Set([...a.sections, ...b.sections].map((s) => s.title))];
      const cell = (v, t) => {
        const s = v.sections.find((x) => x.title === t);
        if (s) return s.html;
        return `<p class="muted">${v.sections.length ? "この節は無い" : esc(v.statusLabel)}</p>`;
      };
      const pair = (one, two) => `<div class="body compare">
          <div><div class="colhead">版 ${a.version}</div>${one}</div>
          <div><div class="colhead">版 ${b.version}</div>${two}</div></div>`;
      let change = "";
      if (b.previous === a.version) change = b.change;
      else if (a.previous === b.version) change = a.change;
      pane.querySelector("#cmp-body").innerHTML = change +
        `<details class="sec" open><summary>判定</summary>${pair(a.badge, b.badge)}</details>` +
        titles.map((t) => `<details class="sec" open><summary>${esc(t)}</summary>
          ${pair(cell(a, t), cell(b, t))}</details>`).join("");
      // 「版の比較」は変えない（D30 の仮置き 42）: 「戦略」で閉じた戦略宣言の差分を、ここでは開く。
      for (const d of pane.querySelectorAll("details.strategy-diff")) d.open = true;
    };
    pane.querySelector("#cmp-left").addEventListener("change", draw);
    pane.querySelector("#cmp-right").addEventListener("change", draw);
    draw();
  }

  window.addEventListener("hashchange", route);
  route();
})();
"""


if __name__ == "__main__":
    raise SystemExit(main())
