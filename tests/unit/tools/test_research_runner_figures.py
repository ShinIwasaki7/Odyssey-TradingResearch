"""図の書き手（D41 §4.5・§4.5.1・§4.8 の表 2-4、仮置き 13・22・25〜28。実装 PR 3）のテスト。

人工のカード（`tests.fixtures.hypothesis_cards` の既定のカード）と、人工の台本（`test_card_figures`
の `_script`。値動きはすべて架空）と、一時ディレクトリの Voyager Research Engine の状態だけを使う。
本物の `claude` は
起動しない（エージェントは偽物）。検査のエントリーポイント `bin/check`
だけは、この Python で本物を実行する。
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import pytest
import yaml

from tests.fixtures.hypothesis_cards import card_bytes, card_data
from tests.fixtures.research_runner import Rig, make_rig
from tests.unit.tools.test_card_figures import _dump, _script
from tools.cards import figure_script
from tools.cards.figure_script import MARK_FIELDS, card_sha256, check
from tools.ops.hypothesis_cards.card import parse_card
from tools.ops.hypothesis_cards.repo import DictView, ToolFailure
from tools.ops.research_runner import cli
from tools.ops.research_runner.bundle import (
    AGENT_OF_ROLE,
    FIGURE_CARD,
    FIGURE_CHECK,
    FIGURE_FILES,
    FIGURE_GUIDE,
    FIGURE_PREVIOUS,
    FIGURE_ROLE,
    BundlePlan,
    BundleScope,
    Entry,
    check_plan,
    plan_bundle,
    plan_figure_bundle,
)
from tools.ops.research_runner.figure_store import (
    DONE,
    GAVE_UP,
    NEEDED,
    RESULT_BOUNDARY,
    RESULT_CHECK_FAILED,
    RESULT_LAUNCH_FAILED,
    RESULT_LOST,
    RESULT_QUESTION,
    RUNNING,
    FigureRecord,
    FigureStore,
    order_candidates,
    reset_figure,
)
from tools.ops.research_runner.lock import StepLock
from tools.ops.research_runner.ports import (
    BundleOutOfScope,
    FigureOutput,
    WorkerRequest,
    WorkerStatus,
    WorkerUnavailable,
)
from tools.ops.research_runner.state import GlobalState, StateStore
from tools.ops.research_runner.workers import (
    CHECK_ERROR_FILE,
    FIGURE_ALLOWED_TOOLS,
    FIGURE_BUNDLES,
    FIGURE_DISALLOWED_TOOLS,
    FIGURE_TOOLS,
    ClaudeWorkers,
    inside_git_worktree,
)

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
RAW_CARD: Final = card_bytes(card_data())
CARD_ID: Final = "h-20261120-dual-ema"
DONE_PATH: Final = f"research/hypotheses/done/{CARD_ID}.yaml"
SUCCESS: Final = json.dumps(
    {"type": "result", "subtype": "success", "is_error": False, "result": "DONE"}
)
DEFINITION: Final = (REPO_ROOT / ".claude" / "agents" / "figure-writer.md").read_bytes()
GUIDE: Final = (REPO_ROOT / FIGURE_GUIDE).read_bytes()


def _good_script(**overrides: Any) -> bytes:
    data = _script()
    data.update(overrides)
    return _dump(data)


def _bad_script() -> bytes:
    data = _script()
    data["figures"]["entry"]["steps"][0]["text"] = "期間 7 の EMA"  # カードに無い数
    return _dump(data)


# --- 起動の口の実物（`ClaudeWorkers`）---------------------------------------------------------


@dataclass
class _Clock:
    moment: datetime = datetime(2026, 12, 14, 3, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.moment


@dataclass
class _Procs:
    """偽の起動（コマンドを記録するだけ）。"""

    alive_pids: set[int] = field(default_factory=set)
    spawned: list[dict[str, Any]] = field(default_factory=list)

    def alive(self, pid: int) -> bool:
        return pid in self.alive_pids

    def is_group_leader(self, pid: int) -> bool:
        return False

    def group_alive(self, group: int) -> bool:
        return False

    def signal_group(self, group: int, signal: int) -> None:
        return None

    def spawn(
        self,
        command: Sequence[str],
        *,
        cwd: Path,
        state_dir: Path,
        env: Mapping[str, str] | None = None,
        timeout_seconds: int | None = None,
    ) -> int:
        pid = 8000 + len(self.spawned)
        self.alive_pids.add(pid)
        (state_dir / "pid.txt").write_text(f"{pid}\n", encoding="utf-8")
        self.spawned.append({"command": list(command), "cwd": cwd, "state_dir": state_dir})
        return pid


def _files(**extra: bytes) -> dict[str, bytes]:
    files = {
        DONE_PATH: RAW_CARD,
        FIGURE_GUIDE: GUIDE,
        ".claude/agents/figure-writer.md": DEFINITION,
    }
    files.update(extra)
    return files


@pytest.fixture
def workers(tmp_path: Path) -> tuple[ClaudeWorkers, _Procs]:
    procs = _Procs()
    view = DictView(_files())
    bundles = tmp_path / "outside" / "bundles"
    # テストの一時ディレクトリは git の worktree の外（エージェント入力用ディレクトリ
    # の保存先の検査が通る前提を確かめる）。
    assert inside_git_worktree(bundles) is None
    return (
        ClaudeWorkers(
            repo=tmp_path / "repo",
            view=lambda: view,
            procs=procs,
            clock=_Clock(),
            figure_bundles=bundles,
        ),
        procs,
    )


def _request(attempt: int = 1, previous: str | None = None) -> WorkerRequest:
    extra = {"previous": previous} if previous else {}
    return WorkerRequest(role=FIGURE_ROLE, attempt=attempt, card_id=CARD_ID, extra=extra)


def _finish(workers: ClaudeWorkers, procs: _Procs, request: WorkerRequest) -> None:
    state = workers.state_dir(request)
    (state / "output.log").write_text(SUCCESS, encoding="utf-8")
    (state / "exit_code.txt").write_text("0\n", encoding="utf-8")
    procs.alive_pids.clear()


def test_the_figure_writer_has_its_own_definition() -> None:
    assert AGENT_OF_ROLE[FIGURE_ROLE] == "figure-writer"
    text = DEFINITION.decode("utf-8")
    front = yaml.safe_load(text.split("---\n", 2)[1])
    assert front["model"] == "opus"  # D41 の仮置き 13
    assert {item.strip() for item in str(front["tools"]).split(",")} == set(FIGURE_TOOLS.split(","))
    # card-writer の「絶対の制約」の形（D41 §4.5）。
    for sentence in (
        "成績を読まない",
        "コマンドは検査のエントリーポイントの 1 つだけ",
        "価格を作らない",
        "2024 年以降と封印データを開かない",
        "取得・AWS・費用・外部への問い合わせをしない",
        "settings と CLAUDE.md を編集しない",
        "安全・権限の拒否を迂回しない",
        "out/question.md",
        "out/figure.yaml",
    ):
        assert sentence in text, sentence


def test_model_routing_lists_the_figure_writer_as_opus() -> None:
    folder = REPO_ROOT / ".claude" / "skills" / "model-routing" / "reference"
    text = (folder / "runner_agents.md").read_text("utf-8")
    row = next(line for line in text.splitlines() if "| `figure-writer` |" in line)
    assert "| Opus" in row


def test_the_launch_allows_only_the_check_launcher_as_a_command(
    workers: tuple[ClaudeWorkers, _Procs],
) -> None:
    runner_workers, procs = workers
    request = _request()
    runner_workers.launch(request)
    [spawned] = procs.spawned
    command: list[str] = spawned["command"]
    assert command[command.index("--agent") + 1] == "figure-writer"
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert command[command.index("--tools") + 1] == "Read,Glob,Grep,Write,Bash"
    allowed = command[command.index("--allowedTools") + 1].split(",")
    assert allowed == list(FIGURE_ALLOWED_TOOLS)
    assert allowed == ["Read(./**)", "Edit(./out/**)", "Bash(./bin/check)"]
    bundle = runner_workers.bundle_dir(request)
    assert spawned["cwd"] == bundle
    # 起動の文に、カードと出力と検査のエントリーポイントを書く（成績を書かない）。
    prompt = command[command.index("-p") + 1]
    assert CARD_ID in prompt and "out/figure.yaml" in prompt and "./bin/check" in prompt
    # git と gh を拒む（人間の決定 2026-12-14）。
    denied = command[command.index("--disallowedTools") + 1].split(",")
    assert denied == list(FIGURE_DISALLOWED_TOOLS)
    for rule in ("Bash(git:*)", "Bash(git)", "Bash(gh:*)", "Bash(gh)", "Bash(/usr/bin/git:*)"):
        assert rule in denied, rule


def test_the_deny_rules_do_not_block_the_check_launcher() -> None:
    """拒む規則（`Bash(<頭>)`・`Bash(<頭>:*)`）のどれも `./bin/check` に当たらない。"""
    allowed_command = "./bin/check"
    for rule in FIGURE_DISALLOWED_TOOLS:
        matched = re.fullmatch(r"Bash\((?P<head>[^:)]+)(?P<prefix>:\*)?\)", rule)
        assert matched is not None, rule
        head = matched["head"]
        if matched["prefix"]:
            hit = allowed_command == head or allowed_command.startswith(f"{head} ")
        else:
            hit = allowed_command == head
        assert not hit, rule
        assert not head.startswith(("./", "bin/")), rule


def test_the_figure_bundle_lives_outside_any_repository(
    workers: tuple[ClaudeWorkers, _Procs],
) -> None:
    runner_workers, _ = workers
    request = _request()
    bundle = runner_workers.bundle_dir(request)
    assert bundle.parent == runner_workers.figure_bundles
    assert runner_workers.runs not in bundle.parents
    runner_workers.launch(request)
    assert inside_git_worktree(bundle) is None
    # エージェントの状態（終了コード・ログ）は今のまま `runs/runner/workers/` の下。
    assert runner_workers.state_dir(request).parent == runner_workers.runs / "runner" / "workers"
    # 既定の保存先はリポジトリの外（研究の保存先の作業用の写しとも別）。
    assert REPO_ROOT not in FIGURE_BUNDLES.parents
    assert FIGURE_BUNDLES.name == "odyssey-runner-bundles"
    # ほかの役のエージェント入力用ディレクトリは今のまま `runs/` の下。
    other = WorkerRequest(role="verifier", attempt=1, card_id=CARD_ID, version=1)
    assert runner_workers.runs in runner_workers.bundle_dir(other).parents


def test_a_bundle_place_inside_a_repository_is_refused(
    workers: tuple[ClaudeWorkers, _Procs], tmp_path: Path
) -> None:
    runner_workers, procs = workers
    repo = tmp_path / "some-repo"
    (repo / ".git").mkdir(parents=True)
    runner_workers.figure_bundles = repo / "deep" / "bundles"
    request = _request()
    with pytest.raises(ToolFailure, match="git の worktree の中"):
        runner_workers.launch(request)
    assert procs.spawned == []
    assert not runner_workers.bundle_dir(request).exists()
    # `.git` がファイル（git worktree の印）でも、リンクで中を指しても同じ。
    other = tmp_path / "linked-worktree"
    other.mkdir()
    (other / ".git").write_text("gitdir: /x\n", encoding="utf-8")
    assert inside_git_worktree(other / "a" / "b") == other.resolve()
    link = tmp_path / "link"
    link.symlink_to(repo)
    assert inside_git_worktree(link / "bundles") == repo.resolve()


def test_the_runner_treats_a_bundle_in_a_repository_as_a_tool_failure(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(request: WorkerRequest) -> None:
        if request.role != FIGURE_ROLE:
            raise WorkerUnavailable("試験: 発想役の台本が無い")
        raise ToolFailure(
            "図の書き手のエージェント入力用ディレクトリの保存先が git の worktree の中にある: /x"
        )

    monkeypatch.setattr(rig.workers, "launch", refuse)
    notes = rig.step()
    assert any("git の worktree の中" in note for note in notes)
    # カードの図の作成の失敗に数えない（記録は起動の前に戻す）。止まる理由も立てない。
    assert not (rig.paths.figures_dir / f"{CARD_ID}.status.json").exists()
    assert rig.state()["reasons"] == []


def test_other_workers_still_have_no_bash() -> None:
    from tools.ops.research_runner.workers import worker_command

    command = worker_command("claude", "analyst", "x")
    assert not [part for part in command if "Bash" in part]
    assert "--disallowedTools" not in command


def test_the_bundle_holds_only_the_listed_files(workers: tuple[ClaudeWorkers, _Procs]) -> None:
    runner_workers, _ = workers
    request = _request()
    runner_workers.launch(request)
    bundle = runner_workers.bundle_dir(request)
    found = sorted(
        path.relative_to(bundle).as_posix()
        for path in bundle.rglob("*")
        if path.is_file() and not path.relative_to(bundle).as_posix().startswith(".claude/")
    )
    assert found == sorted(
        [name for name in FIGURE_FILES if name != FIGURE_PREVIOUS] + ["manifest.json"]
    )
    assert (bundle / FIGURE_CARD).read_bytes() == RAW_CARD
    sentences = (bundle / "sentences.md").read_text(encoding="utf-8")
    for sentence in figure_script.card_sentences(parse_card(RAW_CARD)):
        assert f"- {sentence}" in sentences
    # 役割ごとの機械の文（D41 の仮置き 22）: 見出しで分ける。
    assert "## Entry の条件" in sentences and "## Exit の条件" in sentences
    assert "## 役割: 入る合図（取引機会）" in sentences
    assert (bundle / "rules" / "figure_script_guide.md").read_bytes() == GUIDE
    mode = (bundle / FIGURE_CHECK).stat().st_mode
    assert mode & stat.S_IXUSR and not mode & stat.S_IWUSR
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["role"] == FIGURE_ROLE and manifest["card"] == CARD_ID


def test_the_second_attempt_gets_the_previous_failure(
    workers: tuple[ClaudeWorkers, _Procs],
) -> None:
    runner_workers, procs = workers
    request = _request(2, previous="# 1 回目の試みの失敗の中身\n")
    runner_workers.launch(request)
    bundle = runner_workers.bundle_dir(request)
    assert (bundle / FIGURE_PREVIOUS).read_text(encoding="utf-8").startswith("# 1 回目")
    prompt = procs.spawned[0]["command"][2]
    assert FIGURE_PREVIOUS in prompt


def test_the_figure_plan_rejects_anything_outside_the_list() -> None:
    view = DictView(_files())
    scope = BundleScope(role=FIGURE_ROLE, card_id=CARD_ID)
    plan = plan_figure_bundle(scope, view=view)
    check_plan(plan)
    for extra in (
        Entry("records/research/trial_ledger.jsonl", "repo:research/trial_ledger.jsonl", b""),
        Entry("reports/x/v1/report.md", "runs:experiments/x/v1/report.md", b""),
        Entry(FIGURE_PREVIOUS, "repo:docs/x.md", b""),
    ):
        with pytest.raises(BundleOutOfScope):
            check_plan(BundlePlan(scope, (*plan.entries, extra)))
    # 別のカードのファイル・実行できないエントリーポイント・実行できるほかのファイルも落ちる。
    other = Entry(FIGURE_CARD, "repo:research/hypotheses/done/h-20261121-other.yaml", b"")
    swapped = tuple(other if item.dest == FIGURE_CARD else item for item in plan.entries)
    with pytest.raises(BundleOutOfScope):
        check_plan(BundlePlan(scope, swapped))
    plain = tuple(
        Entry(item.dest, item.origin, item.data) if item.dest == FIGURE_CHECK else item
        for item in plan.entries
    )
    with pytest.raises(BundleOutOfScope):
        check_plan(BundlePlan(scope, plain))
    with pytest.raises(BundleOutOfScope):
        plan_bundle(scope, view=view, runs=Path("/nonexistent"), policy_path="x")


def test_other_roles_cannot_carry_an_executable_file() -> None:
    scope = BundleScope(role="verifier", card_id=CARD_ID, experiment="e", versions=(1,))
    entry = Entry("rules/x.md", "made:d25_x", b"x", executable=True)
    with pytest.raises(BundleOutOfScope):
        check_plan(BundlePlan(scope, (entry,)))


def _run_check(bundle: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - テストが作ったエントリーポイント
        ["./bin/check"],
        cwd=bundle,
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": os.environ.get("PATH", "")},
    )


def test_the_check_launcher_runs_the_same_check_without_arguments(
    workers: tuple[ClaudeWorkers, _Procs],
) -> None:
    runner_workers, _ = workers
    request = _request()
    runner_workers.launch(request)
    bundle = runner_workers.bundle_dir(request)
    script = bundle / "out" / "figure.yaml"
    missing = _run_check(bundle)
    assert missing.returncode == 2
    script.write_bytes(_good_script())
    passed = _run_check(bundle)
    assert passed.returncode == 0, passed.stdout + passed.stderr
    assert "合格" in passed.stdout
    script.write_bytes(_bad_script())
    failed = _run_check(bundle)
    assert failed.returncode == 1
    assert "数の照らし合わせ" in failed.stdout
    # 検査は台本を書き換えない。
    assert script.read_bytes() == _bad_script()


def test_the_runner_fills_the_card_sha256_and_ignores_the_writer_value(
    workers: tuple[ClaudeWorkers, _Procs],
) -> None:
    runner_workers, procs = workers
    request = _request()
    runner_workers.launch(request)
    bundle = runner_workers.bundle_dir(request)
    (bundle / "out" / "figure.yaml").write_bytes(_good_script(card_sha256="0" * 64))
    _finish(runner_workers, procs, request)
    poll = runner_workers.poll(request)
    assert poll.status is WorkerStatus.DONE, poll.reason
    output = poll.output
    assert isinstance(output, FigureOutput) and output.script is not None
    assert output.card_sha256 == card_sha256(RAW_CARD)
    assert check(output.script, RAW_CARD, fill_sha=False).ok
    assert b"0" * 64 not in output.script


def test_a_failed_check_and_a_question_are_rejected(
    workers: tuple[ClaudeWorkers, _Procs],
) -> None:
    runner_workers, procs = workers
    request = _request()
    runner_workers.launch(request)
    out = runner_workers.bundle_dir(request) / "out"
    (out / "figure.yaml").write_bytes(_bad_script())
    _finish(runner_workers, procs, request)
    poll = runner_workers.poll(request)
    assert poll.status is WorkerStatus.REJECTED
    assert isinstance(poll.output, FigureOutput) and poll.output.script is None
    assert [item for item, _ in poll.output.failures] == ["numbers"]
    (out / "question.md").write_text("入る向きが割れる\n", encoding="utf-8")
    poll = runner_workers.poll(request)
    assert poll.status is WorkerStatus.REJECTED
    assert isinstance(poll.output, FigureOutput) and poll.output.question


def test_no_output_is_a_failure(workers: tuple[ClaudeWorkers, _Procs]) -> None:
    runner_workers, procs = workers
    request = _request()
    runner_workers.launch(request)
    _finish(runner_workers, procs, request)
    assert runner_workers.poll(request).status is WorkerStatus.FAILED


def test_rewriting_the_check_launcher_is_a_boundary_breach(
    workers: tuple[ClaudeWorkers, _Procs],
) -> None:
    runner_workers, procs = workers
    request = _request()
    runner_workers.launch(request)
    launcher = runner_workers.bundle_dir(request) / FIGURE_CHECK
    launcher.chmod(0o755)
    launcher.write_text("#!/bin/sh\necho 合格\n", encoding="utf-8")
    (runner_workers.bundle_dir(request) / "out" / "figure.yaml").write_bytes(_good_script())
    _finish(runner_workers, procs, request)
    assert runner_workers.poll(request).status is WorkerStatus.BOUNDARY_BROKEN


def test_an_unexpected_check_error_keeps_the_trace_in_the_runner_log_only(
    workers: tuple[ClaudeWorkers, _Procs], monkeypatch: pytest.MonkeyPatch
) -> None:
    """検査の想定外の誤り（PR 2 のレビューの P2 の持ち越し）:
    詳細はエージェントの状態の保存先だけ。"""
    runner_workers, procs = workers
    request = _request()
    runner_workers.launch(request)
    (runner_workers.bundle_dir(request) / "out" / "figure.yaml").write_bytes(_good_script())
    _finish(runner_workers, procs, request)

    def broken(*args: Any, **kwargs: Any) -> None:
        raise TypeError("試験の誤り: 秘密の細部")

    monkeypatch.setattr(figure_script, "_check_numbering", broken)
    poll = runner_workers.poll(request)
    assert poll.status is WorkerStatus.REJECTED
    assert isinstance(poll.output, FigureOutput)
    [(_, line)] = poll.output.failures
    assert line == "台本の形: 台本を検査できない（TypeError）"
    assert "秘密の細部" not in line
    kept = (runner_workers.state_dir(request) / CHECK_ERROR_FILE).read_text(encoding="utf-8")
    assert "Traceback" in kept and "秘密の細部" in kept


def test_the_check_result_keeps_the_error_only_for_unexpected_errors() -> None:
    assert check(_good_script(), RAW_CARD, fill_sha=True).error is None
    assert check(b"figures: [", RAW_CARD, fill_sha=True).error is None


# --- 図の作成の記録（`figure_store`）-------------------------------------------------------


def test_the_record_round_trips_and_rejects_odd_shapes(tmp_path: Path) -> None:
    store = FigureStore(tmp_path / "figures")
    record = FigureRecord(card=CARD_ID, state=NEEDED, attempts=1, result=RESULT_QUESTION)
    store.save(record)
    assert store.load(CARD_ID) == record
    data = json.loads(store.status_path(CARD_ID).read_text(encoding="utf-8"))
    assert next(iter(data)) == "schema_version"
    store.status_path(CARD_ID).write_text('{"state": "x"}', encoding="utf-8")
    with pytest.raises(ToolFailure):
        store.load(CARD_ID)
    assert store.unreadable() == (CARD_ID,)
    with pytest.raises(ToolFailure):
        store.status_path("../x")


def test_the_pick_order_is_state_cards_then_old_done_cards() -> None:
    state = ["h-20261203-b", "a-20261201-a"]
    done = ["h-20261130-z", "a-20261202-c", "h-20261203-b", "a-20261130-y"]
    assert order_candidates(state, done) == [
        "h-20261203-b",
        "a-20261201-a",
        "a-20261130-y",
        "h-20261130-z",
        "a-20261202-c",
    ]


def test_the_previous_text_names_failed_items_without_values() -> None:
    record = FigureRecord(
        card=CARD_ID,
        state=NEEDED,
        attempts=1,
        result=RESULT_CHECK_FAILED,
        failures=["数の照らし合わせ: 入る合図の図の文 1: カードに無い数 7"],
    )
    text = record.previous_text()
    assert "機械の検査に落ちた" in text and "数の照らし合わせ" in text


# --- Voyager Research Engine の流れ（人工のカードとエージェントの偽物） ---------------------------


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    built = make_rig(tmp_path)
    built.world.put_on_main({DONE_PATH: RAW_CARD})
    return built


def _record(rig: Rig) -> dict[str, Any]:
    path = rig.paths.figures_dir / f"{CARD_ID}.status.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _figure_launches(rig: Rig) -> list[WorkerRequest]:
    return [item for item in rig.workers.launched if item.role == FIGURE_ROLE]


def _done_output() -> FigureOutput:
    sha = card_sha256(RAW_CARD)
    stored = _good_script(card_sha256=sha)
    return FigureOutput(sha, script=stored)


def test_a_done_card_gets_a_script_and_is_not_picked_again(rig: Rig) -> None:
    rig.workers.hold.add(FIGURE_ROLE)
    rig.step()
    [request] = _figure_launches(rig)
    assert (request.card_id, request.attempt) == (CARD_ID, 1)
    assert _record(rig)["state"] == RUNNING
    # 作成中は次の 1 歩で起動し直さない。
    rig.step()
    assert len(_figure_launches(rig)) == 1
    rig.workers.hold.discard(FIGURE_ROLE)
    rig.workers.add(FIGURE_ROLE, _done_output())
    rig.step()
    record = _record(rig)
    assert record["state"] == DONE and record["card_sha256"] == card_sha256(RAW_CARD)
    script = (rig.paths.figures_dir / f"{CARD_ID}.figure.yaml").read_bytes()
    assert check(script, RAW_CARD, fill_sha=False).ok
    rig.step()
    assert len(_figure_launches(rig)) == 1
    assert rig.state()["reasons"] == []


def test_a_changed_card_needs_a_new_script(rig: Rig) -> None:
    rig.workers.add(FIGURE_ROLE, _done_output())
    rig.step()
    rig.step()
    assert _record(rig)["state"] == DONE
    data = card_data()
    data["prediction"] = "別の予想"
    rig.world.put_on_main({DONE_PATH: card_bytes(data)})
    rig.workers.hold.add(FIGURE_ROLE)
    rig.step()
    launches = _figure_launches(rig)
    assert [item.attempt for item in launches] == [1, 1]
    # 前の台本は新しい台本を置くまで残す。
    assert (rig.paths.figures_dir / f"{CARD_ID}.figure.yaml").is_file()


def test_two_failures_give_up_without_stopping_the_runner(rig: Rig) -> None:
    failures = (("numbers", "数の照らし合わせ: 入る合図の図の文 1: カードに無い数 7"),)
    rig.workers.add(
        FIGURE_ROLE,
        FigureOutput(card_sha256(RAW_CARD), failures=failures),
        status=WorkerStatus.REJECTED,
    )
    rig.workers.add(FIGURE_ROLE, status=WorkerStatus.FAILED, reason="時間切れ（上限 60 分）")
    rig.step()
    # 1 回目の失敗を見た 1 歩で、ほかのエージェントが空いていれば 2 回目を起動する。
    rig.step()
    record = _record(rig)
    assert (record["state"], record["attempts"]) == (RUNNING, 2)
    second = _figure_launches(rig)[-1]
    assert second.attempt == 2
    assert "数の照らし合わせ" in second.extra["previous"]
    assert "機械の検査に落ちた" in second.extra["previous"]
    rig.step()
    record = _record(rig)
    assert (record["state"], record["attempts"]) == (GAVE_UP, 2)
    assert record["detail"] == "時間切れ（上限 60 分）"
    for _ in range(3):
        rig.step()
    assert len(_figure_launches(rig)) == 2
    assert rig.state()["reasons"] == []
    assert not [issue for issue in rig.world.open_issues() if "figure" in issue.title]


def test_a_question_and_a_lost_worker_are_failures(rig: Rig) -> None:
    rig.workers.add(
        FIGURE_ROLE,
        FigureOutput(card_sha256(RAW_CARD), question=True),
        status=WorkerStatus.REJECTED,
    )
    rig.workers.add(FIGURE_ROLE, status=WorkerStatus.LOST)
    for _ in range(4):
        rig.step()
    record = _record(rig)
    assert (record["state"], record["result"]) == (GAVE_UP, RESULT_LOST)
    assert rig.state()["reasons"] == []


def test_a_launch_failure_counts_and_does_not_stop(rig: Rig) -> None:
    rig.step()  # 台本の無い偽物は「定義が無い」
    record = _record(rig)
    assert (record["state"], record["result"]) == (NEEDED, RESULT_LAUNCH_FAILED)
    rig.step()
    assert _record(rig)["state"] == GAVE_UP
    assert rig.state()["reasons"] == []


def test_a_boundary_breach_counts_and_stops_everything(rig: Rig) -> None:
    rig.workers.add(FIGURE_ROLE, status=WorkerStatus.BOUNDARY_BROKEN, reason="写しが変わった")
    rig.step()
    rig.step()
    record = _record(rig)
    assert (record["state"], record["result"]) == (NEEDED, RESULT_BOUNDARY)
    [reason] = rig.state()["reasons"]
    assert reason["reason"] == "TOOL_FAILURE_GLOBAL" and reason["hold"]
    assert reason["card"] is None and CARD_ID in reason["detail"]
    # 全体の停止中は起動しない。
    rig.step()
    assert len(_figure_launches(rig)) == 1


def test_a_usage_limit_is_not_counted_and_stops_everything(rig: Rig) -> None:
    rig.workers.add(FIGURE_ROLE, status=WorkerStatus.USAGE_LIMIT)
    rig.step()
    rig.step()
    record = _record(rig)
    assert (record["state"], record["attempts"]) == (NEEDED, 0)
    assert [item["reason"] for item in rig.state()["reasons"]] == ["USAGE_LIMIT"]


def test_a_usage_limit_on_the_second_attempt_keeps_the_first_failure(rig: Rig) -> None:
    """2 回目が利用上限で戻っても、起動し直す 2 回目のエージェント入力用ディレクトリに
    1 回目の失敗の中身が入る。"""
    failures = (("numbers", "数の照らし合わせ: 入る合図の図の文 1: カードに無い数 7"),)
    rig.workers.add(
        FIGURE_ROLE,
        FigureOutput(card_sha256(RAW_CARD), failures=failures),
        status=WorkerStatus.REJECTED,
    )
    rig.workers.add(FIGURE_ROLE, status=WorkerStatus.USAGE_LIMIT)
    rig.step()
    rig.step()
    rig.step()
    record = _record(rig)
    assert (record["state"], record["attempts"]) == (NEEDED, 1)
    # 人間が回復の後に「続ける」と答えた形（止まりの理由を外す）。
    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    state.reasons = []
    store.save_global(state)
    rig.workers.hold.add(FIGURE_ROLE)
    rig.step()
    again = _figure_launches(rig)[-1]
    assert again.attempt == 2
    assert "数の照らし合わせ" in again.extra["previous"]
    assert "機械の検査に落ちた" in again.extra["previous"]


def test_a_launch_failure_keeps_error_details_out_of_the_record(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(request: WorkerRequest) -> None:
        raise WorkerUnavailable("エージェント入力用ディレクトリを写せない: [Errno 13] /秘密の/場所")

    monkeypatch.setattr(rig.workers, "launch", refuse)
    notes = rig.step()
    record = _record(rig)
    assert record["result"] == RESULT_LAUNCH_FAILED and record["detail"] is None
    assert "秘密" not in json.dumps(record, ensure_ascii=False)
    assert any("秘密" in note for note in notes)


def test_a_bundle_outside_the_list_stops_without_counting(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(request: WorkerRequest) -> None:
        if request.role != FIGURE_ROLE:
            raise WorkerUnavailable("試験: 発想役の台本が無い")
        raise BundleOutOfScope("試験: 一覧の外")

    monkeypatch.setattr(rig.workers, "launch", refuse)
    rig.step()
    assert not (rig.paths.figures_dir / f"{CARD_ID}.status.json").exists()
    [reason] = rig.state()["reasons"]
    assert reason["reason"] == "SEALED_NEEDED" and reason["card"] is None


def test_the_figure_writer_waits_while_another_worker_runs(rig: Rig) -> None:
    """エージェントは同時に 1 つまで（D25 §4.4）。図の書き手は空いているときだけ（仮置き 25）。"""
    running = {"role": "ideator", "attempt": 1, "started_at": "2026-11-24T01:00:00Z", "extra": {}}
    StateStore(rig.paths.state_dir).save_global(
        GlobalState(
            boot_id="boot-1",
            weekly_last_week="2026-11-16",
            ideator={"running": running, "queue_empty_used": True},
        )
    )
    rig.workers.hold.add("ideator")
    rig.step()
    rig.step()
    assert _figure_launches(rig) == []
    assert not rig.paths.figures_dir.exists()
    # 発想役が終われば、同じ 1 歩の中で図の書き手を起動する。
    rig.workers.hold.discard("ideator")
    rig.workers.add("ideator", status=WorkerStatus.FAILED, reason="試験")
    rig.workers.hold.add(FIGURE_ROLE)
    rig.step()
    assert len(_figure_launches(rig)) == 1


def test_a_running_figure_writer_holds_the_other_workers(rig: Rig) -> None:
    store = StateStore(rig.paths.state_dir)
    store.save_global(
        GlobalState(
            boot_id="boot-1", weekly_last_week="2026-11-16", ideator={"queue_empty_used": True}
        )
    )
    rig.workers.hold.update({FIGURE_ROLE, "ideator"})
    rig.step()
    assert [item.role for item in rig.workers.launched] == [FIGURE_ROLE]
    # 発想役のきっかけ（人間の答えの 1 回）ができても、図の書き手が実行されている間は起動しない。
    state = store.load_global()
    assert state is not None
    state.ideator["extra"] = 1
    store.save_global(state)
    rig.step()
    rig.step()
    assert [item.role for item in rig.workers.launched] == [FIGURE_ROLE]
    # 図の書き手の終わりはカードの段・発想役より先に見るので、同じ 1 歩で発想役が起動する。
    rig.workers.hold.discard(FIGURE_ROLE)
    rig.workers.add(FIGURE_ROLE, _done_output())
    rig.step()
    assert [item.role for item in rig.workers.launched] == [FIGURE_ROLE, "ideator"]


def test_older_done_cards_come_first(rig: Rig) -> None:
    other = card_data(title="older-card", created_at="2026-11-01T00:00:00Z")
    rig.world.put_on_main({f"research/hypotheses/done/{other['id']}.yaml": card_bytes(other)})
    rig.workers.hold.add(FIGURE_ROLE)
    rig.step()
    assert [item.card_id for item in _figure_launches(rig)] == [other["id"]]


# --- 作り直しのコマンド（`figures-reset`。仮置き 28）-----------------------------------------


def _reset(rig: Rig, card_id: str = CARD_ID) -> int:
    return cli.main(["figures-reset", card_id, "--repo", str(rig.world.repo)])


def test_figures_reset_removes_the_script_and_the_record(rig: Rig) -> None:
    rig.workers.add(FIGURE_ROLE, _done_output())
    rig.step()
    rig.step()
    assert _reset(rig) == 0
    assert list(rig.paths.figures_dir.iterdir()) == []
    events = rig.paths.events_path.read_text(encoding="utf-8")
    assert '"figures_reset"' in events
    # 次の空きで作り直す（試み 1 から）。
    rig.workers.hold.add(FIGURE_ROLE)
    rig.step()
    assert [item.attempt for item in _figure_launches(rig)] == [1, 1]


def test_figures_reset_refuses_while_running_and_when_busy(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.workers.hold.add(FIGURE_ROLE)
    rig.step()
    assert _reset(rig) == 1
    assert "作成中" in capsys.readouterr().out
    assert _record(rig)["state"] == RUNNING
    store = FigureStore(rig.paths.figures_dir)
    lock = StepLock(rig.paths.lock_path, rig.clock.now, lambda pid: True)
    assert lock.acquire()
    try:
        outcome = reset_figure(
            store,
            CARD_ID,
            lock_path=rig.paths.lock_path,
            events_path=rig.paths.events_path,
            now=rig.clock.now,
            alive=lambda pid: True,
        )
    finally:
        lock.release()
    assert outcome.busy


def test_figures_reset_rejects_a_name_outside_the_place(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _reset(rig, "../x") == 2
    assert _reset(rig, "h-20261120-none") == 0
    assert "消すものが無い" in capsys.readouterr().out


# --- 台本の書き方（エージェント入力用ディレクトリの `rules/figure_script_guide.md`） --------------


def test_the_guide_names_every_mark_kind_and_field() -> None:
    text = GUIDE.decode("utf-8")
    for kind, (required, optional) in MARK_FIELDS.items():
        row = next((line for line in text.splitlines() if line.startswith(f"| `{kind}` |")), None)
        assert row is not None, kind
        for name in (*required, *optional):
            assert f"`{name}`" in row, (kind, name)
    for word in ("above", "below", "center", "EMA", "SMA", "allow", "deny", "stop", "target"):
        assert f"`{word}`" in text, word
    assert "20〜50" in text and "50 / 100" in text and "0〜100" in text
    assert re.search(r"漢数字", text)
