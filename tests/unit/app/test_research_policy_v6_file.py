"""登録した研究ポリシー第 6 版と採用審査の規則 版 3 のファイル・登録簿の行（D34 §3・§7・§13.3、
§12 の受入テスト PV6-1。登録の PR 6-3）。

- 第 6 版のファイルは登録簿の 1 行（用途 STANDARD）と一致し、第 5 版から変えたのは版の番号・
  比較の前提の手数料（0）・スワップの値の版の欄（`swap`）だけ（D34 §3.1）。ほかの値は第 5 版のまま。
- スワップの値の版の 2 つの 64 桁は、登録の PR で版管理の `manifest.json` からツールで写した値
  （D34 の仮置き 16【決定】）。このテストは値の版のファイルを読まず、写した値を固定値として持つ
  （D34 §12「本物の `data/swap_tables` を読まない」）。
- 登録の後・第 7 版の登録の前は、現行の版（用途 STANDARD の最大の版）が第 6 版で、仮説カードの
  ツールは第 6 版と指標集合 v4 を選ぶ（登録簿から第 7 版より後の行を除いて確かめる）。
- 採用審査の規則 版 3 は版 2 の写しで、行 3 だけ `FITS_WHEN_MODELED`（D34 の仮置き 10【決定】）。
  登録簿の効き始めの行（`effective_after`）は版管理の試行台帳にあり、版 2 の効き始めの行より後
  （D34 の仮置き 12【決定】）。版 1・版 2 の行とダイジェストは変わらない。

テストは設定ファイルと試行台帳の行のダイジェストだけを読み、snapshot も価格も値の版も戦略の成績も
読まない（試行台帳の行の中身は出さない）。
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
from odyssey_fx.evaluation.domain.adoption_review import SwapRule
from odyssey_fx.evaluation.domain.policy_basis import (
    PerSymbolComparisonBasis,
    PerSymbolComparisonBasisV6,
    SwapBasis,
)
from odyssey_fx.evaluation.domain.research_policy import ResearchPolicy, current_standard_version
from odyssey_fx.evaluation.domain.search import EvaluationStandardV5, StandardPurpose
from tests.fixtures.hypothesis_cards import workspace as card_workspace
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
POLICY_V5: Final = POLICY_DIR / "research_policy_v5.yaml"
POLICY_V6: Final = POLICY_DIR / "research_policy_v6.yaml"
#: 登録簿の各版のダイジェスト（版 1〜5 は変えない。版 6 は読込が計算した値を登録した）。
OLD_DIGESTS: Final = {
    1: "f31c6088a0ff8447a6003a9c56dbf44d45f0ab71046879f1e6b1178876c71aef",
    2: "c8903543b93db0aca60ff457f382d8cc8c8304ac11ff5c2402661e0400fe2426",
    3: "f2e5d8f47489beac23d340438684aafc20c83ff7c7a1619e2aa6eb4b94ef1c3b",
    4: "5e9ac02b3e8102479ad843852833757acc0b92747501af823b2f940aecfc7149",
    5: "3aff86c5c46f3848e060dfa2ace1d9971e84146c4c7a84190c28eefb8ef8f663",
}
V6_DIGEST: Final = "be59e7217b5ae09df6879300b613d8ba3d76e396693f013b02b47bcca8e63b24"
#: 第 6 版が固定する承認済みの値の版（人間の答えの記録の第84節）。登録の PR で
#: manifest からツールで写した。
SWAP_VERSION_ID: Final = "4bcdcbb185fbbcf0ebeedd773e4b664c4e266473cfa8976b50a0c1181c2fbad8"
SWAP_RESEARCH_PART_DIGEST: Final = (
    "568b2679cee1cb5dde66459fd793d5fbb2d8f92a70780ae9c74892e868d503fd"
)
#: 採用審査の規則の登録簿の値（版 1・版 2 は変えない。版 3 は読込が計算した値を登録した）。
RULES_V1_DIGEST: Final = "d1623445fd1407a6bcc0db1f49db14577a1e65dd05119ba399ac1d0cad0df03c"
RULES_V2_DIGEST: Final = "87a73fa796c10e5a780acc4b7f9c21831b115f67a083f48e749e1c80033603f6"
RULES_V3_DIGEST: Final = "fea43a848adec30213afdbdd383ab3bf6960509158e747e0bdfba18c022df396"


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


def _replaced(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, old
    return text.replace(old, new)


# --- PV6-1: 第 6 版のファイルと登録簿の行 -----------------------------------------------------


def test_pv6_1_the_v6_file_matches_its_registry_line() -> None:
    policy = _policy(6)
    registry = research_policy_registry_path(REPO_ROOT)
    entry = verify_registered(
        policy, load_research_policy_registry(registry), registry_path=registry
    )
    assert entry.version == 6 and entry.purpose is StandardPurpose.STANDARD
    assert policy.digest.hex == entry.digest.hex == V6_DIGEST


def test_the_registry_holds_versions_one_to_six_and_the_old_lines_are_unchanged() -> None:
    entries = load_research_policy_registry(research_policy_registry_path(REPO_ROOT))
    # 第 7 版は第 7 版の登録の PR で後ろに足した（D50 第11節の PR 6。
    # `test_research_policy_v7_file.py`）。
    assert [(item.policy_id, item.version) for item in entries][:6] == [
        ("research_policy", version) for version in range(1, 7)
    ]
    digests = {item.version: item.digest.hex for item in entries}
    assert {version: digests[version] for version in OLD_DIGESTS} == OLD_DIGESTS
    assert digests[6] == V6_DIGEST


def test_a_changed_v6_file_is_refused_by_the_registry() -> None:
    text = _replaced(
        (REPO_ROOT / POLICY_V6).read_text(encoding="utf-8"),
        f'research_part_digest: "{SWAP_RESEARCH_PART_DIGEST}"',
        f'research_part_digest: "{"0" * 64}"',
    )
    policy = _policy(6, text=text)
    registry = research_policy_registry_path(REPO_ROOT)
    with pytest.raises(ConfigError, match="digest|ダイジェスト"):
        verify_registered(policy, load_research_policy_registry(registry), registry_path=registry)


# --- D34 §3.1 の値 ---------------------------------------------------------------------------


def test_the_v6_comparison_basis_has_zero_commission_and_the_approved_swap_version() -> None:
    basis = _standard(6).comparison_basis
    assert isinstance(basis, PerSymbolComparisonBasisV6)
    assert basis.commission_per_unit.is_zero()
    assert basis.swap == SwapBasis(
        version_id=SWAP_VERSION_ID,
        research_part_digest=SWAP_RESEARCH_PART_DIGEST,
        early_period_method="R",
    )


def test_the_v5_values_are_carried_over_unchanged() -> None:
    """手数料とスワップのほかは、第 5 版の値をそのまま写した（D34 §0.2・§3.1）。"""
    v5 = _policy(5)
    v6 = _policy(6)
    assert (v6.limits, v6.trial_limit) == (v5.limits, v5.trial_limit)
    old = _standard(5)
    new = _standard(6)
    for field in dataclasses.fields(EvaluationStandardV5):
        if field.name != "comparison_basis":
            assert getattr(new, field.name) == getattr(old, field.name), field.name
    assert isinstance(new.comparison_basis, PerSymbolComparisonBasisV6)
    assert isinstance(old.comparison_basis, PerSymbolComparisonBasis)
    assert not isinstance(old.comparison_basis, PerSymbolComparisonBasisV6)
    inherited = {
        field.name: getattr(new.comparison_basis, field.name)
        for field in dataclasses.fields(PerSymbolComparisonBasis)
    }
    assert (
        PerSymbolComparisonBasis(
            **{**inherited, "commission_per_unit": old.comparison_basis.commission_per_unit}
        )
        == old.comparison_basis
    )


def test_the_v6_body_is_the_v5_body_with_the_commission_and_swap_lines_only() -> None:
    """注記を除く本文は、版の番号・手数料の行・`swap` の 4 行のほかは第 5 版と 1 行も違わない。"""

    def body(path: Path) -> list[str]:
        lines = path.read_text(encoding="utf-8").splitlines()
        return [line for line in lines if line and not line.startswith("#")]

    old = body(REPO_ROOT / POLICY_V5)
    new = body(REPO_ROOT / POLICY_V6)
    matcher = difflib.SequenceMatcher(a=old, b=new, autojunk=False)
    changes = [
        (tag, old[i1:i2], new[j1:j2])
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
        if tag != "equal"
    ]
    assert changes == [
        ("replace", ["version: 5"], ["version: 6"]),
        (
            "replace",
            ['    commission_per_unit: "0.001"'],
            [
                '    commission_per_unit: "0"',
                "    swap:",
                f'      version_id: "{SWAP_VERSION_ID}"',
                f'      research_part_digest: "{SWAP_RESEARCH_PART_DIGEST}"',
                '      early_period_method: "R"',
            ],
        ),
    ]


def test_the_profit_factor_note_drops_the_unmodelled_swap() -> None:
    """`PROFIT_FACTOR` の注記の理由から「未計上のスワップ」を外した（D29-10【決定】、D34 §3.1）。"""
    head = [
        line
        for line in (REPO_ROOT / POLICY_V6).read_text(encoding="utf-8").splitlines()
        if line.startswith("#")
    ]
    note = "".join(line.lstrip("# ").strip() for line in head)
    assert "固定スプレッドの弱さへの余白。見直しは第 7 版" in note
    assert "未計上の費用への余白。" not in note


# --- 登録の後の版の選び方 -------------------------------------------------------------------


def _registry_text_up_to_6() -> str:
    lines = research_policy_registry_path(REPO_ROOT).read_text(encoding="utf-8").splitlines(True)
    kept = [
        line
        for line in lines
        if not (
            line.lstrip().startswith("- {id: research_policy, version: ")
            and int(line.split("version: ", 1)[1].split(",", 1)[0]) > 6
        )
    ]
    assert len(kept) < len(lines)
    return "".join(kept)


def test_the_current_version_is_v6_after_the_registration() -> None:
    entries = load_research_policy_registry(
        research_policy_registry_path(REPO_ROOT), text=_registry_text_up_to_6()
    )
    assert current_standard_version(entries, "research_policy") == 6


def test_the_hypothesis_card_tool_selects_v6_and_metric_set_four(tmp_path: Path) -> None:
    root = card_workspace(tmp_path)
    research_policy_registry_path(root).write_text(_registry_text_up_to_6(), encoding="utf-8")
    choice = select_policy(DirView(root))
    assert (choice.version, choice.path) == (6, str(POLICY_V6))
    assert choice.policy.digest.hex == V6_DIGEST
    assert _metric_set_version(choice.policy) == 4


# --- 採用審査の規則 版 3 ----------------------------------------------------------------------


def test_the_committed_rules_version_3_matches_its_registry_entry() -> None:
    rules, rules_digest = load_adoption_review_rules(
        adoption_review_rules_path(REPO_ROOT, 3), version=3
    )
    entries = load_adoption_review_registry(adoption_review_registry_path(REPO_ROOT))
    # 版 4 は第 7 版の登録の PR で後ろに足した（D50 第11節の PR 6）。
    assert [(item.rules_id, item.version) for item in entries][:3] == [
        ("adoption_review", version) for version in (1, 2, 3)
    ]
    first, second, third, *_ = entries
    assert (first.digest.hex, second.digest.hex) == (RULES_V1_DIGEST, RULES_V2_DIGEST)
    assert (third.version, third.digest) == (rules.version, rules_digest)
    assert rules_digest.hex == RULES_V3_DIGEST
    assert rules.swap_rule is SwapRule.FITS_WHEN_MODELED


def test_version_3_differs_from_version_2_only_in_the_swap_row() -> None:
    """版 3 の値は行 3 の規則のほかは版 2 と同じ（D34 の仮置き 10【決定】）。"""
    second, _ = load_adoption_review_rules(adoption_review_rules_path(REPO_ROOT, 2), version=2)
    third, _ = load_adoption_review_rules(adoption_review_rules_path(REPO_ROOT, 3), version=3)
    assert second.swap_rule is SwapRule.ANY_CROSSING
    assert replace(third, version=2, swap_rule=SwapRule.ANY_CROSSING) == second


def test_version_3_takes_effect_after_a_trial_ledger_line_later_than_version_2() -> None:
    """効き始めの行は版管理の試行台帳の行で、版 2 の効き始めの行より後（R1-10 (a)、D34 §7.3）。"""
    _, second, third, *_ = load_adoption_review_registry(adoption_review_registry_path(REPO_ROOT))
    contents = read_trial_ledger_file(REPO_ROOT / TRIAL_LEDGER_PATH)
    assert isinstance(contents, TrialLedgerContents)
    digests = [line.digest for line in contents.lines]
    assert second.effective_after is not None and third.effective_after is not None
    assert digests.index(third.effective_after) > digests.index(second.effective_after)
