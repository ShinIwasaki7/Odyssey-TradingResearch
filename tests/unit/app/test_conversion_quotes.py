"""換算の脚の供給（`SnapshotConversionQuotes`）。

- 能力検査への渡し方（D06 v1.20 案 §19.8）。
- 換算の snapshot から読んだ「開始の時刻と終値」で組んだ経路が、足から組んだ経路と、どの時刻でも
  同じこと（D67 第3.3節。脚が 1 本の EURUSD と、2 本の USDCHF）。

人工の値だけを使う。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app.composition import ConversionInputs
from odyssey_fx.app.conversion import (
    ConversionSource,
    SnapshotConversionQuotes,
    conversion_supply,
)
from odyssey_fx.backtest.domain.policies import ConversionPath
from odyssey_fx.backtest.portfolio.conversion import (
    ConversionFailure,
    ConversionQuotes,
    ConversionUnavailable,
    observe_path,
    resolve_route,
)
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.ids import SnapshotId
from odyssey_fx.common.money import CurrencyCode
from odyssey_fx.common.refs import SnapshotRef
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.application.snapshot_access import ReadableSnapshot, readable_surface
from odyssey_fx.marketdata.domain.access import OANDA_SEALED_CLASSES, AccessClass
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.errors import HoldoutAccessViolation, MarketDataValueError
from odyssey_fx.marketdata.domain.snapshot import PartitionId
from tests.fixtures.backtest.conversion import (
    CONVERSION_POLICY,
    EURUSD,
    MINUTE_REF,
    USDCHF,
    USDJPY,
    FakeQuotes,
    minute_rates,
    minute_series,
    relabel,
    run_converted,
)
from tests.fixtures.backtest.harness import _digest
from tests.fixtures.backtest.paths import RUN_INTERVAL, execution_bars, signal_bars
from tests.fixtures.synthetic import snapshots
from tests.fixtures.synthetic.bar_reads import no_bar_reads


def test_a_conversion_pair_without_1m_bars_is_reported_as_a_failed_capability() -> None:
    """換算の snapshot に USDJPY の系列はあるが 1 分足が無い run は、能力検査の結果を残して止まる。

    経路は組める（USDJPY は集合にある）が脚の系列が無い。snapshot の参照は 1 分足の有無によらず
    持つので、検査の途中で例外にならず `FAILED_CAPABILITY` の成果物が残る（D06 §19.8 の 1）。
    """
    ref = SnapshotRef(snapshot_id=SnapshotId(_digest("usdjpy-without-1m")))
    quotes = SnapshotConversionQuotes(
        symbols=frozenset({EURUSD, USDJPY}),
        minutes={},
        fallback_timeframe=MINUTE_REF,
        snapshots={USDJPY: ref},
    )
    assert quotes.snapshot_of(USDJPY) == ref
    output = run_converted(
        symbol=EURUSD,
        signal_bars=relabel(signal_bars(), EURUSD),
        execution_bars=relabel(execution_bars(), EURUSD),
        run_interval=RUN_INTERVAL,
        quotes=quotes,
        present=frozenset(),
    )
    assert output.result.status is RunStatus.FAILED_CAPABILITY
    report = output.manifest.capability_report.conversion
    assert report is not None and report.route_found is True
    (leg,) = report.legs
    assert (leg.series, leg.snapshot_ref, leg.present) == (minute_series(USDJPY), ref, False)


#: 金曜の引けの前から、週末をまたいで、日曜の開場の後まで。
_SPAN: Final = Interval(
    start=UtcTime.parse("2026-01-09T20:30:00Z"), end=UtcTime.parse("2026-01-11T23:30:00Z")
)


def _part(start: str, end: str) -> Interval:
    return Interval(start=UtcTime.parse(start), end=UtcTime.parse(end))


def _rate(whole: int) -> Callable[[UtcTime], str]:
    """分ごとに違う人工の率（隣の足と取り違えれば、値が変わる）。"""
    return lambda moment: f"{whole}.{int(moment.value.timestamp()) // 60 % 997:03d}"


def _stored(
    store: ParquetSnapshotStore, bars: tuple[Bar, ...]
) -> tuple[PartitionId, ReadableSnapshot]:
    """足を書いた、承認済みの snapshot。"""
    partition = PartitionId(series=bars[0].series, access_class=AccessClass.RESEARCH_HISTORY)
    snapshot = snapshots.readable_for({partition: bars})
    store.write_partition(str(snapshot.snapshot_id), partition, bars)
    return partition, snapshot


def _every_moment() -> Iterator[UtcTime]:
    """データの始まりの前から終わりの後まで、全部の分の、始まり・途中・終わりの直前。"""
    moment = _SPAN.start - timedelta(minutes=5)
    while moment < _SPAN.end + timedelta(minutes=5):
        yield moment
        yield moment + timedelta(seconds=30)
        yield moment + timedelta(minutes=1) - timedelta(microseconds=1)
        moment = moment + timedelta(minutes=1)


def _path(symbol: Symbol, at: UtcTime, quotes: ConversionQuotes) -> ConversionPath | None:
    """決済通貨から円への経路（観測の無い脚があれば `None`）。"""
    settlement = CurrencyCode(str(symbol)[3:])
    route = resolve_route(settlement, CurrencyCode("JPY"), quotes.symbols, CONVERSION_POLICY)
    assert route is not None and len(route) == (2 if symbol == USDCHF else 1)
    try:
        return observe_path(route, at, quotes)
    except ConversionUnavailable as missing:
        assert missing.failure is ConversionFailure.NO_OBSERVATION
        return None


@pytest.mark.parametrize("symbol", [EURUSD, USDCHF])
def test_the_minute_closes_give_the_path_of_the_bars_at_every_moment(
    tmp_path: Path, symbol: Symbol
) -> None:
    # 無記録の分を、換算の通貨ペアだけ・執行の通貨ペアだけ・開場の直後に置く。
    traded = minute_rates(
        symbol, _SPAN, _rate(1), holes=[_part("2026-01-09T21:10:00Z", "2026-01-09T21:25:00Z")]
    )
    yen = minute_rates(
        USDJPY,
        _SPAN,
        _rate(150),
        holes=[
            _part("2026-01-09T20:30:00Z", "2026-01-09T20:33:00Z"),
            _part("2026-01-09T21:00:00Z", "2026-01-09T21:01:00Z"),
            _part("2026-01-11T22:00:00Z", "2026-01-11T22:07:00Z"),
        ],
    )
    store = ParquetSnapshotStore(root=tmp_path)
    traded_partition, execution = _stored(store, traded)
    yen_partition, conversion = _stored(store, yen)
    inputs = ConversionInputs(
        snapshot=conversion, allowed_partitions=frozenset({yen_partition}), store=store
    )
    with no_bar_reads():
        quotes = conversion_supply(
            execution=ConversionSource(
                snapshot=execution,
                minutes_of=readable_surface(
                    {traded_partition: traded}, frozenset({traded_partition})
                ).bars_or_empty,
            ),
            conversion=ConversionSource(snapshot=conversion, minutes_of=inputs.minute_closes),
            fallback_timeframe=MINUTE_REF,
        ).quotes
    of_bars = FakeQuotes(symbols=frozenset({symbol, USDJPY}), bars={symbol: traded, USDJPY: yen})
    assert quotes.symbols == of_bars.symbols
    found = [_path(symbol, moment, quotes) for moment in _every_moment()]
    assert found == [_path(symbol, moment, of_bars) for moment in _every_moment()]
    assert found[0] is None and found[-1] is not None
    # 足の鍵は経路を組む所で作るので、上の 2 つが同じでも、引いた足の鍵と同じとは言えない。
    pairs = [USDCHF, USDJPY] if symbol == USDCHF else [USDJPY]
    for moment, path in zip(_every_moment(), found, strict=True):
        if path is not None:
            used = [of_bars.last_minute(pair, moment) for pair in pairs]
            assert [(leg.series, leg.bar_key, leg.observed_at) for leg in path.legs] == [
                (bar.series, bar.key, bar.bar_start) for bar in used if bar is not None
            ]
    assert len({path.rate for path in found if path is not None}) > 100


def test_the_minute_closes_are_read_once_and_only_for_the_allowed_partitions(
    tmp_path: Path,
) -> None:
    store = ParquetSnapshotStore(root=tmp_path)
    partition, snapshot = _stored(store, minute_rates(USDJPY, _SPAN, "150.000"))
    allowed = ConversionInputs(
        snapshot=snapshot, allowed_partitions=frozenset({partition}), store=store
    )
    closes = allowed.minute_closes(partition.series)
    assert len(closes) > 0
    assert allowed.minute_closes(partition.series) is closes
    refused = ConversionInputs(snapshot=snapshot, allowed_partitions=frozenset(), store=store)
    assert len(refused.minute_closes(partition.series)) == 0


@pytest.mark.parametrize(
    ("access_class", "error"),
    [
        (AccessClass.QUARANTINED_UNASSIGNED, HoldoutAccessViolation),
        (AccessClass.LEGACY_HOLDOUT, HoldoutAccessViolation),
        *((sealed, HoldoutAccessViolation) for sealed in sorted(OANDA_SEALED_CLASSES, key=str)),
        (None, MarketDataValueError),
    ],
)
def test_a_partition_no_view_may_read_stops_the_minute_closes_before_any_file(
    tmp_path: Path, access_class: AccessClass | None, error: type[Exception]
) -> None:
    """足に直して読む経路の関門と同じ締め出しを、足を作らない読み口も通る（D03 §6.1）。"""
    store = ParquetSnapshotStore(root=tmp_path)
    partition, snapshot = _stored(store, minute_rates(USDJPY, _SPAN, "150.000"))
    intruder = (
        PartitionId(series=minute_series(EURUSD), access_class=AccessClass.RESEARCH_HISTORY)
        if access_class is None  # 目録に無い partition
        else PartitionId(
            series=partition.series,
            access_class=access_class,
            period_start=(
                UtcTime.parse("2024-01-07T22:00:00Z")
                if access_class in OANDA_SEALED_CLASSES  # 取引週で切る区分
                else None
            ),
        )
    )
    inputs = ConversionInputs(
        snapshot=snapshot,
        allowed_partitions=frozenset({partition, intruder}),
        store=ParquetSnapshotStore(root=tmp_path / "nothing-here"),
    )
    with pytest.raises(error, match="granted to a view|not recorded in the snapshot manifest"):
        inputs.minute_closes(partition.series)
