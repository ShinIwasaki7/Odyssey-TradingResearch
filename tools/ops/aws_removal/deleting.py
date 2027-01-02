"""消す命令の文（D71 §3.11.4 の 1・2）。**AWS を呼ばない。**

数えて見つかった物の分だけを、決まった順番で出す。途中で止まった後も、数え直せば、残った物の分だけが
同じ順番で出る。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from tools.ops.aws_removal.counting import Counted
from tools.ops.aws_removal.resources import (
    DENY_LAUNCH,
    LEDGER_BUCKET,
    LISTED,
    MIGRATOR_USER,
    PROBE,
    PROJECT_TAG,
    REGION,
    RESEARCH_BUCKET,
    RUNNER_USER,
    STACK,
)

__all__ = ["Step", "delete_steps", "failed_resources_command", "orphans"]

#: 1 回の `delete-objects` に渡す数（AWS の上限は 1000。引数の長さの上限に届かない数にした）。
BATCH: Final = 500


@dataclass(frozen=True, slots=True)
class Step:
    title: str
    #: `&&` でつなぐ命令。1 つ失敗したら、その段の残りは実行されない。
    commands: tuple[str, ...]
    note: str = ""

    @property
    def text(self) -> str:
        return " && \\\n".join(self.commands)


def orphans(counted: Counted) -> tuple[str, ...]:
    """スタックが無いのに残っている、スタックの削除でしか消えない物（ロールなど）。

    個別に消す命令が順番にある物（バケット・鍵・ディスク・Voyager Research Engine 用の利用者と、
    その権限）は、スタックが無くても、その命令で消すので入れない。計算機は、別に止める。
    """
    if counted.of("stack", STACK):
        return ()
    alone = {"instance", "volume", "access-key", "bucket", "user-permission"}
    return tuple(
        one.label
        for one in counted.found
        if one.listed and one.kind not in alone and one.name != RUNNER_USER
    )


def failed_resources_command() -> str:
    """削除に失敗した物の名前と理由を見る、読むだけの命令。"""
    query = (
        'StackResources[?ResourceStatus==`"DELETE_FAILED"`]'
        ".{Name:LogicalResourceId,Type:ResourceType,Reason:ResourceStatusReason}"
    )
    return (
        f"aws cloudformation describe-stack-resources --stack-name {STACK}"
        f" --query '{query}' --output json --region {REGION}"
    )


def _delete_versions() -> str:
    """台帳の保存先の、過去の版と削除の印を全部消す命令（`jq` は CloudShell に入っている）。

    消し残しがあっても、続く `delete-bucket` が、空でないバケットを断る。
    """
    return (
        f"aws s3api list-object-versions --bucket {LEDGER_BUCKET}"
        " --query '[Versions,DeleteMarkers][].{Key:Key,VersionId:VersionId}' --output json"
        f" --region {REGION}"
        f" | jq -c 'range(0;length;{BATCH}) as $i | {{Objects:.[$i:$i+{BATCH}],Quiet:true}}'"
        f" | while IFS= read -r batch; do aws s3api delete-objects --bucket {LEDGER_BUCKET}"
        f' --delete "$batch" --region {REGION} < /dev/null || exit 1; done'
    )


def delete_steps(counted: Counted) -> list[Step]:
    """消す順番: 鍵 → バケット → スタック → 利用者。管理者の AWS CloudShell で実行する形。"""

    def aws(command: str) -> str:
        return f"aws {command} --region {REGION}"

    steps = [
        Step(
            "管理者の名乗りと、計算機が 0 台であることを見る",
            (
                aws("sts get-caller-identity --query Arn --output text"),
                aws(
                    "ec2 describe-instances"
                    f" --filters Name=tag:Project,Values={PROJECT_TAG}"
                    " Name=instance-state-name,"
                    "Values=pending,running,shutting-down,stopping,stopped"
                    " --query 'Reservations[].Instances[].InstanceId' --output json"
                ),
            ),
            "1 行目が管理者の ARN、2 つ目が [] のときだけ、先へ進む。",
        )
    ]
    volumes = counted.of("volume", PROJECT_TAG)
    if volumes:
        steps.append(
            Step(
                "計算機のディスクの残りを消す",
                tuple(aws(f"ec2 delete-volume --volume-id {one.ident}") for one in volumes),
            )
        )
    keys = [
        aws(f"iam delete-access-key --user-name {user} --access-key-id {key.ident}")
        for user in (RUNNER_USER, MIGRATOR_USER)
        for key in counted.of("access-key", user)
    ]
    if counted.of("user-permission", f"{RUNNER_USER}/{DENY_LAUNCH}"):
        account = aws("sts get-caller-identity --query Account --output text")
        keys.append(
            aws(
                f"iam detach-user-policy --user-name {RUNNER_USER}"
                f' --policy-arn "arn:aws:iam::$({account}):policy/{DENY_LAUNCH}"'
            )
        )
    if keys:
        steps.append(Step("鍵を消す（予算の動作が付けた権限があれば外す）", tuple(keys)))
    buckets: list[str] = []
    if counted.of("bucket", RESEARCH_BUCKET):
        buckets += [
            aws(f"s3 rm s3://{RESEARCH_BUCKET} --recursive --only-show-errors"),
            aws(f"s3api delete-bucket --bucket {RESEARCH_BUCKET}"),
        ]
    if counted.of("bucket", LEDGER_BUCKET):
        buckets.append(_delete_versions())
        buckets.append(aws(f"s3api delete-bucket --bucket {LEDGER_BUCKET}"))
    if buckets:
        steps.append(
            Step(
                "バケットを、中身ごと消す（戻せない）",
                tuple(buckets),
                "CloudShell は、操作が無いまま時間がたつと切れる。途中で切れたら、"
                "スタックへ進まずに、数え直す。",
            )
        )
    if counted.of("stack", STACK):
        steps.append(
            Step(
                "スタックの削除保護を外して、スタックを消す",
                (
                    *(
                        aws(f"s3api wait bucket-not-exists --bucket {bucket}")
                        for bucket in LISTED["bucket"]
                    ),
                    aws(
                        "cloudformation update-termination-protection"
                        f" --no-enable-termination-protection --stack-name {STACK}"
                    ),
                    aws(f"cloudformation delete-stack --stack-name {STACK}"),
                    aws(f"cloudformation wait stack-delete-complete --stack-name {STACK}"),
                ),
                "最初の 2 つは、バケットが無くなったことを見る命令。バケットが残っていれば"
                "失敗し、スタックは消えない（sealed/ を守る決まりだけが先に消えるのを防ぐ）。",
            )
        )
    if counted.of("user", RUNNER_USER):
        steps.append(
            Step(
                f"利用者 {RUNNER_USER} を消す", (aws(f"iam delete-user --user-name {RUNNER_USER}"),)
            )
        )
    for step in steps:
        if PROBE in step.text:
            raise ValueError("取得用の名前が命令に入った")
    return steps
