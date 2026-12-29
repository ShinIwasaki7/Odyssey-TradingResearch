"""規則の模式図の台本（D41 §4.2）の形と、機械の検査（D41 §4.4）。

台本は 1 枚のカードに 1 つの YAML。図の書き手（AI のエージェント。実装 PR 3）が書き、ここの
検査に通ったものだけを、決まった描くツール（`tools.cards.figures`）が SVG にする。**AI を
呼ばない**。

台本の形（版 1。項目の名前は D41 が実装 PR 2 に委ねた細部。PR 本文の仮置き）::

    schema_version: 1
    card: "<カードの識別子>"
    card_sha256: "<カードのファイルの SHA-256>"   # 図の書き手は書かない。検査が入れる
    figures:
      market_state:            # 市場の状態の図（役割 market_state）
        absent: "この戦略には市場の状態の条件が無い"   # 役割の部品が無いときだけ
      entry:                   # 入る合図の図（trigger・execution_filter・order と待ち方）
        title: "…"             # 図の見出しの 1 文
        timeframe: "1h"        # カードの部品が読む時間足のどれか
        path: [[0, 40], [12, 70], [20, 55]]   # 要所の点（足の番号, 0〜100 の値）
        marks:                 # 決まった語彙の記号（下の `MARK_FIELDS`）
          - {kind: peak, at: 12, label: "山"}
          - {kind: number, n: 1, at: 12, value: 70, place: above}
        steps:                 # 番号つきの説明。n 番目の文が番号の丸 n に当たる
          - {text: "…", components: ["entry_trigger"]}
      exit: { … }

- 目盛り（仮置き 11）: 時間は足の番号（0 から）、値は 0〜100 の抽象の目盛り。日付・時刻・
  実在の価格・金額を書く項目は無い。
- 検査（`check`）は同じ関数を 3 か所で使う（D41 §4.4）: (1) 図の書き手の `./bin/check`、
  (2) Voyager Research Engine の受け取り、(3) 読み戻しが描く前。(1)・(2) は `fill_sha=True` で
  カードから計算した SHA-256 を入れてから（書き手の値は捨てて）検査し、(3) は
  `fill_sha=False` で台本の値と今のカードを比べる。
- 検査が読むのはカードと台本と部品のカタログ（成績ではない）。出すのは落ちた項目の名前と理由
  だけで、成績・実在の値を含まない（D41 §4.5.1 の 4）。
"""

from __future__ import annotations

import hashlib
import math
import re
import traceback
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ComponentRegistry
from tools.cards.sentences import ComponentText, Line, describe_strategy
from tools.ops.hypothesis_cards.card import (
    Card,
    CardFormatError,
    parse_card,
    strategy_values,
    unreadable_digits,
)

__all__ = [
    "FIGURE_KEYS",
    "FIGURE_LABELS",
    "FIGURE_ROLES",
    "ITEM_LABELS",
    "MARK_FIELDS",
    "MAX_BARS",
    "SCHEMA_VERSION",
    "CheckResult",
    "Failure",
    "Figure",
    "Mark",
    "Script",
    "Step",
    "card_numbers",
    "card_sentences",
    "card_sha256",
    "check",
]

SCHEMA_VERSION: Final = 1
#: 3 つの図（仮置き 3）。並びは読み戻しで上から出す順。
FIGURE_KEYS: Final = ("market_state", "entry", "exit")
FIGURE_LABELS: Final[Mapping[str, str]] = {
    "market_state": "市場の状態",
    "entry": "入る合図",
    "exit": "出口",
}
#: 図と役割の対応（仮置き 4。読み戻しの `ENTRY_ROLES`・`EXIT_ROLES` から市場の状態を前に出した形）。
FIGURE_ROLES: Final[Mapping[str, tuple[str, ...]]] = {
    "market_state": ("market_state",),
    "entry": ("trigger", "execution_filter", "order"),
    "exit": ("protection", "exit"),
}
#: 1 図の足の数の上限（D41 §4.4 の 6）。
MAX_BARS: Final = 300
#: 値の目盛り（仮置き 11）。
VALUE_MIN: Final = 0
VALUE_MAX: Final = 100
#: 形の上限（読める図の大きさに抑える。PR 本文の仮置き）。
MAX_MARKS: Final = 40
MAX_STEPS: Final = 9
MAX_TITLE: Final = 40
MAX_LABEL: Final = 24
MAX_TEXT: Final = 140

#: 検査の項目（D41 §4.4 の 1〜6）。読み戻しは「検査に落ちた: <名前>」と出す。
ITEM_LABELS: Final[Mapping[str, str]] = {
    "form": "台本の形",
    "card": "カードとの一致",
    "coverage": "部品の網羅と役割",
    "numbering": "番号の対応",
    "numbers": "数の照らし合わせ",
    "scale": "目盛り",
}

#: 記号の種類と、その項目（必須の項目, 省ける項目）。種類は決まった語彙だけ（D41 §4.2）。
#: 足の範囲は `start`・`end`、点は `[足の番号, 値]`。
MARK_FIELDS: Final[Mapping[str, tuple[frozenset[str], frozenset[str]]]] = {
    # 山・谷（名前つき）。`at` は `path` の要所の点の足の番号（値はその点の値）。
    "peak": (frozenset({"at", "label"}), frozenset()),
    "trough": (frozenset({"at", "label"}), frozenset()),
    # 2 点を結ぶ線（切り上がり・切り下がりなど）。
    "line": (frozenset({"from", "to"}), frozenset({"label"})),
    # 横線（水準）。`style`: plain（灰）・stop（損切り。赤の破線）・target（利確。緑の破線）。
    "level": (frozenset({"value", "start", "end"}), frozenset({"label", "style", "label_side"})),
    # 帯（2 つの値の間。黄の薄い塗り）。
    "band": (frozenset({"start", "end", "low", "high"}), frozenset({"label"})),
    # 塗り（足の範囲の縦いっぱい）。`tone`: allow（緑。してよい）・deny（灰。しない）。
    "shade": (frozenset({"start", "end", "tone"}), frozenset({"label"})),
    # 階段の線（引き上げる損切りなど）。
    "stairs": (frozenset({"points"}), frozenset({"label", "style"})),
    # 平均の線。値動きから描くツールが計算する。期間は部品のパラメータの値（数の照らし合わせ）。
    "average": (frozenset({"period", "method"}), frozenset({"label"})),
    # 入る点（▲。`side: short` なら ▼）・出る点（灰の ▼。`side: short` なら ▲）。
    "entry": (frozenset({"at", "value"}), frozenset({"side"})),
    "exit": (frozenset({"at", "value"}), frozenset({"side"})),
    # 幅の括弧（ATR 倍・1R など）。
    "span": (frozenset({"at", "low", "high", "label"}), frozenset()),
    # 番号の丸。`n` は説明の文の番号（1 から）。`place`: above・below（点の上・下に線で出す）・
    # center（点の上に重ねる）。YAML 1.1 では on が真偽値になるので center とした。
    "number": (frozenset({"n", "at", "value"}), frozenset({"place"})),
}
_CHOICES: Final[Mapping[str, frozenset[str]]] = {
    "style": frozenset({"plain", "stop", "target"}),
    "label_side": frozenset({"left", "right"}),
    "tone": frozenset({"allow", "deny"}),
    "method": frozenset({"EMA", "SMA"}),
    "side": frozenset({"long", "short"}),
    "place": frozenset({"above", "below", "center"}),
}
_TOP_KEYS: Final = frozenset({"schema_version", "card", "card_sha256", "figures"})
_FIGURE_KEYS_PRESENT: Final = frozenset({"title", "timeframe", "path", "marks", "steps"})
_STEP_KEYS: Final = frozenset({"text", "components"})
_SHA256: Final = re.compile(r"^[0-9a-f]{64}$")
_NUMBER: Final = re.compile(r"[0-9]+(?:\.[0-9]+)?")
#: 系列の時間足の名前 → 文の中の足の名前の数と単位（「15 分足」の 15 と 分）。数の照らし合わせ
#: から除くのは、カードの部品が読む時間足の名前だけ（仮置き 19。ほかの「37 時間足」などは数える）。
_TIMEFRAME_UNITS: Final[Mapping[str, tuple[str, str]]] = {
    "1m": ("1", "分"),
    "5m": ("5", "分"),
    "15m": ("15", "分"),
    "30m": ("30", "分"),
    "1h": ("1", "時間"),
    "4h_ny17": ("4", "時間"),
}
#: 漢数字（数の照らし合わせに当たらないので、どこにも書かせない。算用数字で書かせる。
#: PR 本文の仮置き 8）。数の意味でない決まった言葉（`_KANJI_WORDS`）だけは除いてから探す。
_KANJI_DIGIT: Final = re.compile(
    r"[〇零一二三四五六七八九十廿卅百千万億兆壱壹弐貳参參肆伍陸漆捌玖拾佰陌仟阡萬]+"
)
#: 対応しない数の表記（小数点で始まる「.20」・符号つきの「-1.5」「+2」・指数の「3e1」）。
#: 数の一部だけを読んでカードの別の値と取り違えないよう、照らし合わせの前に落とす（Codex 3 巡目）。
_ODD_NUMBER: Final = re.compile(r"(?<![0-9])\.[0-9]|[+\-−‐‑–—][0-9]|[0-9][eE][+\-]?[0-9]")
#: 数字と数字の間の、文字（漢字・かな・英字）を含まない区切り（「1/3」の「/」、「20-50」の「-」）。
_DIGIT_GAP: Final = re.compile(r"(?<=[0-9])([^\w]+?)(?=[0-9])")
#: 数字と数字の間に置いてよい記号（許すものだけを決める。Codex 6 巡目の後の人間の決定）。
#: ほかに、小数点 1 つ（「1.5」）・空白だけ・空白で囲んだ「/」（並びの「50 / 100」）を許す。
#: 範囲は「20〜50」、並びは「50 / 100」か「50、100」と書かせる。
_GAP_SYMBOLS: Final = frozenset("〜~、・()（）「」")
#: 漢数字を含むが数でない言葉（規則の説明に出る言葉に限る。足りなければ書き手が言い換える）。
_KANJI_WORDS: Final = (
    "同一",
    "唯一",
    "単一",
    "統一",
    "均一",
    "一致",
    "一定",
    "一部",
    "一方",
    "一般",
    "一旦",
    "一連",
    "一覧",
    "万一",
)
#: 山・谷の名前の末尾の番号（「谷1」「山2」）。名前の一部なので照らし合わせから除く
#: （PR 本文の仮置き）。
_SWING_NAME: Final = re.compile(r"^(?P<name>[^0-9]+?)\s*[1-9]?$")
_MARKET_SERIES: Final = re.compile(r"^market:[A-Z]+/(?P<tf>[^/:]+)/[a-z]+:\w+$")


@dataclass(frozen=True, slots=True)
class Failure:
    """検査に落ちた 1 件。`item` は `ITEM_LABELS` の鍵、`detail` は理由（成績や実在の値は含まない）

    名前は `label`、文は `str()`。
    """

    item: str
    detail: str

    @property
    def label(self) -> str:
        return ITEM_LABELS[self.item]

    def __str__(self) -> str:
        return f"{self.label}: {self.detail}"


def _frozen(value: object) -> object:
    """並びを入れ子まで tuple にする（記号の項目を外から書き換えられないように）。"""
    if isinstance(value, list | tuple):
        return tuple(_frozen(item) for item in value)
    return value


@dataclass(frozen=True, slots=True)
class Mark:
    """記号 1 つ。`fields` は台本に書いた項目（種類ごとに `MARK_FIELDS` の項目だけ）。

    `fields` は読み取り専用の mapping で、点の並びは入れ子まで tuple（Codex 3 巡目。凍結した
    データクラスの中に可変の dict・list を出さない）。
    """

    kind: str
    fields: Mapping[str, Any]

    def __post_init__(self) -> None:
        frozen = {str(name): _frozen(value) for name, value in self.fields.items()}
        object.__setattr__(self, "fields", MappingProxyType(frozen))

    def get(self, name: str, default: Any = None) -> Any:
        return self.fields.get(name, default)


@dataclass(frozen=True, slots=True)
class Step:
    """番号つきの説明の文 1 つと、それが表す部品の使用箇所の名前。"""

    text: str
    components: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Figure:
    """図 1 つ。`absent` があれば描かずにその 1 文を出す（ほかの項目は空）。"""

    key: str
    absent: str | None
    title: str
    timeframe: str
    path: tuple[tuple[int, float], ...]
    marks: tuple[Mark, ...]
    steps: tuple[Step, ...]

    @property
    def bars(self) -> int:
        """足の数（`path` の最後の足の番号 + 1）。"""
        return self.path[-1][0] + 1 if self.path else 0

    def value_at(self, bar: int) -> float | None:
        """`path` の要所の点のうち、その足の番号の値（要所でなければ `None`）。"""
        for at, value in self.path:
            if at == bar:
                return value
        return None


@dataclass(frozen=True, slots=True)
class Script:
    """台本 1 つ（読めた形）。"""

    card: str
    card_sha256: str
    figures: tuple[Figure, ...]

    def figure(self, key: str) -> Figure:
        return next(item for item in self.figures if item.key == key)


@dataclass(frozen=True, slots=True)
class CheckResult:
    """検査の結果。`script` は形が読めたときの台本（`fill_sha` なら SHA-256 を入れた後のもの）。

    `error` は、想定外の誤りを不合格の 1 件にまとめたとき（「台本を検査できない（TypeError）」
    など）の誤りの詳細（traceback の文）。Voyager Research Engine の記録にだけ残し、人に見せる
    文（読み戻し・進行状況の画面・図の書き手への 2 回目の材料）には使わない（D41 実装 PR 3 の
    仮置き）。
    """

    failures: tuple[Failure, ...]
    script: Script | None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return not self.failures


def card_sha256(card_raw: bytes) -> str:
    """カードのファイルのバイト列の SHA-256（16 進の小文字）。"""
    return hashlib.sha256(card_raw).hexdigest()


# --- 形（D41 §4.4 の 1） ------------------------------------------------------------------


def _is_number(value: object) -> bool:
    """有限の数（真偽値・NaN・無限大・float にできない巨大な整数は数でない）。"""
    if not isinstance(value, int | float) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _is_bar(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_point(value: object) -> bool:
    return (
        isinstance(value, list) and len(value) == 2 and _is_bar(value[0]) and _is_number(value[1])
    )


#: 分類からは拾えない、既定で無視される文字（ハングルの埋め字）。
_IGNORABLE: Final = frozenset({"\u115f", "\u1160", "\u3164", "\uffa0"})


def _invisible(character: str) -> bool:
    """目に見えない文字（数を見た目と違う形に割れる文字）。

    改行・制御文字（Cc）・行と段落の区切り（Zl・Zp）・幅の無い書式の文字（Cf。幅ゼロの空白など）・
    結合の文字（Mn・Me。結合書記素結合子・異体字セレクタなど）・割り当ての無い文字（Cn）・
    私用の文字（Co）・半角と全角のほかの空白（Zs）・ハングルの埋め字。日本語の文は
    NFC の合成済みの文字で書く前提で、結合の濁点（U+3099）も書けない。
    """
    category = unicodedata.category(character)
    if category == "Zs":  # 空白は半角と全角の 2 つだけ（細い空白などで数を割れないように）
        return character not in {" ", "\u3000"}
    return category in {"Cc", "Cf", "Cn", "Co", "Zl", "Zp", "Mn", "Me"} or character in _IGNORABLE


def _text_problem(value: object, limit: int) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return "空でない文字列でない"
    if len(value) > limit:
        return f"{limit} 字を超える"
    if any(_invisible(character) for character in value):
        return "改行・制御文字・目に見えない文字（幅の無い書式の文字・結合の文字）を含む"
    return None


class _Form:
    """台本の形を読む（落ちた所は `failures` に溜め、読めた所だけを組み立てる）。"""

    def __init__(self) -> None:
        self.failures: list[Failure] = []

    def fail(self, detail: str) -> None:
        self.failures.append(Failure("form", detail))

    def text(self, value: object, where: str, limit: int) -> str:
        problem = _text_problem(value, limit)
        if problem is not None:
            self.fail(f"{where}: {problem}")
            return ""
        assert isinstance(value, str)  # noqa: S101 - 上で確かめた
        return value

    def keys(self, data: Mapping[str, Any], allowed: Iterable[str], where: str) -> None:
        unknown = sorted(str(key) for key in data if key not in set(allowed))
        if unknown:
            self.fail(f"{where}: 知らない項目 {', '.join(unknown)}")

    def mark(self, data: object, where: str) -> Mark | None:
        if not isinstance(data, Mapping):
            self.fail(f"{where}: mapping でない")
            return None
        kind = data.get("kind")
        if not isinstance(kind, str) or kind not in MARK_FIELDS:
            self.fail(f"{where}: 知らない記号の種類 {kind!r}")
            return None
        required, optional = MARK_FIELDS[kind]
        fields = {str(key): value for key, value in data.items() if key != "kind"}
        self.keys(fields, required | optional, f"{where}（{kind}）")
        missing = sorted(required - set(fields))
        if missing:
            self.fail(f"{where}（{kind}）: 項目が無い {', '.join(missing)}")
            return None
        before = len(self.failures)
        for name, value in fields.items():
            self._field(kind, name, value, f"{where}（{kind}）.{name}")
        if len(self.failures) != before:
            return None
        return Mark(kind, fields)

    def _field(self, kind: str, name: str, value: object, where: str) -> None:
        if name in _CHOICES:
            if not isinstance(value, str) or value not in _CHOICES[name]:
                self.fail(f"{where}: {sorted(_CHOICES[name])} のどれでもない")
        elif name == "label":
            self.text(value, where, MAX_LABEL)
        elif name in {"at", "start", "end"}:
            if not _is_bar(value):
                self.fail(f"{where}: 足の番号（整数）でない")
        elif name in {"n", "period"}:
            if not _is_bar(value) or value < 1:  # type: ignore[operator]
                self.fail(f"{where}: 1 以上の整数でない")
        elif name in {"value", "low", "high"}:
            if not _is_number(value):
                self.fail(f"{where}: 数でない")
        elif name in {"from", "to"}:
            if not _is_point(value):
                self.fail(f"{where}: [足の番号, 値] でない")
        elif name == "points":
            if (
                not isinstance(value, list)
                or len(value) < 2
                or not all(_is_point(item) for item in value)
            ):
                self.fail(f"{where}: [足の番号, 値] の 2 つ以上の並びでない")
        else:  # pragma: no cover - MARK_FIELDS の項目はすべて上で扱う
            self.fail(f"{where}: 扱えない項目（{kind}）")

    def steps(self, data: object, where: str) -> tuple[Step, ...]:
        if not isinstance(data, list) or not data:
            self.fail(f"{where}: 1 つ以上の並びでない")
            return ()
        if len(data) > MAX_STEPS:
            self.fail(f"{where}: {MAX_STEPS} を超える")
        out: list[Step] = []
        for index, item in enumerate(data, start=1):
            here = f"{where}[{index}]"
            if not isinstance(item, Mapping):
                self.fail(f"{here}: mapping でない")
                continue
            self.keys(item, _STEP_KEYS, here)
            text = self.text(item.get("text"), f"{here}.text", MAX_TEXT)
            components = item.get("components")
            if (
                not isinstance(components, list)
                or not components
                or not all(isinstance(name, str) and name for name in components)
            ):
                self.fail(f"{here}.components: 使用箇所の名前の 1 つ以上の並びでない")
                components = []
            out.append(Step(text, tuple(components)))
        return tuple(out)

    def path(self, data: object, where: str) -> tuple[tuple[int, float], ...]:
        if not isinstance(data, list) or len(data) < 2 or not all(_is_point(p) for p in data):
            self.fail(f"{where}: [足の番号, 値] の 2 つ以上の並びでない")
            return ()
        points = tuple((int(bar), float(value)) for bar, value in data)
        if points[0][0] != 0:
            self.fail(f"{where}: 最初の点の足の番号が 0 でない")
        if any(b <= a for (a, _), (b, _) in zip(points, points[1:], strict=False)):
            self.fail(f"{where}: 足の番号が増える順でない")
        return points

    def figure(self, key: str, data: object) -> Figure | None:
        where = f"figures.{key}"
        if not isinstance(data, Mapping):
            self.fail(f"{where}: mapping でない")
            return None
        if "absent" in data:
            self.keys(data, {"absent"}, where)
            absent = self.text(data.get("absent"), f"{where}.absent", MAX_TEXT)
            return Figure(key, absent, "", "", (), (), ())
        self.keys(data, _FIGURE_KEYS_PRESENT, where)
        missing = sorted(_FIGURE_KEYS_PRESENT - set(data))
        if missing:
            self.fail(f"{where}: 項目が無い {', '.join(missing)}")
            return None
        title = self.text(data.get("title"), f"{where}.title", MAX_TITLE)
        timeframe = self.text(data.get("timeframe"), f"{where}.timeframe", MAX_LABEL)
        path = self.path(data.get("path"), f"{where}.path")
        raw_marks = data.get("marks")
        marks: list[Mark] = []
        if not isinstance(raw_marks, list):
            self.fail(f"{where}.marks: 並びでない")
        else:
            if len(raw_marks) > MAX_MARKS:
                self.fail(f"{where}.marks: {MAX_MARKS} を超える")
            for index, item in enumerate(raw_marks, start=1):
                mark = self.mark(item, f"{where}.marks[{index}]")
                if mark is not None:
                    marks.append(mark)
        steps = self.steps(data.get("steps"), f"{where}.steps")
        return Figure(key, None, title, timeframe, path, tuple(marks), steps)

    def script(self, data: Mapping[str, Any], *, fill_sha: bool) -> Script | None:
        self.keys(data, _TOP_KEYS, "台本")
        version = data.get("schema_version")
        if type(version) is not int or version != SCHEMA_VERSION:
            self.fail(f"schema_version: {SCHEMA_VERSION} でない")
        card = data.get("card")
        if not isinstance(card, str) or not card:
            self.fail("card: カードの識別子でない")
            card = ""
        sha = "" if fill_sha else data.get("card_sha256", "")
        if not isinstance(sha, str):
            self.fail("card_sha256: 文字列でない")
            sha = ""
        figures = data.get("figures")
        if not isinstance(figures, Mapping):
            self.fail("figures: mapping でない")
            return None
        self.keys(figures, FIGURE_KEYS, "figures")
        out: list[Figure] = []
        for key in FIGURE_KEYS:
            if key not in figures:
                self.fail(f"figures: {key} が無い")
                continue
            figure = self.figure(key, figures[key])
            if figure is not None:
                out.append(figure)
        if self.failures:
            return None
        return Script(card, sha, tuple(out))


def _read_script(script_raw: bytes, *, fill_sha: bool) -> tuple[Script | None, list[Failure]]:
    try:
        text = script_raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, [Failure("form", "UTF-8 でない")]
    try:
        data = load_yaml_mapping(Path("figure.yaml"), text=text)
    except ConfigError as exc:
        located = re.search(r"line \d+", str(exc))
        where = f"（{located[0]}）" if located else ""
        if "schema_version" in str(exc):
            return None, [Failure("form", "schema_version が無い")]
        return None, [Failure("form", f"YAML として読めない{where}")]
    form = _Form()
    script = form.script(data, fill_sha=fill_sha)
    return script, form.failures


# --- カードから作る材料 -----------------------------------------------------------------


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _sequence(value: object) -> list[Any]:
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return list(value)
    return []


def _components(card: Card) -> dict[str, Mapping[str, Any]]:
    out: dict[str, Mapping[str, Any]] = {}
    for item in _sequence(card.strategy.get("components")):
        instance = _mapping(item).get("instance_id")
        if isinstance(instance, str) and instance not in out:
            out[instance] = _mapping(item)
    return out


def _timeframes(card: Card) -> set[str]:
    """カードの部品が読む時間足（`1h`・`4h_ny17` などの系列の名前）。"""
    found: set[str] = set()
    for component in _components(card).values():
        for sources in _mapping(component.get("inputs")).values():
            for item in _sequence(sources):
                matched = _MARKET_SERIES.match(str(item))
                if matched:
                    found.add(matched["tf"])
        for trigger in _sequence(component.get("triggers")):
            series = _mapping(trigger).get("series")
            if isinstance(series, str) and series.count("/") == 2:
                found.add(series.split("/")[1])
    return found


def _upstream(
    components: Mapping[str, Mapping[str, Any]], start: str, role_outputs: set[str]
) -> set[str]:
    """部品 1 つと、その入力を遡った部品（`output:` の参照だけをたどる）。

    ほかの役割の出力（例: 損切りが読む入る合図の取引機会）は遡らない。読み戻しの役割ごとの
    文（`sentences` の `feeding`）と同じ区切りで、どの役割の図にも入る合図が入るのを避ける。
    """
    seen: set[str] = set()
    stack = [start]
    while stack:
        current = stack.pop()
        if current in seen or current not in components:
            continue
        seen.add(current)
        for sources in _mapping(components[current].get("inputs")).values():
            for item in _sequence(sources):
                text = str(item)
                if not text.startswith("output:"):
                    continue
                ref = text[len("output:") :]
                if ref in role_outputs and ref.partition(".")[0] != current:
                    continue
                stack.append(ref.partition(".")[0])
    return seen


def _figure_parts(card: Card) -> dict[str, set[str] | None]:
    """図ごとの、役割の部品とその入力を遡った部品（役割の部品が 1 つも無い図は `None`）。"""
    components = _components(card)
    roles = {str(role): str(ref) for role, ref in _mapping(card.strategy.get("roles")).items()}
    out: dict[str, set[str] | None] = {}
    for key in FIGURE_KEYS:
        instances = [roles[role].partition(".")[0] for role in FIGURE_ROLES[key] if role in roles]
        if not instances:
            out[key] = None
            continue
        found: set[str] = set()
        for instance in instances:
            found |= _upstream(components, instance, set(roles.values()))
        out[key] = found
    return out


def _axes(card: Card) -> dict[tuple[str, str], tuple[object, ...]]:
    return {(axis.instance, axis.parameter): tuple(axis.values) for axis in card.axes}


def card_sentences(card: Card, *, catalog: ComponentRegistry = INITIAL_CATALOG) -> tuple[str, ...]:
    """カード 1 枚から作る機械の文（読み戻しの章 1〜3 と同じ関数。D41 の仮置き 22）。

    図の書き手のエージェント入力用ディレクトリの `sentences.md`（実装 PR 3）と、数の照らし合わせ
    （仮置き 19 の (2)）が同じ文を使う。入れるのは文の本体だけ（「Entry の条件」
    「Exit の条件」・役割ごとの部品の文と言い換え・役割に届かない部品の文・待ち方と期限・
    取引機会を有効に保つ条件・同時の数）。部品のカタログのパラメータの説明の文は入れない（カタログの
    説明の数が照らし合わせを緩めないように。PR 本文の仮置き）。
    """
    out = [
        sentence for _, lines in card_sentence_sections(card, catalog=catalog) for sentence in lines
    ]
    return tuple(dict.fromkeys(out))


def card_sentence_sections(
    card: Card, *, catalog: ComponentRegistry = INITIAL_CATALOG
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """`card_sentences` と同じ文を、見出しごと（Entry と Exit の条件・待ち方・役割ごと・役割に
    届かない部品）に分けたもの。図の書き手のエージェント入力用ディレクトリの `sentences.md`
    （役割ごとの機械の文。D41 の仮置き 22）が使う。文の集まりは `card_sentences` と同じ。"""
    text = describe_strategy(card.strategy, axes=_axes(card), catalog=catalog)

    def lines(*items: Line | ComponentText) -> tuple[str, ...]:
        return tuple(sentence for item in items for sentence in (item.text, *item.alternatives))

    sections: list[tuple[str, tuple[str, ...]]] = [
        ("Entry の条件", lines(*text.conditions.entry)),
        ("Exit の条件", lines(*text.conditions.exit)),
        ("待ち方と期限・取引機会を有効に保つ条件・同時の数", lines(*text.waiting)),
    ]
    for line, chain in text.roles:
        sections.append((f"役割: {line.label}", lines(line, *chain)))
    if text.unreached:
        sections.append(("役割に届かない部品", lines(*text.unreached)))
    return tuple((heading, body) for heading, body in sections if body)


def _timeframe_words(timeframes: Iterable[str]) -> re.Pattern[str] | None:
    """カードの時間足の名前（「15 分足」など）に当たる正規表現（無ければ `None`）。"""
    words = [
        rf"(?<![0-9.]){number}\s*{unit}足"
        for name in sorted(timeframes)
        if name in _TIMEFRAME_UNITS
        for number, unit in [_TIMEFRAME_UNITS[name]]
    ]
    return re.compile("|".join(words)) if words else None


def _numbers(text: str, timeframes: re.Pattern[str] | None) -> set[Decimal]:
    """文の中の数（カードの時間足の名前の数を除く。NFKC で全角も半角に揃える）。"""
    plain = unicodedata.normalize("NFKC", text)
    if timeframes is not None:
        plain = timeframes.sub("", plain)
    return {Decimal(token).normalize() for token in _NUMBER.findall(plain)}


def card_numbers(card: Card, *, catalog: ComponentRegistry = INITIAL_CATALOG) -> frozenset[Decimal]:
    """台本の文に書いてよい数（仮置き 19）。

    部品のパラメータの値（格子の値を含む）と、機械の文（`card_sentences`）に出る数。
    """
    found: set[Decimal] = set()
    for component in _components(card).values():
        for spec in _mapping(component.get("parameters")).values():
            if isinstance(spec, Mapping):
                found |= strategy_values(spec.get("value"))
    for axis in card.axes:
        found |= strategy_values(list(axis.values))
    words = _timeframe_words(_timeframes(card))
    for sentence in card_sentences(card, catalog=catalog):
        found |= _numbers(sentence, words)
    return frozenset(number.normalize() for number in found)


# --- 中身の検査（D41 §4.4 の 2〜6） -------------------------------------------------------


def _check_card(script: Script, card: Card, raw: bytes) -> list[Failure]:
    out: list[Failure] = []
    if script.card != card.card_id:
        out.append(Failure("card", "台本の card がカードの識別子と違う"))
    if not _SHA256.match(script.card_sha256) or script.card_sha256 != card_sha256(raw):
        out.append(Failure("card", "card_sha256 が今のカードのファイルの SHA-256 と違う"))
    return out


def _check_presence(script: Script, parts: Mapping[str, set[str] | None]) -> list[Failure]:
    """役割の部品が無い図だけが `absent` を持つ（仮置き 4）。"""
    out: list[Failure] = []
    for figure in script.figures:
        label = FIGURE_LABELS[figure.key]
        if parts[figure.key] is None and figure.absent is None:
            out.append(
                Failure("coverage", f"{label}の図: カードに役割の部品が無いのに図を描いている")
            )
        if parts[figure.key] is not None and figure.absent is not None:
            out.append(Failure("coverage", f"{label}の図: カードに役割の部品があるのに absent"))
    return out


def _check_coverage(
    script: Script, card: Card, parts: Mapping[str, set[str] | None]
) -> list[Failure]:
    """網羅（すべての部品がどれかの文に出る）と、図と役割の対応（D41 §4.4 の 3）。

    図と役割の対応は図ごとに見る: 図の文が指す部品の全体が、その図の役割の部品（役割の部品と、
    その入力を遡った部品）を 1 つも含まなければ落とす。文ごとには見ない（例: 押し目の波の部品は
    配線では市場の状態の部品の入力だが、規則の説明では入る合図の図の文にも出る。PR 本文の仮置き）。
    """
    out: list[Failure] = []
    components = _components(card)
    named: set[str] = set()
    for figure in script.figures:
        label = FIGURE_LABELS[figure.key]
        pointed: set[str] = set()
        for index, step in enumerate(figure.steps, start=1):
            unknown = [name for name in step.components if name not in components]
            if unknown:
                out.append(
                    Failure(
                        "coverage",
                        f"{label}の図の文 {index}: カードに無い部品 {', '.join(unknown)}",
                    )
                )
            pointed.update(step.components)
        named |= pointed
        own = parts[figure.key]
        if figure.steps and own is not None and not pointed & own:
            out.append(
                Failure("coverage", f"{label}の図: 文がこの図の役割の部品を 1 つも指していない")
            )
    missing = [name for name in components if name not in named]
    if missing:
        out.append(Failure("coverage", f"どの説明の文にも出ない部品 {', '.join(missing)}"))
    return out


def _check_numbering(script: Script) -> list[Failure]:
    out: list[Failure] = []
    for figure in script.figures:
        if figure.absent is not None:
            continue
        label = FIGURE_LABELS[figure.key]
        circles = [mark.get("n") for mark in figure.marks if mark.kind == "number"]
        expected = list(range(1, len(figure.steps) + 1))
        if sorted(circles) != expected:
            out.append(
                Failure(
                    "numbering",
                    f"{label}の図: 番号の丸 {sorted(circles)} が説明の文の番号 {expected} と "
                    "1 対 1 でない",
                )
            )
    return out


def _figure_texts(figure: Figure) -> list[tuple[str, str]]:
    """数の照らし合わせに当てる文（どこの文か, 文）。山・谷の名前の末尾の番号は除く。"""
    label = FIGURE_LABELS[figure.key]
    if figure.absent is not None:
        return [(f"{label}の図の absent", figure.absent)]
    out = [(f"{label}の図の見出し", figure.title)]
    out.extend(
        (f"{label}の図の文 {index}", step.text) for index, step in enumerate(figure.steps, start=1)
    )
    for index, mark in enumerate(figure.marks, start=1):
        text = mark.get("label")
        if not isinstance(text, str):
            continue
        if mark.kind in {"peak", "trough"}:
            matched = _SWING_NAME.match(text)
            text = matched["name"] if matched else text
        out.append((f"{label}の図の記号 {index}（{mark.kind}）の名前", text))
    return out


def _odd_gap(text: str) -> str | None:
    """数字と数字の間の、許していない区切り（無ければ `None`）。"""
    for found in _DIGIT_GAP.finditer(text):
        gap = found.group(1)
        stripped = gap.strip()
        if gap == "." or not stripped or set(stripped) <= _GAP_SYMBOLS:
            continue
        if stripped == "/" and gap[0].isspace() and gap[-1].isspace():
            continue
        return gap
    return None


def _check_numbers(
    script: Script, allowed: frozenset[Decimal], timeframes: set[str]
) -> list[Failure]:
    out: list[Failure] = []
    words = _timeframe_words(timeframes)
    for figure in script.figures:
        for where, text in _figure_texts(figure):
            odd = unreadable_digits(text)
            if odd:
                out.append(Failure("numbers", f"{where}: 読めない数字 {''.join(odd)}"))
            normal = unicodedata.normalize("NFKC", text)
            plain = normal
            for word in _KANJI_WORDS:
                plain = plain.replace(word, "")
            if _ODD_NUMBER.search(normal) or _odd_gap(normal) is not None:
                out.append(
                    Failure(
                        "numbers",
                        f"{where}: 対応しない数の表記（.20・-1.5・20-50・1/3・1,000 など。"
                        "範囲は 20〜50、並びは 50 / 100 か 50、100）",
                    )
                )
            kanji = _KANJI_DIGIT.findall(plain)
            if kanji:
                listed = ", ".join(kanji)
                out.append(Failure("numbers", f"{where}: 漢数字 {listed}（算用数字で書く）"))
            outside = sorted(_numbers(text, words) - allowed)
            if outside:
                listed = ", ".join(format(number, "f") for number in outside)
                out.append(Failure("numbers", f"{where}: カードに無い数 {listed}"))
        for index, mark in enumerate(figure.marks, start=1):
            if mark.kind != "average":
                continue
            period = int(mark.get("period"))
            if Decimal(period).normalize() not in allowed:
                out.append(
                    Failure(
                        "numbers",
                        f"{FIGURE_LABELS[figure.key]}の図の記号 {index}（average）: "
                        f"期間 {period} がカードに無い",
                    )
                )
    return out


def _mark_positions(mark: Mark) -> tuple[list[int], list[float]]:
    """記号の足の番号と値（目盛りの検査に当てる）。"""
    bars: list[int] = []
    values: list[float] = []
    for name in ("at", "start", "end"):
        if name in mark.fields:
            bars.append(int(mark.fields[name]))
    for name in ("value", "low", "high"):
        if name in mark.fields:
            values.append(float(mark.fields[name]))
    points = [mark.fields[name] for name in ("from", "to") if name in mark.fields]
    points.extend(mark.fields.get("points", []))
    for bar, value in points:
        bars.append(int(bar))
        values.append(float(value))
    return bars, values


def _check_scale(script: Script, timeframes: set[str]) -> list[Failure]:
    out: list[Failure] = []
    for figure in script.figures:
        if figure.absent is not None:
            continue
        label = FIGURE_LABELS[figure.key]
        if figure.timeframe not in timeframes:
            out.append(
                Failure("scale", f"{label}の図: 時間足 {figure.timeframe} をカードの部品が読まない")
            )
        if figure.bars > MAX_BARS:
            out.append(Failure("scale", f"{label}の図: 足が {MAX_BARS} 本を超える"))
        last = figure.bars - 1
        values = [value for _, value in figure.path]
        for index, mark in enumerate(figure.marks, start=1):
            bars, mark_values = _mark_positions(mark)
            values.extend(mark_values)
            if any(bar < 0 or bar > last for bar in bars):
                out.append(
                    Failure("scale", f"{label}の図の記号 {index}（{mark.kind}）: 足の番号が図の外")
                )
            if mark.kind in {"peak", "trough"} and figure.value_at(int(mark.get("at"))) is None:
                out.append(
                    Failure(
                        "scale",
                        f"{label}の図の記号 {index}（{mark.kind}）: at が path の要所の点でない",
                    )
                )
            if "start" in mark.fields and int(mark.get("start")) > int(mark.get("end")):
                out.append(
                    Failure(
                        "scale", f"{label}の図の記号 {index}（{mark.kind}）: start が end より後"
                    )
                )
            if "low" in mark.fields and float(mark.get("low")) > float(mark.get("high")):
                out.append(
                    Failure(
                        "scale", f"{label}の図の記号 {index}（{mark.kind}）: low が high より大きい"
                    )
                )
        if any(value < VALUE_MIN or value > VALUE_MAX for value in values):
            out.append(Failure("scale", f"{label}の図: 値が {VALUE_MIN}〜{VALUE_MAX} の外"))
    return out


def check(
    script_raw: bytes,
    card_raw: bytes,
    *,
    fill_sha: bool,
    catalog: ComponentRegistry = INITIAL_CATALOG,
) -> CheckResult:
    """台本の機械の検査（D41 §4.4）。1 つでも落ちたら `ok` が偽。

    例外で止まらない: カード・台本の読み込みと検査の途中の想定外の誤り（YAML の値の組み立ての
    誤りを含む）は、すべて不合格の 1 件として返す（Voyager Research Engine の受け取りが
    止まらないように）。

    `fill_sha=True`（図の書き手の `./bin/check`・Voyager Research Engine の受け取り）は、カード
    から計算した SHA-256 を台本に入れてから検査する（書き手が書いた値は捨てる）。
    `fill_sha=False`（読み戻し）は台本の値と今のカードを比べる。台本のファイルは書き換えない。
    """
    try:
        card = parse_card(card_raw)
    except CardFormatError as exc:
        return CheckResult((Failure("card", f"カードを読めない（{exc}）"),), None)
    except Exception as exc:  # noqa: BLE001 - 想定外の誤りも検査の結果として返す
        return CheckResult(
            (Failure("card", f"カードを読めない（{type(exc).__name__}）"),), None, _trace(exc)
        )
    try:
        script, failures = _read_script(script_raw, fill_sha=fill_sha)
    except Exception as exc:  # noqa: BLE001 - YAML の値の組み立ての誤り（日付など）を含む
        return CheckResult(
            (Failure("form", f"台本を読めない（{type(exc).__name__}）"),), None, _trace(exc)
        )
    if script is None:
        return CheckResult(tuple(failures), None)
    if fill_sha:
        script = replace(script, card_sha256=card_sha256(card_raw))
    try:
        parts = _figure_parts(card)
        found = [
            *_check_card(script, card, card_raw),
            *_check_presence(script, parts),
            *_check_coverage(script, card, parts),
            *_check_numbering(script),
            *_check_numbers(script, card_numbers(card, catalog=catalog), _timeframes(card)),
            *_check_scale(script, _timeframes(card)),
        ]
    except Exception as exc:  # noqa: BLE001 - 検査の途中の想定外の誤りは不合格（例外で止めない）
        return CheckResult(
            (Failure("form", f"台本を検査できない（{type(exc).__name__}）"),), None, _trace(exc)
        )
    return CheckResult(tuple(found), script)


def _trace(exc: BaseException) -> str:
    """想定外の誤りの詳細（traceback の文。`CheckResult.error`。Voyager Research Engine の記録に
    だけ残す）。"""
    return "".join(traceback.format_exception(exc))
