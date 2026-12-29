"""単純移動平均 `sma` v1 の手計算と性質（仕様票 `docs/components/sma_v1.md`）。

手計算の値は仕様票の第10節（人工の例）をそのまま使う。先読み・決定論・NumPy・契約の指紋は、全登録に
当たる共通の守りのテスト（`test_component_guards.py`）が見る。
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price, decimal_from_str
from odyssey_fx.strategy.catalog.features import sma
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.compiler.compiled import (
    CompileFailed,
    CompileRejection,
    CompileSucceeded,
    ResolvedMarketSource,
)
from odyssey_fx.strategy.compiler.validate import compile_strategy
from odyssey_fx.strategy.declarations.missing import SkipEvaluation
from odyssey_fx.strategy.declarations.read_spec import BarsWindow, HistoryWindow, ParameterRef
from odyssey_fx.strategy.declarations.refs import MarketDataField
from odyssey_fx.strategy.runtime.requests import ResolvedInputs, ValueSample, ValueWindow
from tests.fixtures.strategy.component_guard import bar_end, int_param
from tests.fixtures.strategy.indicator_strategies import sma_strategy
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES, TIMEFRAMES

SOURCE = ResolvedMarketSource(SIGNAL_SERIES, MarketDataField.CLOSE)


def _sma(prices: list[Decimal], period: int) -> Decimal:
    window = ValueWindow(
        samples=tuple(
            ValueSample(payload=Price(price), source=SOURCE, freshness_time=bar_end(index))
            for index, price in enumerate(prices)
        )
    )
    result = sma.evaluate(
        ResolvedInputs(by_name={"prices": (window,)}), {"period": int_param("period", period)}
    )
    assert result.new_state is None
    assert set(result.outputs) == {"value"}
    value = result.outputs["value"]
    assert isinstance(value, Price)
    return value.value


def _decimals(*texts: str) -> list[Decimal]:
    return [decimal_from_str(text) for text in texts]


@pytest.mark.parametrize(
    ("window", "expected"),
    [
        (("1.00", "1.02", "1.04"), "1.02"),
        (("1.02", "1.04", "1.09"), "1.05"),
        # 割り切れない例: 有効桁 28 で、価格の刻みに丸めない
        (("1.00", "1.00", "1.01"), "1.003333333333333333333333333"),
    ],
)
def test_the_average_matches_the_hand_computed_examples(
    window: tuple[str, ...], expected: str
) -> None:
    """仕様票 第10節。"""
    assert _sma(_decimals(*window), 3) == decimal_from_str(expected)


def test_the_inexact_example_has_28_significant_digits() -> None:
    assert len(_sma(_decimals("1.00", "1.00", "1.01"), 3).as_tuple().digits) == 28


_PRICES = st.decimals(min_value="50.000", max_value="200.000", places=3)


@given(prices=st.lists(_PRICES, min_size=2, max_size=60))
def test_the_average_stays_between_the_lowest_and_the_highest_price(prices: list[Decimal]) -> None:
    assert min(prices) <= _sma(prices, len(prices)) <= max(prices)


@given(prices=st.lists(_PRICES, min_size=2, max_size=60))
def test_every_bar_has_the_same_weight(prices: list[Decimal]) -> None:
    """同じ重みで数えるので、窓の中の並びを逆にしても同じ値になる（指数移動平均との違い）。"""
    assert _sma(prices, len(prices)) == _sma(prices[::-1], len(prices))


@pytest.mark.parametrize("period", [2, 500])
def test_a_flat_window_gives_the_price_itself_at_both_ends_of_the_range(period: int) -> None:
    assert _sma(_decimals("150.123") * period, period) == decimal_from_str("150.123")


@pytest.mark.parametrize("length", [2, 4])
def test_a_window_of_another_length_is_a_component_failure(length: int) -> None:
    """仕様票 第7節: 宣言と読んだ履歴の食い違いは、欠損に読み替えず部品の失敗にする。"""
    with pytest.raises(KernelValueError, match="expected 3 bars"):
        _sma(_decimals("1.00") * length, 3)


def test_the_window_includes_the_bar_that_just_closed_and_skips_when_short() -> None:
    """仕様票 第4節・第8節: いま確定した足を含む `period` 本。そろわない回は見送る。"""
    spec = sma.CONTRACT.inputs["prices"].read_spec
    assert spec == HistoryWindow(
        window=BarsWindow(ParameterRef("period")),
        max_age=None,
        on_missing=SkipEvaluation(),
        exclude_latest_bars=0,
    )
    assert sma.CONTRACT.state_spec is None
    assert sma.CONTRACT.parameters["period"].default is None


@pytest.mark.parametrize("period", [2, 500])
def test_the_compiler_accepts_both_ends_of_the_period_range(period: int) -> None:
    outcome = compile_strategy(sma_strategy(period=period), INITIAL_CATALOG, TIMEFRAMES)
    assert isinstance(outcome, CompileSucceeded), outcome


@pytest.mark.parametrize("period", [1, 501])
def test_the_compiler_rejects_periods_outside_the_range(period: int) -> None:
    outcome = compile_strategy(sma_strategy(period=period), INITIAL_CATALOG, TIMEFRAMES)
    assert isinstance(outcome, CompileFailed)
    assert [error.rejection for error in outcome.errors] == [CompileRejection.PARAMETER_INVALID]
