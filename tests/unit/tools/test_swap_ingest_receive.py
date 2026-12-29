"""受け取りの段と、通信の経路を持たないことのテスト（D29 §3.8.7 の T1〜T3。人工データだけ）。"""

from __future__ import annotations

import ast
import hashlib
import json
import socket
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.swap_ingest import (
    NOW,
    REPO_ROOT,
    complete,
    csv_bytes,
    research_days,
    rows_for,
    sealed_rows,
)
from tools.ops.swap_ingest.stages import approve, ingest, receive

URL = "https://example.invalid/swap.csv"
SAVED_AT = "2026-12-01T09:30:00+09:00"


def _files_under(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


def _research_csv() -> bytes:
    days = research_days(date(2023, 10, 2), date(2023, 12, 29))
    return csv_bytes(rows_for(days).values())


# --- T1: 無い・読めない・見出しが違う → 何も書かない ---------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        None,  # ファイルが無い
        b"\xff\xfe\x00broken",  # UTF-8 として読めない
        b"Date,Pair,Long,Short\n2023-10-02,USD/JPY,1,2\n",  # 見出しが違う
    ],
)
def test_receive_writes_nothing_when_the_file_is_missing_unreadable_or_has_a_wrong_header(
    tmp_path: Path, content: bytes | None
) -> None:
    ws = complete(tmp_path)
    source = tmp_path / "saved.csv"
    if content is not None:
        source.write_bytes(content)
    code = receive(
        ws.layout, ws.rules, file=source, saved_at=SAVED_AT, url=URL, now=NOW, out=ws.capture()
    )
    assert code == 2
    assert _files_under(ws.layout.data_root) == []
    assert _files_under(ws.root / "docs") == []


def test_receive_rejects_a_saved_at_without_an_offset(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    source = tmp_path / "saved.csv"
    source.write_bytes(_research_csv())
    code = receive(
        ws.layout,
        ws.rules,
        file=source,
        saved_at="2026-12-01T09:30:00",
        url=URL,
        now=NOW,
        out=ws.capture(),
    )
    assert code == 2
    assert _files_under(ws.layout.data_root) == []


# --- T2: 写しと取得の記録の写し ------------------------------------------------------------------


def test_receive_copies_the_file_and_writes_a_fetch_manifest_split_by_part(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    data = csv_bytes(
        [
            *rows_for(research_days(date(2023, 12, 26), date(2023, 12, 29))).values(),
            *sealed_rows(date(2024, 1, 2), date(2024, 1, 5)),
        ]
    )
    source = tmp_path / "Downloads" / "any-name.csv"
    source.parent.mkdir()
    source.write_bytes(data)
    code = receive(
        ws.layout, ws.rules, file=source, saved_at=SAVED_AT, url=URL, now=NOW, out=ws.capture()
    )
    assert code == 0
    fetch_date = "2026-12-01"  # 保存した日時を日本時間に直した暦日（仮置き 35【決定】）
    copy = ws.layout.raw_copy(fetch_date)
    assert copy.read_bytes() == data
    manifest = json.loads(ws.layout.fetch_manifest(fetch_date).read_text(encoding="utf-8"))
    assert manifest["sha256"] == hashlib.sha256(data).hexdigest()
    assert manifest["bytes"] == len(data)
    assert manifest["source"]["url"] == URL
    assert manifest["source"]["saved_at"] == {"value": SAVED_AT, "kind": "HUMAN_DECLARED"}
    assert manifest["source"]["original_file_name"] == "any-name.csv"
    rows = manifest["rows"]
    assert rows["through_2023_12_31"] == {
        "rows": 4 * 8,
        "first_date": "2023-12-26",
        "last_date": "2023-12-29",
    }
    assert rows["from_2024_01_01"] == {
        "rows": 4 * 8,
        "first_date": "2024-01-02",
        "last_date": "2024-01-05",
    }
    assert rows["total"]["rows"] == 64
    assert manifest["symbols"] == sorted(
        ["AUD/JPY", "AUD/USD", "EUR/JPY", "EUR/USD", "GBP/JPY", "GBP/USD", "USD/CHF", "USD/JPY"]
    )
    assert manifest["site_terms"] == {"checked_on": "2026-11-30"}


def test_receive_on_the_same_fetch_date(tmp_path: Path) -> None:
    ws = complete(tmp_path)
    first = tmp_path / "first.csv"
    first.write_bytes(_research_csv())
    assert (
        receive(ws.layout, ws.rules, file=first, saved_at=SAVED_AT, url=URL, now=NOW, out=print)
        == 0
    )
    copy = ws.layout.raw_copy("2026-12-01")
    manifest = ws.layout.fetch_manifest("2026-12-01")
    before = (copy.read_bytes(), manifest.read_bytes(), copy.stat().st_mtime_ns)

    # 同じ中身 → 何も書かずに成功（やり直しても安全。仮置き 36【決定】）
    assert (
        receive(ws.layout, ws.rules, file=first, saved_at=SAVED_AT, url=URL, now=NOW, out=print)
        == 0
    )
    assert (copy.read_bytes(), manifest.read_bytes(), copy.stat().st_mtime_ns) == before

    # 違う中身 → 失敗して何も書かない
    other = tmp_path / "other.csv"
    other.write_bytes(first.read_bytes() + b"2023-12-29,XXX/YYY,1,2\n")
    assert (
        receive(ws.layout, ws.rules, file=other, saved_at=SAVED_AT, url=URL, now=NOW, out=print)
        == 2
    )
    assert (copy.read_bytes(), manifest.read_bytes(), copy.stat().st_mtime_ns) == before


# --- T3: ネットワークの経路を持たない ------------------------------------------------------------

#: 通信のモジュール（標準ライブラリと、よく使われる外部のもの）。
_NETWORK_ROOTS = {
    "socket",
    "ssl",
    "http",
    "urllib",
    "ftplib",
    "smtplib",
    "poplib",
    "imaplib",
    "telnetlib",
    "xmlrpc",
    "requests",
    "httpx",
    "aiohttp",
    "urllib3",
    "websocket",
    "websockets",
}


def test_the_tool_sources_import_no_network_module() -> None:
    """ツールのソースは通信のモジュールを import しない（直接の import の検査）。"""
    package = REPO_ROOT / "tools" / "ops" / "swap_ingest"
    found: list[str] = []
    for path in sorted(package.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            found += [f"{path.name}:{n}" for n in names if n.split(".")[0] in _NETWORK_ROOTS]
    assert found == []


def test_importing_the_tool_loads_no_network_client_module() -> None:
    """間接の import も含めて、通信の手段のモジュールが読み込まれない（別のプロセスで確かめる）。

    `socket` と `urllib.parse` は除く。`socket` は標準ライブラリの `email.utils` が読み込み、それ
    を `importlib.metadata`（`pydantic` が使う。取引カレンダーの読込で読み込まれる）が読み込むため、
    ツールによらず読み込まれる。`urllib.parse` は文字列の処理だけで通信しない。代わりに、下のテスト
    で `socket.socket` を使えなくして 3 つの段を通す。
    """
    code = "import sys, tools.ops.swap_ingest.cli\nprint('\\n'.join(sorted(sys.modules)))\n"
    loaded = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True, cwd=REPO_ROOT
    ).stdout.split()
    clients = sorted(
        name
        for name in loaded
        if name.split(".")[0] in _NETWORK_ROOTS - {"socket", "urllib"}
        or name.startswith("urllib.request")
        or name == "_ssl"
    )
    assert clients == []
    assert "tools.ops.swap_ingest.stages" in loaded  # 上の検査が空振りしていないことを確かめる


def test_all_stages_run_with_sockets_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`socket.socket` と名前の解決を使えなくしても、受け取り・測るだけ・取り込み・承認が通る。"""

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the swap ingest tool must not open a network connection")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    ws = complete(tmp_path)
    source = tmp_path / "saved.csv"
    source.write_bytes(_research_csv())
    out = ws.capture()
    assert (
        receive(ws.layout, ws.rules, file=source, saved_at=SAVED_AT, url=URL, now=NOW, out=out) == 0
    )
    assert ingest(ws.layout, ws.rules, fetch_date="2026-12-01", measure_only=True, out=out) == 0
    assert ingest(ws.layout, ws.rules, fetch_date="2026-12-01", measure_only=False, out=out) == 0
    version = next(p.name for p in ws.layout.tables().iterdir() if not p.name.startswith("_"))
    assert approve(ws.layout, version=version, by="tester", comment=None, now=NOW, out=out) == 0
