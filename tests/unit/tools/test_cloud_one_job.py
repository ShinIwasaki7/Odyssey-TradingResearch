"""手で 1 本出すツール（D37 §12 の順 3、§8.2）。EC2 は Stubber、保存先は偽物（AWS を呼ばない）。"""

from __future__ import annotations

import io
import json
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import botocore.session
import pytest
from botocore.stub import Stubber

from tests.fixtures.cloud_compute import BUCKET, FakeObjectStore
from tools.cloud import one_job
from tools.cloud.compute_agent.job import JOB_FILE, listing_digest, parse_job

JOB = "d37-check-20261206"
SNAP = "5" * 64
EXPERIMENT = "configs/experiments/strategy_a.yaml"


@pytest.fixture(autouse=True)
def no_local_aws_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """手元の AWS の設定（`~/.aws/`）を読まない。"""
    for name in ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "absent-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "absent-credentials"))
    yield


def _ec2() -> tuple[Any, Stubber]:
    client = botocore.session.get_session().create_client(
        "ec2",
        region_name="ap-northeast-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )
    return client, Stubber(client)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "repo"
    (root / "configs" / "experiments").mkdir(parents=True)
    (root / EXPERIMENT).write_text("id: strategy_a\nversion: 3\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    return root, _git(root, "rev-parse", "HEAD")


def _request(commit: str, **changes: Any) -> one_job.SubmitRequest:
    values: dict[str, Any] = {
        "job_id": JOB,
        "commit": commit,
        "experiment": EXPERIMENT,
        "snapshots": (SNAP,),
        "swap_tables": (),
        "time_limit_seconds": 7200,
        "disk_gib": 60,
    }
    values.update(changes)
    return one_job.SubmitRequest(**values)


def test_build_job_is_a_single_run_into_the_job_out_prefix(repo: tuple[Path, str]) -> None:
    root, commit = repo
    experiment_id, version = one_job.experiment_identity(root, commit, EXPERIMENT)
    assert (experiment_id, version) == ("strategy_a", 3)
    spec = one_job.build_job(_request(commit), experiment_id=experiment_id, version=version)
    assert spec.kind == "run" and spec.charts is False and spec.runs == ()
    assert spec.output_prefix == f"jobs/{JOB}/out/"
    assert spec.version_dir.listing_digest == listing_digest({})
    assert spec.argv[:4] == ("experiment", "run", "--experiment", EXPERIMENT)
    assert "{out}" in spec.argv and "{snapshots}" in spec.argv


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"snapshots": ("x",)}, "snapshot"),
        ({"swap_tables": ("../x",)}, "スワップ"),
        ({"time_limit_seconds": 10}, "time_limit_seconds"),
        ({"disk_gib": 1000}, "disk_gib"),
    ],
)
def test_build_job_refuses(repo: tuple[Path, str], changes: dict[str, Any], message: str) -> None:
    _root, commit = repo
    with pytest.raises(one_job.OneJobError, match=message):
        one_job.build_job(_request(commit, **changes), experiment_id="strategy_a", version=3)


def test_commit_must_be_in_origin_main(repo: tuple[Path, str]) -> None:
    root, commit = repo
    one_job.check_commit(root, commit)
    (root / "extra.txt").write_text("x", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "local only")
    local = _git(root, "rev-parse", "HEAD")
    with pytest.raises(one_job.OneJobError, match="origin/main"):
        one_job.check_commit(root, local)
    with pytest.raises(one_job.OneJobError, match="40 桁"):
        one_job.check_commit(root, "abc")


def test_experiment_identity_refusals(repo: tuple[Path, str]) -> None:
    root, commit = repo
    with pytest.raises(one_job.OneJobError, match="無い"):
        one_job.experiment_identity(root, commit, "configs/experiments/absent.yaml")


def test_client_token_is_at_most_64_characters() -> None:
    assert one_job.client_token("short") == "short"
    long = "x" * 100
    assert len(one_job.client_token(long)) == 64 and one_job.client_token(long) != long[:64]


def _spec(repo: tuple[Path, str]) -> Any:
    _root, commit = repo
    return one_job.build_job(_request(commit), experiment_id="strategy_a", version=3)


def test_build_job_still_writes_format_version_1(repo: tuple[Path, str]) -> None:
    """手で 1 本出すツールは基準の実験を渡さないので、仕事の書式は版 1 のまま（D45 第18節）。"""
    spec = _spec(repo)
    assert spec.baseline is None
    payload = json.loads(one_job._job_bytes(spec))
    assert payload["schema_version"] == 1 and "baseline" not in payload


def test_submit_puts_job_then_runs_one_instance(repo: tuple[Path, str]) -> None:
    spec = _spec(repo)
    store = FakeObjectStore()
    ec2, stub = _ec2()
    expected = one_job.run_instances_request(spec, bucket=BUCKET)
    stub.add_response("run_instances", {"Instances": [{"InstanceId": "i-1"}]}, expected)
    out = io.StringIO()
    with stub:
        assert one_job.submit(spec, bucket=BUCKET, store=store, ec2=ec2, out=out) == "i-1"
    stub.assert_no_pending_responses()
    assert parse_job(store.objects[f"jobs/{JOB}/{JOB_FILE}"].data, expected_job_id=JOB) == spec
    tags = {t["Key"]: t["Value"] for t in expected["TagSpecifications"][0]["Tags"]}
    assert tags == {
        "Project": "odyssey-compute",
        "OdysseyJobId": JOB,
        "OdysseyJobKind": "job",
        "OdysseyCommit": spec.commit,
        "OdysseyResearchBucket": BUCKET,
    }
    assert expected["TagSpecifications"][1] == {
        "ResourceType": "volume",
        "Tags": [{"Key": "Project", "Value": "odyssey-compute"}],
    }
    assert expected["LaunchTemplate"] == {
        "LaunchTemplateName": "odyssey-compute",
        "Version": "$Default",
    }
    ebs = expected["BlockDeviceMappings"][0]["Ebs"]
    assert ebs == {
        "VolumeSize": 60,
        "VolumeType": "gp3",
        "DeleteOnTermination": True,
        "Encrypted": True,
    }
    assert expected["ClientToken"] == JOB and expected["MinCount"] == expected["MaxCount"] == 1


def test_submit_refuses_a_used_job_id(repo: tuple[Path, str]) -> None:
    spec = _spec(repo)
    store = FakeObjectStore()
    store.seed(f"jobs/{JOB}/started.json", b"{}")
    ec2, stub = _ec2()
    with stub, pytest.raises(one_job.OneJobError, match="既にある"):
        one_job.submit(spec, bucket=BUCKET, store=store, ec2=ec2, out=io.StringIO())
    assert f"jobs/{JOB}/{JOB_FILE}" not in store.objects


def _describe(*states: str) -> dict[str, Any]:
    return {
        "Reservations": [
            {
                "Instances": [
                    {"InstanceId": f"i-{n}", "State": {"Name": state}}
                    for n, state in enumerate(states)
                ]
            }
        ]
    }


_FILTERS = {
    "Filters": [
        {"Name": "tag:Project", "Values": ["odyssey-compute"]},
        {"Name": "tag:OdysseyJobId", "Values": [JOB]},
    ]
}


def test_status_shows_markers_and_no_grades() -> None:
    store = FakeObjectStore()
    store.seed(f"jobs/{JOB}/started.json", b"{}")
    store.seed(
        f"jobs/{JOB}/done.json",
        json.dumps(
            {
                "exit_code": 0,
                "timed_out": False,
                "status": "failed",
                "conflicts": [{"kind": "RUN_ARTIFACT_CONFLICT", "path": "p", "detail": "d"}],
                "failures": [{"kind": "incomplete_run", "path": "r", "detail": "d"}],
                "s3_trial_ledger": {"state": "unverified", "detail": "d"},
                "metrics": {"sharpe": 9.9},
            }
        ).encode(),
    )
    ec2, stub = _ec2()
    stub.add_response("describe_instances", _describe("terminated"), _FILTERS)
    out = io.StringIO()
    with stub:
        summary = one_job.status(JOB, store=store, ec2=ec2, out=out)
    assert summary["started"] is True and summary["prepare_failed"] is None
    assert summary["done"]["exit_code"] == 0
    assert summary["done"]["conflicts"] == [{"kind": "RUN_ARTIFACT_CONFLICT", "path": "p"}]
    # 失敗の結末と台帳の前後の比べの状態も出す（D37 §5.2.1 の 12・16）
    assert summary["done"]["status"] == "failed"
    assert summary["done"]["failures"] == [{"kind": "incomplete_run", "path": "r"}]
    assert summary["done"]["s3_trial_ledger"] == "unverified"
    assert "sharpe" not in out.getvalue() and "detail" not in out.getvalue()
    assert summary["instances"] == [{"instance_id": "i-0", "state": "terminated"}]


def test_terminate_preview_and_go() -> None:
    ec2, stub = _ec2()
    stub.add_response("describe_instances", _describe("running", "terminated"), _FILTERS)
    stub.add_response("describe_instances", _describe("running", "terminated"), _FILTERS)
    stub.add_response("terminate_instances", {}, {"InstanceIds": ["i-0"]})
    with stub:
        assert one_job.terminate(JOB, ec2=ec2, go=False, out=io.StringIO()) == ["i-0"]
        assert one_job.terminate(JOB, ec2=ec2, go=True, out=io.StringIO()) == ["i-0"]
    stub.assert_no_pending_responses()


def test_fetch_downloads_out_and_records(tmp_path: Path) -> None:
    store = FakeObjectStore()
    run = "7" * 64
    store.seed(f"jobs/{JOB}/out/runs/{run}/manifest.json", b"m")
    store.seed(f"jobs/{JOB}/out/runs/experiments/strategy_a/v3/exit_code.txt", b"0\n")
    store.seed(f"jobs/{JOB}/records/x.txt", b"r")
    store.seed(f"jobs/{JOB}/started.json", b"{}")
    store.seed(f"jobs/{JOB}/done.json", b"{}")
    store.seed(f"jobs/{JOB}/staging/runs/{run}/manifest.json", b"s")
    dest = tmp_path / "aws"
    assert one_job.fetch(JOB, store=store, dest=dest, out=io.StringIO()) == 5
    assert (dest / "runs" / run / "manifest.json").read_bytes() == b"m"
    assert (dest / "_job" / "done.json").exists()
    assert (dest / "_job" / "records" / "x.txt").read_bytes() == b"r"
    assert not (dest / "staging").exists()


def test_fetch_refuses_before_done_and_into_non_empty_dir(tmp_path: Path) -> None:
    store = FakeObjectStore()
    with pytest.raises(one_job.OneJobError, match=r"done\.json"):
        one_job.fetch(JOB, store=store, dest=tmp_path / "a", out=io.StringIO())
    store.seed(f"jobs/{JOB}/done.json", b"{}")
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "x").write_text("x", encoding="utf-8")
    with pytest.raises(one_job.OneJobError, match="空"):
        one_job.fetch(JOB, store=store, dest=tmp_path / "b", out=io.StringIO())


def test_fetch_refuses_escaping_names(tmp_path: Path) -> None:
    store = FakeObjectStore()
    store.seed(f"jobs/{JOB}/done.json", b"{}")
    store.seed(f"jobs/{JOB}/out/../../evil", b"x")
    with pytest.raises(ValueError, match="手元のパス"):
        one_job.fetch(JOB, store=store, dest=tmp_path / "d", out=io.StringIO())


def test_main_submit_without_go_calls_nothing(
    repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, commit = repo

    def no_clients(*args: Any) -> Any:
        raise AssertionError("下見で AWS の口を作った")

    monkeypatch.setattr(one_job, "_clients", no_clients)
    out = io.StringIO()
    argv = [
        "submit",
        "--bucket",
        BUCKET,
        "--job-id",
        JOB,
        "--commit",
        commit,
        "--experiment",
        EXPERIMENT,
        "--snapshot",
        SNAP,
        "--time-limit-hours",
        "1.5",
        "--repo",
        str(root),
    ]
    assert one_job.main(argv, out=out) == 0
    text = out.getvalue()
    assert '"time_limit_seconds": 5400' in text and "下見" in text


def test_main_submit_with_go_uses_the_runner_profile(
    repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, commit = repo
    seen: dict[str, Any] = {}

    def fake_clients(profile: str, bucket: str) -> tuple[Any, Any]:
        seen["profile"], seen["bucket"] = profile, bucket
        return FakeObjectStore(), "ec2"

    def fake_submit(spec: Any, **kwargs: Any) -> str:
        seen["spec"] = spec
        return "i-1"

    monkeypatch.setattr(one_job, "_clients", fake_clients)
    monkeypatch.setattr(one_job, "submit", fake_submit)
    argv = ["submit", "--bucket", BUCKET, "--job-id", JOB, "--commit", commit]
    argv += ["--experiment", EXPERIMENT, "--time-limit-hours", "1", "--repo", str(root), "--go"]
    assert one_job.main([*argv, "--", "--variant-mode", "serial"], out=io.StringIO()) == 0
    assert seen["profile"] == "odyssey-runner" and seen["bucket"] == BUCKET
    assert seen["spec"].argv[-2:] == ("--variant-mode", "serial")


@pytest.mark.parametrize(
    "argv",
    [
        ["status", "--bucket", BUCKET, "--job-id", "bad id"],
        ["status", "--bucket", "Bad_Bucket", "--job-id", JOB],
        ["submit", "--bucket", BUCKET, "--job-id", JOB, "--commit", "abc"]
        + ["--experiment", EXPERIMENT, "--time-limit-hours", "1"],
    ],
)
def test_main_refusals_return_1(argv: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(one_job, "_clients", lambda *a: (_ for _ in ()).throw(AssertionError()))
    assert one_job.main(argv, out=io.StringIO()) == 1


def test_main_time_limit_must_be_positive(repo: tuple[Path, str]) -> None:
    root, commit = repo
    argv = ["submit", "--bucket", BUCKET, "--job-id", JOB, "--commit", commit]
    argv += ["--experiment", EXPERIMENT, "--time-limit-hours", "0", "--repo", str(root)]
    assert one_job.main(argv, out=io.StringIO()) == 1
