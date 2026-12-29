"""両方の向きの版を足しても、今ある版と今ある戦略の宣言が 1 つも変わらないこと（D45 §5.1.1、A-1）。

固定値は、版を足す前の main（992d0500）で計算した値である。

1. 今ある 26 件の登録の契約の指紋が、足す前と同じ（新しい版は別の鍵に載るだけ）。
2. 今ある戦略の宣言（基準の宣言を除く `configs/strategies/` の全部）の戦略定義のハッシュが、足す前と
   同じ。全部が、新しい版を除いたカタログでも同じ結果にコンパイルされる（コンパイル済みの指紋が同じ）。
3. 今ある戦略の宣言の読み戻しの機械の文が、新しい版を除いたカタログで作った文と同じ。どれも
   新しい版を使っていない。
4. Voyager Research Engine が発想役と図の書き手のエージェント入力用ディレクトリに入れる部品の一覧
   （`catalog/components.json`）には、新しい 4 つの版が載り、
   今ある登録の行は足す前と同じ数だけある。
   版が載り、今ある登録の行は足す前と同じ数だけある。

値はすべて固定の指紋で、成績は読まない。

D49 §5.4 で、全登録と今ある戦略の宣言に当たる共通の守りのテスト（`test_component_guards.py`・
`test_existing_strategies_guard.py`）を足した。このテストは D45 の版を足したときの検査として
残し、件数だけは数えない（全部の登録の一覧は共通のテストの固定の一覧が守る。通知 6）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

import pytest
import yaml

from odyssey_fx.app.config import load_timeframes
from odyssey_fx.app.config.strategy_file import load_strategy_file
from odyssey_fx.marketdata.domain.timeframe_def import TimeframeDefinition
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ContractKey, build_registry
from odyssey_fx.strategy.compiler.compiled import CompileSucceeded
from odyssey_fx.strategy.compiler.validate import compile_strategy
from odyssey_fx.strategy.declarations.digest import contract_digest, strategy_digest
from tools.cards.sentences import describe_strategy
from tools.ops.research_runner.bundle import catalog_document

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
STRATEGIES: Final = REPO_ROOT / "configs/strategies"

#: D45 で足した版（A-1）。
NEW_KEYS: Final = frozenset(
    {
        ContractKey("extreme_price", 2),
        ContractKey("breakout_trigger", 3),
        ContractKey("level_stop_loss", 3),
        ContractKey("trailing_stop", 2),
    }
)

#: 版を足す前（main 992d0500）の、今ある 26 件の登録の契約の指紋。
CONTRACT_DIGESTS_BEFORE_D45: Final[dict[tuple[str, int], str]] = {
    ("all_conditions", 1): "bb62db97aa8a9b8c1695e0c20c676f8c3b234b718b7240cb5d919c6530500b3f",
    ("any_condition", 1): "79ba3805acb7cad55988ad06efb5aed0528229376e40304b14de27bd104d7171",
    ("atr", 1): "e6e2474ee7349b23eb758ba66c98e0400016f43b4c91b6c5177d6649d6a0ce05",
    ("breakout_trigger", 1): "76e65490f12e00dfdf68056496430d3a0b9c61fc3c3b3c1e5d22b2df223da06c",
    ("breakout_trigger", 2): "04138c9a4e24135d1cec14b50cb9bcfaea0242abb3d528a3a27a9981c7d51602",
    ("buffered_level", 1): "be2f77e4b6342a21977f008ac466279f5be42c21b2951e770ba688be4d7a162c",
    ("condition_filter", 1): "42ae04f54d9adb76ed2d4463ea55d8aa31f1ebd446f562fba9b217156c9db546",
    ("condition_transition", 1): "03a81943adb7b6d75a23897ef586b635188071c7f2911f0ac2736f29eaa50c86",
    ("constant_condition", 1): "574b0434d3c553d77dcbc7e80274765af9e9ca8b531b4d83bb16f27cf84e08b2",
    ("dow_trend", 1): "93c794c75d5c3d17c8019e36823b155efbe6164f3e93b1269e468ee933fae585",
    ("ema", 1): "12f9740b2aa727dfef20281856ab02006575064fa83e46f1df6380d14a271fdd",
    ("ema", 2): "2ef95e8a03be9f4582e4b0b304a1cc5b60849cfacbb260f1a8bc27245e5fbfc7",
    ("extreme_price", 1): "7797316b12095ded6d1564bc9752983dc902043a3d078838d506e11c188bad1d",
    ("fib_retracement", 1): "b23c48b5ead4cb9e24f7ceb7f4c8b5e984ec95034da6e4965ad8c7a928eee21f",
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
    ("swing_points", 1): "fa8d9cb15f0bf6af10ca60b4b57761257b208c6605a3cd43d1dc467bcbf650b8",
    ("trailing_stop", 1): "630afcacc5bfe66795fd189604d924f1e06f51e41d31c78a6874a366632b127c",
    ("trailing_stop_with_exit", 1): (
        "a4f3e8165c647de201f2de642873c26e8bdb22a629c3fe0f4c82b4b7ea6fea40"
    ),
}

#: 版を足す前（main 992d0500）の、今ある戦略の宣言の戦略定義のハッシュ。
STRATEGY_DIGESTS_BEFORE_D45: Final[dict[str, str]] = {
    "c_a20261125_channel_trail_long_gbpjpy_v1.yaml": (
        "6290cdc3a2ed63abf60a7fb41327a5913cfe4fc0e26a6101908b004a1c220d44"
    ),
    "c_a20261125_downtrend_break_trail_audusd_v1.yaml": (
        "c30d97c2de2683db4933dc7582a13e90a08ddee96a21fc19b32876c2983bce81"
    ),
    "c_a20261125_uptrend_low_reclaim_eurjpy_v1.yaml": (
        "668cebb93ff79bfb9b26848beb47a49f43fac470a62034db6cf97e6d1c93582a"
    ),
    "c_a20261213_channel_atr_trail_usdjpy_v1.yaml": (
        "adf8ad621b3532b321459fc2df4cc0af4020043b02b89bff51b853189adbc5e9"
    ),
    "c_a20261215_channel_band_trail_gbpusd_v1.yaml": (
        "d8aec3a796107b05d4156cff6de85246d70fc48720756ea03486e4985fa4f8a6"
    ),
    "c_a20261215_channel_ema_hold_exit_usdchf_v1.yaml": (
        "8770314056479142bcd724e2c192d0d0eb4df8d709b32754eb814f638f382aaa"
    ),
    "c_a20261215_h4_dow_channel_eurjpy_v1.yaml": (
        "0396c91d26cf6d0fed1c1769d0b137c5dd3904ac549b91decf0a7a6d56115a6d"
    ),
    "c_a20261215_h4_dow_swing_break_eurusd_v1.yaml": (
        "e4242bae595f3fe0114db050f2956a15a79f98ea514975ce27188b3a99cd7d9f"
    ),
    "c_a20261215_keltner_break_trail_gbpjpy_v1.yaml": (
        "56234a7d5e9ea22e343621d13b2efdc330e2b9dfca02c9de882dda45848e9a4c"
    ),
    "c_a20261215_keltner_low_revert_eurusd_v1.yaml": (
        "f3b2492ecbf5d876e039b3b7794b79159116db12f028281ba77c16de5fa88dc6"
    ),
    "c_a20261215_vol_expand_channel_audjpy_v1.yaml": (
        "24113da83d3b850d5d57e7edd8c60a99c1a3c1a7e4f33b162f4f9209117ee8e3"
    ),
    "c_h20261117_daily_up_dip_turn_usdjpy_v1.yaml": (
        "008906464109b298c8be616121c2e1b41df34c35aac9eac1eb3079ca4d58a746"
    ),
    "c_h20261204_h4_dow_fib_pullback_2_eurjpy_v1.yaml": (
        "a81d156ebd30df80afcd45c10110b71aff56fcb350f136076d40649cea9c94d7"
    ),
    "c_h20261204_h4_dow_fib_pullback_3_gbpjpy_v1.yaml": (
        "26981d9cd1b58d52f857587bd3744406da39445ffe12313e13fdb5c2e482901d"
    ),
    "c_h20261204_h4_dow_fib_pullback_4_audusd_v1.yaml": (
        "3d5387171f63a8770cd39b8f65603fb21482191bb20befd1840142bc6f973b9e"
    ),
    "c_h20261204_h4_dow_fib_pullback_usdjpy_v1.yaml": (
        "c12e0f70dc0732a9b97cf5742ea7e2c8793b67bb43aa998ee85e5130569d7fe7"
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
    "strategy_a_eurusd_v1.yaml": (
        "37993bd9df7f87743a8958ab4e25c1e2205ece0afe966132b568ccd04ce3b2a3"
    ),
    "strategy_a_v1.yaml": ("bbc67fa473b5bdea63aed29f0001740817d137929727fbe17cf91222f57f5eab"),
    "strategy_b_eurusd_v1.yaml": (
        "a5420b566265534416a2f678ad1514ace0a2645ce2057107811c88db4ea4f2f2"
    ),
    "strategy_b_v1.yaml": ("faad0dc3f1c15bc6f7792576139fbeaf849d16ca03e066217e57644bb470c6a4"),
}

#: 新しい版を除いたカタログ（足す前と同じ登録の表）。
WITHOUT_D45: Final = build_registry(
    registration
    for key, registration in INITIAL_CATALOG.registrations.items()
    if key not in NEW_KEYS
)


def _timeframes() -> dict[str, TimeframeDefinition]:
    return load_timeframes(REPO_ROOT / "configs/calendars/timeframes_v1.yaml")


def test_the_catalog_is_the_old_table_plus_the_four_new_versions() -> None:
    """件数は数えない。全部の登録の一覧は契約の指紋の固定の一覧が守る（D49 §5.4 の 2・通知 6）。"""
    old = {ContractKey(name, version) for name, version in CONTRACT_DIGESTS_BEFORE_D45}
    assert set(INITIAL_CATALOG.registrations) >= old | NEW_KEYS
    assert not old & NEW_KEYS


@pytest.mark.parametrize("key", sorted(CONTRACT_DIGESTS_BEFORE_D45), ids=str)
def test_every_existing_contract_keeps_its_digest(key: tuple[str, int]) -> None:
    contract = INITIAL_CATALOG.registrations[ContractKey(*key)].contract
    assert contract_digest(contract).hex == CONTRACT_DIGESTS_BEFORE_D45[key]


def test_every_existing_strategy_file_is_pinned() -> None:
    """基準の宣言のほかに戦略の宣言が増えたら、この表に足す（黙って対象を減らさない）。"""
    names = {path.name for path in STRATEGIES.glob("*.yaml")}
    existing = {name for name in names if not name.startswith("baseline_")}
    assert set(STRATEGY_DIGESTS_BEFORE_D45) <= existing


@pytest.mark.parametrize("name", sorted(STRATEGY_DIGESTS_BEFORE_D45))
def test_every_existing_strategy_keeps_its_digest_and_compiled_identity(name: str) -> None:
    timeframes = _timeframes()
    definition = load_strategy_file(STRATEGIES / name, INITIAL_CATALOG, timeframes)
    assert strategy_digest(definition).hex == STRATEGY_DIGESTS_BEFORE_D45[name]
    defs = {item.ref: item for item in timeframes.values()}
    now = compile_strategy(definition, INITIAL_CATALOG, defs)
    before = compile_strategy(definition, WITHOUT_D45, defs)
    assert isinstance(now, CompileSucceeded) and isinstance(before, CompileSucceeded)
    assert now.compiled.compiled_ref == before.compiled.compiled_ref


@pytest.mark.parametrize("name", sorted(STRATEGY_DIGESTS_BEFORE_D45))
def test_every_existing_readback_text_is_unchanged(name: str) -> None:
    strategy = yaml.safe_load((STRATEGIES / name).read_text(encoding="utf-8"))
    used = {
        ContractKey(item["component"], item["component_version"]) for item in strategy["components"]
    }
    assert not used & NEW_KEYS
    text = describe_strategy(strategy)
    assert text == describe_strategy(strategy, catalog=WITHOUT_D45)
    assert text.side != "買いと売り"


def test_the_bundle_catalog_lists_the_new_versions_next_to_the_old_rows() -> None:
    """件数は数えない。エージェント入力用ディレクトリの一覧に全登録が 1 行ずつ載ることは、
    共通の守りのテスト
    （`test_component_guards.py`）が確かめる（D49 §5.4・通知 6）。"""
    document = json.loads(catalog_document())
    rows = {(item["name"], item["version"]) for item in document["components"]}
    assert len(document["components"]) == len(rows)
    assert {(key.component_id, key.version) for key in NEW_KEYS} <= rows
    assert set(CONTRACT_DIGESTS_BEFORE_D45) <= rows
