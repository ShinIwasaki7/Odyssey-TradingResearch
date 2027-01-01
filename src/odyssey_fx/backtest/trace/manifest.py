"""run manifest と実行前のデータ能力検査の結果（D06 §9.3・§10.5）。

manifest は JSON で保存する（ADR-0027）。識別・入力・ポリシー・実行の構造・足内競合・
能力検査・状態の7群を持つ。能力検査の結果は合格・不合格のどちらでも保存し、不合格の個別結果を
落とさない。階層の検査だけは、合格の記録を件数とハッシュ値に畳む（D65 第4節の決定 1・2）。

`ConfigDigest` の対象は「識別」を除く入力とポリシーの群である。口座仕様を入力群に含めるのは、
初期残高だけを変えた実行が数量・損益・資産推移をすべて変えるのに、含めないと同じ
`ConfigDigest` と `RunId` になり、別の結果が同じ `runs/<run_id>/` を指すためである。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields
from decimal import Decimal
from typing import Final

from odyssey_fx.backtest.domain.policies import (
    HierarchyCheckResult,
    ResolutionHierarchy,
    RunConfig,
    RunEndMode,
)
from odyssey_fx.backtest.trace.hierarchy_summary import HierarchySummary
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.money import CurrencyCode
from odyssey_fx.common.reason import Reason
from odyssey_fx.common.refs import CodeDigest, ConfigDigest, EnvDigest, LockDigest, SnapshotRef
from odyssey_fx.common.refs import run_id as run_id_of
from odyssey_fx.common.symbol import SymbolSpecRef
from odyssey_fx.common.time import Interval, PhaseSet
from odyssey_fx.common.timeframe import TimeframeRef
from odyssey_fx.marketdata.domain.integrity import IntegrityReport
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.snapshot import SourceFile
from odyssey_fx.marketdata.domain.time_rule import TimeRuleTableRef

__all__ = [
    "ConversionCapability",
    "ConversionLegCapability",
    "CoverageCapability",
    "DataCapabilityReport",
    "ResumptionCounts",
    "RunManifest",
    "SeriesCoverageReport",
    "config_digest_of",
    "config_mapping",
    "legacy_config_digest_of",
]


@dataclass(frozen=True, slots=True)
class SeriesCoverageReport:
    """能力検査の報告の系列ごとの被覆（D06 §18.9 の 4。件数・時刻だけで価格を含めない）。

    `interval` は報告の対象の区間（執行に使う系列は run 区間、戦略が読む系列は履歴の分を含む区間）。
    `min_coverage` は部分観測を含む作った足の被覆率の最小値（`記録あり/存在すべき` の分数の文字列。
    作った足が無ければ `None`）。`shortfall` は取得不足の区間と理由。
    """

    series: SeriesId
    interval: Interval
    unrecorded_minutes: int
    unrecorded_runs: int
    longest_unrecorded_minutes: int
    longest_unrecorded: Interval | None
    partial_bars: int
    no_record_bars: int
    min_coverage: str | None
    shortfall: tuple[tuple[Interval, str], ...] = ()


@dataclass(frozen=True, slots=True)
class CoverageCapability:
    """MT5 経路の能力検査の報告に足す項目（D06 §18.9 の 3・4）。

    `approved_list_sha256` は承認済みの表の一覧の SHA-256 で、**記録だけ**（`ConfigDigest`・
    `RunId` の
    対象にしない）。`mark_days` は**実行通貨・run 区間の UTC 暦日数**を区分の印（確認済み／
    仮定付き（同じ）／仮定付き（違う））ごとに数えたもの。執行する通貨の表の行で数え、戦略が読む
    全入力の確実性を表す数とは扱わない（D12-126。人間の決定の原文は D12 §0.1.30）。
    """

    time_rule_table: TimeRuleTableRef
    approved_list_sha256: str
    table_approved: bool
    series: tuple[SeriesCoverageReport, ...]
    mark_days: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class ConversionLegCapability:
    """換算の経路の 1 脚の能力検査（D06 v1.20 案 §19.8 の 1・2。件数・時刻だけで価格を含めない）。

    `series` は脚の 1 分足の系列、`snapshot_ref` はそれを読む snapshot、`present` はその系列が
    snapshot にあるか、`shortfall` は run 区間と重なる取得不足の区間と理由。
    """

    series: SeriesId
    snapshot_ref: SnapshotRef
    inverted: bool
    present: bool
    shortfall: tuple[tuple[Interval, str], ...] = ()


@dataclass(frozen=True, slots=True)
class ConversionCapability:
    """換算の能力検査の結果（D06 v1.20 案 §19.8。仮置き C1-11）。

    決済通貨が口座通貨と違う run だけが持つ（同じ run では `None` で、run manifest に書かない）。
    `route_found` は経路を組めたか（D06 §19.3。組めなければ `legs` は空）。
    """

    settlement: CurrencyCode
    account: CurrencyCode
    route_found: bool
    legs: tuple[ConversionLegCapability, ...] = ()


@dataclass(frozen=True, slots=True)
class ResumptionCounts:
    """run manifest の「再開」群（D06 §18.10）。"""

    resumptions: int = 0
    stop_gap_fills: int = 0
    take_profit_gap_fills: int = 0
    deferred_fills: int = 0
    expired_in_unrecorded: int = 0
    history_resets: int = 0


#: 出来高不明の足による不合格の理由の書き出し（D06 §10.5 の手順2b）。保存した報告から、レポートが
#: この理由を見分けるのにも使う。**この文を変えない**: 変えると、前に保存した記録を見分けられず、
#: レポートの出所の内訳の表が出なくなる（D06 §10.5 の手順2b の 2027-01-01 の注記の 9）。
UNKNOWN_VOLUME_REASON: Final = "the strategy reads a volume that is not known"


@dataclass(frozen=True, slots=True)
class DataCapabilityReport:
    """実行前のデータ能力検査の結果（D06 §10.5）。

    run manifest と `BacktestResult` の項目でもある（D06 §9.3・§9.4）。`trace` は `engine` を
    import できないため（D01 §3.3 の層順序）、ここに置いてエンジンが参照する。

    階層の検査（D06 §7.4）は、全件の件数とハッシュ値（`hierarchy_summary`）と、不合格の記録の全部
    （`hierarchy_failures`）を持つ。合格の記録は 1 件ずつ持たない（D65 第4.6節）。
    """

    compiled_match: bool
    integrity: IntegrityReport
    hierarchy_summary: HierarchySummary = field(default_factory=HierarchySummary)
    hierarchy_failures: tuple[HierarchyCheckResult, ...] = ()
    runnable: bool = True
    reason: Reason | None = None
    diagnostics: tuple[str, ...] = ()
    coverage: CoverageCapability | None = None
    conversion: ConversionCapability | None = None
    sources: tuple[SourceFile, ...] = ()
    """不合格の理由を1件ずつ書いた文（D06 §10.5 の手順6「不合格の個別結果を落とさない」）。

    `coverage` は MT5 経路の被覆の報告（D06 §18.9 の 3・4）。HistData の経路では `None`。
    `conversion` は換算の能力検査（D06 v1.20 案 §19.8）。決済通貨が口座通貨と同じ run では `None`。
    `sources` は snapshot の manifest の `sources` の写し（D06 §3 の v1.15）。各要素の
    `provenance_counts` が、出来高不明の足による拒否の根拠になる。この項目を書く前の報告を読むと空。

    銘柄仕様の食い違い・許容不利約定幅の不足・下位足を走査する手段の不在といった不合格は、
    完全性検査にも階層の検査にも現れない。理由コードだけを残すと、判断履歴からは
    `DATA_ERROR` としか読めず、**なぜ実行しなかったのかを説明できない**。
    """

    @property
    def refused_for_unknown_volume(self) -> bool:
        """出来高不明の足のせいで実行不可になったか（D06 §10.5 の手順2b）。"""
        return any(text.startswith(UNKNOWN_VOLUME_REASON) for text in self.diagnostics)

    def __post_init__(self) -> None:
        if not isinstance(self.sources, tuple) or not all(
            isinstance(item, SourceFile) for item in self.sources
        ):
            raise KernelValueError("DataCapabilityReport.sources must be a tuple of SourceFile")
        if not isinstance(self.compiled_match, bool):
            raise KernelValueError("DataCapabilityReport.compiled_match must be a bool")
        if not isinstance(self.diagnostics, tuple) or not all(
            isinstance(item, str) and item for item in self.diagnostics
        ):
            raise KernelValueError(
                "DataCapabilityReport.diagnostics must be a tuple of non-empty strings"
            )
        if not isinstance(self.integrity, IntegrityReport):
            raise KernelValueError("DataCapabilityReport.integrity must be an IntegrityReport")
        if not isinstance(self.hierarchy_summary, HierarchySummary):
            raise KernelValueError(
                "DataCapabilityReport.hierarchy_summary must be a HierarchySummary"
            )
        if not isinstance(self.hierarchy_failures, tuple) or any(
            check.passed for check in self.hierarchy_failures
        ):
            raise KernelValueError(
                "DataCapabilityReport.hierarchy_failures must be a tuple of failed checks"
            )
        if len(self.hierarchy_failures) != self.hierarchy_summary.failed:
            raise KernelValueError(
                f"the hierarchy summary counts {self.hierarchy_summary.failed} failed checks but"
                f" {len(self.hierarchy_failures)} are kept; every failure must be kept (D65 §4.5)"
            )
        if not isinstance(self.runnable, bool):
            raise KernelValueError("DataCapabilityReport.runnable must be a bool")
        if self.runnable and self.reason is not None:
            raise KernelValueError(
                "a runnable capability report carries no rejection reason (D06 §10.5)"
            )
        if not self.runnable and self.reason is None:
            raise KernelValueError(
                "a capability report that blocks the run must say why (D06 §10.5)"
            )
        if not self.runnable and not self.diagnostics and not self.hierarchy_failures:
            raise KernelValueError(
                "a capability report that blocks the run must keep the individual findings;"
                " a bare reason code cannot explain why the run was refused (D06 §10.5 の手順6)"
            )
        if self.runnable and self.diagnostics:
            raise KernelValueError("a runnable capability report has nothing to diagnose")


def config_mapping(config: RunConfig, *, omit: frozenset[str] = frozenset()) -> dict[str, object]:
    """`RunConfig` を正規化エンコードの mapping にする（D02 §9.3。dataclass と同じキー）。

    封印の snapshot と partition の並び（`sealed_reads`）は**空のときキーを除く**（D06 v1.18 案
    §9.3 の 1・4、仮置き R4b-5）。除いた mapping は項目を足す前の `RunConfig` の mapping と同じ
    なので、既存の run の `ConfigDigest`・`RunId`・run manifest は変わらない。`omit` は旧い形の
    照合で除く項目（`run_end`）。

    換算の snapshot（`conversion_snapshot_ref`）も**`None` のときキーを除く**（D06 v1.20 案 §19.2、
    仮置き C1-1）。封印の並びと同じ作り方で、換算の snapshot を持たない既存の run の識別子と
    run manifest は変わらない。

    スワップの値の版の参照（`swap_table_ref`）も**`None` のときキーを除く**（D29 §3.6・§7.4、
    仮置き 10【決定】）。スワップを計上しない既存の run の識別子と run manifest は変わらない。

    幅の表の版の参照（`spread_table_ref`）も**`None` のときキーを除く**（D50 第6.1節。実装 PR 3。
    スワップと同じ作り方）。固定の幅の既存の run の識別子と run manifest は変わらない。
    """
    if not isinstance(config, RunConfig):
        raise KernelValueError("config_mapping requires a RunConfig")
    return {
        item.name: getattr(config, item.name)
        for item in fields(config)
        if item.name not in omit
        and not (item.name == "sealed_reads" and not config.sealed_reads)
        and not (item.name == "conversion_snapshot_ref" and config.conversion_snapshot_ref is None)
        and not (item.name == "swap_table_ref" and config.swap_table_ref is None)
        and not (item.name == "spread_table_ref" and config.spread_table_ref is None)
    }


def config_digest_of(
    config: RunConfig,
    *,
    symbol_spec_ref: SymbolSpecRef,
    calendar_ref: str,
    timeframe_def_refs: Sequence[TimeframeRef] = (),
) -> ConfigDigest:
    """入力とポリシーの群から `ConfigDigest` を作る（D06 §9.3）。

    対象は「識別」を除く**入力とポリシーの群すべて**である。`RunConfig` は入力
    （snapshot・戦略・区間・執行系列・seed・口座）とポリシーの参照を持つが、銘柄仕様・
    カレンダー・時間足定義の版参照は manifest 側にあるため、ここで一緒にダイジェストへ入れる。

    入れないと、**価格刻みや数量刻みを変えた実行、週の開閉を変えた実行が同じ `ConfigDigest`
    になる**。丸めも週末持ち越しの判定も変わるのに同じ `RunId` になり、別の結果が同じ
    `runs/<run_id>/` を指してしまう。
    """
    if not isinstance(config, RunConfig):
        raise KernelValueError("config_digest_of requires a RunConfig")
    if not isinstance(symbol_spec_ref, SymbolSpecRef):
        raise KernelValueError("config_digest_of requires a SymbolSpecRef")
    if not isinstance(calendar_ref, str) or not calendar_ref:
        raise KernelValueError("config_digest_of requires a non-empty calendar reference")
    payload = {
        "config": config_mapping(config),
        "symbol_spec_ref": symbol_spec_ref,
        "calendar_ref": calendar_ref,
        "timeframe_def_refs": tuple(timeframe_def_refs),
    }
    return ConfigDigest(digest=digest(payload))


def legacy_config_digest_of(
    config: RunConfig,
    *,
    symbol_spec_ref: SymbolSpecRef,
    calendar_ref: str,
    timeframe_def_refs: Sequence[TimeframeRef] = (),
) -> ConfigDigest:
    """終わり方の項目（`run_end`）が入る前の形の `ConfigDigest`（旧い run manifest の照合用）。

    2026-10-21 改訂（R-9。D13-23 (a)）の前に書いた run manifest は、`RunConfig` に `run_end` が
    無い形でダイジェストを取っている。正規化エンコードは dataclass をフィールド名の mapping に
    するので（D02 §9.3）、`run_end` を除いた mapping のダイジェストが旧い形の値と一致する。旧い
    manifest は `MARK_TO_MARKET` と読む（実装 PR の仮置き 62）ので、それ以外の値は拒否する。
    新しい run の識別には使わない（既定値も常に入れる。D13-23 (a)）。
    """
    if not isinstance(config, RunConfig):
        raise KernelValueError("legacy_config_digest_of requires a RunConfig")
    if config.run_end is not RunEndMode.MARK_TO_MARKET:
        raise KernelValueError("a run manifest without run_end is read as MARK_TO_MARKET")
    if not isinstance(symbol_spec_ref, SymbolSpecRef):
        raise KernelValueError("legacy_config_digest_of requires a SymbolSpecRef")
    if not isinstance(calendar_ref, str) or not calendar_ref:
        raise KernelValueError("legacy_config_digest_of requires a non-empty calendar reference")
    legacy = config_mapping(config, omit=frozenset({"run_end"}))
    payload = {
        "config": legacy,
        "symbol_spec_ref": symbol_spec_ref,
        "calendar_ref": calendar_ref,
        "timeframe_def_refs": tuple(timeframe_def_refs),
    }
    return ConfigDigest(digest=digest(payload))


@dataclass(frozen=True, slots=True)
class RunManifest:
    """1回の run の固定 manifest（D06 §9.3）。"""

    run_id: RunId
    config: RunConfig
    config_digest: ConfigDigest
    code_digest: CodeDigest
    lock_digest: LockDigest
    env_digest: EnvDigest
    phases: PhaseSet
    id_allocator_snapshot: Mapping[str, int]
    capability_report: DataCapabilityReport
    resolution_hierarchy: ResolutionHierarchy
    unresolved_intrabar_count: int
    unresolved_intrabar_ratio: Decimal
    swap_modeled: bool
    status: str
    symbol_spec_ref: SymbolSpecRef
    calendar_ref: str
    timeframe_def_refs: tuple[TimeframeRef, ...] = ()
    git_commit: str = ""
    git_dirty: bool = False
    reason: Reason | None = None
    warnings: tuple[str, ...] = field(default=())
    #: 時刻の規則の表の参照（D06 §18.10 の入力群。snapshot の識別子から決まるので `ConfigDigest` を
    #: 変えない）。HistData の経路では `None`。
    time_rule_table_ref: TimeRuleTableRef | None = None
    #: 「再開」群の件数（D06 §18.10）。HistData の経路の run でも 0 の件数を持つ。
    resumption_counts: ResumptionCounts = field(default_factory=ResumptionCounts)

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, RunId):
            raise KernelValueError("RunManifest.run_id must be a RunId")
        for name, expected in (
            ("code_digest", CodeDigest),
            ("lock_digest", LockDigest),
            ("env_digest", EnvDigest),
        ):
            if not isinstance(getattr(self, name), expected):
                raise KernelValueError(f"RunManifest.{name} must be a {expected.__name__}")
        if not isinstance(self.config, RunConfig):
            raise KernelValueError("RunManifest.config must be a RunConfig")
        if not isinstance(self.config_digest, ConfigDigest):
            raise KernelValueError("RunManifest.config_digest must be a ConfigDigest")
        # `RunId = digest(ConfigDigest, CodeDigest, LockDigest, EnvDigest)`（ADR-0006）。
        # 4つのダイジェストが手元にあるので、識別子が本当にその4つから来ていることを
        # ここで確かめる。食い違うと、成果物がどのコード・どの依存・どの環境で作られたかを
        # 後から検証できない。
        expected_run_id = run_id_of(
            self.config_digest, self.code_digest, self.lock_digest, self.env_digest
        )
        if expected_run_id != self.run_id:
            raise KernelValueError(
                "RunManifest.run_id must be digest(ConfigDigest, CodeDigest, LockDigest,"
                f" EnvDigest) = {expected_run_id}, got {self.run_id} (ADR-0006)"
            )
        if not isinstance(self.phases, PhaseSet):
            raise KernelValueError("RunManifest.phases must be a PhaseSet")
        if not isinstance(self.id_allocator_snapshot, Mapping):
            raise KernelValueError("RunManifest.id_allocator_snapshot must be a Mapping")
        if not isinstance(self.capability_report, DataCapabilityReport):
            raise KernelValueError("RunManifest.capability_report must be a DataCapabilityReport")
        if isinstance(self.unresolved_intrabar_count, bool) or not isinstance(
            self.unresolved_intrabar_count, int
        ):
            raise KernelValueError("RunManifest.unresolved_intrabar_count must be an int")
        # スワップを計上する run だけが値の版の参照を持つ（D29 §5.4 の検査。ADR-0029 の
        # 「常に False」を ADR-0047 で改めた）。
        if not isinstance(self.swap_modeled, bool):
            raise KernelValueError("RunManifest.swap_modeled must be a bool")
        if self.swap_modeled != (self.config.swap_table_ref is not None):
            raise KernelValueError(
                "RunManifest.swap_modeled must be True exactly when the run config refers to a"
                " swap table version (D29 §5.4)"
            )
