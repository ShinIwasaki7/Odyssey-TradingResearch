"""判断時点の as-of 読み取りと執行系列ビュー（D03 §6）。

`AsOfView` は「判断時刻 `at` の時点で知れる情報だけ」を返す。未来参照は構造的に不可能で、
すべての操作が `at` を必須にし、`available_at > at` の足は返さない（D03 §6.2）。

読める partition は構築時に固定する（D03 §6.1）。範囲外の系列・区間への要求は
`HoldoutAccessViolation`（構造エラー。入力欠損ではない）。承認されていない snapshot は
`SnapshotNotApproved` で拒否する（D03 §3.7.1 の3）。

`MarketDataView`（`strategy.runtime.ports`）と、`ExecutionSeries`・`IntrabarSeries`
（`backtest.application.ports`）のポート定義は、それぞれの利用側パッケージが定義する
（D01 §4）。定義がまだ存在しない段階なので import せず、D03 §6.2・§6.3 のメソッド名で
構造的に満たす（D01 §2.2 規則7）。

戦略ビューと執行系列ビューは**別インスタンス**にする（D03 §6.3）。執行系列は足の始値だけを
先に公開する段階（D03 §7.3）を持つため、戦略ビューには渡さない。
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from types import MappingProxyType
from typing import Final, Protocol, runtime_checkable

from odyssey_fx.common.money import Price
from odyssey_fx.common.reason import MissingInputReason
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.application.mt5_observation import Mt5Observation
from odyssey_fx.marketdata.application.snapshot_access import (
    FinalSources,
    PartitionedBars,
    ReadableSnapshot,
    readable_surface,
    require_readable_snapshot,
)
from odyssey_fx.marketdata.domain.bar import Bar, BarKey
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.errors import MarketDataValueError
from odyssey_fx.marketdata.domain.publication_log import PublicationLog
from odyssey_fx.marketdata.domain.schedule import SeriesSchedule
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.snapshot import PartitionId, SnapshotManifest
from odyssey_fx.marketdata.domain.timeframe_def import TimeframeDefinition

__all__ = [
    "AsOfView",
    "BarsWindow",
    "BarsWindowLike",
    "DurationWindow",
    "DurationWindowLike",
    "ExecutionSeriesView",
    "HistoryWindowLike",
    "IntrabarSeriesView",
    "MissingInput",
    "window_starts",
]

#: 予定上の足を先へ辿る上限の本数。開場中の足が1本も無いまま進む区間は休場であり、
#: 15分足ならおよそ52日ぶんに当たる。run 区間より長い休場は扱わないので、これを超えたら
#: 「次の予定は無い」として `None` を返す。
_SCHEDULE_PROBE_LIMIT: Final = 5000

#: 予定上の足をたどる計算の覚え書き（`_ScheduleWalk`）を持つ、時間足定義とカレンダーの組の数の
#: 上限。1 つの run が使う組は系列の時間足の数（数個）なので、テストで多くのカレンダーを作っても
#: 覚え書きが際限なく増えないための上限である。
_WALK_CACHE_SIZE: Final = 64


@dataclass(frozen=True, slots=True)
class MissingInput:
    """入力が得られなかったことと、その診断コード（D03 §6.2、D02 §8.3）。

    構造エラー（例外）とは区別する。戦略ランタイムが `on_missing`（見送り / 待機 /
    過去値使用 / 失敗）で扱う（上位設計書 §4.3.10）。
    """

    reason: MissingInputReason

    def __post_init__(self) -> None:
        if not isinstance(self.reason, MissingInputReason):
            raise MarketDataValueError("MissingInput.reason must be a MissingInputReason")


@runtime_checkable
class BarsWindowLike(Protocol):
    """本数で指定する履歴窓として受け取れる形（D03 §6.2 v1.5）。"""

    @property
    def count(self) -> int: ...


@runtime_checkable
class DurationWindowLike(Protocol):
    """経過時間で指定する履歴窓として受け取れる形（D03 §6.2 v1.5）。"""

    @property
    def duration(self) -> timedelta: ...


#: `history()` が受け取る履歴窓（D03 §6.2 v1.5、2026-09-22 の人間の決定）。
#:
#: 呼び出し側（戦略ランタイム）は `marketdata.application` を参照できない（契約 F2）。
#: 具体クラスを要求すると、両方を参照できる層で窓を言い換えるほかなくなるので、**構造**
#: （本数か経過時間を読み出せること）だけを要求する。下の `BarsWindow` /
#: `DurationWindow` は `marketdata` 自身が窓を組み立てるときの具体型である。
HistoryWindowLike = BarsWindowLike | DurationWindowLike


@dataclass(frozen=True, slots=True)
class BarsWindow:
    """本数で指定する履歴窓（上位設計書 §4.3.10）。

    `count` は必要本数を表す正の整数。揃わない場合に期間を短縮した計算へ暗黙に変更しない。
    """

    count: int

    def __post_init__(self) -> None:
        if isinstance(self.count, bool) or not isinstance(self.count, int):
            raise MarketDataValueError(f"BarsWindow.count must be an int, got {self.count!r}")
        if self.count < 1:
            raise MarketDataValueError(f"BarsWindow.count must be >= 1, got {self.count}")


@dataclass(frozen=True, slots=True)
class DurationWindow:
    """経過時間で指定する履歴窓（D03 §6.2）。

    末尾足の終了時刻を `at'` として、`bar_end` が `(at' - duration, at']` に入る足。範囲内の
    期待足がすべて必要で、データ開始前に及べば助走不足、全期間休場で空なら欠損として扱う
    （空履歴からの計算は許さない）。
    """

    duration: timedelta

    def __post_init__(self) -> None:
        if not isinstance(self.duration, timedelta):
            raise MarketDataValueError("DurationWindow.duration must be a timedelta")
        if self.duration <= timedelta(0):
            raise MarketDataValueError(f"DurationWindow.duration must be > 0, got {self.duration}")


def _no_record_of(
    snapshot: ReadableSnapshot, final_sources: FinalSources | None
) -> Mapping[SeriesId, frozenset[UtcTime]]:
    """全分無記録の足（D03 §15.7）。最終検証の run は並びが指す snapshot の分も合わせる。"""
    merged: dict[SeriesId, frozenset[UtcTime]] = {}
    sources = [snapshot]
    if final_sources is not None:
        sources.extend(final_sources.snapshots[name] for name in sorted(final_sources.snapshots))
    for source in sources:
        observation = Mt5Observation.from_snapshot(source)
        if observation is None:
            continue
        for series, starts in observation.no_record.items():
            merged[series] = merged.get(series, frozenset()) | starts
    return MappingProxyType(merged)


@dataclass(frozen=True, slots=True)
class AsOfView:
    """判断時点の as-of 読み取り（D03 §6）。

    `MarketDataView`（`strategy.runtime.ports`）を構造的に満たす。
    """

    snapshot: ReadableSnapshot
    allowed_partitions: frozenset[PartitionId]
    schedules: Mapping[SeriesId, SeriesSchedule]
    partition_bars: Mapping[PartitionId, Sequence[Bar]]
    publication_log: PublicationLog = PublicationLog()
    #: 最終検証の run だけが渡す、関所の最終評価の許可の並びと並びが指す snapshot（D09 §9.10.3
    #: の 4、要決定 R2-3 (a)）。研究履歴の partition は `snapshot` から、並びの partition は
    #: ここから読む。`None`（既定）なら封印の区分の partition は許可集合に入らない。
    final_sources: FinalSources | None = None
    _readable: PartitionedBars = field(init=False, repr=False, compare=False)
    _visibility: dict[SeriesId, _SeriesVisibility] = field(
        init=False, repr=False, compare=False, default_factory=dict
    )
    _no_record: Mapping[SeriesId, frozenset[UtcTime]] = field(
        init=False, repr=False, compare=False, default_factory=dict
    )

    def __post_init__(self) -> None:
        if not isinstance(self.publication_log, PublicationLog):
            raise MarketDataValueError("AsOfView.publication_log must be a PublicationLog")
        frozen = require_readable_snapshot(
            self.snapshot,
            self.allowed_partitions,
            label="AsOfView",
            partition_bars=self.partition_bars,
            final_sources=self.final_sources,
        )
        # 呼び出し元が渡した可変な mapping を保持したままにすると、構築時の照合をすり抜けた
        # 後で中身を差し替えられる（D03 §6.1）。不変な写しへ置き換える。
        #
        # 公開予定も同じ。通常遅延 5 分の予定でビューを作ったあと、元の辞書を遅延 0 の
        # 予定へ差し替えると、足の終了と同時にその足が見えてしまう（D03 §3.5・§6.2 の
        # 先読み禁止に反する）。`SeriesSchedule` 自体は frozen なので、値の差し替えだけを
        # 防げばよい。
        object.__setattr__(self, "partition_bars", frozen)
        object.__setattr__(self, "schedules", MappingProxyType(dict(self.schedules)))
        # 読み取り面（系列ごとに時刻順へ並べた足）も1度だけ作る。`partition_bars` と
        # `allowed_partitions` は上で固定したので、呼び出しごとに作り直しても同じものになる。
        # 作り直すと、1回の読み取りのたびに許可された全 partition の足を並べ直すことになる。
        object.__setattr__(
            self, "_readable", readable_surface(self.partition_bars, self.allowed_partitions)
        )
        object.__setattr__(self, "_visibility", {})
        # MT5 経路の全分無記録の足（D03 §15.7）。HistData の経路では空（従来の読み方のまま）。
        object.__setattr__(self, "_no_record", _no_record_of(self.snapshot, self.final_sources))

    @property
    def manifest(self) -> SnapshotManifest:
        """読んでいる snapshot の manifest。"""
        return self.snapshot.manifest

    def _is_no_record(self, series: SeriesId, bar_start: UtcTime) -> bool:
        """全分無記録の足（作られなかった足）か（D03 §15.7。MT5 経路だけ）。

        その足を必要とする読み取りは、どの操作でも「準備不足」（`WARMUP_INSUFFICIENT`）を返す
        （D12-84、日中の時間足も同じ。D12-90 (a)）。`INPUT_MISSING_OR_INVALID`・
        `LATEST_BAR_UNAVAILABLE` にしないのは、作られない足の公開を待つ経路（待機）に入れないため。
        判定は期待される足の列の中でだけ行うので、足の予定の公開時刻より前には現れない（未来を
        読まない）。
        """
        return bar_start in self._no_record.get(series, frozenset())

    # --- 内部 ---------------------------------------------------------------

    def _bars(self) -> PartitionedBars:
        """許可された partition の読み取り面（構築時に1度だけ作ったもの）。

        `partition_bars` と `allowed_partitions` は構築時に不変な写しへ置き換えてあるので、
        この読み取り面は呼び出しごとに組み立て直したものと同じ内容を持つ。
        """
        return self._readable

    def _schedule(self, series: SeriesId) -> SeriesSchedule:
        schedule = self.schedules.get(series)
        if schedule is None:
            raise MarketDataValueError(f"no publication schedule was supplied for {series}")
        return schedule

    def _available_at(self, bar: Bar) -> UtcTime:
        """その足が実際に利用可能になる時刻（D03 §3.5・§6.2）。

        下限は**通常の公開予定** `bar_end + normal_publication_delay`（D03 §3.5）である。
        正規化の段階では足自身の `available_at` を足の終了時刻に置くので、これを下限に
        しないと、通常遅延のある系列を「足の終了と同時に見える」と扱ってしまう。公開
        フィードは予定どおり遅らせるため、その差の窓で as-of ビューだけが先を読むことに
        なる（D03 §6.2 の「未来参照は構造的に不可能」に反する）。

        実現した公開記録（`PublicationLog`）があればそれを使う。記録は遅延シナリオの適用
        結果であり、遅延は非負なので（D03 §3.6）通常の公開予定を下回らない。下回る記録は
        設定の誤りなので構造エラーで拒否する。
        """
        scheduled = self._schedule(bar.series).scheduled_at(bar.bar_end)
        recorded = self.publication_log.available_at(bar.key)
        if recorded is None:
            return max(bar.available_at, scheduled, key=lambda value: value.value)
        if recorded < scheduled:
            raise MarketDataValueError(
                f"the publication log makes {bar.key} available at {recorded}, before its"
                f" scheduled time {scheduled}; delays are non-negative (D03 §3.5・§3.6)"
            )
        return recorded

    def _scheduled_end_passed(self, series: SeriesId, bar_start: UtcTime, at: UtcTime) -> bool:
        """足の予定の公開時刻が `at` 以前か（区間が終わるまで全分無記録とは決まらない。D03
        §15.7）。"""
        # 遅延シナリオを当てた公開時刻（公開記録）があればそれを使う（D03
        # §15.7「遅延シナリオ込み」）。
        recorded = self.publication_log.available_at(BarKey(series=series, bar_start=bar_start))
        if recorded is not None:
            return recorded <= at
        definition = self._schedule(series).timeframe_def
        interval = definition.expected_interval(self._schedule(series).calendar, bar_start)
        if interval is None:
            return False
        return self._schedule(series).scheduled_at(interval.end) <= at

    def _series_visibility(self, series: SeriesId) -> _SeriesVisibility:
        """系列の足と利用可能時刻の索引（系列ごとに初回の読み取りで1度だけ作る）。

        索引は `partition_bars`・`schedules`・`publication_log` だけから決まり、判断時刻には
        依らない。系列のすべての足の利用可能時刻を初回に求めるので、公開記録が通常の公開
        予定を下回る足（設定の誤り）があれば、その系列を初めて読む時点で従来どおり構造
        エラーになる。失敗した索引は保持しないので、次の読み取りでも同じエラーになる。
        """
        cached = self._visibility.get(series)
        if cached is not None:
            return cached
        bars = self._bars().require_series(series)
        built = _SeriesVisibility.build(bars, tuple(self._available_at(bar) for bar in bars))
        self._visibility[series] = built
        return built

    def _first_visible(self, series: SeriesId, bar_start: UtcTime, at: UtcTime) -> Bar | None:
        """`at` の時点で見えている、開始時刻が `bar_start` の足（時刻順で最初のもの）。"""
        return self._series_visibility(series).first_visible(bar_start, at)

    # --- 読み取り操作（D03 §6.2）-------------------------------------------

    def expected_latest_key(self, series: SeriesId, at: UtcTime) -> BarKey | None:
        """判断時刻に対し存在すべき最新足の鍵（D03 §6.2）。

        カレンダーと時間足定義から機械的に決まる。データが届いているかは見ない。
        期待される足が1本もない場合（データ開始前など）は `None`。
        """
        _require_utc(at, "expected_latest_key")
        schedule = self._schedule(series)
        start = schedule.expected_latest_bar_start(at)
        if start is None:
            return None
        return BarKey(series=series, bar_start=start)

    def publication_time(self, bar: Bar) -> UtcTime:
        """読める足の公開時刻（遅延シナリオを当てた実現の `available_at`。D03 §3.5・§3.6・§6.2）。

        価格を返さず、足の値も変えない。足を読む側が参照時点ごとに公開済みの足を自分で選ぶ
        ときに使う（研究ポリシー第 5 版の局面の付与。D24 §5.1・§5.2）。読める partition の外の足
        （範囲の外）は `HoldoutAccessViolation`（構造エラー。D03 §6.1）。
        """
        if not isinstance(bar, Bar):
            raise MarketDataValueError("publication_time requires a Bar")
        self._bars().require_covered(bar.series, bar.bar_start)
        return self._available_at(bar)

    def latest_available(self, series: SeriesId, at: UtcTime) -> Bar | MissingInput:
        """`available_at <= at` の足のうち、期待される最新足（D03 §6.2）。

        期待足が未到着なら `LATEST_BAR_UNAVAILABLE` を返す。**古い足へ黙って戻らない**。
        """
        _require_utc(at, "latest_available")
        expected = self.expected_latest_key(series, at)
        if expected is None:
            return MissingInput(MissingInputReason.WARMUP_INSUFFICIENT)
        bars_view = self._bars()
        if bars_view.starts_before_data(series, expected.bar_start):
            return MissingInput(MissingInputReason.WARMUP_INSUFFICIENT)
        if self._is_no_record(series, expected.bar_start):
            # 予定の公開時刻より前は、作られた足が未公開のときと同じ答え（未来を読まない。D03
            # §15.7）。
            if not self._scheduled_end_passed(series, expected.bar_start, at):
                return MissingInput(MissingInputReason.LATEST_BAR_UNAVAILABLE)
            return MissingInput(MissingInputReason.WARMUP_INSUFFICIENT)
        bars_view.require_covered(series, expected.bar_start)
        found = self._first_visible(series, expected.bar_start, at)
        if found is not None:
            return found
        return MissingInput(MissingInputReason.LATEST_BAR_UNAVAILABLE)

    def bar(self, series: SeriesId, bar_start: UtcTime, at: UtcTime) -> Bar | MissingInput:
        """指定した足（D03 §6.2）。`available_at > at` なら不可視。"""
        _require_utc(at, "bar")
        _require_utc(bar_start, "bar")
        if self._is_no_record(series, bar_start) and self._scheduled_end_passed(
            series, bar_start, at
        ):
            return MissingInput(MissingInputReason.WARMUP_INSUFFICIENT)
        self._bars().require_covered(series, bar_start)
        found = self._first_visible(series, bar_start, at)
        if found is not None:
            return found
        return MissingInput(MissingInputReason.INPUT_MISSING_OR_INVALID)

    def freshness(self, series: SeriesId, bar: Bar) -> UtcTime:
        """鮮度基準時刻（D03 §6.2）。確定足は `bar_end`。

        許容する古さ（`max_age`）の追加検査は戦略ランタイムが行い、ビューは基準時刻だけを
        返す（上位設計書 §4.3.10）。古い足が遅れて到着したから新鮮になった、とは扱わない。
        """
        if bar.series != series:
            raise MarketDataValueError(
                f"freshness() was given a bar of {bar.series} for series {series}"
            )
        return bar.bar_end

    def history(
        self,
        series: SeriesId,
        window: HistoryWindowLike,
        at: UtcTime,
        *,
        end_offset_bars: int = 0,
    ) -> tuple[Bar, ...] | MissingInput:
        """履歴窓を読む（D03 §6.2）。

        期待される最新足から `end_offset_bars` 本手前を末尾とし、本数窓なら `count` 本、
        経過時間窓なら末尾足の終了時刻から遡る範囲を返す。**窓内の期待足がすべて存在し
        利用可能でなければ** `INPUT_MISSING_OR_INVALID`。データ開始前を含めば
        `WARMUP_INSUFFICIENT`（欠損を削除して窓外の古い足を繰り上げることはしない）。
        """
        _require_utc(at, "history")
        _require_window(window)
        _require_offset(end_offset_bars, "history")
        expected = self.expected_latest_key(series, at)
        if expected is None:
            return MissingInput(MissingInputReason.WARMUP_INSUFFICIENT)
        # 基準の足（期待される最新足）が全分無記録で予定の公開時刻を過ぎていれば、末尾から除く
        # 本数があっても準備不足（D03 §15.7「窓か基準の足がその日足を含む」。D12-127）。
        if self._is_no_record(series, expected.bar_start) and self._scheduled_end_passed(
            series, expected.bar_start, at
        ):
            return MissingInput(MissingInputReason.WARMUP_INSUFFICIENT)
        return self._window_from(series, window, expected.bar_start, at, end_offset_bars)

    def history_ending_at(
        self,
        series: SeriesId,
        window: HistoryWindowLike,
        base_bar_start: UtcTime,
        at: UtcTime,
        *,
        end_offset_bars: int = 0,
    ) -> tuple[Bar, ...] | MissingInput:
        """基準の足を指定して読む履歴窓（D03 §6.2 v1.6）。

        `history` との違いは基準の求め方だけである。`history` は「`at` における期待される
        最新足」を基準にし、本操作は**呼び出し側が渡した足**を基準にする。`end_offset_bars`
        の適用は `history` とまったく同じで、基準の足から `end_offset_bars` 本手前が窓の
        末尾になる。待機していた評価が再開したとき、待機に入ったときに固定した足から同じ窓
        を読み直すための操作である（D05 §6.8 の手順4）。

        - 基準の足が `at` の時点で不可視なら `LATEST_BAR_UNAVAILABLE`。
        - `at` における期待される最新足より後の足を基準にしたら、未来参照なので構造エラー。
        """
        _require_utc(at, "history_ending_at")
        _require_utc(base_bar_start, "history_ending_at")
        _require_window(window)
        _require_offset(end_offset_bars, "history_ending_at")
        expected = self.expected_latest_key(series, at)
        if expected is None:
            return MissingInput(MissingInputReason.WARMUP_INSUFFICIENT)
        if expected.bar_start < base_bar_start:
            raise MarketDataValueError(
                f"history_ending_at() was asked for a window based on {base_bar_start}, after"
                f" the latest bar expected at {at} ({expected.bar_start}); that would read the"
                " future (D03 §6.2)"
            )
        bars_view = self._bars()
        if bars_view.starts_before_data(series, base_bar_start):
            return MissingInput(MissingInputReason.WARMUP_INSUFFICIENT)
        if self._is_no_record(series, base_bar_start):
            if not self._scheduled_end_passed(series, base_bar_start, at):
                return MissingInput(MissingInputReason.LATEST_BAR_UNAVAILABLE)
            return MissingInput(MissingInputReason.WARMUP_INSUFFICIENT)
        bars_view.require_covered(series, base_bar_start)
        if self._first_visible(series, base_bar_start, at) is None:
            return MissingInput(MissingInputReason.LATEST_BAR_UNAVAILABLE)
        return self._window_from(series, window, base_bar_start, at, end_offset_bars)

    def previous_available(
        self,
        series: SeriesId,
        before_bar_start: UtcTime,
        at: UtcTime,
        *,
        max_lookback: HistoryWindowLike,
    ) -> Bar | MissingInput:
        """指定した足の1本手前から古い側へたどり、最初に見つかった有効な足（D03 §6.2 v1.6）。

        過去値へ遡る欠損方針（`USE_PREVIOUS`、D05 §6.9）のための操作である。戦略側は
        カレンダーにも時間足定義にも到達できないので、前の足の開始時刻を自分で数えられない。

        - `max_lookback` が本数なら、予定上の足をその本数までたどる。
        - 経過時間なら、`at` からその時間だけさかのぼった範囲（足の終了時刻が
          `(at - duration, at]` に入る足。`history` の経過時間窓と同じ数え方）までたどる。
          **経過時間を本数へ直すのはビューの側**である。
        - 範囲に有効な足が無ければ `INPUT_MISSING_OR_INVALID`、見つかる前にデータ開始前へ
          及べば `WARMUP_INSUFFICIENT`。上限に既定値は置かない。
        """
        _require_utc(at, "previous_available")
        _require_utc(before_bar_start, "previous_available")
        _require_window(max_lookback)
        schedule = self._schedule(series)
        definition = schedule.timeframe_def
        bars_view = self._bars()
        visibility = self._series_visibility(series)
        remaining: int | None = None
        lower_bound: UtcTime | None = None
        if isinstance(max_lookback, BarsWindowLike):
            remaining = max_lookback.count
        else:
            lower_bound = at - max_lookback.duration
        probe = definition.boundaries(before_bar_start - timedelta(microseconds=1)).start
        for _ in range(_SCHEDULE_PROBE_LIMIT):
            interval = definition.expected_interval(schedule.calendar, probe)
            if interval is not None:
                if remaining is not None:
                    if remaining <= 0:
                        return MissingInput(MissingInputReason.INPUT_MISSING_OR_INVALID)
                    remaining -= 1
                elif lower_bound is not None and interval.end <= lower_bound:
                    return MissingInput(MissingInputReason.INPUT_MISSING_OR_INVALID)
                if bars_view.starts_before_data(series, interval.start):
                    return MissingInput(MissingInputReason.WARMUP_INSUFFICIENT)
                if self._is_no_record(series, interval.start) and self._scheduled_end_passed(
                    series, interval.start, at
                ):
                    # その足より古い足へ遡って返さない（D03 §15.7）。
                    return MissingInput(MissingInputReason.WARMUP_INSUFFICIENT)
                bars_view.require_covered(series, interval.start)
                found = visibility.last_visible(interval.start, at)
                if found is not None:
                    return found
            probe = definition.boundaries(probe - timedelta(microseconds=1)).start
        return MissingInput(MissingInputReason.INPUT_MISSING_OR_INVALID)  # pragma: no cover

    def _window_from(
        self,
        series: SeriesId,
        window: HistoryWindowLike,
        base_start: UtcTime,
        at: UtcTime,
        end_offset_bars: int,
    ) -> tuple[Bar, ...] | MissingInput:
        """基準の足から窓を切る（`history` と `history_ending_at` に共通の手順）。

        無記録の足が無い窓では、足ごとの検査を窓の両端の 1 本ずつで済ませる（D65 第3.1節の 1）。
        窓の足は新しい順に並び（同じ時刻が続くことはあっても、新しい側へは戻らない）、2 つの
        検査はどちらも 1 つの時刻との大小だけで決まるので、全部の足を調べたのと同じ答えになる。

        - データの開始前か（`PartitionedBars.starts_before_data`）は「最初の足の開始より前か」。
          一番古い足が開始前でなければ、それより新しい足も開始前でない。
        - 読んでよい範囲か（`PartitionedBars.require_covered`）は「最初の足の開始より前か、最後の
          足の終わり以後か」。前の半分は上で済んでいる。後の半分は、一番新しい足が最後の足の
          終わりより前なら、それより古い足も前である。一番新しい足が範囲の外なら、新しい順に
          調べても最初に当たるのはその足なので、構造エラーの型も文言も同じになる。
        """
        schedule = self._schedule(series)
        selected = window_starts(schedule, window, base_start, end_offset_bars)
        if selected is None:
            return MissingInput(MissingInputReason.WARMUP_INSUFFICIENT)
        if not selected:
            return MissingInput(MissingInputReason.INPUT_MISSING_OR_INVALID)
        wanted: tuple[UtcTime, ...] = selected

        bars_view = self._bars()
        no_record = self._no_record.get(series)
        # 無記録の足を含む窓だけは、理由の決まる順を変えないために全部の足を順に調べる。
        has_no_record = no_record is not None and not no_record.isdisjoint(wanted)
        for start in wanted if has_no_record else wanted[-1:]:
            # データ開始前に及ぶ窓は助走不足。分類の境界を越える要求（構造エラー）とは
            # 区別する（上位設計書 §4.3.10）。
            if bars_view.starts_before_data(series, start):
                return MissingInput(MissingInputReason.WARMUP_INSUFFICIENT)
            # 全分無記録の足を含む窓は準備不足（D03 §15.7、D12-84・D12-90 (a)）。ただしその足の
            # 予定の公開時刻より前は、未公開の足と同じく入力不足のまま（未来を読まない）。
            if self._is_no_record(series, start) and self._scheduled_end_passed(series, start, at):
                return MissingInput(MissingInputReason.WARMUP_INSUFFICIENT)
        for start in wanted if has_no_record else wanted[:1]:
            if self._is_no_record(series, start):
                # まだ公開されていない無記録の足。snapshot の範囲の中なので構造エラーにしない。
                return MissingInput(MissingInputReason.INPUT_MISSING_OR_INVALID)
            bars_view.require_covered(series, start)
        visibility = self._series_visibility(series)
        collected: list[Bar] = []
        for start in wanted:
            found = visibility.last_visible(start, at)
            if found is None:
                return MissingInput(MissingInputReason.INPUT_MISSING_OR_INVALID)
            collected.append(found)
        collected.reverse()  # 古い順に返す。
        return tuple(collected)


@dataclass(frozen=True, slots=True)
class _SeriesVisibility:
    """1系列の足を開始時刻で引く索引と、各足の利用可能時刻（as-of 読み取りの高速化）。

    従来は読み取りのたびに系列の全足を先頭から走査し、`available_at <= at` の足だけを
    残してから開始時刻で探していた。結果は「開始時刻が一致し、かつ `at` で見えている足」
    で決まるので、開始時刻で候補を引き、候補ごとに利用可能時刻を比べれば同じ足になる。

    同じ開始時刻の足が複数あるときの選び方も従来と揃える。時刻順の走査で最初に一致した
    足を返していた操作には `first_visible`、開始時刻から足への辞書（後の足が上書き）を
    使っていた操作には `last_visible` を使う。承認済み snapshot では開始時刻は系列内で
    一意なので、両者は同じ足を返す。

    利用可能時刻は非単調でありうる（遅延シナリオで古い足が後から公開される）ので、
    「見えている足は先頭からの連続区間」とは仮定しない。
    """

    candidates: Mapping[UtcTime, tuple[tuple[Bar, UtcTime], ...]]

    @classmethod
    def build(cls, bars: tuple[Bar, ...], available: tuple[UtcTime, ...]) -> _SeriesVisibility:
        grouped: dict[UtcTime, list[tuple[Bar, UtcTime]]] = {}
        for bar, available_at in zip(bars, available, strict=True):
            grouped.setdefault(bar.bar_start, []).append((bar, available_at))
        return cls(
            candidates=MappingProxyType(
                {start: tuple(entries) for start, entries in grouped.items()}
            )
        )

    def first_visible(self, bar_start: UtcTime, at: UtcTime) -> Bar | None:
        """`at` で見えている、開始時刻が `bar_start` の足のうち時刻順で最初のもの。"""
        for bar, available_at in self.candidates.get(bar_start, ()):
            if available_at <= at:
                return bar
        return None

    def last_visible(self, bar_start: UtcTime, at: UtcTime) -> Bar | None:
        """`at` で見えている、開始時刻が `bar_start` の足のうち時刻順で最後のもの。"""
        for bar, available_at in reversed(self.candidates.get(bar_start, ())):
            if available_at <= at:
                return bar
        return None


def _require_offset(end_offset_bars: int, operation: str) -> None:
    if isinstance(end_offset_bars, bool) or not isinstance(end_offset_bars, int):
        raise MarketDataValueError(
            f"{operation}() end_offset_bars must be an int, got {end_offset_bars!r}"
        )
    if end_offset_bars < 0:
        raise MarketDataValueError(
            f"{operation}() end_offset_bars must be >= 0, got {end_offset_bars}"
        )


def _require_utc(value: UtcTime, operation: str) -> None:
    if not isinstance(value, UtcTime):
        raise MarketDataValueError(f"{operation}() requires a UtcTime")


def _require_window(window: HistoryWindowLike) -> None:
    """履歴窓が受け取れる形であることを確かめる（D03 §6.2 v1.5）。

    構造だけを要求するので、具体クラスの `__post_init__` は通っていない。本数窓の本数が
    解決済みの正の整数であることは、ここで確かめる（未解決のパラメータ参照を既定値で
    埋めない）。
    """
    if isinstance(window, BarsWindowLike):
        count = window.count
        if isinstance(count, bool) or not isinstance(count, int):
            raise MarketDataValueError(
                f"history() window count must be a resolved int, got {count!r}"
            )
        if count < 1:
            raise MarketDataValueError(f"history() window count must be >= 1, got {count}")
        return
    if isinstance(window, DurationWindowLike):
        duration = window.duration
        if not isinstance(duration, timedelta):
            raise MarketDataValueError(
                f"history() window duration must be a timedelta, got {duration!r}"
            )
        if duration <= timedelta(0):
            raise MarketDataValueError(f"history() window duration must be > 0, got {duration}")
        return
    raise MarketDataValueError(
        f"history() window must expose a bar count or a duration, got {type(window).__name__}"
    )


def window_starts(
    schedule: SeriesSchedule,
    window: HistoryWindowLike,
    base_start: UtcTime,
    end_offset_bars: int,
) -> tuple[UtcTime, ...] | None:
    """基準の足から読む窓の期待足の開始時刻（新しい順。D03 §6.2）。

    データ開始前まで遡っても揃わなければ `None`（助走不足）。経過時間の窓が空（全期間休場）なら
    空のタプル。`history`・`history_ending_at` と、表22 の準備不足の時刻の計算（D12-127）が同じ
    関数を使う（読み取りの条件と記録を一致させる）。
    """
    walk = _walk_of(schedule, base_start)
    # 期待される足の開始時刻を新しい順に並べる。欠損を飛ばさず、期待どおりの並びを作る。
    expected_starts = _expected_starts_backwards(
        walk, base_start, _needed_bars(window, end_offset_bars)
    )
    if expected_starts is None:
        return None
    if end_offset_bars:
        if len(expected_starts) <= end_offset_bars:
            return None
        expected_starts = expected_starts[end_offset_bars:]
    if isinstance(window, BarsWindowLike):
        if len(expected_starts) < window.count:
            return None
        return expected_starts[: window.count]
    return _duration_selection(walk, expected_starts, window)


class _ScheduleWalk:
    """1 組の時間足定義とカレンダーで、予定上の足を古い側へたどる計算の覚え書き（D26 §2.2 の 3）。

    窓の期待足の開始時刻（`window_starts`）は、判断時点ごとに基準の足から古い側へ足を 1 本ずつ
    たどり、各足の取るべき区間（`TimeframeDefinition.expected_interval`）を求める。隣り合う判断
    時点の窓はほとんど同じ足をたどるので、従来は同じ答えを判断時点ごとに作り直していた（実データの
    run で単位ごとの時間の約 59%。D26 §1.4 の手順 0）。

    2 つの計算はどちらも時間足定義とカレンダー（どちらも不変の値）と時刻だけから決まる純粋な計算
    なので、時刻ごとに答えを覚えて引く。

    - 覚える答えは、従来と同じ関数を同じ引数で呼んだ結果そのもの（不変の値）である。
    - 呼ぶ順番は従来の走査のままで、覚えていない時刻だけを計算する。したがって、従来は計算しなかった
      時刻を先回りして計算することは無い。
    - 計算が例外を送出したら何も覚えず、そのまま送出する（次に同じ時刻を引いても同じ例外になる）。
    """

    __slots__ = ("_calendar", "_definition", "_intervals", "_previous")

    def __init__(self, definition: TimeframeDefinition, calendar: TradingCalendar) -> None:
        self._definition = definition
        self._calendar = calendar
        self._intervals: dict[UtcTime, Interval | None] = {}
        self._previous: dict[UtcTime, UtcTime] = {}

    def expected_interval(self, probe: UtcTime) -> Interval | None:
        """`probe` を含む足が実際に取るべき区間（`TimeframeDefinition.expected_interval`）。"""
        try:
            return self._intervals[probe]
        except KeyError:
            pass
        interval = self._definition.expected_interval(self._calendar, probe)
        self._intervals[probe] = interval
        return interval

    def previous_start(self, probe: UtcTime) -> UtcTime:
        """`probe` の直前の瞬間を含む整列上の足の開始時刻（1 本古い側の足）。"""
        try:
            return self._previous[probe]
        except KeyError:
            pass
        start = self._definition.boundaries(probe - timedelta(microseconds=1)).start
        self._previous[probe] = start
        return start


@lru_cache(maxsize=_WALK_CACHE_SIZE)
def _remembered_walk(definition: TimeframeDefinition, calendar: TradingCalendar) -> _ScheduleWalk:
    """時間足定義とカレンダーの組ごとに 1 つの覚え書き（等しい組は同じ答えを持つので共有する）。

    覚え書きはカレンダーや時間足定義の外に置く（`calendar._closure_interval_of` と同じく、不変の
    値型の中身を問い合わせの有無で変えないため）。
    """
    return _ScheduleWalk(definition, calendar)


class _DirectWalk:
    """覚えずに毎回計算するたどり方（型の誤りの入力のための、変更の前と同じ計算）。

    時刻を辞書の鍵にしないので、ハッシュできない値を渡されても、変更の前と同じ所で同じ例外になる。
    """

    __slots__ = ("_calendar", "_definition")

    def __init__(self, definition: TimeframeDefinition, calendar: TradingCalendar) -> None:
        self._definition = definition
        self._calendar = calendar

    def expected_interval(self, probe: UtcTime) -> Interval | None:
        return self._definition.expected_interval(self._calendar, probe)

    def previous_start(self, probe: UtcTime) -> UtcTime:
        return self._definition.boundaries(probe - timedelta(microseconds=1)).start


def _walk_of(schedule: SeriesSchedule, base_start: UtcTime) -> _ScheduleWalk | _DirectWalk:
    """`window_starts` の 1 回の呼び出しで使うたどり方。

    覚えた答えを使うのは、基準の時刻・時間足定義・カレンダーがどれも本来の型のときだけである。
    それ以外（型の誤り）は覚えずに毎回計算し、変更の前と同じ順に同じ計算をして同じ例外を送出する。
    """
    definition = schedule.timeframe_def
    calendar = schedule.calendar
    if (
        isinstance(base_start, UtcTime)
        and isinstance(definition, TimeframeDefinition)
        and isinstance(calendar, TradingCalendar)
    ):
        return _remembered_walk(definition, calendar)
    return _DirectWalk(definition, calendar)


def _needed_bars(window: HistoryWindowLike, end_offset_bars: int) -> int:
    """遡って探索する足の本数の上限。

    本数窓は必要本数そのもの、経過時間窓は窓の長さを名目長で割った概算に余裕を足した値
    （DST で足の長さが伸縮するため、概算にしかならない）。
    """
    if isinstance(window, BarsWindowLike):
        return window.count + end_offset_bars
    return end_offset_bars + 1  # 経過時間窓は `_duration_selection` が必要なだけ伸ばす。


def _expected_starts_backwards(
    walk: _ScheduleWalk | _DirectWalk, latest_start: UtcTime, count: int
) -> tuple[UtcTime, ...] | None:
    """期待される足の開始時刻を、新しい順に `count` 本ぶん返す。

    データ開始前まで遡って本数が揃わない場合は `None`（助走不足）。探索は高々 `count` の
    数十倍の境界までとし、長い休場が続いても終了する。
    """
    starts: list[UtcTime] = []
    probe = latest_start
    guard = max(count * 50, 500)
    for _ in range(guard):
        interval = walk.expected_interval(probe)
        if interval is not None:
            starts.append(interval.start)
            if len(starts) >= count:
                return tuple(starts)
        probe = walk.previous_start(probe)
    return None


def _duration_selection(
    walk: _ScheduleWalk | _DirectWalk,
    expected_starts: tuple[UtcTime, ...],
    window: DurationWindowLike,
) -> tuple[UtcTime, ...] | None:
    """経過時間窓に入る足の開始時刻を新しい順に返す（D03 §6.2）。

    末尾足の終了時刻を `at'` として、`bar_end` が `(at' - duration, at']` に入る足。範囲内の
    期待足をすべて集めるため、必要なだけ遡って期待足を追加する。データ開始前に及べば
    `None`（助走不足）。
    """
    if not expected_starts:  # pragma: no cover - 呼び出し側が空でないことを保証する
        return ()
    last_interval = walk.expected_interval(expected_starts[0])
    if last_interval is None:  # pragma: no cover - 期待足なので必ず存在する
        return ()
    lower_bound = last_interval.end - window.duration

    selected: list[UtcTime] = []
    probe = expected_starts[0]
    guard = 100000
    for _ in range(guard):
        interval = walk.expected_interval(probe)
        if interval is not None:
            if interval.end <= lower_bound:
                return tuple(selected)
            selected.append(interval.start)
        probe = walk.previous_start(probe)
    return None  # pragma: no cover - guard に達するほど長い窓は使わない


@dataclass(frozen=True, slots=True)
class ExecutionSeriesView:
    """執行系列のビュー（D03 §6.3）。

    `ExecutionSeries`（`backtest.application.ports`）を同じ snapshot から構造的に満たす。
    戦略ビューとは**別インスタンス**で、足の始値だけを先に公開する段階（D03 §7.3）を持つ
    ため戦略側には渡さない。

    `schedule` は**予定上の足**を答えるために持つ。注文の約定候補は予定から決めるので
    （D06 §5.3）、実ファイルに足があるかどうかを候補選択に混ぜない。
    """

    snapshot: ReadableSnapshot
    series: SeriesId
    allowed_partitions: frozenset[PartitionId]
    partition_bars: Mapping[PartitionId, Sequence[Bar]]
    schedule: SeriesSchedule
    #: 最終検証の run だけが渡す（`AsOfView.final_sources` と同じ。D09 §9.10.3 の 4）。
    final_sources: FinalSources | None = None
    _series_bars: tuple[Bar, ...] | None = field(
        init=False, repr=False, compare=False, default=None
    )
    _starts: tuple[datetime, ...] = field(init=False, repr=False, compare=False, default=())
    _by_start: Mapping[UtcTime, Bar] = field(
        init=False, repr=False, compare=False, default_factory=dict
    )

    def __post_init__(self) -> None:
        if not isinstance(self.series, SeriesId):
            raise MarketDataValueError("ExecutionSeriesView.series must be a SeriesId")
        if not isinstance(self.schedule, SeriesSchedule):
            raise MarketDataValueError("ExecutionSeriesView.schedule must be a SeriesSchedule")
        if self.schedule.series != self.series:
            raise MarketDataValueError(
                f"ExecutionSeriesView of {self.series} was given a schedule for"
                f" {self.schedule.series}"
            )
        # 戦略側のビューと同じ関門を通す。執行系列だけ検査が緩いと、manifest に無い
        # partition を渡して未記録のデータを読む経路が残ってしまう。
        frozen = require_readable_snapshot(
            self.snapshot,
            self.allowed_partitions,
            label="ExecutionSeriesView",
            partition_bars=self.partition_bars,
            final_sources=self.final_sources,
        )
        object.__setattr__(self, "partition_bars", frozen)
        # 系列の足（時刻順）と、開始時刻で引く索引を1度だけ作る。系列が許可された partition
        # に無い場合は構築時には失敗させず、従来どおり最初の読み取りで構造エラーにする。
        readable = readable_surface(frozen, self.allowed_partitions)
        if self.series in readable.series():
            bars = readable.require_series(self.series)
            by_start: dict[UtcTime, Bar] = {}
            for bar in bars:
                by_start.setdefault(bar.bar_start, bar)  # 時刻順で最初の足（従来の走査と同じ）
            object.__setattr__(self, "_series_bars", bars)
            object.__setattr__(self, "_starts", tuple(bar.bar_start.value for bar in bars))
            object.__setattr__(self, "_by_start", MappingProxyType(by_start))

    @property
    def manifest(self) -> SnapshotManifest:
        """読んでいる snapshot の manifest。"""
        return self.snapshot.manifest

    def _bars(self) -> tuple[Bar, ...]:
        if self._series_bars is None:
            # 系列が許可された partition に無い。従来と同じ構造エラーを送出する。
            return PartitionedBars(self.partition_bars, self.allowed_partitions).require_series(
                self.series
            )
        return self._series_bars

    def bar(self, bar_key: BarKey) -> Bar | None:
        """執行足そのもの（D03 §6.3）。

        執行モデルは足内約定を解決するために高値・安値・終値を必要とするので、ここでは
        `available_at` による遮蔽を行わない。足の始値だけが先に処理可能になる段階は、
        公開フィードの `ExecutionOpen` と `ExecutionBarComplete` の順序が表す（D03 §7.3）。
        """
        if bar_key.series != self.series:
            raise MarketDataValueError(
                f"ExecutionSeriesView of {self.series} was asked for {bar_key.series}"
            )
        self._bars()  # 系列が読めなければ従来どおり構造エラー。
        return self._by_start.get(bar_key.bar_start)

    def open_of(self, bar_key: BarKey) -> Price | None:
        """執行足の始値（D03 §6.3）。足がなければ `None`。"""
        found = self.bar(bar_key)
        return None if found is None else found.open

    def next_bar_key_after(self, moment: UtcTime) -> BarKey | None:
        """`moment` より後に始まる最初の執行足の鍵（D03 §6.3）。

        注文の約定候補を選ぶために使う。実ファイルの欠損を候補選択に使わないよう、足が
        存在しない区間は飛ばさず `None` を返す判断は呼び出し側（受付層）が行う。
        """
        _require_utc(moment, "next_bar_key_after")
        bars = self._bars()
        # 足は開始時刻の昇順なので、`moment < bar_start` を満たす最初の足を二分探索で引く。
        index = bisect_right(self._starts, moment.value)
        return bars[index].key if index < len(bars) else None

    def next_scheduled_open_after(self, moment: UtcTime) -> BarKey | None:
        """`moment` より後に始まる最初の**予定上の**執行足の鍵（D03 §6.3）。

        カレンダーと時間足定義だけから決める。実ファイルに足があるかどうかは見ない。
        注文の約定候補はこの操作で選ぶ（D06 §5.3 の「実ファイルの欠損を候補選択に
        使わない」）。実在する足から選ぶと、休場でない区間で足が1本欠けているだけで候補が
        先へずれ、データの欠損が受付結果を変えてしまう。

        休場が続く区間は飛ばして次の開場中の足を返す。`_SCHEDULE_PROBE_LIMIT` 本ぶん進んでも
        開場中の足が無ければ `None`（run 区間より長い休場は扱わない）。
        """
        _require_utc(moment, "next_scheduled_open_after")
        definition = self.schedule.timeframe_def
        probe = definition.boundaries(moment).end
        for _ in range(_SCHEDULE_PROBE_LIMIT):
            interval = definition.expected_interval(self.schedule.calendar, probe)
            if interval is not None and moment < interval.start:
                return BarKey(series=self.series, bar_start=interval.start)
            probe = definition.boundaries(probe).end
        return None


@dataclass(frozen=True, slots=True)
class IntrabarSeriesView:
    """下位足の供給（D06 §7.4）。解像度階層が2段以上のときだけ使う。

    `IntrabarSeries`（`backtest.application.ports`）を構造的に満たす。読めるのは許可された
    partition の足だけで、関門は `PartitionedBars` が持つ（D03 §6.1）。足を選んで渡すのは
    `app.composition`（結線）で、どの足が区間に収まるかはここが決める（D01 §4）。
    """

    bars: Mapping[SeriesId, tuple[Bar, ...]]
    #: 系列ごとの足の開始時刻（`bars` と同じ並び）。二分探索の索引で、構築時に1度だけ作る。
    _starts: Mapping[SeriesId, tuple[datetime, ...]] = field(
        init=False, repr=False, compare=False, default_factory=dict
    )

    def __post_init__(self) -> None:
        # 二分探索は足が開始時刻の昇順に並んでいることを前提にする。読み出し層
        # （`PartitionedBars`）が並べているが、崩れていれば間違った足を黙って返すことになるので、
        # 構築時に1度だけ確かめ、崩れていれば止める（同じ開始時刻が並ぶことは妨げない）。
        frozen = MappingProxyType(dict(self.bars))
        starts: dict[SeriesId, tuple[datetime, ...]] = {}
        for series, bars in frozen.items():
            values = tuple(bar.bar_start.value for bar in bars)
            for index in range(1, len(values)):
                if values[index] < values[index - 1]:
                    raise MarketDataValueError(
                        f"the bars of {series} are not in ascending order of bar_start"
                        f" ({bars[index].bar_start} follows {bars[index - 1].bar_start});"
                        " the intrabar series needs them sorted (D06 §7.4)"
                    )
            starts[series] = values
        object.__setattr__(self, "bars", frozen)
        object.__setattr__(self, "_starts", MappingProxyType(starts))

    def bars_in(self, series: SeriesId, interval: Interval) -> tuple[Bar, ...]:
        """区間に**収まる**下位足（D06 §7.4）。

        開始時刻が区間の始まり以上・区間の終わり未満の足を二分探索で切り出し、その中で終わりが
        区間の終わり以下の足を返す。足は開始時刻の昇順で、終わりは開始より後（`Interval`）なので、
        開始が区間の終わり以上の足は区間に収まらない。返す足と並びは、全件を先頭から走査して
        「始まりが区間の始まり以上かつ終わりが区間の終わり以下」で選ぶのと同じである。
        """
        bars = self.bars.get(series, ())
        starts = self._starts.get(series, ())
        low = bisect_left(starts, interval.start.value)
        high = bisect_left(starts, interval.end.value, lo=low)
        return tuple(bar for bar in bars[low:high] if bar.bar_end <= interval.end)
