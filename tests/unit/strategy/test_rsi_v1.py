"""RSI `rsi` v1 の手計算と性質（仕様票 `docs/components/rsi_v1.md`）。

手計算の値は仕様票の第10節（人工の例）をそのまま使う。先読み・決定論・NumPy・契約の指紋は、全登録に
当たる共通の守りのテスト（`test_component_guards.py`）が見る。
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price, decimal_from_int, decimal_from_str
from odyssey_fx.strategy.catalog.features import rsi
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.compiler.compiled import (
    CompileFailed,
    CompileRejection,
    CompileSucceeded,
    ResolvedMarketSource,
)
from odyssey_fx.strategy.compiler.validate import compile_strategy
from odyssey_fx.strategy.declarations.datatypes import RATIO_V1
from odyssey_fx.strategy.declarations.missing import SkipEvaluation
from odyssey_fx.strategy.declarations.read_spec import BarsWindow, HistoryWindow, ParameterRef
from odyssey_fx.strategy.declarations.refs import MarketDataField
from odyssey_fx.strategy.runtime.requests import ResolvedInputs, ValueSample, ValueWindow
from tests.fixtures.strategy.component_guard import bar_end, int_param
from tests.fixtures.strategy.indicator_strategies import rsi_filter_strategy
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES, TIMEFRAMES

SOURCE = ResolvedMarketSource(SIGNAL_SERIES, MarketDataField.CLOSE)


def _rsi(prices: list[Decimal], period: int, window_bars: int | None = None) -> Decimal:
    window = ValueWindow(
        samples=tuple(
            ValueSample(payload=Price(price), source=SOURCE, freshness_time=bar_end(index))
            for index, price in enumerate(prices)
        )
    )
    result = rsi.evaluate(
        ResolvedInputs(by_name={"prices": (window,)}),
        {
            "period": int_param("period", period),
            "window_bars": int_param("window_bars", window_bars or len(prices)),
        },
    )
    assert result.new_state is None
    assert set(result.outputs) == {"value"}
    value = result.outputs["value"]
    assert isinstance(value, Decimal)
    return value


def _decimals(*texts: str) -> list[Decimal]:
    return [decimal_from_str(text) for text in texts]


@pytest.mark.parametrize(
    ("window", "expected"),
    [
        pytest.param(
            ("1.00", "1.02", "1.01", "1.04"), "88.88888888888888888888888889", id="1_mixed"
        ),
        pytest.param(("1.02", "1.01", "1.04", "1.02"), "37.5", id="2_next_bar"),
        pytest.param(("1.00", "1.01", "1.02", "1.03"), "100", id="3_only_up"),
        pytest.param(("1.03", "1.02", "1.01", "1.00"), "0", id="4_only_down"),
        pytest.param(("1.00", "1.00", "1.00", "1.00"), "50", id="5_flat"),
    ],
)
def test_the_value_matches_the_hand_computed_examples(
    window: tuple[str, ...], expected: str
) -> None:
    """仕様票 第10節の例 1〜5（期間 2・窓 4 本）。"""
    assert _rsi(_decimals(*window), 2) == decimal_from_str(expected)


_PRICES = st.decimals(min_value="50.000", max_value="200.000", places=3)
_WINDOWS = st.lists(_PRICES, min_size=4, max_size=60)


@given(prices=_WINDOWS, data=st.data())
def test_the_value_stays_between_zero_and_one_hundred(
    prices: list[Decimal], data: st.DataObject
) -> None:
    """仕様票 第5節: 桁の丸めがあっても 0〜100 の外に出ない。"""
    period = data.draw(st.integers(min_value=2, max_value=len(prices) // 2))
    assert 0 <= _rsi(prices, period) <= 100


@given(prices=_WINDOWS)
def test_mirrored_prices_give_the_mirrored_value(prices: list[Decimal]) -> None:
    """値上がりと値下がりを入れ替えると、合わせて 100 になる（桁の丸めの分だけの差は許す）。"""
    mirrored = [decimal_from_int(300) - price for price in prices]
    period = len(prices) // 2
    total = _rsi(prices, period) + _rsi(mirrored, period)
    if len(set(prices)) == 1:
        assert total == 100
    assert abs(total - 100) < decimal_from_str("0.00000000000000000001")


@pytest.mark.parametrize(("period", "window_bars"), [(2, 4), (500, 2000)])
def test_a_flat_window_gives_fifty_at_both_ends_of_the_range(period: int, window_bars: int) -> None:
    assert _rsi(_decimals("150.123") * window_bars, period) == 50


def test_rounding_can_move_a_value_off_an_exact_line_by_the_last_digit() -> None:
    """仕様票 第7節の注意 1: 数式ではちょうど 70 の窓が、最後の桁だけ 70 を超える。"""
    window = _decimals("1.00", "1.07", "1.04", "1.04", "1.04", "1.04")
    assert _rsi(window, 3) == decimal_from_str("70.00000000000000000000000002")


def test_a_very_old_fall_can_round_away_and_give_exactly_one_hundred() -> None:
    """仕様票 第7節の注意 2: 値下がりが 1 度あっても、とても古ければ 100 ちょうどになる。"""
    start = decimal_from_str("1.00")
    step = decimal_from_str("0.01")
    window = [start + step, start, *(start + step * index for index in range(1, 199))]
    assert _rsi(window, 2) == 100
    assert _rsi(window[:20], 2) < 100


@pytest.mark.parametrize("length", [3, 5])
def test_a_window_of_another_length_is_a_component_failure(length: int) -> None:
    """仕様票 第7節: 宣言と読んだ履歴の食い違いは、欠損に読み替えず部品の失敗にする。"""
    with pytest.raises(KernelValueError, match="expected 4 bars"):
        _rsi(_decimals("1.00") * length, 2, window_bars=4)


def test_a_window_shorter_than_two_periods_is_a_component_failure() -> None:
    with pytest.raises(KernelValueError, match="window_bars >= 2"):
        _rsi(_decimals("1.00") * 5, 3)


def test_the_contract_follows_the_spec_sheet() -> None:
    """仕様票 第4節〜第6節・第8節: 今の足を含む窓、比率の出力、省ける値は無い。"""
    assert rsi.CONTRACT.inputs["prices"].read_spec == HistoryWindow(
        window=BarsWindow(ParameterRef("window_bars")),
        max_age=None,
        on_missing=SkipEvaluation(),
        exclude_latest_bars=0,
    )
    assert rsi.CONTRACT.outputs["value"].data_type == RATIO_V1
    assert rsi.CONTRACT.state_spec is None
    assert all(spec.default is None for spec in rsi.CONTRACT.parameters.values())


@pytest.mark.parametrize(("period", "window_bars"), [(2, 4), (500, 1000), (500, 2000)])
def test_the_compiler_accepts_both_ends_of_the_ranges(period: int, window_bars: int) -> None:
    definition = rsi_filter_strategy(period=period, window_bars=window_bars)
    outcome = compile_strategy(definition, INITIAL_CATALOG, TIMEFRAMES)
    assert isinstance(outcome, CompileSucceeded), outcome


@pytest.mark.parametrize(
    ("period", "window_bars"),
    [
        pytest.param(1, 4, id="period_too_small"),
        pytest.param(501, 2000, id="period_too_large"),
        pytest.param(2, 2001, id="window_too_large"),
        pytest.param(14, 27, id="window_under_two_periods"),
    ],
)
def test_the_compiler_rejects_values_outside_the_ranges(period: int, window_bars: int) -> None:
    definition = rsi_filter_strategy(period=period, window_bars=window_bars)
    outcome = compile_strategy(definition, INITIAL_CATALOG, TIMEFRAMES)
    assert isinstance(outcome, CompileFailed)
    assert [error.rejection for error in outcome.errors] == [CompileRejection.PARAMETER_INVALID]
