"""部品の日本語の説明（D30 §4.2・§9 の試験 R2・D1、D30-3 (c)・D30-9 (a) の決定）。

- R2: カタログの全登録（説明を足した時点の 21 件と、その後に足した登録）に説明があり、
  差し込みと説明の名前が契約の入力・出力・パラメータと一致する。
- D1: 説明を足す前と後で、全登録の契約の指紋が同じ。既存の戦略ファイルの戦略定義のハッシュも
  同じ。説明だけが違う 2 つの契約の指紋が同じ。
- 構築時の守り: 説明の名前の過不足・知らない差し込み・差し込みの書き方の誤りを、契約の構築で
  拒否する。

D1 の固定値は、説明を足す前の main（834e93a）で計算した値である。説明は指紋に入らないので、
説明を書き足しても直しても、この値は変わってはならない。説明を足した後に増えた登録
（`ADDED_AFTER_DESCRIPTIONS`）には「足す前」が無いので、説明が指紋に入らないことだけを確かめる。
戦略ファイルも同じで、説明を足した後に登録された戦略ファイル（実行器の事前登録など）には「足す前」
が無いので固定値の対象にしない。固定値の表にあるファイルがすべて在り、ハッシュが同じことを確かめる。
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from odyssey_fx.app.config import load_timeframes
from odyssey_fx.app.config.strategy_file import load_strategy_file
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.strategy.catalog.features import ema, extreme
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ContractKey
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.description import (
    ComponentDescription,
    template_placeholders,
)
from odyssey_fx.strategy.declarations.digest import contract_digest, strategy_digest

REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIGS = REPO_ROOT / "configs"

#: 説明を足す前（main 834e93a）の契約の指紋（D30 §9 の D1）。
CONTRACT_DIGESTS_BEFORE_DESCRIPTIONS: dict[tuple[str, int], str] = {
    ("all_conditions", 1): "bb62db97aa8a9b8c1695e0c20c676f8c3b234b718b7240cb5d919c6530500b3f",
    ("any_condition", 1): "79ba3805acb7cad55988ad06efb5aed0528229376e40304b14de27bd104d7171",
    ("atr", 1): "e6e2474ee7349b23eb758ba66c98e0400016f43b4c91b6c5177d6649d6a0ce05",
    ("breakout_trigger", 1): "76e65490f12e00dfdf68056496430d3a0b9c61fc3c3b3c1e5d22b2df223da06c",
    ("breakout_trigger", 2): "04138c9a4e24135d1cec14b50cb9bcfaea0242abb3d528a3a27a9981c7d51602",
    ("condition_filter", 1): "42ae04f54d9adb76ed2d4463ea55d8aa31f1ebd446f562fba9b217156c9db546",
    ("condition_transition", 1): "03a81943adb7b6d75a23897ef586b635188071c7f2911f0ac2736f29eaa50c86",
    ("constant_condition", 1): "574b0434d3c553d77dcbc7e80274765af9e9ca8b531b4d83bb16f27cf84e08b2",
    ("ema", 1): "12f9740b2aa727dfef20281856ab02006575064fa83e46f1df6380d14a271fdd",
    ("ema", 2): "2ef95e8a03be9f4582e4b0b304a1cc5b60849cfacbb260f1a8bc27245e5fbfc7",
    ("extreme_price", 1): "7797316b12095ded6d1564bc9752983dc902043a3d078838d506e11c188bad1d",
    ("fixed_rr_take_profit", 1): "5b9b9ac755a5bbdaa260676756854e13c0f6514ec073b2e08bd07c4511cb61f6",
    ("level_stop_loss", 1): "eec398e30d338cca2b3b28934cc21c3c2ac1cd93ebb23d6fb4f1d09258b3d189",
    ("level_stop_loss", 2): "af13354e4cca9c83c9dabc1005672fb0be1383ce32c67d66ec59d533a5560e75",
    ("market_order_intent", 1): "93b6b8e772a92ad4671467a7a3b21b6b3ac13cd747a9d29dd697368da80dea52",
    ("market_order_intent", 2): "6378eee19ddef0c4c669e7730aee583d08ddfa42e30dc9374a14b591f3258f5a",
    ("permission_from_condition", 1): (
        "8442e439183aab51dce0133c17c9d2ff4abacc7e2a4803fd2789e8bd5de7e70b"
    ),
    ("permission_from_condition", 2): (
        "798b17fb7f6c0d4375a8961a3d1f1850a401d05f6558f29a6e5d72ffb32ea08f"
    ),
    ("price_compare", 1): "98d22234123f11be21d1b9c2e567e31c353fee21d8e1793ded4435b0462852e1",
    ("price_compare", 2): "1b1611247f6018e19f38d7bfb466e89c79eaedb9fd8c0152f6ddef2e8b33c68b",
    ("trailing_stop", 1): "630afcacc5bfe66795fd189604d924f1e06f51e41d31c78a6874a366632b127c",
}

#: 説明を足した後に足した登録（部品を足す PR が説明と一緒に足す）。
ADDED_AFTER_DESCRIPTIONS: frozenset[tuple[str, int]] = frozenset(
    {
        # D36 の実装 PR 3（ATR バッファと、条件で手仕舞いするトレーリングストップ）
        ("buffered_level", 1),
        ("trailing_stop_with_exit", 1),
        # D36 の実装 PR 1（スイングハイ・スイングロー）
        ("swing_points", 1),
        # D36 の実装 PR 2（ダウ理論のトレンドとフィボナッチ・リトレースメント）
        ("dow_trend", 1),
        ("fib_retracement", 1),
        # D45 の実装 A-1（買いと売りの両方の向きの版。D45 §5.1.1）
        ("extreme_price", 2),
        ("breakout_trigger", 3),
        ("level_stop_loss", 3),
        ("trailing_stop", 2),
    }
)

#: 説明を足す前（main 834e93a）の、既存の戦略ファイルの戦略定義のハッシュ（D30 §9 の D1）。
STRATEGY_DIGESTS_BEFORE_DESCRIPTIONS: dict[str, str] = {
    "c_a20261125_channel_trail_long_gbpjpy_v1.yaml": (
        "6290cdc3a2ed63abf60a7fb41327a5913cfe4fc0e26a6101908b004a1c220d44"
    ),
    "c_h20261117_daily_up_dip_turn_usdjpy_v1.yaml": (
        "008906464109b298c8be616121c2e1b41df34c35aac9eac1eb3079ca4d58a746"
    ),
    "h2_daily_uptrend_h1_ema_cross_v1.yaml": (
        "84fe6df8fedee7cdd633afa5c0883413ba11c0e22c88794eb335b464fb900244"
    ),
    "h6_h1_breakout_m15_ema_confirm_eurusd_v1.yaml": (
        "0fabb6e654c58d70bcd540694b44817b97a78e7ea939b419b68b2717053a6633"
    ),
    "h7_h1_dual_ema_cross_eurusd_v1.yaml": (
        "af670500f469442da467cd9cf0aea57540f3d28c346e7be5c6686e9d0fb033e3"
    ),
    "h7_h1_dual_ema_cross_eurusd_v2.yaml": (
        "1d30f25822f7c78119af8905ca71cf51a3382977565da25982d279b7aa7e5df8"
    ),
    "strategy_a_eurusd_v1.yaml": "37993bd9df7f87743a8958ab4e25c1e2205ece0afe966132b568ccd04ce3b2a3",
    "strategy_a_v1.yaml": "bbc67fa473b5bdea63aed29f0001740817d137929727fbe17cf91222f57f5eab",
    "strategy_b_eurusd_v1.yaml": "a5420b566265534416a2f678ad1514ace0a2645ce2057107811c88db4ea4f2f2",
    "strategy_b_v1.yaml": "faad0dc3f1c15bc6f7792576139fbeaf849d16ca03e066217e57644bb470c6a4",
}


def _keys() -> list[ContractKey]:
    return sorted(INITIAL_CATALOG.registrations, key=lambda key: (key.component_id, key.version))


def _description(contract: ComponentContract) -> ComponentDescription:
    description = contract.description
    assert description is not None, (
        f"{contract.component_id}@v{contract.version} has no description"
    )
    return description


# --- R2: 全登録に説明がある ---------------------------------------------------------


def test_the_catalog_holds_the_pinned_and_the_added_registrations() -> None:
    """件数が変わったら、この試験と D1 の固定値を見直す（部品を足す PR が説明も書く）。

    説明を足した時点の 21 件は D1 の固定値で、その後に足した登録は `ADDED_AFTER_DESCRIPTIONS`
    で数える（21 件 + D36 の 5 件 + D45 の 4 件 = 30 件）。
    """
    assert len(CONTRACT_DIGESTS_BEFORE_DESCRIPTIONS) == 21
    assert not ADDED_AFTER_DESCRIPTIONS & set(CONTRACT_DIGESTS_BEFORE_DESCRIPTIONS)
    assert len(INITIAL_CATALOG.registrations) == 21 + len(ADDED_AFTER_DESCRIPTIONS)
    assert {(key.component_id, key.version) for key in _keys()} == (
        set(CONTRACT_DIGESTS_BEFORE_DESCRIPTIONS) | ADDED_AFTER_DESCRIPTIONS
    )


@pytest.mark.parametrize("key", _keys(), ids=str)
def test_every_registration_has_a_description(key: ContractKey) -> None:
    """R2: 全登録に説明があり、説明の名前が契約の入力・出力・パラメータと一致する。"""
    contract = INITIAL_CATALOG.registrations[key].contract
    description = _description(contract)
    assert description.name.strip()
    assert description.template.strip()
    assert set(description.inputs) == set(contract.inputs)
    assert set(description.outputs) == set(contract.outputs)
    assert set(description.parameters) == set(contract.parameters)
    for name in description.placeholders:
        assert name in contract.inputs or name in contract.parameters, name
    for text in (
        *description.inputs.values(),
        *description.outputs.values(),
        *description.parameters.values(),
    ):
        assert text.strip()


# --- D1: 説明は指紋に入らない -------------------------------------------------------


@pytest.mark.parametrize("key", _keys(), ids=str)
def test_contract_digests_are_unchanged_by_descriptions(key: ContractKey) -> None:
    """D1: 説明を足した後も、全登録の契約の指紋が足す前と同じ（D30-9 (a)）。

    後から足した登録には「足す前」が無いので、説明を外しても指紋が同じことだけを確かめる。
    """
    contract = INITIAL_CATALOG.registrations[key].contract
    without_description = contract_digest(replace(contract, description=None)).hex
    assert contract_digest(contract).hex == without_description
    expected = CONTRACT_DIGESTS_BEFORE_DESCRIPTIONS.get((key.component_id, key.version))
    if expected is None:
        assert (key.component_id, key.version) in ADDED_AFTER_DESCRIPTIONS
        return
    assert without_description == expected


def test_contracts_that_differ_only_in_description_share_a_digest() -> None:
    """D1: 説明だけが違う 2 つの契約は、等しくはないが指紋は同じ。"""
    contract = extreme.CONTRACT
    reworded = replace(
        contract,
        description=ComponentDescription(
            name="別の言い回し",
            template="{prices} から {lookback} 本で {mode} を取る",
            inputs={"prices": "別の説明"},
            outputs={"level": "別の説明"},
            parameters={"lookback": "別の説明", "mode": "別の説明"},
        ),
    )
    assert reworded != contract
    assert contract_digest(reworded) == contract_digest(contract)


def _strategy_files() -> list[Path]:
    return sorted((CONFIGS / "strategies").glob("*.yaml"))


def test_every_pinned_strategy_file_still_exists() -> None:
    """説明を足す前から在った戦略ファイルは、すべて今も在る（固定値の対象を黙って減らさない）。

    説明を足した後に登録された戦略ファイル（実行器の事前登録など）には「足す前」が無いので、
    固定値の表には足さない（`ADDED_AFTER_DESCRIPTIONS` と同じ扱い）。
    """
    names = {path.name for path in _strategy_files()}
    assert set(STRATEGY_DIGESTS_BEFORE_DESCRIPTIONS) <= names


@pytest.mark.parametrize("name", sorted(STRATEGY_DIGESTS_BEFORE_DESCRIPTIONS))
def test_strategy_digests_are_unchanged_by_descriptions(name: str) -> None:
    """D1: 説明を足す前から在った戦略ファイルの戦略定義のハッシュが、説明を足す前と同じ。"""
    path = CONFIGS / "strategies" / name
    timeframes = dict(load_timeframes(CONFIGS / "calendars/timeframes_v1.yaml"))
    definition = load_strategy_file(path, INITIAL_CATALOG, timeframes)
    assert strategy_digest(definition).hex == STRATEGY_DIGESTS_BEFORE_DESCRIPTIONS[path.name]


# --- 構築時の守り -------------------------------------------------------------------


def _ema_description(**overrides: object) -> ComponentDescription:
    base = _description(ema.CONTRACT)
    fields: dict[str, object] = {
        "name": base.name,
        "template": base.template,
        "inputs": dict(base.inputs),
        "outputs": dict(base.outputs),
        "parameters": dict(base.parameters),
    }
    fields.update(overrides)
    return ComponentDescription(**fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("label", "overrides"),
    [
        ("missing input", {"inputs": {}}),
        ("extra input", {"inputs": {"prices": "a", "volumes": "b"}}),
        ("missing output", {"outputs": {}}),
        ("missing parameter", {"parameters": {"period": "a"}}),
        ("extra parameter", {"parameters": {"period": "a", "window_bars": "b", "x": "c"}}),
    ],
)
def test_the_contract_rejects_descriptions_whose_names_do_not_match(
    label: str, overrides: dict[str, object]
) -> None:
    """説明の名前は契約の入力・出力・パラメータと過不足なく一致しなければならない。"""
    with pytest.raises(KernelValueError, match="must describe exactly"):
        replace(ema.CONTRACT, description=_ema_description(**overrides))


def test_the_contract_rejects_a_placeholder_that_is_neither_input_nor_parameter() -> None:
    """文の型の差し込みは入力かパラメータの名前でなければならない（出力の名前も不可）。"""
    for template in ("{prices} と {unknown}", "{value} の平均"):
        with pytest.raises(KernelValueError, match="neither an input nor a parameter"):
            replace(ema.CONTRACT, description=_ema_description(template=template))


@pytest.mark.parametrize(
    "template",
    ["{} の平均", "{prices!r} の平均", "{prices:>4} の平均", "{prices.x}", "{prices[0]}", "{a"],
)
def test_the_description_rejects_malformed_placeholders(template: str) -> None:
    """差し込みは `{名前}` の形だけを許す。"""
    with pytest.raises(KernelValueError):
        _ema_description(template=template)


@pytest.mark.parametrize("field", ["name", "template"])
def test_the_description_rejects_blank_text(field: str) -> None:
    with pytest.raises(KernelValueError, match="non-empty"):
        _ema_description(**{field: "  "})


def test_the_description_rejects_blank_item_text() -> None:
    with pytest.raises(KernelValueError, match="non-empty"):
        _ema_description(inputs={"prices": ""})


def test_template_placeholders_keeps_order_and_reads_escaped_braces() -> None:
    """差し込みの名前は現れた順に重複なく返す。`{{` `}}` は差し込みではない。"""
    assert template_placeholders("{b} と {a} と {b}（{{固定}}）") == ("b", "a")


def test_the_description_mappings_are_frozen() -> None:
    description = _description(ema.CONTRACT)
    with pytest.raises(TypeError):
        description.inputs["prices"] = "x"  # type: ignore[index]


def test_a_contract_without_description_is_still_valid() -> None:
    """既定は説明なし（D30 仮置き 24）。説明の有無は全登録の試験（R2）が守る。"""
    assert replace(ema.CONTRACT, description=None).description is None
