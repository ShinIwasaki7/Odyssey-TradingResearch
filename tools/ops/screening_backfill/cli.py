"""後から当てるツールの入口（決定 D46-N12）。

終了コード: 0 = 最後まで進んだ（当てられないカードがあっても 0）、1 = 途中で
止めた（Voyager Research Engine の状態を読めない・別の起動が動いている・書けない・台帳を読めない・
試行台帳の行を正本に書ける状態でない）、
2 = 使い方の誤り、130 = 人が止めた。
"""

from __future__ import annotations

import argparse
import fcntl
import os
import signal
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import FrameType
from typing import Final

from tools.ops.research_runner.adapters import LocalSystem, SystemClock
from tools.ops.research_runner.state import format_time
from tools.ops.screening_backfill.cards import BACKFILL_DIR
from tools.ops.screening_backfill.execute import (
    COMMAND,
    LedgerNotReady,
    Machine,
    RunnerUnreadable,
    run_all,
)
from tools.ops.screening_backfill.table import LineError, build_table, parse_lines

__all__ = ["main"]

REPO: Final = Path(__file__).resolve().parents[3]


class _Busy(Exception):
    """同じツールがもう動いている。"""


def _say(text: str) -> None:
    print(text, flush=True)


def _fail(text: str, code: int) -> int:
    print(text, file=sys.stderr, flush=True)
    return code


def _machine(repo: Path) -> Machine:
    system, clock = LocalSystem(), SystemClock()
    return Machine(
        command=COMMAND,
        free_memory=system.free_memory_bytes,
        free_disk=lambda: system.free_disk_bytes(repo),
        now=lambda: format_time(clock.now()),
        say=_say,
    )


@contextmanager
def _alone(repo: Path) -> Iterator[None]:
    """同じツールを 2 つ動かさない（プロセスが終われば外れる錠）。"""
    directory = repo / BACKFILL_DIR
    directory.mkdir(parents=True, exist_ok=True)
    handle = os.open(directory / ".lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise _Busy from exc
        yield
    finally:
        os.close(handle)


def _interrupt(_signal: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def _run(repo: Path, snapshots: Path, machine: Machine, retry_failed: bool) -> int:
    previous = signal.signal(signal.SIGTERM, _interrupt)
    try:
        with _alone(repo):
            tally = run_all(repo, snapshots, machine, retry_failed=retry_failed)
    except _Busy:
        return _fail("止めた: 同じツールがもう動いている", 1)
    except RunnerUnreadable as exc:
        return _fail(f"止めた: {exc}（主の作業場所から動かす。済んだ分は残っている）", 1)
    except LedgerNotReady as exc:
        return _fail(f"止めた: {exc}。済んだ分は残っている", 1)
    except OSError as exc:
        return _fail(f"止めた: 読み書きできない（{exc.strerror}）。済んだ分は残っている", 1)
    except KeyboardInterrupt:
        return _fail("人が止めた。済んだ分は残っている。同じ命令で続きから実行する", 130)
    finally:
        signal.signal(signal.SIGTERM, previous)
    _say(
        f"終わり: 済んだ {tally.done} 枚、2 回失敗 {tally.failed} 枚、飛ばした {tally.skipped} 枚、"
        f"当てられない {tally.unfit} 枚"
    )
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m tools.ops.screening_backfill")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="終わったカードに事前スクリーニングを 1 枚ずつ当てる")
    run.add_argument("--retry-failed", action="store_true", help="2 回失敗したカードも実行し直す")
    table = commands.add_parser("table", help="候補の線で分けた枚数の表を作る")
    table.add_argument("--lines", required=True, help="候補の線（順位の境。例: 0.25,0.5）")
    for item in (run, table):
        item.add_argument(
            "--snapshots", type=Path, default=None, help="価格データのルートディレクトリ"
        )
        item.add_argument(
            "--repo-root", type=Path, default=REPO, help="主の作業場所のルートディレクトリ"
        )
    return parser


def main(argv: Sequence[str] | None = None, *, machine: Machine | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    repo: Path = args.repo_root.resolve()
    snapshots = (args.snapshots or repo / "data" / "snapshots").resolve()
    if args.command == "run":
        return _run(repo, snapshots, machine or _machine(repo), args.retry_failed)
    try:
        lines = parse_lines(args.lines)
    except LineError as exc:
        return _fail(str(exc), 2)
    try:
        text = build_table(repo, snapshots, lines)
    except OSError as exc:
        return _fail(f"止めた: 試行台帳か結果を読めない（{exc.strerror}）", 1)
    print(text, end="")
    return 0
