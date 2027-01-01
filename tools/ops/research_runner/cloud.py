"""外の仕事の口と AWS の口（D37 §5.1・§5.5・§5.8・§4.6、決定 8〜13、仮置き 15・16・18・27〜29・
61・62）。

Voyager Research Engine（Mac）が AWS の計算機に出す 1 つの仕事（1 仕事 = 1 台）の記録と
状態×出来事表、計算機を起こす・読む・消す口、台数と月の費用の数えを置く。Voyager Research Engine の
本体（`runner`）は、AWS のカードの起動と終了の拾い方だけをここに通す。

- **AWS の口**（仮置き 15・61）: Voyager Research Engine の AWS の呼び出しは EC2 の 3 つの操作
  （`EC2_OPERATIONS`: 起こす・状態を読む・消す）と、保存先の口（`store.S3_OPERATIONS`）と試行台帳の
  読み（`LEDGER_OPERATIONS`）だけ。boto3 の client を `GuardedClient` で包み、一覧の外の操作は
  呼ぶ前に断る（テストで固定）。外のコマンドの許可の一覧（`commands`）に `aws` は足さない。
- **費用の守り**（D37 §4.6 の 2・3）: 計算機を起こすのは `plan_launch` が「台数（3 台）・審査
  （1 本）・月の費用（50 ドル。実行中の仕事の残りの予約つき）」の検査を通したときだけ。
- **外の仕事の記録**（仮置き 62）: `runs/runner/state/cloud/jobs/<仕事の識別子>.json`。カードの
  状態のファイルと全体の状態のファイルには項目を足さない。
- **状態×出来事表**（D37 §5.8。必須表）: `TRANSITIONS`。表の「—」の組は `Effect.INVALID`
  （ツールの失敗として記録し、状態は変えない）。
- **取り残しの検査**（D37 §5.6・§7、仮置き 28。実装 PR 7）: `find_strays` が目印の計算機の一覧と
  仕事の記録を突き合わせる（記録にあり終わった・捨てた仕事の計算機は消す、記録に無いものは知らせ
  だけ）。
- **月の費用の数え**（仮置き 29）: `month_spend`。月の上限の判定（`plan_launch`）と週の要約の
  月の費用の行（実装 PR 7）が同じ数えを使う。

成績を読まない（読むのは終了コード・時間の上限で消したか・食い違いの種類・印の有無だけ）。
macOS の前提を入れない（D37 §11 の 1）。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Final, Protocol

from tools.cloud.compute_agent.agent import (
    BUCKET_TAG,
    CHARTS_WINDOW_SECONDS,
    FAILURE_INCOMPLETE_RUN,
    FAILURE_UNSUPPORTED_FILE,
    PREPARE_SECONDS,
    SHUTDOWN_MARGIN_SECONDS,
    STATUS_FAILED,
    STATUS_OK,
    UPLOAD_SECONDS,
)
from tools.cloud.compute_agent.job import JOB_ID
from tools.cloud.one_job import PROJECT_TAG, ROOT_DEVICE, client_token
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.compute import AwsSettings, Prices
from tools.ops.research_runner.state import format_time, parse_time, write_json

__all__ = [
    "DONE_STATUS_FAILED",
    "DONE_STATUS_OK",
    "DONE_STATUS_UNKNOWN",
    "EC2_OPERATIONS",
    "LEDGER_OPERATIONS",
    "LOST_GRACE",
    "REGION",
    "TRANSITIONS",
    "UNREACHABLE_LIMIT",
    "CloudUnavailable",
    "DoneMarks",
    "Ec2Machines",
    "Effect",
    "GuardedClient",
    "JobEvent",
    "JobRecord",
    "JobState",
    "JobStore",
    "LaunchPlan",
    "LaunchRefused",
    "LaunchRequest",
    "LedgerSource",
    "Machine",
    "Machines",
    "MonthSpend",
    "S3LedgerSource",
    "Strays",
    "Transition",
    "UnreachableClock",
    "find_strays",
    "job_cost",
    "job_id_for",
    "month_of",
    "month_spend",
    "marks_of",
    "parse_done",
    "plan_launch",
    "run_instances_request",
    "transition",
    "window_cost",
    "window_seconds",
]

REGION: Final = "ap-northeast-1"
#: Voyager Research Engine が呼ぶ EC2 の操作（D37 の仮置き 61。起こす・状態を読む・消す）。
EC2_OPERATIONS: Final = frozenset({"run_instances", "describe_instances", "terminate_instances"})
#: Voyager Research Engine が試行台帳の保存先に呼ぶ操作（読むだけ。D37 §5.4.3 の 1、仮置き 50）。
LEDGER_OPERATIONS: Final = frozenset({"head_object", "get_object"})
#: S3・EC2 に届かないとき「変化なし」で待つ長さ（D37 の仮置き 19）。
UNREACHABLE_LIMIT: Final = timedelta(hours=6)
#: 起こしてから「準備 1 時間 ＋ 10 分」を過ぎても `started.json` が無ければ消す（D37 §5.8 の e13）。
LOST_GRACE: Final = timedelta(seconds=PREPARE_SECONDS + SHUTDOWN_MARGIN_SECONDS)
#: 起こす呼び出しの失敗が続いたら止める長さ（D37 §5.6 の「1 時間続けば止めて問う」）。
LAUNCH_RETRY_LIMIT: Final = timedelta(hours=1)
#: 月の時間（ディスクの月の単価を 1 時間の単価に直す。730 時間 = 365 × 24 ÷ 12）。
_HOURS_PER_MONTH: Final = 730.0
#: 生きている計算機の状態（D37 の仮置き 18。起動中・稼働中）。
_ALIVE_STATES: Final = frozenset({"pending", "running"})
#: 消す対象の状態（終わっていない計算機）。
_LIVE_STATES: Final = frozenset({"pending", "running", "stopping", "stopped"})
#: 起こす権限が外された（AWS の予算の動作。D37 §5.6 の `CLOUD_BUDGET` の 2 行目）を表す応答。
_DENIED_CODES: Final = frozenset({"UnauthorizedOperation", "AccessDenied", "AccessDeniedException"})
#: 届かない・AWS の側の一時の失敗。
_TRANSIENT_STATUS: Final = frozenset({500, 502, 503, 504})
#: `done.json` の `status`（計算機の係の結末。D37 §5.2.1 の 16）。計算機の係（PR #324）は必ず
#: どちらかを書く。
DONE_STATUS_FAILED: Final = STATUS_FAILED
DONE_STATUS_OK: Final = STATUS_OK
#: `done.json` の前に計算機が消え、反映はすべて済んでいたが、結果を決められない仕事の記録の
#: `status`（計算機の係は書かない。結果を採らずに止めて問う。D37 §5.3.3 の 2027-01-01 の注記）。
DONE_STATUS_UNKNOWN: Final = "unknown"
_DONE_STATUSES: Final = frozenset({STATUS_OK, STATUS_FAILED})
#: `done.json` の `failures[].kind` のうち、Voyager Research Engine が名前のまま問いの文に出す種類。
#: ほかの値は `other` と書く（場所と説明は読まない。成績を含まない形に保つ）。
_FAILURE_KINDS: Final = frozenset({FAILURE_INCOMPLETE_RUN, FAILURE_UNSUPPORTED_FILE})
_FAILURE_OTHER: Final = "other"


class CloudUnavailable(ToolFailure):
    """AWS（EC2・試行台帳の保存先）に届かない・読めない（D37 §5.3.5・仮置き 19。6 時間まで
    待つ）。"""


class LaunchRefused(Exception):
    """計算機を起こす呼び出しが断られた（空きが無い・上限・権限）。`denied` は権限の拒否
    （予算の動作で外された。`CLOUD_BUDGET`）。"""

    def __init__(self, message: str, *, denied: bool) -> None:
        super().__init__(message)
        self.denied = denied


# --- AWS の口 ---------------------------------------------------------------------------------


class GuardedClient:
    """boto3 の client を包み、許した操作だけを通す（D37 の仮置き 61）。

    許していない操作の名前を引くと、呼ぶ前に `PermissionError`（Voyager Research Engine の誤り。
    費用を発生させない）。
    """

    __slots__ = ("_allowed", "_client")

    def __init__(self, client: Any, allowed: Iterable[str]) -> None:
        self._client = client
        self._allowed = frozenset(allowed)

    def __getattr__(self, name: str) -> Any:
        if name not in self._allowed:
            raise PermissionError(f"AWS の口で許していない操作: {name}")
        return getattr(self._client, name)


@dataclass(frozen=True, slots=True)
class Machine:
    instance_id: str
    state: str
    #: 目印の仕事の識別子（タグ `OdysseyJobId`。無ければ `None`。取り残しの検査が使う）。
    job_id: str | None = None

    @property
    def alive(self) -> bool:
        return self.state in _ALIVE_STATES

    @property
    def live(self) -> bool:
        return self.state in _LIVE_STATES


@dataclass(frozen=True, slots=True)
class LaunchRequest:
    """計算機 1 台を起こす要求（仕事ごとの値だけ。型・像・網・役割は起動の型板が固定する）。"""

    job_id: str
    commit: str
    research_bucket: str
    disk_gib: int
    launch_template: str


class Machines(Protocol):
    """計算機の口（実物は `Ec2Machines`。テストは偽物）。"""

    def launch(self, request: LaunchRequest) -> str:
        """1 台を起こし、計算機の識別子を返す。断られたら `LaunchRefused`、届かなければ
        `CloudUnavailable`。同じ仕事の識別子の再度の呼び出しは同じ計算機を返す（重複よけ）。"""
        ...

    def find(self, job_id: str) -> tuple[Machine, ...]:
        """その仕事の目印の計算機（消えたものを含む）。届かなければ `CloudUnavailable`。"""
        ...

    def terminate(self, instance_ids: Iterable[str]) -> None:
        """消す（目印の計算機だけ。権限が目印で限る）。届かなければ `CloudUnavailable`。"""
        ...

    def tagged(self) -> tuple[Machine, ...]:
        """目印（`Project`）のある、終わっていない計算機すべて（仕事の識別子のタグつき。取り残しの
        検査。D37 の仮置き 28）。届かなければ `CloudUnavailable`。"""
        ...


def run_instances_request(request: LaunchRequest) -> dict[str, Any]:
    """計算機を 1 台起こす要求（手で 1 本出すツール `tools.cloud.one_job` と同じ目印・
    ディスク）。"""
    tags = [
        {"Key": PROJECT_TAG[0], "Value": PROJECT_TAG[1]},
        {"Key": "OdysseyJobId", "Value": request.job_id},
        {"Key": "OdysseyJobKind", "Value": "job"},
        {"Key": "OdysseyCommit", "Value": request.commit},
        {"Key": BUCKET_TAG, "Value": request.research_bucket},
    ]
    return {
        "LaunchTemplate": {"LaunchTemplateName": request.launch_template, "Version": "$Default"},
        "MinCount": 1,
        "MaxCount": 1,
        "ClientToken": client_token(request.job_id),
        "BlockDeviceMappings": [
            {
                "DeviceName": ROOT_DEVICE,
                "Ebs": {
                    "VolumeSize": request.disk_gib,
                    "VolumeType": "gp3",
                    "DeleteOnTermination": True,
                    "Encrypted": True,
                },
            }
        ],
        "TagSpecifications": [
            {"ResourceType": "instance", "Tags": tags},
            {"ResourceType": "volume", "Tags": [{"Key": PROJECT_TAG[0], "Value": PROJECT_TAG[1]}]},
        ],
    }


def _code(error: BaseException) -> tuple[str, int | None]:
    response = getattr(error, "response", None) or {}
    code = str(response.get("Error", {}).get("Code", ""))
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code, status if isinstance(status, int) else None


def _transient(error: BaseException) -> bool:
    code, status = _code(error)
    return status in _TRANSIENT_STATUS or code in {"RequestLimitExceeded", "Throttling"}


@dataclass
class Ec2Machines:
    """EC2 の実物（boto3。名乗りは Voyager Research Engine 専用の利用者のプロファイル。D37 §4.4、
    決定 18）。

    client は最初に呼ぶときに 1 回だけ作る（作るだけでは AWS を呼ばない）。
    """

    client_factory: Callable[[], Any]
    _client: GuardedClient | None = field(default=None, repr=False)

    @classmethod
    def for_profile(cls, profile: str | None) -> Ec2Machines:
        def factory() -> Any:
            import boto3
            from botocore.config import Config

            session = boto3.session.Session(profile_name=profile, region_name=REGION)
            return session.client(
                "ec2",
                region_name=REGION,
                config=Config(
                    retries={"mode": "standard", "max_attempts": 3},
                    connect_timeout=10,
                    read_timeout=60,
                ),
            )

        return cls(client_factory=factory)

    @property
    def client(self) -> GuardedClient:
        if self._client is None:
            self._client = GuardedClient(self.client_factory(), EC2_OPERATIONS)
        return self._client

    def launch(self, request: LaunchRequest) -> str:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self.client.run_instances(**run_instances_request(request))
        except ClientError as exc:
            code, _ = _code(exc)
            if _transient(exc):
                raise CloudUnavailable(f"run_instances: {code}") from exc
            raise LaunchRefused(f"run_instances: {code}", denied=code in _DENIED_CODES) from exc
        except BotoCoreError as exc:
            raise CloudUnavailable(f"run_instances: {type(exc).__name__}") from exc
        instances = response.get("Instances") or []
        if len(instances) != 1:
            raise LaunchRefused(f"起こした計算機の数が 1 でない（{len(instances)}）", denied=False)
        return str(instances[0]["InstanceId"])

    def find(self, job_id: str) -> tuple[Machine, ...]:
        return self._describe(
            [
                {"Name": f"tag:{PROJECT_TAG[0]}", "Values": [PROJECT_TAG[1]]},
                {"Name": "tag:OdysseyJobId", "Values": [job_id]},
            ]
        )

    def tagged(self) -> tuple[Machine, ...]:
        return self._describe(
            [
                {"Name": f"tag:{PROJECT_TAG[0]}", "Values": [PROJECT_TAG[1]]},
                {"Name": "instance-state-name", "Values": sorted(_LIVE_STATES)},
            ]
        )

    def _describe(self, filters: list[dict[str, Any]]) -> tuple[Machine, ...]:
        from botocore.exceptions import BotoCoreError, ClientError

        found: list[Machine] = []
        token: str | None = None
        while True:
            request: dict[str, Any] = {"Filters": filters}
            if token is not None:
                request["NextToken"] = token
            try:
                response = self.client.describe_instances(**request)
            except (ClientError, BotoCoreError) as exc:
                raise CloudUnavailable(f"describe_instances: {_code(exc)[0]}") from exc
            for reservation in response.get("Reservations", []) or []:
                for instance in reservation.get("Instances", []) or []:
                    tags = {
                        str(tag.get("Key")): str(tag.get("Value"))
                        for tag in instance.get("Tags", []) or []
                    }
                    found.append(
                        Machine(
                            instance_id=str(instance["InstanceId"]),
                            state=str((instance.get("State") or {}).get("Name", "")),
                            job_id=tags.get("OdysseyJobId"),
                        )
                    )
            token = response.get("NextToken")
            if not token:
                break
        return tuple(sorted(found, key=lambda item: item.instance_id))

    def terminate(self, instance_ids: Iterable[str]) -> None:
        from botocore.exceptions import BotoCoreError, ClientError

        ids = sorted(set(instance_ids))
        if not ids:
            return
        try:
            self.client.terminate_instances(InstanceIds=ids)
        except (ClientError, BotoCoreError) as exc:
            raise CloudUnavailable(f"terminate_instances: {_code(exc)[0]}") from exc


class LedgerSource(Protocol):
    """試行台帳の保存先（S3）の正本を読む口（D37 §5.4.3。書かない）。"""

    def etag(self) -> str | None:
        """物の ETag（無ければ `None`）。届かなければ `CloudUnavailable`。"""
        ...

    def read(self) -> tuple[bytes, str] | None:
        """中身と ETag（無ければ `None`）。届かなければ `CloudUnavailable`。"""
        ...


@dataclass
class S3LedgerSource:
    """試行台帳の保存先の 1 つの物を読む実物（`head_object`・`get_object` だけ）。"""

    bucket: str
    key: str
    client_factory: Callable[[], Any]
    _client: GuardedClient | None = field(default=None, repr=False)

    @classmethod
    def for_declaration(cls, bucket: str, profile: str | None) -> S3LedgerSource:
        from odyssey_fx.evaluation.adapters.s3_trial_ledger import (
            TRIAL_LEDGER_OBJECT_KEY,
            s3_client,
        )

        return cls(
            bucket=bucket,
            key=TRIAL_LEDGER_OBJECT_KEY,
            client_factory=lambda: s3_client(profile=profile),
        )

    @property
    def client(self) -> GuardedClient:
        if self._client is None:
            self._client = GuardedClient(self.client_factory(), LEDGER_OPERATIONS)
        return self._client

    def etag(self) -> str | None:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self.client.head_object(Bucket=self.bucket, Key=self.key)
        except ClientError as exc:
            code, status = _code(exc)
            if code in {"404", "NoSuchKey", "NotFound"} or status == 404:
                return None
            raise CloudUnavailable(f"台帳の head_object: {code}") from exc
        except BotoCoreError as exc:
            raise CloudUnavailable(f"台帳の head_object: {type(exc).__name__}") from exc
        return str(response.get("ETag", ""))

    def read(self) -> tuple[bytes, str] | None:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self.client.get_object(Bucket=self.bucket, Key=self.key)
            return bytes(response["Body"].read()), str(response.get("ETag", ""))
        except ClientError as exc:
            code, status = _code(exc)
            if code in {"404", "NoSuchKey", "NotFound"} or status == 404:
                return None
            raise CloudUnavailable(f"台帳の get_object: {code}") from exc
        except BotoCoreError as exc:
            raise CloudUnavailable(f"台帳の get_object: {type(exc).__name__}") from exc


# --- 外の仕事の状態×出来事表（D37 §5.8） ------------------------------------------------------


class JobState(Enum):
    """外の仕事（計算機 1 台）の状態（D37 §5.8）。"""

    J0 = "J0 起こす前（起動の印だけ）"
    J1 = "J1 起こした（started.json 待ち）"
    J2 = "J2 実行中"
    J3 = "J3 反映し終わり（done.json あり）"
    J4 = "J4 失われた"
    J5 = "J5 拾い終わり"


class JobEvent(Enum):
    """外の仕事の出来事（D37 §5.8 の e1〜e13）。"""

    E1 = "e1 起こす呼び出しが成功"
    E2 = "e2 起こす呼び出しが失敗"
    E3 = "e3 起こした直後に止まった（再起動の照合）"
    E4 = "e4 started.json が届いた"
    E5 = "e5 done.json が届いた（コマンドが終わった）"
    E6 = "e6 done.json が届いた（時間の上限で消した）"
    E7 = "e7 計算機が消えた・止まった（done.json 無し）"
    E8 = "e8 done.json と終了の印を読み終えた"
    E9 = "e9 J4 の扱い"
    E10 = "e10 カードを終える"
    E11 = "e11 S3・EC2 が読めない"
    E12 = "e12 費用の上限に達した"
    E13 = "e13 準備 1 時間 ＋ 10 分を過ぎても started.json が無い"


class Effect(Enum):
    """遷移で Voyager Research Engine がすること。"""

    NONE = "何もしない（変化なし）"
    RETRY_LAUNCH = "次の 1 歩で起こし直す（1 時間で TOOL_FAILURE。権限の拒否は CLOUD_BUDGET）"
    RECONCILE = "目印と重複よけの値で探す（あれば J1、無ければ起こし直す）"
    ADOPT = "起こした計算機を記録する"
    RESULT = "done.json を読む（Voyager Research Engine の終了の拾い方へ）"
    TIMED_OUT = "done.json を読み、時間の上限で消した run の失敗（RUN_FAILED）にする"
    LOST = "失われた（e9 で扱う）"
    LOST_DECIDE = "開始の行があれば RUN_FAILED、無ければ TOOL_FAILURE（1 回やり直し）"
    TERMINATE = "計算機を消す"
    END = "終わりの処理（起こさない・消した・読んだ）"
    WAIT_UNREACHABLE = "6 時間まで変化なし、超えたら TOOL_FAILURE"
    INVALID = "起きない組（ツールの失敗として記録し、状態は変えない）"


@dataclass(frozen=True, slots=True)
class Transition:
    #: 次の状態（`None` は変えない）。
    to: JobState | None
    effect: Effect


_S = JobState
_E = JobEvent
_X = Effect

#: 外の仕事の状態×出来事表（D37 §5.8。行 = 出来事、列 = 状態 J0〜J4。J5 は終端で出来事を受けない）。
TRANSITIONS: Final[Mapping[tuple[JobState, JobEvent], Transition]] = {
    (_S.J0, _E.E1): Transition(_S.J1, _X.ADOPT),
    (_S.J0, _E.E2): Transition(None, _X.RETRY_LAUNCH),
    (_S.J0, _E.E3): Transition(None, _X.RECONCILE),
    (_S.J1, _E.E3): Transition(None, _X.NONE),
    (_S.J2, _E.E3): Transition(None, _X.NONE),
    (_S.J3, _E.E3): Transition(None, _X.NONE),
    (_S.J4, _E.E3): Transition(None, _X.NONE),
    (_S.J1, _E.E4): Transition(_S.J2, _X.NONE),
    (_S.J1, _E.E5): Transition(_S.J3, _X.RESULT),
    (_S.J2, _E.E5): Transition(_S.J3, _X.RESULT),
    (_S.J1, _E.E6): Transition(_S.J3, _X.TIMED_OUT),
    (_S.J2, _E.E6): Transition(_S.J3, _X.TIMED_OUT),
    (_S.J1, _E.E7): Transition(_S.J4, _X.LOST),
    (_S.J2, _E.E7): Transition(_S.J4, _X.LOST),
    (_S.J3, _E.E7): Transition(None, _X.NONE),
    (_S.J3, _E.E8): Transition(_S.J5, _X.END),
    (_S.J4, _E.E9): Transition(_S.J5, _X.LOST_DECIDE),
    (_S.J0, _E.E10): Transition(_S.J5, _X.END),
    (_S.J1, _E.E10): Transition(_S.J5, _X.TERMINATE),
    (_S.J2, _E.E10): Transition(_S.J5, _X.TERMINATE),
    (_S.J3, _E.E10): Transition(_S.J5, _X.END),
    (_S.J4, _E.E10): Transition(_S.J5, _X.END),
    (_S.J0, _E.E11): Transition(None, _X.NONE),
    (_S.J1, _E.E11): Transition(None, _X.WAIT_UNREACHABLE),
    (_S.J2, _E.E11): Transition(None, _X.WAIT_UNREACHABLE),
    (_S.J3, _E.E11): Transition(None, _X.WAIT_UNREACHABLE),
    (_S.J4, _E.E11): Transition(None, _X.WAIT_UNREACHABLE),
    (_S.J0, _E.E12): Transition(None, _X.NONE),
    (_S.J1, _E.E12): Transition(None, _X.NONE),
    (_S.J2, _E.E12): Transition(None, _X.NONE),
    (_S.J3, _E.E12): Transition(None, _X.NONE),
    (_S.J4, _E.E12): Transition(None, _X.NONE),
    (_S.J1, _E.E13): Transition(_S.J4, _X.TERMINATE),
}


def transition(state: JobState, event: JobEvent) -> Transition:
    """表の 1 マス。表に無い組（「—」と終端の J5）は `INVALID`（状態を変えない）。"""
    return TRANSITIONS.get((state, event), Transition(None, Effect.INVALID))


# --- 外の仕事の記録（runs/runner/state/cloud/jobs/） -------------------------------------------


def job_id_for(card_id: str, kind: str, version: int, attempt: int) -> str:
    """仕事の識別子 `<カード>-<処理>-v<版>-a<試みの番号>`（D37 の仮置き 16）。"""
    job_id = f"{card_id}-{kind}-v{version}-a{attempt}"
    if not JOB_ID.fullmatch(job_id):
        raise ValueError(f"仕事の識別子の形が違う: {job_id!r}")
    return job_id


def window_seconds(time_limit_seconds: int) -> int:
    """計算機の枠の長さ（準備 1 時間 ＋ コマンドの上限 ＋ 図の段 30 分 ＋ 上げ込み 1 時間 ＋
    10 分。D37 の仮置き 27。電源を切る予約の最も遅い時刻までの長さ）。図の段は止めたが、枠の
    長さの 30 分は変えない（D41 の仮置き 20）。"""
    return (
        PREPARE_SECONDS
        + time_limit_seconds
        + CHARTS_WINDOW_SECONDS
        + UPLOAD_SECONDS
        + SHUTDOWN_MARGIN_SECONDS
    )


def month_of(moment: datetime) -> str:
    """費用を数える月（UTC。AWS の請求の月と同じ。月をまたぐ仕事は起動した月。仮置き 29）。"""
    return format_time(moment)[:7]


@dataclass(slots=True)
class JobRecord:
    """外の仕事 1 つの記録（成績を持たない）。"""

    job_id: str
    card_id: str
    #: 処理の種類（`run`・`reproduce`・`review`・`report`）。
    kind: str
    version: int
    attempt: int
    state: str = JobState.J0.name
    created_at: str = ""
    #: 計算機が取り出すコミット（起こす前の印を書いたときの `origin/main`。仕事の書式と同じ）。
    commit: str = ""
    #: 起こす呼び出しが初めて断られた・届かなかった時刻（e2。1 時間で止める）。
    launch_failing_since: str | None = None
    #: 最後に起こす呼び出しをした時刻（再起動の照合 e3 で引き取る計算機の起動時刻。Codex 6 巡目）。
    launch_requested_at: str | None = None
    instance_id: str | None = None
    launched_at: str | None = None
    #: 枠の終わり（電源を切る予約の最も遅い時刻。費用の予約の終わり）。
    deadline_at: str | None = None
    #: 消えたと見た・反映し終わりを読んだ時刻（費用の数えの終わり）。
    ended_at: str | None = None
    time_limit_seconds: int = 0
    estimate_seconds: int = 0
    disk_gib: int = 0
    #: 仕事の書式の引数と取ってくる run の識別子（書式を置く前に止まったとき、同じ書式を
    #: 置き直すため。Codex 3 巡目の指摘）。
    argv: list[str] = field(default_factory=list)
    runs: list[str] = field(default_factory=list)
    #: 起こす前の S3 の台帳の、この実験の名前と版の開始の行の数（e9 の判定）。
    start_rows_before: int | None = None
    #: カードを終える（e10）の途中（計算機を消すまで）。
    ending: bool = False
    #: 結果（終了コード（`done.json` に無ければ `None`）・時間の上限で消したか・食い違いの種類。
    #: 成績は持たない）。
    exit_code: int | None = None
    timed_out: bool = False
    conflicts: list[str] = field(default_factory=list)
    #: 計算機の係の結末（`done.json` の `status`。`ok`・`failed`）と、上げきれなかった物の種類
    #: （`failures[].kind` の重なりなしの並び。場所と説明は持たない。D37 §5.2.1 の 16）。
    status: str | None = None
    failures: list[str] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        """計算機の係が失敗として終わった（`status` が `failed`。終了コードが 0 でも失敗）か、
        反映は済んだが結果を決められない（`unknown`）。"""
        return self.status in {DONE_STATUS_FAILED, DONE_STATUS_UNKNOWN}

    #: 失われた・止めた理由の短い文。
    note: str = ""

    @property
    def state_enum(self) -> JobState:
        return JobState[self.state]

    @property
    def active(self) -> bool:
        """計算機の台数に数える（起こす前の印〜実行中）。"""
        return self.state in {JobState.J0.name, JobState.J1.name, JobState.J2.name}

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> JobRecord:
        return cls(**{item.name: data[item.name] for item in fields(cls) if item.name in data})


@dataclass(frozen=True, slots=True)
class DoneMarks:
    """`done.json` のうち Voyager Research Engine が読む項目（D37 §5.2.1 の「実行器が読む項目」の
    表）。

    読むのは `status`・`failures[].kind`・`exit_code`・`timed_out`・`conflicts[].kind` だけ。
    `s3_trial_ledger`（台帳の前後の比べ。記録だけ）・`incomplete_runs`・`charts_exit_code`・
    `reflected` などは読まない。成績は入っていない。
    """

    status: str
    failures: tuple[str, ...]
    #: 終了コード（無い・整数でなければ `None`）。
    exit_code: int | None
    timed_out: bool
    conflicts: tuple[str, ...]


def parse_done(raw: bytes, job_id: str) -> DoneMarks:
    """`done.json` の中身を読む。読めない・対応表でない・`status` が無いか知らない値なら
    `ToolFailure`（読めない印はツールの失敗。その版の失敗と取り違えない。D37 §5.2.1）。

    計算機の係（PR #324）は `status` を必ず書くので、`status` の無い古い書式は受け付けない。
    `exit_code` が無いか整数でなければ `None` のまま返す。ふつうの終わりの読み方は `None` を 1 と
    みなし（D37 §5.8.1 の表）、「1 回目の再現の結果を採って続ける」の検査は「確かめられない」として
    当てない（D37 §5.3.8 (9) の仮置き 6）。`failures` の種類は名前の分かる 2 つ
    （`incomplete_run`・`unsupported_file`）のほかは `other` にまとめる（場所と説明は読まない）。
    """
    name = f"jobs/{job_id}/done.json"
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ToolFailure(f"{name} を読めない: {exc}") from exc
    if not isinstance(payload, dict):
        raise ToolFailure(f"{name} が対応表でない")
    return marks_of(payload, name)


def marks_of(payload: Mapping[str, Any], name: str) -> DoneMarks:
    """`done.json` と同じ名前の項目の対応表を読む（`done.json` と、反映の計画の `result`）。"""
    status = payload.get("status")
    if status not in _DONE_STATUSES:
        raise ToolFailure(f"{name} の status が無いか知らない値（ok・failed のどちらでもない）")
    code = payload.get("exit_code")
    items = payload.get("failures")
    failures = sorted(
        {
            (str(item["kind"]) if item.get("kind") in _FAILURE_KINDS else _FAILURE_OTHER)
            for item in (items if isinstance(items, list) else [])
            if isinstance(item, dict)
        }
    )
    conflicts = sorted(
        {
            str(item.get("kind"))
            for item in payload.get("conflicts") or []
            if isinstance(item, dict) and item.get("kind")
        }
    )
    return DoneMarks(
        status=str(status),
        failures=tuple(failures),
        exit_code=code if isinstance(code, int) and not isinstance(code, bool) else None,
        timed_out=payload.get("timed_out") is True,
        conflicts=tuple(conflicts),
    )


@dataclass(frozen=True, slots=True)
class JobStore:
    """`runs/runner/state/cloud/jobs/` の読み書き。"""

    root: Path

    def _path(self, job_id: str) -> Path:
        return self.root / "jobs" / f"{job_id}.json"

    def load(self, job_id: str) -> JobRecord | None:
        path = self._path(job_id)
        if not path.is_file():
            return None
        try:
            return JobRecord.from_json(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError) as exc:
            raise ToolFailure(f"{path} を読めない: {exc}") from exc

    def save(self, record: JobRecord) -> None:
        write_json(self._path(record.job_id), record.to_json())

    def all(self) -> list[JobRecord]:
        folder = self.root / "jobs"
        if not folder.is_dir():
            return []
        found: list[JobRecord] = []
        for path in sorted(folder.glob("*.json")):
            record = self.load(path.stem)
            if record is not None:
                found.append(record)
        return found

    def of_card(self, card_id: str) -> list[JobRecord]:
        return [record for record in self.all() if record.card_id == card_id]


# --- 台数と月の費用（D37 §4.6 の 2・3、仮置き 29） -----------------------------------------------


def _hourly(prices: Prices, disk_gib: int) -> float:
    return (
        prices.instance_hour
        + prices.public_ip_hour
        + disk_gib * prices.disk_gb_month / (_HOURS_PER_MONTH)
    )


def window_cost(time_limit_seconds: int, disk_gib: int, prices: Prices) -> float:
    """起こす仕事 1 つの枠の見込み（ドル。枠の長さ × 1 時間の単価）。

    起こす前の月の費用の検査（`plan_launch`）と、取り出しの振り分けの予算の空きの見込み（D40
    §3.1.2 の b）が同じ式を使う。
    """
    return window_seconds(time_limit_seconds) / 3600 * _hourly(prices, disk_gib)


def job_cost(record: JobRecord, now: datetime, prices: Prices) -> tuple[float, float]:
    """仕事 1 つの（使った分、実行中なら枠の終わりまでの残りの予約）のドル。"""
    if record.launched_at is None:
        return 0.0, 0.0
    start = parse_time(record.launched_at)
    end = parse_time(record.ended_at) if record.ended_at else now
    hourly = _hourly(prices, record.disk_gib)
    used = max(0.0, (end - start).total_seconds()) / 3600 * hourly
    reserved = 0.0
    if record.ended_at is None and record.deadline_at is not None:
        left = (parse_time(record.deadline_at) - now).total_seconds()
        reserved = max(0.0, left) / 3600 * hourly
    return used, reserved


@dataclass(frozen=True, slots=True)
class MonthSpend:
    """1 か月の費用の数え（ドル。仮置き 29）。合計は `total`（起こす仕事の見込みは含まない）。"""

    month: str
    #: 終わった仕事と実行中の仕事のいままでの分。
    used: float
    #: 実行中の仕事の、枠の終わりまでの残りの予約。
    reserved: float
    #: 研究の保存先の保管などの月の見込み（設定の `storage_month`）。
    storage: float

    @property
    def total(self) -> float:
        return self.used + self.reserved + self.storage


def month_spend(
    records: Iterable[JobRecord], *, month: str, now: datetime, prices: Prices
) -> MonthSpend:
    """その月（UTC。起こした月に数える）の費用の数え（D37 §4.6 の 3、仮置き 29。月の上限の判定と
    週の要約の月の費用の行が同じ数えを使う）。"""
    used = reserved = 0.0
    for record in records:
        if record.launched_at is None or month_of(parse_time(record.launched_at)) != month:
            continue
        spent, left = job_cost(record, now, prices)
        used += spent
        reserved += left
    return MonthSpend(month=month, used=used, reserved=reserved, storage=prices.storage_month)


#: 取り残しの検査で、記録にあれば消す仕事の状態（終わった・捨てた。D37 の仮置き 28）。
_FINISHED_JOB_STATES: Final = frozenset({JobState.J3.name, JobState.J4.name, JobState.J5.name})


@dataclass(frozen=True, slots=True)
class Strays:
    """取り残しの検査の結果（D37 §5.6・§7、仮置き 28）。"""

    #: Voyager Research Engine の記録にあり、仕事が終わったか捨てた（J3〜J5）のに、
    #: まだ終わっていない計算機。消す。
    finished: tuple[Machine, ...] = ()
    #: Voyager Research Engine の記録に無い目印の計算機（仕事の識別子のタグが無い・記録に無い）。
    #: 消さずに知らせる。
    unknown: tuple[Machine, ...] = ()


def find_strays(machines: Iterable[Machine], records: Iterable[JobRecord]) -> Strays:
    """目印の計算機の一覧と仕事の記録を突き合わせる。記録にあって起こす前〜実行中（J0〜J2）の
    計算機は、いまの拾い方（`_cloud_observe`・e3）に任せて何もしない。"""
    states = {record.job_id: record.state for record in records}
    finished: list[Machine] = []
    unknown: list[Machine] = []
    for machine in machines:
        if not machine.live:
            continue
        state = states.get(machine.job_id) if machine.job_id is not None else None
        if state is None:
            unknown.append(machine)
        elif state in _FINISHED_JOB_STATES:
            finished.append(machine)
    return Strays(finished=tuple(finished), unknown=tuple(unknown))


@dataclass(frozen=True, slots=True)
class LaunchPlan:
    allowed: bool
    #: 断る理由（`machines`・`reviews`・`budget`）。
    blocked_by: str | None = None
    #: 今月の数え（使った分 ＋ 残りの予約 ＋ 起こす仕事の見込み ＋ 保存先の見込み。ドル）。
    month_total: float = 0.0


def plan_launch(
    records: Iterable[JobRecord],
    *,
    kind: str,
    disk_gib: int,
    time_limit_seconds: int,
    now: datetime,
    settings: AwsSettings,
) -> LaunchPlan:
    """起こしてよいか（台数 → 審査の本数 → 月の費用の順。D37 §4.6 の 2・3、仮置き 45）。"""
    items = list(records)
    active = [record for record in items if record.active]
    if len(active) >= settings.max_machines:
        return LaunchPlan(False, "machines")
    if kind == "review" and sum(1 for r in active if r.kind == "review") >= settings.max_reviews:
        return LaunchPlan(False, "reviews")
    total = month_spend(items, month=month_of(now), now=now, prices=settings.prices).total
    total += window_cost(time_limit_seconds, disk_gib, settings.prices)
    if total > settings.monthly_budget_usd:
        return LaunchPlan(False, "budget", total)
    return LaunchPlan(True, None, total)


# --- S3・EC2 に届かない間の時計（D37 §5.3.5、仮置き 19） ----------------------------------------


@dataclass(frozen=True, slots=True)
class UnreachableClock:
    """カードごとの「届かなくなった時刻」（`runs/runner/state/cloud/unreachable.json`）。"""

    root: Path

    @property
    def path(self) -> Path:
        return self.root / "unreachable.json"

    def _load(self) -> dict[str, str]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}

    def note(self, key: str, now: datetime) -> timedelta:
        """届かないことを記録し、届かなくなってからの長さを返す。"""
        data = self._load()
        since = data.setdefault(key, format_time(now))
        write_json(self.path, data)
        return now - parse_time(since)

    def clear(self, key: str) -> None:
        data = self._load()
        if data.pop(key, None) is not None:
            write_json(self.path, data)
