"""実行の包み: 探索の実験を 1 本実行し、終わったら研究の画面を必ず作り直す。

設計は計画書 D14 §2.3.1（2026-10-28 の人間の決定。D14 §0.5 の 7 回目、仮置き 17〜22）。実行の
指示ごとに一時のスクリプトを書くと手順が抜ける（版 2 では画面の作り直しが抜けた）ので、手順を
この 1 本に固定する。

順に行うこと（書くファイルは ``<repo>/runs/experiments/<名前>/v<版>/`` の下）:

1. 実験設定（書式 v2）の ``id`` と ``version`` から版のディレクトリを決める。``launch.json`` が
   既にあれば拒否する（終了コード 2、何も書かない。仮置き 19）。
2. ``started_at_utc.txt`` と ``launch.json``（実行前の事実。仮置き 22）を書く。
3. 自分自身を端末から切り離した別のプロセス（新しいセッション）として起動し直し、起動した側は
   すぐに終わる。子のプロセスの標準出力と標準エラーは ``launcher.log``。``--foreground`` を
   付けると切り離さない。
4. ``caffeinate -i /usr/bin/time -l -o time.log uv run --frozen odyssey-fx experiment run …
   --variant-mode <方式>`` を実行する。標準出力と標準エラーは ``console.log`` に保存し、読まない
   （判定が画面に出るため）。``caffeinate`` は新しいプロセスグループの先頭として起動し（``run_pid``
   がそのグループの番号になる）、包み自身はそのグループに入らない（Voyager Research Engine が
   グループ全体に一時停止・終了の合図を送っても、包みが 5〜7 を行えるように。D26 §3.8 の 2、
   D14 §2.3.1）。
5. ``exit_code.txt`` と ``finished_at_utc.txt``（開始と同じ ISO 8601 の形。仮置き 20）を書く。
6. （消した。D41 §5 の 2。人間の指示 2026-12-13「今の実際のトレードの図はやめてください」）
   もとは run の直後にトレードの図を作る段（D30 実装 PR 7）。包みは図を作らない。版の
   ディレクトリに既にある ``charts/`` は消さない。番号は D14 §2.3.1 と Voyager Research Engine の
   説明との照合のために詰めない。
7. run の終了コードによらず研究の画面を作り直してブラウザで開き、結果を
   ``viewer_exit_code.txt`` と ``viewer.log`` に残す（仮置き 21）。画面のツールが失敗しても run の
   扱いは変えない。

図の段の関数（``refresh_charts`` と ``build_charts_command``）と図のツール
（``tools.viewer.trade_charts``）は、AWS の計算機の側の図の段と一緒に D41 の実装 PR 5 で消した
（D41 §5 の 3・4、D41-5 (a)）。戻すときは git の履歴から戻す。

しないこと: 成績・``console.log``・レポート・画面の HTML を読むこと、台帳のコミットと push（人間が
行う。D14-11 (a)）、snapshot の事前確認、再現の実行（仮置き 18）、止まった run の再実行。

使い方（worktree の中で。D14 §2.3 の 3）::

    uv run python -m tools.ops.run_experiment \\
        --experiment configs/experiments/<名前>.yaml --repo <リポジトリ>

実行方法は ``--variant-mode``。どちらも標準の組 → 必要なら候補の組の順で、``parallel``（既定）は
1 つの組の計算を 2 つの子プロセスに分け、``serial`` は 1 つのプロセスで順番に実行する（D68 §3.2、
D26 §3.8 の 1）。要求した方式を ``launch.json`` の ``variant_mode`` に書く（D26 仮置き 6。
空きメモリが足りないなどで順番へ切り替えたかは ``console.log`` にだけ出る）。

``--baseline-root <dir>`` を渡すと、``experiment run`` の引数の最後に同じ ``--baseline-root <dir>``
を足す（基準との比べで基準の実験を探すルートディレクトリ。Voyager Research Engine が AWS で実行した
基準の使い捨ての写しを渡す。D45 第18節の仮置き 9）。渡さなければコマンドは今までと同じ。

標準ライブラリと PyYAML、実験の名前の検査（`odyssey_fx.evaluation.domain.experiment`）だけを使う。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.domain.experiment import require_experiment_name

#: 起動の拒否・設定の誤りの終了コード。
EXIT_REFUSED = 2
#: コマンドを起動できなかったときに書く終了コード（シェルの「見つからない」と同じ）。
EXIT_NOT_STARTED = 127
#: 実行方法（`experiment run --variant-mode` の値。D26-2 (a)）。包みの既定は並列（D26 §3.8
#: の 1）。
VARIANT_MODES = ("parallel", "serial")
DEFAULT_VARIANT_MODE = "parallel"
#: 時間の上限で止められたときに書く終了コード（GNU `timeout` と同じ値）。包みは使わない。AWS の
#: 計算機の係（`tools.cloud.compute_agent.agent`）が同じ値を使う。
EXIT_TIMED_OUT = 124


class LaunchError(Exception):
    """起動を拒否する理由（何も書かずに終わる）。"""


@dataclass(frozen=True)
class Plan:
    """1 回の実行の保存先とコマンドの材料。"""

    experiment: str
    experiment_id: str
    experiment_version: int
    repo: Path
    worktree: Path
    snapshots: Path
    version_dir: Path
    variant_mode: str = DEFAULT_VARIANT_MODE
    #: 基準との比べで基準の実験を探すルートディレクトリ（D45 第18節の仮置き 9。`None` なら
    #: 付けない）。
    baseline_root: Path | None = None

    @property
    def launch_path(self) -> Path:
        return self.version_dir / "launch.json"


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def plan_from_args(args: argparse.Namespace) -> Plan:
    """実験設定を読み、版のディレクトリを決める（ファイルは書かない）。"""
    worktree = args.worktree.resolve()
    repo = args.repo.resolve()
    experiment_path = worktree / args.experiment
    try:
        data = yaml.safe_load(experiment_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise LaunchError(f"実験設定を読めない: {experiment_path}: {exc}") from exc
    if not isinstance(data, Mapping):
        raise LaunchError(f"実験設定が対応表でない: {experiment_path}")
    experiment_id = data.get("id")
    version = data.get("version")
    if not isinstance(experiment_id, str) or not experiment_id:
        raise LaunchError(f"実験設定に id が無い: {experiment_path}")
    # 版のディレクトリ名になるので、本体と同じ字種の規則（D07 §19.1）を書き込みの前に当てる。
    # `../` や絶対パスの id で runs/experiments/ の外に書くのを防ぐ（PR #103 の Codex の指摘）。
    try:
        require_experiment_name(experiment_id)
    except KernelValueError as exc:
        raise LaunchError(f"実験設定の id がディレクトリ名として使えない: {exc}") from exc
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise LaunchError(f"実験設定の version が 1 以上の整数でない: {experiment_path}")
    snapshots = (args.snapshots or repo / "data" / "snapshots").resolve()
    version_dir = repo / "runs" / "experiments" / experiment_id / f"v{version}"
    return Plan(
        experiment=str(args.experiment),
        experiment_id=experiment_id,
        experiment_version=version,
        repo=repo,
        worktree=worktree,
        snapshots=snapshots,
        version_dir=version_dir,
        variant_mode=args.variant_mode,
        baseline_root=None if args.baseline_root is None else args.baseline_root.resolve(),
    )


def build_run_command(plan: Plan) -> list[str]:
    """run のコマンド（版 1・版 2 と同じ形に、組の実行方法の引数を足したもの。D26 §7）。

    基準の実験を探すルートディレクトリがあるときだけ、最後に `--baseline-root` を足す（D45 第18節の
    仮置き 9）。
    """
    command = [
        "caffeinate",
        "-i",
        "/usr/bin/time",
        "-l",
        "-o",
        str(plan.version_dir / "time.log"),
        "uv",
        "run",
        "--frozen",
        "odyssey-fx",
        "experiment",
        "run",
        "--experiment",
        plan.experiment,
        "--snapshots",
        str(plan.snapshots),
        "--out",
        str(plan.repo),
        "--repo-root",
        str(plan.worktree),
        "--variant-mode",
        plan.variant_mode,
    ]
    if plan.baseline_root is not None:
        command += ["--baseline-root", str(plan.baseline_root)]
    return command


def build_viewer_command(plan: Plan) -> list[str]:
    """研究の画面を作り直して開くコマンド（D14 §2.3 の 5）。カード・規則の図の台本・研究の実行
    基盤の状態はメインの worktree から読む（`--main-root`。D43 §5.3・§5.4.2、実装 PR 2）。"""
    return [
        sys.executable,
        "-m",
        "tools.viewer.research_viewer",
        "--runs-root",
        str(plan.repo),
        "--repo-root",
        str(plan.worktree),
        "--main-root",
        str(plan.repo),
        "--open",
    ]


def _git(directory: Path, *args: str) -> str | None:
    try:
        completed = subprocess.run(
            ["git", "-C", str(directory), *args],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    return completed.stdout.strip() if completed.returncode == 0 else None


def _sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _line_count(path: Path) -> int | None:
    try:
        return len(path.read_bytes().splitlines())
    except OSError:
        return None


def launch_facts(plan: Plan, started_at: str, *, mode: str) -> dict[str, Any]:
    """`launch.json` の中身（機械的に取れる事実だけ。仮置き 22）。"""
    ledger = plan.worktree / "research" / "trial_ledger.jsonl"
    return {
        "experiment": plan.experiment,
        "experiment_version": plan.experiment_version,
        "started_at_utc": started_at,
        "mode": mode,
        # 要求した組の実行方法（D26 仮置き 6。実際に並列で実行されたかは run の中で決まり、ここには
        # 書かない）。
        "variant_mode": plan.variant_mode,
        "launcher_pid": None,
        "run_pid": None,
        "host": "local Mac",
        "cwd": str(plan.worktree),
        "command": build_run_command(plan),
        "viewer_command": build_viewer_command(plan),
        "console_log": str(plan.version_dir / "console.log"),
        "time_log": str(plan.version_dir / "time.log"),
        "exit_code_file": str(plan.version_dir / "exit_code.txt"),
        "finished_at_file": str(plan.version_dir / "finished_at_utc.txt"),
        "worktree": str(plan.worktree),
        "worktree_branch": _git(plan.worktree, "rev-parse", "--abbrev-ref", "HEAD"),
        "worktree_commit": _git(plan.worktree, "rev-parse", "HEAD"),
        "main_checkout_commit": _git(plan.repo, "rev-parse", "HEAD"),
        "uv_lock_sha256": _sha256(plan.worktree / "uv.lock"),
        "ledger": str(ledger),
        "ledger_lines_before": _line_count(ledger),
        "ledger_sha256_before": _sha256(ledger),
        "note": "stdout/stderr are saved only; not read by the launcher (D14 §2.3.1).",
    }


def _write_json(path: Path, data: Mapping[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _update_launch(plan: Plan, **fields: Any) -> None:
    data = json.loads(plan.launch_path.read_text(encoding="utf-8"))
    data.update(fields)
    _write_json(plan.launch_path, data)


def prepare(plan: Plan, *, mode: str) -> None:
    """手順 1・2: 二重起動を拒否し、開始時刻と `launch.json` を書く。

    `launch.json` を排他的に作って起動を予約してから、ほかのファイルを書く。存在の確認と書き込み
    の間に別の起動が入り込むと、両方が受け付けられて記録が上書きされるため（PR #103 の 1 巡目）。
    """
    plan.version_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.close(os.open(plan.launch_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644))
    except FileExistsError as exc:
        raise LaunchError(
            f"この版は既に起動されている（{plan.launch_path} がある）。再実行は人間の決定を待つ"
        ) from exc
    started_at = _now()
    (plan.version_dir / "started_at_utc.txt").write_text(started_at + "\n", encoding="utf-8")
    _write_json(plan.launch_path, launch_facts(plan, started_at, mode=mode))


def execute(plan: Plan) -> int:
    """手順 4・5・7: run を実行し、終了を記録し、研究の画面を作り直す。

    手順 6（トレードの図）は D41 で消した（図を作らない）。run の終了コードを返す（画面の段の
    結果はこの値を変えない）。
    """
    _update_launch(plan, launcher_pid=os.getpid())
    with (plan.version_dir / "console.log").open("wb") as console:
        try:
            # `caffeinate` を新しいプロセスグループの先頭にする（`run_pid` = グループの番号）。
            # `experiment run` とその子はこのグループに入り、包みは入らない（D26 §3.8 の 2）。
            process = subprocess.Popen(
                build_run_command(plan),
                cwd=plan.worktree,
                stdin=subprocess.DEVNULL,
                stdout=console,
                stderr=subprocess.STDOUT,
                process_group=0,
            )
        except OSError as exc:
            console.write(f"run を起動できない: {exc}\n".encode())
            code = EXIT_NOT_STARTED
        else:
            _update_launch(plan, run_pid=process.pid)
            code = process.wait()
    (plan.version_dir / "exit_code.txt").write_text(f"{code}\n", encoding="utf-8")
    (plan.version_dir / "finished_at_utc.txt").write_text(_now() + "\n", encoding="utf-8")
    refresh_viewer(plan)
    return code


def refresh_viewer(plan: Plan) -> int:
    """手順 7: 研究の画面を作り直す。失敗しても例外にしない（run の扱いを変えない）。"""
    try:
        completed = subprocess.run(
            build_viewer_command(plan),
            cwd=plan.worktree,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        code, stdout, stderr = EXIT_NOT_STARTED, "", f"画面のツールを起動できない: {exc}\n"
    else:
        code, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
    (plan.version_dir / "viewer.log").write_text(
        f"[stdout]\n{stdout}[stderr]\n{stderr}", encoding="utf-8"
    )
    (plan.version_dir / "viewer_exit_code.txt").write_text(f"{code}\n", encoding="utf-8")
    return code


def child_command(plan: Plan) -> list[str]:
    """子のプロセスのコマンド。子は worktree で動くので、保存先はすべて絶対パスで渡す。"""
    command = [
        sys.executable,
        "-m",
        "tools.ops.run_experiment",
        "--experiment",
        plan.experiment,
        "--repo",
        str(plan.repo),
        "--worktree",
        str(plan.worktree),
        "--snapshots",
        str(plan.snapshots),
        "--variant-mode",
        plan.variant_mode,
    ]
    if plan.baseline_root is not None:
        command += ["--baseline-root", str(plan.baseline_root)]
    return [*command, "--child"]


def spawn_child(plan: Plan) -> int:
    """手順 3: 端末から切り離した子のプロセスで手順 4・5・7 を行う。子の PID を返す。"""
    with (plan.version_dir / "launcher.log").open("ab") as log:
        process = subprocess.Popen(
            child_command(plan),
            cwd=plan.worktree,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    return process.pid


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument(
        "--experiment", required=True, help="worktree からの実験設定のパス（書式 v2）"
    )
    parser.add_argument(
        "--repo",
        type=Path,
        required=True,
        help="メインの checkout のルートディレクトリ（--out の保存先）",
    )
    parser.add_argument(
        "--worktree", type=Path, default=Path("."), help="実行する worktree（既定: いまの場所）"
    )
    parser.add_argument(
        "--snapshots", type=Path, help="snapshot の保存先（既定: <repo>/data/snapshots）"
    )
    parser.add_argument(
        "--variant-mode",
        choices=VARIANT_MODES,
        default=DEFAULT_VARIANT_MODE,
        help="実行方法。標準の組 → 必要なら候補の組の順。parallel（既定）は 1 つの組の計算を 2 つの"
        "子プロセスに分け、serial は 1 つのプロセスで順番に実行する（D68 §3.2）",
    )
    parser.add_argument(
        "--baseline-root",
        type=Path,
        default=None,
        help="基準との比べで基準の実験を探すルートディレクトリ（experiment run に渡す。"
        "D45 第18節）",
    )
    parser.add_argument("--foreground", action="store_true", help="端末から切り離さずに実行する")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        plan = plan_from_args(args)
        if args.child:
            if not plan.launch_path.exists():
                raise LaunchError(f"{plan.launch_path} が無い（--child は包みが付ける）")
            return execute(plan)
        prepare(plan, mode="foreground" if args.foreground else "detached")
    except LaunchError as exc:
        print(f"起動しない: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    if args.foreground:
        return execute(plan)
    try:
        pid = spawn_child(plan)
    except OSError as exc:
        # 何も実行していないので、この起動が書いたファイルを消して再起動できるようにする
        # （PR #103 の仮置き 5 の人間の決定。D14 仮置き 27）。
        for name in ("launch.json", "started_at_utc.txt", "launcher.log"):
            (plan.version_dir / name).unlink(missing_ok=True)
        print(f"起動しない: 切り離した実行を起動できない: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    # 成績は出さない（保存先と PID だけ）。
    print(f"実行を切り離して起動した: {plan.version_dir}（包みの PID {pid}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
