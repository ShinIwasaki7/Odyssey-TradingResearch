"""試行台帳の行と台帳のファイルをテストの中で組み立てる（D09 §10.12、§13 の v0.3 の意味論テスト）。

台帳はテストの中のリポジトリのルートディレクトリに作り、ロック・途中停止・合流は、
ファイルを直接組み立てて作る（実データも git も使わない。D09 §13）。
行の値は人工のもので、比較の前提は形だけを満たす。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Final

from odyssey_fx.backtest.domain.account import AccountSpec
from odyssey_fx.backtest.domain.policies import RunEndMode
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.ids import AccountId, ExperimentId, SnapshotId
from odyssey_fx.common.money import CurrencyCode, Money, decimal_from_str
from odyssey_fx.common.refs import (
    CodeDigest,
    ContentDigest,
    EnvDigest,
    LockDigest,
    PolicyRef,
    SnapshotRef,
    StrategyRef,
)
from odyssey_fx.common.symbol import Symbol, SymbolSpecRef
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.timeframe import TimeframeRef
from odyssey_fx.evaluation.adapters.fs_store import (
    TRIAL_LEDGER_PATH,
    ledger_line_bytes,
    read_trial_ledger_file,
)
from odyssey_fx.evaluation.application.ports import TrialLedgerContents
from odyssey_fx.evaluation.domain.experiment import ExperimentStatus
from odyssey_fx.evaluation.domain.search import (
    TRIAL_LEDGER_SCHEMA_VERSION,
    TRIAL_LEDGER_SCHEMA_VERSION_2,
    TRIAL_LEDGER_SCHEMA_VERSION_4,
    ComparisonBasis,
    EvidenceAxis,
    LedgerResults,
    LedgerRowKind,
    ProfitabilityAxis,
    SearchVerdict,
    StandardPurpose,
    TrialLedgerEntry,
    TrialLedgerEntryV3,
    TrialLedgerEntryV4,
    TrialLedgerEvent,
    TrialLedgerLine,
    VariantLedgerResult,
    finished_entry,
)
from odyssey_fx.evaluation.domain.variant import Paired, RunVariants, Variant
from odyssey_fx.marketdata.domain.series import PriceBasis, SeriesId

__all__ = [
    "basis",
    "chain",
    "experiment_id",
    "finished",
    "ledger_path",
    "screening_started",
    "started",
    "version_2",
    "version_4",
    "with_nonce",
    "without_candidate",
    "write_ledger",
]

_M15: Final = TimeframeRef(id="15m", version=1)


def _policy(kind: str) -> PolicyRef:
    return PolicyRef(policy_kind=kind, policy_id=kind, version=1, digest=digest(kind))


def basis() -> Paired[ComparisonBasis]:
    """形だけを満たす組ごとの比較の前提（値はテスト用。2026-10-21 改訂で組の写像）。"""
    return Paired.build(variant_basis)


def variant_basis(variant: Variant) -> ComparisonBasis:
    """組 1 つの比較の前提（snapshot は組ごとに別の値）。"""
    return ComparisonBasis(
        research_policy_ref=_policy("research"),
        metric_set_version=2,
        snapshot_ref=SnapshotRef(snapshot_id=SnapshotId(digest(f"snapshot {variant.value}"))),
        strategy_ref=StrategyRef(strategy_id="strategy_b", version=1, digest=digest("strategy")),
        execution_series=SeriesId(symbol=Symbol("USDJPY"), timeframe=_M15, basis=PriceBasis.BID),
        seed=0,
        account=AccountSpec(
            account_id=AccountId("ACC1"),
            currency=CurrencyCode("JPY"),
            initial_balance=Money(decimal_from_str("1000000"), CurrencyCode("JPY")),
        ),
        risk_policy_ref=_policy("risk"),
        execution_policy_ref=_policy("execution"),
        cost_model_ref=_policy("cost"),
        conversion_policy_ref=_policy("conversion"),
        delay_scenario_ref=_policy("delay"),
        symbol_spec_ref=SymbolSpecRef(symbol=Symbol("USDJPY"), version=1, digest=digest("spec")),
        calendar_ref="fx_ny17@v1",
        timeframe_def_refs=(_M15,),
        code_digest=CodeDigest(digest("code")),
        lock_digest=LockDigest(digest("lock")),
        env_digest=EnvDigest(digest("env")),
        variant=variant,
        time_rule_table_ref=None,
        run_end=RunEndMode.MARK_TO_MARKET,
    )


def experiment_id(name: str) -> ExperimentId:
    return ExperimentId(digest(f"experiment {name}"))


def started(
    name: str = "a",
    execution: int = 1,
    *,
    nonce: str = "0" * 32,
    purpose: StandardPurpose = StandardPurpose.MECHANISM_CHECK,
) -> TrialLedgerEntryV3:
    """開始の行（`name` ごとに別の実験。いま書く形 = 形式版 3 の探索の行）。"""
    return TrialLedgerEntryV3(
        schema_version=TRIAL_LEDGER_SCHEMA_VERSION,
        event=TrialLedgerEvent.STARTED,
        experiment_id=experiment_id(name),
        execution=execution,
        execution_nonce=nonce,
        experiment_name=f"exp_{name}",
        experiment_version=1,
        strategy_id="strategy_b",
        basis=basis(),
        trial_count=4,
        search_plan_digest=digest(f"plan {name}"),
        validation_intervals=(
            Interval(
                start=UtcTime.parse("2015-01-08T22:00:00Z"),
                end=UtcTime.parse("2015-01-12T22:00:00Z"),
            ),
        ),
        final_holdout=None,
        purpose=purpose,
        lineage=None,
        status=None,
        verdict=None,
        frequency_class=None,
        results=None,
        kind=LedgerRowKind.SEARCH,
        screening_result=None,
        screening_artifact_digest=None,
    )


def screening_started(name: str = "a", execution: int = 1) -> TrialLedgerEntryV3:
    """事前スクリーニングの開始の行（本番の実験 `exp_<name>` の事前スクリーニング。
    識別子は本番と別）。"""
    return replace(
        started(name, execution),
        experiment_id=experiment_id(f"screening {name}"),
        experiment_name=f"screening_exp_{name}",
        kind=LedgerRowKind.SCREENING,
    )


def version_2(entry: TrialLedgerEntry) -> TrialLedgerEntry:
    """同じ中身の形式版 2 の行（もう書いてある行の形。種類と事前スクリーニングの欄が無い）。"""
    values = {name: getattr(entry, name) for name in TrialLedgerEntry.__dataclass_fields__}
    return TrialLedgerEntry(**{**values, "schema_version": TRIAL_LEDGER_SCHEMA_VERSION_2})


def version_4(entry: TrialLedgerEntry) -> TrialLedgerEntryV4:
    """同じ中身の形式版 4 の行（D68 の決定 D68-2。製品のコードは D68 §5.1 の順 3 まで書かない）。"""
    values = {name: getattr(entry, name) for name in TrialLedgerEntryV4.__dataclass_fields__}
    return TrialLedgerEntryV4(**{**values, "schema_version": TRIAL_LEDGER_SCHEMA_VERSION_4})


def without_candidate(entry: TrialLedgerEntry) -> TrialLedgerEntryV4:
    """結末の行から候補の組の結果を取り除いた、形式版 4 の行（判定は標準の組のもの）。"""
    assert entry.results is not None
    standard = entry.results.variants.standard
    variants = RunVariants(standard=standard, candidate=None)
    return replace(
        version_4(entry),
        verdict=standard.verdict,
        results=LedgerResults(split=False, hold=None, variants=variants),
    )


def finished(
    opening: TrialLedgerEntry,
    *,
    verdict: SearchVerdict = SearchVerdict.INSUFFICIENT_EVIDENCE,
    status: ExperimentStatus = ExperimentStatus.COMPLETED,
) -> TrialLedgerEntry:
    """開始の行に対応する結末の行（不変項目は開始の行から写す）。組の判定と両組の判定は同じ値。"""
    item = VariantLedgerResult(
        status=status,
        verdict=verdict,
        frequency_class="LOW",
        profitability=ProfitabilityAxis.MET,
        evidence=EvidenceAxis.INSUFFICIENT
        if verdict is SearchVerdict.INSUFFICIENT_EVIDENCE
        else EvidenceAxis.SUFFICIENT,
        hold=True if verdict is SearchVerdict.INSUFFICIENT_EVIDENCE else None,
    )
    results = LedgerResults(
        split=False,
        hold=item.hold,
        variants=RunVariants(standard=item, candidate=item),
    )
    return finished_entry(opening, status=status, verdict=verdict, results=results)


def chain(
    entries: Sequence[TrialLedgerEntry], prev: ContentDigest | None = None
) -> list[TrialLedgerLine]:
    """台帳の行を鎖でつなぐ（各行の `prev` に直前の行の `digest`）。"""
    lines: list[TrialLedgerLine] = []
    for entry in entries:
        line = TrialLedgerLine.of(entry, prev)
        lines.append(line)
        prev = line.digest
    return lines


def ledger_path(root: Path) -> Path:
    return Path(root) / TRIAL_LEDGER_PATH


def write_ledger(
    root: Path, lines: Sequence[TrialLedgerLine | bytes], *, tail: bytes = b""
) -> Path:
    """台帳のファイルを書く（行の包みは符号化し、`bytes` はそのまま書く。`tail` は末尾の断片）。"""
    path = ledger_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = b"".join(item if isinstance(item, bytes) else ledger_line_bytes(item) for item in lines)
    path.write_bytes(data + tail)
    return path


def with_nonce(entry: TrialLedgerEntry, nonce: str) -> TrialLedgerEntry:
    return replace(entry, execution_nonce=nonce)


# --- 採用審査のテストが共有する補助（D35 の PR 2-3。3 つのテストに同じ本体で複製されていた） -----


def _trial_lines(repo: Path) -> tuple[TrialLedgerLine, ...]:
    contents = read_trial_ledger_file(repo / TRIAL_LEDGER_PATH)
    assert isinstance(contents, TrialLedgerContents), contents
    return contents.lines


def _promote(repo: Path, experiment_id: ExperimentId, execution: int) -> None:
    """その実行の結末の行（台帳の最後の行）の判定を人工の `MEETS_STANDARD` にする。"""
    lines = list(_trial_lines(repo))
    last = lines[-1].entry
    assert (last.experiment_id, last.execution, last.event) == (
        experiment_id,
        execution,
        TrialLedgerEvent.FINISHED,
    )
    assert last.results is not None
    variants = last.results.variants.map(
        lambda _, item: replace(
            item,
            verdict=SearchVerdict.MEETS_STANDARD,
            frequency_class="ALL",
            profitability=ProfitabilityAxis.MET,
            evidence=EvidenceAxis.SUFFICIENT,
            hold=None,
        )
    )
    entry = replace(
        last,
        verdict=SearchVerdict.MEETS_STANDARD,
        results=LedgerResults(split=False, hold=None, variants=variants),
    )
    lines[-1] = TrialLedgerLine.of(entry, lines[-1].prev)
    (repo / TRIAL_LEDGER_PATH).write_bytes(b"".join(ledger_line_bytes(line) for line in lines))
