"""snapshot を読むための共通の関門と読み取り面（D03 §3.7.1・§6.1）。

as-of ビュー（D03 §6）と公開フィード（D03 §7）は、どちらも「承認済みの snapshot の、
許可された partition だけ」を読む。その検査をここ1箇所にまとめ、読み取り経路ごとに
条件が食い違わないようにする。

関門は3つで、順に厳しくなる。

1. **承認済みか**（D03 §3.7.1 の3）。承認の記録が入るまで、暫定 snapshot も最終ディレクトリ
   にある snapshot も読めない（`SnapshotNotApproved`）。
2. **隔離区分を含まないか**（D03 §6.1）。未分類の隔離期間（`QUARANTINED_UNASSIGNED`）は
   再分類まで**いかなる経路でも**許可集合に入らない（`HoldoutAccessViolation`）。旧データの
   snapshot の封印期間（`LEGACY_HOLDOUT`）も入らない（2024 年以降の部分はどの経路でも読まない。
   ADR-0038 第8項の 1、D09 §9.10.13 の 2。R4）。OANDA MT5 の経路の 2 つの封印の区分（ADR-0038）
   は、関所の最終評価の許可の並び（`FinalReadGrant`。D09 §9.10.3 の 4、要決定 R2-3 (a)）が
   覆う partition だけが許可集合に入り、その partition は並びが指す snapshot の manifest で
   照合する（D03 §6.1 v1.27 の「最終検証のコマンドの場合だけ」。R4）。
3. **manifest に記録された partition か**。記録にない partition を許可しても、そこに何が
   入っているかを snapshot から確かめられない。

`_PartitionedBars`（`PartitionedBars`）は、許可された partition の足だけを保持する読み取り
面である。許可されていない系列・区間への要求は、黙って空を返すのではなく構造エラーで止める。
封印期間の読み取りが静かな欠損に化けると、「データが無い」のか「読んではいけない」のかが
区別できなくなるためである（D03 §6.1）。
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import FrozenInstanceError, dataclass
from datetime import datetime
from itertools import chain, pairwise
from pathlib import PurePosixPath
from types import MappingProxyType

from odyssey_fx.common.ids import SnapshotId
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.application.classification import require_recorded_classification
from odyssey_fx.marketdata.application.partition_digest import partition_digest_hex
from odyssey_fx.marketdata.application.report_digest import integrity_report_digest_hex
from odyssey_fx.marketdata.domain.access import (
    LEGACY_FROZEN_CLASSES,
    OANDA_SEALED_CLASSES,
    AccessClass,
    is_frozen_legacy_partition,
)
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.errors import (
    HoldoutAccessViolation,
    MarketDataValueError,
    PartitionContentMismatch,
    SnapshotNotApproved,
)
from odyssey_fx.marketdata.domain.final_grant import FinalReadGrant
from odyssey_fx.marketdata.domain.integrity import IntegrityReport
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.snapshot import PartitionId, SnapshotManifest

__all__ = [
    "PENDING_DIRECTORY",
    "FinalSources",
    "PartitionedBars",
    "ReadableSnapshot",
    "VerifiedPartitionBars",
    "freeze_partition_bars",
    "in_start_order",
    "readable_surface",
    "require_allowed_partitions",
    "require_matching_partition_content",
    "require_not_frozen_legacy",
    "require_readable_snapshot",
    "require_recorded_content",
    "require_report_digest",
]

#: 暫定 snapshot を置くディレクトリ名（D03 §3.7.1 の 1）。この配下の snapshot は承認の
#: 対象にならず、常に読めない。
PENDING_DIRECTORY = "_pending"


def require_report_digest(
    report: IntegrityReport, recorded_hex: str, label: str, *, error: type[Exception]
) -> None:
    """報告から再計算したダイジェストが manifest の記録と一致することを確かめる。"""
    recomputed = integrity_report_digest_hex(report)
    if recomputed != recorded_hex:
        raise error(
            f"the supplied {label} hashes to {recomputed} but the manifest records"
            f" {recorded_hex}; it is not this snapshot's report (D03 §3.7.1)"
        )


def require_recorded_content(
    manifest: SnapshotManifest,
    report: IntegrityReport,
    partition_bars: Mapping[PartitionId, Sequence[Bar]],
    *,
    provisional_report: IntegrityReport | None = None,
) -> None:
    """保存された報告と実体が manifest の記録どおりであることを確かめる（D03 §3.7.1・§4）。

    **分類（確定）の前と承認の前**に行う。確定段階の再実行は暫定 snapshot の実体を再利用する
    ので、再利用の前に内容を照合し、不一致なら何も書かずに失敗する（D03 §4「再実行の入力」）。
    照合しないと、書き換えられた足がそのまま正当な partition として記録され、しかも
    `sources` は元の原ファイルの sha256 を保持したままなので、出所の記録と実データが一致
    しない snapshot ができてしまう。承認の前に行うのは、食い違ったまま承認すると「承認済み
    なのに読めない snapshot」ができるためである。

    1. 検査報告のダイジェストが `integrity_report_ref` と一致する。
    2. 暫定報告（`provisional_report`、渡した場合）のダイジェストが `provisional_report_ref`
       と一致する。
    3. manifest に記録されたすべての partition の実体が、系列・足数・区間・内容ダイジェスト
       の4点で記録どおりである。記録にない partition の足が渡されていても拒否する。
    """
    require_report_digest(
        report, manifest.integrity_report_ref.hex, "integrity report", error=MarketDataValueError
    )
    if provisional_report is not None:
        assert manifest.provisional_report_ref is not None  # noqa: S101 - 構築時に埋まる
        require_report_digest(
            provisional_report,
            manifest.provisional_report_ref.hex,
            "provisional integrity report",
            error=MarketDataValueError,
        )
    recorded = {record.partition_id for record in manifest.partitions}
    unrecorded = sorted(
        str(partition_id) for partition_id in partition_bars if partition_id not in recorded
    )
    if unrecorded:
        raise PartitionContentMismatch(
            f"partitions {unrecorded} are not recorded in the manifest (D03 §3.7.1)"
        )
    for record in manifest.partitions:
        require_matching_partition_content(
            manifest, record.partition_id, partition_bars.get(record.partition_id, ())
        )


@dataclass(frozen=True, slots=True)
class ReadableSnapshot:
    """読み取りが許された snapshot（D03 §3.7.1 の3）。

    D03 §3.7.1 は「承認前は読めない」だけでなく、**暫定段階（`_pending/`）の snapshot は
    承認の対象にならず常に読めない**、確定した snapshot は**最終 `snapshot_id` ディレクトリ
    にある**と定める。承認の有無だけを見ていると、暫定 manifest に承認を付けたものや、
    別の識別子のディレクトリに置いた manifest を読めてしまう。

    構築時に次を確かめる。

    1. `directory_name` が暫定ディレクトリ（`_pending`）配下でない。
    2. `directory_name` が manifest から再計算した `snapshot_id` と一致する（＝確定段階を
       経ており、内容とディレクトリ名が食い違っていない）。
    3. 承認が記入されている。
    4. 最終報告と暫定報告が manifest の記録どおりである（再計算したダイジェストが
       `integrity_report_ref` / `provisional_report_ref` と一致する）。両者が同じ snapshot
       では暫定報告を省略できる（D03 §3.7 v1.7）。
    5. どちらの報告にも**重大な違反（ERROR）が無い**（D03 §4 の 4）。
    6. 記入された分類が**両報告の和集合の分類対象の警告**に過不足なく対応し（未分類・
       競合・対応なしが無い）、解決済みの分類がその突き合わせと一致する（D03 §4 の 9
       v1.7、`classification.require_recorded_classification`）。

    4点目以降を manifest だけでは確かめられないので、報告（`report`）も併せて受け取る。
    検査は**この型の中で完結させる**。呼び出し側（`ParquetSnapshotStore.open_readable`）に
    だけ検査を置くと、型を直接組み立てる経路——別の読み取り実装やテスト用の組み立て——が
    素通りしてしまう。5点目が要るのは、重大な違反を含む報告をダイジェストごと保存すれば、
    構造的に無効なデータの snapshot が読めてしまうためである。

    読み取り経路（as-of ビュー・執行系列ビュー・公開フィード）は `SnapshotManifest` では
    なくこの型を受け取るので、検査を通っていない manifest は構造的に渡せない。
    """

    manifest: SnapshotManifest
    directory_name: str
    report: IntegrityReport
    provisional_report: IntegrityReport | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.manifest, SnapshotManifest):
            raise MarketDataValueError("ReadableSnapshot.manifest must be a SnapshotManifest")
        if not isinstance(self.directory_name, str) or not self.directory_name:
            raise MarketDataValueError("ReadableSnapshot.directory_name must be a non-empty str")
        if not isinstance(self.report, IntegrityReport):
            raise MarketDataValueError("ReadableSnapshot.report must be an IntegrityReport")
        if self.provisional_report is not None and not isinstance(
            self.provisional_report, IntegrityReport
        ):
            raise MarketDataValueError(
                "ReadableSnapshot.provisional_report must be an IntegrityReport or None"
            )

        parts = PurePosixPath(self.directory_name).parts
        if PENDING_DIRECTORY in parts:
            raise SnapshotNotApproved(
                f"{self.directory_name!r} is a provisional snapshot;"
                " provisional snapshots are never approved and never readable"
                " (D03 §3.7.1 の 1・3)"
            )

        expected = str(self.manifest.snapshot_id())
        if parts[-1] != expected:
            raise MarketDataValueError(
                f"snapshot directory {self.directory_name!r} does not match the manifest's"
                f" snapshot id {expected}; a readable snapshot lives in the directory named"
                " by its final id (D03 §3.7.1 の 2)"
            )
        _require_approved(self.manifest)

        # 報告が manifest の記録どおりであることを、この型の中で確かめる（D03 §3.7.1）。
        # 呼び出し側にだけ検査を置くと、型を直接組み立てる経路が素通りする。
        require_report_digest(
            self.report,
            self.manifest.integrity_report_ref.hex,
            "integrity report",
            error=MarketDataValueError,
        )
        provisional = self._provisional_report()

        # 重大な違反を含む報告の snapshot は読めない（D03 §4 の 4）。受入れが中断している
        # はずだが、報告ごと保存された snapshot を読む経路を残さない。
        errors = self.report.errors
        if provisional is not self.report:
            errors = (*errors, *provisional.errors)
        if errors:
            counts: dict[str, int] = {}
            for result in errors:
                counts[result.kind.value] = counts.get(result.kind.value, 0) + 1
            summary = ", ".join(f"{kind}={count}" for kind, count in sorted(counts.items()))
            raise SnapshotNotApproved(
                f"this snapshot's integrity report carries {len(errors)} error(s)"
                f" ({summary}); acceptance should have failed and it must not be read"
                " (D03 §4 の 4)"
            )

        # 確定段階を経ていれば、暫定報告と最終報告の和集合の分類対象の警告はすべて、
        # ちょうど1件の分類に含まれ、対応する警告の無い分類も無く、解決済みの分類がその
        # 突き合わせと一致する（D03 §4 の 9 v1.7）。経ていない manifest はここで止まる。
        # 暫定報告を保存するので、カレンダーの新版で説明が付いて最終報告から消えた警告に
        # 対する分類も、暫定報告の側で対応が取れる。
        require_recorded_classification(
            self.manifest, self.report, provisional, error=SnapshotNotApproved
        )

    def _provisional_report(self) -> IntegrityReport:
        """暫定段階の検査報告（人間が分類の根拠にした報告）を返す（D03 §3.7 v1.7）。

        確定段階で 5〜7 を再実行しなかった snapshot は、暫定報告と最終報告が同じ
        （`provisional_report_ref == integrity_report_ref`）なので、省略時は最終報告を使う。
        異なる snapshot は暫定報告を渡さなければ読めない。
        """
        recorded = self.manifest.provisional_report_ref
        assert recorded is not None  # noqa: S101 - SnapshotManifest の構築時に埋まる
        if self.provisional_report is None:
            if recorded != self.manifest.integrity_report_ref:
                raise MarketDataValueError(
                    "this snapshot was re-run during classification and records a separate"
                    " provisional integrity report; supply it (integrity_report_provisional.json)"
                    " to open the snapshot (D03 §3.7・§4 の 9)"
                )
            return self.report
        require_report_digest(
            self.provisional_report,
            recorded.hex,
            "provisional integrity report",
            error=MarketDataValueError,
        )
        return self.provisional_report

    @property
    def snapshot_id(self) -> SnapshotId:
        """この snapshot の最終識別子。"""
        return self.manifest.snapshot_id()


def _require_approved(manifest: SnapshotManifest) -> None:
    """承認済みの snapshot だけを読めるようにする（D03 §3.7.1 の3）。"""
    if not manifest.is_approved:
        raise SnapshotNotApproved(
            "this snapshot has not been approved; as-of views, the publication feed and the"
            " snapshot catalog cannot read it until the approval is recorded (D03 §3.7.1)"
        )


def _reject_sealed_since_2024(
    allowed_partitions: frozenset[PartitionId], grant: FinalReadGrant | None
) -> None:
    """OANDA MT5 の経路の封印の区分の partition を許可集合から締め出す（D03 §6.1 v1.27）。

    この区分を読む経路は、受入れ（品質確認の許可の下）と関所を通る最終検証のコマンドだけで、
    研究・開発用途の opt-in も当てない（ADR-0037 第1項の 3 の 3、ADR-0038 第8項の 1）。as-of
    ビュー・執行系列ビューの許可集合に入るのは、最終評価の許可の並び（`grant`）が覆う partition
    だけ（D09 §9.10.3 の 4）。品質確認の許可（読み取りの許可の値）は許可集合へは入れない
    （ADR-0036 第5項の 1）。
    """
    granted = frozenset() if grant is None else grant.partitions
    sealed = sorted(
        str(partition_id)
        for partition_id in allowed_partitions
        if partition_id.access_class in OANDA_SEALED_CLASSES and partition_id not in granted
    )
    if sealed:
        raise HoldoutAccessViolation(
            f"sealed partitions from 2024 may not be granted to a view: {sealed}; only the"
            " final verification command through the holdout gate reads them, under the"
            " final-evaluation permit that lists them (D03 §6.1, ADR-0037 第1項の 3 の 3,"
            " D09 §9.10.3 の 4)"
        )


def _reject_legacy_holdout(allowed_partitions: frozenset[PartitionId]) -> None:
    """旧データの snapshot の封印期間（`LEGACY_HOLDOUT`）を許可集合から締め出す（R4）。

    旧データの snapshot の `LEGACY_HOLDOUT`（2024〜2025 年）は `CONSUMED` のまま使わず
    （ADR-0038 第6項の 1）、2024 年以降の部分はどの経路でも読まない（第8項の 1。D09 §9.10.13
    の 2）。最終検証も使わない（D09 §9.3 の 1）ので、どの経路もこの区分を許可集合に入れない。
    """
    legacy = sorted(
        str(partition_id)
        for partition_id in allowed_partitions
        if partition_id.access_class is AccessClass.LEGACY_HOLDOUT
    )
    if legacy:
        raise HoldoutAccessViolation(
            f"legacy holdout partitions may never be granted to a view: {legacy}; the legacy"
            " data from 2024 is frozen and read by no path (ADR-0038 第6項の 1・第8項の 1,"
            " D09 §9.10.13 の 2)"
        )


def require_not_frozen_legacy(manifest: SnapshotManifest, partition_id: PartitionId) -> None:
    """旧データの snapshot の 2024 年以降の partition なら読まない（D09 §9.10.13 の 2。R4）。

    `SnapshotStore.read_partition` がファイルを開く前に呼ぶ（分類・承認の検算の読み取りも含む。
    仮置き R2-15）。manifest に記録が無い partition も読まない（期間を確かめられない）。
    """
    if partition_id.access_class not in LEGACY_FROZEN_CLASSES:
        return
    record = manifest.partition_record(partition_id)
    if record is None:
        raise HoldoutAccessViolation(
            f"{partition_id} is not recorded in the manifest; its period cannot be confirmed"
            " and it is not read (ADR-0038 第8項の 1)"
        )
    if is_frozen_legacy_partition(partition_id.access_class, record.interval):
        raise HoldoutAccessViolation(
            f"{partition_id} holds legacy data from 2024 ({record.interval}); the legacy data"
            " from 2024 is frozen and read by no path, not even for re-checking a"
            " classification or an approval (ADR-0038 第8項の 1, D09 §9.10.13 の 2, 仮置き R2-15)"
        )


@dataclass(frozen=True, slots=True)
class FinalSources:
    """最終評価の許可の並びと、並びが指す snapshot（D09 §9.10.3 の 4、要決定 R2-3 (a)）。

    as-of ビュー・執行系列ビューは、研究履歴の partition を記録票の snapshot（`snapshot`）から、
    並びの partition をここの snapshot から読む。構築時に、並びのすべての snapshot がそろい、
    識別子が manifest と一致し、並びの partition がその manifest に記録されていることを確かめる。
    """

    grant: FinalReadGrant
    snapshots: Mapping[str, ReadableSnapshot]

    def __post_init__(self) -> None:
        if not isinstance(self.grant, FinalReadGrant):
            raise MarketDataValueError("FinalSources.grant must be a FinalReadGrant")
        frozen = dict(self.snapshots)
        for name, snapshot in frozen.items():
            if not isinstance(snapshot, ReadableSnapshot):
                raise MarketDataValueError("FinalSources.snapshots must hold ReadableSnapshot")
            if str(snapshot.snapshot_id) != name:
                raise MarketDataValueError(
                    f"FinalSources: the snapshot {snapshot.snapshot_id} is keyed as {name}"
                )
        missing = sorted(self.grant.snapshot_ids - set(frozen))
        if missing:
            raise MarketDataValueError(f"FinalSources lacks the granted snapshots {missing}")
        for item in self.grant.reads:
            if frozen[item.snapshot_id].manifest.partition_record(item.partition_id) is None:
                raise MarketDataValueError(
                    f"the granted partition {item.partition_id} is not recorded in the snapshot"
                    f" {item.snapshot_id}"
                )
        object.__setattr__(self, "snapshots", MappingProxyType(frozen))

    def manifest_of(self, partition_id: PartitionId) -> SnapshotManifest | None:
        """並びの partition を記録した manifest（並びに無ければ `None`）。"""
        source = self.snapshot_of(partition_id)
        return None if source is None else source.manifest

    def snapshot_of(self, partition_id: PartitionId) -> ReadableSnapshot | None:
        """並びの partition を読む snapshot（並びに無ければ `None`）。"""
        source = self.grant.source_of(partition_id)
        return None if source is None else self.snapshots[source]


def _reject_quarantined(allowed_partitions: frozenset[PartitionId]) -> None:
    """未分類の隔離期間の partition を許可集合から締め出す（D03 §6.1）。

    未分類の隔離期間（`QUARANTINED_UNASSIGNED`）は、未観測の確認と別の決定記録（ADR）に
    よる再分類が行われるまで**いかなる経路でも**読めない。封印期間の解除手続き
    （holdout gate）も許可を発行しない。呼び出し側が誤って渡した場合に黙って無視すると、
    「渡したのに読めない」のか「そもそも渡してはいけない」のかが区別できなくなるため、
    構築時に構造エラーで拒否する。
    """
    quarantined = sorted(
        str(partition_id)
        for partition_id in allowed_partitions
        if partition_id.access_class is AccessClass.QUARANTINED_UNASSIGNED
    )
    if quarantined:
        raise HoldoutAccessViolation(
            f"quarantined partitions may never be granted to a view: {quarantined};"
            " they stay unreadable until an ADR reclassifies them (D03 §6.1, ADR-0014)"
        )


def require_matching_partition_content(
    manifest: SnapshotManifest,
    partition_id: PartitionId,
    bars: Sequence[Bar],
) -> None:
    """渡された足が manifest の記録どおりであることを確かめる（D03 §3.7.1）。

    partition の**鍵**が合っているだけでは、その足が本当にその snapshot のものかは分から
    ない。暫定 snapshot や別 snapshot の足を同じ鍵で渡せば、承認済み manifest の内容として
    読めてしまう。manifest は partition ごとに足数・区間・内容ダイジェストを記録している
    ので、4点すべてを照合する。

    読み取りの関門（`require_readable_snapshot`）と**承認の関門**（`app.cli` の
    `data approve`）が共有する。承認のときにも同じ照合をするのは、実体が manifest と
    食い違ったまま承認すると「承認済みなのに読めない snapshot」ができてしまうためである。

    1. 各足の系列が partition の系列と一致する。
    2. 足数が記録と一致する。
    3. 区間（最初の足の開始と最後の足の終了）が記録と一致する。
    4. 内容ダイジェストが記録と一致する。
    """
    record = manifest.partition_record(partition_id)
    if record is None:  # pragma: no cover - 呼び出し前に検査済み
        raise MarketDataValueError(
            f"partition {partition_id} is not recorded in the snapshot manifest"
        )

    for bar in bars:
        if bar.series != partition_id.series:
            raise PartitionContentMismatch(
                f"partition {partition_id} was given a bar of {bar.series};"
                " the supplied bars do not belong to this partition (D03 §3.7.1)"
            )
    if len(bars) != record.bar_count:
        raise PartitionContentMismatch(
            f"partition {partition_id} holds {len(bars)} bar(s) but the manifest records"
            f" {record.bar_count}; the supplied bars are not this snapshot's content"
            " (D03 §3.7.1)"
        )
    if not bars:
        return

    ordered = sorted(bars, key=lambda bar: bar.bar_start.value)
    covered = Interval(start=ordered[0].bar_start, end=ordered[-1].bar_end)
    if covered != record.interval:
        raise PartitionContentMismatch(
            f"partition {partition_id} covers {covered} but the manifest records"
            f" {record.interval} (D03 §3.7.1)"
        )
    digest_hex = partition_digest_hex(ordered)
    if digest_hex != record.digest.hex:
        raise PartitionContentMismatch(
            f"partition {partition_id} does not match the digest recorded in the manifest;"
            " the supplied bars are not this snapshot's content (D03 §3.7.1)"
        )


def require_readable_snapshot(
    snapshot: ReadableSnapshot,
    allowed_partitions: frozenset[PartitionId],
    *,
    label: str,
    partition_bars: Mapping[PartitionId, Sequence[Bar]],
    final_sources: FinalSources | None = None,
) -> Mapping[PartitionId, tuple[Bar, ...]]:
    """許可 partition と足が読み取りの条件を満たすことを確かめ、足の写しを返す。

    `final_sources` は最終検証の run だけが渡す（関所の最終評価の許可の並びと、並びが指す
    snapshot。D09 §9.10.3 の 4）。並びの partition は並びが指す snapshot の manifest で照合する。

    `snapshot` は既に承認・ディレクトリ名・識別子の検査を通った型なので、ここでは許可
    partition と足の内容だけを見る。

    返すのは**後から変更できない写し**である。呼び出し元の可変な列をそのまま保持すると、
    構築時の照合をすり抜けた後で中身を差し替えられる（D03 §6.1）。呼び出し側はこの返り値
    だけを読むこと。

    `label` は失敗時のメッセージに載せる呼び出し側の名前（`AsOfView` など）。
    """
    if not isinstance(snapshot, ReadableSnapshot):
        raise MarketDataValueError(f"{label}.snapshot must be a ReadableSnapshot")
    if not isinstance(allowed_partitions, frozenset):
        raise MarketDataValueError(f"{label}.allowed_partitions must be a frozenset")
    for partition_id in allowed_partitions:
        if not isinstance(partition_id, PartitionId):
            raise MarketDataValueError(f"{label}.allowed_partitions must contain PartitionId")

    # 同じ snapshot・同じ許可集合で**この関門を既に通った不変の写し**なら、内容の照合は
    # 済んでいる（`VerifiedPartitionBars`）。写しは後から変更できないので、照合し直しても
    # 同じ結果になる。許可集合と manifest の記録の検査は軽いので、下で毎回行う。
    frozen: Mapping[PartitionId, tuple[Bar, ...]]
    if isinstance(partition_bars, VerifiedPartitionBars) and partition_bars.verified_for(
        snapshot, allowed_partitions, final_sources
    ):
        verified = True
        frozen = partition_bars
    else:
        verified = False
        # 先に写し取る。以降の照合も読み取りも、この写しだけを見る。
        frozen = freeze_partition_bars(partition_bars)

    if final_sources is not None and not isinstance(final_sources, FinalSources):
        raise MarketDataValueError(f"{label}.final_sources must be FinalSources or None")
    require_allowed_partitions(snapshot, allowed_partitions, final_sources)
    if not verified:
        for partition_id in sorted(allowed_partitions, key=str):
            manifest = _source_manifest(snapshot, partition_id, final_sources)
            require_matching_partition_content(manifest, partition_id, frozen.get(partition_id, ()))
    return frozen


def require_allowed_partitions(
    snapshot: ReadableSnapshot,
    allowed_partitions: frozenset[PartitionId],
    final_sources: FinalSources | None = None,
) -> None:
    """許可集合に、読んではいけない区分と、manifest に無い partition が無いことを確かめる。

    足の中身は見ない。足を作らずに読む所（換算の 1 分足。D67 第3.3節）も、読む前にこれを通す。
    """
    grant = None if final_sources is None else final_sources.grant
    _reject_quarantined(allowed_partitions)
    _reject_legacy_holdout(allowed_partitions)
    _reject_sealed_since_2024(allowed_partitions, grant)
    for partition_id in sorted(allowed_partitions, key=str):
        manifest = _source_manifest(snapshot, partition_id, final_sources)
        if manifest.partition_record(partition_id) is None:
            raise MarketDataValueError(
                f"partition {partition_id} is not recorded in the snapshot manifest"
            )


def _source_manifest(
    snapshot: ReadableSnapshot, partition_id: PartitionId, final_sources: FinalSources | None
) -> SnapshotManifest:
    """partition を照合する相手の manifest。最終評価の許可の並びにある物は、並びが指す方。"""
    source = None if final_sources is None else final_sources.manifest_of(partition_id)
    return snapshot.manifest if source is None else source


def _start_value(bar: Bar) -> datetime:
    return bar.interval.start.value


def in_start_order(bars: Sequence[Bar]) -> tuple[Bar, ...]:
    """開始の時刻の順に並べた、後から変更できない足の組。

    もう並んでいる `tuple` は、写しと区別できないので、そのまま使う（派生の型は写し取る）。
    """
    if type(bars) is tuple and all(
        a.interval.start.value <= b.interval.start.value for a, b in pairwise(bars)
    ):
        return bars
    return tuple(sorted(bars, key=_start_value))


def freeze_partition_bars(
    partition_bars: Mapping[PartitionId, Sequence[Bar]],
) -> Mapping[PartitionId, tuple[Bar, ...]]:
    """渡された足を、後から変更できない形へ写し取る（D03 §6.1）。

    呼び出し元の可変な `list` / `dict` をそのまま保持すると、**構築時の照合をすり抜けた
    後で中身を差し替えられる**。実際に、研究期間の足だけを記録した manifest でビューを
    作ったあと同じ `list` に封印期間の足を追記すると、その足が読めてしまう。照合は構築時の
    一度きりなので、読むのは必ずその時点で固定した写しでなければならない。

    `MappingProxyType` と `tuple` の組で返すので、返り値自体も書き換えられない。
    """
    frozen = {partition_id: in_start_order(bars) for partition_id, bars in partition_bars.items()}
    return MappingProxyType(frozen)


class VerifiedPartitionBars(Mapping[PartitionId, tuple[Bar, ...]]):
    """読み取りの関門（`require_readable_snapshot`）を1度通した足の不変な写し（D03 §3.7.1・§6.1）。

    1回の run では、as-of ビュー・執行系列ビュー・公開フィード（遅延シナリオがあれば公開
    記録も）が**同じ snapshot・同じ許可集合・同じ足**を受け取り、それぞれが構築時に同じ
    内容照合（足数・区間・内容ダイジェスト）を行っていた。照合は足の全件を文字列にして
    ダイジェストを取るので、実データでは1回あたり約 30 秒かかる。

    この型は、**構築そのもので関門を通す**（照合に失敗すれば作られない）。中身は構築時に
    固定した写しで、後から変更できない。関門は、同じ snapshot（同一のオブジェクト）・同じ
    許可集合についてこの型を受け取ると、内容の照合を繰り返さずにこの写しをそのまま使う。
    許可集合・未分類の隔離期間・manifest の記録の検査は受け取るたびに行う。条件の合わない
    組み合わせ（別の snapshot・別の許可集合）で渡された場合は、ふつうの足と同じく全件を
    照合する。照合の条件と失敗の型・文言は変わらない。

    許可された partition の読み取り面（`PartitionedBars`）も1度だけ作って共有する
    （`readable_surface`）。読み取り面は読み取りの操作しか持たないので共有してよい。
    """

    __slots__ = ("_allowed", "_bars", "_final_sources", "_readable", "_snapshot")

    _allowed: frozenset[PartitionId]
    _final_sources: FinalSources | None
    _bars: Mapping[PartitionId, tuple[Bar, ...]]
    _readable: PartitionedBars | None
    _snapshot: ReadableSnapshot

    def __init__(
        self,
        snapshot: ReadableSnapshot,
        allowed_partitions: frozenset[PartitionId],
        partition_bars: Mapping[PartitionId, Sequence[Bar]],
        *,
        label: str,
        final_sources: FinalSources | None = None,
    ) -> None:
        # `final_sources` は最終検証の run だけが渡す（D09 §9.10.3 の 4。R4b）。
        bars = require_readable_snapshot(
            snapshot,
            allowed_partitions,
            label=label,
            partition_bars=partition_bars,
            final_sources=final_sources,
        )
        # 照合を通った組（snapshot・許可集合・足）は後から付け替えられない（下の
        # `__setattr__`）。付け替えられると、snapshot A で照合した足を snapshot B の照合済み
        # として通せてしまう（D03 §6.1 の構築時の固定）。
        object.__setattr__(self, "_bars", bars)
        object.__setattr__(self, "_snapshot", snapshot)
        object.__setattr__(self, "_allowed", allowed_partitions)
        object.__setattr__(self, "_final_sources", final_sources)
        object.__setattr__(self, "_readable", None)

    def __setattr__(self, name: str, value: object) -> None:
        raise FrozenInstanceError(
            f"VerifiedPartitionBars is immutable; cannot assign {name!r} (D03 §6.1)"
        )

    def __delattr__(self, name: str) -> None:
        raise FrozenInstanceError(
            f"VerifiedPartitionBars is immutable; cannot delete {name!r} (D03 §6.1)"
        )

    def __init_subclass__(cls, **kwargs: object) -> None:
        # 派生型で `verified_for` を差し替えると、照合を素通りする写しを作れてしまう。
        raise TypeError("VerifiedPartitionBars cannot be subclassed (D03 §3.7.1)")

    def verified_for(
        self,
        snapshot: ReadableSnapshot,
        allowed_partitions: frozenset[PartitionId],
        final_sources: FinalSources | None = None,
    ) -> bool:
        """この写しが、その snapshot・許可集合（・最終評価の許可の並び）で関門を通ったものか。"""
        return (
            self._snapshot is snapshot
            and self._allowed == allowed_partitions
            and self._final_sources is final_sources
        )

    def readable_for(self, allowed_partitions: frozenset[PartitionId]) -> PartitionedBars | None:
        """許可集合が同じなら、許可された partition の読み取り面（初回に1度だけ作る）。

        許可集合が違えば `None`（呼び出し側がその許可集合で作る）。
        """
        if self._allowed != allowed_partitions:
            return None
        readable: PartitionedBars | None = self._readable
        if readable is None:
            # 読み取り面は照合済みの足から決まる派生値なので、初回に1度だけ作って覚える。
            readable = PartitionedBars(self._bars, self._allowed)
            object.__setattr__(self, "_readable", readable)
        return readable

    def __getitem__(self, partition_id: PartitionId) -> tuple[Bar, ...]:
        return self._bars[partition_id]

    def __iter__(self) -> Iterator[PartitionId]:
        return iter(self._bars)

    def __len__(self) -> int:
        return len(self._bars)


def readable_surface(
    partition_bars: Mapping[PartitionId, Sequence[Bar]],
    allowed_partitions: frozenset[PartitionId],
) -> PartitionedBars:
    """許可された partition の読み取り面を返す（D03 §6.1）。

    関門を通った写し（`VerifiedPartitionBars`）で許可集合が同じなら、1度だけ作った読み取り面を
    共有する。それ以外は新しく作る。どちらも同じ足・同じ許可集合から作るので内容は同じである。
    """
    if isinstance(partition_bars, VerifiedPartitionBars):
        shared = partition_bars.readable_for(allowed_partitions)
        if shared is not None:
            return shared
    return PartitionedBars(partition_bars, allowed_partitions)


class PartitionedBars:
    """許可された partition の足だけを保持する読み取り面（D03 §6.1）。

    partition の集合と**足そのもの**を構築時に固定し、そこにない系列・区間を読もうとしたら
    `HoldoutAccessViolation` を送出する。「許可されていないものは返さない」ではなく
    「要求そのものを構造エラーにする」ことで、封印期間の読み取りが静かな欠損に化けない
    ようにする。

    足は `tuple` へ写し取るので、呼び出し元が元の列を後から変更しても、この読み取り面が
    返す内容は変わらない。
    """

    __slots__ = ("_by_series",)

    _by_series: Mapping[SeriesId, tuple[Bar, ...]]

    def __init__(
        self,
        partition_bars: Mapping[PartitionId, Sequence[Bar]],
        allowed_partitions: frozenset[PartitionId],
    ) -> None:
        by_series: dict[SeriesId, list[Sequence[Bar]]] = {}
        for partition_id, bars in partition_bars.items():
            if partition_id not in allowed_partitions:
                continue
            by_series.setdefault(partition_id.series, []).append(bars)
        # 読み取り面は同じ run の複数の読み取り経路で共有される（`readable_surface`）ので、
        # 構築後は付け替えも中身の差し替えもできない形で持つ（D03 §6.1）。
        object.__setattr__(
            self,
            "_by_series",
            MappingProxyType(
                {
                    series: in_start_order(parts[0] if len(parts) == 1 else [*chain(*parts)])
                    for series, parts in by_series.items()
                }
            ),
        )

    def __setattr__(self, name: str, value: object) -> None:
        raise FrozenInstanceError(
            f"PartitionedBars is immutable; cannot assign {name!r} (D03 §6.1)"
        )

    def __delattr__(self, name: str) -> None:
        raise FrozenInstanceError(
            f"PartitionedBars is immutable; cannot delete {name!r} (D03 §6.1)"
        )

    def series(self) -> tuple[SeriesId, ...]:
        """読める系列の一覧（系列文字列の昇順）。"""
        return tuple(sorted(self._by_series, key=str))

    def require_series(self, series: SeriesId) -> tuple[Bar, ...]:
        """許可された partition にその系列があることを確かめて足を返す。"""
        bars = self._by_series.get(series)
        if bars is None:
            raise HoldoutAccessViolation(
                f"series {series} is not inside the allowed partitions of this view;"
                " reading it would cross an access-class boundary (D03 §6.1)"
            )
        return bars

    def bars_or_empty(self, series: SeriesId) -> tuple[Bar, ...]:
        """その系列の足（読めなければ空）。

        公開フィードは「公開予定を持つが足が1本も届いていない系列」も扱う（予定境界は
        データ到着と独立、D03 §7.1）ので、要求を構造エラーにせず空で返す経路が要る。
        許可されていない partition の足は、そもそもこの読み取り面に入っていない。
        """
        return self._by_series.get(series, ())

    def starts_before_data(self, series: SeriesId, moment: UtcTime) -> bool:
        """要求した時刻が、読める足の最初より前かを判定する。

        「データ開始前」は助走不足（`WARMUP_INSUFFICIENT`）であり、アクセス分類の境界を
        越える要求とは別物である（上位設計書 §4.3.10 の4分類）。両者を混同すると、単に
        データが始まっていないだけの窓が構造エラーになってしまう。
        """
        bars = self.require_series(series)
        return bool(bars) and moment < bars[0].bar_start

    def require_covered(self, series: SeriesId, moment: UtcTime) -> None:
        """要求した時刻が許可された partition の範囲内であることを確かめる。

        範囲の外は、封印期間や未分類の隔離期間の partition が渡されなかったことを意味する。
        入力欠損に読み替えず、構造エラーで止める（D03 §6.1）。

        読める範囲は**半開区間** `[first.bar_start, last.bar_end)` である。上端を含めて
        しまうと、読める最後の足の直後に始まる足（＝隣の partition の最初の足）が範囲内と
        見なされ、封印区分の足が期待足になったときに構造エラーではなく「最新足が未到着」
        という入力欠損が返ってしまう。
        """
        bars = self.require_series(series)
        if not bars:  # pragma: no cover - 空の partition は記録されない
            raise HoldoutAccessViolation(f"no readable bars for {series} (D03 §6.1)")
        first, last = bars[0], bars[-1]
        if moment < first.bar_start or last.bar_end <= moment:
            raise HoldoutAccessViolation(
                f"{moment} lies outside the readable range of {series}"
                f" [{first.bar_start}, {last.bar_end}); the surrounding partition was not"
                " granted to this view (D03 §6.1)"
            )
