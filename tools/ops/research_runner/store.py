"""保存先の口（D37 §5.3.1、決定 21・24、仮置き 51）。

版のディレクトリ（`runs/experiments/<実験>/v<版>/`）などを、物の名前（`/` で区切った相対の名前）で
読み書きする口と、その実装 2 つ:

- **手元のディレクトリの実装**（`LocalStore`）: Mac のカード（仮置き 54）。いまの `runs/` をそのまま
  正本として読み書きする（名前の付け替え・排他の作成は手元のファイルの仕組みのまま）。
- **S3 の実装**（`S3Store`）: AWS のカード。研究の保存先（S3。版の保持なし）を boto3 で呼ぶ
  （決定 20）。

口の操作は、読む・中身の識別（ETag と SHA-256）・一覧・無ければ作る（排他）・書く・消す・移す
（写してから元を消す）だけ。反映の規則（記録と計画。`VERSION_DIR_CONFLICT`）は `reflect`、
作業用の写しは `workcopy` に置く。

この口は Voyager Research Engine の状態（カードの状態・全体の状態）に依存せず、macOS の前提
（`caffeinate`・`open` など）も入れない。計算機の係（Linux。Voyager Research Engine なし。
D37 §5.2）からも同じ形で呼べる（D37 §11 の 1）。

**キーの形**: 手元の実装はリポジトリのルートディレクトリ（`--out` の基点）、S3 の実装は研究の
保存先のルートディレクトリからの相対の名前。どちらでも版のディレクトリは
`runs/experiments/<実験>/v<版>/` で同じ名前になる（D37 §4.3）。

**無い物と 403**: 研究の保存先の一覧の権限には名前の頭の条件が付いている
（`odyssey_foundation.yaml` の `RunnerPolicy`）。そのため無い物を読む・頭を読む・写すと、404 で
なく 403 が返りうる。S3 の実装は、403 のときに一覧でその名前を確かめ、一覧に無ければ「無い」、
あれば（または一覧も届かなければ）「届かない」（`StoreUnavailable`）と読む。「無い」の判定は
いつも一覧か 404 による（D37 §5.3.6）。

**中身の識別**: 物ごとに ETag（中身が変われば変わる値）と SHA-256 を持つ。手元の実装の ETag は
大きさと変更の時刻（一覧で中身を読まないため）。S3 の実装は、この口が書いた物に SHA-256 を物の
付記（メタデータ `sha256`）として持たせる（D37 §5.3.3）。一覧の操作は付記を返さないので、
要るときは `info` で 1 つずつ読む。
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Protocol

from tools.ops.hypothesis_cards.repo import ToolFailure

__all__ = [
    "RESEARCH_STORE_REGION",
    "S3_OPERATIONS",
    "SHA256_METADATA",
    "LocalStore",
    "ObjectInfo",
    "ObjectStore",
    "S3Store",
    "StoreUnavailable",
    "VersionDir",
    "VersionStores",
    "check_key",
    "research_store_client",
    "sha256_hex",
    "version_prefix",
]

#: 研究の保存先の地域（D37 の決定 1: AWS の東京リージョン）。
RESEARCH_STORE_REGION: Final = "ap-northeast-1"
#: S3 の物の付記に置く中身の SHA-256 の名前（D37 §5.3.3「書く物には SHA-256 を物の付記として」）。
SHA256_METADATA: Final = "sha256"
#: S3 の実装が呼ぶ操作の一覧（D37 仮置き 61 の「決まったバケットの物の読み書き・一覧・消す」。
#: テストでこの一覧の外を呼ばないことを固定する）。計算機を起こす・消す操作は AWS の口（実装 PR
#: 6）。
S3_OPERATIONS: Final = frozenset(
    {"get_object", "head_object", "put_object", "list_objects_v2", "delete_object", "copy_object"}
)

#: 物が無いことを表す S3 の応答。
_MISSING_CODES: Final = frozenset({"NoSuchKey", "404", "NotFound"})
#: 読む権限の拒否を表す S3 の応答（403）。一覧の権限に名前の頭の条件が付いていると、無い物を
#: 読んだときも 404 でなく 403 が返る。403 は一覧で在るかを確かめ、一覧に無ければ「無い」、あれば
#: 「届かない」と読む（D37 §5.3.6）。
_DENIED_CODES: Final = frozenset({"AccessDenied", "403", "Forbidden"})
#: 「無ければ作る」が、既にあって断られたことを表す S3 の応答（412。同時の条件つきの書き込みの
#: 衝突 409 も、何も書かれていないので同じ扱い）。
_EXISTS_CODES: Final = frozenset({"PreconditionFailed", "ConditionalRequestConflict"})
_EXISTS_STATUSES: Final = frozenset({409, 412})


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class StoreUnavailable(ToolFailure):
    """保存先に届かない・読めない・書けない（物が無いのとは分ける）。

    Voyager Research Engine はツールの失敗（`ToolFailure`）として扱う。AWS のカードで「6 時間まで
    変化なしで待つ」（D37 §5.3.5、仮置き 19）は外の仕事の扱いと一緒に実装 PR 6 で足す。
    """


def check_key(key: str) -> str:
    """物の名前の形を確かめる（空・絶対・`..`・空の区切りを断る）。"""
    if not key or key.startswith("/") or key.endswith("/"):
        raise ValueError(f"物の名前の形が違う: {key!r}")
    parts = key.split("/")
    if any(part in {"", ".", ".."} for part in parts) or "\\" in key:
        raise ValueError(f"物の名前の形が違う: {key!r}")
    return key


def _check_prefix(prefix: str) -> str:
    """一覧の接頭辞（空はすべて）。ディレクトリとして扱う（末尾の `/` は有っても無くてもよい）。"""
    stripped = prefix.rstrip("/")
    if stripped:
        check_key(stripped)
    return stripped


def version_prefix(experiment: str, version: int) -> str:
    """版のディレクトリの名前（D01 §10.3。S3 でも同じ。D37 §4.3）。"""
    return check_key(f"runs/experiments/{experiment}/v{version}")


@dataclass(frozen=True, slots=True)
class ObjectInfo:
    """物 1 つの名前・大きさ・中身の識別（成績は読まない）。

    `sha256` は分かるときだけ（`info` と `write` の結果。一覧は持たない）。
    """

    key: str
    size: int
    etag: str
    sha256: str | None = None


class ObjectStore(Protocol):
    """保存先の口（D37 §5.3.1。実物は `LocalStore` と `S3Store`）。"""

    def read(self, key: str) -> bytes | None:
        """物の中身。無ければ `None`。届かない・読めなければ `StoreUnavailable`。"""
        ...

    def info(self, key: str) -> ObjectInfo | None:
        """物の大きさと中身の識別（SHA-256 を含む）。無ければ `None`。"""
        ...

    def list(self, prefix: str = "") -> tuple[ObjectInfo, ...]:
        """`prefix` の下のすべての物（名前の順。`sha256` は無いことがある）。"""
        ...

    def create(self, key: str, data: bytes) -> bool:
        """無ければ作る（排他）。作れたら `True`、既にあれば何もせずに `False`。"""
        ...

    def write(self, key: str, data: bytes) -> ObjectInfo:
        """書く（あれば置き換える）。書いた物の識別を返す。"""
        ...

    def delete(self, key: str) -> None:
        """消す（無くてもよい）。"""
        ...

    def move(self, source: str, target: str) -> bool:
        """`source` を `target` に移す（写してから元を消す。手元の実装は名前の付け替え）。
        `source` が無ければ何もせずに `False`。"""
        ...

    def local_root(self) -> Path | None:
        """手元のディレクトリの実装なら、そのルートディレクトリ（作業用の写しを作らずにそのまま
        渡せる）。"""
        ...


# --- 手元のディレクトリの実装 -------------------------------------------------------------


def _local_etag(entry: os.stat_result) -> str:
    """手元のファイルの中身の識別（大きさと変更の時刻。中身が変われば変わる）。

    一覧のたびにすべての中身を読まないため、SHA-256 ではなくこの値を ETag にする（SHA-256 は
    `info` で 1 つずつ読む。S3 の実装と同じ使い方）。
    """
    return f"{entry.st_size:x}-{entry.st_mtime_ns:x}"


@dataclass(frozen=True, slots=True)
class LocalStore:
    """手元のディレクトリ（Mac のカード。いまと同じ動き。D37 仮置き 54）。

    リンクは辿らない（一覧はリンクを飛ばす。読む・書く物そのものがリンクなら `StoreUnavailable`）。
    """

    root: Path

    def _path(self, key: str) -> Path:
        return self.root / check_key(key)

    def read(self, key: str) -> bytes | None:
        path = self._path(key)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise StoreUnavailable(f"{key}: {type(exc).__name__}") from exc
        if stat.S_ISLNK(info.st_mode):
            raise StoreUnavailable(f"{key}: リンク")
        if not stat.S_ISREG(info.st_mode):
            return None
        try:
            return path.read_bytes()
        except OSError as exc:
            raise StoreUnavailable(f"{key}: {type(exc).__name__}") from exc

    def _stat(self, key: str) -> os.stat_result | None:
        """普通のファイルの `lstat`（無い・普通のファイルでない: `None`。リンク: 読めない）。"""
        try:
            found = os.lstat(self._path(key))
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise StoreUnavailable(f"{key}: {type(exc).__name__}") from exc
        if stat.S_ISLNK(found.st_mode):
            raise StoreUnavailable(f"{key}: リンク")
        return found if stat.S_ISREG(found.st_mode) else None

    def info(self, key: str) -> ObjectInfo | None:
        found = self._stat(key)
        if found is None:
            return None
        data = self.read(key)
        if data is None:
            return None
        return ObjectInfo(key=key, size=len(data), etag=_local_etag(found), sha256=sha256_hex(data))

    def list(self, prefix: str = "") -> tuple[ObjectInfo, ...]:
        base_key = _check_prefix(prefix)
        base = self.root / base_key if base_key else self.root
        found: list[ObjectInfo] = []
        try:
            if not stat.S_ISDIR(os.lstat(base).st_mode):
                return ()
        except FileNotFoundError:
            return ()
        except OSError as exc:
            raise StoreUnavailable(f"{base_key}: {type(exc).__name__}") from exc
        for current, dirs, files in os.walk(base, followlinks=False):
            dirs[:] = sorted(name for name in dirs if not os.path.islink(Path(current) / name))
            for name in sorted(files):
                path = Path(current) / name
                try:
                    entry = os.lstat(path)
                except OSError:
                    continue
                if not stat.S_ISREG(entry.st_mode):
                    continue  # リンク・ファイルでないものは飛ばす
                key = path.relative_to(self.root).as_posix()
                found.append(ObjectInfo(key=key, size=entry.st_size, etag=_local_etag(entry)))
        return tuple(sorted(found, key=lambda item: item.key))

    def create(self, key: str, data: bytes) -> bool:
        path = self._path(key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            return False
        except OSError as exc:
            raise StoreUnavailable(f"{key}: {type(exc).__name__}") from exc
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            raise StoreUnavailable(f"{key}: {type(exc).__name__}") from exc
        return True

    def write(self, key: str, data: bytes) -> ObjectInfo:
        path = self._path(key)
        if os.path.islink(path):
            raise StoreUnavailable(f"{key}: リンク")
        tmp = path.parent / f".{path.name}.tmp"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(data)
            os.replace(tmp, path)
            written = os.lstat(path)
        except OSError as exc:
            raise StoreUnavailable(f"{key}: {type(exc).__name__}") from exc
        return ObjectInfo(
            key=key, size=len(data), etag=_local_etag(written), sha256=sha256_hex(data)
        )

    def delete(self, key: str) -> None:
        try:
            self._path(key).unlink(missing_ok=True)
        except OSError as exc:
            raise StoreUnavailable(f"{key}: {type(exc).__name__}") from exc

    def move(self, source: str, target: str) -> bool:
        origin = self._path(source)
        if not os.path.lexists(origin):
            return False
        destination = self._path(target)
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            origin.replace(destination)
        except OSError as exc:
            raise StoreUnavailable(f"{source} → {target}: {type(exc).__name__}") from exc
        return True

    def local_root(self) -> Path | None:
        return self.root


# --- S3 の実装 ---------------------------------------------------------------------------


class S3Client(Protocol):
    """研究の保存先の物を読み書きする口（boto3 の S3 の client が構造的に満たす）。"""

    def get_object(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def head_object(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def put_object(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def list_objects_v2(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def delete_object(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def copy_object(self, **kwargs: Any) -> Mapping[str, Any]: ...


def research_store_client(*, profile: str | None, region: str = RESEARCH_STORE_REGION) -> S3Client:
    """研究の保存先を読み書きする S3 の client を作る（D37 §4.4 の「鍵」。AWS はまだ呼ばない）。

    `profile` を渡すとそのプロファイルの名乗りだけを使い（Mac の Voyager Research Engine 専用の
    利用者。決定 18）、`None` なら既定の名乗りの順（計算機の役割。鍵を置かない）。
    標準の再試行（3 回まで）と、接続 10 秒・読み 60 秒の時間の上限（試行台帳の保存先の client と
    同じ。実装 PR 4）。
    """
    import boto3
    from botocore.config import Config

    session = boto3.session.Session(profile_name=profile, region_name=region)
    client: S3Client = session.client(
        "s3",
        region_name=region,
        config=Config(
            retries={"mode": "standard", "max_attempts": 3},
            connect_timeout=10,
            read_timeout=60,
        ),
    )
    return client


def _error_code(error: BaseException) -> tuple[str, int | None]:
    response = getattr(error, "response", None) or {}
    code = str(response.get("Error", {}).get("Code", ""))
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code, status if isinstance(status, int) else None


def _missing(error: BaseException) -> bool:
    code, status = _error_code(error)
    return code in _MISSING_CODES or status == 404


def _denied(error: BaseException) -> bool:
    code, status = _error_code(error)
    return code in _DENIED_CODES or status == 403


def _unavailable(what: str, error: BaseException) -> StoreUnavailable:
    code, status = _error_code(error)
    detail = f"{code} {status}" if code or status else type(error).__name__
    return StoreUnavailable(f"{what}: {detail}")


@dataclass(frozen=True, slots=True)
class S3Store:
    """研究の保存先（S3）の実装（AWS のカード。D37 §4.3・§5.3）。

    `prefix` はバケットの中のルートディレクトリ（既定は空。テストや案 2 でルートディレクトリ
    をずらすため）。client は呼ぶときに 1 回だけ作る（`client_factory`）。
    """

    bucket: str
    client_factory: Callable[[], S3Client]
    prefix: str = ""
    _cache: dict[str, S3Client] = field(default_factory=dict, compare=False, repr=False)

    @property
    def client(self) -> S3Client:
        made = self._cache.get("client")
        if made is None:
            made = self.client_factory()
            self._cache["client"] = made
        return made

    def _key(self, key: str) -> str:
        return f"{self.prefix}{check_key(key)}"

    def _listed(self, key: str) -> bool:
        """その名前の物が一覧にあるか（読みが 403 だったときの検査。一覧も届かなければ
        `StoreUnavailable`）。名前の頭が同じほかの物より、その名前の物が先に並ぶ。"""
        from botocore.exceptions import BotoCoreError, ClientError

        full = self._key(key)
        try:
            response = self.client.list_objects_v2(Bucket=self.bucket, Prefix=full, MaxKeys=1)
        except (ClientError, BotoCoreError) as exc:
            raise _unavailable(key, exc) from exc
        return any(str(item.get("Key")) == full for item in response.get("Contents", []) or [])

    def _absent(self, key: str, error: BaseException) -> bool:
        """読みの失敗が「物が無い」か（404。403 は一覧に無いときだけ。D37 §5.3.6）。"""
        return _missing(error) or (_denied(error) and not self._listed(key))

    def _relative(self, key: str) -> str:
        return key[len(self.prefix) :] if self.prefix and key.startswith(self.prefix) else key

    def read(self, key: str) -> bytes | None:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self.client.get_object(Bucket=self.bucket, Key=self._key(key))
            return bytes(response["Body"].read())
        except ClientError as exc:
            if self._absent(key, exc):
                return None
            raise _unavailable(key, exc) from exc
        except BotoCoreError as exc:
            raise _unavailable(key, exc) from exc

    def info(self, key: str) -> ObjectInfo | None:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self.client.head_object(Bucket=self.bucket, Key=self._key(key))
        except ClientError as exc:
            if self._absent(key, exc):
                return None
            raise _unavailable(key, exc) from exc
        except BotoCoreError as exc:
            raise _unavailable(key, exc) from exc
        metadata = response.get("Metadata") or {}
        digest = metadata.get(SHA256_METADATA)
        return ObjectInfo(
            key=key,
            size=int(response.get("ContentLength", 0)),
            etag=str(response.get("ETag", "")),
            sha256=str(digest) if digest else None,
        )

    def list(self, prefix: str = "") -> tuple[ObjectInfo, ...]:
        from botocore.exceptions import BotoCoreError, ClientError

        base = _check_prefix(prefix)
        wanted = f"{self.prefix}{base}/" if base else self.prefix
        found: list[ObjectInfo] = []
        token: str | None = None
        while True:
            request: dict[str, Any] = {"Bucket": self.bucket, "Prefix": wanted}
            if token is not None:
                request["ContinuationToken"] = token
            try:
                response = self.client.list_objects_v2(**request)
            except (ClientError, BotoCoreError) as exc:
                raise _unavailable(base or "(ルートディレクトリ)", exc) from exc
            for item in response.get("Contents", []) or []:
                key = self._relative(str(item["Key"]))
                if key.endswith("/"):
                    continue  # ディレクトリの印（0 バイトの物）は物として数えない
                found.append(
                    ObjectInfo(key=key, size=int(item.get("Size", 0)), etag=str(item.get("ETag")))
                )
            if not response.get("IsTruncated"):
                break
            token = str(response.get("NextContinuationToken"))
        return tuple(sorted(found, key=lambda item: item.key))

    def _put(self, key: str, data: bytes, **condition: str) -> Mapping[str, Any]:
        return self.client.put_object(
            Bucket=self.bucket,
            Key=self._key(key),
            Body=data,
            Metadata={SHA256_METADATA: sha256_hex(data)},
            **condition,
        )

    def create(self, key: str, data: bytes) -> bool:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            self._put(key, data, IfNoneMatch="*")
        except ClientError as exc:
            code, status = _error_code(exc)
            if code in _EXISTS_CODES or status in _EXISTS_STATUSES:
                return False
            raise _unavailable(key, exc) from exc
        except BotoCoreError as exc:
            raise _unavailable(key, exc) from exc
        return True

    def write(self, key: str, data: bytes) -> ObjectInfo:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self._put(key, data)
        except (ClientError, BotoCoreError) as exc:
            raise _unavailable(key, exc) from exc
        return ObjectInfo(
            key=key, size=len(data), etag=str(response.get("ETag", "")), sha256=sha256_hex(data)
        )

    def delete(self, key: str) -> None:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            self.client.delete_object(Bucket=self.bucket, Key=self._key(key))
        except ClientError as exc:
            if _missing(exc):
                return
            raise _unavailable(key, exc) from exc
        except BotoCoreError as exc:
            raise _unavailable(key, exc) from exc

    def move(self, source: str, target: str) -> bool:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            self.client.copy_object(
                Bucket=self.bucket,
                Key=self._key(target),
                CopySource={"Bucket": self.bucket, "Key": self._key(source)},
                MetadataDirective="COPY",
            )
        except ClientError as exc:
            if self._absent(source, exc):
                return False
            raise _unavailable(f"{source} → {target}", exc) from exc
        except BotoCoreError as exc:
            raise _unavailable(f"{source} → {target}", exc) from exc
        self.delete(source)
        return True

    def local_root(self) -> Path | None:
        return None


# --- 版のディレクトリ ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class VersionDir:
    """保存先の中の版のディレクトリ 1 つ（`prefix` は `runs/experiments/<実験>/v<版>`）。

    名前はこの版のディレクトリからの相対（`launch.json`・`search/ledger_execution.json` など）。
    """

    store: ObjectStore
    prefix: str

    def key(self, name: str) -> str:
        return f"{self.prefix}/{check_key(name)}" if self.prefix else check_key(name)

    def read(self, name: str) -> bytes | None:
        return self.store.read(self.key(name))

    def exists(self, name: str) -> bool:
        return self.store.info(self.key(name)) is not None

    def info(self, name: str) -> ObjectInfo | None:
        """物の識別（名前は版のディレクトリからの相対。`list` と同じ）。"""
        found = self.store.info(self.key(name))
        return None if found is None else ObjectInfo(name, found.size, found.etag, found.sha256)

    def list(self, sub: str = "") -> tuple[ObjectInfo, ...]:
        """版のディレクトリ（か、その下の `sub`）の物。名前は版のディレクトリからの相対。"""
        base = self.key(sub) if sub else self.prefix
        cut = len(self.prefix) + 1 if self.prefix else 0
        return tuple(
            ObjectInfo(item.key[cut:], item.size, item.etag, item.sha256)
            for item in self.store.list(base)
        )

    def create(self, name: str, data: bytes) -> bool:
        return self.store.create(self.key(name), data)

    def write(self, name: str, data: bytes) -> ObjectInfo:
        return self.store.write(self.key(name), data)

    def delete(self, name: str) -> None:
        self.store.delete(self.key(name))

    def move(self, source: str, target: str) -> bool:
        return self.store.move(self.key(source), self.key(target))

    def local_path(self) -> Path | None:
        """手元の実装なら版のディレクトリのパス（作業用の写しを作らずに渡せる）。"""
        root = self.store.local_root()
        if root is None:
            return None
        return root / self.prefix if self.prefix else root


@dataclass(frozen=True, slots=True)
class VersionStores:
    """カードごとに版のディレクトリの保存先を選ぶ（D37 §5.3.1「カードの場所で実装を選ぶ」）。

    - `local`: 手元のディレクトリ（リポジトリのルートディレクトリ。Mac のカード）。
    - `remote`: 研究の保存先（S3）。置かれていなければ（`None`）すべてのカードが手元。
    - `is_remote`: カードの識別子 → AWS のカードか。カードの場所の固定
      （`configs/runner/compute.yaml` と `runs/runner/state/cloud/`。D37 §5.7、仮置き 34・62）は
      実装 PR 6 で足す。それまではすべて手元（本 PR の仮置き）。
    - `workcopy_root`: 研究の保存先の作業用の写しのルートディレクトリ（リポジトリの外。
      D37 仮置き 53）。
    - `results_remote`: カードの識別子 → 版のディレクトリの正本を S3 に切り替えた Mac のカードか
      （D40 §4.2 の正本の切り替え。実装 PR 4）。切り替えたカードも S3 を返す。研究の保存先が
      無ければ（`remote` が `None`）切り替えたカードも手元（D40 §8.6 の 4 (b)）。手元に版の
      ディレクトリがそろっているのは、持ち帰りのツール（`tools.ops.bring_home`）が場所の記録に
      持ち帰ったことを書いたカードだけ（D71 §3.3 の 7）。
    """

    local: LocalStore
    remote: ObjectStore | None = None
    is_remote: Callable[[str], bool] = field(default=lambda card_id: False)
    workcopy_root: Path | None = None
    results_remote: Callable[[str], bool] = field(default=lambda card_id: False)

    def for_card(self, card_id: str | None) -> ObjectStore:
        if (
            self.remote is not None
            and card_id is not None
            and (self.is_remote(card_id) or self.results_remote(card_id))
        ):
            return self.remote
        return self.local

    def version_dir(self, card_id: str | None, experiment: str, version: int) -> VersionDir:
        return VersionDir(self.for_card(card_id), version_prefix(experiment, version))

    def at_path(self, card_id: str | None, path: Path) -> VersionDir:
        """状態に残したパス（`card.run["version_dir"]`）の版のディレクトリ。

        リポジトリのルートディレクトリの下なら、その相対の名前でカードの保存先を引く（S3 でも
        同じ名前。D37 §4.3）。ルートディレクトリの外のパス（テストなど）は手元のディレクトリとして、
        そのパスをルートディレクトリにして扱う。
        """
        try:
            relative = path.relative_to(self.local.root).as_posix()
        except ValueError:
            return VersionDir(LocalStore(path), "")
        return VersionDir(self.for_card(card_id), relative)
