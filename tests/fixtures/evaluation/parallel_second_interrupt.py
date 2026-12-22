"""中断の途中に 2 通目の中断の合図を必ず入れる親（重ねた中断の試験の道具。D26 §3.4 の E6）。

使い方::

    python -m tests.fixtures.evaluation.parallel_second_interrupt <作業ディレクトリ> <時点> <合図>

1 通目の合図は試験が外から送る。2 通目は、親が中断の扱いに入った後の決まった時点で、親が自分に
送る（外から続けて送ると、間の空き方が機械の忙しさで変わり、起き方が毎回同じにならない）。

- ``before_stopping``: 中断の例外を受けた直後（子へ中断を送る前）。
- ``while_waiting``: 子へ中断を送った後、子の終わりを待つところ。主スレッドではない別のスレッドが
  合図を受ける（合図の保留は呼んだスレッドにしか効かないので、OS は別のスレッドへ届けうる）。
"""

from __future__ import annotations

import signal
import sys
import threading
from collections.abc import Callable

from odyssey_fx.app import parallel_search
from tests.fixtures.evaluation import parallel_harness


def _other_thread(signum: int) -> Callable[[], None]:
    """合図を受ける別のスレッドを立てておき、受けさせる関数を返す。

    スレッドは作られた時点の合図の保留を受け継ぐので、親が中断の扱いに入る前（本物の親で、計算の
    ライブラリがスレッドを立てるのと同じ時点）に作る。
    """
    trigger = threading.Event()

    def take() -> None:
        trigger.wait()
        # 自分のスレッドへの合図は、`pthread_kill` から戻る前に届く。
        signal.pthread_kill(threading.get_ident(), signum)

    helper = threading.Thread(target=take, daemon=True)
    helper.start()

    def deliver() -> None:
        trigger.set()
        helper.join()
        for _ in range(1000):  # 主スレッドが合図を確かめる時点を必ず通る
            pass

    return deliver


def main() -> int:
    directory, when, second = sys.argv[1], sys.argv[2], int(sys.argv[3])
    if when == "before_stopping":
        end_on_interrupt = parallel_search._end_on_interrupt

        def interrupted_again(
            parent: parallel_search._Parent,
            stopped: parallel_search._Interrupted | KeyboardInterrupt,
        ) -> None:
            signal.raise_signal(second)
            end_on_interrupt(parent, stopped)

        parallel_search._end_on_interrupt = interrupted_again
    elif when == "while_waiting":
        deliver = _other_thread(second)
        close_and_join = parallel_search._Parent._close_and_join

        def interrupted_while_joining(self: parallel_search._Parent) -> None:
            deliver()
            close_and_join(self)

        parallel_search._Parent._close_and_join = interrupted_while_joining  # type: ignore[method-assign]
    else:
        raise ValueError(f"unknown moment: {when}")
    sys.argv = [sys.argv[0], directory, "wait_for_stop"]
    return parallel_harness.main()


if __name__ == "__main__":
    sys.exit(main())
