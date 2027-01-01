"""エージェントの起動の実物と出力の検査のテスト（D25 §5.1・§5.2・§5.6、決定 237）。

本物の `claude` は起動しない。起動は偽の `Processes`（コマンドを記録するだけ）で受け、エージェントの
出力はテストがエージェント入力用ディレクトリの `out/` に書く。
すべて人工のファイル（一時ディレクトリ）。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import pytest
import yaml

from tests.fixtures.hypothesis_cards import card_bytes, card_data
from tests.fixtures.research_runner import Rig, make_rig
from tools.ops.hypothesis_cards.card import parse_card
from tools.ops.hypothesis_cards.changes import parse_change
from tools.ops.hypothesis_cards.repo import DictView
from tools.ops.research_runner import workers as workers_module
from tools.ops.research_runner.bundle import (
    AGENT_OF_ROLE,
    FIGURE_FILES,
    FIGURE_ROLE,
    REJECTED_CHANGE,
    REJECTED_REASON,
    ROLE_PLACES,
    BundlePlan,
    Entry,
    plan_bundle,
)
from tools.ops.research_runner.ports import (
    BundleOutOfScope,
    ChangeOutput,
    CommandNotAllowed,
    GateInputs,
    GateResult,
    IdeatorOutput,
    ReportOutput,
    VerdictOutput,
    WorkerPoll,
    WorkerRequest,
    WorkerStatus,
    WorkerUnavailable,
)
from tools.ops.research_runner.runner import Ports, Runner
from tools.ops.research_runner.state import CardState, GlobalState, StateStore, format_time
from tools.ops.research_runner.workers import (
    AVAILABLE_TOOLS,
    FIGURE_TOOLS,
    MAX_FILE_BYTES,
    OPTIONAL_OUTPUTS,
    REQUIRED_OUTPUTS,
    VERDICT_CHECKS,
    ClaudeWorkers,
    verdict_of,
    worker_prompt,
)

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

RAW_CARD: Final = card_bytes(card_data())
CARD: Final = parse_card(RAW_CARD)
CARD_ID: Final = CARD.card_id
EXPERIMENT: Final = CARD.experiment_id
POLICY: Final = "configs/policies/research/research_policy_v5.yaml"
D25: Final = b"### 3.1 a\n\ntext\n\n### 3.9 b\n\ntext\n"
SUCCESS: Final = json.dumps(
    {"type": "result", "subtype": "success", "is_error": False, "result": "DONE"}
)
MEMO: Final = "# 分析メモ\n\n読んだ表示、原因の仮説、変更の候補、予想（数値入り 1.23）。\n".encode()


@dataclass
class _Clock:
    moment: datetime = datetime(2026, 11, 20, 3, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.moment


@dataclass
class _Procs:
    """偽の起動（コマンドを記録するだけ。何も実行しない）。"""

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
        pid = 7000 + len(self.spawned)
        self.alive_pids.add(pid)
        (state_dir / "pid.txt").write_text(f"{pid}\n", encoding="utf-8")
        self.spawned.append(
            {
                "command": list(command),
                "cwd": cwd,
                "state_dir": state_dir,
                "env": dict(env or {}),
                "timeout_seconds": timeout_seconds,
            }
        )
        return pid


def _files(definitions: bool = True) -> dict[str, bytes]:
    files = {
        "research/trial_ledger.jsonl": b"\n",
        "research/adoption_reviews.jsonl": b"\n",
        f"research/hypotheses/taken/{CARD_ID}.yaml": RAW_CARD,
        POLICY: b"policy: 5\n",
        "docs/design/D25_research_runner_and_queue.md": D25,
    }
    if definitions:
        for name in ("ideator", "analyst", "verifier"):
            files[f".claude/agents/{name}.md"] = f"---\nname: {name}\n---\n".encode()
    return files


@dataclass
class World:
    repo: Path
    procs: _Procs
    clock: _Clock
    workers: ClaudeWorkers


@pytest.fixture
def world(tmp_path: Path) -> World:
    repo = tmp_path / "repo"
    version_dir = repo / "runs" / "experiments" / EXPERIMENT / "v1"
    (version_dir / "search").mkdir(parents=True)
    (version_dir / "report.md").write_text("# report\n", encoding="utf-8")
    procs, clock = _Procs(), _Clock()
    view = DictView(_files())
    workers = ClaudeWorkers(
        repo=repo,
        view=lambda: view,
        procs=procs,
        clock=clock,
        policy_path=lambda _view: POLICY,
    )
    return World(repo, procs, clock, workers)


def _request(role: str, version: int = 1) -> WorkerRequest:
    if role == "ideator":
        return WorkerRequest(role="ideator", attempt=1, extra={"capacity": "2"})
    return WorkerRequest(role=role, attempt=1, card_id=CARD_ID, version=version)


def _launch(world: World, role: str, version: int = 1) -> tuple[WorkerRequest, Path]:
    request = _request(role, version)
    world.workers.launch(request)
    return request, world.workers.bundle_dir(request)


def _finish(world: World, request: WorkerRequest, *, code: int = 0, log: str = SUCCESS) -> None:
    state = world.workers.state_dir(request)
    (state / "output.log").write_text(log, encoding="utf-8")
    (state / "exit_code.txt").write_text(f"{code}\n", encoding="utf-8")
    world.procs.alive_pids.clear()


def _change(**overrides: Any) -> bytes:
    data: dict[str, Any] = {
        "schema_version": 1,
        "card": CARD_ID,
        "from_version": 1,
        "decision": "CHANGE",
        "change_kind": "PARAMETERS",
        "operations": [
            {
                "op": "set_axis_values",
                "instance": "slow_ema",
                "parameter": "period",
                "values": [60, 120],
            }
        ],
        "reason": "長い期間の平均で騙しの交差を減らす",
        "prediction": "取引は減るが損切りの連続が短くなる",
    }
    data.update(overrides)
    return yaml.safe_dump(data, allow_unicode=True).encode()


# --- 起動 -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "agent"),
    [
        ("ideator", "ideator"),
        ("analyst_change", "analyst"),
        ("analyst_report", "analyst"),
        ("verifier", "verifier"),
    ],
)
def test_the_launch_uses_the_design_tools_and_the_bundle_as_cwd(
    world: World, role: str, agent: str
) -> None:
    request, bundle = _launch(world, role)
    [spawned] = world.procs.spawned
    command: list[str] = spawned["command"]
    assert command[:2] == ["claude", "-p"]
    assert command[command.index("--agent") + 1] == agent
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert command[command.index("--output-format") + 1] == "json"
    # ツールは読み取りと書き込みだけ（Bash・ネットワーク・エージェントの起動は無い）。
    tools = command[command.index("--tools") + 1].split(",")
    assert tools == ["Read", "Glob", "Grep", "Write"]
    assert not [part for part in command if "Bash" in part or "WebFetch" in part]
    # 確認なしで許すのはエージェント入力用ディレクトリの中の読み取りと out/ への書き込みだけ。
    allowed = command[command.index("--allowedTools") + 1].split(",")
    assert allowed == ["Read(./**)", "Edit(./out/**)"]
    assert "--strict-mcp-config" in command
    # 利用者の設定（エージェント入力用ディレクトリの外の読み取りの許可を含みうる）を読まない。
    assert command[command.index("--setting-sources") + 1] == "project"
    assert spawned["cwd"] == bundle
    # 包みの状態（終了コード・結果の JSON）はエージェント入力用ディレクトリの
    # 外（エージェントから見えない）。
    assert bundle not in Path(spawned["state_dir"]).parents
    assert (bundle / ".claude" / "agents" / f"{agent}.md").is_file()
    assert (bundle / "out").is_dir()
    assert world.workers.poll(request).status is WorkerStatus.RUNNING


def test_a_program_outside_the_allowed_list_is_not_launched(world: World) -> None:
    world.workers.program = "bash"
    request = _request("analyst_change")
    with pytest.raises(CommandNotAllowed):
        world.workers.launch(request)
    assert world.procs.spawned == []
    assert not world.workers.bundle_dir(request).exists()


def test_a_missing_definition_is_unavailable(world: World) -> None:
    view = DictView(_files(definitions=False))
    world.workers.view = lambda: view
    with pytest.raises(WorkerUnavailable):
        world.workers.launch(_request("verifier"))
    assert world.procs.spawned == []


def test_a_bundle_that_needs_something_outside_the_list_is_not_written(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = plan_bundle

    def wider(*args: Any, **kwargs: Any) -> BundlePlan:
        plan = original(*args, **kwargs)
        sealed = Entry("records/data/sealed/x.parquet", "repo:data/sealed/x.parquet", b"x")
        return BundlePlan(plan.scope, (*plan.entries, sealed))

    monkeypatch.setattr(workers_module, "plan_bundle", wider)
    request = _request("analyst_change")
    with pytest.raises(BundleOutOfScope):
        world.workers.launch(request)
    assert world.procs.spawned == []
    assert not world.workers.bundle_dir(request).exists()


def test_poll_without_an_exit_code_follows_the_process(world: World) -> None:
    request, _ = _launch(world, "verifier")
    assert world.workers.poll(request).status is WorkerStatus.RUNNING
    world.procs.alive_pids.clear()
    assert world.workers.poll(request).status is WorkerStatus.LOST
    assert world.workers.poll(_request("verifier", 2)).status is WorkerStatus.LOST


# --- 終わり方 -----------------------------------------------------------------------------


def test_a_usage_limit_answer_is_reported_as_the_usage_limit(world: World) -> None:
    request, _ = _launch(world, "verifier")
    log = json.dumps(
        {"subtype": "success", "is_error": True, "result": "Claude AI usage limit reached"}
    )
    _finish(world, request, code=1, log=log)
    assert world.workers.poll(request).status is WorkerStatus.USAGE_LIMIT


def test_an_error_ending_is_a_failure(world: World) -> None:
    request, bundle = _launch(world, "verifier")
    (bundle / "out" / "verdict.yaml").write_text("x: 1\n", encoding="utf-8")
    _finish(world, request, code=1, log="not json")
    assert world.workers.poll(request).status is WorkerStatus.FAILED


# --- 分析メモのハッシュ（決定 237） ---------------------------------------------------------


def test_the_runner_puts_the_memo_sha256_and_ignores_the_analyst_value(world: World) -> None:
    request, bundle = _launch(world, "analyst_change")
    (bundle / "out" / "analysis_memo.md").write_bytes(MEMO)
    (bundle / "out" / "change.yaml").write_bytes(_change(memo_sha256="0" * 64))
    _finish(world, request)
    poll = world.workers.poll(request)
    assert poll.status is WorkerStatus.DONE, poll.reason
    output = poll.output
    assert isinstance(output, ChangeOutput)
    real = hashlib.sha256(MEMO).hexdigest()
    assert output.memo_sha256 == real
    change = parse_change(output.raw, card_id=CARD_ID, expected_from_version=1)
    assert change.memo_sha256 == real
    assert b"0" * 64 not in output.raw
    # 分析メモは版のディレクトリの analysis/ に同じバイト列で写る。
    assert output.memo_path == f"runs/experiments/{EXPERIMENT}/v1/analysis/analysis_memo.md"
    assert (world.repo / output.memo_path).read_bytes() == MEMO


def test_a_change_without_the_memo_sha256_gets_it_from_the_runner(world: World) -> None:
    request, bundle = _launch(world, "analyst_change")
    (bundle / "out" / "analysis_memo.md").write_bytes(MEMO)
    (bundle / "out" / "change.yaml").write_bytes(_change())
    _finish(world, request)
    output = world.workers.poll(request).output
    assert isinstance(output, ChangeOutput)
    assert output.memo_sha256 == hashlib.sha256(MEMO).hexdigest()
    assert output.decision == "CHANGE"


def test_a_relaunched_analyst_finds_the_rejected_change_in_its_bundle(world: World) -> None:
    """退けた提案と止まった理由の識別子を、起動の文が指す名前で入力用ディレクトリに置く
    （D25 §4.7 の T40）。"""
    raw = _change(reason="前の提案の文")
    request = WorkerRequest(
        role="analyst_change",
        attempt=1,
        card_id=CARD_ID,
        version=1,
        extra={
            "note": "VALUE_MISSING: 前の変更の提案は規則で決められなかった",
            "rejected_change": base64.b64encode(raw).decode(),
            "rejected_reason": "VALUE_MISSING",
        },
    )
    world.workers.launch(request)
    bundle = world.workers.bundle_dir(request)
    assert (bundle / REJECTED_CHANGE).read_bytes() == raw
    assert (bundle / REJECTED_REASON).read_text(encoding="utf-8") == "VALUE_MISSING\n"
    text = worker_prompt(request, now="2026-11-24T01:00:00Z")
    named = re.findall(r"records/[a-z_.]+", text)
    assert named == [REJECTED_CHANGE, REJECTED_REASON]
    assert all((bundle / name).is_file() for name in named)
    # 普通の起動と、提案の無い止まりの後の起動では、無いファイルを指さない。
    for extra in ({}, {"note": "CONVERSION_STALE"}):
        other = WorkerRequest("analyst_change", 2, CARD_ID, 1, extra)
        world.workers.launch(other)
        assert not (world.workers.bundle_dir(other) / REJECTED_CHANGE).exists()
        assert "records/" not in worker_prompt(other, now="2026-11-24T01:00:00Z")


def test_digits_in_the_reason_are_out_of_rules(world: World) -> None:
    request, bundle = _launch(world, "analyst_change")
    (bundle / "out" / "analysis_memo.md").write_bytes(MEMO)
    (bundle / "out" / "change.yaml").write_bytes(_change(reason="期間を 2 倍にする"))
    _finish(world, request)
    poll = world.workers.poll(request)
    assert (poll.status, poll.reason) == (WorkerStatus.REJECTED, "CHANGE_OUT_OF_RULES")
    assert poll.rejected_change is not None and "期間を 2 倍にする" in poll.rejected_change.decode()
    assert not (world.repo / "runs" / "experiments" / EXPERIMENT / "v1" / "analysis").exists()


def test_an_ambiguous_change_carries_its_reason_identifier(world: World) -> None:
    request, bundle = _launch(world, "analyst_change")
    (bundle / "out" / "analysis_memo.md").write_bytes(MEMO)
    data = {"schema_version": 1, "card": CARD_ID, "from_version": 1, "decision": "AMBIGUOUS"}
    (bundle / "out" / "change.yaml").write_bytes(
        yaml.safe_dump({**data, "reason_id": "NEW_COMPONENT_NEEDED"}).encode()
    )
    _finish(world, request)
    output = world.workers.poll(request).output
    assert isinstance(output, ChangeOutput)
    assert (output.decision, output.reason) == ("AMBIGUOUS", "NEW_COMPONENT_NEEDED")


# --- 出力の検査（D25 §5.6） ------------------------------------------------------------------


def test_a_link_in_out_is_rejected(world: World, tmp_path: Path) -> None:
    request, bundle = _launch(world, "analyst_change")
    secret = tmp_path / "secret.md"
    secret.write_bytes(b"outside\n")
    os.symlink(secret, bundle / "out" / "analysis_memo.md")
    (bundle / "out" / "change.yaml").write_bytes(_change())
    _finish(world, request)
    poll = world.workers.poll(request)
    assert poll.status is WorkerStatus.FAILED and "リンク" in str(poll.reason)


def _add(path: Path, text: str = "x: 1\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


#: エージェント入力用ディレクトリの `out/` の外への手出し（書き換え・追加・削除）。
#: どれも境目の破れ（決定 245）。
BREACHES: Final[dict[str, Any]] = {
    "copy_changed": lambda b: (b / "rules" / "d25_3_1.md").write_text("changed\n"),
    "manifest_changed": lambda b: (b / "manifest.json").write_text('{"files": []}\n'),
    "definition_changed": lambda b: (b / ".claude" / "agents" / "verifier.md").write_text("x"),
    "file_added_in_a_place": lambda b: _add(b / "records" / "added.yaml"),
    "file_added_at_the_root": lambda b: _add(b / "notes.md"),
    "settings_added_in_claude": lambda b: _add(b / ".claude" / "settings.json", "{}"),
    "dir_added_at_the_root": lambda b: (b / "extra").mkdir(),
    "copy_deleted": lambda b: (b / "rules" / "d25_3_9.md").unlink(),
    "manifest_deleted": lambda b: (b / "manifest.json").unlink(),
    "link_added": lambda b: os.symlink("/etc/hosts", b / "rules" / "hosts"),
}


@pytest.mark.parametrize("breach", sorted(BREACHES))
def test_a_change_outside_out_is_a_boundary_breach(world: World, breach: str) -> None:
    """エージェント入力用ディレクトリの `out/`
    の外の書き換え・追加・削除（エージェント入力用ディレクトリの直下・`.claude/`・`manifest.json` を
    含む）は、エージェント入力用ディレクトリの外に記録した一覧と比べて見つけ、出力を使わずに
    境目の破れにする（決定 245）。"""
    request, bundle = _launch(world, "verifier")
    (bundle / "out" / "verdict.yaml").write_bytes(_verdict())
    BREACHES[breach](bundle)
    _finish(world, request)
    poll = world.workers.poll(request)
    assert poll.status is WorkerStatus.BOUNDARY_BROKEN, poll
    assert poll.output is None


def test_a_breach_wins_over_an_error_ending_and_a_vanished_worker(world: World) -> None:
    """誤りで終わった・結果なしで消えたエージェントも、エージェント入力用ディレクトリが
    変わっていれば境目の破れ（やり直す前に
    見る。やり直しでエージェント入力用ディレクトリを作り直すと形跡が消える）。"""
    request, bundle = _launch(world, "verifier")
    _add(bundle / "rules" / "added.md")
    _finish(world, request, code=1, log="not json")
    assert world.workers.poll(request).status is WorkerStatus.BOUNDARY_BROKEN
    request, bundle = _launch(world, "analyst_change")
    _add(bundle / "rules" / "added.md")
    world.procs.alive_pids.clear()
    assert world.workers.poll(request).status is WorkerStatus.BOUNDARY_BROKEN


def test_the_listing_is_kept_outside_the_bundle(world: World) -> None:
    """エージェント入力用ディレクトリの一覧（`manifest.json`・定義を含む全部）
    はエージェント入力用ディレクトリの外の状態の保存先に記録し、エージェント入力用ディレクトリの中の
    `manifest.json` を書き換えて一覧を合わせても見つかる。`out/` の中は一覧に入れない。"""
    request, bundle = _launch(world, "verifier")
    state = world.workers.state_dir(request)
    listing = json.loads((state / "bundle_listing.json").read_text(encoding="utf-8"))
    assert bundle not in state.parents
    assert "manifest.json" in listing["files"]
    assert ".claude/agents/verifier.md" in listing["files"]
    assert "out" in listing["dirs"] and not [p for p in listing["files"] if p.startswith("out")]
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    (bundle / "rules" / "d25_3_1.md").write_text("changed\n", encoding="utf-8")
    for item in manifest["files"]:
        if item["path"] == "rules/d25_3_1.md":
            item["sha256"] = hashlib.sha256(b"changed\n").hexdigest()
    (bundle / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (bundle / "out" / "verdict.yaml").write_bytes(_verdict())
    _finish(world, request)
    assert world.workers.poll(request).status is WorkerStatus.BOUNDARY_BROKEN


def test_writes_inside_out_are_not_a_breach(world: World) -> None:
    request, bundle = _launch(world, "verifier")
    (bundle / "out" / "verdict.yaml").write_bytes(_verdict())
    _add(bundle / "out" / "sub" / "notes.txt")
    _finish(world, request)
    assert world.workers.poll(request).status is WorkerStatus.DONE


def test_a_missing_listing_is_no_output(world: World) -> None:
    request, bundle = _launch(world, "verifier")
    (bundle / "out" / "verdict.yaml").write_bytes(_verdict())
    (world.workers.state_dir(request) / "bundle_listing.json").unlink()
    _finish(world, request)
    poll = world.workers.poll(request)
    assert poll.status is WorkerStatus.FAILED and "記録" in str(poll.reason)


# --- 上限（回数・時間）と文脈の絞り -------------------------------------------------------------


def test_the_launch_passes_the_limits_and_the_worker_env(world: World) -> None:
    request, _ = _launch(world, "verifier")
    [spawned] = world.procs.spawned
    command: list[str] = spawned["command"]
    assert command[command.index("--max-turns") + 1] == "100"
    assert spawned["timeout_seconds"] == 60 * 60
    # 自動の記憶と CLAUDE.md を読ませない（人間の決定 250。定義の読み込みは実機で確かめた）。
    assert spawned["env"] == {
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    }
    assert "--bare" not in command


def test_the_limits_come_from_the_config_on_main(world: World) -> None:
    files = _files()
    files["configs/runner/workers.yaml"] = b"schema_version: 1\nmax_turns: 7\ntimeout_minutes: 3\n"
    view = DictView(files)
    world.workers.view = lambda: view
    _launch(world, "verifier")
    [spawned] = world.procs.spawned
    command: list[str] = spawned["command"]
    assert command[command.index("--max-turns") + 1] == "7"
    assert spawned["timeout_seconds"] == 180


@pytest.mark.parametrize(
    "text",
    [
        b"schema_version: 1\nmax_turns: 0\ntimeout_minutes: 3\n",
        b"schema_version: 1\nmax_turns: true\ntimeout_minutes: 3\n",
        b"schema_version: 1\nmax_turns: 5\ntimeout_minutes: 99999\n",
        b"schema_version: 1\nmax_turns: 5\n",
        b"schema_version: 1\nmax_turns: 5\ntimeout_minutes: 3\nextra: 1\n",
    ],
)
def test_a_broken_limits_config_does_not_launch(world: World, text: bytes) -> None:
    files = _files()
    files["configs/runner/workers.yaml"] = text
    view = DictView(files)
    world.workers.view = lambda: view
    with pytest.raises(WorkerUnavailable):
        world.workers.launch(_request("verifier"))
    assert world.procs.spawned == []


def test_the_repository_limits_config_is_readable() -> None:
    raw = (REPO_ROOT / "configs" / "runner" / "workers.yaml").read_bytes()
    limits = workers_module.worker_limits(DictView({"configs/runner/workers.yaml": raw}))
    assert limits == workers_module.WorkerLimits()


def test_a_timed_out_worker_is_a_failure(world: World) -> None:
    request, bundle = _launch(world, "verifier")
    (bundle / "out" / "verdict.yaml").write_bytes(_verdict())
    (world.workers.state_dir(request) / "timed_out.txt").write_text("3600\n", encoding="utf-8")
    _finish(world, request, code=124, log="")
    poll = world.workers.poll(request)
    assert poll.status is WorkerStatus.FAILED and "時間切れ" in str(poll.reason)


def test_a_worker_that_hit_the_turn_limit_is_a_failure_not_a_usage_limit(world: World) -> None:
    request, bundle = _launch(world, "verifier")
    (bundle / "out" / "verdict.yaml").write_bytes(_verdict())
    log = json.dumps(
        {"subtype": "error_max_turns", "is_error": True, "result": "limit reached: max turns"}
    )
    _finish(world, request, code=1, log=log)
    poll = world.workers.poll(request)
    assert poll.status is WorkerStatus.FAILED and "回数の上限" in str(poll.reason)


def test_an_extra_file_is_discarded_and_recorded(world: World) -> None:
    request, bundle = _launch(world, "verifier")
    (bundle / "out" / "verdict.yaml").write_bytes(_verdict())
    (bundle / "out" / "notes.txt").write_text("extra\n", encoding="utf-8")
    _finish(world, request)
    poll = world.workers.poll(request)
    assert poll.status is WorkerStatus.DONE
    record = json.loads(
        (world.workers.state_dir(request) / "inspection.json").read_text(encoding="utf-8")
    )
    assert record["discarded"] == ["notes.txt"]


def test_a_too_large_output_is_rejected(world: World) -> None:
    request, bundle = _launch(world, "analyst_change")
    (bundle / "out" / "analysis_memo.md").write_bytes(b"x" * (MAX_FILE_BYTES + 1))
    (bundle / "out" / "change.yaml").write_bytes(_change())
    _finish(world, request)
    poll = world.workers.poll(request)
    assert poll.status is WorkerStatus.FAILED and "大きすぎる" in str(poll.reason)


def test_a_missing_output_is_a_failure(world: World) -> None:
    request, bundle = _launch(world, "analyst_change")
    (bundle / "out" / "analysis_memo.md").write_bytes(MEMO)
    _finish(world, request)
    assert world.workers.poll(request).status is WorkerStatus.FAILED


def test_the_report_text_is_kept_with_the_comparison(world: World) -> None:
    request, bundle = _launch(world, "analyst_report")
    (bundle / "out" / "comparison.md").write_text("| 版 | 値 |\n| 1 | 0.5 |\n", encoding="utf-8")
    text = {
        "schema_version": 1,
        "card": CARD_ID,
        "prediction": "上昇の局面で取引が多い",
        "change_reasons": ["騙しの交差を減らす"],
        "change_contents": ["長い平均の期間の軸の値を変えた"],
    }
    (bundle / "out" / "report_text.yaml").write_bytes(
        yaml.safe_dump(text, allow_unicode=True).encode()
    )
    _finish(world, request)
    output = world.workers.poll(request).output
    assert isinstance(output, ReportOutput)
    assert output.change_reasons == ("騙しの交差を減らす",)
    assert (world.repo / output.comparison_path).is_file()
    kept = world.repo / "runs" / "experiments" / EXPERIMENT / "v1" / "analysis" / "report_text.yaml"
    assert kept.is_file()


def test_digits_in_the_report_text_are_out_of_rules(world: World) -> None:
    request, bundle = _launch(world, "analyst_report")
    (bundle / "out" / "comparison.md").write_text("比較\n", encoding="utf-8")
    text = {
        "schema_version": 1,
        "card": CARD_ID,
        "prediction": "取引が ３ 割減る",
        "change_reasons": [],
        "change_contents": [],
    }
    (bundle / "out" / "report_text.yaml").write_bytes(
        yaml.safe_dump(text, allow_unicode=True).encode()
    )
    _finish(world, request)
    poll = world.workers.poll(request)
    assert (poll.status, poll.reason) == (WorkerStatus.REJECTED, "CHANGE_OUT_OF_RULES")


def test_the_ideator_cards_come_with_the_manifest_paths(world: World) -> None:
    request, bundle = _launch(world, "ideator")
    (bundle / "out" / "cards" / "a-20261120-new-rule.yaml").write_text("id: x\n", encoding="utf-8")
    _finish(world, request)
    output = world.workers.poll(request).output
    assert isinstance(output, IdeatorOutput)
    assert output.cards == (b"id: x\n",)
    assert "ledger/trial_ledger.jsonl" in output.read_paths
    assert output.unwritable is None


def test_the_ideator_unwritable_kinds_file_is_kept_apart_from_the_cards(world: World) -> None:
    """D47 §5.4・§9: 発想役の `out/` に書けない種類のファイルを 1 つ許す（形は Voyager Research
    Engine が見る）。"""
    request, bundle = _launch(world, "ideator")
    (bundle / "out" / "cards" / "a-20261120-new-rule.yaml").write_text("id: x\n", encoding="utf-8")
    (bundle / "out" / "unwritable_kinds.yaml").write_text("kinds: []\n", encoding="utf-8")
    _finish(world, request)
    output = world.workers.poll(request).output
    assert isinstance(output, IdeatorOutput)
    assert output.cards == (b"id: x\n",)
    assert output.unwritable == b"kinds: []\n"


def test_the_unwritable_kinds_file_is_extra_for_other_roles(world: World) -> None:
    request, bundle = _launch(world, "verifier")
    (bundle / "out" / "verdict.yaml").write_bytes(_verdict())
    (bundle / "out" / "unwritable_kinds.yaml").write_text("kinds: []\n", encoding="utf-8")
    _finish(world, request)
    assert world.workers.poll(request).status is WorkerStatus.DONE
    record = json.loads(
        (world.workers.state_dir(request) / "inspection.json").read_text(encoding="utf-8")
    )
    assert record["discarded"] == ["unwritable_kinds.yaml"]


# --- 確かめ役の判定ファイル（#200 の仮置き 6） ---------------------------------------------------


def _verdict(**overrides: Any) -> bytes:
    data: dict[str, Any] = {
        "schema_version": 1,
        "card": CARD_ID,
        "result": "PASS",
        "checks": {
            "reason_from_memo": "PASS",
            "content_matches_reason": "PASS",
            "prediction_before_change": "PASS",
            "no_digits_in_report_text": "PASS",
        },
        "reasons": [],
    }
    data.update(overrides)
    return yaml.safe_dump(data).encode()


def test_the_verdict_pass_and_fail_are_read() -> None:
    assert verdict_of(_verdict(), CARD_ID) == VerdictOutput(passed=True, reasons=())
    failed = _verdict(
        result="FAIL",
        checks={
            "reason_from_memo": "FAIL",
            "content_matches_reason": "PASS",
            "prediction_before_change": "PASS",
            "no_digits_in_report_text": "PASS",
        },
        reasons=["REASON_NOT_FROM_MEMO"],
    )
    assert verdict_of(failed, CARD_ID) == VerdictOutput(
        passed=False, reasons=("REASON_NOT_FROM_MEMO",)
    )


@pytest.mark.parametrize(
    "raw",
    [
        b"::: not yaml",
        _verdict(result="FAIL"),  # 全部 PASS なのに FAIL
        _verdict(reasons=["REASON_NOT_FROM_MEMO"]),  # PASS なのに理由がある
        _verdict(card="h-20261120-other"),
        _verdict(checks={"reason_from_memo": "PASS"}),
        _verdict(result="MAYBE"),
        _verdict(extra="x"),
        _verdict(result=[]),  # 型の違う値（Codex 1 巡目の指摘）
        _verdict(
            checks={
                "reason_from_memo": ["PASS"],
                "content_matches_reason": "PASS",
                "prediction_before_change": "PASS",
                "no_digits_in_report_text": "PASS",
            }
        ),
    ],
)
def test_a_broken_verdict_is_no_output(raw: bytes, world: World) -> None:
    assert verdict_of(raw, CARD_ID) is None
    request, bundle = _launch(world, "verifier")
    (bundle / "out" / "verdict.yaml").write_bytes(raw)
    _finish(world, request)
    assert world.workers.poll(request).status is WorkerStatus.FAILED


# --- Voyager Research Engine との受け渡し ---------------------------------------------------------


@dataclass
class _Refusing:
    """起動のコマンドが許可の一覧に無いと知らせるエージェントの口。"""

    def launch(self, request: WorkerRequest) -> None:
        raise CommandNotAllowed("bash")

    def poll(self, request: WorkerRequest) -> WorkerPoll:
        return WorkerPoll(WorkerStatus.LOST)


@dataclass
class _RefusingGate:
    def check(self, inputs: GateInputs) -> GateResult:
        raise CommandNotAllowed("curl")


def _card_at(rig: Rig, phase: str) -> None:
    rig.world.put_on_main({f"research/hypotheses/taken/{CARD_ID}.yaml": RAW_CARD})
    store = StateStore(rig.paths.state_dir)
    store.save_card(
        CardState(
            card_id=CARD_ID,
            mouth="human",
            phase=phase,
            taken_at=format_time(rig.clock.now()),
            symbol="GBPUSD",
            experiment=EXPERIMENT,
            version=2,
            executions={"2": {"experiment_id": "a" * 64, "execution": 1}},
            prereg_commits={"2": "c" * 40},
            repro="MATCH",
        )
    )
    store.save_global(GlobalState(boot_id="boot-1", cards=[CARD_ID], weekly_last_week="2026-11-16"))


def _with(rig: Rig, **ports: object) -> Runner:
    base = rig.runner().ports
    replaced = Ports(**{name: getattr(base, name) for name in base.__dataclass_fields__})
    for name, value in ports.items():
        object.__setattr__(replaced, name, value)
    return Runner(rig.paths, replaced)


def test_a_worker_command_outside_the_list_stops_everything(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    _card_at(rig, "C8")
    rig.clock.advance(minutes=5)
    _with(rig, workers=_Refusing()).step()
    state = rig.state()
    reasons = {item["reason"]: item for item in state["reasons"]}
    assert reasons["COST_RISK"]["card"] == CARD_ID
    assert "worker" not in rig.card(CARD_ID)["procs"]


def test_a_gate_command_outside_the_list_stops_everything(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    _card_at(rig, "C9")
    rig.clock.advance(minutes=5)
    _with(rig, gate=_RefusingGate()).step()
    reasons = {item["reason"]: item for item in rig.state()["reasons"]}
    assert reasons["COST_RISK"]["card"] == CARD_ID


def test_the_gate_gets_the_identifiers_from_the_card_state(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    _card_at(rig, "C9")
    rig.step()
    [inputs] = rig.gate.seen
    assert (inputs.card_id, inputs.experiment, inputs.versions) == (CARD_ID, EXPERIMENT, (1, 2))
    assert inputs.prereg_commits == {"2": "c" * 40} and inputs.repro == "MATCH"


def test_the_launch_grace_counts_from_the_launch_time(world: World) -> None:
    request, _ = _launch(world, "verifier")
    (world.workers.state_dir(request) / "pid.txt").unlink()
    assert world.workers.poll(request).status is WorkerStatus.RUNNING
    world.clock.moment += timedelta(minutes=11)
    assert world.workers.poll(request).status is WorkerStatus.LOST


@pytest.mark.parametrize("decision", [[], ["CHANGE"], {"a": 1}, 3])
def test_a_decision_of_the_wrong_type_is_no_output(world: World, decision: object) -> None:
    request, bundle = _launch(world, "analyst_change")
    (bundle / "out" / "analysis_memo.md").write_bytes(MEMO)
    (bundle / "out" / "change.yaml").write_bytes(_change(decision=decision))
    _finish(world, request)
    assert world.workers.poll(request).status is WorkerStatus.FAILED


# --- main のエージェントの定義（PR #200）との突き合わせ -------------------------------------------

REPO_ROOT: Final = Path(__file__).resolve().parents[3]


def _definition(agent: str) -> tuple[dict[str, Any], str]:
    text = (REPO_ROOT / ".claude" / "agents" / f"{agent}.md").read_text(encoding="utf-8")
    _, front, body = text.split("---\n", 2)
    loaded = yaml.safe_load(front)
    assert isinstance(loaded, dict)
    return loaded, body


@pytest.mark.parametrize("role", sorted(AGENT_OF_ROLE))
def test_the_launch_matches_the_definition_on_main(role: str) -> None:
    """起動の実物（役の名前・ツール・出力のファイル・エージェント入力用ディレクトリの場所）が、
    定義の書いたとおり。"""
    agent = AGENT_OF_ROLE[role]
    front, body = _definition(agent)
    assert front["name"] == agent
    tools = FIGURE_TOOLS if role == FIGURE_ROLE else AVAILABLE_TOOLS
    assert {item.strip() for item in str(front["tools"]).split(",")} == set(tools.split(","))
    for name in (*REQUIRED_OUTPUTS[role], *OPTIONAL_OUTPUTS.get(role, ())):
        assert f"out/{name}" in body, (agent, name)
    if role == "ideator":
        assert "out/cards/" in body
    if role == FIGURE_ROLE:
        # 図の書き手のエージェント入力用ディレクトリは決まった名前のファイルだけ（D41 の仮置き
        # 22）。
        for name in FIGURE_FILES:
            assert f"`{name}`" in body or f"`{name.split('/')[0]}/" in body, (agent, name)
        return
    for place in ROLE_PLACES[role]:
        assert f"`{place}/" in body, (agent, place)


def test_the_verdict_names_match_the_verifier_definition() -> None:
    _, body = _definition("verifier")
    for check, reason in VERDICT_CHECKS.items():
        assert f"`{check}`" in body and f"`{reason}`" in body


def test_the_report_text_keys_match_the_analyst_definition() -> None:
    _, body = _definition("analyst")
    for key in ("schema_version", "card", "prediction", "change_reasons", "change_contents"):
        assert f"{key}:" in body
    assert "memo_sha256" in body and "この行は書かない" in body


# --- 保存先の口（D37 §5.3.4、実装 PR 5）: AWS のカードのエージェント入力用ディレクトリと分析役の
# 出力 -----------------


def _remote_world(tmp_path: Path, local: World) -> tuple[World, Any]:
    """同じ版のディレクトリを研究の保存先（偽物の S3）にだけ置いた世界（AWS のカード）。"""
    from tests.fixtures.research_store import MemoryS3, memory_store, upload_tree
    from tools.ops.research_runner.store import LocalStore, VersionStores

    # S3 には空のディレクトリが無い（探索の実験の `search/` には、いつも束縛の記録などがある）。
    search = local.repo / "runs" / "experiments" / EXPERIMENT / "v1" / "search"
    (search / "ledger_execution.json").write_bytes(b"{}")
    client = MemoryS3(page_size=2)
    upload_tree(client, local.repo)
    repo = tmp_path / "remote-repo"
    repo.mkdir()
    procs, clock = _Procs(), _Clock()
    view = DictView(_files())
    stores = VersionStores(
        local=LocalStore(repo),
        remote=memory_store(client),
        is_remote=lambda card_id: card_id == CARD_ID,
        workcopy_root=tmp_path / "workcopy",
    )
    workers = ClaudeWorkers(
        repo=repo,
        view=lambda: view,
        procs=procs,
        clock=clock,
        policy_path=lambda _view: POLICY,
        stores=stores,
    )
    return World(repo, procs, clock, workers), client


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.mark.parametrize("role", ["analyst_change", "analyst_report", "verifier"])
def test_an_aws_card_bundle_has_the_same_contents_as_a_mac_card_bundle(
    world: World, tmp_path: Path, role: str
) -> None:
    """エージェント入力用ディレクトリは S3 の版のディレクトリから同じ中身で作られる（D37 §10 の
    2）。エージェント入力用ディレクトリの中身・読める
    範囲・検査は変えない。"""
    remote, _ = _remote_world(tmp_path, world)
    _, local_bundle = _launch(world, role)
    _, remote_bundle = _launch(remote, role)
    assert _tree(remote_bundle) == _tree(local_bundle)
    assert not (remote.repo / "runs" / "experiments").exists()


def test_the_analyst_memo_of_an_aws_card_is_reflected_to_the_research_store(
    world: World, tmp_path: Path
) -> None:
    remote, client = _remote_world(tmp_path, world)
    request, bundle = _launch(remote, "analyst_change")
    (bundle / "out" / "analysis_memo.md").write_bytes(MEMO)
    (bundle / "out" / "change.yaml").write_bytes(_change())
    _finish(remote, request)
    poll = remote.workers.poll(request)
    assert poll.status is WorkerStatus.DONE, poll.reason
    output = poll.output
    assert isinstance(output, ChangeOutput)
    key = f"runs/experiments/{EXPERIMENT}/v1/analysis/analysis_memo.md"
    assert output.memo_path == key
    assert client.objects[key][0] == MEMO
    assert not (remote.repo / key).exists()
    # 反映の計画は反映し終えたら消える（Voyager Research Engine の状態の保存先の外の物を残さない）。
    assert not list((remote.repo / "runs" / "runner" / "state" / "cloud" / "reflect").glob("*"))


def test_a_foreign_change_to_the_analysis_place_stops_with_a_conflict(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """反映の直前の一覧の後に、ほかの書き手が同じ物を書いた（書き手が 1 者の規則の崩れ）: 書かずに
    `VersionDirConflict`（Voyager Research Engine が `VERSION_DIR_CONFLICT` で止める）。"""
    from tools.ops.research_runner import reflect
    from tools.ops.research_runner.reflect import VersionDirConflict

    remote, client = _remote_world(tmp_path, world)
    request, bundle = _launch(remote, "analyst_change")
    (bundle / "out" / "analysis_memo.md").write_bytes(MEMO)
    (bundle / "out" / "change.yaml").write_bytes(_change())
    _finish(remote, request)
    key = f"runs/experiments/{EXPERIMENT}/v1/analysis/analysis_memo.md"
    original = reflect.apply_plan

    def interfere(target: Any, plan: Any, source: Any) -> Any:
        client.objects[key] = (b"someone else", {})
        return original(target, plan, source)

    monkeypatch.setattr(reflect, "apply_plan", interfere)
    with pytest.raises(VersionDirConflict):
        remote.workers.poll(request)
    assert client.objects[key][0] == b"someone else"


# --- 組み立て（`cli.build_runner`）の配線: エージェントの口に保存先の口を渡す（D37 §5.3.4） -------
#
# 上のテストは `ClaudeWorkers` に保存先の口を手で渡していて、Voyager Research Engine の組み立てが
# 渡しているかは
# 確かめていなかった（最初の AWS のカードの分析役のエージェント入力用ディレクトリに報告が
# 無かった原因）。下のテストは実物の
# 組み立てを通す。git・AWS・claude は呼ばない（設定は `origin/main` の代わりに渡し、研究の保存先の
# client は偽物の S3、起動は偽の `Processes`）。


def _compute(place: str, bucket: str, workcopy: Path) -> dict[str, Any]:
    """`configs/runner/compute.yaml` の形の人工の設定（数値はテストの中だけの値）。"""
    return {
        "schema_version": 1,
        "place": place,
        "aws": {
            "research_bucket": bucket,
            "profile": "odyssey-test",
            "launch_template": "odyssey-test",
            "max_machines": 1,
            "max_reviews": 1,
            "monthly_budget_usd": 1,
            "prices_usd": {
                "instance_hour": 0.1,
                "disk_gb_month": 0.1,
                "public_ip_hour": 0.1,
                "storage_month": 1,
            },
            "workcopy_root": str(workcopy),
        },
    }


def _assembled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, client: Any, *, place: str = "aws"
) -> Runner:
    """実物の組み立て `cli.build_runner` で作った Voyager Research Engine（`place: mac` は
    研究の保存先なし）。"""
    from tests.fixtures.research_store import BUCKET
    from tools.ops.research_runner import cli
    from tools.ops.research_runner.compute import parse_compute

    bucket = BUCKET if place == "aws" else ""
    settings = parse_compute(_compute(place, bucket, tmp_path / "workcopy"))
    monkeypatch.setattr(cli, "origin_settings", lambda view, exec_worktree: (settings, None))
    monkeypatch.setattr(cli, "research_store_client", lambda *, profile: client)
    repo = tmp_path / "main-checkout"
    repo.mkdir()
    return cli.build_runner(repo, tmp_path / "exec", tmp_path / "snapshots")


def test_the_assembled_runner_hands_the_store_to_the_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`place: aws` の組み立ては、関門と同じ保存先の口をエージェントの口にも渡す（配線の抜けの
    再発防止）。"""
    from tests.fixtures.research_store import MemoryS3
    from tools.ops.research_runner.gate import LocalGate

    runner = _assembled(tmp_path, monkeypatch, MemoryS3())
    stores = runner.ports.stores
    assert stores is not None and stores.remote is not None
    workers = runner.ports.workers
    assert isinstance(workers, ClaudeWorkers)
    assert workers.stores is stores
    gate = runner.ports.gate
    assert isinstance(gate, LocalGate) and gate.stores is stores


def test_the_assembled_mac_runner_keeps_the_workers_on_the_local_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """研究の保存先の無い Mac の設定では、いまと同じに手元の `runs/` だけ（保存先の口なし）。"""
    from tests.fixtures.research_store import MemoryS3

    runner = _assembled(tmp_path, monkeypatch, MemoryS3(), place="mac")
    assert runner.ports.stores is None
    workers = runner.ports.workers
    assert isinstance(workers, ClaudeWorkers)
    assert workers.stores is None


@pytest.mark.parametrize("role", ["analyst_change", "analyst_report", "verifier", "ideator"])
def test_an_aws_card_bundle_from_the_assembled_runner_has_the_reports(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    """報告が研究の保存先（偽物の S3）にだけあり主の worktree の `runs/` に無い AWS のカードでも、
    組み立てた Voyager Research Engine のエージェント入力用ディレクトリは Mac
    のカードのエージェント入力用ディレクトリと同じ中身（報告を含む。D37 §5.3.4）。"""
    from tests.fixtures.research_store import MemoryS3, upload_tree

    search = world.repo / "runs" / "experiments" / EXPERIMENT / "v1" / "search"
    (search / "ledger_execution.json").write_bytes(b"{}")
    client = MemoryS3(page_size=2)
    upload_tree(client, world.repo)
    runner = _assembled(tmp_path, monkeypatch, client)
    runner.places.fix(CARD_ID, "aws", "2026-12-11T00:00:00Z")
    workers = runner.ports.workers
    assert isinstance(workers, ClaudeWorkers)
    # エージェント入力用ディレクトリの元（`origin/main` の時点）と起動だけをテストの偽物に
    # 替える（保存先の口は組み立てのまま）。
    view = DictView(_files())
    workers.view = lambda: view
    workers.procs = _Procs()
    workers.clock = world.clock
    workers.policy_path = lambda _view: POLICY
    request = _request(role)
    workers.launch(request)
    _, mac_bundle = _launch(world, role)
    bundle = workers.bundle_dir(request)
    assert _tree(bundle) == _tree(mac_bundle)
    if "reports" in ROLE_PLACES[role]:
        report = bundle / "reports" / EXPERIMENT / "v1" / "report.md"
        assert report.read_text(encoding="utf-8") == "# report\n"
    assert not (runner.paths.repo / "runs" / "experiments").exists()


@pytest.mark.parametrize("role", ["analyst_change", "analyst_report", "verifier", "ideator"])
def test_a_mirrored_mac_card_bundle_from_the_work_copy_matches_the_local_bundle(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    """D40 §8.2 の PR 4 の行・§4.3: Mac の結果の写し（1 つの写しの仕組みの層 1・層 2）で S3 に写した
    版のディレクトリを、正本を切り替えた後に作業用の写しから読むエージェント入力用ディレクトリは、
    手元から作るエージェント入力用ディレクトリと同じ中身。"""
    from tests.fixtures.research_store import MemoryS3, memory_store
    from tools.ops.research_runner.store import LocalStore, version_prefix
    from tools.ops.research_runner.workcopy import MirrorCard, mirror_mac_results

    search = world.repo / "runs" / "experiments" / EXPERIMENT / "v1" / "search"
    (search / "ledger_execution.json").write_bytes(b"{}")
    (world.repo / "runs" / "experiments" / EXPERIMENT / "v1" / "console.log").write_bytes(b"x")
    client = MemoryS3(page_size=2)
    card = MirrorCard(CARD_ID, (version_prefix(EXPERIMENT, 1),))
    report = mirror_mac_results(
        LocalStore(world.repo), memory_store(client), tmp_path / "mirror-state", lambda: [card]
    )
    assert report.binding_conflict is None
    assert report.cards is not None and report.cards[0].conflict == ()
    runner = _assembled(tmp_path, monkeypatch, client)
    runner.places.fix(CARD_ID, "mac", "2026-12-12T00:00:00Z", mirror=True)
    runner.places.switch_results(CARD_ID, "2026-12-12T01:00:00Z")
    workers = runner.ports.workers
    assert isinstance(workers, ClaudeWorkers)
    view = DictView(_files())
    workers.view = lambda: view
    workers.procs = _Procs()
    workers.clock = world.clock
    workers.policy_path = lambda _view: POLICY
    request = _request(role)
    workers.launch(request)
    _, mac_bundle = _launch(world, role)
    assert _tree(workers.bundle_dir(request)) == _tree(mac_bundle)
    assert not (runner.paths.repo / "runs" / "experiments").exists()


# --- 足りない部品の文（D49 §5.5 の 3、決定 D49-P9、D49 実装 PR 2 の選択 2） ----------------------


@pytest.mark.parametrize(
    ("missing", "expected"),
    [
        ("終値が直近の平均からどれだけ離れたかの線", "終値が直近の平均からどれだけ離れたかの線"),
        ("期間 20 の平均からの離れ", None),  # 数字の入った文は捨て、止まりは理由の識別子だけ
    ],
)
def test_an_ambiguous_change_carries_the_missing_component(
    world: World, missing: str, expected: str | None
) -> None:
    request, bundle = _launch(world, "analyst_change")
    (bundle / "out" / "analysis_memo.md").write_bytes(MEMO)
    data = {"schema_version": 1, "card": CARD_ID, "from_version": 1, "decision": "AMBIGUOUS"}
    (bundle / "out" / "change.yaml").write_bytes(
        yaml.safe_dump(
            {**data, "reason_id": "NEEDS_COMPONENT", "missing_component": missing},
            allow_unicode=True,
        ).encode()
    )
    _finish(world, request)
    poll = world.workers.poll(request)
    assert poll.status is WorkerStatus.DONE, poll.reason
    output = poll.output
    assert isinstance(output, ChangeOutput)
    assert (output.decision, output.reason) == ("AMBIGUOUS", "NEEDS_COMPONENT")
    assert output.missing_component == expected


# --- 足りない部品の文: 実際の受け取りの経路（PR #525 の Codex 3 巡目） ----------------------------

#: YAML が文字列以外として読む値・受け取れない文と、受け取れる文（最後の 1 つ）。
_MISSING_VALUES: Final = (
    (".nan", None),
    (".inf", None),
    ("-.inf", None),
    ("2026-12-01", None),
    ("2026-12-01 10:00:00", None),
    ("7", None),
    ("1.5", None),
    ("true", None),
    ("null", None),
    ("[時刻の条件]", None),
    ("{条件: 時刻}", None),
    ('"' + "長" * 201 + '"', None),
    ('"鳴る\\a条件"', None),
    ("朝 9 時の後だけ取引を許す条件", None),
    ('""', None),
    ("時刻で取引を許す条件", "時刻で取引を許す条件"),
)


def _ambiguous_yaml(value: str, *, decision: str = "AMBIGUOUS") -> bytes:
    head = f"schema_version: 1\ncard: {CARD_ID}\nfrom_version: 1\ndecision: {decision}\n"
    if decision == "AMBIGUOUS":
        head += "reason_id: NEEDS_COMPONENT\n"
    else:
        head += (
            "change_kind: PARAMETERS\noperations:\n  - op: set_axis_values\n"
            "    instance: slow_ema\n    parameter: period\n    values: [60, 80]\n"
            "reason: 長い側を短くする\nprediction: 取引が増える\n"
        )
    return f"{head}missing_component: {value}\n".encode()


def _poll_change(world: World, raw: bytes) -> Any:
    request, bundle = _launch(world, "analyst_change")
    (bundle / "out" / "analysis_memo.md").write_bytes(MEMO)
    (bundle / "out" / "change.yaml").write_bytes(raw)
    _finish(world, request)
    return world.workers.poll(request)


@pytest.mark.parametrize(
    ("value", "expected"), _MISSING_VALUES, ids=[v for v, _ in _MISSING_VALUES]
)
def test_any_missing_component_value_keeps_the_ambiguous_stop(
    world: World, value: str, expected: str | None
) -> None:
    """どんな値でも、エージェントの結果は FAILED にならず、受け取れない値は文だけを捨てて同じ止まり
    （`AMBIGUOUS`・`NEEDS_COMPONENT`）になる（D49 §5.5 の 3・PR2-P11）。"""
    poll = _poll_change(world, _ambiguous_yaml(value))
    assert poll.status is WorkerStatus.DONE, poll.reason
    output = poll.output
    assert isinstance(output, ChangeOutput)
    assert (output.decision, output.reason, output.missing_component) == (
        "AMBIGUOUS",
        "NEEDS_COMPONENT",
        expected,
    )
    # 受け取った提案のバイト列にも、捨てた値は残らない。
    assert (b"missing_component" in output.raw) == (expected is not None)


@pytest.mark.parametrize("value", ["時刻で取引を許す条件", "朝 9 時の条件"])
def test_a_missing_component_on_a_change_is_still_out_of_rules(world: World, value: str) -> None:
    """`CHANGE` の提案にこの欄があるときは、今までどおり書式に無い項目として規則の外。"""
    poll = _poll_change(world, _ambiguous_yaml(value, decision="CHANGE"))
    assert (poll.status, poll.reason) == (WorkerStatus.REJECTED, "CHANGE_OUT_OF_RULES")


def test_a_non_text_missing_component_on_a_change_fails_like_any_unknown_field(
    world: World,
) -> None:
    """`CHANGE` の提案の文字列でない値は、ほかの書式に無い項目の文字列でない値と同じ扱い（今の動き。
    この PR では変えない）。"""
    with_field = _poll_change(world, _ambiguous_yaml(".nan", decision="CHANGE"))
    other = _poll_change(
        world,
        _ambiguous_yaml(".nan", decision="CHANGE").replace(
            b"missing_component:", b"unknown_field:"
        ),
    )
    assert with_field.status is other.status
    assert with_field.reason == other.reason


@pytest.mark.parametrize(
    ("value", "expected"),
    [(".nan", None), ("2026-12-01", None), ("時刻で取引を許す条件", "時刻で取引を許す条件")],
)
def test_the_received_change_reaches_the_stop_issue(
    world: World, tmp_path: Path, value: str, expected: str | None
) -> None:
    """エージェントの出力の検査 → メモの識別子の埋め込み → 提案の検査 → 止まりの issue の本文まで
    通す。"""
    from tests.unit.tools.test_research_runner_flow import QUEUE, _run_version, _until
    from tests.unit.tools.test_research_runner_flow import _launch as launch_card

    output = _poll_change(world, _ambiguous_yaml(value)).output
    assert isinstance(output, ChangeOutput)
    rig = make_rig(tmp_path / "rig")
    rig.world.put_on_main({QUEUE: card_bytes(card_data())})
    rig.workers.add("analyst_change", output)
    launch_card(rig)
    _run_version(rig, 1)
    _until(rig, "C13")
    body = rig.world.issue_for("AMBIGUOUS_RULE").body
    assert "分析役の理由: NEEDS_COMPONENT" in body
    assert ("足りない部品: " in body) == (expected is not None)
    if expected is not None:
        assert f"足りない部品: {expected}\n" in body
