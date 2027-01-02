"""組み立てた Voyager Research Engine（`cli.build_runner`）を通す流れのテストの補助（D40 §8.3）。

`cli.build_runner` の配線（研究の保存先の口・AWS の口・台帳の口と、エージェントの口・関門の口に
渡す保存先の口）をそのまま使い、git・GitHub・起動・エージェント・関門などの口だけを
テストの偽物（`Rig`）に替えて 1 歩を進める。偽物に替える前に、
組み立てがエージェントの口（`ClaudeWorkers`）と関門の口（`LocalGate`）に
Voyager Research Engine と同じ保存先の口を渡していることを確かめる
（PR #354 の配線の抜けの型を流れのテストで見つけるため）。AWS は呼ばない
（保存先の client・計算機の口・台帳の口は偽物を渡す）。

D40 の実装 PR 2 の `tests/unit/tools/test_research_runner_budget_scope.py` の `_assembled` と同じ
やり方を、ほかの流れのテストからも使えるようにしたもの。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from tests.fixtures.research_runner import FakeGit, Rig
from tools.ops.research_runner import cli
from tools.ops.research_runner.cloud import LedgerSource, Machines
from tools.ops.research_runner.compute import ComputeSettings
from tools.ops.research_runner.gate import LocalGate
from tools.ops.research_runner.runner import Runner
from tools.ops.research_runner.workers import ClaudeWorkers

__all__ = ["assembled_from_main", "assembled_steps"]


def _with_fakes(built: Runner, rig: Rig) -> Runner:
    """AWS と保存先の口（`stores`・`cloud`・`ledger`）のほかを、テストの偽物に替える。"""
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
    return Runner(built.paths, ports)


def assembled_from_main(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> tuple[Runner, ClaudeWorkers]:
    """偽の `origin/main` の設定のファイル（計算の場所と試行台帳の宣言）を `cli.build_runner` に
    そのまま読ませて組み立てた Voyager Research Engine と、組み立てたエージェントの口を返す。

    `assembled_steps` と違い、設定を読む所と、AWS と S3 の口を作る所を差し替えない。AWS を呼ばない
    ように、呼び手が先に boto3 を偽物にする。
    """
    monkeypatch.setattr(cli, "LocalGit", lambda repo, exec_worktree: FakeGit(rig.world))
    built = cli.build_runner(rig.world.repo, rig.world.exec_dir, rig.paths.snapshots)
    workers = built.ports.workers
    assert isinstance(workers, ClaudeWorkers)
    return _with_fakes(built, rig), workers


def assembled_steps(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
    settings: Callable[[], ComputeSettings],
    *,
    client: Any,
    machines: Machines,
    ledger: LedgerSource | None = None,
) -> Callable[..., tuple[str, ...]]:
    """1 歩ごとに `cli.build_runner` で Voyager Research Engine を組み立てて 1 歩進める関数を返す。

    `settings` は `origin/main` の設定の代わり（1 歩ごとに呼ぶ）。`client` は研究の保存先の S3 の
    client の偽物、`machines` は計算機の口の偽物、`ledger` は試行台帳の保存先の口の偽物。
    """
    monkeypatch.setattr(cli, "origin_settings", lambda view, exec_worktree: (settings(), ledger))
    monkeypatch.setattr(cli, "research_store_client", lambda *, profile: client)
    monkeypatch.setattr(cli, "Ec2Machines", SimpleNamespace(for_profile=lambda profile: machines))

    def step(minutes: float = 5) -> tuple[str, ...]:
        rig.clock.advance(minutes=minutes)
        built = cli.build_runner(rig.world.repo, rig.world.exec_dir, rig.paths.snapshots)
        stores = built.ports.stores
        if settings().research_bucket is None:
            # 研究の保存先の設定が無い（D71 §3.1）: AWS を呼ぶ部品を組み立てない。
            assert stores is None and built.ports.cloud is None
        else:
            assert stores is not None and built.ports.cloud is not None
            assert built.ports.cloud.machines is machines
        workers, gate = built.ports.workers, built.ports.gate
        assert isinstance(workers, ClaudeWorkers) and workers.stores is stores
        assert isinstance(gate, LocalGate) and gate.stores is stores
        return _with_fakes(built, rig).step().notes

    return step
