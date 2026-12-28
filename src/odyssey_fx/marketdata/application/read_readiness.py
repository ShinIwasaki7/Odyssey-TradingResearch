"""読み取りの準備不足の期間（D06 §18.10 の表22、D03 §15.7。D12-112・D12-119・D12-127）。

全分無記録の足を必要とする読み取りは、その足の予定の公開時刻（遅延シナリオ込み）以後「準備不足」
（`WARMUP_INSUFFICIENT`）を返す（D03 §15.7）。本モジュールは、戦略が宣言した読み取りの窓（本数窓・
末尾から除く本数・経過時間の窓・最新足だけ。`ReadWindowSpec`）ごとに、

- 準備不足になる時刻（その無記録の足のせいで読み取りが初めて準備不足を返す時刻）と、
- 復帰する時刻（読み取りが実際に足を返すようになる時刻。後に続く無記録の足も考えた結果）

を、as-of ビューと同じ読み取りの条件（`window_starts`・期待される最新足・予定の公開時刻・公開記録
の時刻）から導く。人間の決定 D12-127「準備不足になる時刻と復帰する時刻は、実際の読み取り条件・
カレンダー・公開遅延に一致させ」（原文は D12 §0.1.30.1）による。経過時間の窓を本数に換算しない。

読み取りの状態が変わるのは、期待される最新足が変わる時刻（足の終わり）、無記録の足の予定の
公開時刻（公開記録があればその時刻）、作られた足が見えるようになる時刻だけなので、その時刻を
順にたどる。準備不足でない間は、次の無記録の足が窓に入りうる時刻まで評価を飛ばす（飛ばしてよい
理由は `_Reader.next_risk_at`。D65 第3.1節の 5）。
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from types import MappingProxyType

from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.application.asof import BarsWindow, DurationWindow, window_starts
from odyssey_fx.marketdata.domain.bar import Bar, BarKey
from odyssey_fx.marketdata.domain.readiness import ReadKind, ReadWindowSpec
from odyssey_fx.marketdata.domain.schedule import SeriesSchedule

__all__ = ["ReadReset", "SeriesReadTimes", "read_resets"]

_TINY = timedelta(microseconds=1)


@dataclass(frozen=True, slots=True)
class ReadReset:
    """表22 の 1 行の中身（系列と窓は呼び出し側が持つ）。

    不足期間 1 つに 1 行（D12-128）。同じ無記録の足でも、間に読める期間を挟めば別の行になる。
    """

    no_record_bar_start: UtcTime
    insufficient_from: UtcTime
    ready_bar_start: UtcTime | None
    ready_at: UtcTime | None


@dataclass(frozen=True, slots=True)
class _State:
    culprits: tuple[UtcTime, ...]
    readable: bool
    base: UtcTime | None
    #: 窓の一番古い足。基準の足か窓が決まらない時刻では `None`。
    oldest: UtcTime | None


def _expected_end(schedule: SeriesSchedule, start: UtcTime) -> UtcTime | None:
    interval = schedule.timeframe_def.expected_interval(schedule.calendar, start)
    return None if interval is None else interval.end


def _no_record_publication(
    schedule: SeriesSchedule, start: UtcTime, published: Mapping[BarKey, UtcTime]
) -> UtcTime:
    """無記録の足の予定の公開時刻（公開記録があればその時刻。D03 §15.7）。"""
    recorded = published.get(BarKey(series=schedule.series, bar_start=start))
    if recorded is not None:
        return recorded
    end = _expected_end(schedule, start)
    assert end is not None  # noqa: S101 - 期待足の開始だけを渡す
    return schedule.scheduled_at(end)


def _visible_from(
    schedule: SeriesSchedule, bar: Bar, published: Mapping[BarKey, UtcTime]
) -> UtcTime:
    """作られた足が見えるようになる時刻（as-of ビューの `_available_at`）。"""
    recorded = published.get(bar.key)
    if recorded is not None:
        return recorded
    scheduled = schedule.scheduled_at(bar.bar_end)
    return max(bar.available_at, scheduled, key=lambda value: value.value)


@dataclass(frozen=True, slots=True)
class SeriesReadTimes:
    """1 系列の全部の足が、いつ読めるようになるか（無記録の足がある系列だけに作る）。

    足と公開の時刻だけから決まり、run の区間にも読み取りの窓にもよらない。組ごとに 1 回だけ作り、
    その組の全部の run の表22 の計算（`read_resets`）に渡す（D65 第3.2節の 10）。
    """

    schedule: SeriesSchedule
    data_start: UtcTime
    #: 作られた足の開始 → その足が見えるようになる時刻。
    visible: Mapping[UtcTime, UtcTime]
    #: 全分無記録の足の開始 → その足の予定の公開時刻。
    no_record: Mapping[UtcTime, UtcTime]
    #: 無記録の足の（開始, 終わり）の列（古い順）。
    no_record_spans: tuple[tuple[UtcTime, UtcTime], ...]
    #: 読み取りの状態が変わりうる最後の時刻。
    last_moment: UtcTime

    @classmethod
    def of(
        cls,
        schedule: SeriesSchedule,
        bars: Sequence[Bar],
        no_record: frozenset[UtcTime],
        published: Mapping[BarKey, UtcTime] = MappingProxyType({}),
    ) -> SeriesReadTimes:
        """`bars` は系列の作られた足（時刻順。1 本以上）、`no_record` は全分無記録の足の開始
        （1 つ以上）、`published` は公開記録の時刻（遅延シナリオが無ければ空）。"""
        spans = sorted(
            (
                (start, end)
                for start in no_record
                if (end := _expected_end(schedule, start)) is not None
            ),
            key=lambda span: span[0].value,
        )
        data_end = max(
            [bars[-1].bar_end] + [end for _, end in spans], key=lambda value: value.value
        )
        visible = {bar.bar_start: _visible_from(schedule, bar, published) for bar in bars}
        hidden = {start: _no_record_publication(schedule, start, published) for start in no_record}
        return cls(
            schedule=schedule,
            data_start=bars[0].bar_start,
            visible=MappingProxyType(visible),
            no_record=MappingProxyType(hidden),
            no_record_spans=tuple(spans),
            last_moment=max(
                schedule.scheduled_at(data_end),
                *hidden.values(),
                *visible.values(),
                key=lambda value: value.value,
            ),
        )


class _Reader:
    """1 系列 × 1 窓の読み取りの条件（as-of ビューの `history`・`latest_available` と同じ）。"""

    def __init__(self, times: SeriesReadTimes, spec: ReadWindowSpec) -> None:
        self.times = times
        self.schedule = times.schedule
        self.data_start = times.data_start
        self.spec = spec

    def needed(self, base: UtcTime) -> tuple[tuple[UtcTime, ...], bool]:
        """基準の足から読む足（新しい順）と、窓がデータの開始前に及ぶか。"""
        spec = self.spec
        if spec.kind is ReadKind.LATEST:
            return (base,), base < self.data_start
        window: BarsWindow | DurationWindow
        if spec.kind is ReadKind.BARS:
            assert spec.bars is not None  # noqa: S101 - ReadWindowSpec の不変条件
            window = BarsWindow(spec.bars)
        else:
            assert spec.duration is not None  # noqa: S101 - ReadWindowSpec の不変条件
            window = DurationWindow(spec.duration)
        wanted = window_starts(self.schedule, window, base, spec.exclude_latest_bars)
        if wanted is None:
            return (), True
        return wanted, any(start < self.data_start for start in wanted)

    def state(self, at: UtcTime) -> _State:
        base = self.schedule.expected_latest_bar_start(at)
        if base is None:
            return _State(culprits=(), readable=False, base=None, oldest=None)
        wanted, before_data = self.needed(base)
        oldest = wanted[-1] if wanted else None
        checked = wanted if self.spec.kind is ReadKind.LATEST else (base, *wanted)
        culprits = tuple(
            sorted(
                {
                    start
                    for start in checked
                    if start >= self.data_start
                    and (published_at := self.times.no_record.get(start)) is not None
                    and published_at <= at
                },
                key=lambda value: value.value,
            )
        )
        if culprits or before_data or not wanted:
            return _State(culprits=culprits, readable=False, base=base, oldest=oldest)
        readable = all(
            (visible := self.times.visible.get(start)) is not None and visible <= at
            for start in wanted
        )
        return _State(culprits=(), readable=readable, base=base, oldest=oldest)

    def next_risk_at(self, state: _State) -> UtcTime | None:
        """準備不足が次に始まりうる一番早い時刻（もう始まらなければ `None`）。

        `state` は準備不足でない時刻の状態。その後の時刻に準備不足の理由になる無記録の足は、
        次の 2 つを両方満たす。

        - `state` の窓の一番古い足以後に始まる。時刻が進むと基準の足は新しい側にしか動かず、
          窓は基準の足から決まった本数か経過時間だけさかのぼるので、窓の古い端も新しい側に
          しか動かない。窓が決まらない時刻（`oldest` が `None`）では古い端が分からないので、
          データの開始以後とだけ言える（`state` が、それより前の足を理由に数えない）。
        - その時刻までに終わっている。基準の足は終わった足から選び、窓の足は基準の足以前。

        だから、1 つ目を満たす無記録の足のうち一番古い物の終わりより前に、準備不足は始まらない。
        """
        spans = self.times.no_record_spans
        first = bisect_left(
            spans,
            (self.data_start if state.oldest is None else state.oldest).value,
            key=lambda span: span[0].value,
        )
        return spans[first][1] if first < len(spans) else None


def _event_times(reader: _Reader, lo: UtcTime, hi: UtcTime) -> list[UtcTime]:
    """読み取りの状態が変わりうる時刻（`[lo, hi]`）。"""
    schedule = reader.schedule
    times: set[UtcTime] = {lo}
    for start in schedule.calendar.expected_bar_starts(
        schedule.timeframe_def, Interval(start=lo - timedelta(days=7), end=hi)
    ):
        end = _expected_end(schedule, start)
        candidates = (
            end,
            reader.times.no_record.get(start),
            reader.times.visible.get(start),
        )
        times.update(moment for moment in candidates if moment is not None and lo <= moment <= hi)
    return sorted(times, key=lambda value: value.value)


def _chunked_events(reader: _Reader, lo: UtcTime, hi: UtcTime) -> Iterator[UtcTime]:
    """`_event_times` を 30 日ずつ作って順に返す（snapshot の終わりまで一度に作らない）。"""
    cursor = lo
    step = timedelta(days=30)
    previous: UtcTime | None = None
    while cursor <= hi:
        upper = min(cursor + step, hi, key=lambda value: value.value)
        for moment in _event_times(reader, cursor, upper):
            if previous is not None and moment <= previous:
                continue
            previous = moment
            yield moment
        if upper == hi:
            return
        cursor = upper


def read_resets(
    times: SeriesReadTimes, spec: ReadWindowSpec, run_interval: Interval
) -> tuple[ReadReset, ...]:
    """1 系列 × 1 窓の表22 の行（D06 §18.10、D12-127）。

    run の準備に効く行だけを返す: 準備不足になる時刻が run の終わり以前で、復帰する時刻が run の
    始まりより後（または snapshot の終わりまで復帰しない）もの。run の開始前に起きて run の中まで
    影響するものも含める（D12-119）。
    """
    reader = _Reader(times, spec)
    # 開始: run の始まりで準備不足の途中なら、その準備不足が始まった所まで遡る。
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
    next_risk_at: UtcTime | None = lo
    for at in _chunked_events(reader, lo, times.last_moment):
        if not in_run:
            if next_risk_at is None or at > run_interval.end:
                break  # この後に始まる準備不足は無いか、run の終わりより後なので行にならない。
            if at < next_risk_at:
                continue
        state = reader.state(at)
        if state.culprits:
            in_run = True
            for culprit in state.culprits:
                first_seen.setdefault(culprit, at)
            continue
        if in_run and state.readable:
            for culprit, since in first_seen.items():
                out.append(
                    ReadReset(
                        no_record_bar_start=culprit,
                        insufficient_from=since,
                        ready_bar_start=state.base,
                        ready_at=at,
                    )
                )
            first_seen = {}
            in_run = False
        if not in_run:
            next_risk_at = reader.next_risk_at(state)
    for culprit, since in first_seen.items():
        out.append(
            ReadReset(
                no_record_bar_start=culprit,
                insufficient_from=since,
                ready_bar_start=None,
                ready_at=None,
            )
        )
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
