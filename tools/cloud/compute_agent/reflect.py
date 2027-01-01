"""版のディレクトリの作業用の写しを、研究の保存先の正本に反映する（D37 §5.3.3、仮置き 52）。

**差し替え口**: 版のディレクトリの読み書きの正本の口は、実装 PR 5 の保存先の口
（`tools/ops/research_runner/` の中。反映の規則と `VERSION_DIR_CONFLICT`）が持つ。本 PR では、
計算機の係だけで完結する最小の形をこの 1 つの関数 `reflect_version_dir` にまとめ、PR 5 の後に
その口へ差し替える（本 PR の仮置き）。規則は D37 §5.3.3 のとおり:

1. 書き手は、作業用の写しを取ってきた時点の正本の一覧（物の名前と SHA-256・ETag）を記録する
   （`Baseline`）。
2. 反映の計画（物ごとに「書く（新しい SHA-256）・消す」の並び）を作る。並びは、ふつうの物を書く
   → 消す → 完成の印になる記録を書く（`COMPLETION_RECORDS` の順）。退避の世代の付け替えは「新しい
   名前に写してから古い名前を消す」になる（書くが消すより先）。
3. 計画を `jobs/<id>/reflect_plan.json` に書いてから、正本の一覧を読み、物ごとに「控えのまま」か
   「計画の操作を済ませた後の姿」のどちらかなら続ける（済んだ操作は飛ばし、残りを計画の順に行う）。
   どちらでもない物が 1 つでもあれば反映せず、食い違い（`VERSION_DIR_CONFLICT`）を返す。
4. `console.log` は反映しない（読まない・上げない。D37 §5.2 の手順 5）。
5. 作業用の写しにふつうのファイルでない物（リンクなど）があれば、正本へ写す形が決まらないので
   反映せず、`unsupported` を返す。これは正本との食い違い（`VERSION_DIR_CONFLICT`）ではなく、
   計算機の係が上げきれなかったこと（`done.json` の `failures`。D37 §5.2.1 の 16）として扱う。

計画のファイルには、呼び手が渡した「反映が済んだときの結果」（`result`。`done.json` と同じ名前の
項目）も書く。`done.json` の前に計算機が消えたとき、Voyager Research Engine が計画と正本を照らし、
すべて済んでいればこの結果を採る（D37 §5.3.3 の 2027-01-01 の注記）。

「控えのまま」は ETag が記録と同じこと、「計画の後の姿」は、書く物なら付記の SHA-256 が計画と同じ
こと、消す物なら無いこと。計画に無い物は「控えのまま」だけを認める。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from tools.cloud.compute_agent.store import ObjectStore, file_sha256

__all__ = [
    "COMPLETION_RECORDS",
    "EXCLUDED_NAMES",
    "Baseline",
    "ReflectOp",
    "ReflectOutcome",
    "local_listing",
    "plan_ops",
    "reflect_version_dir",
]

#: 完成の印になる記録（最後に、この順に書く。D37 §5.3.3）。
COMPLETION_RECORDS: Final = (
    "search/ledger_execution.json",
    "experiment_outcome.json",
    "exit_code.txt",
)
#: 反映しない物（D37 §5.2 の手順 5。`console.log` は読まない・上げない）。
EXCLUDED_NAMES: Final = frozenset({"console.log"})


@dataclass(frozen=True, slots=True)
class Baseline:
    """取ってきた時点の正本の 1 つの物（中身の SHA-256 と ETag）。"""

    sha256: str
    etag: str


@dataclass(frozen=True, slots=True)
class ReflectOp:
    """反映の計画の 1 つの操作。"""

    action: Literal["put", "delete"]
    name: str
    sha256: str | None = None


@dataclass(frozen=True, slots=True)
class ReflectOutcome:
    """反映の結果。`conflict` か `unsupported` が `None` でなければ反映していない（正本は不変）。

    `conflict` は正本が記録とも計画の後の姿とも違うこと（`VERSION_DIR_CONFLICT`）、`unsupported` は
    作業用の写しにふつうのファイルでない物があること（上の説明の 5）。
    """

    conflict: str | None
    objects: int = 0
    size: int = 0
    unsupported: str | None = None


def local_listing(directory: Path) -> dict[str, str]:
    """作業用の写しの物の名前（`/` 区切りの相対の名前）と SHA-256（反映しない物を除く）。

    ふつうのファイルでない物（リンクなど）があれば `ValueError`（正本へ写す形が決まらない）。
    """
    root = Path(directory)
    entries: dict[str, str] = {}
    if not root.exists():
        return entries
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"作業用の写しにリンクがある: {path}")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError(f"作業用の写しにふつうのファイルでない物がある: {path}")
        name = path.relative_to(root).as_posix()
        if name in EXCLUDED_NAMES:
            continue
        entries[name] = file_sha256(path)
    return entries


def plan_ops(local: Mapping[str, str], baseline: Mapping[str, Baseline]) -> list[ReflectOp]:
    """記録と作業用の写しの差から、反映の計画を作る（上の説明の 2）。"""
    puts = [
        ReflectOp("put", name, sha)
        for name, sha in sorted(local.items())
        if name not in baseline or baseline[name].sha256 != sha
    ]
    deletes = [ReflectOp("delete", name) for name in sorted(baseline) if name not in local]
    ordinary = [op for op in puts if op.name not in COMPLETION_RECORDS]
    final = sorted(
        (op for op in puts if op.name in COMPLETION_RECORDS),
        key=lambda op: COMPLETION_RECORDS.index(op.name),
    )
    return [*ordinary, *deletes, *final]


def _plan_payload(
    remote_prefix: str,
    baseline: Mapping[str, Baseline],
    ops: Sequence[ReflectOp],
    result: Mapping[str, Any] | None,
) -> bytes:
    payload: dict[str, Any] = {
        "remote_prefix": remote_prefix,
        "baseline": {
            name: {"sha256": entry.sha256, "etag": entry.etag}
            for name, entry in sorted(baseline.items())
        },
        "ops": [{"action": op.action, "name": op.name, "sha256": op.sha256} for op in ops],
    }
    if result is not None:
        payload["result"] = dict(result)
    return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def reflect_version_dir(
    store: ObjectStore,
    *,
    local_dir: Path,
    remote_prefix: str,
    baseline: Mapping[str, Baseline],
    plan_key: str,
    result: Mapping[str, Any] | None = None,
) -> ReflectOutcome:
    """作業用の写しを正本に反映する（上の説明の 1〜4。やり直してよい）。

    `result` は、この反映が済んだときの仕事の結果（計画のファイルに書くだけ。上の説明）。

    `StoreError`（届かない）はそのまま上げる（呼び手が間隔を空けてやり直す）。
    """
    try:
        local = local_listing(local_dir)
    except ValueError as exc:
        return ReflectOutcome(conflict=None, unsupported=str(exc))
    ops = plan_ops(local, baseline)
    if ops:
        store.put_bytes(plan_key, _plan_payload(remote_prefix, baseline, ops, result))
    current = {info.key[len(remote_prefix) :]: info.etag for info in store.list(remote_prefix)}
    planned = {op.name: op for op in ops}
    done: set[str] = set()
    conflicts: list[str] = []
    for name in sorted(set(baseline) | set(planned) | set(current)):
        etag = current.get(name)
        base = baseline.get(name)
        as_baseline = (etag is None and base is None) or (
            etag is not None and base is not None and etag == base.etag
        )
        op = planned.get(name)
        as_planned = False
        if op is not None and op.action == "delete":
            as_planned = etag is None
        elif op is not None and etag is not None and not as_baseline:
            head = store.head(remote_prefix + name)
            as_planned = head is not None and head.sha256 == op.sha256
        if as_planned:
            done.add(name)
        if not (as_baseline or as_planned):
            conflicts.append(name)
    if conflicts:
        shown = ", ".join(conflicts[:10])
        return ReflectOutcome(
            conflict=(
                f"正本の {remote_prefix} が取ってきた時点の記録とも反映の計画の後の姿とも違う物が"
                f" {len(conflicts)} 個ある（{shown}）。反映しない（D37 §5.3.3 の"
                " VERSION_DIR_CONFLICT）"
            )
        )
    objects = 0
    size = 0
    for op in ops:
        if op.name in done:
            continue
        if op.action == "delete":
            store.delete(remote_prefix + op.name)
            continue
        path = Path(local_dir) / op.name
        if op.sha256 is None:  # pragma: no cover - plan_ops always sets it for put
            raise ValueError(f"書く物に SHA-256 が無い: {op.name}")
        store.put_file(remote_prefix + op.name, path, op.sha256)
        objects += 1
        size += path.stat().st_size
    return ReflectOutcome(conflict=None, objects=objects, size=size)
