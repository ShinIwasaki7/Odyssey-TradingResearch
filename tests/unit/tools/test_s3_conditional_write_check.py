"""条件つきの書き込みの本物の確かめの道具（D37 の仮置き 39）。AWS を呼ばずに Stubber で試す。"""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import botocore.session
import pytest
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber

from tools.survey import s3_conditional_write_check as tool

BUCKET = "odyssey-ledger-test"


@pytest.fixture(autouse=True)
def no_local_aws_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """手元の AWS の設定（`~/.aws/`）を読まない。"""
    for name in ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "absent-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "absent-credentials"))
    yield


def _client() -> tuple[Any, Stubber]:
    client = botocore.session.get_session().create_client(
        "s3",
        region_name="ap-northeast-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )
    return client, Stubber(client)


def _body(data: bytes) -> StreamingBody:
    return StreamingBody(io.BytesIO(data), len(data))


def _script(stubber: Stubber, *, stale_write: int = 412) -> None:
    key = {"Bucket": BUCKET, "Key": ANY}
    stubber.add_response("get_bucket_versioning", {"Status": "Enabled"}, {"Bucket": BUCKET})
    stubber.add_response(
        "put_object", {"ETag": '"e1"'}, {**key, "Body": tool.FIRST_BODY, "IfNoneMatch": "*"}
    )
    stubber.add_client_error(
        "put_object",
        service_error_code="PreconditionFailed",
        http_status_code=412,
        expected_params={**key, "Body": tool.FIRST_BODY, "IfNoneMatch": "*"},
    )
    stubber.add_response("get_object", {"Body": _body(tool.FIRST_BODY), "ETag": '"e1"'}, key)
    stubber.add_response(
        "put_object", {"ETag": '"e2"'}, {**key, "Body": tool.SECOND_BODY, "IfMatch": '"e1"'}
    )
    if stale_write == 412:
        stubber.add_client_error(
            "put_object",
            service_error_code="PreconditionFailed",
            http_status_code=412,
            expected_params={**key, "Body": tool.SECOND_BODY, "IfMatch": '"e1"'},
        )
    else:
        stubber.add_response(
            "put_object", {"ETag": '"e3"'}, {**key, "Body": tool.SECOND_BODY, "IfMatch": '"e1"'}
        )
    stubber.add_response("get_object", {"Body": _body(tool.SECOND_BODY), "ETag": '"e2"'}, key)


def _versions(stubber: Stubber, key: str) -> None:
    listed = {
        "Versions": [
            {"Key": key, "VersionId": "v2", "IsLatest": True},
            {"Key": key, "VersionId": "v1", "IsLatest": False},
        ]
    }
    stubber.add_response("list_object_versions", listed, {"Bucket": BUCKET, "Prefix": key})


def test_without_execute_only_the_plan_is_printed(capsys: pytest.CaptureFixture[str]) -> None:
    def never(profile: str) -> Any:
        raise AssertionError("AWS must not be called without --execute")

    code = tool.main(["--bucket", BUCKET, "--profile", "admin"], make_client=never)
    assert code == 0
    assert "計画だけ" in capsys.readouterr().out


def test_a_bucket_that_honours_conditional_writes_passes_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, stubber = _client()
    monkeypatch.setattr("secrets.token_hex", lambda size: "0" * 16)
    key = f"{tool.DEFAULT_PREFIX}{'0' * 16}.jsonl"
    _script(stubber)
    _versions(stubber, key)
    _versions(stubber, key)
    for version in ("v2", "v1"):
        stubber.add_response(
            "delete_object", {}, {"Bucket": BUCKET, "Key": key, "VersionId": version}
        )
    report_path = tmp_path / "report.json"
    with stubber:
        code = tool.main(
            [
                "--bucket",
                BUCKET,
                "--profile",
                "admin",
                "--execute",
                "--cleanup",
                "--report",
                str(report_path),
            ],
            make_client=lambda profile: client,
        )
    stubber.assert_no_pending_responses()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert code == 0, report
    assert report["passed"] is True
    assert report["key"] == key and report["key"] != "trial_ledger.jsonl"
    assert report["cleaned"] == ["v2", "v1"]


def test_a_stale_etag_that_is_not_refused_fails_the_check() -> None:
    client, stubber = _client()
    _script(stubber, stale_write=200)
    stubber.add_response(
        "list_object_versions", {"Versions": []}, {"Bucket": BUCKET, "Prefix": ANY}
    )
    with stubber:
        report = tool.check(client, BUCKET, "checks/conditional-write/x.jsonl", cleanup=False)
    assert not report.passed
    failed = [step.name for step in report.steps if not step.passed]
    assert "5 write on a stale ETag" in failed


def test_a_bucket_without_versioning_stops_at_the_first_step() -> None:
    client, stubber = _client()
    stubber.add_response("get_bucket_versioning", {}, {"Bucket": BUCKET})
    with stubber:
        report = tool.check(client, BUCKET, "checks/conditional-write/x.jsonl", cleanup=False)
    stubber.assert_no_pending_responses()
    assert not report.passed
    assert [step.name for step in report.steps] == ["0 versioning"]
