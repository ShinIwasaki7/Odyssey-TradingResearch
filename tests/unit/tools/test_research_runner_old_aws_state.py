"""AWS で計算していた頃の項目が残る古い状態のファイルを、今の Voyager Research Engine・`status`・
進行状況の画面が読めること（D71 §7.13）。

消したコード（D71 §3.11.5 の (2)）が `runs/runner/state/` と `runs/runner/log/` に書いていた AWS の
項目を全部入れた、人工の状態を使う。どれが残っていても、1 歩・`status`・画面が落ちず、全体の停止に
ならず、手元のカードの処理が進む。本物の状態のファイルは読まない。成績の数値は扱わない。
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.place_records import add_to_place, switch_to_s3
from tests.fixtures.research_runner import CARD_ID, QUEUE, RAW, Rig, make_rig
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import cli
from tools.ops.research_runner.baseline_state import BaselinePhase, BaselineRecord, BaselineStore
from tools.ops.research_runner.compute import PlaceStore
from tools.ops.research_runner.reasons import REASONS, options_for
from tools.ops.research_runner.state import (
    RETIRED_REASONS,
    CardState,
    GlobalPhase,
    GlobalState,
    OpenReason,
    StateStore,
)
from tools.viewer import progress_page
from tools.viewer.progress_data import Paths as ViewerPaths
from tools.viewer.progress_data import collect

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

AWS = "h-20270101-aws-done"
SWITCHED = "h-20270101-mac-switched"
AT = "2026-12-20T00:00:00Z"
HOME = "2027-01-02T00:00:00Z"
JOB = f"{AWS}-reproduce-v1-a1"
BASELINE = "baseline_breakout_both_h1_gbpjpy_p6_d1_00000000"

#: 外の仕事の記録の全部の項目（`jobs/<仕事>.json`）。
JOB_RECORD: dict[str, Any] = {
    "job_id": JOB,
    "card_id": AWS,
    "kind": "reproduce",
    "version": 1,
    "attempt": 1,
    "state": "J2",
    "created_at": AT,
    "commit": "0" * 40,
    "launch_failing_since": None,
    "launch_requested_at": AT,
    "instance_id": "i-0",
    "launched_at": AT,
    "deadline_at": AT,
    "ended_at": None,
    "time_limit_seconds": 3600,
    "estimate_seconds": 1800,
    "disk_gib": 34,
    "argv": ["experiment", "reproduce"],
    "runs": ["a" * 64],
    "start_rows_before": None,
    "ending": False,
    "exit_code": None,
    "timed_out": False,
    "conflicts": ["VERSION_DIR_CONFLICT"],
    "status": None,
    "failures": [],
    "note": "launching",
}
#: `runs/runner/state/cloud/` の下の、今は読まないファイル。
CLOUD_FILES: dict[str, Any] = {
    f"jobs/{JOB}.json": JOB_RECORD,
    "unreachable.json": {AWS: AT},
    "strays.json": {"issue": 900, "notified": ["i-0"]},
    "mirrored_bindings.json": {"runs/experiments/x/v1/search/ledger_execution.json": "0" * 64},
    f"mirrored_results/{SWITCHED}.json": {"objects": {}, "pending": {}, "conflict": ["a"]},
    "result_mirror_notices.json": {"issue": 901, "noticed": [SWITCHED], "reproduce_waits": []},
    "ledger_mirror.json": {"etag": None, "broken": True},
    "intake_hold.json": {"reason": "mac_full", "since": AT},
    f"final_copy/{AWS}.json": {
        "schema_version": 1,
        "card_id": AWS,
        "version_prefix": "runs/experiments/c_aws_done/v1",
        "work_root": "/nonexistent/odyssey-workcopy",
        "roots": ["/nonexistent/odyssey-workcopy/private/h-20270101-aws-done--final"],
        "baseline": None,
        "sealed": {"data/snapshots/x/FORWARD_HOLDOUT/bars.parquet": 10},
        "sealed_dirs": ["data/snapshots/x/FORWARD_HOLDOUT"],
        "ready": True,
        "sealed_removed": False,
        "reflected": False,
        "kept": ["final/run-1/attempts/1"],
    },
    f"reflect/{AWS}--attempt-1.json": {"schema_version": 1, "steps": []},
    f"reflect/{AWS}--screening.json": {"schema_version": 1, "steps": []},
    f"reflect/{AWS}--final.json": {"schema_version": 1, "steps": []},
}
#: 出来事の記録の、今は書かない種類。
OLD_EVENTS: tuple[dict[str, Any], ...] = (
    {"kind": "cloud_launched", "card": AWS, "job": JOB},
    {"kind": "cloud_invalid", "job": JOB, "event": "E9"},
    {"kind": "s3_deleted", "files": 3, "bytes": 10, "card": AWS, "place": "run:v1"},
    {"kind": "cloud_stray_terminated", "machines": ["i-0"]},
    {"kind": "cloud_stray_noticed", "machines": ["i-0"]},
    {"kind": "results_mirror_stopped", "card": SWITCHED, "objects": 1},
    {"kind": "results_switched", "card": SWITCHED},
)


def _old_proc(rig: Rig, name: str) -> dict[str, Any]:
    folder = rig.paths.proc_dir(AWS, name, 1)
    folder.mkdir(parents=True, exist_ok=True)
    return {
        "attempt": 1,
        "started_at": AT,
        "slots": 0,
        "state_dir": str(folder),
        "pid": None,
        "job_id": JOB,
        "prior_rows": 0,
    }


def _put_old_state(rig: Rig, *, broken: bool = False) -> None:
    """過去の AWS の項目の全部が入った状態（2 枚とも終わり、手元に持ち帰り済み）。"""
    places = PlaceStore(rig.paths.cloud_dir)
    for card_id in (AWS, BASELINE):
        places.fix(card_id, "aws", AT)
        add_to_place(places, card_id, rule="aws_first", reason="aws_free", inputs={"aws_cards": 0})
        places.mark_brought_home(card_id, HOME, [])
    switch_to_s3(places, SWITCHED)
    places.mark_brought_home(SWITCHED, HOME, [])
    for name, data in CLOUD_FILES.items():
        path = rig.paths.cloud_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{" if broken else json.dumps(data), encoding="utf-8")
    state_dir = rig.paths.state_dir
    share = state_dir / "baselines" / "share" / f"{BASELINE}.json"
    share.parent.mkdir(parents=True)
    share.write_text("{" if broken else json.dumps({"experiment": BASELINE}), encoding="utf-8")
    (rig.paths.runner_dir / "screening" / AWS / "attempts" / "1").mkdir(parents=True)
    (rig.paths.runner_dir / "switched").mkdir(parents=True)
    (rig.paths.runner_dir / "switched" / f"{SWITCHED}.json").write_text("{}", encoding="utf-8")
    BaselineStore(state_dir / "baselines").save(
        BaselineRecord(BASELINE, {"symbol": "GBPJPY"}, phase=BaselinePhase.B2.name, place="aws")
    )
    run = {
        "version": 1,
        "attempt": 1,
        "version_dir": str(rig.paths.version_dir("c_aws_done", 1)),
        "launched_at": AT,
        "launch_commit": "0" * 40,
        "slots": 0,
        "mode": "parallel",
        "finished": True,
        "job_id": f"{AWS}-run-v1-a1",
    }
    store = StateStore(state_dir)
    for card_id, experiment in ((AWS, "c_aws_done"), (SWITCHED, "c_mac_switched")):
        rig.paths.version_dir(experiment, 1).mkdir(parents=True)
        store.save_card(
            CardState(
                card_id=card_id,
                mouth="human",
                phase="C14",
                taken_at=AT,
                symbol="USDJPY",
                experiment=experiment,
                version=1,
                review="NOT_ADVANCE",
                run=dict(run) if card_id == AWS else None,
                procs=(
                    {name: _old_proc(rig, name) for name in ("review", "reproduce", "report-v1")}
                    if card_id == AWS
                    else {}
                ),
                retries={"cloud_lost:report-v1": 1, "cloud_lost:run": 1},
                checks={
                    "gate_passed": True,
                    "held_worker": {"role": "verifier", "attempt": 1},
                    "baseline_copy_tries": {"version": 1, "count": 2},
                    "repro_skip_answers": {"issue": 7, "comments": ["1"]},
                },
            )
        )
    rig.world.record_finished(AWS, SWITCHED)
    reasons = []
    for identifier in sorted(RETIRED_REASONS):
        issue = rig.github.create_issue(title=identifier, body="", label="runner-stop")
        reasons.append(OpenReason(identifier, issue, "", AT, card=AWS))
    store.save_global(
        GlobalState(
            boot_id="boot-1",
            cards=[AWS, SWITCHED],
            reasons=reasons,
            weekly_last_week="2026-11-16",
        )
    )
    log = rig.paths.events_path
    log.parent.mkdir(parents=True, exist_ok=True)
    now = rig.clock.now().strftime("%Y-%m-%dT%H:%M:%SZ")
    log.write_text("".join(json.dumps({"at": now, **item}) + "\n" for item in OLD_EVENTS))


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return make_rig(tmp_path)


def _page(rig: Rig) -> str:
    """5 分ごとの処理が作る進行状況の画面。"""

    def git(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(command), 0, "a" * 40 + "\n", "")

    def rebuild(command: Sequence[str], cwd: Path) -> tuple[int, str]:
        if "--out" in command:
            Path(command[command.index("--out") + 1]).write_text("page", encoding="utf-8")
        return 0, ""

    repo = rig.world.repo
    now = rig.clock.now()
    assert progress_page.tick(repo, now=now, git=progress_page.Git(git), rebuild=rebuild) == 0
    return ViewerPaths(repo).page.read_text(encoding="utf-8")


@pytest.mark.parametrize("broken", [False, True])
def test_status_and_the_page_read_the_old_state_as_running(
    rig: Rig, broken: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    _put_old_state(rig, broken=broken)
    state = StateStore(rig.paths.state_dir).load_global()
    assert state is not None and state.reason_ids() == RETIRED_REASONS
    assert state.stop_reasons() == [] and state.phase is GlobalPhase.G0
    assert cli.main(["status", "--repo", str(rig.world.repo)]) == 0
    out = capsys.readouterr().out
    assert "全体: G0 稼働（未解除の理由: なし）" in out
    assert f"- {AWS}: C14 版 1 場所 AWS" in out
    summary = collect(ViewerPaths(rig.world.repo), rig.clock.now(), None)[0].runner
    assert summary is not None and summary.settings_problem is None
    assert (summary.phase, summary.stop_reasons) == (GlobalPhase.G0, ())
    assert summary.mac_slots_used == 0
    assert not any(name in _page(rig) for name in RETIRED_REASONS)


@pytest.mark.parametrize("broken", [False, True])
def test_steps_go_on_with_the_old_state(rig: Rig, broken: bool) -> None:
    """無くなった止まりは問いの issue を閉じて外し、ほかの項目は読まない。新しいカードは取り出して
    手元で計算を始める。残ったファイルは消さない。"""
    _put_old_state(rig, broken=broken)
    issues = [issue.number for issue in rig.world.open_issues()]
    rig.world.put_on_main({QUEUE: RAW})
    notes = [note for _ in range(3) for note in rig.step()]
    assert not [note for note in notes if "ツールの失敗" in note], notes
    state = rig.state()
    assert state["reasons"] == [] and all(rig.world.issues[number].closed for number in issues)
    assert rig.card(CARD_ID)["phase"] == "C4" and len(rig.wrapper.launched) == 1
    for card_id in (AWS, SWITCHED):
        assert rig.card(card_id)["phase"] == "C14" and not rig.card(card_id)["reasons"]
    assert set(rig.card(AWS)["procs"]) == {"review", "reproduce", "report-v1"}
    assert all((rig.paths.cloud_dir / name).is_file() for name in CLOUD_FILES)


def test_the_weekly_summary_reads_the_old_events(rig: Rig) -> None:
    """前の週の出来事の記録に AWS の出来事が残っていても、週の要約を書ける（`_put_old_state` は
    週の要約が済んだ形なので、ここでは、まだ書いていない週にして、出来事を前の週に置く）。"""
    _put_old_state(rig)
    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    state.weekly_last_week = "2026-11-09"
    store.save_global(state)
    rig.paths.events_path.write_text(
        "".join(json.dumps({"at": "2026-11-18T00:00:00Z", **item}) + "\n" for item in OLD_EVENTS)
    )
    notes = rig.step()
    assert not [note for note in notes if "ツールの失敗" in note], notes
    assert rig.state()["weekly_last_week"] == "2026-11-16"
    summary = [issue for issue in rig.world.issues.values() if issue.label == "runner-weekly"]
    assert len(summary) == 1 and len(summary[0].comments) == 1
    assert summary[0].comments[0].body.startswith("週: 2026-11-16〜2026-11-22\n")
    assert "AWS" not in summary[0].comments[0].body


def test_a_retired_stop_whose_issue_cannot_be_closed_does_not_stop_the_steps(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """issue を閉じられない間も、全体の停止に数えず、答えも読まない。閉じられた 1 歩で外れる。"""
    _put_old_state(rig)
    close = rig.github.close_issue

    def refuse(number: int) -> None:
        raise ToolFailure("gh issue close: 502")

    monkeypatch.setattr(rig.github, "close_issue", refuse)
    notes = rig.step()
    assert any("無くなった止まり CLOUD_BUDGET の issue を閉じられない" in note for note in notes)
    assert {item["reason"] for item in rig.state()["reasons"]} == RETIRED_REASONS
    monkeypatch.setattr(rig.github, "close_issue", close)
    rig.step()
    assert rig.state()["reasons"] == []


def test_a_broken_ledger_copy_mark_does_not_hold_the_ledger_stop(rig: Rig) -> None:
    """S3 の台帳の写しの「壊れている」印が残っていても、台帳の止まりは手元の条件だけで外れる。"""
    _put_old_state(rig)
    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    issue = rig.github.create_issue(title="試験", body="", label="runner-stop")
    state.reasons = [OpenReason("LEDGER_CHECK_FAILED", issue, "", AT)]
    store.save_global(state)
    rig.step()
    assert rig.state()["reasons"] == [] and rig.world.issues[issue].closed


@pytest.mark.parametrize("variant", [None, "held_output", "repro_conflict"])
@pytest.mark.parametrize("identifier", ["VERSION_DIR_CONFLICT", "RUN_ARTIFACT_CONFLICT"])
def test_an_old_conflict_stop_of_a_card_can_still_be_answered(
    rig: Rig, identifier: str, variant: str | None
) -> None:
    """カードの止まりは自動では外さない。答え 1（止めたまま）・2（このカードを終える）を受け、
    無くなった答え 3 は読まない。"""
    _put_old_state(rig)
    assert len(options_for(identifier, variant=variant)) == 2
    store = StateStore(rig.paths.state_dir)
    card = store.load_card(AWS)
    issue = rig.github.create_issue(title="試験", body="", label="runner-stop")
    card.phase, card.return_phase, card.procs = "C13", "C8", {}
    detail = f"外の仕事 {JOB}（reproduce）"
    card.reasons = [OpenReason(identifier, issue, detail, AT, variant=variant)]
    store.save_card(card)
    for answer in ("3", "1"):
        rig.world.answer(issue, answer)
        rig.step()
        assert rig.card(AWS)["phase"] == "C13" and not rig.world.issues[issue].closed
    rig.world.answer(issue, "2")
    rig.step()
    assert rig.card(AWS)["phase"] == "C14" and rig.world.issues[issue].closed


def test_an_old_mirror_conflict_still_stops_everything_until_it_is_answered(rig: Rig) -> None:
    """Mac の計算も止めていた理由は、自動では外さない。答え 1 で止めたまま、答え 2 で外れる。"""
    _put_old_state(rig)
    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    issue = rig.github.create_issue(title="試験", body="", label="runner-stop")
    state.reasons = [OpenReason("BINDING_MIRROR_CONFLICT", issue, "", AT)]
    store.save_global(state)
    rig.world.put_on_main({QUEUE: RAW})
    for answer in (None, "1"):
        if answer is not None:
            rig.world.answer(issue, answer)
        rig.step()
        state = store.load_global()
        assert state is not None and state.phase is GlobalPhase.G1
        assert not rig.world.issues[issue].closed and not rig.wrapper.launched
    rig.world.answer(issue, "2")
    for _ in range(3):
        rig.step()
    assert rig.state()["reasons"] == [] and rig.world.issues[issue].closed
    assert len(rig.wrapper.launched) == 1


def test_the_retired_reasons_are_not_in_the_table() -> None:
    assert not RETIRED_REASONS & set(REASONS)
