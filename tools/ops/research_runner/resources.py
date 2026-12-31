"""空き（スロット）・メモリ・ディスク・見積りの計算（D25 §4.4・§4.5・§4.6、決定 146・147）。

- **空き**: 計算の重い処理は同時に 2 つまで（決定 146）。並列を要求して起動した探索の run は 2 つと
  数え、順番を要求したものと再現・審査・最終検証は 1 つと数える（D26 の決定「① (a)、」）。
- **並列の条件**（仮置き 37）: 並列の実験（探索の run と再現）は、実行中の重い処理が 0 のときだけ
  起動する。1 つ実行中なら順番（1 つ）で、空きメモリ 8 GiB 以上のときだけ起動する。並列を要求した
  run の中の空きメモリの検査（4.9 GiB。D67 第3.5節。
  足りなければ run が順番に切り替える）は run の側が行い、Voyager Research Engine は要求した方式で
  枠を数える（D26 の仮置き 6）。Voyager Research Engine は並列のメモリの値を持たない。
- **空きメモリ**（仮置き 18）: `vm_stat` の free・inactive・speculative のページの合計。
- **ディスク**（決定 147）: 重い処理の起動の前に 25 GB 以上。
- **見積り**（仮置き 17）: 模擬する日数 2 組 ×（5 × N × 728 + 1,743 + 1,743）日 × 約 1.40 秒/日。
  この式は 2 組を順番に実行する前提の秒数なので、順番（`serial`）で起動する run にはそのまま当て、
  並列（`parallel`。枠 2 つ）で起動する run にはその半分（切り捨て）を当てる（D25 の仮置き 17 の
  【2026-12-02 注記】。人間の決定「並列のときだけ半分にする（推奨）」）。方式は起動の時に要求した
  もの（`launch.json` の `variant_mode` と同じ）。上限は見積りの 2 倍（探索の run だけ。
  仮置き 31）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

__all__ = [
    "DISK_FLOOR_BYTES",
    "MAX_SLOTS",
    "MEMORY_FLOOR_BYTES",
    "PARALLEL",
    "SCREENING_DAYS",
    "SERIAL",
    "SlotPlan",
    "estimate_seconds",
    "screening_estimate_seconds",
    "stage_estimate_seconds",
    "free_memory_from_vm_stat",
    "plan_slots",
]

MAX_SLOTS: Final = 2
MEMORY_FLOOR_BYTES: Final = 8 * 1024**3
DISK_FLOOR_BYTES: Final = 25 * 1000**3
#: 方式の値（包みの `--variant-mode`。main 4c947a8 で確認済み）。
PARALLEL: Final = "parallel"
SERIAL: Final = "serial"
#: 仮置き 17 の式の値（D22 §2.4）。
_DAYS_PER_TRIAL: Final = 5 * 728
_FIXED_DAYS: Final = 1743 + 1743
_VARIANTS: Final = 2
_SECONDS_PER_DAY: Final = 1.40


def estimate_seconds(trials: int, *, mode: str) -> int:
    """1 実験の見積り（秒。成績を使わずに決まる）。`mode` は起動の時に要求した方式
    （`PARALLEL` か `SERIAL`）。並列は順番の値の半分（切り捨て）。"""
    if trials < 1:
        raise ValueError("試行の数は 1 以上")
    if mode not in {PARALLEL, SERIAL}:
        raise ValueError(f"方式は {PARALLEL} か {SERIAL}: {mode!r}")
    days = _VARIANTS * (_DAYS_PER_TRIAL * trials + _FIXED_DAYS)
    serial = int(days * _SECONDS_PER_DAY)
    return serial // 2 if mode == PARALLEL else serial


#: 事前スクリーニングの期間（最初の選定区間 2017-03-25〜2019-03-23）の日数（D46 §3.5、決定 D46-3）。
SCREENING_DAYS: Final = 728


def screening_estimate_seconds(trials: int) -> int:
    """事前スクリーニング 1 回の見積り（秒。成績を使わずに決まる）。決定 D46-P13 の「試行の
    数 × 2 年の単位の見積り」を、探索の run の見積りと同じ 1 日あたりの秒数（仮置き 17 の
    約 1.40 秒/日）で、標準の組 1 つ・事前スクリーニングの期間の日数として数える（実装 PR 4 の
    仮置き。上限はこの 2 倍）。"""
    if trials < 1:
        raise ValueError("試行の数は 1 以上")
    return int(trials * SCREENING_DAYS * _SECONDS_PER_DAY)


def stage_estimate_seconds(variants: int) -> int:
    """軽い形の段 1 つの見積り（秒。成績を使わずに決まる。D45 §20.2、仮決定 h）。

    探索の run の式（仮置き 17）の日数を、段の分（組ごとに検証区間と経路の日数だけ。選定区間は
    実行しない）に替えた、順番に実行する前提の値。上限はこの 2 倍。`variants` は実行する組の数
    （1 か 2）。まだどこからも使わない（使うのは段を Voyager Research Engine につなぐ PR）。"""
    if variants not in {1, _VARIANTS}:
        raise ValueError(f"組の数は 1 か {_VARIANTS}")
    return int(variants * _FIXED_DAYS * _SECONDS_PER_DAY)


@dataclass(frozen=True, slots=True)
class SlotPlan:
    """起動してよいか・何を要求するか（`mode` は探索の run の方式。他の処理は `None`）。"""

    allowed: bool
    slots: int
    mode: str | None
    why: str = ""


def plan_slots(*, used: int, heavy_running: int, free_memory: int, run: bool) -> SlotPlan:
    """起動の前の検査の 1（D25 §4.4）。`run` は並列を要求できるもの（探索の run と再現）か。"""
    if used >= MAX_SLOTS:
        return SlotPlan(False, 0, None, "空きが無い")
    if run and heavy_running == 0 and used == 0:
        return SlotPlan(True, 2, PARALLEL)
    if heavy_running >= 1 and free_memory < MEMORY_FLOOR_BYTES:
        return SlotPlan(False, 0, None, "空きメモリが 8 GiB 未満")
    return SlotPlan(True, 1, SERIAL if run else None)


_PAGE_SIZE: Final = re.compile(r"page size of ([0-9]+) bytes")
_PAGES: Final = re.compile(r"^Pages (free|inactive|speculative):\s+([0-9]+)\.", re.MULTILINE)


def free_memory_from_vm_stat(text: str) -> int:
    """`vm_stat` の出力から再利用できるメモリの近似（バイト。仮置き 18）。読めなければ 0。"""
    page = _PAGE_SIZE.search(text)
    if page is None:
        return 0
    pages = sum(int(count) for _, count in _PAGES.findall(text))
    return pages * int(page.group(1))
