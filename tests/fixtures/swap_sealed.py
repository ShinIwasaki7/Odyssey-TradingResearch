"""封印の部分の取り込みのテストの人工のリポジトリ（D29 §3.9.10。PR 2b-1）。

値・日付・窓の設定はすべてテストのための人工のもので、実際のスワップの値と一致させない。実物の CSV・
設定の窓の実際の値は使わない（窓の設定は人工の取得の開始時点 2024-01-14T22:00Z を持つ）。

組み立て: 取り込みのツール（`receive`・`ingest`・`approve`）で、研究の期間の行と封印の部分の行
（値の列に目印の値）を持つ人工の CSV から、封印の部分が未取り込みの承認済みの元の版を作る。
そのうえで、封印
の部分の取り込みが読む設定（規則・カレンダー版 2・窓の設定・許可の定義）と閲覧の記録を置く。
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from odyssey_fx.app.config.quality_checks import QUALITY_CHECKS_DIRECTORY
from odyssey_fx.app.config.sealed_window import SEALED_WINDOW_PATH
from odyssey_fx.app.swap_sealed import (
    SWAP_RULES_PATH,
    SWAP_SEALED_CALENDAR_PATH,
    swap_sealed_config_digest,
)
from odyssey_fx.common.time import UtcTime
from odyssey_fx.marketdata.adapters.quality_access_log_store import QUALITY_ACCESS_LOG_PATH
from tests.fixtures.swap_ingest import (
    NOW,
    REPO_ROOT,
    SEALED_MARKER,
    SPELLING,
    Workspace,
    complete,
    csv_bytes,
    research_days,
    rows_for,
)
from tools.ops.swap_ingest.stages import approve, ingest, receive

#: 研究の期間の人工の行の範囲（取り込みのツールのテストと同じ）。
RESEARCH_FIRST = date(2023, 10, 2)
RESEARCH_LAST = date(2023, 12, 29)
#: 封印の部分の人工の行の範囲（取得の開始時点 2024-01-14T22:00Z の前後の週を含む）。
SEALED_FIRST = date(2024, 1, 2)
SEALED_LAST = date(2024, 1, 26)
FETCH_DATE = "2026-12-01"
#: 人工の窓の設定（merge の時刻 2024-01-10 の後の最初の取引週の始まり = 2024-01-14T22:00Z）。
WINDOW_YAML = """schema_version: 1
decision: ADR-0037
datasource: oanda_mt5_m1
price_basis: bid
timeframe: M1
symbols: [USDJPY, USDCHF, AUDJPY, EURUSD, EURJPY, GBPJPY, GBPUSD, AUDUSD]
allowed_start: "2024-01-01T00:00:00Z"
acquisition_start: "2024-01-14T22:00:00Z"
acquisition_start_basis:
  merge_commit: 0123456789abcdef0123456789abcdef01234567
  merge_commit_time: "2024-01-10T12:00:00Z"
"""
SYMBOLS_YAML = "[USDJPY, USDCHF, AUDJPY, EURUSD, EURJPY, GBPJPY, GBPUSD, AUDUSD]"


def definition_yaml(digest: str) -> str:
    """許可の定義（`oanda_swap_sealed_accept.yaml` と同じ形。人工の digest）。"""
    return (
        "schema_version: 1\n"
        'tool: {name: oanda_swap_sealed_accept, version: "1"}\n'
        f"config_digest: {digest}\n"
        "datasource: oanda_tokyo_swap_csv\n"
        "check_kind: ACCEPTANCE\n"
        "classes: [HOLDOUT_SINCE_2024, FORWARD_HOLDOUT]\n"
        'period: {start: "2024-01-01T00:00:00Z", end: null}\n'
        f"targets: {{kind: RAW_FILE, symbols: {SYMBOLS_YAML}, timeframes: []}}\n"
        "output_kinds: [COUNTS, HASHES, PASS_FAIL, TIMES]\n"
    )


def sealed_csv_rows(
    first: date = SEALED_FIRST, last: date = SEALED_LAST, value: str = SEALED_MARKER
) -> list[list[str]]:
    """封印の部分の人工の行（研究の期間のカレンダー版 1 の取引日。値の列に目印の値）。"""
    return [
        [d.isoformat(), spelling, value, value]
        for d in research_days(first, last)
        for spelling in SPELLING
    ]


@dataclass
class SealedRepo:
    """封印の部分の取り込みのテストの一時のリポジトリ。"""

    root: Path
    workspace: Workspace
    base: str
    data: bytes

    @property
    def tables(self) -> Path:
        return self.root / "data" / "swap_tables"

    def manifest(self, version: str) -> dict[str, Any]:
        payload: dict[str, Any] = json.loads(
            (self.tables / version / "manifest.json").read_text(encoding="utf-8")
        )
        return payload

    def write_manifest(self, version: str, payload: dict[str, Any]) -> None:
        text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        (self.tables / version / "manifest.json").write_text(text, encoding="utf-8")

    def access_log(self) -> str:
        return (self.root / QUALITY_ACCESS_LOG_PATH).read_text(encoding="utf-8")

    def write_definition(self) -> None:
        directory = self.root / QUALITY_CHECKS_DIRECTORY
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "oanda_swap_sealed_accept.yaml").write_text(
            definition_yaml(swap_sealed_config_digest(self.root)), encoding="utf-8"
        )


def sealed_repo(
    tmp_path: Path,
    *,
    sealed: list[list[str]] | None = None,
    approve_base: bool = True,
    with_definition: bool = True,
) -> SealedRepo:
    """承認済みの元の版（封印の部分は未取り込み）と、取り込みが読む設定を置いた一時のリポジトリ。"""
    ws = complete(tmp_path)
    research = list(rows_for(research_days(RESEARCH_FIRST, RESEARCH_LAST)).values())
    data = csv_bytes(research + (sealed_csv_rows() if sealed is None else sealed))
    saved = tmp_path / "saved.csv"
    saved.write_bytes(data)
    out = ws.capture()
    code = receive(
        ws.layout,
        ws.rules,
        file=saved,
        saved_at="2026-12-01T09:30:00+09:00",
        url="https://example.invalid/swap.csv",
        now=NOW,
        out=out,
    )
    assert code == 0, ws.stdout
    assert ingest(ws.layout, ws.rules, fetch_date=FETCH_DATE, measure_only=False, out=out) == 0, (
        ws.stdout
    )
    versions = [p.name for p in ws.layout.tables().iterdir() if not p.name.startswith(("_", "."))]
    assert len(versions) == 1
    base = versions[0]
    if approve_base:
        assert approve(ws.layout, version=base, by="tester", comment=None, now=NOW, out=out) == 0
    root = ws.root
    (root / SWAP_RULES_PATH).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ws.rules, root / SWAP_RULES_PATH)
    shutil.copyfile(REPO_ROOT / SWAP_SEALED_CALENDAR_PATH, root / SWAP_SEALED_CALENDAR_PATH)
    (root / SEALED_WINDOW_PATH).parent.mkdir(parents=True, exist_ok=True)
    (root / SEALED_WINDOW_PATH).write_text(WINDOW_YAML, encoding="utf-8")
    (root / QUALITY_ACCESS_LOG_PATH).parent.mkdir(parents=True, exist_ok=True)
    (root / QUALITY_ACCESS_LOG_PATH).write_bytes(b"")
    repo = SealedRepo(root=root, workspace=ws, base=base, data=data)
    if with_definition:
        repo.write_definition()
    return repo


def fixed_ids() -> Any:
    counter = iter(range(1000))
    return lambda: f"{next(counter):032x}"


def fixed_now() -> UtcTime:
    return UtcTime.parse("2026-12-03T00:00:00Z")
