"""幅の表を使う run の実行前の能力検査（D50 第4.3節の (1)〜(4)。実装 PR 3）。

幅の表を使う run（費用モデルの幅が `TimeTableSpread`）は、実行の前に次の 4 つを確かめ、1 つでも
満たさなければ実行不可（`FAILED_CAPABILITY`）にする。固定の幅に落として走らせない（D06 §7.1.1 の
「既定値を置かない」と同じ考え）。

1. 実験の通貨の表がある（表の版が読めて、その通貨の分け方を持つ）。
2. run の期間で使うどの時刻にも、当たる期間の行がある（表が覆う期間の中）。
3. 執行足と下位足（解像度の階層の各段と MT5 経路の 1 分足）が、どれも 1 つのマスに収まる
   （15 分の約数の長さで UTC の境目にそろう。第4.2節の制限・P4）。
4. run の期間の、カレンダーで開場している分を含むマスと、run が読む足の記録のある足が入るマスに、
   すべて値がある。

どれもカレンダーと足の有無と時刻だけで数え、**幅の値を読まない・出さない**（決定 P9）。理由の文には
件数と最初の時刻だけを書く。マスは UTC の 15 分の区切りごとに 1 回だけ引く（ニューヨークの時差は
時間の単位なので、同じ区切りの分は同じマスに入る。第4.2節【導出】）。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import timedelta
from typing import Final

from odyssey_fx.backtest.domain.policies import CostModel, RunConfig, TimeTableSpread
from odyssey_fx.backtest.engine.loop import (
    Calendar,
    ExecutionSeries,
    IntrabarSeries,
    MinuteObservation,
)
from odyssey_fx.backtest.execution.spread import slot_block_of
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.trading_slot import SLOT_LENGTH
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.spread_table import SpreadTable, SpreadTableUnavailable

__all__ = ["spread_table_reasons"]

#: run の開始より前で、最初の判断時点が読みうる足を探す幅（run の開始と同時に終わる足を含める）。
_LOOKBACK: Final = timedelta(days=1)
_TINY: Final = timedelta(microseconds=1)


def spread_table_reasons(
    config: RunConfig,
    cost_model: CostModel,
    spread_table: SpreadTable | SpreadTableUnavailable | None,
    *,
    calendar: Calendar | None,
    execution_series: ExecutionSeries | None,
    intrabar_series: IntrabarSeries | None,
    hierarchy_levels: Iterable[SeriesId] = (),
    minutes: MinuteObservation | None = None,
) -> tuple[str, ...]:
    """幅の表を使う run の能力検査の不合格の理由（固定の幅の run と合格は空）。"""
    model = cost_model.spread_model
    if not isinstance(model, TimeTableSpread):
        return ()
    symbol = str(config.execution_series.symbol)
    if spread_table is None:
        return (f"the run uses the spread table {model.ref.version_id} but no table was supplied",)
    if isinstance(spread_table, SpreadTableUnavailable):
        return (
            f"the spread table {spread_table.ref.version_id} cannot be read: {spread_table.cause}"
            " (D50 §4.3 (1))",
        )
    if symbol not in spread_table.partitions:
        return (
            f"the spread table {spread_table.ref.version_id} has no partition for {symbol}"
            " (D50 §4.3 (1))",
        )
    reasons: list[str] = []
    bars = tuple(
        _read_bars(
            config.run_interval, execution_series, intrabar_series, hierarchy_levels, minutes
        )
    )
    straddling = [bar for bar in bars if not _fits_one_slot(bar)]
    if straddling:
        first = min(straddling, key=lambda bar: bar.bar_start.value)
        reasons.append(
            f"{len(straddling)} bars of the execution or lower series straddle a 15-minute"
            f" spread cell (first: {first.series} at {first.bar_start}); the bars must fit one"
            " cell (D50 §4.2, §4.3 (3))"
        )
    blocks = _needed_blocks(config.run_interval, calendar, bars)
    no_period: list[UtcTime] = []
    no_cell: list[UtcTime] = []
    sealed_gap = False
    for moment in blocks:
        if spread_table.period_at(symbol, moment) is None:
            no_period.append(moment)
        elif spread_table.cell_at(symbol, moment) is None:
            if spread_table.in_sealed_part(symbol, moment):
                sealed_gap = True
            else:
                no_cell.append(moment)
    if no_period:
        reasons.append(
            f"{len(no_period)} spread cells of the run fall outside the periods of the spread"
            f" table {spread_table.ref.version_id} (first: {no_period[0]}) (D50 §4.3 (2))"
        )
    if no_cell:
        reasons.append(
            f"{len(no_cell)} spread cells of the run have no value in the spread table"
            f" {spread_table.ref.version_id} (first: {no_cell[0]}) (D50 §4.3 (4))"
        )
    if sealed_gap:
        # 封印の期間の欠けは、数も時刻も書かない（D50 第6.3.1節の B4）。
        reasons.append(
            "the sealed part of the spread table"
            f" {spread_table.ref.version_id} lacks a value the run needs (D50 §4.3 (4), §6.3.1 B4)"
        )
    return tuple(reasons)


def _read_bars(
    run: Interval,
    execution_series: ExecutionSeries | None,
    intrabar_series: IntrabarSeries | None,
    hierarchy_levels: Iterable[SeriesId],
    minutes: MinuteObservation | None,
) -> Iterator[Bar]:
    """run が読みうる記録のある足（執行足・解像度の階層の各段・MT5 経路の 1 分足）。

    run の区間と重なる足と、run の開始と同時に終わる足（最初の判断時点の参照価格の足）を含める。
    """
    window = Interval(start=run.start - _LOOKBACK, end=run.end)
    if execution_series is not None:
        probe = window.start - _TINY
        while True:
            key = execution_series.next_bar_key_after(probe)
            if key is None or key.bar_start >= run.end:
                break
            bar = execution_series.bar(key)
            if bar is not None and _touches_run(bar, run):
                yield bar
            probe = key.bar_start
    if intrabar_series is not None:
        for level in hierarchy_levels:
            for bar in intrabar_series.bars_in(level, window):
                if _touches_run(bar, run):
                    yield bar
    if minutes is not None:
        for bar in minutes.minute_bars_in(window):
            if _touches_run(bar, run):
                yield bar


def _touches_run(bar: Bar, run: Interval) -> bool:
    return bar.bar_start < run.end and not bar.bar_end < run.start


def _fits_one_slot(bar: Bar) -> bool:
    """足が 1 つのマス（UTC の 15 分の区切り 1 つ）に収まるか。"""
    return slot_block_of(bar.bar_start) == slot_block_of(bar.bar_end - _TINY)


def _needed_blocks(run: Interval, calendar: Calendar | None, bars: Iterable[Bar]) -> list[UtcTime]:
    """値が要るマスの区切りの開始の時刻（時刻の順。重なりなし）。

    run の区間のカレンダーの取引セッションと重なる区切りと、読みうる記録のある足の開始が入る区切り。
    """
    starts: dict[int, UtcTime] = {}
    if calendar is not None:
        for session in calendar.sessions(run):
            moment = _block_start(session.start)
            while moment < session.end:
                starts.setdefault(slot_block_of(moment), moment)
                moment = moment + SLOT_LENGTH
    for bar in bars:
        starts.setdefault(slot_block_of(bar.bar_start), _block_start(bar.bar_start))
    return [starts[block] for block in sorted(starts)]


def _block_start(moment: UtcTime) -> UtcTime:
    """時刻を含む UTC の 15 分の区切りの開始。"""
    value = moment.value
    floored = value.replace(minute=value.minute - value.minute % 15, second=0, microsecond=0)
    return UtcTime(floored)
