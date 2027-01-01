"""再現を、元の計算と同じ版のプログラムで行う（D56 の 1 本目の実装）を、人工の世界で確かめる。

本物の run・GitHub・エージェント・AWS は使わない。再現の worktree は偽の git が作るただの
フォルダで、本物の `git worktree` のテストは `test_research_runner_adapters.py` にある。

- 元のコミットと起動の前の検査（D56 §4.1・§4.3・§4.4）。
- 終わり方と経路の表（§5.7）の全部のマスと、状態の表（§5.3）の動く欄。
- 実行用の worktree の早送りとの関係（§4.2、§7.2）と、worktree の片づけ。
- 出力のフォルダの番号と、一致の後の片づけ（§6.2）。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.evaluation.experiments import make_manifest
from tests.fixtures.research_runner import (
    CARD_ID,
    EXPERIMENT,
    RAW,
    FakeGit,
    FakeGitHub,
    Rig,
    _inject,
    make_rig,
    origin_outcome,
)
from tests.fixtures.research_store import MemoryS3
from tests.unit.evaluation.test_experiment_records import _outcome, _store
from tests.unit.tools.test_research_runner_cloud_flow import (
    AwsWorld,
    _aws_card,
    _done,
    _done_bytes,
    _launched_jobs,
)
from tests.unit.tools.test_research_runner_flow import (
    FIRST as FIRST_CHANGE,
)
from tests.unit.tools.test_research_runner_flow import (
    QUEUE,
    _analysis,
    _launch,
    _run_version,
    _until,
)
from tests.unit.tools.test_research_runner_intake_placement import (
    _mac_card_for_review,
    _put_card,
)
from tests.unit.tools.test_research_runner_repro_conflict import FIRST as FIRST_JOB
from tests.unit.tools.test_research_runner_repro_conflict import (
    _answer,
    _conflict_stop,
    _runner_comments,
)
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.adapters import REQUIRED_CHECKS
from tools.ops.research_runner.ports import (
    PrState,
    RequiredCheck,
    SourceDigests,
)
from tools.ops.research_runner.reasons import (
    REPRO_CONFLICT,
    REPRO_ENV,
    REPRO_REDO,
    Action,
    options_for,
)
from tools.ops.research_runner.repro import (
    MANIFEST_FILE,
    OUTCOME_FILE,
    EndKind,
    classify_end,
    job_out,
    latest_out,
    next_out,
    parse_verdict,
    read_origin,
)
from tools.ops.research_runner.runner import Runner
from tools.ops.research_runner.state import StateStore
from tools.ops.research_runner.texts import REPRO_NOTICE_TITLE

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

BASE = f"runs/reproductions/{EXPERIMENT}/v1"
TREE = f"runner-repro-{CARD_ID}"
SECOND_JOB = f"{CARD_ID}-reproduce-v1-a2"
#: 起動を待つ、別の Mac のカード。
OTHER = "h-20261102-other"
ENV = "ENVIRONMENT_MISMATCH"
RESULT = "RESULT_MISMATCH"
#: 報告の中身の種類（`None` は報告なし）。`REPRODUCED` は「一致」、`broken` は壊れた報告。
UNREADABLE = (None, "broken", "REPRODUCED")


def _report(verdict: str) -> bytes:
    return b"{" if verdict == "broken" else json.dumps({"verdict": verdict}).encode()


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return make_rig(tmp_path)


def _wanted(rig: Rig, phase: str = "C7", **fields: Any) -> None:
    """再現を待つ Mac のカード（版 1 の結末の記録あり）。"""
    if phase == "C14":  # 終わったカードには照合が予約を戻さないので、残った予約から始める
        fields = {"outcome": "GATE_FAILED", "reservations": ["reproduce"], **fields}
    _inject(rig, phase, checks={"repro_wanted": True}, repro=None, **fields)


def _reasons(rig: Rig) -> list[str]:
    return [item["reason"] for item in rig.card(CARD_ID)["reasons"]]


def _spawns(rig: Rig) -> list[dict[str, Any]]:
    return [item for key, item in rig.procs.spawned.items() if key.startswith("reproduce:")]


def _option(command: list[str], name: str) -> str:
    return command[command.index(name) + 1]


def _tree(rig: Rig) -> Path:
    return rig.paths.repro_worktree(CARD_ID)


def _end(rig: Rig, code: int | None, verdict: str | None) -> None:
    """実行中の再現を終える（`code` が `None` なら終了コードを書かずに消える）。報告は、その
    起動の `--out` に置く。"""
    item = rig.procs.by_kind("reproduce")
    if verdict is not None:
        out = Path(_option(item["command"], "--out"))
        (out / "reproduction.json").write_bytes(_report(verdict))
    if code is None:
        rig.procs.alive_pids.discard(int(item["pid"]))
    else:
        rig.procs.finish("reproduce", code)


def _origin(rig: Rig, raw: bytes | None) -> None:
    path = rig.paths.version_dir(EXPERIMENT, 1) / OUTCOME_FILE
    if raw is None:
        path.unlink()
    else:
        path.write_bytes(raw)


def _notices(rig: Rig) -> list[Any]:
    return [issue for issue in rig.world.issues.values() if issue.title == REPRO_NOTICE_TITLE]


# --- 部品（`repro.py`） -----


def test_the_output_folder_is_chosen_from_the_names_only() -> None:
    assert next_out([]) == "" and latest_out([]) == ""
    assert next_out(["notes.txt"]) == ""  # 報告でも写しでもない物は使った印にしない
    assert next_out(["reproduction.json"]) == "redo-1"
    assert next_out(["runs/x/manifest.json"]) == "redo-1"  # 途中で消えた回の写し
    assert next_out(["reproduction.json", "redo-1"]) == "redo-1"  # 空の番号は使い直す
    assert next_out(["reproduction.json", "redo-1", "redo-1/runs"]) == "redo-2"
    assert next_out(["redo-2/reproduction.json", "redo-10/runs/a"]) == "redo-11"
    # 番号のフォルダがあれば `v1/` に戻らない（終わった後に前の回の報告を読まない）。
    assert next_out(["redo-1/reproduction.json"]) == "redo-2"
    assert latest_out(["reproduction.json", "redo-1", "redo-2"]) == "redo-2"
    assert latest_out(["reproduction.json", "redo-x", "redo-0"]) == ""


def test_the_job_output_folder_comes_from_its_arguments() -> None:
    assert job_out(["reproduce", "--out", "{out}/runs/reproductions/e/v1/redo-1"]) == (
        "runs/reproductions/e/v1/redo-1"
    )
    assert job_out(["reproduce"]) is None and job_out(["--out"]) is None
    assert job_out(["--out", "/elsewhere"]) is None


@pytest.mark.parametrize(
    "raw",
    [
        None,
        b"{",
        b"[]",
        b"{}",
        origin_outcome("a" * 40, git_dirty=None),
        origin_outcome("a" * 40, code_digest="短い"),
        origin_outcome("a" * 40, lock_digest=None),
        origin_outcome("a" * 40, git_commit=1),
    ],
)
def test_an_unreadable_origin_record_is_a_tool_failure(raw: bytes | None) -> None:
    with pytest.raises(ToolFailure):
        read_origin(raw)


def test_only_the_verdict_of_the_report_is_read() -> None:
    assert parse_verdict(_report(ENV)) == ENV
    for raw in (None, b"{", b"[]", b"{}", b'{"verdict": 1}', _report("REPRODUCED"), _report("x")):
        assert parse_verdict(raw) is None
    end = classify_end(6, RESULT, how="終了コード 6", report="場所")
    assert end.kind is EndKind.MISMATCH
    assert RESULT in end.detail and "場所" in end.detail and "終了コード 6" in end.detail
    # 「一致」と数えるのは終了コード 0 だけ。
    assert classify_end(0, None, how="", report="").kind is EndKind.MATCH


# --- 元のコミット（D56 §4.1・§4.3） -----


def test_a_mac_reproduction_runs_in_a_worktree_of_the_origin_commit(rig: Rig) -> None:
    _wanted(rig)
    origin = rig.world.main
    rig.world.put_on_main({"src/odyssey_fx/new.py": b"x", "uv.lock": b"y"})  # main が進む
    assert rig.world.main != origin
    rig.step()
    (item,) = _spawns(rig)
    assert rig.world.repro_trees == {TREE: origin}
    assert item["cwd"] == _tree(rig) == rig.world.exec_dir.parent / TREE
    command = item["command"]
    assert _option(command, "--repo-root") == str(_tree(rig))
    # 元の版・価格データ・出力の場所は、今と同じ主の worktree の下。
    assert _option(command, "--experiment-dir") == str(rig.paths.version_dir(EXPERIMENT, 1))
    assert _option(command, "--out") == str(rig.world.repo / BASE)
    _end(rig, 0, "REPRODUCED")
    rig.step()
    assert rig.card(CARD_ID)["repro"] == "MATCH" and _reasons(rig) == []
    assert not _tree(rig).exists()  # 結果を記録した同じ 1 歩で worktree を消す


def test_an_aws_reproduction_checks_out_the_origin_commit(tmp_path: Path) -> None:
    world = _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    origin = world.rig.world.main
    world.put(f"runs/experiments/{EXPERIMENT}/v1/{OUTCOME_FILE}", origin_outcome(origin))
    world.rig.world.put_on_main({"src/odyssey_fx/new.py": b"x"})
    world.rig.step()
    assert _launched_jobs(world) == [FIRST_JOB]
    assert world.job(FIRST_JOB)["commit"] == origin != world.rig.world.main
    spec = json.loads(world.client.objects[f"jobs/{FIRST_JOB}/job.json"][0])
    assert spec["commit"] == origin
    assert world.rig.world.repro_trees == {}  # AWS のカードは Mac に worktree を作らない


FIRST_COMMIT, RERUN_COMMIT = "a" * 40, "b" * 40


def test_a_rerun_leaves_its_program_only_in_the_outcome_record(tmp_path: Path) -> None:
    """本物の書き手で、実行し直した版 1 の 2 つの記録を作る（D65 §5.2）。記録票は最初の起動の物が
    残り、結末の記録は実行し直した物になる。再現のコマンドが比べる相手は結末の記録なので、元の
    コミットもそこから読む。"""
    store = _store(tmp_path)
    first = replace(make_manifest(), git_commit=FIRST_COMMIT, git_dirty=False)
    store.save_manifest(first)  # 最初の起動は、結末を書く前に止まった
    store.save_manifest(replace(first, git_commit=RERUN_COMMIT))
    outcome = _outcome(experiment_id=first.experiment_id, git_commit=RERUN_COMMIT, git_dirty=False)
    store.write_outcome(outcome)
    saved = json.loads((store.directory / MANIFEST_FILE).read_bytes())
    assert saved["git_commit"] == FIRST_COMMIT
    origin = read_origin((store.directory / OUTCOME_FILE).read_bytes())
    assert (origin.commit, origin.dirty) == (RERUN_COMMIT, False)
    assert origin.code_digest == outcome.code_digest.digest.hex
    assert origin.lock_digest == outcome.lock_digest.digest.hex


@pytest.mark.parametrize("where", ["mac", "aws"])
def test_a_rerun_version_is_reproduced_with_the_program_of_the_rerun(
    tmp_path: Path, where: str
) -> None:
    """最初の起動の後に main が変わり、実行し直した版 1（D65 §5.2）。記録票の古いコミットで実行し
    ると、再現のコマンドが必ず環境違いにする。"""
    if where == "mac":
        rig = make_rig(tmp_path)
        _wanted(rig)
    else:
        world = _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
        rig = world.rig
    first = rig.world.main
    rig.world.sources[first] = SourceDigests("e" * 64, "f" * 64)
    old = origin_outcome(first, code_digest="e" * 64, lock_digest="f" * 64)  # 項目の名前は同じ
    rerun = rig.world.put_on_main({"src/odyssey_fx/new.py": b"x"})
    assert rerun != first
    if where == "mac":
        (rig.paths.version_dir(EXPERIMENT, 1) / MANIFEST_FILE).write_bytes(old)
        _origin(rig, origin_outcome(rerun))
        rig.step()
        assert rig.world.repro_trees == {TREE: rerun} and len(_spawns(rig)) == 1
    else:
        world.put(f"runs/experiments/{EXPERIMENT}/v1/{MANIFEST_FILE}", old)
        world.put(f"runs/experiments/{EXPERIMENT}/v1/{OUTCOME_FILE}", origin_outcome(rerun))
        rig.step()
        assert world.job(FIRST_JOB)["commit"] == rerun
    assert _reasons(rig) == []


# --- 起動の前の検査（D56 §4.1、§5.7 の行 12） -----


def _break_origin(rig: Rig, how: str) -> tuple[bytes, str]:
    """落ちる結末の記録の中身と、止まりの細部に出る言葉。"""
    main = rig.world.main
    if how == "dirty":
        return origin_outcome(main, git_dirty=True), "未コミットの変更"
    if how == "no-commit":
        return origin_outcome(None), "40 桁の識別子でない"
    if how == "short":
        return origin_outcome(main[:12]), "40 桁の識別子でない"
    if how == "not-on-main":
        aside = rig.world.derive(main, {"x": b"x"})
        return origin_outcome(aside), "main の履歴に無い"
    if how == "code":
        rig.world.sources[main] = SourceDigests("e" * 64, "d" * 64)
        return origin_outcome(main), "プログラムの要約値"
    assert how == "lock"
    rig.world.sources[main] = SourceDigests("c" * 64, "e" * 64)
    return origin_outcome(main), "uv.lock"


CHECKS = ["dirty", "no-commit", "short", "not-on-main", "code", "lock"]


@pytest.mark.parametrize("how", CHECKS)
def test_a_failed_check_before_launch_stops_without_running(rig: Rig, how: str) -> None:
    _wanted(rig)
    raw, said = _break_origin(rig, how)
    _origin(rig, raw)
    for _ in range(3):
        rig.step()
    card = rig.card(CARD_ID)
    assert _reasons(rig) == ["REPRO_ENV_MISMATCH"] and card["phase"] == "C13"
    assert said in card["reasons"][0]["detail"]
    assert card["reasons"][0]["variant"] is None  # 答え 3 を足さない印
    assert card["repro"] is None and card["reservations"] == [] and not _spawns(rig)
    assert card["checks"]["repro_wanted"] is True and not _tree(rig).exists()
    body = rig.world.issue_for("REPRO_ENV_MISMATCH").body
    assert said in body and "\n2. " in body and "\n3. " not in body


@pytest.mark.parametrize("how", ["dirty", "not-on-main", "code", "floor"])
def test_a_failed_check_starts_no_machine(tmp_path: Path, how: str) -> None:
    world = _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    main = world.rig.world.main
    if how == "floor":  # 係が版のフォルダを書き戻していたころのコミット（D56 §4.4、仮置き 12）
        world.rig.world.before_repro_floor.add(main)
        raw, said = origin_outcome(main), "PR #405"
    else:
        raw, said = _break_origin(world.rig, how)
    world.put(f"runs/experiments/{EXPERIMENT}/v1/{OUTCOME_FILE}", raw)
    for _ in range(3):
        world.rig.step()
    card = world.rig.card(CARD_ID)
    assert world.reasons() == ["REPRO_ENV_MISMATCH"] and said in card["reasons"][0]["detail"]
    assert card["repro"] is None and card["reasons"][0]["variant"] is None
    assert _launched_jobs(world) == [] and "reproduce" not in card["reservations"]


# --- 起動の用意ができない（行 13） -----


@pytest.mark.parametrize("how", ["checkout", "missing", "broken"])
def test_a_launch_that_cannot_be_prepared_is_retried_once(rig: Rig, how: str) -> None:
    _wanted(rig)
    if how == "checkout":
        rig.world.repro_checkout_error = "偽物: 作業木を作れない"
    else:
        _origin(rig, None if how == "missing" else b"{")
    rig.step()
    card = rig.card(CARD_ID)
    assert card["reservations"] == ["reproduce"] and _reasons(rig) == []  # 1 回目は予約のまま
    for _ in range(2):
        rig.step()
    card = rig.card(CARD_ID)
    assert _reasons(rig) == ["TOOL_FAILURE"] and card["repro"] is None
    assert card["reservations"] == [] and not _spawns(rig)


def test_an_aws_card_without_an_origin_record_is_retried_once(tmp_path: Path) -> None:
    world = _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    world.put(f"runs/experiments/{EXPERIMENT}/v1/{OUTCOME_FILE}", b"{")
    world.rig.step()
    assert world.reasons() == []
    world.rig.step()
    assert world.reasons() == ["TOOL_FAILURE"] and _launched_jobs(world) == []


def test_a_launch_works_after_one_failed_preparation(rig: Rig) -> None:
    _wanted(rig)
    rig.world.repro_checkout_error = "偽物: 作業木を作れない"
    rig.step()
    rig.world.repro_checkout_error = None
    rig.step()
    assert len(_spawns(rig)) == 1 and _reasons(rig) == []


# --- 進行中の Mac のカードの終わり方（行 1〜11） -----


@pytest.mark.parametrize("code", [6, 1, 2, None])
@pytest.mark.parametrize("verdict", [ENV, RESULT, "MANIFEST_TAMPERED", "RUN_ID_MISMATCH"])
def test_a_verdict_in_the_report_stops_the_card_without_a_retry(
    rig: Rig, code: int | None, verdict: str
) -> None:
    """行 3〜5・8a・9: 判定が残っていれば、終了コードに関わらず、やり直さずに止める。"""
    _wanted(rig)
    rig.step()
    _end(rig, code, verdict)
    for _ in range(3):
        rig.step()
    card = rig.card(CARD_ID)
    reason = "REPRO_ENV_MISMATCH" if verdict == ENV else "REPRO_MISMATCH"
    assert _reasons(rig) == [reason]
    assert card["repro"] == (None if verdict == ENV else "MISMATCH")
    assert card["reasons"][0]["variant"] == (REPRO_REDO if verdict == ENV else None)
    assert len(_spawns(rig)) == 1 and card["reservations"] == []
    assert card["checks"]["repro_wanted"] is True  # 待っている印は消さない
    body = rig.world.issue_for(reason).body
    assert verdict in body and f"{BASE}/reproduction.json" in body
    assert "\n2. " in body
    assert ("\n3. " in body) is (verdict == ENV)  # やり直しは環境違いだけ（決定 4・8）
    assert not _tree(rig).exists()


@pytest.mark.parametrize("verdict", UNREADABLE)
def test_an_exit_code_six_without_a_readable_verdict_is_a_mismatch(
    rig: Rig, verdict: str | None
) -> None:
    """行 6。"""
    _wanted(rig)
    rig.step()
    _end(rig, 6, verdict)
    rig.step()
    card = rig.card(CARD_ID)
    assert card["repro"] == "MISMATCH" and _reasons(rig) == ["REPRO_MISMATCH"]
    assert "判定の記録を読めない" in rig.world.issue_for("REPRO_MISMATCH").body


@pytest.mark.parametrize("code", [1, 2, None])
@pytest.mark.parametrize("verdict", UNREADABLE)
def test_an_end_without_a_result_is_retried_once_in_a_new_folder(
    rig: Rig, code: int | None, verdict: str | None
) -> None:
    """行 8b・10: 1 回だけ実行し直し、2 回目はツールの失敗で問う。"""
    _wanted(rig)
    rig.step()
    first = Path(_option(_spawns(rig)[0]["command"], "--out"))
    (first / "runs" / "half").mkdir(parents=True)  # 途中で終わった回の写し
    _end(rig, code, verdict)
    rig.step()
    assert len(_spawns(rig)) == 2 and _reasons(rig) == []
    assert rig.card(CARD_ID)["repro"] is None
    second = Path(_option(_spawns(rig)[1]["command"], "--out"))
    assert second == first / "redo-1" and second.is_dir()
    _end(rig, code, verdict)
    for _ in range(3):
        rig.step()
    assert _reasons(rig) == ["TOOL_FAILURE"] and rig.card(CARD_ID)["repro"] is None
    assert len(_spawns(rig)) == 2 and rig.card(CARD_ID)["reservations"] == []


def test_the_previous_report_is_never_read_as_the_verdict_of_this_run(rig: Rig) -> None:
    """前の回の報告（`v1/`）に不一致が残っていても、今の回（`redo-1/`）の終わりだけを読む。"""
    _wanted(rig)
    base = rig.world.repo / BASE
    base.mkdir(parents=True)
    (base / "reproduction.json").write_bytes(_report(RESULT))
    rig.step()
    assert _option(_spawns(rig)[0]["command"], "--out") == str(base / "redo-1")
    _end(rig, 1, None)
    rig.step()
    assert _reasons(rig) == [] and rig.card(CARD_ID)["repro"] is None  # やり直し
    _end(rig, 0, "REPRODUCED")
    rig.step()
    assert rig.card(CARD_ID)["repro"] == "MATCH"


def test_a_lock_refusal_waits_in_the_same_worktree(rig: Rig) -> None:
    """行 2: 予約に戻して 15 分待つ。worktree は予約の間は残し、同じコミットなら使い直す。"""
    _wanted(rig)
    rig.step()
    rig.procs.finish("reproduce", rig.wrapper.locked_code)
    rig.step()
    card = rig.card(CARD_ID)
    assert card["reservations"] == ["reproduce"] and card["repro"] is None
    assert _tree(rig).is_dir() and len(_spawns(rig)) == 1
    rig.step(20)
    assert len(_spawns(rig)) == 2
    assert _option(_spawns(rig)[1]["command"], "--out") == str(rig.world.repo / BASE)


def _second_run_and_reproduction(rig: Rig) -> None:
    """次の版の計算（C4）と、版 1 の再現が同時に実行されている形。"""
    rig.world.put_on_main({QUEUE: RAW})
    rig.workers.add("analyst_change", _analysis(FIRST_CHANGE))
    _launch(rig)
    _run_version(rig, 1)
    _until(rig, "C2")
    path = rig.paths.state_dir / "cards" / f"{CARD_ID}.json"
    path.write_text(path.read_text(encoding="utf-8").replace('"slots": 2', '"slots": 1'))
    _until(rig, "C4")


def test_a_stop_during_the_next_run_does_not_relaunch_the_reproduction(rig: Rig) -> None:
    """次の版の計算中に環境違いの止まりが届いても、人間が答える前に再現を始めない（仮置き 14）。"""
    _second_run_and_reproduction(rig)
    _end(rig, 6, ENV)
    for _ in range(3):
        rig.step()
        assert rig.card(CARD_ID)["phase"] == "C4"  # 版 2 の計算は続く
        assert rig.card(CARD_ID)["reservations"] == []
    assert _reasons(rig) == ["REPRO_ENV_MISMATCH"] and len(_spawns(rig)) == 1
    rig.wrapper.finish(1, 0)
    rig.step()
    assert rig.card(CARD_ID)["phase"] == "C13"


def test_ending_an_environment_stop_ends_the_card(rig: Rig) -> None:
    _wanted(rig)
    rig.step()
    _end(rig, 6, ENV)
    rig.step()
    rig.world.answer(rig.world.issue_for("REPRO_ENV_MISMATCH").number, "4")  # 無い答え
    rig.step()
    assert _reasons(rig) == ["REPRO_ENV_MISMATCH"] and len(_spawns(rig)) == 1
    rig.world.answer(rig.world.issue_for("REPRO_ENV_MISMATCH").number, "2")
    for _ in range(4):
        rig.step()
    card = rig.card(CARD_ID)
    assert (card["ending"] or card["outcome"]) and len(_spawns(rig)) == 1


def test_the_stop_is_asked_again_with_the_same_detail_when_its_issue_is_gone(rig: Rig) -> None:
    _wanted(rig)
    rig.step()
    _end(rig, 6, ENV)
    rig.step()
    rig.world.delete_issue(rig.world.issue_for("REPRO_ENV_MISMATCH").number)
    rig.step()
    assert ENV in rig.world.issue_for("REPRO_ENV_MISMATCH").body


# --- 進行中の AWS のカードの終わり方 -----


def _aws(tmp_path: Path) -> AwsWorld:
    world = _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    world.rig.step()
    assert _launched_jobs(world) == [FIRST_JOB]
    return world


def _aws_end(world: AwsWorld, how: str, verdict: str | None, job: str = FIRST_JOB) -> None:
    if verdict is not None:
        out = "" if job == FIRST_JOB else "/redo-1"
        world.put(f"{BASE}{out}/reproduction.json", _report(verdict))
    if how == "lost":  # 計算機が消えた（終了コードなし）
        world.machines.gone(job)
    elif how == "failed":  # 計算機の係の失敗
        _done(world, job, status="failed", failures=("incomplete_run",))
    else:
        _done(world, job, int(how), timed_out=how == "124")


@pytest.mark.parametrize("how", ["6", "1", "2", "lost", "failed"])
@pytest.mark.parametrize("verdict", [ENV, RESULT, "MANIFEST_TAMPERED", "RUN_ID_MISMATCH"])
def test_a_verdict_in_the_store_stops_the_aws_card_without_a_retry(
    tmp_path: Path, how: str, verdict: str
) -> None:
    """行 3〜5・8a・9・11。"""
    world = _aws(tmp_path)
    _aws_end(world, how, verdict)
    for _ in range(3):
        world.rig.step()
    card = world.rig.card(CARD_ID)
    reason = "REPRO_ENV_MISMATCH" if verdict == ENV else "REPRO_MISMATCH"
    assert world.reasons() == [reason]
    assert card["repro"] == (None if verdict == ENV else "MISMATCH")
    assert card["reasons"][0]["variant"] == (REPRO_REDO if verdict == ENV else None)
    assert _launched_jobs(world) == [FIRST_JOB] and card["reservations"] == []
    body = world.rig.world.issue_for(reason).body
    assert verdict in body and f"{BASE}/reproduction.json" in body
    assert ("\n3. " in body) is (verdict == ENV)


@pytest.mark.parametrize("how", ["1", "lost", "failed"])
@pytest.mark.parametrize("verdict", UNREADABLE)
def test_an_aws_end_without_a_result_is_retried_once(
    tmp_path: Path, how: str, verdict: str | None
) -> None:
    """行 8b・10・11。やり直しは、前の報告が残っていれば新しいフォルダに書く。"""
    world = _aws(tmp_path)
    _aws_end(world, how, verdict)
    for _ in range(2):
        world.rig.step()
    assert _launched_jobs(world) == [FIRST_JOB, SECOND_JOB] and world.reasons() == []
    argv = [str(part) for part in world.job(SECOND_JOB)["argv"]]  # type: ignore[attr-defined]
    out = _option(argv, "--out")
    assert out == (f"{{out}}/{BASE}" if verdict is None else f"{{out}}/{BASE}/redo-1")
    if verdict is None:
        _aws_end(world, how, None, SECOND_JOB)
    else:
        _aws_end(world, how, verdict, SECOND_JOB)
    for _ in range(3):
        world.rig.step()
    assert world.reasons() == ["TOOL_FAILURE"] and world.rig.card(CARD_ID)["repro"] is None
    assert _launched_jobs(world) == [FIRST_JOB, SECOND_JOB]


@pytest.mark.parametrize("verdict", UNREADABLE)
def test_an_aws_exit_code_six_without_a_verdict_is_a_mismatch(
    tmp_path: Path, verdict: str | None
) -> None:
    world = _aws(tmp_path)
    _aws_end(world, "6", verdict)
    world.rig.step()
    assert world.rig.card(CARD_ID)["repro"] == "MISMATCH"
    assert world.reasons() == ["REPRO_MISMATCH"]


def test_a_timed_out_aws_reproduction_is_a_mismatch_without_reading_the_report(
    tmp_path: Path,
) -> None:
    """行 7（決定 10）: 環境違いの報告が残っていても読まない。"""
    world = _aws(tmp_path)
    _aws_end(world, "124", ENV)
    world.rig.step()
    assert world.rig.card(CARD_ID)["repro"] == "MISMATCH"
    assert world.reasons() == ["REPRO_MISMATCH"]
    assert "時間の上限" in world.rig.world.issue_for("REPRO_MISMATCH").body


def test_an_aws_lock_refusal_waits(tmp_path: Path) -> None:
    world = _aws(tmp_path)
    _aws_end(world, "10", RESULT)  # 残った報告は読まない
    world.rig.step()
    card = world.rig.card(CARD_ID)
    assert card["repro"] is None and world.reasons() == []
    assert card["reservations"] == ["reproduce"] and card["checks"]["repro_retry_after"]


def test_a_place_conflict_does_not_read_the_report(tmp_path: Path) -> None:
    """行 14: 置き先の食い違いの止まりは今のまま。残った報告の不一致を重ねない。"""
    world = _aws(tmp_path)
    world.put(f"{BASE}/reproduction.json", _report(RESULT))
    world.put(
        f"jobs/{FIRST_JOB}/done.json",
        _done_bytes(FIRST_JOB, 6, False, ("RUN_ARTIFACT_CONFLICT",)),
    )
    world.machines.gone(FIRST_JOB)
    world.rig.step()
    assert world.reasons() == ["RUN_ARTIFACT_CONFLICT"]
    assert world.rig.card(CARD_ID)["repro"] is None


def test_an_unreachable_store_keeps_the_running_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """報告を読み終えるまで「実行中」の印を消さず、不一致とも数えない（D56 §5.3）。"""
    from tools.ops.research_runner.store import S3Store, StoreUnavailable

    world = _aws(tmp_path)
    _aws_end(world, "6", ENV)
    original = S3Store.read

    def read(self: S3Store, key: str) -> bytes | None:
        if key.endswith("reproduction.json"):
            raise StoreUnavailable("偽物: 届かない")
        return original(self, key)

    with monkeypatch.context() as patch:
        patch.setattr(S3Store, "read", read)
        for _ in range(2):
            world.rig.step()
        card = world.rig.card(CARD_ID)
        assert "reproduce" in card["procs"] and card["repro"] is None and world.reasons() == []
    world.rig.step()
    assert world.reasons() == ["REPRO_ENV_MISMATCH"]


# --- 止まりの問いの issue を書けないとき（行 3〜13。起動し直さず、書けるまで待つ） -----


def _steps_without_issues(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, steps: int, check: Callable[[], None]
) -> None:
    """issue を作れないまま `steps` 歩進め、1 歩ごとに `check` で見る。"""

    def refuse(self: FakeGitHub, **_: Any) -> int:
        raise ToolFailure("偽物: 作れない")

    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "create_issue", refuse)
        for _ in range(steps):
            rig.step()
            check()


def _asked_once(rig: Rig, reason: str, repro: str | None) -> None:
    """書けるようになった後: 問いは 1 つだけで、`repro` は表どおり。ツールの失敗にも数えない。"""
    for _ in range(3):
        rig.step()
        card = rig.card(CARD_ID)
        assert [item["reason"] for item in card["reasons"]] == [reason]
        assert card["repro"] == repro
        assert "reproduce" not in card["procs"] and card["reservations"] == []
    lines = rig.paths.events_path.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["kind"] for line in lines].count("stop_new") == 1
    (issue,) = (item for item in rig.world.issues.values() if "止まった" in item.title)
    assert reason in issue.title and "TOOL_FAILURE" not in card["retries"]


#: 行 3〜6・8a・9 の終わり方（終了コード、報告の判定、止まりの理由、`repro`）。
STOPPED_ENDS = [
    (6, ENV, "REPRO_ENV_MISMATCH", None),
    (6, RESULT, "REPRO_MISMATCH", "MISMATCH"),
    (6, "MANIFEST_TAMPERED", "REPRO_MISMATCH", "MISMATCH"),
    (6, "RUN_ID_MISMATCH", "REPRO_MISMATCH", "MISMATCH"),
    (6, None, "REPRO_MISMATCH", "MISMATCH"),
    (1, ENV, "REPRO_ENV_MISMATCH", None),
    (1, RESULT, "REPRO_MISMATCH", "MISMATCH"),
    (None, ENV, "REPRO_ENV_MISMATCH", None),
    (None, RESULT, "REPRO_MISMATCH", "MISMATCH"),
]


@pytest.mark.parametrize("steps", [1, 2, 4])
@pytest.mark.parametrize(("code", "verdict", "reason", "repro"), STOPPED_ENDS)
def test_a_mac_stop_waits_for_its_issue_without_a_relaunch(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
    code: int | None,
    verdict: str | None,
    reason: str,
    repro: str | None,
    steps: int,
) -> None:
    _wanted(rig)
    rig.step()
    _end(rig, code, verdict)

    def waiting() -> None:
        card = rig.card(CARD_ID)
        assert "reproduce" in card["procs"] and card["reservations"] == []
        assert card["repro"] is None and card["reasons"] == [] and len(_spawns(rig)) == 1

    _steps_without_issues(rig, monkeypatch, steps, waiting)
    _asked_once(rig, reason, repro)
    assert len(_spawns(rig)) == 1


@pytest.mark.parametrize("steps", [1, 2, 4])
@pytest.mark.parametrize(("code", "verdict"), [(1, None), (2, "REPRODUCED"), (None, None)])
def test_a_second_lost_mac_reproduction_waits_for_its_issue(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, code: int | None, verdict: str | None, steps: int
) -> None:
    """行 8b・10 の 2 回目。"""
    _wanted(rig)
    rig.step()
    _end(rig, code, verdict)
    rig.step()
    assert len(_spawns(rig)) == 2
    _end(rig, code, verdict)

    def waiting() -> None:
        card = rig.card(CARD_ID)
        assert "reproduce" in card["procs"] and card["reservations"] == []
        assert card["reasons"] == [] and len(_spawns(rig)) == 2

    _steps_without_issues(rig, monkeypatch, steps, waiting)
    _asked_once(rig, "TOOL_FAILURE", None)
    assert len(_spawns(rig)) == 2


@pytest.mark.parametrize("steps", [1, 2])
@pytest.mark.parametrize(("code", "verdict", "reason", "repro"), STOPPED_ENDS[:2])
def test_a_stop_during_the_next_run_waits_for_its_issue(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
    code: int,
    verdict: str,
    reason: str,
    repro: str | None,
    steps: int,
) -> None:
    """次の版の計算中（C4。段が変わらない間）も同じ。計算は続く。"""
    _second_run_and_reproduction(rig)
    _end(rig, code, verdict)

    def waiting() -> None:
        card = rig.card(CARD_ID)
        assert card["phase"] == "C4" and card["reasons"] == [] and card["repro"] is None
        assert "reproduce" in card["procs"] and card["reservations"] == []
        assert len(_spawns(rig)) == 1

    _steps_without_issues(rig, monkeypatch, steps, waiting)
    _asked_once(rig, reason, repro)
    assert rig.card(CARD_ID)["phase"] == "C4" and len(_spawns(rig)) == 1


@pytest.mark.parametrize("steps", [1, 2, 4])
@pytest.mark.parametrize("how", ["dirty", "code", "checkout", "missing"])
def test_a_stop_before_the_launch_waits_for_its_issue(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, how: str, steps: int
) -> None:
    """行 12・13（13 は 2 回目）: 予約を残し、次の 1 歩で確かめ直して止める。"""
    _wanted(rig)
    if how == "checkout":
        rig.world.repro_checkout_error = "偽物: 作業木を作れない"
    else:
        _origin(rig, None if how == "missing" else _break_origin(rig, how)[0])
    lost = how in {"checkout", "missing"}
    if lost:
        rig.step()  # 1 回目はやり直し

    def waiting() -> None:
        card = rig.card(CARD_ID)
        assert card["reservations"] == ["reproduce"] and card["reasons"] == []
        assert card["repro"] is None and not _spawns(rig)

    _steps_without_issues(rig, monkeypatch, steps, waiting)
    _asked_once(rig, "TOOL_FAILURE" if lost else "REPRO_ENV_MISMATCH", None)
    assert not _spawns(rig)


def test_an_unwritten_stop_does_not_hold_the_launch_of_the_other_cards(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """行 12 の問いを書けなくても、同じ 1 歩で後に並ぶカードの起動を止めない。"""
    _wanted(rig)
    _origin(rig, _break_origin(rig, "dirty")[0])
    experiment = "c_other_gbpusd"
    _put_card(rig, OTHER, "C7", None, experiment=experiment, reservations=["reproduce"])
    path = rig.paths.version_dir(experiment, 1) / OUTCOME_FILE
    path.parent.mkdir(parents=True)
    path.write_bytes(origin_outcome(rig.world.main))
    _steps_without_issues(rig, monkeypatch, 1, lambda: None)
    (launched,) = _spawns(rig)
    assert experiment in _option(launched["command"], "--experiment-dir")


def test_an_unwritten_stop_keeps_the_mac_slots(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """待つ間は、終わった再現が Mac の枠を持ったまま（D56 §0.9 の 9）。書けた 1 歩で空く。"""
    _wanted(rig)
    rig.step()
    assert rig.card(CARD_ID)["procs"]["reproduce"]["slots"] == 2
    _end(rig, 6, ENV)
    _mac_card_for_review(rig, OTHER)

    def waiting() -> None:
        assert not [key for key in rig.procs.spawned if key.startswith("review:")]

    _steps_without_issues(rig, monkeypatch, 3, waiting)
    rig.step()
    assert [key for key in rig.procs.spawned if key.startswith("review:")]


#: AWS の行 3〜7・8a・9・11 の終わり方。
AWS_STOPPED_ENDS = [
    ("6", ENV, "REPRO_ENV_MISMATCH", None),
    ("6", RESULT, "REPRO_MISMATCH", "MISMATCH"),
    ("6", "MANIFEST_TAMPERED", "REPRO_MISMATCH", "MISMATCH"),
    ("6", None, "REPRO_MISMATCH", "MISMATCH"),
    ("124", None, "REPRO_MISMATCH", "MISMATCH"),
    ("1", ENV, "REPRO_ENV_MISMATCH", None),
    ("1", RESULT, "REPRO_MISMATCH", "MISMATCH"),
    ("lost", ENV, "REPRO_ENV_MISMATCH", None),
    ("lost", RESULT, "REPRO_MISMATCH", "MISMATCH"),
    ("failed", ENV, "REPRO_ENV_MISMATCH", None),
    ("failed", RESULT, "REPRO_MISMATCH", "MISMATCH"),
]


@pytest.mark.parametrize("steps", [1, 2, 4])
@pytest.mark.parametrize(("how", "verdict", "reason", "repro"), AWS_STOPPED_ENDS)
def test_an_aws_stop_waits_for_its_issue_without_a_relaunch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    verdict: str | None,
    reason: str,
    repro: str | None,
    steps: int,
) -> None:
    world = _aws(tmp_path)
    _aws_end(world, how, verdict)

    def waiting() -> None:
        card = world.rig.card(CARD_ID)
        assert "reproduce" in card["procs"] and card["reservations"] == []
        assert card["repro"] is None and card["reasons"] == []
        assert _launched_jobs(world) == [FIRST_JOB]
        assert world.job(FIRST_JOB)["state"] == "J5"  # 待つ間、計算機の台数には数えない

    _steps_without_issues(world.rig, monkeypatch, steps, waiting)
    _asked_once(world.rig, reason, repro)
    assert _launched_jobs(world) == [FIRST_JOB]
    if how == "failed":
        assert "計算機の係が結果を上げきれずに" in world.rig.world.issue_for(reason).body


@pytest.mark.parametrize("steps", [1, 2, 4])
@pytest.mark.parametrize("how", ["1", "lost", "failed"])
def test_a_second_lost_aws_reproduction_waits_for_its_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, steps: int
) -> None:
    """行 8b・10・11 の 2 回目。"""
    world = _aws(tmp_path)
    _aws_end(world, how, None)
    for _ in range(2):
        world.rig.step()
    assert _launched_jobs(world) == [FIRST_JOB, SECOND_JOB]
    _aws_end(world, how, None, SECOND_JOB)

    def waiting() -> None:
        card = world.rig.card(CARD_ID)
        assert "reproduce" in card["procs"] and card["reservations"] == []
        assert card["reasons"] == [] and world.job(SECOND_JOB)["state"] == "J5"

    _steps_without_issues(world.rig, monkeypatch, steps, waiting)
    _asked_once(world.rig, "TOOL_FAILURE", None)
    assert _launched_jobs(world) == [FIRST_JOB, SECOND_JOB]


@pytest.mark.parametrize("steps", [1, 2, 4])
@pytest.mark.parametrize("how", ["dirty", "floor", "broken"])
def test_an_aws_stop_before_the_launch_waits_for_its_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, steps: int
) -> None:
    """行 12・13（13 は 2 回目）。計算機は起こさない。"""
    world = _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    main = world.rig.world.main
    if how == "floor":
        world.rig.world.before_repro_floor.add(main)
    raw = {"dirty": origin_outcome(main, git_dirty=True), "floor": origin_outcome(main)}
    world.put(f"runs/experiments/{EXPERIMENT}/v1/{OUTCOME_FILE}", raw.get(how, b"{"))
    if how == "broken":
        world.rig.step()  # 1 回目はやり直し

    def waiting() -> None:
        card = world.rig.card(CARD_ID)
        assert card["reservations"] == ["reproduce"] and card["reasons"] == []
        assert _launched_jobs(world) == []

    _steps_without_issues(world.rig, monkeypatch, steps, waiting)
    _asked_once(world.rig, "TOOL_FAILURE" if how == "broken" else "REPRO_ENV_MISMATCH", None)
    assert _launched_jobs(world) == []


@pytest.mark.parametrize("steps", [1, 2])
@pytest.mark.parametrize(
    ("verdict", "reason", "repro"),
    [(ENV, "REPRO_ENV_MISMATCH", None), (RESULT, "REPRO_MISMATCH", "MISMATCH")],
)
def test_taking_the_first_result_is_redone_when_its_issue_cannot_be_written(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    verdict: str,
    reason: str,
    repro: str | None,
    steps: int,
) -> None:
    """答え 3: 新しい問いを書けなければ、その 1 歩は状態を保存せずに終わり、次の 1 歩で同じ答えを
    当て直す（今のまま）。"""
    world = _conflict_stop(tmp_path, exit_code=6)
    world.put(f"{BASE}/reproduction.json", _report(verdict))
    _answer(world, "3")
    before = world.rig.card(CARD_ID)

    def refuse(self: FakeGitHub, **_: Any) -> int:
        raise ToolFailure("偽物: 作れない")

    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "create_issue", refuse)
        for _ in range(steps):
            with pytest.raises(ToolFailure):
                world.rig.step()
            assert world.rig.card(CARD_ID) == before
    for _ in range(3):
        world.rig.step()
    card = world.rig.card(CARD_ID)
    assert world.reasons() == [reason] and card["repro"] == repro
    assert "repro_wanted" not in card["checks"] and card["reservations"] == []
    assert _launched_jobs(world) == [FIRST_JOB] and len(world.rig.world.open_issues()) == 1


@pytest.mark.parametrize("steps", [1, 2])
def test_a_failed_report_job_waits_for_its_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, steps: int
) -> None:
    """関門のレポートの係の失敗（2 回目）も、問いを書けるまで仕事を起こし直さない。"""
    world = _aws_card(tmp_path, "C9")
    world.rig.step()
    first = f"{CARD_ID}-report-v1-a1"
    _done(world, first, status="failed", failures=("incomplete_run",))
    for _ in range(2):
        world.rig.step()
    second = f"{CARD_ID}-report-v1-a2"
    launched = _launched_jobs(world)
    assert second in launched and world.reasons() == []
    _done(world, second, status="failed", failures=("incomplete_run",))
    _steps_without_issues(world.rig, monkeypatch, 1, lambda: None)
    for _ in range(steps):
        world.rig.step()
    assert world.reasons() == ["TOOL_FAILURE"] and _launched_jobs(world) == launched


# --- 終わった Mac のカード（決定 11） -----


#: 終わったカードの再現の終わり方（終了コード・報告・記録・知らせの言葉。行 3〜6・8a・8b・9・10）。
FINISHED_ENDS = [
    (6, ENV, None, "環境が違い、実行できなかった（未記録のまま）"),
    (1, ENV, None, "環境が違い、実行できなかった（未記録のまま）"),
    (6, RESULT, "MISMATCH", "結果が一致しない（「不一致」と記録）"),
    (6, "MANIFEST_TAMPERED", "MISMATCH", "結果が一致しない（「不一致」と記録）"),
    (6, "RUN_ID_MISMATCH", "MISMATCH", "結果が一致しない（「不一致」と記録）"),
    (6, None, "MISMATCH", "結果が一致しない（「不一致」と記録）"),
    (2, RESULT, "MISMATCH", "結果が一致しない（「不一致」と記録）"),
    (1, None, None, "コマンドが失敗した（未記録のまま）"),
    (2, "REPRODUCED", None, "コマンドが失敗した（未記録のまま）"),
    (None, RESULT, None, "途中で消えた（未記録のまま）"),
    (None, None, None, "途中で消えた（未記録のまま）"),
]


@pytest.mark.parametrize(("code", "verdict", "repro", "said"), FINISHED_ENDS)
def test_the_end_of_a_finished_cards_reproduction(
    rig: Rig, code: int | None, verdict: str | None, repro: str | None, said: str
) -> None:
    _wanted(rig, "C14")
    rig.step()
    assert len(_spawns(rig)) == 1 and rig.world.repro_trees  # 元のコミットの worktree で実行される
    _end(rig, code, verdict)
    for _ in range(3):
        rig.step()
    card = rig.card(CARD_ID)
    assert card["repro"] == repro and card["phase"] == "C14" and _reasons(rig) == []
    assert "reproduce" not in card["procs"] and card["reservations"] == []
    assert len(_spawns(rig)) == 1  # やり直さない
    (issue,) = _notices(rig)
    line = issue.body.strip().splitlines()[-1]
    assert said in line and "終了コード" not in line and not issue.comments
    assert not _tree(rig).exists()


@pytest.mark.parametrize("how", [*CHECKS, "missing", "checkout"])
def test_a_finished_cards_reproduction_that_does_not_launch_is_noticed(rig: Rig, how: str) -> None:
    """行 12・13: 止めて問わず、やり直さず、予約を外して知らせる。"""
    _wanted(rig, "C14")
    if how == "checkout":
        rig.world.repro_checkout_error = "偽物: 作業木を作れない"
    else:
        _origin(rig, None if how == "missing" else _break_origin(rig, how)[0])
    for _ in range(3):
        rig.step()
    card = rig.card(CARD_ID)
    assert card["repro"] is None and card["phase"] == "C14" and _reasons(rig) == []
    assert card["reservations"] == [] and not _spawns(rig)
    (issue,) = _notices(rig)
    assert "起動の前に止まり、実行しなかった（未記録のまま）" in issue.body
    assert not issue.comments


def test_the_reservation_stays_until_the_notice_can_be_written(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _wanted(rig, "C14")
    _origin(rig, None)

    def refuse(self: FakeGitHub, **_: Any) -> int:
        raise ToolFailure("偽物: 作れない")

    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "create_issue", refuse)
        rig.step()
    assert rig.card(CARD_ID)["reservations"] == ["reproduce"]
    rig.step()
    assert rig.card(CARD_ID)["reservations"] == [] and len(_notices(rig)) == 1


# --- 終わりの PR（done）が開いている間の終わったカード（読み方は同じ） -----


def _done_pr(rig: Rig) -> int:
    """終わりの PR を、必須の検査が終わらないまま開いておく（カードは 1 歩のカードの段を通る）。"""
    branch = f"runner/done-{CARD_ID}"
    rig.world.branches[branch] = rig.world.derive(rig.world.main, {"done.txt": b"done"})
    number = rig.world.open_pr(branch, f"[runner] {branch}", "本文")
    rig.world.prs[number].required = tuple(
        (name, RequiredCheck.PENDING) for name in REQUIRED_CHECKS
    )
    store = StateStore(rig.paths.state_dir)
    card = store.load_card(CARD_ID)
    card.pr = {"kind": "done", "version": 2, "number": number}
    store.save_card(card)
    return number


def _pass_checks(rig: Rig, number: int) -> None:
    """必須の検査が合格した後、PR が今までどおり merge され、カードから外れる。"""
    assert rig.world.prs[number].state is PrState.OPEN
    assert rig.card(CARD_ID)["pr"]["number"] == number
    rig.world.prs[number].required = None
    for _ in range(2):
        rig.step()
    assert rig.world.prs[number].state is PrState.MERGED
    assert [call[0] for call in rig.world.merge_calls].count(number) == 1
    card = rig.card(CARD_ID)
    assert card["pr"] is None and card["phase"] == "C14" and _reasons(rig) == []


@pytest.mark.parametrize(("code", "verdict", "repro", "said"), FINISHED_ENDS)
def test_an_open_done_pr_does_not_change_how_the_end_is_read(
    rig: Rig, code: int | None, verdict: str | None, repro: str | None, said: str
) -> None:
    _wanted(rig, "C14")
    rig.step()
    number = _done_pr(rig)
    _end(rig, code, verdict)
    for _ in range(3):
        rig.step()
    card = rig.card(CARD_ID)
    assert card["repro"] == repro and card["phase"] == "C14" and _reasons(rig) == []
    assert "reproduce" not in card["procs"] and card["reservations"] == []
    assert len(_spawns(rig)) == 1  # やり直さない
    (issue,) = _notices(rig)
    assert said in issue.body.strip().splitlines()[-1] and not issue.comments
    _pass_checks(rig, number)
    assert len(_notices(rig)) == 1 and not issue.comments and len(_spawns(rig)) == 1


def test_a_match_is_recorded_while_the_done_pr_is_open(rig: Rig) -> None:
    """行 1。"""
    _wanted(rig, "C14")
    rig.step()
    number = _done_pr(rig)
    _end(rig, 0, "REPRODUCED")
    rig.step()
    card = rig.card(CARD_ID)
    assert card["repro"] == "MATCH" and card["phase"] == "C14" and "reproduce" not in card["procs"]
    assert _notices(rig) == []
    _pass_checks(rig, number)


def test_a_lock_refusal_waits_while_the_done_pr_is_open(rig: Rig) -> None:
    """行 2。"""
    _wanted(rig, "C14")
    rig.step()
    number = _done_pr(rig)
    _end(rig, 10, RESULT)
    rig.step()
    card = rig.card(CARD_ID)
    assert card["repro"] is None and card["phase"] == "C14" and _reasons(rig) == []
    assert card["reservations"] == ["reproduce"] and card["checks"]["repro_retry_after"]
    assert _notices(rig) == []
    _pass_checks(rig, number)


def test_a_running_reproduction_does_not_hold_the_done_pr(rig: Rig) -> None:
    _wanted(rig, "C14")
    rig.step()
    _pass_checks(rig, _done_pr(rig))
    assert "reproduce" in rig.card(CARD_ID)["procs"]


# --- 別の理由で止まっている間の終わったカード（D56 §0.8 の実装の要決定 1） -----


def _context(rig: Rig) -> Any:
    from tools.ops.research_runner.runner import _Context

    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    return _Context(
        state=state,
        cards={CARD_ID: store.load_card(CARD_ID)},
        now=rig.clock.now(),
        origin=rig.world.main,
    )


def _stop(rig: Rig, identifier: str = "TOOL_FAILURE", **fields: Any) -> dict[str, Any]:
    """カードを再現と関わりのない理由で止める（本物の `_stop_card`）。`fields` は状態の上書き。"""
    ctx = _context(rig)
    card = ctx.cards[CARD_ID]
    rig.runner()._stop_card(ctx, card, identifier, "再現と関わりのない止まり")
    for key, value in fields.items():
        setattr(card, key, value)
    store = StateStore(rig.paths.state_dir)
    store.save_card(card)
    store.save_global(ctx.state)
    return _stop_marks(rig)


def _stop_marks(rig: Rig) -> dict[str, Any]:
    """止まりの理由（issue の番号を含む）・段・戻り先。"""
    card = rig.card(CARD_ID)
    return {key: card[key] for key in ("reasons", "phase", "return_phase", "resume_to")}


@pytest.mark.parametrize(("code", "verdict", "repro", "said"), FINISHED_ENDS)
def test_a_stopped_finished_card_is_read_as_a_finished_card(
    rig: Rig, code: int | None, verdict: str | None, repro: str | None, said: str
) -> None:
    """2 つ目の問いを立てず、最初の問い・段・戻り先を変えない。答えの後は C14 に戻り、終わりの
    PR が進む。"""
    _wanted(rig, "C14")
    rig.step()
    number = _done_pr(rig)
    marks = _stop(rig)
    assert marks["phase"] == "C13" and marks["return_phase"] == "C14"
    _end(rig, code, verdict)
    for _ in range(3):
        rig.step()
    card = rig.card(CARD_ID)
    assert _stop_marks(rig) == marks and card["repro"] == repro
    assert "reproduce" not in card["procs"] and card["reservations"] == []
    assert len(_spawns(rig)) == 1
    (notice,) = _notices(rig)
    assert said in notice.body.strip().splitlines()[-1] and not notice.comments
    first = rig.world.issue_for("TOOL_FAILURE")
    assert first.number == marks["reasons"][0]["issue"] and not first.comments
    rig.world.answer(first.number, "1")
    rig.step()
    assert first.closed and rig.card(CARD_ID)["phase"] == "C14"
    _pass_checks(rig, number)
    assert len(_notices(rig)) == 1 and not notice.comments and len(_spawns(rig)) == 1


def test_a_match_of_a_stopped_finished_card_is_recorded(rig: Rig) -> None:
    """行 1。"""
    _wanted(rig, "C14")
    rig.step()
    marks = _stop(rig)
    _end(rig, 0, "REPRODUCED")
    rig.step()
    assert rig.card(CARD_ID)["repro"] == "MATCH" and _stop_marks(rig) == marks
    assert _notices(rig) == []


def test_a_lock_refusal_of_a_stopped_finished_card_waits_for_the_answer(rig: Rig) -> None:
    """行 2: 予約に戻し、止まりが外れて 15 分が過ぎた後に起動し直す。"""
    _wanted(rig, "C14")
    rig.step()
    marks = _stop(rig)
    _end(rig, 10, RESULT)
    for _ in range(5):
        rig.step()
    card = rig.card(CARD_ID)
    assert card["repro"] is None and _stop_marks(rig) == marks and _notices(rig) == []
    assert card["reservations"] == ["reproduce"] and len(_spawns(rig)) == 1
    rig.world.answer(rig.world.issue_for("TOOL_FAILURE").number, "1")
    rig.step()
    assert rig.card(CARD_ID)["phase"] == "C14" and len(_spawns(rig)) == 2


@pytest.mark.parametrize("how", ["dirty", "missing", "checkout"])
def test_a_stopped_finished_card_is_checked_only_after_the_answer(rig: Rig, how: str) -> None:
    """行 12・13: 止まっている間は起動も検査もせず、C14 に戻った後に知らせる。"""
    _wanted(rig, "C14")
    marks = _stop(rig)
    if how == "checkout":
        rig.world.repro_checkout_error = "偽物: 作業木を作れない"
    else:
        _origin(rig, None if how == "missing" else _break_origin(rig, how)[0])
    for _ in range(2):
        rig.step()
    assert _stop_marks(rig) == marks and _notices(rig) == [] and not _spawns(rig)
    assert rig.card(CARD_ID)["reservations"] == ["reproduce"]
    rig.world.answer(rig.world.issue_for("TOOL_FAILURE").number, "1")
    for _ in range(2):
        rig.step()
    card = rig.card(CARD_ID)
    assert card["phase"] == "C14" and _reasons(rig) == [] and card["reservations"] == []
    assert len(_notices(rig)) == 1 and not _spawns(rig)


def test_a_failed_done_pr_keeps_one_question(rig: Rig) -> None:
    """本物の道: 終わりの PR の検査が 2 回落ちて止まっている間に、再現が環境違いで終わる。
    PR が直されて merge されれば、今までどおり自動で外れて C14 に戻る。"""
    _wanted(rig, "C14")
    rig.step()
    number = _done_pr(rig)
    pr = rig.world.prs[number]
    pr.required, pr.forced_fail = None, 9
    for _ in range(3):
        rig.step()
    marks = _stop_marks(rig)
    assert _reasons(rig) == ["CI_FAILED"] and marks["return_phase"] == "C14"
    _end(rig, 6, ENV)
    for _ in range(2):
        rig.step()
    assert _stop_marks(rig) == marks and len(_notices(rig)) == 1
    pr.forced_fail = 0
    for _ in range(3):
        rig.step()
    card = rig.card(CARD_ID)
    assert pr.state is PrState.MERGED and card["pr"] is None
    assert card["phase"] == "C14" and _reasons(rig) == [] and card["repro"] is None


def test_a_second_stop_keeps_the_finished_reading(rig: Rig) -> None:
    """停止が重なっても戻り先は最初の段のまま。"""
    _wanted(rig, "C14")
    rig.step()
    _stop(rig)
    marks = _stop(rig, "AMBIGUOUS_RULE")
    assert marks["return_phase"] == "C14" and len(marks["reasons"]) == 2
    _end(rig, 6, RESULT)
    rig.step()
    assert _stop_marks(rig) == marks and rig.card(CARD_ID)["repro"] == "MISMATCH"
    assert len(_notices(rig)) == 1


@pytest.mark.parametrize(
    ("phase", "fields", "finished"),
    [
        ("C14", {}, True),
        ("C7", {}, False),
        ("C4", {}, False),
        ("C13", {"return_phase": "C14"}, True),
        ("C13", {"return_phase": "C7"}, False),
        ("C13", {"return_phase": None}, True),  # 戻り先が無ければ C14 に戻る（`_release_card`）
        ("C13", {"return_phase": "C6", "resume_to": "C14"}, True),
        ("C13", {"return_phase": "C14", "resume_to": "C7"}, False),
    ],
)
def test_a_card_is_finished_when_its_stop_releases_to_the_end(
    rig: Rig, phase: str, fields: dict[str, Any], finished: bool
) -> None:
    """判定は、止まりが本当に外れたときの段と同じ（`_release_card` と 1 つの関数を使う）。"""
    from tools.ops.research_runner.runner import _finished

    _inject(rig, phase, repro=None, **fields)
    if phase != "C13":
        assert _finished(StateStore(rig.paths.state_dir).load_card(CARD_ID)) is finished
        return
    _stop(rig)
    ctx = _context(rig)
    card = ctx.cards[CARD_ID]
    assert _finished(card) is finished
    rig.runner()._release_card(ctx, card, "TOOL_FAILURE")
    assert (card.phase == "C14") is finished


@pytest.mark.parametrize("fields", [{}, {"return_phase": "C14", "resume_to": "C7"}])
def test_a_stopped_card_in_progress_is_read_as_before(rig: Rig, fields: dict[str, Any]) -> None:
    """戻り先が C14 でない停止中のカードは、今までどおり 2 つ目の理由を足し、知らせは書かない。"""
    _wanted(rig)
    rig.step()
    _stop(rig, **fields)
    _end(rig, 6, ENV)
    rig.step()
    assert _reasons(rig) == ["TOOL_FAILURE", "REPRO_ENV_MISMATCH"]
    assert rig.card(CARD_ID)["phase"] == "C13" and _notices(rig) == []


def test_ending_a_stopped_finished_card_asks_nothing_more(rig: Rig) -> None:
    """「このカードを終える」の途中で再現が不一致の報告を残して消えても、2 つ目の問いを立てず、
    知らせを 1 回だけ書く。"""
    _wanted(rig, "C14")
    rig.step()
    _stop(rig)
    _end(rig, None, RESULT)
    rig.world.answer(rig.world.issue_for("TOOL_FAILURE").number, "2")
    for _ in range(3):
        rig.step()
    card = rig.card(CARD_ID)
    assert card["phase"] == "C14" and card["ending"] is None and _reasons(rig) == []
    assert card["repro"] is None and card["procs"] == {} and len(_spawns(rig)) == 1
    assert [issue.title for issue in rig.world.open_issues() if "REPRO_" in issue.title] == []
    (notice,) = _notices(rig)
    assert "途中で消えた（未記録のまま）" in notice.body and not notice.comments


# --- 終わったカードの再現の終わりと「このカードを終える」が重なる -----


def _asked(rig: Rig) -> list[Any]:
    """人間に問うた issue（知らせを除く。閉じた物も含む）。"""
    return [item for item in rig.world.issues.values() if item.title != REPRO_NOTICE_TITLE]


def _ended(rig: Rig, old: int | None) -> None:
    """「終える」が最後まで進んだ: C14・元の終わり方の理由のまま（棄却されたカード。D33 §3.9 の
    行 3）・問いなし・印なし・予約なし。
    終わりの PR が開いていれば、閉じて作り直した物が 1 つ merge される。"""
    card = rig.card(CARD_ID)
    assert card["phase"] == "C14" and card["outcome"] == "GATE_FAILED"
    assert card["ending"] is None and _reasons(rig) == []
    assert card["procs"] == {} and card["reservations"] == [] and len(_spawns(rig)) == 1
    (first,) = _asked(rig)
    assert first.closed and " TOOL_FAILURE " in first.title
    states = {number: pr.state for number, pr in rig.world.prs.items()}
    if old is not None:
        assert states.pop(old) is PrState.CLOSED
    assert list(states.values()) == ([] if old is None else [PrState.MERGED])
    assert card["pr"] is None and not _tree(rig).exists()


def _stopped_running(rig: Rig, *, done_pr: bool) -> int | None:
    """再現が実行されている、停止中で戻り先が C14 のカード。"""
    _wanted(rig, "C14")
    rig.step()
    number = None
    if done_pr:  # 終わりの PR が開いている間、main のカードはまだ taken/ にある
        folder = "research/hypotheses"
        rig.world.put_on_main(
            {f"{folder}/done/{CARD_ID}.yaml": None, f"{folder}/taken/{CARD_ID}.yaml": RAW}
        )
        number = _done_pr(rig)
    assert _stop(rig)["return_phase"] == "C14"
    return number


def _answer_end(rig: Rig) -> None:
    rig.world.answer(rig.world.issue_for("TOOL_FAILURE").number, "2")


@pytest.mark.parametrize("done_pr", [False, True])
@pytest.mark.parametrize(
    ("code", "verdict", "repro", "said"), [*FINISHED_ENDS, (0, "REPRODUCED", "MATCH", None)]
)
def test_an_end_that_meets_the_answer_to_end_the_card_is_picked_up(
    rig: Rig,
    code: int | None,
    verdict: str | None,
    repro: str | None,
    said: str | None,
    done_pr: bool,
) -> None:
    """次の 1 歩の前に再現が終わり、人間が「終える」と答えた: 表の「終わった・Mac」の列どおりに
    記録して知らせ、「終える」は最後まで進む。"""
    number = _stopped_running(rig, done_pr=done_pr)
    _end(rig, code, verdict)
    _answer_end(rig)
    rig.step()
    assert rig.card(CARD_ID)["repro"] == repro and rig.card(CARD_ID)["phase"] == "C14"
    for _ in range(4):
        rig.step()
    assert rig.card(CARD_ID)["repro"] == repro
    _ended(rig, number)
    assert len(_notices(rig)) == (0 if said is None else 1)
    for notice in _notices(rig):
        line = notice.body.strip().splitlines()[-1]
        assert str(said) in line and "終了コード" not in line and not notice.comments


@pytest.mark.parametrize("done_pr", [False, True])
def test_a_lock_refusal_that_meets_the_answer_to_end_the_card_is_not_relaunched(
    rig: Rig, done_pr: bool
) -> None:
    """行 2: 「終える」が予約を外すので、起動し直さずに終わる（未記録・知らせなし。今のまま）。"""
    number = _stopped_running(rig, done_pr=done_pr)
    _end(rig, 10, RESULT)
    _answer_end(rig)
    for _ in range(6):
        rig.step()
    _ended(rig, number)
    assert rig.card(CARD_ID)["repro"] is None and _notices(rig) == []


@pytest.mark.parametrize("slow", [False, True])
def test_a_running_reproduction_is_still_stopped_by_the_answer_to_end_the_card(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, slow: bool
) -> None:
    """実行中の再現を「終える」が止めた物は、終わりとして拾わない（未記録・知らせなし。D56 §5.3 の
    「走っている処理を終わらせてから終わる」。今のまま）。止まるまで時間がかかっても同じ。"""
    _stopped_running(rig, done_pr=False)
    pid = int(rig.procs.by_kind("reproduce")["pid"])
    _answer_end(rig)
    if slow:
        sent: list[int] = []
        with monkeypatch.context() as patch:
            patch.setattr(rig.procs, "signal_group", lambda group, _: sent.append(group))
            rig.step()
        assert pid in sent and rig.card(CARD_ID)["ending"] == "TOOL_FAILURE"
        assert "reproduce" in rig.card(CARD_ID)["procs"]
        rig.procs.alive_pids.discard(pid)
    for _ in range(4):
        rig.step()
    _ended(rig, None)
    assert rig.card(CARD_ID)["repro"] is None and _notices(rig) == []


def test_a_result_written_before_the_stop_reaches_it_is_picked_up(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """止める合図の後でも、終了コードを書いて終わった再現は、その値で読む。"""
    _stopped_running(rig, done_pr=False)
    _answer_end(rig)
    with monkeypatch.context() as patch:
        patch.setattr(rig.procs, "signal_group", lambda *_: None)
        rig.step()
    assert _notices(rig) == []
    _end(rig, 6, RESULT)
    for _ in range(4):
        rig.step()
    _ended(rig, None)
    assert rig.card(CARD_ID)["repro"] == "MISMATCH" and len(_notices(rig)) == 1


@pytest.mark.parametrize("done_pr", [False, True])
def test_the_answer_to_end_the_card_waits_until_the_notice_can_be_written(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, done_pr: bool
) -> None:
    """知らせを書けない間は、カードを変えずに次の 1 歩でやり直す（今の決まり）。1 歩に試すのは
    1 回だけ。書けたら「終える」が最後まで進む。"""
    number = _stopped_running(rig, done_pr=done_pr)
    _end(rig, 6, RESULT)
    _answer_end(rig)
    tried: list[str] = []
    create = FakeGitHub.create_issue

    def refuse(self: FakeGitHub, **fields: Any) -> int:
        if fields["title"] != REPRO_NOTICE_TITLE:
            return create(self, **fields)
        tried.append(fields["title"])
        raise ToolFailure("偽物: 作れない")

    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "create_issue", refuse)
        for count in range(1, 6):
            rig.step()
            card = rig.card(CARD_ID)
            assert len(tried) == count and card["phase"] == "C13"
            assert card["ending"] == "TOOL_FAILURE" and _reasons(rig) == []
            assert card["repro"] is None and "reproduce" in card["procs"]
            assert number is None or rig.world.prs[number].state is PrState.OPEN
    for _ in range(4):
        rig.step()
    _ended(rig, number)
    assert rig.card(CARD_ID)["repro"] == "MISMATCH" and len(_notices(rig)) == 1


@pytest.mark.parametrize(("code", "verdict"), [(6, RESULT), (1, None), (None, None), (0, None)])
def test_ending_a_card_in_progress_is_unchanged(
    rig: Rig, code: int | None, verdict: str | None
) -> None:
    """進行中（戻り先が C14 でない）のカードには、終わったカードの知らせを書かない。"""
    _wanted(rig)
    rig.step()
    _stop(rig)
    _end(rig, code, verdict)
    _answer_end(rig)
    for _ in range(4):
        rig.step()
    assert _notices(rig) == [] and len(_spawns(rig)) == 1


# --- 書き込みの失敗の表（カードの形 × 場所 × 終わり方 × 「終える」 × 失敗の回数） -----

#: カードの形。進行中の 3 つと、終わりの 3 つ（`C13-…` は別の理由で停止中で、右が戻り先）。
IN_PROGRESS = ("C7", "C4", "C13-C7")
FINISHED = ("C13-C14", "C14-PR", "C14")
#: 終わり方（D56 §5.7 の行）。`8b`・`10`・`13` は 2 回目。`12`・`13` は起動の前。
ROW_ENDS = {"3": (6, ENV), "4": (6, RESULT), "8b": (1, None), "10": (None, None)}
ROW_REASONS = {
    "3": "REPRO_ENV_MISMATCH",
    "4": "REPRO_MISMATCH",
    "8b": "TOOL_FAILURE",
    "10": "TOOL_FAILURE",
    "12": "REPRO_ENV_MISMATCH",
    "13": "TOOL_FAILURE",
}
#: 「終える」を答えられるのは、再現と関わりのない問いが開いている形だけ（問いの無い `C7`・`C14` では
#: 答える先が無い）。`before` は再現が終わった後の最初の 1 歩の前、`after` は書けなかった 1 歩の後。
CAN_END = ("C4", "C13-C7", "C13-C14")
#: 書き込みの失敗の回数。どの 1 歩も、保存した状態のファイルから Voyager Research Engine を
#: 起こし直す（`Rig.step`）
#: ので、失敗の間の起こし直しはすべての組に入っている。0・1 回は代表の行だけで見る（396 組の全部は
#: 手元で合格を見た。残した行と読み方の分かれ目が同じで、時間が長いため）。
FAILURES = {"4": (0, 1, 2), "8b": (0, 1, 2), "12": (0, 1, 2)}
WRITE_TABLE = [
    (shape, place, row, ending, failures)
    for shape in (*IN_PROGRESS, *FINISHED)
    for place in ("mac", "aws")
    for row in ROW_REASONS
    for ending in ((None, "before", "after") if shape in CAN_END else (None,))
    for failures in FAILURES.get(row, (2,))
    if not (ending == "after" and failures == 0)
]


def _set_card(rig: Rig, **fields: Any) -> None:
    store = StateStore(rig.paths.state_dir)
    card = store.load_card(CARD_ID)
    for key, value in fields.items():
        setattr(card, key, value)
    store.save_card(card)


@pytest.mark.parametrize(("shape", "place", "row", "ending", "failures"), WRITE_TABLE)
def test_an_end_of_the_reproduction_survives_failed_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    place: str,
    row: str,
    ending: str | None,
    failures: int,
) -> None:
    """どの組も: (a) 答えの前に起動し直さない、(b) 終わりが、値も問いも知らせも無く消えない、
    (c) 書けた後に問いか知らせが 1 つだけ立つ、(d) 書けた後に「終える」・段・終わりの PR が進む。"""
    aws, going, launched = place == "aws", shape in IN_PROGRESS, row in ROW_ENDS
    phase = "C7" if going else "C14"
    fields: dict[str, Any] = {"retries": {"reproduce_lost": 1}} if going else {}
    if aws:
        if not going:
            fields |= {"outcome": "GATE_FAILED", "reservations": ["reproduce"]}
        world = _aws_card(tmp_path, phase, checks={"repro_wanted": True}, repro=None, **fields)
        rig = world.rig
    else:
        rig = make_rig(tmp_path)
        _wanted(rig, phase, **fields)
    # 版 2 の計算の終わりはこの表の外なので、計算中の段の中身だけを止めておく。
    monkeypatch.setattr(Runner, "_c4_running", lambda *_: None)

    if launched:
        rig.step()
    else:
        main = rig.world.main
        raw = origin_outcome(main, git_dirty=True) if row == "12" else b"{"
        if aws:
            world.put(f"runs/experiments/{EXPERIMENT}/v1/{OUTCOME_FILE}", raw)
        else:
            _origin(rig, raw)
        _set_card(rig, reservations=["reproduce"])
    number = None
    if shape == "C4":
        _set_card(rig, phase="C4", run={"version": 2, "slots": 1, "limit_seconds": 10**9})
    if shape == "C14-PR":
        number = _done_pr(rig)
    other = shape.startswith("C13") or (shape == "C4" and ending is not None)
    if other:
        procs = rig.card(CARD_ID)["procs"]
        # 分析役は終わった後とする（「終える」はエージェントも待つ。今のまま）
        procs.pop("worker", None)
        _set_card(rig, procs=procs)
        _stop(rig, "WORKER_FAILED")
    if launched:
        code, verdict = ROW_ENDS[row]
        if aws:
            _aws_end(world, "lost" if code is None else str(code), verdict)
        else:
            _end(rig, code, verdict)

    def launches() -> int:
        return len(_launched_jobs(world)) if aws else len(_spawns(rig))

    def answer() -> None:
        rig.world.answer(rig.world.issue_for("WORKER_FAILED").number, "2")

    def refuse(self: FakeGitHub, **_: Any) -> int:
        raise ToolFailure("偽物: 書けない")

    if ending == "before":
        answer()
    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "create_issue", refuse)
        for count in range(failures):
            rig.step()
            assert launches() == int(launched)  # (a)
            if ending == "after" and count == 0:
                answer()
    for _ in range(4):
        rig.step()
        assert launches() == int(launched)  # (a)
    if not launched and shape.startswith("C13") and ending is None:
        # 停止中は再現を起動しないので、起動の前の検査もしない。止まりが外れた後に確かめて書く。
        card = rig.card(CARD_ID)
        assert card["reservations"] == ["reproduce"] and _reasons(rig) == ["WORKER_FAILED"]
        rig.world.answer(rig.world.issue_for("WORKER_FAILED").number, "1")
        _set_card(rig, retries={"reproduce_lost": 1})  # 「やり直す」は数えを 0 に戻す
        for _ in range(3):
            rig.step()
        other = False
    if number is not None:
        _pass_checks(rig, number)  # (d) 終わりの PR

    # 何も書かないのが設計どおりの組（理由つき）。
    silent = (
        # 終わった AWS のカードの再現の終わりは拾わない（D56 §5.7 の表の下の文、実装の要決定 2）。
        (aws and not going and launched)
        # 起動の前に「終える」と答えた: 予約が外れ、検査も再現もしていない。
        or (not launched and ending is not None)
        # AWS の仕事が実行されている（と Voyager Research Engine が見ている）間の「終える」が、
        # 結果を残さず止めた。
        or (aws and going and launched and ending == "before" and row in {"8b", "10"} and failures)
    )
    card = rig.card(CARD_ID)
    asked = [
        item
        for item in rig.world.open_issues()
        if "止まった" in item.title and "WORKER_FAILED" not in item.title
    ]
    noticed = [item for item in _notices(rig) if not item.closed]
    if silent:
        assert asked == [] and noticed == [] and card["repro"] is None
    elif going:  # (b)・(c) 進行中: 表の理由の問いが 1 つ
        (issue,) = asked
        assert ROW_REASONS[row] in issue.title and noticed == []
        assert card["repro"] == ("MISMATCH" if row == "4" else None)
        assert ROW_REASONS[row] in _reasons(rig)
    else:  # (b)・(c) 終わり: 知らせが 1 行
        (notice,) = noticed
        assert asked == [] and not notice.comments
        assert card["repro"] == ("MISMATCH" if row == "4" else None)
    assert "TOOL_FAILURE" not in card["retries"]
    # (d) 段
    if ending is not None or not going:
        stopped = other and ending is None
        assert card["phase"] == ("C13" if stopped else "C14") and card["ending"] is None
    else:
        assert card["phase"] == ("C4" if shape == "C4" else "C13")
    picked = launched and not (aws and not going and ending is None)
    assert ("reproduce" in card["procs"]) is (launched and not picked)
    assert card["reservations"] == []


# --- 終わった AWS のカード（D56 §5.7 の表の下の文） -----


def _finished_aws(tmp_path: Path) -> AwsWorld:
    """棄却で終わり、再現の予約が残った AWS のカード。"""
    return _aws_card(
        tmp_path,
        "C14",
        outcome="GATE_FAILED",
        checks={"repro_wanted": True},
        reservations=["reproduce"],
        repro=None,
    )


@pytest.mark.parametrize("during", ["alone", "done-pr", "stopped"])
@pytest.mark.parametrize("how", ["0", "10", "6", "124", "1", "lost", "failed", "conflict"])
@pytest.mark.parametrize("verdict", [ENV, RESULT, None])
def test_the_end_of_a_finished_aws_cards_reproduction_is_not_picked_up(
    tmp_path: Path, how: str, verdict: str | None, during: str
) -> None:
    """どの行でも、Voyager Research Engine は終わりを拾わず、
    値を変えない（止めない・やり直さない・知らせない）。
    終わりの PR が開いている間も、別の理由で止まっている間も同じ。"""
    world = _finished_aws(tmp_path)
    world.rig.step()
    assert _launched_jobs(world) == [FIRST_JOB]
    number = None if during == "alone" else _done_pr(world.rig)
    marks = _stop(world.rig) if during == "stopped" else None
    if how == "conflict":
        world.put(
            f"jobs/{FIRST_JOB}/done.json",
            _done_bytes(FIRST_JOB, 6, False, ("RUN_ARTIFACT_CONFLICT",)),
        )
        world.machines.gone(FIRST_JOB)
    else:
        _aws_end(world, how, verdict)
    for _ in range(3):
        world.rig.step()
    if marks is not None:
        assert _stop_marks(world.rig) == marks  # 最初の問いだけが残る
        world.rig.world.answer(world.rig.world.issue_for("TOOL_FAILURE").number, "1")
        world.rig.step()
    if number is not None:
        _pass_checks(world.rig, number)
    card = world.rig.card(CARD_ID)
    assert card["repro"] is None and card["phase"] == "C14" and world.reasons() == []
    assert "reproduce" in card["procs"] and card["reservations"] == []
    assert _launched_jobs(world) == [FIRST_JOB] and _notices(world.rig) == []


@pytest.mark.parametrize("how", ["0", "10", "6", "1", "lost", "running"])
def test_the_answer_to_end_a_finished_aws_card_picks_up_nothing(tmp_path: Path, how: str) -> None:
    """「このカードを終える」と重なっても、AWS の再現の終わりは拾わない（今のまま）。"""
    world = _finished_aws(tmp_path)
    world.rig.step()
    _stop(world.rig)
    if how != "running":
        _aws_end(world, how, RESULT)
    _answer_end(world.rig)
    for _ in range(4):
        world.rig.step()
    card = world.rig.card(CARD_ID)
    assert card["phase"] == "C14" and card["ending"] is None and card["repro"] is None
    assert card["procs"] == {} and _reasons(world.rig) == [] and _notices(world.rig) == []
    assert _launched_jobs(world) == [FIRST_JOB]


@pytest.mark.parametrize("done_pr", [False, True])
@pytest.mark.parametrize("how", [*CHECKS, "floor", "missing", "broken"])
def test_a_finished_aws_cards_reproduction_that_does_not_launch_is_noticed(
    tmp_path: Path, how: str, done_pr: bool
) -> None:
    """行 12・13: Mac と同じく、計算機を起こさず、止めて問わず、予約を外して知らせる。"""
    world = _finished_aws(tmp_path)
    key = f"runs/experiments/{EXPERIMENT}/v1/{OUTCOME_FILE}"
    if how == "missing":
        del world.client.objects[key]
    elif how == "floor":
        world.rig.world.before_repro_floor.add(world.rig.world.main)
        world.put(key, origin_outcome(world.rig.world.main))
    else:
        world.put(key, b"{" if how == "broken" else _break_origin(world.rig, how)[0])
    number = _done_pr(world.rig) if done_pr else None
    for _ in range(3):
        world.rig.step()
    card = world.rig.card(CARD_ID)
    assert card["repro"] is None and card["phase"] == "C14" and world.reasons() == []
    assert card["reservations"] == [] and "reproduce" not in card["procs"]
    assert _launched_jobs(world) == []
    (issue,) = _notices(world.rig)
    assert "起動の前に止まり、実行しなかった（未記録のまま）" in issue.body and not issue.comments
    if number is not None:
        _pass_checks(world.rig, number)


# --- 「1 回目の再現の結果を採って続ける」（決定 12、仮置き 17） -----


@pytest.mark.parametrize(
    ("code", "verdict", "reasons", "repro"),
    [
        (6, ENV, ["REPRO_ENV_MISMATCH"], None),
        (1, ENV, ["REPRO_ENV_MISMATCH"], None),
        (6, RESULT, ["REPRO_MISMATCH"], "MISMATCH"),
        (6, "RUN_ID_MISMATCH", ["REPRO_MISMATCH"], "MISMATCH"),
        (2, RESULT, ["REPRO_MISMATCH"], "MISMATCH"),
        (6, None, ["REPRO_MISMATCH"], "MISMATCH"),
        (0, "REPRODUCED", [], "MATCH"),
    ],
)
def test_taking_the_first_result_reads_it_like_any_other(
    tmp_path: Path, code: int, verdict: str | None, reasons: list[str], repro: str | None
) -> None:
    world = _conflict_stop(tmp_path, exit_code=code)
    if verdict is not None:
        world.put(f"{BASE}/reproduction.json", _report(verdict))
    _answer(world, "3")
    for _ in range(2):
        world.rig.step()
    card = world.rig.card(CARD_ID)
    assert world.reasons() == reasons and card["repro"] == repro
    if reasons == ["REPRO_ENV_MISMATCH"]:
        assert card["reasons"][0]["variant"] == REPRO_REDO
    assert "repro_wanted" not in card["checks"] and card["reservations"] == []
    assert _launched_jobs(world) == [FIRST_JOB]


@pytest.mark.parametrize("verdict", UNREADABLE)
def test_a_first_result_of_a_failed_command_is_not_taken(
    tmp_path: Path, verdict: str | None
) -> None:
    world = _conflict_stop(tmp_path, exit_code=1)
    if verdict is not None:
        world.put(f"{BASE}/reproduction.json", _report(verdict))
    _answer(world, "3")
    for _ in range(3):
        world.rig.step()
    card = world.rig.card(CARD_ID)
    assert world.reasons() == ["VERSION_DIR_CONFLICT"] and card["repro"] is None
    (written,) = _runner_comments(world)  # 理由は 1 回だけ書く
    assert "コマンドの失敗で、採れる結果が無い" in written


def test_a_first_result_whose_report_cannot_be_reached_is_not_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """報告に届かなければ、当てずに理由を書く。人間がもう一度「3」と書けば当たる。"""
    from tools.ops.research_runner.store import S3Store, StoreUnavailable

    world = _conflict_stop(tmp_path, exit_code=6)
    world.put(f"{BASE}/reproduction.json", _report(ENV))
    original = S3Store.read

    def read(self: S3Store, key: str) -> bytes | None:
        if key.endswith("reproduction.json"):
            raise StoreUnavailable("偽物: 届かない")
        return original(self, key)

    _answer(world, "3")
    with monkeypatch.context() as patch:
        patch.setattr(S3Store, "read", read)
        world.rig.step()
    assert world.reasons() == ["VERSION_DIR_CONFLICT"]
    assert "研究の保存先の報告を読めない" in _runner_comments(world)[0]
    _answer(world, "3")
    world.rig.step()
    assert world.reasons() == ["REPRO_ENV_MISMATCH"]


def test_the_new_explanation_is_used_only_for_new_issues(tmp_path: Path) -> None:
    option = options_for("VERSION_DIR_CONFLICT", variant=REPRO_CONFLICT)[2]
    assert option.action is Action.TAKE_FIRST_REPRO
    assert option.label == (
        "1 回目の再現の結果を採って続ける"
        "（食い違った物の名前を確かめた後に選ぶ。計算機は起こさない）"
    )
    assert "ふつうの再現と同じ読み方で結果を記録する" in option.impact
    assert "コマンドの失敗で結果が無ければ当てず" in option.impact
    world = _conflict_stop(tmp_path)
    body = world.rig.world.issue_for("VERSION_DIR_CONFLICT").body
    assert option.impact in body
    world.rig.step()
    assert _runner_comments(world) == []  # 開いている issue には書き足さない


def test_only_the_redo_mark_adds_the_third_answer() -> None:
    for identifier in ("REPRO_ENV_MISMATCH", "REPRO_MISMATCH"):
        plain = options_for(identifier)
        assert len(plain) == 2 and options_for(identifier, variant=REPRO_ENV) == plain
        redo = options_for(identifier, variant=REPRO_REDO)
        assert redo[:2] == plain and [option.action for option in redo[2:]] == [Action.REDO_REPRO]
    for identifier in ("VERSION_DIR_CONFLICT", "TOOL_FAILURE"):  # ほかの理由には足さない
        assert options_for(identifier, variant=REPRO_REDO) == options_for(identifier)


# --- 実行用の worktree の早送り（D56 §4.2・§7.2） -----


def _ready(rig: Rig) -> bool:
    """実行用の worktree を早送りして起動の用意ができるか（`_exec_ready`）。"""
    return rig.runner()._exec_ready(_context(rig))


@pytest.mark.parametrize("phase", ["C7", "C14"])
def test_a_reproduction_in_its_own_worktree_does_not_hold_the_fast_forward(
    rig: Rig, phase: str
) -> None:
    _wanted(rig, phase)
    rig.step()
    assert len(_spawns(rig)) == 1
    main = rig.world.put_on_main({"src/odyssey_fx/new.py": b"x"})
    assert _ready(rig) and rig.world.exec_head == main


def test_an_old_reproduction_in_the_exec_worktree_holds_the_fast_forward_until_it_ends(
    rig: Rig,
) -> None:
    """この PR の前に起動した再現（worktree `runner-repro-<カード>` が無い）は、実行用の worktree で
    実行されているので、`src` が変われば終わるまで早送りしない。"""
    _wanted(rig)
    rig.step()
    _tree(rig).rmdir()
    rig.world.repro_trees.clear()
    FakeGit(rig.world).exec_fast_forward(rig.world.main)
    before = rig.world.exec_head
    main = rig.world.put_on_main({"src/odyssey_fx/new.py": b"x"})
    assert not _ready(rig) and rig.world.exec_head == before
    _end(rig, 0, None)  # 古い形の出力（`v1/`）の終わりも、同じ読み方で拾う
    rig.step()
    assert rig.card(CARD_ID)["repro"] == "MATCH"
    assert _ready(rig) and rig.world.exec_head == main


# --- worktree の片づけ（D56 §4.2） -----


def test_leftover_worktrees_are_removed_and_a_failure_is_noted(rig: Rig) -> None:
    _wanted(rig)
    parent = rig.world.exec_dir.parent
    left, other = parent / "runner-repro-h-old", parent / "agent-someone"
    left.mkdir()
    other.mkdir()
    rig.world.repro_discard_error = "偽物: 消せない"
    notes = rig.step()
    assert left.is_dir() and any(left.name in note and "消せない" in note for note in notes)
    assert _tree(rig).is_dir()  # 実行されている再現の worktree には触れない
    rig.world.repro_discard_error = None
    rig.step()
    assert not left.exists() and other.is_dir() and rig.world.exec_dir.is_dir()
    assert _tree(rig).is_dir()


# --- やり直しの出力と片づけ（D56 §6.2） -----


def _put(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_a_match_clears_the_copies_of_every_attempt_on_the_mac(rig: Rig) -> None:
    _wanted(rig)
    base = rig.world.repo / BASE
    copies = [_put(base / "runs" / "a" / "x"), _put(base / "redo-1" / "runs" / "b" / "x")]
    kept = [_put(base / "redo-1" / "reproduction.json", _report(ENV)), _put(base / "redo-1" / "n")]
    rig.step()
    out = Path(_option(_spawns(rig)[0]["command"], "--out"))
    assert out == base / "redo-2"
    copies.append(_put(out / "runs" / "c" / "x"))
    _end(rig, 0, "REPRODUCED")
    for _ in range(3):
        rig.step()
    card = rig.card(CARD_ID)
    assert card["repro"] == "MATCH" and "repro:v1" in card["checks"]["deleted_places"]
    assert not [path for path in copies if path.exists()]
    assert all(path.exists() for path in (*kept, out / "reproduction.json"))


def test_a_match_clears_the_copies_of_every_attempt_in_the_store(tmp_path: Path) -> None:
    world = _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    client: MemoryS3 = world.client
    copies = [f"{BASE}/runs/a/x", f"{BASE}/redo-1/runs/b/x", f"{BASE}/redo-2/runs/c/x"]
    kept = [f"{BASE}/reproduction.json", f"{BASE}/redo-1/reproduction.json", f"{BASE}/redo-1/n"]
    for key in (*copies[:2], *kept):
        world.put(key, _report(ENV))
    world.rig.step()
    argv = [str(part) for part in world.job(FIRST_JOB)["argv"]]  # type: ignore[attr-defined]
    assert _option(argv, "--out") == f"{{out}}/{BASE}/redo-2"
    world.put(copies[2], b"x")
    _done(world, FIRST_JOB)
    for _ in range(4):
        world.rig.step()
    card = world.rig.card(CARD_ID)
    assert card["repro"] == "MATCH" and "repro:v1" in card["checks"]["deleted_places"]
    assert not [key for key in copies if key in client.objects]
    assert all(key in client.objects for key in kept)
