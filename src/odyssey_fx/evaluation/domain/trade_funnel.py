"""取引機会から約定までの通過件数（D44 §3.3 の 8。実装 PR 3。判定に使わない）。

組の検証区間の run（項目 1 と同じ run）について、run ごとの評価の集計（`CATEGORY_COUNTS`）と
判断履歴の件数を足し合わせ、上から次の段の件数と、各段で次へ進まなかった件数を理由ごとに並べる
（D44 §3.3 の 8）。

1. 評価された回数: 評価の要求ごとの最後の結果（`EVALUATION_REQUEST_FINAL_OUTCOME`）が「評価した」の
   件数。評価されなかった要求（見送り・失敗・待機のまま・追い越し）の件数も持つ。
2. 取引機会ができた数: 取引機会の終わり方（`OPPORTUNITY_TERMINAL_REASON` の 8 語）の和。取引機会は
   必ずどれか 1 つの終わり方で終わる（run の終わりに残った機会も `RUN_END` で終わる。D05 §7.2 の
   遷移 9）ので、和が作られた機会の数になる。
3. 注文が受け付けられた数: 自分の注文が受け付けられて終わった機会（`FULFILLED_BY_ORDER_ACCEPTANCE`。
   D05 §7.2 の遷移 5）。ほかの 7 語は次の段へ進まなかった機会で、ほかの機会の注文の受付で閉じた機会
   （`CLOSED_BY_ORDER_ACCEPTANCE`。遷移 7）もここに入る。自分の注文が受付の前に拒否された機会
   （`ORDER_ATTEMPT_REJECTED`。遷移 6）は、受付の前の拒否の理由（`ENTRY_REJECTION_REASON` の
   6 語）も並べる。
4. 約定した数: 入場の約定でできた建玉の数（判断履歴の建玉の表の行の数）。
5. 完了取引の数: 項目 1 の対象の取引の数（評価の取引表と同じ組み立て）。

部品の条件ごとの「満たした回数」（仮置き 14）は、判断履歴の表 1（部品の出力）の、条件の成否の出力
（`ConditionState`。出力の中身が `{"satisfied": 真か偽}` だけのもの）を、部品の使用箇所と出力の名前
ごとに数え直したもの（評価の回数と、満たした回数）。

**判定に使わない**（D44 §5.1）: 本モジュールの型は判定・選定の関数（`domain.search`）の引数にも、
判定の結果の型の項目にも現れない（`tests/unit/evaluation/test_trade_diagnostics_not_judged.py`）。

どれも実時計・乱数・ファイルを読まない純粋関数である。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
from enum import Enum
from typing import Final

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import decimal_from_int, kernel_context
from odyssey_fx.evaluation.domain.metrics import (
    CATEGORY_KEYS,
    CategoryCount,
    CategoryKind,
)
from odyssey_fx.evaluation.domain.trade_excursions import MIN_EXCURSION_TRADES

__all__ = [
    "ACCEPTED_KEY",
    "EVALUATED_KEY",
    "REJECTED_ATTEMPT_KEY",
    "FUNNEL_CATEGORIES",
    "ConditionCount",
    "ConditionCounts",
    "ConditionTally",
    "FunnelDiagnostics",
    "FunnelStatus",
    "KeyCount",
    "RunFunnelFacts",
    "build_funnel",
    "condition_counts",
    "unavailable_funnel",
]

#: 「評価した」の鍵（評価の結果区分。D05 §6.4）。
EVALUATED_KEY: Final = "EVALUATED"
#: 自分の注文が受け付けられて終わった取引機会の終わり方（D05 §7.2 の遷移 5）。
ACCEPTED_KEY: Final = "FULFILLED_BY_ORDER_ACCEPTANCE"
#: 取引機会の終わり方のうち、自分の注文の試みが受付の前に拒否された終わり方（D05 §7.2 の遷移 6）。
REJECTED_ATTEMPT_KEY: Final = "ORDER_ATTEMPT_REJECTED"

#: 通過件数に使う集計（D07 §6.1・§6.3）。語彙は評価の集計の語彙をそのまま使う（語を足さない）。
FUNNEL_CATEGORIES: Final[tuple[CategoryKind, ...]] = (
    CategoryKind.EVALUATION_REQUEST_FINAL_OUTCOME,
    CategoryKind.OPPORTUNITY_TERMINAL_REASON,
    CategoryKind.ENTRY_REJECTION_REASON,
)

#: 条件の満たした割合を出す評価の回数の下限（件数の守り。決定 D44-4 と同じ 30）。
_MIN_EVALUATIONS: Final = MIN_EXCURSION_TRADES


def _require_count(value: object, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise KernelValueError(f"{label} must be an int >= 0")


@dataclass(frozen=True, slots=True)
class KeyCount:
    """集計の鍵 1 つの件数（組の検証区間の run の和）。"""

    key: str
    count: int

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not self.key:
            raise KernelValueError("KeyCount.key must be a non-empty str")
        _require_count(self.count, "KeyCount.count")


@dataclass(frozen=True, slots=True)
class ConditionTally:
    """run 1 つの、条件の出力 1 つの評価の回数と満たした回数（仮置き 14）。

    `condition` は `<部品の使用箇所>.<出力の名前>`。
    """

    condition: str
    evaluated: int
    satisfied: int

    def __post_init__(self) -> None:
        if not isinstance(self.condition, str) or not self.condition:
            raise KernelValueError("ConditionTally.condition must be a non-empty str")
        _require_count(self.evaluated, "ConditionTally.evaluated")
        _require_count(self.satisfied, "ConditionTally.satisfied")
        if self.satisfied > self.evaluated:
            raise KernelValueError("ConditionTally.satisfied must not exceed the evaluations")


def _share(satisfied: int, evaluated: int) -> Decimal | None:
    if evaluated < _MIN_EVALUATIONS:
        return None
    with localcontext(kernel_context()):
        return decimal_from_int(satisfied) / decimal_from_int(evaluated)


@dataclass(frozen=True, slots=True)
class ConditionCount:
    """条件の出力 1 つの、組の検証区間の run の和（仮置き 14）。

    `satisfied_share`（満たした割合）は評価の回数が件数の下限以上のときだけ持つ（決定 D44-4）。
    """

    condition: str
    evaluated: int
    satisfied: int
    satisfied_share: Decimal | None

    def __post_init__(self) -> None:
        ConditionTally(self.condition, self.evaluated, self.satisfied)
        if self.satisfied_share != _share(self.satisfied, self.evaluated):
            raise KernelValueError(
                "ConditionCount.satisfied_share is the satisfied share from 30 evaluations"
            )


class FunnelStatus(Enum):
    """通過件数・条件の回数を出せたか（D44 §6.1 の「出した」か「出せない（理由）」）。"""

    AVAILABLE = "AVAILABLE"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True, slots=True)
class ConditionCounts:
    """部品の条件ごとの「満たした回数」（仮置き 14）。読めなければ理由だけを持つ。"""

    status: FunnelStatus
    reason: str | None
    rows: tuple[ConditionCount, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.status, FunnelStatus):
            raise KernelValueError("ConditionCounts.status must be a FunnelStatus")
        if not isinstance(self.rows, tuple) or not all(
            isinstance(row, ConditionCount) for row in self.rows
        ):
            raise KernelValueError("ConditionCounts.rows must be ConditionCount values")
        if self.status is FunnelStatus.UNAVAILABLE:
            if not isinstance(self.reason, str) or not self.reason or self.rows:
                raise KernelValueError("ConditionCounts(UNAVAILABLE) carries only a reason")
            return
        if self.reason is not None:
            raise KernelValueError("ConditionCounts(AVAILABLE).reason must be None")
        names = [row.condition for row in self.rows]
        if names != sorted(set(names)):
            raise KernelValueError("ConditionCounts.rows は条件の名前の昇順で重ならない")


def _check_keys(values: object, kind: CategoryKind, label: str) -> None:
    if (
        not isinstance(values, tuple)
        or not all(isinstance(item, KeyCount) for item in values)
        or tuple(item.key for item in values) != CATEGORY_KEYS[kind]
    ):
        raise KernelValueError(f"{label} は集計 {kind.value} の鍵を語彙の順に 1 つずつ持つ")


@dataclass(frozen=True, slots=True)
class FunnelDiagnostics:
    """組 1 つの項目 8（取引機会から約定までの通過件数。D44 §3.3 の 8・§6.1）。

    - `run_count` は足し合わせた run の数（組の検証区間の run。項目 1 と同じ集合）。
    - `request_outcomes` は評価の要求ごとの最後の結果の件数、`opportunity_terminals` は取引機会の
      終わり方の件数、`entry_rejections` は入場の注文の受付の前の拒否の理由の件数（どれも集計の
      語彙の順に、0 件の鍵も持つ）。
    - `filled_entries` は入場の約定でできた建玉の数、`closed_trades` は完了取引の数。
    - `conditions` は部品の条件ごとの「満たした回数」（仮置き 14）。
    - 集計が読めないなどで出せないときは `UNAVAILABLE` で理由だけを持つ（判定は変わらない）。
    """

    status: FunnelStatus
    reason: str | None
    run_count: int
    request_outcomes: tuple[KeyCount, ...]
    opportunity_terminals: tuple[KeyCount, ...]
    entry_rejections: tuple[KeyCount, ...]
    filled_entries: int
    closed_trades: int
    conditions: ConditionCounts | None

    def __post_init__(self) -> None:
        if not isinstance(self.status, FunnelStatus):
            raise KernelValueError("FunnelDiagnostics.status must be a FunnelStatus")
        for name in ("run_count", "filled_entries", "closed_trades"):
            _require_count(getattr(self, name), f"FunnelDiagnostics.{name}")
        if self.status is FunnelStatus.UNAVAILABLE:
            if not isinstance(self.reason, str) or not self.reason:
                raise KernelValueError("FunnelDiagnostics(UNAVAILABLE) carries a reason")
            if (
                self.run_count
                or self.request_outcomes
                or self.opportunity_terminals
                or self.entry_rejections
                or self.filled_entries
                or self.closed_trades
                or self.conditions is not None
            ):
                raise KernelValueError("FunnelDiagnostics(UNAVAILABLE) carries only a reason")
            return
        if self.reason is not None:
            raise KernelValueError("FunnelDiagnostics(AVAILABLE).reason must be None")
        _check_keys(
            self.request_outcomes,
            CategoryKind.EVALUATION_REQUEST_FINAL_OUTCOME,
            "FunnelDiagnostics.request_outcomes",
        )
        _check_keys(
            self.opportunity_terminals,
            CategoryKind.OPPORTUNITY_TERMINAL_REASON,
            "FunnelDiagnostics.opportunity_terminals",
        )
        _check_keys(
            self.entry_rejections,
            CategoryKind.ENTRY_REJECTION_REASON,
            "FunnelDiagnostics.entry_rejections",
        )
        if not isinstance(self.conditions, ConditionCounts):
            raise KernelValueError("FunnelDiagnostics(AVAILABLE).conditions must be given")

    @property
    def evaluated(self) -> int:
        """評価された回数（評価の要求ごとの最後の結果が「評価した」）。"""
        return _count(self.request_outcomes, EVALUATED_KEY)

    @property
    def opportunities(self) -> int:
        """取引機会ができた数（終わり方の和）。"""
        return sum(item.count for item in self.opportunity_terminals)

    @property
    def accepted(self) -> int:
        """注文が受け付けられた数（自分の注文の受付で終わった機会）。"""
        return _count(self.opportunity_terminals, ACCEPTED_KEY)


def _count(values: Sequence[KeyCount], key: str) -> int:
    return sum(item.count for item in values if item.key == key)


@dataclass(frozen=True, slots=True)
class RunFunnelFacts:
    """run 1 つの通過件数の材料（`evaluation.application.trade_diagnostics` が集める）。

    `categories` は run の評価の集計（`CATEGORY_COUNTS` の全行）、`filled_entries` は建玉の表の行の
    数、`closed_trades` は完了取引の数、`conditions` は条件の出力ごとの回数（判断履歴の表 1 が
    読めなければ理由の文字列）。
    """

    categories: tuple[CategoryCount, ...]
    filled_entries: int
    closed_trades: int
    conditions: tuple[ConditionTally, ...] | str


def _summed(runs: Sequence[RunFunnelFacts], kind: CategoryKind) -> tuple[KeyCount, ...]:
    keys = CATEGORY_KEYS[kind]
    totals = dict.fromkeys(keys, 0)
    for index, run in enumerate(runs):
        found = [item for item in run.categories if item.category is kind]
        seen = [item.key for item in found]
        if sorted(seen) != sorted(keys) or len(set(seen)) != len(seen):
            raise KernelValueError(
                f"the evaluation of the run {index} does not count {kind.value} once for each"
                f" key of its vocabulary {list(keys)} (D07 §6.1): {seen}"
            )
        for item in found:
            totals[item.key] += item.count
    return tuple(KeyCount(key=key, count=totals[key]) for key in keys)


def condition_counts(runs: Sequence[RunFunnelFacts]) -> ConditionCounts:
    """run ごとの条件の回数を足し合わせる（仮置き 14）。1 つでも読めなければ理由だけ。"""
    totals: dict[str, list[int]] = {}
    for run in runs:
        if isinstance(run.conditions, str):
            return ConditionCounts(status=FunnelStatus.UNAVAILABLE, reason=run.conditions, rows=())
        for tally in run.conditions:
            found = totals.setdefault(tally.condition, [0, 0])
            found[0] += tally.evaluated
            found[1] += tally.satisfied
    return ConditionCounts(
        status=FunnelStatus.AVAILABLE,
        reason=None,
        rows=tuple(
            ConditionCount(
                condition=name,
                evaluated=evaluated,
                satisfied=satisfied,
                satisfied_share=_share(satisfied, evaluated),
            )
            for name, (evaluated, satisfied) in sorted(totals.items())
        ),
    )


def build_funnel(runs: Sequence[RunFunnelFacts]) -> FunnelDiagnostics:
    """組の検証区間の run の材料を足し合わせて、項目 8 を組む（D44 §3.3 の 8）。

    集計の鍵が語彙と合わない（足りない・重なる）run があれば `KernelValueError`（呼び出し側が
    「出せない（理由）」にする）。
    """
    runs = tuple(runs)
    if not all(isinstance(run, RunFunnelFacts) for run in runs):
        raise KernelValueError("build_funnel requires RunFunnelFacts values")
    for run in runs:
        _require_count(run.filled_entries, "RunFunnelFacts.filled_entries")
        _require_count(run.closed_trades, "RunFunnelFacts.closed_trades")
    return FunnelDiagnostics(
        status=FunnelStatus.AVAILABLE,
        reason=None,
        run_count=len(runs),
        request_outcomes=_summed(runs, CategoryKind.EVALUATION_REQUEST_FINAL_OUTCOME),
        opportunity_terminals=_summed(runs, CategoryKind.OPPORTUNITY_TERMINAL_REASON),
        entry_rejections=_summed(runs, CategoryKind.ENTRY_REJECTION_REASON),
        filled_entries=sum(run.filled_entries for run in runs),
        closed_trades=sum(run.closed_trades for run in runs),
        conditions=condition_counts(runs),
    )


def unavailable_funnel(reason: str) -> FunnelDiagnostics:
    """項目 8 を出せない組の値（理由だけ。判定は変えない）。"""
    return FunnelDiagnostics(
        status=FunnelStatus.UNAVAILABLE,
        reason=reason,
        run_count=0,
        request_outcomes=(),
        opportunity_terminals=(),
        entry_rejections=(),
        filled_entries=0,
        closed_trades=0,
        conditions=None,
    )
