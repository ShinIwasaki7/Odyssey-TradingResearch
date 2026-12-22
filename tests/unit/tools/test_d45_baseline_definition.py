"""基準の戦略の定義と、既出の規則への登録（D45 §5.1・§5.1.1・§5.5、実装 A-1）。

1. 定義のファイル（`configs/baselines/breakout_both_h1_v1.yaml`）: 8 通貨が現行の研究ポリシーの
   通貨と同じ、8 つの宣言は通貨の名前のほかはバイト単位で同じ、格子は窓の本数の軸 1 本で 4〜6 試行、
   宣言の値は格子の先頭の値。
2. 基準と同じ形の人工のカードは、カードの機械の検査の 1〜6 を通り（部品・履歴窓・格子・複雑さ・
   事前登録）、最後の重なりの検査で基準の宣言と同じ規則として落ちる（仮置き 5 の決定）。基準の
   宣言を隠した時点なら、同じカードは全部の検査を通る（格子の全試行がコンパイルでき、複雑さと
   履歴窓が上限の内側）。
3. 通貨が違えば別の規則（決定 173）: 8 つの宣言の規則のダイジェストはどれも違い、どれも既出の
   ほかの出どころと重ならない（基準を足したことで、今ある宣言やカードが重なりで落ちることは無い）。
4. 読み戻しの機械の文は、向きを「買いと売り」と書き、説明の無い部品が無い（人間の決定 A1-12）。

カードの値は書式を示すための人工の値で、成績を見て選んでいない。バックテストは走らせない。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import pytest
import yaml

from odyssey_fx.strategy.catalog.features import extreme_both
from tests.fixtures.hypothesis_cards import REPO_ROOT, card_bytes, card_data
from tools.cards.sentences import describe_strategy
from tools.ops.hypothesis_cards.normalize import rule_digest
from tools.ops.hypothesis_cards.repo import DirView
from tools.ops.hypothesis_cards.screening import (
    CARD_DUPLICATE_RULE,
    known_rule_digests,
    screen_card,
)

pytestmark = pytest.mark.repo_inputs("research/hypotheses/")

DEFINITION: Final = REPO_ROOT / "configs/baselines/breakout_both_h1_v1.yaml"
POLICY: Final = REPO_ROOT / "configs/policies/research/research_policy_v6.yaml"


def _definition() -> dict[str, Any]:
    data = yaml.safe_load(DEFINITION.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _strategy(symbol: str) -> dict[str, Any]:
    path = REPO_ROOT / _definition()["strategies"][symbol]
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


SYMBOLS: Final = tuple(_definition()["strategies"])


# --- 1. 定義のファイル ----------------------------------------------------------------------


def test_the_definition_names_its_version_and_the_eight_policy_currencies() -> None:
    data = _definition()
    assert (data["definition"], data["definition_version"], data["timeframe"]) == (
        "breakout_both_h1",
        1,
        "1h",
    )
    policy = yaml.safe_load(POLICY.read_text(encoding="utf-8"))
    assert set(SYMBOLS) == set(policy["evaluation_standard"]["basis"]["symbols"])
    assert len(SYMBOLS) == 8


def test_the_eight_declarations_differ_only_in_the_currency() -> None:
    texts = {
        symbol: (REPO_ROOT / path).read_text(encoding="utf-8")
        for symbol, path in _definition()["strategies"].items()
    }
    neutral = {
        text.replace(symbol, "SYMBOL").replace(symbol.lower(), "symbol")
        for symbol, text in texts.items()
    }
    assert len(neutral) == 1
    for symbol, path in _definition()["strategies"].items():
        assert path == f"configs/strategies/baseline_breakout_both_h1_{symbol.lower()}_v1.yaml"
        assert _strategy(symbol)["strategy_id"] == f"baseline_breakout_both_h1_{symbol.lower()}"


def test_the_grid_is_one_window_axis_whose_first_value_is_declared() -> None:
    """窓の本数の軸 1 本で 4〜6 試行（D45 §5.1）。宣言の値は格子の先頭の値。"""
    (axis,) = _definition()["grid"]["axes"]
    assert (axis["instance"], axis["parameter"]) == ("channel", "lookback")
    values = axis["values"]
    assert 4 <= len(values) <= 6
    assert len(set(values)) == len(values)
    bounds = extreme_both.CONTRACT_V2.parameters["lookback"].bounds
    assert bounds is not None
    assert all(bounds.minimum <= value <= bounds.maximum for value in values)
    for symbol in SYMBOLS:
        by_name = {item["instance_id"]: item for item in _strategy(symbol)["components"]}
        channel, trigger = by_name["channel"], by_name["entry_trigger"]
        assert (channel["component"], channel["component_version"]) == ("extreme_price", 2)
        assert channel["parameters"]["lookback"]["value"] == values[0]
        assert (trigger["component"], trigger["component_version"]) == ("breakout_trigger", 3)
        assert trigger["inputs"]["upper"] == ["output:channel.upper"]
        assert trigger["inputs"]["lower"] == ["output:channel.lower"]
        atr = by_name["h1_atr"]["parameters"]
        # ATR の期間 20 本・計算の窓 80 本（人間の決定 A1-6 (b)）
        assert (atr["period"]["value"], atr["window_bars"]["value"]) == (20, 80)


# --- 1b. 決まった 3 つの値（PR #485 の merge の問いでの約束。D45 実装 A-2 の最初） ---


#: 利確・決済の部品のうち、利益の側で建玉を閉じるもの（固定の利確。今のカタログの名前）。
_TAKE_PROFIT_COMPONENTS: Final = frozenset({"fixed_take_profit", "take_profit"})


@pytest.mark.parametrize("symbol", SYMBOLS)
def test_the_stop_and_the_trailing_stop_are_two_atr_from_the_close(symbol: str) -> None:
    """値 1: 初期のストップロスとトレーリングストップは、どちらも終値から ATR の 2.0 倍
    （人間の決定 A1-7・A1-8）。買い用は下（`BELOW`）、売り用は上（`ABOVE`）の水準で、ストップロス
    （`level_stop_loss` v3）とトレーリングストップ（`trailing_stop` v2）が同じ 2 つの水準を読む。"""
    strategy = _strategy(symbol)
    by_name = {item["instance_id"]: item for item in strategy["components"]}
    upper = symbol.upper()
    for name, side in (("long_stop_level", "BELOW"), ("short_stop_level", "ABOVE")):
        level = by_name[name]
        assert (level["component"], level["component_version"]) == ("buffered_level", 1)
        assert level["inputs"] == {
            "level": [f"market:{upper}/1h/bid:CLOSE"],
            "offset": ["output:h1_atr.value"],
        }
        assert level["parameters"]["multiplier"] == {"type": "FLOAT", "value": 2.0}
        assert level["parameters"]["side"] == {"type": "STR", "value": side}
    levels = {
        "long_level": ["output:long_stop_level.level"],
        "short_level": ["output:short_stop_level.level"],
    }
    stop, trailing = by_name["initial_stop"], by_name["trailing"]
    assert (stop["component"], stop["component_version"]) == ("level_stop_loss", 3)
    assert (trailing["component"], trailing["component_version"]) == ("trailing_stop", 2)
    assert {key: stop["inputs"][key] for key in levels} == levels
    assert {key: trailing["inputs"][key] for key in levels} == levels
    assert strategy["roles"]["protection"] == "initial_stop.protection"
    assert strategy["roles"]["exit"] == "trailing.action"


@pytest.mark.parametrize("symbol", SYMBOLS)
def test_there_is_no_take_profit(symbol: str) -> None:
    """値 2: 利確は置かない（人間の決定 A1-9）。決済はトレーリングストップだけで、利確の部品も、
    利確の価格を持つ部品も無い。"""
    strategy = _strategy(symbol)
    components = {item["component"] for item in strategy["components"]}
    assert not components & _TAKE_PROFIT_COMPONENTS
    assert not any("take_profit" in str(item["component"]) for item in strategy["components"])
    assert strategy["roles"]["exit"] == "trailing.action"
    assert set(strategy["roles"]) == {"trigger", "order", "protection", "exit"}


@pytest.mark.parametrize("symbol", SYMBOLS)
def test_at_most_one_position_and_an_opposite_signal_is_skipped(symbol: str) -> None:
    """値 3: 同時に持つ建玉は 1 つで、建玉がある間の新しい合図（反対向きを含む）は見送る
    （人間の決定 A1-9）。"""
    assert _strategy(symbol)["opportunity_concurrency"] == {
        "max_active": 1,
        "on_new_trigger": "KEEP_EXISTING",
        "on_order_accepted": "KEEP_OTHERS",
    }


# --- 2. 同じ形のカードは重なりで落ちる ----------------------------------------------------


def _card(symbol: str, *, lookback: list[int] | None = None) -> dict[str, Any]:
    """基準と同じ形（部品・版・接続・起動・役割）の人工のカード。使用箇所の名前と値は変える。"""
    strategy = copy.deepcopy(_strategy(symbol))
    renamed = {
        "channel": "channel_break",
        "entry_trigger": "break_signal",
        "h1_atr": "range_avg",
        "long_stop_level": "buy_stop",
        "short_stop_level": "sell_stop",
        "entry_order": "order",
        "initial_stop": "stop",
        "trailing": "trail",
    }

    def rename(ref: str) -> str:
        prefix = "output:" if ref.startswith("output:") else ""
        instance, _, output = ref.removeprefix(prefix).partition(".")
        return f"{prefix}{renamed.get(instance, instance)}.{output}" if output else ref

    for item in strategy["components"]:
        item["instance_id"] = renamed[item["instance_id"]]
        item["inputs"] = {
            name: [rename(ref) for ref in refs] for name, refs in item["inputs"].items()
        }
    strategy["roles"] = {role: rename(ref) for role, ref in strategy["roles"].items()}
    values = lookback or [36, 72, 144, 288]
    for item in strategy["components"]:
        if item["instance_id"] == "channel_break":
            item["parameters"]["lookback"]["value"] = values[0]
        if item["component"] == "buffered_level":
            item["parameters"]["multiplier"]["value"] = 3.0
    data = card_data(symbol=symbol, title="channel-both")
    data["rule"] = (
        f"{symbol} の時間足の終値が直近の高値を上抜けたら買い、直近の安値を下抜けたら売り、"
        "値幅の平均の倍数で損切りを置いて追従させる規則"
    )
    data["strategy"] = {key: strategy[key] for key in data["strategy"]}
    data["grid"] = {
        "axes": [{"instance": "channel_break", "parameter": "lookback", "values": values}]
    }
    data["prediction"] = "値動きの大きい局面で取引が多く、小さい局面で少ない"
    data["inspiration"] = "高値と安値の両方のブレイクアウトを確かめる"
    return data


@dataclass(frozen=True, slots=True)
class _Hidden:
    """本物のリポジトリから、決まった出どころだけを隠した時点。"""

    base: DirView
    hidden: frozenset[str]

    def read(self, path: str) -> bytes | None:
        return None if path in self.hidden else self.base.read(path)

    def list(self, prefix: str) -> tuple[str, ...]:
        return tuple(path for path in self.base.list(prefix) if path not in self.hidden)


@pytest.mark.parametrize("symbol", ["USDJPY", "EURUSD"])
def test_a_card_shaped_like_the_baseline_is_a_duplicate_of_it(symbol: str) -> None:
    """名前と値だけ違う同じ形のカードは、基準の宣言と同じ規則として落ちる（仮置き 5 の決定）。"""
    result = screen_card(DirView(REPO_ROOT), card_bytes(_card(symbol)))
    assert result.reason == CARD_DUPLICATE_RULE, (result.reason, result.problems)
    path = _definition()["strategies"][symbol]
    assert result.problems == (f"既出の規則と同じ（{path}）",)


def test_without_the_baseline_the_same_card_passes_every_check() -> None:
    """基準の宣言を隠せば全部の検査を通る（全試行がコンパイルでき、複雑さと履歴窓が上限の内側）。

    重なりの検査より前の検査（部品・履歴窓・格子・複雑さ・事前登録）を基準の形が通ることの確かめ
    でもある。格子は定義と同じ値にする（最長の窓 240 本 = 10 日。日足 60 本の内側）。
    """
    hidden = frozenset(_definition()["strategies"].values())
    view = _Hidden(DirView(REPO_ROOT), hidden)
    (axis,) = _definition()["grid"]["axes"]
    result = screen_card(view, card_bytes(_card("USDJPY", lookback=list(axis["values"]))))
    assert result.passed, (result.reason, result.problems)
    assert result.verification is not None
    assert (result.verification.trial_count, result.verification.rejected_count) == (4, 0)


# --- 3. 通貨が違えば別の規則・今ある出どころは重ならない ----------------------------------


def test_each_baseline_declaration_is_its_own_rule() -> None:
    known = known_rule_digests(DirView(REPO_ROOT))
    digests = {symbol: rule_digest(_strategy(symbol)) for symbol in SYMBOLS}
    assert len(set(digests.values())) == len(SYMBOLS)
    for symbol, digest in digests.items():
        assert known.digests[digest] == (_definition()["strategies"][symbol],)


def test_the_definition_file_lives_outside_the_strategy_declarations() -> None:
    """定義のファイルは戦略の宣言ではない（重なりの照合の出どころに入らない）。"""
    assert DEFINITION.parent == Path(REPO_ROOT / "configs/baselines")
    known = known_rule_digests(DirView(REPO_ROOT))
    paths = {path for listed in known.digests.values() for path in listed}
    assert not any(path.startswith("configs/baselines/") for path in paths)


# --- 4. 読み戻しの機械の文（人間の決定 A1-12） --------------------------------------------------


def test_the_readback_names_both_sides_and_has_no_missing_descriptions() -> None:
    (axis,) = _definition()["grid"]["axes"]
    text = describe_strategy(_strategy("USDJPY"), axes={("channel", "lookback"): axis["values"]})
    assert text.side == "買いと売り"
    assert not text.problems
    assert text.timeframes == ("1 時間足",)
    (trigger,) = [line for line in text.conditions.entry if line.key == "trigger"]
    assert "上に抜けたら買い" in trigger.text and "下に抜けたら売り" in trigger.text
    assert trigger.alternatives == ()
    for line in (*text.conditions.entry, *text.conditions.exit):
        assert "〔" not in line.text, line
