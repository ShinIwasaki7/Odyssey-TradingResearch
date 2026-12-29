"""実験設定の書式 v2 の読込（D07 §18、2026-09-25 の人間の決定4・Q11・Q12）。

書式 v2（`schema_version: 2`）は、書式 v1 のキー（実行の本体）に次を足す（D07 §18.2）。

| キー | 何を書くか |
|---|---|
| `hypothesis` | 検証したい仮説（必須。空白だけは拒否） |
| `research_policy` | 研究ポリシーファイルの版参照 `{id, version}`（必須） |
| `strategy` | 戦略ファイルへのパス（必須。Q11 決定） |
| `environment` | 取引カレンダー・時間足定義・銘柄仕様の3つのパス（必須） |
| `delay_scenario` | 遅延シナリオ（任意。**書かないことだけが遅延なし**） |
| `evaluation` | 指標集合の版 `{metric_set_version}`（必須） |
| `search_plan` / `split` | `NONE`（単一実行）か、`{kind: GRID, max_trials, axes}` と `STANDARD` |
| `final_holdout` | 探索の実験では必須（`NONE` か `{interval, purpose}`）、単一実行では拒否 |
| `favored_regimes` | 任意。得意な局面の宣言（局面の名前の列。版 5 以上を指す探索だけ。D24 E12） |
| `swap_table` | 任意。スワップの値の版の参照 `{version_id, research_part_digest}`（D34 §5.1） |
| `spread_table` | 任意。幅の表の版の参照 `{version_id, research_part_digest}`（D50 第6.1節） |
| `baseline_definition` | 任意。事前登録の時点の基準の定義（探索だけ。D45 §5.2、A-3b） |

**幅の表の版の参照**（D50 第6.1節・決定 P8。実装 PR 2・PR 3）: スワップと同じく、実験設定の
最上位に `spread_table: {version_id, research_part_digest}` を書く（D50 の実装 PR 3 の確認ページの
答え 問い 1 = B）。書いた実験は費用の欄に固定の幅 `spread_offset` を書かない。読込は参照を実行の
本体（`RunBody.spread_table_ref`）に持たせ、費用モデルの幅を同じ参照の表の宣言にする。参照は
run の設定の欄（`RunConfig.spread_table_ref`）を通して `ConfigDigest` と run の識別子に入る
（書かない実験の識別子は変わらない）。探索の実験には照合 C9（`_require_spread_match`）を当てる。
単一実行の実験は照合しない（同じ答えの 問い 2 = A。スワップと同じ）。PR 2 の形（費用の欄の中の
`spread_table`）は知らない欄として拒否する（PR 3 の仮置き）。

**スワップの値の版の参照**（研究ポリシー第 6 版。D34 §4.2・§5、仮置き 3・4・8【決定】。実装
PR 6-1）: `swap_table` を書いた実験はスワップを計上する。読込は値の版の参照を実行の本体
（`RunBody.swap_table_ref`）に持たせ、費用モデルを `swap_modeled=True` にする（run を作るすべての
経路がここから取る）。探索の実験には照合 C8（`_require_swap_match`）を当てる。単一実行の実験は
照合しない。読込は `data/` を読まない（値の版が無い・承認前なら run の失敗。D34 §4.2）。
`swap_table` は実験設定の値として記録票の識別の入力 2 に入り、参照は `ConfigDigest` に入る
（書かない実験の識別子は変わらない）。

**事前登録の時点の基準の定義**（D45 §5.2、決定 A3-3 = B。実装 A-3b）: カードの事前登録の生成が、
生成の時点の現行の比較の基準の定義の名前と版を `baseline_definition` に写す。読込は
`SearchSetting.baseline_definition` に持たせ、基準との比べ（判定に使わない）がその版で鍵を作る。
実行の本体（`RunBody`）・`ConfigDigest`・`run_id` には入らない（記録票の識別の入力 2 には実験設定の
値として入る。`favored_regimes` と同じ）。単一実行の実験と `null` は拒否する。書かない実験の読込は
今までと同じ（比べは、定義があれば「出せない（事前登録の記録に版が無い）」。D45 §17.3）。

`search_plan` / `split` / `final_holdout` の語彙と拒否の正本は D09 §5・§6.1・§5.5 である。

**パスはリポジトリのルートディレクトリからの相対パス**で書く（D07 §18.2）。読込時に実体を読む。

**`id` / `version` / `hypothesis` / `research_policy` / `evaluation` / `search_plan` / `split` /
`final_holdout` は `ConfigDigest` に入らない**（D07 §18.2）。これらは `ExperimentConfig` に
載せず、本モジュールの読込結果 `ExperimentV2` の側に置く。実行の本体は書式 v1 と同じ関数
（`resolve_run_body`）で解決するので、同じ実行条件を書けば v1 と同じ `ConfigDigest` になる
（D07 §18.5）。

**読込時に拒否するもの**（D07 §18.6）: 未宣言キー・型不一致・`schema_version` が 1・2 以外、
空の仮説、探索計画・分割の誤り（D09 §5.5 の1〜7・10・11）、空の遅延規則・確率的遅延・負の
遅延、無い・読めないパス、この実装の持たない指標集合の版、`selection` / `acceptance` のキー
（評価基準は研究ポリシーの版で決まる。D07 §18.2 v2.9、D09 §5.5 の7・§7.6）、研究ポリシーの
版の登録簿に無い版・登録簿と中身や用途が食い違う版（D09 §10.9。Q8・Q33 決定）。研究ポリシーの
検査（D07 §20）と実行前のデータ能力検査（D06 §10.5）は読込では行わない。

**探索の実験**（D09 §5・§6.1。実装 PR 2）: `search_plan: {kind: GRID, max_trials, axes}` と
`split: STANDARD` と `final_holdout` を書き、`run_interval` は書かない。読込は軸の使用箇所と
パラメータを戦略ファイルと部品の契約から引いて値を `ParameterValue` に読み（D04 §7）、研究
ポリシー（版 3 以上。評価基準の群を持つ版だけ。D09 §5.5 の10）の期間分割の標準規則から fold を
生成し（`SplitSpec`）、`final_holdout` に検査4 を当てる。読込結果は `ExperimentV2.search`
（`SearchSetting`）に入る。探索の実験は**単一の run 区間を持たない**（`ExperimentV2.run_interval`
は `None`、実行の本体は区間を含まない `RunBody`）。評価範囲は研究ポリシーの期間分割の標準規則に
あり、各単位の実行区間は fold の選定区間・検証区間で、合成が単位ごとに `RunConfig` に入れる。
遅延規則の「どの足にも当たらない」検査は、各単位の実行区間に当てる（どれか1つの区間で見え方が
変われば受け付ける。D09 §6.2・§17.7.2 の6）。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Any, Final, Literal

from pydantic import Field

from odyssey_fx.app.config.baselines import BaselineDefinitionRef
from odyssey_fx.app.config.calendars import load_calendar, load_timeframes
from odyssey_fx.app.config.experiment import (
    NO_DELAY_REF,
    ExperimentConfig,
    RunBody,
    RunBodyModel,
    resolve_run_body,
    run_interval_of,
)
from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from odyssey_fx.app.config.models import StrictModel, require_schema_version, validate
from odyssey_fx.app.config.research_policy import (
    load_research_policy,
    load_research_policy_registry,
    research_policy_path,
    research_policy_registry_path,
    verify_registered,
)
from odyssey_fx.app.config.strategy_file import load_strategy_file
from odyssey_fx.app.config.strategy_parts import parameter_value_of, parse_series
from odyssey_fx.app.config.symbols import load_symbol_spec, symbol_spec_files
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId, SnapshotId
from odyssey_fx.common.refs import ContentDigest, PolicyRef, SnapshotRef
from odyssey_fx.common.symbol import Symbol, SymbolSpec
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.domain.experiment import (
    ROLE_CALENDAR,
    ROLE_EXPERIMENT,
    ROLE_RESEARCH_POLICY,
    ROLE_STRATEGY,
    ROLE_TIMEFRAMES,
)
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_V4_ADDED, MetricId, metric_ids_of
from odyssey_fx.evaluation.domain.policy_basis import (
    FixedComparisonBasis,
    PerSymbolComparisonBasis,
    PerSymbolComparisonBasisV6,
    PerSymbolComparisonBasisV7,
    PerSymbolPolicyBasis,
    PolicyBasis,
)
from odyssey_fx.evaluation.domain.regimes import RegimeLabel, favored_regimes_of
from odyssey_fx.evaluation.domain.research_policy import ResearchPolicy
from odyssey_fx.evaluation.domain.search import (
    ChangeKind,
    EvaluationStandard,
    EvaluationStandardV5,
    LineageSource,
    ParameterAxis,
    SearchPlan,
    SearchPlanKind,
    StandardPurpose,
    ValidationRuleV5,
)
from odyssey_fx.evaluation.domain.splits import (
    FinalHoldoutSpec,
    SplitKind,
    SplitSpec,
    check_final_holdout,
    split_spec_of,
)
from odyssey_fx.evaluation.domain.variant import Paired, Variant
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.schedule import (
    DelayRule,
    DelayScenario,
    FixedSeriesDelay,
    InjectedBarDelay,
    SeededRandomDelay,
    SeriesSchedule,
)
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.spread_table import SpreadTableRef
from odyssey_fx.marketdata.domain.swap_table import SwapTableRef
from odyssey_fx.marketdata.domain.timeframe_def import TimeframeDefinition
from odyssey_fx.strategy.catalog.registry import ComponentRegistry, ContractKey
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.duration import format_duration, parse_duration
from odyssey_fx.strategy.declarations.evaluation import OnBarClose
from odyssey_fx.strategy.declarations.refs import MarketDataRef

__all__ = [
    "FINAL_HOLDOUT_NONE",
    "SEARCH_PLAN_NONE",
    "SPLIT_NONE",
    "SUPPORTED_SCHEMA_VERSIONS",
    "TEXT_ROLES",
    "ExperimentEnvironment",
    "ExperimentV2",
    "LineageSetting",
    "ResearchPolicyRef",
    "SearchSetting",
    "experiment_schema_version",
    "experiment_v2_from_texts",
    "load_experiment_v2",
    "standard_metrics",
]

#: この実装が読む実験設定の形式版（D07 §18.5。v1 の読込は残す、Q12 決定）。
SUPPORTED_SCHEMA_VERSIONS: Final[frozenset[int]] = frozenset({1, 2})

#: 書式 v2 の版。
_SCHEMA_VERSION = 2

#: 段階4 で書ける探索計画・分割の語彙（D07 §18.2）。単一実行であることの明示であり、
#: 段階5 で D09 が語彙を足す。
SEARCH_PLAN_NONE: Final = "NONE"
SPLIT_NONE: Final = "NONE"

#: 最終検証を使わない探索の実験の `final_holdout`（D09 §6.1・§5.5 の11。省略は拒否）。
FINAL_HOLDOUT_NONE: Final = "NONE"

#: 書けば読込で拒否するキー（D07 §18.2 v2.9、D09 v0.2 §5.5 の7）。旧 Q3（実験ごとに選定規則と
#: 判定の条件を書く）の撤回により、評価基準は研究ポリシーの版が持つ。
_WITHDRAWN_STANDARD_KEYS: Final = ("selection", "acceptance")

#: 書式でも受け付けない遅延規則の区分（D03 §3.6、D07 §18.3）。
_SEEDED_RANDOM_DELAY: Final = "SEEDED_RANDOM_DELAY"


# --- 設定ファイルの形（Pydantic）--------------------------------------------


class _IntervalModel(StrictModel):
    start: str
    end: str


class _AxisModel(StrictModel):
    instance: str
    parameter: str
    values: list[bool | int | float | str]


class _SearchPlanModel(StrictModel):
    kind: str
    max_trials: int
    axes: list[_AxisModel]


class _FinalHoldoutModel(StrictModel):
    interval: _IntervalModel
    purpose: str


class _ResearchPolicyRefModel(StrictModel):
    id: str
    version: int


class _EnvironmentModel(StrictModel):
    calendar: str
    timeframes: str
    symbols: str


class _EvaluationModel(StrictModel):
    metric_set_version: int


class _FixedSeriesDelayModel(StrictModel):
    kind: Literal["FIXED_SERIES_DELAY"]
    series: str
    delay: str


class _InjectedBarDelayModel(StrictModel):
    kind: Literal["INJECTED_BAR_DELAY"]
    series: str
    bar_start: str
    delay: str


class _DelayScenarioModel(StrictModel):
    id: str
    version: int
    rules: list[
        Annotated[_FixedSeriesDelayModel | _InjectedBarDelayModel, Field(discriminator="kind")]
    ]


class _SnapshotsModel(StrictModel):
    standard: str
    candidate: str


class _LineageSourceModel(StrictModel):
    experiment_id: str
    execution: int


class _LineageModel(StrictModel):
    derived_from: str | _LineageSourceModel
    change_kinds: list[str]
    note: str


class _SwapTableModel(StrictModel):
    version_id: str
    research_part_digest: str


class _SpreadTableModel(StrictModel):
    version_id: str
    research_part_digest: str


class _BaselineDefinitionModel(StrictModel):
    definition: str
    definition_version: int


class _ExperimentV2Model(RunBodyModel):
    schema_version: int
    id: str
    version: int
    hypothesis: str
    snapshots: _SnapshotsModel | None = None
    conversion_snapshots: _SnapshotsModel | None = None
    #: スワップの値の版の参照（任意。書けば計上、書かなければ計上しない。D34 §5.1、仮置き 3
    #: 【決定】）。
    swap_table: _SwapTableModel | None = None
    #: 幅の表の版の参照（任意。書けば表を使い、費用の欄に固定の幅を書かない。D50 第6.1節、実装 PR 3
    #: の確認ページの答え 問い 1 = B）。
    spread_table: _SpreadTableModel | None = None
    lineage: _LineageModel | None = None
    research_policy: _ResearchPolicyRefModel
    strategy: str
    environment: _EnvironmentModel
    evaluation: _EvaluationModel
    search_plan: str | _SearchPlanModel
    split: str
    run_interval: _IntervalModel | None = None
    final_holdout: str | _FinalHoldoutModel | None = None
    delay_scenario: _DelayScenarioModel | None = None
    #: 得意な局面の宣言（任意。D24 §5.4・§8.1 の E12、仮置き 16）。
    favored_regimes: list[str] | None = None
    #: 事前登録の時点の比較の基準の定義（任意。探索だけ。判定に使わない。D45 §5.2、A-3b）。
    baseline_definition: _BaselineDefinitionModel | None = None


# --- 読込結果（外へ出る型）---------------------------------------------------


@dataclass(frozen=True, slots=True)
class ResearchPolicyRef:
    """研究ポリシーファイルの版参照（D07 §18.2・§20.2）。

    書式 v2 は版参照だけを持つ。ファイルの読込と検査は実験の記録票と研究ポリシーの実装
    （D07 §19・§20）が行う。
    """

    policy_id: str
    version: int


@dataclass(frozen=True, slots=True)
class LineageSetting:
    """探索の実験設定の系譜（D13 §7.1、D09 §10.10 の 2026-10-21 改訂。仮置き 9、実装 PR の仮置き
    56・65）。

    `derived_from` は元の実行（`NONE` と書けば `None`）。元の実行が台帳にあるかは、台帳を読む
    合成が確かめる（無ければ設定の誤り）。`note` は理由の文（台帳にはダイジェストだけを残す）。
    """

    derived_from: LineageSource | None
    change_kinds: tuple[ChangeKind, ...]
    note: str


@dataclass(frozen=True, slots=True)
class SearchSetting:
    """探索の実験の読込結果（D09 §5・§6.1・§10.2）。

    - `plan`: 解決済みの探索計画（軸は `(instance_id, parameter)` の昇順、値は書いた順）。
    - `split`: 研究ポリシーの期間分割の標準規則から生成した全 fold（`SplitSpec`）。
    - `final_holdout`: 最終検証の区間と目的。実験設定に `NONE` と書いたら `None`。
    - `standard`: 研究ポリシーの評価基準の群（版 3 以上）。
    - `snapshots`: 両組の snapshot（2026-10-21 改訂。D13-15 (a)、仮置き 24）。
    - `lineage`: 系譜（書かなければ `None`）。
    - `conversion_snapshots`: 両組の換算の snapshot（決済通貨が口座通貨と違う実験だけ。D06 v1.20 案
      §19.2、仮置き C1-2）。`snapshots` の同じ名前の組と対にする。
    - `favored_regimes`: 得意な局面の宣言（任意。書かなければ `None`。研究ポリシーの版 5 以上を
      指す実験だけが持てる。判定に使わない。D24 §5.4・§8.1 の E12、決定 141）。
    - `baseline_definition`: 事前登録の時点の比較の基準の定義の名前と版（任意。書かなければ
      `None`。基準との比べの鍵にだけ使い、判定に使わない。D45 §5.2、決定 A3-3、実装 A-3b）。
    """

    plan: SearchPlan
    split: SplitSpec
    final_holdout: FinalHoldoutSpec | None
    standard: EvaluationStandard
    snapshots: Paired[SnapshotRef]
    lineage: LineageSetting | None
    conversion_snapshots: Paired[SnapshotRef] | None = None
    favored_regimes: tuple[RegimeLabel, ...] | None = None
    baseline_definition: BaselineDefinitionRef | None = None


@dataclass(frozen=True, slots=True)
class ExperimentEnvironment:
    """`environment` の3つのパスから読んだもの（D07 §18.2）。

    パスそのものは識別に使わない（同じ内容を別の場所に置いても同じ実験である。D07 §18.2）。
    パスは人が辿るための記録として持つ。記録票の本文から組み立て直したとき（D07 §21.2 の
    手順3）はパスが無いので `None` である。
    """

    calendar: TradingCalendar
    timeframe_defs: Mapping[str, TimeframeDefinition]
    symbol_specs: Mapping[Symbol, SymbolSpec]
    calendar_path: Path | None
    timeframes_path: Path | None
    symbols_path: Path | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "timeframe_defs", MappingProxyType(dict(self.timeframe_defs)))
        object.__setattr__(self, "symbol_specs", MappingProxyType(dict(self.symbol_specs)))


@dataclass(frozen=True, slots=True)
class ExperimentV2:
    """書式 v2 の実験設定の読込結果（D07 §18）。

    `body` は書式 v1 と同じ解決済みの値のうち run 区間を除いたもの、`run_interval` は単一実行の
    実験に書いた run 区間で、2つを合わせた `experiment` が `ConfigDigest` の材料である。残りの
    項目は `ConfigDigest` に入らない（D07 §18.2）。

    実験の記録票（D07 §19.2）の材料も持つ。`policy` は読んだ研究ポリシー、`values` は実験
    設定の YAML を読み込んだ値（記録票の識別の入力 2 の元）、`texts` は役割名
    （`experiment` / `strategy` / `research_policy` / `calendar` / `timeframes`）から本文への
    対応、`symbol_texts` は読んだ銘柄仕様の本文である（記録票に入れるのは実行と換算に使う
    銘柄のものだけで、その選択は合成が行う）。

    `search` は探索の実験（`search_plan` / `split` が `NONE` でない）でだけ値を持つ（D09 §5・
    §6.1）。そのとき `search_plan` / `split` の文字列は `GRID` / `STANDARD` で、`run_interval` は
    `None` である。探索の実験は単一の run 区間を持たない（評価範囲は `search.standard.split.range`、
    各単位の実行区間は `search.split` の fold の区間。D09 §6.2）ので、`experiment` を引けば
    `ConfigError` になる。探索の経路は `body` を使う。
    """

    body: RunBody
    run_interval: Interval | None
    hypothesis: str
    research_policy: ResearchPolicyRef
    strategy_path: Path | None
    environment: ExperimentEnvironment
    metric_set_version: int
    search_plan: str
    split: str
    policy: ResearchPolicy
    values: Mapping[str, Any]
    texts: Mapping[str, str]
    symbol_texts: Mapping[Symbol, str]
    search: SearchSetting | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "values", _frozen(self.values))
        object.__setattr__(self, "texts", MappingProxyType(dict(self.texts)))
        object.__setattr__(self, "symbol_texts", MappingProxyType(dict(self.symbol_texts)))
        if (self.run_interval is None) == (self.search is None):
            raise ConfigError(
                "ExperimentV2 は単一実行なら run_interval だけを、探索なら search だけを持つ"
                "（D09 §6.2）"
            )

    @property
    def experiment(self) -> ExperimentConfig:
        """単一実行の実験の解決済みの値（`ConfigDigest` の材料。D06 §3）。

        探索の実験は単一の run 区間を持たないので拒否する（D09 §6.2・§17.7.2 の6）。
        """
        if self.run_interval is None:
            raise ConfigError(
                "探索の実験は単一の run 区間を持たない。評価範囲は研究ポリシーの期間分割の"
                "標準規則、各単位の実行区間は fold の区間である（D09 §6.2）"
            )
        return self.body.with_run_interval(self.run_interval)

    def body_of(self, variant: Variant) -> RunBody:
        """探索の実験の組ごとの実行の本体（snapshot だけが組で違う。D09 §6.2 の改訂）。"""
        if self.search is None:
            raise ConfigError("組ごとの実行の本体は探索の実験だけが持つ（D13-15 (a)）")
        conversion = self.search.conversion_snapshots
        return self.body.with_snapshot(
            self.search.snapshots.of(variant),
            None if conversion is None else conversion.of(variant),
        )


# --- 読込 -------------------------------------------------------------------


def experiment_schema_version(path: Path) -> int:
    """実験設定の形式版を読む（D07 §18.5 の「`schema_version` で分岐する」）。

    1・2 以外は拒否する（D07 §18.6 の1）。中身の検証は各版の読込が行う。
    """
    payload = load_yaml_mapping(path)
    version = payload["schema_version"]
    if isinstance(version, bool) or not isinstance(version, int):
        raise ConfigError(f"{path}: `schema_version` は整数で書くこと（{version!r}）")
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ConfigError(
            f"{path}: `schema_version` が {version} だが、この実装が読む実験設定の版は"
            f" {sorted(SUPPORTED_SCHEMA_VERSIONS)} である（未知の版は拒否する、D01 §10.1）"
        )
    return version


def _resolve_path(repo_root: Path, text: str, label: str, path: Path) -> Path:
    """リポジトリのルートディレクトリからの相対パスを実体の位置へ解決する（D07 §18.2）。

    絶対パスと、ルートディレクトリの外を指すパスは拒否する。ルートディレクトリの外を指せると、同じ
    設定ファイルが置き場所によって別のファイルを読むことになる。
    """
    relative = Path(text)
    if relative.is_absolute():
        raise ConfigError(
            f"{path}: `{label}` はリポジトリのルートディレクトリからの相対パスで書くこと"
            f"（{text!r}）"
        )
    root = repo_root.resolve()
    resolved = (root / relative).resolve()
    if not resolved.is_relative_to(root):
        raise ConfigError(
            f"{path}: `{label}` がリポジトリのルートディレクトリ {root} の外を指している"
            f"（{text!r}）"
        )
    if not resolved.exists():
        raise ConfigError(f"{path}: `{label}` が指す {resolved} が無い")
    return resolved


def _reject_unwritable_delay(payload: Mapping[str, Any], path: Path) -> None:
    """書式が受け付けない遅延の書き方を、理由の分かる形で先に拒否する（D07 §18.3・§18.6）。

    - `delay_scenario: null`: 遅延なしを表すのは**書かない形だけ**である。null も受けると
      同じ意味の書き方が2つになる。
    - 確率的遅延（`SEEDED_RANDOM_DELAY`）: D03 §3.6 のとおり初版では受け付けない。区分タグの
      検証に任せると「未知の区分」としか言えないので、理由をここで示す。
    """
    if "delay_scenario" not in payload:
        return
    scenario = payload["delay_scenario"]
    if scenario is None:
        raise ConfigError(
            f"{path}: `delay_scenario` に null は書けない。遅延なしは `delay_scenario` を"
            " 書かない形だけで表す（D07 §18.3）"
        )
    rules = scenario.get("rules") if isinstance(scenario, dict) else None
    if not isinstance(rules, list):
        return
    for index, rule in enumerate(rules):
        if isinstance(rule, dict) and rule.get("kind") == _SEEDED_RANDOM_DELAY:
            raise ConfigError(
                f"{path}: delay_scenario.rules[{index}]: 確率的遅延（{_SEEDED_RANDOM_DELAY}）は"
                " 初版では受け付けない（D03 §3.6、D07 §18.3）"
            )


def _delay_scenario_of(
    model: _DelayScenarioModel,
    timeframe_defs: Mapping[str, TimeframeDefinition],
    path: Path,
) -> DelayScenario:
    """遅延シナリオを型へ構築する（D03 §3.6、D07 §18.3）。

    遅延の期間は D04 §13.1 の `<正の整数><単位>` で書く（D07 §18.2）。この書き方は負の値も
    0 も書けないので、負の遅延は読込の時点で拒否される。規則の型も非負を構築時に検査する。

    遅延は戦略向けの公開時刻だけを動かす。執行系列に当てても約定の時刻は変わらない（D07
    §18.3、上位設計書 §4.7.12、D06 §6.4）。執行用データの可用性と戦略向けの公開遅延は別の
    ものなので、執行系列への遅延も受け付ける。
    """
    if not model.rules:
        raise ConfigError(
            f"{path}: `delay_scenario.rules` が空である。遅延なしは `delay_scenario` を"
            " 書かない形だけで表す（D07 §18.3）"
        )
    rules: list[FixedSeriesDelay | InjectedBarDelay] = []
    for index, rule in enumerate(model.rules):
        label = f"delay_scenario.rules[{index}]"
        try:
            series = parse_series(rule.series, timeframe_defs)
            delay = parse_duration(rule.delay)
            if isinstance(rule, _FixedSeriesDelayModel):
                rules.append(FixedSeriesDelay(series=series, delay=delay))
            else:
                rules.append(
                    InjectedBarDelay(
                        series=series, bar_start=UtcTime.parse(rule.bar_start), delay=delay
                    )
                )
        except (KernelValueError, ConfigError) as exc:
            raise ConfigError(f"{path}: {label} を読めない: {exc}") from exc
    normalized = [repr(_rule_declaration(rule)) for rule in rules]
    if len(set(normalized)) != len(normalized):
        raise ConfigError(f"{path}: `delay_scenario.rules` に同じ規則が2度書かれている")
    try:
        return DelayScenario(id=model.id, version=model.version, rules=tuple(rules))
    except KernelValueError as exc:
        raise ConfigError(f"{path}: 遅延シナリオを読めない: {exc}") from exc


def _series_the_run_reads(experiment: RunBody) -> frozenset[SeriesId]:
    """run が読む系列: 戦略が入力・起動条件で読む系列、執行系列、解像度階層の各段。"""
    found: set[SeriesId] = {
        experiment.execution_series,
        *experiment.execution_policy.resolution_hierarchy.levels,
    }
    for instance in experiment.strategy.components:
        for binding in instance.inputs.values():
            found.update(
                source.series for source in binding.sources if isinstance(source, MarketDataRef)
            )
        found.update(
            trigger.series
            for trigger in instance.evaluation.triggers
            if isinstance(trigger, OnBarClose)
        )
    return frozenset(found)


def _reject_rules_hitting_nothing(
    scenario: DelayScenario,
    experiment: RunBody,
    run_intervals: Sequence[Interval],
    calendar: TradingCalendar,
    timeframe_defs: Mapping[str, TimeframeDefinition],
    path: Path,
) -> None:
    """どの足にも当たらない遅延規則を読込時に拒否する（段階4 実装 PR 4 の仮置き）。

    当たらない規則は run を遅延なしと同じに動かすのに、遅延シナリオの版参照は遅延ありとして
    manifest と `run_id` に記録される（PR #45 のレビューで PR 4 へ送られた指摘）。読込の時点で
    設定ファイルだけから分かる2つを拒否する。

    - **run が読まない系列への規則**。遅延は戦略向けの公開時刻だけを動かすので、戦略が読まず、
      執行系列でも解像度階層の段でもない系列に当てても、何も変わらない。
    - **足の開始でない時刻への特定の足の遅延**（`INJECTED_BAR_DELAY`）。足の鍵は開始時刻との
      完全一致で引く（D03 §3.6）ので、時間足の整列とカレンダーで決まる足の開始でない時刻
      （例: 日足 NY17 の 21:00Z）はどの足にも当たらない。
    - **run の中での見え方を変えない足への特定の足の遅延**。通常の公開予定が run 区間の
      終わりより後の足と、遅らせた公開時刻が run 区間の始まりより前の足（PR #48 の Codex
      第2巡・第5巡）。
    - **他の規則に完全に覆われる規則**（`_reject_dominated_rules`。PR #48 の Codex 第5巡）。

    `run_intervals` は規則を当てる run 区間である。単一実行の実験は書いた run 区間1つ、探索の
    実験は各単位の実行区間（全 fold の選定区間と検証区間）で、**どれか1つの区間で見え方が
    変われば受け付け、どの区間でも変わらなければ拒否する**（評価範囲そのものには当てない。
    D09 §6.2・§17.7.2 の6）。

    snapshot に足が実在するかは読込では分からない（snapshot を開かない）。
    """
    read = _series_the_run_reads(experiment)
    for index, rule in enumerate(scenario.rules):
        label = f"delay_scenario.rules[{index}]"
        if not isinstance(rule, (FixedSeriesDelay, InjectedBarDelay)):  # pragma: no cover
            continue
        if rule.series not in read:
            raise ConfigError(
                f"{path}: {label} の系列 {rule.series} はこの run が読まない（戦略の入力・"
                "起動条件・執行系列・解像度階層のどれでもない）。当てても何も変わらないのに、"
                "遅延ありの run として記録される"
            )
        if isinstance(rule, InjectedBarDelay):
            definition = timeframe_defs[rule.series.timeframe.id]
            interval = definition.expected_interval(calendar, rule.bar_start)
            if interval is None or interval.start != rule.bar_start:
                raise ConfigError(
                    f"{path}: {label} の bar_start {rule.bar_start} は {rule.series} の足の開始"
                    "ではない（時間足の整列とカレンダーで決まる足の開始と一致しない、または休場）。"
                    "足は開始時刻との完全一致で引くので、この規則はどの足にも当たらない（D03 §3.6）"
                )
            # 足の開始であっても、その足の公開が run の中の判断に届かなければ遅延は何も
            # 変えない。(a) 通常の公開予定が run 区間の終わり**より後**の足は、遅延の有無に
            # かかわらず run の中で公開されない（遅延は非負。終わりちょうどの公開は終端の
            # 判断に届くので受け付ける。D03 §7.1）。(b) 遅らせた公開時刻が run 区間の始まり
            # **より前**の足は、遅延の有無にかかわらず run の最初の判断から見えている（始まり
            # ちょうどへ移る遅延は、始まりの公開の出来事を生むので受け付ける）。
            scheduled = SeriesSchedule(
                series=rule.series, timeframe_def=definition, calendar=calendar
            ).scheduled_at(interval.end)
            if all(
                scheduled > run_interval.end or scheduled + rule.delay < run_interval.start
                for run_interval in run_intervals
            ):
                shown = "、".join(f"{item.start}〜{item.end}" for item in run_intervals)
                raise ConfigError(
                    f"{path}: {label} の足（{rule.series} の {rule.bar_start} 始まり）は、遅延の"
                    f"有無にかかわらず run 区間（{shown}）の中での見え方が変わらない（公開が run"
                    " の終わりより後、または遅らせても run の始まりより前）。当てても何も変わら"
                    "ないのに、遅延ありの run として記録される"
                )
    _reject_dominated_rules(scenario, path)


def _reject_dominated_rules(scenario: DelayScenario, path: Path) -> None:
    """他の規則に完全に覆われる規則を拒否する（PR #48 の Codex 第5巡。仮置き 4 の拡張）。

    同じ足に複数の規則が当たると最大の遅延を採る（D03 §3.6。`DelayScenario.delay_for`）。
    そのため、ある規則が当たるすべての足に、それ以上の遅延を与える別の規則が当たるなら、
    その規則はどの足の公開時刻も変えない。覆う側は次の2通りだけである。

    - 同じ系列の系列全体の遅延（`FIXED_SERIES_DELAY`）で、遅延が同じかより長いもの。
    - 特定の足の遅延（`INJECTED_BAR_DELAY`）どうしで、同じ系列・同じ足の開始のもの。

    系列全体の遅延を特定の足の遅延が覆うことは無い（特定の足の遅延は1本にしか当たらない）。
    同じ規則の重複は `_delay_scenario_of` が先に拒否している。
    """
    rules = [
        rule for rule in scenario.rules if isinstance(rule, (FixedSeriesDelay, InjectedBarDelay))
    ]
    for index, rule in enumerate(rules):
        for other_index, other in enumerate(rules):
            if other_index == index or other.series != rule.series:
                continue
            covers = isinstance(other, FixedSeriesDelay) or (
                isinstance(rule, InjectedBarDelay)
                and isinstance(other, InjectedBarDelay)
                and other.bar_start == rule.bar_start
            )
            if not covers or other.delay < rule.delay:
                continue
            raise ConfigError(
                f"{path}: delay_scenario.rules[{index}] は rules[{other_index}] に覆われる"
                f"（同じ足に同じかより長い遅延が当たり、最大の遅延を採るので、この規則はどの足の"
                "公開時刻も変えない。D03 §3.6）。当てても何も変わらないのに、遅延ありの run"
                " として記録される"
            )


def _rule_declaration(rule: DelayRule) -> dict[str, str]:
    """遅延規則1件の正規形（書き方の揺れを除いた宣言）。"""
    if isinstance(rule, SeededRandomDelay):  # pragma: no cover - 読込が拒否済み
        raise ConfigError("確率的遅延は初版では受け付けない（D03 §3.6）")
    declaration = {
        "kind": (
            "FIXED_SERIES_DELAY" if isinstance(rule, FixedSeriesDelay) else "INJECTED_BAR_DELAY"
        ),
        "series": str(rule.series),
        "delay": format_duration(rule.delay),
    }
    if isinstance(rule, InjectedBarDelay):
        declaration["bar_start"] = str(rule.bar_start)
    return declaration


def _delay_rules_declaration(scenario: DelayScenario) -> list[dict[str, str]]:
    """遅延シナリオの版参照のダイジェストの材料（D07 §18.3）。

    規則の並びは意味を持たない（同じ足に複数の規則が当たれば最大の遅延を採る。D03 §3.6）
    ので、**正規形の文字列順に整列**して入れる。書いた順を入れると、同じ実行条件が並べ替え
    だけで別の `ConfigDigest` と `run_id` になる（D07 §18.5）。期間は `format_duration` の
    正規形（`120s` と `2m` は同じ）、時刻は UTC の正規形にする。規則の重複は
    `_delay_scenario_of` が拒否している。
    """
    return sorted((_rule_declaration(rule) for rule in scenario.rules), key=repr)


def _delay_ref_of(scenario: DelayScenario, path: Path) -> PolicyRef:
    """遅延シナリオの版参照（D07 §18.3）。

    **シナリオの id と版をそのまま載せ、ダイジェストは規則の正規形から作る**（戦略の参照
    `StrategyRef` と同じ作り方）。manifest の参照からどのシナリオかが読める。遅延なしの
    参照（`NO_DELAY_REF`）は書式 v1 と同じ値のまま変えない（D07 §18.5）。
    """
    try:
        return PolicyRef(
            policy_kind="delay",
            policy_id=scenario.id,
            version=scenario.version,
            digest=digest(_delay_rules_declaration(scenario)),
        )
    except KernelValueError as exc:
        raise ConfigError(
            f"{path}: 遅延シナリオの id と版は識別子として書くこと（小文字・数字・下線）: {exc}"
        ) from exc


# 記録票の `resolved_files` の役割名 `ROLE_*`（D07 §19.2）は `evaluation.domain.experiment` の定義を
# import する（D35 の PR 3-1）。

#: 本文から組み立て直すときに揃っていなければならない役割（銘柄仕様は別に渡す）。
TEXT_ROLES: Final = (
    ROLE_EXPERIMENT,
    ROLE_STRATEGY,
    ROLE_RESEARCH_POLICY,
    ROLE_CALENDAR,
    ROLE_TIMEFRAMES,
)


def _frozen(value: Any) -> Any:
    """YAML から読んだ値を、書き換えられない形（mapping の読み取り専用の写しと tuple）にする。"""
    if isinstance(value, Mapping):
        return MappingProxyType({key: _frozen(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_frozen(item) for item in value)
    return value


def _read_text(path: Path, label: str) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"`{label}` が指す {path} を読めない: {exc}") from exc


def _validated(
    payload: dict[str, Any], path: Path, metric_set_versions: Collection[int]
) -> _ExperimentV2Model:
    """書式 v2 の形と、読込時に拒否する値（D07 §18.6）を確かめる。"""
    for key in _WITHDRAWN_STANDARD_KEYS:
        if key in payload:
            raise ConfigError(
                f"{path}: `{key}` は書けない。評価基準は研究ポリシーの版で決まる（選定規則・判定の"
                "条件を実験ごとに書く経路は無い。D07 §18.2 v2.9、D09 §5.5 の7・§7.6）"
            )
    _reject_unwritable_delay(payload, path)
    if "swap_table" in payload and payload["swap_table"] is None:
        raise ConfigError(
            f"{path}: `swap_table` に null は書けない。スワップを計上しない実験は `swap_table` を"
            " 書かない形だけで表す（D34 §5.1）"
        )
    if "spread_table" in payload and payload["spread_table"] is None:
        raise ConfigError(
            f"{path}: `spread_table` に null は書けない。固定の幅の実験は `spread_table` を書かない"
            "形だけで表す（D50 第6.1節）"
        )
    cost = payload.get("cost_model")
    if isinstance(cost, Mapping) and "spread_table" in cost:
        # PR 2 の形（費用の欄の中の幅の表の版）は読み替えずに拒否し、直し方を案内する（D50 の実装
        # PR 3 の確認ページの答え 問い 1 = B・仮置き 16 = A）。
        raise ConfigError(
            f"{path}: `cost_model.spread_table` は書けない。幅の表の版は実験設定の最上位に"
            " `spread_table: {version_id, research_part_digest}` と書き、費用の欄には固定の幅も"
            "表の版も書かない（D50 第6.1節）"
        )
    if "baseline_definition" in payload and payload["baseline_definition"] is None:
        raise ConfigError(
            f"{path}: `baseline_definition` に null は書けない。事前登録の時点の基準の定義が無い"
            "実験は `baseline_definition` を書かない形だけで表す（D45 §5.2、実装 A-3b）"
        )
    model = validate(_ExperimentV2Model, payload, path)
    require_schema_version(model.schema_version, _SCHEMA_VERSION, path)

    if not model.hypothesis.strip():
        raise ConfigError(f"{path}: `hypothesis` が空である。検証したい仮説を書くこと（D07 §18.2）")
    _check_search_keys(model, payload, path)
    metric_set_version = model.evaluation.metric_set_version
    if metric_set_version not in metric_set_versions:
        raise ConfigError(
            f"{path}: 指標集合の版 {metric_set_version} の式はこの実装に無い。"
            f" この実装が持つのは {sorted(metric_set_versions)} である（D07 §18.6）"
        )
    return model


def _check_search_keys(model: _ExperimentV2Model, payload: Mapping[str, Any], path: Path) -> None:
    """探索計画・分割・最終検証・run 区間のキーの組み合わせ（D09 §5.5 の1・4〜6・11）。

    戦略と研究ポリシーを読まずに分かる拒否だけをここで当てる。軸と値の検査（§5.5 の2・3）、
    研究ポリシーの版（§5.5 の10）、`final_holdout` の区間（§6.1 の検査4）は `_search_setting_of`。
    """
    plan = model.search_plan
    if isinstance(plan, str) and plan != SEARCH_PLAN_NONE:
        raise ConfigError(
            f"{path}: `search_plan` が {plan!r} である。単一実行は `NONE`、探索は"
            " `{kind: GRID, max_trials, axes}` の形で書くこと（D09 §5.1・§5.5 の1）"
        )
    if not isinstance(plan, str) and plan.kind != SearchPlanKind.GRID.value:
        raise ConfigError(
            f"{path}: `search_plan.kind` が {plan.kind!r} である。段階5 の探索は格子"
            f" `{SearchPlanKind.GRID.value}` だけ（D09 §5.3・§5.5 の1。Q6 決定）"
        )
    if model.split not in (SplitKind.NONE.value, SplitKind.STANDARD.value):
        raise ConfigError(
            f"{path}: `split` が {model.split!r} である。書けるのは `NONE` か `STANDARD` だけで、"
            "fold の区間・長さ・purge は研究ポリシーの評価基準が決める（D09 §5.5 の5・§6.1）"
        )
    searching = not isinstance(plan, str)
    # snapshot の書式（2026-10-21 改訂。D07 §18.2、改訂 PR の仮置き 38 (a)、仮置き 24）。
    if searching:
        if "snapshot" in payload:
            raise ConfigError(
                f"{path}: 探索の実験には単数の `snapshot` を書けない。両組を"
                " `snapshots: {standard, candidate}` で書く（D07 §18.2 の 2026-10-21 改訂。"
                "D13-15 (a)）"
            )
        if model.snapshots is None:
            raise ConfigError(
                f"{path}: 探索の実験には `snapshots: {{standard, candidate}}` を書くこと"
                "（片方の組だけで実行する経路は無い。D13-15 (a)）"
            )
        if "conversion_snapshot" in payload:
            raise ConfigError(
                f"{path}: 探索の実験には単数の `conversion_snapshot` を書けない。両組を"
                " `conversion_snapshots: {standard, candidate}` で書く（D07 §18.2 の v2.17 案。"
                "D06 §19.2）"
            )
    else:
        if "conversion_snapshots" in payload:
            raise ConfigError(
                f"{path}: 単一実行の実験には `conversion_snapshots` を書けない。単数の"
                " `conversion_snapshot` を書く（D07 §18.2 の v2.17 案。D06 §19.2）"
            )
        if "snapshots" in payload:
            raise ConfigError(
                f"{path}: 単一実行の実験には `snapshots` を書けない。単数の `snapshot` を書く"
                "（改訂 PR の仮置き 38 (a)）"
            )
        if model.snapshot is None:
            raise ConfigError(f"{path}: 単一実行の実験には `snapshot` を書くこと（D07 §18.2）")
        if "lineage" in payload:
            raise ConfigError(
                f"{path}: `lineage`（系譜）は試行台帳に書く探索の実験だけに書ける"
                "（D13 §7.1。実装 PR の仮置き 65）"
            )
        if "favored_regimes" in payload:
            raise ConfigError(
                f"{path}: `favored_regimes`（得意な局面の宣言）は局面を表示する探索の実験だけに"
                "書ける（D24 §5.4・§8.1 の検査 E12）"
            )
        if "baseline_definition" in payload:
            raise ConfigError(
                f"{path}: `baseline_definition`（事前登録の時点の基準の定義）は基準との比べを作る"
                "探索の実験だけに書ける（D45 §5.2・§7.1、実装 A-3b）"
            )
    if searching != (model.split != SPLIT_NONE):
        raise ConfigError(
            f"{path}: `search_plan` と `split` の片方だけが `NONE` である。探索だけ・分割だけの"
            "実験は作らない（探索せずに分割するなら、1値の軸1本で書く。D09 §5.5 の4）"
        )
    if searching:
        if model.run_interval is not None:
            raise ConfigError(
                f"{path}: 探索の実験に `run_interval` は書けない。区間は研究ポリシーの標準規則から"
                "生成した fold が持つ（D09 §5.5 の6・§6.1）"
            )
        holdout = payload.get("final_holdout")
        if "final_holdout" not in payload or holdout is None:
            raise ConfigError(
                f"{path}: 探索の実験には `final_holdout` を書くこと。使わないなら `NONE` と書く"
                "（暗黙の既定値を置かない。D09 §5.5 の11・§6.1）"
            )
        if isinstance(model.final_holdout, str) and model.final_holdout != FINAL_HOLDOUT_NONE:
            raise ConfigError(
                f"{path}: `final_holdout` が {model.final_holdout!r} である。`NONE` か"
                " `{interval: {start, end}, purpose}` の形で書くこと（D09 §6.1）"
            )
        return
    if "final_holdout" in payload:
        raise ConfigError(
            f"{path}: 単一実行の実験（`search_plan: NONE`）に `final_holdout` は書けない"
            "（D09 §5.5 の11）"
        )
    if model.run_interval is None:
        raise ConfigError(f"{path}: 単一実行の実験には `run_interval` を書くこと（D07 §18.2）")


def _search_plan_of(
    model: _SearchPlanModel,
    strategy: StrategyDefinition,
    registry: ComponentRegistry,
    path: Path,
) -> SearchPlan:
    """探索計画を読む（D09 §5.1・§5.5 の1〜3）。

    軸の `(instance, parameter)` は戦略ファイルの使用箇所と、その部品の契約のパラメータから
    引く（戦略ファイルにパラメータの値が書かれていなくても、契約にあれば軸にできる）。値は契約の
    `ParameterSpec.value_type` に従って `ParameterValue` に読む（戦略ファイルの `parameters` と
    同じ規則。D04 §7）。無い使用箇所・無いパラメータ・型の合わない値は読込で拒否する（1つの
    誤記で全試行がコンパイル拒否として記録され、探索の結果に見えることを防ぐ。D09 §5.2）。
    """
    instances = {instance.instance_id: instance for instance in strategy.components}
    axes: list[ParameterAxis] = []
    for index, axis in enumerate(model.axes):
        label = f"search_plan.axes[{index}]"
        instance = instances.get(axis.instance)
        if instance is None:
            raise ConfigError(
                f"{path}: {label} の使用箇所 {axis.instance!r} は戦略に無い（D09 §5.5 の2）"
            )
        contract_ref = instance.contract_ref
        registration = registry.get(ContractKey(contract_ref.component_id, contract_ref.version))
        if registration is None:
            raise ConfigError(
                f"{path}: {label} の使用箇所 {axis.instance!r} の部品"
                f" {contract_ref.component_id} v{contract_ref.version} が登録されていない"
                "（パラメータの型を引けない。D09 §5.5 の2）"
            )
        spec = registration.contract.parameters.get(axis.parameter)
        if spec is None:
            raise ConfigError(
                f"{path}: {label} のパラメータ {axis.parameter!r} は使用箇所 {axis.instance!r} の"
                f"部品 {contract_ref.component_id} v{contract_ref.version} の契約に無い"
                "（D09 §5.5 の2）"
            )
        try:
            values = tuple(
                parameter_value_of(axis.parameter, spec.value_type.value, value)
                for value in axis.values
            )
            axes.append(
                ParameterAxis(instance_id=axis.instance, parameter=axis.parameter, values=values)
            )
        except (ConfigError, KernelValueError) as exc:
            raise ConfigError(f"{path}: {label} を読めない: {exc}") from exc
    try:
        return SearchPlan(kind=SearchPlanKind.GRID, axes=tuple(axes), max_trials=model.max_trials)
    except KernelValueError as exc:
        raise ConfigError(f"{path}: `search_plan` を読めない: {exc}") from exc


def _snapshot_ref(text: str, label: str, path: Path) -> SnapshotRef:
    try:
        return SnapshotRef(snapshot_id=SnapshotId(ContentDigest.sha256(text)))
    except KernelValueError as exc:
        raise ConfigError(
            f"{path}: `{label}` は承認済み snapshot の識別子（16進64文字）を書くこと: {exc}"
        ) from exc


def standard_metrics(standard: EvaluationStandard) -> tuple[MetricId, ...]:
    """研究ポリシーの評価基準が選定・条件に使う指標（重複を含みうる。書いた順）。

    実験の指標集合にこれらが無ければ読込で拒否する（`_require_metric_set`）。順 11 の仮説カードの
    生成のツールが、実験設定の `evaluation.metric_set_version` を選ぶのにも使う（D25 §3.8）。
    """
    used = [
        standard.selection.metric,
        *(item.metric for item in standard.selection.eligibility),
        *(item.metric for item in standard.validation.fold_floors),
        *(item.metric for item in standard.validation.aggregate),
        *(item.metric for item in standard.validation.path.conditions),
    ]
    validation = standard.validation
    if isinstance(validation, ValidationRuleV5):
        used.append(validation.loss_concentration.worst_fold_metric)
        used.extend(item.metric for item in validation.neighbor_floors.floors)
    return tuple(used)


def _require_metric_set(standard: EvaluationStandard, metric_set_version: int, path: Path) -> None:
    """研究ポリシーの選定・条件の指標が実験の指標集合にあること（実装 PR の仮置き 53）。

    版 3 の研究ポリシーの条件の指標 #20 は指標集合 v3 にしか無い（D07 §5.6）。指標集合に無い
    指標で選定・判定はできないので、読込で拒否する（設定の誤り）。
    """
    available = set(metric_ids_of(metric_set_version))
    if isinstance(standard, EvaluationStandardV5):
        # 検査 E11（D24 §8.1、仮置き 19）: 版 5 以上を指す探索の実験は指標集合 v4（#21〜#23 を
        # 持つ版）を使う。損失の床・集中の指標と割り引いた比率の材料（#23）が無ければ拒否。
        lacking = sorted(item.value for item in METRIC_SET_V4_ADDED if item not in available)
        if lacking:
            raise ConfigError(
                f"{path}: 研究ポリシーの版 5 以上を指す探索の実験は指標集合 4 を使う"
                f"（指標集合の版 {metric_set_version} には {lacking} が無い。D24 §8.1 の検査 E11）"
            )
    missing = sorted({item.value for item in standard_metrics(standard) if item not in available})
    if missing:
        raise ConfigError(
            f"{path}: 研究ポリシーの評価基準が使う指標 {missing} は指標集合の版"
            f" {metric_set_version} に無い。`evaluation.metric_set_version` を、その指標を持つ版"
            "（版 3 の研究ポリシーは指標集合 3）にすること（D07 §5.6。実装 PR の仮置き 53）"
        )


def _baseline_definition_of(model: _ExperimentV2Model, path: Path) -> BaselineDefinitionRef | None:
    """事前登録の時点の基準の定義（任意。D45 §5.2、決定 A3-3、実装 A-3b）。"""
    written = model.baseline_definition
    if written is None:
        return None
    try:
        return BaselineDefinitionRef(name=written.definition, version=written.definition_version)
    except ConfigError as exc:
        raise ConfigError(f"{path}: `baseline_definition` を読めない: {exc}") from exc


def _favored_regimes_of(
    model: _ExperimentV2Model, standard: EvaluationStandard, path: Path
) -> tuple[RegimeLabel, ...] | None:
    """得意な局面の宣言（任意。D24 §5.4・§8.1 の検査 E12、仮置き 16、決定 141）。

    局面は研究ポリシーの版 5 以上の `regimes` で定義されるので、それより前の版を指す実験には
    書けない。判定に使わない（記録票の識別の入力に入り、レポートの診断だけが読む）。
    """
    names = model.favored_regimes
    if names is None:
        return None
    if not isinstance(standard, EvaluationStandardV5):
        raise ConfigError(
            f"{path}: `favored_regimes` は局面を定義する研究ポリシーの版 5 以上を指す探索の実験"
            "だけが書ける（D24 §5.4・§8.1 の検査 E12）"
        )
    try:
        return favored_regimes_of(names, "favored_regimes")
    except KernelValueError as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def _require_basis_match(basis: PolicyBasis, snapshots: Paired[SnapshotRef], path: Path) -> None:
    """実験の両組の snapshot が研究ポリシーの前提の記録と役割ごとに一致すること（D13-16 (a)・
    仮置き 21。用途 STANDARD の版だけ）。"""
    expected = basis.snapshots
    for variant, ref in snapshots.items():
        if ref.snapshot_id != expected.of(variant):
            raise ConfigError(
                f"{path}: `snapshots.{variant.value}` が {ref.snapshot_id} だが、研究ポリシーの"
                f" 前提の記録 `basis.snapshots.{variant.value}` は {expected.of(variant)} である。"
                "共通基準の判定に使う版を指す探索の実験は、前提の記録の snapshot を役割ごとに"
                "そのまま使う（D13-16 (a)・仮置き 21、D07 §18.6 の 8）"
            )


def _require_comparison_match(fixed: FixedComparisonBasis, body: RunBody, path: Path) -> None:
    """実験設定の口座・リスク・費用・執行の値が研究ポリシーの比較の前提と一致すること
    （D13-21 (a)・仮置き 12・18、D07 §18.6 の 8。用途 STANDARD の版だけ）。"""
    spread = getattr(body.cost_model.spread_model, "offset", None)
    observed: dict[str, object] = {
        "account.currency": str(body.account.currency),
        "account.initial_balance": body.account.initial_balance.amount,
        "risk_policy.trial_risk_rate": body.risk_policy.trial_risk_rate,
        "risk_policy.account_risk_cap": body.risk_policy.account_risk_cap,
        "cost_model.spread_offset": None if spread is None else spread.value,
        "cost_model.commission_per_unit": body.cost_model.commission_per_unit.amount,
        "cost_model.entry_slippage": body.cost_model.entry_slippage.value,
        "cost_model.close_slippage": body.cost_model.close_slippage.value,
        "execution_policy.entry_delay_bars": body.execution_policy.entry_delay_bars,
        "execution_policy.adverse_fill_limits": tuple(
            sorted(
                (str(symbol), limit.value)
                for symbol, limit in body.execution_policy.adverse_fill_limits.items()
            )
        ),
    }
    expected: dict[str, object] = {
        "account.currency": fixed.currency,
        "account.initial_balance": fixed.initial_balance,
        "risk_policy.trial_risk_rate": fixed.trial_risk_rate,
        "risk_policy.account_risk_cap": fixed.account_risk_cap,
        "cost_model.spread_offset": fixed.spread_offset,
        "cost_model.commission_per_unit": fixed.commission_per_unit,
        "cost_model.entry_slippage": fixed.entry_slippage,
        "cost_model.close_slippage": fixed.close_slippage,
        "execution_policy.entry_delay_bars": fixed.entry_delay_bars,
        "execution_policy.adverse_fill_limits": fixed.adverse_fill_limits,
    }
    differing = [key for key in expected if observed[key] != expected[key]]
    if differing:
        details = "; ".join(
            f"{key}: 実験設定 {observed[key]} / 研究ポリシー {expected[key]}" for key in differing
        )
        raise ConfigError(
            f"{path}: 実験設定の値が研究ポリシーの比較の前提 `comparison_basis` と違う"
            f"（{details}）。"
            "共通基準の判定に使う版を指す探索の実験は、比較の前提の値をそのまま書く"
            "（D13-21 (a)・仮置き 12・18、D07 §18.6 の 8）"
        )


def _require_per_symbol_match(
    basis: PerSymbolPolicyBasis,
    fixed: PerSymbolComparisonBasis,
    snapshots: Paired[SnapshotRef],
    conversion: Paired[SnapshotRef] | None,
    body: RunBody,
    path: Path,
) -> None:
    """版 4 以上（通貨ごとの形）の照合 C1〜C7（D18 §3.3。用途 STANDARD の版だけ）。

    実験の執行系列の通貨で、研究ポリシーの通貨ごとの値を引いて照合する（仮置き 7）。

    - C1: 執行系列の通貨が研究ポリシーの通貨にある。
    - C2: `snapshots` がその通貨の basis の組と役割ごとに一致する（2 つが異なることは用途に
      よらず検査済み）。
    - C3: `conversion_snapshots` を書いた実験（円以外のペア）では、換算の snapshot の組と役割ごとに
      一致する。書くかどうかの規則（決済通貨が口座通貨と違えば必須、同じなら拒否）は
      `resolve_run_body` が検査済み（D06 §19.2 の C1-3）。
    - C4: 口座・リスク・1 単位の手数料・入場の遅延が共通の項目と一致する。
    - C5: スプレッド・入場の滑り・決済の滑りがその通貨の値と一致する。
    - C6: `adverse_fill_limits` がその通貨 1 つだけを持ち、その通貨の値と一致する。
    - C7: `conversion_policy` が共通の換算の決め事と一致する（8 通貨すべて。決定 36）。

    違えば設定の誤り（`ConfigError`）。理由に照合の番号と項目名を書く。
    """
    symbol = str(body.execution_series.symbol)
    pair = basis.snapshots_of(symbol)
    costs = fixed.costs_of(symbol)
    if pair is None or costs is None:
        listed = [item.symbol for item in basis.symbols]
        raise ConfigError(
            f"{path}: 照合 C1: 執行系列 `execution_series` の通貨 {symbol} は、研究ポリシーの"
            f" 前提の記録 `basis.symbols` の通貨 {listed} に無い（D18 §3.3）"
        )
    for variant, ref in snapshots.items():
        if ref.snapshot_id != pair.of(variant):
            raise ConfigError(
                f"{path}: 照合 C2: `snapshots.{variant.value}` が {ref.snapshot_id} だが、研究"
                f"ポリシーの前提の記録 `basis.symbols.{symbol}.{variant.value}` は"
                f" {pair.of(variant)} である（D18 §3.3、D13-16 (a)）"
            )
    if conversion is not None:
        for variant, ref in conversion.items():
            expected_ref = basis.conversion_snapshots.of(variant)
            if ref.snapshot_id != expected_ref:
                raise ConfigError(
                    f"{path}: 照合 C3: `conversion_snapshots.{variant.value}` が {ref.snapshot_id}"
                    " だが、研究ポリシーの換算の snapshot の組"
                    f" `basis.conversion_snapshots.{variant.value}` は {expected_ref} である"
                    "（D18 §3.3、仮置き 4）"
                )
    spread = getattr(body.cost_model.spread_model, "offset", None)
    # 研究ポリシーがこの通貨に幅の表を書いた（版 7 以上）ときは、幅は照合 C9 が見る（D50 第6.1節）。
    spread_checks: tuple[tuple[str, str, object, object], ...] = (
        ()
        if costs.spread_offset is None
        else (
            (
                "C5",
                "cost_model.spread_offset",
                None if spread is None else spread.value,
                costs.spread_offset,
            ),
        )
    )
    checks: tuple[tuple[str, str, object, object], ...] = (
        ("C4", "account.currency", str(body.account.currency), fixed.currency),
        (
            "C4",
            "account.initial_balance",
            body.account.initial_balance.amount,
            fixed.initial_balance,
        ),
        (
            "C4",
            "risk_policy.trial_risk_rate",
            body.risk_policy.trial_risk_rate,
            fixed.trial_risk_rate,
        ),
        (
            "C4",
            "risk_policy.account_risk_cap",
            body.risk_policy.account_risk_cap,
            fixed.account_risk_cap,
        ),
        (
            "C4",
            "cost_model.commission_per_unit",
            body.cost_model.commission_per_unit.amount,
            fixed.commission_per_unit,
        ),
        (
            "C4",
            "execution_policy.entry_delay_bars",
            body.execution_policy.entry_delay_bars,
            fixed.entry_delay_bars,
        ),
        *spread_checks,
        (
            "C5",
            "cost_model.entry_slippage",
            body.cost_model.entry_slippage.value,
            costs.entry_slippage,
        ),
        (
            "C5",
            "cost_model.close_slippage",
            body.cost_model.close_slippage.value,
            costs.close_slippage,
        ),
        (
            "C6",
            "execution_policy.adverse_fill_limits",
            tuple(
                sorted(
                    (str(item), limit.value)
                    for item, limit in body.execution_policy.adverse_fill_limits.items()
                )
            ),
            ((symbol, costs.adverse_fill_limit),),
        ),
        (
            "C7",
            "conversion_policy.pivot_currency",
            str(body.conversion_policy.pivot_currency),
            fixed.pivot_currency,
        ),
        (
            "C7",
            "conversion_policy.max_observation_skew",
            body.conversion_policy.max_observation_skew,
            timedelta(seconds=fixed.max_observation_skew_seconds),
        ),
    )
    differing = [
        f"照合 {check} {key}: 実験設定 {observed} / 研究ポリシー {expected}"
        for check, key, observed, expected in checks
        if observed != expected
    ]
    if differing:
        raise ConfigError(
            f"{path}: 実験設定の値が研究ポリシーの比較の前提 `comparison_basis`（通貨 {symbol}）と"
            f"違う（{'; '.join(differing)}）。共通基準の判定に使う版を指す探索の実験は、比較の"
            "前提の値をそのまま書く（D18 §3.3、D13-21 (a)、D07 §18.6 の 8）"
        )


def _require_swap_match(standard: EvaluationStandard, ref: SwapTableRef | None, path: Path) -> None:
    """照合 C8（D34 §4.2、仮置き 4【決定】。D34-1 (a)）。探索の実験だけに当てる。

    - 比較の前提にスワップの値の版（`swap`）を持つ版（第 6 版以上）で用途が `STANDARD`: 実験設定の
      `swap_table` は必須で、`version_id`・`research_part_digest` の 2 つが比較の前提と完全に一致
      する（後継の値の版は書けない。D34 §9.1）。
    - `swap` を持たない版（第 5 版以前）: `swap_table` を書けば拒否する（第 5 版以前に計上の有無を
      選べると比べられなくなる）。

    作り方（`early_period_method`）は研究の期間の部分のダイジェストに入る（D29 §3.6）ので、
    ダイジェストの一致で作り方も一致する。違えば設定の誤り（`ConfigError`）。理由に照合の番号と
    項目名と両方の値を書く。
    """
    fixed = standard.comparison_basis
    if not isinstance(fixed, PerSymbolComparisonBasisV6):
        if ref is not None:
            raise ConfigError(
                f"{path}: 照合 C8: この研究ポリシーの版はスワップの計上を比較の前提に持たない"
                "（`comparison_basis.swap` が無い。第 5 版以前）ので、探索の実験に `swap_table` を"
                "書けない（D34 §4.2、仮置き 4【決定】）"
            )
        return
    if standard.purpose is not StandardPurpose.STANDARD:
        return
    expected = fixed.swap.ref
    if ref is None:
        raise ConfigError(
            f"{path}: 照合 C8: 比較の前提にスワップの値の版を持つ版（第 6 版以上）を指す探索の"
            "実験は `swap_table: {version_id, research_part_digest}` を書く（研究ポリシー"
            f" `comparison_basis.swap` の値: version_id {expected.version_id}、research_part_digest"
            f" {expected.research_part_digest}。D34 §4.2、仮置き 4【決定】）"
        )
    differing = [
        f"照合 C8 swap_table.{name}: 実験設定 {getattr(ref, name)} / 研究ポリシー"
        f" {getattr(expected, name)}"
        for name in ("version_id", "research_part_digest")
        if getattr(ref, name) != getattr(expected, name)
    ]
    if differing:
        raise ConfigError(
            f"{path}: 実験設定のスワップの値の版が研究ポリシーの比較の前提"
            f" `comparison_basis.swap` と違う（{'; '.join(differing)}）。第 6 版を指す探索の実験は"
            "第 6 版に書いた 1 つの値の版だけを書く（D34-1 (a)、D34 §4.2）"
        )


def _require_spread_match(
    standard: EvaluationStandard, symbol: str, ref: SpreadTableRef | None, path: Path
) -> None:
    """照合 C9（D50 第6.1節・決定 P8。スワップの照合 C8 と同じ形。実装 PR 2）。

    探索の実験だけに当てる。

    - 通貨ごとの幅に幅の表の版を書ける版（第 7 版以上）で用途が `STANDARD`: 研究ポリシーがその
      通貨に `spread_table` を書いていれば、実験設定の `spread_table` は必須で、
      `version_id`・`research_part_digest` の 2 つが完全に一致する（第 7 版の形は全通貨が同じ表の
      版を指す。D50 v0.8 第6.1節の検査 E14）。
    - 第 6 版以前: `spread_table` を書けば拒否する（第 6 版以前に幅の形を選べると比べられなく
      なる）。

    `symbol` は執行系列の通貨。実験設定の 1 つの表の版を、研究ポリシーのその通貨の表の版と照らす
    （第 7 版は全通貨が同じ表の版を指すので、どの通貨と照らしても同じ。検査 E14。PR 3 の仮置き）。
    研究ポリシーにその通貨が無いときは照合 C1 に任せる。違えば設定の誤り
    （`ConfigError`）。理由に照合の番号と項目名と両方の識別子を書く（表の値は書かない）。
    """
    fixed = standard.comparison_basis
    if not isinstance(fixed, PerSymbolComparisonBasisV7):
        if ref is not None:
            raise ConfigError(
                f"{path}: 照合 C9: この研究ポリシーの版は通貨ごとの幅に幅の表の版を持たない"
                "（第 6 版以前）ので、探索の実験に `spread_table` を書けない"
                "（D50 第6.1節）"
            )
        return
    if standard.purpose is not StandardPurpose.STANDARD or fixed.costs_of(symbol) is None:
        return
    table = fixed.spread_table_of(symbol)
    if table is None:  # pragma: no cover - 第 7 版の形は全通貨が表（型が検査 E14 で強制している）
        raise ConfigError(f"{path}: 照合 C9: 研究ポリシーの通貨 {symbol} に幅の表の版が無い")
    expected = table.ref
    if ref is None:
        raise ConfigError(
            f"{path}: 照合 C9: 研究ポリシーは通貨 {symbol} に幅の表の版を書いているので、探索の"
            " 実験は `spread_table: {version_id, research_part_digest}` を書く（研究"
            f"ポリシーの値: version_id {expected.version_id}、research_part_digest"
            f" {expected.research_part_digest}。D50 第6.1節）"
        )
    differing = [
        f"照合 C9 spread_table.{name}: 実験設定 {getattr(ref, name)} / 研究ポリシー"
        f" {getattr(expected, name)}"
        for name in ("version_id", "research_part_digest")
        if getattr(ref, name) != getattr(expected, name)
    ]
    if differing:
        raise ConfigError(
            f"{path}: 実験設定の幅の表の版が研究ポリシーの比較の前提"
            f" `comparison_basis.symbols.{symbol}.spread_table` と違う（{'; '.join(differing)}）。"
            "探索の実験は研究ポリシーに書いた表の版だけを書く（D50 第6.1節・決定 P8）"
        )


def _execution_symbol(model: _ExperimentV2Model) -> str:
    """執行系列の文字列（`USDJPY/15m/bid`）の通貨（形の検査は実行の本体の解決が行う）。"""
    return model.execution_series.split("/", 1)[0]


def _swap_table_ref_of(model: _ExperimentV2Model, path: Path) -> SwapTableRef | None:
    """実験設定の `swap_table`（D34 §5.1、仮置き 3【決定】）。書かなければ `None`（計上しない）。"""
    written = model.swap_table
    if written is None:
        return None
    try:
        return SwapTableRef(
            version_id=written.version_id, research_part_digest=written.research_part_digest
        )
    except KernelValueError as exc:
        raise ConfigError(
            f"{path}: `swap_table` の version_id・research_part_digest は 16 進 64 文字（小文字）で"
            f"書くこと（D34 §5.1）: {exc}"
        ) from exc


def _spread_table_ref_of(model: _ExperimentV2Model, path: Path) -> SpreadTableRef | None:
    """実験設定の最上位の `spread_table`（D50 第6.1節。書かなければ `None`＝固定の幅）。"""
    written = model.spread_table
    if written is None:
        return None
    try:
        return SpreadTableRef(
            version_id=written.version_id, research_part_digest=written.research_part_digest
        )
    except KernelValueError as exc:
        raise ConfigError(
            f"{path}: `spread_table` の version_id・research_part_digest は 16 進 64 文字"
            f"（小文字）で書くこと（D50 第6.1節）: {exc}"
        ) from exc


def _lineage_of(model: _LineageModel | None, path: Path) -> LineageSetting | None:
    """系譜を読む（D13 §7.1。仮置き 9、実装 PR の仮置き 56）。"""
    if model is None:
        return None
    source: LineageSource | None = None
    if isinstance(model.derived_from, str):
        if model.derived_from != FINAL_HOLDOUT_NONE:
            raise ConfigError(
                f"{path}: `lineage.derived_from` は `NONE` か `{{experiment_id, execution}}` で"
                "書くこと（D13 §7.1）"
            )
    else:
        try:
            source = LineageSource(
                experiment_id=ExperimentId(ContentDigest.sha256(model.derived_from.experiment_id)),
                execution=model.derived_from.execution,
            )
        except KernelValueError as exc:
            raise ConfigError(f"{path}: `lineage.derived_from` を読めない: {exc}") from exc
    kinds: list[ChangeKind] = []
    for index, text in enumerate(model.change_kinds):
        try:
            kinds.append(ChangeKind(text))
        except ValueError:
            allowed = [item.value for item in ChangeKind]
            raise ConfigError(
                f"{path}: `lineage.change_kinds[{index}]` が {text!r} だが、書けるのは {allowed}"
                "（D13 §7.1）"
            ) from None
    if len(set(kinds)) != len(kinds):
        raise ConfigError(f"{path}: `lineage.change_kinds` に同じ種類が 2 つある")
    if source is not None and not kinds:
        raise ConfigError(
            f"{path}: 元の実行のある系譜は `lineage.change_kinds` を 1 つ以上書くこと（D13 §7.1）"
        )
    if not model.note.strip():
        raise ConfigError(f"{path}: `lineage.note`（変更の理由）が空である（D13 §7.1）")
    return LineageSetting(derived_from=source, change_kinds=tuple(kinds), note=model.note)


def _search_setting_of(
    model: _ExperimentV2Model,
    strategy: StrategyDefinition,
    registry: ComponentRegistry,
    policy: ResearchPolicy,
    path: Path,
    body: RunBody,
) -> SearchSetting:
    """探索の実験の探索計画・分割・最終検証を読む（D09 §5・§6.1・§5.5 の2・3・10）。

    2026-10-21 改訂: 両組の snapshot を読み、用途によらず 2 つが異なることを確かめ（実装 PR の
    仮置き 54）、研究ポリシーの評価基準が使う指標が実験の指標集合にあることを確かめる（仮置き
    53）。用途 `STANDARD` の版では、両組の snapshot と前提の記録の役割ごとの一致（D13-16 (a)・
    仮置き 21）と、比較の前提の一致（D13-21 (a)）も確かめる。どれも違えば設定の誤り。
    """
    plan_model = model.search_plan
    if isinstance(plan_model, str):  # pragma: no cover - 呼び出し側が探索の実験だけを渡す
        raise ConfigError(f"{path}: 探索の実験ではない")
    standard = policy.evaluation_standard
    if standard is None:
        raise ConfigError(
            f"{path}: 探索の実験は評価基準の群を持つ研究ポリシーの版（版 3 以上）しか指せない。"
            f" {policy.policy_id} v{policy.version} は評価基準を持たない"
            "（版 1・2 を指して評価基準を避ける経路を作らない。D09 §5.5 の10・§10.9）"
        )
    pair = model.snapshots
    if pair is None:  # pragma: no cover - `_check_search_keys` が拒否済み
        raise ConfigError(f"{path}: 探索の実験には `snapshots` を書くこと")
    snapshots = Paired(
        standard=_snapshot_ref(pair.standard, "snapshots.standard", path),
        candidate=_snapshot_ref(pair.candidate, "snapshots.candidate", path),
    )
    if snapshots.standard == snapshots.candidate:
        raise ConfigError(
            f"{path}: `snapshots.standard` と `snapshots.candidate` が同じ snapshot である。"
            "標準・候補の両組は別の snapshot を指す（用途によらない。実装 PR の仮置き 54）"
        )
    _require_metric_set(standard, model.evaluation.metric_set_version, path)
    conversion_pair = model.conversion_snapshots
    conversion = (
        None
        if conversion_pair is None
        else Paired(
            standard=_snapshot_ref(conversion_pair.standard, "conversion_snapshots.standard", path),
            candidate=_snapshot_ref(
                conversion_pair.candidate, "conversion_snapshots.candidate", path
            ),
        )
    )
    # 幅の表の照合 C9 を固定の幅の値の照合（C5）より先に当てる（表を書いた実験が第 6 版以前を指す
    # ときに、固定の幅の食い違いではなく表を書けないことを理由に出す。PR 3 の仮置き）。
    _require_spread_match(standard, _execution_symbol(model), body.spread_table_ref, path)
    if standard.purpose is StandardPurpose.STANDARD:
        basis = standard.basis
        fixed = standard.comparison_basis
        if isinstance(basis, PerSymbolPolicyBasis) and isinstance(fixed, PerSymbolComparisonBasis):
            _require_per_symbol_match(basis, fixed, snapshots, conversion, body, path)
        elif isinstance(basis, PolicyBasis) and isinstance(fixed, FixedComparisonBasis):
            _require_basis_match(basis, snapshots, path)
            _require_comparison_match(fixed, body, path)
        else:  # pragma: no cover - `EvaluationStandard` が組み合わせを強制している
            raise ConfigError(f"{path}: 研究ポリシーの前提の記録と比較の前提の形が食い違う")
    _require_swap_match(standard, body.swap_table_ref, path)
    plan = _search_plan_of(plan_model, strategy, registry, path)
    split = split_spec_of(standard.split)
    holdout: FinalHoldoutSpec | None = None
    if isinstance(model.final_holdout, _FinalHoldoutModel):
        written = model.final_holdout
        try:
            holdout = FinalHoldoutSpec(
                interval=Interval(
                    start=UtcTime.parse(written.interval.start),
                    end=UtcTime.parse(written.interval.end),
                ),
                purpose=written.purpose,
            )
            check_final_holdout(holdout, standard.split)
        except KernelValueError as exc:
            raise ConfigError(f"{path}: `final_holdout` を読めない: {exc}") from exc
    return SearchSetting(
        plan=plan,
        split=split,
        final_holdout=holdout,
        standard=standard,
        snapshots=snapshots,
        lineage=_lineage_of(model.lineage, path),
        # 要否の規則（決済通貨が違えば必須、同じなら拒否）は `resolve_run_body` が標準の組の値で
        # 検査済み（仮置き C1-3）。
        conversion_snapshots=conversion,
        favored_regimes=_favored_regimes_of(model, standard, path),
        baseline_definition=_baseline_definition_of(model, path),
    )


def _assemble(
    *,
    path: Path,
    payload: dict[str, Any],
    model: _ExperimentV2Model,
    texts: Mapping[str, str],
    labels: Mapping[str, Path],
    symbol_texts: Mapping[str, tuple[Path, str]],
    paths: tuple[Path | None, Path | None, Path | None, Path | None],
    registry: ComponentRegistry,
    policy_registry_path: Path | None,
    repo_root: Path | None,
) -> ExperimentV2:
    """読んだ本文から書式 v2 の読込結果を組み立てる。

    ファイルから読むときも、記録票の本文から読むときも同じ関数を通す。
    `policy_registry_path` を渡せば、研究ポリシーを読んだ直後に版の登録簿と照合する
    （D09 §10.9）。`repo_root` を渡せば、版 4 以上の研究ポリシーの前提のファイルを実ファイルと
    照合する（D18 §3.4）。記録票の本文から組み立て直すときはどちらも `None`（照合しない）。
    """
    calendar_path, timeframes_path, symbols_path, strategy_path = paths
    timeframe_defs = load_timeframes(labels[ROLE_TIMEFRAMES], text=texts[ROLE_TIMEFRAMES])
    specs: dict[Symbol, SymbolSpec] = {}
    for label, text in symbol_texts.values():
        spec = load_symbol_spec(label, text=text)
        if spec.symbol in specs:  # pragma: no cover - ファイル名と銘柄の一致を強制済み
            raise ConfigError(f"{label}: 銘柄 {spec.symbol} の仕様が2度現れる")
        specs[spec.symbol] = spec
    if not specs:
        raise ConfigError(f"{path}: 銘柄仕様（`*.yaml`）が1件も無い（D03 §9）")
    environment = ExperimentEnvironment(
        calendar=load_calendar(labels[ROLE_CALENDAR], text=texts[ROLE_CALENDAR]),
        timeframe_defs=timeframe_defs,
        symbol_specs=specs,
        calendar_path=calendar_path,
        timeframes_path=timeframes_path,
        symbols_path=symbols_path,
    )
    strategy = load_strategy_file(
        labels[ROLE_STRATEGY], registry, timeframe_defs, text=texts[ROLE_STRATEGY]
    )
    policy = load_research_policy(
        labels[ROLE_RESEARCH_POLICY],
        policy_id=model.research_policy.id,
        version=model.research_policy.version,
        text=texts[ROLE_RESEARCH_POLICY],
        repo_root=repo_root,
    )
    if policy_registry_path is not None:
        verify_registered(
            policy,
            load_research_policy_registry(policy_registry_path),
            registry_path=policy_registry_path,
        )

    if model.delay_scenario is None:
        delay_scenario = None
        delay_ref = NO_DELAY_REF
    else:
        delay_scenario = _delay_scenario_of(model.delay_scenario, timeframe_defs, path)
        delay_ref = _delay_ref_of(delay_scenario, path)

    body = resolve_run_body(
        model,
        payload,
        path,
        timeframe_defs,
        experiment_id=model.id,
        version=model.version,
        strategy=strategy,
        delay_scenario=delay_scenario,
        delay_ref=delay_ref,
        # 探索の実験は標準の組の snapshot で解決し、組ごとの本体は `ExperimentV2.body_of` で
        # snapshot だけを差し替える（2026-10-21 改訂。D09 §6.2 の改訂）。
        snapshot=None if model.snapshots is None else model.snapshots.standard,
        conversion_snapshot=None
        if model.conversion_snapshots is None
        else model.conversion_snapshots.standard,
        spread_table=_spread_table_ref_of(model, path),
    )
    swap_ref = _swap_table_ref_of(model, path)
    if swap_ref is not None:
        # 値の版の参照と費用モデルの計上の印を揃えて持たせる（run を作るすべての経路がこの本体から
        # `RunConfig.swap_table_ref` と `CostModel` を取る。D34 §5.2、仮置き 8【決定】）。
        body = body.with_swap_table(swap_ref)
    search: SearchSetting | None = None
    run_interval: Interval | None = None
    if isinstance(model.search_plan, str):
        if model.run_interval is None:  # pragma: no cover - `_check_search_keys` が拒否済み
            raise ConfigError(f"{path}: 単一実行の実験には `run_interval` を書くこと")
        run_interval = run_interval_of(model.run_interval.start, model.run_interval.end, path)
        run_intervals: tuple[Interval, ...] = (run_interval,)
    else:
        search = _search_setting_of(model, strategy, registry, policy, path, body)
        # 探索の実験の run 区間は各単位の実行区間（fold の選定区間・検証区間）だけである。
        # 評価範囲（`search.standard.split.range`）は run 区間として使わない（D09 §6.2）。
        # 連続口座の検証経路の区間の実行区間は検証区間をつないだもので、上の区間の和に入る。
        folds = search.split.folds
        units = (interval for fold in folds for interval in (fold.train, fold.validation))
        run_intervals = tuple(dict.fromkeys(units))
    if delay_scenario is not None:
        _reject_rules_hitting_nothing(
            delay_scenario, body, run_intervals, environment.calendar, timeframe_defs, path
        )
    return ExperimentV2(
        body=body,
        run_interval=run_interval,
        hypothesis=model.hypothesis,
        research_policy=ResearchPolicyRef(
            policy_id=model.research_policy.id, version=model.research_policy.version
        ),
        strategy_path=strategy_path,
        environment=environment,
        metric_set_version=model.evaluation.metric_set_version,
        search_plan=(
            model.search_plan if isinstance(model.search_plan, str) else model.search_plan.kind
        ),
        split=model.split,
        policy=policy,
        values=payload,
        texts=texts,
        # ファイル名（拡張子を除く）と銘柄の一致は `load_symbol_spec` が強制している。
        symbol_texts={symbol: symbol_texts[str(symbol)][1] for symbol in specs},
        search=search,
    )


def load_experiment_v2(
    path: Path,
    *,
    repo_root: Path,
    registry: ComponentRegistry,
    metric_set_versions: Collection[int],
) -> ExperimentV2:
    """書式 v2 の実験設定を読む（D07 §18）。

    `repo_root` はパス（戦略ファイル・環境の3つ・研究ポリシーファイル）を解決する基点。
    `metric_set_versions` はこの実装が式を持つ指標集合の版で、評価の実装から呼び出し側が渡す
    （`app.config` が評価の版を決め打ちしないため）。

    研究ポリシーは版参照 `{id, version}` から `configs/policies/research/<id>_v<version>.yaml`
    を読み（D07 §20.2）、読んだ直後に同じディレクトリの版の登録簿 `registry.yaml` と照合する
    （D09 §10.9。Q8 決定）。
    """
    if not path.is_file():
        raise ConfigError(f"設定ファイルが見つからない: {path}")
    experiment_text = _read_text(path, "--experiment")
    payload: dict[str, Any] = load_yaml_mapping(path, text=experiment_text)
    model = _validated(payload, path, metric_set_versions)

    calendar_path = _resolve_path(
        repo_root, model.environment.calendar, "environment.calendar", path
    )
    timeframes_path = _resolve_path(
        repo_root, model.environment.timeframes, "environment.timeframes", path
    )
    symbols_path = _resolve_path(repo_root, model.environment.symbols, "environment.symbols", path)
    strategy_path = _resolve_path(repo_root, model.strategy, "strategy", path)
    policy_path = research_policy_path(
        repo_root.resolve(), model.research_policy.id, model.research_policy.version
    )
    if not policy_path.is_file():
        raise ConfigError(
            f"{path}: 研究ポリシー {model.research_policy.id} v{model.research_policy.version}"
            f" のファイル {policy_path} が無い（D07 §20.2）"
        )
    if not symbols_path.is_dir():
        raise ConfigError(f"銘柄仕様のディレクトリが見つからない: {symbols_path}")

    labels = {
        ROLE_EXPERIMENT: path,
        ROLE_STRATEGY: strategy_path,
        ROLE_RESEARCH_POLICY: policy_path,
        ROLE_CALENDAR: calendar_path,
        ROLE_TIMEFRAMES: timeframes_path,
    }
    texts = {ROLE_EXPERIMENT: experiment_text}
    for role in TEXT_ROLES[1:]:
        texts[role] = _read_text(labels[role], role)
    symbol_texts = {
        file.stem: (file, _read_text(file, "environment.symbols"))
        for file in symbol_spec_files(symbols_path)
    }
    return _assemble(
        path=path,
        payload=payload,
        model=model,
        texts=texts,
        labels=labels,
        symbol_texts=symbol_texts,
        paths=(calendar_path, timeframes_path, symbols_path, strategy_path),
        registry=registry,
        policy_registry_path=research_policy_registry_path(repo_root.resolve()),
        repo_root=repo_root.resolve(),
    )


def experiment_v2_from_texts(
    texts: Mapping[str, str],
    symbol_texts: Mapping[str, str],
    *,
    registry: ComponentRegistry,
    metric_set_versions: Collection[int],
) -> ExperimentV2:
    """記録票が保存した本文から書式 v2 の読込結果を組み立てる（D07 §21.2 の手順3）。

    本文を**ファイルシステムへ書き戻さずに**、ファイルから読むときと同じ読込条件と検証を通す。
    `texts` は役割名から本文への対応（`TEXT_ROLES` がすべて要る）、`symbol_texts` は銘柄名から
    銘柄仕様の本文への対応。実験設定の本文にあるパス（`strategy` と `environment`）は使わない
    （パスは識別に入らない。D07 §19.2）。
    """
    missing = [role for role in TEXT_ROLES if role not in texts]
    if missing:
        raise ConfigError(f"記録票の本文に役割 {missing} が無い（D07 §19.2）")
    labels = {role: Path(f"resolved_files[{role}]") for role in TEXT_ROLES}
    path = labels[ROLE_EXPERIMENT]
    payload: dict[str, Any] = load_yaml_mapping(path, text=texts[ROLE_EXPERIMENT])
    model = _validated(payload, path, metric_set_versions)
    return _assemble(
        path=path,
        payload=payload,
        model=model,
        texts=texts,
        labels=labels,
        symbol_texts={
            name: (Path(f"{name}.yaml"), text) for name, text in sorted(symbol_texts.items())
        },
        paths=(None, None, None, None),
        registry=registry,
        policy_registry_path=None,
        repo_root=None,
    )
