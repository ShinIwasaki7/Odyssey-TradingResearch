"""イメージに入れる物の一覧を、**ファイルの中身を開かずに**決める（D71 第3.12節の 2、仮決定 27）。

名前は `/` 区切りで書く: リポジトリの中は `data/…`、ホームの下は `home/…`。イメージの中でも、同じ
名前の場所に置く（`<開く場所>/data/…`、`<開く場所>/home/…`）。

決め方:

1. D71 第3.12節の表の物は、全部入れる。
2. ほかの `data/` の下の物は、2024 年以降を含まないと、名前か git で管理する記録で確かめられた
   物だけを残す。確かめられない物は入れる（迷ったら入れる側）。
3. ふだんの研究の流れが読む保存先（研究期間の区分・値の版と表の版の直下）に、確かめられない物が
   あれば、入れずに「止める」の一覧に載せる（人間に知らせる）。

リンクは、git で管理するファイルを含まないフォルダごとに張る（snapshot は区分のフォルダごと）。
ファイルを 1 つずつ入れる物と、`data/raw/market/` の下は、リンクを張らない（旧データの受入れと補充の
コードがリンクを拒む。どちらも凍結している）。

読む git で管理する記録は、スワップの値の版の `manifest.json`（値を含まない）だけ。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Final

from odyssey_fx.marketdata.domain.access import PROTECTED_CLASSES, AccessClass

__all__ = [
    "IGNORED_NAMES",
    "Link",
    "Plan",
    "SealedImageError",
    "Unit",
    "checked_name",
    "committed_file",
    "local_path",
    "scan",
    "tracked_files",
    "unit_for",
]

#: 写さない・数えないファイル（macOS のフォルダの表示の記録。データではない）。
IGNORED_NAMES: Final = frozenset({".DS_Store"})
#: ホームの下の物の名前の頭。
HOME_PREFIX: Final = "home/"
#: リポジトリの外で入れるフォルダ（幅の表の作業の出力。D71 第3.12節の表）。
HOME_FOLDERS: Final = ("odyssey_d50_spread",)
#: 表に挙がっている `data/raw/` の下のフォルダと理由。
SEALED_RAW: Final = {
    "oanda_mt5_sealed": "封印の取得の原ファイル",
    "oanda_swap": "スワップの原ファイル（2024 年以降を含む）",
    "oanda": "2024 年以降を含みうる旧データの CSV",
    "histdata": "2024 年以降を含みうる旧データの CSV",
}
#: まとめて 1 つのリンクにしないフォルダ（研究が読む物か、リンクを拒む物が隣にある）。
_NOT_ONE_LINK: Final = frozenset(
    {
        "data",
        "data/raw",
        "data/raw/market",
        "data/raw/market/refill",
        "data/raw/oanda_mt5",
        "data/snapshots",
        "data/spread_tables",
        "data/swap_tables",
    }
)
#: リンクを張らない保存先（旧データの受入れと補充のコードがリンクを拒む）。
_NO_LINK: Final = "data/raw/market"
#: 研究期間の取得と確かめられている取得の日（D03 第15節。要求は 2024-01-01 より前だけ）。
_RESEARCH_FETCHES: Final = frozenset({"2026-10-16"})
_RESEARCH_LAST_DAY: Final = date(2023, 12, 31)
_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_MONTH_FILE: Final = re.compile(r"([A-Z]{6})_(\d{4})-(0[1-9]|1[0-2])_m1\.csv\.gz")
_PROTECTED: Final = frozenset(item.value for item in PROTECTED_CLASSES)
_UNCONFIRMED: Final = "2024 年以降を含まないと、名前か git で管理する記録で確かめられない"


class SealedImageError(Exception):
    """ツールを止める誤り（前提が違う・合わない・読めない）。"""


@dataclass(frozen=True, slots=True, order=True)
class Unit:
    """イメージに入れる 1 まとまり（フォルダか、1 つのファイル）。"""

    name: str
    folder: bool
    #: 元の場所をリンクにするか。
    linked: bool
    reason: str


@dataclass(frozen=True, slots=True, order=True)
class Link:
    """もう張ってあるシンボリックリンク。"""

    name: str
    target: str


@dataclass(slots=True)
class Plan:
    """一覧（入れる物・残す物と理由・もう張ってあるリンク・止める物と理由）。"""

    units: list[Unit] = field(default_factory=list)
    kept: list[tuple[str, str]] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    stops: list[tuple[str, str]] = field(default_factory=list)


def checked_name(name: str) -> PurePosixPath:
    """`data/…` か `home/…` の形の名前（外へ出る形は断る）。"""
    parts = name.split("/")
    if len(parts) < 2 or parts[0] not in ("data", "home"):
        raise SealedImageError(f"data/ か home/ で始まる名前でない: {name!r}")
    if any(part in ("", ".", "..") for part in parts):
        raise SealedImageError(f"相対の名前として扱えない: {name!r}")
    return PurePosixPath(name)


def local_path(name: str, *, repo: Path, home: Path) -> Path:
    """名前が指す、手元の元の場所。"""
    parts = checked_name(name).parts
    return home.joinpath(*parts[1:]) if parts[0] == "home" else repo.joinpath(*parts)


def tracked_files(repo: Path) -> frozenset[str]:
    """git で管理している `data/` の下のファイル（リポジトリのルートディレクトリからの名前）。"""
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), "ls-files", "-z", "--", "data"],
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise SealedImageError(
            f"git で管理するファイルの一覧を読めない（{type(error).__name__}）: {repo}"
        ) from error
    return frozenset(item for item in done.stdout.decode("utf-8").split("\0") if item)


def committed_file(repo: Path, name: str) -> bytes | None:
    """今のコミット（`HEAD`）に入っているファイルの中身（無ければ `None`）。"""
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), "show", f"HEAD:{name}"], check=False, capture_output=True
        )
    except OSError as error:
        raise SealedImageError(f"git を実行できない（{type(error).__name__}）") from error
    return done.stdout if done.returncode == 0 else None


def _folder_unit(parts: tuple[str, ...]) -> Unit | None:
    """表に挙がっているフォルダなら、そのまとまり（名前だけで決まる）。"""
    name = "/".join(parts)
    if len(parts) == 3 and parts[:2] == ("data", "raw") and parts[2] in SEALED_RAW:
        return Unit(name, folder=True, linked=True, reason=SEALED_RAW[parts[2]])
    if len(parts) == 4 and parts[1] in ("spread_tables", "swap_tables") and parts[3] == "sealed":
        what = "幅の表" if parts[1] == "spread_tables" else "スワップの値"
        return Unit(name, folder=True, linked=True, reason=f"{what}の封印の部分")
    if parts[:2] == ("data", "snapshots"):
        offset = 4 if len(parts) > 2 and parts[2] == "_pending" else 3
        if len(parts) == offset + 2 and parts[-1] in _PROTECTED:
            return Unit(name, folder=True, linked=True, reason=f"snapshot の区分 {parts[-1]}")
    return None


def unit_for(name: str) -> Unit:
    """ファイルの名前から、入れるまとまりを決める（S3 から下ろした物。手元には元が無い）。"""
    parts = checked_name(name).parts
    if parts[0] == "home" and len(parts) > 2 and parts[1] in HOME_FOLDERS:
        return _home_unit(parts[1])
    for length in range(3, len(parts)):
        found = _folder_unit(parts[:length])
        if found is not None:
            return found
    return Unit(name, folder=False, linked=False, reason="S3 にだけあった物")


def _home_unit(folder: str) -> Unit:
    return Unit(f"{HOME_PREFIX}{folder}", folder=True, linked=True, reason="幅の表の作業の出力")


def scan(*, repo: Path, home: Path, tracked: Collection[str]) -> Plan:
    """手元の `data/` と、ホームの決まったフォルダから、一覧を作る（名前と種類だけを見る）。"""
    plan = Plan()
    root = repo / "data"
    if root.is_symlink() or not root.is_dir():
        raise SealedImageError(f"data/ がフォルダでない: {root}")
    _Scanner(repo=repo, tracked=frozenset(tracked), plan=plan).visit(("data",))
    for folder in HOME_FOLDERS:
        unit = _home_unit(folder)
        path = home / folder
        if path.is_symlink():
            plan.links.append(Link(unit.name, os.readlink(path)))
        elif path.is_dir():
            plan.units.append(unit)
        elif path.exists():
            plan.stops.append((unit.name, "フォルダでない"))
    plan.units.sort()
    plan.kept.sort()
    plan.links.sort()
    plan.stops.sort()
    return plan


@dataclass(slots=True)
class _Scanner:
    repo: Path
    tracked: frozenset[str]
    plan: Plan

    def visit(self, parts: tuple[str, ...]) -> bool:
        """フォルダ 1 つを見る。中が全部「確かめられない物」か空なら `True`（親がまとめられる）。"""
        name = "/".join(parts)
        fixed = _folder_unit(parts)
        if fixed is not None:
            held = [item for item in self.tracked if item.startswith(f"{name}/")]
            if held:
                self.plan.stops.append((name, "入れるフォルダに、git で管理するファイルがある"))
            else:
                self.plan.units.append(fixed)
            return False
        kept = _kept_folder(parts)
        if kept is not None:
            self.plan.kept.append((name, kept))
            return False
        if stop := _unknown_folder(parts):
            self.plan.stops.append((name, stop))
            return False
        found: list[Unit] = []
        whole = True
        try:
            entries = sorted(os.scandir(self.repo / name), key=lambda entry: entry.name)
        except OSError as error:
            raise SealedImageError(f"フォルダを読めない: {name}: {error.strerror}") from error
        for entry in entries:
            child = (*parts, entry.name)
            if entry.name in IGNORED_NAMES:
                continue
            if entry.is_symlink():
                self.plan.links.append(Link("/".join(child), os.readlink(entry.path)))
                whole = False
            elif entry.is_dir(follow_symlinks=False):
                before = len(self.plan.units)
                if self.visit(child):
                    found.extend(self.plan.units[before:])
                    del self.plan.units[before:]
                else:
                    whole = False
            elif entry.is_file(follow_symlinks=False):
                unit = self._file(child)
                if unit is None:
                    whole = False
                else:
                    found.append(unit)
            else:
                self.plan.stops.append(("/".join(child), "ファイルでもフォルダでもない"))
                whole = False
        if whole and name not in _NOT_ONE_LINK:
            if found:
                linked = not name.startswith(f"{_NO_LINK}/")
                self.plan.units.append(Unit(name, folder=True, linked=linked, reason=_UNCONFIRMED))
            return True
        self.plan.units.extend(found)
        return False

    def _file(self, parts: tuple[str, ...]) -> Unit | None:
        """ファイル 1 つ（入れるなら `Unit`。残す・止めるは一覧に書いて `None`）。"""
        name = "/".join(parts)
        if name in self.tracked:
            return None  # git で管理している（値を含まない物だけを管理する。`.gitignore`）
        reason = self._kept_file(parts)
        if reason is not None:
            self.plan.kept.append((name, reason))
            return None
        if _read_by_research(parts):
            self.plan.stops.append((name, f"ふだんの研究が読む保存先にある。{_UNCONFIRMED}"))
            return None
        return Unit(name, folder=False, linked=False, reason=_UNCONFIRMED)

    def _kept_file(self, parts: tuple[str, ...]) -> str | None:
        if parts[:3] == ("data", "raw", "oanda_mt5"):
            return _research_month(parts)
        if len(parts) != 4 or not _HEX64.fullmatch(parts[2]):
            return None
        record = "/".join((*parts[:3], "manifest.json"))
        if parts[1] == "snapshots" and parts[3] == "access_log.jsonl":
            return "閲覧の記録（価格を含まない）"
        if parts[1] == "spread_tables" and parts[3] in ("table.csv", "correction.json"):
            return "研究期間の部分（版の記録を git で管理）" if record in self.tracked else None
        if parts[1] == "swap_tables" and record in self.tracked:
            if parts[3] == "check_report.html":
                return "git で管理する check_report.json と同じ中身（値を含まない）"
            if parts[3] == "table.csv" and _swap_table_is_research(self.repo / record):
                return "表の最後の日が 2023 年以前（版の記録を git で管理）"
        return None


def _kept_folder(parts: tuple[str, ...]) -> str | None:
    """名前だけで研究期間と確かめられるフォルダ。"""
    if parts[:2] == ("data", "snapshots") and parts[-1] == AccessClass.RESEARCH_HISTORY.value:
        offset = 4 if len(parts) > 2 and parts[2] == "_pending" else 3
        if len(parts) == offset + 2:
            return "研究期間の区分"
    return None


def _unknown_folder(parts: tuple[str, ...]) -> str | None:
    """ふだんの研究が読む保存先の中の、知らないフォルダ（止める理由）。"""
    if len(parts) < 3 or not _HEX64.fullmatch(parts[2]):
        return None
    if parts[1] in ("spread_tables", "swap_tables") and len(parts) == 4:
        return "値の版・表の版の中の、知らないフォルダ"
    if parts[1] == "snapshots" and len(parts) == 5:
        return "snapshot の中の、知らない区分のフォルダ"
    return None


def _read_by_research(parts: tuple[str, ...]) -> bool:
    return (
        len(parts) >= 4
        and parts[1] in ("snapshots", "spread_tables", "swap_tables")
        and _HEX64.fullmatch(parts[2]) is not None
    )


def _research_month(parts: tuple[str, ...]) -> str | None:
    """研究期間の取得の月のファイル（名前の年が 2023 以前）と、その取得の記録か。"""
    if len(parts) < 5 or parts[3] not in _RESEARCH_FETCHES:
        return None
    if len(parts) == 5 and parts[4] == "manifest.json":
        return "研究期間の取得の記録"
    match = _MONTH_FILE.fullmatch(parts[5]) if len(parts) == 6 else None
    if match is None or match[1] != parts[4] or int(match[2]) > _RESEARCH_LAST_DAY.year:
        return None
    return "研究期間の取得の月のファイル（名前の年が 2023 以前）"


def _swap_table_is_research(record: Path) -> bool:
    """値の版の記録の、表の最後の日が 2023 年以前か（読めなければ、確かめられない側）。"""
    try:
        table = json.loads(record.read_text(encoding="utf-8"))["table"]
        return table["file"] == "table.csv" and (
            date.fromisoformat(table["last_date"]) <= _RESEARCH_LAST_DAY
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False
