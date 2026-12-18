"""確認ページの中身のデータ（JSON）を検査し、決まった形の 1 枚の HTML に組み立てる（D51 第6節）。

使い方（作業木の根から）:

    uv run python .claude/skills/decision-page/scripts/decision_page.py --check <データ.json>
    uv run python .claude/skills/decision-page/scripts/decision_page.py <データ.json> <出力.html>

- 検査に 1 件でも落ちたらページを作らず、落ちた点をすべて並べて終了コード 1 で終わる。
  型の違う値（配列・物・数など）が入っていても例外で止まらず、検査に落ちた点として並べる。
- 出力先に既にファイルがあれば上書きせず、終了コード 1 で終わる。
- 標準ライブラリだけを使う。`odyssey_fx` を import しない（D51 第6.2節）。
- 見た目は `assets/page.css`、動きは `assets/page.js`・`assets/hot.js` を読み込んで HTML に
  埋め込む。出力は外のファイルを読み込まない 1 つの HTML。
- データの欄の名前・型・必須・取りうる値の正本は D51 第5節。検査の一覧は D51 第6.1節。
"""

from __future__ import annotations

import argparse
import html
import json
import math
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

SKILL_DIR: Final = Path(__file__).resolve().parent.parent
ASSETS_DIR: Final = SKILL_DIR / "assets"

FORMAT_VERSION: Final = 1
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
CONTEXT_FIELDS: Final = frozenset({"title", "lead", "tiles", "figures", "table", "list"})
TILE_FIELDS: Final = frozenset({"num", "cap"})
TABLE_FIELDS: Final = frozenset({"head", "rows"})
GROUP_FIELDS: Final = frozenset({"title", "lead", "items"})
HEAVY_FIELDS: Final = frozenset(
    {"short", "title", "now", "example", "weight", "options", "compare", "reason", "figure"}
)
HEAVY_REQUIRED_TEXT: Final = ("short", "title", "now", "example", "reason", "weight")
OPTION_FIELDS: Final = frozenset({"key", "label", "sub", "rec", "current"})
COMPARE_FIELDS: Final = frozenset({"axis", "cells"})
CELL_FIELDS: Final = frozenset({"mark", "text"})
LIGHT_FIELDS: Final = frozenset({"lead", "items"})
LIGHT_ITEM_FIELDS: Final = frozenset({"key", "title", "note"})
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


class _Checker:
    """データを上から順に検査し、落ちた点を `errors` にためる。"""

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.heavy_count = 0
        self.light_keys: set[str] = set()

    def add(self, message: str) -> None:
        self.errors.append(message)

    # --- 型の小さな道具 ---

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
        self.unknown(page, PAGE_FIELDS, "page")
        for key in ("name", "title", "lead", "search"):
            self.text(page, key, "page", required=True)
        search = page.get("search")
        if isinstance(search, str) and len(search) >= SEARCH_MAX:
            self.add(f"page: search は {SEARCH_MAX} 字未満（今は {len(search)} 字）")
        for key in ("current_label", "other_label", "comment_label"):
            self.text(page, key, "page", required=False)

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
        self.unknown(item, HEAVY_FIELDS, where)
        for key in HEAVY_REQUIRED_TEXT:
            self.text(item, key, where, required=True)
        options = self.items(item, "options", where, required=True)
        if not 2 <= len(options) <= 4:
            self.add(f"{where}: 選択肢は 2〜4 個（今は {len(options)} 個）")
        keys: list[object] = []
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
            rec += self.flag(option, "rec", option_where)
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
        seen: list[str] = []
        for i, raw in enumerate(items, 1):
            where = f"軽い項目 {i}"
            item = self.obj(raw, where)
            if item is None:
                continue
            key = item.get("key")
            if isinstance(key, str):
                where = f"軽い項目 {key}"
            self.unknown(item, LIGHT_ITEM_FIELDS, where)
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
        if len(set(seen)) != len(seen):
            self.add("軽い項目の記号が重なっている")
        return items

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
        self.unknown(data, TOP_FIELDS, "最上位")
        version = data.get("format_version")
        if isinstance(version, bool) or version != FORMAT_VERSION:
            self.add(f"format_version は {FORMAT_VERSION}（今は {_show(version)}）")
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
        light_items = self.light(data)
        if self.heavy_count == 0 and not light_items:
            self.add("決める項目が 1 件も無い（重い項目と軽い項目を合わせて 1 件以上が要る）")
        if "next" in data:
            self.figure(data["next"], "この後の進め方の図")
        self.notes(data)
        return self.errors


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


def _render_figure(fig: dict[str, Any], counter: _Counter, other: str) -> str:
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
        legend.append('<span><span class="pn">1</span>重い項目の番号</span>')
    if "light" in kinds:
        legend.append('<span><span class="pn lt">a</span>軽い項目の記号</span>')
    legend_html = f'<div class="legend">{"".join(legend)}</div>' if legend else ""
    caption = f"<figcaption>図 {counter.take()}. {inline(fig['caption'])}</figcaption>"
    return f"<figure>{body}{legend_html}{caption}</figure>"


# ---------- 項目 ----------


def _render_heavy(
    item: dict[str, Any], number: int, counter: _Counter, other: str, current_label: str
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
    figure = _render_figure(item["figure"], counter, other) if item.get("figure") else ""
    return (
        f'<article class="card" id="{qid}">'
        f'<header><span class="no">{number}</span><h3>{inline(item["title"])}</h3>'
        '<span class="pill state"></span></header>'
        '<dl class="kv">'
        f"<dt>今の状態</dt><dd>{inline(item['now'])}</dd>"
        f"<dt>具体例</dt><dd>{inline(item['example'])}</dd>"
        f"<dt>重い理由</dt><dd>{inline(item['weight'])}</dd>"
        "</dl>"
        f"{figure}"
        f'<div class="opts" role="radiogroup" aria-label="{number} の選択肢">{"".join(opts)}</div>'
        f'<div class="tablewrap"><table class="cmp"><thead><tr><th>観点</th>{head}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table></div>"
        f'<p class="reason"><b>推奨の理由:</b> {inline(item["reason"])}</p>'
        f'<label class="cm" for="{qid}-note">コメント（任意）<input type="text" id="{qid}-note">'
        "</label>"
        "</article>"
    )


def _render_light(items: Sequence[dict[str, Any]]) -> str:
    rows = []
    for it in items:
        key = esc(it["key"])
        rows.append(
            f'<div class="row"><span class="k">{key}</span>'
            f"<span><b>{inline(it['title'])}</b><br>"
            f'<span class="muted small">{inline(it["note"])}</span></span>'
            f'<label class="chg" for="l{key}-chg"><input type="checkbox" id="l{key}-chg">'
            "変える</label>"
            f'<span class="how"><input type="text" id="l{key}-how" '
            f'aria-label="{key} をどう変えるか" placeholder="どう変えるか"></span></div>'
        )
    return '<div class="light">' + "".join(rows) + "</div>"


def _render_context(section: dict[str, Any], counter: _Counter, other: str, index: int) -> str:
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
        parts.append(_render_figure(fig, counter, other))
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

DEFAULT_OTHER_LABEL: Final = "Claude と道具の番"
DEFAULT_CURRENT_LABEL: Final = "今の実装"
DEFAULT_COMMENT_LABEL: Final = "全体へのコメント（任意）"
DEFAULT_LIGHT_LEAD: Final = (
    "変えたいものだけ「変える」に印を付けてください。印が無ければ、このまま進めます。"
)
HEAVY_LEAD_SUFFIX: Final = (
    "重い項目は、何も選んでいない状態で始めています。"
    "比較表の印は ◎ 良い、○ 問題なし、△ 弱い、× 合わない。"
)


def render(data: dict[str, Any]) -> str:
    """検査に通ったデータを 1 枚の HTML にする。同じデータからは同じ文字列ができる。"""
    css = (ASSETS_DIR / "page.css").read_text(encoding="utf-8")
    page_js = (ASSETS_DIR / "page.js").read_text(encoding="utf-8")
    hot = (ASSETS_DIR / "hot.js").read_text(encoding="utf-8").strip()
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
    conclusion = "".join(f"<li>{inline(c)}</li>" for c in data["conclusion"])
    out.append(f'<div class="conclusion"><h4>結論</h4><ol>{conclusion}</ol></div>')
    out.append(f'<p class="todo">{inline(data["ask"])}</p>')
    for fig in data["overview"]:
        out.append(_render_figure(fig, counter, other))
    out.append("</section>")

    for i, section in enumerate(data.get("context", []), 1):
        out.append(_render_context(section, counter, other, i))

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
            lead = (lead + " " if lead else "") + HEAVY_LEAD_SUFFIX
        if lead:
            out.append(f'<p class="muted">{inline(lead)}</p>')
        for item in group["items"]:
            number += 1
            out.append(_render_heavy(item, number, counter, other, current_label))
            cfg_heavy.append({"id": f"q{number}", "short": item["short"]})
        out.append("</section>")

    light = data.get("light", {})
    light_items = light.get("items", [])
    if light_items:
        out.append(
            f'<section aria-labelledby="light"><h2 id="light">軽い確認 {len(light_items)} 件</h2>'
        )
        out.append(f'<p class="muted">{inline(light.get("lead", DEFAULT_LIGHT_LEAD))}</p>')
        out.append(_render_light(light_items))
        out.append("</section>")

    if data.get("next"):
        out.append('<section aria-labelledby="next"><h2 id="next">この後の進め方</h2>')
        out.append(_render_figure(data["next"], counter, other))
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


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="decision_page.py",
        description="確認ページのデータ（JSON）を検査し、通ったときだけ 1 枚の HTML に組み立てる。",
    )
    parser.add_argument("--check", action="store_true", help="検査だけをする（HTML を作らない）")
    parser.add_argument("data", type=Path, help="ページのデータ（JSON）")
    parser.add_argument("output", type=Path, nargs="?", help="組み立てた HTML の出力先")
    args = parser.parse_args(argv)
    if not args.check and args.output is None:
        parser.error("出力先（output）を書くか、--check を付ける")
    if args.check and args.output is not None:
        parser.error("--check のときは出力先を書かない")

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
