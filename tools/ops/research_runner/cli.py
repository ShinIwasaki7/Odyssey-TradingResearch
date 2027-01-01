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
from tools.ops.research_runner.cloud import Ec2Machines, LedgerSource, S3LedgerSource
from tools.ops.research_runner.commands import ALLOWED_PROGRAMS
from tools.ops.research_runner.compute import (
    COMPUTE_PATH,
    PLACE_AWS,
    ComputeSettings,
    PlaceStore,
    compute_from_view,
    load_compute,
)
from tools.ops.research_runner.figure_store import FigureStore, reset_figure
from tools.ops.research_runner.final_copy import S3Downloader, final_reader
from tools.ops.research_runner.gate import LocalGate
from tools.ops.research_runner.pending import default_pending_file
from tools.ops.research_runner.runner import CloudPorts, Paths, Ports, Runner
from tools.ops.research_runner.runs import WrapperProcess
from tools.ops.research_runner.state import FAILURE_KINDS, StateStore
from tools.ops.research_runner.step_failure import StepFailures
from tools.ops.research_runner.store import (
    LocalStore,
    S3Store,
    VersionStores,
    research_store_client,
)
from tools.ops.research_runner.streaks import reset_streaks
from tools.ops.research_runner.texts import merge_hold_text, place_label
from tools.ops.research_runner.workers import ClaudeWorkers

__all__ = [
    "RUNNER_TOOLS",
    "SYSTEM_PATH",
    "build_runner",
    "cloud_ports",
    "origin_settings",
    "launchd_path",
    "main",
    "plist_text",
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


def cloud_ports(
    settings: ComputeSettings, paths: Paths
) -> tuple[VersionStores | None, CloudPorts | None]:
    """研究の保存先と AWS の口（`configs/runner/compute.yaml` に研究の保存先の名前があるときだけ。
    D37 §5.3.1・§5.7、実装 PR 5 の仮置き 1）。無ければ両方 `None`（いまの動き: 手元の `runs/`
    だけ）。口を作るだけで AWS は呼ばない。"""
    aws = settings.aws
    if aws is None or aws.research_bucket is None:
        return None, None
    places = PlaceStore(paths.cloud_dir)
    profile = aws.profile
    bucket = aws.research_bucket
    remote = S3Store(
        bucket=bucket,
        client_factory=lambda: research_store_client(profile=profile),
    )
    stores = VersionStores(
        local=LocalStore(paths.repo),
        remote=remote,
        is_remote=lambda card_id: places.place_of(card_id) == PLACE_AWS,
        workcopy_root=aws.workcopy_root,
        # 正本を S3 に切り替えた Mac のカード（D40 §4.2、実装 PR 4）も研究の保存先から読む。
        results_remote=places.results_on_s3,
    )
    return stores, CloudPorts(
        settings=aws,
        machines=Ec2Machines.for_profile(profile),
        # 最終検証の作業用の写し（D37 §5.3.4、実装 PR 8）: run の詳細は Voyager Research Engine
        # 専用の利用者の名乗りで、封印のデータは最終検証の読み手の役割の一時の名乗りで取ってくる
        # （どちらも作るだけでは AWS を呼ばない）。
        research_reader=S3Downloader(
            bucket=bucket, client_factory=lambda: research_store_client(profile=profile)
        ),
        final_reader=lambda name: final_reader(bucket, profile, name),
    )


def ledger_source(root: Path) -> LedgerSource | None:
    """試行台帳の保存先の宣言（`root` の下の宣言のファイル）が S3 なら、その正本を読む口
    （D37 §5.4.3）。手元のファイルなら `None`。"""
    from odyssey_fx.app.config.trial_ledger_store import (
        TrialLedgerStoreKind,
        load_trial_ledger_store,
    )

    declaration = load_trial_ledger_store(root)
    if declaration.kind is not TrialLedgerStoreKind.S3 or declaration.s3 is None:
        return None
    return S3LedgerSource.for_declaration(declaration.s3.bucket, declaration.s3.profile)


def origin_settings(
    view: Callable[[], RepoView], exec_worktree: Path
) -> tuple[ComputeSettings, LedgerSource | None]:
    """実行の場所の設定と台帳の保存先の宣言を `origin/main` の時点から読む（取り出しと同じ参照。
    設定の PR の merge だけで切り替わる。D37 §5.7・§5.4.5、Codex 7 巡目の指摘）。`origin/main` を
    読めなければ実行用の worktree のファイルから読む。"""
    from odyssey_fx.app.config.trial_ledger_store import TRIAL_LEDGER_STORE_PATH

    try:
        origin = view()
        settings = compute_from_view(origin)
        declaration = origin.read(TRIAL_LEDGER_STORE_PATH.as_posix())
    except ToolFailure:
        return load_compute(exec_worktree / COMPUTE_PATH), ledger_source(exec_worktree)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        if declaration is not None:
            target = root / TRIAL_LEDGER_STORE_PATH
            target.parent.mkdir(parents=True)
            target.write_bytes(declaration)
        return settings, ledger_source(root)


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

    # 実行の場所の設定と台帳の保存先の宣言は `origin/main` から読む（D37 §5.7・§5.4）。
    settings, ledger = origin_settings(view, exec_worktree)
    stores, cloud = cloud_ports(settings, paths)

    ports = Ports(
        clock=clock,
        git=git,
        github=GhGitHub(repo),
        procs=procs,
        system=LocalSystem(),
        wrapper=WrapperProcess(),
        evaluation=LocalEvaluation(snapshots),
        # エージェント入力用ディレクトリと分析役の出力も、AWS のカードは保存先の口で読み書きする
        # （D37 §5.3.4）。
        workers=ClaudeWorkers(repo=repo, view=view, procs=procs, clock=clock, stores=stores),
        gate=LocalGate(
            repo=repo,
            exec_worktree=exec_worktree,
            view=view,
            is_ancestor=git.is_ancestor_checked,
            stores=stores,
        ),
        stores=stores,
        cloud=cloud,
        ledger=ledger,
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
    aws_launch = sorted({item.reason for item in state.aws_launch_reasons()})
    if aws_launch:
        # 範囲「AWS の起動」の理由は全体の停止に数えないので、「全体」の行の中に分けて書く
        # （D40 §3.5・仮置き 6）。
        line += (
            f"／AWS の起動だけ止まっている（未解除の理由: {', '.join(aws_launch)}。"
            "Mac のカード・エージェント・発想役は続く）"
        )
    stage_launch = sorted({item.reason for item in state.stage_launch_reasons()})
    if stage_launch:
        # 範囲「段の起動」も全体の停止に数えない（D45 §22）。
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
