"""幅の表の封印の部分（2024-01-01 以降）の記録の形（D50 第6.3節。実装 PR 7）。

承認済みの研究期間の表の版（元の版）に封印の部分を足した**後継の版**の、識別の材料の`sealed_part`
の形を持つ。値・観測の数・行の数は持たない（決定 P9・P15、第6.3.1節の B4。実装 PR 7の確認ページ 1
回目の答え 5 = A）。持つのは次だけ:

- 系列のファイルの置き場（通貨ペア × 区分 × 取引週。決定 P13）とハッシュ。
- 読んだ 1 分足の partition のダイジェストをまとめたハッシュ。
- 終わりの週ごとの日数の合否（1 回目の答え 4 = A）。始まりは封印の期間の最初の週に固定する。
- 合否を数えた条件（必要な日数と δ・z・p、カレンダーの版、道具の版。2 回目の軽い a）。分け方は識別
  の材料の `partitions`（元の版のまま。1 回目の答え 3 = A）。
- 用途（**最終検証だけ**。前向き検証の日数は決まっていない。2 回目の答え 5 = A）。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Final

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.marketdata.domain.access import OANDA_SEALED_CLASSES
from odyssey_fx.marketdata.domain.spread_table import SEALED_NOT_INGESTED

__all__ = [
    "PURPOSE_FINAL_VALIDATION",
    "SEALED_DIRECTORY",
    "SEALED_INGESTED",
    "SEALED_MATERIAL",
    "SERIES_COLUMNS",
    "IngestedSpreadPart",
    "RequiredDays",
    "SeriesFileEntry",
    "SufficiencyRow",
    "required_day_count",
    "spread_sealed_part_of",
    "successor_identity",
]

#: 封印の部分の取り込みの状態（取り込んだ後）。
SEALED_INGESTED: Final = "INGESTED"
#: 後継の版の置き場の中の、封印の部分の系列のフォルダ（版管理の外）。
SEALED_DIRECTORY: Final = "sealed"
#: 系列のファイルの列（取引日の始まりのニューヨークの日付・15 分の区分・その日の幅の平均）。
SERIES_COLUMNS: Final = ("start_date", "slot", "value")
#: 材料の種類。8 通貨とも 1 分足のスプレッドの列（補正つき）で、
#: すべて仮定付き（第6.3.1節の B1・B8）。
SEALED_MATERIAL: Final = "COLUMN_CORRECTED_ASSUMED"
#: 合否の用途（最終検証の分だけ。前向き検証には使わない）。
PURPOSE_FINAL_VALIDATION: Final = "FINAL_VALIDATION"

_PASS: Final = "PASS"
_FAIL: Final = "FAIL"
_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_SYMBOL: Final = re.compile(r"[A-Z]{6}")
_WEEK_START: Final = re.compile(r"\d{8}T\d{4}Z")
_CLASS_NAMES: Final = frozenset(item.value for item in OANDA_SEALED_CLASSES)


def required_day_count(delta: Fraction, z: Fraction, p: Fraction) -> int:
    """必要な件数 `N = z² × p(1 − p) ÷ δ²`（切り上げ。D50 第5.4節の 2）。"""
    if not (delta > 0 and z > 0 and 0 < p < 1):
        raise KernelValueError("delta and z must be positive and p must lie between 0 and 1")
    return math.ceil(z * z * p * (1 - p) / (delta * delta))


def _require_hex64(value: object, label: str) -> None:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise KernelValueError(f"{label} must be 64 lowercase hex characters")


def _require_place(symbol: object, access_class: object, week_start: object) -> None:
    if not isinstance(symbol, str) or not _SYMBOL.fullmatch(symbol):
        raise KernelValueError("a sealed spread entry needs a currency pair name")
    if access_class not in _CLASS_NAMES:
        raise KernelValueError(f"the access class must be one of {sorted(_CLASS_NAMES)}")
    if not isinstance(week_start, str) or not _WEEK_START.fullmatch(week_start):
        raise KernelValueError("the week start must be YYYYMMDDTHHMMZ")


@dataclass(frozen=True, slots=True)
class RequiredDays:
    """必要な日数と、それを決めた δ・z・p（式と一致しなければ構築できない）。"""

    days: int
    delta: Fraction
    z: Fraction
    p: Fraction

    def __post_init__(self) -> None:
        if isinstance(self.days, bool) or not isinstance(self.days, int):
            raise KernelValueError("RequiredDays.days must be an int")
        expected = required_day_count(self.delta, self.z, self.p)
        if self.days != expected:
            raise KernelValueError(
                f"the required days {self.days} differ from the formula of D50 §5.4 ({expected})"
            )

    def material(self) -> dict[str, Any]:
        return {
            "days": self.days,
            "delta": str(self.delta),
            "z": str(self.z),
            "p": str(self.p),
        }

    @classmethod
    def from_material(cls, material: object) -> RequiredDays:
        if not isinstance(material, Mapping) or set(material) != {"days", "delta", "z", "p"}:
            raise KernelValueError("the required days have an unexpected shape")
        try:
            delta, z, p = (Fraction(material[name]) for name in ("delta", "z", "p"))
        except (TypeError, ValueError, ZeroDivisionError):
            raise KernelValueError("delta, z and p must be fractions") from None
        return cls(days=material["days"], delta=delta, z=z, p=p)


@dataclass(frozen=True, slots=True, order=True)
class SeriesFileEntry:
    """系列の 1 ファイル（通貨ペア × 区分 × 取引週）とハッシュ。行の数は持たない。"""

    symbol: str
    access_class: str
    week_start: str
    sha256: str

    def __post_init__(self) -> None:
        _require_place(self.symbol, self.access_class, self.week_start)
        _require_hex64(self.sha256, "SeriesFileEntry.sha256")

    @property
    def relative_path(self) -> str:
        """表の版の置き場からの相対パス。"""
        return f"{SEALED_DIRECTORY}/{self.symbol}/{self.access_class}/{self.week_start}.csv"


@dataclass(frozen=True, slots=True, order=True)
class SufficiencyRow:
    """「封印の期間の最初の週から、この週で終わるなら日数が足りるか」（1 通貨・1 週）。"""

    symbol: str
    access_class: str
    week_start: str
    sufficient: bool

    def __post_init__(self) -> None:
        _require_place(self.symbol, self.access_class, self.week_start)
        if not isinstance(self.sufficient, bool):
            raise KernelValueError("SufficiencyRow.sufficient must be a bool")


@dataclass(frozen=True, slots=True)
class IngestedSpreadPart:
    """識別の材料の封印の部分（取り込んだ後）。`files` と `sufficiency` は同じ通貨と週を持つ。"""

    tool: str
    tool_version: str
    calendar_id: str
    calendar_version: int
    required: RequiredDays
    source_digest: str
    files: tuple[SeriesFileEntry, ...]
    sufficiency: tuple[SufficiencyRow, ...]

    def __post_init__(self) -> None:
        for name in ("tool", "tool_version", "calendar_id"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name):
                raise KernelValueError(f"IngestedSpreadPart.{name} must be a non-empty str")
        if isinstance(self.calendar_version, bool) or not isinstance(self.calendar_version, int):
            raise KernelValueError("IngestedSpreadPart.calendar_version must be an int")
        if not isinstance(self.required, RequiredDays):
            raise KernelValueError("IngestedSpreadPart.required must be a RequiredDays")
        _require_hex64(self.source_digest, "IngestedSpreadPart.source_digest")
        files = [(item.symbol, item.week_start, item.access_class) for item in self.files]
        rows = [(item.symbol, item.week_start, item.access_class) for item in self.sufficiency]
        if not files or files != sorted(files) or len({key[:2] for key in files}) != len(files):
            raise KernelValueError("the series files must be non-empty, sorted and distinct")
        if rows != files:
            raise KernelValueError("every series file needs exactly one sufficiency row")
        by_symbol: dict[str, list[str]] = {}
        for symbol, week, _ in files:
            by_symbol.setdefault(symbol, []).append(week)
        if len({tuple(weeks) for weeks in by_symbol.values()}) != 1:
            raise KernelValueError("every currency pair must cover the same weeks")

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(sorted({item.symbol for item in self.files}))

    def final_sufficiency(self) -> dict[str, bool]:
        """通貨ごとの、取り込んだ最後の週で終わるときの合否。"""
        return {row.symbol: row.sufficient for row in self.sufficiency}

    def material(self) -> dict[str, Any]:
        return {
            "status": SEALED_INGESTED,
            "purpose": PURPOSE_FINAL_VALIDATION,
            "material": SEALED_MATERIAL,
            "tool": {"name": self.tool, "version": self.tool_version},
            "calendar": {"id": self.calendar_id, "version": self.calendar_version},
            "required_days": self.required.material(),
            "source_digest": self.source_digest,
            "files": [
                [item.symbol, item.access_class, item.week_start, item.sha256]
                for item in self.files
            ],
            "sufficiency": [
                [
                    item.symbol,
                    item.access_class,
                    item.week_start,
                    _PASS if item.sufficient else _FAIL,
                ]
                for item in self.sufficiency
            ],
        }

    @classmethod
    def from_material(cls, material: object) -> IngestedSpreadPart:
        """`material()` の形から作り直す（形が違えば `KernelValueError`）。"""
        problem = KernelValueError("the ingested sealed part has an unexpected shape")
        if not isinstance(material, Mapping):
            raise problem
        tool, calendar = material.get("tool"), material.get("calendar")
        files, rows = material.get("files"), material.get("sufficiency")
        if (
            not isinstance(tool, Mapping)
            or not isinstance(calendar, Mapping)
            or not isinstance(files, list)
            or not isinstance(rows, list)
            or not all(isinstance(item, list) and len(item) == 4 for item in [*files, *rows])
            or not all(item[3] in (_PASS, _FAIL) for item in rows)
        ):
            raise problem
        part = cls(
            tool=tool.get("name", ""),
            tool_version=tool.get("version", ""),
            calendar_id=calendar.get("id", ""),
            calendar_version=calendar.get("version", ""),
            required=RequiredDays.from_material(material.get("required_days")),
            source_digest=material.get("source_digest", ""),
            files=tuple(SeriesFileEntry(*item) for item in files),
            sufficiency=tuple(
                SufficiencyRow(item[0], item[1], item[2], item[3] == _PASS) for item in rows
            ),
        )
        # 知らない項目・違う状態・違う用途は、書き直した形と比べて拒む。
        if part.material() != dict(material):
            raise problem
        return part


def spread_sealed_part_of(identity: Mapping[str, Any]) -> IngestedSpreadPart | None:
    """識別の材料の封印の部分を読む。未取り込みなら `None`。どちらの形でもなければ例外。"""
    material = identity.get("sealed_part")
    if material == {"status": SEALED_NOT_INGESTED}:
        return None
    return IngestedSpreadPart.from_material(material)


def successor_identity(identity: Mapping[str, Any], part: IngestedSpreadPart) -> dict[str, Any]:
    """元の版の識別の材料に封印の部分を足す（研究期間の部分は 1 つも変えない。第6.3.1節の B6）。"""
    if spread_sealed_part_of(identity) is not None:
        raise KernelValueError("the base version already has an ingested sealed part")
    return {**identity, "sealed_part": part.material()}
