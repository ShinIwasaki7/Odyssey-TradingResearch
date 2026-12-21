"""単一実行の評価 manifest と識別（D07 §8.1・§8.3・§9.2）。

段階2から作るのは、単一 run の評価 manifest が**再現性の条件そのもの**であり、実験
manifest（段階4）を足すときに置き場所を動かさないためである（D07 §2）。

**実行時刻を入れない**（D07 §8.3）。壁時計の時刻を入れると同じ判断履歴から同じ成果物が
出なくなり、再現性の条件を評価自身が壊す。いつ評価したかはファイルシステムの更新時刻で
足りる。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Final

from odyssey_fx.backtest.trace.recorder import TraceTable, column_names, flatten_row
from odyssey_fx.backtest.trace.result import RunStatus, SpreadMaterialCounts
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.money import CurrencyCode
from odyssey_fx.common.reason import Reason
from odyssey_fx.common.refs import CodeDigest, ContentDigest
from odyssey_fx.evaluation.domain.metrics import TRADE_SWAP_FIELDS, TradeRecord
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.marketdata.domain.spread_table import SpreadTableRef
from odyssey_fx.marketdata.domain.swap_table import SwapTableRef
from odyssey_fx.marketdata.domain.time_rule import TimeRuleTableRef

__all__ = [
    "METRIC_SET_VERSION",
    "TRADE_SWAP_COLUMNS",
    "CalendarRef",
    "EvaluationManifest",
    "EvaluationTable",
    "RunEvaluationId",
    "evaluation_row_columns",
    "evaluation_table_columns",
    "run_evaluation_id",
]

#: 指標集合の版の既定値（D07 §5.5。`odyssey-fx evaluate` の既定）。段階4 で **2** に上げた
#: （19件、#2 の定義を §7.3 で改めた）。`RunEvaluationId` の材料なので、上げれば同じ run の評価
#: 結果が別の場所へ書かれる。2026-10-21 改訂で版 3（#20 を足した 20 件。D07 §5.6）を足し、
#: 実装は版 2 と版 3 の両方を持つ（実装 PR の仮置き 53、2026-10-22 の人間の決定。持つ版の一覧は
#: `evaluation.domain.metrics.METRIC_SET_VERSIONS`）。既定値は版 2 のまま変えない。
METRIC_SET_VERSION: Final = 2

#: 評価が受け取った取引カレンダーの識別と版 `(id, version)`（D07 §8.3・§9.2、D03 §7.4 の
#: 値の伝播表の主キーと同じ組）。
CalendarRef = tuple[str, int]


class EvaluationTable(Enum):
    """評価が出す5表（D07 §8.1）。**どの状態でも5表すべてを書く**。

    指標を出さない状態（`FAILED` / `REJECTED`）では4表を0行で書く。表の有無で状態を
    表すと、書き出しが途中で落ちた成果物と区別できない。
    """

    METRICS = "METRICS"
    CATEGORY_COUNTS = "CATEGORY_COUNTS"
    TRADES = "TRADES"
    FILL_DIAGNOSTICS = "FILL_DIAGNOSTICS"
    CONSISTENCY_CHECKS = "CONSISTENCY_CHECKS"


def _swap_columns() -> tuple[str, ...]:
    """`TRADE_SWAP_FIELDS` を平坦化した列（`Money` は `<名前>_amount` と `<名前>_currency`）。"""
    return tuple(
        name
        for name in column_names(TradeRecord)
        if any(name == field or name.startswith(f"{field}_") for field in TRADE_SWAP_FIELDS)
    )


#: 取引表（`TRADES`）のうち、swap / rollover を計上した run だけが書く列（D29 §5.2・§7.4。
#: `TradeRecord` の `TRADE_SWAP_FIELDS` を平坦化した列）。計上しない run の取引表は、この列を
#: 持たない今までの形のまま書き、結果のダイジェストにも入れない。
TRADE_SWAP_COLUMNS: Final[tuple[str, ...]] = _swap_columns()


def evaluation_row_columns(row: object) -> dict[str, object]:
    """評価の表の1行を保存する形の列に開く（D07 §8.2・§9.2、D06 §9.1 の平坦化）。

    計上しない run の取引の記録（`swap_total` が `None`）からは `TRADE_SWAP_COLUMNS` を除く。
    結果のダイジェスト（`evaluate_run`）と書き出し（`fs_store`）がこの1つの関数を使うので、
    保存された表とダイジェストは食い違わない。
    """
    columns = flatten_row(row)
    if isinstance(row, TradeRecord) and row.swap_total is None:
        for name in TRADE_SWAP_COLUMNS:
            columns.pop(name, None)
    return columns


def evaluation_table_columns(
    table: EvaluationTable, row_type: type, *, swap_modeled: bool
) -> tuple[str, ...]:
    """評価の表の列（行が1件も無くても表の形を保つ。計上しない run の取引表は swap の列なし）。"""
    names = column_names(row_type)
    if table is EvaluationTable.TRADES and not swap_modeled:
        return tuple(name for name in names if name not in TRADE_SWAP_COLUMNS)
    return names


@dataclass(frozen=True, slots=True)
class RunEvaluationId:
    """1回の評価の識別子（D07 §9.2）。

    `digest(run_id, metric_set_version, evaluation_code_digest, calendar_ref)`（v2.0）。
    同じ判断履歴を別の指標集合の版で、別の評価コードで、あるいは別の取引カレンダーで評価した
    結果が、別の識別子になる。カレンダーを入れないと、同じ run を違うカレンダーで評価した
    2つの結果（一方は C10 不合格で `FAILED`）が同じ識別子・同じ保存先になる（D07 §9.2、
    第1.2節の例外 (e)）。

    D02 §7.1 の `EvaluationId`（部品の1回の評価）とは**別の型**であり、名前も混同しない。
    """

    digest: ContentDigest

    def __post_init__(self) -> None:
        if not isinstance(self.digest, ContentDigest):
            raise KernelValueError("RunEvaluationId.digest must be a ContentDigest")

    def __str__(self) -> str:
        return self.digest.hex


def _require_calendar_ref(calendar_ref: object, label: str) -> CalendarRef:
    if (
        not isinstance(calendar_ref, tuple)
        or len(calendar_ref) != 2
        or not isinstance(calendar_ref[0], str)
        or not calendar_ref[0]
        or isinstance(calendar_ref[1], bool)
        or not isinstance(calendar_ref[1], int)
        or calendar_ref[1] < 1
    ):
        raise KernelValueError(
            f"{label} must be the calendar's (id, version) with a non-empty id and a version"
            f" >= 1, got {calendar_ref!r} (D07 §9.2)"
        )
    return (calendar_ref[0], calendar_ref[1])


def run_evaluation_id(
    run_id: RunId,
    metric_set_version: int,
    evaluation_code_digest: CodeDigest,
    calendar_ref: CalendarRef,
) -> RunEvaluationId:
    """`RunEvaluationId` を作る（D07 §9.2 の v2.0 の式）。"""
    if not isinstance(run_id, RunId):
        raise KernelValueError("run_evaluation_id requires a RunId")
    if isinstance(metric_set_version, bool) or not isinstance(metric_set_version, int):
        raise KernelValueError("run_evaluation_id requires an int metric_set_version")
    if metric_set_version < 1:
        raise KernelValueError(
            f"metric_set_version starts at 1, got {metric_set_version} (D07 §9.2)"
        )
    if not isinstance(evaluation_code_digest, CodeDigest):
        raise KernelValueError("run_evaluation_id requires a CodeDigest")
    calendar_id, calendar_version = _require_calendar_ref(calendar_ref, "calendar_ref")
    return RunEvaluationId(
        digest=digest(
            {
                "run_id": run_id.hex,
                "metric_set_version": metric_set_version,
                "evaluation_code_digest": evaluation_code_digest.digest.hex,
                "calendar_ref": {"id": calendar_id, "version": calendar_version},
            }
        )
    )


@dataclass(frozen=True, slots=True)
class EvaluationManifest:
    """評価 manifest（D07 §8.3）。JSON で保存する（ADR-0027）。

    **`swap_modeled` は必須項目**である（D07 §7.2）。省略も `None` も許さない。指標を
    抜き出して比較した時点で注記が消えないよう、manifest と指標の両方に置く。

    **run manifest から写す5項目**（`run_manifest_ref` / `run_code_digest` / `run_status` /
    `run_failure_reason` / `account_currency`）は、**run manifest が読めないとき `None`** に
    なる（D07 v2.0 §3、§10.1.1 の R1-D07-4）。読めなかったことは整合検査 C11 の不合格として
    `CONSISTENCY_CHECKS` 表に残る。

    **実行の能力検査（`DataCapabilityReport`）を写さない**（D07 §8.1）。正本は run manifest
    と結果 DTO であり、評価 manifest は `run_manifest_ref` と `run_status` /
    `run_failure_reason` でそこへ辿れる形だけを持つ。
    """

    run_evaluation_id: RunEvaluationId
    run_id: RunId
    run_manifest_ref: ContentDigest | None
    metric_set_version: int
    calendar_ref: CalendarRef
    evaluation_code_digest: CodeDigest
    run_code_digest: CodeDigest | None
    run_status: RunStatus | None
    run_failure_reason: Reason | None
    account_currency: CurrencyCode | None
    swap_modeled: bool
    status: EvaluationStatus
    result_digest: ContentDigest
    input_tables: tuple[TraceTable, ...]
    fatal_failure_count: int
    warning_failure_count: int
    unreadable_check_count: int
    #: 時刻の規則の表の参照（D07 §28.3。run manifest から写す照合用の項目で、
    #: 結果ダイジェストの入力に
    #: 入れない）。HistData の経路の run・run manifest が読めないときは `None`。
    time_rule_table_ref: TimeRuleTableRef | None = None
    #: swap / rollover を計上した run の値の版の参照（D29 §5.5。run manifest の設定から写す）。
    #: 計上しない run では `None` で、保存する JSON にもキーを書かない（D29 §7.4）。計上した run
    #: でも run manifest が読めないときは `None`（run manifest から写すほかの5項目と同じ。
    #: 実装 PR 4 の仮置き S4-3）。
    swap_table_ref: SwapTableRef | None = None
    #: 仮定付きの値の付与の件数の合計（D29 §5.4・§5.5。`BacktestResult.swap_assumed_count` を
    #: 写す。未決済の建玉の付与を含む run 全体の件数。理由は持たない。仮置き 24【決定】）。
    #: 計上した run だけが持ち、計上しない run では `None`（キーも書かない）。
    swap_assumed_count: int | None = None
    #: 幅の表を使う run の表の版の参照（D50 第6.1節・第14.4節。run manifest の設定の
    #: `spread_table_ref` から写す。D50 の実装 PR 4 の確認ページ 1 回目の軽い確認 c）。固定の幅の
    #: run は `None` で、保存する JSON にもキーを書かない（固定の幅の run の評価 manifest は
    #: 変えない）。
    #: run manifest が読めないときは `None`（スワップと同じ）。
    spread_table_ref: SpreadTableRef | None = None
    #: 表で幅を付けた約定の件数（`BacktestResult.spread_table_fill_count` を写す。仮定付きの印の
    #: 件数。表のマスはすべて仮定付き。D50 第6.1節）。表を使う run だけが持ち、固定の幅の run は
    #: `None`（キーも書かない）。
    spread_table_fill_count: int | None = None
    #: 幅の表の材料ごとの件数（`BacktestResult.spread_table_materials` を写す。D50 第6.1節・
    #: 第14.4節。2 回目の答え 3 = B）。表を読めた表を使う run だけが持ち、ほかは `None`
    #: （キーも書かない）。
    spread_table_materials: SpreadMaterialCounts | None = None

    def __post_init__(self) -> None:
        for name, expected in (
            ("run_evaluation_id", RunEvaluationId),
            ("run_id", RunId),
            ("evaluation_code_digest", CodeDigest),
            ("status", EvaluationStatus),
            ("result_digest", ContentDigest),
        ):
            if not isinstance(getattr(self, name), expected):
                raise KernelValueError(f"EvaluationManifest.{name} must be a {expected.__name__}")
        optional: tuple[tuple[str, type], ...] = (
            ("run_manifest_ref", ContentDigest),
            ("run_code_digest", CodeDigest),
            ("run_status", RunStatus),
            ("run_failure_reason", Reason),
            ("account_currency", CurrencyCode),
        )
        for name, optional_type in optional:
            value = getattr(self, name)
            if value is not None and not isinstance(value, optional_type):
                raise KernelValueError(
                    f"EvaluationManifest.{name} must be a {optional_type.__name__} or None"
                )
        _require_calendar_ref(self.calendar_ref, "EvaluationManifest.calendar_ref")
        if (self.run_status is RunStatus.COMPLETED) and self.run_failure_reason is not None:
            raise KernelValueError(
                "a completed run carries no failure reason (D06 §9.3); a manifest that records"
                " one would describe a run that both finished and failed"
            )
        self._check_swap()
        self._check_spread_table()
        if isinstance(self.metric_set_version, bool) or not isinstance(
            self.metric_set_version, int
        ):
            raise KernelValueError("EvaluationManifest.metric_set_version must be an int")
        if self.metric_set_version < 1:
            raise KernelValueError("EvaluationManifest.metric_set_version starts at 1")
        if not isinstance(self.input_tables, tuple) or not all(
            isinstance(table, TraceTable) for table in self.input_tables
        ):
            raise KernelValueError("EvaluationManifest.input_tables must be a tuple of TraceTable")
        for name in ("fatal_failure_count", "warning_failure_count", "unreadable_check_count"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise KernelValueError(f"EvaluationManifest.{name} must be an int")
            if value < 0:
                raise KernelValueError(f"EvaluationManifest.{name} must be >= 0")
        if self.status is EvaluationStatus.FAILED and self.fatal_failure_count == 0:
            raise KernelValueError(
                "an evaluation that FAILED must name at least one fatal check that did not pass"
                " (D07 §10.1); otherwise the artifact cannot explain the failure"
            )
        if self.status is EvaluationStatus.COMPLETED and self.fatal_failure_count > 0:
            raise KernelValueError(
                "an evaluation with a fatal check that did not pass cannot be COMPLETED (D07 §10.1)"
            )

    def _check_swap(self) -> None:
        """計上する run では値の版の参照が必ずあり、計上しない run では無い（D29 §5.4）。

        `swap_modeled` は必須項目のまま（省略も `None` も許さない。D07 §7.2）。計上した run の
        値の版の参照は run manifest から写すので、run manifest が読めないとき（`run_manifest_ref`
        が `None`）だけ参照なしを許す（読めなかったことは C11 の不合格として残る）。
        """
        if not isinstance(self.swap_modeled, bool):
            raise KernelValueError(
                "EvaluationManifest.swap_modeled must be a bool; it is a required field so that a"
                " reader of the artifact alone can tell whether swap / rollover was modelled"
                " (D07 §7.2)"
            )
        if self.swap_table_ref is not None and not isinstance(self.swap_table_ref, SwapTableRef):
            raise KernelValueError("EvaluationManifest.swap_table_ref must be a SwapTableRef")
        if not self.swap_modeled:
            if self.swap_table_ref is not None or self.swap_assumed_count is not None:
                raise KernelValueError(
                    "an evaluation of a run that does not model swap carries no swap table"
                    " reference and no assumed accrual count (D29 §5.4)"
                )
            return
        if self.swap_table_ref is None and self.run_manifest_ref is not None:
            raise KernelValueError(
                "an evaluation of a run that models swap must name the swap table version the"
                " run read (D29 §5.4・§5.5)"
            )
        count = self.swap_assumed_count
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise KernelValueError(
                "EvaluationManifest.swap_assumed_count must be a non-negative int for a run that"
                " models swap (D29 §5.4)"
            )

    def _check_spread_table(self) -> None:
        """表を使う run だけが件数と表の版を持つ（D50 第6.1節。件数の有無で表を使う run かを
        見分ける）。

        表の版の参照は run manifest から写すので、run manifest が読めないとき（`run_manifest_ref` が
        `None`）だけ参照なしを許す（スワップの `_check_swap` と同じ）。
        """
        ref = self.spread_table_ref
        if ref is not None and not isinstance(ref, SpreadTableRef):
            raise KernelValueError("EvaluationManifest.spread_table_ref must be a SpreadTableRef")
        count = self.spread_table_fill_count
        materials = self.spread_table_materials
        if materials is not None and (
            not isinstance(materials, SpreadMaterialCounts) or count is None
        ):
            raise KernelValueError(
                "EvaluationManifest.spread_table_materials belongs to a run that used a spread"
                " table (D50 §6.1)"
            )
        if count is None:
            if ref is not None:
                raise KernelValueError(
                    "an evaluation of a fixed-spread run carries no spread table reference"
                    " (D50 §6.1)"
                )
            return
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise KernelValueError(
                "EvaluationManifest.spread_table_fill_count must be a non-negative int or None"
            )
        if ref is None and self.run_manifest_ref is not None:
            raise KernelValueError(
                "an evaluation of a run that used a spread table must name the table version"
                " (D50 §6.1)"
            )
