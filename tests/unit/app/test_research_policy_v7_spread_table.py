"""研究ポリシーの版 7 の形（通貨ごとの幅を幅の表の版で書く。D50 第6.1節・決定 P8）の読込と検査 E14
（D50 の実装 PR 2）。

- D50 v0.8（PR #516 の確認ページ 1 回目の答え 2 = D・4 = B）: 第 7 版では全通貨が同じ 1 つの表の版を
  指す。固定の幅との混在・全通貨が固定の幅の形・通貨によって違う表の版は拒否する。

- 第 7 版のファイルと登録簿の行はこの PR に入れない（登録は D50 の PR 6）。テスト用の研究ポリシー
  （`tests/fixtures/evaluation/research_policies.py`）で確かめる。表の版の識別子は人工の値で、本物の
  表の版を指さない。
- 版 6 以下の形・型・正規化の形は変えない（版 6 に `spread_table` を書けば拒否する）。

テストは設定ファイルだけを読み、snapshot も価格も表の値も戦略の成績も読まない。
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.research_policy import load_research_policy, research_policy_path
from odyssey_fx.common.canonical import encode
from odyssey_fx.common.errors import KernelValueError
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

#: テスト用の幅の表の版の参照（人工の値。本物の表の版を指さない）。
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
    # 版 7 の既定の本文は通貨ごとに表の版を書く（`TEST_COMPARISON_BASIS_V7`）。
    text = policy_v3_text(version=7)
    return text if spread == _TABLE else _replaced(text, _TABLE, spread)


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


def test_e14_a_v7_policy_with_only_fixed_spreads_is_refused(tmp_path: Path) -> None:
    """第 7 版では全通貨が表（全通貨が固定の幅の形も拒否。D50 v0.8、答え 4 = B）。"""
    message = _refused(tmp_path, 7, _v7_text(_FIXED))
    assert "固定の幅" in message and "E14" in message


def _costs(symbol: str, table: SpreadTableBasis | None) -> SymbolCostsV7:
    return SymbolCostsV7(
        symbol=symbol,
        spread_offset=Decimal("0.02") if table is None else None,
        spread_table=table,
        entry_slippage=Decimal("0.01"),
        close_slippage=Decimal("0.01"),
        adverse_fill_limit=Decimal("0.05"),
    )


def _with_symbols(basis: PerSymbolComparisonBasisV7, *costs: SymbolCostsV7) -> None:
    """2 通貨の第 7 版の比較の前提を型で組み立てる（テスト用の研究ポリシーは 1 通貨だけのため）。"""
    PerSymbolComparisonBasisV7(
        **{name: getattr(basis, name) for name in basis.__dataclass_fields__ if name != "symbols"},
        symbols=tuple(costs),
    )


def test_e14_a_v7_basis_refuses_a_fixed_spread_mixed_with_tables(tmp_path: Path) -> None:
    """表と固定の幅の混在は型が拒否する（D50 v0.8 第6.1節、答え 4 = B）。"""
    basis = _v7_basis(tmp_path, _v7_text())
    table = basis.spread_table_of("USDJPY")
    with pytest.raises(KernelValueError, match="固定の幅") as caught:
        _with_symbols(basis, _costs("EURJPY", None), _costs("USDJPY", table))
    assert "E14" in str(caught.value) and "EURJPY" in str(caught.value)


@pytest.mark.parametrize(
    "other",
    [
        SpreadTableBasis(version_id="7" * 64, research_part_digest=TABLE_RESEARCH_PART_DIGEST),
        SpreadTableBasis(version_id=TABLE_VERSION_ID, research_part_digest="8" * 64),
    ],
)
def test_e14_a_v7_basis_refuses_tables_of_different_versions(
    tmp_path: Path, other: SpreadTableBasis
) -> None:
    """1 つの研究ポリシーの中では全通貨が同じ表の版を指す（D50 v0.8 第6.1節、答え 2 = D）。"""
    basis = _v7_basis(tmp_path, _v7_text())
    table = basis.spread_table_of("USDJPY")
    with pytest.raises(KernelValueError, match="違う表の版") as caught:
        _with_symbols(basis, _costs("EURJPY", other), _costs("USDJPY", table))
    assert "E14" in str(caught.value)
    # 同じ表の版なら 2 通貨でも組み立てられる。
    _with_symbols(basis, _costs("EURJPY", table), _costs("USDJPY", table))


def test_e14_a_restored_v7_standard_with_mixed_spreads_is_refused(tmp_path: Path) -> None:
    """記録票の正規化の形から読み直すときも、型の検査 E14 が当たる。"""
    standard = _load(tmp_path, 7, _v7_text()).evaluation_standard
    payload = json.loads(encode(standard))
    (entry,) = payload["comparison_basis"]["symbols"]
    entry["spread_table"] = None
    entry["spread_offset"] = entry["entry_slippage"]
    with pytest.raises(KernelValueError, match="固定の幅"):
        _evaluation_standard_of(payload)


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


def test_a_v7_standard_survives_the_manifest_round_trip(tmp_path: Path) -> None:
    """記録票の正規化形から版 7 の型へ戻せる（保存した記録票の読み直し。D07 §19.2）。"""
    standard = _load(tmp_path, 7, _v7_text()).evaluation_standard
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
