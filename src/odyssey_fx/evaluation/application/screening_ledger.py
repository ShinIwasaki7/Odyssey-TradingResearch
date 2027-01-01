"""事前スクリーニングの試行台帳の行（D46 第6.3節。人間の決定 2026-12-24、付録 N・付録 O）。

事前スクリーニングのコマンド `experiment screen` は、最初の run の前に開始の行を、結果のファイルを
書いた後に終わりの行を、試行台帳へ自分で書く（決定 D46-Q5）。

- 開始の行を書けなければ `TrialLedgerStop`（何も実行しない。決定 D46-Q8）。
- 終わりの行を書けなければ `TrialLedgerStop`（事前スクリーニングの失敗。結果は使わない。
  決定 D46-R5）。
- 途中で失敗した事前スクリーニングは、開始の行だけが残る（本番の実験と同じ）。
- 成果物への束縛の記録と、成果物からの逆照合（D09 §10.12.2 の L11）は作らない・当てない
  （決定 D46-R3。行と結果のファイルは `screening.json` の SHA-256 で結ぶ）。

台帳の保存先（手元のファイルか S3）と追記の操作は、本番の実験と同じ口を使う。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import Interval
from odyssey_fx.evaluation.application.ports import (
    TrialLedgerAppendRefused,
    TrialLedgerContents,
    TrialLedgerReadFailure,
)
from odyssey_fx.evaluation.application.run_experiment import TrialLedgerStop
from odyssey_fx.evaluation.application.screening_stage import ScreeningArtifact
from odyssey_fx.evaluation.domain.search import (
    SCREENING_EXPERIMENT_PREFIX,
    TRIAL_LEDGER_SCHEMA_VERSION,
    ComparisonBasis,
    LedgerRowKind,
    ScreeningLedgerResult,
    SearchPlan,
    StandardPurpose,
    TrialLedgerEntry,
    TrialLedgerEntryV3,
    TrialLedgerEntryV6,
    TrialLedgerEvent,
    TrialLedgerLine,
    finished_screening_entry,
    has_finished_line,
    last_digest,
    next_execution,
    screening_ledger_experiment_id,
    started_line_of,
)
from odyssey_fx.evaluation.domain.splits import FinalHoldoutSpec
from odyssey_fx.evaluation.domain.variant import Paired

__all__ = [
    "ScreeningLedgerFacts",
    "TrialLedgerAccess",
    "append_finished_line",
    "append_ledger_line",
    "finish_screening",
    "read_ledger_lines",
    "screening_ledger_result",
    "start_screening",
]


class TrialLedgerAccess(Protocol):
    """試行台帳の読みと追記（`ExperimentStore` のうち台帳の 2 つの操作だけ）。"""

    def read_trial_ledger(self) -> TrialLedgerContents | TrialLedgerReadFailure: ...

    def append_trial_ledger(
        self, line: TrialLedgerLine
    ) -> TrialLedgerLine | TrialLedgerAppendRefused: ...


@dataclass(frozen=True, slots=True)
class ScreeningLedgerFacts:
    """事前スクリーニングの行の中身のうち、実験設定から決まる値（合成が組み立てる）。

    `experiment_name` は本番の実験の名前（頭を付ける前）、`strategy_id` は本番と同じ戦略の名前
    （決定 D46-Q6）、`basis` は両方の組の比較の前提（決定 D46-Q3。環境の要約値は事前スクリーニングを
    実行した時点の値）、`period` は事前スクリーニングが見た区間（最初の選定区間。D46 第6.1節）。
    """

    experiment_name: str
    experiment_version: int
    screening_version: int
    strategy_id: str
    basis: Paired[ComparisonBasis]
    plan: SearchPlan
    period: Interval
    final_holdout: FinalHoldoutSpec | None
    purpose: StandardPurpose


def screening_ledger_result(artifact: ScreeningArtifact) -> ScreeningLedgerResult:
    """成果物の分類を台帳の結果の値にする（結果を出せなければ `UNAVAILABLE`。決定 D46-R2）。"""
    if artifact.result is None:
        return ScreeningLedgerResult.UNAVAILABLE
    return ScreeningLedgerResult(artifact.result.verdict.value)


def read_ledger_lines(
    ledger: TrialLedgerAccess, purpose: str, design: str = "D46 §6.3"
) -> TrialLedgerContents:
    """台帳を読む（読めなければ `TrialLedgerStop`。`purpose` は止まる理由の続き、`design` は決まりの
    節）。事前スクリーニングの行と段の行（`stage_ledger`）が使う。"""
    contents = ledger.read_trial_ledger()
    if isinstance(contents, TrialLedgerReadFailure):
        line = "" if contents.line_number is None else f" at line {contents.line_number}"
        raise TrialLedgerStop(
            f"the trial ledger cannot be read ({contents.kind.value}{line}: {contents.detail});"
            f" {purpose} ({design})"
        )
    return contents


def append_ledger_line(
    ledger: TrialLedgerAccess, line: TrialLedgerLine, purpose: str, design: str = "D46 §6.3"
) -> None:
    """行を 1 つ足す（断られたら `TrialLedgerStop`）。"""
    appended = ledger.append_trial_ledger(line)
    if isinstance(appended, TrialLedgerAppendRefused):
        raise TrialLedgerStop(
            f"the trial ledger refused the line ({appended.kind.value}: {appended.detail});"
            f" {purpose} ({design})"
        )
    if appended != line:
        raise KernelValueError("append_trial_ledger returned another line")


def append_finished_line(
    ledger: TrialLedgerAccess,
    started: TrialLedgerLine,
    finished: TrialLedgerEntry,
    purpose: str,
    design: str = "D46 §6.3",
) -> TrialLedgerLine:
    """始めの行 `started` に続く終わりの行を足す（始めの行が無い・終わりの行がもうある・断られた
    ときは `TrialLedgerStop`）。"""
    entry = started.entry
    contents = read_ledger_lines(ledger, purpose, design)
    if started_line_of(contents.lines, entry.experiment_id, entry.execution) != started:
        raise TrialLedgerStop(
            f"the ledger does not have the STARTED line of ({entry.experiment_id},"
            f" {entry.execution}); {purpose} ({design})"
        )
    if has_finished_line(contents.lines, entry.experiment_id, entry.execution):
        raise TrialLedgerStop(
            f"the ledger already has a FINISHED line of ({entry.experiment_id},"
            f" {entry.execution}); {purpose} ({design})"
        )
    line = TrialLedgerLine.of(finished, last_digest(contents.lines))
    append_ledger_line(ledger, line, purpose, design)
    return line


def start_screening(
    ledger: TrialLedgerAccess, facts: ScreeningLedgerFacts, *, execution_nonce: str
) -> TrialLedgerLine:
    """開始の行を足す（最初の run の前）。書けなければ `TrialLedgerStop`。"""
    stopped = "the screening did not start (no run started)"
    contents = read_ledger_lines(ledger, stopped)
    experiment_id = screening_ledger_experiment_id(
        experiment_name=facts.experiment_name,
        experiment_version=facts.experiment_version,
        screening_version=facts.screening_version,
        plan=facts.plan,
        period=facts.period,
    )
    entry = TrialLedgerEntryV6(
        schema_version=TRIAL_LEDGER_SCHEMA_VERSION,
        event=TrialLedgerEvent.STARTED,
        experiment_id=experiment_id,
        execution=next_execution(contents.lines, experiment_id),
        execution_nonce=execution_nonce,
        experiment_name=f"{SCREENING_EXPERIMENT_PREFIX}{facts.experiment_name}",
        experiment_version=facts.experiment_version,
        strategy_id=facts.strategy_id,
        basis=facts.basis,
        trial_count=facts.plan.trial_count,
        search_plan_digest=digest(facts.plan),
        validation_intervals=(facts.period,),
        final_holdout=facts.final_holdout,
        purpose=facts.purpose,
        lineage=None,
        status=None,
        verdict=None,
        frequency_class=None,
        results=None,
        kind=LedgerRowKind.SCREENING,
        screening_result=None,
        screening_artifact_digest=None,
    )
    line = TrialLedgerLine.of(entry, last_digest(contents.lines))
    append_ledger_line(ledger, line, stopped)
    return line


def finish_screening(
    ledger: TrialLedgerAccess,
    started: TrialLedgerLine,
    *,
    result: ScreeningLedgerResult,
    artifact_digest: ContentDigest,
) -> TrialLedgerLine:
    """終わりの行を足す（`screening.json` を書いた後）。書けなければ `TrialLedgerStop`。"""
    stopped = "the screening failed: its result has no FINISHED line and is not used"
    entry = started.entry
    if not isinstance(entry, TrialLedgerEntryV3):
        raise KernelValueError("finish_screening requires the STARTED line of a screening")
    finished = finished_screening_entry(entry, result=result, artifact_digest=artifact_digest)
    return append_finished_line(ledger, started, finished, stopped)
