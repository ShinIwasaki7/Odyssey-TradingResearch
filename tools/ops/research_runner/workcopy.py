"""作業用の写し（D37 §5.3.1・§5.3.4、仮置き 43・51・53）。

評価のコマンド（`src/`）・研究の画面・読み戻しは手元のパスの木を読み書きする。S3 が正本の版の
ディレクトリは、そこから**使い捨ての作業用の写し**を取ってきて渡す。作業用の写しは正本ではなく、
いつ消してもよい。手元のディレクトリの実装（Mac のカード）は写しを作らず、正本のパスをそのまま
渡す（いまと同じ動き。仮置き 54）。

- `fetch_version_dir`: 版のディレクトリ 1 つを新しく取ってきて、控え（`reflect.Baseline`）を返す
  （固定・最終検証・計算機の係の手順 4。書いた物は `reflect` の規則で正本に戻す）。
- `sync_tree`: 置き場の接頭辞の下を、ETag が変わった物だけ取ってきて写しを新しくする（研究の画面・
  読み戻し・束縛の記録）。取ってきた時刻を写しの根の `.workcopy.json` に残す（画面に出す。
  仮置き 53）。届かなければ写しを変えずに `StoreUnavailable`（呼び手は最後の写しで続けられる）。
- `binding_tree`: 段 4 の台帳の確かめ（L11）に渡す、全部の版の束縛の記録だけの木（手元のカードは
  手元から、AWS のカードは S3 から）。同じ名前の物の中身が手元と S3 で違えば、木を作らずに
  `BindingConflict`（D37 §5.3.6 の 8）。
- `mirror_bindings`: Mac のカードの束縛の記録の写しを S3 の `runs/experiments/` に置き続ける
  （計算機の上の探索の開始の前の照合のため。仮置き 43）。書く・消すのは自分が写した物だけ。S3 に
  自分が写していない別の中身の物があれば、何も書かずに `BindingConflict`（D37 §5.3.6 の B）。

どれも実行器の状態に依存せず、macOS の前提を入れない（計算機の係からも呼べる。D37 §11 の 1）。
中身は写すだけで、開いて解釈しない（成績を読まない）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from tools.ops.research_runner.reflect import NEVER_REFLECTED, Baseline
from tools.ops.research_runner.store import (
    LocalStore,
    ObjectStore,
    StoreUnavailable,
    VersionDir,
    check_key,
    sha256_hex,
)

__all__ = [
    "BINDING_RECORD",
    "BindingConflict",
    "EXPERIMENTS_PREFIX",
    "WORKCOPY_MANIFEST",
    "SyncResult",
    "binding_tree",
    "fetch_version_dir",
    "fetched_at",
    "is_binding_record",
    "local_binding_keys",
    "mirror_bindings",
    "sync_tree",
]

#: 版のディレクトリの根の接頭辞（手元でも S3 でも同じ。D37 §4.3）。
EXPERIMENTS_PREFIX: Final = "runs/experiments"
#: 作業用の写しの根に置く控え（取ってきた時刻と、物ごとの ETag）。
WORKCOPY_MANIFEST: Final = ".workcopy.json"
#: 束縛の記録（版のディレクトリの `search/` と、退避した世代の `search.<n>/`。D01 §10.3・
#: D09 §11.3）。版と世代の番号の形は評価のコマンドの読み方（`fs_store` の L11）と同じ。実験の名前は
#: 字種で絞らない（L11 は名前を問わずにすべての実験を読むため）。
BINDING_RECORD: Final = re.compile(
    r"runs/experiments/[^/]+/v[1-9][0-9]*/search(\.[1-9][0-9]*)?/ledger_execution\.json"
)


class BindingConflict(Exception):
    """束縛の記録の同じ名前の物の中身が、手元と S3 で違う（`keys` は物の名前。中身は含まない）。

    - `mirror_bindings`: S3 に、自分が写していない（控えに無い）別の中身の物がある（何も書いて
      いない。実行器は全体を `BINDING_MIRROR_CONFLICT` で止める）。
    - `binding_tree`: 手元に版のディレクトリがある版で、同じ名前の物の中身が手元と S3 で違う（木を
      作っていない。実行器は台帳の確かめに通らないものとしてカードを `LEDGER_CHECK_FAILED` で
      止める）。
    """

    def __init__(self, keys: Iterable[str], detail: str) -> None:
        self.keys = tuple(sorted(keys))
        shown = ", ".join(self.keys[:5]) + (" ほか" if len(self.keys) > 5 else "")
        super().__init__(f"{detail}（{shown}）")


def is_binding_record(key: str) -> bool:
    return BINDING_RECORD.fullmatch(key) is not None


def local_binding_keys(local: LocalStore) -> tuple[str, ...]:
    """手元の全部の版の束縛の記録の名前（決まった深さだけを見る。探索の記録の木は辿らない）。"""
    base = local.root / EXPERIMENTS_PREFIX
    found = [
        path.relative_to(local.root).as_posix()
        for path in base.glob("*/v*/search*/ledger_execution.json")
        if not path.is_symlink() and path.is_file()
    ]
    return tuple(sorted(key for key in found if is_binding_record(key)))


def _version_of(key: str) -> str:
    """束縛の記録の名前から、その版のディレクトリの名前（`runs/experiments/<実験>/v<版>`）。"""
    return "/".join(key.split("/")[:4])


def _place(dest: Path, key: str) -> Path:
    path = dest / check_key(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _write(path: Path, data: bytes) -> None:
    tmp = path.parent / f".{path.name}.workcopy-tmp"
    tmp.write_bytes(data)
    os.replace(tmp, path)


def fetch_version_dir(source: VersionDir, dest: Path) -> Baseline:
    """版のディレクトリを `dest` に新しく取ってくる（`dest` は空か無いこと）。控えを返す。

    控えは一覧の ETag と、取ってきた中身の SHA-256（`console.log` は取ってこない）。取ってくる
    途中で物が書き換えられたら（一覧の後に書かれた）、次の反映の前の確かめで食い違いとして見つかる。
    一覧にあった物が読む前に消えていたら、控えから落とすと反映の前の確かめで消えたことを見つけられ
    ないので、取ってくるのをやめ、写しを消して `StoreUnavailable`（呼び手は次の 1 歩で取り直す）。
    """
    if dest.exists() and any(dest.iterdir()):
        raise ValueError(f"作業用の写しの置き場が空でない: {dest}")
    dest.mkdir(parents=True, exist_ok=True)
    objects: dict[str, tuple[str, str | None]] = {}
    for info in source.list():
        if Path(info.key).name in NEVER_REFLECTED:
            continue
        data = source.read(info.key)
        if data is None:
            shutil.rmtree(dest)
            raise StoreUnavailable(f"{info.key}: 一覧の後に消えた（次の 1 歩で取り直す）")
        _write(_place(dest, info.key), data)
        objects[info.key] = (info.etag, sha256_hex(data))
    return Baseline(objects)


@dataclass(frozen=True, slots=True)
class SyncResult:
    fetched: int
    removed: int
    unchanged: int
    fetched_at: str


def _load_manifest(dest: Path) -> dict[str, Any]:
    try:
        data = json.loads((dest / WORKCOPY_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def fetched_at(dest: Path) -> str | None:
    """作業用の写しを最後に取ってきた時刻（UTC の `YYYY-MM-DDTHH:MM:SSZ`）。無ければ `None`。"""
    value = _load_manifest(dest).get("fetched_at")
    return value if isinstance(value, str) else None


def sync_tree(
    store: ObjectStore,
    prefix: str,
    dest: Path,
    *,
    select: Callable[[str], bool] | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> SyncResult:
    """`store` の `prefix` の下を `dest` に写す（ETag が変わった物だけ取ってくる。仮置き 53）。

    `dest` の下の物の名前は置き場と同じ（`dest/<物の名前>`）。前に写して、いま置き場に無い物は
    写しから消す（写しが自分で置いた物のうち、`prefix` の下で `select` に合う物だけ。控えに無い
    ファイルと、ほかの接頭辞で写した物には触れない。同じ `dest` に版のディレクトリ 1 つと全体を
    交互に写しても、互いの物を消さない）。一覧か読みが失敗したら、写しと控えを変えずに
    `StoreUnavailable`。
    """
    previous = _load_manifest(dest)
    known: dict[str, str] = {
        str(key): str(etag) for key, etag in (previous.get("objects") or {}).items()
    }
    base = prefix.strip("/")

    def managed(key: str) -> bool:
        inside = not base or key == base or key.startswith(f"{base}/")
        return inside and (select is None or select(key))

    listing = [
        info
        for info in store.list(prefix)
        if Path(info.key).name not in NEVER_REFLECTED and managed(info.key)
    ]
    wanted = {info.key: info.etag for info in listing}
    fetched: dict[str, bytes] = {}
    for key, etag in wanted.items():
        if known.get(key) == etag and (dest / key).is_file():
            continue
        data = store.read(key)
        if data is None:
            raise StoreUnavailable(f"{key}: 一覧の後に消えた（次の 1 歩で取り直す）")
        fetched[key] = data
    # ここから先は手元だけ（置き場に届かなくても写しが半端にならない順）。
    for key, data in fetched.items():
        _write(_place(dest, key), data)
    removed = 0
    for key in sorted(key for key in set(known) - set(wanted) if managed(key)):
        path = dest / check_key(key)
        if path.is_file() and not path.is_symlink():
            path.unlink()
            removed += 1
    stamp = now().strftime("%Y-%m-%dT%H:%M:%SZ")
    dest.mkdir(parents=True, exist_ok=True)
    objects = {key: etag for key, etag in known.items() if not managed(key)} | wanted
    _write(
        dest / WORKCOPY_MANIFEST,
        (
            json.dumps({"fetched_at": stamp, "objects": dict(sorted(objects.items()))}, indent=1)
            + "\n"
        ).encode("utf-8"),
    )
    return SyncResult(
        fetched=len(fetched),
        removed=removed,
        unchanged=len(wanted) - len(fetched),
        fetched_at=stamp,
    )


def binding_tree(local: LocalStore, remote: ObjectStore | None, cache: Path, dest: Path) -> Path:
    """全部の版の束縛の記録だけの木を `dest` に作り直して、その根を返す（段 4 の L11 の `--out`）。

    研究の置き場が無ければ（すべて Mac のカード）手元の根をそのまま返す（いまと同じ。写さない）。
    ある場合は、S3 の束縛の記録を `cache` に写し（ETag が変わった物だけ）、`dest` を空から作り、
    S3 の分 → 手元の分の順に置く。手元に版のディレクトリがある版は、S3 の分を使わず手元の分だけを
    置く（Mac のカードの正本は手元。仮置き 54。S3 に置いた写しが退避の前の古い世代のままでも、
    「最も新しい世代」の選び方（L11）を手元と同じにするため）。

    ただし、手元に版のディレクトリがある版で、**同じ名前の物が手元と S3 の両方にあり中身が違えば**、
    どちらが正しいかを機械で決めず、木を作らずに `BindingConflict`（人間の決定 2026-12-07。D37
    §5.3.6 の 8）。中身が同じなら止めない。片方にしか無い物・片方にしか無い版はいまのまま。
    """
    if remote is None:
        return local.root
    sync_tree(remote, EXPERIMENTS_PREFIX, cache, select=is_binding_record)
    local_records: dict[str, bytes] = {}
    for key in local_binding_keys(local):
        data = local.read(key)
        if data is not None:
            local_records[key] = data
    remote_records: dict[str, bytes] = {}
    differ: list[str] = []
    for path in sorted((cache / EXPERIMENTS_PREFIX).rglob("ledger_execution.json")):
        key = path.relative_to(cache).as_posix()
        if not is_binding_record(key):
            continue
        data = path.read_bytes()
        if os.path.lexists(local.root / _version_of(key)):
            if key in local_records and local_records[key] != data:
                differ.append(key)
            continue
        remote_records[key] = data
    if differ:
        raise BindingConflict(differ, "束縛の記録の中身が手元と S3 で違う")
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    for key, data in sorted(remote_records.items()):
        _write(_place(dest, key), data)
    for key, data in sorted(local_records.items()):
        _write(_place(dest, key), data)
    return dest


def _remote_sha256(remote: ObjectStore, key: str) -> str | None:
    """S3 の物の中身の SHA-256（付記、無ければ中身を読んで数える。無ければ `None`）。"""
    info = remote.info(key)
    if info is None:
        return None
    if info.sha256 is not None:
        return info.sha256
    data = remote.read(key)
    return None if data is None else sha256_hex(data)


def mirror_bindings(local: LocalStore, remote: ObjectStore, manifest: Path) -> tuple[int, int]:
    """Mac のカードの束縛の記録の写しを S3 に置き続ける（仮置き 43）。書いた数と消した数を返す。

    `manifest` は前に写した物（名前 → SHA-256）の控え（実行器の状態の置き場。リポジトリの外の
    `runs/runner/state/cloud/` の中）。中身が変わった物・S3 に無い物を書き、手元から無くなった物
    （退避で `search/` が `search.<n>/` へ移ったときなど）は、前に自分が写した物だけを S3 から消す。

    書く側も「自分が写した物だけ」（人間の決定 2026-12-07。D37 §5.3.6 の B）: S3 に同じ名前の物が
    あって控えに無いときは、中身（付記の SHA-256、無ければ中身を読んで数える）を手元と比べる。同じ
    なら書かずに控えに入れる。違えば、どの物も書かず・消さず・控えも変えずに `BindingConflict`。
    """
    try:
        known = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    if not isinstance(known, dict):
        known = {}
    current: dict[str, bytes] = {}
    for key in local_binding_keys(local):
        data = local.read(key)
        if data is not None:
            current[key] = data
    remote_keys = {
        info.key for info in remote.list(EXPERIMENTS_PREFIX) if is_binding_record(info.key)
    }
    adopted: set[str] = set()
    foreign: list[str] = []
    for key, data in sorted(current.items()):
        if key not in remote_keys or key in known:
            continue
        if _remote_sha256(remote, key) == sha256_hex(data):
            adopted.add(key)  # 同じ中身: 書かずに自分の写しとして控える
        else:
            foreign.append(key)
    if foreign:
        raise BindingConflict(foreign, "S3 に、自分が写していない別の中身の束縛の記録がある")
    written = removed = 0
    mirrored: dict[str, str] = {}
    for key, data in sorted(current.items()):
        digest = sha256_hex(data)
        if key not in adopted and (key not in remote_keys or known.get(key) != digest):
            remote.write(key, data)
            written += 1
        mirrored[key] = digest
    for key in sorted(set(known) - set(current)):
        if not is_binding_record(str(key)):
            continue
        if not (local.root / _version_of(str(key))).is_dir():
            # 版のディレクトリごと手元から無くなった（移す道具で S3 に移した後に人間が消した
            # など）: S3 の物は正本になりうるので消さない。控えからだけ外す。
            continue
        remote.delete(str(key))
        removed += 1
    manifest.parent.mkdir(parents=True, exist_ok=True)
    _write(manifest, (json.dumps(mirrored, indent=1, sort_keys=True) + "\n").encode("utf-8"))
    return written, removed
