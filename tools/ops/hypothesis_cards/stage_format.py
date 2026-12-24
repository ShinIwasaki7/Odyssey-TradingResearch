"""段の一覧の書式（D45 §4.2・§19。実装 B-1）。

段は、カードの戦略から入る条件だけを減らした、より単純な戦略である（D45 §4.1）。段の一覧は、カードの
戦略からの差（操作の並び）を、単純な段から順に 1〜3 段書く。カードの書式の版 4 の項目 `stages` と、
固定済みのカードの段の別のファイル（`research/hypotheses/stages/<カード>.yaml`）が同じ形を使う。

本モジュールが見るのは「形の誤り」= **段の一覧だけを読んで分かる誤り**で、当たればカードごと落とす
（人間の決定 2026-12-24、1 回目の 4 と 2 回目の軽い確認 b）。カードの戦略に当てて初めて分かる誤りは
「中身の失敗」で、その段だけを外す（`stages`）。

- 段は 1〜3 個（決定 D45-3）。段が無いカードは代わりに `no_stages_reason`（1 文）を書く。
- 段 1 つは `name`・`reason`・`operations` の 3 項目。名前と理由に数字を書かない。名前は重ねない。
- 操作は `remove_component`・`rewire_input`・`set_parameter` と、`add_component`（足せるのは
  いつも成り立つ条件 `constant_condition` 版 1 の `value: true` だけ、1 段に 1 つまで）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from tools.ops.hypothesis_cards.free_text import has_digit, same_text_key
from tools.ops.hypothesis_cards.frozen import freeze

__all__ = [
    "CONSTANT_COMPONENT",
    "MAX_STAGES",
    "NO_STAGES_KEY",
    "STAGES_KEY",
    "STAGE_KEYS",
    "Stage",
    "parse_stages",
    "stage_field_problems",
    "stage_list_problems",
]

STAGES_KEY: Final = "stages"
#: 段を書けない理由の 1 文（`stages` の代わり）。
NO_STAGES_KEY: Final = "no_stages_reason"
#: 段の数の上限（カード自身を除く。決定 D45-3）。
MAX_STAGES: Final = 3
STAGE_KEYS: Final = ("name", "reason", "operations")
#: 段で足せるただ 1 つの部品（名前と版）。
CONSTANT_COMPONENT: Final = ("constant_condition", 1)
#: 段に書ける操作 → (名前の項目, 値の項目)。項目の名前は改善の変更の提案と同じ（D25 §3.9）。
_OPERATIONS: Final[Mapping[str, tuple[tuple[str, ...], str | None]]] = {
    "remove_component": (("instance",), None),
    "rewire_input": (("instance", "input"), "sources"),
    "set_parameter": (("instance", "parameter"), "value"),
    "add_component": ((), "component"),
}
_CONSTANT_KEYS: Final = frozenset(
    {"instance_id", "component", "component_version", "inputs", "parameters", "triggers"}
)


@dataclass(frozen=True, slots=True)
class Stage:
    """段 1 つ（`operations` は変更できない形。書いた順に当てる）。"""

    name: str
    reason: str
    operations: tuple[Mapping[str, Any], ...]


def _filled(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _free_text_problems(value: object, where: str) -> list[str]:
    if not isinstance(value, str) or not value.strip():
        return [f"{where}: 空でない文字列でない"]
    if has_digit(value):
        return [f"自由文 {where} に数字がある（D45 §4.2）"]
    return []


def _constant_problems(component: object, where: str) -> list[str]:
    """足す部品が「いつも成り立つ条件」か。"""
    if not isinstance(component, Mapping) or not _filled(component.get("instance_id")):
        return [f"{where}: `instance_id` を持つ mapping でない"]
    name, version = component.get("component"), component.get("component_version")
    if (name, version) != CONSTANT_COMPONENT or type(version) is not int:
        return [f"{where}: 段で足せる部品は `{CONSTANT_COMPONENT[0]}` の版 1 だけ（D45 §4.2）"]
    problems: list[str] = []
    if component.keys() - _CONSTANT_KEYS:
        problems.append(f"{where}: 部品の書式に無い項目がある")
    if component.get("inputs"):
        problems.append(f"{where}: いつも成り立つ条件は入力を持たない")
    parameters = component.get("parameters")
    value = parameters.get("value") if isinstance(parameters, Mapping) else None
    if (
        not isinstance(parameters, Mapping)
        or set(parameters) != {"value"}
        or not isinstance(value, Mapping)
        or set(value) != {"type", "value"}
        or value["type"] != "BOOL"
        or value["value"] is not True
    ):
        problems.append(
            f"{where}: 足せる固定値の条件は「いつも成り立つ」"
            '（`value: {type: "BOOL", value: true}`）だけ（D45 §4.2）'
        )
    return problems


def _value_problems(name: str, value: object, where: str) -> list[str]:
    if name == "rewire_input":
        if not isinstance(value, list | tuple) or not value or not all(map(_filled, value)):
            return [f"{where}: 空でない文字列の 1 つ以上の並びでない"]
    elif name == "set_parameter":
        if (
            not isinstance(value, Mapping)
            or set(value) != {"type", "value"}
            or not isinstance(value["value"], bool | int | float | str)
        ):
            return [f"{where}: `{{type, value}}` の形でない"]
    elif name == "add_component":
        return _constant_problems(value, where)
    return []


def _operation_problems(operation: object, where: str) -> list[str]:
    if not isinstance(operation, Mapping):
        return [f"{where}: mapping でない"]
    name = operation.get("op")
    if not isinstance(name, str) or name not in _OPERATIONS:
        return [f"{where}.op: 段に書ける操作（{' / '.join(_OPERATIONS)}）でない"]
    names, value_key = _OPERATIONS[name]
    problems = [
        f"{where}.{key}: 空でない文字列でない" for key in names if not _filled(operation.get(key))
    ]
    allowed = {"op", *names, *((value_key,) if value_key is not None else ())}
    if operation.keys() - allowed:
        problems.append(f"{where}: 操作の書式に無い項目がある")
    if value_key is not None:
        if operation.get(value_key) is None:
            problems.append(f"{where}.{value_key}: 値が無い")
        else:
            problems += _value_problems(name, operation[value_key], f"{where}.{value_key}")
    return problems


def _operations_problems(operations: object, where: str) -> list[str]:
    if not isinstance(operations, list | tuple) or not operations:
        return [f"{where}: 1 つ以上の並びでない"]
    problems = [
        problem
        for index, operation in enumerate(operations)
        for problem in _operation_problems(operation, f"{where}[{index}]")
    ]
    if problems:
        return problems
    added = [
        operation["component"]["instance_id"]
        for operation in operations
        if operation["op"] == "add_component"
    ]
    if len(added) > 1:
        problems.append(f"{where}: いつも成り立つ条件は 1 段に 1 つまで（D45 §4.2）")
    if any(op["op"] == "set_parameter" and op["instance"] in added for op in operations):
        problems.append(f"{where}: 足した「いつも成り立つ条件」の値は変えられない（D45 §4.2）")
    return problems


def stage_list_problems(value: object) -> list[str]:
    """段の一覧の形の誤り（空なら合格）。文には書かれた値を入れない（CI の記録に出るため）。"""
    if not isinstance(value, list | tuple) or not 1 <= len(value) <= MAX_STAGES:
        return [f"`{STAGES_KEY}`: 1〜{MAX_STAGES} 段の並びでない（決定 D45-3）"]
    problems: list[str] = []
    names: set[str] = set()
    for index, stage in enumerate(value):
        where = f"`{STAGES_KEY}[{index}]`"
        if not isinstance(stage, Mapping) or set(stage) != set(STAGE_KEYS):
            problems.append(f"{where}: {'・'.join(f'`{key}`' for key in STAGE_KEYS)} でない")
            continue
        for key in ("name", "reason"):
            problems += _free_text_problems(stage[key], f"`{STAGES_KEY}[{index}].{key}`")
        if isinstance(stage["name"], str):
            key = same_text_key(stage["name"])
            if key in names:
                problems.append(f"{where}: 段の名前が重なる")
            names.add(key)
        problems += _operations_problems(stage["operations"], f"`{STAGES_KEY}[{index}].operations`")
    return problems


def stage_field_problems(data: Mapping[str, Any]) -> list[str]:
    """書式の版 4 のカードの段の欄: 段の一覧か、段を書けない理由の 1 文の、どちらか 1 つ。"""
    if (STAGES_KEY in data) == (NO_STAGES_KEY in data):
        return [
            f"`{STAGES_KEY}`（段の一覧）か `{NO_STAGES_KEY}`（段を書けない理由の 1 文）の"
            "どちらか 1 つを書く（D45 §4.2）"
        ]
    if NO_STAGES_KEY in data:
        return _free_text_problems(data[NO_STAGES_KEY], f"`{NO_STAGES_KEY}`")
    return stage_list_problems(data[STAGES_KEY])


def parse_stages(value: object) -> tuple[Stage, ...]:
    """形の誤りの無い段の一覧を読む（先に `stage_list_problems` が空であることを確かめる）。"""
    if not isinstance(value, list | tuple) or stage_list_problems(value):
        raise ValueError("段の一覧に形の誤りがある")
    return tuple(
        Stage(item["name"], item["reason"], tuple(freeze(op) for op in item["operations"]))
        for item in value
    )
