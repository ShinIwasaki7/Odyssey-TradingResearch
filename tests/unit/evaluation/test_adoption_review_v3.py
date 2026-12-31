"""採用審査の規則 版 3 の行 3（`FITS_WHEN_MODELED`）と審査台帳の行の 3 項目（D34 §6・§7・§12 の
PV6-11・PV6-12。実装 PR 6-2）。

入力はすべて人工の値（完了取引・run の計上の印・値の版の識別子は `"a" * 64` などの人工の 64 桁）。
版 3 の規則のファイルは版管理に無い（登録は D34 の 6-3）ので、版管理の版 2 のファイルの文面を
テストの中で書き換えて読む。

版 1・版 2 の規則のダイジェストと、版 1・版 2 の形の審査台帳の行のダイジェストは、この PR の前の
main（8190f4b）で記録した固定値と一致する（D34 §6 の「審査の規則 版 1・版 2 と審査台帳の
既存の行」）。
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
    Capability,
    CostFitResult,
    CostFitRow,
    CostModelRow,
    FitOutcome,
    FloorOutcome,
    ReviewReason,
    ReviewResult,
    ReviewRules,
    RunSwapState,
    SwapModeledFitRow,
    SwapRule,
    combine_result,
    cost_model_fit,
)
from odyssey_fx.evaluation.domain.metrics import TradeRecord
from odyssey_fx.evaluation.domain.variant import Paired
from tests.fixtures.evaluation.adoption_review import (
    REPO_ROOT,
    review_entry,
    review_lines,
    rules_ref,
    trade,
)

#: 版 1・版 2 の規則のダイジェスト（版管理の登録簿の値。この PR で変わらないこと）。
_V1_DIGEST: Final = "d1623445fd1407a6bcc0db1f49db14577a1e65dd05119ba399ac1d0cad0df03c"
_V2_DIGEST: Final = "87a73fa796c10e5a780acc4b7f9c21831b115f67a083f48e749e1c80033603f6"
#: 版 1・版 2 の形の審査台帳の行のダイジェスト（人工の行 2 つの鎖。行 3 が `FITS` の行と
#: `NEEDS_CAPABILITY` の行）。この PR の前の main（8190f4b）で同じ組み立てから記録した。
_LINE_DIGESTS: Final = (
    "4a82d6376a6a79825248000865442d3ecea0cc699581a3dc967825af3d982326",
    "c33b6865de52b0a9a4934423f37c6ed653db71e10a39ce925c8a3c331f3ffe7e",
)
#: 人工の値の版の識別子（64 桁）。
_VERSION: Final = "a" * 64
_OTHER_VERSION: Final = "b" * 64

_V2_PATH: Final = adoption_review_rules_path(REPO_ROOT, 2)
_SWAP_V2: Final = "swap_rollover: {rule: ANY_CROSSING}"

#: 2015-01-07T22:00Z がニューヨーク 17 時（取引日の終わり）。この取引はそれをまたぐ。
_CROSSING: Final = "2015-01-07T20:00:00Z", "2015-01-08T01:00:00Z"
_INTRADAY: Final = "2015-01-07T09:00:00Z", "2015-01-07T13:15:00Z"
_WEEK: Final = (
    Interval(
        start=UtcTime.parse("2015-01-04T22:00:00Z"), end=UtcTime.parse("2015-01-09T22:00:00Z")
    ),
)


def _v3_text() -> str:
    text = _V2_PATH.read_text(encoding="utf-8")
    assert text.count("\nversion: 2\n") == 1 and text.count(_SWAP_V2) == 1
    return text.replace("\nversion: 2\n", "\nversion: 3\n").replace(
        _SWAP_V2, "swap_rollover: {rule: FITS_WHEN_MODELED}"
    )


def _rules(version: int) -> ReviewRules:
    if version == 3:
        rules, _ = load_adoption_review_rules(_V2_PATH, version=3, text=_v3_text())
    else:
        rules, _ = load_adoption_review_rules(
            adoption_review_rules_path(REPO_ROOT, version), version=version
        )
    return rules


def _modeled(assumed: int = 0, version: str = _VERSION) -> RunSwapState:
    return RunSwapState(modeled=True, version_id=version, assumed_count=assumed)


_PLAIN: Final = RunSwapState(modeled=False, version_id=None, assumed_count=None)


def _fit(
    version: int,
    trades: Sequence[TradeRecord] | None,
    swap_runs: Sequence[RunSwapState] | None,
) -> CostFitResult:
    return cost_model_fit(
        rules=_rules(version),
        trades=trades,
        intervals=_WEEK,
        calendar=load_calendar(REPO_ROOT / "configs/calendars/fx_ny17_oanda_v1.yaml"),
        symbol=Symbol("USDJPY"),
        account_currency=CurrencyCode("JPY"),
        swap_runs=swap_runs,
    )


def _row3(result: CostFitResult) -> CostFitRow:
    (found,) = [row for row in result.rows if row.row is CostModelRow.SWAP_ROLLOVER]
    return found


# --- 規則のファイル（版 3 の語彙。版 1・版 2 は変わらない）------------------------------------


def test_the_digests_of_versions_1_and_2_do_not_change() -> None:
    """語彙を足しても、版 1・版 2 のダイジェストは登録簿の固定値のまま（D34 §6、PV6-11）。"""
    _, first = load_adoption_review_rules(adoption_review_rules_path(REPO_ROOT, 1), version=1)
    _, second = load_adoption_review_rules(_V2_PATH, version=2)
    assert (first.hex, second.hex) == (_V1_DIGEST, _V2_DIGEST)
    registry = load_adoption_review_registry(adoption_review_registry_path(REPO_ROOT))
    # 版 3 は登録の PR 6-3 で後ろに足した（D34 §13.3。`test_research_policy_v6_file.py`）。
    assert [(entry.version, entry.digest.hex) for entry in registry][:2] == [
        (1, _V1_DIGEST),
        (2, _V2_DIGEST),
    ]
    assert _rules(1).swap_rule is _rules(2).swap_rule is SwapRule.ANY_CROSSING


def test_version_3_differs_from_version_2_only_in_the_swap_row() -> None:
    """版 3 は版 2 の写しで、行 3 の規則だけが違う（D34 §7.1、仮置き 10【決定】）。"""
    third, third_digest = load_adoption_review_rules(_V2_PATH, version=3, text=_v3_text())
    second, second_digest = load_adoption_review_rules(_V2_PATH, version=2)
    assert third.swap_rule is SwapRule.FITS_WHEN_MODELED
    assert replace(third, version=2, swap_rule=SwapRule.ANY_CROSSING) == second
    assert third_digest != second_digest


def test_an_unknown_swap_rule_is_still_rejected() -> None:
    with pytest.raises(ConfigError):
        load_adoption_review_rules(
            _V2_PATH, version=3, text=_v3_text().replace("FITS_WHEN_MODELED", "MODELED")
        )


# --- 行 3 の判定（PV6-11）------------------------------------------------------------------


def test_pv6_11_all_modeled_runs_fit_even_across_the_day_end() -> None:
    """5 本とも計上なら、日をまたぐ取引があっても仮定付きの付与があっても `FITS`（D29-8）。"""
    trades = [trade(*_CROSSING)]
    result = _fit(3, trades, [_modeled(2), _modeled(0), _modeled(1), _modeled(0), _modeled(0)])
    row = _row3(result)
    assert isinstance(row, SwapModeledFitRow)
    assert (row.outcome, row.capabilities) == (FitOutcome.FITS, ())
    assert (row.swap_modeled, row.swap_table_version_id, row.swap_assumed_total) == (
        True,
        _VERSION,
        3,
    )
    # またいだ取引の数・割合・保有の中央値は今までどおり記録する（D34 §7.2）。
    assert result.measures.crossing_trades == 1
    assert result.measures.holding_median_trading_days == 1


def test_pv6_11_no_modeled_run_is_judged_like_version_2() -> None:
    """5 本とも計上しないなら版 2 と同じ（またぎ 1 件で `NEEDS_CAPABILITY`、無ければ `FITS`）。"""
    plain = [_PLAIN] * 5
    crossing = _row3(_fit(3, [trade(*_CROSSING)], plain))
    assert type(crossing) is CostFitRow
    assert (crossing.outcome, crossing.capabilities) == (
        FitOutcome.NEEDS_CAPABILITY,
        (Capability.SWAP_ROLLOVER,),
    )
    assert crossing == _row3(_fit(2, [trade(*_CROSSING)], None))
    intraday = _row3(_fit(3, [trade(*_INTRADAY)], plain))
    assert type(intraday) is CostFitRow and intraday.outcome is FitOutcome.FITS


@pytest.mark.parametrize(
    "swap_runs",
    [
        [_modeled(), _modeled(), _PLAIN, _modeled(), _modeled()],  # 混ざる
        [_modeled(), _modeled(version=_OTHER_VERSION)],  # 値の版の識別子が 2 つ
        [],  # run の計上が分からない
    ],
)
def test_pv6_11_mixed_runs_are_undetermined_and_defer(swap_runs: list[RunSwapState]) -> None:
    """混ざれば `UNDETERMINED`（結果は保留。進めない側に置く。仮置き 10【決定】）。"""
    row = _row3(_fit(3, [trade(*_INTRADAY)], swap_runs))
    assert type(row) is CostFitRow
    assert (row.outcome, row.capabilities) == (FitOutcome.UNDETERMINED, ())
    rows = tuple(
        row if row.row is CostModelRow.SWAP_ROLLOVER else replace(row, outcome=FitOutcome.FITS)
        for row in _fit(3, [trade(*_INTRADAY)], swap_runs).rows
    )
    floors = Paired(standard=FloorOutcome.MET, candidate=FloorOutcome.MET)
    result, reasons = combine_result(floors=floors, fits=Paired(standard=rows, candidate=rows))
    assert (result, reasons) == (ReviewResult.DEFERRED, (ReviewReason.COST_MODEL_UNDETERMINED,))


def test_pv6_11_all_modeled_runs_fit_without_a_readable_calendar() -> None:
    """取引カレンダーが読めないとまたぎを数えられないが、計上した run の結論は変わらない
    （D16 §7.4 の 2026-12-03 注記）。計上しない run は今と同じ `UNDETERMINED`。"""

    def fit(swap_runs: Sequence[RunSwapState]) -> CostFitResult:
        return cost_model_fit(
            rules=_rules(3),
            trades=[trade(*_CROSSING)],
            intervals=_WEEK,
            calendar=None,
            symbol=Symbol("USDJPY"),
            account_currency=CurrencyCode("JPY"),
            swap_runs=swap_runs,
        )

    modeled = fit([_modeled()] * 5)
    assert isinstance(_row3(modeled), SwapModeledFitRow)
    assert modeled.measures.crossing_trades is None
    plain = _row3(fit([_PLAIN] * 5))
    assert type(plain) is CostFitRow and plain.outcome is FitOutcome.UNDETERMINED


def test_pv6_11_a_failed_run_stays_undetermined() -> None:
    """どれかの run が失敗した・取引が読めない（`trades` が無い）ときは今と同じ `UNDETERMINED`。"""
    row = _row3(_fit(3, None, None))
    assert type(row) is CostFitRow and row.outcome is FitOutcome.UNDETERMINED


def test_versions_1_and_2_ignore_the_swap_state_of_the_runs() -> None:
    """版 1・版 2 は run の計上を見ない（版 3 は登録より後に開始した実行にだけ当たる）。"""
    modeled = [_modeled()] * 5
    for version in (1, 2):
        row = _row3(_fit(version, [trade(*_CROSSING)], modeled))
        assert type(row) is CostFitRow
        assert row.outcome is FitOutcome.NEEDS_CAPABILITY


def test_version_3_needs_the_swap_state_when_the_trades_were_read() -> None:
    with pytest.raises(KernelValueError):
        _fit(3, [trade(*_INTRADAY)], None)


@pytest.mark.parametrize(
    ("modeled", "version", "count"),
    [(True, None, 0), (True, _VERSION, None), (False, _VERSION, None), (True, "A" * 64, 0)],
)
def test_the_swap_state_of_a_run_is_consistent(
    modeled: bool, version: str | None, count: int | None
) -> None:
    with pytest.raises(KernelValueError):
        RunSwapState(modeled=modeled, version_id=version, assumed_count=count)
    with pytest.raises(KernelValueError):
        RunSwapState(modeled=True, version_id=_VERSION, assumed_count=-1)


# --- 審査台帳の行の 3 項目（PV6-12）-----------------------------------------------------------


def _swap_row(**changes: object) -> SwapModeledFitRow:
    values: dict[str, object] = {
        "row": CostModelRow.SWAP_ROLLOVER,
        "outcome": FitOutcome.FITS,
        "capabilities": (),
        "swap_modeled": True,
        "swap_table_version_id": _VERSION,
        "swap_assumed_total": 4,
    }
    values.update(changes)
    return SwapModeledFitRow(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "changes",
    [
        {"row": CostModelRow.FIXED_SPREAD},
        {"outcome": FitOutcome.UNDETERMINED},
        {"swap_modeled": False},
        {"swap_table_version_id": "short"},
        {"swap_assumed_total": -1},
        {"swap_assumed_total": True},
    ],
)
def test_the_modeled_swap_row_is_the_fitting_row_3_only(changes: dict[str, object]) -> None:
    with pytest.raises(KernelValueError):
        _swap_row(**changes)


def _v3_entry() -> AdoptionReviewEntry:
    base = review_entry(ExperimentId(digest("exp")), ref=rules_ref(3), result=ReviewResult.PROCEED)
    rows = tuple(
        _swap_row() if row.row is CostModelRow.SWAP_ROLLOVER else row
        for row in base.cost_model_fit.standard
    )
    return replace(base, cost_model_fit=Paired(standard=rows, candidate=rows))


def test_pv6_12_only_the_modeled_row_3_carries_the_three_items() -> None:
    entry = _v3_entry()
    line = AdoptionReviewLine.of(entry, None)
    data = review_line_bytes(line).decode("utf-8")
    for key in ("swap_modeled", "swap_table_version_id", "swap_assumed_total"):
        assert data.count(f'"{key}"') == 2  # 2 組の行 3 だけ
    read = review_entry_of(_payload(line))
    assert read == entry
    for _, rows in read.cost_model_fit.items():
        assert [type(row) for row in rows].count(SwapModeledFitRow) == 1
        assert isinstance(rows[2], SwapModeledFitRow) and rows[2].swap_assumed_total == 4


def _payload(line: AdoptionReviewLine) -> object:
    return json.loads(review_line_bytes(line))["entry"]


def test_pv6_12_the_three_items_are_read_together_or_not_at_all() -> None:
    raw = json.loads(review_line_bytes(AdoptionReviewLine.of(_v3_entry(), None)))["entry"]
    del raw["cost_model_fit"]["standard"][2]["swap_assumed_total"]
    with pytest.raises(KernelValueError):
        review_entry_of(raw)


def test_pv6_12_lines_of_versions_1_and_2_keep_their_shape_and_digest() -> None:
    """版 1・版 2 の形の行（項目を足さない行）のダイジェストは、この PR の前と同じ（D34 §6）。"""
    entry = review_entry(ExperimentId(digest("exp")), ref=rules_ref(2))
    rows = tuple(
        CostFitRow(
            row=row,
            outcome=FitOutcome.NEEDS_CAPABILITY
            if row is CostModelRow.SWAP_ROLLOVER
            else FitOutcome.FITS,
            capabilities=(Capability.SWAP_ROLLOVER,) if row is CostModelRow.SWAP_ROLLOVER else (),
        )
        for row in CostModelRow
    )
    needs = replace(
        entry,
        cost_model_fit=Paired(standard=rows, candidate=rows),
        result=ReviewResult.DO_NOT_PROCEED,
        reasons=(ReviewReason.COST_MODEL_NEEDS_CAPABILITY,),
    )
    lines = review_lines([entry, needs])
    assert tuple(line.digest.hex for line in lines) == _LINE_DIGESTS
    for line in lines:
        assert b"swap_modeled" not in review_line_bytes(line)
        assert review_entry_of(_payload(line)) == line.entry
