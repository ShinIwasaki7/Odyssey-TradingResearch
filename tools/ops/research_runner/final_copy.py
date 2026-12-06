"""AWS のカードの最終検証の作業用の写し（D37 §5.3.4 の最終検証の行・§12 の順 8、決定 14・15・21、
ADR-0050 第2項の 3）。

最終検証は Mac で走らせる（決定 14）。AWS のカードの候補の版のディレクトリ・候補の run の詳細・
封印のデータの正本は研究の置き場（S3）にあるので、最終検証の直前に **そのときだけ** Mac へ取って
きて、終わったら `final/<execution>/` を正本に反映し、取ってきた写しを消す。

- **版のディレクトリと run の詳細**: 実行器専用の利用者の名乗りで研究の置き場から、リポジトリの外の
  使い捨ての置き場 `<作業用の写しの根>/private/<カード>--final/` に取ってくる。木の形は
  `runs/experiments/<実験>/v<版>/` と `runs/<run_id>/`（評価のコマンドが版のディレクトリから
  元の成果物の根を引く形。D07 §19.1）。
- **封印のデータ**: 最終検証の読み手の役割（`odyssey-final-reader`。D37 §4.4）を、そのときだけ
  一時の名乗り（STS の役割の引き受け。鍵はメモリの中だけに置き、ファイルに書かない）で名乗り、
  `sealed/data/snapshots/` と `sealed/data/swap_tables/` を、最終検証のコマンドが読む手元の置き場
  （snapshot の根と `data/swap_tables/`。移す前と同じ場所。ADR-0013）にファイルのまま写す。
  **中身を開かず、解釈せず、要約値も計算しない**（ADR-0050 第2項の 3 の (b)。値を解釈して読むのは
  最終検証のコマンドだけ）。
- **元からある手元のファイルは触れない**: 置き先に既にあるファイルは取ってこない・上書きしない・
  消さない。版管理のファイル（snapshot の `manifest.json`・検査の報告・消費の記録、スワップの値の
  版の `manifest.json`・`check_report.json`）は取ってこない。
- **消すのは取ってきた物だけ**: 取ってくる物の一覧（パスと大きさ）と、新しく作るディレクトリを、
  書く前に控え（`runs/runner/state/cloud/final_copy/<カード>.json`）に書く。消すときは控えの物だけを
  消し、作ったディレクトリは空のときだけ消す。実行器が途中で止まっても、次の 1 歩が控えから消す。
- **反映**: 最終検証のコマンドが作業用の写しの版のディレクトリに書いた `final/` の下だけを、反映の
  規則（控えと計画。`reflect`。D37 §5.3.3）で正本に戻す。食い違えば `VersionDirConflict`。

この部品は実行器の状態に依存せず、macOS の前提を入れない（D37 §11 の 1。司令機にも載せられる）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Protocol

from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.cloud import GuardedClient
from tools.ops.research_runner.reflect import (
    Baseline,
    ReflectPlan,
    ReflectResult,
    apply_plan,
    plan_from_working_copy,
)
from tools.ops.research_runner.state import write_json
from tools.ops.research_runner.store import (
    RESEARCH_STORE_REGION,
    ObjectInfo,
    ObjectStore,
    StoreUnavailable,
    VersionDir,
    check_key,
)
from tools.ops.research_runner.workcopy import fetch_version_dir

__all__ = [
    "FINAL_PREFIX",
    "FINAL_READER_ROLE",
    "READER_SESSION_SECONDS",
    "READ_OPERATIONS",
    "SEALED_SNAPSHOTS",
    "SEALED_SWAP_TABLES",
    "STS_OPERATIONS",
    "SWAP_TABLES_DIRECTORY",
    "VERSIONED_NAMES",
    "CopyRecord",
    "Downloader",
    "NotEnoughSpace",
    "S3Downloader",
    "SealedPlace",
    "StoreDownloader",
    "assume_final_reader",
    "close_copy",
    "discard_copy",
    "final_reader",
    "open_copy",
    "remove_sealed",
    "role_arn",
    "sealed_places",
    "session_name",
]

#: 最終検証の読み手の役割の名前（`tools/cloud/aws/odyssey_foundation.yaml` の `FinalReaderRole`。
#: 試験で型板と同じことを確かめる）。アカウントの番号は書かず、名乗りの問い合わせで知る。
FINAL_READER_ROLE: Final = "odyssey-final-reader"
#: 一時の名乗りの長さ（秒）。封印のデータの一覧と取り寄せにだけ使う（取り寄せの前に名乗り直す）。
READER_SESSION_SECONDS: Final = 3600
#: 実行器が名乗りのために呼ぶ STS の操作（D37 の仮置き 61 の「呼べる操作の一覧」に足す分）。
STS_OPERATIONS: Final = frozenset({"get_caller_identity", "assume_role"})
#: 写しを取ってくるときに呼ぶ S3 の操作（読む・一覧だけ。書く・消すは呼ばない）。
READ_OPERATIONS: Final = frozenset({"get_object", "list_objects_v2"})
#: 封印のデータの接頭辞（D37 §4.3 の表）。
SEALED_SNAPSHOTS: Final = "sealed/data/snapshots"
SEALED_SWAP_TABLES: Final = "sealed/data/swap_tables"
#: 最終検証のコマンドが読むスワップの値の版の置き場（`--repo-root` からの相対。
#: `odyssey_fx.app.final_run.SWAP_TABLES_DIRECTORY` と同じ。試験で確かめる）。
SWAP_TABLES_DIRECTORY: Final = Path("data") / "swap_tables"
#: 版管理のファイル（snapshot・スワップの値の版のディレクトリの直下）。取ってこない。
VERSIONED_NAMES: Final = frozenset(
    {
        "manifest.json",
        "integrity_report.json",
        "integrity_report_provisional.json",
        "access_log.jsonl",
        "check_report.json",
    }
)
#: 正本に戻すのは版のディレクトリの `final/` の下だけ（最終検証のコマンドが書く場所。D09 §9.10.5）。
FINAL_PREFIX: Final = "final/"
#: 取ってくる途中のファイルの名前の後ろ（名前の付け替えで書きかけを残さない）。
_TMP_SUFFIX: Final = ".final-copy-tmp"
_CHUNK: Final = 8 * 1024 * 1024
_RECORD_SCHEMA: Final = 1
#: 設定・権限の誤り（待っても直らない）。届かない・一時の失敗とは分ける。
_DENIED_CODES: Final = frozenset(
    {
        "AccessDenied",
        "AccessDeniedException",
        "InvalidClientTokenId",
        "UnrecognizedClientException",
        "SignatureDoesNotMatch",
        "NoSuchBucket",
    }
)
_MISSING_CODES: Final = frozenset({"NoSuchKey", "404", "NotFound"})
_ACCOUNT: Final = re.compile(r"[0-9]{12}")
_SESSION_CHARS: Final = re.compile(r"[^A-Za-z0-9+=,.@_-]")


class NotEnoughSpace(ToolFailure):
    """取ってくる写しの大きさを足すと、手元の空きが足りない（何も取ってきていない）。"""

    def __init__(self, needed: int) -> None:
        self.needed = needed
        super().__init__(f"最終検証の作業用の写し {needed} バイトを置く空きが足りない")


# --- 取ってくる口 ---------------------------------------------------------------------------


class Downloader(Protocol):
    """置き場から物を手元のファイルへ取ってくる口（読む・一覧だけ）。"""

    def list(self, prefix: str) -> tuple[ObjectInfo, ...]:
        """`prefix` の下のすべての物（名前の順）。届かなければ `StoreUnavailable`。"""
        ...

    def download(self, key: str, path: Path) -> int:
        """物を `path` に書く（一時名に書いてから置き換える）。書いた大きさを返す。物が無ければ
        `ToolFailure`、届かなければ `StoreUnavailable`。"""
        ...


def _replace_into(path: Path, chunks: Iterable[bytes]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}{_TMP_SUFFIX}"
    size = 0
    with tmp.open("wb") as handle:
        for chunk in chunks:
            handle.write(chunk)
            size += len(chunk)
    os.replace(tmp, path)
    return size


@dataclass(frozen=True, slots=True)
class StoreDownloader:
    """置き場の口（`ObjectStore`）を通して取ってくる（中身をメモリに読む。小さい物と試験）。"""

    store: ObjectStore

    def list(self, prefix: str) -> tuple[ObjectInfo, ...]:
        return self.store.list(prefix)

    def download(self, key: str, path: Path) -> int:
        data = self.store.read(key)
        if data is None:
            raise ToolFailure(f"{key}: 一覧の後に無くなった")
        return _replace_into(path, (data,))


def _code(error: BaseException) -> tuple[str, int | None]:
    response = getattr(error, "response", None) or {}
    code = str(response.get("Error", {}).get("Code", ""))
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code, status if isinstance(status, int) else None


def _failure(what: str, error: BaseException) -> ToolFailure:
    """AWS の応答を実行器の失敗に直す（権限・設定の誤りは `ToolFailure`、ほかは届かない）。"""
    from botocore.exceptions import (
        ClientError,
        NoCredentialsError,
        PartialCredentialsError,
        ProfileNotFound,
    )

    if isinstance(error, ClientError):
        code, status = _code(error)
        if code in _DENIED_CODES or status == 403:
            return ToolFailure(f"{what}: {code or status}（権限か設定の誤り）")
        if code in _MISSING_CODES or status == 404:
            return ToolFailure(f"{what}: 無い")
        return StoreUnavailable(f"{what}: {code} {status}")
    if isinstance(error, NoCredentialsError | PartialCredentialsError | ProfileNotFound):
        return ToolFailure(f"{what}: {type(error).__name__}（名乗りの設定の誤り）")
    return StoreUnavailable(f"{what}: {type(error).__name__}")


@dataclass
class S3Downloader:
    """研究の置き場（S3）から取ってくる実物（`get_object`・`list_objects_v2` だけ。中身は少しずつ
    ファイルに書く）。client は最初に呼ぶときに 1 回だけ作る（最終検証の読み手の口では、作るときに
    一時の名乗りをする）。"""

    bucket: str
    client_factory: Callable[[], Any]
    _client: GuardedClient | None = field(default=None, repr=False)

    @property
    def client(self) -> GuardedClient:
        if self._client is None:
            self._client = GuardedClient(self.client_factory(), READ_OPERATIONS)
        return self._client

    def list(self, prefix: str) -> tuple[ObjectInfo, ...]:
        from botocore.exceptions import BotoCoreError, ClientError

        base = check_key(prefix.strip("/"))
        found: list[ObjectInfo] = []
        token: str | None = None
        while True:
            request: dict[str, Any] = {"Bucket": self.bucket, "Prefix": f"{base}/"}
            if token is not None:
                request["ContinuationToken"] = token
            try:
                response = self.client.list_objects_v2(**request)
            except (ClientError, BotoCoreError) as exc:
                raise _failure(f"{base}/ の一覧", exc) from exc
            for item in response.get("Contents", []) or []:
                key = str(item["Key"])
                if key.endswith("/"):
                    continue
                found.append(
                    ObjectInfo(key=key, size=int(item.get("Size", 0)), etag=str(item.get("ETag")))
                )
            if not response.get("IsTruncated"):
                break
            token = str(response.get("NextContinuationToken"))
        return tuple(sorted(found, key=lambda item: item.key))

    def download(self, key: str, path: Path) -> int:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self.client.get_object(Bucket=self.bucket, Key=check_key(key))
            body = response["Body"]

            def chunks() -> Iterable[bytes]:
                while True:
                    chunk = body.read(_CHUNK)
                    if not chunk:
                        return
                    yield bytes(chunk)

            return _replace_into(path, chunks())
        except (ClientError, BotoCoreError) as exc:
            raise _failure(key, exc) from exc


# --- 最終検証の読み手の一時の名乗り ----------------------------------------------------------


def role_arn(account: str) -> str:
    """読み手の役割の ARN（アカウントの番号は名乗りの問い合わせの答え。書き残さない）。"""
    if not _ACCOUNT.fullmatch(account):
        raise ToolFailure("名乗りの問い合わせの答えにアカウントの番号が無い")
    return f"arn:aws:iam::{account}:role/{FINAL_READER_ROLE}"


def session_name(card_id: str) -> str:
    """一時の名乗りの名前（AWS の記録に残る。カードの識別子から作る。64 字まで）。"""
    return _SESSION_CHARS.sub("-", f"odyssey-final-{card_id}")[:64]


def assume_final_reader(sts: Any, name: str) -> Mapping[str, str]:
    """実行器専用の利用者の名乗り（`sts`）で読み手の役割を引き受け、一時の鍵を返す（メモリの中
    だけ。ファイルに書かない）。`sts` は `STS_OPERATIONS` だけを呼ぶ。"""
    guarded = GuardedClient(sts, STS_OPERATIONS)
    account = str(guarded.get_caller_identity().get("Account", ""))
    response = guarded.assume_role(
        RoleArn=role_arn(account),
        RoleSessionName=name,
        DurationSeconds=READER_SESSION_SECONDS,
    )
    credentials = response.get("Credentials") or {}
    keys = ("AccessKeyId", "SecretAccessKey", "SessionToken")
    if not all(isinstance(credentials.get(key), str) and credentials.get(key) for key in keys):
        raise ToolFailure("読み手の役割の一時の鍵が返らなかった")
    return {key: str(credentials[key]) for key in keys}


def _config() -> Any:
    from botocore.config import Config

    return Config(
        retries={"mode": "standard", "max_attempts": 3},
        connect_timeout=10,
        read_timeout=60,
    )


def final_reader(bucket: str, profile: str | None, name: str) -> S3Downloader:
    """封印のデータを取ってくる口（最終検証の読み手の役割の一時の名乗り）。作るだけでは AWS を
    呼ばない。最初の一覧か取り寄せのときに、名乗りの問い合わせと役割の引き受けをする。"""

    def factory() -> Any:
        import boto3

        session = boto3.session.Session(profile_name=profile, region_name=RESEARCH_STORE_REGION)
        sts = session.client("sts", region_name=RESEARCH_STORE_REGION, config=_config())
        credentials = assume_final_reader(sts, name)
        reader = boto3.session.Session(
            aws_access_key_id=credentials["AccessKeyId"],
            aws_secret_access_key=credentials["SecretAccessKey"],
            aws_session_token=credentials["SessionToken"],
            region_name=RESEARCH_STORE_REGION,
        )
        return reader.client("s3", region_name=RESEARCH_STORE_REGION, config=_config())

    return S3Downloader(bucket=bucket, client_factory=factory)


# --- 控え -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SealedPlace:
    """封印のデータの接頭辞と、それを置く手元の根（最終検証のコマンドが読む場所）。"""

    prefix: str
    root: Path


def sealed_places(snapshots: Path, repo: Path) -> tuple[SealedPlace, ...]:
    return (
        SealedPlace(SEALED_SNAPSHOTS, snapshots),
        SealedPlace(SEALED_SWAP_TABLES, repo / SWAP_TABLES_DIRECTORY),
    )


@dataclass
class CopyRecord:
    """控え（取ってきた写しの場所。消すのはここに書いた物だけ）。"""

    card_id: str
    version_prefix: str
    work_root: Path
    roots: list[Path]
    baseline: Baseline | None = None
    #: 取ってくる封印のファイル（パス → 大きさ）。書く前に控える。
    sealed: dict[str, int] = field(default_factory=dict)
    #: 新しく作るディレクトリ（深い順に、空のときだけ消す）。
    sealed_dirs: list[str] = field(default_factory=list)
    ready: bool = False
    sealed_removed: bool = False
    reflected: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": _RECORD_SCHEMA,
            "card_id": self.card_id,
            "version_prefix": self.version_prefix,
            "work_root": str(self.work_root),
            "roots": [str(root) for root in self.roots],
            "baseline": None if self.baseline is None else self.baseline.to_json(),
            "sealed": dict(sorted(self.sealed.items())),
            "sealed_dirs": list(self.sealed_dirs),
            "ready": self.ready,
            "sealed_removed": self.sealed_removed,
            "reflected": self.reflected,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> CopyRecord:
        if data.get("schema_version") != _RECORD_SCHEMA:
            raise ValueError("最終検証の作業用の写しの控えの書式が違う")
        baseline = data.get("baseline")
        return cls(
            card_id=str(data["card_id"]),
            version_prefix=check_key(str(data["version_prefix"])),
            work_root=Path(str(data["work_root"])),
            roots=[Path(str(root)) for root in data["roots"]],
            baseline=None if baseline is None else Baseline.from_json(baseline),
            sealed={str(path): int(size) for path, size in dict(data["sealed"]).items()},
            sealed_dirs=[str(path) for path in data["sealed_dirs"]],
            ready=bool(data["ready"]),
            sealed_removed=bool(data["sealed_removed"]),
            reflected=bool(data["reflected"]),
        )

    def save(self, path: Path) -> None:
        write_json(path, self.to_json())

    @classmethod
    def load(cls, path: Path) -> CopyRecord | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise ToolFailure(f"{path} を読めない: {exc}") from exc
        try:
            return cls.from_json(data)
        except (KeyError, TypeError, ValueError) as exc:
            raise ToolFailure(f"{path} を読めない: {exc}") from exc

    def inside_roots(self, path: Path) -> bool:
        return any(root in path.parents for root in self.roots)


# --- 取ってくる -------------------------------------------------------------------------------


def _plan_sealed(
    reader: Downloader, places: Sequence[SealedPlace]
) -> tuple[list[tuple[str, Path, int]], list[Path]]:
    """取ってくる封印のファイル（物の名前・置き先・大きさ）と、新しく作るディレクトリ。

    置き先に既にある物（元からある手元のファイル）と、直下の版管理のファイル・`_` で始まる
    ディレクトリ（暫定の snapshot など）は除く。中身は読まない（名前と大きさだけ）。
    """
    planned: list[tuple[str, Path, int]] = []
    dirs: set[Path] = set()
    for place in places:
        base = check_key(place.prefix)
        for info in reader.list(base):
            key = check_key(info.key)
            if not key.startswith(f"{base}/"):
                continue
            parts = key[len(base) + 1 :].split("/")
            if len(parts) < 2 or parts[0].startswith("_"):
                continue
            if len(parts) == 2 and parts[1] in VERSIONED_NAMES:
                continue
            target = place.root.joinpath(*parts)
            if os.path.lexists(target):
                continue  # 元からある手元のファイル: 取ってこない・消さない
            planned.append((key, target, info.size))
            parent = target.parent
            while parent != place.root.parent and not os.path.lexists(parent):
                dirs.add(parent)
                parent = parent.parent
    return planned, sorted(dirs, key=lambda path: (-len(path.parts), str(path)))


def _fetch_checked(source: Downloader, key: str, path: Path, size: int) -> None:
    written = source.download(key, path)
    if written != size:
        raise StoreUnavailable(
            f"{key}: 大きさが一覧と違う（{written} ≠ {size}。次の 1 歩で取り直す）"
        )


def open_copy(
    record_path: Path,
    *,
    card_id: str,
    version_dir: VersionDir,
    work_root: Path,
    run_ids_of: Callable[[Path], Sequence[str]],
    runs: Downloader,
    sealed: Callable[[], Downloader],
    places: Sequence[SealedPlace],
    space_ok: Callable[[int], bool],
) -> Path:
    """作業用の写しを取ってきて、最終検証のコマンドに渡す版のディレクトリのパスを返す。

    順: 控えを書く → 版のディレクトリ（控えの一覧つき）→ run の識別子 → run の詳細と封印のデータの
    一覧（大きさ）→ 空きの確かめ → 封印のファイルの一覧を控えに書く → run の詳細 → 封印のデータ
    （名乗り直してから。手元に置く時間をいちばん短くする）。途中で失敗したら、取ってきた物を
    すべて消してから失敗を返す（封印のデータを手元に残さない）。
    """
    if record_path.exists():
        raise ToolFailure(f"前の最終検証の作業用の写しが残っている: {record_path}")
    roots = [place.root for place in places]
    record = CopyRecord(
        card_id=card_id,
        version_prefix=version_dir.prefix,
        work_root=work_root,
        roots=roots,
    )
    record.save(record_path)
    try:
        if work_root.exists():
            shutil.rmtree(work_root)
        experiment_dir = work_root / version_dir.prefix
        record.baseline = fetch_version_dir(version_dir, experiment_dir)
        record.save(record_path)
        run_objects: list[ObjectInfo] = []
        for run_id in dict.fromkeys(run_ids_of(experiment_dir)):
            prefix = check_key(f"runs/{run_id}")
            found = runs.list(prefix)
            if not any(info.key == f"{prefix}/manifest.json" for info in found):
                raise ToolFailure(f"候補の run の詳細 {prefix}/ が研究の置き場に無い")
            run_objects.extend(found)
        planned, dirs = _plan_sealed(sealed(), places)
        total = sum(info.size for info in run_objects) + sum(size for _, _, size in planned)
        if not space_ok(total):
            raise NotEnoughSpace(total)
        record.sealed = {str(path): size for _, path, size in planned}
        record.sealed_dirs = [str(path) for path in dirs]
        record.save(record_path)  # 封印のファイルを書く前に、消す物を控える
        for info in run_objects:
            _fetch_checked(runs, info.key, work_root / check_key(info.key), info.size)
        reader = sealed()  # 一時の名乗りの長さを取り寄せに使い切れるよう、名乗り直す
        for key, path, size in planned:
            _fetch_checked(reader, key, path, size)
        record.ready = True
        record.save(record_path)
        return experiment_dir
    except BaseException:
        try:
            discard_copy(record_path)
        except Exception:  # noqa: BLE001 - 元の失敗を返す（控えが残れば次の 1 歩が消す）
            pass
        raise


# --- 消す・反映する ---------------------------------------------------------------------------


def remove_sealed(record_path: Path) -> int:
    """控えに書いた封印のファイル（と書きかけ）だけを消し、作ったディレクトリを空なら消す。

    手元の操作だけ（届かなくても消せる）。何度呼んでも同じ。消した数を返す。
    """
    record = CopyRecord.load(record_path)
    if record is None or record.sealed_removed:
        return 0
    removed = 0
    for name in sorted(record.sealed):
        path = Path(name)
        if not record.inside_roots(path):
            raise ToolFailure(f"控えの封印のファイルが置き場の外を指す: {path}")
        Path(path.parent / f".{path.name}{_TMP_SUFFIX}").unlink(missing_ok=True)
        try:
            found = os.lstat(path)
        except FileNotFoundError:
            continue
        if stat.S_ISREG(found.st_mode):
            path.unlink()
            removed += 1
    for name in record.sealed_dirs:
        path = Path(name)
        if not record.inside_roots(path) and path not in record.roots:
            continue
        try:
            path.rmdir()  # 空のときだけ（ほかの物が置かれていれば残す）
        except OSError:
            pass
    record.sealed_removed = True
    record.save(record_path)
    return removed


def _remove_work_root(record: CopyRecord, work_parent: Path) -> None:
    if record.work_root.parent != work_parent:
        raise ToolFailure(f"控えの作業用の写しの置き場が違う: {record.work_root}")
    if record.work_root.exists():
        shutil.rmtree(record.work_root)


def discard_copy(record_path: Path, work_parent: Path | None = None) -> None:
    """反映せずに、取ってきた写しをすべて消す（起動しなかった・取ってくる途中で失敗した）。"""
    record = CopyRecord.load(record_path)
    if record is None:
        return
    remove_sealed(record_path)
    _remove_work_root(record, work_parent or record.work_root.parent)
    record_path.unlink(missing_ok=True)


def _final_only(key: str) -> bool:
    """反映から除く物（`final/` の外）。"""
    return not key.startswith(FINAL_PREFIX)


def close_copy(
    record_path: Path,
    *,
    store: ObjectStore,
    plan_path: Path,
    work_parent: Path,
) -> ReflectResult | None:
    """最終検証の後: 封印の写しを消す → `final/` を正本に反映する → 作業用の写しを消す。

    反映は通信が要る。届かなければ `StoreUnavailable`（封印の写しは消えている。次の 1 歩で反映から
    やり直す）。食い違いは `VersionDirConflict`（正本は変えず、作業用の写しは残す。D37 §5.6）。
    控えが無ければ何もしない（`None`）。
    """
    record = CopyRecord.load(record_path)
    if record is None:
        return None
    remove_sealed(record_path)
    record = CopyRecord.load(record_path) or record
    result: ReflectResult | None = None
    if record.ready and record.baseline is not None and not record.reflected:
        target = VersionDir(store, record.version_prefix)
        working = record.work_root / record.version_prefix
        plan = _resumable_plan(plan_path, record.version_prefix, record.baseline)
        if plan is None:
            plan = plan_from_working_copy(
                record.version_prefix, record.baseline, working, exclude=_final_only
            )
            plan.write(plan_path)
        try:
            result = apply_plan(target, plan, lambda key: (working / check_key(key)).read_bytes())
        except ValueError as exc:
            raise ToolFailure(f"最終検証の記録の反映: {exc}") from exc
        plan_path.unlink(missing_ok=True)
        record.reflected = True
        record.save(record_path)
    _remove_work_root(record, work_parent)
    record_path.unlink(missing_ok=True)
    return result


def _resumable_plan(plan_path: Path, prefix: str, baseline: Baseline) -> ReflectPlan | None:
    """前の試みの計画（届かなくて途中で止まったもの）。同じ版のディレクトリで、同じ写し（控えの
    一覧が同じ）の計画なら続ける。前の最終検証の写しの計画（食い違いで残ったものなど）は使わない。"""
    try:
        plan = ReflectPlan.from_bytes(plan_path.read_bytes())
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if plan.prefix != prefix or dict(plan.baseline.objects) != dict(baseline.objects):
        return None
    return plan
