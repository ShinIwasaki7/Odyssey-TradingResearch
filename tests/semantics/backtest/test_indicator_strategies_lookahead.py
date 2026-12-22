"""D49 の速い道の指標をつないだ最小の戦略の run（単純移動平均・ボリンジャーバンド）。

1. run の後ろに未来の足を足しても、判断履歴（trace の全表）と結果が完全に同じ（型紙の必須の試験）。
2. 指標が run の中で手計算の値を出し、いま確定した足を窓に含む。
3. 足が期間ぶんそろわない回は、出力を出さない。
4. 下の線からの戻りの形は、run の最初の回に、戻りでない機会を 1 回出しうる（仕様票の第12節の注意）。

価格はすべて人工で、手で検算できることだけを目的にしている。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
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
    INDICATOR,
    lower_band_strategy,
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


def _signal_bars(closes: tuple[str, ...]) -> tuple[Bar, ...]:
    """終値 150.000 の動かない 20 本の後に、`closes` の足を続ける。"""
    flat = [("150.000", "150.050", "149.500", "150.000")] * 20
    moving = [("150.000", "150.300", "149.900", close) for close in closes]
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
    run_interval: Interval = RUN_INTERVAL,
) -> RunOutput:
    signal = _signal_bars(closes)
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
    ("definition", "closes"),
    [
        pytest.param(sma_strategy(), SMA_CLOSES, id="sma"),
        pytest.param(lower_band_strategy(), BAND_CLOSES, id="bollinger_bands"),
    ],
)
def test_adding_future_bars_does_not_change_the_run(
    definition: StrategyDefinition, closes: tuple[str, ...]
) -> None:
    """D49 §8.1 の 4: run の後ろに未来の足を足しても、判断履歴が同じ。"""
    baseline = _run(definition, closes)
    extended = _run(definition, closes, future=True)

    assert flatten_all(extended) == flatten_all(baseline)
    assert extended.result == baseline.result

    # 空振りでないこと: 合図が出ていて、run が未来の足まで覆えば取引が成立する。
    assert "opportunity" in _outputs(baseline, "entry_trigger", TEN)
    assert baseline.result.trade_count == 0
    covered = _run(
        definition,
        closes,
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
