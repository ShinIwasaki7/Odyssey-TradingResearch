"""評価が外から受け取る口（D07 §4.3・§8.2、D01 §4）。

判断履歴の表を読むのも、評価結果を書くのも `ResultRepository` 経由である。**Parquet を
開くのは `evaluation.adapters.fs_store` だけ**で、`domain` と `application` に表形式
ライブラリを入れない（D01 §5・ADR-0025、契約 F5a が機械検査する）。

**表の読み出しに新しいポートを足さない**（D07 §3）。D01 §4 が `ResultRepository` を
「結果の読み書き」として既に確定しており、本モジュールはその操作を具体化するだけである。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from odyssey_fx.backtest.domain.policies import RunConfig
from odyssey_fx.backtest.trace.manifest import RunManifest
from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.backtest.trace.result import BacktestResult
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.money import Money
from odyssey_fx.common.refs import ConfigDigest, ContentDigest, SnapshotRef
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.application.manifest import EvaluationTable, RunEvaluationId
from odyssey_fx.evaluation.domain.baseline_comparison import BaselineComparisonReport
from odyssey_fx.evaluation.domain.experiment import ExperimentManifest, ExperimentOutcome
from odyssey_fx.evaluation.domain.metrics import CategoryCount, MetricRecord
from odyssey_fx.evaluation.domain.path import PathSegmentEnd, PathSegmentStart
from odyssey_fx.evaluation.domain.regimes import RegimeReport
from odyssey_fx.evaluation.domain.search import (
    FoldSelection,
    TrialLedgerBinding,
    TrialLedgerDefect,
    TrialLedgerLine,
    TrialRunRecord,
    TrialStartRecord,
    TrialUnitKey,
)
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.evaluation.domain.trade_diagnostics import TradeDiagnosticsReport
from odyssey_fx.evaluation.domain.trade_excursions import MinuteSpread, require_minute_spread
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.marketdata.domain.access import AccessClass
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.consumption_log import ConsumptionRow
from odyssey_fx.marketdata.domain.quality_access import (
    QualityAccessLogContents,
    QualityAccessLogFailure,
    QualityAccessRow,
    QualityLogAppendRefused,
)
from odyssey_fx.marketdata.domain.snapshot import PartitionId
from odyssey_fx.strategy.compiler.compiled import CompiledStrategy

if TYPE_CHECKING:  # pragma: no cover - 型検査のためだけの参照
    # `evaluate_run` は実行時に本モジュールを import する。書き出し口の引数の型を
    # 正しく書くためだけの参照なので、実行時の循環を作らないようここへ置く。
    from odyssey_fx.evaluation.application.evaluate_run import EvaluationReport

__all__ = [
    "BacktestRunner",
    "ColumnValueKind",
    "DailyBarSource",
    "DailyBarsUnavailable",
    "EvaluationReadFailure",
    "ExperimentStore",
    "HoldoutAccessLog",
    "HoldoutAccessLogStop",
    "ManifestReadFailure",
    "MinuteBarSource",
    "MinuteBars",
    "MinuteBarsUnavailable",
    "ManifestSaveResult",
    "PushOutcomeUnknown",
    "QualityAccessLog",
    "ResultReadFailure",
    "ResultRepository",
    "SearchRecords",
    "SegmentPlanner",
    "SegmentRunPlan",
    "SnapshotCatalog",
    "StoredEvaluation",
    "TableReadResult",
    "TraceColumnSpec",
    "TrialLedgerAppendRefused",
    "TrialLedgerContents",
    "TrialLedgerReadFailure",
    "TrialLedgerRefusal",
]


class ColumnValueKind(Enum):
    """読んだ文字列をどの型として解釈するか（D07 §4.3）。

    判断履歴の列はすべて文字列（または `None`）として渡り、解釈は `evaluation.application`
    が行う。十進数の単一の列は人が読める固定小数表記なので `Decimal(文字列)` で厳密に
    往復する（D06 §9.1 v1.3）。
    """

    #: そのまま文字列として読む（ID・銘柄・列挙の値など）。
    STRING = "STRING"
    #: `Decimal(文字列)` で厳密に往復する十進数。
    DECIMAL = "DECIMAL"
    #: 十進整数。
    INT = "INT"
    #: D02 §3.1 の UTC 時刻文字列。
    TIME = "TIME"
    #: 列挙の値（語彙の正本は各設計文書）。
    ENUM = "ENUM"
    #: 正規化エンコード文字列の列（可変長の入れ子）。
    LIST_STRING = "LIST_STRING"


@dataclass(frozen=True, slots=True)
class TraceColumnSpec:
    """読み出す列1件の宣言（D07 §4.2・§4.3）。

    `required=True` の列が表に無ければ、その場で例外にせず**致命の整合検査の不合格**として
    記録する（D07 §4.3、§10.2 の C1）。評価は「なぜ評価できなかったか」を残すことが仕事
    であり、読み出し時に落ちると理由が残らない。
    """

    table: TraceTable
    column: str
    value_kind: ColumnValueKind
    required: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.table, TraceTable):
            raise KernelValueError("TraceColumnSpec.table must be a TraceTable")
        if not isinstance(self.column, str) or not self.column:
            raise KernelValueError("TraceColumnSpec.column must be a non-empty str")
        if not isinstance(self.value_kind, ColumnValueKind):
            raise KernelValueError("TraceColumnSpec.value_kind must be a ColumnValueKind")
        if not isinstance(self.required, bool):
            raise KernelValueError("TraceColumnSpec.required must be a bool")


@dataclass(frozen=True, slots=True)
class TableReadResult:
    """表1つの読み出し結果（D07 §4.3）。

    **列が無いことと、行が0件であることを戻り値で区別する**。行の `tuple` だけを返す形に
    すると、0行の表では「必須列はあるが行が無い」と「列自体が無い」を呼び出し側が区別
    できず、整合検査 C1 を実施できない。

    `rows` は**要求した列だけ**を `TraceColumnSpec` の順に並べた、文字列（または `None`）の
    行の `tuple` である。要求した列のうち表に無いものがあれば `rows` は空になる。
    """

    table: TraceTable
    table_present: bool
    missing_columns: tuple[str, ...] = ()
    rows: tuple[tuple[str | None, ...], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.table, TraceTable):
            raise KernelValueError("TableReadResult.table must be a TraceTable")
        if not isinstance(self.table_present, bool):
            raise KernelValueError("TableReadResult.table_present must be a bool")
        if not isinstance(self.missing_columns, tuple) or not all(
            isinstance(name, str) for name in self.missing_columns
        ):
            raise KernelValueError("TableReadResult.missing_columns must be a tuple of str")
        if not isinstance(self.rows, tuple):
            raise KernelValueError("TableReadResult.rows must be a tuple")
        for row in self.rows:
            if not isinstance(row, tuple) or not all(
                item is None or isinstance(item, str) for item in row
            ):
                raise KernelValueError(
                    "TableReadResult.rows must hold tuples of str | None (D07 §4.3)"
                )
        if self.rows and (self.missing_columns or not self.table_present):
            raise KernelValueError(
                "a table read that is missing columns (or the table itself) cannot also carry"
                " rows; the caller could not tell which columns the values belong to"
                " (D07 §4.3)"
            )


@dataclass(frozen=True, slots=True)
class ManifestReadFailure:
    """run manifest を読めなかったこと（D07 v2.0 §3、§10.1.1 の R1-D07-4）。

    `detail` は読めなかった理由（D02 §9.3 の正規化エンコード文字列）。評価はこれを整合検査
    C11 `run_manifest_readable` の観測値として残す。構造エラーとして例外にすると、評価の
    成果物が何も残らず、run のディレクトリが壊れていることを結果から説明できない。
    """

    run_id: RunId
    detail: str

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, RunId):
            raise KernelValueError("ManifestReadFailure.run_id must be a RunId")
        if not isinstance(self.detail, str) or not self.detail:
            raise KernelValueError("ManifestReadFailure.detail must be a non-empty str")


@dataclass(frozen=True, slots=True)
class ResultReadFailure:
    """保存済みの結果 DTO（`runs/<run_id>/result.json`）を読めなかったこと（D07 v2.0 §3・§4.1）。

    `ManifestReadFailure` と同じ形。結果 DTO は評価の入力1そのものなので、これを受け取った
    呼び出し側は評価を始めない（`evaluate` コマンドは終了コード 2、`RunExperiment` は既存の
    成果物を再利用できないとして拒否。D07 §4.1）。
    """

    run_id: RunId
    detail: str

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, RunId):
            raise KernelValueError("ResultReadFailure.run_id must be a RunId")
        if not isinstance(self.detail, str) or not self.detail:
            raise KernelValueError("ResultReadFailure.detail must be a non-empty str")


@dataclass(frozen=True, slots=True)
class StoredEvaluation:
    """保存済みの評価 manifest から読んだ、再利用の判断に要る値（D07 §19.6 の手順2）。"""

    run_id: RunId
    run_evaluation_id: RunEvaluationId
    metric_set_version: int
    status: EvaluationStatus
    result_digest: ContentDigest

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, RunId):
            raise KernelValueError("StoredEvaluation.run_id must be a RunId")
        if not isinstance(self.run_evaluation_id, RunEvaluationId):
            raise KernelValueError("StoredEvaluation.run_evaluation_id must be a RunEvaluationId")
        if isinstance(self.metric_set_version, bool) or not isinstance(
            self.metric_set_version, int
        ):
            raise KernelValueError("StoredEvaluation.metric_set_version must be an int")
        if not isinstance(self.status, EvaluationStatus):
            raise KernelValueError("StoredEvaluation.status must be an EvaluationStatus")
        if not isinstance(self.result_digest, ContentDigest):
            raise KernelValueError("StoredEvaluation.result_digest must be a ContentDigest")


@dataclass(frozen=True, slots=True)
class EvaluationReadFailure:
    """評価の保存先はあるが、評価 manifest を読めなかったこと（D07 §19.6 の手順5）。"""

    run_id: RunId
    detail: str

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, RunId):
            raise KernelValueError("EvaluationReadFailure.run_id must be a RunId")
        if not isinstance(self.detail, str) or not self.detail:
            raise KernelValueError("EvaluationReadFailure.detail must be a non-empty str")


@runtime_checkable
class ResultRepository(Protocol):
    """run の成果物の読み書き（D01 §4、D07 §4.3・§8.2）。

    実装は `evaluation.adapters.fs_store`。ポート定義は import せず、構造的に満たす
    （D01 §2.2 規則7）。
    """

    def read_manifest(self, run_id: RunId) -> RunManifest | ManifestReadFailure:
        """run manifest を読む（D06 §9.3）。

        **読めないとき（ファイルが無い・壊れている）は例外にせず `ManifestReadFailure` を
        返す**（D07 v2.0 §3、§10.1.1 の R1-D07-4）。評価はそれを整合検査 C11 の不合格として
        残し、manifest を使わない検査は実施する。
        """
        ...

    def read_table(
        self, run_id: RunId, table: TraceTable, columns: tuple[TraceColumnSpec, ...]
    ) -> TableReadResult:
        """判断履歴の表から、要求した列だけを読む（D07 §4.3）。"""
        ...

    def write_evaluation(
        self, report: EvaluationReport, rows: Mapping[EvaluationTable, tuple[object, ...]]
    ) -> None:
        """評価結果の5表と評価 manifest を書く（D07 §8.2）。

        保存先が既にあれば、何も書かずに `ArtifactAlreadyExists` で失敗する（R4）。
        """
        ...

    def read_result(self, run_id: RunId) -> BacktestResult | ResultReadFailure:
        """`runs/<run_id>/result.json` を読む（D07 v2.0 §4.1。形式の正本は D06 §9.1・§9.4）。

        **読めないとき（ファイルが無い・壊れている・中身の `run_id` が引数と違う）は例外に
        せず `ResultReadFailure` を返す**。
        """
        ...

    def run_exists(self, run_id: RunId) -> bool:
        """`runs/<run_id>/` が既にあるか（D07 §19.6 の手順1。空・書きかけ・リンクも「ある」）。

        run manifest が読めないことと、保存先が無いことを区別するための操作である。区別しない
        と、壊れた既存の成果物を「無い」と読んで記録票を保存した後に、run の書き込みが
        `ArtifactAlreadyExists` で落ちる（D07 §19.6 の手順5 は書き込みの失敗を既存の成果物の
        検出に使わないと定める）。
        """
        ...

    def read_evaluation(
        self, run_id: RunId, run_evaluation_id: RunEvaluationId
    ) -> StoredEvaluation | EvaluationReadFailure | None:
        """評価 manifest を読む（D07 §19.6 の手順2・5）。

        読む先は `runs/<run_id>/eval/<run_evaluation_id>/evaluation.json`。

        保存先が無ければ `None`、あるが読めなければ `EvaluationReadFailure`。
        """
        ...

    def read_evaluation_metrics(
        self, run_id: RunId, run_evaluation_id: RunEvaluationId
    ) -> tuple[MetricRecord, ...] | EvaluationReadFailure:
        """保存済みの評価の `METRICS` 表を読む（D07 v2.11 §3・§19.6）。

        行を `MetricId` の宣言順の `MetricRecord` として返す（0行の表は空の組）。保存先か表が
        無い・読めない・`MetricRecord` の形で読めない・評価 manifest の識別子が引数と合わない
        ときは `EvaluationReadFailure` を返す。**評価をやり直して補わない**。
        """
        ...

    def read_evaluation_categories(
        self, run_id: RunId, run_evaluation_id: RunEvaluationId
    ) -> tuple[CategoryCount, ...] | EvaluationReadFailure:
        """保存済みの評価の `CATEGORY_COUNTS` 表を読む（取引の診断の通過件数。D44 §3.3 の 8）。

        行を保存された順の `CategoryCount` として返す（0行の表は空の組）。保存先か表が無い・
        読めない・`CategoryCount` の形で読めない・評価 manifest の識別子が引数と合わないときは
        `EvaluationReadFailure` を返す（`read_evaluation_metrics` と同じ扱い）。**評価をやり直して
        補わない**。
        """
        ...


class ManifestSaveResult(Enum):
    """記録票の保存の結果（D07 §19.3）。"""

    #: 保存先に記録票が無かったので書いた。
    CREATED = "CREATED"
    #: 同じ識別子の記録票が既にあったので何もしなかった（同じ版の再実行は正当）。
    ALREADY_IDENTICAL = "ALREADY_IDENTICAL"
    #: 識別子の違う記録票（または読めない記録票）が既にあったので書かずに拒否した。
    CONFLICT = "CONFLICT"


@dataclass(frozen=True, slots=True)
class TrialLedgerContents:
    """試行台帳を読んだ結果（D09 §3・§10.12.6）。

    `lines` は改行で終わった完全な行を書かれた順に型へ直したもの、`torn_tail` は末尾に書きかけの
    行（最後の改行より後の、改行で終わらない断片）があったか。書きかけは `lines` に入れない。
    """

    lines: tuple[TrialLedgerLine, ...]
    torn_tail: bool

    def __post_init__(self) -> None:
        if not isinstance(self.lines, tuple) or not all(
            isinstance(line, TrialLedgerLine) for line in self.lines
        ):
            raise KernelValueError("TrialLedgerContents.lines must be a tuple of TrialLedgerLine")
        if not isinstance(self.torn_tail, bool):
            raise KernelValueError("TrialLedgerContents.torn_tail must be a bool")


@dataclass(frozen=True, slots=True)
class TrialLedgerReadFailure:
    """試行台帳を読めなかったこと（D09 §3・§10.12.2）。

    `kind` は当たった検査の種類、`line_number` は最初に見つけた食い違いの行（1 始まり。ファイルを
    開けないとき・成果物からの逆照合 L11 のときは `None`）、`detail` は理由（D07 §3 の
    `ManifestReadFailure` と同じ考え方の文字列）。
    """

    kind: TrialLedgerDefect
    line_number: int | None
    detail: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, TrialLedgerDefect):
            raise KernelValueError("TrialLedgerReadFailure.kind must be a TrialLedgerDefect")
        if self.line_number is not None and (
            isinstance(self.line_number, bool)
            or not isinstance(self.line_number, int)
            or self.line_number < 1
        ):
            raise KernelValueError("TrialLedgerReadFailure.line_number must be an int >= 1")
        if not isinstance(self.detail, str) or not self.detail:
            raise KernelValueError("TrialLedgerReadFailure.detail must be a non-empty str")


class TrialLedgerRefusal(Enum):
    """台帳への追記を断った理由（D09 §3・§10.12.1）。"""

    #: ロックを作れない（追記中の書き手がいる、または止まった書き手のロックが残っている）。
    LOCKED = "LOCKED"
    #: 読んだ後に台帳の末尾が変わった（新しい行の `prev` が末尾と合わない）。
    TAIL_CHANGED = "TAIL_CHANGED"
    #: 台帳が読めない。
    READ_FAILED = "READ_FAILED"
    #: 足す行が読込の検査に合わない（書くと、次の読込から台帳全体が読めなくなる）。
    LINE_INVALID = "LINE_INVALID"
    #: 書き込みか同期に失敗した（行が完全に残っていれば、次の読込で有効な行になる）。
    WRITE_FAILED = "WRITE_FAILED"


@dataclass(frozen=True, slots=True)
class TrialLedgerAppendRefused:
    """台帳への追記を断ったこと（D09 §3・§10.12.1）。`read_failure` は `READ_FAILED` のときだけ。"""

    kind: TrialLedgerRefusal
    read_failure: TrialLedgerReadFailure | None
    detail: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, TrialLedgerRefusal):
            raise KernelValueError("TrialLedgerAppendRefused.kind must be a TrialLedgerRefusal")
        if (self.kind is TrialLedgerRefusal.READ_FAILED) != isinstance(
            self.read_failure, TrialLedgerReadFailure
        ):
            raise KernelValueError(
                "TrialLedgerAppendRefused.read_failure is set exactly when the kind is READ_FAILED"
            )
        if not isinstance(self.detail, str) or not self.detail:
            raise KernelValueError("TrialLedgerAppendRefused.detail must be a non-empty str")


class SearchRecords(Protocol):
    """計算の段の中身（`SearchExecution`）が記録を渡す先。

    探索の実行では `ExperimentStore`（版のディレクトリに書く）、段の実行では `StageRecords`
    （ファイルに書かずに受け取る。D45 §20.6）。操作の意味は `ExperimentStore` の同じ名前の操作に
    書く。
    """

    def write_trial_start(self, record: TrialStartRecord) -> None: ...

    def write_trial_run(self, record: TrialRunRecord) -> None: ...

    def write_selection(self, variant: Variant, selection: FoldSelection) -> None: ...

    def write_path_segment_start(self, record: PathSegmentStart) -> None: ...

    def write_path_segment_end(self, record: PathSegmentEnd) -> None: ...

    def write_regimes(self, report: RegimeReport) -> None: ...

    def write_trade_diagnostics(self, report: TradeDiagnosticsReport) -> int: ...


@runtime_checkable
class ExperimentStore(Protocol):
    """実験の記録票と結末記録の保存（D01 §4、D07 §19.3）。実装は `evaluation.adapters.fs_store`。

    1つの実装は1つの実験の版のディレクトリ（`runs/experiments/<name>/v<version>/`）を扱う。

    **探索の実験の記録**（D09 §10.3・§10.10・§10.12・§11.1。段階5 実装 PR 4）: 開始記録・試行記録・
    選定記録・集約表・実行番号の束縛の記録を版のディレクトリの `search/` に書き（どれも既にあれば
    何も書かずに失敗する。R4）、試行台帳
    （`<リポジトリのルートディレクトリ>/research/trial_ledger.jsonl`）を読み、1行ずつ追記する。同じ
    版の再実行の退避（「退避中」の印を含む。D09 §11.3）は、探索の記録票の `save_manifest` が保存の
    直後に行う。
    """

    def save_manifest(self, manifest: ExperimentManifest) -> ManifestSaveResult:
        """記録票を保存する（D07 §19.3 の記録票の書き込み）。

        無ければ書く（一時ファイル＋改名で原子的に）。あり、識別子が同じなら何もしない。
        あり、識別子が違う（または読めない）なら書かずに `CONFLICT`。保存が成功した
        （`CREATED` か `ALREADY_IDENTICAL`）ときは、run を始める前に、同じ版に既にある結末
        記録を `experiment_outcome.<n>.json` へ退避する（同節の結末記録の書き込み）。
        """
        ...

    def read_manifest(self, path: str) -> ExperimentManifest:
        """実験の版のディレクトリ `path` の記録票を読む。読めなければ構造エラー。"""
        ...

    def write_outcome(self, outcome: ExperimentOutcome) -> None:
        """結末記録 `experiment_outcome.json` を書く（D07 §19.3）。"""
        ...

    def write_trial_start(self, record: TrialStartRecord) -> None:
        """単位の開始記録 `search/<組>/units/f<k>_<局面>_t<i>.start.json` を書く（D09 §10.3）。

        保存先は組ごと（2026-10-21 改訂。実装 PR の仮置き 47）。
        """
        ...

    def write_trial_run(self, record: TrialRunRecord) -> None:
        """単位の試行記録 `search/<組>/units/f<k>_<局面>_t<i>.json` を書く（D09 §10.3）。"""
        ...

    def write_selection(self, variant: Variant, selection: FoldSelection) -> None:
        """組の fold の選定記録 `search/<組>/selection_f<k>.json` を書く（D09 §7.5）。"""
        ...

    def write_path_segment_start(self, record: PathSegmentStart) -> None:
        """経路の区間の開始記録 `search/<組>/path/s<b>.start.json` を書く（D13 §4.7 の 1。
        実装 PR の仮置き 48。既にあれば何も書かずに失敗する。R4）。"""
        ...

    def write_path_segment_end(self, record: PathSegmentEnd) -> None:
        """経路の区間の終端の記録 `search/<組>/path/s<b>.json` を書く（D13 §4.5 の「記録」。
        既にあれば何も書かずに失敗する。R4）。"""
        ...

    def write_aggregate_tables(
        self,
        manifest: ExperimentManifest,
        variant: Variant,
        selections: tuple[FoldSelection, ...],
        records: tuple[TrialRunRecord, ...],
        metrics: Mapping[TrialUnitKey, tuple[MetricRecord, ...]],
    ) -> None:
        """組の集約表2つを `search/<組>/` に書く（D09 §11.2、D07 v2.11 §3。2026-10-21 改訂で
        組ごとの保存先。実装 PR の仮置き 47）。

        記録票（割当・コンパイル結果）・選定記録（候補の区分・選んだ試行）・試行記録（run と評価の
        項目）から行を作る。指標の行は、選定・判定に使った各単位の指標（`metrics`。試行記録の
        単位ごと）を写す。評価の成果物をここで読まない（D09 §17.7.4 の4）。0 行でも列と型を残す。
        試行記録と `metrics` の単位が一致しなければ構造エラー。
        """
        ...

    def write_regimes(self, report: RegimeReport) -> None:
        """組の局面の成果物 `search/regimes_<組>.json` を書く（D24 §5.4・§9.3、仮置き 15）。

        正規化エンコード（D02 §9.3）の JSON で書く。結末記録にはその値のダイジェストだけを入れる。
        既にあれば何も書かずに失敗する（R4）。研究ポリシーの版 5 以上を指す探索の実験だけが呼ぶ。
        """
        ...

    def write_trade_diagnostics(self, report: TradeDiagnosticsReport) -> int:
        """組の取引の診断の成果物 `search/trade_diagnostics_<組>.json` を書く（D44 §6.1）。

        正規化エンコード（D02 §9.3）の JSON で書く。結末記録にはその値のダイジェストだけを入れる。
        既にあれば何も書かずに失敗する（R4）。書いたファイルのバイト数を返す（D44 §7.3 の計測）。
        """
        ...

    def write_baseline_comparison(self, report: BaselineComparisonReport) -> None:
        """組の基準との比べの成果物 `search/baseline_comparison_<組>.json` を書く（D45 §7.1）。

        取引の診断の成果物と同じく、正規化エンコード（D02 §9.3）の JSON で書き、結末記録にはその値の
        ダイジェストだけを入れる。既にあれば何も書かずに失敗する（R4）。
        """
        ...

    def write_ledger_binding(self, binding: TrialLedgerBinding) -> None:
        """実行番号の束縛の記録 `search/ledger_execution.json` を書く（D09 §10.12.3 の2）。"""
        ...

    def read_trial_ledger(self) -> TrialLedgerContents | TrialLedgerReadFailure:
        """試行台帳を読む（D09 §10.12.1 の操作の形）。読込の検査に当たれば読めない理由を返す。"""
        ...

    def append_trial_ledger(
        self, line: TrialLedgerLine
    ) -> TrialLedgerLine | TrialLedgerAppendRefused:
        """1行の包みを、ロックと末尾の照合の下で台帳へ追記する（D09 §10.12.1 の操作の形）。"""
        ...

    def read_ledger_bindings(
        self, out_base: str
    ) -> tuple[tuple[str, TrialLedgerBinding | TrialLedgerReadFailure], ...]:
        """成果物の基点の下の各実験の版の、束縛の記録がある最も新しい世代の束縛の記録を集める。

        パス（基点からの相対パス）の辞書順に `(パス, 中身か読めない理由)` を返す（D09 §10.12.1・
        §10.12.2 の L11。Q38・Q39）。
        """
        ...


@dataclass(frozen=True, slots=True)
class SegmentRunPlan:
    """経路の区間の run の設定と予測値（D13 §4.7 の 1。区間の開始記録の材料）。"""

    config: RunConfig
    config_digest: ConfigDigest
    expected_run_id: RunId

    def __post_init__(self) -> None:
        if not isinstance(self.config, RunConfig):
            raise KernelValueError("SegmentRunPlan.config must be a RunConfig")
        if not isinstance(self.config_digest, ConfigDigest):
            raise KernelValueError("SegmentRunPlan.config_digest must be a ConfigDigest")
        if not isinstance(self.expected_run_id, RunId):
            raise KernelValueError("SegmentRunPlan.expected_run_id must be a RunId")


@runtime_checkable
class SegmentPlanner(Protocol):
    """経路の区間の run の設定を組み立てる（D13 §4.5・§4.7。実装は合成）。

    区間の設定は、全 fold の選定の後に決まる実行区間と、前の区間の結果で決まる初期残高に依る
    ので、記録票の時点では作れない（D13 §4.7）。合成は独立口座の単位と同じ材料（組の snapshot・
    口座・ポリシー・執行系列・seed・コンパイル結果）から、実行区間・初期残高・run の終わり方
    `CLOSE_ALL` だけを変えた `RunConfig` と、その `ConfigDigest`・予測 `RunId` を返し、その設定を
    実行してよい設定として runner に登録する。
    """

    def plan(
        self,
        variant: Variant,
        compiled: CompiledStrategy,
        interval: Interval,
        initial_balance: Money,
    ) -> SegmentRunPlan: ...


@runtime_checkable
class BacktestRunner(Protocol):
    """単一 run の実行（D01 §4、D07 §19.4）。実装は `app` が `RunBacktest` を適合させる。

    置換の指示を受け取らない（常に「存在すれば失敗」で書く。D07 §19.6 の手順4）。
    """

    def run(self, config: RunConfig, compiled: CompiledStrategy) -> BacktestResult:
        """run を1回行い、判断履歴・run manifest・結果を保存して結果を返す。"""
        ...


@runtime_checkable
class SnapshotCatalog(Protocol):
    """記録票に固定する許可 partition のアクセス分類の取得（D01 §4、D07 §20.3 の P2）。"""

    def access_classes(
        self, snapshot: SnapshotRef, partitions: frozenset[PartitionId]
    ) -> Mapping[PartitionId, AccessClass]:
        """snapshot の manifest が記録する、各 partition のアクセス分類。"""
        ...


@runtime_checkable
class QualityAccessLog(Protocol):
    """品質確認の閲覧の記録の読み書き（D01 §4、ADR-0035 第4項、ADR-0036 第9項の 4）。

    消費の記録（`HoldoutAccessLog`。snapshot の `access_log.jsonl`）とは別のポート・別の記録で
    ある（P1-3「閲覧記録と消費記録を明確に区別する」）。実装は `marketdata.adapters` の記録の
    ファイル（`research/quality_access_log.jsonl`）で、`app` が結線する。行の型は
    `marketdata.domain`。
    """

    def read(self) -> QualityAccessLogContents | QualityAccessLogFailure:
        """記録を読む。行の形と構造の誤り（ADR-0035 第4項の 6）に当たれば失敗を返す。"""
        ...

    def append(self, row: QualityAccessRow) -> QualityAccessRow | QualityLogAppendRefused:
        """1 行を追記し、読み直して一致を確かめる。成功なら `row`、断れば理由を返す。"""
        ...


class HoldoutAccessLogStop(Exception):
    """消費の記録の追記・commit・push を止めた（`HoldoutAccessLog`。fail-closed）。

    `stage` は止まった段（`base`（origin の確認）・`append`（追記）・`commit`・`push`）。
    `detail` は人間が読む理由（件数・識別子・git の終了コードだけ。価格を含まない）。
    `commit` は push が origin に届いた後に止まったときの commit の識別子（それ以外は `None`）。
    """

    def __init__(self, stage: str, detail: str, *, commit: str | None = None) -> None:
        super().__init__(f"{stage}: {detail}")
        self.stage = stage
        self.detail = detail
        self.commit = commit


class PushOutcomeUnknown(HoldoutAccessLogStop):
    """push の結果が分からない（応答が途切れ、origin に尋ね直せない。D09 §9.10.2 の段 4）。

    commit は手元に残り、origin に届いたかは人間が確かめる（最終検証はロックを残して終了コード 1）。
    """


@runtime_checkable
class HoldoutAccessLog(Protocol):
    """封印の区分の消費の記録（snapshot の `access_log.jsonl`）の追記と origin への公開（D01 §4）。

    ADR-0038 第8項の 3 が引き継ぐ ADR-0014 の「消費遷移の直列化」（origin の既定ブランチへの push
    を compare-and-set とする）の手順を、このポートの操作で行う。実装は `marketdata` の消費の記録と
    git の取得・commit・push を `app` が適合させる（D01 §4 v2.8。D09 Q11）。品質確認の閲覧の記録
    （`QualityAccessLog`）とは別のポート・別の記録である（P1-3）。行は版 1（D09 §9.10.4。型は
    `marketdata.domain.consumption_log`）で書く（R4。後からの違反の判定の管理コマンドも同じ）。
    どの操作も失敗したら `HoldoutAccessLogStop` を送出する。
    """

    def require_published_base(self, paths: Sequence[str]) -> None:
        """origin の既定ブランチに知らない追記が無いことを確かめる（ADR-0014 の消費の手順 (1)）。

        `paths` はこれから commit するファイル（リポジトリのルートディレクトリからの相対パス）。
        worktree のそれらのファイルが、手元の最新の commit の内容の後ろに行を足しただけであることも
        確かめる。
        """
        ...

    def append_row(self, snapshot_id: str, row: ConsumptionRow) -> str:
        """版 1 の消費の行を 1 行追記し、読み直して一致を確かめる。書いたファイルの相対パス。"""
        ...

    def publish(
        self,
        paths: Sequence[str],
        message: str,
        *,
        restore_on_reject: bool = False,
        confirm_unknown: bool = False,
    ) -> str | None:
        """`paths` だけを commit し、origin の既定ブランチへ push する（ADR-0014 の手順 (2)(3)）。

        成功したら commit の識別子、commit する変更が無ければ `None` を返す。push に失敗したら
        commit を取り消して止める（部分的な commit を残さない）。`restore_on_reject` なら追記した
        ファイルもコミット済みの内容に戻す（仮置き R2-2）。`confirm_unknown` なら push の失敗の後に
        origin に尋ね直し、届いていれば成功、尋ねられなければ `PushOutcomeUnknown`。
        """
        ...


@dataclass(frozen=True, slots=True)
class DailyBarsUnavailable:
    """局面の付与に使う日足を読めなかったこと（理由つき。D24 §5.2・§9.2 の局面の行）。

    系列が snapshot に無い・日足が 1 本も無いなど、読みの制限の内側で読めなかったときの値。
    局面の成果物に「出せない（理由）」を書き、判定は変わらない。読みの制限の外への要求
    （封印・隔離の partition）はこの値にせず、構造エラーで止める（RP5-15）。
    """

    reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.reason, str) or not self.reason:
            raise KernelValueError("DailyBarsUnavailable.reason must be a non-empty str")


@runtime_checkable
class DailyBarSource(Protocol):
    """局面の付与に使う日足の読み出し（D24 §5.2、決定 164。実装は合成が結線する）。

    組ごとの snapshot の、執行系列の通貨の日足（bid。ニューヨーク 17 時の日足）を、snapshot の
    最初の日足から、`bar_start` が `until` より前の日足まで `bar_start` の昇順で返す。各日足の
    `available_at` は、その実験の遅延シナリオを当てた公開時刻（run と同じ公開予定と遅延。
    D24 §5.1）。局面の関数は参照時点ごとにこの公開時刻で足を選ぶ。

    **読みの制限**（D24 §5.2。既存の検査 P2 と同じ）: 読むのは研究履歴の partition だけで、
    `until` までの日足が研究履歴の外（封印・隔離の partition）に及ぶ要求は、足を 1 本も読まずに
    `HoldoutAccessViolation`（`marketdata.domain.errors`。構造エラー）で止める（RP5-15）。
    読みの制限の内側で読めないときは `DailyBarsUnavailable`。
    """

    def daily_bars(
        self, variant: Variant, until: UtcTime
    ) -> tuple[Bar, ...] | DailyBarsUnavailable: ...


@dataclass(frozen=True, slots=True)
class MinuteBarsUnavailable:
    """取引の診断に使う 1 分足を読めなかったこと（理由つき。D44 §6.2 の E4）。

    系列が snapshot に無いなど、読みの制限の内側で読めなかったときの値。診断の成果物の項目 2・3・4
    に「出せない（理由）」を書き、判定は変わらない。読みの制限の外への要求（run の区間の外・
    研究期間の外・封印と隔離の partition）はこの値にせず、構造エラーで止める（D44 §6.4）。
    """

    reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.reason, str) or not self.reason:
            raise KernelValueError("MinuteBarsUnavailable.reason must be a non-empty str")


@dataclass(frozen=True, slots=True)
class MinuteBars:
    """取引 1 件の読む区間の 1 分足と、値動きを価格にする材料（D44 §3.1・§6.2）。

    - `bars`: 区間に収まる bid の 1 分足（始まりの昇順。snapshot の足のまま）。
    - `unrecorded`: 区間の中で、取引カレンダーでは開いているのに 1 分足の無い分の始まり（昇順）。
    - `published_at`: 足の公開時刻を返す関数（その実験の遅延シナリオを当てた as-of の公開時刻。
      run と同じ公開予定と遅延。足の値は変えない）。入場の後の値動きの足を選ぶときだけ呼ぶ。
    - `spread_model`: run の提示価格の幅のモデル（売りの決済する側の価格 ask を bid から作る）。
      幅の表を使う run（D50 第8.1節・第8.3節）では、1 分足の始まりの時刻のマスの幅を引く物
      （`MinuteSpread`）。
    - `pip_size`: 銘柄仕様の pip の大きさ。
    """

    bars: tuple[Bar, ...]
    unrecorded: tuple[UtcTime, ...]
    published_at: Callable[[Bar], UtcTime]
    spread_model: MinuteSpread
    pip_size: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.bars, tuple) or not all(isinstance(bar, Bar) for bar in self.bars):
            raise KernelValueError("MinuteBars.bars must be a tuple of Bar")
        if not isinstance(self.unrecorded, tuple) or not all(
            isinstance(minute, UtcTime) for minute in self.unrecorded
        ):
            raise KernelValueError("MinuteBars.unrecorded must be a tuple of UtcTime")
        if not callable(self.published_at):
            raise KernelValueError("MinuteBars.published_at must be callable")
        require_minute_spread(self.spread_model, "MinuteBars")
        if not isinstance(self.pip_size, Decimal) or self.pip_size <= 0:
            raise KernelValueError("MinuteBars.pip_size must be a positive Decimal")


@runtime_checkable
class MinuteBarSource(Protocol):
    """取引の診断に使う 1 分足の読み出し（D44 §6.2、決定 D44-1。実装は合成が結線する）。

    組の snapshot の、執行系列の通貨の bid の 1 分足を、`window` の中に収まる分だけ返す。

    **読みの制限**（D44 §6.4。局面の日足の読み出しと同じ守り）: `bounds` は取引の run の区間で、
    `window` がその外に出る要求と、どちらかが研究期間の終わり（2024-01-01）を越える要求は、足を
    1 本も読まずに `MinuteWindowViolation`（`evaluation.domain.trade_excursions`。構造エラー）で
    止める。`window` が許可集合の外（封印・隔離）の partition に及ぶ要求も、足を読む前に
    `HoldoutAccessViolation` で止める。読みの制限の内側で読めないときは `MinuteBarsUnavailable`。
    """

    def minute_bars(
        self, variant: Variant, bounds: Interval, window: Interval
    ) -> MinuteBars | MinuteBarsUnavailable: ...
