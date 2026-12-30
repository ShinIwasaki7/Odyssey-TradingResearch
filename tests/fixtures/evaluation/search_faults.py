"""探索の実験の親と子の、決まった時点で失敗・中断を起こすテストの部品（D68 第4.1節の表）。

故障は `Fault`（所・組・起こし方）で表す。子で起こす物は、親が環境変数に書いた故障を、子の仕事の入口
（`stage_work`。`composition.search_stage_work` と差し替える）が読んで起こす。

所:

- ``training``・``validation``・``path``: 子が最初の単位（区間）を終えた後の境目。選定の区間の
  段では、期間 0 を受け持つ子だけで起こす。
- ``writing training``・``writing path``: 同じ子が、最初のバックテストの成果物を書いている途中
  （判断履歴の表は書いてあり、``manifest.json`` と ``result.json`` はまだ無い）。
- 上の 2 つで ``SIGINT``・``SIGTERM`` を届けるときは、同じ段のもう 1 つの子を、最初の単位の前で
  待たせる。待たせないと、その子も成果物を書いている途中で止まることがあり、書きかけのフォルダの数が
  実行のたびに変わる。
- ``launch training``・``launch confirmation``: その段の 2 つ目の子を起こす時。
- ``selection``: 期間 1 の選定記録を書く前（期間 0 の分は書いてある）。
- ``judgement``: 組の判定の材料を読む時。
- ``outcome``: 結末記録を書く前（計算する組の計算と判定は終わっている。組は見ない）。

起こし方は、``raise``（例外）・``vanish``（結果も例外も返さずに終わる。子だけ）か、親に届ける合図の
名前（``SIGINT``・``SIGTERM``・``SIGKILL``）。``failed check`` は故障ではなく、選定の区間のバック
テストを全部「事後検査に合格しなかった」にする（選べる設定が 1 つも無くなる）。

親を別のプロセスで実行する使い方（親が合図で終わる場合）::

    python -m tests.fixtures.evaluation.search_faults <故障の JSON> <odyssey-fx の引数>...
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Final

import pytest

from odyssey_fx.app import composition, parallel_search
from odyssey_fx.app.cli.main import main
from odyssey_fx.app.parallel_search import ChildJob, loads, run_jobs, start_child
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemExperimentStore,
    FileSystemResultWriter,
)
from odyssey_fx.evaluation.application import search_execution
from odyssey_fx.evaluation.application.run_experiment import RunExperiment
from odyssey_fx.evaluation.application.search_stages import PathPart, TrainingPart
from odyssey_fx.evaluation.domain.research_policy import check_evaluation_rule
from odyssey_fx.evaluation.domain.variant import Variant

_VARIABLE: Final = "ODYSSEY_TEST_SEARCH_FAULT"
#: 親が強制終了された後、子が次の境目へ着くまでの秒（この間は、同じ版の再実行が断られる）。
ORPHANED_SECONDS: Final = 5.0
#: 親へ送った合図が、親から子へ届くのを待つ秒の上限（届けば、その場で終わる）。
INTERRUPT_SECONDS: Final = 30.0


@dataclass(frozen=True)
class Fault:
    """1 つの故障。`variant` は組の値（``standard``・``candidate``）。"""

    place: str
    variant: str
    how: str


def install(patch: pytest.MonkeyPatch, fault: Fault | None, nonce: str = "ab") -> None:
    """このプロセス（親）に故障を入れ、乱数と空きメモリを固定する。"""
    patch.setattr(secrets, "token_hex", lambda size: nonce * size)
    patch.setattr(parallel_search, "free_memory_bytes", lambda: 1 << 50)
    if fault is None:
        patch.delenv(_VARIABLE, raising=False)
        return
    patch.setenv(_VARIABLE, json.dumps(asdict(fault)))
    patch.setattr(composition, "search_stage_work", stage_work)
    if fault.how == "failed check":
        patch.setattr(search_execution, "check_evaluation_rule", _failing_check)
    elif fault.place == "selection":
        _before(
            patch,
            FileSystemExperimentStore,
            "write_selection",
            lambda variant, selection: variant.value == fault.variant and selection.fold_index == 1,
            fault.how,
        )
    elif fault.place == "judgement":
        _before(
            patch,
            RunExperiment,
            "_judged_path",
            lambda prepared, run: run.path.ends[0].key.variant.value == fault.variant,
            fault.how,
        )
    elif fault.place == "outcome":
        _before(patch, FileSystemExperimentStore, "write_outcome", lambda outcome: True, fault.how)
    elif fault.place.startswith("launch"):
        _failing_launch(patch, fault)


def _failing_check(expected: int, observed: int) -> Any:
    return check_evaluation_rule(expected, observed + 1)


def _act(how: str, pid: int) -> None:
    if how == "raise":
        raise OSError("injected failure (test)")
    if how == "vanish":
        os._exit(3)
    os.kill(pid, signal.Signals[how])


def _before(
    patch: pytest.MonkeyPatch, owner: Any, name: str, when: Callable[..., bool], how: str
) -> None:
    """`owner.name` が `when` に当たる引数で呼ばれたら、その前に故障を起こす。"""
    original = getattr(owner, name)

    def wrapper(self: Any, *args: Any) -> Any:
        if when(*args):
            _act(how, os.getpid())
        return original(self, *args)

    patch.setattr(owner, name, wrapper)


def _failing_launch(patch: pytest.MonkeyPatch, fault: Fault) -> None:
    def launching(jobs: Sequence[ChildJob], **kwargs: Any) -> tuple[object, ...]:
        first = loads(jobs[0].payload)
        stage = "training" if isinstance(first.part, TrainingPart) else "confirmation"
        hit = fault.place == f"launch {stage}" and first.variant.value == fault.variant

        def starter(context: Any, job: ChildJob, stop: Any, lock_fd: int | None) -> Any:
            if hit and job is jobs[1]:
                raise OSError("injected launch failure (test)")
            return start_child(context, job, stop, lock_fd)

        return run_jobs(jobs, starter=starter, **kwargs)

    patch.setattr(composition, "run_jobs", launching)


def _waits_for_the_interrupt(fault: Fault, training: bool, stage: str | None) -> bool:
    """故障を起こす子と同じ段の、もう 1 つの子か（親へ `SIGINT`・`SIGTERM` を届けるときだけ）。"""
    struck = fault.place.removeprefix("writing ")
    if fault.how not in ("SIGINT", "SIGTERM") or stage == struck:
        return False
    return struck == "training" if training else struck in ("validation", "path")


def stage_work(payload: bytes, boundary: Callable[[], None]) -> object:
    """子の本物の仕事を、故障を入れて実行する。"""
    fault = Fault(**json.loads(os.environ[_VARIABLE]))
    if fault.how == "failed check":
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(search_execution, "check_evaluation_rule", _failing_check)
            return composition.search_stage_work(payload, boundary)
    given = loads(payload)
    part = given.part
    if isinstance(part, TrainingPart):
        stage = "training" if part.units[0].fold_index == 0 else None
    else:
        stage = "path" if isinstance(part, PathPart) else "validation"
    if given.variant is not Variant(fault.variant):
        return composition.search_stage_work(payload, boundary)
    if _waits_for_the_interrupt(fault, isinstance(part, TrainingPart), stage):

        def waiting() -> None:
            time.sleep(INTERRUPT_SECONDS)  # 親から届く合図で、ここで終わる
            boundary()

        return composition.search_stage_work(payload, waiting)
    if stage is None:
        return composition.search_stage_work(payload, boundary)

    def strike(*_: object) -> None:
        _act(fault.how, os.getppid())
        # 合図は親から子へも届く。届く前（親だけの強制終了では、次の境目まで）に仕事を進めない。
        time.sleep(ORPHANED_SECONDS if fault.how == "SIGKILL" else INTERRUPT_SECONDS)

    calls = 0

    def watched() -> None:
        nonlocal calls
        calls += 1  # 1 回目は最初の単位の前、2 回目は最初の単位の後
        if fault.place == stage and calls == 2:
            strike()
        boundary()

    with pytest.MonkeyPatch.context() as patch:
        if fault.place == f"writing {stage}":
            patch.setattr(FileSystemResultWriter, "write", strike)
        return composition.search_stage_work(payload, watched)


if __name__ == "__main__":
    # 子が名前で読み込めるように、`__main__` ではない方の関数を差し込む。
    from tests.fixtures.evaluation import search_faults

    # 裏で起動された親は、Ctrl-C を無視する設定を受け継ぐことがある。
    signal.signal(signal.SIGINT, signal.default_int_handler)
    with pytest.MonkeyPatch.context() as session:
        search_faults.install(session, search_faults.Fault(**json.loads(sys.argv[1])))
        sys.exit(main(sys.argv[2:]))
