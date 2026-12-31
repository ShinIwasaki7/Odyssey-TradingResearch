"""Voyager Research Engine の読み書きを保存先の口へ（D37 §5.3.4、実装 PR 5）のテスト。
AWS を呼ばない。

- 包みのファイルの読みと実行し直しの退避が、手元のパスと S3 の版のディレクトリで同じ意味になる。
- 研究の保存先を置いても、Mac のカードはいまと同じに動く（仮置き 54）。保存先がある間は、Mac の
  カードの束縛の記録の写しを S3 に置き（仮置き 43）、研究の画面の作業用の写しを新しくし（仮置き
  53）、段 4 の台帳の検査には全部の版の束縛の記録の木を渡す（D37 §5.3.4）。
- 保存先に届かない 1 歩は、写しを変えずに次の 1 歩でやり直す（D37 §5.3.5。6 時間の扱いは PR 6）。
- 版のディレクトリの食い違いはカードを `VERSION_DIR_CONFLICT` で止め、停止に残す（D37 §5.6）。
- 人間の決定 2026-12-07（D37 §5.3.6）: エージェントの出力を残して止め、
  残した出力で反映し直せる（A）。
  束縛の記録の写しは自分が写した物だけを書く（B）。退避の移し先の検査は、続けられる計画のとき
  だけ飛ばす（C）。台帳の検査の木で同じ名前の中身が手元と S3 で違えば止める（8）。無い物の 403 を
  「届かない」と取り違えない。退避で元を消す順は終了コードが最後。
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from tests.fixtures.research_runner import CARD_ID, EXPERIMENT, QUEUE, RAW, Rig, _inject, make_rig
from tests.fixtures.research_store import MemoryS3, memory_store, unreachable, upload_tree
from tools.ops.research_runner.ports import ReportOutput, WorkerPoll, WorkerRequest
from tools.ops.research_runner.reasons import (
    HELD_OUTPUT,
    REASONS,
    Action,
    Scope,
    options_for,
)
from tools.ops.research_runner.reflect import Baseline, ReflectPlan, Step, VersionDirConflict
from tools.ops.research_runner.runner import Runner
from tools.ops.research_runner.runs import WRAPPER_FILES, move_attempt, read_run
from tools.ops.research_runner.state import StateStore
from tools.ops.research_runner.store import (
    LocalStore,
    StoreUnavailable,
    VersionDir,
    VersionStores,
    sha256_hex,
    version_prefix,
)
from tools.ops.research_runner.texts import WEEKLY_LABEL, WEEKLY_TITLE
from tools.ops.research_runner.workcopy import WORKCOPY_MANIFEST

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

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
    """届かないのを「終了コードが無い」と取り違えない（ツールの失敗として上げる。D37 §5.3.5）。"""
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
    with pytest.raises(ValueError, match="反映の計画の保存先"):
        move_attempt(remote, 2)


# --- Voyager Research Engine の 1 歩 --------------------------------------------------------------


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    made = make_rig(tmp_path)
    made.world.put_on_main({QUEUE: RAW})
    return made


def _with_store(rig: Rig, tmp_path: Path) -> MemoryS3:
    """研究の保存先（偽物の S3）を置く。カードの場所の固定は PR 6 なので、カードはすべて Mac。"""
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
    """研究の保存先を置いても、Mac のカードの版のディレクトリは手元のまま（仮置き 54）。"""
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
    assert any("研究の保存先に届かない" in note for note in notes)
    assert (copy / WORKCOPY_MANIFEST).read_bytes() == before
    assert _phase(rig) == "C4"  # Mac のカードは進む
    assert rig.state()["reasons"] == []


def _conflicting_worker(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> list[WorkerRequest]:
    """終わったエージェントの出力の反映が食い違うエージェントの口（呼ばれた要求を返す）。"""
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
    # 終わったエージェントの印は外れ、同じ反映を繰り返さない（ほかのエージェントを待たせない）。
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


# --- 人間の決定 2026-12-07（D37 §5.3.6） ----------------------------------------------------


def test_a_403_for_a_missing_exit_code_is_read_as_no_exit_code() -> None:
    """一覧の権限に名前の頭の条件が付くと無い物の読みが 403 になる。終了コードが「まだ無い」run を
    「届かない」と取り違えない（「無い」は一覧で確かめる）。"""
    client = MemoryS3(deny_missing=True)
    remote = VersionDir(memory_store(client), version_prefix("e", 1))
    remote.write("launch.json", WRAPPER["launch.json"])
    files = read_run(remote)
    assert files.launched and files.exit_code is None and files.run_pid == 41
    assert not read_run(VersionDir(memory_store(client), version_prefix("e", 2))).launched


def _uploaded(tmp_path: Path, name: str) -> tuple[MemoryS3, VersionDir]:
    _local_version(tmp_path / name)
    client = MemoryS3()
    upload_tree(client, tmp_path / name)
    return client, VersionDir(memory_store(client), version_prefix("e", 1))


def _cut_at(monkeypatch: pytest.MonkeyPatch, client: MemoryS3, cut: int) -> None:
    """`cut` 回目の消す操作で届かなくなる（退避が途中で止まる）。"""
    original = client.delete_object
    count = 0

    def delete(**kwargs: object) -> object:
        nonlocal count
        count += 1
        if count == cut:
            raise unreachable()
        return original(**kwargs)

    monkeypatch.setattr(client, "delete_object", delete)


def test_an_s3_attempt_move_deletes_the_exit_code_last_and_a_cut_reads_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """退避で元を消す順は起動の印 → 完成の印（終了コードが最後）。どこで止まっても、元の場所は
    「同じ終了コードで終わった run」と読まれ（プロセスが消えたと取り違えない）、同じ計画で続く。"""
    reference, whole = _uploaded(tmp_path, "whole")
    move_attempt(whole, 1, tmp_path / "whole-plan.json")
    deletes = [
        str(kwargs["Key"]).rsplit("/", 1)[-1]
        for name, kwargs in reference.calls
        if name == "delete_object"
    ]
    assert deletes[-2:] == ["finished_at_utc.txt", "exit_code.txt"]
    assert deletes[-3] == "launch.json"
    for cut in range(1, len(deletes) + 1):
        client, remote = _uploaded(tmp_path, f"cut-{cut}")
        plan = tmp_path / f"plan-{cut}.json"
        with monkeypatch.context() as patch:
            _cut_at(patch, client, cut)
            with pytest.raises(StoreUnavailable):
                move_attempt(remote, 1, plan)
        assert read_run(remote).exit_code == 0, cut
        assert move_attempt(remote, 1, plan) is None  # 続けられる計画: 移し先の検査を飛ばす
        assert sorted(client.objects) == sorted(reference.objects), cut
        assert not plan.exists()


@pytest.mark.parametrize("leftover", ["unreadable", "another-version", "another-move"])
def test_a_leftover_plan_that_cannot_continue_does_not_skip_the_target_check(
    tmp_path: Path, leftover: str
) -> None:
    """C: 残った計画が今回の移しとして続けられない（読めない・別の物）なら移し先を確かめ、既にある
    物を上書きせずに止まる。"""
    client, remote = _uploaded(tmp_path, "local")
    remote.write("runner_attempts/1/launch.json", b"an earlier attempt")
    plan = tmp_path / "plan.json"
    if leftover == "unreadable":
        plan.write_bytes(b"not a plan")
    elif leftover == "another-version":
        ReflectPlan(version_prefix("e", 2), Baseline(), ()).write(plan)
    else:
        steps = (
            Step("put", "runner_attempts/2/launch.json", "0" * 64),
            Step("delete", "launch.json"),
        )
        ReflectPlan(remote.prefix, Baseline(), steps).write(plan)
    before = dict(client.objects)
    with pytest.raises(FileExistsError):
        move_attempt(remote, 1, plan)
    assert client.objects == before


def test_the_console_log_is_not_part_of_an_s3_attempt_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`console.log` は正本に反映しない物（S3 に無い）。移す計画に入れない（入れると、途中で止まった
    後の続きで、消した元を読みに行って食い違いになる）。"""
    client, remote = _uploaded(tmp_path, "local")
    client.objects[f"{remote.prefix}/console.log"] = (b"never on s3", {})
    plan = tmp_path / "plan.json"
    with monkeypatch.context() as patch:
        _cut_at(patch, client, 1)
        with pytest.raises(StoreUnavailable):
            move_attempt(remote, 1, plan)
    steps = json.loads(plan.read_text(encoding="utf-8"))["steps"]
    assert steps and not any(step["key"].endswith("console.log") for step in steps)
    assert move_attempt(remote, 1, plan) is None
    assert remote.read("console.log") == b"never on s3"
    assert remote.read("runner_attempts/1/console.log") is None


# A: エージェントの出力を残して止め、残した出力で反映し直す。


REPORT = ReportOutput("予想の文", ("理由の文",), ("中身の文",), "analysis/c.md", "ef" * 32)


def _conflict_then(rig: Rig, monkeypatch: pytest.MonkeyPatch, conflicts: int) -> list[str]:
    """最初の `conflicts` 回の終わりの読みで反映が食い違い、その後は出力を返すエージェントの口。"""
    seen: list[str] = []
    rig.workers.add("analyst_report", REPORT)
    original = rig.workers.poll

    def poll(request: WorkerRequest) -> WorkerPoll:
        seen.append(f"{request.role}:a{request.attempt}")
        if len(seen) <= conflicts:
            raise VersionDirConflict(("analysis/comparison.md",))
        return original(request)

    monkeypatch.setattr(rig.workers, "poll", poll)
    return seen


def _launches(rig: Rig, role: str) -> int:
    return sum(1 for request in rig.workers.launched if request.role == role)


def test_a_conflicting_worker_output_is_kept_and_asked_with_a_third_answer(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    labels = [option.label for option in options_for("VERSION_DIR_CONFLICT", variant=HELD_OUTPUT)]
    assert labels[:2] == [option.label for option in REASONS["VERSION_DIR_CONFLICT"].options]
    held = options_for("VERSION_DIR_CONFLICT", variant=HELD_OUTPUT)
    assert [option.action for option in held][2] is Action.REFLECT_HELD
    _inject(rig, "C8")
    seen = _conflict_then(rig, monkeypatch, conflicts=1)
    rig.step()
    rig.step()
    assert _phase(rig) == "C13"
    card = rig.card(CARD_ID)
    assert [item["reason"] for item in card["reasons"]] == ["VERSION_DIR_CONFLICT"]
    assert card["reasons"][0]["variant"] == HELD_OUTPUT
    # 起動の印は外れ（ほかのエージェントを待たせない）、出力は残した印として持つ。
    assert "worker" not in card["procs"]
    assert card["checks"]["held_worker"]["role"] == "analyst_report"
    issue = rig.world.issue_for("VERSION_DIR_CONFLICT")
    assert "3. 残した出力で反映し直す" in issue.body
    assert "出力は捨てずに残してある" in issue.body
    # 「止めたまま」なら何も起動せず、反映も繰り返さない。
    rig.world.answer(issue.number, "1")
    rig.step()
    rig.step()
    assert _phase(rig) == "C13" and len(seen) == 1
    assert _launches(rig, "analyst_report") == 1


def test_reflecting_the_kept_output_again_does_not_launch_the_worker_again(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _inject(rig, "C8")
    seen = _conflict_then(rig, monkeypatch, conflicts=1)
    rig.step()
    rig.step()
    issue = rig.world.issue_for("VERSION_DIR_CONFLICT")
    rig.world.answer(issue.number, "3")
    rig.step()
    # エージェントは起動し直さず（使用量を二重に使わない）、計画を作り直して同じ起動の出力を
    # 反映した。
    assert _launches(rig, "analyst_report") == 1
    assert seen == ["analyst_report:a1", "analyst_report:a1"]
    assert [request.role for request in rig.workers.discarded] == ["analyst_report"]
    card = rig.card(CARD_ID)
    assert card["reasons"] == [] and _phase(rig) == "C9"
    assert "held_worker" not in card["checks"]
    assert card["report"]["comparison"]["path"] == "analysis/c.md"


def test_a_kept_output_that_conflicts_again_stops_again_without_a_launch(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _inject(rig, "C8")
    seen = _conflict_then(rig, monkeypatch, conflicts=2)
    rig.step()
    rig.step()
    rig.world.answer(rig.world.issue_for("VERSION_DIR_CONFLICT").number, "3")
    rig.step()
    assert _phase(rig) == "C13" and len(seen) == 2
    assert _launches(rig, "analyst_report") == 1
    assert rig.card(CARD_ID)["checks"]["held_worker"]["role"] == "analyst_report"
    assert rig.world.issue_for("VERSION_DIR_CONFLICT")


# B と 8: 束縛の記録の写しと台帳の検査の木。


def test_a_foreign_binding_record_on_s3_stops_everything_until_it_is_fixed(
    tmp_path: Path, rig: Rig
) -> None:
    """B: S3 に自分が写していない別の中身の束縛の記録があれば、何も書かずに全体を止める。直れば
    次の 1 歩で自動で外れて写す。"""
    client = _with_store(rig, tmp_path)
    key = "runs/experiments/other/v1/search/ledger_execution.json"
    local = rig.world.repo / key
    local.parent.mkdir(parents=True)
    local.write_bytes(b"mac")
    memory_store(client).write(key, b"moved by the migration tool")
    rig.step()
    assert [item["reason"] for item in rig.state()["reasons"]] == ["BINDING_MIRROR_CONFLICT"]
    assert REASONS["BINDING_MIRROR_CONFLICT"].scope is Scope.GLOBAL
    assert client.objects[key][0] == b"moved by the migration tool"
    issue = rig.world.issue_for("BINDING_MIRROR_CONFLICT")
    del client.objects[key]  # 人間が S3 の物を片づけた
    rig.step()
    assert rig.state()["reasons"] == []
    assert rig.world.issues[issue.number].closed
    assert client.objects[key][0] == b"mac"


def test_a_binding_record_that_differs_on_s3_stops_the_ledger_check(
    tmp_path: Path, rig: Rig
) -> None:
    """8: 台帳の検査に渡す木で、同じ名前の物の中身が手元と S3 で違えば、検査に渡さずに止めて
    問う（台帳の検査に通らない `LEDGER_CHECK_FAILED`）。"""
    client = _with_store(rig, tmp_path)
    key = f"runs/experiments/{EXPERIMENT}/v1/search/ledger_execution.json"
    manifest = rig.paths.cloud_dir / "mirrored_bindings.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({key: sha256_hex(b'{"execution": 1}')}), encoding="utf-8")
    memory_store(client).write(key, b'{"execution": 2}')
    _launch_and_finish(rig)
    rig.step()
    reasons = rig.card(CARD_ID)["reasons"]
    assert [item["reason"] for item in reasons] == ["LEDGER_CHECK_FAILED"]
    assert "束縛の記録の中身が手元と S3 で違う" in reasons[0]["detail"]
    assert rig.evaluation.ledger_outs == []
    assert client.objects[key][0] == b'{"execution": 2}'


def test_a_locked_rerun_move_cut_after_the_last_delete_resumes_without_a_run_failure(
    tmp_path: Path, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ロックの拒否（終了コード 10）の退避で、最後の消す操作の応答だけが失われると、元の場所には
    起動の印も終了コードも残らない。次の 1 歩は退避の計画の続きを行い、run の失敗と取り違えない
    （Codex の取り込み後 3 巡目の指摘）。"""
    client = _with_store(rig, tmp_path)
    assert rig.stores is not None
    rig.stores = VersionStores(
        local=rig.stores.local,
        remote=rig.stores.remote,
        is_remote=lambda card_id: card_id == CARD_ID,
        workcopy_root=rig.stores.workcopy_root,
    )
    prefix = version_prefix(EXPERIMENT, 2)
    remote = VersionDir(memory_store(client), prefix)
    for name, data in WRAPPER.items():
        remote.write(name, b"10\n" if name == "exit_code.txt" else data)
    now = rig.clock.now()
    _inject(
        rig,
        "C4",
        run={
            "version": 2,
            "attempt": 1,
            "version_dir": str(rig.world.repo / prefix),
            "launched_at": (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "launching_at": None,
            "paused_since": None,
            "paused_seconds": 0,
            "estimate_seconds": 36000,
            "limit_seconds": 72000,
            "run_pid": None,
            "finished": False,
        },
    )
    original = client.delete_object
    total = len(WRAPPER)
    count = 0

    def delete(**kwargs: object) -> object:
        nonlocal count
        count += 1
        result = original(**kwargs)
        if count == total:
            raise unreachable()  # 消えたが、応答が届かない
        return result

    with monkeypatch.context() as patch:
        patch.setattr(client, "delete_object", delete)
        rig.step()
    assert not read_run(remote).launched and read_run(remote).exit_code is None
    assert rig.card(CARD_ID)["run"]["attempt"] == 1
    rig.step()
    card = rig.card(CARD_ID)
    assert "RUN_FAILED" not in [item["reason"] for item in card["reasons"]]
    assert card["run"]["attempt"] == 2 and card["run"]["retry_after"]
    assert remote.read("runner_attempts/1/exit_code.txt") == b"10\n"
    assert not (rig.paths.cloud_dir / "reflect" / f"{CARD_ID}--attempt-1.json").exists()


# 起動待ちのカードを人間が終える仕組み（D38。週の要約の issue の「止めて <カード>」）との
# かみ合わせ。


def _weekly_issue(rig: Rig) -> int:
    """週の要約の issue（まだ無ければ、Voyager Research Engine と同じ題で作って状態に入れる。
    場面を作るためだけ）。"""
    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    if state.weekly_issue is None:
        state.weekly_issue = rig.github.create_issue(
            title=WEEKLY_TITLE, body="週の要約", label=WEEKLY_LABEL
        )
        store.save_global(state)
    return int(state.weekly_issue)


def test_a_card_stop_is_taken_during_the_binding_mirror_stop_and_the_stop_still_lifts(
    tmp_path: Path, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B の全体の停止の間も、起動待ちのカードを人間が終えられる（D38 の仮置き 7）。終えても全体の
    停止は残り、起動はしない。S3 の物が直れば、いまどおり次の 1 歩で自動で外れる。"""
    with monkeypatch.context() as patch:
        patch.setattr(Runner, "_schedule", lambda self, ctx: None)
        for _ in range(4):
            rig.step()
            if _phase(rig) == "C3":
                break
    assert _phase(rig) == "C3" and rig.wrapper.launched == []
    client = _with_store(rig, tmp_path)
    key = "runs/experiments/other/v1/search/ledger_execution.json"
    local = rig.world.repo / key
    local.parent.mkdir(parents=True)
    local.write_bytes(b"mac")
    memory_store(client).write(key, b"moved by the migration tool")
    rig.step()
    assert [item["reason"] for item in rig.state()["reasons"]] == ["BINDING_MIRROR_CONFLICT"]
    assert _phase(rig) == "C3" and rig.wrapper.launched == []
    rig.world.answer(_weekly_issue(rig), f"止めて {CARD_ID}")
    rig.step()
    assert _phase(rig) == "C13"
    rig.world.answer(rig.world.issue_for("HUMAN_CARD_STOP").number, "1")
    rig.step()
    assert _phase(rig) == "C14"
    assert [item["reason"] for item in rig.state()["reasons"]] == ["BINDING_MIRROR_CONFLICT"]
    assert rig.wrapper.launched == []
    del client.objects[key]  # 人間が S3 の物を片づけた
    rig.step()
    assert rig.state()["reasons"] == []
    assert client.objects[key][0] == b"mac"


def test_a_card_with_a_kept_output_is_not_stopped_again_and_can_be_ended_with_answer_two(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """出力を残して止めたカードに「止めて <カード>」を書くと、止まりを足さずに、その問いに
    「このカードを終える」の番号で答えるよう返す（D38 の仮置き 3）。その番号は出力を残さない止まり
    と同じ 2 で（仮置き 13）、答えるとエージェントを起動せず、残した出力も反映せずにカードを終える。
    """
    _inject(rig, "C8")
    _conflict_then(rig, monkeypatch, conflicts=1)
    rig.step()
    rig.step()
    assert _phase(rig) == "C13"
    issue = rig.world.issue_for("VERSION_DIR_CONFLICT")
    assert "2. このカードを終える" in issue.body
    weekly = _weekly_issue(rig)
    rig.world.answer(weekly, f"止めて {CARD_ID}")
    rig.step()
    replies = [comment.body for comment in rig.world.issues[weekly].comments]
    assert (
        f"{CARD_ID} は既に止まっている。その止まりの問い #{issue.number} に"
        "「このカードを終える」の番号で答える"
    ) in replies
    assert [item["reason"] for item in rig.card(CARD_ID)["reasons"]] == ["VERSION_DIR_CONFLICT"]
    rig.world.answer(issue.number, "2")
    for _ in range(3):
        rig.step()
    assert _phase(rig) == "C14"
    assert rig.card(CARD_ID)["outcome"] == "VERSION_DIR_CONFLICT"
    assert _launches(rig, "analyst_report") == 1
    assert rig.workers.discarded == []
