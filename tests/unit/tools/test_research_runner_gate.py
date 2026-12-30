"""関門の機械の項目のテスト（D25 §5.5 の 1〜5）。人工の台帳・記録票・レポートと、偽のコマンド。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

import pytest

from tests.fixtures.git_origin import git, isolate_git, publish_repo
from tools.ops.hypothesis_cards.repo import DictView, ToolFailure
from tools.ops.research_runner.adapters import LocalGit
from tools.ops.research_runner.gate import NOT_INDEPENDENT_NOTE, LocalGate
from tools.ops.research_runner.ports import (
    CommandNotAllowed,
    CommitMissing,
    GateInputs,
    GateResult,
)

EXPERIMENT: Final = "c_h20261120_dual_ema_gbpusd"
RECORD_1: Final = "1" * 32
RECORD_2: Final = "2" * 32


def _row(event: str, record: str, execution: int, lineage: Any = None) -> str:
    return json.dumps(
        {"event": event, "experiment_id": record, "execution": execution, "lineage": lineage}
    )


def _ledger(*, derived: str = RECORD_1, kinds: Sequence[str] = ("PARAMETERS",)) -> bytes:
    lineage = {
        "derived_from": {"experiment_id": derived, "execution": 1},
        "change_kinds": list(kinds),
        "viewed_before": [],
        # 台帳の実際の形（`fs_store` の `_cdigest_of`）。
        "note_digest": {"algorithm": "sha256", "hex": "d" * 64},
    }
    rows = [
        _row("STARTED", RECORD_1, 1),
        _row("FINISHED", RECORD_1, 1),
        _row("STARTED", RECORD_2, 1, lineage),
        _row("FINISHED", RECORD_2, 1),
    ]
    return ("\n".join(rows) + "\n").encode()


class _World:
    def __init__(self, root: Path) -> None:
        self.repo = root / "repo"
        self.exec = root / "exec"
        self.ledger = _ledger()
        self.ancestors: set[tuple[str, str]] = {("p1", "g1"), ("p2", "g2")}
        self.codes: list[int] = [0, 0]
        self.commands: list[list[str]] = []
        for version, commit in ((1, "g1"), (2, "g2")):
            base = self.repo / "runs" / "experiments" / EXPERIMENT / f"v{version}"
            base.mkdir(parents=True)
            (base / "experiment_manifest.json").write_text(
                json.dumps({"git_commit": commit, "git_dirty": False}), encoding="utf-8"
            )
            note = NOT_INDEPENDENT_NOTE if version == 2 else ""
            (base / "report.md").write_text(f"# 判定\n\n{note}\n", encoding="utf-8")

    def run(self, command: Sequence[str], cwd: Path) -> int:
        self.commands.append(list(command))
        return self.codes[len(self.commands) - 1]

    def gate(self, **kw: Any) -> LocalGate:
        view = DictView({"research/trial_ledger.jsonl": self.ledger})
        return LocalGate(
            repo=self.repo,
            exec_worktree=self.exec,
            view=lambda: view,
            is_ancestor=lambda a, b: (a, b) in self.ancestors,
            run=self.run,
            **kw,
        )


def _inputs(**overrides: Any) -> GateInputs:
    data: dict[str, Any] = {
        "card_id": "h-20261120-dual-ema",
        "experiment": EXPERIMENT,
        "versions": (1, 2),
        "prereg_commits": {"1": "p1", "2": "p2"},
        "executions": {
            "1": {"experiment_id": RECORD_1, "execution": 1},
            "2": {"experiment_id": RECORD_2, "execution": 1},
        },
        "repro": "MATCH",
    }
    data.update(overrides)
    return GateInputs(**data)


@pytest.fixture
def world(tmp_path: Path) -> _World:
    return _World(tmp_path)


def _items(world: _World, inputs: GateInputs | None = None) -> dict[int, bool]:
    return dict(world.gate().check(inputs or _inputs()).items)


def test_all_items_pass(world: _World) -> None:
    result = world.gate().check(_inputs())
    assert result.passed and [item for item, _ in result.items] == [1, 2, 3, 4, 5]
    # レポートの作り直しは全版に当て、許可の一覧の `experiment report` だけを実行する。
    assert [command[3:6] for command in world.commands] == [
        ["odyssey-fx", "experiment", "report"]
    ] * 2


def test_a_dirty_or_unrelated_record_fails_item_1(world: _World) -> None:
    world.ancestors.discard(("p2", "g2"))
    assert _items(world)[1] is False


def test_a_missing_record_commit_fails_item_1_but_a_git_failure_is_raised(world: _World) -> None:
    """記録票のコミットだけが履歴に無ければ今までどおり不合格（決定 D46-U29）、git 自体の失敗は
    不合格にせずツールの失敗（決定 D46-U28）。"""

    def check(error: ToolFailure) -> GateResult:
        def ancestor(first: str, second: str) -> bool:
            raise error

        gate = world.gate()
        gate.is_ancestor = ancestor
        world.commands.clear()
        return gate.check(_inputs())

    assert dict(check(CommitMissing("人工の失敗")).items)[1] is False
    with pytest.raises(ToolFailure, match="人工の失敗"):
        check(ToolFailure("人工の失敗"))


def test_only_a_missing_record_commit_is_a_rejection(
    world: _World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """本物の git で: 記録票のコミットだけが履歴に無ければ不合格（決定 D46-U29）。事前登録の側が
    無ければ（両方が無いときを含む）不合格にせずツールの失敗（決定 D46-U33）。記録が空なら、git に
    聞かずに不合格（決定 D46-U35）。"""
    isolate_git(monkeypatch, tmp_path / "home")
    repo = tmp_path / "git"
    repo.mkdir()
    (repo / "artificial.txt").write_text("x", encoding="utf-8")
    publish_repo(repo, tmp_path / "origin")
    adapter = LocalGit(repo, tmp_path / "exec")
    present, absent = git(repo, "rev-parse", "HEAD"), "1" * 40

    def item_1(prereg: str, record: str) -> bool:
        base = world.repo / "runs" / "experiments" / EXPERIMENT / "v1"
        (base / "experiment_manifest.json").write_text(
            json.dumps({"git_commit": record, "git_dirty": False}), encoding="utf-8"
        )
        world.commands.clear()
        gate = world.gate()
        gate.is_ancestor = adapter.is_ancestor_checked
        inputs = _inputs(versions=(1,), prereg_commits={"1": prereg})
        return dict(gate.check(inputs).items)[1]

    assert item_1(present, present) is True
    assert item_1(present, absent) is False
    assert item_1("", present) is False
    for record in (present, absent):
        with pytest.raises(ToolFailure):
            item_1(absent, record)


def test_a_dirty_tree_fails_item_1(world: _World) -> None:
    manifest = world.repo / "runs" / "experiments" / EXPERIMENT / "v1" / "experiment_manifest.json"
    manifest.write_text(json.dumps({"git_commit": "g1", "git_dirty": True}), encoding="utf-8")
    assert _items(world)[1] is False


@pytest.mark.parametrize(
    "ledger",
    [
        _ledger(derived="9" * 32),  # 系譜が前の版を指さない
        _ledger(kinds=("PARAMETERS", "STRATEGY_CODE")),  # 変更の種類が 2 つ
        _ledger().replace(
            b'"FINISHED", "experiment_id": "' + RECORD_2.encode(), b'"OTHER", "experiment_id": "'
        ),
        b"",
        _ledger().replace(b'{"algorithm": "sha256", "hex": "' + b"d" * 64 + b'"}', b"null"),
    ],
)
def test_ledger_problems_fail_item_2(world: _World, ledger: bytes) -> None:
    world.ledger = ledger
    assert _items(world)[2] is False


def test_a_report_that_cannot_be_rebuilt_fails_item_3(world: _World) -> None:
    world.codes = [0, 1]
    assert _items(world)[3] is False


def test_a_repro_mismatch_fails_item_4(world: _World) -> None:
    assert _items(world, _inputs(repro="MISMATCH"))[4] is False


def test_a_missing_independence_note_fails_item_5(world: _World) -> None:
    report = world.repo / "runs" / "experiments" / EXPERIMENT / "v2" / "report.md"
    report.write_text("# 判定\n", encoding="utf-8")
    assert _items(world)[5] is False


def test_a_command_outside_the_allowed_list_is_not_run(world: _World) -> None:
    with pytest.raises(CommandNotAllowed):
        world.gate(odyssey=("curl", "-s")).check(_inputs())
    assert world.commands == []


def test_the_note_is_the_report_text() -> None:
    from odyssey_fx.evaluation.adapters import search_report

    assert NOT_INDEPENDENT_NOTE == search_report._NOT_INDEPENDENT_NOTE


# --- 保存先の口（D37 §5.3.4 の「関門の項目 1・5」。実装 PR 5） ------------------------------


def _remote_gate(world: _World, tmp_path: Path) -> tuple[LocalGate, Any]:
    """同じ記録票とレポートを研究の保存先（偽物の S3）にだけ置いた AWS のカードの関門。"""
    import shutil

    from tests.fixtures.research_store import MemoryS3, memory_store, upload_tree
    from tools.ops.research_runner.store import LocalStore, VersionStores

    client = MemoryS3()
    upload_tree(client, world.repo)
    shutil.rmtree(world.repo / "runs")
    stores = VersionStores(
        local=LocalStore(world.repo),
        remote=memory_store(client),
        is_remote=lambda card_id: card_id == "h-20261120-dual-ema",
    )
    return world.gate(stores=stores), client


def test_items_1_and_5_read_the_same_from_the_research_store(world: _World, tmp_path: Path) -> None:
    local = dict(world.gate().check(_inputs()).items)
    world.commands.clear()
    gate, client = _remote_gate(world, tmp_path)
    assert dict(gate.check(_inputs()).items) == local
    assert local[1] and local[5]
    key = f"runs/experiments/{EXPERIMENT}/v2/report.md"
    client.objects[key] = (b"# report without the note\n", {})
    world.commands.clear()
    assert dict(gate.check(_inputs()).items)[5] is False


def test_an_unreachable_research_store_is_a_tool_failure_not_a_failed_item(
    world: _World, tmp_path: Path
) -> None:
    """届かないのは項目の不合格ではない（D37 §5.3.5）: ツールの失敗として上げる。"""
    from tools.ops.research_runner.store import StoreUnavailable

    gate, client = _remote_gate(world, tmp_path)
    client.fail("get_object", times=10)
    with pytest.raises(StoreUnavailable):
        gate.check(_inputs())
