"""部品ごとの守りのテストの材料（D49 §5.4 の 1・§8.1 の 1、決定 D49-P4）。

カタログの登録 1 件につき材料を 1 つ置く。**部品を足す PR は、同じ PR でここに材料を 1 つ
足す**（材料の無い登録は `test_component_guards.py` が落とす）。

材料は、人工の足の列（`component_guard.BASE_SERIES`）から、足 t の評価で部品が受け取る入力を
作る。読むのは足 0..t だけで、契約の読み方（最新の値・履歴窓の本数・今の足を除く本数・配送
された合図・今の建玉）を写す。合図や建玉の値も、足の列から決まった規則で作る人工の値である。
成績も相場のデータも読まない（ADR-0037、ADR-0041 第2項）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final

from odyssey_fx.common.ids import OpportunityId, OutputId, PositionId
from odyssey_fx.common.money import Price, PriceOffset, decimal_from_str
from odyssey_fx.strategy.catalog.registry import ContractKey
from odyssey_fx.strategy.compiler.compiled import ResolvedMarketSource, ResolvedParameter
from odyssey_fx.strategy.declarations.refs import MarketDataField
from odyssey_fx.strategy.records.payloads import (
    ConditionState,
    ConfirmationResult,
    Opportunity,
    TradeDirection,
)
from odyssey_fx.strategy.runtime.requests import (
    ContextSnapshot,
    EventDelivery,
    InputElement,
    ResolvedInputs,
    ValueSample,
    ValueWindow,
)
from tests.fixtures.strategy.component_guard import (
    GuardBar,
    Material,
    bar_end,
    bar_interval,
    bool_param,
    int_param,
    ratio_param,
    str_param,
)
from tests.fixtures.strategy.fakes import FakePositionContext
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES

__all__ = ["MATERIALS"]

_FIELDS: Final = {
    "open": MarketDataField.OPEN,
    "high": MarketDataField.HIGH,
    "low": MarketDataField.LOW,
    "close": MarketDataField.CLOSE,
}


def _value(bar: GuardBar, field: str) -> Price:
    value = getattr(bar, field)
    assert isinstance(value, Price)
    return value


def _sample(payload: object, t: int, field: str = "close") -> ValueSample:
    """足 t で観測した値 1 件（最新の値の読み方）。"""
    return ValueSample(
        payload=payload,
        source=ResolvedMarketSource(SIGNAL_SERIES, _FIELDS[field]),
        freshness_time=bar_end(t),
        observation_interval=bar_interval(t),
    )


def _latest(series: Sequence[GuardBar], t: int, field: str) -> ValueSample:
    return _sample(_value(series[t], field), t, field)


def _window(
    series: Sequence[GuardBar], t: int, count: int, field: str, *, exclude_latest: int = 0
) -> ValueWindow | None:
    """足 t を今の足とする履歴窓（古い順。今の足から `exclude_latest` 本を除く）。

    本数がそろわなければ `None`（ランタイムは準備の足りない足を評価しない。D03 §6.2）。
    """
    last = t - exclude_latest
    first = last - count + 1
    if first < 0:
        return None
    return ValueWindow(
        samples=tuple(_sample(_value(series[i], field), i, field) for i in range(first, last + 1))
    )


def _windows(
    series: Sequence[GuardBar],
    t: int,
    count: int,
    names: Mapping[str, str],
    *,
    exclude_latest: int = 0,
) -> ResolvedInputs | None:
    """入力名ごとの履歴窓（どれか 1 つでもそろわなければ `None`）。"""
    by_name: dict[str, tuple[InputElement, ...]] = {}
    for name, field in names.items():
        window = _window(series, t, count, field, exclude_latest=exclude_latest)
        if window is None:
            return None
        by_name[name] = (window,)
    return ResolvedInputs(by_name=by_name)


def _rising(series: Sequence[GuardBar], t: int) -> bool:
    """足 t が陽線（終値が始値より上）。"""
    return series[t].close.value > series[t].open.value


def _higher_close(series: Sequence[GuardBar], t: int, back: int) -> bool | None:
    """足 t の終値が `back` 本前の終値より上か（前の足が無ければ `None`）。"""
    if t < back:
        return None
    return series[t].close.value > series[t - back].close.value


def _condition(satisfied: bool, t: int) -> ValueSample:
    return _sample(ConditionState(satisfied=satisfied), t)


def _direction(series: Sequence[GuardBar], t: int) -> TradeDirection:
    return TradeDirection.LONG if _rising(series, t) else TradeDirection.SHORT


def _opportunity(series: Sequence[GuardBar], t: int) -> Opportunity:
    """足 t で出た取引機会（向きは足 t の陰陽）。"""
    return Opportunity(
        opportunity_id=OpportunityId(t + 1),
        symbol=SIGNAL_SERIES.symbol,
        direction=_direction(series, t),
        signal_interval=bar_interval(t),
        reference_values={},
    )


def _signal_bar(series: Sequence[GuardBar], t: int) -> bool:
    """合図の出る足（3 本ごと。合図の配送で起動する部品は、この足でだけ呼ばれる）。"""
    del series
    return t >= 1 and t % 3 == 1


def _delivered(payload: object, t: int) -> EventDelivery:
    return EventDelivery(payload=payload, source_output_id=OutputId(t + 1))


def _context(payload: object, t: int) -> ContextSnapshot:
    return ContextSnapshot(payload=payload, read_at=bar_end(t))


def _confirmation(series: Sequence[GuardBar], t: int) -> ConfirmationResult:
    """足 t − 1 の合図を足 t で確かめた結果（足 t が陽線なら確かめられた）。"""
    return ConfirmationResult(
        opportunity_id=OpportunityId(t),
        confirmation_interval=bar_interval(t),
        confirmed=_rising(series, t),
    )


#: 建玉を持ち替える本数（8 本ごとに、その区切りの足の終値で新しい建玉を持つ）。
_HOLD_BARS: Final = 8

#: 建玉の最初の損切りの幅（人工）。
_STOP_DISTANCE: Final = decimal_from_str("0.60")


def _held_position(series: Sequence[GuardBar], t: int) -> FakePositionContext:
    """足 t の時点で持っている建玉（区切りの足の終値で約定、向きは区切りごとに交互）。"""
    start = (t // _HOLD_BARS) * _HOLD_BARS
    entry = series[start].close.value
    long_side = (t // _HOLD_BARS) % 2 == 0
    stop = entry - _STOP_DISTANCE if long_side else entry + _STOP_DISTANCE
    return FakePositionContext(
        position_id=PositionId(start + 1),
        direction=TradeDirection.LONG if long_side else TradeDirection.SHORT,
        entry_price=Price(entry),
        effective_stop_loss=Price(stop),
    )


def _opened_position(series: Sequence[GuardBar], t: int) -> FakePositionContext:
    """足 t − 1 の終値で約定したばかりの建玉（損切りは足 t − 1 の安値・高値の少し外）。"""
    bar = series[t - 1]
    direction = _direction(series, t - 1)
    margin = decimal_from_str("0.05")
    stop = bar.low.value - margin if direction is TradeDirection.LONG else bar.high.value + margin
    return FakePositionContext(
        position_id=PositionId(t),
        direction=direction,
        entry_price=bar.close,
        effective_stop_loss=Price(stop),
    )


def _params(*items: ResolvedParameter) -> dict[str, ResolvedParameter]:
    return {item.name: item for item in items}


# --- 部品ごとの入力の作り方 -------------------------------------------------------------


def _two_conditions(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """論理積・論理和: 足 t が陽線か、終値が 2 本前より上か（接続は 2 つ）。"""
    higher = _higher_close(series, t, 2)
    if higher is None:
        return None
    return ResolvedInputs(
        by_name={"conditions": (_condition(_rising(series, t), t), _condition(higher, t))}
    )


def _atr_inputs(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    return _windows(series, t, 6, {"closes": "close", "highs": "high", "lows": "low"})


def _breakout_long(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """買いのブレイクアウト: 今の終値と、1 本前の高値（水準）。"""
    if t < 1:
        return None
    return ResolvedInputs(
        by_name={
            "price": (_latest(series, t, "close"),),
            "level": (_sample(series[t - 1].high, t - 1, "high"),),
        }
    )


def _breakout_short(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """売りのブレイクアウト: 今の終値と、1 本前の安値（水準）。"""
    if t < 1:
        return None
    return ResolvedInputs(
        by_name={
            "price": (_latest(series, t, "close"),),
            "level": (_sample(series[t - 1].low, t - 1, "low"),),
        }
    )


def _breakout_both(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """両方の向きのブレイクアウト: 今の終値と、1 本前の高値（上）・安値（下）。"""
    if t < 1:
        return None
    return ResolvedInputs(
        by_name={
            "price": (_latest(series, t, "close"),),
            "upper": (_sample(series[t - 1].high, t - 1, "high"),),
            "lower": (_sample(series[t - 1].low, t - 1, "low"),),
        }
    )


def _buffered_level(series: Sequence[GuardBar], t: int) -> ResolvedInputs:
    """ATR バッファ: 今の安値を、今の足の値幅（人工の値幅）でずらす。"""
    bar = series[t]
    return ResolvedInputs(
        by_name={
            "level": (_latest(series, t, "low"),),
            "offset": (_sample(PriceOffset(bar.high.value - bar.low.value), t),),
        }
    )


def _condition_filter(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """後続確認: 1 本前の取引機会を、今の足が陽線かで確かめる。"""
    if t < 1:
        return None
    return ResolvedInputs(
        by_name={
            "opportunity": (_context(_opportunity(series, t - 1), t),),
            "condition": (_condition(_rising(series, t), t),),
        }
    )


def _one_condition(series: Sequence[GuardBar], t: int) -> ResolvedInputs:
    """条件 1 つ: 足 t が陽線か。"""
    return ResolvedInputs(by_name={"condition": (_condition(_rising(series, t), t),)})


def _no_inputs(series: Sequence[GuardBar], t: int) -> ResolvedInputs:
    del series, t
    return ResolvedInputs(by_name={})


def _swing_windows(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    return _windows(series, t, 12, {"highs": "high", "lows": "low"})


def _swing_close_windows(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    return _windows(series, t, 12, {"highs": "high", "lows": "low", "closes": "close"})


def _ema_inputs(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    return _windows(series, t, 8, {"prices": "close"})


def _close_window_of_four(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """単純移動平均・ボリンジャーバンド: 今の足を含む 4 本の終値。"""
    return _windows(series, t, 4, {"prices": "close"})


def _close_window_of_six(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """RSI: 今の足を含む 6 本の終値。"""
    return _windows(series, t, 6, {"prices": "close"})


def _ratio_value(series: Sequence[GuardBar], t: int) -> ResolvedInputs:
    """値としきい値の比較: 今の終値から決まった数を引いた、0〜100 の人工の値。"""
    return ResolvedInputs(
        by_name={"value": (_sample(series[t].close.value - decimal_from_str("50"), t),)}
    )


def _extreme_v1(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """高値の最大（v1）: 今の足を除いた 4 本の高値（契約の `exclude_latest_bars=1`）。"""
    return _windows(series, t, 4, {"prices": "high"}, exclude_latest=1)


def _extreme_v2(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """高値の最大と安値の最小（v2）: 今の足を除いた 4 本。"""
    return _windows(series, t, 4, {"highs": "high", "lows": "low"}, exclude_latest=1)


def _position_opened(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """固定リスクリワード比の利確: 合図の足で、1 本前に約定した建玉を読む。"""
    if not _signal_bar(series, t):
        return None
    return ResolvedInputs(by_name={"position": (_context(_opened_position(series, t), t),)})


def _stop_on_opportunity(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """ストップロス（v1）: 合図の足で配送された取引機会と、今の安値（水準）。"""
    if not _signal_bar(series, t):
        return None
    return ResolvedInputs(
        by_name={
            "opportunity": (_delivered(_opportunity(series, t), t),),
            "level": (_latest(series, t, "low"),),
        }
    )


def _stop_on_confirmation(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """ストップロス（v2）: 合図の足で配送された後続確認の結果と、今の安値（水準）。"""
    if not _signal_bar(series, t):
        return None
    return ResolvedInputs(
        by_name={
            "confirmation": (_delivered(_confirmation(series, t), t),),
            "level": (_latest(series, t, "low"),),
        }
    )


def _stop_both(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """ストップロス（v3）: 取引機会と、買い用（今の安値）・売り用（今の高値）の水準。"""
    if not _signal_bar(series, t):
        return None
    return ResolvedInputs(
        by_name={
            "opportunity": (_delivered(_opportunity(series, t), t),),
            "long_level": (_latest(series, t, "low"),),
            "short_level": (_latest(series, t, "high"),),
        }
    )


def _market_v1(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """成行注文（v1）: 合図の足で配送された取引機会。"""
    if not _signal_bar(series, t):
        return None
    return ResolvedInputs(by_name={"opportunity": (_delivered(_opportunity(series, t), t),)})


def _market_v2(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """成行注文（v2）: 後続確認の結果の配送と、1 本前の取引機会（今の文脈）。"""
    if not _signal_bar(series, t):
        return None
    return ResolvedInputs(
        by_name={
            "confirmation": (_delivered(_confirmation(series, t), t),),
            "opportunity": (_context(_opportunity(series, t - 1), t),),
        }
    )


def _permission(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """取引許可: 買いは陽線、売りは終値が 2 本前より下。"""
    higher = _higher_close(series, t, 2)
    if higher is None:
        return None
    return ResolvedInputs(
        by_name={
            "long_allowed": (_condition(_rising(series, t), t),),
            "short_allowed": (_condition(not higher, t),),
        }
    )


def _compare(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """価格比較: 今の終値と 1 本前の終値。"""
    if t < 1:
        return None
    return ResolvedInputs(
        by_name={
            "left": (_latest(series, t, "close"),),
            "right": (_sample(series[t - 1].close, t - 1),),
        }
    )


def _trailing_v1(series: Sequence[GuardBar], t: int) -> ResolvedInputs:
    """トレーリングストップ（v1）: 持っている建玉と、向きに合わせた今の安値・高値（候補）。"""
    position = _held_position(series, t)
    field = "low" if position.direction is TradeDirection.LONG else "high"
    return ResolvedInputs(
        by_name={"position": (_context(position, t),), "level": (_latest(series, t, field),)}
    )


def _trailing_v2(series: Sequence[GuardBar], t: int) -> ResolvedInputs:
    """トレーリングストップ（v2）: 持っている建玉と、買い用・売り用の候補。"""
    return ResolvedInputs(
        by_name={
            "position": (_context(_held_position(series, t), t),),
            "long_level": (_latest(series, t, "low"),),
            "short_level": (_latest(series, t, "high"),),
        }
    )


def _trailing_with_exit(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
    """条件で手仕舞いするトレーリングストップ: 建玉と候補、保つ条件（終値が 2 本前より上）。"""
    higher = _higher_close(series, t, 2)
    if higher is None:
        return None
    position = _held_position(series, t)
    field = "low" if position.direction is TradeDirection.LONG else "high"
    return ResolvedInputs(
        by_name={
            "position": (_context(position, t),),
            "level": (_latest(series, t, field),),
            "hold": (_condition(higher, t),),
        }
    )


def _key(component_id: str, version: int) -> ContractKey:
    return ContractKey(component_id, version)


#: 登録ごとの材料（鍵の並びは部品の名前と版の順）。
MATERIALS: Final[Mapping[ContractKey, Material]] = {
    _key("all_conditions", 1): Material({}, _two_conditions),
    _key("any_condition", 1): Material({}, _two_conditions),
    _key("atr", 1): Material(
        _params(int_param("period", 3), int_param("window_bars", 6)), _atr_inputs
    ),
    _key("bollinger_bands", 1): Material(
        _params(int_param("period", 4), ratio_param("multiplier", "2.0")), _close_window_of_four
    ),
    _key("breakout_trigger", 1): Material(_params(str_param("direction", "LONG")), _breakout_long),
    _key("breakout_trigger", 2): Material(
        _params(str_param("direction", "SHORT")), _breakout_short
    ),
    _key("breakout_trigger", 3): Material({}, _breakout_both),
    _key("buffered_level", 1): Material(
        _params(ratio_param("multiplier", "1.5"), str_param("side", "BELOW")), _buffered_level
    ),
    _key("condition_filter", 1): Material(
        _params(bool_param("include_start_bar", True)), _condition_filter
    ),
    _key("condition_transition", 1): Material(_params(str_param("edge", "RISING")), _one_condition),
    _key("constant_condition", 1): Material(_params(bool_param("value", True)), _no_inputs),
    _key("dow_trend", 1): Material(
        _params(
            str_param("direction", "UP"), int_param("strength", 1), int_param("window_bars", 12)
        ),
        _swing_close_windows,
    ),
    _key("ema", 1): Material(
        _params(int_param("period", 4), int_param("window_bars", 8)), _ema_inputs
    ),
    _key("ema", 2): Material(
        _params(int_param("period", 3), int_param("window_bars", 8)), _ema_inputs
    ),
    _key("extreme_price", 1): Material(
        _params(int_param("lookback", 4), str_param("mode", "MAX")), _extreme_v1
    ),
    _key("extreme_price", 2): Material(_params(int_param("lookback", 4)), _extreme_v2),
    _key("fib_retracement", 1): Material(
        _params(
            str_param("direction", "UP"),
            int_param("strength", 1),
            int_param("window_bars", 12),
            ratio_param("shallow_ratio", "0.382"),
            ratio_param("deep_ratio", "0.618"),
        ),
        _swing_close_windows,
    ),
    _key("fixed_rr_take_profit", 1): Material(
        _params(ratio_param("reward_risk", "2.0")), _position_opened
    ),
    _key("level_stop_loss", 1): Material({}, _stop_on_opportunity),
    _key("level_stop_loss", 2): Material({}, _stop_on_confirmation),
    _key("level_stop_loss", 3): Material({}, _stop_both),
    _key("market_order_intent", 1): Material({}, _market_v1),
    _key("market_order_intent", 2): Material({}, _market_v2),
    _key("permission_from_condition", 1): Material({}, _permission),
    _key("permission_from_condition", 2): Material({}, _permission),
    _key("price_compare", 1): Material(_params(str_param("operator", "GT")), _compare),
    _key("price_compare", 2): Material(_params(str_param("operator", "LE")), _compare),
    _key("rsi", 1): Material(
        _params(int_param("period", 3), int_param("window_bars", 6)), _close_window_of_six
    ),
    _key("sma", 1): Material(_params(int_param("period", 4)), _close_window_of_four),
    _key("swing_points", 1): Material(
        _params(int_param("strength", 1), int_param("window_bars", 12)), _swing_windows
    ),
    _key("threshold_compare", 1): Material(
        _params(str_param("operator", "GT"), ratio_param("threshold", "50.0")), _ratio_value
    ),
    _key("trailing_stop", 1): Material({}, _trailing_v1),
    _key("trailing_stop", 2): Material({}, _trailing_v2),
    _key("trailing_stop_with_exit", 1): Material({}, _trailing_with_exit),
}
