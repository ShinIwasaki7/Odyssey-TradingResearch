"""並列の実行の親を別プロセスで実行するテストのツール（親が合図を受ける場合。D26 §3.4 の E6・F3）。

使い方::

    python -m tests.fixtures.evaluation.parallel_harness <作業ディレクトリ> <仕事> \\
        [<2 つ目の仕事> [<眠る秒数>]]

2 つの子に仕事（`parallel_jobs` の関数名）を実行する。2 つ目の仕事を渡せば、2 つ目の子だけ
それを実行する。子の PID は ``<作業ディレクトリ>/<仕事の名前>.pid`` に書かれる。親は
``<作業ディレクトリ>/lock/`` の実行中の印のロックを取り、子へ引き継ぐ。終わり方は終了コードで
分かる（合図で終われば負の値）。
"""

from __future__ import annotations

import sys
from pathlib import Path

from odyssey_fx.app.parallel_search import (
    ChildJob,
    dumps,
    execution_lock,
    run_jobs,
)
from tests.fixtures.evaluation import parallel_jobs
from tests.fixtures.evaluation.parallel_jobs import FIRST, SECOND


def main() -> int:
    directory = Path(sys.argv[1])
    work = getattr(parallel_jobs, sys.argv[2])
    second = getattr(parallel_jobs, sys.argv[3]) if len(sys.argv) > 3 else work
    jobs = [
        ChildJob(
            label=name,
            work=job,
            payload=dumps(
                {
                    "pid_file": str(directory / f"{name}.pid"),
                    "value": name,
                    "delay": float(sys.argv[4]) if len(sys.argv) > 4 else 4.0,
                    "timeout": 60,
                }
            ),
        )
        for name, job in ((FIRST, work), (SECOND, second))
    ]
    with execution_lock(directory / "lock") as lock:
        run_jobs(jobs, lock=lock, notify=lambda text: print(text, flush=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
