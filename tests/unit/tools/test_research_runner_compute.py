"""カードごとの実行の場所の設定と固定（D37 §5.7、仮置き 34・62、実装 PR 6）のテスト。"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from odyssey_fx.app.config.trial_ledger_store import TRIAL_LEDGER_STORE_PATH
from odyssey_fx.evaluation.adapters import s3_trial_ledger
from tests.fixtures.compute_setting import AWS_COMPUTE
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
#: AWS を使う形の設定（D40 の実装 PR 5 の形）。
AWS_SETTING: dict[str, Any] = yaml.safe_load(AWS_COMPUTE)
#: 台帳の保存先を S3 とする人工の宣言（実の宣言は手元のファイル。D71 §3.2）。
S3_LEDGER = (
    "schema_version: 1\nstore: s3\ns3:\n  bucket: odyssey-ledger\n  profile: odyssey-runner\n"
)
#: S3 のバケットの名前の形（3〜63 字の小文字・数字・`-`。`compute.py` の検査と同じ形）。
BUCKET_NAME = re.compile(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")
#: AWS を使う形の設定の、研究の保存先の名前と、作業用の写しのルートディレクトリを展開した道。
AWS_BUCKET = "odyssey-research-bucket"
AWS_WORKCOPY_ROOT = Path.home() / ".cache" / "odyssey-research-store"


def _without_new_items(data: dict[str, Any]) -> dict[str, Any]:
    """D40 で足した 2 つの項目（振り分けの決まり `auto`・写しの項目 `aws.mirror_mac_results`）
    をキーごと消した写し（D40 §8.2「新しい項目は無くてもよい形」）。"""
    data = copy.deepcopy(data)
    data.pop("auto", None)
    data["aws"].pop("mirror_mac_results", None)
    return data


def _mac() -> dict[str, Any]:
    """AWS を使う形の設定を、AWS に切り替える前の形（`place: mac`・研究の保存先なし・
    D40 の新しい項目なし）に置き換えた設定。"""
    data = _without_new_items(AWS_SETTING)
    data["place"] = "mac"
    data["aws"]["research_bucket"] = ""
    return data


#: テストの中の Mac の設定（下のテストの土台。リポジトリの設定に依らない）。
MAC: dict[str, Any] = _mac()


def test_the_shipped_file_is_the_mac_without_any_aws_item(tmp_path: Path) -> None:
    """リポジトリの設定は `place: mac` だけで、項目 `aws`・`auto` を持たない（D71 第3.1節の 1）。
    研究の保存先と AWS の口は組み立てられない。"""
    data = yaml.safe_load((REPO / COMPUTE_PATH).read_text(encoding="utf-8"))
    assert data == {"schema_version": 1, "place": "mac"}
    settings = load_compute(REPO / COMPUTE_PATH)
    assert settings == MAC_ONLY
    assert settings.research_bucket is None and settings.mirror_mac_results is False
    paths = Paths(repo=tmp_path, exec_worktree=tmp_path / "exec", snapshots=tmp_path / "s")
    assert cloud_ports(settings, paths) == (None, None)


def test_the_aws_setting_reads_the_human_numbers() -> None:
    """AWS を使う形の設定の読み方: `place: auto`・振り分けの決まり `aws_first`・Mac の結果の写しが
    真（D40 §8.2 の実装 PR 5。§3.2・§8.7 の PR1-1・§4）。作業用の写しの場所は `~` を展開した道。
    台数 3・審査 1・月 50 ドルは人間の決定（決定 11・12）、単価は D37 §9（仮置き 29）。"""
    settings = parse_compute(AWS_SETTING)
    assert settings.place == "auto"
    assert settings.rule == "aws_first"
    assert settings.mirror_mac_results is True
    assert settings.research_bucket == AWS_BUCKET
    assert BUCKET_NAME.fullmatch(settings.research_bucket)
    assert settings.aws is not None
    assert settings.aws.workcopy_root == AWS_WORKCOPY_ROOT
    assert settings.aws.max_machines == 3
    assert settings.aws.max_reviews == 1
    assert settings.aws.monthly_budget_usd == 50
    assert settings.aws.profile == "odyssey-runner"
    assert settings.aws.launch_template == "odyssey-compute"
    prices = settings.aws.prices
    assert prices.instance_hour == 0.2604
    assert prices.disk_gb_month == 0.096
    assert prices.public_ip_hour == 0.005
    assert prices.storage_month == 5


def _with(**changes: Any) -> dict[str, Any]:
    data = copy.deepcopy(MAC)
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
    assert settings.aws is not None
    assert settings.aws.workcopy_root == AWS_WORKCOPY_ROOT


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


def test_the_exec_worktree_setting_is_read_when_origin_main_is_not(tmp_path: Path) -> None:
    """`origin/main` を読めなければ、実行用の worktree の設定のファイルを読む。ファイルが無いときの
    値（`MAC_ONLY`）ともリポジトリの値とも違う設定を置いて、読んだことを見分ける。"""
    worktree = tmp_path / "exec"
    (worktree / COMPUTE_PATH).parent.mkdir(parents=True)
    (worktree / COMPUTE_PATH).write_text(
        yaml.safe_dump(_with(place="aws", research_bucket="odyssey-exec-worktree")),
        encoding="utf-8",
    )

    def broken() -> DirView:
        raise ToolFailure("origin/main を読めない")

    settings, _ = origin_settings(broken, worktree)
    assert settings != MAC_ONLY
    assert (settings.place, settings.research_bucket) == ("aws", "odyssey-exec-worktree")
    settings, _ = origin_settings(broken, tmp_path / "absent")
    assert settings == MAC_ONLY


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
    """研究の保存先の名前が空なら口を作らない（いまの動き）。作っても AWS は呼ばない。"""
    paths = Paths(repo=tmp_path, exec_worktree=tmp_path / "exec", snapshots=tmp_path / "s")
    assert cloud_ports(parse_compute(MAC), paths) == (None, None)
    stores, cloud = cloud_ports(
        parse_compute(_with(place="aws", research_bucket="odyssey-research")), paths
    )
    assert stores is not None and stores.remote is not None and cloud is not None
    PlaceStore(paths.cloud_dir).fix("h-a", "aws", "2026-12-06T00:00:00Z")
    assert stores.is_remote("h-a") and not stores.is_remote("h-b")
    # 実の台帳の宣言は手元のファイル（D71 §3.2）なので、S3 の正本を読む口は無い。宣言が S3 の
    # ときも、読む口を作るだけでは AWS の client を作らない（client を作る関数を「呼ばれたら
    # 失敗する偽物」に差し替えて確かめる）。
    made: list[str | None] = []

    def no_aws_client(*, profile: str | None) -> object:
        made.append(profile)
        raise AssertionError("台帳を読む口を作るだけで AWS の client を作った")

    monkeypatch.setattr(s3_trial_ledger, "s3_client", no_aws_client)
    assert ledger_source(REPO) is None and made == []
    declared = tmp_path / TRIAL_LEDGER_STORE_PATH
    declared.parent.mkdir(parents=True)
    declared.write_text(S3_LEDGER, encoding="utf-8")
    source = ledger_source(tmp_path)
    assert isinstance(source, S3LedgerSource)
    assert source.bucket == "odyssey-ledger" and made == []
    # 最初に使うときに、宣言のプロファイルで作る。
    with pytest.raises(AssertionError):
        source.client_factory()
    assert made == ["odyssey-runner"]


def test_the_settings_follow_origin_main_not_the_exec_worktree(tmp_path: Path) -> None:
    """設定の PR を merge しただけで切り替わる（実行用の worktree が古くても。Codex 7 巡目）。"""
    origin = tmp_path / "origin"
    (origin / COMPUTE_PATH).parent.mkdir(parents=True)
    (origin / COMPUTE_PATH).write_text(
        yaml.safe_dump(_with(place="aws", research_bucket="odyssey-research")), encoding="utf-8"
    )
    ledger = origin / TRIAL_LEDGER_STORE_PATH
    ledger.parent.mkdir(parents=True)
    ledger.write_text(S3_LEDGER, encoding="utf-8")
    stale = tmp_path / "exec"  # 実行用の worktree（設定の PR の前のまま。ファイルが無い）
    settings, source = origin_settings(lambda: DirView(origin), stale)
    assert settings.place == "aws" and settings.research_bucket == "odyssey-research"
    assert source is not None

    def broken() -> DirView:
        raise ToolFailure("origin/main を読めない")

    settings, source = origin_settings(broken, REPO)
    # 読めなければ実行用の worktree（ここではリポジトリ）から（実の宣言は手元。D71 §3.2）
    assert settings == load_compute(REPO / COMPUTE_PATH)
    assert source is None
    # 実行用の worktree の宣言が S3 なら、その S3（ファイルを読んでいることを確かめる）。
    worktree = tmp_path / "exec-s3"
    (worktree / TRIAL_LEDGER_STORE_PATH).parent.mkdir(parents=True)
    (worktree / TRIAL_LEDGER_STORE_PATH).write_text(S3_LEDGER, encoding="utf-8")
    _, source = origin_settings(broken, worktree)
    assert isinstance(source, S3LedgerSource) and source.bucket == "odyssey-ledger"


# --- place: auto（D40 §3.2、D40 の仮置き 3。実装 PR 1） -------------------------------------


def _auto(**changes: Any) -> dict[str, Any]:
    """`place: auto` の設定（研究の保存先あり・決まり `aws_first`）。"""
    base: dict[str, Any] = {
        "place": "auto",
        "research_bucket": "odyssey-research",
        "auto": {"rule": "aws_first"},
    }
    return _with(**{**base, **changes})


def test_the_current_shape_without_new_items_reads_as_before() -> None:
    """項目 `auto` の無い、いまの形の設定は、いまと同じに読む（D40 §8.2「新しい項目は無くても
    よい形」）。D40 の実装 PR 5 の前の形（`place: aws`・新しい項目なし）・AWS に切り替える前の形
    （`place: mac`）のどちらも。"""
    before = _without_new_items(AWS_SETTING)
    before["place"] = "aws"
    assert "auto" not in before and "mirror_mac_results" not in before["aws"]
    current = parse_compute(before)
    assert current.place == "aws" and current.rule is None
    assert current.mirror_mac_results is False
    assert current.research_bucket == AWS_BUCKET
    mac = parse_compute(MAC)
    assert mac.place == "mac" and mac.rule is None and mac.research_bucket is None


def test_auto_reads_the_rule_and_needs_a_research_bucket() -> None:
    settings = parse_compute(_auto())
    assert settings.place == "auto" and settings.rule == "aws_first"
    assert settings.research_bucket == "odyssey-research"
    with pytest.raises(ToolFailure, match="auto.rule"):
        parse_compute(_with(place="auto", research_bucket="odyssey-research"))
    with pytest.raises(ToolFailure, match="research_bucket"):
        parse_compute(_with(place="auto", auto={"rule": "aws_first"}))
    no_aws = _auto()
    no_aws["aws"] = None
    with pytest.raises(ToolFailure, match="research_bucket"):
        parse_compute(no_aws)


@pytest.mark.parametrize(
    "auto",
    [
        {"rule": "spare_first"},
        {"rule": None},
        {},
        {"rule": "aws_first", "extra": 1},
        "aws_first",
        ["aws_first"],
    ],
)
def test_a_broken_auto_item_under_auto_is_a_tool_failure_and_never_the_mac(auto: object) -> None:
    """`place: auto` で項目 `auto` の形が違えばツールの失敗（D37 §5.8.1 の 1。
    `mac` に倒さない）。"""
    with pytest.raises(ToolFailure, match="auto"):
        parse_compute(_with(place="auto", research_bucket="odyssey-research", auto=auto))


@pytest.mark.parametrize(
    "auto",
    [{"rule": "aws_first"}, {"rule": "spare_first"}, {}, "aws_first", ["aws_first"]],
)
def test_the_auto_item_is_not_read_while_the_place_is_fixed(auto: object) -> None:
    """項目 `auto` を読むのは `place: auto` のときだけ（D40 §3.2、仮置き 3）。`mac`・`aws` では
    項目があっても（壊れていても）読まず、項目の無いときといまと同じに読む（機能を切るだけの
    戻し方で残せる。D40 §8.2 の「戻し方」の 1）。"""
    for place in ("mac", "aws"):
        without = _with(place=place, research_bucket="odyssey-research")
        settings = parse_compute(_with(place=place, research_bucket="odyssey-research", auto=auto))
        assert settings == parse_compute(without)
        assert settings.place == place and settings.rule is None


def test_auto_is_never_a_fixed_place_of_a_card(tmp_path: Path) -> None:
    """カードの場所の記録に書けるのは `mac`・`aws` だけ（`auto` は取り出しのときにどちらかに
    決める）。"""
    with pytest.raises(ValueError):
        PlaceStore(tmp_path).fix("h-auto", "auto", "2026-12-12T00:00:00Z")
    (tmp_path / "places").mkdir()
    (tmp_path / "places" / "h-auto.json").write_text(
        '{"card_id": "h-auto", "place": "auto", "fixed_at": "2026-12-12T00:00:00Z"}',
        encoding="utf-8",
    )
    with pytest.raises(ToolFailure):
        PlaceStore(tmp_path).place_of("h-auto")


def test_the_auto_setting_from_origin_main_builds_the_cloud_ports(tmp_path: Path) -> None:
    """`place: auto` は研究の保存先の名前が必須なので、口の組み立ては `aws` と同じ
    （作るだけで AWS は呼ばない）。"""
    origin = tmp_path / "origin"
    (origin / COMPUTE_PATH).parent.mkdir(parents=True)
    (origin / COMPUTE_PATH).write_text(yaml.safe_dump(_auto()), encoding="utf-8")
    settings, _ = origin_settings(lambda: DirView(origin), tmp_path / "exec")
    assert settings.place == "auto" and settings.rule == "aws_first"
    paths = Paths(repo=tmp_path, exec_worktree=tmp_path / "exec", snapshots=tmp_path / "s")
    stores, cloud = cloud_ports(settings, paths)
    assert stores is not None and stores.remote is not None and cloud is not None
