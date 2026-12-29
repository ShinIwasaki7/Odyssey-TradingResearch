"""取引カレンダーの単体テスト（D03 §3.4・§11）。

確かめること:

- 週の開閉が現地の日曜 17:00 から金曜 17:00 であり、土日は UTC の曜日判定ではなく
  この宣言から導かれる。
- 宣言した休場が取引セッションから取り除かれる。
- 存在すべき足の列が、休場と短縮セッションを織り込んだものになる。
"""

from __future__ import annotations

import dataclasses
from datetime import date, time
from typing import Any

import pytest

from odyssey_fx.common import canonical
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.calendar import (
    ClosureRule,
    OpeningRule,
    TradingCalendar,
    WeeklyMoment,
)
from odyssey_fx.marketdata.domain.errors import MarketDataValueError
from tests.fixtures.synthetic import market

WEEK = Interval(
    start=UtcTime.parse("2026-01-12T00:00:00Z"), end=UtcTime.parse("2026-01-20T00:00:00Z")
)


# --- 週の開閉 ---------------------------------------------------------------


def test_the_market_is_open_on_a_weekday() -> None:
    assert market.calendar().is_open(UtcTime.parse("2026-01-14T12:00:00Z"))


def test_the_market_is_closed_on_saturday() -> None:
    assert not market.calendar().is_open(UtcTime.parse("2026-01-17T12:00:00Z"))


def test_the_week_opens_at_new_york_17_00_on_sunday() -> None:
    """冬時間の日曜 17:00 は 22:00Z（上位設計書 §4.3.13）。"""
    calendar = market.calendar()
    assert not calendar.is_open(UtcTime.parse("2026-01-18T21:59:59Z"))
    assert calendar.is_open(UtcTime.parse("2026-01-18T22:00:00Z"))


def test_the_week_closes_at_new_york_17_00_on_friday() -> None:
    calendar = market.calendar()
    assert calendar.is_open(UtcTime.parse("2026-01-16T21:59:59Z"))
    assert not calendar.is_open(UtcTime.parse("2026-01-16T22:00:00Z"))


def test_sessions_split_the_week_at_the_weekend() -> None:
    sessions = market.calendar().sessions(WEEK)
    assert len(sessions) == 2
    assert sessions[0].end == UtcTime.parse("2026-01-16T22:00:00Z")
    assert sessions[1].start == UtcTime.parse("2026-01-18T22:00:00Z")


# --- 休場を適用する前の週の開場区間 -----------------------------------------


def test_the_weekly_session_spans_from_sunday_open_to_friday_close() -> None:
    """`weekly_session_at` は週の開閉だけで決まる区間を返す（D03 §3.4）。"""
    session = market.calendar().weekly_session_at(UtcTime.parse("2026-01-14T12:00:00Z"))

    assert session is not None
    assert session.start == UtcTime.parse("2026-01-11T22:00:00Z")
    assert session.end == UtcTime.parse("2026-01-16T22:00:00Z")


def test_the_weekly_session_ignores_a_declared_holiday() -> None:
    """宣言した休場は取り除かない。週末とそれ以外を分けるための操作だからである。

    `sessions()` は休場で週を割るので、祝日をまたぐかどうかと週末をまたぐかどうかを
    区別できない。週末持ち越し禁止の判定（D06 §5.3）はこの操作を使う。
    """
    calendar = market.calendar(
        closures=[market.closure(date(2026, 1, 14), time(9, 0), time(12, 0), note="祝日")]
    )

    session = calendar.weekly_session_at(UtcTime.parse("2026-01-14T12:00:00Z"))

    assert session is not None
    assert session.start == UtcTime.parse("2026-01-11T22:00:00Z")
    assert session.end == UtcTime.parse("2026-01-16T22:00:00Z")
    # 休場そのものは `sessions()` と `is_open()` には効き続ける。
    assert not calendar.is_open(UtcTime.parse("2026-01-14T15:00:00Z"))


def test_there_is_no_weekly_session_on_saturday() -> None:
    assert market.calendar().weekly_session_at(UtcTime.parse("2026-01-17T12:00:00Z")) is None


def test_the_weekly_session_ends_before_the_friday_close() -> None:
    """区間は半開である。金曜 17:00 ちょうどは次の週にも属さない。"""
    calendar = market.calendar()

    assert calendar.weekly_session_at(UtcTime.parse("2026-01-16T21:59:59Z")) is not None
    assert calendar.weekly_session_at(UtcTime.parse("2026-01-16T22:00:00Z")) is None


def test_the_weekly_session_requires_a_utc_time() -> None:
    with pytest.raises(MarketDataValueError):
        market.calendar().weekly_session_at("2026-01-14T12:00:00Z")  # type: ignore[arg-type]


# --- 宣言した休場 -----------------------------------------------------------


def test_sessions_cover_a_window_spanning_many_weeks() -> None:
    """探索範囲は窓の長さから決まる（D03 §3.4 の公開 API）。

    固定日数で探索すると、長い窓の後半にある週がまるごと抜け落ちる。30日の窓なら
    5つの週セッションが返らなければならない。
    """
    long_window = Interval(
        start=UtcTime.parse("2026-01-05T00:00:00Z"),
        end=UtcTime.parse("2026-02-04T00:00:00Z"),
    )
    sessions = market.calendar().sessions(long_window)
    assert len(sessions) == 5
    # 窓全体を覆い、隙間なく昇順に並ぶ。
    assert sessions[0].start == long_window.start
    assert sessions[-1].end == long_window.end
    for earlier, later in zip(sessions, sessions[1:], strict=False):
        assert earlier.end < later.start


def test_sessions_cover_a_window_spanning_a_full_year() -> None:
    """さらに長い窓でも欠落しない（週は年に約52回ある）。"""
    year = Interval(
        start=UtcTime.parse("2026-01-05T00:00:00Z"),
        end=UtcTime.parse("2027-01-04T00:00:00Z"),
    )
    sessions = market.calendar().sessions(year)
    assert len(sessions) >= 52


def test_is_open_still_holds_for_a_single_instant_probe() -> None:
    """1瞬間の問い合わせでも、窓の長さから決まる探索範囲が正しく働く。"""
    calendar = market.calendar()
    assert calendar.is_open(UtcTime.parse("2026-06-10T12:00:00Z"))
    assert not calendar.is_open(UtcTime.parse("2026-06-13T12:00:00Z"))


def test_a_declared_whole_day_closure_removes_that_day() -> None:
    calendar = market.calendar(
        closures=(ClosureRule(local_date=date(2026, 1, 14), covers_whole_day=True, note="休場"),)
    )
    assert not calendar.is_open(UtcTime.parse("2026-01-14T12:00:00Z"))
    assert calendar.is_open(UtcTime.parse("2026-01-13T12:00:00Z"))


def test_a_declared_partial_closure_shortens_the_session() -> None:
    calendar = market.calendar(
        closures=(market.closure(date(2026, 1, 14), time(13, 0), time(17, 0)),)
    )
    # 現地 13:00 は冬時間で 18:00Z。
    assert calendar.is_open(UtcTime.parse("2026-01-14T17:59:59Z"))
    assert not calendar.is_open(UtcTime.parse("2026-01-14T18:00:00Z"))
    assert calendar.is_open(UtcTime.parse("2026-01-14T22:00:00Z"))


def test_closures_are_normalized_into_a_canonical_order() -> None:
    """休場の宣言順は同値性に影響しない（ダイジェストが宣言順に左右されないため）。"""
    first = market.closure(date(2026, 1, 14), time(13, 0), time(17, 0))
    second = market.closure(date(2026, 1, 15), time(13, 0), time(17, 0))
    assert market.calendar(closures=(first, second)) == market.calendar(closures=(second, first))


# --- 存在すべき足 -----------------------------------------------------------


def test_expected_daily_bar_starts_exclude_the_weekend() -> None:
    starts = market.calendar().expected_bar_starts(market.TF_1D_NY17, WEEK)
    assert [str(start) for start in starts] == [
        "2026-01-12T22:00:00Z",
        "2026-01-13T22:00:00Z",
        "2026-01-14T22:00:00Z",
        "2026-01-15T22:00:00Z",
        "2026-01-18T22:00:00Z",
        "2026-01-19T22:00:00Z",
    ]


def test_expected_hourly_bar_starts_skip_a_declared_closure() -> None:
    calendar = market.calendar(
        closures=(market.closure(date(2026, 1, 14), time(13, 0), time(15, 0)),)
    )
    window = Interval(
        start=UtcTime.parse("2026-01-14T17:00:00Z"),
        end=UtcTime.parse("2026-01-14T22:00:00Z"),
    )
    starts = {str(start) for start in calendar.expected_bar_starts(market.TF_1H, window)}
    # 現地 13:00〜15:00 は 18:00Z〜20:00Z。その2本は存在しない。
    assert "2026-01-14T18:00:00Z" not in starts
    assert "2026-01-14T19:00:00Z" not in starts
    assert "2026-01-14T17:00:00Z" in starts
    assert "2026-01-14T20:00:00Z" in starts


# --- 構築時の検査 -----------------------------------------------------------


def test_a_whole_day_closure_must_not_carry_times() -> None:
    with pytest.raises(MarketDataValueError, match="must not carry start/end"):
        ClosureRule(local_date=date(2026, 1, 14), covers_whole_day=True, start=time(1, 0))


def test_a_partial_closure_requires_start_before_end() -> None:
    with pytest.raises(MarketDataValueError, match="start < end"):
        ClosureRule(local_date=date(2026, 1, 14), start=time(17, 0), end=time(13, 0))


def test_the_weekday_must_be_in_range() -> None:
    with pytest.raises(MarketDataValueError, match="0 \\(Monday\\)"):
        WeeklyMoment(weekday=7, at=time(17, 0))


# --- 週の開場区間の覚え書き（受入れのホットパス最適化）-----------------------
#
# 受入れは「その時刻を含む足が存在すべきか」を足ごとに問うので、週の開場区間の計算が
# 数百万回実行される。計算は現地時刻から UTC への変換（夏時間の解決を含む）を伴って重いため、
# 週の開始日を鍵に覚えている。覚え書きは**計算結果を変えない**ことが条件なので、
# その点をここで確かめる。


def test_the_weekly_session_cache_is_not_part_of_the_calendar_value() -> None:
    """覚え書きの有無で同値性・ハッシュ・表示が変わらない。

    取引カレンダーは snapshot の識別子の一部（版として）であり、比較・ハッシュの対象に
    なる。覚え書きが値の一部になると、「同じ宣言なのに問い合わせたかどうかで別物」に
    なってしまう。
    """
    warmed = market.calendar()
    warmed.sessions(WEEK)  # 覚え書きを埋める
    fresh = market.calendar()

    assert warmed == fresh
    assert hash(warmed) == hash(fresh)
    assert repr(warmed) == repr(fresh)


def test_the_calendar_has_no_cache_field() -> None:
    """覚え書きはカレンダーの**フィールドではない**（D02 §3 の不変型、D02 §9.3）。

    正規化エンコードは dataclass の全フィールドを符号化するので、覚え書きをフィールドに
    すると正規形が「問い合わせ済みかどうか」で変わる。宣言したフィールドだけを持つことを
    直接確かめる。
    """
    names = [field.name for field in dataclasses.fields(TradingCalendar)]
    assert names == [
        "id",
        "version",
        "tz",
        "weekly_open",
        "weekly_close",
        "closures",
        "openings",
    ]


def test_the_calendar_rejects_an_extra_constructor_argument() -> None:
    """覚え書きを外から注入できない。

    覚え書きをフィールドに持たせると、細工した中身を構築時に渡してセッションの計算結果を
    変えられてしまう（実際に、週の開場区間を差し替えると、平日の昼が「休場」と判定
    できた）。フィールドが無ければ、その経路は構造的に存在しない。

    構築子を型の付かない呼び出し可能オブジェクトとして呼ぶのは、型検査で止まる書き方でも
    **実行時に必ず拒否される**ことを確かめるためである。型検査を抑制するコメントは使わない。
    """
    construct: Any = TradingCalendar
    common = {
        "id": "fx_ny17",
        "version": 1,
        "tz": market.NEW_YORK,
        "weekly_open": WeeklyMoment(weekday=6, at=time(17, 0)),
        "weekly_close": WeeklyMoment(weekday=4, at=time(17, 0)),
        "closures": (),
    }
    # 宣言どおりの引数だけなら構築できる（この検査自体が空虚でないことの確認）。
    assert isinstance(construct(**common), TradingCalendar)

    with pytest.raises(TypeError):
        construct(**common, _session_cache={})


def test_the_canonical_form_does_not_depend_on_past_queries() -> None:
    """正規化エンコードの対象が、セッション計算の前後で変わらない（D02 §9.3）。

    取引カレンダーは時間帯（`ZoneInfo`）を持つため、そのままでは正規化エンコードに
    掛けられない。ここで確かめたいのは「符号化の対象になるフィールドの値が、問い合わせを
    したかどうかで変わらない」ことなので、時間帯を名前に置き換えた写像を符号化して
    突き合わせる。覚え書きがフィールドにあった頃は、この写像に現地日付を鍵とする辞書が
    現れて符号化が失敗し、かつ状態によって内容が変わっていた。
    """

    def encodable(calendar: TradingCalendar) -> dict[str, object]:
        """符号化できる素の値だけに写す（時間帯と現地時刻は文字列にする）。"""
        payload: dict[str, object] = {}
        for field in dataclasses.fields(calendar):
            value = getattr(calendar, field.name)
            if field.name == "tz":
                payload[field.name] = value.key
            elif field.name in ("weekly_open", "weekly_close"):
                payload[field.name] = f"{value.weekday}@{value.at.isoformat()}"
            elif field.name in ("closures", "openings"):
                payload[field.name] = tuple("/".join(rule.sort_key()) for rule in value)
            else:
                payload[field.name] = value
        return payload

    warmed = market.calendar()
    warmed.sessions(WEEK)
    warmed.expected_bar_starts(market.TF_1H, WEEK)

    assert canonical.encode(encodable(warmed)) == canonical.encode(encodable(market.calendar()))


def test_repeated_queries_return_the_same_sessions() -> None:
    """同じ問い合わせを繰り返しても結果が変わらない（覚え書きが答えを汚さない）。"""
    calendar = market.calendar()
    assert calendar.sessions(WEEK) == calendar.sessions(WEEK) == market.calendar().sessions(WEEK)


@pytest.mark.parametrize(
    "window",
    [
        # 夏時間の切替を含む週（春の切り替え・秋の切り戻し）。現地時刻の解決が
        # 特殊な経路を通るので、覚え書きの有無で差が出るならここに出る。
        Interval(
            start=UtcTime.parse("2026-03-06T00:00:00Z"),
            end=UtcTime.parse("2026-03-13T00:00:00Z"),
        ),
        Interval(
            start=UtcTime.parse("2025-10-29T00:00:00Z"),
            end=UtcTime.parse("2025-11-05T00:00:00Z"),
        ),
        # 複数週にまたがる長い窓（探索範囲の詰め方を変えたので、端の週も拾えること）。
        Interval(
            start=UtcTime.parse("2026-01-01T00:00:00Z"),
            end=UtcTime.parse("2026-02-15T00:00:00Z"),
        ),
        # 1日に満たない短い窓。
        Interval(
            start=UtcTime.parse("2026-01-14T09:00:00Z"),
            end=UtcTime.parse("2026-01-14T10:00:00Z"),
        ),
    ],
)
def test_the_cache_does_not_change_the_sessions(window: Interval) -> None:
    """覚え書きを持たない状態と、埋めた状態で、同じ区間が返る。

    最適化の前後で意味論が変わらないことの直接の確認である。別の窓で覚え書きを埋めてから
    問い合わせても、窓ごとに計算した場合と同じ結果でなければならない。
    """
    cold = market.calendar().sessions(window)

    warmed = market.calendar()
    warmed.sessions(WEEK)  # 別の窓で先に覚えさせる
    warmed.sessions(
        Interval(
            start=UtcTime.parse("2020-01-01T00:00:00Z"),
            end=UtcTime.parse("2020-03-01T00:00:00Z"),
        )
    )

    assert warmed.sessions(window) == cold


def test_the_cache_does_not_change_the_expected_bar_starts() -> None:
    """存在すべき足の列も、覚え書きの有無で変わらない（D03 §3.4）。"""
    window = Interval(
        start=UtcTime.parse("2026-03-06T00:00:00Z"), end=UtcTime.parse("2026-03-13T00:00:00Z")
    )
    cold = market.calendar().expected_bar_starts(market.TF_1H, window)

    warmed = market.calendar()
    warmed.sessions(WEEK)
    assert warmed.expected_bar_starts(market.TF_1H, window) == cold


def test_a_declared_closure_still_applies_after_the_cache_is_warm() -> None:
    """覚え書きは週の開場区間だけで、宣言した休場はそこから別に取り除かれる。

    休場まで覚えてしまうと、休場を含む週の問い合わせが「休場前の答え」を返しうる。
    """
    closed_day = date(2026, 1, 14)
    calendar = market.calendar(
        closures=[market.closure(closed_day, time(9, 0), time(12, 0), note="短縮")]
    )
    calendar.sessions(WEEK)  # 先に覚えさせる

    assert not calendar.is_open(UtcTime.parse("2026-01-14T15:00:00Z"))
    assert calendar.is_open(UtcTime.parse("2026-01-14T18:00:00Z"))


# --- 営業例外（D03 §3.4 v1.7）----------------------------------------------

#: 日曜 16:00〜17:00 NY（冬時間の 21:00〜22:00Z）。週の開場（日曜 17:00 NY）に接する。
EARLY_OPENING = OpeningRule(local_date=date(2022, 1, 9), start=time(16, 0), end=time(17, 0))
#: 金曜 17:00〜18:00 NY（冬時間の 22:00〜23:00Z）。週の終了（金曜 17:00 NY）に接する。
LATE_OPENING = OpeningRule(local_date=date(2022, 1, 14), start=time(17, 0), end=time(18, 0))
SUNDAY_21Z = UtcTime.parse("2022-01-09T21:00:00Z")
WEEK_2022 = Interval(
    start=UtcTime.parse("2022-01-09T22:00:00Z"), end=UtcTime.parse("2022-01-14T22:00:00Z")
)


def _with_openings(
    *openings: OpeningRule, closures: tuple[ClosureRule, ...] = ()
) -> TradingCalendar:
    return TradingCalendar(
        id="fx_ny17",
        version=2,
        tz=market.NEW_YORK,
        weekly_open=WeeklyMoment(weekday=6, at=time(17, 0)),
        weekly_close=WeeklyMoment(weekday=4, at=time(17, 0)),
        closures=closures,
        openings=openings,
    )


def test_an_opening_is_open() -> None:
    """営業例外の区間は開場（D03 §3.4 v1.7）。"""
    assert not market.calendar().is_open(SUNDAY_21Z)
    assert _with_openings(EARLY_OPENING).is_open(SUNDAY_21Z)


def test_sessions_include_the_opening_joined_to_the_week() -> None:
    """`sessions()` は週の開場区間に営業例外を加える（接するなら連結する）。"""
    calendar = _with_openings(EARLY_OPENING)
    window = Interval(start=UtcTime.parse("2022-01-09T20:00:00Z"), end=WEEK_2022.end)
    assert calendar.sessions(window) == (Interval(start=SUNDAY_21Z, end=WEEK_2022.end),)


def test_an_opening_after_the_weekly_close_extends_the_session() -> None:
    calendar = _with_openings(LATE_OPENING)
    window = Interval(start=WEEK_2022.start, end=UtcTime.parse("2022-01-15T00:00:00Z"))
    assert calendar.sessions(window) == (
        Interval(start=WEEK_2022.start, end=UtcTime.parse("2022-01-14T23:00:00Z")),
    )


def test_an_opening_makes_the_bar_expected() -> None:
    """営業例外の時間帯の足は存在すべき足になる（休場帯の足ではなくなる）。"""
    window = Interval(start=SUNDAY_21Z, end=WEEK_2022.start)
    assert market.calendar().expected_bar_starts(market.TF_1H, window) == ()
    assert _with_openings(EARLY_OPENING).expected_bar_starts(market.TF_1H, window) == (SUNDAY_21Z,)


def test_weekly_session_at_includes_the_opening() -> None:
    """`weekly_session_at` は営業例外を含めて連結した区間を返す（2026-09-24 の決定）。"""
    calendar = _with_openings(EARLY_OPENING, LATE_OPENING)
    extended = Interval(start=SUNDAY_21Z, end=UtcTime.parse("2022-01-14T23:00:00Z"))
    # 営業例外の中の時刻も、通常の週の開場区間の中の時刻も、同じ連結した区間を返す。
    assert calendar.weekly_session_at(SUNDAY_21Z) == extended
    assert calendar.weekly_session_at(UtcTime.parse("2022-01-12T12:00:00Z")) == extended
    assert calendar.weekly_session_at(UtcTime.parse("2022-01-14T22:30:00Z")) == extended
    # 連結した区間の外は週と週のあいだ。
    assert calendar.weekly_session_at(UtcTime.parse("2022-01-14T23:00:00Z")) is None
    assert calendar.weekly_session_at(UtcTime.parse("2022-01-09T20:59:00Z")) is None


def test_a_closure_still_applies_inside_a_week_extended_by_an_opening() -> None:
    """休場は営業例外で広げた週にもそのまま効く（`weekly_session_at` は休場を取り除かない）。"""
    holiday = ClosureRule(local_date=date(2022, 1, 12), covers_whole_day=True)
    calendar = _with_openings(EARLY_OPENING, closures=(holiday,))
    assert not calendar.is_open(UtcTime.parse("2022-01-12T12:00:00Z"))
    assert calendar.weekly_session_at(UtcTime.parse("2022-01-12T12:00:00Z")) == Interval(
        start=SUNDAY_21Z, end=WEEK_2022.end
    )


def test_a_detached_opening_is_rejected() -> None:
    """通常の週の開場区間に接しも重なりもしない営業例外は拒否する（2026-09-24 の決定）。"""
    detached = OpeningRule(local_date=date(2022, 1, 8), start=time(10, 0), end=time(11, 0))
    with pytest.raises(MarketDataValueError, match="neither touches nor overlaps"):
        _with_openings(detached)


def test_an_opening_overlapping_a_closure_is_rejected() -> None:
    """休場と重なる営業例外は拒否する（D03 §3.4 v1.7）。"""
    closure = ClosureRule(local_date=date(2022, 1, 9), start=time(16, 30), end=time(17, 30))
    with pytest.raises(MarketDataValueError, match="overlaps the closure"):
        _with_openings(EARLY_OPENING, closures=(closure,))


def test_an_opening_requires_start_before_end() -> None:
    with pytest.raises(MarketDataValueError, match="start < end"):
        OpeningRule(local_date=date(2022, 1, 9), start=time(17, 0), end=time(16, 0))


def test_openings_are_normalized_into_a_canonical_order() -> None:
    """宣言順は意味を持たないので、現地日付・区間の順に正規化する。"""
    forward = _with_openings(EARLY_OPENING, LATE_OPENING)
    backward = _with_openings(LATE_OPENING, EARLY_OPENING)
    assert forward == backward
    assert forward.openings == (EARLY_OPENING, LATE_OPENING)


# --- 取引日単位の休場（D03 §3.4.1 v1.9）--------------------------------------

#: 2020 年の元日（水曜）。取引日は 2019-12-31 17:00 NY（22:00Z）〜2020-01-01 17:00 NY。
NEW_YEAR = date(2020, 1, 1)
NEW_YEAR_BAND = Interval(
    start=UtcTime.parse("2019-12-31T22:00:00Z"), end=UtcTime.parse("2020-01-01T22:00:00Z")
)


def _trading_day(local_day: date = NEW_YEAR) -> ClosureRule:
    return market.closure(local_day, trading_day=True, note="元日")


def test_a_trading_day_closure_closes_from_the_previous_17_to_17() -> None:
    """前日 17:00〜当日 17:00（NY）だけを閉じる（D03 §3.4.1）。"""
    calendar = market.calendar(closures=(_trading_day(),))
    assert calendar.is_open(UtcTime.parse("2019-12-31T21:59:59Z"))
    assert not calendar.is_open(NEW_YEAR_BAND.start)
    assert not calendar.is_open(UtcTime.parse("2020-01-01T21:59:59Z"))
    # 当日 17:00 以降は開いている（終日休場との違い）。
    assert calendar.is_open(NEW_YEAR_BAND.end)
    assert calendar.is_open(UtcTime.parse("2020-01-02T04:00:00Z"))


def test_a_trading_day_closure_equals_the_daily_bar_of_that_day() -> None:
    """閉じる区間は、その日の 17:00 に終わる日足（`1d_ny17`）の整列上の区間と一致する。"""
    calendar = market.calendar(closures=(_trading_day(),))
    interval = _trading_day().utc_interval(
        calendar.tz, trading_day_boundary=calendar.trading_day_boundary
    )
    assert interval == NEW_YEAR_BAND
    assert market.TF_1D_NY17.boundaries(interval.start) == interval


@pytest.mark.parametrize(
    ("local_day", "hours"),
    [
        (date(2021, 3, 14), 23),  # 夏時間の開始（日曜 02:00）を含む取引日
        (date(2021, 11, 7), 25),  # 夏時間の終了（日曜 02:00）を含む取引日
        (date(2021, 3, 15), 24),  # 切替直後の取引日
    ],
)
def test_a_trading_day_closure_follows_the_dst_switch(local_day: date, hours: int) -> None:
    """夏時間の切替を含む取引日は 23 / 25 時間になる（D03 §3.2 の解決規則と同じ）。"""
    interval = _trading_day(local_day).utc_interval(
        market.NEW_YORK, trading_day_boundary=time(17, 0)
    )
    assert interval.duration.total_seconds() == hours * 3600
    assert market.TF_1D_NY17.boundaries(interval.start) == interval


def test_a_trading_day_closure_removes_the_bars_of_that_trading_day() -> None:
    """その取引日の足（1h・4h・1d）は存在すべきでなく、17:00 以降の足は存在すべき。"""
    calendar = market.calendar(closures=(_trading_day(),))
    window = Interval(
        start=UtcTime.parse("2019-12-31T12:00:00Z"), end=UtcTime.parse("2020-01-02T12:00:00Z")
    )
    for timeframe in (market.TF_1H, market.TF_4H_NY17, market.TF_1D_NY17):
        base = set(market.calendar().expected_bar_starts(timeframe, window))
        with_closure = set(calendar.expected_bar_starts(timeframe, window))
        assert with_closure == {start for start in base if not NEW_YEAR_BAND.contains(start)}
        # 切り詰められた足は生じない（取引日の境界が足の境界に一致するため）。
        for start in with_closure:
            assert timeframe.expected_interval(calendar, start) == timeframe.boundaries(start)
    assert UtcTime.parse("2020-01-01T22:00:00Z") in calendar.expected_bar_starts(
        market.TF_1H, window
    )


def test_a_trading_day_closure_leaves_the_weekly_session_intact() -> None:
    """`weekly_session_at` は休場を適用しない（形によらず同じ。D03 §3.4）。"""
    moment = UtcTime.parse("2020-01-01T12:00:00Z")
    closed = market.calendar(closures=(_trading_day(),))
    assert closed.weekly_session_at(moment) == market.calendar().weekly_session_at(moment)


def test_the_whole_day_closure_keeps_its_meaning() -> None:
    """終日休場は従来どおり現地 0:00〜翌日 0:00 を閉じる（v1.9 で意味を変えない）。"""
    calendar = market.calendar(closures=(ClosureRule(local_date=NEW_YEAR, covers_whole_day=True),))
    assert calendar.is_open(UtcTime.parse("2019-12-31T23:00:00Z"))  # 前日 18:00 NY
    assert not calendar.is_open(UtcTime.parse("2020-01-01T05:00:00Z"))  # 当日 0:00 NY
    assert not calendar.is_open(UtcTime.parse("2020-01-02T04:59:59Z"))  # 当日 23:59 NY


def test_a_trading_day_closure_rejects_another_form() -> None:
    """3つの形はちょうど1つ（D03 §3.4.1）。"""
    with pytest.raises(MarketDataValueError, match="exactly one form"):
        ClosureRule(local_date=NEW_YEAR, covers_whole_day=True, covers_trading_day=True)
    with pytest.raises(MarketDataValueError, match="must not carry start/end"):
        ClosureRule(local_date=NEW_YEAR, covers_trading_day=True, start=time(3, 0), end=time(4, 0))
    with pytest.raises(MarketDataValueError, match="must be a bool"):
        ClosureRule(local_date=NEW_YEAR, covers_trading_day=1)  # type: ignore[arg-type]


def test_a_trading_day_closure_needs_the_boundary() -> None:
    """取引日の境界を渡さずに区間を求めることはできない（境界はカレンダーが持つ）。"""
    with pytest.raises(MarketDataValueError, match="trading-day boundary"):
        _trading_day().utc_interval(market.NEW_YORK)


def test_the_trading_day_boundary_is_the_weekly_open_and_close_time() -> None:
    """取引日の境界は週の開閉時刻であり、新しい時刻の定義は持たない。"""
    assert market.calendar().trading_day_boundary == time(17, 0)


def test_a_trading_day_closure_needs_a_single_weekly_time() -> None:
    """週の開始と終了の時刻が違うカレンダーでは取引日の境界が定まらないので拒否する。"""
    kwargs: dict[str, Any] = {
        "id": "odd",
        "version": 1,
        "tz": market.NEW_YORK,
        "weekly_open": WeeklyMoment(weekday=6, at=time(17, 0)),
        "weekly_close": WeeklyMoment(weekday=4, at=time(16, 0)),
    }
    # 取引日単位の休場が無ければ従来どおり作れる。
    assert TradingCalendar(**kwargs).trading_day_boundary is None
    with pytest.raises(MarketDataValueError, match="single trading-day boundary"):
        TradingCalendar(**kwargs, closures=(_trading_day(),))


@pytest.mark.parametrize(
    "other",
    [
        ClosureRule(local_date=NEW_YEAR, covers_whole_day=True),
        ClosureRule(local_date=date(2019, 12, 31), start=time(18, 0), end=time(20, 0)),
        ClosureRule(local_date=NEW_YEAR, start=time(3, 0), end=time(17, 0)),
        ClosureRule(local_date=NEW_YEAR, covers_trading_day=True, note="重複"),
        ClosureRule(local_date=NEW_YEAR, covers_trading_day=True, note="元日"),
    ],
    ids=[
        "whole_day_same_date",
        "shortened_previous_evening",
        "shortened_same_day",
        "same_date",
        "identical",
    ],
)
def test_a_trading_day_closure_overlapping_another_closure_is_rejected(
    other: ClosureRule,
) -> None:
    """取引日単位の休場は他の休場と重ならない（D03 §3.4.1 の検証 2）。"""
    with pytest.raises(MarketDataValueError, match="must not overlap another closure"):
        market.calendar(closures=(_trading_day(), other))


def test_touching_closures_are_allowed_next_to_a_trading_day_closure() -> None:
    """端で接する休場は許す（連続する取引日、当日 17:00 からの短縮）。"""
    calendar = market.calendar(
        closures=(
            _trading_day(date(2019, 12, 25)),
            _trading_day(date(2019, 12, 26)),
            ClosureRule(local_date=date(2019, 12, 26), start=time(17, 0), end=time(18, 0)),
        )
    )
    assert not calendar.is_open(UtcTime.parse("2019-12-26T22:30:00Z"))  # 26日 17:30 NY
    assert calendar.is_open(UtcTime.parse("2019-12-26T23:00:00Z"))  # 26日 18:00 NY


def test_whole_day_and_shortened_overlaps_are_not_newly_rejected() -> None:
    """終日休場と短縮セッションどうしの重なりは v1.9 でも検証しない（従来どおり）。"""
    calendar = market.calendar(
        closures=(
            ClosureRule(local_date=NEW_YEAR, covers_whole_day=True),
            ClosureRule(local_date=NEW_YEAR, start=time(3, 0), end=time(4, 0)),
        )
    )
    assert not calendar.is_open(UtcTime.parse("2020-01-01T09:00:00Z"))


def test_an_opening_overlapping_a_trading_day_closure_is_rejected() -> None:
    """営業例外との重なりは他の形と同じく拒否する（D03 §3.4.1 の検証 3）。"""
    # 月曜の元日（2018-01-01）: 取引日は日曜 17:00〜月曜 17:00。日曜 16:00〜17:30 の営業
    # 例外は週の開場に接するが、取引日単位の休場と重なる。
    opening = OpeningRule(local_date=date(2017, 12, 31), start=time(16, 0), end=time(17, 30))
    with pytest.raises(MarketDataValueError, match="overlaps the closure"):
        _with_openings(opening, closures=(_trading_day(date(2018, 1, 1)),))


def test_trading_day_closures_are_normalized_into_a_canonical_order() -> None:
    """宣言順は同値性に影響しない（形の違いも整列鍵に入る）。"""
    first = _trading_day(date(2019, 12, 25))
    second = _trading_day(NEW_YEAR)
    assert market.calendar(closures=(first, second)) == market.calendar(closures=(second, first))
