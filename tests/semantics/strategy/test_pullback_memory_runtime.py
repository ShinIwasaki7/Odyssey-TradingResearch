"""押し目買いの戦略（D36 §8.1 の配線）の、山と谷を覚える部品の休場・欠けた足・作り直し。

D36 §6 の 6、§7 の 11 の (2)〜(4)・12。実装 PR 4 の後半 4b。

戦略ランタイムを本物の as-of ビューで判断時点ごとに動かし
（`tests/fixtures/strategy/runtime_harness.py`）、
使用箇所ごとの覚えたもの（`SwingMemory`）を直接見る。足は人工の 1 分足を本番の受入れで作った
15 分足・1 時間足・4 時間足（`tests/fixtures/strategy/pullback_path.py` の `PATH_GAP`）。欠けた足が
早く窓から出るように、窓だけを登録の関係の下限まで小さくした宣言（`SMALL_WINDOWS`）を使う。
部品と配線は D36 §8.1 のまま。

確かめること（括弧は状態×出来事表 D36 §4.2.1 のマス）:

- 週末の休場をまたいだ最初の 4 時間足は追いつき。窓より古い山と谷を覚えたまま（E3）。
- 欠けた足が窓にある間は見送り、覚えたものは変えない（E7）。
- 欠けた足が窓から出た後の最初の評価は作り直し。山と谷の並びは今の窓だけから（E4）。
- 作り直しの窓に山も谷も上昇も無いとき、直近の山・谷と守っている押し安値を引き継ぎ、出力が
  途切れない（E4、仮置き 32）。
- 引き継いだものが新しいものに置き換わった後は、その時点から始めた run と同じ出力（E3、
  D36 §4.3 の 6）。

値はすべて人工（D36 §7）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

import pytest

from odyssey_fx.common.ids import IdAllocator, RunId
from odyssey_fx.common.money import Price
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.compiler.compiled import CompileSucceeded
from odyssey_fx.strategy.compiler.validate import compile_strategy
from odyssey_fx.strategy.records.payloads import ConditionState, SwingKind, SwingMemory
from odyssey_fx.strategy.records.records import Observation
from odyssey_fx.strategy.runtime.evaluator import StrategyEvaluator
from odyssey_fx.strategy.runtime.requests import Evaluated, EvaluationRecord, Skipped
from tests.fixtures.mt5 import market as m5
from tests.fixtures.strategy import pullback_path as pp
from tests.fixtures.strategy.fakes import CollectingSink, FakeContextView
from tests.fixtures.strategy.runtime_harness import asof_view, batches
from tests.fixtures.synthetic import market

CALENDAR = market.calendar()
STARTS = pp.hour_starts(CALENDAR)
G = pp.PATH_GAP
H4 = market.series(market.USDJPY, "4h_ny17")
H1 = market.series(market.USDJPY, "1h")
M15 = market.series(market.USDJPY, "15m")
TIMEFRAMES = {definition.ref: definition for definition in market.TIMEFRAME_DEFS.values()}


def _end(index: int) -> UtcTime:
    return STARTS[index] + timedelta(hours=1)


def _quarter_end(index: int, position: int) -> UtcTime:
    return STARTS[index] + timedelta(minutes=15 * (position + 1))


@dataclass(frozen=True, slots=True)
class _Stepped:
    """判断時点ごとの出力の値・評価の結果と、指定した時点の後の覚えたもの。"""

    outputs: Mapping[tuple[str, str], Mapping[UtcTime, object]]
    outcomes: Mapping[str, Mapping[UtcTime, object]]
    states: Mapping[UtcTime, Mapping[str, object]]

    def values(self, instance_id: str, name: str) -> Mapping[UtcTime, object]:
        return self.outputs.get((instance_id, name), {})


def _bars(
    root_factory: pytest.TempPathFactory,
    path: pp.PricePath = G,
    unrecorded: tuple[Interval, ...] = (pp.gap_minutes(),),
) -> dict[SeriesId, tuple[Bar, ...]]:
    root = root_factory.mktemp("pullback_gap")
    table = m5.write_rule_files(root)
    rows = m5.minute_rows(
        CALENDAR,
        pp.data_for(path),
        prices=pp.minute_prices(CALENDAR, path),
        unrecorded=unrecorded,
    )
    pending = m5.build_pending(
        CALENDAR, table, [m5.MonthSpec(2025, 12, rows), m5.MonthSpec(2026, 1, rows)]
    )
    found: dict[SeriesId, list[Bar]] = {H4: [], H1: [], M15: []}
    for partition, items in pending.partition_bars.items():
        if partition.series in found:
            found[partition.series].extend(items)
    return {
        series: tuple(sorted(items, key=lambda bar: bar.bar_start.value))
        for series, items in found.items()
    }


def _step(
    bars: Mapping[SeriesId, Sequence[Bar]],
    start: int,
    end: int,
    capture: Sequence[UtcTime],
    windows: Mapping[str, int] = pp.SMALL_WINDOWS,
) -> _Stepped:
    """1 時間足 `start` の始まりから `end` の終わりまで、戦略ランタイムだけを動かす。"""
    outcome = compile_strategy(pp.definition(windows=windows), INITIAL_CATALOG, TIMEFRAMES)
    assert isinstance(outcome, CompileSucceeded), outcome
    sink = CollectingSink()
    evaluator = StrategyEvaluator(
        compiled=outcome.compiled,
        registry=INITIAL_CATALOG,
        market_data=asof_view(bars),
        context=FakeContextView(),
        sink=sink,
        allocator=IdAllocator(RunId(ContentDigest.sha256("9" * 64))),
    )
    outcomes: dict[str, dict[UtcTime, object]] = {}
    states: dict[UtcTime, Mapping[str, object]] = {}
    wanted = set(capture)
    for batch in batches(bars, STARTS[start], _end(end)):
        result = evaluator.step(batch)
        for record in result.evaluations:
            assert isinstance(record, EvaluationRecord)
            outcomes.setdefault(record.instance_id, {})[record.decision_time] = record.outcome
        if batch.decision_time in wanted:
            states[batch.decision_time] = dict(evaluator.state.component_states)
    outputs: dict[tuple[str, str], dict[UtcTime, object]] = {}
    for output in sink.records:
        payload = output.payload
        value = payload.value if isinstance(payload, Observation) else payload
        key = (output.producer.instance_id, output.producer.output_name)
        outputs.setdefault(key, {})[output.decision_time] = value
    return _Stepped(outputs=outputs, outcomes=outcomes, states=states)


#: 4 時間足の窓 28 本 = 1 時間足 112 本。欠けた 4 時間足（1 時間足 296〜299）が窓から出た後の
#: 最初の 4 時間足の確定は、4 時間足 102 本目（1 時間足 408〜411）の確定。
REBUILD_4H = _end(411)
#: 15 分足の窓 20 本が欠けた足（15 分足 1184〜1199）を出た後の最初の 15 分足の確定（15 分足 1219）。
REBUILD_15M = _end(304)
#: 週をまたいだ最初の 4 時間足の確定（月曜。1 時間足 240 は日曜の NY 17 時に始まる）と、その前の
#: 金曜の最後の 4 時間足の確定。
MONDAY = _end(243)
FRIDAY = _end(239)
#: 作り直しの後、上昇が改めて成り立ち守っている押し安値が置き換わる 4 時間足の確定（2 つ目の谷の
#: 4 時間足（1 時間足 520〜523）の右の 3 本の確定）。
REPLACED = _end(535)
LAST = len(G.hours) - 1


@pytest.fixture(scope="module")
def gap_bars(tmp_path_factory: pytest.TempPathFactory) -> dict[SeriesId, tuple[Bar, ...]]:
    return _bars(tmp_path_factory)


@pytest.fixture(scope="module")
def gap_run(gap_bars: dict[SeriesId, tuple[Bar, ...]]) -> _Stepped:
    """1 時間足 112（4 時間足の窓がちょうど満ちる）から最後まで。"""
    capture = (FRIDAY, MONDAY, _end(295), REBUILD_4H - timedelta(hours=4), REBUILD_4H)
    return _step(gap_bars, 112, LAST, capture)


@pytest.fixture(scope="module")
def fresh_run(gap_bars: dict[SeriesId, tuple[Bar, ...]]) -> _Stepped:
    """作り直しの 4 時間足（4 時間足 102 本目）の始まりから始めた run（欠けた足は準備の窓の外）。"""
    return _step(gap_bars, 408, LAST, (REBUILD_4H,))


def _memory(run: _Stepped, moment: UtcTime, instance_id: str) -> SwingMemory:
    memory = run.states[moment][instance_id]
    assert isinstance(memory, SwingMemory)
    return memory


def test_the_first_4h_bar_after_the_weekend_catches_up(gap_run: _Stepped) -> None:
    """休場は足が無いだけで、最後に取り込んだ足（金曜の最後の 4 時間足）は窓に残る（D36 §6 の 6）。

    月曜の最初の確定は追いつき（E3）で、窓（4 時間足 28 本）より古い山と谷を覚えたまま、取り込んだ
    足を 1 本だけ進める。作り直し（E4）なら窓より古い点は残らない。
    """
    friday = _memory(gap_run, FRIDAY, "h4_trend")
    monday = _memory(gap_run, MONDAY, "h4_trend")
    assert isinstance(gap_run.outcomes["h4_trend"][MONDAY], Evaluated)
    assert friday.last_bar_end == FRIDAY
    assert monday.last_bar_end == MONDAY
    window_start = _end(243 - 28 * 4)  # 窓の先頭の 4 時間足の終わり
    older = [point for point in monday.points if point.bar_end < window_start]
    assert older, monday.points
    assert [point.bar_end for point in friday.points if point.bar_end < window_start] == [
        point.bar_end for point in older
    ]


def test_the_missing_4h_bar_skips_until_it_leaves_the_window(gap_run: _Stepped) -> None:
    """欠けた 4 時間足が窓にある間（4 時間足 75〜101 本目の確定）、ダウ理論のトレンドは見送り、
    覚えたものは欠けた足の前のまま（E7）。
    """
    before = _memory(gap_run, _end(295), "h4_trend")
    skipped = {
        moment: outcome
        for moment, outcome in gap_run.outcomes["h4_trend"].items()
        if _end(295) < moment < REBUILD_4H
    }
    assert len(skipped) == 27  # 4 時間足 75〜101 本目
    assert all(isinstance(outcome, Skipped) for outcome in skipped.values())
    assert _memory(gap_run, REBUILD_4H - timedelta(hours=4), "h4_trend") == before
    assert isinstance(gap_run.outcomes["h4_trend"][REBUILD_4H], Evaluated)


def test_the_first_evaluation_after_the_gap_rebuilds_and_carries(gap_run: _Stepped) -> None:
    """作り直し（E4）: 山と谷の並びは今の窓（上げ続けているので山も谷も無い）から作り直すので空。
    直近の山・谷と守っている押し安値は引き継ぐ（仮置き 32）。

    - 並びが空なので上昇は成り立たない（`condition` は偽）。
    - 守っている押し安値（3 回目の谷。欠けた足の前の最後の上昇の判定のときの押し安値）は、窓の
      終値がどれも上にあるので割っておらず、`key_level_intact` は真のまま、価格も出し続ける
      （押し安値を割っていないのに手仕舞いの条件が偽になることが無い）。
    """
    before = _memory(gap_run, _end(295), "h4_trend")
    after = _memory(gap_run, REBUILD_4H, "h4_trend")
    assert after.ready and after.points == ()
    assert after.last_bar_end == REBUILD_4H
    assert before.key_level is not None and after.key_level is not None
    assert after.key_level.kind is SwingKind.LOW
    assert after.key_level.bar_end == before.key_level.bar_end == _end(G.marks["bottom"] - 72)
    assert after.key_level.price == Price(G.level(G.marks["bottom"] - 72))
    # 引き継いだ直近の山・谷は同じ点（種類・価格・足）で、「その足より後」の極値だけが伸びる。
    for old, new in ((before.last_high, after.last_high), (before.last_low, after.last_low)):
        assert old is not None and new is not None
        assert (old.kind, old.price, old.bar_end) == (new.kind, new.price, new.bar_end)
    assert gap_run.values("h4_trend", "condition")[REBUILD_4H] == ConditionState(False)
    assert gap_run.values("h4_trend", "key_level_intact")[REBUILD_4H] == ConditionState(True)
    assert gap_run.values("h4_trend", "key_level")[REBUILD_4H] == after.key_level.price


def test_the_15m_swing_outputs_do_not_stop_after_the_gap(gap_run: _Stepped) -> None:
    """15 分足のスイングハイ・スイングローも、欠けた足が窓から出た後に作り直し、窓に山も谷も無い
    ので直近の山（3 回目の山）・谷（3 回目の谷）を引き継いで出し続ける（仮置き 19・32）。
    """
    assert isinstance(gap_run.outcomes["m15_swing"][REBUILD_15M], Evaluated)
    assert isinstance(gap_run.outcomes["m15_swing"][REBUILD_15M - timedelta(minutes=15)], Skipped)
    high = gap_run.values("m15_swing", "last_high")
    low = gap_run.values("m15_swing", "last_low")
    assert high[REBUILD_15M] == Price(G.level("top"))
    assert low[REBUILD_15M] == Price(G.level("bottom"))
    assert _memory(gap_run, REBUILD_4H, "m15_swing").points == ()


def test_after_the_carried_values_are_replaced_the_run_matches_a_fresh_run(
    gap_run: _Stepped, fresh_run: _Stepped
) -> None:
    """作り直しの時点から始めた run（引き継ぐものを持たない）とは、引き継いだものが新しいものに
    置き換わるまで違い、置き換わった後は同じ（D36 §4.3 の 6）。

    - 作り直しの時点: 並びは同じ（空）で、`condition` は両方とも偽。守っている押し安値は欠けた
      足をまたいだ run だけが持つ（`key_level_intact` が真と偽に分かれる）。
    - 2 つ目の谷が確定して上昇が改めて成り立った 4 時間足の確定（`REPLACED`）で、守っている
      押し安値は両方とも 1 つ目の谷になる。15 分足・1 時間足の山と谷もそれより前に置き換わる。
      そこから最後まで、すべての使用箇所の出力が同じ。
    """
    assert fresh_run.values("h4_trend", "condition")[REBUILD_4H] == ConditionState(False)
    assert fresh_run.values("h4_trend", "key_level_intact")[REBUILD_4H] == ConditionState(False)
    assert REBUILD_4H not in fresh_run.values("h4_trend", "key_level")
    assert _memory(fresh_run, REBUILD_4H, "h4_trend").points == ()

    first_low = Price(G.level("bottom_1"))
    assert gap_run.values("h4_trend", "key_level")[REPLACED] == first_low
    assert fresh_run.values("h4_trend", "key_level")[REPLACED] == first_low
    assert gap_run.values("h4_trend", "condition")[REPLACED] == ConditionState(True)
    before_replaced = REPLACED - timedelta(hours=4)
    assert gap_run.values("h4_trend", "key_level_intact")[before_replaced] == ConditionState(True)
    assert fresh_run.values("h4_trend", "key_level_intact")[before_replaced] == ConditionState(
        False
    )

    def later(run: _Stepped) -> dict[tuple[str, str], dict[UtcTime, object]]:
        return {
            key: {moment: value for moment, value in values.items() if moment >= REPLACED}
            for key, values in run.outputs.items()
        }

    assert later(gap_run) == later(fresh_run)
    assert sum(len(values) for values in later(fresh_run).values()) > 500


def test_a_wave_origin_at_the_old_edge_of_the_window_still_has_a_trailing_level(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """D36 §7 の 13（仮置き 15・28）: 波の起点の谷が窓の古い側（窓 240 本の 4 本目。左に 3 本ある
    最も古い位置）にあり、その後に谷が無いとき、波が有効な 1 時間足の確定では追従の水準も出ている。

    パラメータは D36 §8.1 のまま（波 N = 3・窓 240 本、追従 N = 2・窓 240 本）。窓が最初に満ちる
    1 時間足 239 から、起点が窓を出た後（243 以降）まで、波は有効で、追従の水準は起点の谷 −
    ATR(14)（0.008。上げと下げの足だけなので）のまま出続ける。
    """
    edge = pp.PATH_EDGE
    bars = _bars(tmp_path_factory, edge, ())
    last = len(edge.hours) - 1
    run = _step(bars, 239, last, (), windows=pp.WINDOWS)
    valid = run.values("h1_wave", "valid")
    origin = run.values("h1_wave", "wave_origin")
    trail = run.values("trail_level", "level")
    low = run.values("h1_swing", "last_low")
    hours = [_end(index) for index in range(239, last + 1)]
    expected_trail = Price(edge.level("origin") - Decimal("0.008"))
    for moment in hours:
        assert valid[moment] == ConditionState(True), moment
        assert origin[moment] == Price(edge.level("origin")), moment
        assert low[moment] == Price(edge.level("origin")), moment
        assert trail[moment] == expected_trail, moment
