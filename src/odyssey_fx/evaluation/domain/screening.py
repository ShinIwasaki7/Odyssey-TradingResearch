"""安い事前スクリーニングの計算の核（D46 §3.3・§3.4・§3.6・§5.2・§5.3。実装 PR 1。判定に使わない）。

事前スクリーニングは、カードの合図（注文の要求まで進んだ取引機会。決定 D46-P2）の後の値動きを、同じ
条件のランダムな時刻の後の値動きと比べる（D46 §3）。本モジュールは、その**統計の部分**だけを持つ
純粋関数と成果物の型である。合図の取り出し（短い区間の普通の run と判断履歴の読み出し）と、1
分足からの値動きの測定は実装 PR 2 が行い、値動きは D44 の項目 4「入場の後の値動き」の型
（`PostEntryMove`）で受け取る。

- **乱数の種**（決定 D46-P8）: カードの識別子・実験の識別子・試行の番号・事前スクリーニングの版の
  正規化エンコードの sha256 から決める（`screening_seed`）。
- **乱数の列**: 種から決まる SplitMix64 の列（`DrawSequence`）。Python の版や `random` の実装に
  よらず、同じ種なら同じ列になる。
- **そろえる 3 つ**（決定 D46-5）: 時間帯（D44 の 5 区分。`trade_segments.trading_session` を
  そのまま使う）・変動の大きさ（1 時間足の ATR の 3 段。決定 D46-P5）・向き（ランダムな時刻は
  元の合図と同じ向きで測る）。
- **候補**（決定 D46-P6）: 期間の中の 1 分足の始まりの時刻のうち、4 つの時点（最長 24 時間）が
  すべて期間の中に入る時刻（`is_candidate_start`）。
- **並び**（決定 D46-P7）: 合図 1 つにつき同じ段から 1 つ引き、合図と同じ数のランダムな時刻の平均を
  測る。これを 1,000 回（出発点の値）繰り返す。
- **順位**（D46 §3.4 の 4、§11.1 の S-5）: ランダムの平均の並びの中で、合図の平均が下から
  何割の位置にあるか。同じ値は半分ずつ数える（中間の順位）。
- **件数の守り**（決定 D46-P9）: 30 件未満の列は平均・順位・割合を出さず件数だけを出す。
- **分類**（決定 D46-1、D46 §5.2・§5.3）: 表示だけのときは線を持たない。線があるときは、全試行が
  線に当たると「落とす」、どれかの試行が判定できて線に当たらないと「通す」、それ以外は
  「判定できない」。

実装 PR で定める細部（D46 §11.1 の S-2〜S-6・S-15）は、D46 第0.5節の決定の表 3（決定
D46-I1〜D46-I10。2026-12-17、人間）にある。

**先読みの守り**（D46 §3.8）: 候補と合図は事前スクリーニングの期間の中だけで、期間が研究期間の外
（2024-01-01 以降）に届くとき・期間の外の候補や合図を渡されたときは、何も計算せずに構造エラー
（D44 の `MinuteWindowViolation`）で止める。値動きを測る関数は候補の時刻だけで呼ぶ。

**判定に使わない**（D46 §3.8 の 5）: 本モジュールの型は判定・選定の関数（`domain.search`）の引数
にも、判定の結果の型の項目にも現れない（`tests/unit/evaluation/test_screening_not_judged.py`）。

どれも実時計・ファイルを読まない純粋関数である（十進数だけで計算し `float` を使わない）。乱数は
種から決まる列だけを使う。
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, localcontext
from enum import Enum
from types import MappingProxyType
from typing import Final

from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price, PriceOffset, decimal_from_int, kernel_context
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.domain.trade_excursions import (
    MIN_EXCURSION_TRADES,
    POST_ENTRY_HORIZON_MINUTES,
    MinuteSpread,
    MinuteWindowViolation,
    PostEntryMove,
    PostEntryStatus,
    require_minute_bars,
    require_minute_spread,
    require_minute_window,
    spread_at,
)
from odyssey_fx.evaluation.domain.trade_segments import TradingSession, trading_session
from odyssey_fx.marketdata.domain.bar import Bar

__all__ = [
    "ATR_PERIOD",
    "CLOSE_SIGNAL_WINDOW",
    "MIN_SCREENING_SIGNALS",
    "MIN_STRATUM_CANDIDATES",
    "PERMUTATION_COUNT",
    "SCREENING_HORIZON_MINUTES",
    "CandidateMeasure",
    "CandidateMoves",
    "CandidatePool",
    "DrawSequence",
    "ExcursionPair",
    "HorizonScreening",
    "ScreeningLine",
    "ScreeningMode",
    "ScreeningResult",
    "ScreeningSignal",
    "ScreeningTrialStatus",
    "ScreeningVerdict",
    "Stratum",
    "TierBounds",
    "TrialScreening",
    "VolatilityTier",
    "build_screening",
    "candidate_pool",
    "classify_screening",
    "is_candidate_start",
    "merge_close_signals",
    "screen_trial",
    "screening_seed",
    "start_price",
    "stratum_of",
    "trial_line_hit",
    "volatility_tier",
    "volatility_tier_bounds",
]

#: 測る時点（分）。D44 の項目 4 と同じ 15 分・1 時間・4 時間・24 時間（決定 D46-4・D46-P4）。
SCREENING_HORIZON_MINUTES: Final = POST_ENTRY_HORIZON_MINUTES

#: 件数の守りの下限（決定 D46-P9。D44 の決定 D44-4 と同じ定数を参照する）。
MIN_SCREENING_SIGNALS: Final = MIN_EXCURSION_TRADES

#: ランダムな並びを作る回数（決定 D46-P7。出発点の値で、合否の線ではない。変えるのは人間の決定
#: だけ）。
PERMUTATION_COUNT: Final = 1000

#: 変動の大きさを測る 1 時間足の ATR の本数（決定 D46-P5。値は実装 PR 2 が測るときに使う）。
ATR_PERIOD: Final = 14

#: 同じ向きの合図を 1 つにまとめる間隔（D46 §3.2、§11.1 の S-2。決定 D46-I1）。
CLOSE_SIGNAL_WINDOW: Final = timedelta(hours=24)

#: 段の候補がこれより少ないと、その段の合図を比べから外して件数を出す（§11.1 の S-4。決定 D46-I4）。
MIN_STRATUM_CANDIDATES: Final = 30

#: 起点の 1 分足を探す長さ（最初の時点。§11.1 の S-3。決定 D46-I2）。判断時刻からこの長さより前に
#: 始まる足だけを使い、ちょうどこの長さの後に始まる足は使わない（人間の決定 2026-12-17）。
_START_SEARCH: Final = timedelta(minutes=min(SCREENING_HORIZON_MINUTES))

#: 候補の時刻から最も遠い時点（決定 D46-P6）。
_LONGEST_HORIZON: Final = timedelta(minutes=max(SCREENING_HORIZON_MINUTES))

_U64: Final = (1 << 64) - 1


# --- 乱数の種と列（決定 D46-P8）------------------------------------------------------------------


def _require_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise KernelValueError(f"{label} must be a non-empty str")
    return value


def _require_int(value: object, label: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise KernelValueError(f"{label} must be an int >= {minimum}")
    return value


def screening_seed(
    *, card_id: str, experiment_id: str, trial_index: int, screening_version: int
) -> int:
    """事前スクリーニングの乱数の種（決定 D46-P8）。

    4 つの値の正規化エンコード（D02 §9.3）の sha256 の先頭 64 ビットを、符号なしの整数にする。
    同じ 4 つなら同じ種になり、どれか 1 つが違えば別の種になる。種は成果物に書く。
    """
    payload = {
        "card_id": _require_text(card_id, "screening_seed.card_id"),
        "experiment_id": _require_text(experiment_id, "screening_seed.experiment_id"),
        "purpose": "D46 screening permutation seed",
        "screening_version": _require_int(screening_version, "screening_version", 1),
        "trial_index": _require_int(trial_index, "screening_seed.trial_index", 0),
    }
    return int(digest(payload).hex[:16], 16)


class DrawSequence:
    """種から決まる乱数の列（SplitMix64）。

    Python の `random` の実装の変更に左右されないよう、短い既知の算法を自前で持つ。`below(n)` は
    0 以上 n 未満の整数を偏りなく返す（範囲の端の余りを捨ててやり直す）。
    """

    __slots__ = ("_state",)

    def __init__(self, seed: int) -> None:
        if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= _U64:
            raise KernelValueError("DrawSequence seed must be an int in [0, 2**64)")
        self._state = seed

    def next_u64(self) -> int:
        """次の 64 ビットの値。"""
        self._state = (self._state + 0x9E3779B97F4A7C15) & _U64
        value = self._state
        value = ((value ^ (value >> 30)) * 0xBF58476D1CE4E5B9) & _U64
        value = ((value ^ (value >> 27)) * 0x94D049BB133111EB) & _U64
        return value ^ (value >> 31)

    def below(self, bound: int) -> int:
        """0 以上 `bound` 未満の整数（`bound` >= 1）。"""
        if isinstance(bound, bool) or not isinstance(bound, int) or bound < 1:
            raise KernelValueError("DrawSequence.below requires an int >= 1")
        limit = ((_U64 + 1) // bound) * bound
        while True:
            value = self.next_u64()
            if value < limit:
                return value % bound


# --- そろえる段（決定 D46-5・D46-P5）----------------------------------------------------------


class VolatilityTier(Enum):
    """変動の大きさの段（1 時間足の ATR の 3 段。決定 D46-P5）。"""

    LOW = "LOW"
    MIDDLE = "MIDDLE"
    HIGH = "HIGH"


@dataclass(frozen=True, slots=True)
class TierBounds:
    """変動の大きさの段の境（3 等分の 2 つの値。§11.1 の S-4。決定 D46-I3）。

    ATR が `lower` 以下なら低い段、`lower` より大きく `upper` 以下なら中の段、`upper` より大きければ
    高い段。合図とランダムな時刻に同じ境を使う。
    """

    lower: Decimal
    upper: Decimal

    def __post_init__(self) -> None:
        for name in ("lower", "upper"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                raise KernelValueError(f"TierBounds.{name} must be a finite Decimal >= 0")
        if self.lower > self.upper:
            raise KernelValueError("TierBounds.lower must not exceed upper")


def _require_atr(value: object, label: str) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise KernelValueError(f"{label} must be a finite Decimal >= 0")
    return value


def volatility_tier_bounds(values: Sequence[Decimal]) -> TierBounds:
    """候補の時刻の ATR を 3 等分する 2 つの値（決定 D46-P5、§11.1 の S-4。決定 D46-I3）。

    小さい順に並べ、n 個のうち `ceil(n / 3)` 番目と `ceil(2n / 3)` 番目（1 から数える）の値を境に
    する（最も近い順位の分位点。値の補間をしない）。3 個未満は段を作れないので `KernelValueError`。
    """
    ordered = sorted(_require_atr(value, "volatility_tier_bounds value") for value in values)
    count = len(ordered)
    if count < 3:
        raise KernelValueError("volatility_tier_bounds requires at least 3 values")
    return TierBounds(lower=ordered[-(-count // 3) - 1], upper=ordered[-(-2 * count // 3) - 1])


def volatility_tier(atr: Decimal, bounds: TierBounds) -> VolatilityTier:
    """ATR の段（境の値ちょうどは低い側の段に入れる。決定 D46-I3）。"""
    _require_atr(atr, "volatility_tier atr")
    if not isinstance(bounds, TierBounds):
        raise KernelValueError("volatility_tier requires TierBounds")
    if atr <= bounds.lower:
        return VolatilityTier.LOW
    if atr <= bounds.upper:
        return VolatilityTier.MIDDLE
    return VolatilityTier.HIGH


@dataclass(frozen=True, slots=True)
class Stratum:
    """ランダムな時刻を引く段（時間帯 × 変動の大きさ。向きは測るときに合図からそろえる）。"""

    session: TradingSession
    tier: VolatilityTier

    def __post_init__(self) -> None:
        if not isinstance(self.session, TradingSession):
            raise KernelValueError("Stratum.session must be a TradingSession")
        if not isinstance(self.tier, VolatilityTier):
            raise KernelValueError("Stratum.tier must be a VolatilityTier")


def stratum_of(moment: UtcTime, atr: Decimal, bounds: TierBounds) -> Stratum:
    """時刻の段（時間帯は D44 の区分の関数 `trading_session` をそのまま使う。決定 D46-5）。"""
    return Stratum(session=trading_session(moment), tier=volatility_tier(atr, bounds))


# --- 候補（決定 D46-P6）--------------------------------------------------------------------------


def is_candidate_start(start: UtcTime, period: Interval) -> bool:
    """`start` がランダムな時刻の候補になれる位置か（決定 D46-P6）。

    期間の中にあり、最も遠い時点（24 時間後）が期間の終わり以前であること（時点が期間の終わりと
    ちょうど同じなら測る。D44 の「測れない」の数え方と同じ）。市場が開いていること（その分の
    1 分足があること）は、候補を作る側（実装 PR 2）が 1 分足の始まりの時刻だけを渡して守る。
    """
    if not isinstance(start, UtcTime) or not isinstance(period, Interval):
        raise KernelValueError("is_candidate_start requires a UtcTime and an Interval")
    return period.start <= start and start + _LONGEST_HORIZON <= period.end


@dataclass(frozen=True, slots=True)
class CandidatePool:
    """段ごとのランダムな時刻の候補（決定 D46-P5・P6。`candidate_pool` で作る）。

    `strata` は段ごとの候補の時刻（昇順）。候補の無い段は持たない。`bounds` は候補の ATR から
    作った段の境で、合図の段にも同じ境を使う。

    `strata` は構築のときに写しを取り、読み取り専用の対応表（`MappingProxyType`）として持つ
    （呼び出し元の辞書を後で変えても、プールの候補と `candidate_count` は食い違わない）。期間が研究
    期間の外に届くとき・候補になれない時刻（`is_candidate_start` が偽）や段の中で昇順でない時刻が
    あるときは、直接構築しても `candidate_pool` と同じく拒む。段の割り当て（時間帯と ATR の段）は
    `candidate_pool` が決める。
    """

    period: Interval
    bounds: TierBounds
    strata: Mapping[Stratum, tuple[UtcTime, ...]]
    candidate_count: int

    def __post_init__(self) -> None:
        if not isinstance(self.period, Interval) or not isinstance(self.bounds, TierBounds):
            raise KernelValueError("CandidatePool requires a period and TierBounds")
        require_minute_window(self.period, self.period)
        if not isinstance(self.strata, Mapping):
            raise KernelValueError("CandidatePool.strata must be a Mapping")
        copied = dict(self.strata)
        for stratum, times in copied.items():
            if not isinstance(stratum, Stratum) or not isinstance(times, tuple) or not times:
                raise KernelValueError("CandidatePool.strata maps a Stratum to non-empty times")
            previous: UtcTime | None = None
            for start in times:
                if not isinstance(start, UtcTime):
                    raise KernelValueError("CandidatePool.strata holds UtcTime values")
                if previous is not None and start <= previous:
                    raise KernelValueError("CandidatePool.strata holds ascending times")
                if not is_candidate_start(start, self.period):
                    raise MinuteWindowViolation(
                        f"the candidate {start} is outside the screening period {self.period} or"
                        " its last horizon passes the period end (D46 §3.8, 決定 D46-P6)"
                    )
                previous = start
        object.__setattr__(self, "strata", MappingProxyType(copied))
        _require_int(self.candidate_count, "CandidatePool.candidate_count", 0)
        if self.candidate_count != sum(len(times) for times in self.strata.values()):
            raise KernelValueError("CandidatePool.candidate_count must match the strata")

    def times(self, stratum: Stratum) -> tuple[UtcTime, ...]:
        """段の候補（無ければ空）。"""
        return self.strata.get(stratum, ())


def candidate_pool(
    period: Interval, candidates: Iterable[tuple[UtcTime, Decimal]]
) -> CandidatePool:
    """候補の時刻とその時刻の ATR から、段の境と段ごとの候補を作る（決定 D46-P5・P6）。

    - `period` は事前スクリーニングの期間（最初の選定区間）。研究期間の外（2024-01-01 以降）に
      届くと、何も計算せずに `MinuteWindowViolation`（D44 の先読みの守りと同じ構造エラー）。
    - `candidates` は時刻の昇順で重ならない `(候補の時刻, その時刻に公開済みの 1 時間足の ATR)`。
      候補になれない時刻（`is_candidate_start` が偽）が混じると `MinuteWindowViolation`。
    """
    if not isinstance(period, Interval):
        raise KernelValueError("candidate_pool requires an Interval")
    require_minute_window(period, period)
    items = list(candidates)
    previous: UtcTime | None = None
    for item in items:
        if not isinstance(item, tuple) or len(item) != 2 or not isinstance(item[0], UtcTime):
            raise KernelValueError("candidate_pool requires (UtcTime, Decimal) pairs")
        start = item[0]
        if previous is not None and start <= previous:
            raise KernelValueError("candidate_pool requires the times in ascending order")
        if not is_candidate_start(start, period):
            raise MinuteWindowViolation(
                f"the candidate {start} is outside the screening period {period} or its last"
                " horizon passes the period end; nothing was computed (D46 §3.8, 決定 D46-P6)"
            )
        previous = start
    bounds = volatility_tier_bounds([atr for _, atr in items])
    grouped: dict[Stratum, list[UtcTime]] = {}
    for start, atr in items:
        grouped.setdefault(stratum_of(start, atr, bounds), []).append(start)
    return CandidatePool(
        period=period,
        bounds=bounds,
        strata={stratum: tuple(times) for stratum, times in grouped.items()},
        candidate_count=len(items),
    )


# --- 起点の価格（決定 D46-P3、§11.1 の S-3）------------------------------------------------------


def start_price(
    *, side: OrderSide, decision_time: UtcTime, bars: Sequence[Bar], spread_model: MinuteSpread
) -> Price | None:
    """値動きの起点の価格（入る側の価格。決定 D46-P3、§11.1 の S-3。決定 D46-I2）。

    判断時刻の後の最初の 1 分足（始まりが判断時刻以後。判断時刻ちょうどに始まる足を含む）の始値から
    作る。買いは bid ＋ その足の始まりの時刻のマスの幅（固定の幅の run は固定の幅。D50 第8.3節）、
    売りは bid。記録の無い分は飛ばして次の足を使う。判断時刻から 15 分（最初の時点）より前に
    始まる足が無ければ起点は決まらない（`None`。ちょうど 15 分後に始まる足は使わない。人間の決定
    2026-12-17）。

    `bars` は bid の 1 分足（始まりの昇順）。合図とランダムな時刻に同じ作り方を当てる。
    """
    if not isinstance(side, OrderSide) or not isinstance(decision_time, UtcTime):
        raise KernelValueError("start_price requires an OrderSide and a UtcTime")
    require_minute_spread(spread_model, "start_price")
    # 1 分足であることと始まりの昇順は、D44 の同じ検査（`require_minute_bars`）をそのまま使う。
    require_minute_bars(bars)
    starts = [bar.bar_start for bar in bars]
    index = bisect_left(starts, decision_time)
    if index == len(bars) or bars[index].bar_start >= decision_time + _START_SEARCH:
        return None
    bid = bars[index].open
    if side is not OrderSide.BUY:
        return bid
    # 幅は起点の足の始まりの時刻のマス（D50 第8.3節。決定 P11。固定の幅なら今と同じ）。
    return spread_at(spread_model, bars[index].bar_start).ask_from_bid(bid)


# --- 合図（決定 D46-P2・D46-4）--------------------------------------------------------------------


def _require_decimal(value: object, label: str) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise KernelValueError(f"{label} must be a finite Decimal")
    return value


@dataclass(frozen=True, slots=True)
class ExcursionPair:
    """24 時間までの最大含み益と最大含み損（価格の差。向きに符号をそろえ、不利を正。§11.1 の S-6）。

    エッジ比（参考の列）の材料。どちらも測った値のまま持ち、比を作るときに 0 未満を 0 にする
    （決定 D46-I6）。
    """

    favorable: Decimal
    adverse: Decimal

    def __post_init__(self) -> None:
        _require_decimal(self.favorable, "ExcursionPair.favorable")
        _require_decimal(self.adverse, "ExcursionPair.adverse")


@dataclass(frozen=True, slots=True)
class ScreeningSignal:
    """合図 1 つの材料（実装 PR 2 が判断履歴と 1 分足から作る。決定 D46-P2・D46-4）。

    - `decision_time` は判断時刻、`side` は向き、`price_r` は価格の R（注文の要求の最初の保護の
      水準と起点の価格の差。決まらなければ `None`）。
    - `atr` は判断時刻に公開済みの 1 時間足の ATR（決まらなければ `None`。その合図は段が
      決まらない）。
    - `moves` は 4 つの時点の値動き（D44 の項目 4 の型。時点の順。`move` は向きに符号をそろえた
      価格の差、`move_r` は価格の R の倍数）。
    - `excursion` は 24 時間までの最大含み益・最大含み損（測れなければ `None`）。
    - `start_spread` は起点の 1 分足の始まりの時刻のマスの提示価格の幅（1 往復の費用の材料。D50
      第8.3節「1 往復の費用（R）も同じ幅で出す」。起点が決まらない合図と、幅を持たずに作った合図は
      `None` で、`screen_trial` に渡した幅を使う）。
    """

    decision_time: UtcTime
    side: OrderSide
    price_r: Decimal | None
    atr: Decimal | None
    moves: tuple[PostEntryMove, ...]
    excursion: ExcursionPair | None
    start_spread: Decimal | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.decision_time, UtcTime):
            raise KernelValueError("ScreeningSignal.decision_time must be a UtcTime")
        if not isinstance(self.side, OrderSide):
            raise KernelValueError("ScreeningSignal.side must be an OrderSide")
        if self.price_r is not None and (
            not isinstance(self.price_r, Decimal)
            or not self.price_r.is_finite()
            or self.price_r <= 0
        ):
            raise KernelValueError("ScreeningSignal.price_r must be a positive Decimal or None")
        if self.atr is not None:
            _require_atr(self.atr, "ScreeningSignal.atr")
        if not isinstance(self.moves, tuple) or not all(
            isinstance(move, PostEntryMove) for move in self.moves
        ):
            raise KernelValueError("ScreeningSignal.moves must be PostEntryMove values")
        if tuple(move.horizon_minutes for move in self.moves) != SCREENING_HORIZON_MINUTES:
            raise KernelValueError("ScreeningSignal.moves は時点ごとに 1 つ、時点の順に持つ")
        for move in self.moves:
            if move.status is not PostEntryStatus.MEASURED:
                continue
            if (self.price_r is None) != (move.move_r is None):
                raise KernelValueError(
                    "ScreeningSignal: a measured move has an R value exactly when price_r is"
                    " decided"
                )
        if self.excursion is not None and not isinstance(self.excursion, ExcursionPair):
            raise KernelValueError("ScreeningSignal.excursion must be an ExcursionPair or None")
        if self.start_spread is not None and (
            not isinstance(self.start_spread, Decimal)
            or not self.start_spread.is_finite()
            or self.start_spread < 0
        ):
            raise KernelValueError(
                "ScreeningSignal.start_spread must be a non-negative Decimal or None"
            )


def merge_close_signals(
    signals: Sequence[ScreeningSignal],
) -> tuple[tuple[ScreeningSignal, ...], int]:
    """近い合図をまとめる（D46 §3.2、§11.1 の S-2。決定 D46-I1）。

    判断時刻の順に見て、同じ向きで、直前に**残した**合図から 24 時間以内（ちょうど 24 時間を含む）の
    合図を外す。向きが違う合図は互いにまとめない。返すのは残した合図（判断時刻の順。同じ時刻は
    買い・売りの順）と、外した件数。
    """
    if not all(isinstance(signal, ScreeningSignal) for signal in signals):
        raise KernelValueError("merge_close_signals requires ScreeningSignal values")
    ordered = sorted(
        signals, key=lambda signal: (signal.decision_time.value, signal.side is OrderSide.SELL)
    )
    last: dict[OrderSide, UtcTime] = {}
    kept: list[ScreeningSignal] = []
    for signal in ordered:
        previous = last.get(signal.side)
        if previous is not None and signal.decision_time - previous <= CLOSE_SIGNAL_WINDOW:
            continue
        last[signal.side] = signal.decision_time
        kept.append(signal)
    return tuple(kept), len(ordered) - len(kept)


# --- ランダムな時刻の値動き（実装 PR 2 が測って渡す）---------------------------------------------


@dataclass(frozen=True, slots=True)
class CandidateMoves:
    """候補の時刻 1 つを、ある向きで入ったとしたときの値動き（実装 PR 2 が測る）。

    - `atr` はその時刻に公開済みの 1 時間足の ATR（0 より大きい）。
    - `moves` は 4 つの時点の値動き（向きに符号をそろえた価格の差。起点は合図と同じ作り方）。
    - `excursion` は 24 時間までの最大含み益・最大含み損。

    **どれも欠けてはならない**（決定 D46-I5）。ランダムの平均は「合図と同じ数のランダムな時刻」で
    作る（D46 §3.4 の 3）ので、引いた候補の一部が測れないまま平均を作ると、並びごとに標本の数が
    変わり、順位の基準の分布が変わる。候補は 4 つの時点がすべて期間の中に入る時刻（決定
    D46-P6）なので、測れないのは 1 分足の記録の欠けなどの異常だけで、そのときは測る側（実装 PR 2）が
    この型を作れずに止まり、事前スクリーニングは「出せない（理由）」になる。
    """

    atr: Decimal
    moves: tuple[Decimal, ...]
    excursion: ExcursionPair

    def __post_init__(self) -> None:
        if _require_atr(self.atr, "CandidateMoves.atr") <= 0:
            raise KernelValueError("CandidateMoves.atr must be greater than 0")
        if (
            not isinstance(self.moves, tuple)
            or len(self.moves) != len(SCREENING_HORIZON_MINUTES)
            or not all(isinstance(move, Decimal) and move.is_finite() for move in self.moves)
        ):
            raise KernelValueError("CandidateMoves.moves has one finite Decimal per horizon")
        if not isinstance(self.excursion, ExcursionPair):
            raise KernelValueError("CandidateMoves.excursion must be an ExcursionPair")


#: 候補の時刻と向きから、その値動きを返す関数（実装 PR 2 が 1 分足から作る）。
CandidateMeasure = Callable[[UtcTime, OrderSide], CandidateMoves]


# --- 試行 1 つの比べ（D46 §3.3・§3.4・§3.6）----------------------------------------------------


class ScreeningTrialStatus(Enum):
    """試行の比べを判定に出せるか（決定 D46-P9）。"""

    #: R の順位が 1 つ以上の時点で出た。
    DECIDABLE = "DECIDABLE"
    #: どの時点も R の件数が下限に届かない（判定できない（件数が少ない））。決定 D46-I7。
    FEW_SIGNALS = "FEW_SIGNALS"


def _optional_decimal(value: object, label: str) -> None:
    if value is not None and not isinstance(value, Decimal):
        raise KernelValueError(f"{label} must be a Decimal or None")


def _optional_share(value: object, label: str) -> None:
    _optional_decimal(value, label)
    if isinstance(value, Decimal) and not 0 <= value <= 1:
        raise KernelValueError(f"{label} must be within [0, 1]")


@dataclass(frozen=True, slots=True)
class HorizonScreening:
    """1 つの時点の比べ（D46 §3.3 の表の値。件数の守り）。

    件数（必ず持つ）: 測れた合図（`measured_count`）、そのうち価格の R が決まる合図（`r_count`）、
    ATR の倍数を出せる合図（`atr_count`。ATR が 0 より大きい）、期間の終わりを越えて測れない合図
    （`past_period_end_count`）、1 分足の記録が無くて測れない合図（`no_record_count`）。

    値（件数の守り）: R の 3 つ（合図の平均・ランダムの平均の中央値・順位）は `r_count`、ATR の
    倍数の 3 つは `atr_count`、有利な向きに動いた割合（合図・ランダム）は `measured_count` が下限
    以上のときだけ持つ。
    """

    horizon_minutes: int
    measured_count: int
    r_count: int
    atr_count: int
    past_period_end_count: int
    no_record_count: int
    signal_mean_r: Decimal | None
    random_median_r: Decimal | None
    rank_r: Decimal | None
    signal_mean_atr: Decimal | None
    random_median_atr: Decimal | None
    rank_atr: Decimal | None
    signal_favorable_share: Decimal | None
    random_favorable_share: Decimal | None

    def __post_init__(self) -> None:
        if self.horizon_minutes not in SCREENING_HORIZON_MINUTES:
            raise KernelValueError("HorizonScreening.horizon_minutes must be one of the horizons")
        for name in (
            "measured_count",
            "r_count",
            "atr_count",
            "past_period_end_count",
            "no_record_count",
        ):
            _require_int(getattr(self, name), f"HorizonScreening.{name}", 0)
        if self.r_count > self.measured_count or self.atr_count > self.measured_count:
            raise KernelValueError("HorizonScreening: the R and ATR counts are within measured")
        for name in ("signal_mean_r", "random_median_r", "signal_mean_atr", "random_median_atr"):
            _optional_decimal(getattr(self, name), f"HorizonScreening.{name}")
        for name in ("rank_r", "rank_atr", "signal_favorable_share", "random_favorable_share"):
            _optional_share(getattr(self, name), f"HorizonScreening.{name}")
        groups = (
            (self.r_count, ("signal_mean_r", "random_median_r", "rank_r")),
            (self.atr_count, ("signal_mean_atr", "random_median_atr", "rank_atr")),
            (self.measured_count, ("signal_favorable_share", "random_favorable_share")),
        )
        for count, names in groups:
            shown = count >= MIN_SCREENING_SIGNALS
            for name in names:
                if (getattr(self, name) is not None) != shown:
                    raise KernelValueError(
                        f"HorizonScreening.{name} is shown exactly when its count reaches"
                        f" {MIN_SCREENING_SIGNALS} (決定 D46-P9)"
                    )

    @property
    def r_values_shown(self) -> bool:
        """R の値（平均・中央値・順位）を出すか（件数の守り）。"""
        return self.r_count >= MIN_SCREENING_SIGNALS


@dataclass(frozen=True, slots=True)
class TrialScreening:
    """試行 1 つの事前スクリーニングの結果（D46 §3.3・§3.6・§9.1）。

    - 件数: 渡された合図（`signal_count`）、近い合図として外した合図（`merged_count`）、ATR が
      決まらず段の無い合図（`atr_undecided_count`）、段の候補が下限に届かず比べから外した合図
      （`thin_stratum_count`）、比べた合図（`compared_count`）。
    - `horizons` は 4 つの時点の比べ（時点の順）。
    - `edge_ratio_signal`・`edge_ratio_random` はエッジ比（参考。判定にも線にも使わない。
      §11.1 の S-6）。`edge_count` はその材料のある合図の件数で、下限以上のときだけ値を持つ。
    - `round_trip_cost_r` は 1 往復の費用（提示価格の幅）を R で表した値の平均（参考。決定
      D46-P3）。合図ごとに「幅 ÷ その合図の価格の R」を作ってから平均する（値動きの R と同じ
      割り方で、R の平均で割る形ではない。決定 D46-I6）。R の決まる比べた合図が下限以上のときだけ
      持つ。
    - `status` は判定に出せるか（決定 D46-P9）。
    - `seed` と `permutation_count` は、この試行の並びを作った乱数の種と並びの数（再現の材料）。
    """

    trial_index: int
    seed: int
    permutation_count: int
    signal_count: int
    merged_count: int
    atr_undecided_count: int
    thin_stratum_count: int
    compared_count: int
    horizons: tuple[HorizonScreening, ...]
    edge_count: int
    edge_ratio_signal: Decimal | None
    edge_ratio_random: Decimal | None
    round_trip_cost_r: Decimal | None
    status: ScreeningTrialStatus

    def __post_init__(self) -> None:
        _require_int(self.trial_index, "TrialScreening.trial_index", 0)
        _require_int(self.permutation_count, "TrialScreening.permutation_count", 1)
        if (
            isinstance(self.seed, bool)
            or not isinstance(self.seed, int)
            or not 0 <= self.seed <= _U64
        ):
            raise KernelValueError("TrialScreening.seed must be an int in [0, 2**64)")
        for name in (
            "signal_count",
            "merged_count",
            "atr_undecided_count",
            "thin_stratum_count",
            "compared_count",
            "edge_count",
        ):
            _require_int(getattr(self, name), f"TrialScreening.{name}", 0)
        if self.signal_count != (
            self.merged_count
            + self.atr_undecided_count
            + self.thin_stratum_count
            + self.compared_count
        ):
            raise KernelValueError("TrialScreening: the counts must add up to signal_count")
        if (
            not isinstance(self.horizons, tuple)
            or tuple(getattr(item, "horizon_minutes", None) for item in self.horizons)
            != SCREENING_HORIZON_MINUTES
            or not all(isinstance(item, HorizonScreening) for item in self.horizons)
        ):
            raise KernelValueError("TrialScreening.horizons は時点ごとに 1 つ、時点の順に持つ")
        if any(
            item.measured_count + item.past_period_end_count + item.no_record_count
            != self.compared_count
            for item in self.horizons
        ):
            raise KernelValueError(
                "TrialScreening: each horizon accounts for every compared signal"
            )
        if self.edge_count > self.compared_count:
            raise KernelValueError("TrialScreening.edge_count must not exceed compared_count")
        _optional_decimal(self.edge_ratio_signal, "TrialScreening.edge_ratio_signal")
        _optional_decimal(self.edge_ratio_random, "TrialScreening.edge_ratio_random")
        if self.edge_count < MIN_SCREENING_SIGNALS and (
            self.edge_ratio_signal is not None or self.edge_ratio_random is not None
        ):
            raise KernelValueError("TrialScreening: the edge ratio is hidden below the guard")
        _optional_decimal(self.round_trip_cost_r, "TrialScreening.round_trip_cost_r")
        if not isinstance(self.status, ScreeningTrialStatus):
            raise KernelValueError("TrialScreening.status must be a ScreeningTrialStatus")
        decidable = any(item.r_values_shown for item in self.horizons)
        if decidable != (self.status is ScreeningTrialStatus.DECIDABLE):
            raise KernelValueError(
                "TrialScreening.status is DECIDABLE exactly when a horizon shows the R rank"
            )


def _mean(total: Decimal, count: int) -> Decimal:
    with localcontext(kernel_context()):
        return total / decimal_from_int(count)


def _median(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    with localcontext(kernel_context()):
        return (ordered[middle - 1] + ordered[middle]) / 2


def _rank(value: Decimal, draws: list[Decimal]) -> Decimal:
    """`value` がランダムの平均の並び `draws` の中で下から何割の位置にあるか（§11.1 の S-5）。

    (`value` より小さい数 ＋ 同じ値の数 ÷ 2) ÷ 並びの数（中間の順位。決定 D46-I5）。
    """
    below = sum(1 for draw in draws if draw < value)
    equal = sum(1 for draw in draws if draw == value)
    with localcontext(kernel_context()):
        return (decimal_from_int(2 * below + equal)) / decimal_from_int(2 * len(draws))


def _share(hits: int, count: int) -> Decimal:
    with localcontext(kernel_context()):
        return decimal_from_int(hits) / decimal_from_int(count)


def _edge_ratio(favorable: Decimal, adverse: Decimal) -> Decimal | None:
    """エッジ比 = 最大含み益の平均 ÷ 最大含み損の平均（ATR の倍数。0 で割るときは `None`）。"""
    if adverse == 0:
        return None
    with localcontext(kernel_context()):
        return favorable / adverse


@dataclass(slots=True)
class _Compared:
    """比べる合図 1 つ（計算の中だけで使う）。"""

    signal: ScreeningSignal
    times: tuple[UtcTime, ...]
    stratum: Stratum


def _round_trip_spread(signal: ScreeningSignal, spread: PriceOffset | None) -> Decimal:
    """1 往復の費用の幅（合図の起点の足の幅。持たなければ固定の幅。D50 第8.3節）。"""
    if signal.start_spread is not None:
        return signal.start_spread
    if spread is None:
        raise KernelValueError(
            f"the signal at {signal.decision_time} has no start spread and no fixed spread was"
            " given; the round-trip cost cannot be made (D50 §8.3)"
        )
    return spread.value


def screen_trial(
    *,
    trial_index: int,
    seed: int,
    signals: Sequence[ScreeningSignal],
    pool: CandidatePool,
    measure: CandidateMeasure,
    spread: PriceOffset | None,
    permutation_count: int = PERMUTATION_COUNT,
) -> TrialScreening:
    """試行 1 つの合図を、同じ段のランダムな時刻と比べる（D46 §3.3・§3.4・§3.6）。

    1. 近い合図をまとめる（`merge_close_signals`）。
    2. 合図の段（時間帯 × ATR の段。境は候補と同じ）を決める。ATR の無い合図と、段の候補が
       `MIN_STRATUM_CANDIDATES` に届かない合図は比べから外して件数を出す。
    3. 1 回の並びで、比べる合図 1 つにつき同じ段の候補から 1 つ（重複を許して）引き、合図と同じ
       向きで入ったとしたときの値動きを `measure` で測る。R は元の合図の価格の R を引き継ぐ。
       時点ごとに、その時点で測れた合図についてランダムの平均を作る。これを `permutation_count`
       回繰り返す。引く順は比べる合図の判断時刻の順で、種が同じなら同じ結果になる。
    4. 時点ごとに、合図の平均・ランダムの平均の中央値・順位、有利な向きの割合を出す（件数の守り）。

    合図の判断時刻が事前スクリーニングの期間の外なら、何も計算せずに `MinuteWindowViolation`。
    `measure` は候補の時刻（期間の中で、24 時間後も期間の中）だけで呼ぶ。

    1 往復の費用（R）の幅は、合図が起点の足の幅（`ScreeningSignal.start_spread`。幅の表を使う run
    では起点の足の時刻のマスの幅。D50 第8.3節）を持てばそれ、持たなければ `spread`（固定の幅）。
    どちらも無い合図があれば構造エラー（幅を作らない）。
    """
    _require_int(trial_index, "screen_trial.trial_index", 0)
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= _U64:
        raise KernelValueError("screen_trial.seed must be an int in [0, 2**64)")
    _require_int(permutation_count, "screen_trial.permutation_count", 1)
    if not isinstance(pool, CandidatePool):
        raise KernelValueError("screen_trial requires a CandidatePool")
    if spread is not None and (not isinstance(spread, PriceOffset) or spread.value < 0):
        raise KernelValueError("screen_trial requires a PriceOffset spread >= 0 or None")
    signals = tuple(signals)
    for signal in signals:
        if not isinstance(signal, ScreeningSignal):
            raise KernelValueError("screen_trial requires ScreeningSignal values")
        if not pool.period.contains(signal.decision_time):
            raise MinuteWindowViolation(
                f"the signal at {signal.decision_time} is outside the screening period"
                f" {pool.period}; nothing was computed (D46 §3.8)"
            )
    kept, merged = merge_close_signals(signals)

    compared: list[_Compared] = []
    atr_undecided = 0
    thin = 0
    for signal in kept:
        if signal.atr is None:
            atr_undecided += 1
            continue
        stratum = stratum_of(signal.decision_time, signal.atr, pool.bounds)
        times = pool.times(stratum)
        if len(times) < MIN_STRATUM_CANDIDATES:
            thin += 1
            continue
        compared.append(_Compared(signal=signal, times=times, stratum=stratum))

    horizon_count = len(SCREENING_HORIZON_MINUTES)
    zero = decimal_from_int(0)
    # 合図の側の値（時点ごと）。
    measured = [
        [item for item in compared if item.signal.moves[h].status is PostEntryStatus.MEASURED]
        for h in range(horizon_count)
    ]
    with localcontext(kernel_context()):
        signal_r: list[list[Decimal]] = []
        signal_atr: list[list[Decimal]] = []
        signal_favorable: list[int] = []
        for h in range(horizon_count):
            in_r: list[Decimal] = []
            in_atr: list[Decimal] = []
            favorable = 0
            for item in measured[h]:
                move = item.signal.moves[h]
                if move.move is None:  # pragma: no cover - MEASURED は move を持つ（型の不変条件）
                    raise KernelValueError("a measured move has its price value")
                if move.move_r is not None:
                    in_r.append(move.move_r)
                atr = item.signal.atr
                if atr is not None and atr > 0:
                    in_atr.append(move.move / atr)
                if move.move > 0:
                    favorable += 1
            signal_r.append(in_r)
            signal_atr.append(in_atr)
            signal_favorable.append(favorable)
        edge_items = [
            item
            for item in compared
            if item.signal.excursion is not None
            and item.signal.atr is not None
            and item.signal.atr > 0
        ]
        signal_edge_favorable = zero
        signal_edge_adverse = zero
        for item in edge_items:
            excursion = item.signal.excursion
            atr = item.signal.atr
            if excursion is None or atr is None:  # pragma: no cover - 上の絞り込みで除いた
                continue
            signal_edge_favorable += max(excursion.favorable, zero) / atr
            signal_edge_adverse += max(excursion.adverse, zero) / atr
        cost_r = [
            _round_trip_spread(item.signal, spread) / item.signal.price_r
            for item in compared
            if item.signal.price_r is not None
        ]

    show_r = [len(signal_r[h]) >= MIN_SCREENING_SIGNALS for h in range(horizon_count)]
    show_atr = [len(signal_atr[h]) >= MIN_SCREENING_SIGNALS for h in range(horizon_count)]
    show_counts = [len(measured[h]) >= MIN_SCREENING_SIGNALS for h in range(horizon_count)]
    show_edge = len(edge_items) >= MIN_SCREENING_SIGNALS
    needs_draws = any(show_r) or any(show_atr) or any(show_counts) or show_edge

    random_r: list[list[Decimal]] = [[] for _ in range(horizon_count)]
    random_atr: list[list[Decimal]] = [[] for _ in range(horizon_count)]
    random_favorable = [0] * horizon_count
    random_measured = [0] * horizon_count
    random_edge_favorable = zero
    random_edge_adverse = zero
    if needs_draws:
        cache: dict[tuple[Stratum, OrderSide], dict[int, CandidateMoves]] = {}
        draws = DrawSequence(seed)
        members = [
            tuple(
                item.signal.moves[h].status is PostEntryStatus.MEASURED
                for h in range(horizon_count)
            )
            for item in compared
        ]
        with localcontext(kernel_context()):
            for _ in range(permutation_count):
                sum_r = [zero] * horizon_count
                n_r = [0] * horizon_count
                sum_atr = [zero] * horizon_count
                n_atr = [0] * horizon_count
                for item, member in zip(compared, members, strict=True):
                    index = draws.below(len(item.times))
                    found = cache.setdefault((item.stratum, item.signal.side), {})
                    moves = found.get(index)
                    if moves is None:
                        moves = measure(item.times[index], item.signal.side)
                        if not isinstance(moves, CandidateMoves):
                            raise KernelValueError(
                                "the candidate measure must return CandidateMoves"
                            )
                        found[index] = moves
                    price_r = item.signal.price_r
                    for h in range(horizon_count):
                        if not member[h]:
                            continue
                        drawn = moves.moves[h]
                        random_measured[h] += 1
                        if drawn > 0:
                            random_favorable[h] += 1
                        if price_r is not None:
                            sum_r[h] += drawn / price_r
                            n_r[h] += 1
                        if item.signal.atr is not None and item.signal.atr > 0:
                            sum_atr[h] += drawn / moves.atr
                            n_atr[h] += 1
                    if (
                        show_edge
                        and item.signal.excursion is not None
                        and item.signal.atr is not None
                        and item.signal.atr > 0
                    ):
                        random_edge_favorable += max(moves.excursion.favorable, zero) / moves.atr
                        random_edge_adverse += max(moves.excursion.adverse, zero) / moves.atr
                for h in range(horizon_count):
                    if n_r[h]:
                        random_r[h].append(sum_r[h] / decimal_from_int(n_r[h]))
                    if n_atr[h]:
                        random_atr[h].append(sum_atr[h] / decimal_from_int(n_atr[h]))

    for h in range(horizon_count):
        # 並びごとのランダムの平均は、合図と同じ数のランダムな時刻で作る（D46 §3.4 の 3）。候補の
        # 値動きは型で欠けを許さない（`CandidateMoves`）ので、ここは数え違いの守りだけ。
        expected = permutation_count if needs_draws else 0
        if (
            random_measured[h] != expected * len(measured[h])
            or len(random_r[h]) != (expected if signal_r[h] else 0)
            or len(random_atr[h]) != (expected if signal_atr[h] else 0)
        ):
            raise KernelValueError(
                f"the random sample at {SCREENING_HORIZON_MINUTES[h]} minutes does not match the"
                " signals; every permutation uses as many random times as signals (D46 §3.4)"
            )

    horizons: list[HorizonScreening] = []
    for h, minutes in enumerate(SCREENING_HORIZON_MINUTES):
        statuses = [item.signal.moves[h].status for item in compared]
        mean_r = _mean(_sum(signal_r[h]), len(signal_r[h])) if show_r[h] else None
        mean_atr = _mean(_sum(signal_atr[h]), len(signal_atr[h])) if show_atr[h] else None
        horizons.append(
            HorizonScreening(
                horizon_minutes=minutes,
                measured_count=len(measured[h]),
                r_count=len(signal_r[h]),
                atr_count=len(signal_atr[h]),
                past_period_end_count=sum(
                    1 for status in statuses if status is PostEntryStatus.PAST_RUN_END
                ),
                no_record_count=sum(
                    1 for status in statuses if status is PostEntryStatus.NO_RECORD
                ),
                signal_mean_r=mean_r,
                random_median_r=_median(random_r[h]) if show_r[h] else None,
                rank_r=_rank(mean_r, random_r[h]) if mean_r is not None else None,
                signal_mean_atr=mean_atr,
                random_median_atr=_median(random_atr[h]) if show_atr[h] else None,
                rank_atr=_rank(mean_atr, random_atr[h]) if mean_atr is not None else None,
                signal_favorable_share=_share(signal_favorable[h], len(measured[h]))
                if show_counts[h]
                else None,
                random_favorable_share=_share(random_favorable[h], random_measured[h])
                if show_counts[h]
                else None,
            )
        )
    decidable = any(item.r_values_shown for item in horizons)
    return TrialScreening(
        trial_index=trial_index,
        seed=seed,
        permutation_count=permutation_count,
        signal_count=len(signals),
        merged_count=merged,
        atr_undecided_count=atr_undecided,
        thin_stratum_count=thin,
        compared_count=len(compared),
        horizons=tuple(horizons),
        edge_count=len(edge_items),
        edge_ratio_signal=_edge_ratio(signal_edge_favorable, signal_edge_adverse)
        if show_edge
        else None,
        edge_ratio_random=_edge_ratio(random_edge_favorable, random_edge_adverse)
        if show_edge
        else None,
        round_trip_cost_r=_mean(_sum(cost_r), len(cost_r))
        if len(cost_r) >= MIN_SCREENING_SIGNALS
        else None,
        status=ScreeningTrialStatus.DECIDABLE if decidable else ScreeningTrialStatus.FEW_SIGNALS,
    )


def _sum(values: list[Decimal]) -> Decimal:
    with localcontext(kernel_context()):
        total = decimal_from_int(0)
        for value in values:
            total += value
        return total


# --- 事前スクリーニングの扱いと分類（決定 D46-1、D46 §5.2・§5.3）----------------------------------


class ScreeningMode(Enum):
    """事前スクリーニングの扱い（決定 D46-1。今は表示だけ。値は設定 `configs/runner/screening.yaml`
    から読む。設定の読み込みは実装 PR 4）。
    """

    #: 表示だけ（落とさない。線を持たない）。
    DISPLAY_ONLY = "DISPLAY_ONLY"
    #: 線で落とす（線を入れる PR の後）。
    DROP = "DROP"
    #: 線に当たった案を止めて人間に問う（D46-1 (c)）。
    ASK = "ASK"


@dataclass(frozen=True, slots=True)
class ScreeningLine:
    """落とす線（R の順位の境。本書は値を置かない。人間が測定の後に決める。D46 §5.2）。"""

    rank_threshold: Decimal

    def __post_init__(self) -> None:
        value = self.rank_threshold
        if not isinstance(value, Decimal) or not value.is_finite() or not 0 < value < 1:
            raise KernelValueError("ScreeningLine.rank_threshold must be a Decimal in (0, 1)")


class ScreeningVerdict(Enum):
    """カードの事前スクリーニングの分類（D46 §5.3、§9.1）。"""

    #: 表示だけ（線がまだ無い）。
    DISPLAY_ONLY = "DISPLAY_ONLY"
    #: 通す（どれかの試行が判定でき、線に当たらない）。
    PASS = "PASS"
    #: 判定できない（全試行が件数不足か、件数不足と線に当たる試行の組み合わせ）。
    UNDECIDABLE = "UNDECIDABLE"
    #: 落とす（全試行が線に当たる）。
    DROP = "DROP"


def trial_line_hit(trial: TrialScreening, line: ScreeningLine) -> bool | None:
    """試行が線に当たるか（D46 §5.2。決定 D46-I8）。

    判定できない試行は `None`。判定できる試行は、R の順位が出た全時点で順位が線以下のとき当たる
    （どれか 1 つの時点で線より上なら当たらない）。
    """
    if not isinstance(trial, TrialScreening) or not isinstance(line, ScreeningLine):
        raise KernelValueError("trial_line_hit requires a TrialScreening and a ScreeningLine")
    if trial.status is not ScreeningTrialStatus.DECIDABLE:
        return None
    ranks = [item.rank_r for item in trial.horizons if item.rank_r is not None]
    return all(rank <= line.rank_threshold for rank in ranks)


def classify_screening(
    trials: Sequence[TrialScreening], mode: ScreeningMode, line: ScreeningLine | None
) -> ScreeningVerdict:
    """カードの分類（D46 §5.2・§5.3、決定 D46-9）。

    表示だけのときは線を持たず、分類は「表示だけ」。線があるときは、全試行が線に当たれば「落とす」、
    どれかの試行が判定でき線に当たらなければ「通す」、それ以外（判定できない試行があり、残りは線に
    当たる）は「判定できない」。
    """
    trials = tuple(trials)
    if not trials or not all(isinstance(trial, TrialScreening) for trial in trials):
        raise KernelValueError("classify_screening requires one or more TrialScreening values")
    if not isinstance(mode, ScreeningMode):
        raise KernelValueError("classify_screening requires a ScreeningMode")
    if mode is ScreeningMode.DISPLAY_ONLY:
        if line is not None:
            raise KernelValueError("the display-only screening has no line (決定 D46-1)")
        return ScreeningVerdict.DISPLAY_ONLY
    if not isinstance(line, ScreeningLine):
        raise KernelValueError(f"the {mode.value} screening requires a ScreeningLine")
    hits = [trial_line_hit(trial, line) for trial in trials]
    if any(hit is False for hit in hits):
        return ScreeningVerdict.PASS
    if all(hit is True for hit in hits):
        return ScreeningVerdict.DROP
    return ScreeningVerdict.UNDECIDABLE


@dataclass(frozen=True, slots=True)
class ScreeningResult:
    """カード 1 枚の事前スクリーニングの結果（成果物 `screening.json` の中身の核。D46 §9.1）。

    事前スクリーニングの版・期間・段の境・並びの回数・扱いの形・線・試行ごとの結果（試行の番号の
    昇順で重ならない）・試行ごとの線に当たったか（表示だけなら全部 `None`）・分類を持つ。分類と線に
    当たったかは、試行の結果から作り直したものと一致する。合図ごとの値は持たない（件数と表だけ。
    決定 D46-I10）。
    """

    screening_version: int
    period: Interval
    tier_bounds: TierBounds
    permutation_count: int
    mode: ScreeningMode
    line: ScreeningLine | None
    trials: tuple[TrialScreening, ...]
    line_hits: tuple[bool | None, ...]
    verdict: ScreeningVerdict

    def __post_init__(self) -> None:
        _require_int(self.screening_version, "ScreeningResult.screening_version", 1)
        if not isinstance(self.period, Interval) or not isinstance(self.tier_bounds, TierBounds):
            raise KernelValueError("ScreeningResult requires a period and TierBounds")
        _require_int(self.permutation_count, "ScreeningResult.permutation_count", 1)
        if not isinstance(self.trials, tuple) or not all(
            isinstance(trial, TrialScreening) for trial in self.trials
        ):
            raise KernelValueError("ScreeningResult.trials must be TrialScreening values")
        if any(trial.permutation_count != self.permutation_count for trial in self.trials):
            raise KernelValueError("ScreeningResult: every trial uses the same permutation count")
        indexes = [trial.trial_index for trial in self.trials]
        if indexes != sorted(set(indexes)):
            raise KernelValueError("ScreeningResult.trials は試行の番号の昇順で重ならない")
        expected = classify_screening(self.trials, self.mode, self.line)
        if self.verdict is not expected:
            raise KernelValueError("ScreeningResult.verdict must match the trials and the line")
        line = self.line
        hits = tuple(None if line is None else trial_line_hit(trial, line) for trial in self.trials)
        if self.line_hits != hits:
            raise KernelValueError("ScreeningResult.line_hits must match the trials and the line")


def build_screening(
    *,
    screening_version: int,
    pool: CandidatePool,
    permutation_count: int,
    mode: ScreeningMode,
    line: ScreeningLine | None,
    trials: Sequence[TrialScreening],
) -> ScreeningResult:
    """試行ごとの結果から、カードの事前スクリーニングの結果を組む
    （分類と線に当たったかを付ける）。"""
    if not isinstance(pool, CandidatePool):
        raise KernelValueError("build_screening requires a CandidatePool")
    ordered = tuple(sorted(trials, key=lambda trial: trial.trial_index))
    for trial in ordered:
        if not isinstance(trial, TrialScreening):
            raise KernelValueError("build_screening requires TrialScreening values")
    return ScreeningResult(
        screening_version=screening_version,
        period=pool.period,
        tier_bounds=pool.bounds,
        permutation_count=permutation_count,
        mode=mode,
        line=line,
        trials=ordered,
        line_hits=tuple(None if line is None else trial_line_hit(trial, line) for trial in ordered),
        verdict=classify_screening(ordered, mode, line),
    )
