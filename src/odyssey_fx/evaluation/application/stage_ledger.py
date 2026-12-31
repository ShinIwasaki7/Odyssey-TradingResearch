"""段の比較の試行台帳の行（D45 §4.7・§20.6、決定 B2-3・B2-20）。

段 1 つごとに、最初の run の前に始めの行を、結果のファイルを書いた後に終わりの行を書く。実行し直した
カードの行（決定 B2-1）も、1 つの段と同じに書く。

- 始めの行を書けなければ `TrialLedgerStop`（何も実行しない）。
- 終わりの行を書けなければ `TrialLedgerStop`（結果のファイルは残るが、使わない。使う側は
  `stage_is_recorded` で確かめる）。
- 計算が失敗と記録された段（バックテストか評価が完了しなかった）も、結果のファイルと終わりの行を
  書き、終わり方の欄を「出せない」にする。例外で止まった段は、始めの行だけが残る（本番の実験・
  事前スクリーニングと同じ）。
- 累計の表示では、段 1 つにつき実行 1・試行 1 と数える。カードの割り引きの試行の数には入らない
  （決定 D45-9）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import Interval
from odyssey_fx.evaluation.application.screening_ledger import (
    TrialLedgerAccess,
    append_finished_line,
    append_ledger_line,
    read_ledger_lines,
)
from odyssey_fx.evaluation.domain.experiment import ExperimentManifest
from odyssey_fx.evaluation.domain.search import (
    STAGE_EXPERIMENT_PREFIX,
    TRIAL_LEDGER_SCHEMA_VERSION_7,
    ComparisonBasis,
    LedgerRowKind,
    StageLedgerResult,
    TrialLedgerEntryV5,
    TrialLedgerEntryV7,
    TrialLedgerEvent,
    TrialLedgerLine,
    finished_stage_entry,
    last_digest,
    next_execution,
    stage_ledger_experiment_id,
)
from odyssey_fx.evaluation.domain.stage_run import StagePlan, StageRow
from odyssey_fx.evaluation.domain.variant import Paired

__all__ = [
    "StageLedgerFacts",
    "finish_stage",
    "recorded_stage_end",
    "stage_is_recorded",
    "stage_stopped_midway",
    "start_stage",
]

_DESIGN: Final = "D45 §20.6"


@dataclass(frozen=True, slots=True)
class StageLedgerFacts:
    """段の行の中身のうち、計算の前に決まる値（合成が組み立てる）。

    `card` はカードの最初の版の記録票、`card_outcome` はその結末の記録のファイルの SHA-256、`basis`
    は段の戦略と、いまのプログラム・依存・環境での比較の前提（実行しない組の値も書く。決定 B2-3）。
    """

    card: ExperimentManifest
    card_outcome: ContentDigest
    row: StageRow
    plan: StagePlan
    basis: Paired[ComparisonBasis]


def _viewed(plan: StagePlan) -> tuple[Interval, ...]:
    """どれかの組が実行する検証区間（期間の順、重複なし）。"""
    found = {fold: interval for item in plan.variants for fold, _, interval in item.validations}
    return tuple(found[fold] for fold in sorted(found))


def start_stage(
    ledger: TrialLedgerAccess, facts: StageLedgerFacts, *, execution_nonce: str
) -> TrialLedgerLine:
    """始めの行を足す（最初の run の前）。書けなければ `TrialLedgerStop`。"""
    stopped = "the stage did not start (no run started)"
    contents = read_ledger_lines(ledger, stopped, _DESIGN)
    card, strategy = facts.card, facts.basis.standard.strategy_ref
    standard = card.evaluation_standard
    if standard is None:
        raise KernelValueError("start_stage requires the manifest of a search experiment")
    experiment_id = stage_ledger_experiment_id(
        card=card.experiment_id,
        card_outcome=facts.card_outcome,
        stage=facts.row.name,
        strategy=strategy,
    )
    entry = TrialLedgerEntryV7(
        schema_version=TRIAL_LEDGER_SCHEMA_VERSION_7,
        event=TrialLedgerEvent.STARTED,
        experiment_id=experiment_id,
        execution=next_execution(contents.lines, experiment_id),
        execution_nonce=execution_nonce,
        experiment_name=f"{STAGE_EXPERIMENT_PREFIX}{card.experiment_name}",
        experiment_version=card.experiment_version,
        strategy_id=strategy.strategy_id,
        basis=facts.basis,
        trial_count=1,
        search_plan_digest=digest(card.search_plan),
        validation_intervals=_viewed(facts.plan),
        final_holdout=card.final_holdout,
        purpose=standard.purpose,
        lineage=None,
        status=None,
        verdict=None,
        frequency_class=None,
        results=None,
        kind=LedgerRowKind.STAGE,
        screening_result=None,
        screening_artifact_digest=None,
        stage_variants=tuple(item.variant for item in facts.plan.variants),
        stage_result=None,
        stage_result_digest=None,
    )
    line = TrialLedgerLine.of(entry, last_digest(contents.lines))
    append_ledger_line(ledger, line, stopped, _DESIGN)
    return line


def finish_stage(
    ledger: TrialLedgerAccess,
    started: TrialLedgerLine,
    *,
    result: StageLedgerResult,
    result_digest: ContentDigest,
) -> TrialLedgerLine:
    """終わりの行を足す（結果のファイルを書いた後）。書けなければ `TrialLedgerStop`。"""
    entry = started.entry
    if not isinstance(entry, TrialLedgerEntryV5):
        raise KernelValueError("finish_stage requires the STARTED line of a stage")
    return append_finished_line(
        ledger,
        started,
        finished_stage_entry(entry, result=result, result_digest=result_digest),
        "the stage failed: its result has no FINISHED line and is not used",
        _DESIGN,
    )


def stage_is_recorded(
    ledger: TrialLedgerAccess, experiment_id: ExperimentId, result_digest: ContentDigest
) -> bool:
    """段の結果のファイルを使ってよいか: 終わり方が「結果がある」で、ファイルの SHA-256 が
    `result_digest` と同じ終わりの行が、台帳にあるか。台帳を読めなければ `TrialLedgerStop`。

    `experiment_id` は段の行の実験の識別子（`stage_ledger_experiment_id`）。
    """
    contents = read_ledger_lines(ledger, "the stage did not start (no run started)", _DESIGN)
    return any(
        isinstance(entry := line.entry, TrialLedgerEntryV5)
        and entry.event is TrialLedgerEvent.FINISHED
        and entry.experiment_id == experiment_id
        and entry.stage_result is StageLedgerResult.AVAILABLE
        and entry.stage_result_digest == result_digest
        for line in contents.lines
    )


def _stage_entries(
    lines: Sequence[TrialLedgerLine],
    *,
    card: ExperimentId,
    card_outcome: ContentDigest,
    stage: str,
    strategy: ContentDigest,
) -> list[TrialLedgerEntryV5]:
    """この段の行（始めと終わり）。

    戦略の要約値が `strategy` と同じで、実験の識別子が「カードの実験・結末の記録・段の名前・その行の
    戦略」から計算した値と同じ物。
    """
    found = []
    for line in lines:
        entry = line.entry
        if not isinstance(entry, TrialLedgerEntryV5):
            continue
        ref = entry.basis.standard.strategy_ref
        if ref.digest == strategy and entry.experiment_id == stage_ledger_experiment_id(
            card=card, card_outcome=card_outcome, stage=stage, strategy=ref
        ):
            found.append(entry)
    return found


def recorded_stage_end(
    lines: Sequence[TrialLedgerLine],
    *,
    card: ExperimentId,
    card_outcome: ContentDigest,
    stage: str,
    strategy: ContentDigest,
    result_digest: ContentDigest,
) -> StageLedgerResult | None:
    """段の結果のファイル（SHA-256 が `result_digest`）に合う終わりの行の、終わり方（合う行が
    無ければ `None`）。"""
    entries = _stage_entries(
        lines, card=card, card_outcome=card_outcome, stage=stage, strategy=strategy
    )
    return next(
        (
            entry.stage_result
            for entry in entries
            if entry.event is TrialLedgerEvent.FINISHED
            and entry.stage_result_digest == result_digest
        ),
        None,
    )


def stage_stopped_midway(
    lines: Sequence[TrialLedgerLine],
    *,
    card: ExperimentId,
    card_outcome: ContentDigest,
    stage: str,
    strategy: ContentDigest,
) -> bool:
    """段を始めて、終わっていないか（始めの行があり、終わりの行が 1 つも無い）。"""
    events = {
        entry.event
        for entry in _stage_entries(
            lines, card=card, card_outcome=card_outcome, stage=stage, strategy=strategy
        )
    }
    return events == {TrialLedgerEvent.STARTED}
