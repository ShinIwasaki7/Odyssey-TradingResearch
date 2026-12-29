"""人工の合図の組（D46 §7.2 の 2）。

どの組も、合図の時刻は候補の時刻（決定 D46-P6）から引く（でたらめな時刻。時間帯のくせの組だけは
向きの偏った時間帯の候補から引く）。合図の値動きは候補と同じ作り方（`SyntheticMarket.point_moves`）
で測り、入場に優位性のある組だけ、合図の後の値動きに決まった大きさの向きを足す（人工の値動きの並み
そのものは変えない。ランダムな時刻の値動きは元の並みのまま）。

- 価格の R = 判断時刻に公開済みの 1 時間足の ATR × `stop_atr_multiple`（点に丸める）。
- 入場に優位性のある組: 時点 h の値動きに `大きさ × R × min(h / 長さ, 1)` を足す。24 時間までの
  最大含み益・最大含み損も、足の高値・安値に同じ量（その足の終わりまでの経過で）を足して測る。
- 出口の参考の列（トレーリングストップの平均 R）は、`trailing_r` で別に測る（事前スクリーニングの計
  算には入らない。事前スクリーニングは入場の後の値動きだけを見る）。
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Final

from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.common.money import decimal_from_int, kernel_context
from odyssey_fx.common.time import Interval
from odyssey_fx.evaluation.domain.screening import (
    SCREENING_HORIZON_MINUTES,
    DrawSequence,
    ExcursionPair,
    ScreeningSignal,
)
from odyssey_fx.evaluation.domain.trade_excursions import PostEntryMove, PostEntryStatus
from odyssey_fx.evaluation.domain.trade_segments import TradingSession
from tools.screening_synthetic.config import (
    CountLevel,
    GroupKind,
    SignalGroup,
    SignalParams,
    SyntheticConfigError,
)
from tools.screening_synthetic.market import MINUTE, SyntheticMarket, points_to_price

__all__ = [
    "draw_signals",
    "group_choices",
    "signal_at",
    "signal_count",
    "trailing_r",
]

_LONGEST: Final = max(SCREENING_HORIZON_MINUTES)
_ONE: Final = Decimal(1)
#: 1 年の分（365.25 日）。
_YEAR_MINUTES: Final = Decimal("525960")


def signal_count(level: CountLevel, period: Interval) -> int:
    """期間の中に置く合図の数（1 年あたりの数 × 期間の年数。偶数への丸め。最低 1）。"""
    minutes = decimal_from_int((period.end.value - period.start.value) // MINUTE)
    with localcontext(kernel_context()):
        value = decimal_from_int(level.per_year) * minutes / _YEAR_MINUTES
        rounded = value.quantize(_ONE, rounding=ROUND_HALF_EVEN)
    return max(1, int(rounded))


def group_choices(
    market: SyntheticMarket, group: SignalGroup, bias_session: TradingSession
) -> list[int]:
    """組の合図を置ける候補の分の番号（時間帯のくせの組は、向きの偏った時間帯の候補だけ）。"""
    indexes = market.candidate_indexes()
    if group.kind is GroupKind.SESSION_BIAS:
        indexes = [index for index in indexes if market.session_of(index) is bias_session]
    if not indexes:
        raise SyntheticConfigError(f"the group {group.name} has no candidate minute")
    return indexes


def _price_r_points(market: SyntheticMarket, index: int, params: SignalParams) -> int | None:
    atr = market.atr_points(index)
    if atr is None:
        return None
    with localcontext(kernel_context()):
        value = (params.stop_atr_multiple * atr).quantize(_ONE, rounding=ROUND_HALF_EVEN)
    points = int(value)
    return points if points > 0 else None


def _edge_points(edge_total: Decimal, elapsed: int, window: int) -> Decimal:
    """経過 `elapsed` 分の時点で足す量（点）。"""
    with localcontext(kernel_context()):
        return edge_total * decimal_from_int(min(elapsed, window)) / decimal_from_int(window)


def _edge_excursion(
    market: SyntheticMarket,
    index: int,
    side: OrderSide,
    entry: int,
    edge_total: Decimal,
    window: int,
) -> ExcursionPair:
    """足の高値・安値に向きの量を足して測る 24 時間までの最大含み益・最大含み損（点から価格へ）。

    分 `offset` の足（終わりは合図から `offset + 1` 分）には `_edge_points(edge_total, offset + 1)`
    を足す。比べは整数で行う（量を分数 `分子 / 分母` にし、全体に `長さ × 分母` を掛ける）。
    """
    spread = market.spread_points
    numerator, denominator = edge_total.as_integer_ratio()
    scale = window * denominator
    best_gain: int | None = None
    best_loss: int | None = None
    for offset in range(_LONGEST):
        bar = index + offset
        if not market.present[bar]:
            continue
        drift = numerator * min(offset + 1, window)
        if side is OrderSide.BUY:
            gain = market.high[bar] * scale + drift
            loss = -(market.low[bar] * scale + drift)
        else:
            gain = drift - market.low[bar] * scale
            loss = market.high[bar] * scale - drift
        best_gain = gain if best_gain is None or gain > best_gain else best_gain
        best_loss = loss if best_loss is None or loss > best_loss else best_loss
    if best_gain is None or best_loss is None:  # pragma: no cover - 候補の分には足がある
        raise SyntheticConfigError("a candidate minute has a bar")
    with localcontext(kernel_context()):
        divisor = decimal_from_int(scale)
        if side is OrderSide.BUY:
            favorable = decimal_from_int(best_gain) / divisor - entry
            adverse = entry + decimal_from_int(best_loss) / divisor
        else:
            favorable = entry + decimal_from_int(best_gain) / divisor - spread
            adverse = decimal_from_int(best_loss) / divisor + spread - entry
    return ExcursionPair(favorable=points_to_price(favorable), adverse=points_to_price(adverse))


def signal_at(
    market: SyntheticMarket,
    index: int,
    side: OrderSide,
    params: SignalParams,
    edge_r: Decimal | None = None,
) -> ScreeningSignal:
    """候補の分 `index` に `side` の合図を 1 つ作る（入場に優位性のある組は `edge_r` を足す）。"""
    found = market.point_moves(index, side)
    atr = market.atr_points(index)
    price_r = _price_r_points(market, index, params)
    edge_total: Decimal | None = None
    if edge_r is not None:
        if price_r is None:
            raise SyntheticConfigError("an entry-edge signal needs a price R")
        with localcontext(kernel_context()):
            edge_total = edge_r * decimal_from_int(price_r)
    moves: list[PostEntryMove] = []
    with localcontext(kernel_context()):
        for minutes, move in zip(SCREENING_HORIZON_MINUTES, found.moves, strict=True):
            points = decimal_from_int(move)
            if edge_total is not None:
                points += _edge_points(edge_total, minutes, params.edge_window_minutes)
            moves.append(
                PostEntryMove(
                    horizon_minutes=minutes,
                    status=PostEntryStatus.MEASURED,
                    move=points_to_price(points),
                    move_pips=points.scaleb(-1),
                    move_r=None if price_r is None else points / decimal_from_int(price_r),
                )
            )
    if edge_total is None:
        excursion = ExcursionPair(
            favorable=points_to_price(found.favorable), adverse=points_to_price(found.adverse)
        )
    else:
        excursion = _edge_excursion(
            market, index, side, found.entry, edge_total, params.edge_window_minutes
        )
    return ScreeningSignal(
        decision_time=market.time_of(index),
        side=side,
        price_r=None if price_r is None else points_to_price(price_r),
        atr=None if atr is None else points_to_price(atr),
        moves=tuple(moves),
        excursion=excursion,
    )


def draw_signals(
    market: SyntheticMarket,
    group: SignalGroup,
    choices: Sequence[int],
    count: int,
    seed: int,
    params: SignalParams,
    bias_up: bool,
) -> tuple[ScreeningSignal, ...]:
    """組の合図を `count` 個引く（時刻は `choices` から重複を許して一様に。向きは半々）。

    時間帯のくせの組は、向きの偏りと同じ向き（`bias_up` なら買い）だけで置く。入場に優位性のある
    組は `group.edge_r` を足す。引く順は合図の番号の順で、同じ種なら同じ合図になる。
    """
    if not choices:
        raise SyntheticConfigError("draw_signals needs candidate minutes")
    draws = DrawSequence(seed)
    found: list[ScreeningSignal] = []
    for _ in range(count):
        index = choices[draws.below(len(choices))]
        if group.kind is GroupKind.SESSION_BIAS:
            side = OrderSide.BUY if bias_up else OrderSide.SELL
        else:
            side = OrderSide.BUY if draws.below(2) == 0 else OrderSide.SELL
        found.append(signal_at(market, index, side, params, group.edge_r))
    return tuple(found)


def trailing_r(
    market: SyntheticMarket, signal: ScreeningSignal, params: SignalParams
) -> Decimal | None:
    """出口の参考の列: 合図の時刻に入り、トレーリングストップで閉じたときの損益（R）。

    入る価格は合図と同じ作り方（買いは bid ＋ 幅、売りは bid）。最初のストップロスは R、各分の足で
    ストップロスに触れたらその価格で閉じ（触れたかを先に見る）、触れなければその足の終値（決済する
    側の価格）までの最も有利な値から `trail_r` × R の位置へストップロスを寄せる。最長の保有か期間の
    終わりで、最後の足の終値で閉じる。価格の R が決まらない合図は `None`。
    """
    if signal.price_r is None:
        return None
    index = market.index_of(signal.decision_time)
    spread = market.spread_points
    with localcontext(kernel_context()):
        risk = int(signal.price_r.scaleb(3))
        trail = int((params.trail_r * decimal_from_int(risk)).quantize(_ONE, ROUND_HALF_EVEN))
    last = min(index + params.max_hold_minutes, market.minutes)
    buy = signal.side is OrderSide.BUY
    entry = market.open[index] + spread if buy else market.open[index]
    stop = entry - risk if buy else entry + risk
    best = entry
    exit_price: int | None = None
    closing = entry
    for bar in range(index, last):
        if not market.present[bar]:
            continue
        if buy:
            if market.low[bar] <= stop:
                exit_price = stop
                break
            closing = market.close[bar]
            best = max(best, closing)
            stop = max(stop, best - trail)
        else:
            if market.high[bar] + spread >= stop:
                exit_price = stop
                break
            closing = market.close[bar] + spread
            best = min(best, closing)
            stop = min(stop, best + trail)
    if exit_price is None:
        exit_price = closing
    gain = exit_price - entry if buy else entry - exit_price
    with localcontext(kernel_context()):
        return decimal_from_int(gain) / decimal_from_int(risk)
