"""観測できない項目の一覧の画面出力（D03 §15.6 の 5 v1.25、D12-132 (a)、D12 §12.8-6 の決定）。

- 一覧は識別と版の見出しと、表 2 の 8 行（T1・T3・T4 だけ決定の文言）を持つ。
- MT5 経路の受入れ（`accept-mt5`）と、MT5 経路の snapshot の分類（`classify`）の画面出力の末尾に
  一覧が出る。
- 一覧は検査報告のファイルには入らない（報告のダイジェストと識別子は一覧で変わらない）。

人工データだけを使う（実価格・成績は読まない）。HistData 経路の分類で出ないことは
`test_data_cli.py` の `test_classify_of_a_histdata_snapshot_does_not_print_the_unobservable_list`。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from odyssey_fx.app import mt5 as mt5_app
from odyssey_fx.app.cli import summary
from odyssey_fx.app.cli.main import _write_snapshot, main
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.application.report_digest import integrity_report_text
from odyssey_fx.marketdata.domain.unobservable import (
    UNOBSERVABLE_ITEMS,
    UNOBSERVABLE_LIST_ID,
    UNOBSERVABLE_LIST_VERSION,
    UNOBSERVABLE_TITLE,
    unobservable_identity,
)
from odyssey_fx.marketdata.domain.verified_raw import VerifiedRawFile, VerifiedRawList
from tests.fixtures.mt5 import market as m5
from tests.fixtures.synthetic import market

pytestmark = pytest.mark.repo_inputs("docs/design/D12_data_source_strategy_review.md")

CALENDAR = market.calendar()
WEEK = Interval(
    start=UtcTime.parse("2026-01-04T22:00:00Z"), end=UtcTime.parse("2026-01-09T22:00:00Z")
)
ROOT = Path(__file__).resolve().parents[3]


def test_the_list_has_the_decided_rows_and_wording() -> None:
    """D12 §12.8 の「観測できない項目の一覧 版 1」: 表 2 を行ごとに写し、T1・T3・T4 だけ
    直した文言。"""
    assert (UNOBSERVABLE_LIST_ID, UNOBSERVABLE_LIST_VERSION) == ("mt5_m1_unobservable", 1)
    assert [item.condition for item in UNOBSERVABLE_ITEMS] == [
        "T1 時刻の変換規則",
        "T2 逆行・重複",
        "T3 ask ≥ bid",
        "T4 tick の間隔の上限",
        "T5 週末・休場との整合",
        "T6 開場と閉場の位置",
        "T7 配信断の公表",
        "（層 2）足の中の値",
    ]
    items = {item.condition[:2]: item.item for item in UNOBSERVABLE_ITEMS}
    assert items["T1"] == "時刻の規則の表 版 1 で確認済みは行 3 だけ。他の行の変換は仮定付き"
    assert items["T3"] == (
        "各 tick の ask ≥ bid。1 分足のスプレッドが 0 以上でも、足の中の全 tick で ask ≥ bid とは"
        "読まない"
    )
    assert items["T4"] == "1 分より短い配信断。無記録の分が配信断か取引の少ない分かは見分けない"
    assert items["T7"] == "—"
    # D12 §12.8 の表と同じ文言（設計文書の正本とコードの食い違いを検出する）。
    design = (ROOT / "docs/design/D12_data_source_strategy_review.md").read_text(encoding="utf-8")
    for item in UNOBSERVABLE_ITEMS:
        assert f"| {item.condition} | {item.item} |" in design


def test_the_summary_lines_carry_the_heading_and_every_row() -> None:
    lines = summary.unobservable_lines()
    assert f"{UNOBSERVABLE_TITLE}（{unobservable_identity()}）:" in lines
    assert unobservable_identity() == "一覧 `mt5_m1_unobservable` 版 1"
    for item in UNOBSERVABLE_ITEMS:
        assert f"  {item.condition}: {item.item}" in lines


def test_classify_of_an_mt5_snapshot_prints_the_list_and_the_report_does_not_carry_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """D12 §12.8-6 の 2 の決定「画面出力にだけ毎回出す」: 確定の画面出力の末尾に一覧が出て、検査
    報告のファイルには入らない。"""
    table = m5.write_rule_files(tmp_path)
    spreads = {UtcTime.parse("2026-01-06T10:00:00Z"): -1}
    rows = m5.minute_rows(CALENDAR, WEEK, spreads=spreads)
    pending = m5.build_pending(CALENDAR, table, [m5.MonthSpec(2026, 1, rows)])
    out = tmp_path / "data/snapshots"
    store = ParquetSnapshotStore(root=out)
    provisional = str(pending.provisional_id)
    _write_snapshot(store, f"_pending/{provisional}", pending, pending.manifest)
    decisions = tmp_path / "decisions.yaml"
    decisions.write_text("schema_version: 2\ndecisions: []\n", encoding="utf-8")
    capsys.readouterr()

    code = main(
        [
            "data",
            "classify",
            "--pending",
            provisional,
            "--decisions",
            str(decisions),
            "--timeframes",
            str(ROOT / "configs/calendars/timeframes_v2.yaml"),
            "--out",
            str(out),
        ]
    )
    assert code == 0
    printed = capsys.readouterr().out.splitlines()
    heading = printed.index(f"{UNOBSERVABLE_TITLE}（{unobservable_identity()}）:")
    assert printed[heading + 1 :] == [
        f"  {item.condition}: {item.item}" for item in UNOBSERVABLE_ITEMS
    ]
    final = next(path.name for path in out.iterdir() if path.name != "_pending")
    report_text = (out / final / "integrity_report.json").read_text(encoding="utf-8")
    assert report_text == integrity_report_text(pending.report)
    assert "観測できない項目" not in report_text
    assert "NEGATIVE_SPREAD" in report_text


def test_accept_mt5_prints_the_list_at_the_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """D03 §15.6 の 5: 受入れ（`accept-mt5`）の画面出力の末尾に一覧が毎回出る。

    規則のファイル・原データの読込は人工の値に差し替え、受入れの関数は人工の行で作った暫定
    snapshot を返す（CLI の表示と書き出しだけを確かめる）。
    """
    table = m5.write_rule_files(tmp_path)
    rows = m5.minute_rows(CALENDAR, WEEK)
    pending = m5.build_pending(CALENDAR, table, [m5.MonthSpec(2026, 1, rows)])
    rules = SimpleNamespace(
        table=SimpleNamespace(table_id="synthetic", version=1, sha256="a" * 64),
        counting=SimpleNamespace(rules_id="synthetic", version=1, sha256="b" * 64),
        calendar=SimpleNamespace(id=CALENDAR.id, version=CALENDAR.version),
    )
    datasource = SimpleNamespace(
        root=Path("raw"), docs_copy_for=lambda fetch_date: Path(f"docs/{fetch_date}.json")
    )

    def accepted(**_: Any) -> object:
        return pending

    # 確認済みハッシュの一覧（D03 §17.7）は暫定 snapshot の原ファイルの置き場とハッシュで作る。
    verified = VerifiedRawList(
        fetch_date="synthetic",
        fetch_manifest_sha256="b" * 64,
        declared_period_end=UtcTime.parse("2024-01-01T00:00:00Z"),
        files=tuple(
            VerifiedRawFile(
                location=item.path, symbol=item.symbol, sha256=item.sha256, access_id="synthetic"
            )
            for item in pending.manifest.sources
        ),
        source="configs/datasources/oanda_mt5_m1_verified_raw_synthetic.yaml",
        source_sha256="c" * 64,
    )

    monkeypatch.setattr(mt5_app, "load_mt5_rules", lambda root: rules)
    monkeypatch.setattr(mt5_app, "load_datasource", lambda root: datasource)
    monkeypatch.setattr(mt5_app, "accept_mt5_in_memory", accepted)
    monkeypatch.setattr(mt5_app, "load_verified_raw", lambda root, fetch_date: verified)
    capsys.readouterr()
    code = main(
        [
            "data",
            "accept-mt5",
            "--fetch-date",
            "2026-10-16",
            "--symbol",
            "USDJPY",
            "--variant",
            "standard",
            "--out",
            str(tmp_path / "data/snapshots"),
            "--repo-root",
            str(tmp_path),
        ]
    )
    assert code == 0
    printed = capsys.readouterr().out.splitlines()
    heading = printed.index(f"{UNOBSERVABLE_TITLE}（{unobservable_identity()}）:")
    assert printed[heading + 1 :] == [
        f"  {item.condition}: {item.item}" for item in UNOBSERVABLE_ITEMS
    ]
