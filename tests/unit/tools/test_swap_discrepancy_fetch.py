"""ズレの測定のツール: BIS の取得の段（D29 §6.3.7 の U1・U2・U4〜U8）。

HTTP は偽物の `transport` だけで、どこにも接続しない（仮置き 71）。値はすべて人工。
"""

from __future__ import annotations

import http.client
import json
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.swap_discrepancy import (
    NOW,
    RATE_MARKER,
    SEALED_MARKER,
    FakeTransport,
    Workspace,
    bis_csv,
    ok,
    workspace,
)
from tools.ops.swap_discrepancy import cli
from tools.ops.swap_discrepancy.config import DiscrepancyConfigError, load_config
from tools.ops.swap_discrepancy.fetch import USER_AGENT as FETCH_USER_AGENT
from tools.ops.swap_discrepancy.fetch import https_get
from tools.ops.swap_discrepancy.sources import HttpResult
from tools.ops.swap_discrepancy.stages import USER_AGENT, bis_url, check, fetch_bis

GO = "控えの第63節（試験）"


def _fetch(ws: Workspace, transport: FakeTransport, *, refetch: bool = False, go: str = GO) -> int:
    return fetch_bis(
        ws.layout,
        ws.config,
        go=go,
        refetch=refetch,
        now=NOW,
        transport=transport,
        out=ws.capture(),
    )


def _all_text(root: Path) -> str:
    return "\n".join(
        p.read_bytes().decode("utf-8", "replace") for p in sorted(root.rglob("*")) if p.is_file()
    )


# --- U1: 要求の範囲 ---------------------------------------------------------------------------


def test_u1_one_request_ending_2023_12_31_with_the_six_areas(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    transport = ok(bis_csv())
    assert _fetch(ws, transport) == 0
    assert len(transport.calls) == 1
    url = transport.calls[0][0]
    assert url == bis_url(ws.config)
    assert url.startswith("https://stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0/")
    assert "D.AU+CH+GB+JP+US+XM?" in url
    assert "startPeriod=2017-01-01&endPeriod=2023-12-31&format=csv" in url


@pytest.mark.parametrize("end", ["2024-01-01", "2025-06-30"])
def test_u1_an_end_after_2023_stops_before_anything_is_sent(
    tmp_path: Path, end: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def edit(payload: dict[str, Any]) -> None:
        payload["input_period"]["end"] = end

    ws = workspace(tmp_path, edit=edit)
    with pytest.raises(DiscrepancyConfigError, match="2023-12-31"):
        load_config(ws.config_path)

    def refuse(*_args: object, **_kwargs: object) -> HttpResult:
        raise AssertionError("nothing may be sent")

    monkeypatch.setattr("tools.ops.swap_discrepancy.fetch.https_get", refuse)
    argv = ["--repo", str(ws.root), "fetch-bis", "--go", GO]
    assert cli.main(argv) == 2
    assert not (ws.root / "data").exists()
    assert not (ws.root / "docs").exists()


# --- U2: 範囲の外の行 -----------------------------------------------------------------------------


def test_u2_rows_from_2024_are_dropped_counted_and_stop_the_check(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    body = bis_csv(
        extra_lines=[
            f"D,US,2024-01-02,{SEALED_MARKER}",
            f"D,JP,2024-01-03,{SEALED_MARKER}",
            f"D,JP,not-a-date,{SEALED_MARKER}",
        ]
    )
    assert _fetch(ws, ok(body)) == 1
    raw = ws.layout.bis_raw("2026-12-02").read_bytes()
    assert SEALED_MARKER.encode() not in raw
    assert b"2024-" not in raw
    manifest = json.loads(
        (ws.layout.bis_record_dir("2026-12-02") / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["out_of_range_rows"] is True
    assert manifest["rows"]["dropped_from_2024_01_01"] == 2
    assert manifest["rows"]["dropped_unreadable_date"] == 1
    assert manifest["rows"]["last_date"] == "2019-04-19"
    assert SEALED_MARKER not in _all_text(ws.root) + ws.stdout
    lines_before = len(ws.lines)
    assert check(ws.layout, ws.config, source="bis", fetch_date="2026-12-02", out=ws.capture()) == 1
    assert "値を読まずに止まった" in "\n".join(ws.lines[lines_before:])
    assert not ws.layout.discrepancy().exists()


# --- U4: 接続の形 --------------------------------------------------------------------------------


def test_u4_only_https_and_the_tool_name_as_user_agent(tmp_path: Path) -> None:
    def edit(payload: dict[str, Any]) -> None:
        payload["bis"]["url_base"] = "http://stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0/"

    with pytest.raises(DiscrepancyConfigError, match="https"):
        load_config(workspace(tmp_path / "a", edit=edit).config_path)
    with pytest.raises(ValueError, match="https"):
        https_get("http://example.invalid/x", {}, 1.0)
    ws = workspace(tmp_path / "b")
    transport = ok(bis_csv())
    assert _fetch(ws, transport) == 0
    _url, headers, timeout = transport.calls[0]
    assert (
        headers["User-Agent"] == USER_AGENT == FETCH_USER_AGENT == "odyssey-swap-discrepancy-tool/1"
    )
    assert timeout == 60.0


# --- U5: 再試行・失敗 ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "result",
    [
        HttpResult(status=500, body=None, error="HTTP_ERROR"),
        HttpResult(status=None, body=None, error="TimeoutError"),
        HttpResult(status=404, body=f"secret {RATE_MARKER}".encode(), error=None),
    ],
)
def test_u5_a_failure_is_not_retried_and_records_no_response_body(
    tmp_path: Path, result: HttpResult
) -> None:
    ws = workspace(tmp_path)
    transport = FakeTransport(result)
    assert _fetch(ws, transport) == 1
    assert len(transport.calls) == 1
    records = sorted(ws.layout.bis_record_dir("2026-12-02").glob("failed_*.json"))
    assert len(records) == 1
    record = json.loads(records[0].read_text(encoding="utf-8"))
    assert record["status"] == result.status
    assert set(record) >= {"url", "sent_at_utc", "status", "go", "error"}
    assert RATE_MARKER not in records[0].read_text(encoding="utf-8")
    assert not ws.layout.bis_raw("2026-12-02").exists()


def test_u5_a_header_without_the_date_column_saves_nothing(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    body = f"A,B,C\nx,y,{RATE_MARKER}\n".encode()
    assert _fetch(ws, ok(body)) == 1
    assert not ws.layout.bis_raw("2026-12-02").exists()
    record = next(ws.layout.bis_record_dir("2026-12-02").glob("failed_*.json"))
    payload = json.loads(record.read_text(encoding="utf-8"))
    assert payload["columns"] == ["A", "B", "C"]
    assert RATE_MARKER not in record.read_text(encoding="utf-8")


# --- U6: 1 回だけ・go -----------------------------------------------------------------------------


def test_u6_a_second_fetch_needs_refetch_and_a_go(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    assert _fetch(ws, FakeTransport(HttpResult(status=503, body=None, error="HTTP_ERROR"))) == 1
    second = ok(bis_csv())
    assert _fetch(ws, second) == 2
    assert second.calls == []
    assert _fetch(ws, second, refetch=True, go=" ") == 2
    assert second.calls == []
    assert _fetch(ws, second, refetch=True) == 0
    assert len(second.calls) == 1


# --- U7: 原ファイル ---------------------------------------------------------------------------


def test_u7_an_existing_raw_file_is_never_overwritten(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    raw = ws.layout.bis_raw("2026-12-02")
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"other")
    transport = ok(bis_csv())
    assert _fetch(ws, transport, refetch=True) == 2
    assert transport.calls == []
    assert raw.read_bytes() == b"other"


# --- U8: 取得の記録 ---------------------------------------------------------------------------


def test_u8_the_fetch_record_has_hashes_counts_and_attribution_but_no_values(
    tmp_path: Path,
) -> None:
    ws = workspace(tmp_path)
    rates = {a: RATE_MARKER for a in ("AU", "CH", "GB", "JP", "US", "XM")}
    body = bis_csv(rates)
    assert _fetch(ws, ok(body)) == 0
    path = ws.layout.bis_record_dir("2026-12-02") / "manifest.json"
    text = path.read_text(encoding="utf-8")
    assert RATE_MARKER not in text + ws.stdout
    manifest = json.loads(text)
    assert manifest["response"]["bytes"] == len(body)
    assert len(manifest["response"]["sha256"]) == 64
    assert manifest["raw_copy"]["sha256"] == manifest["response"]["sha256"]
    assert manifest["rows"]["total"] == manifest["rows"]["kept"] == 26 * 6
    assert (manifest["rows"]["first_date"], manifest["rows"]["last_date"]) == (
        "2019-03-25",
        "2019-04-19",
    )
    assert manifest["columns"] == ["FREQ", "REF_AREA", "TIME_PERIOD", "OBS_VALUE", "UNIT_MEASURE"]
    assert "BIS" in manifest["attribution"]
    assert manifest["request"]["go"] == GO
    assert manifest["out_of_range_rows"] is False


def test_u5_a_transport_that_raises_is_recorded_and_blocks_a_resend(tmp_path: Path) -> None:
    """送る前に「送ろうとした」記録を書くので、途中で止まっても再送は `--refetch` が要る。"""
    ws = workspace(tmp_path)

    def broken(url: str, headers: Any, timeout: float) -> HttpResult:
        raise http.client.IncompleteRead(RATE_MARKER.encode())

    assert _fetch(ws, broken) == 1  # type: ignore[arg-type]
    record_dir = ws.layout.bis_record_dir("2026-12-02")
    names = sorted(p.name for p in record_dir.iterdir())
    assert [n.split("_")[0] for n in names] == ["attempt", "failed"]
    assert RATE_MARKER not in "".join(p.read_text(encoding="utf-8") for p in record_dir.iterdir())
    again = ok(bis_csv())
    assert _fetch(ws, again) == 2
    assert again.calls == []


def test_https_get_turns_a_cut_response_into_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Response:
        status = 200

        def __enter__(self) -> _Response:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self) -> bytes:
            raise http.client.IncompleteRead(RATE_MARKER.encode())

    class _Opener:
        def open(self, *_args: object, **_kwargs: object) -> _Response:
            return _Response()

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_a: _Opener())
    result = https_get("https://example.invalid/x", {}, 1.0)
    assert (result.status, result.body, result.error) == (None, None, "IncompleteRead")
