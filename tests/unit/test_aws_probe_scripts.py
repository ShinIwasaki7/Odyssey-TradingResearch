"""取得道具（tools/survey/aws_mt5_probe）の、全期間取得（D12 付録 K-17）で問題になった
分岐の回帰テスト。

付録 K-17.4・K-17.6 の 3 件を、偽の ``aws`` コマンド（``PATH`` の先頭に置く。AWS には
一切つながない）で実際に通す。

1. ``38_full_fetch.sh`` のバケット名の乱数の行が、``set -euo pipefail`` の下で止まらないこと
   （以前は終了コード 141）。
2. ``90_teardown.sh`` が、消したバケットの 404 を自分で待って確かめること（以前は
   ``s3api wait bucket-not-exists`` が「Max attempts exceeded」で止まった）。403 を「無い」と
   扱わないこと。
3. ``20_prepare.sh`` が AWS CLI v2 の導入を SSM で送ること。PowerShell の分岐（入っていれば
   入れない・SHA-256・署名・msiexec）は ``pwsh`` があるとき（GitHub Actions の ubuntu-latest
   には入っている）だけ、偽の ``Invoke-WebRequest``・``Get-FileHash``・
   ``Get-AuthenticodeSignature``・``Start-Process``（msiexec）で通す。

実環境（AWS の S3 の応答、Windows Server の PowerShell 5.1・msiexec・Authenticode）での
確認ではない。
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "tools" / "survey" / "aws_mt5_probe"
BUCKET = "odyssey-mt5-probe-2026-10-16-abcd1234"
BUCKET_RE = re.compile(r"^odyssey-mt5-probe-2026-10-16-[a-z0-9]{8}$")
MSI_SHA256 = "ad07f9acd855f48ad016e63b2f0b4f87783c1b6524b86e966f4a6d21d01f524a"
# 起動（10_launch.sh）に渡す RDP の接続元の見本（文書の例に使うために予約された番号。RFC 5737）
RDP_CIDR = "203.0.113.25/32"

needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="bash が無い")

# 偽の aws。呼び出しを calls.jsonl に記録し、scenario.json の指定で応答する。
# head-bucket は scenario の "head" の列を 1 回ずつ使い、最後の値を繰り返す（"200"・"403"・"404"）。
FAKE_AWS = r"""
import json, os, sys
from pathlib import Path

d = Path(os.environ["FAKE_AWS_DIR"])
argv = sys.argv[1:]
args, i = [], 0
while i < len(argv):
    if argv[i] in ("--profile", "--region"):
        i += 2
        continue
    args.append(argv[i])
    i += 1
with (d / "calls.jsonl").open("a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\n")
sc = json.loads((d / "scenario.json").read_text(encoding="utf-8"))
cmd = " ".join(args[:2])


def opt(name):
    return args[args.index(name) + 1] if name in args else None


if cmd == "configure list-profiles":
    print("odyssey-mt5-probe")
elif args[0] == "ec2":
    q = opt("--query") or ""
    if q.startswith("length("):
        print(0)
    elif cmd == "ec2 describe-instances" and "--instance-ids" in args:
        print("203.0.113.10" if "PublicIpAddress" in q else "odyssey-mt5-probe")
    elif cmd == "ec2 run-instances":
        # 起動（10_launch.sh）。要求した CPU クレジットの方式を覚え、読み取りの応答に使う
        (d / "credits").write_text(opt("--credit-specification").split("=", 1)[1])
        print("i-0fake")
    elif cmd == "ec2 describe-instance-credit-specifications":
        print(sc.get("credits_applied") or (d / "credits").read_text())
    else:
        # 10_launch.sh の読み取りと作成の応答（最後の 1 つだけは 90_teardown.sh）
        print({
            "ec2 describe-images": "ami-0fake",
            "ec2 describe-vpcs": "vpc-0fake",
            "ec2 describe-instance-type-offerings": "ap-northeast-1a",
            "ec2 describe-subnets": "subnet-0fake",
            "ec2 create-security-group": "sg-0fake",
            "ec2 create-key-pair": "fake-key-material",
            # 片付け（90_teardown.sh）が探す、動いている機械
            "ec2 describe-instances": sc.get("instances", ""),
        }.get(cmd, ""))
elif cmd == "s3api create-bucket":
    print("{}")
elif cmd == "s3api head-bucket":
    seq = sc.get("head", ["404"])
    n = int((d / "head_n").read_text()) if (d / "head_n").exists() else 0
    (d / "head_n").write_text(str(n + 1))
    code = seq[min(n, len(seq) - 1)]
    if code == "200":
        print("{}")
    else:
        text = {"403": "Forbidden", "404": "Not Found"}[code]
        msg = f"An error occurred ({code}) when calling the HeadBucket operation: {text}"
        print("\n" + msg, file=sys.stderr)
        sys.exit(254)
elif cmd == "s3api wait":
    # 付録 K-17.6 の失敗の再現（以前の 90_teardown.sh が呼んでいた）
    print("\nWaiter BucketNotExists failed: Max attempts exceeded", file=sys.stderr)
    sys.exit(255)
elif cmd == "s3 cp":
    Path(args[3]).write_bytes((d / "manifest.json").read_bytes())
elif cmd == "s3api list-objects-v2":
    print("full/manifest.json")
elif cmd in ("s3 rm", "s3api delete-bucket"):
    pass
elif cmd == "ssm describe-instance-information":
    print("Online")
elif cmd == "ssm send-command":
    n = len(list(d.glob("ssm_*.json")))
    (d / f"ssm_{n:03d}.json").write_text(opt("--parameters"), encoding="utf-8")
    if sc.get("fail_send"):
        print("fake: send-command refused", file=sys.stderr)
        sys.exit(2)
    print(f"cmd-{n}")
elif cmd == "ssm get-command-invocation":
    # AWS CLI の導入のスクリプト（AWSCLIV2 を含む）だけ、
    # scenario の awscli_status・awscli_out で応答する
    n = int(opt("--command-id").split("-")[1])
    sent = (d / f"ssm_{n:03d}.json").read_text(encoding="utf-8")
    status, out = "Success", "ok"
    if "AWSCLIV2" in sent:
        status = sc.get("awscli_status", "Success")
        out = sc.get("awscli_out", "aws-cli: already installed, skip: aws-cli/2.38.1 Python/3.13")
    q = opt("--query")
    print({"Status": status, "StandardOutputContent": out}.get(q, "None"))
else:
    print("unexpected aws call: " + " ".join(args), file=sys.stderr)
    sys.exit(2)
"""


def _env(tmp_path: Path, scenario: dict[str, object]) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    aws = bin_dir / "aws"
    aws.write_text(f"#!{sys.executable}\n{FAKE_AWS}", encoding="utf-8")
    aws.chmod(0o755)
    sleep = bin_dir / "sleep"  # ssm_ps の 3 秒の待ちなどを飛ばす
    sleep.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    sleep.chmod(0o755)
    stub = bin_dir / "repo_py_stub"  # 90 の回収の照合（fullverify）の代わり。必ず成功する
    stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    stub.chmod(0o755)
    fake = tmp_path / "fake_aws"
    fake.mkdir()
    (fake / "scenario.json").write_text(json.dumps(scenario), encoding="utf-8")
    (fake / "manifest.json").write_bytes(b'{"fake": true}\n')
    (tmp_path / "probe_root" / "_state").mkdir(parents=True)
    (tmp_path / "home").mkdir()
    env = dict(os.environ)
    env.pop("MT5_INSTALLER_URL", None)
    # 起動（_launch）だけが渡す。ほかの台本は、渡さなくても動くことを同時に確かめる
    env.pop("PROBE_RDP_CIDR", None)
    env.update(
        PATH=f"{bin_dir}:{env['PATH']}",
        HOME=str(tmp_path / "home"),
        FAKE_AWS_DIR=str(fake),
        RESULT_ROOT=str(tmp_path / "probe_root"),
        FULL_ROOT=str(tmp_path / "oanda_mt5"),
        REPO_PY=str(stub),
        PY_MAC=sys.executable,
        S3_DELETE_WAIT_SECONDS="0",
    )
    return env


def _calls(tmp_path: Path) -> list[list[str]]:
    path = tmp_path / "fake_aws" / "calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def _state_dir(tmp_path: Path) -> Path:
    return tmp_path / "probe_root" / "_state"


def _write_state(tmp_path: Path) -> None:
    (_state_dir(tmp_path) / "state.env").write_text(
        f"INSTANCE_ID=i-0123\nLAUNCHED_AT_EPOCH={int(datetime.now(tz=UTC).timestamp())}\n"
        "LAUNCHED_AT_UTC=2026-10-16T00:00:00Z\nPROBE_DATE=2026-10-16\nRUN_KIND=fullfetch\n"
        "KEY_FILE=/nonexistent/key.pem\n",
        encoding="utf-8",
    )


def _run(script: str, args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPTS / script), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


# --- 1. 38_full_fetch.sh のバケット名の乱数（付録 K-17.4 の 2） ---------------------------------


@needs_bash
def test_random_suffix_succeeds_under_pipefail_and_passes_the_bucket_guard(tmp_path: Path) -> None:
    env = _env(tmp_path, {})
    lib = SCRIPTS / "lib.sh"
    # lib.sh は set -euo pipefail を有効にする。その下で 50 回作り、
    # どれも名前の規則を通ることを確かめる。
    script = (
        f'source "{lib}"\n'
        "[[ $- == *e* ]] && shopt -qo pipefail || exit 99\n"
        "for _ in $(seq 1 50); do\n"
        "  s=$(random_suffix8)\n"
        '  b="${S3_BUCKET_PREFIX}2026-10-16-${s}"\n'
        '  assert_probe_bucket "$b"\n'
        '  echo "$b"\n'
        "done\n"
    )
    r = subprocess.run(
        ["bash", "-c", script], env=env, capture_output=True, text=True, check=False, timeout=60
    )
    assert r.returncode == 0, (r.returncode, r.stderr)
    names = r.stdout.split()
    assert len(names) == 50
    assert all(BUCKET_RE.match(n) for n in names)
    assert len(set(names)) > 1  # 乱数であること（50 回がすべて同じにはならない）


@needs_bash
def test_old_random_line_fails_with_sigpipe_under_pipefail(tmp_path: Path) -> None:
    """以前の行が pipefail で 141 になることの確認（このテストが失敗の原因を固定している）。"""
    r = subprocess.run(
        [
            "bash",
            "-c",
            "set -euo pipefail\n"
            "x=\"$(LC_ALL=C tr -dc 'a-z0-9' </dev/urandom | head -c 8)\"\n"
            'echo "reached $x"\n',
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert r.returncode == 141
    assert "reached" not in r.stdout


@needs_bash
def test_full_fetch_execute_creates_a_valid_bucket_without_sigpipe(tmp_path: Path) -> None:
    """--execute でバケットの作成まで実際に通す（バケットの記録が無い状態。付録 K-17.4 の 2）。

    偽の aws は ssm send-command を拒むので、スクリプトはバケットの作成の後、
    最初の SSM の呼び出しで止まる。
    """
    env = _env(tmp_path, {"fail_send": True})
    _write_state(tmp_path)
    r = _run("38_full_fetch.sh", ["--pairs", "USDJPY", "--execute"], env)
    assert r.returncode not in (0, 141), (r.returncode, r.stderr)  # 141 なら乱数の行で止まった
    creates = [c for c in _calls(tmp_path) if c[:2] == ["s3api", "create-bucket"]]
    assert len(creates) == 1, r.stderr
    name = creates[0][creates[0].index("--bucket") + 1]
    assert BUCKET_RE.match(name)
    assert ["--create-bucket-configuration", "LocationConstraint=ap-northeast-1"] == creates[0][-2:]
    s3env = (_state_dir(tmp_path) / "s3_bucket.env").read_text(encoding="utf-8")
    assert f"S3_BUCKET={name}" in s3env and "FETCH_DATE=2026-10-16" in s3env
    assert "S3 の一時バケットを作った" in r.stderr
    assert any(c[:2] == ["ssm", "send-command"] for c in _calls(tmp_path))  # 作成の後の段まで進んだ
    # S3 の道具の確認: 20_prepare.sh が入れて版を記録した固定の場所の aws を、
    # PATH 上の aws より先に選び、実際に使う aws の場所と版を表示する（人間の決定 2026-10-17 の④）
    client = "\n".join(
        json.loads((tmp_path / "fake_aws" / "ssm_000.json").read_text(encoding="utf-8"))["commands"]
    )
    fixed = client.index(r'if (Test-Path "C:\Program Files\Amazon\AWSCLIV2\aws.exe")')
    assert fixed < client.index("elseif ($c) { $aws = $c.Source }")
    assert '"s3 client: $aws $((& $aws --version | Out-String).Trim())"' in client


# --- 2. 90_teardown.sh の S3 の削除の確認（付録 K-17.6） --------------------------------------


def _teardown_env(tmp_path: Path, head: list[str], attempts: int = 5) -> dict[str, str]:
    env = _env(tmp_path, {"head": head})
    env["S3_DELETE_WAIT_ATTEMPTS"] = str(attempts)
    sha = hashlib.sha256((tmp_path / "fake_aws" / "manifest.json").read_bytes()).hexdigest()
    (_state_dir(tmp_path) / "s3_bucket.env").write_text(
        f"S3_BUCKET={BUCKET}\nFETCH_DATE=2026-10-16\nCOLLECTED_MANIFEST_SHA256={sha}\n",
        encoding="utf-8",
    )
    return env


def _archived(tmp_path: Path) -> bool:
    state = _state_dir(tmp_path)
    return not (state / "s3_bucket.env").exists() and any(state.glob("s3_bucket.env.done-*"))


@needs_bash
def test_teardown_waits_for_404_after_delete_and_retries_through_403(tmp_path: Path) -> None:
    # 1 回目（消す前）は 200、消した後は 403・200・404 の順。404 で成功とし、記録を退避する。
    env = _teardown_env(tmp_path, ["200", "403", "200", "404"])
    r = _run("90_teardown.sh", ["--execute"], env)
    assert r.returncode == 0, r.stderr
    calls = _calls(tmp_path)
    assert ["s3api", "delete-bucket", "--bucket", BUCKET] in calls
    # 以前の待ち（Max attempts exceeded で止まった）は使わない
    assert not any(c[:2] == ["s3api", "wait"] for c in calls)
    heads = [c for c in calls if c[:2] == ["s3api", "head-bucket"]]
    # 消す前 1、待ち 3（403・200・404）。残りの確認は記録を退避した後なので head-bucket を呼ばない
    assert len(heads) == 1 + 3
    assert "（1/5 回目）: unknown: An error occurred (403)" in r.stderr
    assert "（2/5 回目）: exists" in r.stderr
    assert "無いことを確かめた（head-bucket が 404。3/5 回目）" in r.stderr
    assert "消した: S3 の一時バケット" in r.stderr
    assert _archived(tmp_path)
    assert "== 残りの確認" in r.stdout


@needs_bash
def test_teardown_stops_after_the_retry_limit_and_keeps_the_record(tmp_path: Path) -> None:
    env = _teardown_env(tmp_path, ["200", "403"], attempts=3)
    r = _run("90_teardown.sh", ["--execute"], env)
    assert r.returncode == 1, r.stderr
    assert "3 回確かめても 404 にならない" in r.stderr
    assert "（3/3 回目）" in r.stderr and "（4/3 回目）" not in r.stderr
    assert (_state_dir(tmp_path) / "s3_bucket.env").exists()  # もう一度実行できるよう記録を残す
    # 失敗でも残りの確認を表示する。バケットは 403 なので「不明」と出す（0 とは言わない）
    assert "== 残りの確認" in r.stdout
    assert f"試験の S3 の一時バケット: 不明（{BUCKET}" in r.stdout


@needs_bash
def test_teardown_rerun_with_404_archives_without_deleting(tmp_path: Path) -> None:
    # 付録 K-17.6 の 2 回目の実行と同じ状況: バケットは既に無い（404）。
    # 消す操作をせずに記録を退避する。
    env = _teardown_env(tmp_path, ["404"])
    r = _run("90_teardown.sh", ["--execute"], env)
    assert r.returncode == 0, r.stderr
    calls = _calls(tmp_path)
    assert not any(c[:2] in (["s3", "rm"], ["s3api", "delete-bucket"]) for c in calls)
    assert "head-bucket が 404。消し済み" in r.stderr
    assert _archived(tmp_path)


@needs_bash
def test_teardown_does_not_treat_403_as_deleted(tmp_path: Path) -> None:
    # 以前は head-bucket の失敗（403 を含む）をすべて「消し済み」と扱い、記録を退避していた。
    env = _teardown_env(tmp_path, ["403"])
    r = _run("90_teardown.sh", ["--execute"], env)
    assert r.returncode == 1
    assert "有無を確かめられない" in r.stderr
    assert (_state_dir(tmp_path) / "s3_bucket.env").exists()
    assert not any(c[:2] in (["s3", "rm"], ["s3api", "delete-bucket"]) for c in _calls(tmp_path))
    assert "== 残りの確認" in r.stdout


@needs_bash
def test_teardown_verify_reports_404_as_zero(tmp_path: Path) -> None:
    env = _teardown_env(tmp_path, ["404"])
    r = _run("90_teardown.sh", ["--verify"], env)
    assert r.returncode == 0, r.stderr
    assert f"試験の S3 の一時バケット: 0（{BUCKET} は無い。head-bucket が 404）" in r.stdout


# --- 3. 20_prepare.sh の AWS CLI v2 の導入（付録 K-17.4 の 1） ----------------------------------


def _prepare_scripts(tmp_path: Path) -> list[str]:
    """20_prepare.sh --execute が SSM で送った PowerShell（送った順）。"""
    out = []
    for p in sorted((tmp_path / "fake_aws").glob("ssm_*.json")):
        out.append("\n".join(json.loads(p.read_text(encoding="utf-8"))["commands"]))
    return out


def _awscli_ps(tmp_path: Path) -> str:
    env = _env(tmp_path, {})
    _write_state(tmp_path)
    r = _run("20_prepare.sh", ["--execute"], env)
    assert r.returncode == 0, r.stderr
    found = [s for s in _prepare_scripts(tmp_path) if "AWSCLIV2" in s]
    assert len(found) == 1, "AWS CLI の導入のスクリプトがちょうど 1 回送られる"
    assert "AWS CLI v2 を入れる" in r.stderr
    return found[0]


@needs_bash
def test_prepare_sends_the_awscli_install_with_pinned_url_hash_and_signature(
    tmp_path: Path,
) -> None:
    ps = _awscli_ps(tmp_path)
    assert "https://awscli.amazonaws.com/AWSCLIV2-2.38.1.msi" in ps
    assert f"if ($h -ne '{MSI_SHA256}')" in ps
    assert "Get-AuthenticodeSignature" in ps and "'Valid'" in ps
    assert "O=Amazon Web Services, Inc." in ps
    assert r"$cli = 'C:\Program Files\Amazon\AWSCLIV2\aws.exe'" in ps
    # 順序: 入っているかの確認 → 取得 → SHA-256 → 署名 → msiexec
    order = [
        "Test-Path -LiteralPath $cli",
        "Invoke-WebRequest",
        "Get-FileHash",
        "Get-AuthenticodeSignature",
        "msiexec.exe",
    ]
    pos = [ps.index(x) for x in order]
    assert pos == sorted(pos)


@needs_bash
def test_prepare_dry_run_shows_the_awscli_step_and_sends_nothing(tmp_path: Path) -> None:
    env = _env(tmp_path, {})
    _write_state(tmp_path)
    r = _run("20_prepare.sh", [], env)
    assert r.returncode == 0, r.stderr
    assert "AWS CLI v2" in r.stderr and MSI_SHA256 in r.stderr
    assert "  6. MT5 の端末: 入れない" in r.stderr
    assert not any(c[0] == "ssm" for c in _calls(tmp_path))


# PowerShell の分岐を偽の部品で通す（pwsh があるときだけ）。
# Windows のパスを一時フォルダに置き換える。
MOCKS_PS = r"""
function Invoke-WebRequest { param($Uri, $OutFile, [switch]$UseBasicParsing)
  Add-Content -LiteralPath $env:MOCK_LOG "download $Uri"
  Set-Content -LiteralPath $OutFile -Value 'fake msi' }
function Get-FileHash { param($Algorithm, $LiteralPath)
  Add-Content -LiteralPath $env:MOCK_LOG "hash $Algorithm"
  [pscustomobject]@{ Hash = $env:MOCK_HASH } }
function Get-AuthenticodeSignature { param($FilePath)
  Add-Content -LiteralPath $env:MOCK_LOG "signature"
  [pscustomobject]@{ Status = $env:MOCK_SIG_STATUS;
    SignerCertificate = [pscustomobject]@{ Subject = $env:MOCK_SIG_SUBJECT } } }
function Start-Process { param($FilePath, $ArgumentList, [switch]$Wait, [switch]$PassThru)
  Add-Content -LiteralPath $env:MOCK_LOG ("install " + $FilePath + " " + ($ArgumentList -join ' '))
  if ($env:MOCK_MSI_EXIT -eq '0') {
    Set-Content -LiteralPath $env:MOCK_CLI -Value "#!/bin/sh`necho '$env:MOCK_VERSION'"
    & chmod +x $env:MOCK_CLI }
  [pscustomobject]@{ ExitCode = [int]$env:MOCK_MSI_EXIT } }
"""

needs_pwsh = pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh が無い")
VERSION_OUT = "aws-cli/2.38.1 Python/3.13 Windows/2022"


def _run_awscli_ps(
    tmp_path: Path,
    *,
    installed: bool = False,
    hash_: str = MSI_SHA256,
    status: str = "Valid",
    subject: str = 'CN="Amazon Web Services, Inc.", O="Amazon Web Services, Inc.", C=US',
    msi_exit: int = 0,
    installed_script: str | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    ps = _awscli_ps(tmp_path / "prep")
    win = tmp_path / "win"
    (win / "probe").mkdir(parents=True)
    (win / "cli").mkdir()
    cli = win / "cli" / "aws.exe"
    ps = ps.replace(r"C:\Program Files\Amazon\AWSCLIV2\aws.exe", str(cli))
    ps = ps.replace(r"C:\probe\AWSCLIV2.msi", str(win / "probe" / "AWSCLIV2.msi"))
    assert "C:\\" not in ps
    if installed:
        cli.write_text(f"#!/bin/sh\necho '{VERSION_OUT}'\n", encoding="utf-8")
        cli.chmod(0o755)
    if installed_script is not None:  # 固定の場所に別の aws（版違い・壊れたもの）が入っている
        cli.write_text(f"#!/bin/sh\n{installed_script}\n", encoding="utf-8")
        cli.chmod(0o755)
    (win / "mocks.ps1").write_text(MOCKS_PS, encoding="utf-8")
    (win / "install.ps1").write_text(ps, encoding="utf-8")
    log = win / "mock.log"
    log.write_text("", encoding="utf-8")
    env = dict(os.environ)
    env.update(
        MOCK_LOG=str(log),
        MOCK_HASH=hash_.upper(),  # Windows の Get-FileHash は大文字。スクリプトが小文字にして比べる
        MOCK_SIG_STATUS=status,
        MOCK_SIG_SUBJECT=subject,
        MOCK_MSI_EXIT=str(msi_exit),
        MOCK_CLI=str(cli),
        MOCK_VERSION=VERSION_OUT,
    )
    r = subprocess.run(
        [
            "pwsh",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f". '{win / 'mocks.ps1'}'; . '{win / 'install.ps1'}'",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    return r, log.read_text(encoding="utf-8").splitlines()


@needs_bash
@needs_pwsh
def test_awscli_ps_installs_after_hash_and_signature_checks(tmp_path: Path) -> None:
    r, log = _run_awscli_ps(tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert log[0] == "download https://awscli.amazonaws.com/AWSCLIV2-2.38.1.msi"
    assert log[1:3] == ["hash SHA256", "signature"]
    assert log[3].startswith("install msiexec.exe /i ") and log[3].endswith(" /qn /norestart")
    assert "aws-cli: installed: aws-cli/2.38.1" in r.stdout


@needs_bash
@needs_pwsh
def test_awscli_ps_skips_when_already_installed(tmp_path: Path) -> None:
    r, log = _run_awscli_ps(tmp_path, installed=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert log == []
    assert "aws-cli: already installed, skip: aws-cli/2.38.1" in r.stdout


@needs_bash
@needs_pwsh
@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"hash_": "0" * 64}, "SHA-256 mismatch"),
        ({"status": "HashMismatch"}, "signature status: HashMismatch"),
        ({"subject": "CN=Someone Else, O=Someone Else"}, "signer: CN=Someone Else"),
    ],
)
def test_awscli_ps_refuses_to_install_an_unverified_msi(
    tmp_path: Path, kwargs: dict[str, Any], message: str
) -> None:
    r, log = _run_awscli_ps(tmp_path, **kwargs)
    assert r.returncode != 0
    assert message in r.stdout + r.stderr
    assert not any(x.startswith("install ") for x in log)


@needs_bash
@needs_pwsh
def test_awscli_ps_fails_when_msiexec_fails(tmp_path: Path) -> None:
    r, log = _run_awscli_ps(tmp_path, msi_exit=1603)
    assert r.returncode != 0
    assert "msiexec exit 1603: install failed" in r.stdout + r.stderr
    assert "AWSCLI_RESTART_REQUIRED" not in r.stdout  # 通常の失敗は再起動が必要とは表示しない


@needs_bash
@needs_pwsh
def test_awscli_ps_stops_on_3010_and_reports_restart_required(tmp_path: Path) -> None:
    # 人間の決定 2026-10-17 の③: 3010 は「導入済み・再起動が必要」と区別して表示し、止まる
    r, log = _run_awscli_ps(tmp_path, msi_exit=3010)
    assert r.returncode != 0
    assert "AWSCLI_RESTART_REQUIRED: msiexec exit 3010 (installed, restart required)" in r.stdout
    assert "msiexec exit 3010: installed, restart required" in r.stdout + r.stderr
    assert "aws-cli: installed:" not in r.stdout  # 続行して版の確認へ進まない
    assert sum(x.startswith("install ") for x in log) == 1  # 入れ直し・再起動の操作をしない


# --- 20_prepare.sh の側（SSM の応答を偽の aws で返す） ---


def _prepare_with(tmp_path: Path, scenario: dict[str, object]) -> subprocess.CompletedProcess[str]:
    env = _env(tmp_path, scenario)
    _write_state(tmp_path)
    return _run("20_prepare.sh", ["--execute"], env)


def _sent_after_awscli(tmp_path: Path) -> list[str]:
    scripts = _prepare_scripts(tmp_path)
    i = next(k for k, s in enumerate(scripts) if "AWSCLIV2" in s)
    return scripts[i + 1 :]


@needs_bash
def test_prepare_stops_on_3010_and_guides_a_human_restart(tmp_path: Path) -> None:
    out = (
        "AWSCLI_RESTART_REQUIRED: msiexec exit 3010 (installed, restart required). "
        "Not restarting or continuing automatically."
    )
    r = _prepare_with(tmp_path, {"awscli_status": "Failed", "awscli_out": out})
    assert r.returncode == 1
    assert "導入済み・再起動が必要（msiexec の終了コード 3010。導入の失敗ではない）" in r.stderr
    assert "自動では再起動も続行もしない" in r.stderr
    assert "人間が Windows を再起動した後に、20_prepare.sh --execute をもう一度実行する" in r.stderr
    assert "導入に失敗した" not in r.stderr
    assert _sent_after_awscli(tmp_path) == []  # 道具の配置などへ続行しない
    calls = _calls(tmp_path)
    assert not any("reboot" in " ".join(c).lower() for c in calls)  # 再起動の操作をしない


@needs_bash
def test_prepare_stops_on_an_ordinary_install_failure(tmp_path: Path) -> None:
    r = _prepare_with(
        tmp_path, {"awscli_status": "Failed", "awscli_out": "msiexec exit 1603: install failed"}
    )
    assert r.returncode == 1
    assert "AWS CLI v2 の導入に失敗した" in r.stderr
    assert "再起動が必要" not in r.stderr
    assert _sent_after_awscli(tmp_path) == []


@needs_bash
@pytest.mark.parametrize(
    ("awscli_out", "expected"),
    [
        (
            "aws-cli: already installed, skip: aws-cli/2.31.7 Python/3.13 Windows/2022",
            "使う AWS CLI の版: aws-cli/2.31.7（導入済みのものを使う。入れ直していない）",
        ),
        (
            "aws-cli msi: sha256 ok, signature Valid (CN=x)\n"
            "aws-cli: installed: aws-cli/2.38.1 Python/3.13 Windows/2022",
            "使う AWS CLI の版: aws-cli/2.38.1（今回入れた。固定の版 2.38.1）",
        ),
    ],
)
def test_prepare_logs_the_exact_awscli_version_in_use(
    tmp_path: Path, awscli_out: str, expected: str
) -> None:
    # 人間の決定 2026-10-17 の④: 導入済みでも新規でも、実際に使う正確な版をログに残す
    r = _prepare_with(tmp_path, {"awscli_out": awscli_out})
    assert r.returncode == 0, r.stderr
    assert expected in r.stderr
    assert _sent_after_awscli(tmp_path)  # 版を記録した後、道具の配置へ進む


# --- 20_prepare.sh の自動の停止の予約し直し（人間の決定 2026-10-17 の (A)。付録 K-18 の⑤） ---


def _launched_at(tmp_path: Path) -> int:
    text = (_state_dir(tmp_path) / "state.env").read_text(encoding="utf-8")
    m = re.search(r"LAUNCHED_AT_EPOCH=(\d+)", text)
    assert m is not None
    return int(m.group(1))


def _autostop_scripts(tmp_path: Path) -> list[str]:
    return [s for s in _prepare_scripts(tmp_path) if "FromUnixTimeSeconds" in s]


@needs_bash
def test_prepare_restores_the_autostop_after_a_3010_restart(tmp_path: Path) -> None:
    """3010 で止まる → 人間が再起動（予約が消える）→ 再実行で同じ時刻に予約し直す。"""
    out_3010 = "AWSCLI_RESTART_REQUIRED: msiexec exit 3010 (installed, restart required)."
    first = _prepare_with(tmp_path, {"awscli_status": "Failed", "awscli_out": out_3010})
    assert first.returncode == 1
    deadline = _launched_at(tmp_path) + 16200  # 起動 + 4 時間 30 分
    scripts = _prepare_scripts(tmp_path)
    stops = _autostop_scripts(tmp_path)
    assert len(stops) == 1
    # 予約し直しは AWS CLI の導入より前（3010 で止まる回にも予約が入る）
    awscli_at = next(i for i, s in enumerate(scripts) if "AWSCLIV2" in s)
    assert scripts.index(stops[0]) < awscli_at
    # 再起動の後の再実行（同じ起動。状態のファイルと偽の aws の記録は同じ）
    (tmp_path / "fake_aws" / "scenario.json").write_text("{}", encoding="utf-8")
    env = _env(tmp_path / "rerun", {})
    env.update(RESULT_ROOT=str(tmp_path / "probe_root"), FAKE_AWS_DIR=str(tmp_path / "fake_aws"))
    second = _run("20_prepare.sh", ["--execute"], env)
    assert second.returncode == 0, second.stderr
    stops = _autostop_scripts(tmp_path)
    assert len(stops) == 2  # 実行のたびに予約し直す
    for s in stops:
        assert f"FromUnixTimeSeconds({deadline})" in s  # 時刻は 2 回とも同じ（冪等）
        assert s.index('cmd /c "shutdown /a') < s.index("shutdown /s /t $t")  # 既存の予約を取り消す
    assert "Windows の中の自動の停止を" in second.stderr
    assert "に予約し直す" in second.stderr


@needs_bash
def test_prepare_dry_run_shows_the_autostop_time(tmp_path: Path) -> None:
    env = _env(tmp_path, {})
    _write_state(tmp_path)
    r = _run("20_prepare.sh", [], env)
    assert r.returncode == 0, r.stderr
    expected = datetime.fromtimestamp(_launched_at(tmp_path) + 16200, tz=UTC)
    assert f"自動の停止を {expected.strftime('%Y-%m-%dT%H:%M:%SZ')}（起動 + 270 分）" in r.stderr
    assert not any(c[0] == "ssm" for c in _calls(tmp_path))


MOCKS_SHUTDOWN_PS = r"""
function shutdown { Add-Content -LiteralPath $env:MOCK_LOG ("shutdown " + ($args -join ' '))
  $global:LASTEXITCODE = 0 }
function cmd { Add-Content -LiteralPath $env:MOCK_LOG ("cmd " + ($args -join ' '))
  $global:LASTEXITCODE = 0 }
"""


def _run_autostop_ps(tmp_path: Path, at: int) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    env = _env(tmp_path / "prep", {})
    _write_state(tmp_path / "prep")
    r = _run("20_prepare.sh", ["--execute"], env)
    assert r.returncode == 0, r.stderr
    (ps,) = _autostop_scripts(tmp_path / "prep")
    ps = re.sub(r"FromUnixTimeSeconds\(\d+\)", f"FromUnixTimeSeconds({at})", ps)
    win = tmp_path / "win"
    win.mkdir()
    (win / "mocks.ps1").write_text(MOCKS_SHUTDOWN_PS, encoding="utf-8")
    (win / "autostop.ps1").write_text(ps, encoding="utf-8")
    log = win / "mock.log"
    log.write_text("", encoding="utf-8")
    penv = dict(os.environ, MOCK_LOG=str(log))
    p = subprocess.run(
        [
            "pwsh",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f". '{win / 'mocks.ps1'}'; . '{win / 'autostop.ps1'}'",
        ],
        env=penv,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    return p, log.read_text(encoding="utf-8").splitlines()


@needs_bash
@needs_pwsh
def test_autostop_ps_cancels_then_schedules_the_remaining_seconds(tmp_path: Path) -> None:
    at = int(datetime.now(tz=UTC).timestamp()) + 3600
    r, log = _run_autostop_ps(tmp_path, at)
    assert r.returncode == 0, r.stdout + r.stderr
    assert log[0] == "cmd /c shutdown /a >nul 2>&1"
    m = re.fullmatch(r"shutdown /s /t (\d+) /c odyssey-mt5-probe auto stop .*", log[1])
    assert m is not None, log
    assert 3500 <= int(m.group(1)) <= 3600
    assert "auto stop scheduled:" in r.stdout


@needs_bash
@needs_pwsh
def test_autostop_ps_refuses_when_the_time_has_passed(tmp_path: Path) -> None:
    at = int(datetime.now(tz=UTC).timestamp()) - 10
    r, log = _run_autostop_ps(tmp_path, at)
    assert r.returncode != 0
    assert "auto stop time already reached or too close" in r.stdout + r.stderr
    assert log == []  # 既存の予約も取り消さない


# --- 第 5 巡の指摘: 人間が決めた値・条件をテストで固定する（実装の振る舞いは変えない） ---


@needs_bash
@needs_pwsh
def test_awscli_ps_keeps_an_installed_2x_of_another_version(tmp_path: Path) -> None:
    # 決定④: 正常に動く 2.x なら版を問わず入れ直さない（固定の版 2.38.1 でなくてもよい）
    r, log = _run_awscli_ps(
        tmp_path, installed_script="echo 'aws-cli/2.31.7 Python/3.12 Windows/2022'"
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert log == []  # 取得・検証・msiexec のどれも呼ばない
    assert "aws-cli: already installed, skip: aws-cli/2.31.7" in r.stdout


@needs_bash
@needs_pwsh
@pytest.mark.parametrize(
    "installed_script",
    [
        "echo 'aws-cli/1.29.0 Python/3.11 Windows/10 botocore/1.31.0'",  # 1.x は 2.x ではない
        # 2.x の版を出すが終了コード 1（正常に動かない）。終了コードの確認が無いと、
        # 版の文字列だけで「導入済み」と扱われてしまう（人間のレビュー 2026-10-17 の P1）
        "echo 'aws-cli/2.31.7 Python/3.12 Windows/2022'; exit 1",
    ],
)
def test_awscli_ps_reinstalls_when_the_installed_one_is_not_a_working_2x(
    tmp_path: Path, installed_script: str
) -> None:
    r, log = _run_awscli_ps(tmp_path, installed_script=installed_script)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "already installed" not in r.stdout
    assert log[0] == "download https://awscli.amazonaws.com/AWSCLIV2-2.38.1.msi"
    assert any(x.startswith("install msiexec.exe /i ") for x in log)
    assert "aws-cli: installed: aws-cli/2.38.1" in r.stdout  # 新しく入れるのは 2.38.1


@needs_bash
def test_delete_wait_defaults_are_10_seconds_and_30_attempts(tmp_path: Path) -> None:
    # 決定①: 間隔 10 秒・最大 30 回。テストの他の箇所は環境変数で短くしているので、
    # 既定値をここで固定する
    env = _env(tmp_path, {})
    env.pop("S3_DELETE_WAIT_SECONDS", None)
    env.pop("S3_DELETE_WAIT_ATTEMPTS", None)
    lib = SCRIPTS / "lib.sh"
    r = subprocess.run(
        ["bash", "-c", f'source "{lib}"; echo "$S3_DELETE_WAIT_SECONDS $S3_DELETE_WAIT_ATTEMPTS"'],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["10", "30"]


@needs_bash
@needs_pwsh
def test_autostop_ps_refuses_when_less_than_60_seconds_remain(tmp_path: Path) -> None:
    # 残り 30 秒（60 秒未満）では予約しない。既存の予約も取り消さない
    at = int(datetime.now(tz=UTC).timestamp()) + 30
    r, log = _run_autostop_ps(tmp_path, at)
    assert r.returncode != 0
    assert "auto stop time already reached or too close" in r.stdout + r.stderr
    assert log == []


@needs_bash
@needs_pwsh
def test_autostop_ps_schedules_when_more_than_60_seconds_remain(tmp_path: Path) -> None:
    at = int(datetime.now(tz=UTC).timestamp()) + 150
    r, log = _run_autostop_ps(tmp_path, at)
    assert r.returncode == 0, r.stdout + r.stderr
    m = re.fullmatch(r"shutdown /s /t (\d+) /c .*", log[1])
    assert m is not None, log
    assert 60 <= int(m.group(1)) <= 150


# --- 作業上限の延長（96_extend_limits.sh。人間の明示の決定の後だけ。D15 §2.6） ---

DECISION_TEXT = (
    "切り替えを行いました。作業が完了するまで続けてたいです。ただし1時間おきにチェックして"
    "進捗状況を確認し、見込み時間及び総費用を概算して私に報告し承認を得てください\n"
)


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_sealed_state(tmp_path: Path, launched: int) -> None:
    (_state_dir(tmp_path) / "state.env").write_text(
        f"INSTANCE_ID=i-0123\nLAUNCHED_AT_EPOCH={launched}\nLAUNCHED_AT_UTC={_iso(launched)}\n"
        f"DEADLINE_UTC={_iso(launched + 10800)}\nPROBE_DATE=2026-10-31\nRUN_KIND=sealed-bulk\n",
        encoding="utf-8",
    )


def _limits(env: dict[str, str]) -> tuple[int, int, int]:
    """lib.sh の load_state の後の 3 つの期限（打ち切り・終了・自動の停止）。"""
    r = subprocess.run(
        [
            "bash",
            "-c",
            f'source "{SCRIPTS / "lib.sh"}"; load_state; '
            'echo "$CUTOFF_AT_EPOCH $DEADLINE_AT_EPOCH $SHUTDOWN_AT_EPOCH"',
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert r.returncode == 0, r.stderr
    a, b, c = r.stdout.split()
    return int(a), int(b), int(c)


def _extend_env(tmp_path: Path) -> tuple[dict[str, str], int, Path]:
    env = _env(tmp_path, {})
    launched = int(datetime.now(tz=UTC).timestamp()) - 90 * 60
    _write_sealed_state(tmp_path, launched)
    decision = tmp_path / "decision.txt"
    decision.write_text(DECISION_TEXT, encoding="utf-8")
    # 取得の動作中の検査（pgrep）を、この機械で動いている本物の取得に反応しない名前にする
    env["PROBE_FETCH_PGREP_PATTERN"] = f"fake_fetch_{tmp_path.name}[.]sh"
    return env, launched, decision


def _extended(launched: int) -> tuple[int, int, int]:
    """延長の後の打ち切り・終了・自動の停止（起動 + 4 時間・5 時間・5 時間 30 分）。"""
    return launched + 4 * 3600, launched + 5 * 3600, launched + 5 * 3600 + 1800


def _extend_args(decision: Path, cutoff: int, deadline: int, shutdown: int) -> list[str]:
    return [
        "--cutoff-until",
        _iso(cutoff),
        "--deadline-until",
        _iso(deadline),
        "--shutdown-until",
        _iso(shutdown),
        "--decision-file",
        str(decision),
    ]


@needs_bash
def test_limits_without_extension_are_the_defaults(tmp_path: Path) -> None:
    env, launched, _ = _extend_env(tmp_path)
    assert _limits(env) == (launched + 7200, launched + 10800, launched + 12600)
    # 環境変数では上書きできない
    env.update(EXTEND_DEADLINE_AT_EPOCH="9999999999", EXTEND_COUNT="1")
    assert _limits(env) == (launched + 7200, launched + 10800, launched + 12600)


@needs_bash
def test_extend_replaces_the_three_limits_and_keeps_the_launch_record(tmp_path: Path) -> None:
    env, launched, decision = _extend_env(tmp_path)
    state = _state_dir(tmp_path) / "state.env"
    before = state.read_text(encoding="utf-8")
    cutoff, deadline, shutdown = _extended(launched)
    args = [*_extend_args(decision, cutoff, deadline, shutdown), "--execute"]
    r = _run("96_extend_limits.sh", args, env)
    assert r.returncode == 0, r.stderr
    assert _limits(env) == (cutoff, deadline, shutdown)
    after = state.read_text(encoding="utf-8")
    # 起動の記録（起動の時刻・既定の終了の時刻・起動の種類）は書き換えない
    for line in before.splitlines():
        assert line in after.splitlines()
    assert "EXTEND_COUNT=1" in after
    assert f"EXTEND_1_DEADLINE_UTC={_iso(deadline)}" in after
    assert f"EXTEND_1_PREV_DEADLINE_UTC={_iso(launched + 10800)}" in after
    assert "EXTEND_1_RUN_KIND=sealed-bulk" in after
    sha = hashlib.sha256(DECISION_TEXT.encode("utf-8")).hexdigest()
    assert f"EXTEND_1_DECISION_SHA256={sha}" in after
    copy = _state_dir(tmp_path) / "extend_1_decision.txt"
    assert copy.read_text(encoding="utf-8") == DECISION_TEXT
    # 状態のファイルは ASCII のまま（lib.sh の sed・grep が多バイトの文字で止まらない）。
    # 原文は base64 で戻せる
    after.encode("ascii")
    m = re.search(r"^EXTEND_1_DECISION_B64=(\S+)$", after, re.MULTILINE)
    assert m is not None
    assert base64.b64decode(m.group(1)).decode("utf-8") == DECISION_TEXT
    # Windows の自動の停止を新しい時刻に予約し直した（取り消しの後に予約）
    (ps,) = _autostop_scripts(tmp_path)
    assert f"FromUnixTimeSeconds({shutdown})" in ps
    assert ps.index('cmd /c "shutdown /a') < ps.index("shutdown /s /t $t")
    assert "(launch + 330m, rescheduled)" in ps
    # 20_prepare.sh の予約し直しも延長の値を使う
    r2 = _run("20_prepare.sh", [], env)
    assert r2.returncode == 0, r2.stderr
    assert f"自動の停止を {_iso(shutdown)}（起動 + 330 分）" in r2.stderr
    # 2 回目の延長は回数が増え、今の期限より前への「延長」は拒否する
    r3 = _run(
        "96_extend_limits.sh",
        [*_extend_args(decision, cutoff, deadline - 60, shutdown), "--execute"],
        env,
    )
    assert r3.returncode != 0
    assert "今の期限" in r3.stderr
    r4 = _run(
        "96_extend_limits.sh",
        [*_extend_args(decision, cutoff + 600, deadline + 600, shutdown + 600), "--execute"],
        env,
    )
    assert r4.returncode == 0, r4.stderr
    assert "EXTEND_COUNT=2" in state.read_text(encoding="utf-8")
    assert _limits(env) == (cutoff + 600, deadline + 600, shutdown + 600)


@needs_bash
@pytest.mark.parametrize("which", ["cutoff", "deadline", "shutdown"])
def test_extend_refuses_a_time_before_the_default(tmp_path: Path, which: str) -> None:
    env, launched, decision = _extend_env(tmp_path)
    state = _state_dir(tmp_path) / "state.env"
    before = state.read_text(encoding="utf-8")
    t = {"cutoff": launched + 7200, "deadline": launched + 10800, "shutdown": launched + 12600}
    t[which] -= 60  # 既定より 1 分前
    r = _run(
        "96_extend_limits.sh",
        [*_extend_args(decision, t["cutoff"], t["deadline"], t["shutdown"]), "--execute"],
        env,
    )
    assert r.returncode != 0
    assert "既定" in r.stderr and "短縮に使えない" in r.stderr
    assert state.read_text(encoding="utf-8") == before
    assert not any(c[0] == "ssm" for c in _calls(tmp_path))


@needs_bash
def test_extend_dry_run_writes_nothing_and_shows_the_cost(tmp_path: Path) -> None:
    env, launched, decision = _extend_env(tmp_path)
    state = _state_dir(tmp_path) / "state.env"
    before = state.read_text(encoding="utf-8")
    cutoff, deadline, shutdown = _extended(launched)
    r = _run("96_extend_limits.sh", _extend_args(decision, cutoff, deadline, shutdown), env)
    assert r.returncode == 0, r.stderr
    assert "(dry-run)" in r.stderr
    assert f"→ {_iso(deadline)}" in r.stderr
    assert "CPU の無制限の追加分（起動から自動の停止まで 5.50 時間" in r.stderr
    assert "この起動の見込み" in r.stderr
    assert "この起動の上限の合計" in r.stderr
    assert state.read_text(encoding="utf-8") == before
    assert not (_state_dir(tmp_path) / "extend_1_decision.txt").exists()
    assert not any(c[0] in ("ssm", "ec2") for c in _calls(tmp_path))
    assert _limits(env) == (launched + 7200, launched + 10800, launched + 12600)


@needs_bash
def test_extend_refuses_while_the_fetch_is_running(tmp_path: Path) -> None:
    env, launched, decision = _extend_env(tmp_path)
    state = _state_dir(tmp_path) / "state.env"
    before = state.read_text(encoding="utf-8")
    fetch = tmp_path / f"fake_fetch_{tmp_path.name}.sh"
    fetch.write_text("#!/bin/sh\n/bin/sleep 30\n", encoding="utf-8")
    fetch.chmod(0o755)
    proc = subprocess.Popen(["/bin/sh", str(fetch)])
    try:
        args = [*_extend_args(decision, *_extended(launched)), "--execute"]
        r = _run("96_extend_limits.sh", args, env)
    finally:
        proc.kill()
        proc.wait()
    assert r.returncode != 0
    assert "取得（39_sealed_fetch.sh）が動いている" in r.stderr
    assert state.read_text(encoding="utf-8") == before
    assert not any(c[0] == "ssm" for c in _calls(tmp_path))


@needs_bash
@pytest.mark.parametrize("exclusive_mkdir", [True, False], ids=["mkdir", "non_exclusive_mkdir"])
def test_save_state_from_two_processes_keeps_every_update(
    tmp_path: Path, exclusive_mkdir: bool
) -> None:
    env, _, _ = _extend_env(tmp_path)
    if not exclusive_mkdir:
        # 既にあっても成功を返す mkdir コマンドに差し替える。Ubuntu 26.04 の
        # Rust 版 coreutils（uutils 0.10.0）の mkdir は、2 つのプロセスが同時に
        # 作ると両方に成功を返すことがあり、CI で 2 つが同時にロックを持って
        # rmdir が失敗した。ロックが mkdir コマンドの排他に頼っていないことを、
        # どの機械でも確かめる。
        real_mkdir = shutil.which("mkdir")
        assert real_mkdir is not None
        shim = tmp_path / "bin" / "mkdir"
        shim.write_text(f'#!/bin/sh\nexec "{real_mkdir}" -p "$@"\n', encoding="utf-8")
        shim.chmod(0o755)
    writer = (
        f'source "{SCRIPTS / "lib.sh"}"; '
        'for i in $(seq 1 40); do save_state "K_${W}_${i}" "$i"; done'
    )
    procs = [
        subprocess.Popen(["bash", "-c", writer], env={**env, "W": w}, stderr=subprocess.PIPE)
        for w in ("A", "B")
    ]
    for pr in procs:
        _, err = pr.communicate(timeout=120)
        assert pr.returncode == 0, err
    text = (_state_dir(tmp_path) / "state.env").read_text(encoding="utf-8")
    for w in ("A", "B"):
        for i in range(1, 41):
            assert f"K_{w}_{i}={i}" in text.splitlines()
    assert "LAUNCHED_AT_EPOCH=" in text
    assert not (_state_dir(tmp_path) / "state.env.lock").exists()


@needs_bash
def test_save_state_stops_at_once_when_the_lock_cannot_be_made(tmp_path: Path) -> None:
    # Python が異常終了したとき（終了コード 1）を「ロックが既にある」と読まず、待たずに止まる
    env, _, _ = _extend_env(tmp_path)
    broken = tmp_path / "bin" / "broken_python"
    broken.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    broken.chmod(0o755)
    before = (_state_dir(tmp_path) / "state.env").read_text(encoding="utf-8")
    r = subprocess.run(
        ["bash", "-c", f'source "{SCRIPTS / "lib.sh"}"; save_state K_X 1'],
        env={**env, "PY_MAC": str(broken)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode != 0
    assert "を作れない（終了コード 1）" in r.stderr
    assert "30 秒取れない" not in r.stderr
    assert (_state_dir(tmp_path) / "state.env").read_text(encoding="utf-8") == before
    assert not (_state_dir(tmp_path) / "state.env.lock").exists()


# --- 封印の取得の起動の CPU クレジット（人間の決定 2026-10-31。D15 §0.5.13） ---


_CREDITS = [
    ("sealed-bulk", "unlimited"),
    ("sealed-periodic", "unlimited"),
    ("fullfetch", "standard"),
]


def _launch(
    tmp_path: Path,
    kind: str,
    args: list[str],
    scenario: dict[str, object] | None = None,
    rdp_cidr: str | None = RDP_CIDR,
) -> subprocess.CompletedProcess[str]:
    env = _env(tmp_path, scenario or {})
    env["PROBE_RUN_KIND"] = kind
    if rdp_cidr is not None:
        env["PROBE_RDP_CIDR"] = rdp_cidr
    return _run("10_launch.sh", args, env)


def _state_values(tmp_path: Path) -> dict[str, str]:
    text = (_state_dir(tmp_path) / "state.env").read_text(encoding="utf-8")
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


@needs_bash
@pytest.mark.parametrize(("kind", "credits"), _CREDITS)
def test_launch_dry_run_shows_the_credit_mode_and_starts_nothing(
    tmp_path: Path, kind: str, credits: str
) -> None:
    r = _launch(tmp_path, kind, [])
    assert r.returncode == 0, r.stderr
    label = "無制限（unlimited" if credits == "unlimited" else "標準（standard）"
    assert f"CPU クレジット: {label}" in r.stderr
    called = {" ".join(c[:2]) for c in _calls(tmp_path)}
    assert not called & {"ec2 run-instances", "ec2 create-security-group", "ec2 create-key-pair"}
    assert not (_state_dir(tmp_path) / "state.env").exists()


@needs_bash
@pytest.mark.parametrize(("kind", "credits"), _CREDITS)
def test_launch_uses_unlimited_only_for_the_sealed_kinds_and_records_it(
    tmp_path: Path, kind: str, credits: str
) -> None:
    r = _launch(tmp_path, kind, ["--execute"])
    assert r.returncode == 0, r.stderr
    runs = [c for c in _calls(tmp_path) if c[:2] == ["ec2", "run-instances"]]
    assert len(runs) == 1
    assert runs[0][runs[0].index("--credit-specification") + 1] == f"CpuCredits={credits}"
    state = _state_values(tmp_path)
    assert state["RUN_KIND"] == kind
    assert state["CPU_CREDITS"] == credits
    assert state["CPU_CREDITS_APPLIED"] == credits
    assert state["INSTANCE_ID"] == "i-0fake"
    assert "LAUNCHED_AT_EPOCH" in state
    assert f"CPU クレジット: {credits}（要求どおり）" in r.stderr


@needs_bash
def test_launch_reports_when_the_applied_credit_mode_differs(tmp_path: Path) -> None:
    r = _launch(tmp_path, "sealed-bulk", ["--execute"], {"credits_applied": "standard"})
    assert r.returncode == 0, r.stderr
    assert "注意: CPU クレジットが要求（unlimited）と違う: standard" in r.stderr
    assert _state_values(tmp_path)["CPU_CREDITS_APPLIED"] == "standard"


def _lib(env: dict[str, str], code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", f'source "{SCRIPTS / "lib.sh"}"; {code}'],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


@needs_bash
def test_the_sealed_upper_bound_with_unlimited_credits_stays_within_the_cost_cap(
    tmp_path: Path,
) -> None:
    r = _lib(_env(tmp_path, {}), "print_run_kind_costs")
    assert r.returncode == 0, r.stderr
    lines = {ln.split(":")[0].strip(): ln for ln in r.stdout.splitlines()}
    assert "CPU クレジット unlimited" in lines["sealed-bulk"]
    assert "→ 上限 2.00 の内" in lines["sealed-bulk"]
    assert "CPU クレジット unlimited" in lines["sealed-periodic"]
    assert "→ 上限 1.00 の内" in lines["sealed-periodic"]
    assert "CPU クレジット standard" in lines["fullfetch"]
    upper = {}
    for kind in ("sealed-bulk", "sealed-periodic"):
        m = re.search(r"上限（自動の停止 [0-9.]+ 時間、送信 1 GB）約 ([0-9.]+)", lines[kind])
        assert m is not None, lines[kind]
        upper[kind] = float(m.group(1))
    assert upper["sealed-bulk"] <= 2.0
    assert upper["sealed-periodic"] <= 1.0


@needs_bash
def test_state_credit_mode_is_read_only_from_the_state_file(tmp_path: Path) -> None:
    env = _env(tmp_path, {})
    _write_state(tmp_path)
    env["CPU_CREDITS"] = "unlimited"
    r = _lib(env, 'load_state; echo "[${CPU_CREDITS:-}]"')
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "[]"


# --- RDP の接続元（PROBE_RDP_CIDR）は、渡さなければ起動しない（人間の決定 2026-12-27） ---


@needs_bash
@pytest.mark.parametrize("args", [[], ["--execute"]], ids=["dry_run", "execute"])
@pytest.mark.parametrize(
    "rdp_cidr",
    [
        pytest.param(None, id="not_passed"),
        pytest.param("", id="empty"),
        pytest.param("203.0.113.25", id="without_the_32"),
        pytest.param("203.0.113.0/24", id="a_range"),
        pytest.param("0.0.0.0/0", id="everyone"),
        pytest.param("operator.example/32", id="a_name"),
        pytest.param("203.0.113.256/32", id="over_255"),
        pytest.param("203.0.113.25/32,198.51.100.7/32", id="two_addresses"),
    ],
)
def test_launch_without_one_rdp_address_stops_before_any_aws_call(
    tmp_path: Path, rdp_cidr: str | None, args: list[str]
) -> None:
    r = _launch(tmp_path, "sealed-periodic", args, rdp_cidr=rdp_cidr)
    assert r.returncode == 1, r.stderr
    assert _calls(tmp_path) == []
    assert not (_state_dir(tmp_path) / "state.env").exists()
    # 何を渡せばよいかを 1 行で言う
    assert r.stdout == ""
    assert len(r.stderr.splitlines()) == 1, r.stderr
    assert "停止: PROBE_RDP_CIDR" in r.stderr and "x.x.x.x/32 の形で渡す" in r.stderr
    # 渡された値は出さない
    if rdp_cidr:
        assert rdp_cidr not in r.stderr


@needs_bash
def test_the_rdp_address_check_accepts_every_number_up_to_255(tmp_path: Path) -> None:
    # 数の大きさの確かめ（0〜255）が、正しい番号を断らないこと（桁の変わり目と区切りの所）
    env = _env(tmp_path, {})
    for n in (0, 9, 10, 99, 100, 199, 200, 249, 250, 255):
        r = _lib({**env, "PROBE_RDP_CIDR": f"203.0.113.{n}/32"}, "require_rdp_cidr")
        assert r.returncode == 0, f"{n}: {r.stderr}"


@needs_bash
def test_launch_opens_rdp_only_to_the_address_that_was_passed(tmp_path: Path) -> None:
    r = _launch(tmp_path, "sealed-periodic", ["--execute"])
    assert r.returncode == 0, r.stderr
    assert f"受信: RDP（TCP 3389）を {RDP_CIDR} からだけ" in r.stderr
    opened = [c for c in _calls(tmp_path) if c[:2] == ["ec2", "authorize-security-group-ingress"]]
    assert len(opened) == 1
    permissions = opened[0][opened[0].index("--ip-permissions") + 1]
    assert re.findall(r"CidrIp=([^,]*)", permissions) == [RDP_CIDR]


@needs_bash
def test_the_guard_still_terminates_the_machine_without_the_rdp_address(tmp_path: Path) -> None:
    # 番号の渡し忘れで、課金の続く機械を消せなくなることが無いこと。
    # 終了の時刻（起動 + 3 時間）を過ぎた起動で、見張り（95）が片付け（90）を最後まで進める。
    env = _env(tmp_path, {"instances": "i-0123"})
    _write_sealed_state(tmp_path, int(datetime.now(tz=UTC).timestamp()) - 4 * 3600)
    r = _run("95_deadline_guard.sh", [], env)
    assert r.returncode == 0, r.stderr
    terminated = [c for c in _calls(tmp_path) if c[:2] == ["ec2", "terminate-instances"]]
    assert [c[c.index("--instance-ids") + 1] for c in terminated] == ["i-0123"]
    assert "== 残りの確認" in r.stdout
    assert not (_state_dir(tmp_path) / "state.env").exists()
    assert any(_state_dir(tmp_path).glob("state.env.done-*"))


def _is_public_ipv4(text: str) -> bool:
    try:
        return ipaddress.IPv4Address(text).is_global
    except ValueError:
        return False


def test_the_probe_folder_holds_no_public_ip_address() -> None:
    # 台本と使い方の説明に、公開の IPv4 を書かない（番号は動かすときに渡す）。
    # 落ちたときも、番号そのものは出さない（CI のログはだれでも読める）。
    found = [
        f"{path.name}:{number}"
        for path in sorted(SCRIPTS.iterdir())
        if path.suffix in {".sh", ".md", ".json"}
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if any(
            _is_public_ipv4(m) for m in re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", line, re.ASCII)
        )
    ]
    assert found == []
