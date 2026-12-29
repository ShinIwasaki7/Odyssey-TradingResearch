"""計算機（Linux）の上の操作の口: 時計・起動の時刻・電源を切る予約・計算機の情報・目印のタグ。

計算機の係は Linux の計算機（Ubuntu 24.04）の上でだけ動く（D37 §4.2）。macOS の前提（`caffeinate`・
`vm_stat`・`sysctl`・`open`・launchd）は使わない（D37 §11 の 1）。テストは同じ形の偽物を渡す。

- 起動の時刻は `/proc/uptime` から求める（準備 1 時間の数え始め。D37 §5.2 の手順 4）。
- 電源を切る予約は `shutdown -h +<分>`（新しい予約は前の予約を置き換える。D37 の仮置き 27）。
- 計算機の情報と目印のタグは IMDSv2（起動の型板で必須。タグの読みも型板で有効）から読む。
"""

from __future__ import annotations

import subprocess
import time
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, Protocol

__all__ = ["IMDS", "LinuxSystem", "System", "SystemError_"]

#: 計算機の情報の口（IMDSv2）。
IMDS: Final = "http://169.254.169.254/latest"
_TOKEN_TTL: Final = "21600"
_IMDS_TIMEOUT: Final = 5


class SystemError_(Exception):
    """計算機の上の操作が失敗した。"""


class System(Protocol):
    """計算機の上の操作（Linux の実装と、テストの偽物が満たす）。"""

    def now(self) -> datetime: ...

    def monotonic(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...

    def boot_time(self) -> datetime: ...

    def schedule_shutdown(self, minutes: int) -> None: ...

    def instance_facts(self) -> dict[str, str]: ...

    def tag(self, name: str) -> str: ...


class LinuxSystem:
    """Linux の計算機の上の実装。"""

    def __init__(self, *, uptime_path: Path = Path("/proc/uptime")) -> None:
        self._uptime_path = uptime_path
        self._token: str | None = None

    def now(self) -> datetime:
        return datetime.now(UTC)

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def boot_time(self) -> datetime:
        try:
            uptime = float(self._uptime_path.read_text(encoding="ascii").split()[0])
        except (OSError, ValueError, IndexError) as exc:
            raise SystemError_(f"起動からの時間を読めない: {exc}") from exc
        return self.now() - timedelta(seconds=uptime)

    def schedule_shutdown(self, minutes: int) -> None:
        try:
            subprocess.run(
                ["shutdown", "-h", f"+{int(minutes)}"],
                check=True,
                capture_output=True,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            raise SystemError_(f"電源を切る予約を置けない: {exc}") from exc

    def _imds(self, path: str) -> str:
        try:
            if self._token is None:
                request = urllib.request.Request(
                    f"{IMDS}/api/token",
                    method="PUT",
                    headers={"X-aws-ec2-metadata-token-ttl-seconds": _TOKEN_TTL},
                )
                with urllib.request.urlopen(request, timeout=_IMDS_TIMEOUT) as response:
                    self._token = response.read().decode("ascii")
            request = urllib.request.Request(
                f"{IMDS}/{path}", headers={"X-aws-ec2-metadata-token": self._token}
            )
            with urllib.request.urlopen(request, timeout=_IMDS_TIMEOUT) as response:
                text: str = response.read().decode("utf-8")
                return text
        except (OSError, ValueError) as exc:
            raise SystemError_(f"計算機の情報を読めない（{path}）: {exc}") from exc

    def instance_facts(self) -> dict[str, str]:
        return {
            "instance_id": self._imds("meta-data/instance-id"),
            "instance_type": self._imds("meta-data/instance-type"),
            "image_id": self._imds("meta-data/ami-id"),
        }

    def tag(self, name: str) -> str:
        return self._imds(f"meta-data/tags/instance/{name}").strip()
