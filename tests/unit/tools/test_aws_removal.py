"""研究用の AWS の資源を消す命令を出すツール（D71 §3.11.4）。人工の値だけを使い、AWS を呼ばない。"""

from __future__ import annotations

import ast
import json
import re
import shlex
from pathlib import Path
from typing import Any

import pytest

from tools.ops.aws_removal import cli, counting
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
    outputs["stacks"] = [{"Name": "odyssey-foundation", "Admin": ADMIN}]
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
        {"Name": name, "Id": f"physical-{name}"} for name in LISTED["stack-resource"]
    ]
    outputs["ledger_versions"] = [
        {"Key": "trial_ledger.jsonl", "VersionId": f"v{number}"} for number in range(1001)
    ]
    return outputs


def _save(folder: Path, outputs: dict[str, Any]) -> Path:
    folder.mkdir()
    for name, value in outputs.items():
        text = value if isinstance(value, str) and name != "caller" else json.dumps(value)
        (folder / f"{name}.json").write_text(text, encoding="utf-8")
    return folder


def _commands(folder: Path, *more: str) -> int:
    return cli.main(
        ["commands", "--profile", "admin", "--folder", str(folder), "--human-checked", *more]
    )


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
    assert len(LISTED["stack-resource"]) == 18
    for logical in re.findall(r"`([A-Z][A-Za-z0-9]+)`", table):
        assert logical in LISTED["stack-resource"] or logical in {"Resources", "Project"}
    assert LISTED.keys() == KINDS.keys()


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
        "s3api delete-objects",
        "s3api delete-objects",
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
        assert set(RESEARCH_NAME.findall(line.split(" --profile ")[0])) <= exact
        assert "*" not in line
    assert "--volume-id vol-0research " in script
    # 残す物として、画面には出る。
    assert "user:odyssey-mt5-probe-operator" in out


def test_every_version_of_the_ledger_is_in_the_files(tmp_path: Path) -> None:
    folder = _save(tmp_path / "before", _before())
    assert _commands(folder) == 0
    files = sorted(folder.glob("delete_versions_*.txt"))
    batches = [json.loads(path.read_text(encoding="utf-8"))["Objects"] for path in files]
    assert [len(batch) for batch in batches] == [1000, 1]
    assert [one for batch in batches for one in batch] == _before()["ledger_versions"]


def test_only_what_remains_is_deleted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """鍵とバケットを消した後に止まった場面。残りだけが、同じ順番で出る。"""
    outputs = _before() | {"buckets": [], "volumes": [], "keys_runner": [], "keys_migrator": []}
    outputs["ledger_versions"] = ""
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
    assert cli.main(["commands", "--profile", "admin", "--folder", str(folder)]) == 1
    out = capsys.readouterr().out
    assert not _aws_lines(out)
    assert not list(folder.glob("delete_versions_*"))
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
        (_before() | {"ledger_versions": ""}, "ledger_versions.json が空"),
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
    assert "cf-templates-x" not in "".join(_aws_lines(capsys.readouterr().out))


# --- 残りを数える ------------------------------------------------------------------------------


def test_the_count_commands_save_every_output_that_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "before"
    assert cli.main(["count-commands", "--profile", "admin", "--folder", str(folder)]) == 0
    lines = _aws_lines(capsys.readouterr().out)
    assert {Path(shlex.split(line)[-1]).stem for line in lines} == _before().keys()
    for line in lines:
        assert re.match(r"aws \S+ (describe|list|get)-", line)
        assert "--profile admin --region ap-northeast-1 > " in line


def _remaining(folder: Path, *more: str) -> int:
    return cli.main(["remaining", "--folder", str(folder), *more])


def test_zero_only_when_everything_is_gone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 無くなった利用者・スタック・バケットを名前で読む命令は失敗し、空のファイルになる。
    gone = dict.fromkeys(("keys_runner", "keys_migrator", "stack_resources", "ledger_versions"), "")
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


# --- 引数 --------------------------------------------------------------------------------------


@pytest.mark.parametrize("profile", ["odyssey-runner", "odyssey-mt5-probe", "a b", "$(x)"])
def test_a_profile_that_is_not_the_admin_is_refused(tmp_path: Path, profile: str) -> None:
    folder = str(tmp_path / "before")
    assert cli.main(["count-commands", "--profile", profile, "--folder", folder]) == 2


def test_the_folder_must_be_new_and_outside_the_repository(tmp_path: Path) -> None:
    inside = str(REPO_ROOT / "aws_count")
    assert cli.main(["count-commands", "--profile", "admin", "--folder", inside]) == 2
    assert cli.main(["count-commands", "--profile", "admin", "--folder", str(tmp_path)]) == 2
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
