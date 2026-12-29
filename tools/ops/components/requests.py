"""足りない部品の一覧の正本の形・検査・数え方・候補の規則（D49 §5.5・§5.7、実装 PR 2）。

正本は `docs/components/requests.yaml`（決定 D49-4）。形（PR 2 の選択 1・6。英字の名前と語彙は
D49 第8.1節の 6 で実装に委ねられた細部）::

    schema_version: 1
    items:
      - id: R-0001                     # 項目の識別子（R- と 4 桁）
        name: RSI（相対力指数）          # 普通の名前（数字なし）
        state: requested               # 状態（下の STATES。D49 表 2 の S1〜S8）
        expected_type: catalog_only    # 型の見込み（下の EXPECTED_TYPES。選択 7）
        blocked_by: …                  # 任意。止めているもの（数字なし。選択 1 = A）
        dates:                         # 4 つの日付（通知 14。requested は必須）
          requested: "2026-12-21"
          selected: …                  # 任意
          spec_go: …                   # 任意
          pr_merged: …                 # 任意
        questions: 2                   # 任意。この部品で人間に出した問いの件数（通知 14）
        answer_rounds: 2               # 任意。この部品で人間が答えた回数（決定 D49-14）
        combined_into: R-0002          # state が combined のときだけ（まとめた先）
        declined_reason: …             # state が declined のときだけ（数字なし）
        requests:                      # 求めの記録（通知 8 の 6 項目。1 件以上）
          - source: ideator            # 出どころ（下の SOURCES）
            source_id: ideator-20261221T010500Z   # 元をたどれる識別子
            date: "2026-12-21"         # 求めが出た日（UTC）
            missing: …                 # 足りない部品（普通のトレードの言葉。数字なし）
            purpose: …                 # 任意。何に使いたいか（1 文。数字なし）
            alternative: …             # 任意。今の部品で書ける近いもの（数字なし）

- **求めた回数**はファイルに書かず、出どころの識別子の数から数える（同じ識別子は 1。まとめた項目の
  求めは、まとめた先に数える。D49 の通知 8、選択 6）。
- **自由文**（`name`・`blocked_by`・`declined_reason`・`missing`・`purpose`・`alternative`）は、空で
  なく、数字が無く（カードの自由文と同じ `has_digit`。D49 第8.1節の 6）、制御文字が無く、
  `TEXT_LIMIT` 字以内。
- **候補の規則**（決定 D49-4）: 状態が「求めあり」・型の見込みが「カタログだけで足せる見込み」・
  止めているものが無い項目のうち、求めた回数が一番多いもの。同じなら早く求められた方、それも同じなら
  識別子の順。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from tools.ops.hypothesis_cards.card import has_digit

__all__ = [
    "EXPECTED_TYPES",
    "REQUESTS_PATH",
    "SHOWN_STATES",
    "SOURCES",
    "STATES",
    "TEXT_LIMIT",
    "Item",
    "Record",
    "RequestList",
    "candidate",
    "check_text",
    "parse_requests",
    "read_requests",
]

#: 正本の保存先（リポジトリのルートディレクトリから。決定 D49-4）。
REQUESTS_PATH: Final = "docs/components/requests.yaml"
#: 自由文の長さの上限（文字。発想役の書けない種類の文・分析役の部品の文と同じ値）。
TEXT_LIMIT: Final = 200
#: 状態（D49 表 2 の S1〜S8 → 英字の値と、ページの「どこまで」の言葉）。
STATES: Final[Mapping[str, str]] = {
    "requested": "求めあり",
    "selected": "仕様票を書く",
    "spec_review": "仕様票の確認",
    "implementing": "実装中",
    "usable": "使える",
    "long_road": "長い道へ",
    "declined": "見送り",
    "combined": "まとめた",
}
#: ページの表に出す状態（使える・見送り・まとめたは出さない。選択 9）。
SHOWN_STATES: Final = ("requested", "selected", "spec_review", "implementing", "long_road")
#: 型の見込み（選択 7）。候補になるのは `catalog_only` だけ。
EXPECTED_TYPES: Final[Mapping[str, str]] = {
    "catalog_only": "カタログだけで足せる見込み",
    "long_road": "長い道の見込み",
    "unknown": "まだ分からない",
}
#: 求めの出どころ（D49 §5.5 の求めの記録の項目「出どころ」）。
SOURCES: Final[Mapping[str, str]] = {
    "ideator": "発想役",
    "card_writer": "カードの書き手",
    "analyst": "分析役",
    "human": "人間",
    "implementer": "実装担当",
}

_ID: Final = re.compile(r"R-[0-9]{4}")
_SOURCE_ID: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:#/-]{0,99}")
_DAY: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_SPACE: Final = re.compile(r"\s+")
_TOP_KEYS: Final = frozenset({"schema_version", "items"})
_ITEM_REQUIRED: Final = ("id", "name", "state", "expected_type", "dates", "requests")
_ITEM_OPTIONAL: Final = (
    "blocked_by",
    "questions",
    "answer_rounds",
    "combined_into",
    "declined_reason",
)
_DATE_KEYS: Final = ("requested", "selected", "spec_go", "pr_merged")
_RECORD_REQUIRED: Final = ("source", "source_id", "date", "missing")
_RECORD_OPTIONAL: Final = ("purpose", "alternative")


@dataclass(frozen=True, slots=True)
class Record:
    """求めの記録 1 件（D49 §5.5 の 6 項目）。"""

    source: str
    source_id: str
    date: str
    missing: str
    purpose: str | None = None
    alternative: str | None = None


@dataclass(frozen=True, slots=True)
class Item:
    """一覧の項目 1 つ（同じ部品と読める求めをまとめた物）。"""

    id: str
    name: str
    state: str
    expected_type: str
    dates: Mapping[str, str]
    records: tuple[Record, ...]
    blocked_by: str | None = None
    questions: int | None = None
    answer_rounds: int | None = None
    combined_into: str | None = None
    declined_reason: str | None = None


@dataclass(frozen=True, slots=True)
class RequestList:
    """検査に通った正本。"""

    items: tuple[Item, ...]

    def item(self, item_id: str) -> Item:
        return next(item for item in self.items if item.id == item_id)

    def counted_records(self, item: Item) -> tuple[Record, ...]:
        """その項目に数える求めの記録（自分の記録と、その項目にまとめた項目の記録）。"""
        combined = [other for other in self.items if other.combined_into == item.id]
        return item.records + tuple(record for other in combined for record in other.records)

    def count(self, item: Item) -> int:
        """求めた回数（出どころの識別子の数。同じ識別子は 1。通知 8）。"""
        return len({record.source_id for record in self.counted_records(item)})

    def first_date(self, item: Item) -> str:
        """一番早く求められた日（数える記録の中で）。"""
        return min(record.date for record in self.counted_records(item))

    def order_key(self, item: Item) -> tuple[int, str, str]:
        """並びの鍵: 求めた回数の多い順、同じなら早く求められた順、それも同じなら識別子の順。"""
        return (-self.count(item), self.first_date(item), item.id)


def check_text(value: object, where: str) -> tuple[str | None, str | None]:
    """自由文を検査する（合えば `(空白をまとめた文, None)`、違えば `(None, 問題)`）。"""
    if not isinstance(value, str):
        return None, f"{where}: 文字列でない"
    if any(
        unicodedata.category(character) in {"Cc", "Zl", "Zp", "Cs"} and character not in "\n\t"
        for character in value
    ):
        return None, f"{where}: 制御文字を含む"
    text = _SPACE.sub(" ", value).strip()
    if not text:
        return None, f"{where}: 空"
    if has_digit(text):
        return None, f"{where}: 数字がある（成績の数値が混ざらないよう、自由文には数字を書かない）"
    if len(text) > TEXT_LIMIT:
        return None, f"{where}: {TEXT_LIMIT} 字を超える"
    return text, None


def _vocab(value: object, vocab: Mapping[str, str], where: str, problems: list[str]) -> None:
    """語彙の欄を検査する（文字列でない値は、語彙と照合する前に落とす。PR #525 の Codex
    2 巡目）。"""
    if not isinstance(value, str):
        problems.append(f"{where}: 文字列でない")
    elif value not in vocab:
        problems.append(f"{where}: 語彙（{' / '.join(vocab)}）の外")


def _day(value: object, where: str, problems: list[str]) -> str | None:
    text = value.isoformat() if isinstance(value, date) else value
    if not isinstance(text, str) or _DAY.fullmatch(text) is None:
        problems.append(f"{where}: 日付（YYYY-MM-DD）でない")
        return None
    try:
        date.fromisoformat(text)
    except ValueError:
        problems.append(f"{where}: 日付（YYYY-MM-DD）でない")
        return None
    return text


def _keys(
    data: Mapping[str, Any], required: Sequence[str], optional: Sequence[str], where: str
) -> list[str]:
    problems = [f"{where}.{key}: 必須の項目が無い" for key in required if key not in data]
    problems += [
        f"{where}.{key}: 書式に無い項目"
        for key in data
        if key not in required and key not in optional
    ]
    return problems


def _optional_text(
    data: Mapping[str, Any], key: str, where: str, problems: list[str]
) -> str | None:
    if key not in data:
        return None
    text, problem = check_text(data[key], f"{where}.{key}")
    if problem is not None:
        problems.append(problem)
    return text


def _optional_count(
    data: Mapping[str, Any], key: str, where: str, problems: list[str]
) -> int | None:
    """任意の数の欄を読む（0 以上の整数。真偽値は数とみなさない）。"""
    if key not in data:
        return None
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        problems.append(f"{where}.{key}: 0 以上の整数でない")
        return None
    return value


def _record(raw: object, where: str, problems: list[str]) -> Record | None:
    if not isinstance(raw, dict):
        problems.append(f"{where}: mapping でない")
        return None
    found = _keys(raw, _RECORD_REQUIRED, _RECORD_OPTIONAL, where)
    if found:
        problems += found
        return None
    before = len(problems)
    source = raw["source"]
    _vocab(source, SOURCES, f"{where}.source", problems)
    source_id = raw["source_id"]
    if not isinstance(source_id, str) or _SOURCE_ID.fullmatch(source_id) is None:
        problems.append(f"{where}.source_id: 識別子（英数字と . _ : # / -、100 字まで）でない")
    day = _day(raw["date"], f"{where}.date", problems)
    missing, problem = check_text(raw["missing"], f"{where}.missing")
    if problem is not None:
        problems.append(problem)
    purpose = _optional_text(raw, "purpose", where, problems)
    alternative = _optional_text(raw, "alternative", where, problems)
    if len(problems) != before or day is None or missing is None:
        return None
    return Record(str(source), str(source_id), day, missing, purpose, alternative)


def _item(raw: object, where: str, problems: list[str]) -> Item | None:
    if not isinstance(raw, dict):
        problems.append(f"{where}: mapping でない")
        return None
    found = _keys(raw, _ITEM_REQUIRED, _ITEM_OPTIONAL, where)
    if found:
        problems += found
        return None
    before = len(problems)
    item_id = raw["id"]
    if not isinstance(item_id, str) or _ID.fullmatch(item_id) is None:
        problems.append(f"{where}.id: 識別子（R- と 4 桁）でない")
    name, problem = check_text(raw["name"], f"{where}.name")
    if problem is not None:
        problems.append(problem)
    state = raw["state"]
    _vocab(state, STATES, f"{where}.state", problems)
    expected = raw["expected_type"]
    _vocab(expected, EXPECTED_TYPES, f"{where}.expected_type", problems)
    dates: dict[str, str] = {}
    raw_dates = raw["dates"]
    if not isinstance(raw_dates, dict):
        problems.append(f"{where}.dates: mapping でない")
    else:
        dates_problems = _keys(raw_dates, ("requested",), _DATE_KEYS[1:], f"{where}.dates")
        problems += dates_problems
        if not dates_problems:
            for key in _DATE_KEYS:
                if key in raw_dates:
                    day = _day(raw_dates[key], f"{where}.dates.{key}", problems)
                    if day is not None:
                        dates[key] = day
    records: list[Record] = []
    raw_records = raw["requests"]
    if not isinstance(raw_records, list) or not raw_records:
        problems.append(f"{where}.requests: 1 件以上の並びでない")
    else:
        for index, raw_record in enumerate(raw_records):
            record = _record(raw_record, f"{where}.requests[{index}]", problems)
            if record is not None:
                records.append(record)
    blocked_by = _optional_text(raw, "blocked_by", where, problems)
    declined_reason = _optional_text(raw, "declined_reason", where, problems)
    questions = _optional_count(raw, "questions", where, problems)
    answer_rounds = _optional_count(raw, "answer_rounds", where, problems)
    combined_into = raw.get("combined_into")
    if "combined_into" in raw and (
        not isinstance(combined_into, str) or _ID.fullmatch(combined_into) is None
    ):
        problems.append(f"{where}.combined_into: 項目の識別子でない")
    if (state == "combined") != ("combined_into" in raw):
        problems.append(f"{where}.combined_into: 状態が combined のときだけ、必ず書く")
    if (state == "declined") != ("declined_reason" in raw):
        problems.append(f"{where}.declined_reason: 状態が declined のときだけ、必ず書く")
    if len(problems) != before or name is None:
        return None
    return Item(
        id=str(item_id),
        name=name,
        state=str(state),
        expected_type=str(expected),
        # 凍結した型の中身も変えられないようにする（検査に通った後で日付を書き換えられない）。
        dates=MappingProxyType(dict(dates)),
        records=tuple(records),
        blocked_by=blocked_by,
        questions=questions,
        answer_rounds=answer_rounds,
        combined_into=combined_into if isinstance(combined_into, str) else None,
        declined_reason=declined_reason,
    )


def parse_requests(text: str, *, name: str = REQUESTS_PATH) -> tuple[RequestList | None, list[str]]:
    """正本の本文を検査する（合えば `(一覧, [])`、違えば `(None, 問題の並び)`）。"""
    try:
        data = load_yaml_mapping(Path(name), text=text)
    except ConfigError as exc:
        return None, [f"YAML として読めない: {exc}"]
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        # YAML の読み込みの途中の値の構築（引用符の無い不正な日付・`!!int abc` など）と、とても深い
        # 入れ子は `ConfigError` に包まれずに出る。これも問題の一覧にする（PR #525 の
        # Codex 3 巡目）。
        return None, [f"YAML として読めない: {type(exc).__name__}: {exc}"]
    problems: list[str] = []
    if set(data) != _TOP_KEYS:
        return None, ["最上位の項目が schema_version と items でない"]
    version = data["schema_version"]
    if isinstance(version, bool) or version != 1:
        problems.append("schema_version: 1 でない")
    raw_items = data["items"]
    if not isinstance(raw_items, list):
        return None, [*problems, "items: 並びでない"]
    items: list[Item] = []
    for index, raw_item in enumerate(raw_items):
        item = _item(raw_item, f"items[{index}]", problems)
        if item is not None:
            items.append(item)
    if problems:
        return None, problems
    ids = [item.id for item in items]
    problems += [
        f"id {item_id}: 2 つある" for item_id in sorted({i for i in ids if ids.count(i) > 1})
    ]
    known = {item.id: item for item in items}
    for item in items:
        if item.combined_into is None:
            continue
        target = known.get(item.combined_into)
        if target is None or target.id == item.id:
            problems.append(f"{item.id}.combined_into: 一覧にあるほかの項目でない")
        elif target.state == "combined":
            problems.append(f"{item.id}.combined_into: まとめた先がさらにまとめられている")
    if problems:
        return None, problems
    return RequestList(tuple(items)), []


def read_requests(repo: Path) -> tuple[RequestList | None, list[str]]:
    """リポジトリのルートディレクトリから正本を読み、検査する。"""
    path = repo / REQUESTS_PATH
    if not path.is_file():
        return None, [f"{REQUESTS_PATH} が無い"]
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, [f"{REQUESTS_PATH}: UTF-8 の文として読めない: {exc}"]
    return parse_requests(text)


def candidate(requests: RequestList) -> Item | None:
    """いま選ぶとよい候補（決定 D49-4 の規則。選択 1 = A・選択 7）。無ければ `None`。"""
    pool = [
        item
        for item in requests.items
        if item.state == "requested"
        and item.expected_type == "catalog_only"
        and item.blocked_by is None
    ]
    return min(pool, key=requests.order_key) if pool else None
