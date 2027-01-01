"""最終検証の run が、後継の版の封印の部分を読む口（D50 第6.3節の P13・B5・B7。実装 PR 8）。

封印の部分の系列のファイルを開くのは、この 2 つだけ:

- `series_files_problem`: 最終検証の計画の段（封印を開く前）に、run が読む予定の通貨と週のファイルだ
  けの有無とハッシュを照らす。**中身を解釈せず、合否だけを使う**（ADR-0046 第2項の 7 の 2026-12-28
  の注記）。
- `load_final_spread_table`: 関所の最終評価の許可（`FinalReadGrant`）の下で、許可の並びの執行の通貨
  の週のファイルだけを読み、その場でマスに集計する。並びに無い週・別の通貨・換算用にだけ読む
  partitionの週のファイルは開かない。許可が無ければ何も開かずに拒む。

後継の版の記録（`manifest.json`）だけを読む口（`read_successor_record`）は、どちらのファイルも開かない。

形はスワップ（`swap_table_store` の `final_successor_problems`・`load_final_swap_table`）と同じ。理
由の文には、通貨・週・日付・値・件数を書かない（第6.3.1節の B4）。

封印の部分のフォルダ `sealed/` がリンクのときは、リンクを解いた先が、暗号化したディスクイメージの開
く場所（`image_mount`。呼び手が設定から渡す）の下のときだけ読む（D71-8 = A、D71 第3.12節の 4）。
`image_mount` が `None`・ほかの場所を指すリンク・`sealed/` の中のリンクは断る。
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path, PurePosixPath

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.adapters.spread_table_store import (
    _identity,
    _manifest,
    _Refused,
    _require_approval,
    load_spread_table,
)
from odyssey_fx.marketdata.adapters.swap_table_store import granted_swap_partitions
from odyssey_fx.marketdata.domain.access import sealed_partition_period
from odyssey_fx.marketdata.domain.errors import HoldoutAccessViolation, SealedSpreadStop
from odyssey_fx.marketdata.domain.final_grant import FinalReadGrant, GrantedRead
from odyssey_fx.marketdata.domain.snapshot import PartitionId
from odyssey_fx.marketdata.domain.spread_sealed import (
    SEALED_DIRECTORY,
    IngestedSpreadPart,
    spread_sealed_part_of,
)
from odyssey_fx.marketdata.domain.spread_sealed_series import cell_values, series_rows
from odyssey_fx.marketdata.domain.spread_table import (
    SealedSpreadCells,
    SpreadTable,
    SpreadTableRef,
    SpreadTableUnavailable,
)

__all__ = [
    "SpreadWeekKey",
    "granted_spread_weeks",
    "load_final_spread_table",
    "read_successor_record",
    "series_files_problem",
]

#: 系列のファイルの鍵（通貨ペア・区分・週の始まり `YYYYMMDDTHHMMZ`）。スワップの封印の部分と同じ。
type SpreadWeekKey = tuple[str, str, str]


def granted_spread_weeks(
    reads: Iterable[GrantedRead], symbol: str, *, exclude: Iterable[PartitionId] = ()
) -> tuple[SpreadWeekKey, ...]:
    """並びの執行の通貨の週（換算用にだけ読む partition を除く。週の順）。"""
    return tuple(
        sorted(granted_swap_partitions(reads, symbol, exclude=exclude), key=lambda key: key[2])
    )


def read_successor_record(tables_root: Path, ref: SpreadTableRef) -> IngestedSpreadPart:
    """承認済みの後継の版の記録（`manifest.json`）だけを読み、封印の部分の記録を返す。

    識別子・研究期間の部分のダイジェスト（`ref`）・承認を確かめる。値の表も系列も開かない。使えなけれ
    ば `SealedSpreadStop`（最終検証の計画の段と、候補を固定する前の検査。実装 PR 8）。
    """
    try:
        manifest = _manifest(Path(tables_root) / ref.version_id, ref)
        identity = _identity(manifest, ref)
        _require_approval(manifest.get("approval"), ref)
        part = spread_sealed_part_of(identity)
    except _Refused as refused:
        raise SealedSpreadStop(str(refused)) from None
    except (OSError, KernelValueError, ValueError, TypeError) as error:
        raise SealedSpreadStop(
            f"the record of the successor version cannot be read ({type(error).__name__})"
        ) from None
    if part is None:
        raise SealedSpreadStop("the version has no ingested sealed part; it is not a successor")
    return part


def _sealed_folder(directory: Path, image_mount: Path | None) -> Path:
    """封印の部分のフォルダの、リンクを解いたパス（読んではいけないリンクなら例外。D71-8 = A）。"""
    folder = directory / SEALED_DIRECTORY
    try:
        if not folder.is_symlink():
            return folder.resolve()
        if image_mount is None:
            raise SealedSpreadStop("the folder of the sealed part is a symbolic link")
        target = folder.resolve()
        if image_mount.is_symlink() or image_mount.resolve() not in target.parents:
            raise SealedSpreadStop(
                "the folder of the sealed part is a symbolic link to a place outside the encrypted"
                " disk image"
            )
        if not target.is_dir():
            raise SealedSpreadStop(
                "the folder of the sealed part is in the encrypted disk image, which is not open;"
                " open the image and run the command again"
            )
    except (OSError, RuntimeError) as error:  # 循環するリンクは RuntimeError
        raise SealedSpreadStop(
            f"the folder of the sealed part cannot be resolved ({type(error).__name__})"
        ) from None
    return target


def _read_series(
    directory: Path,
    part: IngestedSpreadPart,
    weeks: Iterable[SpreadWeekKey],
    image_mount: Path | None,
) -> list[bytes]:
    """`weeks` のファイルだけを、記録のハッシュと照らして読む（合わなければ例外）。"""
    recorded = {(item.symbol, item.access_class, item.week_start): item for item in part.files}
    out: list[bytes] = []
    folder = _sealed_folder(directory, image_mount)
    for key in weeks:
        entry = recorded.get(key)
        if entry is None:
            raise SealedSpreadStop("the record of the sealed part lacks a file the run reads")
        path = directory / entry.relative_path
        inner = PurePosixPath(entry.relative_path).relative_to(SEALED_DIRECTORY)
        try:
            if path.parent.resolve() != (folder / inner).parent:
                raise SealedSpreadStop("a folder inside the sealed part is a symbolic link")
            data = b"" if path.is_symlink() else path.read_bytes()
        except (OSError, RuntimeError) as error:
            raise SealedSpreadStop(
                f"a series file the run reads cannot be read ({type(error).__name__})"
            ) from None
        if hashlib.sha256(data).hexdigest() != entry.sha256:
            raise SealedSpreadStop("a series file the run reads does not match the record")
        out.append(data)
    return out


def series_files_problem(
    directory: Path,
    part: IngestedSpreadPart,
    weeks: Iterable[SpreadWeekKey],
    *,
    image_mount: Path | None = None,
) -> str | None:
    """run が読む予定のファイルの有無とハッシュ（合えば `None`。中身は解釈しない）。"""
    try:
        _read_series(Path(directory), part, weeks, image_mount)
    except SealedSpreadStop as stopped:
        return str(stopped)
    return None


def load_final_spread_table(
    tables_root: Path,
    ref: SpreadTableRef,
    grant: FinalReadGrant | None,
    *,
    symbol: str,
    point: Decimal,
    exclude: Iterable[PartitionId] = (),
    image_mount: Path | None = None,
) -> SpreadTable | SpreadTableUnavailable:
    """最終検証の run の表（研究期間の部分 ＋ 許可の週から集計した封印の期間の部分）。

    研究期間の部分は、後継の版の `table.csv` から研究の run と同じ口・同じ検査で読む。`point` は執
    行の通貨の価格の刻み（表の値の桁を決める）。
    """
    if not isinstance(grant, FinalReadGrant):
        raise HoldoutAccessViolation(
            "the sealed spread series are read only under the final-evaluation grant; nothing was"
            " opened (D50 §6.3.1 B5)"
        )
    research = load_spread_table(tables_root, ref)
    if isinstance(research, SpreadTableUnavailable):
        return research
    try:
        weeks = granted_spread_weeks(grant.reads, symbol, exclude=exclude)
        if not weeks or symbol not in research.partitions:
            raise SealedSpreadStop("the grant reads no week of a currency pair of the table")
        part = read_successor_record(tables_root, ref)
        files = _read_series(Path(tables_root) / ref.version_id, part, weeks, image_mount)
        cells = cell_values(
            (series_rows(data) for data in files),
            kind_set=research.partitions[symbol].kind_set,
            point=point,
        )
        return replace(
            research, sealed=SealedSpreadCells(symbol=symbol, period=_period(weeks), values=cells)
        )
    except SealedSpreadStop as stopped:
        return SpreadTableUnavailable(ref=ref, cause=str(stopped))
    except KernelValueError as error:
        # 中身を読んだ後の例外の文は、値を含みうるので種類だけにする。
        return SpreadTableUnavailable(
            ref=ref, cause=f"the sealed part is malformed ({type(error).__name__})"
        )


def _period(weeks: tuple[SpreadWeekKey, ...]) -> Interval:
    """つながった週の区間（間が空いていれば止める）。"""
    periods = [
        sealed_partition_period(
            UtcTime(datetime.strptime(key[2], "%Y%m%dT%H%MZ").replace(tzinfo=UTC))
        )
        for key in weeks
    ]
    if any(left.end != right.start for left, right in zip(periods, periods[1:], strict=False)):
        raise SealedSpreadStop("the granted weeks are not consecutive")
    return Interval(start=periods[0].start, end=periods[-1].end)
