"""仕事の書式（D37 §5.1 の 4）の読み書き。AWS を呼ばない。"""

from __future__ import annotations

import dataclasses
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
        ({"schema_version": 4}, "schema_version は"),
        ({"schema_version": 3}, "版 3 の項目"),  # 版 3 は baseline（null でもよい）が要る
        ({"schema_version": 3, "baseline": None}, "版 3 の inputs"),  # 幅の表が要る
        ({"schema_version": True}, "schema_version"),
        ({"schema_version": 2}, "版 2 の項目"),  # 版 2 は baseline が要る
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


# --- 版 2: 基準の実験（D45 第18節） ---------------------------------------------------------------

BASE = "base_trend"
BASE_DIGEST = "e" * 64
BASE_RUN = "f" * 64


def _baseline(**changes: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "experiment": BASE,
        "source_prefix": "",
        "listing_digest": BASE_DIGEST,
        "runs": [BASE_RUN],
    }
    value.update(changes)
    return value


def _payload_v2(**changes: Any) -> dict[str, Any]:
    return _payload(schema_version=2, baseline=_baseline(), **changes)


def test_v1_payload_bytes_are_unchanged() -> None:
    """基準の実験の無い仕事は版 1 で、今と同じ項目・並び・バイトで書く。"""
    spec = _parse(_payload())
    assert spec.baseline is None
    assert json.dumps(jobs.job_payload(spec)) == json.dumps(_payload())
    # 版 2 の仕事から基準の実験を外すと、版 1 と同じバイトになる
    v2 = _parse(_payload_v2())
    assert json.dumps(jobs.job_payload(dataclasses.replace(v2, baseline=None))) == json.dumps(
        _payload()
    )


@pytest.mark.parametrize("shared", [False, True])
def test_v2_round_trip(shared: bool) -> None:
    source = jobs.shared_baseline_prefix(BASE, BASE_DIGEST) if shared else ""
    payload = _payload_v2()
    payload["baseline"] = _baseline(source_prefix=source)
    spec = _parse(payload)
    assert spec.baseline == jobs.BaselineSpec(BASE, source, BASE_DIGEST, (BASE_RUN,))
    assert jobs.job_payload(spec) == payload
    assert list(jobs.job_payload(spec))[-1] == "baseline"
    assert jobs.validate_spec(spec) == spec
    assert spec.baseline.relative.as_posix() == f"runs/experiments/{BASE}/v1"
    assert spec.baseline.remote_prefix() == f"{source}runs/experiments/{BASE}/v1/"
    assert spec.baseline.run_prefix(BASE_RUN) == f"{source}runs/{BASE_RUN}/"


def test_v2_runs_may_be_empty() -> None:
    payload = _payload_v2()
    payload["baseline"] = _baseline(runs=[])
    assert _parse(payload).baseline == jobs.BaselineSpec(BASE, "", BASE_DIGEST, ())


def test_shared_baseline_prefix() -> None:
    assert jobs.SHARED_BASELINES_PREFIX == "runs/shared-baselines/"
    assert jobs.shared_baseline_prefix(BASE, BASE_DIGEST) == (
        f"runs/shared-baselines/{BASE}/{BASE_DIGEST}/"
    )
    with pytest.raises(jobs.JobError, match="名前"):
        jobs.shared_baseline_prefix("../x", BASE_DIGEST)
    with pytest.raises(jobs.JobError, match="16 進"):
        jobs.shared_baseline_prefix(BASE, "E" * 64)


@pytest.mark.parametrize(
    ("baseline", "message"),
    [
        (None, "baseline は対応表"),
        ([], "baseline は対応表"),
        ({**_baseline(), "extra": 1}, "baseline は対応表"),
        ({k: v for k, v in _baseline().items() if k != "runs"}, "baseline は対応表"),
        (_baseline(experiment=1), "baseline.experiment は文字列"),
        (_baseline(experiment="../x"), "名前"),
        (_baseline(listing_digest="zz"), "baseline.listing_digest"),
        (_baseline(runs=["x"]), "baseline.runs"),
        (_baseline(runs=[BASE_RUN, BASE_RUN]), "同じ値"),
        (_baseline(runs="f"), "baseline.runs"),
        (_baseline(source_prefix="runs/shared-baselines/"), "source_prefix"),
        (
            _baseline(source_prefix=f"runs/shared-baselines/{BASE}/{'0' * 64}/"),
            "source_prefix",
        ),
        # 前の保存先（仕事の保存先の下。人間の決定 2026-12-20 で `runs/` の下に移した）は読まない
        (
            _baseline(source_prefix=f"jobs/shared-baselines/{BASE}/{BASE_DIGEST}/"),
            "source_prefix",
        ),
        (_baseline(source_prefix=None), "source_prefix"),
        (_baseline(experiment="exp_a"), None),  # 版の違う同じ実験は読める（下で確かめる）
    ],
)
def test_v2_refuses_bad_baseline(baseline: Any, message: str | None) -> None:
    payload = _payload_v2()
    payload["baseline"] = baseline
    if message is None:
        assert _parse(payload).baseline is not None
        return
    with pytest.raises(jobs.JobError, match=message):
        _parse(payload)


def test_v2_refuses_baseline_that_is_the_job_version_dir() -> None:
    payload = _payload_v2()
    payload["version_dir"] = {"experiment": BASE, "version": 1, "listing_digest": "c" * 64}
    with pytest.raises(jobs.JobError, match="同じ"):
        _parse(payload)


@pytest.mark.parametrize("kind", ["reproduce", "review", "report"])
def test_v2_baseline_only_for_search_runs(kind: str) -> None:
    payload = _payload_v2(kind=kind, argv=["experiment", kind], charts=False)
    with pytest.raises(jobs.JobError, match="探索の実行"):
        _parse(payload)


def test_version_and_keys_must_agree() -> None:
    with pytest.raises(jobs.JobError, match="版 1 の項目"):
        _parse(_payload(baseline=_baseline()))
    with pytest.raises(jobs.JobError, match="版 2 の項目"):
        _parse(_payload(schema_version=2))
