"""ボリンジャーバンド `bollinger_bands` v1 の手計算と性質。

手計算の値は仕様票 `docs/components/bollinger_bands_v1.md` の第10節（人工の例）をそのまま使う。
先読み・決定論・NumPy・契約の指紋は、全登録に当たる共通の守りのテスト（`test_component_guards.py`）が
見る。
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price, decimal_from_str
from odyssey_fx.strategy.catalog.features import bollinger_bands, sma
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
from tests.fixtures.strategy.component_guard import bar_end, int_param, ratio_param
from tests.fixtures.strategy.indicator_strategies import lower_band_strategy
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES, TIMEFRAMES

SOURCE = ResolvedMarketSource(SIGNAL_SERIES, MarketDataField.CLOSE)


def _inputs(prices: list[Decimal]) -> ResolvedInputs:
    window = ValueWindow(
        samples=tuple(
            ValueSample(payload=Price(price), source=SOURCE, freshness_time=bar_end(index))
            for index, price in enumerate(prices)
        )
    )
    return ResolvedInputs(by_name={"prices": (window,)})


def _bands(
    prices: list[Decimal], period: int, multiplier: str = "2.0"
) -> tuple[Decimal, Decimal, Decimal]:
    """真ん中・上・下の線。"""
    result = bollinger_bands.evaluate(
        _inputs(prices),
        {
            "period": int_param("period", period),
            "multiplier": ratio_param("multiplier", multiplier),
        },
    )
    assert result.new_state is None
    assert set(result.outputs) == {"middle", "upper", "lower"}
    values = []
    for name in ("middle", "upper", "lower"):
        line = result.outputs[name]
        assert isinstance(line, Price)
        values.append(line.value)
    middle, upper, lower = values
    return middle, upper, lower


def _decimals(*texts: str) -> list[Decimal]:
    return [decimal_from_str(text) for text in texts]


@pytest.mark.parametrize(
    ("window", "middle", "upper", "lower"),
    [
        pytest.param(
            ("1.02", "1.04", "1.04", "1.04", "1.05", "1.05", "1.07", "1.09"),
            "1.05",
            "1.09",
            "1.01",
            id="1_exact",
        ),
        pytest.param(
            ("1.00", "1.02", "1.04"),
            "1.02",
            "1.052659863237109041309297121",
            "0.9873401367628909586907028790",
            id="2_inexact",
        ),
        pytest.param(("1.05", "1.05", "1.05"), "1.05", "1.05", "1.05", id="3_flat"),
        pytest.param(
            ("1.10", "1.10", "1.10", "1.10", "1.00"), "1.08", "1.16", "1.00", id="4_short_period"
        ),
    ],
)
def test_the_bands_match_the_hand_computed_examples(
    window: tuple[str, ...], middle: str, upper: str, lower: str
) -> None:
    """仕様票 第10節の例 1〜4（倍率 2.0。標準偏差は本数で割る形）。"""
    assert _bands(_decimals(*window), len(window)) == (
        decimal_from_str(middle),
        decimal_from_str(upper),
        decimal_from_str(lower),
    )


def test_the_inexact_example_has_28_significant_digits() -> None:
    _, upper, lower = _bands(_decimals("1.00", "1.02", "1.04"), 3)
    assert len(upper.as_tuple().digits) == 28
    assert len(lower.as_tuple().digits) == 28


_PRICES = st.decimals(min_value="100.000", max_value="110.000", places=3)
_WINDOWS = st.lists(_PRICES, min_size=2, max_size=60)


@given(prices=_WINDOWS)
def test_the_middle_line_equals_the_simple_moving_average(prices: list[Decimal]) -> None:
    """仕様票 第12節（`sma_v1.md` も同じ）: 真ん中の線は同じ期間の単純移動平均と同じ値。"""
    average = sma.evaluate(_inputs(prices), {"period": int_param("period", len(prices))})
    assert Price(_bands(prices, len(prices))[0]) == average.outputs["value"]


@given(prices=_WINDOWS)
def test_the_lines_are_ordered_and_a_larger_multiplier_never_narrows_them(
    prices: list[Decimal],
) -> None:
    middle, upper, lower = _bands(prices, len(prices), "1.0")
    _, wide_upper, wide_lower = _bands(prices, len(prices), "2.0")
    assert wide_lower <= lower <= middle <= upper <= wide_upper


@given(prices=st.lists(_PRICES, min_size=2, max_size=5))
def test_with_multiplier_two_no_price_leaves_the_bands_up_to_five_bars(
    prices: list[Decimal],
) -> None:
    """仕様票 第6節の最後の点: 倍率 2.0 で 5 本以下なら、窓の価格は線の外に出ない。"""
    _, upper, lower = _bands(prices, len(prices))
    assert lower <= min(prices)
    assert max(prices) <= upper


def test_with_multiplier_two_a_price_can_leave_the_bands_at_six_bars() -> None:
    prices = _decimals("1.10", "1.10", "1.10", "1.10", "1.10", "1.00")
    _, _, lower = _bands(prices, 6)
    assert prices[-1] < lower


def test_rounding_can_leave_a_price_outside_in_the_last_digit_at_the_exact_period() -> None:
    """仕様票 第6節の注意: 期間がちょうど 倍率² + 1 本のとき、丸めで最後の桁だけ外に出ることがある。

    100.503 が 16 本と 99.828。丸めが無ければ、下の線はちょうど 99.828 になる。
    """
    _, _, lower = _bands(_decimals(*["100.503"] * 16, "99.828"), 17, "4.0")
    assert lower == decimal_from_str("99.82800000000000000000000004")


@pytest.mark.parametrize("period", [2, 500])
def test_a_flat_window_gives_three_equal_lines_at_both_ends_of_the_range(period: int) -> None:
    price = decimal_from_str("150.123")
    assert _bands([price] * period, period, "10") == (price, price, price)


def test_a_lower_line_at_or_below_zero_is_a_component_failure() -> None:
    """仕様票 第7節: 平均 1.05・標準偏差 0.95 の 2 倍で下の線が負になる。価格の型が拒否する。"""
    with pytest.raises(KernelValueError):
        _bands(_decimals("0.10", "2.00"), 2)


@pytest.mark.parametrize("length", [2, 4])
def test_a_window_of_another_length_is_a_component_failure(length: int) -> None:
    """仕様票 第7節: 宣言と読んだ履歴の食い違いは、欠損に読み替えず部品の失敗にする。"""
    with pytest.raises(KernelValueError, match="expected 3 bars"):
        _bands(_decimals("1.00") * length, 3)


def test_the_window_includes_the_bar_that_just_closed_and_skips_when_short() -> None:
    """仕様票 第4節・第8節: いま確定した足を含む `period` 本。そろわない回は見送る。"""
    contract = bollinger_bands.CONTRACT
    assert contract.inputs["prices"].read_spec == HistoryWindow(
        window=BarsWindow(ParameterRef("period")),
        max_age=None,
        on_missing=SkipEvaluation(),
        exclude_latest_bars=0,
    )
    assert contract.state_spec is None
    assert all(spec.default is None for spec in contract.parameters.values())


@pytest.mark.parametrize(("period", "multiplier"), [(2, 0.1), (500, 10.0)])
def test_the_compiler_accepts_both_ends_of_the_ranges(period: int, multiplier: float) -> None:
    outcome = compile_strategy(
        lower_band_strategy(period=period, multiplier=multiplier), INITIAL_CATALOG, TIMEFRAMES
    )
    assert isinstance(outcome, CompileSucceeded), outcome


@pytest.mark.parametrize(
    ("period", "multiplier"), [(1, 2.0), (501, 2.0), (20, 0.0), (20, -1.0), (20, 10.5)]
)
def test_the_compiler_rejects_parameters_outside_the_ranges(period: int, multiplier: float) -> None:
    outcome = compile_strategy(
        lower_band_strategy(period=period, multiplier=multiplier), INITIAL_CATALOG, TIMEFRAMES
    )
    assert isinstance(outcome, CompileFailed)
    assert [error.rejection for error in outcome.errors] == [CompileRejection.PARAMETER_INVALID]
