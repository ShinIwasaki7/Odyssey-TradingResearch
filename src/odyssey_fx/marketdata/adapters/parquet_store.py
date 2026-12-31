"""snapshot の保存・読込（D03 §8、ADR-0025）。

`SnapshotStore`（`marketdata.application.ports`）を実装する。ポート定義は import せず、
構造的に満たす（D01 §2.2 規則7）。

- partition ごとに Parquet を書き、読み戻す。価格・出来高は**文字列列**として保存する
  （Decimal を二進浮動小数へ落とさないため、ADR-0012）。
- `manifest.json` を D03 §3.7.1 の**正規順序**で書く。manifest の各列は domain 型の構築時に
  既に正規順序へ整列しているので、ここでは JSON のキーを整列し、その順で書き出すだけでよい。
- 最終の検査報告を `integrity_report.json`、確定段階で再実行した場合の暫定報告を
  `integrity_report_provisional.json` に書く（D03 §3.7 v1.7。どちらも git 管理、ADR-0013）。
- DataFrame はこのモジュールの外へ出さない（D01 §2.2 規則1）。

Parquet の入出力は polars で行う（pyarrow は polars の依存として入るが直接は使わない、
ADR-0025）。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Any, Final

import polars as pl

from odyssey_fx.common.money import Price, decimal_from_str
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.timeframe import TimeframeRef
from odyssey_fx.marketdata.application.minute_closes import ONE_MINUTE, MinuteCloses
from odyssey_fx.marketdata.application.partition_digest import (
    PARTITION_COLUMNS,
    UNIT_SEPARATOR,
    columns_for,
    columns_named,
    content_of_rows,
    negative_spread_text,
    partition_digest_hex,
    partition_row,
)
from odyssey_fx.marketdata.application.quality_access_log import require_partition_read_allowed
from odyssey_fx.marketdata.application.report_digest import (
    integrity_report_digest_hex,
    integrity_report_text,
)
from odyssey_fx.marketdata.application.snapshot_access import (
    PENDING_DIRECTORY,
    ReadableSnapshot,
    require_not_frozen_legacy,
)
from odyssey_fx.marketdata.domain.access import LEGACY_FROZEN_CLASSES, AccessClass, HoldoutState
from odyssey_fx.marketdata.domain.bar import (
    Bar,
    BarCoverage,
    MinuteSource,
    Provenance,
    ProvenanceKind,
)
from odyssey_fx.marketdata.domain.classification import (
    ClassificationDecision,
    ClassificationOutcome,
    ResolvedClassification,
)
from odyssey_fx.marketdata.domain.errors import (
    HoldoutAccessViolation,
    MarketDataValueError,
    PartitionFileDamaged,
    SnapshotAlreadyExists,
    SnapshotNotApproved,
)
from odyssey_fx.marketdata.domain.final_grant import FinalReadGrant
from odyssey_fx.marketdata.domain.integrity import (
    CheckKind,
    CheckResult,
    IntegrityReport,
    Severity,
)
from odyssey_fx.marketdata.domain.quality_access import QualityReadPermit
from odyssey_fx.marketdata.domain.series import PriceBasis, SeriesId
from odyssey_fx.marketdata.domain.snapshot import (
    Approval,
    BasisDeclaration,
    ConversionRecord,
    DeclarationRecord,
    LegacyAccessRecord,
    LegacyObservation,
    Mt5AcquisitionRecord,
    Mt5ConversionRecord,
    Mt5FailedSpan,
    PartitionId,
    PartitionRecord,
    QualityReadRecord,
    SealedInitialState,
    SeriesCoverageCounts,
    SeriesManifest,
    SnapshotManifest,
    SourceFile,
)
from odyssey_fx.marketdata.domain.time_label_correction import TimeLabelCorrectionRecord
from odyssey_fx.marketdata.domain.time_rule import TimeRuleTableRef, TimeRuleVariant

__all__ = [
    "MANIFEST_SCHEMA_VERSION",
    "TIME_COLUMNS",
    "ParquetSnapshotStore",
    "manifest_from_bytes",
    "manifest_payload",
]

#: `manifest.json` の形式版。読み込み時に未知の版を拒否する。
#:
#: 版 2（D03 v1.7）: 分類の要素を `ClassificationDecision`（検査種別・区間・対象系列の集合・
#: 分類結果・注記・カレンダー参照）に改め、警告ごとに解決した `resolved_classifications` と
#: 暫定報告のダイジェスト `provisional_report_ref` を足した。版 1 の manifest とは識別子の
#: 計算対象が異なるので読み替えずに拒否する（版 1 の確定 snapshot は存在しない）。
MANIFEST_SCHEMA_VERSION = 2

#: partition の Parquet ファイル名。
_PARTITION_FILE = "bars.parquet"

#: 時刻だけの読み取り（`read_partition_times`）で読んでよい列。価格・出来高・スプレッドの列を
#: 含めない（古さとずれの集計のツールが使う。D18 §4.2「価格の列は読まない」）。
TIME_COLUMNS: frozenset[str] = frozenset(
    {"bar_start", "bar_end", "first_observed_at", "last_observed_at"}
)

#: 完全性検査の報告のファイル名。
_INTEGRITY_FILE = "integrity_report.json"

#: 確定段階で再実行した snapshot の、暫定段階の検査報告のファイル名（D03 §3.7 v1.7）。
_PROVISIONAL_INTEGRITY_FILE = "integrity_report_provisional.json"

#: `manifest.json` のファイル名。
_MANIFEST_FILE = "manifest.json"


def _dumps(payload: Any) -> str:
    """キーをコードポイント順に整列した JSON（D03 §3.7.1 の正規順序）。"""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def _series_payload(series: SeriesId) -> Mapping[str, str]:
    return {
        "basis": series.basis.value,
        "symbol": str(series.symbol),
        "timeframe": str(series.timeframe),
    }


def _series_from_payload(payload: Mapping[str, Any]) -> SeriesId:
    return SeriesId(
        symbol=Symbol(str(payload["symbol"])),
        timeframe=TimeframeRef.parse(str(payload["timeframe"])),
        basis=PriceBasis(str(payload["basis"])),
    )


def _interval_payload(interval: Interval) -> Mapping[str, str]:
    return {"end": str(interval.end), "start": str(interval.start)}


def _interval_from_payload(payload: Mapping[str, Any]) -> Interval:
    return Interval(
        start=UtcTime.parse(str(payload["start"])), end=UtcTime.parse(str(payload["end"]))
    )


def _mt5_payload(mt5: Mt5ConversionRecord) -> Mapping[str, Any]:
    """MT5 経路の変換の記録の JSON の形（D03 §15.6 の 4）。"""
    table = mt5.time_rule_table
    return {
        "acquisitions": [
            {
                "acquired": [_interval_payload(item) for item in record.acquired],
                "data_interval": _interval_payload(record.data_interval),
                "failed": [
                    {"interval": _interval_payload(item.interval), "reason": item.reason}
                    for item in record.failed
                ],
                "symbol": str(record.symbol),
            }
            for record in mt5.acquisitions
        ],
        "column_mapping": mt5.column_mapping,
        "fetch_manifest_sha256": mt5.fetch_manifest_sha256,
        "route": mt5.route,
        "time_rule_table": {
            "sha256": table.sha256,
            "table_id": table.table_id,
            "variant": table.variant.value,
            "version": table.version,
        },
        "weeks_checked": mt5.weeks_checked,
        "weeks_failed": mt5.weeks_failed,
        **({"months": list(mt5.months)} if mt5.months else {}),
    }


def _mt5_from_payload(payload: Mapping[str, Any]) -> Mt5ConversionRecord:
    table = payload["time_rule_table"]
    return Mt5ConversionRecord(
        route=str(payload["route"]),
        column_mapping=str(payload["column_mapping"]),
        fetch_manifest_sha256=str(payload["fetch_manifest_sha256"]),
        time_rule_table=TimeRuleTableRef(
            table_id=str(table["table_id"]),
            version=int(table["version"]),
            sha256=str(table["sha256"]),
            variant=TimeRuleVariant(str(table["variant"])),
        ),
        acquisitions=tuple(
            Mt5AcquisitionRecord(
                symbol=Symbol(str(record["symbol"])),
                data_interval=_interval_from_payload(record["data_interval"]),
                acquired=tuple(_interval_from_payload(item) for item in record["acquired"]),
                failed=tuple(
                    Mt5FailedSpan(
                        interval=_interval_from_payload(item["interval"]),
                        reason=str(item["reason"]),
                    )
                    for item in record["failed"]
                ),
            )
            for record in payload["acquisitions"]
        ),
        weeks_checked=int(payload["weeks_checked"]),
        weeks_failed=int(payload["weeks_failed"]),
        months=tuple(str(item) for item in payload.get("months", ())),
    )


_COVERAGE_COUNT_KEYS = (
    "built_bars",
    "no_record_bars",
    "partial_bars",
    "shortfall_bars",
    "shortfall_minutes",
    "unrecorded_minutes",
)


def _series_record_payload(record: SeriesManifest) -> Mapping[str, Any]:
    payload: dict[str, Any] = {
        "bar_count": record.bar_count,
        "covered_interval": _interval_payload(record.covered_interval),
        "partitions": [_partition_payload(partition) for partition in record.partitions],
        "series_id": _series_payload(record.series_id),
    }
    if record.coverage_counts is not None:
        payload["coverage_counts"] = {
            key: getattr(record.coverage_counts, key) for key in _COVERAGE_COUNT_KEYS
        }
    return payload


def _partition_payload(partition_id: PartitionId) -> Mapping[str, Any]:
    payload: dict[str, Any] = {
        "access_class": partition_id.access_class.value,
        "series": _series_payload(partition_id.series),
    }
    if partition_id.period_start is not None:
        # OANDA MT5 の経路の封印の区分だけが持つ（ADR-0038 第2項）。他の区分は鍵を足さない
        # （既存の manifest の形は変わらない）。
        payload["period_start"] = str(partition_id.period_start)
    return payload


def _partition_from_payload(payload: Mapping[str, Any]) -> PartitionId:
    period_start = payload.get("period_start")
    return PartitionId(
        series=_series_from_payload(payload["series"]),
        access_class=AccessClass(str(payload["access_class"])),
        period_start=None if period_start is None else UtcTime.parse(str(period_start)),
    )


def _manifest_payload(manifest: SnapshotManifest) -> Mapping[str, Any]:
    """manifest を JSON 互換の構造へ変換する（D03 §3.7.1 の正規順序）。

    列は domain 型の構築時に正規順序へ整列済みなので、その順のまま書く。
    """
    provisional_ref = manifest.provisional_report_ref
    assert provisional_ref is not None  # noqa: S101 - SnapshotManifest の構築時に埋まる
    payload: dict[str, Any] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "snapshot_id": str(manifest.snapshot_id()),
        "created_at": str(manifest.created_at),
        "basis_declaration": {
            "value": manifest.basis_declaration.value.value,
            "verified": manifest.basis_declaration.verified,
        },
        # 補正の記録が無ければ従来の 5 項目だけ（D03 §3.7 の v1.19）。識別子の対象と同じ形。
        "conversion": _conversion_payload(manifest.conversion),
        "integrity_report_ref": _digest_payload(manifest.integrity_report_ref),
        "provisional_report_ref": _digest_payload(provisional_ref),
        "sources": [
            {
                "declared_basis": source.declared_basis.value,
                "path": source.path,
                "provenance_counts": [
                    {"count": count, "source": name} for name, count in source.provenance_counts
                ],
                "rows": source.rows,
                "sha256": source.sha256,
                "symbol": str(source.symbol),
                "timeframe": str(source.timeframe),
            }
            for source in manifest.sources
        ],
        "series": [_series_record_payload(record) for record in manifest.series],
        "partitions": [
            {
                "bar_count": record.bar_count,
                "digest": {"algorithm": record.digest.algorithm, "hex": record.digest.hex},
                "interval": _interval_payload(record.interval),
                "partition_id": _partition_payload(record.partition_id),
            }
            for record in manifest.partitions
        ],
        "closure_decisions": [
            {
                "calendar_ref": decision.calendar_ref,
                "interval": _interval_payload(decision.interval),
                "kind": decision.kind.value,
                "note": decision.note,
                "outcome": decision.outcome.value,
                "series": [_series_payload(series) for series in decision.series],
            }
            for decision in manifest.closure_decisions
        ],
        "resolved_classifications": [
            {
                "excluded_bar_count": resolved.excluded_bar_count,
                "interval": _interval_payload(resolved.interval),
                "kind": resolved.kind.value,
                "outcome": resolved.outcome.value,
                "series_id": _series_payload(resolved.series_id),
            }
            for resolved in manifest.resolved_classifications
        ],
        "legacy_access": [
            {
                "interval": _interval_payload(record.interval),
                "note": record.note,
                "observation": record.observation.value,
                "series_id": _series_payload(record.series_id),
            }
            for record in manifest.legacy_access
        ],
    }
    # 封印の区分の初期状態（ADR-0038 第3項）と品質確認の閲覧の記録（ADR-0036 第7項）は、
    # あるときだけ鍵を書く（既存の snapshot の manifest の形は変わらない。順 6 の S4a）。
    if manifest.sealed_initial_states:
        payload["sealed_initial_states"] = [
            {
                "partition_id": _partition_payload(item.partition_id),
                "reasons": list(item.reasons),
                "state": item.state.value,
            }
            for item in manifest.sealed_initial_states
        ]
    if manifest.quality_read is not None:
        payload["quality_read"] = {
            "access_id": manifest.quality_read.access_id,
            "permit_required": manifest.quality_read.permit_required,
        }
    if manifest.declaration_record is not None:
        payload["declaration_record"] = {
            "declared_at": str(manifest.declaration_record.declared_at),
            "declared_by": manifest.declaration_record.declared_by,
        }
    if manifest.approval is not None:
        payload["approval"] = {
            "approved_at": str(manifest.approval.approved_at),
            "approved_by": manifest.approval.approved_by,
            "comment": manifest.approval.comment,
        }
    return payload


def _conversion_payload(conversion: ConversionRecord) -> Mapping[str, Any]:
    """`conversion` の JSON の形。MT5 経路の記録は JSON の形に直して書く。"""
    payload = dict(conversion.identity_payload())
    if conversion.mt5 is not None:
        payload["mt5"] = _mt5_payload(conversion.mt5)
    return payload


def manifest_payload(manifest: SnapshotManifest) -> Mapping[str, Any]:
    """検算済みの manifest を `manifest.json` と同じ JSON 互換の形にする（読み取りの集計用）。

    `read_manifest` が識別子を計算し直して確かめた型から作るので、ファイルを読み直さない。
    """
    return _manifest_payload(manifest)


def _digest_payload(digest: ContentDigest) -> Mapping[str, str]:
    return {"algorithm": digest.algorithm, "hex": digest.hex}


def _digest_from_payload(payload: Mapping[str, Any]) -> ContentDigest:
    return ContentDigest(algorithm=str(payload["algorithm"]), hex=str(payload["hex"]))


def _manifest_from_payload(payload: Mapping[str, Any]) -> SnapshotManifest:
    """`manifest.json` の内容から manifest を復元する。"""
    version = payload.get("schema_version")
    if version != MANIFEST_SCHEMA_VERSION:
        raise ValueError(
            f"unsupported manifest schema_version {version!r};"
            f" this build reads version {MANIFEST_SCHEMA_VERSION}"
        )
    conversion = payload["conversion"]
    declaration = payload.get("declaration_record")
    approval = payload.get("approval")
    return SnapshotManifest(
        created_at=UtcTime.parse(str(payload["created_at"])),
        basis_declaration=BasisDeclaration(
            value=PriceBasis(str(payload["basis_declaration"]["value"])),
            verified=bool(payload["basis_declaration"]["verified"]),
        ),
        sources=tuple(
            SourceFile(
                path=str(source["path"]),
                sha256=str(source["sha256"]),
                rows=int(source["rows"]),
                symbol=Symbol(str(source["symbol"])),
                timeframe=TimeframeRef.parse(str(source["timeframe"])),
                declared_basis=PriceBasis(str(source["declared_basis"])),
                provenance_counts=tuple(
                    (str(entry["source"]), int(entry["count"]))
                    for entry in source["provenance_counts"]
                ),
            )
            for source in payload["sources"]
        ),
        conversion=ConversionRecord(
            code_version=str(conversion["code_version"]),
            time_convention=str(conversion["time_convention"]),
            aggregation_rule_version=str(conversion["aggregation_rule_version"]),
            calendar_id=str(conversion["calendar_id"]),
            calendar_version=int(conversion["calendar_version"]),
            time_label_correction=None
            if "time_label_correction" not in conversion
            else TimeLabelCorrectionRecord.from_payload(
                conversion["time_label_correction"], "manifest.conversion.time_label_correction"
            ),
            mt5=None if "mt5" not in conversion else _mt5_from_payload(conversion["mt5"]),
        ),
        series=tuple(
            SeriesManifest(
                series_id=_series_from_payload(record["series_id"]),
                covered_interval=_interval_from_payload(record["covered_interval"]),
                bar_count=int(record["bar_count"]),
                partitions=tuple(
                    _partition_from_payload(partition) for partition in record["partitions"]
                ),
                coverage_counts=None
                if "coverage_counts" not in record
                else SeriesCoverageCounts(
                    **{key: int(record["coverage_counts"][key]) for key in _COVERAGE_COUNT_KEYS}
                ),
            )
            for record in payload["series"]
        ),
        partitions=tuple(
            PartitionRecord(
                partition_id=_partition_from_payload(record["partition_id"]),
                interval=_interval_from_payload(record["interval"]),
                bar_count=int(record["bar_count"]),
                digest=ContentDigest(
                    algorithm=str(record["digest"]["algorithm"]),
                    hex=str(record["digest"]["hex"]),
                ),
            )
            for record in payload["partitions"]
        ),
        integrity_report_ref=_digest_from_payload(payload["integrity_report_ref"]),
        provisional_report_ref=_digest_from_payload(payload["provisional_report_ref"]),
        closure_decisions=tuple(
            ClassificationDecision(
                kind=CheckKind(str(decision["kind"])),
                interval=_interval_from_payload(decision["interval"]),
                series=tuple(_series_from_payload(series) for series in decision["series"]),
                outcome=ClassificationOutcome(str(decision["outcome"])),
                note=str(decision["note"]),
                calendar_ref=None
                if decision["calendar_ref"] is None
                else str(decision["calendar_ref"]),
            )
            for decision in payload["closure_decisions"]
        ),
        resolved_classifications=tuple(
            ResolvedClassification(
                kind=CheckKind(str(resolved["kind"])),
                series_id=_series_from_payload(resolved["series_id"]),
                interval=_interval_from_payload(resolved["interval"]),
                outcome=ClassificationOutcome(str(resolved["outcome"])),
                excluded_bar_count=int(resolved["excluded_bar_count"]),
            )
            for resolved in payload["resolved_classifications"]
        ),
        legacy_access=tuple(
            LegacyAccessRecord(
                series_id=_series_from_payload(record["series_id"]),
                interval=_interval_from_payload(record["interval"]),
                observation=LegacyObservation(str(record["observation"])),
                note=str(record["note"]),
            )
            for record in payload["legacy_access"]
        ),
        declaration_record=None
        if declaration is None
        else DeclarationRecord(
            declared_by=str(declaration["declared_by"]),
            declared_at=UtcTime.parse(str(declaration["declared_at"])),
        ),
        approval=None if approval is None else _approval_from_payload(approval),
        sealed_initial_states=tuple(
            SealedInitialState(
                partition_id=_partition_from_payload(item["partition_id"]),
                state=HoldoutState(str(item["state"])),
                reasons=tuple(str(reason) for reason in item["reasons"]),
            )
            for item in payload.get("sealed_initial_states", ())
        ),
        quality_read=_quality_read_from_payload(payload.get("quality_read")),
    )


def _quality_read_from_payload(payload: object) -> QualityReadRecord | None:
    """品質確認の閲覧の記録を、形と型のまま確かめて読む（無ければ `None`）。"""
    if payload is None:
        return None
    if not isinstance(payload, Mapping) or set(payload) != {"access_id", "permit_required"}:
        raise ValueError("manifest.quality_read must have access_id and permit_required")
    access_id = payload["access_id"]
    required = payload["permit_required"]
    if not isinstance(required, bool) or not (access_id is None or isinstance(access_id, str)):
        raise ValueError("manifest.quality_read has values of the wrong type")
    return QualityReadRecord(permit_required=required, access_id=access_id)


def _approval_from_payload(payload: object) -> Approval:
    """承認の記録を、文字列へ変換せずに形と型のまま確かめて読む（D03 §3.7.1 の 3）。

    承認の記録は snapshot の識別子の計算対象外なので、識別子の計算し直しでは改変を見つけ
    られない。書き手の形（`approved_at`・`approved_by`・`comment` の 3 つの文字列）と違えば
    `MarketDataValueError`（D03 v1.17 §14.15 の R1「承認の記録の形を確かめてから使う」）。
    """
    expected = {"approved_at", "approved_by", "comment"}
    if not isinstance(payload, dict) or set(payload) != expected:
        raise MarketDataValueError(
            f"manifest approval must be an object with the keys {sorted(expected)}"
        )
    for key in sorted(expected):
        if not isinstance(payload[key], str):
            raise MarketDataValueError(f"manifest approval.{key} must be a string")
    return Approval(
        approved_by=payload["approved_by"],
        approved_at=UtcTime.parse(payload["approved_at"]),
        comment=payload["comment"],
    )


def _report_from_payload(payload: Mapping[str, Any]) -> IntegrityReport:
    return IntegrityReport(
        results=tuple(
            CheckResult(
                kind=CheckKind(str(result["kind"])),
                severity=Severity(str(result["severity"])),
                series=_series_from_payload(result["series"]),
                interval=_interval_from_payload(result["interval"]),
                detail=tuple(
                    (str(entry["key"]), str(entry["value"])) for entry in result["detail"]
                ),
            )
            for result in payload["results"]
        )
    )


class _MissingColumn(Sequence[Any]):
    """partition の表に無い列（引いた所で行ごとの辞書と同じ `KeyError` を出す）。"""

    __slots__ = ("_name",)

    def __init__(self, name: str) -> None:
        self._name = name

    def __getitem__(self, index: Any) -> Any:
        raise KeyError(self._name)

    def __len__(self) -> int:
        return 0


def manifest_from_bytes(data: bytes, label: str) -> SnapshotManifest:
    """`manifest.json` の内容（origin の既定ブランチ上のものなど）から manifest を作る。

    `read_manifest` と同じく、書かれた `snapshot_id` と再計算した識別子の一致を確かめる
    （最終検証が origin の既定ブランチ上の manifest を読む。D09 §9.10.3。R4）。
    """
    payload = json.loads(data.decode("utf-8"))
    manifest = _manifest_from_payload(payload)
    recorded = str(payload.get("snapshot_id", ""))
    if recorded != str(manifest.snapshot_id()):
        raise MarketDataValueError(
            f"{label} records snapshot id {recorded!r} but its content hashes to"
            f" {manifest.snapshot_id()}; the manifest has been altered (D03 §3.7.1)"
        )
    return manifest


#: partition の表を 1 度に読む行の数。全部の行を一度に文字列の列へ写すと、足そのものの 2 倍を超える
#: メモリが要る（D67 第2.2節）。
_READ_ROWS: Final = 20_000


def _frames(path: Path) -> Iterator[pl.DataFrame]:
    """partition の表を、行の順に `_READ_ROWS` 行ずつ読む（行が無ければ、列だけの表を 1 つ）。"""
    table = pl.scan_parquet(path)
    height = int(table.select(pl.len()).collect().item())
    for start in range(0, max(height, 1), _READ_ROWS):
        yield table.slice(start, _READ_ROWS).collect()


def _joined_rows(
    path: Path, take: Callable[[pl.DataFrame], None] | None = None
) -> Iterator[list[str]]:
    """partition の表の行を、列をつないだ文字列にして、行の順に少しずつ返す（足は作らない）。

    `take` を渡すと、返すのと同じ行の表を、そこへも渡す。
    """
    for frame in _frames(path):
        columns = columns_named(frame.columns)
        if columns is None:
            raise MarketDataValueError(f"the columns are {frame.columns}")
        rows = frame.select(pl.concat_str(columns, separator=UNIT_SEPARATOR)).to_series()
        if rows.null_count():
            # 値の無い升が 1 つでもある行は、つないだ結果も「値が無い」になる。
            raise MarketDataValueError(f"{rows.null_count()} row(s) have an empty cell")
        if take is not None:
            take(frame)
        yield rows.to_list()


#: 足のファイルが壊れているときに、表を読むツールと、足に直す検査が出す例外。`PanicException` は
#: 表を読むツールの内部の停止で、`Exception` の仲間ではない。
_DAMAGE: Final = (
    pl.exceptions.PolarsError,
    pl.exceptions.PanicException,
    OSError,
    ValueError,
    TypeError,
    KeyError,
    ArithmeticError,
)


@contextmanager
def _reporting_damage(path: Path) -> Iterator[None]:
    """足のファイルの失敗を、どのファイルが・なぜ使えないかを書いた例外 1 つにまとめる。"""
    try:
        yield
    except _DAMAGE as exc:
        raise PartitionFileDamaged(
            f"the bar file {path} cannot be used: {type(exc).__name__}: {exc} (D03 §3.7.1)"
        ) from exc


def _read_bars(path: Path, series: SeriesId) -> tuple[Bar, ...]:
    """partition の表を少しずつ読み、足に直して、開始時刻の昇順で返す。"""
    # 同じ文字列から作る値は 1 度だけ解釈して使い回す（時刻は 1 度に読む行の中、ほかは partition
    # の中）。足の終了時刻は次の足の開始時刻と、公開時刻は足の終了時刻と同じ文字列であることが
    # 多く、価格・出来高・出所も繰り返し現れる。どれも不変の値なので、同じ文字列から作り直した
    # ものと区別できない。解釈と足の構築時の検査（D03 §3.3）は従来どおり行い、最初に失敗する
    # 行・列も変わらない（失敗した解釈は覚えないため）。
    times: dict[str, UtcTime] = {}
    prices: dict[str, Price] = {}
    volumes: dict[str, Decimal] = {}
    provenances: dict[tuple[str, str], Provenance] = {}

    def utc(text: str) -> UtcTime:
        value = times.get(text)
        if value is None:
            value = times[text] = UtcTime.parse(text)
        return value

    def price(text: str) -> Price:
        value = prices.get(text)
        if value is None:
            value = prices[text] = Price(decimal_from_str(text))
        return value

    def volume_of(text: str) -> Decimal:
        value = volumes.get(text)
        if value is None:
            value = volumes[text] = decimal_from_str(text)
        return value

    def provenance(kind: str, ref: str) -> Provenance:
        value = provenances.get((kind, ref))
        if value is None:
            value = provenances[(kind, ref)] = Provenance(kind=ProvenanceKind(kind), source_ref=ref)
        return value

    columns: dict[str, list[Any]] = {}

    def column(name: str) -> Sequence[Any]:
        return columns[name] if name in columns else _MissingColumn(name)

    bars: list[Bar] = []
    for frame in _frames(path):
        times.clear()
        has_coverage = "expected_minutes" in frame.columns
        has_minute = "api_time" in frame.columns
        if has_minute and "negative_spread" not in frame.columns:
            # D03 §15.6 の 3 v1.25: 1 分足の partition は印の列を持つ。無い partition は v1.25 より
            # 前の形で、ダイジェストも今の算法と合わない（作り直す）。
            raise MarketDataValueError(
                f"{path} has no negative_spread column; 1m partitions carry it since"
                " D03 v1.25 (D03 §15.6 の 3)"
            )
        # 行ごとの辞書（`iter_rows(named=True)`）を作らず、列を1度だけ Python の列へ写して行の
        # 位置で引く。値の型は行ごとの辞書と同じで、行ごとの解釈・検査の順序と、最初に失敗する
        # 行・列も従来と同じである（無い列は、行ごとの辞書と同じく最初に引いた所で `KeyError`）。
        columns = {name: frame.get_column(name).to_list() for name in frame.columns}

        volume_column = column("volume")
        bar_start_column = column("bar_start")
        bar_end_column = column("bar_end")
        open_column = column("open")
        high_column = column("high")
        low_column = column("low")
        close_column = column("close")
        available_column = column("available_at")
        kind_column = column("provenance_kind")
        ref_column = column("provenance_ref")
        if has_coverage:
            expected_column = column("expected_minutes")
            recorded_column = column("recorded_minutes")
            first_column = column("first_observed_at")
            last_column = column("last_observed_at")
            coverage_row_column = column("time_rule_row")
        if has_minute:
            api_time_column = column("api_time")
            minute_row_column = column("time_rule_row")
            spread_column = column("spread")
            negative_column = column("negative_spread")
        for row in range(frame.height):
            volume = volume_of(str(volume_column[row]))
            coverage = (
                BarCoverage(
                    expected_minutes=int(expected_column[row]),
                    recorded_minutes=int(recorded_column[row]),
                    first_observed_at=utc(str(first_column[row])),
                    last_observed_at=utc(str(last_column[row])),
                    time_rule_row=int(coverage_row_column[row]),
                )
                if has_coverage
                else None
            )
            minute = (
                MinuteSource(
                    api_time=int(api_time_column[row]),
                    time_rule_row=int(minute_row_column[row]),
                    spread=int(spread_column[row]),
                )
                if has_minute
                else None
            )
            if minute is not None and str(negative_column[row]) != negative_spread_text(
                minute.negative_spread
            ):
                # 印は spread から導くので、ダイジェストの照合だけでは印の書き換えを検出できない
                # （ダイジェストは足から再計算した印で取る）。読み込みで突き合わせる。
                raise MarketDataValueError(
                    f"{path}: negative_spread {negative_column[row]!r} does not match"
                    f" spread {minute.spread} at {bar_start_column[row]} (D03 §15.6 の 3)"
                )
            bars.append(
                Bar(
                    series=series,
                    interval=Interval(
                        start=utc(str(bar_start_column[row])),
                        end=utc(str(bar_end_column[row])),
                    ),
                    open=price(str(open_column[row])),
                    high=price(str(high_column[row])),
                    low=price(str(low_column[row])),
                    close=price(str(close_column[row])),
                    volume=volume,
                    available_at=utc(str(available_column[row])),
                    provenance=provenance(str(kind_column[row]), str(ref_column[row])),
                    coverage=coverage,
                    minute=minute,
                )
            )
    # DataFrame はここで捨てる（D01 §2.2 規則1）。
    return tuple(sorted(bars, key=lambda bar: bar.bar_start.value))


@dataclass(frozen=True, slots=True)
class ParquetSnapshotStore:
    """partition の Parquet と manifest を扱う（D03 §8）。

    `root` は `data/snapshots/`。`snapshot_dir` は `root` からの相対パス
    （`<snapshot_id>` または `_pending/<provisional_id>`）。
    """

    root: Path

    def _snapshot_path(self, snapshot_dir: str) -> Path:
        root = self.root.resolve()
        candidate = (root / snapshot_dir).resolve()
        if root != candidate and root not in candidate.parents:
            raise ValueError(f"{snapshot_dir!r} resolves outside the snapshot root {root}")
        return candidate

    # --- 書き出し先の確保（R4）----------------------------------------------

    def create_directory(self, snapshot_dir: str, snapshot_id: str) -> None:
        """snapshot の書き出し先を新しく作る（D03 §3.7.2・§10、R4）。

        成果物の書き込みは「存在すれば、何も書かずに失敗する」。確かめてから作ると、
        確かめた後に別の実行が同じディレクトリを作る隙間が残るので、**作ること自体で
        確かめる**（既にあれば作成が失敗する）。親（`_pending/` など）は無ければ作る。

        書き出し先の名前は書く snapshot の識別子と一致しなければならない。食い違うと、
        読み取りの関門（`open_readable` の3者の一致）を通らない成果物ができる。
        """
        name = PurePosixPath(snapshot_dir).name
        if name != snapshot_id:
            raise MarketDataValueError(
                f"{snapshot_dir!r} does not name the snapshot {snapshot_id!r} it would hold;"
                " a snapshot directory is named after its identifier (D03 §3.7.1)"
            )
        # **リンクを解決する前に**、書き出し先そのものと、ルートディレクトリから書き出し先の親までの
        # 要素の種類を見る。解決後のパスを作ると、置かれたリンク（先が無いものを含む）を辿って
        # リンク先に作れてしまい、循環するリンクは解決の失敗（未捕捉の例外）になる。
        # 解決前に見れば、どれも「既にある／種類が違う」として型付きで止まる。
        root = Path(self.root)
        # ルートディレクトリそのものは利用者が指す保存先なのでリンクでもよいが、既にあるなら（リンク
        # の先が）ディレクトリでなければならない。通常ファイル・先の無いリンク・循環する
        # リンクなら、その下に snapshot は書けない。
        # ルートディレクトリがまだ無いときは、ルートディレクトリを作るときに通る最初の既存の祖先
        # （`--out` そのものなど）を同じ条件で見る。
        existing = next((p for p in (root, *root.parents) if p.is_symlink() or p.exists()), None)
        if existing is not None and not existing.is_dir():
            raise self._root_not_a_directory(existing)
        # ルートディレクトリの下から書き出し先の親まで（`_pending` など）は、リンクでない実
        # ディレクトリに限る。リンクを受け入れると、ルートディレクトリの中の別の場所へ snapshot を
        # 書いてしまう。
        parents: list[Path] = []
        current = root
        for part in PurePosixPath(snapshot_dir).parts[:-1]:
            current = current / part
            if current.is_symlink() or (current.exists() and not current.is_dir()):
                raise SnapshotAlreadyExists(
                    f"{current} is a symbolic link or not a directory; snapshots are never"
                    " written through links, and nothing was written. Replace it with a"
                    " plain directory first (D03 §3.7.2, R4)"
                )
            parents.append(current)
        target = root / snapshot_dir
        if target.is_symlink() or target.exists():
            raise self._already_exists(target)
        # ここまででルートディレクトリの下にリンクは無いので、解決は失敗しない。ルートディレクトリの
        # 外を指さないことを確かめる。
        self._snapshot_path(snapshot_dir)
        try:
            root.mkdir(parents=True, exist_ok=True)
        except (FileExistsError, NotADirectoryError) as error:
            # 確かめた後に別のプロセスが祖先へファイルを置いた場合も型付きで止める。
            raise self._root_not_a_directory(root) from error
        for parent in parents:
            parent.mkdir(exist_ok=True)
        try:
            target.mkdir()
        except FileExistsError:
            raise self._already_exists(target) from None

    @staticmethod
    def _root_not_a_directory(path: Path) -> SnapshotAlreadyExists:
        """snapshot のルートディレクトリ（またはその最も近い既存の祖先）がディレクトリでないことの
        例外（R4）。"""
        return SnapshotAlreadyExists(
            f"{path} exists but is not a directory (or links to none); snapshots are"
            " written only under a directory, and nothing was written. Move or delete"
            " it first (D03 §3.7.2, R4)"
        )

    @staticmethod
    def _already_exists(target: Path) -> SnapshotAlreadyExists:
        """書き出し先が既にあることの例外（R4）。"""
        return SnapshotAlreadyExists(
            f"{target} already exists; snapshot artifacts are never overwritten, and"
            " nothing was written. Move or delete that directory first if it should be"
            " written again (D03 §3.7.2, R4)"
        )

    # --- partition ----------------------------------------------------------

    def write_partition(
        self, snapshot_dir: str, partition_id: PartitionId, bars: Iterable[Bar]
    ) -> str:
        """partition の足を Parquet へ書き、内容のダイジェストを返す。

        価格・出来高は文字列列として保存する。Decimal を浮動小数へ落とすと、書いた値と
        読んだ値が一致しなくなるため（ADR-0012）。
        """
        target = self._snapshot_path(snapshot_dir) / partition_id.directory
        target.mkdir(parents=True, exist_ok=True)
        ordered = sorted(bars, key=lambda bar: bar.bar_start.value)
        rows = [partition_row(bar) for bar in ordered]
        # 列は足の属性で決まる（MT5 経路の足は被覆・1 分足の列を足す。D03 §15.6 の 3）。
        # 1 つの partition の足は同じ経路・同じ系列なので、列も同じでなければならない。
        columns = columns_for(ordered[0]) if ordered else PARTITION_COLUMNS
        if any(columns_for(bar) != columns for bar in ordered):
            raise MarketDataValueError(
                f"partition {partition_id} mixes bars with and without the MT5 attributes"
            )
        frame = pl.DataFrame(
            {column: [row[index] for row in rows] for index, column in enumerate(columns)},
            schema=dict.fromkeys(columns, pl.String),
        )
        frame.write_parquet(target / _PARTITION_FILE)

        # ダイジェストは Parquet のバイト列ではなく論理的な内容から取る（D03 §3.7.1）。
        # 算法は application にあり、読み取り側が同じ値を再計算して照合できる。
        return partition_digest_hex(ordered)

    def read_partition(
        self,
        snapshot_dir: str,
        partition_id: PartitionId,
        read_permit: QualityReadPermit | FinalReadGrant | None = None,
    ) -> Sequence[Bar]:
        """partition の足を開始時刻の昇順で読む。

        OANDA MT5 の経路の封印の区分の partition は、読み取りの許可の値（品質確認の許可、または
        関所の最終評価の許可の並び）が覆うときだけ読む（ファイルを開く前に確かめる。ADR-0036
        第9項の 3、D09 §9.10.3 の 4）。旧データの snapshot の 2024 年以降の partition
        （`LEGACY_HOLDOUT`・`QUARANTINED_UNASSIGNED`）は、manifest の記録の期間を見て、どの許可でも
        読まない（ADR-0038 第8項の 1、D09 §9.10.13 の 2。分類・承認の検算の読み取りも含む）。
        """
        path = self._readable_file(snapshot_dir, partition_id, read_permit)
        return _read_bars(path, partition_id.series)

    def _readable_file(
        self,
        snapshot_dir: str,
        partition_id: PartitionId,
        read_permit: QualityReadPermit | FinalReadGrant | None = None,
    ) -> Path:
        """読んでよいことを確かめてから、partition のファイルのパスを返す（ファイルは開かない）。"""
        if partition_id.access_class in LEGACY_FROZEN_CLASSES:
            try:
                manifest = self.read_manifest(snapshot_dir)
            except Exception as exc:  # noqa: BLE001 - 期間を確かめられなければ読まない
                raise HoldoutAccessViolation(
                    f"the period of {partition_id} cannot be confirmed from the manifest"
                    f" ({type(exc).__name__}); it is not read (ADR-0038 第8項の 1)"
                ) from exc
            require_not_frozen_legacy(manifest, partition_id)
        require_partition_read_allowed(partition_id, read_permit, snapshot_dir)
        path = self.partition_file(snapshot_dir, partition_id)
        if not path.is_file():
            raise FileNotFoundError(f"partition file not found: {path}")
        return path

    def require_recorded_file(self, snapshot_dir: str, record: PartitionRecord) -> None:
        """partition のファイルの中身が manifest の記録どおりであることを、足に直さずに確かめる。

        保存された列の文字列のまま、本数と内容ダイジェストを計算して比べる（D03 §3.7.1、D67
        第3.1節の 3）。読み取りの許可の検査は `read_partition` と同じ（ファイルを開く前）。
        使えないファイルは `PartitionFileDamaged`、無いファイルは `FileNotFoundError`。
        """
        self._check_recorded(snapshot_dir, record)

    def read_minute_closes(
        self, snapshot_dir: str, records: Iterable[PartitionRecord]
    ) -> MinuteCloses:
        """1 分足の partition から、開始の時刻と終値だけを、渡された順に読む（D67 第3.3節）。

        読みながら `require_recorded_file` と同じ照合を行い、照合の値を計算したのと同じ行から取る。
        許可の検査と、使えないファイルの扱いも同じ。足は作らないので `Bar` の検査は通らないが、
        照合に合う中身は、snapshot を承認するときにその検査を通った物である。
        """
        found = MinuteCloses()
        prices: dict[str, Price] = {}

        def take(frame: pl.DataFrame) -> None:
            starts, ends, closes = (
                frame.get_column(name).to_list() for name in ("bar_start", "bar_end", "close")
            )
            times = {text: UtcTime.parse(text) for text in {*starts, *ends}}
            for start, end, close in zip(starts, ends, closes, strict=True):
                if times[end] - times[start] != ONE_MINUTE:
                    # 終わりの時刻は持たず、開始の 1 分後とする。
                    raise MarketDataValueError(f"the bar {start}..{end} does not last one minute")
                price = prices.get(close)
                if price is None:
                    price = prices[close] = Price(decimal_from_str(close))
                found.append(times[start], price)

        for record in records:
            self._check_recorded(snapshot_dir, record, take)
        return found

    def _check_recorded(
        self,
        snapshot_dir: str,
        record: PartitionRecord,
        take: Callable[[pl.DataFrame], None] | None = None,
    ) -> None:
        """`require_recorded_file` の本体。`take` には、照合した行の表を少しずつ渡す。"""
        path = self._readable_file(snapshot_dir, record.partition_id)
        with _reporting_damage(path):
            count, digest_hex = content_of_rows(_joined_rows(path, take))
            if (count, digest_hex) != (record.bar_count, record.digest.hex):
                raise MarketDataValueError(
                    f"it holds {count} bar(s) hashing to {digest_hex} but the manifest records"
                    f" {record.bar_count} hashing to {record.digest.hex}"
                )

    def bars_on_demand(
        self, snapshot_dir: str, partitions: Iterable[PartitionId]
    ) -> Mapping[PartitionId, tuple[Bar, ...]]:
        """partition の足の対応表。引くたびにファイルから読み、覚えない（D67 第3.1節の 2）。

        使えないファイルを引くと `PartitionFileDamaged`、無いファイルを引くと `FileNotFoundError`。
        """
        return _BarsOnDemand(self, snapshot_dir, tuple(partitions))

    def read_partition_times(
        self, snapshot_dir: str, partition_id: PartitionId, columns: Sequence[str]
    ) -> dict[str, tuple[UtcTime, ...]]:
        """partition の**時刻の列だけ**を読む（D18 §4.2。価格の列は読まない）。

        `columns` は `TIME_COLUMNS` の部分集合でなければならない（それ以外はファイルを開く前に
        拒否する）。読み取りの許可の検査は `read_partition` と同じ（封印の区分の partition は許可が
        無ければ、旧データの 2024 年以降の partition はどの許可でも、ファイルを開く前に止める）。
        値は行の順（書き込みは開始時刻の昇順）のまま返す。足は作らない。
        """
        unknown = sorted(set(columns) - TIME_COLUMNS)
        if unknown or not columns:
            raise MarketDataValueError(
                f"read_partition_times reads only the time columns {sorted(TIME_COLUMNS)};"
                f" got {list(columns)} (D18 §4.2)"
            )
        path = self._readable_file(snapshot_dir, partition_id)
        frame = pl.read_parquet(path, columns=list(columns))
        cache: dict[str, UtcTime] = {}

        def utc(text: str) -> UtcTime:
            value = cache.get(text)
            if value is None:
                value = cache[text] = UtcTime.parse(text)
            return value

        return {
            name: tuple(utc(str(text)) for text in frame.get_column(name).to_list())
            for name in columns
        }

    def partition_file(self, snapshot_dir: str, partition_id: PartitionId) -> Path:
        """partition の Parquet のパス（ファイルは開かない）。"""
        return self._snapshot_path(snapshot_dir) / partition_id.directory / _PARTITION_FILE

    # --- manifest と検査報告 -------------------------------------------------

    def write_manifest(self, snapshot_dir: str, manifest: SnapshotManifest) -> None:
        """`manifest.json` を D03 §3.7.1 の正規順序で書く。"""
        target = self._snapshot_path(snapshot_dir)
        target.mkdir(parents=True, exist_ok=True)
        (target / _MANIFEST_FILE).write_text(_dumps(_manifest_payload(manifest)), encoding="utf-8")

    def read_manifest(self, snapshot_dir: str) -> SnapshotManifest:
        """`manifest.json` を読む（D03 §3.7.1）。

        ファイルに書かれた `snapshot_id` と、読み込んだ内容から**再計算した** `snapshot_id`
        の一致を確かめる。一致しない manifest は、内容が書き換えられたか識別子が改変された
        ものであり、そのまま読めば「別の内容を、記録された識別子の snapshot として」扱って
        しまう。
        """
        path = self._snapshot_path(snapshot_dir) / _MANIFEST_FILE
        if not path.is_file():
            raise FileNotFoundError(f"manifest not found: {path}")
        payload = json.loads(path.read_text(encoding="utf-8"))
        manifest = _manifest_from_payload(payload)

        recorded = str(payload.get("snapshot_id", ""))
        recomputed = str(manifest.snapshot_id())
        if recorded != recomputed:
            raise MarketDataValueError(
                f"{path} records snapshot id {recorded!r} but its content hashes to"
                f" {recomputed}; the manifest has been altered (D03 §3.7.1)"
            )
        return manifest

    def open_readable(self, snapshot_id: str) -> ReadableSnapshot:
        """確定・承認済みの snapshot を読み取り可能な形で開く（D03 §3.7.1 の 2・3）。

        `data/snapshots/<snapshot_id>/manifest.json` を読み、**3者の一致**を確かめる。

        1. ファイルに書かれた `snapshot_id`
        2. 内容から再計算した `snapshot_id`
        3. ディレクトリ名

        同じディレクトリの完全性検査の報告（`integrity_report.json`）も読み、**再計算した
        ダイジェストが manifest の `integrity_report_ref` と一致する**ことを確かめる。報告が
        無い、または内容が書き換えられていれば開けない。確定段階で再実行した snapshot
        （`provisional_report_ref` が `integrity_report_ref` と異なるもの）は、暫定報告
        （`integrity_report_provisional.json`）も同じく読んで照合する（D03 §3.7 v1.7）。

        そのうえで `ReadableSnapshot` を作るので、暫定ディレクトリ（`_pending/`）配下の
        snapshot、承認の無い snapshot、**未分類の警告が残る snapshot** は開けない
        （最後の1つは `ReadableSnapshot` が報告と分類を突き合わせて拒否する）。読み取り
        経路はこの型しか受け取らないため、検査を通らない manifest でビューを作ることは
        できない。
        """
        if PENDING_DIRECTORY in PurePosixPath(snapshot_id).parts:
            raise SnapshotNotApproved(
                f"{snapshot_id!r} is a provisional snapshot; provisional snapshots are never"
                " approved and never readable (D03 §3.7.1 の 1・3)"
            )
        manifest = self.read_manifest(snapshot_id)

        path = self._snapshot_path(snapshot_id) / _INTEGRITY_FILE
        if not path.is_file():
            raise MarketDataValueError(
                f"{path} is missing; a readable snapshot carries the integrity report its"
                " manifest refers to (D03 §3.7・§3.7.1)"
            )
        report = self.read_integrity_report(snapshot_id)
        recomputed = integrity_report_digest_hex(report)
        if recomputed != manifest.integrity_report_ref.hex:
            raise MarketDataValueError(
                f"{path} does not match the digest recorded in the manifest"
                f" ({manifest.integrity_report_ref.hex}); the report has been altered"
                " (D03 §3.7.1)"
            )
        provisional = self.read_provisional_report_for(snapshot_id, manifest)
        return ReadableSnapshot(
            manifest=manifest,
            directory_name=snapshot_id,
            report=report,
            provisional_report=provisional,
        )

    def read_provisional_report_for(
        self, snapshot_dir: str, manifest: SnapshotManifest
    ) -> IntegrityReport | None:
        """manifest が別の暫定報告を記録していれば、それを読んで照合して返す。

        暫定報告と最終報告が同じ snapshot（再実行しなかったもの）では `None` を返す。
        記録しているのにファイルが無い、または内容が記録と食い違う場合は失敗する。
        """
        recorded = manifest.provisional_report_ref
        if recorded is None or recorded == manifest.integrity_report_ref:
            return None
        path = self._snapshot_path(snapshot_dir) / _PROVISIONAL_INTEGRITY_FILE
        if not path.is_file():
            raise MarketDataValueError(
                f"{path} is missing; this snapshot was re-run during classification and its"
                " manifest refers to the provisional report (D03 §3.7・§4 の 9)"
            )
        report = _report_from_payload(json.loads(path.read_text(encoding="utf-8")))
        if integrity_report_digest_hex(report) != recorded.hex:
            raise MarketDataValueError(
                f"{path} does not match the digest recorded in the manifest ({recorded.hex});"
                " the provisional report has been altered (D03 §3.7.1)"
            )
        return report

    def write_integrity_report(self, snapshot_dir: str, report: IntegrityReport) -> str:
        """検査の報告を書き出し、内容のダイジェストを返す。

        正規化表現とダイジェストは application が持つ（`report_digest`）。書く文字列と
        ダイジェストの対象が同じなので、ファイルの内容と manifest の記録が食い違わない
        （D03 §3.7.1）。
        """
        target = self._snapshot_path(snapshot_dir)
        target.mkdir(parents=True, exist_ok=True)
        text = integrity_report_text(report)
        (target / _INTEGRITY_FILE).write_text(text, encoding="utf-8")
        return integrity_report_digest_hex(report)

    def write_provisional_report(self, snapshot_dir: str, report: IntegrityReport) -> str:
        """暫定段階の検査報告を `integrity_report_provisional.json` に書く（D03 §3.7 v1.7）。

        確定段階で 5〜7 を再実行し、最終報告と異なる場合に、人間が分類の根拠にした報告を
        確定 snapshot に残す。再実行で消えた警告に対する分類の根拠を、別のクローンでも
        検証できるようにするためである（ADR-0013 改訂で git 管理）。
        """
        target = self._snapshot_path(snapshot_dir)
        target.mkdir(parents=True, exist_ok=True)
        (target / _PROVISIONAL_INTEGRITY_FILE).write_text(
            integrity_report_text(report), encoding="utf-8"
        )
        return integrity_report_digest_hex(report)

    def read_integrity_report(self, snapshot_dir: str) -> IntegrityReport:
        """検査の報告を読む。"""
        path = self._snapshot_path(snapshot_dir) / _INTEGRITY_FILE
        if not path.is_file():
            raise FileNotFoundError(f"integrity report not found: {path}")
        return _report_from_payload(json.loads(path.read_text(encoding="utf-8")))

    # --- 閲覧記録（ADR-0014）------------------------------------------------

    def append_access_log(self, snapshot_dir: str, entry: Mapping[str, str]) -> None:
        """閲覧記録を `access_log.jsonl` へ1行追記する（ADR-0014）。

        追記専用。既存の行は読み書きしない。`entry` は
        `application.access_log.serialize_entry()` が作る文字列の mapping。
        """
        target = self._snapshot_path(snapshot_dir)
        target.mkdir(parents=True, exist_ok=True)
        line = json.dumps(dict(entry), ensure_ascii=False, sort_keys=True)
        with (target / "access_log.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def read_access_log(self, snapshot_dir: str) -> Sequence[Mapping[str, str]]:
        """`access_log.jsonl` の全行を追記順に読む。"""
        path = self._snapshot_path(snapshot_dir) / "access_log.jsonl"
        if not path.is_file():
            return ()
        entries: list[Mapping[str, str]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entries.append({key: str(value) for key, value in json.loads(line).items()})
        return tuple(entries)


class _BarsOnDemand(Mapping[PartitionId, tuple[Bar, ...]]):
    """`ParquetSnapshotStore.bars_on_demand` が返す対応表。

    dataclass にしない。対応表でもレコードでもある型は、記録の書き方が 1 つに決まらない。
    """

    __slots__ = ("_partitions", "_snapshot_dir", "_store")

    def __init__(
        self, store: ParquetSnapshotStore, snapshot_dir: str, partitions: tuple[PartitionId, ...]
    ) -> None:
        self._store = store
        self._snapshot_dir = snapshot_dir
        self._partitions = partitions

    def __getitem__(self, partition_id: PartitionId) -> tuple[Bar, ...]:
        if partition_id not in self._partitions:
            raise KeyError(partition_id)
        path = self._store._readable_file(self._snapshot_dir, partition_id)
        with _reporting_damage(path):
            return _read_bars(path, partition_id.series)

    def __iter__(self) -> Iterator[PartitionId]:
        return iter(self._partitions)

    def __len__(self) -> int:
        return len(self._partitions)
