"""`data/` のファイルを写してよいかの見分け（D71 第3.6節の 4・第3.12節の 2、仮決定 27）。

**名前と、git で管理する記録（値を含まない manifest）だけで決める。中身は開かない。**

- `COPY`: 研究期間だけと、名前か記録で確かめられた物。写す。
- `SEALED`: D71 第3.12節の表の形の物。暗号化したイメージに入れて運ぶので、写さない。
- `UNDECIDED`: どちらとも確かめられない物。写さずに、一覧に出す（2024 年以降の値を含みうる物が、
  暗号化されずにマシンの間を渡らないように、知らない名前は写さない側に倒す）。
- `JUNK`: 作り直される物（`.DS_Store`）。

研究期間の取得の見分けは、S3 への移行のときの規則（`tools/cloud/migration/classify.py`）と同じ形に
した。そのモジュールは AWS のコードと一緒に取り除く予定（D71 第3.11節）なので、import しない。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import Any, Final

from odyssey_fx.marketdata.domain.spread_table import SEALED_NOT_INGESTED

__all__ = [
    "SEALED_NAMES",
    "Kind",
    "Records",
    "classify_data",
    "has_sealed_name",
    "is_moved_without_link",
]


class Kind(Enum):
    COPY = "写す"
    SEALED = "封印のイメージに入れて運ぶ"
    UNDECIDED = "2024 年以降を含まないと確かめられない"
    JUNK = "作り直される"


#: 封印の区分のフォルダの名前（D71 第3.12節の表。大文字小文字を区別せずに比べる）。
SEALED_NAMES: Final = frozenset(
    {
        "sealed",
        "holdout_since_2024",
        "forward_holdout",
        "legacy_holdout",
        "quarantined_unassigned",
    }
)
_SEALED_RAW: Final = frozenset({"oanda_mt5_sealed", "oanda_swap", "oanda", "histdata"})
_SNAPSHOT_META: Final = frozenset(
    {
        "manifest.json",
        "integrity_report.json",
        "integrity_report_provisional.json",
        "access_log.jsonl",
    }
)
_SPREAD_FILES: Final = frozenset({"manifest.json", "table.csv", "correction.json"})
#: `check_report.html` の中身は、git で管理する `check_report.json` と同じ（値を含まない。
#: `tools/ops/swap_ingest/report.py`）。
_SWAP_VALUE_FREE: Final = frozenset({"manifest.json", "check_report.json", "check_report.html"})
#: 研究期間の取得と確かめられている OANDA MT5 の取得の日（D03 第15節、D17）。
_RESEARCH_FETCHES: Final = frozenset({"2026-10-16"})
_RESEARCH_LAST: Final = date(2023, 12, 31)
_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_MONTH: Final = re.compile(r"([A-Z]{6})_(\d{4})-(0[1-9]|1[0-2])_m1\.csv\.gz")


def _no_file(name: str) -> bytes:
    raise KeyError(name)


@dataclass(frozen=True, slots=True)
class Records:
    """git で管理する記録（`origin/main` のファイルの名前と、中身を読む関数）。既定は「無い」。"""

    names: frozenset[str] = frozenset()
    read: Callable[[str], bytes] = _no_file

    def has_version(self, table: str, version: str) -> bool:
        return f"data/{table}/{version}/manifest.json" in self.names

    def swap_in_research(self, version: str) -> bool:
        """スワップの値の版の表が、研究期間だけと確かめられるか。読む記録は値を含まない。"""
        try:
            table = self._manifest("swap_tables", version)["table"]
            return table["file"] == "table.csv" and (
                date.fromisoformat(table["last_date"]) <= _RESEARCH_LAST
            )
        except (ValueError, KeyError, TypeError):
            return False

    def spread_in_research(self, version: str) -> bool:
        """幅の表の版の直下の値のファイルが、研究期間だけと確かめられるか。

        封印の部分を取り込んでいない版か、その版を元にした後継の版で、研究期間の部分のダイジェストが
        元の版と同じ物だけ（2024 年以降の値は `sealed/` の下に分かれる。D71 第3.12節の表）。
        """
        try:
            manifest = self._manifest("spread_tables", version)
            part = manifest["identity"]["research_part_digest"]
            if (
                manifest["id"] != version
                or manifest["table"]["file"] != "table.csv"
                or manifest["correction"]["file"] != "correction.json"
                or not _HEX64.fullmatch(part)
            ):
                return False
            if manifest["identity"]["sealed_part"] == {"status": SEALED_NOT_INGESTED}:
                return True
            base = self._manifest("spread_tables", manifest["base"]["id"])["identity"]
            return bool(
                base["sealed_part"] == {"status": SEALED_NOT_INGESTED}
                and base["research_part_digest"] == part
            )
        except (ValueError, KeyError, TypeError):
            return False

    def _manifest(self, table: str, version: str) -> Any:
        if not self.has_version(table, version):
            raise KeyError(version)
        return json.loads(self.read(f"data/{table}/{version}/manifest.json"))


def has_sealed_name(parts: Sequence[str]) -> bool:
    return any(part.casefold() in SEALED_NAMES for part in parts)


def is_moved_without_link(path: str) -> bool:
    """旧データの 15 分足・1 時間足の CSV か（リンクを張らずにイメージへ移す。仮決定 27）。"""
    parts = path.split("/")
    return len(parts) == 4 and parts[:3] == ["data", "raw", "market"] and parts[3].endswith(".csv")


def classify_data(path: str, *, records: Records) -> Kind:
    """`data/` の下のファイル 1 つ（リポジトリからの相対の名前）。"""
    parts = path.split("/")
    if parts[-1] == ".DS_Store":
        return Kind.JUNK
    if has_sealed_name(parts) or is_moved_without_link(path):
        return Kind.SEALED
    if len(parts) >= 4 and parts[1] == "raw":
        return _raw(parts)
    if parts[1:3] == ["snapshots", "_pending"]:
        # 承認の前の snapshot は 1 段深い（`_pending/<id>/<系列>/<区分>/`）。
        research = len(parts) >= 7 and parts[5] == "RESEARCH_HISTORY"
        return Kind.COPY if research and _HEX64.fullmatch(parts[3]) else Kind.UNDECIDED
    if len(parts) < 4 or not _HEX64.fullmatch(parts[2]):
        return Kind.UNDECIDED
    name = parts[3]
    allowed = False
    if parts[1] == "snapshots":
        allowed = (len(parts) == 4 and name in _SNAPSHOT_META) or (
            len(parts) >= 6 and parts[4] == "RESEARCH_HISTORY"
        )
    elif parts[1] == "spread_tables":
        allowed = len(parts) == 4 and name in _SPREAD_FILES and records.spread_in_research(parts[2])
    elif parts[1] == "swap_tables" and len(parts) == 4:
        allowed = (name in _SWAP_VALUE_FREE and records.has_version("swap_tables", parts[2])) or (
            name == "table.csv" and records.swap_in_research(parts[2])
        )
    return Kind.COPY if allowed else Kind.UNDECIDED


def _raw(parts: Sequence[str]) -> Kind:
    source = parts[2]
    if source.casefold() in _SEALED_RAW:
        return Kind.SEALED
    if source == "oanda_mt5" and parts[3] in _RESEARCH_FETCHES:
        if len(parts) == 5 and parts[4] == "manifest.json":
            return Kind.COPY
        month = _MONTH.fullmatch(parts[5]) if len(parts) == 6 else None
        if month is not None and month[1] == parts[4] and int(month[2]) <= _RESEARCH_LAST.year:
            return Kind.COPY
    return Kind.UNDECIDED
