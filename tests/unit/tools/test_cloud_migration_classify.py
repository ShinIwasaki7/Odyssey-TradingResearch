"""移す道具の振り分け（D37 §6.3・§6.4、仮置き 32）。名前・場所・版の manifest だけで決まること。

最終検証の計算の詳細（D37 §6.4 の C）は、控えと記録の run の識別子だけを読んで見分ける。人工の
控え・記録（識別子だけ。値を含まない）で試す。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from odyssey_fx.app import final_pending, final_validation_records
from tests.fixtures.cloud_migration import write_file, write_final_execution
from tools.cloud.migration import classify as classify_module
from tools.cloud.migration.classify import (
    FINAL_RUN_RULE,
    RESEARCH,
    SEALED,
    ClassifyError,
    Route,
    RouteFacts,
    Skip,
    classify,
    final_run_ids,
    final_run_reader,
    local_facts,
    swap_table_reader,
)

SNAP = "c" * 64
SWAP = "d" * 64


FINAL_A = "1" * 64
FINAL_B = "2" * 64
OTHER = "3" * 64


def _never(_version: str) -> bool:
    raise AssertionError("スワップの表でないものに manifest を読みに行った")


def _no_final(_run_id: str) -> bool:
    raise AssertionError("run の置き場でないものに最終検証の判定を問うた")


_DATA_ONLY = RouteFacts(swap_table=_never, final_run=_no_final)
_RUNS = RouteFacts(swap_table=_never, final_run=lambda run_id: run_id in {FINAL_A, FINAL_B})


def _routes(name: str, *, swap_ok: bool = False) -> tuple[Route, ...]:
    result = classify(name, facts=RouteFacts(swap_table=lambda _v: swap_ok, final_run=_no_final))
    assert not isinstance(result, Skip)
    return result


@pytest.mark.parametrize(
    "name",
    [
        f"data/snapshots/{SNAP}/manifest.json",
        f"data/snapshots/{SNAP}/integrity_report.json",
        f"data/snapshots/{SNAP}/integrity_report_provisional.json",
        f"data/snapshots/{SNAP}/access_log.jsonl",
    ],
)
def test_snapshot_meta_goes_to_research_and_sealed_copy(name: str) -> None:
    assert _routes(name) == (
        Route(RESEARCH, name, "snapshot-meta"),
        Route(SEALED, "sealed/" + name, "snapshot-meta"),
    )


def test_snapshot_research_partition_goes_to_research() -> None:
    name = f"data/snapshots/{SNAP}/XXXYYY_15m@v1_bid/RESEARCH_HISTORY/bars.parquet"
    assert _routes(name) == (Route(RESEARCH, name, "snapshot-research"),)


@pytest.mark.parametrize(
    "name",
    [
        f"data/snapshots/{SNAP}/XXXYYY_1h_bid/LEGACY_HOLDOUT/bars.parquet",
        f"data/snapshots/{SNAP}/XXXYYY_1h_bid/QUARANTINED_UNASSIGNED/bars.parquet",
        f"data/snapshots/{SNAP}/XXXYYY_1h_bid/HOLDOUT_SINCE_2024/bars.parquet",
        f"data/snapshots/{SNAP}/XXXYYY_15m@v1_bid/FORWARD_HOLDOUT/20261101T2200Z/bars.parquet",
        f"data/snapshots/{SNAP}/XXXYYY_1h_bid/UNKNOWN_CLASS/bars.parquet",
        f"data/snapshots/{SNAP}/XXXYYY_1h_bid/research_history/bars.parquet",
        f"data/snapshots/{SNAP}/XXXYYY_1h_bid/RESEARCH_HISTORY",
        f"data/snapshots/{SNAP}/other_file.json",
        f"data/snapshots/{SNAP}/.hidden/RESEARCH_HISTORY/bars.parquet",
        f"data/snapshots/_pending/{SNAP}/XXXYYY_1h_bid/RESEARCH_HISTORY/bars.parquet",
        "data/snapshots/not-an-id/XXXYYY_1h_bid/RESEARCH_HISTORY/bars.parquet",
        "data/snapshots/README",
    ],
)
def test_other_snapshot_names_go_to_sealed(name: str) -> None:
    assert _routes(name) == (Route(SEALED, "sealed/" + name, "default-sealed"),)


def test_swap_version_goes_whole_by_the_version_judgement() -> None:
    for file in ("manifest.json", "check_report.json", "check_report.html", "table.csv"):
        name = f"data/swap_tables/{SWAP}/{file}"
        assert _routes(name, swap_ok=True) == (Route(RESEARCH, name, "swap-research"),)
        assert _routes(name, swap_ok=False) == (Route(SEALED, "sealed/" + name, "default-sealed"),)


@pytest.mark.parametrize(
    "name",
    [
        f"data/swap_tables/{SWAP}/sealed/XXXYYY/HOLDOUT_SINCE_2024/20240101.csv",
        f"data/swap_tables/{SWAP}/sub/table.csv",
        "data/swap_tables/not-an-id/table.csv",
        "data/swap_tables/README",
    ],
)
def test_other_swap_names_go_to_sealed_without_reading_manifest(name: str) -> None:
    assert classify(name, facts=_DATA_ONLY) == (Route(SEALED, "sealed/" + name, "default-sealed"),)


@pytest.mark.parametrize(
    "name",
    [
        "data/raw/oanda_mt5/2026-10-16/XXXYYY/XXXYYY_2017-01_m1.csv.gz",
        "data/raw/oanda_mt5/2026-10-16/XXXYYY/XXXYYY_2023-12_m1.csv.gz",
        "data/raw/oanda_mt5/2026-10-16/manifest.json",
    ],
)
def test_research_mt5_fetch_goes_to_research(name: str) -> None:
    assert classify(name, facts=_DATA_ONLY) == (Route(RESEARCH, name, "raw-mt5-research"),)


@pytest.mark.parametrize(
    "name",
    [
        # 2024 年以降の名前の月・名前の通貨とディレクトリが違う・形が違う・ほかの取得の日
        "data/raw/oanda_mt5/2026-10-16/XXXYYY/XXXYYY_2024-01_m1.csv.gz",
        "data/raw/oanda_mt5/2026-10-16/XXXYYY/ZZZWWW_2019-01_m1.csv.gz",
        "data/raw/oanda_mt5/2026-10-16/XXXYYY/XXXYYY_2019-13_m1.csv.gz",
        "data/raw/oanda_mt5/2026-10-16/XXXYYY/XXXYYY_2019-01_m1.csv",
        "data/raw/oanda_mt5/2026-10-16/fetch_log.jsonl",
        "data/raw/oanda_mt5/2026-11-30/XXXYYY/XXXYYY_2019-01_m1.csv.gz",
        "data/raw/oanda_mt5_sealed/2026-11-10/XXXYYY/XXXYYY_2024-01_m1.csv.gz",
        # 旧データの CSV（名前の年にかかわらず。2024 年以降を含みうる。人間の決定）
        "data/raw/oanda/XXXYYY/ticks_XXXYYY-oj5k_2019-03.csv",
        "data/raw/histdata/XXXYYY/DAT_ASCII_XXXYYY_M1_2018.csv",
        "data/raw/market/XXXYYY_15m_merged.csv",
        "data/raw/market/refill/abc/refill_manifest.json",
        "data/raw/something_new/file.bin",
        "data/swap_discrepancy/inputs/bis/abc/manifest.json",
        "data/unknown.bin",
    ],
)
def test_everything_else_under_data_goes_to_sealed(name: str) -> None:
    assert classify(name, facts=_DATA_ONLY) == (Route(SEALED, "sealed/" + name, "default-sealed"),)


def test_runs_go_to_research_and_runner_state_is_skipped() -> None:
    for name in (
        "runs/run-1/manifest.json",
        "runs/experiments/exp/v1/launch.json",
        "runs/reproductions/exp/v1/report.json",
    ):
        assert classify(name, facts=_RUNS) == (Route(RESEARCH, name, "runs"),)
    skipped = classify("runs/runner/state/global.json", facts=_DATA_ONLY)
    assert isinstance(skipped, Skip)
    assert skipped.rule == "runner-state"


@pytest.mark.parametrize(
    "name",
    ["", "/data/x", "data/../x", "data//x", "./data/x", "src/x.py", "data", "runs", "README.md"],
)
def test_names_outside_data_and_runs_are_refused(name: str) -> None:
    with pytest.raises(ClassifyError):
        classify(name, facts=_DATA_ONLY)


def _write_manifest(root: Path, payload: object) -> None:
    path = root / "data" / "swap_tables" / SWAP / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


_NOT_INGESTED = {"status": "NOT_INGESTED"}


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {
                "table": {"file": "table.csv", "last_date": "2023-12-31"},
                "sealed_part": _NOT_INGESTED,
            },
            True,
        ),
        (
            {
                "table": {"file": "table.csv", "last_date": "2019-06-30"},
                "sealed_part": _NOT_INGESTED,
            },
            True,
        ),
        (
            {
                "table": {"file": "table.csv", "last_date": "2023-12-31"},
                "sealed_part": {"status": "INGESTED"},
            },
            False,
        ),
        ({"table": {"file": "table.csv", "last_date": "2023-12-31"}}, False),
        (
            {
                "table": {"file": "table.csv", "last_date": "2024-01-01"},
                "sealed_part": _NOT_INGESTED,
            },
            False,
        ),
        (
            {
                "table": {"file": "other.csv", "last_date": "2023-12-31"},
                "sealed_part": _NOT_INGESTED,
            },
            False,
        ),
        ({"table": {"file": "table.csv"}, "sealed_part": _NOT_INGESTED}, False),
        (
            {
                "table": {"file": "table.csv", "last_date": "not a date"},
                "sealed_part": _NOT_INGESTED,
            },
            False,
        ),
        ({"table": "x", "sealed_part": _NOT_INGESTED}, False),
        (["not", "a", "dict"], False),
    ],
)
def test_swap_table_reader_uses_manifest_dates_and_status(
    tmp_path: Path, payload: object, expected: bool
) -> None:
    _write_manifest(tmp_path, payload)
    assert swap_table_reader(tmp_path)(SWAP) is expected


def test_swap_version_with_sealed_directory_is_not_research(tmp_path: Path) -> None:
    _write_manifest(
        tmp_path,
        {"table": {"file": "table.csv", "last_date": "2023-12-31"}, "sealed_part": _NOT_INGESTED},
    )
    assert swap_table_reader(tmp_path)(SWAP) is True
    (tmp_path / "data" / "swap_tables" / SWAP / "sealed").mkdir()
    assert swap_table_reader(tmp_path)(SWAP) is False


def test_swap_table_reader_without_manifest_is_false(tmp_path: Path) -> None:
    assert swap_table_reader(tmp_path)(SWAP) is False
    broken = tmp_path / "data" / "swap_tables" / SWAP / "manifest.json"
    broken.parent.mkdir(parents=True)
    broken.write_text("{not json", encoding="utf-8")
    assert swap_table_reader(tmp_path)(SWAP) is False


# --- 最終検証の計算の詳細（D37 §6.4 の C） ---


def test_final_run_details_stay_on_mac_and_final_records_move() -> None:
    version = "runs/experiments/exp-x/v1"
    for name in (
        f"runs/{FINAL_A}/manifest.json",
        f"runs/{FINAL_B}/eval/{OTHER}/evaluation.json",
        f"{version}/final/1/attempts/1/runs/{OTHER}/trades.parquet",
        f"{version}/runner_attempts/2/final/3/attempts/1/runs/{OTHER}/manifest.json",
    ):
        skipped = classify(name, facts=_RUNS)
        assert isinstance(skipped, Skip), name
        assert skipped.rule == FINAL_RUN_RULE
    # 結果の記録（final/ のほかのファイル）と、最終検証でない run は移す
    for name in (
        f"runs/{OTHER}/manifest.json",
        f"{version}/final/1/permit.json",
        f"{version}/final/1/final_evaluation.json",
        f"{version}/final/1/attempts.jsonl",
        f"{version}/final/1/report.md",
        f"runs/reproductions/exp-x/v1/{FINAL_A}/x.json",
    ):
        assert classify(name, facts=_RUNS) == (Route(RESEARCH, name, "runs"),), name


def test_final_run_ids_reads_only_the_run_identifiers(tmp_path: Path) -> None:
    assert final_run_ids(tmp_path) == frozenset()
    write_final_execution(
        tmp_path, permit_ids={"standard": FINAL_A, "candidate": FINAL_B}, evaluation_ids=None
    )
    write_final_execution(
        tmp_path,
        version_dir="runs/experiments/exp-y/v3",
        execution="2",
        permit_ids={"standard": OTHER},
        evaluation_ids={"standard": OTHER, "candidate": FINAL_A},
    )
    # 控えも記録も無い実行（段 4 の直後に止まった）は run を持たない
    (tmp_path / "runs" / "experiments" / "exp-z" / "v1" / "final" / "4").mkdir(parents=True)
    assert final_run_ids(tmp_path) == frozenset({FINAL_A, FINAL_B, OTHER})


@pytest.mark.parametrize(
    "case",
    [
        "not-json",
        "no-predicted",
        "empty-predicted",
        "short-run-id",
        "run-id-not-string",
        "evaluation-without-variants",
        "execution-not-a-number",
        "permit-is-symlink",
        "permit-is-directory",
        "final-is-symlink",
        "execution-is-symlink",
        "attempts-without-records",
        "experiments-is-symlink",
    ],
)
def test_final_run_ids_stops_on_unexpected_shapes(tmp_path: Path, case: str) -> None:
    version = tmp_path / "runs" / "experiments" / "exp-x" / "v1"
    execution = version / "final" / "1"
    if case == "not-json":
        write_file(tmp_path, "runs/experiments/exp-x/v1/final/1/permit.json", b"{not json")
    elif case == "no-predicted":
        write_file(tmp_path, "runs/experiments/exp-x/v1/final/1/permit.json", b'{"other": 1}')
    elif case == "empty-predicted":
        write_file(tmp_path, "runs/experiments/exp-x/v1/final/1/permit.json", b'{"predicted": {}}')
    elif case == "short-run-id":
        write_final_execution(tmp_path, permit_ids={"standard": "abc"})
    elif case == "run-id-not-string":
        payload = json.dumps({"predicted": {"standard": {"run_id": 7}}}).encode()
        write_file(tmp_path, "runs/experiments/exp-x/v1/final/1/permit.json", payload)
    elif case == "evaluation-without-variants":
        write_final_execution(tmp_path, permit_ids={"standard": FINAL_A})
        write_file(
            tmp_path, "runs/experiments/exp-x/v1/final/1/final_evaluation.json", b'{"x": {}}'
        )
    elif case == "execution-not-a-number":
        write_final_execution(tmp_path, execution="first", permit_ids={"standard": FINAL_A})
    elif case == "permit-is-symlink":
        target = write_file(tmp_path, "elsewhere/permit.json", b'{"predicted": {}}')
        execution.mkdir(parents=True)
        (execution / "permit.json").symlink_to(target)
    elif case == "permit-is-directory":
        (execution / "permit.json").mkdir(parents=True)
    elif case == "final-is-symlink":
        elsewhere = tmp_path / "elsewhere" / "final"
        elsewhere.mkdir(parents=True)
        version.mkdir(parents=True)
        (version / "final").symlink_to(elsewhere, target_is_directory=True)
    elif case == "execution-is-symlink":
        elsewhere = tmp_path / "elsewhere" / "1"
        elsewhere.mkdir(parents=True)
        (version / "final").mkdir(parents=True)
        (version / "final" / "1").symlink_to(elsewhere, target_is_directory=True)
    elif case == "attempts-without-records":
        (execution / "attempts" / "1" / "runs").mkdir(parents=True)
    elif case == "experiments-is-symlink":
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (tmp_path / "runs").mkdir()
        (tmp_path / "runs" / "experiments").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(ClassifyError):
        final_run_ids(tmp_path)


def test_unreadable_directory_stops_the_final_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_final_execution(tmp_path, permit_ids={"standard": FINAL_A})
    unreadable = tmp_path / "runs" / "experiments" / "exp-x"
    real_scandir = os.scandir

    def scandir(path: object) -> object:
        if Path(os.fsdecode(path)) == unreadable:  # type: ignore[arg-type]
            raise PermissionError(13, "Permission denied", os.fspath(unreadable))
        return real_scandir(path)  # type: ignore[call-overload]

    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(ClassifyError):
        final_run_ids(tmp_path)


def test_final_run_reader_scans_once_for_planning_and_only_when_asked(tmp_path: Path) -> None:
    write_file(tmp_path, "runs/experiments/exp-x/v1/final/1/permit.json", b"{not json")
    facts = local_facts(tmp_path)  # 作るだけでは読まない
    data = "data/raw/oldcsv/x.csv"
    assert classify(data, facts=facts) == (Route(SEALED, "sealed/" + data, "default-sealed"),)
    with pytest.raises(ClassifyError):
        classify(f"runs/{OTHER}/manifest.json", facts=facts)

    write_final_execution(tmp_path, execution="1", permit_ids={"standard": FINAL_A})
    reader = final_run_reader(tmp_path)
    assert reader(FINAL_A) is True
    (tmp_path / "runs" / "experiments" / "exp-x" / "v1" / "final" / "1" / "permit.json").unlink()
    assert reader(FINAL_A) is True  # 下見の段は 1 回だけ走査して覚えている


def test_reread_final_runs_scans_again(tmp_path: Path) -> None:
    # 上げる直前の判定し直し（D37 §6.4 の A）は、覚えた走査を使わず読み直す
    facts = local_facts(tmp_path)
    run = f"runs/{FINAL_A}/manifest.json"
    assert classify(run, facts=facts) == (Route(RESEARCH, run, "runs"),)
    write_final_execution(tmp_path, permit_ids={"standard": FINAL_A})
    assert classify(run, facts=facts) == (Route(RESEARCH, run, "runs"),)  # 覚えている
    assert isinstance(classify(run, facts=facts.reread_final_runs()), Skip)
    # 注入した事実（覚えない）は、そのまま使う
    assert _RUNS.reread_final_runs() is _RUNS


def test_final_layout_names_match_the_final_validation_code() -> None:
    assert classify_module.FINAL_DIRECTORY == final_pending.FINAL_DIRECTORY
    assert classify_module.PERMIT_FILE == final_pending.PERMIT_FILE
    assert classify_module.FINAL_EVALUATION_FILE == final_pending.FINAL_EVALUATION_FILE
    assert classify_module.ATTEMPTS_DIRECTORY == final_validation_records.ATTEMPTS_DIRECTORY
