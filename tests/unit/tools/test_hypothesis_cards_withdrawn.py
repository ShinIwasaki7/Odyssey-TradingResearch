"""取り下げの一覧と、出し直しのカードの重なりの検査（D38 第13節）。

人工のカードを、本物のリポジトリの設定の上に重ねて調べる。カード・理由はすべて人工で、成績は
読まない。本物の一覧は、形と、載っているカードのファイルの有無だけを見る（中身は開かない）。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from tests.fixtures.hypothesis_cards import (
    REPO_ROOT,
    card_bytes,
    card_data,
    run_record,
    with_rationale,
)
from tools.ops.hypothesis_cards.card import parse_card
from tools.ops.hypothesis_cards.changes import CHANGE_OUT_OF_RULES
from tools.ops.hypothesis_cards.emit import dump_document
from tools.ops.hypothesis_cards.generate import change_path, generate, run_record_path
from tools.ops.hypothesis_cards.queue import outcome_bytes
from tools.ops.hypothesis_cards.repo import DictView, DirView, OverlayView, ToolFailure
from tools.ops.hypothesis_cards.screening import (
    CARD_DUPLICATE_RULE,
    check_change,
    known_rule_digests,
    screen_card,
)
from tools.ops.hypothesis_cards.withdrawn import (
    ENDED_ANYTIME_REASONS,
    ENDED_BEFORE_REPORT_REASONS,
    WITHDRAWN_PATH,
    ended_midway,
    listing_problems,
    released_for,
    withdrawn_cards,
)
from tools.ops.research_runner.reasons import REASONS, Action, Scope

pytestmark = pytest.mark.repo_inputs("research/hypotheses/")

VIEW = DirView(REPO_ROOT)
OLD = card_data(mouth="ai", title="old-idea")
OLD_ID = str(OLD["id"])
OLD_RAW = card_bytes(OLD)
OUTCOME = f"research/hypotheses/done/{OLD_ID}.outcome.yaml"
ENDED_AT = "2026-12-29T03:00:00Z"


def _listing(*cards: str) -> bytes:
    rows = [
        {"card": card, "mouth": "ai", "withdrawn_on": "2026-12-29", "reason": "人工の理由"}
        for card in cards
    ]
    return dump_document({"schema_version": 1, "cards": rows})


def _world(
    *,
    place: str = "done",
    listing: bytes | None = None,
    reason: str = "HUMAN_CARD_STOP",
    last: int = 1,
    extra: dict[str, bytes] | None = None,
) -> OverlayView:
    """人工の古いカード（`place`）と、その版 1 の生成物と、取り下げの一覧を重ねた時点。"""
    generated = generate(VIEW, card=OLD_RAW, version=1, changes={}).files
    files = {f"research/hypotheses/{place}/{OLD_ID}.yaml": OLD_RAW, **generated, **(extra or {})}
    if place == "done":
        files[OUTCOME] = outcome_bytes(OLD_ID, reason=reason, at=ENDED_AT, last_version=last)
    files[WITHDRAWN_PATH] = _listing(OLD_ID) if listing is None else listing
    return OverlayView(VIEW, files)


def _again(**changes: Any) -> dict[str, Any]:
    """古いカードと同じ戦略・同じ値の、新しい名前の人間の口のカード（書式の版 3）。"""
    return with_rationale(card_data(title="new-name", created_at="2026-12-30T03:00:00Z", **changes))


def test_the_same_content_passes_after_the_withdrawn_card_ended() -> None:
    result = screen_card(_world(), card_bytes(_again()), new_card=True)
    assert result.passed, result.problems


def test_an_unlisted_card_still_blocks_with_both_the_card_and_the_declaration() -> None:
    result = screen_card(_world(listing=_listing()), card_bytes(_again()))
    assert result.reason == CARD_DUPLICATE_RULE
    # 相手はカードと宣言の 2 つ。取り下げでは両方が外れる（上のテスト）。
    assert len(result.problems) == 2
    assert any("/done/" in item for item in result.problems)
    assert any("configs/strategies/" in item for item in result.problems)


@pytest.mark.parametrize("reason", ["REPRO_MISMATCH", "REPRO_ENV_MISMATCH"])
def test_a_card_ended_on_a_mismatch_blocks_until_it_is_listed(reason: str) -> None:
    """再現の不一致で終えたカードも、一覧に載るまでは相手のまま。終えた後の PR で一覧に足せる。"""
    other = "a-20261121-other-idea"
    before = _world(reason=reason, last=2, listing=_listing(other))
    result = screen_card(before, card_bytes(_again()))
    assert result.reason == CARD_DUPLICATE_RULE and len(result.problems) == 2
    after = _world(reason=reason, last=2, listing=_listing(other, OLD_ID))
    assert listing_problems(before, after) == []
    assert screen_card(after, card_bytes(_again())).passed


def test_a_listed_card_that_has_not_ended_still_blocks() -> None:
    result = screen_card(_world(place="taken"), card_bytes(_again()))
    assert result.reason == CARD_DUPLICATE_RULE and len(result.problems) == 2


def _other_grid(data: dict[str, Any]) -> None:
    data["grid"]["axes"][1]["values"] = [1.5, 2.0]


def _other_fixed_value(data: dict[str, Any]) -> None:
    data["strategy"]["components"][0]["parameters"]["period"]["value"] = 15


@pytest.mark.parametrize("change", [_other_grid, _other_fixed_value])
def test_a_card_with_other_values_still_falls(change: Callable[[dict[str, Any]], None]) -> None:
    """格子の値も、格子の外の固定の値も、変えたら「同じ内容」ではない（重なりで落ちる）。"""
    data = _again()
    change(data)
    data["rule"] = "短い EMA が長い EMA を上抜けたら買う規則"
    result = screen_card(_world(), card_bytes(data))
    assert result.reason == CARD_DUPLICATE_RULE, result.problems
    assert len(result.problems) == 2


def test_an_ai_card_with_the_same_content_still_falls() -> None:
    """出し直すカードは人間が選ぶ。AI の口のカードには今までどおり当てる。"""
    result = screen_card(_world(), card_bytes(_again(mouth="ai")))
    assert result.reason == CARD_DUPLICATE_RULE


def test_a_second_resubmission_meets_the_first_one() -> None:
    first = card_data(title="first-again", created_at="2026-12-30T02:00:00Z")
    view = _world(extra={f"research/hypotheses/taken/{first['id']}.yaml": card_bytes(first)})
    result = screen_card(view, card_bytes(_again()))
    assert result.problems == (f"既出の規則と同じ（research/hypotheses/taken/{first['id']}.yaml）",)


@pytest.mark.parametrize(
    "broken",
    [
        b"cards: [\n",
        b"\xff",
        b"schema_version: 2\ncards: []\n",
        b"schema_version: true\ncards: []\n",
        b"schema_version: 1\n",
        b"schema_version: 1\ncards: {}\n",
        b"schema_version: 1\ncards: [x]\n",
        _listing(OLD_ID, OLD_ID),
        _listing("not-a-card"),
        _listing(OLD_ID).replace(b"2026-12-29", b"2026-13-29"),
        _listing(OLD_ID).replace("人工の理由".encode(), b" "),
        _listing(OLD_ID).replace(b"reason:", b"why:"),
        _listing(OLD_ID).replace(b'mouth: "ai"', b'mouth: "human"'),
        _listing(OLD_ID).replace(b'mouth: "ai"', b'mouth: "other"'),
        _listing(OLD_ID) + f"    resubmitted_as: {OLD_ID}\n".encode(),
    ],
)
def test_a_broken_listing_releases_nothing_and_says_why(broken: bytes) -> None:
    view = _world(listing=broken)
    with pytest.raises(ToolFailure):
        withdrawn_cards(view)
    result = screen_card(view, card_bytes(_again()))
    assert result.reason == CARD_DUPLICATE_RULE and len(result.problems) == 3
    assert "取り下げの一覧を使えない" in result.problems[-1]
    # 重ならないカードは、一覧が壊れていても今までどおり通る（理由は注記に出る）。
    other = screen_card(view, card_bytes(card_data(symbol="AUDUSD", title="other")))
    assert other.passed, other.problems
    assert any("取り下げの一覧を使えない" in note for note in other.notes)


def test_without_a_listing_nothing_is_withdrawn() -> None:
    class Missing(OverlayView):
        def read(self, path: str) -> bytes | None:
            return None if path == WITHDRAWN_PATH else OverlayView.read(self, path)

    view = Missing(VIEW, _world().extra)
    assert withdrawn_cards(view) == ()
    assert released_for(view, parse_card(card_bytes(_again()))).problem is None
    assert screen_card(view, card_bytes(_again())).reason == CARD_DUPLICATE_RULE


def _change(card_id: str) -> bytes:
    return dump_document(
        {
            "schema_version": 1,
            "card": card_id,
            "from_version": 1,
            "decision": "CHANGE",
            "change_kind": "PARAMETERS",
            "operations": [
                {
                    "op": "set_axis_values",
                    "instance": "slow_ema",
                    "parameter": "period",
                    "values": [60, 80],
                }
            ],
            "reason": "長い側の移動平均を広げると取引の数がどう変わるかを見る",
            "prediction": "取引が減り、横ばいの局面での負けが減る",
            "memo_sha256": "cd" * 32,
        }
    )


@pytest.mark.parametrize("listed", [True, False])
def test_the_improvement_of_a_resubmitted_card_is_not_blocked_by_the_withdrawn_one(
    listed: bool,
) -> None:
    """値だけの改善の版も、取り下げたカードと「同じ規則」になる。版 1 が同じ内容なら外れる。"""
    raw = card_bytes(_again())
    card_id = str(_again()["id"])
    change = _change(card_id)
    prereg = generate(VIEW, card=raw, version=1, changes={}).files
    view = _world(
        listing=_listing(OLD_ID) if listed else _listing(),
        extra={
            f"research/hypotheses/taken/{card_id}.yaml": raw,
            **prereg,
            f"research/loops/{card_id}/run_v1.yaml": run_record(
                card_id, parse_card(raw).experiment_id, 1
            ),
            change_path(card_id, 2): change,
        },
    )
    result = check_change(view, card=raw, change=change, from_version=1)
    if listed:
        assert result.passed, result.problems
    else:
        assert result.reason == CHANGE_OUT_OF_RULES
        assert any(OLD_ID in problem for problem in result.problems)


@pytest.mark.parametrize("values_only", [True, False])
def test_an_improvement_blocks_only_when_its_wiring_differs(values_only: bool) -> None:
    """値だけを変えた改善の版は版 1 と同じ規則なので一緒に外れ（外さないと版 1 まで落ちる）、部品の
    つなぎ方を変えた改善の版は相手に残る。"""
    improved = card_data(mouth="ai", title="old-idea")
    if values_only:
        improved["strategy"]["components"][1]["parameters"]["period"]["value"] = 60
    else:
        improved["strategy"]["components"][2]["inputs"]["prices"] = ["market:GBPUSD/1h/bid:CLOSE"]
    generated = generate(VIEW, card=OLD_RAW, version=1, changes={}).files
    declared = next(path for path in generated if path.startswith("configs/strategies/"))
    second = declared.replace("_v1.yaml", "_v2.yaml")
    body = dump_document(
        {
            "schema_version": 1,
            "strategy_id": parse_card(OLD_RAW).experiment_id,
            "version": 2,
            **improved["strategy"],
        }
    )
    view = _world(extra={second: body})
    again = screen_card(view, card_bytes(_again()))
    assert again.passed, again.problems
    # 出し直しのカードが、相手に残った改善の版と同じ規則になれば当たる。
    known = known_rule_digests(view, released=released_for(view, parse_card(card_bytes(_again()))))
    left = [path for paths in known.digests.values() for path in paths if path == second]
    assert left == ([] if values_only else [second])


@pytest.mark.parametrize(
    "reason", ["REPORTED", "NOT_CANDIDATE", "GATE_FAILED", CARD_DUPLICATE_RULE, "SOMETHING_NEW"]
)
def test_a_card_that_ended_in_another_way_still_blocks(reason: str) -> None:
    view = _world(reason=reason)
    assert screen_card(view, card_bytes(_again())).reason == CARD_DUPLICATE_RULE
    assert len(listing_problems(DictView({}), view)) == 1


def _recorded(version: int) -> dict[str, bytes]:
    """最後の版の実行記録が main にある世界に足すファイル。"""
    experiment = parse_card(OLD_RAW).experiment_id
    return {run_record_path(OLD_ID, version): run_record(OLD_ID, experiment, version)}


@pytest.mark.parametrize("reason", sorted(ENDED_ANYTIME_REASONS))
@pytest.mark.parametrize("last", [2, 3])
def test_a_common_stop_that_may_follow_the_report_still_blocks(reason: str, last: int) -> None:
    """報告の後にも起きる理由の名前だけでは、報告の前に終えたと言い切れない（版 2 以上で、最後の版の
    実行記録がある）。相手から外さず、一覧に足す PR も CI が落とす。"""
    view = _world(reason=reason, last=last, extra=_recorded(last))
    assert not ended_midway(view, OLD_ID)
    assert len(listing_problems(DictView({}), view)) == 1


def test_a_reported_card_with_a_common_stop_falls_as_a_duplicate() -> None:
    view = _world(reason="TOOL_FAILURE", last=2, extra=_recorded(2))
    result = screen_card(view, card_bytes(_again()))
    assert result.reason == CARD_DUPLICATE_RULE and len(result.problems) == 2


@pytest.mark.parametrize("reason", sorted(ENDED_BEFORE_REPORT_REASONS))
def test_a_stop_that_cannot_follow_the_report_releases_at_any_version(reason: str) -> None:
    """人間の「止めて」と再現の不一致は、版 2 の実行記録があっても報告の PR の前と分かる。"""
    view = _world(reason=reason, last=2, extra=_recorded(2))
    assert ended_midway(view, OLD_ID) and listing_problems(DictView({}), view) == []


@pytest.mark.parametrize("reason", sorted(ENDED_ANYTIME_REASONS))
def test_a_common_stop_releases_when_the_report_was_out_of_reach(reason: str) -> None:
    # 版 1（実行記録があっても、報告を書く段には入れない）と、最後の版の実行記録が無い版 2。
    assert ended_midway(_world(reason=reason, last=1, extra=_recorded(1)), OLD_ID)
    assert ended_midway(_world(reason=reason, last=2, extra=_recorded(1)), OLD_ID)


def test_the_release_through_a_common_stop_reaches_the_duplicate_check() -> None:
    view = _world(reason="TOOL_FAILURE", last=1, extra=_recorded(1))
    result = screen_card(view, card_bytes(_again()))
    assert result.passed, result.problems


@pytest.mark.parametrize("value", ["true", '"1"', "-1", "null", "1.0"])
def test_an_unreadable_last_version_does_not_release(value: str) -> None:
    raw = outcome_bytes(OLD_ID, reason="TOOL_FAILURE", at=ENDED_AT, last_version=1)
    assert b"last_version: 1" in raw
    changed = raw.replace(b"last_version: 1", f"last_version: {value}".encode())
    assert not ended_midway(OverlayView(_world(), {OUTCOME: changed}), OLD_ID)
    gone = raw.replace(b"last_version: 1\n", b"")
    assert not ended_midway(OverlayView(_world(), {OUTCOME: gone}), OLD_ID)


def test_a_card_without_an_ending_record_still_blocks() -> None:
    broken = _world(extra={})
    for raw in (b"x: [", outcome_bytes("a-20261220-x", reason="RUN_FAILED", at="", last_version=1)):
        view = OverlayView(broken, {OUTCOME: raw})
        assert screen_card(view, card_bytes(_again())).reason == CARD_DUPLICATE_RULE


def test_the_midway_reasons_are_the_stops_a_human_can_end_before_the_report() -> None:
    """Voyager Research Engine の止まりの表とそろえる。
    表に理由が増えたら、取り下げてよい終わり方かをここで決める。"""
    endable = {
        row.identifier
        for row in REASONS.values()
        if row.scope is not Scope.GLOBAL
        and any(option.action in {Action.END_CARD, Action.END_RUN} for option in row.options)
    }
    after_the_analysis = {
        "GATE_FAILED",
        "VERIFIER_FAILED",
        "REVIEW_FAILED",
        "REVIEW_NEEDS_DECLARATION",
        "REVIEW_DEFERRED",
        "FIXATION_TOOL_MISSING",
        "FIXATION_CHECK_FAILED",
        "MAIN_CHECKOUT_NOT_READY",
        "PENDING_JUDGMENT_NOT_CLEAR",
    }
    assert not ENDED_BEFORE_REPORT_REASONS & ENDED_ANYTIME_REASONS
    assert endable - after_the_analysis == ENDED_BEFORE_REPORT_REASONS | ENDED_ANYTIME_REASONS


def test_the_ci_checks_only_the_added_lines() -> None:
    """途中のカードと、人間が途中で終えたカードは足せる。無いカードは足せない。前からある行は見ない。"""
    empty = DictView({})
    assert listing_problems(empty, _world(place="taken")) == []
    assert listing_problems(empty, _world()) == []
    assert listing_problems(None, _world()) == []
    missing = DictView({WITHDRAWN_PATH: _listing(OLD_ID)})
    assert len(listing_problems(empty, missing)) == 1
    assert listing_problems(missing, missing) == []
    assert len(listing_problems(empty, DictView({WITHDRAWN_PATH: b"x: ["}))) == 1


def test_the_real_listing_is_well_formed_and_names_existing_cards() -> None:
    """一覧の書き間違いを merge の前に CI で落とす（実行の時は何も外さず、気づきにくい）。"""
    entries = withdrawn_cards(VIEW)
    for entry in entries:
        places = [
            place
            for place in ("taken", "done")
            if (REPO_ROOT / f"research/hypotheses/{place}/{entry.card_id}.yaml").is_file()
        ]
        assert len(places) == 1, entry.card_id
