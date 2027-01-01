"""作業用の写し（D37 §5.3.1・§5.3.4、仮置き 43・51・53）。

評価のコマンド（`src/`）・研究の画面・読み戻しは手元のパスの木を読み書きする。S3 が正本の版の
ディレクトリは、そこから**使い捨ての作業用の写し**を取ってきて渡す。作業用の写しは正本ではなく、
いつ消してもよい。手元のディレクトリの実装（Mac のカード）は写しを作らず、正本のパスをそのまま
渡す（いまと同じ動き。仮置き 54）。

- `fetch_version_dir`: 版のディレクトリ 1 つを新しく取ってきて、記録（`reflect.Baseline`）を返す
  （固定・最終検証・計算機の係の手順 4。書いた物は `reflect` の規則で正本に戻す）。
- `sync_tree`: 保存先の接頭辞の下を、ETag が変わった物だけ取ってきて写しを新しくする（研究の画面・
  読み戻し・束縛の記録）。取ってきた時刻を写しのルートディレクトリの `.workcopy.json` に残す（画面に
  出す。仮置き 53）。届かなければ写しを変えずに `StoreUnavailable`（呼び手は最後の写しで
  続けられる）。
- `binding_tree`: 段 4 の台帳の検査（L11）に渡す、全部の版の束縛の記録だけの木（手元のカードは
  手元から、AWS のカードは S3 から）。同じ名前の物の中身が手元と S3 で違えば、木を作らずに
  `BindingConflict`（D37 §5.3.6 の 8）。
- `mirror_mac_results`: Mac の結果の写しの 1 つの仕組み（D40 §4.2.1、H15 (b)。実装 PR 4）。1 歩の
  中で次の 2 つの層をこの順に行う（D40 の仮置き 16）。
  - **層 1**（`mirror_bindings`。いつも）: Mac のカードの束縛の記録の写しを S3 の
    `runs/experiments/` に置き続ける（計算機の上の探索の開始の前の照合のため。D37 の仮置き 43）。
    写す物・書く・消す・記録（`mirrored_bindings.json`。D40 の仮置き 15）・止まりは、この PR の前の
    `mirror_bindings` と同じ。書く・消すのは自分が写した物だけ。S3 に自分が写していない別の中身の
    物があれば、何も書かずに `BindingConflict`（D37 §5.3.6 の B。仕組みはそれを報告に入れて層 2 へ
    進む）。写しの項目・写しの対象の印・層 2 の状態に依らない。
  - **層 2**（`mirror_results`。写しの項目が真で、写しの対象の印のあるカードだけ）: 版の
    ディレクトリのほかの物（束縛の記録・`console.log`・`final/<実行>/attempts/` を除く。D40
    §4.1）を写す。記録は
    カードごとに `mirrored_results/<カード>.json`。食い違いはそのカードの写しだけを止める（D40 の
    H9 (a)。`CardMirror.conflict`）。
- `compare_results`: 正本の切り替えの前の、手元と S3 の名前と SHA-256 の突き合わせ（D40 §4.2。
  束縛の記録も含む）。

どれも Voyager Research Engine の状態に依存せず、macOS の前提を入れない（計算機の係からも呼べる。
D37 §11 の 1）。中身は写すだけで、開いて解釈しない（成績を読まない）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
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
    "BINDING_MANIFEST",
    "BINDING_RECORD",
    "RESULT_MANIFEST_DIR",
    "BindingConflict",
    "CardMirror",
    "EXPERIMENTS_PREFIX",
    "MirrorCard",
    "MirrorReport",
    "ResultMismatch",
    "WORKCOPY_MANIFEST",
    "SyncResult",
    "binding_tree",
    "compare_results",
    "deletable_dirs",
    "fetch_version_dir",
    "fetched_at",
    "forget_results",
    "is_binding_record",
    "is_result_object",
    "local_binding_keys",
    "mirror_bindings",
    "mirror_mac_results",
    "mirror_results",
    "own_copies",
    "result_conflict",
    "result_manifest",
    "sync_tree",
]

#: 版のディレクトリのルートディレクトリの接頭辞（手元でも S3 でも同じ。D37 §4.3）。
EXPERIMENTS_PREFIX: Final = "runs/experiments"
#: 作業用の写しのルートディレクトリに置く記録（取ってきた時刻と、物ごとの ETag）。
WORKCOPY_MANIFEST: Final = ".workcopy.json"
#: 束縛の記録（版のディレクトリの `search/` と、退避した世代の `search.<n>/`。D01 §10.3・
#: D09 §11.3）。版と世代の番号の形は評価のコマンドの読み方（`fs_store` の L11）と同じ。実験の名前は
#: 字種で絞らない（L11 は名前を問わずにすべての実験を読むため）。
BINDING_RECORD: Final = re.compile(
    r"runs/experiments/[^/]+/v[1-9][0-9]*/search(\.[1-9][0-9]*)?/ledger_execution\.json"
)
#: 層 1 の記録（Voyager Research Engine の状態の保存先 `runs/runner/state/cloud/` の中。
#: D40 の仮置き 15 で、この PR の前と同じ名前・同じ形のまま使い続ける）。
BINDING_MANIFEST: Final = "mirrored_bindings.json"
#: 層 2 の記録のディレクトリ（カードごとに `<カード>.json`。D40 §4.2.1「層 2 の控えは別に持つ」）。
RESULT_MANIFEST_DIR: Final = "mirrored_results"
#: 版のディレクトリの下の物（`runs/experiments/<実験>/v<版>/<名前>`）。
_VERSION_OBJECT: Final = re.compile(r"runs/experiments/[^/]+/v[1-9][0-9]*/.+")
#: 最終検証の前の試みの退避（Mac に残す。写さない。D37 第0.1節 31 の A、D40 §4.1）。
_FINAL_ATTEMPTS: Final = re.compile(r"runs/experiments/[^/]+/v[1-9][0-9]*/final/[^/]+/attempts/.+")
#: 実行中の段の作業用のフォルダ（終わったら消える。写さない。D45 §22）。
_STAGE_WORK: Final = re.compile(r"runs/experiments/[^/]+/v[1-9][0-9]*/stages/\.work-[^/]*/.+")


class BindingConflict(Exception):
    """束縛の記録の同じ名前の物の中身が、手元と S3 で違う（`keys` は物の名前。中身は含まない）。

    - `mirror_bindings`: S3 に、自分が写していない（記録に無い）別の中身の物がある（何も書いて
      いない。Voyager Research Engine は全体を `BINDING_MIRROR_CONFLICT` で止める）。
    - `binding_tree`: 手元に版のディレクトリがある版で、同じ名前の物の中身が手元と S3 で違う（木を
      作っていない。Voyager Research Engine は台帳の検査に通らないものとしてカードを
      `LEDGER_CHECK_FAILED` で止める）。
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
    """版のディレクトリを `dest` に新しく取ってくる（`dest` は空か無いこと）。記録を返す。

    記録は一覧の ETag と、取ってきた中身の SHA-256（`console.log` は取ってこない）。取ってくる
    途中で物が書き換えられたら（一覧の後に書かれた）、次の反映の前の検査で食い違いとして見つかる。
    一覧にあった物が読む前に消えていたら、記録から落とすと反映の前の検査で消えたことを見つけられ
    ないので、取ってくるのをやめ、写しを消して `StoreUnavailable`（呼び手は次の 1 歩で取り直す）。
    """
    if dest.exists() and any(dest.iterdir()):
        raise ValueError(f"作業用の写しの保存先が空でない: {dest}")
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

    `dest` の下の物の名前は保存先と同じ（`dest/<物の名前>`）。前に写して、いま保存先に無い物は
    写しから消す（写しが自分で置いた物のうち、`prefix` の下で `select` に合う物だけ。記録に無い
    ファイルと、ほかの接頭辞で写した物には触れない。同じ `dest` に版のディレクトリ 1 つと全体を
    交互に写しても、互いの物を消さない）。一覧か読みが失敗したら、写しと記録を変えずに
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
    # ここから先は手元だけ（保存先に届かなくても写しが半端にならない順）。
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
    """全部の版の束縛の記録だけの木を `dest` に作り直して、そのルートディレクトリを返す（段 4 の
    L11 の `--out`）。

    研究の保存先が無ければ（すべて Mac のカード）手元のルートディレクトリをそのまま返す（いまと
    同じ。写さない）。ある場合は、S3 の束縛の記録を `cache` に写し（ETag が変わった物だけ）、
    `dest` を空から作り、S3 の分 → 手元の分の順に置く。手元に版のディレクトリがある版は、S3 の分を
    使わず手元の分だけを置く（Mac のカードの正本は手元。仮置き 54。S3 に置いた写しが退避の前の
    古い世代のままでも、「最も新しい世代」の選び方（L11）を手元と同じにするため）。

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

    `manifest` は前に写した物（名前 → SHA-256）の記録（Voyager Research Engine の状態の保存先。
    リポジトリの外の `runs/runner/state/cloud/` の中）。中身が変わった物・S3 に無い物を書き、
    手元から無くなった物（退避で `search/` が `search.<n>/` へ移ったときなど）は、前に自分が
    写した物だけを S3 から消す。

    書く側も「自分が写した物だけ」（人間の決定 2026-12-07。D37 §5.3.6 の B）: S3 に同じ名前の物が
    あって記録に無いときは、中身（付記の SHA-256、無ければ中身を読んで数える）を手元と比べる。同じ
    なら書かずに記録に入れる。違えば、どの物も書かず・消さず・記録も変えずに `BindingConflict`。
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
            adopted.add(key)  # 同じ中身: 書かずに自分の写しとして記録する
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
            # 版のディレクトリごと手元から無くなった（移すツールで S3 に移した後に人間が消した
            # など）: S3 の物は正本になりうるので消さない。記録からだけ外す。
            continue
        remote.delete(str(key))
        removed += 1
    manifest.parent.mkdir(parents=True, exist_ok=True)
    _write(manifest, (json.dumps(mirrored, indent=1, sort_keys=True) + "\n").encode("utf-8"))
    return written, removed


# --- Mac の結果の写し（D40 §4、H8 (a)・H9 (a)・H15 (b)。実装 PR 4） ------------------------------


def is_result_object(key: str) -> bool:
    """層 2 が写す物か（版のディレクトリの下の物のうち、束縛の記録（層 1）・`console.log`・最終
    検証の前の試みの退避 `final/<実行>/attempts/`・実行中の段の作業用のフォルダ `stages/.work-*/`
    を除く。D40 §4.1・§4.2.1、D45 §22）。"""
    return (
        _VERSION_OBJECT.fullmatch(key) is not None
        and not is_binding_record(key)
        and Path(key).name not in NEVER_REFLECTED
        and _FINAL_ATTEMPTS.fullmatch(key) is None
        and _STAGE_WORK.fullmatch(key) is None
    )


def _mirrored(key: str) -> bool:
    """1 つの写しの仕組みが写す物（層 1 か層 2）。正本の切り替えの突き合わせで使う。"""
    return is_binding_record(key) or is_result_object(key)


@dataclass(frozen=True, slots=True)
class MirrorCard:
    """層 2 で写すカード 1 枚（`prefixes` はそのカードの全版の版のディレクトリの名前）。"""

    card_id: str
    prefixes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CardMirror:
    """層 2 のカード 1 枚の結果。`conflict` が空でなければ、そのカードの写しを止めた（MX）。"""

    card_id: str
    written: int
    removed: int
    conflict: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MirrorReport:
    """1 歩の写しの結果。`cards` が `None` なら層 2 はこの 1 歩で動いていない（項目が偽など）。"""

    binding_written: int
    binding_removed: int
    binding_conflict: BindingConflict | None
    cards: tuple[CardMirror, ...] | None
    #: 層 2 の途中で研究の保存先に届かなくなった（`cards` は届かなくなる前に終えたカードだけ）。
    unreachable: StoreUnavailable | None = None


@dataclass(frozen=True, slots=True)
class ResultMismatch:
    """正本の切り替えの前の突き合わせ（手元にあり S3 に無い・中身が違う・S3 にだけある）。"""

    missing: tuple[str, ...] = ()
    differ: tuple[str, ...] = ()
    extra: tuple[str, ...] = ()
    #: `differ`・`extra` の物の S3 の中身の SHA-256（読めなければ `None`）。
    remote: dict[str, str | None] = field(default_factory=dict)

    @property
    def matched(self) -> bool:
        return not (self.missing or self.differ or self.extra)


def result_manifest(state_dir: Path, card_id: str) -> Path:
    """層 2 のカードの記録のパス（`<状態の保存先>/mirrored_results/<カード>.json`）。"""
    return state_dir / RESULT_MANIFEST_DIR / f"{card_id}.json"


def _load_result(manifest: Path) -> tuple[dict[str, str], dict[str, str], tuple[str, ...]]:
    """層 2 の記録（写した物・書く途中の物・食い違い）。無い・読めなければ空。"""
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}

    def table(name: str) -> dict[str, str]:
        value = data.get(name)
        if not isinstance(value, dict):
            return {}
        return {str(key): str(digest) for key, digest in value.items()}

    conflict = data.get("conflict")
    keys = tuple(str(key) for key in conflict) if isinstance(conflict, list) else ()
    return table("objects"), table("pending"), keys


def _save_result(
    manifest: Path,
    objects: dict[str, str],
    pending: dict[str, str],
    conflict: Iterable[str] = (),
) -> None:
    manifest.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "objects": dict(sorted(objects.items())),
        "pending": dict(sorted(pending.items())),
        "conflict": sorted(conflict),
    }
    _write(manifest, (json.dumps(body, indent=1) + "\n").encode("utf-8"))


def result_conflict(state_dir: Path, card_id: str) -> tuple[str, ...]:
    """そのカードの層 2 の食い違いの物の名前（空なら MX でない）。"""
    return _load_result(result_manifest(state_dir, card_id))[2]


def _local_objects(
    local: LocalStore, prefixes: Iterable[str], select: Callable[[str], bool]
) -> dict[str, bytes]:
    found: dict[str, bytes] = {}
    for prefix in prefixes:
        for info in local.list(prefix):
            if not select(info.key):
                continue
            data = local.read(info.key)
            if data is not None:
                found[info.key] = data
    return found


def _remote_keys(
    remote: ObjectStore, prefixes: Iterable[str], select: Callable[[str], bool]
) -> set[str]:
    return {info.key for prefix in prefixes for info in remote.list(prefix) if select(info.key)}


def _binding_differs(local: LocalStore, remote: ObjectStore, key: str) -> bool:
    """束縛の記録 1 つが手元と S3 で違うか（片方にだけある、または中身が違う）。"""
    data = local.read(key)
    found = _remote_sha256(remote, key)
    return (None if data is None else sha256_hex(data)) != found


def mirror_results(
    local: LocalStore, remote: ObjectStore, card: MirrorCard, manifest: Path
) -> CardMirror:
    """層 2: カード 1 枚の版のディレクトリのほかの物を S3 に写す（D40 §4.2・§4.2.1・§4.6）。

    - 書く・消すのは自分が写した物だけ（層 1 と同じ決まり）。記録に無い同じ名前の物が S3 にあれば
      中身（SHA-256）を比べ、同じなら書かずに記録に入れる。違う物・S3 にだけある記録に無い物が 1 つ
      でもあれば、何も書かず・消さず、記録に食い違いを書いて `conflict` を返す（MX。H9 (a)）。
      食い違いが無くなれば、次の呼び出しで食い違いを外して写す（MX → M1）。
    - **書く途中の記録**（D40 §8.2 の PR 4 の「実装の注意」(1)）: S3 に書く前に、書く物の名前と
      SHA-256 を記録の `pending` に書き残す。書いた後・記録を書き終える前に止まり、その間に手元が
      変わっても、次の呼び出しは `pending` の物を自分の写しと読み、食い違いと見ない（書き直す）。
    - 手元から消えた物は、前に自分が写した物（`objects` と `pending`）だけを S3 から消す。版の
      ディレクトリごと手元から無くなった版の物は消さない（層 1 の D37 §5.3.6 の 9 と同じ）。
    - 届かなければ `StoreUnavailable`（記録は書く途中の印のまま。次の 1 歩でやり直す）。
    """
    objects, pending, conflict = _load_result(manifest)
    # 切り替えの前の突き合わせで束縛の記録が S3 と合わずに止めた（人間の決定 D1 a）: 束縛の記録は
    # 層 1 が写し続けるので、手元と S3 が合うまで層 2 は止めたまま（何も書かない）。
    held = [
        key for key in conflict if is_binding_record(key) and _binding_differs(local, remote, key)
    ]
    if held:
        return CardMirror(card.card_id, 0, 0, tuple(sorted(held)))
    current = _local_objects(local, card.prefixes, is_result_object)
    listed = _remote_keys(remote, card.prefixes, is_result_object)
    ours = set(objects) | set(pending)
    adopted: set[str] = set()
    foreign: list[str] = []
    for key in sorted(listed - ours):
        data = current.get(key)
        if data is not None and _remote_sha256(remote, key) == sha256_hex(data):
            adopted.add(key)  # 同じ中身: 書かずに自分の写しとして記録する
        else:
            foreign.append(key)
    if foreign:
        _save_result(manifest, objects, pending, foreign)
        return CardMirror(card.card_id, 0, 0, tuple(sorted(foreign)))
    digests = {key: sha256_hex(data) for key, data in current.items()}
    # 書く途中の印（`pending`）のある物は、記録の中身と同じでも書き直す（書いた後に止まり、手元が
    # 前の中身に戻っても、S3 を手元にそろえる）。
    writes = sorted(
        key
        for key in current
        if key not in adopted
        and (key not in listed or key in pending or objects.get(key) != digests[key])
    )
    if writes:
        _save_result(manifest, objects, {**pending, **{key: digests[key] for key in writes}})
    for key in writes:
        remote.write(key, current[key])
    removed = 0
    for key in sorted(ours - set(current)):
        if not (local.root / _version_of(key)).is_dir():
            continue  # 版のディレクトリごと手元から無くなった: S3 の物は消さない（記録から外す）
        if key in listed:
            remote.delete(key)
            removed += 1
    _save_result(manifest, digests, {})
    return CardMirror(card.card_id, len(writes), removed)


def compare_results(
    local: LocalStore, remote: ObjectStore, prefixes: Iterable[str]
) -> ResultMismatch:
    """手元と S3 の、写す物すべて（束縛の記録を含む）の名前と SHA-256 の突き合わせ（D40 §4.2）。"""
    names = tuple(prefixes)
    current = _local_objects(local, names, _mirrored)
    listed = _remote_keys(remote, names, _mirrored)
    digests: dict[str, str | None] = {}
    differ: list[str] = []
    for key in sorted(set(current) & listed):
        found = _remote_sha256(remote, key)
        if found != sha256_hex(current[key]):
            differ.append(key)
            digests[key] = found
    extra = sorted(listed - set(current))
    for key in extra:
        digests[key] = _remote_sha256(remote, key)
    return ResultMismatch(
        missing=tuple(sorted(set(current) - listed)),
        differ=tuple(differ),
        extra=tuple(extra),
        remote=digests,
    )


def deletable_dirs(local: LocalStore, prefixes: Iterable[str]) -> list[dict[str, Any]]:
    """正本を S3 に切り替えたときの「消してよいものの一覧」の版のディレクトリごとの行（D40 §4.4・
    仮置き 10。人間の決定 2026-12-13 の Q1 (a)）。

    手元にある版のディレクトリごとに、写して S3 と一致を確かめた物（名前・大きさ・SHA-256）と、
    写さない決まりの物（`console.log`・`final/<実行>/attempts/` など。S3 に無いので、版の
    ディレクトリごと消すと失われる）を分けて並べる。最終検証の前の試みの退避
    `final/<実行>/attempts/` のある版は `final_attempts` に数を入れる（呼び手が「消さない」の区分に
    分ける。人間の決定 D3 a）。中身は SHA-256 を数えるだけで開かない（成績を読まない）。手元に
    無い版は並べない。
    """
    rows: list[dict[str, Any]] = []
    for prefix in prefixes:
        matched: list[dict[str, Any]] = []
        kept: list[dict[str, Any]] = []
        for info in local.list(prefix):
            data = local.read(info.key)
            if data is None:
                continue
            item = {"path": info.key, "size": len(data), "sha256": sha256_hex(data)}
            (matched if _mirrored(info.key) else kept).append(item)
        if not matched and not kept:
            continue
        rows.append(
            {
                "name": prefix,
                "files": len(matched),
                "bytes": sum(int(item["size"]) for item in matched),
                "final_attempts": sum(
                    1 for item in kept if _FINAL_ATTEMPTS.fullmatch(str(item["path"]))
                ),
                "matched_on_s3": matched,
                "not_on_s3": kept,
            }
        )
    return rows


def own_copies(manifest: Path) -> dict[str, set[str]]:
    """層 2 の記録にある、自分が S3 に書いた（書く途中だった物を含む）物の名前 → SHA-256 の組。"""
    objects, pending, _ = _load_result(manifest)
    found: dict[str, set[str]] = {}
    for table in (objects, pending):
        for key, digest in table.items():
            found.setdefault(key, set()).add(digest)
    return found


def forget_results(manifest: Path, keys: Iterable[str], conflict: Iterable[str] = ()) -> None:
    """層 2 の記録から `keys` を外す（自分の写しと読まない）。`conflict` があれば MX にする。

    切り替えの前の突き合わせで、自分が写したはずの物が S3 で無い・違うと分かったときに使う。無い物は
    次の呼び出しが書き直し、違う物は次の呼び出しが「自分が写していない別の中身の物」と見て MX の
    ままにする（人間が直すまで）。
    """
    objects, pending, _ = _load_result(manifest)
    drop = set(keys)
    _save_result(
        manifest,
        {key: digest for key, digest in objects.items() if key not in drop},
        {key: digest for key, digest in pending.items() if key not in drop},
        conflict,
    )


def mirror_mac_results(
    local: LocalStore,
    remote: ObjectStore,
    state_dir: Path,
    cards: Callable[[], Sequence[MirrorCard] | None],
) -> MirrorReport:
    """Mac の結果の写しの 1 つの仕組み（D40 §4.2.1、H15 (b)）。層 1 → 層 2 の順（仮置き 16）。

    層 1 は `cards` を呼ぶ前に終わる（写しの項目・印・層 2 の状態に依らない）。層 1 の食い違いは
    報告に入れて層 2 へ進む（全体の停止の間も層 2 は続ける）。`cards` は層 2 の入口で 1 回だけ
    呼び、`None` なら層 2 はこの 1 歩で何もしない。層 1 で届かなければ `StoreUnavailable`（次の
    1 歩でやり直す）。層 2 の途中で届かなくなったときは、層 1 の結果と終えたカードの結果を持った
    報告を返し、届かなかったことを `unreachable` に入れる（呼び手が層 1 の結果を先に当てる）。
    """
    binding_conflict: BindingConflict | None = None
    try:
        written, removed = mirror_bindings(local, remote, state_dir / BINDING_MANIFEST)
    except BindingConflict as exc:
        written = removed = 0
        binding_conflict = exc
    targets = cards()
    if targets is None:
        return MirrorReport(written, removed, binding_conflict, None)
    done: list[CardMirror] = []
    try:
        for card in targets:
            done.append(
                mirror_results(local, remote, card, result_manifest(state_dir, card.card_id))
            )
    except StoreUnavailable as exc:
        # 層 2 の途中で届かなくなっても、層 1 の結果は報告に残す（層 1 は層 2 に左右されない）。
        return MirrorReport(written, removed, binding_conflict, tuple(done), exc)
    return MirrorReport(written, removed, binding_conflict, tuple(done))
