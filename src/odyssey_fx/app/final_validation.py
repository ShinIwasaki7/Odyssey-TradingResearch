"""最終検証のコマンドの結線（`odyssey-fx experiment final-validate`。D09 v0.5 §9.10。R4）。

関所の最終評価の許可（ADR-0036 第3項。品質確認の許可とは別の型・別の手順）の 5 段（D09 §9.10.2）を
この順で fail-closed に行う。**段 1 と段 2 では何も書かない**（`.git` の中の取得を除く。例外は
状態 D の台帳の書き足し。D09 §9.10.6）。

1. **申請の検査**: origin の既定ブランチの名前を尋ねて取得し、申請の状態（D09 §9.10.6）と申請の
   資格（判定・試行台帳・審査・固定・順番。D09 §9.10.10）を確かめる。資格 6（研究の外の相場の
   申告）は人間の決定 150「申告を無くす」（ADR-0045）で外した（申告の撤去の PR 4b）。申告の
   ファイルを読まず、台帳に `DECLARED_USED` の行を書かない。許可の記録・最終検証の記録・台帳の項目
   `declaration_sha256` は形を変えずに空の文字列にする。決定 150 の前に書かれた `DECLARED_USED`
   の行は、読むときに従来どおり扱う（状態 G と順番の「終わった」。PR 4b の仮置き）。
2. **許可の前の検査**: 再計算とウォームアップ（`FinalRunner.prepare`。段 2 (f)）→ 窓と消費の
   対象の導出（(b)）→ origin の検査（(a)）→ 出力先（(c)）→ 実行前のデータ能力検査のうち戦略に
   よらない部分（(e)）→ run の予測（`FinalRunner.plan`。(g)）→ 検査 P2F の (1)・(3)（(h)）。
   消費の対象が `SEALED` であること（(d)）は許可の発行（段 3）で関所が確かめる。
3. **許可の発行**: 許可の識別子（128 ビットの乱数）とロック `final/<execution>/final.lock`。
4. **消費**: 消費の行（版 1。D09 §9.10.4）を追記して 1 つの commit にし、origin の既定ブランチへ
   push する。拒否されたら commit を取り消し、追記したファイルを戻す（仮置き R2-2）。成功したら
   許可の記録 `permit.json`。
5. **公開と評価**: 検査 P2F の (2) と許可集合の照合 → 両組の run と評価（`FinalRunner.run`）→
   P4F・P5 → 判定（要決定 R2-7 (a)）→ 最終検証の記録 → 台帳の行 → ロックの削除。

**消費の後のやり直し（`--resume`）**（要決定 R2-8 (b)、仮置き R2-21〜R2-27。2026-10-30 に決定。
要決定 R4b-A (a) により R4b で実装）: 状態 C の申請を、同じ許可の識別子でだけ段 5 からやり直す。
許可の記録と origin の消費の行・段 2 を読み直した窓と予測が一致し（R2-22）、結果を見ていないこと
（R2-23）、回数の上限 2 回（R2-25）を確かめ、前の試みの途中の成果物を開かずに `attempts/<n>/`
へ退けて（R2-24）、消費の行を増やさずに段 5 を行う。外れれば何も書かずに終了コード 8
`RESUME_NOT_ALLOWED`。

**最終検証の run（段 2 (f)(g) と段 5 の run・評価）の本番の実装**は `app.final_run`（R4b。D09
§9.10.14）。受入テストは人工の `FinalRunner` も渡せる。順 6 では実データの最終検証を行わない
（研究候補 0 件。D15 §0.1.2 の §3）。

**出力は件数・時刻・識別子・終了コード・理由の識別子・判定の値だけ**。価格と指標の値は画面に
出さない（指標は最終検証の記録とレポートに出す。D09 §9.10.7、D15 §9）。
"""

from __future__ import annotations

import hashlib
import json
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, Final, Protocol

# 現在時刻と乱数の識別子の補助は `app/_clock.py` に寄せた（D35 の PR 3-2）。元の名前を別名で残す。
from odyssey_fx.app._clock import new_id as _new_id
from odyssey_fx.app._clock import now_utc as _now
from odyssey_fx.app.candidate_fix_records import (
    FixRecordStop,
    reservations_at_origin,
    valid_fix_at_origin,
)
from odyssey_fx.app.config.forward_validation import (
    CANDIDATE_FIXES_DIRECTORY,
    load_registered_forward_validation_rules,
)
from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.research_policy import (
    load_research_policy_registry,
    research_policy_registry_path,
)
from odyssey_fx.app.exit_codes import EXIT_FAILED, EXIT_OK, EXIT_READ_ERROR, EXIT_REFUSED
from odyssey_fx.app.final_validation_records import (
    ATTEMPTS_DIRECTORY,
    ATTEMPTS_FILE,
    FINAL_EVALUATION_FILE,
    FINAL_LEDGER_PATH,
    FINAL_LOCK_FILE,
    PERMIT_FILE,
    RECORD_SCHEMA_VERSION_V4,
    RECORD_SCHEMA_VERSION_V5,
    REPORT_FILE,
    FinalLedger,
    FinalLedgerError,
    append_attempt,
    append_ledger_row,
    candidate_payload,
    create_lock,
    final_directory,
    parse_final_ledger,
    read_attempts,
    read_final_ledger,
    record_schema_version,
    write_json_once,
)
from odyssey_fx.app.holdout_access_log import ACCESS_LOG_FILE, MANIFEST_FILE, GitHoldoutAccessLog
from odyssey_fx.app.sealed_intake import parse_consumption_bytes
from odyssey_fx.backtest.trace.recorder import plain_decimal
from odyssey_fx.common.canonical import encode
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.adapters.fs_store import (
    TRIAL_LEDGER_PATH,
    parse_trial_ledger_bytes,
    read_experiment_manifest,
    read_experiment_outcome,
    read_ledger_binding,
)
from odyssey_fx.evaluation.adapters.review_store import (
    ReviewLedgerReadFailure,
    parse_review_ledger_bytes,
    review_line_bytes,
)
from odyssey_fx.evaluation.application.holdout_gate import (
    consumption_rows_present,
    final_partitions_match_permit,
    issue_final_evaluation_permit,
)
from odyssey_fx.evaluation.application.ports import (
    HoldoutAccessLogStop,
    PushOutcomeUnknown,
    TrialLedgerReadFailure,
)
from odyssey_fx.evaluation.domain.adoption_review import AdoptionReviewLine, ReviewResult
from odyssey_fx.evaluation.domain.candidate_fixation import ResolvedFix
from odyssey_fx.evaluation.domain.experiment import ExperimentStatus
from odyssey_fx.evaluation.domain.final_validation import (
    WINDOW_START,
    ApplicationState,
    CandidateKey,
    FinalEvaluationPermit,
    FinalLedgerResult,
    FinalReason,
    FinalRunSummary,
    FinalVariantOutcome,
    FinalWindow,
    IntervalFloorResult,
    PredictedRun,
    SealedPartitionFact,
    WindowRefusal,
    combine_final,
    derive_application_state,
    derive_final_window,
    judge_final_variant,
)
from odyssey_fx.evaluation.domain.forward_validation import FORWARD_VALIDATION_ID
from odyssey_fx.evaluation.domain.research_policy import current_standard_version
from odyssey_fx.evaluation.domain.search import (
    CombinedVerdict,
    ConditionResult,
    EvaluationStandard,
    FrequencyClass,
    ProfitFactorResult,
    SearchVerdict,
    StandardPurpose,
    TrialLedgerEvent,
    ValidationRuleV5,
    VariantOutcome,
    finished_line_of,
    frequency_class_of,
    started_line_of,
)
from odyssey_fx.evaluation.domain.splits import FinalHoldoutSpec
from odyssey_fx.evaluation.domain.variant import VARIANTS, Paired, RunVariants, Variant
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore, manifest_from_bytes
from odyssey_fx.marketdata.domain.access import OANDA_SEALED_CLASSES, HoldoutState
from odyssey_fx.marketdata.domain.consumption_log import (
    AccessLogEntryKind,
    AccessLogReadFailure,
    ConsumptionKind,
    ConsumptionReason,
    ConsumptionRow,
    ParsedAccessLog,
)
from odyssey_fx.marketdata.domain.integrity import CheckKind
from odyssey_fx.marketdata.domain.snapshot import PartitionId, SnapshotManifest

__all__ = [
    "ADOPTION_REVIEWS_PATH",
    "EXIT_FAILED",
    "EXIT_FAILED_AFTER_CONSUMPTION",
    "EXIT_GATE_REFUSED",
    "EXIT_OK",
    "EXIT_READ_ERROR",
    "EXIT_REFUSED",
    "CandidateFacts",
    "CandidateSource",
    "ExperimentCandidates",
    "FinalMode",
    "FinalRunOutput",
    "FinalRunPlan",
    "FinalRunPreparation",
    "FinalRunner",
    "FinalValidationOutcome",
    "FinalValidationRequest",
    "approved_manifests_at_origin",
    "derive_window",
    "final_validate",
    "review_lines_at_origin",
    "sealed_facts_at_origin",
]

# 終了コード `EXIT_OK`（0）・`EXIT_FAILED`（1）・`EXIT_READ_ERROR`（2）・`EXIT_REFUSED`（7 =
# 申請の拒否。D09 §9.10.7。仮置き R2-4）は `app/exit_codes.py` の定義を import する
# （D35 の PR 3-1）。
#: 関所の拒否。
EXIT_GATE_REFUSED: Final = 8
#: 消費の後の失敗。
EXIT_FAILED_AFTER_CONSUMPTION: Final = 9

#: 採用審査の台帳（D16 v0.2 §10.1。R3 が読込を実装するまでの最小の読み方。仮置き R2-7）。
ADOPTION_REVIEWS_PATH: Final = Path("research") / "adoption_reviews.jsonl"
#: 許可の記録・最終検証の記録・台帳の項目 `declaration_sha256` の値（申告を読まないので空。
#: 決定 150、ADR-0045。項目は消さずに行の形を保つ。申告の撤去の PR 4b の仮置き）。
_NO_DECLARATION_SHA256: Final = ""
#: 封印の snapshot の時刻の規則の表の承認済みの一覧（D03 §15.9 の 2・§16.2）。
SEALED_APPROVED_TABLES: Final = Path("docs/design/time_rules/approved_time_rule_tables_sealed.yaml")

_GATE_REASONS: Final = frozenset(
    {
        FinalReason.CONSUMED_WITHOUT_RECORD,
        FinalReason.RESUME_NOT_ALLOWED,
        FinalReason.ORIGIN_NOT_CONFIRMED,
        FinalReason.CONSUMPTION_LOG_BROKEN,
        FinalReason.NOT_SEALED,
        FinalReason.STATE_DIFFERS_ACROSS_SNAPSHOTS,
        FinalReason.PUSH_REJECTED,
    }
)
_AFTER_CONSUMPTION_REASONS: Final = frozenset(
    {
        FinalReason.RECORD_NOT_ON_ORIGIN,
        FinalReason.PERMIT_RECORD_FAILED,
        FinalReason.FINAL_RUN_FAILED,
        FinalReason.P4F_NOT_PASSED,
        FinalReason.P5_NOT_PASSED,
        FinalReason.CLOSED_AS_FAILED,
    }
)


def exit_code_of(reason: FinalReason) -> int:
    """理由の識別子から終了コード（D09 §9.10.7 の表）。"""
    if reason in _GATE_REASONS:
        return EXIT_GATE_REFUSED
    if reason in _AFTER_CONSUMPTION_REASONS:
        return EXIT_FAILED_AFTER_CONSUMPTION
    return EXIT_REFUSED


class FinalMode(Enum):
    """起動の形（D09 §9.10.7。仮置き R2-4）。"""

    APPLY = "apply"
    DRY_RUN = "dry_run"
    RESUME = "resume"
    CLOSE_FAILED = "close_failed"
    WITHDRAW = "withdraw"


@dataclass(frozen=True, slots=True)
class FinalValidationRequest:
    """コマンドの引数（D09 §9.10.7）。"""

    experiment_dir: Path
    execution: int
    repo_root: Path
    snapshots_root: Path
    out_root: Path
    by: str
    mode: FinalMode = FinalMode.APPLY


@dataclass(slots=True)
class FinalValidationOutcome:
    """コマンドの結果（CLI が表示する行と終了コード）。"""

    exit_code: int
    reason: FinalReason | None
    detail: str
    lines: list[str] = field(default_factory=list)
    state: ApplicationState | None = None
    permit_id: str | None = None
    commit: str | None = None
    verdict: CombinedVerdict | None = None


class _Stop(Exception):
    """手順を止める（終了コード・理由・人間が読む説明）。"""

    def __init__(self, exit_code: int, reason: FinalReason | None, detail: str) -> None:
        super().__init__(detail)
        self.exit_code = exit_code
        self.reason = reason
        self.detail = detail


def _refuse(refusal: WindowRefusal) -> _Stop:
    return _Stop(exit_code_of(refusal.reason), refusal.reason, refusal.detail)


def _reason(reason: FinalReason, detail: str) -> _Stop:
    return _Stop(exit_code_of(reason), reason, detail)


# --- 候補の事実（記録票・結末記録・束縛の記録・登録簿）--------------------------------------


@dataclass(frozen=True, slots=True)
class CandidateFacts:
    """申請の資格の検査に使う候補の事実（研究履歴の成果物から。価格・指標の値を含まない）。"""

    key: CandidateKey
    completed: bool
    verdicts: RunVariants[SearchVerdict] | None
    combined: SearchVerdict | None
    policy_id: str
    policy_version: int
    current_policy_version: int | None
    purpose: StandardPurpose
    final_holdout: FinalHoldoutSpec | None
    symbols: frozenset[str]
    started_line_digest: str | None
    standard: EvaluationStandard
    requirements: Paired[FrequencyClass | None]
    final_trials: Paired[int | None]
    metric_set_version: int
    record_snapshots: Paired[str]
    manifest_sha256: str
    outcome_sha256: str
    #: 記録票の換算の snapshot（組ごと。決済通貨が口座通貨と違う候補だけ。D07 §19.2 の
    #: `conversion_snapshot_id`、人間の決定 (23) (a)）。円の候補は `None`。
    conversion_snapshots: Paired[str] | None = None
    #: 換算の脚の通貨ペアのうち執行の通貨ペアでないもの（記録票の換算の snapshot の許可 partition
    #: の銘柄。円以外の決済通貨の候補の USDJPY。D06 v1.20 案 §19.14）。円の候補は空。
    conversion_symbols: frozenset[str] = frozenset()


class CandidateSource(Protocol):
    """候補の事実を読む口（本番は `ExperimentCandidates`）。読めなければ `ConfigError`。"""

    def read(self, experiment_dir: Path, execution: int) -> CandidateFacts: ...


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


class ExperimentCandidates:
    """実験の版のディレクトリの記録票・結末記録・束縛の記録と、研究ポリシーの登録簿から読む。"""

    def __init__(self, repo_root: Path) -> None:
        self._root = Path(repo_root)

    def read(self, experiment_dir: Path, execution: int) -> CandidateFacts:
        directory = Path(experiment_dir).absolute()
        if ".." in directory.parts:
            raise ConfigError(f"`--experiment-dir` に `..` を含めない: {experiment_dir}")
        parents = directory.parents
        if len(parents) < 4 or parents[1].name != "experiments" or parents[2].name != "runs":
            raise ConfigError(
                "`--experiment-dir` は runs/experiments/<名前>/v<版> の形のディレクトリを指す"
                f"（D07 §19.1）: {experiment_dir}"
            )
        try:
            manifest = read_experiment_manifest(directory)
            outcome = read_experiment_outcome(directory)
            binding = read_ledger_binding(directory)
        except KernelValueError as exc:
            raise ConfigError(f"記録票・結末記録・束縛の記録を読めない: {exc}") from exc
        if not manifest.is_search or manifest.evaluation_standard is None:
            raise ConfigError(f"{experiment_dir} は探索の実験の版のディレクトリではない")
        if outcome is not None and outcome.experiment_id != manifest.experiment_id:
            raise ConfigError(f"{experiment_dir} の結末記録は別の実験のもの")
        search = None if outcome is None else outcome.search
        recorded = None if search is None else search.ledger_execution
        if recorded is not None and recorded != execution:
            raise ConfigError(
                f"`--execution` {execution} は、この版のディレクトリの結末記録の実行番号"
                f" {recorded} と違う（前の実行の成果物は退避されている。D09 §11.3）"
            )
        standard = manifest.evaluation_standard
        registry = load_research_policy_registry(research_policy_registry_path(self._root))
        policy = manifest.research_policy_ref
        current = current_standard_version(registry, policy.policy_id)
        snapshots = manifest.snapshot_id
        allowed = manifest.allowed_partitions
        if not isinstance(snapshots, Paired) or not isinstance(allowed, Paired):
            raise ConfigError(f"{experiment_dir} の記録票は組ごとの snapshot を持たない")
        symbols = frozenset(
            key.split("/")[0].split("_")[0] for _, mapping in allowed.items() for key in mapping
        )
        conversion_ids = manifest.conversion_snapshot_id
        conversion_allowed = manifest.conversion_allowed_partitions
        if conversion_ids is not None and (
            not isinstance(conversion_ids, Paired) or not isinstance(conversion_allowed, Paired)
        ):
            raise ConfigError(f"{experiment_dir} の記録票は組ごとの換算の snapshot を持たない")
        conversion_symbols = (
            frozenset()
            if not isinstance(conversion_allowed, Paired)
            else frozenset(
                key.split("/")[0].split("_")[0]
                for _, mapping in conversion_allowed.items()
                for key in mapping
            )
            - symbols
        )

        def concluded(variant: Variant) -> VariantOutcome | None:
            return None if search is None else search.variants.of(variant)

        def requirement(variant: Variant) -> FrequencyClass | None:
            item = concluded(variant)
            if item is None or item.frequency is None:
                return None
            return frequency_class_of(item.frequency, standard.sufficiency)

        def final_trial(variant: Variant) -> int | None:
            item = concluded(variant)
            return None if item is None else item.selections[-1].selected_trial_index

        return CandidateFacts(
            key=CandidateKey(
                experiment_id=manifest.experiment_id.hex,
                execution=execution,
                experiment_name=manifest.experiment_name,
                experiment_version=manifest.experiment_version,
            ),
            completed=outcome is not None and outcome.status is ExperimentStatus.COMPLETED,
            verdicts=None if search is None else search.variants.map(lambda _, item: item.verdict),
            combined=None if search is None else search.combined.verdict,
            policy_id=policy.policy_id,
            policy_version=policy.version,
            current_policy_version=current,
            purpose=standard.purpose,
            final_holdout=manifest.final_holdout,
            symbols=symbols,
            started_line_digest=None if binding is None else binding.started_line_digest.hex,
            standard=standard,
            requirements=Paired.build(requirement),
            final_trials=Paired.build(final_trial),
            metric_set_version=manifest.metric_set_version,
            record_snapshots=Paired.build(lambda variant: str(snapshots.of(variant))),
            manifest_sha256=_sha256(directory / "experiment_manifest.json"),
            outcome_sha256=_sha256(directory / "experiment_outcome.json"),
            conversion_snapshots=None
            if not isinstance(conversion_ids, Paired)
            else conversion_ids.map(lambda _, value: str(value)),
            conversion_symbols=conversion_symbols,
        )


# --- 最終検証の run（段 2 (f)(g)・段 5）------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FinalRunPreparation:
    """段 2 (f) の再計算の結果と、ウォームアップの長さ（窓の採点の始まりに使う。仮置き R2-10）。

    `warmup_at` を渡すと、ウォームアップの長さを消費する範囲の始まりから数える（本番の run。R4b の
    仮置き: 戦略の窓が求める足がその始まりからそろうまでの長さ）。受け取るのは長さ 0 で導いた窓で、
    その並びが指す封印の snapshot のカレンダーで数える（要決定 R4b-B の (a)）。カレンダーを決められ
    なければ `WindowRefusal`。渡さなければ `warmup` を使う。
    """

    final_trials: Paired[int]
    warmup: timedelta
    warmup_at: Callable[[FinalWindow], timedelta | WindowRefusal] | None = None


@dataclass(frozen=True, slots=True)
class FinalRunPlan:
    """段 2 (g): 組ごとの予測と、run が読む許可集合（研究履歴の partition と並びの partition）。"""

    predicted: Paired[PredictedRun]
    research_partitions: Paired[tuple[tuple[str, PartitionId], ...]]
    allowed: Paired[frozenset[tuple[str, PartitionId]]]
    run_directories: tuple[Path, ...] = ()


@dataclass(frozen=True, slots=True)
class FinalRunOutput:
    """段 5 の組の run と評価の結果（識別子と要約。指標の値は記録にだけ書く）。"""

    run_id: str
    run_evaluation_id: str
    result_digest: str
    config_digest: str
    metric_set_version: int
    summary: FinalRunSummary
    #: 幅の表を使う run の、仮定付きの印の行（最終検証の記録と `report.md` に書く。両組で同じ。
    #: D50 第6.3.1節の B8）。
    spread_lines: tuple[str, ...] = ()


class FinalRunner(Protocol):
    """最終検証の run の口（段 2 (f)(g) と段 5）。失敗は例外（段 5 なら消費の後の失敗）。"""

    def prepare(
        self, facts: CandidateFacts, experiment_dir: Path
    ) -> FinalRunPreparation | WindowRefusal: ...

    def plan(
        self,
        facts: CandidateFacts,
        window: FinalWindow,
        preparation: FinalRunPreparation,
    ) -> FinalRunPlan | WindowRefusal: ...

    def run(
        self,
        facts: CandidateFacts,
        plan: FinalRunPlan,
        permit: FinalEvaluationPermit,
        variant: Variant,
    ) -> FinalRunOutput: ...


# --- origin の既定ブランチ上の記録 -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _OriginSnapshot:
    snapshot_id: str
    manifest: SnapshotManifest
    log: ParsedAccessLog | AccessLogReadFailure


def _origin_snapshots(log: GitHoldoutAccessLog) -> dict[str, _OriginSnapshot]:
    """origin の既定ブランチ上の確定済みの snapshot の manifest と消費の記録（価格を読まない）。"""
    prefix = log.snapshots_relative()
    found: dict[str, _OriginSnapshot] = {}
    for rel in log.list_at_origin(prefix):
        parts = rel[len(prefix) :].strip("/").split("/")
        if len(parts) != 2 or parts[1] != MANIFEST_FILE or parts[0].startswith("_"):
            continue
        snapshot_id = parts[0]
        data = log.read_at_origin(rel)
        try:
            manifest = manifest_from_bytes(data or b"", f"{rel} on origin")
        except (KernelValueError, ValueError, KeyError, TypeError) as exc:
            raise _reason(
                FinalReason.CONSUMPTION_LOG_BROKEN,
                f"{rel} on origin cannot be read ({type(exc).__name__}); the states cannot be"
                " derived",
            ) from exc
        if str(manifest.snapshot_id()) != snapshot_id:
            raise _reason(
                FinalReason.CONSUMPTION_LOG_BROKEN, f"{rel} on origin is not {snapshot_id}"
            )
        raw = log.read_at_origin(f"{prefix}/{snapshot_id}/{ACCESS_LOG_FILE}") or b""
        found[snapshot_id] = _OriginSnapshot(
            snapshot_id=snapshot_id,
            manifest=manifest,
            log=parse_consumption_bytes(raw, manifest),
        )
    return found


def _sealed_facts(
    snapshots: Mapping[str, _OriginSnapshot], resume_permit: str | None = None
) -> list[SealedPartitionFact]:
    """承認済みの OANDA MT5 の経路の snapshot の封印の partition と状態（D09 §9.10.3 の 1）。

    `resume_permit` はやり直し（`--resume`）の許可の識別子。その許可の消費の行だけがある
    partition は窓に含める（`SEALED` と読む。D09 §9.10.3 の 1 の 4、仮置き R2-22）。ほかの許可・
    版 0 の消費の行がある partition は `CONSUMED` のまま。

    換算用の読み取りの行（`CONVERSION_READ`）は状態に数えない（`SEALED` のまま。D06 v1.20 案
    §19.14）。やり直しでは、その許可の換算用の読み取りの行がある partition（組と partition の
    識別子で見る。重複して記録された他の snapshot の同じ partition も含む）は、ほかの許可で
    `CONSUMED` になっていても `SEALED` と読む（人間の決定 (24) (a)。ADR-0038 第8項の 1 の
    2026-11-03 の注記 (ii)）。
    """
    resumed_reads: set[tuple[Variant, str]] = set()
    if resume_permit is not None:
        for item in snapshots.values():
            mt5 = item.manifest.conversion.mt5
            if mt5 is None or isinstance(item.log, AccessLogReadFailure):
                continue
            resumed_reads.update(
                (Variant(mt5.time_rule_table.variant.value), row.partition)
                for row in item.log.rows
                if row.kind is ConsumptionKind.CONVERSION_READ and row.permit_id == resume_permit
            )
    out: list[SealedPartitionFact] = []
    for snapshot_id in sorted(snapshots):
        item = snapshots[snapshot_id]
        manifest = item.manifest
        mt5 = manifest.conversion.mt5
        if mt5 is None or not manifest.sealed_initial_states or manifest.approval is None:
            continue
        if isinstance(item.log, AccessLogReadFailure):
            raise _reason(
                FinalReason.CONSUMPTION_LOG_BROKEN,
                f"the consumption log of {snapshot_id} on origin is broken (line"
                f" {item.log.line_number}: {item.log.detail}. D09 §9.10.4)",
            )
        consumed = set(item.log.consumed())
        if resume_permit is not None:
            others = {
                line.partition
                for line in item.log.legacy
                if line.kind is AccessLogEntryKind.CONSUMED
            } | {
                row.partition
                for row in item.log.rows
                if row.consumes and row.permit_id != resume_permit
            }
            consumed = {name for name in consumed if name in others}
        variant = Variant(mt5.time_rule_table.variant.value)
        for initial in manifest.sealed_initial_states:
            record = manifest.partition_record(initial.partition_id)
            if record is None or initial.partition_id.access_class not in OANDA_SEALED_CLASSES:
                continue
            state = (
                HoldoutState.CONSUMED
                if initial.state is HoldoutState.CONSUMED or str(initial.partition_id) in consumed
                else HoldoutState.SEALED
            )
            if (variant, str(initial.partition_id)) in resumed_reads:
                state = HoldoutState.SEALED
            out.append(
                SealedPartitionFact(
                    snapshot_id=snapshot_id,
                    partition_id=initial.partition_id,
                    variant=variant,
                    digest=record.digest.hex,
                    approved_at=manifest.approval.approved_at,
                    state=state,
                )
            )
    return out


def _candidate_rows(
    snapshots: Mapping[str, _OriginSnapshot],
    key: CandidateKey,
    kind: ConsumptionKind = ConsumptionKind.CONSUMED,
) -> list[tuple[str, ConsumptionRow]]:
    """この候補の最終検証の消費の行（origin の既定ブランチ上）。

    `kind` は行の種別（既定は消費の行。換算用の読み取りの行は `CONVERSION_READ` で別に読む。
    D06 v1.20 案 §19.14）。
    """
    rows: list[tuple[str, ConsumptionRow]] = []
    for snapshot_id in sorted(snapshots):
        parsed = snapshots[snapshot_id].log
        if isinstance(parsed, AccessLogReadFailure):
            continue
        rows.extend(
            (snapshot_id, row)
            for row in parsed.rows
            if row.reason is ConsumptionReason.FINAL_EVALUATION
            and row.kind is kind
            and key.matches(row.candidate)
        )
    return rows


def _review_lines(log: GitHoldoutAccessLog) -> tuple[AdoptionReviewLine, ...]:
    """origin の既定ブランチ上の採用審査の台帳を、R3 の読込と同じ検査（行の鎖を含む）で読む。

    D16 v0.2 §10、D09 §9.10.15 の 3（仮置き R4b-10）。読めない（無い・構造の誤り・鎖の切れ目）は
    `ConfigError`（終了コード 2）。
    """
    data = log.read_at_origin(ADOPTION_REVIEWS_PATH.as_posix())
    if data is None:
        raise ConfigError(f"{ADOPTION_REVIEWS_PATH} is not on the default branch of origin")
    contents = parse_review_ledger_bytes(data)
    if isinstance(contents, ReviewLedgerReadFailure):
        where = "" if contents.line_number is None else f" (line {contents.line_number})"
        raise ConfigError(
            f"{ADOPTION_REVIEWS_PATH} on origin cannot be read: {contents.kind.value}{where}:"
            f" {contents.detail}"
        )
    return contents.lines


def review_lines_at_origin(log: GitHoldoutAccessLog) -> tuple[AdoptionReviewLine, ...]:
    """origin の既定ブランチ上の採用審査の台帳（R3 の読込と同じ検査。読めなければ `ConfigError`）。

    候補の固定の前の検査（D09 §9.11.10 の項目 1。順 11 の PR 4c）も同じ読み方で読む。
    """
    return _review_lines(log)


def _review_key(line: AdoptionReviewLine) -> tuple[str, int]:
    return line.entry.experiment_id.hex, line.entry.execution


def _review_fixed_trials(line: AdoptionReviewLine) -> Paired[int] | None:
    """審査の記録の組ごとの固定した試行（D16 §4.1。固定できなかった組があれば `None`）。"""
    fixed = line.entry.fixed_trials
    if fixed.standard is None or fixed.candidate is None:
        return None
    return Paired(standard=fixed.standard.trial_index, candidate=fixed.candidate.trial_index)


# --- 表示 --------------------------------------------------------------------------------------


def _covers(outer: Interval, inner: Interval) -> bool:
    """`outer` が `inner` を覆うか（半開区間）。"""
    return outer.start <= inner.start and inner.end <= outer.end


def _digest_of(items: Sequence[str]) -> str:
    return hashlib.sha256(encode(sorted(items))).hexdigest()


def _target_names(targets: Sequence[tuple[str, PartitionId]]) -> list[str]:
    return [f"{snapshot}:{partition}" for snapshot, partition in targets]


def _count_lines(window: FinalWindow) -> list[str]:
    counts: dict[str, int] = {}
    for _, partition_id in window.targets:
        name = partition_id.access_class.value
        counts[name] = counts.get(name, 0) + 1
    by_class = "、".join(f"{name} {count}" for name, count in sorted(counts.items()))
    return [
        f"消費する範囲: [{window.consumption.start}, {window.consumption.end})"
        f"（取引週 {window.weeks}）",
        f"採点の始まり: {window.scoring_start}",
        f"消費の対象の partition: {len(window.targets)}（{by_class}）",
        f"snapshot: {len(window.snapshot_ids)}",
        "読む partition（組ごと）: "
        + "、".join(f"{variant.value} {len(window.reads.of(variant))}" for variant in VARIANTS),
        *(
            ()
            if not window.conversion
            else (
                f"換算用の読み取りの対象の partition（消費しない）: {len(window.conversion)}"
                f"（snapshot {len(window.conversion_snapshot_ids)}）",
            )
        ),
    ]


# --- 台帳の行 ---------------------------------------------------------------------------------


def _ledger_values(
    *,
    result: FinalLedgerResult,
    candidate: CandidateKey,
    recorded_at: UtcTime,
    actor: str,
    reason: str = "",
    permit_id: str = "",
    t_fix: str = "",
    consumption: Interval | None = None,
    targets: Sequence[str] = (),
    commit: str = "",
    combined: str = "",
    prior: int = 0,
    record_sha256: str = "",
    declaration_sha256: str = "",
    resume_count: int = 0,
    resume_failures: Sequence[str] = (),
    conversion: Sequence[str] = (),
) -> dict[str, Any]:
    # 換算用の読み取りの対象がある行だけ、消費の対象と別の項目で数と一覧のダイジェストを持つ（台帳の
    # 書式の版 2。仮置き C1-17。円の候補の行は版 1 の形のまま）。
    extra: dict[str, Any] = (
        {}
        if not conversion
        else {
            "conversion_read_count": len(conversion),
            "conversion_reads_digest": _digest_of(conversion),
        }
    )
    return {
        **extra,
        "result": result.value,
        "candidate": candidate_payload(candidate),
        "permit_id": permit_id,
        "t_fix": t_fix,
        "consumption_start": "" if consumption is None else str(consumption.start),
        "consumption_end": "" if consumption is None else str(consumption.end),
        "partition_count": len(targets),
        "partitions_digest": _digest_of(targets) if targets else "",
        "consumption_commit": commit,
        "combined_verdict": combined,
        "resume_count": resume_count,
        "resume_failures": list(resume_failures),
        "prior_final_validations": prior,
        "reason": reason,
        "final_evaluation_sha256": record_sha256,
        "declaration_sha256": declaration_sha256,
        "recorded_at": str(recorded_at),
        "actor": actor,
    }


def _prior_validations(ledgers: Sequence[FinalLedger], key: CandidateKey) -> list[dict[str, str]]:
    """同じ `experiment_id` の前の最終検証（別の実行。表示だけ。仮置き R2-28）。"""
    seen: dict[str, dict[str, str]] = {}
    for ledger in ledgers:
        for row in ledger.of_experiment(key.experiment_id):
            if row.execution == key.execution or row.result not in (
                FinalLedgerResult.COMPLETED,
                FinalLedgerResult.FAILED_AFTER_CONSUMPTION,
            ):
                continue
            seen[row.permit_id] = {
                "execution": str(row.execution),
                "permit_id": row.permit_id,
                "result": row.result.value,
                "combined_verdict": str(row.payload["combined_verdict"]),
            }
    return [seen[name] for name in sorted(seen)]


# --- 手順 ------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Context:
    request: FinalValidationRequest
    log: GitHoldoutAccessLog
    facts: CandidateFacts
    worktree: FinalLedger
    origin: FinalLedger
    final_dir: Path
    now: Callable[[], UtcTime]
    new_id: Callable[[], str]
    lines: list[str]
    #: 許可の記録と最終検証の記録に写す値（審査・固定の記録のダイジェストと台帳の累計。
    #: D09 §9.10.5）。
    extras: dict[str, Any] = field(default_factory=dict)
    _snapshots: dict[str, _OriginSnapshot] | None = None

    @property
    def snapshots(self) -> dict[str, _OriginSnapshot]:
        """origin の既定ブランチ上の snapshot と消費の記録（要るときに 1 度だけ読む。R4b-11）。"""
        if self._snapshots is None:
            self._snapshots = _origin_snapshots(self.log)
        return self._snapshots

    def refresh(self) -> None:
        self._snapshots = None

    @property
    def key(self) -> CandidateKey:
        return self.facts.key

    def rows_of(self, key: CandidateKey) -> list[FinalLedgerResult]:
        rows = [*self.worktree.of(key), *self.origin.of(key)]
        return [row.result for row in rows]

    def declared_used(self, experiment_id: str) -> bool:
        return any(
            row.result is FinalLedgerResult.DECLARED_USED
            for ledger in (self.worktree, self.origin)
            for row in ledger.of_experiment(experiment_id)
        )

    def append(self, values: Mapping[str, Any]) -> None:
        try:
            append_ledger_row(self.request.repo_root, values)
        except FinalLedgerError as exc:
            raise _Stop(EXIT_FAILED, None, f"the final-validation ledger row: {exc}") from exc


def final_validate(
    request: FinalValidationRequest,
    *,
    candidates: CandidateSource | None = None,
    runner: FinalRunner | None = None,
    log: GitHoldoutAccessLog | None = None,
    now: Callable[[], UtcTime] = _now,
    new_id: Callable[[], str] = _new_id,
) -> FinalValidationOutcome:
    """最終検証の 5 段を行う（D09 §9.10.2）。結果の終了コードと表示の行を返す。"""
    lines: list[str] = []
    try:
        chosen = log or GitHoldoutAccessLog(request.repo_root, request.snapshots_root)
        return _final_validate(
            request,
            candidates=candidates or ExperimentCandidates(request.repo_root),
            runner=runner or _recorded_runner(request, chosen),
            log=chosen,
            now=now,
            new_id=new_id,
            lines=lines,
        )
    except _Stop as stop:
        return FinalValidationOutcome(
            exit_code=stop.exit_code, reason=stop.reason, detail=stop.detail, lines=lines
        )
    except HoldoutAccessLogStop as stop:
        return FinalValidationOutcome(
            exit_code=EXIT_GATE_REFUSED,
            reason=FinalReason.ORIGIN_NOT_CONFIRMED,
            detail=f"{stop.stage}: {stop.detail}",
            lines=lines,
        )
    except (ConfigError, KernelValueError) as exc:
        # 設定・記録の読込の誤り（承認済みの表の一覧・窓の設定など）。消費の前にだけ起きる。
        return FinalValidationOutcome(
            exit_code=EXIT_READ_ERROR, reason=None, detail=str(exc), lines=lines
        )


def _recorded_runner(request: FinalValidationRequest, log: GitHoldoutAccessLog) -> FinalRunner:
    """本番の最終検証の run（`app.final_run`。R4b。循環を避けて使う時点で読み込む）。"""
    from odyssey_fx.app.final_run import RecordedFinalRunner  # noqa: PLC0415

    return RecordedFinalRunner(
        repo_root=request.repo_root,
        snapshots_root=request.snapshots_root,
        out_root=request.out_root,
        log=log,
    )


def _final_validate(
    request: FinalValidationRequest,
    *,
    candidates: CandidateSource,
    runner: FinalRunner,
    log: GitHoldoutAccessLog,
    now: Callable[[], UtcTime],
    new_id: Callable[[], str],
    lines: list[str],
) -> FinalValidationOutcome:
    # --- 段 1: 申請の検査 -----------------------------------------------------------------
    try:
        branch, remote = log.fetch_origin()
    except HoldoutAccessLogStop as stop:
        raise _reason(FinalReason.ORIGIN_NOT_CONFIRMED, stop.detail) from stop
    lines.append(f"origin の既定ブランチ: {branch}（{remote[:12]}）")
    try:
        facts = candidates.read(request.experiment_dir, request.execution)
        worktree = read_final_ledger(request.repo_root)
        origin_data = log.read_at_origin(FINAL_LEDGER_PATH.as_posix())
        if origin_data is None:
            raise FinalLedgerError(f"{FINAL_LEDGER_PATH} is not on origin (D09 §9.10.5)")
        origin = parse_final_ledger(origin_data)
    except (ConfigError, FinalLedgerError) as exc:
        raise _Stop(EXIT_READ_ERROR, None, str(exc)) from exc
    lines.append(
        f"候補: {facts.key.experiment_name} v{facts.key.experiment_version}"
        f"（experiment_id {facts.key.experiment_id}、実行番号 {facts.key.execution}）"
    )
    ctx = _Context(
        request=request,
        log=log,
        facts=facts,
        worktree=worktree,
        origin=origin,
        final_dir=final_directory(request.experiment_dir, facts.key.execution),
        now=now,
        new_id=new_id,
        lines=lines,
    )
    state = _state(ctx)
    lines.append(f"申請の状態: {state.value}")
    outcome = _by_state(ctx, state, runner)
    if outcome is not None:
        outcome.state = state
        return outcome
    fixation = _eligibility(ctx)
    declaration_sha = _NO_DECLARATION_SHA256
    # --- 段 2: 許可の前の検査 --------------------------------------------------------------
    permit, plan = _before_permit(ctx, runner, fixation)
    lines.extend(_count_lines(permit.window))
    if request.mode is FinalMode.DRY_RUN:
        lines.append("乾式実行: 段 1・段 2 が通った。何も書いていない（ロックも作っていない）")
        return FinalValidationOutcome(EXIT_OK, None, "dry run passed", lines, state=state)
    # --- 段 3: 許可の発行（ロック）----------------------------------------------------------
    lock = ctx.final_dir / FINAL_LOCK_FILE
    try:
        create_lock(lock)
    except OSError as exc:
        raise _Stop(
            EXIT_FAILED, None, f"the lock {lock.name} cannot be created ({exc}); nothing consumed"
        ) from exc
    lines.append(f"許可の識別子: {permit.permit_id}")
    # --- 段 4: 消費 -------------------------------------------------------------------------
    commit = _consume(ctx, permit, lock)
    lines.append(f"消費の commit: {commit}（origin の {branch} へ push した）")
    prior = _prior_validations((ctx.worktree, ctx.origin), ctx.key)
    try:
        write_json_once(
            ctx.final_dir / PERMIT_FILE,
            _permit_payload(ctx, permit, fixation, commit, prior, declaration_sha),
        )
    except OSError as exc:
        lock.unlink(missing_ok=True)
        raise _reason(
            FinalReason.PERMIT_RECORD_FAILED,
            f"the permit copy cannot be written ({exc}); the partitions are CONSUMED and the"
            " application waits in state C (要決定 R2-8 (b))",
        ) from exc
    # --- 段 5: 公開と評価 --------------------------------------------------------------------
    return _publish_and_evaluate(
        ctx, runner, permit, plan, fixation, commit, prior, declaration_sha, lock
    )


def _state(ctx: _Context) -> ApplicationState:
    """申請の状態（D09 §9.10.6）。B・D・E・F・G はロック・手元の記録・台帳から、消費の記録を読まずに
    導き、C と A を分けるときだけ origin の消費の記録を読む（仮置き R4b-11。壊れていれば 8）。"""
    lock = (ctx.final_dir / FINAL_LOCK_FILE).exists()
    record = (ctx.final_dir / FINAL_EVALUATION_FILE).exists()
    results = frozenset(ctx.rows_of(ctx.key))
    declared = ctx.declared_used(ctx.key.experiment_id)
    first = derive_application_state(
        lock=lock,
        record=record,
        results=results,
        declared_used_for_experiment=declared,
        consumed_on_origin=False,
    )
    if first is not ApplicationState.A_NOT_APPLIED:
        return first
    broken = sorted(
        name
        for name, item in ctx.snapshots.items()
        if isinstance(item.log, AccessLogReadFailure)
        and item.manifest.conversion.mt5 is not None
        and item.manifest.sealed_initial_states
    )
    if broken:
        raise _reason(
            FinalReason.CONSUMPTION_LOG_BROKEN,
            f"the consumption logs of {len(broken)} sealed snapshot(s) on origin are broken"
            f" (first: {broken[0]}); the state cannot be derived (D09 §9.10.4)",
        )
    rows = _candidate_rows(ctx.snapshots, ctx.key)
    return derive_application_state(
        lock=lock,
        record=record,
        results=results,
        declared_used_for_experiment=declared,
        consumed_on_origin=bool(rows),
    )


def _by_state(
    ctx: _Context, state: ApplicationState, runner: FinalRunner
) -> FinalValidationOutcome | None:
    """状態ごとの扱い（D09 §9.10.6 の表の「コマンドの起動」の列と、取り下げ・閉じる・やり直し）。"""
    mode = ctx.request.mode
    if state is ApplicationState.B_IN_PROGRESS:
        raise _Stop(
            EXIT_FAILED,
            None,
            f"the lock {FINAL_LOCK_FILE} exists: another process is running, or a stopped one left"
            " it. A human checks that no process is running and removes it (D09 §9.10.6 の B)",
        )
    if mode is FinalMode.RESUME:
        if state is not ApplicationState.C_CONSUMED_WITHOUT_RECORD:
            raise _reason(
                FinalReason.NOT_AWAITING_RECORD, f"--resume needs state C, got {state.value}"
            )
        return _resume(ctx, runner)
    if mode is FinalMode.CLOSE_FAILED:
        if state is not ApplicationState.C_CONSUMED_WITHOUT_RECORD:
            raise _reason(
                FinalReason.NOT_AWAITING_RECORD, f"--close-failed needs state C, got {state.value}"
            )
        return _close_failed(ctx)
    if mode is FinalMode.WITHDRAW:
        if state is not ApplicationState.A_NOT_APPLIED:
            raise _reason(
                _STATE_REASON.get(state, FinalReason.NOT_WITHDRAWABLE), "withdraw needs state A"
            )
        ctx.append(
            _ledger_values(
                result=FinalLedgerResult.WITHDRAWN,
                candidate=ctx.key,
                recorded_at=ctx.now(),
                actor=ctx.request.by,
                reason=FinalReason.WITHDRAWN.value,
            )
        )
        ctx.lines.append("取り下げ: 最終検証の台帳に WITHDRAWN の行を書いた（消費していない）")
        return FinalValidationOutcome(EXIT_OK, None, "withdrawn", ctx.lines)
    if state is ApplicationState.D_VALIDATED:
        if mode is not FinalMode.DRY_RUN:
            _backfill_completed(ctx)
        raise _reason(FinalReason.ALREADY_VALIDATED, "the candidate is already validated")
    if state is ApplicationState.C_CONSUMED_WITHOUT_RECORD:
        raise _reason(
            FinalReason.CONSUMED_WITHOUT_RECORD,
            "the consumption rows of this candidate are on origin but no record and no ledger row"
            " exist. A human checks other worktrees and clones; nothing was read",
        )
    reason = _STATE_REASON.get(state)
    if reason is not None:
        raise _reason(reason, f"the application is in state {state.value}")
    return None


_STATE_REASON: Final[Mapping[ApplicationState, FinalReason]] = {
    ApplicationState.D_VALIDATED: FinalReason.ALREADY_VALIDATED,
    ApplicationState.E_FAILED_AFTER_CONSUMPTION: FinalReason.ALREADY_CONSUMED,
    ApplicationState.F_WITHDRAWN: FinalReason.WITHDRAWN,
    ApplicationState.G_DECLARED_USED: FinalReason.OUTSIDE_VIEWING_DECLARED,
    ApplicationState.C_CONSUMED_WITHOUT_RECORD: FinalReason.CONSUMED_WITHOUT_RECORD,
}


def _backfill_completed(ctx: _Context) -> None:
    """状態 D の書き足し: 最終検証の記録から、無い `report.md`（仮置き R4b-13）と台帳の
    `COMPLETED` の行（D09 §9.10.6 の D 行）を書き足す。"""
    path = ctx.final_dir / FINAL_EVALUATION_FILE
    if not path.is_file():
        return
    data = path.read_bytes()
    report = ctx.final_dir / REPORT_FILE
    if not report.exists():
        try:
            report.write_text(_report_text(json.loads(data.decode("utf-8"))), encoding="utf-8")
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise _Stop(
                EXIT_FAILED, None, f"{REPORT_FILE} cannot be filled from the record: {exc}"
            ) from exc
        ctx.lines.append("最終検証の記録から report.md を書き足した")
    if FinalLedgerResult.COMPLETED in ctx.rows_of(ctx.key):
        return
    try:
        record = json.loads(data.decode("utf-8"))
        # 版 1・2 のどちらの記録からも同じ形の台帳の行を書き足す（決定 219。FV5-6）。
        record_schema_version(record)
        consumption = Interval(
            start=UtcTime.parse(record["consumption"]["start"]),
            end=UtcTime.parse(record["consumption"]["end"]),
        )
        values = _ledger_values(
            result=FinalLedgerResult.COMPLETED,
            candidate=ctx.key,
            recorded_at=ctx.now(),
            actor=ctx.request.by,
            permit_id=str(record["permit_id"]),
            t_fix=str(record["t_fix"]),
            consumption=consumption,
            targets=list(record["targets"]),
            commit=str(record["consumption_commit"]),
            combined=str(record["combined_verdict"]["verdict"]),
            prior=len(record["prior_final_validations"]),
            record_sha256=hashlib.sha256(data).hexdigest(),
            declaration_sha256=str(record["declaration_sha256"]),
            resume_count=int(record.get("resume_count", 0)),
            resume_failures=[str(item) for item in record.get("resume_failures", [])],
            conversion=[str(item) for item in record.get("conversion_reads", [])],
        )
    except (KeyError, TypeError, ValueError, KernelValueError) as exc:
        raise _Stop(
            EXIT_FAILED, None, f"{FINAL_EVALUATION_FILE} cannot be read to fill the ledger: {exc}"
        ) from exc
    ctx.append(values)
    ctx.lines.append("最終検証の記録から台帳の COMPLETED の行を書き足した")


def _close_failed(ctx: _Context) -> FinalValidationOutcome:
    """状態 C を、データを読まずに台帳の失敗の行で閉じる（D09 §9.10.6 の C の (iii)）。"""
    rows = _candidate_rows(ctx.snapshots, ctx.key)
    permits = sorted({row.permit_id for _, row in rows})
    if len(permits) != 1:
        raise _Stop(
            EXIT_FAILED, None, f"the consumption rows of this candidate name {len(permits)} permits"
        )
    targets = sorted(f"{snapshot}:{row.partition}" for snapshot, row in rows)
    conversion = sorted(
        f"{snapshot}:{row.partition}"
        for snapshot, row in _candidate_rows(
            ctx.snapshots, ctx.key, ConsumptionKind.CONVERSION_READ
        )
        if row.permit_id == permits[0]
    )
    periods = [
        record.partition_id.period
        for snapshot, row in rows
        for record in ctx.snapshots[snapshot].manifest.partitions
        if str(record.partition_id) == row.partition and record.partition_id.period is not None
    ]
    consumption = (
        Interval(
            start=min((period.start for period in periods), key=lambda value: value.value),
            end=max((period.end for period in periods), key=lambda value: value.value),
        )
        if periods
        else None
    )
    commit = ""
    t_fix = ""
    permit_copy = ctx.final_dir / PERMIT_FILE
    if permit_copy.is_file():
        try:
            copy = json.loads(permit_copy.read_text(encoding="utf-8"))
            commit, t_fix = str(copy["consumption_commit"]), str(copy["t_fix"])
        except (KeyError, ValueError):
            commit, t_fix = "", ""
    if not t_fix:
        # 許可の記録が無い・読めないときは origin の既定ブランチ上の候補の固定の記録から補う。
        # 読めなければ空のまま閉じ、画面に出す（閉じる操作は止めない。仮置き R4b-12）。
        t_fix = _fixation_t_fix(ctx)
        if t_fix:
            ctx.lines.append("固定時点 T_fix は origin の候補の固定の記録から補った")
        else:
            ctx.lines.append("固定時点 T_fix を補えなかった（台帳の行の t_fix は空）")
    try:
        attempts = read_attempts(ctx.final_dir)
    except FinalLedgerError:
        attempts = []
        ctx.lines.append(f"{ATTEMPTS_FILE} を読めない（台帳の行のやり直しの回数は 0）")
    started, failures = _attempt_summary(attempts)
    ctx.append(
        _ledger_values(
            result=FinalLedgerResult.FAILED_AFTER_CONSUMPTION,
            candidate=ctx.key,
            recorded_at=ctx.now(),
            actor=ctx.request.by,
            reason=FinalReason.CLOSED_AS_FAILED.value,
            permit_id=permits[0],
            t_fix=t_fix,
            consumption=consumption,
            targets=targets,
            commit=commit,
            prior=len(_prior_validations((ctx.worktree, ctx.origin), ctx.key)),
            resume_count=max(started - 1, 0),
            resume_failures=failures,
            conversion=conversion,
        )
    )
    ctx.lines.append(
        f"状態 C を閉じた: 台帳に FAILED_AFTER_CONSUMPTION の行を書いた（許可 {permits[0]}、"
        f"partition {len(targets)}）"
    )
    return FinalValidationOutcome(
        EXIT_FAILED_AFTER_CONSUMPTION,
        FinalReason.CLOSED_AS_FAILED,
        "closed as failed",
        ctx.lines,
        state=ApplicationState.C_CONSUMED_WITHOUT_RECORD,
    )


def _fixation_t_fix(ctx: _Context) -> str:
    """origin の既定ブランチ上の候補の固定の記録の `T_fix`（読めなければ空の文字列）。

    固定時点は記録に書かず、first-parent の履歴から導く（D09 §9.11.3 の仮置き F1-3）。
    """
    try:
        fix = valid_fix_at_origin(ctx.log, ctx.key.experiment_id, ctx.key.execution)
    except (ConfigError, HoldoutAccessLogStop):
        return ""
    return "" if fix is None else str(fix.t_fix)


def _attempt_summary(attempts: Sequence[Mapping[str, Any]]) -> tuple[int, list[str]]:
    """試みの記録から、始めた試みの数と、失敗した試みの理由の識別子（仮置き R2-25・R2-27）。"""
    started = sum(1 for row in attempts if row.get("event") == "STARTED")
    failures = [str(row.get("reason", "")) for row in attempts if row.get("event") == "FAILED"]
    return started, failures


#: やり直しの回数の上限（仮置き R2-25）。
MAX_RESUMES: Final = 2


def _resume_refused(detail: str) -> _Stop:
    return _reason(
        FinalReason.RESUME_NOT_ALLOWED,
        f"{detail}; nothing was read and nothing was written. Close it with --close-failed"
        " (D09 §9.10.6 の C、仮置き R2-21〜R2-25)",
    )


def _resume(ctx: _Context, runner: FinalRunner) -> FinalValidationOutcome:
    """状態 C の `--resume`（要決定 R2-8 (b)、仮置き R2-21〜R2-25・R2-27。R4b）。

    やり直しの条件をすべて確かめ、通れば段 3 でロックを作り、段 4 を飛ばして同じ許可で段 5 を
    行う（消費の行は増やさない）。外れれば何も書かずに終了コード 8 `RESUME_NOT_ALLOWED`。
    """
    # R2-22: 許可の記録があり、許可の識別子と消費の対象が origin の消費の行と一致する
    path = ctx.final_dir / PERMIT_FILE
    if not path.is_file():
        raise _resume_refused(f"the permit copy {PERMIT_FILE} does not exist (仮置き R2-22)")
    try:
        copy = json.loads(path.read_text(encoding="utf-8"))
        permit_id = str(copy["permit_id"])
        copied_targets = sorted(str(item) for item in copy["targets"])
        # 換算用の読み取りの対象（D06 v1.20 案 §19.14。円の候補の許可の記録には項目が無い）
        copied_conversion = sorted(str(item) for item in copy.get("conversion_reads", []))
        copied_scoring = str(copy["scoring_start"])
        copied_predicted = {
            variant.value: (
                str(copy["predicted"][variant.value]["config_digest"]),
                str(copy["predicted"][variant.value]["run_id"]),
            )
            for variant in VARIANTS
        }
        commit = str(copy["consumption_commit"])
        prior = list(copy["prior_final_validations"])
        declaration_sha = str(copy["declaration_sha256"])
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise _resume_refused(f"the permit copy cannot be read ({type(exc).__name__})") from exc
    rows = _candidate_rows(ctx.snapshots, ctx.key)
    if {row.permit_id for _, row in rows} != {permit_id} or sorted(
        f"{snapshot}:{row.partition}" for snapshot, row in rows
    ) != copied_targets:
        raise _resume_refused(
            "the consumption rows on origin do not match the permit copy (仮置き R2-22)"
        )
    # 換算用の読み取りの行は消費の行と別に、許可の記録の換算用の読み取りの対象と照合する
    # （D06 §19.14）
    conversion_rows = _candidate_rows(ctx.snapshots, ctx.key, ConsumptionKind.CONVERSION_READ)
    if {row.permit_id for _, row in conversion_rows} - {permit_id} or sorted(
        f"{snapshot}:{row.partition}" for snapshot, row in conversion_rows
    ) != copied_conversion:
        raise _resume_refused(
            "the conversion-read rows on origin do not match the permit copy (仮置き R2-22、"
            "D06 §19.14)"
        )
    # R2-23 の (1)・(4): 最終検証の記録と台帳の行が無い
    if (ctx.final_dir / FINAL_EVALUATION_FILE).exists() or (ctx.final_dir / REPORT_FILE).exists():
        raise _resume_refused("a final-validation record exists (仮置き R2-23)")
    if any(
        row.permit_id == permit_id for ledger in (ctx.worktree, ctx.origin) for row in ledger.rows
    ):
        raise _resume_refused("the ledger has a row of this permit (仮置き R2-23)")
    # R2-25: 回数の記録と上限
    try:
        attempts = read_attempts(ctx.final_dir)
    except FinalLedgerError as exc:
        raise _resume_refused(f"{ATTEMPTS_FILE} cannot be read ({exc.detail})") from exc
    started, failures = _attempt_summary(attempts)
    if max(started - 1, 0) >= MAX_RESUMES:
        raise _resume_refused(f"the attempts reached the limit of {MAX_RESUMES} resumes")
    # 段 1・段 2 を読み直す（R2-22: 消費の対象・採点の始まり・予測が許可の記録と同じ）
    try:
        fixation = _eligibility(ctx)
    except _Stop as stop:
        if stop.exit_code == EXIT_READ_ERROR:
            raise
        raise _resume_refused(
            f"stage 1 read again stops ({stop.reason.value if stop.reason else stop.exit_code}:"
            f" {stop.detail})"
        ) from stop
    try:
        permit, plan = _before_permit(ctx, runner, fixation, resume_permit=permit_id)
    except _Stop as stop:
        raise _resume_refused(
            f"stage 2 read again stops ({stop.reason.value if stop.reason else stop.exit_code}:"
            f" {stop.detail})"
        ) from stop
    predicted = {
        variant.value: (
            permit.predicted.of(variant).config_digest,
            permit.predicted.of(variant).run_id,
        )
        for variant in VARIANTS
    }
    if (
        sorted(_target_names(permit.window.targets)) != copied_targets
        or sorted(_target_names(permit.window.conversion)) != copied_conversion
        or str(permit.window.scoring_start) != copied_scoring
        or predicted != copied_predicted
    ):
        raise _resume_refused(
            "the window, the scoring start or the predicted runs read again differ from the"
            " permit copy (仮置き R2-22)"
        )
    # R2-23 の (2)・(3): 評価の成果物が無く、run の成果物が完了していない
    for directory in plan.run_directories:
        if any((directory / name).exists() for name in ("eval", "manifest.json", "result.json")):
            raise _resume_refused(
                f"the run directory {directory.name} holds a completed run or an evaluation"
                " (仮置き R2-23)"
            )
    ctx.lines.extend(_count_lines(permit.window))
    # 段 3: ロック
    lock = ctx.final_dir / FINAL_LOCK_FILE
    try:
        create_lock(lock)
    except OSError as exc:
        raise _Stop(EXIT_FAILED, None, f"the lock {lock.name} cannot be created ({exc})") from exc
    attempt = started + 1
    # R2-24: 前の試みの途中の成果物を、中身を開かずに attempts/<n>/ の下へ退ける
    try:
        for directory in plan.run_directories:
            if directory.exists() or directory.is_symlink():
                target = ctx.final_dir / ATTEMPTS_DIRECTORY / str(attempt - 1) / "runs"
                target.mkdir(parents=True, exist_ok=True)
                directory.rename(target / directory.name)
                ctx.lines.append(f"前の試みの途中の run を退けた: {directory.name}")
    except OSError as exc:
        lock.unlink(missing_ok=True)
        raise _Stop(
            EXIT_FAILED, None, f"the partial run cannot be moved aside ({exc}); nothing was read"
        ) from exc
    ctx.lines.append(f"やり直し: 許可 {permit_id}、試み {attempt}（段 4 は飛ばした）")
    return _publish_and_evaluate(
        ctx,
        runner,
        permit,
        plan,
        fixation,
        commit,
        prior,
        declaration_sha,
        lock,
        attempt=attempt,
        earlier_failures=failures,
    )


def _eligibility(ctx: _Context) -> ResolvedFix:
    """申請の資格（D09 §9.10.10 の 1〜5・7・8）。固定の記録を返す。

    資格 6（申告）は人間の決定 150（ADR-0045）で外した。"""
    facts = ctx.facts
    key = ctx.key
    # 1. 判定
    met = (SearchVerdict.MEETS_STANDARD, SearchVerdict.MEETS_STANDARD)
    verdicts = (
        None if facts.verdicts is None else (facts.verdicts.standard, facts.verdicts.candidate)
    )
    if not facts.completed or facts.combined is not SearchVerdict.MEETS_STANDARD or verdicts != met:
        raise _reason(
            FinalReason.NOT_MEETS_STANDARD,
            "the execution is not COMPLETED with both variants meeting the standard",
        )
    if (
        facts.purpose is not StandardPurpose.STANDARD
        or facts.current_policy_version != facts.policy_version
    ):
        raise _reason(
            FinalReason.NOT_CURRENT_POLICY_VERSION,
            f"{facts.policy_id} v{facts.policy_version} is not the current version"
            f" ({facts.current_policy_version}) of the registry",
        )
    if facts.final_holdout is None:
        raise _reason(FinalReason.NO_FINAL_HOLDOUT, "the manifest has final_holdout: NONE")
    # 2. 試行台帳（origin の既定ブランチ上）
    data = ctx.log.read_at_origin(TRIAL_LEDGER_PATH.as_posix())
    if data is None:
        raise _reason(
            FinalReason.LEDGER_NOT_ON_ORIGIN,
            f"{TRIAL_LEDGER_PATH} is not on the default branch of origin (D09 §9.10.10 の 2)",
        )
    contents = parse_trial_ledger_bytes(data)
    if isinstance(contents, TrialLedgerReadFailure):
        detail = contents.detail
        raise _Stop(
            EXIT_READ_ERROR, None, f"{TRIAL_LEDGER_PATH} on origin cannot be read ({detail})"
        )
    try:
        experiment_id = ExperimentId(ContentDigest.sha256(key.experiment_id))
    except KernelValueError as exc:
        raise _Stop(EXIT_READ_ERROR, None, f"the experiment id cannot be read: {exc}") from exc
    started = started_line_of(contents.lines, experiment_id, key.execution)
    finished = finished_line_of(contents.lines, experiment_id, key.execution)
    if (
        started is None
        or finished is None
        or facts.started_line_digest is None
        or started.digest.hex != facts.started_line_digest
    ):
        raise _reason(
            FinalReason.LEDGER_NOT_ON_ORIGIN,
            "the STARTED and FINISHED lines of this execution (bound by the ledger binding) are"
            " not both on the trial ledger of origin",
        )
    # 3. 台帳の累計（表示だけ。Q17）
    overlapping = 0
    trials = 0
    for line in contents.lines:
        entry = line.entry
        if entry.event is not TrialLedgerEvent.STARTED or line.digest == started.digest:
            continue
        if any(
            theirs.overlaps(ours)
            for theirs in entry.validation_intervals
            for ours in started.entry.validation_intervals
        ):
            overlapping += 1
            trials += entry.trial_count
    ctx.lines.append(
        f"台帳の累計（同じ検証区間を見た実行・試行。表示だけ）: 実行 {overlapping}、試行 {trials}"
    )
    ctx.extras["ledger_tally"] = {
        "overlapping_executions": overlapping,
        "overlapping_trials": trials,
        "trial_ledger_head": contents.lines[-1].digest.hex if contents.lines else "",
    }
    # 4. 採用審査（R3 の読込と同じ検査。仮置き R4b-10）
    try:
        reviews = _review_lines(ctx.log)
    except ConfigError as exc:
        raise _Stop(EXIT_READ_ERROR, None, str(exc)) from exc
    proceeds = [line for line in reviews if line.entry.result is ReviewResult.PROCEED]
    mine = next(
        (
            index
            for index, row in enumerate(proceeds)
            if _review_key(row) == (key.experiment_id, key.execution)
        ),
        None,
    )
    if mine is None:
        raise _reason(
            FinalReason.NOT_PROCEEDED_BY_REVIEW,
            f"no PROCEED row of this execution on {ADOPTION_REVIEWS_PATH} of origin",
        )
    # 5. 候補の固定（D09 §9.10.10 の 5 の v0.10 案: 固定の記録は第9.11.3節の形と保存先で、固定時点は
    #    版管理の履歴から導く。順 11 の PR 4c）
    try:
        fixation = valid_fix_at_origin(ctx.log, key.experiment_id, key.execution)
    except FixRecordStop as exc:
        raise _reason(FinalReason.NOT_FIXED, str(exc)) from exc
    if fixation is None:
        raise _reason(
            FinalReason.NOT_FIXED,
            f"no fix record of this execution under {CANDIDATE_FIXES_DIRECTORY.as_posix()} on"
            " origin",
        )
    text = ctx.log.read_at_origin(fixation.path) or b""
    review_row = proceeds[mine]
    review_trials = _review_fixed_trials(review_row)
    review_sha = hashlib.sha256(review_line_bytes(review_row).rstrip(b"\n")).hexdigest()
    ctx.extras["review_row_sha256"] = review_sha
    ctx.extras["fixation_sha256"] = hashlib.sha256(text).hexdigest()
    review_pins = review_row.entry.fixed_trials
    if (
        review_trials is None
        or review_trials != fixation.fixed_trials
        or fixation.record.adoption_review_row_digest.hex != review_sha
        or any(
            pin is None
            or pin.assignment_digest != fixation.record.fixed_trials.of(variant).assignment_digest
            for variant, pin in review_pins.items()
        )
    ):
        raise _reason(
            FinalReason.NOT_FIXED,
            "the fixation record does not match this execution, or the fixed trials of the review"
            " cannot be read or differ (D09 §9.10.10 の 5)",
        )
    # 長さ L は、固定の記録が指す前向き検証の規則の版の下限以上（D15-11 (a)。手書きの記録が merge
    # されても、ここで止める）。
    try:
        rules = load_registered_forward_validation_rules(
            ctx.request.repo_root, fixation.record.forward_rules.version
        )
    except ConfigError as exc:
        raise _Stop(EXIT_READ_ERROR, None, str(exc)) from exc
    if (
        rules.digest != fixation.record.forward_rules.digest
        or fixation.length_days < rules.rules.length.min_days
    ):
        raise _reason(
            FinalReason.NOT_FIXED,
            f"the length L = {fixation.length_days} days of the fix record is below the minimum"
            f" {rules.rules.length.min_days} days of {FORWARD_VALIDATION_ID} version"
            f" {fixation.record.forward_rules.version}, or the rules digest differs (D15-11 (a))",
        )
    ctx.lines.append(f"候補の固定時点 T_fix: {fixation.t_fix}、長さ L: {fixation.length_days} 日")
    # 6. 申告: 人間の決定 150「申告を無くす」（ADR-0045）で外した（申告の撤去の PR 4b）
    # 8. 順番（要決定 R2-6 (a)）
    for row in proceeds[:mine]:
        other = _review_key(row)
        if other == (key.experiment_id, key.execution):
            continue
        earlier = CandidateKey(
            experiment_id=other[0],
            execution=other[1],
            experiment_name="earlier",
            experiment_version=1,
        )
        finished_results = set(ctx.rows_of(earlier))
        # `declared_used` は決定 150 の前に書かれた `DECLARED_USED` の行だけを見る（PR 4b の仮置き）
        if not finished_results and not ctx.declared_used(other[0]):
            raise _reason(
                FinalReason.EARLIER_CANDIDATE_PENDING,
                f"the earlier candidate {other[0]} execution {other[1]} has not finished",
            )
    return fixation


def derive_window(
    facts_now: Sequence[SealedPartitionFact],
    *,
    facts: CandidateFacts,
    preparation: FinalRunPreparation,
    t_fix: UtcTime,
    excluded: Sequence[Interval],
    length_days: int,
) -> FinalWindow | WindowRefusal:
    """窓と消費の対象を導く（D09 §9.10.3。段 2 (b)。ウォームアップの長さの当て方を含む）。

    `preparation.warmup_at` があれば、ウォームアップの長さを消費する範囲の始まりから数える（R4b の
    仮置き）。範囲の始まりはウォームアップの長さによらないので、長さ 0 で範囲を導いてから数え直す。
    候補の固定の前の検査の項目 6（D09 §9.11.10。順 11 の PR 4c）も同じ定義で数える（要決定
    R2-9 (a)）。
    """

    def derive(warmup: timedelta) -> FinalWindow | WindowRefusal:
        return derive_final_window(
            facts_now,
            symbols=facts.symbols,
            t_fix=t_fix,
            excluded=excluded,
            length_days=length_days,
            warmup=warmup,
            conversion_symbols=facts.conversion_symbols,
        )

    if preparation.warmup_at is None:
        return derive(preparation.warmup)
    first = derive(timedelta(0))
    if isinstance(first, WindowRefusal) or first.consumption.start == WINDOW_START:
        return first
    warmup = preparation.warmup_at(first)
    return warmup if isinstance(warmup, WindowRefusal) else derive(warmup)


def sealed_facts_at_origin(log: GitHoldoutAccessLog) -> list[SealedPartitionFact] | WindowRefusal:
    """origin の既定ブランチ上の承認済みの封印の partition と状態（D09 §9.10.3 の 1）。

    価格を読まない。
    消費の記録が壊れているときは `WindowRefusal`（`CONSUMPTION_LOG_BROKEN`）。候補の固定の前の検査
    （順 11 の PR 4c）が使う。
    """
    try:
        return _sealed_facts(_origin_snapshots(log))
    except _Stop as stop:
        return WindowRefusal(stop.reason or FinalReason.CONSUMPTION_LOG_BROKEN, stop.detail)


def approved_manifests_at_origin(
    log: GitHoldoutAccessLog,
) -> dict[str, SnapshotManifest] | WindowRefusal:
    """origin の既定ブランチ上の承認済みの snapshot の manifest（価格を読まない）。

    読めない記録があれば `WindowRefusal`。幅の表の後継の版が読んだ 1 分足を照らすのに使う（D50 の
    実装 PR 8）。
    """
    try:
        found = _origin_snapshots(log)
    except _Stop as stop:
        return WindowRefusal(stop.reason or FinalReason.CONSUMPTION_LOG_BROKEN, stop.detail)
    return {name: item.manifest for name, item in found.items() if item.manifest.is_approved}


def _before_permit(
    ctx: _Context, runner: FinalRunner, fixation: ResolvedFix, resume_permit: str | None = None
) -> tuple[FinalEvaluationPermit, FinalRunPlan]:
    """段 2（何も書かない）。許可の値（まだ発行していない）と run の計画を返す。

    `resume_permit` はやり直しの許可の識別子（D09 §9.10.2 の「消費の後のやり直し」）。窓にその
    許可の消費の行がある partition を含め、(d) をその許可の消費の行で読み替え、(c) の出力先の
    検査はやり直しの条件（仮置き R2-23）に任せる。
    """
    facts = ctx.facts
    # (f) 再計算とウォームアップ
    prepared = runner.prepare(facts, ctx.request.experiment_dir)
    if isinstance(prepared, WindowRefusal):
        raise _refuse(prepared)
    if prepared.final_trials != fixation.fixed_trials:
        raise _reason(
            FinalReason.NOT_FIXED,
            "the fixed trials differ from the trials recomputed from the research artifacts",
        )
    # (b) 窓と消費の対象
    try:
        excluded = [
            item.period
            for item in reservations_at_origin(
                ctx.log,
                (ctx.worktree, ctx.origin),
                exclude=(ctx.key.experiment_id, ctx.key.execution),
            )
        ]
    except ConfigError as exc:
        raise _Stop(EXIT_READ_ERROR, None, str(exc)) from exc
    facts_now = _sealed_facts(ctx.snapshots, resume_permit)

    derived = derive_window(
        facts_now,
        facts=facts,
        preparation=prepared,
        t_fix=fixation.t_fix,
        excluded=excluded,
        length_days=fixation.length_days,
    )
    if isinstance(derived, WindowRefusal):
        raise _refuse(derived)
    window = derived
    holdout = facts.final_holdout
    assert holdout is not None  # noqa: S101 - 資格の検査で済んでいる
    if not _covers(holdout.interval, window.consumption):
        raise _reason(
            FinalReason.FINAL_HOLDOUT_NOT_COVERING,
            f"final_holdout {holdout.interval} does not cover the window {window.consumption}"
            " (要決定 R2-5 (a))",
        )
    # (a) origin の検査（換算用の読み取りの行を書く snapshot も。D06 v1.20 案 §19.14）
    prefix = ctx.log.snapshots_relative()
    try:
        ctx.log.require_clean_base(
            [f"{prefix}/{snapshot}/{ACCESS_LOG_FILE}" for snapshot in window.read_snapshot_ids],
            [f"{prefix}/{snapshot}/{MANIFEST_FILE}" for snapshot in window.read_snapshot_ids],
        )
    except HoldoutAccessLogStop as stop:
        raise _reason(FinalReason.ORIGIN_NOT_CONFIRMED, stop.detail) from stop
    # (c) 出力先（やり直しは許可の記録と試みの記録があるので、仮置き R2-23 の検査に任せる）
    if resume_permit is None and ctx.final_dir.exists() and any(ctx.final_dir.iterdir()):
        raise _reason(FinalReason.OUTPUT_NOT_EMPTY, f"{ctx.final_dir} is not empty")
    # (e) 実行前のデータ能力検査（戦略によらない部分。manifest と検査報告だけ。仮置き R2-11）
    _capability(ctx, window)
    # 読む封印の足のファイルが全部あること（中身は読まない。D71 第3.12節の 4、ADR-0051 第5項の 4）
    _require_sealed_files(ctx, window)
    # (g) run の予測
    plan = runner.plan(facts, window, prepared)
    if isinstance(plan, WindowRefusal):
        if resume_permit is None:
            # やり直しでは封印を使用済みなので、「封印は開いていない」「取り下げる」を出さない。
            ctx.lines.extend(plan.screen)
        raise _refuse(plan)
    existing = [path for path in plan.run_directories if path.exists()]
    if existing and resume_permit is None:
        raise _reason(FinalReason.OUTPUT_NOT_EMPTY, f"{len(existing)} run directory(ies) exist")
    # 段 2 (d) と許可の値（関所。状態は origin の既定ブランチ上の消費の記録から。やり直しは
    # この許可の消費の行だけがある partition を SEALED と読む。D09 §9.10.2）
    states = {(fact.snapshot_id, str(fact.partition_id)): fact.state for fact in facts_now}
    permit = issue_final_evaluation_permit(
        permit_id=resume_permit or ctx.new_id(),
        candidate=ctx.key,
        t_fix=fixation.t_fix,
        length_days=fixation.length_days,
        window=window,
        predicted=plan.predicted,
        purpose=holdout.purpose,
        research_partitions=plan.research_partitions,
        states=states,
    )
    if isinstance(permit, WindowRefusal):
        raise _refuse(permit)
    # (h) P2F の (1)・(3)
    refusal = final_partitions_match_permit(
        permit, plan.allowed, facts.record_snapshots, facts.conversion_snapshots
    )
    if refusal is not None:
        raise _refuse(refusal)
    return permit, plan


#: 換算用の読み取りの対象の検査報告で数える無記録の区間の長さの下限（これより長いもの。D06 v1.20 案
#: §19.14、仮置き C1-15。換算の古さの上限 15 分と同じ）。
_LONG_UNRECORDED: Final = timedelta(minutes=15)


def _capability(ctx: _Context, window: FinalWindow) -> None:
    """段 2 (e): 承認・ERROR なし・時刻の規則の表の承認・取得不足の区間（戦略によらない部分）。

    換算用の読み取りの対象を持つ snapshot にも manifest と検査報告だけで当てる（足は読まない。
    D06 v1.20 案 §19.14）: 承認（検査報告に ERROR がある snapshot は承認済みとして開けない。
    D03 §4 の 4）、MT5 の記録、時刻の規則の表の承認、その通貨ペアの取得不足の区間（消費する範囲と
    重なるもの）。続けて、その検査報告の 15 分より長い無記録の区間の数を組ごとに数えて画面に件数
    だけを出し、許可の記録に写す値にする（止める条件にしない。仮置き C1-15）。
    """
    from odyssey_fx.app.config.time_rules import load_approved_tables, require_approved
    from odyssey_fx.marketdata.domain.errors import MarketDataValueError

    store = ParquetSnapshotStore(root=Path(ctx.request.snapshots_root))
    approved = load_approved_tables(ctx.request.repo_root / SEALED_APPROVED_TABLES)
    symbols = {str(partition.series.symbol) for _, partition in window.targets}
    converting = {str(partition.series.symbol) for _, partition in window.conversion}
    long_unrecorded = {variant.value: 0 for variant in VARIANTS}
    for snapshot_id in window.read_snapshot_ids:
        try:
            readable = store.open_readable(snapshot_id)
        except Exception as exc:  # noqa: BLE001 - どの失敗も「能力検査の不合格」に倒す
            raise _reason(
                FinalReason.DATA_CAPABILITY_NOT_MET,
                f"the snapshot {snapshot_id} cannot be opened as approved ({type(exc).__name__})",
            ) from exc
        mt5 = readable.manifest.conversion.mt5
        if mt5 is None:
            raise _reason(FinalReason.DATA_CAPABILITY_NOT_MET, f"{snapshot_id} is not MT5")
        table = mt5.time_rule_table
        try:
            require_approved(
                approved, table_id=table.table_id, version=table.version, sha256=table.sha256
            )
        except MarketDataValueError as exc:
            raise _reason(
                FinalReason.DATA_CAPABILITY_NOT_MET,
                f"the time-rule table of {snapshot_id} is not approved ({exc})",
            ) from exc
        shortfalls = [
            result
            for result in readable.report.results
            if result.kind is CheckKind.ACQUISITION_SHORTFALL
            and str(result.series.symbol) in symbols | converting
            and result.interval is not None
            and result.interval.overlaps(window.consumption)
        ]
        if shortfalls:
            raise _reason(
                FinalReason.DATA_CAPABILITY_NOT_MET,
                f"{len(shortfalls)} acquisition shortfall(s) in {snapshot_id} overlap the window",
            )
        if snapshot_id not in window.conversion_snapshot_ids:
            continue
        long_unrecorded[table.variant.value] += sum(
            1
            for result in readable.report.results
            if result.kind is CheckKind.UNRECORDED_MINUTES
            and str(result.series.symbol) in converting
            and result.interval is not None
            and result.interval.overlaps(window.consumption)
            and result.interval.end - result.interval.start > _LONG_UNRECORDED
        )
    if window.conversion:
        ctx.extras["conversion_unrecorded_over_15m"] = long_unrecorded
        ctx.lines.append(
            "換算用の読み取りの対象の 15 分より長い無記録の区間（止める条件にしない。"
            "仮置き C1-15）: "
            + "、".join(f"{name} {count}" for name, count in long_unrecorded.items())
        )


def _require_sealed_files(ctx: _Context, window: FinalWindow) -> None:
    """段 2 (e) の続き: 読む封印の partition の足のファイルが、手元に全部あるか（D71 第3.12節の 4、
    ADR-0051 第5項の 4）。

    消費の対象と、換算用の読み取りの対象の両方を見る。有無・種類・空でないことだけを見て、**中身は
    読まない**。封印のデータを入れた暗号化したディスクイメージが閉じていると、リンクの先が無いので、
    ここで断る（消費を記録した後に読めずに失敗するのを防ぐ）。どのファイルが無いか・いくつ無いかは
    書かない。
    """
    store = ParquetSnapshotStore(root=Path(ctx.request.snapshots_root))
    for snapshot_id, partition in (*window.targets, *window.conversion):
        try:
            found = store.partition_file(snapshot_id, partition).stat()
            present = stat.S_ISREG(found.st_mode) and found.st_size > 0
        except OSError:
            present = False
        if not present:
            raise _reason(
                FinalReason.DATA_CAPABILITY_NOT_MET,
                "a sealed price file the run reads is not on this machine; nothing was read and"
                " nothing was consumed by this command. If the sealed data is in the encrypted disk"
                " image, open the image and run the same command again (D71 §3.12)",
            )


def _consume(ctx: _Context, permit: FinalEvaluationPermit, lock: Path) -> str:
    """段 4: 消費の行の追記 → commit → push（強制しない）。push の成功で commit を返す。"""
    holdout = ctx.facts.final_holdout
    assert holdout is not None  # noqa: S101
    recorded_at = ctx.now()
    prefix = ctx.log.snapshots_relative()
    paths = sorted(
        {f"{prefix}/{snapshot}/{ACCESS_LOG_FILE}" for snapshot in permit.window.read_snapshot_ids}
    )
    # 消費の行と、換算用の読み取りの行（同じ許可・候補・目的。消費に数えない。D06 v1.20 案
    # §19.14、仮置き C1-16 (a)）を同じ 1 つの commit にする。
    rows = [
        *(
            (snapshot, partition, ConsumptionKind.CONSUMED)
            for snapshot, partition in permit.window.targets
        ),
        *(
            (snapshot, partition, ConsumptionKind.CONVERSION_READ)
            for snapshot, partition in permit.window.conversion
        ),
    ]
    try:
        for snapshot, partition_id, kind in rows:
            ctx.log.append_row(
                snapshot,
                ConsumptionRow(
                    row_id=ctx.new_id(),
                    partition=str(partition_id),
                    reason=ConsumptionReason.FINAL_EVALUATION,
                    permit_id=permit.permit_id,
                    candidate=ctx.key.consumption(),
                    access_id="",
                    recorded_at=recorded_at,
                    actor=ctx.request.by,
                    purpose=holdout.purpose,
                    kind=kind,
                ),
            )
    except HoldoutAccessLogStop as stop:
        ctx.log.restore(paths)
        lock.unlink(missing_ok=True)
        raise _Stop(
            EXIT_FAILED,
            None,
            f"appending the consumption rows failed ({stop.detail}); the appended lines were"
            " restored, nothing reached origin and nothing was consumed",
        ) from stop
    message = (
        f"research: 最終検証の消費の記録（候補 {ctx.key.experiment_name}"
        f" v{ctx.key.experiment_version} の実行 {ctx.key.execution}）\n\n"
        f"許可の識別子: {permit.permit_id}\n"
        f"消費する範囲: [{permit.window.consumption.start}, {permit.window.consumption.end})\n"
        f"消費した partition: {len(permit.window.targets)}（snapshot"
        f" {len(permit.window.snapshot_ids)}）\n"
        + (
            ""
            if not permit.window.conversion
            else f"換算用の読み取りの partition（消費しない）: {len(permit.window.conversion)}"
            f"（snapshot {len(permit.window.conversion_snapshot_ids)}。D06 §19.14）\n"
        )
        + "\nodyssey-fx experiment final-validate が書いた（D09 §9.10.2 の段 4）。\n"
    )
    try:
        commit = ctx.log.publish(paths, message, restore_on_reject=True, confirm_unknown=True)
    except PushOutcomeUnknown as unknown:
        raise _Stop(
            EXIT_FAILED,
            None,
            f"{unknown.detail}. The lock stays; nothing is read until a human checks origin"
            " (D09 §9.10.6 の B)",
        ) from unknown
    except HoldoutAccessLogStop as stop:
        if stop.commit is not None:
            raise _Stop(
                EXIT_FAILED,
                None,
                f"{stop.detail}. The lock stays; a human checks origin (D09 §9.10.6 の B)",
            ) from stop
        if stop.stage != "push":
            # commit が作れなかった（push の前）。追記を戻し、ロックを消す（何も消費していない）。
            ctx.log.restore(paths)
            lock.unlink(missing_ok=True)
            raise _Stop(
                EXIT_FAILED,
                None,
                f"committing the consumption rows failed ({stop.stage}: {stop.detail}); the"
                " appended lines were restored and nothing was consumed",
            ) from stop
        lock.unlink(missing_ok=True)
        raise _reason(
            FinalReason.PUSH_REJECTED,
            f"{stop.detail}; nothing was read and nothing was consumed (仮置き R2-2)",
        ) from stop
    if commit is None:  # pragma: no cover - 消費の行を足したので必ず変更がある
        lock.unlink(missing_ok=True)
        raise _Stop(EXIT_FAILED, None, "no change was committed")
    return commit


def _permit_payload(
    ctx: _Context,
    permit: FinalEvaluationPermit,
    fixation: ResolvedFix,
    commit: str,
    prior: Sequence[Mapping[str, str]],
    declaration_sha: str,
) -> dict[str, Any]:
    """許可の記録 `permit.json` の中身（D09 §9.10.5 の表。価格・指標の値を含まない）。"""
    window = permit.window
    return {
        "schema_version": 1,
        "permit_id": permit.permit_id,
        "candidate": candidate_payload(permit.candidate),
        "t_fix": str(fixation.t_fix),
        "length_days": fixation.length_days,
        "consumption": {"start": str(window.consumption.start), "end": str(window.consumption.end)},
        "scoring_start": str(window.scoring_start),
        "targets": _target_names(window.targets),
        "consumption_commit": commit,
        **_prediction_payload(permit),
        "purpose": permit.purpose,
        "manifest_sha256": ctx.facts.manifest_sha256,
        "outcome_sha256": ctx.facts.outcome_sha256,
        "declaration_sha256": declaration_sha,
        "prior_final_validations": list(prior),
        **_conversion_payload(window),
        **ctx.extras,
    }


def _prediction_payload(permit: FinalEvaluationPermit) -> dict[str, Any]:
    """許可の記録と最終検証の記録の、組ごとの読む並びと予測（D09 §9.10.5。検査 P4F の照合の元）。"""
    return {
        "reads": {
            variant.value: [
                f"{item.snapshot_id}:{item.partition_id}"
                for item in permit.window.reads.of(variant)
            ]
            for variant in VARIANTS
        },
        "predicted": {
            variant.value: {
                "config_digest": permit.predicted.of(variant).config_digest,
                "run_id": permit.predicted.of(variant).run_id,
            }
            for variant in VARIANTS
        },
    }


def _conversion_payload(window: FinalWindow) -> dict[str, Any]:
    """許可の記録と最終検証の記録の換算用の読み取りの対象（消費の対象と別の項目。仮置き C1-17）。

    円の候補（換算用の読み取りの対象が無い）は項目を書かない（許可の記録と最終検証の記録の形を
    変えない）。
    """
    if not window.conversion:
        return {}
    return {
        "conversion_reads": _target_names(window.conversion),
        "conversion_read_count": len(window.conversion),
    }


def _publish_and_evaluate(
    ctx: _Context,
    runner: FinalRunner,
    permit: FinalEvaluationPermit,
    plan: FinalRunPlan,
    fixation: ResolvedFix,
    commit: str,
    prior: Sequence[Mapping[str, str]],
    declaration_sha: str,
    lock: Path,
    *,
    attempt: int = 1,
    earlier_failures: Sequence[str] = (),
) -> FinalValidationOutcome:
    """段 5: 試みの記録 → 検査 P2F の (2) → run と評価 → P4F・P5 → 判定 → 記録 → 台帳 → ロック。

    `attempt` は段 5 の試みの番号（最初の試みが 1。やり直しで増える。仮置き R2-25）、
    `earlier_failures` は前の試みの失敗の理由の識別子（仮置き R2-27）。
    """
    facts = ctx.facts
    started_at = ctx.now()
    try:
        # 試みを始める時に 1 行足す（途中で止まっても数える。仮置き R2-25）
        append_attempt(
            ctx.final_dir,
            {
                "attempt": attempt,
                "event": "STARTED",
                "permit_id": permit.permit_id,
                "recorded_at": str(started_at),
                "actor": ctx.request.by,
            },
        )
        ctx.log.fetch_origin()
        ctx.refresh()
        snapshots = ctx.snapshots
        rows: dict[tuple[str, str], set[str]] = {}
        reads: dict[tuple[str, str], set[str]] = {}
        for snapshot_id, item in snapshots.items():
            if isinstance(item.log, AccessLogReadFailure):
                continue
            for row in item.log.rows:
                (rows if row.consumes else reads).setdefault(
                    (snapshot_id, row.partition), set()
                ).add(row.permit_id)
        refusal = consumption_rows_present(
            permit,
            {key: frozenset(value) for key, value in rows.items()},
            {key: frozenset(value) for key, value in reads.items()},
        ) or final_partitions_match_permit(
            permit, plan.allowed, facts.record_snapshots, facts.conversion_snapshots
        )
        if refusal is not None:
            raise _refuse(refusal)
        outputs = Paired.build(lambda variant: runner.run(facts, plan, permit, variant))
        for variant, output in outputs.items():
            predicted = permit.predicted.of(variant)
            if (output.config_digest, output.run_id) != (predicted.config_digest, predicted.run_id):
                raise _reason(
                    FinalReason.P4F_NOT_PASSED,
                    f"the {variant.value} run {output.run_id} differs from the prediction",
                )
            if output.metric_set_version != facts.metric_set_version:
                raise _reason(
                    FinalReason.P5_NOT_PASSED,
                    f"the {variant.value} evaluation uses metric set v{output.metric_set_version}",
                )
        judged = Paired.build(
            lambda variant: judge_final_variant(
                facts.standard, variant, outputs.of(variant).summary, facts.requirements.of(variant)
            )
        )
        combined = combine_final(judged.standard, judged.candidate)
        record = _record_payload(
            permit,
            fixation,
            commit,
            prior,
            declaration_sha,
            outputs,
            judged,
            combined,
            facts,
            {
                **ctx.extras,
                "resume_count": attempt - 1,
                "resume_failures": list(earlier_failures),
                # 幅の表を使う候補だけ（固定の幅の候補の記録の形は変えない）。
                **(
                    {"spread_table_notes": list(outputs.standard.spread_lines)}
                    if outputs.standard.spread_lines
                    else {}
                ),
            },
        )
        record_sha = write_json_once(ctx.final_dir / FINAL_EVALUATION_FILE, record)
    except _Stop as stop:
        reason = (
            stop.reason
            if stop.exit_code == EXIT_FAILED_AFTER_CONSUMPTION and stop.reason is not None
            else FinalReason.FINAL_RUN_FAILED
        )
        _attempt_failed(ctx, attempt, reason)
        lock.unlink(missing_ok=True)
        if stop.exit_code == EXIT_FAILED_AFTER_CONSUMPTION:
            raise
        raise _reason(FinalReason.FINAL_RUN_FAILED, stop.detail) from stop
    except Exception as exc:  # noqa: BLE001 - 段 5 のどの失敗も消費の後の失敗（状態 C）
        _attempt_failed(ctx, attempt, FinalReason.FINAL_RUN_FAILED)
        lock.unlink(missing_ok=True)
        raise _reason(
            FinalReason.FINAL_RUN_FAILED,
            f"the final-validation run or its record failed ({type(exc).__name__}); the"
            " partitions are CONSUMED and the application waits in state C (要決定 R2-8 (b))",
        ) from exc
    # 最終検証の記録を書いた後の失敗（report.md・台帳の行）は、どれも終了コード 1・状態 D。
    # 次の起動の段 1 の D の書き足しで、無い report.md と台帳の行を記録から書き足す（R4b-13）。
    problems: list[str] = []
    try:
        (ctx.final_dir / REPORT_FILE).write_text(_report_text(record), encoding="utf-8")
    except OSError as exc:
        problems.append(f"{REPORT_FILE} was not written ({type(exc).__name__})")
    try:
        append_ledger_row(
            ctx.request.repo_root,
            _ledger_values(
                result=FinalLedgerResult.COMPLETED,
                candidate=ctx.key,
                recorded_at=ctx.now(),
                actor=ctx.request.by,
                permit_id=permit.permit_id,
                t_fix=str(fixation.t_fix),
                consumption=permit.window.consumption,
                targets=_target_names(permit.window.targets),
                commit=commit,
                combined=combined.verdict.value,
                prior=len(prior),
                record_sha256=record_sha,
                declaration_sha256=declaration_sha,
                resume_count=attempt - 1,
                resume_failures=earlier_failures,
                conversion=_target_names(permit.window.conversion),
            ),
        )
    except FinalLedgerError as exc:
        problems.append(f"the ledger row was not written ({exc})")
    lock.unlink(missing_ok=True)
    if problems:
        raise _Stop(
            EXIT_FAILED,
            None,
            "the record was written but " + "; ".join(problems) + ". The next start fills them"
            " from the record (D09 §9.10.6 の B 行、仮置き R4b-13)",
        )
    ctx.lines.append(f"最終検証の記録: {ctx.final_dir / FINAL_EVALUATION_FILE}")
    for variant, judged_item in judged.items():
        ctx.lines.append(f"  {variant.value} の組の判定: {judged_item.verdict.value}")
    ctx.lines.append(f"組の判定: {combined.verdict.value}（「満たす」とは限らない）")
    return FinalValidationOutcome(
        EXIT_OK,
        None,
        "validated",
        ctx.lines,
        state=ApplicationState.D_VALIDATED,
        permit_id=permit.permit_id,
        commit=commit,
        verdict=combined,
    )


def _attempt_failed(ctx: _Context, attempt: int, reason: FinalReason) -> None:
    """試みの失敗の理由を `attempts.jsonl` に足す（仮置き R2-27。書けなくても手順は変えない）。"""
    try:
        append_attempt(
            ctx.final_dir,
            {
                "attempt": attempt,
                "event": "FAILED",
                "reason": reason.value,
                "recorded_at": str(ctx.now()),
            },
        )
    except OSError:
        ctx.lines.append(f"{ATTEMPTS_FILE} に失敗の行を書けなかった")


def _record_payload(
    permit: FinalEvaluationPermit,
    fixation: ResolvedFix,
    commit: str,
    prior: Sequence[Mapping[str, str]],
    declaration_sha: str,
    outputs: Paired[FinalRunOutput],
    judged: Paired[FinalVariantOutcome],
    combined: CombinedVerdict,
    facts: CandidateFacts,
    extras: Mapping[str, Any],
) -> dict[str, Any]:
    """最終検証の記録 `final_evaluation.json`（D09 §9.10.5。指標の値は評価の成果物を参照する）。"""

    def variant_block(variant: Variant) -> dict[str, Any]:
        output = outputs.of(variant)
        item = judged.of(variant)
        return {
            "run_id": output.run_id,
            "run_evaluation_id": output.run_evaluation_id,
            "result_digest": output.result_digest,
            "verdict": item.verdict.value,
            "profitability": item.profitability.value,
            "evidence": item.evidence.value,
            "reasons": list(item.reasons),
            "hold": item.hold,
            **(_v5_variant_payload(item) if v5 else {}),
        }

    # 研究ポリシーの版 5 を指す候補は記録の書式の版 2（第 5 版の条件ごとの結果を足す。D09
    # §9.10.16.5 の FV5-6、決定 219・220）。版 4 以下は今の形のまま版 1（FV5-T1）。
    v5 = isinstance(facts.standard.validation, ValidationRuleV5)
    window = permit.window
    return {
        "schema_version": RECORD_SCHEMA_VERSION_V5 if v5 else RECORD_SCHEMA_VERSION_V4,
        "permit_id": permit.permit_id,
        "candidate": candidate_payload(permit.candidate),
        "t_fix": str(fixation.t_fix),
        "length_days": fixation.length_days,
        "consumption": {"start": str(window.consumption.start), "end": str(window.consumption.end)},
        "scoring_start": str(window.scoring_start),
        "targets": _target_names(window.targets),
        "consumption_commit": commit,
        **_prediction_payload(permit),
        "purpose": permit.purpose,
        "declaration_sha256": declaration_sha,
        "manifest_sha256": facts.manifest_sha256,
        "outcome_sha256": facts.outcome_sha256,
        "prior_final_validations": list(prior),
        **_conversion_payload(window),
        "variants": {variant.value: variant_block(variant) for variant in VARIANTS},
        "combined_verdict": {
            "verdict": combined.verdict.value,
            "split": combined.split,
            "hold": combined.hold,
        },
        "checks": {"P2F": "PASSED", "P4F": "PASSED", "P5": "PASSED"},
        **extras,
    }


def _decimal_text(value: Decimal | None) -> str | None:
    return None if value is None else plain_decimal(value)


def _condition_payload(item: ConditionResult) -> dict[str, Any]:
    """版 5 の経路の条件 1 件の結果（記録の書式の版 2。D09 §9.10.16.2）。"""
    payload: dict[str, Any] = {
        "scope": item.scope.value,
        "metric": item.metric.value,
        "comparator": item.comparator.value,
        "threshold": plain_decimal(item.threshold),
        "observed": _decimal_text(item.observed),
        "outcome": item.outcome.value,
        "unavailable_reason": None
        if item.unavailable_reason is None
        else item.unavailable_reason.value,
    }
    if isinstance(item, ProfitFactorResult):
        totals = item.profit_factor
        payload["profit_factor"] = {
            "currency": str(totals.wins.currency),
            "wins": plain_decimal(totals.wins.amount),
            "losses": plain_decimal(totals.losses.amount),
            "closed_count": totals.closed_count,
            "settlement_count": totals.settlement_count,
            "win_count": totals.win_count,
            "loss_count": totals.loss_count,
        }
    return payload


def _interval_payload(item: IntervalFloorResult) -> dict[str, Any]:
    """区間の損失の床 1 件の結果（決定 212。FV5-2・FV5-3）。"""
    return {
        "interval_index": item.interval.interval_index,
        "start": str(item.interval.interval.start),
        "end": str(item.interval.interval.end),
        "partial": item.interval.partial,
        "metric": item.metric.value,
        "comparator": item.comparator.value,
        "threshold": plain_decimal(item.threshold),
        "start_equity": plain_decimal(item.start_equity),
        "end_equity": plain_decimal(item.end_equity),
        "observed": _decimal_text(item.observed),
        "outcome": item.outcome.value,
        "unavailable_reason": None
        if item.unavailable_reason is None
        else item.unavailable_reason.value,
    }


def _v5_variant_payload(item: FinalVariantOutcome) -> dict[str, Any]:
    """版 5 を指す候補の組の記録に足す項目（D09 §9.10.16.2・§9.10.16.5 の FV5-5。決定 213〜217）。

    経路の条件の結果（`PROFIT_FACTOR` は取引の集合の要約つき）、区間の損失の床の結果、研究期間
    だけの条件の名前の一覧（結果は作らない）。局面の表は出さない（決定 217）。
    """
    return {
        "conditions": [_condition_payload(condition) for condition in item.conditions],
        "interval_floors": [_interval_payload(result) for result in item.interval_floors],
        "research_only_conditions": [scope.value for scope in item.research_only],
    }


def _report_text(record: Mapping[str, Any]) -> str:
    """人が読む `report.md`（判定の値と識別子。指標の値は評価の成果物を参照する）。"""
    lines = [
        "# 最終検証の記録",
        "",
        f"- 許可の識別子: {record['permit_id']}",
        f"- 候補: {record['candidate']['experiment_name']}"
        f" v{record['candidate']['experiment_version']}"
        f"（実行番号 {record['candidate']['execution']}）",
        f"- 固定時点 T_fix: {record['t_fix']}、長さ L: {record['length_days']} 日",
        f"- 消費する範囲: [{record['consumption']['start']}, {record['consumption']['end']})",
        f"- 採点の始まり: {record['scoring_start']}",
        f"- 消費した partition: {len(record['targets'])}、"
        f"消費の commit: {record['consumption_commit']}",
        f"- 同じ実験の前の最終検証: {len(record['prior_final_validations'])} 回（表示だけ）",
        "",
        "## 判定",
        "",
    ]
    for variant, block in record["variants"].items():
        lines.append(
            f"- {variant}: {block['verdict']}（収益性・リスクの軸 {block['profitability']}、"
            f"証拠の軸 {block['evidence']}、run {block['run_id']}）"
        )
    lines.append(f"- 組の判定: {record['combined_verdict']['verdict']}")
    if record_schema_version(record) == RECORD_SCHEMA_VERSION_V5:
        lines.extend(["", "## 研究ポリシー第 5 版の条件（D09 §9.10.16）", ""])
        for variant, block in record["variants"].items():
            floors = block["interval_floors"]
            missed = sum(1 for item in floors if item["outcome"] != "MET")
            lines.append(
                f"- {variant}: 区間の損失の床 {len(floors)} 件のうち満たさない・値なし"
                f" {missed} 件、経路の条件 "
                + "、".join(f"{item['metric']} {item['outcome']}" for item in block["conditions"])
            )
        names: list[str] = []
        for block in record["variants"].values():
            names.extend(name for name in block["research_only_conditions"] if name not in names)
        lines.append(
            f"- 研究期間だけの条件（最終検証では当てない。結果を作らない）: {'、'.join(names)}"
        )
        lines.append("- 値は final_evaluation.json に書く（局面の表は出さない）")
    if record.get("spread_table_notes"):
        lines.extend(["", "## スプレッドの幅の表（仮定付き。D50 第6.3.1節）", ""])
        lines.extend(f"- {note}" for note in record["spread_table_notes"])
    lines.append("")
    lines.append("最終検証の結果も、実運用で利益が出ることの証明ではない（D09 §9.9 の規則 4）。")
    return "\n".join(lines) + "\n"
