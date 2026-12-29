"""最大含み益・最大含み損・入場の後の値動き（D44 §3.3 の 2・3・4。実装 PR 2。判定に使わない）。

研究の一巡で実行した run の取引ごとに、保有中と入場の後の 1 分足から次の 3 つを測る（D44 §3.3）。

- 項目 2「最大含み益」（MFE）: 保有中に、決済する側の価格で見て一番有利だった値と入場価格の差。
- 項目 3「最大含み損」（MAE）: 同じ範囲で一番不利だった値と入場価格の差（不利な向きを正で持つ）。
- 項目 4「入場の後の値動き」: 入場の約定の時刻から 15 分・1 時間・4 時間・24 時間の時点で公開済みの
  最後の 1 分足の終値（決済する側の価格）と入場価格の差を、取引の向きで符号をそろえたもの。決済の
  後も測る（出口と切り離して入場だけを見る）。

共通の決まり（D44 §3.1、仮置き 4・5）:

- 含み損益を測る価格は**決済する側の価格**（買いは bid、売りは bid から run の提示価格の幅のモデルで
  作る ask。`backtest.portfolio.mtm.exit_price_for` と同じ）。入場価格は入場の約定価格。幅の表を使う
  run（D50 第8.1節。決定 P10）では、幅は**その 1 分足の始まりの時刻のマスの幅**（`MinuteSpread`）
  で、売りの最大含み益・最大含み損は足ごとに幅を足してから極値を取る（D50 第8.3節）。固定の幅の
  run では、どの足も同じ幅なので値は今までと同じ。
- 保有中の範囲は、**約定の記録の時刻**で決めた「入場の分足から決済の分足の 1 つ前まで」と、決済の
  約定の価格。足の区間しか分からない決済（ストップロス・利確）で、その区間が 1 分より長いものは
  「決済の分足が決まらない」とし、区間の始まりの前までで測る。
- 記録の無い分（取引カレンダーでは開いているのに 1 分足が無い分）は飛ばし、その分のある取引を
  数える。足を作らない。
- 時点が run の区間の終わりを越える値動きは「測れない（区間の終わり）」とする。

1 分足を読む区間は、取引ごとに [入場の分足, min(max(決済の分足の終わり, 入場 ＋ 24 時間),
run の区間の終わり)] だけである（D44 §6.2・§13）。決済の分足の終わりは、時刻の決まる決済では
その 1 分足の終わり、足の区間の決済では区間の終わり（2026-12-17 の人間の決定。幅の近似が決済の
分足の始値を窓開けの判定に使うため。高値・安値と決済の後の値動きは使わない）。区間の外と研究期間の
外（2024-01-01 以降）を読む要求は、足を 1 本も読まずに構造エラー（`MinuteWindowViolation`）で
止める（D44 §6.4・§9 の先読みの検査の 2）。

**判定に使わない**（D44 §5.1）: 本モジュールの型は判定・選定の関数（`domain.search`）の引数にも、
判定の結果の型の項目にも現れない（`tests/unit/evaluation/test_trade_diagnostics_not_judged.py`）。

どれも実時計・乱数・ファイルを読まない純粋関数である（十進数だけで計算し `float` を使わない）。
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, localcontext
from enum import Enum
from typing import Final, Protocol, runtime_checkable

from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.backtest.domain.policies import FixedSpread, SpreadModel
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price, decimal_from_int, decimal_from_str, kernel_context
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.domain.metrics import TradeOutcome
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.errors import HoldoutAccessViolation

__all__ = [
    "MAE_THRESHOLDS_R",
    "MFE_LOSS_THRESHOLD_R",
    "MFE_THRESHOLDS_R",
    "MIN_EXCURSION_TRADES",
    "POST_ENTRY_HORIZON_MINUTES",
    "RESEARCH_PERIOD_END",
    "ExcursionDiagnostics",
    "ExcursionGroup",
    "ExcursionSegment",
    "ExcursionStatus",
    "ExcursionTables",
    "FillTiming",
    "MinuteSpread",
    "MinuteWindowViolation",
    "PostEntryMove",
    "PostEntrySegment",
    "PostEntryStatus",
    "SpreadAtMoment",
    "TradeExcursionRow",
    "available_excursions",
    "excursion_tables",
    "minute_read_window",
    "post_entry_moves",
    "require_minute_bars",
    "require_minute_spread",
    "require_minute_window",
    "spread_at",
    "trade_excursion",
    "unavailable_excursions",
]

#: 入場の後の値動きを測る時点（分。D44 §3.3 の 4、仮置き 5）: 15 分・1 時間・4 時間・24 時間。
POST_ENTRY_HORIZON_MINUTES: Final[tuple[int, ...]] = (15, 60, 240, 1440)

#: 最大含み益の分布の境目（R の倍数。D44 §3.3 の 2）。
MFE_THRESHOLDS_R: Final[tuple[Decimal, ...]] = (
    decimal_from_str("0.5"),
    decimal_from_str("1"),
    decimal_from_str("2"),
)
#: 最大含み損の分布の境目（R の倍数。D44 §3.3 の 3）。
MAE_THRESHOLDS_R: Final[tuple[Decimal, ...]] = (
    decimal_from_str("0.25"),
    decimal_from_str("0.5"),
    decimal_from_str("0.75"),
)
#: 「最大含み益がこの R 以上に届いたのに負けた取引」の境目（D44 §3.3 の 2・§4.1 の行 2）。
MFE_LOSS_THRESHOLD_R: Final = decimal_from_str("1")

#: 件数の守りの下限（決定 D44-4。件数がこれより少ない区分は件数だけを出す）。項目 1 の
#: `trade_diagnostics.MIN_SEGMENT_TRADES` はこの値を参照する（定数は 1 つ）。
MIN_EXCURSION_TRADES: Final = 30

#: 研究期間の終わり（ADR-0037 第1項。この時刻以降の 1 分足は読まない）。
RESEARCH_PERIOD_END: Final = UtcTime.parse("2024-01-01T00:00:00Z")

#: 入場の後の値動きの最も遠い時点（読む区間の終わりの材料。D44 §6.2）。
_LONGEST_HORIZON: Final = timedelta(minutes=max(POST_ENTRY_HORIZON_MINUTES))

_MINUTE: Final = timedelta(minutes=1)


class MinuteWindowViolation(HoldoutAccessViolation):
    """1 分足を、run の区間の外か研究期間の外（2024-01-01 以降）まで読もうとした（D44 §6.2 の E5）。

    入力欠損ではない。足を 1 本も読まずに止める構造エラーで、捕まえて「出せない」にしない
    （D24 の RP5-15 と同じ。先読み・封印の守り）。
    """


def require_minute_window(bounds: Interval, window: Interval) -> None:
    """1 分足を読む区間が、run の区間の中・研究期間の中にあることを確かめる（D44 §6.4）。

    `bounds` は取引の run の区間、`window` は読む区間（どちらも半開区間）。外れれば
    `MinuteWindowViolation`。
    """
    if not isinstance(bounds, Interval) or not isinstance(window, Interval):
        raise KernelValueError("require_minute_window requires two Intervals")
    if bounds.end > RESEARCH_PERIOD_END or window.end > RESEARCH_PERIOD_END:
        raise MinuteWindowViolation(
            f"the minute bars up to {max(bounds.end, window.end)} reach the period from"
            f" {RESEARCH_PERIOD_END} outside the research period; nothing was read (D44 §6.4,"
            " ADR-0037)"
        )
    if window.start < bounds.start or window.end > bounds.end:
        raise MinuteWindowViolation(
            f"the minute bars [{window.start}, {window.end}) reach outside the run interval"
            f" [{bounds.start}, {bounds.end}); nothing was read (D44 §6.2 の E5)"
        )


def _minute_floor(moment: UtcTime) -> UtcTime:
    return UtcTime(moment.value.replace(second=0, microsecond=0))


@dataclass(frozen=True, slots=True)
class FillTiming:
    """取引 1 件の入場と決済の約定の時刻（判断履歴の約定の表 9 の `execution_time`。D44 §3.1）。

    時刻が決まる約定（始値の約定。`EXACT`）は `UtcTime`、足の中で触れた約定（ストップロス・利確。
    `BAR_INTERVAL`）は記録された足の区間（`Interval`）。取引の表の入場・決済の時刻は約定を処理した
    時点で、約定が起きた分とは限らないので使わない。
    """

    entry: UtcTime | Interval
    exit: UtcTime | Interval

    def __post_init__(self) -> None:
        for name in ("entry", "exit"):
            if not isinstance(getattr(self, name), (UtcTime, Interval)):
                raise KernelValueError(f"FillTiming.{name} must be a UtcTime or an Interval")

    @property
    def entry_time(self) -> UtcTime:
        """入場の約定の時刻（入場は始値の約定なので時刻が決まる。D06 §7.1）。"""
        if not isinstance(self.entry, UtcTime):
            raise KernelValueError(
                "the entry fill has no exact execution time; the minute of the entry is not decided"
                " (D44 §3.1)"
            )
        return self.entry

    @property
    def holding_end(self) -> UtcTime:
        """保有中の範囲の終わり（この時刻より前に始まる 1 分足までを保有中として測る）。

        時刻の決まる決済はその分足の始まり（決済の分足は使わない）。足の区間の決済は区間の始まり
        （区間が 1 分ならそれが決済の分足、1 分より長ければ決済の分足が決まらない）。
        """
        if isinstance(self.exit, UtcTime):
            return _minute_floor(self.exit)
        return self.exit.start

    @property
    def exit_undetermined(self) -> bool:
        """決済の分足が 1 本に決まらない（足の区間が 1 分より長い）か（D44 §3.1）。"""
        if isinstance(self.exit, UtcTime):
            return False
        return self.exit.end - self.exit.start > _MINUTE

    @property
    def exit_end(self) -> UtcTime:
        """決済の約定の時刻（足の区間なら区間の終わり）。"""
        if isinstance(self.exit, UtcTime):
            return self.exit
        return self.exit.end

    @property
    def exit_minute_end(self) -> UtcTime:
        """決済の分足の終わり（読む区間の終わりの材料。D44 §6.2、2026-12-17 の人間の決定）。

        時刻の決まる決済はその時刻を含む 1 分足の終わり、足の区間の決済は区間の終わり（区間の
        始まりの 1 分足を含む）。幅の近似が決済の分足の始値を窓開けの判定に使うため、24 時間を超えて
        持った取引でも決済の分足を読む区間に入れる。
        """
        if isinstance(self.exit, UtcTime):
            return _minute_floor(self.exit) + _MINUTE
        return self.exit.end


def minute_read_window(timing: FillTiming, run_interval: Interval) -> Interval:
    """取引 1 件の 1 分足を読む区間（D44 §6.2・§13）。

    [入場の分足の始まり, min(max(決済の分足の終わり, 入場の約定の時刻 ＋ 24 時間), run の区間の
    終わり))。
    保有の全体と決済の分足（幅の近似が始値だけを使う）と、入場の後の 4 つの時点（決済の後を含む）を
    覆い、run の区間の外は読まない（2026-12-17 の人間の決定で、決済の約定の時刻から決済の分足の
    終わりまで延ばした）。
    """
    if not isinstance(timing, FillTiming) or not isinstance(run_interval, Interval):
        raise KernelValueError("minute_read_window requires a FillTiming and an Interval")
    entry = timing.entry_time
    end = min(max(timing.exit_minute_end, entry + _LONGEST_HORIZON), run_interval.end)
    return Interval(_minute_floor(entry), end)


class PostEntryStatus(Enum):
    """入場の後の 1 つの時点の値動きを測れたか（D44 §3.3 の 4）。"""

    #: 測れた。
    MEASURED = "MEASURED"
    #: 時点が run の区間の終わりを越える（測れない。件数だけ出す）。
    PAST_RUN_END = "PAST_RUN_END"
    #: 時点までに公開済みの、入場の分足から後の 1 分足が無い（記録の無い分が続いた）。
    NO_RECORD = "NO_RECORD"


def _require_count(value: object, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise KernelValueError(f"{label} must be an int >= 0")


def _optional_decimal(value: object, label: str) -> None:
    if value is not None and not isinstance(value, Decimal):
        raise KernelValueError(f"{label} must be a Decimal or None")


@dataclass(frozen=True, slots=True)
class PostEntryMove:
    """入場の後の 1 つの時点の値動き（取引の向きに符号をそろえた値。正 = 有利。D44 §3.3 の 4）。

    `move` は価格の差、`move_pips` は pips、`move_r` は価格の R の倍数（R が決まらなければ
    `None`）。
    測れないときは 3 つとも `None`。
    """

    horizon_minutes: int
    status: PostEntryStatus
    move: Decimal | None
    move_pips: Decimal | None
    move_r: Decimal | None

    def __post_init__(self) -> None:
        if self.horizon_minutes not in POST_ENTRY_HORIZON_MINUTES:
            raise KernelValueError("PostEntryMove.horizon_minutes must be one of the horizons")
        if not isinstance(self.status, PostEntryStatus):
            raise KernelValueError("PostEntryMove.status must be a PostEntryStatus")
        for name in ("move", "move_pips", "move_r"):
            _optional_decimal(getattr(self, name), f"PostEntryMove.{name}")
        measured = self.status is PostEntryStatus.MEASURED
        if measured != (self.move is not None) or measured != (self.move_pips is not None):
            raise KernelValueError("PostEntryMove: a measured move has its price and pips values")
        if not measured and self.move_r is not None:
            raise KernelValueError("PostEntryMove: an unmeasured move has no R value")


@dataclass(frozen=True, slots=True)
class TradeExcursionRow:
    """完了取引 1 件の最大含み益・最大含み損・入場の後の値動き（D44 §3.3 の 2・3・4・§6.1）。

    - 鍵は `(fold_index, trade_seq)`（項目 1 の取引ごとの値と同じ）。`outcome` は取引損益の勝敗。
    - `mfe` は一番有利だった値と入場価格の差（価格の単位。保有中にずっと不利なら負になりうる）、
      `mae` は一番不利だった値と入場価格の差（不利な向きを正。ずっと有利なら負になりうる）。
    - `*_pips` は pips、`*_r` は価格の R の倍数（R が決まらない取引は `None`）。
    - `exit_undetermined` は決済の分足が 1 本に決まらなかったか、`unrecorded_minutes` は保有中の
      範囲の記録の無い分の数（飛ばした分）。
    - `post_entry` は 4 つの時点の値動き（時点の順）。
    """

    fold_index: int
    trade_seq: int
    outcome: TradeOutcome
    exit_undetermined: bool
    unrecorded_minutes: int
    mfe: Decimal
    mae: Decimal
    mfe_pips: Decimal
    mae_pips: Decimal
    mfe_r: Decimal | None
    mae_r: Decimal | None
    post_entry: tuple[PostEntryMove, ...]

    def __post_init__(self) -> None:
        _require_count(self.fold_index, "TradeExcursionRow.fold_index")
        if isinstance(self.trade_seq, bool) or not isinstance(self.trade_seq, int):
            raise KernelValueError("TradeExcursionRow.trade_seq must be an int")
        if self.trade_seq < 1:
            raise KernelValueError("TradeExcursionRow.trade_seq starts at 1")
        if not isinstance(self.outcome, TradeOutcome):
            raise KernelValueError("TradeExcursionRow.outcome must be a TradeOutcome")
        if not isinstance(self.exit_undetermined, bool):
            raise KernelValueError("TradeExcursionRow.exit_undetermined must be a bool")
        _require_count(self.unrecorded_minutes, "TradeExcursionRow.unrecorded_minutes")
        for name in ("mfe", "mae", "mfe_pips", "mae_pips"):
            if not isinstance(getattr(self, name), Decimal):
                raise KernelValueError(f"TradeExcursionRow.{name} must be a Decimal")
        for name in ("mfe_r", "mae_r"):
            _optional_decimal(getattr(self, name), f"TradeExcursionRow.{name}")
        if (self.mfe_r is None) != (self.mae_r is None):
            raise KernelValueError("TradeExcursionRow: the R values are decided together")
        if not isinstance(self.post_entry, tuple) or not all(
            isinstance(move, PostEntryMove) for move in self.post_entry
        ):
            raise KernelValueError("TradeExcursionRow.post_entry must be PostEntryMove values")
        if tuple(move.horizon_minutes for move in self.post_entry) != POST_ENTRY_HORIZON_MINUTES:
            raise KernelValueError("TradeExcursionRow.post_entry は時点ごとに 1 つ、時点の順に持つ")
        if self.mfe_r is None and any(move.move_r is not None for move in self.post_entry):
            raise KernelValueError("TradeExcursionRow: a trade without R has no R moves")
        if self.mfe_r is not None and any(
            move.status is PostEntryStatus.MEASURED and move.move_r is None
            for move in self.post_entry
        ):
            raise KernelValueError("TradeExcursionRow: a trade with R has R moves")

    @property
    def key(self) -> tuple[int, int]:
        """鍵 `(fold_index, trade_seq)`。"""
        return (self.fold_index, self.trade_seq)


def _ratio(value: Decimal, unit: Decimal) -> Decimal:
    with localcontext(kernel_context()):
        return value / unit


@runtime_checkable
class SpreadAtMoment(Protocol):
    """時刻で変わる提示価格の幅（D50 第8.1節・第8.3節。決定 P10・P11）。

    `at` は、その時刻を含むマス（ニューヨーク時刻の 15 分 × 曜日の種類）の幅を固定の幅の形で返す。
    エンジンの `backtest.execution.spread.RunSpread` がこの形を満たす（エンジンと同じ規則で引く。
    D50 第4.3節）。マスが無ければ構造エラー（固定の幅に落とさない）。
    """

    def at(self, moment: UtcTime) -> SpreadModel:
        """その時刻のマスの幅。"""
        ...


#: 評価の側（取引の診断・事前スクリーニング）が受ける幅: 固定の幅（時刻によらない）か、時刻でマスの
#: 幅を引く物。
#: 幅は「bid を取った 1 分足の始まりの時刻」で引く（1 分足は 1 つのマスに収まる。D50 第4.2節）。
MinuteSpread = SpreadModel | SpreadAtMoment


def require_minute_spread(model: object, label: str) -> None:
    """評価の側が受ける幅の形を確かめる（固定の幅か、時刻でマスの幅を引く物）。"""
    if not isinstance(model, FixedSpread | SpreadAtMoment):
        raise KernelValueError(f"{label} requires a SpreadModel or a spread looked up by time")


def spread_at(model: MinuteSpread, moment: UtcTime) -> SpreadModel:
    """その時刻の幅（固定の幅はそのまま。時刻で引く物はその時刻のマスの幅）。"""
    if isinstance(model, FixedSpread):
        return model
    found = model.at(moment)
    if not isinstance(found, FixedSpread):
        raise KernelValueError("a spread looked up by time must give a fixed spread (D50 §4.3)")
    return found


def require_minute_bars(bars: Sequence[Bar]) -> None:
    """1 分足が始まりの昇順で重ならないことを確かめる（項目 2・3・4・10 の材料。D44 §3.1）。"""
    previous: UtcTime | None = None
    for bar in bars:
        if not isinstance(bar, Bar):
            raise KernelValueError("trade_excursion requires Bar values")
        if bar.bar_end - bar.bar_start != _MINUTE:
            raise KernelValueError(
                f"trade_excursion requires 1-minute bars, got {bar.bar_start}..{bar.bar_end}"
            )
        if previous is not None and bar.bar_start <= previous:
            raise KernelValueError("trade_excursion requires the bars in ascending start order")
        previous = bar.bar_start


def _unmeasured(minutes: int, status: PostEntryStatus) -> PostEntryMove:
    return PostEntryMove(
        horizon_minutes=minutes, status=status, move=None, move_pips=None, move_r=None
    )


def post_entry_moves(
    *,
    side: OrderSide,
    entry_time: UtcTime,
    entry_price: Price,
    first: int,
    starts: Sequence[UtcTime],
    bars: Sequence[Bar],
    published_at: Callable[[Bar], UtcTime],
    run_end: UtcTime,
    spread_model: MinuteSpread,
    pip_size: Decimal,
    price_r: Decimal | None,
) -> tuple[PostEntryMove, ...]:
    """項目 4「入場の後の値動き」の 4 つの時点（D44 §3.3 の 4。`trade_excursion` の本体）。

    `entry_time` から 15 分・1 時間・4 時間・24 時間の時点で公開済みの最後の 1 分足（`bars[first]`
    から後の足だけ）の終値を、決済する側の価格にして `entry_price` との差を取引の向きで符号を
    そろえる。時点が `run_end` を越えれば「測れない（区間の終わり）」、時点までに公開済みの足が
    無ければ「測れない（記録が無い）」。`starts` は `bars` の始まりの並び（呼び出し側が 1 回だけ
    作る）。D46 の事前スクリーニング（実装 PR 2）も、合図とランダムな時刻の値動きをこの関数で測る
    （同じ定義を 2 か所に書かない。D46 §11）。
    """
    buy = side is OrderSide.BUY
    with localcontext(kernel_context()):
        direction = decimal_from_int(1 if buy else -1)
    moves: list[PostEntryMove] = []
    for minutes in POST_ENTRY_HORIZON_MINUTES:
        point = entry_time + timedelta(minutes=minutes)
        if point > run_end:
            moves.append(_unmeasured(minutes, PostEntryStatus.PAST_RUN_END))
            continue
        # その時点までに公開済みの、入場の分足から後の最後の足。始まりが時点より後の足は公開
        # されていない（公開時刻は足の終わり以後）ので、時点より前に始まる足を後ろから見て、
        # 最初に公開済みだった足が答え。
        index = bisect_left(starts, point) - 1
        while index >= first and published_at(bars[index]) > point:
            index -= 1
        if index < first:
            moves.append(_unmeasured(minutes, PostEntryStatus.NO_RECORD))
            continue
        close = bars[index].close.value
        with localcontext(kernel_context()):
            # 決済する側の価格（`mtm.exit_price_for` と同じ: 買いは bid、売りは bid から作る ask）。
            # 幅は終値を取った足の始まりの時刻のマス（D50 第4.3節の含み損益の行と同じ）。
            exit_value = (
                close
                if buy
                else spread_at(spread_model, bars[index].bar_start).ask_from_bid(Price(close)).value
            )
            move = (exit_value - entry_price.value) * direction
        moves.append(
            PostEntryMove(
                horizon_minutes=minutes,
                status=PostEntryStatus.MEASURED,
                move=move,
                move_pips=_ratio(move, pip_size),
                move_r=None if price_r is None else _ratio(move, price_r),
            )
        )
    return tuple(moves)


def trade_excursion(
    *,
    fold_index: int,
    trade_seq: int,
    outcome: TradeOutcome,
    side: OrderSide,
    entry_price: Price,
    exit_price: Price,
    timing: FillTiming,
    price_r: Decimal | None,
    run_end: UtcTime,
    bars: Sequence[Bar],
    unrecorded: Sequence[UtcTime],
    published_at: Callable[[Bar], UtcTime],
    spread_model: MinuteSpread,
    pip_size: Decimal,
) -> TradeExcursionRow:
    """完了取引 1 件の最大含み益・最大含み損・入場の後の値動きを測る（D44 §3.1・§3.3 の 2・3・4）。

    - `bars` は読む区間（`minute_read_window`）の bid の 1 分足（始まりの昇順）。`unrecorded` は同じ
      区間の記録の無い分の始まり。`published_at` は足の公開時刻（その実験の遅延シナリオを当てた
      as-of の公開時刻。足の値は変えない）を返す関数で、入場の後の値動きの足を選ぶときだけ使う。
    - `price_r` は入場価格と最初のストップロスの差（R が決まらなければ `None`）、`run_end` は取引の
      run の区間の終わり、`pip_size` は銘柄仕様の pip の大きさ。
    - 値が解釈できない（1 分足でない・入場の時刻が決まらない など）ときは `KernelValueError`
      （呼び出し側が「出せない（理由）」にする）。
    """
    if not isinstance(side, OrderSide):
        raise KernelValueError("trade_excursion requires an OrderSide")
    if not isinstance(entry_price, Price) or not isinstance(exit_price, Price):
        raise KernelValueError("trade_excursion requires the entry and exit prices")
    if not isinstance(timing, FillTiming) or not isinstance(run_end, UtcTime):
        raise KernelValueError("trade_excursion requires a FillTiming and the run end")
    if not isinstance(pip_size, Decimal) or pip_size <= 0:
        raise KernelValueError("trade_excursion requires a positive pip size")
    require_minute_spread(spread_model, "trade_excursion")
    if price_r is not None and (not isinstance(price_r, Decimal) or price_r <= 0):
        raise KernelValueError("trade_excursion requires a positive price R or None")
    require_minute_bars(bars)
    entry_time = timing.entry_time
    entry_start = _minute_floor(entry_time)
    holding_end = timing.holding_end
    starts = [bar.bar_start for bar in bars]
    first = bisect_left(starts, entry_start)
    holding = bars[first : bisect_left(starts, holding_end)]
    skipped = sum(1 for minute in unrecorded if entry_start <= minute < holding_end)
    buy = side is OrderSide.BUY

    def exit_side(bid: Decimal, bar: Bar) -> Decimal:
        # 決済する側の価格（`mtm.exit_price_for` と同じ: 買いは bid、売りは bid から作る ask）。
        # 幅はその足の始まりの時刻のマス（D50 第4.3節。決定 P10）。
        if buy:
            return bid
        return spread_at(spread_model, bar.bar_start).ask_from_bid(Price(bid)).value

    with localcontext(kernel_context()):
        # 足ごとに決済する側の価格にしてから最大・最小を取る（幅が足ごとに違うと、bid の最大の足が
        # ask の最大の足とは限らない。D50 第8.3節）。固定の幅なら bid の最大・最小の足と同じ値。
        candidates = [exit_price.value]
        if holding:
            candidates.append(max(exit_side(bar.high.value, bar) for bar in holding))
            candidates.append(min(exit_side(bar.low.value, bar) for bar in holding))
        best = max(candidates) if buy else min(candidates)
        worst = min(candidates) if buy else max(candidates)
        direction = decimal_from_int(1 if buy else -1)
        mfe = (best - entry_price.value) * direction
        mae = (entry_price.value - worst) * direction

    moves = post_entry_moves(
        side=side,
        entry_time=entry_time,
        entry_price=entry_price,
        first=first,
        starts=starts,
        bars=bars,
        published_at=published_at,
        run_end=run_end,
        spread_model=spread_model,
        pip_size=pip_size,
        price_r=price_r,
    )
    return TradeExcursionRow(
        fold_index=fold_index,
        trade_seq=trade_seq,
        outcome=outcome,
        exit_undetermined=timing.exit_undetermined,
        unrecorded_minutes=skipped,
        mfe=mfe,
        mae=mae,
        mfe_pips=_ratio(mfe, pip_size),
        mae_pips=_ratio(mae, pip_size),
        mfe_r=None if price_r is None else _ratio(mfe, price_r),
        mae_r=None if price_r is None else _ratio(mae, price_r),
        post_entry=tuple(moves),
    )


# --- 表（D44 §3.3 の 2・3・4、件数の守り）----------------------------------------------------


class ExcursionGroup(Enum):
    """表の行の区分（取引損益の勝ち・負け。入場の後の値動きは全取引も）。"""

    ALL = "ALL"
    WIN = "WIN"
    LOSS = "LOSS"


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


def _share(hits: int, count: int) -> Decimal:
    with localcontext(kernel_context()):
        return decimal_from_int(hits) / decimal_from_int(count)


def _shares(values: Sequence[Decimal], thresholds: Sequence[Decimal]) -> tuple[Decimal, ...]:
    return tuple(
        _share(sum(1 for value in values if value >= threshold), len(values))
        for threshold in thresholds
    )


@dataclass(frozen=True, slots=True)
class ExcursionSegment:
    """項目 2・3 の表の 1 行（勝ち・負けの区分。D44 §3.3 の 2・3、件数の守り）。

    - `trade_count` は区分の取引の件数、`r_count` はそのうち R が決まる取引の件数。
    - R の値（中央値と、境目以上の割合）は `r_count` が下限以上のときだけ持つ。pips の中央値は
      `trade_count` が下限以上のときだけ持つ（決定 D44-4、仮置き 21）。
    - `mfe_shares` は `MFE_THRESHOLDS_R` の順、`mae_shares` は `MAE_THRESHOLDS_R` の順の割合
      （0〜1）。
    """

    group: ExcursionGroup
    trade_count: int
    r_count: int
    mfe_median_r: Decimal | None
    mfe_shares: tuple[Decimal, ...] | None
    mae_median_r: Decimal | None
    mae_shares: tuple[Decimal, ...] | None
    mfe_median_pips: Decimal | None
    mae_median_pips: Decimal | None

    def __post_init__(self) -> None:
        if self.group not in (ExcursionGroup.WIN, ExcursionGroup.LOSS):
            raise KernelValueError("ExcursionSegment.group must be WIN or LOSS")
        _require_count(self.trade_count, "ExcursionSegment.trade_count")
        _require_count(self.r_count, "ExcursionSegment.r_count")
        for name in ("mfe_median_r", "mae_median_r", "mfe_median_pips", "mae_median_pips"):
            _optional_decimal(getattr(self, name), f"ExcursionSegment.{name}")
        for name, thresholds in (
            ("mfe_shares", MFE_THRESHOLDS_R),
            ("mae_shares", MAE_THRESHOLDS_R),
        ):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, tuple)
                or len(value) != len(thresholds)
                or not all(isinstance(item, Decimal) for item in value)
            ):
                raise KernelValueError(f"ExcursionSegment.{name} has one share per threshold")

    @property
    def r_values_shown(self) -> bool:
        """R の値を出すか（件数の守り）。"""
        return self.r_count >= MIN_EXCURSION_TRADES

    @property
    def pips_shown(self) -> bool:
        """pips の中央値を出すか（件数の守り）。"""
        return self.trade_count >= MIN_EXCURSION_TRADES


def _segment(group: ExcursionGroup, rows: Sequence[TradeExcursionRow]) -> ExcursionSegment:
    decided = [row for row in rows if row.mfe_r is not None]
    show_r = len(decided) >= MIN_EXCURSION_TRADES
    show_pips = len(rows) >= MIN_EXCURSION_TRADES
    mfe_r = [row.mfe_r for row in decided if row.mfe_r is not None]
    mae_r = [row.mae_r for row in decided if row.mae_r is not None]
    return ExcursionSegment(
        group=group,
        trade_count=len(rows),
        r_count=len(decided),
        mfe_median_r=_median(mfe_r) if show_r else None,
        mfe_shares=_shares(mfe_r, MFE_THRESHOLDS_R) if show_r else None,
        mae_median_r=_median(mae_r) if show_r else None,
        mae_shares=_shares(mae_r, MAE_THRESHOLDS_R) if show_r else None,
        mfe_median_pips=_median([row.mfe_pips for row in rows]) if show_pips else None,
        mae_median_pips=_median([row.mae_pips for row in rows]) if show_pips else None,
    )


@dataclass(frozen=True, slots=True)
class PostEntrySegment:
    """項目 4 の表の 1 行（時点 × 区分。D44 §3.3 の 4、件数の守り）。

    - 件数: 測れた取引（`measured_count`）、そのうち R が決まる取引（`r_count`）、区間の終わりで
      測れない取引（`past_run_end_count`）、記録が無くて測れない取引（`no_record_count`）。
    - 平均と中央値（R）は `r_count` が下限以上のときだけ、有利な向きに動いた割合と中央値（pips）は
      `measured_count` が下限以上のときだけ持つ。
    """

    horizon_minutes: int
    group: ExcursionGroup
    measured_count: int
    r_count: int
    past_run_end_count: int
    no_record_count: int
    mean_r: Decimal | None
    median_r: Decimal | None
    favorable_share: Decimal | None
    median_pips: Decimal | None

    def __post_init__(self) -> None:
        if self.horizon_minutes not in POST_ENTRY_HORIZON_MINUTES:
            raise KernelValueError("PostEntrySegment.horizon_minutes must be one of the horizons")
        if not isinstance(self.group, ExcursionGroup):
            raise KernelValueError("PostEntrySegment.group must be an ExcursionGroup")
        for name in ("measured_count", "r_count", "past_run_end_count", "no_record_count"):
            _require_count(getattr(self, name), f"PostEntrySegment.{name}")
        for name in ("mean_r", "median_r", "favorable_share", "median_pips"):
            _optional_decimal(getattr(self, name), f"PostEntrySegment.{name}")

    @property
    def r_values_shown(self) -> bool:
        """平均と中央値（R）を出すか（件数の守り）。"""
        return self.r_count >= MIN_EXCURSION_TRADES

    @property
    def counts_shown(self) -> bool:
        """有利な向きの割合と中央値（pips）を出すか（件数の守り）。"""
        return self.measured_count >= MIN_EXCURSION_TRADES


def _post_entry_segment(
    minutes: int, group: ExcursionGroup, rows: Sequence[TradeExcursionRow]
) -> PostEntrySegment:
    index = POST_ENTRY_HORIZON_MINUTES.index(minutes)
    moves = [row.post_entry[index] for row in rows]
    measured = [move for move in moves if move.status is PostEntryStatus.MEASURED]
    in_r = [move.move_r for move in measured if move.move_r is not None]
    show_r = len(in_r) >= MIN_EXCURSION_TRADES
    show_counts = len(measured) >= MIN_EXCURSION_TRADES
    return PostEntrySegment(
        horizon_minutes=minutes,
        group=group,
        measured_count=len(measured),
        r_count=len(in_r),
        past_run_end_count=sum(1 for move in moves if move.status is PostEntryStatus.PAST_RUN_END),
        no_record_count=sum(1 for move in moves if move.status is PostEntryStatus.NO_RECORD),
        mean_r=_mean(in_r) if show_r else None,
        median_r=_median(in_r) if show_r else None,
        favorable_share=_share(
            sum(1 for move in measured if move.move is not None and move.move > 0), len(measured)
        )
        if show_counts
        else None,
        median_pips=_median([move.move_pips for move in measured if move.move_pips is not None])
        if show_counts
        else None,
    )


@dataclass(frozen=True, slots=True)
class ExcursionTables:
    """項目 2・3・4 の表（D44 §3.3 の 2・3・4、決定 D44-4）。取引ごとの値から組む。

    - 件数: 対象の取引、R が決まる取引、決済の分足が決まらない取引、保有中に記録の無い分のある
      取引、引き分け（取引損益 0。勝ち・負けの行に入れない）の取引。
    - `segments` は勝ち・負けの 2 行（項目 2・3）。
    - 「最大含み益が `MFE_LOSS_THRESHOLD_R` 以上に届いたのに負けた取引」の件数（R が決まる負けの
      取引から数える）と、負けの取引に対する割合（負けの R が決まる取引が下限以上のときだけ）。
    - `post_entry` は時点ごとに全取引・勝ち・負けの 3 行（項目 4）。
    """

    trade_count: int
    r_count: int
    exit_undetermined_count: int
    unrecorded_trade_count: int
    break_even_count: int
    segments: tuple[ExcursionSegment, ...]
    mfe_reached_loss_count: int
    mfe_reached_loss_share: Decimal | None
    post_entry: tuple[PostEntrySegment, ...]

    def __post_init__(self) -> None:
        for name in (
            "trade_count",
            "r_count",
            "exit_undetermined_count",
            "unrecorded_trade_count",
            "break_even_count",
            "mfe_reached_loss_count",
        ):
            _require_count(getattr(self, name), f"ExcursionTables.{name}")
        if not isinstance(self.segments, tuple) or tuple(
            getattr(item, "group", None) for item in self.segments
        ) != (ExcursionGroup.WIN, ExcursionGroup.LOSS):
            raise KernelValueError("ExcursionTables.segments は勝ち・負けの 2 行をこの順に持つ")
        _optional_decimal(self.mfe_reached_loss_share, "ExcursionTables.mfe_reached_loss_share")
        expected = tuple(
            (minutes, group) for minutes in POST_ENTRY_HORIZON_MINUTES for group in ExcursionGroup
        )
        if (
            not isinstance(self.post_entry, tuple)
            or tuple(
                (getattr(item, "horizon_minutes", None), getattr(item, "group", None))
                for item in self.post_entry
            )
            != expected
        ):
            raise KernelValueError(
                "ExcursionTables.post_entry は時点ごとに全取引・勝ち・負けの 3 行をこの順に持つ"
            )


def excursion_tables(rows: Sequence[TradeExcursionRow]) -> ExcursionTables:
    """取引ごとの値から、項目 2・3・4 の表を組む（D44 §3.3 の 2・3・4、件数の守り）。"""
    rows = tuple(rows)
    if not all(isinstance(row, TradeExcursionRow) for row in rows):
        raise KernelValueError("excursion_tables requires TradeExcursionRow values")
    groups = {
        ExcursionGroup.ALL: rows,
        ExcursionGroup.WIN: tuple(row for row in rows if row.outcome is TradeOutcome.WIN),
        ExcursionGroup.LOSS: tuple(row for row in rows if row.outcome is TradeOutcome.LOSS),
    }
    losses = [row for row in groups[ExcursionGroup.LOSS] if row.mfe_r is not None]
    reached = sum(
        1 for row in losses if row.mfe_r is not None and row.mfe_r >= MFE_LOSS_THRESHOLD_R
    )
    return ExcursionTables(
        trade_count=len(rows),
        r_count=sum(1 for row in rows if row.mfe_r is not None),
        exit_undetermined_count=sum(1 for row in rows if row.exit_undetermined),
        unrecorded_trade_count=sum(1 for row in rows if row.unrecorded_minutes > 0),
        break_even_count=sum(1 for row in rows if row.outcome is TradeOutcome.BREAK_EVEN),
        segments=(
            _segment(ExcursionGroup.WIN, groups[ExcursionGroup.WIN]),
            _segment(ExcursionGroup.LOSS, groups[ExcursionGroup.LOSS]),
        ),
        mfe_reached_loss_count=reached,
        mfe_reached_loss_share=_share(reached, len(losses))
        if len(losses) >= MIN_EXCURSION_TRADES
        else None,
        post_entry=tuple(
            _post_entry_segment(minutes, group, groups[group])
            for minutes in POST_ENTRY_HORIZON_MINUTES
            for group in ExcursionGroup
        ),
    )


# --- 組 1 つの項目 2・3・4（診断の成果物の一部。D44 §6.1）--------------------------------------


class ExcursionStatus(Enum):
    """項目 2・3・4 を出せたか（D44 §6.1 の「出した」か「出せない（理由）」）。"""

    AVAILABLE = "AVAILABLE"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True, slots=True)
class ExcursionDiagnostics:
    """組 1 つの項目 2・3・4（取引ごとの値と表。D44 §3.3・§6.1）。

    1 分足が読めない（系列が snapshot に無い等）・値が解釈できないときは `UNAVAILABLE` で理由だけを
    持つ。項目 1（費用の前と後）はそれとは別に出る（判定は変わらない。D44 §6.2 の E3・E4）。
    """

    status: ExcursionStatus
    reason: str | None
    trades: tuple[TradeExcursionRow, ...]
    tables: ExcursionTables | None

    def __post_init__(self) -> None:
        if not isinstance(self.status, ExcursionStatus):
            raise KernelValueError("ExcursionDiagnostics.status must be an ExcursionStatus")
        if not isinstance(self.trades, tuple) or not all(
            isinstance(row, TradeExcursionRow) for row in self.trades
        ):
            raise KernelValueError("ExcursionDiagnostics.trades must be TradeExcursionRow values")
        if self.status is ExcursionStatus.UNAVAILABLE:
            if not isinstance(self.reason, str) or not self.reason:
                raise KernelValueError("ExcursionDiagnostics(UNAVAILABLE) carries a reason")
            if self.trades or self.tables is not None:
                raise KernelValueError("ExcursionDiagnostics(UNAVAILABLE) carries only a reason")
            return
        if self.reason is not None:
            raise KernelValueError("ExcursionDiagnostics(AVAILABLE).reason must be None")
        keys = [row.key for row in self.trades]
        if keys != sorted(set(keys)):
            raise KernelValueError(
                "ExcursionDiagnostics.trades は (fold, 取引の通し番号) の昇順で重ならない"
            )
        if self.tables != excursion_tables(self.trades):
            raise KernelValueError(
                "ExcursionDiagnostics.tables は取引ごとの値から組んだ項目 2・3・4 の表と一致する"
            )


def available_excursions(rows: Sequence[TradeExcursionRow]) -> ExcursionDiagnostics:
    """取引ごとの値から、組の項目 2・3・4 を組む。"""
    ordered = tuple(sorted(rows, key=lambda row: row.key))
    return ExcursionDiagnostics(
        status=ExcursionStatus.AVAILABLE,
        reason=None,
        trades=ordered,
        tables=excursion_tables(ordered),
    )


def unavailable_excursions(reason: str) -> ExcursionDiagnostics:
    """項目 2・3・4 を出せない組の値（理由だけ。判定は変えない）。"""
    return ExcursionDiagnostics(
        status=ExcursionStatus.UNAVAILABLE, reason=reason, trades=(), tables=None
    )
