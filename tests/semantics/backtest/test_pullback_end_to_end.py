"""押し目買いの戦略（D36 §8.1 の配線）を、人工の 1 分足から run の記録まで通す。

D36 §6・§7 の 6・13。実装 PR 4 の後半 4b。

戦略の宣言のファイル（`tests/fixtures/strategy/pullback_path.py`）を本番の読込で読み、コンパイルし、
人工の 1 分足を本番の受入れ（`build_mt5_pending`）で 15 分足・1 時間足・4 時間足にした snapshot で、
本番の部品（as-of ビュー・公開フィード・`RunBacktest`）で run を通す。パラメータは D36 §8.1 の値
（4 時間足の窓 180 本など）のまま。期待はどれも値動きの作り方（`PricePath`）と D36 §3.1 の式から手で
求めた値で、部品の計算を使わない。

確かめること（値動き A・B は `PricePath`）:

- 帯の中の戻り高値の上抜けで成行で買う。最初のストップロス = 押しの最安値 − ATR（A。§3.2 の 3〜5）。
- 帯の外・波が無効・4 時間足が上昇でない、のどれかなら合図が出ても入らない（A。§3.2 の 3、
  §7 の 6）。
- 1 時間足の谷 − ATR まで損切りを引き上げる。ATR が縮むと谷が同じでも上がる（A。§3.2 の 6、
  仮置き 25）。
- 山が切り下がっただけでは手仕舞わない（A。D36-13、§6 の 9）。
- 4 時間足の終値が守っている押し安値を割った確定で、成行で手仕舞う（A。§3.2 の 7、§6 の 9、
  §7 の 13）。
- 損切りの水準に触れたら損切りで手仕舞う。押し安値は割らない（B。§3.2 の 5・6）。
- 波が有効な回には追従の水準が必ず出ている（A。§7 の 13、仮置き 15・28）。
- 開始位置の違う run（A と B）は、合流の後は同じ答え（ADR-0049、§4.3・§7 の 9）。

値はすべて人工（D36 §7）。成績の値は確かめない（時刻・水準・件数・理由だけを見る）。
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path

import pytest

from odyssey_fx.backtest.trace.recorder import TraceTable, flatten_row
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.money import Price, decimal_from_str, kernel_context
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.application.acceptance import PendingSnapshot
from odyssey_fx.strategy.records.payloads import (
    ClosePosition,
    ConditionState,
    Opportunity,
    UpdateStop,
)
from odyssey_fx.strategy.records.records import Observation, OutputRecord
from tests.fixtures.mt5 import market as m5
from tests.fixtures.mt5.run import Mt5RunOutput, run_mt5
from tests.fixtures.strategy import pullback_path as pp
from tests.fixtures.synthetic import market

CALENDAR = market.calendar()
STARTS = pp.hour_starts(CALENDAR)
A = pp.PATH_A
B = pp.PATH_B

#: 1 時間足の ATR(14) の、上げと下げの足だけが続くときの値（真の値幅 0.008 の平均）。
ATR = Decimal("0.008")
#: 受付の滑り（人工の費用モデル。入りと決済で 0.01）と、人工の固定の spread（0.02）。
SLIPPAGE = Decimal("0.01")
SPREAD = Decimal("0.02")


def _end(index: int) -> UtcTime:
    """1 時間足 `index` の確定の判断時点。"""
    return STARTS[index] + timedelta(hours=1)


def _quarter_end(index: int, position: int) -> UtcTime:
    """1 時間足 `index` の `position` 番目（0〜3）の 15 分足の確定の判断時点。"""
    return STARTS[index] + timedelta(minutes=15 * (position + 1))


def _last_hour_of_4h(index: int) -> int:
    """1 時間足 `index` を含む 4 時間足の最後の 1 時間足の番号（番号 0 は 4 時間足の区切り）。"""
    return index - index % 4 + 3


def _price(value: Decimal) -> Price:
    return Price(value)


@dataclass(frozen=True, slots=True)
class _Ran:
    pending: PendingSnapshot
    output: Mt5RunOutput


def _build(root: Path, path: pp.PricePath, run: Interval) -> _Ran:
    table = m5.write_rule_files(root)
    rows = m5.minute_rows(CALENDAR, pp.DATA, prices=pp.minute_prices(CALENDAR, path))
    months = ((2025, 12), (2026, 1), (2026, 2))
    pending = m5.build_pending(CALENDAR, table, [m5.MonthSpec(y, m, rows) for y, m in months])
    output = run_mt5(m5.readable(pending), pending, CALENDAR, run, root, definition=pp.definition())
    return _Ran(pending=pending, output=output)


@pytest.fixture(scope="module")
def ran_a(tmp_path_factory: pytest.TempPathFactory) -> _Ran:
    """値動き A を、準備の窓（4 時間足 180 本）がちょうど満ちる時点から通す。"""
    return _build(tmp_path_factory.mktemp("pullback_a"), A, pp.RUN)


@pytest.fixture(scope="module")
def ran_b(tmp_path_factory: pytest.TempPathFactory) -> _Ran:
    """値動き B を、A より 4 時間足 36 本遅い開始位置から通す（開始位置の比べる相手を兼ねる）。"""
    return _build(tmp_path_factory.mktemp("pullback_b"), B, pp.RUN_B)


# --- 記録を読む補助 ------------------------------------------------------------------------


def _records(output: Mt5RunOutput, instance_id: str) -> Iterator[OutputRecord[object]]:
    for record in output.rows(TraceTable.OUTPUTS):
        if isinstance(record, OutputRecord) and record.producer.instance_id == instance_id:
            yield record


def _values(output: Mt5RunOutput, instance_id: str, name: str) -> dict[UtcTime, object]:
    """使用箇所の出力 `name` の値（観測の包みを外す）を判断時点で引く。"""
    found: dict[UtcTime, object] = {}
    for record in _records(output, instance_id):
        if record.producer.output_name != name:
            continue
        payload = record.payload
        found[record.decision_time] = payload.value if isinstance(payload, Observation) else payload
    return found


def _latest(values: dict[UtcTime, object], moment: UtcTime) -> object:
    """`moment` 以前に出た最後の値（下流が `moment` に読む値）。"""
    return values[max(time for time in values if time <= moment)]


def _rows(output: Mt5RunOutput, table: TraceTable) -> list[dict[str, object]]:
    return [flatten_row(row) for row in output.rows(table)]


def _true(value: object) -> bool:
    assert isinstance(value, ConditionState), value
    return value.satisfied


# --- 手で求めた値（D36 §3.1 の式。単位は価格） -----------------------------------------------


def _band(origin: Decimal, extreme: Decimal) -> tuple[Decimal, Decimal]:
    """波（起点 → 頂点）の浅い線と深い線（D36 §3.1、比率 0.382・0.618）。"""
    span = extreme - origin
    return extreme - Decimal("0.382") * span, extreme - Decimal("0.618") * span


def _wilder(atr: Decimal, *true_ranges: Decimal) -> Decimal:
    """ATR(14) に真の値幅を古い順に足す Wilder の平滑（D05 §4.5 (7)。有効桁 28 の 10 進数）。"""
    with localcontext(kernel_context()):
        for true_range in true_ranges:
            atr = (atr * 13 + true_range) / 14
    return atr


#: 11 回目の谷（押しの最安値・入った後に守る押し安値）と、その前後の山と谷。
L9 = A.level("bottom")
H10 = A.level("top10")
L10 = A.level("bottom10")
H11 = A.level("top11")
L11 = A.level("bottom11")
H12 = A.level("top12")
L12 = A.level("bottom12")
H13 = A.level("top13")

#: 入る判断（12 回目の最初の 4 本の 4 本目の、最初の 15 分足の確定）。
ENTRY_TIME = _quarter_end(A.marks["entry_bar"], 0)
#: 押し安値を割った 4 時間足の確定（`break_key` は 4 時間足の最後の 1 時間足）。
BREAK_TIME = _end(A.marks["break_key"])


def test_the_hand_made_levels_have_the_designed_shape() -> None:
    """値動きの作りの確かめ（部品を使わない）: 上昇の山と谷・帯・4 時間足の区切り。"""
    assert L9 < L10 < L11 < L12 and H10 < H11 < H12
    assert H13 < H12  # 13 回目は山が切り下がる
    assert L12 - L11 == Decimal("0.004")
    assert A.level("break_key") == L11 - Decimal("0.002")  # 押し安値を終値で割る
    assert (A.marks["break_key"] + 1) % 4 == 0  # 4 時間足の最後の 1 時間足
    shallow, deep = _band(L10, H11)
    assert deep <= A.level("entry_bar_high") <= shallow


# --- 記録の全体 ---------------------------------------------------------------------------


def test_path_a_trades_once_and_exits_on_the_broken_pullback_low(ran_a: _Ran) -> None:
    """入りは 1 回だけ（帯の外・波が無効・上昇でない回の合図は注文にならない）。

    約定: 入りは判断の次の執行足（15 分足）の始値 + spread + 滑り、手仕舞いは押し安値を割った
    4 時間足の確定の次の 15 分足の始値 − 滑り（D06 §6.2）。
    """
    output = ran_a.output
    assert output.result.status is RunStatus.COMPLETED
    assert output.result.trade_count == 1
    requests = _rows(output, TraceTable.ORDER_REQUESTS)
    assert [(row["payload_kind"], row["created_at_time"]) for row in requests] == [
        ("ENTRY_REQUEST", str(ENTRY_TIME)),
        ("CLOSE_REQUEST", str(BREAK_TIME)),
    ]
    (entry, close) = requests
    assert decimal_from_str(str(entry["payload_protection_stop_loss"])) == L11 - ATR
    assert close["payload_cause"] == "STRATEGY_EXIT"
    assert close["created_at_phase"] == "ADMISSION"
    fills = _rows(output, TraceTable.FILLS)
    assert [row["processed_at_time"] for row in fills] == [str(ENTRY_TIME), str(BREAK_TIME)]
    entry_open = A.level(A.marks["entry_bar"], 1)
    exit_open = A.level(A.marks["break_key"] + 1, 0)
    assert decimal_from_str(str(fills[0]["price"])) == entry_open + SPREAD + SLIPPAGE
    assert decimal_from_str(str(fills[1]["price"])) == exit_open - SLIPPAGE
    assert fills[1]["processed_at_phase"] == "EXECUTION_OPEN"
    (position,) = _rows(output, TraceTable.POSITIONS)
    assert position["status"] == "CLOSED"
    assert position["close_fill_id"] == fills[1]["fill_id"]


# --- 入る（D36 §3.2 の 3〜5） --------------------------------------------------------------


def test_the_entry_reads_the_band_the_trend_and_the_15m_pullback_high(ran_a: _Ran) -> None:
    """入る判断の時点の値（D36 §3.1 の例と同じ式）。

    - 1 時間足の波 = 10 回目の谷 → 11 回目の山。帯 = 山 − 0.382・0.618 ×（山 − 谷）
    - 押しの最安値 = 11 回目の谷（山の足を含めた後の安値の最小。仮置き 24）
    - 15 分足の戻り高値 = 谷の次の 1 時間足の終わり（谷 + 0.008）。帯の中
    - 4 時間足は上昇（守っている押し安値は 10 回目の谷。11 回目の谷はまだ確定していない）
    - 最初のストップロスの水準 = 押しの最安値 − ATR(14)（追加 1）
    """
    output = ran_a.output
    shallow, deep = _band(L10, H11)
    last_hour = _end(A.marks["entry_bar"] - 1)
    wave = {
        name: _values(output, "h1_wave", name)[last_hour]
        for name in (
            "valid",
            "wave_origin",
            "wave_extreme",
            "shallow_level",
            "deep_level",
            "pullback_extreme",
        )
    }
    assert wave == {
        "valid": ConditionState(True),
        "wave_origin": _price(L10),
        "wave_extreme": _price(H11),
        "shallow_level": _price(shallow),
        "deep_level": _price(deep),
        "pullback_extreme": _price(L11),
    }
    assert _values(output, "initial_stop_level", "level")[last_hour] == _price(L11 - ATR)
    high = _values(output, "m15_swing", "last_high")
    assert _latest(high, ENTRY_TIME) == _price(A.level("entry_bar_high"))
    assert _latest(_values(output, "h4_trend", "condition"), ENTRY_TIME) == ConditionState(True)
    assert _latest(_values(output, "h4_trend", "key_level"), ENTRY_TIME) == _price(L10)
    for name in ("band_upper", "band_lower", "long_ok"):
        assert _values(output, name, "condition")[ENTRY_TIME] == ConditionState(True), name
    opportunity = _values(output, "entry_trigger", "opportunity")[ENTRY_TIME]
    assert isinstance(opportunity, Opportunity)
    assert opportunity.reference_values["breakout_level"] == _price(A.level("entry_bar_high"))


@dataclass(frozen=True, slots=True)
class _Miss:
    """合図は出るが入らない回（どの条件が成り立たないか）。"""

    name: str
    trend: bool
    valid: bool
    upper: bool
    lower: bool


MISSES = (
    # 帯の外: 戻り高値（10 回目の山 − 0.088）が浅い線（山 − 0.146688）より上。
    _Miss("break_outside", trend=True, valid=True, upper=False, lower=True),
    # 波が無効: 小さな波の起点を終値で割った。帯は最後に有効だった波の古い値（D36 §4.10）。
    _Miss("break_invalid", trend=True, valid=False, upper=True, lower=True),
    # 4 時間足が上昇でない: 手仕舞いの後。山が切り下がったまま。
    _Miss("break_not_up", trend=False, valid=True, upper=True, lower=True),
)


@pytest.mark.parametrize("miss", MISSES, ids=[miss.name for miss in MISSES])
def test_a_trigger_without_all_conditions_does_not_enter(ran_a: _Ran, miss: _Miss) -> None:
    """合図（15 分足の終値が戻り高値を上抜けた）は出るが、入る条件のどれかが偽で注文にならない。"""
    output = ran_a.output
    moment = _quarter_end(A.marks[miss.name], 0)
    triggers = _values(output, "entry_trigger", "opportunity")
    assert moment in triggers
    opportunity = triggers[moment]
    assert isinstance(opportunity, Opportunity)
    assert opportunity.reference_values["breakout_level"] == _price(A.level(f"{miss.name}_high"))
    assert _true(_latest(_values(output, "h4_trend", "condition"), moment)) is miss.trend
    assert _true(_latest(_values(output, "h1_wave", "valid"), moment)) is miss.valid
    assert _true(_values(output, "band_upper", "condition")[moment]) is miss.upper
    assert _true(_values(output, "band_lower", "condition")[moment]) is miss.lower
    assert _values(output, "long_ok", "condition")[moment] == ConditionState(False)
    created = [row["created_at_time"] for row in _rows(output, TraceTable.ORDER_REQUESTS)]
    assert str(moment) not in created


def test_an_invalid_wave_blocks_the_stale_band(ran_a: _Ran) -> None:
    """波が無効の回、帯の線は出ず、比較は最後に有効だった波（9 回目の谷 → 10 回目の山）の線を読む。

    小さな波（10 回目の押しの途中の谷 → 戻りの山）は、山が確定した回に既に起点を終値で割って
    いるので、一度も有効にならない（D36 §4.10 の 2: 入る条件に `valid` を入れる理由）。
    """
    output = ran_a.output
    moment = _quarter_end(A.marks["break_invalid"], 0)
    shallow = _values(output, "h1_wave", "shallow_level")
    last = max(time for time in shallow if time <= moment)
    assert last == _end(A.marks["break_outside"] + 2)  # 小さな山が確定する 1 本前の確定
    assert shallow[last] == _price(_band(L9, H10)[0])
    valid = _values(output, "h1_wave", "valid")
    assert valid[_end(A.marks["break_outside"] + 3)] == ConditionState(False)


# --- 追従（D36 §3.2 の 6、仮置き 25） ------------------------------------------------------


def test_the_stop_follows_the_1h_low_minus_atr(ran_a: _Ran) -> None:
    """損切りの更新の最初の 3 件（手計算）。

    - 12 回目の押しの最後の小さな下げ（真の値幅 0.004）で ATR が縮み、谷が同じ（11 回目の谷）でも
      水準が上がる（仮置き 25）。2 本目の小さな上げでも同じ。
    - 12 回目の谷が 1 時間足の谷として確定した足（谷の 2 本後。左右 2 本）で、水準は
      12 回目の谷 − ATR になる。
    受付は損切りの水準を価格の刻みへ下に丸める（D06 §8.3）。
    """
    output = ran_a.output
    bottom = A.marks["bottom12"]
    first = _wilder(ATR, Decimal("0.004"))
    second = _wilder(first, Decimal("0.004"))
    third = _wilder(second, Decimal("0.004"))
    expected = [
        (_end(bottom), UpdateStop(stop_loss=_price(L11 - first))),
        (_end(bottom + 1), UpdateStop(stop_loss=_price(L11 - second))),
        (_end(bottom + 2), UpdateStop(stop_loss=_price(L12 - third))),
    ]
    actions = sorted(_values(output, "exit", "action").items(), key=lambda item: item[0].value)
    assert actions[:3] == expected
    applications = _rows(output, TraceTable.MANAGEMENT_APPLICATIONS)
    assert [row["application_rounded_stop_loss"] for row in applications[:3]] == [
        str(L11 - ATR),
        str(L11 - ATR),
        str(L11 - Decimal("0.004")),
    ]
    assert _values(output, "h1_swing", "last_low")[_end(bottom + 2)] == _price(L12)


def test_a_valid_wave_always_has_a_trailing_level(ran_a: _Ran) -> None:
    """D36 §7 の 13（仮置き 15・28）: 波が有効な 1 時間足の確定では、追従の水準も必ず出ている。"""
    output = ran_a.output
    valid = _values(output, "h1_wave", "valid")
    trail = _values(output, "trail_level", "level")
    checked = [moment for moment, value in valid.items() if value == ConditionState(True)]
    assert len(checked) > 100
    assert all(moment in trail for moment in checked)


# --- 山が切り下がっただけでは手仕舞わない（D36-13） ---------------------------------------------


def test_a_lower_4h_high_stops_new_buys_but_keeps_the_position(ran_a: _Ran) -> None:
    """13 回目の山（12 回目の山より低い）が確定した 4 時間足の確定（山の 3 本後）から、上昇でなく
    なる。守っている押し安値は 11 回目の谷のまま動かず（仮置き 31）、割っていないので手仕舞わない。
    """
    output = ran_a.output
    condition = _values(output, "h4_trend", "condition")
    intact = _values(output, "h4_trend", "key_level_intact")
    key = _values(output, "h4_trend", "key_level")
    exits = _values(output, "exit", "action")
    confirmed = _last_hour_of_4h(A.marks["top13"]) + 12  # 右の 3 本の 4 時間足の確定
    lower_high = _end(confirmed)
    assert condition[_end(confirmed - 4)] == ConditionState(True)
    assert condition[lower_high] == ConditionState(False)
    held = [moment for moment in condition if lower_high <= moment < BREAK_TIME]
    assert held == [_end(confirmed), _end(confirmed + 4), _end(confirmed + 8)]
    for moment in held:
        assert condition[moment] == ConditionState(False), moment
        assert intact[moment] == ConditionState(True), moment
        assert key[moment] == _price(L11), moment
    assert not any(
        isinstance(action, ClosePosition) for moment, action in exits.items() if moment < BREAK_TIME
    )
    # 押し安値は 12 回目の山の確定から 11 回目の谷。12 回目の谷（0.004 上）へは移らない。
    top12_confirmed = _last_hour_of_4h(A.marks["top12"]) + 12
    assert key[_end(top12_confirmed)] == _price(L11)
    assert key[_end(top12_confirmed - 4)] == _price(L10)


# --- 押し安値割れで手仕舞い（D36 §3.2 の 7、§6 の 9） ------------------------------------------


def test_the_4h_close_below_the_kept_low_closes_the_position(ran_a: _Ran) -> None:
    """4 時間足の終値（11 回目の谷 − 0.002）が守っている押し安値を割った確定で、手仕舞いの部品は
    同じ判断時点の新しい判定を読み、全数量決済だけを出す（損切りの更新は出さない）。
    """
    output = ran_a.output
    assert _values(output, "h4_trend", "key_level_intact")[BREAK_TIME] == ConditionState(False)
    assert _values(output, "h4_trend", "condition")[BREAK_TIME] == ConditionState(False)
    assert BREAK_TIME not in _values(output, "h4_trend", "key_level")
    assert _values(output, "exit", "action")[BREAK_TIME] == ClosePosition()
    # 割る前の最後の 1 時間足の確定まで、15 分足の値は損切り（11 回目の谷 − 0.004）より上。
    stop = L11 - Decimal("0.004")
    for index in range(A.marks["entry_bar"], A.marks["break_key"] + 2):
        for position in range(4):
            assert A.level(index, position) > stop, (index, position)


# --- 損切り（値動き B） ---------------------------------------------------------------------


def test_path_b_exits_on_the_stop_when_one_15m_bar_touches_it(ran_b: _Ran) -> None:
    """値動き B は 13 回目の押しの最後の足の 2 本目の 15 分足だけが損切りの水準（11 回目の谷 −
    0.004）まで下がる。損切りで手仕舞い、約定は損切りの水準 − 滑り。4 時間足の終値は押し安値を
    割らないので、条件での手仕舞いは出ない。
    """
    output = ran_b.output
    assert output.result.status is RunStatus.COMPLETED
    assert output.result.trade_count == 1
    spike = B.marks["stop_spike"]
    stop = L11 - Decimal("0.004")
    assert B.level(spike, 1) == stop
    requests = _rows(output, TraceTable.ORDER_REQUESTS)
    assert [(row["payload_kind"], row.get("payload_cause")) for row in requests] == [
        ("ENTRY_REQUEST", None),
        ("CLOSE_REQUEST", "STOP_LOSS"),
    ]
    fills = _rows(output, TraceTable.FILLS)
    assert [row["processed_at_time"] for row in fills] == [
        str(ENTRY_TIME),
        str(_quarter_end(spike, 0)),
    ]
    assert decimal_from_str(str(fills[1]["price"])) == stop - SLIPPAGE
    assert _values(output, "h4_trend", "key_level_intact")[_end(spike)] == ConditionState(True)
    assert not any(
        isinstance(action, ClosePosition) for action in _values(output, "exit", "action").values()
    )


# --- 開始位置の違う run（ADR-0049、D36 §4.3・§7 の 9） -------------------------------------


def _comparable(payload: object) -> object:
    """出力の中身から、run ごとに振る識別子（取引機会の番号）を外した形。"""
    if isinstance(payload, Opportunity):
        return (payload.direction, payload.signal_interval, dict(payload.reference_values))
    return payload


def _answers(
    output: Mt5RunOutput, start: UtcTime, end: UtcTime
) -> list[tuple[datetime, str, str, object]]:
    found = [
        (
            record.decision_time.value,
            record.producer.instance_id,
            record.producer.output_name,
            _comparable(record.payload),
        )
        for record in output.rows(TraceTable.OUTPUTS)
        if isinstance(record, OutputRecord) and start <= record.decision_time < end
    ]
    return sorted(found, key=lambda item: (item[0], item[1], item[2]))


def test_a_later_run_start_gives_the_same_answers_after_the_warmup(
    ran_a: _Ran, ran_b: _Ran
) -> None:
    """開始位置の違う 2 つの run（A は 1 時間足 716、B は 860 から。値動きは 979 より前は同じ）。

    - 4 時間足のトレンド・1 時間足の波・判定・合図・注文・損切りの更新は、B の最初の評価から同じ
      （B の準備の窓にも上昇の山と谷が 9 回ぶんあり、合流の条件（D36 §4.3 の 3）が窓の中でそろう）。
    - 違いが出るのは 15 分足のスイングハイ・スイングローの谷の側だけ: B の準備の窓（15 分足 96 本 =
      1 時間足 836〜859。山へ上がる途中と押しの始まり）に 15 分足の谷が無いので、B は谷の出力を
      省く（仮置き 19）。A は前の谷（10 回目の谷）を覚えている。
    - 違いは、B の run の中で最初の 15 分足の谷（11 回目の谷。1 時間足 876 の最後の 15 分足）が
      確定した時点（右の 2 本 = 次の 1 時間足の 2 本目の 15 分足の確定）で消え、以後はすべて同じ
      （D36 §4.3 の 3 の「スイングハイ・スイングロー」の合流）。

    値動きが分かれる 1 時間足 979 の前の判断時点までを比べる（as-of ビューは先の足を読まない）。
    """
    start = pp.RUN_B.start
    end = STARTS[B.marks["stop_spike"]]
    merged = _quarter_end(A.marks["bottom11"] + 1, 1)
    early = _answers(ran_a.output, start, end)
    late = _answers(ran_b.output, start, end)
    assert len(late) > 5000
    late_keys = {repr(item) for item in late}
    only_early = [item for item in early if repr(item) not in late_keys]
    assert {(item[1], item[2]) for item in only_early} == {
        ("m15_swing", "last_low"),
        ("m15_swing", "high_since_low"),
    }
    assert {item[0] for item in only_early} == {
        moment.value
        for moment in _values(ran_b.output, "m15_swing", "last_high")
        if moment < merged
    }
    assert [item for item in early if item[0] >= merged.value] == [
        item for item in late if item[0] >= merged.value
    ]
    assert [item for item in early if repr(item) in late_keys] == late
    assert _values(ran_b.output, "m15_swing", "last_low")[merged] == _price(L11)

    def before(rows: list[dict[str, object]], key: str) -> list[dict[str, object]]:
        return [row for row in rows if UtcTime.parse(str(row[key])) < end]

    columns = ("payload_kind", "created_at_time", "payload_protection_stop_loss")
    for table, key, names in (
        (TraceTable.ORDER_REQUESTS, "created_at_time", columns),
        (TraceTable.FILLS, "processed_at_time", ("processed_at_time", "price")),
        (
            TraceTable.MANAGEMENT_APPLICATIONS,
            "decision_time",
            ("decision_time", "action_stop_loss", "application_rounded_stop_loss"),
        ),
    ):
        mine = [{n: r.get(n) for n in names} for r in before(_rows(ran_b.output, table), key)]
        theirs = [{n: r.get(n) for n in names} for r in before(_rows(ran_a.output, table), key)]
        assert mine and mine == theirs, table
