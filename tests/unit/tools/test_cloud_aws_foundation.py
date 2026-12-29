"""AWS の土台の型板（tools/cloud/aws/odyssey_foundation.yaml）のテスト（D37 第10節の 6）。

AWS を呼ばない。型板のファイルを標準の YAML の読み手で読み、設計の守り（公開の遮断・TLS 必須・
暗号化・``sealed/`` の明示の拒否と拒否しない者の 3 つ・台帳の保存先の版の保持と 90 日と消す操作の
明示の拒否・権限の範囲・計算機の型と目印のタグとディスクの上限・受け入れの規則が無いこと・
起動の手順の最初の命令の電源を切る予約・予算のしきい値）が書かれていることを確かめる。
実物の AWS での検証（D37 第10節の 7）は人間の go の後に手順書で行い、ここでは扱わない。
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
AWS_DIR = ROOT / "tools" / "cloud" / "aws"
TEMPLATE_PATH = AWS_DIR / "odyssey_foundation.yaml"
README_PATH = AWS_DIR / "README.md"

ADMIN = {"Ref": "AdminPrincipalArn"}
FINAL_READER = {"Fn::GetAtt": ["FinalReaderRole", "Arn"]}
MIGRATOR = {"Fn::GetAtt": ["MigratorRole", "Arn"]}
MIGRATOR_USER = {"Fn::GetAtt": ["MigratorUser", "Arn"]}

RESEARCH = "arn:aws:s3:::${ResearchBucketName}"
LEDGER = "arn:aws:s3:::${LedgerBucketName}"


def _load() -> dict[str, Any]:
    data = yaml.safe_load(TEMPLATE_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


@pytest.fixture(scope="module")
def template() -> dict[str, Any]:
    return _load()


def _resources(template: dict[str, Any]) -> dict[str, Any]:
    res = template["Resources"]
    assert isinstance(res, dict)
    return res


def _props(template: dict[str, Any], name: str) -> dict[str, Any]:
    props = _resources(template)[name]["Properties"]
    assert isinstance(props, dict)
    return props


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def _sub(value: Any) -> str:
    """``{"Fn::Sub": "<文>"}`` の文を返す（置き換えはしない）。"""
    assert isinstance(value, dict) and "Fn::Sub" in value, value
    body = value["Fn::Sub"]
    if isinstance(body, list):
        body = body[0]
    assert isinstance(body, str)
    return body


def _resource_strings(statement: dict[str, Any]) -> list[str]:
    key = "Resource" if "Resource" in statement else "NotResource"
    out: list[str] = []
    for item in _as_list(statement[key]):
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict) and "Fn::Sub" in item:
            out.append(_sub(item))
        else:
            out.append(repr(item))  # Ref・GetAtt（役割の ARN など）
    return out


def _statements(policy_document: dict[str, Any]) -> list[dict[str, Any]]:
    assert policy_document["Version"] == "2012-10-17"
    stmts = policy_document["Statement"]
    assert isinstance(stmts, list)
    return stmts


def _by_sid(stmts: list[dict[str, Any]], sid: str) -> dict[str, Any]:
    found = [s for s in stmts if s.get("Sid") == sid]
    assert len(found) == 1, sid
    return found[0]


def _identity_statements(template: dict[str, Any], name: str) -> list[dict[str, Any]]:
    resource = _resources(template)[name]
    props = resource["Properties"]
    if resource["Type"] == "AWS::IAM::ManagedPolicy":
        return _statements(props["PolicyDocument"])
    out: list[dict[str, Any]] = []
    for policy in props.get("Policies", []):
        out.extend(_statements(policy["PolicyDocument"]))
    return out


def _actions(statement: dict[str, Any]) -> list[str]:
    return [str(a) for a in _as_list(statement["Action"])]


def _user_data(template: dict[str, Any]) -> str:
    data = _props(template, "ComputeLaunchTemplate")["LaunchTemplateData"]
    return _sub(data["UserData"]["Fn::Base64"])


# --- 書き方 -------------------------------------------------------------------------------------


def test_template_uses_no_short_form_tags() -> None:
    # 短縮のタグ（!Ref など）があると標準の読み手で読めない。長い形だけを使う約束。
    text = TEMPLATE_PATH.read_text(encoding="utf-8")
    assert not re.search(r"(^|\s)!(Ref|Sub|GetAtt|Base64|Equals|If|Join|Select)\b", text)
    assert _load()["AWSTemplateFormatVersion"] == "2010-09-09"


def test_no_account_ids_keys_or_email_addresses_written() -> None:
    for path in (TEMPLATE_PATH, README_PATH):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"(?<![0-9])[0-9]{12}(?![0-9])", text), path
        assert not re.search(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b", text), path
        assert not re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z.]+", text), path


def test_deploy_is_tokyo_only(template: dict[str, Any]) -> None:
    assertion = template["Rules"]["TokyoOnly"]["Assertions"][0]["Assert"]
    assert assertion == {"Fn::Equals": [{"Ref": "AWS::Region"}, "ap-northeast-1"]}


def test_every_sub_placeholder_is_a_parameter_resource_or_pseudo(
    template: dict[str, Any],
) -> None:
    known = set(template["Parameters"]) | set(_resources(template))
    pseudo = {"AWS::AccountId", "AWS::Region"}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if "Fn::Sub" in node:
                body = node["Fn::Sub"]
                local: set[str] = set()
                if isinstance(body, list):
                    local = set(body[1])
                    body = body[0]
                for name in re.findall(r"\$\{([^}!]+)\}", body):
                    assert name in known | pseudo | local, name
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(template["Resources"])


def test_resources_are_exactly_the_foundation(template: dict[str, Any]) -> None:
    types = {name: r["Type"] for name, r in _resources(template).items()}
    assert sorted(set(types.values())) == sorted(
        {
            "AWS::S3::Bucket",
            "AWS::S3::BucketPolicy",
            "AWS::IAM::Role",
            "AWS::IAM::User",
            "AWS::IAM::InstanceProfile",
            "AWS::IAM::ManagedPolicy",
            "AWS::Budgets::Budget",
            "AWS::Budgets::BudgetsAction",
            "AWS::EC2::SecurityGroup",
            "AWS::EC2::VPCEndpoint",
            "AWS::EC2::LaunchTemplate",
        }
    )
    # 利用者は移す係専用の 1 つだけ（D37 §6.4 の 2「案 1」）。
    # Voyager Research Engine の利用者（決定
    # 18）と、すべての鍵は人間が作る。NAT・受け入れの規則・鍵ペア・計算機そのものは作らない。
    assert [name for name, kind in types.items() if kind == "AWS::IAM::User"] == ["MigratorUser"]
    for forbidden in (
        "AWS::IAM::AccessKey",
        "AWS::IAM::UserToGroupAddition",
        "AWS::IAM::Group",
        "AWS::EC2::NatGateway",
        "AWS::EC2::SecurityGroupIngress",
        "AWS::EC2::KeyPair",
        "AWS::EC2::Instance",
        "AWS::SSM::Document",
    ):
        assert forbidden not in types.values()


# --- 保存先 -------------------------------------------------------------------------------------


@pytest.mark.parametrize("bucket", ["ResearchBucket", "LedgerBucket"])
def test_buckets_block_public_access_encrypt_and_are_retained(
    template: dict[str, Any], bucket: str
) -> None:
    resource = _resources(template)[bucket]
    assert resource["DeletionPolicy"] == "Retain"
    assert resource["UpdateReplacePolicy"] == "Retain"
    props = resource["Properties"]
    assert props["PublicAccessBlockConfiguration"] == {
        "BlockPublicAcls": True,
        "BlockPublicPolicy": True,
        "IgnorePublicAcls": True,
        "RestrictPublicBuckets": True,
    }
    rule = props["BucketEncryption"]["ServerSideEncryptionConfiguration"]
    assert rule == [{"ServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
    assert props["OwnershipControls"] == {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]}
    rules = props["LifecycleConfiguration"]["Rules"]
    assert {
        "Id": "abort-incomplete-multipart-7d",
        "Status": "Enabled",
        "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7},
    } in rules


def test_research_bucket_has_no_versioning(template: dict[str, Any]) -> None:
    props = _props(template, "ResearchBucket")
    assert "VersioningConfiguration" not in props
    assert all(
        "NoncurrentVersionExpiration" not in r for r in props["LifecycleConfiguration"]["Rules"]
    )


def test_ledger_bucket_keeps_versions_for_90_days(template: dict[str, Any]) -> None:
    props = _props(template, "LedgerBucket")
    assert props["VersioningConfiguration"] == {"Status": "Enabled"}
    assert {
        "Id": "expire-noncurrent-versions-90d",
        "Status": "Enabled",
        "NoncurrentVersionExpiration": {"NoncurrentDays": 90},
    } in props["LifecycleConfiguration"]["Rules"]
    # 現行の版を消す規則（Expiration）は無い。
    assert all("ExpirationInDays" not in r for r in props["LifecycleConfiguration"]["Rules"])


@pytest.mark.parametrize(
    ("policy", "arn"),
    [("ResearchBucketPolicy", RESEARCH), ("LedgerBucketPolicy", LEDGER)],
)
def test_buckets_require_tls(template: dict[str, Any], policy: str, arn: str) -> None:
    stmt = _by_sid(_statements(_props(template, policy)["PolicyDocument"]), "DenyInsecureTransport")
    assert stmt["Effect"] == "Deny"
    assert stmt["Principal"] == "*"
    assert stmt["Action"] == "s3:*"
    assert _resource_strings(stmt) == [arn, f"{arn}/*"]
    assert stmt["Condition"] == {"Bool": {"aws:SecureTransport": "false"}}


def test_sealed_explicit_deny_exempts_exactly_three(template: dict[str, Any]) -> None:
    stmts = _statements(_props(template, "ResearchBucketPolicy")["PolicyDocument"])
    exempt = [FINAL_READER, MIGRATOR, ADMIN]

    objects = _by_sid(stmts, "DenySealedObjectsExceptThree")
    assert objects["Effect"] == "Deny"
    assert objects["Principal"] == "*"
    assert objects["Action"] == "s3:*"
    assert _resource_strings(objects) == [f"{RESEARCH}/sealed/*"]
    assert objects["Condition"] == {"ArnNotEquals": {"aws:PrincipalArn": exempt}}

    listing = _by_sid(stmts, "DenySealedListingExceptThree")
    assert listing["Effect"] == "Deny"
    assert listing["Principal"] == "*"
    assert listing["Action"] == "s3:ListBucket*"
    assert _resource_strings(listing) == [RESEARCH]
    assert listing["Condition"] == {
        "StringLike": {"s3:prefix": ["sealed", "sealed/*"]},
        "ArnNotEquals": {"aws:PrincipalArn": exempt},
    }

    # バケットの決まりの文は TLS と sealed/ の 3 つだけ（許す文を置かない）。
    assert sorted(s["Sid"] for s in stmts) == [
        "DenyInsecureTransport",
        "DenySealedListingExceptThree",
        "DenySealedObjectsExceptThree",
    ]
    assert all(s["Effect"] == "Deny" for s in stmts)


def test_ledger_bucket_denies_delete_and_config_changes_except_admin(
    template: dict[str, Any],
) -> None:
    stmts = _statements(_props(template, "LedgerBucketPolicy")["PolicyDocument"])
    assert all(s["Effect"] == "Deny" for s in stmts)
    admin_only = {"ArnNotEquals": {"aws:PrincipalArn": ADMIN}}

    guard = _by_sid(stmts, "DenyDeleteAndConfigChangesExceptAdmin")
    assert guard["Principal"] == "*"
    assert set(_actions(guard)) >= {
        "s3:DeleteObject",
        "s3:DeleteObjectVersion",
        "s3:PutBucketVersioning",
        "s3:PutLifecycleConfiguration",
        "s3:PutBucketPolicy",
        "s3:DeleteBucketPolicy",
    }
    assert _resource_strings(guard) == [LEDGER, f"{LEDGER}/*"]
    assert guard["Condition"] == admin_only

    other_keys = _by_sid(stmts, "DenyOtherKeysExceptAdmin")
    assert other_keys["Action"] == "s3:PutObject"
    assert _resource_strings(other_keys) == [f"{LEDGER}/trial_ledger.jsonl"]
    assert "NotResource" in other_keys
    assert other_keys["Condition"] == admin_only

    conditional = _by_sid(stmts, "DenyUnconditionalWritesExceptAdmin")
    assert conditional["Action"] == "s3:PutObject"
    assert conditional["Condition"] == {
        "Null": {"s3:if-match": "true", "s3:if-none-match": "true"},
        **admin_only,
    }


# --- 権限 ---------------------------------------------------------------------------------------

IDENTITY = [
    "RunnerPolicy",
    "ComputeRole",
    "FinalReaderRole",
    "MigratorRole",
    "MigratorUserAssumeOnlyPolicy",
]
BUCKET_CONFIG_ACTIONS = re.compile(
    r"^s3:(Put|Delete)Bucket|^s3:PutLifecycle|^s3:PutBucketVersioning|^s3:\*$|^s3:PutAccessPoint"
)


@pytest.mark.parametrize("name", IDENTITY)
def test_identity_policies_only_allow_and_never_touch_config(
    template: dict[str, Any], name: str
) -> None:
    for stmt in _identity_statements(template, name):
        assert stmt["Effect"] == "Allow", (name, stmt)
        for action in _actions(stmt):
            assert "*" not in action, (name, action)
            assert not BUCKET_CONFIG_ACTIONS.search(action), (name, action)
            assert not action.startswith(("iam:Create", "iam:Put", "iam:Attach", "iam:Delete"))
            assert not action.startswith(("ssm:", "budgets:Modify", "budgets:Update"))


@pytest.mark.parametrize("name", ["RunnerPolicy", "ComputeRole"])
def test_runner_and_compute_cannot_reach_sealed_or_delete_ledger(
    template: dict[str, Any], name: str
) -> None:
    for stmt in _identity_statements(template, name):
        for resource in _resource_strings(stmt):
            assert "/sealed" not in resource, (name, resource)
            if resource.startswith(LEDGER):
                assert set(_actions(stmt)) <= {"s3:GetObject", "s3:PutObject", "s3:ListBucket"}
                assert resource in (LEDGER, f"{LEDGER}/trial_ledger.jsonl")
        prefixes = stmt.get("Condition", {}).get("StringLike", {}).get("s3:prefix", [])
        assert not any(p.startswith("sealed") for p in prefixes), (name, prefixes)


def test_compute_role_deletes_only_version_dirs_and_jobs(template: dict[str, Any]) -> None:
    stmts = _identity_statements(template, "ComputeRole")
    deletes = [s for s in stmts if "s3:DeleteObject" in _actions(s)]
    assert len(deletes) == 1
    assert _resource_strings(deletes[0]) == [
        f"{RESEARCH}/runs/experiments/*",
        f"{RESEARCH}/jobs/*",
    ]
    # data/ は読むだけ。計算機を起こす・役割を渡すは無い。
    for stmt in stmts:
        if any(r.startswith(f"{RESEARCH}/data/") for r in _resource_strings(stmt)):
            assert _actions(stmt) == ["s3:GetObject"]
        assert not any(a.startswith(("ec2:", "iam:", "sts:")) for a in _actions(stmt))
    trust = _props(template, "ComputeRole")["AssumeRolePolicyDocument"]["Statement"]
    assert trust == [
        {
            "Effect": "Allow",
            "Principal": {"Service": "ec2.amazonaws.com"},
            "Action": "sts:AssumeRole",
        }
    ]


def test_final_reader_only_reads_sealed_and_runs(template: dict[str, Any]) -> None:
    stmts = _identity_statements(template, "FinalReaderRole")
    assert {a for s in stmts for a in _actions(s)} == {"s3:GetObject", "s3:ListBucket"}
    reads = _by_sid(stmts, "ReadSealedAndRuns")
    assert _resource_strings(reads) == [f"{RESEARCH}/sealed/*", f"{RESEARCH}/runs/*"]
    trust = _props(template, "FinalReaderRole")["AssumeRolePolicyDocument"]["Statement"]
    assert len(trust) == 1
    assert _sub(trust[0]["Principal"]["AWS"]) == (
        "arn:aws:iam::${AWS::AccountId}:user/${RunnerUserName}"
    )


def test_migrator_writes_and_reads_back_but_never_deletes(template: dict[str, Any]) -> None:
    stmts = _identity_statements(template, "MigratorRole")
    actions = {a for s in stmts for a in _actions(s)}
    assert actions == {"s3:PutObject", "s3:GetObject", "s3:AbortMultipartUpload", "s3:ListBucket"}
    write = _by_sid(stmts, "WriteAndReadBackMigrationTargets")
    assert _resource_strings(write) == [
        f"{RESEARCH}/sealed/*",
        f"{RESEARCH}/data/*",
        f"{RESEARCH}/runs/*",
        f"{RESEARCH}/migration/*",
    ]
    # 名乗れるのは人間の管理者と移す係専用の利用者だけ（D37 §6.4 の 2「案 1」）
    trust = _props(template, "MigratorRole")["AssumeRolePolicyDocument"]["Statement"]
    assert trust == [
        {
            "Effect": "Allow",
            "Principal": {"AWS": [ADMIN, MIGRATOR_USER]},
            "Action": "sts:AssumeRole",
        }
    ]


def test_migrator_user_can_only_assume_the_migrator_role(template: dict[str, Any]) -> None:
    # D37 §6.4 の 2「案 1」: 鍵が漏れても、できるのは移す係の役割を名乗ることだけ
    user = _props(template, "MigratorUser")
    assert user["UserName"] == "odyssey-migrator-user"
    assert set(user) <= {"UserName", "Tags"}  # 直接の権限・画面のパスワード・グループなし
    attached = [
        name
        for name, resource in _resources(template).items()
        if resource["Type"] in ("AWS::IAM::ManagedPolicy", "AWS::IAM::Policy")
        and {"Ref": "MigratorUser"} in resource["Properties"].get("Users", [])
    ]
    assert attached == ["MigratorUserAssumeOnlyPolicy"]
    (stmt,) = _identity_statements(template, "MigratorUserAssumeOnlyPolicy")
    assert stmt["Effect"] == "Allow"
    assert stmt["Action"] == "sts:AssumeRole"
    assert stmt["Resource"] == MIGRATOR
    assert "Condition" not in stmt
    # 封印の場所の拒否の例外は役割のまま（利用者を足さない）。役割の権限は広げない（上のテスト）
    stmts = _statements(_props(template, "ResearchBucketPolicy")["PolicyDocument"])
    for sid in ("DenySealedObjectsExceptThree", "DenySealedListingExceptThree"):
        exempt = _by_sid(stmts, sid)["Condition"]["ArnNotEquals"]["aws:PrincipalArn"]
        assert MIGRATOR_USER not in exempt
    assert template["Outputs"]["OutMigratorUserName"]["Value"] == {"Ref": "MigratorUser"}


def test_runner_policy_is_attached_to_the_human_made_user(template: dict[str, Any]) -> None:
    props = _props(template, "RunnerPolicy")
    assert props["Users"] == [{"Ref": "RunnerUserName"}]
    assert template["Parameters"]["RunnerUserName"]["Default"] == "odyssey-runner"


def test_runner_can_launch_only_template_type_tag_and_capped_disk(
    template: dict[str, Any],
) -> None:
    stmts = _identity_statements(template, "RunnerPolicy")
    run = [s for s in stmts if "ec2:RunInstances" in _actions(s)]
    assert sorted(s["Sid"] for s in run) == [
        "RunOnlyFromTemplateTypeAndTag",
        "RunVolumeCapped",
        "RunWithTemplateResources",
    ]

    instance = _by_sid(stmts, "RunOnlyFromTemplateTypeAndTag")
    cond = instance["Condition"]
    assert cond["StringEquals"] == {
        "aws:RequestedRegion": "ap-northeast-1",
        "ec2:InstanceType": "m7i.xlarge",
        "aws:RequestTag/Project": "odyssey-compute",
        "ec2:MetadataHttpTokens": "required",
    }
    assert _sub(cond["ArnEquals"]["ec2:LaunchTemplate"]).endswith(
        ":launch-template/${ComputeLaunchTemplate}"
    )
    assert cond["ArnEquals"]["ec2:InstanceProfile"] == {
        "Fn::GetAtt": ["ComputeInstanceProfile", "Arn"]
    }

    volume = _by_sid(stmts, "RunVolumeCapped")
    assert volume["Condition"]["NumericLessThanEquals"] == {"ec2:VolumeSize": "200"}
    assert volume["Condition"]["StringEquals"]["ec2:VolumeType"] == "gp3"
    assert volume["Condition"]["Bool"] == {"ec2:Encrypted": "true"}

    # 鍵ペアの資源は許さない（鍵ペアつきで起こせない）。
    others = _resource_strings(_by_sid(stmts, "RunWithTemplateResources"))
    assert not any("key-pair" in r for r in others)
    assert any(r.endswith(":subnet/${ComputeSubnetId}") for r in others)

    # 型板の型と権限の型が同じ。
    data = _props(template, "ComputeLaunchTemplate")["LaunchTemplateData"]
    assert data["InstanceType"] == "m7i.xlarge"


def test_runner_terminates_only_tagged_and_passes_only_compute_role(
    template: dict[str, Any],
) -> None:
    stmts = _identity_statements(template, "RunnerPolicy")
    terminate = _by_sid(stmts, "TerminateOnlyTagged")
    assert _actions(terminate) == ["ec2:TerminateInstances"]
    assert terminate["Condition"]["StringEquals"]["aws:ResourceTag/Project"] == "odyssey-compute"
    tag = _by_sid(stmts, "TagOnlyAtLaunch")
    assert tag["Condition"]["StringEquals"]["ec2:CreateAction"] == "RunInstances"
    passing = _by_sid(stmts, "PassOnlyComputeRoleToEc2")
    assert passing["Resource"] == {"Fn::GetAtt": ["ComputeRole", "Arn"]}
    assert passing["Condition"] == {"StringEquals": {"iam:PassedToService": "ec2.amazonaws.com"}}
    iam_actions = {a for s in stmts for a in _actions(s) if a.startswith(("iam:", "sts:"))}
    assert iam_actions == {"iam:PassRole", "sts:AssumeRole"}
    assume = _by_sid(stmts, "AssumeFinalReaderRole")
    assert assume["Resource"] == FINAL_READER
    ec2_actions = {a for s in stmts for a in _actions(s) if a.startswith("ec2:")}
    assert ec2_actions == {
        "ec2:DescribeInstances",
        "ec2:DescribeInstanceStatus",
        "ec2:DescribeLaunchTemplates",
        "ec2:DescribeLaunchTemplateVersions",
        "ec2:RunInstances",
        "ec2:CreateTags",
        "ec2:TerminateInstances",
    }


def test_runner_reads_only_cost_and_forecast_from_cost_explorer(
    template: dict[str, Any],
) -> None:
    """請求を読む 2 つの操作だけ（D43-1 (a)【決定】、D43 §7.3.1）。書く・起こす操作は無い。"""
    stmts = _identity_statements(template, "RunnerPolicy")
    read = _by_sid(stmts, "ReadCostAndForecast")
    assert read["Effect"] == "Allow"
    assert _actions(read) == ["ce:GetCostAndUsage", "ce:GetCostForecast"]
    assert read["Resource"] == "*" and "Condition" not in read
    ce_actions = {a for s in stmts for a in _actions(s) if a.startswith("ce:")}
    assert ce_actions == {"ce:GetCostAndUsage", "ce:GetCostForecast"}
    # ほかの識別の権限は請求を読まない。
    for name in IDENTITY:
        if name != "RunnerPolicy":
            for stmt in _identity_statements(template, name):
                assert not any(a.startswith("ce:") for a in _actions(stmt)), name


def test_cost_operations_match_the_viewer_guard() -> None:
    """型板の 2 つの操作と、画面のツールが通す boto3 の操作の名前が同じ 2 つ（D43 §7.3.1）。"""
    from tools.viewer.aws_bill import COST_OPERATIONS

    snake = {re.sub(r"(?<!^)([A-Z])", r"_\1", a.split(":")[1]).lower()
             for a in ("ce:GetCostAndUsage", "ce:GetCostForecast")}  # fmt: skip
    assert snake == COST_OPERATIONS


# --- 網と計算機 ---------------------------------------------------------------------------------


def test_security_group_has_no_inbound_and_https_only_outbound(template: dict[str, Any]) -> None:
    props = _props(template, "ComputeSecurityGroup")
    assert "SecurityGroupIngress" not in props
    assert [
        (e["IpProtocol"], e["FromPort"], e["ToPort"]) for e in props["SecurityGroupEgress"]
    ] == [("tcp", 443, 443)]


def test_s3_gateway_endpoint(template: dict[str, Any]) -> None:
    props = _props(template, "S3GatewayEndpoint")
    assert props["VpcEndpointType"] == "Gateway"
    assert _sub(props["ServiceName"]) == "com.amazonaws.${AWS::Region}.s3"
    assert props["RouteTableIds"] == [{"Ref": "S3RouteTableId"}]


def test_launch_template_fixes_type_imds_disk_and_terminate(template: dict[str, Any]) -> None:
    data = _props(template, "ComputeLaunchTemplate")["LaunchTemplateData"]
    assert data["InstanceType"] == "m7i.xlarge"
    assert data["ImageId"] == {"Ref": "ComputeImageId"}
    assert data["InstanceInitiatedShutdownBehavior"] == "terminate"
    assert data["MetadataOptions"]["HttpTokens"] == "required"
    assert data["MetadataOptions"]["InstanceMetadataTags"] == "enabled"
    assert "KeyName" not in data
    assert data["BlockDeviceMappings"] == [
        {
            "DeviceName": "/dev/sda1",
            "Ebs": {
                "VolumeSize": 30,
                "VolumeType": "gp3",
                "DeleteOnTermination": True,
                "Encrypted": True,
            },
        }
    ]
    (nic,) = data["NetworkInterfaces"]
    assert nic["AssociatePublicIpAddress"] is True
    assert nic["Groups"] == [{"Fn::GetAtt": ["ComputeSecurityGroup", "GroupId"]}]
    assert "InstanceMarketOptions" not in data  # 通常の料金だけ（決定 9）
    tags = {spec["ResourceType"]: spec["Tags"] for spec in data["TagSpecifications"]}
    assert tags["instance"] == [{"Key": "Project", "Value": "odyssey-compute"}]
    assert tags["volume"] == [{"Key": "Project", "Value": "odyssey-compute"}]


def test_user_data_schedules_power_off_before_anything_else(template: dict[str, Any]) -> None:
    lines = _user_data(template).splitlines()
    assert lines[0] == "#!/bin/bash"
    # 準備 1 時間 + 10 分（D37 仮置き 27）。どの通信よりも前の最初の命令。
    assert lines[1] == "shutdown -h +70"


def test_user_data_checks_commit_and_pins_versions(template: dict[str, Any]) -> None:
    script = _user_data(template)
    placeholders = set(re.findall(r"\$\{([^}]+)\}", script))
    assert placeholders == {"RepositoryUrl", "UvVersion", "PythonVersion"}
    assert '[ "$(git -C "$REPO" rev-parse HEAD)" = "$COMMIT" ]' in script
    assert '[ -z "$(git -C "$REPO" status --porcelain)" ]' in script
    assert "uv sync --frozen" in script
    assert "https://astral.sh/uv/${UvVersion}/install.sh" in script
    assert "trap 'fail" in script
    assert script.rstrip().endswith("shutdown -h now")
    # 鍵を置かない・ほかのリポジトリを取らない・aws CLI を使わない。
    assert "aws " not in script
    assert "ssh" not in script
    params = template["Parameters"]
    assert params["UvVersion"]["Default"] == "0.11.24"
    assert params["PythonVersion"]["Default"] == "3.12.13"
    assert "github" in params["RepositoryUrl"]["AllowedPattern"]


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash が無い")
def test_user_data_is_valid_bash(template: dict[str, Any], tmp_path: Path) -> None:
    path = tmp_path / "user_data.sh"
    path.write_text(_user_data(template), encoding="utf-8")
    result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


def test_selfcheck_runs_the_synthetic_fixed_value_tests(template: dict[str, Any]) -> None:
    script = _user_data(template)
    match = re.search(r"pytest -q -p no:cacheprovider (?P<paths>[^>]+)>", script)
    assert match is not None
    for target in match.group("paths").split():
        assert (ROOT / target).exists(), target


# --- 予算 ---------------------------------------------------------------------------------------


def test_budget_notifies_at_40_and_acts_at_70(template: dict[str, Any]) -> None:
    params = template["Parameters"]
    assert params["NotifyThresholdUsd"]["Default"] == 40
    assert params["ActionThresholdUsd"]["Default"] == 70

    budget = _props(template, "MonthlyBudget")
    assert budget["Budget"]["BudgetType"] == "COST"
    assert budget["Budget"]["TimeUnit"] == "MONTHLY"
    (notification,) = budget["NotificationsWithSubscribers"]
    assert notification["Notification"] == {
        "NotificationType": "ACTUAL",
        "ComparisonOperator": "GREATER_THAN",
        "ThresholdType": "ABSOLUTE_VALUE",
        "Threshold": {"Ref": "NotifyThresholdUsd"},
    }

    action = _props(template, "MonthlyBudgetAction")
    assert action["ActionType"] == "APPLY_IAM_POLICY"
    assert action["ApprovalModel"] == "AUTOMATIC"
    assert action["NotificationType"] == "ACTUAL"
    assert action["ActionThreshold"] == {
        "Type": "ABSOLUTE_VALUE",
        "Value": {"Ref": "ActionThresholdUsd"},
    }
    assert action["Definition"] == {
        "IamActionDefinition": {
            "PolicyArn": {"Ref": "DenyLaunchPolicy"},
            "Users": [{"Ref": "RunnerUserName"}],
        }
    }


def test_deny_launch_policy_denies_starting_compute(template: dict[str, Any]) -> None:
    props = _props(template, "DenyLaunchPolicy")
    assert "Users" not in props  # 型板では誰にも付けない
    (stmt,) = _statements(props["PolicyDocument"])
    assert stmt["Effect"] == "Deny"
    assert set(_actions(stmt)) == {"ec2:RunInstances", "ec2:StartInstances"}
    assert stmt["Resource"] == "*"
    role = _identity_statements(template, "BudgetActionRole")
    (attach,) = role
    assert set(_actions(attach)) == {"iam:AttachUserPolicy", "iam:DetachUserPolicy"}
    assert attach["Condition"] == {"ArnEquals": {"iam:PolicyARN": {"Ref": "DenyLaunchPolicy"}}}


# --- 手順書 -------------------------------------------------------------------------------------


def test_readme_says_only_humans_deploy_and_numbers_steps() -> None:
    text = README_PATH.read_text(encoding="utf-8")
    assert "人間だけ" in text
    assert "odyssey_foundation.yaml" in text
    assert "odyssey-runner" in text
    steps = re.findall(r"^(\d+)\. ", text, flags=re.MULTILINE)
    assert len(steps) >= 10
    # 移す係専用の利用者: 配備の更新・鍵を作る・プロファイル・終わったら無効にして消す
    section = text[text.index("### F.") :]
    for phrase in ("odyssey-migrator-user", "スタックの更新", "アクセスキーを作成", "無効", "削除"):
        assert phrase in section, phrase
    # 実際の請求（D43 §7.3.3）: Cost Explorer の有効化・型板の更新・次の日の検査。
    bill = text[text.index("### H.") : text.index("## 起動の手順")]
    for phrase in ("Launch Cost Explorer", "odyssey-runner-policy", "RunnerPolicy",
                   "UPDATE_COMPLETE", "実際の請求", "月末の請求見込み"):  # fmt: skip
        assert phrase in text if phrase == "odyssey-runner-policy" else phrase in bill, phrase
    human = re.findall(r"^(\d+)\. ", text[: text.index("## 起動の手順")], flags=re.MULTILINE)
    assert human == [str(n) for n in range(1, len(human) + 1)], "人間の手順の番号は 1 から続く"
