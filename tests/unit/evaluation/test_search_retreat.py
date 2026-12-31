"""探索の実験の同じ版の再実行の退避と「退避中」の印（D09 §11.3 の Q13 の1〜5）と記録のファイル名。

実験の版のディレクトリをテストの中に作り、`keep_previous_search_records`（記録票の保存の直後に
呼ぶ退避）を直接当てる。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.adapters.fs_store import (
    RETREAT_MARKER_FILE,
    keep_previous_search_records,
    next_kept_number,
    read_unit_records,
    unit_name,
    unit_of_name,
)
from odyssey_fx.evaluation.domain.errors import ArtifactAlreadyExists
from odyssey_fx.evaluation.domain.search import TrialPhase, TrialUnitKey
from odyssey_fx.evaluation.domain.variant import Variant


def _generation(directory: Path, tag: str) -> None:
    """前の世代の記録（結末記録・レポート・探索の記録）を置く。"""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "experiment_outcome.json").write_text(tag, encoding="utf-8")
    (directory / "report.md").write_text(tag, encoding="utf-8")
    (directory / "search").mkdir()
    (directory / "search" / "ledger_execution.json").write_text(tag, encoding="utf-8")


def test_the_previous_generation_moves_under_one_number_and_the_marker_is_removed(
    tmp_path: Path,
) -> None:
    _generation(tmp_path, "first")
    keep_previous_search_records(tmp_path)
    assert (tmp_path / "experiment_outcome.1.json").read_text(encoding="utf-8") == "first"
    assert (tmp_path / "report.1.md").is_file()
    assert (tmp_path / "search.1" / "ledger_execution.json").is_file()
    assert not (tmp_path / "search").exists()
    assert not (tmp_path / RETREAT_MARKER_FILE).exists()


def test_a_stopped_run_that_left_only_search_records_takes_the_next_number(tmp_path: Path) -> None:
    """途中で止まった実行は探索の記録だけを残すので、`search.<n>/` も連番に数える（§11.3）。"""
    (tmp_path / "search.1").mkdir(parents=True)
    (tmp_path / "search").mkdir()
    assert next_kept_number(tmp_path) == 2
    keep_previous_search_records(tmp_path)
    assert (tmp_path / "search.2").is_dir() and not (tmp_path / "search").exists()


def test_nothing_to_move_writes_no_marker(tmp_path: Path) -> None:
    keep_previous_search_records(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_a_marker_left_by_a_stopped_retreat_is_recovered_first(tmp_path: Path) -> None:
    """回復: 印の `n` で、元の場所にあるものだけを移し（移し済みは飛ばす）、印を消す（Q13 の4）。"""
    _generation(tmp_path, "previous")
    (tmp_path / "experiment_outcome.json").rename(tmp_path / "experiment_outcome.3.json")
    (tmp_path / RETREAT_MARKER_FILE).write_text(
        json.dumps({"schema_version": 1, "n": 3}), encoding="utf-8"
    )
    keep_previous_search_records(tmp_path)
    assert (tmp_path / "report.3.md").is_file()
    assert (tmp_path / "search.3").is_dir()
    assert not (tmp_path / RETREAT_MARKER_FILE).exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "experiment_outcome.3.json",
        "report.3.md",
        "search.3",
    ]


def test_the_same_record_both_in_place_and_kept_stops_and_keeps_the_marker(
    tmp_path: Path,
) -> None:
    """回復で元の場所と退避先の両方に同じ記録があれば、何も動かさず印も残して止める（Q13 の5）。"""
    _generation(tmp_path, "previous")
    (tmp_path / "report.2.md").write_text("kept", encoding="utf-8")
    (tmp_path / RETREAT_MARKER_FILE).write_text(
        json.dumps({"schema_version": 1, "n": 2}), encoding="utf-8"
    )
    with pytest.raises(ArtifactAlreadyExists, match="both in place and kept"):
        keep_previous_search_records(tmp_path)
    assert (tmp_path / "experiment_outcome.json").is_file()
    assert (tmp_path / "search").is_dir()
    assert (tmp_path / RETREAT_MARKER_FILE).is_file()


@pytest.mark.parametrize(
    ("name", "kept"),
    [("experiment_outcome.json", "experiment_outcome.3.json"), ("report.md", "report.3.md")],
)
def test_a_retreat_stopped_between_the_link_and_the_unlink_is_recovered(
    tmp_path: Path, name: str, kept: str
) -> None:
    """退避先を作った後、元を消す前に止まった形（同じ実体が 2 つの名前を持つ）は、元の名前だけを
    消して回復を続ける（Q13 の 4「何度途中で止まっても同じ結果になる」）。"""
    _generation(tmp_path, "previous")
    if name == "report.md":
        (tmp_path / "experiment_outcome.json").rename(tmp_path / "experiment_outcome.3.json")
    os.link(tmp_path / name, tmp_path / kept)
    (tmp_path / RETREAT_MARKER_FILE).write_text(
        json.dumps({"schema_version": 1, "n": 3}), encoding="utf-8"
    )
    keep_previous_search_records(tmp_path)
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "experiment_outcome.3.json",
        "report.3.md",
        "search.3",
    ]
    assert (tmp_path / kept).read_text(encoding="utf-8") == "previous"


def test_a_kept_copy_with_the_same_text_but_another_file_still_stops(tmp_path: Path) -> None:
    """中身の文字が同じでも、別の実体なら今のまま止まる（自動で片方を消さない）。"""
    _generation(tmp_path, "previous")
    (tmp_path / "report.2.md").write_text("previous", encoding="utf-8")
    (tmp_path / RETREAT_MARKER_FILE).write_text(
        json.dumps({"schema_version": 1, "n": 2}), encoding="utf-8"
    )
    with pytest.raises(ArtifactAlreadyExists, match="both in place and kept"):
        keep_previous_search_records(tmp_path)
    assert (tmp_path / "report.md").is_file() and (tmp_path / "report.2.md").is_file()


def test_a_kept_name_that_links_back_to_the_record_never_loses_the_record(tmp_path: Path) -> None:
    """退避先が元のファイルを指すシンボリックリンクなら止まる（元を消すと中身が失われる）。"""
    _generation(tmp_path, "previous")
    (tmp_path / "report.2.md").symlink_to(tmp_path / "report.md")
    (tmp_path / RETREAT_MARKER_FILE).write_text(
        json.dumps({"schema_version": 1, "n": 2}), encoding="utf-8"
    )
    with pytest.raises(ArtifactAlreadyExists):
        keep_previous_search_records(tmp_path)
    assert (tmp_path / "report.md").read_text(encoding="utf-8") == "previous"


@pytest.mark.parametrize(
    "text", ["{", '{"schema_version": 2, "n": 1}', '{"schema_version": 1, "n": 0}']
)
def test_an_unreadable_marker_stops_without_moving_anything(tmp_path: Path, text: str) -> None:
    _generation(tmp_path, "previous")
    (tmp_path / RETREAT_MARKER_FILE).write_text(text, encoding="utf-8")
    with pytest.raises(KernelValueError):
        keep_previous_search_records(tmp_path)
    assert (tmp_path / "experiment_outcome.json").is_file()
    assert (tmp_path / RETREAT_MARKER_FILE).read_text(encoding="utf-8") == text


@pytest.mark.parametrize(
    "unit",
    [
        TrialUnitKey(variant=Variant.STANDARD, fold_index=0, phase=TrialPhase.TRAIN, trial_index=0),
        TrialUnitKey(
            variant=Variant.CANDIDATE, fold_index=12, phase=TrialPhase.VALIDATION, trial_index=305
        ),
    ],
)
def test_the_unit_record_name_and_the_key_map_one_to_one(unit: TrialUnitKey) -> None:
    """組は保存先（`search/<組>/units/`）で、名前は組の中の鍵（2026-10-21 改訂。仮置き 47）。"""
    assert unit_of_name(unit_name(unit), unit.variant) == unit


@pytest.mark.parametrize(
    "name", ["f00_TRAIN_t0", "f0_TRAIN_t01", "f0_train_t0", "f0_TRAIN_t0\n", "f-1_TRAIN_t0", "x"]
)
def test_a_name_outside_the_pattern_is_a_structural_error(name: str) -> None:
    """名前は `f(0|[1-9][0-9]*)_(TRAIN|VALIDATION)_t(0|[1-9][0-9]*)` に完全一致するものだけ。"""
    with pytest.raises(KernelValueError):
        unit_of_name(name, Variant.STANDARD)


def test_a_stray_file_among_the_unit_records_is_a_structural_error(tmp_path: Path) -> None:
    units = tmp_path / "search" / "standard" / "units"
    units.mkdir(parents=True)
    (units / "f01_TRAIN_t0.json").write_text("{}", encoding="utf-8")
    with pytest.raises(KernelValueError):
        read_unit_records(tmp_path, Variant.STANDARD)
