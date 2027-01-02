"""Voyager Research Engine のコマンド（D25 §2.4・§7）。

使い方（人間のメインの worktree のルートディレクトリで。launchd の利用者のエージェントが 5 分ごとに
呼ぶ。登録は人間）::

    uv run python -m tools.ops.research_runner step --repo <メインの worktree>
    uv run python -m tools.ops.research_runner status --repo <メインの worktree>
    uv run python -m tools.ops.research_runner launchd-plist --repo <メインの worktree>
    uv run python -m tools.ops.research_runner reset-streaks --repo <メインの worktree> --kind ci
    uv run python -m tools.ops.research_runner figures-reset <カード> --repo <メインの worktree>

- `step`: 「1 歩進める」。別の「1 歩」が実行中なら何もせずに終わる。想定していない失敗で落ちた
  とき（すぐ）と、想定した失敗（ツールの失敗）で終わることが 1 時間続いたときは、答えの要らない
  知らせの issue を書く（`step_failure`。D25 §2.4 の 2026-12-26 の注記）。
- `status`: 全体とカードの状態（段・版・実行の場所・未解除の理由の識別子）と、失敗の種類ごとの
  連続の数・落ちたと数えた発想役のカードの PR の番号を表示する（成績の数値は持たない）。
- `launchd-plist`: launchd の利用者のエージェントの定義の例を標準出力に書く（登録はしない。
  登録は人間が `launchctl bootstrap` で行う）。launchd の既定の検索の道筋（PATH）には `uv`・`gh`・
  `claude` が無いので、定義は `EnvironmentVariables` の `PATH` を持つ。値は、システムの場所
  `/usr/bin:/bin:/usr/sbin:/sbin` を先に置き、その後に、定義を出す時点で Voyager Research Engine が
  呼ぶツール（`uv` と許可の一覧の `git`・`gh`・`claude`）が見つかるディレクトリを重複なしで
  並べたもの（人間の決定 2026-12-01）。ツールのどれかが絶対の場所で見つからなければ、定義を出さずに
  （標準出力に何も書かずに）、標準エラーにその名前を 1 行書いて終了コード 2 で終わる。

- `reset-streaks`: 人間（または人間の go を受けた司令塔）だけが呼ぶ。失敗の連続の数を 0 に戻す
  （`--kind <種類>` を 1 つ以上か `--all`。D32 の決定 9、`streaks.py`）。1 歩のロックが取れなければ
  何もせずに終わる。Voyager Research Engine の 1 歩はこのコマンドを呼ばない。
- `figures-reset`: 人間か司令塔が呼ぶ。1 枚のカードの規則の図の台本と図の作成の記録
  （`runs/runner/figures/<カード>.figure.yaml`・`.status.json`）を消し、次の空きで図の書き手に
  作り直させる（D41 仮置き 28）。図の書き手がそのカードを作成中なら何もしない。1 歩のロックが
  取れなければ何もせずに終わる。Voyager Research Engine の 1 歩はこのコマンドを呼ばない。

終了コード: 0 = 進めた・実行中だった・表示した・戻した・消した（消すものが無かったときも）、
1 = `reset-streaks`・`figures-reset` が 1 歩の実行中に呼ばれて何もしなかった・
`figures-reset` のカードが作成中だった、2 = 入力・ツールの誤り。
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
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
from tools.ops.research_runner.baseline_state import BaselineStore
from tools.ops.research_runner.commands import ALLOWED_PROGRAMS
from tools.ops.research_runner.compute import PlaceStore
from tools.ops.research_runner.figure_store import FigureStore, reset_figure
from tools.ops.research_runner.gate import LocalGate
from tools.ops.research_runner.pending import default_pending_file
from tools.ops.research_runner.runner import Paths, Ports, Runner
from tools.ops.research_runner.runs import WrapperProcess
from tools.ops.research_runner.state import FAILURE_KINDS, StateStore
from tools.ops.research_runner.step_failure import StepFailures
from tools.ops.research_runner.streaks import reset_streaks
from tools.ops.research_runner.texts import merge_hold_text, place_label
from tools.ops.research_runner.workers import ClaudeWorkers

__all__ = [
    "RUNNER_TOOLS",
    "SYSTEM_PATH",
    "build_runner",
    "launchd_path",
    "main",
    "plist_text",
    "require_local_ledger",
]

EXEC_WORKTREE = Path(".claude/worktrees/runner-exec")
LABEL = "local.odyssey.research-runner"
#: 定義の `ProgramArguments` が `/usr/bin/env` 越しに呼ぶプログラム（`uv run ... step`）。
UV: Final = "uv"
#: 定義の `PATH` に入れるツール: 定義が呼ぶ `uv` と、Voyager Research Engine が起動してよい
#: プログラムの一覧（`commands.ALLOWED_PROGRAMS`。D25 §4.6 の `git`・`gh`・`claude`）。
RUNNER_TOOLS: Final = (UV, *sorted(ALLOWED_PROGRAMS))
#: ツールのディレクトリより先に置く道筋（macOS の標準のコマンドの保存先。利用者の書き込める
#: 場所の同名のファイルが `git` などより先に当たらないように。人間の決定 2026-12-01）。
SYSTEM_PATH: Final = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")


def require_local_ledger(view: Callable[[], RepoView], exec_worktree: Path) -> None:
    """試行台帳の保存先の宣言が手元であることを確かめる（`origin/main` の時点。読めなければ
    実行用の worktree のファイル）。手元でなければ `ToolFailure` で、1 歩を始めない。

    評価のコマンドは宣言のとおりに台帳へ書くので、宣言が S3 のまま進むと、書いた行を手元に写す
    コードがもう無く、行が失われたように見える（D71 §7.13）。
    """
    from odyssey_fx.app.config.trial_ledger_store import (
        TRIAL_LEDGER_STORE_PATH,
        TrialLedgerStoreKind,
        load_trial_ledger_store,
    )

    try:
        declared = view().read(TRIAL_LEDGER_STORE_PATH.as_posix())
    except ToolFailure:
        kind = load_trial_ledger_store(exec_worktree).kind
    else:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            if declared is not None:
                target = root / TRIAL_LEDGER_STORE_PATH
                target.parent.mkdir(parents=True)
                target.write_bytes(declared)
            kind = load_trial_ledger_store(root).kind
    if kind is not TrialLedgerStoreKind.LOCAL:
        raise ToolFailure(
            f"試行台帳の宣言（{TRIAL_LEDGER_STORE_PATH.as_posix()}）が手元でない。AWS を使う部分は"
            "消したので、store: local に戻すまで進めない"
        )


def build_runner(repo: Path, exec_worktree: Path, snapshots: Path) -> Runner:
    paths = Paths(
        repo=repo,
        exec_worktree=exec_worktree,
        snapshots=snapshots,
        pending_file=default_pending_file(),
    )
    git = LocalGit(repo, exec_worktree)
    clock = SystemClock()
    procs = LocalProcesses()

    def view() -> RepoView:
        # エージェント入力用ディレクトリと関門は `origin/main` の時点の版管理のファイルを読む
        # （worktree の汚れを写さない）。
        return git.snapshot(git.origin_main())

    require_local_ledger(view, exec_worktree)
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
            repo=repo,
            exec_worktree=exec_worktree,
            view=view,
            is_ancestor=git.is_ancestor_checked,
        ),
    )
    return Runner(paths, ports)


def launchd_path(
    which: Callable[[str], str | None] = shutil.which,
) -> tuple[str, tuple[str, ...]]:
    """定義の `PATH` の値と、見つからなかったツールの名前を返す。

    `SYSTEM_PATH` を先に置き、その後に `RUNNER_TOOLS` の各ツールを `which` で探して見つかった
    ディレクトリを順に重複なしで並べる（ディレクトリは symlink を解かずにそのまま使う）。
    `which` が絶対パスでない結果を返したとき（PATH に `.` や空の要素があるとき）は、見つからない
    のと同じに扱う（相対の場所は launchd の作業ディレクトリで意味が変わるので定義に入れない）。
    """
    directories: list[str] = []
    missing: list[str] = []
    for tool in RUNNER_TOOLS:
        found = which(tool)
        if found is None or not Path(found).is_absolute():
            missing.append(tool)
            continue
        directories.append(str(Path(found).parent))
    unique = dict.fromkeys([*SYSTEM_PATH, *directories])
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
        print("Voyager Research Engine の状態はまだ無い")
        return 0
    reasons = ", ".join(sorted({item.reason for item in state.stop_reasons()})) or "なし"
    line = f"全体: {state.phase.value}（未解除の理由: {reasons}）"
    stage_launch = sorted({item.reason for item in state.stage_launch_reasons()})
    if stage_launch:
        # 範囲「段の起動」の理由は全体の停止に数えないので、「全体」の行の中に分けて書く
        # （D45 §22）。
        line += (
            f"／段の比較の段の起動だけ止まっている（未解除の理由: {', '.join(stage_launch)}。"
            "カードは進む）"
        )
    hold = state.merge_hold()
    if hold is not None:
        # main の全部のテストの落ち・結果待ちで merge を控えている（D33 の決定 23）。
        waits = state.exec_pr is not None
        line += f"／merge: {merge_hold_text(hold, launch_waits_record=waits)}"
    print(line)
    streaks = "、".join(f"{kind} {state.failure_streaks.get(kind, 0)}" for kind in FAILURE_KINDS)
    failed = ", ".join(f"#{number}" for number in state.ci_failed_cards_prs) or "なし"
    print(f"失敗の連続の数: {streaks}（落ちたと数えた発想役のカードの PR: {failed}）")
    places = PlaceStore(store.root / "cloud")  # `Paths.cloud_dir` と同じ場所
    for card in store.cards(state):
        open_reasons = ", ".join(sorted(card.reason_ids())) or "なし"
        # カードの実行の場所（D40 §3.5、仮置き 6。記録の無い古いカードは Mac。読めない記録は
        # 「不明」で、表示を止めない）。
        try:
            place = place_label(places.place_of(card.card_id))
        except ToolFailure:
            place = place_label(None)
        print(
            f"- {card.card_id}: {card.phase} 版 {card.version} 場所 {place}"
            f"（未解除の理由: {open_reasons}）"
        )
    _status_baselines(store, places)
    return 0


#: 比較の基準の状態の平易な言葉（D45 §5.2 の表 2-B。実装 A-2）。
_BASELINE_PHASE_WORDS: Final = {
    "B1": "作っている",
    "B2": "ある",
    "B3": "作れなかった（次にこの通貨のカードを取り出すときに 1 回だけ作り直す）",
    "B4": "2 回続けて作れなかった（問いの issue で答えを待つ。カードは止めない）",
}


def _status_baselines(store: StateStore, places: PlaceStore) -> None:
    """比較の基準の行（基準が 1 つも無ければ何も書かない）。成績の数値は書かない。"""
    records = BaselineStore(store.root / "baselines").all()
    if not records:
        return
    print("比較の基準（通貨ごとの単純なブレイクアウトのバックテスト。判定に使わない）:")
    for record in records:
        try:
            place = place_label(places.place_of(record.experiment_id))
        except ToolFailure:
            place = place_label(None)
        words = _BASELINE_PHASE_WORDS.get(record.phase, record.phase)
        if record.phase == "B4" and record.declined:
            words = "作らずに置く（人間の答え）"
        line = f"- {record.symbol}: {words}（{record.experiment_id}、場所 {place}"
        line += f"、試み {record.attempts} 回）"
        if record.issue is not None:
            line += f" 問い #{record.issue}"
        print(line)


def _reset_streaks(repo: Path, kinds: Sequence[str] | None) -> int:
    paths = Paths(
        repo=repo, exec_worktree=repo / EXEC_WORKTREE, snapshots=repo / "data" / "snapshots"
    )
    outcome = reset_streaks(paths, kinds, now=SystemClock().now, alive=LocalProcesses().alive)
    if outcome.busy:
        print(
            "別の「1 歩」が実行中なので何もしなかった（少し待ってからもう一度呼ぶ）",
            file=sys.stderr,
        )
        return 1
    if not outcome.ran:
        print("Voyager Research Engine の状態はまだ無い（何もしなかった）")
        return 0
    before = "、".join(f"{kind} {count}" for kind, count in outcome.previous.items()) or "なし"
    print(f"失敗の連続の数を 0 に戻した（前の値: {before}）")
    if outcome.cleared_prs:
        cleared = ", ".join(f"#{number}" for number in outcome.cleared_prs)
        print(f"落ちたと数えた発想役のカードの PR の並びを空にした: {cleared}")
    return 0


def _figures_reset(repo: Path, card_id: str) -> int:
    paths = Paths(
        repo=repo, exec_worktree=repo / EXEC_WORKTREE, snapshots=repo / "data" / "snapshots"
    )
    try:
        outcome = reset_figure(
            FigureStore(paths.figures_dir),
            card_id,
            lock_path=paths.lock_path,
            events_path=paths.events_path,
            now=SystemClock().now,
            alive=LocalProcesses().alive,
        )
    except ToolFailure as exc:
        print(f"入力の誤り: {exc}", file=sys.stderr)
        return 2
    if outcome.busy:
        print(
            "別の「1 歩」が実行中なので何もしなかった（少し待ってからもう一度呼ぶ）",
            file=sys.stderr,
        )
        return 1
    if outcome.running:
        print(f"{card_id} の図は作成中なので消さなかった（作成が終わった後にもう一度呼ぶ）")
        return 1
    if not outcome.removed:
        print(f"{card_id} の台本も図の作成の記録も無い（消すものが無い）")
        return 0
    removed = ", ".join(outcome.removed)
    print(f"{card_id} の台本と図の作成の記録を消した（次の空きで作り直す）: {removed}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.ops.research_runner")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("step", "status", "launchd-plist", "reset-streaks", "figures-reset"):
        command = sub.add_parser(name)
        command.add_argument(
            "--repo",
            type=Path,
            default=Path("."),
            help="人間のメインの worktree のルートディレクトリ",
        )
        if name == "figures-reset":
            command.add_argument("card", help="台本と記録を消すカードの識別子（1 枚）")
        if name == "step":
            command.add_argument("--exec-worktree", type=Path, default=None)
            command.add_argument("--snapshots", type=Path, default=None)
        if name == "reset-streaks":
            which = command.add_mutually_exclusive_group(required=True)
            which.add_argument(
                "--kind",
                action="append",
                choices=FAILURE_KINDS,
                help="0 に戻す失敗の種類（何度でも指定できる）",
            )
            which.add_argument("--all", action="store_true", help="すべての種類を 0 に戻す")
    args = parser.parse_args(argv)
    repo = args.repo.resolve()
    if args.command == "status":
        return _status(repo)
    if args.command == "reset-streaks":
        return _reset_streaks(repo, None if args.all else args.kind)
    if args.command == "figures-reset":
        return _figures_reset(repo, args.card)
    if args.command == "launchd-plist":
        path, missing = launchd_path(shutil.which)
        if missing:
            print(
                f"ツールが絶対の場所で見つからないので定義を出さない: {', '.join(missing)}",
                file=sys.stderr,
            )
            return 2
        sys.stdout.write(plist_text(repo, path=path))
        return 0
    exec_worktree = (args.exec_worktree or repo / EXEC_WORKTREE).resolve()
    snapshots = (args.snapshots or repo / "data" / "snapshots").resolve()
    failures = StepFailures(
        path=Paths(repo=repo, exec_worktree=exec_worktree, snapshots=snapshots).step_failing_path,
        github=GhGitHub(repo),
        now=SystemClock().now,
    )
    try:
        outcome = build_runner(repo, exec_worktree, snapshots).step()
    except ToolFailure as exc:
        print(f"ツールの失敗: {exc}", file=sys.stderr)
        failures.expected(exc)
        return 2
    except Exception as exc:
        # 想定していない失敗: 答えの要らない知らせを書き、今までどおり失敗として終わる
        # （決定 D46-U2）。
        failures.unexpected(exc)
        raise
    if outcome.ran:
        failures.progressed()
    for note in outcome.notes:
        print(note)
    return 0
