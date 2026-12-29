"""実験の記録票（実験 manifest）と実験の結末記録（D07 §19、2026-09-25 の人間の決定4）。

1つの実験について、**実行の前に書いて以後書き換えない記録票**（`ExperimentManifest`）と、
**実行の後に書く結末記録**（`ExperimentOutcome`）の2つを残す（D07 §19.1）。

- 記録票は**事前固定の証拠**である。run より前に保存し、同じ版に別の内容を書くことを拒否する
  （研究ポリシーの検査 P3）。
- 結末記録は、記録票の識別子・`run_id`・評価の識別子・結果ダイジェスト・研究ポリシーの事後
  検査の結果を持ち、**記録票から結果へ辿る唯一の経路**である。

**記録票の識別子（`experiment_id`）の入力**は D07 §19.2 の「識別の入力」の4項目だけである
（`experiment_id_of`）。**パスと環境の群と予測した `RunId` は入れない**。パスを入れると同じ
内容を別の場所に置いただけで別の実験になり、環境の群を入れるとコードを1行直しただけで同じ
版が「別の内容」になって検査 P3 が事前固定の違反と誤判定する。

**探索の実験**（`search_plan` / `split` が `NONE` でない。D09 §10.2、D07 §19.2 v2.9）の記録票は、
`search_plan` / `split` に解決済みの `SearchPlan` / `SplitSpec` を持ち、`evaluation_standard`・
`final_holdout`・`trials`（全試行の `TrialPlan`）を足す。単数の `compiled_ref` /
`expected_config_digest` は `None`（試行ごとの値は `trials` にある）。事前検査は P1・P2・P6 に
試行数の検査 P7 を足した4件。**単一実行の実験の識別の入力は変えない**（足した項目はキーごと
省く）ので、段階4 で保存した実験を同じ版で再実行しても `experiment_id` は変わらない。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any, Final

from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId, RunId, SnapshotId
from odyssey_fx.common.refs import (
    CodeDigest,
    CompiledStrategyRef,
    ConfigDigest,
    ContentDigest,
    EnvDigest,
    LockDigest,
    PolicyRef,
    StrategyRef,
)
from odyssey_fx.evaluation.domain.research_policy import (
    ComplexityLimits,
    ComplexityMeasures,
    PolicyCheck,
    PolicyCheckResult,
)
from odyssey_fx.evaluation.domain.search import (
    EvaluationStandard,
    SearchOutcome,
    SearchPlan,
    SearchPlanKind,
    TrialPlan,
    trial_units,
)
from odyssey_fx.evaluation.domain.splits import (
    FinalHoldoutSpec,
    SplitKind,
    SplitSpec,
    split_spec_of,
)
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.evaluation.domain.variant import VARIANTS, Paired, Variant
from odyssey_fx.marketdata.domain.access import AccessClass

__all__ = [
    "EXPERIMENT_SCHEMA_VERSION",
    "all_allowed_partitions",
    "ExperimentManifest",
    "ExperimentOutcome",
    "ExperimentStatus",
    "BaselineComparisonDigest",
    "RegimeDigest",
    "TradeDiagnosticsDigest",
    "ResolvedFile",
    "SpreadTableMark",
    "experiment_id_of",
    "file_sha256",
    "identity_roles",
    "require_experiment_name",
]

#: 記録票の書式の版（実験設定の書式 v2 の解決済み内容。D07 §19.2 の `schema_version`）。
EXPERIMENT_SCHEMA_VERSION: Final = 2

#: 役割名（D07 §19.2 の `resolved_files`）。銘柄仕様は `symbol:<銘柄>`。
ROLE_EXPERIMENT: Final = "experiment"
ROLE_STRATEGY: Final = "strategy"
ROLE_RESEARCH_POLICY: Final = "research_policy"
ROLE_CALENDAR: Final = "calendar"
ROLE_TIMEFRAMES: Final = "timeframes"
ROLE_SYMBOL_PREFIX: Final = "symbol:"

_FIXED_ROLES: Final = frozenset(
    {ROLE_EXPERIMENT, ROLE_STRATEGY, ROLE_RESEARCH_POLICY, ROLE_CALENDAR, ROLE_TIMEFRAMES}
)

#: 実験の名前の字種。名前は保存先のディレクトリ名になる（D07 §19.1）ので、区切り文字・
#: `..`・空白を含む名前は受け付けない（ルートディレクトリの外や別の実験のディレクトリを
#: 指せないようにする）。
_EXPERIMENT_NAME: Final = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")

#: 16進 64 文字（SHA-256）。照合は `fullmatch`（`$` は末尾改行を許すため）。
_SHA256_HEX: Final = re.compile(r"[0-9a-f]{64}")


def require_experiment_name(name: object) -> str:
    """実験の名前が保存先のディレクトリ名として安全であることを確かめる。"""
    if not isinstance(name, str) or not _EXPERIMENT_NAME.fullmatch(name):
        raise KernelValueError(
            "the experiment name becomes a directory name under runs/experiments/ and must"
            f" match {_EXPERIMENT_NAME.pattern!r} (D07 §19.1), got {name!r}"
        )
    return name


def file_sha256(text: str) -> str:
    """本文（UTF-8）の SHA-256（16進 64 文字）。記録票の `resolved_files` の `sha256`。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _require_role(role: object) -> str:
    if not isinstance(role, str) or not role:
        raise KernelValueError("ResolvedFile.role must be a non-empty str")
    if role in _FIXED_ROLES:
        return role
    if role.startswith(ROLE_SYMBOL_PREFIX) and len(role) > len(ROLE_SYMBOL_PREFIX):
        return role
    raise KernelValueError(
        f"unknown role {role!r}; roles are {sorted(_FIXED_ROLES)} or"
        f" {ROLE_SYMBOL_PREFIX}<symbol> (D07 §19.2)"
    )


class ExperimentStatus(Enum):
    """1つの実験の終端3値（D07 §19.4）。"""

    #: 事前・事後の検査が合格し、run と評価が行われた。run や評価そのものの失敗は、それぞれの
    #: 状態（`RunStatus` / `EvaluationStatus`）が表す。
    COMPLETED = "COMPLETED"
    #: 事前検査で合格でないものがあった。run しない。
    REJECTED_BY_POLICY = "REJECTED_BY_POLICY"
    #: 事後検査で合格でないものがあった。成果物は残すが採用しない。
    FAILED_POST_RUN_CHECK = "FAILED_POST_RUN_CHECK"


@dataclass(frozen=True, slots=True)
class ResolvedFile:
    """解決済みの設定ファイル1件の本文と SHA-256（D07 §19.2 の `resolved_files`）。"""

    role: str
    text: str
    sha256: str

    def __post_init__(self) -> None:
        _require_role(self.role)
        if not isinstance(self.text, str):
            raise KernelValueError("ResolvedFile.text must be a str")
        if not isinstance(self.sha256, str) or not _SHA256_HEX.fullmatch(self.sha256):
            raise KernelValueError("ResolvedFile.sha256 must be 64 lowercase hex characters")

    @classmethod
    def of(cls, role: str, text: str) -> ResolvedFile:
        """本文から作る（SHA-256 はここで計算する）。"""
        return cls(role=role, text=text, sha256=file_sha256(text))

    @property
    def intact(self) -> bool:
        """本文の SHA-256 が記録された値と一致するか（本文だけの改変の検出に使う）。"""
        return file_sha256(self.text) == self.sha256


def identity_roles(files: Sequence[ResolvedFile]) -> tuple[tuple[str, str], ...]:
    """識別の入力 3（D07 §19.2）: 参照先ファイルの `(role, sha256)` を役割名の昇順に並べた列。

    役割 `experiment` の要素は入れない（実験設定の値が入力 2 として代わる）。
    """
    return tuple(sorted((item.role, item.sha256) for item in files if item.role != ROLE_EXPERIMENT))


#: 記録票が持つ事前検査（D07 §19.2 の `pre_run_checks`。P1・P2・P6 の全件）。
PRE_RUN_CHECKS: Final = frozenset(
    {
        PolicyCheck.HYPOTHESIS_PRESENT,
        PolicyCheck.RESEARCH_HISTORY_ONLY,
        PolicyCheck.COMPLEXITY_WITHIN_LIMITS,
    }
)
#: 探索の実験の記録票が持つ事前検査（D09 §10.2・§10.8。P1・P2・P6 と試行数の検査 P7）。
SEARCH_PRE_RUN_CHECKS: Final = PRE_RUN_CHECKS | {PolicyCheck.TRIAL_COUNT_WITHIN_LIMIT}

#: 単一実行の実験の `search_plan` / `split` の値（D07 §18.2。段階4 の書き方のまま）。
SINGLE_RUN_MARK: Final = "NONE"
#: 結末記録が持つ検査（D07 §19.3 の `outcome_checks`）。事前検査で止まった場合は P3 だけ、
#: それ以外は P3・P4・P5 の全件。
_REJECTED_OUTCOME_CHECKS: Final = frozenset({PolicyCheck.PREREGISTRATION_UNCHANGED})
_RUN_OUTCOME_CHECKS: Final = frozenset(
    {
        PolicyCheck.PREREGISTRATION_UNCHANGED,
        PolicyCheck.RUN_MATCHES_PREREGISTRATION,
        PolicyCheck.EVALUATION_RULE_MATCHES,
    }
)


def _require_checks(
    checks: object, required: frozenset[PolicyCheck], label: str
) -> tuple[PolicyCheckResult, ...]:
    """検査結果が、決められた検査を**ちょうど1件ずつ、全件**持つことを確かめる。

    欠けを許すと、空の事前検査が「全件合格」と読まれて run が始まる（D07 §19.2・§20.3）。
    検査ごとの時点は `PolicyCheckResult` が構築時に固定している。
    """
    if not isinstance(checks, tuple) or not all(
        isinstance(item, PolicyCheckResult) for item in checks
    ):
        raise KernelValueError(f"{label} must be a tuple of PolicyCheckResult")
    names = [item.check for item in checks]
    if len(set(names)) != len(names) or set(names) != required:
        raise KernelValueError(
            f"{label} must hold exactly one result for each of"
            f" {sorted(check.value for check in required)}, got"
            f" {[check.value for check in names]} (D07 §19.2・§19.3・§20.3)"
        )
    return checks


def _partitions(value: object, label: str) -> Mapping[str, AccessClass]:
    """許可 partition の対応を確かめ、キーの昇順の読み取り専用の写しにする。"""
    if not isinstance(value, Mapping) or not all(
        isinstance(key, str) and isinstance(item, AccessClass) for key, item in value.items()
    ):
        raise KernelValueError(f"{label} must map partition ids to AccessClass")
    return MappingProxyType(dict(sorted(value.items())))


def all_allowed_partitions(manifest: ExperimentManifest) -> Mapping[str, AccessClass]:
    """記録票の許可 partition（探索の実験は両組の和）。"""
    partitions = manifest.allowed_partitions
    if isinstance(partitions, Paired):
        merged = dict(partitions.standard)
        merged.update(partitions.candidate)
        return MappingProxyType(dict(sorted(merged.items())))
    return partitions


@dataclass(frozen=True, slots=True)
class ExperimentManifest:
    """実験の記録票（D07 §19.2 の表の項目すべて）。

    `allowed_partitions` は許可 partition（`PartitionId` の文字列）からアクセス分類への
    対応。`complexity` は計測値、`complexity_limits` は研究ポリシーの上限である。
    `pre_run_checks` は事前の段階（`PRE_RUN`）の検査 P1・P2・P6 の全件（探索の実験では P7 も）。
    保存時の検査 P3 は入れない（識別子と比べる検査なので、入れると循環する。D07 §19.2）。

    単一実行の実験では `search_plan` / `split` は文字列 `NONE`、`compiled_ref` /
    `expected_config_digest` は値を持ち、探索の項目（`evaluation_standard` / `final_holdout` /
    `trials`）は `None` か空。探索の実験では `search_plan` / `split` が解決済みの
    `SearchPlan` / `SplitSpec`、単数の `compiled_ref` / `expected_config_digest` は `None`、
    `evaluation_standard` と `trials` は値を持つ（D09 §10.2）。
    """

    experiment_id: ExperimentId
    experiment_name: str
    experiment_version: int
    schema_version: int
    hypothesis: str
    research_policy_ref: PolicyRef
    metric_set_version: int
    search_plan: str | SearchPlan
    split: str | SplitSpec
    resolved_files: tuple[ResolvedFile, ...]
    strategy_ref: StrategyRef
    compiled_ref: CompiledStrategyRef | None
    expected_config_digest: ConfigDigest | None
    #: 単一実行の実験は単数の snapshot。探索の実験は組の写像（2026-10-21 改訂。D07 §19.2・
    #: R-18 の (3)。改訂 PR の仮置き 38 (a)）。
    snapshot_id: SnapshotId | Paired[SnapshotId]
    allowed_partitions: Mapping[str, AccessClass] | Paired[Mapping[str, AccessClass]]
    complexity: ComplexityMeasures
    complexity_limits: ComplexityLimits
    pre_run_checks: tuple[PolicyCheckResult, ...]
    code_digest: CodeDigest
    lock_digest: LockDigest
    env_digest: EnvDigest
    git_commit: str
    git_dirty: bool
    evaluation_standard: EvaluationStandard | None = None
    final_holdout: FinalHoldoutSpec | None = None
    trials: tuple[TrialPlan, ...] = ()
    #: 換算の snapshot とその許可 partition（D07 §19.2 の v2.17 案。D06 v1.20 案 §19.2、人間の決定
    #: (23) (a)）。決済通貨が口座通貨と違う実験だけが持ち（探索の実験は組の写像）、円の実験では
    #: `None`（識別の入力にも入れない。既存の `experiment_id` を変えない）。
    conversion_snapshot_id: SnapshotId | Paired[SnapshotId] | None = None
    conversion_allowed_partitions: (
        Mapping[str, AccessClass] | Paired[Mapping[str, AccessClass]] | None
    ) = None

    def __post_init__(self) -> None:
        if not isinstance(self.experiment_id, ExperimentId):
            raise KernelValueError("ExperimentManifest.experiment_id must be an ExperimentId")
        require_experiment_name(self.experiment_name)
        for label in ("experiment_version", "schema_version", "metric_set_version"):
            value = getattr(self, label)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise KernelValueError(f"ExperimentManifest.{label} must be an int >= 1")
        if not isinstance(self.hypothesis, str):
            raise KernelValueError("ExperimentManifest.hypothesis must be a str")
        for label, expected in (
            ("research_policy_ref", PolicyRef),
            ("strategy_ref", StrategyRef),
            ("complexity", ComplexityMeasures),
            ("complexity_limits", ComplexityLimits),
            ("code_digest", CodeDigest),
            ("lock_digest", LockDigest),
            ("env_digest", EnvDigest),
        ):
            if not isinstance(getattr(self, label), expected):
                raise KernelValueError(f"ExperimentManifest.{label} must be a {expected.__name__}")
        if not isinstance(self.git_commit, str):
            raise KernelValueError("ExperimentManifest.git_commit must be a str")
        if self.is_search:
            self._check_search()
        else:
            self._check_single_run()
        if not isinstance(self.git_dirty, bool):
            raise KernelValueError("ExperimentManifest.git_dirty must be a bool")
        if not isinstance(self.resolved_files, tuple) or not all(
            isinstance(item, ResolvedFile) for item in self.resolved_files
        ):
            raise KernelValueError("ExperimentManifest.resolved_files must be a tuple")
        roles = [item.role for item in self.resolved_files]
        if len(set(roles)) != len(roles):
            raise KernelValueError("ExperimentManifest.resolved_files holds one file per role")
        missing = _FIXED_ROLES.difference(roles)
        if missing:
            raise KernelValueError(
                f"ExperimentManifest.resolved_files lacks the roles {sorted(missing)} (D07 §19.2)"
            )
        # 役割名の昇順に揃える（並びは意味を持たない。保存と読み戻しで同じ値になるように）。
        object.__setattr__(
            self, "resolved_files", tuple(sorted(self.resolved_files, key=lambda item: item.role))
        )
        if self.is_search:
            # 探索の実験は組の写像（2026-10-21 改訂。D07 §19.2、改訂 PR の仮置き 38 (a)）。
            if not isinstance(self.snapshot_id, Paired) or not isinstance(
                self.allowed_partitions, Paired
            ):
                raise KernelValueError(
                    "a search manifest holds the snapshot ids and the allowed partitions per"
                    " variant (D07 §19.2 の 2026-10-21 改訂)"
                )
            self.snapshot_id.require(SnapshotId, "ExperimentManifest.snapshot_id")
            if self.snapshot_id.standard == self.snapshot_id.candidate:
                raise KernelValueError(
                    "the standard and the candidate snapshots of a search must differ"
                    " (実装 PR の仮置き 54)"
                )
            object.__setattr__(
                self,
                "allowed_partitions",
                self.allowed_partitions.map(
                    lambda _, value: _partitions(value, "ExperimentManifest.allowed_partitions")
                ),
            )
        else:
            if not isinstance(self.snapshot_id, SnapshotId):
                raise KernelValueError("ExperimentManifest.snapshot_id must be a SnapshotId")
            if isinstance(self.allowed_partitions, Paired):
                raise KernelValueError("a single-run manifest has one set of allowed partitions")
            object.__setattr__(
                self,
                "allowed_partitions",
                _partitions(self.allowed_partitions, "ExperimentManifest.allowed_partitions"),
            )
        _require_checks(
            self.pre_run_checks,
            SEARCH_PRE_RUN_CHECKS if self.is_search else PRE_RUN_CHECKS,
            "ExperimentManifest.pre_run_checks",
        )
        self._check_conversion()

    def _check_conversion(self) -> None:
        """換算の snapshot と許可 partition は対で持つ（探索は組の写像。D07 §19.2 v2.17 案）。"""
        snapshot = self.conversion_snapshot_id
        partitions = self.conversion_allowed_partitions
        if (snapshot is None) != (partitions is None):
            raise KernelValueError(
                "ExperimentManifest.conversion_snapshot_id and .conversion_allowed_partitions"
                " are both present or both absent (D07 §19.2 の v2.17 案)"
            )
        if snapshot is None or partitions is None:
            return
        if self.is_search:
            if not isinstance(snapshot, Paired) or not isinstance(partitions, Paired):
                raise KernelValueError(
                    "a search manifest holds the conversion snapshot ids and their allowed"
                    " partitions per variant (D07 §19.2 の v2.17 案)"
                )
            snapshot.require(SnapshotId, "ExperimentManifest.conversion_snapshot_id")
            object.__setattr__(
                self,
                "conversion_allowed_partitions",
                partitions.map(
                    lambda _, value: _partitions(
                        value, "ExperimentManifest.conversion_allowed_partitions"
                    )
                ),
            )
            return
        if not isinstance(snapshot, SnapshotId) or isinstance(partitions, Paired):
            raise KernelValueError(
                "a single-run manifest holds one conversion snapshot id and one set of its"
                " allowed partitions"
            )
        object.__setattr__(
            self,
            "conversion_allowed_partitions",
            _partitions(partitions, "ExperimentManifest.conversion_allowed_partitions"),
        )

    @property
    def is_search(self) -> bool:
        """探索の実験の記録票か（`search_plan` が解決済みの `SearchPlan`。D09 §10.2）。"""
        return isinstance(self.search_plan, SearchPlan)

    def _check_single_run(self) -> None:
        """単一実行の実験の記録票（D07 §19.2 の段階4 の形）。"""
        if self.search_plan != SINGLE_RUN_MARK or self.split != SINGLE_RUN_MARK:
            raise KernelValueError(
                "a single-run manifest has search_plan and split NONE (D07 §18.2・§19.2)"
            )
        if not isinstance(self.compiled_ref, CompiledStrategyRef):
            raise KernelValueError("ExperimentManifest.compiled_ref must be a CompiledStrategyRef")
        if not isinstance(self.expected_config_digest, ConfigDigest):
            raise KernelValueError(
                "ExperimentManifest.expected_config_digest must be a ConfigDigest"
            )
        if self.evaluation_standard is not None or self.final_holdout is not None or self.trials:
            raise KernelValueError(
                "a single-run manifest carries no evaluation standard, final holdout or trials"
                " (D09 §10.2・§5.5 の11)"
            )

    def _check_search(self) -> None:
        """探索の実験の記録票（D09 §10.2）。"""
        plan = self.search_plan
        split = self.split
        if not isinstance(plan, SearchPlan) or plan.kind is not SearchPlanKind.GRID:
            raise KernelValueError("a search manifest holds a GRID SearchPlan (D09 §5.1)")
        if not isinstance(split, SplitSpec) or split.kind is not SplitKind.STANDARD:
            raise KernelValueError("a search manifest holds a STANDARD SplitSpec (D09 §5.5 の4)")
        if self.compiled_ref is not None or self.expected_config_digest is not None:
            raise KernelValueError(
                "a search manifest leaves the single compiled_ref / expected_config_digest None"
                " (the per-trial values are in trials. D09 §10.2)"
            )
        if not isinstance(self.evaluation_standard, EvaluationStandard):
            raise KernelValueError(
                "a search manifest carries the EvaluationStandard of research policy v3+"
                " (D09 §10.2・§5.5 の10)"
            )
        if split != split_spec_of(self.evaluation_standard.split):
            raise KernelValueError(
                "the folds of a search manifest are the ones generated from the split standard"
                " of its evaluation standard (D09 §6.1)"
            )
        if self.final_holdout is not None and not isinstance(self.final_holdout, FinalHoldoutSpec):
            raise KernelValueError("ExperimentManifest.final_holdout must be a FinalHoldoutSpec")
        trials = self.trials
        if not isinstance(trials, tuple) or not all(isinstance(t, TrialPlan) for t in trials):
            raise KernelValueError("ExperimentManifest.trials must be a tuple of TrialPlan")
        if [trial.trial_index for trial in trials] != list(range(plan.trial_count)):
            raise KernelValueError(
                f"a search manifest lists every enumerated trial in order: expected"
                f" {plan.trial_count} trials indexed from 0 (D09 §10.2)"
            )
        axes = [axis.key for axis in plan.axes]
        for trial in trials:
            if [(item[0], item[1]) for item in trial.assignment.values] != axes:
                raise KernelValueError(
                    f"the trial {trial.trial_index} does not assign exactly the search axes"
                )
            if trial.compiled and tuple(
                unit for unit, _ in trial.expected_config_digests
            ) != trial_units(len(split.folds), trial.trial_index):
                raise KernelValueError(
                    f"the compiled trial {trial.trial_index} must carry the expected config digest"
                    " of every train and validation unit of every fold (D09 §10.2)"
                )

    def file(self, role: str) -> ResolvedFile:
        """役割名で解決済みのファイルを引く。"""
        for item in self.resolved_files:
            if item.role == role:
                return item
        raise KernelValueError(f"the experiment manifest has no resolved file for {role!r}")

    def symbol_files(self) -> tuple[ResolvedFile, ...]:
        """銘柄仕様（役割 `symbol:<銘柄>`）のファイル。"""
        return tuple(
            item for item in self.resolved_files if item.role.startswith(ROLE_SYMBOL_PREFIX)
        )


#: 探索の実験で識別の入力 2 から取り除くキー（解決済みの形だけで入力 4 に入れる。D09 §10.2）。
_SEARCH_VALUE_KEYS: Final = ("search_plan", "split", "final_holdout")


def experiment_id_of(
    manifest: ExperimentManifest, experiment_values: Mapping[str, Any]
) -> ExperimentId:
    """記録票の識別子を計算する（D07 §19.2 の「識別の入力」）。

    `experiment_values` は実験設定の YAML を読み込んだ値（解決前の宣言の形）から、パスを持つ
    キー（`strategy` と `environment`）を**キーごと取り除いた** mapping である（入力 2）。
    取り除くのは本関数が行うので、呼び出し側は読み込んだ値をそのまま渡してよい。

    `manifest.experiment_id` そのもの・環境の群（コード・lock・環境のダイジェストと git の
    状態）・パス・予測した `RunId` は入れない（同節）。

    探索の実験では、入力 2 から `search_plan` / `split` / `final_holdout` のキーごと取り除き、
    入力 4 に解決済みの `SearchPlan` / `SplitSpec` / `FinalHoldoutSpec` / `EvaluationStandard` と
    `trials` を入れる（D09 §10.2、D07 §19.2 v2.9）。単一実行の実験ではこれらの項目をキーごと
    省き、段階4 と同じ入力のままにする。
    """
    if not isinstance(experiment_values, Mapping):
        raise KernelValueError("experiment_id_of requires the experiment config values")
    removed = _SEARCH_VALUE_KEYS if manifest.is_search else ()
    values = {
        key: value
        for key, value in experiment_values.items()
        if key not in ("strategy", "environment", *removed)
    }
    payload = {
        "experiment_name": manifest.experiment_name,
        "experiment_version": manifest.experiment_version,
        "schema_version": manifest.schema_version,
        "experiment_values": values,
        "referenced_files": [list(pair) for pair in identity_roles(manifest.resolved_files)],
        "hypothesis": manifest.hypothesis,
        "research_policy_ref": manifest.research_policy_ref,
        "metric_set_version": manifest.metric_set_version,
        "search_plan": manifest.search_plan,
        "split": manifest.split,
        "strategy_ref": manifest.strategy_ref,
        "compiled_ref": manifest.compiled_ref,
        "expected_config_digest": manifest.expected_config_digest,
        "snapshot_id": manifest.snapshot_id,
        "allowed_partitions": _partitions_payload(manifest.allowed_partitions),
        "complexity": manifest.complexity,
        "complexity_limits": manifest.complexity_limits,
        "pre_run_checks": list(manifest.pre_run_checks),
    }
    if manifest.is_search:
        payload["evaluation_standard"] = manifest.evaluation_standard
        payload["final_holdout"] = manifest.final_holdout
        payload["trials"] = list(manifest.trials)
    if manifest.conversion_snapshot_id is not None:
        # 決済通貨が口座通貨と違う実験だけ、換算の snapshot と許可 partition を識別の入力 4 に
        # 入れる（単一実行の実験でも入れる。D07 §19.2 の v2.17 案、D09 §10.2 の v0.7 案、仮置き
        # C1-1）。円の実験では項目ごと省き、既存の `experiment_id` を変えない。
        assert manifest.conversion_allowed_partitions is not None  # noqa: S101 - 対で持つ
        payload["conversion_snapshot_id"] = manifest.conversion_snapshot_id
        payload["conversion_allowed_partitions"] = _partitions_payload(
            manifest.conversion_allowed_partitions
        )
    return ExperimentId(digest(payload))


def _partitions_payload(
    partitions: Mapping[str, AccessClass] | Paired[Mapping[str, AccessClass]],
) -> object:
    """識別の入力の許可 partition（探索の実験は組の写像。D07 §19.2 の 2026-10-21 改訂）。"""
    if isinstance(partitions, Paired):
        return {
            variant.value: {key: access.value for key, access in value.items()}
            for variant, value in partitions.items()
        }
    return {partition: access.value for partition, access in partitions.items()}


@dataclass(frozen=True, slots=True)
class RegimeDigest:
    """組 1 つの局面の成果物（`search/regimes_<組>.json`）のダイジェスト（D24 §9.3、仮置き 15）。

    `digest` は局面の成果物の値（`regimes.RegimeReport`）の正規化エンコード（D02 §9.3）の sha256。
    レポートは成果物を読み、このダイジェストと照合してから表示する（判定には使わない）。
    """

    variant: Variant
    digest: ContentDigest

    def __post_init__(self) -> None:
        if not isinstance(self.variant, Variant):
            raise KernelValueError("RegimeDigest.variant must be a Variant")
        if not isinstance(self.digest, ContentDigest):
            raise KernelValueError("RegimeDigest.digest must be a ContentDigest")


@dataclass(frozen=True, slots=True)
class TradeDiagnosticsDigest:
    """組 1 つの取引の診断の成果物（`search/trade_diagnostics_<組>.json`）のダイジェスト。

    D44 §6.1。

    `digest` は診断の成果物の値（`trade_diagnostics.TradeDiagnosticsReport`）の正規化エンコード
    （D02 §9.3）の sha256。レポートは成果物を読み、このダイジェストと照合してから表示する（判定には
    使わない。D44 §5.1）。局面の成果物のダイジェスト（`RegimeDigest`）と同じ形。
    """

    variant: Variant
    digest: ContentDigest

    def __post_init__(self) -> None:
        if not isinstance(self.variant, Variant):
            raise KernelValueError("TradeDiagnosticsDigest.variant must be a Variant")
        if not isinstance(self.digest, ContentDigest):
            raise KernelValueError("TradeDiagnosticsDigest.digest must be a ContentDigest")


@dataclass(frozen=True, slots=True)
class BaselineComparisonDigest:
    """組 1 つの基準との比べの成果物（`search/baseline_comparison_<組>.json`）のダイジェスト。

    D45 §7.1。`digest` は成果物の値（`baseline_comparison.BaselineComparisonReport`）の正規化
    エンコード（D02 §9.3）の sha256。レポートは成果物を読み、このダイジェストと照合してから表示する
    （判定には使わない。決定 D45-8）。取引の診断の成果物のダイジェストと同じ形。
    """

    variant: Variant
    digest: ContentDigest

    def __post_init__(self) -> None:
        if not isinstance(self.variant, Variant):
            raise KernelValueError("BaselineComparisonDigest.variant must be a Variant")
        if not isinstance(self.digest, ContentDigest):
            raise KernelValueError("BaselineComparisonDigest.digest must be a ContentDigest")


_SPREAD_HEX64: Final = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class SpreadTableMark:
    """結末記録の仮定付きの印（D50 第14.4節。実装 PR 4 の確認ページ 2 回目の答え 2 = A）。

    幅の表を使った版の結末記録だけが持つ。`version_id` は表の版の全体の識別子（16 進 64 文字）、
    `fill_count` は表で幅を付けた約定の件数（単一実行はその run の件数、探索の実験は版の単位の
    run の合計。PR 4 の仮置き 15）。固定の幅の版の結末記録は持たない（キーも書かない）。
    """

    version_id: str
    fill_count: int

    def __post_init__(self) -> None:
        if not isinstance(self.version_id, str) or not _SPREAD_HEX64.fullmatch(self.version_id):
            raise KernelValueError("SpreadTableMark.version_id must be 64 lowercase hex characters")
        if (
            isinstance(self.fill_count, bool)
            or not isinstance(self.fill_count, int)
            or self.fill_count < 0
        ):
            raise KernelValueError("SpreadTableMark.fill_count must be a non-negative int")


@dataclass(frozen=True, slots=True)
class ExperimentOutcome:
    """実験の結末記録（D07 §19.3 の表の項目すべて）。

    `expected_run_id` と環境の群は**この実行**のもの（記録票の環境の群とは別の値でありうる）。
    `run_*` は run が行われた（または既存の成果物を再利用した）場合だけ、評価の3項目は評価が
    行われた場合だけ値を持つ。`outcome_checks` は保存時の検査 P3 と事後の検査 P4・P5 の全件
    （事前検査で止まった場合は P3 だけ）。`failed_checks` は `COMPLETED` でないときに合格で
    なかった研究ポリシーの検査（宣言順）で、`COMPLETED` なら空。

    **探索の実験の結末記録**（D09 §10.6、D07 §19.3 v2.7）は `expected_run_id` が `None` で、単数の
    run・評価の項目も終端の状態によらず `None`（単位ごとの値は試行記録と集約表にある）。
    `outcome_checks` は保存時の検査 P3 の1件だけ（P4・P5 は単位ごとに試行記録に置く）。`search`
    は `REJECTED_BY_POLICY` なら `None`、それ以外は `SearchOutcome`。`FAILED_POST_RUN_CHECK` の
    `failed_checks` には、どれか1つの単位で合格でなかった P4・P5 が検査名で入る。
    """

    experiment_id: ExperimentId
    status: ExperimentStatus
    expected_run_id: RunId | None
    code_digest: CodeDigest
    lock_digest: LockDigest
    env_digest: EnvDigest
    git_commit: str
    git_dirty: bool
    run_id: RunId | None
    run_status: RunStatus | None
    run_reused: bool | None
    run_evaluation_id: ContentDigest | None
    evaluation_status: EvaluationStatus | None
    result_digest: ContentDigest | None
    outcome_checks: tuple[PolicyCheckResult, ...]
    failed_checks: tuple[PolicyCheck, ...]
    search: SearchOutcome | None = None
    #: 組ごとの局面の成果物のダイジェスト（研究ポリシーの版 5 以上を指す探索の実験だけ。D24 §9.3 の
    #: 表 3、仮置き 15）。局面の成果物の中身は結末記録に入れない。それ以外の結末記録では空（記録の
    #: 形に項目を持たない）。
    regimes: tuple[RegimeDigest, ...] = ()
    #: 組ごとの取引の診断の成果物のダイジェスト（D44 §6.1、仮置き 8。取引の診断の実装の後に実行した
    #: 探索の実験だけ）。診断の中身は結末記録に入れない。それ以外の結末記録では空（記録の形に項目を
    #: 持たない）。
    trade_diagnostics: tuple[TradeDiagnosticsDigest, ...] = ()
    #: 組ごとの基準との比べの成果物のダイジェスト（D45 §7.1。基準との比べの実装の後に実行した、
    #: 基準の実験でない探索の実験だけ）。比べの中身は結末記録に入れない。それ以外の結末記録では空
    #: （記録の形に項目を持たない）。
    baseline_comparison: tuple[BaselineComparisonDigest, ...] = ()
    #: 幅の表を使った版の仮定付きの印（表の版と表で幅を付けた約定の件数。D50 第14.4節。実装 PR 4 の
    #: 確認ページ 2 回目の答え 2 = A）。固定の幅の版は `None`（記録の形に項目を持たない）。
    spread_table: SpreadTableMark | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.experiment_id, ExperimentId):
            raise KernelValueError("ExperimentOutcome.experiment_id must be an ExperimentId")
        if not isinstance(self.status, ExperimentStatus):
            raise KernelValueError("ExperimentOutcome.status must be an ExperimentStatus")
        if self.expected_run_id is not None and not isinstance(self.expected_run_id, RunId):
            raise KernelValueError("ExperimentOutcome.expected_run_id must be a RunId or None")
        for label, expected in (
            ("code_digest", CodeDigest),
            ("lock_digest", LockDigest),
            ("env_digest", EnvDigest),
        ):
            if not isinstance(getattr(self, label), expected):
                raise KernelValueError(f"ExperimentOutcome.{label} must be a {expected.__name__}")
        if not isinstance(self.git_commit, str) or not isinstance(self.git_dirty, bool):
            raise KernelValueError("ExperimentOutcome.git_commit/git_dirty must be str/bool")
        ran = (self.run_id, self.run_status, self.run_reused)
        if any(item is None for item in ran) and any(item is not None for item in ran):
            raise KernelValueError(
                "ExperimentOutcome.run_id / run_status / run_reused are set together (D07 §19.3)"
            )
        evaluated = (self.run_evaluation_id, self.evaluation_status, self.result_digest)
        if any(item is None for item in evaluated) and any(item is not None for item in evaluated):
            raise KernelValueError(
                "ExperimentOutcome.run_evaluation_id / evaluation_status / result_digest are set"
                " together (D07 §19.3)"
            )
        if self.run_evaluation_id is not None and self.run_id is None:
            raise KernelValueError("an evaluation needs a run (D07 §19.4)")
        if not isinstance(self.status, ExperimentStatus):  # pragma: no cover - 上で検査済み
            raise KernelValueError("ExperimentOutcome.status must be an ExperimentStatus")
        if not isinstance(self.regimes, tuple) or not all(
            isinstance(item, RegimeDigest) for item in self.regimes
        ):
            raise KernelValueError("ExperimentOutcome.regimes must be a tuple of RegimeDigest")
        variants = [item.variant for item in self.regimes]
        if variants and (
            not self.is_search or variants != sorted(set(variants), key=VARIANTS.index)
        ):
            raise KernelValueError(
                "ExperimentOutcome.regimes は探索の実験の組ごとに 1 つ、組の順に並べる（D24 §9.3）"
            )
        if not isinstance(self.trade_diagnostics, tuple) or not all(
            isinstance(item, TradeDiagnosticsDigest) for item in self.trade_diagnostics
        ):
            raise KernelValueError(
                "ExperimentOutcome.trade_diagnostics must be a tuple of TradeDiagnosticsDigest"
            )
        variants = [item.variant for item in self.trade_diagnostics]
        if variants and (
            not self.is_search or variants != sorted(set(variants), key=VARIANTS.index)
        ):
            raise KernelValueError(
                "ExperimentOutcome.trade_diagnostics は探索の実験の組ごとに 1 つ、組の順に並べる"
                "（D44 §6.1）"
            )
        if not isinstance(self.baseline_comparison, tuple) or not all(
            isinstance(item, BaselineComparisonDigest) for item in self.baseline_comparison
        ):
            raise KernelValueError(
                "ExperimentOutcome.baseline_comparison must be a tuple of BaselineComparisonDigest"
            )
        variants = [item.variant for item in self.baseline_comparison]
        if variants and (
            not self.is_search or variants != sorted(set(variants), key=VARIANTS.index)
        ):
            raise KernelValueError(
                "ExperimentOutcome.baseline_comparison は探索の実験の組ごとに 1 つ、組の順に並べる"
                "（D45 §7.1）"
            )
        if self.spread_table is not None and not isinstance(self.spread_table, SpreadTableMark):
            raise KernelValueError(
                "ExperimentOutcome.spread_table must be a SpreadTableMark or None"
            )
        if self.is_search:
            self._check_search()
        elif self.search is not None:
            raise KernelValueError(
                "a single-run outcome has no search part (D07 §19.3: search は探索の実験だけ)"
            )
        _require_checks(
            self.outcome_checks,
            _REJECTED_OUTCOME_CHECKS
            if self.status is ExperimentStatus.REJECTED_BY_POLICY or self.is_search
            else _RUN_OUTCOME_CHECKS,
            "ExperimentOutcome.outcome_checks",
        )
        if not isinstance(self.failed_checks, tuple) or not all(
            isinstance(item, PolicyCheck) for item in self.failed_checks
        ):
            raise KernelValueError("ExperimentOutcome.failed_checks must be a tuple of PolicyCheck")
        if (self.status is ExperimentStatus.COMPLETED) != (not self.failed_checks):
            raise KernelValueError(
                "ExperimentOutcome.failed_checks is empty exactly when the status is COMPLETED"
                " (D07 §19.3)"
            )
        if self.status is ExperimentStatus.REJECTED_BY_POLICY and self.run_id is not None:
            raise KernelValueError("an experiment rejected by the policy does not run (D07 §19.4)")
        if (
            not self.is_search
            and self.status is not ExperimentStatus.REJECTED_BY_POLICY
            and self.run_evaluation_id is None
        ):
            raise KernelValueError(
                "an experiment that passed the pre-run checks has a run and an evaluation"
                " (D07 §19.4)"
            )

    @property
    def is_search(self) -> bool:
        """探索の実験の結末記録か（単数の予測 `RunId` を持たない。D09 §10.6）。"""
        return self.expected_run_id is None

    def _check_search(self) -> None:
        """探索の実験の結末記録の形（D09 §10.6 の表、D07 §19.3 v2.7）。"""
        single = (
            self.run_id,
            self.run_status,
            self.run_reused,
            self.run_evaluation_id,
            self.evaluation_status,
            self.result_digest,
        )
        if any(item is not None for item in single):
            raise KernelValueError(
                "a search outcome leaves the single run / evaluation items None; the per-unit"
                " values are in the trial records (D09 §10.6)"
            )
        if self.status is ExperimentStatus.REJECTED_BY_POLICY:
            if self.search is not None:
                raise KernelValueError(
                    "a search rejected by the pre-run checks has no search part (D09 §10.6)"
                )
        elif not isinstance(self.search, SearchOutcome):
            raise KernelValueError("a search that ran carries its SearchOutcome (D09 §10.6)")
        if self.status is ExperimentStatus.FAILED_POST_RUN_CHECK and not set(
            self.failed_checks
        ) <= {PolicyCheck.RUN_MATCHES_PREREGISTRATION, PolicyCheck.EVALUATION_RULE_MATCHES}:
            raise KernelValueError(
                "the failed checks of a search that failed a post-run check are the unit checks"
                " P4・P5 (D09 §10.6)"
            )
