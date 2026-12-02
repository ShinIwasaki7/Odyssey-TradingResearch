"""配線の図（D30 §4.6）。SVG を直接書き、依存を足さない。

左から右へ、足の系列などの入力の元 → 部品（入力の深さの順）→ 役割。部品の箱には部品の説明の
短い名前と使用箇所の名前、矢印には入力の名前を書く。並べ方は決まった規則（深さ、同じ深さは
使用箇所の名前の辞書順）で、同じ戦略からはいつも同じ図になる。部品が 30 を超えたら図を描かない。

- 箱: 入力の元 `class='source'`、部品 `class='comp'`、役割 `class='role'`。
- 矢印: 入力 1 つ（入力の名前と参照元の組）につき `class='wire'` を 1 本。役割へは
  `class='role-wire'` を 1 本。
"""

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from typing import Any, Final

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ComponentRegistry, ContractKey
from tools.cards.sentences import ROLE_LABELS, ROLE_ORDER
from tools.viewer.research_viewer import describe_ref

__all__ = ["MAX_COMPONENTS", "wiring_svg"]

#: 図を描く部品の数の上限（D30 §4.6）。
MAX_COMPONENTS: Final = 30

_BOX_W: Final = 210
_BOX_H: Final = 46
_COL_GAP: Final = 90
_ROW_GAP: Final = 22
_PAD: Final = 12


def _esc(value: object) -> str:
    return html.escape(str(value))


def _sequence(value: object) -> list[Any]:
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return list(value)
    return []


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _short_name(component: Mapping[str, Any], catalog: ComponentRegistry) -> str | None:
    name, version = component.get("component"), component.get("component_version")
    if not isinstance(name, str) or not isinstance(version, int) or isinstance(version, bool):
        return None
    try:
        registration = catalog.get(ContractKey(name, version))
    except KernelValueError:
        return None
    if registration is None or registration.contract.description is None:
        return None
    return registration.contract.description.name


def _source_label(text: str) -> str:
    if text == "runtime:OPPORTUNITY":
        return "取引機会（実行の文脈）"
    return describe_ref(text)


def wiring_svg(strategy: Mapping[str, Any], *, catalog: ComponentRegistry = INITIAL_CATALOG) -> str:
    """配線の図の SVG（部品が多すぎるときは、描かない理由の 1 文）。"""
    components: dict[str, Mapping[str, Any]] = {}
    for item in _sequence(strategy.get("components")):
        instance = _mapping(item).get("instance_id")
        if isinstance(instance, str) and instance not in components:
            components[instance] = _mapping(item)
    if len(components) > MAX_COMPONENTS:
        return (
            f"<p class='muted'>部品が多い（{len(components)} 個。上限 {MAX_COMPONENTS}）ので、"
            "配線の図は描かない。</p>"
        )

    # 入力の一覧: (読む部品, 入力の名前, 参照元)。
    wires: list[tuple[str, str, str]] = []
    for instance, component in components.items():
        for port, sources in _mapping(component.get("inputs")).items():
            for item in _sequence(sources):
                wires.append((instance, str(port), str(item)))

    def producer(source: str) -> str | None:
        if source.startswith("output:"):
            instance = source[len("output:") :].partition(".")[0]
            return instance if instance in components else None
        return None

    depth: dict[str, int] = {}

    def depth_of(instance: str, visiting: frozenset[str]) -> int:
        if instance in depth:
            return depth[instance]
        if instance in visiting:
            return 1
        deeper = [
            depth_of(origin, visiting | {instance})
            for reader, _port, source in wires
            if reader == instance and (origin := producer(source)) is not None
        ]
        depth[instance] = 1 + max(deeper, default=0)
        return depth[instance]

    for instance in components:
        depth_of(instance, frozenset())
    sources = sorted({source for _r, _p, source in wires if producer(source) is None})
    roles = [
        (role, str(ref))
        for role in ROLE_ORDER
        if isinstance(ref := _mapping(strategy.get("roles")).get(role), str)
    ]
    last = max(depth.values(), default=0) + 1

    columns: dict[int, list[str]] = {0: [f"src:{source}" for source in sources]}
    for instance in sorted(components):
        columns.setdefault(depth[instance], []).append(f"comp:{instance}")
    columns[last] = [f"role:{role}" for role, _ref in roles]

    position: dict[str, tuple[int, int]] = {}
    for column, keys in columns.items():
        for row, key in enumerate(keys):
            x = _PAD + column * (_BOX_W + _COL_GAP)
            y = _PAD + row * (_BOX_H + _ROW_GAP)
            position[key] = (x, y)
    width = _PAD * 2 + (last + 1) * _BOX_W + last * _COL_GAP
    rows = max((len(keys) for keys in columns.values()), default=1)
    height = _PAD * 2 + rows * _BOX_H + max(rows - 1, 0) * _ROW_GAP

    out: list[str] = [
        f"<svg class='wiring' xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {width} {height}' "
        f"width='{width}' height='{height}' role='img' aria-label='配線の図'>",
        "<defs><marker id='arrow' viewBox='0 0 10 10' refX='9' refY='5' markerWidth='7' "
        "markerHeight='7' orient='auto-start-reverse'><path d='M0,0 L10,5 L0,10 z' "
        "class='arrowhead'/></marker></defs>",
    ]

    def edge(start: str, end: str, label: str, kind: str) -> None:
        sx, sy = position[start]
        ex, ey = position[end]
        x1, y1 = sx + _BOX_W, sy + _BOX_H // 2
        x2, y2 = ex, ey + _BOX_H // 2
        lx, ly = x1 + (x2 - x1) * 0.35, y1 + (y2 - y1) * 0.35 - 4
        out.append(
            f"<g class='{kind}'><line x1='{x1}' y1='{y1}' x2='{x2}' y2='{y2}' "
            "marker-end='url(#arrow)'/>"
            f"<text x='{lx:.0f}' y='{ly:.0f}' class='edge-label'>{_esc(label)}</text></g>"
        )

    for reader, port, source in wires:
        origin = producer(source)
        start = f"comp:{origin}" if origin is not None else f"src:{source}"
        edge(start, f"comp:{reader}", port, "wire")
    for role, ref in roles:
        instance, _, port = ref.partition(".")
        if instance in components:
            edge(f"comp:{instance}", f"role:{role}", port, "role-wire")

    def box(key: str, kind: str, title: str, subtitle: str | None, tip: str) -> None:
        x, y = position[key]
        text_y = y + (18 if subtitle else 28)
        out.append(
            f"<g class='{kind}'><title>{_esc(tip)}</title>"
            f"<rect x='{x}' y='{y}' width='{_BOX_W}' height='{_BOX_H}' rx='7'/>"
            f"<text x='{x + 10}' y='{text_y}' class='box-title'>{_esc(title)}</text>"
            + (
                f"<text x='{x + 10}' y='{y + 36}' class='box-sub'>{_esc(subtitle)}</text>"
                if subtitle
                else ""
            )
            + "</g>"
        )

    for source in sources:
        box(f"src:{source}", "source", _source_label(source), None, source)
    for instance in sorted(components):
        component = components[instance]
        name = _short_name(component, catalog)
        kind = component.get("component")
        version = component.get("component_version")
        box(
            f"comp:{instance}",
            "comp",
            name if name is not None else "〔説明が無い部品〕",
            instance,
            f"{instance}: {kind} 版 {version}",
        )
    for role, ref in roles:
        box(f"role:{role}", "role", ROLE_LABELS.get(role, role), None, f"{role}: {ref}")
    out.append("</svg>")
    return "".join(out)
