"""移すツールの入口。下見は AWS を呼ばないこと、`--go` と前提の印、手元を消さないこと。"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.cloud_migration import (
    SNAPSHOT_ID,
    FakeS3,
    artificial_tree,
    write_file,
    write_final_execution,
)
from tools.cloud.migration.classify import local_facts
from tools.cloud.migration.cli import main
from tools.cloud.migration.inventory import load_inventory


def _no_aws(_profile: str) -> Any:
    raise AssertionError("下見で S3 の client を作った")


def _no_git(_root: Path) -> frozenset[str]:
    return frozenset()


def _run(argv: list[str], **kwargs: Any) -> tuple[int, str]:
    out = io.StringIO()
    kwargs.setdefault("client_factory", _no_aws)
    kwargs.setdefault("tracked_reader", _no_git)
    code = main(argv, out=out, **kwargs)
    return code, out.getvalue()


def _local(root: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    artificial_tree(root)
    return root


def _plan(repo: Path, tmp_path: Path) -> Path:
    inventory = tmp_path / "work" / "inventory.json"
    code, text = _run(["plan", "--root", str(repo), "--out", str(inventory), "data", "runs"])
    assert code == 0, text
    return inventory


def test_plan_writes_inventory_without_aws(repo: Path, tmp_path: Path) -> None:
    before = _local(repo)
    inventory_path = _plan(repo, tmp_path)
    inventory = load_inventory(inventory_path, facts=local_facts(repo))
    assert inventory.entries
    assert _local(repo) == before


def test_plan_refuses_output_inside_repo_and_overwrite(repo: Path, tmp_path: Path) -> None:
    code, text = _run(["plan", "--root", str(repo), "--out", str(repo / "inv.json"), "data"])
    assert code == 2
    assert "リポジトリの外" in text
    inventory = _plan(repo, tmp_path)
    code, _text = _run(["plan", "--root", str(repo), "--out", str(inventory), "data"])
    assert code == 2


def test_plan_marks_git_tracked_files_as_kept(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "inv.json"
    code, _ = _run(
        ["plan", "--root", str(repo), "--out", str(out), "runs"],
        tracked_reader=lambda _root: frozenset({"runs/run-1/trades.parquet"}),
    )
    assert code == 0
    kept = {
        entry.path
        for entry in load_inventory(out, facts=local_facts(repo)).entries
        if entry.keep_on_mac
    }
    assert kept == {"runs/run-1/trades.parquet"}


def test_previews_do_not_call_aws(repo: Path, tmp_path: Path) -> None:
    inventory = _plan(repo, tmp_path)
    for argv in (
        ["speedtest", "--bucket", "b"],
        ["speedtest", "--bucket", "b", "--inventory", str(inventory)],
        ["upload", "--bucket", "b", "--inventory", str(inventory), "--root", str(repo)],
        [
            "upload",
            "--bucket",
            "b",
            "--inventory",
            str(inventory),
            "--root",
            str(repo),
            "--provider-terms-confirmed",
        ],
        [
            "verify",
            "--bucket",
            "b",
            "--inventory",
            str(inventory),
            "--report",
            str(tmp_path / "r.json"),
            "--root",
            str(repo),
        ],
    ):
        code, text = _run(argv)
        assert code == 0, text
        assert "下見" in text


def test_upload_go_needs_the_provider_terms_mark(repo: Path, tmp_path: Path) -> None:
    inventory = _plan(repo, tmp_path)
    code, text = _run(
        ["upload", "--bucket", "b", "--inventory", str(inventory), "--root", str(repo), "--go"]
    )
    assert code == 2
    assert "provider-terms-confirmed" in text


def test_go_end_to_end_with_fake_store(repo: Path, tmp_path: Path) -> None:
    inventory = _plan(repo, tmp_path)
    before = _local(repo)
    fake = FakeS3(bucket="b")
    profiles: list[str] = []

    def factory(profile: str) -> FakeS3:
        profiles.append(profile)
        return fake

    code, text = _run(
        [
            "upload",
            "--bucket",
            "b",
            "--inventory",
            str(inventory),
            "--root",
            str(repo),
            "--go",
            "--provider-terms-confirmed",
        ],
        client_factory=factory,
    )
    assert code == 0, text
    report = tmp_path / "check" / "verify.json"
    code, text = _run(
        [
            "verify",
            "--bucket",
            "b",
            "--inventory",
            str(inventory),
            "--report",
            str(report),
            "--root",
            str(repo),
            "--go",
        ],
        client_factory=factory,
    )
    assert code == 0, text
    assert profiles == ["odyssey-migrator", "odyssey-migrator"]
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["complete"] is True
    deletable = (tmp_path / "check" / "verify_deletable.txt").read_text(encoding="utf-8").split()
    assert deletable == payload["deletable_paths"]
    assert f"data/snapshots/{SNAPSHOT_ID}/manifest.json" not in deletable
    assert any(key.startswith("migration/") and "/verify-" in key for key in fake.objects)
    # ツールは手元を消さない
    assert _local(repo) == before
    # 報告は上書きしない
    code, _ = _run(
        [
            "verify",
            "--bucket",
            "b",
            "--inventory",
            str(inventory),
            "--report",
            str(report),
            "--root",
            str(repo),
        ]
    )
    assert code == 2


def test_upload_reports_conflict_with_exit_1(repo: Path, tmp_path: Path) -> None:
    from tests.fixtures.cloud_migration import StoredObject

    inventory = _plan(repo, tmp_path)
    fake = FakeS3(bucket="b")
    fake.objects["runs/run-1/trades.parquet"] = StoredObject(b"other", {})
    code, text = _run(
        [
            "upload",
            "--bucket",
            "b",
            "--inventory",
            str(inventory),
            "--root",
            str(repo),
            "--go",
            "--provider-terms-confirmed",
        ],
        client_factory=lambda _p: fake,
    )
    assert code == 1
    assert "conflict" in text


def test_store_failure_exits_1_with_resume_hint(repo: Path, tmp_path: Path) -> None:
    from tests.fixtures.cloud_migration import client_error

    inventory = _plan(repo, tmp_path)
    fake = FakeS3(bucket="b")
    fake.fail_on["list_objects_v2"] = client_error("AccessDenied", 403, "ListObjectsV2")
    code, text = _run(
        [
            "upload",
            "--bucket",
            "b",
            "--inventory",
            str(inventory),
            "--root",
            str(repo),
            "--go",
            "--provider-terms-confirmed",
        ],
        client_factory=lambda _p: fake,
    )
    assert code == 1
    assert "続きから" in text


def test_upload_refuses_when_local_files_are_gone(repo: Path, tmp_path: Path) -> None:
    inventory = _plan(repo, tmp_path)
    (repo / "runs" / "run-1" / "trades.parquet").unlink()
    code, text = _run(
        ["upload", "--bucket", "b", "--inventory", str(inventory), "--root", str(repo)]
    )
    assert code == 2
    assert "手元に無い" in text


def test_speedtest_go_reports_rate(tmp_path: Path, repo: Path) -> None:
    inventory = _plan(repo, tmp_path)
    fake = FakeS3(bucket="b")
    code, text = _run(
        ["speedtest", "--bucket", "b", "--megabytes", "1", "--inventory", str(inventory), "--go"],
        client_factory=lambda _p: fake,
    )
    assert code == 0, text
    assert "KiB/秒" in text
    assert "一覧の全部" in text
    assert [key for key in fake.objects if key.endswith("/speedtest.bin")]


def test_bad_inventory_is_an_input_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    code, text = _run(
        [
            "verify",
            "--bucket",
            "b",
            "--inventory",
            str(bad),
            "--report",
            str(tmp_path / "r.json"),
            "--root",
            str(tmp_path),
        ]
    )
    assert code == 2
    assert "誤り" in text


# --- D37 §6.4 の A・7・B・C ---


def test_plan_prints_the_count_of_final_run_details_kept_on_mac(repo: Path, tmp_path: Path) -> None:
    final_run = "f" * 64
    write_file(repo, f"runs/{final_run}/manifest.json", b'{"artificial": "run"}')
    write_file(repo, f"runs/{final_run}/trades.parquet", b"artificial")
    write_final_execution(repo, permit_ids={"standard": final_run})
    out = tmp_path / "inv.json"
    code, text = _run(["plan", "--root", str(repo), "--out", str(out), "runs"])
    assert code == 0, text
    assert "最終検証の計算の詳細として Mac に残した（移さない）: 2 件" in text
    assert final_run not in text  # 数だけを出す


def test_plan_stops_on_unreadable_final_identifiers_and_partial_groups(
    repo: Path, tmp_path: Path
) -> None:
    write_file(repo, "runs/experiments/exp-x/v1/final/1/permit.json", b"{not json")
    code, text = _run(["plan", "--root", str(repo), "--out", str(tmp_path / "a.json"), "runs"])
    assert code == 2
    assert "最終検証" in text
    assert not (tmp_path / "a.json").exists()
    code, text = _run(
        ["plan", "--root", str(repo), "--out", str(tmp_path / "b.json"), "data/snapshots/x"]
    )
    assert code == 2
    code, text = _run(
        ["plan", "--root", str(repo), "--out", str(tmp_path / "c.json"), "runs/run-1/eval"]
    )
    assert code == 2
    assert "まとまりの一部" in text


def test_upload_preview_stops_when_routes_or_groups_changed(repo: Path, tmp_path: Path) -> None:
    inventory = _plan(repo, tmp_path)
    argv = ["upload", "--bucket", "b", "--inventory", str(inventory), "--root", str(repo)]
    write_file(repo, "runs/run-1/late.json", b"late")
    code, text = _run(argv)
    assert code == 2
    assert "一覧と違う" in text
    (repo / "runs" / "run-1" / "late.json").unlink()
    payload = json.loads(inventory.read_text(encoding="utf-8"))
    holdout = f"data/snapshots/{SNAPSHOT_ID}/XXXYYY_1h_bid/LEGACY_HOLDOUT/bars.parquet"
    for row in payload["entries"]:
        if row["path"] == holdout:
            row["area"], row["key"] = "research", holdout
    tampered = tmp_path / "tampered.json"
    tampered.write_text(json.dumps(payload), encoding="utf-8")
    for command in (
        ["upload", "--bucket", "b", "--inventory", str(tampered), "--root", str(repo)],
        [
            "verify",
            "--bucket",
            "b",
            "--inventory",
            str(tampered),
            "--report",
            str(tmp_path / "r.json"),
            "--root",
            str(repo),
        ],
    ):
        code, text = _run(command)
        assert code == 2, command
        assert "振り分けの規則と違う" in text
