"""幅の表の封印の部分の取り込みのテスト（D50 第6.3節・第11節の PR 7）。

材料はすべて人工（`tests/fixtures/spread_sealed.py`）。本物の封印の 1 分足・表の版は読まない。
"""

from __future__ import annotations

import csv
import ctypes
import io
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import polars as pl
import pytest

import odyssey_fx.app.spread_sealed as module
from odyssey_fx.app.cli.main import main
from odyssey_fx.app.config.calendars import load_calendar
from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.quality_checks import (
    QUALITY_CHECKS_DIRECTORY,
    load_quality_check_definition,
)
from odyssey_fx.app.config.spread_sealed import (
    SEALED_REQUIRED_DAYS_PATH,
    load_sealed_required_days,
)
from odyssey_fx.app.quality_check import QualityCheckRefused
from odyssey_fx.app.spread_sealed import (
    SPREAD_SEALED_CALENDAR_PATH,
    SPREAD_SEALED_CONFIG_FILES,
    SPREAD_SEALED_OUTPUT_KINDS,
    SPREAD_SEALED_TOOL,
    SealedSpreadAccepted,
    SpreadSealedRefused,
    accept_sealed_spread,
    spread_sealed_config_digest,
)
from odyssey_fx.evaluation.domain.quality_permit import QualityPermitRefusal, QualityTargetKind
from odyssey_fx.marketdata.adapters import spread_table_store
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.adapters.quality_access_log_store import (
    QUALITY_ACCESS_LOCK_PATH,
    QUALITY_ACCESS_LOG_PATH,
)
from odyssey_fx.marketdata.adapters.spread_table_store import load_spread_table
from odyssey_fx.marketdata.application import spread_sealed_intake
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.errors import HoldoutAccessViolation, SealedSpreadStop
from odyssey_fx.marketdata.domain.quality_access import QualityCheckKind
from odyssey_fx.marketdata.domain.spread_sealed import spread_sealed_part_of
from odyssey_fx.marketdata.domain.spread_table import SpreadTable, SpreadTableRef, version_id
from odyssey_fx.marketdata.domain.time_rule import TimeRuleVariant
from tests.fixtures.spread_sealed import (
    DEFINITION,
    MARKER_POINTS,
    OWN,
    OWN_RATIO,
    POOLED_RATIO,
    REPO_ROOT,
    REQUIRED,
    SYMBOLS,
    SpreadRepo,
    bars_of,
    build_repo,
    periods,
    write_base,
    write_sealed_snapshot,
)
from tests.fixtures.swap_sealed import fixed_ids, fixed_now
from tools.survey import sealed_run_lines
from tools.survey import spread_table as research_tool


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> SpreadRepo:
    return build_repo(tmp_path_factory.mktemp("spread_sealed") / "repo")


@pytest.fixture
def repo(template: SpreadRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SpreadRepo:
    root = tmp_path / "repo"
    monkeypatch.setattr(module, "CODE_ROOT", root)  # コマンドの入口から実行するテストのため
    shutil.copytree(template.root, root)
    return SpreadRepo(root=root, base=template.base)


def _accept(
    repo: SpreadRepo, base: str | None = None, place: Path | None = None
) -> SealedSpreadAccepted:
    return accept_sealed_spread(
        repo_root=repo.root,
        material_root=repo.root,
        successor_root=place or repo.place,
        base=base or repo.base,
        now=fixed_now,
        new_id=fixed_ids(),
        code_root=repo.root,
    )


def _argv(repo: SpreadRepo, place: Path | None = None) -> list[str]:
    roots = ["--material-root", str(repo.root), "--repo-root", str(repo.root)]
    where = ["--successor-root", str(place or repo.place)]
    return ["spread", "accept-sealed", "--base", repo.base, *roots, *where]


def _forbid_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("封印の partition を開いた")

    monkeypatch.setattr(ParquetSnapshotStore, "read_partition", fail)


def _snapshot_of(repo: SpreadRepo, symbol: str) -> Path:
    root = repo.root / "data" / "snapshots"
    (found,) = [path for path in root.iterdir() if (path / f"{symbol}_1m_bid").is_dir()]
    return found


# --- 後継の版の中身 -------------------------------------------------------------------------


def test_the_successor_keeps_the_research_part_and_holds_a_file_per_pair_and_week(
    repo: SpreadRepo,
) -> None:
    result = _accept(repo)
    assert repo.versions() == sorted([repo.base, result.version_id])
    base, manifest = repo.manifest(repo.base), repo.manifest(result.version_id)
    assert manifest["research_part_digest"] == base["research_part_digest"]
    assert version_id(manifest["identity"]) == manifest["id"] == result.version_id
    assert {**manifest["identity"], "sealed_part": None} == {
        **base["identity"],
        "sealed_part": None,
    }
    assert manifest["approval"] is None
    part = spread_sealed_part_of(manifest["identity"])
    assert part is not None
    assert part.symbols == SYMBOLS
    assert len(part.files) == result.files == len(SYMBOLS) * len(periods())
    directory = repo.directory(result.version_id)
    written = {
        path.relative_to(directory).as_posix()
        for path in (directory / "sealed").rglob("*")
        if path.is_file()
    }
    assert written == {entry.relative_path for entry in part.files}
    assert {entry.access_class for entry in part.files} == {
        "HOLDOUT_SINCE_2024",
        "FORWARD_HOLDOUT",
    }
    for name in ("table.csv", "correction.json"):
        assert (directory / name).read_bytes() == (repo.tables / repo.base / name).read_bytes()


def test_the_record_holds_the_conditions_and_says_final_validation_only(repo: SpreadRepo) -> None:
    manifest = repo.manifest(_accept(repo).version_id)
    sealed = manifest["identity"]["sealed_part"]
    assert sealed["required_days"] == {"days": REQUIRED, "delta": "1/2", "z": "2", "p": "1/2"}
    assert sealed["calendar"] == {"id": "fx_ny17_oanda", "version": 2}
    assert sealed["purpose"] == manifest["sealed_part"]["purpose"] == "FINAL_VALIDATION"
    assert "最終検証の分だけ" in manifest["sealed_part"]["note"]
    assert manifest["identity"]["partitions"]["USDJPY"] == {"period_split": "all", "kind_set": "5"}
    # 数は、ファイルの数と必要な日数だけ（行の数・観測の日数を持たない）。
    assert set(manifest["sealed_part"]) == {
        "status",
        "purpose",
        "note",
        "files",
        "date_range",
        "snapshots",
        "quality_access_id",
    }


def test_the_same_inputs_give_the_same_version(template: SpreadRepo, tmp_path: Path) -> None:
    ids = []
    for name in ("one", "two"):
        shutil.copytree(template.root, tmp_path / name)
        ids.append(_accept(SpreadRepo(tmp_path / name, template.base)).version_id)
    assert ids[0] == ids[1]


def _uneven(_symbol: str, moment: datetime) -> int | None:
    """欠け・負・0 が混ざる人工の幅。"""
    code = (moment.day * 7 + moment.hour * 3 + moment.minute // 15) % 11
    if code == 0:
        return None
    return {1: -5, 2: 0}.get(code, code * 13)


def test_the_series_and_the_verdicts_agree_with_the_research_tool(
    template: SpreadRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """研究期間の表のツールと同じ数え方・同じ日ごとの平均になる（人工の材料。第6.3.1節の B3）。"""
    root = tmp_path / "repo"
    shutil.copytree(template.root, root)
    shutil.rmtree(root / "data" / "snapshots")
    weeks = periods(9)
    for symbol in SYMBOLS:
        write_sealed_snapshot(root, symbol, weeks, spread_of=_uneven)
    repo = SpreadRepo(root, template.base)
    result = _accept(repo)
    part = spread_sealed_part_of(repo.manifest(result.version_id)["identity"])
    assert part is not None

    calendar = load_calendar(REPO_ROOT / SPREAD_SEALED_CALENDAR_PATH)
    start = int(weeks[0].start.value.timestamp())
    monkeypatch.setattr(research_tool, "RESEARCH_START", start)
    seen: set[bool] = set()
    for symbol, ratio in (("USDJPY", OWN_RATIO), ("AUDUSD", POOLED_RATIO)):
        rows = [row for row in part.sufficiency if row.symbol == symbol]
        files = [entry for entry in part.files if entry.symbol == symbol]
        series: dict[tuple[str, int], Fraction] = {}
        for index, week in enumerate(weeks):
            end = int(week.end.value.timestamp())
            monkeypatch.setattr(research_tool, "RESEARCH_END", end)
            bars = [bar for item in weeks[: index + 1] for bar in bars_of(symbol, item, _uneven)]
            frame = pl.DataFrame(
                {
                    "minute": [int(bar.bar_start.value.timestamp()) for bar in bars],
                    "spread": [bar.minute.spread for bar in bars if bar.minute is not None],
                }
            )
            material = research_tool.collect(
                symbol,
                frame,
                Decimal("0.001"),
                None,
                {},
                sessions=research_tool.open_sessions(calendar, start, end),
            )
            counts = research_tool.partition_counts(
                material.days, research_tool.calendar_slots(calendar, start, end), "all", "5"
            )
            expected = all(c.observed_days >= REQUIRED for c in counts.values() if c.required)
            assert rows[index].sufficient is expected
            seen.add(expected)
            path = repo.directory(result.version_id) / files[index].relative_path
            for line in csv.DictReader(io.StringIO(path.read_text(encoding="utf-8"))):
                series[(line["start_date"], int(line["slot"]))] = Fraction(line["value"])
        point = Fraction("0.001") if symbol == "USDJPY" else Fraction("0.00001")
        assert series == {
            (slot.start_date.isoformat(), slot.slot): Fraction(day.sum_col, day.n_col)
            * Fraction(ratio)
            * point
            for slot, day in material.days.items()
            if day.observed
        }
    assert seen == {True, False}  # 足りない週と足りる週の両方を比べた


def test_a_pair_that_never_has_enough_days_is_marked_and_the_version_is_still_built(
    template: SpreadRepo, tmp_path: Path
) -> None:
    root = tmp_path / "repo"
    shutil.copytree(template.root, root)
    repo = SpreadRepo(root, template.base)
    shutil.rmtree(_snapshot_of(repo, "GBPUSD"))
    # 人工: 毎日 12:00 UTC の 1 本だけ記録が無い。
    write_sealed_snapshot(
        root,
        "GBPUSD",
        periods(),
        spread_of=lambda _s, m: None if (m.hour, m.minute) == (12, 0) else 1,
    )
    result = _accept(repo)
    assert result.sufficient == {symbol: symbol != "GBPUSD" for symbol in SYMBOLS}


def test_the_verdicts_of_a_result_cannot_be_changed() -> None:
    given = {"USDJPY": False}
    result = SealedSpreadAccepted(
        version_id="a" * 64,
        research_part_digest="b" * 64,
        base="c" * 64,
        access_id="d",
        files=1,
        first=periods()[0].start,
        last=periods()[0].end,
        sufficient=given,
        directory=Path("artificial"),
    )
    with pytest.raises(TypeError):
        result.sufficient["USDJPY"] = True  # type: ignore[index]
    given["USDJPY"] = True  # 渡した側の写像を変えても、結果は変わらない
    assert result.sufficient == {"USDJPY": False}


# --- 読む partition の選び方（2 回目の軽い c・d） ------------------------------------------


def test_the_first_approved_of_two_equal_partitions_is_read(repo: SpreadRepo) -> None:
    first = write_sealed_snapshot(
        repo.root, "USDJPY", periods()[:2], approved_at="2026-11-01T00:00:00Z"
    )
    kept = _snapshot_of_all(repo, "USDJPY") - {first}
    snapshots = repo.manifest(_accept(repo).version_id)["sealed_part"]["snapshots"]
    assert first in snapshots and kept <= set(snapshots)


def _names_no_place(text: str) -> None:
    """止まりの文が、通貨・週・日付を名指ししない（ADR-0037 第9項の 2026-12-24 の注記）。"""
    assert not [symbol for symbol in SYMBOLS if symbol in text], text
    assert "2024" not in text, text


def test_a_sparse_week_and_a_week_without_records_are_not_gaps(repo: SpreadRepo) -> None:
    """休場などで記録が少ない・1 本も無い週は、partition があれば抜けではない（2 回目の軽い d）。"""
    weeks = periods()
    empty, sparse = weeks[2], weeks[3]

    def spread_of(_symbol: str, moment: datetime) -> int | None:
        if empty.start.value <= moment < empty.end.value:
            return None
        if sparse.start.value <= moment < sparse.end.value:
            return 1 if (moment.day, moment.hour) == (23, 12) else None
        return 1

    shutil.rmtree(_snapshot_of(repo, "EURUSD"))
    write_sealed_snapshot(repo.root, "EURUSD", weeks, spread_of=spread_of)
    result = _accept(repo)
    assert result.files == len(SYMBOLS) * len(weeks)
    directory = repo.directory(result.version_id) / "sealed" / "EURUSD" / "FORWARD_HOLDOUT"
    rows = [len(path.read_text().splitlines()) - 1 for path in sorted(directory.iterdir())]
    assert rows[0] == 0 and rows[1] == 4  # 記録の無い週と、15 分 4 つだけの週


def _snapshot_of_all(repo: SpreadRepo, symbol: str) -> set[str]:
    root = repo.root / "data" / "snapshots"
    return {path.name for path in root.iterdir() if (path / f"{symbol}_1m_bid").is_dir()}


def test_two_different_partitions_of_the_same_week_stop_before_reading(
    repo: SpreadRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_sealed_snapshot(repo.root, "USDJPY", periods()[:1], spread_of=lambda _s, _m: 3)
    write_sealed_snapshot(repo.root, "USDJPY", periods()[1:2], spread_of=lambda _s, _m: 3)
    _forbid_reads(monkeypatch)
    with pytest.raises(SealedSpreadStop, match="different digests") as caught:
        _accept(repo)
    _names_no_place(str(caught.value))
    assert repo.versions() == [repo.base]


@pytest.mark.parametrize("missing", ["middle", "last"])
def test_a_missing_week_stops_everything_without_naming_it(
    repo: SpreadRepo, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    shutil.rmtree(_snapshot_of(repo, "EURUSD"))
    weeks = periods()
    del weeks[2 if missing == "middle" else -1]
    write_sealed_snapshot(repo.root, "EURUSD", weeks)
    _forbid_reads(monkeypatch)
    with pytest.raises(SealedSpreadStop) as caught:
        _accept(repo)
    _names_no_place(str(caught.value))
    assert repo.access_log() == ""
    assert repo.versions() == [repo.base]


@pytest.mark.parametrize(
    ("approved_at", "variant"),
    [(None, TimeRuleVariant.STANDARD), ("2026-11-01T00:00:00Z", TimeRuleVariant.CANDIDATE)],
)
def test_unapproved_and_candidate_set_partitions_are_not_used(
    repo: SpreadRepo, approved_at: str | None, variant: TimeRuleVariant
) -> None:
    other = write_sealed_snapshot(
        repo.root,
        "USDJPY",
        periods(),
        spread_of=lambda _s, _m: 3,
        approved_at=approved_at,
        variant=variant,
    )
    assert other not in repo.manifest(_accept(repo).version_id)["sealed_part"]["snapshots"]


# --- 読む前の照合と関所 -------------------------------------------------------------------


@pytest.mark.parametrize(
    "case",
    [
        "unapproved",
        "other_tool",
        *(f"other_shared:{name}" for name in research_tool.SHARED_CODE),
        "no_shared_code",
        "one_shared_file_missing",
        "year",
        "form",
        "own_missing",
        "negative",
        "symbol_file",
        "correction_file",
    ],
)
def test_an_unusable_base_is_refused_before_reading(
    repo: SpreadRepo, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    shutil.rmtree(repo.tables / repo.base)
    if case == "unapproved":
        base = write_base(repo.root, approved=False)
    elif case == "other_tool":
        # 研究期間のツールを直した後に残っている、直す前のツールで作った表の版（人工）。
        base = write_base(repo.root, code={**research_tool.code_hashes(), "tool_sha256": "a" * 64})
    elif case.startswith("other_shared:"):
        # ツールは同じで、値を決める共通のコードの 1 つだけが違うときに作った表の版（人工）。
        code = research_tool.code_hashes()
        code["shared_code_sha256"][case.removeprefix("other_shared:")] = "a" * 64
        base = write_base(repo.root, code=code)
    elif case == "no_shared_code":
        # 共通のコードを記録に残す前のツールの形（人工）。
        base = write_base(
            repo.root, code={"tool_sha256": research_tool.code_hashes()["tool_sha256"]}
        )
    elif case == "one_shared_file_missing":
        code = research_tool.code_hashes()
        code["shared_code_sha256"].popitem()
        base = write_base(repo.root, code=code)
    elif case == "year":
        base = write_base(repo.root, split="year")
    elif case == "form":
        base = write_base(repo.root, form="diff_global")
    elif case == "own_missing":
        base = write_base(repo.root, correction_change=lambda scopes: scopes.pop("USDJPY"))
    elif case == "negative":
        base = write_base(
            repo.root,
            correction_change=lambda scopes: scopes.update(pooled=[{"key": None, "value": "-7/3"}]),
        )
    else:
        base = write_base(repo.root)
        path = (
            repo.root / "configs" / "symbols" / "USDJPY.yaml"
            if case == "symbol_file"
            else repo.tables / base / "correction.json"
        )
        path.write_bytes(path.read_bytes() + b"\n")
    _forbid_reads(monkeypatch)
    with pytest.raises(SpreadSealedRefused) as caught:
        _accept(repo, base)
    assert "7/3" not in str(caught.value)
    assert repo.access_log() == ""
    assert repo.versions() == [base]


def test_a_successor_cannot_be_the_base_of_another_successor(repo: SpreadRepo) -> None:
    version = _accept(repo).version_id
    payload = repo.manifest(version)
    payload["approval"] = {"by": "人工の承認者", "at_utc": "2026-12-25T00:00:00Z"}
    shutil.copytree(repo.place / version, repo.tables / version)
    (repo.tables / version / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(SpreadSealedRefused, match="封印の部分がもうある"):
        _accept(repo, version, repo.root.with_name("another_place"))


def test_without_a_definition_nothing_is_read_or_written(
    repo: SpreadRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo.root / QUALITY_CHECKS_DIRECTORY / DEFINITION).unlink()
    _forbid_reads(monkeypatch)
    with pytest.raises(QualityCheckRefused) as caught:
        _accept(repo)
    assert caught.value.refusal.kind is QualityPermitRefusal.NO_DEFINITION
    assert repo.access_log() == ""
    assert repo.versions() == [repo.base]


@pytest.mark.parametrize("path", SPREAD_SEALED_CONFIG_FILES, ids=lambda p: p.name)
def test_a_changed_config_file_no_longer_matches_the_definition(
    repo: SpreadRepo, monkeypatch: pytest.MonkeyPatch, path: Path
) -> None:
    target = repo.root / path
    target.write_bytes(target.read_bytes() + b"# changed\n")
    _forbid_reads(monkeypatch)
    with pytest.raises(QualityCheckRefused) as caught:
        _accept(repo)
    assert caught.value.refusal.kind is QualityPermitRefusal.DEFINITION_MISMATCH


def test_the_access_log_names_the_tool_and_only_the_allowed_outputs(repo: SpreadRepo) -> None:
    result = _accept(repo)
    start, end = (json.loads(line) for line in repo.access_log().splitlines())
    assert start["access_id"] == end["access_id"] == result.access_id
    assert start["tool"] == {"name": "oanda_spread_sealed_accept", "version": "1"}
    assert sorted(start["output_kinds"]) == ["COUNTS", "HASHES", "PASS_FAIL", "TIMES"]
    assert end["result"] == "COMPLETED"
    # 消費の記録は書かない（決定 P14）。
    assert not list((repo.root / "data" / "snapshots").rglob("access_log.jsonl"))


def test_without_a_start_row_nothing_is_read(
    repo: SpreadRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo.root / QUALITY_ACCESS_LOCK_PATH).write_text("held\n", encoding="utf-8")
    _forbid_reads(monkeypatch)
    with pytest.raises(QualityCheckRefused) as caught:
        _accept(repo)
    assert caught.value.refusal.kind is QualityPermitRefusal.RECORD_FAILED
    assert repo.access_log() == ""
    assert repo.versions() == [repo.base]


def test_without_an_end_row_no_successor_is_published(
    repo: SpreadRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = spread_table_store.stage_version

    def stage_then_lock(*args: object) -> Path:
        staged = original(*args)  # type: ignore[arg-type]
        (repo.root / QUALITY_ACCESS_LOCK_PATH).write_text("locked", encoding="utf-8")
        return staged

    monkeypatch.setattr(module, "stage_version", stage_then_lock)
    with pytest.raises(QualityCheckRefused) as caught:
        _accept(repo)
    assert caught.value.refusal.kind is QualityPermitRefusal.RECORD_FAILED
    assert repo.versions() == [repo.base]


def test_a_failed_move_to_the_final_name_leaves_nothing(
    repo: SpreadRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object) -> None:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr("os.rename", fail)
    with pytest.raises(OSError):
        _accept(repo)
    assert repo.versions() == [repo.base]  # 組み立ての途中の保存先も残らない


# --- 値も件数も出さない（第6.3.1節の B4・決定 P15） ----------------------------------------


def _tracked_text(repo: SpreadRepo, version: str) -> str:
    return (repo.directory(version) / "manifest.json").read_text(encoding="utf-8")


def test_no_output_carries_a_value_a_day_or_a_row_count(
    repo: SpreadRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(_argv(repo))
    captured = capsys.readouterr()
    assert code == 0, captured.out + captured.err
    (version,) = [item for item in repo.versions() if item != repo.base]
    series = sorted((repo.directory(version) / "sealed").rglob("*.csv"))
    lines = [line for path in series for line in path.read_text().splitlines()[1:]]
    values = {line.split(",")[2] for line in lines}
    days = {line.split(",")[0] for line in lines}
    row_counts = {len(path.read_text().splitlines()) - 1 for path in series}
    row_counts |= {len(lines), len(lines) // len(SYMBOLS)}
    per_cell: dict[tuple[str, str, int], set[str]] = {}
    for path in series:
        for line in path.read_text().splitlines()[1:]:
            day, slot, _ = line.split(",")
            cell = (path.parts[-3], slot, date.fromisoformat(day).weekday())
            per_cell.setdefault(cell, set()).add(day)
    day_counts = {len(found) for found in per_cell.values()}
    marks = {str(MARKER_POINTS), *values, *(part for v in values for part in v.split("/"))}
    marks |= {OWN_RATIO, POOLED_RATIO}
    outputs = {"stdout": captured.out + captured.err, "manifest": _tracked_text(repo, version)}
    allowed_days = {str(moment)[:10] for moment in (periods()[0].start, periods()[-1].end)}
    for where, text in {**outputs, "access_log": repo.access_log()}.items():
        assert not [mark for mark in marks if len(mark) > 3 and mark in text], where
    for where, text in outputs.items():
        assert not [day for day in days - allowed_days if day in text], where
    numbers = _integers(json.loads(outputs["manifest"])["sealed_part"])
    numbers |= _integers(json.loads(outputs["manifest"])["identity"]["sealed_part"])
    assert numbers == {len(series), REQUIRED, 2}  # ファイルの数・必要な日数・カレンダーの版
    # 画面に出る整数はファイルの数だけ（識別子・時刻・保存先の中の数字は数えない）。
    shown = outputs["stdout"].replace(str(repo.root), "")
    assert {int(text) for text in re.findall(r"(?<![\w./:-])\d+(?![\w./:-])", shown)} == {
        len(series)
    }
    # 閲覧の記録に、整数の欄は行の形の版のほかに無い。
    recorded = [json.loads(line) for line in repo.access_log().splitlines()]
    logged = _integers([{k: v for k, v in r.items() if k != "schema_version"} for r in recorded])
    for where, found in (("stdout", {len(series)}), ("access_log", logged), ("manifest", numbers)):
        assert not found & row_counts, where
    assert logged == set()
    assert not {len(series)} & day_counts
    assert day_counts & {REQUIRED, REQUIRED + 1}  # 数え方が空でないことの検査
    for symbol in SYMBOLS:
        assert f"{symbol}: 足りる" in captured.out
    _assert_only_fixed_lines(captured.out + captured.err)


def _integers(value: object) -> set[int]:
    if isinstance(value, dict):
        return {n for item in value.values() for n in _integers(item)}
    if isinstance(value, list):
        return {n for item in value for n in _integers(item)}
    return {value} if isinstance(value, int) else set()


def test_a_stop_after_reading_withholds_foreign_exception_messages(
    repo: SpreadRepo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def leak(*_args: object, **_kwargs: object) -> Sequence[object]:
        raise ValueError(f"row 12 on 2024-01-09: {MARKER_POINTS}")

    monkeypatch.setattr(ParquetSnapshotStore, "read_partition", leak)
    code = main(_argv(repo))
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert code == 1 and "ValueError" in text
    assert str(MARKER_POINTS) not in text and "2024-01-09" not in text and "row 12" not in text
    assert repo.versions() == [repo.base]
    assert json.loads(repo.access_log().splitlines()[-1])["result"] == "STOPPED"


@pytest.mark.parametrize("stage", ["permit", "outside", "write"])
def test_every_stop_after_the_start_row_names_no_pair_week_or_day(
    repo: SpreadRepo, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    """関所の外の読み取り・週の外の足・書き込みの失敗の文も、場所を名指ししない。"""
    place = "USDJPY_1m_bid/FORWARD_HOLDOUT/20240114T2200Z"

    def fail(*_args: object, **_kwargs: object) -> None:
        if stage == "permit":
            raise HoldoutAccessViolation(f"the permit does not cover {place}")
        raise OSError(28, "No space left on device", place)

    if stage == "outside":
        original = ParquetSnapshotStore.read_partition
        week = periods()[1]

        def shifted(self: ParquetSnapshotStore, *args: object) -> Sequence[Bar]:
            bars = list(original(self, *args))  # type: ignore[arg-type]
            symbol = str(bars[0].series.symbol)
            return [*bars, *bars_of(symbol, week)[:1]] if bars[0].bar_start < week.start else bars

        monkeypatch.setattr(ParquetSnapshotStore, "read_partition", shifted)
        monkeypatch.setattr(spread_sealed_intake, "partition_digest_hex", _recorded_digest(repo))
    elif stage == "permit":
        monkeypatch.setattr(ParquetSnapshotStore, "read_partition", fail)
    else:
        monkeypatch.setattr(module, "stage_version", fail)
    with pytest.raises(SealedSpreadStop) as caught:
        _accept(repo)
    if stage == "outside":
        assert "outside its trading week" in str(caught.value)
    _names_no_place(str(caught.value))
    assert repo.versions() == [repo.base]
    assert json.loads(repo.access_log().splitlines()[-1])["result"] == "STOPPED"


def _recorded_digest(repo: SpreadRepo) -> Callable[[Sequence[Bar]], str]:
    """足の並びの最初の足の週の、manifest に記録したダイジェスト（照合を通すための人工の物）。"""
    store = ParquetSnapshotStore(root=repo.root / "data" / "snapshots")
    known = {
        (str(record.partition_id.series.symbol), record.interval.start): record.digest.hex
        for path in (repo.root / "data" / "snapshots").iterdir()
        for record in store.read_manifest(path.name).partitions
    }

    def digest(bars: Sequence[Bar]) -> str:
        first = bars[0]
        start = max(w.start for w in periods() if w.start <= first.bar_start)
        return known[(str(first.series.symbol), start)]

    return digest


def test_a_partition_that_differs_from_its_manifest_stops(
    repo: SpreadRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = ParquetSnapshotStore.read_partition
    monkeypatch.setattr(
        ParquetSnapshotStore,
        "read_partition",
        lambda self, *args: list(original(self, *args))[:-1],
    )
    with pytest.raises(SealedSpreadStop, match="digest") as caught:
        _accept(repo)
    _names_no_place(str(caught.value))
    assert repo.versions() == [repo.base]


# --- 画面に出る文の守りと、3 つの場所（D50 v0.22） -----------------------------------------


def _write_everywhere() -> None:
    """外部の部品が画面に書く 4 つの道で、目印の値を書く。"""
    text = f"row 12 on 2024-01-09: {MARKER_POINTS}"
    print(text)
    print(text, file=sys.stderr)
    os.write(1, text.encode())
    os.write(2, text.encode())
    ctypes.CDLL(None).printf(text.encode() + b"\n")  # C の出口にためる


def _shown(capfd: pytest.CaptureFixture[str]) -> str:
    ctypes.CDLL(None).fflush(None)  # プロセスの終わりに C の出口から出る文も数える
    captured = capfd.readouterr()
    return captured.out + captured.err


def _assert_only_fixed_lines(text: str) -> None:
    kept, others = sealed_run_lines.split_lines(text.encode("utf-8"))
    assert kept and not others, text


def test_text_written_while_reading_never_reaches_the_screen(
    repo: SpreadRepo, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    original = ParquetSnapshotStore.read_partition

    def noisy(self: ParquetSnapshotStore, *args: object) -> Sequence[Bar]:
        _write_everywhere()
        return original(self, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(ParquetSnapshotStore, "read_partition", noisy)
    assert main(_argv(repo)) == 0
    text = _shown(capfd)
    assert str(MARKER_POINTS) not in text and "2024-01-09" not in text and "row 12" not in text
    _assert_only_fixed_lines(text)
    print("戻った")
    assert _shown(capfd) == "戻った\n"  # 守りの後は、画面に出る


@pytest.mark.parametrize(
    "error", [pl.exceptions.PanicException, KeyboardInterrupt, SystemExit, ValueError]
)
def test_a_sudden_stop_while_reading_shows_only_its_kind(
    repo: SpreadRepo,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    error: type[BaseException],
) -> None:
    """`Exception` の下に無い停止（外部の部品の内部の異常など）も、値の無い文になる。"""

    def leak(*_args: object, **_kwargs: object) -> Sequence[object]:
        _write_everywhere()
        raise error(f"row 12 on 2024-01-09: {MARKER_POINTS}")

    monkeypatch.setattr(ParquetSnapshotStore, "read_partition", leak)
    assert main(_argv(repo)) == 1
    text = _shown(capfd)
    assert error.__name__ in text
    for where in (text, repo.access_log()):
        assert not [mark for mark in (str(MARKER_POINTS), "2024-01-09", "row 12") if mark in where]
    _assert_only_fixed_lines(text)
    assert json.loads(repo.access_log().splitlines()[-1])["result"] == "STOPPED"
    assert not repo.place.exists()


def test_a_refusal_of_the_gate_shows_only_its_kind(
    repo: SpreadRepo, capfd: pytest.CaptureFixture[str]
) -> None:
    (repo.root / QUALITY_ACCESS_LOCK_PATH).write_text("held\n", encoding="utf-8")
    assert main(_argv(repo)) == 1
    text = _shown(capfd)
    assert "RECORD_FAILED" in text
    _assert_only_fixed_lines(text)


def test_the_place_argument_is_required(repo: SpreadRepo) -> None:
    argv = _argv(repo)
    for name in ("--successor-root", "--material-root"):
        at = argv.index(name)
        with pytest.raises(SystemExit) as caught:
            main([*argv[:at], *argv[at + 2 :]])
        assert caught.value.code == 2
    assert repo.access_log() == ""


@pytest.mark.parametrize("case", ["official", "work_tree", "existing", "link", "no_parent"])
def test_an_unusable_place_is_refused_before_the_start_row(
    repo: SpreadRepo,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    case: str,
) -> None:
    place = repo.root.with_name("other")
    if case == "official":
        place = repo.tables
    elif case == "work_tree":  # worktree の `.git` はファイル
        place.mkdir()
        (place / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
        place = place / "new" / "tables"
    elif case == "existing":
        place.mkdir()
    elif case == "link":
        place.symlink_to(repo.root.with_name("nowhere"))
    else:
        place = place / "tables"
    _forbid_reads(monkeypatch)
    assert main(_argv(repo, place)) == 1
    text = _shown(capfd)
    assert "始めなかった" in text
    _assert_only_fixed_lines(text)
    assert repo.access_log() == ""
    assert repo.versions() == [repo.base]


def test_the_settings_and_the_materials_come_from_their_own_folders(
    repo: SpreadRepo, tmp_path: Path
) -> None:
    """設定と閲覧の記録は実行の作業フォルダ、1 分足と元の表は材料のフォルダ（読むだけ）。"""
    materials = tmp_path / "materials"
    materials.mkdir()
    shutil.move(repo.root / "data", materials / "data")
    before = {p: p.read_bytes() for p in materials.rglob("*") if p.is_file()}
    result = accept_sealed_spread(
        repo_root=repo.root,
        material_root=materials,
        successor_root=repo.place,
        base=repo.base,
        now=fixed_now,
        new_id=fixed_ids(),
        code_root=repo.root,
    )
    assert result.directory == repo.place / result.version_id and result.directory.is_dir()
    assert repo.place.stat().st_mode & 0o777 == 0o700  # 開けるのは本人だけ
    assert {p: p.read_bytes() for p in materials.rglob("*") if p.is_file()} == before
    assert len(repo.access_log().splitlines()) == 2


def test_the_settings_must_come_from_the_folder_of_the_code(
    repo: SpreadRepo, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(module, "CODE_ROOT", tmp_path)
    _forbid_reads(monkeypatch)
    with pytest.raises(SpreadSealedRefused, match="作業フォルダと違う"):
        accept_sealed_spread(
            repo_root=repo.root,
            material_root=repo.root,
            successor_root=repo.place,
            base=repo.base,
        )
    assert repo.access_log() == "" and not repo.place.exists()


def test_the_commit_is_recorded_outside_the_identity(repo: SpreadRepo, tmp_path: Path) -> None:
    def head() -> str:
        argv = ["git", "rev-parse", "HEAD"]
        run = subprocess.run(argv, cwd=repo.root, capture_output=True, text=True, check=True)
        return run.stdout.strip()

    first = _accept(repo)
    manifest = repo.manifest(first.version_id)
    clue = manifest["built_from"]
    assert (clue["git_commit"], clue["uncommitted_changes"]) == (head(), False)
    assert set(clue) == set(research_tool.built_from(REPO_ROOT))  # 研究期間の表と同じ形
    assert "built_from" not in manifest["identity"]
    # コミットと、コミットしていない直しの有無が違っても、識別子は同じ。
    commit = ["-c", "user.name=a", "-c", "user.email=a@example.invalid", "-c"]
    commit += ["commit.gpgsign=false", "commit", "--quiet", "--allow-empty", "-m", "artificial"]
    subprocess.run(["git", *commit], cwd=repo.root, check=True, capture_output=True)
    (repo.root / "uv.lock").write_text("# 人工の直し\n", encoding="utf-8")
    (repo.root / QUALITY_ACCESS_LOG_PATH).write_bytes(b"")  # 人工の識別子が 1 回目と重なるため
    second = _accept(repo, place=tmp_path / "second")
    path = tmp_path / "second" / second.version_id / "manifest.json"
    changed = json.loads(path.read_text(encoding="utf-8"))["built_from"]
    assert second.version_id == first.version_id
    assert (changed["git_commit"], changed["uncommitted_changes"]) == (head(), True)
    assert changed["git_commit"] != clue["git_commit"]


@pytest.mark.parametrize("missing", [".git", "uv.lock"])
def test_an_unknown_commit_stops_before_reading(
    repo: SpreadRepo, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    (repo.root / missing).rename(repo.root.with_name("moved"))
    _forbid_reads(monkeypatch)
    with pytest.raises(SpreadSealedRefused, match="読めない"):
        _accept(repo)
    assert repo.access_log() == "" and not repo.place.exists()


# --- 研究の run は封印の部分を開かない（B5） ----------------------------------------------


def test_the_research_reader_never_opens_the_sealed_files(repo: SpreadRepo) -> None:
    version = _accept(repo).version_id
    payload = repo.manifest(version)
    payload["approval"] = {"by": "人工の承認者", "at_utc": "2026-12-25T00:00:00Z"}
    (repo.directory(version) / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    shutil.rmtree(repo.directory(version) / "sealed")
    table = load_spread_table(
        repo.place,
        SpreadTableRef(version_id=version, research_part_digest=payload["research_part_digest"]),
    )
    assert isinstance(table, SpreadTable)
    assert table.cell_at("USDJPY", periods()[1].start) is None  # 封印の期間の時刻は覆わない


# --- 本物の設定と許可の定義 ---------------------------------------------------------------


def test_the_repository_config_fixes_one_hundred_days() -> None:
    required = load_sealed_required_days(REPO_ROOT / SEALED_REQUIRED_DAYS_PATH)
    assert required.material() == {"days": 100, "delta": "1/10", "z": "2", "p": "1/2"}
    assert required.days == research_tool.required_count(required.delta, required.z, required.p)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("required_days: 100", "required_days: 70"),
        ("FINAL_VALIDATION\n", "FORWARD_VALIDATION\n"),
        ('delta: "1/10"', 'delta: "0"'),
        ('z: "2"', 'z: "x"'),
    ],
)
def test_a_config_that_breaks_the_formula_or_the_purpose_is_refused(
    tmp_path: Path, old: str, new: str
) -> None:
    text = (REPO_ROOT / SEALED_REQUIRED_DAYS_PATH).read_text(encoding="utf-8")
    assert old in text
    path = tmp_path / "config.yaml"
    path.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_sealed_required_days(path)


def test_the_repository_definition_matches_the_repository_config_files() -> None:
    definition = load_quality_check_definition(REPO_ROOT / QUALITY_CHECKS_DIRECTORY / DEFINITION)
    assert definition.tool == SPREAD_SEALED_TOOL
    assert definition.config_digest == spread_sealed_config_digest(REPO_ROOT)
    assert definition.check_kind is QualityCheckKind.ACCEPTANCE
    assert definition.target_kind is QualityTargetKind.PARTITION
    assert definition.timeframes == {"1m"}
    assert {str(symbol) for symbol in definition.symbols} == set(SYMBOLS)
    assert definition.output_kinds == SPREAD_SEALED_OUTPUT_KINDS


def test_git_tracks_only_the_manifest_of_a_successor() -> None:
    root = "data/spread_tables/" + "0" * 64
    paths = [
        f"{root}/manifest.json",
        f"{root}/table.csv",
        f"{root}/correction.json",
        f"{root}/sealed/USDJPY/HOLDOUT_SINCE_2024/20240107T2200Z.csv",
        "data/spread_tables/.staging-0-1/manifest.json",
    ]
    lines = subprocess.run(
        ["git", "check-ignore", "--no-index", "--verbose", *paths],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    # 1 行は「<ファイル>:<行>:<規則>\t<パス>」。`!` で始まる規則は、追跡に戻す規則。
    ignored = [
        line.split("\t")[1]
        for line in lines
        if not line.split("\t")[0].split(":", 2)[2].startswith("!")
    ]
    assert ignored == paths[1:]


def test_the_fixture_uses_the_same_own_pairs_as_the_research_tool() -> None:
    assert set(OWN) == set(research_tool.TICK_PAIRS)
