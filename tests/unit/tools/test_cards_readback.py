"""カードの読み戻し（D30 §4、実装 PR 5。受入テスト R1・R3〜R6）と、トレードの図が使う
「Entry の条件」「Exit の条件」の機械の文のテスト。

人工のカードを使う（`tests.fixtures.hypothesis_cards` の既定のカードと、それを書き換えた
カード）。値は書式を示すための仮の値で、成績を見て選んでいない。本物のカードは、既存の文が変わら
ないことを確かめる 1 枚だけを読む（規則だけ）。run は読まない。
"""

from __future__ import annotations

import copy
import dataclasses
import re
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ComponentRegistry, build_registry
from tests.fixtures.hypothesis_cards import (
    REPO_ROOT,
    REQUEST_TEXT,
    card_bytes,
    card_data,
    with_request,
)
from tools.cards import readback
from tools.cards.readback import build, main, rule_numbers
from tools.cards.sentences import MISSING_MARK, describe_strategy, entry_exit_conditions
from tools.cards.wiring import wiring_svg
from tools.ops.hypothesis_cards.card import parse_card
from tools.ops.hypothesis_cards.queue import outcome_bytes, outcome_path

# 存在の確認だけなので守りのフックは拾わない。手で申告する（D52 第4.4節）。
pytestmark = pytest.mark.repo_inputs("research/hypotheses/")

FAST = "「1 時間足の終値（GBPUSD bid） の指数移動平均（期間 20 本、直近 60 本から計算）」"
SLOW = "「1 時間足の終値（GBPUSD bid） の指数移動平均（期間 50 本、直近 300 本から計算）」"


def _strategy(data: dict[str, Any] | None = None) -> Any:
    return parse_card(card_bytes(data or card_data())).strategy


def _confirmed_card() -> dict[str, Any]:
    """市場状態・入る前の確認・確認の待ち方・有効の束縛を持つ人工のカード（版 2 の部品）。"""
    data = card_data()
    h1, d1 = "GBPUSD/1h/bid", "GBPUSD/1d_ny17/bid"
    on_h1 = [{"name": "h1", "when": "bar_close", "series": h1}]
    on_d1 = [{"name": "d1", "when": "bar_close", "series": d1}]
    components = data["strategy"]["components"]
    components[0]["triggers"] = copy.deepcopy(on_h1)
    components.extend(
        [
            {
                "instance_id": "daily_up",
                "component": "price_compare",
                "component_version": 2,
                "inputs": {"left": [f"market:{d1}:CLOSE"], "right": [f"market:{d1}:OPEN"]},
                "parameters": {"operator": {"type": "STR", "value": "GT"}},
                "triggers": copy.deepcopy(on_d1),
            },
            {
                "instance_id": "no_short",
                "component": "constant_condition",
                "component_version": 1,
                "parameters": {"value": {"type": "BOOL", "value": False}},
                "triggers": copy.deepcopy(on_d1),
            },
            {
                "instance_id": "market_state",
                "component": "permission_from_condition",
                "component_version": 2,
                "inputs": {
                    "long_allowed": ["output:daily_up.condition"],
                    "short_allowed": ["output:no_short.condition"],
                },
                "triggers": copy.deepcopy(on_d1),
            },
            {
                "instance_id": "entry_filter",
                "component": "condition_filter",
                "component_version": 1,
                "inputs": {
                    "condition": ["output:daily_up.condition"],
                    "opportunity": ["runtime:OPPORTUNITY"],
                },
                "parameters": {"include_start_bar": {"type": "BOOL", "value": False}},
                "triggers": copy.deepcopy(on_h1),
            },
        ]
    )
    by_id = {item["instance_id"]: item for item in components}
    by_id["entry_order"].update(
        component_version=2,
        inputs={
            "confirmation": ["output:entry_filter.confirmation"],
            "opportunity": ["runtime:OPPORTUNITY"],
        },
        triggers=[{"name": "conf", "when": "input_event", "input_name": "confirmation"}],
    )
    strategy = data["strategy"]
    strategy["entry_policy"] = {
        "kind": "AWAIT_CONFIRMATION",
        "deadline": {"kind": "BARS", "bars": 4},
        "on_deadline": "EXPIRE",
    }
    strategy["opportunity_validity"] = {
        "bindings": [
            {
                "source": "daily_up.condition",
                "mode": "REQUIRE_UNTIL_ORDER_REQUEST",
                "on_missing": {"kind": "SKIP_EVALUATION"},
            }
        ]
    }
    strategy["roles"].update(
        market_state="market_state.permission", execution_filter="entry_filter.confirmation"
    )
    return data


def _without_description(component: str, version: int) -> ComponentRegistry:
    registrations = []
    for key, registration in INITIAL_CATALOG.registrations.items():
        if (key.component_id, key.version) == (component, version):
            contract = dataclasses.replace(registration.contract, description=None)
            registration = dataclasses.replace(registration, contract=contract)
        registrations.append(registration)
    return build_registry(registrations)


# --- Entry の条件・Exit の条件（トレードの図が使う。テスト R7 の材料） ---------------------------


def test_entry_and_exit_conditions_are_built_from_the_component_descriptions() -> None:
    texts = entry_exit_conditions(_strategy())
    assert texts.problems == ()
    entry = {line.key: line for line in texts.entry}
    assert [line.key for line in texts.entry] == ["trigger", "entry_policy", "order"]
    assert entry["trigger"].label == "入る合図（取引機会）"
    assert entry["trigger"].text == (
        f"{FAST} が {SLOW} を LONG（価格が水準より上になったら買い） に抜けたとき"
    )
    assert entry["entry_policy"].text == "合図が出たら、確認を待たずに注文へ進む"
    assert entry["order"].text == "【入る合図】 が届いたら、その通貨と向きで成行の注文を出す"
    assert [(line.key, line.text) for line in texts.exit] == [
        (
            "protection",
            "【入る合図】 が届いた時点の 「1 時間足の安値（GBPUSD bid） の直近 20 本（今の足を"
            "除く）の最大または最小（MIN（最小））」 を、損切りの価格にする",
        ),
        (
            "exit",
            "保有中のポジション の約定の価格から、損切りまでの幅の 1.5 倍だけ有利な側に利確の"
            "価格を置く",
        ),
    ]


def test_grid_axes_list_every_value_of_the_parameter() -> None:
    card = parse_card(card_bytes(card_data()))
    axes = {(axis.instance, axis.parameter): axis.values for axis in card.axes}
    texts = entry_exit_conditions(card.strategy, axes=axes)
    assert "期間 50 / 100（探索する値） 本" in texts.entry[0].text
    assert "幅の 1.5 / 3.0（探索する値） 倍" in texts.exit[1].text


def test_the_same_strategy_gives_the_same_sentences() -> None:
    assert entry_exit_conditions(_strategy()) == entry_exit_conditions(_strategy())


def test_confirmation_market_state_and_validity_are_entry_conditions() -> None:
    texts = entry_exit_conditions(_strategy(_confirmed_card()))
    assert texts.problems == ()
    keys = [line.key for line in texts.entry]
    assert keys == [
        "market_state",
        "trigger",
        "execution_filter",
        "entry_policy",
        "validity",
        "order",
    ]
    entry = {line.key: line.text for line in texts.entry}
    daily = (
        "「日足の終値（GBPUSD bid） と 日足の始値（GBPUSD bid） を比べて "
        "GT（左が右より大きい） が成り立つ」"
    )
    assert entry["market_state"] == (
        f"{daily} なら買いを、「いつも false（いつも成り立たない） のまま変わらない条件」 "
        "なら売りを許す"
    )
    assert entry["execution_filter"] == f"{daily} が成り立てば、確認が取れたとする"
    assert entry["entry_policy"] == (
        "合図の後、合図の足の次の確認の足を 1 本目と数えて 4 本目に達する前に確認が取れれば"
        "注文へ進み、4 本目に達したら（その足で確認が成り立っても）取引機会を失効させる"
    )
    assert entry["validity"] == (
        f"{daily} を確認のたびと注文を出す直前に読み直し、成り立っていなければ取引機会を終わらせる"
    )
    assert entry["order"] == (
        "【入る前の確認】 で確認が取れたら、【入る合図】 の通貨と向きで成行の注文を出す"
    )


def _trend_validity_card(*outputs: str) -> dict[str, Any]:
    """取引機会を有効に保つ条件が、ダウ理論のトレンド（出力が 3 つ）を見る人工のカード。"""
    data = _confirmed_card()
    h1 = "GBPUSD/1h/bid"
    data["strategy"]["components"].append(
        {
            "instance_id": "trend",
            "component": "dow_trend",
            "component_version": 1,
            "inputs": {
                "highs": [f"market:{h1}:HIGH"],
                "lows": [f"market:{h1}:LOW"],
                "closes": [f"market:{h1}:CLOSE"],
            },
            "parameters": {
                "strength": {"type": "INT", "value": 3},
                "window_bars": {"type": "INT", "value": 180},
                "direction": {"type": "STR", "value": "UP"},
            },
            "triggers": [{"name": "h1", "when": "bar_close", "series": h1}],
        }
    )
    validity = data["strategy"]["opportunity_validity"]
    (binding,) = validity["bindings"]
    validity["bindings"] = [{**binding, "source": f"trend.{output}"} for output in outputs]
    return data


def test_a_validity_condition_names_the_output_it_watches() -> None:
    """出力が 2 つ以上ある部品は、どの出力を見るかを入力と同じ形で書く（D30 §4.2）。

    書かないと、「上昇が成り立つか」を見る条件と「押し安値を割っていないか」を見る条件が、同じ文に
    読める。
    """
    text = describe_strategy(_strategy(_trend_validity_card("condition", "key_level_intact")))
    assert text.problems == ()
    (component,) = [part.text for part in text.unreached if part.instance == "trend"]
    rest = "を確認のたびと注文を出す直前に読み直し、成り立っていなければ取引機会を終わらせる"
    up, intact = [line.text for line in text.conditions.entry if line.key == "validity"]
    assert up.startswith(f"「{component}」のうち「UP では上昇が成り立つか: ")
    assert up.endswith(f"」 {rest}")
    assert intact == (
        f"「{component}」のうち「守っている押し安値（DOWN では戻り高値）を終値で割って"
        f"（上抜けて）いないか」 {rest}"
    )


def test_the_validity_sentence_of_the_existing_card_is_unchanged() -> None:
    """この条件を持つ既存のカードは 1 枚で、見る部品の出力は 1 つ。文は 1 文字も変わらない。"""
    path = REPO_ROOT / "research/hypotheses/done/h-20261117-daily-up-dip-turn.yaml"
    text = describe_strategy(parse_card(path.read_bytes()).strategy)
    assert [line.text for line in text.conditions.entry if line.key == "validity"] == [
        "「日足の終値（USDJPY bid） と 「日足の終値（USDJPY bid） の指数移動平均（期間 20 本、"
        "直近 60 本から計算）」 を比べて GT（左が右より大きい） が成り立つ」 "
        "を確認のたびと注文を出す直前に読み直し、成り立っていなければ取引機会を終わらせる"
    ]


def test_the_deadline_bar_or_time_is_not_a_confirmation_chance() -> None:
    """期限の足・時刻では確認しない（D05 §7.7。期限の到達を確認より先に判定する。Codex）。"""
    data = _confirmed_card()
    data["strategy"]["entry_policy"]["deadline"] = {"kind": "DURATION", "duration": "PT1H"}
    line = entry_exit_conditions(_strategy(data)).entry
    text = {item.key: item.text for item in line}["entry_policy"]
    assert text == (
        "合図の後、合図から PT1H が経つ前に確認が取れれば注文へ進み、"
        "PT1H が経ったら（その時点で確認が成り立っても）取引機会を失効させる"
    )
    assert "以内" not in text


def test_superseding_excludes_opportunities_with_an_order_in_flight() -> None:
    """置き換えは発注の途中でない取引機会だけが対象（D05 §7.4 の手順 3a）。"""
    data = card_data()
    data["strategy"]["opportunity_concurrency"]["on_new_trigger"] = "SUPERSEDE_EXISTING"
    lines = {line.key: line.text for line in describe_strategy(_strategy(data)).waiting}
    assert lines["on_new_trigger"] == (
        "上限に達しているときに新しい合図が出たら、発注の途中でない取引機会のうち最も古い 1 件を"
        "終わらせて新しい合図に置き換える。発注の途中のものしか無ければ、新しい合図は見送る"
    )


def test_a_snapshot_binding_is_not_an_entry_condition() -> None:
    """合図の時点の値の固定（SNAPSHOT_AT_OPPORTUNITY）は成り立つことを求めない（D05 §7.3）。"""
    data = _confirmed_card()
    data["strategy"]["opportunity_validity"]["bindings"][0]["mode"] = "SNAPSHOT_AT_OPPORTUNITY"
    text = describe_strategy(_strategy(data))
    assert "validity" not in [line.key for line in text.conditions.entry]
    assert "snapshot" not in [line.key for line in text.conditions.entry]
    snapshot = [line for line in text.waiting if line.key == "snapshot"]
    assert [line.label for line in snapshot] == ["合図の時点で固定する値"]
    assert snapshot[0].text.endswith(
        "の合図の時点の値を記録に固定し、以後は読み直さない（成り立つことは求めない）"
    )


# --- R5: 交差を見る部品の決まった言い換え（仮置き 12） ------------------------------------------


@pytest.mark.parametrize(("direction", "word"), [("LONG", "下"), ("SHORT", "上")])
def test_the_breakout_has_the_wired_sentence_and_one_fixed_paraphrase(
    direction: str, word: str
) -> None:
    data = card_data()
    data["strategy"]["components"][3]["parameters"]["direction"]["value"] = direction
    trigger = entry_exit_conditions(_strategy(data)).entry[0]
    assert trigger.text.startswith(f"{FAST} が {SLOW} を {direction}（")
    assert trigger.alternatives == (f"{SLOW} が {FAST} を{word}に抜けたとき",)


def test_a_direction_axis_gives_one_paraphrase_per_value_and_both_sides() -> None:
    data = card_data()
    data["grid"]["axes"][1] = {
        "instance": "entry_trigger",
        "parameter": "direction",
        "values": ["LONG", "SHORT"],
    }
    card = parse_card(card_bytes(data))
    axes = {(axis.instance, axis.parameter): axis.values for axis in card.axes}
    text = describe_strategy(card.strategy, axes=axes)
    trigger = text.conditions.entry[0]
    assert [item.rsplit("（", 1)[1] for item in trigger.alternatives] == [
        "LONG のとき）",
        "SHORT のとき）",
    ]
    assert text.side == "買いと売り（探索する値）"


# --- R3: 説明が無い部品・カタログに無い部品（仮置き 11） ---------------------------------------


def test_a_component_without_a_description_is_marked_and_not_guessed() -> None:
    catalog = _without_description("ema", 1)
    result = build(card_bytes(card_data()), catalog=catalog)
    assert result.problems == (
        "部品 fast_ema（ema 版 1）: 部品の説明が無い",
        "部品 slow_ema（ema 版 1）: 部品の説明が無い",
    )
    trigger = result.text.conditions.entry[0].text
    assert trigger.startswith(f"「{MISSING_MARK} fast_ema〕」 が 「{MISSING_MARK} slow_ema〕」")
    assert "の指数移動平均（期間" not in result.html
    assert "説明を出せない部品がある" in result.html


def test_a_component_outside_the_catalog_ends_with_exit_code_1(tmp_path: Path) -> None:
    data = card_data()
    data["strategy"]["components"][2]["component"] = "unknown_part"
    path = tmp_path / "h-20261120-dual-ema.yaml"
    path.write_bytes(card_bytes(data))
    assert main([str(path), "--runs-root", str(tmp_path)]) == 1
    page = (tmp_path / "runs/viewer/cards/h-20261120-dual-ema.html").read_text(encoding="utf-8")
    assert "部品 stop_level（unknown_part 版 1）: 部品のカタログに無い" in page
    assert f"{MISSING_MARK} stop_level〕" in page


def _trailing_exit_card() -> dict[str, Any]:
    """出口を D36 の ATR バッファと条件で手仕舞いするトレーリングストップにした人工のカード。"""
    data = card_data()
    h1 = "GBPUSD/1h/bid"
    bar = [{"name": "h1", "when": "bar_close", "series": h1}]
    components = [
        item for item in data["strategy"]["components"] if item["instance_id"] != "take_profit"
    ]
    components.extend(
        [
            {
                "instance_id": "h1_atr",
                "component": "atr",
                "component_version": 1,
                "inputs": {
                    "highs": [f"market:{h1}:HIGH"],
                    "lows": [f"market:{h1}:LOW"],
                    "closes": [f"market:{h1}:CLOSE"],
                },
                "parameters": {
                    "period": {"type": "INT", "value": 14},
                    "window_bars": {"type": "INT", "value": 56},
                },
                "triggers": copy.deepcopy(bar),
            },
            {
                "instance_id": "trail_level",
                "component": "buffered_level",
                "component_version": 1,
                "inputs": {"level": ["output:stop_level.level"], "offset": ["output:h1_atr.value"]},
                "parameters": {
                    "multiplier": {"type": "FLOAT", "value": 1.0},
                    "side": {"type": "STR", "value": "BELOW"},
                },
                "triggers": copy.deepcopy(bar),
            },
            {
                "instance_id": "still_up",
                "component": "price_compare",
                "component_version": 1,
                "inputs": {"left": ["output:fast_ema.value"], "right": ["output:slow_ema.value"]},
                "parameters": {"operator": {"type": "STR", "value": "GT"}},
                "triggers": copy.deepcopy(bar),
            },
            {
                "instance_id": "exit",
                "component": "trailing_stop_with_exit",
                "component_version": 1,
                "inputs": {
                    "position": ["runtime:POSITION"],
                    "level": ["output:trail_level.level"],
                    "hold": ["output:still_up.condition"],
                },
                "triggers": copy.deepcopy(bar),
            },
        ]
    )
    data["strategy"]["components"] = components
    data["strategy"]["roles"]["exit"] = "exit.action"
    data["grid"]["axes"] = [data["grid"]["axes"][0]]
    return data


def test_the_d36_exit_parts_read_back_without_missing_descriptions() -> None:
    """D36 §7 の 7・仮置き 17: ATR バッファと条件で手仕舞いするトレーリングストップの読み戻し。"""
    text = describe_strategy(_strategy(_trailing_exit_card()))
    assert text.problems == ()
    exit_text = " ".join(line.text for line in text.conditions.exit)
    assert MISSING_MARK not in exit_text
    assert "が成り立たなくなったら" in exit_text
    assert "BELOW（下）" in exit_text


def _indicator_card(
    component: str, parameters: dict[str, Any], price: str, level: str
) -> dict[str, Any]:
    """入る合図を、終値と D49 の速い道の指標の線のブレイクアウトにした人工のカード。"""
    data = card_data()
    h1 = "GBPUSD/1h/bid"
    components = [
        item
        for item in data["strategy"]["components"]
        if item["instance_id"] not in ("fast_ema", "slow_ema")
    ]
    components.append(
        {
            "instance_id": "indicator",
            "component": component,
            "component_version": 1,
            "inputs": {"prices": [f"market:{h1}:CLOSE"]},
            "parameters": parameters,
            "triggers": [{"name": "h1", "when": "bar_close", "series": h1}],
        }
    )
    (trigger,) = [item for item in components if item["instance_id"] == "entry_trigger"]
    trigger["inputs"] = {"price": [price], "level": [level]}
    data["strategy"]["components"] = components
    data["grid"]["axes"] = [data["grid"]["axes"][1]]
    return data


def test_the_d49_indicators_read_back_in_plain_words() -> None:
    """D49 §8.1 の 4: 単純移動平均とボリンジャーバンドの読み戻し（どの線を読むかも出る）。"""
    close = "market:GBPUSD/1h/bid:CLOSE"
    period = {"type": "INT", "value": 20}
    average = describe_strategy(
        _strategy(_indicator_card("sma", {"period": period}, close, "output:indicator.value"))
    )
    bands = describe_strategy(
        _strategy(
            _indicator_card(
                "bollinger_bands",
                {"period": period, "multiplier": {"type": "FLOAT", "value": 2.0}},
                close,
                "output:indicator.lower",
            )
        )
    )
    assert average.problems == bands.problems == ()
    assert average.conditions.entry[0].text == (
        "1 時間足の終値（GBPUSD bid） が"
        " 「1 時間足の終値（GBPUSD bid） の単純移動平均（期間 20 本）」 を"
        " LONG（価格が水準より上になったら買い） に抜けたとき"
    )
    assert bands.conditions.entry[0].text == (
        "1 時間足の終値（GBPUSD bid） が"
        " 「1 時間足の終値（GBPUSD bid） のボリンジャーバンド"
        "（期間 20 本、標準偏差の 2.0 倍）」のうち"
        "「下の線（真ん中の線から、標準偏差の倍率ぶんを引いた価格）」 を"
        " LONG（価格が水準より上になったら買い） に抜けたとき"
    )


def _rsi_filter_card() -> dict[str, Any]:
    """入る前の確認を、RSI と、値としきい値の比較で作った人工のカード。"""
    data = card_data()
    h1 = "GBPUSD/1h/bid"
    bar = [{"name": "h1", "when": "bar_close", "series": h1}]
    on_confirmation = [{"name": "conf", "when": "input_event", "input_name": "confirmation"}]
    components = data["strategy"]["components"]
    components.extend(
        [
            {
                "instance_id": "momentum",
                "component": "rsi",
                "component_version": 1,
                "inputs": {"prices": [f"market:{h1}:CLOSE"]},
                "parameters": {
                    "period": {"type": "INT", "value": 14},
                    "window_bars": {"type": "INT", "value": 140},
                },
                "triggers": copy.deepcopy(bar),
            },
            {
                "instance_id": "momentum_high",
                "component": "threshold_compare",
                "component_version": 1,
                "inputs": {"value": ["output:momentum.value"]},
                "parameters": {
                    "operator": {"type": "STR", "value": "GT"},
                    "threshold": {"type": "FLOAT", "value": 70.0},
                },
                "triggers": copy.deepcopy(bar),
            },
            {
                "instance_id": "entry_filter",
                "component": "condition_filter",
                "component_version": 1,
                "inputs": {
                    "condition": ["output:momentum_high.condition"],
                    "opportunity": ["runtime:OPPORTUNITY"],
                },
                "parameters": {"include_start_bar": {"type": "BOOL", "value": True}},
                "triggers": copy.deepcopy(bar),
            },
        ]
    )
    by_id = {item["instance_id"]: item for item in components}
    confirmation = ["output:entry_filter.confirmation"]
    by_id["entry_order"].update(
        component_version=2,
        inputs={"confirmation": confirmation, "opportunity": ["runtime:OPPORTUNITY"]},
        triggers=copy.deepcopy(on_confirmation),
    )
    by_id["initial_stop"].update(
        component_version=2,
        inputs={"confirmation": confirmation, "level": ["output:stop_level.level"]},
        triggers=copy.deepcopy(on_confirmation),
    )
    data["strategy"]["entry_policy"] = {
        "kind": "AWAIT_CONFIRMATION",
        "deadline": {"kind": "BARS", "bars": 1},
        "on_deadline": "EXPIRE",
    }
    data["strategy"]["roles"]["execution_filter"] = "entry_filter.confirmation"
    return data


def test_the_d49_rsi_condition_reads_back_in_plain_words() -> None:
    """D49 §8.1 の 4: RSI と、値としきい値の比較の読み戻し（どの役割からも辿れる）。"""
    text = describe_strategy(_strategy(_rsi_filter_card()))
    assert text.problems == ()
    assert text.unreached == ()
    entry = {line.key: line.text for line in text.conditions.entry}
    assert entry["execution_filter"] == (
        "「「1 時間足の終値（GBPUSD bid） の RSI（期間 14 本、直近 140 本から計算）」 を"
        "しきい値 70.0 と比べて GT（値がしきい値より大きい） が成り立つ」"
        " が成り立てば、確認が取れたとする"
    )


# --- R4: rule の数の対応（D30 §4.4） ---------------------------------------------------------


def test_a_rule_number_matching_two_parameters_is_marked_ambiguous() -> None:
    data = card_data()
    data["rule"] = "期間 20 の短い EMA が期間 50 の長い EMA を上抜けたら買う規則"
    rows = rule_numbers(parse_card(card_bytes(data)))
    assert rows == [
        ("20", ["fast_ema.period（戦略）", "stop_level.lookback（戦略）"], True),
        ("50", ["slow_ema.period（戦略・格子）"], False),
    ]
    page = build(card_bytes(data)).html
    assert page.count("どれを指すか文からは決まらない") == 1


# --- R6: 配線の図・原文の項目 ----------------------------------------------------------------


def test_the_wiring_has_one_box_per_component_and_one_arrow_per_input() -> None:
    strategy = _strategy(_confirmed_card())
    svg = wiring_svg(strategy)
    components = strategy["components"]
    inputs = sum(len(sources) for item in components for sources in item.get("inputs", {}).values())
    assert svg.count("<g class='comp'>") == len(components) == 11
    assert svg.count("<g class='wire'>") == inputs
    assert svg.count("<g class='role-wire'>") == len(strategy["roles"]) == 6
    assert svg.count("<g class='role'>") == 6
    assert wiring_svg(strategy) == svg


def test_too_many_components_are_not_drawn() -> None:
    data = card_data()
    template = data["strategy"]["components"][0]
    for index in range(30):
        extra = copy.deepcopy(template)
        extra["instance_id"] = f"extra_{index}"
        data["strategy"]["components"].append(extra)
    assert "部品が多い（37 個。上限 30）" in wiring_svg(_strategy(data))


def test_version_1_cards_say_the_request_is_missing_and_version_2_show_it() -> None:
    assert "原文の項目が無い（書式の版 1 のカード）" in build(card_bytes(card_data())).html
    page = build(card_bytes(with_request(card_data()))).html
    assert "原文の項目が無い" not in page
    assert REQUEST_TEXT.splitlines()[0] in page


# --- 入れ子の深さ・ひとことで ------------------------------------------------------------------


def test_nesting_stops_at_depth_three_with_the_short_name() -> None:
    data = card_data()
    components = data["strategy"]["components"]
    chain = []
    for index in (1, 2, 3):
        item = copy.deepcopy(components[0])
        item["instance_id"] = f"chain_{index}"
        if index > 1:
            item["inputs"]["prices"] = [f"output:chain_{index - 1}.value"]
        chain.append(item)
    components.extend(chain)
    components[3]["inputs"]["price"] = ["output:chain_3.value"]
    trigger = entry_exit_conditions(_strategy(data)).entry[0].text
    assert trigger.startswith(
        "「「「指数移動平均（chain_1）」 の指数移動平均（期間 20 本、直近 60 本から計算）」"
        " の指数移動平均（期間 20 本、直近 60 本から計算）」 が "
    )


def test_the_summary_gives_names_side_and_timeframes() -> None:
    text = describe_strategy(_strategy(_confirmed_card()))
    assert text.headline == (
        "取引の許可 → ブレイクアウト → 条件による確認 → 成行注文 → ストップロス → "
        "リスクリワード比による利確"
    )
    assert text.side == "買い"
    assert text.timeframes == ("1 時間足", "日足")
    assert [line.key for line, _ in text.roles] == [
        "market_state",
        "trigger",
        "execution_filter",
        "order",
        "protection",
        "exit",
    ]
    assert text.unreached == ()


# --- R1: 同じカードから同じ HTML・コマンド ---------------------------------------------------


def test_the_same_card_gives_the_same_bytes(tmp_path: Path) -> None:
    raw = card_bytes(with_request(_confirmed_card()))
    assert build(raw).html == build(raw).html
    path = tmp_path / "h-20261120-dual-ema.yaml"
    path.write_bytes(raw)
    first, second = tmp_path / "a.html", tmp_path / "b.html"
    assert main([str(path), "--out", str(first)]) == 0
    assert main([str(path), "--out", str(second)]) == 0
    assert first.read_bytes() == second.read_bytes()


def test_all_writes_every_place_without_a_card_list(tmp_path: Path, capsys: Any) -> None:
    """`--all` は全カードの詳しい説明を書き、カードの一覧のページは書かない（D43 §6.2）。"""
    places = tmp_path / "research/hypotheses"
    (places / "queue").mkdir(parents=True)
    (places / "done").mkdir(parents=True)
    queued = with_request(card_data(title="dual-ema"))
    (places / "queue/h-20261120-dual-ema.yaml").write_bytes(card_bytes(queued))
    done = card_data(mouth="ai", title="old-cross")
    (places / "done/a-20261120-old-cross.yaml").write_bytes(card_bytes(done))
    # 終了記録はカードではないので読まない（Codex 1 巡目）。
    outcome = outcome_bytes(
        "a-20261120-old-cross", reason="X", at="2026-11-21T00:00:00Z", last_version=1
    )
    (tmp_path / outcome_path("a-20261120-old-cross")).write_bytes(outcome)
    code = main(["--all", "--repo-root", str(tmp_path), "--runs-root", str(tmp_path)])
    assert code == 0
    out = tmp_path / "runs/viewer/cards"
    assert sorted(path.name for path in out.iterdir()) == [
        "a-20261120-old-cross.html",
        "h-20261120-dual-ema.html",
    ]
    printed = capsys.readouterr().out
    assert "カード 2 枚・読めない 0 枚" in printed

    (places / "queue/h-20261121-broken.yaml").write_bytes(b"schema_version: 9\n")
    assert main(["--all", "--repo-root", str(tmp_path), "--runs-root", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert "読めない 1 枚" in captured.out
    assert "h-20261121-broken.yaml" in captured.err


def test_d3_all_removes_the_old_card_list_page(tmp_path: Path) -> None:
    """前に書いたカードの一覧のページ（`cards/index.html`）を消す（D43 §6.2、照合表 D3）。"""
    places = tmp_path / "research/hypotheses/queue"
    places.mkdir(parents=True)
    (places / "h-20261120-dual-ema.yaml").write_bytes(card_bytes(card_data(title="dual-ema")))
    out = tmp_path / "runs/viewer/cards"
    out.mkdir(parents=True)
    (out / "index.html").write_text("old card list", encoding="utf-8")
    assert main(["--all", "--repo-root", str(tmp_path), "--runs-root", str(tmp_path)]) == 0
    assert not (out / "index.html").exists()
    assert (out / "h-20261120-dual-ema.html").is_file()


def test_d1_d2_the_card_page_has_the_top_bar_and_no_back_links(tmp_path: Path) -> None:
    """上の帯（今いるタブ「戦略と結果」）だけで、戻る用のリンクとタブを閉じるスクリプトが無い。
    見出しは「詳しい説明 — 表示名」、立案者は「岩﨑」「AI」（D43 §6.1、照合表 D1・D2）。"""
    places = tmp_path / "research/hypotheses/queue"
    places.mkdir(parents=True)
    (places / "h-20261120-dual-ema.yaml").write_bytes(card_bytes(card_data(title="dual-ema")))
    ai = card_data(mouth="ai", title="old-cross", symbol="EURJPY")
    (places / "a-20261120-old-cross.yaml").write_bytes(card_bytes(ai))
    assert main(["--all", "--repo-root", str(tmp_path), "--runs-root", str(tmp_path)]) == 0
    out = tmp_path / "runs/viewer/cards"
    page = (out / "h-20261120-dual-ema.html").read_text(encoding="utf-8")
    body = page.split("<body>", 1)[1].split("</body>", 1)[0].strip()
    bar = (
        "<nav class='topbar' aria-label='画面の行き来'>"
        "<span class='tab off'>進行状況（まだ無い）</span>"
        "<a class='tab' href='../index.html' aria-current='page'>戦略と結果</a>"
        "<span class='right'></span></nav>"
    )
    assert body.startswith(bar)
    assert "<h1>詳しい説明 — dual_ema（GBPUSD）</h1>" in page
    assert "<title>詳しい説明 dual_ema（GBPUSD）</title>" in page
    assert "<code>h-20261120-dual-ema</code>" in page
    assert "<code>c_h20261120_dual_ema_gbpusd</code>" in page
    assert "立案者: 岩﨑・" in page and "口:" not in page
    other = (out / "a-20261120-old-cross.html").read_text(encoding="utf-8")
    assert "<h1>詳しい説明 — old_cross（EURJPY）</h1>" in other and "立案者: AI・" in other
    for text in (page, other):
        assert "戻る" not in text and "カードの一覧" not in text
        assert "window.close()" not in text and "data-back" not in text
        # 章 1 の見出し「ひとことで」は詳しい説明のページに残す（D43 の仮置き 32）。
        assert "<h2>1. ひとことで</h2>" in text
        assert re.search(r"(?:src|href|action)=['\"]?(?:https?:)?//", text) is None
        assert "fetch(" not in text and "XMLHttpRequest" not in text
    # 相対の行き先は研究の画面の既定の保存先（runs/viewer/index.html）に届く。
    assert (out / "../index.html").resolve() == (tmp_path / "runs/viewer/index.html").resolve()


def test_card_page_links_to_the_progress_page_and_the_store_screen(tmp_path: Path) -> None:
    """進行状況の画面があればリンクする。写しの画面があれば、手元の分のページの「戦略と結果」は
    写しの画面を指す（1 つの研究の画面。D41 §6、D43 §3.1）。"""
    places = tmp_path / "research/hypotheses/queue"
    places.mkdir(parents=True)
    (places / "h-20261120-dual-ema.yaml").write_bytes(card_bytes(card_data(title="dual-ema")))
    progress = tmp_path / "runs/viewer/progress.html"
    progress.parent.mkdir(parents=True)
    progress.write_text("progress", encoding="utf-8")
    store = tmp_path / "runs/viewer_store/runs/viewer/index.html"
    store.parent.mkdir(parents=True)
    store.write_text("store", encoding="utf-8")
    assert main(["--all", "--repo-root", str(tmp_path), "--runs-root", str(tmp_path)]) == 0
    page = (tmp_path / "runs/viewer/cards/h-20261120-dual-ema.html").read_text(encoding="utf-8")
    assert "<a class='tab' href='../progress.html'>進行状況</a>" in page
    target = "../../viewer_store/runs/viewer/index.html"
    assert f"<a class='tab' href='{target}' aria-current='page'>戦略と結果</a>" in page


def test_input_errors_end_with_exit_code_2(tmp_path: Path) -> None:
    assert main([str(tmp_path / "missing.yaml")]) == 2
    broken = tmp_path / "h-20261120-dual-ema.yaml"
    broken.write_bytes(b"schema_version: 1\n")
    assert main([str(broken), "--runs-root", str(tmp_path)]) == 2
    assert main(["--all", str(broken)]) == 2
    assert main([]) == 2


def test_the_machine_check_is_not_run_unless_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "h-20261120-dual-ema.yaml"
    path.write_bytes(card_bytes(card_data()))
    assert main([str(path), "--out", str(tmp_path / "plain.html")]) == 0
    plain = (tmp_path / "plain.html").read_text(encoding="utf-8")
    # 検査を当てずに作ったときの文（D43 §9.2 の決定 19）。コマンドの名前と「理由の識別子」は
    # 出さない。
    chapter = plain.split("<h3>機械の検査の結果</h3>", 1)[1].split("</section>", 1)[0]
    assert chapter == (
        "<p class='muted'>未実行（このページは、ふだんは機械の検査を当てずに作ります。"
        "カードを取り出すときに、Voyager Research Engine が同じ検査を当てます）</p>"
    )
    assert "--check" not in plain and "check" not in chapter and "理由の識別子" not in plain

    words = readback._CHECK_REASON_WORDS["CARD_DUPLICATE_RULE"]

    def fake(_root: Path) -> readback.Checker:
        return lambda _raw, _relative: (f"不合格: {words}", "人工の食い違い")

    monkeypatch.setattr(readback, "_screen_checker", fake)
    assert main([str(path), "--check", "--out", str(tmp_path / "checked.html")]) == 0
    checked = (tmp_path / "checked.html").read_text(encoding="utf-8")
    assert f"<li>不合格: {words}</li><li>人工の食い違い</li>" in checked
    assert "未実行" not in checked


#: 理由の識別子・設計書の番号・「実行器」の字（言葉に入れない。D43 §9.1・§9.2）。
_IDENTIFIER_LIKE = re.compile(r"[A-Z]{2,}_[A-Z_]+|\bD\d\d|§|実行器")


def test_every_card_check_reason_has_screen_words_without_identifiers() -> None:
    """カードの機械の検査のすべての不合格の理由が 7 章の言葉を持つ（D43 §9.2 の決定 18・19）。

    検査に理由が足されたら、ここが落ちて言葉の足し忘れに気づく。言葉は決定 17 の決まり
    （識別子・設計書の番号を入れない、「です・ます」で文末の「。」なし）にそろえる。言葉の中の
    数（日足 60 本・試行 4〜6）は検査のツールの値と同じ。
    """
    from tools.ops.hypothesis_cards import screening
    from tools.ops.hypothesis_cards.history import HISTORY_LIMIT_DAILY_BARS

    reasons = {getattr(screening, name) for name in screening.__all__ if name.startswith("CARD_")}
    words = readback._CHECK_REASON_WORDS
    assert set(words) == reasons
    for identifier, word in {**words, "TOOL_FAILURE": readback._CHECK_TOOL_FAILURE}.items():
        assert word and not _IDENTIFIER_LIKE.search(word), (identifier, word)
        assert not word.endswith("。") and "／" not in word, identifier
    assert len(set(words.values())) == len(words)  # 理由ごとに違う言葉
    assert f"日足に直して {HISTORY_LIMIT_DAILY_BARS} 本" in words["CARD_HISTORY_TOO_LONG"]
    grid = screening.GRID_TRIALS
    assert f"{grid.start}〜{grid.stop - 1} でない" in words["CARD_GRID_SIZE"]


def test_the_machine_check_shows_reasons_in_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--check` の検査の結果は、不合格の理由を識別子でなく言葉で出し、検査のツールの細かい説明は
    今のまま後ろに並べる。表に無い理由は識別子のまま。検査を呼べなかったときも `TOOL_FAILURE` の
    字を出さない（D43 §9.2 の決定 18・19）。合格の文は変えない。"""
    from tools.ops.hypothesis_cards import screening
    from tools.ops.hypothesis_cards.repo import ToolFailure

    answers: dict[str, screening.Screening | Exception] = {}

    def fake_screen(_view: object, _raw: bytes, *, path: str | None = None) -> object:
        answer = answers["now"]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(screening, "screen_card", fake_screen)
    checker = readback._screen_checker(tmp_path)
    words = readback._CHECK_REASON_WORDS
    for reason, word in words.items():
        answers["now"] = screening.Screening(reason, ("人工の説明 1", "人工の説明 2"))
        assert checker(b"", None) == (f"不合格: {word}", "人工の説明 1", "人工の説明 2")
    answers["now"] = screening.Screening("CARD_SOMETHING_NEW", ("人工の説明",))
    assert checker(b"", None) == ("不合格: CARD_SOMETHING_NEW", "人工の説明")
    answers["now"] = screening.Screening(None)
    assert checker(b"", None) == ("合格",)
    answers["now"] = ToolFailure("人工の道具の文")
    assert checker(b"", None) == (
        "検査を呼べなかった（検査のツールか環境の失敗で、カードの中身の不合格ではありません: "
        "人工の道具の文）",
    )


def test_chapter_7_names_the_chapters_to_compare_without_a_design_number() -> None:
    """章 7 の説明の文は、見比べる 2 つの章を見出しの名前で示し、設計書の番号（D30-4）を画面に
    出さない（D43 §9 の決定 16・17）。"""
    page = build(card_bytes(card_data())).html
    chapter = page.split("<section id='numbers'>", 1)[1].split("</section>", 1)[0]
    assert (
        "<p class='muted'>意味が合っているかは機械では判定しない。章 2「役割ごとの文」と章 6"
        "「人間の原文と、カードに書かれた文」を並べて、人が見比べる。</p>"
    ) in chapter
    assert "<h2>2. 役割ごとの文</h2>" in page
    assert "<h2>6. 人間の原文と、カードに書かれた文</h2>" in page
    assert not re.search(r"\bD\d\d", chapter)


# --- 7 章の細かい説明の行の画面の言葉（D43 §9.3。決定 21） -------------------------------------

#: 7 章の細かい説明の行に出うる文を作る検査のツールのモジュール（書式に合うカードに当てる検査 2〜7
#: と同じ識別子の照合、戦略の接続の文）。書式の検査（`card.py`）の文は 7 章に出ない（下のテスト）。
_DETAIL_SOURCES = ("screening.py", "normalize.py")
_JAPANESE = re.compile(r"[぀-ゟ゠-ヺー-ヿ一-鿿]")
#: 画面に残してはいけない内部の名前の形（設計書の番号・決定や仮置きの番号・節の番号・事前検査の
#: 番号・逆引用符で囲んだ項目名）。
_INTERNAL_FORM = re.compile(
    r"決定 ?[0-9]|仮置き ?[0-9]|\bD[0-9]+|§|第[0-9.]+節|事前検査|\bP[0-9]\b|`"
)
#: 括弧の外に出てよい英字の語（画面の言葉の中の形式の名前）。
_PLAIN_ASCII_WORDS: set[str] = set()


def _detail_source_samples() -> list[tuple[str, str]]:
    """検査のツールが細かい説明として返しうる文の型を、ソースから 1 つずつ取り出す。

    関数の中の日本語を含む文字列（f-string は埋める所を `X` にした見本）のうち、docstring・
    ツールの失敗（`ToolFailure`。7 章では「検査を呼べなかった（…）」の 1 行になる）と、
    照合から外した出どころのメモ（`skipped.append`。画面に出ない）を除いたもの。
    ツールに文が足されたらここに現れる。
    """
    import ast

    root = Path(readback.__file__).resolve().parents[1] / "ops" / "hypothesis_cards"
    samples: list[tuple[str, str]] = []

    def skipped(node: ast.AST) -> bool:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return True  # docstring
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "ToolFailure":
                return True
            if (
                isinstance(func, ast.Attribute)
                and func.attr == "append"
                and isinstance(func.value, ast.Name)
                and func.value.id == "skipped"
            ):
                return True
        return False

    def visit(node: ast.AST, name: str) -> None:
        if skipped(node):
            return
        if isinstance(node, ast.JoinedStr):
            text = "".join(
                str(part.value) if isinstance(part, ast.Constant) else "X" for part in node.values
            )
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
        else:
            for child in ast.iter_child_nodes(node):
                visit(child, name)
            return
        if _JAPANESE.search(text):
            samples.append((name, text))

    for name in _DETAIL_SOURCES:
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        for statement in tree.body:
            if isinstance(statement, ast.FunctionDef | ast.ClassDef):
                visit(statement, name)
    return samples


def _outside_parentheses(text: str) -> str:
    depth, kept = 0, []
    for character in text:
        if character == "（":
            depth += 1
        elif character == "）":
            depth -= 1
        elif depth == 0:
            kept.append(character)
    return "".join(kept)


def _assert_plain(text: str) -> None:
    """内部の名前の形が無く、英字の名前は括弧の中だけで、文末に「。」が無い。"""
    assert not _INTERNAL_FORM.search(text), text
    words = set(re.findall(r"[A-Za-z_]{2,}", _outside_parentheses(text)))
    assert words <= _PLAIN_ASCII_WORDS, (text, words)
    assert not text.endswith("。"), text


def test_every_detail_line_form_has_screen_words_or_has_no_internal_names() -> None:
    """7 章に出うる細かい説明の文の型は、すべて表の言葉になるか、内部の名前を含まず元の文のまま
    出る（D43 §9.3。決定 21）。ツールに内部の名前を含む文が足されて表に無ければ、ここが落ちる。
    表の行はどれもツールの文の型に当たる（ツールの文が変わって表の行が使われなくなっても落ちる）。"""
    samples = _detail_source_samples()
    assert len(set(samples)) >= 20  # 取り出しが壊れていない
    used: set[str] = set()
    changed = 0
    for source, text in samples:
        matched = [p.pattern for p, _ in readback._DETAIL_RULES if p.fullmatch(text)]
        used.update(matched[:1])
        screen = readback._detail_words(text)
        if screen == text:
            # 元の文のまま出す文は、内部の名前を含まない（「X」は見本の埋める所）。
            assert not _INTERNAL_FORM.search(text), (source, text)
            assert not re.findall(r"[A-Za-z_]{2,}", _outside_parentheses(text)), (source, text)
        else:
            changed += 1
            _assert_plain(screen.replace("X", ""))
    assert changed == len(readback._DETAIL_WORDS) - 1  # 戦略の接続の外枠は括弧の中だけを直す
    assert not [p.pattern for p, _ in readback._DETAIL_RULES if p.pattern not in used]


def test_format_errors_never_reach_chapter_7() -> None:
    """書式の検査（検査 1。`card.py`）に落ちるカードは、詳しい説明のページを作らない（終了コード
    2）。だから書式の検査の細かい説明の文は 7 章に出ず、表に置かない（D43 §9.3。決定 21）。"""
    from tools.ops.hypothesis_cards.card import CardFormatError

    data = card_data()
    data["prediction"] = "上昇の局面で 3 回に 1 回は取引する"
    with pytest.raises(CardFormatError):
        build(card_bytes(data), check=("不合格: 人工",))
    with pytest.raises(CardFormatError):
        build(card_bytes(card_data()), path="h-20261120-other-name.yaml", check=("不合格: 人工",))


@pytest.mark.parametrize(
    ("change", "reason", "expected"),
    [
        (
            {"reaches_floor": "UNLIKELY"},
            "CARD_EVIDENCE_UNLIKELY",
            "証拠の要件に届く見込み（reaches_floor）に「届きそうにない」（UNLIKELY）と書かれています",
        ),
        (
            {"values": [50]},
            "CARD_GRID_SIZE",
            "探索する値の組み合わせ（試行）の数が 4〜6 ではありません",
        ),
    ],
)
def test_a_real_check_shows_the_detail_lines_in_words(
    change: dict[str, Any], reason: str, expected: str
) -> None:
    """本物の検査（リポジトリの設定に当てる）に落ちる人工のカードで、7 章の細かい説明の行に
    内部の名前が残らない（D43 §9.3。決定 21）。"""
    from tests.fixtures.hypothesis_cards import REPO_ROOT

    data = card_data()
    if "reaches_floor" in change:
        data["evidence_estimate"]["reaches_floor"] = change["reaches_floor"]
    else:
        data["grid"]["axes"][0]["values"] = change["values"]
    lines = readback._screen_checker(REPO_ROOT)(card_bytes(data), None)
    assert lines == (f"不合格: {readback._CHECK_REASON_WORDS[reason]}", expected)
    page = build(card_bytes(data), check=lines).html
    chapter = page.split("<h3>機械の検査の結果</h3>", 1)[1].split("</section>", 1)[0]
    assert f"<li>{expected}</li>" in chapter
    for line in lines[1:]:
        _assert_plain(line)


def test_an_unconnected_component_is_explained_in_chapter_7() -> None:
    """どこにもつながない部品（検査 5b。D25 §3.5.1）の不合格は、決めた言葉と使用箇所の行で出る。"""
    from tests.fixtures.hypothesis_cards import REPO_ROOT

    data = card_data()
    idle = {**data["strategy"]["components"][0], "instance_id": "idle_ema"}
    data["strategy"]["components"].append(idle)
    assert readback._screen_checker(REPO_ROOT)(card_bytes(data), None) == (
        "不合格: どの役割にも、取引機会を有効に保つ条件にもつながっていない部品があります",
        "使用箇所 idle_ema（部品 ema）がどこにもつながっていない",
    )


def test_detail_words_keep_values_and_leave_other_lines_as_they_are() -> None:
    """数・使用箇所の名前・パスなど文の中身は変えず、表に無い文と内部の名前を含まない文は元のまま。
    括弧の中の戦略の接続の文も言葉にする（D43 §9.3。決定 21）。"""
    words = readback._detail_words
    assert words("試行の数が研究ポリシーの上限を超える（事前検査 P7）") == (
        "試行の数が研究ポリシーの上限を超えます"
    )
    assert words("試行 3 の複雑さが上限の外（事前検査 P6）") == "試行 3 の複雑さが上限の外です"
    assert words("戦略の接続が成り立たない（使用箇所 'ema' の `inputs` が mapping でない）") == (
        "戦略の接続が成り立たない（使用箇所 'ema' の入力（inputs）が、項目と値の組の形では"
        "ありません）"
    )
    assert words("戦略の接続が成り立たない（`roles` が mapping でない）") == (
        "戦略の接続が成り立たない（役割（roles）が、項目と値の組の形ではありません）"
    )
    assert words("戦略の接続が成り立たない（使用箇所 'ema' の接続が輪になる）") == (
        "戦略の接続が成り立たない（使用箇所 'ema' の接続が輪になる）"
    )
    assert words("既出の規則と同じ（configs/strategies/x_v1.yaml）") == (
        "既出の規則と同じ（configs/strategies/x_v1.yaml）"
    )
    assert words("人工の、表に無い文（決定 1）") == "人工の、表に無い文（決定 1）"
    for _source, screen in readback._DETAIL_WORDS:
        assert not screen.endswith("。"), screen


def test_the_check_command_still_prints_the_tool_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`check` コマンドの端末の出力（AI のカードの書き手が読む）は、理由の識別子と検査のツールの
    元の文のまま（D43 §9.3。画面だけを直す）。"""
    from tools.ops.hypothesis_cards import cli, screening

    lines = tuple(source for source, _screen in readback._DETAIL_WORDS)
    monkeypatch.setattr(
        cli,
        "screen_card",
        lambda *_args, **_kwargs: screening.Screening("CARD_GRID_SIZE", lines),
    )
    card = tmp_path / "h-20261120-dual-ema.yaml"
    card.write_bytes(card_bytes(card_data()))
    assert cli.main(["--repo", str(tmp_path), "check", str(card)]) == 1
    printed = capsys.readouterr().out
    assert printed == "不合格: CARD_GRID_SIZE\n" + "".join(f"  - {line}\n" for line in lines)
