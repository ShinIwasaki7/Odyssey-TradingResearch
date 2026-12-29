"""AWS のカードの最終検証の作業用の写し（D37 §5.3.4 の最終検証の行・§12 の順 8、決定 14・15・21、
ADR-0050 第2項の 3）。

最終検証は Mac で実行する（決定 14）。AWS のカードの候補の版のディレクトリ・候補の run の詳細・
封印のデータの正本は研究の保存先（S3）にあるので、最終検証の直前に **そのときだけ** Mac へ取って
きて、終わったら `final/<execution>/` を正本に反映し、取ってきた写しを消す。

- **版のディレクトリと run の詳細**: Voyager Research Engine 専用の利用者の名乗りで研究の
  保存先から、リポジトリの外の使い捨ての
  保存先 `<作業用の写しのルートディレクトリ>/private/<カード>--final/` に取ってくる。
  木の形は `runs/experiments/<実験>/v<版>/` と `runs/<run_id>/`（評価のコマンドが版の
  ディレクトリから元の成果物のルートディレクトリを引く形。D07 §19.1）。
- **封印のデータ**: 最終検証の読み手の役割（`odyssey-final-reader`。D37 §4.4）を、そのときだけ
  一時の名乗り（STS の役割の引き受け。鍵はメモリの中だけに置き、ファイルに書かない）で名乗り、
  `sealed/data/snapshots/` と `sealed/data/swap_tables/` を、最終検証のコマンドが読む手元の保存先
  （snapshot のルートディレクトリと `data/swap_tables/`。移す前と同じ場所。ADR-0013）に
  ファイルのまま写す。**中身を開かず、解釈せず、要約値も計算しない**（ADR-0050 第2項の 3 の (b)。
  値を解釈して読むのは最終検証のコマンドだけ）。
- **元からある手元のファイルは触れない**: 置き先に既にあるファイルは取ってこない・上書きしない・
  消さない。版管理のファイル（snapshot の `manifest.json`・検査の報告・消費の記録、スワップの値の
  版の `manifest.json`・`check_report.json`）は取ってこない。
- **消すのは取ってきた物だけ**: 取ってくる物の一覧（パスと大きさ）と、新しく作るディレクトリを、
  書く前に記録（`runs/runner/state/cloud/final_copy/<カード>.json`）に書く。消すときは記録の物だけを
  消し、作ったディレクトリは空のときだけ消す。Voyager Research Engine が途中で止まっても、
  次の 1 歩が記録から消す。
- **反映**: 最終検証のコマンドが作業用の写しの版のディレクトリに書いた `final/` の下だけを、反映の
  規則（記録と計画。`reflect`。D37 §5.3.3）で正本に戻す。食い違えば `VersionDirConflict`。
- **前の試みの run の詳細は Mac に残す**（D37 第0.1節 31 の A）: 最終検証のやり直しでコマンドが
  `final/<実行>/attempts/<n>/` の下へ退けた前の試みの run の詳細は、正本（S3）に戻さず、
  作業用の写しを消す前にメインの worktree の同じ場所（Mac のカードと同じ形）へ移して残す。
  移す物の一覧は移す前に記録に書き、別のディスクをまたいでも移せる順（一時名に写す → 名前を
  付け替える → 元を消す）にする。
- **問いに出る文に封印の物の名前と大きさを出さない**（D37 第0.1節 31 の B）: 封印のデータに関わる
  失敗の文は件数だけにする。名前と大きさは失敗の `diagnosis`（`diagnosis_of`）にだけ持たせ、
  Voyager Research Engine はそれを Mac の中の 1 歩のログにだけ書く（止まりの問いの issue・カードの
  理由には写さない）。
- **作業用の写しの保存先はリポジトリと同じディスク**（D37 第0.1節 31 の D）: 最終検証のコマンドは
  やり直しのとき、メインの worktree の run の詳細を作業用の写しへ名前の付け替えで退ける（別の
  ディスクでは失敗する）。設定が別のディスクを指していれば、何かを取ってくる前に止める
  （`check_same_disk`）。

この部品は Voyager Research Engine の状態に依存せず、macOS の前提を入れない（D37 §11 の 1。
司令機にも載せられる）。
"""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import stat
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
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
    "ATTEMPTS_DIRECTORY",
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
    "LocalFailure",
    "NotEnoughSpace",
    "S3Downloader",
    "SealedFailure",
    "SealedPlace",
    "SealedUnavailable",
    "WorkcopyOnOtherDisk",
    "StoreDownloader",
    "assume_final_reader",
    "check_same_disk",
    "close_copy",
    "diagnosis_of",
    "device_of",
    "discard_copy",
    "final_reader",
    "open_copy",
    "remove_sealed",
    "role_arn",
    "sealed_places",
    "session_name",
]

#: 最終検証の読み手の役割の名前（`tools/cloud/aws/odyssey_foundation.yaml` の `FinalReaderRole`。
#: テストで型板と同じことを確かめる）。アカウントの番号は書かず、名乗りの問い合わせで知る。
FINAL_READER_ROLE: Final = "odyssey-final-reader"
#: 一時の名乗りの長さ（秒）。封印のデータの一覧と取り寄せにだけ使う（取り寄せの前に名乗り直す）。
READER_SESSION_SECONDS: Final = 3600
#: Voyager Research Engine が名乗りのために呼ぶ STS の操作（D37 の仮置き 61 の「呼べる操作の一覧」に
#: 足す分）。
STS_OPERATIONS: Final = frozenset({"get_caller_identity", "assume_role"})
#: 写しを取ってくるときに呼ぶ S3 の操作（読む・一覧だけ。書く・消すは呼ばない）。
READ_OPERATIONS: Final = frozenset({"get_object", "list_objects_v2"})
#: 封印のデータの接頭辞（D37 §4.3 の表）。
SEALED_SNAPSHOTS: Final = "sealed/data/snapshots"
SEALED_SWAP_TABLES: Final = "sealed/data/swap_tables"
#: 最終検証のコマンドが読むスワップの値の版の保存先（`--repo-root` からの相対。
#: `odyssey_fx.app.final_run.SWAP_TABLES_DIRECTORY` と同じ。テストで確かめる）。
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
#: やり直しで退けた前の試みの run の詳細の保存先（`final/<実行>/attempts/<n>/`。
#: `odyssey_fx.app.final_validation_records.ATTEMPTS_DIRECTORY` と同じ。テストで確かめる）。
#: 正本に戻さず、メインの worktree に移して残す（D37 第0.1節 31 の A）。
ATTEMPTS_DIRECTORY: Final = "attempts"
#: 取ってくる途中のファイルの名前の後ろ（名前の付け替えで書きかけを残さない）。
_TMP_SUFFIX: Final = ".final-copy-tmp"
#: 前の試みの run の詳細をメインの worktree へ写す途中のディレクトリの名前の後ろ（別の
#: ディスクのとき）。
_KEEP_TMP_SUFFIX: Final = ".final-keep-tmp"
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


class LocalFailure(ToolFailure):
    """手元のファイルの操作（書く・消す・移す）の失敗（ツールの失敗）。文はパスを含まない。元の
    `OSError` の文（パスを含む）は `diagnosis`（Mac の中の 1 歩のログにだけ書く）。"""

    def __init__(self, message: str, diagnosis: str = "") -> None:
        self.diagnosis = diagnosis
        super().__init__(message)


class SealedFailure(LocalFailure):
    """封印のデータに関わるツールの失敗。文は件数だけ（封印の物の名前・大きさを出さない。D37 第0.1節
    31 の B）。名前・大きさを含む元の文は `diagnosis`（Mac の中の 1 歩のログにだけ書く）。"""


def _os_text(error: OSError) -> str:
    """問いに出してよい、手元の失敗の種類（パスを含まない）。"""
    return type(error).__name__ if error.errno is None else errno.errorcode.get(error.errno, "?")


@contextmanager
def _local(what: str, *, sealed: bool = False) -> Iterator[None]:
    """手元のファイルの操作の `OSError` をツールの失敗にする（1 歩を落とさず、カードのツールの失敗の
    道に乗せる。設計適合レビューで見つかった取りこぼしの直し）。"""
    try:
        yield
    except OSError as exc:
        kind = SealedFailure if sealed else LocalFailure
        raise kind(
            f"{what}: 手元のファイルの操作に失敗（{_os_text(exc)}。詳細は Mac の 1 歩のログにだけ"
            "書いた）",
            str(exc),
        ) from exc


class SealedUnavailable(StoreUnavailable):
    """封印のデータの一覧・取り寄せで保存先に届かない（6 時間まで待つ）。文は件数だけ
    （`SealedFailure` と同じ）。"""

    def __init__(self, message: str, diagnosis: str = "") -> None:
        self.diagnosis = diagnosis
        super().__init__(message)


class NotEnoughSpace(ToolFailure):
    """取ってくる写しの大きさを足すと、手元の空きが足りない（何も取ってきていない）。

    文は件数だけ（取ってくる大きさの合計には封印の物の大きさが入るので出さない。D37 第0.1節 31 の
    B）。大きさは `diagnosis` にだけ持たせる。
    """

    def __init__(self, needed: int, *, runs: int = 0, sealed: int = 0) -> None:
        self.needed = needed
        self.diagnosis = (
            f"要る大きさ {needed} バイト（候補の run の詳細 {runs} 件と封印の物 {sealed} 件）"
        )
        super().__init__(
            f"最終検証の作業用の写し（候補の run の詳細 {runs} 件と封印の物 {sealed} 件）を置く"
            "空きが足りない（大きさは Mac の 1 歩のログにだけ書いた）"
        )


class WorkcopyOnOtherDisk(ToolFailure):
    """作業用の写しの保存先（`aws.workcopy_root`）がメインの worktree と別のディスクにある（設定の
    誤り。最終検証を始める前に止める。D37 第0.1節 31 の D）。文はパスを含まない（問いに載せる）。
    パスは `diagnosis`（Mac の中の 1 歩のログにだけ書く）。"""

    def __init__(self, work_root: Path, repo: Path) -> None:
        self.diagnosis = f"作業用の写しの保存先 {work_root}、メインの worktree {repo}"
        super().__init__(
            "作業用の写しの保存先（configs/runner/compute.yaml の aws.workcopy_root）が、"
            "メインの worktree と別のディスクを指している。最終検証のやり直しで、最終検証の"
            "コマンドがメインの worktree の run の詳細を作業用の写しへ名前の付け替えで退けるので、"
            "別のディスクでは失敗する。最終検証は始めていない（何も取ってきていない）。"
            "aws.workcopy_root をメインの worktree と同じディスクの場所に直す PR を merge してから"
            "答える"
        )


def device_of(path: Path) -> int:
    """パスのディスクの番号（まだ無いパスは、いちばん近いある親の番号。リンクはたどる）。"""
    current = path.expanduser().absolute()
    while not current.exists() and current.parent != current:
        current = current.parent
    return os.stat(current).st_dev


def check_same_disk(work_root: Path, repo: Path) -> None:
    """作業用の写しの保存先がメインの worktree と同じディスクか（違えば `WorkcopyOnOtherDisk`。
    手元の読みだけ。何も作らない）。"""
    if device_of(work_root) != device_of(repo):
        raise WorkcopyOnOtherDisk(work_root, repo)


def diagnosis_of(error: BaseException) -> str:
    """失敗の診断（封印の物の名前・大きさを含みうる。Mac の中の 1 歩のログにだけ書く）。

    無ければ空。
    """
    found = getattr(error, "diagnosis", "")
    return found if isinstance(found, str) else ""


def _hide_sealed(error: ToolFailure | OSError, what: str) -> ToolFailure:
    """封印のデータに関わる失敗の文から、物の名前・大きさを外す（種類は保つ。D37 第0.1節 31 の
    B）。手元に書けない（`OSError`）はツールの失敗。"""
    if isinstance(error, SealedFailure | SealedUnavailable | NotEnoughSpace):
        return error
    if isinstance(error, OSError):
        return SealedFailure(f"{what}: 手元に書けない（{_os_text(error)}）", str(error))
    if isinstance(error, StoreUnavailable):
        return SealedUnavailable(f"{what}: 届かない", str(error))
    return SealedFailure(f"{what}: 権限・設定の誤りか、物が無い", str(error))


# --- 取ってくる口 ---------------------------------------------------------------------------


class Downloader(Protocol):
    """保存先から物を手元のファイルへ取ってくる口（読む・一覧だけ）。"""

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
    """保存先の口（`ObjectStore`）を通して取ってくる（中身をメモリに読む。小さい物とテスト）。"""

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
    """AWS の応答を Voyager Research Engine の失敗に直す（権限・設定の誤りは `ToolFailure`、
    ほかは届かない）。"""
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
    """研究の保存先（S3）から取ってくる実物（`get_object`・`list_objects_v2` だけ。中身は少しずつ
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
    """Voyager Research Engine 専用の利用者の名乗り（`sts`）で読み手の役割を引き受け、一時の鍵を返す
    （メモリの中だけ。ファイルに書かない）。`sts` は `STS_OPERATIONS` だけを呼ぶ。"""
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


# --- 記録 -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SealedPlace:
    """封印のデータの接頭辞と、それを置く手元のルートディレクトリ（最終検証のコマンドが
    読む場所）。"""

    prefix: str
    root: Path


def sealed_places(snapshots: Path, repo: Path) -> tuple[SealedPlace, ...]:
    return (
        SealedPlace(SEALED_SNAPSHOTS, snapshots),
        SealedPlace(SEALED_SWAP_TABLES, repo / SWAP_TABLES_DIRECTORY),
    )


@dataclass
class CopyRecord:
    """記録（取ってきた写しの場所。消すのはここに書いた物だけ）。"""

    card_id: str
    version_prefix: str
    work_root: Path
    roots: list[Path]
    baseline: Baseline | None = None
    #: 取ってくる封印のファイル（パス → 大きさ）。書く前に記録する。
    sealed: dict[str, int] = field(default_factory=dict)
    #: 新しく作るディレクトリ（深い順に、空のときだけ消す）。
    sealed_dirs: list[str] = field(default_factory=list)
    ready: bool = False
    sealed_removed: bool = False
    reflected: bool = False
    #: メインの worktree へ移して残す前の試みの run の詳細（版のディレクトリからの相対の名前
    #: `final/<実行>/attempts/<n>`）。移す前に記録する（`None` はまだ決めていない。D37 第0.1節
    #: 31 の A）。
    kept: list[str] | None = None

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
            "kept": None if self.kept is None else list(self.kept),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> CopyRecord:
        if data.get("schema_version") != _RECORD_SCHEMA:
            raise ValueError("最終検証の作業用の写しの記録の書式が違う")
        baseline = data.get("baseline")
        kept = data.get("kept")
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
            kept=None if kept is None else [_check_unit(str(name)) for name in kept],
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


def _check_unit(name: str) -> str:
    """記録の「残す物」の名前（`final/<実行>/attempts/<n>`）。それ以外は読まない。"""
    parts = check_key(name).split("/")
    if len(parts) != 4 or parts[0] != FINAL_PREFIX.rstrip("/") or parts[2] != ATTEMPTS_DIRECTORY:
        raise ValueError(f"残す前の試みの名前が違う: {name}")
    return name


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

    順: 記録を書く → 版のディレクトリ（記録の一覧つき）→ run の識別子 → run の詳細と封印のデータの
    一覧（大きさ）→ 空きの検査 → 封印のファイルの一覧を記録に書く → run の詳細 → 封印のデータ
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
    with _local("最終検証の作業用の写しの記録を書く"):
        record.save(record_path)
    try:
        with _local("最終検証の作業用の写しを取ってくる"):
            return _fill_copy(
                record_path,
                record,
                version_dir=version_dir,
                work_root=work_root,
                run_ids_of=run_ids_of,
                runs=runs,
                sealed=sealed,
                places=places,
                space_ok=space_ok,
            )
    except BaseException:
        try:
            discard_copy(record_path)
        except Exception:  # noqa: BLE001 - 元の失敗を返す（記録が残れば次の 1 歩が消す）
            pass
        raise


def _fill_copy(
    record_path: Path,
    record: CopyRecord,
    *,
    version_dir: VersionDir,
    work_root: Path,
    run_ids_of: Callable[[Path], Sequence[str]],
    runs: Downloader,
    sealed: Callable[[], Downloader],
    places: Sequence[SealedPlace],
    space_ok: Callable[[int], bool],
) -> Path:
    """`open_copy` の中身（記録を書いた後の順。失敗の後始末は呼び手）。"""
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
            raise ToolFailure(f"候補の run の詳細 {prefix}/ が研究の保存先に無い")
        run_objects.extend(found)
    try:
        planned, dirs = _plan_sealed(sealed(), places)
    except ToolFailure as exc:
        raise _hide_sealed(exc, "封印のデータの一覧") from exc
    except ValueError as exc:
        raise SealedFailure(
            "封印のデータの一覧: 物の名前が保存先の規則に合わない", str(exc)
        ) from exc
    total = sum(info.size for info in run_objects) + sum(size for _, _, size in planned)
    if not space_ok(total):
        raise NotEnoughSpace(total, runs=len(run_objects), sealed=len(planned))
    record.sealed = {str(path): size for _, path, size in planned}
    record.sealed_dirs = [str(path) for path in dirs]
    record.save(record_path)  # 封印のファイルを書く前に、消す物を記録する
    for info in run_objects:
        _fetch_checked(runs, info.key, work_root / check_key(info.key), info.size)
    reader = sealed()  # 一時の名乗りの長さを取り寄せに使い切れるよう、名乗り直す
    for number, (key, path, size) in enumerate(planned, 1):
        try:
            _fetch_checked(reader, key, path, size)
        except (ToolFailure, OSError) as exc:
            raise _hide_sealed(
                exc, f"封印の物 {len(planned)} 件のうち {number} 件目の取り寄せ"
            ) from exc
    record.ready = True
    record.save(record_path)
    return experiment_dir


# --- 消す・反映する ---------------------------------------------------------------------------


def remove_sealed(record_path: Path) -> int:
    """記録に書いた封印のファイル（と書きかけ）だけを消し、作ったディレクトリを空なら消す。

    手元の操作だけ（届かなくても消せる）。何度呼んでも同じ。消した数を返す。
    """
    record = CopyRecord.load(record_path)
    if record is None or record.sealed_removed:
        return 0
    outside = [name for name in sorted(record.sealed) if not record.inside_roots(Path(name))]
    if outside:
        raise SealedFailure(
            f"記録の封印のファイル {len(record.sealed)} 件のうち {len(outside)} 件が保存先の"
            "外を指す（何も消していない）",
            f"保存先の外を指す記録の封印のファイル: {', '.join(outside)}",
        )
    removed = 0
    names = sorted(record.sealed)
    for number, name in enumerate(names, 1):
        path = Path(name)
        with _local(f"封印の写し {len(names)} 件のうち {number} 件目を消す", sealed=True):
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
    with _local("封印の写しを消したことを記録に書く", sealed=True):
        record.save(record_path)
    return removed


def _remove_work_root(record: CopyRecord, work_parent: Path) -> None:
    if record.work_root.parent != work_parent:
        raise ToolFailure(f"記録の作業用の写しの保存先が違う: {record.work_root}")
    with _local("最終検証の作業用の写しを消す"):
        if record.work_root.exists():
            shutil.rmtree(record.work_root)


def discard_copy(record_path: Path, work_parent: Path | None = None) -> None:
    """反映せずに、取ってきた写しをすべて消す（起動しなかった・取ってくる途中で失敗した）。"""
    record = CopyRecord.load(record_path)
    if record is None:
        return
    remove_sealed(record_path)
    _remove_work_root(record, work_parent or record.work_root.parent)
    with _local("最終検証の作業用の写しの記録を消す"):
        record_path.unlink(missing_ok=True)


def _attempt_detail(key: str) -> bool:
    """前の試みの run の詳細（`final/<実行>/attempts/` の下）か。正本に戻さない（D37 第0.1節 31 の
    A）。"""
    parts = key.split("/")
    return len(parts) >= 3 and f"{parts[0]}/" == FINAL_PREFIX and parts[2] == ATTEMPTS_DIRECTORY


def _not_reflected(key: str) -> bool:
    """反映から除く物（`final/` の外と、`final/<実行>/attempts/` の下）。"""
    return not key.startswith(FINAL_PREFIX) or _attempt_detail(key)


def _attempt_units(working: Path) -> list[str]:
    """作業用の写しの版のディレクトリにある前の試みの保存先（`final/<実行>/attempts/<n>`）。"""
    final = working / FINAL_PREFIX.rstrip("/")
    if not final.is_dir() or final.is_symlink():
        return []
    units: list[str] = []
    for execution in sorted(final.iterdir()):
        attempts = execution / ATTEMPTS_DIRECTORY
        if execution.is_symlink() or not execution.is_dir() or not os.path.lexists(attempts):
            continue
        if attempts.is_symlink() or not attempts.is_dir():
            raise ToolFailure(f"前の試みの保存先がディレクトリでない: {attempts}")
        units.extend(
            f"{FINAL_PREFIX}{execution.name}/{ATTEMPTS_DIRECTORY}/{child.name}"
            for child in sorted(attempts.iterdir())
        )
    try:
        return [_check_unit(unit) for unit in units]
    except ValueError as exc:
        raise ToolFailure(f"前の試みの保存先の名前が保存先の規則に合わない: {exc}") from exc


def _move_kept(source: Path, target: Path) -> None:
    """前の試みの run の詳細 1 つをメインの worktree へ移す（別のディスクでも移せる。何度呼んでも
    同じ）。

    順: 同じディスクなら名前の付け替え 1 手。別のディスクなら、一時名に写す → 一時名を本来の名前に
    付け替える → 元を消す。本来の名前は付け替えでしか現れないので、あれば写し終えている（途中で
    止まった後の 1 歩は、元が残っていれば元を消すだけ）。元を消すのは写し終えた後だけ。
    """
    with _local(f"前の試みの run の詳細 {source.name} をメインの worktree へ移す"):
        _move_kept_once(source, target)


def _move_kept_once(source: Path, target: Path) -> None:
    if os.path.lexists(target):
        if os.path.lexists(source):
            _remove_tree(source)
        return
    if not os.path.lexists(source):
        raise ToolFailure(f"残す前の試みの run の詳細が、元にも残す先にも無い: {source.name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.parent / f".{target.name}{_KEEP_TMP_SUFFIX}"
    if os.path.lexists(temporary):
        _remove_tree(temporary)  # 前の 1 歩の写しかけ（自分の一時名だけ）
    try:
        os.rename(source, target)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    if source.is_dir() and not source.is_symlink():
        shutil.copytree(source, temporary, symlinks=True)
    else:
        shutil.copy2(source, temporary, follow_symlinks=False)
    os.rename(temporary, target)
    _remove_tree(source)


def _remove_tree(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _keep_attempts(record_path: Path, record: CopyRecord, keep_root: Path) -> int:
    """前の試みの run の詳細を、メインの worktree の同じ場所（`<keep_root>/<版の
    ディレクトリ>/final/<実行>/attempts/<n>`。Mac のカードと同じ形）へ移す。移す物は移す前に
    記録する。移した数を返す。

    残す先に元から同じ名前の物があれば、移さず・消さずに止める（`ToolFailure`）。
    """
    working = record.work_root / record.version_prefix
    if record.kept is None:
        units = _attempt_units(working)
        clashes = [
            unit for unit in units if os.path.lexists(keep_root / record.version_prefix / unit)
        ]
        if clashes:
            raise ToolFailure(
                "前の試みの run の詳細を残す先に、同じ名前の物が既にある（移さず・消さずに"
                "止める）: " + "、".join(clashes)
            )
        record.kept = units
        record.save(record_path)  # 移す前に、移す物を記録する
    for unit in record.kept:
        _move_kept(working / unit, keep_root / record.version_prefix / unit)
    return len(record.kept)


def close_copy(
    record_path: Path,
    *,
    store: ObjectStore,
    plan_path: Path,
    work_parent: Path,
    keep_root: Path,
) -> ReflectResult | None:
    """最終検証の後: 封印の写しを消す → 前の試みの run の詳細をメインの worktree へ移して残す →
    `final/` を正本に反映する（`final/<実行>/attempts/` の下は除く）→ 作業用の写しを消す。

    `keep_root` はメインの worktree（最終検証の run の詳細の保存先。D37 第0.1節 31 の A・人間の
    答えの記録 §51）。封印の写しを消すのと前の試みを移すのは手元の操作だけで、通信の前に行う。
    反映は通信が要る。届かなければ `StoreUnavailable`（封印の写しは消え、前の試みはメインの
    worktree に移っている。次の 1 歩で反映からやり直す）。食い違いは `VersionDirConflict`（正本は
    変えず、作業用の写しは残す。D37 §5.6）。記録が無ければ何もしない（`None`）。
    """
    record = CopyRecord.load(record_path)
    if record is None:
        return None
    remove_sealed(record_path)
    record = CopyRecord.load(record_path) or record
    with _local("最終検証の作業用の写しの後始末"):
        return _close_rest(record_path, record, store, plan_path, work_parent, keep_root)


def _close_rest(
    record_path: Path,
    record: CopyRecord,
    store: ObjectStore,
    plan_path: Path,
    work_parent: Path,
    keep_root: Path,
) -> ReflectResult | None:
    """`close_copy` の封印の写しを消した後の順（前の試みを移す → 反映 → 作業用の写しを消す）。"""
    _keep_attempts(record_path, record, keep_root)
    result: ReflectResult | None = None
    if record.ready and record.baseline is not None and not record.reflected:
        target = VersionDir(store, record.version_prefix)
        working = record.work_root / record.version_prefix
        plan = _resumable_plan(plan_path, record.version_prefix, record.baseline)
        if plan is None:
            plan = plan_from_working_copy(
                record.version_prefix, record.baseline, working, exclude=_not_reflected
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
    """前の試みの計画（届かなくて途中で止まったもの）。同じ版のディレクトリで、同じ写し（記録の
    一覧が同じ）の計画なら続ける。前の最終検証の写しの計画（食い違いで残ったものなど）は
    使わない。"""
    try:
        plan = ReflectPlan.from_bytes(plan_path.read_bytes())
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if plan.prefix != prefix or dict(plan.baseline.objects) != dict(baseline.objects):
        return None
    if any(_not_reflected(step.key) for step in plan.steps):
        return None  # 反映しない物（前の試みの run の詳細など）を含む計画は使わない
    return plan
