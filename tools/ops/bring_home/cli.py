"""持ち帰りのツールの入口（`python -m tools.ops.bring_home <サブコマンド>`。D71 §3.3）。

ふだんのフォルダ（Voyager Research Engine の状態がある所）で、この順に使う。

1. `commands --profile <名前>`: 始める前の検査をし、人間が実行する AWS の命令を出す。
2. `listing`: 保存した一覧の数と大きさと、ディスクの空きを出す。
3. `verify`: 下ろした物を、一覧と、手元の SHA-256 の記録で照合する。
4. `restore`: 照合し、戻す物を決めて数を出す（下見）。`--go` を付けると `data/` と `runs/` に置き、
   入力データがそろっていることを確かめてから、場所の記録に持ち帰ったことを書く。途中で止まったら、
   同じ命令をもう一度実行する。
5. `check`: 持ち帰っていないカードが残っていないかを調べる（計算の場所の PR の前に使う）。

終了コード: 0 = 合格（下見を含む）、1 = 合わない・足りない・始められない、2 = 引数の誤り。

**AWS を呼ばない。何も消さない。上書きしない。** 名前・大きさ・数だけを出し、成績の値は出さない。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, TextIO

from tools.cloud.migration.classify import SEALED_PREFIX
from tools.ops.bring_home.checks import (
    Engine,
    data_problems,
    engine_problems,
    load_engine,
    lost_versions,
    remaining_problems,
    stale_jobs,
)
from tools.ops.bring_home.place import place_all
from tools.ops.bring_home.plan import Plan, build_plan, released_versions, run_owners
from tools.ops.bring_home.stash import (
    BUCKET_DIR,
    LISTING_FILE,
    MIGRATION_ROOT,
    STASH_ROOT,
    Digests,
    Listing,
    aws_commands,
    load_listing,
    load_restoring,
    migration_records,
    newest,
    save_restoring,
    switched_records,
    verify,
)
from tools.ops.hypothesis_cards.repo import HYPOTHESES_DIR, ToolFailure
from tools.ops.research_runner.adapters import LocalEvaluation, LocalProcesses, SystemClock
from tools.ops.research_runner.bundle import REVIEW_LEDGER, TRIAL_LEDGER
from tools.ops.research_runner.cli import EXEC_WORKTREE
from tools.ops.research_runner.compute import COMPUTE_PATH, load_compute
from tools.ops.research_runner.disk import gb
from tools.ops.research_runner.lock import StepLock
from tools.ops.research_runner.resources import DISK_FLOOR_BYTES
from tools.ops.research_runner.state import format_time
from tools.ops.research_runner.store import version_prefix
from tools.ops.runner_ci.model import GitSnapshot

__all__ = ["Surroundings", "main"]

#: 1 つの種類の問題を出す行の上限（残りは件数だけ）。
_SHOWN: Final = 20


def _free_bytes(path: Path) -> int:
    while not path.exists():
        path = path.parent
    return shutil.disk_usage(path).free


@dataclass(frozen=True, slots=True)
class Surroundings:
    """リポジトリの外の場所と、ディスクの空きの読み方（テストだけが変える）。"""

    stash: Path = STASH_ROOT
    migration: Path = MIGRATION_ROOT
    free_bytes: Callable[[Path], int] = _free_bytes


def _tracked(repo: Path) -> frozenset[str]:
    """git で管理する `data/`・`runs/` のファイル。"""
    done = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-z", "--", "data", "runs"],
        check=False,
        capture_output=True,
    )
    if done.returncode != 0:
        raise ToolFailure(f"git で管理するファイルの一覧を読めない: {repo}")
    return frozenset(name for name in done.stdout.decode("utf-8").split("\0") if name)


def _done_files(repo: Path) -> Collection[str] | None:
    """main（`origin/main`）の `done/` の一覧。読めなければ `None`（全部の run の詳細を戻す側）。"""
    try:
        return frozenset(GitSnapshot(repo, "origin/main").list(f"{HYPOTHESES_DIR}/done/"))
    except (RuntimeError, OSError, UnicodeDecodeError):
        return None


def _review_ledger(repo: Path) -> bytes | None:
    """実行用の worktree の審査台帳（Voyager Research Engine の片づけと同じ物）。"""
    path = repo / EXEC_WORKTREE / REVIEW_LEDGER
    return path.read_bytes() if path.is_file() else None


def _trial_ledgers(repo: Path) -> list[bytes]:
    """試行台帳（実行用の worktree の物と、main の物。読めた物だけ）。実行した版の名前を見る。"""
    path = repo / EXEC_WORKTREE / TRIAL_LEDGER
    main = GitSnapshot(repo, "origin/main").read(TRIAL_LEDGER)
    local = path.read_bytes() if path.is_file() else None
    return [data for data in (local, main) if data is not None]


def _report(problems: Sequence[str], out: TextIO) -> None:
    for line in problems[:_SHOWN]:
        print(f"- {line}", file=out)
    if len(problems) > _SHOWN:
        print(f"- ほか {len(problems) - _SHOWN} 件", file=out)


def _stop(what: str, problems: Sequence[str], out: TextIO) -> int:
    print(f"止めた: {what}（{len(problems)} 件）", file=out)
    _report(problems, out)
    return 1


def _step_lock(repo: Path) -> StepLock:
    path = repo / "runs" / "runner" / "step.lock"
    return StepLock(path, SystemClock().now, LocalProcesses().alive)


def _start_problems(repo: Path, engine: Engine) -> list[str]:
    problems = engine_problems(engine)
    if _step_lock(repo).path.exists():
        problems.append("Voyager Research Engine の 1 歩が実行中（runs/runner/step.lock がある）")
    return problems


# --- サブコマンド --------------------------------------------------------------------------


def _commands(repo: Path, where: Surroundings, profile: str, out: TextIO) -> int:
    problems = _start_problems(repo, load_engine(repo))
    if problems:
        return _stop("始める前の検査に落ちた", problems, out)
    bucket = load_compute(repo / COMPUTE_PATH).research_bucket
    if bucket is None:
        return _stop("始める前の検査に落ちた", [f"{COMPUTE_PATH} に研究の保存先が無い"], out)
    print("始める前の検査に通った。次の命令を、人間が上から順に実行する。", file=out)
    print("（ツールと Claude は AWS を呼ばない。D71 の仮決定 6）", file=out)
    for number, (what, command) in enumerate(aws_commands(bucket, profile, where.stash), start=1):
        print(f"\n# {number}. {what}\n{command}", file=out)
    print("\n終わったら: uv run python -m tools.ops.bring_home verify", file=out)
    return 0


def _listing(where: Surroundings, out: TextIO) -> int:
    listing = load_listing(where.stash)
    areas: dict[str, tuple[int, int]] = {}
    for key, size in listing.objects.items():
        top = key.partition("/")[0]
        count, total = areas.get(top, (0, 0))
        areas[top] = (count + 1, total + size)
    for top, (count, size) in sorted(areas.items()):
        print(f"{top}/: {count} 個、{gb(size)}", file=out)
    print(f"{SEALED_PREFIX}: {listing.sealed} 個（下ろさない）", file=out)
    need = sum(listing.objects.values())
    free = where.free_bytes(where.stash)
    print(f"下ろす物: {gb(need)}、ディスクの空き: {gb(free)}", file=out)
    # 下ろした後に `data/` と `runs/` へ写す分は、`restore` が置く前に確かめる。
    if free < need + DISK_FLOOR_BYTES:
        text = f"下ろすと空きが {gb(DISK_FLOOR_BYTES)} を切る"
        return _stop("ディスクの空きが足りない", [text], out)
    return 0


def _verified(
    repo: Path, where: Surroundings, engine: Engine, digests: Digests, out: TextIO
) -> Listing | None:
    """照合に通った一覧（通らなければ、合わない点を出して `None`）。"""
    listing = load_listing(where.stash)
    switched = [item for item in engine.store_ids() if engine.places.results_on_s3(item)]
    records = newest(
        [
            *migration_records(where.migration),
            switched_records(repo / "runs" / "runner" / "switched", switched),
        ]
    )
    saved_at = (where.stash / LISTING_FILE).stat().st_mtime
    since = format_time(datetime.fromtimestamp(saved_at, tz=UTC))
    problems = [
        f"{card_id}: 一覧を保存した（{since}）後に AWS で実行された（{job}）。一覧と写しを取り直す"
        for card_id in engine.known_ids()
        for job in stale_jobs(engine, card_id, since)
    ]
    problems += verify(where.stash, listing, records, digests, repo)
    if problems:
        _stop("退避の写しが、一覧か SHA-256 の記録と合わない", problems, out)
        return None
    checked = len(records.keys() & listing.objects.keys())
    print(
        f"照合に通った: {len(listing.objects)} 個の名前と大きさが一覧と同じ（うち {checked} 個は"
        "、手元の記録と SHA-256 も同じ）",
        file=out,
    )
    return listing


def _verify(repo: Path, where: Surroundings, out: TextIO) -> int:
    return 0 if _verified(repo, where, load_engine(repo), Digests(), out) is not None else 1


def _make_plan(
    repo: Path,
    where: Surroundings,
    engine: Engine,
    listing: Listing,
    tracked: Collection[str],
    digests: Digests,
    out: TextIO,
) -> Plan:
    bucket = where.stash / BUCKET_DIR
    owners = run_owners(
        (bucket, repo),
        released_versions(engine.cards.values(), _done_files(repo), lambda: _review_ledger(repo)),
        LocalEvaluation(repo / "data" / "snapshots").run_ids,
    )
    if owners.unreadable:
        print(
            f"探索の記録を読めない版が {len(owners.unreadable)} 個あるので、run の詳細を全部戻す: "
            f"{'、'.join(owners.unreadable[:5])}",
            file=out,
        )
    matched: dict[str, bool] = {}
    for card in engine.cards.values():
        if card.experiment:
            matched[card.experiment] = matched.get(card.experiment, True) and card.repro == "MATCH"
    return build_plan(
        repo,
        where.stash,
        listing,
        tracked=tracked,
        s3_experiments={
            name for item in engine.store_ids() if (name := engine.experiment_of(item)) is not None
        },
        repro_matched=matched,
        started=load_restoring(where.stash),
        owners=owners,
        digests=digests,
    )


def _show_plan(engine: Engine, plan: Plan, out: TextIO) -> None:
    print(f"置く物: {len(plan.place)} 個、{gb(plan.bytes)}", file=out)
    print(f"もう手元にある物（SHA-256 が同じ）: {plan.present} 個", file=out)
    for reason, count in sorted(plan.left.items()):
        print(f"戻さない物: {count} 個（{reason}）", file=out)
    for card_id in engine.store_ids():
        card, experiment = engine.cards.get(card_id), engine.experiment_of(card_id)
        if card is None or experiment is None:
            continue
        found = plan.version_dirs.get(experiment, set())
        absent = [
            name
            for version in range(1, card.version + 1)
            if (name := version_prefix(experiment, version)) not in found
        ]
        if absent:
            # 事前登録だけで実行しなかった版など。実行した版は、この後の `lost_versions` が止める。
            print(f"S3 にも版のディレクトリが無い版: {card_id}（{'、'.join(absent)}）", file=out)


def _mark(engine: Engine, plan: Plan, out: TextIO) -> None:
    """持ち帰ったカードと比較の基準の場所の記録に書く（もう書いてあり、その後に AWS で実行されて
    いなければ、時刻を変えない）。"""
    at = format_time(SystemClock().now())
    for card_id in engine.store_ids():
        experiment = engine.experiment_of(card_id)
        names = () if experiment is None else plan.version_dirs.get(experiment, set())
        home = engine.places.brought_home(card_id)
        if (
            home is not None
            and set(home.version_dirs) == set(names)
            and not stale_jobs(engine, card_id, home.at)
        ):
            continue
        engine.places.mark_brought_home(card_id, at, names)
        print(f"場所の記録に書いた: {card_id}（版のディレクトリ {len(names)} 個）", file=out)


def _restore(repo: Path, where: Surroundings, *, go: bool, out: TextIO) -> int:
    lock = _step_lock(repo)
    if go and not lock.acquire():
        text = "Voyager Research Engine の 1 歩か、このツールが実行中（runs/runner/step.lock）"
        return _stop("始める前の検査に落ちた", [text], out)
    try:
        engine = load_engine(repo)
        problems = engine_problems(engine) if go else _start_problems(repo, engine)
        if problems:
            return _stop("始める前の検査に落ちた", problems, out)
        digests = Digests()
        listing = _verified(repo, where, engine, digests, out)
        if listing is None:
            return 1
        tracked = _tracked(repo)
        plan = _make_plan(repo, where, engine, listing, tracked, digests, out)
        _show_plan(engine, plan, out)
        listed = set().union(*plan.version_dirs.values())
        lost = lost_versions(repo, engine, _trial_ledgers(repo), listed)
        if lost:
            return _stop("実行した版がそろわないので、1 つも置いていない", lost, out)
        if plan.conflicts:
            return _stop("置けない物があるので、1 つも置いていない", plan.conflicts, out)
        free = where.free_bytes(repo)
        if free < plan.bytes + DISK_FLOOR_BYTES:
            text = f"空き {gb(free)}。置くと {gb(DISK_FLOOR_BYTES)} を切る"
            return _stop("ディスクの空きが足りないので、1 つも置いていない", [text], out)
        if not go:
            print("下見だけで、何も書いていない（置くには --go を付ける）", file=out)
            return 0
        total = len(plan.place)

        def progress(done: int) -> None:
            if done % 1000 == 0 or done == total:
                print(f"置いた: {done}/{total}", file=out, flush=True)

        save_restoring(where.stash, load_restoring(where.stash) | plan.restoring)
        place_all(repo, where.stash, plan.place, digests, progress=progress)
        missing = data_problems(repo, tracked)
        if missing:
            return _stop("入力データが足りないので、場所の記録に書いていない", missing, out)
        _mark(engine, plan, out)
        print("持ち帰りが終わった。次: uv run python -m tools.ops.bring_home check", file=out)
        return 0
    finally:
        lock.release()


def _check(repo: Path, out: TextIO) -> int:
    engine = load_engine(repo)
    problems = remaining_problems(repo, engine)
    try:
        problems += lost_versions(repo, engine, _trial_ledgers(repo))
    except ToolFailure as exc:  # 読めない場所の記録は `remaining_problems` も名前を出している
        problems.append(f"実行した版がそろっているかを確かめられない: {exc}")
    problems += data_problems(repo, _tracked(repo))
    if problems:
        return _stop("計算の場所の PR を merge してはいけない", problems, out)
    print(
        "合格: 持ち帰っていないカードは無く、実行した版と研究期間の入力データは手元に全部ある",
        file=out,
    )
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m tools.ops.bring_home")
    sub = parser.add_subparsers(dest="command", required=True)
    helps = {
        "commands": "始める前の検査をし、人間が実行する AWS の命令を出す",
        "listing": "保存した一覧の数と大きさと、ディスクの空きを出す",
        "verify": "退避の写しを照合する",
        "restore": "照合して data/ と runs/ に戻し、場所の記録に書く（--go が無ければ下見）",
        "check": "持ち帰っていないカードが残っていないかを調べる",
    }
    for name, text in helps.items():
        command = sub.add_parser(name, help=text)
        command.add_argument(
            "--repo",
            type=Path,
            default=Path("."),
            help="ふだんのフォルダ（Voyager Research Engine の状態がある所）",
        )
        if name == "commands":
            command.add_argument(
                "--profile", required=True, help="人間が使う AWS のプロファイルの名前"
            )
        if name == "restore":
            command.add_argument("--go", action="store_true", help="実際に置いて、記録を書く")
            command.add_argument(
                "--no-aws-machines",
                action="store_true",
                help="AWS の計算機が 0 台であることを人間が確かめた印（--go に要る）",
            )
    return parser


def main(
    argv: Iterable[str] | None = None,
    *,
    where: Surroundings | None = None,
    out: TextIO | None = None,
) -> int:
    parser = _parser()
    args = parser.parse_args(None if argv is None else list(argv))
    if args.command == "restore" and args.go and not args.no_aws_machines:
        parser.error("--go には --no-aws-machines（人間が確かめた印）が要る")
    repo = Path(os.path.abspath(args.repo))
    where, out = where or Surroundings(), out or sys.stdout
    try:
        if args.command == "commands":
            return _commands(repo, where, args.profile, out)
        if args.command == "listing":
            return _listing(where, out)
        if args.command == "verify":
            return _verify(repo, where, out)
        if args.command == "restore":
            return _restore(repo, where, go=args.go, out=out)
        return _check(repo, out)
    except ToolFailure as exc:
        return _stop("ツールの失敗", [str(exc)], out)
