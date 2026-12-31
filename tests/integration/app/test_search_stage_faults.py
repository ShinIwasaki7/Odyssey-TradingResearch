"""計算の段の途中で止まった探索の実験の、終わり方と再実行（人工データ。D68 第4.1節の表）。

場面は `test_search_parallel_variants.py` と同じ T02 の人工データの作業場（研究ポリシー版 5 の形。
2 fold・経路あり。両方の組を計算する比較の基準の版。標準の組が満たさず、候補の組を計算しない版も
2 か所で止める）。並列の実行を、段ごとに決まった時点で止める（ツールは
`tests/fixtures/evaluation/search_faults.py`）: 子の例外・子が消えた・子を起こせない・親の書き込みの
失敗・判定の材料を読めない・Ctrl-C・終了の合図・親だけの強制終了。

どの場面でも確かめること:

- 終了コード。結末記録が無く、試行台帳は始めの行だけ。選定記録の数が、止まった段のとおり。
- 子が残らない。親だけが強制終了されたときは、子が次の境目で止まるまで、同じ版の再実行を断る。
- 同じ版の再実行が、済んだ計算を使い回して、何も起きなかった実行と同じ計算の結果に着く。例外は、
  バックテスト 1 本の成果物を書いている途中の中断で、書きかけのフォルダをどけるまで再実行を断る。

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
#: 再実行も並列にする場面（段ごとに 1 つ。残りの場面の再実行は順番）。
RERUN_IN_PARALLEL: Final = frozenset(
    {("training", "candidate"), ("validation", "standard"), ("path", "candidate")}
)
#: 組ごとの、単位の結果・選定・経路の区間の結果。
type _Computed = dict[
    Variant,
    tuple[dict[TrialUnitKey, object], dict[int, FoldSelection], dict[int, object]],
]


@pytest.fixture(scope="module")
def v5(tmp_path_factory: pytest.TempPathFactory) -> _Workspace:
    return _workspace(tmp_path_factory.mktemp("stage-faults"), policy_version=5, both=True)


@pytest.fixture(scope="module")
def below(tmp_path_factory: pytest.TempPathFactory) -> _Workspace:
    """標準の組が満たさないので、候補の組を計算しない版。"""
    return _workspace(tmp_path_factory.mktemp("stage-faults-below"), policy_version=5, both=False)


def _finished(setup: _Workspace) -> _Computed:
    """何も起きなかった順番の実行の、計算の結果。"""
    out = setup.root / "out-undisturbed"
    setup.ledger.write_bytes(b"")
    code, output = _run(setup, out, "serial")
    assert code == 0, output
    return _computed(setup, out)


@pytest.fixture(scope="module")
def undisturbed(v5: _Workspace) -> _Computed:
    return _finished(v5)


@pytest.fixture(scope="module")
def undisturbed_below(below: _Workspace) -> _Computed:
    return _finished(below)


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
    setup: _Workspace,
    out: Path,
    undisturbed: _Computed,
    monkeypatch: pytest.MonkeyPatch,
    mode: str = "serial",
) -> None:
    """同じ版の再実行は、済んだ計算を使い回し、何も起きなかった実行と同じ結果に着く。"""
    kept = {path.parent.name for path in out.glob("runs/*/result.json")}
    before = _ledger_events(setup)
    monkeypatch.undo()
    search_faults.install(monkeypatch, None, nonce="cd")
    code, output = _run(setup, out, mode)
    assert code == 0, output
    assert ("2 つの子プロセスで並列に実行する" in output) is (mode == "parallel")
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
        *before,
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
    mode = "parallel" if (place, variant) in RERUN_IN_PARALLEL else "serial"
    _assert_rerun_finishes(v5, out, undisturbed, monkeypatch, mode)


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
    _run_interrupted_parent(v5, out, place, how)
    if how == "SIGKILL" and place in ("training", "path"):  # 子は次の境目まで残る
        before = v5.ledger.read_bytes()
        code, output = _run(v5, out, "parallel")
        assert code == 10, output
        assert v5.ledger.read_bytes() == before
    _wait_unlocked(v5.directory(out))
    _assert_interrupted(v5, out, selected)
    _assert_rerun_finishes(v5, out, undisturbed, monkeypatch)


@pytest.mark.parametrize(
    ("place", "how"),
    [("judgement", "raise"), ("judgement", "SIGKILL"), ("outcome", "SIGTERM")],
)
def test_a_version_that_skips_the_candidate_is_finished_by_a_rerun(
    below: _Workspace,
    undisturbed_below: _Computed,
    monkeypatch: pytest.MonkeyPatch,
    place: str,
    how: str,
) -> None:
    """候補の組へ進まないことは記録に残さないので、再実行が、残った計算から同じ判定にもう一度着く。"""
    assert undisturbed_below[Variant.CANDIDATE] == ({}, {}, {})
    out = below.root / f"out-{place}-{how}"
    below.ledger.write_bytes(b"")
    if how == "raise":
        search_faults.install(monkeypatch, search_faults.Fault(place, "standard", how))
        with pytest.raises(OSError, match="injected failure"):
            _run(below, out, "parallel")
    else:
        _run_interrupted_parent(below, out, place, how)
        _wait_unlocked(below.directory(out))
    _assert_interrupted(below, out, (2, 0))
    _assert_rerun_finishes(below, out, undisturbed_below, monkeypatch)


@pytest.mark.parametrize(
    ("stage", "selected", "refusal", "restarted"),
    [
        # 単位の成果物は、始めの行を書く前に確かめる（D09 第10.5節）。
        ("training", (0, 0), 5, []),
        # 経路の区間は、その区間へ着いた時に確かめる（D13 第4.7節）。始めの行が 1 つ増える。
        ("path", (2, 0), 1, [TrialLedgerEvent.STARTED]),
    ],
)
def test_an_interrupt_while_a_backtest_is_written_needs_the_leftover_moved_away(
    v5: _Workspace,
    undisturbed: _Computed,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    selected: tuple[int, int],
    refusal: int,
    restarted: list[TrialLedgerEvent],
) -> None:
    """書きかけの成果物が残り、再実行は、人がそのフォルダをどけるまで断る（D68 第4.1節の注記）。"""
    out = v5.root / f"out-writing-{stage}"
    v5.ledger.write_bytes(b"")
    _run_interrupted_parent(v5, out, f"writing {stage}", "SIGINT")
    _wait_unlocked(v5.directory(out))
    _assert_interrupted(v5, out, selected)
    leftover = [
        path
        for path in out.glob("runs/*")
        if path.name != "experiments" and not (path / "manifest.json").exists()
    ]
    assert len(leftover) == 1 and any(leftover[0].iterdir())
    for mode, nonce in (("serial", "bc"), ("parallel", "de")):
        search_faults.install(monkeypatch, None, nonce=nonce)
        before = _ledger_events(v5)
        code, output = _run(v5, out, mode)
        assert code == refusal, output
        assert leftover[0].name in output and "cannot be reused" in output
        assert _ledger_events(v5) == [*before, *restarted]
    leftover[0].rename(v5.root / f"moved-{stage}")
    _assert_rerun_finishes(v5, out, undisturbed, monkeypatch)


def _run_interrupted_parent(setup: _Workspace, out: Path, place: str, how: str) -> None:
    """別のプロセスで並列に実行し、`place` で親へ合図を届ける。親がその合図で終わるのを待つ。"""
    fault = json.dumps(dataclasses.asdict(search_faults.Fault(place, "standard", how)))
    # 部品の名前は途中で組み立てずに書く（変更の範囲でテストを選ぶ仕組みがつなぐ。D52 第4.10.3節）。
    parent = subprocess.run(
        [sys.executable, "-m", "tests.fixtures.evaluation.search_faults", fault]
        + _run_argv(setup, out, "parallel"),
        cwd=REPO,
        env={**os.environ, "PYTHONPATH": str(REPO)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=300,
    )
    assert parent.returncode == -signal.Signals[how]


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
