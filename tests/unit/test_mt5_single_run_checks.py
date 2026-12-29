"""順 3 の整合判定のツール（`tools/survey/mt5_single_run_checks.py`）の単体テスト。

設計の正本は D12 §12.5.1【決定】。

手で組み立てた run の成果物（実験の記録票と結末記録・run manifest・判断履歴の表・評価の記録・
再現の判定・snapshot の manifest。エンジンで作った run ではない。決定 23）を一時ディレクトリに
書き、判定 1〜4 の合格・不合格・確認不能・未判定の各分岐を確かめる。判断履歴の表には価格の列も
置き、ツールがそれを読まないこと（読み込みの列の指定から外していること）も確かめる。

日足の系列と順 2 の集計の通貨ペアが run の執行系列の通貨ペアから決まること（USDJPY を固定で
持たないこと。順 7 の機構確認 M1 のやり直し、D17 §2.5、人間の決定 (30)）も、EURUSD の人工の
run で確かめる。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import polars as pl
import pytest

from odyssey_fx.app.config.calendars import load_calendar, load_timeframes
from tools.survey import mt5_single_run_checks as checks
from tools.survey.full_period_feasibility import trading_days
from tools.survey.mt5_single_run_checks import FAIL, NOT_EVALUATED, PASS, UNVERIFIABLE

pytestmark = pytest.mark.repo_inputs("docs/data/full_period_feasibility/candidate_differences.csv")

ROOT = Path(__file__).resolve().parents[2]
RUN_ID = "a" * 64
EVAL_ID = "b" * 64
RESULT = "c" * 64
SNAPSHOT = "d" * 64
DAILY = "USDJPY/1d_ny17/bid"
HOURLY = "USDJPY/1h/bid"
EXECUTION = "USDJPY/15m/bid"
EURUSD_DAILY = "EURUSD/1d_ny17/bid"
EURUSD_HOURLY = "EURUSD/1h/bid"
EURUSD_EXECUTION = "EURUSD/15m/bid"
NEW_YORK = ZoneInfo("America/New_York")
TABLE = {
    "sha256": "e" * 64,
    "table_id": "oanda_mt5_time_rules",
    "variant": "standard",
    "version": 1,
}
RUN_START, RUN_END = "2022-12-01T22:00:00Z", "2023-03-31T21:00:00Z"
#: 日足 60 本の窓の準備のやり直しの期間（D11 §12.2）。
RESET_FROM, RESET_READY = "2022-12-26T22:00:00Z", "2023-03-20T21:00:00Z"

_STRING_TABLES: Mapping[str, Sequence[str]] = {
    "EVALUATIONS": ("evaluation_id", "decision_time", "outcome_kind"),
    "HISTORY_RESETS": (
        "series",
        "no_record_bar_key_bar_start",
        "window_kind",
        "window_duration",
        "insufficient_from",
        "ready_at",
    ),
    "PUBLICATIONS": ("bar_key_series", "bar_key_bar_start", "bar_end", "available_at"),
    "POSITIONS": ("position_id", "opened_at_time", "status", "close_fill_id", "entry_price"),
    "FILLS": ("fill_id", "order_id", "processed_at_time", "price"),
    "ORDERS": (
        "order_id",
        "accepted_at_time",
        "terms_kind",
        "terms_cause",
        "terms_reference_quote_price",
    ),
    "ORDER_EVENTS": ("order_id", "to_status", "at_time"),
    "LEDGER_SNAPSHOTS": ("at_time", "balance_amount"),
}
_EXTRA_KINDS: Mapping[str, Mapping[str, Any]] = {
    "EVALUATIONS": {"outcome_diagnoses": pl.List(pl.String)},
    "HISTORY_RESETS": {"window_bars": pl.Int64, "exclude_latest_bars": pl.Int64},
    "PUBLICATIONS": {"recorded_minutes": pl.Int64},
}
_SCHEMAS: Mapping[str, Mapping[str, Any]] = {
    table: {**{name: pl.String for name in names}, **_EXTRA_KINDS.get(table, {})}
    for table, names in _STRING_TABLES.items()
}


def _diagnosis(reason: str) -> str:
    return json.dumps({"input_name": "prices", "reason": reason, "source": {"series": DAILY}})


def _skip(time: str, reason: str = "WARMUP_INSUFFICIENT") -> dict[str, Any]:
    return {
        "evaluation_id": f"EVAL-{time}",
        "decision_time": time,
        "outcome_kind": "SKIPPED",
        "outcome_diagnoses": [_diagnosis(reason)],
    }


def _reset(
    series: str,
    bar_start: str,
    start: str,
    ready: str | None,
    kind: str = "BARS",
    bars: int = 2,
) -> dict[str, Any]:
    return {
        "series": series,
        "no_record_bar_key_bar_start": bar_start,
        "window_kind": kind,
        "window_bars": bars if kind == "BARS" else None,
        "exclude_latest_bars": 0,
        "window_duration": "P1D" if kind == "DURATION" else None,
        "insufficient_from": start,
        "ready_at": ready,
    }


def _publication(
    series: str, bar_start: str, available_at: str, recorded: int = 1440
) -> dict[str, Any]:
    return {
        "bar_key_series": series,
        "bar_key_bar_start": bar_start,
        "bar_end": available_at,
        "available_at": available_at,
        "recorded_minutes": recorded,
    }


def _order(
    order_id: str, accepted: str, kind: str = "ENTRY_TERMS", cause: str | None = None
) -> dict[str, Any]:
    return {
        "order_id": order_id,
        "accepted_at_time": accepted,
        "terms_kind": kind,
        "terms_cause": cause,
        "terms_reference_quote_price": "999",
    }


def _baseline_tables() -> dict[str, list[dict[str, Any]]]:
    """日足の準備のやり直しが 1 回あり、期間の始まりをまたぐ建玉と注文がある合格の run。"""
    return {
        "EVALUATIONS": [
            _skip("2022-12-02T22:00:00Z"),  # データの開始の準備（窓の本数目の公開より前）
            _skip("2022-12-27T22:00:00Z"),
            {
                "evaluation_id": "EVAL-OK",
                "decision_time": "2023-03-21T21:00:00Z",
                "outcome_kind": "EVALUATED",
                "outcome_diagnoses": [],
            },
        ],
        "HISTORY_RESETS": [
            _reset(DAILY, "2022-12-25T22:00:00Z", RESET_FROM, RESET_READY),
            _reset(DAILY, "2022-12-25T22:00:00Z", RESET_FROM, "2022-12-27T22:00:00Z", "LATEST"),
        ],
        "PUBLICATIONS": [
            _publication(DAILY, "2022-12-01T22:00:00Z", "2022-12-02T22:00:00Z"),
            _publication(DAILY, "2022-12-02T22:00:00Z", "2022-12-05T22:00:00Z"),
            _publication(DAILY, "2022-12-26T22:00:00Z", "2022-12-27T22:00:00Z"),
        ],
        "POSITIONS": [
            {
                "position_id": "POS-1",
                "opened_at_time": "2022-12-20T10:00:00Z",
                "status": "CLOSED",
                "close_fill_id": "FIL-2",
                "entry_price": "999",
            }
        ],
        "FILLS": [
            {
                "fill_id": "FIL-1",
                "order_id": "ORD-0",
                "processed_at_time": "2022-12-20T10:00:00Z",
                "price": "999",
            },
            {
                "fill_id": "FIL-2",
                "order_id": "ORD-2",
                "processed_at_time": "2023-01-10T10:00:00Z",
                "price": "999",
            },
        ],
        "ORDERS": [
            _order("ORD-0", "2022-12-20T09:00:00Z"),
            _order("ORD-1", "2022-12-26T21:00:00Z"),
            _order("ORD-2", "2023-01-10T10:00:00Z", "CLOSE_TERMS", "STOP_LOSS"),
        ],
        "ORDER_EVENTS": [
            {"order_id": "ORD-1", "to_status": "PENDING", "at_time": "2022-12-26T21:00:00Z"},
            {"order_id": "ORD-1", "to_status": "FILLED", "at_time": "2022-12-27T10:00:00Z"},
            {"order_id": "ORD-0", "to_status": "FILLED", "at_time": "2022-12-20T10:00:00Z"},
            {"order_id": "ORD-2", "to_status": "FILLED", "at_time": "2023-01-10T10:00:00Z"},
        ],
        "LEDGER_SNAPSHOTS": [
            {"at_time": "2022-12-20T10:00:00Z", "balance_amount": "999"},
            {"at_time": "2023-01-10T10:00:00Z", "balance_amount": "999"},
        ],
    }


def _write_run(
    root: Path,
    *,
    tables: Mapping[str, list[dict[str, Any]]] | None = None,
    counts: Mapping[str, int] | None = None,
    history_resets: int = 2,
    consistency: Sequence[str] = ("PASSED", "PASSED"),
    reproduction: str | None = "REPRODUCED",
    snapshot_table: Mapping[str, Any] | None = TABLE,
    experiment_snapshot: str = SNAPSHOT,
    run_id: str = RUN_ID,
    execution_series: object = EXECUTION,
) -> tuple[Path, Path, Path]:
    """成果物を書き、実験の版のディレクトリ・再現の出力の基点・snapshot の基点を返す。"""
    out = root / "out"
    experiment = out / "runs" / "experiments" / "x" / "v1"
    run_dir = out / "runs" / run_id
    eval_dir = run_dir / "eval" / EVAL_ID
    snapshots = root / "snapshots"
    for path in (experiment, eval_dir, snapshots / SNAPSHOT):
        path.mkdir(parents=True, exist_ok=True)
    (experiment / "experiment_outcome.json").write_text(
        json.dumps({"run_id": run_id, "run_evaluation_id": EVAL_ID, "result_digest": RESULT})
    )
    (experiment / "experiment_manifest.json").write_text(
        json.dumps({"snapshot_id": experiment_snapshot})
    )
    if snapshot_table is not None:
        (snapshots / SNAPSHOT / "manifest.json").write_text(
            json.dumps(
                {
                    "snapshot_id": SNAPSHOT,
                    "conversion": {"mt5": {"time_rule_table": snapshot_table}},
                }
            )
        )
    config: dict[str, Any] = {
        "run_interval": {"start": RUN_START, "end": RUN_END},
        "snapshot_ref": {"snapshot_id": SNAPSHOT},
    }
    if execution_series is not None:
        config["execution_series"] = execution_series
    (run_dir / "manifest.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "status": "COMPLETED",
                "config_digest": "f" * 64,
                "config": json.dumps(config),
                "time_rule_table_ref": TABLE,
                "resumption_counts": {"history_resets": history_resets},
            }
        )
    )
    for table, rows in (tables or _baseline_tables()).items():
        frame = pl.DataFrame(rows, schema=dict(_SCHEMAS[table]))
        frame.write_parquet(run_dir / f"{table}.parquet")
    (eval_dir / "evaluation.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "status": "COMPLETED",
                "result_digest": RESULT,
                "time_rule_table_ref": TABLE,
                "fatal_failure_count": 0,
                "warning_failure_count": 0,
                "unreadable_check_count": 0,
            }
        )
    )
    pl.DataFrame(
        [
            {"check": f"C{i}", "level": "FATAL", "outcome": item, "expected": "1", "observed": "1"}
            for i, item in enumerate(consistency)
        ]
    ).write_parquet(eval_dir / "CONSISTENCY_CHECKS.parquet")
    resolved = counts or {"HISTORY_RESETS": history_resets, "HISTORY_RESET_MINUTES": 100}
    rows = [{"category": "UNRECORDED_EVENT", "key": k, "count": v} for k, v in resolved.items()]
    rows.append({"category": "EVALUATION_OUTCOME", "key": "SKIPPED", "count": 7})
    pl.DataFrame(rows).write_parquet(eval_dir / "CATEGORY_COUNTS.parquet")
    repro = root / "repro"
    if reproduction is not None:
        repro.mkdir(parents=True, exist_ok=True)
        (repro / "reproduction.json").write_text(
            json.dumps(
                {
                    "verdict": reproduction,
                    "observed_run_id": run_id,
                    "observed_result_digest": RESULT,
                }
            )
        )
    return experiment, repro, snapshots


def _load(tmp_path: Path, **kwargs: Any) -> checks.RunArtifacts:
    experiment, repro, snapshots = _write_run(tmp_path, **kwargs)
    reproduction = repro if kwargs.get("reproduction", "REPRODUCED") is not None else None
    return checks.load_run("x", experiment, reproduction_dir=reproduction, snapshots=snapshots)


# --- 読み込み ------------------------------------------------------------------------


def test_price_columns_are_not_read(tmp_path: Path) -> None:
    run = _load(tmp_path)
    assert "price" not in run.tables["FILLS"][0]
    assert "entry_price" not in run.tables["POSITIONS"][0]
    assert "balance_amount" not in run.tables["LEDGER_SNAPSHOTS"][0]
    assert "terms_reference_quote_price" not in run.tables["ORDERS"][0]
    assert run.consistency and set(run.consistency[0]) == {"check", "level", "outcome"}
    assert set(run.unrecorded_event_counts) == {"HISTORY_RESETS", "HISTORY_RESET_MINUTES"}


# --- 判定 1 ---------------------------------------------------------------------------


def test_check_1_continues_when_a_position_spans_the_reset(tmp_path: Path) -> None:
    result = checks.check_history_reset_scoring(_load(tmp_path))
    parts = result["parts"]
    assert [parts[k] for k in ("a_completed", "b_reset_rows", "d_ledger_continues")] == [PASS] * 3
    assert parts["e_positions_orders_continue"] == PASS
    # 決定 31: (c) は確認不能なので、判定 1 全体は合格にならない。
    assert parts["c_scored"] == UNVERIFIABLE
    assert result["result"] == UNVERIFIABLE
    assert result["detail"]["periods"] == [[RESET_FROM, RESET_READY]]
    assert result["detail"]["target_series"] == [DAILY]
    assert result["detail"]["continuing_positions"] == 1
    assert result["detail"]["continuing_orders"] == 1


def test_check_1_is_unverifiable_without_a_spanning_position_or_order(tmp_path: Path) -> None:
    tables = _baseline_tables()
    tables["POSITIONS"] = []
    tables["ORDERS"] = []
    tables["ORDER_EVENTS"] = []
    result = checks.check_history_reset_scoring(_load(tmp_path, tables=tables))
    assert result["result"] == UNVERIFIABLE
    assert result["parts"]["e_positions_orders_continue"] == UNVERIFIABLE
    assert (
        "test_c2_the_run_records_history_resets_and_keeps_going"
        in (result["detail"]["unverifiable_reason"])
    )


@pytest.mark.parametrize("status", ["CANCELED", "EXPIRED"])
def test_check_1_counts_an_order_canceled_or_expired_at_the_reset_only(
    tmp_path: Path, status: str
) -> None:
    """決定 14・25: 始まりの時刻の取消・期限切れは許し、継続にも終了にも数えない。"""
    tables = _baseline_tables()
    tables["ORDER_EVENTS"][1].update(to_status=status, at_time=RESET_FROM)
    result = checks.check_history_reset_scoring(_load(tmp_path, tables=tables))
    assert result["parts"]["e_positions_orders_continue"] == PASS  # 建玉が続いている
    assert result["detail"]["continuing_orders"] == 0
    assert result["detail"]["canceled_or_expired_at_period_start"] == 1
    assert result["detail"]["ended_at_period_start"] == 0


def test_check_1_counts_an_entry_order_filled_at_the_reset_only(tmp_path: Path) -> None:
    """決定 29: 決済以外の注文の始まりの時刻の約定は、継続にも終了にも数えず件数だけを出す。"""
    tables = _baseline_tables()
    tables["ORDER_EVENTS"][1]["at_time"] = RESET_FROM
    result = checks.check_history_reset_scoring(_load(tmp_path, tables=tables))
    assert result["parts"]["e_positions_orders_continue"] == PASS  # 建玉が続いている
    assert result["detail"]["ended_at_period_start"] == 0
    assert result["detail"]["continuing_orders"] == 0
    assert result["detail"]["filled_orders_at_period_start"] == 1


def test_check_1_fails_for_an_order_status_outside_the_vocabulary(tmp_path: Path) -> None:
    """人間レビュー 2 回目: 注文の状態が語彙の外なら、抽出の前に不合格（確認不能に回さない）。"""
    tables = _baseline_tables()
    tables["ORDER_EVENTS"][1].update(to_status="REJECTED", at_time=RESET_FROM)
    result = checks.check_history_reset_scoring(_load(tmp_path, tables=tables))
    assert result["result"] == FAIL
    assert result["detail"]["invalid_fields"] == {"x:ORDER_EVENTS.to_status": 1}


@pytest.mark.parametrize(
    ("cause", "expected", "ended"), [("STOP_LOSS", PASS, 0), ("EMERGENCY", FAIL, 1)]
)
def test_check_1_judges_a_close_order_at_the_reset_once_on_the_position(
    tmp_path: Path, cause: str, expected: str, ended: int
) -> None:
    """第 2 巡 P2-1: 始まりより前に受け付けた決済の注文が始まりちょうどに約定しても、建玉の側で
    1 回だけ判定する（通常の決済は継続、強制決済は 1 件だけ「消された」）。"""
    tables = _baseline_tables()
    tables["FILLS"][1]["processed_at_time"] = RESET_FROM
    tables["ORDERS"][2].update(accepted_at_time="2022-12-26T21:45:00Z", terms_cause=cause)
    tables["ORDER_EVENTS"][3]["at_time"] = RESET_FROM
    result = checks.check_history_reset_scoring(_load(tmp_path, tables=tables))
    assert result["parts"]["e_positions_orders_continue"] == expected
    assert result["detail"]["ended_at_period_start"] == ended
    assert result["detail"]["close_orders_judged_by_positions"] == 1


def test_check_1_is_unverifiable_when_the_close_fill_is_missing(tmp_path: Path) -> None:
    """第 2 巡 P3: 決済の約定が読めない建玉を黙って継続に数えない。"""
    tables = _baseline_tables()
    tables["FILLS"] = tables["FILLS"][:1]
    tables["ORDERS"] = tables["ORDERS"][::2]
    tables["ORDER_EVENTS"] = [e for e in tables["ORDER_EVENTS"] if e["order_id"] != "ORD-1"]
    result = checks.check_history_reset_scoring(_load(tmp_path, tables=tables))
    assert result["parts"]["e_positions_orders_continue"] == UNVERIFIABLE
    assert result["detail"]["positions_with_unknown_close_cause"] == 1


@pytest.mark.parametrize(
    ("cause", "expected", "key"),
    [
        ("EMERGENCY", FAIL, "ended_at_period_start"),
        ("STOP_LOSS", PASS, "continuing_positions"),
        (None, UNVERIFIABLE, "positions_with_unknown_close_cause"),
    ],
)
def test_check_1_counts_only_a_forced_close_at_the_reset(
    tmp_path: Path, cause: str | None, expected: str, key: str
) -> None:
    """決定 24: 始まりの時刻の決済は、強制決済だけを「消された」に数える。

    強制決済と通常の決済を記録から区別できなければ確認不能。
    """
    tables = _baseline_tables()
    tables["FILLS"][1]["processed_at_time"] = RESET_FROM
    tables["ORDERS"][2]["terms_cause"] = cause
    tables["ORDERS"] = tables["ORDERS"][::2]  # 継続する注文（ORD-1）を除き、建玉だけで判定する
    tables["ORDER_EVENTS"] = [e for e in tables["ORDER_EVENTS"] if e["order_id"] != "ORD-1"]
    result = checks.check_history_reset_scoring(_load(tmp_path, tables=tables))
    assert result["parts"]["e_positions_orders_continue"] == expected
    assert result["detail"][key] == 1
    assert result["detail"]["continuing_orders"] == 0


def test_check_1_fails_without_reset_rows_for_the_day(tmp_path: Path) -> None:
    tables = _baseline_tables()
    tables["HISTORY_RESETS"] = []
    result = checks.check_history_reset_scoring(_load(tmp_path, tables=tables, history_resets=0))
    assert result["result"] == FAIL
    assert result["parts"]["b_reset_rows"] == FAIL


def test_check_1_scoring_of_the_period_is_unverifiable(tmp_path: Path) -> None:
    """決定 31: run 全体の分数では 2022-12-26 の期間を判定できないので (c) は確認不能。"""
    counts = {"HISTORY_RESETS": 2, "HISTORY_RESET_MINUTES": 100}
    result = checks.check_history_reset_scoring(_load(tmp_path, counts=counts))
    assert result["parts"]["c_scored"] == UNVERIFIABLE
    assert (
        "test_a_run_with_an_all_unrecorded_hour_is_evaluated"
        in (result["detail"]["c_unverifiable_reason"])
    )
    assert result["detail"]["history_resets_match_manifest"] is True


def test_check_1_does_not_clip_a_period_to_the_run(tmp_path: Path) -> None:
    """第 3 巡 P2: 期間が run 区間の中に無ければ (b) は不合格。期間は切り詰めない。"""
    tables = _baseline_tables()
    tables["HISTORY_RESETS"][0]["ready_at"] = "2023-04-03T21:00:00Z"  # run の終わりより後
    result = checks.check_history_reset_scoring(_load(tmp_path, tables=tables))
    assert result["parts"]["b_reset_rows"] == FAIL
    assert result["detail"]["periods"] == [[RESET_FROM, "2023-04-03T21:00:00Z"]]


def test_check_1_uses_intraday_rows_for_a_strategy_without_daily_reads(tmp_path: Path) -> None:
    tables = _baseline_tables()
    tables["HISTORY_RESETS"] = [
        _reset(
            HOURLY, "2022-12-25T22:00:00Z", "2022-12-25T23:00:00Z", "2022-12-27T19:00:00Z", bars=20
        ),
        _reset(
            HOURLY, "2022-12-26T05:00:00Z", "2022-12-26T06:00:00Z", "2022-12-27T19:00:00Z", bars=20
        ),
    ]
    result = checks.check_history_reset_scoring(_load(tmp_path, tables=tables))
    assert result["detail"]["target_series"] == [HOURLY]
    assert result["detail"]["periods"] == [["2022-12-25T23:00:00Z", "2022-12-27T19:00:00Z"]]


# --- 判定 2 ---------------------------------------------------------------------------


def test_check_2_excludes_the_initial_warmup_and_flags_a_row_without_trigger(
    tmp_path: Path,
) -> None:
    result = checks.check_skips_match_resets(_load(tmp_path))
    assert result["parts"]["a_skips_inside_periods"] == PASS
    assert result["detail"]["excluded_initial_skips"] == 1
    # 最新足だけの窓の行は、期間の中に日足の公開が無い（整う時刻で次の足が公開される）。
    assert result["detail"]["rows_without_trigger"] == 1
    assert result["detail"]["rows_with_skip"] == 1
    assert result["result"] == UNVERIFIABLE


def test_check_2_passes_when_every_period_has_a_skip(tmp_path: Path) -> None:
    tables = _baseline_tables()
    tables["HISTORY_RESETS"] = tables["HISTORY_RESETS"][:1]
    result = checks.check_skips_match_resets(_load(tmp_path, tables=tables, history_resets=1))
    assert result["result"] == PASS


def test_check_2_counts_skips_before_the_initial_readiness_for_each_row(tmp_path: Path) -> None:
    """第 2 巡 P1: データの開始の準備の除外は (a) だけ。(b) は除外前の見送りで各行の期間を数える。

    戦略 B の run で、日足の窓（準備は 2 本目の日足の公開 2022-12-05T22:00Z）より前に、1 時間足の
    無記録の足による 1 時間足の窓の行がある場合（実データでは 2017-03 の無記録の 1 時間足）。
    """
    tables = _baseline_tables()
    tables["HISTORY_RESETS"] = [
        tables["HISTORY_RESETS"][0],
        _reset(
            HOURLY, "2022-12-03T00:00:00Z", "2022-12-03T01:00:00Z", "2022-12-03T05:00:00Z", bars=3
        ),
    ]
    tables["PUBLICATIONS"].append(
        _publication(HOURLY, "2022-12-03T01:00:00Z", "2022-12-03T02:00:00Z")
    )
    tables["EVALUATIONS"].append(_skip("2022-12-03T02:00:00Z"))
    result = checks.check_skips_match_resets(_load(tmp_path, tables=tables))
    assert result["parts"]["b_each_period_has_skip"] == PASS
    assert result["detail"]["rows_with_skip"] == 2
    assert result["detail"]["rows_missing_skip"] == 0


def test_check_2_fails_for_a_skip_outside_every_period(tmp_path: Path) -> None:
    tables = _baseline_tables()
    tables["EVALUATIONS"].append(_skip("2023-03-25T21:00:00Z"))
    result = checks.check_skips_match_resets(_load(tmp_path, tables=tables))
    assert result["parts"]["a_skips_inside_periods"] == FAIL
    assert result["detail"]["skips_outside_periods"] == 1


def test_check_2_fails_when_a_period_with_publications_has_no_skip(tmp_path: Path) -> None:
    tables = _baseline_tables()
    tables["EVALUATIONS"] = [
        row for row in tables["EVALUATIONS"] if row["decision_time"] != "2022-12-27T22:00:00Z"
    ]
    tables["HISTORY_RESETS"] = tables["HISTORY_RESETS"][:1]
    result = checks.check_skips_match_resets(_load(tmp_path, tables=tables, history_resets=1))
    assert result["parts"]["b_each_period_has_skip"] == FAIL


def test_check_2_ignores_skips_for_other_reasons(tmp_path: Path) -> None:
    tables = _baseline_tables()
    tables["EVALUATIONS"].append(_skip("2023-03-25T21:00:00Z", reason="LATEST_BAR_UNAVAILABLE"))
    tables["HISTORY_RESETS"] = tables["HISTORY_RESETS"][:1]
    result = checks.check_skips_match_resets(_load(tmp_path, tables=tables, history_resets=1))
    assert result["result"] == PASS


def test_check_2_is_unverifiable_when_the_table_is_empty(tmp_path: Path) -> None:
    tables = _baseline_tables()
    tables["HISTORY_RESETS"] = []
    result = checks.check_skips_match_resets(_load(tmp_path, tables=tables, history_resets=0))
    assert result["parts"]["a_skips_inside_periods"] == UNVERIFIABLE


def test_check_2_still_counts_skips_in_periods_when_a_window_is_unknown(tmp_path: Path) -> None:
    """決定 18・21（第 1 巡の P1）: 窓が分からないとき (a) だけを確認不能にする。

    (b) は期間の中の見送りを数えて判定する。
    """
    tables = _baseline_tables()
    tables["HISTORY_RESETS"] = [
        tables["HISTORY_RESETS"][0],
        _reset(DAILY, "2022-12-25T22:00:00Z", RESET_FROM, RESET_READY, kind="DURATION"),
    ]
    result = checks.check_skips_match_resets(_load(tmp_path, tables=tables))
    assert result["parts"]["a_skips_inside_periods"] == UNVERIFIABLE
    assert result["parts"]["b_each_period_has_skip"] == PASS
    assert result["detail"]["rows_with_skip"] == 2
    assert result["result"] == UNVERIFIABLE


# --- 判定 3 ---------------------------------------------------------------------------


def test_check_3_passes_with_a_reproduction(tmp_path: Path) -> None:
    result = checks.check_integrity(_load(tmp_path))
    assert result["result"] == PASS
    assert result["detail"]["result_digest"] == RESULT


def test_check_3_fails_on_a_result_mismatch(tmp_path: Path) -> None:
    result = checks.check_integrity(_load(tmp_path, reproduction="RESULT_MISMATCH"))
    assert result["parts"]["c_reproduced"] == FAIL
    assert result["result"] == FAIL


def test_check_3_fails_on_a_failed_consistency_check(tmp_path: Path) -> None:
    result = checks.check_integrity(_load(tmp_path, consistency=("PASSED", "FAILED")))
    assert result["parts"]["a_consistency_checks"] == FAIL


def test_check_3_is_not_evaluated_without_a_reproduction(tmp_path: Path) -> None:
    result = checks.check_integrity(_load(tmp_path, reproduction=None))
    assert result["parts"]["c_reproduced"] == NOT_EVALUATED
    assert result["result"] == NOT_EVALUATED


@pytest.mark.parametrize(
    "kwargs",
    [
        {"snapshot_table": None},  # snapshot の manifest が読めない
        {"snapshot_table": {**TABLE, "variant": "candidate"}},  # 変換の組が違う
        {"experiment_snapshot": "0" * 64},  # 実験の記録票の snapshot が違う
    ],
)
def test_check_3_fails_when_the_snapshot_does_not_match(
    tmp_path: Path, kwargs: dict[str, Any]
) -> None:
    """決定 26（第 1 巡の P1）: snapshot の照合の相手が読めない・食い違うなら不合格。"""
    result = checks.check_integrity(_load(tmp_path, **kwargs))
    assert result["result"] == FAIL
    assert result["parts"].get("b_manifest_matches", FAIL) == FAIL


# --- 必須項目の欠落と読込み失敗（人間レビュー 1 回目の P1。D12 §12.5.1 の共通の約束 v0.37） -------


def _run_dir(tmp_path: Path) -> Path:
    return tmp_path / "out" / "runs" / RUN_ID


def _drop_key(path: Path, key: str) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    del payload[key]
    path.write_text(json.dumps(payload), encoding="utf-8")


@pytest.mark.parametrize(
    ("relative", "key", "field"),
    [
        (
            "out/runs/" + RUN_ID + "/eval/" + EVAL_ID + "/evaluation.json",
            "result_digest",
            "evaluation.result_digest",
        ),
        (
            "out/runs/experiments/x/v1/experiment_outcome.json",
            "result_digest",
            "outcome.result_digest",
        ),
        (
            "repro/reproduction.json",
            "observed_result_digest",
            "reproduction.observed_result_digest",
        ),
    ],
)
def test_check_3_fails_when_a_result_digest_is_missing(
    tmp_path: Path, relative: str, key: str, field: str
) -> None:
    """人間の再現手順: ダイジェストを 1 つ消すと判定 3 は不合格（None 同士を一致と扱わない）。"""
    experiment, repro, snapshots = _write_run(tmp_path)
    _drop_key(tmp_path / relative, key)
    run = checks.load_run("x", experiment, reproduction_dir=repro, snapshots=snapshots)
    result = checks.check_integrity(run)
    assert result["result"] == FAIL
    assert field in result["detail"]["invalid_fields"]


def test_check_3_fails_when_all_three_result_digests_are_missing(tmp_path: Path) -> None:
    experiment, repro, snapshots = _write_run(tmp_path)
    _drop_key(_run_dir(tmp_path) / "eval" / EVAL_ID / "evaluation.json", "result_digest")
    _drop_key(experiment / "experiment_outcome.json", "result_digest")
    _drop_key(repro / "reproduction.json", "observed_result_digest")
    run = checks.load_run("x", experiment, reproduction_dir=repro, snapshots=snapshots)
    result = checks.check_integrity(run)
    assert result["result"] == FAIL
    assert result["parts"]["b_manifest_matches"] == FAIL
    assert result["parts"]["c_reproduced"] == FAIL


def test_a_missing_evaluation_manifest_is_recorded_as_a_failure(tmp_path: Path) -> None:
    """人間の再現手順: 評価 manifest を消しても止まらず、判定 3 を不合格として記録する。"""
    experiment, repro, snapshots = _write_run(tmp_path)
    (_run_dir(tmp_path) / "eval" / EVAL_ID / "evaluation.json").unlink()
    out = tmp_path / "checks.json"
    argv = [
        "--experiment",
        f"x={experiment}",
        "--reproduction",
        f"x={repro}",
        "--snapshots",
        str(snapshots),
        "--out",
        str(out),
    ]
    assert checks.main(argv) == 1  # 判定を書き終えたうえで 0 以外
    record = json.loads(out.read_text(encoding="utf-8"))["runs"]["x"]
    assert record["check_3_integrity"]["result"] == FAIL
    assert "x:evaluation" in record["check_3_integrity"]["detail"]["read_errors"]
    # 残りの判定は続ける（評価 manifest を要らない判定 2 は読込みの失敗にならない）。
    assert "read_errors" not in record["check_2_skips_match_resets"]["detail"]
    assert record["check_2_skips_match_resets"]["result"] != FAIL


@pytest.mark.parametrize(
    ("check", "table"),
    [
        (checks.check_history_reset_scoring, "POSITIONS"),
        (checks.check_skips_match_resets, "EVALUATIONS"),
        (checks.check_history_reset_scoring, "HISTORY_RESETS"),
    ],
)
def test_checks_fail_when_a_trace_table_is_missing(tmp_path: Path, check: Any, table: str) -> None:
    experiment, repro, snapshots = _write_run(tmp_path)
    (_run_dir(tmp_path) / f"{table}.parquet").unlink()
    run = checks.load_run("x", experiment, reproduction_dir=repro, snapshots=snapshots)
    result = check(run)
    assert result["result"] == FAIL
    assert f"x:table:{table}" in result["detail"]["read_errors"]


def test_check_2_fails_when_a_required_column_is_missing(tmp_path: Path) -> None:
    experiment, repro, snapshots = _write_run(tmp_path)
    path = _run_dir(tmp_path) / "EVALUATIONS.parquet"
    pl.read_parquet(path).drop("decision_time").write_parquet(path)
    run = checks.load_run("x", experiment, reproduction_dir=repro, snapshots=snapshots)
    assert checks.check_skips_match_resets(run)["result"] == FAIL


def test_check_2_fails_on_a_missing_decision_time(tmp_path: Path) -> None:
    tables = _baseline_tables()
    tables["EVALUATIONS"][1]["decision_time"] = None
    result = checks.check_skips_match_resets(_load(tmp_path, tables=tables))
    assert result["result"] == FAIL
    assert result["detail"]["invalid_fields"] == {"x:EVALUATIONS.decision_time": 1}


def test_check_2_fails_for_a_null_outcome_kind_outside_the_periods(tmp_path: Path) -> None:
    """人間レビュー 2 回目の再現手順: 期間外の見送りの `outcome_kind` を null にしても、黙って
    除かず不合格にする（以前は FAIL が PASS に変わった）。"""
    tables = _baseline_tables()
    tables["HISTORY_RESETS"] = tables["HISTORY_RESETS"][:1]
    tables["EVALUATIONS"].append(_skip("2023-03-25T21:00:00Z"))
    failing = checks.check_skips_match_resets(
        _load(tmp_path / "a", tables=tables, history_resets=1)
    )
    assert failing["result"] == FAIL  # 期間外の見送り
    tables["EVALUATIONS"][-1]["outcome_kind"] = None
    result = checks.check_skips_match_resets(_load(tmp_path / "b", tables=tables, history_resets=1))
    assert result["result"] == FAIL
    assert result["detail"]["invalid_fields"] == {"x:EVALUATIONS.outcome_kind": 1}


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("outcome_kind", "DONE"),  # 語彙の外
        ("outcome_diagnoses", ['{"reason": "SOMETHING"}']),  # 診断の理由が語彙の外
        ("outcome_diagnoses", None),
    ],
)
def test_check_2_fails_for_invalid_evaluation_values(
    tmp_path: Path, column: str, value: Any
) -> None:
    tables = _baseline_tables()
    tables["EVALUATIONS"][1][column] = value
    result = checks.check_skips_match_resets(_load(tmp_path, tables=tables))
    assert result["result"] == FAIL
    assert f"x:EVALUATIONS.{column}" in result["detail"]["invalid_fields"]


@pytest.mark.parametrize(
    ("table", "column", "value"),
    [
        ("HISTORY_RESETS", "window_kind", "WEEKS"),
        ("HISTORY_RESETS", "insufficient_from", None),
        ("POSITIONS", "status", None),
        ("ORDERS", "terms_kind", "OTHER_TERMS"),
        ("ORDERS", "terms_cause", "MARGIN_CALL"),
        ("FILLS", "processed_at_time", "not-a-time"),
        ("LEDGER_SNAPSHOTS", "at_time", None),
    ],
)
def test_check_1_fails_for_invalid_trace_values(
    tmp_path: Path, table: str, column: str, value: Any
) -> None:
    tables = _baseline_tables()
    tables[table][0][column] = value
    result = checks.check_history_reset_scoring(_load(tmp_path, tables=tables))
    assert result["result"] == FAIL
    assert f"x:{table}.{column}" in result["detail"]["invalid_fields"]


def test_check_1_fails_when_the_reset_counts_are_missing_from_the_summary(tmp_path: Path) -> None:
    """第 4 巡の敵対 P2-1: 評価の集計は読めても、準備のやり直しの件数・分数の行が無ければ不合格。"""
    run = _load(tmp_path, counts={"OTHER": 1})
    assert "category_counts.UNRECORDED_EVENT.HISTORY_RESETS" in run.field_problems
    result = checks.check_history_reset_scoring(run)
    assert result["result"] == FAIL
    assert result["parts"]["required_fields"] == FAIL
    assert result["detail"]["invalid_fields"] == [
        "category_counts.UNRECORDED_EVENT.HISTORY_RESETS",
        "category_counts.UNRECORDED_EVENT.HISTORY_RESET_MINUTES",
    ]


def test_check_1_fails_when_only_the_summary_is_missing(tmp_path: Path) -> None:
    """第 4 巡の敵対 P2-2（決定 33）: 評価の集計だけが読めなくても判定 1 は不合格。"""
    experiment, repro, snapshots = _write_run(tmp_path)
    (_run_dir(tmp_path) / "eval" / EVAL_ID / "CATEGORY_COUNTS.parquet").unlink()
    run = checks.load_run("x", experiment, reproduction_dir=repro, snapshots=snapshots)
    assert set(run.errors) == {"category_counts"}
    result = checks.check_history_reset_scoring(run)
    assert result["result"] == FAIL
    assert list(result["detail"]["read_errors"]) == ["x:category_counts"]
    assert checks.check_integrity(run)["result"] == PASS  # 他の判定には影響しない


def test_check_2_is_unverifiable_without_rows_to_compare(tmp_path: Path) -> None:
    """第 4 巡 P3-1: 表22 が空で見送りも 0 件なら、何も比べずに合格にしない。"""
    tables = _baseline_tables()
    tables["HISTORY_RESETS"] = []
    tables["EVALUATIONS"] = tables["EVALUATIONS"][2:]
    result = checks.check_skips_match_resets(_load(tmp_path, tables=tables, history_resets=0))
    assert result["parts"]["b_each_period_has_skip"] == UNVERIFIABLE
    assert result["result"] == UNVERIFIABLE


@pytest.mark.parametrize(
    ("relative", "key", "value", "field"),
    [
        (
            "out/runs/experiments/x/v1/experiment_outcome.json",
            "result_digest",
            "",
            "outcome.result_digest",
        ),
        (
            "out/runs/" + RUN_ID + "/eval/" + EVAL_ID + "/evaluation.json",
            "time_rule_table_ref",
            {"sha256": "e" * 64, "table_id": "t", "version": "1", "variant": "standard"},
            "evaluation.time_rule_table_ref",
        ),
    ],
)
def test_check_3_fails_for_an_empty_digest_or_a_malformed_reference(
    tmp_path: Path, relative: str, key: str, value: Any, field: str
) -> None:
    """第 4 巡 P3-6: 空文字列のダイジェスト・形の違う参照も不合格。"""
    experiment, repro, snapshots = _write_run(tmp_path)
    path = tmp_path / relative
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload[key] = value
    path.write_text(json.dumps(payload), encoding="utf-8")
    run = checks.load_run("x", experiment, reproduction_dir=repro, snapshots=snapshots)
    result = checks.check_integrity(run)
    assert result["result"] == FAIL
    assert field in result["detail"]["invalid_fields"]


def test_check_3_fails_when_the_given_reproduction_is_missing(tmp_path: Path) -> None:
    """第 4 巡 P3-6: 再現の出力を渡したのに reproduction.json が無ければ不合格。"""
    experiment, repro, snapshots = _write_run(tmp_path)
    (repro / "reproduction.json").unlink()
    run = checks.load_run("x", experiment, reproduction_dir=repro, snapshots=snapshots)
    result = checks.check_integrity(run)
    assert result["result"] == FAIL
    assert "x:reproduction" in result["detail"]["read_errors"]


@pytest.mark.parametrize(("table", "column"), [("FILLS", "order_id"), ("ORDERS", "terms_cause")])
def test_check_1_fails_when_a_trace_column_is_missing(
    tmp_path: Path, table: str, column: str
) -> None:
    """第 4 巡 P3-6: 判定 1 が読む列の欠落。"""
    experiment, repro, snapshots = _write_run(tmp_path)
    path = _run_dir(tmp_path) / f"{table}.parquet"
    pl.read_parquet(path).drop(column).write_parquet(path)
    run = checks.load_run("x", experiment, reproduction_dir=repro, snapshots=snapshots)
    result = checks.check_history_reset_scoring(run)
    assert result["result"] == FAIL
    assert f"x:table:{table}" in result["detail"]["read_errors"]


def test_failure_texts_do_not_carry_paths_or_values(tmp_path: Path) -> None:
    """第 4 巡 P3-5: 失敗の文面に絶対パス・値を書かない（ファイル名・種別・長さだけ）。"""
    experiment, repro, snapshots = _write_run(tmp_path)
    (_run_dir(tmp_path) / "eval" / EVAL_ID / "evaluation.json").unlink()
    (_run_dir(tmp_path) / "LEDGER_SNAPSHOTS.parquet").write_text("broken", encoding="utf-8")
    run = checks.load_run("x", experiment, reproduction_dir=repro, snapshots=snapshots)
    texts = " ".join(run.errors.values())
    assert str(tmp_path) not in texts
    assert "evaluation.json" in run.errors["evaluation"]


def test_a_shallow_experiment_path_is_recorded_as_a_read_failure(tmp_path: Path) -> None:
    """第 4 巡 P3-2: 3 階層上が無い浅いパスでも止まらない。"""
    shallow = Path("x")
    run = checks.load_run("x", shallow, snapshots=tmp_path)
    assert "outcome" in run.errors


def test_check_1_fails_on_a_missing_time(tmp_path: Path) -> None:
    tables = _baseline_tables()
    tables["POSITIONS"][0]["opened_at_time"] = None
    result = checks.check_history_reset_scoring(_load(tmp_path, tables=tables))
    assert result["result"] == FAIL


@pytest.mark.parametrize("key", ["time_rule_table_ref", "run_id", "status"])
def test_all_checks_fail_when_the_run_manifest_is_incomplete(tmp_path: Path, key: str) -> None:
    experiment, repro, snapshots = _write_run(tmp_path)
    _drop_key(_run_dir(tmp_path) / "manifest.json", key)
    run = checks.load_run("x", experiment, reproduction_dir=repro, snapshots=snapshots)
    assert "manifest" in run.errors
    for check in (
        checks.check_history_reset_scoring,
        checks.check_skips_match_resets,
        checks.check_integrity,
    ):
        assert check(run)["result"] == FAIL


def test_all_checks_fail_when_the_outcome_is_unreadable(tmp_path: Path) -> None:
    experiment, repro, snapshots = _write_run(tmp_path)
    (experiment / "experiment_outcome.json").write_text("{not json", encoding="utf-8")
    run = checks.load_run("x", experiment, reproduction_dir=repro, snapshots=snapshots)
    assert {"outcome", "manifest"} <= set(run.errors)
    for check in (
        checks.check_history_reset_scoring,
        checks.check_skips_match_resets,
        checks.check_integrity,
    ):
        assert check(run)["result"] == FAIL


# --- 判定 4 ---------------------------------------------------------------------------


def _daily_run(tmp_path: Path, name: str, recorded: Mapping[str, int]) -> checks.RunArtifacts:
    tables = _baseline_tables()
    tables["PUBLICATIONS"] = [
        _publication(DAILY, end, end, minutes) for end, minutes in recorded.items()
    ]
    return _load(tmp_path / name, tables=tables)


def test_trading_day_label_uses_the_calendar_day_of_the_bar_end() -> None:
    """決定 27: 区間の終わりの直前の NY の日付（夏時間・冬時間とも）。"""
    summer = datetime(2017, 3, 13, 21, tzinfo=UTC)
    winter = datetime(2017, 3, 10, 22, tzinfo=UTC)
    assert checks.trading_day_label(summer, NEW_YORK) == "2017-03-13"
    assert checks.trading_day_label(winter, NEW_YORK) == "2017-03-10"


def test_trading_day_label_matches_the_aggregation_for_every_csv_day() -> None:
    """決定 27: 順 2 の集計の 41 日がすべて、fx_ny17_oanda 版 1 の日足の区間の終わりから引ける。"""
    calendar = load_calendar(ROOT / "configs/calendars/fx_ny17_oanda_v1.yaml")
    timeframes = load_timeframes(ROOT / "configs/calendars/timeframes_v2.yaml")
    expected = checks.read_daily_differences(
        ROOT / "docs/data/full_period_feasibility/candidate_differences.csv", "USDJPY"
    )
    assert len(expected) == 41
    labels = {
        checks.trading_day_label(datetime.fromtimestamp(day.end, UTC), calendar.tz): day.label
        for day in trading_days(calendar, timeframes)
    }
    assert all(label == day for label, day in labels.items())
    assert expected <= set(labels)


def test_check_4_matches_the_aggregation(tmp_path: Path) -> None:
    standard = _daily_run(
        tmp_path, "s", {"2017-03-13T21:00:00Z": 1374, "2017-03-14T21:00:00Z": 1440}
    )
    candidate = _daily_run(
        tmp_path, "c", {"2017-03-13T21:00:00Z": 1430, "2017-03-14T21:00:00Z": 1440}
    )
    result = checks.check_daily_differences(standard, candidate, {"2017-03-13"}, NEW_YORK)
    assert result["result"] == PASS
    assert result["detail"]["differing_days"] == 1


def test_check_4_fails_on_an_unexpected_difference(tmp_path: Path) -> None:
    standard = _daily_run(
        tmp_path, "s", {"2017-03-13T21:00:00Z": 1374, "2017-03-14T21:00:00Z": 1440}
    )
    candidate = _daily_run(
        tmp_path, "c", {"2017-03-13T21:00:00Z": 1430, "2017-03-14T21:00:00Z": 1400}
    )
    result = checks.check_daily_differences(standard, candidate, {"2017-03-13"}, NEW_YORK)
    assert result["result"] == FAIL
    assert result["detail"]["unexpected_days"] == ["2017-03-14"]


def test_check_4_is_unverifiable_for_an_unpublished_day(tmp_path: Path) -> None:
    standard = _daily_run(tmp_path, "s", {"2017-03-13T21:00:00Z": 1374})
    candidate = _daily_run(tmp_path, "c", {"2017-03-13T21:00:00Z": 1430})
    result = checks.check_daily_differences(
        standard, candidate, {"2017-03-13", "2017-03-20"}, NEW_YORK
    )
    assert result["result"] == UNVERIFIABLE
    assert result["detail"]["not_published_days"] == ["2017-03-20"]


def test_check_4_fails_on_a_missing_recorded_minutes(tmp_path: Path) -> None:
    standard = _daily_run(tmp_path, "s", {"2017-03-13T21:00:00Z": 1374})
    tables = _baseline_tables()
    tables["PUBLICATIONS"] = [_publication(DAILY, "2017-03-13T21:00:00Z", "2017-03-13T21:00:00Z")]
    tables["PUBLICATIONS"][0]["recorded_minutes"] = None
    candidate = _load(tmp_path / "c", tables=tables)
    result = checks.check_daily_differences(standard, candidate, {"2017-03-13"}, NEW_YORK)
    assert result["result"] == FAIL


def test_check_4_fails_when_the_aggregation_is_unreadable(tmp_path: Path) -> None:
    experiment, repro, snapshots = _write_run(tmp_path)
    out = tmp_path / "checks.json"
    argv = [
        "--experiment",
        f"b={experiment}",
        "--snapshots",
        str(snapshots),
        "--pair-b",
        "b",
        "b",
        "--differences",
        str(tmp_path / "missing.csv"),
        "--calendar",
        str(ROOT / "configs/calendars/fx_ny17_oanda_v1.yaml"),
        "--out",
        str(out),
    ]
    assert checks.main(argv) == 1
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["check_4_daily_differences"]["result"] == FAIL


def test_check_4_fails_when_there_is_nothing_to_compare(tmp_path: Path) -> None:
    """第 4 巡の Sonnet P2-1: 比べる相手の取引日が 0 日、または日足が 0 本なら不合格。"""
    standard = _daily_run(tmp_path, "s", {"2017-03-13T21:00:00Z": 1374})
    candidate = _daily_run(tmp_path, "c", {"2017-03-13T21:00:00Z": 1374})
    empty_aggregation = checks.check_daily_differences(standard, candidate, set(), NEW_YORK)
    assert empty_aggregation["result"] == FAIL
    assert empty_aggregation["detail"]["invalid_fields"] == ["aggregation_days"]
    no_bars = _daily_run(tmp_path, "n", {})
    result = checks.check_daily_differences(no_bars, no_bars, {"2017-03-13"}, NEW_YORK)
    assert result["result"] == FAIL


def test_an_empty_aggregation_file_is_a_read_failure(tmp_path: Path) -> None:
    """人間レビュー 2 回目の再現手順: ヘッダーも無い空の CSV は、該当 0 件ではなく読込みの失敗。"""
    experiment, _, snapshots = _write_run(tmp_path)
    empty = tmp_path / "empty.csv"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="必須の列が無い"):
        checks.read_daily_differences(empty, "USDJPY")
    out = tmp_path / "checks.json"
    argv = [
        "--experiment",
        f"b={experiment}",
        "--snapshots",
        str(snapshots),
        "--pair-b",
        "b",
        "b",
        "--differences",
        str(empty),
        "--calendar",
        str(ROOT / "configs/calendars/fx_ny17_oanda_v1.yaml"),
        "--out",
        str(out),
    ]
    assert checks.main(argv) == 1
    check_4 = json.loads(out.read_text(encoding="utf-8"))["check_4_daily_differences"]
    assert check_4["result"] == FAIL
    assert "必須の列が無い" in check_4["detail"]["read_errors"]


def test_read_daily_differences_takes_the_recorded_minutes_rows(tmp_path: Path) -> None:
    path = tmp_path / "diff.csv"
    path.write_text(
        "pair,scope,key,field,standard_value,candidate_value\n"
        "USDJPY,daily_bar,2017-03-13,recorded_minutes,1374,1430\n"
        "USDJPY,daily_bar,2017-03-13,unrecorded_minutes,66,10\n"
        "EURUSD,daily_bar,2017-03-14,recorded_minutes,1,2\n"
        "USDJPY,bar_counts,15m,full_bars,1,2\n",
        encoding="utf-8",
    )
    assert checks.read_daily_differences(path, "USDJPY") == {"2017-03-13"}
    assert checks.read_daily_differences(path, "EURUSD") == {"2017-03-14"}


# --- 通貨ペア（run の執行系列。D17 §2.5、人間の決定 (30)） -------------------------------


def _eurusd_tables() -> dict[str, list[dict[str, Any]]]:
    """合格の run の表の系列を EURUSD に替えたもの（日足の準備のやり直しが 1 回）。"""
    tables = _baseline_tables()
    for row in tables["HISTORY_RESETS"]:
        row["series"] = EURUSD_DAILY
    for row in tables["PUBLICATIONS"]:
        row["bar_key_series"] = EURUSD_DAILY
    return tables


def test_the_pair_comes_from_the_execution_series(tmp_path: Path) -> None:
    run = _load(tmp_path, tables=_eurusd_tables(), execution_series=EURUSD_EXECUTION)
    assert run.pair == "EURUSD"
    assert checks.daily_series(run.pair) == EURUSD_DAILY
    assert _load(tmp_path / "u").pair == "USDJPY"


@pytest.mark.parametrize("series", [None, "eurusd/15m/bid", "EURUSD", "EURUSD/15m", 7])
def test_an_unreadable_execution_series_fails_every_check(tmp_path: Path, series: object) -> None:
    """通貨ペアの読めない run manifest は形式の誤り（USDJPY で埋めない）。"""
    run = _load(tmp_path, execution_series=series)
    assert "manifest" in run.errors
    assert run.pair == ""
    for check in (
        checks.check_history_reset_scoring,
        checks.check_skips_match_resets,
        checks.check_integrity,
    ):
        assert check(run)["result"] == FAIL


def test_check_1_takes_the_daily_rows_of_the_run_pair(tmp_path: Path) -> None:
    """EURUSD の run は EURUSD の日足の行を選ぶ（USDJPY の日足が無くても他の系列に落ちない）。"""
    tables = _eurusd_tables()
    tables["HISTORY_RESETS"].append(
        _reset(EURUSD_HOURLY, "2022-12-26T10:00:00Z", "2022-12-26T11:00:00Z", None)
    )
    result = checks.check_history_reset_scoring(
        _load(tmp_path, tables=tables, execution_series=EURUSD_EXECUTION)
    )
    assert result["detail"]["target_series"] == [EURUSD_DAILY]
    assert result["detail"]["periods"] == [[RESET_FROM, RESET_READY]]
    assert result["parts"]["b_reset_rows"] == PASS


def test_check_1_does_not_take_the_usdjpy_daily_rows_in_an_eurusd_run(tmp_path: Path) -> None:
    tables = _baseline_tables()  # 日足の行は USDJPY のまま
    tables["HISTORY_RESETS"].append(
        _reset(EURUSD_HOURLY, "2022-12-26T10:00:00Z", "2022-12-26T11:00:00Z", None)
    )
    result = checks.check_history_reset_scoring(
        _load(tmp_path, tables=tables, execution_series=EURUSD_EXECUTION)
    )
    # 執行の通貨ペアの日足の行が無いので、その日の全系列の行を使う（決定 1 の戦略 A の扱い）。
    assert result["detail"]["target_series"] == sorted([DAILY, EURUSD_HOURLY])


def _eurusd_daily_run(
    tmp_path: Path, name: str, recorded: Mapping[str, int], series: str = EURUSD_DAILY
) -> checks.RunArtifacts:
    tables = _eurusd_tables()
    tables["PUBLICATIONS"] = [
        _publication(series, end, end, minutes) for end, minutes in recorded.items()
    ]
    return _load(tmp_path / name, tables=tables, execution_series=EURUSD_EXECUTION)


def test_check_4_compares_the_daily_bars_of_the_run_pair(tmp_path: Path) -> None:
    standard = _eurusd_daily_run(
        tmp_path, "s", {"2017-03-13T21:00:00Z": 1374, "2017-03-14T21:00:00Z": 1440}
    )
    candidate = _eurusd_daily_run(
        tmp_path, "c", {"2017-03-13T21:00:00Z": 1430, "2017-03-14T21:00:00Z": 1440}
    )
    result = checks.check_daily_differences(standard, candidate, {"2017-03-13"}, NEW_YORK)
    assert result["result"] == PASS
    assert result["detail"]["pair"] == "EURUSD"
    assert result["detail"]["daily_series"] == EURUSD_DAILY
    assert result["detail"]["daily_bars_standard"] == 2


def test_check_4_ignores_the_usdjpy_daily_bars_of_an_eurusd_run(tmp_path: Path) -> None:
    standard = _eurusd_daily_run(tmp_path, "s", {"2017-03-13T21:00:00Z": 1374}, series=DAILY)
    candidate = _eurusd_daily_run(tmp_path, "c", {"2017-03-13T21:00:00Z": 1430}, series=DAILY)
    result = checks.check_daily_differences(standard, candidate, {"2017-03-13"}, NEW_YORK)
    assert result["result"] == FAIL
    assert result["detail"]["invalid_fields"] == ["x.daily_bars", "x.daily_bars"]  # 2 本とも 0 本


def test_check_4_fails_for_runs_of_different_pairs(tmp_path: Path) -> None:
    standard = _eurusd_daily_run(tmp_path, "s", {"2017-03-13T21:00:00Z": 1374})
    candidate = _daily_run(tmp_path, "c", {"2017-03-13T21:00:00Z": 1430})
    result = checks.check_daily_differences(standard, candidate, {"2017-03-13"}, NEW_YORK)
    assert result["result"] == FAIL
    assert result["detail"] == {"invalid_fields": ["pair"], "pairs": ["EURUSD", "USDJPY"]}


def test_main_reads_the_aggregation_rows_of_the_run_pair(tmp_path: Path) -> None:
    """入口: 判定 4 は順 2 の集計のうち執行の通貨ペアの行だけを引く（USDJPY の行は使わない）。"""
    tables_s = _eurusd_tables()
    tables_s["PUBLICATIONS"] = [
        _publication(EURUSD_DAILY, "2017-03-13T21:00:00Z", "2017-03-13T21:00:00Z", 1374)
    ]
    tables_c = _eurusd_tables()
    tables_c["PUBLICATIONS"] = [
        _publication(EURUSD_DAILY, "2017-03-13T21:00:00Z", "2017-03-13T21:00:00Z", 1430)
    ]
    exp_s, _, snapshots = _write_run(
        tmp_path / "s", tables=tables_s, execution_series=EURUSD_EXECUTION
    )
    exp_c, _, _ = _write_run(tmp_path / "c", tables=tables_c, execution_series=EURUSD_EXECUTION)
    differences = tmp_path / "diff.csv"
    differences.write_text(
        "pair,scope,key,field,standard_value,candidate_value\n"
        "EURUSD,daily_bar,2017-03-13,recorded_minutes,1374,1430\n"
        "USDJPY,daily_bar,2017-03-14,recorded_minutes,1,2\n",
        encoding="utf-8",
    )
    out = tmp_path / "checks.json"
    argv = [
        "--experiment",
        f"b_standard={exp_s}",
        "--experiment",
        f"b_candidate={exp_c}",
        "--snapshots",
        str(snapshots),
        "--pair-b",
        "b_standard",
        "b_candidate",
        "--differences",
        str(differences),
        "--calendar",
        str(ROOT / "configs/calendars/fx_ny17_oanda_v1.yaml"),
        "--out",
        str(out),
    ]
    assert checks.main(argv) == 0
    record = json.loads(out.read_text(encoding="utf-8"))
    check_4 = record["check_4_daily_differences"]
    assert check_4["result"] == PASS
    assert check_4["detail"]["expected_days"] == 1
    assert check_4["detail"]["pair"] == "EURUSD"
    assert record["runs"]["b_standard"]["pair"] == "EURUSD"


# --- 入口 -----------------------------------------------------------------------------


@pytest.mark.parametrize("with_pair", [False, True])
def test_main_writes_only_results_counts_and_hashes(tmp_path: Path, with_pair: bool) -> None:
    experiment, repro, snapshots = _write_run(tmp_path)
    differences = tmp_path / "diff.csv"
    differences.write_text(
        "pair,scope,key,field,standard_value,candidate_value\n"
        "USDJPY,daily_bar,2022-12-27,recorded_minutes,1,2\n",
        encoding="utf-8",
    )
    out = tmp_path / "checks.json"
    argv = [
        "--experiment",
        f"b_standard={experiment}",
        "--reproduction",
        f"b_standard={repro}",
        "--snapshots",
        str(snapshots),
        "--calendar",
        str(ROOT / "configs/calendars/fx_ny17_oanda_v1.yaml"),
    ]
    if with_pair:
        argv += [
            "--experiment",
            f"b_candidate={experiment}",
            "--pair-b",
            "b_standard",
            "b_candidate",
            "--differences",
            str(differences),
        ]
    assert checks.main([*argv, "--out", str(out)]) == 0
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["runs"]["b_standard"]["check_3_integrity"]["result"] == PASS
    # 同じ run 同士は日足が違わないので、集計の 1 日と食い違う（判定の不合格。入力は壊れていない）。
    expected = FAIL if with_pair else NOT_EVALUATED
    assert record["check_4_daily_differences"]["result"] == expected
    assert "999" not in out.read_text(encoding="utf-8")  # 合成の価格の値は出力に現れない


def test_main_requires_the_calendar_only_for_check_4(tmp_path: Path) -> None:
    """第 3 巡 P3-3: 判定 4 を出さない実行では --calendar は要らない。出すときは必須。"""
    experiment, _, snapshots = _write_run(tmp_path)
    base = ["--experiment", f"x={experiment}", "--snapshots", str(snapshots)]
    assert checks.main([*base, "--out", str(tmp_path / "a.json")]) == 0
    differences = tmp_path / "diff.csv"
    differences.write_text(
        "pair,scope,key,field,standard_value,candidate_value\n", encoding="utf-8"
    )
    with pytest.raises(SystemExit):
        checks.main(
            [
                *base,
                "--pair-b",
                "x",
                "x",
                "--differences",
                str(differences),
                "--out",
                str(tmp_path / "b.json"),
            ]
        )


def test_main_requires_the_snapshots_base(tmp_path: Path) -> None:
    """第 1 巡の P1: snapshot の基点を省くと、照合しないまま合格にせず引数の誤りで止まる。"""
    experiment, _, _ = _write_run(tmp_path)
    with pytest.raises(SystemExit):
        checks.main(["--experiment", f"x={experiment}", "--out", str(tmp_path / "o.json")])
