"""比較の基準の実験を、その通貨の最初のカードの取り出しの前に実行する（D45 §5.2 の表 2-B、
実装 A-2）。

決まり 1 つにつきテスト 1 つ:

1. カードが来た通貨だけ・最初のカードの取り出しの前（基準の起動の後にカードを取り出す）。
2. 1 通貨 1 本（同じ鍵の基準は作り直さない）と、作り直しの条件（鍵の 4 つのどれかが変われば新しい
   鍵の基準を作り、古い鍵の基準は残す。コードの変更だけでは作り直さない）。
3. 基準の行は台帳の別の種類で、累計の表示に入り、カードの割り引きの数えに入らない。
4. 失敗と止まり（1 回目は次の取り出しの番で 1 回だけやり直し、2 回目は問う。カードは止めない。
   全体の失敗の連続の数えに入れない）。見積りの 2 倍を超えたら中断として数える。事前登録の PR が
   検査に 2 回落ちたら失敗として数え、PR を閉じる。
5. 場所はカードと同じ自動（AWS を優先し、月の予算の枠が足りなければ Mac）。予算の数えに入る。
6. 枠を渡す順は、事前スクリーニング（D46。いまは空）→ 起動待ちのカード → 基準。
7. Voyager Research Engine の定型 PR（基準の事前登録・実行記録）は CI の段の検査 1〜8 を本物の
   まま通る。

本物の run・GitHub・AWS は使わない（`tests.fixtures.research_runner` の人工の世界）。成績の数値・
判定の値は扱わない（台帳の行・記録はすべて人工）。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.common.canonical import encode
from odyssey_fx.evaluation.domain.adoption_review import ledger_tally
from odyssey_fx.evaluation.domain.search import LedgerRowKind
from tests.fixtures import hypothesis_cards
from tests.fixtures.evaluation.trial_ledger import (
    chain,
    finished,
    screening_started,
    started,
)
from tests.fixtures.hypothesis_cards import REPO_ROOT, card_bytes, card_data, workspace
from tests.fixtures.research_runner import Rig, make_rig
from tests.unit.tools.test_research_runner_cloud_flow import FakeMachines
from tests.unit.tools.test_research_runner_intake_placement import (
    _auto_yaml,
    _row_world,
    _spend_a_lot,
)
from tools.ops.baselines import prereg
from tools.ops.hypothesis_cards.repo import DictView, DirView, OverlayView
from tools.ops.research_runner.baseline_state import BaselineStore
from tools.ops.research_runner.cloud import JobStore, job_id_for, month_of, month_spend
from tools.ops.research_runner.compute import PlaceStore
from tools.ops.research_runner.runner import Runner, _Context
from tools.ops.research_runner.state import CardState, GlobalState, StateStore
from tools.ops.research_runner.texts import WeeklyCounts

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

DEFINITION = "configs/baselines/breakout_both_h1_v1.yaml"
DEFINITION_BYTES = (REPO_ROOT / DEFINITION).read_bytes()

#: 人間の口のカード（人工）。通貨は既定の GBPUSD。
FIRST = card_data(title="first-gbp", created_at="2026-11-20T03:00:00Z")
SECOND = card_data(title="second-gbp", created_at="2026-11-21T03:00:00Z")
THIRD = card_data(title="third-gbp", created_at="2026-11-22T03:00:00Z")


def _queue(data: dict[str, Any]) -> dict[str, bytes]:
    return {f"research/hypotheses/queue/{data['id']}.yaml": card_bytes(data)}


def _gbpusd_id(view: Any = None) -> str:
    key = prereg.key_for(view or DirView(REPO_ROOT), "GBPUSD")
    assert key is not None
    return key.experiment_id


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    made = make_rig(tmp_path)
    made.world.put_on_main({DEFINITION: DEFINITION_BYTES, **_queue(FIRST)})
    return made


def _baseline_id(rig: Rig) -> str:
    return _gbpusd_id(rig.world.view(rig.world.main))


def _record(rig: Rig, experiment: str | None = None) -> dict[str, Any]:
    path = BaselineStore(rig.paths.state_dir / "baselines").path(experiment or _baseline_id(rig))
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _attempt(rig: Rig, experiment: str | None = None) -> dict[str, Any]:
    path = StateStore(rig.paths.state_dir).card_path(experiment or _baseline_id(rig))
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _steps_until(rig: Rig, done: Callable[[], bool], *, limit: int = 8) -> None:
    for _ in range(limit):
        if done():
            return
        rig.step()
    assert done()


def _running(rig: Rig, *, baseline: bool) -> list[int]:
    """実行中の（プロセスが生きている）包みの起動の番号（基準のものか、カードのものか）。"""
    experiment = _baseline_id(rig)
    return [
        index
        for index, item in enumerate(rig.wrapper.launched)
        if (experiment in item["experiment"]) is baseline
        and any(pid in rig.procs.alive_pids for pid in item["pids"])
    ]


def _launched_baseline(rig: Rig) -> int:
    """基準の run が起動するまで進め、実行中の基準の起動の番号を返す。"""
    _steps_until(rig, lambda: bool(_running(rig, baseline=True)))
    return _running(rig, baseline=True)[-1]


def _finish_baseline(rig: Rig, code: int = 0) -> None:
    rig.wrapper.finish(_launched_baseline(rig), code, lines=2)


def _finish_cards(rig: Rig) -> None:
    """実行中のカードの run と元の実験の再現を終える（Mac の枠を空ける。カードは分析役の段で
    待つ）。"""
    for index in _running(rig, baseline=False):
        rig.wrapper.finish(index, 0, lines=2)
    for key, item in rig.procs.spawned.items():
        if key.startswith("reproduce:") and int(item["pid"]) in rig.procs.alive_pids:
            (item["state_dir"] / "exit_code.txt").write_text("0\n", encoding="utf-8")
            rig.procs.alive_pids.discard(int(item["pid"]))


def _assert_ci_passed(rig: Rig) -> None:
    for pr in rig.world.routine():
        assert pr.ci_ok, (pr.branch, pr.ci_messages)


# --- 1. カードが来た通貨だけ・最初のカードの取り出しの前 ------------------------------------


def test_without_a_definition_cards_are_taken_as_before(tmp_path: Path) -> None:
    """定義が無ければ基準を作らない（A-2 の前の動き。既存のテストの世界）。"""
    made = make_rig(tmp_path)
    made.world.put_on_main(_queue(FIRST))
    made.step()
    assert made.state()["cards"] == [FIRST["id"]]
    assert not (made.paths.state_dir / "baselines").exists()


def test_a_baseline_already_in_the_repository_is_not_copied_into_the_world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """本物の基準の事前登録がリポジトリに入った後も、人工の世界は「基準がまだ無い」から始まる。

    そうでないと、基準の事前登録の定型 PR が、入れようとする実験設定のせいでこのファイルのテストに
    落ちる。リポジトリの代わりに、同じ通貨の基準の実験設定を 1 つ足した写しから世界を作る。
    """
    repo = workspace(tmp_path / "repo")
    view = DirView(repo)
    key = prereg.key_for(view, "GBPUSD")
    assert key is not None
    for path, data in prereg.generate_baseline(view, key).files.items():
        (repo / path).write_bytes(data)
    monkeypatch.setattr(hypothesis_cards, "REPO_ROOT", repo)
    made = make_rig(tmp_path / "world")
    made.world.put_on_main({DEFINITION: DEFINITION_BYTES, **_queue(FIRST)})
    assert _baseline_id(made) == key.experiment_id
    made.step()
    assert _record(made)["phase"] == "B1"
    assert [pr.title for pr in made.world.routine()] == [
        f"[runner] 事前登録 {key.experiment_id} v1"
    ]
    _assert_ci_passed(made)


def test_the_first_card_of_a_currency_is_taken_after_its_baseline_launches(rig: Rig) -> None:
    experiment = _baseline_id(rig)
    rig.step()
    # 取り出しの番（F1）で、カードの代わりに基準の事前登録の定型 PR を作る。カードは待つ。
    assert rig.state()["cards"] == []
    assert _record(rig)["phase"] == "B1"
    assert _attempt(rig)["phase"] == "C2"
    (pr,) = rig.world.routine()
    assert pr.branch == f"runner/baseline-{experiment}"
    assert pr.title == f"[runner] 事前登録 {experiment} v1"
    _assert_ci_passed(rig)
    index = _launched_baseline(rig)
    assert rig.wrapper.launched[index]["experiment"] == f"configs/experiments/{experiment}.yaml"
    assert _attempt(rig)["phase"] == "C4"
    # 起動の後は取り出してよい（基準の終わりは待たない。表 2-B の B1 × F1）。ただし Mac では、
    # ほかに何も実行されていないと基準が枠を 2 つ使う（並列。今の決まり）ので、枠が空くまで待つ。
    assert _attempt(rig)["run"]["slots"] == 2
    assert rig.state()["cards"] == []
    rig.wrapper.finish(index, 0, lines=2)
    rig.step()
    assert _attempt(rig)["phase"] in {"C6", "C14"}
    assert rig.state()["cards"] == [FIRST["id"]]
    # カードの並び・研究の画面の読みに基準は入らない（状態の保存先が別）。
    assert not (rig.paths.state_dir / "cards" / f"{experiment}.json").exists()


def test_only_the_currency_of_the_card_gets_a_baseline(rig: Rig) -> None:
    _launched_baseline(rig)
    records = BaselineStore(rig.paths.state_dir / "baselines").all()
    assert [record.experiment_id for record in records] == [_baseline_id(rig)]
    assert [record.symbol for record in records] == ["GBPUSD"]


def test_a_finished_baseline_is_recorded_and_kept(rig: Rig) -> None:
    experiment = _baseline_id(rig)
    _finish_baseline(rig)
    _steps_until(rig, lambda: _record(rig)["phase"] == "B2")
    record = _record(rig)
    assert record["execution"] == {"experiment_id": "a" * 64, "execution": 1}
    assert record["prereg_commit"] and record["code_commit"]
    assert record["place"] == "mac"
    main = rig.world.files(rig.world.main)
    run = main[prereg.run_record_path(experiment)].decode("utf-8")
    assert f'experiment_id: "{experiment}"' in run and 'place: "mac"' in run
    assert prereg.note_path(experiment) in main
    # 実行記録の定型 PR も CI を本物のまま通る（基準の実験の実行記録の形）。
    assert any(pr.title == f"[runner] 実行記録 {experiment} v1" for pr in rig.world.routine())
    _assert_ci_passed(rig)
    # 基準は審査・最終検証・再現に進めない（予約を作らない）。
    assert rig.wrapper.launched[-1]["experiment"].endswith(".yaml")
    assert not any("review" in key or "reproduce" in key for key in rig.procs.spawned)


def _week(rig: Rig) -> WeeklyCounts:
    now = rig.clock.now()
    ctx = _Context(state=GlobalState(), cards={}, now=now, origin=rig.world.main)
    return rig.runner()._weekly_counts(ctx, now - timedelta(days=7), now + timedelta(days=1))


@pytest.mark.parametrize("code", [0, 1], ids=["done", "failed"])
def test_a_baseline_run_is_not_in_the_weekly_run_counts(rig: Rig, code: int) -> None:
    """基準の run は、週の要約の完了・失敗の件数と実行時間に入らない（D45 §15.2 の A2-Q9）。"""
    index = _launched_baseline(rig)
    rig.step(minutes=60)
    rig.wrapper.finish(index, code, lines=2)
    rig.step()
    kinds = [
        json.loads(line)["kind"] for line in rig.paths.events_path.read_text("utf-8").splitlines()
    ]
    assert ("baseline_run_done" if code == 0 else "baseline_run_failed") in kinds
    assert not {"run_done", "run_failed", "run_paused"} & set(kinds)
    week = _week(rig)
    assert (week.runs_done, week.runs_failed, week.runs_paused, week.run_hours) == (0, 0, 0, 0.0)


def test_old_rows_of_baseline_runs_are_read_but_not_counted(rig: Rig) -> None:
    """種類を分ける前に書いた行も読める。カードの行は数え、基準の試みの行は数えない。"""
    log, now = rig.runner().events, rig.clock.now()
    for card, hours in ((FIRST["id"], 2.0), (_baseline_id(rig), 5.0)):
        log.add(now, "run_done", card=card, version=1, hours=hours)
        log.add(now, "run_failed", card=card, version=1)
        log.add(now, "run_paused", card=card, version=1)
    week = _week(rig)
    assert (week.runs_done, week.runs_failed, week.runs_paused, week.run_hours) == (1, 1, 1, 2.0)


# --- 2. 1 通貨 1 本と作り直しの条件 ---------------------------------------------------------------


def test_one_baseline_per_currency_and_key(rig: Rig) -> None:
    _finish_baseline(rig)
    _steps_until(rig, lambda: _record(rig)["phase"] == "B2")
    rig.world.put_on_main(_queue(SECOND))
    _steps_until(rig, lambda: bool(_running(rig, baseline=False)))
    _finish_cards(rig)
    _steps_until(rig, lambda: SECOND["id"] in rig.state()["cards"])
    prereg_prs = [pr for pr in rig.world.routine() if pr.branch.startswith("runner/baseline-")]
    assert len(prereg_prs) == 1
    assert len(BaselineStore(rig.paths.state_dir / "baselines").all()) == 1


def test_a_new_definition_version_makes_a_new_baseline_and_keeps_the_old(rig: Rig) -> None:
    old = _baseline_id(rig)
    _finish_baseline(rig)
    _steps_until(rig, lambda: _record(rig, old)["phase"] == "B2")
    text = DEFINITION_BYTES.decode("utf-8").replace(
        "definition_version: 1\n", "definition_version: 2\n"
    )
    _steps_until(rig, lambda: bool(_running(rig, baseline=False)))
    _finish_cards(rig)
    rig.world.put_on_main(
        {"configs/baselines/breakout_both_h1_v2.yaml": text.encode(), **_queue(SECOND)}
    )
    new = _baseline_id(rig)
    assert new != old and "_d2_" in new
    _steps_until(rig, lambda: BaselineStore(rig.paths.state_dir / "baselines").path(new).exists())
    assert _record(rig, new)["phase"] == "B1"
    assert SECOND["id"] not in rig.state()["cards"]  # 新しい鍵の基準の起動を待つ
    assert _record(rig, old)["phase"] == "B2"  # 古い鍵の基準は残す


def _view_with(path: str, data: bytes) -> OverlayView:
    return OverlayView(DirView(REPO_ROOT), {path: data})


def test_the_key_changes_with_its_four_parts_but_not_with_the_code() -> None:
    """鍵の 4 つ（通貨・研究ポリシーの版・snapshot の組・定義の版）で識別子が変わり、ツールの
    ダイジェスト（コードの版）では変わらない（仮置き 8 の決定、通知 A2-N1）。"""
    view = DirView(REPO_ROOT)
    key = prereg.key_for(view, "GBPUSD")
    assert key is not None
    base = key.experiment_id
    assert prereg.key_for(view, "USDJPY") is not None
    assert prereg.key_for(view, "USDJPY").experiment_id != base  # type: ignore[union-attr]
    assert replace(key, policy_version=key.policy_version + 1).experiment_id != base
    assert replace(key, standard_snapshot="1" * 64).experiment_id != base
    assert replace(key, candidate_snapshot="2" * 64).experiment_id != base
    assert replace(key, definition_version=2).experiment_id != base
    assert base.startswith("baseline_breakout_both_h1_gbpusd_p")
    # コードの版は鍵に入らない: 生成のツールのダイジェストは識別子を変えない。
    generated = prereg.generate_baseline(view, key)
    assert generated.experiment_id == base
    assert generated.generator_digest not in base


def test_the_generated_experiment_is_a_research_period_search_without_final_holdout() -> None:
    """研究期間の探索だけ（最終検証を予定しない。通知 A2-N3）。格子は定義のまま 4 試行。"""
    view = DirView(REPO_ROOT)
    key = prereg.key_for(view, "EURUSD")
    assert key is not None
    generated = prereg.generate_baseline(view, key)
    text = generated.files[generated.experiment_path].decode("utf-8")
    assert 'final_holdout: "NONE"' in text
    assert 'split: "STANDARD"' in text
    assert generated.trial_count == 4
    assert f'strategy: "{generated.strategy_path}"' in text
    assert generated.strategy_path == "configs/strategies/baseline_breakout_both_h1_eurusd_v1.yaml"
    # 同じ入力からは同じバイト列（CI の作り直しの一致）。
    assert prereg.generate_baseline(view, key).files == generated.files


def test_a_definition_without_the_currency_or_no_definition_makes_no_key() -> None:
    assert prereg.key_for(DictView({}), "GBPUSD") is None
    view = _view_with(
        DEFINITION,
        DEFINITION_BYTES.replace(
            b'  GBPUSD: "configs/strategies/baseline_breakout_both_h1_gbpusd_v1.yaml"\n', b""
        ),
    )
    assert prereg.key_for(view, "GBPUSD") is None


# --- 3. 台帳の行の種類 -------------------------------------------------------------------------


def test_baseline_rows_are_their_own_kind_in_the_display_and_not_in_the_card_discount() -> None:
    """基準の行は「基準」の種類（行の形は変えず、実験の識別子の頭で決める。仮置き A2-Q3）。累計の
    表示（重なる実行の数と試行の数）には入り、カードの系譜とカードの試行の数には入らない（決定
    D45-9）。"""
    card = replace(
        started("card", nonce="1" * 32),
        experiment_name="c_h20261120_first_gbp_gbpusd",
        strategy_id="c_h20261120_first_gbp_gbpusd",
    )
    baseline = replace(
        started("base", nonce="2" * 32),
        experiment_name="baseline_breakout_both_h1_gbpusd_p6_d1_0123abcd",
        strategy_id="baseline_breakout_both_h1_gbpusd",
        kind=LedgerRowKind.BASELINE,
    )
    lines = chain([baseline, finished(baseline), card])
    kinds = [
        prereg.ledger_row_kind(
            {
                "entry": {
                    "experiment_name": line.entry.experiment_name,
                    "strategy_id": line.entry.strategy_id,
                }
            }
        )
        for line in lines
    ]
    assert kinds == [prereg.ROW_KIND_BASELINE, prereg.ROW_KIND_BASELINE, prereg.ROW_KIND_SEARCH]
    # 形式の版 3 の行は種類の欄を読む（D46 第6.3節の決定 D46-R1）。
    assert {kind.value for kind in LedgerRowKind} == set(prereg.ROW_KIND_NAMES)
    screened = json.loads(encode(screening_started("card")))
    assert prereg.ledger_row_kind({"entry": screened}) == prereg.ROW_KIND_SCREENING
    assert prereg.ledger_row_kind(json.loads(encode(started("card")))) == prereg.ROW_KIND_SEARCH
    tally = ledger_tally(lines, lines[-1])
    assert (tally.overlapping_executions, tally.overlapping_trials) == (2, 8)  # 表示に入る
    assert (tally.lineage_executions, tally.lineage_trials) == (1, 4)  # カードの系譜に入らない
    # 割り引きの試行の数はその実験の試行だけ（台帳を読まない）。基準の行は数えに入りえない。
    for name in ("deflated_downside.py", "loss_side.py"):
        source = next(REPO_ROOT.glob(f"src/odyssey_fx/evaluation/**/{name}")).read_text("utf-8")
        assert "TrialLedger" not in source and "trial_ledger" not in source, name


# --- 4. 失敗と止まり ----------------------------------------------------------------------------


def _fail_once(rig: Rig) -> None:
    _finish_baseline(rig, code=1)
    _steps_until(rig, lambda: _record(rig)["phase"] == "B3")


def test_a_failed_baseline_waits_for_the_next_card_then_retries_once(rig: Rig) -> None:
    _fail_once(rig)
    record = _record(rig)
    assert [item["reason"] for item in record["failures"]] == ["RUN_FAILED"]
    assert record["streak"] == 1
    # 基準の失敗は全体の失敗の連続の数えに入らない（カードを止めない）。
    assert rig.state()["failure_streaks"].get("run", 0) == 0
    assert not rig.state()["reasons"]
    # 前の試みが終わった後の取り出しで、1 枚目のカードは取り出した（基準の失敗でカードを止めない）。
    _steps_until(rig, lambda: bool(_running(rig, baseline=False)))
    _finish_cards(rig)
    # 次にこの通貨のカードを取り出す番で、1 回だけ作り直す（事前登録は main にあるので実行し直す）。
    rig.world.put_on_main(_queue(SECOND))
    _steps_until(rig, lambda: bool(_running(rig, baseline=True)))
    assert _record(rig)["attempts"] == 2
    baseline_prs = [pr for pr in rig.world.routine() if pr.branch.startswith("runner/baseline-")]
    assert len(baseline_prs) == 1  # 事前登録は作り直さない
    attempts = (
        rig.world.repo / "runs" / "experiments" / _baseline_id(rig) / "v1" / "runner_attempts"
    )
    assert (attempts / "1").is_dir()  # 前の試みは退避した


@pytest.mark.parametrize("phase", ["C2", "C3", "C4"])
def test_a_card_stop_request_does_not_touch_a_baseline_attempt(
    rig: Rig, phase: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """週の要約の issue の「止めて <識別子>」の対象はカードだけ（D38 §5.2・§5.6）。比較の基準の
    試みの識別子には、この命令では止められないと返し、試みを終わらせず、失敗に数えない。"""
    with monkeypatch.context() as patch:
        if phase == "C3":  # 起動だけを止めて、起動待ちに置いておく
            patch.setattr(Runner, "_schedule", lambda self, ctx: None)
        rig.step()
        _steps_until(rig, lambda: _attempt(rig)["phase"] == phase)
        weekly = rig.world.issues[int(rig.state()["weekly_issue"])]
        rig.world.answer(weekly.number, f"止めて {_baseline_id(rig)}")
        rig.step()
    replies = [c.body for c in weekly.comments if c.by_runner and not c.body.startswith("週: ")]
    assert replies == [f"{_baseline_id(rig)} は比較の基準の試みなので、この命令では止められない"]
    record = _record(rig)
    assert record["phase"] == "B1" and record["failures"] == [] and record["streak"] == 0
    assert _attempt(rig)["ending"] is None and _attempt(rig)["phase"] in {"C3", "C4"}
    assert not [issue for issue in rig.world.issues.values() if issue.label == "runner-stop"]


def _fail_twice(rig: Rig, *extra: dict[str, Any]) -> None:
    _fail_once(rig)
    _steps_until(rig, lambda: bool(_running(rig, baseline=False)))
    _finish_cards(rig)
    rig.world.put_on_main(
        {key: value for data in (SECOND, *extra) for key, value in _queue(data).items()}
    )
    _steps_until(rig, lambda: bool(_running(rig, baseline=True)))
    _finish_baseline(rig, code=1)
    _steps_until(rig, lambda: _record(rig)["phase"] == "B4")


def test_a_second_failure_asks_once_and_cards_keep_going(rig: Rig) -> None:
    _fail_twice(rig, THIRD)
    record = _record(rig)
    assert record["issue"] is not None
    issue = rig.world.issues[int(record["issue"])]
    assert issue.title == f"[runner] 比較の基準を作れない {_baseline_id(rig)}"
    assert "止まっているもの】ありません" in issue.body
    assert "バックテストが失敗した" in issue.body  # 理由は平易な言葉
    assert "RUN_FAILED" not in issue.body
    # B4 でもカードの取り出しは止めない。全体も止めない。
    for _ in range(10):
        if THIRD["id"] in rig.state()["cards"]:
            break
        _finish_cards(rig)
        rig.step()
    assert THIRD["id"] in rig.state()["cards"]
    assert len([item for item in rig.world.issues.values() if "比較の基準" in item.title]) == 1
    assert not rig.state()["reasons"]
    # 答え 2「作らずに置く」: 問いを閉じ、B4 のまま。
    rig.world.answer(issue.number, "2")
    rig.step()
    record = _record(rig)
    assert (record["phase"], record["declined"], record["issue"]) == ("B4", True, None)
    assert issue.closed


def test_the_answer_build_again_goes_back_to_b3(rig: Rig) -> None:
    _fail_twice(rig)
    rig.world.answer(int(_record(rig)["issue"]), "1")
    rig.step()
    record = _record(rig)
    assert (record["phase"], record["streak"]) == ("B3", 1)


def test_a_baseline_over_twice_its_estimate_is_ended_as_a_failure(rig: Rig) -> None:
    _launched_baseline(rig)
    limit = int(_attempt(rig)["run"]["limit_seconds"])
    rig.step(minutes=limit / 60 + 10)
    _steps_until(rig, lambda: _record(rig)["phase"] == "B3")
    assert [item["reason"] for item in _record(rig)["failures"]] == ["RUN_OVER_ESTIMATE"]
    # 止めて問わない（1 回目）。
    assert not [item for item in rig.world.open_issues() if "週の要約" not in item.title]


def test_a_prereg_pr_failing_its_checks_twice_is_closed_and_counted(rig: Rig) -> None:
    rig.step()
    (pr,) = rig.world.routine()
    pr.forced_fail = 5
    _steps_until(rig, lambda: bool(_record(rig)["failures"]))
    assert [item["reason"] for item in _record(rig)["failures"]] == ["CI_FAILED"]
    assert pr.state.name == "CLOSED"
    # カードはまだ待つので、同じ 1 歩の取り出しの番（F1）で 1 回だけ作り直す（新しい事前登録の
    # PR）。
    assert rig.state()["cards"] == []
    assert _record(rig)["attempts"] == 2
    assert len([item for item in rig.world.routine() if item.branch == pr.branch]) == 2


# --- 5. 場所の自動と予算の数え -------------------------------------------------------------------


@pytest.mark.parametrize(("spend", "place"), [(False, "aws"), (True, "mac")])
def test_the_baseline_goes_where_a_card_would_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spend: bool, place: str
) -> None:
    """カードと同じ自動の振り分け（AWS を先に。月の予算の枠が足りなければ Mac。人間の決定
    2026-12-17）。場所の記録の監査の項目もカードと同じ形。"""
    world, step = _row_world(tmp_path, monkeypatch, _auto_yaml())
    rig = world.rig
    rig.world.put_on_main({DEFINITION: DEFINITION_BYTES})
    if spend:
        _spend_a_lot(rig)
    step()
    experiment = _baseline_id(rig)
    record = PlaceStore(rig.paths.cloud_dir).record(experiment)
    assert record is not None
    assert record["place"] == place
    assert record["rule"] == "aws_first"
    assert _record(rig, experiment)["place"] == place
    assert "mirror_results" not in record  # 結果の写しの印は付けない（仮置き A2-Q7）


def test_an_aws_baseline_is_counted_in_the_monthly_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, step = _row_world(tmp_path, monkeypatch, _auto_yaml())
    rig = world.rig
    rig.world.put_on_main({DEFINITION: DEFINITION_BYTES})
    experiment = _baseline_id(rig)
    machines: FakeMachines = world.machines
    for _ in range(6):
        step()
        if machines.launched:
            break
    assert [request.job_id for request in machines.launched] == [
        job_id_for(experiment, "run", 1, 1)
    ]
    jobs = JobStore(rig.paths.cloud_dir).all()
    assert [record.card_id for record in jobs] == [experiment]
    spend = month_spend(
        jobs,
        month=month_of(rig.clock.now()),
        now=rig.clock.now(),
        prices=world.rig.cloud.settings.prices,  # type: ignore[union-attr]
    )
    assert spend.reserved > 0  # 起こした基準の仕事の枠の見込みが今月の数えに入る


# --- 6. 枠を渡す順 -----------------------------------------------------------------------------


def test_slots_go_to_screening_then_waiting_cards_then_baselines(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """事前スクリーニング（D46 の PR 4 が入れる。いまは空）→ 起動待ちのカード → 基準（仮置き A2-Q6
    と人間の決定「Mac の枠は前さばきを基準より先に渡す」）。"""
    runner = rig.runner()
    card = CardState(
        card_id=str(FIRST["id"]), mouth="human", phase="C3", taken_at="2026-11-24T01:00:00Z"
    )
    baseline = CardState(
        card_id=_baseline_id(rig), mouth="baseline", phase="C3", taken_at="2026-11-24T00:00:00Z"
    )
    screening = CardState(card_id="h-20261119-screen", mouth="human", phase="C2")
    from tools.ops.research_runner import runner as runner_module
    from tools.ops.research_runner.state import GlobalState

    ctx = runner_module._Context(
        state=GlobalState(cards=[card.card_id]),
        cards={card.card_id: card, baseline.card_id: baseline},
        now=rig.clock.now(),
        origin=rig.world.main,
    )
    assert runner._screening_queue(ctx) == []
    assert runner._launch_queue(ctx) == [(card, "run"), (baseline, "run")]
    monkeypatch.setattr(Runner, "_screening_queue", lambda self, ctx: [(screening, "screen")])
    assert runner._launch_queue(ctx) == [(screening, "screen"), (card, "run"), (baseline, "run")]


# --- 7. CI の段（基準の定型 PR） ------------------------------------------------------------------


def test_a_tampered_baseline_experiment_fails_the_regeneration_check(rig: Rig) -> None:
    from tests.fixtures.research_runner import _changes
    from tools.ops.runner_ci.cli import run_checks
    from tools.ops.runner_ci.model import CheckInput, PullRequest, Status
    from tools.ops.runner_ci.regen import REGENERATOR

    rig.step()
    (pr,) = rig.world.routine()
    experiment = _baseline_id(rig)
    path = f"configs/experiments/{experiment}.yaml"
    head = dict(rig.world.files(pr.commit))
    head[path] = head[path].replace(b"max_trials: 4", b"max_trials: 5")
    base = rig.world.files(rig.world.main)
    results = run_checks(
        CheckInput(
            base=OverlayView(rig.world.base, base),
            head=OverlayView(rig.world.base, head),
            changes=_changes(base, head),
            pull_request=PullRequest(pr.branch, pr.title, pr.body, False),
        ),
        REGENERATOR,
    )
    failed = {check.number for check in results if check.status is Status.FAIL}
    assert 4 in failed  # 作り直しの一致・注記の SHA-256
    assert 7 in failed  # 本文の SHA-256


def test_a_baseline_pr_cannot_carry_other_paths(rig: Rig) -> None:
    from tests.fixtures.research_runner import _changes
    from tools.ops.runner_ci.cli import run_checks
    from tools.ops.runner_ci.model import CheckInput, PullRequest, Status

    rig.step()
    (pr,) = rig.world.routine()
    head = dict(rig.world.files(pr.commit))
    head["configs/strategies/baseline_extra_v1.yaml"] = b"schema_version: 1\n"
    base = rig.world.files(rig.world.main)
    results = run_checks(
        CheckInput(
            base=OverlayView(rig.world.base, base),
            head=OverlayView(rig.world.base, head),
            changes=_changes(base, head),
            pull_request=PullRequest(pr.branch, pr.title, pr.body, False),
        ),
        None,
    )
    (paths,) = [check for check in results if check.number == 3]
    assert paths.status is Status.FAIL
    assert any("baseline_extra_v1.yaml" in message for message in paths.messages)


# --- 8. 表示と保存先 ----------------------------------------------------------------------------


def test_the_state_prefix_is_the_baseline_prefix() -> None:
    """状態の保存先のツールが写して持つ頭と、基準の識別子の頭が同じ。"""
    from tools.ops.research_runner.state import BASELINE_STATE_PREFIX

    assert BASELINE_STATE_PREFIX == prereg.EXPERIMENT_PREFIX


def test_status_shows_each_baseline_in_plain_words(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    from tools.ops.research_runner import cli

    _launched_baseline(rig)
    capsys.readouterr()
    assert cli.main(["status", "--repo", str(rig.world.repo)]) == 0
    out = capsys.readouterr().out
    assert "比較の基準（通貨ごとの単純なブレイクアウトのバックテスト。判定に使わない）:" in out
    assert f"- GBPUSD: 作っている（{_baseline_id(rig)}、場所 Mac、試み 1 回）" in out
    # カードの行に基準は出ない。
    assert f"- {_baseline_id(rig)}:" not in out


# --- 9. GitHub の一時の失敗（Codex 1 巡目） ------------------------------------------------------


def test_a_question_that_could_not_be_created_is_asked_on_a_later_step(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B4 に入った 1 歩で GitHub に問いを作れなくても、次の 1 歩で作る。"""
    from tests.fixtures.research_runner import FakeGitHub
    from tools.ops.hypothesis_cards.repo import ToolFailure

    real = FakeGitHub.create_issue
    calls = {"failed": 0}

    def flaky(self: FakeGitHub, *, title: str, body: str, label: str) -> int:
        if "比較の基準" in title and not calls["failed"]:
            calls["failed"] = 1
            raise ToolFailure("試験: GitHub に届かない")
        return real(self, title=title, body=body, label=label)

    monkeypatch.setattr(FakeGitHub, "create_issue", flaky)
    _fail_once(rig)
    _steps_until(rig, lambda: bool(_running(rig, baseline=False)))
    _finish_cards(rig)
    rig.world.put_on_main(_queue(SECOND))
    _steps_until(rig, lambda: bool(_running(rig, baseline=True)))
    _finish_baseline(rig, code=1)
    _steps_until(rig, lambda: _record(rig)["phase"] == "B4")
    assert calls["failed"] == 1
    _steps_until(rig, lambda: _record(rig)["issue"] is not None)
    titles = [item.title for item in rig.world.open_issues() if "比較の基準" in item.title]
    assert titles == [f"[runner] 比較の基準を作れない {_baseline_id(rig)}"]


def test_an_answer_is_read_again_when_closing_the_question_failed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """答えの後に問いを閉じられなくても、次の 1 歩で同じ答えを当てる。"""
    from tests.fixtures.research_runner import FakeGitHub
    from tools.ops.hypothesis_cards.repo import ToolFailure

    _fail_twice(rig)
    issue = int(_record(rig)["issue"])
    real = FakeGitHub.close_issue
    calls = {"failed": 0}

    def flaky(self: FakeGitHub, number: int) -> None:
        if number == issue and not calls["failed"]:
            calls["failed"] = 1
            raise ToolFailure("試験: GitHub に届かない")
        real(self, number)

    monkeypatch.setattr(FakeGitHub, "close_issue", flaky)
    rig.world.answer(issue, "2")
    rig.step()
    assert calls["failed"] == 1
    assert _record(rig)["issue"] == issue  # まだ当てていない
    rig.step()
    record = _record(rig)
    assert (record["phase"], record["declined"], record["issue"]) == ("B4", True, None)
    assert rig.world.issues[issue].closed
