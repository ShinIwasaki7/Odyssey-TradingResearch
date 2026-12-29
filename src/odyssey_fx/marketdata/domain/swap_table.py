"""スワップの値の版の形と識別子の計算、run が読む値の版。

出典: D29 §3.6・§4、仮置き 10・25・39・45【決定】。

**コードの場所（D29-16 (a)【決定】）**: 形と識別子の計算は、取り込みのツールの PR（PR 2）では
`tools/ops/swap_ingest/table.py` に置き、エンジンの PR（PR 3）でここへ移した。
ツール（書く側）はこのモジュールを import し、エンジン（読む側）も同じ関数で識別子を確かめる。
移す前後で、同じ人工の値の版の識別子と研究の期間の部分のダイジェストが変わらないことを、
テスト（`tests/unit/tools/test_swap_ingest_table.py` の固定値）で確かめる。
関数の本体は移す前と同じである。

- 表（`table.csv`。版管理の外）: 1 行 = 日付 × 通貨ペア × 向き。列
  は `trade_date`・`symbol`・`side`・`value`・`assumed`。0 で埋めた行の `value` は `0`。
  仮定付きの理由の列は持たない（仮置き 24【決定】）。
- 識別子: 識別の材料（`identity`）の正規化 JSON の SHA-256。
  取得時刻・承認者・検査の報告を含まない（仮置き 10【決定】）。
- 研究の期間の部分のダイジェスト: 2017-01-01〜2023-12-31 の行・規則の版・通貨ペアの対応の
  表・期間ごとの確認済み／仮定付きの表・2017-01〜2019-03 の作り方から作り、原ファイルの
  ハッシュと封印の部分を含まない（仮置き 25【決定】）。

封印の部分（D29 §3.9.5、仮置き 152・153【決定】。PR 2b-1 で足した）: 未取り込みの版の識別の材料の
封印の部分は `{"status": "NOT_INGESTED"}` だけ（既存の版の識別子は変わらない）。封印の部分を取り込
んだ後継の版は `IngestedSealedPart`（カレンダーと、通貨ペア × 区分 × 取引週の partition ごとの行の
数とSHA-256。`SealedPartitionEntry`）を持ち、封印の行は `table.csv` にも `zero_filled_rows` にも入
れない。

run が読む側（D29 §4.6・§3.7。PR 3 で足した）:

- `SwapTableRef`: run の設定（`RunConfig.swap_table_ref`）が持つ値の版の参照。
  計上する run だけが持ち、`ConfigDigest` の材料に入る（仮置き 10【決定】）。
- `SwapTable`: 承認済みの値の版を読み込んだもの。`lookup` は値と仮定付きの印を返す。
  2017-01〜2019-03 で作り方が未選択（D29-3。行の有無によらない）・値の版の最初の日より前・
  最後の日より後（D29-12【決定】）・行が無いときは、値を埋めずに理由を返す（エンジンが
  run の失敗にする）。
- `SwapTableUnavailable`: 値の版が無い・承認前・中身が識別子と合わないなど、読めなかった
  こと（D29 §4.6 の (4)。エンジンが run の失敗にする）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import Enum
from types import MappingProxyType
from typing import Any, Final

from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError

__all__ = [
    "EARLY_PERIOD_FIRST",
    "EARLY_PERIOD_LAST",
    "EARLY_PERIOD_UNSELECTED",
    "IDENTITY_SCHEMA",
    "RESEARCH_PART_END",
    "SEALED_CLASS_NAMES",
    "SEALED_DIRECTORY",
    "SEALED_INGESTED",
    "SEALED_NOT_INGESTED",
    "SIDES",
    "TABLE_COLUMNS",
    "IngestedSealedPart",
    "SealedPartitionEntry",
    "SwapLookupMiss",
    "SwapTable",
    "SwapTableRef",
    "SwapTableUnavailable",
    "SwapValue",
    "TableRow",
    "identity_material",
    "period_table",
    "research_part_digest",
    "sealed_part_of",
    "table_csv_bytes",
    "version_id",
]

IDENTITY_SCHEMA: Final = "odyssey.swap_table.identity.v1"
TABLE_COLUMNS: Final = ("trade_date", "symbol", "side", "value", "assumed")
SIDES: Final = ("LONG", "SHORT")
#: 研究の期間の部分の終わり（ADR-0046 第1項の 3）。
RESEARCH_PART_END: Final = date(2023, 12, 31)
#: 2017-01〜2019-03 の作り方（D29-3。測定の後に人間が選ぶまで「未選択」）。
EARLY_PERIOD_UNSELECTED: Final = "UNSELECTED"
#: 2017-01〜2019-03（公開の履歴が無く、作り方を測ってから選ぶ期間。D29-3）の最初と最後の日。
EARLY_PERIOD_FIRST: Final = date(2017, 1, 1)
EARLY_PERIOD_LAST: Final = date(2019, 3, 31)
#: 封印の部分の取り込みの状態（D29-14 (a)・仮置き 45【決定】。PR 2b で取り込むまで）。
SEALED_NOT_INGESTED: Final = "NOT_INGESTED"
#: 封印の部分を取り込んだ後継の版の状態（D29 §3.9.5、仮置き 153【決定】。PR 2b-1）。
SEALED_INGESTED: Final = "INGESTED"
#: 封印の部分のファイルを置くディレクトリの名前（値の版のディレクトリの下。版管理の外。仮置き
#: 152）。
SEALED_DIRECTORY: Final = "sealed"
#: 封印の部分の区分（ADR-0038 第1項の 2 つの封印の区分。`AccessClass` の値と同じ綴り）。
SEALED_CLASS_NAMES: Final = frozenset({"HOLDOUT_SINCE_2024", "FORWARD_HOLDOUT"})

_HEX64: Final = re.compile(r"[0-9a-f]{64}")
#: 週の始まりの綴り（`YYYYMMDDTHHMMZ`。仮置き 152【決定】の保存先の名前）。
_WEEK_START: Final = re.compile(r"\d{8}T\d{4}Z")
#: 通貨ペアの綴り（基盤の銘柄名。`USDJPY` など）。
_SYMBOL: Final = re.compile(r"[A-Z]{6}")


@dataclass(frozen=True, slots=True)
class TableRow:
    """値の版の表の 1 行。"""

    trade_date: date
    symbol: str
    side: str
    value: Decimal
    assumed: bool


def _sort_key(row: TableRow) -> tuple[date, str, int]:
    return (row.trade_date, row.symbol, SIDES.index(row.side))


def _value_text(value: Decimal) -> str:
    if value.is_zero():
        return "0"
    return format(value, "f")


def table_csv_bytes(rows: Iterable[TableRow]) -> bytes:
    """表の CSV のバイト列（UTF-8・LF・日付 → 銘柄 → 向きの順）。"""
    lines = [",".join(TABLE_COLUMNS)]
    for row in sorted(rows, key=_sort_key):
        lines.append(
            ",".join(
                (
                    row.trade_date.isoformat(),
                    row.symbol,
                    row.side,
                    _value_text(row.value),
                    "true" if row.assumed else "false",
                )
            )
        )
    return ("\n".join(lines) + "\n").encode("utf-8")


def period_table(public_period_start: date, assumed_period_end: date) -> list[dict[str, Any]]:
    """期間ごとの確認済み／仮定付きの表（D29 §3.5）。"""
    return [
        {"from": "2017-01-01", "to": "2019-03-31", "status": "NO_VALUES_UNTIL_METHOD_SELECTED"},
        {
            "from": public_period_start.isoformat(),
            "to": assumed_period_end.isoformat(),
            "status": "ASSUMED",
        },
        {
            "from": date.fromordinal(assumed_period_end.toordinal() + 1).isoformat(),
            "to": RESEARCH_PART_END.isoformat(),
            "status": "CONFIRMED_EXCEPT_ZERO_FILLED",
        },
        {"from": "2024-01-01", "to": None, "status": "SEALED_PART"},
    ]


def _research_rows(rows: Iterable[TableRow]) -> list[list[str]]:
    return [
        [r.trade_date.isoformat(), r.symbol, r.side, _value_text(r.value), str(r.assumed).lower()]
        for r in sorted(rows, key=_sort_key)
        if r.trade_date <= RESEARCH_PART_END
    ]


def research_part_digest(
    rows: Iterable[TableRow],
    *,
    rules_id: str,
    rules_version: int,
    symbol_map: Mapping[str, str],
    periods: list[dict[str, Any]],
    early_period_method: str,
) -> str:
    """研究の期間の部分のダイジェスト（仮置き 25【決定】。
    原ファイルのハッシュと封印の部分を含まない）。"""
    material = {
        "schema": "odyssey.swap_table.research_part.v1",
        "rows": _research_rows(rows),
        "rules": {"id": rules_id, "version": rules_version},
        "symbol_map": dict(symbol_map),
        "period_table": periods,
        "early_period_method": early_period_method,
    }
    return digest(material).hex


@dataclass(frozen=True, slots=True)
class SealedPartitionEntry:
    """封印の部分の 1 ファイル（通貨ペア × 区分 × 取引週。D29 §3.9.5、仮置き 152・153【決定】）。

    `week_start` は partition の期間の始まりの `YYYYMMDDTHHMMZ`（価格の partition と同じ取引週。最
    初のpartition だけは 2024-01-01T00:00Z に切る）。`rows` は行の数（取引日の終わりの数 × 2。カレ
    ンダーだけから決まり、値から作る数ではない）。`sha256` はファイルのバイト列の SHA-256。値は持
    たない。
    """

    symbol: str
    access_class: str
    week_start: str
    rows: int
    sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str) or not _SYMBOL.fullmatch(self.symbol):
            raise KernelValueError("SealedPartitionEntry.symbol must be a 6-letter symbol")
        if self.access_class not in SEALED_CLASS_NAMES:
            raise KernelValueError(
                f"SealedPartitionEntry.access_class must be one of {sorted(SEALED_CLASS_NAMES)}"
            )
        if not isinstance(self.week_start, str) or not _WEEK_START.fullmatch(self.week_start):
            raise KernelValueError("SealedPartitionEntry.week_start must be YYYYMMDDTHHMMZ")
        if (
            isinstance(self.rows, bool)
            or not isinstance(self.rows, int)
            or self.rows < 2
            or self.rows % 2
        ):
            raise KernelValueError("SealedPartitionEntry.rows must be a positive even int")
        if not isinstance(self.sha256, str) or not _HEX64.fullmatch(self.sha256):
            raise KernelValueError("SealedPartitionEntry.sha256 must be 64 lowercase hex digits")

    @property
    def relative_path(self) -> str:
        """値の版のディレクトリからの保存先（`sealed/<通貨ペア>/<区分>/<週の始まり>.csv`）。"""
        return f"{SEALED_DIRECTORY}/{self.symbol}/{self.access_class}/{self.week_start}.csv"

    def material(self) -> list[Any]:
        return [self.symbol, self.access_class, self.week_start, self.rows, self.sha256]


@dataclass(frozen=True, slots=True)
class IngestedSealedPart:
    """識別の材料の封印の部分（取り込んだ後。D29 §3.9.5、仮置き 153【決定】）。

    封印の行は `zero_filled_rows` に入れず、ここに partition ごとの行の数とハッシュだけを持つ（0
    で埋めた行の日付は値から作る情報なので manifest に出せない。ADR-0046 第2項の 2）。
    """

    calendar_id: str
    calendar_version: int
    partitions: tuple[SealedPartitionEntry, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.calendar_id, str) or not self.calendar_id:
            raise KernelValueError("IngestedSealedPart.calendar_id must be a non-empty str")
        if (
            isinstance(self.calendar_version, bool)
            or not isinstance(self.calendar_version, int)
            or self.calendar_version < 1
        ):
            raise KernelValueError("IngestedSealedPart.calendar_version must be an int >= 1")
        if (
            not isinstance(self.partitions, tuple)
            or not self.partitions
            or not all(isinstance(item, SealedPartitionEntry) for item in self.partitions)
        ):
            raise KernelValueError(
                "IngestedSealedPart.partitions must be a non-empty tuple of SealedPartitionEntry"
            )
        keys = [(p.symbol, p.access_class, p.week_start) for p in self.partitions]
        if keys != sorted(keys) or len(set(keys)) != len(keys):
            raise KernelValueError(
                "IngestedSealedPart.partitions must be sorted and distinct by"
                " (symbol, class, week start)"
            )

    def material(self) -> dict[str, Any]:
        return {
            "status": SEALED_INGESTED,
            "calendar": {"id": self.calendar_id, "version": self.calendar_version},
            "partitions": [entry.material() for entry in self.partitions],
        }

    @classmethod
    def from_material(cls, material: object) -> IngestedSealedPart:
        """識別の材料の封印の部分（`material()` の形）から作り直す（形が違えば例外）。"""
        if not isinstance(material, Mapping) or set(material) != {
            "status",
            "calendar",
            "partitions",
        }:
            raise KernelValueError("the ingested sealed part has an unexpected shape")
        calendar = material["calendar"]
        partitions = material["partitions"]
        if (
            material["status"] != SEALED_INGESTED
            or not isinstance(calendar, Mapping)
            or set(calendar) != {"id", "version"}
            or not isinstance(partitions, list)
        ):
            raise KernelValueError("the ingested sealed part has an unexpected shape")
        entries: list[SealedPartitionEntry] = []
        for item in partitions:
            if not isinstance(item, list) or len(item) != 5:
                raise KernelValueError("a sealed partition entry must have 5 items")
            entries.append(SealedPartitionEntry(*item))
        return cls(
            calendar_id=calendar["id"],
            calendar_version=calendar["version"],
            partitions=tuple(entries),
        )


def sealed_part_of(material: object) -> IngestedSealedPart | None:
    """識別の材料の `sealed_part` を読む。未取り込みなら `None`、取り込み済みならその中身。

    未取り込みの形は `{"status": "NOT_INGESTED"}` だけ（既存の版の識別子を変えない。仮置き 153）。
    どちらでもない形は `KernelValueError`。
    """
    if isinstance(material, Mapping) and dict(material) == {"status": SEALED_NOT_INGESTED}:
        return None
    return IngestedSealedPart.from_material(material)


def identity_material(
    rows: Iterable[TableRow],
    *,
    source_sha256: str,
    rules_id: str,
    rules_version: int,
    calendar_id: str,
    calendar_version: int,
    symbol_map: Mapping[str, str],
    periods: list[dict[str, Any]],
    early_period_method: str,
    sealed_status: str,
    sealed_part: IngestedSealedPart | None = None,
) -> dict[str, Any]:
    """値の版の識別の材料（仮置き 10・45【決定】。取得時刻・承認者・検査の報告を含まない）。

    `sealed_status` が `NOT_INGESTED` なら封印の部分は `{"status": "NOT_INGESTED"}` だけ（既存の版の
    識別子は今と同じ）。`INGESTED` なら `sealed_part` が要り、その材料（partition ごとの行の数と
    ハッシュ。仮置き 153【決定】）を持つ。`rows` は `table.csv` の行（研究の期間の部分）で、封印の
    行は渡さない（`zero_filled_rows` に入れない）。
    """
    if sealed_status == SEALED_NOT_INGESTED:
        if sealed_part is not None:
            raise KernelValueError("a NOT_INGESTED sealed part carries no partitions")
        sealed_material: dict[str, Any] = {"status": SEALED_NOT_INGESTED}
    elif sealed_status == SEALED_INGESTED:
        if not isinstance(sealed_part, IngestedSealedPart):
            raise KernelValueError("an INGESTED sealed part requires its partitions")
        sealed_material = sealed_part.material()
    else:
        raise KernelValueError(f"unknown sealed status {sealed_status!r}")
    materialized = list(rows)
    zero_filled = [
        [r.trade_date.isoformat(), r.symbol, r.side]
        for r in sorted(materialized, key=_sort_key)
        if r.assumed and r.value.is_zero()
    ]
    return {
        "schema": IDENTITY_SCHEMA,
        "source_sha256": source_sha256,
        "rules": {"id": rules_id, "version": rules_version},
        "calendar": {"id": calendar_id, "version": calendar_version},
        "symbol_map": dict(symbol_map),
        "research_part_digest": research_part_digest(
            materialized,
            rules_id=rules_id,
            rules_version=rules_version,
            symbol_map=symbol_map,
            periods=periods,
            early_period_method=early_period_method,
        ),
        "zero_filled_rows": zero_filled,
        "period_table": periods,
        "early_period_method": early_period_method,
        "sealed_part": sealed_material,
    }


def version_id(identity: Mapping[str, Any]) -> str:
    """値の版の識別子（識別の材料の正規化 JSON の SHA-256。16 進 64 文字）。"""
    return digest(dict(identity)).hex


# --- run が読む側（D29 §4.6・§3.7。PR 3 で足した） ---------------------------------------------


@dataclass(frozen=True, slots=True)
class SwapTableRef:
    """run の設定が持つ値の版の参照（D29 §3.6・§5.5、仮置き 10・25【決定】）。

    `version_id` は値の版の全体の識別子、`research_part_digest` は研究の期間の部分のダイジェスト
    （研究ポリシー第 6 版の比較の前提が固定する値。D29 §7.1）。どちらも 16 進 64 文字。両方を持つの
    は、run manifest だけから研究の期間の部分を照合できるようにするため（PR 3 の仮置き）。
    """

    version_id: str
    research_part_digest: str

    def __post_init__(self) -> None:
        for name in ("version_id", "research_part_digest"):
            value = getattr(self, name)
            if not isinstance(value, str) or not _HEX64.fullmatch(value):
                raise KernelValueError(f"SwapTableRef.{name} must be 64 lowercase hex characters")


@dataclass(frozen=True, slots=True)
class SwapValue:
    """値の版の 1 行の値（1 万通貨あたり・決済通貨建て）と仮定付きの印（理由は持たない）。"""

    trade_date: date
    value: Decimal
    assumed: bool


class SwapLookupMiss(Enum):
    """値の版から値を引けなかった理由（D29 §4.6 の (1)・(2)。値を埋めない）。

    - `EARLY_PERIOD_UNSELECTED`: 2017-01〜2019-03 の日付で、値の版の作り方が「未選択」
      （D29 §4.6 の (1)、D29-3）。その期間の行が値の版にあっても値を使わない。
    - `BEFORE_FIRST_DATE`: 値の版の最初の日より前。
    - `AFTER_LAST_DATE`: 値の版の最後の日より後（D29-12【決定】。値の表を取り直してから実行する）。
    - `NO_ROW`: 値の版の期間の中なのに、その日付・通貨ペア・向きの行が無い（通貨ペアが値の版に無い、
      カレンダーの食い違いなど）。
    """

    EARLY_PERIOD_UNSELECTED = "EARLY_PERIOD_UNSELECTED"
    BEFORE_FIRST_DATE = "BEFORE_FIRST_DATE"
    AFTER_LAST_DATE = "AFTER_LAST_DATE"
    NO_ROW = "NO_ROW"


@dataclass(frozen=True, slots=True)
class SwapTable:
    """承認済みの値の版を読み込んだもの（D29 §3.7「承認済み」の段階、§4.6）。

    `values` は `(日付, 通貨ペア, 向き)` から値への写像。向きは `LONG`（買い建玉）か `SHORT`（売り
    建玉）。0 で埋めた行（仮定付き）も行として持つ（エンジンは埋めない。仮置き 19【決定】）。
    """

    ref: SwapTableRef
    early_period_method: str
    values: Mapping[tuple[date, str, str], SwapValue] = field(repr=False)
    first_date: date = field(init=False)
    last_date: date = field(init=False)

    def __post_init__(self) -> None:
        if not isinstance(self.ref, SwapTableRef):
            raise KernelValueError("SwapTable.ref must be a SwapTableRef")
        if not isinstance(self.early_period_method, str) or not self.early_period_method:
            raise KernelValueError("SwapTable.early_period_method must be a non-empty str")
        if not isinstance(self.values, Mapping):
            raise KernelValueError("SwapTable.values must be a Mapping")
        # 呼び出し側の辞書を後から書き換えても値が変わらないよう、写しを読み取り専用で持つ
        # （同じ値の版の参照のまま違う付与額を返さない）。
        object.__setattr__(self, "values", MappingProxyType(dict(self.values)))
        if not self.values:
            raise KernelValueError("SwapTable.values must not be empty")
        for (trade_date, symbol, side), value in self.values.items():
            if side not in SIDES:
                raise KernelValueError(f"SwapTable side must be one of {SIDES}, got {side!r}")
            if not isinstance(symbol, str) or not symbol:
                raise KernelValueError("SwapTable symbol must be a non-empty str")
            if not isinstance(value, SwapValue) or value.trade_date != trade_date:
                raise KernelValueError("SwapTable values must be SwapValue for the same date")
            if not value.value.is_finite():
                raise KernelValueError("SwapTable values must be finite")
            if value.assumed is False and value.value.is_zero():
                # 値 0 は必ず仮定付き（D29-4: 値が無い日・0 の日は 0 で仮定付き）。
                raise KernelValueError("a zero swap value must carry the assumed mark (D29-4)")
        dates = [key[0] for key in self.values]
        object.__setattr__(self, "first_date", min(dates))
        object.__setattr__(self, "last_date", max(dates))

    def lookup(self, trade_date: date, symbol: str, side: str) -> SwapValue | SwapLookupMiss:
        """日付・通貨ペア・向きの値。引けなければ理由（値を埋めない）。

        2017-01〜2019-03 の日付は、作り方が「未選択」なら値の版の行の有無によらず引けない
        （D29 §4.6 の (1)。作り方を人間が選ぶまで、その期間の付与が要る run は失敗）。
        """
        if (
            self.early_period_method == EARLY_PERIOD_UNSELECTED
            and EARLY_PERIOD_FIRST <= trade_date <= EARLY_PERIOD_LAST
        ):
            return SwapLookupMiss.EARLY_PERIOD_UNSELECTED
        if trade_date < self.first_date:
            return SwapLookupMiss.BEFORE_FIRST_DATE
        if trade_date > self.last_date:
            return SwapLookupMiss.AFTER_LAST_DATE
        found = self.values.get((trade_date, symbol, side))
        return SwapLookupMiss.NO_ROW if found is None else found


@dataclass(frozen=True, slots=True)
class SwapTableUnavailable:
    """計上する run が参照する値の版を読めなかったこと（D29 §4.6 の (4)・§3.7）。

    `cause` は人が読む理由（値を含めない。値の版が無い・承認前・識別子と中身が合わないなど）。
    """

    ref: SwapTableRef
    cause: str

    def __post_init__(self) -> None:
        if not isinstance(self.ref, SwapTableRef):
            raise KernelValueError("SwapTableUnavailable.ref must be a SwapTableRef")
        if not isinstance(self.cause, str) or not self.cause:
            raise KernelValueError("SwapTableUnavailable.cause must be a non-empty str")
