"""D48 の実装 PR 1 のテスト（研究の画面の「診断」のタブの材料の読み口とキャッシュ）。

すべて人工の値（`tests/unit/tools/d48_diagnostics_fixture.py` が一時のフォルダに書く架空の診断の
ファイルと結末記録）。本物の `runs/`・版のディレクトリ・画面は開かない（D48 §8.4）。D48 §9.1 の
実装 PR 1 のテストの列をここで確かめる。
"""

from __future__ import annotations

import ast
import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.backtest.domain.orders import CloseCause, OrderSide
from odyssey_fx.evaluation.adapters.fs_store import read_trade_diagnostics
from odyssey_fx.evaluation.domain import trade_diagnostics
from odyssey_fx.evaluation.domain.trade_diagnostics import (
    MIN_SEGMENT_TRADES,
    CostRowKind,
    TradeDiagnosticsReport,
)
from odyssey_fx.evaluation.domain.trade_excursions import ExcursionGroup
from odyssey_fx.evaluation.domain.trade_segments import (
    SegmentKind,
    TradingSession,
    TradingWeekday,
)
from odyssey_fx.evaluation.domain.variant import Variant
from tests.unit.tools.d48_diagnostics_fixture import (
    Trade,
    build_report,
    file_path,
    outcome_with,
    payload_of,
    unavailable_report,
    write_payload,
    write_report,
)
from tools.viewer import diagnostics_data
from tools.viewer.diagnostics_data import (
    REASON_BAD_RECORD,
    REASON_FILE_MISSING,
    REASON_MISMATCH,
    REASON_NO_DIGEST,
    CostPremise,
    DiagnosticsCache,
    DiagnosticsState,
    DiagnosticsSummary,
    ExcursionPoints,
    Guarded,
    Missing,
    SegmentPicks,
    VariantDiagnostics,
    VersionDiagnostics,
    cache_path,
    cost_premise,
    read_version_diagnostics,
)

STANDARD, CANDIDATE = Variant.STANDARD, Variant.CANDIDATE


def _losing_book() -> list[Trade]:
    """勝ち 30 件（+900 円）・負け 30 件（−1,100 円）・費用で負けに替わった 2 件（−50 円）。

    手計算: 費用の後の合計 = 30 × 900 − 30 × 1,100 − 2 × 50 = −6,100 円。費用の前の合計 =
    −6,100 ＋ 62 × 100 = 100 円。費用の前は勝ちで後は負けの取引 = 2 件。
    """
    wins = [Trade(900, mfe_r="2", mae_r="0.8") for _ in range(30)]
    losses = [Trade(-1100, mfe_r="1.2", mae_r="1", moves_r=("-0.1", "-0.3", "-0.5", "-0.9"))] * 30
    flipped = [Trade(-50, mfe_r="0.4", mae_r="0.5")] * 2
    return wins + losses + flipped


def _write(directory: Path, *reports: TradeDiagnosticsReport) -> dict[str, Any]:
    return outcome_with({report.variant: write_report(directory, report) for report in reports})


def _read(
    directory: Path, outcome: dict[str, Any] | None, cache: DiagnosticsCache | None = None
) -> VersionDiagnostics:
    return read_version_diagnostics(directory, outcome, cache)


# --- 要点の値（決定 D48-1。値はファイルの値だけ。前提の決定 6・7）-------------------------------


def test_the_summary_copies_the_values_of_the_file(tmp_path: Path) -> None:
    report = build_report(_losing_book())
    outcome = _write(tmp_path, report)
    found = _read(tmp_path, outcome).of(STANDARD)
    assert found.state is DiagnosticsState.AVAILABLE and found.message is None
    summary = found.summary
    assert summary is not None and summary.schema_version == 3
    read = read_trade_diagnostics(tmp_path, STANDARD)
    assert read is not None and read.costs is not None
    costs = {row.kind: row for row in read.costs.rows}
    points = summary.costs
    # 費用の前・後の合計（円）と 1 件あたり平均（R）は、費用の表の GROSS・NET の行の値そのもの。
    assert points.gross_total == Guarded(True, costs[CostRowKind.GROSS].total.amount)  # type: ignore[union-attr]
    assert points.net_total == Guarded(True, costs[CostRowKind.NET].total.amount)  # type: ignore[union-attr]
    assert points.gross_mean_r == Guarded(True, costs[CostRowKind.GROSS].mean_r)
    assert points.net_mean_r == Guarded(True, costs[CostRowKind.NET].mean_r)
    # 手計算の錨（docstring）: 負の値は負のまま（符号を消さない。赤い文字は画面の側）。
    assert points.net_total.value == Decimal("-6100") and points.gross_total.value == Decimal("100")
    assert points.flipped_count == 2 and points.trade_count == 62 and points.currency == "JPY"
    assert summary.r_unavailable_count == 0

    excursions = summary.excursions
    assert isinstance(excursions, ExcursionPoints)
    assert read.excursions is not None and read.excursions.tables is not None
    tables = read.excursions.tables
    win, loss = tables.segments
    assert excursions.reached_loss_count == tables.mfe_reached_loss_count == 30
    assert excursions.reached_loss_share == Guarded(True, tables.mfe_reached_loss_share)
    assert (excursions.loss_r_count, excursions.win_count) == (32, 30)
    assert excursions.win_mfe_median_r == Guarded(True, win.mfe_median_r)
    assert excursions.loss_mfe_median_r == Guarded(True, loss.mfe_median_r)
    assert excursions.win_mae_median_r == Guarded(True, win.mae_median_r)
    assert excursions.loss_mae_median_r == Guarded(True, loss.mae_median_r)
    # 勝った取引のうち最大含み損が 0.75 R 以上の割合は、境目の並びの 3 つ目（0.25・0.5・0.75 R）。
    assert win.mae_shares is not None
    assert excursions.win_mae_share == Guarded(True, win.mae_shares[2]) == Guarded(True, Decimal(1))
    # エントリーの後の値動きは全取引の行だけ（4 時点）。
    all_rows = [row for row in tables.post_entry if row.group is ExcursionGroup.ALL]
    assert [point.horizon_minutes for point in excursions.post_entry] == [15, 60, 240, 1440]
    for point, row in zip(excursions.post_entry, all_rows, strict=True):
        assert point.mean_r == Guarded(True, row.mean_r)
        assert point.favorable_share == Guarded(True, row.favorable_share)
        assert (point.measured_count, point.r_count) == (row.measured_count, row.r_count)


def test_the_count_guard_follows_the_evaluation_side_at_29_and_30(tmp_path: Path) -> None:
    """R が決まる取引が 29 件なら平均（R）を出さず、合計（円）は 30 件で出す（評価の側の印）。"""
    few = [Trade(500) for _ in range(29)] + [Trade(500, risk=None)]
    enough = [Trade(500) for _ in range(30)]
    outcome_few = _write(tmp_path / "few", build_report(few))
    summary = _read(tmp_path / "few", outcome_few).of(STANDARD).summary
    assert summary is not None
    assert summary.costs.gross_mean_r == Guarded(False, None)
    assert summary.costs.gross_total == Guarded(True, Decimal("18000"))
    assert summary.r_unavailable_count == 1
    assert isinstance(summary.excursions, ExcursionPoints)
    assert summary.excursions.win_mfe_median_r.shown is False
    assert all(point.mean_r.shown is False for point in summary.excursions.post_entry)
    # 割合（有利な向き）は測れた取引の件数（30）で守る。
    assert all(point.favorable_share.shown for point in summary.excursions.post_entry)
    outcome_enough = _write(tmp_path / "enough", build_report(enough))
    shown = _read(tmp_path / "enough", outcome_enough).of(STANDARD).summary
    assert shown is not None and shown.costs.gross_mean_r.shown is True
    assert MIN_SEGMENT_TRADES == 30  # テストの 29・30 の前提（画面は 30 を持たない）


def test_a_missing_075_threshold_gives_no_value_instead_of_failing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """評価の側の境目の並びから 0.75 R が無くなっても、値を作らず「値なし」にする。"""
    outcome = _write(tmp_path, build_report(_losing_book()))
    monkeypatch.setattr(
        diagnostics_data, "MAE_THRESHOLDS_R", (Decimal("0.25"), Decimal("0.5"), Decimal("1"))
    )
    summary = _read(tmp_path, outcome).of(STANDARD).summary
    assert summary is not None and isinstance(summary.excursions, ExcursionPoints)
    assert summary.excursions.win_mae_share == Guarded(True, None)


def test_a_schema_4_file_with_width_tables_gives_the_same_summary(tmp_path: Path) -> None:
    """形の版 4（D44 の実装 PR 4。幅の近似の表つき・診断の版 2）も読み、要点は版 3 と同じ値。

    幅の近似の表は要点に入れない（D48 の前提の決定 15）。
    """
    found = {}
    for schema in (3, 4):
        directory = tmp_path / f"schema{schema}"
        report = build_report(_losing_book(), schema=schema)
        if schema == 4:
            assert report.widths is not None and report.widths.rows
        summary = _read(directory, _write(directory, report)).of(STANDARD).summary
        assert summary is not None and summary.schema_version == schema
        found[schema] = summary
    assert found[4].diagnostics_version == 2
    assert replace(found[4], schema_version=3, diagnostics_version=1) == found[3]
    assert not any("width" in name for name in DiagnosticsSummary.__dataclass_fields__)


def test_the_cache_key_takes_the_versions_from_the_evaluation_side(tmp_path: Path) -> None:
    key = diagnostics_data._cache_key(tmp_path, STANDARD, "ab" * 32, "cd" * 32)
    assert (key["schema_version"], key["diagnostics_version"], key["min_trades"]) == (
        trade_diagnostics.TRADE_DIAGNOSTICS_SCHEMA_VERSION,
        trade_diagnostics.DIAGNOSTICS_VERSION,
        trade_diagnostics.MIN_SEGMENT_TRADES,
    )
    # 鍵の版と下限を数で直書きしていない（評価の側の定数の名前から取る）。
    source = Path(diagnostics_data.__file__).read_text(encoding="utf-8")
    body = source[source.index("def _cache_key(") : source.index("def _entry_name(")]
    assert '"schema_version": TRADE_DIAGNOSTICS_SCHEMA_VERSION' in body
    assert '"diagnostics_version": DIAGNOSTICS_VERSION' in body
    assert '"min_trades": MIN_SEGMENT_TRADES' in body


@pytest.mark.parametrize("schema", [1, 2])
def test_old_schema_files_show_the_missing_tables_as_old_form(tmp_path: Path, schema: int) -> None:
    outcome = _write(tmp_path, build_report(_losing_book(), schema=schema))
    summary = _read(tmp_path, outcome).of(STANDARD).summary
    assert summary is not None and summary.schema_version == schema
    old = Missing(old_form=True, reason=None)
    assert old.message == "この版には無い表です（実装の前の形）"
    assert summary.segments == old
    if schema == 1:
        assert summary.excursions == old
    else:
        assert isinstance(summary.excursions, ExcursionPoints)


def test_tables_that_could_not_be_made_carry_their_reason(tmp_path: Path) -> None:
    report = build_report(
        _losing_book(), excursions_reason="1 分足が無い（試験）", segments_reason="暦が無い（試験）"
    )
    summary = _read(tmp_path, _write(tmp_path, report)).of(STANDARD).summary
    assert summary is not None
    assert summary.excursions == Missing(old_form=False, reason="1 分足が無い（試験）")
    assert summary.excursions.message == "この値は出せませんでした（1 分足が無い（試験））"
    assert summary.segments == Missing(old_form=False, reason="暦が無い（試験）")


# --- 無い版・読めない版（D48 §7.1。状態は組ごと）--------------------------------------------------


def test_a_version_without_an_outcome_stopped_and_is_not_read(tmp_path: Path) -> None:
    write_report(tmp_path, build_report(_losing_book()))
    found = _read(tmp_path, None)
    assert {item.state for item in found.variants} == {DiagnosticsState.STOPPED}
    assert found.shared_message == "この版は途中で止まったので、取引の診断はありません。"


def test_a_version_before_the_diagnostics_has_one_sentence(tmp_path: Path) -> None:
    found = _read(tmp_path, outcome_with({}))
    assert {item.state for item in found.variants} == {DiagnosticsState.BEFORE}
    assert found.shared_message is not None and "作り直しません" in found.shared_message


@pytest.mark.parametrize("readable", [True, False])
def test_a_candidate_variant_that_was_not_run_is_not_called_old_or_unreadable(
    tmp_path: Path, readable: bool
) -> None:
    """D68 §3.3: 候補の組の欄が空の結末記録は「実行していない」。診断の欄が壊れていても同じ。"""
    digest = write_report(tmp_path, build_report(_losing_book()))
    outcome = outcome_with({STANDARD: digest})
    if not readable:
        outcome["trade_diagnostics"] = "broken"
    outcome["search"] = {"variants": {"standard": {}, "candidate": None}}
    found = _read(tmp_path, outcome)
    assert found.of(STANDARD).state is (
        DiagnosticsState.AVAILABLE if readable else DiagnosticsState.UNREADABLE
    )
    candidate = found.of(CANDIDATE)
    assert candidate.state is DiagnosticsState.NOT_RUN
    assert candidate.message == "標準の組が満たさなかったので、候補の組は実行していません。"
    assert found.shared_message is None


@pytest.mark.parametrize("search", [None, {}, {"variants": None}, {"variants": {"standard": {}}}])
def test_an_outcome_without_the_candidate_field_is_not_called_not_run(search: Any) -> None:
    assert not diagnostics_data.candidate_not_run({"search": search})


def test_states_are_decided_per_variant(tmp_path: Path) -> None:
    """標準の組は要点、候補の組は記録にダイジェストがあるのにファイルが無い。"""
    digest = write_report(tmp_path, build_report(_losing_book()))
    outcome = outcome_with({STANDARD: digest, CANDIDATE: "0" * 64})
    found = _read(tmp_path, outcome)
    assert found.of(STANDARD).state is DiagnosticsState.AVAILABLE
    candidate = found.of(CANDIDATE)
    assert candidate == VariantDiagnostics(
        CANDIDATE, DiagnosticsState.UNREADABLE, reason=REASON_FILE_MISSING
    )
    assert candidate.message == (
        f"取引の診断のファイルを読めません（{REASON_FILE_MISSING}）。判定は変わりません。"
    )
    assert found.shared_message is None


def test_a_file_without_a_recorded_digest_or_with_another_digest_is_unreadable(
    tmp_path: Path,
) -> None:
    write_report(tmp_path, build_report(_losing_book()))
    assert _read(tmp_path, outcome_with({})).of(STANDARD).reason == REASON_NO_DIGEST
    found = _read(tmp_path, outcome_with({STANDARD: "f" * 64})).of(STANDARD)
    assert (found.state, found.reason) == (DiagnosticsState.UNREADABLE, REASON_MISMATCH)


def test_a_schema_the_reader_does_not_accept_is_unreadable_without_the_path(
    tmp_path: Path,
) -> None:
    payload = payload_of(build_report(_losing_book()))
    payload["schema_version"] = 99
    write_payload(tmp_path, STANDARD, payload)
    found = _read(tmp_path, outcome_with({STANDARD: "a" * 64})).of(STANDARD)
    assert found.state is DiagnosticsState.UNREADABLE
    assert found.reason is not None and found.reason.startswith("読み口が受け付けない: ")
    assert str(tmp_path) not in found.reason and "<版のディレクトリ>" in found.reason
    file_path(tmp_path, STANDARD).write_text("{not json", encoding="utf-8")
    broken = _read(tmp_path, outcome_with({STANDARD: "a" * 64})).of(STANDARD)
    assert broken.state is DiagnosticsState.UNREADABLE and str(tmp_path) not in (
        broken.reason or ""
    )


@pytest.mark.parametrize("obstacle", ["directory", "no_permission"])
def test_a_file_that_cannot_be_opened_is_unreadable_only_for_its_variant(
    tmp_path: Path, obstacle: str
) -> None:
    """片方の組のファイルが開けない（同じ名前のディレクトリ・権限が無い）: その組だけ読めない。"""
    standard = build_report(_losing_book())
    candidate = build_report(_losing_book(), variant=CANDIDATE)
    outcome = _write(tmp_path, standard, candidate)
    path = file_path(tmp_path, CANDIDATE)
    if obstacle == "directory":
        path.unlink()
        path.mkdir()
    else:
        path.chmod(0)
    try:
        cache = DiagnosticsCache(cache_path(tmp_path / "viewer"))
        found = _read(tmp_path, outcome, cache)
    finally:
        if obstacle == "no_permission":
            path.chmod(0o644)
    assert found.of(STANDARD).state is DiagnosticsState.AVAILABLE
    broken = found.of(CANDIDATE)
    if obstacle == "no_permission" and broken.state is DiagnosticsState.AVAILABLE:
        pytest.skip("権限で読みを止められない環境（root など）")
    assert broken.state is DiagnosticsState.UNREADABLE
    assert broken.reason is not None and str(tmp_path) not in broken.reason
    cache.save()
    assert cache.misses == 1  # 開けない組はキャッシュを引かず、キャッシュにも入れない
    entries = json.loads(cache_path(tmp_path / "viewer").read_text(encoding="utf-8"))["entries"]
    assert [name.split("\n")[1] for name in entries] == [STANDARD.value]


def test_a_file_that_says_unavailable_shows_its_reason(tmp_path: Path) -> None:
    outcome = _write(tmp_path, unavailable_report("取引の表が読めない（試験）"))
    found = _read(tmp_path, outcome).of(STANDARD)
    assert found.state is DiagnosticsState.UNAVAILABLE
    assert found.message == (
        "この版の取引の診断は出せませんでした（取引の表が読めない（試験））。判定は変わりません。"
    )


@pytest.mark.parametrize(
    "field",
    [
        "broken",
        ["standard"],
        [{"variant": "standard"}],
        [{"variant": "standard", "digest": "AB" * 32}],  # 大文字は SHA-256 の 16 進でない
        [{"variant": "other", "digest": "ab" * 32}],
        [{"variant": "standard", "digest": "ab" * 32, "extra": 1}],
        # 同じ組が 2 回（後勝ちにしない）
        [
            {"variant": "standard", "digest": "ab" * 32},
            {"variant": "standard", "digest": "cd" * 32},
        ],
    ],
)
def test_a_malformed_digest_field_of_the_outcome_is_unreadable(
    tmp_path: Path, field: object
) -> None:
    digest = write_report(tmp_path, build_report(_losing_book()))
    if isinstance(field, list) and len(field) == 2:
        field[1]["digest"] = digest  # 後ろの値だけがファイルと合っても読めない
    found = _read(tmp_path, {"trade_diagnostics": field})
    assert {item.state for item in found.variants} == {DiagnosticsState.UNREADABLE}
    assert {item.reason for item in found.variants} == {REASON_BAD_RECORD}


# --- 一番良い・悪い区分（決定 D48-2、前提の決定 17〜23）----------------------------------------


def _segment_book() -> list[Trade]:
    """時間帯・向き・曜日の区分の値を決めた人工の取引（R = 1,000 円）。

    - 東京・買い・月: 30 件 +900 円（+0.9 R）。うち 1 件は決済の理由が緊急。
    - ロンドン・売り・火: 30 件 −1,100 円（−1.1 R）。
    - ニューヨーク・買い・水: 29 件 +5,000 円（+5 R）。件数が 29 なので選ばない。決済の理由は緊急。

    選べる区分: 東京 +0.9、ロンドン −1.1、買い (30 × 0.9 + 29 × 5) ÷ 59 ≈ +2.92、売り −1.1、
    月 +0.9、火 −1.1（M = 6）。出した区分: 時間帯 5・向き 2・曜日 5（0 件の土日は出さない）= 12。
    決済の理由の「緊急」（30 件 ≈ +4.86 R）が一番大きいが、選ぶ表に入れない。
    """
    tokyo = [Trade(900, cause=CloseCause.STOP_LOSS)] * 29 + [Trade(900, cause=CloseCause.EMERGENCY)]
    london = [
        Trade(
            -1100,
            side=OrderSide.SELL,
            cause=CloseCause.STOP_LOSS,
            session=TradingSession.LONDON,
            weekday=TradingWeekday.TUESDAY,
        )
    ] * 30
    new_york = [
        Trade(
            5000,
            cause=CloseCause.EMERGENCY,
            session=TradingSession.NEW_YORK,
            weekday=TradingWeekday.WEDNESDAY,
        )
    ] * 29
    return tokyo + london + new_york


def _picks(directory: Path, trades: list[Trade], variant: Variant = STANDARD) -> SegmentPicks:
    outcome = _write(directory, build_report(trades, variant=variant))
    summary = _read(directory, outcome).of(variant).summary
    assert summary is not None and isinstance(summary.segments, SegmentPicks)
    return summary.segments


def test_the_best_and_worst_segments_are_picked_across_three_tables(tmp_path: Path) -> None:
    picks = _picks(tmp_path, _segment_book())
    assert (picks.total, picks.eligible, picks.enough) == (12, 6, True)
    (best,) = picks.best
    assert (best.kind, best.key, best.r_count, best.trade_count) == (
        SegmentKind.SIDE,
        OrderSide.BUY.value,
        59,
        59,
    )
    # 同じ値（−1.1 R）の区分はすべて出す。決済の理由（緊急 +4.86 R）と 29 件の区分は選ばない。
    assert [(item.kind, item.key) for item in picks.worst] == [
        (SegmentKind.SESSION, TradingSession.LONDON.value),
        (SegmentKind.SIDE, OrderSide.SELL.value),
        (SegmentKind.WEEKDAY, TradingWeekday.TUESDAY.value),
    ]
    assert {item.mean_r for item in picks.worst} == {Decimal("-1.1")}
    picked = {(item.kind, item.key) for item in picks.best + picks.worst}
    assert all(kind is not SegmentKind.CLOSE_CAUSE for kind, _ in picked)
    assert (SegmentKind.SESSION, TradingSession.NEW_YORK.value) not in picked


def test_too_few_segments_to_pick_are_not_picked(tmp_path: Path) -> None:
    """東京の 30 件（向きは 15・15、曜日は 6 件ずつ）: 選べる区分は東京の 1 つだけ。"""
    days = [
        TradingWeekday.MONDAY,
        TradingWeekday.TUESDAY,
        TradingWeekday.WEDNESDAY,
        TradingWeekday.THURSDAY,
        TradingWeekday.FRIDAY,
    ]
    trades = [
        Trade(
            300,
            side=OrderSide.BUY if index % 2 else OrderSide.SELL,
            weekday=days[index % 5],
        )
        for index in range(30)
    ]
    picks = _picks(tmp_path, trades)
    assert (picks.eligible, picks.enough, picks.best, picks.worst) == (1, False, (), ())


def test_weekend_rows_are_counted_only_when_they_have_trades(tmp_path: Path) -> None:
    picks = _picks(tmp_path, [*_segment_book(), Trade(100, weekday=TradingWeekday.SATURDAY)])
    assert picks.total == 13


def test_each_variant_picks_with_its_own_values(tmp_path: Path) -> None:
    flipped = [
        Trade(-trade.profit, side=trade.side, session=trade.session, weekday=trade.weekday)
        for trade in _segment_book()
    ]
    standard = build_report(_segment_book())
    candidate = build_report(flipped, variant=CANDIDATE)
    found = _read(tmp_path, _write(tmp_path, standard, candidate))
    picks = {}
    for variant in (STANDARD, CANDIDATE):
        summary = found.of(variant).summary
        assert summary is not None and isinstance(summary.segments, SegmentPicks)
        picks[variant] = summary.segments
    assert [item.key for item in picks[STANDARD].best] == [OrderSide.BUY.value]
    assert [item.key for item in picks[CANDIDATE].best] == [
        TradingSession.LONDON.value,
        OrderSide.SELL.value,
        TradingWeekday.TUESDAY.value,
    ]
    assert [item.key for item in picks[CANDIDATE].worst] == [OrderSide.BUY.value]


# --- キャッシュ（前提の決定 12。D48 §7.2 の E5a・E5b・E7）----------------------------------------


def _forbid_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object) -> None:
        raise AssertionError("the cache should have been used")

    monkeypatch.setattr(diagnostics_data, "read_trade_diagnostics", refuse)


def test_the_cache_is_used_when_every_key_is_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    version = tmp_path / "v1"
    outcome = _write(
        version, build_report(_segment_book()), build_report(_losing_book(), variant=CANDIDATE)
    )
    path = cache_path(tmp_path / "viewer")
    first_cache = DiagnosticsCache(path)
    first = _read(version, outcome, first_cache)
    first_cache.save()
    assert first_cache.misses == 2 and path.is_file()
    _forbid_reading(monkeypatch)
    cache = DiagnosticsCache(path)
    assert _read(version, outcome, cache) == first
    assert (cache.hits, cache.misses) == (2, 0)


@pytest.mark.parametrize("change", ["removed", "rewritten"])
def test_a_changed_file_is_read_again_and_never_shows_the_cached_values(
    tmp_path: Path, change: str
) -> None:
    """記録は同じで、診断のファイルだけを消した・書き換えた版（E5a）。戻せば要点に戻る（E5b）。"""
    version = tmp_path / "v1"
    report = build_report(_losing_book())
    outcome = _write(version, report)
    path = cache_path(tmp_path / "viewer")
    cache = DiagnosticsCache(path)
    assert _read(version, outcome, cache).of(STANDARD).state is DiagnosticsState.AVAILABLE
    cache.save()
    original = file_path(version, STANDARD).read_bytes()
    if change == "removed":
        file_path(version, STANDARD).unlink()
        expected = REASON_FILE_MISSING
    else:
        write_report(version, build_report(_losing_book()[:-1]))
        expected = REASON_MISMATCH
    changed = _read(version, outcome, DiagnosticsCache(path)).of(STANDARD)
    assert (changed.state, changed.reason, changed.summary) == (
        DiagnosticsState.UNREADABLE,
        expected,
        None,
    )
    file_path(version, STANDARD).write_bytes(original)
    restored = _read(version, outcome, DiagnosticsCache(path)).of(STANDARD)
    assert restored.state is DiagnosticsState.AVAILABLE


def test_a_broken_cache_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    version = tmp_path / "v1"
    outcome = _write(version, build_report(_losing_book()))
    path = cache_path(tmp_path / "viewer")
    path.parent.mkdir()
    path.write_text("{broken", encoding="utf-8")
    expected = _read(version, outcome)
    cache = DiagnosticsCache(path)
    assert _read(version, outcome, cache) == expected
    cache.save()
    # 項目の中身だけが壊れていても、使わずに読み直す。
    data = json.loads(path.read_text(encoding="utf-8"))
    (entry,) = data["entries"].values()
    entry["value"]["summary"]["costs"]["trade_count"] = "many"
    path.write_text(json.dumps(data), encoding="utf-8")
    again = DiagnosticsCache(path)
    assert _read(version, outcome, again) == expected and again.misses == 1


def test_a_cache_that_cannot_be_written_does_not_stop_the_screen(tmp_path: Path) -> None:
    """キャッシュの保存先に書けない（フォルダの代わりにファイルがある）: キャッシュを書かずに
    続ける。"""
    version = tmp_path / "v1"
    outcome = _write(version, build_report(_losing_book()))
    (tmp_path / "viewer").write_text("a file, not a folder", encoding="utf-8")
    ticks = iter(range(0, 6000, 60))
    cache = DiagnosticsCache(
        cache_path(tmp_path / "viewer"), clock=lambda: float(next(ticks))
    )  # 途中の書き出しも試す
    found = _read(version, outcome, cache)
    cache.save()
    assert found.of(STANDARD).state is DiagnosticsState.AVAILABLE
    assert (tmp_path / "viewer").is_file()


def test_the_cache_key_carries_the_evaluation_side_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """件数の下限・形の版・診断の版・キャッシュの形の版のどれかが変われば、キャッシュを使わない。"""
    version = tmp_path / "v1"
    outcome = _write(version, build_report(_losing_book()))
    path = cache_path(tmp_path / "viewer")
    cache = DiagnosticsCache(path)
    _read(version, outcome, cache)
    cache.save()
    for name in (
        "MIN_SEGMENT_TRADES",
        "TRADE_DIAGNOSTICS_SCHEMA_VERSION",
        "DIAGNOSTICS_VERSION",
        "CACHE_FORMAT_VERSION",
    ):
        with monkeypatch.context() as patch:
            patch.setattr(diagnostics_data, name, getattr(diagnostics_data, name) + 1)
            again = DiagnosticsCache(path)
            _read(version, outcome, again)
            assert again.hits == 0, name


def test_the_saved_cache_keeps_only_the_versions_of_this_rebuild(tmp_path: Path) -> None:
    outcomes = {
        name: _write(tmp_path / name, build_report(_losing_book())) for name in ("v1", "v2")
    }
    path = cache_path(tmp_path / "viewer")
    cache = DiagnosticsCache(path)
    for name, outcome in outcomes.items():
        _read(tmp_path / name, outcome, cache)
    cache.save()
    assert len(json.loads(path.read_text(encoding="utf-8"))["entries"]) == 2
    only = DiagnosticsCache(path)
    _read(tmp_path / "v2", outcomes["v2"], only)
    only.save()
    (kept,) = json.loads(path.read_text(encoding="utf-8"))["entries"].values()
    assert kept["key"]["directory"].endswith("v2")


def test_a_long_rebuild_writes_the_cache_on_the_way_and_keeps_old_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """作り直しが途中で止められても、読んだ分はキャッシュに残る（まだ引いていない前の項目も残す）。"""
    outcomes = {
        name: _write(tmp_path / name, build_report(_losing_book())) for name in ("v1", "v2")
    }
    path = cache_path(tmp_path / "viewer")
    first = DiagnosticsCache(path)
    _read(tmp_path / "v1", outcomes["v1"], first)
    first.save()
    # v1 のキャッシュがある状態で、v2 だけを読み直す回。読むたびに 1 分たつ時計で、途中で書く。
    ticks = iter(range(0, 6000, 60))
    cache = DiagnosticsCache(path, clock=lambda: float(next(ticks)))
    _read(tmp_path / "v2", outcomes["v2"], cache)
    # `save` を呼ばずに止められた: 途中のキャッシュに v1 と v2 の両方がある。
    names = json.loads(path.read_text(encoding="utf-8"))["entries"]
    assert sorted(Path(name.split("\n")[0]).name for name in names) == ["v1", "v2"]
    _forbid_reading(monkeypatch)
    again = DiagnosticsCache(path)
    _read(tmp_path / "v2", outcomes["v2"], again)
    assert again.hits == 1


# --- 層の決まり（D48 §8.2）---------------------------------------------------------------------

#: 画面のツールが評価の側から import してよい名前（読み口・型・照合・定数だけ）。
_ALLOWED = {
    "ExperimentStatus",
    "SpreadTableMark",
    "KernelValueError",
    "ContentDigest",
    "read_trade_diagnostics",
    "search_directory",
    "trade_diagnostics_name",
    "DIAGNOSTICS_VERSION",
    "MIN_SEGMENT_TRADES",
    "TRADE_DIAGNOSTICS_SCHEMA_VERSION",
    "CostRowKind",
    "TradeDiagnosticsReport",
    "TradeDiagnosticsStatus",
    "trade_diagnostics_digest",
    "MAE_THRESHOLDS_R",
    "ExcursionGroup",
    "ExcursionStatus",
    "SegmentKind",
    "SegmentStatus",
    "TradingWeekday",
    "VARIANTS",
    "Variant",
}


def test_the_viewer_calls_only_the_reader_and_types_of_the_evaluation() -> None:
    source = Path(diagnostics_data.__file__).read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            assert not any(alias.name.startswith("odyssey_fx") for alias in node.names)
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("odyssey_fx"):
            assert not (node.module or "").startswith("odyssey_fx.evaluation.domain.search")
            imported.update(alias.name for alias in node.names)
    assert imported <= _ALLOWED, imported - _ALLOWED
    for name in imported:
        assert not name.startswith(("write", "build", "available_", "unavailable_")), name


# --- 費用の前提（D48 第9.6節の見分け方の表）-----------------------------------------------------

_TABLE_ID = "ab" * 32
_MARK = {"version_id": _TABLE_ID, "fill_count": 0}
_CONFIG = {"spread_table": {"version_id": _TABLE_ID, "research_part_digest": "cd" * 32}}
_MIXED = (
    "## 7. 比較の前提\n\n- 表を使った run 3 本と、固定の幅の run 2 本が混ざっている"
    "（同じ版の中で費用の前提が違う）。\n\n## 8. 試行台帳\n"
)


@pytest.mark.parametrize(
    ("outcome", "experiment", "report", "expected"),
    [
        ({}, {}, "", CostPremise.FIXED),  # 古い記録（欄も設定も無い）
        (None, {}, "", CostPremise.FIXED),
        ({"spread_table": _MARK}, _CONFIG, "", CostPremise.TIME_TABLE),
        ({"spread_table": _MARK}, _CONFIG, _MIXED, CostPremise.MIXED),
        ({}, _CONFIG, "", CostPremise.UNKNOWN),  # 設定だけ
        ({"spread_table": _MARK}, {}, "", CostPremise.UNKNOWN),  # 記録だけ
        ({}, {}, _MIXED, CostPremise.UNKNOWN),  # 固定の幅なのに混ざっていると書いてある
        ({}, _CONFIG, _MIXED, CostPremise.UNKNOWN),
        ({"spread_table": dict(_MARK, version_id="ef" * 32)}, _CONFIG, "", CostPremise.UNKNOWN),
        ({"spread_table": None}, {}, "", CostPremise.UNKNOWN),
        ({"spread_table": "x"}, _CONFIG, "", CostPremise.UNKNOWN),
        ({"spread_table": dict(_MARK, extra=1)}, _CONFIG, "", CostPremise.UNKNOWN),
        ({"spread_table": {"version_id": _TABLE_ID}}, _CONFIG, "", CostPremise.UNKNOWN),
        ({"spread_table": dict(_MARK, version_id="ab")}, _CONFIG, "", CostPremise.UNKNOWN),
        ({"spread_table": dict(_MARK, version_id=1)}, _CONFIG, "", CostPremise.UNKNOWN),
        ({"spread_table": dict(_MARK, fill_count=-1)}, _CONFIG, "", CostPremise.UNKNOWN),
        ({"spread_table": dict(_MARK, fill_count=True)}, _CONFIG, "", CostPremise.UNKNOWN),
        ({"spread_table": _MARK}, {"spread_table": None}, "", CostPremise.UNKNOWN),
        ({"spread_table": _MARK}, {"spread_table": {}}, "", CostPremise.UNKNOWN),
    ],
)
def test_the_cost_premise_follows_the_table(
    outcome: Any, experiment: Any, report: str, expected: CostPremise
) -> None:
    assert cost_premise(outcome, experiment, report) is expected


def test_the_mixed_line_counts_only_in_the_basis_section() -> None:
    elsewhere = _MIXED.replace("## 7. 比較の前提", "## 1. 判定")
    outcome = {"spread_table": _MARK}
    assert cost_premise(outcome, _CONFIG, elsewhere) is CostPremise.TIME_TABLE
