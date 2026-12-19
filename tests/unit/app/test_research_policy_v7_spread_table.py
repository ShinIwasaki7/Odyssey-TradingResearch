"""研究ポリシーの版 7 の形（通貨ごとの幅を固定の幅か幅の表の版で書く。D50 第6.1節・決定 P8）の
読込と検査 E14（D50 の実装 PR 2）。

- 第 7 版のファイルと登録簿の行はこの PR に入れない（登録は D50 の PR 6）。試験用の研究ポリシー
  （`tests/fixtures/evaluation/research_policies.py`）で確かめる。表の版の識別子は人工の値で、本物の
  表の版を指さない。
- 版 6 以下の形・型・正規化の形は変えない（版 6 に `spread_table` を書けば拒否する）。

テストは設定ファイルだけを読み、snapshot も価格も表の値も戦略の成績も読まない。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.research_policy import load_research_policy, research_policy_path
from odyssey_fx.common.canonical import encode
from odyssey_fx.evaluation.adapters.fs_store import _evaluation_standard_of
from odyssey_fx.evaluation.domain.policy_basis import (
    PerSymbolComparisonBasisV6,
    PerSymbolComparisonBasisV7,
    SpreadTableBasis,
    SymbolCostsV7,
)
from odyssey_fx.evaluation.domain.research_policy import ResearchPolicy
from odyssey_fx.evaluation.domain.search import EvaluationStandardV5
from odyssey_fx.marketdata.domain.spread_table import SpreadTableRef
from tests.fixtures.evaluation.research_policies import policy_v3_text, write_policy

#: 試験用の幅の表の版の参照（人工の値。本物の表の版を指さない）。
TABLE_VERSION_ID: Final = "3" * 64
TABLE_RESEARCH_PART_DIGEST: Final = "4" * 64
_FIXED: Final = 'spread_offset: "0.02",'
_TABLE: Final = (
    f'spread_table: {{version_id: "{TABLE_VERSION_ID}",'
    f' research_part_digest: "{TABLE_RESEARCH_PART_DIGEST}"}},'
)


def _load(root: Path, version: int, text: str) -> ResearchPolicy:
    write_policy(root, "research_policy", version, text)
    return load_research_policy(
        research_policy_path(root, "research_policy", version),
        policy_id="research_policy",
        version=version,
        repo_root=root,
    )


def _refused(root: Path, version: int, text: str) -> str:
    with pytest.raises(ConfigError) as caught:
        _load(root, version, text)
    return str(caught.value)


def _replaced(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, old
    return text.replace(old, new)


def _v7_text(spread: str = _TABLE) -> str:
    return _replaced(policy_v3_text(version=7), _FIXED, spread)


def _v7_basis(root: Path, text: str) -> PerSymbolComparisonBasisV7:
    standard = _load(root, 7, text).evaluation_standard
    assert isinstance(standard, EvaluationStandardV5)
    basis = standard.comparison_basis
    assert isinstance(basis, PerSymbolComparisonBasisV7)
    return basis


def test_a_v7_policy_reads_the_spread_table_of_a_symbol(tmp_path: Path) -> None:
    # 前提のファイルの照合（RP4-7・RP4-8）も通る（幅は表なので pip の写しで照らさない）。
    basis = _v7_basis(tmp_path, _v7_text())
    table = basis.spread_table_of("USDJPY")
    assert table == SpreadTableBasis(
        version_id=TABLE_VERSION_ID, research_part_digest=TABLE_RESEARCH_PART_DIGEST
    )
    assert table.ref == SpreadTableRef(
        version_id=TABLE_VERSION_ID, research_part_digest=TABLE_RESEARCH_PART_DIGEST
    )
    costs = basis.costs_of("USDJPY")
    assert isinstance(costs, SymbolCostsV7)
    assert costs.spread_offset is None
    assert str(costs.entry_slippage) == "0.01"
    # 版 6 の欄（スワップの値の版）はそのまま。
    assert isinstance(basis, PerSymbolComparisonBasisV6)


def test_a_v7_policy_may_keep_the_fixed_spread_of_a_symbol(tmp_path: Path) -> None:
    basis = _v7_basis(tmp_path, policy_v3_text(version=7))
    assert basis.spread_table_of("USDJPY") is None
    costs = basis.costs_of("USDJPY")
    assert isinstance(costs, SymbolCostsV7)
    assert str(costs.spread_offset) == "0.02"


@pytest.mark.parametrize(
    "spread",
    [
        # 両方を書く。
        f"{_FIXED} {_TABLE}",
        # どちらも書かない。
        "",
    ],
)
def test_e14_a_v7_symbol_writes_exactly_one_spread(tmp_path: Path, spread: str) -> None:
    message = _refused(tmp_path, 7, _v7_text(spread))
    assert "どちらか 1 つだけ" in message and "E14" in message


@pytest.mark.parametrize("version", [4, 5, 6])
def test_e14_a_policy_before_v7_cannot_write_a_spread_table(tmp_path: Path, version: int) -> None:
    text = _replaced(policy_v3_text(version=version), _FIXED, _TABLE)
    message = _refused(tmp_path, version, text)
    assert "spread_table" in message and "E14" in message


def test_e14_a_policy_before_v7_needs_the_fixed_spread(tmp_path: Path) -> None:
    message = _refused(tmp_path, 6, _replaced(policy_v3_text(version=6), _FIXED, ""))
    assert "spread_offset" in message and "E14" in message


@pytest.mark.parametrize(
    "written",
    [
        'spread_table: {version_id: "A", research_part_digest: "4"},',
        f'spread_table: {{version_id: "{TABLE_VERSION_ID}"}},',
        (
            f'spread_table: {{version_id: "{TABLE_VERSION_ID}",'
            f' research_part_digest: "{TABLE_RESEARCH_PART_DIGEST}", extra: "x"}},'
        ),
    ],
)
def test_a_malformed_spread_table_is_refused(tmp_path: Path, written: str) -> None:
    _refused(tmp_path, 7, _v7_text(written))


@pytest.mark.parametrize(
    ("old", "new"),
    [(TABLE_VERSION_ID, "7" * 64), (TABLE_RESEARCH_PART_DIGEST, "8" * 64)],
)
def test_the_spread_table_is_in_the_policy_digest(tmp_path: Path, old: str, new: str) -> None:
    text = _v7_text()
    before = _load(tmp_path, 7, text).digest
    after = _load(tmp_path, 7, _replaced(text, old, new)).digest
    assert before != after


@pytest.mark.parametrize("table", [True, False])
def test_a_v7_standard_survives_the_manifest_round_trip(tmp_path: Path, table: bool) -> None:
    """記録票の正規化形から版 7 の型へ戻せる（保存した記録票の読み直し。D07 §19.2）。"""
    text = _v7_text() if table else policy_v3_text(version=7)
    standard = _load(tmp_path, 7, text).evaluation_standard
    restored = _evaluation_standard_of(json.loads(encode(standard)))
    assert isinstance(restored.comparison_basis, PerSymbolComparisonBasisV7)
    assert restored == standard
    assert encode(restored) == encode(standard)


def test_a_v6_standard_keeps_the_v6_type_and_canonical_form(tmp_path: Path) -> None:
    """版 6 の型の正規化の形に `spread_table` の鍵が増えない（第 6 版の識別子を変えない）。"""
    standard = _load(tmp_path, 6, policy_v3_text(version=6)).evaluation_standard
    assert standard is not None
    assert type(standard.comparison_basis) is PerSymbolComparisonBasisV6
    assert b"spread_table" not in encode(standard)
    restored = _evaluation_standard_of(json.loads(encode(standard)))
    assert type(restored.comparison_basis) is PerSymbolComparisonBasisV6
