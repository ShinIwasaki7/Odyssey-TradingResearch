"""部品の日本語の説明 `ComponentDescription`（D30 §4.2、D30-3 (c)・D30-9 (a) の決定）。

人間が仮説カードを確かめるときに読む「読み戻し」（D30 §4.3）の文の素である。契約
（`ComponentContract.description`）に載せるが、**戦略の振る舞いを変えない字句なので、契約の
指紋（`ContractRef.digest`）には入れない**（D04 §13.2、`declarations/digest.py`）。説明を
足しても直しても、契約の指紋・戦略定義のハッシュ・保存形式の版は変わらない。

| 項目 | 中身 |
|---|---|
| `name` | 日本語の短い名前（配線の図の箱に書く） |
| `template` | 1文の型。入力の名前とパラメータの名前を `{名前}` で差し込む |
| `inputs` / `outputs` / `parameters` | 名前ごとの短い説明 |

本型が見るのは、説明 1 件だけで判定できる字種と形だけである。差し込みの名前や説明の名前が
契約の入力・出力・パラメータと一致するかは、契約の構築時に見る（`contract.py`）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from string import Formatter

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.strategy.declarations.validation import (
    freeze_mapping,
    require_identifier,
    require_mapping_of,
)

__all__ = ["ComponentDescription", "template_placeholders"]


def _require_text(value: object, label: str) -> str:
    """前後の空白だけでない文字列であることを要求する。"""
    if not isinstance(value, str) or not value.strip():
        raise KernelValueError(f"{label} must be a non-empty str, got {value!r}")
    return value


def template_placeholders(template: str) -> tuple[str, ...]:
    """文の型が差し込む名前を、現れた順に重複なく返す。

    差し込みは `{名前}` の形だけを許す。`{}`（名前なし）、`{名前!r}`（変換）、`{名前:>4}`
    （書式）、`{a.b}`・`{a[0]}`（属性・添字）は拒否する。読み戻しは名前を文字列で置き換える
    だけなので、それ以外の書き方は意味を持たない。`{{` と `}}` は波括弧そのものとして読む。
    """
    names: list[str] = []
    try:
        parsed = list(Formatter().parse(template))
    except ValueError as error:
        raise KernelValueError(
            f"ComponentDescription.template is not a valid template: {template!r} ({error})"
        ) from error
    for _literal, field_name, format_spec, conversion in parsed:
        if field_name is None:
            continue
        if conversion is not None or format_spec:
            raise KernelValueError(
                "ComponentDescription.template must use bare {name} placeholders,"
                f" got {{{field_name}!{conversion}:{format_spec}}} in {template!r}"
            )
        require_identifier(field_name, "ComponentDescription.template placeholder")
        if field_name not in names:
            names.append(field_name)
    return tuple(names)


@dataclass(frozen=True, slots=True)
class ComponentDescription:
    """部品の日本語の説明（D30 §4.2）。契約の指紋には入らない。"""

    name: str
    template: str
    inputs: Mapping[str, str]
    outputs: Mapping[str, str]
    parameters: Mapping[str, str]

    def __post_init__(self) -> None:
        _require_text(self.name, "ComponentDescription.name")
        _require_text(self.template, "ComponentDescription.template")
        template_placeholders(self.template)
        for label in ("inputs", "outputs", "parameters"):
            value = getattr(self, label)
            require_mapping_of(value, str, f"ComponentDescription.{label}")
            for key, text in value.items():
                _require_text(text, f"ComponentDescription.{label}[{key!r}]")
            object.__setattr__(self, label, freeze_mapping(dict(value)))

    @property
    def placeholders(self) -> tuple[str, ...]:
        """文の型が差し込む名前（現れた順、重複なし）。"""
        return template_placeholders(self.template)
