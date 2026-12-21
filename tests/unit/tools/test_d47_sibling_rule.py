"""D47 実装 PR 4: 兄弟のカードの受け取りの骨組み（組の名前・空き・兄弟の決まり・作り方 1 つ）。

各試験は D47 の文と 1 対 1 に対応する（試験の名前の上の注に節を書く）。カードはすべて人工で、値は
架空。成績は扱わない。発想の識別子の形・兄弟の決まりの通貨と配線の確かめ・研究の画面の表は、確認
ページの答えの後に足す。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
import yaml

from tests.fixtures.hypothesis_cards import RATIONALE, card_bytes, card_data, with_rationale
from tools.ops.hypothesis_cards.card import parse_card
from tools.ops.research_runner.ideas import (
    DISCARD_CHECK_FAILED,
    DISCARD_LABELS,
    DISCARD_OVER_CAPACITY,
    DISCARD_REASONS,
    DISCARD_SIBLING_RULE,
    GROUP_FIELD,
    SiblingPlan,
    plan_siblings,
    read_group,
    sibling_problems,
    strip_group,
    with_idea_id,
)
from tools.ops.research_runner.texts import WeeklyCounts, weekly_body


def _card(
    title: str,
    *,
    group: str | None = None,
    kind: str = "TREND_FOLLOWING",
    rationale: Mapping[str, str] | None = None,
    fail: bool = False,
) -> bytes:
    data: dict[str, Any] = with_rationale(
        card_data(mouth="ai", title=title, symbol="AUDUSD"),
        kind=kind,
        rationale=None if rationale is None else dict(rationale),
    )
    if fail:
        # 人工の検査（`_check`）が落とす印。本物の検査は通さない。
        data["inspiration"] = "落とす印"
    if group is not None:
        data[GROUP_FIELD] = group
    return card_bytes(data)


def _check(raw: bytes, accepted: Mapping[str, bytes]) -> tuple[str, bytes] | None:
    """実行器の第3.5節の 1〜6 の代わり（人工）。組の欄が外れていることも確かめる。"""
    data = yaml.safe_load(raw.decode("utf-8"))
    assert GROUP_FIELD not in data
    if data["inspiration"] == "落とす印" or data["id"] in accepted:
        return None
    return str(data["id"]), raw


def _plan(written: list[bytes], capacity: int = 3) -> SiblingPlan:
    return plan_siblings(written, capacity, _check)


def _ids(plan: SiblingPlan) -> list[str]:
    return [card.card_id for card in plan.accepted]


# D47 §9・§11.1 の 4: 捨てた理由に兄弟の決まりを足し、週の要約は §9 の順に並べる。
def test_discard_reasons_follow_design_order() -> None:
    assert DISCARD_REASONS == (DISCARD_CHECK_FAILED, DISCARD_SIBLING_RULE, DISCARD_OVER_CAPACITY)
    assert DISCARD_LABELS[DISCARD_SIBLING_RULE] == "兄弟の決まりに外れた"
    body = weekly_body(
        start="a",
        end="b",
        counts=WeeklyCounts(
            cards_discarded=4,
            discard_reasons={
                DISCARD_OVER_CAPACITY: 1,
                DISCARD_SIBLING_RULE: 2,
                DISCARD_CHECK_FAILED: 1,
            },
        ),
    )
    assert "（検査に落ちた 1・兄弟の決まりに外れた 2・空きを超えた 1）" in body


# D47 §6.2: 組の名前は起動の中だけの名前。形が合わなければ問題を返す。
def test_read_group() -> None:
    assert read_group(_card("solo")) == (None, None)
    assert read_group(_card("pair-a", group="g1")) == ("g1", None)
    group, problem = read_group(_card("pair-a", group="group-one"))
    assert group is None and problem is not None
    assert read_group(b"::: not yaml") == (None, None)


# D47 §6.2: 組の名前は検査の前に外し、ほかの中身は変えない。外したカードは版 3 の書式に通る。
def test_strip_group_keeps_everything_else() -> None:
    raw = _card("pair-a", group="g2")
    stripped = strip_group(raw)
    assert stripped is not None
    before = yaml.safe_load(raw.decode("utf-8"))
    after = yaml.safe_load(stripped.decode("utf-8"))
    before.pop(GROUP_FIELD)
    assert after == before
    assert parse_card(stripped, new_card=True).idea_id is None
    assert strip_group(_card("solo")) is None


# D47 §6.2: 実行器が付ける発想の識別子（形は答えの後。ここでは書式の検査の形の人工の値）。
def test_with_idea_id_adds_one_line() -> None:
    raw = _card("pair-a")
    added = with_idea_id(raw, "idea-example-g1")
    assert added is not None and added.startswith(raw)
    assert parse_card(added).idea_id == "idea-example-g1"
    assert with_idea_id(added, "idea-example-g1") is None
    assert with_idea_id(raw, "G1") is None
    assert with_idea_id(_card("pair-a", group="g1"), "idea-example-g1") is None


# D47 §6.2: 兄弟は同じ種類の札・同じ理由の文を持つ。
def test_sibling_problems() -> None:
    same = [_card("pair-a"), _card("pair-b")]
    assert sibling_problems(same) == ()
    assert sibling_problems([_card("pair-a")]) == ()
    kinds = [_card("pair-a"), _card("pair-b", kind="MEAN_REVERSION")]
    assert sibling_problems(kinds) == ("兄弟で `idea_kind` が違う",)
    other = dict(RATIONALE) | {"persistence": "別の文で残る理由を書いた"}
    assert sibling_problems([_card("pair-a"), _card("pair-b", rationale=other)]) == (
        "兄弟で `rationale` が違う",
    )


# D47 §6.2・表 2 の I0 の E1: 兄弟 2〜3 枚を受け取り、組の名前を持つ。兄弟でないカードも受け取る。
def test_plan_accepts_siblings_and_single() -> None:
    plan = _plan([_card("pair-a", group="g1"), _card("pair-b", group="g1"), _card("solo")])
    assert _ids(plan) == ["a-20261120-pair-a", "a-20261120-pair-b", "a-20261120-solo"]
    assert plan.reasons == {}
    assert {group: len(cards) for group, cards in plan.groups().items()} == {"g1": 2}
    assert all(GROUP_FIELD.encode() not in card.raw for card in plan.accepted)


# D47 §6.3: 空きを超えた兄弟は今のまま捨て、受け取った兄弟が 1 枚なら「作り方 1 つ」として残る。
def test_plan_capacity_leaves_one_way() -> None:
    plan = _plan([_card("pair-a", group="g1"), _card("pair-b", group="g1")], capacity=1)
    assert _ids(plan) == ["a-20261120-pair-a"]
    assert plan.reasons == {DISCARD_OVER_CAPACITY: 1}
    assert [len(cards) for cards in plan.groups().values()] == [1]


# 表 2 の I0 の E1: 今の検査で減って 1 枚になった組も「作り方 1 つ」として受け取る。
def test_plan_check_failure_leaves_one_way() -> None:
    plan = _plan([_card("pair-a", group="g1"), _card("pair-b", group="g1", fail=True)])
    assert _ids(plan) == ["a-20261120-pair-a"]
    assert plan.reasons == {DISCARD_CHECK_FAILED: 1}
    assert plan.groups()["g1"][0].card_id == "a-20261120-pair-a"


# D47 §6.2: 兄弟は 2〜3 枚（発想役が書いた枚数で見る）。外れた組は空きに数えず組ごと捨てる。
@pytest.mark.parametrize("count", [1, 4])
def test_plan_group_size(count: int) -> None:
    written = [_card(f"pair-{index}", group="g1") for index in range(count)]
    plan = _plan([*written, _card("solo")])
    assert _ids(plan) == ["a-20261120-solo"]
    assert plan.reasons == {DISCARD_SIBLING_RULE: count}


# D47 §6.2: 種類の札か理由の文が違う組は、受け取った兄弟を全部捨てる（空いた枠は埋め直さない）。
def test_plan_mismatch_drops_whole_group() -> None:
    plan = _plan(
        [
            _card("pair-a", group="g1"),
            _card("pair-b", group="g1", kind="MEAN_REVERSION"),
            _card("solo"),
        ]
    )
    assert _ids(plan) == ["a-20261120-solo"]
    assert plan.reasons == {DISCARD_SIBLING_RULE: 2}


# D47 §6.2: 組の名前の形が合わないカードは書式の不合格として捨てる。
def test_plan_bad_group_name_is_check_failure() -> None:
    plan = _plan([_card("pair-a", group="first"), _card("solo")])
    assert _ids(plan) == ["a-20261120-solo"]
    assert plan.reasons == {DISCARD_CHECK_FAILED: 1}


# D47 §6.2: 2 つの組は別の発想として受け取る。
def test_plan_two_groups() -> None:
    plan = _plan(
        [
            _card("pair-a", group="g1"),
            _card("pair-b", group="g1"),
            _card("pair-c", group="g2", kind="MEAN_REVERSION"),
            _card("pair-d", group="g2", kind="MEAN_REVERSION"),
        ],
        capacity=3,
    )
    groups = plan.groups()
    assert [card.card_id for card in groups["g1"]] == ["a-20261120-pair-a", "a-20261120-pair-b"]
    assert [card.card_id for card in groups["g2"]] == ["a-20261120-pair-c"]
    assert plan.reasons == {DISCARD_OVER_CAPACITY: 1}
