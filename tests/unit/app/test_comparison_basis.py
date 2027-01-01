"""試行台帳の比較の前提の組み立て（D09 §3・§10.10。人間の決定 2026-12-31）。

run の設定（run manifest の「入力」と「ポリシー」の群の材料）の項目が、同じ名前・同じ値で
`ComparisonBasisV6` に入ることを確かめる。値は人工のもの。
"""

from __future__ import annotations

import dataclasses
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Final, cast

import pytest

from odyssey_fx.app import composition
from odyssey_fx.backtest.domain.policies import RunConfig
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.ids import SnapshotId
from odyssey_fx.common.refs import CompiledStrategyRef, SnapshotRef
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.application.prepared_search import PreparedTrial
from odyssey_fx.evaluation.domain.search import ComparisonBasisV6, TrialPhase, TrialUnitKey
from odyssey_fx.evaluation.domain.variant import VARIANTS, Paired, Variant
from odyssey_fx.marketdata.domain.spread_table import SpreadTableRef
from odyssey_fx.marketdata.domain.swap_table import SwapTableRef
from tests.fixtures.evaluation.trial_ledger import variant_basis

#: 比較の前提に入れない run の設定の項目。区間とコンパイル結果は単位ごとに違う（D09 §3）。封印の
#: 並びは最終検証の run だけが持ち、探索の単位ではいつも空。
_NOT_IN_BASIS: Final = {"run_interval", "compiled_ref", "sealed_reads"}
_SWAP: Final = SwapTableRef(version_id="a" * 64, research_part_digest="b" * 64)
_SPREAD: Final = SpreadTableRef(version_id="c" * 64, research_part_digest="d" * 64)


def _conversion(variant: Variant) -> SnapshotRef:
    return SnapshotRef(snapshot_id=SnapshotId(digest(f"conversion {variant.value}")))


def _config(variant: Variant) -> RunConfig:
    basis = variant_basis(variant)
    shared = {
        field.name: getattr(basis, field.name)
        for field in dataclasses.fields(RunConfig)
        if field.name not in _NOT_IN_BASIS
    }
    interval = Interval(
        start=UtcTime.parse("2015-01-05T00:00:00Z"), end=UtcTime.parse("2015-01-06T00:00:00Z")
    )
    return RunConfig(
        run_interval=interval, compiled_ref=CompiledStrategyRef(digest("compiled")), **shared
    )


def _basis(configs: dict[Variant, RunConfig]) -> Paired[ComparisonBasisV6]:
    trial = SimpleNamespace(
        run_configs=tuple(
            (
                TrialUnitKey(variant=variant, fold_index=0, phase=TrialPhase.TRAIN, trial_index=0),
                config,
            )
            for variant, config in configs.items()
        )
    )
    given = variant_basis(Variant.STANDARD)
    built = composition._basis_of_trials(
        [cast(PreparedTrial, trial)],
        refs=(given.symbol_spec_ref, given.calendar_ref, given.timeframe_def_refs),
        research_policy_ref=given.research_policy_ref,
        metric_set_version=given.metric_set_version,
        strategy_ref=given.strategy_ref,
        environment=(given.code_digest, given.lock_digest, given.env_digest),
        table_ref_of=lambda variant: None,
    )
    assert built is not None
    built.require(ComparisonBasisV6, "basis")
    return cast(Paired[ComparisonBasisV6], built)


def test_every_item_of_the_run_config_is_in_the_basis() -> None:
    """run の設定に項目が増えたら、比較の前提にも足す（D09 §3 の規則）。"""
    names = {field.name for field in dataclasses.fields(ComparisonBasisV6)}
    assert {field.name for field in dataclasses.fields(RunConfig)} - _NOT_IN_BASIS <= names


def test_the_three_references_are_copied_from_the_config_of_each_variant() -> None:
    configs = {
        variant: replace(
            _config(variant),
            conversion_snapshot_ref=_conversion(variant),
            swap_table_ref=_SWAP,
            spread_table_ref=_SPREAD,
        )
        for variant in VARIANTS
    }
    for variant, basis in _basis(configs).items():
        assert basis == replace(
            variant_basis(variant),
            conversion_snapshot_ref=_conversion(variant),
            swap_table_ref=_SWAP,
            spread_table_ref=_SPREAD,
        )


def test_a_run_without_them_has_no_value() -> None:
    built = _basis({variant: _config(variant) for variant in VARIANTS})
    for variant, basis in built.items():
        assert basis == variant_basis(variant)
        assert basis.conversion_snapshot_ref is None
        assert basis.swap_table_ref is None and basis.spread_table_ref is None


@pytest.mark.parametrize("name", ["conversion_snapshot_ref", "swap_table_ref", "spread_table_ref"])
def test_another_type_is_refused(name: str) -> None:
    wrong: dict[str, Any] = {name: "text"}
    with pytest.raises(ValueError, match=f"ComparisonBasisV6.{name}"):
        replace(variant_basis(Variant.STANDARD), **wrong)
