"""窓の検査を両端の足だけで済ませても、読み取りの答えが変わらないこと（D65 第3.1節の 1）。

`AsOfView.history`・`history_ending_at` は、窓の足について「データの開始前か」と「読んでよい範囲
か」を調べる。直す前は窓の全部の足を順に調べていた。その手順をこのファイルに参照実装として残し
（`_EveryBarView`）、人工の足で作った多くの読み取りで、返す足・準備不足と欠けの理由・構造エラーの
型と文言が 1 つも違わないことを確かめる。入力は種を固定した乱数で作るので、毎回同じになる。

入力には、答えが食い違いやすい形を混ぜる。

- 期待足の欠け、週末・短縮セッション・取引日単位の休場・夏時間の切り替え。
- 本数窓と経過時間窓、末尾から除く本数、基準の足を指定した窓（待機から再開した評価の読み方）。
- 公開の遅れ（後の足より遅れて公開される足がある）。
- 全分無記録の足。予定の公開時刻の前と後、読める範囲の外にある物も入れる。
- データの開始前に及ぶ窓と、読める範囲の終わりを越える窓。
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Callable
from datetime import date, time, timedelta
from functools import partial
from types import MappingProxyType
from typing import Final

import pytest

from odyssey_fx.common.reason import MissingInputReason
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.application.asof import (
    AsOfView,
    BarsWindow,
    DurationWindow,
    HistoryWindowLike,
    MissingInput,
    window_starts,
)
from odyssey_fx.marketdata.application.snapshot_access import PartitionedBars
from odyssey_fx.marketdata.domain.access import AccessClass
from odyssey_fx.marketdata.domain.bar import Bar, BarKey
from odyssey_fx.marketdata.domain.publication_log import PublicationLog, PublicationRecord
from odyssey_fx.marketdata.domain.schedule import SeriesSchedule
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.snapshot import PartitionId
from tests.fixtures.mt5 import market as m5
from tests.fixtures.synthetic import market, snapshots

#: 夏時間の切り替え（2026-03-08）の翌週に、短縮セッションと取引日単位の休場を置く。
CALENDAR: Final = market.calendar(
    (
        market.closure(date(2026, 3, 9), time(10, 0), time(12, 0), note="短縮"),
        market.closure(date(2026, 3, 11), trading_day=True, note="取引日単位の休場"),
    )
)

WARMUP: Final = MissingInput(MissingInputReason.WARMUP_INSUFFICIENT)
MISSING: Final = MissingInput(MissingInputReason.INPUT_MISSING_OR_INVALID)


def _utc(text: str) -> UtcTime:
    return UtcTime.parse(text)


def _span(start: str, end: str) -> Interval:
    return Interval(start=_utc(start), end=_utc(end))


#: 時間足ごとの、足を作る区間。どれも週末と夏時間の切り替えを含む。
SPANS: Final = {
    "1m": _span("2026-03-06T20:00:00Z", "2026-03-08T23:00:00Z"),
    "15m": _span("2026-03-06T12:00:00Z", "2026-03-09T20:00:00Z"),
    "1h": _span("2026-03-05T00:00:00Z", "2026-03-13T00:00:00Z"),
    "4h_ny17": _span("2026-02-26T00:00:00Z", "2026-03-20T00:00:00Z"),
    "1d_ny17": _span("2026-02-02T00:00:00Z", "2026-04-27T00:00:00Z"),
}


class _EveryBarView(AsOfView):
    """直す前の手順の写し: 窓の全部の足を、新しい順に 1 本ずつ調べる。"""

    def _window_from(
        self,
        series: SeriesId,
        window: HistoryWindowLike,
        base_start: UtcTime,
        at: UtcTime,
        end_offset_bars: int,
    ) -> tuple[Bar, ...] | MissingInput:
        selected = window_starts(self._schedule(series), window, base_start, end_offset_bars)
        if selected is None:
            return WARMUP
        if not selected:
            return MISSING
        bars_view = self._bars()
        for start in selected:
            if bars_view.starts_before_data(series, start):
                return WARMUP
            if self._is_no_record(series, start) and self._scheduled_end_passed(series, start, at):
                return WARMUP
        for start in selected:
            if self._is_no_record(series, start):
                return MISSING
            bars_view.require_covered(series, start)
        visibility = self._series_visibility(series)
        collected: list[Bar] = []
        for start in selected:
            found = visibility.last_visible(start, at)
            if found is None:
                return MISSING
            collected.append(found)
        collected.reverse()
        return tuple(collected)


def _views(
    schedule: SeriesSchedule,
    bars: tuple[Bar, ...],
    no_record: frozenset[UtcTime] = frozenset(),
    published: dict[BarKey, tuple[UtcTime, UtcTime]] | None = None,
) -> tuple[AsOfView, AsOfView]:
    """同じ入力から作った、今のビューと、直す前の手順のビュー。

    `published` は足の鍵から（足の終わり, 公開時刻）への対応。無記録の足は、本物では検査報告から
    ビューが読み取る。ここでは多くの配置を短い時間で作るため、読み取った後の対応を直接置く（検査報告
    からの読み取りは `test_window_starts_memo.py` が確かめる）。
    """
    series = schedule.series
    partition_bars = {PartitionId(series=series, access_class=AccessClass.RESEARCH_HISTORY): bars}
    snapshot = snapshots.readable_for(partition_bars)
    log = PublicationLog(
        tuple(
            PublicationRecord(
                bar_key=key,
                bar_end=bar_end,
                scheduled_at=schedule.scheduled_at(bar_end),
                available_at=available_at,
            )
            for key, (bar_end, available_at) in (published or {}).items()
        )
    )

    def make(kind: type[AsOfView]) -> AsOfView:
        view = kind(
            snapshot=snapshot,
            allowed_partitions=frozenset(partition_bars),
            schedules={series: schedule},
            partition_bars=partition_bars,
            publication_log=log,
        )
        object.__setattr__(view, "_no_record", MappingProxyType({series: no_record}))
        return view

    return make(AsOfView), make(_EveryBarView)


def _outcome(call: Callable[[], object]) -> object:
    """呼び出しの答え。例外は型の名前と文言を答えにする。"""
    try:
        return call()
    except Exception as error:  # noqa: BLE001 - 例外の型と文言そのものを比べる
        return (type(error).__name__, str(error))


def _label(answer: object) -> str:
    """答えの種類（作った入力が、どの種類も十分に含むことを確かめるため）。"""
    if isinstance(answer, MissingInput):
        return answer.reason.name
    if isinstance(answer, tuple) and answer and isinstance(answer[0], str):
        return answer[0]
    return "BARS"


def _window(rng: random.Random, length: timedelta) -> HistoryWindowLike:
    if rng.random() < 0.6:
        return BarsWindow(rng.randint(1, 20))
    # 足の長さの倍数にも、足の途中で切れる長さにもなる。
    return DurationWindow(length * rng.randint(1, 20) + length / rng.choice((1, 2, 4)))


@pytest.mark.parametrize("timeframe_id", sorted(SPANS))
def test_reads_match_the_check_of_every_bar(timeframe_id: str) -> None:
    rng = random.Random(f"D65-window-{timeframe_id}")
    definition = m5.TIMEFRAME_DEFS[timeframe_id]
    series = market.series(timeframe_id=timeframe_id)
    span = SPANS[timeframe_id]
    length = definition.nominal_length
    every_bar = market.make_bars(series, definition, CALENDAR, span)
    seen: Counter[str] = Counter()
    for case in range(20):
        # 半分は無記録の足が無い（HistData の経路と同じ）。読める範囲の終わりより後にも置く。
        no_record: set[UtcTime] = set()
        for _ in range(rng.randint(1, 4) if case % 2 else 0):
            first = rng.randrange(len(every_bar))
            no_record.update(bar.bar_start for bar in every_bar[first : first + rng.randint(1, 3)])
        # 取得できなかった足（無記録と違い、範囲の中で足が見つからない）。
        lost = {bar.bar_start for bar in rng.sample(every_bar, rng.choice((0, 0, 3)))}
        first, last = rng.randint(0, 10), len(every_bar) - rng.randint(0, len(every_bar) // 3)
        bars = tuple(
            bar
            for bar in every_bar[first:last]
            if bar.bar_start not in no_record and bar.bar_start not in lost
        )
        schedule = SeriesSchedule(
            series=series,
            timeframe_def=definition,
            calendar=CALENDAR,
            normal_publication_delay=rng.choice((timedelta(0), length / 3)),
        )
        published = {
            bar.key: (
                bar.bar_end,
                schedule.scheduled_at(bar.bar_end) + length * rng.randint(0, 24) / 8,
            )
            for bar in rng.sample(every_bar, rng.choice((0, 10, 30)))
        }
        view, every_bar_view = _views(schedule, bars, frozenset(no_record), published)
        for _ in range(30):
            # 足の終わりちょうど・足の途中・開始前と、読める範囲を過ぎた時刻。
            at = rng.choice(every_bar).bar_end + length * rng.randint(-8, 24) / 8
            base = rng.choice(every_bar).bar_start
            latest = view.expected_latest_key(series, at)
            if latest is not None and rng.random() < 0.7:
                base = latest.bar_start
            window, offset = _window(rng, length), rng.choice((0, 0, 1, 4))
            for name, arguments in (
                ("history", (series, window, at)),
                ("history_ending_at", (series, window, base, at)),
            ):
                answer, expected = (
                    _outcome(partial(getattr(target, name), *arguments, end_offset_bars=offset))
                    for target in (view, every_bar_view)
                )
                assert answer == expected, (name, window, offset, at, base)
                seen[_label(expected)] += 1
    # どの種類の答えも、たまたま 1 件ではなく含まれていること。
    for label in (
        "BARS",
        MissingInputReason.WARMUP_INSUFFICIENT.name,
        MissingInputReason.INPUT_MISSING_OR_INVALID.name,
        "HoldoutAccessViolation",
    ):
        assert seen[label] >= 20, seen


# --- 手で求めた答え（1 時間足。2026-03-04 は水曜で、休場は無い）-----------------------------

HOURLY: Final = market.series()
HOURLY_SCHEDULE: Final = SeriesSchedule(
    series=HOURLY, timeframe_def=market.TF_1H, calendar=CALENDAR
)


def _at(hour: int) -> UtcTime:
    return _utc(f"2026-03-04T{hour:02d}:00:00Z")


def _hourly(first_hour: int, end_hour: int, *absent: int) -> tuple[Bar, ...]:
    """`first_hour` 時から `end_hour` 時までの 1 時間足（`absent` 時に始まる足は作らない）。"""
    return market.make_bars(
        HOURLY,
        market.TF_1H,
        CALENDAR,
        Interval(start=_at(first_hour), end=_at(end_hour)),
        skip_starts=[_at(hour) for hour in absent],
    )


def _hours(answer: object) -> list[int]:
    assert isinstance(answer, tuple)
    return [bar.bar_start.value.hour for bar in answer]


def test_a_window_past_the_readable_range_names_the_newest_bar() -> None:
    """読めるのは 2 時から 10 時まで。13 時の 5 本窓（8〜12 時）は、12 時の足で止まる。"""
    view, _ = _views(HOURLY_SCHEDULE, _hourly(2, 10))
    answer = _outcome(lambda: view.history(HOURLY, BarsWindow(5), _at(13)))
    assert answer == (
        "HoldoutAccessViolation",
        f"{_at(12)} lies outside the readable range of {HOURLY} [{_at(2)}, {_at(10)});"
        " the surrounding partition was not granted to this view (D03 §6.1)",
    )
    # 末尾の 3 本を除けば、窓は 5〜9 時で範囲の中に収まる。
    kept = view.history(HOURLY, BarsWindow(5), _at(13), end_offset_bars=3)
    assert _hours(kept) == [5, 6, 7, 8, 9]


def test_a_window_reaching_before_the_data_is_a_warmup_even_past_the_range() -> None:
    """窓の両端が範囲の外なら、構造エラーではなく準備不足が先に決まる（直す前と同じ順）。"""
    view, _ = _views(HOURLY_SCHEDULE, _hourly(2, 10))
    assert view.history(HOURLY, BarsWindow(12), _at(13)) == WARMUP
    # 一番古い足がちょうど最初の足（2 時）なら読める。1 本多いと準備不足。
    assert _hours(view.history(HOURLY, BarsWindow(8), _at(10))) == [2, 3, 4, 5, 6, 7, 8, 9]
    assert view.history(HOURLY, BarsWindow(9), _at(10)) == WARMUP


def test_a_no_record_bar_keeps_the_order_of_the_checks() -> None:
    """無記録の足を含む窓は、新しい順に全部の足を調べた答えになる。"""
    # 読めるのは 2 時から 10 時まで。無記録の足の公開は 20 時なので、13 時にはまだ決まらない。
    late = (_at(12), _at(20))
    # 11 時の足が無記録: 先に当たる 12 時の足が範囲の外なので、構造エラー。
    key = BarKey(series=HOURLY, bar_start=_at(11))
    view, _ = _views(HOURLY_SCHEDULE, _hourly(2, 10), frozenset({_at(11)}), {key: late})
    answer = _outcome(lambda: view.history(HOURLY, BarsWindow(5), _at(13)))
    assert _label(answer) == "HoldoutAccessViolation"
    # 11 時の足が窓の一番新しい足: 範囲を調べる前に、入力の欠け。
    assert view.history(HOURLY, BarsWindow(4), _at(13), end_offset_bars=1) == MISSING
    # 公開時刻を過ぎれば、どちらも準備不足。
    assert view.history(HOURLY, BarsWindow(12), _at(20)) == WARMUP


def test_a_middle_no_record_bar_is_missing_until_it_is_due() -> None:
    """窓の両端が作られた足でも、間の無記録の足（6 時）を見落とさない。"""
    key = BarKey(series=HOURLY, bar_start=_at(6))
    view, _ = _views(
        HOURLY_SCHEDULE, _hourly(2, 12, 6), frozenset({_at(6)}), {key: (_at(7), _at(9))}
    )
    assert view.history(HOURLY, BarsWindow(4), _at(8)) == MISSING  # 窓は 4〜7 時
    assert view.history(HOURLY, BarsWindow(4), _at(9)) == WARMUP  # 窓は 5〜8 時
    assert _hours(view.history(HOURLY, BarsWindow(4), _at(11))) == [7, 8, 9, 10]


def test_a_missing_middle_bar_is_found_without_a_no_record_bar() -> None:
    """両端だけを調べても、間の足の欠け（6 時）と公開の遅れ（7 時）は、足を引くときに見つかる。"""
    key = BarKey(series=HOURLY, bar_start=_at(7))
    view, _ = _views(HOURLY_SCHEDULE, _hourly(2, 12, 6), published={key: (_at(8), _at(11))})
    assert view.history(HOURLY, BarsWindow(4), _at(9)) == MISSING  # 窓は 5〜8 時
    assert view.history(HOURLY, BarsWindow(2), _at(10)) != MISSING  # 窓は 8〜9 時
    assert view.history(HOURLY, BarsWindow(3), _at(10)) == MISSING  # 7 時の足が未公開
    assert _hours(view.history(HOURLY, BarsWindow(4), _at(11))) == [7, 8, 9, 10]


def test_only_the_ends_are_checked_without_a_no_record_bar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """窓の長さに比例する検査に戻っていないこと（窓の両端で 1 回ずつ）。"""
    checked: list[tuple[str, int]] = []

    def record(name: str) -> None:
        original = getattr(PartitionedBars, name)

        def counted(self: PartitionedBars, series: SeriesId, moment: UtcTime) -> object:
            checked.append((name, moment.value.hour))
            return original(self, series, moment)

        monkeypatch.setattr(PartitionedBars, name, counted)

    record("starts_before_data")
    record("require_covered")
    view, _ = _views(HOURLY_SCHEDULE, _hourly(0, 22))
    assert _hours(view.history(HOURLY, BarsWindow(20), _at(21))) == list(range(1, 21))
    assert checked == [("starts_before_data", 1), ("require_covered", 20)]
