"""D47 実装 PR 4: 研究の画面の「同じ発想の作り方」の表（D47 §6.4・表 2、§11.5）。

カード・判定・正負はすべて人工の値（架空）。成績の数値は扱わない（結末記録の形だけを人工で作る）。
1〜4 回目の確認ページの決定（D47 §11.5 の PR4-1〜PR4-32）を確かめる。
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.hypothesis_cards import card_bytes, card_data, with_rationale
from tools.ops.hypothesis_cards.card import experiment_id_of
from tools.viewer import research_viewer as rv
from tools.viewer.diagnostics_data import candidate_not_run
from tools.viewer.names import experiment_strategy_name
from tools.viewer.siblings import (
    CANDIDATE_NOT_RUN,
    DEFINITION_TEXT,
    GROUPS_SPLIT,
    MINUS,
    NO_DIRECTION,
    NO_VALUE,
    NOT_RUN,
    NOT_YET,
    PLUS,
    SHORT_TEXT,
    SPLIT_TEXT,
    ZERO,
    Way,
    direction_of,
    fold_html,
    is_short,
    is_split,
    verdict_class,
)

IDEA = "ideator-20261221t044500z-g1"


def _way(
    card_id: str = "a-20261120-pair-a",
    *,
    place: str | None = "done",
    ran: bool = True,
    verdict: str | None = "BELOW_STANDARD",
    signs: tuple[int | None, ...] | None = (1, 1),
) -> Way:
    return Way(
        card_id=card_id,
        label=card_id,
        file=f"{card_id}.html",
        place=place,
        ran=ran,
        verdict=verdict,
        verdict_label=None if verdict is None else rv.VERDICT_NAMES.get(verdict, verdict),
        signs=signs,
        recipe="部品の名前",
    )


# D47 §11.5 の PR4-5 = C・PR4-16・PR4-23・PR4-30: 向きは両方の組の正負。組で違えば「組で割れた」で
# 比べに入れない。
@pytest.mark.parametrize(
    ("signs", "place", "expected"),
    [
        ((1, 1), "done", (PLUS, 1)),
        ((-1, -1), "done", (MINUS, -1)),
        ((1, -1), "done", (GROUPS_SPLIT, None)),
        ((0, 1), "done", (ZERO, None)),
        ((None, -1), "done", (NO_VALUE, None)),
        ((None, None), "done", (NO_DIRECTION, None)),
        ((0, 0), "done", (ZERO, None)),
        ((0, -1), "done", (ZERO, None)),
        (None, "done", (NO_DIRECTION, None)),
        (None, "taken", (NOT_YET, None)),
    ],
)
def test_direction_of(
    signs: tuple[int | None, ...] | None, place: str, expected: tuple[str, int | None]
) -> None:
    assert direction_of(_way(signs=signs, place=place)) == expected


# D68 §3.3: 候補の組を実行していない版は「向きなし」。正負の比べに入れず、判定の区分は比べに残る。
def test_a_way_without_the_candidate_variant_has_no_direction() -> None:
    outcome = {
        "search": {
            "combined": {"verdict": "BELOW_STANDARD", "split": False, "hold": None},
            "variants": {
                "standard": {
                    "path": {"metrics": [["NET_RETURN_RATE", {"kind": "RATIO", "ratio": "0.5"}]]}
                },
                "candidate": None,
            },
        }
    }
    assert rv.net_signs(outcome) == (1, None) and candidate_not_run(outcome)
    alone = replace(_way(signs=rv.net_signs(outcome)), candidate_not_run=True)
    assert direction_of(alone) == (CANDIDATE_NOT_RUN, None)
    assert CANDIDATE_NOT_RUN in fold_html([alone], alone.card_id)
    minus = _way("a-20261120-pair-b", signs=(-1, -1))
    assert not is_split([alone, minus])
    assert is_split([alone, replace(minus, verdict="MEETS_STANDARD")])


# D47 §6.4・表 2 の I2、PR4-5 = C・PR4-15: 割れは正負か判定の区分（満たす・満たさない）の違い。
# 証拠不足・向きなしの兄弟は比べに入れない。兄弟がすべて終わるまで出さない。
def test_is_split() -> None:
    plus, minus = _way(signs=(1, 1)), _way("a-20261120-pair-b", signs=(-1, -1))
    assert is_split([plus, minus])
    meets = _way("a-20261120-pair-b", verdict="MEETS_STANDARD", signs=(1, 1))
    assert is_split([plus, meets])
    short = _way("a-20261120-pair-b", verdict="INSUFFICIENT_EVIDENCE", signs=(1, 1))
    assert not is_split([plus, short])
    lost = _way("a-20261120-pair-b", verdict="INCOMPLETE", signs=None)
    assert not is_split([minus, lost])
    running = _way("a-20261120-pair-b", place="taken", verdict=None, signs=None)
    assert not is_split([plus, running])
    assert not is_split([plus])


# D47 §6.4・表 2 の I1・I2、§11.5 の PR4-7 = A・PR4-6 = B・PR4-17・PR4-14: 閉じた折りたたみに
# 版 1 の判定と向きを並べる。終わっていない兄弟は「まだ」、実行した版の無い兄弟は判定なし。
def test_fold_html() -> None:
    rows = [
        _way(signs=(1, 1)),
        _way("a-20261120-pair-b", signs=(-1, -1)),
        _way("a-20261120-pair-c", ran=False, verdict=None, signs=None),
    ]
    page = fold_html(rows, "a-20261120-pair-a")
    assert page.startswith("<details class='sec fold siblings'>")
    assert "同じ発想の作り方（3 個）" in page and f"split-ways'>{SPLIT_TEXT}" in page
    assert "判定（版 1）" in page and "向き（版 1）" in page
    assert "（このページ）" in page and "href='a-20261120-pair-b.html'" in page
    assert NOT_RUN in page
    waiting = fold_html([_way(place="queue", verdict=None, signs=None)], "x")
    assert "作り方 1 つ" in waiting and "split-ways" not in waiting and NOT_YET in waiting
    assert fold_html([], "x") == ""


# D47 §6.4: 向きは結末記録の組ごとの経路の純損益（純収益率）の符号だけを読む。
def test_net_signs() -> None:
    def outcome(standard: object, candidate: object) -> dict[str, Any]:
        def path(value: object) -> dict[str, Any]:
            metrics = [] if value is None else [["NET_RETURN_RATE", value]]
            return {"path": {"metrics": metrics}}

        return {"search": {"variants": {"standard": path(standard), "candidate": path(candidate)}}}

    ratio = {"kind": "RATIO", "ratio": "0.5"}
    loss = {"kind": "RATIO", "ratio": "-0.25"}
    assert rv.net_signs(outcome(ratio, loss)) == (1, -1)
    assert rv.net_signs(outcome({"kind": "RATIO", "ratio": "0"}, None)) == (0, None)
    assert rv.net_signs(outcome({"kind": "RATIO", "reason": "NO_TRADES"}, "x")) == (None, None)
    assert rv.net_signs({}) == (None, None)


def _card_info(title: str, place: str, *, idea: str | None = IDEA) -> rv.CardInfo:
    data = with_rationale(card_data(mouth="ai", title=title, symbol="AUDUSD"))
    if idea is not None:
        data["idea_id"] = idea
    raw = card_bytes(data)
    return rv.CardInfo(data["id"], "AUDUSD", place, raw, data["rule"], idea)


def _strategy(card: rv.CardInfo, versions: tuple[rv.VersionView, ...] = ()) -> rv.Strategy:
    experiment = experiment_id_of(card.card_id, card.symbol)
    return rv.Strategy(
        experiment=experiment,
        name=experiment_strategy_name(experiment),
        versions=versions,
        card_id=card.card_id,
        card=card,
        state="none",
        state_text="",
        finished=None,
        readback_file=None,
    )


def _version(name: str, version: int, verdict: str, signs: tuple[int | None, ...]) -> Any:
    return rv.VersionView(
        name=name,
        version=version,
        status="done",
        status_label="実行済み",
        experiment={},
        experiment_text="",
        strategy=None,
        strategy_text="",
        strategy_path="",
        verdict=verdict,
        net_signs=signs,
    )


# D47 §6.2・§6.4、PR4-6 = B: 兄弟は同じ idea_id で集め、版 1 の結果を並べる（版 2 は使わない）。
def test_sibling_fold_uses_version_one() -> None:
    first = _card_info("pair-a", "done")
    second = _card_info("pair-b", "done")
    alone = _card_info("alone", "done", idea=None)
    name = experiment_id_of(second.card_id, "AUDUSD")
    strategies = [
        _strategy(first, (_version("x", 1, "BELOW_STANDARD", (1, 1)),)),
        _strategy(
            second,
            (
                _version(name, 1, "BELOW_STANDARD", (1, 1)),
                _version(name, 2, "MEETS_STANDARD", (-1, -1)),
            ),
        ),
        _strategy(alone),
    ]
    groups = rv.sibling_groups(strategies)
    assert list(groups) == [IDEA] and len(groups[IDEA]) == 2
    page = rv.sibling_fold(strategies[0], groups)
    assert "同じ発想の作り方（2 個）" in page and "split-ways" not in page
    assert rv.VERDICT_NAMES["MEETS_STANDARD"] not in page
    assert rv.sibling_fold(strategies[2], groups) == ""
    recipe = rv.recipe_text(first)
    assert recipe and "・" in recipe


# D68 §3.3: 版 1 が候補の組を実行していない兄弟は、戦略のページの表にその理由が出る。
def test_sibling_fold_says_the_candidate_variant_was_not_run() -> None:
    view = replace(_version("x", 1, "BELOW_STANDARD", (1, None)), candidate_not_run=True)
    alone = _strategy(_card_info("pair-a", "done"), (view,))
    page = rv.sibling_fold(alone, rv.sibling_groups([alone]))
    assert f"<td>{CANDIDATE_NOT_RUN}</td>" in page and NO_VALUE not in page


# D43 §5.4.1 の 6、PR4-7 = A: 折りたたみは「仮説」の直後に入り、兄弟でないページは変わらない。
def test_strategy_html_places_the_fold_after_the_hypothesis() -> None:
    view = _version("x", 1, "BELOW_STANDARD", (1, 1))
    plain = rv.strategy_html(view)
    folded = rv.strategy_html(view, siblings="<details class='sec fold siblings'>X</details>")
    assert plain == rv.strategy_html(view, siblings="")
    hypothesis = folded.index("<summary>仮説</summary>")
    siblings = folded.index("fold siblings")
    axes = folded.index("<summary>探索する軸</summary>")
    assert hypothesis < siblings < axes


# D47 §11.5 の PR4-22・PR4-29: 兄弟がすべて終わり、正負でも判定の区分でも比べられる兄弟が
# 2 枚未満なら「比べられる作り方が足りない」。片方の比べだけ足りないときは添えない。
def test_is_short() -> None:
    plus = _way(signs=(1, 1))
    not_run = _way("a-20261120-pair-b", ran=False, verdict=None, signs=None)
    assert is_short([plus, not_run]) and not is_split([plus, not_run])
    assert f"short-ways'>{SHORT_TEXT}" in fold_html([plus, not_run], "x")
    half = _way("a-20261120-pair-b", signs=(1, None))  # 判定の区分は 2 枚、正負は 1 枚
    assert not is_short([plus, half])
    running = _way("a-20261120-pair-b", place="taken", verdict=None, signs=None)
    assert not is_short([plus, running])
    assert "short-ways" not in fold_html([plus, _way("a-20261120-pair-b", signs=(1, 1))], "x")


# D47 §11.5 の PR4-24・PR4-32: 発想役の指示文の割れの定義は、画面の定義と同じ字句。
def test_ideator_definition_matches_the_screen() -> None:
    root = Path(__file__).resolve().parents[3]
    text = (root / ".claude" / "agents" / "ideator.md").read_text(encoding="utf-8")
    assert DEFINITION_TEXT in text
    assert DEFINITION_TEXT in fold_html([_way()], "x")


# D47 §11.5 の PR4-5 = C・PR4-26: 正負が揃っていても判定の区分だけで割れる。「条件をすべて
# 満たした」は「満たす」と同じ区分として比べる。
def test_split_by_verdict_class_only() -> None:
    below = _way(signs=(1, 1))
    meets = _way("a-20261120-pair-b", verdict="MEETS_STANDARD", signs=(1, 1))
    assert is_split([below, meets])
    mechanism = _way("a-20261120-pair-c", verdict="MET_IN_MECHANISM_CHECK", signs=(1, 1))
    assert verdict_class("MET_IN_MECHANISM_CHECK") == verdict_class("MEETS_STANDARD")
    assert not is_split([meets, mechanism])
    assert is_split([below, mechanism])


# D47 §11.5 の PR4-33（5 回目の確認ページの決定）: カードがまだ実行されていても（`taken/`）、版 1 の
# 判定があれば版 1 の判定と向きを出し、状態の列は「進行中」。割れの印は兄弟がすべて終わってから。
def test_a_running_sibling_shows_its_version_one_result() -> None:
    done = _way(signs=(1, 1))
    running = _way("a-20261120-pair-b", place="taken", verdict="BELOW_STANDARD", signs=(-1, -1))
    page = fold_html([done, running], "x")
    row = page[page.index("a-20261120-pair-b.html") :]
    row = row[: row.index("</tr>")]
    assert "<td>進行中</td>" in row
    assert f"<td>{rv.VERDICT_NAMES['BELOW_STANDARD']}</td>" in row
    assert f"<td>{MINUS}</td>" in row
    assert direction_of(running) == (MINUS, -1)
    assert not is_split([done, running]) and "split-ways" not in page
