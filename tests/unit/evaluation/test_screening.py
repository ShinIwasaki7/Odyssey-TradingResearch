"""安い事前スクリーニングの計算の核（D46 実装 PR 1。§3.3・§3.4・§3.6・§3.8・§5.2・§5.3 のテスト）。

人工の合図と人工の値動きだけを使い、値を手計算と照合する。値はすべて架空で、本物の結果ではない。
日付は時間帯を決めるためのラベルで、2024 年以降の日付は「研究期間の外を読まない」守りのテストに
だけ使う（値は作らない）。

- 乱数の種（決定 D46-P8）と乱数の列（SplitMix64 の公開の参照値）。
- そろえる段（決定 D46-5・D46-P5）: ATR の 3 等分の境、境ちょうどの値、時間帯の区分（D44 の関数）。
- 候補（決定 D46-P6）と起点の価格（S-3）、近い合図のまとめ（S-2）。
- 並び・順位（S-5）・件数の守り（決定 D46-P9。29 件と 30 件の境目）・段の候補が足りないとき（S-4）・
  エッジ比（S-6）・1 往復の費用。
- 同じ種で同じ結果（再現）、種を変えたときの順位のぶれ（決定 D46-P7 の約束。S-15）。
- 先読みを持ち込まないこと（D46 §3.8）: 期間の外の候補・合図・研究期間の外に届く期間は構造エラー、
  値動きを測る関数は候補の時刻だけで呼ばれる。
- 分類（決定 D46-1、§5.2・§5.3）と成果物の型の不変条件。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import fields, replace
from datetime import timedelta
from decimal import Decimal
from typing import Final

import pytest

from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.backtest.domain.policies import FixedSpread
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price, PriceOffset, decimal_from_int, decimal_from_str
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.domain.screening import (
    MIN_SCREENING_SIGNALS,
    MIN_STRATUM_CANDIDATES,
    PERMUTATION_COUNT,
    SCREENING_HORIZON_MINUTES,
    CandidateMoves,
    CandidatePool,
    DrawSequence,
    ExcursionPair,
    HorizonScreening,
    ScreeningLine,
    ScreeningMode,
    ScreeningResult,
    ScreeningSignal,
    ScreeningTrialStatus,
    ScreeningVerdict,
    Stratum,
    TierBounds,
    TrialScreening,
    VolatilityTier,
    build_screening,
    candidate_pool,
    classify_screening,
    is_candidate_start,
    merge_close_signals,
    screen_trial,
    screening_seed,
    start_price,
    stratum_of,
    trial_line_hit,
    volatility_tier,
    volatility_tier_bounds,
)
from odyssey_fx.evaluation.domain.trade_excursions import (
    MIN_EXCURSION_TRADES,
    POST_ENTRY_HORIZON_MINUTES,
    MinuteWindowViolation,
    PostEntryMove,
    PostEntryStatus,
)
from odyssey_fx.evaluation.domain.trade_segments import TradingSession
from odyssey_fx.marketdata.domain.bar import Bar, Provenance, ProvenanceKind
from tests.fixtures.synthetic import market


def _d(text: str) -> Decimal:
    return decimal_from_str(text)


def _t(text: str) -> UtcTime:
    return UtcTime.parse(text)


#: 人工の事前スクリーニングの期間（8 週。日付は時間帯を決めるラベル）。
PERIOD: Final = Interval(_t("2019-01-07T00:00:00Z"), _t("2019-03-04T00:00:00Z"))
#: 人工の ATR（全候補で同じ。境は lower = upper = この値で、全部が低い段に入る）。
ATR: Final = _d("0.1")
PRICE_R: Final = _d("0.2")
SPREAD: Final = PriceOffset(_d("0.003"))
_MINUTE_SERIES: Final = market.series(timeframe_id="1m")


def _candidate_times(step_minutes: int = 30) -> list[UtcTime]:
    """期間の中の平日の候補の時刻（24 時間後も期間の中）。"""
    found: list[UtcTime] = []
    moment = PERIOD.start
    while moment + timedelta(hours=24) <= PERIOD.end:
        if moment.value.weekday() < 5:
            found.append(moment)
        moment = moment + timedelta(minutes=step_minutes)
    return found


def _pool(atr_of: Callable[[UtcTime], Decimal] = lambda _: ATR) -> CandidatePool:
    return candidate_pool(PERIOD, [(moment, atr_of(moment)) for moment in _candidate_times()])


def _moves(
    values: tuple[str | None, ...] = ("0.02", "0.02", "0.02", "0.02"),
    *,
    price_r: Decimal | None = PRICE_R,
    status: PostEntryStatus = PostEntryStatus.PAST_RUN_END,
) -> tuple[PostEntryMove, ...]:
    """合図の 4 つの時点の値動き（`None` の時点は `status` で測れない）。"""
    found: list[PostEntryMove] = []
    for minutes, value in zip(POST_ENTRY_HORIZON_MINUTES, values, strict=True):
        if value is None:
            found.append(
                PostEntryMove(
                    horizon_minutes=minutes, status=status, move=None, move_pips=None, move_r=None
                )
            )
            continue
        move = _d(value)
        found.append(
            PostEntryMove(
                horizon_minutes=minutes,
                status=PostEntryStatus.MEASURED,
                move=move,
                move_pips=move * 100,
                move_r=None if price_r is None else move / price_r,
            )
        )
    return tuple(found)


def _signal(
    moment: UtcTime,
    side: OrderSide = OrderSide.BUY,
    *,
    values: tuple[str | None, ...] = ("0.02", "0.02", "0.02", "0.02"),
    price_r: Decimal | None = PRICE_R,
    atr: Decimal | None = ATR,
    excursion: ExcursionPair | None = None,
    status: PostEntryStatus = PostEntryStatus.PAST_RUN_END,
) -> ScreeningSignal:
    return ScreeningSignal(
        decision_time=moment,
        side=side,
        price_r=price_r,
        atr=atr,
        moves=_moves(values, price_r=price_r, status=status),
        excursion=excursion,
    )


def _tokyo_signals(count: int, **kwargs: object) -> list[ScreeningSignal]:
    """東京の時間帯（02:00 UTC = 11:00 東京）の平日の合図。向きを交互にし、まとめられない。"""
    found: list[ScreeningSignal] = []
    day = PERIOD.start + timedelta(hours=2)
    while len(found) < count:
        if day.value.weekday() < 5:
            side = OrderSide.BUY if len(found) % 2 == 0 else OrderSide.SELL
            found.append(_signal(day, side, **kwargs))  # type: ignore[arg-type]
        day = day + timedelta(days=1)
    return found


#: 人工の候補の最大含み益・最大含み損（エッジ比を見ないテストの既定）。
CANDIDATE_EXCURSION: Final = ExcursionPair(_d("0.1"), _d("0.2"))


def _constant_measure(
    value: str = "0.01", excursion: ExcursionPair = CANDIDATE_EXCURSION
) -> Callable[[UtcTime, OrderSide], CandidateMoves]:
    def measure(moment: UtcTime, side: OrderSide) -> CandidateMoves:
        return CandidateMoves(atr=ATR, moves=(_d(value),) * 4, excursion=excursion)

    return measure


def _screen(
    signals: list[ScreeningSignal],
    *,
    measure: Callable[[UtcTime, OrderSide], CandidateMoves] | None = None,
    pool: CandidatePool | None = None,
    seed: int = 7,
    permutation_count: int = 50,
    trial_index: int = 0,
) -> TrialScreening:
    return screen_trial(
        trial_index=trial_index,
        seed=seed,
        signals=signals,
        pool=pool if pool is not None else _pool(),
        measure=measure if measure is not None else _constant_measure(),
        spread=SPREAD,
        permutation_count=permutation_count,
    )


# --- 乱数の種と列 ------------------------------------------------------------------------------


def test_the_draw_sequence_matches_the_published_splitmix64_values() -> None:
    # SplitMix64 の公開の参照値（種 0 と種 1234567 の最初の値）。
    draws = DrawSequence(0)
    assert [draws.next_u64() for _ in range(3)] == [
        0xE220A8397B1DCDAF,
        0x6E789E6AA1B965F4,
        0x06C45D188009454F,
    ]
    assert DrawSequence(1234567).next_u64() == 6457827717110365317


def test_below_stays_in_range_and_repeats_for_the_same_seed() -> None:
    first = DrawSequence(99)
    second = DrawSequence(99)
    values = [first.below(7) for _ in range(500)]
    assert values == [second.below(7) for _ in range(500)]
    assert set(values) == set(range(7))
    assert all(DrawSequence(5).below(1) == 0 for _ in range(3))
    for bad in (0, -1, True):
        with pytest.raises(KernelValueError):
            DrawSequence(1).below(bad)
    for seed in (-1, 1 << 64, True):
        with pytest.raises(KernelValueError):
            DrawSequence(seed)


def test_the_seed_comes_from_the_card_experiment_trial_and_version() -> None:
    base = {"card_id": "C-1", "experiment_id": "E-1", "trial_index": 0, "screening_version": 1}
    seed = screening_seed(**base)  # type: ignore[arg-type]
    assert seed == screening_seed(**base)  # type: ignore[arg-type]
    assert 0 <= seed < 1 << 64
    for name, other in (
        ("card_id", "C-2"),
        ("experiment_id", "E-2"),
        ("trial_index", 1),
        ("screening_version", 2),
    ):
        assert screening_seed(**{**base, name: other}) != seed  # type: ignore[arg-type]
    for name, bad in (("card_id", ""), ("trial_index", -1), ("screening_version", 0)):
        with pytest.raises(KernelValueError):
            screening_seed(**{**base, name: bad})  # type: ignore[arg-type]


# --- そろえる段 --------------------------------------------------------------------------------


def test_the_tier_bounds_are_the_nearest_rank_thirds() -> None:
    nine = [decimal_from_int(value) for value in (9, 1, 8, 2, 7, 3, 6, 4, 5)]
    assert volatility_tier_bounds(nine) == TierBounds(lower=_d("3"), upper=_d("6"))
    ten = [decimal_from_int(value) for value in range(1, 11)]
    # ceil(10/3) = 4 番目と ceil(20/3) = 7 番目。
    assert volatility_tier_bounds(ten) == TierBounds(lower=_d("4"), upper=_d("7"))
    with pytest.raises(KernelValueError):
        volatility_tier_bounds([_d("1"), _d("2")])
    with pytest.raises(KernelValueError):
        volatility_tier_bounds([_d("1"), _d("2"), _d("-1")])


def test_a_value_on_a_bound_goes_to_the_lower_tier() -> None:
    bounds = TierBounds(lower=_d("3"), upper=_d("6"))
    assert volatility_tier(_d("3"), bounds) is VolatilityTier.LOW
    assert volatility_tier(_d("3.0001"), bounds) is VolatilityTier.MIDDLE
    assert volatility_tier(_d("6"), bounds) is VolatilityTier.MIDDLE
    assert volatility_tier(_d("6.0001"), bounds) is VolatilityTier.HIGH
    with pytest.raises(KernelValueError):
        TierBounds(lower=_d("2"), upper=_d("1"))


def test_the_stratum_uses_the_d44_session_function() -> None:
    bounds = TierBounds(lower=_d("3"), upper=_d("6"))
    # 02:00 UTC = 11:00 東京（冬）。14:00 UTC = ロンドン 14:00・ニューヨーク 9:00 の重なり。
    assert stratum_of(_t("2019-01-08T02:00:00Z"), _d("1"), bounds) == Stratum(
        TradingSession.TOKYO, VolatilityTier.LOW
    )
    assert stratum_of(_t("2019-01-08T14:00:00Z"), _d("7"), bounds) == Stratum(
        TradingSession.LONDON_NEW_YORK, VolatilityTier.HIGH
    )


# --- 候補・起点の価格・近い合図 ----------------------------------------------------------------


def test_a_candidate_needs_all_four_horizons_inside_the_period() -> None:
    last = PERIOD.end - timedelta(hours=24)
    assert is_candidate_start(PERIOD.start, PERIOD)
    assert is_candidate_start(last, PERIOD)  # 24 時間後が期間の終わりとちょうど同じなら測る
    assert not is_candidate_start(last + timedelta(minutes=1), PERIOD)
    assert not is_candidate_start(PERIOD.start - timedelta(minutes=1), PERIOD)


def test_the_pool_groups_the_candidates_by_stratum() -> None:
    times = _candidate_times()
    pool = _pool()
    assert pool.candidate_count == len(times)
    assert pool.bounds == TierBounds(lower=ATR, upper=ATR)
    assert {stratum.tier for stratum in pool.strata} == {VolatilityTier.LOW}
    tokyo = pool.times(Stratum(TradingSession.TOKYO, VolatilityTier.LOW))
    assert tokyo and all(0 <= moment.value.hour < 6 for moment in tokyo)
    assert list(tokyo) == sorted(tokyo)
    assert pool.times(Stratum(TradingSession.TOKYO, VolatilityTier.HIGH)) == ()
    with pytest.raises(KernelValueError):
        candidate_pool(PERIOD, [(times[1], ATR), (times[0], ATR), (times[2], ATR)])


def test_the_pool_keeps_its_own_read_only_copy_of_the_strata() -> None:
    tokyo = Stratum(TradingSession.TOKYO, VolatilityTier.LOW)
    times = tuple(moment for moment in _candidate_times() if 0 <= moment.value.hour < 6)[:30]
    source = {tokyo: times}
    pool = CandidatePool(
        period=PERIOD, bounds=TierBounds(ATR, ATR), strata=source, candidate_count=30
    )
    source.clear()
    assert pool.times(tokyo) == times and pool.candidate_count == 30
    with pytest.raises(TypeError):
        pool.strata[tokyo] = ()  # type: ignore[index]
    assert not hasattr(pool.strata, "clear")


def test_a_directly_built_pool_refuses_times_outside_the_period() -> None:
    tokyo = Stratum(TradingSession.TOKYO, VolatilityTier.LOW)
    late = PERIOD.end - timedelta(hours=23)
    with pytest.raises(MinuteWindowViolation):
        CandidatePool(
            period=PERIOD, bounds=TierBounds(ATR, ATR), strata={tokyo: (late,)}, candidate_count=1
        )
    beyond = Interval(_t("2023-12-01T00:00:00Z"), _t("2024-01-05T00:00:00Z"))
    with pytest.raises(MinuteWindowViolation):
        CandidatePool(period=beyond, bounds=TierBounds(ATR, ATR), strata={}, candidate_count=0)
    first = PERIOD.start
    with pytest.raises(KernelValueError):
        CandidatePool(
            period=PERIOD,
            bounds=TierBounds(ATR, ATR),
            strata={tokyo: (first + timedelta(minutes=1), first)},
            candidate_count=2,
        )


def _bar(start: str, open_bid: str) -> Bar:
    begin = _t(start)
    interval = Interval(start=begin, end=begin + timedelta(minutes=1))
    price = Price(_d(open_bid))
    return Bar(
        series=_MINUTE_SERIES,
        interval=interval,
        open=price,
        high=price,
        low=price,
        close=price,
        volume=decimal_from_int(0),
        available_at=interval.end,
        provenance=Provenance(kind=ProvenanceKind.HISTDATA, source_ref="test"),
    )


def test_the_start_price_is_the_first_minute_open_after_the_decision() -> None:
    spread = FixedSpread(offset=SPREAD)
    bars = (
        _bar("2019-01-08T09:59:00Z", "150.00"),
        _bar("2019-01-08T10:00:00Z", "150.10"),
        _bar("2019-01-08T10:01:00Z", "150.20"),
    )
    decision = _t("2019-01-08T10:00:00Z")
    # 判断時刻ちょうどに始まる足を使う。買いは bid ＋ 固定の幅、売りは bid。
    buy = start_price(side=OrderSide.BUY, decision_time=decision, bars=bars, spread_model=spread)
    sell = start_price(side=OrderSide.SELL, decision_time=decision, bars=bars, spread_model=spread)
    assert buy == Price(_d("150.103"))
    assert sell == Price(_d("150.10"))
    # 判断時刻が分の途中なら次の足。記録の無い分は飛ばす。
    later = start_price(
        side=OrderSide.SELL,
        decision_time=_t("2019-01-08T10:00:30Z"),
        bars=(bars[0], bars[2]),
        spread_model=spread,
    )
    assert later == Price(_d("150.20"))


def test_the_start_price_is_undecided_without_a_bar_within_the_first_horizon() -> None:
    spread = FixedSpread(offset=SPREAD)
    decision = _t("2019-01-08T10:00:00Z")
    near = (_bar("2019-01-08T10:14:00Z", "150.00"),)
    far = (_bar("2019-01-08T10:15:00Z", "150.00"),)
    assert start_price(
        side=OrderSide.BUY, decision_time=decision, bars=near, spread_model=spread
    ) == Price(_d("150.003"))
    assert (
        start_price(side=OrderSide.BUY, decision_time=decision, bars=far, spread_model=spread)
        is None
    )
    assert (
        start_price(side=OrderSide.BUY, decision_time=decision, bars=(), spread_model=spread)
        is None
    )


def test_close_signals_of_the_same_side_are_merged_within_24_hours() -> None:
    start = _t("2019-01-08T02:00:00Z")
    signals = [
        _signal(start),
        _signal(start + timedelta(hours=20)),  # 残した合図から 20 時間 → まとめる
        _signal(start + timedelta(hours=24)),  # ちょうど 24 時間 → まとめる
        _signal(start + timedelta(hours=30), OrderSide.SELL),  # 向きが違う → 残す
        _signal(start + timedelta(hours=40)),  # 残した合図（start）から 40 時間 → 残す
        _signal(start + timedelta(hours=40, minutes=1)),  # 直前に残した合図から 1 分 → まとめる
    ]
    kept, merged = merge_close_signals(list(reversed(signals)))
    assert merged == 3
    assert [signal.decision_time for signal in kept] == [
        start,
        start + timedelta(hours=30),
        start + timedelta(hours=40),
    ]


# --- 並び・順位・件数の守り --------------------------------------------------------------------


def test_the_rank_against_constant_random_moves_is_zero_half_or_one() -> None:
    # ランダムな時刻の値動きは全部 0.01（R = 0.05）。合図は 0.02（R = 0.1）・0.01・0.005。
    signals = _tokyo_signals(30)
    above = _screen(signals)
    assert above.status is ScreeningTrialStatus.DECIDABLE
    row = above.horizons[0]
    assert row.signal_mean_r == _d("0.1")
    assert row.random_median_r == _d("0.05")
    assert row.rank_r == _d("1")
    level = _screen(_tokyo_signals(30, values=("0.01",) * 4))
    assert level.horizons[0].rank_r == _d("0.5")
    below = _screen(_tokyo_signals(30, values=("0.005",) * 4))
    assert below.horizons[0].rank_r == _d("0")
    # ATR の倍数の列（ATR = 0.1）: 合図 0.2、ランダム 0.1。
    assert row.signal_mean_atr == _d("0.2")
    assert row.random_median_atr == _d("0.1")
    assert row.rank_atr == _d("1")
    # 有利な向きの割合: 合図もランダムも全部が正。
    assert row.signal_favorable_share == _d("1")
    assert row.random_favorable_share == _d("1")


def test_the_rank_counts_ties_as_half_and_matches_a_replay_of_the_draws() -> None:
    # 候補の値動きは時刻で 2 通り（0 分なら 0.01、30 分なら 0.03）。並びの平均は手で作り直せる。
    pool = _pool()

    def measure(moment: UtcTime, side: OrderSide) -> CandidateMoves:
        value = _d("0.01") if moment.value.minute == 0 else _d("0.03")
        return CandidateMoves(atr=ATR, moves=(value,) * 4, excursion=CANDIDATE_EXCURSION)

    signals = _tokyo_signals(30, values=("0.02",) * 4)
    result = _screen(signals, measure=measure, pool=pool, seed=11, permutation_count=200)
    times = pool.times(Stratum(TradingSession.TOKYO, VolatilityTier.LOW))
    draws = DrawSequence(11)
    means: list[Decimal] = []
    for _ in range(200):
        total = decimal_from_int(0)
        for _signal_item in signals:
            index = draws.below(len(times))
            total += (_d("0.01") if times[index].value.minute == 0 else _d("0.03")) / PRICE_R
        means.append(total / 30)
    signal_mean = _d("0.1")
    below = sum(1 for value in means if value < signal_mean)
    equal = sum(1 for value in means if value == signal_mean)
    expected = (decimal_from_int(2 * below + equal)) / decimal_from_int(400)
    assert result.horizons[0].rank_r == expected
    ordered = sorted(means)
    assert result.horizons[0].random_median_r == (ordered[99] + ordered[100]) / 2
    assert 0 < equal  # 同じ値が実際に起き、半分ずつ数えている


@pytest.mark.parametrize(("count", "shown"), [(29, False), (30, True)])
def test_fewer_than_30_signals_show_only_counts(count: int, shown: bool) -> None:
    assert MIN_SCREENING_SIGNALS == MIN_EXCURSION_TRADES == 30
    result = _screen(_tokyo_signals(count))
    row = result.horizons[0]
    assert row.r_count == count and row.measured_count == count
    for name in (
        "signal_mean_r",
        "random_median_r",
        "rank_r",
        "signal_mean_atr",
        "rank_atr",
        "signal_favorable_share",
        "random_favorable_share",
    ):
        assert (getattr(row, name) is not None) is shown, name
    assert result.status is (
        ScreeningTrialStatus.DECIDABLE if shown else ScreeningTrialStatus.FEW_SIGNALS
    )
    assert (result.round_trip_cost_r is not None) is shown


def test_a_trial_without_enough_signals_draws_nothing() -> None:
    calls: list[UtcTime] = []

    def measure(moment: UtcTime, side: OrderSide) -> CandidateMoves:
        calls.append(moment)
        return CandidateMoves(atr=ATR, moves=(_d("0.01"),) * 4, excursion=CANDIDATE_EXCURSION)

    result = _screen(_tokyo_signals(29), measure=measure)
    assert calls == []
    assert result.status is ScreeningTrialStatus.FEW_SIGNALS


def test_signals_without_r_stay_in_the_atr_columns_only() -> None:
    signals = _tokyo_signals(30, price_r=None)
    result = _screen(signals)
    row = result.horizons[0]
    assert (row.measured_count, row.r_count, row.atr_count) == (30, 0, 30)
    assert row.rank_r is None and row.rank_atr == _d("1")
    assert result.status is ScreeningTrialStatus.FEW_SIGNALS
    assert result.round_trip_cost_r is None


def test_unmeasured_horizons_are_counted_by_reason() -> None:
    past = _tokyo_signals(30, values=("0.02", "0.02", "0.02", None))
    gaps = _tokyo_signals(30, values=("0.02", "0.02", None, None), status=PostEntryStatus.NO_RECORD)
    result = _screen(past[:20] + gaps[20:])
    day = result.horizons[3]
    assert (day.measured_count, day.past_period_end_count, day.no_record_count) == (0, 20, 10)
    four = result.horizons[2]
    assert (four.measured_count, four.past_period_end_count, four.no_record_count) == (20, 0, 10)
    assert four.rank_r is None and result.horizons[1].rank_r == _d("1")


def test_signals_in_a_thin_or_missing_stratum_are_counted_and_left_out() -> None:
    signals = _tokyo_signals(30)
    # 14:00 UTC（ロンドンとニューヨークの重なり）と、ATR の決まらない合図。
    overlap = _signal(_t("2019-02-20T14:00:00Z"))
    no_atr = _signal(_t("2019-02-21T14:00:00Z"), OrderSide.SELL, atr=None)
    pool = candidate_pool(
        PERIOD,
        [(moment, ATR) for moment in _candidate_times() if 0 <= moment.value.hour < 6],
    )
    result = _screen([*signals, overlap, no_atr], pool=pool)
    assert (result.signal_count, result.compared_count) == (32, 30)
    assert (result.thin_stratum_count, result.atr_undecided_count) == (1, 1)


@pytest.mark.parametrize(("size", "compared"), [(29, 0), (30, 30)])
def test_a_stratum_needs_30_candidates(size: int, compared: int) -> None:
    assert MIN_STRATUM_CANDIDATES == 30
    tokyo = [moment for moment in _candidate_times(10) if 0 <= moment.value.hour < 6][:size]
    others = [moment for moment in _candidate_times(10) if 8 <= moment.value.hour < 9]
    pool = candidate_pool(PERIOD, sorted((moment, ATR) for moment in [*tokyo, *others]))
    result = _screen(_tokyo_signals(30), pool=pool)
    assert result.compared_count == compared
    assert result.thin_stratum_count == 30 - compared


def test_the_edge_ratio_and_the_round_trip_cost_by_hand() -> None:
    signals = _tokyo_signals(30, excursion=ExcursionPair(_d("0.3"), _d("0.1")))
    measure = _constant_measure(excursion=ExcursionPair(_d("0.1"), _d("0.2")))
    result = _screen(signals, measure=measure)
    assert result.edge_count == 30
    assert result.edge_ratio_signal == _d("3")
    assert result.edge_ratio_random == _d("0.5")
    # 1 往復の費用 = 幅 0.003 ÷ R 0.2。
    assert result.round_trip_cost_r == _d("0.015")
    # R が合図ごとに違うときも、合図ごとに幅を R で割ってから平均する（値動きの R と同じ割り方）。
    # 15 件が R 0.1（0.03R）、15 件が R 0.3（0.01R）なら 0.02R。R の平均 0.2 で割った
    # 0.015R ではない。
    mixed = [
        replace(
            signal,
            price_r=_d("0.1") if index % 2 else _d("0.3"),
            moves=_moves(price_r=_d("0.1") if index % 2 else _d("0.3")),
        )
        for index, signal in enumerate(signals)
    ]
    assert _screen(mixed, measure=measure).round_trip_cost_r == _d("0.02")
    # 不利が負（ずっと有利）なら 0 として数える。最大含み損の平均が 0 なら比は出さない。
    flat = _screen(
        _tokyo_signals(30, excursion=ExcursionPair(_d("0.3"), _d("-0.1"))), measure=measure
    )
    assert flat.edge_ratio_signal is None and flat.edge_ratio_random == _d("0.5")


# --- 再現と順位の安定（決定 D46-P7 の約束。S-15）-------------------------------------------------


def _varied_measure(moment: UtcTime, side: OrderSide) -> CandidateMoves:
    # 時刻から決まる架空の値動き（-0.05〜+0.05）。向きで符号を変える。
    raw = DrawSequence(int(moment.value.timestamp()) // 60).next_u64() % 1001
    value = (decimal_from_int(raw) - 500) / decimal_from_int(10000)
    if side is OrderSide.SELL:
        value = -value
    return CandidateMoves(atr=ATR, moves=(value,) * 4, excursion=CANDIDATE_EXCURSION)


def test_the_same_seed_gives_the_same_result_and_another_seed_moves_the_draws() -> None:
    signals = _tokyo_signals(40, values=("0.004",) * 4)
    first = _screen(signals, measure=_varied_measure, seed=3, permutation_count=100)
    again = _screen(signals, measure=_varied_measure, seed=3, permutation_count=100)
    other = _screen(signals, measure=_varied_measure, seed=4, permutation_count=100)
    assert first == again
    assert first.horizons[0].random_median_r != other.horizons[0].random_median_r


def test_the_rank_is_stable_across_seeds_with_1000_permutations() -> None:
    assert PERMUTATION_COUNT == 1000
    signals = _tokyo_signals(40, values=("0.004",) * 4)
    ranks = [
        _screen(signals, measure=_varied_measure, seed=seed, permutation_count=PERMUTATION_COUNT)
        .horizons[0]
        .rank_r
        for seed in (101, 202, 303)
    ]
    found = [rank for rank in ranks if rank is not None]
    assert len(found) == 3
    # 1,000 回の順位の標準誤差は 0.016 以下（√(p(1-p)/1000)）。3 つの種の幅は 0.1 に収まる。
    assert max(found) - min(found) < _d("0.1")


# --- 先読みを持ち込まないこと（D46 §3.8）--------------------------------------------------------


def test_a_period_reaching_2024_is_refused_before_anything_is_computed() -> None:
    period = Interval(_t("2023-12-01T00:00:00Z"), _t("2024-01-05T00:00:00Z"))
    with pytest.raises(MinuteWindowViolation):
        candidate_pool(period, [])


def test_a_candidate_whose_last_horizon_passes_the_period_end_is_refused() -> None:
    late = PERIOD.end - timedelta(hours=23)
    with pytest.raises(MinuteWindowViolation):
        candidate_pool(PERIOD, [(PERIOD.start, ATR), (late, ATR)])


def test_a_signal_outside_the_period_is_refused() -> None:
    outside = _signal(PERIOD.end)
    with pytest.raises(MinuteWindowViolation):
        _screen([*_tokyo_signals(30), outside])


def test_the_measure_is_called_only_with_pool_candidates() -> None:
    pool = _pool()
    calls: list[tuple[UtcTime, OrderSide]] = []

    def measure(moment: UtcTime, side: OrderSide) -> CandidateMoves:
        calls.append((moment, side))
        return _varied_measure(moment, side)

    signals = _tokyo_signals(30)
    _screen(signals, measure=measure, pool=pool, permutation_count=20)
    allowed = set(pool.times(Stratum(TradingSession.TOKYO, VolatilityTier.LOW)))
    assert calls
    assert all(moment in allowed and is_candidate_start(moment, PERIOD) for moment, _ in calls)
    # 合図と同じ向きで測る（買いの合図には買い、売りには売り）。
    assert {side for _, side in calls} == {OrderSide.BUY, OrderSide.SELL}
    # 同じ候補と向きは 1 回だけ測る（測った値を使い回す）。
    assert len(calls) == len(set(calls))


def test_incomplete_candidate_moves_stop_instead_of_shrinking_the_permutations() -> None:
    """ランダムの平均は合図と同じ数で作る（D46 §3.4 の 3）。欠けた候補は型が拒み、比べは止まる。"""
    full = (_d("0.01"),) * 4
    for moves, atr, excursion in (
        ((_d("0.01"), None, _d("0.01"), _d("0.01")), ATR, CANDIDATE_EXCURSION),
        (full[:3], ATR, CANDIDATE_EXCURSION),
        (full, _d("0"), CANDIDATE_EXCURSION),
        (full, ATR, None),
    ):
        with pytest.raises(KernelValueError):
            CandidateMoves(atr=atr, moves=moves, excursion=excursion)  # type: ignore[arg-type]
    pool = _pool()
    tokyo = pool.times(Stratum(TradingSession.TOKYO, VolatilityTier.LOW))
    gaps = set(tokyo[::2])

    def measure(moment: UtcTime, side: OrderSide) -> CandidateMoves:
        # 候補の半分で 1 時間の値動きが測れない（1 分足の記録の欠けを模した人工の入力）。
        moves = (_d("0.01"), None if moment in gaps else _d("0.01"), _d("0.01"), _d("0.01"))
        return CandidateMoves(atr=ATR, moves=moves, excursion=CANDIDATE_EXCURSION)  # type: ignore[arg-type]

    with pytest.raises(KernelValueError):
        _screen(_tokyo_signals(30), measure=measure, pool=pool)


# --- 分類と成果物の型 ---------------------------------------------------------------------------


def _trial(kind: str, index: int) -> TrialScreening:
    values = {"high": "0.02", "level": "0.01", "low": "0.005"}
    if kind == "few":
        return _screen(_tokyo_signals(29), trial_index=index)
    return _screen(_tokyo_signals(30, values=(values[kind],) * 4), trial_index=index)


def test_the_trial_line_hit_needs_every_shown_rank_at_or_below_the_line() -> None:
    line = ScreeningLine(_d("0.5"))
    assert trial_line_hit(_trial("level", 0), line) is True  # 順位 0.5 は線ちょうど → 当たる
    assert trial_line_hit(_trial("low", 0), line) is True
    assert trial_line_hit(_trial("high", 0), line) is False
    assert trial_line_hit(_trial("few", 0), line) is None


@pytest.mark.parametrize(
    ("kinds", "verdict"),
    [
        (("low", "level"), ScreeningVerdict.DROP),
        (("low", "high"), ScreeningVerdict.PASS),
        (("few", "high"), ScreeningVerdict.PASS),
        (("few", "low"), ScreeningVerdict.UNDECIDABLE),
        (("few", "few"), ScreeningVerdict.UNDECIDABLE),
    ],
)
def test_the_card_verdict_follows_the_loose_line(
    kinds: tuple[str, ...], verdict: ScreeningVerdict
) -> None:
    trials = [_trial(kind, index) for index, kind in enumerate(kinds)]
    line = ScreeningLine(_d("0.5"))
    assert classify_screening(trials, ScreeningMode.DROP, line) is verdict
    assert classify_screening(trials, ScreeningMode.ASK, line) is verdict
    assert classify_screening(trials, ScreeningMode.DISPLAY_ONLY, None) is (
        ScreeningVerdict.DISPLAY_ONLY
    )


def test_the_mode_and_the_line_must_agree() -> None:
    trials = [_trial("high", 0)]
    with pytest.raises(KernelValueError):
        classify_screening(trials, ScreeningMode.DISPLAY_ONLY, ScreeningLine(_d("0.5")))
    with pytest.raises(KernelValueError):
        classify_screening(trials, ScreeningMode.DROP, None)
    with pytest.raises(KernelValueError):
        classify_screening([], ScreeningMode.DISPLAY_ONLY, None)
    for bad in ("0", "1", "-0.1"):
        with pytest.raises(KernelValueError):
            ScreeningLine(_d(bad))


def test_the_artifact_holds_counts_and_tables_but_no_per_signal_values() -> None:
    """成果物は件数と表だけ（決定 D46-I10）。合図ごとの値（時刻・向き・値動き）の欄を持たない。

    欄の名前の集合を固定する。合図ごとの値を足すときは、決定を改めてからこのテストを直す。
    """
    assert {item.name for item in fields(ScreeningResult)} == {
        "screening_version",
        "period",
        "tier_bounds",
        "permutation_count",
        "mode",
        "line",
        "trials",
        "line_hits",
        "verdict",
    }
    assert {item.name for item in fields(TrialScreening)} == {
        "trial_index",
        "seed",
        "permutation_count",
        "signal_count",
        "merged_count",
        "atr_undecided_count",
        "thin_stratum_count",
        "compared_count",
        "horizons",
        "edge_count",
        "edge_ratio_signal",
        "edge_ratio_random",
        "round_trip_cost_r",
        "status",
    }
    assert {item.name for item in fields(HorizonScreening)} == {
        "horizon_minutes",
        "measured_count",
        "r_count",
        "atr_count",
        "past_period_end_count",
        "no_record_count",
        "signal_mean_r",
        "random_median_r",
        "rank_r",
        "signal_mean_atr",
        "random_median_atr",
        "rank_atr",
        "signal_favorable_share",
        "random_favorable_share",
    }
    # 合図の材料の型・値動きの型・時刻の並びは、成果物のどの欄の型にも現れない。
    per_signal = ("ScreeningSignal", "PostEntryMove", "CandidateMoves", "UtcTime", "OrderSide")
    for kind in (ScreeningResult, TrialScreening, HorizonScreening):
        for item in fields(kind):
            assert not any(name in str(item.type) for name in per_signal), (kind, item.name)


def test_the_result_carries_the_verdict_and_the_line_hits() -> None:
    pool = _pool()
    trials = [_trial("high", 1), _trial("low", 0)]
    display = build_screening(
        screening_version=1,
        pool=pool,
        permutation_count=50,
        mode=ScreeningMode.DISPLAY_ONLY,
        line=None,
        trials=trials,
    )
    assert [trial.trial_index for trial in display.trials] == [0, 1]
    assert display.line_hits == (None, None)
    assert display.verdict is ScreeningVerdict.DISPLAY_ONLY
    assert (display.period, display.tier_bounds) == (PERIOD, pool.bounds)
    line = ScreeningLine(_d("0.5"))
    dropping = build_screening(
        screening_version=1,
        pool=pool,
        permutation_count=50,
        mode=ScreeningMode.DROP,
        line=line,
        trials=trials,
    )
    assert dropping.line_hits == (True, False)
    assert dropping.verdict is ScreeningVerdict.PASS
    with pytest.raises(KernelValueError):
        replace(dropping, verdict=ScreeningVerdict.DROP)
    with pytest.raises(KernelValueError):
        replace(dropping, line_hits=(True, True))
    with pytest.raises(KernelValueError):
        replace(dropping, permutation_count=51)
    with pytest.raises(KernelValueError):
        replace(dropping, trials=(trials[1], trials[1]), line_hits=(True, True))
    assert isinstance(dropping, ScreeningResult)


def test_the_horizon_row_shows_values_exactly_at_the_guard() -> None:
    row = _screen(_tokyo_signals(30)).horizons[0]
    assert isinstance(row, HorizonScreening)
    with pytest.raises(KernelValueError):
        replace(row, r_count=29, rank_r=row.rank_r)
    with pytest.raises(KernelValueError):
        replace(row, rank_r=_d("1.5"))
    with pytest.raises(KernelValueError):
        replace(row, horizon_minutes=30)


def test_the_trial_counts_must_add_up() -> None:
    trial = _screen(_tokyo_signals(30))
    with pytest.raises(KernelValueError):
        replace(trial, signal_count=31)
    with pytest.raises(KernelValueError):
        replace(trial, status=ScreeningTrialStatus.FEW_SIGNALS)
    with pytest.raises(KernelValueError):
        replace(trial, horizons=trial.horizons[:3])
    assert tuple(item.horizon_minutes for item in trial.horizons) == SCREENING_HORIZON_MINUTES


def test_a_signal_must_carry_r_moves_exactly_when_r_is_decided() -> None:
    moment = _t("2019-01-08T02:00:00Z")
    with pytest.raises(KernelValueError):
        ScreeningSignal(
            decision_time=moment,
            side=OrderSide.BUY,
            price_r=None,
            atr=ATR,
            moves=_moves(price_r=PRICE_R),
            excursion=None,
        )
    with pytest.raises(KernelValueError):
        ScreeningSignal(
            decision_time=moment,
            side=OrderSide.BUY,
            price_r=_d("0"),
            atr=ATR,
            moves=_moves(),
            excursion=None,
        )
