"""研究用の AWS の資源を消す命令を出すツール（D71 §3.11.4）。人工の値だけを使い、AWS を呼ばない。"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tools.ops.aws_removal import cli, counting, deleting
from tools.ops.aws_removal.resources import INSIDE, KINDS, LISTED, PROBE

REPO_ROOT = Path(__file__).resolve().parents[3]
DESIGN = "docs/design/D71_mac_studio_unification.md"
pytestmark = pytest.mark.repo_inputs("docs/design/D71_mac_studio_unification.md")

ADMIN = "arn:aws:iam::000000000000:user/admin"
RESEARCH_NAME = re.compile(r"odyssey-[a-z0-9-]+")


def _user(name: str, *attached: str) -> dict[str, Any]:
    return {"Name": name, "Attached": list(attached), "Inline": [], "Groups": []}


#: 封印の取得用の物（D71 §3.11.3）。取得の途中で作られる物も、残っている形にしておく。
PROBE_OUTPUTS: dict[str, Any] = {
    "caller": ADMIN,
    "instances": [{"Id": "i-0probe", "Project": "odyssey-mt5-probe"}],
    "volumes": [{"Id": "vol-0probe", "Project": "odyssey-mt5-probe"}],
    "buckets": ["odyssey-mt5-probe-20270101-abc123"],
    "stacks": [],
    "roles": ["odyssey-mt5-probe-ssm-role"],
    "instance_profiles": ["odyssey-mt5-probe-ssm-role"],
    "policies": ["odyssey-mt5-probe-operator-policy"],
    "budgets": [],
    "budget_actions": [],
    "security_groups": ["default", "odyssey-mt5-probe-2027-01-01"],
    "endpoints": [],
    "launch_templates": [],
    "users": [_user("odyssey-mt5-probe-operator", "odyssey-mt5-probe-operator-policy")],
}


def _before() -> dict[str, Any]:
    """消す前の口座: 一覧の全部と、取得用の物。"""
    outputs: dict[str, Any] = json.loads(json.dumps(PROBE_OUTPUTS))
    outputs["volumes"].append({"Id": "vol-0research", "Project": "odyssey-compute"})
    for kind, name in {
        "bucket": "buckets",
        "role": "roles",
        "instance-profile": "instance_profiles",
        "policy": "policies",
        "budget": "budgets",
        "budget-action": "budget_actions",
        "security-group": "security_groups",
        "launch-template": "launch_templates",
    }.items():
        outputs[name] += LISTED[kind]
    outputs["stacks"] = [
        {"Name": "odyssey-foundation", "Status": "CREATE_COMPLETE", "Admin": ADMIN}
    ]
    outputs["endpoints"] = [
        {"Id": "vpce-0a", "Type": "Gateway", "Service": "com.amazonaws.ap-northeast-1.s3"}
    ]
    outputs["users"] += [
        _user("odyssey-runner", "odyssey-runner-policy", "odyssey-runner-deny-launch"),
        _user("odyssey-migrator-user", "odyssey-migrator-user-assume-only"),
    ]
    outputs["keys_runner"] = ["AKIARUNNER"]
    outputs["keys_migrator"] = ["AKIAMIGRATOR"]
    outputs["stack_resources"] = [
        {"Name": name, "Id": "vpce-0a" if name == "S3GatewayEndpoint" else f"physical-{name}"}
        for name in LISTED["stack-resource"]
    ]
    return outputs


def _save(folder: Path, outputs: dict[str, Any]) -> Path:
    folder.mkdir()
    for name, value in outputs.items():
        text = value if isinstance(value, str) and name != "caller" else json.dumps(value)
        (folder / f"{name}.json").write_text(text, encoding="utf-8")
    return folder


def _commands(folder: Path, *more: str) -> int:
    return cli.main(["commands", "--folder", str(folder), "--human-checked", *more])


def _aws_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("aws ")]


# --- 一覧 ------------------------------------------------------------------------------------


def test_the_list_is_the_one_in_the_design() -> None:
    """D71 第3.11.2節の (a)〜(c) の名前が、1 つも欠けず、余りも無い。"""
    text = (REPO_ROOT / DESIGN).read_text(encoding="utf-8")
    section = text.split("#### 3.11.2 ")[1].split("#### 3.11.3 ")[0].split("**(d)")[0]
    table = "\n".join(
        line for line in section.splitlines() if line.startswith("|") or line.startswith("**(")
    )
    names = {name for kind in LISTED if kind != "user-permission" for name in LISTED[kind]}
    assert set(RESEARCH_NAME.findall(table)) == {name for name in names if "-" in name}
    assert LISTED.keys() == KINDS.keys()


def test_the_stack_resources_are_the_ones_in_the_template() -> None:
    """型板の `Resources` と、欠けも余りも無く一致する。

    型板を main から消す PR（D71 第3.11.5節の (2)）では、このテストも一緒に消す。
    """
    template = REPO_ROOT / "tools/cloud/aws/odyssey_foundation.yaml"
    resources = yaml.safe_load(template.read_text(encoding="utf-8"))["Resources"]
    assert sorted(LISTED["stack-resource"]) == sorted(resources)


def test_nothing_listed_is_for_the_sealed_fetch() -> None:
    assert not [name for names in LISTED.values() for name in names if PROBE in name]


def test_the_tool_imports_no_aws_code() -> None:
    """AWS のコードと boto3 を main から消した後も動く。外の命令も起動しない。"""
    used: set[str] = set()
    for path in Path(cli.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                used |= {name.name for name in node.names}
            elif isinstance(node, ast.ImportFrom):
                used.add(node.module or "")
    assert {name for name in used if name.startswith(("tools", "odyssey_fx"))} == {
        f"tools.ops.aws_removal.{name}" for name in ("cli", "counting", "deleting", "resources")
    }
    assert not used & {"boto3", "botocore", "subprocess", "os"}


# --- 消す命令 --------------------------------------------------------------------------------


def test_the_commands_come_in_the_decided_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _commands(_save(tmp_path / "before", _before())) == 0
    words = [" ".join(line.split()[1:3]) for line in _aws_lines(capsys.readouterr().out)]
    assert words == [
        "sts get-caller-identity",
        "ec2 describe-instances",
        "ec2 delete-volume",
        "iam delete-access-key",
        "iam delete-access-key",
        "iam detach-user-policy",
        "s3 rm",
        "s3api delete-bucket",
        "s3api list-object-versions",
        "s3api delete-bucket",
        "s3api wait",
        "s3api wait",
        "cloudformation update-termination-protection",
        "cloudformation delete-stack",
        "cloudformation wait",
        "iam delete-user",
    ]


def test_no_command_touches_the_sealed_fetch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """取得用の物が口座に全部あっても、消す命令は、一覧の名前を完全一致で指すだけ。"""
    assert _commands(_save(tmp_path / "before", _before())) == 0
    out = capsys.readouterr().out
    script = out.split("■ 1. ")[1]
    assert PROBE not in script
    assert "0probe" not in script
    exact = {name for names in LISTED.values() for name in names}
    for line in _aws_lines(script):
        assert set(RESEARCH_NAME.findall(line)) <= exact
        assert "*" not in line
    assert "--volume-id vol-0research " in script
    # 残す物として、画面には出る。
    assert "user:odyssey-mt5-probe-operator" in out


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq が無い（CI と CloudShell にはある）")
@pytest.mark.parametrize(("count", "fails"), [(0, False), (501, False), (501, True)])
def test_every_version_of_the_ledger_is_deleted(tmp_path: Path, count: int, fails: bool) -> None:
    """過去の版を消す命令を、偽物の `aws` で実行する。1 回でも失敗したら、後の命令へ進まない。"""
    versions = [{"Key": "trial_ledger.jsonl", "VersionId": f"v{n}"} for n in range(count)]
    (tmp_path / "versions.json").write_text(json.dumps(versions), encoding="utf-8")
    fake = tmp_path / "aws"
    fake.write_text(
        "#!/bin/sh\n"
        f'if [ "$2" = list-object-versions ]; then cat "{tmp_path}/versions.json"; exit 0; fi\n'
        f'printf "%s\\n" "$6" >> "{tmp_path}/deleted"\n'
        f"exit {int(fails)}\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    done = subprocess.run(
        ["bash", "-c", f"{deleting._delete_versions()} && echo next"],  # noqa: S607
        env=os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.stdout == ("" if fails else "next\n"), done.stderr
    deleted = tmp_path / "deleted"
    lines = deleted.read_text(encoding="utf-8").splitlines() if deleted.exists() else []
    batches = [json.loads(line)["Objects"] for line in lines]
    assert [len(batch) for batch in batches] == ([] if not count else [500] if fails else [500, 1])
    assert fails or [one for batch in batches for one in batch] == versions


def test_only_what_remains_is_deleted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """鍵とバケットを消した後に止まった場面。残りだけが、同じ順番で出る。"""
    outputs = _before() | {"buckets": [], "volumes": [], "keys_runner": [], "keys_migrator": []}
    outputs["users"][1]["Attached"] = ["odyssey-runner-policy"]
    assert _commands(_save(tmp_path / "again", outputs)) == 0
    out = capsys.readouterr().out
    assert re.findall(r"^■ \d+\. (.+)$", out, re.MULTILINE) == [
        "管理者の名乗りと、計算機が 0 台であることを見る",
        "スタックの削除保護を外して、スタックを消す",
        "利用者 odyssey-runner を消す",
    ]


def test_without_the_human_check_no_command_is_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _save(tmp_path / "before", _before())
    assert cli.main(["commands", "--folder", str(folder)]) == 1
    out = capsys.readouterr().out
    assert not _aws_lines(out)
    for word in ("順 7.4", "順 7.5", "順 8 の 3 つ", "bring_home check", "compare-s3"):
        assert word in out
    assert "費用の予算を作るか" in out


def _with(name: str, value: Any) -> dict[str, Any]:
    outputs = _before()
    outputs[name] = [*outputs[name], value]
    return outputs


@pytest.mark.parametrize(
    ("outputs", "shown"),
    [
        (_with("buckets", "cf-templates-x"), "一覧に無い物: bucket:cf-templates-x"),
        # 一覧の名前で始まるだけの物は、一覧の物と読まない。
        (_with("buckets", "odyssey-research-bucket-2"), "bucket:odyssey-research-bucket-2"),
        (_with("users", _user("someone")), "一覧に無い物: user:someone"),
        (_with("instances", {"Id": "i-0x", "Project": None}), "一覧に無い物: instance:i-0x"),
        (_with("instances", {"Id": "i-0x", "Project": "odyssey-compute"}), "0 台でない（1 台）"),
        (
            _with("endpoints", {"Id": "vpce-1", "Type": "Interface", "Service": "other"}),
            "一覧に無い物: endpoint:vpce-1",
        ),
        (_with("stack_resources", {"Name": "Other", "Id": "x"}), "stack-resource:Other"),
        (
            _with("stack_resources", {"Name": "ComputeRole", "Id": "odyssey-mt5-probe-ssm-role"}),
            "stack-resource:ComputeRole",
        ),
        (_before() | {"stacks": []}, "型板の物が残っている（人間が見て決める）: role:odyssey-mi"),
        (_before() | {"roles": ""}, "roles.json が空"),
        (_before() | {"keys_runner": ""}, "keys_runner.json が空"),
        (_before() | {"keys_runner": ["A; rm -rf x"]}, "識別子の形が想定と違う"),
        # 1 つでもスタックの物と違う識別子なら、研究用と決めつけない。
        (
            _with(
                "endpoints",
                {"Id": "vpce-9", "Type": "Gateway", "Service": "com.amazonaws.ap-northeast-1.s3"},
            ),
            "一覧に無い物: endpoint:vpce-9",
        ),
        (_before() | {"stack_resources": []}, "中の物が 1 つも無い"),
        (_before() | {"caller": "arn:aws:iam::000000000000:user/other"}, "の管理者でない"),
    ],
)
def test_it_stops_without_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], outputs: dict[str, Any], shown: str
) -> None:
    assert _commands(_save(tmp_path / "before", outputs)) == 1
    out = capsys.readouterr().out
    assert shown in out
    assert not _aws_lines(out)


def test_a_policy_outside_the_list_on_a_listed_user_stops(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    outputs = _before()
    outputs["users"][1]["Inline"] = ["extra"]
    folder = _save(tmp_path / "before", outputs)
    label = "user-permission:odyssey-runner/インライン:extra"
    assert _commands(folder, "--seen", label) == 1  # 消す物の中なので、残すとは言えない
    assert label in capsys.readouterr().out


def test_a_thing_the_human_decided_to_keep_does_not_stop(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _save(tmp_path / "before", _with("buckets", "cf-templates-x"))
    assert _commands(folder, "--seen", "bucket:cf-templates-x") == 0
    out = capsys.readouterr().out
    assert "■ 人間が残すと決めた物（--seen）\n- bucket:cf-templates-x\n" in out
    assert "cf-templates-x" not in "".join(_aws_lines(out))


@pytest.mark.parametrize("caller", [ADMIN, ""])
def test_the_account_number_is_not_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caller: str
) -> None:
    """物理 ID の ARN にも、名前の中にもある口座の番号を伏せる。取得用の見分けは変わらない。"""
    outputs = _before()
    arn = "arn:aws:iam::000000000000:policy/"
    outputs["stack_resources"] += [
        {"Name": "Other", "Id": f"{arn}other"},
        {"Name": "RunnerPolicy", "Id": f"{arn}odyssey-mt5-probe-operator-policy"},
    ]
    outputs["buckets"].append("logs-000000000000-x")
    folder = _save(tmp_path / "before", outputs)
    if not caller:
        (folder / "caller.json").write_text("", encoding="utf-8")
    keep = ("--seen", "bucket:logs-<口座の番号>-x")
    for run in (_commands, _remaining):
        for more in ((), keep):
            assert run(folder, *more) == 1
            out = capsys.readouterr().out
            assert "000000000000" not in out
            hidden = "arn:aws:iam::<口座の番号>:policy/"
            assert f"stack-resource:Other（{hidden}other）" in out
            assert f"stack-resource:RunnerPolicy（{hidden}odyssey-mt5-probe-operator-" in out
            assert ("一覧に無い物: bucket:logs-<口座の番号>-x" in out) is not bool(more)


@pytest.mark.parametrize("stack", [True, False])
def test_the_caller_is_said_to_be_checked_only_with_the_stack(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], stack: bool
) -> None:
    outputs = _before() if stack else PROBE_OUTPUTS | {"buckets": ["odyssey-ledger-bucket"]}
    assert _commands(_save(tmp_path / "before", outputs)) == 0
    out = capsys.readouterr().out
    assert "【ツールが見た】残すはずの、封印の取得用の利用者が" in out
    assert ("【ツールが見た】実行した人が" in out) is stack
    assert ("実行した人を、管理者と比べていない" in out) is not stack


def test_a_failed_stack_deletion_is_not_repeated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    outputs = _before() | {"buckets": []}
    outputs["stacks"][0]["Status"] = "DELETE_FAILED"
    assert _commands(_save(tmp_path / "again", outputs)) == 1
    out = capsys.readouterr().out
    assert "DELETE_FAILED" in out
    (line,) = _aws_lines(out)
    assert line.startswith("aws cloudformation describe-stack-resources ")
    assert "retain" not in out


# --- 残りを数える ------------------------------------------------------------------------------


def test_the_count_commands_save_every_output_that_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "before"
    assert cli.main(["count-commands", "--folder", str(folder)]) == 0
    out = capsys.readouterr().out
    lines = _aws_lines(out)
    assert {Path(line.split(" > ")[1]).stem for line in lines} == _before().keys()
    for line in lines:
        assert re.match(r"aws \S+ (describe|list|get)-", line)
        assert " --region ap-northeast-1 > ~/odyssey_aws_removal/before/" in line
    # まとめて持ち帰る 1 行は、数える命令の後。この Mac では、指定したフォルダに展開される。
    assert out.index("tar -czf ~/odyssey_aws_removal_before.tar.gz ") > out.index(lines[-1])
    assert "\n/home/cloudshell-user/odyssey_aws_removal_before.tar.gz\n" in out
    assert f"tar -xzf ~/Downloads/odyssey_aws_removal_before.tar.gz -C {tmp_path}\n" in out


def test_no_command_names_a_profile(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """管理者の操作は CloudShell で行い、Mac に管理者の鍵を置かない。"""
    assert cli.main(["count-commands", "--folder", str(tmp_path / "new")]) == 0
    assert _commands(_save(tmp_path / "before", _before())) == 0
    assert "--profile" not in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["count-commands", "--profile", "x", "--folder", str(tmp_path / "new")])


def _remaining(folder: Path, *more: str) -> int:
    return cli.main(["remaining", "--folder", str(folder), *more])


def test_zero_only_when_everything_is_gone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 無くなった利用者・スタック・バケットを名前で読む命令は失敗し、空のファイルになる。
    gone = dict.fromkeys(("keys_runner", "keys_migrator", "stack_resources"), "")
    assert _remaining(_save(tmp_path / "after", PROBE_OUTPUTS | gone)) == 0
    assert "合格" in capsys.readouterr().out


@pytest.mark.parametrize("kind", [kind for kind in LISTED if kind not in INSIDE])
def test_each_listed_kind_is_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    """1 種類だけが残っていても、0 と読まない。"""
    everything = _before() | {"instances": [{"Id": "i-0x", "Project": "odyssey-compute"}]}
    names = {"access-key": "keys_runner"} | {
        one: name for one, (name, _, _) in counting._LISTS.items()
    }
    left = {names[kind]: everything[names[kind]]}
    if kind in {"access-key", "user"}:
        left["users"] = everything["users"]
    if kind == "access-key":
        left["keys_migrator"] = []
    assert _remaining(_save(tmp_path / "after", PROBE_OUTPUTS | left)) == 1
    assert f"残っている: {kind}:" in capsys.readouterr().out


@pytest.mark.parametrize("name", PROBE_OUTPUTS)
@pytest.mark.parametrize("broken", ["", "null", "{}", "An error occurred", None])
def test_an_output_that_cannot_be_read_is_not_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, broken: str | None
) -> None:
    folder = _save(tmp_path / "after", PROBE_OUTPUTS)
    if broken is None:
        (folder / f"{name}.json").unlink()
    else:
        (folder / f"{name}.json").write_text(broken, encoding="utf-8")
    assert _remaining(folder) == 1
    out = capsys.readouterr().out
    assert "確かめられない" in out
    assert "合格" not in out


def test_another_account_is_not_zero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """何も無い別の口座を数えても、0 と読まない。"""
    assert _remaining(_save(tmp_path / "after", PROBE_OUTPUTS | {"users": []})) == 1
    assert "違う口座" in capsys.readouterr().out


def test_an_unlisted_thing_left_is_shown_and_not_passed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _save(tmp_path / "after", PROBE_OUTPUTS | {"buckets": ["cf-templates-x"]})
    assert _remaining(folder) == 1
    assert "一覧に無い物: bucket:cf-templates-x" in capsys.readouterr().out
    assert _remaining(folder, "--seen", "bucket:cf-templates-x") == 0
    out = capsys.readouterr().out
    assert "■ 人間が残すと決めた物（--seen）\n- bucket:cf-templates-x\n" in out
    assert "合格" in out


def test_an_endpoint_that_was_not_in_the_stack_can_be_kept(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = {"Id": "vpce-9", "Type": "Gateway", "Service": "com.amazonaws.ap-northeast-1.s3"}
    before = _save(tmp_path / "before", _before())
    after = _save(tmp_path / "after", PROBE_OUTPUTS | {"endpoints": [other]})
    keep = ("--seen", "endpoint:vpce-9")
    # 前の数えが無いと見分けられないので、厳しい側に読み、見方を出す。
    assert _remaining(after, *keep) == 1
    assert "物理 ID" in capsys.readouterr().out
    assert _remaining(after, "--before", str(before)) == 1
    assert "一覧に無い物: endpoint:vpce-9" in capsys.readouterr().out
    assert _remaining(after, "--before", str(before), *keep) == 0
    # スタックの中にあった物は、残すとは言えない。
    ours = _save(tmp_path / "ours", PROBE_OUTPUTS | {"endpoints": [other | {"Id": "vpce-0a"}]})
    assert _remaining(ours, "--before", str(before), "--seen", "endpoint:vpce-0a") == 1


# --- 引数 --------------------------------------------------------------------------------------


def test_the_folder_must_be_new_and_outside_the_repository(tmp_path: Path) -> None:
    inside = str(REPO_ROOT / "aws_count")
    assert cli.main(["count-commands", "--folder", inside]) == 2
    assert cli.main(["count-commands", "--folder", str(tmp_path)]) == 2
    assert cli.main(["count-commands", "--folder", str(tmp_path / "a b")]) == 2
    assert cli.main(["remaining", "--folder", str(tmp_path / "none")]) == 2


@pytest.mark.parametrize(
    ("admin", "caller", "same"),
    [
        ("arn:aws:iam::1:root", "arn:aws:iam::1:root", True),
        ("arn:aws:iam::1:role/path/Admin", "arn:aws:sts::1:assumed-role/Admin/me", True),
        ("arn:aws:iam::1:role/Admin", "arn:aws:sts::2:assumed-role/Admin/me", False),
        ("arn:aws:iam::1:user/a", "arn:aws:iam::1:user/b", False),
    ],
)
def test_the_admin_may_be_a_role(admin: str, caller: str, same: bool) -> None:
    assert (counting._principal(admin) == counting._principal(caller)) is same
