"""確認ページの中身のデータ（JSON）を検査し、決まった形の 1 枚の HTML に組み立てる（D51 第6節）。

使い方（worktree のルートディレクトリから）:

    uv run python .claude/skills/decision-page/scripts/decision_page.py --check <データ.json>
    uv run python .claude/skills/decision-page/scripts/decision_page.py <データ.json> <出力.html>
    uv run python .claude/skills/decision-page/scripts/decision_page.py \
        --blind <下書き.json> <評価のフォルダ> [--search | --no-search] [--answers <記録.md> ...]
    uv run python .claude/skills/decision-page/scripts/decision_page.py \
        --merge <下書き.json> <評価のフォルダ> <データ.json> \
        [--codex-skipped <理由>] [--codex-skipped-item <短い名前>=<理由> ...]
    uv run python .claude/skills/decision-page/scripts/decision_page.py \
        --scan <Codex に送るフォルダ>

- 検査に 1 件でも落ちたらページを作らず、落ちた点をすべて並べて終了コード 1 で終わる。
  型の違う値（配列・物・数など）が入っていても例外で止まらず、検査に落ちた点として並べる。
- 出力先に既にファイルがあれば上書きせず、終了コード 1 で終わる。
- 標準ライブラリだけを使う。`odyssey_fx` を import しない（D51 第6.2節）。
- 見た目は `assets/page.css`、動きは `assets/page.js`・`assets/hot.js` を読み込んで HTML に
  埋め込む。出力は外のファイルを読み込まない 1 つの HTML。
- データの欄の名前・型・必須・取りうる値の正本は D51 第5節。検査の一覧は D51 第6.1節。
- `--blind`・`--merge`・`--scan` は評価担当（書いた本人とは別の Claude）と Codex の段のツール
  （D51 第6.2節・第20.5節・第20.7節・第20.8節）。
- 版 4 のデータ・`--search`／`--no-search`・版 4 の合わせ方の正本は D66 第5節。版 1〜3 の
  振る舞いと HTML は、版 4 を足しても変えない（版 4 だけの見た目は `assets/page_v4.css`）。
"""

from __future__ import annotations

import argparse
import copy
import html
import json
import math
import random
import re
import shutil
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

SKILL_DIR: Final = Path(__file__).resolve().parent.parent
ASSETS_DIR: Final = SKILL_DIR / "assets"

FORMAT_VERSIONS: Final = (1, 2, 3, 4)
FORMAT_V2: Final = 2
FORMAT_V3: Final = 3
FORMAT_V4: Final = 4  # D66 第5.2節
EVAL_V1: Final = 1  # 版 2 の下書きに求める評価の答えの版（第20.6節）
EVAL_V2: Final = 2  # 版 3 の下書きに求める評価の答えの版（第21.5節）
EVAL_V3: Final = 3  # 版 4 の下書きに求める評価の答えの版（D66 第5.3節）
# 下書きの版ごとの、依頼の文のひな形（`--blind` の知らせで案内する）。
EVAL_TASKS: Final = {
    FORMAT_V2: "eval_task_v1.md",
    FORMAT_V3: "eval_task_v2.md",
    FORMAT_V4: "eval_task.md",
}
AXES_ALWAYS: Final = ("設計との整合", "実装コスト", "あるべき姿", "戻しやすさ")
AXES_WHEN_DIFFERENT: Final = ("研究結果とデータの信頼", "運用への影響")
MARKS: Final = frozenset({"◎", "○", "△", "×", ""})
FIGURE_KINDS: Final = ("flow", "pair", "mini", "bars")
PAIR_INNER_KINDS: Final = ("flow", "mini", "bars")
BLOCK_KINDS: Final = ("band", "card", "row", "choice", "table", "title", "gap")
# 色の役 → SVG の class（page.css の .thumb の規則）。
TONES: Final = {"write": "a", "fixed": "l", "warn": "w", "muted": "m"}
OPTION_KEYS: Final = ("A", "B", "C", "D")
STEP_TEXT_MAX: Final = 30
BLOCK_REPEAT_MAX: Final = 20  # 縮図の同じ形を並べる数の上限（実装の仮置き 16）。
SEARCH_MAX: Final = 600  # Artifact の検索用の説明は 600 字未満（D51 第5.2節）。

# 欄の一覧（D51 第5節）。ここに無い欄の名前は「知らない欄」として止める（第6.1節の 18）。
TOP_FIELDS: Final = frozenset(
    {
        "format_version",
        "page",
        "conclusion",
        "ask",
        "overview",
        "context",
        "heavy_groups",
        "light",
        "next",
        "notes",
    }
)
PAGE_FIELDS: Final = frozenset(
    {"name", "title", "lead", "search", "current_label", "other_label", "comment_label"}
)
# 版 4 で足す最上位と page の欄（D66 第5.2節）。版 1〜3 に書けば「知らない欄」。
TOP_FIELDS_V4: Final = TOP_FIELDS | frozenset({"applied", "withdrawn"})
PAGE_FIELDS_V4: Final = PAGE_FIELDS | frozenset({"stage", "count", "over_reason", "reverted"})
STAGE_START: Final = "start"
STAGE_MERGE: Final = "merge"
STAGE_MIDWAY: Final = "midway"
# ページに出す、いつの確認か（方針 §6.2）。
STAGES: Final = {
    STAGE_START: "始める前",
    STAGE_MERGE: "merge の前",
    STAGE_MIDWAY: "途中で止まって問う",
}
COUNT_LIMIT: Final = 2  # 確認は通して原則 2 回まで（方針 §6.2）。超えたら over_reason が要る。
COUNT_MAX: Final = 99  # 桁の多すぎる数で組み立てが止まるのを防ぐ上限（D66 の実装の仮決定）。
CONTEXT_FIELDS: Final = frozenset({"title", "lead", "tiles", "figures", "table", "list"})
TILE_FIELDS: Final = frozenset({"num", "cap"})
TABLE_FIELDS: Final = frozenset({"head", "rows"})
GROUP_FIELDS: Final = frozenset({"title", "lead", "items"})
HEAVY_FIELDS: Final = frozenset(
    {"short", "title", "now", "example", "weight", "options", "compare", "reason", "figure"}
)
HEAVY_REQUIRED_TEXT: Final = ("short", "title", "now", "example", "reason", "weight")
# 版 2 の重い項目に足す欄（D51 第5.4節の v0.3 の表）。版 1 に書けば「知らない欄」（第6.1節の 31）。
HEAVY_FIELDS_V2: Final = HEAVY_FIELDS | frozenset(
    {"rec_by", "writer_rec", "writer_view", "against", "critical", "codex"}
)
# 版 3 の重い項目に足す欄（D51 第5.4節の v0.4.3・v0.6 の表）。版 1・版 2 に書けば「知らない欄」
# （第6.1節の 34・41）。v0.4 案の review・dissent はどの版でも知らない欄（35）。
HEAVY_FIELDS_V3: Final = HEAVY_FIELDS_V2 | frozenset({"eval_view", "eval_findings", "unevaluated"})
HEAVY_FIELDS_V4: Final = HEAVY_FIELDS_V3 | frozenset({"conditions"})
# 必ず問う 6 つの条件の短い名前（ページの札）。正本は `docs/pr_review_policy.md` §6.1 の表。
CONDITIONS: Final = {
    1: "後で戻せない",
    2: "承認済みの決定か設計の土台を変える",
    3: "研究の数値・合否・封印の扱いが変わる",
    4: "再現性・監査・安全上の制約が弱くなる",
    5: "今ある操作の権限を広げる",
    6: "作り直しに半日より長くかかる",
}
# 既定の基準の名前。正本は `docs/pr_review_policy.md` §6.3 の表（テストが表と突き合わせる）。
STANDARDS: Final = {
    1: "文書の直し方",
    2: "読めない・確かめられないとき（本線）",
    3: "補助が作れないとき",
    4: "値を出さない",
    5: "やり直し",
    6: "テストと検査",
    7: "前例に合わせる",
    8: "運用の数",
}
REC_BY: Final = ("evaluator", "writer")
# 評価を受けていない理由（第5.4節。仮置き 64・67・76・77）。
NOT_CALLED: Final = "not_called"
RAISED: Final = "raised"
ADDED: Final = "added"  # 版 4: 抜けた問いから足した項目（D66 第5.2節）
UNEVALUATED: Final = (NOT_CALLED, RAISED)
UNEVALUATED_V4: Final = (RAISED, ADDED)
CODEX_FIELDS: Final = frozenset({"rec", "view", "skipped"})
SENTENCE_MAX: Final = 120  # writer_view・against は 1 文で 120 字以内（第6.1節の 29）。
EVAL_VIEW_MAX: Final = 200  # eval_view は 1〜2 文で 200 字以内（第6.1節の 33。第21.4節）。
CODEX_VIEW_MAX: Final = 200
CODEX_SKIPPED_MAX: Final = 40
OPTION_FIELDS: Final = frozenset({"key", "label", "sub", "rec", "current"})
COMPARE_FIELDS: Final = frozenset({"axis", "cells"})
CELL_FIELDS: Final = frozenset({"mark", "text"})
LIGHT_FIELDS: Final = frozenset({"lead", "items"})
LIGHT_ITEM_FIELDS: Final = frozenset({"key", "title", "note"})
# 版 4 の仮決定（軽い項目）と、既定の基準を当てた点の欄（D66 第5.2節）。
LIGHT_ITEM_FIELDS_V4: Final = LIGHT_ITEM_FIELDS | frozenset({"alts", "mark", "view", "reviewed"})
SPLIT: Final = "split"
DOUBT: Final = "doubt"
LIGHT_MARKS: Final = (SPLIT, DOUBT)
APPLIED_FIELDS: Final = frozenset({"items"})
APPLIED_ITEM_FIELDS: Final = frozenset({"standard", "title"})
# 評価担当に条件に当たるとされ、変えるのをやめて承認済みの決まりのままに戻した仮決定。
WITHDRAWN_FIELDS: Final = frozenset({"items"})
WITHDRAWN_ITEM_FIELDS: Final = frozenset({"title", "note"})
NOTES_FIELDS: Final = frozenset({"sources", "unverified"})
FIGURE_FIELDS: Final = {
    "flow": frozenset({"kind", "caption", "steps"}),
    "pair": frozenset({"kind", "caption", "before", "after"}),
    "mini": frozenset({"kind", "caption", "items"}),
    "bars": frozenset({"kind", "caption", "rows"}),
}
STEP_FIELDS: Final = frozenset({"text", "who", "now", "sub", "pins"})
PANEL_FIELDS: Final = frozenset({"title", "figure"})
MINI_ITEM_FIELDS: Final = frozenset({"caption", "blocks"})
BLOCK_FIELDS: Final = frozenset({"t", "n", "tone", "frame", "stripe"})
BAR_FIELDS: Final = frozenset({"label", "value", "show"})

HEAVY_PIN: Final = re.compile(r"[1-9][0-9]*")
LIGHT_KEY: Final = re.compile(r"[a-z]{1,2}")
LIGHT_KEY_MAX: Final = 26 + 26 * 26  # a〜z の後に aa〜zz（D51 第5.7節）。


# ---------- 検査 ----------


def _show(value: object) -> str:
    """落ちた点の文に入れる値の写し。長い値は切り、桁の多すぎる整数でも例外にしない。"""
    try:
        text = repr(value)
    except ValueError:
        return "（桁の多すぎる数）"
    return text if len(text) <= 60 else text[:57] + "..."


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def condition_numbers_ok(value: object) -> bool:
    """条件の番号の並びか（方針 §6.1 の 1〜6 の整数で、重なりが無い。空の並びも通す）。"""
    return (
        isinstance(value, list)
        and all(_is_int(n) and n in CONDITIONS for n in value)
        and len(set(value)) == len(value)
    )


class _Checker:
    """データを上から順に検査し、落ちた点を `errors` にためる。"""

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.heavy_count = 0
        self.light_keys: set[str] = set()
        self.v2 = False  # 版 2 か版 3（版 2 の検査 27〜30 を当てる。32）
        self.v3 = False  # 版 3 か版 4（版 3 の検査を当てる）
        self.v4 = False
        self.stage: str | None = None  # 版 4 の page.stage（読めたときだけ）
        self.reverted = False  # 版 4 の page.reverted（方針 §6.6 の「すぐ戻す条件」）
        self.unevaluated: set[str] = set()  # ページに出た unevaluated の値（検査 40）

    def add(self, message: str) -> None:
        self.errors.append(message)

    # --- 型の小さな補助関数 ---

    def obj(self, value: object, where: str) -> dict[str, Any] | None:
        if isinstance(value, dict):
            return value
        self.add(f"{where}: 物（{{...}}）で書く")
        return None

    def unknown(self, obj: dict[str, Any], allowed: frozenset[str], where: str) -> None:
        for key in sorted(set(obj) - allowed):
            self.add(f"{where}: 知らない欄 {_show(key)}（使える欄: {'・'.join(sorted(allowed))}）")

    def text(self, obj: dict[str, Any], key: str, where: str, *, required: bool) -> str | None:
        if key not in obj:
            if required:
                self.add(f"{where}: {key} が無い")
            return None
        value = obj[key]
        if not isinstance(value, str):
            self.add(f"{where}: {key} は文で書く")
            return None
        if required and not value.strip():
            self.add(f"{where}: {key} が空")
            return None
        return value

    def flag(self, obj: dict[str, Any], key: str, where: str) -> bool:
        if key not in obj:
            return False
        value = obj[key]
        if not isinstance(value, bool):
            self.add(f"{where}: {key} は true か false で書く")
            return False
        return value

    def items(self, obj: dict[str, Any], key: str, where: str, *, required: bool) -> list[Any]:
        if key not in obj:
            if required:
                self.add(f"{where}: {key} が無い")
            return []
        value = obj[key]
        if not isinstance(value, list):
            self.add(f"{where}: {key} は並び（[...]）で書く")
            return []
        return value

    def texts(self, obj: dict[str, Any], key: str, where: str, *, required: bool) -> list[str]:
        out: list[str] = []
        for i, value in enumerate(self.items(obj, key, where, required=required), 1):
            if isinstance(value, str) and value.strip():
                out.append(value)
            else:
                self.add(f"{where}: {key} の {i} 番目は空でない文で書く")
        return out

    # --- 図 ---

    def figure(self, value: object, where: str, *, top: bool = True) -> None:
        fig = self.obj(value, where)
        if fig is None:
            return
        kind = fig.get("kind")
        if kind not in FIGURE_KINDS:
            self.add(
                f"{where}: 図の種類（kind）は {' / '.join(FIGURE_KINDS)} のどれか"
                f"（今は {_show(kind)}）"
            )
            return
        self.unknown(fig, FIGURE_FIELDS[kind], where)
        # 上の段の図は説明（caption）が要る。前と後の図の中の図には要らない（D51 第5.8節）。
        self.text(fig, "caption", where, required=top)
        if kind == "flow":
            self._flow(fig, where)
        elif kind == "pair":
            self._pair(fig, where)
        elif kind == "mini":
            self._mini(fig, where)
        else:
            self._bars(fig, where)

    def _flow(self, fig: dict[str, Any], where: str) -> None:
        steps = self.items(fig, "steps", where, required=True)
        if not 2 <= len(steps) <= 7:
            self.add(f"{where}: 流れの図は 2〜7 歩（今は {len(steps)} 歩）")
        for i, raw in enumerate(steps, 1):
            step_where = f"{where} の {i} 歩目"
            step = self.obj(raw, step_where)
            if step is None:
                continue
            self.unknown(step, STEP_FIELDS, step_where)
            text = self.text(step, "text", step_where, required=True)
            if text is not None and len(text) > STEP_TEXT_MAX:
                self.add(f"{step_where}: 文が {STEP_TEXT_MAX} 字を超える（今は {len(text)} 字）")
            if "who" in step and step["who"] != "human":
                self.add(f'{step_where}: who は "human" だけを書ける（今は {_show(step["who"])}）')
            self.flag(step, "now", step_where)
            self.text(step, "sub", step_where, required=False)
            for pin in self.items(step, "pins", step_where, required=False):
                self._pin(pin, step_where)

    def _pin(self, pin: object, where: str) -> None:
        if isinstance(pin, str) and HEAVY_PIN.fullmatch(pin):
            # 桁の多すぎる文を int() に渡すと ValueError になるので、桁の数で先に落とす。
            if len(pin) > 6 or int(pin) > self.heavy_count:
                self.add(
                    f"{where}: 番号札 {_show(pin)} の重い項目が無い（{self.heavy_count} 件まで）"
                )
            return
        if isinstance(pin, str) and LIGHT_KEY.fullmatch(pin):
            if pin not in self.light_keys:
                self.add(f"{where}: 番号札 {pin} の軽い項目が無い")
            return
        self.add(
            f"{where}: 番号札は重い項目の番号（1, 2, …）か軽い項目の記号（a, b, …, aa, …）"
            f"（今は {_show(pin)}）"
        )

    def _pair(self, fig: dict[str, Any], where: str) -> None:
        for side in ("before", "after"):
            side_where = f"{where} の {side}"
            if side not in fig:
                self.add(f"{where}: 前と後の図の {side} に title と figure が要る")
                continue
            panel = self.obj(fig[side], side_where)
            if panel is None:
                continue
            self.unknown(panel, PANEL_FIELDS, side_where)
            self.text(panel, "title", side_where, required=True)
            if "figure" not in panel:
                self.add(f"{side_where}: figure が無い")
                continue
            inner = panel["figure"]
            if isinstance(inner, dict) and inner.get("kind") == "pair":
                self.add(f"{side_where}: 前と後の図の中に、前と後の図は入れられない")
                continue
            if isinstance(inner, dict) and inner.get("kind") not in PAIR_INNER_KINDS:
                self.add(f"{side_where}: 中の図の種類は flow / mini / bars のどれか")
                continue
            self.figure(inner, f"{side_where} の図", top=False)

    def _mini(self, fig: dict[str, Any], where: str) -> None:
        items = self.items(fig, "items", where, required=True)
        if not 1 <= len(items) <= 4:
            self.add(f"{where}: 縮図は 1〜4 枚（今は {len(items)} 枚）")
        for i, raw in enumerate(items, 1):
            item_where = f"{where} の縮図 {i}"
            item = self.obj(raw, item_where)
            if item is None:
                continue
            self.unknown(item, MINI_ITEM_FIELDS, item_where)
            self.text(item, "caption", item_where, required=True)
            blocks = self.items(item, "blocks", item_where, required=True)
            if "blocks" in item and not blocks:
                self.add(f"{item_where}: blocks が空")
            for j, raw_block in enumerate(blocks, 1):
                self._block(raw_block, f"{item_where} の形 {j}")

    def _block(self, raw: object, where: str) -> None:
        block = self.obj(raw, where)
        if block is None:
            return
        self.unknown(block, BLOCK_FIELDS, where)
        kind = block.get("t")
        if kind not in BLOCK_KINDS:
            self.add(f"{where}: t は {' / '.join(BLOCK_KINDS)} のどれか（今は {_show(kind)}）")
        if "n" in block:
            n = block["n"]
            # 上限 20 は D51 第5.8節・第6.1節の 22（実装の仮置き 16）。
            # 大きな n で組み立てが終わらなくなるのを防ぐ。
            if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= BLOCK_REPEAT_MAX:
                self.add(f"{where}: n は 1〜{BLOCK_REPEAT_MAX} の整数（今は {_show(n)}）")
        for key in ("tone", "stripe"):
            # 型を先に見る。配列や物を辞書の所属の検査に渡すと TypeError で止まる。
            if key in block and not (isinstance(block[key], str) and block[key] in TONES):
                self.add(
                    f"{where}: {key} は {' / '.join(TONES)} のどれか（今は {_show(block[key])}）"
                )
        for key in ("frame", "stripe"):
            if key in block and kind != "card":
                self.add(f"{where}: {key} は card の形にだけ書ける")
        self.flag(block, "frame", where)

    def _bars(self, fig: dict[str, Any], where: str) -> None:
        rows = self.items(fig, "rows", where, required=True)
        if not 1 <= len(rows) <= 6:
            self.add(f"{where}: 帯の図は 1〜6 行（今は {len(rows)} 行）")
        for i, raw in enumerate(rows, 1):
            row_where = f"{where} の {i} 行目"
            row = self.obj(raw, row_where)
            if row is None:
                continue
            self.unknown(row, BAR_FIELDS, row_where)
            self.text(row, "label", row_where, required=True)
            value = row.get("value")
            # 整数は float に直さずに比べる（とても大きな整数で OverflowError にしない）。
            if (
                isinstance(value, bool)
                or not isinstance(value, int | float)
                or (isinstance(value, float) and not math.isfinite(value))
                or not 0 <= value <= 100
            ):
                self.add(f"{row_where}: 帯の値（value）は 0〜100 の数（今は {_show(value)}）")
            self.text(row, "show", row_where, required=False)

    # --- ページの各部 ---

    def page(self, data: dict[str, Any]) -> None:
        if "page" not in data:
            self.add("page が無い")
            return
        page = self.obj(data["page"], "page")
        if page is None:
            return
        self.unknown(page, PAGE_FIELDS_V4 if self.v4 else PAGE_FIELDS, "page")
        for key in ("name", "title", "lead", "search"):
            self.text(page, key, "page", required=True)
        search = page.get("search")
        if isinstance(search, str) and len(search) >= SEARCH_MAX:
            self.add(f"page: search は {SEARCH_MAX} 字未満（今は {len(search)} 字）")
        for key in ("current_label", "other_label", "comment_label"):
            self.text(page, key, "page", required=False)
        if self.v4:
            self._round(page)

    def _round(self, page: dict[str, Any]) -> None:
        """版 4 の、いつの・何回目の確認か（D66 第5.2節の stage・count・over_reason・reverted）。"""
        self.reverted = self.flag(page, "reverted", "page")
        stage = self.text(page, "stage", "page", required=True)
        if stage is not None and stage not in STAGES:
            self.add(f"page: stage は {' / '.join(STAGES)} のどれか（今は {_show(stage)}）")
        elif stage is not None:
            self.stage = stage
        count = page.get("count")
        count_ok = _is_int(count) and isinstance(count, int) and 1 <= count <= COUNT_MAX
        if "count" not in page:
            self.add("page: count が無い（この PR の何回目の確認か）")
        elif not count_ok:
            self.add(f"page: count は 1〜{COUNT_MAX} の整数（今は {_show(count)}）")
        over = self.stage == STAGE_MIDWAY or (
            count_ok and isinstance(count, int) and count > COUNT_LIMIT
        )
        when = f"stage が {STAGE_MIDWAY} か、count が {COUNT_LIMIT + 1} 以上のとき"
        if over and "over_reason" not in page:
            self.add(f"page: over_reason が無い（{when}要る）")
        if not over and "over_reason" in page and self.stage is not None and count_ok:
            self.add(f"page: over_reason は {when}だけ書く")
        self.text(page, "over_reason", "page", required="over_reason" in page)
        self._sentence(page, "over_reason", "page", SENTENCE_MAX)

    def context(self, data: dict[str, Any]) -> None:
        for i, raw in enumerate(self.items(data, "context", "最上位", required=False), 1):
            where = f"背景の節 {i}"
            section = self.obj(raw, where)
            if section is None:
                continue
            self.unknown(section, CONTEXT_FIELDS, where)
            self.text(section, "title", where, required=True)
            self.text(section, "lead", where, required=False)
            for j, raw_tile in enumerate(self.items(section, "tiles", where, required=False), 1):
                tile_where = f"{where} の札 {j}"
                tile = self.obj(raw_tile, tile_where)
                if tile is not None:
                    self.unknown(tile, TILE_FIELDS, tile_where)
                    self.text(tile, "num", tile_where, required=True)
                    self.text(tile, "cap", tile_where, required=True)
            for j, fig in enumerate(self.items(section, "figures", where, required=False), 1):
                self.figure(fig, f"{where} の図 {j}")
            if "table" in section:
                self._context_table(section["table"], f"{where} の表")
            self.texts(section, "list", where, required=False)

    def _context_table(self, raw: object, where: str) -> None:
        table = self.obj(raw, where)
        if table is None:
            return
        self.unknown(table, TABLE_FIELDS, where)
        head = self.texts(table, "head", where, required=True)
        if "head" in table and not head:
            self.add(f"{where}: head が空")
        for i, row in enumerate(self.items(table, "rows", where, required=True), 1):
            if not isinstance(row, list) or not all(isinstance(c, str) for c in row):
                self.add(f"{where}: {i} 行目は文の並びで書く")
                continue
            if len(row) != len(head):
                self.add(
                    f"{where}: {i} 行目の列の数（{len(row)}）が head の数（{len(head)}）と違う"
                )

    def heavy(self, data: dict[str, Any]) -> None:
        number = 0
        for raw_group in self.items(data, "heavy_groups", "最上位", required=False):
            group = self.obj(raw_group, "重い項目のまとまり")
            if group is None:
                continue
            title = group.get("title")
            group_where = f"まとまり「{title}」" if isinstance(title, str) else "重い項目のまとまり"
            self.unknown(group, GROUP_FIELDS, group_where)
            self.text(group, "title", group_where, required=True)
            self.text(group, "lead", group_where, required=False)
            items = self.items(group, "items", group_where, required=True)
            if not 1 <= len(items) <= 5:
                self.add(
                    f"{group_where}: 1 つのまとまりの重い項目は 1〜5 件（今は {len(items)} 件）"
                )
            for raw_item in items:
                number += 1
                self._heavy_item(raw_item, f"重い項目 {number}")

    def _heavy_item(self, raw: object, where: str) -> None:
        item = self.obj(raw, where)
        if item is None:
            return
        allowed = HEAVY_FIELDS_V3 if self.v3 else HEAVY_FIELDS_V2 if self.v2 else HEAVY_FIELDS
        self.unknown(item, HEAVY_FIELDS_V4 if self.v4 else allowed, where)
        if self.v4:
            self._conditions(item, where)
        for key in HEAVY_REQUIRED_TEXT:
            self.text(item, key, where, required=True)
        options = self.items(item, "options", where, required=True)
        if not 2 <= len(options) <= 4:
            self.add(f"{where}: 選択肢は 2〜4 個（今は {len(options)} 個）")
        keys: list[object] = []
        rec_keys: list[object] = []
        rec = 0
        current = 0
        for i, raw_option in enumerate(options, 1):
            option_where = f"{where} の選択肢 {i}"
            option = self.obj(raw_option, option_where)
            if option is None:
                continue
            self.unknown(option, OPTION_FIELDS, option_where)
            option_key = option.get("key")
            keys.append(option_key)
            if option_key not in OPTION_KEYS:
                self.add(
                    f"{option_where}: key は A / B / C / D のどれか（今は {_show(option_key)}）"
                )
            self.text(option, "label", option_where, required=True)
            self.text(option, "sub", option_where, required=True)
            if self.flag(option, "rec", option_where):
                rec += 1
                rec_keys.append(option_key)
            current += self.flag(option, "current", option_where)
        hashable = [k for k in keys if isinstance(k, str)]
        if len(set(hashable)) != len(hashable):
            self.add(f"{where}: 選択肢の記号が重なっている")
        if rec != 1:
            self.add(f"{where}: 推奨（rec）はちょうど 1 つ（今は {rec} つ）")
        if current > 1:
            self.add(f"{where}: 今の状態（current）は 1 つまで（今は {current} つ）")
        self._compare(item, where, len(options))
        if "figure" in item:
            self.figure(item["figure"], f"{where} の図")
        if self.v2:
            rec_key = rec_keys[0] if rec == 1 and isinstance(rec_keys[0], str) else None
            self._v2_fields(item, where, [k for k in hashable if k in OPTION_KEYS], rec_key)

    def _conditions(self, item: dict[str, Any], where: str) -> None:
        """版 4 の、当たる条件の番号（D66 第5.2節）。"""
        if "conditions" not in item:
            self.add(f"{where}: conditions が無い（当たる条件の番号。方針 §6.1）")
            return
        value = item["conditions"]
        if self.reverted and value == []:
            # すぐ戻す条件が働いている間は、条件に当たらない物も個別に問う（方針 §6.6）。
            return
        if not condition_numbers_ok(value) or not value or value != sorted(value):
            self.add(
                f"{where}: conditions は当たる条件の番号（1〜{len(CONDITIONS)} の整数）を、"
                f"1 件以上・重なり無し・小さい順に並べる（今は {_show(value)}）"
            )

    def _sentence(
        self, obj: dict[str, Any], key: str, where: str, limit: int, *, sentences: int = 1
    ) -> None:
        """sentences 文まで（句点「。」は sentences 個まで、句点があるなら末尾も句点）で
        limit 字以内か（D51 第6.1節の 29・33。第21.4節の数え方）。"""
        value = obj.get(key)
        if not isinstance(value, str) or not value.strip():
            return
        for problem in sentence_problems(value, limit, sentences):
            self.add(f"{where}: {key} は {problem}")

    def _v2_fields(
        self, item: dict[str, Any], where: str, keys: list[str], rec_key: str | None
    ) -> None:
        """版 2 の欄の検査（D51 第6.1節の 27〜30）。"""
        rec_by: str | None = None
        if "rec_by" not in item:
            self.add(f"{where}: rec_by が無い（版 2 の重い項目に要る）")
        elif not isinstance(item["rec_by"], str) or item["rec_by"] not in REC_BY:
            self.add(
                f"{where}: rec_by は evaluator / writer のどれか（今は {_show(item['rec_by'])}）"
            )
        else:
            rec_by = item["rec_by"]
        critical = self.flag(item, "critical", where)
        writer_rec = self.text(item, "writer_rec", where, required=False)
        if writer_rec is not None and writer_rec not in keys:
            self.add(f"{where}: writer_rec は選択肢の記号のどれか（今は {_show(writer_rec)}）")
        if rec_by == "evaluator":
            if "writer_rec" not in item:
                self.add(f"{where}: writer_rec が無い（rec_by が evaluator のとき要る）")
            if writer_rec in keys and rec_key is not None:
                if writer_rec != rec_key and "writer_view" not in item:
                    self.add(
                        f"{where}: writer_view が無い（案を書いた人の推奨 {writer_rec} が"
                        f"推奨 {rec_key} と違うとき要る）"
                    )
                if writer_rec == rec_key and "writer_view" in item:
                    self.add(
                        f"{where}: writer_view は、案を書いた人の推奨が推奨と同じときは書かない"
                    )
            if "against" not in item:
                self.add(f"{where}: against が無い（rec_by が evaluator のとき要る）")
        elif rec_by == "writer":
            if "writer_rec" in item:
                self.add(f"{where}: writer_rec は rec_by が writer のときは書かない")
            if "writer_view" not in item:
                self.add(f"{where}: writer_view が無い（rec_by が writer のとき要る）")
        for key in ("writer_view", "against"):
            # 書いたときは空白だけの文も止める（必須かどうかは上で見た）。
            self.text(item, key, where, required=key in item)
            self._sentence(item, key, where, SENTENCE_MAX)
        self._codex(item, where, keys, wanted=critical and rec_by == "evaluator", rec_by=rec_by)
        if self.v3:
            same = None
            if rec_by == "evaluator" and writer_rec in keys and rec_key is not None:
                same = writer_rec == rec_key
            self._v3_fields(item, where, rec_by, same=same, critical=critical)

    def _v3_fields(
        self,
        item: dict[str, Any],
        where: str,
        rec_by: str | None,
        *,
        same: bool | None,
        critical: bool,
    ) -> None:
        """版 3 の欄の検査（D51 第6.1節の 33・37〜39。40 は run の終わり）。

        same は、rec_by が evaluator で、案を書いた人の推奨と推奨の記号が同じか（割れない項目か）。
        記号が読めないときは None（ほかの検査で落ちているので、有無の決まりは当てない）。
        """
        # 33. eval_view は割れない項目だけにあり、そのときは必ずある。1〜2 文、200 字以内。
        if "eval_view" in item:
            if rec_by == "writer" or same is False:
                self.add(
                    f"{where}: eval_view は rec_by が evaluator で、案を書いた人の推奨が推奨と"
                    "同じ項目だけに書く"
                )
            self.text(item, "eval_view", where, required=True)
            self._sentence(item, "eval_view", where, EVAL_VIEW_MAX, sentences=2)
        elif same is True:
            self.add(
                f"{where}: eval_view が無い（rec_by が evaluator で、案を書いた人の推奨が推奨と"
                "同じとき要る）"
            )
        # 37. eval_findings は rec_by が evaluator の項目だけ。1 件以上の、空白だけでない文の並び。
        if "eval_findings" in item:
            if rec_by == "writer":
                self.add(f"{where}: eval_findings は rec_by が evaluator の項目だけに書く")
            findings = self.items(item, "eval_findings", where, required=True)
            if isinstance(item["eval_findings"], list) and not findings:
                self.add(f"{where}: eval_findings は 1 件以上で書く（指摘が無ければ欄を書かない）")
            for i, finding in enumerate(findings, 1):
                if not (isinstance(finding, str) and finding.strip()):
                    self.add(f"{where}: eval_findings の {i} 番目は空でない文で書く")
        # 38. unevaluated は rec_by が writer の項目だけ。値は not_called か raised
        # （版 4 では raised か added。D66 第5.2節）。
        reasons = UNEVALUATED_V4 if self.v4 else UNEVALUATED
        if "unevaluated" in item:
            value = item["unevaluated"]
            if rec_by == "evaluator":
                self.add(f"{where}: unevaluated は rec_by が writer の項目だけに書く")
            if not (isinstance(value, str) and value in reasons):
                self.add(
                    f"{where}: unevaluated は {' / '.join(reasons)} のどれか（今は {_show(value)}）"
                )
            else:
                self.unevaluated.add(value)
                # 39. 呼ばないページの項目に特に重要の印は付けない
                # （印があれば呼ぶ。仮置き 63 = B）。
                if value == NOT_CALLED and critical:
                    self.add(
                        f"{where}: unevaluated が not_called の項目は critical を真にしない"
                        "（特に重要の印があれば評価担当を呼ぶ）"
                    )

    def _codex(
        self, item: dict[str, Any], where: str, keys: list[str], *, wanted: bool, rec_by: str | None
    ) -> None:
        if "codex" not in item:
            if wanted:
                self.add(f"{where}: codex が無い（critical が真で rec_by が evaluator のとき要る）")
            return
        if not wanted and rec_by is not None:
            self.add(f"{where}: codex は critical が真で rec_by が evaluator のときだけ書く")
        codex_where = f"{where} の codex"
        codex = self.obj(item["codex"], codex_where)
        if codex is None:
            return
        self.unknown(codex, CODEX_FIELDS, codex_where)
        has_skip = "skipped" in codex
        has_eval = "rec" in codex or "view" in codex
        if has_skip and has_eval:
            self.add(f"{codex_where}: rec・view と skipped は一緒に書かない")
            return
        if has_skip:
            skipped = self.text(codex, "skipped", codex_where, required=True)
            if skipped is not None and len(skipped) > CODEX_SKIPPED_MAX:
                self.add(
                    f"{codex_where}: skipped は {CODEX_SKIPPED_MAX} 字以内"
                    f"（今は {len(skipped)} 字）"
                )
            return
        if not has_eval:
            self.add(f"{codex_where}: {{rec, view}} か {{skipped}} のどちらかで書く")
            return
        rec = self.text(codex, "rec", codex_where, required=True)
        if rec is not None and rec not in keys:
            self.add(f"{codex_where}: rec は選択肢の記号のどれか（今は {_show(rec)}）")
        view = self.text(codex, "view", codex_where, required=True)
        if view is not None and len(view) > CODEX_VIEW_MAX:
            self.add(f"{codex_where}: view は {CODEX_VIEW_MAX} 字以内（今は {len(view)} 字）")

    def _compare(self, item: dict[str, Any], where: str, option_count: int) -> None:
        rows = self.items(item, "compare", where, required=True)
        axes: list[object] = []
        for i, raw_row in enumerate(rows, 1):
            row = self.obj(raw_row, f"{where} の比較表 {i} 行目")
            if row is None:
                axes.append(None)
                continue
            axis = row.get("axis")
            axes.append(axis)
            row_where = f"{where} の比較表「{axis}」" if isinstance(axis, str) else where
            self.unknown(row, COMPARE_FIELDS, row_where)
            if not isinstance(axis, str):
                self.add(f"{where}: 比較表の {i} 行目に axis（観点の名前）が無い")
            cells = self.items(row, "cells", row_where, required=True)
            if len(cells) != option_count:
                self.add(f"{row_where}: 欄の数（{len(cells)}）が選択肢の数（{option_count}）と違う")
            for j, raw_cell in enumerate(cells, 1):
                cell_where = f"{row_where} の {j} 番目の欄"
                cell = self.obj(raw_cell, cell_where)
                if cell is None:
                    continue
                self.unknown(cell, CELL_FIELDS, cell_where)
                mark = self.text(cell, "mark", cell_where, required=False)
                text = self.text(cell, "text", cell_where, required=False)
                if mark is not None and mark not in MARKS:
                    self.add(f"{cell_where}: 印は ◎ ○ △ × のどれか、または空（今は {_show(mark)}）")
                if not mark and not (text and text.strip()):
                    self.add(f"{cell_where}: 印も文も無い")
        head = axes[: len(AXES_ALWAYS)]
        if head != list(AXES_ALWAYS):
            self.add(f"{where}: 比較表の先頭 4 行は {'・'.join(AXES_ALWAYS)} の順")
        extras = axes[len(AXES_ALWAYS) :]
        for extra in extras:
            if extra not in AXES_WHEN_DIFFERENT:
                self.add(
                    f"{where}: 足せる行は {'・'.join(AXES_WHEN_DIFFERENT)} だけ"
                    f"（今は {_show(extra)}）"
                )
        named = [e for e in extras if isinstance(e, str)]
        if len(set(named)) != len(named):
            self.add(f"{where}: 比較表の足す行が重なっている")

    def light(self, data: dict[str, Any]) -> list[Any]:
        if "light" not in data:
            return []
        light = self.obj(data["light"], "軽い確認")
        if light is None:
            return []
        self.unknown(light, LIGHT_FIELDS, "軽い確認")
        self.text(light, "lead", "軽い確認", required=False)
        items = self.items(light, "items", "軽い確認", required=True)
        allowed = LIGHT_ITEM_FIELDS_V4 if self.v4 else LIGHT_ITEM_FIELDS
        seen: list[str] = []
        for i, raw in enumerate(items, 1):
            where = f"軽い項目 {i}"
            item = self.obj(raw, where)
            if item is None:
                continue
            key = item.get("key")
            if isinstance(key, str):
                where = f"軽い項目 {key}"
            self.unknown(item, allowed, where)
            expected = light_key_for(i)
            if not isinstance(key, str) or not LIGHT_KEY.fullmatch(key):
                self.add(
                    f"{where}: key は英小文字 1〜2 字（a, b, …, aa, ab, …）（今は {_show(key)}）"
                )
            else:
                seen.append(key)
                if expected is not None and key != expected:
                    self.add(f"{where}: key は並びの順の記号にする（{i} 件目は {_show(expected)}）")
            if expected is None:
                self.add(f"{where}: 軽い項目は {LIGHT_KEY_MAX} 件まで（記号が足りない）")
            self.text(item, "title", where, required=True)
            self.text(item, "note", where, required=True)
            if self.v4:
                self._provisional(item, where)
        if len(set(seen)) != len(seen):
            self.add("軽い項目の記号が重なっている")
        if self.v4:
            self._light_order(items)
        return items

    def _provisional(self, item: dict[str, Any], where: str) -> None:
        """版 4 の仮決定の欄（D66 第5.2節の alts・mark・view・reviewed）。"""
        alts = self.texts(item, "alts", where, required=True)
        if item.get("alts") == [] and not alts:
            self.add(f"{where}: alts（ほかの案）は 1 件以上")
        mark = item.get("mark")
        if "mark" in item and not (isinstance(mark, str) and mark in LIGHT_MARKS):
            self.add(f"{where}: mark は {' / '.join(LIGHT_MARKS)} のどれか（今は {_show(mark)}）")
        if mark == SPLIT and "view" not in item:
            self.add(f"{where}: view が無い（mark が {SPLIT} のとき要る。評価担当の理由）")
        if mark != SPLIT and "view" in item:
            self.add(f"{where}: view は mark が {SPLIT} のときだけ書く")
        self.text(item, "view", where, required="view" in item)
        self._sentence(item, "view", where, EVAL_VIEW_MAX, sentences=2)
        self.flag(item, "reviewed", where)

    def _light_order(self, items: list[Any]) -> None:
        """版 4: 題が重ならないことと、印のある仮決定が先に並んでいること（D66 第5.2節）。"""
        objects = [item for item in items if isinstance(item, dict)]
        titles = [item["title"] for item in objects if isinstance(item.get("title"), str)]
        for title in sorted({t for t in titles if titles.count(t) > 1}):
            self.add(
                f"軽い項目の題 {_show(title)} が重なっている（評価の前と後を題で突き合わせる）"
            )
        marked = ["mark" in item for item in objects]
        if marked != sorted(marked, reverse=True):
            self.add("印（mark）のある軽い項目を、印の無い項目より前に並べる")

    def applied(self, data: dict[str, Any]) -> None:
        """版 4 の、既定の基準を当てた点（D66 第5.2節）。"""
        if "applied" not in data:
            return
        applied = self.obj(data["applied"], "applied")
        if applied is None:
            return
        self.unknown(applied, APPLIED_FIELDS, "applied")
        items = self.items(applied, "items", "applied", required=True)
        if applied.get("items") == []:
            self.add("applied: items は 1 件以上（当てた点が無ければ applied を書かない）")
        for i, raw in enumerate(items, 1):
            where = f"既定の基準を当てた点 {i}"
            item = self.obj(raw, where)
            if item is None:
                continue
            self.unknown(item, APPLIED_ITEM_FIELDS, where)
            standard = item.get("standard")
            if not (_is_int(standard) and standard in STANDARDS):
                self.add(
                    f"{where}: standard は既定の基準の番号（方針 §6.3 の 1〜{len(STANDARDS)}。"
                    f"今は {_show(standard)}）"
                )
            self.text(item, "title", where, required=True)

    def withdrawn(self, data: dict[str, Any], light_items: list[Any]) -> None:
        """版 4 の、取りやめて承認済みの決まりのままに戻した仮決定（D66 第5.2節）。"""
        if "withdrawn" not in data:
            return
        withdrawn = self.obj(data["withdrawn"], "withdrawn")
        if withdrawn is None:
            return
        self.unknown(withdrawn, WITHDRAWN_FIELDS, "withdrawn")
        items = self.items(withdrawn, "items", "withdrawn", required=True)
        if withdrawn.get("items") == []:
            self.add("withdrawn: items は 1 件以上（取りやめた物が無ければ withdrawn を書かない）")
        seen = [i.get("title") for i in light_items if isinstance(i, dict)]
        for i, raw in enumerate(items, 1):
            where = f"取りやめた仮決定 {i}"
            item = self.obj(raw, where)
            if item is None:
                continue
            self.unknown(item, WITHDRAWN_ITEM_FIELDS, where)
            title = self.text(item, "title", where, required=True)
            self.text(item, "note", where, required=True)
            if title is not None and title in seen:
                self.add(f"{where}: 題 {_show(title)} が仮決定にも残っているか、重なっている")
            seen.append(title)

    def notes(self, data: dict[str, Any]) -> None:
        if "notes" not in data:
            return
        notes = self.obj(data["notes"], "notes")
        if notes is None:
            return
        self.unknown(notes, NOTES_FIELDS, "notes")
        self.texts(notes, "sources", "notes", required=False)
        self.texts(notes, "unverified", "notes", required=False)

    def run(self, raw: object) -> list[str]:
        data = self.obj(raw, "最上位")
        if data is None:
            return self.errors
        version = data.get("format_version")
        # 比べ方は版 1 だけの頃のまま（等しいかで見る。`1.0`・`2.0` も通る。実装の仮置き）。
        valid = not isinstance(version, bool) and any(version == v for v in FORMAT_VERSIONS)
        self.v4 = valid and version == FORMAT_V4
        self.unknown(data, TOP_FIELDS_V4 if self.v4 else TOP_FIELDS, "最上位")
        if not valid:
            self.add(
                f"format_version は {'・'.join(map(str, FORMAT_VERSIONS))} のどれか"
                f"（今は {_show(version)}）"
            )
        # 版 3 には版 2 の検査 27〜30 を、版 4 には版 3 の検査を、そのまま当てる
        # （第6.1節の 32・36、D66 第5.2節）。
        self.v3 = valid and (version == FORMAT_V3 or self.v4)
        self.v2 = valid and (version == FORMAT_V2 or self.v3)
        # 番号札の検査のために、重い項目の数と軽い項目の記号を先に数える。
        self.heavy_count = _count_heavy(data)
        self.light_keys = _light_keys(data)
        self.page(data)
        conclusion = self.texts(data, "conclusion", "最上位", required=True)
        raw_conclusion = data.get("conclusion")
        count = len(raw_conclusion) if isinstance(raw_conclusion, list) else len(conclusion)
        if not 1 <= count <= 3:
            self.add(f"結論（conclusion）は 1〜3 行（今は {count} 行）")
        if "ask" not in data:
            self.add("やること（ask）が無い")
        else:
            self.text(data, "ask", "最上位", required=True)
        overview = self.items(data, "overview", "最上位", required=False)
        if not overview:
            self.add("全体の図（overview）が 1 枚も無い")
        for i, fig in enumerate(overview, 1):
            self.figure(fig, f"全体の図 {i}")
        self.context(data)
        self.heavy(data)
        if set(UNEVALUATED) <= self.unevaluated:
            # 40. 上げる項目は評価担当を呼んだページにしか出ない（第5.4節）。
            self.add("unevaluated の not_called と raised を 1 ページに一緒に書かない")
        light_items = self.light(data)
        if self.heavy_count == 0 and not light_items:
            self.add("決める項目が 1 件も無い（重い項目と軽い項目を合わせて 1 件以上が要る）")
        if self.stage in (STAGE_START, STAGE_MIDWAY) and self.heavy_count == 0:
            self.add(
                f"stage が {self.stage} のページには、個別に問う項目（重い項目）が 1 件以上要る"
                "（無ければ merge の前の確認だけにする。方針 §6.2）"
            )
        if self.v4:
            self.applied(data)
            self.withdrawn(data, light_items)
        if "next" in data:
            self.figure(data["next"], "この後の進め方の図")
        self.notes(data)
        return self.errors


def sentence_problems(value: str, limit: int, sentences: int) -> list[str]:
    """文の数と字数の決まりに合わない点（D51 第6.1節の 29・33。第21.4節）。

    句点「。」は sentences 個まで、句点があるなら末尾も句点。字数は Python の len。
    """
    problems: list[str] = []
    if len(value) > limit:
        problems.append(f"{limit} 字以内（今は {len(value)} 字）")
    periods = value.count("。")
    if periods > sentences or (periods >= 1 and not value.rstrip().endswith("。")):
        if sentences == 1:
            problems.append("1 文で書く（句点「。」は末尾の 1 つまで）")
        else:
            problems.append(
                f"1〜{sentences} 文で書く（句点「。」は {sentences} つまで、"
                "句点があるなら末尾も句点）"
            )
    return problems


def _count_heavy(data: dict[str, Any]) -> int:
    groups = data.get("heavy_groups")
    if not isinstance(groups, list):
        return 0
    return sum(
        len(g["items"]) for g in groups if isinstance(g, dict) and isinstance(g.get("items"), list)
    )


def _light_keys(data: dict[str, Any]) -> set[str]:
    light = data.get("light")
    if not isinstance(light, dict) or not isinstance(light.get("items"), list):
        return set()
    return {
        it["key"]
        for it in light["items"]
        if isinstance(it, dict) and isinstance(it.get("key"), str)
    }


def light_key_for(position: int) -> str | None:
    """軽い項目の position 件目（1 から）の記号。a〜z、続けて aa・ab…（D51 第5.7節）。"""
    index = position - 1
    if 0 <= index < 26:
        return chr(ord("a") + index)
    index -= 26
    if 0 <= index < 26 * 26:
        return chr(ord("a") + index // 26) + chr(ord("a") + index % 26)
    return None


def check(data: object) -> list[str]:
    """データを検査し、落ちた点の文の並びを返す。空なら合格。"""
    return _Checker().run(data)


# ---------- 図 ----------


@dataclass(frozen=True)
class _Words:
    """ページに出る、項目の種類の呼び名。版 1〜3 と版 4 で違う（方針 第6節の呼び名）。"""

    heavy: str  # 選び終えた数の文（page.js の __HEAVY__）
    light: str  # 返信する文の行と、選び終えた数の文（page.js の __LIGHT__）
    heavy_pin: str
    light_pin: str
    weight: str
    heavy_lead: str
    light_lead: str


COMPARE_MARKS: Final = "比較表の印は ◎ 良い、○ 問題なし、△ 弱い、× 合わない。"
WORDS: Final = _Words(
    heavy="重い",
    light="軽い確認",
    heavy_pin="重い項目の番号",
    light_pin="軽い項目の記号",
    weight="重い理由",
    heavy_lead="重い項目は、何も選んでいない状態で始めています。" + COMPARE_MARKS,
    light_lead="変えたいものだけ「変える」に印を付けてください。印が無ければ、このまま進めます。",
)
WORDS_V4: Final = _Words(
    heavy="個別に問う",
    light="仮決定",
    heavy_pin="個別に問う項目の番号",
    light_pin="仮決定の記号",
    weight="問う理由",
    heavy_lead="個別に問う項目は、何も選んでいない状態で始めています。" + COMPARE_MARKS,
    light_lead=(
        "変えたいものだけ「変える」に印を付けてください。"
        "印が無いものはこのまま進め、「merge してよい」の答えで確定します。"
    ),
)


def esc(text: object) -> str:
    return html.escape(str(text), quote=True)


CODE_SPAN: Final = re.compile(r"`([^`]+)`")


LINK: Final = re.compile(r"\[([^\]]+)\]\((https://[^)\s]+)\)")


def _bold(text: str) -> str:
    return re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", esc(text))


def _marks(text: str) -> str:
    """コードの外の文の印を読む。リンクを先に切り出し、URL の中を太字と読まない。"""
    parts: list[str] = []
    last = 0
    for match in LINK.finditer(text):
        parts.append(_bold(text[last : match.start()]))
        parts.append(f'<a href="{esc(match.group(2))}">{_bold(match.group(1))}</a>')
        last = match.end()
    parts.append(_bold(text[last:]))
    return "".join(parts)


def inline(text: object) -> str:
    """本文の中で使える印は 3 つだけ: `コード`、**太字**、[文](https://...)。ほかはエスケープする。

    コードの中は印として読まない（`tests/**` の `**` を太字にしない）。
    """
    source = str(text)
    parts: list[str] = []
    last = 0
    for match in CODE_SPAN.finditer(source):
        parts.append(_marks(source[last : match.start()]))
        parts.append(f"<code>{esc(match.group(1))}</code>")
        last = match.end()
    parts.append(_marks(source[last:]))
    return "".join(parts)


class _Counter:
    def __init__(self) -> None:
        self.n = 0

    def take(self) -> int:
        self.n += 1
        return self.n


def _render_pins(pins: Sequence[str]) -> str:
    if not pins:
        return ""
    links = []
    for pin in pins:
        if pin.isdigit():
            links.append(f'<a href="#q{esc(pin)}">{esc(pin)}</a>')
        else:
            links.append(f'<a class="lt" href="#light">{esc(pin)}</a>')
    return '<span class="pins">' + "".join(links) + "</span>"


def _render_flow(fig: dict[str, Any]) -> str:
    parts = []
    for step in fig["steps"]:
        classes = []
        if step.get("who") == "human":
            classes.append("who-h")
        if step.get("now"):
            classes.append("now")
        cls = f' class="{" ".join(classes)}"' if classes else ""
        sub = f"<small>{inline(step['sub'])}</small>" if step.get("sub") else ""
        pins = _render_pins(step.get("pins", []))
        parts.append(f"<li{cls}>{inline(step['text'])}{pins}{sub}</li>")
    return '<ol class="steps">' + "".join(parts) + "</ol>"


def _render_mini_svg(item: dict[str, Any]) -> str:
    y = 8
    shapes: list[str] = []
    for block in item["blocks"]:
        tone = TONES.get(block.get("tone", "fixed"), "l")
        for _ in range(block.get("n", 1)):
            kind = block.get("t")
            if kind == "band":
                shapes.append(
                    f'<rect class="{tone}" x="8" y="{y}" width="104" height="18" rx="3"/>'
                )
                y += 26
            elif kind == "card":
                if block.get("frame"):
                    shapes.append(f'<rect class="l" x="8" y="{y}" width="104" height="24" rx="2"/>')
                else:
                    stripe = TONES.get(block.get("stripe", "warn"), "w")
                    shapes.append(f'<rect class="{stripe}" x="8" y="{y}" width="4" height="22"/>')
                shapes.append(
                    f'<rect class="{tone}" x="18" y="{y + 4}" width="60" height="5" rx="2"/>'
                )
                shapes.append(
                    f'<rect class="{tone}" x="18" y="{y + 14}" width="84" height="4" rx="2"/>'
                )
                y += 30
            elif kind == "row":
                shapes.append(f'<rect class="{tone}" x="8" y="{y}" width="104" height="4" rx="2"/>')
                y += 8
            elif kind == "choice":
                dot = "a" if block.get("tone") == "write" else "s"
                shapes.append(f'<circle class="{dot}" cx="15" cy="{y + 3}" r="4"/>')
                shapes.append(f'<rect class="{tone}" x="26" y="{y}" width="74" height="6" rx="2"/>')
                y += 18
            elif kind == "table":
                shapes.append(f'<rect class="w" x="8" y="{y}" width="8" height="8" rx="2"/>')
                shapes.append(
                    f'<rect class="{tone}" x="22" y="{y + 1}" width="40" height="6" rx="2"/>'
                )
                shapes.append(
                    f'<rect class="{tone}" x="68" y="{y + 1}" width="44" height="6" rx="2"/>'
                )
                y += 16
            elif kind == "title":
                shapes.append(f'<rect class="{tone}" x="8" y="{y}" width="64" height="6" rx="2"/>')
                y += 16
            elif kind == "gap":
                y += 6
    return (
        f'<div class="thumb"><svg viewBox="0 0 120 {y + 2}" role="img" '
        f'aria-label="{esc(item["caption"])}">'
        + "".join(shapes)
        + f"</svg><span>{inline(item['caption'])}</span></div>"
    )


def _render_mini(fig: dict[str, Any]) -> str:
    thumbs = "".join(_render_mini_svg(it) for it in fig["items"])
    return f'<div class="thumbs top">{thumbs}</div>'


def _render_bars(fig: dict[str, Any]) -> str:
    rows_data = fig["rows"]
    label = esc("、".join(f"{r['label']} {r.get('show', '')}".strip() for r in rows_data))
    if all("show" in r for r in rows_data):
        rows = "".join(
            f'<div class="bar"><span>{inline(r["label"])}</span><span class="track">'
            f'<span class="fill" style="width:{float(r["value"]):g}%"></span></span>'
            f'<span class="n">{esc(r["show"])}</span></div>'
            for r in rows_data
        )
        return f'<div class="bars" role="img" aria-label="{label}">{rows}</div>'
    rows = "".join(
        f'<span>{inline(r["label"])}</span><span class="strip">'
        f'<i style="width:{float(r["value"]):g}%"></i></span>'
        for r in rows_data
    )
    return f'<div class="sess" role="img" aria-label="{label}">{rows}</div>'


def _render_inner(fig: dict[str, Any]) -> str:
    kind = fig["kind"]
    if kind == "flow":
        return _render_flow(fig)
    if kind == "mini":
        return _render_mini(fig)
    return _render_bars(fig)


def _has_human(fig: dict[str, Any]) -> bool:
    if fig["kind"] == "flow":
        return any(s.get("who") == "human" for s in fig["steps"])
    if fig["kind"] == "pair":
        return _has_human(fig["before"]["figure"]) or _has_human(fig["after"]["figure"])
    return False


def _pin_kinds(fig: dict[str, Any]) -> set[str]:
    if fig["kind"] == "flow":
        pins = [p for s in fig["steps"] for p in s.get("pins", [])]
        return {"heavy" if p.isdigit() else "light" for p in pins}
    if fig["kind"] == "pair":
        return _pin_kinds(fig["before"]["figure"]) | _pin_kinds(fig["after"]["figure"])
    return set()


def _render_figure(fig: dict[str, Any], counter: _Counter, other: str, words: _Words) -> str:
    if fig["kind"] == "pair":
        before = fig["before"]
        after = fig["after"]
        body = (
            '<div class="pair">'
            f'<div class="panel"><span class="tag">{inline(before["title"])}</span>'
            f"{_render_inner(before['figure'])}</div>"
            f'<div class="panel to"><span class="tag">{inline(after["title"])}</span>'
            f"{_render_inner(after['figure'])}</div>"
            "</div>"
        )
    else:
        body = _render_inner(fig)
    legend = []
    if _has_human(fig):
        legend.append('<span><span class="sw h"></span>あなたの番</span>')
        legend.append(f'<span><span class="sw"></span>{esc(other)}</span>')
    kinds = _pin_kinds(fig)
    if "heavy" in kinds:
        legend.append(f'<span><span class="pn">1</span>{esc(words.heavy_pin)}</span>')
    if "light" in kinds:
        legend.append(f'<span><span class="pn lt">a</span>{esc(words.light_pin)}</span>')
    legend_html = f'<div class="legend">{"".join(legend)}</div>' if legend else ""
    caption = f"<figcaption>図 {counter.take()}. {inline(fig['caption'])}</figcaption>"
    return f"<figure>{body}{legend_html}{caption}</figure>"


# ---------- 項目 ----------


JUDGED_BY: Final = {
    "evaluator": "推奨を決めたのは: 別の Claude（評価担当）",
    "writer": "推奨を決めたのは: 案を書いた Claude（評価担当は動かなかった）",
}


def _render_judges(item: dict[str, Any], rec_key: str) -> str:
    """版 2 の重い項目の、推奨の理由の後ろに出す物（D51 第20.9節の表）。版 1 では空。"""
    rec_by = item.get("rec_by")
    if rec_by not in JUDGED_BY:
        return ""
    parts: list[str] = []
    if item.get("against"):
        parts.append(f'<p class="against"><b>一番強い反対意見:</b> {inline(item["against"])}</p>')
    lines = [f'<span class="by">{esc(JUDGED_BY[rec_by])}</span>']
    if rec_by == "evaluator":
        writer_rec = str(item["writer_rec"])
        if writer_rec == rec_key:
            lines.append(f"<span>案を書いた人の推奨も {esc(writer_rec)}</span>")
        else:
            lines.append(_writer_opinion(item, writer_rec))
    lines += _codex_lines(item, rec_key)
    parts.append(f'<div class="judges">{"".join(lines)}</div>')
    return "".join(parts)


def _writer_opinion(item: dict[str, Any], writer_rec: str) -> str:
    return (
        f"<span><b>作業者の意見（案を書いた人の推奨は {esc(writer_rec)}）:</b> "
        f"{inline(item['writer_view'])}</span>"
    )


def _codex_lines(item: dict[str, Any], rec_key: str) -> list[str]:
    """Codex の行（第20.9節。版 2・版 3 で同じ）。"""
    codex = item.get("codex")
    if isinstance(codex, dict) and "skipped" in codex:
        return [f'<span class="muted">Codex は未評価（{inline(codex["skipped"])}）</span>']
    if isinstance(codex, dict):
        codex_rec = str(codex["rec"])
        if codex_rec == rec_key:
            return [f"<span>Codex の推奨も {esc(codex_rec)}。{inline(codex['view'])}</span>"]
        return [
            f"<span><b>Codex の意見（推奨は {esc(codex_rec)}）:</b> {inline(codex['view'])}</span>"
        ]
    return []


# 版 3 の札と注の字句（D51 第21.6節。第20.18節・第20.26節の案の文と、仮置き 79 の C の説明）。
AGREED: Final = "推奨は、案を書いた Claude と評価担当（別の Claude）で同じ"
UNEVALUATED_BY: Final = {
    NOT_CALLED: (
        "推奨を決めたのは: 案を書いた Claude（評価担当は呼んでいない。重い項目が 2 件以下のページ）"
    ),
    RAISED: (
        "評価担当が軽い項目から上げた。"
        "推奨は案を書いた Claude（評価担当は上げた後の形を見ていない）"
    ),
}
# 版 4 の札（D66 第5.2節の raised・added）。
UNEVALUATED_BY_V4: Final = {
    RAISED: (
        "評価担当が仮決定から上げた。推奨は案を書いた Claude（評価担当は上げた後の形を見ていない）"
    ),
    ADDED: (
        "評価担当が挙げた、抜けていた問い。"
        "推奨は案を書いた Claude（評価担当は項目にした後の形を見ていない）"
    ),
}
RAISED_CRITICAL: Final = (
    "特に重要（設計の根本を変える項目）。"
    "評価担当に見せたいときは、この項目のコメントに書いてください"
)
AUTHORED_NOTE: Final = "比較表と推奨の理由は案を書いた Claude が書いた"


def _agreed(item: dict[str, Any], rec_key: str) -> bool:
    """版 3 の割れない項目か（評価担当が推奨を決め、案を書いた人の推奨と同じ）。"""
    return item.get("rec_by") == "evaluator" and str(item.get("writer_rec")) == rec_key


def _render_findings(item: dict[str, Any]) -> str:
    """評価担当の指摘を一字も変えずに 1 件 1 行で全部出す（仮置き 68・81・82 = A）。"""
    findings = item.get("eval_findings")
    if not findings:
        return ""
    rows = "".join(f"<li>{inline(f)}</li>" for f in findings)
    return f'<div class="findings"><b>評価担当の指摘:</b><ul>{rows}</ul></div>'


def _render_judges_v3(
    item: dict[str, Any], rec_key: str, unevaluated_by: dict[str, str] = UNEVALUATED_BY
) -> str:
    """版 3・版 4 の重い項目の、推奨の理由の後ろに出す物（D51 第21.6節の表）。"""
    rec_by = item.get("rec_by")
    unevaluated = item.get("unevaluated")
    if rec_by == "writer" and unevaluated in unevaluated_by:
        # 評価を受けていない項目は札だけ（反対意見・評価担当の理由・指摘の行は出ない）。
        lines = [f'<span class="by unseen">{esc(unevaluated_by[unevaluated])}</span>']
        if unevaluated in UNEVALUATED_V4 and item.get("critical"):
            lines.append(f'<span class="by crit">{esc(RAISED_CRITICAL)}</span>')
        return f'<div class="judges">{"".join(lines)}</div>'
    if rec_by != "evaluator":
        # 評価担当が動かなかった項目は今のまま（第21.6節の表の最後の行）。
        return _render_judges(item, rec_key)
    parts: list[str] = []
    agreed = _agreed(item, rec_key)
    if agreed:
        parts.append(f'<p class="evalview"><b>評価担当の理由:</b> {inline(item["eval_view"])}</p>')
    parts.append(f'<p class="against"><b>一番強い反対意見:</b> {inline(item["against"])}</p>')
    parts.append(_render_findings(item))
    if agreed:
        lines = [f'<span class="by agree">{esc(AGREED)}</span>']
    else:
        lines = [
            f'<span class="by">{esc(JUDGED_BY["evaluator"])}</span>',
            _writer_opinion(item, str(item["writer_rec"])),
        ]
    lines += _codex_lines(item, rec_key)
    parts.append(f'<div class="judges">{"".join(lines)}</div>')
    return "".join(parts)


def _render_heavy(
    item: dict[str, Any],
    number: int,
    counter: _Counter,
    other: str,
    current_label: str,
    words: _Words,
    *,
    v3: bool = False,
    v4: bool = False,
) -> str:
    qid = f"q{number}"
    options = item["options"]
    rec = next(o for o in options if o.get("rec"))
    current = next((o for o in options if o.get("current")), None)
    opts = []
    for o in options:
        pills = ""
        if o.get("rec"):
            pills += ' <span class="pill rec">推奨</span>'
            if current is not None and not o.get("current"):
                pills += f' <span class="pill chg">{esc(current_label)}から変える</span>'
        if o.get("current"):
            pills += f' <span class="pill cur">{esc(current_label)}</span>'
        oid = f"{qid}-{esc(o['key']).lower()}"
        opts.append(
            f'<label class="opt"><input type="radio" name="{qid}" id="{oid}" '
            f'value="{esc(o["key"])}" data-label="{esc(o["label"])}">'
            f'<span class="txt"><span><b>{esc(o["key"])}. {inline(o["label"])}</b>{pills}</span>'
            f'<span class="sub">{inline(o["sub"])}</span></span></label>'
        )
    head = "".join(
        f'<th class="rec">{esc(o["key"])}（推奨）</th>' if o is rec else f"<th>{esc(o['key'])}</th>"
        for o in options
    )
    rows = []
    for row in item["compare"]:
        cells = []
        for o, cell in zip(options, row["cells"], strict=True):
            mark = f'<span class="mk">{esc(cell["mark"])}</span>' if cell.get("mark") else ""
            cls = ' class="rec"' if o is rec else ""
            cells.append(f"<td{cls}>{mark}{inline(cell.get('text', ''))}</td>")
        rows.append(f"<tr><th>{esc(row['axis'])}</th>{''.join(cells)}</tr>")
    figure = _render_figure(item["figure"], counter, other, words) if item.get("figure") else ""
    rec_key = str(rec["key"])
    if v3:
        # 割れない項目は、比較表と推奨の理由が書いた人の物であることを注で示す（第21.6節）。
        note = f'<p class="authored">{esc(AUTHORED_NOTE)}</p>' if _agreed(item, rec_key) else ""
        judges = _render_judges_v3(item, rec_key, UNEVALUATED_BY_V4 if v4 else UNEVALUATED_BY)
    else:
        note = ""
        judges = _render_judges(item, rec_key)
    conditions = _render_conditions(item) if v4 else ""
    return (
        f'<article class="card" id="{qid}">'
        f'<header><span class="no">{number}</span><h3>{inline(item["title"])}</h3>'
        '<span class="pill state"></span></header>'
        f"{conditions}"
        '<dl class="kv">'
        f"<dt>今の状態</dt><dd>{inline(item['now'])}</dd>"
        f"<dt>具体例</dt><dd>{inline(item['example'])}</dd>"
        f"<dt>{esc(words.weight)}</dt><dd>{inline(item['weight'])}</dd>"
        "</dl>"
        f"{figure}"
        f'<div class="opts" role="radiogroup" aria-label="{number} の選択肢">{"".join(opts)}</div>'
        f'<div class="tablewrap"><table class="cmp"><thead><tr><th>観点</th>{head}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table></div>"
        f"{note}"
        f'<p class="reason"><b>推奨の理由:</b> {inline(item["reason"])}</p>'
        f"{judges}"
        f'<label class="cm" for="{qid}-note">コメント（任意）<input type="text" id="{qid}-note">'
        "</label>"
        "</article>"
    )


# 当たる条件の無い項目の札（page.reverted のページにだけ出る）。
NO_CONDITION: Final = "当たる条件は無い（すべて個別に問う期間）"


def _render_conditions(item: dict[str, Any]) -> str:
    """版 4: 当たる条件の短い名前の札（D66 第5.2節）。"""
    names = [CONDITIONS[n] for n in item["conditions"]] or [NO_CONDITION]
    pills = "".join(f'<span class="pill cond">{esc(name)}</span>' for name in names)
    return f'<div class="conds"><span>個別に問う条件:</span>{pills}</div>'


# 版 4 の仮決定の札（方針 §6.4 の「割れた」「迷った」と、D66 第5.2節の「評価役は見ていない」）。
LIGHT_MARK_PILLS: Final = {
    SPLIT: "割れた: 評価担当の案に直した",
    DOUBT: "迷った: 個別に問う条件に当たるか",
}
UNREVIEWED: Final = "評価担当は見ていない"


def _light_body(it: dict[str, Any]) -> str:
    return (
        f"<span><b>{inline(it['title'])}</b><br>"
        f'<span class="muted small">{inline(it["note"])}</span></span>'
    )


def _light_body_v4(it: dict[str, Any]) -> str:
    """版 4 の仮決定の中身: 題・札・決めた中身と理由・評価担当の理由・ほかの案。"""
    mark = it.get("mark")
    pills = f'<span class="pill {mark}">{esc(LIGHT_MARK_PILLS[mark])}</span>' if mark else ""
    if not it.get("reviewed"):
        pills += f'<span class="pill unseen">{esc(UNREVIEWED)}</span>'
    parts = [f"<b>{inline(it['title'])}</b>"]
    if pills:
        parts.append(f'<span class="marks">{pills}</span>')
    parts.append(f'<span class="small">{inline(it["note"])}</span>')
    if mark == SPLIT:
        parts.append(f'<span class="evalview"><b>評価担当の理由:</b> {inline(it["view"])}</span>')
    alts = "／".join(inline(alt) for alt in it["alts"])
    parts.append(f'<span class="muted small">ほかの案: {alts}</span>')
    return f'<span class="body">{"".join(parts)}</span>'


def _render_light(items: Sequence[dict[str, Any]], body: Callable[[dict[str, Any]], str]) -> str:
    rows = []
    for it in items:
        key = esc(it["key"])
        rows.append(
            f'<div class="row"><span class="k">{key}</span>'
            f"{body(it)}"
            f'<label class="chg" for="l{key}-chg"><input type="checkbox" id="l{key}-chg">'
            "変える</label>"
            f'<span class="how"><input type="text" id="l{key}-how" '
            f'aria-label="{key} をどう変えるか" placeholder="どう変えるか"></span></div>'
        )
    return '<div class="light">' + "".join(rows) + "</div>"


def _render_applied(applied: dict[str, Any]) -> str:
    """版 4: 既定の基準を当てた点。閉じた折りたたみで、答えを求めない（D66 第5.2節）。"""
    items = applied["items"]
    rows = "".join(
        f"<li><b>基準{it['standard']} {esc(STANDARDS[it['standard']])}:</b> "
        f"{inline(it['title'])}</li>"
        for it in items
    )
    return (
        f'<details class="applied"><summary>既定の基準を当てた点 {len(items)} 件'
        "（答えは要りません）</summary>"
        f'<ul class="plain small">{rows}</ul></details>'
    )


def _render_withdrawn(withdrawn: dict[str, Any]) -> str:
    """版 4: 取りやめて承認済みの決まりのままにした物。閉じた折りたたみで、答えを求めない。"""
    items = withdrawn["items"]
    rows = "".join(f"<li><b>{inline(it['title'])}:</b> {inline(it['note'])}</li>" for it in items)
    return (
        f'<details class="applied"><summary>変えるのをやめ、承認済みの決まりのままにした物 '
        f"{len(items)} 件（答えは要りません）</summary>"
        f'<ul class="plain small">{rows}</ul></details>'
    )


def _render_round(page: dict[str, Any]) -> str:
    """版 4: いつの・何回目の確認か（D66 第5.2節）。"""
    line = f"この PR の確認: {page['count']} 回目（{STAGES[page['stage']]}）"
    reason = page.get("over_reason")
    why = f'<span class="why">この回を足した理由: {inline(reason)}</span>' if reason else ""
    return f'<p class="round"><span>{esc(line)}</span>{why}</p>'


def _render_context(
    section: dict[str, Any], counter: _Counter, other: str, index: int, words: _Words
) -> str:
    parts = [
        f'<section aria-labelledby="ctx{index}"><h2 id="ctx{index}">{inline(section["title"])}</h2>'
    ]
    if section.get("lead"):
        parts.append(f'<p class="muted">{inline(section["lead"])}</p>')
    if section.get("tiles"):
        tiles = "".join(
            f'<div class="tile"><span class="num">{esc(t["num"])}</span>'
            f'<span class="cap">{inline(t["cap"])}</span></div>'
            for t in section["tiles"]
        )
        parts.append(f'<div class="tiles">{tiles}</div>')
    for fig in section.get("figures", []):
        parts.append(_render_figure(fig, counter, other, words))
    if section.get("table"):
        head = "".join(f"<th>{inline(h)}</th>" for h in section["table"]["head"])
        body = "".join(
            "<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + "</tr>"
            for row in section["table"]["rows"]
        )
        parts.append(
            '<div class="tablewrap"><table class="learn">'
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"
        )
    if section.get("list"):
        items = "".join(f"<li>{inline(x)}</li>" for x in section["list"])
        parts.append(f'<ul class="plain">{items}</ul>')
    parts.append("</section>")
    return "".join(parts)


# ---------- ページ ----------

DEFAULT_OTHER_LABEL: Final = "Claude とツールの番"
DEFAULT_CURRENT_LABEL: Final = "今の実装"
DEFAULT_COMMENT_LABEL: Final = "全体へのコメント（任意）"


def render(data: dict[str, Any]) -> str:
    """検査に通ったデータを 1 枚の HTML にする。同じデータからは同じ文字列ができる。"""
    css = (ASSETS_DIR / "page.css").read_text(encoding="utf-8")
    page_js = (ASSETS_DIR / "page.js").read_text(encoding="utf-8")
    hot = (ASSETS_DIR / "hot.js").read_text(encoding="utf-8").strip()
    v4 = data["format_version"] == FORMAT_V4
    v3 = v4 or data["format_version"] == FORMAT_V3
    words = WORDS_V4 if v4 else WORDS
    if v4:
        css += (ASSETS_DIR / "page_v4.css").read_text(encoding="utf-8")
    page_js = page_js.replace("__HEAVY__", words.heavy).replace("__LIGHT__", words.light)
    page = data["page"]
    other = page.get("other_label", DEFAULT_OTHER_LABEL)
    counter = _Counter()
    out: list[str] = []
    out.append(
        '<!DOCTYPE html>\n<html lang="ja">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{esc(page['name'])}</title>\n"
        f'<meta name="claude:search" content="{esc(page["search"])}">\n'
        f"<style>\n{css}</style>\n</head>\n<body>\n<main>\n"
    )
    out.append(
        f'<section><p class="eyebrow">{inline(page["lead"])}</p><h1>{inline(page["title"])}</h1>'
    )
    if v4:
        out.append(_render_round(page))
    conclusion = "".join(f"<li>{inline(c)}</li>" for c in data["conclusion"])
    out.append(f'<div class="conclusion"><h4>結論</h4><ol>{conclusion}</ol></div>')
    out.append(f'<p class="todo">{inline(data["ask"])}</p>')
    for fig in data["overview"]:
        out.append(_render_figure(fig, counter, other, words))
    out.append("</section>")

    for i, section in enumerate(data.get("context", []), 1):
        out.append(_render_context(section, counter, other, i, words))

    cfg_heavy = []
    number = 0
    groups = data.get("heavy_groups", [])
    total = sum(len(g["items"]) for g in groups)
    current_label = page.get("current_label", DEFAULT_CURRENT_LABEL)
    for gi, group in enumerate(groups, 1):
        out.append(
            f'<section aria-labelledby="grp{gi}"><h2 id="grp{gi}">{inline(group["title"])}</h2>'
        )
        lead = group.get("lead", "")
        if gi == 1:
            lead = (lead + " " if lead else "") + words.heavy_lead
        if lead:
            out.append(f'<p class="muted">{inline(lead)}</p>')
        for item in group["items"]:
            number += 1
            out.append(
                _render_heavy(item, number, counter, other, current_label, words, v3=v3, v4=v4)
            )
            cfg_heavy.append({"id": f"q{number}", "short": item["short"]})
        out.append("</section>")

    light = data.get("light", {})
    light_items = light.get("items", [])
    if light_items:
        heading = "Claude が仮に決めたこと" if v4 else "軽い確認"
        out.append(
            f'<section aria-labelledby="light"><h2 id="light">{heading} {len(light_items)} 件</h2>'
        )
        out.append(f'<p class="muted">{inline(light.get("lead", words.light_lead))}</p>')
        out.append(_render_light(light_items, _light_body_v4 if v4 else _light_body))
        out.append("</section>")
    if data.get("applied"):
        out.append(_render_applied(data["applied"]))
    if data.get("withdrawn"):
        out.append(_render_withdrawn(data["withdrawn"]))

    if data.get("next"):
        out.append('<section aria-labelledby="next"><h2 id="next">この後の進め方</h2>')
        out.append(_render_figure(data["next"], counter, other, words))
        out.append("</section>")

    notes = data.get("notes", {})
    if notes.get("sources") or notes.get("unverified"):
        out.append(
            '<section aria-labelledby="notes">'
            '<h2 id="notes">調べた資料と、確かめられなかったこと</h2>'
        )
        if notes.get("sources"):
            items = "".join(f"<li>{inline(s)}</li>" for s in notes["sources"])
            out.append(f'<ul class="plain small">{items}</ul>')
        if notes.get("unverified"):
            items = "".join(f"<li>{inline(s)}</li>" for s in notes["unverified"])
            out.append(f'<ul class="plain small muted">{items}</ul>')
        out.append("</section>")

    comment_label = page.get("comment_label", DEFAULT_COMMENT_LABEL)
    out.append(
        '<section class="answer" aria-labelledby="ans">'
        '<h2 id="ans" style="border-top:0;padding-top:0">返信する文</h2>'
        f'<label class="cm" for="all-note">{inline(comment_label)}<textarea id="all-note">'
        "</textarea></label>"
        '<output id="answer-text" for="all-note"></output>'
        '<p class="small muted">途中まで選んだ状態でもコピーできます。'
        "コピーできないときは、上の文を選んで写してください。</p></section>"
    )
    dots = "".join(f'<a href="#q{n}">{n}</a>' for n in range(1, total + 1))
    out.append(
        '<div class="bar-fixed"><div class="prog"><span id="prog-text"></span>'
        f'<span class="dots" id="dots">{dots}</span></div>'
        '<div style="display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center">'
        '<span class="note" id="copy-note" role="status"></span>'
        '<button type="button" id="copy-btn">返信する文をコピー</button></div></div>\n</main>\n'
    )
    cfg = {"name": page["name"], "heavy": cfg_heavy, "light": [it["key"] for it in light_items]}
    # script の中に埋め込むので、`<` はすべて \u003c にする
    # （`</script>` や `<!--` で script を閉じさせない）。
    cfg_json = json.dumps(cfg, ensure_ascii=False).replace("<", "\\u003c")
    script = page_js.replace("__CFG__", cfg_json)
    out.append(f"<script>\n{script}</script>\n")
    if hot:
        out.append(f'<script type="module">{hot}</script>\n')
    out.append("</body>\n</html>\n")
    return "".join(out)


# ---------- 評価の段（D51 第20節） ----------

# 評価担当に渡す重い項目の欄（第20.5節）。ほかの欄（rec・compare・reason・weight・writer_view・
# critical など）とページの外の文は渡さない。
BLIND_ITEM_FIELDS: Final = ("short", "title", "now", "example", "figure")
BLIND_OPTION_FIELDS: Final = ("key", "label", "sub", "current")
# 評価のフォルダの in/ にツールが書くファイル。人間の答えの記録の写しはこの名前を使えない。
IN_FILES: Final = ("items.json", "light_titles.json", "task.md")
IN_FILES_V4: Final = ("items.json", "light_items.json", "mode.json", "task.md")
# 版 4 で評価担当に渡す仮決定の欄（D66 第5.3節）。書いた人の印（mark）は渡さない。
BLIND_LIGHT_FIELDS: Final = ("key", "title", "note", "alts")
PAREN_OPEN: Final = "（("
PAREN_CLOSE: Final = "）)"


class StageError(Exception):
    """評価の段の命令を止める誤り。文は人間と司令塔に見せる。"""


def strip_section_refs(text: str) -> str:
    """設計書の節を引く括弧書き（「第」と「節」を含む括弧）を消す（D51 第20.5節。仮置き 43）。

    括弧は全角と半角の両方。入れ子なら内側から見る。閉じない括弧はそのまま残す。
    """
    stack: list[list[str]] = [[]]
    for char in text:
        if char in PAREN_OPEN:
            stack.append([char])
        elif char in PAREN_CLOSE and len(stack) > 1:
            span = "".join(stack.pop()) + char
            if "第" in span and "節" in span:
                continue
            stack[-1].append(span)
        else:
            stack[-1].append(char)
    return "".join("".join(part) for part in stack)


def blind_item(item: dict[str, Any]) -> dict[str, Any]:
    """重い項目から、評価担当に渡す形を作る（消した後の形。並びは混ぜる前のまま）。"""
    out: dict[str, Any] = {k: copy.deepcopy(item[k]) for k in BLIND_ITEM_FIELDS if k in item}
    options = []
    for option in item["options"]:
        kept = {k: copy.deepcopy(option[k]) for k in BLIND_OPTION_FIELDS if k in option}
        kept["sub"] = strip_section_refs(str(option["sub"]))
        options.append(kept)
    out["options"] = options
    return out


def _shuffled(item: dict[str, Any], rng: random.Random) -> dict[str, Any]:
    """選択肢の並びを乱数で混ぜる。2 つ以上なら、元の並びと必ず違う並びにする（実装の仮置き）。"""
    out = copy.deepcopy(item)
    original = [o["key"] for o in item["options"]]
    if len(original) > 1:
        while [o["key"] for o in out["options"]] == original:
            rng.shuffle(out["options"])
    return out


def _heavy_items(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for group in data.get("heavy_groups", []) for item in group["items"]]


def _sent_items(draft: dict[str, Any]) -> list[dict[str, Any]]:
    """評価担当に渡す重い項目（書いた人の推奨のままの項目）。前の回の評価を写した項目は渡さない。"""
    return [item for item in _heavy_items(draft) if item.get("rec_by") == "writer"]


def _canonical(value: object) -> str:
    # 回をまたぐ比べ方（第11.4節の規則 1）と同じく、キーを並べ替えた JSON の文字列で比べる。
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _load_draft(path: Path) -> dict[str, Any]:
    data, load_error = _load(path)
    if load_error is not None:
        raise StageError(load_error)
    errors = check(data)
    if errors:
        raise StageError("下書きが検査に通らない:\n" + "\n".join(f" - {error}" for error in errors))
    assert isinstance(data, dict)  # noqa: S101 — check() が物であることを確かめた後
    # 版 1 の下書きは受けない。版 3 も版 2 と同じに受ける（D51 第21.3節の「共通」）。
    if data["format_version"] not in (FORMAT_V2, FORMAT_V3, FORMAT_V4):
        raise StageError(
            "下書きは format_version 2・3・4 のどれかで書く（D51 第5.1節、D66 第5.2節）"
        )
    shorts = [item["short"] for item in _sent_items(data)]
    duplicated = sorted({s for s in shorts if shorts.count(s) > 1})
    if duplicated:
        raise StageError(f"評価担当に渡す項目の short が重なっている: {'・'.join(duplicated)}")
    return data


def _quote_lines(paths: Sequence[Path]) -> list[str]:
    """人間の答えの記録のうち、引用の行（`> ` で始まる行）だけ（第20.8節の動かし方の 1）。"""
    lines: list[str] = []
    for path in paths:
        text = path.read_text(encoding="utf-8")
        lines += [line for line in text.splitlines() if line.startswith("> ")]
    return lines


def _codex_prompt(items: list[dict[str, Any]], quotes: list[str]) -> str:
    task = (ASSETS_DIR / "codex_task.md").read_text(encoding="utf-8").rstrip("\n")
    body = json.dumps({"items": items}, ensure_ascii=False, indent=1)
    parts = [task, "", f"## 材料: 特に重要な項目（{len(items)} 件）", "", "```json", body, "```"]
    if quotes:
        parts += ["", "## 人間の答えの原文（引用の行だけ）", "", *quotes]
    return "\n".join(parts) + "\n"


def codex_dir_for(eval_dir: Path) -> Path:
    """Codex の材料のフォルダ `<評価のフォルダ>_codex`（第20.4節の保存先の表）。"""
    return eval_dir.with_name(eval_dir.name + "_codex")


def _write_json(path: Path, value: object) -> None:
    with path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(value, ensure_ascii=False, indent=1) + "\n")


def _light_items(data: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = data.get("light", {}).get("items", [])
    return items


def blind_light(item: dict[str, Any]) -> dict[str, Any]:
    """版 4 の仮決定から、評価担当に渡す形を作る（D66 第5.3節）。"""
    return {k: copy.deepcopy(item[k]) for k in BLIND_LIGHT_FIELDS}


def _place_name(draft_path: Path) -> str:
    """下書きのある保存先のフォルダの名前（1 つの PR に 1 つ。D66 第5.3節）。"""
    return draft_path.resolve().parent.name


def _check_search_mode(draft: dict[str, Any], search: bool | None) -> None:
    if draft["format_version"] != FORMAT_V4:
        if search is not None:
            raise StageError("--search と --no-search は、版 4 の下書きだけに書く（D66 第5.3節）")
    elif search is None:
        raise StageError(
            "版 4 の下書きでは、抜けた問いを探す回なら --search、探さない回なら --no-search を書く"
            "（D66 第5.3節）"
        )


def _check_eval_folder_v4(draft_path: Path, eval_dir: Path, *, search: bool) -> None:
    """評価のフォルダの名前と、探索が 1 つの保存先で 1 回までであること（D66 第5.3節）。"""
    place = _place_name(draft_path)
    prefix = f"{place}_"
    folder = eval_dir.resolve()
    if not folder.name.startswith(prefix) or folder.name == prefix:
        raise StageError(
            f"評価のフォルダの名前 {folder.name} は、保存先のフォルダの名前 {prefix} で始める"
            "（探索が 1 回だけかを、この名前で確かめるため。D66 第5.3節）"
        )
    if not search or not folder.parent.is_dir():
        return
    for sibling in sorted(folder.parent.iterdir()):
        path = sibling / "sent" / "mode.json"
        # 記録の無いフォルダは、版 3 までの評価のフォルダ（探索の回に数えない）。
        if not sibling.name.startswith(prefix) or not path.exists():
            continue
        mode, load_error = _load(path)
        searched = mode.get("search") if isinstance(mode, dict) else None
        if load_error is not None or not isinstance(searched, bool):
            raise StageError(f"探索したかの記録 {path} を読めないので、2 回目かを確かめられない")
        # 名前の頭が同じだけの別の保存先（`a` と `a_b`）の探索は数えない。
        assert isinstance(mode, dict)  # noqa: S101 — searched が真偽なら物
        if searched and mode.get("place", place) == place:
            raise StageError(
                f"抜けた問いの探索は、この保存先でもう済んでいる（{sibling}）。"
                "1 つの PR で 1 回までなので、--no-search で渡す（D66 第5.3節、方針 §6.4）"
            )


def blind(
    draft_path: Path,
    eval_dir: Path,
    answers: Sequence[Path],
    rng: random.Random,
    *,
    search: bool | None = None,
) -> list[str]:
    """`--blind`: 下書きから、評価担当に渡す物を評価のフォルダの in/ に書く（第6.2節・第20.5節）。

    版 4 では search（抜けた問いを探す回か）が要り、仮決定の中身と mode.json も渡す
    （D66 第5.3節）。書いたファイルの一覧を返す。止めるときは StageError（何も書かない）。
    """
    draft = _load_draft(draft_path)
    _check_search_mode(draft, search)
    v4 = search is not None
    codex_dir = codex_dir_for(eval_dir)
    for folder in (eval_dir, codex_dir):
        if folder.exists():
            raise StageError(f"{folder} は既にあります。上書きしません")
    if search is not None:
        _check_eval_folder_v4(draft_path, eval_dir, search=search)
    names = [p.name for p in answers]
    for path in answers:
        if not path.is_file():
            raise StageError(f"人間の答えの記録 {path} が無い")
        if path.name in (IN_FILES_V4 if v4 else IN_FILES) or names.count(path.name) > 1:
            raise StageError(f"人間の答えの記録の名前 {path.name} が in/ の中で重なる")
    sent = [blind_item(item) for item in _sent_items(draft)]
    critical_shorts = {item["short"] for item in _sent_items(draft) if item.get("critical")}
    shuffled = [_shuffled(item, rng) for item in sent]
    if v4:
        light = [blind_light(it) for it in _light_items(draft) if not it.get("reviewed")]
        if not sent and not light:
            raise StageError(
                "評価担当に渡す物が 1 件も無い（個別に問う項目も仮決定も、もう評価を受けている）"
            )
    else:
        light = [{"key": it["key"], "title": it["title"]} for it in _light_items(draft)]
    quotes = _quote_lines(answers)

    written: list[str] = []
    in_dir = eval_dir / "in"
    for folder in (in_dir, eval_dir / "out", eval_dir / "sent"):
        folder.mkdir(parents=True)
    light_name = "light_items.json" if v4 else "light_titles.json"
    _write_json(in_dir / "items.json", {"items": shuffled})
    _write_json(in_dir / light_name, {"items": light})
    for path in answers:
        shutil.copyfile(path, in_dir / path.name)
    _write_json(eval_dir / "sent" / "items.json", {"items": sent})
    written += [str(in_dir / "items.json"), str(in_dir / light_name)]
    written += [str(in_dir / p.name) for p in answers]
    written.append(str(eval_dir / "sent" / "items.json"))
    if v4:
        # `sent/` の mode.json にだけ、保存先の名前を足す（別の保存先の探索と見分けるため）。
        _write_json(in_dir / "mode.json", {"search": search})
        _write_json(eval_dir / "sent" / light_name, {"items": light})
        _write_json(
            eval_dir / "sent" / "mode.json", {"search": search, "place": _place_name(draft_path)}
        )
        written.append(str(in_dir / "mode.json"))
        written += [str(eval_dir / "sent" / name) for name in (light_name, "mode.json")]
    critical = [item for item in shuffled if item["short"] in critical_shorts]
    if critical:
        (eval_dir / "codex").mkdir()
        shutil.copyfile(ASSETS_DIR / "codex.schema.json", eval_dir / "codex" / "schema.json")
        codex_dir.mkdir(parents=True)
        with (codex_dir / "prompt.md").open("x", encoding="utf-8") as handle:
            handle.write(_codex_prompt(critical, quotes))
        written += [str(eval_dir / "codex" / "schema.json"), str(codex_dir / "prompt.md")]
    return written


EVAL_FIELDS: Final = frozenset({"format_version", "items", "light_raise", "facts", "opened"})
EVAL_ITEM_FIELDS: Final = frozenset(
    {"short", "compare", "rec", "reason", "against", "weight", "critical", "findings"}
)
# 評価の答えの版 2（D51 第21.5節）: 版 1 に、抜けた問い missing と項目ごとの推す理由 view を足す。
EVAL_FIELDS_V2: Final = EVAL_FIELDS | frozenset({"missing"})
EVAL_ITEM_FIELDS_V2: Final = EVAL_ITEM_FIELDS | frozenset({"view"})
# 評価の答えの版 3（D66 第5.3節）: 軽い項目を上げるかだけでなく、仮決定を 1 件ずつ確かめる。
EVAL_FIELDS_V3: Final = (EVAL_FIELDS_V2 - {"light_raise"}) | {"light_review"}
LIGHT_REVIEW_FIELDS: Final = frozenset({"key", "agree", "better", "why", "conditions"})
MISSING_FIELDS_V3: Final = frozenset({"title", "why", "conditions"})
EVAL_CELL_FIELDS: Final = frozenset({"key", "mark", "text"})
FACT_RESULTS: Final = ("合っている", "違う", "確かめられない")


def _need(cond: bool, message: str, errors: list[str]) -> bool:
    if not cond:
        errors.append(message)
    return cond


def _texts_ok(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _check_evaluation(
    raw: object, sent: dict[str, dict[str, Any]], light_keys: set[str], expected: int = 1
) -> list[str]:
    """評価担当の答えを確かめる。落ちた点の並びを返す。

    expected は求める答えの版。版 2 の下書きでは 1（第20.6節の形）、版 3 の下書きでは 2
    （第21.5節の形）、版 4 の下書きでは 3（D66 第5.3節の形。light_keys は渡した仮決定の記号）。
    版の取り違えも落ちた点にする（「評価担当の答えの形が違う」で止める）。
    """
    errors: list[str] = []
    if not _need(isinstance(raw, dict), "評価: 物（{...}）で書く", errors):
        return errors
    assert isinstance(raw, dict)  # noqa: S101
    v3 = expected == EVAL_V3
    v2 = v3 or expected == EVAL_V2
    allowed = EVAL_FIELDS_V3 if v3 else EVAL_FIELDS_V2 if v2 else EVAL_FIELDS
    for key in sorted(set(raw) - allowed):
        errors.append(f"評価: 知らない欄 {_show(key)}")
    version = raw.get("format_version")
    _need(
        version == expected and not isinstance(version, bool),
        f"評価: format_version は {expected}（今は {_show(version)}）",
        errors,
    )
    items = raw.get("items")
    if _need(isinstance(items, list), "評価: items は並びで書く", errors):
        assert isinstance(items, list)  # noqa: S101
        seen: list[str] = []
        for i, item in enumerate(items, 1):
            errors += _check_eval_item(item, f"評価の項目 {i}", sent, seen, v2=v2)
        missing = [s for s in sent if s not in seen]
        _need(not missing, f"評価: 渡した項目の評価が無い: {'・'.join(missing)}", errors)
    raises = [] if v3 else raw.get("light_raise")
    if v3:
        errors += _check_light_review(raw.get("light_review"), light_keys)
        errors += _check_missing_v3(raw.get("missing"))
    if _need(isinstance(raises, list), "評価: light_raise は並びで書く", errors):
        assert isinstance(raises, list)  # noqa: S101
        for i, entry in enumerate(raises, 1):
            ok = (
                isinstance(entry, dict)
                and set(entry) == {"key", "why"}
                and entry["key"] in light_keys
                and isinstance(entry["why"], str)
            )
            _need(
                ok, f"評価: light_raise の {i} 番目は {{key, why}}（key は軽い項目の記号）", errors
            )
    facts = raw.get("facts")
    if _need(isinstance(facts, list), "評価: facts は並びで書く", errors):
        assert isinstance(facts, list)  # noqa: S101
        for i, fact in enumerate(facts, 1):
            ok = (
                isinstance(fact, dict)
                and set(fact) == {"claim", "result", "source"}
                and all(isinstance(fact[k], str) for k in ("claim", "source"))
                and fact["result"] in FACT_RESULTS
            )
            _need(
                ok,
                f"評価: facts の {i} 番目は {{claim, result, source}}"
                f"（result は {' / '.join(FACT_RESULTS)}）",
                errors,
            )
    _need(_texts_ok(raw.get("opened")), "評価: opened は文の並びで書く", errors)
    if v2 and not v3:
        missing_questions = raw.get("missing")
        if _need(isinstance(missing_questions, list), "評価: missing は並びで書く", errors):
            assert isinstance(missing_questions, list)  # noqa: S101
            for i, entry in enumerate(missing_questions, 1):
                ok = (
                    isinstance(entry, dict)
                    and set(entry) == {"title", "why"}
                    and all(isinstance(entry[k], str) and entry[k].strip() for k in entry)
                )
                _need(
                    ok, f"評価: missing の {i} 番目は {{title, why}}（どちらも空でない文）", errors
                )
    return errors


def _check_light_review(raw: object, light_keys: set[str]) -> list[str]:
    """答えの版 3 の light_review: 渡した仮決定の全部に 1 件ずつ（D66 第5.3節）。"""
    if not isinstance(raw, list):
        return ["評価: light_review は並びで書く"]
    errors: list[str] = []
    seen: list[str] = []
    for i, entry in enumerate(raw, 1):
        where = f"評価: light_review の {i} 番目"
        if not isinstance(entry, dict) or set(entry) != LIGHT_REVIEW_FIELDS:
            errors.append(f"{where}は {{key, agree, better, why, conditions}} で書く")
            continue
        key, agree, better = entry["key"], entry["agree"], entry["better"]
        if not isinstance(key, str) or key not in light_keys:
            errors.append(f"{where}: key {_show(key)} の仮決定を渡していない")
            continue
        where = f"評価: 仮決定 {key}"
        _need(key not in seen, f"{where}: 同じ仮決定の答えが 2 つある", errors)
        seen.append(key)
        if _need(isinstance(agree, bool), f"{where}: agree は true か false", errors):
            _need(
                isinstance(better, str) and bool(better.strip()) is not agree,
                f"{where}: better は、agree が偽なら勧める案、真なら空の文",
                errors,
            )
        why = entry["why"]
        _need_conditions(entry["conditions"], where, errors)
        said = _need(
            isinstance(why, str) and bool(why.strip()), f"{where}: why は空でない文", errors
        )
        # ページに出るのは、割れた物の why だけ（view に写す）。
        # ほかの文の長さで、答えを丸ごと捨てない。
        if said and agree is False and not entry["conditions"]:
            errors += [f"{where}: why は {p}" for p in sentence_problems(why, EVAL_VIEW_MAX, 2)]
    absent = sorted(light_keys - set(seen))
    _need(not absent, f"評価: 渡した仮決定の答えが無い: {'・'.join(absent)}", errors)
    return errors


def _check_missing_v3(raw: object) -> list[str]:
    """答えの版 3 の missing: `{title, why, conditions}` の並び（D66 第5.3節）。"""
    if not isinstance(raw, list):
        return ["評価: missing は並びで書く"]
    errors: list[str] = []
    for i, entry in enumerate(raw, 1):
        where = f"評価: missing の {i} 番目"
        if not isinstance(entry, dict) or set(entry) != MISSING_FIELDS_V3:
            errors.append(f"{where}は {{title, why, conditions}} で書く")
            continue
        for key in ("title", "why"):
            value = entry[key]
            _need(
                isinstance(value, str) and bool(value.strip()),
                f"{where}: {key} は空でない文",
                errors,
            )
        _need_conditions(entry["conditions"], where, errors)
    return errors


def _need_conditions(value: object, where: str, errors: list[str]) -> None:
    _need(
        condition_numbers_ok(value),
        f"{where}: conditions は当たる条件の番号（1〜{len(CONDITIONS)} の整数）の並び。"
        "当たらなければ空の並び",
        errors,
    )


def _check_eval_item(
    item: object, where: str, sent: dict[str, dict[str, Any]], seen: list[str], *, v2: bool = False
) -> list[str]:
    errors: list[str] = []
    if not _need(isinstance(item, dict), f"{where}: 物（{{...}}）で書く", errors):
        return errors
    assert isinstance(item, dict)  # noqa: S101
    fields = EVAL_ITEM_FIELDS_V2 if v2 else EVAL_ITEM_FIELDS
    _need(set(item) == fields, f"{where}: 欄は {'・'.join(sorted(fields))}", errors)
    short = item.get("short")
    if not _need(short in sent, f"{where}: short {_show(short)} の項目を渡していない", errors):
        return errors
    assert isinstance(short, str)  # noqa: S101
    where = f"評価「{short}」"
    _need(short not in seen, f"{where}: 同じ項目の評価が 2 つある", errors)
    seen.append(short)
    keys = [o["key"] for o in sent[short]["options"]]
    _need(item.get("rec") in keys, f"{where}: rec は選択肢の記号のどれか", errors)
    for key in ("reason", "against", "weight"):
        value = item.get(key)
        _need(
            isinstance(value, str) and bool(value.strip()), f"{where}: {key} は空でない文", errors
        )
    _need(isinstance(item.get("critical"), bool), f"{where}: critical は true か false", errors)
    _need(_texts_ok(item.get("findings")), f"{where}: findings は文の並び", errors)
    if v2:
        # 推す理由の短い文（第21.5節）。空でない文で、1〜2 文、200 字以内（第21.4節の数え方）。
        view = item.get("view")
        if _need(
            isinstance(view, str) and bool(view.strip()), f"{where}: view は空でない文", errors
        ):
            assert isinstance(view, str)  # noqa: S101
            errors += [
                f"{where}: view は {p}" for p in sentence_problems(view, EVAL_VIEW_MAX, sentences=2)
            ]
    rows = item.get("compare")
    if not _need(isinstance(rows, list) and bool(rows), f"{where}: compare は行の並び", errors):
        return errors
    assert isinstance(rows, list)  # noqa: S101
    for i, row in enumerate(rows, 1):
        row_where = f"{where} の比較表 {i} 行目"
        if not _need(
            isinstance(row, dict)
            and set(row) == {"axis", "cells"}
            and isinstance(row["axis"], str),
            f"{row_where}: {{axis, cells}} で書く",
            errors,
        ):
            continue
        cells = row["cells"]
        ok = (
            isinstance(cells, list)
            and all(
                isinstance(c, dict)
                and "key" in c
                and set(c) <= EVAL_CELL_FIELDS
                and all(isinstance(c[k], str) for k in c)
                for c in cells
            )
            and sorted(c["key"] for c in cells) == sorted(keys)
        )
        _need(ok, f"{row_where}: cells は選択肢の記号ごとに 1 つずつ {{key, mark?, text?}}", errors)
    return errors


def _codex_answers(
    path: Path, needed: dict[str, list[str]]
) -> tuple[dict[str, dict[str, str]], list[str]]:
    """Codex の答え（`assets/codex.schema.json` の形）から、要る項目の rec と view を取り出す。"""
    if not needed:
        return {}, []
    if not path.exists():
        return {}, [
            f"Codex の答え {path} が無い。特に重要な項目（{'・'.join(needed)}）を"
            "未評価にするなら --codex-skipped か --codex-skipped-item で理由を渡す"
        ]
    raw, load_error = _load(path)
    if load_error is not None:
        return {}, [f"Codex の答え: {load_error}"]
    items = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return {}, ["Codex の答え: items が並びでない（答えの形が違う）"]
    found: dict[str, dict[str, str]] = {}
    errors: list[str] = []
    shorts = [e.get("short") for e in items if isinstance(e, dict)]
    duplicated = sorted({s for s in shorts if isinstance(s, str) and shorts.count(s) > 1})
    if duplicated:
        # 同じ項目の答えが 2 つあれば、どちらを出すかをツールが黙って選ばない（Codex 2 巡目）。
        return {}, [f"Codex の答え: 同じ項目の答えが 2 つ以上ある: {'・'.join(duplicated)}"]
    for entry in items:
        short_value = entry.get("short") if isinstance(entry, dict) else None
        if isinstance(short_value, str) and short_value in needed:
            short = short_value
            rec, view = entry.get("rec"), entry.get("view")
            if rec not in needed[short] or not isinstance(view, str) or not view.strip():
                errors.append(f"Codex の答え「{short}」: rec が選択肢の記号でないか、view が無い")
                continue
            found[short] = {"rec": str(rec), "view": view}
    missing = [s for s in needed if s not in found and not any(s in e for e in errors)]
    if missing:
        errors.append(f"Codex の答えに項目が無い: {'・'.join(missing)}")
    return found, errors


def _passed_light_keys(eval_dir: Path) -> set[str]:
    """評価担当に渡した軽い項目の記号（`in/light_titles.json`。D51 第21.3節の `--merge` の 4）。

    書き直しで軽い項目を重い項目に移すと、下書きの軽い項目の記号が詰まるので、
    `light_raise` の記号は渡した記録で確かめる。
    """
    path = eval_dir / "in" / "light_titles.json"
    raw, load_error = _load(path)
    entries = raw.get("items") if isinstance(raw, dict) else None
    if load_error is not None or not isinstance(entries, list):
        raise StageError(f"評価担当に渡した軽い項目の題 {path} を読めない")
    return {e["key"] for e in entries if isinstance(e, dict) and isinstance(e.get("key"), str)}


def _merge_targets(draft: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """評価担当に渡した項目と、評価担当が上げて書いた人が重い項目にした項目（D51 第21.3節）。

    版 2 の下書きは v0.3.2 のまま（rec_by が writer の項目を全部渡した項目と見る。
    上げた項目は無い）。版 3 の下書きでは、unevaluated の無い rec_by writer の項目が渡した項目、
    unevaluated が raised の項目が上げた項目。not_called があれば止める
    （呼ばないページは通さない）。
    """
    if draft["format_version"] != FORMAT_V3:
        return _sent_items(draft), []
    items = _heavy_items(draft)
    not_called = [item["short"] for item in items if item.get("unevaluated") == NOT_CALLED]
    if not_called:
        raise StageError(
            "評価担当を呼ばないページの項目（unevaluated が not_called）がある: "
            + "・".join(not_called)
            + "。呼ばないページは --merge を通さない（D51 第21.3節・第21.7節）"
        )
    writer = [item for item in items if item.get("rec_by") == "writer"]
    sent = [item for item in writer if "unevaluated" not in item]
    raised = [item for item in writer if item.get("unevaluated") == RAISED]
    return sent, raised


@dataclass(frozen=True)
class _ReviewV4:
    """版 4 の合わせ方に要る物（D66 第5.4節）。"""

    search: bool
    lights: list[dict[str, Any]]  # 渡した仮決定（記録の写し）
    items: list[dict[str, Any]]  # 渡した個別に問う項目と、渡したはずの項目（下書きの物）
    raised: list[dict[str, Any]]  # 渡していない「仮決定から上げた」項目
    added: list[dict[str, Any]]  # 渡していない「抜けた問いから足した」項目


def _review_v4(draft: dict[str, Any], sent: dict[str, Any], eval_dir: Path) -> _ReviewV4:
    folder = eval_dir / "sent"
    mode, mode_error = _load(folder / "mode.json")
    search = mode.get("search") if isinstance(mode, dict) else None
    if mode_error is not None or not isinstance(search, bool):
        raise StageError(f"探索したかの記録 {folder / 'mode.json'} を読めない")
    raw, light_error = _load(folder / "light_items.json")
    lights = raw.get("items") if isinstance(raw, dict) else None
    if (
        light_error is not None
        or not isinstance(lights, list)
        or not all(
            isinstance(e, dict)
            and set(e) == set(BLIND_LIGHT_FIELDS)
            and all(isinstance(e[k], str) for k in ("key", "title"))
            for e in lights
        )
    ):
        raise StageError(f"渡した仮決定の記録 {folder / 'light_items.json'} を読めない")
    writer = _sent_items(draft)
    # 印（unevaluated）のある項目のうち、記録に無い物だけが、評価の後に足した項目。
    late = [item for item in writer if "unevaluated" in item and item["short"] not in sent]
    return _ReviewV4(
        search=search,
        lights=lights,
        items=[item for item in writer if item not in late],
        raised=[item for item in late if item["unevaluated"] == RAISED],
        added=[item for item in late if item["unevaluated"] == ADDED],
    )


def _condition_text(numbers: Sequence[int]) -> str:
    return "・".join(f"{n} {CONDITIONS[n]}" for n in numbers)


def _questions_to_ask(
    draft: dict[str, Any], review: _ReviewV4, raw: dict[str, Any]
) -> list[dict[str, Any]]:
    """個別に問う抜けた問い: 条件に当たる物。すぐ戻す条件が働いている間（reverted）は全部。"""
    if not review.search:
        return []
    everything = draft["page"].get("reverted", False)
    return [q for q in raw["missing"] if everything or q["conditions"]]


def _review_problems(draft: dict[str, Any], review: _ReviewV4, raw: dict[str, Any]) -> list[str]:
    """上げ忘れ・足し忘れ・割れの直し忘れ・材料の違い（D66 第5.4節の 2・3）。"""
    problems: list[str] = []
    answers = {entry["key"]: entry for entry in raw["light_review"]}
    to_raise = [light for light in review.lights if answers[light["key"]]["conditions"]]
    passed = {light["title"] for light in to_raise}
    dropped = [w["title"] for w in draft.get("withdrawn", {}).get("items", [])]
    withdrawn = [title for title in dropped if title in passed]
    if len(to_raise) != len(review.raised) + len(withdrawn):
        problems.append(
            f"評価担当が条件に当たるとした仮決定は {len(to_raise)} 件、下書きの上げた項目"
            f"（unevaluated が {RAISED}）は {len(review.raised)} 件・取りやめた物（withdrawn）は "
            f"{len(withdrawn)} 件で、数が違う"
            + "".join(f"／{light['title']}" for light in to_raise)
        )
    questions = _questions_to_ask(draft, review, raw)
    settled = [q for q in questions if q["title"] in dropped]
    if len(questions) != len(review.added) + len(settled):
        problems.append(
            f"個別に問う抜けた問いは {len(questions)} 件、下書きの足した項目"
            f"（unevaluated が {ADDED}）は {len(review.added)} 件・取りやめた物（withdrawn）は "
            f"{len(settled)} 件で、数が違う" + "".join(f"／{q['title']}" for q in questions)
        )
    now = {item["title"]: item for item in _light_items(draft)}
    for light in review.lights:
        answer, item, title = answers[light["key"]], now.get(light["title"]), light["title"]
        if answer["conditions"]:
            if item is not None:
                problems.append(
                    f"「{title}」は条件に当たる（{_condition_text(answer['conditions'])}）と"
                    "されたのに、仮決定に残っている。個別に問う項目に移す"
                )
            continue
        if item is None:
            problems.append(
                f"評価担当に渡した仮決定「{title}」が下書きに無い"
                "（題は、評価の前と後を突き合わせる目印なので変えない）"
            )
            continue
        same = all(_canonical(item[k]) == _canonical(light[k]) for k in ("note", "alts"))
        if answer["agree"]:
            if item.get("mark") == SPLIT:
                problems.append(f"「{title}」は割れていないのに、mark が {SPLIT}")
            if not same:
                problems.append(
                    f"評価担当に渡した材料と、今の仮決定「{title}」の中身が違う。"
                    "直した物は、直した後の中身で評価担当にもう一度渡す"
                )
        elif item.get("mark") != SPLIT:
            problems.append(
                f"割れた仮決定「{title}」に mark: {SPLIT} が無い。評価担当の案に直して印を付ける"
                f"（評価担当の案: {answer['better']}）"
            )
        elif same:
            problems.append(
                f"割れた仮決定「{title}」は、印だけで中身（note・alts）が渡した時のまま。"
                f"評価担当の案に直す（評価担当の案: {answer['better']}）"
            )
    return problems


def _merge_lights_v4(merged: dict[str, Any], review: _ReviewV4, raw: dict[str, Any]) -> None:
    """評価担当が見た仮決定に reviewed を付け、割れた物に評価担当の理由を写す（D66 第5.4節の
    3・4）。"""
    answers = {entry["key"]: entry for entry in raw["light_review"]}
    seen = {light["title"]: answers[light["key"]] for light in review.lights}
    for item in _light_items(merged):
        answer = seen.get(item["title"])
        if answer is None:
            continue
        item["reviewed"] = True
        if not answer["agree"]:
            item["view"] = answer["why"]


def _merge_notes_v4(
    output: Path, merged: dict[str, Any], review: _ReviewV4, raw: dict[str, Any], split_items: int
) -> list[str]:
    """版 4 の知らせ（D66 第5.4節の 6）。"""
    answers = {entry["key"]: entry for entry in raw["light_review"]}
    to_raise = [light for light in review.lights if answers[light["key"]]["conditions"]]
    split = [
        light
        for light in review.lights
        if not answers[light["key"]]["agree"] and not answers[light["key"]]["conditions"]
    ]
    unseen = [item for item in _light_items(merged) if not item.get("reviewed")]
    asked = _questions_to_ask(merged, review, raw)
    dropped = {w["title"] for w in merged.get("withdrawn", {}).get("items", [])}
    notes = [
        f"{output} を書きました（評価担当が推奨を決めた個別に問う項目 {len(review.items)} 件、"
        f"確かめた仮決定 {len(review.lights)} 件）。",
        f"抜けた問いの探索: {'した' if review.search else 'していない'}。",
        f"割れた数: 個別に問う項目 {split_items} 件・仮決定 {len(split)} 件。",
        f"条件に当たるとされた仮決定: {len(to_raise)} 件（個別に問う項目に上げた "
        f"{len(review.raised)} 件・取りやめて承認済みの決まりのままにした "
        f"{len(to_raise) - len(review.raised)} 件）。",
        *(f" - {light['title']}（{answers[light['key']]['why']}）" for light in to_raise),
        f"抜けた問いから足した数: {len(review.added)} 件。",
    ]
    if review.search:
        for question in raw["missing"]:
            where = "仮決定として一覧に入れる"
            if question["title"] in dropped:
                where = "取りやめ（承認済みの決まりのまま）"
            elif question in asked:
                where = "個別に問う項目"
            notes.append(f" - {question['title']}（{question['why']}）→ {where}")
    elif raw["missing"]:
        notes.append(
            f"探索をしない回なのに、抜けた問いが {len(raw['missing'])} 件返った。使わない。"
        )
    notes.append(f"評価担当が見ていない仮決定: {len(unseen)} 件。")
    late = len(review.raised) + len(review.added)
    if late:
        notes.append(
            f"上げた・足した項目 {late} 件は、評価担当が見ていない札で出る。人間に見せる前に、"
            "--no-search でもう 1 回だけ評価担当に見せてよい。"
        )
    return notes


def _evaluator_compare(item: dict[str, Any], ev: dict[str, Any]) -> list[dict[str, Any]]:
    """評価担当の比較表を、下書きの選択肢の並びに戻す（第20.7節の 1）。"""
    order = [o["key"] for o in item["options"]]
    return [
        {
            "axis": row["axis"],
            "cells": [
                {k: c[k] for k in ("mark", "text") if k in c}
                for key in order
                for c in row["cells"]
                if c["key"] == key
            ],
        }
        for row in ev["compare"]
    ]


def merge(
    draft_path: Path,
    eval_dir: Path,
    output: Path,
    *,
    codex_skipped: str | None = None,
    codex_skipped_items: Sequence[str] = (),
) -> list[str]:
    """`--merge`: 下書きと評価を合わせてページのデータを書く（第6.2節・第20.7節・第21.3節）。

    版 2 の下書きは v0.3.2 のまま（評価の答えの版 1。渡した項目を全部評価担当の物にする）。
    版 3 の下書きは評価の答えの版 2 を読み、割れた項目だけ評価担当の比較表と理由にし、
    割れない項目は書いた人の物と評価担当の推す理由（eval_view）にする（第20.18節の 1〜8）。
    版 4 の下書きは評価の答えの版 3 を読み、個別に問う項目は版 3 と同じに合わせ、仮決定の
    検査と、上げ忘れ・足し忘れ・割れの直し忘れの止まりを足す（D66 第5.4節）。
    人間と司令塔に見せる知らせの並びを返す。止めるときは StageError（何も書かない）。
    """
    draft = _load_draft(draft_path)
    v4 = draft["format_version"] == FORMAT_V4
    v3 = v4 or draft["format_version"] == FORMAT_V3
    writer_items, raised = ([], []) if v4 else _merge_targets(draft)
    # 7. 渡した材料と、合わせる時の下書きの項目が同じか（第20.7節の 7）。
    # 上げた項目（unevaluated が raised）は渡していないので比べから外す（仮置き 78 = A）。
    sent_raw, load_error = _load(eval_dir / "sent" / "items.json")
    sent_items = sent_raw.get("items") if isinstance(sent_raw, dict) else None
    if load_error is not None or not isinstance(sent_items, list):
        raise StageError(f"渡した材料の記録 {eval_dir / 'sent' / 'items.json'} を読めない")
    sent = {s["short"]: s for s in sent_items if isinstance(s, dict) and "short" in s}
    review = _review_v4(draft, sent, eval_dir) if v4 else None
    if review is not None:
        writer_items = review.items
    by_short = {item["short"]: item for item in writer_items}
    changed = sorted(
        short
        for short in set(sent) | set(by_short)
        if short not in sent
        or short not in by_short
        or _canonical(sent[short]) != _canonical(blind_item(by_short[short]))
    )
    if changed:
        raise StageError(
            "評価担当に渡した材料と、今の下書きの項目が違う: "
            + "・".join(changed)
            + "。直した項目は、直した後の材料で評価担当（と Codex）にもう一度渡す"
            "（D51 第20.7節の 7）"
        )
    raw, load_error = _load(eval_dir / "out" / "evaluation.json")
    if load_error is not None:
        raise StageError(f"評価担当の答え: {load_error}")
    if review is not None:
        light_keys = {light["key"] for light in review.lights}
    elif v3:
        light_keys = _passed_light_keys(eval_dir)
    else:
        light_keys = {it["key"] for it in draft.get("light", {}).get("items", [])}
    expected = EVAL_V3 if v4 else EVAL_V2 if v3 else EVAL_V1
    errors = _check_evaluation(raw, sent, light_keys, expected)
    if errors:
        raise StageError("評価担当の答えの形が違う:\n" + "\n".join(f" - {e}" for e in errors))
    assert isinstance(raw, dict)  # noqa: S101
    if review is not None:
        problems = _review_problems(draft, review, raw)
        if problems:
            raise StageError(
                "評価担当の答えと、直した下書きが合わない（D66 第5.4節）:\n"
                + "\n".join(f" - {p}" for p in problems)
            )
    elif v3 and len(raised) != len(raw["light_raise"]):
        # 78 = A: 少なければ上げた項目を重い項目にしていない（誰も下げない決まり）、
        # 多ければ評価担当が上げていない項目に印を付けた（渡していない項目を通してしまう）。
        raise StageError(
            f"評価担当が上げた軽い項目は {len(raw['light_raise'])} 件、下書きの上げた項目"
            f"（unevaluated が raised）は {len(raised)} 件で、数が違う（D51 第21.3節の 3）"
        )
    evaluation = {e["short"]: e for e in raw["items"]}

    skipped_items: dict[str, str] = {}
    for entry in codex_skipped_items:
        short, sep, reason = entry.partition("=")
        if not sep or short not in by_short or not reason.strip():
            raise StageError(f"--codex-skipped-item は <短い名前>=<理由> の形（今は {entry!r}）")
        skipped_items[short] = reason
    critical = [
        short
        for short, item in by_short.items()
        if item.get("critical") or evaluation[short]["critical"]
    ]
    needed = {
        short: [o["key"] for o in by_short[short]["options"]]
        for short in critical
        if codex_skipped is None and short not in skipped_items
    }
    answers, codex_errors = _codex_answers(eval_dir / "codex" / "answer.json", needed)
    if codex_errors:
        raise StageError("\n".join(codex_errors))

    merged = copy.deepcopy(draft)
    split_items = 0
    for item in _heavy_items(merged):
        short = item["short"]
        if item.get("rec_by") != "writer" or short not in by_short:
            # 前の回の評価を写した項目と上げた項目は、そのまま残す（第21.3節の 6）。
            continue
        ev = evaluation[short]
        writer_rec = next(o["key"] for o in item["options"] if o.get("rec"))
        same = writer_rec == ev["rec"]
        split_items += not same
        if v4:
            # 上げた・足した項目が評価を受けたら、その印を外す（D66 第5.4節の 1）。
            item.pop("unevaluated", None)
        for option in item["options"]:
            option.pop("rec", None)
            if option["key"] == ev["rec"]:
                option["rec"] = True
        item["rec_by"] = "evaluator"
        item["writer_rec"] = writer_rec
        item["against"] = ev["against"]
        if not v3 or not same:
            # 版 2 は全部の項目、版 3 は割れた項目だけ、評価担当の比較表・理由・重い理由にする。
            item["compare"] = _evaluator_compare(item, ev)
            item["reason"] = ev["reason"]
            if not v4:
                # 版 4 の weight は、書いた人の conditions の具体的な 1 文（方針 §6.1）なので残す。
                item["weight"] = ev["weight"]
        if same:
            item.pop("writer_view", None)
            if v3:
                item["eval_view"] = ev["view"]
        if v3 and ev["findings"]:
            # 評価担当の指摘は一字も変えずに全部写す（仮置き 62・68・81・82 = A）。
            item["eval_findings"] = list(ev["findings"])
        if short in critical:
            item["critical"] = True
            if codex_skipped is not None:
                item["codex"] = {"skipped": codex_skipped}
            elif short in skipped_items:
                item["codex"] = {"skipped": skipped_items[short]}
            else:
                item["codex"] = answers[short]
        else:
            item.pop("critical", None)
    if review is not None:
        _merge_lights_v4(merged, review, raw)
    errors = check(merged)
    if errors:
        raise StageError(
            "合わせた後のデータが検査に通らない:\n" + "\n".join(f" - {e}" for e in errors)
        )
    try:
        _write_json(output, merged)
    except FileExistsError as exc:
        raise StageError(f"{output} は既にあります。上書きしません") from exc
    except OSError as exc:
        raise StageError(f"{output} に書けません: {exc}") from exc
    finding_count = sum(len(e["findings"]) for e in raw["items"])
    if review is not None:
        notes = _merge_notes_v4(output, merged, review, raw, split_items)
    else:
        notes = [
            f"{output} を書きました（評価担当が推奨を決めた重い項目 {len(writer_items)} 件）。"
        ]
        for entry in raw["light_raise"]:
            notes.append(f"評価担当が重い側へ上げた軽い項目: {entry['key']}（{entry['why']}）")
    if v3 and review is None:
        notes.append(
            f"上げた項目 {len(raised)} 件は、書いた人の推奨のまま"
            "「評価担当は上げた後の形を見ていない」の札で出る。"
        )
        for question in raw["missing"]:
            notes.append(
                "抜けた問い（この回に足さず、次の回のページで問う）: "
                f"{question['title']}（{question['why']}）"
            )
    if v3 and finding_count:
        notes.append(
            f"評価担当の指摘 {finding_count} 件を、ページの「評価担当の指摘」の行に写した。"
        )
    elif finding_count:
        notes.append(
            f"評価担当の指摘 {finding_count} 件を読む（out/evaluation.json の findings）。"
        )
    notes.append(
        f"評価担当が開いたファイル {len(raw['opened'])} 件を見て、読まない場所が無いか確かめる。"
    )
    return notes


# Codex に送ってはいけない物の機械の手がかり（第20.8節の表）。成績の数値と 2024 年以降の値は
# ツールでは見分けられないので、司令塔が目で確かめる。
SCAN_MARKERS: Final = (
    ("/Users/", re.compile(r"/Users/")),
    ("~/", re.compile(r"~/")),
    ("runs/", re.compile(r"(?<![\w.-])runs/")),
    ("data/", re.compile(r"(?<![\w.-])data/")),
    ("research/loops/", re.compile(r"research/loops/")),
    ("research/*.jsonl", re.compile(r"research/[^\s/]*\.jsonl")),
    ("docs/data/", re.compile(r"docs/data/")),
    ("docs/status/", re.compile(r"docs/status/")),
)


def scan(folder: Path, home_name: str | None = None) -> list[str]:
    """`--scan`: Codex に送るフォルダの手がかりを並べる。空なら見つからなかった。"""
    if not folder.is_dir():
        return [f"{folder} はフォルダでない"]
    name = Path.home().name if home_name is None else home_name
    markers = list(SCAN_MARKERS)
    if name:
        markers.append(
            ("人間のアカウントの名前（ホームのフォルダの名前）", re.compile(re.escape(name)))
        )
    hits: list[str] = []
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder)
        if path.is_dir() or relative != Path("prompt.md"):
            hits.append(f"{relative}: 材料の prompt.md のほかの物がある")
            if path.is_dir():
                continue
        text = path.read_bytes().decode("utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            found = [label for label, pattern in markers if pattern.search(line)]
            if found:
                hits.append(f"{relative}:{number}: {'・'.join(found)}")
    return hits


# ---------- 起動 ----------


def _load(path: Path) -> tuple[object, str | None]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return None, f"データのファイルを読めない: {exc}"
    except UnicodeDecodeError:
        return None, "データのファイルが UTF-8 でない"
    try:
        return json.loads(text), None
    except json.JSONDecodeError as exc:
        return None, f"JSON として読めない（{exc.lineno} 行目 {exc.colno} 字目: {exc.msg}）"
    except (ValueError, RecursionError) as exc:
        # 桁の多すぎる整数（ValueError）や深すぎる入れ子（RecursionError）。
        return None, f"JSON として読めない（{type(exc).__name__}: {str(exc)[:120]}）"


def _run_stage(action: Callable[[], list[str]]) -> int:
    try:
        lines = action()
    except StageError as exc:
        print(f"止めました。何も書いていません。\n{exc}")
        return 1
    for line in lines:
        print(line)
    return 0


def _blind_lines(
    draft_path: Path, eval_dir: Path, answers: Sequence[Path], search: bool | None
) -> list[str]:
    written = blind(draft_path, eval_dir, answers, random.SystemRandom(), search=search)
    # 依頼の文のひな形は、下書きの版で違う（D66 第5.3節）。取り違えると答えの版が合わない。
    task = EVAL_TASKS[int(_load_draft(draft_path)["format_version"])]
    return [f"書きました: {path}" for path in written] + [
        f"次: in/task.md を assets/{task} から作り、材料の場所を埋める（D51 第20.5節）。"
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="decision_page.py",
        description="確認ページのデータ（JSON）を検査し、通ったときだけ 1 枚の HTML に組み立てる。",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="検査だけをする（<データ.json>）")
    mode.add_argument(
        "--blind",
        action="store_true",
        help="評価担当に渡す物を書く（<下書き.json> <評価のフォルダ>）",
    )
    mode.add_argument(
        "--merge",
        action="store_true",
        help="下書きと評価を合わせる（<下書き.json> <評価のフォルダ> <データ.json>）",
    )
    mode.add_argument("--scan", action="store_true", help="Codex に送るフォルダを調べる")
    parser.add_argument(
        "paths", type=Path, nargs="*", help="<データ.json> <出力.html>、または各命令の引数"
    )
    parser.add_argument(
        "--answers",
        type=Path,
        action="append",
        default=[],
        help="--blind: 評価のフォルダに写す人間の答えの記録（何度でも書ける）",
    )
    search = parser.add_mutually_exclusive_group()
    search.add_argument(
        "--search",
        dest="search",
        action="store_const",
        const=True,
        help="--blind（版 4）: 抜けた問いも探してもらう。1 つの保存先で 1 回まで",
    )
    search.add_argument(
        "--no-search",
        dest="search",
        action="store_const",
        const=False,
        help="--blind（版 4）: 渡した物だけを見てもらう（抜けた問いは探さない）",
    )
    parser.add_argument(
        "--codex-skipped",
        metavar="理由",
        help="--merge: Codex の答えを使わず、特に重要な項目をすべて未評価にする",
    )
    parser.add_argument(
        "--codex-skipped-item",
        metavar="短い名前=理由",
        action="append",
        default=[],
        help="--merge: その項目だけ Codex を未評価にする（何度でも書ける）",
    )
    args = parser.parse_args(argv)
    paths: list[Path] = args.paths
    counts = {"check": 1, "blind": 2, "merge": 3, "scan": 1}
    chosen = next((name for name in counts if getattr(args, name)), None)
    if chosen is None and len(paths) != 2:  # noqa: PLR2004 — <データ.json> <出力.html>
        if len(paths) == 1:
            parser.error("出力先（output）を書くか、--check を付ける")
        parser.error("<データ.json> <出力.html> を書く")
    if chosen is not None and len(paths) != counts[chosen]:
        if chosen == "check" and len(paths) == 2:  # noqa: PLR2004
            parser.error("--check のときは出力先を書かない")
        parser.error(f"--{chosen} の引数は {counts[chosen]} つ")
    if args.answers and chosen != "blind":
        parser.error("--answers は --blind のときだけ書く")
    if args.search is not None and chosen != "blind":
        parser.error("--search と --no-search は --blind のときだけ書く")
    if (args.codex_skipped is not None or args.codex_skipped_item) and chosen != "merge":
        parser.error("--codex-skipped と --codex-skipped-item は --merge のときだけ書く")
    if chosen == "blind":
        return _run_stage(lambda: _blind_lines(paths[0], paths[1], args.answers, args.search))
    if chosen == "merge":
        return _run_stage(
            lambda: merge(
                paths[0],
                paths[1],
                paths[2],
                codex_skipped=args.codex_skipped,
                codex_skipped_items=args.codex_skipped_item,
            )
        )
    if chosen == "scan":
        hits = scan(paths[0])
        if hits:
            print(f"送ってはいけない物の手がかりが {len(hits)} 件あります。送らないでください。")
            for hit in hits:
                print(f" - {hit}")
            return 1
        print("手がかりは見つかりませんでした（成績の数値と 2024 年以降の値は目で確かめる）。")
        return 0
    args.data = paths[0]
    args.output = paths[1] if chosen is None else None

    data, load_error = _load(args.data)
    errors = [load_error] if load_error is not None else check(data)
    if errors:
        print(f"検査に通らない点が {len(errors)} 件あります。ページは作っていません。")
        for error in errors:
            print(f" - {error}")
        return 1
    if args.check:
        print("検査に通りました。")
        return 0
    assert isinstance(data, dict)  # noqa: S101 — check() が物であることを確かめた後
    page = render(data)
    # 既にあるファイルは上書きしない（公開した回のページと、データそのものを守る）。
    try:
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(page)
    except FileExistsError:
        print(f"{args.output} は既にあります。上書きしません。ページは作っていません。")
        return 1
    except OSError as exc:
        print(f"{args.output} に書けません: {exc}。ページは作っていません。")
        return 1
    print(f"検査に通り、{args.output} を作りました。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
