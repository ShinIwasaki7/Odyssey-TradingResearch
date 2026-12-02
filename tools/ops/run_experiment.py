"""実行の包み: 探索の実験を 1 本走らせ、終わったら研究の画面を必ず作り直す。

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
   --variant-mode <方式>`` を走らせる。標準出力と標準エラーは ``console.log`` に保存し、読まない
   （判定が画面に出るため）。``caffeinate`` は新しいプロセスグループの先頭として起動し（``run_pid``
   がそのグループの番号になる）、包み自身はそのグループに入らない（実行器がグループ全体に一時
   停止・終了の合図を送っても、包みが 5〜7 を行えるように。D26 §3.8 の 2、D14 §2.3.1）。
5. ``exit_code.txt`` と ``finished_at_utc.txt``（開始と同じ ISO 8601 の形。仮置き 20）を書く。
6. run の終了コードが 0 なら、その版のトレードの図を作る（D30 §5.5、D30-7 (a)。D30 実装 PR 7）。
   図の道具（``tools.viewer.trade_charts``）を別のプロセスで呼び、書くのは版のディレクトリの
   ``charts/`` の下だけ（``index.html`` と縮小の図 ``win.svg``・``loss.svg``（D30 実装 PR 9）、
   段の記録 ``charts_exit_code.txt``・``charts.log``）。
   図の段の失敗・時間切れは記録に残すだけで、run の終了コードと ``exit_code.txt`` を変えない。
   run の終了コードが 0 でなければ図の段を呼ばない（``charts/`` も作らない）。
7. run の終了コードによらず研究の画面を作り直してブラウザで開き、結果を
   ``viewer_exit_code.txt`` と ``viewer.log`` に残す（仮置き 21）。画面の道具が失敗しても run の
   扱いは変えない。

図の段は 5 の後に走るので、実行器（``tools/ops/research_runner``）は ``exit_code.txt`` を見て
次の段へ進み、図の段の終わりを待たない。実行器が run の詳細を消す（D32）のは、そのカードが関門を
通り審査が「進めない」になった後だけで、図の段はそれより前に終わる（図の段には時間の上限
``CHARTS_TIMEOUT_SECONDS`` がある）。

しないこと: 成績・``console.log``・レポート・画面の HTML を読むこと、台帳のコミットと push（人間が
行う。D14-11 (a)）、snapshot の事前確認、再現の実行（仮置き 18）、止まった run の再実行。

使い方（worktree の中で。D14 §2.3 の 3）::

    uv run python -m tools.ops.run_experiment \\
        --experiment configs/experiments/<名前>.yaml --repo <リポジトリ>

組（標準・候補）の走らせ方は ``--variant-mode``（``parallel`` が既定、``serial`` は今の順番。
D26-2 (a)・§3.8 の 1）。要求した方式を ``launch.json`` の ``variant_mode`` に書く（D26 仮置き 6。
空きメモリの確かめで順番へ切り替えたかは ``console.log`` にだけ出る）。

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
#: 組の走らせ方（`experiment run --variant-mode` の値。D26-2 (a)）。包みの既定は並列（D26 §3.8
#: の 1）。
VARIANT_MODES = ("parallel", "serial")
DEFAULT_VARIANT_MODE = "parallel"
#: 図の段（手順 6）の置き場（版のディレクトリの下。D30 §5.5）と、そこに書くファイルの名前。
CHARTS_DIR = "charts"
CHARTS_PAGE = "index.html"
#: 書きかけの名前の印。図の道具は、ページを書きかけの名前で渡されると縮小の図も書きかけの
#: 名前で書く（`tools.viewer.trade_charts` の `thumbnail_path`）。
PARTIAL_SUFFIX = ".tmp"
#: 図の道具の書きかけ。終了コード 0 で書き終えたときだけ `index.html` に置き換える（途中で
#: 止まった書きかけが、前に作った図を壊さないように）。
CHARTS_PARTIAL = CHARTS_PAGE + PARTIAL_SUFFIX
#: 縮小の図（D30-11 (a)、D30 の仮置き 41。研究の画面が画像として載せる）。図のページと同じく
#: 書きかけ（`win.svg.tmp`）から置き換える。
CHARTS_THUMBNAILS = ("win.svg", "loss.svg")
CHARTS_EXIT_CODE = "charts_exit_code.txt"
CHARTS_LOG = "charts.log"
#: 図の段の時間の上限（秒）。止まった図の道具が研究の画面の作り直し（手順 7）を待たせ続けない
#: ように。図は run 1 つ・場面 2 つだけを読む。
CHARTS_TIMEOUT_SECONDS = 30 * 60
#: 図の段が時間の上限で止められたときに書く終了コード（GNU `timeout` と同じ値）。
EXIT_TIMED_OUT = 124


class LaunchError(Exception):
    """起動を拒否する理由（何も書かずに終わる）。"""


@dataclass(frozen=True)
class Plan:
    """1 回の実行の置き場とコマンドの材料。"""

    experiment: str
    experiment_id: str
    experiment_version: int
    repo: Path
    worktree: Path
    snapshots: Path
    version_dir: Path
    variant_mode: str = DEFAULT_VARIANT_MODE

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
    )


def build_run_command(plan: Plan) -> list[str]:
    """run のコマンド（版 1・版 2 と同じ形に、組の走らせ方の引数を足したもの。D26 §7）。"""
    return [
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


def build_viewer_command(plan: Plan) -> list[str]:
    """研究の画面を作り直して開くコマンド（D14 §2.3 の 5）。"""
    return [
        sys.executable,
        "-m",
        "tools.viewer.research_viewer",
        "--runs-root",
        str(plan.repo),
        "--repo-root",
        str(plan.worktree),
        "--open",
    ]


def build_charts_command(plan: Plan, out: Path) -> list[str]:
    """その版のトレードの図を作るコマンド（D30 §5.5。道具の使い方は `trade_charts` の説明）。

    置き場はすべて絶対パスで渡す。run と同じ snapshot の基点（`--snapshots`）を読み、カードは
    研究の画面と同じく worktree の `research/hypotheses/` から引く。出力は `out`（書きかけ）。
    """
    return [
        sys.executable,
        "-m",
        "tools.viewer.trade_charts",
        "--runs-root",
        str(plan.repo),
        "--experiment",
        plan.experiment_id,
        "--version",
        str(plan.experiment_version),
        "--snapshots",
        str(plan.snapshots),
        "--repo-root",
        str(plan.worktree),
        "--out",
        str(out),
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
        # 要求した組の走らせ方（D26 仮置き 6。実際に並列で走ったかは run の中で決まり、ここには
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
    """手順 4〜7: run を走らせ、終了を記録し、図を作り、研究の画面を作り直す。

    run の終了コードを返す（図の段と画面の段の結果はこの値を変えない）。
    """
    _update_launch(plan, launcher_pid=os.getpid())
    with (plan.version_dir / "console.log").open("wb") as console:
        try:
            # `caffeinate` を新しいプロセスグループの先頭にする（`run_pid` = グループの番号）。
            # `experiment run` とその組の子はこのグループに入り、包みは入らない（D26 §3.8 の 2）。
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
    refresh_charts(plan, code)
    refresh_viewer(plan)
    return code


def _text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value


def _run_charts_tool(plan: Plan, out: Path) -> tuple[int, str, str]:
    """図の道具を別のプロセスで走らせる（終了コード・標準出力・標準エラー）。例外にしない。"""
    try:
        completed = subprocess.run(
            build_charts_command(plan, out),
            cwd=plan.worktree,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=CHARTS_TIMEOUT_SECONDS,
        )
    except OSError as exc:
        return EXIT_NOT_STARTED, "", f"図の道具を起動できない: {exc}\n"
    except subprocess.TimeoutExpired as exc:
        return (
            EXIT_TIMED_OUT,
            _text(exc.stdout),
            _text(exc.stderr)
            + f"図の道具が {CHARTS_TIMEOUT_SECONDS} 秒で終わらないので止めた（図は置かない）\n",
        )
    return completed.returncode, completed.stdout, completed.stderr


def refresh_charts(plan: Plan, run_code: int) -> int | None:
    """手順 6: その版のトレードの図を作る（D30 §5.5、D30-7 (a)）。例外にしない（run の扱いを
    変えない）。

    書くのは `<版のディレクトリ>/charts/` の下だけ。図の道具の書きかけ（`index.html.tmp` と、
    縮小の図の `win.svg.tmp`・`loss.svg.tmp`）は、終了コード 0 でページを書き終えたときだけ
    置き換え、それ以外では消す（前に作った図を壊さない）。置き換えるときは縮小の図を先にし、
    書きかけの無い場面の縮小の図は消す（新しい図にその場面が無い。古い場面を研究の画面に
    残さない）。道具が 0 で終わってページを書かなかった（run のフォルダが無い）ときは、前の
    図も縮小の図もそのまま。終了コードと標準出力・標準エラー（道具は置き場と場面の件数・誤りの
    種類だけを出す）を `charts_exit_code.txt`・`charts.log` に残す。

    run の終了コードが 0 でなければ呼ばない（`None` を返す。`charts/` も作らない）: 途中で
    止まった run・同じ版の別の実行が走っている拒否（終了コード 10）の版から図を作らないため。
    """
    if run_code != 0:
        print(f"run の終了コードが {run_code} なので、トレードの図を作らない", flush=True)
        return None
    directory = plan.version_dir / CHARTS_DIR
    partial = directory / CHARTS_PARTIAL
    partials = [directory / (name + PARTIAL_SUFFIX) for name in CHARTS_THUMBNAILS] + [partial]
    try:
        directory.mkdir(exist_ok=True)
        for path in partials:
            path.unlink(missing_ok=True)
        code, stdout, stderr = _run_charts_tool(plan, partial)
        placed = ""
        if code == 0 and partial.is_file():
            steps: list[str] = []
            for name in CHARTS_THUMBNAILS:
                thumb = directory / (name + PARTIAL_SUFFIX)
                if thumb.is_file():
                    thumb.replace(directory / name)
                    steps.append(f"{name}{PARTIAL_SUFFIX} を {name} に置いた")
                elif (directory / name).exists():
                    (directory / name).unlink()
                    steps.append(f"{name} を消した（新しい図にその場面が無い）")
            partial.replace(directory / CHARTS_PAGE)
            steps.append(f"{CHARTS_PARTIAL} を {CHARTS_PAGE} に置いた")
            placed = "[wrapper]\n" + "".join(f"{step}\n" for step in steps)
        for path in partials:
            path.unlink(missing_ok=True)
        (directory / CHARTS_LOG).write_text(
            f"[stdout]\n{stdout}[stderr]\n{stderr}{placed}", encoding="utf-8"
        )
        (directory / CHARTS_EXIT_CODE).write_text(f"{code}\n", encoding="utf-8")
    except OSError as exc:
        # 記録も書けない（ディスクの不足など）: 包みの出力（launcher.log）にだけ残して先へ進む。
        # 置き換えの途中で止まっても、書きかけは残さない（次の段の書きかけと混ざらないように）。
        for path in partials:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        print(f"トレードの図の段を記録できない: {type(exc).__name__}", flush=True)
        return EXIT_NOT_STARTED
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
        code, stdout, stderr = EXIT_NOT_STARTED, "", f"画面の道具を起動できない: {exc}\n"
    else:
        code, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
    (plan.version_dir / "viewer.log").write_text(
        f"[stdout]\n{stdout}[stderr]\n{stderr}", encoding="utf-8"
    )
    (plan.version_dir / "viewer_exit_code.txt").write_text(f"{code}\n", encoding="utf-8")
    return code


def child_command(plan: Plan) -> list[str]:
    """子のプロセスのコマンド。子は worktree で動くので、置き場はすべて絶対パスで渡す。"""
    return [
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
        "--child",
    ]


def spawn_child(plan: Plan) -> int:
    """手順 3: 端末から切り離した子のプロセスで手順 4〜7 を行う。子の PID を返す。"""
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
        "--repo", type=Path, required=True, help="メインの checkout の根（--out の置き場）"
    )
    parser.add_argument(
        "--worktree", type=Path, default=Path("."), help="実行する worktree（既定: いまの場所）"
    )
    parser.add_argument(
        "--snapshots", type=Path, help="snapshot の置き場（既定: <repo>/data/snapshots）"
    )
    parser.add_argument(
        "--variant-mode",
        choices=VARIANT_MODES,
        default=DEFAULT_VARIANT_MODE,
        help="組（標準・候補）の走らせ方（既定: parallel。serial は今の順番。D26-2 (a)）",
    )
    parser.add_argument("--foreground", action="store_true", help="端末から切り離さずに走らせる")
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
        # 何も走っていないので、この起動が書いたファイルを消して再起動できるようにする
        # （PR #103 の仮置き 5 の人間の決定。D14 仮置き 27）。
        for name in ("launch.json", "started_at_utc.txt", "launcher.log"):
            (plan.version_dir / name).unlink(missing_ok=True)
        print(f"起動しない: 切り離した実行を起動できない: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    # 成績は出さない（置き場と PID だけ）。
    print(f"実行を切り離して起動した: {plan.version_dir}（包みの PID {pid}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
