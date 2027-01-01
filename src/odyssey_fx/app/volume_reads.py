"""出来高を読む入力が、run の中で読みうる足の範囲（D06 §10.5 の手順2b の「参照する範囲」）。

範囲は、run の開始の時点の読み取りが遡る一番古い足から、run の終わりの時点の読み取りの一番新しい足
まで。as-of ビューと同じ予定の計算（`expected_latest_bar_start`・`window_starts`）から求めるので、
履歴窓・末尾から除く本数・過去値へ遡る上限を含む。決められないときは、広い側（系列の最初の足から）
に倒す。
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Mapping

from odyssey_fx.backtest.application.volume_capability import VolumeBars
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.application.asof import window_starts
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.schedule import SeriesSchedule
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.strategy.compiler.compiled import InputPlan
from odyssey_fx.strategy.declarations.read_spec import BarsWindow, HistoryWindow, LatestAvailable
from odyssey_fx.strategy.runtime.ports import ResolvedBarsWindow

__all__ = ["volume_bars_of"]


def volume_bars_of(
    bars_of: Mapping[SeriesId, tuple[Bar, ...]], schedules: Mapping[SeriesId, SeriesSchedule]
) -> VolumeBars:
    """系列ごとの足（時刻順）と公開予定から、入力が読みうる足を返す関数を作る。"""

    def volume_bars(
        series: SeriesId, plan: InputPlan, run_interval: Interval
    ) -> tuple[Bar, ...] | None:
        bars, schedule = bars_of.get(series), schedules.get(series)
        if bars is None or schedule is None:
            return None
        newest = _newest_start(schedule, plan, run_interval.end)
        if newest is None:
            return ()
        oldest = _oldest_start(schedule, plan, run_interval.start)
        first = 0 if oldest is None else bisect_left(bars, oldest, key=lambda bar: bar.bar_start)
        after = bisect_right(bars, newest, key=lambda bar: bar.bar_start)
        return bars[first:after]

    return volume_bars


def _newest_start(schedule: SeriesSchedule, plan: InputPlan, at: UtcTime) -> UtcTime | None:
    """`at` までの読み取りで一番新しい足の開始（予定の足が 1 本も無ければ `None`）。"""
    base = schedule.expected_latest_bar_start(at)
    read = plan.read_spec
    if base is None or not isinstance(read, HistoryWindow) or not read.exclude_latest_bars:
        return base
    starts = window_starts(schedule, ResolvedBarsWindow(count=1), base, read.exclude_latest_bars)
    return base if starts is None else starts[0]


def _oldest_start(schedule: SeriesSchedule, plan: InputPlan, at: UtcTime) -> UtcTime | None:
    """`at` の時点の読み取りが遡る一番古い足の開始（決められなければ `None`）。"""
    base = schedule.expected_latest_bar_start(at)
    if base is None:
        return None
    read = plan.read_spec
    if isinstance(read, HistoryWindow):
        window, offset = plan.resolved_window, read.exclude_latest_bars
    elif isinstance(read, LatestAvailable):
        window = plan.resolved_max_lookback
        if window is None:
            return base
        # 過去値へ遡る上限の本数は、期待される最新足の 1 本手前から数える（D05 §6.9）。
        offset = 1 if isinstance(window, BarsWindow) else 0
    else:
        return None
    if window is None:
        return None
    if isinstance(window, BarsWindow):
        if not isinstance(window.count, int):  # pragma: no cover - InputPlan が拒否する
            return None
        starts = window_starts(schedule, ResolvedBarsWindow(count=window.count), base, offset)
    else:
        starts = window_starts(schedule, window, base, offset)
    return starts[-1] if starts else None
