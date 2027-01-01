"""外の仕事の口と AWS の口（D37 §5.1・§5.8・§4.6、実装 PR 6）の部品のテスト。AWS を呼ばない。

- 外の仕事の状態×出来事表（D37 §5.8。必須表）の全マス（「—」の組と終端の J5 を含む）。
- AWS の口が呼ぶ操作の一覧の固定（仮置き 61）と、起こす要求の中身（botocore の Stubber。
  仮置き 59）。
- 台数（3 台）・審査（1 本）・月の費用（50 ドル。実行中の仕事の残りの予約つき。仮置き 29）。
"""

from __future__ import annotations

import ast
import dataclasses
import io
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import botocore.session
import pytest
from botocore.stub import ANY, Stubber

from tools.ops.research_runner import cloud
from tools.ops.research_runner.cloud import (
    EC2_OPERATIONS,
    LEDGER_OPERATIONS,
    TRANSITIONS,
    CloudUnavailable,
    Ec2Machines,
    Effect,
    GuardedClient,
    JobEvent,
    JobRecord,
    JobState,
    JobStore,
    LaunchRefused,
    LaunchRequest,
    S3LedgerSource,
    UnreachableClock,
    job_cost,
    job_id_for,
    month_of,
    plan_launch,
    run_instances_request,
    transition,
    window_seconds,
)
from tools.ops.research_runner.compute import AwsSettings, Prices
from tools.ops.research_runner.state import format_time

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def no_local_aws_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """手元の AWS の設定（`~/.aws/`）を読まない。"""
    for name in ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "absent-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "absent-credentials"))
    yield


def _client(service: str) -> Any:
    return botocore.session.get_session().create_client(
        service,
        region_name="ap-northeast-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )


J = JobState
E = JobEvent
X = Effect
NA: None = None  # 「—」（起きない組）

#: D37 §5.8 の表を、そのまま写した期待値（行 = 出来事、列 = J0〜J4。(次の状態, すること)）。
#: 次の状態の `None` は「変化なし」。`NA` は「—」。
EXPECTED: dict[JobEvent, tuple[Any, ...]] = {
    E.E1: ((J.J1, X.ADOPT), NA, NA, NA, NA),
    E.E2: ((None, X.RETRY_LAUNCH), NA, NA, NA, NA),
    E.E3: (
        (None, X.RECONCILE),
        (None, X.NONE),
        (None, X.NONE),
        (None, X.NONE),
        (None, X.NONE),
    ),
    E.E4: (NA, (J.J2, X.NONE), NA, NA, NA),
    E.E5: (NA, (J.J3, X.RESULT), (J.J3, X.RESULT), NA, NA),
    E.E6: (NA, (J.J3, X.TIMED_OUT), (J.J3, X.TIMED_OUT), NA, NA),
    E.E7: (NA, (J.J4, X.LOST), (J.J4, X.LOST), (None, X.NONE), NA),
    E.E8: (NA, NA, NA, (J.J5, X.END), NA),
    E.E9: (NA, NA, NA, NA, (J.J5, X.LOST_DECIDE)),
    E.E10: (
        (J.J5, X.END),
        (J.J5, X.TERMINATE),
        (J.J5, X.TERMINATE),
        (J.J5, X.END),
        (J.J5, X.END),
    ),
    E.E11: (
        (None, X.NONE),
        (None, X.WAIT_UNREACHABLE),
        (None, X.WAIT_UNREACHABLE),
        (None, X.WAIT_UNREACHABLE),
        (None, X.WAIT_UNREACHABLE),
    ),
    E.E12: ((None, X.NONE),) * 5,
    E.E13: (NA, (J.J4, X.TERMINATE), NA, NA, NA),
}
COLUMNS = (J.J0, J.J1, J.J2, J.J3, J.J4)


@pytest.mark.parametrize("event", list(JobEvent))
@pytest.mark.parametrize("state", list(JobState))
def test_every_cell_of_the_job_table(state: JobState, event: JobEvent) -> None:
    """全マス（6 状態 × 13 出来事）。「—」と終端の J5 は `INVALID`（状態は変えない）。"""
    step = transition(state, event)
    if state is J.J5:
        assert step.to is None and step.effect is X.INVALID
        return
    expected = EXPECTED[event][COLUMNS.index(state)]
    if expected is None:
        assert step.to is None and step.effect is X.INVALID
    else:
        assert (step.to, step.effect) == expected


def test_the_table_has_no_cell_outside_the_design() -> None:
    cells = {
        (state, event)
        for event, row in EXPECTED.items()
        for state, cell in zip(COLUMNS, row, strict=True)
        if cell is not None
    }
    assert set(TRANSITIONS) == cells


# --- AWS の口: 呼ぶ操作の一覧（仮置き 61） ---------------------------------------------------


def test_the_allowed_operations_are_fixed() -> None:
    assert EC2_OPERATIONS == {"run_instances", "describe_instances", "terminate_instances"}
    assert LEDGER_OPERATIONS == {"head_object", "get_object"}


def test_the_guard_refuses_any_other_operation() -> None:
    class Client:
        def run_instances(self) -> str:
            return "ok"

        def create_tags(self) -> str:
            return "no"

    guarded = GuardedClient(Client(), EC2_OPERATIONS)
    assert guarded.run_instances() == "ok"
    with pytest.raises(PermissionError, match="create_tags"):
        guarded.create_tags()


def test_the_module_calls_only_allowed_client_operations() -> None:
    """AWS の口の実物が `client.<操作>(…)` で呼ぶ名前は、許した一覧の中だけ（ソースを読む）。"""
    tree = ast.parse(Path(cloud.__file__).read_text(encoding="utf-8"))
    called = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "client"
    }
    assert called
    assert called <= EC2_OPERATIONS | LEDGER_OPERATIONS


def _ec2() -> tuple[Ec2Machines, Stubber]:
    client = _client("ec2")
    return Ec2Machines(client_factory=lambda: client), Stubber(client)


REQUEST = LaunchRequest(
    job_id="h-20261206-x-run-v1-a1",
    commit="c" * 40,
    research_bucket="odyssey-research-test",
    disk_gib=42,
    launch_template="odyssey-compute",
)


def test_launch_sends_the_template_tags_disk_and_client_token() -> None:
    machines, stub = _ec2()
    stub.add_response(
        "run_instances",
        {"Instances": [{"InstanceId": "i-0123456789abcdef0"}]},
        run_instances_request(REQUEST),
    )
    with stub:
        assert machines.launch(REQUEST) == "i-0123456789abcdef0"
    stub.assert_no_pending_responses()
    body = run_instances_request(REQUEST)
    tags = {tag["Key"]: tag["Value"] for tag in body["TagSpecifications"][0]["Tags"]}
    assert tags == {
        "Project": "odyssey-compute",
        "OdysseyJobId": REQUEST.job_id,
        "OdysseyJobKind": "job",
        "OdysseyCommit": REQUEST.commit,
        "OdysseyResearchBucket": "odyssey-research-test",
    }
    assert body["ClientToken"] == REQUEST.job_id
    assert body["BlockDeviceMappings"][0]["Ebs"]["VolumeSize"] == 42
    assert body["LaunchTemplate"]["LaunchTemplateName"] == "odyssey-compute"


@pytest.mark.parametrize(
    ("code", "status", "kind"),
    [
        ("UnauthorizedOperation", 403, "denied"),
        ("InsufficientInstanceCapacity", 400, "refused"),
        ("InternalError", 503, "unreachable"),
    ],
)
def test_launch_failures_are_classified(code: str, status: int, kind: str) -> None:
    machines, stub = _ec2()
    stub.add_client_error("run_instances", code, http_status_code=status)
    with stub:
        if kind == "unreachable":
            with pytest.raises(CloudUnavailable):
                machines.launch(REQUEST)
        else:
            with pytest.raises(LaunchRefused) as raised:
                machines.launch(REQUEST)
            assert raised.value.denied is (kind == "denied")


def test_find_reads_all_pages_and_terminate_sends_the_ids() -> None:
    machines, stub = _ec2()
    filters = [
        {"Name": "tag:Project", "Values": ["odyssey-compute"]},
        {"Name": "tag:OdysseyJobId", "Values": ["job-1"]},
    ]
    page = {"Instances": [{"InstanceId": "i-2", "State": {"Name": "running"}}]}
    stub.add_response(
        "describe_instances", {"Reservations": [page], "NextToken": "t"}, {"Filters": filters}
    )
    last = {"Instances": [{"InstanceId": "i-1", "State": {"Name": "terminated"}}]}
    stub.add_response(
        "describe_instances",
        {"Reservations": [last]},
        {"Filters": filters, "NextToken": "t"},
    )
    stub.add_response("terminate_instances", {}, {"InstanceIds": ["i-2"]})
    with stub:
        found = machines.find("job-1")
        assert [(item.instance_id, item.alive) for item in found] == [("i-1", False), ("i-2", True)]
        machines.terminate(item.instance_id for item in found if item.live)
        machines.terminate([])  # 空なら呼ばない
    stub.assert_no_pending_responses()


def test_the_ledger_source_reads_head_and_body() -> None:
    client = _client("s3")
    source = S3LedgerSource(
        bucket="ledger", key="trial_ledger.jsonl", client_factory=lambda: client
    )
    stub = Stubber(client)
    stub.add_response("head_object", {"ETag": '"e1"'}, {"Bucket": "ledger", "Key": ANY})
    stub.add_response(
        "get_object",
        {"ETag": '"e1"', "Body": io.BytesIO(b"line\n")},
        {"Bucket": "ledger", "Key": "trial_ledger.jsonl"},
    )
    stub.add_client_error("head_object", "404", http_status_code=404)
    stub.add_client_error("get_object", "InternalError", http_status_code=500)
    with stub:
        assert source.etag() == '"e1"'
        found = source.read()
        assert found is not None and found[0] == b"line\n"
        assert source.etag() is None
        with pytest.raises(CloudUnavailable):
            source.read()


# --- 記録・台数・費用 -----------------------------------------------------------------------


def test_job_ids_follow_the_design() -> None:
    assert job_id_for("h-1", "run", 2, 3) == "h-1-run-v2-a3"
    with pytest.raises(ValueError):
        job_id_for("bad id", "run", 1, 1)


def test_the_window_is_prepare_limit_charts_upload_and_margin() -> None:
    assert window_seconds(1000) == 3600 + 1000 + 1800 + 3600 + 600


SETTINGS = AwsSettings(
    research_bucket="odyssey-research-test",
    profile="odyssey-runner",
    launch_template="odyssey-compute",
    max_machines=3,
    max_reviews=1,
    monthly_budget_usd=50.0,
    prices=Prices(
        instance_hour=0.2604, disk_gb_month=0.096, public_ip_hour=0.005, storage_month=5.0
    ),
    workcopy_root=Path("/tmp/unused"),
)


def _record(
    job_id: str, *, kind: str = "run", state: JobState = J.J2, hours_ago: float = 1.0
) -> JobRecord:
    launched = NOW - timedelta(hours=hours_ago)
    return JobRecord(
        job_id=job_id,
        card_id="h-1",
        kind=kind,
        version=1,
        attempt=1,
        state=state.name,
        launched_at=format_time(launched),
        deadline_at=format_time(launched + timedelta(hours=10)),
        time_limit_seconds=3600,
        disk_gib=30,
    )


def _plan(records: list[JobRecord], kind: str = "run", **changes: Any) -> Any:
    settings = dataclasses.replace(SETTINGS, **changes)
    return plan_launch(
        records, kind=kind, disk_gib=30, time_limit_seconds=3600, now=NOW, settings=settings
    )


def test_three_machines_at_most() -> None:
    two = [_record("a"), _record("b", state=J.J1)]
    assert _plan(two).allowed
    three = [*two, _record("c", state=J.J0)]
    assert _plan(three).blocked_by == "machines"
    done = [*two, _record("c", state=J.J3), _record("d", state=J.J4), _record("e", state=J.J5)]
    assert _plan(done).allowed


def test_one_review_at_a_time() -> None:
    records = [_record("r", kind="review")]
    assert _plan(records, kind="review").blocked_by == "reviews"
    assert _plan(records, kind="run").allowed


def test_the_budget_counts_used_reserved_new_and_storage() -> None:
    record = _record("a", hours_ago=2)
    used, reserved = job_cost(record, NOW, SETTINGS.prices)
    hourly = 0.2604 + 0.005 + 30 * 0.096 / 730
    assert used == pytest.approx(2 * hourly)
    assert reserved == pytest.approx(8 * hourly)
    plan = _plan([record])
    new = window_seconds(3600) / 3600 * hourly
    assert plan.month_total == pytest.approx(5.0 + 10 * hourly + new)
    assert plan.allowed
    tight = _plan([record], monthly_budget_usd=plan.month_total - 0.01)
    assert tight.blocked_by == "budget" and not tight.allowed


def test_a_job_counts_in_the_month_it_was_launched() -> None:
    old = _record("old", hours_ago=24 * 10)  # 先月（11 月 26 日）に起こした
    old.ended_at = format_time(NOW - timedelta(days=9))
    assert month_of(NOW) == "2026-12"
    assert _plan([old]).month_total == pytest.approx(_plan([]).month_total)


def test_job_records_round_trip(tmp_path: Path) -> None:
    store = JobStore(tmp_path)
    record = _record("a")
    store.save(record)
    assert store.load("a") == record
    assert store.of_card("h-1") == [record]
    assert store.load("absent") is None


def test_the_unreachable_clock_counts_from_the_first_failure(tmp_path: Path) -> None:
    clock = UnreachableClock(tmp_path)
    assert clock.note("h-1", NOW) == timedelta(0)
    assert clock.note("h-1", NOW + timedelta(hours=2)) == timedelta(hours=2)
    clock.clear("h-1")
    assert clock.note("h-1", NOW + timedelta(hours=3)) == timedelta(0)


# --- done.json の読み方（D37 §5.2.1 の「実行器が読む項目」の表） ---------------


def _done_json(**fields: object) -> bytes:
    import json

    return json.dumps(fields).encode()


def test_parse_done_reads_only_the_listed_items() -> None:
    from tools.cloud.compute_agent.agent import STATUS_FAILED, STATUS_OK

    raw = _done_json(
        status=STATUS_FAILED,
        failures=[
            {"kind": "incomplete_run", "path": "runs/a", "detail": "x"},
            {"kind": "incomplete_run", "path": "runs/b", "detail": "x"},
            {"kind": "surprise", "path": "", "detail": "x"},
            "not a dict",
        ],
        exit_code=0,
        timed_out=False,
        conflicts=[{"kind": "VERSION_DIR_CONFLICT", "path": "v1"}],
        s3_trial_ledger={"state": "changed", "detail": "x"},
        incomplete_runs=["runs/a"],
    )
    marks = cloud.parse_done(raw, "job-1")
    assert marks == cloud.DoneMarks(
        status=STATUS_FAILED,
        failures=("incomplete_run", "other"),
        exit_code=0,
        timed_out=False,
        conflicts=("VERSION_DIR_CONFLICT",),
    )
    ok = cloud.parse_done(_done_json(status=STATUS_OK, exit_code=True, timed_out="yes"), "j")
    assert (ok.status, ok.exit_code, ok.timed_out, ok.failures) == (STATUS_OK, None, False, ())
    assert cloud.parse_done(_done_json(status=STATUS_OK), "j").exit_code is None


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"[]",
        _done_json(exit_code=0, timed_out=False),  # status の無い書式
        _done_json(status="partial", exit_code=0),
        _done_json(status=None, exit_code=0),
    ],
)
def test_parse_done_refuses_an_unreadable_mark(raw: bytes) -> None:
    from tools.ops.hypothesis_cards.repo import ToolFailure

    with pytest.raises(ToolFailure):
        cloud.parse_done(raw, "job-1")


def test_a_job_record_is_failed_only_on_the_failed_status() -> None:
    record = JobRecord(job_id="j", card_id="c", kind="run", version=1, attempt=1)
    assert not record.failed
    assert not dataclasses.replace(record, status="ok").failed
    assert dataclasses.replace(record, status="failed").failed
    assert JobRecord.from_json({**record.to_json(), "status": "failed"}).failed
