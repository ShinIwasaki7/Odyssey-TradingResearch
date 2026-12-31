"""幅の表の版の形と、承認済みの表の版を読む口（D50 第6.1節・決定 P8・P9。第11節の PR 2）のテスト。

人工の表だけを使う（値はすべて架空。本物の表の版と `data/spread_tables` は読まない）。表の版が無い・
承認前・識別子や研究の期間の部分のダイジェストの不一致・表のハッシュ違い・行の誤りで読めないこと、
読めない理由の文に値を書かないことを確かめる。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.marketdata.adapters.spread_table_store import load_spread_table
from odyssey_fx.marketdata.domain import spread_table as sp

#: 架空のマスの値（本物のスプレッドではない）。理由の文に出ないことを確かめるための目印。
MARK: Final = "0.0123457"
PARAMS: Final = {"delta": "11/200", "z": "2", "p": "1/2", "n": 331, "representative": "first"}
INPUTS: Final = {"calendar": {"sha256": "c" * 64}, "tool_sha256": "d" * 64}


def _rows() -> list[sp.TableRow]:
    return [
        sp.TableRow("USDJPY", "all", "first", 0, Decimal(MARK), 3, 1, 0),
        sp.TableRow("USDJPY", "all", "middle", 0, Decimal("0.0020000"), 0, 4, 2),
        sp.TableRow("EURUSD", "2019", "mon", 95, Decimal("0.0000150"), 0, 5, 0),
    ]


def _partitions() -> dict[str, sp.SymbolPartition]:
    return {
        "USDJPY": sp.SymbolPartition("all", "3"),
        "EURUSD": sp.SymbolPartition("year", "5"),
    }


def _write(
    root: Path,
    rows: list[sp.TableRow] | None = None,
    *,
    approval: Any = None,
    approved: bool = True,
) -> sp.SpreadTableRef:
    """表を作るツールと同じ識別子の計算で、人工の表の版を `root` に書く。"""
    rows = _rows() if rows is None else rows
    identity = sp.identity_material(rows, _partitions(), PARAMS, INPUTS)
    ref = sp.SpreadTableRef(
        version_id=sp.version_id(identity), research_part_digest=identity["research_part_digest"]
    )
    directory = root / ref.version_id
    directory.mkdir(parents=True)
    table = sp.table_csv_bytes(rows)
    (directory / sp.TABLE_FILE).write_bytes(table)
    if approval is None and approved:
        approval = {"by": "人工の承認者", "at_utc": "2026-12-20T00:00:00Z"}
    manifest = {
        "schema": sp.MANIFEST_SCHEMA,
        "id": ref.version_id,
        "research_part_digest": ref.research_part_digest,
        "identity": identity,
        "table": {
            "file": sp.TABLE_FILE,
            "sha256": hashlib.sha256(table).hexdigest(),
            "rows": len(rows),
        },
        "approval": approval,
    }
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return ref


def _manifest_path(root: Path, ref: sp.SpreadTableRef) -> Path:
    return root / ref.version_id / "manifest.json"


def _edit_manifest(root: Path, ref: sp.SpreadTableRef, **changes: Any) -> None:
    path = _manifest_path(root, ref)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest.update(changes)
    path.write_text(json.dumps(manifest), encoding="utf-8")


def _cause(root: Path, ref: sp.SpreadTableRef) -> str:
    loaded = load_spread_table(root, ref)
    assert isinstance(loaded, sp.SpreadTableUnavailable), loaded
    # 読めない理由の文に値を書かない（決定 P9）。
    assert MARK not in loaded.cause and "0.0123" not in loaded.cause
    return loaded.cause


def test_an_approved_version_is_read_with_its_cells_and_partitions(tmp_path: Path) -> None:
    ref = _write(tmp_path)
    table = load_spread_table(tmp_path, ref)
    assert isinstance(table, sp.SpreadTable)
    assert table.ref == ref
    assert table.symbols == ("EURUSD", "USDJPY")
    assert table.partitions["EURUSD"] == sp.SymbolPartition("year", "5")
    cell = table.cell("USDJPY", "all", "first", 0)
    assert cell == sp.SpreadCell(Decimal(MARK), 3, 1, 0)
    # 値を埋めない（無いマスは None）。
    assert table.cell("USDJPY", "all", "last", 0) is None
    assert table.cell("GBPJPY", "all", "first", 0) is None


def test_the_identifier_and_the_research_part_digest_are_fixed_for_a_fixed_table() -> None:
    """同じ人工の表からは同じ識別子（形を変えたら、この固定値が変わって気づける）。"""
    identity = sp.identity_material(_rows(), _partitions(), PARAMS, INPUTS)
    assert identity["research_part_digest"] == sp.research_part_digest(
        reversed(_rows()), _partitions(), PARAMS
    )
    assert identity["research_part_digest"] == (
        "5c72ed676b68b5ce0d4977c3b79ca5c85590b022cfec2ef22e04ddec6b21d1a0"
    )
    assert sp.version_id(identity) == (
        "39fc588f26a8c88cabbf63ab5a7a63bf7138f692eba7a35c98762f20c7ae6e2f"
    )


def test_the_research_part_digest_does_not_depend_on_the_material_hashes() -> None:
    # 材料のファイルのハッシュ（入力）は識別子に入り、研究の期間の部分には入らない。
    one = sp.identity_material(_rows(), _partitions(), PARAMS, INPUTS)
    two = sp.identity_material(_rows(), _partitions(), PARAMS, {**INPUTS, "tool_sha256": "e" * 64})
    assert one["research_part_digest"] == two["research_part_digest"]
    assert sp.version_id(one) != sp.version_id(two)
    changed = sp.identity_material(_rows(), _partitions(), {**PARAMS, "n": 332}, INPUTS)
    assert changed["research_part_digest"] != one["research_part_digest"]


def test_a_missing_version_cannot_be_read(tmp_path: Path) -> None:
    ref = sp.SpreadTableRef(version_id="a" * 64, research_part_digest="b" * 64)
    assert "does not exist" in _cause(tmp_path, ref)


def test_an_unapproved_version_cannot_be_read(tmp_path: Path) -> None:
    ref = _write(tmp_path, approved=False)
    assert "not approved" in _cause(tmp_path, ref)


@pytest.mark.parametrize(
    "approval", [{"by": " ", "at_utc": "2026-12-20T00:00:00Z"}, {"by": "x"}, "yes"]
)
def test_a_malformed_approval_cannot_be_read(tmp_path: Path, approval: Any) -> None:
    ref = _write(tmp_path, approval=approval)
    assert "approval" in _cause(tmp_path, ref)


def test_a_reference_with_another_research_part_digest_cannot_be_read(tmp_path: Path) -> None:
    ref = _write(tmp_path)
    other = sp.SpreadTableRef(version_id=ref.version_id, research_part_digest="b" * 64)
    assert "research-period digest" in _cause(tmp_path, other)


def test_a_version_under_another_identifier_cannot_be_read(tmp_path: Path) -> None:
    ref = _write(tmp_path)
    other = sp.SpreadTableRef(version_id="a" * 64, research_part_digest=ref.research_part_digest)
    shutil.copytree(tmp_path / ref.version_id, tmp_path / other.version_id)
    assert "does not hash to its identifier" in _cause(tmp_path, other)


def test_a_table_file_with_another_hash_cannot_be_read(tmp_path: Path) -> None:
    ref = _write(tmp_path)
    path = tmp_path / ref.version_id / sp.TABLE_FILE
    path.write_bytes(path.read_bytes().replace(MARK.encode(), b"0.0123458"))
    assert "does not match its recorded digest" in _cause(tmp_path, ref)


def test_a_missing_table_file_cannot_be_read(tmp_path: Path) -> None:
    ref = _write(tmp_path)
    (tmp_path / ref.version_id / sp.TABLE_FILE).unlink()
    assert "missing" in _cause(tmp_path, ref)


def test_a_table_file_that_does_not_reproduce_the_digest_cannot_be_read(tmp_path: Path) -> None:
    # 値を書き換え、manifest の表のハッシュも合わせた（識別の材料は元のまま）。
    ref = _write(tmp_path)
    path = tmp_path / ref.version_id / sp.TABLE_FILE
    data = path.read_bytes().replace(MARK.encode(), b"0.0123458")
    path.write_bytes(data)
    _edit_manifest(
        tmp_path,
        ref,
        table={"file": sp.TABLE_FILE, "sha256": hashlib.sha256(data).hexdigest(), "rows": 3},
    )
    assert "do not reproduce" in _cause(tmp_path, ref)


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        # 2024 年以降の期間の名前（研究期間の外）は読まない。
        ("USDJPY,2024,first,0,0.0010000,1,0,0", "line 5 is malformed"),
        # 分け方（USDJPY は全期間 1 つ × 曜日の種類 3 つ）に合わない行。
        ("USDJPY,all,mon,1,0.0010000,1,0,0", "does not fit its partition"),
        # 負の値・区分の外・観測の無いマス・列の数の誤り。
        ("USDJPY,all,first,1,-0.0010000,1,0,0", "cannot be read as numbers"),
        ("USDJPY,all,first,96,0.0010000,1,0,0", "line 5 is malformed"),
        ("USDJPY,all,first,1,0.0010000,0,0,0", "line 5 is malformed"),
        ("USDJPY,all,first,1,0.0010000,1,0", "columns"),
    ],
)
def test_a_malformed_row_cannot_be_read(tmp_path: Path, row: str, expected: str) -> None:
    ref = _write(tmp_path)
    path = tmp_path / ref.version_id / sp.TABLE_FILE
    data = path.read_bytes() + (row + "\n").encode()
    path.write_bytes(data)
    _edit_manifest(
        tmp_path,
        ref,
        table={"file": sp.TABLE_FILE, "sha256": hashlib.sha256(data).hexdigest(), "rows": 4},
    )
    identity = json.loads(_manifest_path(tmp_path, ref).read_text(encoding="utf-8"))["identity"]
    identity["rows"] = 4
    _edit_manifest(tmp_path, ref, identity=identity)
    # 識別の材料を書き換えたので、識別子の照合より先に行の誤りで止まる形にはならない。行の誤りを
    # 確かめるため、識別子も作り直した版として読む。
    moved = sp.SpreadTableRef(
        version_id=sp.version_id(identity), research_part_digest=ref.research_part_digest
    )
    (tmp_path / ref.version_id).rename(tmp_path / moved.version_id)
    _edit_manifest(tmp_path, moved, id=moved.version_id)
    assert expected in _cause(tmp_path, moved)


def test_the_manifest_of_a_version_does_not_hold_values(tmp_path: Path) -> None:
    ref = _write(tmp_path)
    assert MARK not in _manifest_path(tmp_path, ref).read_text(encoding="utf-8")


def test_the_domain_types_reject_malformed_values() -> None:
    with pytest.raises(KernelValueError):
        sp.SpreadTableRef(version_id="A" * 64, research_part_digest="b" * 64)
    with pytest.raises(KernelValueError):
        sp.SymbolPartition("month", "3")
    with pytest.raises(KernelValueError):
        sp.TableRow("USDJPY", "2016", "first", 0, Decimal(1), 1, 0, 0)
    with pytest.raises(KernelValueError, match="two rows"):
        sp.research_part_digest([*_rows(), _rows()[0]], _partitions(), PARAMS)
    with pytest.raises(KernelValueError, match="no rows"):
        sp.research_part_digest(
            _rows(), {**_partitions(), "GBPJPY": sp.SymbolPartition("all", "3")}, PARAMS
        )
