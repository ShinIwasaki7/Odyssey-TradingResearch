"""1回の評価の中で、同じ履歴窓を1回だけ読むこと（D65 §3.1 の 2・§3.5「同じ窓を 1 回だけ読む形」）。

高値・安値・終値のように同じ窓の別の項目を読む入力が並ぶ部品では、入力の数だけ同じ足を読んで
いた。入力解決は、読んだ窓を1回の呼び出しの間だけ持ち、2つ目からは読み直さない。**速くする
ための変更であり、答えは変えない**。ここで確かめるのは次の5つ。

1. 読む回数: 系列・窓の種類と長さ・末尾から除く本数・基準の足が全部同じ窓だけを1回にまとめる。
   1つでも違えば別に読む。固定した足から読む窓と、固定しない窓もまとめない。
2. 欠けた窓は、その窓を読む入力の全部に欠損の診断を残す。鮮度の上限は入力ごとに判定する。
3. 読んだ窓は次の評価へ持ち越さない（同じ判断時刻の別の部品にも、次の判断時刻にも）。
4. 待機から再開した評価は、固定した足の窓を読み、遅れなかった場合と同じ入力を部品へ渡す。
5. 入力ごとに読んでいた従来の手順を参照実装として残し、作った多数の読み方の計画で、答え
   （要素・欠損の診断と並び・例外の型と文言）が一致することを確かめる。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from types import MappingProxyType

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import EventId, IdAllocator, RequestId, RunId
from odyssey_fx.common.reason import MissingInputReason
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import Interval, ProcessingPoint, UtcTime
from odyssey_fx.marketdata.domain.bar import Bar, BarKey
from odyssey_fx.marketdata.domain.schedule import DelayScenario, InjectedBarDelay
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.strategy.catalog.features import atr
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import (
    ComponentOutputs,
    ComponentRegistration,
    StatelessImplementation,
    build_registry,
)
from odyssey_fx.strategy.compiler.compiled import (
    CompiledComponent,
    CompileSucceeded,
    InputPlan,
    ResolvedMarketSource,
    ResolvedOutputSource,
    ResolvedSource,
)
from odyssey_fx.strategy.compiler.validate import compile_strategy
from odyssey_fx.strategy.declarations.datatypes import PRICE_V1
from odyssey_fx.strategy.declarations.digest import contract_ref_for
from odyssey_fx.strategy.declarations.entry_policy import BarsDeadline
from odyssey_fx.strategy.declarations.evaluation import EvaluationSchedule, OnBarClose
from odyssey_fx.strategy.declarations.instance import ComponentInstance
from odyssey_fx.strategy.declarations.missing import (
    OnSuperseded,
    WaitDeadlineAction,
    WaitForInput,
)
from odyssey_fx.strategy.declarations.read_spec import (
    BarsWindow,
    CurrentContext,
    DeliveredEvent,
    DurationWindow,
    HistoryWindow,
    LatestAvailable,
    ReadWindow,
)
from odyssey_fx.strategy.declarations.refs import MarketDataField, MarketDataRef
from odyssey_fx.strategy.declarations.specs import InputBinding, IntValue, PortKind
from odyssey_fx.strategy.records.records import OutputRecord
from odyssey_fx.strategy.runtime import evaluator as evaluator_module
from odyssey_fx.strategy.runtime.evaluator import (
    PHASE_NAMES,
    PHASE_P1_FEATURE,
    RuntimeState,
    StrategyEvaluator,
    _history_window_view,
    _missing_reason,
    _Resolution,
    _sample,
    _StepRun,
)
from odyssey_fx.strategy.runtime.ports import (
    HistoryWindowView,
    MarketDataView,
    MissingInputView,
    PublicationBatch,
)
from odyssey_fx.strategy.runtime.requests import (
    Evaluated,
    EvaluationRequest,
    MissingInputDiagnosis,
    ResolvedInputs,
    RuntimeStepResult,
    ValueWindow,
    Waiting,
)
from odyssey_fx.strategy.runtime.waiting import WaitingRequest, WaitUntilTime
from tests.fixtures.strategy.fakes import CollectingSink, FakeContextView, FakeMarketDataView
from tests.fixtures.strategy.phases import BACKTEST_PHASES
from tests.fixtures.strategy.runtime_harness import asof_view, batches
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES, TIMEFRAMES, strategy_a
from tests.fixtures.synthetic import market

H1 = SIGNAL_SERIES
H4 = market.series(timeframe_id="4h_ny17")
HIGH, LOW, CLOSE = MarketDataField.HIGH, MarketDataField.LOW, MarketDataField.CLOSE

#: 週末（2015-01-09 22:00 から 2015-01-11 22:00 まで休場）をまたぐ人工の足。
DATA = Interval(
    start=UtcTime.parse("2015-01-08T22:00:00Z"), end=UtcTime.parse("2015-01-13T22:00:00Z")
)
ALL_BARS: Mapping[SeriesId, tuple[Bar, ...]] = {
    H1: market.make_bars(H1, market.TF_1H, market.calendar(), DATA),
    H4: market.make_bars(H4, market.TF_4H_NY17, market.calendar(), DATA),
}

#: 履歴窓の読み取り1回（固定した足の有無・系列・窓・基準の足・判断時刻・末尾から除く本数）。
Read = tuple[str, SeriesId, HistoryWindowView, UtcTime | None, UtcTime, int]


class CountingView:
    """履歴窓の読み取りを数え、残りはそのまま渡すビュー。"""

    def __init__(self, inner: MarketDataView) -> None:
        self._inner = inner
        self.reads: list[Read] = []

    def history(
        self,
        series: SeriesId,
        window: HistoryWindowView,
        at: UtcTime,
        *,
        end_offset_bars: int = 0,
    ) -> tuple[Bar, ...] | MissingInputView:
        self.reads.append(("latest", series, window, None, at, end_offset_bars))
        return self._inner.history(series, window, at, end_offset_bars=end_offset_bars)

    def history_ending_at(
        self,
        series: SeriesId,
        window: HistoryWindowView,
        base_bar_start: UtcTime,
        at: UtcTime,
        *,
        end_offset_bars: int = 0,
    ) -> tuple[Bar, ...] | MissingInputView:
        self.reads.append(("pinned", series, window, base_bar_start, at, end_offset_bars))
        return self._inner.history_ending_at(
            series, window, base_bar_start, at, end_offset_bars=end_offset_bars
        )

    def latest_available(self, series: SeriesId, at: UtcTime) -> Bar | MissingInputView:
        return self._inner.latest_available(series, at)

    def bar(self, series: SeriesId, bar_start: UtcTime, at: UtcTime) -> Bar | MissingInputView:
        return self._inner.bar(series, bar_start, at)

    def previous_available(
        self,
        series: SeriesId,
        before_bar_start: UtcTime,
        at: UtcTime,
        *,
        max_lookback: HistoryWindowView,
    ) -> Bar | MissingInputView:
        return self._inner.previous_available(
            series, before_bar_start, at, max_lookback=max_lookback
        )

    def expected_latest_key(self, series: SeriesId, at: UtcTime) -> BarKey | None:
        return self._inner.expected_latest_key(series, at)

    def freshness(self, series: SeriesId, bar: Bar) -> UtcTime:
        return self._inner.freshness(series, bar)


class PerInputStepRun(_StepRun):
    """従来の手順の写し: 入力と接続元ごとに、履歴窓を毎回読む（D65 の第1段より前の入力解決）。"""

    def _resolve_inputs(
        self,
        component: CompiledComponent,
        request: EvaluationRequest,
        delivered: Mapping[str, tuple[OutputRecord[object], ...]],
        resumed: WaitingRequest | None,
    ) -> _Resolution:
        resolution = _Resolution()
        for input_name, plan in component.input_plans.items():
            read_spec = plan.read_spec
            pinned = None if resumed is None else resumed.pinned_bars.get(input_name)
            if isinstance(read_spec, LatestAvailable):
                self._resolve_latest(plan, read_spec, pinned, resolution)
            elif isinstance(read_spec, HistoryWindow):
                self._resolve_history_per_input(plan, read_spec, request, pinned, resolution)
            elif isinstance(read_spec, DeliveredEvent):
                self._resolve_delivered(plan, delivered, resumed, resolution)
            elif isinstance(read_spec, CurrentContext):
                self._resolve_context(plan, request, resolution)
        return resolution

    def _resolve_history_per_input(
        self,
        plan: InputPlan,
        read_spec: HistoryWindow,
        request: EvaluationRequest,
        pinned: BarKey | None,
        resolution: _Resolution,
    ) -> None:
        name = plan.input_name
        for index, source in enumerate(plan.sources):
            if isinstance(source, ResolvedOutputSource):
                self._resolve_output_history(plan, read_spec, request, index, source, resolution)
                continue
            assert isinstance(source, ResolvedMarketSource)
            window = _history_window_view(plan.resolved_window, name)
            if pinned is not None:
                bars = self._market_data.history_ending_at(
                    source.series,
                    window,
                    pinned.bar_start,
                    self._now,
                    end_offset_bars=read_spec.exclude_latest_bars,
                )
            else:
                bars = self._market_data.history(
                    source.series,
                    window,
                    self._now,
                    end_offset_bars=read_spec.exclude_latest_bars,
                )
            if not isinstance(bars, tuple):
                self._miss(resolution, name, index, source, _missing_reason(bars))
                continue
            samples = tuple(
                _sample(bar, source, self._market_data.freshness(source.series, bar))
                for bar in bars
            )
            if samples and self._too_old(samples[-1].freshness_time, read_spec.max_age):
                self._miss(resolution, name, index, source, MissingInputReason.MAX_AGE_EXCEEDED)
                continue
            self._add(resolution, name, index, ValueWindow(samples=samples))


# --- 入力解決だけを動かすツール -----------------------------------------------------------


def _allocator() -> IdAllocator:
    return IdAllocator(RunId(ContentDigest.sha256("d" * 64)))


def _compiled_strategy_a() -> CompileSucceeded:
    result = compile_strategy(strategy_a(), INITIAL_CATALOG, TIMEFRAMES)
    assert isinstance(result, CompileSucceeded), result
    return result


STRATEGY_A = _compiled_strategy_a().compiled


def _step_run(view: MarketDataView, at: UtcTime, kind: type[_StepRun] = _StepRun) -> _StepRun:
    """判断時刻 `at` の `step` 1回ぶんの作業場（入力解決だけを呼ぶ）。"""
    evaluator = StrategyEvaluator(
        compiled=STRATEGY_A,
        registry=INITIAL_CATALOG,
        market_data=view,
        context=FakeContextView(),
        sink=CollectingSink(),
        allocator=_allocator(),
    )
    batch = PublicationBatch(batch_id=EventId(1), decision_time=at, phases=BACKTEST_PHASES)
    return kind(evaluator, batch, {name: BACKTEST_PHASES.by_name(name) for name in PHASE_NAMES})


def _plan(
    name: str,
    *sources: ResolvedSource,
    window: ReadWindow | None = None,
    exclude: int = 0,
    max_age: timedelta | None = None,
) -> InputPlan:
    """市場データの読み方の計画（窓があれば履歴窓、無ければ最新1件）。"""
    return InputPlan(
        input_name=name,
        data_type=PRICE_V1,
        kind=PortKind.VALUE,
        read_spec=LatestAvailable(max_age=max_age)
        if window is None
        else HistoryWindow(window=window, max_age=max_age, exclude_latest_bars=exclude),
        sources=sources,
        resolved_window=window,
    )


def _resolve(
    run: _StepRun, plans: Sequence[InputPlan], pinned: Mapping[str, BarKey] | None = None
) -> _Resolution:
    """計画の並びを1回の評価として解決する。`pinned` を渡すと待機から再開した評価になる。"""
    component = replace(
        STRATEGY_A.components[0], input_plans={plan.input_name: plan for plan in plans}
    )
    at = run._now
    request = EvaluationRequest(
        request_id=RequestId(1),
        instance_id=component.instance_id,
        trigger_names=("h1",),
        decision_time=at,
        target_interval=Interval(start=at - timedelta(hours=1), end=at),
    )
    resumed = None
    if pinned is not None:
        resumed = WaitingRequest(
            request=request,
            missing=(),
            started_at=ProcessingPoint(
                time=at, phase=BACKTEST_PHASES.by_name(PHASE_P1_FEATURE), sequence=0
            ),
            deadline_at=WaitUntilTime(at + timedelta(hours=1)),
            on_deadline=WaitDeadlineAction.SKIP_EVALUATION,
            on_superseded=OnSuperseded.KEEP_WAITING,
            pinned_bars=pinned,
        )
    return run._resolve_inputs(component, request, {}, resumed)


def _source(field: MarketDataField, series: SeriesId = H1) -> ResolvedMarketSource:
    return ResolvedMarketSource(series, field)


def _window_of(resolution: _Resolution, name: str) -> ValueWindow:
    ((_, element),) = resolution.elements[name]
    assert isinstance(element, ValueWindow)
    return element


# --- 1. 読む回数 ------------------------------------------------------------------------

NOW = UtcTime.parse("2015-01-12T12:00:00Z")
BARS3, BARS4 = BarsWindow(3), BarsWindow(4)
HOURS3, HOURS4 = DurationWindow(timedelta(hours=3)), DurationWindow(timedelta(hours=4))


def test_high_low_and_close_of_the_same_window_are_read_once() -> None:
    view = CountingView(FakeMarketDataView(ALL_BARS))

    resolution = _resolve(
        _step_run(view, NOW),
        [
            _plan("closes", _source(CLOSE), window=BARS3),
            _plan("highs", _source(HIGH), window=BARS3),
            _plan("lows", _source(LOW), window=BARS3),
        ],
    )

    assert len(view.reads) == 1
    bars = [bar for bar in ALL_BARS[H1] if bar.bar_end <= NOW][-3:]
    for name, field, values in (
        ("closes", CLOSE, [bar.close for bar in bars]),
        ("highs", HIGH, [bar.high for bar in bars]),
        ("lows", LOW, [bar.low for bar in bars]),
    ):
        samples = _window_of(resolution, name).samples
        assert [sample.payload for sample in samples] == values
        assert {sample.source for sample in samples} == {_source(field)}
        assert [sample.subject for sample in samples] == [bar.key for bar in bars]
        assert [sample.freshness_time for sample in samples] == [bar.bar_end for bar in bars]


def test_each_input_keeps_its_own_samples_even_for_the_same_field() -> None:
    """同じ窓・同じ項目でも、入力ごとに別の要素を作る（従来と同じ）。"""
    view = CountingView(FakeMarketDataView(ALL_BARS))
    resolution = _resolve(
        _step_run(view, NOW),
        [_plan("a", _source(HIGH), window=BARS3), _plan("b", _source(HIGH), window=BARS3)],
    )
    first, second = _window_of(resolution, "a"), _window_of(resolution, "b")
    assert len(view.reads) == 1
    assert first == second
    assert all(x is not y for x, y in zip(first.samples, second.samples, strict=True))


@dataclass(frozen=True)
class _Part:
    """「同じ窓」を決める4つの値。"""

    series: SeriesId = H1
    window: ReadWindow = BARS3
    exclude: int = 0
    pinned: BarKey | None = None


_LAST = BarKey(H1, UtcTime.parse("2015-01-12T11:00:00Z"))
_BEFORE = BarKey(H1, UtcTime.parse("2015-01-12T10:00:00Z"))


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param(_Part(), _Part(series=H4), id="series"),
        pytest.param(_Part(), _Part(window=BARS4), id="bar count"),
        pytest.param(_Part(window=HOURS3), _Part(window=HOURS4), id="duration"),
        pytest.param(_Part(), _Part(window=HOURS3), id="window kind"),
        pytest.param(_Part(), _Part(exclude=1), id="end offset"),
        pytest.param(_Part(pinned=_LAST), _Part(pinned=_BEFORE), id="base bar"),
        # 固定した足が期待される最新足と同じでも、固定しない読み取りとはまとめない。
        pytest.param(_Part(), _Part(pinned=_LAST), id="pinned and unpinned"),
        # 除く本数と基準の足を合わせると同じ足になる2つも、別の窓として読む。
        pytest.param(
            _Part(pinned=_LAST, exclude=1), _Part(pinned=_BEFORE), id="same bars, other base"
        ),
    ],
)
def test_windows_that_differ_in_one_part_are_read_separately(first: _Part, second: _Part) -> None:
    """同じ窓の組は1回ずつ、違う窓は別に読む。順番は最初に要った順。"""
    view = CountingView(asof_view(ALL_BARS))
    parts = {"a": first, "b": second, "c": first, "d": second}
    pinned = {name: part.pinned for name, part in parts.items() if part.pinned is not None}

    resolution = _resolve(
        _step_run(view, NOW),
        [
            _plan(name, _source(HIGH, part.series), window=part.window, exclude=part.exclude)
            for name, part in parts.items()
        ],
        pinned,
    )

    assert resolution.missing == {}
    assert view.reads == [
        (
            "latest" if part.pinned is None else "pinned",
            part.series,
            _history_window_view(part.window, "x"),
            None if part.pinned is None else part.pinned.bar_start,
            NOW,
            part.exclude,
        )
        for part in (first, second)
    ]
    assert _window_of(resolution, "a") == _window_of(resolution, "c")
    assert _window_of(resolution, "b") == _window_of(resolution, "d")


def test_the_sources_of_one_input_share_the_read() -> None:
    view = CountingView(FakeMarketDataView(ALL_BARS))
    resolution = _resolve(
        _step_run(view, NOW), [_plan("both", _source(HIGH), _source(LOW), window=BARS3)]
    )
    assert len(view.reads) == 1
    assert [index for index, _ in resolution.elements["both"]] == [0, 1]


# --- 2. 欠損と鮮度は入力ごと ---------------------------------------------------------------


def test_a_missing_window_is_reported_for_every_input_that_wanted_it() -> None:
    view = CountingView(FakeMarketDataView(ALL_BARS))
    early = DATA.start + timedelta(hours=2)

    resolution = _resolve(
        _step_run(view, early),
        [
            _plan("closes", _source(CLOSE), window=BARS3),
            _plan("highs", _source(HIGH), _source(LOW), window=BARS3),
        ],
    )

    reason = MissingInputReason.WARMUP_INSUFFICIENT
    assert len(view.reads) == 1
    assert resolution.elements == {}
    assert resolution.missing == {
        "closes": [(0, MissingInputDiagnosis("closes", _source(CLOSE), reason))],
        "highs": [
            (0, MissingInputDiagnosis("highs", _source(HIGH), reason)),
            (1, MissingInputDiagnosis("highs", _source(LOW), reason)),
        ],
    }


def test_the_age_limit_is_judged_for_each_input() -> None:
    """窓の末尾の足は1時間前に終わっている。上限の短い入力だけが古すぎる。"""
    view = CountingView(FakeMarketDataView(ALL_BARS))
    resolution = _resolve(
        _step_run(view, NOW),
        [
            _plan("loose", _source(LOW), window=BARS3, exclude=1, max_age=timedelta(hours=1)),
            _plan("strict", _source(LOW), window=BARS3, exclude=1, max_age=timedelta(minutes=59)),
            _plan("unlimited", _source(LOW), window=BARS3, exclude=1),
        ],
    )
    assert len(view.reads) == 1
    assert set(resolution.elements) == {"loose", "unlimited"}
    assert resolution.diagnoses() == (
        MissingInputDiagnosis("strict", _source(LOW), MissingInputReason.MAX_AGE_EXCEEDED),
    )


# --- 3. 次の評価へ持ち越さない ---------------------------------------------------------------


def test_another_evaluation_reads_the_window_again() -> None:
    """同じ `step`・同じ判断時刻でも、評価が別なら読み直す。"""
    view = CountingView(FakeMarketDataView(ALL_BARS))
    run = _step_run(view, NOW)
    plans = [_plan("a", _source(HIGH), window=BARS3), _plan("b", _source(LOW), window=BARS3)]

    first = _resolve(run, plans)
    second = _resolve(run, plans)

    assert len(view.reads) == 2
    assert first.elements == second.elements


# --- 4. 戦略を通した検証（待機と再開を含む）------------------------------------------------

#: 遅れる足（11:00 からの1時間足）と、終わる時刻・届く時刻。届く前に次の足が終わる。
LATE_START = UtcTime.parse("2015-01-12T11:00:00Z")
LATE_CLOSE = LATE_START + timedelta(hours=1)
NEXT_CLOSE = LATE_CLOSE + timedelta(hours=1)
ARRIVAL = LATE_CLOSE + timedelta(minutes=90)
FIRST = UtcTime.parse("2015-01-12T06:00:00Z")
LAST = UtcTime.parse("2015-01-12T16:00:00Z")
_KEEP_WAITING = WaitForInput(
    deadline=BarsDeadline(bars=3),
    on_deadline=WaitDeadlineAction.SKIP_EVALUATION,
    on_superseded=OnSuperseded.KEEP_WAITING,
)


def _waiting_atr(seen: list[ResolvedInputs]) -> ComponentRegistration:
    """欠けた窓を待つ `atr`。部品が受け取った入力を `seen` に記録する。"""

    def spy(inputs: ResolvedInputs, parameters: object) -> ComponentOutputs:
        seen.append(inputs)
        return atr.evaluate(inputs, parameters)  # type: ignore[arg-type]

    inputs = {}
    for name, spec in atr.CONTRACT.inputs.items():
        assert isinstance(spec.read_spec, HistoryWindow)
        inputs[name] = replace(spec, read_spec=replace(spec.read_spec, on_missing=_KEEP_WAITING))
    return replace(
        atr.REGISTRATION,
        contract=replace(atr.CONTRACT, version=90, inputs=inputs),
        implementation=StatelessImplementation(evaluate=spy),  # type: ignore[arg-type]
    )


@dataclass(frozen=True)
class _Outcome:
    """戦略を通した結果（判断時刻ごとの戻り値・最後の状態・送出した出力・部品への入力）。"""

    results: Mapping[UtcTime, RuntimeStepResult]
    state: RuntimeState
    emitted: tuple[OutputRecord[object], ...]
    inputs: tuple[ResolvedInputs, ...]
    reads: tuple[Read, ...]

    def range_reads(self, at: UtcTime) -> list[Read]:
        """`atr` の窓（6本）の読み取りのうち、判断時刻 `at` のもの。"""
        window = _history_window_view(BarsWindow(6), "x")
        return [read for read in self.reads if read[2] == window and read[4] == at]


def _run_strategy(*, late: bool) -> _Outcome:
    """検証戦略 A に、高値・安値・終値の同じ窓を読む `atr` を足して動かす。"""
    seen: list[ResolvedInputs] = []
    registration = _waiting_atr(seen)
    registry = build_registry((*INITIAL_CATALOG.registrations.values(), registration))
    schedule = EvaluationSchedule(triggers=(OnBarClose("h1", H1),))
    average_range = ComponentInstance(
        instance_id="range",
        contract_ref=contract_ref_for(registration.contract),
        inputs={
            name: InputBinding(sources=(MarketDataRef(H1, field),))
            for name, field in (("highs", HIGH), ("lows", LOW), ("closes", CLOSE))
        },
        parameters={"period": IntValue(3), "window_bars": IntValue(6)},
        evaluation=schedule,
    )
    base = strategy_a()
    definition = replace(base, components=(*base.components, average_range))
    compiled = compile_strategy(definition, registry, TIMEFRAMES)
    assert isinstance(compiled, CompileSucceeded), compiled
    bars = {H1: ALL_BARS[H1]}
    if late:
        rule = InjectedBarDelay(H1, bar_start=LATE_START, delay=ARRIVAL - LATE_CLOSE)
        bars = {
            H1: market.apply_delay(bars[H1], DelayScenario(id="late", version=1, rules=(rule,)))
        }
    view = CountingView(asof_view(bars))
    sink = CollectingSink()
    evaluator = StrategyEvaluator(
        compiled=compiled.compiled,
        registry=registry,
        market_data=view,
        context=FakeContextView(),
        sink=sink,
        allocator=_allocator(),
    )
    results = {batch.decision_time: evaluator.step(batch) for batch in batches(bars, FIRST, LAST)}
    return _Outcome(
        results=results,
        state=evaluator.state,
        emitted=tuple(sink.records),
        inputs=tuple(seen),
        reads=tuple(view.reads),
    )


def _range_outcomes(result: RuntimeStepResult) -> list[type[object]]:
    return [type(item.outcome) for item in result.evaluations if item.instance_id == "range"]


def test_every_decision_time_reads_the_window_again() -> None:
    run = _run_strategy(late=False)
    assert len(run.results) == 11
    for at, result in run.results.items():
        assert _range_outcomes(result) == [Evaluated]
        assert run.range_reads(at) == [
            ("latest", H1, _history_window_view(BarsWindow(6), "x"), None, at, 0)
        ]
    newest = [inputs.by_name["highs"][0] for inputs in run.inputs]
    assert [
        element.samples[-1].freshness_time for element in newest if isinstance(element, ValueWindow)
    ] == list(run.results)


def test_a_resumed_evaluation_gets_the_inputs_it_would_have_had_without_the_delay() -> None:
    """12:00 に終わる足が 13:30 に届く。12:00 と 13:00 の評価は待ち、13:30 に両方が再開する。

    13:00 には、待っている 12:00 の評価も固定した足で読み直し（まだ欠けている）、続けて 13:00
    の評価が期待される最新足から読む。13:30 には、再開した2つの評価がそれぞれ固定した足の窓を
    1回ずつ読む。どの評価も、読んだ窓をほかの評価へ渡さない。
    """
    on_time, late = _run_strategy(late=False), _run_strategy(late=True)
    window = _history_window_view(BarsWindow(6), "x")

    assert late.range_reads(LATE_CLOSE) == [("latest", H1, window, None, LATE_CLOSE, 0)]
    assert late.range_reads(NEXT_CLOSE) == [
        ("pinned", H1, window, LATE_START, NEXT_CLOSE, 0),
        ("latest", H1, window, None, NEXT_CLOSE, 0),
    ]
    for at in (LATE_CLOSE, NEXT_CLOSE):
        assert _range_outcomes(late.results[at]) == [Waiting]
        (outcome,) = [
            item.outcome for item in late.results[at].evaluations if item.instance_id == "range"
        ]
        assert isinstance(outcome, Waiting)
        assert [(item.input_name, item.source, item.reason) for item in outcome.diagnoses] == [
            (name, _source(field), MissingInputReason.INPUT_MISSING_OR_INVALID)
            for name, field in (("closes", CLOSE), ("highs", HIGH), ("lows", LOW))
        ]
    assert _range_outcomes(late.results[ARRIVAL]) == [Evaluated, Evaluated]
    assert late.range_reads(ARRIVAL) == [
        ("pinned", H1, window, LATE_START, ARRIVAL, 0),
        ("pinned", H1, window, LATE_CLOSE, ARRIVAL, 0),
    ]
    assert late.inputs == on_time.inputs


@pytest.mark.parametrize("late", [False, True])
def test_a_whole_run_equals_the_run_that_read_every_input(
    late: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """評価記録・出力・遷移・待機の出来事・最後の状態が、従来の手順と全部同じ。"""
    shared = _run_strategy(late=late)
    monkeypatch.setattr(evaluator_module, "_StepRun", PerInputStepRun)
    separate = _run_strategy(late=late)

    assert shared.results == separate.results
    assert shared.state == separate.state
    assert shared.emitted == separate.emitted
    assert shared.inputs == separate.inputs
    assert len(shared.reads) < len(separate.reads)


# --- 5. 作った計画で従来の手順と比べる -------------------------------------------------------

_WINDOWS: tuple[ReadWindow, ...] = (BarsWindow(1), BARS3, BarsWindow(6), HOURS3, HOURS4)
_AGES = (None, timedelta(minutes=30), timedelta(hours=2), timedelta(days=2))
_STARTS = {series: tuple(bar.bar_start for bar in bars) for series, bars in ALL_BARS.items()}


@st.composite
def _views(draw: st.DrawFn) -> MarketDataView:
    """足の欠損・公開の遅れ・全分無記録の足を混ぜた本物の as-of ビュー。"""
    bars: dict[SeriesId, tuple[Bar, ...]] = {}
    no_record: dict[SeriesId, frozenset[UtcTime]] = {}
    for series, starts in _STARTS.items():
        absent = draw(st.sets(st.sampled_from(starts[1:]), max_size=4))
        delayed = draw(st.sets(st.sampled_from(starts), max_size=6))
        rules = tuple(
            InjectedBarDelay(series, bar_start=start, delay=timedelta(minutes=minutes))
            for start, minutes in zip(
                sorted(delayed, key=lambda item: item.value),
                draw(st.lists(st.integers(1, 400), min_size=6, max_size=6)),
                strict=False,
            )
        )
        kept = tuple(bar for bar in ALL_BARS[series] if bar.bar_start not in absent)
        bars[series] = market.apply_delay(kept, DelayScenario(id="g", version=1, rules=rules))
        no_record[series] = frozenset(start for start in absent if draw(st.booleans()))
    view = asof_view(bars)
    # 全分無記録の足は MT5 経路の検査報告から決まる。ここでは答えの理由が変わればよいので、
    # 報告を組み立てずに索引だけを置く。
    object.__setattr__(view, "_no_record", MappingProxyType(no_record))
    return view


@st.composite
def _cases(draw: st.DrawFn) -> tuple[UtcTime, list[InputPlan], dict[str, BarKey] | None]:
    """判断時刻と、同じ窓が重なりやすい入力の並びと、待機から再開した評価なら固定した足。

    固定する足は、判断時刻の近くの4本から選ぶ。まだ終わっていない足（未来を読む要求なので
    構造エラーになる）も、ときどき混ざる。
    """
    minutes = draw(st.integers(0, 5 * 24 * 60))
    at = DATA.start + timedelta(minutes=minutes - minutes % 60 if draw(st.booleans()) else minutes)
    plans: list[InputPlan] = []
    pinned: dict[str, BarKey] = {}
    pins = [
        BarKey(series, start)
        for series, starts in _STARTS.items()
        for start in [item for item in starts if item <= at][-4:]
    ]
    for index in range(draw(st.integers(2, 6))):
        name = f"i{index}"
        series = draw(st.sampled_from((H1, H1, H4)))
        sources: list[ResolvedSource] = [
            _source(field, series)
            for field in draw(st.lists(st.sampled_from(MarketDataField), min_size=1, max_size=2))
        ]
        if draw(st.integers(0, 5)) == 0:
            sources.append(ResolvedOutputSource("breakout_level", "level"))
        history = bool(draw(st.integers(0, 4)))
        window: ReadWindow | None = None
        if history:
            only_bars = any(isinstance(item, ResolvedOutputSource) for item in sources)
            window = draw(st.sampled_from(_WINDOWS[:3] if only_bars else _WINDOWS))
        plans.append(
            _plan(
                name,
                *sources,
                window=window,
                exclude=draw(st.integers(0, 2)) if history else 0,
                max_age=draw(st.sampled_from(_AGES)),
            )
        )
        pin = draw(st.sampled_from([None, *(key for key in pins if key.series == series)]))
        if pin is not None:
            pinned[name] = pin
    return at, plans, pinned if draw(st.booleans()) else None


def _answer(
    kind: type[_StepRun],
    view: MarketDataView,
    at: UtcTime,
    plans: Sequence[InputPlan],
    pinned: Mapping[str, BarKey] | None,
) -> tuple[object, list[Read]]:
    """入力解決の答え（並びまで比べられる形。例外は型と文言）と、履歴窓の読み取りの列。"""
    counting = CountingView(view)
    try:
        resolution = _resolve(_step_run(counting, at, kind), plans, pinned)
    except KernelValueError as exc:
        return (type(exc).__name__, str(exc)), counting.reads
    return (
        list(resolution.elements.items()),
        list(resolution.missing.items()),
        resolution.diagnoses(),
        resolution.inputs(),
    ), counting.reads


@given(view=_views(), case=_cases())
@settings(max_examples=200, deadline=None)
def test_generated_plans_are_resolved_like_reading_every_input(
    view: MarketDataView, case: tuple[UtcTime, list[InputPlan], dict[str, BarKey] | None]
) -> None:
    """従来の手順と同じ答えを、従来の読み取りの列から重なりを除いた列だけで出す。"""
    at, plans, pinned = case

    shared, shared_reads = _answer(_StepRun, view, at, plans, pinned)
    separate, separate_reads = _answer(PerInputStepRun, view, at, plans, pinned)

    assert shared == separate
    assert shared_reads == list(dict.fromkeys(separate_reads))
