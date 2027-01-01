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

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import Any, Final

__all__ = [
    "SEALED_NAMES",
    "Kind",
    "ManifestReader",
    "SwapVersion",
    "classify_data",
    "has_sealed_name",
    "is_moved_without_link",
    "swap_version",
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
_SWAP_VALUE_FREE: Final = frozenset({"manifest.json", "check_report.json"})
#: 研究期間の取得と確かめられている OANDA MT5 の取得の日（D03 第15節、D17）。
_RESEARCH_FETCHES: Final = frozenset({"2026-10-16"})
_RESEARCH_LAST: Final = date(2023, 12, 31)
_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_MONTH: Final = re.compile(r"([A-Z]{6})_(\d{4})-(0[1-9]|1[0-2])_m1\.csv\.gz")
_YEAR_CSV: Final = re.compile(r"(\d{4})\.csv")


@dataclass(frozen=True, slots=True)
class SwapVersion:
    """スワップの値の版の manifest から分かること。"""

    table_in_research: bool = False
    sealed_not_ingested: bool = False


#: 値の版の識別子 → 版の manifest から分かること（読めなければ、どちらも偽）。
ManifestReader = Callable[[str], SwapVersion]


def swap_version(payload: Any) -> SwapVersion:
    """スワップの値の版の manifest（値を含まない）を読む。形が違えば、どちらも偽。"""
    if not isinstance(payload, dict):
        return SwapVersion()
    table, sealed = payload.get("table"), payload.get("sealed_part")
    last = table.get("last_date") if isinstance(table, dict) else None
    try:
        in_research = isinstance(last, str) and date.fromisoformat(last) <= _RESEARCH_LAST
    except ValueError:
        in_research = False
    return SwapVersion(
        table_in_research=in_research,
        sealed_not_ingested=isinstance(sealed, dict) and sealed.get("status") == "NOT_INGESTED",
    )


def has_sealed_name(parts: Sequence[str]) -> bool:
    return any(part.casefold() in SEALED_NAMES for part in parts)


def is_moved_without_link(path: str) -> bool:
    """旧データの 15 分足・1 時間足の CSV か（リンクを張らずにイメージへ移す。仮決定 27）。"""
    parts = path.split("/")
    return len(parts) == 4 and parts[:3] == ["data", "raw", "market"] and parts[3].endswith(".csv")


def classify_data(path: str, *, swap: ManifestReader) -> Kind:
    """`data/` の下のファイル 1 つ（リポジトリからの相対の名前）。"""
    parts = path.split("/")
    if parts[-1] == ".DS_Store":
        return Kind.JUNK
    if has_sealed_name(parts) or is_moved_without_link(path):
        return Kind.SEALED
    if len(parts) >= 4 and parts[1] == "raw":
        return _raw(parts)
    if len(parts) < 4 or not _HEX64.fullmatch(parts[2]):
        return Kind.UNDECIDED
    name = parts[3]
    allowed = False
    if parts[1] == "snapshots":
        allowed = (len(parts) == 4 and name in _SNAPSHOT_META) or (
            len(parts) >= 6 and parts[4] == "RESEARCH_HISTORY"
        )
    elif parts[1] == "spread_tables":
        allowed = len(parts) == 4 and name in _SPREAD_FILES
    elif parts[1] == "swap_tables" and len(parts) == 4:
        version = swap(parts[2])
        allowed = name in _SWAP_VALUE_FREE or (
            # 値の表は、最後の日が研究期間の中のときだけ。人間が見る HTML などの残りは、封印の部分を
            # 取り込んでいない版のときだけ。
            version.table_in_research and (name == "table.csv" or version.sealed_not_ingested)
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
    if source == "tfx_click365" and len(parts) == 5:
        year = _YEAR_CSV.fullmatch(parts[4])
        if year is not None and int(year[1]) <= _RESEARCH_LAST.year:
            return Kind.COPY
    return Kind.UNDECIDED
