"""終わったカードに事前スクリーニングを 1 枚ずつ当てる（決定 D46-N12・N14・N15・N19）。

- 始める前に毎回、Voyager Research Engine が Mac で重い計算をしていないこと・空きメモリ・空
  きディスクを見て、足りなければ待つ。Voyager Research Engine はこのツールを知らないので、実行中に
  Voyager Research Engine が次の計算を始めることはある。
- 実行するのは今の事前スクリーニングのコマンド（`experiment screen`。扱いの形は表示だけに固定）。
  時間の上限は Voyager Research Engine と同じ見積もりの 2 倍。失敗は 1 回だけやり直し、
  それでもだめなら「当てられない」と記録する。
- カードごとの記録（`record.json`）を失敗のたびに書くので、途中で止めても続きから実行する。
  形の崩れた記録は無いものとして扱い、新しい試みの番号で実行し直す。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from odyssey_fx.app.config import ConfigError
from odyssey_fx.app.config.trial_ledger_store import TrialLedgerStoreKind, load_trial_ledger_store
from tools.ops.hypothesis_cards.generate import experiment_path
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.baseline_state import BaselineStore
from tools.ops.research_runner.cli import EXEC_WORKTREE
from tools.ops.research_runner.compute import (
    COMPUTE_PATH,
    PLACE_AWS,
    PlaceStore,
    load_compute,
)
from tools.ops.research_runner.disk import BYTES_PER_TRIAL
from tools.ops.research_runner.resources import (
    DISK_FLOOR_BYTES,
    MEMORY_FLOOR_BYTES,
    screening_estimate_seconds,
)
from tools.ops.research_runner.screening import (
    ARTIFACT_JSON,
    ARTIFACT_MD,
    ATTEMPTS_DIR,
    create_launch_record,
    launch_record_id,
    read_measure,
    read_outcome,
)
from tools.ops.research_runner.state import CardPhase, CardState, StateStore, write_json
from tools.ops.screening_backfill.cards import (
    BACKFILL_DIR,
    Target,
    done_targets,
    read_result,
    read_setting,
    runner_result,
)

__all__ = [
    "DONE",
    "FAILED",
    "RETRY",
    "LedgerNotReady",
    "Machine",
    "Record",
    "RunnerUnreadable",
    "Tally",
    "card_directory",
    "ledger_root",
    "read_record",
    "run_all",
    "run_limited",
    "runner_heavy",
]

RECORD_NAME: Final = "record.json"
_SCHEMA: Final = "screening-backfill/v1"
#: 記録の状態: 済んだ・2 回失敗した・1 回失敗してやり直す前。
DONE: Final = "DONE"
FAILED: Final = "FAILED"
RETRY: Final = "RETRY"
#: 記録の時間として受ける上限（これ以上は形が崩れた値とみなす）。
MAX_SECONDS: Final = 10**7
#: 失敗をこの回数まで試す（1 回目と、やり直しの 1 回。決定 D46-P14 と同じ考え方）。
MAX_FAILURES: Final = 2
WAIT_SECONDS: Final = 60
#: 止める合図の後、強制の合図までに待つ秒数。
_GRACE_SECONDS: Final = 30
_CODE_TIMED_OUT: Final = 124
_CODE_NOT_STARTED: Final = 127
_ENTRY: Final = "import sys; from odyssey_fx.app.cli.main import main; sys.exit(main())"
COMMAND: Final = (sys.executable, "-c", _ENTRY)


class RunnerUnreadable(Exception):
    """Voyager Research Engine の状態が無い・読めない（重い計算をしていないことを
    確かめられない）。"""


class LedgerNotReady(Exception):
    """試行台帳の行を正本に書ける状態でない。"""


@dataclass(frozen=True, slots=True)
class Machine:
    """外の世界との口（テストで差し替える）。"""

    command: tuple[str, ...]
    free_memory: Callable[[], int]
    free_disk: Callable[[], int]
    now: Callable[[], str]
    say: Callable[[str], None]
    sleep: Callable[[float], None] = time.sleep


@dataclass(frozen=True, slots=True)
class Record:
    """カード 1 枚の記録（成績の数値は持たない）。"""

    state: str
    attempt: int
    failures: int
    json_sha256: str | None = None
    seconds: float | None = None
    max_rss_bytes: int | None = None


@dataclass(frozen=True, slots=True)
class Tally:
    """1 回の起動でしたことの枚数。"""

    done: int
    failed: int
    skipped: int
    unfit: int


def card_directory(repo: Path, experiment: str) -> Path:
    return repo / BACKFILL_DIR / experiment


def _whole(value: object) -> int | None:
    ok = isinstance(value, int) and not isinstance(value, bool) and value >= 0
    return value if ok and isinstance(value, int) else None


def read_record(directory: Path) -> Record | None:
    """カードの記録。無い・形が違う・済んだと書いてあるのに結果のファイルと合わないなら `None`。"""
    try:
        data = json.loads((directory / RECORD_NAME).read_bytes())
        if not isinstance(data, dict) or data.get("schema") != _SCHEMA:
            return None
        state, attempt = data.get("state"), _whole(data.get("attempt"))
        failures, digest = _whole(data.get("failures")), data.get("json_sha256")
        if state not in (DONE, FAILED, RETRY) or attempt is None or failures is None:
            return None
        if state == DONE:
            body = (directory / ARTIFACT_JSON).read_bytes()
            if digest != hashlib.sha256(body).hexdigest():
                return None
    except (OSError, ValueError, RecursionError):
        return None
    seconds = data.get("seconds")
    if isinstance(seconds, bool) or not isinstance(seconds, int | float):
        seconds = None
    elif not 0 <= seconds < MAX_SECONDS:
        seconds = None
    return Record(
        state=str(state),
        attempt=attempt,
        failures=failures,
        json_sha256=digest if isinstance(digest, str) else None,
        seconds=None if seconds is None else float(seconds),
        max_rss_bytes=_whole(data.get("max_rss_bytes")),
    )


def _write_record(directory: Path, target: Target, record: Record, at: str) -> None:
    write_json(
        directory / RECORD_NAME,
        {
            "schema": _SCHEMA,
            "card": target.card_id,
            "experiment": target.experiment,
            "state": record.state,
            "attempt": record.attempt,
            "failures": record.failures,
            "json_sha256": record.json_sha256,
            "seconds": record.seconds,
            "max_rss_bytes": record.max_rss_bytes,
            "at": at,
        },
    )


# --- 試行台帳の正本の場所（D71 §7.6） ---------------------------------------------------------


def ledger_root(repo: Path) -> Path:
    """事前スクリーニングのコマンドが、設定と試行台帳を読み書きするルートディレクトリ。

    台帳の保存先が S3 なら `repo`（どこから書いても S3 に入る）。手元なら、正本を持つ実行用の
    worktree。宣言が `repo` と実行用の worktree で違う・読めない・実行用の worktree が無い・
    `uv.lock` が違う（実行する環境と違うハッシュ値が行に残る）なら `LedgerNotReady`。
    """
    executing = repo / EXEC_WORKTREE
    try:
        here = load_trial_ledger_store(repo).kind
        there = load_trial_ledger_store(executing).kind if executing.is_dir() else None
        if here is TrialLedgerStoreKind.S3 and there in (None, here):
            return repo
        if there is None:
            raise LedgerNotReady(f"試行台帳の正本を持つ実行用の worktree が無い（{executing}）")
        if here is not there:
            raise LedgerNotReady(
                "試行台帳の宣言が、ふだん git pull を実行しているフォルダと実行用の worktree で"
                "違う（両方を main に進める）"
            )
        if (repo / "uv.lock").read_bytes() != (executing / "uv.lock").read_bytes():
            raise LedgerNotReady(
                "uv.lock が、ふだん git pull を実行しているフォルダと実行用の worktree で違う"
                "（両方を main に進める）"
            )
    except (ConfigError, OSError) as exc:
        raise LedgerNotReady("試行台帳の宣言か uv.lock を読めない") from exc
    return executing


# --- 始める前の検査（決定 D46-N14） --------------------------------------------------------


def _heavy(card: CardState, places: PlaceStore, *, store: bool) -> bool:
    """Voyager Research Engine の `_used` と同じ数え方で、このカードが Mac で
    重い計算をしているか。"""
    run = card.run or {}
    try:
        place = places.working_place(card.card_id, store=store)
    except ToolFailure:
        place = None  # 場所を読めないカードは Mac の側に数える（Voyager Research Engine と同じ）
    running = card.phase_enum in {CardPhase.C4, CardPhase.C5} or (
        bool(run.get("launched_at")) and not run.get("finished") and card.ending is not None
    )
    if place != PLACE_AWS and running:
        return True
    return any(int(proc.get("slots", 0) or 0) > 0 for proc in card.procs.values())


def _has_research_store(state_dir: Path) -> bool:
    """研究の保存先の設定があるか（`state_dir` は `<リポジトリ>/runs/runner/state`）。設定を
    読めなければ、あると読む（場所の記録のとおりに数える、いままでの動き）。"""
    try:
        return load_compute(state_dir.parents[2] / COMPUTE_PATH).research_bucket is not None
    except (ToolFailure, OSError, ValueError, IndexError):
        return True


def runner_heavy(state_dir: Path) -> bool:
    """Voyager Research Engine が Mac で重い計算をしているか。状態が無い・読めなければ
    `RunnerUnreadable`。"""
    store = StateStore(state_dir)
    places = PlaceStore(state_dir / "cloud")
    remote = _has_research_store(state_dir)
    try:
        state = store.load_global()
        if state is None:
            raise RunnerUnreadable("Voyager Research Engine の状態が無い")
        # カードの並びにあるのに状態のファイルが無いカードは、読めないものとして止める。
        cards = [store.load_card(name) for name in state.cards]
        # 比較の基準は、試みを始める前は状態のファイルが無い。
        for item in BaselineStore(state_dir / "baselines").all():
            if store.card_path(item.experiment_id).is_file():
                cards.append(store.load_card(item.experiment_id))
        return any(_heavy(card, places, store=remote) for card in cards)
    except (OSError, ValueError, LookupError, TypeError, AttributeError, RecursionError) as exc:
        raise RunnerUnreadable("Voyager Research Engine の状態を読めない") from exc


def _wait_reason(state_dir: Path, machine: Machine) -> str | None:
    if runner_heavy(state_dir):
        return "Voyager Research Engine が Mac で計算している"
    if machine.free_memory() < MEMORY_FLOOR_BYTES:
        return "空きメモリが 8 GiB 未満"
    if machine.free_disk() < DISK_FLOOR_BYTES + BYTES_PER_TRIAL:
        return "空きディスクが足りない"
    return None


def _wait(state_dir: Path, machine: Machine) -> None:
    last: str | None = None
    while (reason := _wait_reason(state_dir, machine)) is not None:
        if reason != last:
            machine.say(f"待つ: {reason}")
            last = reason
        machine.sleep(WAIT_SECONDS)


# --- 実行する ---------------------------------------------------------------------------


def _stop(process: subprocess.Popen[bytes]) -> None:
    process.terminate()
    try:
        process.wait(timeout=_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def run_limited(command: Sequence[str], *, cwd: Path, log: Path, limit: int) -> int:
    """`command` を時間の上限つきで実行し、終了コードを返す（出力は `log`）。

    上限を超えたら自分が起動した子だけを止めて 124。このツールが途中で止められたときも、
    子を止めてから抜ける（残った子と、次の起動の子が重ならないように）。
    """
    with log.open("wb") as output:
        try:
            process = subprocess.Popen(  # noqa: S603 - このツールが組み立てた固定のコマンド
                list(command),
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
        except OSError as exc:
            output.write(f"起動できない: {exc}\n".encode())
            return _CODE_NOT_STARTED
        try:
            return process.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            _stop(process)
            return _CODE_TIMED_OUT
        except BaseException:
            _stop(process)
            raise


def _new_attempt(directory: Path, after: int) -> tuple[int, Path]:
    """まだ無い試みの番号と保存先（前の試みの保存先は読まない・使い回さない）。"""
    attempt = after + 1
    while os.path.lexists(directory / ATTEMPTS_DIR / str(attempt)):
        attempt += 1
    return attempt, directory / ATTEMPTS_DIR / str(attempt)


def _attempt(
    repo: Path,
    snapshots: Path,
    target: Target,
    trials: int,
    before: Record | None,
    machine: Machine,
) -> Record:
    """試み 1 回。成功なら結果を写して `DONE`、失敗なら数えて `RETRY` か `FAILED`。"""
    root = ledger_root(repo)  # 待っている間に変わりうるので、起動のたびに確かめる
    experiment = str(target.experiment)
    directory = card_directory(repo, experiment)
    failures = 0 if before is None else before.failures
    attempt, place = _new_attempt(directory, 0 if before is None else before.attempt)
    at = machine.now()
    launch_id = launch_record_id(target.card_id, attempt, at)
    create_launch_record(place, {"launch_id": launch_id, "attempt": attempt, "at": at})
    command = [
        *machine.command,
        "experiment",
        "screen",
        "--experiment",
        str(root / experiment_path(experiment, 1)),
        "--snapshots",
        str(snapshots),
        "--out",
        str(place),
        "--card",
        target.card_id,
        "--attempt",
        str(attempt),
        "--launch-id",
        launch_id,
        "--repo-root",
        str(root),
    ]
    limit = 2 * screening_estimate_seconds(trials)
    code = run_limited(command, cwd=repo, log=place / "output.log", limit=limit)
    result = place / ARTIFACT_JSON
    good = (
        code == 0
        and read_outcome(place, attempt=attempt)[0] is not None
        and read_result(result, experiment) is not None
        and (place / ARTIFACT_MD).is_file()
    )
    if not good:
        failures += 1
        state = FAILED if failures >= MAX_FAILURES else RETRY
        return Record(state, attempt, failures)
    for name in (ARTIFACT_MD, ARTIFACT_JSON):
        shutil.copyfile(place / name, directory / name)
    seconds, peak = read_measure(place)
    digest = hashlib.sha256(result.read_bytes()).hexdigest()
    return Record(DONE, attempt, failures, digest, seconds, peak)


def run_all(repo: Path, snapshots: Path, machine: Machine, *, retry_failed: bool = False) -> Tally:
    """`done/` のカードに順に当てる。済んだカードと、2 回失敗したカード（`retry_failed` が偽）は
    飛ばす。Voyager Research Engine の状態を読めなければ `RunnerUnreadable`、試行台帳の行を正本に
    書けなければ `LedgerNotReady`（どちらも、済んだ分の記録は残る）。"""
    root = ledger_root(repo)
    state_dir = repo / "runs" / "runner" / "state"
    done = failed = skipped = unfit = 0
    targets = done_targets(repo)
    for number, target in enumerate(targets, start=1):
        # 画面にカードの名前を出さない（D46 第10.3節。名前はツールの保存先の記録にだけ残る）。
        label = f"{number} / {len(targets)} 枚目"
        if target.experiment is not None:
            directory = card_directory(repo, target.experiment)
            record = read_record(directory)
            if record is not None and record.state == FAILED and retry_failed:
                record = Record(RETRY, record.attempt, 0)
            finished = record is not None and record.state in (DONE, FAILED)
            if finished or runner_result(repo, target.experiment) is not None:
                skipped += 1
                machine.say(f"{label}: 飛ばす（済み）")
                continue
        setting = read_setting(root, snapshots, target)
        if target.experiment is None or setting.problem is not None:
            unfit += 1
            machine.say(f"{label}: 当てられない（{setting.problem}）")
            continue
        while record is None or record.state == RETRY:
            _wait(state_dir, machine)
            machine.say(f"{label}: 実行する")
            record = _attempt(repo, snapshots, target, setting.trials, record, machine)
            _write_record(directory, target, record, machine.now())
        if record.state == DONE:
            done += 1
            machine.say(f"{label}: 済んだ")
        else:
            failed += 1
            machine.say(f"{label}: 当てられない（2 回失敗した）")
    return Tally(done, failed, skipped, unfit)
