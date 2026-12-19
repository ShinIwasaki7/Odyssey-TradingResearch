"""幅の表の版の参照の実験設定の入口（D50 第6.1節・決定 P8。第11節の PR 2）。

- 照合 C9: 研究ポリシーの版 7 の形が通貨に幅の表の版を書いていれば、探索の実験の
  `cost_model.spread_table` は必須で、2 つの識別子が完全に一致する。固定の幅の通貨・版 6 以前には
  書けない。
- 表を使う実行の本体は、エンジンの対応（D50 の PR 3）まで作らない（照合の後に読込が拒否する。固定の
  幅に落とさない）。単一実行の実験も同じ。
- run の識別子への入れ方: 幅の表の参照は `cost_model` の宣言に入るので、費用の版参照のダイジェスト
  （`ConfigDigest` と run の識別子の材料）が表の版で変わる。固定の幅の実験の宣言は変わらない。
- 固定の幅の実験は今と同じに読める（版 7 の形の版を指しても固定の幅の通貨なら読める）。

**人工データだけ**: T02 の人工の作業場と、人工の表の版の識別子（本物の表の版を指さない。表は
読まない）。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app.config import ConfigError
from odyssey_fx.app.config.experiment import policy_ref_of
from odyssey_fx.app.config.experiment_v2 import ExperimentV2, load_experiment_v2
from odyssey_fx.app.config.loader import load_yaml_mapping
from odyssey_fx.backtest.domain.policies import FixedSpread
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_VERSIONS
from odyssey_fx.marketdata.domain.spread_table import SpreadTableRef
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from tests.fixtures.evaluation.research_policies import (
    TEST_COMPARISON_BASIS_V6,
    TEST_SWAP_RESEARCH_PART_DIGEST,
    TEST_SWAP_VERSION_ID,
    append_registry_entry,
    policy_v3_text,
    write_policy,
)
from tests.fixtures.evaluation.search_experiments import TWO_FOLD_SPLIT, write_search_experiment
from tests.integration.app.test_policy_v6_swap_entry import _Setup, _swap_text, build_setup

#: 4 試行ともコンパイルが通る 2 軸（`test_policy_v6_swap_entry.py` と同じ）。
AXES: Final = (
    "    - {instance: m15_ema, parameter: period, values: [10, 20]}\n"
    "    - {instance: stop_level, parameter: lookback, values: [10, 20]}"
)
#: 人工の表の版の参照（本物の表の版を指さない）。
TABLE: Final = SpreadTableRef(version_id="3" * 64, research_part_digest="4" * 64)
_FIXED: Final = 'spread_offset: "0.02"'
_POLICY_FIXED: Final = 'spread_offset: "0.02",'
_COMMISSION: Final = 'commission_per_unit: "0.001"'


def _table_text(ref: SpreadTableRef) -> str:
    return (
        f'spread_table: {{version_id: "{ref.version_id}",'
        f' research_part_digest: "{ref.research_part_digest}"}}'
    )


@pytest.fixture(scope="module")
def setup(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Setup]:
    """第 6 版の形の作業場（`test_policy_v6_swap_entry.build_setup`）に、版 7 の形の試験用の版を
    2 つ足す: 版 7 は USDJPY に人工の表の版を書いた版、版 8 は USDJPY も固定の幅のままの版 7 の
    形。"""
    built = build_setup(tmp_path_factory.mktemp("spread-table-entry"))
    repo = built.repo
    v6 = (repo / "configs/policies/research/research_policy_v6.yaml").read_text(encoding="utf-8")
    comparison = TEST_COMPARISON_BASIS_V6.replace(
        TEST_SWAP_VERSION_ID, built.ref.version_id
    ).replace(TEST_SWAP_RESEARCH_PART_DIGEST, built.ref.research_part_digest)
    assert comparison in v6
    basis = v6.split("  basis:\n", 1)[1].split("\n  comparison_basis:\n", 1)[0]
    common = {
        "split": TWO_FOLD_SPLIT,
        "purpose": "  purpose: STANDARD",
        "basis": "  basis:\n" + basis,
    }
    assert comparison.count(_POLICY_FIXED) == 1
    with_table = comparison.replace(_POLICY_FIXED, _table_text(TABLE) + ",")
    write_policy(
        repo,
        "research_policy",
        7,
        policy_v3_text(version=7, replace={**common, "comparison_basis": with_table}),
    )
    append_registry_entry(repo, "research_policy", 7)
    write_policy(
        repo,
        "research_policy",
        8,
        policy_v3_text(version=8, replace={**common, "comparison_basis": comparison}),
    )
    append_registry_entry(repo, "research_policy", 8)
    yield built


def _load(path: Path, repo: Path) -> ExperimentV2:
    return load_experiment_v2(
        path, repo_root=repo, registry=INITIAL_CATALOG, metric_set_versions=METRIC_SET_VERSIONS
    )


def _refused(path: Path, repo: Path) -> str:
    with pytest.raises(ConfigError) as caught:
        _load(path, repo)
    return str(caught.value)


def _search(
    setup: _Setup, name: str, *, policy_version: int = 7, spread: str | None = None
) -> Path:
    """探索の実験設定（手数料 0・作業場のスワップの値の版）。

    `spread` は固定の幅の行の代わりに書く行。
    """
    path = write_search_experiment(
        setup.repo, f"{name}.yaml", experiment_id=name, axes=AXES, policy_version=policy_version
    )
    text = path.read_text(encoding="utf-8")
    assert text.count(_COMMISSION) == 1 and text.count(_FIXED) == 1
    text = text.replace(_COMMISSION, 'commission_per_unit: "0"')
    if spread is not None:
        text = text.replace(_FIXED, spread)
    path.write_text(text + _swap_text(setup.ref), encoding="utf-8")
    return path


def _single(setup: _Setup, name: str, spread: str) -> Path:
    base = setup.workspace.experiment("none")
    text = base.read_text(encoding="utf-8").replace("id: strategy_b_t02_none\n", f"id: {name}\n")
    assert text.count(_FIXED) == 1
    path = base.parent / f"{name}.yaml"
    path.write_text(text.replace(_FIXED, spread), encoding="utf-8")
    return path


# --- 照合 C9 ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "written", "expected"),
    [
        (
            "version_id",
            SpreadTableRef(version_id="a" * 64, research_part_digest=TABLE.research_part_digest),
            "照合 C9 cost_model.spread_table.version_id",
        ),
        (
            "research_part_digest",
            SpreadTableRef(version_id=TABLE.version_id, research_part_digest="b" * 64),
            "照合 C9 cost_model.spread_table.research_part_digest",
        ),
    ],
)
def test_c9_a_search_must_write_the_spread_table_of_the_policy(
    setup: _Setup, case: str, written: SpreadTableRef, expected: str
) -> None:
    message = _refused(_search(setup, f"c9_{case}", spread=_table_text(written)), setup.repo)
    assert expected in message
    assert getattr(TABLE, case) in message


def test_c9_a_search_with_the_fixed_spread_is_refused_where_the_policy_has_a_table(
    setup: _Setup,
) -> None:
    message = _refused(_search(setup, "c9_fixed_on_table"), setup.repo)
    assert "照合 C9" in message and "幅の表の版を書いている" in message
    assert TABLE.version_id in message and TABLE.research_part_digest in message
    # 固定の幅の値の照合 C5 には寄せない（研究ポリシーのその通貨に固定の幅は無い）。
    assert "照合 C5" not in message


def test_c9_a_search_cannot_write_a_spread_table_where_the_policy_has_the_fixed_spread(
    setup: _Setup,
) -> None:
    path = _search(setup, "c9_table_on_fixed", policy_version=8, spread=_table_text(TABLE))
    message = _refused(path, setup.repo)
    assert "照合 C9" in message and "固定の幅" in message


def test_c9_a_search_on_v6_cannot_write_a_spread_table(setup: _Setup) -> None:
    path = _search(setup, "c9_table_on_v6", policy_version=6, spread=_table_text(TABLE))
    message = _refused(path, setup.repo)
    assert "照合 C9" in message and "第 6 版以前" in message


# --- 表を使う実行の本体は PR 3 まで作らない ---------------------------------------------


def test_a_matching_search_is_refused_until_the_engine_uses_the_table(setup: _Setup) -> None:
    message = _refused(_search(setup, "c9_ok", spread=_table_text(TABLE)), setup.repo)
    assert "まだ実行の本体を作れない" in message and "PR 3" in message
    assert "照合 C9" not in message


def test_a_single_run_with_a_spread_table_is_refused_until_the_engine_uses_the_table(
    setup: _Setup,
) -> None:
    message = _refused(_single(setup, "single_table", _table_text(TABLE)), setup.repo)
    assert "まだ実行の本体を作れない" in message


@pytest.mark.parametrize(
    ("spread", "expected"),
    [
        (f"{_FIXED}\n  {_table_text(TABLE)}", "どちらか 1 つだけ"),
        ("", "どちらか 1 つだけ"),
        ('spread_table: {version_id: "A", research_part_digest: "4"}', "16 進 64 文字"),
    ],
)
def test_a_malformed_spread_in_the_cost_model_is_refused(
    setup: _Setup, spread: str, expected: str
) -> None:
    assert expected in _refused(_single(setup, "single_malformed", spread), setup.repo)


# --- 固定の幅の実験は今と同じ・run の識別子への入れ方 ------------------------------------


@pytest.mark.parametrize("policy_version", [6, 8])
def test_a_fixed_spread_search_loads_as_before(setup: _Setup, policy_version: int) -> None:
    loaded = _load(
        _search(setup, f"fixed_v{policy_version}", policy_version=policy_version), setup.repo
    )
    spread = loaded.body.cost_model.spread_model
    assert isinstance(spread, FixedSpread)
    assert str(spread.offset.value) == "0.02"


def test_the_spread_table_enters_the_cost_reference_of_the_run_identity(setup: _Setup) -> None:
    """表の版は `cost_model` の宣言に入り、費用の版参照（`ConfigDigest` の材料）を変える。固定の幅の
    実験の宣言と費用の版参照は、表の欄を足す前と同じ（宣言の写しから作るので変わらない）。"""
    fixed = load_yaml_mapping(_single(setup, "id_fixed", _FIXED))["cost_model"]
    loaded = _load(_single(setup, "id_fixed_loaded", _FIXED), setup.repo)
    assert loaded.body.policy_ref("cost") == policy_ref_of("cost", fixed)
    assert set(fixed) == {
        "commission_per_unit",
        "entry_slippage",
        "close_slippage",
        "spread_offset",
    }
    one = load_yaml_mapping(_single(setup, "id_one", _table_text(TABLE)))["cost_model"]
    other = SpreadTableRef(version_id="5" * 64, research_part_digest=TABLE.research_part_digest)
    two = load_yaml_mapping(_single(setup, "id_two", _table_text(other)))["cost_model"]
    digests = {policy_ref_of("cost", item).digest for item in (fixed, one, two)}
    assert len(digests) == 3
