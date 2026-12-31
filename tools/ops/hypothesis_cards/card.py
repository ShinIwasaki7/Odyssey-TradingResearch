"""仮説カードの書式と識別子（D25 §3.1・§3.2、仮置き 4・6・7。決定 171）。

カードは YAML の 1 ファイルが 1 枚で、人間の口も AI の口も同じ書式である。戦略は戦略の宣言の
本体（D04 の形のうち 5 項目）をそのまま書く（決定 171）。

本モジュールは第3.5節の検査 1（書式。`CARD_FORMAT`）を当てる:

- 項目・型・語彙（第3.1節の表）、識別子の形と `<口の 1 文字>-<created_at の日付>-<title>` の一致、
  ファイル名との一致（保存先のパスを渡したとき）。
- 自由文（`prediction`・`inspiration`）に数字（Unicode の数字の分類 N。半角・全角を含む）が無い
  （仮置き 6）。`rule` の中の数は、戦略のパラメータか格子の値に現れる数だけ（仮置き 6）。
- 格子の軸のパラメータを戦略に書いたなら、その値は格子の先頭の値（第3.1節の `strategy` の行）。
- AI の口は `read_scope` を必ず書き、エージェント入力用ディレクトリの一覧が渡されたらその中の
  パスだけ（第5.2節）。
- 書式の版（D30 §3.2、D30 の仮置き 21〜23）: 版 1 と版 2 を受ける。版 2 = 版 1 の全項目 ＋
  `request`（人間が書いた日本語の原文。空でない文字列で必須）。版 2 は人間の口だけで、AI の口の
  版 2 は落とす。版 1 に `request` を書いたら書式に無い項目として落とす。`request` は人間の文を
  そのまま残す項目なので、自由文の数字の検査・`rule` の数の検査・重なりの検査（正規化。戦略だけを
  見る）の外に置く。
- 書式の版 3（D47 §3、決定 D47-P2・D47-P3・D47-P4。D47 の実装 PR 1）: 版 3 = 版 1 の全項目 ＋
  理由の欄 `rationale`（3 つの文。両方の口で必須）＋ 種類の札 `idea_kind`（6 つの語彙の 1 つ。両方の
  口で必須）＋ 発想の識別子 `idea_id`（AI の口だけ・任意。Voyager Research Engine が付ける。
  D47 §6）＋ `request`（人間の口だけ必須。AI の口には書けない）。理由の欄の 3 つの文は、空でない・
  数字が無い・互いに同じ文でない・`rule`・`prediction`・`inspiration` と同じ文でない、
  までを見る（文の質は人が読む）。版 1・2 は過去のカードのために有効のまま。**新しく足すカード**
  （`new_card=True`。発想役のカードの受け取りと、カードを置く前の `check`）には版 3 を求める。
  理由の欄・種類の札・発想の識別子は生成のツールが写さず、重なりの検査（正規化。戦略だけを見る）の
  外。
- 書式の版 4（D45 §4.2・§19、実装 B-1）: 版 4 = 版 3 の全項目 ＋ 段の一覧 `stages` か、段を書けない
  理由の 1 文 `no_stages_reason` のどちらか 1 つ（両方の口で必須。形は `stage_format`）。
  読むだけで、**新しく足すカードに求める版は 3 のまま**（押し目の実例（B-4）の実行が終わるまで
  版 4 は受け取らない。人間の決定 2026-12-24）。段の欄も生成のツールが写さず、重なりの検査の外。

カードの YAML は設定ファイルと同じ安全な読込（重複キー・anchor・alias・merge key を拒む。
`app.config.loader`）で読む。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from tools.ops.hypothesis_cards.free_text import has_digit, same_text_key
from tools.ops.hypothesis_cards.frozen import freeze, plain_problems
from tools.ops.hypothesis_cards.stage_format import (
    NO_STAGES_KEY,
    STAGES_KEY,
    Stage,
    parse_stages,
    stage_field_problems,
)

__all__ = [
    "CARD_ID_PATTERN",
    "CARD_SCHEMA_VERSIONS",
    "IDEA_ID_PATTERN",
    "IDEA_KINDS",
    "LATEST_SCHEMA_VERSION",
    "MOUTHS",
    "RATIONALE_KEYS",
    "RATIONALE_LABELS",
    "RATIONALE_SCHEMA_VERSION",
    "RATIONALE_SCHEMA_VERSIONS",
    "REQUEST_SCHEMA_VERSION",
    "STAGES_SCHEMA_VERSION",
    "STRATEGY_KEYS",
    "SYMBOLS",
    "Axis",
    "Card",
    "CardFormatError",
    "Rationale",
    "experiment_id_of",
    "has_digit",
    "parse_card",
    "rationale_overlaps",
    "rule_numbers_outside",
    "strategy_values",
]

#: 受けるカードの書式の版（D30 §3.2、仮置き 21。D47 §3.2）。版 1・2 のカードは書き換えずにそのまま
#: 有効（D47 の決定 D47-P11）。
CARD_SCHEMA_VERSIONS: Final = (1, 2, 3, 4)
#: 人間の原文の項目 `request` を持つ版（版 1 ＋ `request`）。人間の口だけ（D30 の仮置き 23）。
REQUEST_SCHEMA_VERSION: Final = 2
#: 理由の欄・種類の札を持つ最初の版（D47 §3.2、決定 D47-P3）。人間の口は `request` も必須、
#: AI の口は `request` を書けない。
RATIONALE_SCHEMA_VERSION: Final = 3
#: 段の一覧を持つ版（版 3 ＋ `stages` か `no_stages_reason`。D45 §4.2・§19）。
STAGES_SCHEMA_VERSION: Final = 4
#: 理由の欄・種類の札を持つ版の全部。
RATIONALE_SCHEMA_VERSIONS: Final = (RATIONALE_SCHEMA_VERSION, STAGES_SCHEMA_VERSION)
#: 新しく足すカードに求める版（D47 §3.2、決定 D47-P3）。版 4 への切り替えは、押し目の実例（B-4）が
#: 終わった後の小さい PR で、書き手への指示と一緒に行う（D45 §19 の決定）。
LATEST_SCHEMA_VERSION: Final = RATIONALE_SCHEMA_VERSION
#: 理由の欄の 3 つの文（D47 §3.1、決定 D47-P2）の項目の名前と、人に見せる名前。
RATIONALE_KEYS: Final = ("counterparty", "persistence", "falsification")
RATIONALE_LABELS: Final[Mapping[str, str]] = {
    "counterparty": "誰が反対側で損をするか",
    "persistence": "なぜ消えずに残るか",
    "falsification": "何が起きたら仮説が誤りか",
}
#: 種類の札の語彙（D47 §5.1、決定 D47-P4）。英字の値 → 人に見せる名前。経済的な仕組みで付ける。
IDEA_KINDS: Final[Mapping[str, str]] = {
    "TREND_FOLLOWING": "順張り",
    "MEAN_REVERSION": "逆張り",
    "VOLATILITY_EXPANSION": "変動の拡大",
    "SESSION": "時間帯",
    "CARRY": "キャリー",
    "OTHER": "その他",
}
#: 発想の識別子の形（D47 §6.2。AI の口だけ・任意で、Voyager Research Engine が付ける）。付け方と形の
#: 正本は D47 の実装 PR 4（D47 §11.1 の 3）。この PR は英小文字・数字・`-` の 3〜64 字だけを見る
#: （D47 §11.2 の PR1-7。2026-12-17 に人間が決定）。
IDEA_ID_PATTERN: Final = re.compile(r"^[a-z0-9][a-z0-9-]{2,63}$")
#: 口の値と識別子の 1 文字（D23 §5.1、仮置き 4）。
MOUTHS: Final[Mapping[str, str]] = {"human": "h", "ai": "a"}
#: カードの識別子（仮置き 4）: `<口の 1 文字>-<YYYYMMDD>-<短い名前>`。
CARD_ID_PATTERN: Final = re.compile(
    r"^(?P<mouth>[ha])-(?P<date>[0-9]{8})-(?P<title>[a-z0-9-]{3,24})$"
)
_TITLE_PATTERN: Final = re.compile(r"^[a-z0-9-]{3,24}$")
_UTC_TIME: Final = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
_NUMBER: Final = re.compile(r"[0-9]+(?:\.[0-9]+)?")
#: 承認済みの研究用 snapshot がある 8 通貨（D23 の仮置き 15）。
SYMBOLS: Final = frozenset(
    {"AUDJPY", "AUDUSD", "EURJPY", "EURUSD", "GBPJPY", "GBPUSD", "USDCHF", "USDJPY"}
)
#: カードの `strategy` に書く D04 の宣言の本体（第3.1節）。`schema_version`・`strategy_id`・
#: `version` は生成のツールが入れる。
STRATEGY_KEYS: Final = (
    "entry_policy",
    "opportunity_validity",
    "components",
    "roles",
    "opportunity_concurrency",
)
_REQUIRED: Final = (
    "schema_version",
    "id",
    "mouth",
    "created_at",
    "title",
    "symbol",
    "rule",
    "strategy",
    "grid",
    "prediction",
    "inspiration",
    "evidence_estimate",
)
_OPTIONAL: Final = ("favored_regimes", "read_scope")
#: 版 2 と版 3 の人間の口の必須の項目（人間が書いた日本語の原文。D30 §3.2、D47 §3.2）。
_REQUEST: Final = "request"
#: 版 3 の項目（D47 §3.2）: 理由の欄と種類の札（必須）、発想の識別子（AI の口だけ・任意）。
_RATIONALE: Final = "rationale"
_IDEA_KIND: Final = "idea_kind"
_IDEA_ID: Final = "idea_id"
_VERSION_3_KEYS: Final = (_RATIONALE, _IDEA_KIND, _IDEA_ID)
#: 版 4 の項目（どちらか 1 つ。`stage_format.stage_field_problems`）。
_VERSION_4_KEYS: Final = (STAGES_KEY, NO_STAGES_KEY)
#: 理由の欄と比べるカードのほかの自由文（D47 §3.3、決定 D47-P2）。
_COMPARED_TEXTS: Final = ("rule", "prediction", "inspiration")
_FREQUENCY_BANDS: Final = ("LOW", "MEDIUM", "HIGH")
_REACHES_FLOOR: Final = ("LIKELY", "UNSURE", "UNLIKELY")


class CardFormatError(ValueError):
    """カードが書式に合わない（`CARD_FORMAT`）。`problems` に食い違いを並べる。"""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = tuple(problems)


@dataclass(frozen=True, slots=True)
class Axis:
    """格子の軸 1 本（実験設定の `search_plan.axes` の要素と同じ形）。"""

    instance: str
    parameter: str
    values: tuple[bool | int | float | str, ...]

    def as_mapping(self) -> dict[str, object]:
        return {"instance": self.instance, "parameter": self.parameter, "values": list(self.values)}


@dataclass(frozen=True, slots=True)
class Rationale:
    """理由の欄の 3 つの文（D47 §3.1、決定 D47-P2）。"""

    counterparty: str
    persistence: str
    falsification: str

    def items(self) -> tuple[tuple[str, str], ...]:
        """`(項目の名前, 文)` の並び（`RATIONALE_KEYS` の順）。"""
        return tuple((key, getattr(self, key)) for key in RATIONALE_KEYS)


@dataclass(frozen=True, slots=True)
class Card:
    """読んだカード（`raw` はファイルのバイト列。凍結の SHA-256 の対象。D25 §3.4）。

    `request` は版 2 と版 3 の人間の口の人間の原文（ほかは `None`）。`rationale`・`idea_kind` は
    版 3 の理由の欄と種類の札、`idea_id` は版 3 の AI の口の発想の識別子（無ければ `None`。D47
    §3.2）。`stages`・`no_stages_reason` は版 4 の段の一覧と、段を書けない理由（どちらか 1 つ。版
    1〜3 はどちらも `None`。D45 §19）。生成のツールはどれも写さない（生成物は同じ戦略と格子の版 1 の
    カードと同じ）。
    """

    raw: bytes
    card_id: str
    mouth: str
    created_at: str
    title: str
    symbol: str
    rule: str
    strategy: Mapping[str, Any]
    axes: tuple[Axis, ...]
    prediction: str
    inspiration: str
    frequency_band: str
    reaches_floor: str
    favored_regimes: tuple[str, ...] | None
    read_scope: tuple[str, ...] | None
    schema_version: int
    request: str | None
    rationale: Rationale | None = None
    idea_kind: str | None = None
    idea_id: str | None = None
    stages: tuple[Stage, ...] | None = None
    no_stages_reason: str | None = None

    @property
    def experiment_id(self) -> str:
        """実験と戦略の識別子（第3.2節）。"""
        return experiment_id_of(self.card_id, self.symbol)


def experiment_id_of(card_id: str, symbol: str) -> str:
    """`c_<口の 1 文字><YYYYMMDD>_<title の - を _ に>_<通貨の小文字>`（第3.2節、仮置き 4）。"""
    matched = CARD_ID_PATTERN.fullmatch(card_id)
    if matched is None:
        raise ValueError(f"カードの識別子の形でない: {card_id!r}")
    title = matched["title"].replace("-", "_")
    return f"c_{matched['mouth']}{matched['date']}_{title}_{symbol.lower()}"


def _numbers(text: str) -> set[Decimal]:
    found: set[Decimal] = set()
    for token in _NUMBER.findall(unicodedata.normalize("NFKC", text)):
        try:
            found.add(Decimal(token).normalize())
        except InvalidOperation:  # pragma: no cover - 正規表現が数だけを拾う
            continue
    return found


def strategy_values(value: object) -> set[Decimal]:
    """宣言・格子の値に現れる数（数の値と、文字列の値の中の数）。"""
    if isinstance(value, bool):
        return set()
    if isinstance(value, int | float):
        return _numbers(str(value))
    if isinstance(value, str):
        return _numbers(value)
    if isinstance(value, Mapping):
        return {number for item in value.values() for number in strategy_values(item)}
    if isinstance(value, list | tuple):
        return {number for item in value for number in strategy_values(item)}
    return set()


def _parameter_values(strategy: object) -> set[Decimal]:
    """各使用箇所の `parameters` に書いた値だけに現れる数（系列名・版・名前の数は入れない）。"""
    if not isinstance(strategy, Mapping):
        return set()
    components = strategy.get("components")
    found: set[Decimal] = set()
    for component in components if isinstance(components, list) else []:
        parameters = component.get("parameters") if isinstance(component, Mapping) else None
        for spec in parameters.values() if isinstance(parameters, Mapping) else []:
            if isinstance(spec, Mapping):
                found |= strategy_values(spec.get("value"))
    return found


def _axis_values(grid: object) -> set[Decimal]:
    """格子の各軸の `values` だけに現れる数。"""
    axes = grid.get("axes") if isinstance(grid, Mapping) else None
    return {
        number
        for axis in (axes if isinstance(axes, list) else [])
        if isinstance(axis, Mapping)
        for number in strategy_values(axis.get("values"))
    }


def unreadable_digits(text: str) -> list[str]:
    """数字の分類 N の文字のうち、NFKC で半角の数字（`[0-9]`）にならないもの（ローマ数字・分数・
    他の文字体系の数字など。PR 6 の検査 6 と同じ扱い）。丸数字・全角数字は半角になるので読める。"""
    return [
        character
        for character in text
        if unicodedata.category(character).startswith("N")
        and _NUMBER.fullmatch(unicodedata.normalize("NFKC", character)) is None
    ]


def series_symbols(strategy: object) -> set[str]:
    """戦略の宣言が読む市場データと起動の系列の通貨（`market:<通貨>/…`・`series: <通貨>/…`）。"""
    found: set[str] = set()
    components = strategy.get("components") if isinstance(strategy, Mapping) else None
    for component in components if isinstance(components, list) else []:
        if not isinstance(component, Mapping):
            continue
        inputs = component.get("inputs")
        for sources in inputs.values() if isinstance(inputs, Mapping) else []:
            for source in sources if isinstance(sources, list) else [sources]:
                if isinstance(source, str) and source.startswith("market:"):
                    found.add(source[len("market:") :].split("/", 1)[0])
        triggers = component.get("triggers")
        for trigger in triggers if isinstance(triggers, list) else []:
            series = trigger.get("series") if isinstance(trigger, Mapping) else None
            if isinstance(series, str):
                found.add(series.split("/", 1)[0])
    return found


def rule_numbers_outside(rule: str, strategy: object, grid: object) -> set[Decimal]:
    """`rule` の数のうち、部品のパラメータの値にも格子の値にも無いもの（仮置き 6）。

    許すのは、各使用箇所の `parameters` の値と格子の軸の `values` に現れる数だけ。系列名
    （`1h`・`15m`）・部品の版・使用箇所の名前に現れる数は許さない（Codex 2 巡目の指摘。仮置き 6 の
    字句「部品のパラメータか格子の値に現れる数だけ」のとおり）。
    """
    return _numbers(rule) - (_parameter_values(strategy) | _axis_values(grid))


def _text(data: Mapping[str, Any], key: str, problems: list[str]) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        problems.append(f"`{key}`: 空でない文字列でない")
        return ""
    return value


def _one_of(
    data: Mapping[str, Any], key: str, vocabulary: Iterable[str], problems: list[str]
) -> str:
    value = data.get(key)
    allowed = tuple(vocabulary)
    if value not in allowed:
        problems.append(f"`{key}`: 語彙（{' / '.join(allowed)}）の外")
        return ""
    assert isinstance(value, str)  # noqa: S101 - 語彙は文字列だけ
    return value


def _axes(data: Mapping[str, Any], problems: list[str]) -> tuple[Axis, ...]:
    grid = data.get("grid")
    if not isinstance(grid, dict) or set(grid) != {"axes"}:
        problems.append("`grid`: `axes` だけを持つ mapping でない")
        return ()
    raw_axes = grid["axes"]
    if not isinstance(raw_axes, list) or not raw_axes:
        problems.append("`grid.axes`: 1 本以上の並びでない")
        return ()
    axes: list[Axis] = []
    for index, item in enumerate(raw_axes):
        where = f"`grid.axes[{index}]`"
        if not isinstance(item, dict) or set(item) != {"instance", "parameter", "values"}:
            problems.append(f"{where}: `instance`・`parameter`・`values` の mapping でない")
            continue
        instance, parameter, values = item["instance"], item["parameter"], item["values"]
        if not isinstance(instance, str) or not instance or not isinstance(parameter, str):
            problems.append(f"{where}: `instance`・`parameter` が文字列でない")
            continue
        if (
            not isinstance(values, list)
            or not values
            or not all(isinstance(v, bool | int | float | str) for v in values)
        ):
            problems.append(f"{where}.values: 値（真偽・数・文字列）の 1 つ以上の並びでない")
            continue
        axes.append(Axis(instance, parameter, tuple(values)))
    keys = [(axis.instance, axis.parameter) for axis in axes]
    if len(set(keys)) != len(keys):
        problems.append("`grid.axes`: 同じ軸が 2 度ある")
    return tuple(axes)


def _strategy(data: Mapping[str, Any], problems: list[str]) -> Mapping[str, Any]:
    strategy = data.get("strategy")
    if not isinstance(strategy, dict):
        problems.append("`strategy`: mapping でない")
        return {}
    missing = [key for key in STRATEGY_KEYS if key not in strategy]
    extra = [key for key in strategy if key not in STRATEGY_KEYS]
    if missing:
        problems.append(f"`strategy`: 必須の項目が無い（{', '.join(missing)}）")
    if extra:
        problems.append(
            f"`strategy`: 書式に無い項目（{', '.join(map(str, extra))}。"
            "`schema_version`・`strategy_id`・`version` は生成のツールが入れる）"
        )
    components = strategy.get("components")
    if not isinstance(components, list) or not components:
        problems.append("`strategy.components`: 1 つ以上の並びでない")
    elif not all(isinstance(item, dict) for item in components):
        problems.append("`strategy.components`: 要素が mapping でない")
    for key in ("entry_policy", "opportunity_validity", "roles", "opportunity_concurrency"):
        if key in strategy and not isinstance(strategy[key], dict):
            problems.append(f"`strategy.{key}`: mapping でない")
    return strategy


def _axis_first_values(
    strategy: Mapping[str, Any], axes: Sequence[Axis], problems: list[str]
) -> None:
    """軸のパラメータを戦略に書いたなら、その値は格子の先頭の値（第3.1節。前例のとおり）。"""
    components = strategy.get("components")
    if not isinstance(components, list):
        return
    by_id = {
        item.get("instance_id"): item
        for item in components
        if isinstance(item, dict) and isinstance(item.get("instance_id"), str)
    }
    for axis in axes:
        component = by_id.get(axis.instance)
        if component is None:
            problems.append(
                f"格子の軸 `{axis.instance}.{axis.parameter}`: その使用箇所が戦略に無い"
            )
            continue
        parameters = component.get("parameters")
        written = parameters.get(axis.parameter) if isinstance(parameters, dict) else None
        if isinstance(written, dict) and "value" in written:
            value = written["value"]
            first = axis.values[0]
            if type(value) is not type(first) or value != first:
                problems.append(
                    f"格子の軸 `{axis.instance}.{axis.parameter}`: 戦略に書いた値が格子の先頭の値と"
                    "違う（第3.1節）"
                )


def _optional_names(
    data: Mapping[str, Any], key: str, problems: list[str]
) -> tuple[str, ...] | None:
    if key not in data:
        return None
    value = data[key]
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        problems.append(f"`{key}`: 空でない文字列の並びでない")
        return None
    if len(set(value)) != len(value):
        problems.append(f"`{key}`: 同じものが 2 度ある")
    return tuple(value)


def _read_scope(
    data: Mapping[str, Any],
    mouth: str,
    allowed: Collection[str] | None,
    problems: list[str],
) -> tuple[str, ...] | None:
    scope = _optional_names(data, "read_scope", problems)
    if mouth == "ai" and "read_scope" not in data:
        problems.append("`read_scope`: AI の口のカードに無い（第3.1節）")
    if scope is not None:
        if not scope:
            problems.append("`read_scope`: 空の並び")
        for path in scope:
            if path.startswith("/") or "\\" in path or ".." in path.split("/"):
                problems.append(f"`read_scope`: 相対パスでない（{path!r}）")
            elif allowed is not None and path not in allowed:
                problems.append(
                    f"`read_scope`: エージェント入力用ディレクトリの一覧に無いパス（{path!r}。"
                    "第5.2節）"
                )
    return scope


def rationale_overlaps(data: Mapping[str, Any]) -> list[str]:
    """理由の欄の 3 つの文が、互いに同じ文か、`rule`・`prediction`・`inspiration` と同じ文か
    （D47 §3.3、決定 D47-P2）。CI（`runner_ci/records.py`）も同じ関数を使う。

    形の合わない値（文字列でない・空）は見ない（形の検査が別に落とす）。
    """
    rationale = data.get(_RATIONALE)
    if not isinstance(rationale, Mapping):
        return []
    texts = {
        key: same_text_key(value)
        for key in RATIONALE_KEYS
        if isinstance(value := rationale.get(key), str) and value.strip()
    }
    problems: list[str] = []
    keys = list(texts)
    for index, key in enumerate(keys):
        for other in keys[index + 1 :]:
            if texts[key] == texts[other]:
                problems.append(
                    f"`{_RATIONALE}.{key}` と `{_RATIONALE}.{other}` が同じ文（D47 §3.3）"
                )
    for key, text in texts.items():
        for field in _COMPARED_TEXTS:
            value = data.get(field)
            if isinstance(value, str) and same_text_key(value) == text:
                problems.append(f"`{_RATIONALE}.{key}` が `{field}` と同じ文（D47 §3.3）")
    return problems


def _rationale(data: Mapping[str, Any], problems: list[str]) -> Rationale | None:
    """理由の欄（D47 §3.1・§3.3）: 3 つの文がそろい、空でなく、数字が無く、同じ文でない。"""
    value = data.get(_RATIONALE)
    if not isinstance(value, dict) or set(value) != set(RATIONALE_KEYS):
        problems.append(
            f"`{_RATIONALE}`: {'・'.join(f'`{key}`' for key in RATIONALE_KEYS)} の mapping でない"
            "（D47 §3.1）"
        )
        return None
    texts: dict[str, str] = {}
    for key in RATIONALE_KEYS:
        text = value[key]
        if not isinstance(text, str) or not text.strip():
            problems.append(f"`{_RATIONALE}.{key}`: 空でない文字列でない")
            continue
        if has_digit(text):
            problems.append(f"自由文 `{_RATIONALE}.{key}` に数字がある（D47 §3.3）")
        texts[key] = text
    problems.extend(rationale_overlaps(data))
    if len(texts) != len(RATIONALE_KEYS):
        return None
    return Rationale(**texts)


def _idea_id(data: Mapping[str, Any], problems: list[str]) -> str | None:
    if _IDEA_ID not in data:
        return None
    value = data[_IDEA_ID]
    if not isinstance(value, str) or IDEA_ID_PATTERN.fullmatch(value) is None:
        problems.append(f"`{_IDEA_ID}`: 英小文字・数字・`-` の 3〜64 字でない（D47 §6.2）")
        return None
    return value


def _created_at(data: Mapping[str, Any], problems: list[str]) -> str:
    value = data.get("created_at")
    if not isinstance(value, str) or _UTC_TIME.fullmatch(value) is None:
        problems.append("`created_at`: UTC の時刻（YYYY-MM-DDTHH:MM:SSZ の文字列）でない")
        return ""
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        problems.append("`created_at`: 時刻として成り立たない")
        return ""
    return value


def parse_card(
    raw: bytes,
    *,
    path: str | None = None,
    allowed_read_paths: Collection[str] | None = None,
    new_card: bool = False,
) -> Card:
    """カードのバイト列を読み、第3.5節の検査 1（書式）を当てる。

    `path` を渡すと、ファイル名（拡張子 `.yaml` を除く）がカードの識別子と同じことも確かめる。
    `allowed_read_paths` を渡すと、`read_scope` がその中のパスだけであることを確かめる（発想役の
    エージェント入力用ディレクトリの一覧。第5.2節）。`new_card` は新しく足すカード（発想役のカードの
    受け取りと、カードを置く前の `check`）で、版 3 を求める（D47 §3.2、決定 D47-P3）。
    段 1 の取り出しは版 1〜4 を受ける（決定 D47-P11、D45 §19）。合わなければ `CardFormatError`。
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise CardFormatError(["UTF-8 でない"]) from None
    try:
        data = load_yaml_mapping(Path(path or "card.yaml"), text=text)
    except ConfigError as exc:
        located = re.search(r"line \d+", str(exc))
        where = f"（{located[0]}）" if located else ""
        raise CardFormatError([f"YAML として読めない{where}"]) from None
    plain = plain_problems(data, "card")
    if plain:
        raise CardFormatError(plain)
    problems: list[str] = []
    version = data.get("schema_version")
    known_version = not isinstance(version, bool) and version in CARD_SCHEMA_VERSIONS
    # `3.0` のような整数と等しい数も今までどおり受け、整数の版に直す（CI の `card_version` と同じ
    # 判定。Codex 1 巡目の指摘）。
    version_number = (
        next(number for number in CARD_SCHEMA_VERSIONS if number == version) if known_version else 0
    )
    with_rationale = known_version and version in RATIONALE_SCHEMA_VERSIONS
    with_stages = known_version and version == STAGES_SCHEMA_VERSION
    stated_mouth = data.get("mouth")
    # 版 2 は人間の口だけ（AI の口は下で落とす）。版 3・4 は人間の口だけが `request` を持つ。
    with_request = known_version and (
        version == REQUEST_SCHEMA_VERSION or (with_rationale and stated_mouth == "human")
    )
    required = (
        *_REQUIRED,
        *((_REQUEST,) if with_request else ()),
        *((_RATIONALE, _IDEA_KIND) if with_rationale else ()),
    )
    optional = (
        *_OPTIONAL,
        *((_IDEA_ID,) if with_rationale and stated_mouth == "ai" else ()),
        *(_VERSION_4_KEYS if with_stages else ()),
    )
    missing = [key for key in required if key not in data]
    extra = [key for key in data if key not in required and key not in optional]
    misplaced_request = known_version and _REQUEST in extra
    misplaced_v3 = [key for key in _VERSION_3_KEYS if known_version and key in extra]
    misplaced_v4 = [key for key in _VERSION_4_KEYS if known_version and key in extra]
    for key in (*((_REQUEST,) if misplaced_request else ()), *misplaced_v3, *misplaced_v4):
        extra.remove(key)
    if missing:
        problems.append(f"必須の項目が無い（{', '.join(missing)}）")
    if extra:
        problems.append(f"書式に無い項目（{', '.join(map(str, extra))}）")
    if not known_version:
        problems.append(
            f"`schema_version`: {' か '.join(map(str, CARD_SCHEMA_VERSIONS))} でない"
            "（D30 §3.2、D47 §3.2）"
        )
    elif new_card and version != LATEST_SCHEMA_VERSION:
        problems.append(
            f"`schema_version`: 新しく足すカードは版 {LATEST_SCHEMA_VERSION}（理由の欄と種類の札を"
            "持つ版。D47 §3.2）"
            + ("。版 4 は押し目の実例の後から（D45 §19）" if with_stages else "")
        )
    if misplaced_request and with_rationale:
        problems.append(
            f"`{_REQUEST}`: 人間の口だけの項目（AI の口のカードには書けない。D47 §3.2）"
        )
    elif misplaced_request:
        problems.append(
            f"`{_REQUEST}`: 書式の版 {REQUEST_SCHEMA_VERSION} の項目（版 1 のカードには書けない。"
            "D30 §3.2）"
        )
    if with_rationale and _IDEA_ID in misplaced_v3:
        misplaced_v3.remove(_IDEA_ID)
        problems.append(f"`{_IDEA_ID}`: AI の口だけの項目（D47 §3.2）")
    if misplaced_v3:
        problems.append(
            f"{'・'.join(f'`{key}`' for key in misplaced_v3)}: 書式の版 {RATIONALE_SCHEMA_VERSION}"
            " の項目（版 1・2 のカードには書けない。D47 §3.2）"
        )
    if misplaced_v4:
        problems.append(
            f"{'・'.join(f'`{key}`' for key in misplaced_v4)}: 書式の版 {STAGES_SCHEMA_VERSION}"
            f" の項目（版 1〜{STAGES_SCHEMA_VERSION - 1} のカードには書けない。D45 §4.2）"
        )
    card_id = data.get("id")
    if not isinstance(card_id, str) or CARD_ID_PATTERN.fullmatch(card_id) is None:
        problems.append("`id`: `<口の 1 文字>-<YYYYMMDD>-<短い名前>` の形でない（仮置き 4）")
        card_id = ""
    mouth = _one_of(data, "mouth", MOUTHS, problems)
    if known_version and version == REQUEST_SCHEMA_VERSION and mouth == "ai":
        problems.append(
            f"`schema_version`: 版 {REQUEST_SCHEMA_VERSION}（人間の原文 `{_REQUEST}` を持つ）は"
            f"人間の口だけ。AI の口のカードは版 1 か版 {RATIONALE_SCHEMA_VERSION}"
            "（D30 の仮置き 23、D47 §3.2）"
        )
    # 人間の原文はそのまま残す項目なので、空でない文字列であることだけを見る。数字の検査
    # （自由文・`rule` の数）は当てない（D30 の仮置き 22）。
    request = _text(data, _REQUEST, problems) if with_request and _REQUEST in data else None
    created_at = _created_at(data, problems)
    title = data.get("title")
    if not isinstance(title, str) or _TITLE_PATTERN.fullmatch(title) is None:
        problems.append("`title`: 英小文字・数字・`-` の 3〜24 字でない")
        title = ""
    if card_id and mouth and created_at and title:
        expected = f"{MOUTHS[mouth]}-{created_at[:10].replace('-', '')}-{title}"
        if card_id != expected:
            problems.append("`id`: `<口>-<created_at の日付>-<title>` と違う（第3.2節）")
    if path is not None and card_id and Path(path).name != f"{card_id}.yaml":
        problems.append("ファイル名がカードの識別子と違う")
    symbol = _one_of(data, "symbol", sorted(SYMBOLS), problems)
    rule = _text(data, "rule", problems)
    strategy = _strategy(data, problems)
    axes = _axes(data, problems)
    prediction = _text(data, "prediction", problems)
    inspiration = _text(data, "inspiration", problems)
    for key, value in (("prediction", prediction), ("inspiration", inspiration)):
        if has_digit(value):
            problems.append(f"自由文 `{key}` に数字がある（仮置き 6）")
    if rule and unreadable_digits(rule):
        problems.append(
            "`rule` に、半角・全角の数字として読めない数字（ローマ数字・丸数字の一部など）がある"
            "（仮置き 6）"
        )
    elif rule and rule_numbers_outside(rule, data.get("strategy"), data.get("grid")):
        problems.append("`rule` の数に、戦略のパラメータにも格子の値にも無いものがある（仮置き 6）")
    others = series_symbols(data.get("strategy")) - {symbol} if symbol else set()
    if others:
        problems.append(
            f"戦略が `symbol` と違う通貨の系列を読む（{', '.join(sorted(others))}。"
            "実験の執行系列は `symbol` の通貨だけ）"
        )
    estimate = data.get("evidence_estimate")
    band = floor = ""
    if not isinstance(estimate, dict) or set(estimate) != {"frequency_band", "reaches_floor"}:
        problems.append("`evidence_estimate`: `frequency_band`・`reaches_floor` の mapping でない")
    else:
        band = _one_of(estimate, "frequency_band", _FREQUENCY_BANDS, problems)
        floor = _one_of(estimate, "reaches_floor", _REACHES_FLOOR, problems)
    regimes = _optional_names(data, "favored_regimes", problems)
    scope = _read_scope(data, mouth, allowed_read_paths, problems)
    if strategy and axes:
        _axis_first_values(strategy, axes, problems)
    rationale = idea_kind = idea_id = None
    if with_rationale:
        rationale = _rationale(data, problems)
        idea_kind = _one_of(data, _IDEA_KIND, IDEA_KINDS, problems) or None
        idea_id = _idea_id(data, problems) if mouth == "ai" else None
    if with_stages:
        problems.extend(stage_field_problems(data))
    if problems:
        raise CardFormatError(problems)
    return Card(
        raw=raw,
        card_id=card_id,
        mouth=mouth,
        created_at=created_at,
        title=title,
        symbol=symbol,
        rule=rule,
        strategy=freeze(strategy),
        axes=axes,
        prediction=prediction,
        inspiration=inspiration,
        frequency_band=band,
        reaches_floor=floor,
        favored_regimes=regimes,
        read_scope=scope,
        # 問題が無ければ版は 1〜4 のどれか（`CARD_SCHEMA_VERSIONS`）。
        schema_version=version_number,
        request=request,
        rationale=rationale,
        idea_kind=idea_kind,
        idea_id=idea_id,
        stages=parse_stages(data[STAGES_KEY]) if with_stages and STAGES_KEY in data else None,
        no_stages_reason=data[NO_STAGES_KEY] if with_stages and NO_STAGES_KEY in data else None,
    )
