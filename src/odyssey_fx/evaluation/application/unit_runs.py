"""run 1 本の、既存の成果物の確認・評価・事後検査の材料（実行と再現の両方が使う）。

単一実行の実験（`run_experiment`）、探索の実行（`search_execution`）、再現（`reproduction`）が同じ物を
使う。読み書きはポートだけを通す（D01 §2.2）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from odyssey_fx.backtest.domain.policies import RunConfig
from odyssey_fx.backtest.trace.manifest import RunManifest
from odyssey_fx.backtest.trace.result import BacktestResult
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.refs import ConfigDigest, ContentDigest
from odyssey_fx.evaluation.application.evaluate_run import EvaluateRun
from odyssey_fx.evaluation.application.manifest import RunEvaluationId, run_evaluation_id
from odyssey_fx.evaluation.application.ports import (
    EvaluationReadFailure,
    ManifestReadFailure,
    ResultReadFailure,
    ResultRepository,
    StoredEvaluation,
)
from odyssey_fx.evaluation.application.prepared_search import PreparedSearch
from odyssey_fx.evaluation.domain.metrics import MetricRecord
from odyssey_fx.evaluation.domain.research_policy import PolicyCheckResult, check_run_matches
from odyssey_fx.evaluation.domain.search import (
    TrainUnitEvaluation,
    TrialRunRecord,
    ValidationUnitEvaluation,
)
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.marketdata.domain.calendar import TradingCalendar

__all__ = [
    "EvaluatedRun",
    "ExistingRun",
    "RunEvaluations",
    "SpreadTableUse",
    "UnitResult",
    "run_matches",
    "spread_table_use",
]


@dataclass(frozen=True, slots=True)
class ExistingRun:
    """記録票の保存の前に確かめた、既存の成果物の再利用（D07 §19.6 の手順2）。"""

    result: BacktestResult
    #: 一致を確かめるために読んだ run manifest（評価と検査 P4 に渡し、読み直さない）。
    manifest: RunManifest
    evaluation: StoredEvaluation | None
    #: 再利用する評価の指標（探索の単位だけが読む。D07 v2.11 §19.6、D09 §17.7.4 の2）。
    #: 単一実行の経路と、評価が無い（これから評価する）ときは `None`。
    metrics: tuple[MetricRecord, ...] | None = None


@dataclass(frozen=True, slots=True)
class SpreadTableUse:
    """run 1 本が幅の表で幅を付けた約定の件数と、表の版（結末記録の印の材料。D65 §3.2 の 6）。

    件数は run の結果、表の版は run に渡した設定から取る（書いたファイルが読めなくても残る）。
    """

    fill_count: int
    version_id: str


@dataclass(frozen=True, slots=True)
class UnitResult:
    """単位1つの実行の結果（試行記録・選定と判定に渡す評価の指標・幅の表の件数）。"""

    record: TrialRunRecord
    metrics: tuple[MetricRecord, ...]
    #: 幅の表を使った run だけが持つ（固定の幅の run は `None`）。
    spread: SpreadTableUse | None

    @property
    def training(self) -> TrainUnitEvaluation:
        """選定の関数の入力（選定区間の単位。D09 §7.2）。"""
        return TrainUnitEvaluation(**self._fields())  # type: ignore[arg-type]

    @property
    def validation(self) -> ValidationUnitEvaluation:
        """判定の関数の入力（検証区間の単位。D09 §7.3）。"""
        return ValidationUnitEvaluation(**self._fields())  # type: ignore[arg-type]

    def _fields(self) -> dict[str, object]:
        """試行記録と評価の指標から、選定・判定の関数の入力の項目を作る（D09 §7.2〜§7.4）。

        事後検査の真偽値は試行記録の P4・P5 の記録から導く（失敗した検査の詳細は試行記録に残る。
        D09 §10.8・§17.7.3 の3）。評価が `COMPLETED` でない単位は指標の行を持たない（D07 §10.1）。
        """
        record = self.record
        completed = record.evaluation_status is EvaluationStatus.COMPLETED
        return {
            "fold_index": record.unit.fold_index,
            "trial_index": record.unit.trial_index,
            "status": record.status,
            "run_status": record.run_status,
            "run_evaluation_id": record.run_evaluation_id,
            "evaluation_status": record.evaluation_status,
            "post_run_checks_passed": record.post_run_checks_passed,
            "metrics": self.metrics if completed else (),
        }


@dataclass(frozen=True, slots=True)
class EvaluatedRun:
    """1つの run の評価（同じ実行の中で同じ `RunId` を持つ単位が使い回す）。"""

    run_evaluation_id: RunEvaluationId
    status: EvaluationStatus
    result_digest: ContentDigest
    metric_set_version: int
    metrics: tuple[MetricRecord, ...]


@dataclass(slots=True)
class RunEvaluations:
    """run の既存の成果物の確認と評価。同じ `RunId` の評価は 1 回だけ行い、使い回す（D09 §6.2）。"""

    repository: ResultRepository
    evaluator: EvaluateRun
    _evaluated: dict[RunId, EvaluatedRun] = field(default_factory=dict, init=False, repr=False)

    def existing(
        self,
        run_id: RunId,
        expected_digest: ConfigDigest,
        metric_set_version: int,
        calendar: TradingCalendar,
        *,
        read_metrics: bool = False,
    ) -> ExistingRun | str | None:
        """D07 §19.6 の手順1〜3・5 を1つの予測 `RunId` に当てる（読むだけ）。

        無ければ `None`、再利用できれば再利用の内容、できなければ理由の文字列。
        `read_metrics` なら（探索の単位。D09 §10.5）、再利用する評価の指標の表も
        `read_evaluation_metrics` で読み、読めなければ再利用できない理由にする（再評価で補わない。
        D07 v2.11 §19.6、D09 §17.7.4 の2・3）。
        """
        if not self.repository.run_exists(run_id):
            return None
        manifest = self.repository.read_manifest(run_id)
        if isinstance(manifest, ManifestReadFailure):
            return f"its run manifest cannot be read: {manifest.detail}"
        if not isinstance(manifest, RunManifest):
            raise KernelValueError("ResultRepository.read_manifest returned an unexpected value")
        if manifest.run_id != run_id or manifest.config_digest != expected_digest:
            return (
                "its run manifest records the run"
                f" {manifest.run_id} with the config digest {manifest.config_digest.digest.hex},"
                f" not the expected {run_id} / {expected_digest.digest.hex}"
            )
        result = self.repository.read_result(run_id)
        if isinstance(result, ResultReadFailure):
            return f"its result cannot be read: {result.detail}"
        if not isinstance(result, BacktestResult):
            raise KernelValueError("ResultRepository.read_result returned an unexpected value")
        evaluation_id = run_evaluation_id(
            run_id,
            metric_set_version,
            self.evaluator.code_digest,
            (calendar.id, calendar.version),
        )
        stored = self.repository.read_evaluation(run_id, evaluation_id)
        if isinstance(stored, EvaluationReadFailure):
            return f"its evaluation {evaluation_id} exists but cannot be read: {stored.detail}"
        if stored is not None and (
            stored.run_id != run_id
            or stored.run_evaluation_id != evaluation_id
            or stored.metric_set_version != metric_set_version
        ):
            return (
                f"its evaluation directory {evaluation_id} holds the evaluation"
                f" {stored.run_evaluation_id} of the run {stored.run_id}"
            )
        metrics: tuple[MetricRecord, ...] | None = None
        if read_metrics and stored is not None:
            read = self.repository.read_evaluation_metrics(run_id, evaluation_id)
            if isinstance(read, EvaluationReadFailure):
                return (
                    f"the metrics of its evaluation {evaluation_id} cannot be read: {read.detail}"
                )
            if not isinstance(read, tuple) or not all(
                isinstance(item, MetricRecord) for item in read
            ):
                raise KernelValueError(
                    "ResultRepository.read_evaluation_metrics returned an unexpected value"
                )
            metrics = read
        return ExistingRun(result=result, manifest=manifest, evaluation=stored, metrics=metrics)

    def evaluate(
        self,
        prepared: PreparedSearch,
        result: BacktestResult,
        read: RunManifest | ManifestReadFailure,
        reuse: ExistingRun | None,
    ) -> EvaluatedRun:
        """評価する（D07 §19.6 の手順2: 保存済みの評価があれば書かずに使い回す）。

        保存済みの評価を使い回すときは、選定と判定に要る指標の値を保存済みの `METRICS` 表から
        読む（D07 v2.11 §19.6、D09 §17.7.4 の2）。**評価をやり直さない**。指標は単位を始めた
        ときの確認（`existing`）で読んである。同じ実行の中で同じ `RunId` を持つ単位
        （D09 §6.2）は、最初の単位の評価を使う。
        """
        stored = None if reuse is None else reuse.evaluation
        cached = self._evaluated.get(result.run_id)
        if cached is not None:
            if stored is not None and (
                stored.run_evaluation_id != cached.run_evaluation_id
                or stored.result_digest != cached.result_digest
            ):
                raise KernelValueError(
                    f"the stored evaluation {stored.run_evaluation_id} of runs/{result.run_id}/"
                    " is not the evaluation an earlier unit of this execution used (D09 §6.2)"
                )
            return cached
        if stored is not None:
            metrics = None if reuse is None else reuse.metrics
            if metrics is None:
                raise KernelValueError(
                    f"the metrics of the stored evaluation {stored.run_evaluation_id} were not"
                    " read before reusing it (D07 §19.6, D09 §17.7.4)"
                )
            evaluated = EvaluatedRun(
                run_evaluation_id=stored.run_evaluation_id,
                status=stored.status,
                result_digest=stored.result_digest,
                metric_set_version=stored.metric_set_version,
                metrics=metrics,
            )
        else:
            report = self.evaluator.evaluate(
                result,
                read,
                self.repository,
                prepared.manifest.metric_set_version,
                prepared.calendar,
            )
            self.repository.write_evaluation(report, report.rows)
            evaluated = EvaluatedRun(
                run_evaluation_id=report.manifest.run_evaluation_id,
                status=report.status,
                result_digest=report.manifest.result_digest,
                metric_set_version=report.manifest.metric_set_version,
                metrics=report.metrics,
            )
        self._evaluated[result.run_id] = evaluated
        return evaluated


def run_matches(
    expected_digest: ConfigDigest,
    expected_run_id: RunId,
    result: BacktestResult,
    read: RunManifest | ManifestReadFailure,
) -> PolicyCheckResult:
    """P4: run manifest の `ConfigDigest` と実際の `run_id` が予測どおりか（読めなければ不合格）。

    `read` は、評価に渡したのと同じ読み取りの結果である（読み直さない。D65 §3.2 の 7）。
    """
    return check_run_matches(
        expected_config_digest_hex=expected_digest.digest.hex,
        expected_run_id_hex=expected_run_id.hex,
        observed_config_digest_hex=(
            read.config_digest.digest.hex if isinstance(read, RunManifest) else None
        ),
        observed_run_id_hex=result.run_id.hex,
        manifest_detail=None if isinstance(read, RunManifest) else read.detail,
    )


def spread_table_use(result: BacktestResult, config: RunConfig) -> SpreadTableUse | None:
    """幅の表を使った run（件数を持つ run）の、結末記録の印の材料。固定の幅の run は `None`。"""
    count, ref = result.spread_table_fill_count, config.spread_table_ref
    return None if count is None or ref is None else SpreadTableUse(count, ref.version_id)
