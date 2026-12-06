"""移す道具の振り分け（D37 §6.3、仮置き 32）。**ファイルの中身を開かない。**

手元のファイル（リポジトリの根からの相対の名前。`/` 区切り）ごとに、研究の置き場のどこへ写すか
（研究の場所か、封印の場所 `sealed/` か）を、**名前・場所・版の manifest の区分だけ**で決める。
決められないものは `sealed/` へ送る（迷ったら固い側。仮置き 32）。

規則（上から順に当て、最初に合ったもの。規則の名前は一覧と報告に書く）:

- `runner-state`: `runs/runner/` の下 → 移さない（実行器の状態。D37 §6.3）。
- `runs`: ほかの `runs/` の下 → 研究の場所の同じ名前。
- `snapshot-meta`: `data/snapshots/<64 桁>/` の直下の manifest・検査の報告・閲覧の記録
  → 研究の場所と、`sealed/` の同じ名前の写し。
- `snapshot-research`: `data/snapshots/<64 桁>/<系列>/RESEARCH_HISTORY/` の下 → 研究の場所。
- `swap-meta`: `data/swap_tables/<64 桁>/` の直下の `manifest.json`・`check_report.json`
  → 研究の場所と `sealed/` の写し。
- `swap-table-research`: 同じ版の `table.csv` で、版の manifest の表の最後の日が
  2023-12-31 以前 → 研究の場所。
- `raw-mt5-research`: 研究期間の取得 `data/raw/oanda_mt5/2026-10-16/` の月のファイル
  （名前の年が 2023 以前）と、その取得の `manifest.json` → 研究の場所。
- `default-sealed`: `data/` の下のほかすべて（snapshot のほかの区分・暫定の snapshot・
  スワップの版の `sealed/`・旧データの CSV・封印の取得・知らない名前）→ `sealed/`。

`data/` と `runs/` の外は扱わない（`ClassifyError`）。

スワップの版の `table.csv` だけは、版の manifest（版管理の中にあり、値を含まない）の
`table.last_date` と `table.file` を見て決める（D37 §6.3 の「版の manifest」。manifest が無い・
読めない・形が違う・日付が 2024 年以降なら `sealed/`）。価格や値のファイルは開かない。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Final

__all__ = [
    "RESEARCH",
    "RESEARCH_MT5_FETCHES",
    "SEALED",
    "SEALED_PREFIX",
    "ClassifyError",
    "Route",
    "Skip",
    "classify",
    "local_file",
    "swap_table_reader",
    "validate_relative",
]

#: 研究の場所（研究の置き場の `data/`・`runs/`）。
RESEARCH: Final = "research"
#: 封印の場所（研究の置き場の `sealed/`。D37 §4.3・§4.4）。
SEALED: Final = "sealed"
#: 封印の場所の物の名前の頭。
SEALED_PREFIX: Final = "sealed/"

#: 研究期間の区分のディレクトリの名前（`AccessClass.RESEARCH_HISTORY` の値。D03 §3.8）。
RESEARCH_CLASS: Final = "RESEARCH_HISTORY"
#: snapshot の直下で研究の場所へ写す物（版管理されている。価格を含まない。`.gitignore`）。
SNAPSHOT_META_FILES: Final = frozenset(
    {
        "manifest.json",
        "integrity_report.json",
        "integrity_report_provisional.json",
        "access_log.jsonl",
    }
)
#: スワップの版の直下で研究の場所へ写す物（版管理されている。値を含まない。`.gitignore`）。
SWAP_META_FILES: Final = frozenset({"manifest.json", "check_report.json"})
#: スワップの版の研究期間の表（研究の run が読むのはこれだけ。`swap_table_store.py`）。
SWAP_TABLE_FILE: Final = "table.csv"
#: 研究期間の最後の日（`swap_table.RESEARCH_PART_END` と同じ値）。
RESEARCH_LAST_DATE: Final = date(2023, 12, 31)
#: 研究期間の最後の年。
RESEARCH_LAST_YEAR: Final = 2023
#: 研究期間の取得と確かめられている OANDA MT5 の取得の日（D03 §15・D17 の事実の表: 要求は
#: API の時刻で 2017-01-01〜2024-01-01（排他）、8 通貨 × 84 か月の月のファイル）。
RESEARCH_MT5_FETCHES: Final = frozenset({"2026-10-16"})

_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_MT5_MONTH_FILE: Final = re.compile(
    r"(?P<symbol>[A-Z]{6})_(?P<year>\d{4})-(?P<month>\d{2})_m1\.csv\.gz"
)


class ClassifyError(ValueError):
    """振り分けられない名前（`data/`・`runs/` の外、形の誤り）。"""


@dataclass(frozen=True, slots=True)
class Route:
    """1 つの置き先（場所・研究の置き場の物の名前・当てた規則）。"""

    area: str
    key: str
    rule: str


@dataclass(frozen=True, slots=True)
class Skip:
    """移さないもの（理由つき）。"""

    rule: str
    reason: str


#: スワップの版の識別子を受け取り、その版の `table.csv` が研究期間だけと manifest で確かめられるか。
SwapTableReader = Callable[[str], bool]


def validate_relative(name: str) -> tuple[str, ...]:
    """リポジトリの根からの相対の名前を部分に分ける（空・絶対・`.`・`..` は `ClassifyError`）。"""
    parts = tuple(name.split("/"))
    if not name or name.startswith("/") or any(part in ("", ".", "..") for part in parts):
        raise ClassifyError(f"相対の名前として扱えない: {name!r}")
    return parts


def local_file(root: Path, name: str) -> Path:
    """相対の名前を `root` の下の手元のパスにする。"""
    return Path(root).joinpath(*validate_relative(name))


def swap_table_reader(root: Path) -> SwapTableReader:
    """手元の `data/swap_tables/<版>/manifest.json`（値を含まない）を読む判定の関数。"""

    def research_only(version: str) -> bool:
        manifest = local_file(root, f"data/swap_tables/{version}/manifest.json")
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return False
        return _swap_manifest_research_only(payload)

    return research_only


def _swap_manifest_research_only(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    table = payload.get("table")
    if not isinstance(table, dict) or table.get("file") != SWAP_TABLE_FILE:
        return False
    last = table.get("last_date")
    if not isinstance(last, str):
        return False
    try:
        return date.fromisoformat(last) <= RESEARCH_LAST_DATE
    except ValueError:
        return False


def _sealed(name: str, rule: str = "default-sealed") -> tuple[Route, ...]:
    return (Route(SEALED, SEALED_PREFIX + name, rule),)


def _both(name: str, rule: str) -> tuple[Route, ...]:
    return (Route(RESEARCH, name, rule), Route(SEALED, SEALED_PREFIX + name, rule))


def classify(name: str, *, swap_table: SwapTableReader) -> tuple[Route, ...] | Skip:
    """1 つのファイルの置き先（1 つか 2 つ）か、移さない理由を返す。中身は開かない。"""
    parts = validate_relative(name)
    top = parts[0]
    if top == "runs":
        if len(parts) < 2:
            raise ClassifyError(f"runs/ の下のファイルでない: {name!r}")
        if parts[1] == "runner":
            return Skip("runner-state", "実行器の状態（移さない。D37 §6.3）")
        return (Route(RESEARCH, name, "runs"),)
    if top != "data" or len(parts) < 2:
        raise ClassifyError(f"data/ と runs/ の外は扱わない: {name!r}")
    if parts[1] == "snapshots":
        return _snapshot(name, parts)
    if parts[1] == "swap_tables":
        return _swap(name, parts, swap_table)
    if parts[1] == "raw":
        return _raw(name, parts)
    return _sealed(name)


def _snapshot(name: str, parts: tuple[str, ...]) -> tuple[Route, ...]:
    # data/snapshots/<id>/<file> か data/snapshots/<id>/<系列>/<区分>/...
    if len(parts) < 4 or not _HEX64.fullmatch(parts[2]):
        return _sealed(name)
    if len(parts) == 4:
        if parts[3] in SNAPSHOT_META_FILES:
            return _both(name, "snapshot-meta")
        return _sealed(name)
    if len(parts) >= 6 and parts[4] == RESEARCH_CLASS and not parts[3].startswith("."):
        return (Route(RESEARCH, name, "snapshot-research"),)
    return _sealed(name)


def _swap(name: str, parts: tuple[str, ...], swap_table: SwapTableReader) -> tuple[Route, ...]:
    # data/swap_tables/<id>/<file>。<id>/sealed/... とほかの名前は sealed/。
    if len(parts) != 4 or not _HEX64.fullmatch(parts[2]):
        return _sealed(name)
    if parts[3] in SWAP_META_FILES:
        return _both(name, "swap-meta")
    if parts[3] == SWAP_TABLE_FILE and swap_table(parts[2]):
        return (Route(RESEARCH, name, "swap-table-research"),)
    return _sealed(name)


def _raw(name: str, parts: tuple[str, ...]) -> tuple[Route, ...]:
    # data/raw/oanda_mt5/<取得の日>/ の manifest.json と <通貨>/<通貨>_<YYYY-MM>_m1.csv.gz だけ。
    if len(parts) < 5 or parts[2] != "oanda_mt5" or parts[3] not in RESEARCH_MT5_FETCHES:
        return _sealed(name)
    if len(parts) == 5 and parts[4] == "manifest.json":
        return (Route(RESEARCH, name, "raw-mt5-research"),)
    if len(parts) == 6:
        match = _MT5_MONTH_FILE.fullmatch(parts[5])
        if (
            match is not None
            and match.group("symbol") == parts[4]
            and 1 <= int(match.group("month")) <= 12
            and int(match.group("year")) <= RESEARCH_LAST_YEAR
        ):
            return (Route(RESEARCH, name, "raw-mt5-research"),)
    return _sealed(name)
