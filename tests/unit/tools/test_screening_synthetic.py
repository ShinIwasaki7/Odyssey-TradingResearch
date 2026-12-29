"""事前スクリーニングの良し悪しを人工のデータで測るツール（D46 §7.2、実装 PR 3）のテスト。

すべて人工の値（人工の値動きと人工の合図）。本物の成績・相場の値・台帳は読まない。日付は時間帯を
決めるためのラベルで、2024 年以降の日付は「作らない」守りのテストにだけ使う（値は作らない）。

- ツールの決定論（同じ種で同じ表。種を変えると変わる）。
- 2024 年以降の日付を作らないこと、候補の線に既定値が無いこと、出力先の守り。
- 人工の値動き（週末に足が無い・時間帯の向きの偏り・続く流れ）と、候補の時刻（決定 D46-P6）。
- 起点の価格が事前スクリーニングの核の `start_price` と同じ作り方であること（決定 D46-P3・D46-I2）。
- 入場に優位性のある合図の足し方、トレーリングストップの参考の列。
- 要約の数え方（カードの分類から 2 つの誤りの割合を数える）。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.backtest.domain.policies import FixedSpread
from odyssey_fx.common.money import Price, PriceOffset, decimal_from_int
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.domain.screening import (
    SCREENING_HORIZON_MINUTES,
    ScreeningSignal,
    ScreeningVerdict,
    start_price,
)
from odyssey_fx.evaluation.domain.trade_excursions import PostEntryMove, PostEntryStatus
from odyssey_fx.evaluation.domain.trade_segments import TradingSession
from odyssey_fx.marketdata.domain.bar import Bar, Provenance, ProvenanceKind
from tests.fixtures.synthetic import market as fixture_market
from tools.screening_synthetic.config import (
    DEFAULT_PERIOD,
    CountLevel,
    GroupKind,
    MarketParams,
    PathKind,
    SignalGroup,
    SignalParams,
    SyntheticConfig,
    SyntheticConfigError,
)
from tools.screening_synthetic.experiment import run_replicate, run_replicates
from tools.screening_synthetic.market import SyntheticMarket, generate_market, points_to_price
from tools.screening_synthetic.report import (
    EXIT_REFERENCE_NOTE,
    TRIAL_UNIT_LABEL,
    build_summary,
    render_markdown,
)
from tools.screening_synthetic.run import OutputLocationError, execute, main
from tools.screening_synthetic.signals import signal_at, signal_count, trailing_r

#: 人工の期間（4 週。日付は時間帯を決めるラベル。2018-01-01 は月曜）。
PERIOD: Final = Interval(
    UtcTime.parse("2018-01-01T00:00:00Z"), UtcTime.parse("2018-01-29T00:00:00Z")
)
#: 4 週で 30 件を超える合図を置く人工の段（年 900 回）。
LEVEL: Final = CountLevel("test", "試験の段", 900)
LINES: Final = (Decimal("0.25"), Decimal("0.5"))
FIXED_NOW: Final = datetime(2026, 12, 17, 0, 0, tzinfo=UTC)


#: テストで実行する組（4 種類を 1 つずつ。値動きの並みは 3 種類）。
GROUPS: Final = (
    SignalGroup(GroupKind.RANDOM),
    SignalGroup(GroupKind.ENTRY_EDGE, Decimal("0.5")),
    SignalGroup(GroupKind.SESSION_BIAS),
    SignalGroup(GroupKind.EXIT_EDGE),
)
RANDOM_ONLY: Final = (SignalGroup(GroupKind.RANDOM),)


def _config(**changes: object) -> SyntheticConfig:
    values: dict[str, object] = {
        "lines": LINES,
        "replicates": 1,
        "period": PERIOD,
        "trials_per_card": 2,
        "permutation_count": 30,
        "groups": GROUPS,
        "count_levels": (LEVEL,),
    }
    values.update(changes)
    return SyntheticConfig(**values)  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def base_market() -> SyntheticMarket:
    return generate_market(MarketParams(), PERIOD, PathKind.BASE, seed=11)


@pytest.fixture(scope="module")
def first_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("repo")
    return execute(_config(), repo_root=root, out=Path("checks/a"), now=lambda: FIXED_NOW)


# --- 決定論 ------------------------------------------------------------------------------------


def test_the_same_seed_gives_the_same_tables(
    first_run: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    root = tmp_path_factory.mktemp("repo-again")
    second = execute(_config(), repo_root=root, out=Path("checks/b"), now=lambda: FIXED_NOW)
    for name in ("config.json", "trials.jsonl", "cards.jsonl", "summary.json", "summary.md"):
        assert (first_run / name).read_bytes() == (second / name).read_bytes(), name


def test_another_seed_gives_other_trials() -> None:
    first = run_replicate(_config(groups=RANDOM_ONLY), 0)
    other = run_replicate(_config(groups=RANDOM_ONLY, seed=1), 0)
    assert [row.screening for row in first.trials] != [row.screening for row in other.trials]
    # 要約と表は、呼び出し元の十進数の文脈によらない（D02 §4.1）。
    config = _config(groups=RANDOM_ONLY)
    summary = build_summary(config, [first])
    text = render_markdown(config, summary, config_digest="0" * 64)
    with localcontext() as context:
        context.prec = 3
        assert build_summary(config, [first]) == summary
        assert render_markdown(config, summary, config_digest="0" * 64) == text


def test_parallel_workers_give_the_same_results() -> None:
    config = _config(groups=RANDOM_ONLY, replicates=2, trials_per_card=1)
    alone = run_replicates(config)
    paired = run_replicates(config, workers=2)
    assert [item.replicate for item in paired] == [0, 1]
    assert [item.trials for item in alone] == [item.trials for item in paired]
    assert [item.cards for item in alone] == [item.cards for item in paired]


def test_the_market_is_the_same_for_the_same_seed(base_market: SyntheticMarket) -> None:
    again = generate_market(MarketParams(), PERIOD, PathKind.BASE, seed=11)
    assert again.close == base_market.close
    assert again.high == base_market.high
    other = generate_market(MarketParams(), PERIOD, PathKind.BASE, seed=12)
    assert other.close != base_market.close


# --- 守り --------------------------------------------------------------------------------------


def test_the_tool_makes_no_date_from_2024() -> None:
    late = Interval(UtcTime.parse("2023-12-01T00:00:00Z"), UtcTime.parse("2024-01-02T00:00:00Z"))
    with pytest.raises(SyntheticConfigError, match="2024-01-01"):
        _config(period=late)
    # 研究期間の終わりちょうどまでは作れる（日付はラベル）。
    edge = Interval(UtcTime.parse("2023-12-01T00:00:00Z"), UtcTime.parse("2024-01-01T00:00:00Z"))
    assert _config(period=edge).period.end == edge.end
    assert DEFAULT_PERIOD.end.value < datetime(2024, 1, 1, tzinfo=UTC)


def test_every_written_date_is_before_2024(first_run: Path) -> None:
    for name in ("config.json", "trials.jsonl", "cards.jsonl", "summary.json", "summary.md"):
        text = (first_run / name).read_text(encoding="utf-8")
        assert "2024-" not in text and "2025-" not in text and "2026-" not in text, name


def test_the_candidate_lines_have_no_default() -> None:
    with pytest.raises(SyntheticConfigError, match="no default line"):
        _config(lines=())
    with pytest.raises(SystemExit):
        main(["--replicates", "1"])
    for bad in ((Decimal("0"),), (Decimal("1"),), (Decimal("0.5"), Decimal("0.25"))):
        with pytest.raises(SyntheticConfigError):
            _config(lines=bad)


@pytest.mark.parametrize("place", ["runs/x", "research/x", "data/x", "docs/x", "runs"])
def test_the_output_is_never_under_the_real_places(tmp_path: Path, place: str) -> None:
    with pytest.raises(OutputLocationError):
        execute(_config(), repo_root=tmp_path, out=Path(place), now=lambda: FIXED_NOW)
    assert not (tmp_path / place).exists()


def test_main_stops_before_running_when_the_output_is_refused(tmp_path: Path) -> None:
    code = main(
        ["--lines", "0.5", "--replicates", "1", "--out", "runs/x", "--repo-root", str(tmp_path)]
    )
    assert code == 2
    assert not (tmp_path / "runs").exists()


def test_existing_files_are_not_overwritten(first_run: Path) -> None:
    root = first_run.parent.parent
    before = (first_run / "summary.json").read_bytes()
    with pytest.raises(OutputLocationError, match="既にある"):
        execute(_config(), repo_root=root, out=Path("checks/a"), now=lambda: FIXED_NOW)
    assert (first_run / "summary.json").read_bytes() == before


def test_the_output_directory_is_claimed_before_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 既にある出力先（空でも）は、計算に入る前に止まる（同じ出力先を指した実行が並んでも上書き
    # しない）。
    (tmp_path / "checks" / "e").mkdir(parents=True)
    calls: list[object] = []
    monkeypatch.setattr(
        "tools.screening_synthetic.run.run_replicates",
        lambda *args, **kwargs: calls.append(args),
    )
    with pytest.raises(OutputLocationError, match="既にある"):
        execute(_config(), repo_root=tmp_path, out=Path("checks/e"), now=lambda: FIXED_NOW)
    assert calls == []
    assert list((tmp_path / "checks" / "e").iterdir()) == []


def test_the_results_do_not_depend_on_the_callers_decimal_context(
    base_market: SyntheticMarket,
) -> None:
    index = base_market.candidate_indexes()[400]
    params = SignalParams()
    expected = (
        points_to_price(110_123),
        signal_at(base_market, index, OrderSide.BUY, params, Decimal("0.25")),
        signal_count(LEVEL, DEFAULT_PERIOD),
    )
    with localcontext() as context:
        context.prec = 4
        found = (
            points_to_price(110_123),
            signal_at(base_market, index, OrderSide.BUY, params, Decimal("0.25")),
            signal_count(LEVEL, DEFAULT_PERIOD),
        )
        signal = found[1]
        trailing = trailing_r(base_market, signal, params)
    assert found == expected
    assert expected[0] == Decimal("110.123")
    assert trailing == trailing_r(base_market, expected[1], params)


# --- 人工の値動きと候補 ------------------------------------------------------------------------


def test_the_weekend_has_no_bar_and_no_candidate(base_market: SyntheticMarket) -> None:
    for index in range(base_market.minutes):
        weekday = base_market.time_of(index).value.weekday()
        assert bool(base_market.present[index]) == (weekday < 5)
    for index in base_market.candidate_indexes():
        assert base_market.time_of(index).value.weekday() < 5


def test_a_candidate_has_its_last_horizon_inside_and_a_published_atr(
    base_market: SyntheticMarket,
) -> None:
    candidates = base_market.candidate_indexes()
    longest = max(SCREENING_HORIZON_MINUTES)
    assert candidates
    assert all(index + longest <= base_market.minutes for index in candidates)
    # 最初の 1 時間足が公開される前（と ATR の本数がそろう前）は候補にならない。
    assert min(candidates) >= 60 * 15
    assert not base_market.is_candidate(base_market.minutes - longest + 1)


def test_the_atr_uses_only_published_hourly_bars(base_market: SyntheticMarket) -> None:
    # 分 i の ATR は、i より前に終わった 1 時間足までの値（同じ時の中では変わらない）。
    index = 60 * 30 + 7
    assert base_market.atr_points(index) == base_market.atr_points(60 * 30)
    assert base_market.atr_points(59) is None


def test_the_atr_is_the_simple_mean_of_the_last_14_true_ranges(
    base_market: SyntheticMarket,
) -> None:
    # 本物の事前スクリーニングと同じ平均の取り方（直近 14 本の真の値幅の単純平均。決定 D46-J3）。
    bars = base_market.hourly_bars()
    for position in (14, 30, len(bars) - 1):
        window = bars[position - 13 : position + 1]
        ranges = []
        for bar in window:
            previous = bars[bars.index(bar) - 1].close.value
            high = bar.high.value
            low = bar.low.value
            ranges.append(max(high - low, abs(high - previous), abs(low - previous)))
        expected = sum(ranges, Decimal(0)) / 14
        after = base_market.index_of(bars[position].bar_end) if position + 1 < len(bars) else None
        if after is None:
            continue
        found = base_market.atr_points(after)
        assert found is not None
        assert abs(points_to_price(found) - expected) < Decimal("1e-20")
    # 14 本の値幅がそろう前（足が 15 本そろう前）は決まらない。
    assert base_market.atr_points(base_market.index_of(bars[13].bar_end)) is None


def test_the_session_bias_moves_only_its_session() -> None:
    params = MarketParams(sigma_points=1e-9, wick_fraction=0.0, bias_points_per_minute=3.0)
    market = generate_market(params, PERIOD, PathKind.SESSION_BIAS, seed=5)
    for index in range(market.minutes):
        if not market.present[index]:
            continue
        delta = market.close[index] - market.open[index]
        expected = 3 if market.session_of(index) is TradingSession.LONDON else 0
        assert delta == expected


def test_the_trend_path_keeps_its_direction_within_an_hour() -> None:
    params = MarketParams(sigma_points=1e-9, wick_fraction=0.0, trend_noise_points=2.0)
    market = generate_market(params, PERIOD, PathKind.TREND, seed=5)
    hour = [
        market.close[index] - market.open[index]
        for index in range(60 * 24, 60 * 25)
        if market.present[index]
    ]
    assert len(set(hour)) == 1


# --- 起点の価格と値動き -------------------------------------------------------------------------


def _bars(market: SyntheticMarket, index: int) -> list[Bar]:
    series = fixture_market.series(timeframe_id="1m")
    found = []
    for minute in range(index, index + 15):
        begin = market.time_of(minute)
        interval = Interval(start=begin, end=begin + timedelta(minutes=1))
        found.append(
            Bar(
                series=series,
                interval=interval,
                open=Price(points_to_price(market.open[minute])),
                high=Price(points_to_price(market.high[minute])),
                low=Price(points_to_price(market.low[minute])),
                close=Price(points_to_price(market.close[minute])),
                volume=decimal_from_int(0),
                available_at=interval.end,
                provenance=Provenance(kind=ProvenanceKind.HISTDATA, source_ref="synthetic"),
            )
        )
    return found


def test_the_entry_price_is_the_core_start_price(base_market: SyntheticMarket) -> None:
    spread = FixedSpread(offset=PriceOffset(points_to_price(base_market.spread_points)))
    for index in base_market.candidate_indexes()[::5000]:
        for side in OrderSide:
            core = start_price(
                side=side,
                decision_time=base_market.time_of(index),
                bars=_bars(base_market, index),
                spread_model=spread,
            )
            assert core is not None
            assert core.value == points_to_price(base_market.point_moves(index, side).entry)


def test_the_moves_use_the_exit_side_close_at_each_horizon(base_market: SyntheticMarket) -> None:
    index = base_market.candidate_indexes()[100]
    spread = base_market.spread_points
    buy = base_market.point_moves(index, OrderSide.BUY)
    sell = base_market.point_moves(index, OrderSide.SELL)
    for position, minutes in enumerate(SCREENING_HORIZON_MINUTES):
        bar = index + minutes - 1
        while not base_market.present[bar]:
            bar -= 1
        close = base_market.close[bar]
        assert buy.moves[position] == close - (base_market.open[index] + spread)
        assert sell.moves[position] == base_market.open[index] - (close + spread)
    window = range(index, index + max(SCREENING_HORIZON_MINUTES))
    top = max(base_market.high[bar] for bar in window if base_market.present[bar])
    bottom = min(base_market.low[bar] for bar in window if base_market.present[bar])
    assert buy.favorable == top - buy.entry
    assert buy.adverse == buy.entry - bottom
    assert sell.favorable == sell.entry - (bottom + spread)
    assert sell.adverse == (top + spread) - sell.entry


def test_the_entry_edge_is_added_after_the_signal(base_market: SyntheticMarket) -> None:
    index = base_market.candidate_indexes()[200]
    params = SignalParams()
    plain = signal_at(base_market, index, OrderSide.SELL, params)
    edged = signal_at(base_market, index, OrderSide.SELL, params, Decimal("0.5"))
    assert plain.price_r == edged.price_r and plain.price_r is not None
    for minutes, before, after in zip(
        SCREENING_HORIZON_MINUTES, plain.moves, edged.moves, strict=True
    ):
        assert before.move is not None and after.move is not None
        share = Decimal(min(minutes, params.edge_window_minutes)) / params.edge_window_minutes
        assert after.move - before.move == Decimal("0.5") * plain.price_r * share
        assert after.move_r is not None and before.move_r is not None
        assert abs(after.move_r - before.move_r - Decimal("0.5") * share) < Decimal("1e-20")
    assert plain.excursion is not None and edged.excursion is not None
    assert edged.excursion.favorable >= plain.excursion.favorable


@pytest.mark.parametrize("side", list(OrderSide))
def test_the_entry_edge_excursion_adds_the_ramp_to_every_bar(
    base_market: SyntheticMarket, side: OrderSide
) -> None:
    index = base_market.candidate_indexes()[300]
    params = SignalParams()
    edge = Decimal("0.25")
    signal = signal_at(base_market, index, side, params, edge)
    assert signal.price_r is not None and signal.excursion is not None
    total = edge * signal.price_r.scaleb(3)
    entry = base_market.point_moves(index, side).entry
    spread = base_market.spread_points
    gains: list[Decimal] = []
    losses: list[Decimal] = []
    for offset in range(max(SCREENING_HORIZON_MINUTES)):
        bar = index + offset
        if not base_market.present[bar]:
            continue
        drift = total * min(offset + 1, params.edge_window_minutes) / params.edge_window_minutes
        if side is OrderSide.BUY:
            gains.append(base_market.high[bar] + drift - entry)
            losses.append(entry - (base_market.low[bar] + drift))
        else:
            gains.append(entry - (base_market.low[bar] - drift + spread))
            losses.append((base_market.high[bar] - drift + spread) - entry)
    assert signal.excursion.favorable == points_to_price(max(gains))
    assert signal.excursion.adverse == points_to_price(max(losses))


def test_the_signal_count_follows_the_years() -> None:
    assert signal_count(CountLevel("yearly", "年", 4), DEFAULT_PERIOD) == 8
    assert signal_count(CountLevel("weekly", "週", 156), DEFAULT_PERIOD) == 311


# --- 出口の参考の列 ----------------------------------------------------------------------------


def _ramp_market() -> SyntheticMarket:
    """人工の並み: 600 分上がり続けた後に下がり続ける（足は 1 点ずつ。幅は 0）。"""
    period = Interval(UtcTime.parse("2018-01-01T00:00:00Z"), UtcTime.parse("2018-01-03T00:00:00Z"))
    minutes = 2880
    closes = [100_000 + k + 1 if k < 600 else 100_600 - (k - 599) for k in range(minutes)]
    opens = [100_000, *closes[:-1]]
    return SyntheticMarket(
        period=period,
        kind=PathKind.BASE,
        spread_points=0,
        present=bytearray([1] * minutes),
        open_=opens,
        high=[max(a, b) for a, b in zip(opens, closes, strict=True)],
        low=[min(a, b) for a, b in zip(opens, closes, strict=True)],
        close=closes,
        sessions=[TradingSession.OTHER] * (minutes // 30),
    )


def _plain_signal(market: SyntheticMarket, index: int, side: OrderSide) -> ScreeningSignal:
    moves = tuple(
        PostEntryMove(
            horizon_minutes=minutes,
            status=PostEntryStatus.MEASURED,
            move=Decimal(0),
            move_pips=Decimal(0),
            move_r=Decimal(0),
        )
        for minutes in SCREENING_HORIZON_MINUTES
    )
    return ScreeningSignal(
        decision_time=market.time_of(index),
        side=side,
        price_r=Decimal("0.050"),
        atr=Decimal("0.050"),
        moves=moves,
        excursion=None,
    )


def test_the_trailing_stop_follows_the_best_close() -> None:
    market = _ramp_market()
    # 買い: 100000 で入り、最も良い終値 100600 から 50 点下の 100550 で閉じる（+11 R）。
    assert trailing_r(market, _plain_signal(market, 0, OrderSide.BUY), SignalParams()) == 11
    # 売り: 100000 で入り、最初のストップロス 100050 に 50 分目で触れる（−1 R）。
    assert trailing_r(market, _plain_signal(market, 0, OrderSide.SELL), SignalParams()) == -1


# --- 要約 --------------------------------------------------------------------------------------


def test_the_summary_counts_the_cards(first_run: Path) -> None:
    summary = json.loads((first_run / "summary.json").read_text(encoding="utf-8"))
    cards = [
        json.loads(line)
        for line in (first_run / "cards.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert summary["synthetic_only"] is True
    assert [row["group"] for row in summary["rows"]] == [group.name for group in GROUPS]
    for row in summary["rows"]:
        assert row["cards"] == 1 and row["trials"] == 2
        own = [card for card in cards if card["group"] == row["group"]]
        for position, line in enumerate(row["lines"]):
            dropped = sum(1 for card in own if card["lines"][position]["verdict"] == "DROP")
            assert line["cards_dropped"] == dropped
            assert (
                line["cards_dropped"] + line["cards_passed"] + line["cards_undecidable"]
                == row["cards"]
            )


def test_the_markdown_says_it_is_synthetic_and_does_not_pick_a_line(first_run: Path) -> None:
    text = (first_run / "summary.md").read_text(encoding="utf-8")
    assert "すべて人工の値" in text
    assert "この表は線を決めない" in text
    # 出口の参考の列の差には、値動きの流れそのものの違いも含まれる、という注記。
    assert EXIT_REFERENCE_NOTE in text
    assert "値動きの流れそのもの" in EXIT_REFERENCE_NOTE
    for word in ("推奨", "おすすめ", "勧め"):
        assert word not in text
    # 人が読む表に内部の名前（組の識別子・時間帯の識別子）を出さない。
    for word in ("random", "entry_edge", "session_bias", "exit_edge", "LONDON"):
        assert word not in text


def test_the_tables_show_the_card_unit_and_the_trial_unit_side_by_side(first_run: Path) -> None:
    # 人間の決定（2026-12-18、仮置き 4・5）: 表にカードの単位と 1 試行の単位の割合を両方出し、
    # 並べて読む。どちらにも 95% の幅を付ける（仮置き 6）。
    text = (first_run / "summary.md").read_text(encoding="utf-8")
    summary = json.loads((first_run / "summary.json").read_text(encoding="utf-8"))
    for line in LINES:
        assert f"線 {line}: {TRIAL_UNIT_LABEL}" in text
    assert "（カードの単位）" in text
    # 表 1〜4 のそれぞれに、線ごとの 1 試行の単位の列がある。
    assert text.count(f"線 {LINES[0]}: {TRIAL_UNIT_LABEL}") == 4
    # どの表も、見出しと各行の列の数がそろう。
    tables: list[list[str]] = []
    previous = False
    for row in text.splitlines():
        if row.startswith("|"):
            if not previous:
                tables.append([])
            tables[-1].append(row)
        previous = row.startswith("|")
    for table in tables:
        assert len({row.count("|") for row in table}) == 1, table[0]
    # 1 試行の単位の値は、要約の数え上げと同じ値と幅。
    random_row = summary["rows"][0]
    for line in random_row["lines"]:
        assert line["trials_total"] == random_row["trials"]
        wilson = line["trial_hit_share_wilson95"]
        assert f"{line['trial_hit_share']}（{wilson[0]}〜{wilson[1]}）" in text


def test_a_strong_entry_edge_passes_and_the_core_classifies_the_card() -> None:
    config = _config(
        replicates=1,
        groups=(SignalGroup(GroupKind.ENTRY_EDGE, Decimal("3")),),
        lines=(Decimal("0.5"),),
    )
    result = run_replicate(config, 0)
    assert [card.verdicts for card in result.cards] == [(ScreeningVerdict.PASS,)]
    summary = build_summary(config, [result])
    assert summary["rows"][0]["lines"][0]["cards_dropped"] == 0
