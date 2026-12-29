"""中断の途中に 2 通目の中断の合図を必ず入れる親（重ねた中断のテストのツール。
D26 §3.4 の E6、D26-5）。

使い方::

    python -m tests.fixtures.evaluation.parallel_second_interrupt \\
        <作業ディレクトリ> <時点> <1 通目> <2 通目> [<呼ぶ前の SIGINT の扱い>]

外から続けて送ると、間の空き方が機械の忙しさで変わり、OS が届く前に順番を入れ替えることもある。
そこで、2 通目は親が決まった時点で自分に送り、1 通目が先に届いたことを次の形で確かめてある。

1 通目をテストが外から送る時点（1 通目の扱いが始まってから 2 通目を送る）:

- ``entering_handler``: 1 通目の受け手の中（受け手を差し替える前）。
- ``before_stopping``: 中断の例外を受けた直後（子へ中断を送る前）。
- ``while_waiting``: 子へ中断を送った後、子の終わりを待つところ。別のスレッドが受ける。

2 通とも親が自分に送る時点:

- ``before_handler``: 子を待つところで、受け手が動く前に 2 通そろう。1 本の別のスレッドが、自分への
  合図を続けて 2 回受ける（自分への合図は、送る呼び出しから戻る前に届く）。
- ``during_launch``: 2 つ目の子を起こした後、管理表に載せる前。1 通目が届いたと書き残されたことを
  見てから 2 通目を送り、それも見てから起動を終える。計算のライブラリのスレッドは合図を保留した
  まま作り、代わりに受けて順番を残すことが無いようにする。
- ``launching_standard``・``launching_candidate``: その組の子を起こした後、管理表に載せる前。
  送り方は ``during_launch`` と同じ。子はすぐに結果を返す。
- ``cleaning_up``: 子がすべて終わった後の片付けの中（合図を覚えるだけの受け手の間）。受け手が
  動く前に 2 通そろう。子はすぐに結果を返す。
- ``handing_back``: 1 通目は ``cleaning_up`` と同じ所、2 通目は、受け手を呼び出し元のものへ戻す途中
  （1 通目を出し直した後、合図の書き残しをやめる直前）。1 通目が `SIGINT` のときに使う。
- ``leaving``: 1 通目は ``cleaning_up`` と同じ所、2 通目は `SIGINT` の受け手を戻した直後。1 通目が
  `SIGTERM` のときに使う。1 通目が正しく出し直されれば親はそこで終わり、2 通目は送られない
  （送られれば、`SIGINT` に追い越されたということ）。

呼ぶ前の `SIGINT` の扱いは、``ignored``（無視）か ``handled``（中断しない受け手）。省けば Python の
既定のまま。

1 通だけを親が自分に送る時点（2 通目は使わない。子はすぐに結果を返す）:

- ``children_finished``: 子がすべて終わった後、中断を覚えるだけの受け手に替える直前。
"""

from __future__ import annotations

import signal

_INTERRUPTS = {signal.SIGINT, signal.SIGTERM}
if __name__ == "__main__":
    # ライブラリのスレッドは、作られた時点の保留を受け継ぐ（下の読み込みの後に主スレッドだけ外す）。
    signal.pthread_sigmask(signal.SIG_BLOCK, _INTERRUPTS)

import ctypes  # noqa: E402
import functools  # noqa: E402
import os  # noqa: E402
import socket  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from collections.abc import Callable  # noqa: E402
from multiprocessing.connection import Connection  # noqa: E402
from multiprocessing.context import SpawnContext, SpawnProcess  # noqa: E402
from multiprocessing.synchronize import Event  # noqa: E402
from typing import Any  # noqa: E402

from odyssey_fx.app import parallel_search  # noqa: E402
from odyssey_fx.evaluation.domain.variant import Variant  # noqa: E402
from tests.fixtures.evaluation import parallel_harness  # noqa: E402


def _other_thread(*signums: int) -> Callable[[], None]:
    """合図を順に受ける別のスレッドを立てておき、受けさせる関数を返す。

    スレッドは作られた時点の合図の保留を受け継ぐので、親が中断の扱いに入る前に作る。合図の間に主
    スレッドの受け手が動かないように、GIL を手放さない呼び出し（`PyDLL`）で送る。
    """
    sys.setswitchinterval(1000)
    send = ctypes.PyDLL(None)["raise"]
    trigger = threading.Event()

    def take() -> None:
        trigger.wait()
        for signum in signums:
            send(signum)

    helper = threading.Thread(target=take, daemon=True)
    helper.start()

    def deliver() -> None:
        trigger.set()
        helper.join()
        for _ in range(1000):  # 主スレッドが合図を確かめる時点を必ず通る
            pass

    return deliver


def _before(target: Any, name: str, action: Callable[[], None]) -> None:
    """`target.name` が最初に呼ばれたとき、その前に `action` を 1 回だけ行う。"""
    original = getattr(target, name)
    done: list[bool] = []

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if not done:
            done.append(True)
            action()
        return original(*args, **kwargs)

    setattr(target, name, wrapper)


def _after(target: Any, name: str, action: Callable[[], None]) -> None:
    """`target.name` が呼ばれたとき、その後に `action` を行う（1 回だけ呼ばれるものに使う）。"""
    original = getattr(target, name)

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        action()
        return result

    setattr(target, name, wrapper)


def _interrupted_launch(
    launching: Variant, first: int, second: int
) -> parallel_search.ChildStarter:
    created: list[parallel_search._Arrivals] = []
    opened = parallel_search._Arrivals.open

    def remember(self: parallel_search._Arrivals) -> None:
        created.append(self)
        opened(self)

    parallel_search._Arrivals.open = remember  # type: ignore[method-assign]

    def recorded(signum: int) -> bool:
        try:
            return signum in created[0].reader.recv(4096, socket.MSG_PEEK)
        except BlockingIOError:
            return False

    def starter(
        context: SpawnContext, job: parallel_search.VariantJob, stop: Event, lock_fd: int | None
    ) -> tuple[SpawnProcess, Connection]:
        started = parallel_search.start_child(context, job, stop, lock_fd)
        if job.variant is launching:
            for signum in (first, second):
                os.kill(os.getpid(), signum)
                # 専用のスレッドが無ければ書き残されない。そのときは待つのをやめ、テストを落とす。
                deadline = time.monotonic() + 30
                while not recorded(signum) and time.monotonic() < deadline:
                    time.sleep(0.001)
        return started

    return starter


def main() -> int:
    directory, when = sys.argv[1], sys.argv[2]
    work = "wait_for_stop"
    first, second = int(sys.argv[3]), int(sys.argv[4])
    if len(sys.argv) > 5:
        handlers: dict[str, Any] = {
            "ignored": signal.SIG_IGN,
            "handled": lambda signum, frame: None,
        }
        signal.signal(signal.SIGINT, handlers[sys.argv[5]])
    if when == "entering_handler":
        _before(parallel_search, "_hold_further_interrupts", lambda: signal.raise_signal(second))
    elif when == "before_stopping":
        _before(parallel_search, "_end_on_interrupt", lambda: signal.raise_signal(second))
    elif when == "while_waiting":
        _before(parallel_search._Parent, "_close_and_join", _other_thread(second))
    elif when == "before_handler":
        _before(parallel_search._Parent, "wait", _other_thread(first, second))
    elif when == "during_launch":
        parallel_harness.run_variant_jobs = functools.partial(  # type: ignore[attr-defined]
            parallel_search.run_variant_jobs,
            starter=_interrupted_launch(Variant.CANDIDATE, first, second),
        )
    elif when in ("launching_standard", "launching_candidate"):
        work = "return_value"
        launching = Variant(when.removeprefix("launching_"))
        parallel_harness.run_variant_jobs = functools.partial(  # type: ignore[attr-defined]
            parallel_search.run_variant_jobs, starter=_interrupted_launch(launching, first, second)
        )
    elif when == "cleaning_up":
        work = "return_value"
        _after(parallel_search._Arrivals, "close", _other_thread(first, second))
    elif when == "handing_back":
        work = "return_value"
        _after(parallel_search._Arrivals, "close", lambda: signal.raise_signal(first))
        _before(parallel_search._Arrivals, "stop_recording", lambda: signal.raise_signal(second))
    elif when == "leaving":
        work = "return_value"
        _after(parallel_search._Arrivals, "close", lambda: signal.raise_signal(first))
        _before(parallel_search._Arrivals, "take_late", lambda: signal.raise_signal(second))
    elif when == "children_finished":
        work = "return_value"
        _before(parallel_search._Arrivals, "defer", lambda: signal.raise_signal(first))
    else:
        raise ValueError(f"unknown moment: {when}")
    sys.argv = [sys.argv[0], directory, work]
    return parallel_harness.main()


if __name__ == "__main__":
    signal.pthread_sigmask(signal.SIG_UNBLOCK, _INTERRUPTS)
    sys.exit(main())
