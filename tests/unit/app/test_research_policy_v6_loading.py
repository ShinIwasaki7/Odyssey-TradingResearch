"""研究ポリシーの版 6 の読込の型と読込時の検査 E13（研究ポリシー第 6 版の設計 D34 §3・§4.1・§6、
§12 の受入テスト PV6-2・PV6-5。実装 PR 6-1）。

- 第 6 版のファイルと登録簿の行はこの PR に入れない（D34 §13.1、登録は 6-3）。
  テスト用の研究ポリシーと登録簿（テストの中のリポジトリのルートディレクトリ。`tests/fixtures/evaluation/research_policies.py`）で
  確かめる。
  値の版の識別子は人工の値で、本物の値の版を指さない。
- 版 1〜5 のファイル・ダイジェスト・登録簿の行と、版 5 を指す既存の実験設定の読込は変わらない
  （PV6-5。記録票の識別子と予測 `ConfigDigest` の固定値は
  `tests/integration/app/test_policy_v6_swap_entry.py`）。

テストは設定ファイルと人工の実験設定だけを読み、snapshot も価格も値の版も戦略の成績も読まない。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app.config.experiment_v2 import load_experiment_v2
from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from odyssey_fx.app.config.research_policy import (
    load_research_policy,
    load_research_policy_registry,
    research_policy_path,
    research_policy_registry_path,
    verify_registered,
)
from odyssey_fx.common.canonical import encode
from odyssey_fx.evaluation.adapters.fs_store import _evaluation_standard_of
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_VERSIONS
from odyssey_fx.evaluation.domain.policy_basis import (
    PerSymbolComparisonBasis,
    PerSymbolComparisonBasisV6,
    SwapBasis,
)
from odyssey_fx.evaluation.domain.research_policy import ResearchPolicy
from odyssey_fx.evaluation.domain.search import EvaluationStandardV5
from odyssey_fx.marketdata.domain.swap_table import SwapTableRef
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from tests.fixtures.evaluation.research_policies import (
    TEST_COMPARISON_BASIS_V4,
    TEST_COMPARISON_BASIS_V6,
    TEST_SWAP_RESEARCH_PART_DIGEST,
    TEST_SWAP_VERSION_ID,
    append_registry_entry,
    policy_v3_text,
    write_policy,
)

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
#: 登録簿の版 1〜5 のダイジェスト（`configs/policies/research/registry.yaml`。変えない）。
REGISTERED_DIGESTS: Final = {
    1: "f31c6088a0ff8447a6003a9c56dbf44d45f0ab71046879f1e6b1178876c71aef",
    2: "c8903543b93db0aca60ff457f382d8cc8c8304ac11ff5c2402661e0400fe2426",
    3: "f2e5d8f47489beac23d340438684aafc20c83ff7c7a1619e2aa6eb4b94ef1c3b",
    4: "5e9ac02b3e8102479ad843852833757acc0b92747501af823b2f940aecfc7149",
    5: "3aff86c5c46f3848e060dfa2ace1d9971e84146c4c7a84190c28eefb8ef8f663",
}
_SWAP_BLOCK: Final = TEST_COMPARISON_BASIS_V6.split("\n    swap:\n", 1)[1]


def _load_policy(root: Path, version: int, text: str) -> ResearchPolicy:
    write_policy(root, "research_policy", version, text)
    return load_research_policy(
        research_policy_path(root, "research_policy", version),
        policy_id="research_policy",
        version=version,
        repo_root=root,
    )


def _refused_policy(root: Path, version: int, text: str) -> str:
    with pytest.raises(ConfigError) as caught:
        _load_policy(root, version, text)
    return str(caught.value)


def _replaced(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, old
    return text.replace(old, new)


def _v6_basis(root: Path, text: str | None = None) -> PerSymbolComparisonBasisV6:
    standard = _load_policy(root, 6, text or policy_v3_text(version=6)).evaluation_standard
    assert isinstance(standard, EvaluationStandardV5)
    basis = standard.comparison_basis
    assert isinstance(basis, PerSymbolComparisonBasisV6)
    return basis


# --- 版 6 の型と読込 -------------------------------------------------------------------------


def test_a_test_v6_policy_reads_the_swap_basis_and_matches_its_registry_line(
    tmp_path: Path,
) -> None:
    basis = _v6_basis(tmp_path)
    assert basis.swap == SwapBasis(
        version_id=TEST_SWAP_VERSION_ID,
        research_part_digest=TEST_SWAP_RESEARCH_PART_DIGEST,
        early_period_method="R",
    )
    assert basis.swap.ref == SwapTableRef(
        version_id=TEST_SWAP_VERSION_ID, research_part_digest=TEST_SWAP_RESEARCH_PART_DIGEST
    )
    assert str(basis.commission_per_unit) == "0"
    append_registry_entry(tmp_path, "research_policy", 6)
    registry = research_policy_registry_path(tmp_path)
    policy = load_research_policy(
        research_policy_path(tmp_path, "research_policy", 6),
        policy_id="research_policy",
        version=6,
        repo_root=tmp_path,
    )
    verify_registered(policy, load_research_policy_registry(registry), registry_path=registry)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (TEST_SWAP_VERSION_ID, "7" * 64),
        (TEST_SWAP_RESEARCH_PART_DIGEST, "8" * 64),
    ],
)
def test_the_swap_basis_is_in_the_policy_digest(tmp_path: Path, old: str, new: str) -> None:
    text = policy_v3_text(version=6)
    before = _load_policy(tmp_path, 6, text).digest
    after = _load_policy(tmp_path, 6, _replaced(text, old, new)).digest
    assert before != after


def test_a_v6_standard_survives_the_manifest_round_trip(tmp_path: Path) -> None:
    """記録票の正規化形から版 6 の型へ戻せる（保存した記録票の読み直し。D07 §19.2）。"""
    standard = _load_policy(tmp_path, 6, policy_v3_text(version=6)).evaluation_standard
    restored = _evaluation_standard_of(json.loads(encode(standard)))
    assert isinstance(restored.comparison_basis, PerSymbolComparisonBasisV6)
    assert restored == standard
    assert encode(restored) == encode(standard)


def test_a_v5_standard_keeps_the_v5_type_and_canonical_form(tmp_path: Path) -> None:
    standard = _load_policy(tmp_path, 5, policy_v3_text(version=5)).evaluation_standard
    assert standard is not None
    assert type(standard.comparison_basis) is PerSymbolComparisonBasis
    assert b'"swap"' not in encode(standard)
    restored = _evaluation_standard_of(json.loads(encode(standard)))
    assert type(restored.comparison_basis) is PerSymbolComparisonBasis
    assert restored == standard


# --- PV6-2: 検査 E13 --------------------------------------------------------------------------


def test_pv6_2_a_v6_without_swap_is_refused(tmp_path: Path) -> None:
    text = policy_v3_text(version=6, replace={"comparison_basis": TEST_COMPARISON_BASIS_V4})
    message = _refused_policy(tmp_path, 6, text)
    assert "E13" in message and "必ず書く" in message


def test_pv6_2_a_v5_with_swap_is_refused(tmp_path: Path) -> None:
    text = policy_v3_text(version=5, replace={"comparison_basis": TEST_COMPARISON_BASIS_V6})
    message = _refused_policy(tmp_path, 5, text)
    assert "E13" in message and "書けない" in message


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("early_period_method: R", "early_period_method: UNSELECTED", "early_period_method"),
        ("early_period_method: R", "early_period_method: r", "early_period_method"),
        (TEST_SWAP_VERSION_ID, TEST_SWAP_VERSION_ID[:63], "version_id"),
        (TEST_SWAP_VERSION_ID, "A" * 64, "version_id"),
        (TEST_SWAP_RESEARCH_PART_DIGEST, "g" * 64, "research_part_digest"),
    ],
)
def test_pv6_2_a_malformed_swap_basis_is_refused(
    tmp_path: Path, old: str, new: str, expected: str
) -> None:
    text = _replaced(policy_v3_text(version=6), old, new)
    message = _refused_policy(tmp_path, 6, text)
    assert expected in message


@pytest.mark.parametrize("missing", ["version_id", "research_part_digest", "early_period_method"])
def test_pv6_2_a_swap_basis_without_a_key_is_refused(tmp_path: Path, missing: str) -> None:
    lines = [line for line in _SWAP_BLOCK.split("\n") if not line.strip().startswith(missing)]
    text = _replaced(
        policy_v3_text(version=6), "    swap:\n" + _SWAP_BLOCK, "    swap:\n" + "\n".join(lines)
    )
    assert missing in _refused_policy(tmp_path, 6, text)


def test_pv6_2_an_unknown_key_in_the_swap_basis_is_refused(tmp_path: Path) -> None:
    text = _replaced(
        policy_v3_text(version=6),
        "      early_period_method: R",
        "      early_period_method: R\n      modeled: true",
    )
    assert "modeled" in _refused_policy(tmp_path, 6, text)


# --- PV6-5: 登録済みの版と既存の実験設定は変わらない ---------------------------------------------


def test_pv6_5_the_registered_v1_to_v5_digests_are_unchanged() -> None:
    registered = load_research_policy_registry(research_policy_registry_path(REPO_ROOT))
    for entry in registered:
        if entry.version > 5:  # 第 6 版の行は登録の PR（6-3）が足す
            continue
        policy = load_research_policy(
            research_policy_path(REPO_ROOT, "research_policy", entry.version),
            policy_id="research_policy",
            version=entry.version,
            repo_root=REPO_ROOT,
        )
        assert policy.digest == entry.digest
        assert entry.digest.hex == REGISTERED_DIGESTS[entry.version]
    assert {entry.version for entry in registered} >= set(REGISTERED_DIGESTS)


def _existing_v5_experiments() -> list[Path]:
    found = []
    for path in sorted((REPO_ROOT / "configs/experiments").glob("*.yaml")):
        reference = load_yaml_mapping(path).get("research_policy")
        if isinstance(reference, dict) and reference.get("version") == 5:
            found.append(path)
    return found


EXISTING_V5: Final = _existing_v5_experiments()


@pytest.mark.parametrize("path", EXISTING_V5, ids=[path.name for path in EXISTING_V5])
def test_pv6_5_the_existing_experiments_on_v5_load_without_swaps(path: Path) -> None:
    loaded = load_experiment_v2(
        path,
        repo_root=REPO_ROOT,
        registry=INITIAL_CATALOG,
        metric_set_versions=METRIC_SET_VERSIONS,
    )
    assert loaded.policy.version == 5
    assert loaded.body.swap_table_ref is None
    assert loaded.body.cost_model.swap_modeled is False
    assert "swap_table" not in loaded.values


def test_pv6_5_there_are_existing_experiments_on_v5() -> None:
    """上のテストが空振りしないこと（第 5 版を指す実験設定がリポジトリにある）。"""
    assert EXISTING_V5
