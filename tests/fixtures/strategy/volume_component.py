"""出来高を読む人工の部品（D06 §10.5 の手順2b のテスト用。カタログには無い）。

`extreme_price` に、同じ窓で出来高を読む入力 `volumes` を足しただけの物。答えは `extreme_price` と
同じなので、これに替えた戦略の取引は元の戦略と変わらない。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from typing import Final

from odyssey_fx.app import composition
from odyssey_fx.strategy.catalog.features import extreme
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import (
    ComponentRegistration,
    StatelessImplementation,
    build_registry,
    declared_implementation_ref,
)
from odyssey_fx.strategy.declarations.datatypes import VOLUME_V1

COMPONENT_ID: Final = "extreme_price_with_volume"

_IMPLEMENTATION: Final = declared_implementation_ref(COMPONENT_ID, 1)
_BASE: Final = extreme.CONTRACT
assert _BASE.description is not None

REGISTRATION: Final = ComponentRegistration(
    contract=replace(
        _BASE,
        component_id=COMPONENT_ID,
        implementation_ref=_IMPLEMENTATION,
        inputs={**_BASE.inputs, "volumes": replace(_BASE.inputs["prices"], data_type=VOLUME_V1)},
        description=replace(
            _BASE.description,
            inputs={**_BASE.description.inputs, "volumes": "同じ窓の出来高"},
            template=_BASE.description.template + "。{volumes} も読む",
        ),
    ),
    implementation=StatelessImplementation(evaluate=extreme.evaluate),
    implementation_ref=_IMPLEMENTATION,
)


@contextmanager
def volume_component() -> Iterator[None]:
    """今のプロセスのカタログに、この部品を足す（抜けると元に戻る）。"""
    before = INITIAL_CATALOG.registrations
    table = build_registry([*before.values(), REGISTRATION]).registrations
    # カタログは凍結した型で、多くのモジュールが名前で読み込んでいるので、中身だけを差し替える。
    object.__setattr__(INITIAL_CATALOG, "registrations", table)
    try:
        yield
    finally:
        object.__setattr__(INITIAL_CATALOG, "registrations", before)


def stage_work(payload: bytes, boundary: Callable[[], None]) -> object:
    """並列の探索の子の仕事。子のプロセスのカタログにも、この部品を足してから実行する。"""
    with volume_component():
        return composition.search_stage_work(payload, boundary)
