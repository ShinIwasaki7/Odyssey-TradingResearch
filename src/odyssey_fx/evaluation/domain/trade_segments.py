"""区分ごとの損益（D44 §3.3 の 5・6・7・9。実装 PR 3。判定に使わない）。

研究の一巡で走った run の取引を、次の 4 つの切り口（区分）に分けて並べる（D44 §3.3）。

- 項目 5「時間帯ごとの損益」（決定 D44-3、仮置き 20）: 入場の時刻を、各市場の現地時刻の窓（東京
  9:00〜15:00、ロンドン 8:00〜16:30、ニューヨーク 8:00〜17:00。夏時間に従う）で 5 つの区分に分ける。
  ロンドンとニューヨークの重なりは別の区分、どの窓にも入らない時刻も 1 つの区分。1 取引を 1 つの
  区分に入れる。
- 項目 6「決済の理由ごとの損益」: 決済の原因 4 語（ストップロス・利確・戦略の出口・緊急）と、原因の
  記録の無い取引の行。
- 項目 7「売買の向きごとの損益」: 買い・売り。
- 項目 9「曜日ごとの損益」（仮置き 6）: 入場の時点の取引日（取引カレンダーの取引日の境界。初版の
  カレンダーではニューヨーク 17 時）の曜日。取引日は終わりの日の現地日付で呼ぶ（D03 §3.4.1。日曜
  17 時〜月曜 17 時は月曜）。

区分ごとに件数を必ず持ち、件数の守り（決定 D44-4: 30 件未満の区分は平均・割合・合計・中央値を出さず
件数だけ。中央値は仮置き 21）を当てる。平均（R）は R が決まる取引の件数で、合計（円）・勝率・保有の
中央値は区分の取引の件数で守る（項目 1 の表と同じ考え）。

時間帯の窓の時刻は IANA の時刻帯のデータベース（`zoneinfo`。取引カレンダーと同じ時刻の規則）で
現地時刻に直して決める（D44 §3.3 の 5・§10.3）。窓は半開区間 [始まり, 終わり) とする。

**判定に使わない**（D44 §5.1）: 本モジュールの型は判定・選定の関数（`domain.search`）の引数にも、
判定の結果の型の項目にも現れない（`tests/unit/evaluation/test_trade_diagnostics_not_judged.py`）。

どれも実時計・乱数・ファイルを読まない純粋関数である（十進数だけで計算し `float` を使わない）。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import time, timedelta
from decimal import Decimal, localcontext
from enum import Enum
from typing import Final
from zoneinfo import ZoneInfo

from odyssey_fx.backtest.domain.orders import CloseCause, OrderSide
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Money, decimal_from_int, kernel_context
from odyssey_fx.common.time import UtcTime
from odyssey_fx.evaluation.domain.metrics import TradeOutcome, trade_outcome
from odyssey_fx.evaluation.domain.trade_excursions import MIN_EXCURSION_TRADES
from odyssey_fx.marketdata.domain.calendar import TradingCalendar

__all__ = [
    "MIN_SEGMENTED_TRADES",
    "NOT_RECORDED_CAUSE",
    "SEGMENT_KEYS",
    "SESSION_WINDOWS",
    "SegmentDiagnostics",
    "SegmentKind",
    "SegmentRow",
    "SegmentStatus",
    "SegmentTable",
    "SegmentedTrade",
    "SessionWindow",
    "TradeSegmentRow",
    "TradingSession",
    "TradingWeekday",
    "available_segments",
    "segment_tables",
    "trading_day_weekday",
    "trading_session",
    "unavailable_segments",
]

#: 件数の守りの下限（決定 D44-4）。値は 30 で、定数は `trade_excursions.MIN_EXCURSION_TRADES` の
#: 1 つ（項目 1 の `trade_diagnostics.MIN_SEGMENT_TRADES` も同じ定数を参照する）。
MIN_SEGMENTED_TRADES: Final = MIN_EXCURSION_TRADES


class TradingSession(Enum):
    """時間帯の区分（決定 D44-3。5 区分。並びは表の行の順）。"""

    #: 東京（9:00〜15:00 東京時刻）。
    TOKYO = "TOKYO"
    #: ロンドン（8:00〜16:30 ロンドン時刻。ニューヨークとの重なりを除く）。
    LONDON = "LONDON"
    #: ロンドンとニューヨークの重なり（両方の窓に入る時刻）。
    LONDON_NEW_YORK = "LONDON_NEW_YORK"
    #: ニューヨーク（8:00〜17:00 ニューヨーク時刻。ロンドンとの重なりを除く）。
    NEW_YORK = "NEW_YORK"
    #: どの窓にも入らない時刻。
    OTHER = "OTHER"


@dataclass(frozen=True, slots=True)
class SessionWindow:
    """1 つの市場の現地時刻の窓（半開区間 [start, end)。D44 §3.3 の 5、決定 D44-3）。"""

    tz_key: str
    start: time
    end: time

    def contains(self, moment: UtcTime) -> bool:
        """`moment` の現地時刻が窓に入るか（夏時間は時刻帯のデータベースに従う）。"""
        local = moment.value.astimezone(ZoneInfo(self.tz_key)).time()
        return self.start <= local < self.end


#: 各市場の窓（決定 D44-3。値を変えるのは PR だけ。仮置き 10）。
SESSION_WINDOWS: Final[dict[TradingSession, SessionWindow]] = {
    TradingSession.TOKYO: SessionWindow("Asia/Tokyo", time(9, 0), time(15, 0)),
    TradingSession.LONDON: SessionWindow("Europe/London", time(8, 0), time(16, 30)),
    TradingSession.NEW_YORK: SessionWindow("America/New_York", time(8, 0), time(17, 0)),
}


def trading_session(moment: UtcTime) -> TradingSession:
    """入場の時刻の時間帯の区分（D44 §3.3 の 5、決定 D44-3、仮置き 20）。

    東京の窓は、時刻帯の規則の上でロンドン・ニューヨークの窓と重ならない（東京 15:00 は UTC 6:00、
    ロンドン 8:00 は夏時間でも UTC 7:00、ニューヨーク 17:00 は夏時間で UTC 21:00）。重なる時刻が
    来たら区分の決め方が決まっていないので、黙って選ばずに `KernelValueError` にする。
    """
    if not isinstance(moment, UtcTime):
        raise KernelValueError("trading_session requires a UtcTime")
    inside = {market for market, window in SESSION_WINDOWS.items() if window.contains(moment)}
    if TradingSession.TOKYO in inside and len(inside) > 1:
        raise KernelValueError(
            f"{moment} is inside the Tokyo window and another market's window; the session is"
            " not decided (D44 §3.3 の 5)"
        )
    if {TradingSession.LONDON, TradingSession.NEW_YORK} <= inside:
        return TradingSession.LONDON_NEW_YORK
    for market in (TradingSession.LONDON, TradingSession.NEW_YORK, TradingSession.TOKYO):
        if market in inside:
            return market
    return TradingSession.OTHER


class TradingWeekday(Enum):
    """取引日の曜日（D44 §3.3 の 9、仮置き 6）。並びは `date.weekday()` の順（月曜が 0）。"""

    MONDAY = "MONDAY"
    TUESDAY = "TUESDAY"
    WEDNESDAY = "WEDNESDAY"
    THURSDAY = "THURSDAY"
    FRIDAY = "FRIDAY"
    SATURDAY = "SATURDAY"
    SUNDAY = "SUNDAY"


_WEEKDAYS: Final = tuple(TradingWeekday)


def trading_day_weekday(moment: UtcTime, calendar: TradingCalendar) -> TradingWeekday:
    """`moment` を含む取引日の曜日（D44 §3.3 の 9、仮置き 6）。

    取引日は取引カレンダーの取引日の境界で区切った暦の上の区間（`TradingCalendar.trading_day_of`。
    初版のカレンダーではニューヨーク 17 時〜17 時）で、その終わりの現地日付で呼ぶ（D03 §3.4.1 の
    取引日単位の休場と同じ呼び方）。境界が 1 つに決まらないカレンダーでは
    `MarketDataValueError`（呼び出し側が「出せない（理由）」にする）。
    """
    if not isinstance(moment, UtcTime) or not isinstance(calendar, TradingCalendar):
        raise KernelValueError("trading_day_weekday requires a UtcTime and a TradingCalendar")
    day = calendar.trading_day_of(moment)
    return _WEEKDAYS[day.end.value.astimezone(calendar.tz).date().weekday()]


class SegmentKind(Enum):
    """区分の切り口（表の順。D44 §3.3 の 5・6・7・9）。"""

    SESSION = "SESSION"
    CLOSE_CAUSE = "CLOSE_CAUSE"
    SIDE = "SIDE"
    WEEKDAY = "WEEKDAY"


#: 決済の原因の記録が無い取引の区分の鍵（`close_cause` が `None`。D44 §3.3 の 6）。
NOT_RECORDED_CAUSE: Final = "NOT_RECORDED"

#: 切り口ごとの区分の鍵（表の行の順。0 件の区分も行として持つ）。決済の理由の並びは見本
#: （`D44_mockup/diagnostics_sample.html`）の順。
SEGMENT_KEYS: Final[dict[SegmentKind, tuple[str, ...]]] = {
    SegmentKind.SESSION: tuple(session.value for session in TradingSession),
    SegmentKind.CLOSE_CAUSE: (
        CloseCause.STOP_LOSS.value,
        CloseCause.TAKE_PROFIT.value,
        CloseCause.STRATEGY_EXIT.value,
        CloseCause.EMERGENCY.value,
        NOT_RECORDED_CAUSE,
    ),
    SegmentKind.SIDE: tuple(side.value for side in OrderSide),
    SegmentKind.WEEKDAY: tuple(day.value for day in TradingWeekday),
}

#: 勝率を出す切り口（D44 §3.3 の 5・7）。
_WIN_RATE_KINDS: Final = frozenset({SegmentKind.SESSION, SegmentKind.SIDE})
#: 保有の中央値を出す切り口（D44 §3.3 の 6）。
_HOLDING_KINDS: Final = frozenset({SegmentKind.CLOSE_CAUSE})


def _require_count(value: object, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise KernelValueError(f"{label} must be an int >= 0")


def _optional_decimal(value: object, label: str) -> None:
    if value is not None and not isinstance(value, Decimal):
        raise KernelValueError(f"{label} must be a Decimal or None")


@dataclass(frozen=True, slots=True)
class TradeSegmentRow:
    """完了取引 1 件の時間帯と取引日の曜日（D44 §3.3 の 5・9・§6.1）。

    鍵は `(fold_index, trade_seq)`（項目 1 の取引ごとの値と同じ）。向きと決済の原因は項目 1 の値
    （`TradeDiagnosticRow`）が持つので、ここには持たない。
    """

    fold_index: int
    trade_seq: int
    session: TradingSession
    weekday: TradingWeekday

    def __post_init__(self) -> None:
        _require_count(self.fold_index, "TradeSegmentRow.fold_index")
        if isinstance(self.trade_seq, bool) or not isinstance(self.trade_seq, int):
            raise KernelValueError("TradeSegmentRow.trade_seq must be an int")
        if self.trade_seq < 1:
            raise KernelValueError("TradeSegmentRow.trade_seq starts at 1")
        if not isinstance(self.session, TradingSession):
            raise KernelValueError("TradeSegmentRow.session must be a TradingSession")
        if not isinstance(self.weekday, TradingWeekday):
            raise KernelValueError("TradeSegmentRow.weekday must be a TradingWeekday")

    @property
    def key(self) -> tuple[int, int]:
        """鍵 `(fold_index, trade_seq)`。"""
        return (self.fold_index, self.trade_seq)


@dataclass(frozen=True, slots=True)
class SegmentedTrade:
    """表を組むための取引 1 件の材料（項目 1 の値と、時間帯・曜日を突き合わせたもの）。

    `profit_r` は取引損益の R の倍数（R が決まらなければ `None`）、`holding` は保有時間（取引の表の
    入場から決済まで）。
    """

    side: OrderSide
    close_cause: CloseCause | None
    session: TradingSession
    weekday: TradingWeekday
    profit: Money
    profit_r: Decimal | None
    holding: timedelta

    def key_of(self, kind: SegmentKind) -> str:
        """切り口 `kind` での区分の鍵。"""
        if kind is SegmentKind.SESSION:
            return self.session.value
        if kind is SegmentKind.CLOSE_CAUSE:
            return NOT_RECORDED_CAUSE if self.close_cause is None else self.close_cause.value
        if kind is SegmentKind.SIDE:
            return self.side.value
        return self.weekday.value


@dataclass(frozen=True, slots=True)
class SegmentRow:
    """区分の表の 1 行（D44 §3.3 の 5・6・7・9、件数の守り）。

    - `trade_count` は区分の取引の件数、`r_count` はそのうち R が決まる取引の件数（必ず持つ）。
    - `total`（合計。円）・`win_rate`（勝率。勝ちの件数 ÷ 件数。損益 0 は分母に入る）・
      `median_holding_seconds`（保有時間の中央値。秒）は `trade_count` が下限以上のときだけ、
      `mean_r`（平均。R）は `r_count` が下限以上のときだけ持つ。
    - 勝率は時間帯と向きの表だけ、保有の中央値は決済の理由の表だけが持つ（D44 §3.3）。
    """

    key: str
    trade_count: int
    r_count: int
    total: Money | None
    mean_r: Decimal | None
    win_rate: Decimal | None
    median_holding_seconds: Decimal | None

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not self.key:
            raise KernelValueError("SegmentRow.key must be a non-empty str")
        _require_count(self.trade_count, "SegmentRow.trade_count")
        _require_count(self.r_count, "SegmentRow.r_count")
        if self.r_count > self.trade_count:
            raise KernelValueError("SegmentRow.r_count must not exceed the trade count")
        if self.total is not None and not isinstance(self.total, Money):
            raise KernelValueError("SegmentRow.total must be a Money or None")
        for name in ("mean_r", "win_rate", "median_holding_seconds"):
            _optional_decimal(getattr(self, name), f"SegmentRow.{name}")

    @property
    def counts_shown(self) -> bool:
        """合計・勝率・保有の中央値を出すか（件数の守り。決定 D44-4）。"""
        return self.trade_count >= MIN_SEGMENTED_TRADES

    @property
    def r_values_shown(self) -> bool:
        """平均（R）を出すか（件数の守り）。"""
        return self.r_count >= MIN_SEGMENTED_TRADES


@dataclass(frozen=True, slots=True)
class SegmentTable:
    """1 つの切り口の表（区分の鍵の順に 1 行ずつ。0 件の区分も行として持つ）。"""

    kind: SegmentKind
    rows: tuple[SegmentRow, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.kind, SegmentKind):
            raise KernelValueError("SegmentTable.kind must be a SegmentKind")
        if not isinstance(self.rows, tuple) or not all(
            isinstance(row, SegmentRow) for row in self.rows
        ):
            raise KernelValueError("SegmentTable.rows must be SegmentRow values")
        if tuple(row.key for row in self.rows) != SEGMENT_KEYS[self.kind]:
            raise KernelValueError(
                f"SegmentTable({self.kind.value}).rows は区分の鍵の順に 1 行ずつ持つ"
            )


def _median(values: Sequence[Decimal]) -> Decimal:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    with localcontext(kernel_context()):
        return (ordered[middle - 1] + ordered[middle]) / 2


def _mean(values: Sequence[Decimal]) -> Decimal:
    with localcontext(kernel_context()):
        found = decimal_from_int(0)
        for value in values:
            found += value
        return found / len(values)


_MICROSECONDS_PER_SECOND: Final = 1_000_000


def _seconds(duration: timedelta) -> Decimal:
    """経過時間を秒の十進数にする（`float` を通さない）。"""
    micro = duration // timedelta(microseconds=1)
    with localcontext(kernel_context()):
        return decimal_from_int(micro) / decimal_from_int(_MICROSECONDS_PER_SECOND)


def _row(kind: SegmentKind, key: str, trades: Sequence[SegmentedTrade]) -> SegmentRow:
    decided = [trade.profit_r for trade in trades if trade.profit_r is not None]
    show_counts = len(trades) >= MIN_SEGMENTED_TRADES
    total: Money | None = None
    win_rate: Decimal | None = None
    holding: Decimal | None = None
    if show_counts:
        total = trades[0].profit
        for trade in trades[1:]:
            total = total + trade.profit
        if kind in _WIN_RATE_KINDS:
            wins = sum(1 for trade in trades if trade_outcome(trade.profit) is TradeOutcome.WIN)
            with localcontext(kernel_context()):
                win_rate = decimal_from_int(wins) / decimal_from_int(len(trades))
        if kind in _HOLDING_KINDS:
            holding = _median([_seconds(trade.holding) for trade in trades])
    return SegmentRow(
        key=key,
        trade_count=len(trades),
        r_count=len(decided),
        total=total,
        mean_r=_mean(decided) if len(decided) >= MIN_SEGMENTED_TRADES else None,
        win_rate=win_rate,
        median_holding_seconds=holding,
    )


def segment_tables(trades: Sequence[SegmentedTrade]) -> tuple[SegmentTable, ...]:
    """取引の材料から、4 つの切り口の表を組む（D44 §3.3 の 5・6・7・9、件数の守り）。"""
    trades = tuple(trades)
    if not all(isinstance(trade, SegmentedTrade) for trade in trades):
        raise KernelValueError("segment_tables requires SegmentedTrade values")
    tables: list[SegmentTable] = []
    for kind in SegmentKind:
        grouped: dict[str, list[SegmentedTrade]] = {key: [] for key in SEGMENT_KEYS[kind]}
        for trade in trades:
            grouped[trade.key_of(kind)].append(trade)
        tables.append(
            SegmentTable(
                kind=kind,
                rows=tuple(_row(kind, key, grouped[key]) for key in SEGMENT_KEYS[kind]),
            )
        )
    return tuple(tables)


class SegmentStatus(Enum):
    """区分ごとの表を出せたか（D44 §6.1 の「出した」か「出せない（理由）」）。"""

    AVAILABLE = "AVAILABLE"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True, slots=True)
class SegmentDiagnostics:
    """組 1 つの項目 5・6・7・9（取引ごとの時間帯と曜日、4 つの表。D44 §3.3・§6.1）。

    表は取引ごとの値と項目 1 の値（向き・決済の原因・損益・R・保有時間）から組んだものと一致する
    ことを、診断の成果物（`TradeDiagnosticsReport`）が確かめる。取引カレンダーの取引日が決まらない
    などで値を決められないときは `UNAVAILABLE` で理由だけを持つ（判定は変わらない）。
    """

    status: SegmentStatus
    reason: str | None
    trades: tuple[TradeSegmentRow, ...]
    tables: tuple[SegmentTable, ...] | None

    def __post_init__(self) -> None:
        if not isinstance(self.status, SegmentStatus):
            raise KernelValueError("SegmentDiagnostics.status must be a SegmentStatus")
        if not isinstance(self.trades, tuple) or not all(
            isinstance(row, TradeSegmentRow) for row in self.trades
        ):
            raise KernelValueError("SegmentDiagnostics.trades must be TradeSegmentRow values")
        if self.status is SegmentStatus.UNAVAILABLE:
            if not isinstance(self.reason, str) or not self.reason:
                raise KernelValueError("SegmentDiagnostics(UNAVAILABLE) carries a reason")
            if self.trades or self.tables is not None:
                raise KernelValueError("SegmentDiagnostics(UNAVAILABLE) carries only a reason")
            return
        if self.reason is not None:
            raise KernelValueError("SegmentDiagnostics(AVAILABLE).reason must be None")
        keys = [row.key for row in self.trades]
        if keys != sorted(set(keys)):
            raise KernelValueError(
                "SegmentDiagnostics.trades は (fold, 取引の通し番号) の昇順で重ならない"
            )
        if (
            not isinstance(self.tables, tuple)
            or not all(isinstance(table, SegmentTable) for table in self.tables)
            or tuple(table.kind for table in self.tables) != tuple(SegmentKind)
        ):
            raise KernelValueError(
                "SegmentDiagnostics.tables は切り口ごとに 1 つ、切り口の順に持つ"
            )


def available_segments(
    rows: Sequence[TradeSegmentRow],
    material: Callable[[TradeSegmentRow], SegmentedTrade],
) -> SegmentDiagnostics:
    """取引ごとの時間帯と曜日から、組の項目 5・6・7・9 を組む。

    `material` は取引ごとの行から表の材料（項目 1 の値と突き合わせたもの）を返す関数。
    """
    ordered = tuple(sorted(rows, key=lambda row: row.key))
    return SegmentDiagnostics(
        status=SegmentStatus.AVAILABLE,
        reason=None,
        trades=ordered,
        tables=segment_tables([material(row) for row in ordered]),
    )


def unavailable_segments(reason: str) -> SegmentDiagnostics:
    """項目 5・6・7・9 を出せない組の値（理由だけ。判定は変えない）。"""
    return SegmentDiagnostics(
        status=SegmentStatus.UNAVAILABLE, reason=reason, trades=(), tables=None
    )
