"""値の版の形と識別子の計算（D29 §3.6、仮置き 10・25・39・45【決定】）。

**置き場について（D29-16 (a)【決定】）**: 本モジュールは今は `tools/` に置き、エンジンの PR（PR 3）
で `src/` へ移す。移した後は道具がそれを import する形に向け直す。移す前後で、同じ人工の値の版の識
別子が変わらないことを試験（`tests/unit/tools/test_swap_ingest_table.py` の固定値）で確かめる。エン
ジン（読む側）と道具（書く側）が別々に計算しないよう、形と識別子の計算はこのモジュールにだけ置く。

- 表（`table.csv`。版管理の外）: 1 行 = 日付 × 通貨ペア × 向き。列
  は `trade_date`・`symbol`・`side`・`value`・`assumed`。0 で埋めた行の `value` は `0`。仮定付きの理
  由の列は持たない（仮置き 24【決定】）。
- 識別子: 識別の材料（`identity`）の正規化 JSON の SHA-256（`odyssey_fx.common.canonical.digest`）。
  取得時刻・承認者・検査の報告を含まない（仮置き 10【決定】）。
- 研究の期間の部分のダイジェスト: 2017-01-01〜2023-12-31 の行・規則の版・通貨ペアの対応の表・期間ご
  との確認済み／仮定付きの表・2017-01〜2019-03 の作り方から作り、原ファイルのハッシュと封印の部分を
  含まない（仮置き 25【決定】）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final

from odyssey_fx.common.canonical import digest

__all__ = [
    "EARLY_PERIOD_UNSELECTED",
    "IDENTITY_SCHEMA",
    "RESEARCH_PART_END",
    "SEALED_NOT_INGESTED",
    "SIDES",
    "TABLE_COLUMNS",
    "TableRow",
    "identity_material",
    "period_table",
    "research_part_digest",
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
#: 封印の部分の取り込みの状態（D29-14 (a)・仮置き 45【決定】。PR 2b で取り込むまで）。
SEALED_NOT_INGESTED: Final = "NOT_INGESTED"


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
) -> dict[str, Any]:
    """値の版の識別の材料（仮置き 10・45【決定】。取得時刻・承認者・検査の報告を含まない）。"""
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
        "sealed_part": {"status": sealed_status},
    }


def version_id(identity: Mapping[str, Any]) -> str:
    """値の版の識別子（識別の材料の正規化 JSON の SHA-256。16 進 64 文字）。"""
    return digest(dict(identity)).hex
