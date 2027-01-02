"""計算の場所の設定と、カードごとの実行の場所の固定（D37 §5.7、D71 §3.1）のテスト。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from odyssey_fx.app.config.trial_ledger_store import TRIAL_LEDGER_STORE_PATH
from tools.ops.hypothesis_cards.repo import DirView, ToolFailure
from tools.ops.research_runner.cli import require_local_ledger
from tools.ops.research_runner.compute import (
    COMPUTE_PATH,
    MAC_ONLY,
    PlaceStore,
    compute_from_view,
    load_compute,
    parse_compute,
)

REPO = Path(__file__).resolve().parents[3]
LOCAL_LEDGER = "schema_version: 1\nstore: local\ns3: null\n"
S3_LEDGER = (
    "schema_version: 1\nstore: s3\ns3:\n  bucket: odyssey-ledger\n  profile: odyssey-runner\n"
)
MAC: dict[str, Any] = {"schema_version": 1, "place": "mac"}


def test_the_shipped_file_is_the_mac() -> None:
    """リポジトリの設定は `place: mac` だけ（D71 第3.1節の 1）。"""
    assert yaml.safe_load((REPO / COMPUTE_PATH).read_text(encoding="utf-8")) == MAC
    assert load_compute(REPO / COMPUTE_PATH) == MAC_ONLY == parse_compute(MAC)


@pytest.mark.parametrize(
    "data",
    [
        {"schema_version": 2, "place": "mac"},
        {"schema_version": 1},
        {"place": "mac"},
        {**MAC, "other": 1},
        # AWS を使っていた頃の値
        {**MAC, "place": "aws"},
        {**MAC, "place": "auto"},
        {**MAC, "auto": {"rule": "aws_first"}},
        {**MAC, "aws": None},
        {**MAC, "aws": {"research_bucket": ""}},
    ],
    ids=str,
)
def test_any_other_setting_is_a_tool_failure_and_never_the_mac(data: dict[str, Any]) -> None:
    with pytest.raises(ToolFailure, match="place: mac だけ"):
        parse_compute(data)


def test_a_missing_file_means_the_mac_and_a_broken_one_does_not(tmp_path: Path) -> None:
    assert load_compute(tmp_path / "absent.yaml") is MAC_ONLY
    assert compute_from_view(DirView(tmp_path)) is MAC_ONLY
    (tmp_path / COMPUTE_PATH).parent.mkdir(parents=True)
    (tmp_path / COMPUTE_PATH).write_text("place: [", encoding="utf-8")
    with pytest.raises(ToolFailure):
        compute_from_view(DirView(tmp_path))
    with pytest.raises(ToolFailure):
        load_compute(tmp_path / COMPUTE_PATH)


def test_the_place_is_fixed_once_and_unknown_cards_are_on_the_mac(tmp_path: Path) -> None:
    places = PlaceStore(tmp_path)
    assert places.place_of("h-old") == "mac"  # 場所の記録の無い古いカード（仮置き 54）
    places.fix("h-new", "aws", "2026-12-06T00:00:00Z")
    places.fix("h-new", "mac", "2026-12-07T00:00:00Z")  # 2 回目は変えない
    assert places.place_of("h-new") == "aws" and places.rule_of("h-new") is None
    assert places.record("h-new") == {
        "card_id": "h-new",
        "place": "aws",
        "fixed_at": "2026-12-06T00:00:00Z",
    }
    with pytest.raises(ValueError):
        places.fix("h-x", "gcp", "2026-12-06T00:00:00Z")
    (tmp_path / "places" / "h-bad.json").write_text("{", encoding="utf-8")
    with pytest.raises(ToolFailure):
        places.place_of("h-bad")


# --- 試行台帳の宣言（D71 §7.13） ------------------------------------------------------------------


def _declare(root: Path, text: str) -> Path:
    path = root / TRIAL_LEDGER_STORE_PATH
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    return root


def _no_origin() -> DirView:
    raise ToolFailure("origin/main を読めない")


def test_a_ledger_declared_on_s3_stops_before_the_step(tmp_path: Path) -> None:
    """宣言は `origin/main` の時点で読む。読めなければ、実行用の worktree のファイル。"""
    on_s3 = _declare(tmp_path / "s3", S3_LEDGER)
    local = _declare(tmp_path / "local", LOCAL_LEDGER)
    require_local_ledger(lambda: DirView(local), on_s3)
    require_local_ledger(lambda: DirView(REPO), on_s3)
    require_local_ledger(_no_origin, local)
    for view in (lambda: DirView(on_s3), _no_origin):
        with pytest.raises(ToolFailure, match="手元でない"):
            require_local_ledger(view, on_s3)
