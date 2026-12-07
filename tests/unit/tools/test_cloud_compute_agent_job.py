"""仕事の書式（D37 §5.1 の 4）の読み書き。AWS を呼ばない。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tools.cloud.compute_agent import job as jobs
from tools.cloud.compute_agent.store import local_path

JOB_ID = "card-run-v1-a1"
COMMIT = "a" * 40
SNAP = "b" * 64


def _payload(**changes: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "job_id": JOB_ID,
        "kind": "run",
        "commit": COMMIT,
        "argv": ["experiment", "run", "--out", "{out}", "--snapshots", "{snapshots}"],
        "output_prefix": "",
        "version_dir": {"experiment": "exp_a", "version": 2, "listing_digest": "c" * 64},
        "inputs": {
            "snapshots": [SNAP],
            "swap_tables": ["v2025"],
            "runs": [],
            "experiment_bindings": True,
        },
        "time_limit_seconds": 7200,
        "charts": True,
        "disk_gib": 60,
    }
    payload.update(changes)
    return payload


def _parse(payload: dict[str, Any], job_id: str = JOB_ID) -> jobs.JobSpec:
    return jobs.parse_job(json.dumps(payload).encode(), expected_job_id=job_id)


def test_parse_and_round_trip() -> None:
    spec = _parse(_payload())
    assert spec.kind == "run"
    assert spec.version_dir.relative.as_posix() == "runs/experiments/exp_a/v2"
    assert spec.version_dir.remote_prefix("") == "runs/experiments/exp_a/v2/"
    assert jobs.job_payload(spec) == _payload()
    assert jobs.validate_spec(spec) == spec


def test_command_args_replace_placeholders() -> None:
    spec = _parse(_payload())
    args = spec.command_args(repo="/r", out="/w/out", snapshots="/w/data/snapshots")
    assert args == ["experiment", "run", "--out", "/w/out", "--snapshots", "/w/data/snapshots"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"schema_version": 2}, "schema_version"),
        ({"job_id": "other"}, "起動の目印"),
        ({"kind": "final"}, "kind"),
        ({"commit": "abc"}, "commit"),
        ({"output_prefix": "jobs/other/out/"}, "output_prefix"),
        ({"argv": ["experiment", "report"]}, "argv"),
        ({"argv": ["experiment", "run", "{secret}"]}, "置き換えの名前"),
        ({"argv": ["experiment", "run", "a\x00b"]}, "NUL"),
        ({"time_limit_seconds": 10}, "time_limit_seconds"),
        ({"time_limit_seconds": True}, "整数"),
        ({"disk_gib": 500}, "disk_gib"),
        ({"charts": "yes"}, "真偽"),
        ({"kind": "review", "argv": ["experiment", "review"]}, "図の段"),
        ({"version_dir": {"experiment": "../x", "version": 1, "listing_digest": "c" * 64}}, "名前"),
        ({"version_dir": {"experiment": "x", "version": 1, "listing_digest": "zz"}}, "16 進"),
        ({"extra": 1}, "項目"),
    ],
)
def test_parse_refuses(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(jobs.JobError, match=message):
        _parse(_payload(**changes))


def test_parse_refuses_bad_inputs() -> None:
    payload = _payload()
    payload["inputs"] = {**payload["inputs"], "snapshots": ["x"]}
    with pytest.raises(jobs.JobError, match="inputs.snapshots"):
        _parse(payload)
    payload["inputs"] = {**_payload()["inputs"], "runs": ["d" * 64, "d" * 64]}
    with pytest.raises(jobs.JobError, match="同じ値"):
        _parse(payload)
    with pytest.raises(jobs.JobError, match="JSON"):
        jobs.parse_job(b"{", expected_job_id=JOB_ID)


def test_out_prefix_is_accepted() -> None:
    spec = _parse(_payload(output_prefix=jobs.out_prefix(JOB_ID)))
    assert spec.version_dir.remote_prefix(spec.output_prefix) == (
        f"jobs/{JOB_ID}/out/runs/experiments/exp_a/v2/"
    )


def test_listing_digest_is_order_free_and_defined_for_empty() -> None:
    assert jobs.listing_digest({"b": "2", "a": "1"}) == jobs.listing_digest({"a": "1", "b": "2"})
    assert jobs.HEX64.fullmatch(jobs.listing_digest({}))
    assert jobs.listing_digest({"a": "1"}) != jobs.listing_digest({"a": "2"})


@pytest.mark.parametrize("name", ["", "/abs", "a/../b", "a//b", "./a", ".."])
def test_local_path_refuses_escape(name: str, tmp_path: Any) -> None:
    with pytest.raises(ValueError, match="手元のパス"):
        local_path(tmp_path, name)


def test_local_path_joins(tmp_path: Any) -> None:
    assert local_path(tmp_path, "a/b.json") == tmp_path / "a" / "b.json"
