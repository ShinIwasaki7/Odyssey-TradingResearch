"""改善の変更の提案の検査と適用（D25 §3.9、決定 102・103、仮置き 6・12）のテスト。
人工の提案だけ。"""

from __future__ import annotations

from typing import Any

import pytest

from tests.fixtures.hypothesis_cards import REPO_ROOT, card_bytes, card_data
from tools.ops.hypothesis_cards.card import parse_card
from tools.ops.hypothesis_cards.changes import (
    CHANGE_OUT_OF_RULES,
    MISSING_COMPONENT_KEY,
    MISSING_COMPONENT_LIMIT,
    NEEDS_COMPONENT,
    VALUE_MISSING,
    ChangeRejected,
    accepted_missing_component,
    apply_change,
    initial_state,
    parse_change,
)
from tools.ops.hypothesis_cards.emit import dump_document
from tools.ops.hypothesis_cards.repo import DirView
from tools.ops.hypothesis_cards.screening import check_change

CARD_ID = "h-20261120-dual-ema"


def _proposal(**overrides: object) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schema_version": 1,
        "card": CARD_ID,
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
        "reason": "長い側の移動平均を短くすると取引の数がどう変わるかを見る",
        "prediction": "取引が増える",
        "memo_sha256": "cd" * 32,
    }
    data.update(overrides)
    return {key: value for key, value in data.items() if value is not None}


def _reason(data: dict[str, Any], *, from_version: int = 1) -> str:
    with pytest.raises(ChangeRejected) as caught:
        parse_change(dump_document(data), card_id=CARD_ID, expected_from_version=from_version)
    return caught.value.reason


def test_a_well_formed_proposal_reads() -> None:
    change = parse_change(dump_document(_proposal()), card_id=CARD_ID, expected_from_version=1)
    assert (change.to_version, change.change_kind) == (2, "PARAMETERS")


@pytest.mark.parametrize(
    "overrides",
    [
        {"card": "h-20261120-other"},
        {"from_version": 2},
        {"decision": "MAYBE"},
        {"change_kind": "DATA"},
        {"operations": [{"op": "delete_everything"}]},
        {"operations": [{"op": []}]},
        {
            "change_kind": "STRATEGY_CODE",
            "operations": [
                {
                    "op": "set_parameter",
                    "instance": "stop_level",
                    "parameter": ["lookback"],
                    "value": {"type": "INT", "value": 30},
                }
            ],
        },
        {"memo_sha256": "x"},
        {"memo_sha256": "cd" * 32 + "\n"},
        {"extra": "x"},
    ],
)
def test_format_errors_are_out_of_rules(overrides: dict[str, Any]) -> None:
    assert _reason(_proposal(**overrides)) == CHANGE_OUT_OF_RULES


def test_one_kind_per_change() -> None:
    """操作が `change_kind` と違う種類を含めば落とす（決定 102）。"""
    operations = [
        {
            "op": "set_axis_values",
            "instance": "slow_ema",
            "parameter": "period",
            "values": [60, 80],
        },
        {"op": "set_role", "role": "market_state", "source": None},
    ]
    assert _reason(_proposal(operations=operations)) == CHANGE_OUT_OF_RULES


def test_at_most_two_reevaluations() -> None:
    assert _reason(_proposal(from_version=3), from_version=3) == CHANGE_OUT_OF_RULES


def test_finish_only_after_version_two() -> None:
    finish = {
        "schema_version": 1,
        "card": CARD_ID,
        "from_version": 1,
        "decision": "FINISH",
        "reason": "変えるところが無い",
        "memo_sha256": "cd" * 32,
    }
    assert _reason(finish) == CHANGE_OUT_OF_RULES
    finish["from_version"] = 2
    parsed = parse_change(dump_document(finish), card_id=CARD_ID, expected_from_version=2)
    assert parsed.decision == "FINISH"


def test_ambiguous_carries_a_reason_identifier() -> None:
    ambiguous = {
        "schema_version": 1,
        "card": CARD_ID,
        "from_version": 1,
        "decision": "AMBIGUOUS",
        "reason_id": "RULE_NOT_COVERED",
        "memo_sha256": "cd" * 32,
    }
    parsed = parse_change(dump_document(ambiguous), card_id=CARD_ID, expected_from_version=1)
    assert parsed.reason_id == "RULE_NOT_COVERED"


def test_an_operation_without_its_value_is_value_missing() -> None:
    operations = [{"op": "set_axis_values", "instance": "slow_ema", "parameter": "period"}]
    assert _reason(_proposal(operations=operations)) == VALUE_MISSING
    operations_with_none: list[dict[str, object]] = [
        {"op": "set_parameter", "instance": "stop_level", "parameter": "lookback", "value": None}
    ]
    assert (
        _reason(_proposal(change_kind="STRATEGY_CODE", operations=operations_with_none))
        == VALUE_MISSING
    )


def test_digits_in_the_reason_are_out_of_rules() -> None:
    assert _reason(_proposal(reason="期間を 60 にする")) == CHANGE_OUT_OF_RULES


def _apply(operations: list[dict[str, Any]], kind: str) -> Any:
    card = parse_card(card_bytes(card_data()))
    change = parse_change(
        dump_document(_proposal(change_kind=kind, operations=operations)),
        card_id=CARD_ID,
        expected_from_version=1,
    )
    return apply_change(initial_state(card), change)


def test_parameters_operations_change_only_the_grid() -> None:
    state = _apply(
        [
            {
                "op": "add_axis",
                "instance": "stop_level",
                "parameter": "lookback",
                "values": [10, 20],
            },
            {"op": "remove_axis", "instance": "take_profit", "parameter": "reward_risk"},
        ],
        "PARAMETERS",
    )
    assert state.strategy_version == 1
    assert [(a.instance, a.parameter) for a in state.axes] == [
        ("slow_ema", "period"),
        ("stop_level", "lookback"),
    ]


def test_strategy_code_operations_change_the_declaration() -> None:
    state = _apply(
        [
            {
                "op": "rewire_input",
                "instance": "entry_trigger",
                "input": "level",
                "sources": ["market:GBPUSD/1h/bid:HIGH"],
            },
            {"op": "remove_component", "instance": "fast_ema"},
        ],
        "STRATEGY_CODE",
    )
    assert state.strategy_version == 2
    names = [item["instance_id"] for item in state.strategy["components"]]
    assert "fast_ema" not in names


@pytest.mark.parametrize(
    ("operations", "kind"),
    [
        ([{"op": "remove_axis", "instance": "x", "parameter": "y"}], "PARAMETERS"),
        (
            [{"op": "add_axis", "instance": "slow_ema", "parameter": "period", "values": [1, 2]}],
            "PARAMETERS",
        ),
        (
            [
                {
                    "op": "set_parameter",
                    "instance": "slow_ema",
                    "parameter": "period",
                    "value": {"type": "INT", "value": 70},
                }
            ],
            "STRATEGY_CODE",
        ),
        ([{"op": "remove_component", "instance": "slow_ema"}], "STRATEGY_CODE"),
        ([{"op": "set_role", "role": "trigger", "source": None}], "STRATEGY_CODE"),
    ],
)
def test_operations_that_cannot_apply(operations: list[dict[str, Any]], kind: str) -> None:
    with pytest.raises(ChangeRejected) as caught:
        _apply(operations, kind)
    assert caught.value.reason == CHANGE_OUT_OF_RULES


def test_a_change_with_a_grid_outside_four_to_six_is_out_of_rules() -> None:
    """適用の後の (5) の部品と試行 4〜6 の検査は、生成（前の版の実行記録を読む）の前に当たる。"""
    change = dump_document(
        _proposal(
            operations=[
                {
                    "op": "set_axis_values",
                    "instance": "slow_ema",
                    "parameter": "period",
                    "values": [60, 80, 100, 120],
                }
            ]
        )
    )
    result = check_change(
        DirView(REPO_ROOT), card=card_bytes(card_data()), change=change, from_version=1
    )
    assert result.reason == CHANGE_OUT_OF_RULES
    assert result.prereg is None


def test_a_non_change_decision_passes_without_generation() -> None:
    finish = dump_document(
        {
            "schema_version": 1,
            "card": CARD_ID,
            "from_version": 2,
            "decision": "FINISH",
            "reason": "変えるところが無い",
            "memo_sha256": "cd" * 32,
        }
    )
    result = check_change(
        DirView(REPO_ROOT),
        card=card_bytes(card_data()),
        change=finish,
        from_version=2,
        previous_changes={},
    )
    assert result.passed and result.prereg is None


def test_a_non_finite_value_in_a_proposal_is_out_of_rules() -> None:
    """生成物に書けない値（`.nan`）は規則の外（ツールの失敗にしない。Codex 3 巡目の指摘）。"""
    raw = dump_document(_proposal())
    assert b"[60, 80]" in raw
    with pytest.raises(ChangeRejected) as caught:
        parse_change(
            raw.replace(b"[60, 80]", b"[60, .nan]"), card_id=CARD_ID, expected_from_version=1
        )
    assert caught.value.reason == CHANGE_OUT_OF_RULES


def test_adding_a_component_with_an_impossible_key_is_out_of_rules() -> None:
    """変更の提案で足す部品の名前・版が鍵として成り立たなくても例外にしない。"""
    change = dump_document(
        _proposal(
            change_kind="STRATEGY_CODE",
            operations=[
                {
                    "op": "add_component",
                    "component": {
                        "instance_id": "extra",
                        "component": "unknown component",
                        "component_version": 0,
                        "triggers": [
                            {"name": "h1", "when": "bar_close", "series": "GBPUSD/1h/bid"}
                        ],
                    },
                }
            ],
        )
    )
    result = check_change(
        DirView(REPO_ROOT), card=card_bytes(card_data()), change=change, from_version=1
    )
    assert result.reason == CHANGE_OUT_OF_RULES


# --- 足りない部品の文（D49 §5.5 の 3、決定 D49-P9、D49 実装 PR 2 の選択 2） ----------------------


def _needs(missing: object, *, reason_id: str = "NEEDS_COMPONENT") -> dict[str, Any]:
    return {
        "schema_version": 1,
        "card": CARD_ID,
        "from_version": 1,
        "decision": "AMBIGUOUS",
        "reason_id": reason_id,
        "missing_component": missing,
        "memo_sha256": "cd" * 32,
    }


def _accepted(data: dict[str, Any]) -> str | None:
    change = parse_change(dump_document(data), card_id=CARD_ID, expected_from_version=1)
    return accepted_missing_component(change)


def test_the_missing_component_is_accepted_with_spaces_folded() -> None:
    assert _accepted(_needs("  時刻で取引を\n許す   条件 ")) == "時刻で取引を 許す 条件"
    assert MISSING_COMPONENT_KEY == "missing_component" and NEEDS_COMPONENT == "NEEDS_COMPONENT"


@pytest.mark.parametrize(
    "missing",
    [
        "朝 9 時の後だけ",  # 数字
        "朝 ９ 時の後だけ",  # 全角の数字
        "   ",  # 空
        "長" * (MISSING_COMPONENT_LIMIT + 1),  # 長すぎる
        "鳴る\x07条件",  # 制御文字
        ["並び"],  # 文字列でない
        None,
        {"入れ子": "文"},
        {"入れ子": ["並び"]},
        7,
        1.5,
        True,
    ],
)
def test_a_bad_missing_component_is_dropped_but_the_change_still_reads(missing: object) -> None:
    """文の検査に落ちても提案は規則の外にならない（文だけを捨て、今と同じ止まりにする）。"""
    assert _accepted(_needs(missing)) is None


def test_the_missing_component_is_taken_only_for_needs_component() -> None:
    assert _accepted(_needs("時刻で取引を許す条件", reason_id="RULE_NOT_COVERED")) is None
    assert _accepted(_needs("長" * MISSING_COMPONENT_LIMIT)) == "長" * MISSING_COMPONENT_LIMIT


@pytest.mark.parametrize("missing", ["時刻で取引を許す条件", ["並び"], {"入れ子": 1}, 7, False])
def test_the_missing_component_is_not_a_field_of_change_or_finish(missing: object) -> None:
    """`CHANGE` に書くと、どんな型の値でも落ちずに書式に無い項目として規則の外になる。"""
    assert _reason(_proposal(missing_component=missing)) == CHANGE_OUT_OF_RULES
