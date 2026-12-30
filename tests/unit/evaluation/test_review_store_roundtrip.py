"""採用審査の記録の往復の固定（D35 §4.3 の PR 1-4 の 1b の (ii)・2。付録 A の SWAP-5・TEST-06）。

リファクタリング（D35 の段階 2・3）の前後で、採用審査の 2 つの記録のバイト列と読み戻した値が
変わらないことを守る。**採用審査の手順の振る舞いは固定しない**（記録の中身だけ。決定 6）。

- 審査台帳の行（`research/adoption_reviews.jsonl`。`review_store` の `review_line_bytes` で書き、
  `read_review_ledger_file` で読む）: 規則の版 1 の行（行はすべて今までの形 `CostFitRow`）と、規則の
  版 3 で計上した run の行 3 が 3 項目を足した形 `SwapModeledFitRow` を持つ行の 2 行。書く → 読む →
  同じ値 → もう一度書くと同じバイト列、かつ期待値のファイルとバイト列で同じ。
- 数値の記録（`review/<乱数>/review_record.json`。`write_review_record` が書く）のうち、適合の検査の
  部分（`app/adoption_review.py` の `_fit_payload`・`_fit_row_payload` が作る形）: 計上した run の
  行 3 だけが `row`・`outcome`・`capabilities` の後に `swap_modeled`・`swap_table_version_id`・
  `swap_assumed_total` を足すこと（作った辞書の項目の並び）と、書いたファイルのバイト列。

**そのまま固定した、設計書の文と違って見える点**: D35 §4.3 の PR 1-4 の 1b は「JSON の項目の並び
（`row`・`outcome`・`capabilities` の後に `swap_*`）がそのまま保存物」と書くが、今のコードでは、
審査台帳の行は正規化エンコード（キーの昇順）で、数値の記録は `sort_keys=True` で書かれるので、
**保存されたバイト列の中の項目はキーの昇順に並ぶ**（`capabilities`・`outcome`・`row`・
`swap_assumed_total`・…）。辞書の項目の並びは `_fit_row_payload` の戻り値でだけ見える。直さずに、
両方をそのまま固定する。

値はすべて人工で、実データ・成績・2024 年以降の市場の値を持たない。乱数の保存先の名前（審査の
乱数）はテストの中の固定の文字列を渡す。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Final

from odyssey_fx.app.adoption_review import _fit_payload, _fit_row_payload
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.ids import ExperimentId
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.evaluation.adapters.review_store import (
    ADOPTION_REVIEW_LEDGER_PATH,
    REVIEW_DIRECTORY,
    REVIEW_RECORD_FILE,
    ReviewAppendOutcome,
    ReviewLedgerContents,
    append_review_ledger_file,
    read_review_ledger_file,
    write_review_record,
)
from odyssey_fx.evaluation.domain.adoption_review import (
    AdoptionReviewLine,
    Capability,
    CostFitMeasures,
    CostFitResult,
    CostFitRow,
    CostModelRow,
    FitOutcome,
    ReviewResult,
    SwapModeledFitRow,
)
from odyssey_fx.evaluation.domain.variant import Paired
from tests.fixtures.evaluation.adoption_review import review_entry, review_lines, rules_ref

#: 期待値の保存先のフォルダ（`test_fs_store_roundtrip.py` と同じ。本 PR の仮置き）。
GOLDEN: Final = Path(__file__).resolve().parents[2] / "golden" / "records" / "expected"

#: 人工の値の版の全体の識別子（16 進 64 文字）。
_VERSION_ID: Final = "6" * 64
#: 審査の乱数（数値の記録の保存先の名前）。人工の固定の文字列。
_NONCE: Final = "b" * 32


def _rows(*, modeled: bool) -> tuple[CostFitRow, ...]:
    """6 行の適合の検査（行 2 は能力が要る形。`modeled` なら行 3 が計上した run の形）。"""
    rows: list[CostFitRow] = []
    for row in CostModelRow:
        if row is CostModelRow.FIXED_SPREAD:
            rows.append(
                CostFitRow(
                    row=row,
                    outcome=FitOutcome.NEEDS_CAPABILITY,
                    capabilities=(Capability.SPREAD_VARIATION,),
                )
            )
        elif row is CostModelRow.SWAP_ROLLOVER and modeled:
            rows.append(
                SwapModeledFitRow(
                    row=row,
                    outcome=FitOutcome.FITS,
                    capabilities=(),
                    swap_modeled=True,
                    swap_table_version_id=_VERSION_ID,
                    swap_assumed_total=3,
                )
            )
        else:
            rows.append(CostFitRow(row=row, outcome=FitOutcome.FITS, capabilities=()))
    return tuple(rows)


def _lines() -> list[AdoptionReviewLine]:
    """審査台帳の 2 行（規則の版 1 の行と、版 3 で計上した run の行 3 を持つ行）。"""
    experiment = ExperimentId(digest("experiment review roundtrip"))
    first = review_entry(experiment, 1, result=ReviewResult.DEFERRED)
    first = replace(
        first, cost_model_fit=Paired(standard=_rows(modeled=False), candidate=_rows(modeled=False))
    )
    second = review_entry(
        experiment, 2, result=ReviewResult.PROCEED, ref=rules_ref(3, "rules v3"), nonce=_NONCE
    )
    second = replace(
        second,
        cost_model_fit=Paired(standard=_rows(modeled=True), candidate=_rows(modeled=True)),
    )
    return review_lines([first, second])


def _write_ledger(root: Path, lines: list[AdoptionReviewLine]) -> Path:
    """空の台帳（版管理に先に置く形）に 1 行ずつ追記する。"""
    path = root / ADOPTION_REVIEW_LEDGER_PATH
    path.parent.mkdir(parents=True)
    path.write_bytes(b"")
    for line in lines:
        appended = append_review_ledger_file(root, line)
        assert isinstance(appended, ReviewAppendOutcome), appended
    return path


def test_the_review_ledger_lines_round_trip_byte_for_byte(tmp_path: Path) -> None:
    lines = _lines()
    path = _write_ledger(tmp_path / "first", lines)
    data = path.read_bytes()
    assert data == (GOLDEN / "review_ledger.jsonl").read_bytes()
    contents = read_review_ledger_file(path)
    assert isinstance(contents, ReviewLedgerContents), contents
    assert list(contents.lines) == lines
    again = _write_ledger(tmp_path / "second", list(contents.lines))
    assert again.read_bytes() == data
    # 計上した run の行 3 は、読み戻しても項目を足した型のまま（SWAP-5 の (ii)）。
    modeled = [
        row
        for _, rows in contents.lines[1].entry.cost_model_fit.items()
        for row in rows
        if isinstance(row, SwapModeledFitRow)
    ]
    assert [row.row for row in modeled] == [CostModelRow.SWAP_ROLLOVER] * 2
    assert not any(
        isinstance(row, SwapModeledFitRow)
        for _, rows in contents.lines[0].entry.cost_model_fit.items()
        for row in rows
    )


def test_the_fit_row_payload_keeps_the_key_order_of_the_numeric_record() -> None:
    """数値の記録の行の辞書の項目の並び（行 3 の計上した形だけ 3 項目を後ろに足す）。"""
    plain, modeled = _rows(modeled=False), _rows(modeled=True)
    assert [list(_fit_row_payload(row)) for row in plain] == [
        ["row", "outcome", "capabilities"]
    ] * len(plain)
    swap = [_fit_row_payload(row) for row in modeled if isinstance(row, SwapModeledFitRow)]
    assert [list(item) for item in swap] == [
        [
            "row",
            "outcome",
            "capabilities",
            "swap_modeled",
            "swap_table_version_id",
            "swap_assumed_total",
        ]
    ]
    assert swap[0] == {
        "row": "SWAP_ROLLOVER",
        "outcome": "FITS",
        "capabilities": [],
        "swap_modeled": True,
        "swap_table_version_id": _VERSION_ID,
        "swap_assumed_total": 3,
    }


_MEASURES: Final = CostFitMeasures(
    fill_count=12,
    window_fill_count=3,
    fill_share=Decimal("0.25"),
    time_share=Decimal("0.1"),
    concentration_ratio=Decimal("2.5"),
    cost_total=Decimal("1234.5"),
    move_total=None,
    fixed_cost_share=Decimal("0"),
    crossing_trades=4,
    crossing_share=Decimal("0.5"),
    holding_median_trading_days=Decimal("1.5"),
    settlement_currency="JPY",
    account_currency="JPY",
)


def _record() -> dict[str, object]:
    """数値の記録の適合の検査の部分（組ごとに `_fit_payload` が作る形。ほかの項目は持たない）。"""
    return {
        "variants": {
            "standard": {
                "cost_model_fit": _fit_payload(CostFitResult(_rows(modeled=False), _MEASURES))
            },
            "candidate": {
                "cost_model_fit": _fit_payload(CostFitResult(_rows(modeled=True), _MEASURES))
            },
        }
    }


def test_the_numeric_record_bytes_and_digest_are_fixed(tmp_path: Path) -> None:
    out = tmp_path / "out"
    version = out / "runs" / "experiments" / "exp" / "v1"
    place, record_digest = write_review_record(out, version, _NONCE, _record(), "# 人工\n")
    assert place == version / REVIEW_DIRECTORY / _NONCE
    data = (place / REVIEW_RECORD_FILE).read_bytes()
    assert data == (GOLDEN / "review_record.json").read_bytes()
    # 審査台帳の `numeric_record_digest` は、書いたバイト列の SHA-256。
    assert record_digest == ContentDigest.sha256(hashlib.sha256(data).hexdigest())
    # 保存されたファイルの中の行の項目はキーの昇順（上の説明文の「そのまま固定した点」）。
    candidate = json.loads(data)["variants"]["candidate"]["cost_model_fit"]["rows"]
    (row3,) = [item for item in candidate if item["row"] == "SWAP_ROLLOVER"]
    assert list(row3) == sorted(row3)
