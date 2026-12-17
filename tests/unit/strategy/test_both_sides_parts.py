"""両方の向きの 4 つの版の計算規則（D45 §5.1.1、実装 A-1）。

| 部品（版） | 規則 |
|---|---|
| 高値の最大と安値の最小（`extreme_price` v2） | 1 つの窓の本数で、高値の最大と安値の最小を出す |
| ブレイクアウト（`breakout_trigger` v3） | 上の水準の上抜けで買い、下の水準の下抜けで売り |
| ストップロス（`level_stop_loss` v3） | 取引機会の向きで、買い用・売り用の水準の片方を選ぶ |
| トレーリングストップ（`trailing_stop` v2） | 建玉の向きで候補を選び、その後は v1 と同じ規則 |

ブレイクアウトの再武装は向きごと（人間の決定 A1-2）: 1 本の足で上の外から下の外へ抜けても
売りの合図を出す。部品は純粋関数なので、解決済みの入力を直接組み立てて確かめる。値はすべて人工。
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import OpportunityId, OutputId, PositionId
from odyssey_fx.common.reason import MissingInputReason
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.strategy.catalog.exits import trailing_stop, trailing_stop_both
from odyssey_fx.strategy.catalog.features import extreme, extreme_both
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.protection import level_stop, level_stop_both
from odyssey_fx.strategy.catalog.registry import ContractKey
from odyssey_fx.strategy.catalog.triggers import breakout, breakout_both
from odyssey_fx.strategy.compiler.compiled import ResolvedMarketSource, ResolvedParameter
from odyssey_fx.strategy.compiler.validate import _check_edge_state
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.datatypes import (
    CONDITION_STATE_V1,
    MARKET_PERMISSION_V1,
    SIDE_CONDITION_STATE_V1,
    STATE_ONLY_DATA_TYPES,
)
from odyssey_fx.strategy.declarations.missing import SkipEvaluation
from odyssey_fx.strategy.declarations.read_spec import HistoryWindow, LatestAvailable
from odyssey_fx.strategy.declarations.refs import MarketDataField
from odyssey_fx.strategy.declarations.specs import BoolValue, IntValue, RetriggerMode
from odyssey_fx.strategy.declarations.state_spec import LiteralInitialState, StateSpec
from odyssey_fx.strategy.records.payloads import (
    Opportunity,
    OpportunityContent,
    ProtectionLevels,
    SideConditionState,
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
from odyssey_fx.strategy.runtime.waiting import (
    PolicyStrength,
    effective_strength,
    strongest_policy,
)
from tests.fixtures.strategy.fakes import FakePositionContext
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES
from tests.fixtures.synthetic.market import _price

MOMENT = UtcTime.from_components(2026, 1, 6, 9, 0)
EARLIER = UtcTime.from_components(2026, 1, 6, 8, 0)
SOURCE = ResolvedMarketSource(SIGNAL_SERIES, MarketDataField.CLOSE)

#: 人間に出した人工の例（決定 A1-2 (b)）の水準: 下 150.00・上 150.24。
UPPER = "150.240"
LOWER = "150.000"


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


def _state(long_satisfied: bool, short_satisfied: bool) -> SideConditionState:
    return SideConditionState(long_satisfied=long_satisfied, short_satisfied=short_satisfied)


def _trigger(
    price: str, state: SideConditionState, *, upper: str = UPPER, lower: str = LOWER
) -> tuple[dict[str, object], object]:
    result = breakout_both.evaluate(
        ResolvedInputs(
            by_name={
                "price": (_sample(price),),
                "upper": (_sample(upper),),
                "lower": (_sample(lower),),
            }
        ),
        {},
        state,
    )
    return dict(result.outputs), result.new_state


def _long(level: str = UPPER) -> dict[str, object]:
    return {
        "opportunity": OpportunityContent(
            direction=TradeDirection.LONG, reference_values={"breakout_level": _price(level)}
        )
    }


def _short(level: str = LOWER) -> dict[str, object]:
    return {
        "opportunity": OpportunityContent(
            direction=TradeDirection.SHORT, reference_values={"breakout_level": _price(level)}
        )
    }


# --- 登録 -------------------------------------------------------------------------


def test_the_four_versions_are_registered_next_to_the_existing_ones() -> None:
    for key, registration in (
        (ContractKey("extreme_price", 2), extreme_both.REGISTRATION_V2),
        (ContractKey("breakout_trigger", 3), breakout_both.REGISTRATION_V3),
        (ContractKey("level_stop_loss", 3), level_stop_both.REGISTRATION_V3),
        (ContractKey("trailing_stop", 2), trailing_stop_both.REGISTRATION_V2),
    ):
        assert INITIAL_CATALOG.get(key) is registration
    for key, registration in (
        (ContractKey("extreme_price", 1), extreme.REGISTRATION),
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
        extreme_both.IMPLEMENTATION_REF,
        breakout_both.IMPLEMENTATION_REF,
        level_stop_both.IMPLEMENTATION_REF,
        trailing_stop_both.IMPLEMENTATION_REF,
    }
    old = {extreme.IMPLEMENTATION_REF, breakout.IMPLEMENTATION_REF}
    old |= {level_stop.IMPLEMENTATION_REF, trailing_stop.IMPLEMENTATION_REF}
    assert len(new) == 4 and not new & old


# --- 高値の最大と安値の最小（extreme_price v2） ---------------------------------------


def test_the_channel_reads_both_windows_without_the_current_bar() -> None:
    """窓は v1 と同じく今の足を除く（先読みも、原理的に抜けない水準も作らない）。"""
    for name in ("highs", "lows"):
        spec = extreme_both.CONTRACT_V2.inputs[name].read_spec
        assert isinstance(spec, HistoryWindow)
        assert spec.exclude_latest_bars == 1
    assert set(extreme_both.CONTRACT_V2.parameters) == {"lookback"}


def test_the_channel_returns_the_highest_high_and_the_lowest_low() -> None:
    result = extreme_both.evaluate(
        ResolvedInputs(
            by_name={
                "highs": (_window(("150.100", "150.240", "150.200")),),
                "lows": (_window(("150.050", "150.000", "150.020")),),
            }
        ),
        _lookback(3),
    )
    assert result.outputs == {"upper": _price("150.240"), "lower": _price("150.000")}
    assert result.new_state is None


def test_the_channel_rejects_a_window_of_the_wrong_length() -> None:
    with pytest.raises(KernelValueError, match="expected 3 bars in 'lows'"):
        extreme_both.evaluate(
            ResolvedInputs(
                by_name={
                    "highs": (_window(("150.100", "150.240", "150.200")),),
                    "lows": (_window(("150.050", "150.000")),),
                }
            ),
            _lookback(3),
        )


# --- ブレイクアウト（両方の向き） ---------------------------------------------------


def test_the_trigger_remembers_each_side_in_a_state_only_type() -> None:
    contract = breakout_both.CONTRACT_V3
    assert contract.outputs["opportunity"].retrigger_mode is RetriggerMode.EDGE
    assert contract.state_spec is not None
    assert contract.state_spec.state_type == SIDE_CONDITION_STATE_V1
    assert SIDE_CONDITION_STATE_V1 in STATE_ONLY_DATA_TYPES
    assert _check_edge_state("t", "outputs.opportunity", contract) == []


def test_an_edge_output_still_rejects_other_state_types() -> None:
    """コンパイラの検査 #6b を広げたのは `side_condition_state@v1` だけ（D04 §10.4 v1.19）。"""
    other = replace(
        breakout_both.CONTRACT_V3,
        state_spec=StateSpec(
            state_type=MARKET_PERMISSION_V1,
            initial=LiteralInitialState(
                {"allow_long": BoolValue(False), "allow_short": BoolValue(False)}
            ),
        ),
    )
    (error,) = _check_edge_state("t", "outputs.opportunity", other)
    assert str(CONDITION_STATE_V1) in error.message
    assert str(SIDE_CONDITION_STATE_V1) in error.message


def test_a_close_above_the_upper_level_opens_a_long_opportunity() -> None:
    outputs, state = _trigger("150.300", _state(False, False))
    assert outputs == _long()
    assert state == _state(True, False)


def test_a_close_below_the_lower_level_opens_a_short_opportunity() -> None:
    outputs, state = _trigger("149.900", _state(False, False))
    assert outputs == _short()
    assert state == _state(False, True)


def test_a_jump_from_above_to_below_in_one_bar_opens_a_short() -> None:
    """人間に出した人工の例（決定 A1-2 (b)）: 水準 150.00〜150.24、前の足の終値 150.30、次の足の
    終値 149.90 で売りの合図。
    """
    first, state = _trigger("150.300", _state(False, False))
    assert first == _long()
    second, state = _trigger("149.900", state)  # type: ignore[arg-type]
    assert second == _short()
    assert state == _state(False, True)


def test_a_jump_from_below_to_above_in_one_bar_opens_a_long() -> None:
    outputs, state = _trigger("150.300", _state(False, True))
    assert outputs == _long()
    assert state == _state(True, False)


@pytest.mark.parametrize("price", ["150.240", "150.000", "150.100"])
def test_a_close_on_or_inside_the_levels_does_not_fire_and_rearms(price: str) -> None:
    """等しい値は抜けていない（v1 と同じく厳密な不等号）。内側に戻ると両方の向きが再武装する。"""
    outputs, state = _trigger(price, _state(True, False))
    assert outputs == {}
    assert state == _state(False, False)


@pytest.mark.parametrize(
    ("price", "before"), [("150.300", (True, False)), ("149.900", (False, True))]
)
def test_staying_outside_does_not_fire_again(price: str, before: tuple[bool, bool]) -> None:
    outputs, state = _trigger(price, _state(*before))
    assert outputs == {}
    assert state == _state(*before)


def test_a_reversed_pair_of_levels_is_a_component_failure() -> None:
    """上の水準が下の水準より低く、価格が両方を抜けた回は向きが決まらない（人間の決定 R2-1）。"""
    with pytest.raises(KernelValueError, match="below the lower level"):
        _trigger("150.100", _state(False, False), upper="150.000", lower="150.240")


def test_the_trigger_requires_a_side_condition_state() -> None:
    with pytest.raises(KernelValueError, match="SideConditionState"):
        breakout_both.evaluate(
            ResolvedInputs(
                by_name={
                    "price": (_sample("150.300"),),
                    "upper": (_sample(UPPER),),
                    "lower": (_sample(LOWER),),
                }
            ),
            {},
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


# --- 片方の水準が読めない回は見送る（人間の決定 A1-4） -------------------------------------


@pytest.mark.parametrize(
    "contract",
    [level_stop_both.CONTRACT_V3, trailing_stop_both.CONTRACT_V2],
    ids=["level_stop_loss@v3", "trailing_stop@v2"],
)
@pytest.mark.parametrize("missing", ["long_level", "short_level"])
@pytest.mark.parametrize(
    "reason",
    [MissingInputReason.LATEST_BAR_UNAVAILABLE, MissingInputReason.INPUT_MISSING_OR_INVALID],
)
def test_a_missing_level_on_either_side_skips_the_whole_evaluation(
    contract: ComponentContract, missing: str, reason: MissingInputReason
) -> None:
    """買い用・売り用のどちらか 1 つだけが読めない回は、使う側が読めても評価ごと見送る。

    どちらの水準も最新の値を読み、読めないときは見送る（`SkipEvaluation`）と契約に書いてある。
    欠けた入力が 1 つでもあれば、その方針が評価全体に当たる（ランタイムの規則。D05 §6.3、
    `waiting.strongest_policy`）。待機に入らず、損切りを置かない回（エントリーしない回）になる。
    """
    for name in ("long_level", "short_level"):
        spec = contract.inputs[name].read_spec
        assert isinstance(spec, LatestAvailable)
        assert spec.on_missing == SkipEvaluation()
    read_spec = contract.inputs[missing].read_spec
    assert isinstance(read_spec, LatestAvailable)
    policy = read_spec.on_missing
    strength = strongest_policy([effective_strength(policy, [reason])])
    assert strength is PolicyStrength.SKIP_EVALUATION
