"""識別の材料の封印の部分（D29 §3.9.5、仮置き 153【決定】、W5）。人工の値だけを使う。

- 未取り込み（`NOT_INGESTED`）の形と識別子は今と同じ（固定値は `tests/unit/tools/test_swap_ingest_
  table.py`の `FIXED_VERSION_ID`。版管理の 2 つの承認済みの版の manifest も今の形のまま照らせる）。
- 取り込み済み（`INGESTED`）は partition ごとの行の数とハッシュだけを持ち、研究の期間の部分のダイ
  ジェストと0 で埋めた行は変えない。ファイルが 1 バイト違えば（ハッシュが違えば）別の識別子。
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.marketdata.domain.swap_table import (
    IngestedSealedPart,
    SealedPartitionEntry,
    TableRow,
    identity_material,
    period_table,
    sealed_part_of,
    version_id,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
ROWS = [
    TableRow(date(2023, 12, 27), "USDJPY", "LONG", Decimal("3.75"), False),
    TableRow(date(2023, 12, 27), "USDJPY", "SHORT", Decimal("0"), True),
]
ENTRY = SealedPartitionEntry("USDJPY", "HOLDOUT_SINCE_2024", "20240101T0000Z", 8, "a" * 64)
PART = IngestedSealedPart("fx_ny17_oanda", 2, (ENTRY,))


def _identity(status: str, part: IngestedSealedPart | None) -> dict[str, object]:
    return identity_material(
        ROWS,
        source_sha256="0" * 64,
        rules_id="oanda_tokyo",
        rules_version=1,
        calendar_id="fx_ny17_oanda",
        calendar_version=1,
        symbol_map={"USD/JPY": "USDJPY"},
        periods=period_table(date(2019, 4, 1), date(2020, 5, 1)),
        early_period_method="UNSELECTED",
        sealed_status=status,
        sealed_part=part,
    )


def test_the_ingested_form_changes_only_the_sealed_part() -> None:
    before = _identity("NOT_INGESTED", None)
    after = _identity("INGESTED", PART)
    assert before["sealed_part"] == {"status": "NOT_INGESTED"}
    assert after["sealed_part"] == {
        "status": "INGESTED",
        "calendar": {"id": "fx_ny17_oanda", "version": 2},
        "partitions": [["USDJPY", "HOLDOUT_SINCE_2024", "20240101T0000Z", 8, "a" * 64]],
    }
    assert {k: v for k, v in before.items() if k != "sealed_part"} == {
        k: v for k, v in after.items() if k != "sealed_part"
    }
    assert version_id(before) != version_id(after)


def test_a_partition_with_another_hash_gives_another_identifier() -> None:
    other = IngestedSealedPart(
        "fx_ny17_oanda",
        2,
        (SealedPartitionEntry("USDJPY", "HOLDOUT_SINCE_2024", "20240101T0000Z", 8, "b" * 64),),
    )
    assert version_id(_identity("INGESTED", PART)) != version_id(_identity("INGESTED", other))
    assert version_id(_identity("INGESTED", PART)) == version_id(_identity("INGESTED", PART))


def test_the_sealed_part_round_trips_through_the_material() -> None:
    assert sealed_part_of({"status": "NOT_INGESTED"}) is None
    assert sealed_part_of(PART.material()) == PART
    assert ENTRY.relative_path == "sealed/USDJPY/HOLDOUT_SINCE_2024/20240101T0000Z.csv"


@pytest.mark.parametrize(
    "material",
    [
        {"status": "NOT_INGESTED", "partitions": []},
        {"status": "INGESTED", "calendar": {"id": "x", "version": 2}, "partitions": []},
        {"status": "INGESTED", "calendar": {"id": "x", "version": 2}, "partitions": [["USDJPY"]]},
        {"status": "OTHER"},
        None,
    ],
)
def test_a_malformed_sealed_part_is_refused(material: object) -> None:
    with pytest.raises(KernelValueError):
        sealed_part_of(material)


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("usdjpy", "HOLDOUT_SINCE_2024", "20240101T0000Z", 8, "a" * 64), "symbol"),
        (("USDJPY", "RESEARCH_HISTORY", "20240101T0000Z", 8, "a" * 64), "access_class"),
        (("USDJPY", "HOLDOUT_SINCE_2024", "2024-01-01", 8, "a" * 64), "week_start"),
        (("USDJPY", "HOLDOUT_SINCE_2024", "20240101T0000Z", 7, "a" * 64), "rows"),
        (("USDJPY", "HOLDOUT_SINCE_2024", "20240101T0000Z", 8, "A" * 64), "sha256"),
    ],
)
def test_a_malformed_partition_entry_is_refused(args: tuple[object, ...], message: str) -> None:
    with pytest.raises(KernelValueError, match=message):
        SealedPartitionEntry(*args)  # type: ignore[arg-type]


def test_partitions_must_be_sorted_and_distinct() -> None:
    later = SealedPartitionEntry("USDJPY", "HOLDOUT_SINCE_2024", "20240107T2200Z", 10, "a" * 64)
    with pytest.raises(KernelValueError, match="sorted"):
        IngestedSealedPart("fx_ny17_oanda", 2, (later, ENTRY))
    with pytest.raises(KernelValueError, match="sorted"):
        IngestedSealedPart("fx_ny17_oanda", 2, (ENTRY, ENTRY))


def test_status_and_partitions_must_agree() -> None:
    with pytest.raises(KernelValueError):
        _identity("NOT_INGESTED", PART)
    with pytest.raises(KernelValueError):
        _identity("INGESTED", None)


def test_the_tracked_approved_versions_keep_their_identifiers() -> None:
    """版管理の承認済みの版は、今の形のまま識別子と合う。

    封印の部分を取り込んでいない版（未取り込み）と、取り込んだ後継の版（D29 §3.9）の両方を含む。
    取り込んだ版は、封印の部分の記述が読み直しても同じ形に戻ることも確かめる。
    読むのは版管理の `manifest.json`（値を含まない）だけで、`table.csv` と `sealed/` は開かない。
    """
    manifests = sorted((REPO_ROOT / "data" / "swap_tables").glob("*/manifest.json"))
    assert len(manifests) >= 2
    for path in manifests:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        identity = manifest["identity"]
        part = sealed_part_of(identity["sealed_part"])
        if part is not None:
            assert part.material() == identity["sealed_part"]
        assert version_id(identity) == manifest["id"] == path.parent.name
