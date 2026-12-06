"""計算機（Linux）の上の操作の口。本物の `shutdown` と IMDS は呼ばない（偽物に差し替える）。"""

from __future__ import annotations

import io
import subprocess
import urllib.request
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tools.cloud.compute_agent import system as systems


def test_boot_time_from_uptime(tmp_path: Path) -> None:
    uptime = tmp_path / "uptime"
    uptime.write_text("120.50 300.00\n", encoding="ascii")
    linux = systems.LinuxSystem(uptime_path=uptime)
    gap = linux.now() - linux.boot_time()
    assert timedelta(seconds=120) <= gap < timedelta(seconds=125)


def test_boot_time_unreadable(tmp_path: Path) -> None:
    with pytest.raises(systems.SystemError_):
        systems.LinuxSystem(uptime_path=tmp_path / "absent").boot_time()


def test_schedule_shutdown_command(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        seen.append(args)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    systems.LinuxSystem().schedule_shutdown(160)
    assert seen == [["shutdown", "-h", "+160"]]


def test_schedule_shutdown_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(args: list[str], **kwargs: Any) -> None:
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(systems.SystemError_, match="予約"):
        systems.LinuxSystem().schedule_shutdown(10)


class _Response(io.BytesIO):
    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def test_imds_v2_token_then_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[tuple[str, str, dict[str, str]]] = []

    def fake_urlopen(request: Any, timeout: float) -> _Response:
        headers = {k.lower(): v for k, v in request.header_items()}
        requests.append((request.get_method(), request.full_url, headers))
        if request.full_url.endswith("/api/token"):
            return _Response(b"TOKEN")
        return _Response(b"odyssey-research-test\n")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    linux = systems.LinuxSystem()
    assert linux.tag("OdysseyResearchBucket") == "odyssey-research-test"
    assert linux.tag("OdysseyJobId") == "odyssey-research-test"
    assert requests[0][0] == "PUT" and requests[0][1] == f"{systems.IMDS}/api/token"
    assert requests[1][1] == f"{systems.IMDS}/meta-data/tags/instance/OdysseyResearchBucket"
    assert requests[1][2]["x-aws-ec2-metadata-token"] == "TOKEN"
    assert len([r for r in requests if r[1].endswith("/api/token")]) == 1  # 鍵は 1 回だけ取る


def test_imds_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(request: Any, timeout: float) -> None:
        raise OSError("no route")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(systems.SystemError_, match="計算機の情報"):
        systems.LinuxSystem().instance_facts()
