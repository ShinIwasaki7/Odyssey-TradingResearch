"""最終検証の本番の run を人工データで通す（D09 v0.6 案 §9.10.14・§9.10.11 の 1。R4b）。

T02 の人工データの作業場（`tests/fixtures/acceptance/t02_workspace.py`）で検証戦略 B の 2 試行の
探索の実験を 1 回実行し（研究履歴の成果物）、2024 年以降の封印の区分の partition を持つ人工の
snapshot（標準・候補の 2 組。足は、取引が起きる人工の値の表 `tests/fixtures/final_trades.py`
から作る。D55 第3節。**実データではない**。D09 §9.8 の例外）を置き、一時の bare リポジトリを
origin にして、本番の最終検証の run（`app.final_run.RecordedFinalRunner`）で段 1〜段 5 を通す。

確かめること（成績・指標の値は読まない。終了コード・理由の識別子・識別子・件数だけ。人工の run の
損益とスワップの額は、0 でないことだけを見る。D55 の決定 7）:

- 段 2 (f): 研究履歴の成果物から選定と判定を計算し直し、最終検証に進める試行を返す。成果物を
  書き換えると `RECOMPUTATION_MISMATCH`（何も書かない）。
- 段 2 (g): 組ごとの `RunConfig` は封印の並び（`sealed_reads`）を持ち、予測 `RunId` が実際の run と
  一致する（検査 P4F）。run manifest に並びが書かれる（D06 v1.18 案 §9.3）。
- 段 5: 両組の run と評価が `<out>/runs/<run_id>/` に書かれ、最終検証の記録と台帳の行が書かれる。
- どの run でも、完了した取引と仮決済が 1 件以上起きる（D55 第4節）。額そのものの正しさは単体の
  テスト（`test_swap_accrual.py`・`test_final_validation_v5.py`）が守る。
- **前の区分の守りの受け持ち**（D55 の決定 6）: 取引があるのは、封印の 2 つの区分のうち後の区分
  （取得の開始の後）だけである。前の区分の足の読み落としは、形によって受け持つ所が違う。run に
  渡し忘れる形と 0 本で読む形は、ツールが止まり、終了コード 0 の検査で落ちる。戦略にだけ見えない
  形は、日足の平均に要る 60 本（約半分が前の区分にある）がそろわず取引が 0 件になり、「1 件以上」の
  検査で落ちる。スワップの値の読み方は `tests/unit/app/test_final_swap.py` が両方の区分の週で
  受け持つ。

探索は、条件の線を緩めた研究ポリシー（`meeting_lines`）で両方の組が本当に「満たす」になる。候補の
事実は、その記録から読んだ物を使う。再計算は記録された結末記録と照合する。
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import shutil
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import polars as pl
import pytest

from odyssey_fx.app import final_run
from odyssey_fx.app.config.swap_successor import SEALED_SUCCESSOR_PATH
from odyssey_fx.app.conversion import conversion_supply
from odyssey_fx.app.final_run import RecordedFinalRunner
from odyssey_fx.app.final_validation import (
    EXIT_OK,
    EXIT_REFUSED,
    CandidateFacts,
    ExperimentCandidates,
    FinalMode,
    FinalRunPreparation,
    FinalValidationOutcome,
    FinalValidationRequest,
    derive_window,
    final_validate,
)
from odyssey_fx.app.final_validation_records import final_directory, read_final_ledger
from odyssey_fx.app.swap_sealed import SealedSwapAccepted, accept_sealed_swap
from odyssey_fx.backtest.application.run_backtest import ConversionSupply
from odyssey_fx.backtest.domain.positions import PositionStatus
from odyssey_fx.backtest.engine import loop
from odyssey_fx.backtest.trace.manifest import RunManifest
from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.backtest.trace.result import BacktestResult
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.adapters.fs_store import FileSystemResultRepository
from odyssey_fx.evaluation.application.ports import ColumnValueKind, TraceColumnSpec
from odyssey_fx.evaluation.domain.final_validation import (
    WINDOW_START,
    FinalReason,
    FinalWindow,
    SealedPartitionFact,
    WindowRefusal,
)
from odyssey_fx.evaluation.domain.search import SearchVerdict
from odyssey_fx.evaluation.domain.variant import VARIANTS, Paired, Variant
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.application.partition_digest import partition_digest_hex
from odyssey_fx.marketdata.domain.access import (
    AccessClass,
    HoldoutState,
    acquisition_start_after,
    sealed_partition_period,
)
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.integrity import (
    CheckKind,
    CheckResult,
    IntegrityReport,
    Severity,
)
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.snapshot import (
    Approval,
    Mt5AcquisitionRecord,
    Mt5ConversionRecord,
    PartitionId,
    PartitionRecord,
    SeriesManifest,
)
from odyssey_fx.marketdata.domain.swap_table import SwapTableRef
from odyssey_fx.marketdata.domain.time_rule import TimeRuleTableRef, TimeRuleVariant
from tests.fixtures.acceptance import t02_market
from tests.fixtures.acceptance.t02_workspace import T02Workspace, build_workspace, install_candidate
from tests.fixtures.evaluation.research_policies import (
    TEST_BASIS,
    append_registry_entry,
    meeting_lines,
    policy_v3_text,
    write_policy,
)
from tests.fixtures.evaluation.search_experiments import TWO_FOLD_SPLIT, write_search_experiment
from tests.fixtures.final_trades import sealed_bars
from tests.fixtures.final_validation import (
    forward_rules_config,
    window_config,
    write_fixation,
    write_review,
)
from tests.fixtures.git_origin import git, isolate_git, publish_repo
from tests.fixtures.strategy.strategy_b import HOURLY_SERIES
from tests.fixtures.synthetic import market
from tests.fixtures.synthetic import snapshots as synthetic

pytestmark = pytest.mark.repo_inputs("docs/design/time_rules/")

_SPLIT = TWO_FOLD_SPLIT.replace('train_length: "4d"', 'train_length: "2d"').replace(
    'validation_length: "4d"', 'validation_length: "2d"'
)
_SUFFICIENCY = (
    "  sufficiency:\n    classes:\n"
    '      - {name: ALL, min_train_trades_per_365d: "0", min_validation_trades_per_fold: 0,'
    " min_validation_trades_total: 1}"
)
_AXES = "    - {instance: m15_ema, parameter: period, values: [10, 20]}"
_ROOT = Path(__file__).resolve().parents[3]
# 最終検証を本番の run で通すので、人工の期間は約 1 年ではなく 13 週にする（D52 §3.4.1。決定 16）。
# 共有の部品（`tests/fixtures/final_validation.py`）の既定値はほかのテストが使うので変えず、ここから
# 短い値を渡す。約 1 年の長さ・年末年始・冬時間への戻りは単体のテストが受け持つ（D52 §3.4.3）。
#: 人工の取得の開始時点（封印の 2 つの区分の境目）と、それを導く人工の merge の時刻。
_MERGE_TIME = UtcTime.parse("2024-02-14T00:00:00Z")
ACQUISITION_START = acquisition_start_after(_MERGE_TIME)
#: 人工の候補の固定時点。
T_FIX = UtcTime.parse("2024-04-05T00:00:00Z")
#: 一時の作業場に写した前向き検証の規則の長さの下限と、固定の記録の長さ L（日数）。
_LENGTH_DAYS = 28
#: 版 5 の候補の採点の期間を区切る長さ（日数）。製品の定数 364 の代わりに版 5 のテストだけが使う。
_INTERVAL_DAYS = 84
#: 人工の封印の足を作る区間（[2024-01-01, T_FIX) の取引週を覆う 13 週）。
_SEALED = Interval(
    start=UtcTime.parse("2024-01-01T00:00:00Z"), end=UtcTime.parse("2024-03-31T21:00:00Z")
)


@dataclass(frozen=True, slots=True)
class _Env:
    workspace: T02Workspace
    directory: Path
    facts: CandidateFacts
    out: Path
    home: Path
    clean: Path
    #: 作業場の全部（worktree・origin・研究履歴の成果物）の手つかずの写し。最終検証を本番の run で
    #: 通すテストを、ほかのテストの消費・台帳の行と混ぜずに動かすために使う（`_pristine_copy`）。
    pristine: Path


class _Candidates:
    def __init__(self, facts: CandidateFacts) -> None:
        self.facts = facts

    def read(self, experiment_dir: Path, execution: int) -> CandidateFacts:
        return self.facts


def _weeks() -> list[Interval]:
    out: list[Interval] = []
    start = _SEALED.start
    while True:
        period = sealed_partition_period(start)
        if period.end > _SEALED.end:
            return out
        out.append(period)
        start = period.end


def _sealed_snapshot(
    snapshots: Path, variant: TimeRuleVariant, research: dict[str, SeriesId]
) -> str:
    """取引が起きる人工の表から 2024 年以降の封印の snapshot を作る（足・manifest・検査報告）。"""
    made = sealed_bars(market.calendar(), _SEALED)
    store = ParquetSnapshotStore(root=snapshots)
    records: list[PartitionRecord] = []
    series_records: list[SeriesManifest] = []
    written: dict[PartitionId, tuple[Bar, ...]] = {}
    for timeframe, bars in made.items():
        series = research[timeframe]
        assert all(bar.series == series for bar in bars)
        own: list[PartitionRecord] = []
        for period in _weeks():
            chosen = tuple(bar for bar in bars if period.start <= bar.bar_start < period.end)
            if not chosen:
                continue
            access = (
                AccessClass.HOLDOUT_SINCE_2024
                if period.end <= ACQUISITION_START
                else AccessClass.FORWARD_HOLDOUT
            )
            partition = PartitionId(series=series, access_class=access, period_start=period.start)
            own.append(
                PartitionRecord(
                    partition_id=partition,
                    interval=Interval(start=chosen[0].bar_start, end=chosen[-1].bar_end),
                    bar_count=len(chosen),
                    digest=ContentDigest.sha256(partition_digest_hex(chosen)),
                )
            )
            written[partition] = chosen
        records.extend(own)
        series_records.append(
            SeriesManifest(
                series_id=series,
                covered_interval=Interval(start=own[0].interval.start, end=own[-1].interval.end),
                bar_count=sum(item.bar_count for item in own),
                partitions=tuple(item.partition_id for item in own),
            )
        )
    base = synthetic.manifest(
        partitions=tuple(records),
        series_records=tuple(series_records),
        approval=Approval(
            approved_by="acceptance-test",
            approved_at=UtcTime.parse("2026-11-20T00:00:00Z"),
            comment="人工の封印の snapshot（足つき）",
        ),
    )
    mt5 = Mt5ConversionRecord(
        route="oanda_mt5_m1",
        column_mapping="oanda_mt5_m1@1",
        fetch_manifest_sha256="a" * 64,
        time_rule_table=TimeRuleTableRef(
            table_id="oanda_mt5_time_rules_sealed",
            version=1,
            sha256="f4052b591b663042e0a20e205978a3d55171be6c90e1339f8e12de661daa03e3",
            variant=variant,
        ),
        acquisitions=(
            Mt5AcquisitionRecord(symbol=market.USDJPY, data_interval=_SEALED, acquired=(_SEALED,)),
        ),
    )
    manifest = replace(base, conversion=replace(synthetic.CONVERSION, mt5=mt5))
    snapshot_id = str(manifest.snapshot_id())
    (snapshots / snapshot_id).mkdir(parents=True, exist_ok=True)
    for partition, bars in written.items():
        store.write_partition(snapshot_id, partition, bars)
    store.write_integrity_report(snapshot_id, IntegrityReport())
    store.write_manifest(snapshot_id, manifest)
    return snapshot_id


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Env]:
    root = tmp_path_factory.mktemp("final-run")
    home = root / "githome"
    with pytest.MonkeyPatch.context() as patch:
        isolate_git(patch, home)
        workspace = build_workspace(root)
        candidate = install_candidate(workspace, root / "candidate")
        basis = TEST_BASIS.replace("1" * 64, workspace.snapshot_id).replace("2" * 64, candidate)
        text = policy_v3_text(
            version=3,
            replace={
                **meeting_lines(3),
                "split": _SPLIT,
                "purpose": "  purpose: STANDARD",
                "basis": basis,
                "sufficiency": _SUFFICIENCY,
            },
        )
        repo = workspace.repo
        write_policy(repo, "research_policy", 3, text)
        append_registry_entry(repo, "research_policy", 3)
        (repo / "research").mkdir(exist_ok=True)
        (repo / "research" / "trial_ledger.jsonl").write_bytes(b"")
        experiment = write_search_experiment(
            repo,
            "final_case.yaml",
            experiment_id="final_case",
            axes=_AXES,
            final_holdout=(
                '{interval: {start: "2024-01-01T00:00:00Z", end: "2030-01-01T00:00:00Z"},'
                ' purpose: "人工の候補を封印期間で 1 回だけ確かめる"}'
            ),
        )
        out = root / "out"
        from odyssey_fx.app.cli.main import main

        assert (
            main(
                [
                    "experiment",
                    "run",
                    "--experiment",
                    str(experiment),
                    "--snapshots",
                    str(repo / "data/snapshots"),
                    "--out",
                    str(out),
                    "--repo-root",
                    str(repo),
                ]
            )
            == 0
        )
        directory = out / "runs/experiments/final_case/v1"
        facts = ExperimentCandidates(repo).read(directory, 1)
        assert facts.completed and facts.combined is SearchVerdict.MEETS_STANDARD
        trials = Paired.build(lambda variant: _int(facts.final_trials.of(variant)))
        snapshots = repo / "data" / "snapshots"
        research = {
            item.series_id.timeframe.id: item.series_id
            for item in ParquetSnapshotStore(root=snapshots)
            .read_manifest(workspace.snapshot_id)
            .series
        }
        for variant in (TimeRuleVariant.STANDARD, TimeRuleVariant.CANDIDATE):
            _sealed_snapshot(snapshots, variant, research)
        for name in ("final_validations.jsonl", "quality_access_log.jsonl"):
            (repo / "research" / name).write_bytes(b"")
        window_config(repo, merge_time=_MERGE_TIME)
        rules_digest = forward_rules_config(repo, min_days=_LENGTH_DAYS)
        shutil.copytree(
            _ROOT / "docs/design/time_rules",
            repo / "docs/design/time_rules",
            dirs_exist_ok=True,
        )
        write_review(repo, [facts.key], trials=trials)
        write_fixation(
            repo,
            facts.key,
            length_days=_LENGTH_DAYS,
            trials=trials,
            forward_rules_digest=rules_digest,
        )
        publish_repo(repo, root / "origin.git", home=home, date=str(T_FIX))
        clean = root / "clean_out"
        shutil.copytree(out, clean)
        pristine = tmp_path_factory.mktemp("final-run-pristine") / "root"
        shutil.copytree(root, pristine, symlinks=True)
        yield _Env(
            workspace=workspace,
            directory=directory,
            facts=facts,
            out=out,
            home=home,
            clean=clean,
            pristine=pristine,
        )


@contextmanager
def _recorded_reads() -> Iterator[list[str]]:
    """この中で読んだ足の partition の並び（`<snapshot>:<partition>`。`permit.json` と同じ形）。

    足に直さない照合（`require_recorded_file`）と、開始の時刻と終値だけの読み方
    （`read_minute_closes`）は、最終検証には当てない。呼ばれたら失敗する。
    """
    seen: list[str] = []
    read = ParquetSnapshotStore.read_partition

    def recorded(store: Any, snapshot: str, partition_id: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(f"{snapshot}:{partition_id}")
        return read(store, snapshot, partition_id, *args, **kwargs)

    def refuse(*args: Any) -> None:
        pytest.fail("最終検証が、足のファイルを足に直さずに読んだ")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ParquetSnapshotStore, "read_partition", recorded)
        patch.setattr(ParquetSnapshotStore, "require_recorded_file", refuse)
        patch.setattr(ParquetSnapshotStore, "read_minute_closes", refuse)
        yield seen


def _research_reads(snapshots: Path, snapshot: object) -> list[str]:
    """snapshot の研究履歴の partition の全部（文字列の順。最終検証が読む順）。"""
    manifest = ParquetSnapshotStore(root=snapshots).read_manifest(str(snapshot))
    return sorted(
        f"{snapshot}:{record.partition_id}"
        for record in manifest.partitions
        if record.partition_id.access_class is AccessClass.RESEARCH_HISTORY
    )


@dataclass(frozen=True, slots=True)
class _FinishedRun:
    """手つかずの写しの上で終えた最終検証（読むだけ。書き換えない）。"""

    root: Path
    directory: Path
    outcome: FinalValidationOutcome
    #: 読んだ足の partition の並び（`_recorded_reads`）。
    reads: list[str]


@pytest.fixture(scope="module")
def v4_run(env: _Env, tmp_path_factory: pytest.TempPathFactory) -> _FinishedRun:
    """版 4 以下の候補の最終検証を 1 回だけ実行した結果（D52 §3.4.2）。

    受入テスト 1 と、版 5 の候補の比べのテスト（版 4 の側）が同じ結果を読む。
    """
    root, directory = _pristine_copy(env, tmp_path_factory.mktemp("final-run-v4"), "v4")
    with _recorded_reads() as reads:
        outcome = _validate_copy(root, directory, env.facts)
    return _FinishedRun(root=root, directory=directory, outcome=outcome, reads=reads)


def _int(value: int | None) -> int:
    assert value is not None
    return value


# --- 取引が起きていることの検査（D55 第4節。決定 3・4・7・10）--------------------------------
#
# 封印した期間の人工の足（`tests/fixtures/final_trades.py`）は、どの run でも、完了した取引と、
# 期間の終わりに残って仮決済になる建玉を起こす。件数と「額が 0 でないか」だけを見る。
#
# **額を記録に出さない**（決定 10）: 額は下の読み取りの関数の中で真偽に変え、検査の文（assert）は
# テストの本体に、件数・真偽の変数と、どの額かの名前だけで書く。額を引数に受け取る関数を作らない
# （pytest は落ちた関数の引数を記録に出す）。落ちたときの調べも、件数と 0 かどうかで行う。


@dataclass(frozen=True, slots=True)
class _RunActivity:
    """1 本の run で起きた取引の件数と、額が 0 でないかの真偽（額そのものは持たない）。"""

    completed: int
    settled: int
    #: 完了した取引・仮決済の損益が、どの 1 件も 0 でない（1 件も無ければ偽）。
    completed_profit_nonzero: bool
    settled_profit_nonzero: bool


@dataclass(frozen=True, slots=True)
class _SwapActivity:
    """1 本の run のスワップの計上の回数と、額が 0 でないかの真偽（額そのものは持たない）。"""

    on_completed: int
    on_remaining: int
    #: 計上の額が、どの 1 回も 0 でない（1 回も無ければ偽）。
    amount_nonzero: bool


def _rows(
    repository: FileSystemResultRepository, run_id: RunId, table: TraceTable, *columns: str
) -> tuple[tuple[str | None, ...], ...]:
    read = repository.read_table(
        run_id,
        table,
        tuple(TraceColumnSpec(table, column, ColumnValueKind.STRING) for column in columns),
    )
    unreadable = not read.table_present or bool(read.missing_columns)
    assert not unreadable, (table, read.missing_columns)
    return read.rows


def _all_nonzero(flags: Iterable[bool]) -> bool:
    found = list(flags)
    return bool(found) and all(found)


def _run_activity(repository: FileSystemResultRepository, run_hex: str) -> _RunActivity:
    """run の結果のファイル（`result.json`）と建玉の表から読む。"""
    run_id = RunId(ContentDigest.sha256(run_hex))
    result = repository.read_result(run_id)
    if not isinstance(result, BacktestResult) or result.summaries is None:
        pytest.fail("the result of the final-validation run cannot be read")
    lines = result.summaries.hypothetical_close_lines
    positions = _rows(repository, run_id, TraceTable.POSITIONS, "status", "realized_amount")
    return _RunActivity(
        completed=result.trade_count,
        settled=len(lines),
        completed_profit_nonzero=_all_nonzero(
            Decimal(str(amount)) != 0
            for status, amount in positions
            if status == PositionStatus.CLOSED.value
        ),
        settled_profit_nonzero=_all_nonzero(line.profit.amount != 0 for line in lines),
    )


def _swap_activity(repository: FileSystemResultRepository, run_hex: str) -> _SwapActivity:
    """スワップの計上の表と、建玉の表の状態から読む。"""
    run_id = RunId(ContentDigest.sha256(run_hex))
    positions = _rows(repository, run_id, TraceTable.POSITIONS, "position_id", "status")
    accruals = _rows(
        repository, run_id, TraceTable.SWAP_ACCRUALS, "position_id", "amount_account_amount"
    )
    status = {position: state for position, state in positions}
    states = [status.get(position) for position, _ in accruals]
    return _SwapActivity(
        on_completed=states.count(PositionStatus.CLOSED.value),
        on_remaining=states.count(PositionStatus.OPEN.value),
        amount_nonzero=_all_nonzero(Decimal(str(amount)) != 0 for _, amount in accruals),
    )


def _recorded_counts(directory: Path, variant: Variant) -> tuple[int, int]:
    """版 5 の候補の最終検証の記録の、完了した取引の数と仮決済の数（件数だけを返す）。"""
    record = json.loads((final_directory(directory, 1) / "final_evaluation.json").read_text())
    (totals,) = [
        item["profit_factor"]
        for item in record["variants"][variant.value]["conditions"]
        if item["metric"] == "PROFIT_FACTOR"
    ]
    return int(totals["closed_count"]), int(totals["settlement_count"])


def _v5_facts(env: _Env) -> CandidateFacts:
    """候補の事実の評価基準だけを人工の版 5（`v5_standard()`）に差し替えたもの。"""
    from tests.fixtures.evaluation.loss_side_units import v5_standard

    rule = v5_standard()
    return replace(
        env.facts,
        standard=rule,
        requirements=Paired.build(lambda variant: rule.sufficiency.classes[0]),
    )


def _validate(env: _Env, out_root: Path, directory: Path | None = None) -> FinalValidationOutcome:
    repo = env.workspace.repo
    with pytest.MonkeyPatch.context() as patch:
        isolate_git(patch, env.home)
        target = directory or env.directory
        return final_validate(
            FinalValidationRequest(
                experiment_dir=target,
                execution=1,
                repo_root=repo,
                snapshots_root=repo / "data" / "snapshots",
                out_root=out_root,
                by="人工の実行者",
            ),
            candidates=_Candidates(env.facts),
            runner=RecordedFinalRunner(
                repo_root=repo, snapshots_root=repo / "data" / "snapshots", out_root=out_root
            ),
        )


def test_a_tampered_research_record_stops_the_recomputation_before_consumption(
    env: _Env, tmp_path: Path
) -> None:
    """段 2 (f): 選定記録を書き換えると再計算が食い違い、何も書かずに止まる。"""
    copy = tmp_path / "out"
    shutil.copytree(env.clean, copy)
    directory = copy / "runs/experiments/final_case/v1"
    selection = next((directory / "search").rglob("selection_f0.json"))
    payload = json.loads(selection.read_text())
    payload["selected_value"] = None
    payload["selected_trial_index"] = None
    payload["selected_train_trade_count"] = None
    selection.write_text(json.dumps(payload))
    outcome = _validate(env, tmp_path / "final_out", directory)
    assert (outcome.exit_code, outcome.reason) == (
        EXIT_REFUSED,
        FinalReason.RECOMPUTATION_MISMATCH,
    ), outcome.detail
    assert not final_directory(directory, 1).exists()


def test_a_wrong_digest_on_a_record_that_shares_its_run_is_caught(
    env: _Env, tmp_path: Path
) -> None:
    """同じ run を共有する 2 つの試行記録の後の方だけの結果のダイジェストの誤りも見つける
    （評価し直した結果を使い回しても、照合は記録ごとに行う。Codex 1 巡目）。"""
    copy = tmp_path / "out"
    shutil.copytree(env.clean, copy)
    directory = copy / "runs/experiments/final_case/v1"
    units = directory / "search" / "standard" / "units"
    shared: dict[str, list[tuple[tuple[int, int, int], Path]]] = {}
    for path in units.glob("*.json"):
        if path.name.endswith(".start.json"):
            continue
        fold, phase, trial = path.stem.split("_")
        order = (int(fold[1:]), 0 if phase == "TRAIN" else 1, int(trial[1:]))
        run = json.loads(path.read_text())["run_id"]
        shared.setdefault(json.dumps(run, sort_keys=True), []).append((order, path))
    groups = [sorted(items) for items in shared.values() if len(items) > 1]
    assert groups, "the synthetic search has no shared run"
    later = groups[0][-1][1]
    payload = json.loads(later.read_text())
    payload["result_digest"]["hex"] = "0" * 64
    later.write_text(json.dumps(payload))
    outcome = _validate(env, tmp_path / "final_out", directory)
    assert (outcome.exit_code, outcome.reason) == (
        EXIT_REFUSED,
        FinalReason.RECOMPUTATION_MISMATCH,
    ), outcome.detail
    assert not final_directory(directory, 1).exists()


def test_1_the_production_run_validates_with_the_sealed_reads(v4_run: _FinishedRun) -> None:
    """受入テスト 1 を本番の run で: 消費・両組の run と評価・記録・台帳。予測 RunId が一致する。"""
    final_out = v4_run.root / "final_out"
    outcome = v4_run.outcome
    assert outcome.exit_code == EXIT_OK, (outcome.detail, outcome.lines)
    final = final_directory(v4_run.directory, 1)
    record = json.loads((final / "final_evaluation.json").read_text())
    permit = json.loads((final / "permit.json").read_text())
    repository = FileSystemResultRepository(root=final_out)
    for variant in VARIANTS:
        block = record["variants"][variant.value]
        assert block["run_id"] == permit["predicted"][variant.value]["run_id"]
        manifest = repository.read_manifest(RunId(ContentDigest.sha256(block["run_id"])))
        assert isinstance(manifest, RunManifest), manifest
        reads = manifest.config.sealed_reads
        assert reads and len(reads) == len(permit["reads"][variant.value])
        assert {f"{item.snapshot_id}:{item.partition_id}" for item in reads} == set(
            permit["reads"][variant.value]
        )
        raw = json.loads((final_out / "runs" / block["run_id"] / "manifest.json").read_text())
        assert "sealed_reads" in json.loads(raw["config"])
        # 原ファイルの記録は、記録票の snapshot と、並びが指す封印の snapshot の分（D06 §3）。
        store = ParquetSnapshotStore(root=v4_run.root / "repo/data/snapshots")
        names = [str(manifest.config.snapshot_ref.snapshot_id)]
        names += sorted({item.snapshot_id for item in reads})
        assert manifest.capability_report.sources == tuple(
            source for name in names for source in store.read_manifest(name).sources
        )
    ledger = read_final_ledger(v4_run.root / "repo")
    assert [row.result.value for row in ledger.rows] == ["COMPLETED"]
    for variant in VARIANTS:
        activity = _run_activity(repository, record["variants"][variant.value]["run_id"])
        assert activity.completed >= 1, (variant, "完了した取引が無い")
        assert activity.settled >= 1, (variant, "仮決済が無い")
        assert activity.completed_profit_nonzero, (variant, "完了した取引の損益が 0")
        assert activity.settled_profit_nonzero, (variant, "仮決済の損益が 0")


def test_the_research_bars_are_read_before_the_sealed_ones(env: _Env, v4_run: _FinishedRun) -> None:
    """最終検証が足を読む順（D67 第3.1節の 6）: 組ごとに、研究の足の全部 → 許可の並びの封印の足。"""
    permit = json.loads((final_directory(v4_run.directory, 1) / "permit.json").read_text())
    snapshots = v4_run.root / "repo/data/snapshots"
    expected: list[str] = []
    for variant in VARIANTS:
        expected += _research_reads(snapshots, env.facts.record_snapshots.of(variant))
        expected += permit["reads"][variant.value]
    assert v4_run.reads == expected


# --- 研究ポリシー第 5 版を指す候補の本番の run（D09 §9.10.16。FV5-T4・FV5-T7）-----------------
#
# 研究履歴の成果物は版 3 の実験のまま、候補の事実の評価基準だけを人工の版 5（`v5_standard()`）に
# 差し替えて、判定と記録の側を本番の run の成果物で通す（**人工データ**）。作業場の手つかずの
# 写しで動かし、ほかのテストの消費・台帳の行と混ぜない。


def _pristine_copy(env: _Env, tmp_path: Path, name: str) -> tuple[Path, Path]:
    """作業場の写し（worktree と origin）を作り、写しの worktree が写しの origin を
    指すようにする。"""
    from tests.fixtures.git_origin import git

    root = tmp_path / name
    shutil.copytree(env.pristine, root, symlinks=True)
    git(
        root / "repo",
        "remote",
        "set-url",
        "origin",
        str(root / "origin.git"),
        home=root / "githome",
    )
    return root, root / "out/runs/experiments/final_case/v1"


def _validate_copy(root: Path, directory: Path, facts: CandidateFacts) -> FinalValidationOutcome:
    repo = root / "repo"
    with pytest.MonkeyPatch.context() as patch:
        isolate_git(patch, root / "githome")
        return final_validate(
            FinalValidationRequest(
                experiment_dir=directory,
                execution=1,
                repo_root=repo,
                snapshots_root=repo / "data" / "snapshots",
                out_root=root / "final_out",
                by="人工の実行者",
            ),
            candidates=_Candidates(facts),
            runner=RecordedFinalRunner(
                repo_root=repo,
                snapshots_root=repo / "data" / "snapshots",
                out_root=root / "final_out",
            ),
        )


def test_a_version_that_meets_goes_from_the_review_to_the_final_validation(
    env: _Env, tmp_path: Path
) -> None:
    """D68 第5.2節: 本当に「満たす」になった版が、本物の採用審査 → 候補の固定 → 研究履歴の再計算 →
    最終検証を、人工の審査の行も固定の記録も使わずに、最後まで通る。"""
    from odyssey_fx.app.candidate_fixation import FixRequest, fix_candidate
    from odyssey_fx.app.cli.main import main
    from tests.fixtures.evaluation.adoption_review import install_version_1_rules
    from tests.fixtures.git_origin import git

    root, directory = _pristine_copy(env, tmp_path, "chain")
    repo, home = root / "repo", root / "githome"
    snapshots = repo / "data" / "snapshots"
    (repo / "research" / "adoption_reviews.jsonl").write_bytes(b"")
    shutil.rmtree(repo / "research" / "candidate_fixes")
    install_version_1_rules(repo)
    key = env.facts.key
    argv = ["experiment", "review", "--experiment-id", key.experiment_id, "--execution", "1"]
    argv += ["--repo-root", str(repo), "--experiment-dir", str(directory)]
    assert main([*argv, "--snapshots", str(snapshots), "--out", str(root / "out")]) == 0
    with pytest.MonkeyPatch.context() as patch:
        isolate_git(patch, home)
        publish_repo(repo, root / "origin.git", home=home, date="2024-04-01T00:00:00Z")
        fixed = fix_candidate(
            FixRequest(
                experiment_dir=directory,
                execution=1,
                repo_root=repo,
                snapshots_root=snapshots,
                by="人工の記録者",
            ),
            now=lambda: T_FIX,
        )
        assert fixed.exit_code == EXIT_OK, (fixed.detail, fixed.lines)
        git(repo, "add", "-A", home=home)
        git(repo, "commit", "--quiet", "-m", "fix", home=home, date=str(T_FIX))
        git(repo, "push", "--quiet", "origin", "main", home=home)
    facts = ExperimentCandidates(repo).read(directory, 1)
    outcome = _validate_copy(root, directory, facts)
    assert outcome.exit_code == EXIT_OK, (outcome.detail, outcome.lines)
    assert (final_directory(directory, 1) / "final_evaluation.json").is_file()


def test_fv5_t4_t7_a_v5_candidate_runs_as_a_v4_one_and_judges_the_run_trades(
    env: _Env, v4_run: _FinishedRun, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FV5-T7: 実行設定・予測 RunId・消費の対象・読む並びは版 4 以下の候補と同じ作り方（封印の
    読みと run が増えない）。FV5-T4 の本番の側: PROFIT_FACTOR の取引の集合は run の完了取引と run の
    終わりの仮決済で、和が run の純損益（費用を引いた後の終わりの資産 − 初期残高）と一致する
    （一致しなければ構造エラーで止まり、終了コード 0 にならない）。

    採点の期間が 2 つ以上の区間に分かれる形を短い人工の期間でも通すため、区間の長さの定数だけを
    このテストの中で 84 日に差し替える（D52 §3.4.3。製品の値 364 は単体のテストが守る）。"""
    from odyssey_fx.evaluation.domain import final_validation as final_rules

    monkeypatch.setattr(final_rules, "FINAL_INTERVAL_DAYS", _INTERVAL_DAYS)
    root4, directory4, outcome4 = v4_run.root, v4_run.directory, v4_run.outcome
    root5, directory5 = _pristine_copy(env, tmp_path, "v5")
    outcome5 = _validate_copy(root5, directory5, _v5_facts(env))
    assert outcome4.exit_code == EXIT_OK, (outcome4.detail, outcome4.lines)
    assert outcome5.exit_code == EXIT_OK, (outcome5.detail, outcome5.lines)
    permits = [
        json.loads((final_directory(directory, 1) / "permit.json").read_text())
        for directory in (directory4, directory5)
    ]
    for key in ("targets", "reads", "predicted", "consumption", "scoring_start"):
        assert permits[0][key] == permits[1][key], key
    records = [
        json.loads((final_directory(directory, 1) / "final_evaluation.json").read_text())
        for directory in (directory4, directory5)
    ]
    assert (records[0]["schema_version"], records[1]["schema_version"]) == (1, 2)
    for variant in VARIANTS:
        block4 = records[0]["variants"][variant.value]
        block5 = records[1]["variants"][variant.value]
        assert block4["run_id"] == block5["run_id"]  # 同じ run（同じ予測 RunId）
        assert block4["result_digest"] == block5["result_digest"]
        (factor,) = [item for item in block5["conditions"] if item["metric"] == "PROFIT_FACTOR"]
        assert set(factor["profit_factor"]) >= {"closed_count", "settlement_count"}
        assert block5["interval_floors"], "the scoring interval has at least one interval"
        # 区間の中身（資産の額）を式に入れると、落ちたときに記録に出る（D55 の決定 13）。
        interval_count = len(block5["interval_floors"])
        assert interval_count == 2
        assert block5["interval_floors"][0]["start"] == records[1]["scoring_start"]
        assert block5["interval_floors"][-1]["end"] == records[1]["consumption"]["end"]
    rows4 = read_final_ledger(root4 / "repo").rows
    rows5 = read_final_ledger(root5 / "repo").rows
    assert [set(row.payload) for row in rows4] == [set(row.payload) for row in rows5]
    repository = FileSystemResultRepository(root=root5 / "final_out")
    for variant in VARIANTS:
        activity = _run_activity(repository, records[1]["variants"][variant.value]["run_id"])
        assert activity.completed >= 1, (variant, "完了した取引が無い")
        assert activity.settled >= 1, (variant, "仮決済が無い")
        assert activity.completed_profit_nonzero, (variant, "完了した取引の損益が 0")
        assert activity.settled_profit_nonzero, (variant, "仮決済の損益が 0")
        closed_count, settlement_count = _recorded_counts(directory5, variant)
        assert closed_count >= 1, (variant, "記録の完了した取引の数が 0")
        assert settlement_count >= 1, (variant, "記録の仮決済の数が 0")


# --- スワップを計上する候補の最終検証（D29 §3.9.7・§3.9.10 の W8・W9。実装 PR 2b-2）---
#
# 記録票の run の設定が値の版の参照を持つ（スワップを計上する）候補は、実験設定の入口（D34 の
# 実装 PR 6-1）がまだ無いので、最終検証の run の設定を作る関数（`final_run._unit_run_config`）に
# 人工の参照を足して模す（研究履歴の区間の再計算（段 2 (f)）は今のまま）。値の版は封印の部分の
# 取り込みのテストと同じ人工のリポジトリ（`tests/fixtures/swap_sealed.py`）で作った後継の版
# （**人工データ**）。


def _swap_candidate(patch: pytest.MonkeyPatch, ref: SwapTableRef) -> None:
    """段 2 (g) の最終検証の run の設定だけに値の版の参照を足す（6-1 が入れる参照を模す）。"""
    from odyssey_fx.app import final_run as module

    real = module.__dict__["_unit_run_config"]

    def unit(experiment: Any, compiled: Any, interval: Interval) -> Any:
        config = real(experiment, compiled, interval)
        if interval.start < WINDOW_START:
            return config
        return replace(config, swap_table_ref=ref)

    patch.setattr(module, "_unit_run_config", unit)


def _swap_successor(tmp_path: Path, last: date) -> tuple[Path, SwapTableRef]:
    """承認済みの人工の後継の版（封印の部分は `last` まで。区分の境界はこの作業場の窓の設定）。"""
    from tests.fixtures.swap_ingest import NOW
    from tests.fixtures.swap_sealed import (
        FETCH_DATE,
        fixed_ids,
        fixed_now,
        sealed_csv_rows,
        sealed_repo,
    )
    from tools.ops.swap_ingest.stages import approve

    repo = sealed_repo(tmp_path, sealed=sealed_csv_rows(last=last), with_definition=False)
    window_config(repo.root, merge_time=_MERGE_TIME)
    repo.write_definition()
    result = accept_sealed_swap(
        repo_root=repo.root,
        base=repo.base,
        fetch_date=FETCH_DATE,
        now=fixed_now,
        new_id=fixed_ids(),
    )
    assert isinstance(result, SealedSwapAccepted), result
    out: list[str] = []
    assert (
        approve(
            repo.workspace.layout,
            version=result.version_id,
            by="tester",
            comment=None,
            now=NOW,
            out=out.append,
        )
        == 0
    ), out
    return repo.tables, SwapTableRef(
        version_id=result.version_id, research_part_digest=result.research_part_digest
    )


def _point(root: Path, tables: Path, version: str) -> None:
    """指し示しと後継の版の記録を、写しの main に入れる（最終検証は main と照らす）。"""
    repo = root / "repo"
    record = repo / "data" / "swap_tables" / version / "manifest.json"
    record.parent.mkdir(parents=True)
    shutil.copyfile(tables / version / "manifest.json", record)
    _write_pointer(repo, version)
    _publish(root)


def _publish(root: Path) -> None:
    from tests.fixtures.git_origin import git

    repo, home = root / "repo", root / "githome"
    git(repo, "add", "-A", home=home)
    git(repo, "commit", "--quiet", "-m", "successor", home=home, date=str(T_FIX))
    git(repo, "push", "--quiet", "origin", "main", home=home)


def _write_pointer(repo: Path, version: str) -> None:
    path = repo / SEALED_SUCCESSOR_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"schema_version: 1\ndecision: D29-26\nversion_id: {version}\n", encoding="utf-8"
    )


def _tree(*roots: Path) -> dict[str, str]:
    """worktree（`.git` を除く）・origin・成果物のファイルのハッシュ（何も書かない検査）。"""
    out: dict[str, str] = {}
    for root in roots:
        for path in sorted(root.rglob("*")):
            if path.is_file() and ".git" not in path.relative_to(root).parts:
                out[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _swap_validate(
    root: Path, directory: Path, facts: CandidateFacts, tables: Path
) -> FinalValidationOutcome:
    repo = root / "repo"
    with pytest.MonkeyPatch.context() as patch:
        isolate_git(patch, root / "githome")
        return final_validate(
            FinalValidationRequest(
                experiment_dir=directory,
                execution=1,
                repo_root=repo,
                snapshots_root=repo / "data" / "snapshots",
                out_root=root / "final_out",
                by="人工の実行者",
            ),
            candidates=_Candidates(facts),
            runner=RecordedFinalRunner(
                repo_root=repo,
                snapshots_root=repo / "data" / "snapshots",
                out_root=root / "final_out",
                swap_tables_root=tables,
            ),
        )


@pytest.mark.parametrize(
    "case",
    ["no_pointer", "ends_early", "other_digest", "pointer_not_on_main", "record_not_on_main"],
)
def test_w9_a_swap_candidate_stops_before_any_seal_is_used(
    env: _Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """W9: 指し示しのファイルが無い・後継の版の封印の部分が窓の最後の日替わりより前に終わる・研究の
    期間の部分のダイジェストが違う → 段 2 で止まり（終了コード 7）、消費の記録・許可の記録・
    台帳・run のどれも書かない（封印の利用の記録が増えない）。"""
    root, directory = _pristine_copy(env, tmp_path, "swap")
    tables, successor = _swap_successor(tmp_path / "swap_repo", date(2024, 1, 26))
    if case != "no_pointer":
        _point(root, tables, successor.version_id)
    if case == "pointer_not_on_main":
        # 手元だけの書き換え（コミットしていない別の版の指し示し）。
        _write_pointer(root / "repo", "c" * 64)
    elif case == "record_not_on_main":
        manifest = tables / successor.version_id / "manifest.json"
        manifest.write_text(manifest.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    record_ref = (
        SwapTableRef(version_id=successor.version_id, research_part_digest="0" * 64)
        if case == "other_digest"
        else successor
    )
    before = _tree(root / "repo", root / "origin.git", root / "out")
    _swap_candidate(monkeypatch, record_ref)
    outcome = _swap_validate(root, directory, env.facts, tables)
    assert (outcome.exit_code, outcome.reason) == (
        EXIT_REFUSED,
        FinalReason.SWAP_SEALED_PART_MISSING,
    ), (outcome.detail, outcome.lines)
    expected = {
        "no_pointer": "pointer cannot be read",
        "ends_early": "仮置き 160 の (3)",
        "other_digest": "仮置き 160 の (2)",
        "pointer_not_on_main": "differs from the default branch",
        "record_not_on_main": "differs from the default branch",
    }[case]
    assert expected in outcome.detail
    assert _tree(root / "repo", root / "origin.git", root / "out") == before
    assert not final_directory(directory, 1).exists()
    assert not (root / "final_out").exists()


# --- 幅の表を使う候補の最終検証（D50 第6.3.1節の B6・B7・P13・P15。実装 PR 8）---
#
# スワップと同じく、最終検証の run の設定にだけ人工の表の版の参照を足して模す。後継の版は、取り込み
# を通さずに、この作業場の 13 週の USDJPY の系列を直接書いた物（`tests/fixtures/spread_final.py`。
# **人工データ**）。読んだ 1 分足と main の照らしは、作業場に 1 分足が無いので、人工の値を返す関数に
# 替える（本物の計算は `tests/unit/app/test_spread_final.py` が受け持つ）。


@pytest.fixture(scope="module")
def spread_base(tmp_path_factory: pytest.TempPathFactory) -> Any:
    from tests.fixtures.spread_sealed import SpreadRepo, write_base, write_configs

    root = tmp_path_factory.mktemp("final-spread")
    write_configs(root)
    return SpreadRepo(root=root, base=write_base(root))


#: この作業場の封印の人工の snapshot のカレンダー（run のカレンダー）。
_RUN_CALENDAR = synthetic.CONVERSION


def _spread_case(
    env: _Env,
    spread_base: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    weeks: slice = slice(None),
    sufficient: dict[int, bool] | None = None,
    calendar: tuple[str, int] | None = None,
) -> tuple[Path, Path, Path, Any]:
    """作業場の写し・版のディレクトリ・表の保存先・後継の版の参照（記録は main にある）。"""
    from odyssey_fx.app import final_run as module
    from odyssey_fx.app import spread_final
    from odyssey_fx.app.config.spread_sealed import SEALED_REQUIRED_DAYS_PATH
    from tests.fixtures.spread_final import ARTIFICIAL_SOURCE, handmade_successor, point_to

    root, directory = _pristine_copy(env, tmp_path, "spread")
    tables = tmp_path / "spread_tables"
    shutil.copytree(spread_base.tables, tables)
    repo = root / "repo"
    (repo / SEALED_REQUIRED_DAYS_PATH).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(spread_base.root / SEALED_REQUIRED_DAYS_PATH, repo / SEALED_REQUIRED_DAYS_PATH)
    placed = [
        (
            "HOLDOUT_SINCE_2024" if period.end <= ACQUISITION_START else "FORWARD_HOLDOUT",
            period,
        )
        for period in _weeks()
    ]
    ref = handmade_successor(
        tables,
        spread_base.base,
        repo,
        placed[weeks],
        sufficient=sufficient,
        calendar=calendar or (_RUN_CALENDAR.calendar_id, _RUN_CALENDAR.calendar_version),
    )
    record = repo / "data" / "spread_tables" / ref.version_id / "manifest.json"
    record.parent.mkdir(parents=True)
    shutil.copyfile(tables / ref.version_id / "manifest.json", record)
    point_to(repo, ref.version_id)
    _publish(root)
    # 記録票は元の版（別の識別子・同じ研究期間の部分）を指す。
    used = replace(ref, version_id=spread_base.base)
    real = module.__dict__["_unit_run_config"]

    def unit(experiment: Any, compiled: Any, interval: Interval) -> Any:
        config = real(experiment, compiled, interval)
        return config if interval.start < WINDOW_START else replace(config, spread_table_ref=used)

    monkeypatch.setattr(module, "_unit_run_config", unit)
    monkeypatch.setattr(spread_final, "_main_source_digest", lambda log, part: ARTIFICIAL_SOURCE)
    return root, directory, tables, ref


def _spread_validate(
    root: Path,
    directory: Path,
    facts: CandidateFacts,
    tables: Path,
    mode: FinalMode = FinalMode.APPLY,
) -> FinalValidationOutcome:
    repo = root / "repo"
    with pytest.MonkeyPatch.context() as patch:
        isolate_git(patch, root / "githome")
        return final_validate(
            FinalValidationRequest(
                experiment_dir=directory,
                execution=1,
                repo_root=repo,
                snapshots_root=repo / "data" / "snapshots",
                out_root=root / "final_out",
                by="人工の実行者",
                mode=mode,
            ),
            candidates=_Candidates(facts),
            runner=RecordedFinalRunner(
                repo_root=repo,
                snapshots_root=repo / "data" / "snapshots",
                out_root=root / "final_out",
                spread_tables_root=tables,
            ),
        )


def test_the_fixation_reads_the_table_reference_and_the_pair_from_the_record(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """固定の前の検査の項目 9 が見る物は、記録票の本文から読む（本番の読む口）。"""
    from odyssey_fx.app import final_run as module
    from odyssey_fx.app.candidate_fixation import ExperimentFixSource
    from odyssey_fx.marketdata.domain.spread_table import SpreadTableRef

    source = ExperimentFixSource(env.workspace.repo)
    assert source.read(env.directory, 1).spread is None  # 固定の幅の候補
    ref = SpreadTableRef(version_id="7" * 64, research_part_digest="8" * 64)
    real = module.recorded_experiment

    def with_table(manifest: Any) -> Any:
        loaded = real(manifest)
        return replace(loaded, body=loaded.body.with_spread_table(ref))

    monkeypatch.setattr(module, "recorded_experiment", with_table)
    spread = source.read(env.directory, 1).spread
    assert spread is not None and (spread.ref, spread.symbol) == (ref, "USDJPY")


def _series_file(tables: Path, version: str, index: int) -> Path:
    return sorted((tables / version / "sealed").rglob("*.csv"), key=lambda path: path.name)[index]


@pytest.mark.parametrize(
    ("case", "reason", "text"),
    [
        ("short", FinalReason.SPREAD_DAYS_INSUFFICIENT, "理由: 日数が足りない。通貨ペア: USDJPY"),
        ("behind", FinalReason.SPREAD_SEALED_PART_MISSING, "理由: 取り込みが届いていない。通貨"),
        ("local_pointer", FinalReason.SPREAD_SEALED_PART_MISSING, "main と違う"),
        ("broken", FinalReason.SPREAD_SEALED_PART_MISSING, "系列のファイルが記録と合わない"),
        ("calendar", FinalReason.SPREAD_SEALED_PART_MISSING, "カレンダーの版が、run の物と違う"),
    ],
)
def test_a_spread_table_candidate_stops_before_any_seal_is_used(
    env: _Env,
    spread_base: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    reason: FinalReason,
    text: str,
) -> None:
    """後継の版が使えなければ段 2 で止まり（終了コード 7）、消費の記録・許可の記録・台帳・
    run のどれも書かない。画面には、理由と選べる 2 つを出す。"""
    root, directory, tables, ref = _spread_case(
        env,
        spread_base,
        tmp_path,
        monkeypatch,
        weeks=slice(0, -1) if case == "behind" else slice(None),
        sufficient={len(_weeks()) - 1: False} if case == "short" else None,
        calendar=("artificial", 9) if case == "calendar" else None,
    )
    if case == "local_pointer":
        path = root / "repo" / "configs/spread/sealed_successor.yaml"
        path.write_text(path.read_text(encoding="utf-8") + "# 手元だけ\n", encoding="utf-8")
    elif case == "broken":
        _series_file(tables, ref.version_id, 3).write_bytes(b"broken")
    before = _tree(root / "repo", root / "origin.git", root / "out")
    outcome = _spread_validate(root, directory, env.facts, tables)
    assert (outcome.exit_code, outcome.reason) == (EXIT_REFUSED, reason), outcome.detail
    assert any(text in line for line in outcome.lines), outcome.lines
    assert "止めました。封印は開いていません。" in outcome.lines
    assert sum(line.startswith(("1. ", "2. ", "3. ")) for line in outcome.lines) == 2
    assert _tree(root / "repo", root / "origin.git", root / "out") == before
    assert not final_directory(directory, 1).exists()
    assert not (root / "final_out").exists()


def test_a_spread_table_candidate_runs_with_the_successor_and_the_granted_weeks(
    env: _Env, spread_base: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """通れば、run の設定は後継の版を指し（予測 RunId に入る）、封印の期間の幅は許可の週の系列から
    付く。記録とレポートには、研究期間の部分の件数と決まった文だけが出る（v0.10 の注記）。"""
    root, directory, tables, ref = _spread_case(env, spread_base, tmp_path, monkeypatch)
    outcome = _spread_validate(root, directory, env.facts, tables)
    assert outcome.exit_code == EXIT_OK, (outcome.detail, outcome.lines)
    record = json.loads((final_directory(directory, 1) / "final_evaluation.json").read_text())
    report = (final_directory(directory, 1) / "report.md").read_text(encoding="utf-8")
    assert "件数は出さない" in report and ref.version_id in report
    assert len(record["spread_table_notes"]) == 4
    repository = FileSystemResultRepository(root=root / "final_out")
    for variant in VARIANTS:
        run_hex = record["variants"][variant.value]["run_id"]
        manifest = repository.read_manifest(RunId(ContentDigest.sha256(run_hex)))
        assert isinstance(manifest, RunManifest), manifest
        assert manifest.config.spread_table_ref == ref
        result = json.loads(
            (root / "final_out" / "runs" / run_hex / "result.json").read_text(encoding="utf-8")
        )
        assert result["spread_table_fill_count"] >= 1
        # 人工の研究期間の表は 1 マス 1 日（列だけ）。封印の期間の分は足されない。
        assert result["spread_table_materials"] == {"tick": 0, "column": 5 * 96, "both": 0}


_PROTECTED = ("HOLDOUT_SINCE_2024", "FORWARD_HOLDOUT", "LEGACY_HOLDOUT", "QUARANTINED_UNASSIGNED")


def _move_into_image(folder: Path, image: Path) -> None:
    target = image.joinpath(*folder.parts[-4:])
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(folder, target)
    folder.symlink_to(target, target_is_directory=True)


def test_the_final_validation_reads_the_sealed_data_through_links_into_the_disk_image(
    env: _Env, spread_base: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D71 第3.12節の 3・4: 封印の足と幅の表の封印の部分が、イメージの中を指すリンクでも、最後まで
    通る。イメージの開く場所の設定が main と違えば、封印を使う前に止まる。"""
    from odyssey_fx.app import final_run as module
    from odyssey_fx.app.config.sealed_image import SEALED_IMAGE_PATH

    root, directory, tables, ref = _spread_case(env, spread_base, tmp_path, monkeypatch)
    image = tmp_path / "image"
    _move_into_image(tables / ref.version_id / "sealed", image)
    for folder in sorted((root / "repo/data/snapshots").glob("*/*/*")):
        if folder.name in _PROTECTED:
            _move_into_image(folder, image)
    setting = root / "repo" / SEALED_IMAGE_PATH
    setting.parent.mkdir(parents=True)
    setting.write_text("schema_version: 1\nmount_point: null\n", encoding="utf-8")
    _publish(root)
    refused = _spread_validate(root, directory, env.facts, tables)
    assert refused.reason is FinalReason.SPREAD_SEALED_PART_MISSING
    assert any("symbolic link" in line for line in refused.lines), refused.lines
    # 設定の形は `/Volumes/<名前>` だけなので、人工の場所は読み込みの関数を差し替えて渡す。
    monkeypatch.setattr(module, "load_sealed_mount", lambda repo_root: image)
    setting.write_text(setting.read_text(encoding="utf-8") + "# 手元だけ\n", encoding="utf-8")
    local = _spread_validate(root, directory, env.facts, tables)
    assert local.reason is FinalReason.SPREAD_SEALED_PART_MISSING
    assert any("設定のファイルが main と違う" in line for line in local.lines), local.lines
    assert not final_directory(directory, 1).exists()
    _publish(root)
    outcome = _spread_validate(root, directory, env.facts, tables)
    assert outcome.exit_code == EXIT_OK, (outcome.detail, outcome.lines)


def test_a_search_runs_while_the_disk_image_is_closed(env: _Env, tmp_path: Path) -> None:
    """D71 第9節の 10: 探索の実行は、2024 年以降の区分のリンクの先が無くても、同じように動く。"""
    from odyssey_fx.app.cli.main import main

    root, directory = _pristine_copy(env, tmp_path, "search")
    repo = root / "repo"
    links = 0
    for folder in sorted((repo / "data/snapshots").glob("*/*/*")):
        if folder.name in _PROTECTED:
            shutil.rmtree(folder)
            folder.symlink_to(tmp_path / "closed" / folder.name, target_is_directory=True)
            links += 1
    assert links > 0
    argv = ["experiment", "run", "--snapshots", str(repo / "data/snapshots")]
    argv += ["--experiment", str(next(repo.rglob("final_case.yaml")))]
    argv += ["--out", str(root / "again"), "--repo-root", str(repo)]
    with pytest.MonkeyPatch.context() as patch:
        isolate_git(patch, root / "githome")
        # 探索の行を書けるのは、実行用の worktree のブランチだけ（D71 §7.6 の 109）。
        git(repo, "checkout", "-q", "-b", "runner/exec")
        assert main(argv) == 0
    again = root / "again/runs/experiments/final_case/v1"
    assert ExperimentCandidates(repo).read(again, 2).combined is SearchVerdict.MEETS_STANDARD
    assert directory.exists()


def test_a_retry_after_the_seal_does_not_say_the_seal_is_closed(
    env: _Env, spread_base: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """封印を使った後のやり直しで照らしが外れたら、今の決まりのまま断る。同じ中身に戻せば通る。"""
    from odyssey_fx.app import final_run as module

    root, directory, tables, ref = _spread_case(env, spread_base, tmp_path, monkeypatch)
    real = module.__dict__["_run_use_case"]

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("人工の停電")

    monkeypatch.setattr(module, "_run_use_case", fail)
    first = _spread_validate(root, directory, env.facts, tables)
    assert first.reason is FinalReason.FINAL_RUN_FAILED
    monkeypatch.setattr(module, "_run_use_case", real)
    target = _series_file(tables, ref.version_id, 0)
    body = target.read_bytes()
    target.write_bytes(b"broken")
    refused = _spread_validate(root, directory, env.facts, tables, FinalMode.RESUME)
    assert refused.reason is FinalReason.RESUME_NOT_ALLOWED, refused.detail
    shown = "\n".join([*refused.lines, refused.detail])
    assert "封印は開いていません" not in shown and "取り下げる" not in shown
    target.write_bytes(body)
    again = _spread_validate(root, directory, env.facts, tables, FinalMode.RESUME)
    assert again.exit_code == EXIT_OK, (again.detail, again.lines)


def test_w8_a_swap_candidate_runs_with_the_successor_and_reads_only_the_granted_weeks(
    env: _Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W8: 計上する候補の run の設定は後継の版を指し（予測 RunId に入る）、段 5 は関所の許可の並びの
    執行の通貨ペアの週の封印のスワップの partition だけを、同じ許可の下で読む。

    候補は研究ポリシーの版 5 を指す（D55 の決定 4。スワップ込みの損益の和の検査が働き、和が
    合わなければ構造エラーで止まって終了コード 0 にならない）。採点の区間の長さは差し替えず、
    製品の値のまま使う（区間は 1 つになる）。"""
    from odyssey_fx.app import final_run as module

    root, directory = _pristine_copy(env, tmp_path, "swap")
    tables, successor = _swap_successor(tmp_path / "swap_repo", date(2024, 4, 5))
    _point(root, tables, successor.version_id)
    _swap_candidate(monkeypatch, successor)
    # 計上する run の費用モデル（6-1 が実験設定から入れる `swap_modeled=True`）を模す。実行の本体は
    # 参照と `swap_modeled` の組を揃えて持つ（PR 6-1 の検査）ので、参照も run の設定から写す。
    real_use = module.__dict__["_run_use_case"]

    def use(plan: Any, surfaces: Any, artifacts_root: Path, *, replace: bool) -> Any:
        experiment = plan.experiment
        cost = dataclasses.replace(experiment.cost_model, swap_modeled=True)
        patched = dataclasses.replace(
            plan,
            experiment=dataclasses.replace(
                experiment, cost_model=cost, swap_table_ref=plan.config.swap_table_ref
            ),
        )
        return real_use(patched, surfaces, artifacts_root, replace=replace)

    monkeypatch.setattr(module, "_run_use_case", use)
    opened: set[str] = set()
    real_read_bytes = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if self.is_relative_to(tables):
            parts = self.relative_to(tables).parts
            if "sealed" in parts:
                opened.add("/".join(parts[parts.index("sealed") :]))
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    outcome = _swap_validate(root, directory, _v5_facts(env), tables)
    assert outcome.exit_code == EXIT_OK, (outcome.detail, outcome.lines)
    permit = json.loads((final_directory(directory, 1) / "permit.json").read_text())
    record = json.loads((final_directory(directory, 1) / "final_evaluation.json").read_text())
    repository = FileSystemResultRepository(root=root / "final_out")
    expected: set[str] = set()
    for variant in VARIANTS:
        block = record["variants"][variant.value]
        assert block["run_id"] == permit["predicted"][variant.value]["run_id"]
        manifest = repository.read_manifest(RunId(ContentDigest.sha256(block["run_id"])))
        assert isinstance(manifest, RunManifest), manifest
        assert manifest.config.swap_table_ref == successor
        for item in permit["reads"][variant.value]:
            name, access_class, week = item.split(":", 1)[1].split("/")
            expected.add(f"sealed/{name.split('_')[0]}/{access_class}/{week}.csv")
    assert opened == expected
    assert all(item.startswith("sealed/USDJPY/") for item in opened)
    for variant in VARIANTS:
        activity = _run_activity(repository, record["variants"][variant.value]["run_id"])
        assert activity.completed >= 1, (variant, "完了した取引が無い")
        assert activity.settled >= 1, (variant, "仮決済が無い")
        assert activity.completed_profit_nonzero, (variant, "完了した取引の損益が 0")
        assert activity.settled_profit_nonzero, (variant, "仮決済の損益が 0")
        closed_count, settlement_count = _recorded_counts(directory, variant)
        assert closed_count >= 1, (variant, "記録の完了した取引の数が 0")
        assert settlement_count >= 1, (variant, "記録の仮決済の数が 0")
        swap = _swap_activity(repository, record["variants"][variant.value]["run_id"])
        assert swap.on_completed >= 1, (variant, "完了した取引にスワップの計上が無い")
        assert swap.on_remaining >= 1, (variant, "残った建玉にスワップの計上が無い")
        assert swap.amount_nonzero, (variant, "スワップの計上の額が 0")


# --- CT-22・CT-23・CT-25・CT-27: 円以外の決済通貨の候補の本番の run（D06 §19.14） ---------------
#
# EURUSD（決済通貨は米ドル）の探索の実験を、研究期間の OANDA MT5 の経路の人工の snapshot（EURUSD
# と、換算の snapshot の USDJPY。両組）で 1 回実行し、封印の人工の snapshot（EURUSD と USDJPY の
# 1 分足。両組）を置く（`tests/fixtures/final_conversion.py`。**人工データ**）。作業場は 1 回だけ
# 作り、各テストは写しで動かす（写しの origin を指し直す）。

_CONV_COPIED = (
    "configs/calendars/fx_ny17_v1.yaml",
    "configs/calendars/timeframes_v2.yaml",
    "configs/symbols/EURUSD.yaml",
    "configs/symbols/USDJPY.yaml",
    "configs/policies/research/research_policy_v1.yaml",
)
_CONV_EXPERIMENT = "configs/experiments/final_conversion.yaml"
#: 換算の snapshot（USDJPY）の研究履歴の足の始まり（EURUSD の 1 時間足の始まりより 9 日前。
#: CT-27 のカレンダーの食い違いを換算の snapshot の期間にだけ置く）。
_CONV_RESEARCH_START = UtcTime.parse("2014-09-21T00:00:00Z")


@dataclass(frozen=True, slots=True)
class _ConvEnv:
    base: Path
    facts: CandidateFacts
    research: dict[str, Paired[str]]
    sealed: dict[str, Paired[str]]


@dataclass(frozen=True, slots=True)
class _ConvCopy:
    root: Path
    facts: CandidateFacts

    @property
    def repo(self) -> Path:
        return self.root / "repo"

    @property
    def home(self) -> Path:
        return self.root / "githome"

    @property
    def snapshots(self) -> Path:
        return self.repo / "data" / "snapshots"

    @property
    def directory(self) -> Path:
        return self.root / "out/runs/experiments/final_conv/v1"

    def git(self, *args: str) -> str:
        from tests.fixtures.git_origin import git

        return git(self.repo, *args, home=self.home)

    def commit_and_push(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", message)
        self.git("push", "--quiet", "origin", "main")

    def origin_head(self) -> str:
        return self.git("ls-remote", "origin", "refs/heads/main").split()[0]


def _sealed_set(
    snapshots: Path, *, calendar_version: int = 1, fetch: Paired[str] | None = None
) -> dict[str, Paired[str]]:
    from odyssey_fx.marketdata.domain.time_rule import TimeRuleVariant as _Variant
    from tests.fixtures import final_conversion as fc

    calendar = market.calendar()
    eur = fc.eurusd_sealed_bars()
    jpy = {"1m": fc.quarter_minutes(fc.USDJPY, fc.SEALED, fc.RATE, calendar)}
    variants = Paired(standard=_Variant.STANDARD, candidate=_Variant.CANDIDATE)
    return {
        "EURUSD": variants.map(
            lambda _, variant: fc.sealed_snapshot(
                snapshots,
                eur,
                variant,
                fc.EURUSD,
                acquisition_start=ACQUISITION_START,
                calendar_version=calendar_version,
            )
        ),
        "USDJPY": variants.map(
            lambda name, variant: fc.sealed_snapshot(
                snapshots,
                jpy,
                variant,
                fc.USDJPY,
                acquisition_start=ACQUISITION_START,
                calendar_version=calendar_version,
                fetch_sha=fc.FETCH_SHA if fetch is None else fetch.of(name),
            )
        ),
    }


@pytest.fixture(scope="module")
def conv_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_ConvEnv]:
    from odyssey_fx.app.cli.main import main
    from odyssey_fx.marketdata.domain.time_rule import TimeRuleVariant as _Variant
    from tests.fixtures import final_conversion as fc
    from tests.fixtures.evaluation.research_policies import TEST_COMPARISON_BASIS
    from tests.fixtures.evaluation.search_experiments import BASE_EXPERIMENT, search_experiment_text

    base = tmp_path_factory.mktemp("final-conv")
    home = base / "githome"
    repo = base / "repo"
    with pytest.MonkeyPatch.context() as patch:
        isolate_git(patch, home)
        for name in _CONV_COPIED:
            target = repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((_ROOT / name).read_bytes())
        (repo / "uv.lock").write_text("# synthetic uv.lock (conversion final run)\n")
        shutil.copytree(_ROOT / "docs/design/time_rules", repo / "docs/design/time_rules")
        append_registry_entry(repo, "research_policy", 1)
        strategy = repo / "configs/strategies/strategy_b_eurusd.yaml"
        strategy.parent.mkdir(parents=True, exist_ok=True)
        strategy.write_text(
            (_ROOT / "configs/strategies/strategy_b_v1.yaml")
            .read_text(encoding="utf-8")
            .replace("USDJPY/", "EURUSD/"),
            encoding="utf-8",
        )
        snapshots = repo / "data" / "snapshots"
        calendar = market.calendar()
        eur = fc.eurusd_bars(
            t02_market.GENERATION_INTERVAL,
            Interval(start=UtcTime.parse("2014-12-28T22:00:00Z"), end=t02_market.RUN_INTERVAL.end),
            minutes=Interval(
                start=UtcTime.parse("2014-12-28T22:00:00Z"), end=t02_market.RUN_INTERVAL.end
            ),
        )
        jpy = {
            "1m": fc.quarter_minutes(
                fc.USDJPY,
                Interval(start=_CONV_RESEARCH_START, end=t02_market.RUN_INTERVAL.end),
                fc.RATE,
                calendar,
            )
        }
        variants = Paired(standard=_Variant.STANDARD, candidate=_Variant.CANDIDATE)
        research = {
            "EURUSD": variants.map(
                lambda _, variant: fc.research_snapshot(snapshots, eur, variant, fc.EURUSD)
            ),
            "USDJPY": variants.map(
                lambda _, variant: fc.research_snapshot(snapshots, jpy, variant, fc.USDJPY)
            ),
        }
        basis = (
            TEST_BASIS.replace("1" * 64, research["EURUSD"].standard)
            .replace("2" * 64, research["EURUSD"].candidate)
            .replace("USDJPY/", "EURUSD/")
        )
        text = policy_v3_text(
            version=3,
            replace={
                **meeting_lines(3),  # この人工データでは検証の区間に取引が無い
                "split": _SPLIT,
                "purpose": "  purpose: STANDARD",
                "basis": basis,
                "comparison_basis": TEST_COMPARISON_BASIS.replace("USDJPY", "EURUSD"),
            },
        )
        write_policy(repo, "research_policy", 3, text)
        append_registry_entry(repo, "research_policy", 3)
        (repo / "research").mkdir(exist_ok=True)
        for name in ("trial_ledger.jsonl", "final_validations.jsonl", "quality_access_log.jsonl"):
            (repo / "research" / name).write_bytes(b"")
        single = (
            (_ROOT / BASE_EXPERIMENT)
            .read_text(encoding="utf-8")
            .replace("0" * 64, research["EURUSD"].standard)
            .replace('execution_series: "USDJPY/15m/bid"', 'execution_series: "EURUSD/15m/bid"')
            .replace('  - "USDJPY/15m/bid"', '  - "EURUSD/15m/bid"')
            .replace('    USDJPY: "0.05"', '    EURUSD: "0.05"')
            .replace(
                "configs/strategies/strategy_b_v1.yaml", "configs/strategies/strategy_b_eurusd.yaml"
            )
            .replace("configs/calendars/timeframes_v1.yaml", "configs/calendars/timeframes_v2.yaml")
        )
        searched = search_experiment_text(
            single,
            experiment_id="final_conv",
            axes=_AXES,
            final_holdout=(
                '{interval: {start: "2024-01-01T00:00:00Z", end: "2030-01-01T00:00:00Z"},'
                ' purpose: "人工の円以外の候補を封印期間で 1 回だけ確かめる"}'
            ),
            candidate_snapshot=research["EURUSD"].candidate,
        )
        marker = f'  candidate: "{research["EURUSD"].candidate}"\n'
        assert searched.count(marker) == 1
        searched = searched.replace(
            marker,
            marker
            + "conversion_snapshots:\n"
            + f'  standard: "{research["USDJPY"].standard}"\n'
            + f'  candidate: "{research["USDJPY"].candidate}"\n',
        )
        experiment = repo / _CONV_EXPERIMENT
        experiment.parent.mkdir(parents=True, exist_ok=True)
        experiment.write_text(searched, encoding="utf-8")
        out = base / "out"
        code = main(
            [
                "experiment",
                "run",
                "--experiment",
                str(experiment),
                "--snapshots",
                str(snapshots),
                "--out",
                str(out),
                "--repo-root",
                str(repo),
            ]
        )
        assert code == 0
        directory = out / "runs/experiments/final_conv/v1"
        facts = ExperimentCandidates(repo).read(directory, 1)
        assert facts.conversion_snapshots == research["USDJPY"]
        assert facts.conversion_symbols == frozenset({"USDJPY"})
        assert facts.completed and facts.combined is SearchVerdict.MEETS_STANDARD
        trials = Paired.build(lambda variant: _int(facts.final_trials.of(variant)))
        sealed = _sealed_set(snapshots)
        window_config(repo, merge_time=_MERGE_TIME)
        rules_digest = forward_rules_config(repo, min_days=_LENGTH_DAYS)
        write_review(repo, [facts.key], trials=trials)
        write_fixation(
            repo,
            facts.key,
            length_days=_LENGTH_DAYS,
            trials=trials,
            forward_rules_digest=rules_digest,
        )
        publish_repo(repo, base / "origin.git", home=home, date=str(T_FIX))
    yield _ConvEnv(base=base, facts=facts, research=research, sealed=sealed)


def _conv_copy(env: _ConvEnv, tmp_path: Path) -> _ConvCopy:
    """作業場を写し、写しの worktree が写しの origin を指すようにする。"""
    root = tmp_path / "copy"
    shutil.copytree(env.base, root, symlinks=True)
    copy = _ConvCopy(root=root, facts=env.facts)
    copy.git("remote", "set-url", "origin", str(root / "origin.git"))
    return copy


def _conv_validate(copy: _ConvCopy, out_root: Path) -> FinalValidationOutcome:
    with pytest.MonkeyPatch.context() as patch:
        isolate_git(patch, copy.home)
        return final_validate(
            FinalValidationRequest(
                experiment_dir=copy.directory,
                execution=1,
                repo_root=copy.repo,
                snapshots_root=copy.snapshots,
                out_root=out_root,
                by="人工の実行者",
            ),
            candidates=_Candidates(copy.facts),
            runner=RecordedFinalRunner(
                repo_root=copy.repo, snapshots_root=copy.snapshots, out_root=out_root
            ),
        )


def test_ct22_ct23_the_sealed_reads_carry_the_usdjpy_leg_and_the_prediction_matches(
    conv_env: _ConvEnv, tmp_path: Path
) -> None:
    """CT-22: その組の `RunConfig` の並びに EURUSD と USDJPY の partition が入り、換算の snapshot は
    記録票のその組の研究期間の USDJPY。予測 `RunId` が実際の run と一致する（P4F）。CT-23 の本番の
    run の側: 換算用の読み取りの行・許可の記録・台帳の別の項目、状態は SEALED のまま。
    円に直した記録の観測の時刻は、封印の期間に入る。"""
    from odyssey_fx.app.sealed_intake import parse_consumption_bytes
    from odyssey_fx.marketdata.domain.consumption_log import ParsedAccessLog
    from tests.fixtures import final_conversion as fc

    copy = _conv_copy(conv_env, tmp_path)
    final_out = tmp_path / "final_out"
    supplies: list[ConversionSupply] = []

    def supplied(**sources: Any) -> ConversionSupply:
        supplies.append(conversion_supply(**sources))
        return supplies[-1]

    with _recorded_reads() as reads, pytest.MonkeyPatch.context() as patch:
        patch.setattr(final_run, "conversion_supply", supplied)
        outcome = _conv_validate(copy, final_out)
    assert outcome.exit_code == EXIT_OK, (outcome.detail, outcome.lines)
    final = final_directory(copy.directory, 1)
    record = json.loads((final / "final_evaluation.json").read_text())
    permit = json.loads((final / "permit.json").read_text())
    # 足を読む順（D67 第3.1節の 6）: 組ごとに、EURUSD の研究の足 → 許可の並びの封印の足 →
    # 円に直すための USDJPY の研究の足。
    expected: list[str] = []
    for variant in VARIANTS:
        expected += _research_reads(copy.snapshots, conv_env.research["EURUSD"].of(variant))
        expected += permit["reads"][variant.value]
        expected += _research_reads(copy.snapshots, conv_env.research["USDJPY"].of(variant))
    assert reads == expected
    # 円に直す 1 分足は、研究の期間も封印の期間も、EURUSD は取引する通貨の足から、USDJPY は換算の足
    # から渡る（EURUSD の脚は USDCHF 型の候補だけが使うので、記録には出ない）。
    assert len(supplies) == len(VARIANTS)
    researched = t02_market.RUN_INTERVAL.end
    last = (Interval(start=researched - timedelta(days=1), end=researched), fc.sealed_weeks()[-1])
    for made in supplies:
        for symbol, rate in ((fc.EURUSD, fc.EURUSD_RATE), (fc.USDJPY, fc.RATE)):
            for span in last:
                minute = made.quotes.last_minute(symbol, span.end)
                assert minute is not None and span.contains(minute.bar_start), (symbol, span)
                assert str(minute.close.value) == rate
    repository = FileSystemResultRepository(root=final_out)
    for variant in VARIANTS:
        block = record["variants"][variant.value]
        assert block["run_id"] == permit["predicted"][variant.value]["run_id"]
        manifest = repository.read_manifest(RunId(ContentDigest.sha256(block["run_id"])))
        assert isinstance(manifest, RunManifest), manifest
        config = manifest.config
        assert config.conversion_snapshot_ref is not None
        assert str(config.conversion_snapshot_ref.snapshot_id) == conv_env.research["USDJPY"].of(
            variant
        )
        legs = [
            item for item in config.sealed_reads if str(item.partition_id.series.symbol) == "USDJPY"
        ]
        assert legs and {str(item.partition_id.series) for item in legs} == {"USDJPY/1m/bid"}
        assert {item.snapshot_id for item in legs} == {conv_env.sealed["USDJPY"].of(variant)}
        executed = [item for item in config.sealed_reads if item not in legs]
        assert {str(item.partition_id.series.symbol) for item in executed} == {"EURUSD"}
        assert {f"{item.snapshot_id}:{item.partition_id}" for item in config.sealed_reads} == set(
            permit["reads"][variant.value]
        )
    assert not any("USDJPY" in name for name in permit["targets"])
    assert len(permit["conversion_reads"]) == permit["conversion_read_count"] > 0
    store = ParquetSnapshotStore(root=copy.snapshots)
    for _, name in conv_env.sealed["USDJPY"].items():
        data = (copy.snapshots / name / "access_log.jsonl").read_bytes()
        parsed = parse_consumption_bytes(data, store.read_manifest(name))
        assert isinstance(parsed, ParsedAccessLog)
        assert parsed.consumed() == frozenset()  # SEALED のまま
        assert {row.kind.value for row in parsed.rows} == {"CONVERSION_READ"}
    (row,) = read_final_ledger(copy.repo).rows
    assert row.payload["schema_version"] == 2
    assert row.payload["conversion_read_count"] == len(permit["conversion_reads"])
    for variant in VARIANTS:
        run_hex = record["variants"][variant.value]["run_id"]
        activity = _run_activity(repository, run_hex)
        assert activity.completed >= 1, (variant, "完了した取引が無い")
        assert activity.settled >= 1, (variant, "仮決済が無い")
        assert activity.completed_profit_nonzero, (variant, "完了した取引の損益が 0")
        assert activity.settled_profit_nonzero, (variant, "仮決済の損益が 0")
        evidence = pl.read_parquet(final_out / "runs" / run_hex / "EVIDENCE.parquet")
        observed = {
            UtcTime.parse(json.loads(path)["observed_at"])
            for paths in evidence["conversion_paths"].to_list()
            for path in paths
        }
        assert observed and all(fc.SEALED.contains(moment) for moment in observed), variant


def test_ct25_a_usdjpy_partition_of_another_acquisition_round_stops_before_consumption(
    conv_env: _ConvEnv, tmp_path: Path
) -> None:
    """CT-25（仮置き C1-14）: 同じ週の USDJPY の partition の取得の回が執行の通貨ペアの partition と
    違えば、何も書かずに消費の前に止まる（終了コード 7）。"""
    from tests.fixtures import final_conversion as fc

    copy = _conv_copy(conv_env, tmp_path)
    for _, name in conv_env.sealed["USDJPY"].items():
        shutil.rmtree(copy.snapshots / name)
    calendar = market.calendar()
    jpy = {"1m": fc.quarter_minutes(fc.USDJPY, fc.SEALED, fc.RATE, calendar)}
    from odyssey_fx.marketdata.domain.time_rule import TimeRuleVariant as _Variant

    for variant in (_Variant.STANDARD, _Variant.CANDIDATE):
        fc.sealed_snapshot(
            copy.snapshots,
            jpy,
            variant,
            fc.USDJPY,
            acquisition_start=ACQUISITION_START,
            fetch_sha="b" * 64,
        )
    copy.commit_and_push("the USDJPY sealed snapshots of another acquisition round")
    head = copy.origin_head()
    outcome = _conv_validate(copy, tmp_path / "final_out")
    assert (outcome.exit_code, outcome.reason) == (
        EXIT_REFUSED,
        FinalReason.CONVERSION_PARTITION_MISMATCH,
    ), outcome.detail
    assert "acquisition round" in outcome.detail
    assert not final_directory(copy.directory, 1).exists()
    assert copy.origin_head() == head


def test_ct27_the_research_calendar_check_reaches_the_conversion_snapshot(
    conv_env: _ConvEnv, tmp_path: Path
) -> None:
    """CT-27（人間の決定 (22) (a)）: run のカレンダー（版 2）の研究履歴の期間の取引セッションが、
    換算の snapshot の期間でだけ記録票のカレンダー（版 1）と違えば、段 2 (g) で何も書かずに止まる
    （終了コード 7）。同じなら合格する（CT-22 の run）。"""
    copy = _conv_copy(conv_env, tmp_path)
    for paired in conv_env.sealed.values():
        for _, name in paired.items():
            shutil.rmtree(copy.snapshots / name)
    text = (copy.repo / "configs/calendars/fx_ny17_v1.yaml").read_text(encoding="utf-8")
    assert "\nversion: 1\n" in text and "closures: []\n" in text
    (copy.repo / "configs/calendars/fx_ny17_v2.yaml").write_text(
        text.replace("\nversion: 1\n", "\nversion: 2\n", 1).replace(
            "closures: []\n",
            "closures:\n"
            '  - local_date: "2014-09-24"\n'
            "    covers_trading_day: true\n"
            '    note: "人工の休場（換算の snapshot の研究履歴の期間だけにある食い違い）"\n',
        ),
        encoding="utf-8",
    )
    _sealed_set(copy.snapshots, calendar_version=2)
    copy.commit_and_push("sealed snapshots on an artificial calendar v2")
    head = copy.origin_head()
    outcome = _conv_validate(copy, tmp_path / "final_out")
    assert (outcome.exit_code, outcome.reason) == (
        EXIT_REFUSED,
        FinalReason.DATA_CAPABILITY_NOT_MET,
    ), outcome.detail
    assert "conversion snapshot of the record" in outcome.detail, outcome.detail
    assert not final_directory(copy.directory, 1).exists()
    assert copy.origin_head() == head


# --- 段 2 (g) の前後のカレンダーと時刻の規則の表の承認（D09 §9.10.14・§9.10.15 の 4）-----------
#
# 封印の snapshot が記録票と違う版のカレンダーを指す場面を、人工の休場 1 日で作る。足は要らない
# ので、封印の snapshot は manifest だけを写し、窓の材料（`SealedPartitionFact`）を直接作る。


def _closed_calendar_case(
    env: _Env, tmp_path: Path, closed: str
) -> tuple[Path, Path, dict[Variant, str]]:
    """封印の snapshot が、人工の休場 `closed` を足したカレンダーの版 2 を指す作業場。"""
    root, directory = _pristine_copy(env, tmp_path, "calendar")
    repo = root / "repo"
    source = repo / "configs/calendars/fx_ny17_v1.yaml"
    text = source.read_text(encoding="utf-8")
    assert "\nversion: 1\n" in text and "closures: []\n" in text
    (repo / "configs/calendars/fx_ny17_v2.yaml").write_text(
        text.replace("\nversion: 1\n", "\nversion: 2\n", 1).replace(
            "closures: []\n",
            f'closures:\n  - local_date: "{closed}"\n    covers_trading_day: true\n'
            '    note: "人工の休場（封印の期間だけにある食い違い）"\n',
        ),
        encoding="utf-8",
    )
    store = ParquetSnapshotStore(root=repo / "data" / "snapshots")
    names: dict[Variant, str] = {}
    for path in sorted((repo / "data" / "snapshots").iterdir()):
        if not (path / "manifest.json").is_file():
            continue
        manifest = store.read_manifest(path.name)
        if not manifest.sealed_initial_states or manifest.conversion.mt5 is None:
            continue
        moved = replace(manifest, conversion=replace(manifest.conversion, calendar_version=2))
        name = str(moved.snapshot_id())
        store.write_manifest(name, moved)
        names[Variant(manifest.conversion.mt5.time_rule_table.variant.value)] = name
    assert set(names) == set(VARIANTS)
    return root, directory, names


def _sealed_facts(
    root: Path, names: dict[Variant, str], *, weeks: int
) -> list[SealedPartitionFact]:
    """2024-01-01 からの `weeks` 週の、未使用の封印の partition（足は無い）。"""
    store = ParquetSnapshotStore(root=root / "repo" / "data" / "snapshots")
    found: list[SealedPartitionFact] = []
    for variant, name in names.items():
        series = [item.series_id for item in store.read_manifest(name).series]
        start = WINDOW_START
        for _ in range(weeks):
            period = sealed_partition_period(start)
            access = (
                AccessClass.HOLDOUT_SINCE_2024
                if period.end <= ACQUISITION_START
                else AccessClass.FORWARD_HOLDOUT
            )
            for item in series:
                found.append(
                    SealedPartitionFact(
                        snapshot_id=name,
                        partition_id=PartitionId(
                            series=item, access_class=access, period_start=period.start
                        ),
                        variant=variant,
                        digest="0" * 64,
                        approved_at=UtcTime.parse("2026-11-20T00:00:00Z"),
                        state=HoldoutState.SEALED,
                    )
                )
            start = period.end
    return found


def _final_runner(root: Path) -> RecordedFinalRunner:
    return RecordedFinalRunner(
        repo_root=root / "repo",
        snapshots_root=root / "repo" / "data" / "snapshots",
        out_root=root / "final_out",
    )


def test_the_warmup_counts_the_bars_of_the_sealed_calendar(env: _Env, tmp_path: Path) -> None:
    """ウォームアップは、run と同じ封印のカレンダーの予定の足で数える（要決定 R4b-B の (a)）。

    検証戦略 B は日足 60 本を求める。使える窓の始まりは 2024-01-07 22:00Z（日曜）なので、休場が
    無ければ 12 週後の金曜 2024-03-29 の終わりにそろう。封印のカレンダーだけにある休場 1 日
    （2024-02-14）を挟むと、次の取引日（2024-04-01）の終わりまで延びる。
    """
    root, directory, names = _closed_calendar_case(env, tmp_path, "2024-02-14")
    runner = _final_runner(root)
    prepared = runner.prepare(env.facts, directory)
    assert isinstance(prepared, FinalRunPreparation), prepared
    derived = derive_window(
        _sealed_facts(root, names, weeks=20),
        facts=env.facts,
        preparation=prepared,
        t_fix=UtcTime.parse("2024-05-20T00:00:00Z"),
        excluded=[sealed_partition_period(WINDOW_START)],
        length_days=1,
    )
    assert isinstance(derived, FinalWindow), derived
    assert derived.consumption.start == UtcTime.parse("2024-01-07T22:00:00Z")
    assert derived.scoring_start == UtcTime.parse("2024-04-01T21:00:00Z")


def test_an_unreadable_sealed_calendar_stops_the_window(env: _Env, tmp_path: Path) -> None:
    """封印のカレンダーを読めなければ、別のカレンダーで数えずに止まる（何も書かない）。"""
    root, directory, names = _closed_calendar_case(env, tmp_path, "2024-02-14")
    (root / "repo/configs/calendars/fx_ny17_v2.yaml").unlink()
    prepared = _final_runner(root).prepare(env.facts, directory)
    assert isinstance(prepared, FinalRunPreparation), prepared
    derived = derive_window(
        _sealed_facts(root, names, weeks=20),
        facts=env.facts,
        preparation=prepared,
        t_fix=UtcTime.parse("2024-05-20T00:00:00Z"),
        excluded=[sealed_partition_period(WINDOW_START)],
        length_days=1,
    )
    assert isinstance(derived, WindowRefusal)
    assert derived.reason is FinalReason.DATA_CAPABILITY_NOT_MET


@pytest.mark.parametrize(("shortfall", "refused"), [("2023-10-19", True), ("2023-10-18", False)])
def test_the_history_check_counts_back_on_the_sealed_calendar(
    env: _Env,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shortfall: str,
    refused: bool,
) -> None:
    """能力検査が遡る履歴も、封印のカレンダーの予定の足で数える（D09 §9.10.15 の 4）。

    採点の始まりを 2024-01-11 22:00Z に置くと、日足 60 本は、休場が無ければ 2023-10-20 の取引日
    から。封印のカレンダーだけにある休場（2024-01-03）を挟むと 1 取引日前の 2023-10-19 からになる。
    """
    root, directory, names = _closed_calendar_case(env, tmp_path, "2024-01-03")
    runner = _final_runner(root)
    prepared = runner.prepare(env.facts, directory)
    assert isinstance(prepared, FinalRunPreparation), prepared
    window = derive_window(
        _sealed_facts(root, names, weeks=4),
        facts=env.facts,
        preparation=prepared,
        t_fix=UtcTime.parse("2024-02-01T00:00:00Z"),
        excluded=[],
        length_days=1,
    )
    assert isinstance(window, FinalWindow), window
    window = replace(window, scoring_start=UtcTime.parse("2024-01-11T22:00:00Z"))
    start = UtcTime.parse(f"{shortfall}T10:00:00Z")
    opened = ParquetSnapshotStore.read_manifest

    def readable(store: ParquetSnapshotStore, snapshot_id: str) -> object:
        manifest = opened(store, snapshot_id)
        series = next(
            item.series_id for item in manifest.series if item.series_id.timeframe.id == "15m"
        )
        return SimpleNamespace(
            manifest=manifest,
            report=IntegrityReport(
                results=(
                    CheckResult(
                        kind=CheckKind.ACQUISITION_SHORTFALL,
                        severity=Severity.INFO,
                        series=series,
                        interval=Interval(start=start, end=start + timedelta(hours=1)),
                    ),
                )
            ),
        )

    monkeypatch.setattr(ParquetSnapshotStore, "open_readable", readable)
    planned = runner.plan(env.facts, window, prepared)
    if refused:
        assert isinstance(planned, WindowRefusal)
        assert planned.reason is FinalReason.DATA_CAPABILITY_NOT_MET
        assert "record snapshot fall in" in planned.detail
    else:
        assert not isinstance(planned, WindowRefusal), planned


@pytest.mark.parametrize("broken", ["revoked", "missing", "unreadable"])
def test_an_unapproved_time_rule_table_of_the_record_stops_before_consumption(
    conv_env: _ConvEnv, tmp_path: Path, broken: str
) -> None:
    """記録票の snapshot の時刻の規則の表が、研究の後に承認済みでなくなっていれば、何も書かずに
    消費の前に止まる（D09 §9.10.15 の 4。終了コード 7）。封印の側の一覧は変えない。"""
    copy = _conv_copy(conv_env, tmp_path)
    path = copy.repo / "docs/design/time_rules/approved_time_rule_tables.yaml"
    text = path.read_text(encoding="utf-8")
    assert text.count("    revoked: null\n") == 1
    if broken == "revoked":
        path.write_text(
            text.replace("    revoked: null\n", '    revoked: "人工の取り消し"\n'), encoding="utf-8"
        )
    elif broken == "missing":
        path.write_text("schema_version: 1\ntables: []\n", encoding="utf-8")
    else:
        path.unlink()
    copy.commit_and_push("an artificial change of the approved list")
    head = copy.origin_head()
    outcome = _conv_validate(copy, tmp_path / "final_out")
    assert (outcome.exit_code, outcome.reason) == (
        EXIT_REFUSED,
        FinalReason.DATA_CAPABILITY_NOT_MET,
    ), outcome.detail
    assert "record snapshot" in outcome.detail
    assert not final_directory(copy.directory, 1).exists()
    assert copy.origin_head() == head


def test_a_volume_reader_stops_before_consumption(
    env: _Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """出来高を読む戦略は、封印を開く前に、何も書かずに止まる（D06 §10.5 の手順2b。終了コード 7）。

    カタログに出来高を読む部品が無いので、戦略が出来高を読むことだけを差し替える。
    """
    monkeypatch.setattr(
        final_run, "volume_inputs", lambda _: (("stop_level", None, HOURLY_SERIES),)
    )
    root, directory = _pristine_copy(env, tmp_path, "volume")
    outcome = _validate_copy(root, directory, env.facts)
    assert (outcome.exit_code, outcome.reason) == (
        EXIT_REFUSED,
        FinalReason.DATA_CAPABILITY_NOT_MET,
    ), outcome.detail
    assert "reads a volume" in outcome.detail
    assert not final_directory(directory, 1).exists()
    assert read_final_ledger(root / "repo").rows == ()


def test_a_failed_commit_unit_leaves_no_sealed_values(
    env: _Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D06 §4.4 の注記 9: 封印を読む run の失敗診断と画面に、値と例外の文が 1 つも出ない。"""
    root, directory = _pristine_copy(env, tmp_path, "failed-unit")
    seen: list[str] = []

    def broken(ledger: Any, *, position: Any, balance: Any, **_: Any) -> Any:
        seen.extend((str(balance.amount), str(position.entry_price.value)))
        seen.append(str(position.protection.stop_loss.value))
        raise KernelValueError(f"artificial {balance} at {position.entry_price}")

    monkeypatch.setattr(loop, "commit_entry_fill", broken)
    outcome = _validate_copy(root, directory, env.facts)

    assert outcome.exit_code != EXIT_OK
    (path,) = (root / "final_out" / "runs").glob("*/failed_unit.*.json")
    text = path.read_text(encoding="utf-8")
    payload = json.loads(text)
    assert payload["values_withheld"] is True
    assert payload["commit_unit"] == "ENTRY_FILL"
    assert not {"failure", "state_before", "run_interval"} & set(payload)
    assert len(seen) == 3
    shown = " ".join((text, str(outcome.detail), *outcome.lines))
    for value in (*seen, "artificial"):
        assert value not in shown
