"""Mac で実行された比較の基準の実験を、研究の保存先の共有の写しへ少しずつ上げる部品（D45 第18節）。

人間の決定 2026-12-19（問い 1 = D）: Mac で実行された基準の実験は、基準 1 つにつき一度だけ研究の
保存先の正本でない共有の場所（名前に一覧のダイジェストを含む。`shared_baseline_prefix`）へ上げ、
後の AWS の仕事が使い回す。人間の決定 2026-12-20（仮置き A3a-3 = B）: 別のプロセスを切り離して
起動せず、Voyager Research Engine が 1 歩ごとの手入れの中で、時間の枠
（`SHARE_STEP_SECONDS`。仮の値）を使い切るまで物を 1 つずつ上げ、次の 1 歩で続きから上げる。

上げる順番の記録（`PendingShare`）は Voyager Research Engine の状態の保存先の
`baselines/share/<基準の実験>.json` に 1 つずつ置く（基準の実験・一覧のダイジェスト・頼んだ時刻・
上げ終えた物の記録）。頼むのは Voyager Research Engine だけ（AWS のカードの取り出しの時と、
AWS の探索の仕事を作る時。仮置き A3a-2）。

1 歩の手順（`share_step`。保存先の形は `tools.ops.baselines.delivery`）:

1. 記録のダイジェストの完了の印が保存先にあれば、何もせずに「完了」。
2. 手元の `runs/experiments/<基準>/v1/` の結末から経路の区間の run の識別子を読む。結末が完了で
   ない（run の識別子が空）・読めない・run の詳細が手元に無いときは上げない（「上げない」）。
3. 版のディレクトリの物（`console.log` を除く）を `<接頭辞>runs/experiments/<基準>/v1/<名前>` に、
   各 run の詳細の物を `<接頭辞>runs/<run_id>/<名前>` に 1 つずつ上げる。記録にあって手元の大きさと
   更新時刻が同じ物は飛ばす。保存先に同じ SHA-256 の物が既にあれば上げない（途中で止まった前の
   1 歩の続きから）。物の前ごとに時間の枠を確かめ、使い切っていればそこでやめる（「途中」）。
   上げ始めた物は枠を過ぎても上げ終える（大きさの上限は置かない。仮の決まり）。1 歩に少なくとも
   1 つは上げる（1 歩の前置きだけで枠を使い切っても止まらないように）。
4. 全部が上がったら手元の一覧のダイジェストを作り直し、記録の値と違えば新しい値で最初から
   上げ直す（「やり直し」。完了の印を書かない）。
5. 最後に完了の印 `complete.json` を書く（「完了」）。

保存先に届かないときは `ToolFailure`（`StoreUnavailable`）をそのまま上げる（呼び手は記録を保存して
次の 1 歩で続ける。カードを止めず・問わない）。成績の数値を読まない・出さない（読むのは識別子・
名前・大きさ・SHA-256 だけ）。
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Final

from tools.cloud.compute_agent.job import HEX64, listing_digest, shared_baseline_prefix
from tools.ops.baselines.delivery import (
    BASELINE_VERSION,
    complete_key,
    complete_payload,
    local_listing,
    parse_complete,
)
from tools.ops.research_runner.reflect import NEVER_REFLECTED
from tools.ops.research_runner.store import LocalStore, ObjectStore, sha256_hex, version_prefix

__all__ = [
    "SHARE_STEP_SECONDS",
    "STATUS_COMPLETE",
    "STATUS_PARTIAL",
    "STATUS_REFUSED",
    "STATUS_RESTARTED",
    "PendingShare",
    "ShareStep",
    "load_pending",
    "pending_path",
    "save_pending",
    "share_step",
]

#: 1 歩の中で共有の写しを上げてよい時間（秒。D45 第18節の仮置き A3a-3 の決定 B の仮の値）。
SHARE_STEP_SECONDS: Final = 120

#: 1 歩の結果: 完了の印がある（書いた・既にあった）。
STATUS_COMPLETE: Final = "complete"
#: 時間の枠を使い切った（次の 1 歩で続ける）。
STATUS_PARTIAL: Final = "partial"
#: 手元が変わった（新しいダイジェストで次の 1 歩から上げ直す）。
STATUS_RESTARTED: Final = "restarted"
#: 上げない（版のディレクトリが無い・結末が完了でないか候補の組の結果が無い・run の詳細が手元に
#: 無い）。
STATUS_REFUSED: Final = "refused"


@dataclass
class PendingShare:
    """上げる順番の記録 1 つ（基準の実験ごと）。

    `done` は上げ終えた（か同じ中身が保存先にあった）物の記録: 保存先の物の名前 →
    `[手元の大きさ, 手元の更新時刻（ナノ秒）, SHA-256]`。
    """

    experiment: str
    digest: str
    requested_at: str
    done: dict[str, list[Any]] = field(default_factory=dict)

    def payload(self) -> dict[str, Any]:
        return {
            "experiment": self.experiment,
            "listing_digest": self.digest,
            "requested_at": self.requested_at,
            "done": dict(sorted(self.done.items())),
        }


@dataclass(frozen=True, slots=True)
class ShareStep:
    """1 歩の結果（`status` は上の 4 つのどれか。`detail` は上げない理由だけ）。"""

    status: str
    uploaded: int = 0
    finished: int = 0
    objects: int = 0
    detail: str = ""


def pending_path(root: Path, experiment: str) -> Path:
    """記録の保存先（`<Voyager Research Engine の状態>/baselines/share/<基準の実験>.json`。
    `root` はその親）。"""
    return root / f"{experiment}.json"


def load_pending(path: Path) -> PendingShare | None:
    """記録を読む（無い・形が違うときは `None`。形が違う記録は呼び手が消して頼み直す）。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    experiment = data.get("experiment")
    digest = data.get("listing_digest")
    requested = data.get("requested_at")
    done = data.get("done") or {}
    if (
        not isinstance(experiment, str)
        or not isinstance(digest, str)
        or not HEX64.fullmatch(digest)
        or not isinstance(requested, str)
        or not isinstance(done, dict)
    ):
        return None
    return PendingShare(
        experiment=experiment,
        digest=digest,
        requested_at=requested,
        done={str(key): list(value) for key, value in done.items() if isinstance(value, list)},
    )


def save_pending(path: Path, pending: PendingShare) -> None:
    """記録を書く（一時のファイルに書いてから名前を付け替える）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(pending.payload(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def _items(
    local: LocalStore, experiment: str, target: str
) -> tuple[list[tuple[str, str]], tuple[str, ...]] | str:
    """上げる物（手元の名前・保存先の名前）の並びと経路の run の識別子。上げないときは理由の文。"""
    from odyssey_fx.app.baseline_source import baseline_is_complete, baseline_path_run_ids

    prefix = version_prefix(experiment, BASELINE_VERSION)
    names = [
        info.key
        for info in local.list(prefix)
        if PurePosixPath(info.key).name not in NEVER_REFLECTED
    ]
    if not names:
        return f"手元に {prefix}/ が無いか空"
    try:
        if not baseline_is_complete(local.root / prefix):
            return "基準の実験の結末が完了でないか、候補の組の結果が無い"
        # 完了していれば、経路の区間の run が 1 本も無くても上げる（版のディレクトリだけ）。
        runs = baseline_path_run_ids(local.root / prefix)
    except (ValueError, OSError) as exc:  # `KernelValueError` は `ValueError`
        return f"結末記録・経路の区間の記録を読めない: {exc}"
    items = [(name, f"{target}{name}") for name in names]
    for run_id in runs:
        keys = [info.key for info in local.list(f"runs/{run_id}")]
        if not keys:
            return f"run の詳細 runs/{run_id}/ が手元に無い"
        items += [(key, f"{target}{key}") for key in keys]
    return items, runs


def share_step(
    local: LocalStore,
    pending: PendingShare,
    store: ObjectStore,
    *,
    out_of_time: Callable[[], bool],
    now: Callable[[], str],
) -> ShareStep:
    """1 歩の手順 1〜5（上の説明）。`pending` の記録とダイジェストをその場で書き換える（呼び手が
    保存する。保存先に届かず `ToolFailure` で抜けたときも、それまでの記録を保存してよい）。"""
    experiment, digest = pending.experiment, pending.digest
    raw = store.read(complete_key(experiment, digest))
    if raw is not None and parse_complete(raw, experiment=experiment, digest=digest) is not None:
        return ShareStep(STATUS_COMPLETE)
    found = _items(local, experiment, shared_baseline_prefix(experiment, digest))
    if isinstance(found, str):
        return ShareStep(STATUS_REFUSED, detail=found)
    items, runs = found
    uploaded = 0
    started = False
    for name, key in items:
        try:
            stat = os.lstat(local.root / name)
        except OSError:
            stat = None
        mark = None if stat is None else [stat.st_size, stat.st_mtime_ns]
        entry = pending.done.get(key)
        if mark is not None and entry is not None and entry[:2] == mark:
            continue
        if started and out_of_time():
            return ShareStep(
                STATUS_PARTIAL,
                uploaded=uploaded,
                finished=sum(1 for _, item in items if item in pending.done),
                objects=len(items),
            )
        started = True
        data = local.read(name)
        if data is None or mark is None:
            # 上げている間に手元の物が消えた: 新しいダイジェストで最初から（手順 4 と同じ扱い）。
            return _restart(local, pending)
        sha = sha256_hex(data)
        info = store.info(key)
        if info is None or info.sha256 != sha:
            store.write(key, data)
            uploaded += 1
        pending.done[key] = [*mark, sha]
    if listing_digest(local_listing(local, experiment)) != digest:
        return _restart(local, pending)
    store.write(
        complete_key(experiment, digest),
        complete_payload(
            experiment=experiment,
            digest=digest,
            runs=runs,
            objects=len(items),
            finished_at=now(),
        ),
    )
    return ShareStep(STATUS_COMPLETE, uploaded=uploaded, finished=len(items), objects=len(items))


def _restart(local: LocalStore, pending: PendingShare) -> ShareStep:
    """手元の一覧のダイジェストを作り直し、記録を空にして新しい接頭辞で上げ直す（手順 4）。"""
    listing = local_listing(local, pending.experiment)
    if not listing:
        return ShareStep(
            STATUS_REFUSED,
            detail=f"手元に {version_prefix(pending.experiment, BASELINE_VERSION)}/ が無いか空",
        )
    pending.digest = listing_digest(listing)
    pending.done = {}
    return ShareStep(STATUS_RESTARTED)
