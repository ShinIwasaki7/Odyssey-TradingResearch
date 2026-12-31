"""幅の表の封印の部分の記録の形のテスト（D50 第6.3節。実装 PR 7）。値はすべて作り話。"""

from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction
from typing import Any

import pytest

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.marketdata.domain.spread_sealed import (
    IngestedSpreadPart,
    RequiredDays,
    SeriesFileEntry,
    SufficiencyRow,
    spread_sealed_part_of,
    successor_identity,
)

BEFORE = ("HOLDOUT_SINCE_2024", "20240101T0000Z")
AFTER = ("FORWARD_HOLDOUT", "20240114T2200Z")


def _part(symbols: tuple[str, ...] = ("EURUSD", "USDJPY")) -> IngestedSpreadPart:
    places = [(symbol, *week) for symbol in symbols for week in (BEFORE, AFTER)]
    return IngestedSpreadPart(
        tool="artificial_tool",
        tool_version="1",
        calendar_id="artificial",
        calendar_version=2,
        required=RequiredDays(100, Fraction(1, 10), Fraction(2), Fraction(1, 2)),
        source_digest="a" * 64,
        files=tuple(SeriesFileEntry(*place, "b" * 64) for place in places),
        sufficiency=tuple(SufficiencyRow(*place, place[2] == AFTER[1]) for place in places),
    )


def test_the_material_can_be_read_back() -> None:
    part = _part()
    identity = successor_identity({"sealed_part": {"status": "NOT_INGESTED"}, "x": 1}, part)
    assert identity["x"] == 1
    assert spread_sealed_part_of(identity) == part
    assert part.final_sufficiency() == {"EURUSD": True, "USDJPY": True}


def test_a_part_that_is_already_ingested_is_not_replaced() -> None:
    with pytest.raises(KernelValueError, match="already"):
        successor_identity({"sealed_part": _part().material()}, _part())


@pytest.mark.parametrize(
    "change",
    [
        lambda m: m.update(status="NOT_INGESTED"),
        lambda m: m.update(purpose="FORWARD_VALIDATION"),
        lambda m: m.update(rows=470),
        lambda m: m["required_days"].update(days=70),
        lambda m: m["sufficiency"][0].__setitem__(3, "93 days"),
        lambda m: m["sufficiency"].pop(),
        lambda m: m["files"][0].__setitem__(1, "RESEARCH_HISTORY"),
        lambda m: m["files"].reverse(),
        lambda m: m.pop("calendar"),
    ],
)
def test_a_changed_material_is_refused(change: Callable[[dict[str, Any]], None]) -> None:
    material = _part().material()
    change(material)
    with pytest.raises(KernelValueError):
        spread_sealed_part_of({"sealed_part": material})


def test_every_pair_must_cover_the_same_weeks() -> None:
    part = _part()
    with pytest.raises(KernelValueError, match="same weeks"):
        IngestedSpreadPart(
            tool=part.tool,
            tool_version=part.tool_version,
            calendar_id=part.calendar_id,
            calendar_version=part.calendar_version,
            required=part.required,
            source_digest=part.source_digest,
            files=part.files[:-1],
            sufficiency=part.sufficiency[:-1],
        )
