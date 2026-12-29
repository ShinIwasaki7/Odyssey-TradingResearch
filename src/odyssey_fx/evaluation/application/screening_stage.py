"""事前スクリーニングの段の組み立て（D46 §3.1 の 2〜5、§3.2、§9.1。実装 PR 2。判定に使わない）。

合成（`app.screening`）が試行ごとに最初の選定区間の普通の run を実行し、その判断履歴から合図を
読んだ後（`entry_signals`）、ここが 1 分足と 1 時間足を読み口から読み、実装 PR 1 の計算の
核（`evaluation.domain.screening`）を呼んで、カード 1 枚の事前スクリーニングの成果物の中身
（`ScreeningArtifact`）を組み立てる（`screen_card`）。値の計算は domain の純粋関数
（`screening`・`screening_moves`）が行い、ここは材料を集めるだけである。

- **合図**（決定 D46-P2、§11.1 の S-1。実装 PR 2 の仮置き）: 判断履歴の注文の要求の表（表4。
  `ORDER_REQUESTS`）のうち、種類が新規エントリーの要求（`ENTRY_REQUEST`）の行。1 行が取引機会 1 つ
  （受付の結果は問わない）。判断時刻は要求の処理点の時刻（`created_at_time`）、向きは
  `payload_side`、最初の保護の水準は `payload_protection_stop_loss`。市場状態で許されなかった発火と
  同時保持の上限で終わった発火は注文の要求の表に行を持たないので、取引機会の遷移の表（表3）を
  結ばなくても入らない。
- **読み口**: 1 分足と 1 時間足は、D44 の 1 分足の読み口（`MinuteBarSource`。区間の制限つき）で、
  事前スクリーニングの期間だけを読む（`bounds` も `window` も事前スクリーニングの期間。§3.8 の 3）。
- **出せない（理由）**: 読み口が読めない（系列が無いなど）・判断履歴が読めない・値が解釈できない
  ときは、成果物に理由だけを書く（判定は変わらない。D44 §6.2 の E3・E4 と同じ扱い）。**読みの制限の
  外への要求**（事前スクリーニングの期間の外・研究期間の外・封印の partition）は捕まえず、構造エラー
  のまま止める（D46 §3.8 の 3）。

事前スクリーニングは判定・選定・戦略に使わない（D46 §3.8 の 4・5）。本モジュールの結果は事前
スクリーニングの成果物にだけ入り、探索の実験の記録票・選定・判定・`run_id`・結果のダイジェスト
のどれの入力にもならない。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.backtest.domain.policies import FixedSpread
from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.money import Price, decimal_from_str
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.application.ports import (
    ColumnValueKind,
    MinuteBars,
    MinuteBarSource,
    ResultRepository,
    TraceColumnSpec,
)
from odyssey_fx.evaluation.domain.screening import (
    PERMUTATION_COUNT,
    CandidateMoves,
    ScreeningMode,
    ScreeningResult,
    TrialScreening,
    build_screening,
    candidate_pool,
    screen_trial,
    screening_seed,
)
from odyssey_fx.evaluation.domain.screening_moves import (
    HourlyAtr,
    MinuteTape,
    measure_candidate,
    measure_signal,
    screening_candidates,
)
from odyssey_fx.evaluation.domain.variant import Variant

__all__ = [
    "ENTRY_SIGNAL_COLUMNS",
    "HOURLY_TIMEFRAME_ID",
    "SCREENING_ARTIFACT_SCHEMA",
    "EntrySignal",
    "ScreeningArtifact",
    "ScreeningMeta",
    "ScreeningTrialFacts",
    "TrialSignals",
    "entry_signals",
    "screen_card",
    "unavailable_screening",
]

#: 成果物の形の名前と版（`screening.json` の `schema`。形を変えるときに版を上げる）。
SCREENING_ARTIFACT_SCHEMA: Final = "odyssey-fx/screening/v1"

_ENTRY_REQUEST: Final = "ENTRY_REQUEST"

#: 判断履歴の注文の要求の表から読む列（§11.1 の S-1。実装 PR 2 の仮置き 1）。
ENTRY_SIGNAL_COLUMNS: Final[tuple[TraceColumnSpec, ...]] = (
    TraceColumnSpec(TraceTable.ORDER_REQUESTS, "payload_kind", ColumnValueKind.ENUM),
    TraceColumnSpec(TraceTable.ORDER_REQUESTS, "payload_opportunity_id", ColumnValueKind.STRING),
    TraceColumnSpec(TraceTable.ORDER_REQUESTS, "payload_side", ColumnValueKind.ENUM),
    TraceColumnSpec(TraceTable.ORDER_REQUESTS, "created_at_time", ColumnValueKind.TIME),
    TraceColumnSpec(
        TraceTable.ORDER_REQUESTS, "payload_protection_stop_loss", ColumnValueKind.DECIMAL
    ),
)

#: 1 時間足の時間足の名前（時間足定義の `id`。決定 D46-P5 の ATR の材料）。
HOURLY_TIMEFRAME_ID: Final = "1h"


@dataclass(frozen=True, slots=True)
class EntrySignal:
    """判断履歴の新規エントリーの要求 1 行（合図 1 つ。決定 D46-P2）。"""

    opportunity_id: str
    decision_time: UtcTime
    side: OrderSide
    stop_loss: Price | None

    def __post_init__(self) -> None:
        if not isinstance(self.opportunity_id, str) or not self.opportunity_id:
            raise KernelValueError("EntrySignal.opportunity_id must be a non-empty str")
        if not isinstance(self.decision_time, UtcTime) or not isinstance(self.side, OrderSide):
            raise KernelValueError("EntrySignal requires a UtcTime and an OrderSide")
        if self.stop_loss is not None and not isinstance(self.stop_loss, Price):
            raise KernelValueError("EntrySignal.stop_loss must be a Price or None")


def entry_signals(repository: ResultRepository, run_id: RunId) -> tuple[EntrySignal, ...] | str:
    """run の判断履歴から合図を読む（決定 D46-P2、§11.1 の S-1）。

    新規エントリーの要求の行だけを、判断時刻の順（同じ時刻は書かれた順）で返す。表・列が無い・
    値が解釈できない・同じ取引機会の要求が 2 行あるときは理由の文字列を返す（呼び出し側が成果物に
    「出せない（理由）」を書く）。
    """
    read = repository.read_table(run_id, TraceTable.ORDER_REQUESTS, ENTRY_SIGNAL_COLUMNS)
    if not read.table_present:
        return f"the {TraceTable.ORDER_REQUESTS.value} table of {run_id} is absent"
    if read.missing_columns:
        return (
            f"the {TraceTable.ORDER_REQUESTS.value} table of {run_id} lacks the columns"
            f" {list(read.missing_columns)}"
        )
    found: list[EntrySignal] = []
    seen: set[str] = set()
    try:
        for kind, opportunity, side, created, stop in read.rows:
            if kind != _ENTRY_REQUEST:
                continue
            if opportunity is None or side is None or created is None:
                raise KernelValueError("an entry request row lacks its opportunity, side or time")
            if opportunity in seen:
                raise KernelValueError(f"the opportunity {opportunity} has two entry requests")
            seen.add(opportunity)
            found.append(
                EntrySignal(
                    opportunity_id=opportunity,
                    decision_time=UtcTime.parse(created),
                    side=OrderSide(side),
                    stop_loss=None if stop is None else Price(decimal_from_str(stop)),
                )
            )
    except (KernelValueError, ValueError) as exc:
        return f"the entry requests of {run_id} cannot be interpreted: {exc}"
    return tuple(sorted(found, key=lambda item: item.decision_time.value))


@dataclass(frozen=True, slots=True)
class TrialSignals:
    """試行 1 つの事前スクリーニングの run から読んだ合図（合成が組み立てる）。

    `assignment` は試行のパラメータ割当の表示（例: `m15_ema.period=10`）、`run_id` は事前
    スクリーニングの run の識別子（探索の実験の同じ単位の run と同じ設定なので同じ識別子になる。
    成果物は `runs/<run_id>/` に残さない。§11.1 の S-7）。
    """

    trial_index: int
    assignment: str
    run_id: RunId
    signals: tuple[EntrySignal, ...]

    def __post_init__(self) -> None:
        if (
            isinstance(self.trial_index, bool)
            or not isinstance(self.trial_index, int)
            or self.trial_index < 0
        ):
            raise KernelValueError("TrialSignals.trial_index must be an int >= 0")
        if not isinstance(self.assignment, str):
            raise KernelValueError("TrialSignals.assignment must be a str")
        if not isinstance(self.run_id, RunId):
            raise KernelValueError("TrialSignals.run_id must be a RunId")
        if not isinstance(self.signals, tuple) or not all(
            isinstance(item, EntrySignal) for item in self.signals
        ):
            raise KernelValueError("TrialSignals.signals must be EntrySignal values")


@dataclass(frozen=True, slots=True)
class ScreeningTrialFacts:
    """成果物の試行ごとの付記（計算の核の `TrialScreening` に無い、合図の取り出しの件数）。

    - `entry_request_count`: 判断履歴の新規エントリーの要求の行の数（合図の数。D46 §11 の PR 2 の
      テスト「合図の数が判断履歴の注文の要求の数と一致」）。
    - `outside_period_count`: そのうち判断時刻が事前スクリーニングの期間の外（期間の終わりちょうど。
      run の終わりの処理点）の要求の数。比べに入れない（実装 PR 2 の仮置き 3）。
    """

    trial_index: int
    assignment: str
    run_id: RunId
    entry_request_count: int
    outside_period_count: int

    def __post_init__(self) -> None:
        for name in ("trial_index", "entry_request_count", "outside_period_count"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise KernelValueError(f"ScreeningTrialFacts.{name} must be an int >= 0")
        if self.outside_period_count > self.entry_request_count:
            raise KernelValueError("ScreeningTrialFacts: the outside count is within the total")
        if not isinstance(self.assignment, str) or not isinstance(self.run_id, RunId):
            raise KernelValueError("ScreeningTrialFacts requires an assignment and a RunId")


@dataclass(frozen=True, slots=True)
class ScreeningArtifact:
    """カード 1 枚の事前スクリーニングの成果物の中身（`screening.json`・`screening.md`。D46 §9.1）。

    `result` か `unavailable_reason` のどちらか片方だけを持つ（出せたときは結果、出せないときは
    理由）。合図ごとの値は持たない（決定 D46-I10）。`attempt` と `launch_id` は
    Voyager Research Engine が渡す試みの番号と起動の記録の識別子（D46 §8.2。手で実行したときは
    `None`）。`rejected_trials` はコンパイルが拒否して run を作らなかった試行の番号。
    """

    card_id: str
    experiment_name: str
    experiment_version: int
    screening_version: int
    attempt: int | None
    launch_id: str | None
    variant: Variant
    period: Interval
    mode: ScreeningMode
    permutation_count: int
    rejected_trials: tuple[int, ...]
    trials: tuple[ScreeningTrialFacts, ...]
    candidate_count: int | None
    result: ScreeningResult | None
    unavailable_reason: str | None

    def __post_init__(self) -> None:
        for name in ("card_id", "experiment_name"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise KernelValueError(f"ScreeningArtifact.{name} must be a non-empty str")
        for name in ("experiment_version", "screening_version", "permutation_count"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise KernelValueError(f"ScreeningArtifact.{name} must be an int >= 1")
        if self.attempt is not None and (
            isinstance(self.attempt, bool) or not isinstance(self.attempt, int) or self.attempt < 1
        ):
            raise KernelValueError("ScreeningArtifact.attempt must be an int >= 1 or None")
        if self.launch_id is not None and (
            not isinstance(self.launch_id, str) or not self.launch_id
        ):
            raise KernelValueError("ScreeningArtifact.launch_id must be a non-empty str or None")
        if not isinstance(self.variant, Variant) or not isinstance(self.period, Interval):
            raise KernelValueError("ScreeningArtifact requires a Variant and an Interval")
        if not isinstance(self.mode, ScreeningMode):
            raise KernelValueError("ScreeningArtifact.mode must be a ScreeningMode")
        if not isinstance(self.rejected_trials, tuple) or not all(
            isinstance(item, int) and not isinstance(item, bool) and item >= 0
            for item in self.rejected_trials
        ):
            raise KernelValueError("ScreeningArtifact.rejected_trials must be ints >= 0")
        if not isinstance(self.trials, tuple) or not all(
            isinstance(item, ScreeningTrialFacts) for item in self.trials
        ):
            raise KernelValueError("ScreeningArtifact.trials must be ScreeningTrialFacts")
        if (self.result is None) == (self.unavailable_reason is None):
            raise KernelValueError(
                "ScreeningArtifact holds exactly one of a result and an unavailable reason"
            )
        if self.unavailable_reason is not None and (
            not isinstance(self.unavailable_reason, str) or not self.unavailable_reason
        ):
            raise KernelValueError("ScreeningArtifact.unavailable_reason must be a non-empty str")
        if self.candidate_count is not None and (
            isinstance(self.candidate_count, bool)
            or not isinstance(self.candidate_count, int)
            or self.candidate_count < 0
        ):
            raise KernelValueError("ScreeningArtifact.candidate_count must be an int >= 0")
        result = self.result
        if result is not None:
            if not isinstance(result, ScreeningResult):
                raise KernelValueError("ScreeningArtifact.result must be a ScreeningResult")
            if result.period != self.period or result.mode is not self.mode:
                raise KernelValueError("ScreeningArtifact: the result has the same period, mode")
            if result.permutation_count != self.permutation_count:
                raise KernelValueError("ScreeningArtifact: the result has the same permutations")
            if result.screening_version != self.screening_version:
                raise KernelValueError("ScreeningArtifact: the result has the same version")
            if tuple(item.trial_index for item in result.trials) != tuple(
                item.trial_index for item in self.trials
            ):
                raise KernelValueError("ScreeningArtifact: the result covers the same trials")
            if self.candidate_count is None:
                raise KernelValueError("ScreeningArtifact: a result has its candidate count")


@dataclass(frozen=True, slots=True)
class ScreeningMeta:
    """成果物の見出しの値（カード・実験・事前スクリーニングの版・試み・組・期間）。"""

    card_id: str
    experiment_name: str
    experiment_version: int
    screening_version: int
    attempt: int | None
    launch_id: str | None
    variant: Variant
    period: Interval


def _artifact(
    meta: ScreeningMeta,
    *,
    permutation_count: int,
    rejected_trials: Sequence[int],
    trials: tuple[ScreeningTrialFacts, ...],
    candidate_count: int | None,
    result: ScreeningResult | None,
    reason: str | None,
) -> ScreeningArtifact:
    return ScreeningArtifact(
        card_id=meta.card_id,
        experiment_name=meta.experiment_name,
        experiment_version=meta.experiment_version,
        screening_version=meta.screening_version,
        attempt=meta.attempt,
        launch_id=meta.launch_id,
        variant=meta.variant,
        period=meta.period,
        mode=ScreeningMode.DISPLAY_ONLY,
        permutation_count=permutation_count,
        rejected_trials=tuple(sorted(rejected_trials)),
        trials=trials,
        candidate_count=candidate_count,
        result=result,
        unavailable_reason=reason,
    )


def unavailable_screening(
    meta: ScreeningMeta,
    *,
    rejected_trials: Sequence[int],
    reason: str,
    permutation_count: int = PERMUTATION_COUNT,
) -> ScreeningArtifact:
    """理由だけの成果物（事前スクリーニングの run から合図を読めなかったときなど。判定は
    変わらない）。"""
    return _artifact(
        meta,
        permutation_count=permutation_count,
        rejected_trials=rejected_trials,
        trials=(),
        candidate_count=None,
        result=None,
        reason=reason,
    )


def screen_card(
    meta: ScreeningMeta,
    *,
    trials: Sequence[TrialSignals],
    rejected_trials: Sequence[int],
    minute_source: MinuteBarSource,
    hour_source: MinuteBarSource,
    permutation_count: int = PERMUTATION_COUNT,
) -> ScreeningArtifact:
    """カード 1 枚の事前スクリーニングを組み立てる（D46 §3.1 の 3〜5、§3.3・§3.4・§3.6）。

    1. 1 分足（`minute_source`）と 1 時間足（`hour_source`。時間足 `1h` を読む同じ形の読み口）を、
       事前スクリーニングの期間だけ読む。
    2. 1 分足の帯・1 時間足の ATR・ランダムな時刻の候補のプールを作る（候補はカードの全試行で
       同じ）。
    3. 試行ごとに、期間の中の合図を測り（`measure_signal`）、乱数の種（決定 D46-P8。実験の識別子は
       実験の名前）を決めて、ランダムな時刻と比べる（`screen_trial`）。
    4. 扱いは表示だけ（決定 D46-1。線は持たない。線を受け取るのは線を入れる PR）。

    読めない・解釈できないときは理由だけの成果物を返す（読みの制限の外への要求は構造エラーのまま）。
    """
    period = meta.period
    ordered = tuple(sorted(trials, key=lambda item: item.trial_index))
    facts = tuple(
        ScreeningTrialFacts(
            trial_index=item.trial_index,
            assignment=item.assignment,
            run_id=item.run_id,
            entry_request_count=len(item.signals),
            outside_period_count=sum(
                1 for signal in item.signals if not period.contains(signal.decision_time)
            ),
        )
        for item in ordered
    )

    def artifact(
        result: ScreeningResult | None, reason: str | None, candidates: int | None
    ) -> ScreeningArtifact:
        return _artifact(
            meta,
            permutation_count=permutation_count,
            rejected_trials=rejected_trials,
            trials=facts,
            candidate_count=candidates,
            result=result,
            reason=reason,
        )

    if not ordered:
        return artifact(None, "コンパイルが通った試行が無い（前さばきの run を作れない）", None)
    minutes = minute_source.minute_bars(meta.variant, period, period)
    if not isinstance(minutes, MinuteBars):
        return artifact(None, f"1 分足を読めない: {minutes.reason}", None)
    hours = hour_source.minute_bars(meta.variant, period, period)
    if not isinstance(hours, MinuteBars):
        return artifact(None, f"1 時間足を読めない: {hours.reason}", None)
    try:
        tape = MinuteTape.build(
            period=period,
            bars=minutes.bars,
            published_at=minutes.published_at,
            spread_model=minutes.spread_model,
            pip_size=minutes.pip_size,
        )
        atr = HourlyAtr.build(period=period, bars=hours.bars, published_at=hours.published_at)
        pool = candidate_pool(period, screening_candidates(tape, atr))
    except KernelValueError as exc:
        return artifact(None, f"ランダムな時刻の候補を作れない: {exc}", None)

    def measure(moment: UtcTime, side: OrderSide) -> CandidateMoves:
        return measure_candidate(tape, moment=moment, side=side, atr=atr.at(moment))

    screened: list[TrialScreening] = []
    for item in ordered:
        try:
            signals = [
                measure_signal(
                    tape,
                    decision_time=signal.decision_time,
                    side=signal.side,
                    stop_loss=signal.stop_loss,
                    atr=atr.at(signal.decision_time),
                )
                for signal in item.signals
                if period.contains(signal.decision_time)
            ]
            seed = screening_seed(
                card_id=meta.card_id,
                experiment_id=meta.experiment_name,
                trial_index=item.trial_index,
                screening_version=meta.screening_version,
            )
            screened.append(
                screen_trial(
                    trial_index=item.trial_index,
                    seed=seed,
                    signals=signals,
                    pool=pool,
                    measure=measure,
                    # 1 往復の費用の幅: 固定の幅の run はその幅。幅の表を使う run は、合図ごとの
                    # 起点の足のマスの幅（`ScreeningSignal.start_spread`。D50 第8.3節）。
                    spread=minutes.spread_model.offset
                    if isinstance(minutes.spread_model, FixedSpread)
                    else None,
                    permutation_count=permutation_count,
                )
            )
        except KernelValueError as exc:
            return artifact(
                None,
                f"試行 {item.trial_index} の合図とランダムな時刻を比べられない: {exc}",
                pool.candidate_count,
            )
    try:
        result = build_screening(
            screening_version=meta.screening_version,
            pool=pool,
            permutation_count=permutation_count,
            mode=ScreeningMode.DISPLAY_ONLY,
            line=None,
            trials=screened,
        )
    except KernelValueError as exc:  # pragma: no cover - 試行の結果は計算の核が作ったもの
        return artifact(None, f"前さばきの結果を組めない: {exc}", pool.candidate_count)
    return artifact(result, None, pool.candidate_count)
