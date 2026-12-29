"""D47 実装 PR 4: 兄弟のカードの受け取り（組の名前・空き・兄弟の決まり・発想の識別子）。

各テストは D47 の文と 1 対 1 に対応する（テストの名前の上の注に節を書く。
§11.5 は実装 PR 4 の決定）。
カードはすべて人工で、値は架空。成績は扱わない。研究の画面の表のテストは
`tests/unit/tools/test_d47_sibling_table.py`。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.fixtures.hypothesis_cards import RATIONALE, card_bytes, card_data, with_rationale
from tests.fixtures.research_runner import make_rig
from tools.ops.hypothesis_cards.card import parse_card
from tools.ops.research_runner.ideas import (
    DISCARD_CHECK_FAILED,
    DISCARD_LABELS,
    DISCARD_OVER_CAPACITY,
    DISCARD_REASONS,
    DISCARD_SIBLING_RULE,
    GROUP_FIELD,
    SiblingPlan,
    idea_id_of,
    plan_siblings,
    read_group,
    sibling_problems,
    strip_group,
    with_idea_id,
)
from tools.ops.research_runner.ports import IdeatorOutput
from tools.ops.research_runner.texts import WeeklyCounts, weekly_body

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

#: 兄弟の作り方（配線）の人工の違い: 損切りの水準の部品が読む価格の列を替える。
_WAYS = ("LOW", "CLOSE", "HIGH")


def _card(
    title: str,
    *,
    group: str | None = None,
    kind: str = "TREND_FOLLOWING",
    rationale: Mapping[str, str] | None = None,
    fail: bool = False,
    symbol: str = "AUDUSD",
    way: int = 0,
) -> bytes:
    return card_bytes(
        _data(title, group=group, kind=kind, rationale=rationale, fail=fail, symbol=symbol, way=way)
    )


def _data(
    title: str,
    *,
    group: str | None = None,
    kind: str = "TREND_FOLLOWING",
    rationale: Mapping[str, str] | None = None,
    fail: bool = False,
    symbol: str = "AUDUSD",
    way: int = 0,
) -> dict[str, Any]:
    data: dict[str, Any] = with_rationale(
        card_data(mouth="ai", title=title, symbol=symbol),
        kind=kind,
        rationale=None if rationale is None else dict(rationale),
    )
    stop = next(c for c in data["strategy"]["components"] if c["instance_id"] == "stop_level")
    stop["inputs"]["prices"] = [f"market:{symbol}/1h/bid:{_WAYS[way]}"]
    if fail:
        # 人工の検査（`_check`）が落とす印。本物の検査は通さない。
        data["inspiration"] = "落とす印"
    if group is not None:
        data[GROUP_FIELD] = group
    return data


def _check(raw: bytes, accepted: Mapping[str, bytes]) -> tuple[str, bytes] | None:
    """Voyager Research Engine の第3.5節の 1〜6 の代わり（人工）。
    組の欄が外れていることも確かめる。"""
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


# D47 §6.2: Voyager Research Engine が付ける発想の識別子を 1 行足す（ここでは書式の検査の形の人工の
# 値）。
def test_with_idea_id_adds_one_line() -> None:
    raw = _card("pair-a")
    added = with_idea_id(raw, "idea-example-g1")
    assert added is not None and added.startswith(raw)
    assert parse_card(added).idea_id == "idea-example-g1"
    assert with_idea_id(added, "idea-example-g1") is None
    assert with_idea_id(raw, "G1") is None
    assert with_idea_id(_card("pair-a", group="g1"), "idea-example-g1") is None


# D47 §6.2・§11.5 の PR4-3 = B: 兄弟は同じ通貨・同じ種類の札・同じ理由の文を持ち、配線が違う。
def test_sibling_problems() -> None:
    same = [_card("pair-a"), _card("pair-b", way=1)]
    assert sibling_problems(same) == ()
    assert sibling_problems([_card("pair-a")]) == ()
    kinds = [_card("pair-a"), _card("pair-b", kind="MEAN_REVERSION", way=1)]
    assert sibling_problems(kinds) == ("兄弟で `idea_kind` が違う",)
    other = dict(RATIONALE) | {"persistence": "別の文で残る理由を書いた"}
    assert sibling_problems([_card("pair-a"), _card("pair-b", rationale=other, way=1)]) == (
        "兄弟で `rationale` が違う",
    )
    symbols = [_card("pair-a"), _card("pair-b", symbol="USDJPY", way=1)]
    assert sibling_problems(symbols) == ("兄弟で `symbol` が違う",)


# D47 §6.3・§11.5 の PR4-3 = B: 値だけを変えた兄弟（配線が同じ）は兄弟の決まりに外れる。
def test_values_only_siblings_are_not_two_ways() -> None:
    first = _data("pair-a")
    second = _data("pair-b")
    second["strategy"]["components"][0]["parameters"]["period"]["value"] = 30
    raws = [card_bytes(first), card_bytes(second)]
    assert sibling_problems(raws) == ("兄弟どうしで配線が同じ（値だけの違い）",)
    broken = _data("pair-c", way=1)
    broken["strategy"]["components"] = "壊れた配線"
    assert "兄弟の戦略の配線を比べられない" in sibling_problems([raws[0], card_bytes(broken)])


# D47 §6.2・§11.5 の PR4-2 = A: 発想の識別子は ideator- ＋ 起動の時刻（英小文字）＋ 組の名前。
def test_idea_id_of() -> None:
    assert idea_id_of("2026-12-21T04:45:00Z", "g1") == "ideator-20261221t044500z-g1"
    assert idea_id_of(None, "g1") is None
    assert idea_id_of("not-a-time", "g1") is None
    assert idea_id_of("2026-12-21T04:45:00Z", "first") is None


# D47 §6.2・表 2 の I0 の E1: 兄弟 2〜3 枚を受け取り、組の名前を持つ。兄弟でないカードも受け取る。
def test_plan_accepts_siblings_and_single() -> None:
    plan = _plan([_card("pair-a", group="g1"), _card("pair-b", group="g1", way=1), _card("solo")])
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


# D47 §6.2・§11.5 の PR4-11・PR4-4: 兄弟は 2〜3 枚（発想役が書いた枚数で見る）。枚数の決まりも空きと
# 検査の後に当て、外れた組の受け取った分を捨てる（空いた枠は埋め直さない）。
def test_plan_group_size_one() -> None:
    plan = _plan([_card("pair-0", group="g1"), _card("solo")])
    assert _ids(plan) == ["a-20261120-solo"]
    assert plan.reasons == {DISCARD_SIBLING_RULE: 1}


def test_plan_group_size_four_uses_the_capacity() -> None:
    written = [_card(f"pair-{index}", group="g1", way=index % 3) for index in range(4)]
    plan = _plan([*written, _card("solo")])
    assert _ids(plan) == []
    assert plan.reasons == {DISCARD_SIBLING_RULE: 3, DISCARD_OVER_CAPACITY: 2}


# D47 §6.2: 種類の札か理由の文が違う組は、受け取った兄弟を全部捨てる（空いた枠は埋め直さない）。
def test_plan_mismatch_drops_whole_group() -> None:
    plan = _plan(
        [
            _card("pair-a", group="g1"),
            _card("pair-b", group="g1", kind="MEAN_REVERSION", way=1),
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
            _card("pair-b", group="g1", way=1),
            _card("pair-c", group="g2", kind="MEAN_REVERSION"),
            _card("pair-d", group="g2", kind="MEAN_REVERSION", way=1),
        ],
        capacity=3,
    )
    groups = plan.groups()
    assert [card.card_id for card in groups["g1"]] == ["a-20261120-pair-a", "a-20261120-pair-b"]
    assert [card.card_id for card in groups["g2"]] == ["a-20261120-pair-c"]
    assert plan.reasons == {DISCARD_OVER_CAPACITY: 1}


# --- Voyager Research Engine の受け取り（D25 §5.3 の 5。人工の Voyager Research Engine の世界） ---

_IDEA = re.compile(r"ideator-[0-9]{8}t[0-9]{6}z-g1")
_LEDGER = ("ledger/trial_ledger.jsonl",)


def _cards_pr_files(rig: Any) -> dict[str, dict[str, Any]]:
    pulls = [pr for pr in rig.world.routine() if pr.branch.startswith("runner/cards-")]
    assert len(pulls) == 1
    files = rig.world.files(pulls[0].commit)
    prefix = "research/hypotheses/queue/"
    return {
        path[len(prefix) : -len(".yaml")]: yaml.safe_load(body.decode("utf-8"))
        for path, body in files.items()
        if path.startswith(prefix)
    }


def _discard_reasons(rig: Any) -> dict[str, int]:
    path = rig.paths.events_path
    items = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    found = [item for item in items if item.get("kind") == "cards_discarded"][-1]["reasons"]
    return {str(key): int(value) for key, value in found.items()}


# D47 §6.2・表 2 の I0 の E1: 受け取った兄弟に同じ発想の識別子が付き、組の名前は main に残らない。
def test_runner_gives_siblings_one_idea_id(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    written = (
        _card("pair-a", group="g1"),
        _card("pair-b", group="g1", way=1),
        _card("solo", symbol="USDJPY"),
    )
    rig.workers.add("ideator", IdeatorOutput(written, _LEDGER))
    rig.step()
    rig.step()
    cards = _cards_pr_files(rig)
    assert sorted(cards) == ["a-20261120-pair-a", "a-20261120-pair-b", "a-20261120-solo"]
    ideas = {cards[name].get("idea_id") for name in ("a-20261120-pair-a", "a-20261120-pair-b")}
    assert len(ideas) == 1 and _IDEA.fullmatch(str(next(iter(ideas))))
    assert "idea_id" not in cards["a-20261120-solo"]
    assert all(GROUP_FIELD not in data for data in cards.values())
    assert _discard_reasons(rig) == {}


# D47 §6.2・§6.3、§11.5 の PR4-3 = B・PR4-4 = A: 値だけ違う兄弟は組ごと捨てる。
def test_runner_drops_values_only_siblings(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    first = _data("pair-a", group="g1")
    second = _data("pair-b", group="g1")
    second["strategy"]["components"][2]["parameters"]["lookback"]["value"] = 10
    written = (card_bytes(first), card_bytes(second), _card("solo", symbol="USDJPY"))
    rig.workers.add("ideator", IdeatorOutput(written, _LEDGER))
    rig.step()
    rig.step()
    assert sorted(_cards_pr_files(rig)) == ["a-20261120-solo"]
    assert _discard_reasons(rig) == {DISCARD_SIBLING_RULE: 2}


# D47 §6.3: 空きで 1 枚に減った兄弟も「作り方 1 つ」として発想の識別子を持つ。
def test_runner_keeps_one_way_with_its_idea_id(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    written = (
        _card("alpha", symbol="GBPJPY"),
        _card("beta", symbol="EURJPY"),
        _card("pair-a", group="g1"),
        _card("pair-b", group="g1", way=1),
    )
    rig.workers.add("ideator", IdeatorOutput(written, _LEDGER))
    rig.step()
    rig.step()
    cards = _cards_pr_files(rig)
    assert sorted(cards) == ["a-20261120-alpha", "a-20261120-beta", "a-20261120-pair-a"]
    assert _IDEA.fullmatch(str(cards["a-20261120-pair-a"]["idea_id"]))
    assert _discard_reasons(rig) == {DISCARD_OVER_CAPACITY: 1}


# D47 §11.5 の PR4-19（2 回目の確認ページの決定）: 起動の時刻が読めなければ、組のカードを
# 検査に落ちたものとして捨てる（今の時刻で代えない）。兄弟でないカードはそのまま受け取る。
def test_unreadable_launch_time_drops_the_group() -> None:
    from tools.ops.research_runner.runner import _with_idea_ids

    plan = _plan([_card("pair-a", group="g1"), _card("pair-b", group="g1", way=1), _card("solo")])
    accepted, lost, siblings = _with_idea_ids(plan, None)
    assert list(accepted) == ["a-20261120-solo"] and lost == 2 and siblings == {}
    accepted, lost, siblings = _with_idea_ids(plan, "2026-12-21T04:45:00Z")
    assert lost == 0 and len(accepted) == 3 and siblings == {"g1": 2}
    assert b'idea_id: "ideator-20261221t044500z-g1"' in accepted["a-20261120-pair-b"]


# D47 §11.5 の PR4-18（2 回目の確認ページの決定）と仮置き PR4-P20: 週の要約の発想役の行に、その週に
# 受け取った兄弟の組と枚数を出す（出来事の記録から数える）。
def test_weekly_line_counts_received_siblings(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    written = (_card("pair-a", group="g1"), _card("pair-b", group="g1", way=1), _card("solo"))
    rig.workers.add("ideator", IdeatorOutput(written, _LEDGER))
    rig.step()
    rig.step()
    items = [
        json.loads(line) for line in rig.paths.events_path.read_text(encoding="utf-8").splitlines()
    ]
    event = [item for item in items if item.get("kind") == "cards_written"][-1]
    assert (event["count"], event["sibling_groups"], event["sibling_cards"]) == (3, 1, 2)
    body = weekly_body(
        start="a",
        end="b",
        counts=WeeklyCounts(cards_written=3, sibling_groups=1, sibling_cards=2),
    )
    assert "書いたカード 3、捨てたカード 0、受け取った兄弟 1 組・2 枚、種類ごとの数" in body


# D47 §11.5 の PR4-11: 発想の識別子の行を足せないカードは、そのカードだけを検査に落ちたものとして
# 捨て、組の残りは受け取る（検査で減った組と同じ扱い。1 枚に減れば作り方 1 つ）。
def test_a_card_without_the_idea_line_drops_only_itself() -> None:
    from tools.ops.research_runner.ideas import AcceptedCard
    from tools.ops.research_runner.runner import _with_idea_ids

    good = strip_group(_card("pair-a", group="g1"))
    assert good is not None
    stuck = card_bytes(_data("pair-b", way=1) | {"idea_id": "already-there"})
    plan = SiblingPlan(
        (
            AcceptedCard("a-20261120-pair-a", good, "g1"),
            AcceptedCard("a-20261120-pair-b", stuck, "g1"),
        ),
        {},
    )
    accepted, lost, siblings = _with_idea_ids(plan, "2026-12-21T04:45:00Z")
    assert list(accepted) == ["a-20261120-pair-a"] and lost == 1 and siblings == {"g1": 1}


# D47 §11.5 の PR4-11（PR #523 の 3 巡目の Codex の指摘）: 組の欄が最後の行で改行が無くても外せる。
def test_strip_group_without_a_final_newline() -> None:
    raw = _card("pair-a", group="g1")
    assert raw.endswith(b'idea_group: "g1"\n')
    stripped = strip_group(raw[:-1])
    assert stripped is not None and b"idea_group" not in stripped
    assert parse_card(stripped, new_card=True).idea_id is None


# D47 §11.5 の PR4-11: 組の枚数は発想役が書いた枚数で見る。組の名前を読めたカードは、欄を外せず
# 検査に落ちても枚数に数え、組の残りは「作り方 1 つ」として受け取る（3 巡目の Codex の指摘）。
def test_a_card_whose_group_line_cannot_be_removed_still_counts() -> None:
    first = _card("pair-a", group="g1")
    second = _card("pair-b", group="g1", way=1).replace(b'idea_group: "g1"', b'"idea_group": "g1"')
    assert read_group(second) == ("g1", None) and strip_group(second) is None
    plan = _plan([first, second])
    assert _ids(plan) == ["a-20261120-pair-a"]
    assert plan.reasons == {DISCARD_CHECK_FAILED: 1}
    assert [len(cards) for cards in plan.groups().values()] == [1]
