"""無記録の足から遠い時刻の評価を飛ばしても、表22 の行が変わらないこと（D65 第3.1節の 5）。

`read_resets` は、読み取りの状態が変わりうる時刻を順にたどり、準備不足が始まる時刻と読めるように
なる時刻を行にする。直す前は全部の時刻で状態を評価していた。その手順をこのファイルに参照実装として
残し（`_every_moment`）、人工の足で作った多くの入力で、行が 1 つも違わないことを確かめる。入力は
種を固定した乱数で作るので、毎回同じになる。

入力には、答えが食い違いやすい形を混ぜる。

- 無記録の足が続く・離れて並ぶ・データの開始前や終わりにある。
- 公開が遅れる（公開記録）。無記録の足の公開が、後の足より遅れることもある。
- 週末・短縮セッション・取引日単位の休場・夏時間の切り替え。1 分足の短い窓は、週明けにたどる
  本数の上限に当たって、窓が決まらない時刻がある。
- run の区間が、準備不足の途中で始まる・データの終わりより後まで続く。
"""

from __future__ import annotations

import random
from datetime import date, time, timedelta
from typing import Final

import pytest

from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.application.read_readiness import (
    ReadReset,
    SeriesReadTimes,
    _chunked_events,
    _Reader,
    read_resets,
)
from odyssey_fx.marketdata.domain.bar import Bar, BarKey
from odyssey_fx.marketdata.domain.readiness import ReadKind, ReadWindowSpec
from odyssey_fx.marketdata.domain.schedule import SeriesSchedule
from tests.fixtures.mt5 import market as m5
from tests.fixtures.synthetic import market

#: 夏時間の切り替え（2026-03-08）の翌週に、短縮セッションと取引日単位の休場を置く。
CALENDAR: Final = market.calendar(
    (
        market.closure(date(2026, 3, 9), time(10, 0), time(12, 0), note="短縮"),
        market.closure(date(2026, 3, 11), trading_day=True, note="取引日単位の休場"),
    )
)


def _utc(text: str) -> UtcTime:
    return UtcTime.parse(text)


def _span(start: str, end: str) -> Interval:
    return Interval(start=_utc(start), end=_utc(end))


#: 時間足ごとの、足を作る区間（どれも週末と夏時間の切り替えを含む）と、作る入力の数。1 分足は
#: 時刻の列を作る計算が重いので少なくする。
SPANS: Final = {
    "1m": (_span("2026-03-06T20:00:00Z", "2026-03-08T23:00:00Z"), 3),
    "15m": (_span("2026-03-05T00:00:00Z", "2026-03-11T00:00:00Z"), 12),
    "1h": (_span("2026-03-02T00:00:00Z", "2026-03-16T00:00:00Z"), 30),
    "4h_ny17": (_span("2026-02-23T00:00:00Z", "2026-03-30T00:00:00Z"), 8),
    "1d_ny17": (_span("2026-02-02T00:00:00Z", "2026-05-11T00:00:00Z"), 20),
}


def _every_moment(
    schedule: SeriesSchedule,
    spec: ReadWindowSpec,
    bars: tuple[Bar, ...],
    no_record: frozenset[UtcTime],
    run_interval: Interval,
    published: dict[BarKey, UtcTime],
) -> tuple[ReadReset, ...]:
    """直す前の手順の写し: 状態が変わりうる時刻の全部で、読み取りの状態を評価する。"""
    if not bars or not no_record:
        return ()

    def end_of(start: UtcTime) -> UtcTime:
        interval = schedule.timeframe_def.expected_interval(schedule.calendar, start)
        assert interval is not None
        return interval.end

    def published_at(key: BarKey, end: UtcTime) -> UtcTime:
        """公開記録の時刻か、無ければ予定の公開時刻（人工の足の `available_at` は足の終わり）。"""
        recorded = published.get(key)
        return schedule.scheduled_at(end) if recorded is None else recorded

    data_end = max(bars[-1].bar_end, *map(end_of, no_record), key=lambda value: value.value)
    last_moment = max(
        [schedule.scheduled_at(data_end)]
        + [published_at(BarKey(schedule.series, start), end_of(start)) for start in no_record]
        + [published_at(bar.key, bar.bar_end) for bar in bars],
        key=lambda value: value.value,
    )
    times = SeriesReadTimes.of(schedule, bars, no_record, published)
    assert times.last_moment == last_moment
    reader = _Reader(times, spec)
    lo = run_interval.start
    span = timedelta(days=7)
    while lo > reader.data_start:
        state = reader.state(lo)
        if not state.culprits and (state.readable or state.base is None):
            break
        lo = max(lo - span, reader.data_start, key=lambda value: value.value)
        span = span * 2
    out: list[ReadReset] = []
    first_seen: dict[UtcTime, UtcTime] = {}
    in_run = False
    for at in _chunked_events(reader, lo, last_moment):
        state = reader.state(at)
        if state.culprits:
            in_run = True
            for culprit in state.culprits:
                first_seen.setdefault(culprit, at)
            continue
        if in_run and state.readable:
            for culprit, since in first_seen.items():
                out.append(ReadReset(culprit, since, state.base, at))
            first_seen = {}
            in_run = False
        if not in_run and at > run_interval.end:
            break
    for culprit, since in first_seen.items():
        out.append(ReadReset(culprit, since, None, None))
    return tuple(
        sorted(
            (
                item
                for item in out
                if item.insufficient_from <= run_interval.end
                and (item.ready_at is None or item.ready_at > run_interval.start)
            ),
            key=lambda item: item.no_record_bar_start.value,
        )
    )


def _rows(
    schedule: SeriesSchedule,
    spec: ReadWindowSpec,
    bars: tuple[Bar, ...],
    no_record: frozenset[UtcTime],
    run_interval: Interval,
    published: dict[BarKey, UtcTime],
) -> tuple[ReadReset, ...]:
    """本番の手順（`_every_moment` と同じ引数）。"""
    times = SeriesReadTimes.of(schedule, bars, no_record, published)
    return read_resets(times, spec, run_interval)


def _spec(rng: random.Random, length: timedelta) -> ReadWindowSpec:
    kind = rng.choice((ReadKind.BARS, ReadKind.BARS, ReadKind.DURATION, ReadKind.LATEST))
    if kind is ReadKind.LATEST:
        return ReadWindowSpec(kind=kind)
    offset = rng.choice((0, 0, 1, 3))
    if kind is ReadKind.BARS:
        return ReadWindowSpec(kind=kind, bars=rng.randint(1, 20), exclude_latest_bars=offset)
    # 足の長さの倍数にも、足の途中で切れる長さにもなる。
    duration = length * rng.randint(1, 20) + length / rng.choice((1, 2, 4))
    return ReadWindowSpec(kind=kind, duration=duration, exclude_latest_bars=offset)


@pytest.mark.parametrize("timeframe_id", sorted(SPANS))
def test_rows_match_the_evaluation_of_every_moment(timeframe_id: str) -> None:
    rng = random.Random(f"D65-{timeframe_id}")
    definition = m5.TIMEFRAME_DEFS[timeframe_id]
    series = market.series(timeframe_id=timeframe_id)
    span, cases = SPANS[timeframe_id]
    every_bar = market.make_bars(series, definition, CALENDAR, span)
    length = definition.nominal_length
    rows = 0
    for _ in range(cases):
        no_record: set[UtcTime] = set()
        for _ in range(rng.randint(1, 5)):
            first = rng.randrange(len(every_bar))
            run_length = rng.randint(1, 4)
            no_record.update(bar.bar_start for bar in every_bar[first : first + run_length])
        # 無記録でも作られてもいない足（取得不足）。準備不足の理由には数えない。
        lost = {bar.bar_start for bar in rng.sample(every_bar, rng.choice((0, 0, 2)))}
        bars = tuple(
            bar for bar in every_bar if bar.bar_start not in no_record and bar.bar_start not in lost
        )
        delayed = rng.sample(every_bar, rng.choice((0, 0, 5, 20)))
        published = {bar.key: bar.bar_end + length * rng.randint(0, 40) / 8 for bar in delayed}
        schedule = SeriesSchedule(
            series=series,
            timeframe_def=definition,
            calendar=CALENDAR,
            normal_publication_delay=rng.choice((timedelta(0), length / 3, length * 2)),
        )
        # 足の途中でも始まり、データの終わりより後まで続くこともある。
        opening = rng.randrange(len(every_bar) * 2 // 3)
        closing = rng.randrange(opening, len(every_bar))
        run = Interval(
            start=every_bar[opening].bar_start + length * rng.randint(0, 7) / 8,
            end=every_bar[closing].bar_end + length * rng.randint(0, 80) / 8,
        )
        spec = _spec(rng, length)
        arguments = (schedule, spec, bars, frozenset(no_record), run, published)
        expected = _every_moment(*arguments)
        assert _rows(*arguments) == expected, (spec, run, sorted(map(str, no_record)))
        rows += len(expected)
    # 行の出ない入力ばかりを比べていないこと。
    assert rows > cases


# --- 手で求めた答え ---------------------------------------------------------------------


def _resets(
    timeframe_id: str,
    span: Interval,
    spec: ReadWindowSpec,
    no_record: UtcTime,
    published: dict[BarKey, UtcTime] | None = None,
) -> tuple[ReadReset, ...]:
    """`span` の足のうち `no_record` に始まる 1 本だけが無記録で、run が `span` と同じときの行。"""
    definition = m5.TIMEFRAME_DEFS[timeframe_id]
    series = market.series(timeframe_id=timeframe_id)
    schedule = SeriesSchedule(series=series, timeframe_def=definition, calendar=CALENDAR)
    bars = market.make_bars(series, definition, CALENDAR, span, skip_starts=[no_record])
    return _rows(schedule, spec, bars, frozenset({no_record}), span, published or {})


def test_a_no_record_bar_that_re_enters_the_window_makes_two_rows() -> None:
    """D06 第18.10節の例: 3 本窓・末尾 2 本除外では、間に読める期間を挟んで 2 行になる。

    1 時間足の 10〜11 時だけが無記録。11 時には基準の足として、13 時からは窓の足として読む。1 行目の
    後に、同じ無記録の足が窓に戻ってくるのを見落とさない。
    """
    day = "2026-03-04T"
    rows = _resets(
        "1h",
        _span(f"{day}00:00:00Z", f"{day}20:00:00Z"),
        ReadWindowSpec(kind=ReadKind.BARS, bars=3, exclude_latest_bars=2),
        _utc(f"{day}10:00:00Z"),
    )
    expected = (("10", "11", "11", "12"), ("10", "13", "15", "16"))
    assert rows == tuple(
        ReadReset(*(_utc(f"{day}{hour}:00:00Z") for hour in hours)) for hours in expected
    )


def test_a_read_that_never_recovers_has_no_ready_bar() -> None:
    """データの最後の 3 本のうち 1 本目が無記録なら、4 本窓は終わりまで読めない。"""
    day = "2026-03-04T"
    rows = _resets(
        "1h",
        _span(f"{day}00:00:00Z", f"{day}20:00:00Z"),
        ReadWindowSpec(kind=ReadKind.BARS, bars=4),
        _utc(f"{day}17:00:00Z"),
    )
    start, since = _utc(f"{day}17:00:00Z"), _utc(f"{day}18:00:00Z")
    assert rows == (ReadReset(start, since, None, None),)


def test_a_no_record_bar_still_waiting_for_its_publication_is_not_skipped() -> None:
    """公開待ちの無記録の足が窓の途中にある間に、次に危ない時刻を遅く見積もらない。

    1 時間足の 10〜11 時だけが無記録で、公開は足の終わりの 2 時間後。11 時と 12 時には、その足は
    もう 5 本窓の中にあるが、公開されていないので準備不足の理由にならない。準備不足は公開される
    13 時に始まる。窓の一番古い足でなく一番新しい足から先だけを見ると、この足を見落とす。
    run の終わりの 19 時までのデータでは、読めるようになる足の公開が届かないので、復帰は無い。
    """
    day = "2026-03-04T"
    series = market.series(timeframe_id="1h")
    definition = m5.TIMEFRAME_DEFS["1h"]
    hole = _utc(f"{day}10:00:00Z")
    span = _span(f"{day}00:00:00Z", f"{day}20:00:00Z")
    schedule = SeriesSchedule(
        series=series,
        timeframe_def=definition,
        calendar=CALENDAR,
        normal_publication_delay=timedelta(hours=2),
    )
    bars = market.make_bars(series, definition, CALENDAR, span, skip_starts=[hole])
    published: dict[BarKey, UtcTime] = {}
    arguments = (
        schedule,
        ReadWindowSpec(kind=ReadKind.BARS, bars=5),
        bars,
        frozenset({hole}),
        _span(f"{day}00:00:00Z", f"{day}19:00:00Z"),
        published,
    )
    rows = _rows(*arguments)
    assert [(row.no_record_bar_start, row.insufficient_from) for row in rows] == [
        (hole, _utc(f"{day}13:00:00Z"))
    ]
    assert rows == _every_moment(*arguments)


def test_a_moment_without_a_window_does_not_hide_an_older_no_record_bar() -> None:
    """窓が決まらない時刻の後で窓に入る、基準の足より古い無記録の足を見落とさない。

    1 分足の 5 本窓は、週明け（日曜 21:00）からの 4 本の間、たどる本数の上限に当たって決まらない。
    週明けの最初の足が無記録で、その公開が 21:04:30 まで遅れると、準備不足は、窓が決まってその足を
    含む 21:05 に始まり、窓から外れる 21:06 に終わる。
    """
    day = "2026-03-08T"
    first = _utc(f"{day}21:00:00Z")
    key = BarKey(series=market.series(timeframe_id="1m"), bar_start=first)
    rows = _resets(
        "1m",
        _span("2026-03-06T21:50:00Z", f"{day}21:15:00Z"),
        ReadWindowSpec(kind=ReadKind.BARS, bars=5),
        first,
        {key: _utc(f"{day}21:04:30Z")},
    )
    since, ready = _utc(f"{day}21:05:00Z"), _utc(f"{day}21:06:00Z")
    assert rows == (ReadReset(first, since, since, ready),)


def test_moments_away_from_the_no_record_bar_are_not_evaluated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """全部の時刻の評価に戻っていないこと（約 240 時間のうち、窓に入る前後の時刻だけ）。"""
    evaluated: list[UtcTime] = []
    state = _Reader.state

    def counted(self: _Reader, at: UtcTime) -> object:
        evaluated.append(at)
        return state(self, at)

    monkeypatch.setattr(_Reader, "state", counted)
    hole = _utc("2026-02-25T10:00:00Z")
    rows = _resets(
        "1h",
        _span("2026-02-16T00:00:00Z", "2026-03-02T00:00:00Z"),
        ReadWindowSpec(kind=ReadKind.BARS, bars=5),
        hole,
    )
    end = hole + timedelta(hours=1)
    # 始まりの 1 回、準備不足が始まってから読めるまでの 6 回（11〜16 時）だけ。
    assert evaluated == [
        _utc("2026-02-16T00:00:00Z"),
        *(end + timedelta(hours=hours) for hours in range(6)),
    ]
    assert rows == (ReadReset(hole, end, hole + timedelta(hours=5), end + timedelta(hours=5)),)
