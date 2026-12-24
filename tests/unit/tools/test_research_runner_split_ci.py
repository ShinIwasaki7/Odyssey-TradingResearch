"""本体の CI のジョブが分かれた後の、検査の読み方と時計（D33 第15節。D52 の決定 38・42〜46・48、
仮置き 53・54。D52 の実装 PR 7）の試験。

検査の一覧は、3 台に分けた形を本物の GitHub で試した計測（PR #601・#606。D52 第2.12節・第2.13節）で
読めた一覧と同じ形の作り物で、本物の GitHub には触れない（`gh` は呼ばない）。「受入 n」は D33
第15.5節の番号。成績の数値は扱わない。
"""

from __future__ import annotations

import itertools
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.fixtures.research_runner import FakeGitHub, FakePr, Rig, make_rig
from tests.unit.tools.test_research_runner_stall import (
    CARD_ID,
    QUEUE,
    RAW,
    STALL_STEPS,
    _place,
    _reasons,
    _stall_issues,
    _state,
    _steps,
)
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import adapters
from tools.ops.research_runner.adapters import (
    BODY_WORKFLOW,
    REQUIRED_CHECKS,
    checks_from_rollup,
    required_checks_from_rollup,
)
from tools.ops.research_runner.ports import Checks, PrState, RequiredCheck

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

ROOT = Path(__file__).resolve().parents[3]
SUMMARY, LEDGER = REQUIRED_CHECKS
STATIC = "lint / types / imports"
#: `gh` が未設定の時刻を書き出す形（計測の一覧の `completedAt`）。
UNSET = "0001-01-01T00:00:00Z"
FIRST, SECOND = 51471755571, 51471916142

type Row = dict[str, Any]


def _at(clock: str) -> str:
    return clock if clock in ("", UNSET) else f"2026-12-24T{clock}Z"


def _row(name: str, state: str, started: str, run: int, workflow: str = BODY_WORKFLOW) -> Row:
    """一覧の 1 行。`state` は終わっていない様子（`QUEUED`・`IN_PROGRESS`）か、終わった結論。"""
    waiting = state in ("QUEUED", "IN_PROGRESS")
    return {
        "__typename": "CheckRun",
        "name": name,
        "workflowName": workflow,
        "status": state if waiting else "COMPLETED",
        "conclusion": "" if waiting else state,
        "startedAt": _at(started),
        "completedAt": UNSET if waiting else _at(started),
        "detailsUrl": f"https://github.com/o/r/actions/runs/{run}/job/159081667222",
    }


def _ledger(state: str, started: str = "00:18:55", run: int = 51471756199) -> Row:
    return _row(LEDGER, state, started, run, "Ledger and routine PR")


def _split(run: int, minute: int, shards: tuple[str, ...], summary: str | None) -> list[Row]:
    """分けた形の 1 本の実行（`00:<minute>` に始まる）。`summary` が `None` なら、まとめ役はまだ
    一覧に無い。"""
    rows = [
        _row(STATIC, "SUCCESS", f"00:{minute:02}:06", run),
        _row("scope", "SUCCESS", f"00:{minute:02}:06", run),
    ]
    rows += [
        _row(f"tests ({number}/{len(shards)})", state, f"00:{minute:02}:3{number}", run)
        for number, state in enumerate(shards, 1)
    ]
    if summary is not None:
        rows.insert(0, _row(SUMMARY, summary, f"00:{minute + 2:02}:45", run))
    return rows


RUNNING = ("IN_PROGRESS",) * 3
PASSED = ("SUCCESS",) * 3
CANCELLED = ("CANCELLED",) * 3
#: 1 台が先に落ち、ほかの台が走っている（計測の 20:02:53 の形）。
ONE_DOWN = _split(FIRST, 18, ("FAILURE", "IN_PROGRESS", "IN_PROGRESS"), None)
#: 閉じて開き直した PR の 1 本目（取り消し。まとめ役は落ち。計測の 00:20:16 の形）。
REPLACED = _split(FIRST, 18, CANCELLED, "FAILURE")
#: 1 本目の落ちが残り、2 本目が合格した形（計測の 00:22:52）。
STALE_LEFT = [*REPLACED, *_split(SECOND, 25, PASSED, "SUCCESS"), _ledger("SUCCESS")]


def _read(rollup: list[Row]) -> tuple[Checks, RequiredCheck, RequiredCheck]:
    required = dict(required_checks_from_rollup(rollup))
    return checks_from_rollup(rollup), required[SUMMARY], required[LEDGER]


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    made = make_rig(tmp_path)
    made.world.put_on_main({QUEUE: RAW})
    return made


def _show(rig: Rig, rollup: list[Row], kind: str = "prereg") -> FakePr:
    pull = _place(rig, kind)
    pull.rollup = rollup
    return pull


def _clock(rig: Rig) -> str | None:
    clock = rig.card(CARD_ID)["pr"]["merge_watch"]["clock"]
    return None if clock is None else str(clock)


# --- 受入 1: 第15.3節の表の 9 ます ----------------------------------------------------------------

_LEDGER_CELLS: dict[str, list[list[Row]]] = {
    "落ち": [[_ledger("FAILURE")]],
    "待ち": [[_ledger("QUEUED")], [_ledger("IN_PROGRESS")]],
    "ほか": [
        [_ledger("SUCCESS")],
        [],
        [_ledger("FAILURE"), _ledger("SUCCESS", "00:19:58", 51471916294)],
    ],
}
#: （本体の CI, 台帳の検査）→（本体の CI の一覧, 落ちと読むか, 時計）。
_CELLS: list[tuple[str, str, list[Row], bool, str | None]] = [
    ("起動していない", "落ち", [], True, None),
    ("起動していない", "待ち", [], False, "wait"),
    ("起動していない", "ほか", [], False, "end"),
    ("走っている", "落ち", ONE_DOWN, True, "wait"),
    ("走っている", "待ち", ONE_DOWN, False, "wait"),
    ("走っている", "ほか", ONE_DOWN, False, "wait"),
    # 終わった: 今の読み方のまま（合格と落ちの両方を見る）。
    ("終わった・合格", "落ち", _split(FIRST, 18, PASSED, "SUCCESS"), True, None),
    ("終わった・合格", "待ち", _split(FIRST, 18, PASSED, "SUCCESS"), False, "wait"),
    ("終わった・合格", "ほか", _split(FIRST, 18, PASSED, "SUCCESS"), False, "end"),
    ("終わった・落ち", "落ち", _split(FIRST, 18, ("FAILURE", *PASSED[1:]), "FAILURE"), True, None),
    (
        "終わった・落ち",
        "待ち",
        _split(FIRST, 18, ("FAILURE", *PASSED[1:]), "FAILURE"),
        True,
        "wait",
    ),
    ("終わった・落ち", "ほか", _split(FIRST, 18, ("FAILURE", *PASSED[1:]), "FAILURE"), True, None),
]


@pytest.mark.parametrize(
    ("body", "failed", "clock", "ledger"),
    [
        pytest.param(rows, failed, clock, ledger, id=f"{name}-{column}-{index}")
        for name, column, rows, failed, clock in _CELLS
        for index, ledger in enumerate(_LEDGER_CELLS[column])
    ],
)
def test_every_cell_of_the_table_decides_the_reading_and_the_clock(
    rig: Rig, body: list[Row], failed: bool, clock: str | None, ledger: list[Row]
) -> None:
    """落ちと読むます目だけで走らせ直し、時計は表のとおり。どのますでも、必須の検査 2 つが合格と
    読めたときのほかは merge を頼まない。"""
    pull = _show(rig, [*body, *ledger])
    rig.step()
    assert (checks_from_rollup([*body, *ledger]) is Checks.FAIL) is failed
    assert pull.reruns == int(failed)
    assert _clock(rig) == clock
    ready = {verdict for _, verdict in required_checks_from_rollup([*body, *ledger])}
    assert bool(rig.world.merge_calls) is (ready == {RequiredCheck.READY})


def test_the_summary_is_pending_while_the_shards_run_and_missing_before_they_start() -> None:
    ledger = _ledger("SUCCESS")
    assert _read([*_split(FIRST, 18, RUNNING, None), ledger]) == (
        Checks.PENDING,
        RequiredCheck.PENDING,
        RequiredCheck.READY,
    )
    # 台がすべて終わり、まとめ役が出る前と、待ちで出た後（計測では 1 秒以内と、6〜16 秒）。
    for summary in (None, "QUEUED", "IN_PROGRESS"):
        finished = [*_split(FIRST, 18, ("FAILURE", *PASSED[1:]), summary), ledger]
        assert _read(finished)[:2] == (Checks.PENDING, RequiredCheck.PENDING), summary
    # 走らせ直しを頼んだ直後の約 5 秒は、本体の CI の行が 1 つも無い（「起動していない」）。
    assert _read([ledger])[1:] == (RequiredCheck.MISSING, RequiredCheck.READY)


def test_a_finished_summary_does_not_end_the_run_while_another_row_is_unsettled() -> None:
    """まとめ役が終わっていても、同じ実行に終わっていない行があれば「走っている」（第15.2節の表の
    「終わった」の後半）。"""
    for state in ("QUEUED", "IN_PROGRESS"):
        rollup = [*_split(FIRST, 18, ("SUCCESS", "SUCCESS", state), "FAILURE"), _ledger("SUCCESS")]
        assert _read(rollup)[:2] == (Checks.PENDING, RequiredCheck.PENDING), state


def test_another_workflow_that_failed_is_read_without_waiting() -> None:
    """本体の CI の外の検査は、台帳でなくても今のまますぐ落ちと読む（D52 の仮置き 56）。"""
    other = _row("other", "FAILURE", "00:18:50", 7, "Other")
    outside = {"__typename": "StatusContext", "context": "ci/outside", "state": "FAILURE"}
    for row in (other, outside):
        assert checks_from_rollup([*ONE_DOWN, _ledger("SUCCESS"), row]) is Checks.FAIL


# --- 受入 2: 1 台が先に落ちても、走らせ直しの 1 回を空振りで使わない ------------------------------


def test_one_failed_shard_is_rerun_once_only_after_the_run_ends(rig: Rig) -> None:
    pull = _show(rig, [*ONE_DOWN, _ledger("SUCCESS")])
    _steps(rig, 3)
    assert pull.reruns == 0 and not rig.card(CARD_ID)["retries"]
    ended = [*_split(FIRST, 18, ("FAILURE", *PASSED[1:]), "FAILURE"), _ledger("SUCCESS")]
    pull.rollup = ended
    rig.step()
    assert pull.reruns == 1 and _reasons(rig) == set()
    # 走らせ直しの間は、前の回の落ちた台もまとめ役も一覧に無い（計測の 20:16:49 の形）。
    pull.rollup = [
        *_split(FIRST, 18, ("SUCCESS", "SUCCESS"), None),
        _row("tests (3/3)", "IN_PROGRESS", "00:30:43", FIRST),
        _ledger("SUCCESS"),
    ]
    rig.step()
    assert pull.reruns == 1 and _reasons(rig) == set()
    pull.rollup = ended
    rig.step()
    assert pull.reruns == 1 and _reasons(rig) == {"CI_FAILED"}


# --- 受入 3・8・9: 同じ head の 2 本の実行（仮置き 53・54） ---------------------------------------


def test_an_old_failure_is_not_read_while_the_second_run_is_running(rig: Rig) -> None:
    pull = _show(rig, [*REPLACED, *_split(SECOND, 25, RUNNING, None), _ledger("SUCCESS")])
    _steps(rig, 3)
    assert pull.reruns == 0 and _reasons(rig) == set() and _clock(rig) == "wait"


def test_an_older_run_rerun_after_the_second_run_passed_is_the_newest(rig: Rig) -> None:
    """2 本目が合格した後に 1 本目を走らせ直している: 始まりの時刻がいちばん新しい行は 1 本目の物。
    1 台が先に落ちても「まだ」（実行の識別子の大きさでは決めない）。"""
    pull = _show(
        rig,
        [
            _row(STATIC, "SUCCESS", "00:18:06", FIRST),
            _row("tests (1/3)", "FAILURE", "00:40:31", FIRST),
            _row("tests (2/3)", "IN_PROGRESS", "00:40:32", FIRST),
            _row("tests (3/3)", "QUEUED", "00:40:30", FIRST),
            *_split(SECOND, 25, PASSED, "SUCCESS"),
            _ledger("SUCCESS"),
        ],
    )
    _steps(rig, 2)
    assert pull.reruns == 0 and rig.world.merge_calls == [] and _clock(rig) == "wait"


@pytest.mark.parametrize("unset", ["", UNSET])
def test_a_waiting_row_without_a_start_time_means_running(unset: str) -> None:
    waiting = _row("scope", "QUEUED", unset, SECOND)
    for rollup in ([*REPLACED, waiting], [waiting, *REPLACED]):
        assert _read([*rollup, _ledger("SUCCESS")])[:2] == (Checks.PENDING, RequiredCheck.PENDING)


def test_two_runs_started_at_the_same_time_use_the_later_row() -> None:
    ended = _row(SUMMARY, "FAILURE", "00:20:12", FIRST)
    # まとめ役がまだ無い実行。最後の行の始まりが、もう 1 本のまとめ役と同じ時刻。
    going = _row("scope", "SUCCESS", "00:20:12", SECOND)
    assert _read([ended, going])[0] is Checks.PENDING
    assert _read([going, ended])[0] is Checks.FAIL


@pytest.mark.parametrize("unset", ["", UNSET])
def test_a_finished_row_without_a_start_time_is_ordered_by_its_end_time(unset: str) -> None:
    """いちばん新しい実行は始まりの時刻で選び、無ければ終わりの時刻で代える（D52 の仮置き 57）。"""
    ended = _row(SUMMARY, "FAILURE", "00:20:12", FIRST)
    replaced = _row("scope", "SUCCESS", unset, SECOND)
    later = {**replaced, "completedAt": _at("00:20:13")}
    earlier = {**replaced, "completedAt": _at("00:20:11")}
    assert _read([later, ended])[0] is Checks.PENDING  # 2 本目が新しく、まとめ役がまだ無い
    assert _read([earlier, ended])[0] is Checks.FAIL


@pytest.mark.parametrize("url", [None, "", "https://github.com/o/r/runs/159081667222"])
def test_a_row_without_a_run_identifier_is_a_tool_failure(url: str | None) -> None:
    broken = {**_row("scope", "SUCCESS", "00:18:06", FIRST), "detailsUrl": url}
    for read in (checks_from_rollup, required_checks_from_rollup):
        with pytest.raises(ToolFailure, match="実行の識別子"):
            read([broken, _ledger("SUCCESS")])
    # 本体の CI でない行の識別子は使わない。
    assert checks_from_rollup([{**_ledger("SUCCESS"), "detailsUrl": url}]) is Checks.PASS


def test_a_different_shard_count_still_reads_as_a_failure(rig: Rig) -> None:
    """2 本目に無い名前の台の取り消しが残ると、2 本目が合格していても落ち（決定 48: 直さない）。"""
    pull = _show(rig, [*REPLACED, *_split(SECOND, 25, ("SUCCESS",), "SUCCESS"), _ledger("SUCCESS")])
    rig.step()
    assert pull.reruns == 1 and rig.world.merge_calls == []
    rig.step()
    assert _reasons(rig) == {"CI_FAILED"}


# --- 受入 4: ジョブが 1 つの今の形では、読みが変わらない ------------------------------------------


def test_the_single_job_reading_does_not_change() -> None:
    """ジョブが 1 つの形の一覧（本体の CI 0〜2 本 × 台帳 0〜1 本の、すべての様子の組）で、「走って
    いる」の読みを足す前の読み（一覧のすべてを検査ごとに読む）と同じになる。"""
    states = ("SUCCESS", "FAILURE", "CANCELLED", "SKIPPED", "QUEUED", "IN_PROGRESS")
    times = ("00:18:53", "00:20:15", "")
    single = [
        _row(SUMMARY, state, started, run)
        for run in (FIRST, SECOND)
        for state, started in itertools.product(states, times)
    ]
    first, second = single[: len(single) // 2], single[len(single) // 2 :]
    bodies: list[list[Row]] = [[], *([row] for row in first)]
    bodies += [list(pair) for pair in itertools.product(first, second)]
    ledgers: list[list[Row]] = [[], *([_ledger(state)] for state in states)]
    for body, ledger in itertools.product(bodies, ledgers):
        rollup = [*body, *ledger]
        assert checks_from_rollup(rollup) is adapters._latest_checks(rollup), rollup
        expected = [
            adapters._required_verdict(
                [
                    (str(row["startedAt"] or row["completedAt"]), index, row)
                    for index, row in enumerate(rollup)
                    if row["name"] == name
                ]
            )
            for name in REQUIRED_CHECKS
        ]
        assert [verdict for _, verdict in required_checks_from_rollup(rollup)] == expected, rollup


# --- 受入 5: ワークフローの名前 -------------------------------------------------------------------


def test_the_body_workflow_name_matches_the_workflow_file() -> None:
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    ledger = yaml.safe_load((ROOT / ".github/workflows/ledger.yml").read_text(encoding="utf-8"))
    assert ci["name"] == BODY_WORKFLOW != ledger["name"]


# --- 受入 6: 古い落ちが残る PR の渡し方（決定 45） ------------------------------------------------


@pytest.mark.parametrize("kind", ["prereg", "exec", "cards"])
def test_a_reopened_pr_with_a_stale_failure_is_handed_over_with_its_history(
    rig: Rig, kind: str
) -> None:
    pull = _show(rig, STALE_LEFT, kind)
    rig.github.close_pr(pull.number)
    rig.world.reopen(pull.number)  # 1 歩の間に閉じて開き直された
    _steps(rig, STALL_STEPS - 1)
    assert _stall_issues(rig) == [] and pull.reruns == 0
    rig.step()
    (issue,) = _stall_issues(rig)
    assert f"{SUMMARY} = 合格（同じ名前の取り消し以外の古い落ちが残る）" in issue.body
    assert "実行器は merge を頼まない: 閉じられたことがある PR" in issue.body
    assert "D25 第6.4節の手順" in issue.body
    assert "2. 時計だけ戻す（この PR は実行器が merge しない。手で merge する）" in issue.body
    assert "確かめ直して merge を頼み直す" not in issue.body
    assert rig.world.merge_calls == [] and _state(pull) is PrState.OPEN
    # 次の歩でも同じ問いのまま（答えの組を問い直さない）。
    rig.step()
    assert len(_stall_issues(rig)) == 1 and issue.comments == []


@pytest.mark.parametrize(
    ("body", "minutes"),
    [
        (_split(FIRST, 18, PASSED, "SUCCESS"), 30),  # 終わりの時計
        (_split(FIRST, 18, RUNNING, None), 90),  # 待ちの時計
    ],
)
def test_a_stale_ledger_failure_also_reads_the_history(
    rig: Rig, body: list[Row], minutes: int
) -> None:
    """古い落ちが台帳の検査の側に残る PR でも、どちらの時計で止まっても、歴史を読む。"""
    stale = [_ledger("FAILURE"), _ledger("SUCCESS", "00:19:58", 51471916294)]
    pull = _show(rig, [*body, *stale])
    rig.github.close_pr(pull.number)
    rig.world.reopen(pull.number)
    _steps(rig, minutes // 5)
    assert _stall_issues(rig) == []
    rig.step()
    (issue,) = _stall_issues(rig)
    assert f"{LEDGER} = 合格（同じ名前の取り消し以外の古い落ちが残る）" in issue.body
    assert "実行器は merge を頼まない: 閉じられたことがある PR" in issue.body
    assert "2. 時計だけ戻す（この PR は実行器が merge しない。手で merge する）" in issue.body


def test_an_unreadable_history_is_written_and_answer_two_stays(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self: FakeGitHub, number: int) -> bool:
        raise ToolFailure("gh api events: 502")

    monkeypatch.setattr(FakeGitHub, "was_closed", broken)
    _show(rig, STALE_LEFT)
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    assert "実行器は merge を頼まない: PR の出来事の歴史を読めない" in issue.body
    assert "2. 確かめ直して merge を頼み直す —" in issue.body
    assert _reasons(rig) == {"MERGE_STALLED"}


def test_a_stale_failure_without_a_close_keeps_the_usual_text(rig: Rig) -> None:
    _show(rig, STALE_LEFT)
    _steps(rig, STALL_STEPS)
    (issue,) = _stall_issues(rig)
    assert "実行器は merge を頼まない" not in issue.body
    assert "2. 確かめ直して merge を頼み直す —" in issue.body


# --- 受入 7: 「起動していない」と「走っている」が入れ替わると、時計は 0 から（決定 46） -----------


def test_the_clock_restarts_when_the_body_starts_or_disappears(rig: Rig) -> None:
    absent = [_ledger("SUCCESS")]
    going = [*_split(FIRST, 18, RUNNING, None), *absent]
    pull = _show(rig, absent)
    _steps(rig, STALL_STEPS - 1)  # 起動していないまま 25 分（終わりの時計）
    pull.rollup = going
    _steps(rig, 18)  # 走っている 85 分（待ちの時計。通しなら 90 分を超えている）
    assert _stall_issues(rig) == []
    pull.rollup = absent
    _steps(rig, STALL_STEPS - 1)
    assert _stall_issues(rig) == []
    rig.step()
    (issue,) = _stall_issues(rig)
    assert "止まった時計: 検査は終わったが merge されない（30 分" in issue.body


def test_a_running_body_stops_only_after_90_minutes(rig: Rig) -> None:
    _show(rig, [*_split(FIRST, 18, RUNNING, None), _ledger("SUCCESS")])
    _steps(rig, 18)
    assert _stall_issues(rig) == []
    rig.step()
    (issue,) = _stall_issues(rig)
    assert "止まった時計: 検査が終わらない（待ち・実行中が 90 分" in issue.body
