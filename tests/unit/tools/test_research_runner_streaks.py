"""失敗の連続の数え（D32 の決定 7〜9、仮置き 12・13・24。第9節の単体テスト 6・6b・6c・7）のテスト。

人工の世界（`tests.fixtures.research_runner`。偽の git・GitHub）と一時のディレクトリだけを使う。
本物の `runs/`・Voyager Research Engine の状態・`gh` には触れない。成績の数値は扱わない。
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.research_runner import FakePr, Rig, make_rig
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import cli, runner
from tools.ops.research_runner.commands import unlisted_command
from tools.ops.research_runner.ports import PrState, PullStatus
from tools.ops.research_runner.state import GlobalState, StateStore, format_time
from tools.ops.research_runner.streaks import ResetOutcome, reset_streaks

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

ODYSSEY = ("uv", "run", "--frozen", "odyssey-fx")


def _rig(tmp_path: Path, *, ci: int = 0, failed: Sequence[int] = ()) -> Rig:
    """カードの無い世界（仮説カードキューは空で、発想役は起動しない）に、失敗の数えだけを置く。"""
    rig = make_rig(tmp_path)
    StateStore(rig.paths.state_dir).save_global(
        GlobalState(
            boot_id="boot-1",
            weekly_last_week="2026-11-16",
            ideator={"queue_empty_used": True},
            failure_streaks={"prereg": 0, "run": 0, "ledger": 0, "ci": ci},
            ci_failed_cards_prs=list(failed),
        )
    )
    return rig


def _pr(
    rig: Rig, *, ci_ok: bool = True, state: PrState = PrState.OPEN, mergeable: bool = True
) -> int:
    """発想役のカードの定型 PR の形の偽の PR（中身の変更なし）。`mergeable` が偽なら、GitHub が
    Voyager Research Engine の merge の頼みを拒む（CI は通るが merge されない）。"""
    number = next(rig.world.numbers)
    rig.world.prs[number] = FakePr(
        number,
        f"runner/cards-{number}",
        "cards",
        "",
        rig.world.main,
        rig.world.main,
        state=state,
        ci_ok=ci_ok,
        merge_refusal=None if mergeable else "Pull request is not mergeable",
    )
    return number


def _track(rig: Rig, number: int, *, rerun: bool = False) -> None:
    """Voyager Research Engine が `number` を追っている発想役のカードの PR にする（`_flush_cards`
    の後と同じ形）。
    `rerun` なら、検査の実行し直しを 1 回やった後にする（次の落ちが 2 回目の落ちになり、閉じて
    数える。人間の決定 (a)「ほかの PR と同じにする（推奨）」の後の形）。"""
    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    state.cards_pr = {"number": number, "cards": []}
    if rerun:
        state.cards_pr[f"CI_FAILED:{number}"] = 1
    store.save_global(state)


def _merge_later(rig: Rig, number: int) -> None:
    """閉じられた PR を人間が開き直して merge した（#212 の型。Voyager Research Engine の追跡の
    外）。"""
    rig.world.prs[number].state = PrState.OPEN
    rig.world.merge(number)


def _ci(rig: Rig) -> int:
    return int(rig.state()["failure_streaks"].get("ci", 0))


def _failed(rig: Rig) -> list[int]:
    return list(rig.state()["ci_failed_cards_prs"])


def _reasons(rig: Rig) -> set[str]:
    return {item["reason"] for item in rig.state()["reasons"]}


def _events(rig: Rig) -> list[dict[str, Any]]:
    path = rig.paths.events_path
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _fail(rig: Rig) -> int:
    """追っている発想役のカードの PR の CI が落ちる 2 歩を進める（1 回目の落ちは閉じずに検査を
    実行し直し、2 回目の落ちで閉じて数える。人間の決定 (a)）。落ちた PR の番号を返す。"""
    number = _pr(rig, ci_ok=False)
    _track(rig, number)
    ci = _ci(rig)
    rig.step()
    assert rig.world.prs[number].state is PrState.OPEN and rig.world.prs[number].reruns == 1
    assert _ci(rig) == ci  # 1 回目の落ちは数えない
    rig.step()
    assert rig.world.prs[number].state is PrState.CLOSED
    assert rig.state()["cards_pr"] is None
    return number


# --- 6: 落ちた PR が後で merge されたら 0 に戻す（決定 7） -------------------------------------


def test_a_failed_cards_pr_merged_later_resets_the_ci_streak(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    first = _fail(rig)
    assert (_ci(rig), _failed(rig)) == (1, [first])
    # 閉じられたままの間は並びに残る（後で開き直されうる）。
    rig.step()
    assert (_ci(rig), _failed(rig)) == (1, [first])
    # 別の定型 PR の merge では 0 にならない（決定 7。D32-7 (b) は選ばれなかった）。
    other = _pr(rig)
    rig.world.merge(other)
    rig.step()
    assert (_ci(rig), _failed(rig)) == (1, [first])
    # 落ちた PR が Voyager Research Engine の外で merge された: 次の 1 歩で 0 に戻り、
    # 並びは空になる。
    _merge_later(rig, first)
    rig.step()
    assert (_ci(rig), _failed(rig)) == (0, [])
    assert _reasons(rig) == set()


def test_the_tracked_cards_pr_merged_also_empties_the_list(tmp_path: Path) -> None:
    """`ci` がほかの理由（追っている PR の merge）で 0 に戻ったときも並びを空にする（仮置き 12 の
    (ii)）。"""
    rig = _rig(tmp_path)
    first = _fail(rig)
    passing = _pr(rig)
    _track(rig, passing)
    rig.step()
    assert rig.world.prs[passing].state is PrState.MERGED
    assert (_ci(rig), _failed(rig)) == (0, [])
    assert rig.world.prs[first].state is PrState.CLOSED


# --- 6b: 次の PR を作っても捨てない・0 に戻った後の古い PR は効かない（仮置き 12） ---


def test_a_failed_number_survives_the_next_cards_pr_and_old_ones_do_not_count(
    tmp_path: Path,
) -> None:
    rig = _rig(tmp_path)
    first = _fail(rig)
    following = _pr(rig, mergeable=False)  # 次の発想役のカードの PR（CI は通り、merge はまだ）
    _track(rig, following)
    rig.step()
    assert rig.state()["cards_pr"]["number"] == following
    assert (_ci(rig), _failed(rig)) == (1, [first])
    _merge_later(rig, first)
    rig.step()
    assert (_ci(rig), _failed(rig)) == (0, [])
    assert rig.state()["cards_pr"]["number"] == following  # 追っている PR はそのまま
    # 0 に戻った後に、追っている PR が落ちた: 1 になり、並びはその PR だけ。
    rig.world.prs[following].ci_ok = False
    rig.step()  # 1 回目の落ち: 実行し直す
    assert (_ci(rig), _failed(rig)) == (0, [])
    rig.step()
    assert (_ci(rig), _failed(rig)) == (1, [following])
    # 古い PR（merge 済み）は並びに無いので、何歩進めても数えに効かない。
    rig.step()
    rig.step()
    assert (_ci(rig), _failed(rig)) == (1, [following])
    assert _reasons(rig) == set()


def test_two_failures_in_a_row_still_stop_everything(tmp_path: Path) -> None:
    """期限を設けない（決定 8）: 何日あいても、2 回続けて落ちれば全体の停止。"""
    rig = _rig(tmp_path)
    first = _fail(rig)
    rig.clock.advance(days=30)
    second = _fail(rig)
    assert (_ci(rig), _failed(rig)) == (2, [first, second])
    assert "SAME_FAILURE_TWICE" in _reasons(rig)


# --- 6c: 同じ 1 歩に重なる出来事（D32 §4.5 の表。仮置き 24） ------------------------------------


def test_the_answer_continue_and_a_merge_in_the_same_step(tmp_path: Path) -> None:
    """表の 1: 答え「2. 続ける」で全部 0 に戻して並びも空にし、後の段では何もしない。"""
    rig = _rig(tmp_path)
    first = _fail(rig)
    _fail(rig)
    issue = rig.world.issue_for("SAME_FAILURE_TWICE")
    rig.world.answer(issue.number, "2")
    _merge_later(rig, first)
    rig.step()
    assert _reasons(rig) == set()
    assert issue.closed
    assert (_ci(rig), _failed(rig)) == (0, [])


def test_a_listed_merge_and_a_new_failure_in_the_same_step(tmp_path: Path) -> None:
    """表の 2: (1) で 0 に戻して並びを空に → (2) で 1 にして新しい番号だけを並びに足す。"""
    rig = _rig(tmp_path)
    first = _fail(rig)
    failing = _pr(rig, ci_ok=False)
    _track(rig, failing, rerun=True)
    _merge_later(rig, first)
    rig.step()
    assert (_ci(rig), _failed(rig)) == (1, [failing])
    assert _reasons(rig) == set()


def test_reset_streaks_does_nothing_while_a_step_holds_the_lock(tmp_path: Path) -> None:
    """表の 3: 1 歩が実行中ならコマンドは何もせずに終わる。外れた後に呼べば戻る。"""
    rig = _rig(tmp_path, ci=1, failed=[7])
    lock = rig.paths.lock_path
    lock.write_text(json.dumps({"pid": 4242, "created_at": format_time(rig.clock.now())}))
    rig.procs.alive_pids.add(4242)
    outcome = reset_streaks(rig.paths, ["ci"], now=rig.clock.now, alive=rig.procs.alive)
    assert outcome.busy and not outcome.ran
    assert (_ci(rig), _failed(rig)) == (1, [7])
    assert _events(rig) == []
    assert lock.is_file()  # 他人のロックは外さない
    lock.unlink()
    outcome = reset_streaks(rig.paths, ["ci"], now=rig.clock.now, alive=rig.procs.alive)
    assert outcome.ran
    assert (_ci(rig), _failed(rig)) == (0, [])
    assert not lock.exists()


def test_a_merge_while_stopped_resets_the_count_but_keeps_the_stop(tmp_path: Path) -> None:
    """表の 4: 止まりの間に並びの PR が merge された: 0 に戻すが止まりは外さない（外すのは
    人間の答えだけ）。"""
    rig = _rig(tmp_path)
    first = _fail(rig)
    _fail(rig)
    issue = rig.world.issue_for("SAME_FAILURE_TWICE")
    _merge_later(rig, first)
    rig.step()
    assert (_ci(rig), _failed(rig)) == (0, [])
    assert "SAME_FAILURE_TWICE" in _reasons(rig)
    assert not issue.closed
    rig.world.answer(issue.number, "2")
    rig.step()
    assert _reasons(rig) == set()


class _Cut(BaseException):
    """テスト: 1 歩が数えを変えた後・保存の前に止まった（停電の代わり。except に掛からない）。"""


def _cut_when_the_count_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    """全体の状態の保存のうち、`ci` か並びが変わる最初の 1 回だけを切る。"""
    original = StateStore.save_global
    left = [1]

    def save(self: StateStore, state: GlobalState) -> None:
        saved = self.load_global()
        if left[0] and saved is not None:
            before = (saved.failure_streaks.get("ci", 0), saved.ci_failed_cards_prs)
            after = (state.failure_streaks.get("ci", 0), state.ci_failed_cards_prs)
            if before != after:
                left[0] = 0
                raise _Cut
        original(self, state)

    monkeypatch.setattr(StateStore, "save_global", save)


def test_a_failure_cut_before_saving_is_counted_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """表の 5（落ちの数え）: 次の 1 歩は同じ PR をもう一度読み、1 回だけ数える。"""
    rig = _rig(tmp_path)
    failing = _pr(rig, ci_ok=False)
    _track(rig, failing, rerun=True)
    _cut_when_the_count_changes(monkeypatch)
    with pytest.raises(_Cut):
        rig.step()
    assert rig.world.prs[failing].state is PrState.CLOSED  # GitHub の側は閉じた
    assert rig.state()["cards_pr"]["number"] == failing  # 状態は保存されていない
    assert _ci(rig) == 0
    rig.step()
    assert (_ci(rig), _failed(rig)) == (1, [failing])
    rig.step()
    assert (_ci(rig), _failed(rig)) == (1, [failing])


def test_a_listed_merge_cut_before_saving_is_applied_next_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """表の 5（merge の検出）: 保存の前に止まっても、次の 1 歩で同じ動きをする。"""
    rig = _rig(tmp_path)
    first = _fail(rig)
    _merge_later(rig, first)
    _cut_when_the_count_changes(monkeypatch)
    with pytest.raises(_Cut):
        rig.step()
    assert (_ci(rig), _failed(rig)) == (1, [first])
    rig.step()
    assert (_ci(rig), _failed(rig)) == (0, [])


def test_an_unreadable_listed_pr_changes_nothing_in_that_step(tmp_path: Path) -> None:
    """並びの PR を読めない 1 歩では、追っている PR の結果も当てず、数えと並びは変わらない。読める
    ようになった 1 歩で、(1) → (2) の順に当てる（本 PR の仮置き 6）。"""
    rig = _rig(tmp_path)
    first = _fail(rig)
    failing = _pr(rig, ci_ok=False)
    _track(rig, failing, rerun=True)
    _merge_later(rig, first)
    read = rig.github.pr_status
    broken = {first}

    def status(number: int) -> PullStatus:
        if number in broken:
            raise ToolFailure("試験: gh の一時の失敗")
        return read(number)

    rig.github.pr_status = status  # type: ignore[method-assign]
    for _ in range(2):
        rig.step()
        assert (_ci(rig), _failed(rig)) == (1, [first])
        assert rig.state()["cards_pr"]["number"] == failing
        assert rig.world.prs[failing].state is PrState.OPEN
    broken.clear()
    rig.step()
    assert (_ci(rig), _failed(rig)) == (1, [failing])
    assert _reasons(rig) == set()


def test_the_current_state_without_the_list_keeps_its_count(tmp_path: Path) -> None:
    """表の 6: いまの全体の状態（`ci` = 1、並びの項目が無い）は 1 歩で変わらず、コマンドで戻す。"""
    rig = _rig(tmp_path)
    path = rig.paths.state_dir / "global.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["failure_streaks"]["ci"] = 1
    del data["ci_failed_cards_prs"]
    path.write_text(json.dumps(data), encoding="utf-8")
    rig.step()
    assert (_ci(rig), _failed(rig)) == (1, [])
    outcome = reset_streaks(rig.paths, ["ci"], now=rig.clock.now, alive=rig.procs.alive)
    assert outcome.ran and outcome.previous == {"ci": 1}
    assert _ci(rig) == 0


# --- 7: コマンド `reset-streaks`（決定 9、仮置き 13） -------------------------------------------


def test_reset_streaks_resets_the_given_kind_and_logs_one_line(tmp_path: Path) -> None:
    rig = _rig(tmp_path, ci=1, failed=[5, 6])
    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    state.failure_streaks["run"] = 1
    store.save_global(state)
    outcome = reset_streaks(rig.paths, ["ci"], now=rig.clock.now, alive=rig.procs.alive)
    assert outcome.ran and outcome.previous == {"ci": 1} and outcome.cleared_prs == (5, 6)
    assert rig.state()["failure_streaks"] == {"prereg": 0, "run": 1, "ledger": 0, "ci": 0}
    assert _failed(rig) == []
    (event,) = _events(rig)
    assert event["kind"] == "streaks_reset"
    assert event["kinds"] == ["ci"]
    assert event["previous"] == {"ci": 1}
    assert event["cleared_prs"] == [5, 6]


def test_the_reset_outcome_cannot_be_changed_afterwards() -> None:
    """結果の前の値は読むだけの写し（渡した辞書を後で変えても、結果を書き換えようとしても変わらない）。"""
    given = {"ci": 1}
    outcome = ResetOutcome(ran=True, previous=given, cleared_prs=(5,))
    given["ci"] = 99
    assert outcome.previous == {"ci": 1}
    with pytest.raises(TypeError):
        outcome.previous["ci"] = 99  # type: ignore[index]
    assert outcome.previous == {"ci": 1}


def test_reset_streaks_of_another_kind_keeps_the_list(tmp_path: Path) -> None:
    rig = _rig(tmp_path, ci=1, failed=[5])
    outcome = reset_streaks(rig.paths, ["run"], now=rig.clock.now, alive=rig.procs.alive)
    assert outcome.ran and outcome.cleared_prs == ()
    assert (_ci(rig), _failed(rig)) == (1, [5])


def test_reset_streaks_all(tmp_path: Path) -> None:
    rig = _rig(tmp_path, ci=1, failed=[5])
    outcome = reset_streaks(rig.paths, None, now=rig.clock.now, alive=rig.procs.alive)
    assert outcome.ran
    assert rig.state()["failure_streaks"] == {}
    assert _failed(rig) == []
    (event,) = _events(rig)
    assert event["kinds"] == ["all"]


def test_reset_streaks_without_a_state_writes_nothing(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    outcome = reset_streaks(rig.paths, ["ci"], now=rig.clock.now, alive=rig.procs.alive)
    assert not outcome.ran and not outcome.busy
    assert not (rig.paths.state_dir / "global.json").exists()
    assert _events(rig) == []


def test_the_step_never_calls_reset_streaks_and_it_is_not_an_allowed_command() -> None:
    """Voyager Research Engine の 1 歩の中の段からは呼ばれず、切り離して起動するコマンドの許可の
    一覧にも無い。"""
    source = Path(runner.__file__).read_text(encoding="utf-8")
    assert "reset_streaks" not in source and "reset-streaks" not in source
    command = ["uv", "run", "python", "-m", "tools.ops.research_runner", "reset-streaks"]
    assert unlisted_command(command, ODYSSEY) is not None
    assert unlisted_command([*ODYSSEY, "reset-streaks"], ODYSSEY) is not None


def test_the_command_line_resets_and_status_shows_the_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = _rig(tmp_path, ci=1, failed=[9])
    repo = str(rig.world.repo)
    assert cli.main(["status", "--repo", repo]) == 0
    assert "ci 1" in capsys.readouterr().out
    assert cli.main(["reset-streaks", "--repo", repo, "--kind", "ci"]) == 0
    out = capsys.readouterr().out
    assert "前の値: ci 1" in out and "#9" in out
    assert cli.main(["status", "--repo", repo]) == 0
    assert "ci 0" in capsys.readouterr().out
    assert (_ci(rig), _failed(rig)) == (0, [])


def test_the_command_line_refuses_while_a_step_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = _rig(tmp_path, ci=1)
    rig.paths.lock_path.write_text(
        json.dumps({"pid": os.getpid(), "created_at": format_time(rig.clock.now())})
    )
    assert cli.main(["reset-streaks", "--repo", str(rig.world.repo), "--kind", "ci"]) == 1
    assert "何もしなかった" in capsys.readouterr().err
    assert _ci(rig) == 1


def test_status_shows_every_kind_and_the_failed_prs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = _rig(tmp_path, ci=1, failed=[9, 11])
    assert cli.main(["status", "--repo", str(rig.world.repo)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1] == (
        "失敗の連続の数: prereg 0、run 0、ledger 0、ci 1"
        "（落ちたと数えた発想役のカードの PR: #9, #11）"
    )
    reset_streaks(rig.paths, ["ci"], now=rig.clock.now, alive=rig.procs.alive)
    assert cli.main(["status", "--repo", str(rig.world.repo)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1].endswith("ci 0（落ちたと数えた発想役のカードの PR: なし）")


def test_the_command_line_takes_several_kinds(tmp_path: Path) -> None:
    rig = _rig(tmp_path, ci=1, failed=[9])
    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    state.failure_streaks["run"] = 1
    store.save_global(state)
    repo = str(rig.world.repo)
    assert cli.main(["reset-streaks", "--repo", repo, "--kind", "ci", "--kind", "run"]) == 0
    assert rig.state()["failure_streaks"] == {"prereg": 0, "run": 0, "ledger": 0, "ci": 0}
    assert _failed(rig) == []


@pytest.mark.parametrize(
    "argv",
    [
        ["reset-streaks"],  # 種類も --all も無い
        ["reset-streaks", "--kind", "ci", "--all"],  # 両方
        ["reset-streaks", "--all", "--kind", "run"],  # 両方（逆の順）
        ["reset-streaks", "--kind", "unknown"],  # 知らない種類
        ["reset-streaks", "--kind"],  # 種類の値が無い
        ["reset-streaks", "--all", "ci"],  # --all に値は取らない
    ],
)
def test_the_command_line_needs_exactly_one_target(tmp_path: Path, argv: list[str]) -> None:
    _rig(tmp_path, ci=1, failed=[9])
    repo = tmp_path / "repo"
    with pytest.raises(SystemExit) as caught:
        cli.main([*argv, "--repo", str(repo)])
    assert caught.value.code == 2
    data = json.loads((repo / "runs/runner/state/global.json").read_text(encoding="utf-8"))
    assert (data["failure_streaks"]["ci"], data["ci_failed_cards_prs"]) == (1, [9])
