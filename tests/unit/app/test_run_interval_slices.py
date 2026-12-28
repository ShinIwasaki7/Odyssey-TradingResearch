"""run の区間に要る足だけを切り出しても、全部の足を調べたのと答えが同じこと（D65 第3.2節の 10）。

直す前は、公開フィード・公開の記録（表20）・被覆の報告・換算の脚の 1 分足のどれも、run ごとに
系列の全部の足を先頭から調べるか、全部の足の索引を作っていた。その手順をこのファイルに参照実装
として残し、種を固定した乱数で作った人工の足と区間で、答えと並びが 1 つも違わないことを確かめる。

入力には、切り出しの端で食い違いやすい形を混ぜる。

- 週末をまたぐ。足が欠ける（1 本・続けて何本も）。最初の観測が足の始まりより遅い。
- 公開が遅れる: 系列の全部・1 本だけ何日も・記録がある足と無い足の混ざり・通常の公開予定の遅れ
  （公開記録の遅れと重なるときも）。
- run の区間の端が、足の始まり・終わり・公開の時刻とちょうど同じ・足の途中・週末の中。

答えが同じだけでは、全件の走査へ戻っても気づけない。だから、短い区間で足を読む回数も数える。
"""

from __future__ import annotations

import random
from collections.abc import Mapping
from dataclasses import replace
from datetime import timedelta
from typing import Final

import pytest

from odyssey_fx.app.conversion import _MinuteBars
from odyssey_fx.app.mt5_run import _series_report, publication_rows
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.application.mt5_observation import Mt5Observation
from odyssey_fx.marketdata.application.publication import (
    EVENT_ORDER,
    ExecutionBarComplete,
    ExecutionOpen,
    Publication,
    PublicationEvent,
    PublicationKind,
    ScheduledBoundary,
    bar_event_times,
    bars_in_reach,
    build_feed,
    scheduled_boundary_intervals,
)
from odyssey_fx.marketdata.application.snapshot_access import VerifiedPartitionBars
from odyssey_fx.marketdata.domain.access import AccessClass
from odyssey_fx.marketdata.domain.bar import Bar, BarCoverage, BarKey
from odyssey_fx.marketdata.domain.errors import MarketDataValueError
from odyssey_fx.marketdata.domain.integrity import IntegrityReport
from odyssey_fx.marketdata.domain.publication_log import PublicationLog, PublicationRecord
from odyssey_fx.marketdata.domain.schedule import SeriesSchedule
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.snapshot import PartitionId
from odyssey_fx.marketdata.domain.time_rule import TimeRuleTableRef, TimeRuleVariant
from tests.fixtures.backtest.conversion import CONVERSION_SNAPSHOT, minute_series
from tests.fixtures.mt5 import market as m5
from tests.fixtures.synthetic import market, snapshots
from tests.fixtures.synthetic.counted import CountedBars

CALENDAR: Final = market.calendar()
TICK: Final = timedelta(microseconds=1)
#: 足を作る区間（週末を 2 回またぐ）。
SPAN: Final = Interval(
    start=UtcTime.parse("2026-01-06T22:00:00Z"), end=UtcTime.parse("2026-01-20T22:00:00Z")
)
EXECUTION: Final = market.series(timeframe_id="15m")
NAMES: Final = ("15m", "1h", "4h_ny17", "1d_ny17")
TABLE: Final = TimeRuleTableRef(
    table_id="synthetic", version=1, sha256="a" * 64, variant=TimeRuleVariant.STANDARD
)


def _bars(rng: random.Random, timeframe_id: str) -> tuple[Bar, ...]:
    """欠けと、最初の観測が遅い足を混ぜた系列の足。"""
    definition = m5.TIMEFRAME_DEFS[timeframe_id]
    every = market.make_bars(market.series(timeframe_id=timeframe_id), definition, CALENDAR, SPAN)
    # 端の足は残す（どの系列の partition も、run の区間を覆えるようにする）。
    lost = set(rng.sample(range(1, len(every) - 1), len(every) // 12))
    hole = rng.randrange(1, len(every) - 4)
    lost.update(range(hole, hole + 3))
    made: list[Bar] = []
    for index, bar in enumerate(every):
        if index in lost:
            continue
        if rng.random() < 0.3:
            minutes = int((bar.bar_end - bar.bar_start) / timedelta(minutes=1))
            first = rng.choice((0, 1, minutes // 2, minutes - 1))
            coverage = BarCoverage(
                expected_minutes=minutes,
                recorded_minutes=rng.randint(1, minutes - first),
                first_observed_at=bar.bar_start + timedelta(minutes=first),
                last_observed_at=bar.bar_end - timedelta(minutes=1),
                time_rule_row=1,
            )
            bar = replace(bar, coverage=coverage)
        made.append(bar)
    return tuple(made)


def _log(
    rng: random.Random,
    bars_of: Mapping[SeriesId, tuple[Bar, ...]],
    schedules: Mapping[SeriesId, SeriesSchedule],
) -> PublicationLog | None:
    """公開記録（無い・空・一部の足だけ・全部の足）。予定の公開からの遅れは 0 から数日まで。"""
    share = rng.choice((None, 0.0, 0.05, 0.5, 1.0))
    if share is None:
        return None
    records: list[PublicationRecord] = []
    for series, bars in bars_of.items():
        scheduled = schedules[series].scheduled_at
        common = rng.choice((timedelta(0), timedelta(minutes=2), timedelta(hours=3)))
        for bar in bars:
            if rng.random() < share:
                late = timedelta(days=rng.randint(1, 6)) if rng.random() < 0.02 else common
                at = scheduled(bar.bar_end)
                records.append(PublicationRecord(bar.key, bar.bar_end, at, at + late))
    return PublicationLog(records=tuple(records))


def _schedules(delay: timedelta) -> dict[SeriesId, SeriesSchedule]:
    return {
        market.series(timeframe_id=name): SeriesSchedule(
            series=market.series(timeframe_id=name),
            timeframe_def=m5.TIMEFRAME_DEFS[name],
            calendar=CALENDAR,
            normal_publication_delay=delay,
        )
        for name in NAMES
    }


def _full_walk(
    bars_of: Mapping[SeriesId, tuple[Bar, ...]],
    schedules: Mapping[SeriesId, SeriesSchedule],
    run: Interval,
    published: Mapping[BarKey, UtcTime],
    internal: frozenset[SeriesId],
) -> tuple[PublicationEvent, ...]:
    """直す前の `build_feed` の写し: 系列の全部の足を調べてイベントを作り、並べる。"""
    events: list[PublicationEvent] = []
    for series in sorted(bars_of, key=str):
        if series in internal:
            continue
        for expected in scheduled_boundary_intervals(schedules[series], run):
            events.append(ScheduledBoundary(series, BarKey(series, expected.start), expected.end))
    for series in sorted(bars_of, key=str):
        if series in internal:
            continue
        for bar in bars_of[series]:
            recorded = published.get(bar.key)
            for kind, moment in bar_event_times(
                bar_end=bar.bar_end,
                first_observed_at=bar.first_observed_at,
                available_at=recorded
                if recorded is not None
                else schedules[series].scheduled_at(bar.bar_end),
                run_interval=run,
                is_execution=series == EXECUTION,
            ):
                if kind is PublicationKind.EXECUTION_BAR_COMPLETE:
                    events.append(ExecutionBarComplete(series, bar.key, moment))
                elif kind is PublicationKind.PUBLICATION:
                    events.append(Publication(series, bar.key, moment))
                else:
                    events.append(ExecutionOpen(series, bar.key, moment))
    return tuple(
        sorted(
            events,
            key=lambda event: (
                event.at.value,
                EVENT_ORDER.index(event.kind),
                (
                    str(event.series.symbol),
                    -int(schedules[event.series].timeframe_def.nominal_length.total_seconds()),
                    event.series.basis.value,
                ),
                str(event.bar_key.bar_start),
            ),
        )
    )


def _edge(
    rng: random.Random,
    bars_of: Mapping[SeriesId, tuple[Bar, ...]],
    published: Mapping[BarKey, UtcTime],
) -> UtcTime:
    """run の区間の端の候補: 足の始まり・終わり・公開の時刻のちょうど・そのすぐ隣・週末の中。"""
    if rng.random() < 0.1:
        return UtcTime.parse("2026-01-10T12:00:00Z")
    bar = rng.choice(bars_of[rng.choice(tuple(bars_of))])
    moment = rng.choice(
        (bar.bar_start, bar.bar_end, bar.first_observed_at, published.get(bar.key, bar.bar_end))
    )
    return moment + rng.choice((timedelta(0), timedelta(0), TICK, -TICK))


@pytest.mark.parametrize("seed", range(3))
def test_the_feed_and_its_rows_equal_the_full_walk(seed: int) -> None:
    rng = random.Random(f"D65-feed-{seed}")
    bars_of = {market.series(timeframe_id=name): _bars(rng, name) for name in NAMES}
    partition_bars = {
        PartitionId(series=series, access_class=AccessClass.RESEARCH_HISTORY): bars
        for series, bars in bars_of.items()
    }
    allowed = frozenset(partition_bars)
    snapshot = snapshots.readable_for(partition_bars)
    verified = VerifiedPartitionBars(snapshot, allowed, partition_bars, label="test")
    by_key = {bar.key: bar for bars in bars_of.values() for bar in bars}
    earliest = max(bars[0].bar_start for bars in bars_of.values())
    latest = min(bars[-1].bar_end for bars in bars_of.values())
    late = late_twice = sliced_away = runs = 0
    while runs < 15:
        delay = rng.choice((timedelta(0), timedelta(minutes=7), timedelta(hours=1)))
        schedules = _schedules(delay)
        log = _log(rng, bars_of, schedules)
        published = {} if log is None else {item.bar_key: item.available_at for item in log.records}
        ends = sorted((_edge(rng, bars_of, published), _edge(rng, bars_of, published)))
        # 両端がデータの端にちょうど合う区間も混ぜる。
        start = earliest if rng.random() < 0.1 else ends[0]
        end = latest if rng.random() < 0.1 else ends[1]
        if not (earliest <= start < end <= latest):
            continue
        runs += 1
        run = Interval(start=start, end=end)
        internal = frozenset(rng.sample(sorted(bars_of, key=str), rng.choice((0, 0, 1))))
        expected = _full_walk(bars_of, schedules, run, published, internal)
        feed = build_feed(
            snapshot,
            allowed,
            verified,
            schedules,
            run,
            execution_series=frozenset({EXECUTION}),
            publication_log=log,
            internal_series=internal,
        )
        assert feed.events == expected, (run, delay, internal)
        sliced = {
            series: bars_in_reach(bars, schedules[series], run, log)
            for series, bars in bars_of.items()
            if series not in internal
        }
        in_reach = {bar.key: bar for bars in sliced.values() for bar in bars}
        rows = publication_rows(feed, by_key, schedules, run)
        assert publication_rows(feed, in_reach, schedules, run) == rows
        before = [
            row for row in rows if row.bar_end < start and row.available_at > row.scheduled_at
        ]
        late += len(before)
        late_twice += len(before) if delay else 0
        sliced_away += len(by_key) - len(in_reach)
    # 区間の前に終わって中で公開される足（通常の遅れと公開記録の遅れが重なる物も）と、切り出しで
    # 外した足が、どれも入力に出ていること。
    assert late > 0 and late_twice > 0 and sliced_away > 0


def test_a_recorded_delay_on_top_of_the_normal_delay_stays_in_reach() -> None:
    """一番長い遅れは、予定の公開からではなく、足の終わりから数える。

    1 時間足の通常の遅れが 1 時間、公開記録の遅れがさらに 1 時間なら、公開は足の終わりの 2 時間後。
    12 時から始まる区間には、9 時に始まり 10 時に終わる足の公開（12 時ちょうど）が入る。
    """
    hour = timedelta(hours=1)
    series = market.series(timeframe_id="1h")
    schedule = _schedules(hour)[series]
    bars = market.make_bars(series, m5.TIMEFRAME_DEFS["1h"], CALENDAR, SPAN)
    log = PublicationLog(
        records=tuple(
            PublicationRecord(bar.key, bar.bar_end, bar.bar_end + hour, bar.bar_end + 2 * hour)
            for bar in bars
        )
    )
    assert log.longest_delay == 2 * hour
    noon = UtcTime.parse("2026-01-08T12:00:00Z")
    sliced = bars_in_reach(bars, schedule, Interval(start=noon, end=noon + 6 * hour), log)
    assert [bar.bar_start for bar in sliced] == [noon + n * hour for n in range(-3, 6)]


def test_a_publication_without_its_bar_is_an_error() -> None:
    """フィードと足の切り出しが食い違ったら、行を黙って落とさずに止まる。"""
    series = market.series(timeframe_id="1h")
    schedules = _schedules(timedelta(0))
    bar = _bars(random.Random("D65-missing"), "1h")[10]
    run = Interval(start=bar.bar_start, end=bar.bar_end)
    feed = [Publication(series, bar.key, bar.bar_end)]
    assert [row.bar_key for row in publication_rows(feed, {bar.key: bar}, schedules, run)] == [
        bar.key
    ]
    with pytest.raises(MarketDataValueError, match="was not handed over"):
        publication_rows(feed, {}, schedules, run)


def test_the_coverage_report_equals_the_report_of_the_filtered_bars() -> None:
    """被覆の報告は、区間の中に始まる足だけを渡したときと同じ（直す前の選び方の写しと比べる）。"""
    rng = random.Random("D65-coverage")
    observation = Mt5Observation.from_report(IntegrityReport(), TABLE)
    minute = market.series(timeframe_id="1m")
    partial = 0
    for name in NAMES:
        series = market.series(timeframe_id=name)
        bars = _bars(rng, name)
        for _ in range(40):
            ends = sorted((_edge(rng, {series: bars}, {}), _edge(rng, {series: bars}, {})))
            if ends[0] == ends[1]:
                continue
            interval = Interval(start=ends[0], end=ends[1])
            wanted = [bar for bar in bars if interval.start <= bar.bar_start < interval.end]
            report = _series_report(observation, series, minute, interval, bars)
            assert report == _series_report(observation, series, minute, interval, wanted)
            assert report.partial_bars == sum(
                bar.coverage is not None and not bar.coverage.is_fully_observed for bar in wanted
            )
            partial += report.partial_bars
    assert partial > 0


def test_the_conversion_minute_equals_the_last_bar_of_a_full_walk() -> None:
    """換算の脚の足: 終わりが時刻以下の最後の 1 分足（全件を後ろから調べた答えと同じ）。"""
    rng = random.Random("D65-minutes")
    span = Interval(
        start=UtcTime.parse("2026-01-09T20:00:00Z"), end=UtcTime.parse("2026-01-11T23:00:00Z")
    )
    series = minute_series(market.USDJPY)
    every = market.make_bars(series, m5.TF_1M, CALENDAR, span)
    bars = tuple(bar for bar in every if rng.random() < 0.7)
    minutes = _MinuteBars(series=series, snapshot_ref=CONVERSION_SNAPSHOT, bars=bars)
    moments = [span.start - timedelta(hours=1), span.start, span.end + timedelta(days=2)]
    for bar in rng.sample(every, 60):
        moments += [bar.bar_end, bar.bar_end + timedelta(seconds=30), bar.bar_end - TICK]
    for moment in moments:
        expected = next((bar for bar in reversed(bars) if bar.bar_end <= moment), None)
        assert minutes.last_ending_by(moment) is expected
    assert _MinuteBars(series, CONVERSION_SNAPSHOT, ()).last_ending_by(span.end) is None


def test_a_short_run_reads_only_the_bars_it_needs() -> None:
    """被覆の報告と換算の脚は、系列の全部の足を読まない（二分探索の分と、要る足だけ）。

    公開フィードと、バックテスト 1 本の結線の全体は `test_search_bar_surfaces.py` が数える。
    """
    series = minute_series(market.USDJPY)
    span = Interval(start=SPAN.start, end=SPAN.start + timedelta(days=2))
    bars = CountedBars(market.make_bars(series, m5.TF_1M, CALENDAR, span))
    assert len(bars) == 2 * 24 * 60
    searched = 2 * len(bars).bit_length()

    day = Interval(start=span.start + timedelta(hours=30), end=span.start + timedelta(hours=31))
    observation = Mt5Observation.from_report(IntegrityReport(), TABLE)
    _series_report(observation, series, series, day, bars)
    assert 60 <= bars.reads <= 60 + searched

    bars.reads = 0
    minutes = _MinuteBars(series=series, snapshot_ref=CONVERSION_SNAPSHOT, bars=bars)
    assert minutes.last_ending_by(day.start) is not None
    assert 0 < bars.reads <= searched
