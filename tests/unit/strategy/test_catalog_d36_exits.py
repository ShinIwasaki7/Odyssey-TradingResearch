"""D36 の実装 PR 3 の 2 部品の計算規則と契約（D36 §4.7・§4.8、§7 の 1・5・7・8・13）。

- ATR バッファ（`buffered_level`）: 水準 ± 値幅 × 倍率が手計算と合う（10 進数・丸めなし）。
  負の値幅・0 以下の結果は部品の失敗。
- 条件で手仕舞いするトレーリングストップ（`trailing_stop_with_exit`）: 条件が崩れたら全数量
  決済だけ。成り立つ間は既存の `trailing_stop` と同じ出力。

部品は純粋関数なので、解決済みの入力を直接組み立てて呼ぶ。値はすべて人工（D36 §7）。
ランタイムとエンジンを通す経路は `tests/semantics/backtest/test_trailing_stop_with_exit_path.py`。
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import PositionId
from odyssey_fx.common.money import Price, PriceOffset, decimal_from_str
from odyssey_fx.common.time import UtcTime
from odyssey_fx.strategy.catalog.exits import trailing_exit, trailing_stop
from odyssey_fx.strategy.catalog.features import buffered_level
from odyssey_fx.strategy.catalog.registry import ComponentOutputs
from odyssey_fx.strategy.compiler.compiled import ResolvedMarketSource, ResolvedParameter
from odyssey_fx.strategy.declarations.datatypes import (
    CONDITION_STATE_V1,
    MANAGEMENT_ACTION_V1,
    POSITION_CONTEXT_V1,
    PRICE_OFFSET_V1,
    PRICE_V1,
)
from odyssey_fx.strategy.declarations.evaluation import AllowedBarClose
from odyssey_fx.strategy.declarations.missing import SkipEvaluation
from odyssey_fx.strategy.declarations.read_spec import CurrentContext, LatestAvailable
from odyssey_fx.strategy.declarations.refs import MarketDataField
from odyssey_fx.strategy.declarations.specs import (
    FloatValue,
    ParameterType,
    PortKind,
    StrValue,
    UnitRef,
)
from odyssey_fx.strategy.records.payloads import (
    ClosePosition,
    ConditionState,
    TradeDirection,
    UpdateStop,
)
from odyssey_fx.strategy.runtime.requests import ContextSnapshot, ResolvedInputs, ValueSample
from tests.fixtures.strategy.fakes import FakePositionContext
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES

MOMENT = UtcTime.from_components(2015, 1, 7, 9, 0)
SOURCE = ResolvedMarketSource(SIGNAL_SERIES, MarketDataField.CLOSE)


def _d(text: str) -> Decimal:
    return decimal_from_str(text)


def _sample(payload: object) -> ValueSample:
    return ValueSample(payload=payload, source=SOURCE, freshness_time=MOMENT)


# --- ATR バッファ（D36 §4.7） ---------------------------------------------------------


def _buffer_parameters(multiplier: str, side: str) -> dict[str, ResolvedParameter]:
    return {
        "multiplier": ResolvedParameter(
            name="multiplier",
            value=FloatValue(float(multiplier)),
            unit=UnitRef.RATIO,
            decimal_value=_d(multiplier),
        ),
        "side": ResolvedParameter(name="side", value=StrValue(side), unit=None, decimal_value=None),
    }


def _buffer(level: object, offset: object, multiplier: str, side: str) -> ComponentOutputs:
    return buffered_level.evaluate(
        ResolvedInputs(by_name={"level": (_sample(level),), "offset": (_sample(offset),)}),
        _buffer_parameters(multiplier, side),
    )


def _shifted(level: str, offset: str, multiplier: str, side: str) -> Price:
    result = _buffer(Price(_d(level)), PriceOffset(_d(offset)), multiplier, side)
    assert result.new_state is None
    value = result.outputs["level"]
    assert isinstance(value, Price)
    assert set(result.outputs) == {"level"}
    return value


@pytest.mark.parametrize(
    ("level", "offset", "multiplier", "side", "expected"),
    [
        # D36 §4.7 の例: 100.20、ATR 0.15、1.0 倍、下 → 100.05
        ("100.20", "0.15", "1.0", "BELOW", "100.05"),
        # D36 §3.1 の例: 押しの最安値 100.90、ATR 0.25、1.0 倍 → 最初のストップロス 100.65
        ("100.90", "0.25", "1.0", "BELOW", "100.65"),
        # 上にずらす（売りの最初のストップロス・追従の向き。D36 §3.3）
        ("100.20", "0.15", "1.5", "ABOVE", "100.425"),
        # 丸めない: 価格の刻み（0.001）より細かい値をそのまま出す
        ("149.900", "0.47375", "0.5", "BELOW", "149.663125"),
        ("149.945", "0.40625", "0.5", "BELOW", "149.741875"),
        # 値幅 0 なら水準のまま
        ("100.20", "0", "1.0", "BELOW", "100.20"),
        # 倍率の上限 10
        ("150.000", "0.1234", "10", "BELOW", "148.766"),
    ],
)
def test_the_buffer_matches_the_hand_computed_level(
    level: str, offset: str, multiplier: str, side: str, expected: str
) -> None:
    """D36 §7 の 1: 水準 ± 値幅 × 倍率（10 進数、丸めなし。D36 仮置き 10）。"""
    assert _shifted(level, offset, multiplier, side) == Price(_d(expected))


def test_the_buffer_rejects_a_negative_offset() -> None:
    """負の値幅は上流の取り違え。下にずらす約束が黙って破れるので部品の失敗にする。"""
    with pytest.raises(KernelValueError, match="non-negative offset"):
        _buffer(Price(_d("100.20")), PriceOffset(_d("-0.15")), "1.0", "BELOW")


def test_the_buffer_fails_when_the_shifted_price_is_not_positive() -> None:
    """ずらした結果が 0 以下なら、価格の型が拒否して部品の失敗になる。"""
    with pytest.raises(KernelValueError):
        _buffer(Price(_d("0.10")), PriceOffset(_d("0.15")), "1.0", "BELOW")


@pytest.mark.parametrize(
    ("level", "offset"),
    [
        (PriceOffset(_d("0.15")), PriceOffset(_d("0.15"))),
        (Price(_d("100.20")), Price(_d("0.15"))),
    ],
)
def test_the_buffer_rejects_inputs_of_the_wrong_type(level: object, offset: object) -> None:
    with pytest.raises(KernelValueError, match="must carry"):
        _buffer(level, offset, "1.0", "BELOW")


def test_the_buffer_rejects_an_unknown_side_that_slipped_past_the_compiler() -> None:
    with pytest.raises(KernelValueError, match="side must be one of"):
        _buffer(Price(_d("100.20")), PriceOffset(_d("0.15")), "1.0", "LEFT")


_PRICES = st.decimals(min_value="50.000", max_value="200.000", places=3)
_OFFSETS = st.decimals(min_value="0", max_value="5.00000", places=5)
_MULTIPLIERS = st.decimals(min_value="0.1", max_value="10.0", places=1)


@given(level=_PRICES, offset=_OFFSETS, multiplier=_MULTIPLIERS)
def test_the_buffer_shifts_by_the_same_amount_on_both_sides(
    level: Decimal, offset: Decimal, multiplier: Decimal
) -> None:
    """D36 §7 の 5: BELOW は元の水準以下、ABOVE は以上で、ずれの大きさはどちらも値幅 × 倍率。"""
    below = _shifted(str(level), str(offset), str(multiplier), "BELOW")
    above = _shifted(str(level), str(offset), str(multiplier), "ABOVE")
    assert below.value <= level <= above.value
    assert level - below.value == above.value - level == offset * multiplier


def test_the_buffer_contract_matches_d36() -> None:
    """D36 §4.7: 入力 2 つは最新値で読めないと見送り、出力は価格、状態を持たない。"""
    contract = buffered_level.CONTRACT
    assert contract.inputs["level"].data_type == PRICE_V1
    assert contract.inputs["offset"].data_type == PRICE_OFFSET_V1
    for name in ("level", "offset"):
        spec = contract.inputs[name].read_spec
        assert isinstance(spec, LatestAvailable)
        assert spec.on_missing == SkipEvaluation()
    assert contract.outputs["level"].data_type == PRICE_V1
    assert contract.outputs["level"].kind is PortKind.VALUE
    multiplier = contract.parameters["multiplier"]
    assert multiplier.value_type is ParameterType.FLOAT
    assert multiplier.unit is UnitRef.RATIO
    assert multiplier.bounds is not None
    assert (multiplier.bounds.minimum, multiplier.bounds.maximum) == (0, 10)
    assert multiplier.bounds.minimum_inclusive is False
    assert multiplier.bounds.maximum_inclusive is True
    assert set(contract.parameters["side"].allowed_values or ()) == {
        StrValue("BELOW"),
        StrValue("ABOVE"),
    }
    assert contract.state_spec is None
    assert contract.evaluation_spec.allowed == (AllowedBarClose(timeframes=None),)


# --- 条件で手仕舞いするトレーリングストップ（D36 §4.8） -----------------------------


def _exit_inputs(
    direction: TradeDirection, stop: str | None, level: str, hold: bool
) -> ResolvedInputs:
    context = FakePositionContext(
        position_id=PositionId(1),
        direction=direction,
        entry_price=Price(_d("100.00")),
        effective_stop_loss=None if stop is None else Price(_d(stop)),
    )
    return ResolvedInputs(
        by_name={
            "position": (ContextSnapshot(payload=context, read_at=MOMENT),),
            "level": (_sample(Price(_d(level))),),
            "hold": (_sample(ConditionState(hold)),),
        }
    )


def _exit(direction: TradeDirection, stop: str | None, level: str, hold: bool) -> dict[str, object]:
    result = trailing_exit.evaluate(_exit_inputs(direction, stop, level, hold), {})
    assert result.new_state is None
    return dict(result.outputs)


@pytest.mark.parametrize("direction", list(TradeDirection))
@pytest.mark.parametrize("level", ["99.00", "99.50", "100.50"])
def test_a_broken_hold_condition_closes_the_whole_position_only(
    direction: TradeDirection, level: str
) -> None:
    """D36 §4.8 の 1・3: 条件が崩れたら全数量決済だけ。

    引き上げられる水準があっても損切りの更新は出さない。
    """
    assert _exit(direction, "99.50", level, hold=False) == {"action": ClosePosition()}


def test_a_broken_hold_condition_closes_even_without_a_stop_loss() -> None:
    """手仕舞いは損切り水準を読まない（損切り水準が無い建玉でも決済できる）。"""
    assert _exit(TradeDirection.LONG, None, "99.80", hold=False) == {"action": ClosePosition()}


@pytest.mark.parametrize(
    ("direction", "stop", "level", "expected"),
    [
        # 買い: 高いときだけ引き上げる。同じ値・低い値では動かさない（有利な方向にだけ動く）
        (TradeDirection.LONG, "99.50", "99.80", UpdateStop(stop_loss=Price(_d("99.80")))),
        (TradeDirection.LONG, "99.50", "99.50", None),
        (TradeDirection.LONG, "99.50", "99.20", None),
        # 売り: 低いときだけ引き下げる
        (TradeDirection.SHORT, "100.50", "100.20", UpdateStop(stop_loss=Price(_d("100.20")))),
        (TradeDirection.SHORT, "100.50", "100.50", None),
        (TradeDirection.SHORT, "100.50", "100.80", None),
    ],
)
def test_the_stop_moves_only_in_the_favourable_direction_while_holding(
    direction: TradeDirection, stop: str, level: str, expected: UpdateStop | None
) -> None:
    """D36 §4.8 の 2・3、§7 の 1: 損切りラインは有利な方向にだけ動く。"""
    outputs = _exit(direction, stop, level, hold=True)
    assert outputs == ({} if expected is None else {"action": expected})


def test_holding_without_a_stop_loss_fails_like_the_trailing_stop() -> None:
    """D36 §4.8: 比べる損切り水準を持たない建玉は、既存の部品と同じく失敗（欠損に読み替えない）。"""
    with pytest.raises(KernelValueError, match="effective stop loss"):
        _exit(TradeDirection.LONG, None, "99.80", hold=True)


_LEVELS = st.decimals(min_value="90.00", max_value="110.00", places=2).map(str)


@given(
    direction=st.sampled_from(list(TradeDirection)), stop=_LEVELS, level=_LEVELS, hold=st.booleans()
)
def test_the_output_equals_the_trailing_stop_while_holding_and_a_close_otherwise(
    direction: TradeDirection, stop: str, level: str, hold: bool
) -> None:
    """D36 §7 の 5・13: 条件が成り立つ間は既存の `trailing_stop` と同じ入力で同じ出力。

    崩れた回は全数量決済だけ。どちらの場合も、不利な向きの更新は出ない。
    """
    inputs = _exit_inputs(direction, stop, level, hold)
    outputs = dict(trailing_exit.evaluate(inputs, {}).outputs)
    if not hold:
        assert outputs == {"action": ClosePosition()}
        return
    assert outputs == dict(trailing_stop.evaluate(inputs, {}).outputs)
    action = outputs.get("action")
    if isinstance(action, UpdateStop):
        if direction is TradeDirection.LONG:
            assert action.stop_loss.value > _d(stop)
        else:
            assert action.stop_loss.value < _d(stop)


def test_the_exit_contract_matches_d36() -> None:
    """D36 §4.8・仮置き 28: 3 つの入力はどれも読めないと見送り、決済の要求を 1 つ出す、状態なし。"""
    contract = trailing_exit.CONTRACT
    assert contract.inputs["position"].data_type == POSITION_CONTEXT_V1
    assert isinstance(contract.inputs["position"].read_spec, CurrentContext)
    assert contract.inputs["level"].data_type == PRICE_V1
    assert contract.inputs["hold"].data_type == CONDITION_STATE_V1
    for name in ("level", "hold"):
        spec = contract.inputs[name].read_spec
        assert isinstance(spec, LatestAvailable)
        assert spec.on_missing == SkipEvaluation()
    assert set(contract.outputs) == {"action"}
    assert contract.outputs["action"].data_type == MANAGEMENT_ACTION_V1
    assert contract.outputs["action"].kind is PortKind.COMMAND
    assert contract.parameters == {}
    assert contract.state_spec is None
    assert contract.evaluation_spec.allowed == (AllowedBarClose(timeframes=None),)


def test_the_existing_trailing_stop_contract_is_untouched() -> None:
    """D36 §12: 既存の `trailing_stop` は変えない（入力 2 つ・条件の入力なし）。"""
    assert set(trailing_stop.CONTRACT.inputs) == {"position", "level"}
    assert trailing_stop.CONTRACT.component_id == "trailing_stop"
    assert trailing_stop.CONTRACT.version == 1
