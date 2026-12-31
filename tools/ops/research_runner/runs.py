"""探索の run の包み `tools/ops/run_experiment.py` との境目（D25-13 (a)。決定 185「呼ぶだけ」）。

- **包みとの約束**（D26 の PR-B。仮置き 35・36）: Voyager Research Engine は包みを変えずに呼ぶ。
  ただし起動の前に、包みが PR-B の後の形かを確かめ、前なら何も起動せずに全体の停止にする（D25 §8。
  理由の文に「包みが D26 の PR-B の前」）。main 4c947a8（PR #194 の merge）の実物で確認済み
  （本 PR の仮置き 1）:
  1. 方式の引数 `--variant-mode`（包みの `VARIANT_MODES` に `parallel`・`serial`。包みの既定は
     `parallel`、`experiment run`・`experiment reproduce` の既定は `serial` なので、
     Voyager Research Engine は毎回の方式を必ず渡す）。PR-B の後かはこの属性で見分ける（PR-B は
     main に入ったが、D25 §8 の「包みが PR-B の前なら何も起動しない」の守りとして残す）。
     snapshot の基点は `--snapshots` で審査・再現・最終検証と同じものを渡す。
  2. `caffeinate` を新しいプロセスグループの先頭として起動する（`launch.json` の `run_pid` が
     グループの番号）。PR-B の包みには印の属性が無いので 1 と同じ PR で入ることを前提にし、
     グループへ合図を送る前に毎回 `run_pid` がグループの先頭かを確かめる。
  3. 同じ版の実行中の印のロックが取れない拒否の専用の終了コード 10（`experiment run`・
     `experiment reproduce` の終了コード。D07 の終了コードの表の PR-B の改訂、D26 の仮置き 3）。
- **終わりの知り方**: 包みが書く `exit_code.txt`・`launch.json` の `run_pid`・
  `launcher_pid` の生死。
  `console.log` は読まない（判定が出るため。D14 §2.3.1）。
- **同じ版の再実行**（D25 §4.7）: 包みが書いたファイルを `runner_attempts/<試みの番号>/` に
  移してから包みを呼ぶ（包みは `launch.json` があると拒否する）。中身は読まない。
- **保存先の口**（D37 §5.3.4、実装 PR 5）: 包みのファイルの読みと退避は、版のディレクトリの保存先
  （`store.VersionDir`）を通す。手元のパスを渡したとき（Mac のカード）はいまと同じ動き。
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Final, overload

from tools.ops.research_runner.ports import WrapperContract
from tools.ops.research_runner.reflect import reflect_moves, resumable_moves
from tools.ops.research_runner.resources import PARALLEL, SERIAL
from tools.ops.research_runner.store import LocalStore, VersionDir

__all__ = [
    "EXIT_RUN_LOCKED",
    "MODE_ARGUMENT",
    "PARALLEL",
    "SERIAL",
    "RunFiles",
    "WRAPPER_FILES",
    "WrapperProcess",
    "move_attempt",
    "read_file",
    "probe_contract",
    "read_run",
]

MODE_ARGUMENT: Final = "--variant-mode"
# 方式の値 `PARALLEL`・`SERIAL`（包みの `VARIANT_MODES`。`experiment reproduce --variant-mode`
# も同じ値）は `resources` の定義を import する（D35 の PR 3-1）。
#: ロックが取れない拒否の専用の終了コード（D26 の仮置き 3。run の終了コードとして
#: `exit_code.txt` に書かれる。`experiment reproduce` も同じ値）。
EXIT_RUN_LOCKED: Final = 10
#: 包みが版のディレクトリに書くファイル（D25 §4.7 の 2）。
WRAPPER_FILES: Final = (
    "launch.json",
    "started_at_utc.txt",
    "exit_code.txt",
    "finished_at_utc.txt",
    "time.log",
    "console.log",
    "launcher.log",
    "viewer_exit_code.txt",
    "viewer.log",
)


def probe_contract(module: ModuleType | None = None) -> WrapperContract:
    """包みが PR-B の後の形か（属性だけを読む。包みを実行しない）。"""
    if module is None:
        module = importlib.import_module("tools.ops.run_experiment")
    problems: list[str] = []
    modes = getattr(module, "VARIANT_MODES", None)
    if not isinstance(modes, tuple) or not {PARALLEL, SERIAL} <= set(modes):
        problems.append(
            "包みが D26 の PR-B の前（方式の引数 --variant-mode と、run_pid を先頭とする"
            "プロセスグループの分離が無い）"
        )
    locked = None if problems else EXIT_RUN_LOCKED
    return WrapperContract(ready=not problems, problems=tuple(problems), locked_exit_code=locked)


@dataclass(frozen=True, slots=True)
class WrapperProcess:
    """包みを別のプロセスで呼ぶ実物（`Wrapper` の口）。"""

    python: str = sys.executable

    def contract(self) -> WrapperContract:
        return probe_contract()

    def launch(
        self,
        *,
        experiment: str,
        worktree: Path,
        repo: Path,
        snapshots: Path,
        mode: str,
        baseline_root: Path | None = None,
    ) -> int:
        # 基準の実験を探すルートディレクトリは渡されたときだけ足す（無ければ今までと同じ引数。
        # D45 第18節の仮置き 9）。
        extra = [] if baseline_root is None else ["--baseline-root", str(baseline_root)]
        completed = subprocess.run(  # noqa: S603 - 固定のモジュールと、このプログラムが決めた引数
            [
                self.python,
                "-m",
                "tools.ops.run_experiment",
                "--experiment",
                experiment,
                "--repo",
                str(repo),
                "--worktree",
                str(worktree),
                "--snapshots",
                str(snapshots),
                MODE_ARGUMENT,
                mode,
                *extra,
            ],
            cwd=worktree,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
        return completed.returncode


@dataclass(frozen=True, slots=True)
class RunFiles:
    """包みのファイルから読んだ run の様子（成績は読まない）。"""

    launched: bool
    exit_code: int | None
    run_pid: int | None
    launcher_pid: int | None


def _version_dir(where: Path | VersionDir) -> VersionDir:
    """パスは手元のディレクトリの実装として扱う（いまの呼び方。D37 仮置き 54）。"""
    return where if isinstance(where, VersionDir) else VersionDir(LocalStore(where), "")


def read_file(where: VersionDir, name: str) -> bytes | None:
    """物の中身（無ければ `None`）。手元のディレクトリはいまの読み方のまま（リンクを辿る・読めない
    ファイルは無いのと同じ。仮置き 54）。S3 などの保存先に届かないときは `StoreUnavailable` を
    そのまま上げる（「終了コードが無い」と取り違えない。D37 §5.3.5）。"""
    local = where.local_path()
    if local is None:
        return where.read(name)
    try:
        return (local / name).read_bytes() if (local / name).is_file() else None
    except OSError:
        return None


def _int_file(where: VersionDir, name: str) -> int | None:
    data = read_file(where, name)
    if data is None:
        return None
    try:
        return int(data.decode("utf-8").strip())
    except (UnicodeDecodeError, ValueError):
        return None


def read_run(where: Path | VersionDir) -> RunFiles:
    """包みのファイルを保存先の口で読む（D37 §5.3.4 の「終了の拾い方」。手元のパスも渡せる）。

    手元のパス（Mac のカード）はいまと同じ読み方。S3 などの保存先に届かなければ
    `StoreUnavailable`（ツールの失敗。Voyager Research Engine は次の 1 歩でやり直す）。
    """
    version_dir = _version_dir(where)
    local = version_dir.local_path()
    if local is not None:
        launched = (local / "launch.json").is_file()
    else:
        launched = version_dir.exists("launch.json")
    run_pid = launcher_pid = None
    raw = read_file(version_dir, "launch.json") if launched else None
    if raw is not None:
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            data = {}
        if isinstance(data, dict):
            run_pid = data.get("run_pid") if isinstance(data.get("run_pid"), int) else None
            launcher_pid = (
                data.get("launcher_pid") if isinstance(data.get("launcher_pid"), int) else None
            )
    return RunFiles(
        launched=launched,
        exit_code=_int_file(version_dir, "exit_code.txt"),
        run_pid=run_pid,
        launcher_pid=launcher_pid,
    )


@overload
def move_attempt(where: Path, attempt: int, plan_path: Path | None = None) -> Path: ...


@overload
def move_attempt(where: VersionDir, attempt: int, plan_path: Path | None = None) -> Path | None: ...


def move_attempt(
    where: Path | VersionDir, attempt: int, plan_path: Path | None = None
) -> Path | None:
    """包みが書いたファイルを `runner_attempts/<attempt>/` に移す（消さない。中身は読まない）。

    手元のディレクトリは名前の付け替え（いまと同じ）。S3 などの保存先は、反映の規則で「新しい名前に
    写してから古い名前を消す」（計画は `plan_path`。D37 §5.3.3・§5.3.4 の「走らせ直しの退避」）。
    移し先に既に物があれば `FileExistsError`。保存先の退避で移し先の検査を飛ばすのは、残った計画が
    今回の移しとして続けられる形（`reflect.resumable_moves`）のときだけ（続けられない計画が残って
    いても、移し先の既存の物を上書きしない。D37 §5.3.6 の C）。手元なら移し先のパス、それ以外は
    `None` を返す。
    """
    version_dir = _version_dir(where)
    local = version_dir.local_path()
    if local is not None:
        target = local / "runner_attempts" / str(attempt)
        target.mkdir(parents=True, exist_ok=False)
        for name in WRAPPER_FILES:
            source = local / name
            if source.exists():
                source.replace(target / name)
        return target
    if plan_path is None:
        raise ValueError("保存先の退避には反映の計画の保存先が要る")
    base = f"runner_attempts/{attempt}"
    moves = {name: f"{base}/{name}" for name in WRAPPER_FILES}
    resuming = resumable_moves(plan_path, version_dir.prefix, moves) is not None
    if not resuming and version_dir.list(base):
        raise FileExistsError(f"{version_dir.key(base)} に既に物がある")
    reflect_moves(version_dir, moves, plan_path)
    return None
