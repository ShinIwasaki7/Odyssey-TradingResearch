"""事前スクリーニングを Voyager Research Engine に組み込む小さな部品
（`tools.ops.research_runner.screening`。D46 実装 PR 4）。

設定の読み方（表示だけ・線なし・知らないキーを拒む）、取り出しの時点の記録と照合、起動の記録の
排他、成果物の照合（試みの番号と起動の記録の識別子）、時間と最大メモリの読み方、事前登録の注記の
書式の検査（CI の検査 5）を確かめる。値はすべて人工で、成績の数値は扱わない。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from odyssey_fx.evaluation.application.screening_stage import SCREENING_ARTIFACT_SCHEMA
from tools.ops.hypothesis_cards.repo import DirView, ToolFailure
from tools.ops.research_runner.resources import (
    SCREENING_DAYS,
    SERIAL,
    estimate_seconds,
    screening_estimate_seconds,
    stage_estimate_seconds,
)
from tools.ops.research_runner.screening import (
    ARTIFACT_SCHEMA,
    LAUNCH_RECORD,
    SCREENING_CONFIG_PATH,
    config_record,
    create_launch_record,
    parse_settings,
    prereg_copy,
    read_measure,
    read_outcome,
    settings_at,
)
from tools.ops.runner_ci.records import PREREG

REPO = Path(__file__).resolve().parents[3]
CONFIG = b"schema_version: 1\nenabled: true\nmode: display_only\nline: null\nscreening_version: 1\n"


def test_the_shipped_setting_is_display_only_without_a_line_and_enabled() -> None:
    """出荷の設定は表示だけ・線なし・有効（決定 D46-L14 の「人間の go の後の別の PR」で有効に
    した。D46 第0.12節）。"""
    settings = parse_settings((REPO / SCREENING_CONFIG_PATH).read_bytes())
    assert settings.mode == "display_only" and settings.line is None
    assert settings.enabled is True and settings.screening_version == 1


@pytest.mark.parametrize(
    "broken",
    [
        CONFIG.replace(b"display_only", b"drop"),
        CONFIG.replace(b"line: null", b"line: 0.25"),
        CONFIG.replace(b"enabled: true", b"enabled: 1"),
        CONFIG.replace(b"screening_version: 1", b"screening_version: 0"),
        CONFIG + b"extra: 1\n",
        CONFIG.replace(b"schema_version: 1\n", b""),
        b"- not a mapping\n",
        b"key: [unclosed\n",
    ],
)
def test_a_broken_setting_is_a_tool_failure(broken: bytes) -> None:
    with pytest.raises(ToolFailure):
        parse_settings(broken)


def test_the_record_is_fixed_and_checked_by_digest(tmp_path: Path) -> None:
    (tmp_path / "configs" / "runner").mkdir(parents=True)
    (tmp_path / SCREENING_CONFIG_PATH).write_bytes(CONFIG)
    view = DirView(tmp_path)
    record = config_record(view, "c" * 40)
    assert record == {
        "path": SCREENING_CONFIG_PATH,
        "commit": "c" * 40,
        "sha256": hashlib.sha256(CONFIG).hexdigest(),
    }
    settings = settings_at(view, record)
    copy = prereg_copy(record, settings)
    assert copy["settings"] == {
        "enabled": True,
        "mode": "display_only",
        "line": None,
        "screening_version": 1,
    }
    (tmp_path / SCREENING_CONFIG_PATH).write_bytes(CONFIG.replace(b"true", b"false"))
    with pytest.raises(ToolFailure):
        settings_at(view, record)
    (tmp_path / SCREENING_CONFIG_PATH).unlink()
    assert config_record(view, "c" * 40) is None
    with pytest.raises(ToolFailure):
        settings_at(view, record)


def test_the_launch_record_is_created_only_once(tmp_path: Path) -> None:
    directory = tmp_path / "attempts" / "1"
    assert create_launch_record(directory, {"launch_id": "a" * 16})
    assert not create_launch_record(directory, {"launch_id": "b" * 16})
    assert json.loads((directory / LAUNCH_RECORD).read_text())["launch_id"] == "a" * 16


def _artifact(directory: Path, **override: object) -> None:
    data = {
        "schema": ARTIFACT_SCHEMA,
        "attempt": 1,
        "launch_id": "a" * 16,
        "status": "AVAILABLE",
        "verdict": "DISPLAY_ONLY",
        "trials": [{}, {}],
        "rejected_trials": [3],
        **override,
    }
    (directory / "screening.json").write_text(json.dumps(data), encoding="utf-8")


def test_the_outcome_is_read_only_when_attempt_and_launch_match(tmp_path: Path) -> None:
    assert ARTIFACT_SCHEMA == SCREENING_ARTIFACT_SCHEMA
    directory = tmp_path / "attempts" / "1"
    create_launch_record(directory, {"launch_id": "a" * 16})
    assert read_outcome(directory, attempt=1)[0] is None  # 成果物が無い
    _artifact(directory)
    outcome, why = read_outcome(directory, attempt=1)
    assert why == "" and outcome is not None
    assert outcome.as_mapping() == {
        "status": "AVAILABLE",
        "verdict": "DISPLAY_ONLY",
        "trials": 2,
        "rejected_trials": 1,
    }
    assert read_outcome(directory, attempt=2)[0] is None
    for override in (
        {"launch_id": "b" * 16},
        {"schema": "other"},
        {"attempt": True},
        {"status": "AVAILABLE", "verdict": None},
        {"status": "UNAVAILABLE", "verdict": "DISPLAY_ONLY"},
        {"trials": 4},
        {"status": ["AVAILABLE"]},
        {"status": {"AVAILABLE": 1}},
        {"verdict": ["DISPLAY_ONLY"]},
    ):
        _artifact(directory, **override)
        assert read_outcome(directory, attempt=1)[0] is None, override


def test_time_and_memory_are_read_from_the_command_line(tmp_path: Path) -> None:
    assert read_measure(tmp_path) == (None, None)
    (tmp_path / "output.log").write_text(
        "前さばき: 試行 1 の run を走らせる\n前さばきの時間: 61.0 秒、最大メモリ: 900 MiB\n",
        encoding="utf-8",
    )
    assert read_measure(tmp_path) == (61.0, 900 * (1 << 20))


def test_the_estimate_counts_one_variant_over_the_screening_period() -> None:
    assert SCREENING_DAYS == 728
    assert screening_estimate_seconds(4) == int(4 * 728 * 1.40)
    with pytest.raises(ValueError):
        screening_estimate_seconds(0)


def _note(**screening: object) -> dict[str, object]:
    return {
        "schema_version": 1,
        "card": "h-20261120-dual-ema",
        "version": 1,
        "experiment_id": "c_h20261120_dual_ema_gbpusd",
        "card_sha256": "a" * 64,
        "change_sha256": None,
        "generator_digest": "b" * 64,
        "generated": [{"path": "configs/experiments/x.yaml", "sha256": "c" * 64}],
        "checks": {
            "load": "PASS",
            "compile": "PASS",
            "prepare": "PASS",
            "trial_count": 4,
            "rejected_count": 0,
            "seconds": 1,
            "max_rss_bytes": 1,
        },
        **({"screening": screening} if screening else {}),
    }


def test_the_prereg_note_format_accepts_the_screening_copy() -> None:
    assert PREREG(_note(), "note") == []
    good = {
        "path": SCREENING_CONFIG_PATH,
        "commit": "d" * 40,
        "sha256": "e" * 64,
        "settings": {
            "enabled": True,
            "mode": "display_only",
            "line": None,
            "screening_version": 1,
        },
    }
    assert PREREG(_note(**good), "note") == []
    bad_settings = {**good, "settings": {**good["settings"], "mode": "drop"}}  # type: ignore[dict-item]
    assert PREREG(_note(**bad_settings), "note") != []
    assert PREREG(_note(**{**good, "commit": "short"}), "note") != []
    assert PREREG(_note(**{**good, "extra": 1}), "note") != []


def test_the_stage_estimate_counts_the_checks_and_the_path_only() -> None:
    """段 1 つは、組ごとに検証区間 1,743 日と経路 1,743 日（選定区間は実行しない。D45 §20.2）。"""
    assert stage_estimate_seconds(1) == int(3486 * 1.40)
    assert stage_estimate_seconds(2) == int(2 * 3486 * 1.40)
    # 探索の run の見積りから、選定区間の分（試行 1 つにつき 5 × 728 日）を除いた値と同じ。
    selection = int(2 * 5 * 728 * 1.40)
    assert abs(estimate_seconds(1, mode=SERIAL) - selection - stage_estimate_seconds(2)) <= 1
    for wrong in (0, 3):
        with pytest.raises(ValueError, match="組の数"):
            stage_estimate_seconds(wrong)
