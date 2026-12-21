"""実験設定の読込（D01 §10.1、D06 §3・§9.3、D07 §8.3・§18、ADR-0018）。

1回の run を回すのに要る宣言を1つの YAML から読む。読むのは次の6群である。

| 群 | 何を決めるか |
|---|---|
| 識別 | 実験の id と版（成果物の説明に載せる） |
| 入力 | 承認済み snapshot の識別子、run 区間、執行系列、解像度階層、seed |
| 口座 | 口座の識別子・通貨・初期残高 |
| ポリシー | リスク・執行・費用・換算の4つ（D06 §7） |
| 戦略 | 部品の使用箇所・役割・入場方針・取引機会の同時保持（D04 §3） |
| 遅延 | 遅延シナリオの版参照（書式 v1 は遅延なしの1件） |

本モジュールは**書式 v1**（`schema_version: 1`）の読込と、書式 v1・v2 に共通する
「実行の本体」（入力・口座・ポリシーの群。D07 §18.2 の「同じ」の行）の解決を持つ。
書式 v2 の読込は `experiment_v2.py` にある。v1 と v2 で同じ実行条件を書けば、この共通部分を
通るので**同じ `ExperimentConfig`（したがって同じ `ConfigDigest`）へ解決する**（D07 §18.5）。

**`Decimal` になる値は文字列で書く**（ADR-0012）。浮動小数として書くと二進浮動小数の誤差が
入る。例外は部品パラメータの `FLOAT` 型で、これは D04 §7 が「価格・pips・比率は `FLOAT` と
単位の組で宣言する」と定めた値であり、`Price` への変換と丸めは D06 の境界が行う。

**Pydantic モデルはこの層の外へ出さない**（D01 §10.1）。外へ出るのは `strategy.declarations`
と `backtest.domain` の frozen dataclass だけである。系列の文字列（`USDJPY/1h/bid`）は
時間足の版を持たないので（D03 §3.1）、時間足定義の読込結果から版を解決する。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from odyssey_fx.app.config.models import StrictModel, require_schema_version, validate
from odyssey_fx.app.config.scalars import parse_duration, require_decimal
from odyssey_fx.app.config.strategy_parts import (
    ComponentModel,
    ConcurrencyModel,
    RolesModel,
    component_of,
    concurrency_of,
    output_ref_of,
    parse_series,
    required_output_ref,
)
from odyssey_fx.backtest.domain.account import AccountSpec
from odyssey_fx.backtest.domain.policies import (
    ConversionPolicy,
    CostModel,
    ExecutionPolicy,
    FixedSpread,
    ReferenceQuoteSource,
    ResolutionHierarchy,
    RiskPolicy,
    TimeTableSpread,
)
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import AccountId, SnapshotId
from odyssey_fx.common.money import CurrencyCode, Money, PriceOffset
from odyssey_fx.common.refs import ContentDigest, PolicyRef, SnapshotRef
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.schedule import DelayScenario
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.spread_table import SpreadTableRef
from odyssey_fx.marketdata.domain.swap_table import SwapTableRef
from odyssey_fx.marketdata.domain.timeframe_def import TimeframeDefinition
from odyssey_fx.strategy.catalog.registry import ComponentRegistry
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.entry_policy import EntryPolicy, ImmediateEntry
from odyssey_fx.strategy.declarations.opportunity import OpportunityValiditySpec

__all__ = [
    "NO_DELAY_REF",
    "ExperimentConfig",
    "RunBody",
    "RunBodyModel",
    "load_experiment",
    "parse_series",
    "policy_ref_of",
    "resolve_run_body",
    "run_interval_of",
    "spread_table_ref_of",
]

#: この実装が読む実験設定の形式版（D01 §10.1）。
_SCHEMA_VERSION = 1


# --- 設定ファイルの形（Pydantic）--------------------------------------------


class _IntervalModel(StrictModel):
    start: str
    end: str


class _AccountModel(StrictModel):
    account_id: str
    currency: str
    initial_balance: str


class _RiskModel(StrictModel):
    trial_risk_rate: str
    account_risk_cap: str


class _ExecutionModel(StrictModel):
    entry_valid_for: str
    close_valid_for: str
    adverse_fill_limits: dict[str, str]
    entry_delay_bars: int = 0
    reference_quote_source: Literal["EXECUTION_SERIES_LAST_CLOSE"] = "EXECUTION_SERIES_LAST_CLOSE"


class _SpreadTableModel(StrictModel):
    version_id: str
    research_part_digest: str


class _CostModel(StrictModel):
    commission_per_unit: str
    entry_slippage: str
    close_slippage: str
    #: 固定の幅。`spread_table` とどちらか 1 つだけを書く（D50 第6.1節。実装 PR 2）。
    spread_offset: str | None = None
    #: 幅の表の版の参照 `{version_id, research_part_digest}`（D50 第6.1節・決定 P8。実装 PR 2）。
    #: `cost_model` の宣言に入るので、費用の版参照（`policy_refs["cost"]`）のダイジェストを通して
    #: `ConfigDigest` と run の識別子に入る。表を使う実行の本体はエンジンの対応（D50 の実装 PR 3）
    #: まで作らない（`_cost_of` が拒否する）。
    spread_table: _SpreadTableModel | None = None


class _ConversionModel(StrictModel):
    pivot_currency: str
    max_observation_skew: str


class RunBodyModel(StrictModel):
    """書式 v1・v2 に共通する「実行の本体」のキー（D07 §18.2 の「同じ」の行）。

    書式ごとのモデルはこれを継承してキーを足す。共通のキーを1か所で宣言するので、v1 と
    v2 で同じキーの受理範囲がずれない。

    `run_interval` だけは書式ごとのモデルが宣言する。書式 v1 と単一実行の書式 v2 では必須、
    探索の書式 v2 では書けば拒否する（区間は fold が持つ。D09 §5.5 の6、D07 §18.2 v2.7）。

    `snapshot` は書式 v1 と単一実行の書式 v2 で必須、探索の書式 v2 では書けば拒否し、代わりに
    両組の `snapshots` を書く（2026-10-21 改訂。D07 §18.2、改訂 PR の仮置き 38 (a)）。省略の
    可否は書式ごとの読込が確かめる。

    `conversion_snapshot` は換算の snapshot（D07 §18.2 の v2.17 案、D06 v1.20 案 §19.2。仮置き
    C1-2・C1-3）。決済通貨が口座通貨と違う単一実行の実験で必須、同じ実験で書けば拒否する。探索の
    実験では書けば拒否し、代わりに両組の `conversion_snapshots` を書く。
    """

    snapshot: str | None = None
    conversion_snapshot: str | None = None
    execution_series: str
    resolution_hierarchy: list[str]
    account: _AccountModel
    risk_policy: _RiskModel
    execution_policy: _ExecutionModel
    cost_model: _CostModel
    conversion_policy: _ConversionModel
    seed: int = 0


class _StrategyModel(StrictModel):
    strategy_id: str
    version: int
    components: list[ComponentModel]
    roles: RolesModel
    opportunity_concurrency: ConcurrencyModel
    entry_policy: Literal["IMMEDIATE"] = "IMMEDIATE"


class _ExperimentModel(RunBodyModel):
    schema_version: int
    id: str
    version: int
    snapshot: str
    run_interval: _IntervalModel
    strategy: _StrategyModel


# --- 読込結果（外へ出る型）---------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExperimentConfig:
    """実験設定の読込結果（D06 §3 が「解決済みの値」と呼ぶもの）。

    `RunConfig` そのものを組み立てないのは、`RunConfig` が要求する `CompiledStrategyRef` が
    **コンパイル結果**であり、設定ファイルからは決まらないためである（D06 §3）。組み立ては
    合成（`app.composition`）が、戦略をコンパイルしたあとで行う。

    ポリシーの版参照（`PolicyRef`）は**宣言の内容ダイジェスト**から作る（`policy_ref_of`）。
    固定の文字列にすると、中身の違うポリシーが同じ参照を持ち、別の結果が同じ `RunId` を
    指してしまう。

    `delay_scenario` は書式 v2 の `delay_scenario` を書いたときだけ入る（D07 §18.3）。
    `None` は遅延なしであり、版参照 `policy_refs["delay"]` は `NO_DELAY_REF` になる。
    遅延を市場データへ当てるのは合成（`app.composition`）である（同節）。
    """

    experiment_id: str
    version: int
    snapshot_ref: SnapshotRef
    run_interval: Interval
    execution_series: SeriesId
    account: AccountSpec
    risk_policy: RiskPolicy
    execution_policy: ExecutionPolicy
    cost_model: CostModel
    conversion_policy: ConversionPolicy
    strategy: StrategyDefinition
    seed: int
    policy_refs: Mapping[str, PolicyRef]
    delay_scenario: DelayScenario | None = None
    #: 換算の snapshot（決済通貨が口座通貨と違う実験だけ。D06 v1.20 案 §19.2）。
    conversion_snapshot_ref: SnapshotRef | None = None
    #: スワップの値の版の参照（書式 v2 の `swap_table` を書いた実験だけ。D34 §5、仮置き 3・8
    #: 【決定】）。持つ実験は `cost_model.swap_modeled` が `True`。
    swap_table_ref: SwapTableRef | None = None
    #: 幅の表の版の参照（D50 第6.1節。実装 PR 3 の run の設定の欄の出どころ）。持つ実験は
    #: `cost_model.spread_model` が同じ参照の `TimeTableSpread`。どの読込が値を入れるかは、
    #: 実験設定の書き場所の答えの後に決める（D50 第0.3節の PR 3 の確認ページに持ち越す問い (1)）。
    spread_table_ref: SpreadTableRef | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "policy_refs", MappingProxyType(dict(self.policy_refs)))
        if self.delay_scenario is not None and not isinstance(self.delay_scenario, DelayScenario):
            raise ConfigError("ExperimentConfig.delay_scenario must be a DelayScenario or None")
        _require_swap_pairing(self.swap_table_ref, self.cost_model, "ExperimentConfig")
        _require_spread_pairing(self.spread_table_ref, self.cost_model, "ExperimentConfig")

    def policy_ref(self, kind: str) -> PolicyRef:
        """種別で版参照を引く（`risk` / `execution` / `cost` / `conversion` / `delay`）。"""
        ref = self.policy_refs.get(kind)
        if ref is None:  # pragma: no cover - 5種はすべて構築時に作る
            raise ConfigError(f"ポリシーの版参照 {kind!r} が実験設定から作られていない")
        return ref


@dataclass(frozen=True, slots=True)
class RunBody:
    """実行の本体のうち run 区間を除いたもの（D06 §3、D09 §6.2）。

    `ExperimentConfig` から `run_interval` だけを除いた値である。単一実行の実験は書いた
    run 区間を足して `ExperimentConfig` にする（`with_run_interval`）。探索の実験は単一の
    run 区間を持たない: 評価範囲は研究ポリシーの期間分割の標準規則にあり、各単位の実行区間は
    fold の選定区間・検証区間である（D09 §6.2、§17.7.2 の6）。両者を同じ `run_interval` の型に
    載せないために、この型を分けている。
    """

    experiment_id: str
    version: int
    snapshot_ref: SnapshotRef
    execution_series: SeriesId
    account: AccountSpec
    risk_policy: RiskPolicy
    execution_policy: ExecutionPolicy
    cost_model: CostModel
    conversion_policy: ConversionPolicy
    strategy: StrategyDefinition
    seed: int
    policy_refs: Mapping[str, PolicyRef]
    delay_scenario: DelayScenario | None = None
    #: 換算の snapshot（決済通貨が口座通貨と違う実験だけ。探索の実験では組ごとに差し替える）。
    conversion_snapshot_ref: SnapshotRef | None = None
    #: スワップの値の版の参照（書式 v2 の `swap_table` を書いた実験だけ。両組で同じ。D34 §5、
    #: 仮置き 3・8【決定】）。持つ実験は `cost_model.swap_modeled` が `True`。
    swap_table_ref: SwapTableRef | None = None
    #: 幅の表の版の参照（`ExperimentConfig.spread_table_ref` と同じ。両組で同じ。D50 第6.1節）。
    spread_table_ref: SpreadTableRef | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "policy_refs", MappingProxyType(dict(self.policy_refs)))
        if self.delay_scenario is not None and not isinstance(self.delay_scenario, DelayScenario):
            raise ConfigError("RunBody.delay_scenario must be a DelayScenario or None")
        _require_swap_pairing(self.swap_table_ref, self.cost_model, "RunBody")
        _require_spread_pairing(self.spread_table_ref, self.cost_model, "RunBody")

    def policy_ref(self, kind: str) -> PolicyRef:
        """種別で版参照を引く（`risk` / `execution` / `cost` / `conversion` / `delay`）。"""
        ref = self.policy_refs.get(kind)
        if ref is None:  # pragma: no cover - 5種はすべて構築時に作る
            raise ConfigError(f"ポリシーの版参照 {kind!r} が実験設定から作られていない")
        return ref

    def with_snapshot(
        self, snapshot_ref: SnapshotRef, conversion_snapshot_ref: SnapshotRef | None = None
    ) -> RunBody:
        """snapshot（と換算の snapshot）を差し替えた実行の本体（探索の実験の組ごとの本体。
        D09 §6.2 の改訂、D06 v1.20 案 §19.2 の組ごとの換算の snapshot）。"""
        return replace(
            self, snapshot_ref=snapshot_ref, conversion_snapshot_ref=conversion_snapshot_ref
        )

    def with_run_interval(self, run_interval: Interval) -> ExperimentConfig:
        """単一実行の実験設定にする（書いた run 区間を足す）。"""
        return ExperimentConfig(
            experiment_id=self.experiment_id,
            version=self.version,
            snapshot_ref=self.snapshot_ref,
            run_interval=run_interval,
            execution_series=self.execution_series,
            account=self.account,
            risk_policy=self.risk_policy,
            execution_policy=self.execution_policy,
            cost_model=self.cost_model,
            conversion_policy=self.conversion_policy,
            strategy=self.strategy,
            seed=self.seed,
            policy_refs=self.policy_refs,
            delay_scenario=self.delay_scenario,
            conversion_snapshot_ref=self.conversion_snapshot_ref,
            swap_table_ref=self.swap_table_ref,
            spread_table_ref=self.spread_table_ref,
        )

    def with_swap_table(self, ref: SwapTableRef) -> RunBody:
        """スワップを計上する実行の本体（値の版の参照と、費用モデルの計上の印を揃えて足す。
        D34 §5.2、仮置き 8【決定】）。"""
        return replace(
            self, swap_table_ref=ref, cost_model=replace(self.cost_model, swap_modeled=True)
        )


def _require_swap_pairing(ref: SwapTableRef | None, cost_model: CostModel, owner: str) -> None:
    """値の版の参照と費用モデルの計上の印が揃っていること（D34 §5.2、仮置き 8【決定】。`RunBacktest`
    が run の組み立てで確かめる条件を、実行の本体の時点でも崩さない）。"""
    if ref is not None and not isinstance(ref, SwapTableRef):
        raise ConfigError(f"{owner}.swap_table_ref must be a SwapTableRef or None")
    if cost_model.swap_modeled != (ref is not None):
        raise ConfigError(
            f"{owner}: the cost model must model swaps exactly when the body refers to a swap"
            " table version (D34 §5.2, D29 §5.4)"
        )


def _require_spread_pairing(ref: SpreadTableRef | None, cost_model: CostModel, owner: str) -> None:
    """幅の表の版の参照と費用モデルの幅が揃っていること（D50 第6.1節。`RunBacktest` が run の
    組み立てで確かめる条件を、実行の本体の時点でも崩さない。スワップと同じ形）。"""
    if ref is not None and not isinstance(ref, SpreadTableRef):
        raise ConfigError(f"{owner}.spread_table_ref must be a SpreadTableRef or None")
    model = cost_model.spread_model
    declared = model.ref if isinstance(model, TimeTableSpread) else None
    if declared != ref:
        raise ConfigError(
            f"{owner}: the cost model must use a time-table spread exactly when the body refers to"
            " a spread table version, and of the same version (D50 §6.1)"
        )


def policy_ref_of(kind: str, declaration: object) -> PolicyRef:
    """宣言されたポリシーの内容から版参照を作る（D02 §9.2、上位設計書 §4.7.15）。

    ダイジェストの対象は**設定ファイルに書かれた宣言そのもの**（文字列と整数の mapping）
    である。解決済みの値（`ExecutionPolicy` など）は期間（`timedelta`）を持ち、正規化
    エンコードは期間を符号化しないと決めている（D02 §9.3、2026-09-21 の決定）ため、値の
    側からはダイジェストを作れない。宣言はダイジェストできる型だけで書かれており、同じ
    宣言からは常に同じ参照が出る。固定の文字列にすると、中身の違うポリシーが同じ参照を
    持ち、別の結果が同じ `RunId` を指してしまう。
    """
    return PolicyRef(
        policy_kind=kind,
        policy_id=f"{kind}_v1",
        version=1,
        digest=digest(declaration),
    )


#: 遅延なしの版参照（D03 §7、D06 §9.3、D07 §18.3）。
#:
#: 書式 v1 は遅延なしの1件だけを持ち、書式 v2 は `delay_scenario` を書かない形だけで遅延
#: なしを表す。どちらも**この同じ値**にするので、検証戦略 A の設定を v2 へ書き換えても
#: `ConfigDigest` と `run_id` が変わらない（D07 §18.3・§18.5）。
NO_DELAY_REF: PolicyRef = policy_ref_of("delay", "NO_DELAY")


def _decimal(value: str, label: str) -> Decimal:
    return require_decimal(value, label)


def _account_of(model: _AccountModel) -> AccountSpec:
    try:
        currency = CurrencyCode(model.currency)
        return AccountSpec(
            account_id=AccountId(model.account_id),
            currency=currency,
            initial_balance=Money(
                _decimal(model.initial_balance, "account.initial_balance"), currency
            ),
        )
    except KernelValueError as exc:
        raise ConfigError(f"口座の宣言を読めない: {exc}") from exc


def _risk_of(model: _RiskModel) -> RiskPolicy:
    try:
        return RiskPolicy(
            trial_risk_rate=_decimal(model.trial_risk_rate, "risk_policy.trial_risk_rate"),
            account_risk_cap=_decimal(model.account_risk_cap, "risk_policy.account_risk_cap"),
        )
    except KernelValueError as exc:
        raise ConfigError(f"リスクのポリシーを読めない: {exc}") from exc


def _execution_of(model: _ExecutionModel, hierarchy: ResolutionHierarchy) -> ExecutionPolicy:
    try:
        limits = {
            Symbol(symbol): PriceOffset(
                _decimal(offset, f"execution_policy.adverse_fill_limits[{symbol!r}]")
            )
            for symbol, offset in model.adverse_fill_limits.items()
        }
        return ExecutionPolicy(
            adverse_fill_limits=limits,
            entry_valid_for=parse_duration(
                model.entry_valid_for, "execution_policy.entry_valid_for"
            ),
            close_valid_for=parse_duration(
                model.close_valid_for, "execution_policy.close_valid_for"
            ),
            resolution_hierarchy=hierarchy,
            entry_delay_bars=model.entry_delay_bars,
            reference_quote_source=ReferenceQuoteSource(model.reference_quote_source),
        )
    except KernelValueError as exc:
        raise ConfigError(f"執行のポリシーを読めない: {exc}") from exc


def spread_table_ref_of(model: _CostModel, label: str) -> SpreadTableRef | None:
    """`cost_model` の幅の書き方を確かめ、幅の表の版の参照を返す（固定の幅なら `None`）。

    `spread_offset`（固定の幅）と `spread_table`（幅の表の版）はどちらか 1 つだけを書く
    （D50 第6.1節。実装 PR 2 の仮置き）。綴りの誤りは設定の誤り。
    """
    if (model.spread_offset is None) == (model.spread_table is None):
        raise ConfigError(
            f"{label}: `cost_model` には固定の幅 `spread_offset` か幅の表の版 `spread_table:"
            " {version_id, research_part_digest}` のどちらか 1 つだけを書く（D50 第6.1節）"
        )
    written = model.spread_table
    if written is None:
        return None
    try:
        return SpreadTableRef(
            version_id=written.version_id, research_part_digest=written.research_part_digest
        )
    except KernelValueError as exc:
        raise ConfigError(
            f"{label}: `cost_model.spread_table` の version_id・research_part_digest は 16 進 64"
            f" 文字（小文字）で書くこと（D50 第6.1節）: {exc}"
        ) from exc


def _cost_of(model: _CostModel, currency: CurrencyCode) -> CostModel:
    if spread_table_ref_of(model, "cost_model") is not None or model.spread_offset is None:
        # 幅の表を使う実行は、エンジンが時刻ごとの幅を使えるようになる（D50 第11節の PR 3）まで作ら
        # ない。固定の幅に落として走らせない（D50 第4.3節の能力検査の考え。実装 PR 2 の仮置き）。
        raise ConfigError(
            "`cost_model.spread_table`（幅の表）を使う実験は、まだ実行の本体を作れない。エンジンが"
            "表を使えるのは D50 の実装 PR 3 から（固定の幅に落として走らせない。D50 第4.3節）"
        )
    try:
        return CostModel(
            commission_per_unit=Money(
                _decimal(model.commission_per_unit, "cost_model.commission_per_unit"), currency
            ),
            entry_slippage=PriceOffset(_decimal(model.entry_slippage, "cost_model.entry_slippage")),
            close_slippage=PriceOffset(_decimal(model.close_slippage, "cost_model.close_slippage")),
            spread_model=FixedSpread(
                offset=PriceOffset(_decimal(model.spread_offset, "cost_model.spread_offset"))
            ),
        )
    except KernelValueError as exc:
        raise ConfigError(f"費用モデルを読めない: {exc}") from exc


def _conversion_of(model: _ConversionModel) -> ConversionPolicy:
    try:
        return ConversionPolicy(
            pivot_currency=CurrencyCode(model.pivot_currency),
            max_observation_skew=parse_duration(
                model.max_observation_skew, "conversion_policy.max_observation_skew"
            ),
        )
    except KernelValueError as exc:
        raise ConfigError(f"換算のポリシーを読めない: {exc}") from exc


def _strategy_of(
    model: _StrategyModel,
    registry: ComponentRegistry,
    timeframe_defs: Mapping[str, TimeframeDefinition],
) -> StrategyDefinition:
    """書式 v1 の `strategy:` 節（段階2 の宣言だけを書ける）。"""
    roles = model.roles
    entry_policy: EntryPolicy = ImmediateEntry()
    try:
        return StrategyDefinition(
            strategy_id=model.strategy_id,
            version=model.version,
            components=tuple(
                component_of(item, registry, timeframe_defs) for item in model.components
            ),
            market_state=output_ref_of(roles.market_state, "roles.market_state"),
            trigger=required_output_ref(roles.trigger, "roles.trigger"),
            execution_filter=output_ref_of(roles.execution_filter, "roles.execution_filter"),
            order=required_output_ref(roles.order, "roles.order"),
            protection=required_output_ref(roles.protection, "roles.protection"),
            exit=required_output_ref(roles.exit, "roles.exit"),
            entry_policy=entry_policy,
            # 段階2 の束縛は空である（D05 §7.3）。継続成立の条件は書式 v2 の戦略ファイルで書く。
            opportunity_validity=OpportunityValiditySpec(bindings=()),
            opportunity_concurrency=concurrency_of(model.opportunity_concurrency),
        )
    except KernelValueError as exc:
        raise ConfigError(f"戦略の宣言を読めない: {exc}") from exc


def run_interval_of(start: str, end: str, path: Path) -> Interval:
    """`run_interval: {start, end}` を区間へ読む（D06 §3）。"""
    try:
        return Interval(start=UtcTime.parse(start), end=UtcTime.parse(end))
    except KernelValueError as exc:
        raise ConfigError(f"{path}: run 区間を読めない: {exc}") from exc


def resolve_run_body(
    model: RunBodyModel,
    payload: Mapping[str, Any],
    path: Path,
    timeframe_defs: Mapping[str, TimeframeDefinition],
    *,
    experiment_id: str,
    version: int,
    strategy: StrategyDefinition,
    delay_scenario: DelayScenario | None,
    delay_ref: PolicyRef,
    snapshot: str | None = None,
    conversion_snapshot: str | None = None,
) -> RunBody:
    """書式 v1・v2 に共通する「実行の本体」を解決済みの値へ変換する（D06 §3、D07 §18.2）。

    `payload` は検証前の YAML の mapping で、ポリシーの版参照（宣言のダイジェスト）の材料に
    する。書式が違っても同じキーには同じ宣言が書かれるので、版参照も同じになる。
    run 区間は含めない（`RunBody`）。書式 v1 と単一実行の書式 v2 は呼び出し側が `run_interval_of`
    で読んだ区間を `RunBody.with_run_interval` で足す。探索の実験は単一の run 区間を持たない
    （D09 §6.2）。

    `snapshot` は snapshot の識別子の文字列（省くとモデルの `snapshot`）。探索の書式 v2 は両組の
    `snapshots` から標準の組の値を渡し、組ごとの値は `RunBody.with_snapshot` で差し替える。

    `conversion_snapshot` は換算の snapshot の識別子の文字列（省くとモデルの `conversion_snapshot`。
    探索の書式 v2 は `conversion_snapshots` の標準の組の値を渡す）。決済通貨（執行系列の銘柄の
    後ろ側の通貨）が口座通貨と違えば必須、同じなら書けば拒否する（D06 §19.2、仮置き C1-3）。
    """
    snapshot_text = model.snapshot if snapshot is None else snapshot
    if snapshot_text is None:
        raise ConfigError(f"{path}: `snapshot` を書くこと（D07 §18.2）")
    execution_series = parse_series(model.execution_series, timeframe_defs)
    if not model.resolution_hierarchy:
        raise ConfigError(f"{path}: `resolution_hierarchy` は1件以上書くこと（ADR-0030）")
    try:
        hierarchy = ResolutionHierarchy(
            levels=tuple(parse_series(text, timeframe_defs) for text in model.resolution_hierarchy)
        )
    except KernelValueError as exc:
        raise ConfigError(f"{path}: 解像度階層を読めない: {exc}") from exc

    account = _account_of(model.account)
    risk_policy = _risk_of(model.risk_policy)
    execution_policy = _execution_of(model.execution_policy, hierarchy)
    cost_model = _cost_of(model.cost_model, account.currency)
    conversion_policy = _conversion_of(model.conversion_policy)

    try:
        snapshot_ref = SnapshotRef(snapshot_id=SnapshotId(ContentDigest.sha256(snapshot_text)))
    except KernelValueError as exc:
        raise ConfigError(
            f"{path}: `snapshot` は承認済み snapshot の識別子（16進64文字）を書くこと: {exc}"
        ) from exc
    conversion_text = (
        model.conversion_snapshot if conversion_snapshot is None else conversion_snapshot
    )
    conversion_snapshot_ref = _conversion_snapshot_ref(
        conversion_text, execution_series, account, path
    )

    return RunBody(
        experiment_id=experiment_id,
        version=version,
        snapshot_ref=snapshot_ref,
        execution_series=execution_series,
        account=account,
        risk_policy=risk_policy,
        execution_policy=execution_policy,
        cost_model=cost_model,
        conversion_policy=conversion_policy,
        strategy=strategy,
        seed=model.seed,
        conversion_snapshot_ref=conversion_snapshot_ref,
        policy_refs={
            "risk": policy_ref_of("risk", payload["risk_policy"]),
            "execution": policy_ref_of(
                "execution",
                {
                    **payload["execution_policy"],
                    "resolution_hierarchy": [str(level) for level in hierarchy.levels],
                },
            ),
            "cost": policy_ref_of("cost", payload["cost_model"]),
            "conversion": policy_ref_of("conversion", payload["conversion_policy"]),
            "delay": delay_ref,
        },
        delay_scenario=delay_scenario,
    )


def _conversion_snapshot_ref(
    text: str | None, execution_series: SeriesId, account: AccountSpec, path: Path
) -> SnapshotRef | None:
    """換算の snapshot の要否の規則（D06 v1.20 案 §19.2、仮置き C1-3）と識別子の読込。

    決済通貨が口座通貨と違う実験では必須、同じ実験で書けば拒否する（意味の無い参照で識別子だけが
    変わるのを防ぐ）。
    """
    settlement = execution_series.symbol.quote
    if settlement == account.currency:
        if text is not None:
            raise ConfigError(
                f"{path}: 決済通貨（{settlement}）が口座通貨と同じ実験には換算の snapshot"
                "（`conversion_snapshot`／`conversion_snapshots`）を書けない（D06 §19.2。"
                "仮置き C1-3）"
            )
        return None
    if text is None:
        raise ConfigError(
            f"{path}: 決済通貨（{settlement}）が口座通貨（{account.currency}）と違う実験には"
            "換算の snapshot（単一実行は `conversion_snapshot`、探索は `conversion_snapshots`）を"
            "書くこと（D06 §19.2。仮置き C1-3）"
        )
    try:
        return SnapshotRef(snapshot_id=SnapshotId(ContentDigest.sha256(text)))
    except KernelValueError as exc:
        raise ConfigError(
            f"{path}: 換算の snapshot は承認済み snapshot の識別子（16進64文字）を書くこと: {exc}"
        ) from exc


def load_experiment(
    path: Path,
    timeframe_defs: Mapping[str, TimeframeDefinition],
    registry: ComponentRegistry,
) -> ExperimentConfig:
    """書式 v1 の実験設定を読み、宣言型へ変換する（D01 §10.1、D06 §3、D07 §18.5）。

    `timeframe_defs` は系列の時間足の版を解決するために要る（D03 §3.1）。`registry` は
    部品 ID と版から契約参照を引くために要る（D05 §4.1）。
    """
    payload: dict[str, Any] = load_yaml_mapping(path)
    model = validate(_ExperimentModel, payload, path)
    require_schema_version(model.schema_version, _SCHEMA_VERSION, path)
    strategy = _strategy_of(model.strategy, registry, timeframe_defs)
    body = resolve_run_body(
        model,
        payload,
        path,
        timeframe_defs,
        experiment_id=model.id,
        version=model.version,
        strategy=strategy,
        # 遅延シナリオは書式 v1 では「遅延なし」の1件だけである（D03 §7、D06 §9.3）。
        # 版参照だけを manifest へ残し、実現公開時刻は通常の公開予定を使う。
        delay_scenario=None,
        delay_ref=NO_DELAY_REF,
    )
    return body.with_run_interval(
        run_interval_of(model.run_interval.start, model.run_interval.end, path)
    )
