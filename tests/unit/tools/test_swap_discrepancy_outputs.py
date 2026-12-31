"""ズレの測定のツール: 通しの段・通信の経路・出力（D29 §6.3.7 の U3・U13・U14）。

BIS は偽物の `transport`、価格は偽物の読み方、値の版は人工の承認済みの値の版。どこにも接続しない。
"""

from __future__ import annotations

import ast
import json
import socket
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.swap_discrepancy import (
    NOW,
    PRICE_MARKER,
    RATE_MARKER,
    REPO_ROOT,
    SAVED_AT,
    SYMBOLS,
    TFX_MARKER,
    TFX_URL,
    Workspace,
    bis_csv,
    constant_prices,
    ok,
    public_rows,
    tfx_year_csv,
    trading_days,
    workspace,
    write_swap_table,
    write_tfx_files,
)
from tools.ops.swap_discrepancy.stages import (
    check,
    fetch_bis,
    measure_stage,
    receive_tfx,
)

FETCH_DATE = "2026-12-02"


def _prepare(ws: Workspace) -> tuple[str, str, str]:
    """BIS の取得・くりっく 365 の受け取り・検査を通し、（値の版, BIS の入力, くりっく 365
    の入力）。"""
    out = ws.capture()
    rates = {"AU": "1.5", "CH": "-0.75", "GB": "0.75", "JP": RATE_MARKER, "US": "2.0", "XM": "0"}
    assert (
        fetch_bis(
            ws.layout,
            ws.config,
            go="試験",
            refetch=False,
            now=NOW,
            transport=ok(bis_csv(rates)),
            out=out,
        )
        == 0
    )
    days = trading_days(date(2019, 4, 1), date(2019, 4, 19))
    values = {(d, s): TFX_MARKER for d in days for s in SYMBOLS}
    files = write_tfx_files(ws.root.parent / "saved", {2019: tfx_year_csv(2019, values=values)})
    assert (
        receive_tfx(
            ws.layout, ws.config, files=files, saved_at=SAVED_AT, url=TFX_URL, now=NOW, out=out
        )
        == 0
    )
    assert check(ws.layout, ws.config, source="bis", fetch_date=FETCH_DATE, out=out) == 0
    assert check(ws.layout, ws.config, source="tfx", fetch_date=FETCH_DATE, out=out) == 0
    ref = write_swap_table(ws.layout.data_root, public_rows(days))
    bis_input = next((ws.layout.discrepancy() / "inputs" / "bis").iterdir()).name
    tfx_input = next((ws.layout.discrepancy() / "inputs" / "tfx").iterdir()).name
    return ref.version_id, bis_input, tfx_input


def _measure(ws: Workspace, table: str, bis_input: str, tfx_input: str) -> int:
    return measure_stage(
        ws.layout,
        ws.config,
        swap_table=table,
        bis_input=bis_input,
        tfx_input=tfx_input,
        snapshots={s: "e" * 64 for s in SYMBOLS},
        prices_for=constant_prices(),
        out=ws.capture(),
    )


# --- U14: 出力 --------------------------------------------------------------------------------


def test_u14_outputs_hold_statistics_only_and_are_written_once(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    table, bis_input, tfx_input = _prepare(ws)
    assert _measure(ws, table, bis_input, tfx_input) == 0
    (directory,) = sorted((ws.layout.discrepancy() / "measure").iterdir())
    assert sorted(p.name for p in directory.iterdir()) == [
        "manifest.json",
        "report.html",
        "report.json",
    ]
    texts = {p.name: p.read_text(encoding="utf-8") for p in directory.iterdir()}
    for marker in (PRICE_MARKER, RATE_MARKER, TFX_MARKER):
        for name, text in texts.items():
            assert marker not in text, (marker, name)
        assert marker not in ws.stdout
    report = json.loads(texts["report.json"])
    assert report["measure_id"] == directory.name
    assert report["measured"]["trading_day_ends"] == len(
        trading_days(date(2019, 4, 1), date(2019, 4, 19))
    )
    usdjpy = [g for g in report["groups"] if g["symbol"] == "USDJPY" and g["side"] == "LONG"]
    assert {g["method"] for g in usdjpy} == {"R", "C"}
    assert all(g["days"] > 0 for g in usdjpy)
    assert len(report["attribution"]) == 3
    manifest = json.loads(texts["manifest.json"])
    assert manifest["identity"]["swap_table"]["id"] == table
    # 同じ入力なら同じ識別子で、何も変えない
    before = {p.name: p.stat().st_mtime_ns for p in directory.iterdir()}
    assert _measure(ws, table, bis_input, tfx_input) == 0
    assert {p.name: p.stat().st_mtime_ns for p in directory.iterdir()} == before
    # 違う中身が既にあれば上書きしない
    (directory / "report.html").write_text("other", encoding="utf-8")
    assert _measure(ws, table, bis_input, tfx_input) == 2
    assert (directory / "report.html").read_text(encoding="utf-8") == "other"


# --- U13: 読む口 ------------------------------------------------------------------------------


def test_u13_an_unapproved_or_unknown_swap_table_stops_without_writing(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    _table, bis_input, tfx_input = _prepare(ws)
    days = trading_days(date(2019, 4, 1), date(2019, 4, 5))
    unapproved = write_swap_table(ws.layout.data_root, public_rows(days, "3"), approved=False)
    assert _measure(ws, unapproved.version_id, bis_input, tfx_input) == 2
    assert "承認前" in ws.stdout
    assert _measure(ws, "f" * 64, bis_input, tfx_input) == 2
    assert _measure(ws, unapproved.version_id, "0" * 64, tfx_input) == 2
    assert not (ws.layout.discrepancy() / "measure").exists()


def test_u13_a_price_reader_failure_stops_without_writing(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    table, bis_input, tfx_input = _prepare(ws)

    def refuse(_day_ends: Any) -> Any:
        raise RuntimeError("refused")

    code = measure_stage(
        ws.layout,
        ws.config,
        swap_table=table,
        bis_input=bis_input,
        tfx_input=tfx_input,
        snapshots={s: "e" * 64 for s in SYMBOLS},
        prices_for=refuse,
        out=ws.capture(),
    )
    assert code == 2
    assert not (ws.layout.discrepancy() / "measure").exists()


# --- U3: 通信の経路 ---------------------------------------------------------------------------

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


def test_u3_only_the_fetch_module_imports_network_modules() -> None:
    package = REPO_ROOT / "tools" / "ops" / "swap_discrepancy"
    found: dict[str, list[str]] = {}
    for path in sorted(package.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            hits = [n for n in names if n.split(".")[0] in _NETWORK_ROOTS]
            if hits:
                found.setdefault(path.name, []).extend(hits)
    assert set(found) == {"fetch.py"}


def test_u3_importing_the_command_loads_no_network_client_module() -> None:
    """コマンドの入口を読み込んでも、通信の手段のモジュールは読み込まれない（取得の段は遅れて読む）。"""
    code = "import sys, tools.ops.swap_discrepancy.cli\nprint('\\n'.join(sorted(sys.modules)))\n"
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
    assert "tools.ops.swap_discrepancy.stages" in loaded


def test_u3_receive_check_and_measure_run_with_sockets_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the swap discrepancy tool must not open a network connection here")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    ws = workspace(tmp_path)
    table, bis_input, tfx_input = _prepare(ws)
    assert _measure(ws, table, bis_input, tfx_input) == 0
