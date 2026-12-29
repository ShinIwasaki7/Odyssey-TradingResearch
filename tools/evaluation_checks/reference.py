"""前の実行との照合（D31-8 = (a)。格子の一部だけを実行したとき、前の実行にもある組が同じ結果に
なるかを確かめる。すべて人工の値）。

照合は組ごとの判定の列のハッシュ（D31 §6.1）で行う。次の 2 つがそろうときだけ比べる:

- 実行の設定: 基の seed・1 組の繰り返しの回数・研究ポリシー（名前・版・ダイジェスト）が同じ。
- 組の設定: `config.yaml` の組の行（番号・母数。番号は seed の材料）が同じ。

どちらかが違う組は「比べられない」とし、一致とも不一致とも書かない。前の実行に無い組（足した組）は
照合の一覧に入れない。

前の実行の保存先として読むのは `summary.json` と `config.yaml` の 2 つだけで、`runs/`・
`research/`・`data/` の下は読まない（本物の成績を読まない守り。D31 §6.2）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import yaml

# 道の判定の補助は `tools/evaluation_checks/paths.py` に寄せた（D35 の PR 3-3）。
# 元の名前を別名で残す。
from tools.evaluation_checks.paths import is_within as _is_within

__all__ = [
    "FORBIDDEN_REFERENCE_ROOTS",
    "MATCH",
    "MISMATCH",
    "NOT_COMPARABLE",
    "ReferenceLocationError",
    "ReferenceRun",
    "compare_with_reference",
    "load_reference",
]

#: 前の実行として読まない保存先（リポジトリのルートディレクトリからの相対。本物の
#: 成果物・台帳・データ）。
FORBIDDEN_REFERENCE_ROOTS: Final = (Path("runs"), Path("research"), Path("data"))

#: 照合の状態。
MATCH: Final = "match"
MISMATCH: Final = "mismatch"
NOT_COMPARABLE: Final = "not_comparable"

#: 実行の設定のうち、そろわないと比べられない項目（`config.yaml` の鍵）。
_RUN_KEYS: Final = ("base_seed", "replicates_per_scenario", "policy")


class ReferenceLocationError(ValueError):
    """前の実行の保存先が本物の成果物・台帳・データの保存先の下にある。"""


@dataclass(frozen=True, slots=True)
class ReferenceRun:
    """読んだ前の実行（保存先・設定・要約）。"""

    path: Path
    config: Mapping[str, Any]
    summary: Mapping[str, Any]


def _mapping(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a mapping")
    return value


def load_reference(path: Path, repo_root: Path) -> ReferenceRun:
    """前の実行の `config.yaml` と `summary.json` を読む（D31 の実行の形でなければ止める）。"""
    root = repo_root.resolve()
    resolved = (path if path.is_absolute() else root / path).resolve()
    for forbidden in FORBIDDEN_REFERENCE_ROOTS:
        if _is_within(resolved, (root / forbidden).resolve()):
            raise ReferenceLocationError(
                f"前の実行の保存先 {resolved} は {forbidden.as_posix()}/ の下にある。"
                "見分ける力の検査の照合は本物の成果物・台帳・データを読まない（D31 §6.2）"
            )
    config = _mapping(
        yaml.safe_load((resolved / "config.yaml").read_text(encoding="utf-8")), "config.yaml"
    )
    summary = _mapping(
        json.loads((resolved / "summary.json").read_text(encoding="utf-8")), "summary.json"
    )
    for label, document in (("config.yaml", config), ("summary.json", summary)):
        if document.get("design") != "D31":
            raise ValueError(f"{label} of {resolved} is not a D31 run")
    if not isinstance(config.get("scenarios"), list) or not isinstance(
        summary.get("scenarios"), list
    ):
        raise ValueError(f"the run at {resolved} has no scenario list")
    return ReferenceRun(path=resolved, config=config, summary=summary)


def _by_name(entries: Sequence[Any]) -> dict[str, Mapping[str, Any]]:
    found: dict[str, Mapping[str, Any]] = {}
    for entry in entries:
        if isinstance(entry, Mapping) and isinstance(entry.get("name"), str):
            found[entry["name"]] = entry
    return found


def compare_with_reference(
    reference: ReferenceRun,
    *,
    document: Mapping[str, Any],
    summary: Mapping[str, Any],
) -> dict[str, Any]:
    """この実行の組のうち前の実行にもある組を、判定の列のハッシュで照合する。

    `document` はこの実行の `config.yaml` の中身、`summary` はこの実行の `summary.json` の中身。
    `all_match` は、照合した組が 1 つ以上あり、すべて一致したときだけ真。
    """
    differing = [key for key in _RUN_KEYS if document.get(key) != reference.config.get(key)]
    reference_configs = _by_name(reference.config["scenarios"])
    reference_summaries = _by_name(reference.summary["scenarios"])
    own_summaries = _by_name(summary["scenarios"])
    rows: list[dict[str, Any]] = []
    for entry in document["scenarios"]:
        name = entry["name"]
        if name not in reference_configs:
            continue
        expected = reference_summaries.get(name, {}).get("verdict_hash")
        actual = own_summaries[name]["verdict_hash"]
        reason: str | None = None
        if differing:
            status, reason = NOT_COMPARABLE, f"実行の設定が違う: {', '.join(differing)}"
        elif dict(reference_configs[name]) != dict(entry):
            status, reason = NOT_COMPARABLE, "組の設定（番号・母数）が違う"
        elif not isinstance(expected, str):
            status, reason = NOT_COMPARABLE, "前の要約に判定の列のハッシュが無い"
        else:
            status = MATCH if expected == actual else MISMATCH
        rows.append(
            {
                "name": name,
                "status": status,
                "expected": expected,
                "actual": actual,
                "reason": reason,
            }
        )
    return {
        "reference": str(reference.path),
        "reference_config_hash": reference.summary.get("config_hash"),
        "scenarios": rows,
        "all_match": bool(rows) and all(row["status"] == MATCH for row in rows),
    }
