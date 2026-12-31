"""事前スクリーニングの結果を見せる所（D46 §9.2、
実装 PR 5）: 発想役のエージェント入力用ディレクトリ・研究の画面・進行状況の画面・指示文。

すべて人工のファイル（一時のフォルダ）。落とす線はまだ無いので、「落とす」の分類は架空の値で作る。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.evaluation.domain.screening import ScreeningVerdict
from tests.fixtures.hypothesis_cards import card_bytes, card_data
from tools.ops.hypothesis_cards.card import parse_card
from tools.ops.hypothesis_cards.repo import DictView
from tools.ops.research_runner.bundle import BundleScope, check_plan, plan_bundle, write_bundle
from tools.ops.research_runner.screening import ARTIFACT_SCHEMA, VERDICT_DROP, is_dropped
from tools.ops.research_runner.state import CardState, GlobalState, StateStore, format_time
from tools.viewer import research_viewer as rv
from tools.viewer.progress_data import Paths, collect
from tools.viewer.progress_page import render

REPO: Final = Path(__file__).resolve().parents[3]
RAW: Final = card_bytes(card_data())
CARD: Final = parse_card(RAW)
EXPERIMENT: Final = CARD.experiment_id
POLICY: Final = "configs/policies/research/research_policy_v5.yaml"
NOW: Final = datetime(2026, 12, 22, 3, 0, tzinfo=UTC)
DROPPED: Final[dict[str, Any]] = {
    "schema": ARTIFACT_SCHEMA,
    "experiment_name": EXPERIMENT,
    "experiment_version": 1,
    "status": "AVAILABLE",
    "verdict": "DROP",
}
TEXT: Final = (
    "# 事前スクリーニング（判定に使わない）— 線で落とす\n\n"
    "前置き\n\n## 試行ごとのまとめ\n\n架空の表\n"
)
BROKEN: Final = [
    b"",
    b"{",
    b"\xff",
    b"[]",
    b"[" * 200_000,
    json.dumps(DROPPED | {"schema": "x"}).encode(),
    json.dumps(DROPPED | {"experiment_name": "other"}).encode(),
    json.dumps(DROPPED | {"experiment_version": True}).encode(),
    json.dumps(DROPPED | {"experiment_version": 2}).encode(),
    json.dumps(DROPPED | {"status": "UNAVAILABLE"}).encode(),
    json.dumps(DROPPED | {"verdict": "DISPLAY_ONLY"}).encode(),
    json.dumps(DROPPED | {"verdict": ["DROP"]}).encode(),
]


def _screened(root: Path, body: bytes | None = None) -> Path:
    """`root/runs` の下の、版 1 が実行されていない事前スクリーニングの結果。"""
    version = root / "runs" / "experiments" / EXPERIMENT / "v1"
    place = version / "screening"
    place.mkdir(parents=True)
    raw = json.dumps(DROPPED).encode() if body is None else body
    (place / "screening.json").write_bytes(raw)
    (place / "screening.md").write_text(TEXT, encoding="utf-8")
    return version


def test_the_word_for_drop_is_the_same_as_the_core() -> None:
    assert VERDICT_DROP == ScreeningVerdict.DROP.value
    assert is_dropped(json.dumps(DROPPED).encode(), EXPERIMENT)
    assert not is_dropped(None, EXPERIMENT)


@pytest.mark.parametrize("body", BROKEN, ids=range(len(BROKEN)))
def test_other_or_broken_results_are_not_dropped(body: bytes) -> None:
    assert not is_dropped(body, EXPERIMENT)


# --- 発想役のエージェント入力用ディレクトリ -------------------------------------------------------


def _bundle(root: Path, *, place: str = "done", role: str = "ideator") -> dict[str, bytes]:
    """実際の順（計画 → 検査 → 写す）で作ったエージェント入力用ディレクトリの `reports/` の下。"""
    view = DictView(
        {
            f"research/hypotheses/{place}/{CARD.card_id}.yaml": RAW,
            "research/hypotheses/done/h-20261101-broken.yaml": b"a: [",
            f"research/hypotheses/done/{CARD.card_id}.outcome.yaml": b"x: 1\n",
            POLICY: b"policy: 5\n",
            "docs/design/D25_research_runner_and_queue.md": b"### 3.1 a\n\n### 3.9 b\n",
        }
    )
    scope = (
        BundleScope("ideator")
        if role == "ideator"
        else BundleScope(role, card_id=CARD.card_id, experiment=EXPERIMENT, versions=(1,))
    )
    plan = plan_bundle(scope, view=view, runs=root / "runs", policy_path=POLICY, catalog=b"{}")
    check_plan(plan)
    out = root / f"bundle-{role}"
    write_bundle(plan, target=out, agent="ideator", definition=b"")
    base = out / "reports"
    return {
        path.relative_to(base).as_posix(): path.read_bytes()
        for path in sorted(base.rglob("*"))
        if path.is_file()
    }


def test_a_dropped_card_gives_the_ideator_only_the_short_report(tmp_path: Path) -> None:
    _screened(tmp_path)
    assert _bundle(tmp_path) == {f"{EXPERIMENT}/v1/screening.md": TEXT.encode()}


def test_other_roles_do_not_get_the_short_report(tmp_path: Path) -> None:
    _screened(tmp_path)
    assert _bundle(tmp_path, role="analyst_change") == {}


def test_a_card_still_going_is_not_dropped(tmp_path: Path) -> None:
    _screened(tmp_path)
    assert _bundle(tmp_path, place="taken") == {}


@pytest.mark.parametrize("name", ["search", "experiment_manifest.json"])
def test_a_version_that_ran_is_not_dropped(tmp_path: Path, name: str) -> None:
    (_screened(tmp_path) / name).mkdir()
    assert f"{EXPERIMENT}/v1/screening.md" not in _bundle(tmp_path)


@pytest.mark.parametrize("body", BROKEN, ids=range(len(BROKEN)))
def test_a_broken_result_is_not_copied(tmp_path: Path, body: bytes) -> None:
    _screened(tmp_path, body)
    assert _bundle(tmp_path) == {}


# --- 研究の画面 ------------------------------------------------------------------------


def _screen(root: Path, *, place: str = "done") -> dict[str, Any]:
    """画面の入口（`collect_screen` → `write_screen`）で作った、このカードのページの材料。"""
    card = root / "research" / "hypotheses" / place / f"{CARD.card_id}.yaml"
    card.parent.mkdir(parents=True)
    card.write_bytes(RAW)
    config = root / "configs" / "experiments" / f"{EXPERIMENT}.yaml"
    config.parent.mkdir(parents=True)
    config.write_text(
        f"schema_version: 2\nid: {EXPERIMENT}\nversion: 1\nstrategy: no.yaml\n", encoding="utf-8"
    )
    screen = rv.collect_screen(root, root)
    out = root / "screen" / "index.html"
    out.parent.mkdir()
    rv.write_screen(screen, out, figures_dir=root / "figures", generated_at="x", now=NOW)
    page = (out.parent / "strategies" / f"{EXPERIMENT}.html").read_text(encoding="utf-8")
    block = page.split('<script id="data" type="application/json">', 1)[1]
    data: dict[str, Any] = json.loads(block.split("</script>", 1)[0])
    (version,) = data["versions"]
    return dict(version)


def test_the_strategy_page_shows_the_screening_as_the_result(tmp_path: Path) -> None:
    _screened(tmp_path)
    version = _screen(tmp_path)
    assert version["statusLabel"] == "事前スクリーニングで終えた（未実行）"
    (section,) = version["sections"]
    assert section["title"] == "事前スクリーニング（判定に使わない）"
    assert "試行ごとのまとめ" in section["html"] and "架空の表" in section["html"]
    assert version["verdict"] is None


def test_an_unreadable_table_is_one_line(tmp_path: Path) -> None:
    (_screened(tmp_path) / "screening" / "screening.md").write_bytes(b"\xff")
    (section,) = _screen(tmp_path)["sections"]
    assert "事前スクリーニングの結果を表示できない" in section["html"]


@pytest.mark.parametrize("body", BROKEN, ids=range(len(BROKEN)))
def test_a_broken_result_leaves_the_page_as_before(tmp_path: Path, body: bytes) -> None:
    _screened(tmp_path, body)
    version = _screen(tmp_path)
    assert version["statusLabel"] == "事前登録のみ（未実行）" and version["sections"] == []


def test_a_going_card_leaves_the_page_as_before(tmp_path: Path) -> None:
    _screened(tmp_path)
    assert _screen(tmp_path, place="taken")["sections"] == []


# --- 進行状況の画面 ---------------------------------------------------------------------


def _progress(root: Path, phase: str, **fields: Any) -> str:
    card = CardState(card_id=CARD.card_id, mouth="human", phase=phase, symbol="USDJPY", version=1)
    for key, value in fields.items():
        setattr(card, key, value)
    store = StateStore(root / "runs" / "runner" / "state")
    store.save_global(GlobalState(cards=[card.card_id]))
    store.save_card(card)
    events = root / "runs" / "runner" / "log" / "events.jsonl"
    events.parent.mkdir(parents=True)
    event = {"at": format_time(NOW), "kind": "card_finished", "card": card.card_id}
    events.write_text(json.dumps(event) + "\n", encoding="utf-8")
    snapshot, _ = collect(Paths(root), NOW, None)
    return render(snapshot, results_href=None, issue_base=None)


def test_a_screening_card_shows_elapsed_time_and_estimate(tmp_path: Path) -> None:
    launched = format_time(NOW - timedelta(minutes=25))
    page = _progress(tmp_path, "CS2", screening={"launched_at": launched, "estimate_seconds": 4080})
    assert "事前スクリーニング中" in page and "25 分" in page and "見積もり 1 時間 8 分" in page
    assert "（目安）" not in page


@pytest.mark.parametrize(
    "screening",
    [None, [], {}, {"launched_at": 3, "estimate_seconds": "x"}, {"launched_at": "x"},
     {"launched_at": None, "estimate_seconds": True}],
)  # fmt: skip
def test_a_malformed_screening_state_does_not_break_the_page(
    tmp_path: Path, screening: Any
) -> None:
    page = _progress(tmp_path, "CS2", screening=screening)
    assert "事前スクリーニング中" in page and "見積もり" not in page


def test_a_dropped_card_is_marked_in_the_finished_table(tmp_path: Path) -> None:
    page = _progress(tmp_path, "C14", screening={"result": {"verdict": "DROP"}})
    assert "事前スクリーニングで終えた" in page


@pytest.mark.parametrize(
    "fields",
    [
        {"screening": {"result": {"verdict": "DISPLAY_ONLY"}}},
        {"screening": {"result": ["DROP"]}},
        {"screening": {"result": {"verdict": "DROP"}}, "version": 2},
        {"screening": {"result": {"verdict": "DROP"}}, "run": {"launched_at": "x"}},
        {},
    ],
)
def test_other_finished_cards_are_not_marked(tmp_path: Path, fields: dict[str, Any]) -> None:
    assert "事前スクリーニングで終えた" not in _progress(tmp_path, "C14", **fields)


# --- 指示文 --------------------------------------------------------------------------


def test_the_agents_carry_the_reading_rules() -> None:
    analyst = (REPO / ".claude/agents/analyst.md").read_text(encoding="utf-8")
    for text in ("出口の良し悪しは見ていない", "版 2・3 には無い", "2017〜2019 年の短い期間だけ"):
        assert text in analyst
    ideator = "".join((REPO / ".claude/agents/ideator.md").read_text(encoding="utf-8").split())
    for text in (
        "事前スクリーニングの順位だけを根拠に新しいカードを書かない",
        "事前スクリーニングで落ちた案と同じ合図の考え方を、出口を変えただけで書き直さない",
        "同じ起動で兄弟のカードを書くこと（下の「兄弟のカード」）は妨げない",
    ):
        assert "".join(text.split()) in ideator
