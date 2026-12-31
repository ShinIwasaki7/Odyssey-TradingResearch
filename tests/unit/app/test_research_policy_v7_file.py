"""登録した研究ポリシー第 7 版と採用審査の規則 版 4 のファイル・登録簿の行（D50 第6.1節・
第6.4節・第11節の PR 6）。

- 第 7 版のファイルは登録簿の 1 行（用途 STANDARD）と一致し、第 6 版から変えたのは版の番号と、
  通貨ごとのスプレッド（固定の幅 → 幅の表の版）だけ。ほかの値は第 6 版のまま（D50 第11.1節の
  (2) の 7）。
- 幅の表の版の 2 つの 64 桁は、登録の PR で版管理の `manifest.json` からツールで写した値。この
  テストは表の版のファイルを読まず、写した値を固定値として持つ（第 6 版のテストと同じ。D34 §12）。
- 登録の後は、現行の版（用途 STANDARD の最大の版）が第 7 版になり、仮説カードのツールは第 7 版
  と指標集合 v4 を選ぶ。
- 採用審査の規則 版 4 は版 3 の写しで、行 2 だけ `FITS_WHEN_TABLE`（決定 D50-6 (a)）。登録簿の
  効き始めの行（`effective_after`）は版管理の試行台帳にあり、版 3 の効き始めの行より後。

テストは設定ファイルと試行台帳の行のダイジェストだけを読み、snapshot も価格も表の値も戦略の成績
も読まない（試行台帳の行の中身は出さない）。
"""

from __future__ import annotations

import dataclasses
import difflib
from dataclasses import replace
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app.config.adoption_review import (
    adoption_review_registry_path,
    adoption_review_rules_path,
    load_adoption_review_registry,
    load_adoption_review_rules,
)
from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.research_policy import (
    load_research_policy,
    load_research_policy_registry,
    research_policy_path,
    research_policy_registry_path,
    verify_registered,
)
from odyssey_fx.evaluation.adapters.fs_store import TRIAL_LEDGER_PATH, read_trial_ledger_file
from odyssey_fx.evaluation.application.ports import TrialLedgerContents
from odyssey_fx.evaluation.domain.adoption_review import SpreadRule
from odyssey_fx.evaluation.domain.policy_basis import (
    PerSymbolComparisonBasisV6,
    PerSymbolComparisonBasisV7,
    SpreadTableBasis,
)
from odyssey_fx.evaluation.domain.research_policy import ResearchPolicy, current_standard_version
from odyssey_fx.evaluation.domain.search import EvaluationStandardV5, StandardPurpose
from tools.ops.hypothesis_cards.generate import _metric_set_version, select_policy
from tools.ops.hypothesis_cards.repo import DirView

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
    "research/trial_ledger.jsonl",
)

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
POLICY_DIR: Final = Path("configs/policies/research")
POLICY_V6: Final = POLICY_DIR / "research_policy_v6.yaml"
POLICY_V7: Final = POLICY_DIR / "research_policy_v7.yaml"
SYMBOLS: Final = (
    "USDJPY",
    "EURJPY",
    "GBPJPY",
    "AUDJPY",
    "EURUSD",
    "GBPUSD",
    "AUDUSD",
    "USDCHF",
)
#: 登録簿の版 6 のダイジェスト（変えない）と、読込が計算して登録した版 7 のダイジェスト。
V6_DIGEST: Final = "be59e7217b5ae09df6879300b613d8ba3d76e396693f013b02b47bcca8e63b24"
V7_DIGEST: Final = "e69191e435ba43cfd29a987fc38018a93e0ccb3e1828206f66c38ab649339c80"
#: 第 7 版が固定する承認済みの研究期間の表の版（PR #636）。登録の PR で manifest から
#: ツールで写した。
SPREAD_VERSION_ID: Final = "f3ab2583ea2852df32aa9c37131d31e585221d1177e0056e4c9a43a157bca1b5"
SPREAD_RESEARCH_PART_DIGEST: Final = (
    "17e6dd7852a88f1baf0d5d4693008a3aeb4d3d65689ae3ca7579ea547abf1175"
)
#: 封印の期間を足した後継の表の版（PR #662）。最終検証だけが使い、研究ポリシーには書かない（B6）。
SEALED_SUCCESSOR_ID: Final = "314a67f5f6085122dbf048fb7e6f335551ce0c8969a6561346514d5d80bf524a"
#: 採用審査の規則の登録簿の値（版 3 は変えない。版 4 は読込が計算した値を登録した）。
RULES_V3_DIGEST: Final = "fea43a848adec30213afdbdd383ab3bf6960509158e747e0bdfba18c022df396"
RULES_V4_DIGEST: Final = "f1c0cdbd0784dd97b9c63f4e16888184c9b6ceeb1061c416cf6c62116c1a3d1c"


def _policy(version: int, *, text: str | None = None) -> ResearchPolicy:
    return load_research_policy(
        research_policy_path(REPO_ROOT, "research_policy", version),
        policy_id="research_policy",
        version=version,
        text=text,
        repo_root=REPO_ROOT,
    )


def _standard(version: int) -> EvaluationStandardV5:
    standard = _policy(version).evaluation_standard
    assert isinstance(standard, EvaluationStandardV5)
    return standard


# --- 第 7 版のファイルと登録簿の行 ------------------------------------------------------------


def test_the_v7_file_matches_its_registry_line() -> None:
    policy = _policy(7)
    registry = research_policy_registry_path(REPO_ROOT)
    entries = load_research_policy_registry(registry)
    entry = verify_registered(policy, entries, registry_path=registry)
    assert entry.version == 7 and entry.purpose is StandardPurpose.STANDARD
    assert policy.digest.hex == entry.digest.hex == V7_DIGEST
    assert [item.version for item in entries] == list(range(1, 8))
    assert entries[5].digest.hex == V6_DIGEST


def test_a_changed_v7_file_is_refused_by_the_registry() -> None:
    text = (REPO_ROOT / POLICY_V7).read_text(encoding="utf-8")
    assert text.count(SPREAD_RESEARCH_PART_DIGEST) == len(SYMBOLS)
    policy = _policy(7, text=text.replace(SPREAD_RESEARCH_PART_DIGEST, "0" * 64))
    registry = research_policy_registry_path(REPO_ROOT)
    with pytest.raises(ConfigError, match="digest|ダイジェスト"):
        verify_registered(policy, load_research_policy_registry(registry), registry_path=registry)


# --- 値 -------------------------------------------------------------------------------------


def test_every_symbol_points_at_the_one_approved_research_table() -> None:
    basis = _standard(7).comparison_basis
    assert isinstance(basis, PerSymbolComparisonBasisV7)
    table = SpreadTableBasis(
        version_id=SPREAD_VERSION_ID, research_part_digest=SPREAD_RESEARCH_PART_DIGEST
    )
    assert {symbol: basis.spread_table_of(symbol) for symbol in SYMBOLS} == dict.fromkeys(
        SYMBOLS, table
    )
    # 封印の期間を足した後継の版は書かない（最終検証だけが使う。D50 第6.3.1節の B6）。
    assert SEALED_SUCCESSOR_ID not in (REPO_ROOT / POLICY_V7).read_text(encoding="utf-8")


def test_the_v6_values_are_carried_over_unchanged() -> None:
    """通貨ごとのスプレッドのほかは、第 6 版の値をそのまま写した（D50 第11.1節の (2) の 7）。"""
    v6, v7 = _policy(6), _policy(7)
    assert (v7.limits, v7.trial_limit) == (v6.limits, v6.trial_limit)
    old, new = _standard(6), _standard(7)
    for field in dataclasses.fields(EvaluationStandardV5):
        if field.name != "comparison_basis":
            assert getattr(new, field.name) == getattr(old, field.name), field.name
    before, after = old.comparison_basis, new.comparison_basis
    assert isinstance(before, PerSymbolComparisonBasisV6)
    assert isinstance(after, PerSymbolComparisonBasisV7)
    for item in dataclasses.fields(PerSymbolComparisonBasisV6):
        if item.name != "symbols":
            assert getattr(after, item.name) == getattr(before, item.name), item.name
    for symbol in SYMBOLS:
        fixed, table = before.costs_of(symbol), after.costs_of(symbol)
        assert fixed is not None and table is not None
        for name in ("entry_slippage", "close_slippage", "adverse_fill_limit"):
            assert getattr(table, name) == getattr(fixed, name), (symbol, name)


def test_the_v7_body_is_the_v6_body_with_the_spread_lines_only() -> None:
    """注記を除く本文は、版の番号と通貨ごとの費用の行のほかは第 6 版と 1 行も違わない。"""

    def body(path: Path) -> list[str]:
        lines = path.read_text(encoding="utf-8").splitlines()
        return [line for line in lines if line and not line.startswith("#")]

    old, new = body(REPO_ROOT / POLICY_V6), body(REPO_ROOT / POLICY_V7)
    matcher = difflib.SequenceMatcher(a=old, b=new, autojunk=False)
    removed = [
        line for tag, i1, i2, _, _ in matcher.get_opcodes() if tag != "equal" for line in old[i1:i2]
    ]
    assert removed[0] == "version: 6"
    assert [line.split(":")[0].strip() for line in removed[1:]] == list(SYMBOLS)
    assert all("spread_offset" in line for line in removed[1:])
    assert "version: 7" in new and not any("spread_offset" in line for line in new)


def test_the_profit_factor_note_does_not_state_a_new_reason() -> None:
    """`PROFIT_FACTOR` の注記（人間の決定 2026-12-29。D50 第0.3節の「登録の PR」の 20）。"""
    text = (REPO_ROOT / POLICY_V7).read_text(encoding="utf-8")
    head = [line for line in text.splitlines() if line.startswith("#")]
    note = "".join(line.lstrip("# ").strip() for line in head)
    assert "1.2 は方針の仮の値のまま変えない" in note
    assert "見直しは第 8 版（決定 D50-10）" in note
    assert "余白" not in note and "見直しは第 7 版" not in note


# --- 登録の後の版の選び方 -------------------------------------------------------------------


def test_the_current_version_is_v7_after_the_registration() -> None:
    entries = load_research_policy_registry(research_policy_registry_path(REPO_ROOT))
    assert current_standard_version(entries, "research_policy") == 7


def test_the_hypothesis_card_tool_selects_v7_and_metric_set_four() -> None:
    choice = select_policy(DirView(REPO_ROOT))
    assert (choice.version, choice.path) == (7, str(POLICY_V7))
    assert choice.policy.digest.hex == V7_DIGEST
    assert _metric_set_version(choice.policy) == 4


# --- 採用審査の規則 版 4 ----------------------------------------------------------------------


def test_the_committed_rules_version_4_matches_its_registry_entry() -> None:
    rules, rules_digest = load_adoption_review_rules(
        adoption_review_rules_path(REPO_ROOT, 4), version=4
    )
    entries = load_adoption_review_registry(adoption_review_registry_path(REPO_ROOT))
    assert [(item.rules_id, item.version) for item in entries] == [
        ("adoption_review", version) for version in (1, 2, 3, 4)
    ]
    assert entries[2].digest.hex == RULES_V3_DIGEST
    assert (entries[3].version, entries[3].digest) == (rules.version, rules_digest)
    assert rules_digest.hex == RULES_V4_DIGEST
    assert rules.spread_rule is SpreadRule.FITS_WHEN_TABLE


def test_version_4_differs_from_version_3_only_in_the_spread_row() -> None:
    third, _ = load_adoption_review_rules(adoption_review_rules_path(REPO_ROOT, 3), version=3)
    fourth, _ = load_adoption_review_rules(adoption_review_rules_path(REPO_ROOT, 4), version=4)
    assert third.spread_rule is SpreadRule.FIXED_CHECKS
    assert replace(fourth, version=3, spread_rule=SpreadRule.FIXED_CHECKS) == third


def test_version_4_takes_effect_after_a_line_of_the_committed_trial_ledger() -> None:
    """効き始めの行は版管理の試行台帳の行で、版 3 の効き始めの行より後（R1-10 (a)）。"""
    *_, third, fourth = load_adoption_review_registry(adoption_review_registry_path(REPO_ROOT))
    contents = read_trial_ledger_file(REPO_ROOT / TRIAL_LEDGER_PATH)
    assert isinstance(contents, TrialLedgerContents)
    digests = [line.digest for line in contents.lines]
    assert third.effective_after is not None and fourth.effective_after is not None
    assert digests.index(fourth.effective_after) > digests.index(third.effective_after)
