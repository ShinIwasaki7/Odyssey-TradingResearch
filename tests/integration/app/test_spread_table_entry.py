"""幅の表の版の参照の実験設定の入口（D50 第6.1節・決定 P8。第11節の PR 2・PR 3）。

- 書き場所: スワップと同じく実験設定の最上位の `spread_table`（D50 の実装 PR 3 の確認ページの答え
  問い 1 = B）。書いた実験は費用の欄に固定の幅を書かない。PR 2 の形（費用の欄の中の
  `spread_table`）は知らない欄として拒否する（PR 3 の仮置き）。
- 照合 C9: 研究ポリシーの版 7 の形が通貨に幅の表の版を書いていれば、探索の実験の `spread_table` は
  必須で、2 つの識別子が完全に一致する。版 6 以前には書けない。単一実行の実験には当てない（同じ
  答えの 問い 2 = A。スワップと同じ）。
- run の識別子への入れ方: 参照は実行の本体と run の設定の欄（`spread_table_ref`）に入る。費用の
  版参照（費用の欄の宣言のダイジェスト）は表の版で変わらない（PR 2 の確認ページの答え 仮置き 1 =
  C の行き着く形）。
- 固定の幅の実験は今と同じに読める。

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
from odyssey_fx.backtest.domain.policies import FixedSpread, TimeTableSpread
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
    """第 6 版の形の作業場（`test_policy_v6_swap_entry.build_setup`）に、版 7 の形の試験用の版
    （USDJPY に人工の表の版を書いた版）を足す。"""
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
    yield built


def _load(path: Path, repo: Path) -> ExperimentV2:
    return load_experiment_v2(
        path, repo_root=repo, registry=INITIAL_CATALOG, metric_set_versions=METRIC_SET_VERSIONS
    )


def _refused(path: Path, repo: Path) -> str:
    with pytest.raises(ConfigError) as caught:
        _load(path, repo)
    return str(caught.value)


def _drop_fixed(text: str) -> str:
    """費用の欄の固定の幅の行を除く（表を使う実験は費用の欄に固定の幅を書かない）。"""
    line = f"  {_FIXED}\n"
    assert text.count(line) == 1
    return text.replace(line, "")


def _search(
    setup: _Setup,
    name: str,
    *,
    policy_version: int = 7,
    table: SpreadTableRef | None = None,
) -> Path:
    """探索の実験設定（手数料 0・作業場のスワップの値の版）。`table` を渡すと、費用の欄の固定の幅を
    除いて最上位に幅の表の版を書く。"""
    path = write_search_experiment(
        setup.repo, f"{name}.yaml", experiment_id=name, axes=AXES, policy_version=policy_version
    )
    text = path.read_text(encoding="utf-8")
    assert text.count(_COMMISSION) == 1 and text.count(_FIXED) == 1
    text = text.replace(_COMMISSION, 'commission_per_unit: "0"')
    suffix = _swap_text(setup.ref)
    if table is not None:
        text = _drop_fixed(text)
        suffix += _table_text(table) + "\n"
    path.write_text(text + suffix, encoding="utf-8")
    return path


def _single(
    setup: _Setup,
    name: str,
    *,
    table: SpreadTableRef | None = None,
    keep_fixed: bool = False,
    cost_line: str | None = None,
    top: str | None = None,
) -> Path:
    """単一実行の実験設定（研究ポリシー第 1 版を指す T02 の設定の写し）。"""
    base = setup.workspace.experiment("none")
    text = base.read_text(encoding="utf-8").replace("id: strategy_b_t02_none\n", f"id: {name}\n")
    assert text.count(_FIXED) == 1
    if cost_line is not None:
        text = text.replace(_FIXED, cost_line)
    elif table is not None and not keep_fixed:
        text = _drop_fixed(text)
    if table is not None:
        text += _table_text(table) + "\n"
    if top is not None:
        text += top + "\n"
    path = base.parent / f"{name}.yaml"
    path.write_text(text, encoding="utf-8")
    return path


# --- 照合 C9 ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "written", "expected"),
    [
        (
            "version_id",
            SpreadTableRef(version_id="a" * 64, research_part_digest=TABLE.research_part_digest),
            "照合 C9 spread_table.version_id",
        ),
        (
            "research_part_digest",
            SpreadTableRef(version_id=TABLE.version_id, research_part_digest="b" * 64),
            "照合 C9 spread_table.research_part_digest",
        ),
    ],
)
def test_c9_a_search_must_write_the_spread_table_of_the_policy(
    setup: _Setup, case: str, written: SpreadTableRef, expected: str
) -> None:
    message = _refused(_search(setup, f"c9_{case}", table=written), setup.repo)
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


def test_c9_a_search_on_v6_cannot_write_a_spread_table(setup: _Setup) -> None:
    path = _search(setup, "c9_table_on_v6", policy_version=6, table=TABLE)
    message = _refused(path, setup.repo)
    assert "照合 C9" in message and "第 6 版以前" in message


# --- 表を使う実行の本体（PR 3 から作れる） ------------------------------------------------


def test_a_matching_search_loads_with_the_table(setup: _Setup) -> None:
    loaded = _load(_search(setup, "c9_ok", table=TABLE), setup.repo)
    assert loaded.body.spread_table_ref == TABLE
    assert loaded.body.cost_model.spread_model == TimeTableSpread(ref=TABLE)


def test_a_single_run_is_not_checked_against_the_policy(setup: _Setup) -> None:
    # 単一実行の実験は研究ポリシー（ここでは第 1 版）と照らさない（問い 2 = A。スワップと同じ）。
    other = SpreadTableRef(version_id="5" * 64, research_part_digest="6" * 64)
    loaded = _load(_single(setup, "single_table", table=other), setup.repo)
    assert loaded.body.spread_table_ref == other
    assert loaded.body.cost_model.spread_model == TimeTableSpread(ref=other)
    config = loaded.body.with_run_interval(loaded.run_interval)  # type: ignore[arg-type]
    assert config.spread_table_ref == other


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"table": TABLE, "keep_fixed": True}, "`cost_model.spread_offset`（固定の幅）を書かない"),
        ({"cost_line": 'entry_delay_note: "x"'}, "Extra inputs"),
        ({"cost_line": _table_text(TABLE)}, "spread_table"),
        ({"cost_line": "", "top": None}, "`cost_model.spread_offset`（固定の幅）を書くこと"),
        ({"top": 'spread_table: {version_id: "A", research_part_digest: "4"}'}, "16 進 64 文字"),
        ({"top": "spread_table: null"}, "null は書けない"),
    ],
)
def test_malformed_spread_declarations_are_refused(
    setup: _Setup, kwargs: dict[str, object], expected: str
) -> None:
    message = _refused(_single(setup, "single_malformed", **kwargs), setup.repo)  # type: ignore[arg-type]
    assert expected in message


# --- 固定の幅の実験は今と同じ・run の識別子への入れ方 ------------------------------------


def test_a_fixed_spread_search_loads_as_before(setup: _Setup) -> None:
    loaded = _load(_search(setup, "fixed_v6", policy_version=6), setup.repo)
    spread = loaded.body.cost_model.spread_model
    assert isinstance(spread, FixedSpread)
    assert str(spread.offset.value) == "0.02"
    assert loaded.body.spread_table_ref is None


def test_the_spread_table_enters_the_run_identity_through_the_run_config_field(
    setup: _Setup,
) -> None:
    """表の版は実行の本体の欄（run の設定の `spread_table_ref`）に入り、費用の版参照は表の版で変わら
    ない。固定の幅の実験の宣言と費用の版参照は今までと同じ（宣言の写しから作るので変わらない）。"""
    fixed = load_yaml_mapping(_single(setup, "id_fixed"))["cost_model"]
    loaded = _load(_single(setup, "id_fixed_loaded"), setup.repo)
    assert loaded.body.policy_ref("cost") == policy_ref_of("cost", fixed)
    assert set(fixed) == {
        "commission_per_unit",
        "entry_slippage",
        "close_slippage",
        "spread_offset",
    }
    other = SpreadTableRef(version_id="5" * 64, research_part_digest=TABLE.research_part_digest)
    one = _load(_single(setup, "id_one", table=TABLE), setup.repo)
    two = _load(_single(setup, "id_two", table=other), setup.repo)
    assert one.body.policy_ref("cost") == two.body.policy_ref("cost")
    assert one.body.policy_ref("cost") != loaded.body.policy_ref("cost")
    assert (one.body.spread_table_ref, two.body.spread_table_ref) == (TABLE, other)
