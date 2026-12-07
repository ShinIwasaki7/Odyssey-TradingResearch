"""版のディレクトリの反映（D37 §5.3.3、仮置き 52）。偽物の置き場で試す（AWS を呼ばない）。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tests.fixtures.cloud_compute import FakeObjectStore
from tools.cloud.compute_agent.reflect import (
    Baseline,
    ReflectOp,
    plan_ops,
    reflect_version_dir,
)

PREFIX = "runs/experiments/exp_a/v1/"
PLAN = "jobs/j/reflect_plan.json"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _setup(tmp_path: Path) -> tuple[FakeObjectStore, Path, dict[str, Baseline]]:
    """正本に 3 つの物、作業用の写しにその写し（控えつき）。"""
    store = FakeObjectStore()
    local = tmp_path / "vd"
    baseline: dict[str, Baseline] = {}
    for name, data in {
        "launch.json": b"{}",
        "search/ledger_execution.json": b"old-binding",
        "notes/old.txt": b"old",
    }.items():
        store.seed(PREFIX + name, data)
        (local / name).parent.mkdir(parents=True, exist_ok=True)
        (local / name).write_bytes(data)
        baseline[name] = Baseline(sha256=_sha(data), etag=store.objects[PREFIX + name].etag)
    return store, local, baseline


def _change_local(local: Path) -> None:
    (local / "notes" / "old.txt").unlink()
    (local / "search" / "ledger_execution.json").write_bytes(b"new-binding")
    (local / "experiment_outcome.json").write_bytes(b"outcome")
    (local / "report.md").write_bytes(b"report")
    (local / "console.log").write_bytes(b"secret console")


def test_plan_orders_ordinary_then_deletes_then_completion_records() -> None:
    baseline = {"a.txt": Baseline("1", "e"), "gone.txt": Baseline("2", "e")}
    local = {
        "a.txt": "1",
        "exit_code.txt": "3",
        "experiment_outcome.json": "4",
        "search/ledger_execution.json": "5",
        "z.txt": "6",
    }
    assert plan_ops(local, baseline) == [
        ReflectOp("put", "z.txt", "6"),
        ReflectOp("delete", "gone.txt"),
        ReflectOp("put", "search/ledger_execution.json", "5"),
        ReflectOp("put", "experiment_outcome.json", "4"),
        ReflectOp("put", "exit_code.txt", "3"),
    ]


def test_reflects_changes_writes_plan_first_and_skips_console_log(tmp_path: Path) -> None:
    store, local, baseline = _setup(tmp_path)
    _change_local(local)
    outcome = reflect_version_dir(
        store, local_dir=local, remote_prefix=PREFIX, baseline=baseline, plan_key=PLAN
    )
    assert outcome.conflict is None
    assert outcome.objects == 3
    assert store.written() == [
        PLAN,
        PREFIX + "report.md",
        PREFIX + "notes/old.txt",
        PREFIX + "search/ledger_execution.json",
        PREFIX + "experiment_outcome.json",
    ]
    assert PREFIX + "console.log" not in store.objects
    assert PREFIX + "notes/old.txt" not in store.objects
    assert store.text(PREFIX + "search/ledger_execution.json") == "new-binding"
    plan = json.loads(store.text(PLAN))
    assert plan["remote_prefix"] == PREFIX
    assert [op["name"] for op in plan["ops"]][-1] == "experiment_outcome.json"


def test_no_changes_writes_nothing(tmp_path: Path) -> None:
    store, local, baseline = _setup(tmp_path)
    outcome = reflect_version_dir(
        store, local_dir=local, remote_prefix=PREFIX, baseline=baseline, plan_key=PLAN
    )
    assert outcome.conflict is None and outcome.objects == 0
    assert store.written() == []


def test_someone_else_changed_the_canonical_copy_is_a_conflict(tmp_path: Path) -> None:
    store, local, baseline = _setup(tmp_path)
    _change_local(local)
    store.seed(PREFIX + "launch.json", b'{"other": 1}')  # ほかの書き手
    before = {key: obj.data for key, obj in store.objects.items() if key.startswith(PREFIX)}
    outcome = reflect_version_dir(
        store, local_dir=local, remote_prefix=PREFIX, baseline=baseline, plan_key=PLAN
    )
    assert outcome.conflict is not None and "launch.json" in outcome.conflict
    assert "VERSION_DIR_CONFLICT" in outcome.conflict
    after = {key: obj.data for key, obj in store.objects.items() if key.startswith(PREFIX)}
    assert after == before


@pytest.mark.parametrize("extra", ["new.txt", "search/ledger_execution.json"])
def test_unexpected_object_is_a_conflict(tmp_path: Path, extra: str) -> None:
    store, local, baseline = _setup(tmp_path)
    store.seed(PREFIX + extra, b"by someone else")
    outcome = reflect_version_dir(
        store, local_dir=local, remote_prefix=PREFIX, baseline=baseline, plan_key=PLAN
    )
    assert outcome.conflict is not None


def test_retry_after_partial_reflection_finishes(tmp_path: Path) -> None:
    store, local, baseline = _setup(tmp_path)
    _change_local(local)
    store.fail["delete"] = 1  # 2 つ目の操作（消す）で通信が途切れる
    with pytest.raises(Exception, match="偽物の失敗"):
        reflect_version_dir(
            store, local_dir=local, remote_prefix=PREFIX, baseline=baseline, plan_key=PLAN
        )
    assert store.text(PREFIX + "report.md") == "report"  # 途中まで反映された
    outcome = reflect_version_dir(
        store, local_dir=local, remote_prefix=PREFIX, baseline=baseline, plan_key=PLAN
    )
    assert outcome.conflict is None
    assert PREFIX + "notes/old.txt" not in store.objects
    assert store.text(PREFIX + "experiment_outcome.json") == "outcome"


def test_symlink_in_working_copy_is_refused(tmp_path: Path) -> None:
    store, local, baseline = _setup(tmp_path)
    (local / "link").symlink_to(local / "launch.json")
    outcome = reflect_version_dir(
        store, local_dir=local, remote_prefix=PREFIX, baseline=baseline, plan_key=PLAN
    )
    # 正本との食い違い（VERSION_DIR_CONFLICT）ではなく、上げきれない物として返す（P2 の直し）
    assert outcome.conflict is None
    assert outcome.unsupported is not None and "リンク" in outcome.unsupported
    assert "VERSION_DIR_CONFLICT" not in outcome.unsupported
    assert store.written() == []


def test_new_version_dir_from_launch_json_only(tmp_path: Path) -> None:
    """新しい版: 正本は launch.json だけ。計算機が足した物を反映する。"""
    store = FakeObjectStore()
    store.seed(PREFIX + "launch.json", b"{}")
    baseline = {"launch.json": Baseline(_sha(b"{}"), store.objects[PREFIX + "launch.json"].etag)}
    local = tmp_path / "vd"
    local.mkdir()
    (local / "launch.json").write_bytes(b"{}")
    (local / "exit_code.txt").write_bytes(b"0\n")
    (local / "time.log").write_bytes(b"1 maximum resident set size\n")
    outcome = reflect_version_dir(
        store, local_dir=local, remote_prefix=PREFIX, baseline=baseline, plan_key=PLAN
    )
    assert outcome.conflict is None
    assert store.written()[-1] == PREFIX + "exit_code.txt"
