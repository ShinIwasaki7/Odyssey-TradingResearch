"""出来高不明の足の出来高を読む戦略を、実行の前に止めること（D06 §10.5 の手順2b、D03 §14.20 の 8）。

カタログには出来高を読む部品が無いので、人工の部品（`volume_component.py`）で確かめる。実際の出来高を
持つ出所も今は無いので、範囲のテストだけは、出所 `dukascopy` を「実際の出来高を持つ」と仮に置く。
値はすべて人工。
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.app.volume_reads import volume_bars_of
from odyssey_fx.backtest.application.volume_capability import unknown_volume_reasons, volume_inputs
from odyssey_fx.backtest.trace.manifest import UNKNOWN_VOLUME_REASON, RunManifest
from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.reason import MissingInputReason
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.adapters import report as run_report
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemResultRepository,
    FileSystemResultWriter,
)
from odyssey_fx.marketdata.domain import bar as bar_module
from odyssey_fx.marketdata.domain.bar import Bar, Provenance, ProvenanceKind
from odyssey_fx.marketdata.domain.schedule import SeriesSchedule
from odyssey_fx.marketdata.domain.series import PriceBasis
from odyssey_fx.marketdata.domain.snapshot import SourceFile
from odyssey_fx.strategy.compiler.compiled import InputPlan, ResolvedMarketSource
from odyssey_fx.strategy.declarations.datatypes import VOLUME_V1
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.digest import contract_ref_for
from odyssey_fx.strategy.declarations.missing import UsePrevious
from odyssey_fx.strategy.declarations.read_spec import (
    BarsWindow,
    DurationWindow,
    HistoryWindow,
    InputReadSpec,
    LatestAvailable,
    ReadWindow,
)
from odyssey_fx.strategy.declarations.refs import MarketDataField, MarketDataRef
from odyssey_fx.strategy.declarations.specs import InputBinding, PortKind
from tests.fixtures.backtest import harness
from tests.fixtures.backtest.harness import RunOutput, bars, run_backtest
from tests.fixtures.backtest.paths import (
    DECISION_TIME,
    execution_bars,
    second_breakout_bars,
    signal_bars,
)
from tests.fixtures.strategy.fakes import FakeMarketDataView
from tests.fixtures.strategy.strategy_a import SIGNAL_SERIES, strategy_a
from tests.fixtures.strategy.volume_component import REGISTRATION, volume_component
from tests.fixtures.synthetic import market

RUN: Final = Interval(start=DECISION_TIME, end=DECISION_TIME + timedelta(hours=2))
SOURCES: Final = (
    SourceFile(
        path="raw/USDJPY_1h.csv",
        sha256="a" * 64,
        rows=24,
        symbol=SIGNAL_SERIES.symbol,
        timeframe=SIGNAL_SERIES.timeframe,
        declared_basis=PriceBasis.BID,
        provenance_counts=(("dukascopy", 23), ("histdata", 1)),
    ),
)


@pytest.fixture(autouse=True)
def _catalog() -> Iterator[None]:
    with volume_component():
        yield


@pytest.fixture
def dukascopy_is_known(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        bar_module, "VOLUME_KNOWN_PROVENANCE", frozenset({ProvenanceKind.DUKASCOPY})
    )


def _strategy_reading_volume() -> StrategyDefinition:
    """検証戦略 A の、ブレイクアウトの水準の部品を、出来高も読む物に替えた戦略。"""
    base = strategy_a()
    level, *others = base.components
    volume = InputBinding(sources=(MarketDataRef(SIGNAL_SERIES, MarketDataField.VOLUME),))
    reading = replace(
        level,
        contract_ref=contract_ref_for(REGISTRATION.contract),
        inputs={**level.inputs, "volumes": volume},
    )
    return replace(base, components=(reading, *others))


def _hourly() -> tuple[Bar, ...]:
    """1 時間足 24 本: 窓より 1 本古い足、窓の 20 本、当該足、run の中の 2 本。全部 dukascopy。"""
    first = signal_bars()[0].bar_start - timedelta(hours=1)
    older = bars(SIGNAL_SERIES, first, timedelta(hours=1), [("150", "150", "150", "150")])
    made = (*older, *signal_bars(), *second_breakout_bars())
    assert len(made) == 24
    return tuple(_from(bar, ProvenanceKind.DUKASCOPY) for bar in made)


def _from(bar: Bar, kind: ProvenanceKind) -> Bar:
    return replace(bar, provenance=Provenance(kind=kind, source_ref="tests"))


def _with_unknown(place: int) -> tuple[Bar, ...]:
    made = _hourly()
    return tuple(
        _from(bar, ProvenanceKind.HISTDATA) if index == place else bar
        for index, bar in enumerate(made)
    )


def _run(signal: Sequence[Bar], definition: StrategyDefinition | None = None) -> RunOutput:
    return run_backtest(
        signal_bars=signal,
        execution_bars=execution_bars(),
        run_interval=RUN,
        definition=_strategy_reading_volume() if definition is None else definition,
        sources=SOURCES,
    )


# --- (a) 範囲の中の不明の足が 1 本で拒否 ----------------------------------------------


@pytest.mark.parametrize("place", [1, 10, 22], ids=["一番古い足", "真ん中", "一番新しい足"])
@pytest.mark.usefixtures("dukascopy_is_known")
def test_one_unknown_bar_in_the_range_stops_the_run_before_it_starts(place: int) -> None:
    output = _run(_with_unknown(place))

    assert output.result.status is RunStatus.FAILED_CAPABILITY
    report = output.manifest.capability_report
    (reason,) = report.diagnostics
    assert "breakout_level.volumes" in reason and "histdata" in reason
    assert report.refused_for_unknown_volume
    assert report.sources == SOURCES
    assert output.rows(TraceTable.EVALUATIONS) == ()
    assert output.rows(TraceTable.ORDER_REQUESTS) == ()


@pytest.mark.parametrize("kind", list(ProvenanceKind))
def test_every_provenance_of_today_is_unknown(kind: ProvenanceKind) -> None:
    """今ある出所は、上位足も含めて、どれも実際の出来高を持たない（D03 §2・§14.6・§15.3）。"""
    output = _run(tuple(_from(bar, kind) for bar in _hourly()))
    assert output.result.status is RunStatus.FAILED_CAPABILITY
    assert kind.value in output.manifest.capability_report.diagnostics[0]


def test_a_volume_reader_without_a_known_range_is_refused() -> None:
    """足の範囲を渡し忘れた組み立ては、確かめられないので止める。"""
    compiled = harness.compiled_strategy(_strategy_reading_volume())
    (reason,) = unknown_volume_reasons(compiled, RUN, None)
    assert "cannot be determined" in reason
    (reason,) = unknown_volume_reasons(compiled, RUN, volume_bars_of({}, {}))
    assert "cannot be determined" in reason


# --- (b) 範囲の外の不明の足では拒否しない ----------------------------------------------


@pytest.mark.parametrize("place", [0, 23], ids=["窓より古い足", "末尾から除く足"])
@pytest.mark.usefixtures("dukascopy_is_known")
def test_an_unknown_bar_outside_the_range_does_not_stop_the_run(place: int) -> None:
    output = _run(_with_unknown(place))
    assert output.result.status is RunStatus.COMPLETED
    assert output.manifest.capability_report.diagnostics == ()


@pytest.mark.usefixtures("dukascopy_is_known")
def test_the_range_is_what_the_run_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """範囲の足は、run が実際に読んだ窓の足と同じ。"""
    read: set[UtcTime] = set()

    class Recording(FakeMarketDataView):
        def history(self, *args: Any, **kwargs: Any) -> Any:
            found = super().history(*args, **kwargs)
            if isinstance(found, tuple):
                read.update(bar.bar_start for bar in found)
            return found

    monkeypatch.setattr(harness, "FakeMarketDataView", Recording)
    signal = _hourly()
    assert _run(signal).result.status is RunStatus.COMPLETED

    ((_, plan, series),) = volume_inputs(harness.compiled_strategy(_strategy_reading_volume()))
    found = _range(plan, signal)
    assert series == SIGNAL_SERIES
    assert {bar.bar_start for bar in found} == read


def _range(plan: InputPlan, signal: tuple[Bar, ...], run: Interval = RUN) -> tuple[Bar, ...]:
    schedule = SeriesSchedule(
        series=SIGNAL_SERIES, timeframe_def=market.TF_1H, calendar=harness.CALENDAR
    )
    found = volume_bars_of({SIGNAL_SERIES: signal}, {SIGNAL_SERIES: schedule})(
        SIGNAL_SERIES, plan, run
    )
    assert found is not None
    return found


def _plan(
    read: InputReadSpec, window: ReadWindow | None = None, lookback: ReadWindow | None = None
) -> InputPlan:
    return InputPlan(
        input_name="volumes",
        data_type=VOLUME_V1,
        kind=PortKind.VALUE,
        read_spec=read,
        sources=(ResolvedMarketSource(SIGNAL_SERIES, MarketDataField.VOLUME),),
        resolved_window=window,
        resolved_max_lookback=lookback,
    )


def _going_back(limit: ReadWindow) -> UsePrevious:
    reasons = (MissingInputReason.LATEST_BAR_UNAVAILABLE,)
    return UsePrevious(max_lookback=limit, allowed_reasons=reasons)


THREE_BARS: Final = BarsWindow(3)
THREE_HOURS: Final = DurationWindow(timedelta(hours=3))


@pytest.mark.parametrize(
    ("plan", "first", "last"),
    [
        # run の開始（09:00）の最新足は 21 番、run の終わり（11:00）の最新足は 23 番。
        (_plan(LatestAvailable()), 21, 23),
        (_plan(HistoryWindow(window=THREE_BARS), THREE_BARS), 19, 23),
        (_plan(HistoryWindow(window=THREE_HOURS), THREE_HOURS), 19, 23),
        (_plan(HistoryWindow(window=THREE_BARS, exclude_latest_bars=2), THREE_BARS), 17, 21),
        # 過去値へ遡る読み方: 最新足の 1 本手前から 3 本。
        (
            _plan(
                LatestAvailable(on_missing=_going_back(THREE_BARS)),
                lookback=THREE_BARS,
            ),
            18,
            23,
        ),
        (
            _plan(
                LatestAvailable(on_missing=_going_back(THREE_HOURS)),
                lookback=THREE_HOURS,
            ),
            19,
            23,
        ),
        # データの最初より前まで遡る窓は、ある足の全部。
        (_plan(HistoryWindow(window=BarsWindow(400)), BarsWindow(400)), 0, 23),
    ],
    ids=["最新足", "本数", "経過時間", "末尾を除く", "遡る本数", "遡る時間", "データの前まで"],
)
def test_the_range_follows_how_the_input_reads(plan: InputPlan, first: int, last: int) -> None:
    signal = _hourly()
    assert _range(plan, signal) == signal[first : last + 1]


def test_a_run_before_the_first_bar_reads_nothing() -> None:
    early = Interval(start=RUN.start - timedelta(days=30), end=RUN.end - timedelta(days=30))
    assert _range(_plan(LatestAvailable()), _hourly(), early) == ()


# --- (c) 出来高を読まない run は変わらない --------------------------------------------


def test_a_run_that_does_not_read_volume_is_unchanged() -> None:
    """全部の足の出来高が不明でも通る。変わるのは、報告に出所の内訳が増えることだけ。"""
    signal = tuple(_from(bar, ProvenanceKind.HISTDATA) for bar in _hourly())
    output = _run(signal, strategy_a())
    assert output.result.status is RunStatus.COMPLETED
    assert output.manifest.capability_report.sources == SOURCES

    plain = run_backtest(
        signal_bars=signal,
        execution_bars=execution_bars(),
        run_interval=RUN,
        definition=strategy_a(),
    )
    assert output.tables == plain.tables
    assert output.manifest.run_id == plain.manifest.run_id
    assert output.manifest.config_digest == plain.manifest.config_digest


# --- 保存とレポート --------------------------------------------------------------------


def _saved(root: Path, output: RunOutput) -> RunManifest:
    FileSystemResultWriter(root=root).write(output.result, output.manifest)
    manifest = FileSystemResultRepository(root=root).read_manifest(output.result.run_id)
    assert isinstance(manifest, RunManifest), manifest
    return manifest


def test_the_sources_are_saved_and_shown_only_for_this_refusal(tmp_path: Path) -> None:
    refused = _saved(tmp_path / "refused", _run(_with_unknown(1)))
    assert refused.capability_report.sources == SOURCES
    lines = run_report._capability_lines(refused)
    assert "| USDJPY | 1h@v1 | histdata | 1 |" in lines
    assert "| USDJPY | 1h@v1 | dukascopy | 23 |" in lines

    passed = _saved(tmp_path / "passed", _run(_hourly(), strategy_a()))
    assert passed.capability_report.sources == SOURCES
    assert not any("出所" in line for line in run_report._capability_lines(passed))


def test_the_opening_of_the_saved_reason_is_fixed() -> None:
    """レポートは、保存した理由の書き出しでこの拒否を見分ける。変えると、前の記録で表が消える。"""
    assert UNKNOWN_VOLUME_REASON == "the strategy reads a volume that is not known"
