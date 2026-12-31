"""段の一覧の書式と検査（D45 §4.1〜§4.3・§19。実装 B-1）のテスト。

- 書式の版 4 の読み方と、形の誤り（カードごと落とす）。新しく足すカードにはまだ版 3 を求める。
- 段の操作を当てた戦略と、段ごとの検査（作れない段があってもカードは合格のまま）。
- 事前登録の注記の要約値と、CI の作り直しの照合。
- 固定済みのカードの段の別のファイルと、読み戻し。

カードは人工で、押し目の戦略（D36）の部品の組み合わせを別の通貨に当てた形。値は書式を示すための値で、
成績も snapshot も読まない。
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.app.composition import ExecutionLocked
from odyssey_fx.app.config import ConfigError
from odyssey_fx.app.config.loader import load_yaml_mapping
from odyssey_fx.app.config.strategy_file import load_strategy_file
from odyssey_fx.app.stage_run import StageRequest
from odyssey_fx.app.stage_table import StageTablesWritten
from odyssey_fx.evaluation.adapters.stage_table import StagesNotSettled
from odyssey_fx.evaluation.domain.stage_comparison import (
    REGISTERED_DIFFERS,
    StageCaution,
    StageListing,
)
from odyssey_fx.evaluation.domain.stage_run import (
    CARD_RERUN,
    StageRefusal,
    StageRefusalReason,
    StageRow,
)
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.declarations.datatypes import CONDITION_STATE_V1
from odyssey_fx.strategy.declarations.digest import strategy_digest
from tests.fixtures.git_origin import git, isolate_git
from tests.fixtures.hypothesis_cards import REPO_ROOT, card_bytes, card_data, with_rationale
from tests.fixtures.runner_ci import ledgers, make_input
from tests.fixtures.synthetic.market import TIMEFRAME_DEFS
from tools.cards import readback
from tools.ops.hypothesis_cards import card as card_module
from tools.ops.hypothesis_cards import cli, screening
from tools.ops.hypothesis_cards import run_stage as run_stage_module
from tools.ops.hypothesis_cards import stage_table as stage_table_module
from tools.ops.hypothesis_cards import stages as stages_module
from tools.ops.hypothesis_cards.card import CardFormatError, parse_card
from tools.ops.hypothesis_cards.frozen import thaw
from tools.ops.hypothesis_cards.generate import PreregChecks, generate, prereg_note
from tools.ops.hypothesis_cards.repo import DictView, DirView, OverlayView, ToolFailure
from tools.ops.hypothesis_cards.screening import screen_card
from tools.ops.hypothesis_cards.stage_format import parse_stages
from tools.ops.hypothesis_cards.stage_table import added_conditions, stage_listing
from tools.ops.hypothesis_cards.stages import (
    CONFIRMATION_NOTE,
    STAGE_BUILD_REJECTED,
    STAGE_COMPONENT_UNCONNECTED,
    STAGE_COMPONENT_UNKNOWN,
    STAGE_CONDITION_REWIRED,
    STAGE_ENTRY_WIDENED,
    STAGE_FILE_CARDS,
    STAGE_HISTORY_TOO_LONG,
    STAGE_NOT_APPLICABLE,
    STAGE_NOT_ENTRY_ONLY,
    STAGE_REASON_WORDS,
    STAGE_SAME_AS_OTHER,
    StageDraft,
    StageFileError,
    StageResult,
    draft_stages,
    parse_stage_file,
    registered_problem,
    stage_digests_path,
    stage_file_path,
)
from tools.ops.research_runner.ideas import ai_kind_cards
from tools.ops.runner_ci import regen
from tools.ops.runner_ci.cli import run_checks
from tools.ops.runner_ci.model import CheckInput, DictSnapshot, Status

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
    "research/hypotheses/",
)

VIEW = DirView(REPO_ROOT)
SOURCE = REPO_ROOT / "configs/strategies/c_h20261204_h4_dow_fib_pullback_usdjpy_v1.yaml"
BAR = [{"name": "m15", "when": "bar_close", "series": "USDCHF/15m/bid"}]


def _rewire(instance: str, name: str, *sources: str) -> dict[str, Any]:
    return {"op": "rewire_input", "instance": instance, "input": name, "sources": list(sources)}


def _remove(*instances: str) -> list[dict[str, Any]]:
    return [{"op": "remove_component", "instance": name} for name in instances]


def _set(instance: str, parameter: str, kind: str, value: object) -> dict[str, Any]:
    return {
        "op": "set_parameter",
        "instance": instance,
        "parameter": parameter,
        "value": {"type": kind, "value": value},
    }


def _always(name: str = "always", value: object = True) -> dict[str, Any]:
    return {
        "op": "add_component",
        "component": {
            "instance_id": name,
            "component": "constant_condition",
            "component_version": 1,
            "parameters": {"value": {"type": "BOOL", "value": value}},
            "triggers": copy.deepcopy(BAR),
        },
    }


def _stage(name: str, *operations: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "reason": f"{name}だけの戦略と比べる", "operations": list(operations)}


#: 設計書の例の 3 段（D45 §4.1 の表）。
BREAKOUT_ONLY = _stage(
    "高値の突破",
    _always(),
    _rewire("market_state", "long_allowed", "output:always.condition"),
    *_remove("long_ok", "band_upper", "band_lower"),
)
TREND = _stage(
    "トレンドの判定まで",
    _rewire("market_state", "long_allowed", "output:h4_trend.condition"),
    *_remove("long_ok", "band_upper", "band_lower"),
)
WAVE = _stage(
    "押しの波まで",
    _rewire("long_ok", "conditions", "output:h4_trend.condition", "output:h1_wave.valid"),
    *_remove("band_upper", "band_lower"),
)
STAGES = [BREAKOUT_ONLY, TREND, WAVE]


def _pullback(stages: object = None, *, mouth: str = "ai", **fields: Any) -> dict[str, Any]:
    text = SOURCE.read_text(encoding="utf-8").replace("USDJPY", "USDCHF")
    strategy = load_yaml_mapping(SOURCE, text=text)
    data = with_rationale(card_data(symbol="USDCHF", mouth=mouth, title="stages"))
    data["schema_version"] = 4
    data["strategy"] = {
        key: value
        for key, value in strategy.items()
        if key not in ("schema_version", "strategy_id", "version")
    }
    data["grid"]["axes"] = [
        {"instance": "initial_stop_level", "parameter": "multiplier", "values": [1.0, 1.5]},
        {"instance": "trail_level", "parameter": "multiplier", "values": [1.0, 2.0]},
    ]
    data["stages"] = copy.deepcopy(STAGES if stages is None else stages)
    data.update(fields)
    return data


def _without_stages(data: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {key: value for key, value in data.items() if key != "stages"} | fields


def _results(data: dict[str, Any]) -> tuple[StageResult, ...]:
    result = screen_card(VIEW, card_bytes(data))
    assert result.passed, (result.reason, result.problems)
    assert result.stages is not None
    return result.stages


def _reasons(*stages: dict[str, Any]) -> list[str | None]:
    return [stage.reason for stage in _results(_pullback(list(stages)))]


def _problems(data: dict[str, Any], **options: Any) -> tuple[str, ...]:
    try:
        parse_card(card_bytes(data), **options)
    except CardFormatError as exc:
        return exc.problems
    return ()


# --- 書式の版 4 ----------------------------------------------------------------------------


@pytest.mark.parametrize("mouth", ["human", "ai"])
def test_a_version_4_card_is_read_but_not_accepted_as_a_new_card(mouth: str) -> None:
    data = _pullback(mouth=mouth)
    card = parse_card(card_bytes(data))
    assert card.stages is not None
    assert [stage.name for stage in card.stages] == [stage["name"] for stage in STAGES]
    assert any("新しく足すカードは版 3" in item for item in _problems(data, new_card=True))


def test_a_card_writes_either_the_stages_or_the_reason_for_none() -> None:
    reason = "減らせる条件が無い単純な規則だから"
    none = _without_stages(_pullback(), no_stages_reason=reason)
    assert parse_card(card_bytes(none)).no_stages_reason == reason
    assert screen_card(VIEW, card_bytes(none)).stages is None
    assert any("どちらか 1 つ" in item for item in _problems(_without_stages(none, stages=STAGES)))
    del none["no_stages_reason"]
    assert any("どちらか 1 つ" in item for item in _problems(none))
    digits = _without_stages(_pullback(), no_stages_reason="条件が 1 つ")
    assert any("数字がある" in item for item in _problems(digits))


def test_older_versions_may_not_carry_the_stage_fields() -> None:
    assert any("書式の版 4 の項目" in item for item in _problems(_pullback(schema_version=3)))


@pytest.mark.parametrize(
    ("stages", "expected"),
    [
        ([], "段の並びでない"),
        ([_stage(name, *TREND["operations"]) for name in "いろはに"], "段の並びでない"),
        ([TREND, {**WAVE, "name": f" {TREND['name']} "}], "名前が重なる"),
        ([{**TREND, "name": "上位 ２ 条件"}], "数字がある"),
        ([{**TREND, "reason": "条件が Ⅱ つ"}], "数字がある"),
        ([{**TREND, "extra": "x"}], "`name`・`reason`・`operations` でない"),
        ([_stage("段")], "1 つ以上の並びでない"),
        ([_stage("段", {"op": "set_role", "role": "market_state", "source": None})], "段に書ける"),
        ([_stage("段", {"op": "add_axis", "instance": "a", "parameter": "b"})], "段に書ける"),
        ([_stage("段", {"op": "remove_component"})], "空でない文字列でない"),
        ([_stage("段", {"op": "rewire_input", "instance": "a", "input": "b"})], "値が無い"),
        ([_stage("段", _rewire("a", "b"))], "1 つ以上の並びでない"),
        ([_stage("段", {**_set("a", "b", "INT", 1), "value": 1})], "の形でない"),
        ([_stage("段", _always(value=False))], "「いつも成り立つ」"),
        ([_stage("段", _always(value=1))], "「いつも成り立つ」"),
        ([_stage("段", _always("x"), _always("y"))], "1 段に 1 つまで"),
        ([_stage("段", _always("x"), _set("x", "value", "BOOL", False))], "値は変えられない"),
    ],
)
def test_format_errors_reject_the_whole_card(stages: object, expected: str) -> None:
    problems = _problems(_pullback(stages))
    assert any(expected in item for item in problems), problems


def test_only_the_constant_condition_may_be_added() -> None:
    other = _always()
    other["component"]["component"] = "ema"
    assert any("足せる部品は" in item for item in _problems(_pullback([_stage("段", other)])))
    wired = _always()
    wired["component"]["inputs"] = {"conditions": ["output:h4_trend.condition"]}
    assert any("入力を持たない" in item for item in _problems(_pullback([_stage("段", wired)])))


# --- 段の戦略と検査 --------------------------------------------------------------------------


def test_the_three_stages_of_the_design_example_are_built() -> None:
    stages = _results(_pullback())
    assert [stage.reason for stage in stages] == [None, None, None], stages
    assert len({stage.digest for stage in stages}) == 3
    ids = [stage.strategy_id for stage in stages]
    assert ids == [f"c_a20261120_stages_usdchf_stage{number}" for number in range(3)]
    # 波が有効・トレンドの条件を外した段は、損切り・決済がその部品をまだ読む（注意の印）。
    assert [stage.stale_sources for stage in stages] == [("h1_wave", "h4_trend"), ("h1_wave",), ()]
    assert all(stage.dropped_axes == () for stage in stages)
    first = stages[0].strategy
    assert first is not None
    left = {item["instance_id"] for item in first["components"]}
    assert not left & {"long_ok", "band_upper", "band_lower"}
    assert {"h1_wave", "h4_trend", "no_short", "always"} <= left


def test_the_digest_follows_the_content_and_not_the_free_text() -> None:
    before = [stage.digest for stage in _results(_pullback())]
    renamed = copy.deepcopy(STAGES)
    renamed[0] |= {"name": "別の名前", "reason": "別の理由の文"}
    assert [stage.digest for stage in _results(_pullback(renamed))] == before
    changed = _pullback()
    changed["grid"]["axes"][0]["values"] = [2.0, 3.0]
    for item in changed["strategy"]["components"]:
        if item["instance_id"] == "initial_stop_level":
            item["parameters"]["multiplier"]["value"] = 2.0
    after = [stage.digest for stage in _results(changed)]
    assert not set(before) & set(after)


def test_a_failed_stage_is_dropped_alone_and_the_card_still_passes() -> None:
    broken = _stage("外し忘れ", TREND["operations"][0])
    assert _reasons(BREAKOUT_ONLY, broken, WAVE) == [None, STAGE_COMPONENT_UNCONNECTED, None]


def test_operations_that_cannot_be_applied() -> None:
    unknown = _stage("知らない部品", *_remove("nothing"))
    axis = _stage("軸の値", _set("trail_level", "multiplier", "FLOAT", 3.0))
    reused = _stage("名前の使い回し", *_remove("band_upper"), _always("band_upper"))
    assert _reasons(unknown, axis, reused) == [STAGE_NOT_APPLICABLE] * 3
    foreign = copy.deepcopy(BREAKOUT_ONLY)
    foreign["operations"][0]["component"]["triggers"][0]["series"] = "EURUSD/15m/bid"
    assert _reasons(foreign) == [STAGE_NOT_APPLICABLE]


def test_the_entry_order_stop_and_exit_must_stay_the_same() -> None:
    trigger = _stage("入口の値", *WAVE["operations"], _set("m15_swing", "strength", "INT", 3))
    stop = _stage("損切りの元", *WAVE["operations"], _set("h1_atr", "period", "INT", 20))
    leave = _stage(
        "決済のつなぎ", *WAVE["operations"], _rewire("exit", "hold", "output:h4_trend.condition")
    )
    assert _reasons(trigger, stop, leave) == [STAGE_NOT_ENTRY_ONLY] * 3


def test_a_direction_the_card_forbids_may_not_be_opened() -> None:
    rewired = _stage(
        "売りも許す",
        *BREAKOUT_ONLY["operations"],
        _rewire("market_state", "short_allowed", "output:always.condition"),
        *_remove("no_short"),
    )
    flipped = _stage("売りの値", *TREND["operations"], _set("no_short", "value", "BOOL", True))
    borrowed = _stage(
        "買いの条件を売りへ",
        *WAVE["operations"],
        _rewire("market_state", "short_allowed", "output:h4_trend.condition"),
        *_remove("no_short"),
    )
    assert _reasons(rewired, flipped, borrowed) == [STAGE_ENTRY_WIDENED] * 3


def test_a_condition_the_card_does_not_use_for_the_entry_may_not_be_added() -> None:
    """決済だけが読む出力（押し安値を割っていないか）を買いの条件につなぐ段は、条件が増えている。"""
    other = _stage(
        "別の出力",
        _rewire("market_state", "long_allowed", "output:h4_trend.key_level_intact"),
        *_remove("long_ok", "band_upper", "band_lower"),
    )
    assert _reasons(other) == [STAGE_ENTRY_WIDENED]


def test_a_direction_forbidden_through_a_combined_condition_stays_forbidden() -> None:
    data = _pullback([])
    data["strategy"]["components"].append(
        {
            "instance_id": "short_ok",
            "component": "all_conditions",
            "component_version": 1,
            "inputs": {"conditions": ["output:no_short.condition", "output:h1_wave.valid"]},
            "triggers": copy.deepcopy(BAR),
        }
    )
    for item in data["strategy"]["components"]:
        if item["instance_id"] == "market_state":
            item["inputs"]["short_allowed"] = ["output:short_ok.condition"]
    kept = _stage(
        "売りは許さないまま",
        *WAVE["operations"],
        _rewire("market_state", "short_allowed", "output:no_short.condition"),
        *_remove("short_ok"),
    )
    opened = _stage(
        "売りを許す",
        *TREND["operations"],
        _rewire("market_state", "short_allowed", "output:h1_wave.valid"),
        *_remove("short_ok", "no_short"),
    )
    data["stages"] = [kept, opened]
    assert [stage.reason for stage in _results(data)] == [None, STAGE_ENTRY_WIDENED]


def _drafts(data: dict[str, Any], *stages: dict[str, Any]) -> tuple[StageDraft, ...]:
    """コンパイルの前の検査だけを当てる（カードの戦略の形だけを変えて確かめる）。"""
    listed = parse_stages(list(stages))
    return draft_stages(data["strategy"], (), listed, experiment_id="c_x")


def _condition(name: str, component: str, *sources: str) -> dict[str, Any]:
    return {
        "instance_id": name,
        "component": component,
        "component_version": 1,
        "inputs": {
            "conditions" if component in ("all_conditions", "any_condition") else "condition": list(
                sources
            )
        },
        "triggers": copy.deepcopy(BAR),
    }


def test_the_validity_conditions_may_not_grow() -> None:
    data = _pullback()
    used = ("output:h4_trend.condition", "output:h1_wave.valid")
    data["strategy"]["components"].append(_condition("gate", "all_conditions", *used))
    data["strategy"]["opportunity_validity"]["bindings"] = [{"source": "gate.condition"}]
    fewer = _stage("減らす", _rewire("gate", "conditions", *used[:1]))
    always = _stage("固定", _always(), _rewire("gate", "conditions", "output:always.condition"))
    grown = _stage(
        "増やす", _rewire("gate", "conditions", *used, "output:h4_trend.key_level_intact")
    )
    drafts = _drafts(data, fewer, always, grown)
    assert [draft.reason for draft in drafts] == [None, None, STAGE_ENTRY_WIDENED]
    assert drafts[2].problems[0].startswith("取引機会を有効に保つ条件")


def test_a_stage_is_dropped_when_the_direction_component_cannot_be_read() -> None:
    data = _pullback()
    for item in data["strategy"]["components"]:
        if item["instance_id"] == "market_state":
            item["component"] = "some_other_permission"
    (draft,) = _drafts(data, WAVE)
    assert draft.reason == STAGE_ENTRY_WIDENED
    assert "向きを確かめられない" in draft.problems[0]


def test_a_condition_that_stays_may_not_read_something_else() -> None:
    """カードがすでに読んでいる物どうしの入れ替えは、条件を減らさずに変える（決定 B1-18）。"""
    line = _stage("線の入れ替え", _rewire("band_upper", "right", "output:h1_wave.deep_level"))
    price = _stage(
        "減らしたうえで入れ替え",
        _rewire(
            "long_ok", "conditions", "output:h4_trend.condition", "output:band_upper.condition"
        ),
        _rewire("band_upper", "left", "output:h1_wave.deep_level"),
        *_remove("band_lower"),
    )
    results = _results(_pullback([line, price]))
    assert [stage.reason for stage in results] == [STAGE_CONDITION_REWIRED] * 2
    assert results[0].problems == ("使用箇所 band_upper の入力 right のつなぎがカードと違う",)


def test_rewiring_where_conditions_are_combined_or_received_passes() -> None:
    fewer = _stage(
        "帯の上だけ",
        _rewire("long_ok", "conditions", "output:h1_wave.valid", "output:band_upper.condition"),
        *_remove("band_lower"),
    )
    # 値の変更は見つけない（決定 B1-18 の選択肢の説明のとおり）。
    value = _stage("値の変更", _set("band_upper", "operator", "STR", "LT"))
    assert _reasons(BREAKOUT_ONLY, fewer, value) == [None, None, None]


def test_rewiring_a_condition_where_any_one_is_enough_passes() -> None:
    data = _pullback([])
    either = _condition(
        "either",
        "any_condition",
        "output:h1_wave.valid",
        "output:band_upper.condition",
        "output:band_lower.condition",
    )
    data["strategy"]["components"].append(either)
    for item in data["strategy"]["components"]:
        if item["instance_id"] == "long_ok":
            item["inputs"]["conditions"] = ["output:h4_trend.condition", "output:either.condition"]
    data["stages"] = [
        _stage(
            "帯の下を外す",
            _rewire("either", "conditions", "output:h1_wave.valid", "output:band_upper.condition"),
            *_remove("band_lower"),
        )
    ]
    assert [stage.reason for stage in _results(data)] == [None]


def _with_confirmation(*stages: dict[str, Any], read: bool = True) -> dict[str, Any]:
    """注文の前の確認を待つカード（今ある宣言と同じ形: 注文も損切りも確認の結果を読む）。

    `read=False` は、注文も損切りも確認の結果を読まない形（今ある宣言には無いが、組み立ては通る）。

    確認の条件は、トレンド・波・確認だけが読む価格の比較（`confirm_band`）の 3 つがそろうこと。
    """
    data = _pullback(list(stages))
    strategy = data["strategy"]
    strategy["entry_policy"] = {
        "kind": "AWAIT_CONFIRMATION",
        "deadline": {"kind": "BARS", "bars": 4},
        "on_deadline": "EXPIRE",
    }
    band = next(
        copy.deepcopy(item)
        for item in strategy["components"]
        if item["instance_id"] == "band_lower"
    )
    confirm = _condition("confirm", "condition_filter", "output:gate.condition")
    confirm["inputs"]["opportunity"] = ["runtime:OPPORTUNITY"]
    confirm["parameters"] = {"include_start_bar": {"type": "BOOL", "value": True}}
    gate = _condition("gate", "all_conditions", *CONFIRMED)
    strategy["components"] += [band | {"instance_id": "confirm_band"}, gate, confirm]
    strategy["roles"]["execution_filter"] = "confirm.confirmation"
    for item in strategy["components"]:
        if read and item["instance_id"] in ("entry_order", "initial_stop"):
            item["component_version"] = 2
            del item["inputs"]["opportunity"]
            if item["instance_id"] == "entry_order":
                item["inputs"]["opportunity"] = ["runtime:OPPORTUNITY"]
            item["inputs"]["confirmation"] = ["output:confirm.confirmation"]
            item["triggers"] = [
                {"name": "confirmed", "when": "input_event", "input_name": "confirmation"}
            ]
    return data


CONFIRMED = (
    "output:h4_trend.condition",
    "output:h1_wave.valid",
    "output:confirm_band.condition",
)


@pytest.mark.parametrize("read", [True, False], ids=["read-by-orders", "not-read"])
def test_reducing_the_conditions_of_the_order_filter_passes_with_a_mark(read: bool) -> None:
    """確認が読む条件のつなぎは「同じか」の検査から除く（5 回目の答え。決定 B1-19）。"""
    fewer = _stage(
        "確認の帯なし", _rewire("gate", "conditions", *CONFIRMED[:2]), *_remove("confirm_band")
    )
    one = _stage(
        "確認はトレンドだけ",
        _rewire("confirm", "condition", CONFIRMED[0]),
        *_remove("gate", "confirm_band"),
    )
    always = _stage(
        "確認なし",
        _always(),
        _rewire("confirm", "condition", "output:always.condition"),
        *_remove("gate", "confirm_band"),
    )
    results = _results(_with_confirmation(fewer, one, always, read=read))
    assert [(stage.reason, stage.confirmation_changed) for stage in results] == [(None, True)] * 3
    # 確認に触らない段・確認の無いカードの段には付かない。
    assert [
        stage.confirmation_changed for stage in _results(_with_confirmation(WAVE, read=read))
    ] == [False]
    assert [stage.confirmation_changed for stage in _results(_pullback([WAVE]))] == [False]


@pytest.mark.parametrize("read", [True, False], ids=["read-by-orders", "not-read"])
def test_the_settings_behind_the_order_filter_stay_the_same(read: bool) -> None:
    value = _stage("条件の値", _set("confirm_band", "operator", "STR", "GT"))
    reduced = _stage(
        "減らして値も変える",
        _rewire("gate", "conditions", *CONFIRMED[1:]),
        _set("confirm_band", "operator", "STR", "GT"),
    )
    own = _stage("確認の部品の値", _set("confirm", "include_start_bar", "BOOL", False))
    results = _results(_with_confirmation(value, reduced, own, read=read))
    assert [stage.reason for stage in results] == [STAGE_NOT_ENTRY_ONLY] * 3
    assert "設定の値がカードと違う" in results[0].problems[0]


def test_the_order_and_stop_stay_the_same_when_the_order_filter_is_reduced() -> None:
    reduce = _rewire("gate", "conditions", *CONFIRMED[:2])
    stop = _stage(
        "損切りの元の値も変える",
        reduce,
        *_remove("confirm_band"),
        _set("h1_atr", "period", "INT", 20),
    )
    shared = _stage(
        "損切りも読む波の値も変える",
        reduce,
        *_remove("confirm_band"),
        _set("h1_wave", "window_bars", "INT", 200),
    )
    results = _results(_with_confirmation(stop, shared))
    assert [stage.reason for stage in results] == [STAGE_NOT_ENTRY_ONLY] * 2


@pytest.mark.parametrize("read", [True, False], ids=["read-by-orders", "not-read"])
def test_the_conditions_of_the_order_filter_may_not_grow_or_be_swapped(read: bool) -> None:
    grown = _stage(
        "増やす", _rewire("gate", "conditions", *CONFIRMED, "output:h4_trend.key_level_intact")
    )
    swapped = _stage("入れ替え", _rewire("confirm_band", "left", "output:h1_wave.deep_level"))
    results = _results(_with_confirmation(grown, swapped, read=read))
    assert [stage.reason for stage in results] == [STAGE_ENTRY_WIDENED, STAGE_CONDITION_REWIRED]
    assert results[0].problems[0].startswith("注文の前の確認")


def test_the_mark_of_the_order_filter_is_recorded_and_shown(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fewer = _stage(
        "確認の帯なし", _rewire("gate", "conditions", *CONFIRMED[:2]), *_remove("confirm_band")
    )
    results = _results(_with_confirmation(fewer, WAVE))
    marks = [item["confirmation_changed"] for item in stages_module.stages_record(results)["items"]]
    assert marks == [True, False]
    cli._print_stages(results)
    assert capsys.readouterr().out.count(CONFIRMATION_NOTE) == 1
    assert CONFIRMATION_NOTE in readback._stage_check_words(results[0])
    assert CONFIRMATION_NOTE not in readback._stage_check_words(results[1])


def test_rewiring_a_condition_transition_drops_the_stage() -> None:
    data = _pullback([])
    turned = _condition("turned", "condition_transition", "output:h1_wave.valid")
    turned["parameters"] = {"edge": {"type": "STR", "value": "RISING"}}
    data["strategy"]["components"].append(turned)
    for item in data["strategy"]["components"]:
        if item["instance_id"] == "long_ok":
            item["inputs"]["conditions"].append("output:turned.condition")
    data["stages"] = [
        _stage("切り替わりの元", _rewire("turned", "condition", "output:h4_trend.condition"))
    ]
    (stage,) = _results(data)
    assert stage.reason == STAGE_CONDITION_REWIRED
    assert stage.problems == ("使用箇所 turned の入力 condition のつなぎがカードと違う",)


def test_the_inputs_that_may_be_rewired_are_checked_against_the_catalog() -> None:
    """条件を受け取る部品がカタログに増えたら、つなぎ替えてよい所に入れるかをここで決める。"""
    found: dict[str, set[str]] = {}
    for registration in INITIAL_CATALOG.registrations.values():
        contract = registration.contract
        for name, spec in contract.inputs.items():
            if spec.data_type == CONDITION_STATE_V1:
                found.setdefault(contract.component_id, set()).add(name)
    receiving = {component: tuple(sorted(names)) for component, names in found.items()}
    # 条件を別の条件に変える部品と、決済の部品は入れない。
    assert receiving.pop("condition_transition") == ("condition",)
    assert receiving.pop("trailing_stop_with_exit") == ("hold",)
    allowed = {name: tuple(sorted(keys)) for name, keys in stages_module._REWIRABLE.items()}
    assert receiving == allowed


def test_a_component_outside_the_catalog_drops_the_stage() -> None:
    """操作で足せる部品は 1 つだけなので、段の書き方からは起きない。検査の段だけを直に当てる。"""
    result = screen_card(VIEW, card_bytes(_pullback([WAVE])))
    assert result.verification is not None and result.verification.loaded is not None
    (draft,) = _drafts(_pullback(), WAVE)
    assert draft.strategy is not None
    components = [dict(item) for item in draft.strategy["components"]]
    components[0]["component_version"] = 99
    unknown = dataclasses.replace(draft, strategy={**draft.strategy, "components": components})
    built = screening._stage_result(unknown, result.verification.loaded)
    assert (built.reason, built.digest) == (STAGE_COMPONENT_UNKNOWN, None)


def test_a_stage_equal_to_the_card_or_an_earlier_stage() -> None:
    same_as_card = _stage("カードと同じ", _set("h4_trend", "window_bars", "INT", 180))
    renamed = copy.deepcopy(BREAKOUT_ONLY)
    renamed["name"] = "突破の言い換え"
    renamed["operations"][0]["component"]["instance_id"] = "other"
    renamed["operations"][1]["sources"] = ["output:other.condition"]
    # 値を同じに書いた操作だけの段は、軸でない部品の値も含めてカードと同じ戦略になる。
    assert _reasons(same_as_card, BREAKOUT_ONLY, renamed) == [
        STAGE_SAME_AS_OTHER,
        None,
        STAGE_SAME_AS_OTHER,
    ]


def test_history_and_compile_failures_drop_the_stage() -> None:
    long = _stage(
        "一つの条件をまとめる",
        _rewire("long_ok", "conditions", "output:h4_trend.condition"),
        *_remove("band_upper", "band_lower"),
    )
    # 「すべて成り立つ」は入力が 2 つ以上要る（D45 §4.1 の訂正）。
    assert _reasons(long) == [STAGE_BUILD_REJECTED]


def _with_ema_condition() -> dict[str, Any]:
    """入る条件だけが読む部品（格子の軸を持つ EMA）を足したカード。"""
    data = _pullback([])
    parameters = {
        "period": {"type": "INT", "value": 20},
        "window_bars": {"type": "INT", "value": 400},
    }
    data["strategy"]["components"] += [
        {
            "instance_id": "entry_ema",
            "component": "ema",
            "component_version": 1,
            "inputs": {"prices": ["market:USDCHF/1h/bid:CLOSE"]},
            "parameters": parameters,
            "triggers": [{"name": "h1", "when": "bar_close", "series": "USDCHF/1h/bid"}],
        },
        {
            "instance_id": "above_ema",
            "component": "price_compare",
            "component_version": 1,
            "inputs": {
                "left": ["output:m15_swing.last_high"],
                "right": ["output:entry_ema.value"],
            },
            "parameters": {"operator": {"type": "STR", "value": "GE"}},
            "triggers": copy.deepcopy(BAR),
        },
    ]
    for item in data["strategy"]["components"]:
        if item["instance_id"] == "long_ok":
            item["inputs"]["conditions"].append("output:above_ema.condition")
    data["grid"]["axes"] = [{"instance": "entry_ema", "parameter": "period", "values": [20, 40]}]
    return data


def test_a_stage_may_remove_a_component_that_carries_a_grid_axis() -> None:
    data = _with_ema_condition()
    data["stages"] = [
        _stage(
            "平均線なし",
            _rewire(
                "long_ok",
                "conditions",
                *(f"output:{name}" for name in ("h4_trend.condition", "h1_wave.valid")),
            ),
            *_remove("band_upper", "band_lower", "above_ema", "entry_ema"),
        ),
        _stage(
            "長すぎる窓",
            _set("entry_ema", "window_bars", "INT", 1441),
        ),
    ]
    one_axis = copy.deepcopy(data)
    data["grid"]["axes"].append(
        {"instance": "trail_level", "parameter": "multiplier", "values": [1.0, 2.0]}
    )
    removed, long = _results(data)
    assert removed.reason is None
    assert removed.dropped_axes == (("entry_ema", "period"),)
    assert [axis.instance for axis in removed.axes] == ["trail_level"]
    assert long.reason == STAGE_HISTORY_TOO_LONG
    # 軸が 1 本も残らない段も作れる（割当は値なしの 1 つ）。
    one_axis["grid"]["axes"][0]["values"] = [20, 30, 40, 50]
    alone = _results(one_axis)[0]
    assert (alone.reason, alone.axes) == (None, ())
    assert alone.digest is not None


# --- 生成物・注記・CI -------------------------------------------------------------------------


def _body(raw: bytes) -> bytes:
    return raw.split(b"\n", 1)[1]


def test_the_stages_are_not_copied_into_the_generated_files() -> None:
    with_stages = generate(VIEW, card=card_bytes(_pullback()), version=1)
    plain = generate(
        VIEW, card=card_bytes(_without_stages(_pullback(), schema_version=3)), version=1
    )
    assert {path: _body(raw) for path, raw in with_stages.files.items()} == {
        path: _body(raw) for path, raw in plain.files.items()
    }


CARD_ID = "a-20261120-stages"
NOTE = f"research/loops/{CARD_ID}/prereg_v1.yaml"


def _prereg_pr(tmp_path: Path, data: dict[str, Any], *, note_edit: Any = None) -> CheckInput:
    raw = card_bytes(data)
    queue = f"research/hypotheses/queue/{CARD_ID}.yaml"
    base = dict(ledgers(tmp_path))
    base |= {path: (REPO_ROOT / path).read_bytes() for path in VIEW.list("configs/")}
    before = base | {queue: raw}
    result = screen_card(DictView(before), raw, path=queue)
    assert result.prereg is not None, (result.reason, result.problems)
    note = prereg_note(result.prereg, PreregChecks(4, 0, 1, 1))
    if note_edit is not None:
        note = note_edit(note)
    head = base | {
        f"research/hypotheses/taken/{CARD_ID}.yaml": raw,
        **result.prereg.files,
        NOTE: note,
    }
    return make_input(
        before,
        head,
        branch=f"runner/prereg-{CARD_ID}-v1",
        title=f"[runner] 事前登録 {CARD_ID} v1",
        kind="事前登録",
        card_line=CARD_ID,
        experiment=result.prereg.experiment_id,
        auto_merge=True,
    )


def _failed(given: CheckInput) -> dict[int, tuple[str, ...]]:
    results = run_checks(given, regen.REGENERATOR)
    # 検査 8 は、ほかの検査の不合格に続いて落ちる。
    return {
        check.number: check.messages
        for check in results
        if check.status is Status.FAIL and check.number != 8
    }


def test_the_note_keeps_the_digests_and_the_ci_rebuilds_them(tmp_path: Path) -> None:
    given = _prereg_pr(tmp_path, _pullback([BREAKOUT_ONLY, _stage("外し忘れ", *_remove("h1_atr"))]))
    raw = given.head.read(NOTE)
    assert raw is not None
    written = load_yaml_mapping(Path("note.yaml"), text=raw.decode("utf-8"))["stages"]
    assert written["digest_kind"] == "strategy_digest"
    first, second = written["items"]
    assert first["reason"] is None and len(first["digest"]) == 64
    assert first["stale_sources"] == ["h1_wave", "h4_trend"]
    assert (second["reason"], second["digest"]) == (STAGE_NOT_ENTRY_ONLY, None)
    assert _failed(given) == {}

    digest = first["digest"].encode()
    swapped = _prereg_pr(tmp_path, _pullback(), note_edit=lambda n: n.replace(digest, b"0" * 64))
    failed = _failed(swapped)
    assert set(failed) == {4}
    assert any("段の要約値・検査の結果と違う" in message for message in failed[4])


def test_a_note_without_the_stages_of_the_card_fails(tmp_path: Path) -> None:
    cut = _prereg_pr(tmp_path, _pullback(), note_edit=lambda n: n[: n.index(b"stages:")])
    assert set(_failed(cut)) == {4}
    none = _without_stages(_pullback(), no_stages_reason="減らせる条件が無い")
    assert _failed(_prereg_pr(tmp_path, none)) == {}


def test_a_new_version_4_card_is_still_rejected_by_the_ci(tmp_path: Path) -> None:
    base = dict(ledgers(tmp_path))
    data = _pullback(mouth="human")
    path = f"research/hypotheses/queue/{data['id']}.yaml"
    given = make_input(base, base | {path: card_bytes(data)}, branch="feat/card")
    failed = _failed(given)
    assert set(failed) == {5}
    assert any("書式の版 3" in message for message in failed[5])


def test_a_queued_card_may_not_become_version_4_and_other_edits_are_judged_as_before(
    tmp_path: Path,
) -> None:
    path = f"research/hypotheses/queue/{_pullback(mouth='human')['id']}.yaml"
    third = _without_stages(_pullback(mouth="human"), schema_version=3)
    second = {k: v for k, v in third.items() if k not in ("rationale", "idea_kind")}
    second["schema_version"] = 2
    first = {k: v for k, v in second.items() if k != "request"} | {"schema_version": 1}
    ledger = dict(ledgers(tmp_path))

    def failed(before: dict[str, Any], after: dict[str, Any]) -> dict[int, tuple[str, ...]]:
        base = ledger | {path: card_bytes(before)}
        return _failed(make_input(base, base | {path: card_bytes(after)}, branch="feat/card"))

    for data in (first, second, third):
        # 版を変えない書き換えは、この PR の前と同じに通る。
        assert failed(data, data | {"prediction": "横ばいで取引が減る"}) == {}
        rewritten = failed(data, _pullback(mouth="human"))
        assert set(rewritten) == {5}
        assert any("仮説カードキューに置けない" in message for message in rewritten[5])


#: この PR の前のツール（main db91fe59）が、同じ入力から書いた注記の全文。
NOTE_BEFORE = """\
schema_version: 1
card: "h-20261120-dual-ema"
version: 1
experiment_id: "c_h20261120_dual_ema_gbpusd"
card_sha256: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
change_sha256: null
generator_digest: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
generated:
  - path: "configs/experiments/c_h20261120_dual_ema_gbpusd.yaml"
    sha256: "0c3071418e6356e614898c84ed064ca95e88551bc0811b534bdf1952ecdae534"
  - path: "configs/strategies/c_h20261120_dual_ema_gbpusd_v1.yaml"
    sha256: "0c3071418e6356e614898c84ed064ca95e88551bc0811b534bdf1952ecdae534"
checks:
  load: "PASS"
  compile: "PASS"
  prepare: "PASS"
  trial_count: 4
  rejected_count: 0
  seconds: 1
  max_rss_bytes: 1
"""


def test_the_note_of_a_version_3_card_is_unchanged() -> None:
    raw = card_bytes(with_rationale(card_data()))
    result = screen_card(VIEW, raw)
    assert result.prereg is not None
    fixed = dataclasses.replace(
        result.prereg,
        card_sha256="a" * 64,
        generator_digest="b" * 64,
        files=dict.fromkeys(result.prereg.files, b"fixed\n"),
    )
    assert prereg_note(fixed, PreregChecks(4, 0, 1, 1)).decode("utf-8") == NOTE_BEFORE


def test_version_4_ai_cards_are_counted_by_kind() -> None:
    path = f"research/hypotheses/queue/{CARD_ID}.yaml"
    (counted,) = ai_kind_cards(DictView({path: card_bytes(_pullback())}))
    assert (counted.card_id, counted.idea_kind) == (CARD_ID, "TREND_FOLLOWING")


# --- check の表示 ---------------------------------------------------------------------------


def test_check_shows_the_stages_and_keeps_the_card_passing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """新しいカードに版 4 を求めるようになった後の `check`（切り替えは B-4 の後の PR）。"""
    monkeypatch.setattr(card_module, "LATEST_SCHEMA_VERSION", 4)
    data = _pullback([BREAKOUT_ONLY, _stage("外し忘れ", TREND["operations"][0])])
    path = f"research/hypotheses/queue/{CARD_ID}.yaml"
    view = OverlayView(VIEW, {path: card_bytes(data)})
    monkeypatch.setattr(cli, "DirView", lambda root: view)
    target = tmp_path / path
    target.parent.mkdir(parents=True)
    target.write_bytes(card_bytes(data))
    assert cli.main(["--repo", str(tmp_path), "check", path]) == 0
    out = capsys.readouterr().out
    assert out.startswith("合格\n")
    assert "段 0「高値の突破」: 作れる（要約値 " in out
    assert "注意: 損切りか決済の元の値が古いことがあります（h1_wave・h4_trend）" in out
    assert f"段 1「外し忘れ」: 作れない — {STAGE_REASON_WORDS[STAGE_COMPONENT_UNCONNECTED]}" in out


# --- 固定済みのカードの別のファイル ------------------------------------------------------------


FROZEN_ID = STAGE_FILE_CARDS[0]
STAGE_PATH = stage_file_path(FROZEN_ID)


def _frozen_card() -> bytes:
    data = _without_stages(
        _pullback(mouth="human"),
        schema_version=3,
        id=FROZEN_ID,
        created_at="2026-12-04T00:00:00Z",
        title="h4-dow-fib-pullback",
    )
    return card_bytes(data)


def _stage_file(raw: bytes, **fields: Any) -> bytes:
    data = {
        "schema_version": 1,
        "card": FROZEN_ID,
        "card_sha256": hashlib.sha256(raw).hexdigest(),
        "stages": copy.deepcopy(STAGES),
    }
    return card_bytes(data | fields)


def test_the_stages_of_the_frozen_card_come_from_the_separate_file() -> None:
    raw = _frozen_card()
    listed = parse_stage_file(_stage_file(raw), path=STAGE_PATH)
    results = screening.frozen_card_stages(VIEW, raw, listed)
    assert [stage.reason for stage in results] == [None, None, None]
    with pytest.raises(ToolFailure):
        screening.frozen_card_stages(VIEW, raw + b"# x\n", listed)


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"card": "h-20261204-other"}, "別のファイルに書けるカードでない"),
        ({"card_sha256": "0"}, "SHA-256"),
        ({"stages": []}, "段の並びでない"),
        ({"schema_version": 2}, "`schema_version`"),
        ({"extra": 1}, "4 項目でない"),
    ],
)
def test_a_malformed_stage_file(fields: dict[str, Any], expected: str) -> None:
    with pytest.raises(StageFileError) as caught:
        parse_stage_file(_stage_file(_frozen_card(), **fields))
    assert any(expected in item for item in caught.value.problems)


def test_the_ci_guards_the_stage_file(tmp_path: Path) -> None:
    raw = _frozen_card()
    base = dict(ledgers(tmp_path)) | {f"research/hypotheses/done/{FROZEN_ID}.yaml": raw}

    def failed(start: dict[str, bytes], head: dict[str, bytes]) -> dict[int, tuple[str, ...]]:
        return _failed(make_input(start, head, branch="feat/stages"))

    placed = base | {STAGE_PATH: _stage_file(raw)}
    assert failed(base, placed) == {}
    # main に入った後は、変えても消しても落とす。
    assert set(failed(placed, base | {STAGE_PATH: _stage_file(raw, stages=[WAVE])})) == {3}
    assert set(failed(placed, base)) == {3}
    assert set(failed(base, base | {STAGE_PATH: _stage_file(raw + b"\n")})) == {5}
    digits = [{**WAVE, "name": "段 2"}]
    assert set(failed(base, base | {STAGE_PATH: _stage_file(raw, stages=digits)})) == {5, 6}
    other = STAGE_PATH.replace("pullback", "pullback-2")
    assert set(failed(base, base | {other: _stage_file(raw)})) == {5}


def test_a_routine_pr_may_not_add_a_stage_file(tmp_path: Path) -> None:
    raw = _frozen_card()
    given = _prereg_pr(tmp_path, _pullback())
    assert isinstance(given.head, DictSnapshot) and isinstance(given.base, DictSnapshot)
    frozen = {f"research/hypotheses/done/{FROZEN_ID}.yaml": raw}
    head = {**given.head.files, **frozen, STAGE_PATH: _stage_file(raw)}
    assert given.pull_request is not None
    routine = make_input(
        {**given.base.files, **frozen},
        head,
        branch=given.pull_request.branch,
        title=given.pull_request.title,
        kind="事前登録",
        card_line=CARD_ID,
        experiment="c_a20261120_stages_usdchf",
    )
    failed = _failed(routine)
    assert set(failed) == {3}
    assert any(STAGE_PATH in message and "許された" in message for message in failed[3])


def test_check_stages_on_the_real_frozen_card(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """本物の固定済みの押し目のカード（書式の版 2 と自分の格子）に、設計書の例の 3 段を当てる。

    カードのファイルだけを読む（結末の記録・成績は読まない）。
    """
    found = [
        VIEW.read(f"research/hypotheses/{place}/{FROZEN_ID}.yaml") for place in ("taken", "done")
    ]
    raw = next(item for item in found if item is not None)
    assert parse_card(raw).schema_version == 2
    stages = copy.deepcopy(STAGES)
    stages[0]["operations"][0]["component"]["triggers"][0]["series"] = "USDJPY/15m/bid"
    target = tmp_path / STAGE_PATH
    target.parent.mkdir(parents=True)
    target.write_bytes(_stage_file(raw, stages=stages))
    monkeypatch.setattr(cli, "DirView", lambda root: VIEW)
    assert cli.main(["--repo", str(tmp_path), "check-stages", STAGE_PATH]) == 0
    out = capsys.readouterr().out
    assert out.count("作れる（要約値 ") == 3
    assert "（h1_wave・h4_trend）" in out


def test_check_stages_shows_the_result(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    raw = _frozen_card()
    target = tmp_path / STAGE_PATH
    target.parent.mkdir(parents=True)
    target.write_bytes(_stage_file(raw))
    view = OverlayView(DictView(_configs()), {f"research/hypotheses/done/{FROZEN_ID}.yaml": raw})
    monkeypatch.setattr(cli, "DirView", lambda root: view)
    assert cli.main(["--repo", str(tmp_path), "check-stages", STAGE_PATH]) == 0
    assert capsys.readouterr().out.count("作れる（要約値 ") == 3
    target.write_bytes(_stage_file(raw, stages=[]))
    assert cli.main(["--repo", str(tmp_path), "check-stages", STAGE_PATH]) == 1
    target.write_bytes(_stage_file(raw + b"\n"))
    assert cli.main(["--repo", str(tmp_path), "check-stages", STAGE_PATH]) == 2


# --- 段の要約値の記録と、段の戦略の書き出し（D45 §20.2） ----------------------------------------


DIGESTS_PATH = stage_digests_path(FROZEN_ID)


def _frozen_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """固定済みのカード（人工）と段の一覧だけを置いたリポジトリのルートディレクトリ。"""
    raw = _frozen_card()
    root = tmp_path / "repo"
    for path, body in {
        **_configs(),
        f"research/hypotheses/done/{FROZEN_ID}.yaml": raw,
        STAGE_PATH: _stage_file(raw),
    }.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
    monkeypatch.chdir(tmp_path)
    return root


def _write_stage(root: Path, card: str, number: int, out: str = "stage.yaml") -> int:
    return cli.main(
        ["--repo", str(root), "write-stage", card, "--stage", str(number), "--out", out]
    )


def test_the_digests_of_the_frozen_card_are_recorded_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    root = _frozen_tree(tmp_path, monkeypatch)
    assert cli.main(["--repo", str(root), "record-stages", FROZEN_ID]) == 0
    assert capsys.readouterr().out.count("作れる（要約値 ") == 3
    body = (root / DIGESTS_PATH).read_bytes()
    written = load_yaml_mapping(Path("d.yaml"), text=body.decode("utf-8"))
    raw, listed = _frozen_card(), (root / STAGE_PATH).read_bytes()
    assert written["card_sha256"] == hashlib.sha256(raw).hexdigest()
    assert written["stages_sha256"] == hashlib.sha256(listed).hexdigest()
    # ほかのカードの事前登録の注記の項目 `stages` と同じ形。
    results = screening.frozen_card_stages(VIEW, raw, parse_stage_file(listed))
    assert written["stages"] == stages_module.stages_record(results)
    # 名前と理由の文は写さない。
    assert TREND["name"] not in body.decode("utf-8")
    assert cli.main(["--repo", str(root), "record-stages", FROZEN_ID]) == 2
    assert (root / DIGESTS_PATH).read_bytes() == body


def test_a_stage_is_written_only_when_it_matches_the_record(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    root = _frozen_tree(tmp_path, monkeypatch)
    out = tmp_path / "stage.yaml"
    assert _write_stage(root, FROZEN_ID, 1) == 2  # 記録がまだ無い
    assert cli.main(["--repo", str(root), "record-stages", FROZEN_ID]) == 0
    assert _write_stage(root, FROZEN_ID, 3) == 2  # 段は 0 から 2
    assert not out.exists()

    assert _write_stage(root, FROZEN_ID, 1) == 0
    definition = load_strategy_file(out, INITIAL_CATALOG, TIMEFRAME_DEFS)
    recorded = load_yaml_mapping(root / DIGESTS_PATH)["stages"]["items"][1]
    assert strategy_digest(definition).hex == recorded["digest"]
    body = out.read_bytes()
    assert _write_stage(root, FROZEN_ID, 1) == 2  # 上書きしない
    assert out.read_bytes() == body

    edited = (root / DIGESTS_PATH).read_text(encoding="utf-8")
    (root / DIGESTS_PATH).write_text(edited.replace(recorded["digest"], "0" * 64), encoding="utf-8")
    capsys.readouterr()
    assert _write_stage(root, FROZEN_ID, 1, "other.yaml") == 1
    assert "事前登録と違う（digest）" in capsys.readouterr().out
    assert _write_stage(root, FROZEN_ID, 2, "other.yaml") == 0  # 違う段だけが落ちる


def test_a_card_with_its_own_stages_is_matched_with_its_note(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    given = _prereg_pr(tmp_path, _pullback([BREAKOUT_ONLY, _stage("外し忘れ", *_remove("h1_atr"))]))
    root = tmp_path / "repo"
    for path in given.head.list("configs/") + given.head.list("research/"):
        body = given.head.read(path)
        assert body is not None
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
    monkeypatch.chdir(tmp_path)
    # 事前登録の後の木（同じ識別子の実験が既にある）でも作り直せる。
    assert _write_stage(root, CARD_ID, 0) == 0
    capsys.readouterr()
    assert _write_stage(root, CARD_ID, 1, "other.yaml") == 1
    assert STAGE_REASON_WORDS[STAGE_NOT_ENTRY_ONLY] in capsys.readouterr().out
    assert not (tmp_path / "other.yaml").exists()


def _run_stage(root: Path, card: str, *which: str) -> int:
    """切り替えの手順を踏んだ印つきの実行。"""
    places = ["--snapshots", "snapshots", "--out", "out", "--ledger-switched"]
    return cli.main(["--repo", str(root), "run-stage", card, *which, *places])


def _commit(root: Path) -> None:
    git(root, "init", "--quiet")
    git(root, "symbolic-ref", "HEAD", "refs/heads/main")
    git(root, "config", "user.name", "test")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "config", "commit.gpgsign", "false")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "main")
    _publish(root)


def _publish(root: Path) -> None:
    """いまのコミットを、手元の `origin/main` にする。"""
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")


def test_a_stage_is_run_only_with_the_record_in_main(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """段の要約値は、作業中のフォルダではなく main に入った記録と比べる（D45 §20.1 の仮決定 g）。"""
    asked: list[StageRequest] = []
    marks: list[bool] = []

    def fake(request: StageRequest, **given: Any) -> StageRefusal:
        marks.append(given["ledger_switched"])
        asked.append(request)
        return StageRefusal(StageRefusalReason.CARD_RERUN_MISSING, "人工の理由")

    monkeypatch.setattr(run_stage_module, "run_stage", fake)
    isolate_git(monkeypatch, tmp_path)
    root = _frozen_tree(tmp_path, monkeypatch)
    assert _run_stage(root, FROZEN_ID, "--stage", "1") == 2  # main が無い
    _commit(root)
    assert cli.main(["--repo", str(root), "record-stages", FROZEN_ID]) == 0
    assert _run_stage(root, FROZEN_ID, "--stage", "1") == 2  # 記録がまだ main に無い
    assert "段の要約値の記録が無い" in capsys.readouterr().err
    assert asked == []

    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "digests")
    # 手元の main に入っていても、`origin/main` に無い記録とは比べない（ほかの参照も渡せない）。
    assert _run_stage(root, FROZEN_ID, "--stage", "1") == 2
    with pytest.raises(SystemExit):
        _run_stage(root, FROZEN_ID, "--stage", "1", "--main-ref", "main")
    assert asked == []
    _publish(root)
    # 作業中のフォルダの記録だけを書き換えても、比べる相手は変わらない。
    (root / DIGESTS_PATH).write_text("broken", encoding="utf-8")
    assert _run_stage(root, FROZEN_ID, "--stage", "1") == 1
    assert "段 1: 出せない — 人工の理由（CARD_RERUN_MISSING）" in capsys.readouterr().out
    assert _run_stage(root, FROZEN_ID, "--card-rerun") == 1
    # 印を付けなければ、付いていないことがそのまま届く（`run_stage` が何も書かずに断る）。
    bare = ["--card-rerun", "--snapshots", "s", "--out", "o"]
    assert cli.main(["--repo", str(root), "run-stage", FROZEN_ID, *bare]) == 1
    assert marks == [True, True, False]
    stage, rerun, _ = asked
    assert (stage.row, rerun.row) == (StageRow(1), CARD_RERUN)
    assert stage.compare_with_rerun and rerun.compare_with_rerun
    assert stage.strategy_text is not None and rerun.strategy_text is None
    definition = load_strategy_file(
        Path("s.yaml"), INITIAL_CATALOG, TIMEFRAME_DEFS, text=stage.strategy_text
    )
    assert strategy_digest(definition).hex == stage.strategy_digest


def test_only_the_frozen_card_is_run_again(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    isolate_git(monkeypatch, tmp_path)
    root = _frozen_tree(tmp_path, monkeypatch)
    raw = card_bytes(_pullback())
    (root / f"research/hypotheses/done/{CARD_ID}.yaml").write_bytes(raw)
    _commit(root)
    assert _run_stage(root, CARD_ID, "--card-rerun") == 2
    assert "固定済みの押し目の戦略だけ" in capsys.readouterr().err


def test_a_record_without_the_stage_or_with_another_kind_does_not_match() -> None:
    (stage,) = _results(_pullback([WAVE]))
    record = stages_module.stages_record([stage])
    assert registered_problem(stage, record) is None
    # 注意の印は比べない（段の戦略は変わらない）。
    marked = copy.deepcopy(record)
    marked["items"][0]["stale_sources"] = ["h1_wave"]
    assert registered_problem(stage, marked) is None
    for broken in (None, {}, record | {"digest_kind": "x"}, record | {"items": []}):
        assert registered_problem(stage, broken) is not None
    twice = record | {"items": record["items"] * 2}
    assert registered_problem(stage, twice) is not None


def test_the_ci_guards_the_digests_of_the_frozen_card(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = _frozen_tree(tmp_path, monkeypatch)
    assert cli.main(["--repo", str(root), "record-stages", FROZEN_ID]) == 0
    body = (root / DIGESTS_PATH).read_bytes()
    raw = _frozen_card()
    card = {f"research/hypotheses/done/{FROZEN_ID}.yaml": raw}
    base = dict(ledgers(tmp_path)) | _configs() | card
    listed = base | {STAGE_PATH: _stage_file(raw)}
    placed = listed | {DIGESTS_PATH: body}

    def failed(start: dict[str, bytes], head: dict[str, bytes]) -> set[int]:
        return set(_failed(make_input(start, head, branch="feat/stages")))

    # 段の一覧と同じ PR でも、後の PR でも足せる。
    assert failed(base, placed) == set()
    assert failed(listed, placed) == set()
    digest = load_yaml_mapping(Path("d.yaml"), text=body.decode("utf-8"))["stages"]["items"][0]
    wrong = body.replace(digest["digest"].encode(), b"0" * 64)
    assert failed(listed, listed | {DIGESTS_PATH: wrong}) == {4}
    assert failed(base, base | {DIGESTS_PATH: body}) == {4, 5}  # 段の一覧が無い
    other = base | {STAGE_PATH: _stage_file(raw, stages=[WAVE])}
    assert failed(other, other | {DIGESTS_PATH: body}) == {4, 5}
    # main に入った後は、変えても消しても落とす。
    assert 3 in failed(placed, listed | {DIGESTS_PATH: wrong})
    assert failed(placed, listed) == {3}


def _configs() -> dict[str, bytes]:
    return {path: (REPO_ROOT / path).read_bytes() for path in VIEW.list("configs/")}


# --- 読み戻し -------------------------------------------------------------------------------


def test_the_readback_shows_the_stages() -> None:
    page = readback.build(card_bytes(_pullback())).html
    assert "<section id='stages'>" in page
    assert "「完全条件一致」（long_ok）を外す" in page
    assert "いつも成り立つ条件（always）を足す" in page
    assert TREND["reason"] in page
    plain = _without_stages(_pullback(), schema_version=3)
    assert "id='stages'" not in readback.build(card_bytes(plain)).html
    none = _without_stages(_pullback(), no_stages_reason="減らせる条件が無い")
    assert "段は無い。理由: 減らせる条件が無い" in readback.build(card_bytes(none)).html


def test_the_readback_reads_the_separate_file_of_the_frozen_card(tmp_path: Path) -> None:
    raw = _frozen_card()
    target = tmp_path / STAGE_PATH
    target.parent.mkdir(parents=True)
    assert readback.load_stage_file(tmp_path, FROZEN_ID) is None
    target.write_bytes(_stage_file(raw))
    stage_file = readback.load_stage_file(tmp_path, FROZEN_ID)
    assert TREND["name"] in readback.build(raw, stage_file=stage_file).html
    other = readback.build(raw, stage_file=_stage_file(raw + b"\n")).html
    assert readback.STAGE_FILE_UNREADABLE in other


# --- 段の比較の表を作る命令（D45 §21）------------------------------------------------------------


def _write_table(root: Path, card: str, *extra: str) -> int:
    return cli.main(["--repo", str(root), "write-stage-table", card, "--out", "out", *extra])


def _registered_tree(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """段の要約値の記録が `origin/main` に入った、固定済みのカードの作業場。"""
    isolate_git(monkeypatch, tmp_path)
    root = _frozen_tree(tmp_path, monkeypatch)
    assert cli.main(["--repo", str(root), "record-stages", FROZEN_ID]) == 0
    _commit(root)
    return root


def test_the_table_lists_the_stages_with_the_conditions_each_row_adds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    asked: list[tuple[str, StageListing, tuple[tuple[str, str], ...]]] = []

    def fake(name: str, listing: StageListing, declared: Any, **given: Any) -> Any:
        asked.append((name, listing, declared))
        return StageTablesWritten((given["artifacts_root"] / "table.json",), None)

    monkeypatch.setattr(stage_table_module, "write_stage_tables", fake)
    root = _registered_tree(monkeypatch, tmp_path)
    assert _write_table(root, FROZEN_ID, "--unavailable", "1=STOPPED_MIDWAY") == 0
    assert "out/table.json" in capsys.readouterr().out
    ((name, listing, declared),) = asked
    assert name == parse_card(_frozen_card()).experiment_id
    assert (listing.card_id, listing.rerun) == (FROZEN_ID, True)
    assert declared == (("1", "STOPPED_MIDWAY"),)
    assert [item.name for item in listing.stages] == [stage["name"] for stage in STAGES]
    assert all(item.strategy_digest and item.not_buildable is None for item in listing.stages)
    first, trend, wave = (item.added for item in listing.stages)
    assert first == ("なし（入る条件を全部外した段）",)
    assert [text.split("（")[-1] for text in trend] == ["h4_trend）"]
    assert [text.split("（")[-1] for text in wave] == ["h1_wave）"]
    assert [text.split("（")[-1] for text in listing.card_added] == ["band_lower）", "band_upper）"]
    assert all(text.startswith("買い: ") for text in (*trend, *wave, *listing.card_added))
    assert StageCaution.STALE_SOURCES in listing.stages[0].cautions


def test_a_condition_that_leaves_and_a_row_without_a_stage_before_it_are_said() -> None:
    trend, wave = _results(_pullback([TREND, WAVE]))
    assert trend.strategy is not None and wave.strategy is not None
    before, after = thaw(wave.strategy), thaw(trend.strategy)
    (left,) = added_conditions(before, after)
    assert left.startswith("外した条件 — 買い: ") and left.endswith("（h1_wave）")
    assert added_conditions(None, after) == ("1 つ前の段が作れないので、足した条件を並べない",)
    assert added_conditions(before, None) == ("作れない段なので、足した条件を並べない",)
    assert added_conditions(after, after)[0].startswith("条件の数は同じ")


def test_a_stage_that_differs_from_the_record_is_not_buildable_in_the_table() -> None:
    results = _results(_pullback([TREND, WAVE]))
    record = stages_module.stages_record(results)
    record["items"][0]["digest"] = "0" * 64
    listing = stage_listing("a-card", _pullback()["strategy"], results, record)
    assert [item.not_buildable for item in listing.stages] == [REGISTERED_DIFFERS, None]
    assert listing.stages[1].added == ("1 つ前の段が作れないので、足した条件を並べない",)


def test_the_table_keeps_the_marks_of_the_record() -> None:
    """印の付け方を後で直しても、表には事前登録の記録の印が入る（D45 §21.2 の 29）。"""
    card = _pullback([WAVE, TREND])
    results = _results(card)
    record = stages_module.stages_record(results)
    for item, stale, changed in zip(record["items"], ([], ["h1_wave"]), (True, False), strict=True):
        item["stale_sources"], item["confirmation_changed"] = stale, changed
    listing = stage_listing("a-card", card["strategy"], results, record)
    assert [item.not_buildable for item in listing.stages] == [None, None]
    assert [item.cautions for item in listing.stages] == [
        (StageCaution.CONFIRMATION_CHANGED,),
        (StageCaution.STALE_SOURCES,),
    ]
    # 「事前登録と違う」とした段は、記録を使えないので、作り直した印のまま。
    record["items"][1]["digest"] = "0" * 64
    marked = [dataclasses.replace(each, stale_sources=()) for each in results]
    differs = stage_listing("a-card", card["strategy"], marked, record).stages[1]
    assert (differs.not_buildable, differs.cautions) == (REGISTERED_DIFFERS, ())


def test_the_table_command_tells_waiting_locked_and_wrong_input_apart(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    root = _registered_tree(monkeypatch, tmp_path)
    answers: list[Any] = [
        (StagesNotSettled("段 1 がまだ決まっていない"), 1),
        (ExecutionLocked("locked"), 3),
        (ConfigError("記録が無い"), 2),
        (StageRefusal(StageRefusalReason.CARD_PATH_NOT_FINISHED, "人工の理由"), 1),
    ]
    for answer, code in answers:

        def fake(*_: Any, answer: Any = answer, **__: Any) -> Any:
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(stage_table_module, "write_stage_tables", fake)
        assert _write_table(root, FROZEN_ID) == code
    assert "まだ作れない — 段 1 がまだ決まっていない" in capsys.readouterr().out
    assert _write_table(root, FROZEN_ID, "--unavailable", "1") == 2
    # 段を実行する命令も、ロックが取れない時だけ 3 で終わる（計算の失敗・誤りと見分ける）。
    monkeypatch.setattr(run_stage_module, "run_stage", _locked)
    assert _run_stage(root, FROZEN_ID, "--stage", "1") == 3


def _locked(*_: Any, **__: Any) -> Any:
    raise ExecutionLocked("locked")
