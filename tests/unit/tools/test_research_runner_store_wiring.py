"""実行器の読み書きを置き場の口へ（D37 §5.3.4、実装 PR 5）の試験。AWS を呼ばない。

- 包みのファイルの読みと走らせ直しの退避が、手元のパスと S3 の版のディレクトリで同じ意味になる。
- 研究の置き場を置いても、Mac のカードはいまと同じに動く（仮置き 54）。置き場がある間は、Mac の
  カードの束縛の記録の写しを S3 に置き（仮置き 43）、研究の画面の作業用の写しを新しくし（仮置き
  53）、段 4 の台帳の確かめには全部の版の束縛の記録の木を渡す（D37 §5.3.4）。
- 置き場に届かない 1 歩は、写しを変えずに次の 1 歩でやり直す（D37 §5.3.5。6 時間の扱いは PR 6）。
- 版のディレクトリの食い違いはカードを `VERSION_DIR_CONFLICT` で止め、停止に残す（D37 §5.6）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.fixtures.research_runner import CARD_ID, EXPERIMENT, QUEUE, RAW, Rig, _inject, make_rig
from tests.fixtures.research_store import MemoryS3, memory_store, upload_tree
from tools.ops.research_runner.ports import WorkerPoll, WorkerRequest
from tools.ops.research_runner.reasons import REASONS, Action, Scope
from tools.ops.research_runner.reflect import VersionDirConflict
from tools.ops.research_runner.runs import WRAPPER_FILES, move_attempt, read_run
from tools.ops.research_runner.store import (
    LocalStore,
    StoreUnavailable,
    VersionDir,
    VersionStores,
    version_prefix,
)
from tools.ops.research_runner.workcopy import WORKCOPY_MANIFEST

WRAPPER = {
    "launch.json": json.dumps({"run_pid": 41, "launcher_pid": 42}).encode(),
    "started_at_utc.txt": b"2026-12-06T00:00:00Z\n",
    "finished_at_utc.txt": b"2026-12-06T01:00:00Z\n",
    "exit_code.txt": b"0\n",
    "time.log": b"  1  maximum resident set size\n",
}


def _local_version(root: Path) -> Path:
    version = root / version_prefix("e", 1)
    version.mkdir(parents=True)
    for name, data in WRAPPER.items():
        (version / name).write_bytes(data)
    (version / "report.md").write_bytes(b"kept")
    return version


def test_read_run_means_the_same_on_a_path_and_on_s3(tmp_path: Path) -> None:
    local = _local_version(tmp_path / "local")
    client = MemoryS3()
    upload_tree(client, tmp_path / "local")
    remote = VersionDir(memory_store(client), version_prefix("e", 1))
    assert read_run(remote) == read_run(local)
    assert read_run(local).launched and read_run(local).exit_code == 0
    empty = VersionDir(memory_store(MemoryS3()), version_prefix("e", 1))
    assert read_run(empty) == read_run(tmp_path / "absent")


def test_an_unreachable_store_is_not_read_as_no_exit_code(tmp_path: Path) -> None:
    """届かないのを「終了コードが無い」と取り違えない（道具の失敗として上げる。D37 §5.3.5）。"""
    _local_version(tmp_path / "local")
    client = MemoryS3()
    upload_tree(client, tmp_path / "local")
    remote = VersionDir(memory_store(client), version_prefix("e", 1))
    client.fail("get_object", times=2)
    with pytest.raises(StoreUnavailable):
        read_run(remote)


def test_a_local_link_is_read_as_before(tmp_path: Path) -> None:
    """手元のパスはいまと同じ読み方（リンクの先のファイルも読む。仮置き 54）。"""
    version = _local_version(tmp_path / "local")
    target = tmp_path / "exit.txt"
    target.write_bytes(b"3\n")
    (version / "exit_code.txt").unlink()
    (version / "exit_code.txt").symlink_to(target)
    assert read_run(version).exit_code == 3


def test_moving_an_attempt_gives_the_same_layout_on_a_path_and_on_s3(tmp_path: Path) -> None:
    local = _local_version(tmp_path / "local")
    client = MemoryS3()
    upload_tree(client, tmp_path / "local")
    remote = VersionDir(memory_store(client), version_prefix("e", 1))
    plan = tmp_path / "state" / "cloud" / "reflect" / "card--attempt-1.json"
    moved = move_attempt(local, 1)
    assert move_attempt(remote, 1, plan) is None
    local_names = sorted(
        path.relative_to(local).as_posix() for path in local.rglob("*") if path.is_file()
    )
    assert [info.key for info in remote.list()] == local_names
    assert moved == local / "runner_attempts" / "1"
    assert set(WRAPPER) <= set(WRAPPER_FILES)
    assert not read_run(remote).launched
    assert not plan.exists()
    with pytest.raises(FileExistsError):
        move_attempt(local, 1)
    remote.write("launch.json", b"{}")
    with pytest.raises(FileExistsError):
        move_attempt(remote, 1, plan)
    with pytest.raises(ValueError, match="反映の計画の置き場"):
        move_attempt(remote, 2)


# --- 実行器の 1 歩 -----------------------------------------------------------------------


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    made = make_rig(tmp_path)
    made.world.put_on_main({QUEUE: RAW})
    return made


def _with_store(rig: Rig, tmp_path: Path) -> MemoryS3:
    """研究の置き場（偽物の S3）を置く。カードの場所の固定は PR 6 なので、カードはすべて Mac。"""
    client = MemoryS3(page_size=3)
    rig.stores = VersionStores(
        local=LocalStore(rig.world.repo),
        remote=memory_store(client),
        workcopy_root=tmp_path / "workcopy",
    )
    return client


def _phase(rig: Rig) -> str:
    return str(rig.card(CARD_ID)["phase"])


def _launch_and_finish(rig: Rig) -> Path:
    rig.step()
    rig.step()
    assert _phase(rig) == "C4"
    version_dir: Path = rig.wrapper.launched[0]["dir"]
    binding = version_dir / "search" / "ledger_execution.json"
    binding.parent.mkdir(parents=True, exist_ok=True)
    binding.write_bytes(b'{"execution": 1}')
    rig.wrapper.finish(0, 0, lines=2)
    rig.step()
    return version_dir


def test_a_mac_card_runs_the_same_with_and_without_a_research_store(
    tmp_path: Path,
) -> None:
    """研究の置き場を置いても、Mac のカードの版のディレクトリは手元のまま（仮置き 54）。"""
    plain = make_rig(tmp_path / "plain")
    plain.world.put_on_main({QUEUE: RAW})
    stored = make_rig(tmp_path / "stored")
    stored.world.put_on_main({QUEUE: RAW})
    client = _with_store(stored, tmp_path)
    _launch_and_finish(plain)
    version_dir = _launch_and_finish(stored)
    assert _phase(stored) == _phase(plain)
    assert stored.card(CARD_ID)["executions"] == plain.card(CARD_ID)["executions"]
    assert stored.card(CARD_ID)["reasons"] == plain.card(CARD_ID)["reasons"] == []
    assert stored.card(CARD_ID)["run"]["version_dir"] == str(version_dir)
    # 正本は手元のまま。S3 には束縛の記録の写しだけ（仮置き 43）。
    key = f"runs/experiments/{EXPERIMENT}/v1/search/ledger_execution.json"
    assert sorted(client.objects) == [key]
    assert client.objects[key][0] == b'{"execution": 1}'


def test_the_ledger_check_reads_the_bindings_of_all_versions(tmp_path: Path, rig: Rig) -> None:
    client = _with_store(rig, tmp_path)
    remote = memory_store(client)
    remote.write("runs/experiments/aws-card/v1/search/ledger_execution.json", b"aws")
    remote.write("runs/experiments/aws-card/v1/report.md", b"not for the ledger")
    _launch_and_finish(rig)
    for _ in range(3):
        rig.step()
    assert rig.evaluation.ledger_outs
    tree = rig.evaluation.ledger_outs[-1]
    assert tree == tmp_path / "workcopy" / "bindings"
    found = sorted(path.relative_to(tree).as_posix() for path in tree.rglob("*") if path.is_file())
    assert found == sorted(
        [
            f"runs/experiments/{EXPERIMENT}/v1/search/ledger_execution.json",
            "runs/experiments/aws-card/v1/search/ledger_execution.json",
        ]
    )


def test_without_a_research_store_the_ledger_check_reads_the_repository(rig: Rig) -> None:
    _launch_and_finish(rig)
    for _ in range(3):
        rig.step()
    assert set(rig.evaluation.ledger_outs) == {rig.world.repo}


def test_each_step_refreshes_the_work_copy_for_the_research_screen(
    tmp_path: Path, rig: Rig
) -> None:
    client = _with_store(rig, tmp_path)
    memory_store(client).write("runs/experiments/aws-card/v1/report.md", b"report")
    rig.step()
    copy = tmp_path / "workcopy"
    assert (copy / "runs/experiments/aws-card/v1/report.md").read_bytes() == b"report"
    assert json.loads((copy / WORKCOPY_MANIFEST).read_text(encoding="utf-8"))["fetched_at"]


def test_an_unreachable_research_store_waits_for_the_next_step(tmp_path: Path, rig: Rig) -> None:
    client = _with_store(rig, tmp_path)
    memory_store(client).write("runs/experiments/aws-card/v1/report.md", b"report")
    rig.step()
    copy = tmp_path / "workcopy"
    before = (copy / WORKCOPY_MANIFEST).read_bytes()
    client.fail("list_objects_v2", times=5)
    notes = rig.step()
    assert any("研究の置き場に届かない" in note for note in notes)
    assert (copy / WORKCOPY_MANIFEST).read_bytes() == before
    assert _phase(rig) == "C4"  # Mac のカードは進む
    assert rig.state()["reasons"] == []


def _conflicting_worker(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> list[WorkerRequest]:
    """終わった作業役の出力の反映が食い違う作業役の口（呼ばれた要求を返す）。"""
    calls: list[WorkerRequest] = []

    def conflict(request: WorkerRequest) -> WorkerPoll:
        calls.append(request)
        raise VersionDirConflict(("analysis/comparison.md",))

    rig.workers.add("analyst_report")
    monkeypatch.setattr(rig.workers, "poll", conflict)
    return calls


def test_a_version_dir_conflict_stops_the_card_and_keeps_it_stopped(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = REASONS["VERSION_DIR_CONFLICT"]
    assert row.scope is Scope.CARD
    assert "D37 §5.3.3" in row.question
    assert [option.action for option in row.options] == [Action.KEEP, Action.END_CARD]
    _inject(rig, "C8")
    calls = _conflicting_worker(rig, monkeypatch)
    rig.step()
    rig.step()
    assert _phase(rig) == "C13"
    reasons = [item["reason"] for item in rig.card(CARD_ID)["reasons"]]
    assert reasons == ["VERSION_DIR_CONFLICT"]
    # 終わった作業役の印は外れ、同じ反映を繰り返さない（ほかの作業役を待たせない）。
    assert "worker" not in rig.card(CARD_ID)["procs"]
    assert len(calls) == 1
    issue = rig.world.issue_for("VERSION_DIR_CONFLICT")
    rig.world.answer(issue.number, "1")
    rig.step()
    rig.step()
    assert _phase(rig) == "C13"
    assert len(calls) == 1


def test_a_card_stopped_by_a_version_dir_conflict_can_be_ended(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _inject(rig, "C8")
    _conflicting_worker(rig, monkeypatch)
    rig.step()
    rig.step()
    issue = rig.world.issue_for("VERSION_DIR_CONFLICT")
    rig.world.answer(issue.number, "2")
    for _ in range(3):
        rig.step()
    assert _phase(rig) == "C14"
    assert rig.card(CARD_ID)["outcome"] == "VERSION_DIR_CONFLICT"


@pytest.mark.parametrize("remote_card", [False, True], ids=["mac-card", "aws-card"])
def test_the_fix_command_gets_its_own_work_copy_for_an_aws_card(
    tmp_path: Path, rig: Rig, remote_card: bool
) -> None:
    """固定のコマンドは版のディレクトリに書かない。AWS のカードには、その起動だけの作業用の写し
    （審査の数値の記録 `review/<nonce>/` を含む）を渡す。Mac のカードは正本のパスのまま。"""
    client = _with_store(rig, tmp_path)
    if remote_card:
        assert rig.stores is not None
        rig.stores = VersionStores(
            local=rig.stores.local,
            remote=rig.stores.remote,
            is_remote=lambda card_id: card_id == CARD_ID,
            workcopy_root=rig.stores.workcopy_root,
        )
    prefix = version_prefix(EXPERIMENT, 2)
    remote = memory_store(client)
    remote.write(f"{prefix}/experiment_manifest.json", b"{}")
    remote.write(f"{prefix}/review/{'c' * 32}/review_record.json", b"{}")
    _inject(rig, "C11")
    rig.step()
    command = rig.procs.by_kind("fix")["command"]
    given = Path(command[command.index("--experiment-dir") + 1])
    if not remote_card:
        assert given == rig.world.repo / prefix
        return
    assert given == tmp_path / "workcopy" / "private" / f"{CARD_ID}--fix" / prefix
    assert (given / "review" / ("c" * 32) / "review_record.json").read_bytes() == b"{}"
    assert not (rig.world.repo / prefix).exists()
