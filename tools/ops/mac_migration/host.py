"""マシンへの問い合わせの口（外のコマンドと機種の情報）。テストは偽物に差し替える。"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

__all__ = [
    "LAUNCHD_LABELS",
    "Git",
    "GitFailure",
    "Host",
    "LocalHost",
    "Reply",
    "launchd_problems",
]

#: launchd の定義の名前（Voyager Research Engine と研究画面）。正本は `research_runner/cli.py` と
#: `tools/viewer/progress_page.py` の `LABEL`（テストで照らす）。
LAUNCHD_LABELS: Final = ("local.odyssey.research-runner", "local.odyssey.research-progress")
#: `launchctl print` が「その名前の登録は無い」を返すときの文。
_NOT_REGISTERED: Final = b"Could not find service"
_TIMEOUT_SECONDS: Final = 120


@dataclass(frozen=True, slots=True)
class Reply:
    """コマンドの終了コードと出力。"""

    code: int
    out: bytes = b""
    err: bytes = b""


class Host(Protocol):
    """このマシン。"""

    @property
    def home(self) -> Path: ...

    @property
    def uid(self) -> int: ...

    @property
    def machine(self) -> str: ...

    @property
    def python_version(self) -> str: ...

    def which(self, program: str) -> str | None: ...

    def free_bytes(self, path: Path) -> int: ...

    def run(
        self, args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
    ) -> Reply: ...


@dataclass(frozen=True, slots=True)
class LocalHost:
    """実物のマシン。"""

    @property
    def home(self) -> Path:
        return Path.home()

    @property
    def uid(self) -> int:
        return os.getuid()

    @property
    def machine(self) -> str:
        return platform.machine()

    @property
    def python_version(self) -> str:
        return platform.python_version()

    def which(self, program: str) -> str | None:
        return shutil.which(program)

    def free_bytes(self, path: Path) -> int:
        return shutil.disk_usage(path).free

    def run(
        self, args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
    ) -> Reply:
        """実行できない・時間切れは、終了コード 127・124 で返す（呼び手は「合格」と読まない）。"""
        try:
            done = subprocess.run(  # noqa: S603 - 呼び手が渡すのは固定のコマンド
                list(args),
                cwd=cwd,
                env={**os.environ, **(env or {})},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return Reply(124)
        except OSError:
            return Reply(127)
        return Reply(done.returncode, done.stdout, done.stderr)


class GitFailure(Exception):
    """git の問い合わせの失敗（確かめられない）。"""


@dataclass(frozen=True, slots=True)
class Git:
    """1 つの worktree への、読むだけの git の問い合わせ。"""

    host: Host
    root: Path

    def read(self, *args: str) -> bytes:
        # `git status` は索引を書き直しうるので、ロックを取らせない（読むだけにする）。
        reply = self.host.run(["git", "-C", str(self.root), *args], env={"GIT_OPTIONAL_LOCKS": "0"})
        if reply.code != 0:
            raise GitFailure(f"git {args[0]} が終了コード {reply.code}（{self.root}）")
        return reply.out

    def names(self, *args: str) -> list[str]:
        """`-z` の一覧を名前の並びにする。"""
        return [os.fsdecode(item) for item in self.read(*args).split(b"\0") if item]

    def tracked_on_main(self, *paths: str) -> frozenset[str]:
        """`origin/main` にあるファイルの名前（clone すればそろう物）。"""
        return frozenset(
            self.names("ls-tree", "-r", "-z", "--name-only", "origin/main", "--", *paths)
        )

    def main_file(self, name: str) -> bytes:
        return self.read("show", f"origin/main:{name}")


def launchd_problems(host: Host) -> list[str]:
    """launchd に登録がある・定義のファイルが残っている（次のログインで登録される）・確かめられない
    ときの文。空なら、どちらの名前も登録されていない。"""
    problems: list[str] = []
    for label in LAUNCHD_LABELS:
        reply = host.run(["launchctl", "print", f"gui/{host.uid}/{label}"])
        if reply.code == 0:
            problems.append(f"{label} が登録されている")
        elif _NOT_REGISTERED not in reply.out + reply.err:
            problems.append(f"{label} の登録を確かめられない（終了コード {reply.code}）")
        plist = host.home / "Library" / "LaunchAgents" / f"{label}.plist"
        if os.path.lexists(plist):
            problems.append(f"定義のファイルが残っている（次のログインで登録される）: {plist}")
    return problems
