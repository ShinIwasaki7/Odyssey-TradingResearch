"""事前スクリーニングの段の組み立て（D46 実装 PR 2。
`evaluation.application.screening_stage` のテスト）。

人工の相場と人工の合図（`tests/fixtures/evaluation/screening_market.py`）だけを使う。値はすべて架空で、
成績の値は確かめない（件数・状態・構造・同じ入力で同じ結果になることだけを見る）。

- 判断履歴から合図を読む（§11.1 の S-1）: 新規エントリーの要求だけ・判断時刻の順・表や列が無い・
  同じ取引機会の要求が 2 行・解釈できない値。
- カードの事前スクリーニング: 結果の件数（注文の要求の数 = 合図の数）・期間の終わりちょうどの要求・
  同じ入力で
  同じ結果・読み口に期間だけを要求する（§3.8 の 3）・読めないときは理由だけ・読みの制限の外は
  構造エラーのまま・試行が無いとき。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Final

import pytest

from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import Interval
from odyssey_fx.evaluation.application.ports import TableReadResult, TraceColumnSpec
from odyssey_fx.evaluation.application.screening_ledger import screening_ledger_result
from odyssey_fx.evaluation.application.screening_stage import (
    ENTRY_SIGNAL_COLUMNS,
    ScreeningArtifact,
    entry_signals,
    screen_card,
    unavailable_screening,
)
from odyssey_fx.evaluation.domain.screening import ScreeningMode, ScreeningVerdict
from odyssey_fx.evaluation.domain.search import ScreeningLedgerResult
from odyssey_fx.evaluation.domain.trade_excursions import MinuteWindowViolation
from odyssey_fx.evaluation.domain.variant import Variant
from tests.fixtures.evaluation import screening_market as sm

RUN: Final = RunId(ContentDigest.sha256("a" * 64))


@dataclass
class _Repository:
    """判断履歴の読み口の作り物（`read_table` だけ）。"""

    result: TableReadResult

    def read_table(
        self, run_id: RunId, table: TraceTable, columns: tuple[TraceColumnSpec, ...]
    ) -> TableReadResult:
        assert run_id == RUN and table is TraceTable.ORDER_REQUESTS
        assert columns == ENTRY_SIGNAL_COLUMNS
        return self.result


def _rows(*rows: tuple[str | None, ...]) -> _Repository:
    return _Repository(
        TableReadResult(table=TraceTable.ORDER_REQUESTS, table_present=True, rows=rows)
    )


def test_only_entry_requests_are_signals_in_decision_order() -> None:
    repository = _rows(
        ("ENTRY_REQUEST", "o2", "SELL", "2019-01-08T14:00:00Z", "150.2"),
        ("CLOSE_REQUEST", None, None, "2019-01-08T12:00:00Z", None),
        ("ENTRY_REQUEST", "o1", "BUY", "2019-01-08T02:00:00Z", "149.8"),
    )
    signals = entry_signals(repository, RUN)  # type: ignore[arg-type]
    assert not isinstance(signals, str)
    assert [(item.opportunity_id, item.side) for item in signals] == [
        ("o1", OrderSide.BUY),
        ("o2", OrderSide.SELL),
    ]
    assert signals[0].stop_loss is not None and str(signals[0].stop_loss.value) == "149.8"


def test_an_entry_request_without_a_stop_is_still_a_signal() -> None:
    signals = entry_signals(
        _rows(("ENTRY_REQUEST", "o1", "BUY", "2019-01-08T02:00:00Z", None)),  # type: ignore[arg-type]
        RUN,
    )
    assert not isinstance(signals, str) and signals[0].stop_loss is None


def test_an_absent_order_request_table_is_a_reason() -> None:
    absent = _Repository(TableReadResult(table=TraceTable.ORDER_REQUESTS, table_present=False))
    assert "is absent" in str(entry_signals(absent, RUN))  # type: ignore[arg-type]


def test_missing_columns_are_a_reason() -> None:
    missing = _Repository(
        TableReadResult(
            table=TraceTable.ORDER_REQUESTS, table_present=True, missing_columns=("payload_side",)
        )
    )
    assert "lacks the columns" in str(entry_signals(missing, RUN))  # type: ignore[arg-type]


def test_two_entry_requests_of_one_opportunity_are_a_reason() -> None:
    repository = _rows(
        ("ENTRY_REQUEST", "o1", "BUY", "2019-01-08T02:00:00Z", "149.8"),
        ("ENTRY_REQUEST", "o1", "BUY", "2019-01-08T03:00:00Z", "149.8"),
    )
    assert "two entry requests" in str(entry_signals(repository, RUN))  # type: ignore[arg-type]


def test_an_uninterpretable_side_is_a_reason() -> None:
    repository = _rows(("ENTRY_REQUEST", "o1", "UP", "2019-01-08T02:00:00Z", "149.8"))
    assert "cannot be interpreted" in str(entry_signals(repository, RUN))  # type: ignore[arg-type]


# --- カードの事前スクリーニング -------------------------------------------------------------------

MINUTES: Final = sm.minute_bars()
HOURS: Final = sm.hour_bars()


def _card(**kwargs: object) -> tuple[ScreeningArtifact, sm.RecordingSource, sm.RecordingSource]:
    minute_source = kwargs.pop("minute_source", sm.RecordingSource(MINUTES))
    hour_source = kwargs.pop("hour_source", sm.RecordingSource(HOURS))
    assert isinstance(minute_source, sm.RecordingSource)
    assert isinstance(hour_source, sm.RecordingSource)
    artifact = screen_card(
        sm.meta(),
        trials=kwargs.pop("trials", (sm.trial_signals(0), sm.trial_signals(1, days=10))),  # type: ignore[arg-type]
        rejected_trials=(2,),
        minute_source=minute_source,
        hour_source=hour_source,
        permutation_count=40,
    )
    assert not kwargs
    return artifact, minute_source, hour_source


@pytest.fixture(scope="module")
def card() -> ScreeningArtifact:
    return _card()[0]


def test_the_card_result_counts_every_entry_request_as_a_signal(card: ScreeningArtifact) -> None:
    result = card.result
    assert result is not None and card.unavailable_reason is None
    assert (
        card.mode is ScreeningMode.DISPLAY_ONLY and result.verdict is ScreeningVerdict.DISPLAY_ONLY
    )
    assert [item.entry_request_count for item in card.trials] == [32, 20]
    assert [trial.signal_count for trial in result.trials] == [32, 20]
    assert card.rejected_trials == (2,)
    # 32 件の試行は比べが出て、20 件の試行は件数が少ない（決定 D46-P9）。
    first, second = result.trials
    assert first.compared_count == 32 and first.horizons[0].rank_r is not None
    assert second.horizons[0].rank_r is None
    assert result.line_hits == (None, None)
    assert card.candidate_count is not None and card.candidate_count > 0


def test_the_screening_reads_only_the_screening_period() -> None:
    _, minute_source, hour_source = _card(trials=(sm.trial_signals(0, days=2),))
    assert minute_source.calls == [(Variant.STANDARD, sm.PERIOD, sm.PERIOD)]
    assert hour_source.calls == [(Variant.STANDARD, sm.PERIOD, sm.PERIOD)]


def test_the_same_inputs_give_the_same_artifact(card: ScreeningArtifact) -> None:
    assert _card()[0] == card


def test_a_request_at_the_period_end_is_counted_but_not_compared() -> None:
    artifact, _, _ = _card(trials=(sm.trial_signals(0, with_period_end=True),))
    assert artifact.result is not None
    assert artifact.trials[0].entry_request_count == 33
    assert artifact.trials[0].outside_period_count == 1
    assert artifact.result.trials[0].signal_count == 32


def test_unreadable_minute_bars_leave_only_a_reason() -> None:
    artifact, _, hour_source = _card(minute_source=sm.RecordingSource(None, reason="no 1m"))
    assert artifact.result is None and artifact.unavailable_reason == "1 分足を読めない: no 1m"
    assert hour_source.calls == []
    assert [item.entry_request_count for item in artifact.trials] == [32, 20]


def test_unreadable_hourly_bars_leave_only_a_reason() -> None:
    artifact, _, _ = _card(hour_source=sm.RecordingSource(None, reason="no 1h"))
    assert artifact.unavailable_reason == "1 時間足を読めない: no 1h"


def test_no_compiled_trial_leaves_only_a_reason() -> None:
    artifact, minute_source, _ = _card(trials=())
    assert artifact.result is None and "コンパイルが通った試行が無い" in str(
        artifact.unavailable_reason
    )
    assert minute_source.calls == []


def test_the_ledger_result_follows_the_verdict_or_is_unavailable(card: ScreeningArtifact) -> None:
    """台帳の結果は分類と同じ値で、結果を出せなければ「出せない」（D46 第6.3節の決定 D46-R2）。"""
    assert screening_ledger_result(card) is ScreeningLedgerResult.DISPLAY_ONLY
    unavailable = _card(minute_source=sm.RecordingSource(None, reason="no 1m"))[0]
    assert unavailable.result is None
    assert screening_ledger_result(unavailable) is ScreeningLedgerResult.UNAVAILABLE
    # 分類の語彙が増えたら、台帳の結果の語彙も足す（変換が落ちないように）。
    names = {item.value for item in ScreeningLedgerResult}
    assert names == {item.value for item in ScreeningVerdict} | {"UNAVAILABLE"}


def test_a_read_outside_the_limits_stays_a_structural_error() -> None:
    @dataclass
    class _Refusing(sm.RecordingSource):
        def minute_bars(self, variant: Variant, bounds: Interval, window: Interval) -> object:  # type: ignore[override]
            raise MinuteWindowViolation("outside the research period")

    with pytest.raises(MinuteWindowViolation):
        _card(minute_source=_Refusing(MINUTES))


def test_a_measurement_error_leaves_only_a_reason() -> None:
    # 1 時間足の読み口が 1 分足を返す（壊れた入力）と ATR を作れず、候補も作れない。
    artifact, _, _ = _card(hour_source=sm.RecordingSource(MINUTES))
    assert artifact.result is None
    assert "ランダムな時刻の候補を作れない" in str(artifact.unavailable_reason)


def test_the_artifact_holds_either_a_result_or_a_reason(card: ScreeningArtifact) -> None:
    with pytest.raises(KernelValueError, match="exactly one"):
        replace(card, unavailable_reason="both")
    reason = unavailable_screening(sm.meta(), rejected_trials=(1, 0), reason="r")
    assert reason.rejected_trials == (0, 1) and reason.trials == ()
    with pytest.raises(KernelValueError, match="exactly one"):
        replace(reason, unavailable_reason=None)
