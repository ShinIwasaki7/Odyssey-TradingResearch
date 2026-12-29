"""事前スクリーニングの値動きの材料（D46 実装 PR 2。`evaluation.domain.screening_moves` のテスト）。

人工の 1 分足と 1 時間足だけを使い、値を手計算と照合する。値はすべて架空で、本物の結果ではない。
日付は時間帯と期間を決めるラベルで、2024 年以降の日付は「研究期間の外を読まない」守りのテストに
だけ使う（値は作らない）。境目の決まり 1 つにつきテスト 1 つ。

- 事前スクリーニングの期間 = 最初の選定区間（決定 D46-3）。検証区間と重なれば構造エラー。
- 1 分足の帯: 期間の外の足は構造エラー。起点の足（判断時刻ちょうど・15 分より前・ちょうど
  15 分後）、価格の R（買い・売り・ストップロスが有利な側）、時点の値動き（D44 の項目 4 の
  関数と同じ値）、期間の終わりを越える時点、24 時間の含み益と含み損（買い・売り・期間の終わり）。
- 候補の値動き（欠けを許さない。決定 D46-I5）と候補の選び方（24 時間の境・ATR が無い/0）。
- 1 時間足の ATR（真の値幅の 14 本の単純平均・公開時刻ちょうど・15 本目から決まる）。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal
from typing import Final

import pytest

from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.backtest.domain.policies import FixedSpread
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price, PriceOffset, decimal_from_int, decimal_from_str
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.domain.screening import ATR_PERIOD
from odyssey_fx.evaluation.domain.screening_moves import (
    HourlyAtr,
    MinuteTape,
    measure_candidate,
    measure_signal,
    screening_candidates,
    screening_period,
)
from odyssey_fx.evaluation.domain.splits import Fold
from odyssey_fx.evaluation.domain.trade_excursions import (
    MinuteWindowViolation,
    PostEntryStatus,
    post_entry_moves,
)
from odyssey_fx.marketdata.domain.bar import Bar, Provenance, ProvenanceKind
from tests.fixtures.synthetic import market


def _d(text: str) -> Decimal:
    return decimal_from_str(text)


def _t(text: str) -> UtcTime:
    return UtcTime.parse(text)


#: 人工の事前スクリーニングの期間（5 日。日付は期間を決めるラベル）。
PERIOD: Final = Interval(_t("2019-01-07T00:00:00Z"), _t("2019-01-12T00:00:00Z"))
SPREAD: Final = FixedSpread(offset=PriceOffset(_d("0.003")))
PIP: Final = _d("0.01")
_MINUTE: Final = timedelta(minutes=1)
_HOUR: Final = timedelta(hours=1)
_PROVENANCE: Final = Provenance(kind=ProvenanceKind.HISTDATA, source_ref="test")


def _bar(
    start: UtcTime,
    open_: str,
    *,
    high: str | None = None,
    low: str | None = None,
    close: str | None = None,
    length: timedelta = _MINUTE,
) -> Bar:
    interval = Interval(start=start, end=start + length)
    return Bar(
        series=market.series(timeframe_id="1m" if length == _MINUTE else "1h"),
        interval=interval,
        open=Price(_d(open_)),
        high=Price(_d(high or open_)),
        low=Price(_d(low or open_)),
        close=Price(_d(close or open_)),
        volume=decimal_from_int(0),
        available_at=interval.end,
        provenance=_PROVENANCE,
    )


def _published(bar: Bar) -> UtcTime:
    return bar.available_at


def _tape(bars: Sequence[Bar], period: Interval = PERIOD) -> MinuteTape:
    return MinuteTape.build(
        period=period, bars=bars, published_at=_published, spread_model=SPREAD, pip_size=PIP
    )


def _ramp(start: UtcTime, minutes: int, first: str = "150.000", step: str = "0.001") -> list[Bar]:
    """1 分ごとに `step` ずつ上がる人工の 1 分足（高値 = 始値 ＋ 0.002、安値 = 始値 − 0.001）。"""
    found: list[Bar] = []
    value = _d(first)
    for index in range(minutes):
        found.append(
            _bar(
                start + _MINUTE * index,
                str(value),
                high=str(value + _d("0.002")),
                low=str(value - _d("0.001")),
                close=str(value + _d(step)),
            )
        )
        value += _d(step)
    return found


# --- 事前スクリーニングの期間（決定 D46-3）--------------------------------------------------------


def _fold(index: int, train: tuple[str, str], validation: tuple[str, str]) -> Fold:
    return Fold(
        fold_index=index,
        train=Interval(_t(train[0]), _t(train[1])),
        validation=Interval(_t(validation[0]), _t(validation[1])),
    )


def test_the_screening_period_is_the_earliest_selection_interval() -> None:
    folds = (
        _fold(
            1,
            ("2016-09-01T00:00:00Z", "2017-03-25T00:00:00Z"),
            ("2017-03-25T00:00:00Z", "2018-03-24T00:00:00Z"),
        ),
        _fold(
            0,
            ("2016-03-26T00:00:00Z", "2018-03-24T00:00:00Z"),
            ("2018-03-24T00:00:00Z", "2019-03-23T00:00:00Z"),
        ),
    )
    # 始まりが一番早い選定区間が、別の fold の検証区間と重なるなら構造エラー（検証区間を見るので）。
    with pytest.raises(MinuteWindowViolation, match="overlaps the validation interval"):
        screening_period(folds)
    good = (
        _fold(
            0,
            ("2017-03-25T00:00:00Z", "2019-03-23T00:00:00Z"),
            ("2019-03-23T00:00:00Z", "2020-03-21T00:00:00Z"),
        ),
        _fold(
            1,
            ("2018-03-24T00:00:00Z", "2020-03-21T00:00:00Z"),
            ("2020-03-21T00:00:00Z", "2021-03-20T00:00:00Z"),
        ),
    )
    assert screening_period(good) == Interval(
        _t("2017-03-25T00:00:00Z"), _t("2019-03-23T00:00:00Z")
    )


def test_a_screening_period_reaching_2024_is_a_structural_error() -> None:
    folds = (
        _fold(
            0,
            ("2022-01-01T00:00:00Z", "2024-01-01T00:01:00Z"),
            ("2024-01-01T00:01:00Z", "2024-02-01T00:00:00Z"),
        ),
    )
    with pytest.raises(MinuteWindowViolation, match="outside the research period"):
        screening_period(folds)


# --- 1 分足の帯 --------------------------------------------------------------------------------


def test_a_minute_bar_outside_the_period_is_a_structural_error() -> None:
    inside = _bar(PERIOD.start, "150.000")
    outside = _bar(PERIOD.end, "150.000")
    with pytest.raises(MinuteWindowViolation, match="outside the screening period"):
        _tape([inside, outside])
    before = _bar(PERIOD.start - _MINUTE, "150.000")
    with pytest.raises(MinuteWindowViolation, match="outside the screening period"):
        _tape([before, inside])


DECISION: Final = _t("2019-01-08T10:00:00Z")


def test_the_start_bar_may_begin_exactly_at_the_decision() -> None:
    tape = _tape(_ramp(DECISION, 30))
    signal = measure_signal(
        tape, decision_time=DECISION, side=OrderSide.BUY, stop_loss=Price(_d("149.900")), atr=None
    )
    # 起点 = 10:00 の足の始値 150.000 ＋ 幅 0.003。価格の R = 150.003 − 149.900。
    assert signal.price_r == _d("0.103")
    assert signal.moves[0].status is PostEntryStatus.MEASURED


def test_a_start_bar_beginning_exactly_fifteen_minutes_later_is_not_used() -> None:
    tape = _tape(_ramp(DECISION + timedelta(minutes=15), 30))
    signal = measure_signal(
        tape, decision_time=DECISION, side=OrderSide.BUY, stop_loss=Price(_d("149.0")), atr=None
    )
    # 判断時刻から 15 分より前に始まる足が無い: 全時点「記録が無い」、R も含み益も持たない。
    assert all(move.status is PostEntryStatus.NO_RECORD for move in signal.moves)
    assert signal.price_r is None and signal.excursion is None


def test_a_start_bar_beginning_fourteen_minutes_later_is_used() -> None:
    tape = _tape(_ramp(DECISION + timedelta(minutes=14), 30))
    signal = measure_signal(
        tape, decision_time=DECISION, side=OrderSide.SELL, stop_loss=Price(_d("150.5")), atr=None
    )
    # 売りの起点は bid の始値 150.000。価格の R = 150.5 − 150.000。
    assert signal.price_r == _d("0.500")
    assert signal.moves[0].status is PostEntryStatus.MEASURED


def test_a_stop_on_the_favorable_side_leaves_the_r_undecided() -> None:
    tape = _tape(_ramp(DECISION, 30))
    buy = measure_signal(
        tape, decision_time=DECISION, side=OrderSide.BUY, stop_loss=Price(_d("150.003")), atr=None
    )
    assert buy.price_r is None
    assert buy.moves[0].move_r is None and buy.moves[0].move is not None
    no_stop = measure_signal(
        tape, decision_time=DECISION, side=OrderSide.BUY, stop_loss=None, atr=None
    )
    assert no_stop.price_r is None


def test_the_horizon_moves_are_the_d44_post_entry_function() -> None:
    bars = _ramp(DECISION, 2 * 24 * 60)
    tape = _tape(bars)
    signal = measure_signal(
        tape, decision_time=DECISION, side=OrderSide.SELL, stop_loss=Price(_d("151")), atr=None
    )
    expected = post_entry_moves(
        side=OrderSide.SELL,
        entry_time=DECISION,
        entry_price=Price(_d("150.000")),
        first=0,
        starts=[bar.bar_start for bar in bars],
        bars=bars,
        published_at=_published,
        run_end=PERIOD.end,
        spread_model=SPREAD,
        pip_size=PIP,
        price_r=_d("1.000"),
    )
    assert signal.moves == expected
    # 15 分後の時点で公開済みの最後の足は 10:14 の足（終値 150.015）。売りの決済する側は ask。
    assert signal.moves[0].move == _d("150.000") - (_d("150.015") + _d("0.003"))


def test_a_horizon_past_the_period_end_is_not_measured() -> None:
    late = PERIOD.end - timedelta(hours=2)
    tape = _tape(_ramp(late, 120))
    signal = measure_signal(
        tape, decision_time=late, side=OrderSide.BUY, stop_loss=Price(_d("149")), atr=None
    )
    statuses = [move.status for move in signal.moves]
    assert statuses == [
        PostEntryStatus.MEASURED,
        PostEntryStatus.MEASURED,
        PostEntryStatus.PAST_RUN_END,
        PostEntryStatus.PAST_RUN_END,
    ]
    assert signal.excursion is None


def test_a_signal_outside_the_period_is_a_structural_error() -> None:
    tape = _tape(_ramp(DECISION, 30))
    with pytest.raises(MinuteWindowViolation, match="outside the screening period"):
        measure_signal(tape, decision_time=PERIOD.end, side=OrderSide.BUY, stop_loss=None, atr=None)


def test_the_24_hour_excursion_of_a_buy_uses_the_bid_extremes() -> None:
    bars = _ramp(DECISION, 2 * 24 * 60)
    tape = _tape(bars)
    signal = measure_signal(
        tape, decision_time=DECISION, side=OrderSide.BUY, stop_loss=Price(_d("149")), atr=None
    )
    assert signal.excursion is not None
    # 24 時間より前に始まる足（1,440 本）の高値の最大は最後の足の始値 151.439 ＋ 0.002。
    start = _d("150.003")
    assert signal.excursion.favorable == _d("151.441") - start
    assert signal.excursion.adverse == start - _d("149.999")


def test_the_24_hour_excursion_of_a_sell_uses_the_ask_extremes() -> None:
    bars = _ramp(DECISION, 2 * 24 * 60)
    tape = _tape(bars)
    signal = measure_signal(
        tape, decision_time=DECISION, side=OrderSide.SELL, stop_loss=Price(_d("152")), atr=None
    )
    assert signal.excursion is not None
    start = _d("150.000")
    assert signal.excursion.favorable == start - (_d("149.999") + _d("0.003"))
    assert signal.excursion.adverse == (_d("151.441") + _d("0.003")) - start


# --- 候補（決定 D46-P6・D46-I5）-----------------------------------------------------------------


def test_a_candidate_measures_every_horizon_with_the_signal_rule() -> None:
    bars = _ramp(DECISION, 2 * 24 * 60)
    tape = _tape(bars)
    moves = measure_candidate(tape, moment=DECISION, side=OrderSide.BUY, atr=_d("0.1"))
    signal = measure_signal(
        tape, decision_time=DECISION, side=OrderSide.BUY, stop_loss=None, atr=_d("0.1")
    )
    assert moves.moves == tuple(move.move for move in signal.moves)
    assert moves.excursion == signal.excursion
    assert moves.atr == _d("0.1")


def test_a_candidate_without_its_own_minute_bar_stops() -> None:
    bars = _ramp(DECISION, 2 * 24 * 60)
    tape = _tape(bars)
    with pytest.raises(KernelValueError, match="not the start of a 1-minute bar"):
        measure_candidate(
            tape, moment=DECISION - timedelta(minutes=5), side=OrderSide.BUY, atr=_d("0.1")
        )


def test_a_candidate_without_an_atr_stops() -> None:
    tape = _tape(_ramp(DECISION, 2 * 24 * 60))
    for atr in (None, _d("0")):
        with pytest.raises(KernelValueError, match="no ATR above 0"):
            measure_candidate(tape, moment=DECISION, side=OrderSide.BUY, atr=atr)


def _hours(start: UtcTime, count: int, width: str = "0.1") -> list[Bar]:
    """高値 − 安値 = `width` の 1 時間足（終値 = 始値。前の終値との差は値幅を超えない）。"""
    found: list[Bar] = []
    for index in range(count):
        found.append(
            _bar(
                start + _HOUR * index,
                "150.00",
                high=str(_d("150.00") + _d(width)),
                low="150.00",
                close="150.00",
                length=_HOUR,
            )
        )
    return found


def test_a_candidate_needs_24_hours_inside_the_period_and_an_atr() -> None:
    period = Interval(_t("2019-01-07T00:00:00Z"), _t("2019-01-09T00:00:00Z"))
    bars = _ramp(period.start, 2 * 24 * 60)
    tape = _tape(bars, period)
    atr = HourlyAtr.build(period=period, bars=_hours(period.start, 48), published_at=_published)
    found = screening_candidates(tape, atr)
    times = [moment for moment, _ in found]
    # ATR は 15 本目の 1 時間足（14:00〜15:00）が公開された 15:00 から決まる。最後の候補は 24 時間
    # 後が期間の終わりちょうどの時刻。
    assert times[0] == _t("2019-01-07T15:00:00Z")
    assert times[-1] == _t("2019-01-08T00:00:00Z")
    assert all(value == _d("0.1") for _, value in found)


def test_a_zero_atr_time_is_not_a_candidate() -> None:
    period = Interval(_t("2019-01-07T00:00:00Z"), _t("2019-01-09T00:00:00Z"))
    tape = _tape(_ramp(period.start, 2 * 24 * 60), period)
    atr = HourlyAtr.build(
        period=period, bars=_hours(period.start, 48, width="0"), published_at=_published
    )
    assert screening_candidates(tape, atr) == ()


# --- 1 時間足の ATR（決定 D46-P5）---------------------------------------------------------------


def test_the_atr_is_the_simple_mean_of_fourteen_true_ranges() -> None:
    start = PERIOD.start
    bars = _hours(start, ATR_PERIOD)
    # 15 本目は前の終値 150.00 から 150.50 へ窓を開けた足（真の値幅 = |高値 − 前の終値| = 0.60）。
    bars.append(
        _bar(
            start + _HOUR * ATR_PERIOD,
            "150.50",
            high="150.60",
            low="150.50",
            close="150.50",
            length=_HOUR,
        )
    )
    atr = HourlyAtr.build(period=PERIOD, bars=bars, published_at=_published)
    published = start + _HOUR * (ATR_PERIOD + 1)
    # 真の値幅は 2〜14 本目が 0.1（13 本）と 15 本目の 0.6。平均 = (1.3 ＋ 0.6) ÷ 14。
    assert atr.at(published) == (_d("1.3") + _d("0.6")) / 14
    # 公開時刻ちょうどから使い、その 1 秒前は 14 本目の時点（真の値幅が 13 本しかない）。
    assert atr.at(published - timedelta(seconds=1)) is None
    assert atr.at(start) is None


def test_an_hourly_bar_outside_the_period_is_a_structural_error() -> None:
    bars = _hours(PERIOD.end - _HOUR, 2)
    with pytest.raises(MinuteWindowViolation, match="outside the screening period"):
        HourlyAtr.build(period=PERIOD, bars=bars, published_at=_published)


def test_an_atr_waits_only_for_the_bars_it_uses() -> None:
    bars = _hours(PERIOD.start, ATR_PERIOD + 2)
    # 1 本目の公開が遅れ、16 本目の終わりの 1 時間後まで公開されない（人工の遅延）。
    late = bars[-1].bar_end + _HOUR
    first = bars[0].bar_start

    def published(bar: Bar) -> UtcTime:
        return late if bar.bar_start == first else bar.available_at

    atr = HourlyAtr.build(period=PERIOD, bars=bars, published_at=published)
    # 15 本目の ATR は 1 本目を使うので、1 本目の公開を待つ（まだ公開されていない足は使わない）。
    assert atr.at(bars[ATR_PERIOD].bar_end) is None
    # 16 本目の ATR は 2〜16 本目だけを使うので、1 本目の遅れを待たない。
    assert atr.at(bars[-1].bar_end) == _d("0.1")
    assert atr.at(late) == _d("0.1")
