"""幅の表の後継の版の承認のテスト（D50 の実装 PR 7）。材料はすべて人工。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from odyssey_fx.app import spread_approval
from odyssey_fx.app.cli.main import main
from odyssey_fx.app.spread_approval import SpreadApprovalRefused, approve_sealed_spread
from odyssey_fx.app.spread_sealed import SPREAD_SEALED_TOOL, accept_sealed_spread
from odyssey_fx.marketdata.adapters.spread_table_store import load_spread_table
from odyssey_fx.marketdata.domain.quality_access import ToolRef
from odyssey_fx.marketdata.domain.spread_table import SpreadTable, SpreadTableRef
from tests.fixtures.spread_sealed import SYMBOLS, SpreadRepo, build_repo
from tests.fixtures.swap_sealed import fixed_ids, fixed_now

SERIES = "sealed/USDJPY/FORWARD_HOLDOUT/20240114T2200Z.csv"


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> tuple[SpreadRepo, str]:
    repo = build_repo(tmp_path_factory.mktemp("spread_approval") / "repo", weeks=3)
    result = accept_sealed_spread(
        repo_root=repo.root,
        material_root=repo.root,
        successor_root=repo.place,
        base=repo.base,
        now=fixed_now,
        new_id=fixed_ids(),
        code_root=repo.root,
    )
    return repo, result.version_id


@pytest.fixture
def successor(template: tuple[SpreadRepo, str], tmp_path: Path) -> tuple[SpreadRepo, str]:
    repo, version = template
    copy = SpreadRepo(root=tmp_path / "repo", base=repo.base)
    shutil.copytree(repo.tables, copy.tables)
    shutil.copytree(repo.place, copy.place)
    return copy, version


def test_a_complete_successor_is_approved_and_can_be_read(
    successor: tuple[SpreadRepo, str], capsys: pytest.CaptureFixture[str]
) -> None:
    repo, version = successor
    before = repo.manifest(version)
    argv = ["spread", "approve-sealed", "--id", version, "--by", "人工の承認者"]
    code = main([*argv, "--comment", "試験", "--successor-root", str(repo.place)])
    assert code == 0, capsys.readouterr()
    after = repo.manifest(version)
    approval = after.pop("approval")
    assert (approval["by"], approval["comment"]) == ("人工の承認者", "試験")
    assert approval["at_utc"].endswith("Z")
    assert before.pop("approval") is None
    assert after == before  # 承認の欄のほかは変わらない（識別子も同じ）
    ref = SpreadTableRef(version_id=version, research_part_digest=after["research_part_digest"])
    assert isinstance(load_spread_table(repo.place, ref), SpreadTable)
    assert not list((repo.place / version).glob(".manifest-*"))


@pytest.mark.parametrize(
    "case",
    [
        "changed",
        "missing",
        "extra",
        "link",
        "folder",
        "folder_link",
        "table",
        "correction",
        "verdict",
    ],
)
def test_a_successor_that_differs_from_its_record_is_not_approved(
    successor: tuple[SpreadRepo, str], capsys: pytest.CaptureFixture[str], case: str
) -> None:
    repo, version = successor
    directory = repo.place / version
    path = directory / SERIES
    if case == "changed":
        path.write_bytes(path.read_bytes() + b"\n")
    elif case == "missing":
        path.unlink()
    elif case == "extra":
        path.with_name("extra.csv").write_bytes(b"")
    elif case == "link":
        kept = path.rename(repo.root / "elsewhere.csv")
        path.symlink_to(kept)
    elif case == "folder":
        shutil.rmtree(directory / "sealed")
    elif case == "folder_link":
        kept = (directory / "sealed").rename(repo.root / "elsewhere")
        (directory / "sealed").symlink_to(kept, target_is_directory=True)
    elif case in ("table", "correction"):
        target = directory / f"{case}.{'csv' if case == 'table' else 'json'}"
        target.write_bytes(target.read_bytes() + b"\n")
    else:
        payload = repo.manifest(version)
        row = payload["identity"]["sealed_part"]["sufficiency"][0]
        row[3] = "PASS" if row[3] == "FAIL" else "FAIL"
        (directory / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    before = (directory / "manifest.json").read_bytes()
    code = main(
        ["spread", "approve-sealed", "--id", version, "--by", "試験"]
        + ["--successor-root", str(repo.place)]
    )
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert code == 1 and "承認しない" in text
    assert (directory / "manifest.json").read_bytes() == before
    # 合わない場所（通貨・週）を名指ししない（ADR-0037 第9項）。
    assert not [symbol for symbol in SYMBOLS if symbol in text]
    assert "2024" not in text.replace(version, "")


@pytest.mark.parametrize("step", ["write", "replace"])
def test_a_failed_write_keeps_the_original_manifest(
    successor: tuple[SpreadRepo, str], monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    repo, version = successor
    path = repo.place / version / "manifest.json"
    before = path.read_bytes()

    def partial(self: Path, data: bytes) -> int:
        with self.open("wb") as file:
            file.write(data[: len(data) // 2])
        raise OSError(28, "No space left on device")

    def fail(*_args: object) -> None:
        raise OSError(5, "Input/output error")

    if step == "write":
        monkeypatch.setattr(Path, "write_bytes", partial)
    else:
        monkeypatch.setattr("os.replace", fail)
    with pytest.raises(OSError):
        approve_sealed_spread(successor_root=repo.place, version=version, by="試験", now=fixed_now)
    monkeypatch.undo()
    assert path.read_bytes() == before
    assert not list(path.parent.glob(".manifest-*"))


def test_the_approval_is_written_once(successor: tuple[SpreadRepo, str]) -> None:
    repo, version = successor
    approve_sealed_spread(successor_root=repo.place, version=version, by="一人目", now=fixed_now)
    with pytest.raises(SpreadApprovalRefused, match="already approved"):
        approve_sealed_spread(
            successor_root=repo.place, version=version, by="二人目", now=fixed_now
        )
    assert repo.manifest(version)["approval"]["by"] == "一人目"


def test_a_successor_of_another_tool_version_is_not_approved(
    successor: tuple[SpreadRepo, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ツールの版を上げた後に、前の版で作った未承認の後継の版が残っている場面。"""
    repo, version = successor
    before = (repo.place / version / "manifest.json").read_bytes()
    raised = ToolRef(name=SPREAD_SEALED_TOOL.name, version="2")
    monkeypatch.setattr(spread_approval, "SPREAD_SEALED_TOOL", raised)
    with pytest.raises(SpreadApprovalRefused, match="another version of the ingestion tool"):
        approve_sealed_spread(successor_root=repo.place, version=version, by="試験", now=fixed_now)
    assert (repo.place / version / "manifest.json").read_bytes() == before


def test_only_a_successor_with_a_named_approver_is_accepted(
    successor: tuple[SpreadRepo, str],
) -> None:
    repo, version = successor
    with pytest.raises(SpreadApprovalRefused, match="--by"):
        approve_sealed_spread(successor_root=repo.place, version=version, by=" ")
    # 研究期間だけの元の表の版を、仮の保存先に置いた場面。
    shutil.copytree(repo.tables / repo.base, repo.place / repo.base)
    with pytest.raises(SpreadApprovalRefused, match="not a successor"):
        approve_sealed_spread(successor_root=repo.place, version=repo.base, by="試験")
    for unknown in ("0" * 64, "not-a-version"):
        with pytest.raises(SpreadApprovalRefused):
            approve_sealed_spread(successor_root=repo.place, version=unknown, by="試験")
    assert repo.manifest(version)["approval"] is None


def test_a_place_inside_a_git_work_tree_is_not_approved(successor: tuple[SpreadRepo, str]) -> None:
    """正式の保存先（版管理のフォルダの中）の版には、承認の欄を書かない。"""
    repo, version = successor
    (repo.root / ".git").mkdir()
    shutil.copytree(repo.place / version, repo.tables / version)
    with pytest.raises(SpreadApprovalRefused, match="版管理のフォルダの中"):
        approve_sealed_spread(successor_root=repo.tables, version=version, by="試験")
    manifest = json.loads((repo.tables / version / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["approval"] is None


def test_the_approval_command_needs_the_place(successor: tuple[SpreadRepo, str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["spread", "approve-sealed", "--id", successor[1], "--by", "試験"])
    assert caught.value.code == 2
