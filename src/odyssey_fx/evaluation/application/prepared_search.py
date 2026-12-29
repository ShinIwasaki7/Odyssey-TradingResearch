"""探索の実験の 1 回分の入力（D09 §3・§10.2・§10.7）。

合成（`app`）が組み立て、実行（`run_experiment`・`search_execution`）と再現（`reproduction`）が読む。
記録票に固定した試行ごとの、コンパイル結果・単位の設定・予測の識別子を束ねる。
"""

from __future__ import annotations

from dataclasses import dataclass

from odyssey_fx.backtest.domain.policies import RunConfig
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.money import Money
from odyssey_fx.common.refs import CodeDigest, EnvDigest, LockDigest
from odyssey_fx.evaluation.domain.experiment import ExperimentManifest
from odyssey_fx.evaluation.domain.regimes import RegimeLabel
from odyssey_fx.evaluation.domain.search import TrialPlan, TrialUnitKey
from odyssey_fx.evaluation.domain.splits import SplitSpec
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.strategy.compiler.compiled import CompiledStrategy

__all__ = ["PreparedSearch", "PreparedTrial"]


def _keyed[ValueT](
    items: object, value_type: type[ValueT], label: str
) -> dict[TrialUnitKey, ValueT]:
    """`(TrialUnitKey, 値)` の組の列を、鍵の重複を拒否して辞書にする。"""
    if not isinstance(items, tuple) or not all(
        isinstance(item, tuple)
        and len(item) == 2
        and isinstance(item[0], TrialUnitKey)
        and isinstance(item[1], value_type)
        for item in items
    ):
        raise KernelValueError(f"{label} must hold (TrialUnitKey, {value_type.__name__}) pairs")
    mapping = dict(items)
    if len(mapping) != len(items):
        raise KernelValueError(f"{label} holds a unit twice")
    return mapping


@dataclass(frozen=True, slots=True)
class PreparedTrial:
    """探索の試行1つの実行の材料（D09 §3・§10.7）。

    - `plan`: 記録票の `TrialPlan`（割当・コンパイル結果の識別かコンパイル拒否・予測ダイジェスト）。
    - `compiled`: コンパイル結果。コンパイル拒否の試行は `None`（run を作らない。D09 §5.2）。
    - `run_configs`: 単位ごとの `RunConfig`（区間は fold の選定区間か検証区間。D09 §6.2）。
    - `expected_run_ids`: 単位ごとの予測 `RunId`（この実行の環境のダイジェストから。ADR-0006）。

    単位の集合は `plan.expected_config_digests` の鍵と同じで、各 `RunConfig` の `compiled_ref` は
    試行の `compiled_ref` と同じ（探索の run どうしで違うのは `compiled_ref` と `run_interval`
    だけ。D09 §6.2）。
    """

    plan: TrialPlan
    compiled: CompiledStrategy | None
    run_configs: tuple[tuple[TrialUnitKey, RunConfig], ...]
    expected_run_ids: tuple[tuple[TrialUnitKey, RunId], ...]

    def __post_init__(self) -> None:
        if not isinstance(self.plan, TrialPlan):
            raise KernelValueError("PreparedTrial.plan must be a TrialPlan")
        if self.compiled is not None and not isinstance(self.compiled, CompiledStrategy):
            raise KernelValueError("PreparedTrial.compiled must be a CompiledStrategy or None")
        configs = _keyed(self.run_configs, RunConfig, "PreparedTrial.run_configs")
        run_ids = _keyed(self.expected_run_ids, RunId, "PreparedTrial.expected_run_ids")
        units = {unit for unit, _ in self.plan.expected_config_digests}
        if set(configs) != units or set(run_ids) != units:
            raise KernelValueError(
                "PreparedTrial carries a RunConfig and an expected RunId for exactly the units"
                " whose config digest the manifest predicts (D09 §10.2)"
            )
        if (self.compiled is None) != (self.plan.compiled_ref is None):
            raise KernelValueError(
                "PreparedTrial.compiled is present exactly when the trial compiled (D09 §5.2)"
            )
        if self.compiled is not None and self.compiled.compiled_ref != self.plan.compiled_ref:
            raise KernelValueError("PreparedTrial.compiled does not match the trial's compiled_ref")
        if any(config.compiled_ref != self.plan.compiled_ref for config in configs.values()):
            raise KernelValueError(
                "every RunConfig of a trial carries the trial's compiled_ref (D09 §6.2)"
            )
        order = sorted(units, key=lambda unit: unit.order)
        object.__setattr__(self, "run_configs", tuple((unit, configs[unit]) for unit in order))
        object.__setattr__(self, "expected_run_ids", tuple((unit, run_ids[unit]) for unit in order))

    def run_config(self, unit: TrialUnitKey) -> RunConfig:
        """単位の `RunConfig`。無い単位は構造エラー。"""
        for key, value in self.run_configs:
            if key == unit:
                return value
        raise KernelValueError(f"the trial {self.plan.trial_index} has no unit {unit}")

    def expected_run_id(self, unit: TrialUnitKey) -> RunId:
        """単位の予測 `RunId`。無い単位は構造エラー。"""
        for key, value in self.expected_run_ids:
            if key == unit:
                return value
        raise KernelValueError(f"the trial {self.plan.trial_index} has no unit {unit}")


@dataclass(frozen=True, slots=True)
class PreparedSearch:
    """合成が組み立てた探索の実験の1回分の入力（D09 §3・§10.7）。

    D07 §3 の `PreparedExperiment` の項目のうち `run_config` / `compiled` / `expected_run_id` を
    `trials`（全試行の `PreparedTrial`。`trial_index` の昇順）に置き換えたもの。各試行の `plan` は
    記録票の `trials` の同じ番号の要素と同じ値でなければならない（記録票に固定した設定の run
    だけを行う）。環境の群は**この実行**のもの。
    """

    manifest: ExperimentManifest
    trials: tuple[PreparedTrial, ...]
    calendar: TradingCalendar
    code_digest: CodeDigest
    lock_digest: LockDigest
    env_digest: EnvDigest
    git_commit: str
    git_dirty: bool
    #: 得意な局面の宣言（実験設定の任意のキー `favored_regimes`。判定に使わない。決定 141、D24 の
    #: 仮置き 16）。宣言は実験設定の値として記録票の識別の入力と保存した実験設定の本文に入っている
    #: （実装 PR 4-1 の仮置き 10）。ここでは局面の成果物に写すために合成が渡す。
    favored_regimes: tuple[RegimeLabel, ...] | None = None

    def __post_init__(self) -> None:
        for label, expected in (
            ("manifest", ExperimentManifest),
            ("calendar", TradingCalendar),
            ("code_digest", CodeDigest),
            ("lock_digest", LockDigest),
            ("env_digest", EnvDigest),
        ):
            if not isinstance(getattr(self, label), expected):
                raise KernelValueError(f"PreparedSearch.{label} must be a {expected.__name__}")
        if not isinstance(self.git_commit, str) or not isinstance(self.git_dirty, bool):
            raise KernelValueError("PreparedSearch.git_commit/git_dirty must be str/bool")
        if not self.manifest.is_search:
            raise KernelValueError("PreparedSearch requires the manifest of a search experiment")
        if not isinstance(self.trials, tuple) or not all(
            isinstance(trial, PreparedTrial) for trial in self.trials
        ):
            raise KernelValueError("PreparedSearch.trials must be a tuple of PreparedTrial")
        if tuple(trial.plan for trial in self.trials) != self.manifest.trials:
            raise KernelValueError(
                "PreparedSearch.trials must follow the trials fixed in the manifest (D09 §10.2)"
            )
        favored = self.favored_regimes
        if favored is not None and (
            not isinstance(favored, tuple)
            or not favored
            or not all(isinstance(item, RegimeLabel) for item in favored)
            or getattr(self.manifest.evaluation_standard, "regimes", None) is None
        ):
            raise KernelValueError(
                "PreparedSearch.favored_regimes は局面を定義する研究ポリシー（版 5 以上）を指す"
                "探索の実験の局面の名前の列（D24 §8.1 の検査 E12）"
            )

    @property
    def split(self) -> SplitSpec:
        """記録票の期間分割（探索の記録票は必ず持つ）。"""
        split = self.manifest.split
        if not isinstance(split, SplitSpec):  # pragma: no cover - 記録票の構築時に検査済み
            raise KernelValueError("a search manifest carries its split")
        return split

    def initial_balance(self, variant: Variant) -> Money:
        """組の経路の最初の残高（実験設定の初期残高。独立口座の単位の `RunConfig` と同じ値）。"""
        for trial in self.trials:
            for unit, config in trial.run_configs:
                if unit.variant is variant:
                    return config.account.initial_balance
        raise KernelValueError("a search with a selected trial has a unit of every variant")
