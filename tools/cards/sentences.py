"""カードの戦略から、部品の説明を使って機械的に日本語の文を組み立てる（D30 §4.2・§4.3）。

**AI を呼ばない**。同じ戦略（と同じ格子の軸）からは、いつも同じ文が出る。

- 部品の文は、部品の契約の説明（`ComponentDescription`。`src/` のカタログに登録したもの）の
  文の型 `template` の `{名前}` に、つながった入力とパラメータの値を差し込んで作る。短い名前・
  文の型・入力とパラメータの説明は登録のものをそのまま使い、このツールの中で言い換えない。
- 入力が別の部品の出力なら、その部品の文を「」で囲んで入れ子で差し込む。深さ 3 を超えたら
  部品の短い名前で止める（D30 §4.2）。市場の入力は研究の画面の訳（`describe_ref`）を使う。
- 役割（入る合図・注文など）が担う出力を別の部品が読むときは、文を繰り返さずに【入る合図】の
  ように役割の名前で指す（仮置き。PR 本文の一覧）。
- パラメータの値は、その説明に「値 = 意味」の形があれば「LONG（価格が水準より上になったら買い）」
  のように意味を添える（説明の文の一部をそのまま写す。仮置き）。格子の軸のパラメータは
  「50 / 100（探索する値）」と全部の値を並べる。
- 交差を見る部品（ブレイクアウト）は、配線どおりの文に、決まった言い換え 1 つを並べる
  （D30 の仮置き 12）。言い換えは入力の入れ替えと向きの裏返しだけで作る。
- 部品がカタログに無い・説明が無いときは、推測の文を書かずに「〔説明が無い部品 …〕」と出し、
  `problems` に理由を残す（D30 の仮置き 11）。

`entry_exit_conditions` の「Entry の条件」「Exit の条件」は読み戻しが使う。トレードの図のツール
（もとはこの文を使っていた。D30 §5.4 の 7）は D41 の実装 PR 5 で消した（D41 §5 の 4、D41-5 (a)）。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from string import Formatter
from typing import Any, Final

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ComponentRegistry, ContractKey
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.description import ComponentDescription
from odyssey_fx.strategy.declarations.specs import StrValue
from tools.viewer.names import describe_ref, timeframe_name

__all__ = [
    "ENTRY_ROLES",
    "EXIT_ROLES",
    "MAX_DEPTH",
    "MISSING_MARK",
    "ROLE_LABELS",
    "ROLE_ORDER",
    "Axes",
    "ConditionTexts",
    "Line",
    "StrategyText",
    "describe_strategy",
    "entry_exit_conditions",
]

#: 格子の軸（`(使用箇所, パラメータ)` → 値の並び）。
Axes = Mapping[tuple[str, str], Sequence[object]]

#: 入れ子で差し込む深さの上限（D30 §4.2）。超えたら部品の短い名前で止める。
MAX_DEPTH: Final = 3
#: 説明を出せない部品の印（推測の文の代わり。D30 の仮置き 11）。
MISSING_MARK: Final = "〔説明が無い部品"

#: 役割の並び（上から読む順。D30 §4.3 の章 1）。
ROLE_ORDER: Final = ("market_state", "trigger", "execution_filter", "order", "protection", "exit")
#: 「Entry の条件」に入れる役割と、「Exit の条件」に入れる役割。
ENTRY_ROLES: Final = ("market_state", "trigger", "execution_filter", "order")
EXIT_ROLES: Final = ("protection", "exit")
#: 役割の見出し。
ROLE_LABELS: Final[Mapping[str, str]] = {
    "market_state": "取引してよい向き（市場状態）",
    "trigger": "入る合図（取引機会）",
    "execution_filter": "入る前の確認",
    "order": "注文",
    "protection": "損切り",
    "exit": "出口（利確など）",
}
#: 役割が担う出力を別の部品が読むときの呼び名（文を繰り返さない）。
_ROLE_REFS: Final[Mapping[str, str]] = {
    "market_state": "【取引してよい向き】",
    "trigger": "【入る合図】",
    "execution_filter": "【入る前の確認】",
    "order": "【注文】",
    "protection": "【損切り】",
    "exit": "【出口】",
}
#: 実行の文脈の入力（`runtime:`）。建玉などは研究の画面の訳を使う。
_RUNTIME_OPPORTUNITY: Final = "runtime:OPPORTUNITY"

#: 交差を見る部品の決まった言い換え（D30 の仮置き 12）: 部品 → (価格の入力, 水準の入力,
#: 向きのパラメータ, 向きの値 → 言い換えで水準が価格を抜ける向き)。
#: ブレイクアウトの LONG は「価格が水準より下の状態から上の状態に変わった足」なので、同じことを
#: 「水準が価格を下に抜けた」とも言える（SHORT は上に抜けた）。
_CROSSING: Final[Mapping[str, tuple[str, str, str, Mapping[str, str]]]] = {
    "breakout_trigger": ("price", "level", "direction", {"LONG": "下", "SHORT": "上"}),
}

#: 取引の向きの値（`TradeDirection`）の日本語。
_SIDES: Final[Mapping[str, str]] = {"LONG": "買い", "SHORT": "売り"}
#: 向きのパラメータを持たず、1 つの部品で買いと売りの両方の合図を出す入る合図の部品と版
#: （D45 §5.1.1 の両方の向きのブレイクアウト）。向きは「買いと売り」と書く。
_BOTH_SIDES_TRIGGERS: Final = frozenset({("breakout_trigger", 3)})
#: 両方の向きの部品の向きの文。
_BOTH_SIDES: Final = "買いと売り"
_DIRECTION_VALUES: Final = frozenset({"LONG", "SHORT"})

#: 時間足の並び（短い順）。研究の画面の系列の名前（`1h`・`1d_ny17` など）。
_TIMEFRAME_ORDER: Final = ("1m", "5m", "15m", "30m", "1h", "4h_ny17", "1d_ny17")
_MARKET_SERIES: Final = re.compile(r"^market:(?P<series>[A-Z]+/[^/:]+/[a-z]+):\w+$")

#: 確認の待ち方（`entry_policy`）・取引機会を有効に保つ条件（`opportunity_validity`）・同時の数
#: （`opportunity_concurrency`）の語彙の文（D04 §10）。
#: 束縛の向き（D05 §7.3）: `REQUIRE_UNTIL_ORDER_REQUEST` は確認のたびと注文の直前に読み直し、
#: 成り立たなくなっていれば取引機会を終わらせる（Entry の条件に入る）。`SNAPSHOT_AT_OPPORTUNITY`
#: は合図の時点の値を記録に固定するだけで、成り立つことは求めない（Entry の条件に入れない。
#: Codex 2 巡目）。値は (行の鍵, 見出し, 文の後半)。
_VALIDITY_MODES: Final[Mapping[str, tuple[str, str, str]]] = {
    "REQUIRE_UNTIL_ORDER_REQUEST": (
        "validity",
        "取引機会を有効に保つ条件",
        "を確認のたびと注文を出す直前に読み直し、成り立っていなければ取引機会を終わらせる",
    ),
    "SNAPSHOT_AT_OPPORTUNITY": (
        "snapshot",
        "合図の時点で固定する値",
        "の合図の時点の値を記録に固定し、以後は読み直さない（成り立つことは求めない）",
    ),
}
_ON_NEW_TRIGGER: Final[Mapping[str, str]] = {
    "KEEP_EXISTING": (
        "上限に達しているときに新しい合図が出たら、今の取引機会を残し、新しい合図は見送る"
    ),
    # 発注試行中の取引機会は置き換えない（D05 §7.4 の手順 3a。Codex 3 巡目）。
    "SUPERSEDE_EXISTING": (
        "上限に達しているときに新しい合図が出たら、発注の途中でない取引機会のうち最も古い 1 件を"
        "終わらせて新しい合図に置き換える。発注の途中のものしか無ければ、新しい合図は見送る"
    ),
}
_ON_ORDER_ACCEPTED: Final[Mapping[str, str]] = {
    "KEEP_OTHERS": "注文が受け付けられても、ほかの取引機会は残す",
    "CLOSE_OTHERS": "注文が受け付けられたら、ほかの取引機会を終わらせる",
}


@dataclass(frozen=True, slots=True)
class Line:
    """機械の文 1 行。`alternatives` は決まった言い換え（D30 の仮置き 12）。"""

    key: str
    label: str
    text: str
    alternatives: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ConditionTexts:
    """「Entry の条件」「Exit の条件」の機械の文（トレードの図と読み戻しの章 1）。

    `problems` は説明を出せなかった部品の理由（空でなければ、文の中にその部品の印がある）。
    """

    entry: tuple[Line, ...]
    exit: tuple[Line, ...]
    problems: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ComponentText:
    """部品 1 つの機械の文と、パラメータの説明（読み戻しの章 2）。"""

    instance: str
    component: str
    version: object
    name: str | None
    text: str
    alternatives: tuple[str, ...]
    parameters: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True, slots=True)
class StrategyText:
    """戦略 1 つの機械の文の全部（読み戻しの章 1〜3）。"""

    headline: str
    side: str
    timeframes: tuple[str, ...]
    conditions: ConditionTexts
    roles: tuple[tuple[Line, tuple[ComponentText, ...]], ...]
    unreached: tuple[ComponentText, ...]
    waiting: tuple[Line, ...]
    problems: tuple[str, ...]


def _sequence(value: object) -> list[Any]:
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return list(value)
    return []


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _value_text(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _meaning(description: str, value: str) -> str | None:
    """パラメータの説明の「値 = 意味」から、その値の意味を写す（無ければ `None`）。"""
    found = re.search(r"(?:^|[、（(])\s*" + re.escape(value) + r"\s*=\s*([^、）)]+)", description)
    return found.group(1).strip() if found else None


def _with_meaning(value: object, description: str) -> str:
    text = _value_text(value)
    meaning = _meaning(description, text)
    return f"{text}（{meaning}）" if meaning else text


class _Describer:
    """戦略 1 つの部品の文を組み立てる（同じ入力から同じ文）。"""

    def __init__(self, strategy: Mapping[str, Any], axes: Axes, catalog: ComponentRegistry):
        self.strategy = strategy
        self.axes = axes
        self.catalog = catalog
        self.components: dict[str, Mapping[str, Any]] = {}
        for item in _sequence(strategy.get("components")):
            instance = _mapping(item).get("instance_id")
            if isinstance(instance, str) and instance not in self.components:
                self.components[instance] = _mapping(item)
        self.roles: dict[str, str] = {
            str(role): str(ref)
            for role, ref in _mapping(strategy.get("roles")).items()
            if isinstance(ref, str)
        }
        self.role_of_output = {ref: role for role, ref in self.roles.items()}
        self.problems: list[str] = []

    # --- 部品の契約と説明 -------------------------------------------------------------

    def _problem(self, text: str) -> None:
        if text not in self.problems:
            self.problems.append(text)

    def contract(self, instance: str) -> ComponentContract | None:
        component = self.components[instance]
        name, version = component.get("component"), component.get("component_version")
        registration = None
        if isinstance(name, str) and isinstance(version, int) and not isinstance(version, bool):
            try:
                registration = self.catalog.get(ContractKey(name, version))
            except KernelValueError:
                registration = None
        if registration is None:
            self._problem(f"部品 {instance}（{name} 版 {version}）: 部品のカタログに無い")
            return None
        return registration.contract

    def description(self, instance: str) -> ComponentDescription | None:
        contract = self.contract(instance)
        if contract is None:
            return None
        if contract.description is None:
            component = self.components[instance]
            self._problem(
                f"部品 {instance}（{component.get('component')} 版 "
                f"{component.get('component_version')}）: 部品の説明が無い"
            )
        return contract.description

    @staticmethod
    def missing(instance: str) -> str:
        return f"{MISSING_MARK} {instance}〕"

    # --- 差し込む文 ---------------------------------------------------------------------

    def source(self, text: str, depth: int) -> str:
        """入力の参照元 1 つの文。"""
        if text.startswith("output:"):
            ref = text[len("output:") :]
            role = self.role_of_output.get(ref)
            if role is not None:
                return _ROLE_REFS.get(role, role)
            instance, _, output = ref.partition(".")
            if instance not in self.components:
                self._problem(f"入力 {text}: その部品が戦略に無い")
                return f"〔戦略に無い部品 {instance}〕"
            nested = f"「{self.sentence(instance, depth + 1)}」"
            part = self.output_part(instance, output)
            return nested if part is None else f"{nested}のうち「{part}」"
        if text == _RUNTIME_OPPORTUNITY:
            return _ROLE_REFS["trigger"]
        return describe_ref(text)

    def output_part(self, instance: str, output: str) -> str | None:
        """出力が 2 つ以上ある部品の、どの出力を読むか（出力の説明の最初の文）。

        出力が 1 つの部品は部品の文だけで足りるので `None`（既存の部品の文は変わらない）。
        D36 の山と谷を使う部品は出力が複数あり、同じ部品の別の出力（例: 新しい買いを止める
        上昇の判定と、手仕舞いに使う押し安値を割っていないか）を読み分ける（D36 §4.11）。
        """
        contract = self.contract(instance)
        if contract is None or len(contract.outputs) < 2:
            return None
        description = contract.description
        note = description.outputs.get(output) if description is not None else None
        if not note:
            return f"出力 {output}"
        return note.split("。", 1)[0]

    def input_text(self, instance: str, name: str, depth: int) -> str:
        sources = _sequence(_mapping(self.components[instance].get("inputs")).get(name))
        if not sources:
            return f"〔つながっていない入力 {name}〕"
        return "、".join(self.source(str(item), depth) for item in sources)

    def parameter_value(self, instance: str, name: str) -> object | None:
        spec = _mapping(_mapping(self.components[instance].get("parameters")).get(name))
        return spec.get("value") if "value" in spec else None

    def parameter_text(self, instance: str, name: str, contract: ComponentContract) -> str:
        description = contract.description
        note = description.parameters.get(name, "") if description is not None else ""
        axis = self.axes.get((instance, name))
        if axis is not None:
            values = " / ".join(_with_meaning(value, note) for value in axis)
            return f"{values}（探索する値）"
        value = self.parameter_value(instance, name)
        if value is not None:
            return _with_meaning(value, note)
        spec = contract.parameters.get(name)
        if spec is not None and spec.default is not None:
            return f"{_with_meaning(spec.default.value, note)}（既定）"
        return f"〔値が無い {name}〕"

    def sentence(self, instance: str, depth: int = 1) -> str:
        """部品 1 つの文（文の型に入力とパラメータを差し込んだもの）。"""
        description = self.description(instance)
        if description is None:
            return self.missing(instance)
        if depth > MAX_DEPTH:
            return f"{description.name}（{instance}）"
        contract = self.contract(instance)
        assert contract is not None  # noqa: S101 - 説明があれば契約もある
        out: list[str] = []
        for literal, field, _spec, _conversion in Formatter().parse(description.template):
            out.append(literal)
            if field is None:
                continue
            if field in contract.inputs:
                out.append(self.input_text(instance, field, depth))
            else:
                out.append(self.parameter_text(instance, field, contract))
        return "".join(out)

    def alternatives(self, instance: str, depth: int = 1) -> tuple[str, ...]:
        """交差を見る部品の決まった言い換え（D30 の仮置き 12）。"""
        component = self.components[instance]
        crossing = _CROSSING.get(str(component.get("component")))
        if crossing is None or depth > MAX_DEPTH or self.description(instance) is None:
            return ()
        price, level, direction, words = crossing
        axis = self.axes.get((instance, direction))
        values = list(axis) if axis is not None else [self.parameter_value(instance, direction)]
        price_text = self.input_text(instance, price, depth)
        level_text = self.input_text(instance, level, depth)
        out: list[str] = []
        for value in values:
            word = words.get(str(value))
            if word is None:
                continue
            suffix = f"（{value} のとき）" if len(values) > 1 else ""
            out.append(f"{level_text} が {price_text} を{word}に抜けたとき{suffix}")
        return tuple(out)

    def component_text(self, instance: str) -> ComponentText:
        component = self.components[instance]
        description = self.description(instance)
        contract = self.contract(instance)
        parameters: list[tuple[str, str, str]] = []
        if contract is not None and description is not None:
            for name in contract.parameters:
                parameters.append(
                    (
                        name,
                        self.parameter_text(instance, name, contract),
                        description.parameters.get(name, ""),
                    )
                )
        return ComponentText(
            instance=instance,
            component=str(component.get("component")),
            version=component.get("component_version"),
            name=description.name if description is not None else None,
            text=self.sentence(instance),
            alternatives=self.alternatives(instance),
            parameters=tuple(parameters),
        )

    # --- 役割の文 -----------------------------------------------------------------------

    def role_instance(self, role: str) -> str | None:
        ref = self.roles.get(role)
        if ref is None:
            return None
        instance = ref.partition(".")[0]
        if instance not in self.components:
            self._problem(f"役割 {role}（{ref}）: その部品が戦略に無い")
            return None
        return instance

    def role_line(self, role: str) -> Line | None:
        if role not in self.roles:
            return None
        instance = self.role_instance(role)
        label = ROLE_LABELS.get(role, role)
        if instance is None:
            return Line(role, label, f"〔戦略に無い部品 {self.roles[role]}〕")
        return Line(role, label, self.sentence(instance), self.alternatives(instance))

    def feeding(self, instance: str) -> list[str]:
        """役割の部品から入力を遡った部品（役割の部品自身を先頭に、出てきた順）。"""
        seen: list[str] = []
        stack = [instance]
        while stack:
            current = stack.pop(0)
            if current in seen or current not in self.components:
                continue
            seen.append(current)
            for sources in _mapping(self.components[current].get("inputs")).values():
                for item in _sequence(sources):
                    text = str(item)
                    if text.startswith("output:"):
                        ref = text[len("output:") :]
                        if ref in self.role_of_output and ref.partition(".")[0] != current:
                            continue
                        stack.append(ref.partition(".")[0])
        return seen

    # --- 待ち・期限・同時の数 -----------------------------------------------------------

    def entry_policy_line(self) -> Line:
        policy = _mapping(self.strategy.get("entry_policy"))
        kind = policy.get("kind")
        if kind == "IMMEDIATE":
            text = "合図が出たら、確認を待たずに注文へ進む"
        elif kind == "AWAIT_CONFIRMATION":
            # 期限の到達は確認の評価より先に判定する（D05 §7.7 の「判定の順序」）。期限の足・時刻
            # では確認が成立しても失効するので、確認に使えるのは期限に達する「前」だけ（Codex）。
            deadline = _mapping(policy.get("deadline"))
            if deadline.get("kind") == "BARS":
                bars = _value_text(deadline.get("bars"))
                before = f"合図の足の次の確認の足を 1 本目と数えて {bars} 本目に達する前"
                reached = f"{bars} 本目に達したら（その足で確認が成り立っても）"
            elif deadline.get("kind") == "DURATION":
                duration = _value_text(deadline.get("duration"))
                before = f"合図から {duration} が経つ前"
                reached = f"{duration} が経ったら（その時点で確認が成り立っても）"
            else:
                limit = _value_text(dict(deadline))
                before = f"期限 {limit} に達する前"
                reached = "期限に達したら（その時点で確認が成り立っても）"
            on_deadline = policy.get("on_deadline")
            expire = (
                "取引機会を失効させる"
                if on_deadline == "EXPIRE"
                else f"{_value_text(on_deadline)} とする"
            )
            text = f"合図の後、{before}に確認が取れれば注文へ進み、{reached}{expire}"
        else:
            text = f"〔読めない待ち方 {_value_text(kind)}〕"
        return Line("entry_policy", "確認の待ち方", text)

    def validity_lines(self) -> list[Line]:
        lines: list[Line] = []
        validity = _mapping(self.strategy.get("opportunity_validity"))
        for binding in _sequence(validity.get("bindings")):
            source = str(_mapping(binding).get("source"))
            mode = str(_mapping(binding).get("mode"))
            instance, _, output = source.partition(".")
            if instance in self.components:
                subject = f"「{self.sentence(instance)}」"
                # 出力が 2 つ以上ある部品は、どの出力を見るかを入力と同じ形で書く（D30 §4.2）。
                part = self.output_part(instance, output)
                if part is not None:
                    subject += f"のうち「{part}」"
            else:
                self._problem(f"取引機会を有効に保つ条件 {source}: その部品が戦略に無い")
                subject = f"〔戦略に無い部品 {instance}〕"
            key, label, rest = _VALIDITY_MODES.get(
                mode, ("validity", "取引機会を有効に保つ条件", f" 〔読めない束縛 {mode}〕")
            )
            lines.append(Line(key, label, f"{subject} {rest}"))
        return lines

    def concurrency_lines(self) -> list[Line]:
        concurrency = _mapping(self.strategy.get("opportunity_concurrency"))
        on_new = str(concurrency.get("on_new_trigger"))
        on_accepted = str(concurrency.get("on_order_accepted"))
        return [
            Line(
                "max_active",
                "同時に持つ取引機会",
                f"最大 {_value_text(concurrency.get('max_active'))} 件",
            ),
            Line(
                "on_new_trigger",
                "上限のときの新しい合図",
                _ON_NEW_TRIGGER.get(on_new, f"〔読めない値 {on_new}〕"),
            ),
            Line(
                "on_order_accepted",
                "注文が受け付けられたとき",
                _ON_ORDER_ACCEPTED.get(on_accepted, f"〔読めない値 {on_accepted}〕"),
            ),
        ]

    # --- ひとことで -----------------------------------------------------------------------

    def side(self) -> str:
        """向き（入る合図の部品の、LONG / SHORT を値に持つパラメータから）。"""
        instance = self.role_instance("trigger") if "trigger" in self.roles else None
        contract = self.contract(instance) if instance is not None else None
        if instance is None or contract is None:
            return "部品からは決まらない"
        if (contract.component_id, contract.version) in _BOTH_SIDES_TRIGGERS:
            return _BOTH_SIDES
        for name, spec in contract.parameters.items():
            allowed = {
                item.value for item in spec.allowed_values or () if isinstance(item, StrValue)
            }
            if allowed != _DIRECTION_VALUES:
                continue
            axis = self.axes.get((instance, name))
            values = list(axis) if axis is not None else [self.parameter_value(instance, name)]
            sides = [_SIDES.get(str(value), str(value)) for value in values]
            return "と".join(sides) + ("（探索する値）" if axis is not None else "")
        return "部品からは決まらない"

    def timeframes(self) -> tuple[str, ...]:
        found: set[str] = set()
        for component in self.components.values():
            for sources in _mapping(component.get("inputs")).values():
                for item in _sequence(sources):
                    matched = _MARKET_SERIES.match(str(item))
                    if matched:
                        found.add(matched["series"].split("/")[1])
            for trigger in _sequence(component.get("triggers")):
                series = _mapping(trigger).get("series")
                if isinstance(series, str) and series.count("/") == 2:
                    found.add(series.split("/")[1])
        known = [name for name in _TIMEFRAME_ORDER if name in found]
        others = sorted(found - set(_TIMEFRAME_ORDER))
        return tuple(timeframe_name(name) for name in [*known, *others])

    def headline(self) -> str:
        names: list[str] = []
        for role in ROLE_ORDER:
            if role not in self.roles:
                continue
            instance = self.role_instance(role)
            description = self.description(instance) if instance is not None else None
            if description is None:
                names.append(self.missing(instance or self.roles[role]))
            else:
                names.append(description.name)
        return " → ".join(names)


def _conditions(describer: _Describer) -> ConditionTexts:
    entry: list[Line] = []
    for role in ENTRY_ROLES:
        if role == "order":
            entry.append(describer.entry_policy_line())
            # 合図の時点の値の固定は条件ではないので、Entry の条件には入れない（章 3 に出す）。
            entry.extend(line for line in describer.validity_lines() if line.key == "validity")
        line = describer.role_line(role)
        if line is not None:
            entry.append(line)
    exits = [line for role in EXIT_ROLES if (line := describer.role_line(role)) is not None]
    return ConditionTexts(tuple(entry), tuple(exits), tuple(describer.problems))


def entry_exit_conditions(
    strategy: Mapping[str, Any],
    *,
    axes: Axes | None = None,
    catalog: ComponentRegistry = INITIAL_CATALOG,
) -> ConditionTexts:
    """「Entry の条件」「Exit の条件」の機械の文（D30 §5.4 の 7・テスト R7、読み戻しの章 1）。

    `strategy` は戦略の宣言の本体（カードの `strategy`、または記録票の戦略宣言の全文を読んだもの。
    `components`・`roles`・`entry_policy`・`opportunity_validity` を読む）。`axes` を渡すと、
    格子の軸のパラメータは全部の値を並べる（渡さなければ戦略に書いた値）。

    - Entry の条件: 取引してよい向き → 入る合図 → 入る前の確認 → 確認の待ち方 → 取引機会を
      有効に保つ条件 → 注文（戦略に無い役割は出さない）。
    - Exit の条件: 損切り → 出口。
    """
    return _conditions(_Describer(strategy, axes or {}, catalog))


def describe_strategy(
    strategy: Mapping[str, Any],
    *,
    axes: Axes | None = None,
    catalog: ComponentRegistry = INITIAL_CATALOG,
) -> StrategyText:
    """読み戻しの章 1〜3 の機械の文をまとめて作る。"""
    describer = _Describer(strategy, axes or {}, catalog)
    headline = describer.headline()
    side = describer.side()
    timeframes = describer.timeframes()
    conditions = _conditions(describer)
    reached: set[str] = set()
    roles: list[tuple[Line, tuple[ComponentText, ...]]] = []
    for role in ROLE_ORDER:
        line = describer.role_line(role)
        if line is None:
            continue
        instance = describer.role_instance(role)
        chain = describer.feeding(instance) if instance is not None else []
        reached.update(chain)
        roles.append((line, tuple(describer.component_text(item) for item in chain)))
    unreached = tuple(
        describer.component_text(instance)
        for instance in describer.components
        if instance not in reached
    )
    waiting = (
        describer.entry_policy_line(),
        *describer.validity_lines(),
        *describer.concurrency_lines(),
    )
    return StrategyText(
        headline=headline,
        side=side,
        timeframes=timeframes,
        conditions=ConditionTexts(conditions.entry, conditions.exit, tuple(describer.problems)),
        roles=tuple(roles),
        unreached=unreached,
        waiting=waiting,
        problems=tuple(describer.problems),
    )
