"""前さばきのコマンドの結線（`experiment screen`。D46 §3.1・§3.7・§9.1。実装 PR 2）。

カード 1 枚の版 1 の探索の実験設定から、前さばきの成果物（`screening.json`・`screening.md`）を
作る。**業務ロジックは持たない**（D01 §7）。ここにあるのは「どの実装をどの設定で結線するか」だけで、
合図の読み取りと比べは `evaluation.application.screening_stage`、値の計算は
`evaluation.domain.screening`・`screening_moves` が決める。

1. 前さばきの期間 = 最初の選定区間（`screening_period`。決定 D46-3）。
2. 標準の組の snapshot だけを開く（決定 D46-P11。候補の組の snapshot は開かない）。
3. 試行ごとに、探索の実験と同じ組み立て（`_prepare_trial`）でコンパイルし、記録票に固定する単位
   （標準の組・最初の選定区間の fold・選定区間・その試行）と**同じ `RunConfig`** で普通の run を
   走らせる（決定 D46-2 (a)。エンジン・部品・as-of の読み出しは本番と同じ）。
4. run の判断履歴は作業場（`--out` の下の一時の置き場）に書き、合図を読んだらすぐに消す
   （決定 D46-8 (a)、§11.1 の S-7。実装 PR 2 の仮置き 2）。`runs/<run_id>/` には何も残さない。
5. 1 分足と 1 時間足を、D44 の 1 分足の読み口（区間の制限つき）で前さばきの期間だけ読み、比べる。
6. `--out` に `screening.md` と `screening.json` を新しく書く（既にあれば何も書かずに止める）。
7. 最初の run の前に試行台帳へ開始の行を、`screening.json` を書いた後に終わりの行を足す（D46
   第6.3節。人間の決定 2026-12-24）。どちらかを書けなければ `TrialLedgerStop`（前さばきの失敗）。
   コンパイルが通った試行が無いときは、run をせず区間を見ないので行を書かない。

前さばきは探索の実験の記録票・本番の実験の台帳の行・選定・判定・結果のダイジェストのどれにも
触れない（D46 §3.8 の 4）。
"""

from __future__ import annotations

import hashlib
import json
import resource
import secrets
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from odyssey_fx.app.composition import (
    SPREAD_TABLES_DIRECTORY_NAME,
    BarSurfaces,
    SnapshotInputs,
    _MinuteReadParts,
    _OneVariant,
    _open_variant_conversion,
    _open_variant_inputs,
    _PerVariant,
    _prepare_trial,
    _publication_log,
    _research_surfaces,
    _run_use_case,
    _RunPlan,
    _search_refs,
    _SearchMinuteBars,
    _spread_table_of,
    _swap_table_of,
    _swap_tables_root,
    code_digest,
    env_digest,
    git_state,
    lock_digest,
    recompute_experiment_id,
    screening_comparison_basis,
    trial_ledger_place,
)
from odyssey_fx.app.config import ConfigError
from odyssey_fx.app.config.experiment_v2 import ExperimentV2
from odyssey_fx.backtest.trace.manifest import config_digest_of
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.refs import run_id as run_id_of
from odyssey_fx.common.symbol import SymbolSpec
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemExperimentStore,
    FileSystemResultRepository,
)
from odyssey_fx.evaluation.adapters.screening_artifact import write_screening
from odyssey_fx.evaluation.application.screening_ledger import (
    ScreeningLedgerFacts,
    finish_screening,
    screening_ledger_result,
    start_screening,
)
from odyssey_fx.evaluation.application.screening_stage import (
    HOURLY_TIMEFRAME_ID,
    ScreeningArtifact,
    ScreeningMeta,
    TrialSignals,
    entry_signals,
    screen_card,
    unavailable_screening,
)
from odyssey_fx.evaluation.domain.screening_moves import screening_period
from odyssey_fx.evaluation.domain.search import (
    ParameterAssignment,
    TrialLedgerLine,
    TrialPhase,
    enumerate_assignments,
)
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ComponentRegistry

__all__ = ["ScreeningOutcome", "require_first_version", "run_screening"]

#: 前さばきで走らせる組（決定 D46-P11）。
SCREENING_VARIANT: Final = Variant.STANDARD

#: 作業場の名前の頭（`--out` の下。合図を読んだら消す。実装 PR 2 の仮置き 2）。
_WORK_PREFIX: Final = ".screening-work-"


@dataclass(frozen=True, slots=True)
class _ScreeningParts:
    """1 分足の読み口の材料（標準の組の入力一式と銘柄仕様。`_MinuteReadParts` を満たす）。"""

    inputs: _PerVariant[SnapshotInputs]
    spec: SymbolSpec


@dataclass(frozen=True, slots=True)
class ScreeningOutcome:
    """前さばきのコマンドの成果（CLI が表示に使う。成績の数値は持たない）。"""

    artifact: ScreeningArtifact
    json_path: Path
    markdown_path: Path
    elapsed_seconds: float
    peak_memory_bytes: int
    #: 試行台帳の実行番号（行を書かなかったとき、つまり run を作れる試行が無いときは `None`）。
    ledger_execution: int | None


def _assignment_text(assignment: ParameterAssignment) -> str:
    """試行の割当の表示（レポートの試行の表示と同じ形。例: `m15_ema.period=10`）。"""
    return "、".join(
        f"{instance}.{parameter}={json.dumps(value.value, ensure_ascii=False)}"
        for instance, parameter, value in assignment.values
    )


def require_first_version(version: int) -> None:
    """前さばきは版 1 だけに当てる（決定 D46-P10）。版 2 以上は、snapshot を開く前に拒否する。"""
    if version != 1:
        raise ConfigError(
            f"前さばきは版 1 の実験設定だけを受ける（決定 D46-P10）。渡された版: {version}"
        )


def _peak_memory_bytes() -> int:
    """このプロセスの最大の常駐メモリ（macOS はバイト、Linux はキロバイトで返る）。"""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(peak) if sys.platform == "darwin" else int(peak) * 1024


@contextmanager
def _output_place(out_dir: Path) -> Iterator[None]:
    """成果物の置き場を作り、途中で止まったら、ここで作った空の置き場を消す。

    前さばきが構造エラー（期間の外を読もうとした）やエンジンの例外で止まると、成果物を書く前に
    抜ける。そのとき、このコマンドが作った置き場が空なら消す（空の置き場を残さない）。前からあった
    置き場と、中身のある置き場は消さない。
    """
    created = not out_dir.exists()
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        yield
    except BaseException:
        if created and out_dir.is_dir() and not any(out_dir.iterdir()):
            out_dir.rmdir()
        raise


def _notify(notify: Callable[[str], None] | None, text: str) -> None:
    if notify is not None:
        notify(text)


def run_screening(
    *,
    loaded: ExperimentV2,
    snapshots_root: Path,
    out_dir: Path,
    repo_root: Path,
    card_id: str,
    screening_version: int = 1,
    attempt: int | None = None,
    launch_id: str | None = None,
    swap_tables_root: Path | None = None,
    registry: ComponentRegistry = INITIAL_CATALOG,
    notify: Callable[[str], None] | None = None,
) -> ScreeningOutcome:
    """カード 1 枚の前さばきを走らせ、`out_dir` に成果物を書く（D46 §3.1）。

    `loaded` は版 1 の探索の実験設定（事前登録で main に入ったもの）。`card_id` はカードの識別子
    （乱数の種の材料。決定 D46-P8）。`attempt` と `launch_id` は実行器の試みの番号と起動の記録の
    識別子（成果物に写す。D46 §8.2）。`out_dir` に成果物が既にあれば何も走らせずに
    `FileExistsError`。試行台帳の行を書けなければ `TrialLedgerStop`（開始の行なら run を 1 つも
    始めていない。終わりの行なら成果物は `out_dir` に残るが、使わない）。
    """
    started = time.monotonic()
    search = loaded.search
    if search is None:
        raise ConfigError(
            "前さばきは探索の実験（search_plan が NONE でない）だけを受ける（D46 §3.1）"
        )
    require_first_version(loaded.body.version)
    for name in ("screening.json", "screening.md"):
        if (out_dir / name).exists():
            raise FileExistsError(f"{out_dir / name} already exists (D46 §8.2)")
    period = screening_period(search.split.folds)
    first_fold = next(fold for fold in search.split.folds if fold.train == period)
    experiment = loaded.body
    environment = loaded.environment

    inputs = _open_variant_inputs(loaded, snapshots_root, SCREENING_VARIANT)
    conversion = (
        None
        if search.conversion_snapshots is None
        else _open_variant_conversion(loaded, snapshots_root, SCREENING_VARIANT, inputs)
    )
    spec, refs = _search_refs(loaded)
    symbol_spec_ref, calendar_ref, timeframe_refs = refs
    code = code_digest()
    lock = lock_digest(repo_root)
    env = env_digest()
    commit, dirty = git_state(repo_root)
    body = loaded.body_of(SCREENING_VARIANT)
    publication_log = _publication_log(inputs, body.with_run_interval(search.standard.split.range))
    swap_table = _swap_table_of(
        experiment.swap_table_ref, _swap_tables_root(snapshots_root, swap_tables_root)
    )
    # 幅の表を使う実験は、探索の実験の単位の run と同じ置き場（スワップの値の版の置き場と同じ
    # 親の下）から表の版を読み、前さばきの run と 1 分足の価格に同じ表を使う（D50 第8.3節、
    # 決定 P11）。
    spread_table = _spread_table_of(
        experiment.spread_table_ref,
        _swap_tables_root(snapshots_root, swap_tables_root).parent / SPREAD_TABLES_DIRECTORY_NAME,
    )
    timeframes = {definition.ref: definition for definition in environment.timeframe_defs.values()}
    prepared_trials = [
        _prepare_trial(
            index=index,
            assignment=assignment,
            search=search,
            loaded=loaded,
            timeframes=timeframes,
            registry=registry,
            refs=refs,
            environment=(code, lock, env),
        )
        for index, assignment in enumerate(enumerate_assignments(search.plan))
    ]
    basis = screening_comparison_basis(
        loaded,
        prepared_trials,
        refs=refs,
        environment=(code, lock, env),
        snapshots_root=snapshots_root,
    )
    ledger = FileSystemExperimentStore(
        root=out_dir,
        experiment_name=experiment.experiment_id,
        experiment_version=experiment.version,
        identity_of=recompute_experiment_id,
        repo_root=repo_root,
        trial_ledger=trial_ledger_place(repo_root),
    )
    line: TrialLedgerLine | None = None

    with _output_place(out_dir):
        if basis is not None:
            # 記録できない実行で区間を見ない（D09 §10.10、決定 D46-Q5・D46-Q8）: 最初の run の前。
            line = start_screening(
                ledger,
                ScreeningLedgerFacts(
                    experiment_name=experiment.experiment_id,
                    experiment_version=experiment.version,
                    screening_version=screening_version,
                    strategy_id=basis.standard.strategy_ref.strategy_id,
                    basis=basis,
                    plan=search.plan,
                    period=period,
                    final_holdout=search.final_holdout,
                    purpose=search.standard.purpose,
                ),
                execution_nonce=secrets.token_hex(16),
            )
        work_root = Path(tempfile.mkdtemp(prefix=_WORK_PREFIX, dir=out_dir))
        trials: list[TrialSignals] = []
        rejected: list[int] = []
        unavailable: str | None = None
        # 足から作った読み取りの面。最初の run で 1 回だけ作り、全部の試行の run に渡す
        # （D65 第3.2節の 10）。
        surfaces: BarSurfaces | None = None
        try:
            for prepared in prepared_trials:
                index = prepared.plan.trial_index
                if prepared.compiled is None:
                    rejected.append(index)
                    continue
                config = next(
                    config
                    for unit, config in prepared.run_configs
                    if unit.variant is SCREENING_VARIANT
                    and unit.phase is TrialPhase.TRAIN
                    and unit.fold_index == first_fold.fold_index
                )
                if config.run_interval != period:  # pragma: no cover - 単位の区間は fold の選定区間
                    raise ConfigError("前さばきの run の区間が最初の選定区間と違う（D46 §3.5）")
                config_digest = config_digest_of(
                    config,
                    symbol_spec_ref=symbol_spec_ref,
                    calendar_ref=calendar_ref,
                    timeframe_def_refs=timeframe_refs,
                )
                run_id = run_id_of(config_digest, code, lock, env)
                # 探索の実験の単位の run（`_SearchRunner.run`）と同じ組み立て（同じ設定・
                # 同じ公開記録・同じ換算とスワップの入力）。
                plan = _RunPlan(
                    experiment=replace(body.with_run_interval(period), account=config.account),
                    calendar=environment.calendar,
                    inputs=inputs,
                    spec=spec,
                    compiled=prepared.compiled,
                    config=config,
                    config_digest=config_digest,
                    symbol_spec_ref=symbol_spec_ref,
                    calendar_ref=calendar_ref,
                    timeframe_refs=timeframe_refs,
                    code=code,
                    lock=lock,
                    environment=env,
                    run_id=run_id,
                    git_commit=commit,
                    git_dirty=dirty,
                    publication_log=publication_log,
                    repo_root=repo_root,
                    conversion_inputs=conversion,
                    swap_table=swap_table,
                    spread_table=spread_table,
                )
                work = work_root / f"trial-{index}"
                _notify(
                    notify,
                    f"前さばき: 試行 {index} の run を走らせる（{period.start}〜{period.end}）",
                )
                try:
                    if surfaces is None:
                        surfaces = _research_surfaces(plan)
                    result = _run_use_case(plan, surfaces, work, replace=False).run(
                        config, prepared.compiled
                    )
                    read = (
                        entry_signals(FileSystemResultRepository(root=work), run_id)
                        if result.status is RunStatus.COMPLETED
                        else f"the run ended with {result.status.value}"
                    )
                finally:
                    # 判断履歴は合図を読んだらすぐに消す（runs/ に残さない。§11.1 の S-7）。
                    shutil.rmtree(work, ignore_errors=True)
                if isinstance(read, str):
                    unavailable = f"試行 {index} の前さばきの run から合図を読めない: {read}"
                    break
                trials.append(
                    TrialSignals(
                        trial_index=index,
                        assignment=_assignment_text(prepared.plan.assignment),
                        run_id=run_id,
                        signals=read,
                    )
                )
        finally:
            shutil.rmtree(work_root, ignore_errors=True)
        surfaces = None  # run は終わった。合図の比べは 1 分足の読み口だけを使う。

        parts: _MinuteReadParts = _ScreeningParts(
            inputs=_OneVariant(SCREENING_VARIANT, inputs), spec=spec
        )
        logs = _OneVariant(SCREENING_VARIANT, publication_log)
        minute_source = _SearchMinuteBars(
            loaded=loaded, parts=parts, publication_logs=logs, spread_table=spread_table
        )
        hour_source = _SearchMinuteBars(
            loaded=loaded,
            parts=parts,
            publication_logs=logs,
            timeframe_id=HOURLY_TIMEFRAME_ID,
            spread_table=spread_table,
        )
        meta = ScreeningMeta(
            card_id=card_id,
            experiment_name=experiment.experiment_id,
            experiment_version=experiment.version,
            screening_version=screening_version,
            attempt=attempt,
            launch_id=launch_id,
            variant=SCREENING_VARIANT,
            period=period,
        )
        if unavailable is not None:
            artifact = unavailable_screening(meta, rejected_trials=rejected, reason=unavailable)
        else:
            _notify(notify, "前さばき: 合図をランダムな時刻と比べる")
            artifact = screen_card(
                meta,
                trials=trials,
                rejected_trials=rejected,
                minute_source=minute_source,
                hour_source=hour_source,
            )
        json_path, markdown_path = write_screening(out_dir, artifact)
        if line is not None:
            finish_screening(
                ledger,
                line,
                result=screening_ledger_result(artifact),
                artifact_digest=ContentDigest.sha256(
                    hashlib.sha256(json_path.read_bytes()).hexdigest()
                ),
            )
    return ScreeningOutcome(
        artifact=artifact,
        json_path=json_path,
        markdown_path=markdown_path,
        elapsed_seconds=time.monotonic() - started,
        peak_memory_bytes=_peak_memory_bytes(),
        ledger_execution=None if line is None else line.entry.execution,
    )
