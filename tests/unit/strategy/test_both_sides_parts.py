"""両方の向きの 3 つの版の計算規則（D45 §5.1.1、実装 A-1）。

| 部品（版） | 規則 |
|---|---|
| ブレイクアウト（`breakout_trigger` v3） | 窓の高値の最大の上抜けで買い、安値の最小の下抜けで売り |
| ストップロス（`level_stop_loss` v3） | 取引機会の向きで、買い用・売り用の水準の片方を選ぶ |

ブレイクアウトの窓は今の足を除く直近 `lookback` 本。窓の外に出た評価でだけ発火し、窓の中に
戻ると再武装する。
| トレーリングストップ（`trailing_stop` v2） | 建玉の向きで候補を選び、その後は v1 と同じ規則 |

部品は純粋関数なので、解決済みの入力を直接組み立てて確かめる。値はすべて人工。
"""

from __future__ import annotations

import pytest

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import OpportunityId, OutputId, PositionId
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.strategy.catalog.exits import trailing_stop, trailing_stop_both
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.protection import level_stop, level_stop_both
from odyssey_fx.strategy.catalog.registry import ContractKey
from odyssey_fx.strategy.catalog.triggers import breakout, breakout_both
from odyssey_fx.strategy.compiler.compiled import ResolvedMarketSource, ResolvedParameter
from odyssey_fx.strategy.declarations.read_spec import HistoryWindow
from odyssey_fx.strategy.declarations.refs import MarketDataField
from odyssey_fx.strategy.declarations.specs import IntValue, RetriggerMode
from odyssey_fx.strategy.records.payloads import (
    ConditionState,
    Opportunity,
    OpportunityContent,
    ProtectionLevels,
    TradeDirection,
    UpdateStop,
)
from odyssey_fx.strategy.runtime.requests import (
    ContextSnapshot,
    EventDelivery,
    ResolvedInputs,
    ValueSample,
    ValueWindow,
)
from tests.fixtures.strategy.fakes import FakePositionContext
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES
from tests.fixtures.synthetic.market import _price

MOMENT = UtcTime.from_components(2026, 1, 6, 9, 0)
EARLIER = UtcTime.from_components(2026, 1, 6, 8, 0)
SOURCE = ResolvedMarketSource(SIGNAL_SERIES, MarketDataField.CLOSE)

#: 人工の窓（3 本）。高値の最大 150.100、安値の最小 149.800。
HIGHS = ("150.000", "150.100", "150.050")
LOWS = ("149.900", "149.800", "149.850")


def _sample(text: str) -> ValueSample:
    return ValueSample(payload=_price(text), source=SOURCE, freshness_time=MOMENT)


def _window(texts: tuple[str, ...]) -> ValueWindow:
    return ValueWindow(samples=tuple(_sample(text) for text in texts))


def _lookback(value: int) -> dict[str, ResolvedParameter]:
    return {
        "lookback": ResolvedParameter(
            name="lookback", value=IntValue(value), unit=None, decimal_value=None
        )
    }


def _trigger(
    price: str, satisfied: bool, *, highs: tuple[str, ...] = HIGHS, lows: tuple[str, ...] = LOWS
) -> tuple[dict[str, object], object]:
    result = breakout_both.evaluate(
        ResolvedInputs(
            by_name={
                "price": (_sample(price),),
                "highs": (_window(highs),),
                "lows": (_window(lows),),
            }
        ),
        _lookback(3),
        ConditionState(satisfied),
    )
    return dict(result.outputs), result.new_state


# --- 登録 -------------------------------------------------------------------------


def test_the_three_versions_are_registered_next_to_the_existing_ones() -> None:
    for key, registration in (
        (ContractKey("breakout_trigger", 3), breakout_both.REGISTRATION_V3),
        (ContractKey("level_stop_loss", 3), level_stop_both.REGISTRATION_V3),
        (ContractKey("trailing_stop", 2), trailing_stop_both.REGISTRATION_V2),
    ):
        assert INITIAL_CATALOG.get(key) is registration
    for key, registration in (
        (ContractKey("breakout_trigger", 1), breakout.REGISTRATION),
        (ContractKey("breakout_trigger", 2), breakout.REGISTRATION_V2),
        (ContractKey("level_stop_loss", 1), level_stop.REGISTRATION),
        (ContractKey("level_stop_loss", 2), level_stop.REGISTRATION_V2),
        (ContractKey("trailing_stop", 1), trailing_stop.REGISTRATION),
    ):
        assert INITIAL_CATALOG.get(key) is registration


def test_the_new_versions_use_their_own_implementation_ids() -> None:
    """計算が今ある版と違うので、実装の識別子を分ける（D05 §5.5 の 5）。"""
    new = {
        breakout_both.IMPLEMENTATION_REF,
        level_stop_both.IMPLEMENTATION_REF,
        trailing_stop_both.IMPLEMENTATION_REF,
    }
    old = {breakout.IMPLEMENTATION_REF, level_stop.IMPLEMENTATION_REF}
    old.add(trailing_stop.IMPLEMENTATION_REF)
    assert len(new) == 3 and not new & old


def test_the_trigger_reads_both_windows_without_the_current_bar() -> None:
    """窓は `extreme_price` v1 と同じく今の足を除く（先読みも、原理的に抜けない水準も作らない）。"""
    contract = breakout_both.CONTRACT_V3
    for name in ("highs", "lows"):
        spec = contract.inputs[name].read_spec
        assert isinstance(spec, HistoryWindow)
        assert spec.exclude_latest_bars == 1
    assert contract.outputs["opportunity"].retrigger_mode is RetriggerMode.EDGE


# --- ブレイクアウト（両方の向き） ---------------------------------------------------


def test_a_close_above_the_highest_high_opens_a_long_opportunity() -> None:
    outputs, state = _trigger("150.150", False)
    assert outputs == {
        "opportunity": OpportunityContent(
            direction=TradeDirection.LONG,
            reference_values={"breakout_level": _price("150.100")},
        )
    }
    assert state == ConditionState(True)


def test_a_close_below_the_lowest_low_opens_a_short_opportunity() -> None:
    outputs, state = _trigger("149.750", False)
    assert outputs == {
        "opportunity": OpportunityContent(
            direction=TradeDirection.SHORT,
            reference_values={"breakout_level": _price("149.800")},
        )
    }
    assert state == ConditionState(True)


@pytest.mark.parametrize("price", ["150.100", "149.800", "149.950"])
def test_a_close_on_or_inside_the_window_does_not_fire_and_rearms(price: str) -> None:
    """等しい値は抜けていない（v1 と同じく厳密な不等号）。窓の中に戻ると再武装する。"""
    outputs, state = _trigger(price, True)
    assert outputs == {}
    assert state == ConditionState(False)


@pytest.mark.parametrize("price", ["150.150", "149.750"])
def test_staying_outside_does_not_fire_again(price: str) -> None:
    outputs, state = _trigger(price, True)
    assert outputs == {}
    assert state == ConditionState(True)


def test_a_jump_from_one_side_to_the_other_does_not_fire() -> None:
    """受け入れた限界（仮置き A1-2）: 前の回に外にいたら、反対側の外に出ても発火しない。"""
    outputs, state = _trigger("149.700", True)
    assert outputs == {}
    assert state == ConditionState(True)


def test_the_trigger_rejects_a_window_of_the_wrong_length() -> None:
    with pytest.raises(KernelValueError, match="expected 3 bars in 'lows'"):
        _trigger("150.150", False, lows=("149.900", "149.800"))


def test_the_trigger_requires_a_condition_state() -> None:
    with pytest.raises(KernelValueError, match="ConditionState"):
        breakout_both.evaluate(
            ResolvedInputs(
                by_name={
                    "price": (_sample("150.150"),),
                    "highs": (_window(HIGHS),),
                    "lows": (_window(LOWS),),
                }
            ),
            _lookback(3),
            None,
        )


# --- ストップロス（向きで水準を選ぶ） ------------------------------------------------


def _opportunity(direction: TradeDirection) -> Opportunity:
    return Opportunity(
        opportunity_id=OpportunityId(1),
        symbol=SIGNAL_SERIES.symbol,
        direction=direction,
        signal_interval=Interval(start=EARLIER, end=MOMENT),
        reference_values={},
    )


@pytest.mark.parametrize(
    ("direction", "expected"),
    [(TradeDirection.LONG, "149.600"), (TradeDirection.SHORT, "150.400")],
)
def test_the_stop_uses_the_level_of_the_opportunity_direction(
    direction: TradeDirection, expected: str
) -> None:
    delivery = EventDelivery(payload=_opportunity(direction), source_output_id=OutputId(1))
    result = level_stop_both.evaluate(
        ResolvedInputs(
            by_name={
                "opportunity": (delivery,),
                "long_level": (_sample("149.600"),),
                "short_level": (_sample("150.400"),),
            }
        ),
        {},
    )
    assert result.outputs == {
        "protection": ProtectionLevels(stop_loss=_price(expected), take_profit=None)
    }


def test_the_stop_matches_version_1_given_the_chosen_level() -> None:
    """選んだ後は v1 と同じ（解決済みの絶対価格を凍結し、利確は持たない）。"""
    delivery = EventDelivery(
        payload=_opportunity(TradeDirection.LONG), source_output_id=OutputId(1)
    )
    both = level_stop_both.evaluate(
        ResolvedInputs(
            by_name={
                "opportunity": (delivery,),
                "long_level": (_sample("149.600"),),
                "short_level": (_sample("150.400"),),
            }
        ),
        {},
    )
    single = level_stop.evaluate(
        ResolvedInputs(by_name={"opportunity": (delivery,), "level": (_sample("149.600"),)}), {}
    )
    assert both == single


# --- トレーリングストップ（向きで候補を選ぶ） ----------------------------------------


def _position(direction: TradeDirection, stop: str | None) -> ContextSnapshot:
    context = FakePositionContext(
        position_id=PositionId(1),
        direction=direction,
        entry_price=_price("150.000"),
        effective_stop_loss=None if stop is None else _price(stop),
    )
    return ContextSnapshot(payload=context, read_at=MOMENT)


@pytest.mark.parametrize(
    ("direction", "stop", "long_level", "short_level"),
    [
        (TradeDirection.LONG, "149.600", "149.700", "150.300"),  # 引き上げる
        (TradeDirection.LONG, "149.600", "149.600", "150.300"),  # 同じ値は動かさない
        (TradeDirection.LONG, "149.600", "149.500", "150.300"),  # 不利な向きは動かさない
        (TradeDirection.SHORT, "150.400", "149.700", "150.300"),  # 引き下げる
        (TradeDirection.SHORT, "150.400", "149.700", "150.400"),  # 同じ値は動かさない
        (TradeDirection.SHORT, "150.400", "149.700", "150.500"),  # 不利な向きは動かさない
    ],
)
def test_the_trailing_stop_matches_version_1_on_the_chosen_level(
    direction: TradeDirection, stop: str, long_level: str, short_level: str
) -> None:
    position = _position(direction, stop)
    both = trailing_stop_both.evaluate(
        ResolvedInputs(
            by_name={
                "position": (position,),
                "long_level": (_sample(long_level),),
                "short_level": (_sample(short_level),),
            }
        ),
        {},
    )
    chosen = long_level if direction is TradeDirection.LONG else short_level
    single = trailing_stop.evaluate(
        ResolvedInputs(by_name={"position": (position,), "level": (_sample(chosen),)}), {}
    )
    assert both == single


def test_the_trailing_stop_moves_a_short_stop_down_to_the_short_candidate() -> None:
    result = trailing_stop_both.evaluate(
        ResolvedInputs(
            by_name={
                "position": (_position(TradeDirection.SHORT, "150.400"),),
                "long_level": (_sample("149.700"),),
                "short_level": (_sample("150.300"),),
            }
        ),
        {},
    )
    assert result.outputs == {"action": UpdateStop(stop_loss=_price("150.300"))}


def test_the_trailing_stop_needs_an_effective_stop_loss() -> None:
    with pytest.raises(KernelValueError, match="effective stop loss"):
        trailing_stop_both.evaluate(
            ResolvedInputs(
                by_name={
                    "position": (_position(TradeDirection.LONG, None),),
                    "long_level": (_sample("149.700"),),
                    "short_level": (_sample("150.300"),),
                }
            ),
            {},
        )
