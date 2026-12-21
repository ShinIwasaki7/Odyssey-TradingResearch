"""評価基盤へ渡す正規化 DTO と末尾の3集計（D06 §9.4・§10.3）。

評価側はこの DTO を改変しない。**集計前のレコードは `trace_tables` 経由で渡し、この DTO の
中で集計しない**（終端理由別・診断理由別の集計は D07 の責務であり、件数に畳んだ値だけを
渡すと集計規則が2つの文書に割れる）。

資産推移（balance と equity の系列）も持たない。台帳 snapshot の表が各判断時点の値を全件
持っており、そこから導いた系列を DTO にも置くと、同じ推移が2経路で読めて正本がどちらか
決める規則がもう1つ要る（D06 §9.4 v1.1）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

from odyssey_fx.backtest.domain.fills import CostKind
from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.backtest.trace.manifest import DataCapabilityReport
from odyssey_fx.backtest.trace.recorder import TraceTable, trace_tables_for
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import PositionId, RunId
from odyssey_fx.common.money import Money, Price, Quantity

__all__ = [
    "BacktestResult",
    "FinalSummaries",
    "HypotheticalCloseLine",
    "RunStatus",
    "SpreadMaterialCounts",
]


class RunStatus(Enum):
    """run の結末（D06 §9.4・§10.4）。"""

    COMPLETED = "COMPLETED"
    FAILED_DATA_ERROR = "FAILED_DATA_ERROR"
    FAILED_CAPABILITY = "FAILED_CAPABILITY"


@dataclass(frozen=True, slots=True)
class HypotheticalCloseLine:
    """残存建玉1つの仮決済の明細（D06 §10.3 の `hypothetical_closed` の内訳。2026-10-21 改訂）。

    連続口座の検証経路の区間の終わりの全決済を方式 (ii)（仮に閉じた損益で決める。実装 PR の
    仮置き 45、2026-10-22 の人間の決定）で行うとき、決済の事実（数量・参照価格・費用）を run の
    成果物から辿れるようにする（D13 §4.5 の記録の要件）。**計算だけ**で、注文・約定・完了取引数・
    balance・リスク枠を変更しない。

    - `reference_bid`: 最終評価価格（直前に完了した執行足の終値。bid）。
    - `exit_price`: 決済の側の価格に決済の滑りを当てた価格（`hypothetical_closed` と同じ式）。
    - `commission`: 決済の手数料（`commission_per_unit × 数量`）。
    - `slippage`: 滑りの金額（`|決済の側の価格 − exit_price| × 数量`）。
    - `profit`: この建玉の仮決済の損益（手数料を引いた後。`hypothetical_closed` の1項）。
    """

    position_id: PositionId
    side: OrderSide
    quantity: Quantity
    reference_bid: Price
    exit_price: Price
    commission: Money
    slippage: Money
    profit: Money

    def __post_init__(self) -> None:
        for name, expected in (
            ("position_id", PositionId),
            ("side", OrderSide),
            ("quantity", Quantity),
            ("reference_bid", Price),
            ("exit_price", Price),
            ("commission", Money),
            ("slippage", Money),
            ("profit", Money),
        ):
            if not isinstance(getattr(self, name), expected):
                raise KernelValueError(
                    f"HypotheticalCloseLine.{name} must be a {expected.__name__}"
                )


@dataclass(frozen=True, slots=True)
class FinalSummaries:
    """末尾の3集計（D06 §10.3、上位設計書 §4.7.13 E）。

    `hypothetical_closed` は**計算だけ**行い、注文・約定・完了取引数・balance・リスク枠を
    変更しない。最終評価価格が無い場合はこの集計を組み立てず、`BacktestResult.summaries` を
    `None` にする（架空の価格で埋めない）。
    """

    realized: Money
    equity_with_mtm: Money
    hypothetical_closed: Money
    cost_breakdown: Mapping[CostKind, Money]
    #: `hypothetical_closed` の建玉ごとの明細（2026-10-21 改訂。`HypotheticalCloseLine`）。
    #: 残存建玉が無ければ空。
    hypothetical_close_lines: tuple[HypotheticalCloseLine, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.hypothetical_close_lines, tuple) or not all(
            isinstance(item, HypotheticalCloseLine) for item in self.hypothetical_close_lines
        ):
            raise KernelValueError(
                "FinalSummaries.hypothetical_close_lines must be a tuple of HypotheticalCloseLine"
            )
        for name in ("realized", "equity_with_mtm", "hypothetical_closed"):
            if not isinstance(getattr(self, name), Money):
                raise KernelValueError(f"FinalSummaries.{name} must be a Money")
        if not isinstance(self.cost_breakdown, Mapping):
            raise KernelValueError("FinalSummaries.cost_breakdown must be a Mapping")
        for kind, amount in self.cost_breakdown.items():
            if not isinstance(kind, CostKind):
                raise KernelValueError("FinalSummaries.cost_breakdown keys must be CostKind")
            if not isinstance(amount, Money):
                raise KernelValueError("FinalSummaries.cost_breakdown values must be Money")


@dataclass(frozen=True, slots=True)
class SpreadMaterialCounts:
    """幅の表の、執行の通貨のマスの材料ごとの件数（D50 第6.1節・第14.4節。実装 PR 4 の確認ページ
    2 回目の答え 3 = B）。

    表のマスごとの「観測のある取引日」を材料（tick だけ・列（補正つき）だけ・両方）で分けた数を、
    執行の通貨の全部のマスで足した数（マスと取引日の組の数。値ではない。PR 4 の仮置き 14。確認
    ページ 3 回目で確定）。研究期間の表の分だけ（PR 4 の仮置き 12 = A）。
    """

    tick: int
    column: int
    both: int

    def __post_init__(self) -> None:
        for name in ("tick", "column", "both"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise KernelValueError(f"SpreadMaterialCounts.{name} must be a non-negative int")


@dataclass(frozen=True, slots=True)
class BacktestResult:
    """評価基盤へ渡す正規化 DTO（D06 §9.4）。"""

    run_id: RunId
    status: RunStatus
    trace_tables: Mapping[TraceTable, str]
    capability_report: DataCapabilityReport
    manifest_ref: str
    swap_modeled: bool = False
    unresolved_intrabar_count: int = 0
    trade_count: int = 0
    opportunity_count: int = 0
    summaries: FinalSummaries | None = None
    #: 仮定付きの値を使った付与の件数の合計（D29 §5.4・§5.5。理由は持たない。仮置き 24【決定】）。
    #: スワップを計上する run だけが持ち、計上しない run では `None`（0 と区別する）。
    swap_assumed_count: int | None = None
    #: 幅の表で幅を付けた約定の件数（D50 第6.1節「仮定付きの印は run の記録とレポートに出す
    #: （スワップの仮定付きの付与の件数と同じ形）」。実装 PR 3 の確認ページの軽い確認 問い 8）。
    #: どのマスも仮定付きなので、表の幅で価格が決まり幅の費用（`SPREAD_IN_PRICE`）が立った約定の数。
    #: 幅の表を使う run だけが持ち、固定の幅の run では `None`（0 と区別する）。
    spread_table_fill_count: int | None = None
    #: 幅の表の材料ごとの件数（D50 第6.1節。2 回目の答え 3 = B。run の結果に置き、run の識別子と
    #: run manifest には入れない。PR 4 の仮置き 17）。表を読めた表を使う run だけが持ち、固定の幅の
    #: run と、表が読めずに止まった run では `None`。
    spread_table_materials: SpreadMaterialCounts | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, RunId):
            raise KernelValueError("BacktestResult.run_id must be a RunId")
        if not isinstance(self.status, RunStatus):
            raise KernelValueError("BacktestResult.status must be a RunStatus")
        if not isinstance(self.trace_tables, Mapping):
            raise KernelValueError("BacktestResult.trace_tables must be a Mapping")
        if not isinstance(self.swap_modeled, bool):
            raise KernelValueError("BacktestResult.swap_modeled must be a bool")
        # スワップの付与の表（表23）は計上する run だけが載せる（D29 §5.1）。計上しない run の
        # 表の並びは表を足す前と同じ。
        expected = trace_tables_for(swap_modeled=self.swap_modeled)
        missing = [table.value for table in expected if table not in self.trace_tables]
        if missing:
            raise KernelValueError(
                f"BacktestResult.trace_tables must name all 15 tables (D06 §9.4); missing {missing}"
            )
        extra = [table.value for table in self.trace_tables if table not in expected]
        if extra:
            raise KernelValueError(
                "BacktestResult.trace_tables names the swap accrual table only for a run that"
                f" models swap (D29 §5.1); unexpected {extra}"
            )
        if not isinstance(self.capability_report, DataCapabilityReport):
            raise KernelValueError(
                "BacktestResult.capability_report must be a DataCapabilityReport"
            )
        if self.swap_modeled != (self.swap_assumed_count is not None):
            raise KernelValueError(
                "BacktestResult.swap_assumed_count is present exactly when the run models swap"
                " (D29 §5.4)"
            )
        if self.swap_assumed_count is not None and (
            isinstance(self.swap_assumed_count, bool)
            or not isinstance(self.swap_assumed_count, int)
            or self.swap_assumed_count < 0
        ):
            raise KernelValueError("BacktestResult.swap_assumed_count must be a non-negative int")
        if self.spread_table_fill_count is not None and (
            isinstance(self.spread_table_fill_count, bool)
            or not isinstance(self.spread_table_fill_count, int)
            or self.spread_table_fill_count < 0
        ):
            raise KernelValueError(
                "BacktestResult.spread_table_fill_count must be a non-negative int or None"
            )
        if self.spread_table_materials is not None and (
            not isinstance(self.spread_table_materials, SpreadMaterialCounts)
            or self.spread_table_fill_count is None
        ):
            raise KernelValueError(
                "BacktestResult.spread_table_materials is a SpreadMaterialCounts of a run that"
                " used a spread table (D50 §6.1)"
            )
        if (self.status is RunStatus.COMPLETED) != (self.summaries is not None):
            raise KernelValueError(
                "FinalSummaries is present exactly when the run completed (D06 §9.4)"
            )
