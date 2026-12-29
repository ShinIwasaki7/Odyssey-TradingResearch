"""外部知識の要約の書式と量の検査（D47 §4.1・§4.2・§4.4・§4.5、実装 PR 2）。

保存先は版管理の中の `research/knowledge/`（決定 D47-P7）。1 本 1 ファイルで、名前は
`<識別子>.md`（識別子は `k-` で始まる）。保存先には要約のほかに `README.md`（保存先の説明と書式の
テンプレート）と `.gitkeep` だけを置ける。元の資料のファイル（本の写し・保存したページ）は置かない。

1 本のファイルは、`---` の行で囲んだ前付け（YAML）と、本文の 3 つの節（`## 要点`・`## 仕組み`・
`## 当てはまらない条件`。この順）からなる。前付けの項目（D47 §4.1 の表。字句は本 PR の仮置き）:

- `id`: 識別子（ファイル名と同じ）。`title`: 題。
- `source`: 出典。`author`（著者）・`title`（資料の題）・`publisher`（出版元か掲載先）・
  `year`（発行年。整数）・`section`（章や節）・任意の `url`（文字として書く。ツールはつながない）。
- `acquisition`: 入手の仕方。`OWN_BOOK`（人間が持っている本）・`SAVED_FILE`（人間がブラウザで
  保存したファイル）・`HUMAN_EXCERPT`（人間が書き写した抜粋）。
- `terms_check`: 利用条件を確かめたか。`status`（`CONFIRMED` 人間が確かめた／`UNCONFIRMED` 未確認）
  と `note`（何を確かめたか）。
- `idea_kinds`: 対応する種類（カードの種類の札の語彙の 1 つ以上。D47 §5.1）。
- `buildable`: 今の部品で書けるか。`status`（`YES` 書ける・`NO` 書けない）と、`NO` なら `missing`
  （足りない部品を普通のトレードの言葉で）。一部だけ書ける資料は `NO` と足りない部品の文で表す
  （人間の決定 2026-12-18。D47 第11.3節の PR2-3）。
- `drafted_by`: 案を書いた者。`HUMAN`・`SUMMARY_WRITER`（承認は PR の merge で、状態の項目は
  持たない）。

検査すること（D47 §4.4。内容の正しさは見ない）:

1. 前付けの項目がそろい、余計な項目が無く、語彙が合う。識別子がファイル名と同じ。
2. 発行年が 2023 年以前（決定 D47-4）。
3. 利用条件が未確認（`UNCONFIRMED`）なら不合格（未確認のものは承認しない。D47 §4.1）。
4. ファイルのどこにも 2024〜2099 年の年の語が無い（見落としの網で、完全ではない）。
5. 本文（3 つの節）に数字が無い（外部の文献の成績の数値を書かない方針。D47 §4.2）。
6. 1 本の字数が 2,000 字以内、要約集の全体が 20 本・合計 30,000 字以内（決定 D47-P8）。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import yaml

from tools.ops.hypothesis_cards.card import IDEA_KINDS, has_digit

__all__ = [
    "ACQUISITIONS",
    "BODY_SECTIONS",
    "BUILDABLE",
    "DRAFTERS",
    "KNOWLEDGE_DIR",
    "LATEST_YEAR",
    "MAX_CHARS",
    "MAX_SUMMARIES",
    "MAX_TOTAL_CHARS",
    "PLACE_FILES",
    "SUMMARY_ID",
    "SUMMARY_PATH",
    "TERMS",
    "PlaceResult",
    "char_count",
    "check_place",
    "check_summary",
    "later_year_words",
]

#: 要約集の保存先（版管理の中。決定 D47-P7）。
KNOWLEDGE_DIR: Final = "research/knowledge"
#: 要約の識別子（`k-` と英小文字・数字・`-` の 3〜40 字。本 PR の仮置き）。
SUMMARY_ID: Final = re.compile(r"k-[a-z0-9][a-z0-9-]{2,39}")
#: 版管理の中の要約のパス（Voyager Research Engine が発想役のエージェント入力用ディレクトリに
#: 写すのはこの形のファイルだけ）。
SUMMARY_PATH: Final = re.compile(rf"{KNOWLEDGE_DIR}/(?P<id>{SUMMARY_ID.pattern})\.md")
#: 保存先に置いてよい、要約でないファイル（保存先の説明と書式のテンプレート・空の印）。
#: エージェント入力用ディレクトリには写さない。
PLACE_FILES: Final = frozenset({"README.md", ".gitkeep"})

#: 発行年の上限（決定 D47-4: 発行が 2023 年以前の資料だけ）。
LATEST_YEAR: Final = 2023
#: 発行年の下限（形の検査。年でない数を弾くための値で、資料の古さの基準ではない）。
EARLIEST_YEAR: Final = 1800
#: 量の上限（決定 D47-P8。発想役が一度に読む量を抑える出発点の値で、根拠から導いた値ではない）。
MAX_CHARS: Final = 2000
MAX_SUMMARIES: Final = 20
MAX_TOTAL_CHARS: Final = 30000

#: 入手の仕方（D47 §4.1）。英字の値 → 人に見せる名前。
ACQUISITIONS: Final[Mapping[str, str]] = {
    "OWN_BOOK": "人間が持っている本",
    "SAVED_FILE": "人間がブラウザで保存したファイル",
    "HUMAN_EXCERPT": "人間が書き写した抜粋",
}
#: 利用条件を確かめたか（D47 §4.1）。`UNCONFIRMED` は書けるが、検査で不合格（承認しない）。
TERMS: Final[Mapping[str, str]] = {
    "CONFIRMED": "人間が確かめた",
    "UNCONFIRMED": "未確認",
}
#: 今の部品で書けるか（D47 §4.1 の表どおり 2 つ。一部だけ書ける資料は `NO` と足りない部品の文で
#: 表す。人間の決定 2026-12-18。D47 第11.3節の PR2-3）。
BUILDABLE: Final[Mapping[str, str]] = {
    "YES": "書ける",
    "NO": "書けない",
}
#: 案を書いた者（D47 §4.1・§4.3、決定 D47-3）。
DRAFTERS: Final[Mapping[str, str]] = {
    "HUMAN": "人間",
    "SUMMARY_WRITER": "要約の書き手",
}
#: 本文の 3 つの節（D47 §4.1。この順に 1 つずつ）。
BODY_SECTIONS: Final = ("要点", "仕組み", "当てはまらない条件")

_FRONT_KEYS: Final = (
    "id",
    "title",
    "source",
    "acquisition",
    "terms_check",
    "idea_kinds",
    "buildable",
    "drafted_by",
)
_SOURCE_KEYS: Final = ("author", "title", "publisher", "year", "section")
_SOURCE_OPTIONAL: Final = ("url",)
_HEADING: Final = re.compile(r"^(#{1,6})[ \t]+(?P<text>.*?)[ \t]*$")
_BOOL_TAG: Final = "tag:yaml.org,2002:bool"
_TIMESTAMP_TAG: Final = "tag:yaml.org,2002:timestamp"


class _FrontLoader(yaml.SafeLoader):
    """前付けの読み方。YAML 1.1 の `YES`・`NO`・`on`・`off` を真偽値にせず、日付らしい値も日付に
    変換せず、文字列のまま読む。

    `buildable.status: YES` を引用符なしで書いても語彙の文字列として読む（Codex 1 巡目）。
    真偽値として読むのは `true`・`false` だけ（YAML 1.2 と同じ）。日付の変換は、`2012-02-30` の
    ような書き間違いで例外になるので外す（前付けに日付の欄は無い。Codex 4 巡目）。
    """


_FrontLoader.yaml_implicit_resolvers = {
    first: [(tag, regex) for tag, regex in resolvers if tag not in (_BOOL_TAG, _TIMESTAMP_TAG)]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_FrontLoader.add_implicit_resolver(
    _BOOL_TAG, re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)

#: 2024〜2099 年の年の語（D47 §4.4。NFKC で全角の数字をそろえてから当てる。見落としの網）。
#: 算用数字の 4 桁（前後が数字でないもの）、漢数字の「二〇二四」の形、令和 6 年（2024 年）以降。
_LATER_YEARS: Final = (
    re.compile(r"(?<![0-9])20(?:2[4-9]|[3-9][0-9])(?![0-9])"),
    re.compile(r"二〇(?:二[四五六七八九]|[三四五六七八九][〇一二三四五六七八九])"),
    re.compile(
        r"令和[ \t]*(?:[6-9]|[1-9][0-9]|[六七八九]|十[一二三四五六七八九]?|[二三四五六七八九]十)"
    ),
)


def char_count(text: str) -> int:
    """字数（ファイル全体の Unicode の文字の数。前付け・空白・改行を含む。本 PR の仮置き）。"""
    return len(text)


def later_year_words(text: str) -> list[str]:
    """`text` の中の 2024〜2099 年の年の語（見つかった字面。重なりは除く）。"""
    normalized = unicodedata.normalize("NFKC", text)
    found: list[str] = []
    for pattern in _LATER_YEARS:
        for matched in pattern.finditer(normalized):
            if matched.group(0) not in found:
                found.append(matched.group(0))
    return found


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _split(text: str) -> tuple[str, str] | None:
    """前付けの YAML の文と本文。`---` の行で囲んだ前付けが無ければ `None`。"""
    lines = text.split("\n")
    if lines[0] != "---":
        return None
    for index in range(1, len(lines)):
        if lines[index] == "---":
            return "\n".join(lines[1:index]), "\n".join(lines[index + 1 :])
    return None


def _one_of(value: object, vocabulary: Mapping[str, str], where: str) -> list[str]:
    if isinstance(value, str) and value in vocabulary:
        return []
    return [f"`{where}`: 語彙の外（{value!r}。{'・'.join(vocabulary)} のどれか）"]


def _mapping(
    value: object, where: str, required: Sequence[str], optional: Sequence[str] = ()
) -> tuple[Mapping[str, object], list[str]]:
    if not isinstance(value, Mapping):
        return {}, [f"`{where}`: 項目の並び（mapping）でない"]
    problems = [f"`{where}.{key}`: 無い" for key in required if key not in value]
    extra = sorted(str(key) for key in value if key not in (*required, *optional))
    problems += [f"`{where}.{key}`: 書式に無い項目" for key in extra]
    return value, problems


def _check_front(raw: str, stem: str) -> list[str]:
    try:
        front = yaml.load(raw, Loader=_FrontLoader)  # noqa: S506 - SafeLoader の子（安全な読み方）
    except (yaml.YAMLError, ValueError, TypeError, RecursionError):
        # 読み込みの途中の例外は、どれも検査の結果（不合格）に変える。検査のコマンドを止めない。
        return ["前付けが YAML として読めない"]
    data, problems = _mapping(front, "前付け", _FRONT_KEYS)
    if not data:
        return problems
    if data.get("id") != stem:
        problems.append(f"`id`: ファイル名の識別子 {stem!r} と違う（{data.get('id')!r}）")
    if "title" in data and not _text(data["title"]):
        problems.append("`title`: 空")
    if "source" in data:
        source, found = _mapping(data["source"], "source", _SOURCE_KEYS, _SOURCE_OPTIONAL)
        problems += found
        for key in ("author", "title", "publisher", "section"):
            if key in source and not _text(source[key]):
                problems.append(f"`source.{key}`: 空")
        if "url" in source and not _text(source["url"]):
            problems.append("`source.url`: 空（無いなら項目ごと書かない）")
        if "year" in source:
            year = source["year"]
            if not isinstance(year, int) or isinstance(year, bool):
                problems.append(f"`source.year`: 発行年の整数でない（{year!r}）")
            elif year > LATEST_YEAR:
                problems.append(
                    f"`source.year`: 発行が {LATEST_YEAR} 年より後（発行が {LATEST_YEAR} 年以前の"
                    "資料だけ。決定 D47-4）"
                )
            elif year < EARLIEST_YEAR:
                problems.append(f"`source.year`: 発行年として読めない（{year}）")
    if "acquisition" in data:
        problems += _one_of(data["acquisition"], ACQUISITIONS, "acquisition")
    if "terms_check" in data:
        terms, found = _mapping(data["terms_check"], "terms_check", ("status", "note"))
        problems += found
        if "status" in terms:
            problems += _one_of(terms["status"], TERMS, "terms_check.status")
            if terms["status"] == "UNCONFIRMED":
                problems.append(
                    "`terms_check.status`: 利用条件が未確認（未確認のものは承認しない。D47 §4.1）"
                )
        if "note" in terms and not _text(terms["note"]):
            problems.append("`terms_check.note`: 空")
    if "idea_kinds" in data:
        kinds = data["idea_kinds"]
        if not isinstance(kinds, list) or not kinds:
            problems.append("`idea_kinds`: 1 つ以上の並びでない")
        else:
            for kind in kinds:
                problems += _one_of(kind, IDEA_KINDS, "idea_kinds")
            if len({str(kind) for kind in kinds}) != len(kinds):
                problems.append("`idea_kinds`: 同じ種類が 2 回ある")
    if "buildable" in data:
        buildable, found = _mapping(data["buildable"], "buildable", ("status",), ("missing",))
        problems += found
        status = buildable.get("status")
        if "status" in buildable:
            problems += _one_of(status, BUILDABLE, "buildable.status")
        # 型の違う値（並びなど）でも例外にせず、語彙の外として上で落とす（Codex 2 巡目）。
        if status == "NO" and not _text(buildable.get("missing")):
            problems.append("`buildable.missing`: 書けないのに、足りない部品の文が無い")
        if status == "YES" and "missing" in buildable:
            problems.append("`buildable.missing`: 書けるのに足りない部品の文がある")
    if "drafted_by" in data:
        problems += _one_of(data["drafted_by"], DRAFTERS, "drafted_by")
    return problems


def _check_body(body: str) -> list[str]:
    problems: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    before: list[str] = []
    for line in body.split("\n"):
        matched = _HEADING.match(line)
        if matched is not None:
            level = len(matched.group(1))
            title = matched["text"]
            if level != 2 or title not in BODY_SECTIONS:
                problems.append(f"本文: 書式に無い見出し {line.strip()!r}")
                continue
            sections.append((title, []))
        elif sections:
            sections[-1][1].append(line)
        else:
            before.append(line)
    if any(line.strip() for line in before):
        problems.append("本文: 最初の見出しの前に文がある")
    titles = tuple(title for title, _ in sections)
    if titles != BODY_SECTIONS:
        problems.append(
            f"本文: 節が {'・'.join(BODY_SECTIONS)} の 3 つ（この順に 1 つずつ）でない"
            f"（{'・'.join(titles) or 'なし'}）"
        )
    for title, lines in sections:
        if not any(line.strip() for line in lines):
            problems.append(f"本文: 節「{title}」が空")
    if has_digit(body):
        problems.append("本文: 数字がある（外部の文献の成績の数値などを書かない。D47 §4.2）")
    return problems


def check_summary(name: str, text: str) -> list[str]:
    """要約 1 本（ファイル名 `name` と中身 `text`）の食い違いの一覧（空なら合格）。"""
    matched = re.fullmatch(rf"(?P<id>{SUMMARY_ID.pattern})\.md", name)
    if matched is None:
        return [f"ファイル名が `k-<英小文字・数字・->.md` の形でない（{name!r}）"]
    problems: list[str] = []
    if "sealed" in name:
        # Voyager Research Engine のエージェント入力用ディレクトリの守りは名前に `sealed` を
        # 含むものを封印データとして止める（D25 §5.2）。その名前の要約が main に入ると発想役の
        # エージェント入力用ディレクトリを作れなくなるので、先に落とす。
        problems.append(
            "ファイル名に `sealed` を含む（エージェント入力用ディレクトリの守りが封印データの"
            "名前として止める）"
        )
    # 手で保存したファイルの改行（CRLF・CR）と先頭の BOM は、区切りと見出しの判定の前にそろえる
    # （Codex 3 巡目）。字数はファイルのまま数える（発想役が読むバイト列の量のため）。
    normalized = text.removeprefix("﻿").replace("\r\n", "\n").replace("\r", "\n")
    split = _split(normalized)
    if split is None:
        problems.append("前付け（`---` の行で囲んだ YAML）が無い")
    else:
        front, body = split
        problems += _check_front(front, matched["id"])
        problems += _check_body(body)
    years = later_year_words(text)
    if years:
        problems.append(f"2024 年以降の年の語がある（{'・'.join(years)}。D47 §4.2・§4.4）")
    count = char_count(text)
    if count > MAX_CHARS:
        problems.append(f"字数が上限を超える（{count} 字。1 本 {MAX_CHARS} 字以内。D47-P8）")
    return problems


@dataclass(frozen=True, slots=True)
class PlaceResult:
    """保存先の検査の結果。`problems` はファイルごと、`overall` は保存先の全体の食い違い。"""

    summaries: int
    total_chars: int
    problems: Mapping[str, tuple[str, ...]]
    overall: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return not self.overall and not any(self.problems.values())


def check_place(directory: Path) -> PlaceResult:
    """保存先のディレクトリ（`research/knowledge/`）の全部を検査する。無ければ 0 本で合格。"""
    problems: dict[str, tuple[str, ...]] = {}
    overall: list[str] = []
    summaries = 0
    total = 0
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        return PlaceResult(0, 0, {}, ("保存先がディレクトリでない",))
    if not directory.exists():
        return PlaceResult(0, 0, {}, ())
    for path in sorted(directory.iterdir(), key=lambda item: item.name):
        name = path.name
        if path.is_symlink() or not path.is_file():
            problems[name] = ("保存先にファイルでないもの（ディレクトリ・リンク）がある",)
            continue
        if name in PLACE_FILES:
            continue
        try:
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            problems[name] = ("UTF-8 の文字として読めない（元の資料のファイルは置かない）",)
            continue
        found = check_summary(name, text)
        if re.fullmatch(rf"{SUMMARY_ID.pattern}\.md", name) is None:
            # 要約の名前でないファイル（元の資料の写しなど）は数えずに不合格にする。
            problems[name] = tuple(found)
            continue
        summaries += 1
        total += char_count(text)
        if found:
            problems[name] = tuple(found)
    if summaries > MAX_SUMMARIES:
        overall.append(
            f"要約が多すぎる（{summaries} 本。全体 {MAX_SUMMARIES} 本以内。決定 D47-P8）"
        )
    if total > MAX_TOTAL_CHARS:
        overall.append(
            f"合計の字数が上限を超える（{total} 字。全体 {MAX_TOTAL_CHARS} 字以内。決定 D47-P8）"
        )
    return PlaceResult(summaries, total, problems, tuple(overall))
