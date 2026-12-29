"""人工の 1 分足の並みと、候補の時刻・候補の値動き（D46 §7.2 の 1、§3.3・§3.4）。

値はすべて人工で、相場の値ではない。日付はラベル（時間帯と夏時間を決めるため）で、期間は設定が
2024-01-01 より前に限っている。

- 1 分足は bid の系列として作る（価格は点 = 0.001 の整数）。土曜と日曜（UTC）は足を作らない
  （市場が閉じている）。1 分の値動きは `MarketParams` の式（時間帯ごとの振れ・振れの大きい時期・
  時間帯の向きの偏り・続く流れ）。乱数は事前スクリーニングの核と同じ SplitMix64 の列
  （`DrawSequence`）から引き、正規分布に近い乱数は 16 ビットの一様な値 4 つの和で作る（浮動小数点の
  四則と平方根だけで、計算機によらず同じ並みになる）。
- 1 時間足は 1 分足をまとめて作り、ATR は本物の事前スクリーニングと同じ `HourlyAtr.build`（直近 14
  本の真の値幅の単純平均。決定 D46-J3）で作る。時刻 t の ATR は、t までに公開済み（終わりが t 以前）
  の 1 時間足だけで作る（D46 §3.8 の 2）。
- 候補の時刻（決定 D46-P6）: 足のある分の始まりのうち、24 時間後が期間の終わり以前で、ATR が
  決まる（0 より大きい）時刻。
- 値動き（決定 D46-P3・D46-4、決定 D46-I2）: 起点は判断時刻ちょうどに始まる 1 分足の始値から作る
  入る側の価格（買いは bid ＋ 幅、売りは bid）。時点 h の値は、h までに公開済みの最後の 1 分足の
  終値から作る決済する側の価格（買いは bid、売りは bid ＋ 幅）。向きに符号をそろえ、有利を正。
  24 時間までの最大含み益・最大含み損も同じ作り方（足の高値・安値）。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, localcontext
from typing import Final

from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.common.money import Price, decimal_from_int, kernel_context
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.timeframe import TimeframeRef
from odyssey_fx.evaluation.domain.screening import (
    SCREENING_HORIZON_MINUTES,
    CandidateMoves,
    CandidatePool,
    DrawSequence,
    ExcursionPair,
    candidate_pool,
)
from odyssey_fx.evaluation.domain.screening_moves import HourlyAtr
from odyssey_fx.evaluation.domain.trade_segments import TradingSession, trading_session
from odyssey_fx.marketdata.domain.bar import Bar, Provenance, ProvenanceKind
from odyssey_fx.marketdata.domain.series import PriceBasis, SeriesId
from tools.screening_synthetic.config import MarketParams, PathKind, SyntheticConfigError

__all__ = [
    "MINUTE",
    "PointMoves",
    "SyntheticMarket",
    "generate_market",
    "points_to_price",
]

MINUTE: Final = timedelta(minutes=1)

#: 最も遠い時点（分）。候補の時刻は、この長さの後が期間の終わり以前（決定 D46-P6）。
_LONGEST: Final = max(SCREENING_HORIZON_MINUTES)

_HOUR: Final = timedelta(hours=1)

#: 人工の 1 時間足の系列と出所（ラベル。相場の値ではない）。
_HOURLY_SERIES: Final = SeriesId(
    symbol=Symbol("USDJPY"), timeframe=TimeframeRef("1h", 1), basis=PriceBasis.BID
)
_PROVENANCE: Final = Provenance(kind=ProvenanceKind.AGGREGATED, source_ref="synthetic/1m/bid")

#: 時間帯は 30 分ごとに決まる（区分の窓の端は現地の正時か 30 分。UTC との差は正時の倍数）。
_BLOCK_MINUTES: Final = 30

_SQRT3: Final = 1.7320508075688772
_INV16: Final = 1.0 / 65536.0
_INV32: Final = 1.0 / 4294967296.0
_MASK16: Final = 0xFFFF
_MASK32: Final = 0xFFFFFFFF


def points_to_price(points: int | Decimal) -> Decimal:
    """点（0.001）の値を価格の単位の十進数にする（核の十進数の文脈の中で。呼び出し元の文脈に
    よらない。D02 §4.1）。
    """
    with localcontext(kernel_context()):
        value = decimal_from_int(points) if isinstance(points, int) else points
        return value.scaleb(-3)


def _normal(draws: DrawSequence) -> float:
    """平均 0・分散 1 に近い乱数（16 ビットの一様な値 4 つの和を中心と幅でそろえる）。"""
    value = draws.next_u64()
    total = (
        (value & _MASK16) + ((value >> 16) & _MASK16) + ((value >> 32) & _MASK16) + (value >> 48)
    )
    return (total * _INV16 - 2.0) * _SQRT3


@dataclass(frozen=True, slots=True)
class PointMoves:
    """候補の時刻 1 つをある向きで入ったとしたときの値動き（点。向きに符号をそろえ有利を正）。"""

    entry: int
    moves: tuple[int, ...]
    favorable: int
    adverse: int


class SyntheticMarket:
    """人工の 1 分足（bid）と 1 時間足の ATR（`generate_market` で作る）。

    分の番号 i は期間の始まりから数えた分（0 始まり）。足の無い分（週末）は `present[i]` が 0。
    """

    __slots__ = (
        "_atr_by_hour",
        "_max_high",
        "_min_low",
        "_prev_present",
        "close",
        "high",
        "kind",
        "low",
        "minutes",
        "open",
        "period",
        "present",
        "sessions",
        "spread_points",
    )

    def __init__(
        self,
        *,
        period: Interval,
        kind: PathKind,
        spread_points: int,
        present: bytearray,
        open_: list[int],
        high: list[int],
        low: list[int],
        close: list[int],
        sessions: list[TradingSession],
    ) -> None:
        self.period = period
        self.kind = kind
        self.spread_points = spread_points
        self.present = present
        self.open = open_
        self.high = high
        self.low = low
        self.close = close
        self.sessions = sessions
        self.minutes = len(present)
        self._prev_present = self._previous_present()
        self._atr_by_hour = self._hourly_atr()
        self._max_high, self._min_low = self._windows()

    # --- 作るときの計算 ------------------------------------------------------------------------

    def _previous_present(self) -> list[int]:
        found: list[int] = []
        last = -1
        for index in range(self.minutes):
            if self.present[index]:
                last = index
            found.append(last)
        return found

    def hourly_bars(self) -> list[Bar]:
        """1 分足をまとめた 1 時間足（足のある時だけ。公開は足の終わり）。"""
        found: list[Bar] = []
        for hour in range(self.minutes // 60):
            first = hour * 60
            minutes = [index for index in range(first, first + 60) if self.present[index]]
            if not minutes:
                continue
            start = self.time_of(first)
            interval = Interval(start, start + _HOUR)
            found.append(
                Bar(
                    series=_HOURLY_SERIES,
                    interval=interval,
                    open=Price(points_to_price(self.open[minutes[0]])),
                    high=Price(points_to_price(max(self.high[index] for index in minutes))),
                    low=Price(points_to_price(min(self.low[index] for index in minutes))),
                    close=Price(points_to_price(self.close[minutes[-1]])),
                    volume=decimal_from_int(0),
                    available_at=interval.end,
                    provenance=_PROVENANCE,
                )
            )
        return found

    def _hourly_atr(self) -> list[Decimal | None]:
        """時 k の足までを使った ATR（点の十進数）。

        本物の事前スクリーニングと同じ `HourlyAtr.build`（直近 14 本の真の値幅の単純平均。
        決定 D46-J3・D46-P5）で作る（同じ定義を 2 か所に書かない）。足の無い時は前の値を持ち越す。
        決まらなければ`None`。
        """
        bars = self.hourly_bars()
        atr = HourlyAtr.build(
            period=self.period, bars=bars, published_at=lambda bar: bar.available_at
        )
        by_hour: dict[int, Decimal | None] = {}
        with localcontext(kernel_context()):
            for bar, value in zip(bars, atr.values, strict=True):
                hour = self.index_of(bar.bar_start) // 60
                by_hour[hour] = None if value is None else value.scaleb(3)
        found: list[Decimal | None] = []
        current: Decimal | None = None
        for hour in range(-(-self.minutes // 60)):
            if hour in by_hour:
                current = by_hour[hour]
            found.append(current)
        return found

    def _windows(self) -> tuple[list[int], list[int]]:
        """分 i から 24 時間（[i, i + 24 時間) に始まる足）の最高の高値と最低の安値。

        24 時間後が期間の中にある分だけを埋める（それ以外は 0 のまま。候補にならない）。
        """
        size = self.minutes
        max_high = [0] * size
        min_low = [0] * size
        highs: deque[int] = deque()
        lows: deque[int] = deque()
        for index in range(size):
            if self.present[index]:
                while highs and self.high[highs[-1]] <= self.high[index]:
                    highs.pop()
                highs.append(index)
                while lows and self.low[lows[-1]] >= self.low[index]:
                    lows.pop()
                lows.append(index)
            start = index - _LONGEST + 1
            if start < 0:
                continue
            while highs and highs[0] < start:
                highs.popleft()
            while lows and lows[0] < start:
                lows.popleft()
            if highs:
                max_high[start] = self.high[highs[0]]
                min_low[start] = self.low[lows[0]]
        return max_high, min_low

    # --- 読む口 ----------------------------------------------------------------------------------

    def time_of(self, index: int) -> UtcTime:
        """分の番号の始まりの時刻。"""
        return self.period.start + MINUTE * index

    def index_of(self, moment: UtcTime) -> int:
        """時刻の分の番号（期間の中の分の始まりでなければ `SyntheticConfigError`）。"""
        offset = moment.value - self.period.start.value
        index, rest = divmod(offset, MINUTE)
        if rest or not 0 <= index < self.minutes:
            raise SyntheticConfigError(f"{moment} is not a minute start inside the period")
        return int(index)

    def session_of(self, index: int) -> TradingSession:
        """分 i の時間帯の区分（D44 の区分の関数で 30 分ごとに決めたもの）。"""
        return self.sessions[index // _BLOCK_MINUTES]

    def atr_points(self, index: int) -> Decimal | None:
        """分 i の始まりに公開済みの 1 時間足の ATR（点）。"""
        hour = index // 60 - 1
        if hour < 0:
            return None
        return self._atr_by_hour[hour]

    def is_candidate(self, index: int) -> bool:
        """候補の時刻か（足があり、24 時間後が期間の中、ATR が 0 より大きい。決定 D46-P6）。"""
        if not 0 <= index or index + _LONGEST > self.minutes or not self.present[index]:
            return False
        atr = self.atr_points(index)
        return atr is not None and atr > 0

    def candidate_indexes(self) -> list[int]:
        """候補の分の番号（昇順）。"""
        return [index for index in range(self.minutes) if self.is_candidate(index)]

    def point_moves(self, index: int, side: OrderSide) -> PointMoves:
        """候補の分 i から `side` で入ったとしたときの値動き（点）。"""
        if not self.is_candidate(index):
            raise SyntheticConfigError(f"minute {index} is not a candidate start")
        spread = self.spread_points
        bid = self.open[index]
        exits = [
            self.close[self._prev_present[index + minutes - 1]]
            for minutes in SCREENING_HORIZON_MINUTES
        ]
        top = self._max_high[index]
        bottom = self._min_low[index]
        if side is OrderSide.BUY:
            entry = bid + spread
            return PointMoves(
                entry=entry,
                moves=tuple(exit_bid - entry for exit_bid in exits),
                favorable=top - entry,
                adverse=entry - bottom,
            )
        return PointMoves(
            entry=bid,
            moves=tuple(bid - (exit_bid + spread) for exit_bid in exits),
            favorable=bid - (bottom + spread),
            adverse=(top + spread) - bid,
        )

    def candidate_pool(self) -> CandidatePool:
        """事前スクリーニングの核の候補のプール（段の境は候補の ATR から。決定 D46-P5・P6）。"""
        items = []
        for index in self.candidate_indexes():
            atr = self.atr_points(index)
            if atr is None:  # pragma: no cover - is_candidate が除いた
                continue
            items.append((self.time_of(index), points_to_price(atr)))
        return candidate_pool(self.period, items)

    def measure(self) -> Callable[[UtcTime, OrderSide], CandidateMoves]:
        """事前スクリーニングの核に渡す候補の値動きの関数（価格の単位）。"""

        def measure(moment: UtcTime, side: OrderSide) -> CandidateMoves:
            index = self.index_of(moment)
            found = self.point_moves(index, side)
            atr = self.atr_points(index)
            if atr is None:  # pragma: no cover - point_moves が候補を確かめた
                raise SyntheticConfigError("a candidate has an ATR")
            return CandidateMoves(
                atr=points_to_price(atr),
                moves=tuple(points_to_price(move) for move in found.moves),
                excursion=ExcursionPair(
                    favorable=points_to_price(found.favorable),
                    adverse=points_to_price(found.adverse),
                ),
            )

        return measure


def generate_market(
    params: MarketParams, period: Interval, kind: PathKind, seed: int
) -> SyntheticMarket:
    """人工の 1 分足を作る（同じ母数・期間・種類・種なら同じ並み）。"""
    if not isinstance(params, MarketParams) or not isinstance(kind, PathKind):
        raise SyntheticConfigError("generate_market requires MarketParams and a PathKind")
    minutes = (period.end.value - period.start.value) // MINUTE
    draws = DrawSequence(seed)
    blocks = -(-minutes // _BLOCK_MINUTES)
    sessions = [
        trading_session(period.start + timedelta(minutes=_BLOCK_MINUTES * block))
        for block in range(blocks)
    ]
    multipliers = dict(params.session_multipliers)
    present = bytearray(minutes)
    open_: list[int] = [0] * minutes
    high: list[int] = [0] * minutes
    low: list[int] = [0] * minutes
    close: list[int] = [0] * minutes
    price = params.start_points
    cluster = 1.0
    trend = 0.0
    sigma = params.sigma_points
    wick = params.wick_fraction
    multiplier = 1.0
    bias = 0.0
    open_market = False
    for index in range(minutes):
        if index % 60 == 0:
            cluster = 1.0 + params.cluster_persistence * (cluster - 1.0)
            cluster += params.cluster_noise * _normal(draws)
            cluster = min(max(cluster, params.cluster_floor), params.cluster_cap)
            if kind is PathKind.TREND:
                trend = params.trend_persistence * trend + params.trend_noise_points * _normal(
                    draws
                )
            open_market = (period.start.value + MINUTE * index).weekday() < 5
        if index % _BLOCK_MINUTES == 0:
            session = sessions[index // _BLOCK_MINUTES]
            multiplier = multipliers[session]
            bias = (
                params.bias_points_per_minute
                if kind is PathKind.SESSION_BIAS and session is params.bias_session
                else 0.0
            )
        if not open_market:
            open_[index] = high[index] = low[index] = close[index] = price
            continue
        scale = sigma * multiplier * cluster
        delta = round(scale * _normal(draws) + bias + trend)
        wicks = draws.next_u64()
        up = round((wicks & _MASK32) * _INV32 * scale * wick)
        down = round((wicks >> 32) * _INV32 * scale * wick)
        first = price
        last = price + delta
        present[index] = 1
        open_[index] = first
        close[index] = last
        high[index] = max(first, last) + up
        low[index] = min(first, last) - down
        if low[index] <= 0:
            raise SyntheticConfigError("the synthetic price fell to zero; change the parameters")
        price = last
    return SyntheticMarket(
        period=period,
        kind=kind,
        spread_points=params.spread_points,
        present=present,
        open_=open_,
        high=high,
        low=low,
        close=close,
        sessions=sessions,
    )
