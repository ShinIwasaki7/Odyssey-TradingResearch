"""研究ポリシーファイルと版の登録簿の読込（D07 §20.2、D09 §6.1・§7.1・§10.9）。

`configs/policies/research/<id>_v<version>.yaml` を読み、`ResearchPolicy` へ変換する。**検査の
規則はコードに置き、ファイルは値だけを持つ**（D07 §20.2）。

**版ごとの形**（D07 §20.2、D09 §10.9）。どのキーを持つかは版の番号で決まり、持たない版に
書けば未宣言キーとして拒否する。

| 版 | キー |
|---|---|
| 1 | `schema_version` / `id` / `version` / `complexity_limits` |
| 2 | 版 1 ＋ `search_limits: {trials}`（1実験の試行数の上限。Q7 決定） |
| 3 | 版 2 ＋ `evaluation_standard`（下の 7 群） |
| 4 以上 | 版 3 と同じ群で、`basis` と `comparison_basis` を通貨ごとの形にしたもの（D18 §3.4） |
| 6 以上 | 版 5 の形の `comparison_basis` に `swap`（スワップの値の版）を足したもの（D34 §3.2） |
| 7 以上 | 版 6 の形で、通貨ごとの幅を固定の幅か幅の表の版のどちらかで書けるもの（D50 第6.1節） |

`evaluation_standard` の群: `purpose` / `basis` / `comparison_basis` / `split` / `selection` /
`validation` / `sufficiency`。

**版 3 以上の新しいキー**（2026-10-21 改訂。D13 §6.1・§6.4・§6.6、D09 §10.9 の改訂）: 前提の記録
`basis`・比較の前提の固定 `comparison_basis`・端数の fold を置く側 `split.partial_fold`・連続口座の
検証経路の条件 `validation.path` は**すべて必須**で、省略は読込で拒否する（既定値を置かない。仮置き
23、改訂 PR の仮置き 36 (a)）。`split.partial_fold` の値は `AT_START` だけ。

実験設定の書式 v2 は研究ポリシーを版参照 `{id, version}` だけで指す（D07 §18.2）。読んだ
ファイルの `id` / `version` が参照と一致することを確かめる（食い違えば設定の誤り）。

**ダイジェスト**は研究ポリシーファイルの**すべての値の項目**の正規化ダイジェストである
（D07 §20.2 v2.7、D09 §10.9）。版 1 は従来どおり形式版・`id`・版・上限4件で、版 2 は
`search_limits`、版 3 以上は `evaluation_standard` を足す。`evaluation_standard` は**解決済みの
値**（長さは秒数、閾値は `Decimal`、時刻は UTC の正規形）で入れるので、同じ値の書き方の揺れ
（`"90m"` と `"5400s"`、`"1.50"` と `"1.5"`）ではダイジェストが変わらない。

**版 4 以上の形**（研究ポリシー第 4 版。D18 §3.1・§3.2・§3.4、仮置き 4〜7。決定 34〜36）:

- `basis`: `symbols`（通貨 → `{standard, candidate}`）・`conversion_snapshots`（換算の snapshot の
  組）・`target_series`・`premises`（版 3 の 7 件・`verified_raw`・`symbol_<通貨>`）。
- `comparison_basis`: `account`・`risk_policy`・`commission_per_unit`・`entry_delay_bars`・
  `conversion_policy: {pivot_currency, max_observation_skew}`・`symbols`（通貨 →
  `{spread_offset, entry_slippage, close_slippage, adverse_fill_limit}`）。
- 版 3 以下の形・ファイル・ダイジェストは変えない（仮置き 7）。

**版 5 以上の形**（研究ポリシー第 5 版。D24 §2.1・§8.1、決定 133・136〜142・158〜166。実装 PR 4-1）:
版 4 の形に、次の 4 群を**必須**で足す（既定値を置かない。省略は読込で拒否。版 4 以下に書けば
未宣言キーとして拒否する。検査 E6）。

- `validation.loss_concentration: {worst_fold_metric, max_multiple_of_path_net,
  applies_when_path_net_return_at_least}`（損失の集中。E8）
- `validation.neighbor_floors: {neighborhood, interval, floors}`（近傍の床。E7）
- `validation.deflated_downside_ratio: {method, downside_target, correlation, min_probability}`
  （試行数で割り引いた下側偏差の比率。E9）
- `regimes: {role, timeframe, direction: {ema_bars, slope_bars, atr_bars, dead_band_atr_multiple},
  volatility: {atr_bars, median_window_bars}, label_at}`（局面の値。表示・分析用だけ。E10）

版 5 の `validation.fold_floors` には E7 を当て、`validation.path.aggregate` には経路の取引の集合
から当てる `PROFIT_FACTOR`（`GE`）を書ける（`PathRuleV5`）。#23 `ANNUALIZED_DOWNSIDE_RATIO` は
どの版の選定・条件にも書けない（E9）。検査の規則は `evaluation.domain.search`・
`evaluation.domain.regimes` の型が持つ。版 4 以下の形・ファイル・ダイジェストは変えない。

**版 6 以上の形**（研究ポリシー第 6 版。D34 §3・§4.1、仮置き 2・5・6【決定】。実装 PR 6-1）:
版 5 の形の `comparison_basis` に `swap: {version_id, research_part_digest, early_period_method}`
（スワップの値の版。欄があることが計上すること）を**必須**で足す。版 5 以下に書けば拒否する
（検査 E13）。2 つの識別子は 16 進 64 文字の小文字、作り方は `R` だけ（型 `SwapBasis` が当てる）。
比較の前提の型は新しい `PerSymbolComparisonBasisV6` で、版 5 以下の型・ファイル・ダイジェストは
変えない。

**版 7 以上の形**（研究ポリシー第 7 版の形。D50 第6.1節・決定 P8。実装 PR 2。版の登録は PR 6）:
版 6 の形の `comparison_basis.symbols.<通貨>` に、固定の幅 `spread_offset` の代わりに幅の表の版
`spread_table: {version_id, research_part_digest}` を書ける。通貨ごとにどちらか 1 つだけを書く
（両方・どちらも無いは拒否）。版 6 以下に `spread_table` を書けば拒否する（検査 E14）。比較の前提の
型は新しい `PerSymbolComparisonBasisV7` で、版 6 以下の型・ファイル・ダイジェストは変えない。
第 7 版では全通貨に `spread_table` を書き、すべて同じ表の版を指す（固定の幅との混在・違う表の版は
型が拒否する。D50 v0.8 第6.1節。PR #516 の確認ページ 1 回目の答え 2 = D・4 = B）。
通貨ごとの値の写しの照合（RP4-7）は、写す元（USDJPY）と写す先の両方が固定の幅のときだけ幅を
照らす（幅の表の値は pip の数で写す値ではない。答え 5 = A）。第 7 版は全通貨が表なので、第 7 版では
幅を照らさない（滑り・許容する不利約定の幅は照らす）。

版 4 以上の読込の検査（D18 §3.4）: 前提の記録・比較の前提・対象系列の通貨の集合が同じこと、
換算の snapshot の組が換算の率を取る通貨ペア（中継の通貨＋口座の通貨。USDJPY）の組と同じこと
（ここまでは型が確かめる）。`repo_root` を渡したときは、さらに前提のファイルの SHA-256 が実ファイル
と一致すること（RP4-8）と、通貨ごとの 4 つの値が銘柄の設定（前提の `symbol_<通貨>`）から D06 §19.11
の規則（`app.config.pip_copy`）で USDJPY の値を写した値と一致すること（RP4-7）を確かめる。記録票の
本文から組み立て直すとき（ファイルを読まない経路）は `repo_root` を渡さない（版の登録簿の照合と
同じ扱い）。

**研究ポリシーを読むときの検査**（違反は設定の誤り `ConfigError`、終了コード 2）: 期間分割の
標準規則の検査（D09 §6.1 の 1〜3・5〜7）と評価基準の検査 E1〜E5（D09 §7.1・§7.8）。検査の規則
そのものは `evaluation.domain.splits` / `evaluation.domain.search` の型が持ち、ここは値の読み取り
と例外の言い換えだけをする。

**版の登録簿**（`configs/policies/research/registry.yaml`。D09 §10.9、2026-09-29 の人間の決定 Q8・
2026-09-30 の Q33）: 書式 v2 の読込が研究ポリシーファイルを読んだ直後に、(1) 登録簿を読み、
(2) 版参照 `(id, version)` の要素を引き、(3) 無ければ拒否し、(4) `digest` が違えば拒否し、
(5) 評価基準の群を持つ版で要素の `purpose` がファイルの `evaluation_standard.purpose` と違えば
拒否する。**読込が登録簿へ書き足すことはしない**。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from odyssey_fx.app.config.models import StrictModel, require_schema_version, validate
from odyssey_fx.app.config.pip_copy import PriceUnitCosts, copy_costs_by_pips
from odyssey_fx.app.config.scalars import parse_duration, require_decimal
from odyssey_fx.app.config.symbols import load_symbol_spec
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import SnapshotId
from odyssey_fx.common.money import decimal_from_int
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.symbol import SymbolSpec
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.domain.metrics import MetricId
from odyssey_fx.evaluation.domain.policy_basis import (
    SYMBOL_PREMISE_PREFIX,
    FixedComparisonBasis,
    PerSymbolComparisonBasis,
    PerSymbolComparisonBasisV6,
    PerSymbolComparisonBasisV7,
    PerSymbolPolicyBasis,
    PolicyBasis,
    PremiseFile,
    SpreadTableBasis,
    SwapBasis,
    SymbolCosts,
    SymbolCostsV7,
    SymbolSnapshots,
    symbol_premise_name,
)
from odyssey_fx.evaluation.domain.regimes import (
    RegimeDirectionRule,
    RegimeLabelAt,
    RegimeRole,
    RegimeSpec,
    RegimeTimeframe,
    RegimeVolatilityRule,
)
from odyssey_fx.evaluation.domain.research_policy import (
    ComplexityLimits,
    RegistryEntry,
    ResearchPolicy,
)
from odyssey_fx.evaluation.domain.search import (
    AggregateCondition,
    Comparator,
    DeflatedDownsideRule,
    DeflationMethod,
    EvaluationStandard,
    EvaluationStandardV5,
    FoldStatistic,
    FrequencyClass,
    LossConcentrationRule,
    MetricCondition,
    NeighborFloorRule,
    Neighborhood,
    NeighborInterval,
    PathBoundary,
    PathRule,
    PathRuleV5,
    SelectionDirection,
    SelectionRule,
    StandardPurpose,
    SufficiencyRule,
    TrialCorrelation,
    ValidationRule,
    ValidationRuleV5,
)
from odyssey_fx.evaluation.domain.splits import (
    PartialFold,
    SplitStandard,
    SplitStandardViolation,
    SplitWindow,
    folds_for_policy,
)
from odyssey_fx.evaluation.domain.variant import Paired
from odyssey_fx.marketdata.domain.access import INITIAL_ACCESS_BOUNDARIES
from odyssey_fx.strategy.declarations.duration import DURATION_UNITS

__all__ = [
    "RESEARCH_POLICY_DIRECTORY",
    "RESEARCH_POLICY_REGISTRY_FILE",
    "RESEARCH_POLICY_REGISTRY_SCHEMA_VERSION",
    "RESEARCH_POLICY_SCHEMA_VERSION",
    "load_research_policy",
    "load_research_policy_registry",
    "research_policy_path",
    "research_policy_registry_path",
    "verify_premises",
    "verify_registered",
]

#: 研究ポリシーファイルの形式版（D07 §20.2）。
RESEARCH_POLICY_SCHEMA_VERSION: Final = 1

#: 研究ポリシーファイルの保存先（リポジトリのルートディレクトリからの相対パス。D01 §10.1 の
#: `policies/`）。
RESEARCH_POLICY_DIRECTORY: Final = Path("configs/policies/research")

#: 版の登録簿のファイル名（`RESEARCH_POLICY_DIRECTORY` の中。D09 §10.9）。
RESEARCH_POLICY_REGISTRY_FILE: Final = "registry.yaml"

#: 版の登録簿の形式版（D09 §10.9。用途を足しても 1 のまま）。
RESEARCH_POLICY_REGISTRY_SCHEMA_VERSION: Final = 1

#: 試行数の上限を持つ最初の版（D09 §10.9。Q7 決定）。
_FIRST_VERSION_WITH_TRIAL_LIMIT: Final = 2

#: 評価基準の群を持つ最初の版（D09 §10.9。v0.2）。
_FIRST_VERSION_WITH_STANDARD: Final = 3

#: 前提の記録と比較の前提を通貨ごとの形で持つ最初の版（D18 §3.4、仮置き 7）。
_FIRST_VERSION_PER_SYMBOL: Final = 4

#: 損失の側の判定の 4 群（損失の集中・近傍の床・割り引いた比率・局面）を持つ最初の版（D24 §2.1・
#: §8.1 の検査 E6）。
_FIRST_VERSION_WITH_LOSS_SIDE: Final = 5

#: 比較の前提にスワップの値の版（`comparison_basis.swap`）を持つ最初の版（D34 §4.1 の検査 E13）。
_FIRST_VERSION_WITH_SWAP: Final = 6

#: 通貨ごとの幅に幅の表の版（`comparison_basis.symbols.<通貨>.spread_table`）を書ける最初の版
#: （D50 第6.1節・決定 D50-1 (a)。検査 E14）。
_FIRST_VERSION_WITH_SPREAD_TABLE: Final = 7

#: 費用の値を pip の数で写す元の通貨ペア（D06 §19.11。D17-11 (a)）。
_PIP_COPY_SOURCE: Final = "USDJPY"

#: 研究ポリシーの `id` の字種（ファイル名に使うため、区切り文字や `..` を含めない）。
_POLICY_ID: Final = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")

#: 期間分割の長さの書き方（D04 §13.1 の `<整数><単位>`。purge だけは 0 を許すので、ここでは
#: 0 も受け、正であることは長さごとに確かめる。D09 §6.1）。照合は `fullmatch`。
_LENGTH: Final = re.compile(r"(?P<amount>0|[1-9][0-9]*)(?P<unit>[smhd])")


class _LimitsModel(StrictModel):
    component_kinds: int
    instances: int
    parameters: int
    decision_outputs: int


class _SearchLimitsModel(StrictModel):
    trials: int


class _IntervalModel(StrictModel):
    start: str
    end: str


class _SplitModel(StrictModel):
    range: _IntervalModel
    train_length: str
    validation_length: str
    window: str
    purge: str
    min_folds: int
    partial_fold: str


class _ConditionModel(StrictModel):
    metric: str
    comparator: str
    threshold: str


class _AggregateModel(StrictModel):
    metric: str
    statistic: str
    comparator: str
    threshold: str


class _SelectionModel(StrictModel):
    metric: str
    direction: str
    eligibility: list[_ConditionModel]


class _PathModel(StrictModel):
    boundary: str
    floors: list[_ConditionModel]
    aggregate: list[_ConditionModel]


class _ValidationModel(StrictModel):
    fold_floors: list[_ConditionModel]
    aggregate: list[_AggregateModel]
    path: _PathModel


class _LossConcentrationModel(StrictModel):
    worst_fold_metric: str
    max_multiple_of_path_net: str
    applies_when_path_net_return_at_least: str


class _NeighborFloorsModel(StrictModel):
    neighborhood: str
    interval: str
    floors: list[_ConditionModel]


class _DeflatedDownsideModel(StrictModel):
    method: str
    downside_target: str
    correlation: str
    min_probability: str


class _ValidationV5Model(_ValidationModel):
    loss_concentration: _LossConcentrationModel
    neighbor_floors: _NeighborFloorsModel
    deflated_downside_ratio: _DeflatedDownsideModel


class _RegimeDirectionModel(StrictModel):
    ema_bars: int
    slope_bars: int
    atr_bars: int
    dead_band_atr_multiple: str


class _RegimeVolatilityModel(StrictModel):
    atr_bars: int
    median_window_bars: int


class _RegimesModel(StrictModel):
    role: str
    timeframe: str
    direction: _RegimeDirectionModel
    volatility: _RegimeVolatilityModel
    label_at: str


class _SnapshotsModel(StrictModel):
    standard: str
    candidate: str


class _PremiseModel(StrictModel):
    name: str
    version: int | None
    path: str
    sha256: str


class _BasisModel(StrictModel):
    snapshots: _SnapshotsModel
    target_series: list[str]
    premises: list[_PremiseModel]


class _ComparisonAccountModel(StrictModel):
    currency: str
    initial_balance: str


class _ComparisonRiskModel(StrictModel):
    trial_risk_rate: str
    account_risk_cap: str


class _ComparisonCostModel(StrictModel):
    spread_offset: str
    commission_per_unit: str
    entry_slippage: str
    close_slippage: str


class _ComparisonExecutionModel(StrictModel):
    entry_delay_bars: int
    adverse_fill_limits: dict[str, str]


class _ComparisonBasisModel(StrictModel):
    account: _ComparisonAccountModel
    risk_policy: _ComparisonRiskModel
    cost_model: _ComparisonCostModel
    execution_policy: _ComparisonExecutionModel


class _FrequencyClassModel(StrictModel):
    name: str
    min_train_trades_per_365d: str
    min_validation_trades_per_fold: int
    min_validation_trades_total: int


class _SufficiencyModel(StrictModel):
    classes: list[_FrequencyClassModel]


class _SpreadTableBasisModel(StrictModel):
    version_id: str
    research_part_digest: str


class _SymbolCostsModel(StrictModel):
    #: 固定の幅（版 4〜6 は必須）。版 7 以上では書けない: 型の上は `spread_table` とどちらか 1 つ
    #: だが、第 7 版の比較の前提は全通貨が同じ 1 つの表の版を指す形だけを許し、固定の幅との混在と
    #: 全通貨が固定の幅の形を読込で拒否する（検査 E14。D50 第6.1節、PR 2 の仮置き 2 = D・8 = B）。
    spread_offset: str | None = None
    #: 幅の表の版（版 7 以上だけ。版 7 以上では全通貨に必須。D50 第6.1節・決定 P8）。
    spread_table: _SpreadTableBasisModel | None = None
    entry_slippage: str
    close_slippage: str
    adverse_fill_limit: str


class _ConversionPolicyModel(StrictModel):
    pivot_currency: str
    max_observation_skew: str


class _BasisV4Model(StrictModel):
    symbols: dict[str, _SnapshotsModel]
    conversion_snapshots: _SnapshotsModel
    target_series: list[str]
    premises: list[_PremiseModel]


class _ComparisonBasisV4Model(StrictModel):
    account: _ComparisonAccountModel
    risk_policy: _ComparisonRiskModel
    commission_per_unit: str
    entry_delay_bars: int
    conversion_policy: _ConversionPolicyModel
    symbols: dict[str, _SymbolCostsModel]


class _SwapBasisModel(StrictModel):
    version_id: str
    research_part_digest: str
    early_period_method: str


class _ComparisonBasisV6Model(_ComparisonBasisV4Model):
    #: スワップの値の版（版 6 以上は必須。D34 §3.2・§4.1 の検査 E13、仮置き 2・5【決定】）。
    swap: _SwapBasisModel


class _ComparisonBasisV7Model(_ComparisonBasisV6Model):
    """版 7 以上の比較の前提（通貨ごとに `spread_table` を書ける。D50 第6.1節）。"""


class _EvaluationStandardCommonModel(StrictModel):
    purpose: str
    split: _SplitModel
    selection: _SelectionModel
    validation: _ValidationModel
    sufficiency: _SufficiencyModel


class _EvaluationStandardModel(_EvaluationStandardCommonModel):
    basis: _BasisModel
    comparison_basis: _ComparisonBasisModel


class _EvaluationStandardV4Model(_EvaluationStandardCommonModel):
    basis: _BasisV4Model
    comparison_basis: _ComparisonBasisV4Model


class _EvaluationStandardV5Model(_EvaluationStandardV4Model):
    validation: _ValidationV5Model
    regimes: _RegimesModel


class _EvaluationStandardV6Model(_EvaluationStandardV5Model):
    comparison_basis: _ComparisonBasisV6Model


class _EvaluationStandardV7Model(_EvaluationStandardV6Model):
    comparison_basis: _ComparisonBasisV7Model


class _ResearchPolicyV1Model(StrictModel):
    schema_version: int
    id: str
    version: int
    complexity_limits: _LimitsModel


class _ResearchPolicyV2Model(_ResearchPolicyV1Model):
    search_limits: _SearchLimitsModel


class _ResearchPolicyV3Model(_ResearchPolicyV2Model):
    evaluation_standard: _EvaluationStandardModel


class _ResearchPolicyV4Model(_ResearchPolicyV2Model):
    evaluation_standard: _EvaluationStandardV4Model


class _ResearchPolicyV5Model(_ResearchPolicyV2Model):
    evaluation_standard: _EvaluationStandardV5Model


class _ResearchPolicyV6Model(_ResearchPolicyV2Model):
    evaluation_standard: _EvaluationStandardV6Model


class _ResearchPolicyV7Model(_ResearchPolicyV2Model):
    evaluation_standard: _EvaluationStandardV7Model


class _RegistryEntryModel(StrictModel):
    id: str
    version: int
    digest: str
    purpose: str | None = None


class _RegistryModel(StrictModel):
    schema_version: int
    entries: list[_RegistryEntryModel]


def research_policy_path(repo_root: Path, policy_id: str, version: int) -> Path:
    """版参照 `{id, version}` が指すファイルの位置。

    `<ルートディレクトリ>/configs/policies/research/<id>_v<版>.yaml`（D07 §20.2）。
    """
    if not _POLICY_ID.fullmatch(policy_id):
        raise ConfigError(
            f"研究ポリシーの id {policy_id!r} はファイル名に使うので、英数字・下線・ハイフンで"
            " 書くこと（D07 §20.2）"
        )
    return repo_root / RESEARCH_POLICY_DIRECTORY / f"{policy_id}_v{version}.yaml"


def research_policy_registry_path(repo_root: Path) -> Path:
    """版の登録簿の位置（`<ルートディレクトリ>/configs/policies/research/registry.yaml`。
    D09 §10.9）。"""
    return repo_root / RESEARCH_POLICY_DIRECTORY / RESEARCH_POLICY_REGISTRY_FILE


# --- 値の読み取り -------------------------------------------------------------


def _member[EnumT: Enum](enum_type: type[EnumT], value: str, label: str) -> EnumT:
    """語彙の文字列を列挙型にする。語彙に無ければ設定の誤り（D09 §7.1 の検査 E1・E5）。"""
    try:
        return enum_type(value)
    except ValueError:
        allowed = [member.value for member in enum_type]
        raise ConfigError(f"{label} が {value!r} だが、書けるのは {allowed} である") from None


def _seconds(text: str, label: str, *, positive: bool) -> int:
    """長さ `<整数><単位>`（D04 §13.1）を秒数の整数にする（D09 §6.1）。

    暦月・取引日では数えない。`positive` なら 0 を拒否する（選定区間・検証区間の長さ。検査1）。
    purge は 0 を許す（`"0s"`。検査5）。
    """
    match = _LENGTH.fullmatch(text)
    if match is None:
        raise ConfigError(
            f"{label} が {text!r} だが、長さは `<整数><単位>`（単位は s / m / h / d の1つ。"
            '例: "90m"）で書くこと（D09 §6.1、D04 §13.1）'
        )
    seconds = int(match.group("amount")) * DURATION_UNITS[match.group("unit")]
    if positive and seconds == 0:
        raise ConfigError(
            f"{label} が {text!r} だが、長さは正でなければならない（D09 §6.1 の検査1）"
        )
    return seconds


def _utc(text: str, label: str) -> UtcTime:
    try:
        return UtcTime.parse(text)
    except KernelValueError as exc:
        raise ConfigError(f"{label}: {exc}") from exc


def _split_of(model: _SplitModel, label: str) -> SplitStandard:
    start = _utc(model.range.start, f"{label}.range.start")
    end = _utc(model.range.end, f"{label}.range.end")
    if not start < end:
        raise ConfigError(
            f"{label}.range が [{start}, {end}) で空である。評価範囲は start < end で書くこと"
            "（D09 §6.1 の検査1）"
        )
    if model.min_folds < 1:
        raise ConfigError(
            f"{label}.min_folds が {model.min_folds} だが、1 以上で書くこと（D09 §6.1 の検査7）"
        )
    return SplitStandard(
        range=Interval(start=start, end=end),
        train_seconds=_seconds(model.train_length, f"{label}.train_length", positive=True),
        validation_seconds=_seconds(
            model.validation_length, f"{label}.validation_length", positive=True
        ),
        window=_member(SplitWindow, model.window, f"{label}.window"),
        purge_seconds=_seconds(model.purge, f"{label}.purge", positive=False),
        min_folds=model.min_folds,
        partial_fold=_member(PartialFold, model.partial_fold, f"{label}.partial_fold"),
    )


def _condition_of(model: _ConditionModel, label: str) -> MetricCondition:
    """条件 1 件。型の検査（E1・E9）の違反は、理由に項目名（`label`）を付けて返す。"""
    metric = _member(MetricId, model.metric, f"{label}.metric")
    comparator = _member(Comparator, model.comparator, f"{label}.comparator")
    threshold = require_decimal(model.threshold, f"{label}.threshold")
    try:
        return MetricCondition(metric=metric, comparator=comparator, threshold=threshold)
    except KernelValueError as exc:
        raise ConfigError(f"{label}: {exc}") from exc


def _aggregate_of(model: _AggregateModel, label: str) -> AggregateCondition:
    return AggregateCondition(
        metric=_member(MetricId, model.metric, f"{label}.metric"),
        statistic=_member(FoldStatistic, model.statistic, f"{label}.statistic"),
        comparator=_member(Comparator, model.comparator, f"{label}.comparator"),
        threshold=require_decimal(model.threshold, f"{label}.threshold"),
    )


def _path_rule_of(model: _PathModel, label: str, *, loss_side: bool = False) -> PathRule:
    """経路の条件。版 5 以上（`loss_side`）は `PathRuleV5`（経路の `PROFIT_FACTOR` を書ける）。"""
    rule_type = PathRuleV5 if loss_side else PathRule
    return rule_type(
        boundary=_member(PathBoundary, model.boundary, f"{label}.boundary"),
        floors=tuple(
            _condition_of(item, f"{label}.floors[{index}]")
            for index, item in enumerate(model.floors)
        ),
        aggregate=tuple(
            _condition_of(item, f"{label}.aggregate[{index}]")
            for index, item in enumerate(model.aggregate)
        ),
    )


def _snapshot_pair(model: _SnapshotsModel, label: str) -> Paired[SnapshotId]:
    def snapshot(text: str, key: str) -> SnapshotId:
        try:
            return SnapshotId(ContentDigest(algorithm="sha256", hex=text))
        except KernelValueError as exc:
            raise ConfigError(
                f"{label}.{key} は承認済み snapshot の識別子（16 進 64 文字）: {exc}"
            ) from exc

    return Paired(
        standard=snapshot(model.standard, "standard"),
        candidate=snapshot(model.candidate, "candidate"),
    )


def _premises_of(models: list[_PremiseModel]) -> tuple[PremiseFile, ...]:
    return tuple(
        PremiseFile(name=item.name, version=item.version, path=item.path, sha256=item.sha256)
        for item in models
    )


def _basis_of(model: _BasisModel, label: str) -> PolicyBasis:
    return PolicyBasis(
        snapshots=_snapshot_pair(model.snapshots, f"{label}.snapshots"),
        target_series=tuple(model.target_series),
        premises=_premises_of(model.premises),
    )


def _basis_v4_of(model: _BasisV4Model, label: str) -> PerSymbolPolicyBasis:
    """版 4 以上の前提の記録（D18 §3.1。通貨の昇順に並べる）。"""
    return PerSymbolPolicyBasis(
        symbols=tuple(
            SymbolSnapshots(
                symbol=symbol, snapshots=_snapshot_pair(pair, f"{label}.symbols.{symbol}")
            )
            for symbol, pair in sorted(model.symbols.items())
        ),
        conversion_snapshots=_snapshot_pair(
            model.conversion_snapshots, f"{label}.conversion_snapshots"
        ),
        target_series=tuple(model.target_series),
        premises=_premises_of(model.premises),
    )


def _comparison_basis_v4_of(model: _ComparisonBasisV4Model, label: str) -> PerSymbolComparisonBasis:
    """版 4 以上の比較の前提（D18 §3.2。通貨の昇順に並べる）。

    版 6 以上（`swap` を持つ形）は `PerSymbolComparisonBasisV6`（D34 §3.2・§6、仮置き 2・6
    【決定】）。
    値の版の識別子の綴りと作り方の検査（E13）は型が当てる。

    版 7 以上は `PerSymbolComparisonBasisV7`（通貨ごとに固定の幅か幅の表の版のどちらか 1 つ。
    D50 第6.1節）。版 6 以下で `spread_table` を書いた・`spread_offset` が無いときは拒否する
    （検査 E14）。
    """
    skew = parse_duration(
        model.conversion_policy.max_observation_skew,
        f"{label}.conversion_policy.max_observation_skew",
    )
    values: dict[str, Any] = {}
    basis_type: type[PerSymbolComparisonBasis] = PerSymbolComparisonBasis
    with_table = isinstance(model, _ComparisonBasisV7Model)
    if with_table:
        basis_type = PerSymbolComparisonBasisV7
    elif isinstance(model, _ComparisonBasisV6Model):
        basis_type = PerSymbolComparisonBasisV6
    if isinstance(model, _ComparisonBasisV6Model):
        try:
            values["swap"] = SwapBasis(
                version_id=model.swap.version_id,
                research_part_digest=model.swap.research_part_digest,
                early_period_method=model.swap.early_period_method,
            )
        except KernelValueError as exc:
            raise ConfigError(f"{label}.swap: {exc}") from exc
    return basis_type(
        **values,
        currency=model.account.currency,
        initial_balance=require_decimal(
            model.account.initial_balance, f"{label}.account.initial_balance"
        ),
        trial_risk_rate=require_decimal(
            model.risk_policy.trial_risk_rate, f"{label}.risk_policy.trial_risk_rate"
        ),
        account_risk_cap=require_decimal(
            model.risk_policy.account_risk_cap, f"{label}.risk_policy.account_risk_cap"
        ),
        commission_per_unit=require_decimal(
            model.commission_per_unit, f"{label}.commission_per_unit"
        ),
        entry_delay_bars=model.entry_delay_bars,
        pivot_currency=model.conversion_policy.pivot_currency,
        max_observation_skew_seconds=int(skew.total_seconds()),
        symbols=tuple(
            _symbol_costs_of(symbol, costs, f"{label}.symbols.{symbol}", with_table=with_table)
            for symbol, costs in sorted(model.symbols.items())
        ),
    )


def _symbol_costs_of(
    symbol: str, costs: _SymbolCostsModel, label: str, *, with_table: bool
) -> SymbolCosts:
    """1 通貨の費用の値。版 7 以上は固定の幅か幅の表の版のどちらか 1 つ（D50 第6.1節）。"""
    common: dict[str, Any] = {
        "symbol": symbol,
        "entry_slippage": require_decimal(costs.entry_slippage, f"{label}.entry_slippage"),
        "close_slippage": require_decimal(costs.close_slippage, f"{label}.close_slippage"),
        "adverse_fill_limit": require_decimal(
            costs.adverse_fill_limit, f"{label}.adverse_fill_limit"
        ),
    }
    offset = (
        None
        if costs.spread_offset is None
        else require_decimal(costs.spread_offset, f"{label}.spread_offset")
    )
    if not with_table:
        if costs.spread_table is not None or offset is None:
            raise ConfigError(
                f"{label}: 版 6 以下の研究ポリシーは通貨ごとに固定の幅 `spread_offset` を書き、"
                "幅の表の版 `spread_table` を書けない（書けるのは版"
                f" {_FIRST_VERSION_WITH_SPREAD_TABLE} 以上。D50 第6.1節の検査 E14）"
            )
        return SymbolCosts(spread_offset=offset, **common)
    if (offset is None) == (costs.spread_table is None):
        raise ConfigError(
            f"{label}: 固定の幅 `spread_offset` か幅の表の版 `spread_table: {{version_id,"
            " research_part_digest}` のどちらか 1 つだけを書く（D50 第6.1節の検査 E14）"
        )
    table: SpreadTableBasis | None = None
    if costs.spread_table is not None:
        try:
            table = SpreadTableBasis(
                version_id=costs.spread_table.version_id,
                research_part_digest=costs.spread_table.research_part_digest,
            )
        except KernelValueError as exc:
            raise ConfigError(f"{label}.spread_table: {exc}") from exc
    return SymbolCostsV7(spread_offset=offset, spread_table=table, **common)


def _comparison_basis_of(model: _ComparisonBasisModel, label: str) -> FixedComparisonBasis:
    cost = model.cost_model
    return FixedComparisonBasis(
        currency=model.account.currency,
        initial_balance=require_decimal(
            model.account.initial_balance, f"{label}.account.initial_balance"
        ),
        trial_risk_rate=require_decimal(
            model.risk_policy.trial_risk_rate, f"{label}.risk_policy.trial_risk_rate"
        ),
        account_risk_cap=require_decimal(
            model.risk_policy.account_risk_cap, f"{label}.risk_policy.account_risk_cap"
        ),
        spread_offset=require_decimal(cost.spread_offset, f"{label}.cost_model.spread_offset"),
        commission_per_unit=require_decimal(
            cost.commission_per_unit, f"{label}.cost_model.commission_per_unit"
        ),
        entry_slippage=require_decimal(cost.entry_slippage, f"{label}.cost_model.entry_slippage"),
        close_slippage=require_decimal(cost.close_slippage, f"{label}.cost_model.close_slippage"),
        entry_delay_bars=model.execution_policy.entry_delay_bars,
        adverse_fill_limits=tuple(
            (
                symbol,
                require_decimal(limit, f"{label}.execution_policy.adverse_fill_limits.{symbol}"),
            )
            for symbol, limit in sorted(model.execution_policy.adverse_fill_limits.items())
        ),
    )


def _loss_side_validation_of(model: _ValidationV5Model, label: str) -> ValidationRuleV5:
    """版 5 以上の検証の条件（D24 §2.1。検査 E7〜E9 は型が当てる）。"""
    concentration = model.loss_concentration
    neighbor = model.neighbor_floors
    deflated = model.deflated_downside_ratio
    return ValidationRuleV5(
        fold_floors=tuple(
            _condition_of(item, f"{label}.fold_floors[{index}]")
            for index, item in enumerate(model.fold_floors)
        ),
        aggregate=tuple(
            _aggregate_of(item, f"{label}.aggregate[{index}]")
            for index, item in enumerate(model.aggregate)
        ),
        path=_path_rule_of(model.path, f"{label}.path", loss_side=True),
        loss_concentration=LossConcentrationRule(
            worst_fold_metric=_member(
                MetricId,
                concentration.worst_fold_metric,
                f"{label}.loss_concentration.worst_fold_metric",
            ),
            max_multiple_of_path_net=require_decimal(
                concentration.max_multiple_of_path_net,
                f"{label}.loss_concentration.max_multiple_of_path_net",
            ),
            applies_when_path_net_return_at_least=require_decimal(
                concentration.applies_when_path_net_return_at_least,
                f"{label}.loss_concentration.applies_when_path_net_return_at_least",
            ),
        ),
        neighbor_floors=NeighborFloorRule(
            neighborhood=_member(
                Neighborhood, neighbor.neighborhood, f"{label}.neighbor_floors.neighborhood"
            ),
            interval=_member(
                NeighborInterval, neighbor.interval, f"{label}.neighbor_floors.interval"
            ),
            floors=tuple(
                _condition_of(item, f"{label}.neighbor_floors.floors[{index}]")
                for index, item in enumerate(neighbor.floors)
            ),
        ),
        deflated_downside_ratio=DeflatedDownsideRule(
            method=_member(
                DeflationMethod, deflated.method, f"{label}.deflated_downside_ratio.method"
            ),
            downside_target=require_decimal(
                deflated.downside_target, f"{label}.deflated_downside_ratio.downside_target"
            ),
            correlation=_member(
                TrialCorrelation,
                deflated.correlation,
                f"{label}.deflated_downside_ratio.correlation",
            ),
            min_probability=require_decimal(
                deflated.min_probability, f"{label}.deflated_downside_ratio.min_probability"
            ),
        ),
    )


def _regimes_of(model: _RegimesModel, label: str) -> RegimeSpec:
    """局面の値（D24 §2.1。検査 E10 は型が当てる）。"""
    direction = model.direction
    return RegimeSpec(
        role=_member(RegimeRole, model.role, f"{label}.role"),
        timeframe=_member(RegimeTimeframe, model.timeframe, f"{label}.timeframe"),
        direction=RegimeDirectionRule(
            ema_bars=direction.ema_bars,
            slope_bars=direction.slope_bars,
            atr_bars=direction.atr_bars,
            dead_band_atr_multiple=require_decimal(
                direction.dead_band_atr_multiple, f"{label}.direction.dead_band_atr_multiple"
            ),
        ),
        volatility=RegimeVolatilityRule(
            atr_bars=model.volatility.atr_bars,
            median_window_bars=model.volatility.median_window_bars,
        ),
        label_at=_member(RegimeLabelAt, model.label_at, f"{label}.label_at"),
    )


def _frequency_class_of(model: _FrequencyClassModel, label: str) -> FrequencyClass:
    rate: Decimal = require_decimal(
        model.min_train_trades_per_365d, f"{label}.min_train_trades_per_365d"
    )
    return FrequencyClass(
        name=model.name,
        min_train_trades_per_365d=rate,
        min_validation_trades_per_fold=model.min_validation_trades_per_fold,
        min_validation_trades_total=model.min_validation_trades_total,
    )


def _standard_of(
    model: _EvaluationStandardModel | _EvaluationStandardV4Model,
    path: Path,
    research_until: UtcTime,
) -> EvaluationStandard:
    """評価基準の群を読み、検査（D09 §6.1 の 1〜3・5〜7、§7.1 の E1〜E5、版 5 以上は D24 §8.1 の
    E6〜E10）を当てる。"""
    label = "evaluation_standard"
    try:
        purpose = _member(StandardPurpose, model.purpose, f"{label}.purpose")
        split = _split_of(model.split, f"{label}.split")
        selection = SelectionRule(
            metric=_member(MetricId, model.selection.metric, f"{label}.selection.metric"),
            direction=_member(
                SelectionDirection, model.selection.direction, f"{label}.selection.direction"
            ),
            eligibility=tuple(
                _condition_of(item, f"{label}.selection.eligibility[{index}]")
                for index, item in enumerate(model.selection.eligibility)
            ),
        )
        validation: ValidationRule
        if isinstance(model, _EvaluationStandardV5Model):
            validation = _loss_side_validation_of(model.validation, f"{label}.validation")
        else:
            validation = ValidationRule(
                fold_floors=tuple(
                    _condition_of(item, f"{label}.validation.fold_floors[{index}]")
                    for index, item in enumerate(model.validation.fold_floors)
                ),
                aggregate=tuple(
                    _aggregate_of(item, f"{label}.validation.aggregate[{index}]")
                    for index, item in enumerate(model.validation.aggregate)
                ),
                path=_path_rule_of(model.validation.path, f"{label}.validation.path"),
            )
        sufficiency = SufficiencyRule(
            classes=tuple(
                _frequency_class_of(item, f"{label}.sufficiency.classes[{index}]")
                for index, item in enumerate(model.sufficiency.classes)
            )
        )
        # 検査6・7（と生成の後の不変条件2・3）。fold は記録票を作るときにもう一度同じ規則で
        # 生成する（同じ規則からは同じ fold が出る。D09 §6.1）。
        folds_for_policy(split, research_until=research_until)
        basis: PolicyBasis | PerSymbolPolicyBasis
        comparison: FixedComparisonBasis | PerSymbolComparisonBasis
        if isinstance(model, _EvaluationStandardV4Model):
            basis = _basis_v4_of(model.basis, f"{label}.basis")
            comparison = _comparison_basis_v4_of(
                model.comparison_basis, f"{label}.comparison_basis"
            )
        else:
            basis = _basis_of(model.basis, f"{label}.basis")
            comparison = _comparison_basis_of(model.comparison_basis, f"{label}.comparison_basis")
        if isinstance(model, _EvaluationStandardV5Model):
            return EvaluationStandardV5(
                purpose=purpose,
                split=split,
                selection=selection,
                validation=validation,
                sufficiency=sufficiency,
                basis=basis,
                comparison_basis=comparison,
                regimes=_regimes_of(model.regimes, f"{label}.regimes"),
            )
        return EvaluationStandard(
            purpose=purpose,
            split=split,
            selection=selection,
            validation=validation,
            sufficiency=sufficiency,
            basis=basis,
            comparison_basis=comparison,
        )
    except ConfigError as exc:
        raise ConfigError(f"{path}: 研究ポリシーの評価基準の誤り: {exc}") from exc
    except SplitStandardViolation as exc:
        raise ConfigError(f"{path}: 研究ポリシーの期間分割の標準規則の誤り: {exc}") from exc
    except KernelValueError as exc:
        raise ConfigError(f"{path}: 研究ポリシーの評価基準として成立しない: {exc}") from exc


def _model_for(payload: dict[str, Any]) -> type[_ResearchPolicyV1Model]:
    """版の番号から、そのファイルが持つキーの形を選ぶ（D09 §10.9）。

    版が整数として読めない場合は版 1 の形で検証させ、型の誤りとして報告させる。
    """
    version = payload.get("version")
    if isinstance(version, bool) or not isinstance(version, int):
        return _ResearchPolicyV1Model
    if version >= _FIRST_VERSION_WITH_SPREAD_TABLE:
        return _ResearchPolicyV7Model
    if version >= _FIRST_VERSION_WITH_SWAP:
        return _ResearchPolicyV6Model
    if version >= _FIRST_VERSION_WITH_LOSS_SIDE:
        return _ResearchPolicyV5Model
    if version >= _FIRST_VERSION_PER_SYMBOL:
        return _ResearchPolicyV4Model
    if version >= _FIRST_VERSION_WITH_STANDARD:
        return _ResearchPolicyV3Model
    if version >= _FIRST_VERSION_WITH_TRIAL_LIMIT:
        return _ResearchPolicyV2Model
    return _ResearchPolicyV1Model


def _require_swap_by_version(payload: dict[str, Any], path: Path) -> None:
    """検査 E13 の有無の側（D34 §4.1、仮置き 5【決定】）: 版 6 以上は `comparison_basis.swap` を
    必ず持ち、版 5 以下は持たない。

    形の検証（未宣言キー・必須キー）でも拒否されるが、理由の分かる文にするためここで先に当てる。
    値の綴りと作り方は型（`SwapBasis`）が当てる。版が整数でない・評価基準の群が無いなどの形の
    誤りは、後の形の検証に任せる。
    """
    version = payload.get("version")
    standard = payload.get("evaluation_standard")
    if isinstance(version, bool) or not isinstance(version, int) or not isinstance(standard, dict):
        return
    comparison = standard.get("comparison_basis")
    if not isinstance(comparison, dict):
        return
    if version >= _FIRST_VERSION_WITH_SWAP and "swap" not in comparison:
        raise ConfigError(
            f"{path}: 研究ポリシーの版 {version} は比較の前提にスワップの値の版"
            " `evaluation_standard.comparison_basis.swap: {version_id, research_part_digest,"
            " early_period_method}` を必ず書く（版 6 以上。D34 §4.1 の検査 E13）"
        )
    if version < _FIRST_VERSION_WITH_SWAP and "swap" in comparison:
        raise ConfigError(
            f"{path}: 研究ポリシーの版 {version} にはスワップの値の版"
            " `evaluation_standard.comparison_basis.swap` を書けない（書けるのは版 6 以上。"
            "D34 §4.1 の検査 E13）"
        )


def load_research_policy(
    path: Path,
    *,
    policy_id: str,
    version: int,
    text: str | None = None,
    research_until: UtcTime = INITIAL_ACCESS_BOUNDARIES.research_until,
    repo_root: Path | None = None,
) -> ResearchPolicy:
    """研究ポリシーファイルを読む（D07 §20.2、D09 §10.9）。`text` は `load_yaml_mapping` と同じ。

    読んだファイルの `id` / `version` が、実験設定の版参照 `{policy_id, version}` と一致する
    ことを確かめる。`research_until` は研究履歴の期間境界（D03 §3.8）で、評価基準の評価範囲の
    検査（D09 §6.1 の検査6）に使う。

    `repo_root`（リポジトリのルートディレクトリ）を渡すと、版 4 以上の前提のファイルの SHA-256 と、
    通貨ごとの費用の値の写し（D06 §19.11）を実ファイルで確かめる（D18 §3.4。RP4-7・RP4-8）。版 3
    以下には何もしない（版 3 の前提の SHA-256 はテストで確かめる。D13 の実装 PR の仮置き 51）。
    """
    payload = load_yaml_mapping(path, text=text)
    _require_swap_by_version(payload, path)
    model = validate(_model_for(payload), payload, path)
    require_schema_version(model.schema_version, RESEARCH_POLICY_SCHEMA_VERSION, path)
    if (model.id, model.version) != (policy_id, version):
        raise ConfigError(
            f"{path}: 研究ポリシーの id と版が {model.id} v{model.version} だが、実験設定は"
            f" {policy_id} v{version} を指している（D07 §20.2）"
        )
    limits = model.complexity_limits
    # ダイジェストの入力: 研究ポリシーファイルのすべての値の項目（D07 §20.2 v2.7、D09 §10.9）。
    # 版 1 の項目の形は変えない（版 1 のダイジェストを保ち、段階4 の記録票の検査 P3 を通す）。
    resolved: dict[str, object] = {
        "schema_version": model.schema_version,
        "id": model.id,
        "version": model.version,
        "complexity_limits": {
            "component_kinds": limits.component_kinds,
            "instances": limits.instances,
            "parameters": limits.parameters,
            "decision_outputs": limits.decision_outputs,
        },
    }
    trial_limit: int | None = None
    standard: EvaluationStandard | None = None
    if isinstance(model, _ResearchPolicyV2Model):
        trial_limit = model.search_limits.trials
        resolved["search_limits"] = {"trials": trial_limit}
    with_standard = (
        _ResearchPolicyV3Model,
        _ResearchPolicyV4Model,
        _ResearchPolicyV5Model,
        _ResearchPolicyV6Model,
        _ResearchPolicyV7Model,
    )
    if isinstance(model, with_standard):
        standard = _standard_of(model.evaluation_standard, path, research_until)
        resolved["evaluation_standard"] = standard
        if repo_root is not None:
            verify_premises(standard, repo_root=repo_root, path=path)
    try:
        return ResearchPolicy(
            policy_id=model.id,
            version=model.version,
            digest=digest(resolved),
            limits=ComplexityLimits(
                component_kinds=limits.component_kinds,
                instances=limits.instances,
                parameters=limits.parameters,
                decision_outputs=limits.decision_outputs,
            ),
            trial_limit=trial_limit,
            evaluation_standard=standard,
        )
    except KernelValueError as exc:
        raise ConfigError(f"{path}: 研究ポリシーとして成立しない: {exc}") from exc


# --- 版 4 以上の前提のファイルの照合（D18 §3.4）---------------------------------------


def verify_premises(standard: EvaluationStandard, *, repo_root: Path, path: Path) -> None:
    """版 4 以上の前提の記録を実ファイルと照合する（D18 §3.4 の読込の検査。RP4-7・RP4-8）。

    1. 前提のファイルの SHA-256 が `repo_root` の下の実ファイルの SHA-256 と一致すること。
       ファイルが無い・読めないときも設定の誤り。
    2. 通貨ごとの 4 つの値が、前提の `symbol_<通貨>` の銘柄の設定から D06 §19.11 の規則で
       USDJPY の値を写した値と一致すること（写しの値を手で書き間違えたら止まる）。

    価格も snapshot も読まない（銘柄の設定と前提の規則のファイルだけを読む）。版 3 の形の評価
    基準には何もしない。違反は設定の誤り（`ConfigError`、終了コード 2）。
    """
    basis = standard.basis
    fixed = standard.comparison_basis
    if not isinstance(basis, PerSymbolPolicyBasis) or not isinstance(
        fixed, PerSymbolComparisonBasis
    ):
        return
    root = repo_root.resolve()
    for premise in basis.premises:
        file = root / premise.path
        try:
            data = file.read_bytes()
        except OSError as exc:
            raise ConfigError(
                f"{path}: 前提のファイル {premise.name}（{premise.path}）を読めない: {exc}"
                "（D18 §3.4）"
            ) from exc
        actual = hashlib.sha256(data).hexdigest()
        if actual != premise.sha256:
            raise ConfigError(
                f"{path}: 前提のファイル {premise.name}（{premise.path}）の SHA-256 が"
                f" {actual} で、研究ポリシーに書いた {premise.sha256} と違う。前提が変わったので、"
                "この版は使えない（直すときは新しい版にする。D18 §3.4、D09 §10.9）"
            )
    specs: dict[str, SymbolSpec] = {}
    for item in basis.symbols:
        premise = basis.premise(symbol_premise_name(item.symbol))
        spec = load_symbol_spec(root / premise.path)
        if str(spec.symbol) != item.symbol:
            raise ConfigError(
                f"{path}: 前提 {premise.name} のファイル {premise.path} の銘柄が {spec.symbol} で、"
                f"{item.symbol} の銘柄の設定でない（`{SYMBOL_PREMISE_PREFIX}<通貨>` は"
                "その通貨の銘柄の設定。D18 §3.1）"
            )
        specs[item.symbol] = spec
    source = fixed.costs_of(_PIP_COPY_SOURCE)
    if source is None or _PIP_COPY_SOURCE not in specs:
        raise ConfigError(
            f"{path}: 費用の値を pip の数で写す元の {_PIP_COPY_SOURCE} が比較の前提に無い"
            "（D06 §19.11。D17-11 (a)）"
        )
    source_costs = _price_unit_costs(source)
    for costs in fixed.symbols:
        copied = copy_costs_by_pips(
            source_costs, source_spec=specs[_PIP_COPY_SOURCE], target_spec=specs[costs.symbol]
        )
        written = _price_unit_costs(costs)
        # 幅は、写す元と写す先の両方が固定の幅のときだけ照らす（幅の表の値は pip の数で写す値では
        # ない。版 7 以上。D50 第6.1節）。
        names: tuple[str, ...] = ("entry_slippage", "close_slippage", "adverse_fill_limit")
        if source.spread_offset is not None and costs.spread_offset is not None:
            names = ("spread_offset", *names)
        differing = [
            f"{name}: 研究ポリシー {getattr(written, name)} / 写した値 {getattr(copied, name)}"
            for name in names
            if getattr(written, name) != getattr(copied, name)
        ]
        if differing:
            raise ConfigError(
                f"{path}: 比較の前提 `comparison_basis.symbols.{costs.symbol}` の値が、銘柄の設定"
                f"から {_PIP_COPY_SOURCE} の値を pip の数で写した値と違う（{'; '.join(differing)}。"
                "D06 §19.11、D18 §3.4）"
            )


def _price_unit_costs(costs: SymbolCosts) -> PriceUnitCosts:
    # 幅の表を使う通貨（版 7 以上）は固定の幅を持たない。写しの計算だけのために 0 を置き、照合では
    # 幅を照らさない（`verify_premises`）。
    return PriceUnitCosts(
        spread_offset=decimal_from_int(0) if costs.spread_offset is None else costs.spread_offset,
        entry_slippage=costs.entry_slippage,
        close_slippage=costs.close_slippage,
        adverse_fill_limit=costs.adverse_fill_limit,
    )


# --- 版の登録簿（D09 §10.9）----------------------------------------------------


def load_research_policy_registry(
    path: Path, *, text: str | None = None
) -> tuple[RegistryEntry, ...]:
    """版の登録簿を読む（D09 §10.9 の照合の (1)）。

    - 主キー `(id, version)` の要素が2つあれば、登録簿そのものを設定の誤りとして拒否する。
    - 評価基準の群を持つ版（版 3 以上）の要素は `purpose` が必須、版 1・2 の要素は `purpose` を
      書けば登録簿の誤り（Q33 決定）。
    - `digest` は研究ポリシーのダイジェストの 16 進 64 文字（`sha256`）。
    """
    if text is None and not path.is_file():
        raise ConfigError(
            f"研究ポリシーの版の登録簿 {path} が無い。版は登録簿に載ったものだけを使える"
            "（D09 §10.9。2026-09-29 の人間の決定 Q8）"
        )
    payload = load_yaml_mapping(path, text=text)
    model = validate(_RegistryModel, payload, path)
    require_schema_version(model.schema_version, RESEARCH_POLICY_REGISTRY_SCHEMA_VERSION, path)
    entries: list[RegistryEntry] = []
    seen: set[tuple[str, int]] = set()
    for index, item in enumerate(model.entries):
        label = f"{path}: entries[{index}]"
        key = (item.id, item.version)
        if key in seen:
            raise ConfigError(
                f"{label}: 研究ポリシー {item.id} v{item.version} の要素が2つある。登録簿の主キーは"
                " (id, version)（D09 §10.9）"
            )
        seen.add(key)
        has_purpose = "purpose" in item.model_fields_set
        purpose: StandardPurpose | None = None
        if item.version >= _FIRST_VERSION_WITH_STANDARD:
            if not has_purpose or item.purpose is None:
                raise ConfigError(
                    f"{label}: 評価基準の群を持つ版（版 {_FIRST_VERSION_WITH_STANDARD} 以上）"
                    "の要素は `purpose`（STANDARD / MECHANISM_CHECK）が必須"
                    "（D09 §10.9。Q33 決定）"
                )
            purpose = _member(StandardPurpose, item.purpose, f"{label}.purpose")
        elif has_purpose:
            raise ConfigError(
                f"{label}: 版 {item.version} は評価基準の群を持たないので `purpose` を書かない"
                "（D09 §10.9。Q33 決定）"
            )
        try:
            entries.append(
                RegistryEntry(
                    policy_id=item.id,
                    version=item.version,
                    digest=ContentDigest(algorithm="sha256", hex=item.digest),
                    purpose=purpose,
                )
            )
        except KernelValueError as exc:
            raise ConfigError(f"{label}: 登録簿の要素として成立しない: {exc}") from exc
    return tuple(entries)


def verify_registered(
    policy: ResearchPolicy, entries: Sequence[RegistryEntry], *, registry_path: Path
) -> RegistryEntry:
    """読んだ研究ポリシーを版の登録簿と照合する（D09 §10.9 の照合の (2)〜(5)）。

    (2) 版参照 `(id, version)` の要素を引き、(3) 無ければ拒否（未登録の版は使えない）、(4) あっても
    `digest` がファイルから計算した値と違えば拒否、(5) 評価基準の群を持つ版で要素の `purpose` が
    ファイルの `evaluation_standard.purpose` と違えば拒否する。どれも設定の誤り（終了コード 2）。
    登録簿へ書き足すことはしない。
    """
    entry = next(
        (
            item
            for item in entries
            if (item.policy_id, item.version) == (policy.policy_id, policy.version)
        ),
        None,
    )
    if entry is None:
        raise ConfigError(
            f"{registry_path}: 研究ポリシー {policy.policy_id} v{policy.version} は登録簿に無い。"
            "未登録の版は使えない（D09 §10.9。2026-09-29 の人間の決定 Q8）。版を足すときは、"
            "ファイルと同じコミットで登録簿へ1行足す"
        )
    if entry.digest != policy.digest:
        raise ConfigError(
            f"{registry_path}: 研究ポリシー {policy.policy_id} v{policy.version} の中身が登録簿の"
            f" ダイジェスト {entry.digest.hex} と違う（ファイルから計算した値は"
            f" {policy.digest.hex}）。版を上げずに中身を変えない。直すときは新しい版を登録する"
            "（D09 §10.9。Q8 決定）"
        )
    standard = policy.evaluation_standard
    if standard is not None and entry.purpose is not standard.purpose:
        registered = None if entry.purpose is None else entry.purpose.value
        raise ConfigError(
            f"{registry_path}: 研究ポリシー {policy.policy_id} v{policy.version} の用途が、"
            f"登録簿では {registered}、ファイルでは {standard.purpose.value} で食い違う"
            "（D09 §10.9 の照合 (5)。Q33 決定）"
        )
    return entry
