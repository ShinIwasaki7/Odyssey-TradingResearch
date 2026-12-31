"""幅の表（時刻と曜日のマスごとのスプレッドの幅）の版の形と識別子の計算、run が読む表。

出典: D50 第4.2節（マスの組み立て。P1〜P3）・第6.1節（表の版と研究ポリシー。P8）・第6.2節（表の
値を見る者。P9）・第11節の PR 2（表の版の manifest と SHA-256）。形はスワップの値の版
（`swap_table`。D29 §3.6、D34-1 (a)）に合わせた（第11.1節の (2) の 1。字句は D50 の実装 PR 2 の
仮置き）。

- 保存先: `data/spread_tables/<表の版の識別子>/`。`manifest.json` は版管理で追い、値の表
  `table.csv` は版管理の外（決定 P8）。値はエージェントが開かない（決定 P9）。manifest には値を
  書かない（件数・分け方・ハッシュ・作り方の引数だけ）。
- 表（`table.csv`）: 1 行 = 通貨ペア × 期間 × 曜日の種類 × 15 分の区分。列は `TABLE_COLUMNS`。
  値は決済通貨の価格の単位（研究ポリシーの固定の幅 `spread_offset` と同じ単位）。
  `tick_days`・`column_days`・`both_days` は、そのマスの観測のある取引日を材料（tick だけ・列
  （補正つき）だけ・両方）で分けた数（仮定の中身の書き分け。第6.1節）。どのマスも仮定付き
  （照合で確かめていない。第6.1節）なので、仮定付きの印の列は持たない。
- 分け方（第5.4節の段 4。決定 P3・P2）: 通貨ごとに、期間の分け方（`all` = 全期間 1 つか
  `year` = 年ごと）と曜日の種類の組（`3` = 週の最初・週の中・週の最後か、`5` = 始まりの曜日
  ごと）を持つ（PR 1 の仮置き 12 = A。通貨ごとに違ってよい）。
- 研究の期間の部分のダイジェスト: 表の行・通貨ごとの分け方・作り方の引数（人間が決めた値）から
  作り、材料のファイルのハッシュと封印の部分を含まない（スワップの仮置き 25【決定】と同じ考え。
  封印の部分を足した後継の版（D50 第6.3.1節の B6）でも同じ値になる）。
- 識別子: 識別の材料（`identity_material`）の正規化 JSON の SHA-256。研究の期間の部分の
  ダイジェスト・分け方・作り方の引数・材料のハッシュ・封印の部分の状態を含み、承認者と時刻を
  含まない（スワップの仮置き 10【決定】と同じ）。

run が読む側（D50 第11節の PR 2。エンジンが使うのは PR 3）:

- `SpreadTableRef`: 研究ポリシーの比較の前提と実験設定が書く表の版の参照（2 つの識別子）。
- `SpreadTable`: 承認済みの表の版を読み込んだもの。マスの鍵で値を引く口（`cell`）と、時刻で
  値を引く口（`cell_at`。D50 の実装 PR 3）を持つ。時刻からマスを決める関数は `common` の
  `trading_slot`（第11.1節の (2) の 3）。
- `SealedSpreadCells`: 最終検証の run だけが足す、封印の期間（2024-01-01 以降）の部分。許可の週の
  系列からその場で集計した値で、材料の件数を持たない（D50 第6.3節の P13・第6.3.1節の v0.10 の
  注記）。研究の run の表には無い。
- `SpreadTableUnavailable`: 表の版が無い・承認前・識別子と中身が合わないなど、読めなかった
  こと（理由の文に値を書かない）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType
from typing import Any, Final

from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import decimal_from_str
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.trading_slot import kind_of, period_of, trading_slot_of

__all__ = [
    "IDENTITY_SCHEMA",
    "KIND_SETS",
    "MANIFEST_SCHEMA",
    "PERIOD_SPLITS",
    "RESEARCH_PART_SCHEMA",
    "RESEARCH_PERIOD",
    "RESEARCH_YEARS",
    "SEALED_NOT_INGESTED",
    "SLOTS_PER_DAY",
    "TABLE_COLUMNS",
    "TABLE_FILE",
    "SealedSpreadCells",
    "SpreadCell",
    "SpreadTable",
    "SpreadTableRef",
    "SpreadTableUnavailable",
    "SymbolPartition",
    "TableRow",
    "identity_material",
    "research_part_digest",
    "rows_from_csv",
    "table_csv_bytes",
    "value_text",
    "version_id",
]

#: 識別の材料の形の名前。
IDENTITY_SCHEMA: Final = "odyssey.spread_table.identity.v1"
#: 研究の期間の部分の形の名前。
RESEARCH_PART_SCHEMA: Final = "odyssey.spread_table.research_part.v1"
#: manifest の形の名前。
MANIFEST_SCHEMA: Final = "odyssey.spread_table.manifest.v1"
#: 値の表のファイルの名前（版管理の外。決定 P8）。
TABLE_FILE: Final = "table.csv"
TABLE_COLUMNS: Final = (
    "symbol",
    "period",
    "kind",
    "slot",
    "value",
    "tick_days",
    "column_days",
    "both_days",
)
#: 研究期間（D50 第5.4節の段 3。UTC の日付の半開区間の両端）。2024 年以降は使わない（ADR-0046）。
RESEARCH_PERIOD: Final = ("2017-01-01", "2024-01-01")
#: 年ごとの期間の名前に書ける年（取引日の名前の年。研究期間の中だけ）。
RESEARCH_YEARS: Final = frozenset(str(year) for year in range(2017, 2024))
#: 期間の分け方（全期間 1 つ・年ごと。決定 P3）。
PERIOD_SPLITS: Final = ("all", "year")
#: 曜日の種類の組（決定 P2 の 3 つと、件数の決まりで細かくした 5 つ。第4.2節・第5.4節の 4）。
KIND_SETS: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {
        "3": ("first", "middle", "last"),
        "5": ("sun", "mon", "tue", "wed", "thu"),
    }
)
#: 1 取引日の 15 分の区分の数（NY 17:00 からの番号 0〜95。決定 P1）。
SLOTS_PER_DAY: Final = 96
#: 封印の部分の取り込みの状態（D50 第6.3節）。取り込んだ後の形は `spread_sealed`。
SEALED_NOT_INGESTED: Final = "NOT_INGESTED"

_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_SYMBOL: Final = re.compile(r"[A-Z]{6}")
_DECIMAL: Final = re.compile(r"(0|[1-9][0-9]*)(\.[0-9]+)?")


def _require_hex64(value: object, label: str) -> None:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise KernelValueError(f"{label} must be 64 lowercase hex characters")


def _require_count(value: object, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise KernelValueError(f"{label} must be an int >= 0")


@dataclass(frozen=True, slots=True)
class SymbolPartition:
    """1 通貨の分け方（期間の分け方 × 曜日の種類の組。第5.4節の段 4）。"""

    period_split: str
    kind_set: str

    def __post_init__(self) -> None:
        if self.period_split not in PERIOD_SPLITS:
            raise KernelValueError(
                f"the period split must be one of {PERIOD_SPLITS}, got {self.period_split!r}"
            )
        if self.kind_set not in KIND_SETS:
            raise KernelValueError(
                f"the kind set must be one of {sorted(KIND_SETS)}, got {self.kind_set!r}"
            )

    def allows(self, period: str, kind: str) -> bool:
        """期間の名前と曜日の種類が、この分け方で書けるものか。"""
        period_ok = period == "all" if self.period_split == "all" else period in RESEARCH_YEARS
        return period_ok and kind in KIND_SETS[self.kind_set]

    def material(self) -> dict[str, str]:
        return {"period_split": self.period_split, "kind_set": self.kind_set}


@dataclass(frozen=True, slots=True)
class TableRow:
    """値の表の 1 行（1 つのマス）。"""

    symbol: str
    period: str
    kind: str
    slot: int
    value: Decimal
    tick_days: int
    column_days: int
    both_days: int

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str) or not _SYMBOL.fullmatch(self.symbol):
            raise KernelValueError("TableRow.symbol must be a currency pair name")
        if not isinstance(self.period, str) or not (
            self.period == "all" or self.period in RESEARCH_YEARS
        ):
            raise KernelValueError(
                "TableRow.period must be 'all' or a year of the research period (2017-2023)"
            )
        if not isinstance(self.kind, str) or not any(
            self.kind in kinds for kinds in KIND_SETS.values()
        ):
            raise KernelValueError("TableRow.kind must be a kind of a kind set")
        if (
            isinstance(self.slot, bool)
            or not isinstance(self.slot, int)
            or not 0 <= self.slot < SLOTS_PER_DAY
        ):
            raise KernelValueError(f"TableRow.slot must be an int in 0..{SLOTS_PER_DAY - 1}")
        if not isinstance(self.value, Decimal) or not self.value.is_finite() or self.value < 0:
            raise KernelValueError("TableRow.value must be a finite Decimal >= 0")
        for name in ("tick_days", "column_days", "both_days"):
            _require_count(getattr(self, name), f"TableRow.{name}")
        if self.tick_days + self.column_days + self.both_days == 0:
            raise KernelValueError("TableRow must count at least one observed trading day")

    @property
    def key(self) -> tuple[str, str, str, int]:
        return (self.symbol, self.period, self.kind, self.slot)


def value_text(value: Decimal) -> str:
    """値の書き方（指数を使わない十進の文字列。桁は表を作るツールが決めたまま）。"""
    return format(value, "f")


def _row_text(row: TableRow) -> list[str]:
    return [
        row.symbol,
        row.period,
        row.kind,
        str(row.slot),
        value_text(row.value),
        str(row.tick_days),
        str(row.column_days),
        str(row.both_days),
    ]


def _sorted(rows: Iterable[TableRow]) -> list[TableRow]:
    return sorted(rows, key=lambda row: row.key)


def table_csv_bytes(rows: Iterable[TableRow]) -> bytes:
    """表の CSV のバイト列（UTF-8・LF・通貨ペア → 期間 → 曜日の種類 → 区分の順）。"""
    lines = [",".join(TABLE_COLUMNS)]
    lines.extend(",".join(_row_text(row)) for row in _sorted(rows))
    return ("\n".join(lines) + "\n").encode("utf-8")


def rows_from_csv(text: str) -> list[TableRow]:
    """`table_csv_bytes` の書いた表を読む。形が違えば `KernelValueError`（行の番号だけを書く）。"""
    lines = text.split("\n")
    if not lines or lines[0] != ",".join(TABLE_COLUMNS):
        raise KernelValueError("the table file has an unexpected header")
    if lines[-1] != "":
        raise KernelValueError("the table file must end with a newline")
    rows: list[TableRow] = []
    for number, line in enumerate(lines[1:-1], start=2):
        cells = line.split(",")
        if len(cells) != len(TABLE_COLUMNS):
            raise KernelValueError(f"line {number} does not have {len(TABLE_COLUMNS)} columns")
        symbol, period, kind, slot, value, tick_days, column_days, both_days = cells
        if not _DECIMAL.fullmatch(value) or not all(
            item.isdigit() and item.isascii() for item in (slot, tick_days, column_days, both_days)
        ):
            raise KernelValueError(f"line {number} cannot be read as numbers")
        try:
            rows.append(
                TableRow(
                    symbol=symbol,
                    period=period,
                    kind=kind,
                    slot=int(slot),
                    value=decimal_from_str(value),
                    tick_days=int(tick_days),
                    column_days=int(column_days),
                    both_days=int(both_days),
                )
            )
        except KernelValueError as error:
            raise KernelValueError(f"line {number} is malformed: {error}") from None
    return rows


def _check_rows(rows: list[TableRow], partitions: Mapping[str, SymbolPartition]) -> None:
    keys = [row.key for row in rows]
    if len(set(keys)) != len(keys):
        raise KernelValueError("the table has two rows for the same cell")
    for row in rows:
        partition = partitions.get(row.symbol)
        if partition is None:
            raise KernelValueError(f"the table has rows of {row.symbol} without its partition")
        if not partition.allows(row.period, row.kind):
            raise KernelValueError(
                f"a row of {row.symbol} does not fit its partition "
                f"({partition.period_split} x {partition.kind_set})"
            )
    missing = sorted(set(partitions) - {row.symbol for row in rows})
    if missing:
        raise KernelValueError(f"the table has no rows for {missing}")


def _research_part(
    rows: Iterable[TableRow],
    partitions: Mapping[str, SymbolPartition],
    params: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "schema": RESEARCH_PART_SCHEMA,
        "research_period": list(RESEARCH_PERIOD),
        "partitions": {symbol: partitions[symbol].material() for symbol in sorted(partitions)},
        "params": dict(params),
        "rows": [_row_text(row) for row in _sorted(rows)],
    }


def research_part_digest(
    rows: Iterable[TableRow],
    partitions: Mapping[str, SymbolPartition],
    params: Mapping[str, Any],
) -> str:
    """研究の期間の部分のダイジェスト（表の行・通貨ごとの分け方・作り方の引数。材料のファイルの
    ハッシュと封印の部分を含まない）。"""
    listed = list(rows)
    _check_rows(listed, partitions)
    return digest(_research_part(listed, partitions, params)).hex


def identity_material(
    rows: Iterable[TableRow],
    partitions: Mapping[str, SymbolPartition],
    params: Mapping[str, Any],
    inputs: Mapping[str, Any],
) -> dict[str, Any]:
    """識別の材料（承認者・時刻を含まない）。封印の部分は未取り込みの形だけを作る。

    封印の部分を足した後継の版の材料は `spread_sealed.successor_identity` が作る（実装 PR 7）。
    """
    listed = list(rows)
    return {
        "schema": IDENTITY_SCHEMA,
        "research_part_digest": research_part_digest(listed, partitions, params),
        "partitions": {symbol: partitions[symbol].material() for symbol in sorted(partitions)},
        "params": dict(params),
        "inputs": dict(inputs),
        "rows": len(listed),
        "sealed_part": {"status": SEALED_NOT_INGESTED},
    }


def version_id(identity: Mapping[str, Any]) -> str:
    """表の版の識別子（識別の材料の正規化 JSON の SHA-256。16 進 64 文字）。"""
    return digest(dict(identity)).hex


# --- run が読む側 ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SpreadTableRef:
    """表の版の参照（研究ポリシーの比較の前提と実験設定が書く 2 つの値。D50 第6.1節・決定 P8）。

    `version_id` は表の版の全体の識別子、`research_part_digest` は研究の期間の部分のダイジェスト。
    どちらも 16 進 64 文字の小文字（スワップの `SwapTableRef` と同じ形）。
    """

    version_id: str
    research_part_digest: str

    def __post_init__(self) -> None:
        _require_hex64(self.version_id, "SpreadTableRef.version_id")
        _require_hex64(self.research_part_digest, "SpreadTableRef.research_part_digest")


@dataclass(frozen=True, slots=True)
class SpreadCell:
    """1 つのマスの幅（価格の単位）と、材料ごとの観測のある取引日の数。どのマスも仮定付き。"""

    value: Decimal
    tick_days: int
    column_days: int
    both_days: int


@dataclass(frozen=True, slots=True)
class SealedSpreadCells:
    """最終検証の run の、封印の期間の部分（1 通貨。D50 第6.3節の P13。実装 PR 8）。

    `period` は許可の週がつながった区間、`values` は `(曜日の種類, 15 分の区分)` から価格の単位の
    幅への写像。材料の件数は持たない（出さない。第6.3.1節の v0.10 の注記）。値は表示しない。
    """

    symbol: str
    period: Interval
    values: Mapping[tuple[str, int], Decimal] = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str) or not _SYMBOL.fullmatch(self.symbol):
            raise KernelValueError("SealedSpreadCells.symbol must be a currency pair name")
        if not isinstance(self.period, Interval) or _in_research_period(self.period.start):
            raise KernelValueError("SealedSpreadCells.period must lie after the research period")
        object.__setattr__(self, "values", MappingProxyType(dict(self.values)))
        if not self.values or not all(
            isinstance(value, Decimal) and value.is_finite() and value >= 0
            for value in self.values.values()
        ):
            raise KernelValueError("SealedSpreadCells.values must be finite Decimals >= 0")

    def covers(self, symbol: str, moment: UtcTime) -> bool:
        return symbol == self.symbol and self.period.start <= moment < self.period.end


@dataclass(frozen=True, slots=True)
class SpreadTable:
    """承認済みの表の版を読み込んだもの（D50 第6.1節）。

    `partitions` は通貨ペアから分け方、`cells` は `(通貨ペア, 期間, 曜日の種類, 区分)` から
    マスへの写像。値を埋めない（無いマスは `cell` が `None` を返す。どの時刻のマスを引くかと、
    無いときの扱いはエンジンの PR 3 が決める。D50 第4.3節の能力検査 (4)）。
    `sealed` は最終検証の run だけが持つ封印の期間の部分（実装 PR 8）。研究期間の時刻は `cells`、
    封印の期間の時刻は `sealed` から引く。
    """

    ref: SpreadTableRef
    partitions: Mapping[str, SymbolPartition]
    cells: Mapping[tuple[str, str, str, int], SpreadCell] = field(repr=False)
    sealed: SealedSpreadCells | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.ref, SpreadTableRef):
            raise KernelValueError("SpreadTable.ref must be a SpreadTableRef")
        object.__setattr__(self, "partitions", MappingProxyType(dict(self.partitions)))
        object.__setattr__(self, "cells", MappingProxyType(dict(self.cells)))
        if not self.partitions:
            raise KernelValueError("SpreadTable.partitions must not be empty")
        for symbol, partition in self.partitions.items():
            if not isinstance(partition, SymbolPartition):
                raise KernelValueError(f"the partition of {symbol} must be a SymbolPartition")
        rows = [
            TableRow(
                symbol=key[0],
                period=key[1],
                kind=key[2],
                slot=key[3],
                value=cell.value,
                tick_days=cell.tick_days,
                column_days=cell.column_days,
                both_days=cell.both_days,
            )
            for key, cell in self.cells.items()
        ]
        _check_rows(rows, self.partitions)
        if self.sealed is not None:
            chosen = self.partitions.get(self.sealed.symbol)
            # 封印の期間の分け方は、期間 1 つと、研究期間の表の曜日の種類（PR 7 の 1 回目の 3 =
            # A）。
            if chosen is None or chosen.period_split != "all":
                raise KernelValueError("the sealed part needs an undivided-period partition")
            kinds = KIND_SETS[chosen.kind_set]
            if not all(
                kind in kinds and 0 <= slot < SLOTS_PER_DAY for kind, slot in self.sealed.values
            ):
                raise KernelValueError("a sealed cell does not fit the partition")

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(sorted(self.partitions))

    def material_days(self, symbol: str) -> tuple[int, int, int]:
        """通貨の全部のマスの、材料ごとの観測のある取引日の数の和（tick だけ・列だけ・両方）。

        マスと取引日の組の数で、値ではない（決定 P9 の「件数」。D50 第6.1節の仮定の中身の書き分け。
        実装 PR 4 の確認ページ 2 回目の答え 3 = B）。表に無い通貨は 0。封印の期間の部分は数えない
        （件数を持たない。第6.3.1節の v0.10 の注記）。
        """
        tick = column = both = 0
        for key, cell in self.cells.items():
            if key[0] == symbol:
                tick += cell.tick_days
                column += cell.column_days
                both += cell.both_days
        return tick, column, both

    def cell(self, symbol: str, period: str, kind: str, slot: int) -> SpreadCell | None:
        """マスの幅（無ければ `None`。値を埋めない）。"""
        return self.cells.get((symbol, period, kind, slot))

    def in_sealed_part(self, symbol: str, moment: UtcTime) -> bool:
        """時刻が、封印の期間の部分から引く時刻か（研究の run の表ではいつも偽）。"""
        return self.sealed is not None and self.sealed.covers(symbol, moment)

    def period_at(self, symbol: str, moment: UtcTime) -> str | None:
        """時刻が入る期間の名前（表が覆わない時刻・通貨は `None`。D50 第4.3節の能力検査 (2)）。

        研究期間の表が覆うのは、UTC の研究期間（`RESEARCH_PERIOD`）の中の時刻だけ（表を作るツールが
        材料を研究期間で切るのと同じ。D50 第5.4節の段 3）。年ごとの分け方では、さらに取引日の名前の
        年が研究期間の年であること（D50 の実装 PR 3 の仮置き）。最終検証の run では、許可の週の時刻
        も覆う（期間は 1 つだけ）。
        """
        if self.in_sealed_part(symbol, moment):
            return "all"
        partition = self.partitions.get(symbol)
        if partition is None or not _in_research_period(moment):
            return None
        period = period_of(partition.period_split, trading_slot_of(moment))
        return period if partition.allows(period, KIND_SETS[partition.kind_set][0]) else None

    def cell_at(self, symbol: str, moment: UtcTime) -> SpreadCell | None:
        """時刻を含むマスの幅（D50 第4.3節。無ければ `None`。値を埋めない）。

        マスは `common.trading_slot` の関数で決める（表を作るツールと同じ関数。第9.3節）。表が
        覆わない時刻、どの曜日の種類にも入らない時刻（金曜 17 時〜日曜 17 時）、表に行の無いマスは
        `None`。
        """
        period = self.period_at(symbol, moment)
        if period is None:
            return None
        slot = trading_slot_of(moment)
        kind = kind_of(self.partitions[symbol].kind_set, slot)
        if kind is None:
            return None
        if self.sealed is not None and self.sealed.covers(symbol, moment):
            value = self.sealed.values.get((kind, slot.slot))
            # 封印の期間の件数は持たないので 0 と書く（どこにも出さない）。
            return None if value is None else SpreadCell(value, 0, 0, 0)
        return self.cell(symbol, period, kind, slot.slot)


def _in_research_period(moment: UtcTime) -> bool:
    """時刻が UTC の研究期間（`RESEARCH_PERIOD` の半開区間）の中か。"""
    start, end = RESEARCH_PERIOD
    day = moment.value.date().isoformat()
    return start <= day < end


@dataclass(frozen=True, slots=True)
class SpreadTableUnavailable:
    """表の版を読めなかったこと（無い・承認前・識別子と中身が合わない・ハッシュが合わない）。

    `cause` は人が読む理由（値を含めない。識別子と件数だけ。決定 P9）。
    """

    ref: SpreadTableRef
    cause: str

    def __post_init__(self) -> None:
        if not isinstance(self.ref, SpreadTableRef):
            raise KernelValueError("SpreadTableUnavailable.ref must be a SpreadTableRef")
        if not isinstance(self.cause, str) or not self.cause:
            raise KernelValueError("SpreadTableUnavailable.cause must be a non-empty str")
