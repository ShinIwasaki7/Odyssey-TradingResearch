"""段 1 つを軽い形で実行する結線（D45 §4.5・§20.6。実装 B-2）。

カードの最初の版の記録（`runs/experiments/<実験>/v1/`）を読み、段の戦略で、最初の版が期間ごとに選んだ
設定のまま、検証区間と経路だけを実行して、結果のファイルを `v1/stages/` に新しく書く。**業務
ロジックは持たない**（D01 §7）: 何を実行するかは `evaluation.domain.stage_run.plan_stage`、計算は
`evaluation.application.stage_execution`、台帳の行は `evaluation.application.stage_ledger` が
決める。

順番:

1. 最初の版の記録票・結末の記録・選定の記録を読む。改変があれば `ConfigError`。
2. 結果のファイルが既にあれば `FileExistsError`（何も実行しない）。
3. いまのプログラム・依存・環境を、比べる相手と照合する（仮決定 c・l）。相手は最初の版。固定済みの
   押し目のカード（`compare_with_rerun`）だけは、実行し直したカードの行（決定 B2-1）で、台帳に
   その結果のファイルの終わりの行があること。違えば実行しない。
4. 計画を作る（`plan_stage`）。実行できなければ理由を返す。
5. カードの設定を今のプログラムで組み立て直し、最初の版の記録票と同じ試行になることを確かめる。
6. 段の戦略を読み、要約値が事前登録の値と同じことを確かめ、カードの試行の番号のまま組み立てる。
7. 試行台帳の始めの行 → 計算 → 結果のファイル → 試行台帳の終わりの行。

run の判断履歴は `v1/stages/` の下の一時の保存先に書き、終わったら消す（`runs/<run_id>/` には何も
残さない）。最初の版の記録は書き換えない。選定・判定・レポートには渡らない（決定 D45-8）。
"""

from __future__ import annotations

import hashlib
import secrets
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from odyssey_fx.app.composition import (
    _minute_bars_of,
    _prepare_search,
    _prepare_trial,
    _run_evaluations,
    _search_wiring,
    _SearchParts,
    _swap_tables_root,
    _tampering,
    code_digest,
    comparison_basis,
    env_digest,
    lock_digest,
    recompute_experiment_id,
    trial_ledger_place,
)
from odyssey_fx.app.config import ConfigError
from odyssey_fx.app.config.experiment_v2 import (
    TEXT_ROLES,
    ExperimentV2,
    experiment_v2_from_texts,
)
from odyssey_fx.app.config.strategy_file import load_strategy_file
from odyssey_fx.app.parallel_search import execution_lock
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemExperimentStore,
    ensure_experiment_directory,
    experiment_directory,
    read_experiment_manifest,
    read_experiment_outcome,
    read_selections,
)
from odyssey_fx.evaluation.adapters.stage_artifact import (
    STAGES_DIRECTORY,
    card_outcome_digest,
    read_stage_result,
    stage_result_path,
    write_stage_result,
)
from odyssey_fx.evaluation.application.prepared_search import PreparedSearch, PreparedTrial
from odyssey_fx.evaluation.application.screening_ledger import TrialLedgerAccess
from odyssey_fx.evaluation.application.search_execution import SearchExecution
from odyssey_fx.evaluation.application.stage_execution import StageRecords, run_stage_variant
from odyssey_fx.evaluation.application.stage_ledger import (
    StageLedgerFacts,
    finish_stage,
    stage_is_recorded,
    start_stage,
)
from odyssey_fx.evaluation.domain.experiment import ExperimentManifest, ExperimentOutcome
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_VERSIONS
from odyssey_fx.evaluation.domain.search import StageLedgerResult, stage_ledger_experiment_id
from odyssey_fx.evaluation.domain.splits import SplitSpec
from odyssey_fx.evaluation.domain.stage_run import (
    CARD_RERUN,
    ProgramDigests,
    StagePlan,
    StageRefusal,
    StageRefusalReason,
    StageRow,
    StageRunResult,
    StageVariantResult,
    plan_stage,
    stage_assignment,
)
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.digest import strategy_ref_for

__all__ = ["StageRequest", "StageRunOutcome", "run_stage"]

#: 段は最初の版にだけ作る（決定 D45-4）。
_CARD_VERSION: Final = 1
#: run の判断履歴を書く一時の保存先の名前の頭（`v1/stages/` の下。終わったら消す）。
_WORK_PREFIX: Final = ".work-"


@dataclass(frozen=True, slots=True)
class StageRequest:
    """実行する段 1 つ。

    - `experiment_name`: カードの実験の名前。
    - `row`: 段か、実行し直すカードの行（`CARD_RERUN`。`strategy_text` は `None`）。
    - `strategy_text`・`strategy_digest`・`dropped_axes`: 段の戦略の宣言の本文、事前登録の要約値、
      段で使わない格子の軸。実行し直すカードの行では、記録票の戦略をそのまま使う。
    - `compare_with_rerun`: カードの行も今のプログラムで実行し直して比べるカードか（決定 B2-1。
      固定済みの押し目の戦略だけ）。
    """

    experiment_name: str
    row: StageRow
    strategy_text: str | None = None
    strategy_digest: str | None = None
    dropped_axes: tuple[tuple[str, str], ...] = ()
    compare_with_rerun: bool = False

    def __post_init__(self) -> None:
        given = (self.strategy_text is not None, self.strategy_digest is not None)
        if self.row == CARD_RERUN:
            if any(given) or self.dropped_axes or not self.compare_with_rerun:
                raise KernelValueError(
                    "実行し直すカードの行は、段の戦略を持たず、実行し直して比べるカードにだけある"
                )
        elif not all(given):
            raise KernelValueError("段には、戦略の宣言の本文と事前登録の要約値が要る")


@dataclass(frozen=True, slots=True)
class StageRunOutcome:
    """段 1 つを実行した成果（コマンドが表示に使う。成績の値は表示しない）。"""

    result: StageRunResult
    path: Path
    ledger_execution: int
    elapsed_seconds: float


def _read_card(directory: Path) -> tuple[ExperimentManifest, ExperimentOutcome | None]:
    try:
        manifest = read_experiment_manifest(directory)
        outcome = read_experiment_outcome(directory)
    except KernelValueError as exc:
        raise ConfigError(f"最初の版の記録票か結末の記録を読めない: {exc}") from exc
    if not manifest.is_search:
        raise ConfigError("段は探索の実験の最初の版にだけ作る（D45 §4.4）")
    if outcome is not None and (tampered := _tampering(manifest, outcome)) is not None:
        raise ConfigError(f"最初の版の記録が書き換わっている: {tampered}")
    return manifest, outcome


def _file_digest(path: Path) -> ContentDigest:
    return ContentDigest.sha256(hashlib.sha256(path.read_bytes()).hexdigest())


def _program_refusal(
    directory: Path,
    request: StageRequest,
    manifest: ExperimentManifest,
    outcome: ExperimentOutcome,
    program: ProgramDigests,
    ledger: TrialLedgerAccess,
) -> StageRefusal | None:
    """比べる相手が使えて、プログラム・依存・環境の 3 つが同じか（仮決定 c・l、決定 B2-1）。

    実行し直したカードの行は、台帳にその結果のファイルの終わりの行があるときだけ使う。
    """
    if request.row == CARD_RERUN:
        return None
    if request.compare_with_rerun:
        rerun = read_stage_result(directory, CARD_RERUN)
        if rerun is None:
            return StageRefusal(
                StageRefusalReason.CARD_RERUN_MISSING, "カードの行をまだ実行し直していない"
            )
        if rerun.failure is not None:
            return StageRefusal(
                StageRefusalReason.CARD_RERUN_FAILED,
                f"実行し直したカードの行が「出せない」で終わっている（{rerun.failure}）",
            )
        path = stage_result_path(directory, CARD_RERUN, rerun.card_outcome)
        recorded = stage_ledger_experiment_id(
            card=manifest.experiment_id,
            card_outcome=rerun.card_outcome,
            stage=CARD_RERUN.name,
            strategy=manifest.strategy_ref,
        )
        if not stage_is_recorded(ledger, recorded, _file_digest(path)):
            return StageRefusal(
                StageRefusalReason.CARD_RERUN_NOT_RECORDED,
                "実行し直したカードの行の結果のファイルに合う終わりの行が、試行台帳に無い",
            )
        other, name = rerun.program, "実行し直したカードの行"
    else:
        other, name = ProgramDigests.of_outcome(outcome), "最初の版"
    if different := program.differences(other):
        return StageRefusal(
            StageRefusalReason.PROGRAM_DIFFERS, f"{name}と環境が違う（{'・'.join(different)}）"
        )
    return None


def _plan(
    directory: Path,
    request: StageRequest,
    manifest: ExperimentManifest,
    outcome: ExperimentOutcome,
) -> StagePlan | StageRefusal:
    split = manifest.split
    if not isinstance(split, SplitSpec):  # pragma: no cover - 探索の記録票は必ず持つ
        raise ConfigError("最初の版の記録票は期間分割を持たない")
    ran = () if outcome.search is None else tuple(outcome.search.variants.items())
    try:
        recorded = {variant: read_selections(directory, variant) for variant, _ in ran}
    except KernelValueError as exc:
        return StageRefusal(
            StageRefusalReason.SELECTION_RECORDS_DIFFER, f"選定の記録を読めない: {exc}"
        )
    return plan_stage(outcome, recorded, split.folds, manifest.trials, request.dropped_axes)


def _stage_strategy(request: StageRequest, loaded: ExperimentV2) -> StrategyDefinition:
    """段の戦略（要約値が事前登録と違えば `ConfigError`。仮決定 f・g）。"""
    if request.strategy_text is None:
        return loaded.body.strategy
    strategy = load_strategy_file(
        Path(f"{request.row.name}.yaml"),
        INITIAL_CATALOG,
        loaded.environment.timeframe_defs,
        text=request.strategy_text,
    )
    if strategy_ref_for(strategy).digest.hex != request.strategy_digest:
        raise ConfigError("段の戦略の要約値が、事前登録の値と違う（D45 §20.1 の仮決定 f・g）")
    return strategy


def _stage_parts(
    request: StageRequest, loaded: ExperimentV2, card: _SearchParts
) -> tuple[ExperimentV2, _SearchParts]:
    """段の戦略で組み立てた、計算の部品の入力。

    試行の番号はカードのまま（`plan_stage` の番号と同じ物を指す）。記録票の試行の割当もカードの
    ままにし、外した軸はコンパイルにだけ当てない。この記録票は計算の部品に渡すだけで、保存しない。
    """
    prepared = card.prepared
    strategy = _stage_strategy(request, loaded)
    stage_loaded = replace(loaded, body=replace(loaded.body, strategy=strategy))
    search = stage_loaded.search
    if search is None:  # pragma: no cover - 探索の実験だけを受ける
        raise ConfigError("段は探索の実験の最初の版にだけ作る（D45 §4.4）")
    timeframes = {item.ref: item for item in loaded.environment.timeframe_defs.values()}
    trials: list[PreparedTrial] = []
    for trial in prepared.trials:
        built = _prepare_trial(
            index=trial.plan.trial_index,
            assignment=stage_assignment(trial.plan.assignment, request.dropped_axes),
            search=search,
            loaded=stage_loaded,
            timeframes=timeframes,
            registry=INITIAL_CATALOG,
            refs=card.refs,
            environment=(prepared.code_digest, prepared.lock_digest, prepared.env_digest),
        )
        trials.append(replace(built, plan=replace(built.plan, assignment=trial.plan.assignment)))
    manifest = replace(
        prepared.manifest,
        strategy_ref=strategy_ref_for(strategy),
        trials=tuple(trial.plan for trial in trials),
    )
    stage_prepared: PreparedSearch = replace(prepared, manifest=manifest, trials=tuple(trials))
    return stage_loaded, replace(card, prepared=stage_prepared)


def _compute(
    loaded: ExperimentV2,
    parts: _SearchParts,
    outcome: ExperimentOutcome,
    *,
    work_base: Path,
    swap_tables_root: Path,
    notify: Callable[[str], None] | None,
) -> tuple[StageVariantResult, ...]:
    """最初の版が実行した組だけを、組の順に計算する（決定 B2-2）。判断履歴は終わったら消す。"""
    if outcome.search is None:  # pragma: no cover - 計画を作れた版は組の結果を持つ
        raise KernelValueError("最初の版に組の結果が無い")
    work_root = Path(tempfile.mkdtemp(prefix=_WORK_PREFIX, dir=work_base))
    try:
        runner, planner = _search_wiring(loaded, parts, work_root, swap_tables_root)
        records = StageRecords()
        work = SearchExecution(
            prepared=parts.prepared,
            store=records,
            runner=runner,
            runs=_run_evaluations(parts, work_root),
            segments=planner,
            minute_bars=_minute_bars_of(loaded, parts, runner),
        )
        results = []
        for variant, side in outcome.search.variants.items():
            if notify is not None:
                notify(f"段の計算: {variant.value} の組の検証区間と経路を実行する")
            results.append(run_stage_variant(work, records, variant, side.selections))
        runner.release()
        return tuple(results)
    finally:
        shutil.rmtree(work_root, ignore_errors=True)


def run_stage(
    request: StageRequest,
    *,
    artifacts_root: Path,
    snapshots_root: Path,
    repo_root: Path,
    ledger_switched: bool,
    ledger_root: Path | None = None,
    swap_tables_root: Path | None = None,
    notify: Callable[[str], None] | None = None,
) -> StageRunOutcome | StageRefusal:
    """段 1 つを実行し、結果のファイルを書く（実行できなければ、何も書かずに理由を返す）。

    `artifacts_root` は最初の版の成果物の基点（`runs/` の親）、`swap_tables_root` はスワップの値の
    版の保存先（省くと `experiment run` と同じ既定）。試行台帳の行を書けなければ `TrialLedgerStop`。
    `ledger_root` は、試行台帳の宣言と台帳だけを読み書きするルートディレクトリ（省くと `repo_root`。
    D71 §7.6）。プログラム・設定・`uv.lock` は、渡しても `repo_root` から読む。

    `ledger_switched` は、試行台帳の版の切り替えの手順（D45 §20.6.3）を踏んだ印。段の行が 1 行でも
    入ると、古いプログラムは台帳を読めなくなるので、偽なら何も読み書きせずに `ConfigError`。
    """
    if ledger_switched is not True:
        raise ConfigError(
            "試行台帳の版の切り替えの手順を踏んだ印が無いので、何も実行しない（D45 第20.6.3節。"
            "Voyager Research Engine が止まって走っている計算が 0 本、送っていない台帳の行が無い、"
            "Voyager Research Engine の worktree と手で使う作業場所が段の行を読める main、の 3 つを"
            "確かめてから付ける）"
        )
    started_at = time.monotonic()
    directory = experiment_directory(artifacts_root, request.experiment_name, _CARD_VERSION)
    if not directory.is_dir():
        raise ConfigError(f"最初の版の記録が無い: {directory}")
    ensure_experiment_directory(artifacts_root, directory)
    with execution_lock(directory):
        manifest, outcome = _read_card(directory)
        if outcome is None:
            return StageRefusal(
                StageRefusalReason.CARD_PATH_NOT_FINISHED, "最初の版の結末の記録が無い"
            )
        card_outcome = card_outcome_digest(directory)
        place = stage_result_path(directory, request.row, card_outcome)
        if place.exists() or place.is_symlink():
            raise FileExistsError(f"段の結果が既にあるので、何も実行しない: {place}")
        ledger_root = repo_root if ledger_root is None else ledger_root
        ledger = FileSystemExperimentStore(
            root=artifacts_root,
            experiment_name=manifest.experiment_name,
            experiment_version=manifest.experiment_version,
            identity_of=recompute_experiment_id,
            repo_root=ledger_root,
            trial_ledger=trial_ledger_place(ledger_root),
        )
        program = ProgramDigests(code_digest(), lock_digest(repo_root), env_digest())
        refusal = _program_refusal(directory, request, manifest, outcome, program, ledger)
        if refusal is not None:
            return refusal
        plan = _plan(directory, request, manifest, outcome)
        if isinstance(plan, StageRefusal):
            return plan

        loaded = experiment_v2_from_texts(
            {role: manifest.file(role).text for role in TEXT_ROLES},
            {item.role.removeprefix("symbol:"): item.text for item in manifest.symbol_files()},
            registry=INITIAL_CATALOG,
            metric_set_versions=METRIC_SET_VERSIONS,
        )
        card = _prepare_search(
            loaded=loaded,
            snapshots_root=snapshots_root,
            repo_root=repo_root,
            registry=INITIAL_CATALOG,
        )
        if card.prepared.manifest.trials != manifest.trials:
            return StageRefusal(
                StageRefusalReason.CARD_NOT_REBUILT,
                "今のプログラムで組み立て直したカードの設定が、最初の版の記録票と違う",
            )
        card = replace(card, prepared=replace(card.prepared, manifest=manifest))
        stage_loaded, parts = _stage_parts(request, loaded, card)
        basis = comparison_basis(parts.prepared, parts.refs, parts.inputs)
        if basis is None:
            raise ConfigError("段の戦略が、どの設定でもコンパイルに通らない（D45 §4.2）")

        line = start_stage(
            ledger,
            StageLedgerFacts(
                card=manifest,
                card_outcome=card_outcome,
                row=request.row,
                plan=plan,
                basis=basis,
            ),
            execution_nonce=secrets.token_hex(16),
        )
        result = StageRunResult(
            experiment_id=manifest.experiment_id,
            card_outcome=card_outcome,
            row=request.row,
            strategy_digest=parts.prepared.manifest.strategy_ref.digest,
            program=program,
            variants=_compute(
                stage_loaded,
                parts,
                outcome,
                work_base=ensure_experiment_directory(artifacts_root, directory / STAGES_DIRECTORY),
                swap_tables_root=_swap_tables_root(snapshots_root, swap_tables_root),
                notify=notify,
            ),
        )
        path = write_stage_result(artifacts_root, request.experiment_name, result)
        finish_stage(
            ledger,
            line,
            result=StageLedgerResult.AVAILABLE
            if result.failure is None
            else StageLedgerResult.UNAVAILABLE,
            result_digest=_file_digest(path),
        )
    return StageRunOutcome(
        result=result,
        path=path,
        ledger_execution=line.entry.execution,
        elapsed_seconds=time.monotonic() - started_at,
    )
