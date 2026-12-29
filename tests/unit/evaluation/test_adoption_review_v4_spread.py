"""採用審査の規則 版 4 の語彙: 行 2（固定のスプレッド）の `FITS_WHEN_TABLE`（D50 第6.4節、決定
D50-6 (a)。実装 PR 4 の確認ページ 1 回目の答え 5 = A「スワップの版 3 と同じ場合分け（測った値も
残す）」）と、審査台帳の行の 3 項目。

入力はすべて人工の値（完了取引・run の表の使用の印・表の版の識別子は `"a" * 64` などの人工の
64 桁）。版 4 の規則のファイルは版管理に無い（第 7 版の登録の PR で足す。答えの軽い確認）ので、
版管理の版 3 のファイルの文面をテストの中で書き換えて読む。版 1〜3 の規則のダイジェストは登録簿の
固定値のまま変わらないことを確かめる。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from typing import Final

import pytest

from odyssey_fx.app.config import ConfigError, load_calendar
from odyssey_fx.app.config.adoption_review import (
    adoption_review_registry_path,
    adoption_review_rules_path,
    load_adoption_review_registry,
    load_adoption_review_rules,
)
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId
from odyssey_fx.common.money import CurrencyCode
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.adapters.review_store import review_entry_of, review_line_bytes
from odyssey_fx.evaluation.domain.adoption_review import (
    AdoptionReviewEntry,
    AdoptionReviewLine,
    CostFitResult,
    CostFitRow,
    CostModelRow,
    FitOutcome,
    ReviewRules,
    RunSpreadState,
    SpreadRule,
    SpreadTableFitRow,
    cost_model_fit,
)
from odyssey_fx.evaluation.domain.metrics import TradeRecord
from odyssey_fx.evaluation.domain.variant import Paired
from tests.fixtures.evaluation.adoption_review import (
    REPO_ROOT,
    review_entry,
    rules_ref,
    trade,
)

_VERSION: Final = "a" * 64
_OTHER_VERSION: Final = "b" * 64
_V3_PATH: Final = adoption_review_rules_path(REPO_ROOT, 3)
_SWAP_V3: Final = "  swap_rollover: {rule: FITS_WHEN_MODELED}\n"

#: 週の開場（2015-01-04T22:00Z = ニューヨークの日曜 17 時）の直後の取引（行 2-1 の窓の中）。
_AT_OPEN: Final = "2015-01-04T22:15:00Z", "2015-01-04T23:00:00Z"
_WEEK: Final = (
    Interval(
        start=UtcTime.parse("2015-01-04T22:00:00Z"), end=UtcTime.parse("2015-01-09T22:00:00Z")
    ),
)


def _v4_text() -> str:
    text = _V3_PATH.read_text(encoding="utf-8")
    assert text.count("\nversion: 3\n") == 1 and text.count(_SWAP_V3) == 1
    return text.replace("\nversion: 3\n", "\nversion: 4\n").replace(
        _SWAP_V3, _SWAP_V3 + "  fixed_spread: {rule: FITS_WHEN_TABLE}\n"
    )


def _rules(version: int) -> ReviewRules:
    if version == 4:
        rules, _ = load_adoption_review_rules(_V3_PATH, version=4, text=_v4_text())
    else:
        rules, _ = load_adoption_review_rules(
            adoption_review_rules_path(REPO_ROOT, version), version=version
        )
    return rules


def _table(fills: int = 0, version: str = _VERSION) -> RunSpreadState:
    return RunSpreadState(table=True, version_id=version, fill_count=fills)


_FIXED: Final = RunSpreadState(table=False, version_id=None, fill_count=None)


def _fit(
    version: int,
    trades: Sequence[TradeRecord] | None,
    spread_runs: Sequence[RunSpreadState] | None,
) -> CostFitResult:
    return cost_model_fit(
        rules=_rules(version),
        trades=trades,
        intervals=_WEEK,
        calendar=load_calendar(REPO_ROOT / "configs/calendars/fx_ny17_oanda_v1.yaml"),
        symbol=Symbol("USDJPY"),
        account_currency=CurrencyCode("JPY"),
        spread_runs=spread_runs,
        swap_runs=[],
    )


def _row2(result: CostFitResult) -> CostFitRow:
    (found,) = [row for row in result.rows if row.row is CostModelRow.FIXED_SPREAD]
    return found


# --- 規則のファイル（版 4 の語彙。版 1〜3 は変わらない）----------------------------------------


def test_the_digests_of_versions_1_to_3_do_not_change() -> None:
    """`fixed_spread` を書かない版 1〜3 のダイジェストは登録簿の固定値のまま。"""
    registry = load_adoption_review_registry(adoption_review_registry_path(REPO_ROOT))
    for entry in registry[:3]:
        _, found = load_adoption_review_rules(
            adoption_review_rules_path(REPO_ROOT, entry.version), version=entry.version
        )
        assert found == entry.digest
        assert _rules(entry.version).spread_rule is SpreadRule.FIXED_CHECKS


def test_version_4_differs_from_version_3_only_in_the_spread_row() -> None:
    fourth, fourth_digest = load_adoption_review_rules(_V3_PATH, version=4, text=_v4_text())
    third, third_digest = load_adoption_review_rules(_V3_PATH, version=3)
    assert fourth.spread_rule is SpreadRule.FITS_WHEN_TABLE
    assert replace(fourth, version=3, spread_rule=SpreadRule.FIXED_CHECKS) == third
    assert fourth_digest != third_digest


def test_writing_the_fixed_checks_explicitly_changes_the_digest_only() -> None:
    """`fixed_spread: {rule: FIXED_CHECKS}` を書くと材料に入る（書かない版の値は変えない）。"""
    text = _V3_PATH.read_text(encoding="utf-8").replace(
        _SWAP_V3, _SWAP_V3 + "  fixed_spread: {rule: FIXED_CHECKS}\n"
    )
    written, written_digest = load_adoption_review_rules(_V3_PATH, version=3, text=text)
    plain, plain_digest = load_adoption_review_rules(_V3_PATH, version=3)
    assert written == plain
    assert written_digest != plain_digest


def test_an_unknown_spread_rule_is_rejected() -> None:
    with pytest.raises(ConfigError):
        load_adoption_review_rules(
            _V3_PATH, version=4, text=_v4_text().replace("FITS_WHEN_TABLE", "TABLE")
        )


# --- 行 2 の判定（答え 5 = A）--------------------------------------------------------------------


def test_all_table_runs_fit_even_when_fills_crowd_the_weekly_open() -> None:
    """5 本とも表（版は 1 つ）なら、週明けに約定が集まっても `FITS`。表の版と件数の合計を残し、
    行 2-1・2-2 の測った値は今までどおり記録する。"""
    trades = [trade(*_AT_OPEN)]
    fixed_checks = _row2(_fit(3, trades, None))
    assert fixed_checks.outcome is FitOutcome.NEEDS_CAPABILITY  # 版 3 では止まる場面
    result = _fit(4, trades, [_table(3), _table(0), _table(1), _table(0), _table(2)])
    row = _row2(result)
    assert isinstance(row, SpreadTableFitRow)
    assert (row.outcome, row.capabilities) == (FitOutcome.FITS, ())
    assert (row.spread_table, row.spread_table_version_id, row.spread_table_fill_total) == (
        True,
        _VERSION,
        6,
    )
    assert result.measures == _fit(3, trades, None).measures


def test_all_fixed_runs_are_judged_like_version_3() -> None:
    trades = [trade(*_AT_OPEN)]
    row = _row2(_fit(4, trades, [_FIXED] * 5))
    assert type(row) is CostFitRow
    assert row == _row2(_fit(3, trades, None))


@pytest.mark.parametrize(
    "spread_runs",
    [
        [_table(), _table(), _FIXED, _table(), _table()],  # 混ざる
        [_table(), _table(version=_OTHER_VERSION)],  # 表の版が 2 つ
        [],  # run の印が分からない
    ],
)
def test_mixed_runs_are_undetermined(spread_runs: list[RunSpreadState]) -> None:
    row = _row2(_fit(4, [trade(*_AT_OPEN)], spread_runs))
    assert type(row) is CostFitRow
    assert (row.outcome, row.capabilities) == (FitOutcome.UNDETERMINED, ())


def test_a_failed_run_stays_undetermined_and_older_versions_ignore_the_state() -> None:
    assert _row2(_fit(4, None, None)).outcome is FitOutcome.UNDETERMINED
    for version in (1, 2, 3):
        row = _row2(_fit(version, [trade(*_AT_OPEN)], [_table()] * 5))
        assert type(row) is CostFitRow and row.outcome is FitOutcome.NEEDS_CAPABILITY


def test_version_4_needs_the_spread_state_when_the_trades_were_read() -> None:
    with pytest.raises(KernelValueError, match="spread table state"):
        _fit(4, [trade(*_AT_OPEN)], None)


@pytest.mark.parametrize(
    ("table", "version", "count"),
    [(True, None, 0), (True, _VERSION, None), (False, _VERSION, None), (True, "A" * 64, 0)],
)
def test_the_spread_state_of_a_run_is_consistent(
    table: bool, version: str | None, count: int | None
) -> None:
    with pytest.raises(KernelValueError):
        RunSpreadState(table=table, version_id=version, fill_count=count)


# --- 審査台帳の行の 3 項目 ------------------------------------------------------------------------


def _table_row(**changes: object) -> SpreadTableFitRow:
    values: dict[str, object] = {
        "row": CostModelRow.FIXED_SPREAD,
        "outcome": FitOutcome.FITS,
        "capabilities": (),
        "spread_table": True,
        "spread_table_version_id": _VERSION,
        "spread_table_fill_total": 7,
    }
    values.update(changes)
    return SpreadTableFitRow(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "changes",
    [
        {"row": CostModelRow.SWAP_ROLLOVER},
        {"outcome": FitOutcome.UNDETERMINED},
        {"spread_table": False},
        {"spread_table_version_id": "short"},
        {"spread_table_fill_total": -1},
    ],
)
def test_the_table_row_is_the_fitting_row_2_only(changes: dict[str, object]) -> None:
    with pytest.raises(KernelValueError):
        _table_row(**changes)


def _v4_entry() -> AdoptionReviewEntry:
    base = review_entry(ExperimentId(digest("exp")), ref=rules_ref(4))
    rows = tuple(
        _table_row() if row.row is CostModelRow.FIXED_SPREAD else row
        for row in base.cost_model_fit.standard
    )
    return replace(base, cost_model_fit=Paired(standard=rows, candidate=rows))


def test_only_the_table_row_2_carries_the_three_items_and_reads_back() -> None:
    entry = _v4_entry()
    line = AdoptionReviewLine.of(entry, None)
    data = review_line_bytes(line).decode("utf-8")
    for key in ("spread_table_version_id", "spread_table_fill_total"):
        assert data.count(f'"{key}"') == 2  # 2 組の行 2 だけ
    raw = json.loads(review_line_bytes(line))["entry"]
    assert review_entry_of(raw) == entry
    del raw["cost_model_fit"]["standard"][1]["spread_table_fill_total"]
    with pytest.raises(KernelValueError):
        review_entry_of(raw)


# --- 審査の注記の 1 行（2 回目の答え 1 = B）----------------------------------------------


def test_the_note_names_the_table_and_keeps_the_measured_values_in_the_record() -> None:
    from odyssey_fx.app.adoption_review import _spread_note_lines, spread_table_note

    note = spread_table_note(_VERSION, 7)
    assert note == (
        f"行 2（固定のスプレッド）は、時刻で変わる幅の表（仮定付き。表の版 {_VERSION}）で実行した"
        "ので一律に合う（表で幅を付けた約定 7 件。2-1・2-2 の測った値は数値の記録に残る）"
    )
    # review.md の組の節: 行 2 が表で合った行だけに注記の行が出る（固定の幅の審査は無し）。
    rows = [
        {"row": "BAR_RESOLUTION", "outcome": "FITS", "capabilities": []},
        {
            "row": "FIXED_SPREAD",
            "outcome": "FITS",
            "capabilities": [],
            "spread_table": True,
            "spread_table_version_id": _VERSION,
            "spread_table_fill_total": 7,
        },
    ]
    assert _spread_note_lines(rows) == [f"- 注記: {note}"]
    assert _spread_note_lines(rows[:1]) == []
