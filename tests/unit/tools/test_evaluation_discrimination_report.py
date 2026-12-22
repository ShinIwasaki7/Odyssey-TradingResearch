"""見分ける力の検査の HTML（D31 §4.2。受入テスト DC-12・DC-13）。

要約は手で作った人工の値。目安の表と仮定の表は、D31 の本文の表と文言が一致することも確かめる
（D31 の仮置き 21: 目安は文書の文言のまま写す）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from tools.evaluation_checks.report import (
    ASSUMPTIONS,
    GUIDE_NOTICE,
    GUIDE_ROWS,
    GUIDE_SOURCE,
    condition_label,
    render_html,
    shortfall_label,
)

pytestmark = pytest.mark.repo_inputs("docs/design/D31_evaluation_discrimination_check.md")

REPO_ROOT = Path(__file__).resolve().parents[3]
DESIGN = REPO_ROOT / "docs" / "design" / "D31_evaluation_discrimination_check.md"


def _entry(name: str, group: str, level: str, frequency: str, **extra: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "index": 0,
        "name": name,
        "group": group,
        "level": level,
        "shape": "SMOOTH",
        "center_edge": "0",
        "reward_risk": "1",
        "cost": "0",
        "trades_per_year": frequency,
        "trial_count": 6,
        "decline_from_fold": None,
        "baseline": None,
        "replicates": 10,
        "verdicts": {
            "MEETS_STANDARD": 1,
            "BELOW_STANDARD": 7,
            "INSUFFICIENT_EVIDENCE": 2,
            "INCOMPLETE": 0,
        },
        "verdict_rates": {
            "MEETS_STANDARD": 0.1,
            "BELOW_STANDARD": 0.7,
            "INSUFFICIENT_EVIDENCE": 0.2,
            "INCOMPLETE": 0.0,
        },
        "pass": {"count": 1, "rate": 0.1, "low": 0.018, "high": 0.404},
        "hold": {"count": 1, "rate": 0.1},
        "failed_conditions": {"PATH_AGGREGATE:PROFIT_FACTOR": 7, "NEW_SCOPE:<b>": 1},
        "shortfalls": {"TOTAL_TRADES_BELOW": 2},
        "reference": 0.05,
        "verdict_hash": "ab" * 32,
    }
    entry.update(extra)
    return entry


@pytest.fixture
def page() -> str:
    summary = {
        "mode": "pilot",
        "replicates_per_scenario": 10,
        "base_seed": 0,
        "policy": {"id": "research_policy", "version": 5, "digest": "cd" * 32},
        "config_hash": "ef" * 32,
        "validation_days": 1743.0,
        "verdict_hash": "01" * 32,
        "scenarios": [
            _entry("main-none-f3-t6", "MAIN", "none", "3"),
            _entry("main-s0.2-f12-t6", "MAIN", "s0.2", "12", reference=0.45),
            _entry(
                "decline-fold4",
                "DECLINE",
                "s0.2",
                "12",
                decline_from_fold=4,
                reference=None,
                baseline="main-s0.2-f12-t6",
            ),
        ],
        "declines": [
            {
                "name": "decline-fold4",
                "decline_from_fold": 4,
                "baseline": "main-s0.2-f12-t6",
                "verdicts": {"MEETS_STANDARD": 1},
                "baseline_verdicts": {"MEETS_STANDARD": 3},
                "pass_rate": 0.1,
                "baseline_pass_rate": 0.3,
                "difference": -0.2,
            }
        ],
    }
    provenance = {
        "tool_commit": "1234abcd",
        "tool_dirty": False,
        "started_at": "2026-12-01T00:00:00Z",
        "finished_at": "2026-12-01T00:01:00Z",
        "elapsed_seconds": 60.0,
    }
    return render_html(summary, provenance)


# --- DC-12: 外部の読み込みが無い ----------------------------------------------------------


def test_dc12_the_page_loads_nothing_from_outside(page: str) -> None:
    lowered = page.lower()
    for token in ("<script", "<link", " src=", "@import", "url(", "http://", "https://", "<iframe"):
        assert token not in lowered, token
    assert lowered.startswith("<!doctype html>")
    assert "<svg" in lowered


def test_the_page_escapes_unknown_codes(page: str) -> None:
    assert "<b>" not in page
    assert "NEW_SCOPE（&lt;b&gt;）" in page


# --- DC-13: 目安の節 ----------------------------------------------------------------------


def _guide_section(page: str) -> str:
    match = re.search(r'<section id="s5" class="guide">(.*?)</section>', page, re.DOTALL)
    assert match is not None
    return match.group(1)


def test_dc13_the_guide_says_it_is_a_reference_and_names_its_source(page: str) -> None:
    guide = _guide_section(page)
    assert "参考で、固定した基準ではありません" in guide
    assert GUIDE_NOTICE in guide
    assert "研究ポリシーの閾値ではありません" in guide
    assert GUIDE_SOURCE in guide
    assert GUIDE_SOURCE.startswith("D31 v")
    for seen, _ in GUIDE_ROWS:
        assert seen.replace("`", "") in re.sub(r"</?code>", "", guide)


def test_dc13_the_guide_has_no_pass_or_fail_marks(page: str) -> None:
    guide = _guide_section(page)
    body = guide.split("<tbody>", 1)[1]
    for mark in ("当てはまる", "当てはまらない", "✓", "✔", "✗", "✘", "○", "◯", "OK", "NG"):
        assert mark not in body, mark
    for css in ("good", "bad", "warn", "badge", "pass", "fail"):
        assert f'class="{css}' not in body and f"class='{css}" not in body, css


def test_the_guide_shows_the_numbers_each_row_looks_at(page: str) -> None:
    guide = _guide_section(page)
    assert "幅の下端 1.8%" in guide
    assert "合格 10.0% ／ 参照値 45.0%" in guide
    assert "衰えなし 30.0%" in guide
    assert "証拠不足 20.0%" in guide


def test_every_section_of_the_design_is_on_the_page(page: str) -> None:
    for section in ("s1", "s2", "s3", "s4", "s5", "s6"):
        assert f'id="{section}"' in page
    assert "人工の値" in page
    assert "cd" * 32 in page
    assert "1234abcd" in page


# --- 文言の照合（D31 の本文の表と同じ） --------------------------------------------------


def _table(header: str) -> list[tuple[str, ...]]:
    lines = DESIGN.read_text(encoding="utf-8").splitlines()
    start = lines.index(header)
    rows: list[tuple[str, ...]] = []
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        rows.append(tuple(cell.strip() for cell in line.strip().strip("|").split("|")))
    return rows


def test_the_guide_rows_are_the_design_wording() -> None:
    assert tuple(_table("| 見えたこと | 疑うこと・次の材料 |")) == GUIDE_ROWS


def test_the_assumptions_are_the_design_wording() -> None:
    assert tuple(_table("| 仮定 | 本物との違い | 結果への向き |")) == ASSUMPTIONS


def test_the_guide_source_names_the_current_design_version() -> None:
    text = DESIGN.read_text(encoding="utf-8")
    version = GUIDE_SOURCE.split()[1]
    assert f"| {version} " in text


def test_labels_fall_back_to_the_code() -> None:
    assert condition_label("FOLD_FLOOR:NET_RETURN_RATE_CLOSED_OUT") == (
        "fold ごとの床（純収益率（区間末を含む））"
    )
    assert condition_label("UNKNOWN") == "UNKNOWN"
    assert shortfall_label("TOTAL_TRADES_BELOW") == "検証の合計の取引件数が要件未満"
    assert shortfall_label("X:PROFIT_FACTOR") == "X（勝ちの合計 ÷ 負けの合計）"
