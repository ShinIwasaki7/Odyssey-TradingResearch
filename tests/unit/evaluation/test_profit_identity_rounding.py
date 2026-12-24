"""損益の合計の照合で、計算の丸めの差だけを許す（D57 §3・§5・§6.1 の T1〜T10・T12）。

残高は損益より整数部の桁が多いので、残高に足した時点で損益の下の桁が有効 28 桁から落ちる。割り切れ
ない値（USDCHF の円への率、「÷ 365」で作ったスワップ）が損益に入ると、取引 1 件ずつの損益の合計と
資産の増えた額は末尾だけ違う。その差は通し、本物の誤り（取引の落とし・率のずれ・float）では今までどおり
止まることを確かめる。

取引は、エンジンと同じ順の計算（残高 + 入場の手数料 → 損益 → 決済の手数料、確定損益 = 最後の残高 −
初めの残高、区間の終わりの資産 = 初めの残高 + 確定損益 + 仮決済）で作る。値はすべて人工で、成績を
読まない。T11（今ある照合のテスト）は `test_path_trade_set.py`・`test_regimes_labeling.py` にある。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Final, cast

import pytest

from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.backtest.trace.result import HypotheticalCloseLine
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId, PositionId, RunId
from odyssey_fx.common.money import (
    CurrencyCode,
    Money,
    Price,
    Quantity,
    decimal_from_int,
    decimal_from_str,
    kernel_context,
)
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.adapters import search_report
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemExperimentStore,
    read_regime_report,
    search_directory,
)
from odyssey_fx.evaluation.application import loss_side as loss_side_module
from odyssey_fx.evaluation.application.evaluate_run import OpenPositionEntry, SegmentTradeFacts
from odyssey_fx.evaluation.application.loss_side import run_trade_totals
from odyssey_fx.evaluation.application.ports import ResultRepository
from odyssey_fx.evaluation.domain import path as path_module
from odyssey_fx.evaluation.domain.metrics import TradeRecord, trade_outcome, trade_profit
from odyssey_fx.evaluation.domain.path import (
    PathTradeKind,
    PathTradeSet,
    PathTradeTotals,
    SegmentTrades,
    SettledPosition,
    path_trade_set,
)
from odyssey_fx.evaluation.domain.regimes import (
    DailyRegime,
    RegimeDirectionRule,
    RegimeLabel,
    RegimeLabelAt,
    RegimeReport,
    RegimeReportStatus,
    RegimeRole,
    RegimeSpec,
    RegimeTimeframe,
    RegimeTrade,
    RegimeVolatilityRule,
    build_regime_report,
)
from odyssey_fx.evaluation.domain.variant import Variant
from tests.fixtures.evaluation.adoption_review import trade

JPY: Final = CurrencyCode("JPY")
INITIAL: Final = Money(decimal_from_int(1_000_000), JPY)
ZERO: Final = Money(decimal_from_int(0), JPY)
TICK: Final = decimal_from_str("0.00001")
IDENTITY: Final = "恒等式"


def _yen(text: str) -> Money:
    return Money(decimal_from_str(text), JPY)


# --- 人工の取引の形 -------------------------------------------------------------------


@dataclass(frozen=True)
class Deal:
    """人工の取引 1 件: 円の損益（手数料の前）と、入場・決済の手数料（無ければ `None`）。"""

    gross: Money
    entry_commission: Money | None
    close_commission: Money | None

    @property
    def realized(self) -> Money:
        """確定損益（損益 − 決済の手数料）。エンジンが建玉に残す値と同じ式。"""
        return self.gross - (self.close_commission or ZERO)


def _usdchf_rate(index: int, exit_price: Decimal, *, shift: str = "0") -> Decimal:
    """スイスフランから円への率 `1 ÷ USDCHF × USDJPY`（割り切れない）。"""
    with localcontext(kernel_context()):
        usdjpy = decimal_from_int(145_000 + index * 71 % 3000) * decimal_from_str("0.001")
        return decimal_from_int(1) / exit_price * usdjpy + decimal_from_str(shift)


def _usdchf_deal(index: int, *, commission: bool, units: int | None = None) -> Deal:
    """USDCHF の形の取引。値動きは −116〜+124 刻みで、0 にはならない。"""
    with localcontext(kernel_context()):
        entry = decimal_from_str("0.91") + (index * 37 % 400) * TICK
        ticks = (index * 53 % 241) - 116 or 1
        exit_price = entry + ticks * TICK
        size = decimal_from_int(units or (1 + index % 30) * 1000)
        rate = _usdchf_rate(index, exit_price)
        gross = Money((exit_price - entry) * size * rate, JPY)
        fee = Money(size * decimal_from_str("0.00002") * rate, JPY) if commission else None
    return Deal(gross=gross, entry_commission=fee, close_commission=fee)


def _usdjpy_deal(index: int, *, swap: bool) -> Deal:
    """円の通貨ペアの取引。`swap` なら「÷ 365」で作ったスワップ（丸めない）が損益に入る。"""
    with localcontext(kernel_context()):
        size = decimal_from_int((1 + index % 30) * 1000)
        gross = decimal_from_int((index * 53 % 241) - 116 or 1) * decimal_from_str("0.001") * size
        if swap:
            gross = gross + decimal_from_str("0.0175") * decimal_from_str("110.123") * size / 365
    return Deal(gross=Money(gross, JPY), entry_commission=None, close_commission=None)


def _closed(seq: int, deal: Deal) -> TradeRecord:
    profit = trade_profit(deal.realized, deal.entry_commission)
    return replace(
        trade("2020-01-06T00:00:00Z", "2020-01-07T00:00:00Z", seq=seq),
        realized=deal.realized,
        entry_commission=deal.entry_commission,
        trade_profit=profit,
        outcome=trade_outcome(profit),
    )


def _line(seq: int, profit: Money) -> HypotheticalCloseLine:
    return HypotheticalCloseLine(
        position_id=PositionId(seq=seq),
        side=OrderSide.BUY,
        quantity=Quantity(decimal_from_int(1000)),
        reference_bid=Price(decimal_from_str("0.91000")),
        exit_price=Price(decimal_from_str("0.90999")),
        commission=ZERO,
        slippage=ZERO,
        profit=profit,
    )


def _segment(index: int, initial: Money, deals: list[Deal]) -> SegmentTrades:
    """区間 1 つ。2 件以上なら最後の 1 件を区間の終わりの仮決済にする。

    残高はエンジンと同じ順に 1 件ずつ足し引きし、区間の終わりの資産は「初めの残高 + 確定損益 +
    仮決済の損益」を左から足す（D57 §2.1）。
    """
    closing, open_deals = (deals, []) if len(deals) == 1 else (deals[:-1], deals[-1:])
    balance = initial
    for deal in closing:
        balance = balance - (deal.entry_commission or ZERO)
        balance = balance + deal.gross
        balance = balance - (deal.close_commission or ZERO)
    settled: list[SettledPosition] = []
    for offset, deal in enumerate(open_deals):
        balance = balance - (deal.entry_commission or ZERO)
        settled.append(
            SettledPosition(
                line=_line(len(closing) + offset + 1, deal.realized),
                entry_commission=deal.entry_commission,
            )
        )
    equity = initial + (balance - initial)
    for item in settled:
        equity = equity + item.line.profit
    return SegmentTrades(
        segment_index=index,
        initial_balance=initial,
        settled_equity=equity,
        closed_trades=tuple(_closed(seq, deal) for seq, deal in enumerate(closing, start=1)),
        settled=tuple(settled),
    )


def _path(deals: list[list[Deal]]) -> tuple[SegmentTrades, ...]:
    """区間をつないだ経路。前の区間の終わりの資産を、次の区間の初めの残高にそのまま渡す。"""
    found: list[SegmentTrades] = []
    balance = INITIAL
    for index, items in enumerate(deals):
        segment = _segment(index, balance, items)
        found.append(segment)
        balance = segment.settled_equity
    return tuple(found)


def _usdchf_path(count: int, *, commission: bool) -> tuple[SegmentTrades, ...]:
    """USDCHF の形の 2 区間。区間ごとに `count` 件（T1）。"""
    return _path(
        [
            [
                _usdchf_deal(index + 1 + segment * count, commission=commission)
                for index in range(count)
            ]
            for segment in range(2)
        ]
    )


def _check(segments: tuple[SegmentTrades, ...], final: Money | None = None) -> PathTradeSet:
    return path_trade_set(
        segments,
        initial_balance=segments[0].initial_balance,
        final_balance=segments[-1].settled_equity if final is None else final,
    )


def _segment_gap(segment: SegmentTrades) -> Decimal:
    """区間の損益の合計と、資産の増えた額の差（照合が見る量）。"""
    total = ZERO
    for item in segment.closed_trades:
        total = total + item.trade_profit
    for settled in segment.settled:
        total = total + settled.profit
    return abs(total - (segment.settled_equity - segment.initial_balance)).amount


# --- T1・T2: 丸めだけの差は通る ---------------------------------------------------------


@pytest.mark.parametrize("commission", [False, True], ids=["no-fee", "fee"])
@pytest.mark.parametrize("count", [1, 30, 300])
def test_t1_the_rounding_gap_of_an_inverted_rate_passes(count: int, commission: bool) -> None:
    segments = _usdchf_path(count, commission=commission)
    # 差が 0 の入力では、直す前のコードでも通ってしまう。丸めの差が在ることを先に確かめる。
    assert any(_segment_gap(item) > 0 for item in segments)
    result = _check(segments)
    assert len(result.trades) == 2 * count


def test_t2_one_synthetic_swap_in_a_yen_pair_passes() -> None:
    deals = [_usdjpy_deal(index, swap=index == 7) for index in range(1, 31)]
    segments = _path([deals])
    assert _segment_gap(segments[0]) > 0
    assert len(_check(segments).trades) == 30


# --- T3: 境目 --------------------------------------------------------------------------

#: 勝ち 4,990 円 1 件。規模 1,004,990 円、最後の桁 10^-20 → 許す差 5 × 2 × 10^-20。
_ALLOWED_ONE_TRADE: Final = _yen("0.0000000000000000001")
#: 100 万円台の残高が 28 桁で持てる最後の 1 桁。
_LAST_DIGIT: Final = _yen("0.000000000000000000001")


def _one_win(settled_equity: Money) -> tuple[SegmentTrades, ...]:
    return (
        SegmentTrades(
            segment_index=0,
            initial_balance=INITIAL,
            settled_equity=settled_equity,
            closed_trades=(trade("2020-01-06T00:00:00Z", "2020-01-07T00:00:00Z"),),
            settled=(),
        ),
    )


def test_t3_the_allowed_gap_follows_the_formula() -> None:
    assert path_module.allowed_rounding_gap(INITIAL, [_yen("4990")]) == _ALLOWED_ONE_TRADE.amount
    # D57 §3.1 の人工の例: 100 万円、30 件、損益の絶対値の合計 50 万円。
    profits = [_yen("20000"), _yen("-10000")] * 10 + [_yen("20000")] * 10
    assert len(profits) == 30
    assert path_module.allowed_rounding_gap(INITIAL, profits) == decimal_from_str("1.55E-18")


def test_t3_the_scale_counts_the_size_of_every_profit() -> None:
    """規模は、初めの残高に損益の絶対値を 1 件ずつ足した物（D57 §3.1）。

    規模 4,100 万円で最後の桁は 10^-19、許す差は 5 × 3 × 10^-19。初めの残高だけ、または絶対値を
    取らない和なら規模は 100 万円のままで、許す差は 10 分の 1 になる。
    """
    profits = [_yen("20000000"), _yen("-20000000")]
    assert path_module.allowed_rounding_gap(INITIAL, profits) == decimal_from_str("1.5E-18")


def test_t3_nothing_is_allowed_when_the_scale_is_zero() -> None:
    """残高も損益も 0 なら丸めは起きないので、差を許さない（実装 PR の仮置き 1）。"""
    assert path_module.allowed_rounding_gap(ZERO, []) == 0
    assert path_module.allowed_rounding_gap(ZERO, [ZERO]) == 0


@pytest.mark.parametrize("sign", [1, -1])
def test_t3_the_boundary_of_a_segment(sign: int) -> None:
    exact = _yen("1004990")
    at_limit = exact + _ALLOWED_ONE_TRADE * decimal_from_int(sign)
    assert _check(_one_win(at_limit), final=exact).net == _yen("4990")
    over = at_limit + _LAST_DIGIT * decimal_from_int(sign)
    with pytest.raises(KernelValueError, match="経路の区間 0 .*恒等式"):
        _check(_one_win(over), final=exact)


@pytest.mark.parametrize("sign", [1, -1])
def test_t3_the_boundary_of_the_whole_path(sign: int) -> None:
    exact = _yen("1004990")
    at_limit = exact + _ALLOWED_ONE_TRADE * decimal_from_int(sign)
    assert _check(_one_win(exact), final=at_limit).net == _yen("4990")
    over = at_limit + _LAST_DIGIT * decimal_from_int(sign)
    with pytest.raises(KernelValueError, match="経路の取引の損益の和.*恒等式"):
        _check(_one_win(exact), final=over)


# --- T4〜T6: 本物の誤りでは止まる -------------------------------------------------------


def _drop_a_trade(segment: SegmentTrades) -> SegmentTrades:
    return replace(segment, closed_trades=segment.closed_trades[1:])


def _drop_the_settlement(segment: SegmentTrades) -> SegmentTrades:
    return replace(segment, settled=())


def _drop_an_entry_commission(segment: SegmentTrades) -> SegmentTrades:
    first = segment.closed_trades[0]
    without = replace(
        first,
        entry_commission=None,
        trade_profit=first.realized,
        outcome=trade_outcome(first.realized),
    )
    return replace(segment, closed_trades=(without, *segment.closed_trades[1:]))


@pytest.mark.parametrize("damage", [_drop_a_trade, _drop_the_settlement, _drop_an_entry_commission])
@pytest.mark.parametrize("count", [30, 300])
def test_t4_a_dropped_item_still_stops(
    count: int, damage: Callable[[SegmentTrades], SegmentTrades]
) -> None:
    first, second = _usdchf_path(count, commission=True)
    with pytest.raises(KernelValueError, match=IDENTITY):
        _check((damage(first), second))


def _smallest_deal(*, rate_shift: str) -> Deal:
    """最小の取引（1000 通貨、値動き 1 刻み）。`rate_shift` は円への率だけのずれ。"""
    exit_price = decimal_from_str("0.91001")
    with localcontext(kernel_context()):
        gross = TICK * 1000 * _usdchf_rate(1, exit_price, shift=rate_shift)
    return Deal(gross=Money(gross, JPY), entry_commission=None, close_commission=None)


def test_t5_a_small_error_of_the_conversion_rate_still_stops() -> None:
    (segment,) = _path([[_smallest_deal(rate_shift="0")]])
    _check((segment,))
    shifted = replace(segment, closed_trades=(_closed(1, _smallest_deal(rate_shift="0.001")),))
    with pytest.raises(KernelValueError, match=IDENTITY):
        _check((shifted,))


@pytest.mark.parametrize("count", [30, 300])
def test_t6_profits_that_passed_through_float_still_stop(count: int) -> None:
    first, second = _usdchf_path(count, commission=False)
    through_float = tuple(
        _closed(
            item.trade_seq,
            Deal(_yen(repr(float(item.realized.amount))), None, None),
        )
        for item in first.closed_trades
    )
    with pytest.raises(KernelValueError, match=IDENTITY):
        _check((replace(first, closed_trades=through_float), second))


# --- T7・T12: 局面の表とレポートの 1 行 --------------------------------------------------

_START: Final = UtcTime.parse("2020-01-05T22:00:00Z")
_LABELS: Final = (
    RegimeLabel.UP_HIGH,
    RegimeLabel.UP_LOW,
    RegimeLabel.FLAT_HIGH,
    RegimeLabel.FLAT_LOW,
    RegimeLabel.DOWN_HIGH,
    RegimeLabel.DOWN_LOW,
)
_SPEC: Final = RegimeSpec(
    role=RegimeRole.DISPLAY_ONLY,
    timeframe=RegimeTimeframe.DAILY,
    direction=RegimeDirectionRule(
        ema_bars=2, slope_bars=1, atr_bars=1, dead_band_atr_multiple=decimal_from_str("0.5")
    ),
    volatility=RegimeVolatilityRule(atr_bars=1, median_window_bars=1),
    label_at=RegimeLabelAt.LATEST_AVAILABLE_DAILY_BAR_AT_ENTRY,
)


def _daily_regimes() -> tuple[DailyRegime, ...]:
    return tuple(
        DailyRegime(
            bar_start=_START + timedelta(days=index),
            available_at=_START + timedelta(days=index + 1),
            label=label,
            reason=None,
        )
        for index, label in enumerate(_LABELS)
    )


def _regime_report(found: PathTradeSet, path_net: Money) -> RegimeReport:
    """経路の取引を 7 区分（付けられない日を含む）に順に振り分けた局面の成果物。"""
    return build_regime_report(
        variant=Variant.STANDARD,
        spec=_SPEC,
        daily_series="USDCHF 1d_ny17",
        daily=_daily_regimes(),
        days=(Interval(start=_START, end=_START + timedelta(days=1)),),
        trades=[
            RegimeTrade(
                segment_index=item.segment_index,
                kind=item.kind,
                position_id=item.position_id,
                entry_at=_START + timedelta(days=index % 7, hours=2),
                profit=item.profit,
            )
            for index, item in enumerate(found.trades)
        ],
        initial_balance=INITIAL,
        path_net=path_net,
        favored_regimes=(RegimeLabel.UP_HIGH,),
    )


def _path_trades(segments: tuple[SegmentTrades, ...]) -> PathTradeSet:
    """照合を通さずに組んだ経路の取引の集合（局面の表だけを確かめる入力）。"""
    return PathTradeSet(
        trades=tuple(
            path_module.PathTrade(
                segment_index=segment.segment_index,
                kind=kind,
                position_id=position,
                profit=profit,
            )
            for segment in segments
            for kind, position, profit in [
                *(
                    (PathTradeKind.CLOSED_TRADE, item.position_id, item.trade_profit)
                    for item in segment.closed_trades
                ),
                *(
                    (PathTradeKind.SEGMENT_END_SETTLEMENT, item.line.position_id, item.profit)
                    for item in segment.settled
                ),
            ]
        ),
        currency=JPY,
    )


def _rounded_report(shift: str = "0") -> RegimeReport:
    segments = _usdchf_path(30, commission=True)
    net = segments[-1].settled_equity - INITIAL
    return _regime_report(_path_trades(segments), net + _yen(shift))


def _save_and_read(root: Path, report: RegimeReport) -> RegimeReport | None:
    store = FileSystemExperimentStore(
        root=root,
        experiment_name="rounding",
        experiment_version=1,
        identity_of=lambda _: ExperimentId(digest("rounding")),
        repo_root=root,
    )
    search_directory(store.directory).mkdir(parents=True)
    store.write_regimes(report)
    return read_regime_report(store.directory, report.variant)


def test_t7_the_regime_table_is_shown_with_a_rounding_gap_and_round_trips(tmp_path: Path) -> None:
    report = _rounded_report()
    assert report.regime_net != report.path_net
    assert report.status is RegimeReportStatus.AVAILABLE
    assert report.reason is None
    assert len(report.table) == 7
    assert report.favored is not None
    assert _save_and_read(tmp_path, report) == report


def test_t7_a_shifted_input_is_still_not_reconciled(tmp_path: Path) -> None:
    report = _rounded_report("1")
    assert report.status is RegimeReportStatus.NOT_RECONCILED
    assert report.table == () and report.favored is None
    assert _save_and_read(tmp_path, report) == report


def test_t7_a_report_saved_as_not_reconciled_for_a_rounding_gap_is_still_read(
    tmp_path: Path,
) -> None:
    """直す前のコードが丸めの差で「出せない」と保存した表も、そのまま読める（D57 §3.4）。"""
    before = replace(
        _rounded_report(),
        status=RegimeReportStatus.NOT_RECONCILED,
        reason="直す前のコードの理由",
        table=(),
        favored=None,
    )
    assert _save_and_read(tmp_path, before) == before


def test_t7_a_table_beyond_the_allowed_gap_cannot_be_shown() -> None:
    """読み込みの検査（`RegimeReport`）の境目: ちょうど許す差は通り、最後の 1 桁の超過で止まる。"""
    segments = _one_win(_yen("1004990"))
    report = _regime_report(_path_trades(segments), _yen("4990"))
    at_limit = replace(report, path_net=_yen("4990") + _ALLOWED_ONE_TRADE)
    assert at_limit.status is RegimeReportStatus.AVAILABLE
    with pytest.raises(KernelValueError, match="AVAILABLE"):
        replace(report, path_net=_yen("4990") + _ALLOWED_ONE_TRADE + _LAST_DIGIT)


def test_t12_the_line_of_an_exact_match_is_unchanged() -> None:
    report = _regime_report(_path_trades(_one_win(_yen("1004990"))), _yen("4990"))
    assert "- 局面の損益の和 4990.00（経路の純損益 4990 と一致）" in search_report._regime_lines(
        report
    )


def test_t12_the_line_of_a_rounding_gap_says_so() -> None:
    report = _rounded_report()
    assert report.regime_net is not None and report.path_net is not None
    regime_net, path_net = report.regime_net.amount, report.path_net.amount
    lines = search_report._regime_lines(report)
    assert (
        f"- 局面の損益の和 {regime_net:f}（経路の純損益 {path_net:f} と、丸めの差を除いて一致）"
        in lines
    )
    assert not any("と一致）" in line for line in lines)


# --- T8: 最終検証の run ------------------------------------------------------------------


def _final_totals(
    monkeypatch: pytest.MonkeyPatch, segment: SegmentTrades, run: SegmentTrades
) -> PathTradeTotals:
    """`segment` の取引を材料に、`run` の残高で最終検証の run の照合をする。"""
    entered = UtcTime.parse("2020-02-01T00:00:00Z")
    facts = SegmentTradeFacts(
        closed_trades=segment.closed_trades,
        open_entries=tuple(
            OpenPositionEntry(
                position_id=item.line.position_id,
                entry_at=entered,
                entry_commission=item.entry_commission,
            )
            for item in segment.settled
        ),
    )
    monkeypatch.setattr(loss_side_module, "segment_trade_facts", lambda repository, run_id: facts)
    return run_trade_totals(
        cast("ResultRepository", object()),
        RunId(digest("final run")),
        initial_balance=run.initial_balance,
        settled_equity=run.settled_equity,
        settlement_lines=tuple(item.line for item in segment.settled),
    )


def test_t8_the_final_validation_run_passes_with_a_rounding_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    segment = _usdchf_path(30, commission=True)[0]
    assert _segment_gap(segment) > 0
    assert _final_totals(monkeypatch, segment, segment).trade_count == 30


@pytest.mark.parametrize("damage", [_drop_a_trade, _drop_the_settlement, _drop_an_entry_commission])
def test_t8_the_final_validation_run_still_stops_on_a_dropped_item(
    monkeypatch: pytest.MonkeyPatch, damage: Callable[[SegmentTrades], SegmentTrades]
) -> None:
    segment = _usdchf_path(30, commission=True)[0]
    with pytest.raises(KernelValueError, match=IDENTITY):
        _final_totals(monkeypatch, damage(segment), segment)


# --- T9: 文に額を書かない ----------------------------------------------------------------


def _shows_an_amount(text: str, *amounts: Money) -> bool:
    """文に、渡した額の整数部か小数部の数字の並びがあるか。

    落ちたときに額が記録に出ないよう、有無だけを返す（D57 §6.1、D55 の決定 10）。
    """
    pieces = {piece for item in amounts for piece in f"{abs(item.amount):f}".split(".")}
    return any(piece in text for piece in pieces if len(piece) >= 3)


def _message(call: Callable[[], object]) -> str:
    try:
        call()
    except KernelValueError as exc:
        return str(exc)
    raise AssertionError("止まらなかった")


#: 1 件の損益 7,345.678 円（決済の手数料なし、入場の手数料 21.432 円の前は 7,367.11 円）。
_DISTINCT: Final = Deal(_yen("7367.110"), _yen("21.432"), None)


def _distinct_segment(equity: str) -> tuple[SegmentTrades, ...]:
    return (
        SegmentTrades(
            segment_index=0,
            initial_balance=INITIAL,
            settled_equity=_yen(equity),
            closed_trades=(_closed(1, _DISTINCT),),
            settled=(),
        ),
    )


def test_t9_the_segment_error_shows_no_amount() -> None:
    text = _message(lambda: _check(_distinct_segment("1007345.67892345")))
    shown = _shows_an_amount(
        text, _yen("7345.678"), _yen("7345.67892345"), _yen("1007345.67892345"), _yen("0.00092345")
    )
    assert not shown
    assert text == (
        "経路の区間 0 の取引の損益の和が、資産の増減と合わない（経路の取引の恒等式。取引 1 件。"
        "差は小数点以下 4 桁目から。許す差は小数点以下 19 桁目から。D24 §3.3、仮置き 14、D57）"
    )


def test_t9_the_path_error_shows_no_amount_and_hides_the_size_above_one_yen() -> None:
    segments = _distinct_segment("1007345.678")
    text = _message(lambda: _check(segments, final=_yen("1008888.999")))
    shown = _shows_an_amount(
        text, _yen("7345.678"), _yen("8888.999"), _yen("1008888.999"), _yen("1543.321")
    )
    assert not shown
    assert IDENTITY in text
    assert "差は 1 円以上。" in text


@pytest.mark.parametrize(
    ("shift", "gap"), [("0.00092345", "差は小数点以下 4 桁目から"), ("1543.321", "差は 1 円以上")]
)
def test_t9_the_reason_of_the_regime_table_shows_no_amount(shift: str, gap: str) -> None:
    trades = _path_trades(_distinct_segment("1007345.678"))
    net = _yen("7345.678") + _yen(shift)
    report = _regime_report(trades, net)
    assert report.status is RegimeReportStatus.NOT_RECONCILED
    text = report.reason or ""
    shown = _shows_an_amount(text, _yen("7345.678"), net, _yen(shift))
    assert not shown
    assert gap in text
    # 額は成果物の別の欄に残る（D57 §5）。
    assert report.regime_net == _yen("7345.678") and report.path_net == net


def test_t9_the_trade_record_error_shows_no_amount() -> None:
    record = _closed(1, _DISTINCT)
    text = _message(lambda: replace(record, trade_profit=_yen("8888.999")))
    shown = _shows_an_amount(text, _yen("8888.999"), _yen("7345.678"), _DISTINCT.realized)
    assert not shown
    assert "trade_profit must be realized" in text


# --- T10: 呼び出し側の計算の精度で変わらない ----------------------------------------------


@pytest.mark.parametrize("precision", [2, 60])
def test_t10_the_allowed_gap_does_not_depend_on_the_callers_context(precision: int) -> None:
    segments = _usdchf_path(30, commission=True)
    profits = [item.profit for item in _path_trades(segments).trades]
    expected = path_module.allowed_rounding_gap(INITIAL, profits)
    with localcontext() as context:
        context.prec = precision
        found = path_module.allowed_rounding_gap(INITIAL, profits)
        _check(segments)
        report = _rounded_report()
    assert found == expected
    assert report.status is RegimeReportStatus.AVAILABLE
