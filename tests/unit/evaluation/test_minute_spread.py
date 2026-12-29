"""評価の側の時刻で変わる幅（D50 第8.1節・第8.3節、決定 P10・P11。実装 PR 4）のテスト。

取引の診断（D44）と事前スクリーニング（D46）が、幅の表を使う run では各 1 分足の始まりの時刻の
マスの幅で
決済する側・入る側の価格を作ること、売りの最大含み益・最大含み損を足ごとに幅を足してから極値で
取ること（D50 第8.3節の架空の例）、固定の幅の run の値が変わらないことを確かめる。

価格・幅・表の値はすべてテストのための人工の値で、実際のスプレッドでも本物の結果でもない
（D50 第8.3節
の架空の例の数を使う）。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import timedelta
from decimal import Decimal
from typing import Final

import pytest

from odyssey_fx.app.composition import _minute_spread_of
from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.backtest.domain.policies import CostModel, FixedSpread, TimeTableSpread
from odyssey_fx.backtest.execution.spread import RunSpread
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price, PriceOffset, decimal_from_str
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.trading_slot import kind_of, trading_slot_of
from odyssey_fx.evaluation.application.ports import MinuteBars, MinuteBarsUnavailable
from odyssey_fx.evaluation.domain.metrics import TradeOutcome
from odyssey_fx.evaluation.domain.screening import (
    SCREENING_HORIZON_MINUTES,
    ScreeningSignal,
    _round_trip_spread,
    start_price,
)
from odyssey_fx.evaluation.domain.screening_moves import MinuteTape, measure_signal
from odyssey_fx.evaluation.domain.trade_excursions import (
    FillTiming,
    PostEntryMove,
    PostEntryStatus,
    SpreadAtMoment,
    TradeExcursionRow,
    spread_at,
    trade_excursion,
)
from odyssey_fx.evaluation.domain.trade_widths import LevelKind, first_touch
from odyssey_fx.marketdata.domain.bar import Bar, Provenance, ProvenanceKind
from odyssey_fx.marketdata.domain.spread_table import (
    KIND_SETS,
    SLOTS_PER_DAY,
    SpreadCell,
    SpreadTable,
    SpreadTableRef,
    SpreadTableUnavailable,
    SymbolPartition,
)
from tests.fixtures.backtest.harness import COST_MODEL
from tests.fixtures.synthetic import market

_MINUTE: Final = timedelta(minutes=1)
_PROVENANCE: Final = Provenance(kind=ProvenanceKind.HISTDATA, source_ref="test")
_PIP: Final = decimal_from_str("0.01")
#: 研究期間の中の人工の時刻（2023-01-10 は火曜。冬時間）。
_ENTRY: Final = UtcTime.parse("2023-01-10T09:00:00Z")
_REF: Final = SpreadTableRef(version_id="a" * 64, research_part_digest="b" * 64)


def _d(text: str) -> Decimal:
    return decimal_from_str(text)


def _fixed(text: str) -> FixedSpread:
    return FixedSpread(offset=PriceOffset(_d(text)))


def _bar(start: UtcTime, open_: str, high: str, low: str, close: str) -> Bar:
    interval = Interval(start=start, end=start + _MINUTE)
    return Bar(
        series=market.series(timeframe_id="1m"),
        interval=interval,
        open=Price(_d(open_)),
        high=Price(_d(high)),
        low=Price(_d(low)),
        close=Price(_d(close)),
        volume=Decimal(0),
        available_at=interval.end,
        provenance=_PROVENANCE,
    )


@dataclass
class _Cells:
    """人工の時刻ごとの幅（`SpreadAtMoment`）。`by_start` に無い時刻は `default`。"""

    default: str
    by_start: dict[UtcTime, str] = field(default_factory=dict)

    def at(self, moment: UtcTime) -> FixedSpread:
        return _fixed(self.by_start.get(moment, self.default))


def _at(minutes: int) -> UtcTime:
    return _ENTRY + timedelta(minutes=minutes)


#: 売りの保有中の 1 分足（bid）。09:00 は bid の高値が一番高いが幅は狭く、09:01 は bid の高値が
#: 低いが幅が広い（D50 第8.3節の架空の例: 101 ＋ 1 と 100 ＋ 10）。09:02 は決済の分足（使わない）。
#: 09:14 は 15 分の時点の値動きの足（終値 99）。
_SELL_BARS: Final = (
    _bar(_at(0), "100", "101", "99", "100"),
    _bar(_at(1), "99.5", "100", "99.5", "99.8"),
    _bar(_at(2), "99.8", "99.9", "99.7", "99.8"),
    _bar(_at(14), "99", "99", "99", "99"),
)
_SELL_CELLS: Final = _Cells(default="1", by_start={_at(1): "10", _at(14): "0.5"})


def _sell(spread: FixedSpread | SpreadAtMoment) -> TradeExcursionRow:
    return trade_excursion(
        fold_index=0,
        trade_seq=1,
        outcome=TradeOutcome.LOSS,
        side=OrderSide.SELL,
        entry_price=Price(_d("100")),
        exit_price=Price(_d("100.5")),
        timing=FillTiming(entry=_ENTRY, exit=_at(2)),
        price_r=_d("5"),
        run_end=_ENTRY + timedelta(hours=12),
        bars=_SELL_BARS,
        unrecorded=(),
        published_at=lambda bar: bar.available_at,
        spread_model=spread,
        pip_size=_PIP,
    )


# --- 取引の診断（D44。決定 P10）----------------------------------------------------------------


def test_a_sell_mae_takes_the_largest_ask_bar_by_bar() -> None:
    """手計算（売り。入場 100）: ask の高値は 09:00 が 101 ＋ 1 = 102、09:01 が 100 ＋ 10 = 110。

    足ごとに幅を足してから最大を取るので、一番不利は 110 → MAE 10（bid の最大の足 101 に幅を足す
    順なら 102 で、取り逃す。D50 第8.3節）。ask の安値は 09:00 が 99 ＋ 1 = 100、09:01 が 99.5 ＋ 10
    = 109.5、決済の価格 100.5 → 一番有利は 100 → MFE 0。
    """
    row = _sell(_SELL_CELLS)
    assert row.mae == _d("10")
    assert row.mfe == _d("0")


def test_the_move_after_the_entry_uses_the_cell_of_the_bar_whose_close_is_taken() -> None:
    """15 分の時点の足は 09:14（終値 99、幅 0.5）→ 決済する側 99.5 → 売りの値動き ＋0.5。"""
    row = _sell(_SELL_CELLS)
    first = row.post_entry[0]
    assert first.horizon_minutes == 15
    assert first.move == _d("0.5")


def test_the_same_spread_at_every_minute_gives_the_fixed_spread_values() -> None:
    """どの分も同じ幅を返す物は、その値の固定の幅と、どの値も一致する（固定の幅の経路は不変）。"""
    assert _sell(_Cells(default="0.02")) == _sell(_fixed("0.02"))


def test_a_sell_stop_is_touched_by_the_ask_of_a_wide_cell_only() -> None:
    """幅の近似（項目 10）: 売りのストップロス 100.6。09:00 の ask の高値は 100.2 ＋ 0.1 = 100.3 で
    届かず、09:01 は 100.1 ＋ 1 = 101.1 で届く（始値の ask は 99 ＋ 1 = 100 で窓開けではない）。
    固定の幅 0.1 ならどちらも届かない。"""
    bars = (
        _bar(_at(0), "100", "100.2", "99.9", "100"),
        _bar(_at(1), "99", "100.1", "99", "99.5"),
    )
    cells = _Cells(default="0.1", by_start={_at(1): "1"})
    touch = first_touch(
        side=OrderSide.SELL, bars=bars, stop_loss=_d("100.6"), take_profit=None, spread_model=cells
    )
    assert touch is not None
    assert (touch.kind, touch.price, touch.at, touch.gap) == (
        LevelKind.STOP_LOSS,
        _d("100.6"),
        _at(1),
        False,
    )
    assert (
        first_touch(
            side=OrderSide.SELL,
            bars=bars,
            stop_loss=_d("100.6"),
            take_profit=None,
            spread_model=_fixed("0.1"),
        )
        is None
    )


def test_a_spread_that_is_neither_fixed_nor_looked_up_by_time_is_refused() -> None:
    with pytest.raises(KernelValueError, match="SpreadModel or a spread looked up by time"):
        _sell(object())  # type: ignore[arg-type]


# --- 事前スクリーニング（D46。決定 P11）-----------------------------------------------------------

_PERIOD: Final = Interval(
    UtcTime.parse("2023-01-09T00:00:00Z"), UtcTime.parse("2023-01-14T00:00:00Z")
)
_DECISION: Final = UtcTime.parse("2023-01-10T10:00:00Z")


def test_the_buy_start_price_uses_the_cell_of_the_start_bar() -> None:
    """起点の足は判断時刻の 2 分後（記録の無い分は飛ばす）。幅はその足の時刻のマス 0.05。"""
    start = _DECISION + 2 * _MINUTE
    bars = (_bar(start, "150", "150", "150", "150"),)
    cells = _Cells(default="0.01", by_start={start: "0.05"})
    price = start_price(side=OrderSide.BUY, decision_time=_DECISION, bars=bars, spread_model=cells)
    assert price == Price(_d("150.05"))


def _tape(spread: FixedSpread | SpreadAtMoment) -> MinuteTape:
    later = _DECISION + timedelta(hours=1)
    bars = (
        _bar(_DECISION, "100", "100.1", "99.9", "100"),
        _bar(later, "99.97", "100", "99.95", "99.97"),
    )
    return MinuteTape.build(
        period=_PERIOD,
        bars=bars,
        published_at=lambda bar: bar.available_at,
        spread_model=spread,
        pip_size=_PIP,
    )


def test_a_screening_sell_excursion_takes_the_extremes_bar_by_bar() -> None:
    """手計算（売り。起点 = 10:00 の bid の始値 100）: ask の高値は 10:00 が 100.1 ＋ 0.01、11:00 が
    100 ＋ 0.5 = 100.5 → 最大含み損 0.5。ask の安値は 99.91 と 100.45 → 最大含み益 0.09。"""
    later = _DECISION + timedelta(hours=1)
    cells = _Cells(default="0.01", by_start={later: "0.5"})
    signal = measure_signal(
        _tape(cells), decision_time=_DECISION, side=OrderSide.SELL, stop_loss=None, atr=None
    )
    assert signal.excursion is not None
    assert (signal.excursion.adverse, signal.excursion.favorable) == (_d("0.5"), _d("0.09"))
    # 1 往復の費用の幅は起点の足のマスの幅（D50 第8.3節）。
    assert signal.start_spread == _d("0.01")


def test_a_screening_with_the_same_spread_everywhere_matches_the_fixed_spread() -> None:
    fixed = measure_signal(
        _tape(_fixed("0.01")),
        decision_time=_DECISION,
        side=OrderSide.SELL,
        stop_loss=None,
        atr=None,
    )
    table = measure_signal(
        _tape(_Cells(default="0.01")),
        decision_time=_DECISION,
        side=OrderSide.SELL,
        stop_loss=None,
        atr=None,
    )
    # 固定の幅の run は事前スクリーニングの段が渡す幅を使う（今と同じ）
    assert fixed.start_spread is None
    assert replace(table, start_spread=None) == fixed


def _plain_signal(start_spread: Decimal | None) -> ScreeningSignal:
    return ScreeningSignal(
        decision_time=_DECISION,
        side=OrderSide.BUY,
        price_r=None,
        atr=None,
        moves=tuple(
            PostEntryMove(
                horizon_minutes=minutes,
                status=PostEntryStatus.NO_RECORD,
                move=None,
                move_pips=None,
                move_r=None,
            )
            for minutes in SCREENING_HORIZON_MINUTES
        ),
        excursion=None,
        start_spread=start_spread,
    )


def test_the_round_trip_spread_prefers_the_start_cell_and_falls_back_to_the_fixed_spread() -> None:
    fixed = PriceOffset(_d("0.02"))
    assert _round_trip_spread(_plain_signal(_d("0.07")), fixed) == _d("0.07")
    assert _round_trip_spread(_plain_signal(None), fixed) == _d("0.02")
    with pytest.raises(KernelValueError, match="no start spread and no fixed spread"):
        _round_trip_spread(_plain_signal(None), None)


# --- エンジンと同じ規則で引く（`RunSpread`）と、合成の 1 分足の読み口 -----------------------------


def _table(wide: UtcTime) -> SpreadTable:
    """どのマスも 0.02 で、`wide` を含むマスだけ 0.05 の人工の表（USDJPY の名前、値は作り話）。"""
    slot = trading_slot_of(wide)
    kind = kind_of("3", slot)
    assert kind is not None
    cells = {
        ("USDJPY", "all", item, number): SpreadCell(
            value=_d("0.05") if (item, number) == (kind, slot.slot) else _d("0.02"),
            tick_days=1,
            column_days=0,
            both_days=0,
        )
        for item in KIND_SETS["3"]
        for number in range(SLOTS_PER_DAY)
    }
    return SpreadTable(ref=_REF, partitions={"USDJPY": SymbolPartition("all", "3")}, cells=cells)


def test_the_engine_lookup_satisfies_the_evaluation_side_and_picks_the_cell() -> None:
    cost = replace(COST_MODEL, spread_model=TimeTableSpread(ref=_REF))
    spread = RunSpread(cost, _table(_ENTRY), "USDJPY")
    assert isinstance(spread, SpreadAtMoment)
    assert spread_at(spread, _ENTRY) == _fixed("0.05")
    assert spread_at(spread, _ENTRY + timedelta(minutes=14)) == _fixed("0.05")
    assert spread_at(spread, _ENTRY + timedelta(minutes=15)) == _fixed("0.02")


def _cost(spread_model: FixedSpread | TimeTableSpread) -> CostModel:
    return replace(COST_MODEL, spread_model=spread_model)


def test_the_minute_source_gives_the_fixed_spread_or_the_table_lookup() -> None:
    assert _minute_spread_of(_cost(_fixed("0.02")), "USDJPY", None) == _fixed("0.02")
    found = _minute_spread_of(_cost(TimeTableSpread(ref=_REF)), "USDJPY", _table(_ENTRY))
    assert isinstance(found, RunSpread)
    assert found.at(_ENTRY) == _fixed("0.05")
    minute = MinuteBars(
        bars=(),
        unrecorded=(),
        published_at=lambda bar: bar.available_at,
        spread_model=found,
        pip_size=_PIP,
    )
    assert minute.spread_model is found


def test_the_minute_source_does_not_fall_back_to_a_fixed_spread_without_the_table() -> None:
    cost = _cost(TimeTableSpread(ref=_REF))
    missing = _minute_spread_of(cost, "USDJPY", None)
    assert isinstance(missing, MinuteBarsUnavailable)
    assert "cannot be read" in missing.reason
    absent = SpreadTableUnavailable(ref=_REF, cause="the version is absent")
    assert isinstance(_minute_spread_of(cost, "USDJPY", absent), MinuteBarsUnavailable)
    other = SpreadTableRef(version_id="c" * 64, research_part_digest="b" * 64)
    wrong = _minute_spread_of(cost, "USDJPY", replace(_table(_ENTRY), ref=other))
    assert isinstance(wrong, MinuteBarsUnavailable)
    assert "is not the version" in wrong.reason
