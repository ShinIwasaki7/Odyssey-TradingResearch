"""1つの実験を記録票の保存 → run → 評価 → 事後検査の順に進める（D07 §19.4・§19.6・§21）。

**記録票の保存が成功するまで run を始めない**（事前固定の構造的な保証。D07 §19.4）。処理の
順は D07 §19.4 の状態×出来事表の行の順である。

1. **検査済み**: 記録票（事前検査 P1・P2・P6 の結果を含む）は合成が組み立て済み。事前検査が
   全件合格なら、記録票を保存する**前に**既存の run 成果物を確かめる（D07 §19.6 の手順1〜3。
   読むだけで何も書かない）。再利用できない衝突なら、記録票も結末記録も書かずに拒否する
   （`RUN_ARTIFACT_CONFLICT`）。
2. **保存を試みる**: 記録票を保存する。同じ版で内容違いなら結末記録を書かずに拒否する
   （`MANIFEST_CONFLICT`。検査 P3 の不合格）。事前検査が合格でなければ、結末記録
   `REJECTED_BY_POLICY` を書いて終わる（run しない）。
3. **記録済み → 実行済み**: run する（または既存の成果物を再利用する）。
4. **実行済み → 評価済み**: 評価する（または既存の評価を再利用する）。
5. **評価済み**: 事後検査 P4・P5 を行い、結末記録 `COMPLETED` か `FAILED_POST_RUN_CHECK` を
   書く。

**探索の実験の準備**（D09 §3・§10.2・§10.5・§10.7。実装 PR 2）: 合成が組み立てた探索の実験の
1回分の入力を `PreparedSearch`（`prepared_search`）で受ける。`RunExperiment` は、記録票を保存する
前に、記録票が予測ダイジェストを持つ**すべての単位**（コンパイルが通った全試行の選定区間と検証区間の
単位。選ばれるかどうかによらない）の予測 `RunId` について既存の成果物を確かめる
（`check_search_artifacts`。読むだけ。D09 §10.5 の注記・§10.7 の「検査済み」の行）。

**探索の実験の実行**（D09 §4.1・§10.7 の表・§10.12。実装 PR 4。`execute_search`）: 記録票の保存
（同じ版の再実行の退避を含む）→ 試行台帳の開始の行（採番と成果物からの逆照合 L11）→ 束縛の記録 →
組ごとに計算の段（`search_stages`）と判定（候補の組は、標準の組が「満たす」か、比較の基準の実験の
ときだけ。D68 §3.1）→ 集約表 → 結末記録 → 台帳の結末の行、の順に進める。
**台帳に開始の行を書くまで、どの run も始めない**。台帳が読めない・追記が断られた・照合が合わない
ときは `TrialLedgerStop` を送出する（表に無い失敗。終了コード 1）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum

from odyssey_fx.backtest.domain.policies import RunConfig
from odyssey_fx.backtest.trace.manifest import RunManifest
from odyssey_fx.backtest.trace.result import BacktestResult
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId, RunId
from odyssey_fx.common.refs import CodeDigest, ConfigDigest, ContentDigest, EnvDigest, LockDigest
from odyssey_fx.evaluation.application.baseline_comparison import (
    BaselineSource,
    baseline_report,
    path_profile,
    unavailable_report,
)
from odyssey_fx.evaluation.application.evaluate_run import (
    EvaluateRun,
    EvaluationReport,
)
from odyssey_fx.evaluation.application.loss_side import loss_side_evidence, path_summary_v5
from odyssey_fx.evaluation.application.manifest import RunEvaluationId
from odyssey_fx.evaluation.application.ports import (
    BacktestRunner,
    ExperimentStore,
    ManifestReadFailure,
    ManifestSaveResult,
    ResultRepository,
    TrialLedgerAppendRefused,
    TrialLedgerContents,
    TrialLedgerReadFailure,
)
from odyssey_fx.evaluation.application.prepared_search import PreparedSearch
from odyssey_fx.evaluation.application.search_execution import (
    ExecutedPath,
    VariantRun,
    variant_run,
)
from odyssey_fx.evaluation.application.search_stages import VariantStages
from odyssey_fx.evaluation.application.unit_runs import (
    ExistingRun,
    RunEvaluations,
    SpreadTableUse,
    UnitResult,
    run_matches,
)
from odyssey_fx.evaluation.domain.baseline_comparison import baseline_comparison_digest
from odyssey_fx.evaluation.domain.experiment import (
    BaselineComparisonDigest,
    ExperimentManifest,
    ExperimentOutcome,
    ExperimentStatus,
    RegimeDigest,
    SpreadTableMark,
    TradeDiagnosticsDigest,
)
from odyssey_fx.evaluation.domain.path import (
    PathSummary,
)
from odyssey_fx.evaluation.domain.research_policy import (
    PolicyCheck,
    PolicyCheckResult,
    all_passed,
    check_evaluation_rule,
    check_preregistration,
    failed_checks,
)
from odyssey_fx.evaluation.domain.search import (
    TRIAL_LEDGER_SCHEMA_VERSION,
    ChangeKind,
    ComparisonBasis,
    EvaluationStandardV5,
    LedgerResults,
    Lineage,
    LineageSource,
    LossSideEvidence,
    SearchOutcome,
    SearchPlan,
    TrialLedgerBinding,
    TrialLedgerEntry,
    TrialLedgerEntryV6,
    TrialLedgerEvent,
    TrialLedgerLine,
    TrialPhase,
    ValidationRuleV5,
    VariantLedgerResult,
    VariantOutcome,
    binding_mismatch,
    build_search_outcome,
    build_variant_outcome,
    candidate_is_needed,
    finished_entry,
    has_finished_line,
    last_digest,
    ledger_kind,
    ledger_kind_of_names,
    lineage_of,
    next_execution,
    started_line_of,
    unmatched_binding,
)
from odyssey_fx.evaluation.domain.splits import SplitSpec
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.evaluation.domain.variant import VARIANTS, Paired, Variant
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.strategy.compiler.compiled import CompiledStrategy

__all__ = [
    "ExperimentRefusal",
    "LineageRequest",
    "PreparedExperiment",
    "RefusalKind",
    "RunExperiment",
    "TrialLedgerStop",
]


@dataclass(frozen=True, slots=True)
class PreparedExperiment:
    """合成が組み立てた1回分の入力（D07 §3 の v2.0 の表）。

    `expected_run_id` と環境の群は**この実行**のもの。`RunExperiment` は結末記録へ写し、既存の
    成果物の確認（D07 §19.6）に使う。記録票の環境の群とは別の値でありうる（D07 §19.2）。
    """

    manifest: ExperimentManifest
    run_config: RunConfig
    compiled: CompiledStrategy
    calendar: TradingCalendar
    expected_run_id: RunId
    code_digest: CodeDigest
    lock_digest: LockDigest
    env_digest: EnvDigest
    git_commit: str
    git_dirty: bool

    def __post_init__(self) -> None:
        for label, expected in (
            ("manifest", ExperimentManifest),
            ("run_config", RunConfig),
            ("compiled", CompiledStrategy),
            ("calendar", TradingCalendar),
            ("expected_run_id", RunId),
            ("code_digest", CodeDigest),
            ("lock_digest", LockDigest),
            ("env_digest", EnvDigest),
        ):
            if not isinstance(getattr(self, label), expected):
                raise KernelValueError(f"PreparedExperiment.{label} must be a {expected.__name__}")
        if not isinstance(self.git_commit, str) or not isinstance(self.git_dirty, bool):
            raise KernelValueError("PreparedExperiment.git_commit/git_dirty must be str/bool")
        if self.manifest.is_search:
            raise KernelValueError(
                "a search experiment is prepared as a PreparedSearch, not a PreparedExperiment"
                " (D09 §3)"
            )

    @property
    def expected_config_digest(self) -> ConfigDigest:
        """記録票の予測 `ConfigDigest`（単一実行の記録票は必ず持つ。D07 §19.2）。"""
        expected = self.manifest.expected_config_digest
        if expected is None:  # pragma: no cover - 記録票の構築時に検査済み
            raise KernelValueError("a single-run manifest carries its expected config digest")
        return expected


class RefusalKind(Enum):
    """結末記録を書かずに拒否する2つの経路（D07 §19.4・§19.6）。"""

    #: 記録票が同じ版で内容違い（検査 P3 の不合格）。
    MANIFEST_CONFLICT = "MANIFEST_CONFLICT"
    #: `runs/<expected_run_id>/` があり、再利用できない（D07 §19.6 の手順3・5）。
    RUN_ARTIFACT_CONFLICT = "RUN_ARTIFACT_CONFLICT"
    #: 同じ版の最終検証の申請が状態 B・C（D09 仮置き R2-29 の (1)・R4b-9。合成が確かめる）。
    FINAL_VALIDATION_PENDING = "FINAL_VALIDATION_PENDING"


@dataclass(frozen=True, slots=True)
class ExperimentRefusal:
    """拒否の結果（D07 §19.4）。コマンドはこれを終了コード 5 に写す（D07 §21.3）。"""

    kind: RefusalKind
    experiment_id: ExperimentId
    detail: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, RefusalKind):
            raise KernelValueError("ExperimentRefusal.kind must be a RefusalKind")
        if not isinstance(self.experiment_id, ExperimentId):
            raise KernelValueError("ExperimentRefusal.experiment_id must be an ExperimentId")
        if not isinstance(self.detail, str) or not self.detail:
            raise KernelValueError("ExperimentRefusal.detail must be a non-empty str")


class TrialLedgerStop(Exception):
    """試行台帳が読めない・追記が断られた・照合が合わないので、探索の実行を止めたこと。

    D07 §21.3 の表に無い失敗（終了コード 1）。開始の行の前なら run は1つも始まっておらず、
    結末の行の前なら結末記録まで書いた終端した実行である（D09 §10.12.4 の a〜c・e）。どちらも
    台帳の行を後から足す経路は作らない。
    """


@dataclass(frozen=True, slots=True)
class LineageRequest:
    """実験設定の系譜（D13 §7.1）。台帳の開始の行の系譜は、これと台帳から組み立てる。"""

    derived_from: LineageSource | None
    change_kinds: tuple[ChangeKind, ...]
    note_digest: ContentDigest | None

    def __post_init__(self) -> None:
        if self.derived_from is not None and not isinstance(self.derived_from, LineageSource):
            raise KernelValueError("LineageRequest.derived_from must be a LineageSource or None")
        if not isinstance(self.change_kinds, tuple) or not all(
            isinstance(item, ChangeKind) for item in self.change_kinds
        ):
            raise KernelValueError("LineageRequest.change_kinds must be a tuple of ChangeKind")
        if self.note_digest is not None and not isinstance(self.note_digest, ContentDigest):
            raise KernelValueError("LineageRequest.note_digest must be a ContentDigest or None")


class RunExperiment:
    """`execute(prepared) -> ExperimentOutcome | ExperimentRefusal`（D07 §3・§19.4）。

    **具体クラス**である（`EvaluateRun` と同じ扱い。差し替える側が居ない）。
    """

    __slots__ = ("_repository", "_runner", "_runs", "_store")

    def __init__(
        self,
        *,
        store: ExperimentStore,
        repository: ResultRepository,
        evaluator: EvaluateRun,
        runner: BacktestRunner | None = None,
    ) -> None:
        """`runner` は単一実行の実験だけが使う（探索の実験は、段の部品が自分の runner を持つ）。"""
        if not isinstance(evaluator, EvaluateRun):
            raise KernelValueError("RunExperiment requires an EvaluateRun")
        self._store = store
        self._runner = runner
        self._repository = repository
        self._runs = RunEvaluations(repository=repository, evaluator=evaluator)

    def execute(self, prepared: PreparedExperiment) -> ExperimentOutcome | ExperimentRefusal:
        """1つの実験を進める（D07 §19.4 の状態×出来事表）。"""
        if not isinstance(prepared, PreparedExperiment):
            raise KernelValueError("RunExperiment.execute requires a PreparedExperiment")
        if self._runner is None:
            raise KernelValueError("RunExperiment.execute requires a BacktestRunner")
        manifest = prepared.manifest
        pre_passed = all_passed(manifest.pre_run_checks)

        # 検査済み: 事前検査が全件合格なら、保存の前に既存の run 成果物を確かめる（読むだけ）。
        reuse: ExistingRun | None = None
        if pre_passed:
            checked = self._check_existing(prepared)
            if isinstance(checked, ExperimentRefusal):
                return checked
            reuse = checked

        # 保存を試みる。
        saved = self._store.save_manifest(manifest)
        if saved is ManifestSaveResult.CONFLICT:
            return ExperimentRefusal(
                kind=RefusalKind.MANIFEST_CONFLICT,
                experiment_id=manifest.experiment_id,
                detail=(
                    f"the experiment {manifest.experiment_name} v{manifest.experiment_version}"
                    " already has a manifest with different content (or an unreadable one);"
                    " it was not overwritten and nothing ran. Raise `version` to record a new"
                    " version (preregistration_unchanged, D07 §19.4・§20.3)"
                ),
            )
        if not isinstance(saved, ManifestSaveResult):
            raise KernelValueError("ExperimentStore.save_manifest must return a ManifestSaveResult")
        preregistration = check_preregistration(
            manifest.experiment_id.hex,
            None if saved is ManifestSaveResult.CREATED else manifest.experiment_id.hex,
        )
        if not pre_passed:
            outcome = self._outcome(
                prepared,
                status=ExperimentStatus.REJECTED_BY_POLICY,
                checks=(preregistration,),
                failed=manifest.pre_run_checks,
            )
            self._store.write_outcome(outcome)
            return outcome

        # 記録済み → 実行済み。
        if reuse is not None:
            result = reuse.result
            read: RunManifest | ManifestReadFailure = reuse.manifest
        else:
            result = self._runner.run(prepared.run_config, prepared.compiled)
            if not isinstance(result, BacktestResult):
                raise KernelValueError("BacktestRunner.run must return a BacktestResult")
            # 書いた run manifest は 1 回だけ読み、評価（C11）と検査 P4 に渡す（D65 §3.2 の 7）。
            read = self._repository.read_manifest(result.run_id)

        # 実行済み → 評価済み。
        if reuse is not None and reuse.evaluation is not None:
            stored = reuse.evaluation
            evaluation_id: RunEvaluationId = stored.run_evaluation_id
            evaluation_status = stored.status
            result_digest = stored.result_digest
            evaluated_version = stored.metric_set_version
        else:
            report = self._evaluate(prepared, result, read)
            evaluation_id = report.manifest.run_evaluation_id
            evaluation_status = report.status
            result_digest = report.manifest.result_digest
            evaluated_version = report.manifest.metric_set_version

        # 評価済み: 事後検査 P4・P5。
        post = (
            run_matches(prepared.expected_config_digest, prepared.expected_run_id, result, read),
            check_evaluation_rule(manifest.metric_set_version, evaluated_version),
        )
        checks = (preregistration, *post)
        status = (
            ExperimentStatus.COMPLETED
            if all_passed(post)
            else ExperimentStatus.FAILED_POST_RUN_CHECK
        )
        outcome = self._outcome(
            prepared,
            status=status,
            checks=checks,
            failed=checks,
            run=(result, reuse is not None),
            evaluation=(evaluation_id.digest, evaluation_status, result_digest),
        )
        self._store.write_outcome(outcome)
        return outcome

    # --- 探索の実験（D09 §4.1・§10.7・§10.12。実装 PR 4）-------------------------

    def execute_search(
        self,
        prepared: PreparedSearch,
        *,
        basis: Paired[ComparisonBasis] | None,
        execution_nonce: str,
        out_base: str,
        running: str,
        stages: VariantStages[UnitResult, TradeDiagnosticsDigest, ExecutedPath],
        lineage: LineageRequest | None = None,
        baseline: BaselineSource | None = None,
    ) -> ExperimentOutcome | ExperimentRefusal:
        """探索の実験の1回の実行を進める（D09 §10.7 の状態×出来事表。2026-10-21 改訂）。

        - `basis`: この実行の組ごとの比較の前提（合成が組み立てる。事前検査が全件合格なら必ず
          渡す。仮置き 27）。
        - `execution_nonce`: 実行ごとの乱数の文字列（`app` が作る。D09 §10.12.1 の W3）。
        - `out_base` / `running`: 成果物の基点と、実行中の実験の版のディレクトリの基点からの
          パス（成果物からの逆照合 L11 と数え直し待ちの判定に使う。D09 §10.12.2）。
        - `stages`: 1 つの組の計算の段を進める口（1 つのプロセスで順番に進めるか、段ごとに 2 つの
          子へ分ける。`search_stages`。結果は同じ）。
        - `lineage`: 実験設定の系譜（書かなければ `None`。D13 §7.1）。
        - `baseline`: 基準との比べに使う基準の実験を探す口（D45 §5.2・§7.1。合成が渡す）。`None`
          なら基準との比べの成果物を書かない（基準の実験そのもの。結末記録の形を変えない）。

        標準の組の全部の段を進めて判定し、必要なときだけ（`candidate_is_needed`）、候補の組も同じ手順で
        進めて判定する。その後に、基準との比べ → 組の判定 → 集約表 → 結末記録 → 台帳の結末の行の順に
        書く（D68 第3.1節）。候補の組を計算しなかったことは、結末記録と台帳の空の欄だけに残す。

        台帳が読めない・追記が断られた・照合が合わないときは `TrialLedgerStop`（終了コード 1）。
        """
        if not isinstance(prepared, PreparedSearch):
            raise KernelValueError("execute_search requires a PreparedSearch")
        manifest = prepared.manifest
        pre_passed = all_passed(manifest.pre_run_checks)

        # 検査済み: 事前検査が全件合格なら、保存の前に全単位の既存の run 成果物を確かめる。
        if pre_passed:
            refusal = self.check_search_artifacts(prepared)
            if refusal is not None:
                return refusal

        # 保存を試みる（同じ版の再実行の退避と「退避中」の印の回復は保存が行う。D09 §11.3）。
        saved = self._store.save_manifest(manifest)
        if saved is ManifestSaveResult.CONFLICT:
            return ExperimentRefusal(
                kind=RefusalKind.MANIFEST_CONFLICT,
                experiment_id=manifest.experiment_id,
                detail=(
                    f"the experiment {manifest.experiment_name} v{manifest.experiment_version}"
                    " already has a manifest with different content (or an unreadable one);"
                    " it was not overwritten and nothing ran. Raise `version` to record a new"
                    " version (preregistration_unchanged, D07 §19.4・§20.3)"
                ),
            )
        if not isinstance(saved, ManifestSaveResult):
            raise KernelValueError("ExperimentStore.save_manifest must return a ManifestSaveResult")
        preregistration = check_preregistration(
            manifest.experiment_id.hex,
            None if saved is ManifestSaveResult.CREATED else manifest.experiment_id.hex,
        )
        if not pre_passed:
            # 台帳には何も書かない（run をせず、どの区間も見ていない。D09 §10.10）。
            outcome = self._search_outcome(
                prepared,
                status=ExperimentStatus.REJECTED_BY_POLICY,
                preregistration=preregistration,
                failed=failed_checks(manifest.pre_run_checks),
                search=None,
            )
            self._store.write_outcome(outcome)
            return outcome
        if not isinstance(basis, Paired):
            raise KernelValueError("a search that passed the pre-run checks needs its basis")

        started, binding = self._start_ledger(
            prepared, basis, execution_nonce, out_base, running, lineage
        )
        standard = manifest.evaluation_standard
        if standard is None:  # pragma: no cover - 探索の記録票は評価基準を持つ
            raise KernelValueError("a search manifest carries its evaluation standard")

        # 組の判定は、その組の段が終わった所で決まる（ほかの組の結果は使わない。D68 第3.1節の 3）。
        runs: dict[Variant, VariantRun] = {}
        summaries: dict[Variant, PathSummary] = {}
        judged: dict[Variant, VariantOutcome] = {}
        for variant in VARIANTS:
            if variant is Variant.CANDIDATE and not candidate_is_needed(
                ledger_kind(started), judged[Variant.STANDARD].verdict
            ):
                break
            run = variant_run(stages.run(prepared, variant))
            if isinstance(standard, EvaluationStandardV5) and run.regimes is None:
                # 局面の無い結末記録を書かないように、ここで止める（合否には使わないので、通すと
                # 記録が欠けたことに気づけない）。
                raise KernelValueError(
                    f"the {variant.value} variant run carries no regime digest of its own"
                    " (D24 §5.2, D26 §3.8 の 4)"
                )
            summary, evidence = self._judged_path(prepared, run)
            runs[variant] = run
            summaries[variant] = summary
            judged[variant] = build_variant_outcome(
                standard, variant, run.folds.evidence, summary, evidence
            )
        # 基準との比べは、計算した組の経路が終端した後、結末記録より前に書く（D45 §7.1・§14）。
        # 判定の関数には渡さない（決定 D45-8）。比べを作れなくても判定と結末記録は変わらない
        # （仮置き 15 の決定）。
        comparisons: tuple[BaselineComparisonDigest, ...] = ()
        if baseline is not None:
            comparisons = tuple(
                self._write_baseline_comparison(
                    prepared, variant, run, summaries[variant], baseline
                )
                for variant, run in runs.items()
            )
        search = build_search_outcome(
            judged[Variant.STANDARD], judged.get(Variant.CANDIDATE), binding.execution
        )
        failed = failed_checks([check for run in runs.values() for check in run.checks])
        status = ExperimentStatus.FAILED_POST_RUN_CHECK if failed else ExperimentStatus.COMPLETED

        # 終端の書き込み: (1) 集約表（組ごと）→ (2) 結末記録 → (3) 台帳の結末の行（D09 §10.7）。
        # 指標は選定・判定に使った値をそのまま渡す（読み出しは `read_evaluation_metrics` だけ。
        # D07 v2.11 §3、D09 §17.7.4 の4）。
        for variant, run in runs.items():
            folds = run.folds
            self._store.write_aggregate_tables(
                manifest, variant, folds.selections, folds.records, folds.metrics
            )
        outcome = self._search_outcome(
            prepared,
            status=status,
            preregistration=preregistration,
            failed=failed,
            search=search,
            regimes=tuple(item for run in runs.values() if (item := run.regimes) is not None),
            trade_diagnostics=tuple(run.trade_diagnostics for run in runs.values()),
            baseline_comparison=comparisons,
            spread_table=_search_spread_mark(
                [use for run in runs.values() for use in run.folds.spreads]
            ),
        )
        self._store.write_outcome(outcome)
        self._finish_ledger(
            started,
            binding,
            outcome,
            {
                variant: ExperimentStatus.FAILED_POST_RUN_CHECK
                if failed_checks(run.checks)
                else ExperimentStatus.COMPLETED
                for variant, run in runs.items()
            },
        )
        return outcome

    def _write_baseline_comparison(
        self,
        prepared: PreparedSearch,
        variant: Variant,
        run: VariantRun,
        summary: PathSummary,
        baseline: BaselineSource,
    ) -> BaselineComparisonDigest:
        """組の基準との比べの成果物を書き、そのダイジェストを返す（D45 §5.3・§7.1、実装 A-3）。

        カードの側の材料（経路の区間の run の資産と取引）が読めない・比べを組み立てられないときは
        「出せない（理由）」の成果物を書く（判定と結末記録は変わらない。仮置き 15 の決定）。基準の
        側の「無い・作っている途中・作れない・読めない」は口が返す。
        `summary` は判定に渡した経路の要約（版 5 以上は取引の集合の要約を持つ）。
        """
        try:
            card = path_profile(
                variant=variant,
                summary=summary,
                ends={end.key.segment_index: end for end in run.path.ends},
                selections=run.folds.selections,
                metrics=run.folds.metrics,
                repository=self._repository,
                calendar=prepared.calendar,
            )
        except KernelValueError as exc:
            report = unavailable_report(
                variant, baseline.key, f"このカードの経路の記録を読めない（{exc}）"
            )
        else:
            try:
                report = baseline_report(variant, card, baseline.lookup(variant))
            except KernelValueError as exc:
                report = unavailable_report(
                    variant, baseline.key, f"基準との比べを組み立てられない（{exc}）"
                )
        self._store.write_baseline_comparison(report)
        return BaselineComparisonDigest(variant=variant, digest=baseline_comparison_digest(report))

    def _judged_path(
        self, prepared: PreparedSearch, run: VariantRun
    ) -> tuple[PathSummary, LossSideEvidence | None]:
        """判定に渡す経路の要約と、版 5 以上の判定の追加の入力（D24 §3.3・§4。実装 PR 4-2）。

        版 4 以下を指す実験は経路の要約をそのまま渡し、追加の入力を作らない（結末記録の形を
        変えない）。版 5 以上は経路の取引の集合の要約を足し（`PathSummaryV5`）、近傍の表・日次の
        収益率を保存済みの run の判断履歴から組み立てる（`application.loss_side`。局面は読まない）。
        """
        manifest = prepared.manifest
        standard = manifest.evaluation_standard
        plan = manifest.search_plan
        if standard is None or not isinstance(standard.validation, ValidationRuleV5):
            return run.path.summary, None
        if not isinstance(plan, SearchPlan):  # pragma: no cover - 探索の記録票は計画を持つ
            raise KernelValueError("a search manifest carries its search plan")
        ends = {end.key.segment_index: end for end in run.path.ends}
        summary = path_summary_v5(run.path.summary, self._repository, ends)
        train_runs = {
            (record.unit.fold_index, record.unit.trial_index): record.run_id
            for record in run.folds.records
            if record.unit.phase is TrialPhase.TRAIN
        }
        evidence = loss_side_evidence(
            plan=plan,
            folds=run.folds.evidence,
            train_runs=train_runs,
            summary=summary,
            ends=ends,
            repository=self._repository,
            calendar=prepared.calendar,
        )
        return summary, evidence

    def _read_ledger(self, purpose: str) -> TrialLedgerContents:
        contents = self._store.read_trial_ledger()
        if isinstance(contents, TrialLedgerReadFailure):
            line = "" if contents.line_number is None else f" at line {contents.line_number}"
            raise TrialLedgerStop(
                f"the trial ledger cannot be read ({contents.kind.value}{line}: {contents.detail});"
                f" {purpose} (D09 §10.12.2・§10.12.4)"
            )
        if not isinstance(contents, TrialLedgerContents):
            raise KernelValueError("ExperimentStore.read_trial_ledger returned an unexpected value")
        return contents

    def _append(self, line: TrialLedgerLine, purpose: str) -> None:
        appended = self._store.append_trial_ledger(line)
        if isinstance(appended, TrialLedgerAppendRefused):
            raise TrialLedgerStop(
                f"the trial ledger refused the line ({appended.kind.value}: {appended.detail});"
                f" {purpose} (D09 §10.12.1・§10.12.4)"
            )
        if appended != line:
            raise KernelValueError("ExperimentStore.append_trial_ledger returned another line")

    def _start_ledger(
        self,
        prepared: PreparedSearch,
        basis: Paired[ComparisonBasis],
        execution_nonce: str,
        out_base: str,
        running: str,
        lineage: LineageRequest | None,
    ) -> tuple[TrialLedgerEntry, TrialLedgerBinding]:
        """台帳に開始の行を足し、束縛の記録を書く（D09 §10.12.3 の1・2）。どの run よりも前。"""
        manifest = prepared.manifest
        stopped = "nothing ran (no run started; the manifest is kept)"
        contents = self._read_ledger(stopped)
        bindings = tuple(
            (path, record.detail if isinstance(record, TrialLedgerReadFailure) else record)
            for path, record in self._store.read_ledger_bindings(out_base)
        )
        pending = unmatched_binding(contents.lines, bindings, running)
        if pending is not None:
            path, reason = pending
            raise TrialLedgerStop(
                f"the trial ledger cannot be read (UNMATCHED_BINDING: {path}: {reason}). That"
                " experiment version waits to be counted again; re-run it with the same version"
                f" first; {stopped} (D09 §10.12.2 の L11・数え直し待ち。Q38・Q39)"
            )
        split = manifest.split
        standard = manifest.evaluation_standard
        if not isinstance(split, SplitSpec) or standard is None:  # pragma: no cover
            raise KernelValueError("a search manifest carries its split and evaluation standard")
        written: Lineage | None = None
        if lineage is not None:
            built = lineage_of(
                contents.lines, lineage.derived_from, lineage.change_kinds, lineage.note_digest
            )
            if isinstance(built, str):
                raise TrialLedgerStop(f"{built}; {stopped}")
            written = built
        entry = TrialLedgerEntryV6(
            schema_version=TRIAL_LEDGER_SCHEMA_VERSION,
            event=TrialLedgerEvent.STARTED,
            experiment_id=manifest.experiment_id,
            execution=next_execution(contents.lines, manifest.experiment_id),
            execution_nonce=execution_nonce,
            experiment_name=manifest.experiment_name,
            experiment_version=manifest.experiment_version,
            strategy_id=manifest.strategy_ref.strategy_id,
            basis=basis,
            trial_count=len(manifest.trials),
            search_plan_digest=digest(manifest.search_plan),
            validation_intervals=tuple(fold.validation for fold in split.folds),
            final_holdout=manifest.final_holdout,
            purpose=standard.purpose,
            lineage=written,
            status=None,
            verdict=None,
            frequency_class=None,
            results=None,
            kind=ledger_kind_of_names(manifest.experiment_name, manifest.strategy_ref.strategy_id),
            screening_result=None,
            screening_artifact_digest=None,
        )
        line = TrialLedgerLine.of(entry, last_digest(contents.lines))
        self._append(line, stopped)
        binding = TrialLedgerBinding(
            schema_version=1,
            experiment_id=manifest.experiment_id,
            execution=entry.execution,
            started_line_digest=line.digest,
        )
        self._store.write_ledger_binding(binding)
        return entry, binding

    def _finish_ledger(
        self,
        started: TrialLedgerEntry,
        binding: TrialLedgerBinding,
        outcome: ExperimentOutcome,
        statuses: Mapping[Variant, ExperimentStatus],
    ) -> None:
        """結末の行を足す（D09 §10.12.3 の3）。照合が合わなければ書かずに止める。

        最上位は実験の状態と組の判定、組ごとの状態・判定・頻度区分・2 軸・保留の印は `results`
        （実装 PR の仮置き 55）。
        """
        search = outcome.search
        if search is None:  # pragma: no cover - 探索が終端した実行は判定を持つ
            raise KernelValueError("a finished search carries its SearchOutcome")
        stopped = (
            "the outcome is written but the ledger has no FINISHED line for this execution;"
            " it is never added later (re-run the same version to record a new execution)"
        )
        contents = self._read_ledger(stopped)
        mismatch = binding_mismatch(contents.lines, binding)
        if mismatch is not None:
            raise TrialLedgerStop(f"{mismatch}; {stopped} (D09 §10.12.3 の3)")
        if has_finished_line(contents.lines, binding.experiment_id, binding.execution):
            raise TrialLedgerStop(
                f"the ledger already has a FINISHED line of ({binding.experiment_id},"
                f" {binding.execution}); {stopped} (D09 §10.12.3 の3)"
            )
        opening = started_line_of(contents.lines, binding.experiment_id, binding.execution)
        if opening is None or opening.entry != started:  # pragma: no cover - 上の照合で済み
            raise TrialLedgerStop(f"the STARTED line changed; {stopped}")
        results = LedgerResults(
            split=search.combined.split,
            hold=search.combined.hold,
            variants=search.variants.map(
                lambda variant, item: VariantLedgerResult(
                    status=statuses[variant],
                    verdict=item.verdict,
                    frequency_class=None if item.frequency is None else item.frequency.class_name,
                    profitability=item.profitability,
                    evidence=item.evidence,
                    hold=item.hold,
                )
            ),
        )
        entry = finished_entry(
            started, status=outcome.status, verdict=search.verdict, results=results
        )
        self._append(TrialLedgerLine.of(entry, last_digest(contents.lines)), stopped)

    @staticmethod
    def _search_outcome(
        prepared: PreparedSearch,
        *,
        status: ExperimentStatus,
        preregistration: PolicyCheckResult,
        failed: tuple[PolicyCheck, ...],
        search: SearchOutcome | None,
        regimes: tuple[RegimeDigest, ...] = (),
        trade_diagnostics: tuple[TradeDiagnosticsDigest, ...] = (),
        baseline_comparison: tuple[BaselineComparisonDigest, ...] = (),
        spread_table: SpreadTableMark | None = None,
    ) -> ExperimentOutcome:
        """探索の実験の結末記録（D09 §10.6 の表）。単数の run・評価の項目は `None`。

        `regimes` は組ごとの局面の成果物のダイジェスト（版 5 以上を指す実験だけ。D24 §9.3）、
        `trade_diagnostics` は組ごとの取引の診断の成果物のダイジェスト（D44 §6.1。棄却した実験は
        空）。
        """
        return ExperimentOutcome(
            experiment_id=prepared.manifest.experiment_id,
            status=status,
            expected_run_id=None,
            code_digest=prepared.code_digest,
            lock_digest=prepared.lock_digest,
            env_digest=prepared.env_digest,
            git_commit=prepared.git_commit,
            git_dirty=prepared.git_dirty,
            run_id=None,
            run_status=None,
            run_reused=None,
            run_evaluation_id=None,
            evaluation_status=None,
            result_digest=None,
            outcome_checks=(preregistration,),
            failed_checks=() if status is ExperimentStatus.COMPLETED else failed,
            search=search,
            regimes=regimes,
            trade_diagnostics=trade_diagnostics,
            baseline_comparison=baseline_comparison,
            spread_table=spread_table,
        )

    # --- 既存の成果物（D07 §19.6）---------------------------------------------

    def _check_existing(
        self, prepared: PreparedExperiment
    ) -> ExistingRun | ExperimentRefusal | None:
        """手順1〜3・5: 既存の run（と評価）の成果物を確かめる。何も書かない。

        無ければ `None`（run する）。一致すれば再利用の内容。読めない・一致しなければ拒否。
        """
        checked = self._runs.existing(
            prepared.expected_run_id,
            prepared.expected_config_digest,
            prepared.manifest.metric_set_version,
            prepared.calendar,
        )
        if isinstance(checked, str):
            return self._conflict(prepared, checked)
        return checked

    def check_search_artifacts(self, prepared: PreparedSearch) -> ExperimentRefusal | None:
        """探索の実験の全単位について既存の run 成果物を確かめる（D09 §10.5 の注記・§10.7）。

        対象は記録票が予測ダイジェストを持つすべての単位（コンパイルが通った全試行の選定区間と、
        選ばれるかどうかが決まっていない検証区間も含む）。各単位の予測 `RunId` に D07 §19.6 の
        手順1〜3 を当て、成果物が「無い」か「ある・再利用できる」なら `None`、再利用できない単位が
        1つでもあれば実験全体を拒否する（`RUN_ARTIFACT_CONFLICT`）。**何も書かない**。同じ `RunId`
        を持つ単位（D09 §6.2）は1回だけ確かめる。再利用できる成果物は実行時に読み出す（D09 §10.5）。
        """
        if not isinstance(prepared, PreparedSearch):
            raise KernelValueError("check_search_artifacts requires a PreparedSearch")
        version = prepared.manifest.metric_set_version
        seen: set[RunId] = set()
        for trial in prepared.trials:
            for unit, expected_digest in trial.plan.expected_config_digests:
                run_id = trial.expected_run_id(unit)
                if run_id in seen:
                    continue
                seen.add(run_id)
                checked = self._runs.existing(
                    run_id, expected_digest, version, prepared.calendar, read_metrics=True
                )
                if isinstance(checked, str):
                    return ExperimentRefusal(
                        kind=RefusalKind.RUN_ARTIFACT_CONFLICT,
                        experiment_id=prepared.manifest.experiment_id,
                        detail=(
                            f"runs/{run_id}/ (the unit fold {unit.fold_index}"
                            f" {unit.phase.value} trial {unit.trial_index}) already exists and"
                            f" cannot be reused: {checked}. Nothing was written (no manifest,"
                            " no outcome). Replace the run with `odyssey-fx run --replace`, or"
                            " move the evaluation directory away (D07 §19.6, D09 §10.5)"
                        ),
                    )
                del checked  # 確かめるだけ。読んだ物は大きいので、次の単位まで持ち越さない。
        return None

    @staticmethod
    def _conflict(prepared: PreparedExperiment, reason: str) -> ExperimentRefusal:
        return ExperimentRefusal(
            kind=RefusalKind.RUN_ARTIFACT_CONFLICT,
            experiment_id=prepared.manifest.experiment_id,
            detail=(
                f"runs/{prepared.expected_run_id}/ already exists and cannot be reused: {reason}."
                " Nothing was written (no manifest, no outcome). Replace the run with"
                " `odyssey-fx run --replace`, or move the evaluation directory away"
                " (D07 §19.6)"
            ),
        )

    # --- 評価と結末記録 ---------------------------------------------------------

    def _evaluate(
        self,
        prepared: PreparedExperiment,
        result: BacktestResult,
        read: RunManifest | ManifestReadFailure,
    ) -> EvaluationReport:
        report = self._runs.evaluator.evaluate(
            result,
            read,
            self._repository,
            prepared.manifest.metric_set_version,
            prepared.calendar,
        )
        self._repository.write_evaluation(report, report.rows)
        return report

    @staticmethod
    def _outcome(
        prepared: PreparedExperiment,
        *,
        status: ExperimentStatus,
        checks: tuple[PolicyCheckResult, ...],
        failed: tuple[PolicyCheckResult, ...],
        run: tuple[BacktestResult, bool] | None = None,
        evaluation: tuple[ContentDigest, EvaluationStatus, ContentDigest] | None = None,
    ) -> ExperimentOutcome:
        result, reused = (None, None) if run is None else run
        evaluation_id, evaluation_status, result_digest = (
            (None, None, None) if evaluation is None else evaluation
        )
        return ExperimentOutcome(
            experiment_id=prepared.manifest.experiment_id,
            status=status,
            expected_run_id=prepared.expected_run_id,
            code_digest=prepared.code_digest,
            lock_digest=prepared.lock_digest,
            env_digest=prepared.env_digest,
            git_commit=prepared.git_commit,
            git_dirty=prepared.git_dirty,
            run_id=None if result is None else result.run_id,
            run_status=None if result is None else result.status,
            run_reused=reused,
            run_evaluation_id=evaluation_id,
            evaluation_status=evaluation_status,
            result_digest=result_digest,
            outcome_checks=checks,
            failed_checks=() if status is ExperimentStatus.COMPLETED else failed_checks(failed),
            spread_table=_single_spread_mark(prepared, result),
        )


def _search_spread_mark(uses: Sequence[SpreadTableUse]) -> SpreadTableMark | None:
    """探索の実験の版の結末記録の仮定付きの印（D50 第14.4節。2 回目の答え 2 = A）。

    版の単位の run（試行 × fold × 区間。経路の区間の run は含めない）の、表で幅を付けた約定の
    件数の合計（PR 4 の仮置き 15。確認ページ 3 回目で確定）。件数は単位ごとに足すので、同じ run を
    共有する単位の分も 1 つずつ数える。表を使った run が無ければ `None`（固定の幅の版の結末記録は
    変えない）。材料は 1 本終わるたびに持ち回った値で、ファイルは読まない（D65 §3.2 の 6）。
    """
    versions = {use.version_id for use in uses}
    if not versions:
        return None
    if len(versions) != 1:
        raise KernelValueError(
            f"the unit runs of one version used {len(versions)} spread table versions; one"
            " experiment configuration names one table (D50 §6.1)"
        )
    (version_id,) = versions
    return SpreadTableMark(version_id=version_id, fill_count=sum(use.fill_count for use in uses))


def _single_spread_mark(
    prepared: PreparedExperiment, result: BacktestResult | None
) -> SpreadTableMark | None:
    """単一実行の結末記録の仮定付きの印（D50 第14.4節。2 回目の答え 2 = A）。

    表を使った run（件数を持つ run）だけが持つ。表の版は run の設定（`ConfigDigest` に束縛された
    設定）から読む。固定の幅の run・run していない実験は `None`（結末記録の形を変えない）。
    """
    ref = prepared.run_config.spread_table_ref
    if result is None or result.spread_table_fill_count is None or ref is None:
        return None
    return SpreadTableMark(version_id=ref.version_id, fill_count=result.spread_table_fill_count)
