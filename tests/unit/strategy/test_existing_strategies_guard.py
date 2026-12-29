"""今ある戦略の宣言が変わらないこと（D49 §5.4 の 3、決定 D49-P4。実装 PR 1）。

D45 の専用のテスト（`test_d45_existing_unchanged.py`）の戦略の行を、固定の一覧
（`tests/fixtures/strategy/strategy_pins.txt`）を読む共通のテストにしたもの。部品を足しても、
一覧にある戦略の宣言は 1 つも変わってはならない。

1. 一覧のファイルがすべて在る（固定の対象を黙って減らさない）。
2. 戦略定義のハッシュとコンパイル済みの指紋が、一覧の値と同じ。
3. その戦略が使う登録だけのカタログでコンパイルしても、同じコンパイル済みの指紋になる
   （ほかの登録が増えても、コンパイルの結果は変わらない）。
4. 読み戻しの機械の文が、その戦略が使う登録だけのカタログで作った文と同じ（ほかの登録が
   増えても、読み戻しの文は変わらない）。

値はすべて固定の指紋と文で、成績は読まない。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final

import pytest
import yaml

from odyssey_fx.app.config import load_timeframes
from odyssey_fx.app.config.strategy_file import load_strategy_file
from odyssey_fx.marketdata.domain.timeframe_def import TimeframeDefinition
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ComponentRegistry, ContractKey, build_registry
from odyssey_fx.strategy.compiler.compiled import CompileSucceeded
from odyssey_fx.strategy.compiler.validate import compile_strategy
from odyssey_fx.strategy.declarations.digest import strategy_digest
from tests.fixtures.strategy.component_guard import (
    STRATEGY_PINS,
    StrategyPin,
    kept_row_problems,
    load_strategy_pins,
    parse_strategy_pins,
    read_base_text,
)
from tools.cards.sentences import describe_strategy

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
STRATEGIES: Final = REPO_ROOT / "configs/strategies"
PINS: Final = load_strategy_pins()
STRATEGY_PINS_RELATIVE: Final = STRATEGY_PINS.relative_to(REPO_ROOT).as_posix()


def _timeframes() -> dict[str, TimeframeDefinition]:
    return load_timeframes(REPO_ROOT / "configs/calendars/timeframes_v1.yaml")


def _declaration(pin: StrategyPin) -> dict[str, Any]:
    data = yaml.safe_load((STRATEGIES / pin.file_name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _only_used(declaration: dict[str, Any]) -> ComponentRegistry:
    """その戦略が使う登録だけのカタログ。"""
    used = {
        ContractKey(item["component"], item["component_version"])
        for item in declaration["components"]
    }
    registrations = [INITIAL_CATALOG.get(key) for key in sorted(used, key=str)]
    assert all(item is not None for item in registrations)
    return build_registry(item for item in registrations if item is not None)


def test_the_pinned_list_names_each_file_once() -> None:
    names = [pin.file_name for pin in PINS]
    assert names and len(names) == len(set(names))


def test_the_pinned_strategy_list_keeps_every_row_of_main() -> None:
    """戦略の固定の一覧の今ある行が、main の一覧から変わっていない（PR #506 の仮置き 3 = B）。

    契約の指紋の固定の一覧と同じ比べ（`test_component_guards.py` の
    `test_the_pinned_contract_list_keeps_every_row_of_main`）を当てる。行を足すのは通り、main の
    行の書き換え・削除は落ちる。main を読めないとき・main に一覧が無いときは落ちる。
    """
    base_text = read_base_text(REPO_ROOT, STRATEGY_PINS_RELATIVE)
    base = parse_strategy_pins(base_text, f"main:{STRATEGY_PINS_RELATIVE}")
    assert kept_row_problems(base, PINS) == []


def test_every_pinned_strategy_file_still_exists() -> None:
    """一覧のファイルがすべて在る（一覧に無い新しい宣言は、このテストの対象にしない）。"""
    names = {path.name for path in STRATEGIES.glob("*.yaml")}
    assert {pin.file_name for pin in PINS} <= names


@pytest.mark.parametrize("pin", PINS, ids=lambda pin: pin.file_name)
def test_every_pinned_strategy_keeps_its_digest_and_compiled_identity(pin: StrategyPin) -> None:
    timeframes = _timeframes()
    definition = load_strategy_file(STRATEGIES / pin.file_name, INITIAL_CATALOG, timeframes)
    assert strategy_digest(definition).hex == pin.strategy_digest
    defs = {item.ref: item for item in timeframes.values()}
    now = compile_strategy(definition, INITIAL_CATALOG, defs)
    alone = compile_strategy(definition, _only_used(_declaration(pin)), defs)
    assert isinstance(now, CompileSucceeded) and isinstance(alone, CompileSucceeded)
    assert now.compiled.compiled_ref.digest.hex == pin.compiled_digest
    assert alone.compiled.compiled_ref == now.compiled.compiled_ref


@pytest.mark.parametrize("pin", PINS, ids=lambda pin: pin.file_name)
def test_every_pinned_readback_text_ignores_other_registrations(pin: StrategyPin) -> None:
    declaration = _declaration(pin)
    assert describe_strategy(declaration) == describe_strategy(
        declaration, catalog=_only_used(declaration)
    )
