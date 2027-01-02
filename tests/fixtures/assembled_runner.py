"""組み立てた Voyager Research Engine（`cli.build_runner`）を通す流れのテストの補助（D40 §8.3）。

`cli.build_runner` の配線と、偽の `origin/main` の設定のファイルの読みをそのまま使い、git・GitHub・
起動・エージェント・関門などの口だけをテストの偽物（`Rig`）に替えて 1 歩を進める。
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from tests.fixtures.research_runner import FakeGit, Rig
from tools.ops.research_runner import cli
from tools.ops.research_runner.runner import Runner
from tools.ops.research_runner.workers import ClaudeWorkers

__all__ = ["assembled_from_main"]


def assembled_from_main(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> tuple[Runner, ClaudeWorkers]:
    """偽の `origin/main` の設定のファイル（計算の場所と試行台帳の宣言）を `cli.build_runner` に
    そのまま読ませて組み立てた Voyager Research Engine と、組み立てたエージェントの口を返す。"""
    monkeypatch.setattr(cli, "LocalGit", lambda repo, exec_worktree: FakeGit(rig.world))
    built = cli.build_runner(rig.world.repo, rig.world.exec_dir, rig.paths.snapshots)
    workers = built.ports.workers
    assert isinstance(workers, ClaudeWorkers)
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
    return Runner(built.paths, ports), workers
