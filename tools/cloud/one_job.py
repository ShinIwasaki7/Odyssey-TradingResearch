"""Mac から AWS の計算機に 1 つの仕事を出して、結果を取ってくるツール（D37 §12 の順 3、§8.2）。

Voyager Research Engine（`tools/ops/research_runner/`）を通さない。**人間が go の後に手で使う**（AI
のエージェントは使わない）。用途は、本物のデータで「機械が変わっても結果が同じか」を 1 本で
確かめること（D37 §8.2。台帳を書かない単一の実行）。

部分命令:

- ``submit``: 仕事の書式（`jobs/<id>/job.json`）を作り、計算機を 1 台起こす。``--go`` が無ければ
  何も呼ばずに、書く仕事の書式と起こし方を出すだけ（下見）。
- ``status``: 仕事の印（`started.json`・`prepare_failed.json`・`done.json`）と計算機の状態を出す。
- ``fetch``: 仕事の成果物（`jobs/<id>/out/`）と記録を手元のディレクトリに取ってくる。
- ``terminate``: その仕事の計算機を消す（``--go`` が無ければ下見だけ）。

守ること（本 PR の仮置き）:

- 成果物の置き先は必ず `jobs/<id>/out/`（研究の保存先の正本 `runs/` に触れない）。
- 同じ仕事の識別子の物が既に `jobs/<id>/` にあれば出さない（識別子の使い回しをしない）。
- 使うコミットは手元の `origin/main` に含まれるもの（計算機が公開のリポジトリから取り出せる）。
- 呼ぶ AWS の操作は `ALLOWED_EC2_OPERATIONS` と、保存先の口の `ALLOWED_S3_OPERATIONS` だけ
  （テストで固定する）。名乗りは Voyager Research Engine 専用の利用者のプロファイル（既定
  `odyssey-runner`。D37 §4.4。環境変数の鍵は使わない）。
- 成績を出さない（`done.json` の結末・終了コード・反映の数・食い違いと失敗の種類・台帳の前後の
  比べの状態だけを出す）。

研究の保存先の名前は、計算機の目印のタグ `OdysseyResearchBucket` で計算機の係に渡す（起動の型板は
保存先の名前を渡さないため。本 PR の仮置き）。

使い方（リポジトリの worktree の中で）::

    uv run --frozen python -m tools.cloud.one_job submit --bucket <研究の保存先> \\
        --job-id <識別子> --commit <40 桁> \\
        --experiment configs/experiments/strategy_a_usdjpy_mt5_standard.yaml \\
        --snapshot <snapshot の識別子> --time-limit-hours 2
    # 下見を確かめた後に、同じ引数に --go を足して出す
    uv run --frozen python -m tools.cloud.one_job status --bucket <研究の保存先> --job-id <識別子>
    uv run --frozen python -m tools.cloud.one_job fetch --bucket <研究の保存先> --job-id <識別子> \\
        --dest <リポジトリの外の空のディレクトリ>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, TextIO

import yaml
from botocore.exceptions import BotoCoreError, ClientError

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.domain.experiment import require_experiment_name
from tools.cloud.compute_agent.agent import BUCKET_NAME, BUCKET_TAG
from tools.cloud.compute_agent.job import (
    COMMIT,
    DONE_FILE,
    HEX64,
    JOB_FILE,
    JOB_ID,
    PREPARE_FAILED_FILE,
    STARTED_FILE,
    SWAP_TABLE_VERSION,
    JobError,
    JobSpec,
    VersionDirSpec,
    job_key,
    job_payload,
    listing_digest,
    out_prefix,
    validate_spec,
)
from tools.cloud.compute_agent.store import (
    REGION,
    ObjectStore,
    S3ObjectStore,
    StoreError,
    aws_session,
    local_path,
    s3_client,
)
from tools.cloud.spread_transfer import (
    MANIFEST_FILE,
    SPREAD_TABLES_PREFIX,
    SpreadTransferRefused,
    experiment_spread_tables,
    transferable_table_sha256,
)

__all__ = [
    "ALLOWED_EC2_OPERATIONS",
    "DEFAULT_PROFILE",
    "LAUNCH_TEMPLATE",
    "OneJobError",
    "SubmitRequest",
    "build_job",
    "check_spread_tables",
    "client_token",
    "fetch",
    "find_instances",
    "main",
    "run_instances_request",
    "status",
    "submit",
    "terminate",
]

#: Voyager Research Engine 専用の利用者のプロファイルの名前（D37 §4.4、型板の README の手順 16）。
DEFAULT_PROFILE: Final = "odyssey-runner"
#: 計算機の起動の型板の名前（型板 `ComputeLaunchTemplate`）。
LAUNCH_TEMPLATE: Final = "odyssey-compute"
#: 起こす計算機の目印（型板の権限の `aws:RequestTag/Project`）。
PROJECT_TAG: Final = ("Project", "odyssey-compute")
#: このツールが呼ぶ EC2 の操作（テストで固定する）。
ALLOWED_EC2_OPERATIONS: Final = frozenset(
    {"run_instances", "describe_instances", "terminate_instances"}
)
#: 型板のディスクの名前（Ubuntu の像のルートディスク）。
ROOT_DEVICE: Final = "/dev/sda1"
#: 終わっていない計算機の状態（消す対象）。
_LIVE_STATES: Final = ("pending", "running", "stopping", "stopped")
#: 重複よけの値の長さの上限（EC2 の ClientToken は 64 文字まで）。
_CLIENT_TOKEN_MAX: Final = 64
#: 手元の取ってきた仕事の記録の保存先（`--dest` の下）。
JOB_RECORDS_DIR: Final = "_job"


class OneJobError(Exception):
    """ツールが先に進めない（何も呼ばずに、または途中で止まる）。"""


@dataclass(frozen=True, slots=True)
class SubmitRequest:
    """`submit` の引数（人間が渡す）。"""

    job_id: str
    commit: str
    experiment: str
    snapshots: tuple[str, ...]
    swap_tables: tuple[str, ...]
    time_limit_seconds: int
    disk_gib: int
    extra_args: tuple[str, ...] = ()
    spread_tables: tuple[str, ...] = ()


def client_token(job_id: str) -> str:
    """計算機を起こす要求の重複よけの値（D37 の仮置き 16）。

    仕事の識別子が 64 文字までならそのまま、長ければその SHA-256（16 進 64 文字）。
    """
    if len(job_id) <= _CLIENT_TOKEN_MAX:
        return job_id
    return hashlib.sha256(job_id.encode("utf-8")).hexdigest()


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
        stdin=subprocess.DEVNULL,
    )


def experiment_identity(repo: Path, commit: str, experiment: str) -> tuple[str, int]:
    """そのコミットの実験設定から `id` と `version` を読む（版のディレクトリを決める）。"""
    shown = _git(repo, "show", f"{commit}:{experiment}")
    if shown.returncode != 0:
        raise OneJobError(f"コミット {commit} に実験設定 {experiment} が無い")
    try:
        data = yaml.safe_load(shown.stdout)
    except yaml.YAMLError as exc:
        raise OneJobError(f"実験設定を読めない: {experiment}: {exc}") from exc
    if not isinstance(data, Mapping):
        raise OneJobError(f"実験設定が対応表でない: {experiment}")
    experiment_id = data.get("id")
    version = data.get("version")
    if not isinstance(experiment_id, str):
        raise OneJobError(f"実験設定に id が無い: {experiment}")
    try:
        require_experiment_name(experiment_id)
    except KernelValueError as exc:
        raise OneJobError(f"実験設定の id がディレクトリの名前に使えない: {exc}") from exc
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise OneJobError(f"実験設定の version が 1 以上の整数でない: {experiment}")
    return experiment_id, version


def check_spread_tables(
    repo: Path, commit: str, experiment: str, spread_tables: tuple[str, ...]
) -> None:
    """渡す幅の表が、そのコミットの実験設定が使う物と同じで、渡してよい版か（D37 §6.5.1）。"""
    config = yaml.safe_load(_git(repo, "show", f"{commit}:{experiment}").stdout)
    try:
        wanted = experiment_spread_tables(config if isinstance(config, Mapping) else {})
        if spread_tables != wanted:
            need = "・".join(wanted) or "なし"
            raise OneJobError(f"--spread-table が実験設定の使う幅の表と違う（要る物: {need}）")
        for version in wanted:
            shown = _git(repo, "show", f"{commit}:{SPREAD_TABLES_PREFIX}{version}/{MANIFEST_FILE}")
            if shown.returncode != 0:
                raise OneJobError(f"コミット {commit} に幅の表の版 {version} の記録が無い")
            transferable_table_sha256(version, shown.stdout.encode("utf-8"))
    except SpreadTransferRefused as exc:
        raise OneJobError(str(exc)) from exc


def check_commit(repo: Path, commit: str) -> None:
    """コミットが手元の `origin/main` に含まれることを確かめる（計算機が取り出せるもの）。"""
    if not COMMIT.fullmatch(commit):
        raise OneJobError(f"コミットは 40 桁の 16 進（{commit!r} が与えられた）")
    if _git(repo, "merge-base", "--is-ancestor", commit, "origin/main").returncode != 0:
        raise OneJobError(
            f"コミット {commit} が手元の origin/main に含まれない（先に git fetch origin。"
            "計算機は公開のリポジトリからそのコミットを取り出す）"
        )


def build_job(request: SubmitRequest, *, experiment_id: str, version: int) -> JobSpec:
    """仕事の書式を組み立て、計算機の係と同じ検証に通す（成り立たなければ `OneJobError`）。

    処理の種類は探索でない単一の実行（`experiment run`）。成果物の置き先は `jobs/<id>/out/`
    （正本に触れない）で、版のディレクトリはそこでは空から始まる。図の段は実行しない。
    """
    for snapshot in request.snapshots:
        if not HEX64.fullmatch(snapshot):
            raise OneJobError(f"snapshot の識別子は 16 進 64 文字（{snapshot!r}）")
    for table in request.swap_tables:
        if not SWAP_TABLE_VERSION.fullmatch(table):
            raise OneJobError(f"スワップの値の版の名前が形に合わない（{table!r}）")
    argv = (
        "experiment",
        "run",
        "--experiment",
        request.experiment,
        "--snapshots",
        "{snapshots}",
        "--out",
        "{out}",
        "--repo-root",
        "{repo}",
        *request.extra_args,
    )
    spec = JobSpec(
        job_id=request.job_id,
        kind="run",
        commit=request.commit,
        argv=argv,
        output_prefix=out_prefix(request.job_id),
        version_dir=VersionDirSpec(
            experiment=experiment_id, version=version, listing_digest=listing_digest({})
        ),
        snapshots=request.snapshots,
        swap_tables=request.swap_tables,
        runs=(),
        experiment_bindings=False,
        time_limit_seconds=request.time_limit_seconds,
        charts=False,
        disk_gib=request.disk_gib,
        spread_tables=request.spread_tables,
    )
    try:
        return validate_spec(spec)
    except JobError as exc:
        raise OneJobError(str(exc)) from exc


def run_instances_request(spec: JobSpec, *, bucket: str) -> dict[str, Any]:
    """計算機を 1 台起こす要求（起動の型板・目印のタグ・ディスクの大きさ・重複よけの値）。"""
    instance_tags = [
        {"Key": PROJECT_TAG[0], "Value": PROJECT_TAG[1]},
        {"Key": "OdysseyJobId", "Value": spec.job_id},
        {"Key": "OdysseyJobKind", "Value": "job"},
        {"Key": "OdysseyCommit", "Value": spec.commit},
        {"Key": BUCKET_TAG, "Value": bucket},
    ]
    return {
        "LaunchTemplate": {"LaunchTemplateName": LAUNCH_TEMPLATE, "Version": "$Default"},
        "MinCount": 1,
        "MaxCount": 1,
        "ClientToken": client_token(spec.job_id),
        "BlockDeviceMappings": [
            {
                "DeviceName": ROOT_DEVICE,
                "Ebs": {
                    "VolumeSize": spec.disk_gib,
                    "VolumeType": "gp3",
                    "DeleteOnTermination": True,
                    "Encrypted": True,
                },
            }
        ],
        "TagSpecifications": [
            {"ResourceType": "instance", "Tags": instance_tags},
            {
                "ResourceType": "volume",
                "Tags": [{"Key": PROJECT_TAG[0], "Value": PROJECT_TAG[1]}],
            },
        ],
    }


def _job_bytes(spec: JobSpec) -> bytes:
    return (json.dumps(job_payload(spec), ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def submit(
    spec: JobSpec,
    *,
    bucket: str,
    store: ObjectStore,
    ec2: Any,
    out: TextIO,
) -> str:
    """仕事の書式を置き、計算機を 1 台起こす。起こした計算機の識別子を返す。"""
    existing = store.list(job_key(spec.job_id, ""))
    if existing:
        raise OneJobError(
            f"jobs/{spec.job_id}/ に物が既にある（{len(existing)} 個）。仕事の識別子を変える"
        )
    if not store.put_bytes(job_key(spec.job_id, JOB_FILE), _job_bytes(spec), if_none_match=True):
        raise OneJobError(f"jobs/{spec.job_id}/{JOB_FILE} が既にある（ほかの書き手）")
    print(f"仕事の書式を置いた: jobs/{spec.job_id}/{JOB_FILE}", file=out)
    response = ec2.run_instances(**run_instances_request(spec, bucket=bucket))
    instances = response.get("Instances") or []
    if len(instances) != 1:
        raise OneJobError(f"起こした計算機の数が 1 でない（{len(instances)}）")
    instance_id = str(instances[0]["InstanceId"])
    print(f"計算機を起こした: {instance_id}（ここから費用が始まる）", file=out)
    return instance_id


def find_instances(ec2: Any, job_id: str) -> list[dict[str, str]]:
    """その仕事の目印の計算機（識別子と状態）。"""
    found: list[dict[str, str]] = []
    token: str | None = None
    while True:
        request: dict[str, Any] = {
            "Filters": [
                {"Name": f"tag:{PROJECT_TAG[0]}", "Values": [PROJECT_TAG[1]]},
                {"Name": "tag:OdysseyJobId", "Values": [job_id]},
            ]
        }
        if token is not None:
            request["NextToken"] = token
        response = ec2.describe_instances(**request)
        for reservation in response.get("Reservations", []):
            for instance in reservation.get("Instances", []):
                found.append(
                    {
                        "instance_id": str(instance["InstanceId"]),
                        "state": str(instance.get("State", {}).get("Name", "")),
                    }
                )
        token = response.get("NextToken")
        if not token:
            break
    return sorted(found, key=lambda item: item["instance_id"])


def _read_json(store: ObjectStore, key: str) -> dict[str, Any] | None:
    data = store.read(key)
    if data is None:
        return None
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OneJobError(f"{key} を JSON として読めない: {exc}") from exc
    if not isinstance(payload, dict):
        raise OneJobError(f"{key} が JSON の対応表でない")
    return payload


#: `status` が出す `done.json` の項目（成績を含まない）。
_DONE_SHOWN: Final = (
    "status",
    "exit_code",
    "timed_out",
    "time_limit_seconds",
    "reflected",
    "incomplete_runs",
    "local_trial_ledger_changed",
    "finished_at_utc",
)


def status(job_id: str, *, store: ObjectStore, ec2: Any, out: TextIO) -> dict[str, Any]:
    """仕事の印と計算機の状態を出す（成績は出さない）。"""
    started = _read_json(store, job_key(job_id, STARTED_FILE))
    failed = _read_json(store, job_key(job_id, PREPARE_FAILED_FILE))
    done = _read_json(store, job_key(job_id, DONE_FILE))
    summary: dict[str, Any] = {
        "job_id": job_id,
        "instances": find_instances(ec2, job_id),
        "started": started is not None,
        "prepare_failed": None if failed is None else failed.get("reason"),
        "done": None,
    }
    if done is not None:
        shown = {key: done.get(key) for key in _DONE_SHOWN}
        for name in ("conflicts", "failures"):
            items = done.get(name) or []
            shown[name] = [
                {"kind": item.get("kind"), "path": item.get("path")}
                for item in items
                if isinstance(item, dict)
            ]
        ledger = done.get("s3_trial_ledger")
        shown["s3_trial_ledger"] = ledger.get("state") if isinstance(ledger, dict) else None
        summary["done"] = shown
    print(json.dumps(summary, ensure_ascii=False, indent=2), file=out)
    return summary


def fetch(job_id: str, *, store: ObjectStore, dest: Path, out: TextIO) -> int:
    """仕事の成果物と記録を `dest` の下に取ってくる。取ってきた物の数を返す。

    `jobs/<id>/out/` の下は `dest` の下に同じ形で（`dest/runs/<run_id>/…`）、仕事の印と記録
    （`started.json`・`done.json`・`records/`）は `dest/_job/` の下に置く。`dest` は空か無い
    ディレクトリだけ（上書きしない）。`done.json` が無ければ取ってこない（反映し終わりの印）。
    """
    target = Path(dest)
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise OneJobError(f"{target} が空のディレクトリでない（上書きしない）")
    if store.head(job_key(job_id, DONE_FILE)) is None:
        raise OneJobError(
            f"jobs/{job_id}/{DONE_FILE} がまだ無い（計算機の係が反映し終わっていない）"
        )
    count = 0
    groups = (
        (out_prefix(job_id), target),
        (job_key(job_id, "records/"), target / JOB_RECORDS_DIR / "records"),
    )
    for prefix, base in groups:
        for info in store.list(prefix):
            name = info.key[len(prefix) :]
            if not name or name.endswith("/"):
                continue
            store.download(info.key, local_path(base, name))
            count += 1
    for name in (STARTED_FILE, DONE_FILE):
        key = job_key(job_id, name)
        if store.head(key) is not None:
            store.download(key, target / JOB_RECORDS_DIR / name)
            count += 1
    print(f"{count} 個の物を {target} に取ってきた", file=out)
    return count


def terminate(job_id: str, *, ec2: Any, go: bool, out: TextIO) -> list[str]:
    """その仕事の目印の計算機のうち、終わっていないものを消す（`go` が無ければ下見だけ）。"""
    live = [
        item["instance_id"] for item in find_instances(ec2, job_id) if item["state"] in _LIVE_STATES
    ]
    if not live:
        print("消す計算機は無い", file=out)
        return []
    if not go:
        print(f"下見: 消す計算機 {live}（--go を付けると消す）", file=out)
        return live
    ec2.terminate_instances(InstanceIds=live)
    print(f"計算機を消した: {live}", file=out)
    return live


# --- 入口 -------------------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.cloud.one_job",
        description="Mac から AWS の計算機に 1 つの仕事を出して結果を取ってくる（D37 §8.2）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def common(command: argparse.ArgumentParser) -> None:
        command.add_argument("--bucket", required=True, help="研究の保存先（バケット）の名前")
        command.add_argument("--job-id", required=True, help="仕事の識別子（英数字と ._-）")
        command.add_argument(
            "--profile",
            default=DEFAULT_PROFILE,
            help=f"名乗りのプロファイル（既定 {DEFAULT_PROFILE}）",
        )

    submit_cmd = sub.add_parser("submit", help="仕事を出す（--go が無ければ下見だけ）")
    common(submit_cmd)
    submit_cmd.add_argument("--commit", required=True, help="使うコミット（40 桁）")
    submit_cmd.add_argument(
        "--experiment", required=True, help="実験設定（リポジトリのルートディレクトリから）"
    )
    submit_cmd.add_argument(
        "--snapshot", action="append", default=[], help="要る snapshot の識別子（複数可）"
    )
    submit_cmd.add_argument(
        "--swap-table", action="append", default=[], help="要るスワップの値の版（複数可）"
    )
    submit_cmd.add_argument(
        "--spread-table", action="append", default=[], help="要る幅の表の版（実験設定が使う物）"
    )
    submit_cmd.add_argument(
        "--time-limit-hours", type=float, required=True, help="コマンドの時間の上限（時間）"
    )
    submit_cmd.add_argument("--disk-gib", type=int, default=60, help="ディスク（GiB。既定 60）")
    submit_cmd.add_argument(
        "--repo", type=Path, default=Path("."), help="手元のリポジトリ（既定: いまの場所）"
    )
    submit_cmd.add_argument("--go", action="store_true", help="本当に出す（費用が始まる）")
    submit_cmd.add_argument("extra_args", nargs="*", help="`--` の後に、experiment run に足す引数")

    status_cmd = sub.add_parser("status", help="仕事の印と計算機の状態を出す")
    common(status_cmd)

    fetch_cmd = sub.add_parser("fetch", help="成果物と記録を取ってくる")
    common(fetch_cmd)
    fetch_cmd.add_argument("--dest", type=Path, required=True, help="空のディレクトリ")

    terminate_cmd = sub.add_parser("terminate", help="計算機を消す（--go が無ければ下見だけ）")
    common(terminate_cmd)
    terminate_cmd.add_argument("--go", action="store_true", help="本当に消す")
    return parser


def _clients(profile: str, bucket: str) -> tuple[ObjectStore, Any]:
    session = aws_session(profile=profile)
    store = S3ObjectStore(bucket=bucket, client=s3_client(session))
    return store, session.client("ec2", region_name=REGION)


def _time_limit_seconds(hours: float) -> int:
    if not math.isfinite(hours) or hours <= 0:
        raise OneJobError(f"--time-limit-hours は正の数（{hours} が与えられた）")
    return math.ceil(hours * 3600)


def main(argv: Sequence[str] | None = None, *, out: TextIO | None = None) -> int:
    """入口。0 は成功、1 は先に進めない（理由を標準エラーに出す）。"""
    stream = sys.stdout if out is None else out
    args = _parser().parse_args(argv)
    try:
        if not JOB_ID.fullmatch(args.job_id):
            raise OneJobError(f"仕事の識別子の形が違う: {args.job_id!r}")
        if not BUCKET_NAME.fullmatch(args.bucket):
            raise OneJobError(f"バケットの名前の形が違う: {args.bucket!r}")
        if args.command == "submit":
            repo = args.repo.resolve()
            check_commit(repo, args.commit)
            experiment_id, version = experiment_identity(repo, args.commit, args.experiment)
            spread_tables = tuple(args.spread_table)
            check_spread_tables(repo, args.commit, args.experiment, spread_tables)
            spec = build_job(
                SubmitRequest(
                    job_id=args.job_id,
                    commit=args.commit,
                    experiment=args.experiment,
                    snapshots=tuple(args.snapshot),
                    swap_tables=tuple(args.swap_table),
                    time_limit_seconds=_time_limit_seconds(args.time_limit_hours),
                    disk_gib=args.disk_gib,
                    extra_args=tuple(args.extra_args),
                    spread_tables=spread_tables,
                ),
                experiment_id=experiment_id,
                version=version,
            )
            print(_job_bytes(spec).decode("utf-8"), file=stream, end="")
            request = run_instances_request(spec, bucket=args.bucket)
            print(json.dumps(request, ensure_ascii=False, indent=2), file=stream)
            if not args.go:
                print("下見: 何も呼んでいない（--go を付けると出す）", file=stream)
                return 0
            store, ec2 = _clients(args.profile, args.bucket)
            submit(spec, bucket=args.bucket, store=store, ec2=ec2, out=stream)
            return 0
        if args.command == "fetch":
            store, _ec2 = _clients(args.profile, args.bucket)
            fetch(args.job_id, store=store, dest=args.dest, out=stream)
            return 0
        store, ec2 = _clients(args.profile, args.bucket)
        if args.command == "status":
            status(args.job_id, store=store, ec2=ec2, out=stream)
            return 0
        terminate(args.job_id, ec2=ec2, go=args.go, out=stream)
        return 0
    except (OneJobError, StoreError, ValueError) as exc:
        print(f"止めた: {exc}", file=sys.stderr)
        return 1
    except (BotoCoreError, ClientError) as exc:
        print(f"止めた（AWS の呼び出しの失敗 {type(exc).__name__}）: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
