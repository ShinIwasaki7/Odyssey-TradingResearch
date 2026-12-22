"""RSI（相対力指数）`rsi` v1（契約の正本は仕様票 `docs/components/rsi_v1.md`。D49 の速い道）。

    d_i = x_i − x_(i−1)、 u_i = max(d_i, 0)、 v_i = max(−d_i, 0)
    出発点: 最初の n 個の単純平均 U・V                 （n = period）
    更新:   U = (U × (n − 1) + u_i) ÷ n、 V も同じ    （Wilder の平滑）
    value = 100 × U ÷ (U + V)                           （U + V = 0 なら 50）

値は 0 以上 100 以下の比率（`ratio@v1`）。窓は、評価を起こした**いま確定した足を含む**直近
`window_bars` 本（`exclude_latest_bars=0`。指数移動平均 `ema`・ATR と同じ読み方）。窓がそろわない
回は評価を見送る（`SkipEvaluation`）。状態を持たず、毎回の答えは窓だけで決まる。

**数値**: 10 進数（`kernel_context()`、有効桁 28・`ROUND_HALF_EVEN`）で計算し、丸めない。NumPy を
使わない。`100 − 100 ÷ (1 + U ÷ V)` と数式として同じだが、`V = 0` でも 0 で割らない形にしてある。

**パラメータどうしの関係**: `window_bars >= 2 * period`（`ema`・`atr` と同じ関係を使う）。
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import localcontext

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import decimal_from_int, kernel_context
from odyssey_fx.strategy.catalog.features.ema import window_covers_two_periods
from odyssey_fx.strategy.catalog.inputs import (
    ResolvedInputsView,
    ResolvedParameterView,
    int_parameter,
    price_window,
)
from odyssey_fx.strategy.catalog.registry import (
    ComponentOutputs,
    ComponentRegistration,
    ParameterConstraint,
    StatelessImplementation,
    declared_implementation_ref,
)
from odyssey_fx.strategy.declarations.contract import ComponentContract
from odyssey_fx.strategy.declarations.datatypes import PRICE_V1, RATIO_V1
from odyssey_fx.strategy.declarations.description import ComponentDescription
from odyssey_fx.strategy.declarations.evaluation import AllowedBarClose, EvaluationSpec
from odyssey_fx.strategy.declarations.missing import SkipEvaluation
from odyssey_fx.strategy.declarations.read_spec import BarsWindow, HistoryWindow, ParameterRef
from odyssey_fx.strategy.declarations.specs import (
    InputArity,
    InputSpec,
    NumericBounds,
    OutputSpec,
    ParameterSpec,
    ParameterType,
    PortKind,
    UnitRef,
)
from odyssey_fx.strategy.declarations.temporal import TemporalConstraints

__all__ = ["CONTRACT", "IMPLEMENTATION_REF", "PARAMETER_CONSTRAINT", "REGISTRATION", "evaluate"]

IMPLEMENTATION_REF = declared_implementation_ref("rsi", 1)

#: 登録が持つパラメータどうしの関係（仕様票 第6節。`ema`・`atr` と同じ関係）。
PARAMETER_CONSTRAINT = ParameterConstraint(
    reads=("window_bars", "period"),
    check=window_covers_two_periods,
    message=(
        "最初の平均を作る period 個の値動きのあとに平滑化する足が足りない"
        "（window_bars >= 2 * period）"
    ),
)

CONTRACT = ComponentContract(
    component_id="rsi",
    version=1,
    implementation_ref=IMPLEMENTATION_REF,
    inputs={
        "prices": InputSpec(
            data_type=PRICE_V1,
            kind=PortKind.VALUE,
            arity=InputArity(min_count=1, max_count=1),
            read_spec=HistoryWindow(
                window=BarsWindow(ParameterRef("window_bars")),
                max_age=None,
                on_missing=SkipEvaluation(),
                exclude_latest_bars=0,
            ),
        )
    },
    outputs={
        "value": OutputSpec(
            data_type=RATIO_V1,
            kind=PortKind.VALUE,
            reference_schema={},
            retrigger_mode=None,
        )
    },
    parameters={
        "period": ParameterSpec(
            value_type=ParameterType.INT,
            unit=UnitRef.BARS,
            bounds=NumericBounds(minimum=2, maximum=500),
        ),
        "window_bars": ParameterSpec(
            value_type=ParameterType.INT,
            unit=UnitRef.BARS,
            bounds=NumericBounds(minimum=4, maximum=2000),
        ),
    },
    evaluation_spec=EvaluationSpec(allowed=(AllowedBarClose(timeframes=None),), fixed=False),
    state_spec=None,
    temporal_constraints=TemporalConstraints(warmup=None, alignment=()),
    description=ComponentDescription(
        name="RSI",
        template="{prices} の RSI（期間 {period} 本、直近 {window_bars} 本から計算）",
        inputs={
            "prices": (
                "値上がりと値下がりの勢いを比べる価格の系列。普通は終値。いま確定した足を含む"
                "（window_bars 本の足がそろわないときはその回を見送る）"
            )
        },
        outputs={
            "value": (
                "RSI の値（0〜100）。値下がりが無ければ 100、値上がりが無ければ 0、"
                "価格がまったく動かなければ 50"
            )
        },
        parameters={
            "period": (
                "値上がりと値下がりの平均の期間（足の本数。2〜500、目安は 14）。"
                "平均の取り方は Wilder の平滑"
            ),
            "window_bars": (
                "計算に使う足の本数（4〜2000、目安は 140）。古い側の period 個の値動きの"
                "単純平均から始め、残りの足でならしていく。period の 2 倍以上が要る"
            ),
        },
    ),
)


def evaluate(
    inputs: ResolvedInputsView, parameters: Mapping[str, ResolvedParameterView]
) -> ComponentOutputs:
    """窓の値動きを値上がりと値下がりに分けて平滑し、比を 0〜100 で出す（仕様票 第7節）。

    窓の本数が `window_bars` と違えば、宣言と実際に読んだ履歴が食い違っているので部品の失敗にする。
    """
    prices = price_window(inputs, "prices")
    period = int_parameter(parameters, "period")
    window_bars = int_parameter(parameters, "window_bars")
    if len(prices) != window_bars:
        raise KernelValueError(
            f"rsi expected {window_bars} bars from its history window, got {len(prices)}"
        )
    if window_bars < 2 * period:
        raise KernelValueError(
            f"rsi needs window_bars >= 2 * period, got window_bars={window_bars}, period={period}"
        )
    values = [price.value for price in prices]
    with localcontext(kernel_context()):
        zero = decimal_from_int(0)
        count = decimal_from_int(period)
        keep = decimal_from_int(period - 1)
        changes = [new - old for old, new in zip(values, values[1:], strict=False)]
        gains = [max(change, zero) for change in changes]
        losses = [max(-change, zero) for change in changes]
        up = sum(gains[:period], start=zero) / count
        down = sum(losses[:period], start=zero) / count
        for gain, loss in zip(gains[period:], losses[period:], strict=True):
            up = (up * keep + gain) / count
            down = (down * keep + loss) / count
        total = up + down
        value = decimal_from_int(50) if total == zero else decimal_from_int(100) * up / total
    return ComponentOutputs(outputs={"value": value})


REGISTRATION = ComponentRegistration(
    contract=CONTRACT,
    implementation=StatelessImplementation(evaluate=evaluate),
    implementation_ref=IMPLEMENTATION_REF,
    parameter_constraint=PARAMETER_CONSTRAINT,
)
