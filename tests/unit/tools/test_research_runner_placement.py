"""取り出しのときの場所の振り分けの判定（D40 §3.1、実装 PR 1）のテスト。
人工の値だけ。AWS を呼ばない。

- D40 §3.1.3 の判定の表の全行（1〜11）を、表の形で当てる。行 9（設定の形が違う）は設定を読む所の
  ツールの失敗として同じ表の中で当てる。
- Voyager Research Engine が `place: auto` で判定を呼ぶ
  流れは `test_research_runner_intake_placement.py`（実装
  PR 3）。ここには、AWS の口の無い Voyager Research Engine と
  壊れた `auto` の設定で取り出さないことだけを残す。
"""

from __future__ import annotations

import copy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.fixtures.research_runner import QUEUE, RAW, make_rig
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.compute import COMPUTE_PATH, PLACE_AUTO, parse_compute
from tools.ops.research_runner.placement import (
    REASONS,
    RULE_AWS_FIRST,
    Placement,
    PlacementInputs,
    aws_has_room,
    decide_place,
)
from tools.ops.research_runner.resources import MAX_SLOTS

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

SHIPPED: dict[str, Any] = yaml.safe_load(
    Path(__file__).resolve().parents[3].joinpath(COMPUTE_PATH).read_text(encoding="utf-8")
)

#: 判定の入力の土台（人工の値。AWS に空きあり・両方の入口は空・Mac の枠は空き・届く）。
#: 見込み 6.1 ドルは D40 §3.1.2 の b の【見積もり】と同じ大きさの人工の値。
BASE = PlacementInputs(
    budget_stop=False,
    month_spend_usd=10.0,
    estimate_usd=6.1,
    monthly_budget_usd=50.0,
    aws_cards=1,
    max_machines=3,
    aws_lane_busy=False,
    mac_lane_busy=False,
    mac_used_slots=0,
    mac_max_slots=MAX_SLOTS,
    reachable=True,
)


def _setting(place: str, **top: Any) -> dict[str, Any]:
    """出荷ファイルの写しの `place` を置き換えた設定（研究の保存先の名前は出荷ファイルのまま）。"""
    data = copy.deepcopy(SHIPPED)
    data["place"] = place
    if place == PLACE_AUTO:
        data["auto"] = {"rule": RULE_AWS_FIRST}
    data.update(top)
    return data


#: D40 §3.1.3 の判定の表（行・設定・入力の差・判定（`None` = 取り出さない）・理由の記録）。
#: 行 9 は判定ではなく設定を読む所のツールの失敗（理由の記録なし。Mac に倒さない）。
TABLE: list[tuple[int, dict[str, Any], dict[str, Any], str | None, str | None]] = [
    # 1: 止まりなし、今月 10 ドル、AWS の進行中 1 枚、AWS の入口は空 → AWS
    (1, _setting("auto"), {}, "aws", "aws_free"),
    # 2: 止まりなし、今月 45 ドル（＋見込み 6.1 で 51.1 > 50）、Mac の枠 0 使用、
    #    Mac の入口は空 → Mac
    (2, _setting("auto"), {"month_spend_usd": 45.0}, "mac", "budget_room"),
    # 3: CLOUD_BUDGET が開いている、Mac の枠 1 使用、Mac の入口は空 → Mac
    (3, _setting("auto"), {"budget_stop": True, "mac_used_slots": 1}, "mac", "budget_stop"),
    # 4: AWS の進行中 3 枚（上限 3）、Mac の枠 0 使用 → Mac
    (4, _setting("auto"), {"aws_cards": 3}, "mac", "machines"),
    # 5: AWS に空きあり、AWS の入口に C2 のカード → 取り出さない（R1 は Mac に回さない）
    (5, _setting("auto"), {"aws_lane_busy": True}, None, "aws_lane_busy"),
    # 6: AWS に空きなし、Mac の枠 2 使用 → 取り出さない
    (6, _setting("auto"), {"aws_cards": 3, "mac_used_slots": 2}, None, "mac_full"),
    # 7: AWS に空きなし、Mac の枠は空き、Mac の入口に C3 のカード → 取り出さない
    (7, _setting("auto"), {"aws_cards": 3, "mac_lane_busy": True}, None, "mac_lane_busy"),
    # 8: place: auto で、この 1 歩で S3 に届かなかった → 取り出さない（H5 (a)・H16 (a)）
    (8, _setting("auto"), {"reachable": False}, None, "unreachable"),
    # 9: compute.yaml の形が違う → 取り出さない（ツールの失敗。Mac に倒さない）
    (9, _setting("auto", auto={"rule": "spare_first"}), {}, None, None),
    # 10: place: mac → Mac（いまのまま。枠の空きが要る。届くかは見ない）
    (10, _setting("mac"), {"reachable": False}, "mac", "fixed"),
    # 11: place: aws → AWS（いまのまま。届くかは見ない）
    (11, _setting("aws"), {"reachable": False}, "aws", "fixed"),
]


@pytest.mark.parametrize(
    ("row", "setting", "changes", "place", "reason"),
    TABLE,
    ids=[f"row{row}" for row, *_ in TABLE],
)
def test_every_row_of_the_intake_table(
    row: int,
    setting: dict[str, Any],
    changes: dict[str, Any],
    place: str | None,
    reason: str | None,
) -> None:
    if reason is None:  # 行 9
        with pytest.raises(ToolFailure):
            parse_compute(setting)
        return
    settings = parse_compute(setting)
    decided = decide_place(settings.place, settings.rule, replace(BASE, **changes))
    assert (decided.place, decided.reason) == (place, reason), f"行 {row}"
    assert decided.rule == (RULE_AWS_FIRST if settings.place == PLACE_AUTO else None)
    assert decided.reason in REASONS


def test_the_table_covers_rows_one_to_eleven() -> None:
    assert [row for row, *_ in TABLE] == list(range(1, 12))


# --- 表の行の境と細部 -------------------------------------------------------------------------


def test_the_budget_room_includes_the_cap_itself() -> None:
    """「見込みを足しても上限以下」（H3 (a)）: ちょうど上限は空きあり、少しでも超えれば無し。"""
    exact = replace(BASE, month_spend_usd=43.0, estimate_usd=7.0)
    assert aws_has_room(exact)
    assert decide_place("auto", RULE_AWS_FIRST, exact) == Placement("aws", "aws_free", "aws_first")
    over = replace(exact, month_spend_usd=43.01)
    assert not aws_has_room(over)
    assert decide_place("auto", RULE_AWS_FIRST, over).reason == "budget_room"


def test_the_machines_room_is_cards_below_the_cap() -> None:
    """「台数に空きがある」= AWS で進行中のカードの枚数 < 台数の上限（H2 (a)）。"""
    assert aws_has_room(replace(BASE, aws_cards=2))
    assert not aws_has_room(replace(BASE, aws_cards=3))
    assert not aws_has_room(replace(BASE, aws_cards=4))


def test_the_lanes_are_counted_per_place_under_auto() -> None:
    """`auto` では起動待ちまでの段を場所ごとに数える（H13 (a)）: Mac の入口が埋まっていても、
    AWS に空きがあれば AWS に取り出す。AWS の入口が埋まっていても、AWS に空きが無ければ Mac へ。"""
    mac_busy = replace(BASE, mac_lane_busy=True)
    assert decide_place("auto", RULE_AWS_FIRST, mac_busy).place == "aws"
    aws_busy_full = replace(BASE, aws_lane_busy=True, aws_cards=3)
    assert decide_place("auto", RULE_AWS_FIRST, aws_busy_full) == Placement(
        "mac", "machines", "aws_first"
    )


def test_unreachable_comes_before_everything_under_auto() -> None:
    """届かない 1 歩（H5 (a)）は、Mac に回せる入力でも取り出さない（判定の順の (2)）。"""
    for changes in ({}, {"budget_stop": True}, {"aws_cards": 3}):
        decided = decide_place("auto", RULE_AWS_FIRST, replace(BASE, reachable=False, **changes))
        assert decided == Placement(None, "unreachable", "aws_first")


def test_the_first_missing_room_names_the_reason() -> None:
    """AWS に空きが無い理由が重なるときは、止まり → 予算 → 台数の順で最初のもの。"""
    both = replace(BASE, budget_stop=True, month_spend_usd=49.0, aws_cards=3)
    assert decide_place("auto", RULE_AWS_FIRST, both).reason == "budget_stop"
    money_and_machines = replace(BASE, month_spend_usd=49.0, aws_cards=3)
    assert decide_place("auto", RULE_AWS_FIRST, money_and_machines).reason == "budget_room"


def test_the_fixed_places_keep_todays_intake() -> None:
    """行 10・11: `mac` は Mac の枠の空きが要る。`aws` は予算の止まりの間は取り出さない
    （H12 (a)）。どちらも届くか・予算の空き・台数は見ない。"""
    full = replace(BASE, mac_used_slots=MAX_SLOTS)
    assert decide_place("mac", None, full) == Placement(None, "mac_full", None)
    assert decide_place("aws", None, full) == Placement("aws", "fixed", None)
    stopped = replace(BASE, budget_stop=True)
    assert decide_place("aws", None, stopped) == Placement(None, "budget_stop", None)
    assert decide_place("mac", None, stopped) == Placement("mac", "fixed", None)
    no_room = replace(BASE, month_spend_usd=49.0, aws_cards=3, reachable=False)
    assert decide_place("aws", None, no_room) == Placement("aws", "fixed", None)


def test_unknown_places_and_rules_are_caller_errors() -> None:
    with pytest.raises(ValueError):
        decide_place("gcp", None, BASE)
    with pytest.raises(ValueError):
        decide_place("auto", None, BASE)
    with pytest.raises(ValueError):
        decide_place("auto", "spare_first", BASE)


@pytest.mark.parametrize(
    "changes",
    [
        {"month_spend_usd": -1.0},
        {"estimate_usd": float("nan")},
        {"aws_cards": -1},
        {"max_machines": 0},
        {"mac_max_slots": 0},
    ],
)
def test_impossible_inputs_are_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        replace(BASE, **changes)


# --- Voyager Research Engine（AWS の口が無い・設定が壊れているときは取り出さない） ----------------


def test_the_runner_without_cloud_ports_does_not_take_cards_under_auto(tmp_path: Path) -> None:
    """`place: auto` で AWS の口か研究の保存先が無い Voyager Research Engine は、
    取り出さずにツールの失敗（Mac に
    倒さない。D37 §5.8.1 の 1 への D40 の注記）。カードの場所の記録も書かない。"""
    rig = make_rig(tmp_path)
    rig.world.put_on_main(
        {QUEUE: RAW, COMPUTE_PATH: yaml.safe_dump(_setting("auto")).encode("utf-8")}
    )
    notes = rig.step()
    assert any("place: auto" in note and "ツールの失敗" in note for note in notes)
    assert rig.state()["cards"] == []
    assert not (rig.paths.cloud_dir / "places").exists()


@pytest.mark.parametrize(
    "auto",
    [{"rule": "spare_first"}, {}, None],
    ids=["unknown-rule", "no-rule", "no-item"],
)
def test_the_runner_does_not_take_cards_under_a_broken_auto_setting(
    tmp_path: Path, auto: object
) -> None:
    """判定の表の行 9: `place: auto` で項目 `auto` が壊れている・無いときも、
    Voyager Research Engine は取り出さず
    ツールの失敗（Mac に倒さない。D37 §5.8.1 の 1）。カードの場所の記録も書かない。"""
    setting = _setting("auto")
    if auto is None:
        del setting["auto"]
    else:
        setting["auto"] = auto
    rig = make_rig(tmp_path)
    rig.world.put_on_main({QUEUE: RAW, COMPUTE_PATH: yaml.safe_dump(setting).encode("utf-8")})
    notes = rig.step()
    assert any("ツールの失敗" in note and "auto" in note for note in notes)
    assert rig.state()["cards"] == []
    assert not (rig.paths.cloud_dir / "places").exists()
    assert not rig.wrapper.launched  # Mac の包みも呼ばない
