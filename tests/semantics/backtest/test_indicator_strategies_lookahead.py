"""D49 の速い道の指標をつないだ最小の戦略の run（単純移動平均・ボリンジャーバンド・RSI）。

RSI は、値としきい値の比較につないで、入る前の確認に使う（2 部品を 1 本の戦略で確かめる）。

1. run の後ろに未来の足を足しても、判断履歴（trace の全表）と結果が完全に同じ
   （部品テンプレートの必須のテスト）。
2. 指標が run の中で手計算の値を出し、いま確定した足を窓に含む。
3. 足が期間ぶんそろわない回は、出力を出さない。
4. 下の線からの戻りの形は、run の最初の回に、戻りでない機会を 1 回出しうる（仕様票の第12節の注意）。
5. RSI としきい値の比べの結果が、入る前の確認まで届き、注文を通す・止める。

価格はすべて人工で、手で検算できることだけを目的にしている。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.common.money import decimal_from_str
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.records.payloads import ConditionState, ConfirmationResult
from odyssey_fx.strategy.records.records import Observation, OutputRecord
from tests.fixtures.backtest.harness import (
    EXECUTION_SERIES,
    RunOutput,
    bars,
    flatten_all,
    run_backtest,
)
from tests.fixtures.backtest.paths import QUIET_BAR, RUN_INTERVAL, execution_bars
from tests.fixtures.strategy.indicator_strategies import (
    CONDITION,
    INDICATOR,
    lower_band_strategy,
    rsi_filter_strategy,
    sma_strategy,
)
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES
from tests.fixtures.synthetic.market import _price, _t

#: 助走の先頭（run の始まりの判断時刻 09:00 に確定する足が 21 本目）。
_FIRST_START = UtcTime.from_components(2026, 1, 5, 12, 0)

NINE = "2026-01-06T09:00:00Z"
TEN = "2026-01-06T10:00:00Z"
ELEVEN = "2026-01-06T11:00:00Z"

#: 09:00・10:00・11:00 に確定する足の終値。
SMA_CLOSES = ("149.940", "150.120", "150.060")
BAND_CLOSES = ("149.960", "150.120", "150.060")
RSI_CLOSES = ("149.940", "150.120", "150.060")


def _signal_bars(closes: tuple[str, ...], *, tight_highs: bool = False) -> tuple[Bar, ...]:
    """終値 150.000 の動かない 20 本の後に、`closes` の足を続ける。

    `tight_highs` なら、続ける足の高値を始値と終値の高い方にする（終値が直近の高値を抜ける形）。
    """
    flat = [("150.000", "150.050", "149.500", "150.000")] * 20
    moving = [
        ("150.000", max("150.000", close) if tight_highs else "150.300", "149.900", close)
        for close in closes
    ]
    return bars(SIGNAL_SERIES, _FIRST_START, timedelta(hours=1), [*flat, *moving])


def _future_signal_bars() -> tuple[Bar, ...]:
    """run の終わりの後の 1 時間足。大きく下げてから大きく上げる（漏れれば線も合図も変わる）。"""
    return bars(
        SIGNAL_SERIES,
        RUN_INTERVAL.end,
        timedelta(hours=1),
        [
            ("150.060", "150.100", "146.900", "147.000"),
            ("147.000", "154.100", "146.900", "154.000"),
            ("154.000", "154.200", "153.900", "154.100"),
        ],
    )


def _future_execution_bars() -> tuple[Bar, ...]:
    """run の終わりの後の 15 分足。損切りを飛び越える（漏れれば決済が変わる）。"""
    return bars(
        EXECUTION_SERIES,
        RUN_INTERVAL.end,
        timedelta(minutes=15),
        [("147.000", "147.100", "146.900", "147.000")] * 12,
    )


def _run(
    definition: StrategyDefinition,
    closes: tuple[str, ...],
    *,
    future: bool = False,
    tight_highs: bool = False,
    run_interval: Interval = RUN_INTERVAL,
) -> RunOutput:
    signal = _signal_bars(closes, tight_highs=tight_highs)
    execution = execution_bars(conflict=QUIET_BAR)
    if future:
        signal += _future_signal_bars()
        execution += _future_execution_bars()
    return run_backtest(
        signal_bars=signal,
        execution_bars=execution,
        run_interval=run_interval,
        definition=definition,
    )


def _outputs(run: RunOutput, instance_id: str, moment: str) -> dict[str, object]:
    """使用箇所がその判断時点に出した出力（出力の名前 → 中身）。"""
    found: dict[str, object] = {}
    for record in run.rows(TraceTable.OUTPUTS):
        if not isinstance(record, OutputRecord):
            continue
        if record.producer.instance_id != instance_id or record.decision_time != _t(moment):
            continue
        payload = record.payload
        value = payload.value if isinstance(payload, Observation) else payload
        found[record.producer.output_name] = value
    return found


@pytest.mark.parametrize(
    ("definition", "closes", "tight_highs"),
    [
        pytest.param(sma_strategy(), SMA_CLOSES, False, id="sma"),
        pytest.param(lower_band_strategy(), BAND_CLOSES, False, id="bollinger_bands"),
        pytest.param(rsi_filter_strategy(), RSI_CLOSES, True, id="rsi_and_threshold_compare"),
    ],
)
def test_adding_future_bars_does_not_change_the_run(
    definition: StrategyDefinition, closes: tuple[str, ...], tight_highs: bool
) -> None:
    """D49 §8.1 の 4: run の後ろに未来の足を足しても、判断履歴が同じ。"""
    baseline = _run(definition, closes, tight_highs=tight_highs)
    extended = _run(definition, closes, tight_highs=tight_highs, future=True)

    assert flatten_all(extended) == flatten_all(baseline)
    assert extended.result == baseline.result

    # 空振りでないこと: 合図が出ていて、run が未来の足まで覆えば取引が成立する。
    assert "opportunity" in _outputs(baseline, "entry_trigger", TEN)
    assert baseline.result.trade_count == 0
    covered = _run(
        definition,
        closes,
        tight_highs=tight_highs,
        future=True,
        run_interval=Interval(start=RUN_INTERVAL.start, end=RUN_INTERVAL.end + timedelta(hours=3)),
    )
    assert covered.result.trade_count > 0


def test_the_average_in_the_run_includes_the_bar_that_just_closed() -> None:
    """期間 3: 10:00 は (150.000 + 149.940 + 150.120) ÷ 3、11:00 は次の 3 本。"""
    run = _run(sma_strategy(), SMA_CLOSES)
    assert _outputs(run, INDICATOR, NINE) == {"value": _price("149.980")}
    assert _outputs(run, INDICATOR, TEN) == {"value": _price("150.020")}
    assert _outputs(run, INDICATOR, ELEVEN) == {"value": _price("150.040")}
    assert _outputs(run, "entry_trigger", NINE) == {}


def test_the_bands_in_the_run_match_the_hand_computed_lines() -> None:
    """期間 4・倍率 1: 10:00 の終値は 150.000・150.000・149.960・150.120。

    平均 150.020、差の 2 乗の合計 0.0144、標準偏差 √0.0036 = 0.060。09:00 の終値 149.960 は下の線
    （約 149.973）より下で、10:00 に下の線より上へ戻るので、買いの機会が 10:00 に出る。
    """
    run = _run(lower_band_strategy(), BAND_CLOSES)
    assert _outputs(run, INDICATOR, TEN) == {
        "middle": _price("150.020"),
        "upper": _price("150.080"),
        "lower": _price("149.960"),
    }
    assert _outputs(run, "entry_trigger", NINE) == {}


@pytest.mark.parametrize(
    ("definition", "names"),
    [
        pytest.param(sma_strategy(period=22), {"value"}, id="sma"),
        pytest.param(
            lower_band_strategy(period=22), {"middle", "upper", "lower"}, id="bollinger_bands"
        ),
    ],
)
def test_nothing_is_emitted_until_the_window_is_full(
    definition: StrategyDefinition, names: set[str]
) -> None:
    """仕様票 第5節・第8節: 期間 22 は、21 本しか無い 09:00 は見送り、22 本目の 10:00 から出す。"""
    run = _run(definition, SMA_CLOSES)
    assert _outputs(run, INDICATOR, NINE) == {}
    assert set(_outputs(run, INDICATOR, TEN)) == names


def test_the_first_evaluation_can_fire_without_a_return_from_below() -> None:
    """仕様票 第12節の注意: ブレイクアウトは run の最初の回の 1 つ前を「抜けていない」とみなす。

    終値は一度も下の線を割っていないが、最初の回（09:00）に買いの機会が 1 回だけ出る。
    """
    run = _run(lower_band_strategy(), ("150.010", "150.020", "150.030"))
    assert set(_outputs(run, "entry_trigger", NINE)) == {"opportunity"}
    assert _outputs(run, "entry_trigger", TEN) == {}
    assert _outputs(run, "entry_trigger", ELEVEN) == {}


def test_the_rsi_and_its_condition_in_the_run_match_the_hand_computed_values() -> None:
    """期間 2・窓 4 本・「70 より大きい」。10:00 の終値は 150.000・150.000・149.940・150.120。

    差は 0・−0.060・+0.180。出発点は U = 0・V = 0.030、更新の後は U = 0.090・V = 0.015 なので、
    100 × 0.090 ÷ 0.105 = 85.714…。同じ判断時点で比べる部品が読み、入る前の確認が取れる。
    """
    run = _run(rsi_filter_strategy(), RSI_CLOSES, tight_highs=True)
    for moment, value, satisfied in (
        (NINE, "0", False),
        (TEN, "85.71428571428571428571428571", True),
        (ELEVEN, "50", False),
    ):
        assert _outputs(run, INDICATOR, moment) == {"value": decimal_from_str(value)}
        assert _outputs(run, CONDITION, moment) == {"condition": ConditionState(satisfied)}
    assert set(_outputs(run, "entry_trigger", TEN)) == {"opportunity"}
    assert set(_outputs(run, "entry_order", TEN)) == {"intent"}


def test_an_unmet_condition_stops_the_order() -> None:
    """同じ値動きで「30 より小さい」にすると、高値は抜けても確認が取れず、注文を出さない。"""
    run = _run(rsi_filter_strategy(operator="LT", threshold=30.0), RSI_CLOSES, tight_highs=True)
    assert _outputs(run, CONDITION, TEN) == {"condition": ConditionState(False)}
    assert set(_outputs(run, "entry_trigger", TEN)) == {"opportunity"}
    confirmation = _outputs(run, "entry_filter", TEN)["confirmation"]
    assert isinstance(confirmation, ConfirmationResult)
    assert confirmation.confirmed is False
    assert _outputs(run, "entry_order", TEN) == {}


def test_the_condition_is_skipped_until_the_rsi_window_is_full() -> None:
    """仕様票 第5節・第8節: 窓 22 本は 09:00 に足りず、RSI も、比べる部品も何も出さない。"""
    definition = rsi_filter_strategy(period=11, window_bars=22)
    run = _run(definition, RSI_CLOSES, tight_highs=True)
    assert _outputs(run, INDICATOR, NINE) == _outputs(run, CONDITION, NINE) == {}
    assert set(_outputs(run, INDICATOR, TEN)) == {"value"}
    assert set(_outputs(run, CONDITION, TEN)) == {"condition"}
