"""段の比較の段を Voyager Research Engine が Mac で起動する仕組み（D45 §7.2 の表 2-A・§22）を、
人工の世界で確かめる。

- 表 2-A の全部のマス: 段の無いカード（T0）・起動の前（T1・T2）・実行中（T3）・終わり（T4）。
- 失敗・時間切れ・プロセスの消失で、カードも全体も止まらず、全体の失敗の連続の数も増えない。同じ
  理由の失敗がカード 2 枚で続くと、段の起動だけが止まって問いが出る。成功で数が 0 に戻る。
- 設定・台帳の版の検査・最初の版のコミットの検査。
- 起動の途中で止まっても、同じ段を 2 つ起動しない。
- 作業用のフォルダの片づけ。

本物の段・run・GitHub・エージェント・`runs/` には触れない。行・成果物・時間はすべて人工の値である。
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
from pathlib import Path
from typing import Any

import pytest
import yaml

from odyssey_fx.evaluation.domain.stage_comparison import DECLARABLE_REASONS
from tests.fixtures.research_runner import (
    CARD_ID,
    EXPERIMENT,
    RAW,
    Rig,
    make_rig,
    open_global_reasons,
    origin_outcome,
)
from tests.unit.tools.test_research_runner_cloud_flow import FakeLedger
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.hypothesis_cards.run_stage import LOCKED as COMMAND_LOCKED
from tools.ops.research_runner import runner as runner_module
from tools.ops.research_runner import stage_runs
from tools.ops.research_runner.commands import (
    run_stage_command,
    stage_table_command,
    unlisted_command,
)
from tools.ops.research_runner.repro import OUTCOME_FILE
from tools.ops.research_runner.resources import stage_estimate_seconds
from tools.ops.research_runner.runner import Runner
from tools.ops.research_runner.stage_runs import (
    STAGE_SETTINGS_PATH,
    StageStore,
    clean_work_folders,
    launch_enabled,
    ledger_version,
    listed_stages,
)
from tools.ops.research_runner.state import CardState, GlobalState, StateStore, format_time
from tools.ops.research_runner.texts import STAGE_NOTICE_TITLE
from tools.ops.research_runner.workcopy import is_result_object

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

TRIAL = "research/trial_ledger.jsonl"
OTHER = "h-20261121-other"
ODYSSEY = ("uv", "run", "--frozen", "odyssey-fx")
ON = b"schema_version: 1\nenabled: true\n"
OFF = b"schema_version: 1\nenabled: false\n"
#: 人間が手で実行した最初の段の、終わりの行（ほかのカードの物）。
FIRST_ROW = {
    "event": "FINISHED",
    "kind": "STAGE",
    "experiment_name": "stage_x",
    "strategy_id": "x_stage0",
}


STORE = "configs/ledger/trial_ledger_store.yaml"
STORE_LOCAL = b"schema_version: 1\nstore: local\ns3: null\n"
STORE_S3 = b"schema_version: 1\nstore: s3\ns3:\n  bucket: ledger-test\n  profile: null\n"
STAGE_COMMAND = "tools/ops/hypothesis_cards/cli.py"
LEDGER_SOURCE = "src/odyssey_fx/evaluation/domain/search.py"


def _source(*versions: int) -> bytes:
    """試行台帳の行の形の版の宣言だけを持つ、人工のソース。"""
    return b"".join(
        f"TRIAL_LEDGER_SCHEMA_VERSION_{version}: Final = {version}\n".encode()
        for version in versions
    )


def _experiment(card: str) -> str:
    return EXPERIMENT if card == CARD_ID else f"{EXPERIMENT}_other"


def _strategy(number: int, card: str = CARD_ID) -> str:
    return f"{_experiment(card)}_stage{number}"


def _note(card: str, reasons: tuple[str | None, ...]) -> bytes:
    items = [
        {"number": number, "strategy_id": _strategy(number, card), "reason": reason}
        for number, reason in enumerate(reasons)
    ]
    return yaml.safe_dump({"schema_version": 1, "stages": {"items": items}}).encode()


def _line(entry: dict[str, Any]) -> bytes:
    return json.dumps({"entry": entry}).encode() + b"\n"


def _ledger(rig: Rig) -> FakeLedger:
    assert isinstance(rig.ledger, FakeLedger)
    return rig.ledger


def _rows(rig: Rig, *entries: dict[str, Any], sent: bool = True) -> None:
    """段のコマンドが S3 の台帳に行を足した。`sent` なら、その行が main にも入った。"""
    ledger = _ledger(rig)
    ledger.data = (ledger.data or b"") + b"".join(_line(entry) for entry in entries)
    if sent:
        rig.world.put_on_main({TRIAL: ledger.data})
        rig.world.exec_head = rig.world.main
        (rig.world.exec_dir / TRIAL).write_bytes(ledger.data)


def _row(number: int, event: str, digest: str | None = None, card: str = CARD_ID) -> dict[str, Any]:
    return {
        "event": event,
        "kind": "STAGE",
        "experiment_name": f"stage_{_experiment(card)}",
        "strategy_id": _strategy(number, card),
        "stage_result_digest": None if digest is None else {"algorithm": "sha256", "hex": digest},
    }


def _put_card(rig: Rig, card_id: str, *, reasons: tuple[str | None, ...], **fields: Any) -> None:
    """版 1 の記録が main に入った直後のカード（段の比較中）と、最初の版の結末の記録。"""
    rig.world.put_on_main(
        {
            f"research/hypotheses/taken/{card_id}.yaml": RAW,
            f"research/loops/{card_id}/prereg_v1.yaml": _note(card_id, reasons),
        }
    )
    version_dir = rig.paths.version_dir(_experiment(card_id), 1)
    version_dir.mkdir(parents=True)
    outcome = json.loads(origin_outcome(rig.world.main))
    outcome["search"] = {"variants": {"standard": {}, "candidate": None}}
    (version_dir / OUTCOME_FILE).write_text(json.dumps(outcome), encoding="utf-8")
    card = CardState(
        card_id=card_id,
        mouth="human",
        phase="CT",
        taken_at=format_time(rig.clock.now()),
        symbol="GBPUSD",
        experiment=_experiment(card_id),
        version=1,
        executions={"1": {"experiment_id": "a" * 64, "execution": 1}},
        checks={"repro_wanted": True},
        reservations=["reproduce"],
    )
    for key, value in fields.items():
        setattr(card, key, value)
    store = StateStore(rig.paths.state_dir)
    store.save_card(card)
    state = store.load_global() or GlobalState(boot_id="boot-1", weekly_last_week="2026-11-16")
    state.cards.append(card_id)
    store.save_global(state)


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    made = make_rig(tmp_path)
    made.ledger = FakeLedger()
    (made.world.workspace / STAGE_SETTINGS_PATH).unlink(missing_ok=True)
    made.world.put_on_main({STAGE_SETTINGS_PATH: ON, LEDGER_SOURCE: _source(5, 7)})
    _rows(made, FIRST_ROW)
    return made


def _stages(rig: Rig, card: str = CARD_ID) -> dict[str, Any]:
    record = StageStore(rig.paths.state_dir / "stages").load(card)
    assert record is not None
    return record.to_json()


def _settled(rig: Rig, card: str = CARD_ID) -> list[tuple[Any, Any]]:
    return [(item["settled"], item["reason"]) for item in _stages(rig, card)["stages"].values()]


def _phase(rig: Rig, card: str = CARD_ID) -> str:
    return str(rig.card(card)["phase"])


def _spawned(rig: Rig, kind: str) -> list[dict[str, Any]]:
    return [item for key, item in rig.procs.spawned.items() if key.startswith(f"{kind}:")]


def _result_path(rig: Rig, number: int, card: str = CARD_ID) -> Path:
    version_dir = rig.paths.version_dir(_experiment(card), 1)
    digest = hashlib.sha256((version_dir / OUTCOME_FILE).read_bytes()).hexdigest()
    return version_dir / "stages" / f"stage{number}" / f"{digest}.json"


def _finish_stage(
    rig: Rig, number: int, code: int = 0, *, output: str = "", card: str = CARD_ID
) -> None:
    """段のコマンドが結果のファイルと台帳の 2 行を書いて終わり、行が main に入った。"""
    path = _result_path(rig, number, card)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"人工の結果 {number}", encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    _rows(rig, _row(number, "STARTED", card=card), _row(number, "FINISHED", digest, card=card))
    rig.procs.finish("run-stage", code, output or f"段 {number}: 結果がある\n  時間: 12.5 秒\n")


def _notices(rig: Rig) -> str:
    return "\n".join(
        "\n".join([issue.body, *(comment.body for comment in issue.comments)])
        for issue in rig.world.issues.values()
        if issue.title == STAGE_NOTICE_TITLE
    )


def _stage_question(rig: Rig) -> bool:
    return any("STAGE_FAILED_TWICE" in issue.title for issue in rig.world.open_issues())


def _untouched(rig: Rig, card: str = CARD_ID) -> None:
    """カードも全体も止まらず、全体の失敗の連続の数も増えていない。"""
    state = rig.state()
    assert not rig.card(card)["reasons"] and rig.card(card)["phase"] != "C13"
    assert not [item for item in state["reasons"] if item["reason"] != "STAGE_FAILED_TWICE"]
    assert not any(state["failure_streaks"].values())


# --- 通しの流れ（T1 → T2 → T3 → T4） ----------------------------------------------------------


def test_the_stages_run_one_by_one_then_the_table_then_the_report_then_the_analysis(
    rig: Rig,
) -> None:
    """段 0 → 段 1 → 表 → 最初の版のレポート → 分析。再現は、段が全部決まるまで始まらない。"""
    _put_card(rig, CARD_ID, reasons=(None, "STAGE_SAME_AS_OTHER", None))
    commit = json.loads(
        (rig.paths.version_dir(EXPERIMENT, 1) / OUTCOME_FILE).read_text(encoding="utf-8")
    )["git_commit"]
    rig.step()
    (first,) = _spawned(rig, "run-stage")
    tree = rig.paths.stage_worktree(CARD_ID)
    assert first["cwd"] == tree and rig.world.repro_trees[tree.name] == commit
    assert first["command"] == [
        *("uv", "run", "--frozen", "python", "-m", "tools.ops.hypothesis_cards"),
        *("run-stage", CARD_ID, "--stage", "0", "--snapshots", str(rig.paths.snapshots)),
        *("--out", str(rig.world.repo), "--ledger-switched"),
    ]
    proc = rig.card(CARD_ID)["procs"]["stage"]
    assert (proc["slots"], proc["commit"]) == (1, commit)
    assert proc["limit_seconds"] == 2 * stage_estimate_seconds(1)  # 標準の組だけの版
    rig.step()
    assert len(_spawned(rig, "run-stage")) == 1 and not _spawned(rig, "reproduce")

    _finish_stage(rig, 0)
    rig.step()
    (_, second) = _spawned(rig, "run-stage")
    assert second["command"][second["command"].index("--stage") + 1] == "2"  # 作れない段は飛ばす
    entry = _stages(rig)["stages"]["0"]
    assert (entry["seconds"], entry["result_bytes"]) == (12.5, len("人工の結果 0".encode()))

    _finish_stage(rig, 2)
    rig.step()
    assert _settled(rig) == [("result", None), ("not_buildable", None), ("result", None)]
    (table,) = _spawned(rig, "write-stage-table")
    assert table["cwd"] == rig.world.exec_dir
    assert table["command"][6:] == ["write-stage-table", CARD_ID, "--out", str(rig.world.repo)]
    assert not tree.exists()  # 段が全部決まったので、段の worktree は消した
    rig.procs.finish("write-stage-table", 0)
    rig.step()
    (report,) = _spawned(rig, "report")
    assert report["command"][4:6] == ["experiment", "report"]
    assert _phase(rig) == "CT" and not rig.workers.launched and not _spawned(rig, "reproduce")
    rig.procs.finish("report", 0)
    rig.step()
    assert _phase(rig) == "C7"
    assert [item.role for item in rig.workers.launched] == ["analyst_change"]
    assert len(_spawned(rig, "reproduce")) == 1
    _untouched(rig)


def test_a_card_without_stages_and_later_versions_go_straight_to_the_analysis(rig: Rig) -> None:
    """T0（段の一覧の無いカード）と版 2・版 3 は、段の比較を通らない。"""
    _put_card(rig, CARD_ID, reasons=(None,))
    runner = rig.runner()
    ctx = runner_module._Context(GlobalState(), {}, rig.clock.now(), rig.world.main)
    card = CardState(card_id=CARD_ID, mouth="human", version=1)
    assert runner._phase_after_record(ctx, card).name == "CT"
    card.version = 2
    assert runner._phase_after_record(ctx, card).name == "C7"
    card.version = 3
    assert runner._phase_after_record(ctx, card).name == "C8"
    path = f"research/loops/{CARD_ID}/prereg_v1.yaml"
    ctx.origin = rig.world.put_on_main({path: b"schema_version: 1\n"})
    card.version = 1
    assert runner._phase_after_record(ctx, card).name == "C7"
    ctx.origin = rig.world.put_on_main({path: b"stages: broken\n"})
    assert runner._phase_after_record(ctx, card).name == "CT"  # 読めない: 黙って飛ばさない
    rig.step()
    assert _phase(rig) == "CT" and not rig.card(CARD_ID)["reasons"]
    rig.step(minutes=130)
    assert "段の比較を進められない" in _notices(rig)


@pytest.mark.parametrize("stopped", [False, True])
def test_the_record_pr_leads_to_the_stages_even_while_the_card_is_stopped(
    tmp_path: Path, stopped: bool
) -> None:
    """版 1 の実行記録が main に入ると、分析の前に段へ進む。止まっている間に入っても、止まりが外れた
    後に同じ所へ進む。"""
    rig = make_rig(tmp_path)
    _put_card(rig, CARD_ID, reasons=(None,), phase="C6")
    runner = rig.runner()
    store = StateStore(rig.paths.state_dir)
    card = store.load_card(CARD_ID)
    if stopped:
        card.phase, card.return_phase = "C13", "C6"
    ctx = runner_module._Context(GlobalState(), {CARD_ID: card}, rig.clock.now(), rig.world.main)
    runner._exec_merged(ctx, card, {"version": 1, "purpose": "run"})
    assert (card.resume_to if stopped else card.phase) == "CT"
    assert "reproduce" in card.reservations


def test_a_card_whose_stages_cannot_all_be_built_still_gets_a_table(rig: Rig) -> None:
    """表 2-A の T2 × E2: 作れる段が 1 つも無ければ、何も実行せずに表へ進む。"""
    _put_card(rig, CARD_ID, reasons=("STAGE_SAME_AS_OTHER",))
    rig.step()
    assert not _spawned(rig, "run-stage") and len(_spawned(rig, "write-stage-table")) == 1


# --- 段の失敗（T3 × E4） --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "output", "reason", "counted"),
    [
        (
            1,
            "段 0: 出せない — 最初の版と環境が違う（code）（PROGRAM_DIFFERS）",
            "PROGRAM_DIFFERS",
            0,
        ),
        (2, "TOOL_FAILURE: 人工の失敗", "TOOL_FAILED", 1),
        (None, "", "TOOL_FAILED", 1),
    ],
)
def test_a_failed_stage_is_unavailable_and_nothing_stops(
    rig: Rig, code: int | None, output: str, reason: str, counted: int
) -> None:
    """失敗した段・消えた段は、やり直さずに「出せない」にして次の段へ進む。計算の前に断られた段は
    失敗に数えない。"""
    _put_card(rig, CARD_ID, reasons=(None, None))
    rig.step()
    if code is None:
        rig.procs.alive_pids.clear()
    else:
        rig.procs.finish("run-stage", code, output)
    rig.step()
    assert _settled(rig)[0] == ("unavailable", reason)
    assert len(_spawned(rig, "run-stage")) == 2  # 次の段
    streak = StageStore(rig.paths.state_dir / "stages").streak()
    assert len(streak.cards) == counted
    rig.procs.finish("run-stage", 1, output or "段 1: 出せない — 人工（NOTHING_SELECTED）")
    rig.step()
    (table,) = _spawned(rig, "write-stage-table")
    assert f"0={reason}" in table["command"]
    _untouched(rig)


def test_a_stage_that_left_only_its_start_row_is_declared_as_stopped_midway(rig: Rig) -> None:
    """理由は、表を作る時に main の台帳で決め直す（コマンドが台帳と照らすため）。"""
    _put_card(rig, CARD_ID, reasons=(None,))
    rig.step()
    _rows(rig, _row(0, "STARTED"))
    rig.procs.finish("run-stage", 2, "TOOL_FAILURE: 人工の失敗")
    rig.step()
    assert "0=STOPPED_MIDWAY" in _spawned(rig, "write-stage-table")[0]["command"]


def test_a_result_without_its_end_row_is_declared_as_not_recorded(rig: Rig) -> None:
    _put_card(rig, CARD_ID, reasons=(None,))
    rig.step()
    path = _result_path(rig, 0)
    path.parent.mkdir(parents=True)
    path.write_text("人工の結果", encoding="utf-8")
    _rows(rig, _row(0, "STARTED"))
    rig.procs.finish("run-stage", 2, "TOOL_FAILURE: 終わりの行を書けない")
    rig.step()
    assert "0=RESULT_NOT_RECORDED" in _spawned(rig, "write-stage-table")[0]["command"]


def test_an_existing_result_is_neither_rerun_nor_overwritten(rig: Rig) -> None:
    """手で実行した段の結果がある: 起動せずに、結果があるとみなす。"""
    _put_card(rig, CARD_ID, reasons=(None,))
    path = _result_path(rig, 0)
    path.parent.mkdir(parents=True)
    path.write_text("手で実行した人工の結果", encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    _rows(rig, _row(0, "STARTED"), _row(0, "FINISHED", digest))
    rig.step()
    assert not _spawned(rig, "run-stage") and _settled(rig) == [("result", None)]
    (table,) = _spawned(rig, "write-stage-table")
    assert "--unavailable" not in table["command"]


def test_a_stage_over_twice_the_estimate_is_stopped_and_its_work_folder_is_cleaned(
    rig: Rig,
) -> None:
    """時間の上限（見積もりの 2 倍）で止め、プロセスの組が全部消えてから、作業用のフォルダだけを
    消す。"""
    _put_card(rig, CARD_ID, reasons=(None,))
    rig.step()
    pid = _spawned(rig, "run-stage")[0]["pid"]
    stages = rig.paths.version_dir(EXPERIMENT, 1) / "stages"
    (stages / ".work-abc" / "runs").mkdir(parents=True)
    (stages / "stage1").mkdir()
    rig.procs.orphans.add(pid)  # 先頭が消えても、子がまだ残っている
    rig.step(minutes=2 * stage_estimate_seconds(1) / 60 + 1)
    assert (pid, signal.SIGTERM) in rig.procs.signals
    rig.step()
    assert (stages / ".work-abc").is_dir() and _settled(rig) == [(None, None)]
    rig.procs.orphans.clear()
    rig.step()
    assert _settled(rig) == [("unavailable", "TOOL_FAILED")]
    assert not (stages / ".work-abc").exists() and (stages / "stage1").is_dir()
    assert _phase(rig) == "CT" and len(_spawned(rig, "write-stage-table")) == 1
    _untouched(rig)


@pytest.mark.parametrize("code", [0, 2, -9])
def test_a_child_left_after_the_parent_ended_is_stopped_at_the_limit(rig: Rig, code: int) -> None:
    """段のコマンドの親だけが終わり、同じ組の子が残った: 終了コードがあっても時間の上限を見て、
    超えたら止める。組が消えるまで枠を返さず、消えてから決着と片づけをする。"""
    _put_card(rig, CARD_ID, reasons=(None,))
    rig.step()
    pid = _spawned(rig, "run-stage")[0]["pid"]
    work = rig.paths.version_dir(EXPERIMENT, 1) / "stages" / ".work-abc"
    work.mkdir(parents=True)
    rig.procs.orphans.add(pid)
    if code == 0:
        _finish_stage(rig, 0)
    else:
        rig.procs.finish("run-stage", code)
    rig.step()
    assert not rig.procs.signals  # 上限の前は止めない
    assert rig.card(CARD_ID)["procs"]["stage"]["slots"] == 1 and _settled(rig) == [(None, None)]
    rig.step(minutes=2 * stage_estimate_seconds(1) / 60)
    assert (pid, signal.SIGTERM) in rig.procs.signals
    rig.step()
    assert work.is_dir() and _settled(rig) == [(None, None)]  # 組が消えるまで待つ
    assert rig.procs.signals.count((pid, signal.SIGTERM)) == 1
    rig.procs.orphans.clear()
    rig.step()
    assert _settled(rig) == [("result", None) if code == 0 else ("unavailable", "TOOL_FAILED")]
    assert not work.exists() and len(_spawned(rig, "write-stage-table")) == 1
    reason = StageStore(rig.paths.state_dir / "stages").streak().reason
    assert reason == (None if code == 0 else "時間の上限を超えた")
    _untouched(rig)


@pytest.mark.parametrize("kind", ["write-stage-table", "report"])
def test_a_child_left_by_the_table_or_the_report_is_stopped_at_the_limit(
    rig: Rig, kind: str
) -> None:
    """表とレポートの作り直し（上限 2 時間）も、子だけが残った時に止める。"""
    _put_card(rig, CARD_ID, reasons=("STAGE_SAME_AS_OTHER",))
    rig.step()
    if kind == "report":
        rig.procs.finish("write-stage-table", 0)
        rig.step()
    pid = _spawned(rig, kind)[0]["pid"]
    rig.procs.orphans.add(pid)
    rig.procs.finish(kind, 1)
    rig.step(minutes=60)
    assert not rig.procs.signals and _phase(rig) == "CT"
    rig.step(minutes=61)
    assert (pid, signal.SIGTERM) in rig.procs.signals and _phase(rig) == "CT"
    rig.procs.orphans.clear()
    rig.step()
    assert _phase(rig) == "C7"
    _untouched(rig)


def test_ending_the_card_waits_for_a_child_left_by_the_stage(rig: Rig) -> None:
    """親が終わって子だけが残った段のカードを終える: 子の組にも合図を送り、消えるまで終えない。"""
    _put_card(rig, CARD_ID, reasons=(None,))
    rig.step()
    pid = _spawned(rig, "run-stage")[0]["pid"]
    rig.procs.orphans.add(pid)
    rig.procs.finish("run-stage", -9)
    runner = rig.runner()
    store = StateStore(rig.paths.state_dir)
    card, state = store.load_card(CARD_ID), store.load_global()
    assert state is not None
    ctx = runner_module._Context(state, {CARD_ID: card}, rig.clock.now(), rig.world.main)
    assert runner._keeps_phase(ctx, card)  # 子が残る間は、理由が足されても段を変えない
    assert runner._begin_end(ctx, card, "HUMAN_ENDED")
    store.save_card(card)
    assert (pid, signal.SIGTERM) in rig.procs.signals
    rig.step()
    assert _phase(rig) == "CT" and "stage" in rig.card(CARD_ID)["procs"]
    rig.procs.orphans.clear()
    rig.step()
    assert _phase(rig) == "C14"


def test_a_locked_first_version_waits_without_counting_or_cleaning(rig: Rig) -> None:
    """最初の版のロックをほかの処理が持っている（終了コード 3）: 失敗に数えず、待って起動し直す。"""
    _put_card(rig, CARD_ID, reasons=(None,))
    rig.step()
    work = rig.paths.version_dir(EXPERIMENT, 1) / "stages" / ".work-other"
    work.mkdir(parents=True)
    rig.procs.finish("run-stage", COMMAND_LOCKED, "LOCKED: 人工")
    rig.step()
    assert work.is_dir() and len(_spawned(rig, "run-stage")) == 1
    assert StageStore(rig.paths.state_dir / "stages").streak().cards == []
    rig.step(minutes=16)
    assert len(_spawned(rig, "run-stage")) == 2


# --- 同じ失敗が 2 枚のカードで続いたとき（仮決定 11） ------------------------------------------


def _fail_one(rig: Rig, card: str) -> None:
    _put_card(rig, card, reasons=(None, None), repro="MATCH", reservations=[], checks={})
    rig.step()
    rig.procs.finish("run-stage", 2, "TOOL_FAILURE: 人工")
    rig.step()


def test_the_same_failure_on_two_cards_stops_only_the_stage_launches(rig: Rig) -> None:
    """1 枚のカードの中では何回失敗しても 1 と数える。2 枚目で段の起動だけを止めて問い、残りの段は
    「出せない」にしてカードは進む。「再開する」で数が 0 に戻る。"""
    _fail_one(rig, CARD_ID)
    rig.procs.finish("run-stage", 2, "TOOL_FAILURE: 人工")
    rig.step()
    assert not _stage_question(rig)
    rig.procs.finish("write-stage-table", 1)
    rig.step()
    assert _phase(rig) == "C7"

    _fail_one(rig, OTHER)
    assert _stage_question(rig)
    state = rig.state()
    assert [item["reason"] for item in state["reasons"]] == ["STAGE_FAILED_TWICE"]
    assert not StateStore(rig.paths.state_dir).load_global().stop_reasons()  # type: ignore[union-attr]
    running = len(_spawned(rig, "run-stage"))
    for _ in range(3):
        rig.step()
    assert _settled(rig, OTHER)[1] == ("unavailable", "LAUNCH_HALTED")
    assert len(_spawned(rig, "run-stage")) == running
    _untouched(rig, OTHER)

    issue = rig.world.issue_for("STAGE_FAILED_TWICE")
    rig.world.answer(issue.number, "2")
    rig.step()
    assert issue.closed and not rig.state()["reasons"]
    assert StageStore(rig.paths.state_dir / "stages").streak().cards == []


def test_a_success_or_another_reason_resets_the_count(rig: Rig) -> None:
    _fail_one(rig, CARD_ID)
    store = StageStore(rig.paths.state_dir / "stages")
    assert store.streak().cards == [CARD_ID]
    _finish_stage(rig, 1)
    rig.step()
    assert store.streak().cards == []
    streak = store.streak()
    streak.fail("a", "x")
    streak.fail("b", "y")
    assert streak.cards == ["b"] and not streak.over


# --- 設定（仮決定 27） ------------------------------------------------------------------------


def test_the_setting_turns_off_the_remaining_stages_but_not_the_running_one(rig: Rig) -> None:
    _put_card(rig, CARD_ID, reasons=(None, None))
    rig.step()
    rig.world.put_on_main({STAGE_SETTINGS_PATH: OFF})
    rig.step()
    assert rig.card(CARD_ID)["procs"]["stage"]["pid"] in rig.procs.alive_pids  # 止めない
    _finish_stage(rig, 0)
    rig.step()
    assert _settled(rig) == [("result", None), ("unavailable", "TURNED_OFF")]
    assert "1=TURNED_OFF" in _spawned(rig, "write-stage-table")[0]["command"]


@pytest.mark.parametrize("why", ["setting", "halted"])
def test_the_remaining_stages_are_settled_while_one_is_running(rig: Rig, why: str) -> None:
    """実行中に設定を切る（または、段の起動を止めて問う）と、実行中の段は続け、残りの段はその歩で
    「出せない」に決まる。段が終わる前に元へ戻しても、残りの段は起動しない。"""
    _put_card(rig, CARD_ID, reasons=(None, None, None))
    rig.step()
    store = StageStore(rig.paths.state_dir / "stages")
    if why == "setting":
        rig.world.put_on_main({STAGE_SETTINGS_PATH: OFF})
    else:
        store.save_streak(stage_runs.LaunchStreak("x", ["a", "b"]))
    rig.step()
    reason = "TURNED_OFF" if why == "setting" else "LAUNCH_HALTED"
    assert _settled(rig) == [(None, None), ("unavailable", reason), ("unavailable", reason)]
    assert rig.card(CARD_ID)["procs"]["stage"]["pid"] in rig.procs.alive_pids
    if why == "setting":
        rig.world.put_on_main({STAGE_SETTINGS_PATH: ON})
    else:
        rig.world.answer(rig.world.issue_for("STAGE_FAILED_TWICE").number, "2")
    rig.step()
    _finish_stage(rig, 0)
    rig.step()
    assert _settled(rig)[0] == ("result", None)
    assert len(_spawned(rig, "run-stage")) == 1
    (table,) = _spawned(rig, "write-stage-table")
    assert f"1={reason}" in table["command"] and f"2={reason}" in table["command"]
    events = rig.paths.events_path.read_text(encoding="utf-8")
    assert events.count("stages_not_launched") == 1


def test_a_global_stop_leaves_the_remaining_stages_waiting(rig: Rig) -> None:
    """全体の停止の間は、実行中の段を続け、残りの段は決めずに待たせる。"""
    _put_card(rig, CARD_ID, reasons=(None, None))
    rig.step()
    open_global_reasons(rig, "HUMAN_PAUSE")
    rig.world.put_on_main({STAGE_SETTINGS_PATH: OFF})
    rig.step()
    assert _settled(rig) == [(None, None), (None, None)]


@pytest.mark.parametrize(
    "raw", [None, b"enabled: true\n", b"schema_version: 1\nenabled: 1\n", b"{"]
)
def test_an_unreadable_setting_waits_and_is_noticed(rig: Rig, raw: bytes | None) -> None:
    _put_card(rig, CARD_ID, reasons=(None,))
    rig.world.put_on_main({STAGE_SETTINGS_PATH: raw})
    rig.step()
    with pytest.raises(ToolFailure):
        launch_enabled(rig.world.view(rig.world.main))
    assert not _spawned(rig, "run-stage") and _settled(rig) == [(None, None)]
    assert "段の起動の設定を読めない" in _notices(rig)
    rig.world.put_on_main({STAGE_SETTINGS_PATH: ON})
    rig.step()
    assert len(_spawned(rig, "run-stage")) == 1


def test_the_shipped_setting_launches_the_stages() -> None:
    from tools.ops.hypothesis_cards.repo import DirView

    assert launch_enabled(DirView(Path(__file__).resolve().parents[3])) is True


# --- 台帳の版の検査（人間の決定 2 = A） --------------------------------------------------------


def _waits(rig: Rig) -> None:
    rig.step()
    assert not _spawned(rig, "run-stage"), rig.procs.spawned
    assert _settled(rig) == [(None, None)]
    assert _phase(rig) == "CT"


def test_no_stage_starts_before_a_stage_row_is_on_main(tmp_path: Path) -> None:
    """最初の本物の段は手で実行する。その行が main に入るまで待ち、続けば 1 回だけ知らせる。"""
    rig = make_rig(tmp_path)
    rig.ledger = FakeLedger()
    rig.world.put_on_main({STAGE_SETTINGS_PATH: ON, LEDGER_SOURCE: _source(5, 7)})
    _put_card(rig, CARD_ID, reasons=(None,))
    _waits(rig)
    for _ in range(3):
        rig.step(minutes=70)
    assert _notices(rig).count("から、段の比較を進められない") == 1
    _rows(rig, FIRST_ROW)
    rig.step()
    assert len(_spawned(rig, "run-stage")) == 1


@pytest.mark.parametrize(
    "row",
    [
        pytest.param({**FIRST_ROW, "strategy_id": "x"}, id="カードの行の実行し直し"),
        pytest.param({**FIRST_ROW, "event": "STARTED"}, id="始めの行だけの段"),
        pytest.param({**FIRST_ROW, "strategy_id": "y_stage0"}, id="名前の合わない戦略"),
        pytest.param({**FIRST_ROW, "kind": "SEARCH"}, id="段でない行"),
    ],
)
def test_only_the_end_of_a_real_stage_opens_the_automatic_launch(
    tmp_path: Path, row: dict[str, Any]
) -> None:
    """カードの行の実行し直しの行と、始めの行だけでは待つ（押し目では、最初の本物の段より先に、
    実行し直しの 2 行が main に入る）。"""
    rig = make_rig(tmp_path)
    rig.ledger = FakeLedger()
    rig.world.put_on_main({STAGE_SETTINGS_PATH: ON, LEDGER_SOURCE: _source(5, 7)})
    _put_card(rig, CARD_ID, reasons=(None,))
    _rows(rig, row)
    _waits(rig)
    _rows(rig, FIRST_ROW)
    rig.step()
    assert len(_spawned(rig, "run-stage")) == 1


def test_an_unsent_ledger_row_is_sent_before_the_next_stage(rig: Rig) -> None:
    """送っていない行がある間は起動せず、実行記録の PR を頼む。"""
    _put_card(rig, CARD_ID, reasons=(None,))
    _rows(rig, FIRST_ROW, sent=False)
    _waits(rig)
    runner = rig.runner()
    ctx = runner_module._Context(
        GlobalState(),
        {CARD_ID: StateStore(rig.paths.state_dir).load_card(CARD_ID)},
        rig.clock.now(),
        rig.world.main,
    )
    assert runner._unsent_ledger(ctx, ctx.cards[CARD_ID]) is not None


@pytest.mark.parametrize("broken", ["unreachable", "missing_mark", "changed"])
def test_a_ledger_that_cannot_be_compared_waits(
    rig: Rig, broken: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _put_card(rig, CARD_ID, reasons=(None,))
    if broken == "unreachable":
        _ledger(rig).unreachable = True
    elif broken == "missing_mark":
        monkeypatch.setattr(Runner, "_ledger_mirror", lambda self, ctx: None)
    else:
        original = Runner._ledger_mirror

        def mirror(self: Runner, ctx: Any) -> None:
            original(self, ctx)
            _rows(rig, FIRST_ROW, sent=False)  # 写した後に、ほかの計算が行を足した

        monkeypatch.setattr(Runner, "_ledger_mirror", mirror)
    _waits(rig)


# --- 試行台帳の保存先が手元のとき（D71 §7.6。人間の決定 108 = A） ---------------------------------


def _main_ledger(rig: Rig, *entries: dict[str, Any]) -> None:
    """実行用の worktree の台帳に行が足され、main にも入った。"""
    data = (rig.world.exec_dir / TRIAL).read_bytes() + b"".join(_line(entry) for entry in entries)
    rig.world.put_on_main({TRIAL: data})
    rig.world.exec_head = rig.world.main
    (rig.world.exec_dir / TRIAL).write_bytes(data)


def _declare(rig: Rig, text: bytes | None) -> None:
    """実行用の worktree の宣言のファイル。"""
    path = rig.world.exec_dir / STORE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    if text is not None:
        path.write_bytes(text)


@pytest.fixture
def local(tmp_path: Path) -> Rig:
    """宣言が手元で、段のコマンドが台帳の場所を渡す引数を知っている世界。"""
    made = make_rig(tmp_path)
    made.world.put_on_main(
        {
            STAGE_SETTINGS_PATH: ON,
            LEDGER_SOURCE: _source(5, 7),
            STORE: STORE_LOCAL,
            STAGE_COMMAND: b'run.add_argument("--ledger-root")\n',
        }
    )
    _declare(made, STORE_LOCAL)
    _main_ledger(made, FIRST_ROW)
    return made


def test_a_local_ledger_makes_the_stages_write_to_the_executing_worktree(local: Rig) -> None:
    """段のコマンドに実行用の worktree を渡す。段が書いた行は、main に送ってから次へ進む。"""
    _put_card(local, CARD_ID, reasons=(None, None))
    local.world.exec_head = local.world.main
    local.step()
    (first,) = _spawned(local, "run-stage")
    assert first["cwd"] == local.paths.stage_worktree(CARD_ID)
    assert first["command"][-3:] == [
        "--ledger-switched",
        "--ledger-root",
        str(local.world.exec_dir),
    ]

    path = _result_path(local, 0)
    path.parent.mkdir(parents=True)
    path.write_text("人工の結果", encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    rows = [_row(0, "STARTED"), _row(0, "FINISHED", digest)]
    with (local.world.exec_dir / TRIAL).open("ab") as ledger:
        ledger.write(b"".join(_line(row) for row in rows))
    local.procs.finish("run-stage", 0, "段 0: 結果がある\n  時間: 12.5 秒\n")
    local.step()
    assert len(_spawned(local, "run-stage")) == 1  # 送っていない行がある間は待つ
    for _ in range(4):
        for pull in local.world.routine():
            if pull.branch == "runner/exec" and pull.state.name == "OPEN":
                local.world.merge(pull.number)
        local.step()
    assert len(_spawned(local, "run-stage")) == 2
    assert local.world.files(local.world.main)[TRIAL] == (local.world.exec_dir / TRIAL).read_bytes()
    assert _settled(local) == [("result", None), (None, None)]
    _untouched(local)


@pytest.mark.parametrize(
    "declared",
    [None, STORE_S3, b"store: [", STORE_LOCAL + b"# x\n"],
    ids=["missing", "s3", "unreadable", "not_main"],
)
def test_a_worktree_that_does_not_declare_the_local_ledger_of_main_waits(
    local: Rig, declared: bytes | None
) -> None:
    _put_card(local, CARD_ID, reasons=(None,))
    _declare(local, declared)
    _waits(local)
    _declare(local, STORE_LOCAL)
    local.step()
    assert len(_spawned(local, "run-stage")) == 1


def test_a_broken_declaration_on_both_sides_waits(local: Rig) -> None:
    _put_card(local, CARD_ID, reasons=(None,))
    local.world.put_on_main({STORE: b"store: ["})
    _declare(local, b"store: [")
    _waits(local)


def test_a_local_ledger_that_differs_from_main_waits(local: Rig) -> None:
    _put_card(local, CARD_ID, reasons=(None,))
    local.world.put_on_main({TRIAL: _line(FIRST_ROW) * 2})
    _waits(local)


def test_a_first_version_without_the_ledger_argument_is_unavailable_only_for_a_local_ledger(
    local: Rig,
) -> None:
    """その引数を知らない段のコマンドは、段の worktree の台帳に書くので起動しない。"""
    local.world.put_on_main({STAGE_COMMAND: b"# --ledger-root\n"})
    _put_card(local, CARD_ID, reasons=(None,))
    local.step()
    assert _settled(local) == [("unavailable", "PROGRAM_UNAVAILABLE")]
    assert not _spawned(local, "run-stage")
    _untouched(local)


def test_the_shipped_stage_command_takes_the_ledger_argument() -> None:
    from tools.ops.hypothesis_cards.repo import DirView

    assert stage_runs.takes_ledger_root(DirView(Path(__file__).resolve().parents[3]))


@pytest.mark.parametrize("switches", [0, 1])
@pytest.mark.parametrize("old", ["exec", "screening", "reproduce", "unknown", "job"])
def test_no_stage_starts_while_an_old_program_is_running(rig: Rig, old: str, switches: int) -> None:
    """実行用の worktree か、実行中の計算のどれか 1 つでも、今の台帳を読めない版か分からない版なら
    待つ。PR #703 だけを含み、#713 を含まない版（`switches` = 1）でも待つ。"""
    from tools.ops.research_runner.cloud import JobRecord, JobState, JobStore

    ancient = rig.world.derive(rig.world.main, {})
    contained = {switch.commit for switch in stage_runs.LEDGER_SWITCHES[:switches]}
    rig.world.before_ledger_switch[ancient] = contained
    _put_card(rig, CARD_ID, reasons=(None,))
    if old == "exec":
        rig.world.before_ledger_switch[rig.world.exec_head] = contained
    elif old == "job":
        JobStore(rig.paths.cloud_dir).save(
            JobRecord("j1", OTHER, "run", 1, 1, state=JobState.J2.name, commit=ancient)
        )
    else:
        pid = 9001
        rig.procs.alive_pids.add(pid)
        name = "reproduce" if old == "unknown" else old
        proc = {"attempt": 1, "started_at": format_time(rig.clock.now()), "slots": 1, "pid": pid}
        proc["state_dir"] = str(rig.paths.proc_dir(OTHER, name, 1))
        if old == "reproduce":
            proc["commit"] = ancient
        _put_card(
            rig,
            OTHER,
            reasons=(None,),
            phase="C14",
            reservations=[],
            procs={name: proc},
            screening={"launch_commit": ancient},
        )
    _waits(rig)


def test_a_new_ledger_version_waits_until_its_commit_is_listed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """main の台帳の版が上がったのに、切り替えのコミットが並びに無い間は起動しない。1 行足すと、その
    コミットを含まない計算が無い時だけ起動する。"""
    _put_card(rig, CARD_ID, reasons=(None,))
    switched = rig.world.put_on_main({LEDGER_SOURCE: _source(5, 7, 9)})
    _waits(rig)
    switches = (*stage_runs.LEDGER_SWITCHES, stage_runs.LedgerSwitch(9, switched))
    monkeypatch.setattr(runner_module, "LEDGER_SWITCHES", switches)
    rig.step()  # 最初の版のコミットは切り替えの前なので、今の台帳を読めない
    assert _settled(rig) == [("unavailable", "PROGRAM_UNAVAILABLE")]
    rig.procs.finish("write-stage-table", 1)
    _put_card(rig, OTHER, reasons=(None,), reservations=[], repro="MATCH")
    rig.world.exec_head = rig.world.main
    rig.step()
    rig.step()
    assert len(_spawned(rig, "run-stage")) == 1


def test_the_ledger_version_is_read_from_the_shipped_source() -> None:
    """本物のソースの宣言を読める。並びは版の小さい順で、コミットは 40 桁。"""
    from tools.ops.hypothesis_cards.repo import DirView

    found = ledger_version(DirView(Path(__file__).resolve().parents[3]))
    versions = [switch.version for switch in stage_runs.LEDGER_SWITCHES]
    assert versions == sorted(set(versions)) and versions[:2] == [5, 7] and found >= versions[-1]
    assert all(len(switch.commit) == 40 for switch in stage_runs.LEDGER_SWITCHES)


def test_the_stage_rows_of_both_versions_are_recognized() -> None:
    """main の台帳に段の行があるか・段の行の終わり方は、版 5 と版 7 のどちらの行でも同じに読む
    （形を固定した見本の行を使う）。"""
    from tools.ops.research_runner.ledger_rows import stage_experiments

    records = Path(__file__).resolve().parents[2] / "golden" / "records" / "expected"
    for name in ("trial_ledger_v5.jsonl", "trial_ledger_v6_v7.jsonl"):
        data = (records / name).read_bytes()
        lines = [json.loads(line)["entry"] for line in data.splitlines()]
        stages = [entry for entry in lines if entry.get("kind") == "STAGE"]
        assert {entry["schema_version"] for entry in stages} <= {5, 7} and stages
        others = b"".join(_line(entry) for entry in lines if entry.get("kind") != "STAGE")
        assert stage_experiments(data) and not stage_experiments(others)
        assert stage_runs.has_finished_stage(data) and not stage_runs.has_finished_stage(others)
        rows = stage_runs.stage_rows(data, stages[0]["strategy_id"])
        assert [event for event, _ in rows] == ["STARTED", "FINISHED"]
        digest = rows[1][1]
        assert rows[0][1] is None and digest is not None and len(digest) == 64


# --- 最初の版のコミットと場所（仮決定 12） -----------------------------------------------------


@pytest.mark.parametrize("problem", ["dirty", "no_command", "not_on_main", "digest", "no_commit"])
def test_a_first_version_whose_program_cannot_run_the_stage_is_unavailable(
    rig: Rig, problem: str
) -> None:
    _put_card(rig, CARD_ID, reasons=(None,))
    path = rig.paths.version_dir(EXPERIMENT, 1) / OUTCOME_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    if problem == "dirty":
        data["git_dirty"] = True
    elif problem == "no_command":
        rig.world.before_ledger_switch[data["git_commit"]] = {stage_runs.LEDGER_SWITCHES[0].commit}
    elif problem == "not_on_main":
        data["git_commit"] = rig.world.derive(rig.world.main, {})
    elif problem == "digest":
        data["code_digest"] = "9" * 64
    else:
        data["git_commit"] = None
    path.write_text(json.dumps(data), encoding="utf-8")
    rig.step()
    assert _settled(rig) == [("unavailable", "PROGRAM_UNAVAILABLE")]
    assert not _spawned(rig, "run-stage")
    assert "0=PROGRAM_UNAVAILABLE" in _spawned(rig, "write-stage-table")[0]["command"]
    _untouched(rig)


@pytest.mark.parametrize("home", [False, True])
def test_a_card_computed_on_aws_goes_on_without_stages_or_a_table(rig: Rig, home: bool) -> None:
    """手元に持ち帰ったカード（D71 §3.3）も、最初の版を AWS で実行したことは変わらない。"""
    _put_card(rig, CARD_ID, reasons=("STAGE_SAME_AS_OTHER", None), reservations=[], repro="MATCH")
    places = rig.runner().places
    places.fix(CARD_ID, "aws", format_time(rig.clock.now()))
    if home:
        places.mark_brought_home(CARD_ID, format_time(rig.clock.now()), [])
    card = StateStore(rig.paths.state_dir).load_card(CARD_ID)
    runner = rig.runner()
    ctx = runner_module._Context(GlobalState(), {CARD_ID: card}, rig.clock.now(), rig.world.main)
    runner._ct_stages(ctx, card)
    assert card.phase == "C7"
    assert _settled(rig) == [("not_buildable", None), ("unavailable", "PROGRAM_DIFFERS")]


def test_a_worktree_that_cannot_be_made_is_tried_twice_then_given_up(rig: Rig) -> None:
    _put_card(rig, CARD_ID, reasons=(None,))
    rig.world.repro_checkout_error = "偽物: worktree を作れない"
    rig.step()
    assert _settled(rig) == [(None, None)]
    rig.step()
    assert _settled(rig) == [("unavailable", "TOOL_FAILED")]
    _untouched(rig)


# --- 空きの渡し方と、全体の停止 ----------------------------------------------------------------


def test_no_slot_or_a_global_stop_keeps_the_stage_waiting(rig: Rig) -> None:
    """表 2-A の T2 × E3: 空きが無ければ変化なし。全体の停止の間も起動しない。"""
    _put_card(rig, CARD_ID, reasons=(None,))
    pids = (9001, 9002)
    rig.procs.alive_pids.update(pids)
    commit = rig.world.main
    procs = {
        name: {
            "attempt": 1,
            "started_at": format_time(rig.clock.now()),
            "slots": 1,
            "pid": pid,
            "state_dir": str(rig.paths.proc_dir(OTHER, name, 1)),
            "commit": commit,
        }
        for name, pid in zip(("review", "reproduce"), pids, strict=True)
    }
    _put_card(rig, OTHER, reasons=(None,), phase="C10", reservations=[], procs=procs)
    _waits(rig)
    (rig.paths.proc_dir(OTHER, "reproduce", 1)).mkdir(parents=True)
    rig.system.memory = 1024  # 1 つ実行中で、空きメモリが足りない
    rig.procs.alive_pids.discard(9002)
    _waits(rig)


def test_the_stages_come_after_the_runs_and_before_the_review_and_the_reproduction(
    rig: Rig,
) -> None:
    _put_card(rig, CARD_ID, reasons=(None,))
    rig.step()
    rig.procs.spawned.clear()
    store = StateStore(rig.paths.state_dir)
    cards = {CARD_ID: store.load_card(CARD_ID)}
    cards[CARD_ID].procs.clear()
    cards["run"] = CardState(card_id="run", mouth="ai", phase="C3")
    cards["review"] = CardState(
        card_id="review", mouth="ai", phase="C10", reservations=["review", "reproduce"]
    )
    state = GlobalState(cards=[CARD_ID, "review", "run"])
    ctx = runner_module._Context(state, cards, rig.clock.now(), rig.world.main)
    queue = [(card.card_id, kind) for card, kind in rig.runner()._launch_queue(ctx)]
    assert queue == [
        ("run", "run"),
        (CARD_ID, "stage"),
        ("review", "review"),
        ("review", "reproduce"),  # 段の比較中のカードの再現は、まだ並ばない
    ]


def test_a_stage_short_of_disk_waits_then_cleans_then_asks(rig: Rig) -> None:
    """仮決定 47: 段の見込みは 12 GB。足りなければ、実行中の処理があれば待ち、無ければ自動の片づけを
    試してから `DISK_LOW` で問う。空きが戻れば起動する。"""
    gb = 1000**3
    _put_card(rig, CARD_ID, reasons=(None,))
    rig.system.disk = (25 + 12) * gb - 1
    pid = 9001
    rig.procs.alive_pids.add(pid)
    review = {
        "attempt": 1,
        "started_at": format_time(rig.clock.now()),
        "slots": 1,
        "pid": pid,
        "state_dir": str(rig.paths.proc_dir(OTHER, "review", 1)),
        "commit": rig.world.main,
        "disk_estimate": 0,
        "disk_free_at_launch": rig.system.disk,
    }
    _put_card(rig, OTHER, reasons=(None,), phase="C10", reservations=[], procs={"review": review})
    _waits(rig)
    assert not rig.state()["reasons"]  # 実行中の処理がある: 止めずに待つ
    store = StateStore(rig.paths.state_dir)
    other = store.load_card(OTHER)
    other.phase, other.procs = "C14", {}
    store.save_card(other)
    cleaned: list[int] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Runner, "_auto_delete", lambda self, ctx, need: cleaned.append(need))
        _waits(rig)
    assert cleaned == [37 * gb]
    assert [item["reason"] for item in rig.state()["reasons"]] == ["DISK_LOW"]
    rig.system.disk = 37 * gb
    rig.step()
    assert len(_spawned(rig, "run-stage")) == 1 and not rig.state()["reasons"]


# --- 「止めて <カード>」（仮決定 51） ----------------------------------------------------------


def _stop_command(rig: Rig, card: str = CARD_ID) -> list[str]:
    """週の要約の issue に「止めて <カード>」と書いて 1 歩進め、返ってきた文を返す。"""
    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    if state.weekly_issue is None:
        state.weekly_issue = rig.github.create_issue(title="週の要約（人工）", body="", label="x")
        store.save_global(state)
    issue = rig.world.issues[state.weekly_issue]
    rig.world.answer(issue.number, f"止めて {card}")
    before = len(issue.comments)
    rig.step()
    return [comment.body for comment in issue.comments[before:] if comment.by_runner]


@pytest.mark.parametrize("answer", ["1", "3"])
def test_a_card_waiting_for_its_stages_can_be_stopped(rig: Rig, answer: str) -> None:
    """台帳の版の検査などで待っている段の比較中のカードは、分析中と同じに止めて問う（T44）。「続ける」
    で段の比較中へ戻り、「終える」で終わる。"""
    _put_card(rig, CARD_ID, reasons=(None,))
    _ledger(rig).unreachable = True
    _waits(rig)
    assert _stop_command(rig) == []
    card = rig.card(CARD_ID)
    assert (card["phase"], card["return_phase"]) == ("C13", "CT")
    issue = rig.world.issue_for("HUMAN_CARD_STOP")
    assert "CT 段の比較中" in issue.body
    _ledger(rig).unreachable = False
    rig.step()
    assert not _spawned(rig, "run-stage")  # 止めている間は起動しない
    rig.world.answer(issue.number, answer)
    rig.step()
    assert issue.closed
    if answer == "3":
        assert _phase(rig) == "CT" and len(_spawned(rig, "run-stage")) == 1
    else:
        assert _phase(rig) == "C14" and rig.card(CARD_ID)["outcome"] == "HUMAN_CARD_STOP"
        assert not _spawned(rig, "run-stage")


@pytest.mark.parametrize(
    ("kind", "words"),
    [("run-stage", "段"), ("write-stage-table", "表の作成"), ("report", "レポートの作り直し")],
)
def test_a_stage_process_is_not_stopped_by_the_card_command(
    rig: Rig, kind: str, words: str
) -> None:
    """実行中の物は途中で止めない（分析中・事前スクリーニング中・計算の実行中と同じ）。"""
    buildable = None if kind == "run-stage" else "STAGE_SAME_AS_OTHER"
    _put_card(rig, CARD_ID, reasons=(buildable,))
    rig.step()
    if kind == "report":
        rig.procs.finish("write-stage-table", 0)
        rig.step()
    (reply,) = _stop_command(rig)
    assert reply.startswith(f"{CARD_ID} は段の比較の{words}が実行中。終わってからもう一度書く")
    assert _phase(rig) == "CT" and not rig.procs.signals
    assert _spawned(rig, kind)[0]["pid"] in rig.procs.alive_pids


# --- 止まった時と、起動し直し（E6・E7） --------------------------------------------------------


class _Crash(BaseException):
    """Voyager Research Engine が途中で止まった。"""


@pytest.mark.parametrize("when", ["before", "after"])
def test_a_crash_around_the_launch_never_starts_the_same_stage_twice(
    rig: Rig, when: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.fixtures.research_runner import FakeProcs

    _put_card(rig, CARD_ID, reasons=(None,))
    original = FakeProcs.spawn

    def crash(self: FakeProcs, command: Any, **kw: Any) -> int:
        if when == "after":
            original(self, command, **kw)
        raise _Crash

    if when == "before":
        # 段の起動の印を書いた後、カードの状態にプロセスの記録を書く前に止まった。
        def stop(self: Runner, *args: Any, **kw: Any) -> None:
            raise _Crash

        monkeypatch.setattr(Runner, "_spawn", stop)
    else:
        monkeypatch.setattr(FakeProcs, "spawn", crash)
    with pytest.raises(_Crash):
        rig.step()
    monkeypatch.undo()
    rig.paths.lock_path.unlink(missing_ok=True)
    rig.step()
    rig.step(minutes=20)
    assert len(_spawned(rig, "run-stage")) == 1
    _finish_stage(rig, 0)
    rig.step()
    assert _settled(rig) == [("result", None)]


def test_ending_the_card_stops_the_stage_and_cleans_up(rig: Rig) -> None:
    """表 2-A の T3 × E7: 段のプロセスを止めてから終え、表は書かない。"""
    _put_card(rig, CARD_ID, reasons=(None,))
    rig.step()
    pid = _spawned(rig, "run-stage")[0]["pid"]
    work = rig.paths.version_dir(EXPERIMENT, 1) / "stages" / ".work-abc"
    work.mkdir(parents=True)
    runner = rig.runner()
    store = StateStore(rig.paths.state_dir)
    card, state = store.load_card(CARD_ID), store.load_global()
    assert state is not None
    ctx = runner_module._Context(state, {CARD_ID: card}, rig.clock.now(), rig.world.main)
    card.phase, card.return_phase = "C13", "CT"  # 止まっている間に「このカードを終える」と答えた
    assert runner._begin_end(ctx, card, "HUMAN_ENDED")
    store.save_card(card)
    assert (pid, signal.SIGTERM) in rig.procs.signals
    rig.step()
    rig.step()
    assert _phase(rig) == "C14" and not work.exists()
    assert not _spawned(rig, "write-stage-table")
    assert not rig.paths.stage_worktree(CARD_ID).exists()


@pytest.mark.parametrize(("kind", "code"), [("write-stage-table", 1), ("report", 4)])
def test_a_table_or_report_failure_goes_on_to_the_analysis_with_a_notice(
    rig: Rig, kind: str, code: int
) -> None:
    _put_card(rig, CARD_ID, reasons=("STAGE_SAME_AS_OTHER",))
    rig.step()
    if kind == "report":
        rig.procs.finish("write-stage-table", 0)
        rig.step()
    rig.procs.finish(kind, code)
    rig.step()
    assert _phase(rig) == "C7" and f"終了コード {code}" in _notices(rig)
    _untouched(rig)


# --- 許可の一覧（人間の決定 1 = A） ------------------------------------------------------------


def test_only_the_two_fixed_forms_are_listed() -> None:
    run = run_stage_command(CARD_ID, 1, snapshots="/s", out="/o")
    table = stage_table_command(CARD_ID, out="/o", unavailable=["1=STOPPED_MIDWAY"])
    assert unlisted_command(run, ODYSSEY, ledger_checked=True) is None
    assert unlisted_command(table, ODYSSEY) is None
    head = run[:6]
    refused = [
        run,  # 台帳の版の検査に通っていない印
        [*head, "run-stage", CARD_ID, "--card-rerun", *run[10:]],
        [item for item in run if item != "--ledger-switched"],
        [*run, "--swap-tables", "/x"],
        [*head, "run-stage", CARD_ID, "--stage", "3", *run[10:]],
        [*head, "run-stage", "../x", *run[8:]],
        [*head, "record-stages", CARD_ID],
        [*head, "write-stage", CARD_ID, "--stage", "0", "--out", "/o"],
        [*head, "--repo", "/x", *table[6:]],
        [*table, "--unavailable"],
        [*table, "--unavailable", "card=STOPPED_MIDWAY"],
        head,
        ["uv", "run", "--frozen", "python", "-c", "print()"],
    ]
    for command in refused:
        checked = command is not run
        assert unlisted_command(command, ODYSSEY, ledger_checked=checked) is not None, command


def test_the_ledger_argument_is_listed_only_as_the_expected_place() -> None:
    """台帳の場所は、起動する側が言った場所と同じで、決まった位置にあるときだけ通す。"""
    plain = run_stage_command(CARD_ID, 1, snapshots="/s", out="/o")
    run = run_stage_command(CARD_ID, 1, snapshots="/s", out="/o", ledger_root="/exec")
    assert run == [*plain, "--ledger-root", "/exec"]

    def refused(command: list[str], root: str | None, checked: bool = True) -> bool:
        found = unlisted_command(command, ODYSSEY, ledger_checked=checked, ledger_root=root)
        return found is not None

    assert not refused(run, "/exec") and not refused(plain, None)
    assert refused(run, "/exec", checked=False)
    assert refused(run, None) and refused(run, "/other") and refused(plain, "/exec")
    assert refused([*plain, "--ledger-root"], "/exec")
    assert refused([*run, "--ledger-root", "/exec"], "/exec")
    assert refused([*plain[:-1], "--ledger-root", "/exec", plain[-1]], "/exec")


def test_the_tool_accepts_the_two_fixed_forms(monkeypatch: pytest.MonkeyPatch) -> None:
    """組み立てたコマンドを、仮説カードのツールが同じ意味で読む（実行はしない）。"""
    from tools.ops.hypothesis_cards import cli

    seen: list[Any] = []

    def note(args: Any) -> int:
        seen.append(args)
        return 0

    monkeypatch.setattr(cli, "_run_stage", note)
    monkeypatch.setattr(cli, "_write_stage_table", note)
    cli.main(run_stage_command(CARD_ID, 2, snapshots="/s", out="/o")[6:])
    cli.main(stage_table_command(CARD_ID, out="/o", unavailable=["1=TURNED_OFF"])[6:])
    cli.main(run_stage_command(CARD_ID, 2, snapshots="/s", out="/o", ledger_root="/e")[6:])
    run, table, local = seen
    assert run.ledger_root is None and local.ledger_root == Path("/e")
    assert (run.card, run.stage, run.card_rerun, run.ledger_switched) == (CARD_ID, 2, False, True)
    assert (run.snapshots, run.out) == (Path("/s"), Path("/o"))
    assert (table.card, table.out, table.unavailable) == (CARD_ID, Path("/o"), ["1=TURNED_OFF"])


def test_the_output_of_the_command_is_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """段のコマンドが本当に出す文から、理由の識別子と秒を読む。"""
    from types import SimpleNamespace

    from odyssey_fx.evaluation.domain.stage_run import StageRefusal, StageRefusalReason
    from tools.ops.hypothesis_cards import run_stage as command

    def output(outcome: object) -> stage_runs.StageOutput:
        monkeypatch.setattr(command, "_request", lambda *_: None)
        monkeypatch.setattr(command, "run_stage", lambda *_, **__: outcome)
        command.run_card_stage(
            tmp_path,
            CARD_ID,
            SimpleNamespace(number=0),  # type: ignore[arg-type]
            artifacts_root=tmp_path,
            snapshots_root=tmp_path,
            swap_tables_root=None,
            ledger_switched=True,
        )
        (tmp_path / "output.log").write_text(capsys.readouterr().out, encoding="utf-8")
        return stage_runs.read_output(tmp_path)

    refused = output(StageRefusal(StageRefusalReason.NOTHING_SELECTED, "人工の理由（括弧）"))
    assert (refused.reason, refused.seconds) == ("NOTHING_SELECTED", None)
    (tmp_path / "result").touch()
    done = output(
        SimpleNamespace(
            result=SimpleNamespace(failure=None),
            path=tmp_path / "result",
            ledger_execution=1,
            elapsed_seconds=12.34,
        )
    )
    assert (done.reason, done.seconds) == (None, 12.3)


def test_an_unlisted_stage_command_stops_everything_instead_of_running(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        runner_module,
        "run_stage_command",
        lambda card, number, **places: [
            *run_stage_command(card, number, **places),
            "--card-rerun",
        ],
    )
    _put_card(rig, CARD_ID, reasons=(None,))
    rig.step()
    assert not rig.procs.spawned
    assert [item["reason"] for item in rig.state()["reasons"]] == ["COST_RISK"]


def test_the_status_command_shows_the_stop_of_the_stage_launches(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    from tools.ops.research_runner import cli

    open_global_reasons(rig, "STAGE_FAILED_TWICE")
    assert cli._status(rig.world.repo) == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert first.startswith("全体: G0 稼働（未解除の理由: なし）")
    assert "段の比較の段の起動だけ止まっている（未解除の理由: STAGE_FAILED_TWICE" in first


# --- 部品 ------------------------------------------------------------------------------------


def test_the_copied_values_match_the_command_and_the_table() -> None:
    from odyssey_fx.app.parallel_search import EXECUTION_LOCK_FILE
    from odyssey_fx.app.stage_run import _WORK_PREFIX

    assert COMMAND_LOCKED == stage_runs.LOCKED
    assert EXECUTION_LOCK_FILE == stage_runs._EXECUTION_LOCK
    assert _WORK_PREFIX == stage_runs._WORK_PREFIX
    used = {
        *("PROGRAM_DIFFERS", "PROGRAM_UNAVAILABLE", "LAUNCH_HALTED", "TURNED_OFF"),
        *("TOOL_FAILED", "STOPPED_MIDWAY", "RESULT_NOT_RECORDED"),
    }
    assert used <= DECLARABLE_REASONS


def test_the_cleanup_removes_only_the_work_folders(tmp_path: Path) -> None:
    """`.work-` で始まる本物のフォルダだけを消し、リンクはたどらず、ロックの間は消さない。"""
    import fcntl

    version = tmp_path / "runs" / "experiments" / "e" / "v1"
    stages = version / "stages"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").touch()
    (stages / ".work-a" / "deep").mkdir(parents=True)
    (stages / ".work-a" / "link").symlink_to(outside)
    (stages / ".work-link").symlink_to(outside)
    (stages / ".work-file").touch()
    (stages / "stage0").mkdir()
    (version / "execution.lock").touch()
    with (version / "execution.lock").open("r+") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(OSError, match="ロック"):
            clean_work_folders(tmp_path, version)
    assert (stages / ".work-a").is_dir()
    clean_work_folders(tmp_path, version)
    assert sorted(os.listdir(stages)) == [".work-file", ".work-link", "stage0"]
    assert (outside / "keep").exists()

    linked = tmp_path / "runs" / "experiments" / "f"
    linked.symlink_to(version.parent)
    with pytest.raises(OSError, match="リンク"):
        clean_work_folders(tmp_path, linked / "v1")


def test_a_cleanup_failure_is_noticed_and_tried_again(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _put_card(rig, CARD_ID, reasons=(None,))
    rig.step()
    work = rig.paths.version_dir(EXPERIMENT, 1) / "stages" / ".work-abc"
    work.mkdir(parents=True)

    def refuse(repo: Path, version_dir: Path) -> None:
        raise OSError("偽物: 消せない")

    with monkeypatch.context() as patch:
        patch.setattr(runner_module, "clean_work_folders", refuse)
        rig.procs.alive_pids.clear()
        rig.step()
    assert work.is_dir() and "作業用のフォルダを消せない" in _notices(rig)
    rig.step()
    assert not work.exists() and not _stages(rig)["unclean"]


def test_the_work_folder_of_a_running_stage_is_not_mirrored() -> None:
    base = f"runs/experiments/{EXPERIMENT}/v1/stages"
    assert not is_result_object(f"{base}/.work-abc/runs/x.parquet")
    assert is_result_object(f"{base}/stage0/{'a' * 64}.json")
    assert is_result_object(f"{base}/table/x.json")


@pytest.mark.parametrize(
    "raw",
    [b"[]", b"stages: {}", b"stages: {items: []}", b"stages: {items: [{number: 1}]}", b"\xff"],
)
def test_a_broken_stage_list_is_a_tool_failure(rig: Rig, raw: bytes) -> None:
    path = f"research/loops/{CARD_ID}/prereg_v1.yaml"
    main = rig.world.put_on_main({path: raw})
    with pytest.raises(ToolFailure):
        listed_stages(rig.world.view(main), CARD_ID)


def test_the_state_the_log_and_the_notices_hold_no_scores(rig: Rig) -> None:
    """段の成績の値は、状態・出来事・知らせ・1 歩の行に出ない。"""
    _put_card(rig, CARD_ID, reasons=(None,))
    rig.step()
    path = _result_path(rig, 0)
    path.parent.mkdir(parents=True)
    path.write_text('{"net_return_rate": "0.98765"}', encoding="utf-8")
    _rows(rig, _row(0, "STARTED"))
    rig.procs.finish("run-stage", 1, "段 0: 出せない — 0.98765（人工）\n  時間: 3.0 秒\n")
    notes = [*rig.step(), *rig.step()]
    texts = [path.read_text(encoding="utf-8") for path in rig.paths.state_dir.rglob("*.json")]
    texts += [rig.paths.events_path.read_text(encoding="utf-8"), _notices(rig), *notes]
    assert "stage_ended" in rig.paths.events_path.read_text(encoding="utf-8")
    assert not [text for text in texts if "0.98765" in text]
