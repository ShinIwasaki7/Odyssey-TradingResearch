"""ディスクの片づけの部品（D32 実装 PR 1。決定 1〜6・10〜19、仮置き 4・6・7・11・17〜23）。

Voyager Research Engine の本体（`runner.py`）が使う、状態を持たない部品だけを置く。

- **保存先**（仮置き 20）: 版ごとに 2 種類。`run:v<版>`（その版の探索の記録にある run の識別子の
  `runs/<run_id>/` の集まり）と `repro:v<版>`（`runs/reproductions/<実験>/v<版>/runs/` と、
  やり直しの出力の `runs/reproductions/<実験>/v<版>/redo-<n>/runs/` の全部。D56 §6.2）。照合の報告
  `reproduction.json` と、再現の保存先の基点にあるほかのものは、どの経路でも消さない（仮置き 22、
  D32 §3.14 の「実装で閉じる 3」）。
- **片づけ済みの記録**（仮置き 20）: カードの状態の `checks.deleted_places`（消し終えた保存先の
  名前）と `checks.kept_places`（守りのために残した保存先・理由・場所）。版の記録
  `checks.deleted_versions` は、その版の 2 種類がどちらも片づけ済みになったときだけ足す写し。
  いまの実装（D32 の前）が書いた `deleted_versions` の版は、2 種類とも片づけ済みとして読む。
- **保存先の調べ**（仮置き 4）: `runs/` から保存先までのどれかがリンク・ディレクトリでないもの、
  保存先の中にリンク・普通でないファイルがあれば丸ごと残す（守り）。保存先が無ければ「無い」。
- **一覧の SHA-256**（仮置き 17）: ファイルを 8 MB ずつ読んで計算する（メモリを決まった大きさに
  抑える）。
- **見込みの大きさ**（決定 12）: 1 試行あたり 4 GB × 試行の数。実行中の重い処理の残り
  （仮置き 7）は、見込み −（起動の時の空き − いまの空き）を 0 から見込みまでに収めたもの。

大きさはすべて 10 進のバイト（1 GB = 1,000,000,000 バイト。仮置き 11）。成績の数値・判定の値は
扱わない。
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Final

__all__ = [
    "BYTES_PER_TRIAL",
    "HASH_CHUNK",
    "KEPT_LINK",
    "KEPT_NO_RECORD",
    "KEPT_REPRO",
    "KEPT_UNREADABLE",
    "PLACE_REPRO",
    "PLACE_RUN",
    "REPRO_KEEP",
    "REPRO_RUNS",
    "Scan",
    "ScanStatus",
    "file_digest",
    "gb",
    "has_search_record",
    "is_run_id",
    "kept_place",
    "mark_deleted",
    "mark_kept",
    "parse_place",
    "place_done",
    "place_name",
    "places_of",
    "redo_number",
    "remaining_bytes",
    "repro_copies",
    "scan_place",
    "sum_sizes",
    "tree_size",
]

#: 起動するものの見込みの大きさ: 1 試行あたり（D32 の決定 12。仮置き 6）。
BYTES_PER_TRIAL: Final = 4 * 1000**3
#: 一覧の SHA-256 を計算するときに 1 回に読む大きさ（仮置き 17）。
HASH_CHUNK: Final = 8 * 1024**2
PLACE_RUN: Final = "run"
PLACE_REPRO: Final = "repro"
#: 再現の保存先の基点で消さないもの（照合の報告。仮置き 22）と、消す保存先の名前。
REPRO_KEEP: Final = "reproduction.json"
REPRO_RUNS: Final = "runs"
#: 再現のやり直しの出力のフォルダ `redo-<n>`（D56 §6.2、仮置き 4・15）。
_REDO: Final = re.compile(r"redo-([1-9][0-9]*)")
#: 守りで残した理由の識別子（仮置き 20）。
KEPT_LINK: Final = "LINK_OR_SPECIAL_FILE"
KEPT_UNREADABLE: Final = "RUN_IDS_UNREADABLE"
#: 版のディレクトリに探索の記録が無い（失敗した版など）か、版のディレクトリが手元に無いので、使った
#: run を見つけられない（D70 §3.1、仮決定 17・20）。
KEPT_NO_RECORD: Final = "NO_SEARCH_RECORD"
#: 再現の結果が一致と記録されていない（不一致・記録なし）ので、再現の出力を残した（D70 §3.1）。
KEPT_REPRO: Final = "REPRO_NOT_MATCHED"
_PLACE: Final = re.compile(r"(run|repro):v([1-9][0-9]*)")
_RUN_ID: Final = re.compile(r"[0-9a-f]{64}")


def is_run_id(name: str) -> bool:
    return _RUN_ID.fullmatch(name) is not None


def has_search_record(version_dir: Path) -> bool:
    """版のディレクトリに探索の記録の表があるか（中身は読まない。評価の口の `run_ids` が読む場所と
    同じ）。フォルダを読めなければ `OSError`。"""
    return any((version_dir / "search").rglob("trial_units.parquet"))


def gb(size: int) -> str:
    """10 進の GB（小数 1 桁。仮置き 11）。"""
    return f"{size / 1000**3:.1f} GB"


# --- 保存先の名前と記録 ---------------------------------------------------------------------


def place_name(kind: str, version: int) -> str:
    return f"{kind}:v{version}"


def parse_place(name: str) -> tuple[str, int] | None:
    found = _PLACE.fullmatch(name)
    if found is None:
        return None
    return found.group(1), int(found.group(2))


def places_of(last_version: int) -> list[str]:
    """片づけの順（版の古い順、同じ版では `run` → `repro`。D32 §3.11）。"""
    return [
        place_name(kind, version)
        for version in range(1, last_version + 1)
        for kind in (PLACE_RUN, PLACE_REPRO)
    ]


def redo_number(name: str) -> int | None:
    """再現のやり直しの出力のフォルダの番号（`redo-<n>` でなければ `None`）。"""
    found = _REDO.fullmatch(name)
    return None if found is None else int(found.group(1))


def repro_copies(origin: Path) -> list[Path]:
    """再現の保存先の基点の、計算の写しの保存先: `runs/` と全部の `redo-<n>/runs/`（番号の順。
    無い保存先も含む。D56 §6.2）。基点を読めなければ `runs/` だけ。"""
    try:
        names = [child.name for child in origin.iterdir()]
    except OSError:
        names = []
    numbers = sorted(number for name in names if (number := redo_number(name)) is not None)
    return [origin / REPRO_RUNS, *(origin / f"redo-{number}" / REPRO_RUNS for number in numbers)]


def _versions(checks: Mapping[str, Any]) -> set[int]:
    found: set[int] = set()
    for item in checks.get("deleted_versions", []) or []:
        try:
            found.add(int(item))
        except (TypeError, ValueError):
            continue
    return found


def kept_place(checks: Mapping[str, Any], place: str) -> dict[str, Any] | None:
    for item in checks.get("kept_places", []) or []:
        if isinstance(item, dict) and item.get("place") == place:
            return item
    return None


def place_done(checks: Mapping[str, Any], place: str) -> bool:
    """片づけ済み（消し終えた・守りで残した・いまの実装が版ごと消した）か。"""
    if place in (checks.get("deleted_places", []) or []):
        return True
    if kept_place(checks, place) is not None:
        return True
    parsed = parse_place(place)
    return parsed is not None and parsed[1] in _versions(checks)


def _sync_versions(checks: dict[str, Any], version: int) -> None:
    if all(place_done(checks, place_name(kind, version)) for kind in (PLACE_RUN, PLACE_REPRO)):
        checks["deleted_versions"] = sorted(_versions(checks) | {version})


def mark_deleted(checks: dict[str, Any], place: str) -> None:
    parsed = parse_place(place)
    if parsed is None:
        raise ValueError(f"保存先の名前でない: {place}")
    done = list(checks.get("deleted_places", []) or [])
    if place not in done:
        done.append(place)
    checks["deleted_places"] = done
    _sync_versions(checks, parsed[1])


def mark_kept(checks: dict[str, Any], place: str, reason: str, paths: Sequence[str]) -> None:
    parsed = parse_place(place)
    if parsed is None:
        raise ValueError(f"保存先の名前でない: {place}")
    kept = [
        item
        for item in checks.get("kept_places", []) or []
        if not (isinstance(item, dict) and item.get("place") == place)
    ]
    kept.append({"place": place, "reason": reason, "paths": sorted(paths)})
    checks["kept_places"] = kept
    _sync_versions(checks, parsed[1])


# --- 保存先の調べ（仮置き 4 の守り） --------------------------------------------------------


class ScanStatus(Enum):
    MISSING = "missing"
    PROTECTED = "protected"
    READY = "ready"


@dataclass(frozen=True, slots=True)
class Scan:
    status: ScanStatus
    files: tuple[Path, ...] = ()


def scan_place(runs: Path, target: Path) -> Scan:
    """消してよい保存先の中のファイル（名前の順）。

    守り（D25 §4.5、決定 147、#201 の後追いの PR）: シンボリックリンクは先を読まず、消さない。
    `runs/` そのもの・`runs/` から保存先までの途中のディレクトリ・保存先そのもの・中のどれか
    1 つでもリンクか、普通のファイルとディレクトリのほか（名前付きパイプなど）なら、その保存先を
    丸ごと残す（`PROTECTED`）。`runs/` の外・`..` を含む保存先も残す。保存先（か途中の
    ディレクトリ）が無いなら `MISSING`（消すものが無い）。
    """
    try:
        relative = target.relative_to(runs)
    except ValueError:
        return Scan(ScanStatus.PROTECTED)
    if not relative.parts or ".." in relative.parts:
        return Scan(ScanStatus.PROTECTED)
    current = runs
    for part in ("", *relative.parts):
        current = current / part if part else current
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            return Scan(ScanStatus.MISSING)
        except OSError:
            return Scan(ScanStatus.PROTECTED)
        if not stat.S_ISDIR(mode):
            return Scan(ScanStatus.PROTECTED)  # リンク・ファイル・普通でないもの
    found: list[Path] = []
    for root, dirs, names in os.walk(target, followlinks=False):
        for name in [*dirs, *names]:
            path = Path(root) / name
            try:
                mode = path.lstat().st_mode
            except OSError:
                return Scan(ScanStatus.PROTECTED)
            if stat.S_ISREG(mode):
                found.append(path)
            elif not stat.S_ISDIR(mode):
                return Scan(ScanStatus.PROTECTED)  # リンク・パイプなど: 丸ごと残す
    return Scan(ScanStatus.READY, tuple(sorted(found)))


def file_digest(path: Path, chunk: int = HASH_CHUNK) -> tuple[int, str]:
    """ファイルの大きさと SHA-256（`chunk` ずつ読む。仮置き 17）。"""
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            size += len(block)
            digest.update(block)
    return size, digest.hexdigest()


def tree_size(path: Path) -> int:
    """保存先の普通のファイルの大きさの合計（`lstat`。リンクの先は数えない。中身は読まない）。"""
    try:
        mode = path.lstat().st_mode
    except OSError:
        return 0
    if stat.S_ISREG(mode):
        return path.lstat().st_size
    if not stat.S_ISDIR(mode):
        return 0
    total = 0
    for root, _, names in os.walk(path, followlinks=False):
        for name in names:
            try:
                info = (Path(root) / name).lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total


def remaining_bytes(estimate: int, free_at_launch: int | None, free_now: int) -> int:
    """実行中の重い処理の残りの見込み（仮置き 7）。起動の時の空きが無い（古い状態）なら見込みの
    全量（安全側）。0 未満は 0、見込みより多くはしない（起動の後に消して空きが増えた分を、残りに
    数えない。本 PR の仮置き P3）。"""
    if free_at_launch is None:
        return estimate
    written = free_at_launch - free_now
    return max(0, min(estimate, estimate - written))


def sum_sizes(items: Iterable[Mapping[str, Any]]) -> int:
    return sum(int(item.get("bytes", 0)) for item in items)
