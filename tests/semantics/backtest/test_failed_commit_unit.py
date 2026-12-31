"""確定単位の検査に落ちた run の失敗診断（D06 §4.4）。

エンジンの確定単位の関数を差し替えて、決めた単位だけ検査に落とす（値はすべて人工）。

- 例外は今までどおりそのまま届き、結果・run manifest・判断履歴は書かれない。
- 直前の台帳（1つ前の確定単位まで）と失敗の理由が、診断に残る。
- 確定単位の外の例外と、不変条件の違反でない例外では、何も書かない。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.backtest.application import run_backtest
from odyssey_fx.backtest.domain.account import AccountLedger
from odyssey_fx.backtest.domain.orders import OrderStatus
from odyssey_fx.backtest.domain.policies import RunConfig
from odyssey_fx.backtest.engine import loop
from odyssey_fx.backtest.engine.loop import BacktestEngine
from odyssey_fx.backtest.trace.failed_unit import CommitUnit, FailedRunDiagnostics
from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.reason import ReasonCode
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.adapters.fs_store import (
    FAILED_UNIT_FILE,
    FileSystemResultRepository,
    FileSystemResultWriter,
)
from odyssey_fx.evaluation.application.ports import ManifestReadFailure, ResultReadFailure
from odyssey_fx.marketdata.domain.access import AccessClass
from odyssey_fx.marketdata.domain.final_grant import GrantedRead
from odyssey_fx.marketdata.domain.snapshot import PartitionId
from odyssey_fx.strategy.records.payloads import ClosePosition
from tests.fixtures.backtest.harness import EXECUTION_POLICY, RunSetup, build_run
from tests.fixtures.backtest.paths import (
    DECISION_TIME,
    QUIET_BAR,
    RUN_INTERVAL,
    STOP_LOSS_BAR,
    execution_bars,
    signal_bars,
)
from tests.semantics.backtest.test_close_order_and_take_profit_timing import _Adding, _after_fill

_BROKEN = "the balance does not match the fills (artificial)"
_NOON = UtcTime.from_components(2026, 1, 6, 12, 0)


@pytest.fixture(autouse=True)
def open_period(monkeypatch: pytest.MonkeyPatch) -> None:
    """人工の足は 2026 年の日付なので、封印の期間の始まりを後ろへずらし、全部書く側を見る。"""
    monkeypatch.setattr(run_backtest, "SEALED_RESEARCH_UNTIL", UtcTime.from_components(2027, 1, 1))


def _stop_loss() -> RunSetup:
    """エントリーして損切りに届く run（T01 の経路2）。"""
    return build_run(
        signal_bars=signal_bars(),
        execution_bars=execution_bars(conflict=STOP_LOSS_BAR),
        run_interval=RUN_INTERVAL,
    )


def _strategy_close() -> RunSetup:
    """約定後の受付（rank 13）で決済を出し、次の始値で約定する run。"""
    setup = build_run(
        signal_bars=signal_bars(),
        execution_bars=execution_bars(conflict=QUIET_BAR),
        run_interval=Interval(start=DECISION_TIME, end=_NOON),
    )
    setup.use_case._runtime = _Adding(setup.use_case._runtime, ClosePosition(), _after_fill)
    return setup


def _data_error() -> RunSetup:
    """候補の足が来ずに実行失敗となり、未約定注文を取り消す run（D06 §10.4）。"""
    full = execution_bars()
    return build_run(
        signal_bars=signal_bars(),
        execution_bars=full[:2] + full[3:],
        execution_policy=replace(EXECUTION_POLICY, entry_delay_bars=1),
        run_interval=RUN_INTERVAL,
    )


def _broken(*_: object, **__: object) -> AccountLedger:
    raise KernelValueError(_BROKEN)


def _fail(setup: RunSetup) -> tuple[KernelValueError, FailedRunDiagnostics]:
    with pytest.raises(KernelValueError) as caught:
        setup.use_case.run(setup.config, setup.compiled)
    (saved,) = setup.result_writer.failed_units
    return caught.value, saved


# --- 確定単位ごとの直前の状態 -------------------------------------------------


@pytest.mark.parametrize(
    ("target", "build", "unit", "phase", "orders", "opened"),
    [
        ("commit_entry_acceptance", _stop_loss, CommitUnit.ENTRY_ACCEPTANCE, "ADMISSION", [], []),
        (
            "commit_entry_fill",
            _stop_loss,
            CommitUnit.ENTRY_FILL,
            "EXECUTION_OPEN",
            [OrderStatus.PENDING],
            [],
        ),
        (
            "commit_immediate_close",
            _stop_loss,
            CommitUnit.IMMEDIATE_CLOSE,
            "EXECUTION_BAR_COMPLETE",
            [OrderStatus.FILLED],
            [True],
        ),
        (
            "commit_close_acceptance",
            _strategy_close,
            CommitUnit.CLOSE_ACCEPTANCE,
            "POST_FILL_ADMISSION",
            [OrderStatus.FILLED],
            [True],
        ),
        (
            "commit_close_fill",
            _strategy_close,
            CommitUnit.CLOSE_FILL,
            "EXECUTION_OPEN",
            [OrderStatus.FILLED, OrderStatus.PENDING],
            [True],
        ),
    ],
)
def test_the_state_before_the_failed_unit_and_the_reason_are_kept(
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    build: Callable[[], RunSetup],
    unit: CommitUnit,
    phase: str,
    orders: list[OrderStatus],
    opened: list[bool],
) -> None:
    """D06 §4.4: 落ちた単位は差し替えず、1つ前の単位までの台帳と理由を残す。"""
    monkeypatch.setattr(loop, target, _broken)
    setup = build()
    error, saved = _fail(setup)

    failure = saved.details
    assert failure is not None
    assert str(error) == _BROKEN, "the message shown to the user does not change"
    assert failure.error is error
    assert (failure.unit, failure.at.phase.name) == (unit, phase)
    ledger = failure.ledger
    assert ledger is setup.context.ledger, "nothing was replaced"
    assert [state.status for state in ledger.order_states.values()] == orders
    assert [position.is_open for position in ledger.positions.values()] == opened
    assert failure.run_failure is None
    # 結果・run manifest・判断履歴は、今までどおり 1 つも書かない。
    assert setup.result_writer.result is None
    assert setup.result_writer.manifest is None
    assert setup.trace_sink.tables == {}


def test_a_protection_update_is_a_unit_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """D06 §8.3: 保護水準の差し替えで落ちたら、約定までの台帳が残る（利確はまだ無い）。"""
    monkeypatch.setattr(BacktestEngine, "_replace_protection", _broken)
    _, saved = _fail(_stop_loss())

    assert saved.unit is CommitUnit.PROTECTION_UPDATE
    assert saved.details is not None
    (position,) = saved.details.ledger.open_positions()
    assert position.protection.take_profit is None


def test_the_data_error_being_handled_is_kept_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """D06 §10.4: 実行失敗の後始末（未約定注文の取消）で落ちても、元の失敗の理由が消えない。"""
    monkeypatch.setattr(loop, "commit_order_termination", _broken)
    setup = _data_error()
    _, saved = _fail(setup)
    name = FileSystemResultWriter(root=tmp_path).write_failed_unit(saved)
    written = json.loads((tmp_path / name).read_text(encoding="utf-8"))["failure"]["run_failure"]

    assert written["code"] == "DATA_ERROR" and written["detail"]
    assert saved.unit is CommitUnit.ORDER_TERMINATION
    assert saved.details is not None
    assert saved.details.run_failure is not None
    assert saved.details.run_failure.code is ReasonCode.DATA_ERROR
    assert len(saved.details.ledger.pending_orders()) == 1


# --- 受けない例外 -------------------------------------------------------------


def test_a_violation_outside_a_commit_unit_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """確定単位の外（台帳 snapshot の記録）で出た同じ型の例外は、診断を書かずにそのまま届く。"""
    monkeypatch.setattr(BacktestEngine, "_record_snapshot", _broken)
    setup = _stop_loss()
    with pytest.raises(KernelValueError, match="artificial") as caught:
        setup.use_case.run(setup.config, setup.compiled)

    assert setup.result_writer.failed_units == []
    assert not hasattr(caught.value, "__notes__")


def test_another_kind_of_exception_in_a_unit_is_not_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    """不変条件の違反でない例外は、確定単位の中で出ても検査の失敗と呼ばない。"""

    def crash(*_: object, **__: object) -> AccountLedger:
        raise RuntimeError("not an invariant")

    monkeypatch.setattr(loop, "commit_entry_fill", crash)
    setup = _stop_loss()
    with pytest.raises(RuntimeError, match="not an invariant"):
        setup.use_case.run(setup.config, setup.compiled)

    assert setup.result_writer.failed_units == []


def test_a_violation_after_the_replacement_is_not_reported_as_the_unit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """台帳を差し替えた後の行の出力で落ちたら、決済前の台帳を「直前の状態」として残さない。"""
    emit = BacktestEngine._emit

    def broken_after_close(self: BacktestEngine, table: TraceTable, row: object) -> None:
        if table is TraceTable.FILLS and self.trade_count:
            raise KernelValueError(_BROKEN)
        emit(self, table, row)

    monkeypatch.setattr(BacktestEngine, "_emit", broken_after_close)
    setup = _stop_loss()
    with pytest.raises(KernelValueError, match="artificial"):
        setup.use_case.run(setup.config, setup.compiled)

    assert setup.context.ledger.open_positions() == (), "the close was already committed"
    assert setup.result_writer.failed_units == []


# --- 封印の期間 ---------------------------------------------------------------


def test_a_run_that_may_read_the_sealed_period_writes_no_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """封印の期間を読まないと言えない run では、run の識別・単位・型名・場所だけを書く。"""
    monkeypatch.setattr(run_backtest, "SEALED_RESEARCH_UNTIL", UtcTime.from_components(2024, 1, 1))

    def broken(*_: object, **__: object) -> AccountLedger:
        raise KernelValueError("balance 999968 JPY, stop 149.5")

    monkeypatch.setattr(loop, "commit_immediate_close", broken)
    setup, _ = _saved_run(tmp_path)
    (path,) = (tmp_path / "runs" / str(setup.use_case._allocator.run_id)).iterdir()
    text = path.read_text(encoding="utf-8")
    payload = json.loads(text)

    assert set(payload) == {
        "schema_version",
        "run_id",
        "config_digest",
        "code_digest",
        "lock_digest",
        "env_digest",
        "git_commit",
        "git_dirty",
        "commit_unit",
        "error_type",
        "error_frames",
        "values_withheld",
    }
    assert payload["values_withheld"] is True
    assert (payload["commit_unit"], payload["error_type"]) == (
        "IMMEDIATE_CLOSE",
        "KernelValueError",
    )
    for value in ("999968", "149.5", "150.08", "32000", "balance", "JPY", "2026-01-06"):
        assert value not in text


def test_only_a_run_without_sealed_reads_inside_the_research_history_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """封印の並びが空で、run 区間が境界までに終わる run だけを、全部書く側にする。"""
    config = _stop_loss().config
    boundary = config.run_interval.end
    read = GrantedRead(
        snapshot_id="a" * 64,
        partition_id=PartitionId(
            series=config.execution_series,
            access_class=AccessClass.HOLDOUT_SINCE_2024,
            period_start=UtcTime.from_components(2024, 1, 1),
        ),
    )

    def is_open(config: RunConfig, until: UtcTime) -> bool:
        monkeypatch.setattr(run_backtest, "SEALED_RESEARCH_UNTIL", until)
        return run_backtest._reads_only_research_history(config)

    assert is_open(config, boundary)
    assert not is_open(config, boundary - timedelta(minutes=1))
    assert not is_open(replace(config, sealed_reads=(read,)), boundary)


# --- 保存 ---------------------------------------------------------------------


def _saved_run(root: Path) -> tuple[RunSetup, KernelValueError]:
    setup = _stop_loss()
    setup.use_case._result_writer = FileSystemResultWriter(root=root)
    with pytest.raises(KernelValueError) as caught:
        setup.use_case.run(setup.config, setup.compiled)
    return setup, caught.value


def test_the_diagnostics_file_holds_the_open_position_and_the_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """損切りの確定で落ちた run に、ファイル 1 つだけが残り、開いた建玉と残高と理由が読める。"""
    monkeypatch.setattr(loop, "commit_immediate_close", _broken)
    setup, error = _saved_run(tmp_path)

    run_id = str(setup.use_case._allocator.run_id)
    (path,) = (tmp_path / "runs" / run_id).iterdir()
    assert path.name == "failed_unit.001.json"
    assert error.__notes__ == [
        "確定単位の検査（IMMEDIATE_CLOSE）で run が止まった。直前の状態と理由:"
        f" runs/{run_id}/failed_unit.001.json"
    ]
    payload: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    assert payload["run_id"] == run_id
    assert payload["values_withheld"] is False
    assert payload["failure"]["error_message"] == _BROKEN
    assert payload["error_type"] == "KernelValueError"
    assert any("backtest.engine.loop._settle:" in item for item in payload["error_frames"])
    state = payload["state_before"]
    (position,) = state["positions"]
    assert (position["status"], position["realized_amount"]) == ("OPEN", None)
    # 入場の手数料 32 円だけが引かれた残高（決済の損益は入っていない）。
    assert state["balance"] == {"amount": "999968", "currency": "JPY"}
    assert payload["failure"]["at"]["phase"] == "EXECUTION_BAR_COMPLETE"
    assert [item["status"] for item in state["order_states"]] == ["FILLED"]
    assert state["swap_accrued"] == {}


def test_a_failed_run_is_never_read_as_a_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """評価と再利用の入口（結果と run manifest の読み取り）は、失敗診断だけの run を読まない。"""
    monkeypatch.setattr(loop, "commit_immediate_close", _broken)
    setup, _ = _saved_run(tmp_path)
    repository = FileSystemResultRepository(root=tmp_path)
    run_id = setup.use_case._allocator.run_id

    assert repository.run_exists(run_id)
    result, manifest = repository.read_result(run_id), repository.read_manifest(run_id)
    assert isinstance(result, ResultReadFailure)
    assert isinstance(manifest, ManifestReadFailure)
    for failure in (result, manifest):
        assert "failed_unit.001.json" in failure.detail


def test_nothing_that_was_there_is_overwritten(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """置換を指示した run が落ちても、前の成果物と前の失敗診断は残る（次の番号で書く）。"""
    monkeypatch.setattr(loop, "commit_immediate_close", _broken)
    setup, _ = _saved_run(tmp_path)
    directory = tmp_path / "runs" / str(setup.use_case._allocator.run_id)
    (directory / "manifest.json").write_text("{}", encoding="utf-8")
    first = (directory / "failed_unit.001.json").read_bytes()
    _saved_run(tmp_path)

    assert sorted(path.name for path in directory.iterdir()) == [
        "failed_unit.001.json",
        "failed_unit.002.json",
        "manifest.json",
    ]
    assert (directory / "failed_unit.001.json").read_bytes() == first
    assert (directory / "failed_unit.002.json").read_bytes() == first, "same input, same bytes"
    assert (directory / "manifest.json").read_text(encoding="utf-8") == "{}"


def test_a_failure_to_save_does_not_hide_the_original_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """保存に失敗しても元の例外が届き、保存できなかった理由が書き添えられる。"""

    def full(path: Path, text: str) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(loop, "commit_immediate_close", _broken)
    monkeypatch.setattr("odyssey_fx.evaluation.adapters.fs_store.write_new_file", full)
    _, error = _saved_run(tmp_path)

    assert str(error) == _BROKEN
    (note,) = error.__notes__
    assert "保存できなかった: OSError" in note and "No space left" in note
    assert list((tmp_path / "runs").iterdir()) == [], "an empty directory would block a re-run"


def test_the_agent_uses_the_same_file_name() -> None:
    """計算機の係が見分ける名前は、書き手の名前と同じ。"""
    from tools.cloud.compute_agent.upload import FAILED_UNIT

    assert FAILED_UNIT.pattern == FAILED_UNIT_FILE.pattern
