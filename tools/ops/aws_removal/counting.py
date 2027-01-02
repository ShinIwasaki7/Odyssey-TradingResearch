"""残りを数える命令の文と、人間が保存した出力の読み取り（D71 §3.11.4 の 3）。**AWS を呼ばない。**

命令が失敗すると、出力のファイルは空になる。空・無い・形が違う出力は、0 と読まずに「確かめられない」
とする（`docs/pr_review_policy.md` §6.3 の基準2）。
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any, Final

from tools.ops.aws_removal.resources import (
    INSIDE,
    LISTED,
    MIGRATOR_USER,
    PROBE_OPERATOR,
    REGION,
    RUNNER_USER,
    S3_ENDPOINT,
    STACK,
    Found,
)

__all__ = ["CLOUDSHELL_ROOT", "Counted", "count_commands", "load"]

#: 管理者の AWS CloudShell の中で、出力を保存するフォルダ。
CLOUDSHELL_ROOT: Final = "~/odyssey_aws_removal"

_CALLER: Final = "caller"
_KEYS: Final = {RUNNER_USER: "keys_runner", MIGRATOR_USER: "keys_migrator"}
_STACK_RESOURCES: Final = "stack_resources"
_PROJECT: Final = 'Project:Tags[?Key==`"Project"`]|[0].Value'

#: 種類 → (保存するファイルの名前, `aws` の命令, `--query`)。口座にある物を、絞らずに全部出す。
_LISTS: Final[dict[str, tuple[str, str, str]]] = {
    "instance": (
        "instances",
        "ec2 describe-instances",
        f'Reservations[].Instances[]|[?State.Name!=`"terminated"`].{{Id:InstanceId,{_PROJECT}}}',
    ),
    "volume": ("volumes", "ec2 describe-volumes", f"Volumes[].{{Id:VolumeId,{_PROJECT}}}"),
    "bucket": ("buckets", "s3api list-buckets", "Buckets[].Name"),
    "stack": (
        "stacks",
        "cloudformation describe-stacks",
        "Stacks[].{Name:StackName,Status:StackStatus,"
        'Admin:Parameters[?ParameterKey==`"AdminPrincipalArn"`]|[0].ParameterValue}',
    ),
    "role": ("roles", "iam list-roles", "Roles[].RoleName"),
    "instance-profile": (
        "instance_profiles",
        "iam list-instance-profiles",
        "InstanceProfiles[].InstanceProfileName",
    ),
    "policy": ("policies", "iam list-policies --scope Local", "Policies[].PolicyName"),
    # 予算が 1 つも無いと応答に欄が無い（D12 付録 K-3 の 19:32 の記録）ので、無いときは空の並びを
    # 出す。命令の失敗は、ファイルが空になるので見分けられる。
    "budget": ("budgets", "budgets describe-budgets", "Budgets[].BudgetName||`[]`"),
    "budget-action": (
        "budget_actions",
        "budgets describe-budget-actions-for-account",
        "Actions[].BudgetName||`[]`",
    ),
    "security-group": (
        "security_groups",
        "ec2 describe-security-groups",
        "SecurityGroups[].GroupName",
    ),
    "endpoint": (
        "endpoints",
        "ec2 describe-vpc-endpoints",
        "VpcEndpoints[].{Id:VpcEndpointId,Type:VpcEndpointType,Service:ServiceName}",
    ),
    "launch-template": (
        "launch_templates",
        "ec2 describe-launch-templates",
        "LaunchTemplates[].LaunchTemplateName",
    ),
    "user": (
        "users",
        "iam get-account-authorization-details --filter User",
        "UserDetailList[].{Name:UserName,Attached:AttachedManagedPolicies[].PolicyName||`[]`,"
        "Inline:UserPolicyList[].PolicyName||`[]`,Groups:GroupList||`[]`}",
    ),
}

#: 命令に入れる識別子の形。違う物は、命令に入れずに「確かめられない」とする。
_ID: Final = re.compile(r"[A-Za-z0-9-]+")


class _Unreadable(Exception):
    """出力が無い・空・形が違う。"""


def _save(command: str, query: str, file: str) -> str:
    return (
        f"aws {command} --query {shlex.quote(query)} --output json --region {REGION}"
        f" > {CLOUDSHELL_ROOT}/{file}.json"
    )


def count_commands(name: str) -> str:
    """管理者の AWS CloudShell で数える命令の文。最後に、出力を 1 つのファイルにまとめる。

    1 つが失敗しても続け、失敗した物は、読むときに「確かめられない」とする。
    """
    account = (
        " --account-id $(aws sts get-caller-identity --query Account --output text"
        f" --region {REGION})"
    )
    lines = [
        f"mkdir -p {CLOUDSHELL_ROOT}/{name}",
        _save("sts get-caller-identity", "Arn", f"{name}/{_CALLER}"),
    ]
    for file, command, query in _LISTS.values():
        text = command + account if command.startswith("budgets ") else command
        lines.append(_save(text, query, f"{name}/{file}"))
    lines += [
        _save(
            f"iam list-access-keys --user-name {user}",
            "AccessKeyMetadata[].AccessKeyId",
            f"{name}/{file}",
        )
        for user, file in _KEYS.items()
    ]
    lines += [
        _save(
            f"cloudformation describe-stack-resources --stack-name {STACK}",
            'StackResources[].{Name:LogicalResourceId,Id:PhysicalResourceId||`""`}',
            f"{name}/{_STACK_RESOURCES}",
        ),
        f"tar -czf {CLOUDSHELL_ROOT}_{name}.tar.gz -C {CLOUDSHELL_ROOT} {name}",
    ]
    return "\n".join(lines)


# --- 保存した出力を読む ----------------------------------------------------------------------


def _read(folder: Path, name: str) -> Any:
    path = folder / f"{name}.json"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise _Unreadable(
            f"{path.name} を読めない（命令を実行していないか、保存していない）"
        ) from None
    if not text.strip():
        raise _Unreadable(f"{path.name} が空（命令が失敗した）")
    try:
        return json.loads(text)
    except ValueError:
        raise _Unreadable(f"{path.name} が JSON でない") from None


def _items(folder: Path, name: str) -> list[Any]:
    value = _read(folder, name)
    if not isinstance(value, list):
        raise _Unreadable(f"{name}.json の形が想定と違う")
    return value


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise _Unreadable("出力の中に、名前を読めない物がある")
    return value


def _ident(value: Any) -> str:
    text = _text(value)
    if not _ID.fullmatch(text):
        raise _Unreadable("出力の中に、識別子の形が想定と違う物がある")
    return text


def _tagged(kind: str, item: Any) -> list[Found]:
    return [Found(kind, item["Project"] or "", _ident(item["Id"]))]


def _endpoint(known: str | None, kind: str, item: Any) -> list[Found]:
    """スタックの中の識別子が分かれば、それだけを一覧の物とする。分からなければ、厳しい側に読む。"""
    ident = _ident(item["Id"])
    ours = (item["Type"], item["Service"]) == ("Gateway", f"com.amazonaws.{REGION}.s3")
    return [Found(kind, S3_ENDPOINT if ours and known in (None, ident) else ident, ident)]


def _known_endpoint(folders: Sequence[Path]) -> str | None:
    """スタックがあった時の出力から、スタックの中の VPC エンドポイントの識別子を読む。"""
    for folder in folders:
        try:
            for item in _items(folder, _STACK_RESOURCES):
                if item["Name"] == S3_ENDPOINT:
                    return _ident(item["Id"])
        except (_Unreadable, KeyError, TypeError):
            continue
    return None


def _stack(kind: str, item: Any) -> list[Found]:
    _text(item["Status"])
    return [Found(kind, name := _text(item["Name"]), name)]


def _user(kind: str, item: Any) -> list[Found]:
    """利用者と、消す利用者に付いた権限（一覧に無い権限があると、利用者を消せない）。"""
    name = _text(item["Name"])
    found = [Found(kind, name, name)]
    if name in LISTED["user"]:
        held = [_text(value) for value in item["Attached"]]
        held += [f"インライン:{_text(value)}" for value in item["Inline"]]
        held += [f"グループ:{_text(value)}" for value in item["Groups"]]
        found += [Found("user-permission", f"{name}/{one}", f"{name}/{one}") for one in held]
    return found


def _plain(kind: str, item: Any) -> list[Found]:
    return [Found(kind, name := _text(item), name)]


_READERS: Final[dict[str, Callable[[str, Any], list[Found]]]] = {
    "instance": _tagged,
    "volume": _tagged,
    "stack": _stack,
    "user": _user,
}


@dataclass(frozen=True, slots=True)
class Counted:
    """1 回分の数え。"""

    found: tuple[Found, ...]
    #: 確かめられない種類 → 理由。
    unreadable: dict[str, str]
    #: 管理者の名乗りでない・正しい口座と確かめられない、などの理由。
    wrong_caller: tuple[str, ...]
    #: スタックの前の削除が失敗したまま残っているか。
    stack_failed: bool
    #: S3 のゲートウェイ型の VPC エンドポイントを、スタックの中の識別子で見分けたか。
    endpoint_known: bool

    def of(self, kind: str, name: str) -> tuple[Found, ...]:
        """一覧の名前 1 つに当たる物。"""
        return tuple(one for one in self.found if (one.kind, one.name) == (kind, name))

    @property
    def unlisted(self) -> tuple[Found, ...]:
        """一覧にも、取得用にも、AWS が必ず作る物にも当たらない物。

        消すスタックと利用者の中にある物は、取得用の名前でも「一覧に無い物」とする。
        """
        return tuple(
            one
            for one in self.found
            if not (one.listed or one.builtin or (one.for_probe and one.kind not in INSIDE))
        )


def _principal(arn: str) -> str:
    """名乗りの ARN を、型板の `AdminPrincipalArn` と比べられる形にする（ロールはパスを落とす）。"""
    assumed = re.fullmatch(r"arn:aws:sts::(\d+):assumed-role/([^/]+)/.+", arn)
    if assumed:
        return f"arn:aws:iam::{assumed[1]}:role/{assumed[2]}"
    role = re.fullmatch(r"arn:aws:iam::(\d+):role/(?:.+/)?([^/]+)", arn)
    return f"arn:aws:iam::{role[1]}:role/{role[2]}" if role else arn


def _hide_account(folder: Path, one: Found) -> Found:
    """画面に出す名前から、口座の番号を伏せる（一覧と比べる `name` は変えない）。

    名乗りから口座の番号が分かればその番号を、分からなければ 12 桁の数字を全部伏せる。ARN の中の
    番号は、いつも伏せる。命令に使う識別子（鍵・ディスク）は変えない。
    """
    if one.kind in {"access-key", "volume"}:
        return one
    try:
        caller = re.match(r"arn:[^:]*:[^:]*:[^:]*:(\d{12}):", _text(_read(folder, _CALLER)))
    except _Unreadable:
        caller = None
    shown = re.sub(r"(arn:[^:]*:[^:]*:[^:]*:)\d{12}", r"\1<口座の番号>", one.ident)
    account = caller[1] if caller else r"\d{12}"
    shown = re.sub(rf"(?<!\d){account}(?!\d)", "<口座の番号>", shown)
    return replace(one, ident=shown)


def _wrong_caller(folder: Path, found: list[Found], *, users: bool, stacks: bool) -> list[str]:
    """ARN は口座の番号を含むので、文に入れない。"""
    wrong: list[str] = []
    if users and not any(one.name == PROBE_OPERATOR for one in found):
        wrong.append(
            f"残すはずの取得用の利用者 {PROBE_OPERATOR} が見えない"
            "（違う口座を数えたか、消えている）"
        )
    try:
        caller = _text(_read(folder, _CALLER))
        if stacks:
            for item in _items(folder, _LISTS["stack"][0]):
                if item["Name"] == STACK and _principal(_text(item["Admin"])) != _principal(caller):
                    wrong.append("実行した人が、型板の AdminPrincipalArn の管理者でない")
    except _Unreadable as error:
        wrong.append(f"だれが実行したかを確かめられない: {error}")
    return wrong


def load(folder: Path, before: Path | None = None) -> Counted:
    """保存した出力を全部読む。読めない種類は `unreadable` に入れ、0 と数えない。

    `before` は、スタックを消す前に数えたフォルダ。VPC エンドポイントの識別子だけを読む。
    """
    known = _known_endpoint([folder] if before is None else [folder, before])
    readers = _READERS | {"endpoint": partial(_endpoint, known)}
    found: list[Found] = []
    unreadable: dict[str, str] = {}

    def attempt(kind: str, read: Callable[[], list[Found]]) -> None:
        try:
            found.extend(read())
        except _Unreadable as error:
            unreadable[kind] = str(error)
        except (KeyError, TypeError, AttributeError):
            unreadable[kind] = "出力の形が想定と違う"

    def listing(kind: str, name: str) -> list[Found]:
        reader = readers.get(kind, _plain)
        return [one for item in _items(folder, name) for one in reader(kind, item)]

    for kind, (name, _, _) in _LISTS.items():
        attempt(kind, partial(listing, kind, name))

    def has(kind: str, name: str) -> bool:
        return any((one.kind, one.name) == (kind, name) for one in found)

    def keys() -> list[Found]:
        if "user" in unreadable:
            raise _Unreadable("利用者を数えられないので、鍵も確かめられない")
        # 利用者が無ければ、鍵も無い（数える命令は NoSuchEntity で失敗し、ファイルが空になる）。
        return [
            Found("access-key", user, _ident(key))
            for user, name in _KEYS.items()
            if has("user", user)
            for key in _items(folder, name)
        ]

    def stack_resources() -> list[Found]:
        if "stack" in unreadable:
            raise _Unreadable("スタックを数えられないので、中の物も確かめられない")
        if not has("stack", STACK):
            return []
        items = _items(folder, _STACK_RESOURCES)
        if not items:
            raise _Unreadable("スタックがあるのに、中の物が 1 つも無い")
        return [
            # 取得用かを、AWS の側の名前でも見る。
            Found("stack-resource", name := _text(item["Name"]), f"{name}（{item['Id']}）")
            for item in items
        ]

    attempt("access-key", keys)
    attempt("stack-resource", stack_resources)
    if "user" in unreadable:
        unreadable["user-permission"] = unreadable["user"]
    wrong = _wrong_caller(
        folder, found, users="user" not in unreadable, stacks="stack" not in unreadable
    )
    failed = has("stack", STACK) and any(
        item["Name"] == STACK and item["Status"] == "DELETE_FAILED"
        for item in _items(folder, _LISTS["stack"][0])
    )
    shown = tuple(_hide_account(folder, one) for one in found)
    return Counted(shown, unreadable, tuple(wrong), failed, known is not None)
