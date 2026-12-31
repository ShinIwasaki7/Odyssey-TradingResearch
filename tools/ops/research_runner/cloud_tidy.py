"""研究の保存先（S3）の片づけと、取り残しの計算機の知らせの部品（D37 §4.3・§5.3.4 の片付けの行・
§5.6・§7、仮置き 28・33、D32 の決定 1〜20。D37 の実装 PR 7）。

Voyager Research Engine の本体（`runner.py`）が使う、状態を持たない部品だけを置く。片づけの条件・
保存先の単位・記録（`checks.deleted_places`・`kept_places`）は D32 の手元の片づけ（`disk.py`）と
同じものを使う（規則を 2 つにしない。D37 の仮置き 33）。

- **保存先の接頭辞**: `run:v<版>` は、その版の探索の記録にある run の識別子ごとの `runs/<run_id>/`。
  `repro:v<版>` は `runs/reproductions/<実験>/v<版>/runs/` と、やり直しの出力の
  `runs/reproductions/<実験>/v<版>/redo-<n>/runs/`（D56 §6.2。照合の報告 `reproduction.json` と、
  再現の保存先の基点のほかのものは消さない。D32 の仮置き 22・§3.14 の 3）。
- **消す順**（D37 の仮置き 33）: 完成の印から。`manifest.json`（run 本体の完成の印）→
  `evaluation.json`（評価の成果物の完成の印）→ ほか（名前の順）。途中で止まっても、読む側
  （計算機の係の上げ込みの (a)〜(c)・審査・再現）は「無い」と読む。
- **消した一覧の行**: `{"store": "s3", "path": <物の名前>, "size": <バイト>, "etag": <ETag>}`。
  手元の片づけと同じファイル（`runs/runner/deleted/<時刻>.jsonl`）に書き足す（`store` で見分ける）。
- **run の識別子の索引**: 研究の保存先の `runs/experiments/` のうち、探索の記録の表
  （`search/` の下の `trial_units.parquet`）だけを作業用の写しに取ってくる（`sync_tree` の
  `select`）。読み方は手元と同じ（評価の口の `run_ids`）。
- **取り残しの知らせの記録**（`StrayLog`）: `runs/runner/state/cloud/strays.json`（知らせの issue の
  番号と、知らせ済みの計算機の識別子）。カードの状態・全体の状態のファイルには項目を足さない
  （D37 の仮置き 62）。

成績を読まない（物の名前・大きさ・ETag・計算機の識別子と状態だけ）。macOS の前提を入れない
（D37 §11 の 1）。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from tools.ops.research_runner.disk import REPRO_RUNS, is_run_id, redo_number
from tools.ops.research_runner.state import write_json
from tools.ops.research_runner.store import ObjectInfo, check_key
from tools.ops.research_runner.workcopy import EXPERIMENTS_PREFIX

__all__ = [
    "INDEX_DIR",
    "STRAYS_FILE",
    "StrayLog",
    "deletion_order",
    "index_dirs",
    "is_repro_copy",
    "is_trial_units_record",
    "listing_line",
    "repro_prefix",
    "repro_runs_prefix",
    "run_prefix",
]

#: 研究の保存先の探索の記録の表だけを写す作業用の写し（作業用の写しのルートディレクトリの下。
#: いつ消してもよい）。
INDEX_DIR: Final = "tidy-index"
#: 取り残しの知らせの記録（`runs/runner/state/cloud/` の下）。
STRAYS_FILE: Final = "strays.json"
#: 探索の記録の表（評価の口の `run_ids` が読む `search/` の下の `trial_units.parquet`）。
_TRIAL_UNITS: Final = re.compile(
    r"runs/experiments/[^/]+/v[1-9][0-9]*/search/(?:[^/]+/)*trial_units\.parquet"
)
_VERSION: Final = re.compile(r"v([1-9][0-9]*)")
#: 完成の印（先に消す。D37 の仮置き 33）。
_MARKS: Final = ("manifest.json", "evaluation.json")


def is_trial_units_record(key: str) -> bool:
    return _TRIAL_UNITS.fullmatch(key) is not None


def run_prefix(run_id: str) -> str:
    """run の詳細の接頭辞 `runs/<run_id>`（64 桁の 16 進の名前だけ。D32 の仮置き 4 の守り）。"""
    if not is_run_id(run_id):
        raise ValueError(f"run の識別子でない: {run_id!r}")
    return check_key(f"runs/{run_id}")


def repro_prefix(experiment: str, version: int) -> str:
    """再現の出力の基点の接頭辞（照合の報告とやり直しの出力を含む。D56 §6.2）。"""
    return check_key(f"runs/reproductions/{experiment}/v{version}")


def repro_runs_prefix(experiment: str, version: int) -> str:
    """再現の出力の `runs/` の接頭辞（照合の報告は含まない。D32 の仮置き 22）。"""
    return check_key(f"{repro_prefix(experiment, version)}/{REPRO_RUNS}")


def is_repro_copy(name: str) -> bool:
    """基点からの相対の名前が計算の写し（`runs/` か、やり直しの出力 `redo-<n>/runs/` の下の物）か。
    照合の報告と基点のほかのものは写しでない（D32 の仮置き 22、D56 §6.2）。"""
    head, _, rest = name.partition("/")
    if redo_number(head) is not None:
        head, _, rest = rest.partition("/")
    return head == REPRO_RUNS and bool(rest)


def deletion_order(objects: Iterable[ObjectInfo]) -> list[ObjectInfo]:
    """消す順: `manifest.json` → `evaluation.json` → ほか（同じ組の中は名前の順）。"""

    def rank(info: ObjectInfo) -> tuple[int, str]:
        name = info.key.rsplit("/", 1)[-1]
        return (_MARKS.index(name) if name in _MARKS else len(_MARKS), info.key)

    return sorted(objects, key=rank)


def listing_line(info: ObjectInfo) -> dict[str, Any]:
    """消した一覧の 1 行（物の名前・大きさ・ETag。D37 の仮置き 33）。"""
    return {"store": "s3", "path": info.key, "size": info.size, "etag": info.etag}


def index_dirs(cache: Path) -> dict[tuple[str, int], Path]:
    """索引の写しの中の版のディレクトリ（`<cache>/runs/experiments/<実験>/v<版>`）。"""
    root = cache / EXPERIMENTS_PREFIX
    found: dict[tuple[str, int], Path] = {}
    if not root.is_dir():
        return found
    for experiment in sorted(root.iterdir()):
        if not experiment.is_dir() or experiment.is_symlink():
            continue
        for child in sorted(experiment.iterdir()):
            matched = _VERSION.fullmatch(child.name)
            if matched is not None and child.is_dir() and not child.is_symlink():
                found[(experiment.name, int(matched.group(1)))] = child
    return found


@dataclass(frozen=True, slots=True)
class StrayLog:
    """取り残しの知らせの記録（知らせの issue の番号と、知らせ済みの計算機の識別子）。"""

    root: Path

    @property
    def path(self) -> Path:
        return self.root / STRAYS_FILE

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    @property
    def issue(self) -> int | None:
        value = self._load().get("issue")
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    @property
    def notified(self) -> frozenset[str]:
        values = self._load().get("notified") or []
        return frozenset(str(item) for item in values) if isinstance(values, list) else frozenset()

    def save(self, *, issue: int | None, notified: Iterable[str]) -> None:
        write_json(self.path, {"issue": issue, "notified": sorted(set(notified))})
