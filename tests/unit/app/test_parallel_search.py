"""組ごとの並列の実行の親と子の状態機械の試験（D26 §3.4 の親の表・子の表、§3.6 の 2）。

子の仕事は `tests.fixtures.evaluation.parallel_jobs` の小さな関数に差し替える（本物の探索の
実験は結合試験 `tests/integration/app/test_search_parallel_variants.py`）。親が合図を受ける場合
（E6）と親が強制終了される場合（子の表の F3）は、親を別プロセス
（`tests.fixtures.evaluation.parallel_harness`）で走らせる。
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from multiprocessing.connection import Connection
from multiprocessing.context import SpawnContext, SpawnProcess
from multiprocessing.synchronize import Event
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from odyssey_fx.app import parallel_search
from odyssey_fx.app.parallel_search import (
    EXECUTION_LOCK_FILE,
    PARALLEL_MEMORY_BYTES,
    ExecutionLocked,
    ParallelVariantsFailed,
    VariantJob,
    dumps,
    execution_lock,
    loads,
    parallel_memory_shortfall,
    parse_vm_stat,
    run_variant_jobs,
    start_child,
)
from odyssey_fx.evaluation.domain.variant import Paired, Variant
from tests.fixtures.evaluation import parallel_jobs

Work = Callable[[bytes, Callable[[], None]], object]
REPO = Path(__file__).resolve().parents[3]


def _jobs(tmp_path: Path, standard: Work, candidate: Work, **options: object) -> Paired[VariantJob]:
    def job(variant: Variant) -> VariantJob:
        work = standard if variant is Variant.STANDARD else candidate
        payload: dict[str, object] = {
            "pid_file": str(tmp_path / f"{variant.value}.pid"),
            "count_file": str(tmp_path / f"{variant.value}.count"),
            "value": f"{variant.value}-result",
            **options,
        }
        return VariantJob(variant=variant, work=work, payload=dumps(payload))

    return Paired.build(job)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _pid(tmp_path: Path, variant: Variant) -> int:
    return int((tmp_path / f"{variant.value}.pid").read_text(encoding="ascii"))


def _run(jobs: Paired[VariantJob], **kwargs: Any) -> tuple[Paired[object] | None, list[str], str]:
    shown: list[str] = []
    try:
        result = run_variant_jobs(jobs, lock=None, notify=shown.append, **kwargs)
    except ParallelVariantsFailed as exc:
        return None, shown, str(exc)
    return result, shown, ""


# --- 子へ渡す値・空きメモリ・ロック -------------------------------------------------------


def test_read_only_mappings_survive_the_round_trip() -> None:
    value = {"inner": MappingProxyType({"a": 1}), "items": (1, 2)}
    back = loads(dumps(value))
    assert back == value
    assert isinstance(back["inner"], MappingProxyType)


def test_vm_stat_free_inactive_and_speculative_pages_are_counted() -> None:
    text = (
        "Mach Virtual Memory Statistics: (page size of 4096 bytes)\n"
        "Pages free:                               100.\n"
        "Pages active:                             999.\n"
        "Pages inactive:                           200.\n"
        "Pages speculative:                         10.\n"
    )
    assert parse_vm_stat(text) == 4096 * 310
    assert parse_vm_stat("unexpected") is None
    assert parse_vm_stat(text.replace("Pages inactive", "Pages unknown")) is None


@pytest.mark.parametrize(
    ("free", "expected"),
    [
        (None, "確かめられない"),
        (PARALLEL_MEMORY_BYTES - 1, "足りない"),
        (PARALLEL_MEMORY_BYTES, None),
    ],
)
def test_parallel_needs_two_children_and_the_released_parent(
    monkeypatch: pytest.MonkeyPatch, free: int | None, expected: str | None
) -> None:
    """S0: 空きが「組 1 つ × 2 + 手放した後の親」に足りなければ順番へ（D26 §3.3、仮置き 5）。"""
    monkeypatch.setattr(parallel_search, "free_memory_bytes", lambda: free)
    shortfall = parallel_memory_shortfall()
    if expected is None:
        assert shortfall is None
    else:
        assert shortfall is not None and expected in shortfall and "順番" in shortfall
    assert PARALLEL_MEMORY_BYTES == 2 * parallel_search.CHILD_PEAK_BYTES + (
        parallel_search.PARENT_PEAK_BYTES
    )


def test_the_execution_lock_refuses_a_second_holder(tmp_path: Path) -> None:
    with execution_lock(tmp_path / "v1") as lock:
        assert lock.path == tmp_path / "v1" / EXECUTION_LOCK_FILE
        with pytest.raises(ExecutionLocked, match="still running"):
            with execution_lock(tmp_path / "v1"):
                pass
    with execution_lock(tmp_path / "v1"):
        pass
    assert (tmp_path / "v1" / EXECUTION_LOCK_FILE).read_bytes() == b""


def test_a_child_keeps_the_inherited_lock_after_the_parent_lets_go(tmp_path: Path) -> None:
    """子は親のロックを引き継ぎ、親が外しても子が終わるまで外れない（仮置き 11）。"""
    stop: Event | None = None
    with execution_lock(tmp_path / "v1") as lock:
        import multiprocessing

        context = multiprocessing.get_context("spawn")
        stop = context.Event()
        payload = dumps({"pid_file": str(tmp_path / "child.pid"), "timeout": 30})
        job = VariantJob(
            variant=Variant.STANDARD, work=parallel_jobs.wait_for_stop, payload=payload
        )
        process, conn = start_child(context, job, stop, lock.fd)
    try:
        deadline = time.monotonic() + 30
        while not (tmp_path / "child.pid").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        with pytest.raises(ExecutionLocked):
            with execution_lock(tmp_path / "v1"):
                pass
    finally:
        stop.set()
        process.join(30)
        conn.close()
    assert process.exitcode == 0
    with execution_lock(tmp_path / "v1"):
        pass


# --- 親の表（S1a〜S3 と E3・E4・E5・E7・E13）---------------------------------------------


def test_both_children_return_their_results_in_variant_order(tmp_path: Path) -> None:
    """S1 → S2 → S4: 両方の結果が組の順にそろう。子は残らない。"""
    result, _, _ = _run(_jobs(tmp_path, parallel_jobs.return_value, parallel_jobs.return_value))
    assert result == Paired(standard="standard-result", candidate="candidate-result")
    for variant in Variant:
        assert not _alive(_pid(tmp_path, variant))


def test_an_exception_in_one_child_stops_the_other_at_a_unit_boundary(tmp_path: Path) -> None:
    """S1 + E4 → S3 → E7 → S6: もう片方は次の単位を始めずに止まる（D26-4 (a)）。"""
    result, shown, failure = _run(
        _jobs(tmp_path, parallel_jobs.wait_for_stop, parallel_jobs.raise_now)
    )
    assert result is None
    assert "candidate の組の子が例外で終わった" in failure
    assert "injected failure (test)" in failure
    assert any("standard の組の子は次の単位を始めずに止まった" in line for line in shown)
    assert not _alive(_pid(tmp_path, Variant.STANDARD))


def test_an_exception_after_the_other_child_succeeded_ends_the_execution(tmp_path: Path) -> None:
    """S2 + E4 → S6: 止める相手が居ない。成功した組の結果は使わない。"""
    result, _, failure = _run(
        _jobs(tmp_path, parallel_jobs.return_value, parallel_jobs.raise_later, delay=0.5)
    )
    assert result is None
    assert "candidate の組の子が例外で終わった" in failure


def test_a_child_that_vanishes_stops_the_other(tmp_path: Path) -> None:
    """S1 + E5 → S3 → S6: 結果も例外も返さずに消えた子は終了コードを表示する。"""
    result, _, failure = _run(_jobs(tmp_path, parallel_jobs.exit_hard, parallel_jobs.wait_for_stop))
    assert result is None
    assert "standard の組の子が結果を返さずに終わった（終了コード 3）" in failure
    assert not _alive(_pid(tmp_path, Variant.CANDIDATE))


def test_a_result_that_arrives_while_stopping_is_not_used(tmp_path: Path) -> None:
    """S3 + E3 → S6: 止める指示の前に最後の単位を終えた子の結果は使わない。"""
    result, _, failure = _run(
        _jobs(tmp_path, parallel_jobs.ignore_stop_and_return, parallel_jobs.raise_now, delay=1.0)
    )
    assert result is None
    assert "candidate" in failure


def test_a_failed_launch_of_the_second_child_stops_the_first(tmp_path: Path) -> None:
    """S1a + E13 → S3 → S6: 2 つ目の子を起こせなければ、起こした子を境目で止める。"""

    def starter(
        context: SpawnContext, job: VariantJob, stop: Event, lock_fd: int | None
    ) -> tuple[SpawnProcess, Connection]:
        if job.variant is Variant.CANDIDATE:
            raise OSError("no more processes (test)")
        return start_child(context, job, stop, lock_fd)

    result, _, failure = _run(
        _jobs(tmp_path, parallel_jobs.wait_for_stop, parallel_jobs.return_value), starter=starter
    )
    assert result is None
    assert "candidate の組の子を起動できなかった: no more processes (test)" in failure
    assert not (tmp_path / "candidate.pid").exists()
    assert not _alive(_pid(tmp_path, Variant.STANDARD))


def test_a_child_that_fails_at_once_is_noticed_before_the_second_launch(tmp_path: Path) -> None:
    """S1a + E4: 起動中に届いた失敗があれば、残りの子を起こさない。"""
    started: list[Variant] = []

    def starter(
        context: SpawnContext, job: VariantJob, stop: Event, lock_fd: int | None
    ) -> tuple[SpawnProcess, Connection]:
        process, conn = start_child(context, job, stop, lock_fd)
        started.append(job.variant)
        if job.variant is Variant.STANDARD:
            process.join(30)  # 最初の子が失敗し終えてから次の起動に進む
        return process, conn

    result, _, failure = _run(
        _jobs(tmp_path, parallel_jobs.raise_now, parallel_jobs.return_value), starter=starter
    )
    assert result is None
    assert started == [Variant.STANDARD]
    assert "standard の組の子が例外で終わった" in failure


def test_an_interrupt_right_after_a_launch_still_stops_that_child(tmp_path: Path) -> None:
    """S1a + E6: 子を起こした直後（管理表に載せる前）に親が中断を受けても、その子を止めて待つ。"""
    launched: list[SpawnProcess] = []

    def starter(
        context: SpawnContext, job: VariantJob, stop: Event, lock_fd: int | None
    ) -> tuple[SpawnProcess, Connection]:
        process, conn = start_child(context, job, stop, lock_fd)
        launched.append(process)
        # 起動の直後、登録の前に届く中断。主スレッドに宛てる（プロセスに宛てると、OS は保留して
        # いない別のスレッドへ届け、そのスレッドの動き出しが遅れると、次の起動の後に届く）。
        signal.pthread_kill(threading.main_thread().ident or 0, signal.SIGINT)
        return process, conn

    with pytest.raises(KeyboardInterrupt):
        run_variant_jobs(
            _jobs(tmp_path, parallel_jobs.wait_for_stop, parallel_jobs.wait_for_stop),
            lock=None,
            notify=lambda text: None,
            starter=starter,
        )
    (process,) = launched
    assert process.exitcode is not None
    assert not process.is_alive()


def test_an_interrupt_taken_by_another_thread_during_a_launch_still_stops_that_child(
    tmp_path: Path,
) -> None:
    """S1a + E6: 起動中の中断の合図を親の別のスレッドが受けても、起こした子を止めて待つ。

    中断の保留（`pthread_sigmask`）は呼んだスレッドにしか効かない。親に別のスレッドがあると、OS は
    合図をそちらへ届け、Python は主スレッドの次の確かめの時点で中断を出す。ここでは別のスレッドに
    合図を直接届け、起動の関数の中（管理表に載せる前）でその確かめの時点を必ず通らせる。
    """
    launched: list[SpawnProcess] = []
    trigger = threading.Event()
    delivered = threading.Event()

    def other_thread() -> None:
        trigger.wait()
        # 自分のスレッドへの合図は、この呼び出しから戻る前に届く（受け手の記録が済んでいる）。
        signal.pthread_kill(threading.get_ident(), signal.SIGINT)
        delivered.set()

    helper = threading.Thread(target=other_thread, daemon=True)
    helper.start()

    def starter(
        context: SpawnContext, job: VariantJob, stop: Event, lock_fd: int | None
    ) -> tuple[SpawnProcess, Connection]:
        process, conn = start_child(context, job, stop, lock_fd)
        launched.append(process)
        trigger.set()
        assert delivered.wait(timeout=30)
        for _ in range(1000):  # 主スレッドが中断を確かめる時点を、管理表に載せる前に通る
            pass
        return process, conn

    try:
        with pytest.raises(KeyboardInterrupt):
            run_variant_jobs(
                _jobs(tmp_path, parallel_jobs.wait_for_stop, parallel_jobs.wait_for_stop),
                lock=None,
                notify=lambda text: None,
                starter=starter,
            )
        (process,) = launched
        assert process.exitcode is not None
        assert not process.is_alive()
    finally:
        trigger.set()
        helper.join(timeout=30)
        for leftover in launched:  # 直す前のコードで落ちたときに子を残さない（確かめの後の片付け）
            if leftover.is_alive():
                leftover.kill()
                leftover.join()


# --- 親が合図を受ける・強制終了される（E6、子の表の F3）-------------------------------------


#: 別のプロセスとして起動する部品。名前を途中で組み立てずに書く（変更の範囲でテストを選ぶ仕組みが、
#: 文字の中の名前からこのテストと部品をつなぐ。D52 第4.10.3節の (e)）。
_HARNESS = "tests.fixtures.evaluation.parallel_harness"
_SECOND_INTERRUPT = "tests.fixtures.evaluation.parallel_second_interrupt"


def _spawn_parent(tmp_path: Path, module: str, *arguments: str) -> subprocess.Popen[bytes]:
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            module,
            str(tmp_path),
            *arguments,
        ],
        cwd=REPO,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _harness(tmp_path: Path, *arguments: str, module: str = _HARNESS) -> subprocess.Popen[bytes]:
    process = _spawn_parent(tmp_path, module, *arguments)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if all((tmp_path / f"{variant.value}.pid").exists() for variant in Variant):
            return process
        if process.poll() is not None:
            break
        time.sleep(0.05)
    process.kill()
    raise AssertionError("the harness did not start both children")


def _wait_gone(pids: Mapping[Variant, int], seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not any(_alive(pid) for pid in pids.values()):
            return
        time.sleep(0.05)
    raise AssertionError(f"children still alive: {pids}")


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_a_human_interrupt_is_passed_to_both_children(tmp_path: Path, signum: int) -> None:
    """S1 + E6 → S6: 親は両方の子に同じ中断を送り、子が終わってから同じ中断で終わる。"""
    process = _harness(tmp_path, "wait_for_stop")
    pids = {variant: _pid(tmp_path, variant) for variant in Variant}
    process.send_signal(signum)
    code = process.wait(60)
    assert code != 0
    if signum == signal.SIGTERM:
        assert code == -signal.SIGTERM
    for pid in pids.values():
        assert not _alive(pid)
    with execution_lock(tmp_path / "lock"):
        pass


def test_an_interrupt_while_stopping_does_not_wait_for_the_boundary(tmp_path: Path) -> None:
    """S3 + E6 → S6: 境目で止めている途中の人間の中断は、境目を待たずに子を止める。

    標準の組の子は止める指示を見ずに 30 秒眠る（境目まで長い単位の代わり）。候補の組の子の
    例外で親は S3 に入り、そこへ `SIGTERM` を送ると、親は 30 秒を待たずに終わる。
    """
    process = _harness(tmp_path, "ignore_stop_and_return", "raise_now", "30")
    standard = _pid(tmp_path, Variant.STANDARD)
    _wait_gone({Variant.CANDIDATE: _pid(tmp_path, Variant.CANDIDATE)})
    time.sleep(0.5)  # 親が候補の組の子の失敗を受けて S3 に入るまで
    started = time.monotonic()
    process.send_signal(signal.SIGTERM)
    assert process.wait(60) == -signal.SIGTERM
    assert time.monotonic() - started < 15
    assert not _alive(standard)


def test_a_second_interrupt_while_waiting_still_ends_the_children_first(tmp_path: Path) -> None:
    """E6 の後、子の終わりを待つ間に重ねて届いた中断でも、親は子を残して終わらない。"""
    process = _harness(tmp_path, "wait_for_stop")
    pids = {variant: _pid(tmp_path, variant) for variant in Variant}
    process.send_signal(signal.SIGTERM)
    process.send_signal(signal.SIGTERM)
    assert process.wait(60) == -signal.SIGTERM
    for pid in pids.values():
        assert not _alive(pid)


_MIXED = [(signal.SIGTERM, signal.SIGINT), (signal.SIGINT, signal.SIGTERM)]


@pytest.mark.parametrize("when", ["entering_handler", "before_stopping", "while_waiting"])
@pytest.mark.parametrize(("first", "second"), [(signal.SIGTERM, signal.SIGTERM), *_MIXED])
def test_a_second_interrupt_after_the_first_was_taken_ends_like_the_first(
    tmp_path: Path, first: signal.Signals, second: signal.Signals, when: str
) -> None:
    """E6・D26-5: 1 通目を扱い始めた後の 2 通目は、子の止め方と親の終わり方を変えない。

    上の試験は 2 通を外から続けて送るので、間の空き方が運しだいである。ここでは 2 通目を、親が
    決まった時点で自分に送る（`parallel_second_interrupt`）。待つ秒数は落ちたときの上限である。
    """
    process = _harness(tmp_path, when, str(int(first)), str(int(second)), module=_SECOND_INTERRUPT)
    pids = {variant: _pid(tmp_path, variant) for variant in Variant}
    try:
        process.send_signal(first)
        assert process.wait(60) == -first
        for pid in pids.values():
            assert not _alive(pid)
    finally:
        if process.poll() is None:  # 落ちたときに親を残さない（子は境目で終わる）
            process.kill()
            process.wait()


@pytest.mark.parametrize("when", ["before_handler", "during_launch"])
@pytest.mark.parametrize(("first", "second"), _MIXED)
def test_two_interrupts_taken_together_end_like_the_one_that_arrived_first(
    tmp_path: Path, first: signal.Signals, second: signal.Signals, when: str
) -> None:
    """D26-5: 受け手が動く前や子の起動中に 2 通そろっても、親に届いた順で最初の終わり方になる。

    送る側も親自身で、1 通目が届いてから 2 通目を送る（`parallel_second_interrupt`）。子が実行中の
    印のロックを引き継いでいるので、ロックが取れれば子は残っていない。
    """
    process = _spawn_parent(tmp_path, _SECOND_INTERRUPT, when, str(int(first)), str(int(second)))
    try:
        assert process.wait(120) == -first
        with execution_lock(tmp_path / "lock"):
            pass
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def _ends_by_itself(tmp_path: Path, *arguments: str) -> int:
    """自分に合図を送る親の終了コード。子が残っていないこと（ロックが取れること）も確かめる。"""
    process = _spawn_parent(tmp_path, _SECOND_INTERRUPT, *arguments)
    try:
        code = process.wait(120)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    with execution_lock(tmp_path / "lock"):
        pass
    return code


@pytest.mark.parametrize("sigint", ["ignored", "handled"])
@pytest.mark.parametrize("launching", list(Variant))
def test_a_sigint_that_does_not_interrupt_does_not_hide_a_sigterm_during_a_launch(
    tmp_path: Path, launching: Variant, sigint: str
) -> None:
    """S1a + E6: 子の起動中に、中断にならない `SIGINT` が先に届いても、続く `SIGTERM` で終わる。"""
    signums = (str(int(signal.SIGINT)), str(int(signal.SIGTERM)))
    code = _ends_by_itself(tmp_path, f"launching_{launching.value}", *signums, sigint)
    assert code == -signal.SIGTERM


@pytest.mark.parametrize(
    ("when", "first", "second"),
    [
        *(("cleaning_up", *pair) for pair in _MIXED),
        ("handing_back", signal.SIGINT, signal.SIGTERM),
        ("leaving", signal.SIGTERM, signal.SIGINT),
    ],
)
def test_two_interrupts_during_the_cleanup_end_like_the_one_that_arrived_first(
    tmp_path: Path, when: str, first: signal.Signals, second: signal.Signals
) -> None:
    """D26-5: 片付けの途中で 2 通が重なっても、親に届いた順で最初の終わり方になる。"""
    assert _ends_by_itself(tmp_path, when, str(int(first)), str(int(second))) == -first


@pytest.mark.parametrize("ending", ["results", "failure", "interrupt"])
def test_nothing_is_left_in_the_parent_after_the_children_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """どの終わり方でも、受け手・合図の書き残し先・専用のスレッドが呼ぶ前の状態に戻る（D26-5）。"""
    opened: list[parallel_search._Arrivals] = []
    original = parallel_search._Arrivals.open

    def remember(self: parallel_search._Arrivals) -> None:
        opened.append(self)
        original(self)

    monkeypatch.setattr(parallel_search._Arrivals, "open", remember)

    def starter(
        context: SpawnContext, job: VariantJob, stop: Event, lock_fd: int | None
    ) -> tuple[SpawnProcess, Connection]:
        started = start_child(context, job, stop, lock_fd)
        if ending == "interrupt":
            signal.raise_signal(signal.SIGINT)
        return started

    work = {
        "results": parallel_jobs.return_value,
        "failure": parallel_jobs.raise_now,
        "interrupt": parallel_jobs.wait_for_stop,
    }[ending]
    handlers = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
    reader, writer = socket.socketpair()
    with reader, writer:
        writer.setblocking(False)
        outer = signal.set_wakeup_fd(writer.fileno())
        try:
            if ending == "interrupt":
                with pytest.raises(KeyboardInterrupt):
                    _run(_jobs(tmp_path, work, work), starter=starter)
            else:
                result, _, _ = _run(_jobs(tmp_path, work, work), starter=starter)
                assert (result is not None) == (ending == "results")
        finally:
            left = signal.set_wakeup_fd(outer)
        assert left == writer.fileno()
    assert {signum: signal.getsignal(signum) for signum in handlers} == handlers
    (arrivals,) = opened
    assert not arrivals._receiver.is_alive()
    assert arrivals.reader.fileno() == arrivals._writer.fileno() == -1


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_an_interrupt_right_after_the_children_finished_ends_like_that_interrupt(
    tmp_path: Path, signum: signal.Signals
) -> None:
    """子がすべて終わった直後の中断も、その中断の終わり方になる（終了コード 1 にならない）。"""
    process = _spawn_parent(tmp_path, _SECOND_INTERRUPT, "children_finished", str(int(signum)), "0")
    assert process.wait(120) == -signum


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
@pytest.mark.parametrize("step", ["close", "take_late"])
def test_an_interrupt_during_the_cleanup_is_not_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signum: signal.Signals, step: str
) -> None:
    """片付けの最中に届いた中断は、消えずに、呼ぶ前の受け手へ 1 回だけ届く。"""
    original = getattr(parallel_search._Arrivals, step)

    def interrupted(self: parallel_search._Arrivals) -> object:
        signal.raise_signal(signum)
        return original(self)

    monkeypatch.setattr(parallel_search._Arrivals, step, interrupted)
    taken: list[int] = []
    previous = signal.signal(signum, lambda number, frame: taken.append(number))
    try:
        result, _, _ = _run(_jobs(tmp_path, parallel_jobs.return_value, parallel_jobs.return_value))
    finally:
        signal.signal(signum, previous)
    assert result is not None
    assert taken == [signum]


@pytest.mark.parametrize("sigint", ["ignored", "handled_without_interrupting"])
def test_a_sigint_that_does_not_interrupt_does_not_hide_a_sigterm_during_the_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sigint: str
) -> None:
    """呼ぶ前の設定では中断にならない `SIGINT` が先に届いても、続く `SIGTERM` は消えない。

    2 通とも、合図の書き残しを外した後（覚えるだけの受け手しか残っていない間）に届ける。
    """
    original = parallel_search._Arrivals.close

    def interrupted_twice(self: parallel_search._Arrivals) -> None:
        original(self)
        signal.raise_signal(signal.SIGINT)
        signal.raise_signal(signal.SIGTERM)

    monkeypatch.setattr(parallel_search._Arrivals, "close", interrupted_twice)
    taken: list[int] = []

    def take(signum: int, frame: object) -> None:
        taken.append(signum)

    previous_int = signal.signal(signal.SIGINT, signal.SIG_IGN if sigint == "ignored" else take)
    previous_term = signal.signal(signal.SIGTERM, take)
    try:
        result, _, _ = _run(_jobs(tmp_path, parallel_jobs.return_value, parallel_jobs.return_value))
    finally:
        signal.signal(signal.SIGTERM, previous_term)
        signal.signal(signal.SIGINT, previous_int)
    assert result is not None
    ignored = [signal.SIGTERM]
    assert taken == (ignored if sigint == "ignored" else [signal.SIGINT, *ignored])


def test_a_call_from_another_thread_is_refused_before_anything_is_changed(tmp_path: Path) -> None:
    """受け手は主スレッドでしか差し替えられない。ほかのスレッドからは何も変えずに断る。"""
    raised: list[BaseException] = []

    def call() -> None:
        try:
            _run(_jobs(tmp_path, parallel_jobs.return_value, parallel_jobs.return_value))
        except ValueError as exc:
            raised.append(exc)

    handlers = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
    caller = threading.Thread(target=call)
    caller.start()
    caller.join()
    (error,) = raised
    assert "main thread" in str(error)
    assert {signum: signal.getsignal(signum) for signum in handlers} == handlers
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("launching", list(Variant))
def test_a_callers_handler_that_does_not_interrupt_keeps_the_children_running(
    tmp_path: Path, launching: Variant
) -> None:
    """呼ぶ前の `SIGINT` の受け手が中断しないものなら、受け手を 1 回呼ぶだけで、子を止めない。"""
    taken: list[int] = []

    def starter(
        context: SpawnContext, job: VariantJob, stop: Event, lock_fd: int | None
    ) -> tuple[SpawnProcess, Connection]:
        started = start_child(context, job, stop, lock_fd)
        if job.variant is launching:
            signal.raise_signal(signal.SIGINT)
        return started

    previous = signal.signal(signal.SIGINT, lambda signum, frame: taken.append(signum))
    try:
        result, _, _ = _run(
            _jobs(tmp_path, parallel_jobs.return_value, parallel_jobs.return_value),
            starter=starter,
        )
    finally:
        signal.signal(signal.SIGINT, previous)
    assert result == Paired(standard="standard-result", candidate="candidate-result")
    assert taken == [signal.SIGINT]


def test_children_stop_at_a_boundary_when_the_parent_is_killed(tmp_path: Path) -> None:
    """子の表の K2 + F3: 親が強制終了されたら、子は次の境目で何も返さずに終わる。"""
    process = _harness(tmp_path, "wait_for_stop")
    pids = {variant: _pid(tmp_path, variant) for variant in Variant}
    process.send_signal(signal.SIGKILL)
    process.wait(60)
    _wait_gone(pids)
    with execution_lock(tmp_path / "lock"):
        pass


def test_the_lock_stays_until_the_orphaned_children_end(tmp_path: Path) -> None:
    """仮置き 11: 親が強制終了された後も、子が残る間は同じ版の実行を拒否する。"""
    process = _harness(tmp_path, "ignore_stop_and_return")
    pids = {variant: _pid(tmp_path, variant) for variant in Variant}
    process.send_signal(signal.SIGKILL)
    process.wait(60)
    if any(_alive(pid) for pid in pids.values()):
        with pytest.raises(ExecutionLocked):
            with execution_lock(tmp_path / "lock"):
                pass
    _wait_gone(pids)
    with execution_lock(tmp_path / "lock"):
        pass
