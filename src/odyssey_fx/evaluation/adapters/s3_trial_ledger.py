"""試行台帳の S3 の保存先（D37 §5.4、決定 10・20・22、仮置き 38〜41・58）。

台帳の正本を、台帳の保存先（研究の保存先とは別のバケット。版の保持あり）の 1 つの物
`trial_ledger.jsonl` に置くときの、試行台帳の読み書き。中身のバイトの形（1 行 = `{digest, entry,
prev}` の正規化エンコード＋改行）と読込の検査（L1〜L10）は手元のファイルと同じで、検査の関数も
同じもの（`fs_store.parse_trial_ledger_bytes`）を使う（D37 §5.4.1・§5.4.2）。

追記の操作（D37 §5.4.2 の表。D09 §10.12.1 の操作の形の S3 での当て方）:

1. 物と ETag を読む。物が無ければ（最新が削除の印の場合も） `READ_FAILED`（`FILE_MISSING`）。
   台帳は追記で作らない（W2）。ロックの物は作らない（仮置き 40。`LOCKED` は出ない）。
2. 読んだ中身に読込の検査を当てる。読めなければ `READ_FAILED`。
3. 末尾のダイジェストが `line.prev` と違えば `TAIL_CHANGED`。足した後の中身が読込の検査に
   合わなければ `LINE_INVALID`（何も書かない）。
4. 読んだ中身（末尾の書きかけは切り詰める）＋ 1 行を、**読んだときの ETag と同じなら**という条件
   （`If-Match`）で物ごと書く。条件つきの書き込みが、ロックと末尾の照合の 2 つの役をする。
5. 書けなかったときは読み直す。読み直した行の中にこの行があれば成功（応答が届かなかっただけ。
   W3: 届いた行は有効な行）。条件が合わずに断られ（412）、末尾が `line.prev` と違えば
   `TAIL_CHANGED`（ほかの追記が先に入った）。それ以外は `WRITE_FAILED`。

S3 は boto3 で呼ぶ（決定 20、仮置き 38）。`src/` の中で boto3 を import してよいのはこの層だけ
（import の契約 F5d。仮置き 58）。名乗り（プロファイルの名前）とバケットの名前は `app` が台帳の
保存先の宣言（`configs/ledger/trial_ledger_store.yaml`。仮置き 41・63）から読んで渡す。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Final, Protocol

from botocore.exceptions import BotoCoreError, ClientError

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.evaluation.adapters.fs_store import ledger_bytes_with, parse_trial_ledger_bytes
from odyssey_fx.evaluation.application.ports import (
    TrialLedgerAppendRefused,
    TrialLedgerContents,
    TrialLedgerReadFailure,
    TrialLedgerRefusal,
)
from odyssey_fx.evaluation.domain.search import (
    TrialLedgerDefect,
    TrialLedgerLine,
    last_digest,
    ledger_line_digest,
)

__all__ = [
    "TRIAL_LEDGER_OBJECT_KEY",
    "TRIAL_LEDGER_REGION",
    "S3ObjectClient",
    "S3TrialLedger",
    "s3_client",
]

#: 台帳の保存先の中の台帳の物の名前（D37 §4.3。置くのはこの 1 つだけ）。
TRIAL_LEDGER_OBJECT_KEY: Final = "trial_ledger.jsonl"

#: 台帳の保存先の地域（D37 の決定 1: AWS の東京リージョン）。
TRIAL_LEDGER_REGION: Final = "ap-northeast-1"

#: 条件が合わずに断られたことを表す S3 の応答（412）。同時の条件つきの書き込みが衝突したとき
#: の応答（409 `ConditionalRequestConflict`）も同じ扱いにする（どちらも何も書かれていない）。
_CONDITION_FAILED_CODES: Final = frozenset({"PreconditionFailed", "ConditionalRequestConflict"})
_CONDITION_FAILED_STATUSES: Final = frozenset({409, 412})

#: 物が無いことを表す S3 の応答（最新が削除の印のときも `NoSuchKey`）。
_MISSING_CODES: Final = frozenset({"NoSuchKey", "404", "NotFound"})


class S3ObjectClient(Protocol):
    """台帳の保存先の物を読み書きする口（boto3 の S3 の client が構造的に満たす）。

    呼ぶのは物を読む（`get_object`）と、条件つきで書く（`put_object` の `IfMatch`）の 2 つだけ。
    物を消す・一覧する・版を指定する操作は呼ばない（D37 §4.4。消すのは人間の管理者だけ）。
    """

    def get_object(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def put_object(self, **kwargs: Any) -> Mapping[str, Any]: ...


def s3_client(*, profile: str | None, region: str = TRIAL_LEDGER_REGION) -> S3ObjectClient:
    """台帳の保存先を読み書きする S3 の client を作る（D37 §4.4 の「鍵」）。

    `profile` を渡すと、そのプロファイルの名乗りだけを使う（環境変数の認証は使わない。botocore は
    プロファイルの名前が明示されると環境変数の認証を候補から外す）。`None` なら既定の名乗りの順
    （計算機の役割など）。呼び出しは標準の再試行（3 回まで）と、接続 10 秒・読み 60 秒の時間の上限で
    行う（応答が分からない書き込みは、追記の操作が読み直して判定する）。
    """
    import boto3
    from botocore.config import Config

    session = boto3.session.Session(profile_name=profile, region_name=region)
    client: S3ObjectClient = session.client(
        "s3",
        region_name=region,
        config=Config(
            retries={"mode": "standard", "max_attempts": 3},
            connect_timeout=10,
            read_timeout=60,
        ),
    )
    return client


def _error_code(error: ClientError) -> tuple[str, int | None]:
    response = getattr(error, "response", None) or {}
    code = str(response.get("Error", {}).get("Code", ""))
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code, status if isinstance(status, int) else None


def _describe(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


class S3TrialLedger:
    """台帳の保存先の 1 つの物に置いた試行台帳（D37 §5.4）。

    `FileSystemExperimentStore.trial_ledger` に渡すと、その保存の試行台帳の読み
    （`read_trial_ledger`）と追記（`append_trial_ledger`）がこの物に向く（`ExperimentStore` の形は
    変えない）。client は最初に使うときに `client_factory` で 1 回だけ作る（作れなければ読めない
    ものとして扱う）。
    """

    __slots__ = ("_bucket", "_client", "_client_factory", "_key")

    def __init__(
        self,
        *,
        bucket: str,
        client_factory: Callable[[], S3ObjectClient],
        key: str = TRIAL_LEDGER_OBJECT_KEY,
    ) -> None:
        if not isinstance(bucket, str) or not bucket:
            raise KernelValueError("S3TrialLedger.bucket must be a non-empty str")
        if not isinstance(key, str) or not key:
            raise KernelValueError("S3TrialLedger.key must be a non-empty str")
        self._bucket = bucket
        self._key = key
        self._client_factory = client_factory
        self._client: S3ObjectClient | None = None

    @property
    def location(self) -> str:
        """人が読むための物の場所（`s3://<バケット>/<物の名前>`）。"""
        return f"s3://{self._bucket}/{self._key}"

    def _s3(self) -> S3ObjectClient:
        if self._client is None:
            self._client = self._client_factory()
        return self._client

    def _failure(self, kind: TrialLedgerDefect, detail: str) -> TrialLedgerReadFailure:
        return TrialLedgerReadFailure(kind=kind, line_number=None, detail=detail)

    def _get(self) -> tuple[bytes, str] | TrialLedgerReadFailure:
        """物の中身と ETag を読む。読めなければ読込の検査 L0 の理由（D09 §10.12.2）。"""
        try:
            response = self._s3().get_object(Bucket=self._bucket, Key=self._key)
            data = response["Body"].read()
            etag = response.get("ETag")
        except ClientError as exc:
            code, status = _error_code(exc)
            if code in _MISSING_CODES or status == 404:
                return self._failure(
                    TrialLedgerDefect.FILE_MISSING,
                    f"{self.location} does not exist (or its latest version is a delete marker);"
                    " the ledger object is placed by a human at the switch-over and is never"
                    " created by an append. Restore it from the ledger store's earlier version or"
                    " the git history (D37 §5.4.4・§5.4.6、D09 §10.12.2 の L0)",
                )
            return self._failure(
                TrialLedgerDefect.FILE_UNREADABLE,
                f"{self.location} cannot be read: {_describe(exc)}",
            )
        except (BotoCoreError, OSError, KeyError, AttributeError) as exc:
            # 名乗りが作れない（プロファイルが無い等）・届かない・中身の途中で切れた。
            return self._failure(
                TrialLedgerDefect.FILE_UNREADABLE,
                f"{self.location} cannot be read: {_describe(exc)}",
            )
        if not isinstance(data, bytes) or not isinstance(etag, str) or not etag:
            return self._failure(
                TrialLedgerDefect.FILE_UNREADABLE,
                f"{self.location} cannot be read: the response carries no body bytes or no ETag",
            )
        return data, etag

    def read(self) -> TrialLedgerContents | TrialLedgerReadFailure:
        """台帳の物を 1 回読み、読込の検査 L1〜L10 を当てる（ロックは無い。D37 §5.4.2 の表）。"""
        got = self._get()
        if isinstance(got, TrialLedgerReadFailure):
            return got
        return parse_trial_ledger_bytes(got[0])

    def append(self, line: TrialLedgerLine) -> TrialLedgerLine | TrialLedgerAppendRefused:
        """1 行を条件つきの書き込みで台帳の物へ追記する（D37 §5.4.2 の表、D09 §10.12.1）。"""
        if line.digest != ledger_line_digest(line.entry, line.prev):
            raise KernelValueError("the line digest does not match {entry, prev} (D09 §10.12.1)")
        got = self._get()
        if isinstance(got, TrialLedgerReadFailure):
            return TrialLedgerAppendRefused(
                kind=TrialLedgerRefusal.READ_FAILED, read_failure=got, detail=got.detail
            )
        data, etag = got
        contents = parse_trial_ledger_bytes(data)
        if isinstance(contents, TrialLedgerReadFailure):
            return TrialLedgerAppendRefused(
                kind=TrialLedgerRefusal.READ_FAILED, read_failure=contents, detail=contents.detail
            )
        tail = last_digest(contents.lines)
        if tail != line.prev:
            return _tail_changed(tail)
        after = ledger_bytes_with(data, line)
        if isinstance(after, TrialLedgerAppendRefused):
            return after
        try:
            self._s3().put_object(
                Bucket=self._bucket,
                Key=self._key,
                Body=after,
                IfMatch=etag,
            )
        except ClientError as exc:
            code, status = _error_code(exc)
            condition_failed = code in _CONDITION_FAILED_CODES or (
                status in _CONDITION_FAILED_STATUSES
            )
            return self._after_failed_put(line, condition_failed, exc)
        except (BotoCoreError, OSError) as exc:
            return self._after_failed_put(line, False, exc)
        return line

    def _after_failed_put(
        self, line: TrialLedgerLine, condition_failed: bool, error: BaseException
    ) -> TrialLedgerLine | TrialLedgerAppendRefused:
        """書けなかった（か、書けたか分からない）ときに読み直して判定する（D37 §5.4.2 の (5)）。"""
        again = self.read()
        if isinstance(again, TrialLedgerReadFailure):
            return _write_failed(
                f"writing the line failed ({_describe(error)}) and the ledger cannot be read"
                f" again ({again.kind.value}: {again.detail})"
            )
        if any(item.digest == line.digest for item in again.lines):
            # 書けていた（応答が届かなかった・再試行が自分の書き込みの後の 412 に当たった）。
            return line
        tail = last_digest(again.lines)
        if condition_failed and tail != line.prev:
            return _tail_changed(tail)
        return _write_failed(f"writing the line failed: {_describe(error)}")


def _tail_changed(tail: ContentDigest | None) -> TrialLedgerAppendRefused:
    shown = None if tail is None else tail.hex
    return TrialLedgerAppendRefused(
        kind=TrialLedgerRefusal.TAIL_CHANGED,
        read_failure=None,
        detail=(
            f"the last line of the ledger changed after it was read (its digest is {shown});"
            " nothing was written (D37 §5.4.2)"
        ),
    )


def _write_failed(reason: str) -> TrialLedgerAppendRefused:
    return TrialLedgerAppendRefused(
        kind=TrialLedgerRefusal.WRITE_FAILED,
        read_failure=None,
        detail=(
            f"{reason}. The line is not in the ledger now; if a delayed write arrives it is a"
            " valid line on the next read (D37 §5.4.2、D09 §10.12.1 の W3)"
        ),
    )
