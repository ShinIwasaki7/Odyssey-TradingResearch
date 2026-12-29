"""人工の取引の列の生成器（D31 §3。人工の値だけ）。

- 人工の取引日（D31 の仮置き 6）: 研究ポリシーの評価範囲の中の月〜金の日の終わり 21:00Z。祝日を
  置かない。**2024 年以降の日付は作らない**（D31 §6.3、受入テスト DC-7）。日付はラベルで、相場の値
  ではない。
- 1 取引の結果 `X`（R 単位。1 取引で負けたときの損失を 1 とする単位。D31 §3.1）: 確率 `p` で
  `+b`、`1 − p` で `−1`。1 取引あたりのシャープ比 `s = E[X] ÷ sd(X)` とリスクリワード `b` から
  `p` を二分法で解く（`win_probability`）。費用 `c`（R 単位）は全取引から引く（`X − c`）。
- 取引の起きる日（D31 §3.1）: 取引日ごとに確率 `f ÷ 260` で入場し、`holding_days` 取引日の後の
  日の終わりに決済する。run の区間の境目をまたぐ取引は作らない（D31 の仮置き 7）。
- 試行どうしの共有（D31 §3.2）: 繰り返しごとに共有の入場の日と共有の一様乱数 `u` の列を 1 本作り、
  各試行は共有の各取引を確率 `ρ` で使い、残りは自分の日と `u` を確率 `(1 − ρ) × f ÷ 260` で引く。
  勝ち負けは `u < p_試行` で決める（共有の取引の勝ち負けが試行の間でそろう）。
- 優位性の衰え（D31 §3.3）: 変化点より後に入場した取引は優位性 0（`p = 1 ÷ (b + 1)`）。
- 格子の形（D31 §3.2、仮置き 10・18）: `smooth_edges`（中央の試行が `s`、1 段離れるごとに下げる）と
  `spike_edges`（中央の 1 試行だけ `s`）。下げ方（線形か幾何か）は呼び出し側が明示する。

乱数は標準ライブラリの `random.Random` だけを使う（D31 の仮置き 13）。同じ seed・同じ設定なら同じ
列になる。取引が区間をまたぐかどうかで捨てる取引も、乱数を引いてから捨てる（引く回数を設定と seed
だけで決め、捨てる規則が乱数の並びをずらさないようにする）。
"""

from __future__ import annotations

import bisect
import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from enum import Enum
from typing import Final

from odyssey_fx.common.money import decimal_from_int, kernel_context
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.domain.metrics import TRADING_DAYS_PER_YEAR

__all__ = [
    "DAY_END_HOUR",
    "SYNTHETIC_DATE_LIMIT",
    "DecayForm",
    "Scenario",
    "SyntheticCalendar",
    "SyntheticRangeError",
    "SyntheticTrade",
    "center_index",
    "generate_trades",
    "smooth_edges",
    "spike_edges",
    "win_probability",
]

#: 作ってよい日付の上限（この時刻より前だけ）。2024 年以降の値を開かず、日付も作らない
#: （ADR-0037 第1項、D31 §6.3）。研究ポリシーの値ではなく決定記録の境目である。
SYNTHETIC_DATE_LIMIT: Final = UtcTime.from_components(2024, 1, 1)

#: 人工の取引日の終わりの時刻（UTC の時。D31 の仮置き 6）。
DAY_END_HOUR: Final = 21

#: 1 取引あたりのシャープ比の大きさの上限（二分法が浮動小数の端に届かない範囲）。
_EDGE_LIMIT: Final = 10

_BISECTION_STEPS: Final = 100


class SyntheticRangeError(ValueError):
    """評価範囲の外か 2024 年以降の日付を作ろうとした（D31 §6.3、受入テスト DC-7）。"""


# --- 人工の取引日 -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SyntheticCalendar:
    """評価範囲の中の人工の取引日の終わりの列（D31 の仮置き 6）。

    `ends` は評価範囲 `(start, end]` に入る月〜金の `DAY_END_HOUR` 時（UTC）の昇順。祝日は置かない。
    """

    evaluation_range: Interval
    ends: tuple[UtcTime, ...]

    @classmethod
    def of(cls, evaluation_range: Interval) -> SyntheticCalendar:
        """評価範囲から人工の取引日を作る。範囲が 2024 年以降に及ぶなら止まる。"""
        if not isinstance(evaluation_range, Interval):
            raise TypeError("SyntheticCalendar.of requires an Interval")
        if evaluation_range.end > SYNTHETIC_DATE_LIMIT:
            raise SyntheticRangeError(
                f"評価範囲の終わり {evaluation_range.end} が {SYNTHETIC_DATE_LIMIT} より後。"
                "2024 年以降の日付は作らない（D31 §6.3、ADR-0037 第1項）"
            )
        ends: list[UtcTime] = []
        day: date = evaluation_range.start.value.date()
        last: date = evaluation_range.end.value.date()
        while day <= last:
            if day.weekday() < 5:
                end = UtcTime(datetime(day.year, day.month, day.day, DAY_END_HOUR, tzinfo=UTC))
                if evaluation_range.start < end <= evaluation_range.end:
                    ends.append(end)
            day = day + timedelta(days=1)
        calendar = cls(evaluation_range=evaluation_range, ends=tuple(ends))
        calendar.require_inside(evaluation_range)
        return calendar

    def require_inside(self, interval: Interval) -> None:
        """区間が評価範囲の中で、2024 年以降に及ばないことを確かめる（外なら止まる）。"""
        if (
            interval.start < self.evaluation_range.start
            or interval.end > self.evaluation_range.end
            or interval.end > SYNTHETIC_DATE_LIMIT
        ):
            raise SyntheticRangeError(
                f"区間 {interval} が評価範囲 {self.evaluation_range} の外か、2024 年以降に及ぶ"
                "（D31 §6.3）"
            )

    def indices(self, interval: Interval) -> range:
        """区間 `(start, end]` に終わりが入る取引日の番号（評価範囲の外の区間は止まる）。"""
        self.require_inside(interval)
        values = [item.value for item in self.ends]
        low = bisect.bisect_right(values, interval.start.value)
        high = bisect.bisect_right(values, interval.end.value)
        return range(low, high)


# --- 1 取引の勝ちの確率 -------------------------------------------------------------------


def win_probability(edge: Decimal, reward_risk: Decimal) -> float:
    """1 取引あたりのシャープ比 `edge` とリスクリワード `reward_risk` から勝ちの確率 `p` を解く。

    `p(b + 1) − 1 = s(b + 1)√(p(1 − p))` を二分法で解く（D31 §3.1）。左辺 ÷ 右辺の比は `p` について
    単調に増えるので、解は 1 つ。`s = 0` なら `p = 1 ÷ (b + 1)`。
    """
    if not isinstance(edge, Decimal) or not edge.is_finite():
        raise ValueError("edge must be a finite Decimal")
    if not isinstance(reward_risk, Decimal) or not reward_risk.is_finite() or reward_risk <= 0:
        raise ValueError("reward_risk must be a positive Decimal")
    if abs(edge) > _EDGE_LIMIT:
        raise ValueError(f"edge must be within ±{_EDGE_LIMIT} (a Sharpe ratio per trade)")
    target = float(edge)
    width = float(reward_risk) + 1.0
    low, high = 0.0, 1.0
    for _ in range(_BISECTION_STEPS):
        middle = (low + high) / 2.0
        if middle <= 0.0 or middle >= 1.0:
            break
        ratio = (middle * width - 1.0) / (width * math.sqrt(middle * (1.0 - middle)))
        if ratio < target:
            low = middle
        else:
            high = middle
    return (low + high) / 2.0


# --- 格子の形 -----------------------------------------------------------------------------


class DecayForm(Enum):
    """滑らかな形で、中央から 1 段離れるごとに優位性をどう下げるか（D31 §3.2、仮置き 10）。

    D31 の文言「1 段ごとに `s` を 3 割ずつ下げる」は、線形（`s × (1 − 0.3 × 段数)`）と幾何
    （`s × 0.7^段数`）のどちらにも読めるので、ツールは両方を持ち、呼び出し側が明示する
    （既定を置かない）。
    """

    #: `s × (1 − step × 段数)`（端では 0 より下がりうる）。
    LINEAR = "LINEAR"
    #: `s × (1 − step)^段数`（0 に近づくが符号は変わらない）。
    GEOMETRIC = "GEOMETRIC"


def center_index(trial_count: int) -> int:
    """格子の中央の試行の番号（偶数の数では中央の 2 つの小さい方）。"""
    if isinstance(trial_count, bool) or not isinstance(trial_count, int) or trial_count < 1:
        raise ValueError("trial_count must be a positive int")
    return (trial_count - 1) // 2


def smooth_edges(
    center_edge: Decimal, trial_count: int, *, step: Decimal, form: DecayForm
) -> tuple[Decimal, ...]:
    """滑らかな形の試行ごとの優位性（中央が `center_edge`。D31 §3.2）。"""
    if not isinstance(form, DecayForm):
        raise ValueError("form must be a DecayForm")
    if not isinstance(step, Decimal) or not (0 <= step <= 1):
        raise ValueError("step must be a Decimal within [0, 1]")
    middle = center_index(trial_count)
    one = decimal_from_int(1)
    edges: list[Decimal] = []
    with localcontext(kernel_context()):
        for index in range(trial_count):
            distance = decimal_from_int(abs(index - middle))
            if form is DecayForm.LINEAR:
                factor = one - step * distance
            else:
                factor = (one - step) ** abs(index - middle)
            edges.append(center_edge * factor)
    return tuple(edges)


def spike_edges(center_edge: Decimal, trial_count: int) -> tuple[Decimal, ...]:
    """尖った形の試行ごとの優位性（中央の 1 試行だけ `center_edge`、他は 0。D31 の仮置き 18）。"""
    middle = center_index(trial_count)
    zero = decimal_from_int(0)
    return tuple(center_edge if index == middle else zero for index in range(trial_count))


# --- 検査の組 -----------------------------------------------------------------------------


def _require_decimal(value: object, label: str) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"Scenario.{label} must be a finite Decimal")
    return value


@dataclass(frozen=True, slots=True)
class Scenario:
    """検査の組 1 つの母数（すべて人工の値。D31 §3.4、仮置き 2）。

    - `trial_edges`: 試行ごとの 1 取引あたりのシャープ比 `s`（添字が試行の番号）。
    - `reward_risk`: リスクリワード `b`。`cost`: 1 取引あたりの費用（R 単位）。
    - `trades_per_year`: 1 試行の年あたりの入場の回数の期待値 `f`（取引日 260 日で割る）。
    - `shared_ratio`: 試行どうしの共有の割合 `ρ`。
    - `decline_from_fold`: 優位性が消える変化点（その fold の検証の区間の始まり）。無ければ `None`。
    - `holding_days`: 保有の取引日の数（D31 §3.1 の 2）。
    """

    name: str
    trial_edges: tuple[Decimal, ...]
    reward_risk: Decimal
    cost: Decimal
    trades_per_year: Decimal
    shared_ratio: Decimal
    decline_from_fold: int | None = None
    holding_days: int = 2

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("Scenario.name must be a non-empty str")
        if not isinstance(self.trial_edges, tuple) or not self.trial_edges:
            raise ValueError("Scenario.trial_edges must be a non-empty tuple")
        for edge in self.trial_edges:
            _require_decimal(edge, "trial_edges")
            if abs(edge) > _EDGE_LIMIT:
                raise ValueError(f"Scenario.trial_edges must be within ±{_EDGE_LIMIT}")
        if _require_decimal(self.reward_risk, "reward_risk") <= 0:
            raise ValueError("Scenario.reward_risk must be > 0")
        if _require_decimal(self.cost, "cost") < 0:
            raise ValueError("Scenario.cost must be >= 0")
        frequency = _require_decimal(self.trades_per_year, "trades_per_year")
        if not (0 <= frequency <= TRADING_DAYS_PER_YEAR):
            raise ValueError("Scenario.trades_per_year must be within [0, 260]")
        if not (0 <= _require_decimal(self.shared_ratio, "shared_ratio") <= 1):
            raise ValueError("Scenario.shared_ratio must be within [0, 1]")
        if self.decline_from_fold is not None and (
            isinstance(self.decline_from_fold, bool)
            or not isinstance(self.decline_from_fold, int)
            or self.decline_from_fold < 0
        ):
            raise ValueError("Scenario.decline_from_fold must be an int >= 0 or None")
        if (
            isinstance(self.holding_days, bool)
            or not isinstance(self.holding_days, int)
            or self.holding_days < 1
        ):
            raise ValueError("Scenario.holding_days must be an int >= 1")

    @property
    def trial_count(self) -> int:
        """試行の数（格子の 1 軸の長さ。D31 の仮置き 10）。"""
        return len(self.trial_edges)


@dataclass(frozen=True, slots=True)
class SyntheticTrade:
    """人工の取引 1 件（入場と決済の取引日の番号、勝ち負け、共有の取引か、`X − c`）。"""

    trial_index: int
    entry_day: int
    exit_day: int
    win: bool
    shared: bool
    outcome_r: Decimal


def _valid_entries(
    calendar: SyntheticCalendar, holding_days: int, boundaries: Sequence[UtcTime]
) -> tuple[bool, ...]:
    """取引日ごとに、その日に入場した取引が区間の境目をまたがず評価範囲の中で決済できるか。"""
    marks = sorted({item.value for item in boundaries})
    ends = calendar.ends
    found: list[bool] = []
    for day in range(len(ends)):
        exit_day = day + holding_days
        if exit_day >= len(ends):
            found.append(False)
            continue
        entry, closing = ends[day].value, ends[exit_day].value
        position = bisect.bisect_right(marks, entry)
        crossed = position < len(marks) and marks[position] < closing
        found.append(not crossed)
    return tuple(found)


def generate_trades(
    scenario: Scenario,
    calendar: SyntheticCalendar,
    *,
    boundaries: Sequence[UtcTime],
    change_point: UtcTime | None,
    rng: random.Random,
) -> tuple[tuple[SyntheticTrade, ...], ...]:
    """試行ごとの人工の取引の列（評価範囲の全体で 1 本。D31 §3.1〜§3.3）。

    `boundaries` は run の区間の境目（全 fold の選定の区間と検証の区間の始まりと終わり）で、これを
    またぐ取引は作らない。`change_point` より後（その時刻以後）に入場した取引は優位性 0 にする。
    乱数を引く順: 共有の列（日ごとに入場の判定、入場した日は `u`）→ 試行の番号の順に、共有の各取引を
    使うかの判定 → 日ごとの自分の入場の判定（入場した日は `u`）。
    """
    if not isinstance(scenario, Scenario):
        raise TypeError("generate_trades requires a Scenario")
    if not isinstance(calendar, SyntheticCalendar):
        raise TypeError("generate_trades requires a SyntheticCalendar")
    for item in boundaries:
        if item.value > SYNTHETIC_DATE_LIMIT.value:
            raise SyntheticRangeError("区間の境目が 2024 年以降にある（D31 §6.3）")
    days = len(calendar.ends)
    daily = float(scenario.trades_per_year) / TRADING_DAYS_PER_YEAR
    shared_ratio = float(scenario.shared_ratio)
    own_daily = (1.0 - shared_ratio) * daily
    valid = _valid_entries(calendar, scenario.holding_days, boundaries)
    zero = decimal_from_int(0)
    base = win_probability(zero, scenario.reward_risk)
    probabilities = [win_probability(edge, scenario.reward_risk) for edge in scenario.trial_edges]
    with localcontext(kernel_context()):
        win_r = scenario.reward_risk - scenario.cost
        loss_r = -decimal_from_int(1) - scenario.cost

    shared: list[tuple[int, float]] = []
    for day in range(days):
        if rng.random() < daily:
            shared.append((day, rng.random()))

    trials: list[tuple[SyntheticTrade, ...]] = []
    for trial, probability in enumerate(probabilities):
        entries: list[tuple[int, float, bool]] = []
        for day, draw in shared:
            if rng.random() < shared_ratio:
                entries.append((day, draw, True))
        for day in range(days):
            if rng.random() < own_daily:
                entries.append((day, rng.random(), False))
        entries.sort(key=lambda item: (item[0], not item[2]))
        trades: list[SyntheticTrade] = []
        for day, draw, is_shared in entries:
            if not valid[day]:
                continue
            declined = change_point is not None and calendar.ends[day] >= change_point
            win = draw < (base if declined else probability)
            trades.append(
                SyntheticTrade(
                    trial_index=trial,
                    entry_day=day,
                    exit_day=day + scenario.holding_days,
                    win=win,
                    shared=is_shared,
                    outcome_r=win_r if win else loss_r,
                )
            )
        trials.append(tuple(trades))
    return tuple(trials)
