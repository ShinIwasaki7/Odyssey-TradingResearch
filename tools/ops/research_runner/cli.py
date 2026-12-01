"""実行器のコマンド（D25 §2.4・§7）。

使い方（人間の主の作業木の根で。launchd の利用者のエージェントが 5 分ごとに呼ぶ。登録は人間）::

    uv run python -m tools.ops.research_runner step --repo <主の作業木>
    uv run python -m tools.ops.research_runner status --repo <主の作業木>
    uv run python -m tools.ops.research_runner launchd-plist --repo <主の作業木>

- `step`: 「1 歩進める」。別の「1 歩」が走っていれば何もせずに終わる。
- `status`: 全体とカードの状態（段・版・未解除の理由の識別子）を表示する（成績の数値は持たない）。
- `launchd-plist`: launchd の利用者のエージェントの定義の例を標準出力に書く（登録はしない。
  登録は人間が `launchctl bootstrap` で行う）。launchd の既定の検索の道筋（PATH）には `uv`・`gh`・
  `claude` が無いので、定義は `EnvironmentVariables` の `PATH` を持つ。値は、定義を出す時点で
  実行器が呼ぶ道具（`uv` と許可の一覧の `git`・`gh`・`claude`）が見つかるディレクトリを重複なしで
  並べ、その後に `/usr/bin:/bin:/usr/sbin:/sbin` を付けたもの。見つからない道具があれば、定義は
  出しつつ、標準エラーにその名前を 1 行書く。

終了コード: 0 = 進めた・走っていた・表示した、2 = 入力・道具の誤り。
"""

from __future__ import annotations

import argparse
import shutil
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final
from xml.sax.saxutils import escape

from tools.ops.hypothesis_cards.repo import RepoView, ToolFailure
from tools.ops.research_runner.adapters import (
    GhGitHub,
    LocalEvaluation,
    LocalGit,
    LocalProcesses,
    LocalSystem,
    SystemClock,
)
from tools.ops.research_runner.commands import ALLOWED_PROGRAMS
from tools.ops.research_runner.gate import LocalGate
from tools.ops.research_runner.runner import Paths, Ports, Runner
from tools.ops.research_runner.runs import WrapperProcess
from tools.ops.research_runner.state import StateStore
from tools.ops.research_runner.workers import ClaudeWorkers

__all__ = ["RUNNER_TOOLS", "SYSTEM_PATH", "build_runner", "launchd_path", "main", "plist_text"]

EXEC_WORKTREE = Path(".claude/worktrees/runner-exec")
LABEL = "local.odyssey.research-runner"
#: 定義の `ProgramArguments` が `/usr/bin/env` 越しに呼ぶプログラム（`uv run ... step`）。
UV: Final = "uv"
#: 定義の `PATH` に入れる道具: 定義が呼ぶ `uv` と、実行器が起動してよいプログラムの一覧
#: （`commands.ALLOWED_PROGRAMS`。D25 §4.6 の `git`・`gh`・`claude`）。
RUNNER_TOOLS: Final = (UV, *sorted(ALLOWED_PROGRAMS))
#: 道具のディレクトリの後に付ける道筋（macOS の標準のコマンドの置き場）。
SYSTEM_PATH: Final = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")


def build_runner(repo: Path, exec_worktree: Path, snapshots: Path) -> Runner:
    paths = Paths(repo=repo, exec_worktree=exec_worktree, snapshots=snapshots)
    git = LocalGit(repo, exec_worktree)
    clock = SystemClock()
    procs = LocalProcesses()

    def view() -> RepoView:
        # 束と関門は `origin/main` の時点の版管理のファイルを読む（作業木の汚れを写さない）。
        return git.snapshot(git.origin_main())

    ports = Ports(
        clock=clock,
        git=git,
        github=GhGitHub(repo),
        procs=procs,
        system=LocalSystem(),
        wrapper=WrapperProcess(),
        evaluation=LocalEvaluation(snapshots),
        workers=ClaudeWorkers(repo=repo, view=view, procs=procs, clock=clock),
        gate=LocalGate(
            repo=repo, exec_worktree=exec_worktree, view=view, is_ancestor=git.is_ancestor
        ),
    )
    return Runner(paths, ports)


def launchd_path(
    which: Callable[[str], str | None] = shutil.which,
) -> tuple[str, tuple[str, ...]]:
    """定義の `PATH` の値と、見つからなかった道具の名前を返す。

    `RUNNER_TOOLS` の各道具を `which` で探し、見つかったディレクトリを順に重複なしで並べ、
    その後に `SYSTEM_PATH` を付ける（ディレクトリは symlink を解かずにそのまま使う）。
    """
    directories: list[str] = []
    missing: list[str] = []
    for tool in RUNNER_TOOLS:
        found = which(tool)
        if found is None:
            missing.append(tool)
            continue
        directories.append(str(Path(found).parent))
    unique = dict.fromkeys([*directories, *SYSTEM_PATH])
    return ":".join(unique), tuple(missing)


def plist_text(repo: Path, *, path: str, interval: int = 300) -> str:
    """5 分ごとに `step` を呼ぶ利用者のエージェントの定義の例（D25-14 (a)）。

    `path` は定義の `EnvironmentVariables` の `PATH`（`launchd_path` の値）。
    """
    log = repo / "runs" / "runner" / "log"
    arguments = "".join(
        f"\n    <string>{escape(part)}</string>"
        for part in (
            "/usr/bin/env",
            UV,
            "run",
            "--frozen",
            "python",
            "-m",
            "tools.ops.research_runner",
            "step",
            "--repo",
            str(repo),
        )
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array>{arguments}
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>{escape(path)}</string>
  </dict>
  <key>WorkingDirectory</key>
  <string>{escape(str(repo))}</string>
  <key>StartInterval</key>
  <integer>{interval}</integer>
  <key>StandardOutPath</key>
  <string>{escape(str(log / "launchd.out.log"))}</string>
  <key>StandardErrorPath</key>
  <string>{escape(str(log / "launchd.err.log"))}</string>
</dict>
</plist>
"""


def _status(repo: Path) -> int:
    store = StateStore(repo / "runs" / "runner" / "state")
    state = store.load_global()
    if state is None:
        print("実行器の状態はまだ無い")
        return 0
    reasons = ", ".join(sorted(state.reason_ids())) or "なし"
    print(f"全体: {state.phase.value}（未解除の理由: {reasons}）")
    for card in store.cards(state):
        open_reasons = ", ".join(sorted(card.reason_ids())) or "なし"
        print(f"- {card.card_id}: {card.phase} 版 {card.version}（未解除の理由: {open_reasons}）")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.ops.research_runner")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("step", "status", "launchd-plist"):
        command = sub.add_parser(name)
        command.add_argument("--repo", type=Path, default=Path("."), help="人間の主の作業木の根")
        if name == "step":
            command.add_argument("--exec-worktree", type=Path, default=None)
            command.add_argument("--snapshots", type=Path, default=None)
    args = parser.parse_args(argv)
    repo = args.repo.resolve()
    if args.command == "status":
        return _status(repo)
    if args.command == "launchd-plist":
        path, missing = launchd_path(shutil.which)
        if missing:
            print(
                f"道具が見つからない（定義の PATH に入らない）: {', '.join(missing)}",
                file=sys.stderr,
            )
        sys.stdout.write(plist_text(repo, path=path))
        return 0
    exec_worktree = (args.exec_worktree or repo / EXEC_WORKTREE).resolve()
    snapshots = (args.snapshots or repo / "data" / "snapshots").resolve()
    try:
        outcome = build_runner(repo, exec_worktree, snapshots).step()
    except ToolFailure as exc:
        print(f"道具の失敗: {exc}", file=sys.stderr)
        return 2
    for note in outcome.notes:
        print(note)
    return 0
