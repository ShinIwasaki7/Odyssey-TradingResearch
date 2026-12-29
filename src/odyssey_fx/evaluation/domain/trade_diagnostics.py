"""取引の診断の値の型と計算（D44。実装 PR 1〜3: 土台・費用の前と後の損益・成果物。判定に使わない）。

研究の一巡で実行した run の取引から「なぜ負けたか」を切り分ける表を、探索の実験のレポートの順 9
「診断（判定に使わない）」の小見出し「取引の診断（判定に使わない）」に出すための値（D44 §3・§6）。
本モジュールは実装 PR 1 の範囲だけを持つ。

- 対象の取引は、組ごとの**検証区間の取引**（各 fold の選ばれた試行の検証区間の run の完了取引。
  D44 §3.1、仮置き 2）。材料を集めるのは `evaluation.application.trade_diagnostics`。
- 取引 1 件の診断の値（`TradeDiagnosticRow`）: 1 R（建玉の表の入場約定の実リスクの円の額）と
  価格の R（入場価格と、受付の記録の最初のストップロスの差）、費用の前の損益と費用の内訳
  （D44 §3.3 の 1、仮置き 3・18）。
- 項目 1「費用の前と後の損益」の表（`CostComparison`。D44 §3.3 の 1）と、件数の守り（決定 D44-4:
  30 件未満の区分は平均・割合・合計・中央値を出さない。中央値は仮置き 21）。
- 組 1 つの診断の成果物（`TradeDiagnosticsReport`。`search/trade_diagnostics_<組>.json`。
  仮置き 8）。実装 PR 2 から、最大含み益・最大含み損・入場の後の値動き（項目 2・3・4。計算は
  `evaluation.domain.trade_excursions`）も持つ（形式の版 2）。実装 PR 3 から、時間帯・決済の理由・
  向き・曜日ごとの損益（項目 5・6・7・9。`evaluation.domain.trade_segments`）と、取引機会から約定
  までの通過件数（項目 8。`evaluation.domain.trade_funnel`）も持つ（形式の版 3）。実装 PR 4 から、
  ストップロスと利確の幅の近似（項目 10。`evaluation.domain.trade_widths`）も持つ（形式の版 4）。

**判定に使わない**（D44 §5.1）: 本モジュールの型は判定・選定の関数（`domain.search`）の引数にも、
判定の結果の型の項目にも現れない（局面の RP5-16 と同じ守り。`tests/unit/evaluation/
test_trade_diagnostics_not_judged.py`）。研究ポリシーにも審査の規則にも、診断の値を条件として書く
語彙は無い。診断の決まりの値（件数の下限など）はコードの定数で、成果物に「診断の版」を書く
（仮置き 10）。値を変えるのは PR（人間の merge）だけである。

どれも実時計・乱数・ファイルを読まない純粋関数である（十進数だけで計算し `float` を使わない）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
from enum import Enum
from typing import Final

from odyssey_fx.backtest.domain.orders import CloseCause, OrderSide
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import PositionId, RunId
from odyssey_fx.common.money import Money, Price, decimal_from_int, kernel_context
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import UtcTime
from odyssey_fx.evaluation.domain.metrics import TradeRecord, trade_outcome
from odyssey_fx.evaluation.domain.trade_excursions import (
    MIN_EXCURSION_TRADES,
    ExcursionDiagnostics,
    ExcursionStatus,
)
from odyssey_fx.evaluation.domain.trade_funnel import FunnelDiagnostics, FunnelStatus
from odyssey_fx.evaluation.domain.trade_segments import (
    SegmentDiagnostics,
    SegmentedTrade,
    SegmentStatus,
    TradeSegmentRow,
    segment_tables,
)
from odyssey_fx.evaluation.domain.trade_widths import WidthDiagnostics, WidthStatus
from odyssey_fx.evaluation.domain.variant import Variant

__all__ = [
    "COST_ROW_ORDER",
    "DIAGNOSTICS_VERSION",
    "MIN_SEGMENT_TRADES",
    "TRADE_DIAGNOSTICS_SCHEMA_VERSION",
    "CostComparison",
    "CostRow",
    "CostRowKind",
    "RUnavailableReason",
    "TradeDiagnosticRow",
    "TradeDiagnosticsReport",
    "TradeDiagnosticsStatus",
    "build_trade_diagnostics",
    "cost_comparison",
    "diagnostic_row",
    "fields_absent_in_schema",
    "segmented_trade",
    "trade_diagnostics_digest",
    "unavailable_trade_diagnostics",
]

#: 診断の成果物の形式の版（`search/trade_diagnostics_<組>.json`）。版 1 は実装 PR 1 の形（項目 1
#: だけ。`excursions` の項目を持たない）、版 2 は実装 PR 2 の形（項目 2・3・4 の `excursions` を
#: 足した）、版 3 は実装 PR 3 の形（項目 5・6・7・9 の `segments` と項目 8 の `funnel` を足した）、
#: 版 4 は実装 PR 4 の形（項目 10 の `widths` を足した）。新しく書く成果物はいつも版 4。版 1〜3 の
#: 成果物も読めて表示できる（`trade_diagnostics_digest`）。
TRADE_DIAGNOSTICS_SCHEMA_VERSION: Final = 4

#: 形式の版ごとに足した項目（その版より前の成果物は持たない。古い版のダイジェストは、その版より
#: 後に足した項目を除いた形で計る）。
_FIELDS_ADDED_IN_SCHEMA: Final[dict[int, frozenset[str]]] = {
    2: frozenset({"excursions"}),
    3: frozenset({"segments", "funnel"}),
    4: frozenset({"widths"}),
}

#: 読める形式の版（版 1〜3 は実装 PR 1〜3 のコードで書かれた成果物）。
_READABLE_SCHEMA_VERSIONS: Final = frozenset({1, 2, 3, TRADE_DIAGNOSTICS_SCHEMA_VERSION})


def fields_absent_in_schema(version: int) -> frozenset[str]:
    """形式の版 `version` の成果物が持たない項目（その版より後に足した項目）。"""
    return frozenset(
        name
        for added, names in _FIELDS_ADDED_IN_SCHEMA.items()
        if added > version
        for name in names
    )


#: 診断の版（D44 §3.1、仮置き 10）。件数の下限などの診断の決まりの値の版で、研究ポリシーの版とは
#: 別に持つ。値を変えるときはこの版を上げる。版 1 は実装 PR 1〜3 の値（時点の刻み・時間帯の窓・
#: 件数の下限）、版 2 は実装 PR 4 で幅の近似の条件の値（ストップロス 0.75・0.5 倍、利確 1・1.5・2・
#: 3 R）を足した版。新しく書く成果物はいつも版 2。
DIAGNOSTICS_VERSION: Final = 2

#: 形式の版ごとの診断の版（版 1〜3 の成果物は診断の版 1 で書かれた。読むときに照合する）。
_DIAGNOSTICS_VERSION_OF_SCHEMA: Final[dict[int, int]] = {1: 1, 2: 1, 3: 1, 4: DIAGNOSTICS_VERSION}

#: 件数の守りの下限（決定 D44-4）。件数がこれより少ない区分は、件数だけを出し、平均・割合・合計・
#: 中央値を出さない（中央値は仮置き 21）。統計の検定の下限ではない（D44 §5.3）。
#: 値は 30（項目 2・3・4 の `trade_excursions.MIN_EXCURSION_TRADES` と同じ 1 つの定数）。
MIN_SEGMENT_TRADES: Final = MIN_EXCURSION_TRADES


class TradeDiagnosticsStatus(Enum):
    """組の診断の成果物の状態（D44 §6.2）。"""

    #: 対象の取引を読めて、表を組めた。
    AVAILABLE = "AVAILABLE"
    #: 取引が読めない・解釈できないので、理由だけを持つ（判定は変えない。D24 §5.2 と同じ扱い）。
    UNAVAILABLE = "UNAVAILABLE"


class RUnavailableReason(Enum):
    """1 R が決まらない理由（D44 §3.1）。その取引は R の倍数の列から外し、0 や平均で埋めない。"""

    #: 建玉の表に入場約定の実リスク（`risk_measurement`）の記録が無い。
    NO_RISK_MEASUREMENT = "NO_RISK_MEASUREMENT"
    #: 受付の記録に最初のストップロスが無い（入場の注文の受付の行が無い）。
    NO_INITIAL_STOP = "NO_INITIAL_STOP"
    #: 実リスクか、入場価格と最初のストップロスの差が 0 以下（最初のストップロスが入場価格と同じ）。
    NON_POSITIVE_RISK = "NON_POSITIVE_RISK"


def _require_count(value: object, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise KernelValueError(f"{label} must be an int >= 0")


def _zero(currency_of: Money) -> Money:
    return Money(decimal_from_int(0), currency_of.currency)


def _same_currency(value: Money | None, reference: Money, label: str) -> None:
    if value is not None and value.currency != reference.currency:
        raise KernelValueError(
            f"{label} is in {value.currency}, not in the account currency {reference.currency}"
            " of the trade profit (D44 §3.1)"
        )


@dataclass(frozen=True, slots=True)
class TradeDiagnosticRow:
    """完了取引 1 件の診断の値（D44 §3.1・§3.3 の 1・§6.1。実装 PR 1 の項目）。

    - 費用は記録の向きのまま（正 = 払った額）。`commission` は入場と決済の手数料の和、`spread` と
      `slippage` は入場と決済の価格に入った分の和。記録の無い列は 0 として足し、`cost_missing` を
      真にする（0 円と「記録が無い」を区別する D07 §7.3 の決まり）。
    - `swap` は付与の合計（正 = 受け取った額）。スワップを計上しない run の取引は `None`。
    - `gross_profit`（費用の前の損益）= 取引損益 ＋ 手数料 ＋ スプレッド ＋ スリッページ −
      スワップ（D44 §3.3 の 1、仮置き 18。参照の価格どうしの差の損益）。
    - `one_r` は入場約定の実リスクの円の額、`price_r` は入場価格と最初のストップロスの差（価格の
      単位）。どちらかが決まらなければ両方 `None` で、理由を `r_unavailable` に持つ。
    """

    fold_index: int
    run_id: RunId
    trade_seq: int
    position_id: PositionId
    side: OrderSide
    close_cause: CloseCause | None
    entry_at: UtcTime
    exit_at: UtcTime
    trade_profit: Money
    gross_profit: Money
    commission: Money
    spread: Money
    slippage: Money
    swap: Money | None
    cost_missing: bool
    one_r: Money | None
    price_r: Decimal | None
    r_unavailable: RUnavailableReason | None

    def __post_init__(self) -> None:
        _require_count(self.fold_index, "TradeDiagnosticRow.fold_index")
        if isinstance(self.trade_seq, bool) or not isinstance(self.trade_seq, int):
            raise KernelValueError("TradeDiagnosticRow.trade_seq must be an int")
        if self.trade_seq < 1:
            raise KernelValueError("TradeDiagnosticRow.trade_seq starts at 1")
        for name, expected in (
            ("run_id", RunId),
            ("position_id", PositionId),
            ("side", OrderSide),
            ("entry_at", UtcTime),
            ("exit_at", UtcTime),
            ("trade_profit", Money),
            ("gross_profit", Money),
            ("commission", Money),
            ("spread", Money),
            ("slippage", Money),
        ):
            if not isinstance(getattr(self, name), expected):
                raise KernelValueError(f"TradeDiagnosticRow.{name} must be a {expected.__name__}")
        if self.close_cause is not None and not isinstance(self.close_cause, CloseCause):
            raise KernelValueError("TradeDiagnosticRow.close_cause must be a CloseCause or None")
        if self.swap is not None and not isinstance(self.swap, Money):
            raise KernelValueError("TradeDiagnosticRow.swap must be a Money or None")
        if not isinstance(self.cost_missing, bool):
            raise KernelValueError("TradeDiagnosticRow.cost_missing must be a bool")
        for name in ("gross_profit", "commission", "spread", "slippage", "swap", "one_r"):
            _same_currency(getattr(self, name), self.trade_profit, f"TradeDiagnosticRow.{name}")
        expected_gross = self.trade_profit + self.commission + self.spread + self.slippage
        if self.swap is not None:
            expected_gross = expected_gross - self.swap
        if self.gross_profit != expected_gross:
            raise KernelValueError(
                "TradeDiagnosticRow.gross_profit must be trade profit + commission + spread +"
                " slippage − swap (D44 §3.3 の 1)"
            )
        self._check_r()

    def _check_r(self) -> None:
        if self.r_unavailable is None:
            if not isinstance(self.one_r, Money) or not isinstance(self.price_r, Decimal):
                raise KernelValueError("TradeDiagnosticRow: a decided R has one_r and price_r")
            if self.one_r.amount <= 0 or self.price_r <= 0:
                raise KernelValueError("TradeDiagnosticRow: a decided R is positive")
            return
        if not isinstance(self.r_unavailable, RUnavailableReason):
            raise KernelValueError(
                "TradeDiagnosticRow.r_unavailable must be an RUnavailableReason or None"
            )
        if self.one_r is not None or self.price_r is not None:
            raise KernelValueError(
                "TradeDiagnosticRow: an undecided R has neither one_r nor price_r"
            )

    @property
    def cost(self) -> Money:
        """手数料 ＋ スプレッド ＋ スリッページ（正 = 払った額。スワップは含まない）。"""
        return self.commission + self.spread + self.slippage

    def in_r(self, value: Money) -> Decimal | None:
        """円の額を、この取引の 1 R の倍数にする。R が決まらなければ `None`。"""
        if self.one_r is None:
            return None
        with localcontext(kernel_context()):
            return value.amount / self.one_r.amount


def _price_r(trade: TradeRecord, initial_stop: Price) -> Decimal:
    with localcontext(kernel_context()):
        if trade.side is OrderSide.BUY:
            return trade.entry_price.value - initial_stop.value
        return initial_stop.value - trade.entry_price.value


def diagnostic_row(
    *,
    fold_index: int,
    run_id: RunId,
    trade: TradeRecord,
    risk: Money | None,
    initial_stop: Price | None,
) -> TradeDiagnosticRow:
    """完了取引 1 件の診断の値を組む（D44 §3.1・§3.3 の 1）。

    `risk` は建玉の表の入場約定の実リスク（`risk_measurement` の円の額。記録が無ければ `None`）、
    `initial_stop` は受付の記録の最初のストップロス（無ければ `None`）。通貨が口座の通貨（取引損益の
    通貨）と違えば `KernelValueError`（呼び出し側が「出せない（理由）」にする）。
    """
    if not isinstance(trade, TradeRecord):
        raise KernelValueError("diagnostic_row requires a TradeRecord")
    profit = trade.trade_profit
    zero = _zero(profit)
    costs = (
        trade.entry_commission,
        trade.close_commission,
        trade.entry_spread_in_price,
        trade.close_spread_in_price,
        trade.entry_slippage_in_price,
        trade.close_slippage_in_price,
    )
    for index, value in enumerate(costs):
        _same_currency(value, profit, f"the cost column {index} of trade {trade.trade_seq}")
    _same_currency(trade.swap_total, profit, f"the swap of trade {trade.trade_seq}")
    _same_currency(risk, profit, f"the risk measurement of trade {trade.trade_seq}")

    def total(*values: Money | None) -> Money:
        found = zero
        for value in values:
            if value is not None:
                found = found + value
        return found

    commission = total(trade.entry_commission, trade.close_commission)
    spread = total(trade.entry_spread_in_price, trade.close_spread_in_price)
    slippage = total(trade.entry_slippage_in_price, trade.close_slippage_in_price)
    gross = profit + commission + spread + slippage
    if trade.swap_total is not None:
        gross = gross - trade.swap_total
    reason: RUnavailableReason | None
    price_r = None if initial_stop is None else _price_r(trade, initial_stop)
    if risk is None:
        reason = RUnavailableReason.NO_RISK_MEASUREMENT
    elif price_r is None:
        reason = RUnavailableReason.NO_INITIAL_STOP
    elif risk.amount <= 0 or price_r <= 0:
        reason = RUnavailableReason.NON_POSITIVE_RISK
    else:
        reason = None
    return TradeDiagnosticRow(
        fold_index=fold_index,
        run_id=run_id,
        trade_seq=trade.trade_seq,
        position_id=trade.position_id,
        side=trade.side,
        close_cause=trade.close_cause,
        entry_at=trade.entry_at.time,
        exit_at=trade.exit_at.time,
        trade_profit=profit,
        gross_profit=gross,
        commission=commission,
        spread=spread,
        slippage=slippage,
        swap=trade.swap_total,
        cost_missing=any(value is None for value in costs),
        one_r=None if reason is not None else risk,
        price_r=None if reason is not None else price_r,
        r_unavailable=reason,
    )


# --- 項目 1: 費用の前と後の損益（D44 §3.3 の 1）---------------------------------------------


class CostRowKind(Enum):
    """項目 1 の表の行（D44 §3.3 の 1。見本 `D44_mockup/diagnostics_sample.html` の並び）。

    各行の値は**損益への寄与**（費用は負、受け取ったスワップは正）で、上の 5 行の和が費用の後の
    損益（取引損益）になる。
    """

    #: 費用の前（参照の価格どうしの差の損益）。
    GROSS = "GROSS"
    #: 手数料（入場と決済）。
    COMMISSION = "COMMISSION"
    #: スプレッド（入場と決済の価格に入った分）。
    SPREAD = "SPREAD"
    #: スリッページ（入場と決済の価格に入った分）。
    SLIPPAGE = "SLIPPAGE"
    #: スワップ（計上した run の取引だけ。計上しない run の取引は 0 として足す）。
    SWAP = "SWAP"
    #: 費用の後（取引損益）。
    NET = "NET"


#: 項目 1 の表の行の順。
COST_ROW_ORDER: Final[tuple[CostRowKind, ...]] = tuple(CostRowKind)


def _effect(row: TradeDiagnosticRow, kind: CostRowKind) -> Money:
    """取引 1 件の、行の種類ごとの損益への寄与。"""
    if kind is CostRowKind.GROSS:
        return row.gross_profit
    if kind is CostRowKind.COMMISSION:
        return -row.commission
    if kind is CostRowKind.SPREAD:
        return -row.spread
    if kind is CostRowKind.SLIPPAGE:
        return -row.slippage
    if kind is CostRowKind.SWAP:
        return _zero(row.trade_profit) if row.swap is None else row.swap
    return row.trade_profit


@dataclass(frozen=True, slots=True)
class CostRow:
    """項目 1 の表の 1 行（D44 §3.3 の 1）。

    `total` は対象の取引の合計（円）、`mean_r` は R が決まる取引の 1 件あたり平均（R の倍数）。
    件数の守り（決定 D44-4）で出さない値は `None`。
    """

    kind: CostRowKind
    total: Money | None
    mean_r: Decimal | None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, CostRowKind):
            raise KernelValueError("CostRow.kind must be a CostRowKind")
        if self.total is not None and not isinstance(self.total, Money):
            raise KernelValueError("CostRow.total must be a Money or None")
        if self.mean_r is not None and not isinstance(self.mean_r, Decimal):
            raise KernelValueError("CostRow.mean_r must be a Decimal or None")


@dataclass(frozen=True, slots=True)
class CostComparison:
    """項目 1「費用の前と後の損益」（D44 §3.3 の 1、決定 D44-4、仮置き 18・21）。

    - 件数は必ず持つ: 対象の取引の件数、R が決まる取引の件数、費用の列に記録の無い取引の件数、
      スワップを計上しない run の取引の件数、費用の前は勝ち（費用の前の損益 > 0）で費用の後は負け
      （取引損益 < 0）の取引の件数。
    - 合計（円）は対象の取引が `MIN_SEGMENT_TRADES` 件以上のときだけ持つ。
    - 平均（R）と、費用（手数料 ＋ スプレッド ＋ スリッページ）の 1 件あたりの R の中央値は、R が
      決まる取引が `MIN_SEGMENT_TRADES` 件以上のときだけ持つ（本 PR の仮置き: R の値の母集団は
      R が決まる取引なので、その件数で守る）。
    """

    trade_count: int
    r_count: int
    cost_missing_count: int
    swap_unmodeled_count: int
    flipped_count: int
    rows: tuple[CostRow, ...]
    cost_median_r: Decimal | None

    def __post_init__(self) -> None:
        for name in (
            "trade_count",
            "r_count",
            "cost_missing_count",
            "swap_unmodeled_count",
            "flipped_count",
        ):
            _require_count(getattr(self, name), f"CostComparison.{name}")
        if not isinstance(self.rows, tuple) or tuple(row.kind for row in self.rows) != (
            COST_ROW_ORDER
        ):
            raise KernelValueError("CostComparison.rows は 6 行を表の順に 1 行ずつ持つ")
        if not all(isinstance(row, CostRow) for row in self.rows):
            raise KernelValueError("CostComparison.rows must be CostRow values")
        if self.cost_median_r is not None and not isinstance(self.cost_median_r, Decimal):
            raise KernelValueError("CostComparison.cost_median_r must be a Decimal or None")

    @property
    def totals_shown(self) -> bool:
        """合計（円）を出すか（件数の守り。決定 D44-4）。"""
        return self.trade_count >= MIN_SEGMENT_TRADES

    @property
    def r_values_shown(self) -> bool:
        """平均（R）と中央値（R）を出すか（件数の守り。決定 D44-4、仮置き 21）。"""
        return self.r_count >= MIN_SEGMENT_TRADES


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


def cost_comparison(rows: Sequence[TradeDiagnosticRow]) -> CostComparison:
    """対象の取引の診断の値から、項目 1 の表を組む（D44 §3.3 の 1、件数の守り）。"""
    rows = tuple(rows)
    if not all(isinstance(row, TradeDiagnosticRow) for row in rows):
        raise KernelValueError("cost_comparison requires TradeDiagnosticRow values")
    decided = [row for row in rows if row.one_r is not None]
    show_totals = len(rows) >= MIN_SEGMENT_TRADES
    show_r = len(decided) >= MIN_SEGMENT_TRADES
    table: list[CostRow] = []
    for kind in COST_ROW_ORDER:
        total: Money | None = None
        if show_totals:
            total = _zero(rows[0].trade_profit)
            for row in rows:
                total = total + _effect(row, kind)
        mean_r: Decimal | None = None
        if show_r:
            mean_r = _mean([_in_r(row, _effect(row, kind)) for row in decided])
        table.append(CostRow(kind=kind, total=total, mean_r=mean_r))
    return CostComparison(
        trade_count=len(rows),
        r_count=len(decided),
        cost_missing_count=sum(1 for row in rows if row.cost_missing),
        swap_unmodeled_count=sum(1 for row in rows if row.swap is None),
        flipped_count=sum(
            1 for row in rows if row.gross_profit.amount > 0 and row.trade_profit.amount < 0
        ),
        rows=tuple(table),
        cost_median_r=_median([_in_r(row, row.cost) for row in decided]) if show_r else None,
    )


def _in_r(row: TradeDiagnosticRow, value: Money) -> Decimal:
    found = row.in_r(value)
    if found is None:  # pragma: no cover - R が決まる取引だけを渡す
        raise KernelValueError("the trade has no R")
    return found


def segmented_trade(row: TradeDiagnosticRow, segment: TradeSegmentRow) -> SegmentedTrade:
    """項目 5・6・7・9 の表の材料（項目 1 の値と、時間帯・曜日の行を突き合わせる。D44 §3.3）。

    保有時間は取引の表の入場から決済まで（D44 §3.2 の項目 6 の材料）。
    """
    if (row.fold_index, row.trade_seq) != segment.key:
        raise KernelValueError(
            f"the segment row {segment.key} is not for trade {row.trade_seq} in fold"
            f" {row.fold_index}"
        )
    return SegmentedTrade(
        side=row.side,
        close_cause=row.close_cause,
        session=segment.session,
        weekday=segment.weekday,
        profit=row.trade_profit,
        profit_r=row.in_r(row.trade_profit),
        holding=row.exit_at - row.entry_at,
    )


# --- 組 1 つの診断の成果物（D44 §6.1、仮置き 8）---------------------------------------------


@dataclass(frozen=True, slots=True)
class TradeDiagnosticsReport:
    """組 1 つの取引の診断の成果物（`search/trade_diagnostics_<組>.json`。D44 §6.1、仮置き 8）。

    結末記録にはこの値の正規化エンコードのダイジェストだけを入れる。レポートの順 9 はこの値を
    読んで表示し、計算し直さない（D44 §6.1。1 分足をレポートの時点で読まない）。判定の関数は
    この型を入力に取らない（D44 §5.1）。

    - `AVAILABLE`: 対象にした fold の番号（`folds`）、取引ごとの診断の値（`trades`）、項目 1 の表
      （`costs`。`trades` から組んだ値と一致する）を持つ。形式の版 2 は項目 2・3・4（`excursions`。
      1 分足が読めなければ「出せない（理由）」）も持つ。その取引は `trades` と同じ鍵・同じ勝敗。
    - 形式の版 3 は項目 5・6・7・9（`segments`。取引ごとの時間帯と曜日と 4 つの表）と項目 8
      （`funnel`。通過件数と条件の回数）も持つ（それぞれ出せなければ「出せない（理由）」）。区分の
      表は `trades` から組んだ値と一致し、通過件数の完了取引の数は `trades` の件数と一致する。
    - 形式の版 4 は項目 10（`widths`。取引ごとの幅の近似と表）も持つ（出せなければ「出せない
      （理由）」。最大含み益などが出せない組では出さない）。近似の取引は `trades` と同じ鍵で、実際の
      損益の R は項目 1 の値と一致する。
    - `UNAVAILABLE`: 理由だけを持つ。
    - 形式の版 1（実装 PR 1 の成果物）は `excursions` を、版 1・2 は `segments` と `funnel` を、
      版 1〜3 は `widths` を持たない（`None`）。
    """

    schema_version: int
    diagnostics_version: int
    variant: Variant
    status: TradeDiagnosticsStatus
    reason: str | None
    folds: tuple[int, ...]
    trades: tuple[TradeDiagnosticRow, ...]
    costs: CostComparison | None
    excursions: ExcursionDiagnostics | None = None
    segments: SegmentDiagnostics | None = None
    funnel: FunnelDiagnostics | None = None
    widths: WidthDiagnostics | None = None

    def __post_init__(self) -> None:
        if (
            isinstance(self.schema_version, bool)
            or self.schema_version not in _READABLE_SCHEMA_VERSIONS
        ):
            raise KernelValueError(
                "TradeDiagnosticsReport.schema_version must be one of"
                f" {sorted(_READABLE_SCHEMA_VERSIONS)}"
            )
        expected_version = _DIAGNOSTICS_VERSION_OF_SCHEMA[self.schema_version]
        if (
            isinstance(self.diagnostics_version, bool)
            or self.diagnostics_version != expected_version
        ):
            raise KernelValueError(
                "TradeDiagnosticsReport.diagnostics_version must be"
                f" {expected_version} for the schema version {self.schema_version}"
            )
        if not isinstance(self.variant, Variant):
            raise KernelValueError("TradeDiagnosticsReport.variant must be a Variant")
        if not isinstance(self.status, TradeDiagnosticsStatus):
            raise KernelValueError("TradeDiagnosticsReport.status must be a TradeDiagnosticsStatus")
        if not isinstance(self.folds, tuple) or list(self.folds) != sorted(set(self.folds)):
            raise KernelValueError("TradeDiagnosticsReport.folds は fold の番号の昇順で重ならない")
        for fold in self.folds:
            _require_count(fold, "TradeDiagnosticsReport.folds")
        if not isinstance(self.trades, tuple) or not all(
            isinstance(row, TradeDiagnosticRow) for row in self.trades
        ):
            raise KernelValueError(
                "TradeDiagnosticsReport.trades must be TradeDiagnosticRow values"
            )
        if self.excursions is not None and not isinstance(self.excursions, ExcursionDiagnostics):
            raise KernelValueError(
                "TradeDiagnosticsReport.excursions must be an ExcursionDiagnostics or None"
            )
        if self.segments is not None and not isinstance(self.segments, SegmentDiagnostics):
            raise KernelValueError(
                "TradeDiagnosticsReport.segments must be a SegmentDiagnostics or None"
            )
        if self.funnel is not None and not isinstance(self.funnel, FunnelDiagnostics):
            raise KernelValueError(
                "TradeDiagnosticsReport.funnel must be a FunnelDiagnostics or None"
            )
        if self.widths is not None and not isinstance(self.widths, WidthDiagnostics):
            raise KernelValueError(
                "TradeDiagnosticsReport.widths must be a WidthDiagnostics or None"
            )
        if self.status is TradeDiagnosticsStatus.UNAVAILABLE:
            if not isinstance(self.reason, str) or not self.reason:
                raise KernelValueError("TradeDiagnosticsReport(UNAVAILABLE) carries a reason")
            if (
                self.folds
                or self.trades
                or self.costs is not None
                or self.excursions is not None
                or self.segments is not None
                or self.funnel is not None
                or self.widths is not None
            ):
                raise KernelValueError("TradeDiagnosticsReport(UNAVAILABLE) carries only a reason")
            return
        if self.reason is not None:
            raise KernelValueError("TradeDiagnosticsReport(AVAILABLE).reason must be None")
        if any(row.fold_index not in self.folds for row in self.trades):
            raise KernelValueError("TradeDiagnosticsReport: 取引の fold は対象の fold に入る")
        keys = [(row.fold_index, row.trade_seq) for row in self.trades]
        if keys != sorted(set(keys)):
            raise KernelValueError(
                "TradeDiagnosticsReport.trades は (fold, 取引の通し番号) の昇順で重ならない"
            )
        currencies = {row.trade_profit.currency for row in self.trades}
        if len(currencies) > 1:
            raise KernelValueError("TradeDiagnosticsReport: 取引は 1 つの口座の通貨で数える")
        if self.costs != cost_comparison(self.trades):
            raise KernelValueError(
                "TradeDiagnosticsReport.costs は取引ごとの値から組んだ項目 1 の表と一致する"
            )
        self._check_excursions()
        self._check_segments_and_funnel()
        self._check_widths()

    def _check_widths(self) -> None:
        """項目 10 が形式の版と項目 1 の取引に合うことを確かめる（D44 §6.1）。"""
        if self.schema_version < 4:
            if self.widths is not None:
                raise KernelValueError(
                    f"TradeDiagnosticsReport: the schema version {self.schema_version} has no"
                    " widths"
                )
            return
        widths = self.widths
        if widths is None:
            raise KernelValueError(
                "TradeDiagnosticsReport(AVAILABLE) of the schema version 4 carries the widths"
            )
        if widths.status is WidthStatus.UNAVAILABLE:
            return
        excursions = self.excursions
        if excursions is None or excursions.status is not ExcursionStatus.AVAILABLE:
            # 1 分足が読めない・値動きを測れない取引があれば、項目 10 も出さない（人間の決定
            # 追加 2）。
            raise KernelValueError(
                "TradeDiagnosticsReport: the widths are shown only with the excursions"
            )
        if [row.key for row in widths.trades] != [
            (row.fold_index, row.trade_seq) for row in self.trades
        ]:
            raise KernelValueError(
                "TradeDiagnosticsReport: the widths cover the same trades as item 1"
            )
        for row, approximated in zip(self.trades, widths.trades, strict=True):
            if approximated.actual_r != row.in_r(row.trade_profit):
                raise KernelValueError(
                    f"TradeDiagnosticsReport: the actual R of trade {row.trade_seq} in fold"
                    f" {row.fold_index} differs from item 1"
                )

    def _check_segments_and_funnel(self) -> None:
        """項目 5〜9 が形式の版と項目 1 の取引に合うことを確かめる（D44 §6.1）。"""
        if self.schema_version < 3:
            if self.segments is not None or self.funnel is not None:
                raise KernelValueError(
                    f"TradeDiagnosticsReport: the schema version {self.schema_version} has no"
                    " segments nor funnel"
                )
            return
        segments = self.segments
        funnel = self.funnel
        if segments is None or funnel is None:
            raise KernelValueError(
                "TradeDiagnosticsReport(AVAILABLE) of the schema version 3 carries the segments"
                " and the funnel"
            )
        if segments.status is SegmentStatus.AVAILABLE:
            if [row.key for row in segments.trades] != [
                (row.fold_index, row.trade_seq) for row in self.trades
            ]:
                raise KernelValueError(
                    "TradeDiagnosticsReport: the segments cover the same trades as item 1"
                )
            built = segment_tables(
                [
                    segmented_trade(row, segment)
                    for row, segment in zip(self.trades, segments.trades, strict=True)
                ]
            )
            if segments.tables != built:
                raise KernelValueError(
                    "TradeDiagnosticsReport.segments の表は取引ごとの値から組んだ表と一致する"
                )
        if funnel.status is FunnelStatus.AVAILABLE and funnel.closed_trades != len(self.trades):
            raise KernelValueError(
                "TradeDiagnosticsReport: the funnel counts the same closed trades as item 1"
            )

    def _check_excursions(self) -> None:
        """項目 2・3・4 が形式の版と項目 1 の取引に合うことを確かめる（D44 §6.1）。"""
        if self.schema_version == 1:
            if self.excursions is not None:
                raise KernelValueError(
                    "TradeDiagnosticsReport: the schema version 1 has no excursions"
                )
            return
        excursions = self.excursions
        if excursions is None:
            raise KernelValueError(
                "TradeDiagnosticsReport(AVAILABLE) of the schema version 2 or later carries the"
                " excursions"
            )
        if excursions.status is ExcursionStatus.UNAVAILABLE:
            return
        if [row.key for row in excursions.trades] != [
            (row.fold_index, row.trade_seq) for row in self.trades
        ]:
            raise KernelValueError(
                "TradeDiagnosticsReport: the excursions cover the same trades as item 1"
            )
        for row, measured in zip(self.trades, excursions.trades, strict=True):
            if measured.outcome is not trade_outcome(row.trade_profit):
                raise KernelValueError(
                    f"TradeDiagnosticsReport: the outcome of trade {row.trade_seq} in fold"
                    f" {row.fold_index} differs from its trade profit"
                )
            if (measured.mfe_r is None) != (row.price_r is None):
                raise KernelValueError(
                    f"TradeDiagnosticsReport: the R of trade {row.trade_seq} in fold"
                    f" {row.fold_index} is decided in item 1 only when it is in the excursions"
                )


def build_trade_diagnostics(
    *,
    variant: Variant,
    folds: Sequence[int],
    trades: Sequence[TradeDiagnosticRow],
    excursions: ExcursionDiagnostics,
    segments: SegmentDiagnostics,
    funnel: FunnelDiagnostics,
    widths: WidthDiagnostics,
) -> TradeDiagnosticsReport:
    """組の対象の取引から診断の成果物を組む（D44 §3・§6.1）。

    `folds` は対象にした fold の番号、`excursions` は項目 2・3・4、`segments` は項目 5・6・7・9、
    `funnel` は項目 8、`widths` は項目 10（どれも出せなければ理由）。
    """
    ordered = tuple(sorted(trades, key=lambda row: (row.fold_index, row.trade_seq)))
    return TradeDiagnosticsReport(
        schema_version=TRADE_DIAGNOSTICS_SCHEMA_VERSION,
        diagnostics_version=DIAGNOSTICS_VERSION,
        variant=variant,
        status=TradeDiagnosticsStatus.AVAILABLE,
        reason=None,
        folds=tuple(sorted(folds)),
        trades=ordered,
        costs=cost_comparison(ordered),
        excursions=excursions,
        segments=segments,
        funnel=funnel,
        widths=widths,
    )


def unavailable_trade_diagnostics(*, variant: Variant, reason: str) -> TradeDiagnosticsReport:
    """診断を出せない組の成果物（理由だけ。判定は変えない。D44 §6.2 の E3）。"""
    return TradeDiagnosticsReport(
        schema_version=TRADE_DIAGNOSTICS_SCHEMA_VERSION,
        diagnostics_version=DIAGNOSTICS_VERSION,
        variant=variant,
        status=TradeDiagnosticsStatus.UNAVAILABLE,
        reason=reason,
        folds=(),
        trades=(),
        costs=None,
    )


def trade_diagnostics_digest(report: TradeDiagnosticsReport) -> ContentDigest:
    """成果物の保存した形の正規化エンコードのダイジェスト（結末記録に入れる値。D44 §6.1）。

    今の形式の版（4）は値そのもののダイジェスト。それより前の版（実装 PR 1〜3 の成果物）は、その版
    より後に足した項目を除いた形（その版のコードが保存した形）のダイジェストにする。古い版のレポート
    を作り直すときにも、結末記録のダイジェストと照合できるようにするため（決定 D44-7: 過去の版は
    作り直さない）。
    """
    if not isinstance(report, TradeDiagnosticsReport):
        raise KernelValueError("trade_diagnostics_digest requires a TradeDiagnosticsReport")
    if report.schema_version == TRADE_DIAGNOSTICS_SCHEMA_VERSION:
        return digest(report)
    absent = fields_absent_in_schema(report.schema_version)
    return digest(
        {
            name: getattr(report, name)
            for name in TradeDiagnosticsReport.__dataclass_fields__
            if name not in absent
        }
    )
