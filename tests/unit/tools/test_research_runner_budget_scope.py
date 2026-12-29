"""予算の止まりの範囲（D40 §3.3、実装 PR 2）: `CLOUD_BUDGET` は「AWS の起動」だけを止める。

- 範囲は理由の表で 1 つに決まる（状態のファイルに項目を足さない）。理由は全体の並びに入れたまま、
  全体の停止（`_stopped`）と全体の状態（`phase`）の判定からだけ除く。範囲「カードと全体」
  （`LEDGER_CHECK_FAILED`）と「PR に合わせる」（`MERGE_STALLED`）の全体の側の理由は、いまどおり
  全体の停止（「AWS の起動」の理由と一緒にあっても）。
- 何が止まり何が続くか（D40 §3.3.1 の表の全行）を、予算の止まりだけ・全体の停止だけ・両方の 3 つで
  当てる。
- `status` と週の要約は「AWS の起動」の止まりを分けて出す。翌月の 1 日（UTC）に自動で外れる。
- 組み立てた Voyager Research Engine（`cli.build_runner`）を通す流れ（D40 §8.3 の流れ (3)・(4)）。

データはすべて人工。AWS を呼ばない（計算機・保存先・台帳の口は偽物）。
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from tests.fixtures.hypothesis_cards import card_bytes, card_data
from tests.fixtures.research_runner import (
    CARD_ID,
    EXPERIMENT,
    QUEUE,
    RAW,
    TRIAL,
    FakeGit,
    Rig,
    _inject,
    make_rig,
    open_global_reasons,
)
from tests.fixtures.runner_ci import trial_ledger
from tests.unit.tools.test_research_runner_cloud_flow import (
    EXPERIMENT_CONFIG,
    JOB,
    AwsWorld,
    _aws_card,
    _aws_world,
    _aws_yaml,
    _to_c4,
)
from tests.unit.tools.test_research_runner_final_copy import _final_world
from tools.ops.hypothesis_cards.generate import experiment_path
from tools.ops.research_runner import cli
from tools.ops.research_runner.compute import COMPUTE_PATH, parse_compute
from tools.ops.research_runner.ports import IdeatorOutput
from tools.ops.research_runner.reasons import REASONS, Scope
from tools.ops.research_runner.runner import Runner, _Context
from tools.ops.research_runner.state import (
    CardState,
    GlobalPhase,
    GlobalState,
    OpenReason,
    StateStore,
    format_time,
)
from tools.ops.research_runner.texts import WeeklyCounts, weekly_body

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

BUDGET = ("CLOUD_BUDGET",)
PAUSE = ("HUMAN_PAUSE",)
BOTH = ("CLOUD_BUDGET", "HUMAN_PAUSE")
#: 止まりの組 → 「AWS の起動」以外（Mac のカード・エージェント・発想役・取り出し）が続くか。
STOPS = [
    pytest.param(BUDGET, True, id="budget-only"),
    pytest.param(PAUSE, False, id="global-only"),
    pytest.param(BOTH, False, id="budget-and-global"),
]


def _global(rig: Rig) -> GlobalState:
    return GlobalState.from_json(rig.state())


# --- 範囲の表と全体の状態（理由の並びだけから決まる） -------------------------------------------


def test_cloud_budget_is_the_only_reason_scoped_to_aws_launches() -> None:
    assert REASONS["CLOUD_BUDGET"].scope is Scope.AWS_LAUNCH
    scoped = [key for key, row in REASONS.items() if row.scope is Scope.AWS_LAUNCH]
    assert scoped == ["CLOUD_BUDGET"]
    # 問いの形と答えは同じ（H4 (a)・H14 (a)）: 2 つの答え、推奨を先頭、自動で外れる。
    row = REASONS["CLOUD_BUDGET"]
    assert [option.label for option in row.options] == [
        "止めたまま（推奨）",
        "上限を上げた後に続ける（設定の PR の merge の後）",
    ]
    assert row.auto
    assert "AWS の計算機を新しく起こすことだけを止めた" in row.question


@pytest.mark.parametrize(
    ("reasons", "stopped", "aws_stopped"),
    [
        ((), False, False),
        (("CLOUD_BUDGET",), False, True),
        (("HUMAN_PAUSE",), True, True),
        (("LEDGER_CHECK_FAILED",), True, True),  # 範囲「カードと全体」の全体の側
        (("MERGE_STALLED",), True, True),  # 範囲「PR に合わせる」の全体の側
        (("CLOUD_BUDGET", "LEDGER_CHECK_FAILED"), True, True),
        (("CLOUD_BUDGET", "MERGE_STALLED"), True, True),
        (("CLOUD_BUDGET", "HUMAN_PAUSE"), True, True),
        (("NOT_IN_THE_TABLE",), True, True),  # 表に無い識別子は止める側に倒す
    ],
)
def test_the_global_stop_ignores_only_aws_launch_reasons(
    tmp_path: Path, reasons: tuple[str, ...], stopped: bool, aws_stopped: bool
) -> None:
    state = GlobalState(reasons=[OpenReason(identifier) for identifier in reasons])
    assert state.phase is (GlobalPhase.G1 if stopped else GlobalPhase.G0)
    assert [item.reason for item in state.stop_reasons()] == [
        item for item in reasons if item != "CLOUD_BUDGET"
    ]
    assert [item.reason for item in state.aws_launch_reasons()] == [
        item for item in reasons if item == "CLOUD_BUDGET"
    ]
    # 理由そのものは全体の並びに残る（問いの issue の見張り・答え・自動の解除が並びの上で動く）。
    assert state.reason_ids() == set(reasons)
    rig = make_rig(tmp_path)
    runner = rig.runner()
    ctx = _Context(state=state, cards={}, now=rig.clock.now(), origin="")
    assert runner._stopped(ctx) is stopped
    assert runner._aws_launch_stopped(ctx) is aws_stopped


# --- 何が止まり、何が続くか（D40 §3.3.1 の表の全行） ------------------------------------------


def _aws_world_for(tmp_path: Path, kind: str) -> AwsWorld:
    """仕事の種類ごとに、AWS の計算機を新しく起こす直前の AWS のカードの世界（人工）。"""
    if kind == "run":
        world = _aws_world(tmp_path)
        world.rig.step()  # 取り出し → 事前登録の PR（C2）。次の 1 歩で C3 → 起動
        assert world.phase() == "C2"
        return world
    if kind == "reproduce":
        return _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    if kind == "review":
        return _aws_card(tmp_path, "C10", reservations=["review"], checks={"gate_passed": True})
    assert kind == "report"
    return _aws_card(tmp_path, "C9")


#: 仕事の種類 → 止まりが無ければ起きる仕事の識別子（`test_research_runner_cloud_flow.py` と同じ）。
JOBS = {
    "run": [JOB],
    "reproduce": [f"{CARD_ID}-reproduce-v1-a1"],
    "review": [f"{CARD_ID}-review-v2-a1"],
    "report": [f"{CARD_ID}-report-v1-a1", f"{CARD_ID}-report-v2-a1"],
}


@pytest.mark.parametrize("kind", sorted(JOBS))
@pytest.mark.parametrize(("stops", "goes_on"), [*STOPS, pytest.param((), None, id="no-stop")])
def test_row_new_aws_machines_never_start(
    tmp_path: Path, kind: str, stops: tuple[str, ...], goes_on: bool | None
) -> None:
    """行 1: AWS の計算機を新しく起こす（探索・再現・審査・関門のレポート）は、どの止まりでも
    止まる（止まりが無ければ起きることも当てて、テストの世界が正しいことを確かめる）。"""
    world = _aws_world_for(tmp_path, kind)
    open_global_reasons(world.rig, *stops)
    world.rig.step()
    launched = [request.job_id for request in world.machines.launched]
    if goes_on is None:
        assert sorted(launched) == sorted(JOBS[kind])
        return
    assert launched == []
    assert _global(world.rig).phase is (GlobalPhase.G0 if goes_on else GlobalPhase.G1)
    if kind == "review":
        assert "review" in world.rig.card(CARD_ID)["reservations"]


@pytest.mark.parametrize(("stops", "goes_on"), STOPS)
def test_row_a_waiting_aws_card_does_not_even_prepare_its_launch(
    tmp_path: Path, stops: tuple[str, ...], goes_on: bool
) -> None:
    """行 1 の続き: 起こす前の記録（J0）を持つ起動待ちの AWS のカードも、止まりの間は起動の準備
    （仕事の書式・`launch.json` の読み書き）に進まず、いまの段のまま待つ（いまの全体の停止と
    同じ）。"""
    world = _aws_world(tmp_path)
    world.machines.unreachable = True  # 起こす呼び出しが届かず、J0 の記録だけが残る
    for _ in range(3):
        world.rig.step()
    assert world.phase() == "C3" and world.job()["state"] == "J0"
    world.machines.unreachable = False
    open_global_reasons(world.rig, *stops)
    world.client.calls.clear()
    world.rig.step()
    touched = [
        kwargs
        for _, kwargs in world.client.calls
        if f"jobs/{JOB}" in str(kwargs.get("Key", "")) or "launch.json" in str(kwargs)
    ]
    assert touched == []
    assert not world.machines.launched and world.phase() == "C3"


@pytest.mark.parametrize(("stops", "goes_on"), STOPS)
def test_row_running_aws_machines_go_on(
    tmp_path: Path, stops: tuple[str, ...], goes_on: bool
) -> None:
    """行 2: 実行中の AWS の計算機は、どの止まりでも最後まで実行され、終わりを拾う。"""
    world = _aws_world(tmp_path)
    _to_c4(world)
    open_global_reasons(world.rig, *stops)
    world.put(f"jobs/{JOB}/started.json", b"{}")
    world.finish()
    world.rig.step()
    assert world.job()["state"] == "J5"
    assert world.phase() != "C4"


def _mac_card(tmp_path: Path, phase: str, **fields: Any) -> AwsWorld:
    """`place: aws` の設定の世界に、場所の記録の無い（Mac の）カードを置く。"""
    world = _aws_world(tmp_path)
    _inject(world.rig, phase, **fields)
    world.rig.world.put_on_main(
        {experiment_path(EXPERIMENT, version): EXPERIMENT_CONFIG for version in (1, 2)}
    )
    return world


@pytest.mark.parametrize(("stops", "goes_on"), STOPS)
def test_row_mac_cards_launch_unless_the_whole_runner_stops(
    tmp_path: Path, stops: tuple[str, ...], goes_on: bool
) -> None:
    """行 3: Mac のカードの起動（ここは審査）は、予算の止まりだけなら続く。"""
    world = _mac_card(tmp_path, "C10", reservations=["review"], checks={"gate_passed": True})
    open_global_reasons(world.rig, *stops)
    world.rig.step()
    launched = any(key.startswith("review:") for key in world.rig.procs.spawned)
    assert launched is goes_on
    assert not world.machines.launched


@pytest.mark.parametrize(("stops", "goes_on"), STOPS)
def test_row_mac_reproductions_launch_unless_the_whole_runner_stops(
    tmp_path: Path, stops: tuple[str, ...], goes_on: bool
) -> None:
    """行 3: Mac のカードの元の実験の再現も、予算の止まりだけなら起動する。"""
    world = _mac_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    open_global_reasons(world.rig, *stops)
    world.rig.step()
    launched = any(key.startswith("reproduce:") for key in world.rig.procs.spawned)
    assert launched is goes_on
    assert not world.machines.launched


@pytest.mark.parametrize(("stops", "goes_on"), STOPS)
def test_row_mac_final_validations_launch_unless_the_whole_runner_stops(
    tmp_path: Path, stops: tuple[str, ...], goes_on: bool
) -> None:
    """行 3: Mac のカードの最終検証も、予算の止まりだけなら起動する（探索の run は
    `test_row_intake_with_place_mac_goes_on_under_the_budget_stop` が当てる）。"""
    world = _mac_card(tmp_path, "C12", reservations=["final"])
    open_global_reasons(world.rig, *stops)
    world.rig.step()
    launched = any(key.startswith("final-validate:") for key in world.rig.procs.spawned)
    assert launched is goes_on
    assert not world.machines.launched


@pytest.mark.parametrize(("stops", "goes_on"), STOPS)
def test_row_intake_with_place_aws_stops_for_any_stop(
    tmp_path: Path, stops: tuple[str, ...], goes_on: bool
) -> None:
    """行 4（`place: aws`。D40 §3.1.3 の行 11）: 予算の止まりの間も取り出さない。"""
    world = _aws_world(tmp_path)
    open_global_reasons(world.rig, *stops)
    world.rig.step()
    assert world.rig.state()["cards"] == []


def _place_mac_yaml() -> bytes:
    """研究の保存先と AWS の口はあるが、取り出すカードを Mac に固定する設定（人工）。"""
    data = yaml.safe_load(_aws_yaml())
    data["place"] = "mac"
    return yaml.safe_dump(data).encode("utf-8")


@pytest.mark.parametrize(("stops", "goes_on"), STOPS)
def test_row_intake_with_place_mac_goes_on_under_the_budget_stop(
    tmp_path: Path, stops: tuple[str, ...], goes_on: bool
) -> None:
    """行 4（`place: mac`）: 予算の止まりだけなら Mac へ取り出して起動まで進む。"""
    world = _aws_world(tmp_path)
    world.rig.world.put_on_main({COMPUTE_PATH: _place_mac_yaml()})
    open_global_reasons(world.rig, *stops)
    world.rig.step()
    world.rig.step()
    taken = CARD_ID in world.rig.state()["cards"]
    assert taken is goes_on
    if goes_on:
        assert world.rig.card(CARD_ID)["phase"] == "C4"
        assert world.rig.wrapper.launched  # Mac の包みで起動した
        assert not world.machines.launched


@pytest.mark.parametrize(("stops", "goes_on"), STOPS)
def test_row_workers_start_unless_the_whole_runner_stops(
    tmp_path: Path, stops: tuple[str, ...], goes_on: bool
) -> None:
    """行 5: エージェント（分析役）の起動は、予算の止まりだけなら続く。"""
    rig = make_rig(tmp_path)
    _inject(rig, "C7")
    open_global_reasons(rig, *stops)
    rig.step()
    started = [request.role for request in rig.workers.launched]
    assert ("analyst_change" in started) is goes_on


@pytest.mark.parametrize(("stops", "goes_on"), STOPS)
def test_row_the_ideator_starts_unless_the_whole_runner_stops(
    tmp_path: Path, stops: tuple[str, ...], goes_on: bool
) -> None:
    """行 6: 発想役の起動（仮説カードキューが空のきっかけ）は、予算の止まりだけなら続く。"""
    rig = make_rig(tmp_path)  # 仮説カードキューは空
    rig.workers.add("ideator", IdeatorOutput((), ()))
    open_global_reasons(rig, *stops)
    rig.step()
    assert ([request.role for request in rig.workers.launched] == ["ideator"]) is goes_on


@pytest.mark.parametrize(("stops", "goes_on"), STOPS)
def test_row_card_watching_and_routine_prs_go_on(
    tmp_path: Path, stops: tuple[str, ...], goes_on: bool
) -> None:
    """行 7: カードの段の見張りと定型 PR は、どの止まりでも続く（事前登録の PR の merge）。"""
    rig = make_rig(tmp_path)
    rig.world.put_on_main({QUEUE: RAW})
    rig.step()  # 取り出し → 事前登録の定型 PR（C2）
    assert rig.card(CARD_ID)["phase"] == "C2"
    open_global_reasons(rig, *stops)
    rig.step()
    assert rig.world.merge_calls  # 合格を読んで merge を頼んだ
    assert rig.card(CARD_ID)["phase"] in {"C3", "C4"}


@pytest.mark.parametrize(("stops", "goes_on"), STOPS)
def test_row_the_ledger_copy_goes_on(tmp_path: Path, stops: tuple[str, ...], goes_on: bool) -> None:
    """行 7: 試行台帳の写し（S3 の台帳の新しい行を実行用の worktree へ）は、どの止まりでも続く。"""
    world = _aws_world(tmp_path)
    open_global_reasons(world.rig, *stops)
    world.ledger.data = trial_ledger(2)
    world.rig.step()
    assert (world.rig.world.exec_dir / TRIAL).read_bytes() == trial_ledger(2)


@pytest.mark.parametrize(("stops", "goes_on"), STOPS)
def test_row_the_final_validation_of_an_aws_card_runs_on_the_mac(
    tmp_path: Path, stops: tuple[str, ...], goes_on: bool
) -> None:
    """行 8: AWS のカードの最終検証（Mac で実行する。決定 14）は、予算の止まりだけなら続く。"""
    world, _, _ = _final_world(tmp_path)
    open_global_reasons(world.rig, *stops)
    world.rig.step()
    started = any(key.startswith("final-validate:") for key in world.rig.procs.spawned)
    assert started is goes_on
    assert not world.machines.launched


# --- 範囲「カードと全体」「PR に合わせる」の理由は、予算の止まりと一緒でも全体の停止 ----------

HOLDER = "h-20261120-ledger-holder"


def _hold(rig: Rig, kind: str) -> None:
    """自動の検査で外れない形で、全体の並びに `LEDGER_CHECK_FAILED`（カードと全体）か
    `MERGE_STALLED`（PR に合わせる）を足し、予算の止まりも足す（人工）。"""
    store = StateStore(rig.paths.state_dir)
    state = store.load_global() or GlobalState(boot_id="boot-1", weekly_last_week="2026-11-16")
    now = format_time(rig.clock.now())
    if kind == "LEDGER_CHECK_FAILED":
        # カードの側に同じ理由が残っている間は、全体の側も自動では外れない。
        store.save_card(
            CardState(
                card_id=HOLDER,
                mouth="human",
                phase="C13",
                return_phase="C6",
                taken_at=now,
                reasons=[OpenReason("LEDGER_CHECK_FAILED", None, "試験", now)],
            )
        )
        state.cards.append(HOLDER)
        state.reasons.append(OpenReason("LEDGER_CHECK_FAILED", None, "試験", now, card=HOLDER))
    else:
        assert kind == "MERGE_STALLED"
        # 原因の PR（開いたまま）が並びに残っている間は外れない。
        rig.world.branches["test/stalled"] = rig.world.main
        number = rig.world.open_pr("test/stalled", "人工の PR", "")
        state.merge_stalled_prs = [number]
        state.reasons.append(OpenReason("MERGE_STALLED", None, "試験", now, variant="two"))
    state.reasons.append(OpenReason("CLOUD_BUDGET", None, "試験", now))
    store.save_global(state)


SCOPED = ["LEDGER_CHECK_FAILED", "MERGE_STALLED"]


@pytest.mark.parametrize("kind", SCOPED)
def test_a_scoped_global_reason_with_the_budget_stop_stops_mac_launches_and_workers(
    tmp_path: Path, kind: str
) -> None:
    """Mac のカードの起動（審査）も発想役も起動せず、全体の状態は G1（D40 §8.2 の行 2）。"""
    world = _mac_card(tmp_path, "C10", reservations=["review"], checks={"gate_passed": True})
    _hold(world.rig, kind)
    world.rig.workers.add("ideator", IdeatorOutput((), ()))
    world.rig.step()
    assert kind in world.global_reasons() and "CLOUD_BUDGET" in world.global_reasons()
    assert _global(world.rig).phase is GlobalPhase.G1
    assert not any(key.startswith("review:") for key in world.rig.procs.spawned)
    assert world.rig.workers.launched == []
    assert not world.machines.launched


@pytest.mark.parametrize("kind", SCOPED)
def test_a_scoped_global_reason_with_the_budget_stop_stops_the_analyst(
    tmp_path: Path, kind: str
) -> None:
    rig = make_rig(tmp_path)
    _inject(rig, "C7")
    _hold(rig, kind)
    rig.step()
    assert kind in {item["reason"] for item in rig.state()["reasons"]}
    assert rig.workers.launched == []


@pytest.mark.parametrize("kind", SCOPED)
def test_a_scoped_global_reason_with_the_budget_stop_stops_intake_to_the_mac(
    tmp_path: Path, kind: str
) -> None:
    world = _aws_world(tmp_path)
    world.rig.world.put_on_main({COMPUTE_PATH: _place_mac_yaml()})
    _hold(world.rig, kind)
    world.rig.step()
    world.rig.step()
    assert kind in world.global_reasons()
    assert CARD_ID not in world.rig.state()["cards"]
    assert not world.rig.wrapper.launched


# --- 予算の止まりの問い・自動の解除・分けた表示 ------------------------------------------------


def test_the_budget_question_lists_the_waiting_aws_cards_and_keeps_the_runner_at_g0(
    tmp_path: Path,
) -> None:
    world = _aws_world(tmp_path, monthly_budget_usd=1)
    for _ in range(3):
        world.rig.step()
    assert world.global_reasons() == ["CLOUD_BUDGET"]
    assert _global(world.rig).phase is GlobalPhase.G0
    assert world.phase() == "C3" and not world.machines.launched
    body = world.rig.world.issue_for("CLOUD_BUDGET").body
    assert "AWS の計算機を新しく起こすことだけを止めた" in body
    assert "起こせずに待っている AWS のカード" in body
    assert f"- {CARD_ID}（C3 起動待ち）" in body
    # 答えは今と同じ 2 つ（新しい選択肢は足さない。H14 (a)）。
    assert "1. 止めたまま（推奨）" in body and "2. 上限を上げた後に続ける" in body
    assert "3. " not in body


def test_a_denied_launch_is_an_aws_launch_stop_with_the_waiting_list(tmp_path: Path) -> None:
    from tools.ops.research_runner.cloud import LaunchRefused

    world = _aws_world(tmp_path)
    world.machines.refuse = LaunchRefused("UnauthorizedOperation", denied=True)
    for _ in range(3):
        world.rig.step()
    assert world.global_reasons() == ["CLOUD_BUDGET"]
    assert _global(world.rig).phase is GlobalPhase.G0
    assert f"- {CARD_ID}（C3 起動待ち）" in world.rig.world.issue_for("CLOUD_BUDGET").body


def test_the_budget_stop_lifts_on_the_first_of_the_next_month(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    open_global_reasons(world.rig, "CLOUD_BUDGET")
    world.rig.step(minutes=60)
    assert world.global_reasons() == ["CLOUD_BUDGET"]  # 同じ月の間は外れない
    world.rig.clock.advance(days=40)
    world.rig.step()
    assert world.global_reasons() == []


def test_answer_two_lifts_the_budget_stop_and_aws_launches_resume(tmp_path: Path) -> None:
    """答え 2「上限を上げた後に続ける」: 止まりが外れ、次の起動で AWS の計算機が起きる。"""
    world = _aws_world(tmp_path, monthly_budget_usd=1)
    for _ in range(3):
        world.rig.step()
    assert world.global_reasons() == ["CLOUD_BUDGET"] and not world.machines.launched
    issue = world.rig.world.issue_for("CLOUD_BUDGET")
    assert world.rig.cloud is not None  # 上限は人間の設定の PR で上がった想定
    world.rig.cloud = replace(
        world.rig.cloud, settings=replace(world.rig.cloud.settings, monthly_budget_usd=50)
    )
    world.rig.world.answer(issue.number, "2")
    world.rig.step()
    assert world.global_reasons() == []
    assert world.rig.world.issues[issue.number].closed
    assert [request.job_id for request in world.machines.launched] == [JOB]


def test_answer_two_lifts_only_the_budget_stop_when_the_runner_is_also_stopped(
    tmp_path: Path,
) -> None:
    """ほかの全体の理由（`HUMAN_PAUSE`）と重なるとき、予算の問いへの答え 2 で予算の止まりだけが
    外れ、全体の停止（G1）は残る。AWS の計算機も起きない。"""
    world = _aws_world(tmp_path, monthly_budget_usd=1)
    for _ in range(3):
        world.rig.step()
    assert world.global_reasons() == ["CLOUD_BUDGET"]
    issue = world.rig.world.issue_for("CLOUD_BUDGET")
    open_global_reasons(world.rig, "HUMAN_PAUSE")
    assert world.rig.cloud is not None  # 上限は人間の設定の PR で上がった想定
    world.rig.cloud = replace(
        world.rig.cloud, settings=replace(world.rig.cloud.settings, monthly_budget_usd=50)
    )
    world.rig.world.answer(issue.number, "2")
    world.rig.step()
    assert world.global_reasons() == ["HUMAN_PAUSE"]
    assert world.rig.world.issues[issue.number].closed
    assert _global(world.rig).phase is GlobalPhase.G1
    assert not world.machines.launched and world.phase() == "C3"


def test_answer_one_keeps_the_budget_stop(tmp_path: Path) -> None:
    world = _aws_world(tmp_path, monthly_budget_usd=1)
    for _ in range(3):
        world.rig.step()
    world.rig.world.answer(world.rig.world.issue_for("CLOUD_BUDGET").number, "1")
    world.rig.step()
    assert world.global_reasons() == ["CLOUD_BUDGET"] and not world.machines.launched
    assert _global(world.rig).phase is GlobalPhase.G0


def test_status_shows_the_aws_launch_stop_apart_from_the_global_state(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = make_rig(tmp_path)
    open_global_reasons(rig, "CLOUD_BUDGET")
    assert cli._status(rig.world.repo) == 0
    lines = capsys.readouterr().out.splitlines()
    # 「全体」の行の中に分けて書く（D40 §3.5・仮置き 6）。全体の状態は行の頭にいまどおり残る。
    assert lines[0] == (
        "全体: G0 稼働（未解除の理由: なし）／AWS の起動だけ止まっている（未解除の理由: "
        "CLOUD_BUDGET。Mac のカード・エージェント・発想役は続く）"
    )
    assert lines[1].startswith("失敗の連続の数")
    open_global_reasons(rig, "HUMAN_PAUSE")
    assert cli._status(rig.world.repo) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith(
        "全体: G1 全体の停止中（未解除の理由: HUMAN_PAUSE）／AWS の起動だけ止まっている"
        "（未解除の理由: CLOUD_BUDGET。"
    )
    assert lines[1].startswith("失敗の連続の数")


def test_status_without_an_aws_launch_stop_is_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = make_rig(tmp_path)
    open_global_reasons(rig, "HUMAN_PAUSE")
    assert cli._status(rig.world.repo) == 0
    out = capsys.readouterr().out
    assert out.startswith("全体: G1 全体の停止中（未解除の理由: HUMAN_PAUSE）\n失敗の連続の数")
    assert "AWS の起動" not in out


def test_the_weekly_summary_counts_the_aws_launch_stop_apart(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    store = StateStore(rig.paths.state_dir)
    store.save_global(GlobalState(boot_id="boot-1"))  # 週の要約をまだ書いていない
    open_global_reasons(rig, "CLOUD_BUDGET")
    rig.step()
    [summary] = [issue for issue in rig.world.issues.values() if issue.label == "runner-weekly"]
    body = summary.comments[0].body
    assert "答え待ち 1（うち AWS の起動だけの止まり 1。全体の停止ではなく" in body


def test_the_weekly_line_is_unchanged_without_an_aws_launch_stop() -> None:
    quiet = weekly_body(start="a", end="b", counts=WeeklyCounts(stops_waiting=2))
    assert "、答え待ち 2\n" in quiet
    loud = weekly_body(
        start="a", end="b", counts=WeeklyCounts(stops_waiting=2, stops_waiting_aws_launch=1)
    )
    assert "、答え待ち 2（うち AWS の起動だけの止まり 1。" in loud


# --- 組み立てた Voyager Research Engine を通す流れ（D40 §8.3 の流れ (3)・(4)） -------------------
#
# `cli.build_runner` の配線（研究の保存先の口・AWS の口・台帳の口）をそのまま使い、git・GitHub・
# 起動・エージェントなどの口だけをテストの偽物に替える。AWS は呼ばない
# （計算機の口・保存先の client・
# 台帳の口は偽物）。

MAC_CARD = "h-20261120-mac-side"


def _assembled(world: AwsWorld, monkeypatch: pytest.MonkeyPatch, budget: list[int]) -> Any:
    """1 歩ごとに `cli.build_runner` で Voyager Research Engine を組み立てて 1 歩進める関数を返す。
    `budget` の
    最後の値を月の上限にした設定を `origin/main` の設定として渡す（人間の上限の PR の代わり）。"""
    rig = world.rig

    def settings() -> Any:
        data = yaml.safe_load(_aws_yaml(monthly_budget_usd=budget[-1]))
        data["aws"]["workcopy_root"] = str(rig.world.repo.parent / "workcopy")
        return parse_compute(data)

    monkeypatch.setattr(
        cli, "origin_settings", lambda view, exec_worktree: (settings(), world.ledger)
    )
    monkeypatch.setattr(cli, "research_store_client", lambda *, profile: world.client)
    monkeypatch.setattr(
        cli, "Ec2Machines", SimpleNamespace(for_profile=lambda profile: world.machines)
    )

    def step(minutes: float = 5) -> tuple[str, ...]:
        rig.clock.advance(minutes=minutes)
        built = cli.build_runner(rig.world.repo, rig.world.exec_dir, rig.paths.snapshots)
        assert built.ports.cloud is not None and built.ports.stores is not None
        assert built.ports.cloud.machines is world.machines
        ports = replace(
            built.ports,
            clock=rig.clock,
            git=FakeGit(rig.world),
            github=rig.github,
            procs=rig.procs,
            system=rig.system,
            wrapper=rig.wrapper,
            evaluation=rig.evaluation,
            workers=rig.workers,
            gate=rig.gate,
        )
        return Runner(built.paths, ports).step().notes

    return step


def _add_mac_card_waiting_for_review(rig: Rig) -> None:
    """Mac のカード（場所の記録なし）を、審査の起動を待つ段で状態に足す（人工）。"""
    rig.world.put_on_main(
        {
            f"research/hypotheses/done/{MAC_CARD}.yaml": card_bytes(card_data(title="mac-side")),
            **{experiment_path(EXPERIMENT, version): EXPERIMENT_CONFIG for version in (1, 2)},
        }
    )
    store = StateStore(rig.paths.state_dir)
    store.save_card(
        CardState(
            card_id=MAC_CARD,
            mouth="human",
            phase="C10",
            taken_at=format_time(rig.clock.now()),
            symbol="GBPUSD",
            experiment=EXPERIMENT,
            version=2,
            executions={"2": {"experiment_id": "a" * 64, "execution": 1}},
            repro="MATCH",
            reservations=["review"],
            checks={"gate_passed": True},
        )
    )
    state = store.load_global()
    assert state is not None
    state.cards.append(MAC_CARD)
    store.save_global(state)


def test_the_assembled_runner_keeps_the_mac_side_going_under_the_budget_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _aws_world(tmp_path, monthly_budget_usd=1)
    rig = world.rig
    budget = [1]
    step = _assembled(world, monkeypatch, budget)
    # (3) AWS のカードを取り出し、起動待ちで予算に当たる: AWS の起動だけが止まる。
    for _ in range(3):
        step()
        if "CLOUD_BUDGET" in world.global_reasons():
            break
    assert world.global_reasons() == ["CLOUD_BUDGET"]
    assert _global(rig).phase is GlobalPhase.G0
    assert world.phase() == "C3" and not world.machines.launched
    issue = rig.world.issue_for("CLOUD_BUDGET")
    assert f"- {CARD_ID}（C3 起動待ち）" in issue.body
    # 止まりの間に Mac のカードが起動の段に来る: Mac の審査と発想役は起動し、AWS は起こさない。
    _add_mac_card_waiting_for_review(rig)
    rig.workers.add("ideator", IdeatorOutput((), ()))
    step()
    assert any(key.startswith("review:") for key in rig.procs.spawned)
    assert "ideator" in [request.role for request in rig.workers.launched]
    assert world.phase() == "C3" and not world.machines.launched
    assert world.global_reasons() == ["CLOUD_BUDGET"]
    # (4) 翌月の 1 日（UTC）の 1 歩: 止まりが外れ、AWS のカードの計算機が起きる（上限は人間の
    # PR で上がった想定）。
    budget.append(50)
    rig.clock.advance(days=40)
    step()
    assert "CLOUD_BUDGET" not in world.global_reasons()
    assert rig.world.issues[issue.number].closed
    assert [request.job_id for request in world.machines.launched] == [JOB]
    assert json.loads(world.client.objects[f"jobs/{JOB}/job.json"][0])["kind"] == "run"
