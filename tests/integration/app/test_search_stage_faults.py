"""計算の段の途中で止まった探索の実験の、終わり方と再実行（人工データ。D68 第4.1節の表）。

場面は `test_search_parallel_variants.py` と同じ T02 の人工データの作業場（研究ポリシー版 5 の形。
2 fold・両組・経路あり）。並列の実行を、段ごとに決まった時点で止める（道具は
`tests/fixtures/evaluation/search_faults.py`）: 子の例外・子が消えた・子を起こせない・親の書き込みの
失敗・判定の材料を読めない・Ctrl-C・終了の合図・親だけの強制終了。

どの場面でも確かめること:

- 終了コード。結末記録が無く、試行台帳は始めの行だけ。選定記録の数が、止まった段のとおり。
- 子が残らない。親だけが強制終了されたときは、子が次の境目で止まるまで、同じ版の再実行を断る。
- 同じ版の再実行が、済んだ計算を使い回して、何も起きなかった実行と同じ計算の結果に着く。

人工データだけを使う（実価格・成績の値は確かめない。識別子・ダイジェスト・件数・構造だけを見る）。
"""

from __future__ import annotations

import dataclasses
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app.parallel_search import ExecutionLocked, execution_lock
from odyssey_fx.evaluation.adapters.fs_store import (
    read_experiment_outcome,
    read_path_records,
    read_selections,
    read_unit_records,
)
from odyssey_fx.evaluation.domain.search import FoldSelection, TrialLedgerEvent, TrialUnitKey
from odyssey_fx.evaluation.domain.variant import Variant
from tests.fixtures.evaluation import search_faults
from tests.integration.app.test_search_parallel_variants import (
    _ledger_events,
    _run,
    _run_argv,
    _selections,
    _Workspace,
    _workspace,
)

REPO: Final = Path(__file__).resolve().parents[3]
#: 組ごとの、単位の結果・選定・経路の区間の結果。
type _Computed = dict[
    Variant,
    tuple[dict[TrialUnitKey, object], dict[int, FoldSelection], dict[int, object]],
]


@pytest.fixture(scope="module")
def v5(tmp_path_factory: pytest.TempPathFactory) -> _Workspace:
    return _workspace(tmp_path_factory.mktemp("stage-faults"), policy_version=5)


@pytest.fixture(scope="module")
def undisturbed(v5: _Workspace) -> _Computed:
    """何も起きなかった順番の実行の、計算の結果。"""
    out = v5.root / "out-undisturbed"
    v5.ledger.write_bytes(b"")
    code, output = _run(v5, out, "serial")
    assert code == 0, output
    return _computed(v5, out)


def _computed(setup: _Workspace, out: Path) -> _Computed:
    """計算の結果（再実行で変わってよい、使い回しの印と実行の番号を除いた物）。"""
    directory = setup.directory(out)
    found: _Computed = {}
    for variant in Variant:
        _, runs = read_unit_records(directory, variant)
        _, ends = read_path_records(directory, variant)
        found[variant] = (
            {unit: (record.run_id, record.result_digest) for unit, record in runs.items()},
            read_selections(directory, variant),
            {key: (end.run_id, end.settled_equity) for key, end in ends.items()},
        )
    return found


def _assert_interrupted(setup: _Workspace, out: Path, selected: tuple[int, int]) -> None:
    """途中で止まった形: 結末記録が無く、台帳は始めの行だけ。`selected` は組ごとの選定記録の数。"""
    directory = setup.directory(out)
    assert read_experiment_outcome(directory) is None
    assert (directory / "search" / "ledger_execution.json").is_file()
    assert _ledger_events(setup) == [TrialLedgerEvent.STARTED]
    assert tuple(len(_selections(setup, out, variant)) for variant in Variant) == selected


def _assert_rerun_finishes(
    setup: _Workspace, out: Path, undisturbed: _Computed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同じ版の再実行は、済んだ計算を使い回し、何も起きなかった実行と同じ結果に着く。"""
    kept = {path.parent.name for path in out.glob("runs/*/result.json")}
    monkeypatch.undo()
    search_faults.install(monkeypatch, None, nonce="cd")
    code, output = _run(setup, out, "serial")
    assert code == 0, output
    assert _computed(setup, out) == undisturbed
    records = [
        record
        for variant in Variant
        for record in read_unit_records(setup.directory(out), variant)[1].values()
    ]
    assert {record.run_id.hex for record in records if record.run_reused} == {
        record.run_id.hex for record in records if record.run_id.hex in kept
    }
    assert _ledger_events(setup) == [
        TrialLedgerEvent.STARTED,
        TrialLedgerEvent.STARTED,
        TrialLedgerEvent.FINISHED,
    ]


@pytest.mark.parametrize(
    ("place", "variant", "how", "selected", "shown"),
    [
        ("training", "standard", "raise", (0, 0), "標準の組の設定を選ぶ区間（1 つ目）の子が例外"),
        ("training", "candidate", "vanish", (2, 0), "候補の組の設定を選ぶ区間（1 つ目）の子が結果"),
        ("launch training", "standard", "raise", (0, 0), "（2 つ目）の子を起動できなかった"),
        ("selection", "standard", "raise", (1, 0), "injected failure"),
        ("validation", "standard", "raise", (2, 0), "標準の組の検証の子が例外"),
        ("path", "candidate", "vanish", (2, 2), "候補の組の連続口座の検証経路の子が結果"),
        ("launch confirmation", "standard", "raise", (2, 0), "検証経路の子を起動できなかった"),
        ("judgement", "standard", "raise", (2, 0), "injected failure"),
        ("judgement", "candidate", "raise", (2, 2), "injected failure"),
    ],
)
def test_a_failure_in_any_stage_leaves_an_interrupted_execution_that_a_rerun_finishes(
    v5: _Workspace,
    undisturbed: _Computed,
    monkeypatch: pytest.MonkeyPatch,
    place: str,
    variant: str,
    how: str,
    selected: tuple[int, int],
    shown: str,
) -> None:
    out = v5.root / f"out-{place}-{variant}".replace(" ", "-")
    v5.ledger.write_bytes(b"")
    search_faults.install(monkeypatch, search_faults.Fault(place, variant, how))
    try:
        code, output = _run(v5, out, "parallel")
    except OSError as exc:  # コマンドが受けない例外は、そのままプロセスの終了コード 1 になる
        code, output = 1, str(exc)
    assert code == 1, output
    assert shown in output
    with execution_lock(v5.directory(out)):  # 子は残っていない
        pass
    _assert_interrupted(v5, out, selected)
    _assert_rerun_finishes(v5, out, undisturbed, monkeypatch)


@pytest.mark.parametrize(
    ("place", "how", "selected"),
    [
        ("training", "SIGTERM", (0, 0)),
        ("training", "SIGKILL", (0, 0)),
        ("selection", "SIGTERM", (1, 0)),
        ("selection", "SIGKILL", (1, 0)),
        ("validation", "SIGINT", (2, 0)),
        ("path", "SIGKILL", (2, 0)),
        ("judgement", "SIGINT", (2, 0)),
        ("judgement", "SIGKILL", (2, 0)),
        ("outcome", "SIGTERM", (2, 2)),
    ],
)
def test_an_interrupt_in_any_stage_ends_the_children_and_a_rerun_finishes(
    v5: _Workspace,
    undisturbed: _Computed,
    monkeypatch: pytest.MonkeyPatch,
    place: str,
    how: str,
    selected: tuple[int, int],
) -> None:
    """人間の中断と、親だけの強制終了。子が残る間は、同じ版の再実行を断る（終了コード 10）。"""
    out = v5.root / f"out-{place}-{how}"
    v5.ledger.write_bytes(b"")
    fault = json.dumps(dataclasses.asdict(search_faults.Fault(place, "standard", how)))
    # 部品の名前は途中で組み立てずに書く（変更の範囲でテストを選ぶ仕組みがつなぐ。D52 第4.10.3節）。
    parent = subprocess.run(
        [sys.executable, "-m", "tests.fixtures.evaluation.search_faults", fault]
        + _run_argv(v5, out, "parallel"),
        cwd=REPO,
        env={**os.environ, "PYTHONPATH": str(REPO)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=300,
    )
    assert parent.returncode == -signal.Signals[how]
    if how == "SIGKILL" and place in ("training", "path"):  # 子は次の境目まで残る
        before = v5.ledger.read_bytes()
        code, output = _run(v5, out, "parallel")
        assert code == 10, output
        assert v5.ledger.read_bytes() == before
    _wait_unlocked(v5.directory(out))
    _assert_interrupted(v5, out, selected)
    _assert_rerun_finishes(v5, out, undisturbed, monkeypatch)


def _wait_unlocked(directory: Path) -> None:
    """残った子が全部終わる（実行中の印のロックが取れる）まで待つ。"""
    deadline = time.monotonic() + 120
    while True:
        try:
            with execution_lock(directory):
                return
        except ExecutionLocked:
            assert time.monotonic() < deadline, "子が残っている"
            time.sleep(0.1)
