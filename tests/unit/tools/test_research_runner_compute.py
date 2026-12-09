"""カードごとの実行の場所の設定と固定（D37 §5.7、仮置き 34・62、実装 PR 6）の試験。"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from odyssey_fx.evaluation.adapters import s3_trial_ledger
from tools.ops.hypothesis_cards.repo import DirView, ToolFailure
from tools.ops.research_runner.cli import cloud_ports, ledger_source, origin_settings
from tools.ops.research_runner.cloud import S3LedgerSource
from tools.ops.research_runner.compute import (
    COMPUTE_PATH,
    MAC_ONLY,
    PlaceStore,
    compute_from_view,
    load_compute,
    parse_compute,
)
from tools.ops.research_runner.runner import Paths

REPO = Path(__file__).resolve().parents[3]
SHIPPED: dict[str, Any] = yaml.safe_load((REPO / COMPUTE_PATH).read_text(encoding="utf-8"))


def test_the_shipped_file_keeps_the_mac_and_the_human_numbers() -> None:
    """この PR は `place: mac` で入れる。台数 3・審査 1・月 50 ドルは人間の決定（決定 11・12）。"""
    settings = load_compute(REPO / COMPUTE_PATH)
    assert settings.place == "mac"
    assert settings.research_bucket is None
    assert settings.aws is not None
    assert settings.aws.max_machines == 3
    assert settings.aws.max_reviews == 1
    assert settings.aws.monthly_budget_usd == 50
    assert settings.aws.profile == "odyssey-runner"
    assert settings.aws.launch_template == "odyssey-compute"


def _with(**changes: Any) -> dict[str, Any]:
    data = copy.deepcopy(SHIPPED)
    for key, value in changes.items():
        if key in data["aws"]:
            data["aws"][key] = value
        else:
            data[key] = value
    return data


def test_aws_needs_a_research_bucket_and_a_work_copy_root() -> None:
    with pytest.raises(ToolFailure, match="research_bucket"):
        parse_compute(_with(place="aws"))
    with pytest.raises(ToolFailure, match="workcopy_root"):
        parse_compute(_with(place="aws", research_bucket="odyssey-research", workcopy_root=""))
    settings = parse_compute(_with(place="aws", research_bucket="odyssey-research"))
    assert settings.place == "aws" and settings.research_bucket == "odyssey-research"
    assert settings.aws is not None and settings.aws.workcopy_root is not None
    assert "~" not in str(settings.aws.workcopy_root)


@pytest.mark.parametrize(
    "changes",
    [
        {"place": "cloud"},
        {"schema_version": 2},
        {"unknown": 1},
        {"max_machines": 0},
        {"max_machines": True},
        {"monthly_budget_usd": -1},
        {"research_bucket": "Bad_Bucket"},
        {"profile": "has space"},
    ],
)
def test_a_broken_setting_is_a_tool_failure(changes: dict[str, Any]) -> None:
    with pytest.raises(ToolFailure):
        parse_compute(_with(**changes))


def test_a_missing_file_means_the_mac(tmp_path: Path) -> None:
    assert load_compute(tmp_path / "absent.yaml") is MAC_ONLY
    assert compute_from_view(DirView(tmp_path)) is MAC_ONLY
    (tmp_path / COMPUTE_PATH).parent.mkdir(parents=True)
    (tmp_path / COMPUTE_PATH).write_text("place: [", encoding="utf-8")
    with pytest.raises(ToolFailure):
        compute_from_view(DirView(tmp_path))


def test_the_place_is_fixed_once_and_unknown_cards_are_on_the_mac(tmp_path: Path) -> None:
    places = PlaceStore(tmp_path)
    assert places.place_of("h-old") == "mac"  # この PR の前に取り出したカード（仮置き 54）
    places.fix("h-new", "aws", "2026-12-06T00:00:00Z")
    places.fix("h-new", "mac", "2026-12-07T00:00:00Z")  # 2 回目は変えない
    assert places.place_of("h-new") == "aws"
    with pytest.raises(ValueError):
        places.fix("h-x", "gcp", "2026-12-06T00:00:00Z")
    (tmp_path / "places" / "h-bad.json").write_text("{", encoding="utf-8")
    with pytest.raises(ToolFailure):
        places.place_of("h-bad")


def test_the_cloud_ports_are_built_only_with_a_research_bucket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """研究の置き場の名前が空なら口を作らない（いまの動き）。作っても AWS は呼ばない。"""
    paths = Paths(repo=tmp_path, exec_worktree=tmp_path / "exec", snapshots=tmp_path / "s")
    assert cloud_ports(parse_compute(SHIPPED), paths) == (None, None)
    stores, cloud = cloud_ports(
        parse_compute(_with(place="aws", research_bucket="odyssey-research")), paths
    )
    assert stores is not None and stores.remote is not None and cloud is not None
    PlaceStore(paths.cloud_dir).fix("h-a", "aws", "2026-12-06T00:00:00Z")
    assert stores.is_remote("h-a") and not stores.is_remote("h-b")
    # 台帳の宣言は S3（D37 §5.4.5 の手順 4）。読む口を作るだけでは AWS の client を作らない
    # （client を作る関数を「呼ばれたら失敗する偽物」に差し替えて確かめる）。
    made: list[str | None] = []

    def no_aws_client(*, profile: str | None) -> object:
        made.append(profile)
        raise AssertionError("台帳を読む口を作るだけで AWS の client を作った")

    monkeypatch.setattr(s3_trial_ledger, "s3_client", no_aws_client)
    source = ledger_source(REPO)
    assert isinstance(source, S3LedgerSource)
    assert source.bucket == "odyssey-ledger-bucket" and made == []
    # 最初に使うときに、宣言のプロファイルで作る。
    with pytest.raises(AssertionError):
        source.client_factory()
    assert made == ["odyssey-runner"]


def test_the_settings_follow_origin_main_not_the_exec_worktree(tmp_path: Path) -> None:
    """設定の PR を merge しただけで切り替わる（実行用の作業木が古くても。Codex 7 巡目）。"""
    origin = tmp_path / "origin"
    (origin / COMPUTE_PATH).parent.mkdir(parents=True)
    (origin / COMPUTE_PATH).write_text(
        yaml.safe_dump(_with(place="aws", research_bucket="odyssey-research")), encoding="utf-8"
    )
    ledger = origin / "configs" / "ledger" / "trial_ledger_store.yaml"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(
        "schema_version: 1\nstore: s3\ns3:\n  bucket: odyssey-ledger\n  profile: odyssey-runner\n",
        encoding="utf-8",
    )
    stale = tmp_path / "exec"  # 実行用の作業木（設定の PR の前のまま。ファイルが無い）
    settings, source = origin_settings(lambda: DirView(origin), stale)
    assert settings.place == "aws" and settings.research_bucket == "odyssey-research"
    assert source is not None

    def broken() -> DirView:
        raise ToolFailure("origin/main を読めない")

    settings, source = origin_settings(broken, REPO)
    # 読めなければ実行用の作業木から（実の宣言は S3。D37 §5.4.5 の手順 4）
    assert settings.place == "mac"
    assert isinstance(source, S3LedgerSource) and source.bucket == "odyssey-ledger-bucket"
