"""事前スクリーニングの合図とランダムな時刻の値動きを、1 分足と 1 時間足から測る
（D46 §3.3・§3.4・§3.5。実装 PR 2。判定に使わない）。

実装 PR 1 の計算の核（`evaluation.domain.screening`）へ渡す材料を作る純粋関数と型である。

- **事前スクリーニングの期間**（決定 D46-3、§3.5）: fold の中で始まりが一番早い選定区間（最初の
  選定区間）。どの fold の検証区間とも重ならないことを確かめ、重なれば構造エラーで止める
  （`screening_period`）。
- **1 分足の帯**（`MinuteTape`）: 事前スクリーニングの期間の bid の 1 分足（期間の外の足を
  持たない）。合図とランダムな時刻の起点の価格（`screening.start_price`。
  決定 D46-P3・D46-I2）・4 つの時点の値動き（D44 の項目 4 の関数 `trade_excursions.post_entry_moves`
  をそのまま使う。決定 D46-4・D46-P4）・24 時間までの最大含み益と最大含み損（エッジ比の材料。
  決定 D46-I6）を、同じ作り方で測る。
- **1 時間足の ATR**（`HourlyAtr`。決定 D46-P5）: その時刻に公開済みの 1 時間足の ATR（14 本）。
  真の値幅（前の足の終値との差を含めた最大）の 14 本の単純平均で、事前スクリーニングの期間の中の 1
  時間足だけから作る（実装 PR 2 の仮置き。D46 第0.6節）。
- **候補**（決定 D46-P6）: 期間の中の 1 分足の始まりの時刻のうち、24 時間後も期間の中に入り、ATR が
  決まって 0 より大きい時刻（`screening_candidates`）。

**先読みの守り**（D46 §3.8）: 帯と ATR は事前スクリーニングの期間の中の足だけを持ち、期間の外の足や
研究期間の外（2024-01-01 以降）に届く期間を渡されると、何も計算せずに構造エラー（D44 の
`MinuteWindowViolation`）で止める。時点の値動きは、その時点までに公開済みの足だけで測る。

**判定に使わない**（D46 §3.8 の 5）: 本モジュールの型は判定・選定の関数（`domain.search`）の引数に
も、判定の結果の型の項目にも現れない（`tests/unit/evaluation/test_screening_moves_not_judged.py`）。

どれも実時計・乱数・ファイルを読まない純粋関数である（十進数だけで計算し `float` を使わない）。
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, localcontext
from typing import Final

from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.backtest.domain.policies import FixedSpread
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price, decimal_from_int, kernel_context
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.domain.screening import (
    ATR_PERIOD,
    SCREENING_HORIZON_MINUTES,
    CandidateMoves,
    ExcursionPair,
    ScreeningSignal,
    is_candidate_start,
    start_price,
)
from odyssey_fx.evaluation.domain.splits import Fold
from odyssey_fx.evaluation.domain.trade_excursions import (
    MinuteSpread,
    MinuteWindowViolation,
    PostEntryMove,
    PostEntryStatus,
    post_entry_moves,
    require_minute_bars,
    require_minute_spread,
    require_minute_window,
    spread_at,
)
from odyssey_fx.marketdata.domain.bar import Bar

__all__ = [
    "HourlyAtr",
    "MinuteTape",
    "measure_candidate",
    "measure_signal",
    "screening_candidates",
    "screening_period",
]

_MINUTE: Final = timedelta(minutes=1)
_HOUR: Final = timedelta(hours=1)

#: 起点の 1 分足を探す長さ（最初の時点。決定 D46-I2）。この長さの中に入る 1 分足は高々この本数。
_START_SPAN_MINUTES: Final = min(SCREENING_HORIZON_MINUTES)

#: 最大含み益・最大含み損を測る長さ（24 時間。決定 D46-I6）。
_EXCURSION_SPAN: Final = timedelta(minutes=max(SCREENING_HORIZON_MINUTES))

#: 起点の足から、最も遠い時点（24 時間）より前に始まりうる 1 分足の本数の上限。1 分足は始まりが
#: 重ならないので、起点の足（判断時刻以後の最初の足）からこの本数だけを渡せば、時点の値動きと
#: 24 時間の含み益・含み損に使う足は全部入る（足の並び全体を毎回二分探索しないための切り出し）。
_HORIZON_SPAN_BARS: Final = max(SCREENING_HORIZON_MINUTES)


# --- 事前スクリーニングの期間（決定 D46-3）--------------------------------------------------------


def screening_period(folds: Sequence[Fold]) -> Interval:
    """事前スクリーニングの期間 = 始まりが一番早い選定区間（最初の選定区間。決定 D46-3、§3.5）。

    その区間がどの fold の検証区間とも重ならないことを確かめる（研究ポリシー第 6 版の分割では
    端数の fold の選定区間 2017-03-25〜2019-03-23 がこれに当たる。D46 第2節の事実 6）。重なれば、
    事前スクリーニングが検証区間を見ることになるので `MinuteWindowViolation`（構造エラー）で止める。
    研究期間の外（2024-01-01 以降）に届く区間も同じ構造エラー。
    """
    items = tuple(folds)
    if not items or not all(isinstance(fold, Fold) for fold in items):
        raise KernelValueError("screening_period requires one or more Fold values")
    first = min(items, key=lambda fold: (fold.train.start.value, fold.fold_index))
    period = first.train
    for fold in items:
        if period.overlaps(fold.validation):
            raise MinuteWindowViolation(
                f"the first selection interval [{period.start}, {period.end}) overlaps the"
                f" validation interval of fold {fold.fold_index}; the screening would see a"
                " validation interval (D46 §3.5, 決定 D46-3)"
            )
    require_minute_window(period, period)
    return period


# --- 1 分足の帯（決定 D46-P3・D46-P4・D46-I2・D46-I6）--------------------------------------------


@dataclass(frozen=True, slots=True)
class MinuteTape:
    """事前スクリーニングの期間の bid の 1 分足（始まりの昇順）と、値動きを価格にする材料。

    - `bars` は期間に収まる 1 分足（期間の外の足を持たない）。`published_at` は足の公開時刻
      （その実験の遅延シナリオを当てた as-of の公開時刻）を返す関数で、時点の値動きの足を選ぶ
      ときだけ使う。
    - `spread_model` は run の提示価格の幅のモデル（買いの起点と売りの決済する側の価格を bid から
      作る。幅の表を使う run では、足の始まりの時刻のマスの幅を引く物。D50 第8.3節）、`pip_size` は
      銘柄仕様の pip の大きさ。

    `build` で作る（始まりの並び・高値・安値の並びを 1 回だけ作る）。幅の表を使う run では、売りの
    決済する側の価格（足ごとにその足の時刻のマスの幅を足した ask の高値・安値）の並び `ask_highs`・
    `ask_lows` も 1 回だけ作る（最大・最小は足ごとに幅を足してから取る。D50 第8.3節）。固定の幅の
    run では `None` で、bid の最大・最小に固定の幅を足す（今と同じ値）。
    """

    period: Interval
    bars: tuple[Bar, ...]
    starts: tuple[UtcTime, ...]
    highs: tuple[Decimal, ...]
    lows: tuple[Decimal, ...]
    published_at: Callable[[Bar], UtcTime]
    spread_model: MinuteSpread
    pip_size: Decimal
    ask_highs: tuple[Decimal, ...] | None = None
    ask_lows: tuple[Decimal, ...] | None = None

    @classmethod
    def build(
        cls,
        *,
        period: Interval,
        bars: Sequence[Bar],
        published_at: Callable[[Bar], UtcTime],
        spread_model: MinuteSpread,
        pip_size: Decimal,
    ) -> MinuteTape:
        """帯を作る（期間の外の足があれば、何も計算せずに `MinuteWindowViolation`）。"""
        if not isinstance(period, Interval):
            raise KernelValueError("MinuteTape.build requires an Interval")
        require_minute_window(period, period)
        items = tuple(bars)
        require_minute_bars(items)
        for bar in items:
            if bar.bar_start < period.start or bar.bar_end > period.end:
                raise MinuteWindowViolation(
                    f"the minute bar {bar.bar_start} lies outside the screening period"
                    f" [{period.start}, {period.end}); nothing was computed (D46 §3.8)"
                )
        if not callable(published_at):
            raise KernelValueError("MinuteTape.build requires a published_at function")
        require_minute_spread(spread_model, "MinuteTape.build")
        if not isinstance(pip_size, Decimal) or not pip_size.is_finite() or pip_size <= 0:
            raise KernelValueError("MinuteTape.build requires a positive pip size")
        ask_highs: tuple[Decimal, ...] | None = None
        ask_lows: tuple[Decimal, ...] | None = None
        if not isinstance(spread_model, FixedSpread):
            with localcontext(kernel_context()):
                cells = [spread_at(spread_model, bar.bar_start) for bar in items]
                pairs = list(zip(cells, items, strict=True))
                ask_highs = tuple(cell.ask_from_bid(bar.high).value for cell, bar in pairs)
                ask_lows = tuple(cell.ask_from_bid(bar.low).value for cell, bar in pairs)
        return cls(
            period=period,
            bars=items,
            starts=tuple(bar.bar_start for bar in items),
            highs=tuple(bar.high.value for bar in items),
            lows=tuple(bar.low.value for bar in items),
            published_at=published_at,
            spread_model=spread_model,
            pip_size=pip_size,
            ask_highs=ask_highs,
            ask_lows=ask_lows,
        )

    def _start(
        self, side: OrderSide, decision_time: UtcTime, span: int = _START_SPAN_MINUTES
    ) -> tuple[int, Price] | None:
        """起点の 1 分足の位置と起点の価格（`screening.start_price` と同じ足。決定 D46-I2）。

        判断時刻以後に始まる最初の足から `span` 本だけを渡す（1 分足は始まりが重ならないので、
        判断時刻から 15 分より前に始まる足は最初の 15 本の中に必ず入る。起点の足は最初の 1 本）。
        """
        index = bisect_left(self.starts, decision_time)
        price = start_price(
            side=side,
            decision_time=decision_time,
            bars=self.bars[index : index + span],
            spread_model=self.spread_model,
        )
        return None if price is None else (index, price)

    def _start_spread(self, first: int) -> Decimal | None:
        """起点の足の時刻のマスの幅（1 往復の費用の材料。D50 第8.3節）。

        固定の幅の run は `None`（事前スクリーニングの段が渡す固定の幅を今までどおり使う）。
        """
        if isinstance(self.spread_model, FixedSpread):
            return None
        return spread_at(self.spread_model, self.starts[first]).offset.value

    def _moves(
        self,
        side: OrderSide,
        decision_time: UtcTime,
        first: int,
        start: Price,
        price_r: Decimal | None,
    ) -> tuple[PostEntryMove, ...]:
        end = first + _HORIZON_SPAN_BARS
        return post_entry_moves(
            side=side,
            entry_time=decision_time,
            entry_price=start,
            first=0,
            starts=self.starts[first:end],
            bars=self.bars[first:end],
            published_at=self.published_at,
            run_end=self.period.end,
            spread_model=self.spread_model,
            pip_size=self.pip_size,
            price_r=price_r,
        )

    def _excursion(
        self, side: OrderSide, decision_time: UtcTime, first: int, start: Price
    ) -> ExcursionPair | None:
        """24 時間までの最大含み益と最大含み損（決済する側の価格。不利を正。決定 D46-I6）。

        起点の足から、判断時刻 ＋ 24 時間より前に始まる足までの高値・安値で測る（D44 の項目 2・3 と
        同じく、決済する側の価格は買いは bid、売りは bid から作る ask）。24 時間後が期間の終わりを
        越えるか、足が 1 本も無ければ `None`。
        """
        end = decision_time + _EXCURSION_SPAN
        if end > self.period.end:
            return None
        last = first + bisect_left(self.starts[first : first + _HORIZON_SPAN_BARS], end)
        if last <= first:
            return None
        high = max(self.highs[first:last])
        low = min(self.lows[first:last])
        with localcontext(kernel_context()):
            if side is OrderSide.BUY:
                favorable = high - start.value
                adverse = start.value - low
            else:
                if self.ask_highs is None or self.ask_lows is None:
                    # 固定の幅: どの足も同じ幅なので、bid の最大・最小に幅を足すのと同じ。
                    fixed = spread_at(self.spread_model, self.starts[first])
                    best = fixed.ask_from_bid(Price(low)).value
                    worst = fixed.ask_from_bid(Price(high)).value
                else:
                    # 幅の表: 足ごとに幅を足した ask の最小・最大（D50 第8.3節）。
                    best = min(self.ask_lows[first:last])
                    worst = max(self.ask_highs[first:last])
                favorable = start.value - best
                adverse = worst - start.value
        return ExcursionPair(favorable=favorable, adverse=adverse)


def _no_record() -> tuple[PostEntryMove, ...]:
    return tuple(
        PostEntryMove(
            horizon_minutes=minutes,
            status=PostEntryStatus.NO_RECORD,
            move=None,
            move_pips=None,
            move_r=None,
        )
        for minutes in SCREENING_HORIZON_MINUTES
    )


def _price_r(side: OrderSide, start: Price, stop_loss: Price | None) -> Decimal | None:
    """価格の R（起点の価格と最初のストップロスの差。D44 の `_price_r` と同じ向き）。

    買いは起点 − ストップロス、売りはストップロス − 起点。0 以下（ストップロスが起点の価格と同じか
    有利な側）なら決まらない（`None`。決定 D46-4、§3.3 の単位）。
    """
    if stop_loss is None:
        return None
    with localcontext(kernel_context()):
        value = (
            start.value - stop_loss.value
            if side is OrderSide.BUY
            else stop_loss.value - start.value
        )
    return value if value > 0 else None


def measure_signal(
    tape: MinuteTape,
    *,
    decision_time: UtcTime,
    side: OrderSide,
    stop_loss: Price | None,
    atr: Decimal | None,
) -> ScreeningSignal:
    """合図 1 つの材料（起点の価格・価格の R・4 つの時点の値動き・24 時間の含み益と含み損）。

    起点の 1 分足が決まらない合図（判断時刻から 15 分より前に始まる足が無い）は、全時点を
    「1 分足の記録が無い」とし、価格の R と含み益・含み損を持たない（決定 D46-I2）。判断時刻が
    事前スクリーニングの期間の外なら `MinuteWindowViolation`（呼び出し側が期間の中の合図だけを
    渡す）。
    """
    if not isinstance(tape, MinuteTape):
        raise KernelValueError("measure_signal requires a MinuteTape")
    if not isinstance(decision_time, UtcTime) or not isinstance(side, OrderSide):
        raise KernelValueError("measure_signal requires a UtcTime and an OrderSide")
    if stop_loss is not None and not isinstance(stop_loss, Price):
        raise KernelValueError("measure_signal.stop_loss must be a Price or None")
    if not tape.period.contains(decision_time):
        raise MinuteWindowViolation(
            f"the signal at {decision_time} is outside the screening period"
            f" [{tape.period.start}, {tape.period.end}); nothing was computed (D46 §3.8)"
        )
    found = tape._start(side, decision_time)
    if found is None:
        return ScreeningSignal(
            decision_time=decision_time,
            side=side,
            price_r=None,
            atr=atr,
            moves=_no_record(),
            excursion=None,
        )
    first, start = found
    price_r = _price_r(side, start, stop_loss)
    return ScreeningSignal(
        decision_time=decision_time,
        side=side,
        price_r=price_r,
        atr=atr,
        moves=tape._moves(side, decision_time, first, start, price_r),
        excursion=tape._excursion(side, decision_time, first, start),
        start_spread=tape._start_spread(first),
    )


def measure_candidate(
    tape: MinuteTape, *, moment: UtcTime, side: OrderSide, atr: Decimal | None
) -> CandidateMoves:
    """候補の時刻 1 つを、ある向きで入ったとしたときの値動き（合図と同じ作り方。決定 D46-P3）。

    候補は 1 分足の始まりの時刻で、24 時間後も期間の中に入る（決定 D46-P6）ので、4 つの時点・
    ATR・24 時間の含み益と含み損は欠けないはずである。欠けたとき（1 分足の記録の異常・ATR が
    決まらない）は、数を黙って減らさずに `KernelValueError` で止める（決定 D46-I5。呼び出し側が
    「出せない（理由）」にする）。
    """
    if not isinstance(tape, MinuteTape) or not isinstance(moment, UtcTime):
        raise KernelValueError("measure_candidate requires a MinuteTape and a UtcTime")
    if not is_candidate_start(moment, tape.period):
        raise MinuteWindowViolation(
            f"the candidate {moment} is outside the screening period or its last horizon passes"
            " the period end; nothing was computed (D46 §3.8, 決定 D46-P6)"
        )
    # 候補は 1 分足の始まりの時刻なので、起点の足は候補の時刻の足そのもの（最初の 1 本だけを渡す）。
    found = tape._start(side, moment, span=1)
    if found is None or tape.starts[found[0]] != moment:
        raise KernelValueError(
            f"the candidate {moment} is not the start of a 1-minute bar of the screening period"
            " (決定 D46-P6)"
        )
    if atr is None or atr <= 0:
        raise KernelValueError(f"the candidate {moment} has no ATR above 0 (決定 D46-P5)")
    first, start = found
    moves = tape._moves(side, moment, first, start, None)
    values: list[Decimal] = []
    for move in moves:
        if move.status is not PostEntryStatus.MEASURED or move.move is None:
            raise KernelValueError(
                f"the candidate {moment} has no measured move at {move.horizon_minutes} minutes"
                " (決定 D46-I5)"
            )
        values.append(move.move)
    excursion = tape._excursion(side, moment, first, start)
    if excursion is None:  # pragma: no cover - 候補は 24 時間後も期間の中で、起点の足を持つ
        raise KernelValueError(f"the candidate {moment} has no 24-hour excursion (決定 D46-I5)")
    return CandidateMoves(atr=atr, moves=tuple(values), excursion=excursion)


# --- 1 時間足の ATR（決定 D46-P5）-----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HourlyAtr:
    """その時刻に公開済みの 1 時間足の ATR（14 本。決定 D46-P5）。

    `starts` は 1 時間足の始まり（昇順）、`values` はその足までの直近 `ATR_PERIOD` ＋ 1 本で作った
    ATR（足が `ATR_PERIOD` ＋ 1 本そろうまでは `None`）、`ready` はその ATR の計算に使う足が全部
    公開済みになる時刻（使う足の公開時刻の最大。ATR が無い足はその足の公開時刻）。`build` で作る。
    """

    starts: tuple[UtcTime, ...]
    values: tuple[Decimal | None, ...]
    ready: tuple[UtcTime, ...]

    @classmethod
    def build(
        cls, *, period: Interval, bars: Sequence[Bar], published_at: Callable[[Bar], UtcTime]
    ) -> HourlyAtr:
        """事前スクリーニングの期間の中の 1 時間足から作る（期間の外の足があれば構造エラー）。

        真の値幅 = max(高値 − 安値, |高値 − 前の足の終値|, |安値 − 前の足の終値|)。ATR = 直近
        `ATR_PERIOD` 本の真の値幅の単純平均（前の足の終値が要るので、足が `ATR_PERIOD` ＋ 1 本
        そろってから決まる）。
        """
        if not isinstance(period, Interval):
            raise KernelValueError("HourlyAtr.build requires an Interval")
        require_minute_window(period, period)
        items = tuple(bars)
        previous_start: UtcTime | None = None
        for bar in items:
            if not isinstance(bar, Bar):
                raise KernelValueError("HourlyAtr.build requires Bar values")
            if bar.bar_end - bar.bar_start != _HOUR:
                raise KernelValueError(
                    f"HourlyAtr.build requires 1-hour bars, got {bar.bar_start}..{bar.bar_end}"
                )
            if previous_start is not None and bar.bar_start <= previous_start:
                raise KernelValueError("HourlyAtr.build requires the bars in ascending order")
            if bar.bar_start < period.start or bar.bar_end > period.end:
                raise MinuteWindowViolation(
                    f"the hourly bar {bar.bar_start} lies outside the screening period"
                    f" [{period.start}, {period.end}); nothing was computed (D46 §3.8)"
                )
            previous_start = bar.bar_start
        published: list[UtcTime] = []
        for bar in items:
            moment = published_at(bar)
            if not isinstance(moment, UtcTime):
                raise KernelValueError("HourlyAtr.build requires UtcTime publication times")
            published.append(moment)
        ranges: list[Decimal] = []
        values: list[Decimal | None] = []
        divisor = decimal_from_int(ATR_PERIOD)
        with localcontext(kernel_context()):
            for index, bar in enumerate(items):
                if index == 0:
                    values.append(None)
                    continue
                close = items[index - 1].close.value
                high = bar.high.value
                low = bar.low.value
                ranges.append(max(high - low, abs(high - close), abs(low - close)))
                if len(ranges) < ATR_PERIOD:
                    values.append(None)
                    continue
                total = decimal_from_int(0)
                for value in ranges[-ATR_PERIOD:]:
                    total = total + value
                values.append(total / divisor)
        # ATR の計算に使う足（直近 `ATR_PERIOD` ＋ 1 本）が全部公開済みになる時刻。遅延シナリオで
        # 前の足の公開が遅れても、まだ公開されていない足を含む ATR は使わず、計算に使わない足の
        # 遅れは待たない。
        ready = tuple(
            published[index]
            if values[index] is None
            else max(published[index - ATR_PERIOD : index + 1])
            for index in range(len(items))
        )
        return cls(
            starts=tuple(bar.bar_start for bar in items),
            values=tuple(values),
            ready=ready,
        )

    def at(self, moment: UtcTime) -> Decimal | None:
        """`moment` に使える最後の ATR（使う足が全部公開済みの ATR のうち、一番新しい足のもの）。

        `moment` より前に始まった足から新しい順に見て、計算に使う足が全部公開済みの最初の足の
        ATR を返す（無ければ `None`）。
        """
        index = bisect_right(self.starts, moment) - 1
        while index >= 0 and self.ready[index] > moment:
            index -= 1
        return None if index < 0 else self.values[index]


# --- 候補（決定 D46-P6）--------------------------------------------------------------------------


def screening_candidates(tape: MinuteTape, atr: HourlyAtr) -> tuple[tuple[UtcTime, Decimal], ...]:
    """ランダムな時刻の候補と、その時刻の ATR（決定 D46-P5・D46-P6。`candidate_pool` へ渡す）。

    帯の 1 分足の始まりの時刻（市場が開いていて記録のある分）のうち、24 時間後も期間の中に入り
    （`is_candidate_start`）、その時刻に公開済みの ATR が決まって 0 より大きい時刻。
    """
    if not isinstance(tape, MinuteTape) or not isinstance(atr, HourlyAtr):
        raise KernelValueError("screening_candidates requires a MinuteTape and an HourlyAtr")
    found: list[tuple[UtcTime, Decimal]] = []
    # `is_candidate_start` と同じ条件（期間の中で、24 時間後が期間の終わり以前）を、時刻の値で
    # 1 回だけ作った境と比べる（候補 約 75 万個で毎回時刻を足さないため）。
    first = tape.period.start.value
    last = (tape.period.end - _EXCURSION_SPAN).value
    for start in tape.starts:
        if not first <= start.value <= last:
            continue
        value = atr.at(start)
        if value is not None and value > 0:
            found.append((start, value))
    return tuple(found)
