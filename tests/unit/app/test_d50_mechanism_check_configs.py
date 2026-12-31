"""研究ポリシー第 7 版の機構確認の実験設定 4 本の確認（検証戦略 A・B × EURUSD の 2 組。版 3。D50
第0.3節の「登録の PR」の 4・6、第11節の PR 6）。

- 4 本は書式 v2 の読込を通り、研究ポリシー第 7 版を指す。単一実行には研究ポリシーとの照合
  （C8・C9 など）が当たらないので、費用・スワップの値の版・幅の表の版・執行・口座・リスク・換
  算・snapshot が第 7 版の比較の前提と同じことを、ここで確かめる。
- 版 2 から変えたのは、版の番号・研究ポリシーの版・手数料・スワップ・スプレッドと、仮説の文だ
  け。

**run はしない**。設定ファイルだけを読み、snapshot の実体・幅の表とスワップの値・成績は読まな
い。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.app.config.experiment_v2 import ExperimentV2, load_experiment_v2
from odyssey_fx.app.config.loader import load_yaml_mapping
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_VERSIONS
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
SYMBOL: Final = "EURUSD"
CASES: Final = tuple(
    (f"strategy_{strategy}_eurusd_mt5_{variant}", variant)
    for strategy in ("a", "b")
    for variant in ("standard", "candidate")
)


def _path(name: str) -> Path:
    return REPO_ROOT / "configs/experiments" / f"{name}.yaml"


def _load(name: str) -> ExperimentV2:
    return load_experiment_v2(
        _path(name),
        repo_root=REPO_ROOT,
        registry=INITIAL_CATALOG,
        metric_set_versions=METRIC_SET_VERSIONS,
    )


def _policy() -> dict[str, Any]:
    policy: dict[str, Any] = load_yaml_mapping(
        REPO_ROOT / "configs/policies/research/research_policy_v7.yaml"
    )
    return policy


@pytest.mark.parametrize(("name", "variant"), CASES)
def test_version_3_has_the_comparison_values_of_the_v7_policy(name: str, variant: str) -> None:
    raw = load_yaml_mapping(_path(f"{name}_v3"))
    standard = _policy()["evaluation_standard"]
    fixed = standard["comparison_basis"]
    costs = fixed["symbols"][SYMBOL]
    assert raw["research_policy"] == {"id": "research_policy", "version": 7}
    # 費用（固定の幅は書かない）・スワップ・スプレッドの幅の表。
    assert raw["cost_model"] == {
        "commission_per_unit": fixed["commission_per_unit"],
        "entry_slippage": costs["entry_slippage"],
        "close_slippage": costs["close_slippage"],
    }
    assert raw["swap_table"] == {
        key: fixed["swap"][key] for key in ("version_id", "research_part_digest")
    }
    assert raw["spread_table"] == costs["spread_table"]
    # 執行・口座・リスク・換算。
    assert raw["execution_policy"]["adverse_fill_limits"] == {SYMBOL: costs["adverse_fill_limit"]}
    assert raw["execution_policy"]["entry_delay_bars"] == fixed["entry_delay_bars"]
    assert {key: raw["account"][key] for key in fixed["account"]} == fixed["account"]
    assert raw["risk_policy"] == fixed["risk_policy"]
    assert raw["conversion_policy"] == fixed["conversion_policy"]
    # データの版（組ごと）。
    assert raw["snapshot"] == standard["basis"]["symbols"][SYMBOL][variant]
    assert raw["conversion_snapshot"] == standard["basis"]["conversion_snapshots"][variant]


@pytest.mark.parametrize(("name", "variant"), CASES)
def test_version_3_loads_and_carries_both_table_references_to_the_run(
    name: str, variant: str
) -> None:
    loaded = _load(f"{name}_v3")
    raw = load_yaml_mapping(_path(f"{name}_v3"))
    assert (loaded.values["id"], loaded.values["version"]) == (name, 3)
    assert (loaded.research_policy.policy_id, loaded.research_policy.version) == (
        "research_policy",
        7,
    )
    spread, swap = loaded.body.spread_table_ref, loaded.body.swap_table_ref
    assert spread is not None and swap is not None
    assert spread.version_id == raw["spread_table"]["version_id"]
    assert spread.research_part_digest == raw["spread_table"]["research_part_digest"]
    assert swap.version_id == raw["swap_table"]["version_id"]


@pytest.mark.parametrize(("name", "variant"), CASES)
def test_version_3_changes_only_the_policy_and_the_costs(name: str, variant: str) -> None:
    old = load_yaml_mapping(_path(f"{name}_v2"))
    new = load_yaml_mapping(_path(f"{name}_v3"))
    changed = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    assert changed == {
        "version",
        "hypothesis",
        "research_policy",
        "cost_model",
        "swap_table",
        "spread_table",
    }
