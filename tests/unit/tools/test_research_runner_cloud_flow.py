"""Voyager Research Engine の外の仕事（D37 §5.1・§5.5〜§5.8、実装 PR 6）を、偽物の AWS の口と
保存先の口で端から端まで試す。AWS を呼ばない。

- `place: mac`（この PR の既定）では、カードの場所は Mac に固定され、AWS の口に触れない。
- `place: aws` のカードは、起動の印 → `launch.json` と仕事の書式 → 計算機を起こす → 印を拾う →
  いまの終わりの拾い方、の順に進む。S3 の台帳は実行用の worktree に写り、いまの段 4 の流れで
  コミットされる。
- 時間の上限で消えた版・計算機が消えた版・準備ができないまま 70 分・届かない 6 時間・費用の上限・
  台数の上限・カードを終える・食い違いの印。
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.research_runner import (
    CARD_ID,
    EXPERIMENT,
    NAME_ONLY,
    QUEUE,
    RAW,
    TRIAL,
    FakeGit,
    Rig,
    _inject,
    make_rig,
    origin_outcome,
)
from tests.fixtures.research_store import BUCKET, MemoryS3, memory_store, unreachable
from tests.fixtures.runner_ci import review_ledger, trial_ledger
from tools.cloud.compute_agent.reflect import Baseline as AgentBaseline
from tools.cloud.compute_agent.reflect import _plan_payload, plan_ops
from tools.ops.hypothesis_cards.generate import experiment_path
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.bundle import REVIEW_LEDGER
from tools.ops.research_runner.cloud import (
    CloudUnavailable,
    JobRecord,
    JobStore,
    LaunchRefused,
    LaunchRequest,
    Machine,
)
from tools.ops.research_runner.compute import (
    COMPUTE_PATH,
    PLACE_AWS,
    PlaceStore,
    parse_compute,
)
from tools.ops.research_runner.repro import MANIFEST_FILE, OUTCOME_FILE
from tools.ops.research_runner.runner import CloudPorts
from tools.ops.research_runner.store import LocalStore, VersionStores, sha256_hex

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

VERSION_DIR = f"runs/experiments/{EXPERIMENT}/v1"
JOB = f"{CARD_ID}-run-v1-a1"
SHIPPED_COMPUTE = Path(__file__).resolve().parents[3].joinpath(COMPUTE_PATH).read_bytes()


def _shipped_without_new_items() -> dict[str, Any]:
    """出荷ファイルの写しから、D40 で足した 2 つの項目（振り分けの決まり `auto`・写しの項目
    `aws.mirror_mac_results`。実装 PR 5 で出荷ファイルに入った）をキーごと消した設定。
    下の土台は、このテスト群が書かれたときの形（写しは偽）のまま。写しが真の場面は
    Mac の結果の写しのテストで当てる。"""
    import yaml

    data = yaml.safe_load(SHIPPED_COMPUTE)
    assert isinstance(data, dict)
    data.pop("auto", None)
    data["aws"].pop("mirror_mac_results", None)
    return data


def _mac_yaml() -> bytes:
    """出荷ファイルの写しを、切り替えの前の形（`place: mac`・研究の保存先なし・
    D40 の新しい項目なし）に置き換えた設定。"""
    import yaml

    data = _shipped_without_new_items()
    data["place"] = "mac"
    data["aws"]["research_bucket"] = ""
    return yaml.safe_dump(data).encode("utf-8")


#: テストの中の Mac の設定（出荷ファイルの place・研究の保存先に依らない）。
MAC_COMPUTE = _mac_yaml()


def _aws_yaml(**changes: object) -> bytes:
    import yaml

    data = _shipped_without_new_items()
    data["place"] = "aws"
    data["aws"]["research_bucket"] = BUCKET
    data["aws"]["workcopy_root"] = "/unused"
    data["aws"].update(changes)
    return yaml.safe_dump(data).encode("utf-8")


@dataclass
class FakeMachines:
    """計算機の口の偽物（起こした要求・消した識別子を残す。状態は手で進める）。"""

    by_job: dict[str, list[Machine]] = field(default_factory=dict)
    launched: list[LaunchRequest] = field(default_factory=list)
    terminated: list[str] = field(default_factory=list)
    refuse: LaunchRefused | None = None
    unreachable: bool = False
    #: 次の起こす呼び出しで、計算機は起きたが応答が失われる（Voyager Research Engine には
    #: 届かない）。
    lose_response: bool = False

    def launch(self, request: LaunchRequest) -> str:
        if self.unreachable:
            raise CloudUnavailable("偽物: 届かない")
        if self.refuse is not None:
            raise self.refuse
        self.launched.append(request)
        found = self.by_job.get(request.job_id)
        if found:
            return found[0].instance_id
        instance = f"i-{len(self.launched):017x}"
        self.by_job[request.job_id] = [Machine(instance, "running")]
        if self.lose_response:
            self.lose_response = False
            raise CloudUnavailable("偽物: 応答が失われた")
        return instance

    def find(self, job_id: str) -> tuple[Machine, ...]:
        if self.unreachable:
            raise CloudUnavailable("偽物: 届かない")
        return tuple(self.by_job.get(job_id, []))

    def tagged(self) -> tuple[Machine, ...]:
        """目印の計算機すべて（終わっていないもの。取り残しの検査。実装 PR 7）。"""
        if self.unreachable:
            raise CloudUnavailable("偽物: 届かない")
        return tuple(
            replace(machine, job_id=job)
            for job, machines in self.by_job.items()
            for machine in machines
            if machine.live
        )

    def terminate(self, instance_ids: Iterable[str]) -> None:
        if self.unreachable:
            raise CloudUnavailable("偽物: 届かない")
        for instance in instance_ids:
            self.terminated.append(instance)
            for job, machines in self.by_job.items():
                self.by_job[job] = [
                    Machine(m.instance_id, "terminated") if m.instance_id == instance else m
                    for m in machines
                ]

    def gone(self, job_id: str) -> None:
        self.by_job[job_id] = [Machine(m.instance_id, "terminated") for m in self.by_job[job_id]]


@dataclass
class FakeLedger:
    """試行台帳の保存先（S3）の偽物。"""

    data: bytes | None = b""
    unreachable: bool = False
    reads: int = 0

    def etag(self) -> str | None:
        if self.unreachable:
            raise CloudUnavailable("偽物: 台帳に届かない")
        return None if self.data is None else f'"{len(self.data)}-{hash(self.data)}"'

    def read(self) -> tuple[bytes, str] | None:
        if self.unreachable:
            raise CloudUnavailable("偽物: 台帳に届かない")
        self.reads += 1
        etag = self.etag()
        return None if self.data is None or etag is None else (self.data, etag)


@dataclass
class AwsWorld:
    rig: Rig
    client: MemoryS3
    machines: FakeMachines
    ledger: FakeLedger

    def phase(self) -> str:
        return str(self.rig.card(CARD_ID)["phase"])

    def reasons(self) -> list[str]:
        return [item["reason"] for item in self.rig.card(CARD_ID)["reasons"]]

    def global_reasons(self) -> list[str]:
        return [item["reason"] for item in self.rig.state()["reasons"]]

    def job(self, job_id: str = JOB) -> dict[str, object]:
        record = JobStore(self.rig.paths.cloud_dir).load(job_id)
        assert record is not None
        return record.to_json()

    def put(self, key: str, data: bytes) -> None:
        memory_store(self.client).write(key, data)

    def finish(
        self,
        job_id: str = JOB,
        *,
        exit_code: int = 0,
        timed_out: bool = False,
        conflicts: Iterable[str] = (),
        rows: int = 2,
        version_dir: str = VERSION_DIR,
        status: str | None = "ok",
        failures: Iterable[str] = (),
    ) -> None:
        """計算機の係の手順 1〜8 の結果を置く（`started.json` → 版のディレクトリ →
        `done.json`）。"""
        self.put(f"jobs/{job_id}/started.json", b"{}")
        files = {
            "started_at_utc.txt": b"2026-12-06T00:00:00Z\n",
            "exit_code.txt": f"{exit_code}\n".encode(),
            "finished_at_utc.txt": b"2026-12-06T01:00:00Z\n",
            "time.log": b"  1  maximum resident set size\n",
            "search/ledger_execution.json": b'{"execution": 1}',
        }
        if exit_code == 0:
            files[MANIFEST_FILE] = NAME_ONLY
            files[OUTCOME_FILE] = origin_outcome(self.rig.world.main)
        for name, data in files.items():
            self.put(f"{version_dir}/{name}", data)
        if rows:
            self.ledger.data = trial_ledger(rows)
        self.put(
            f"jobs/{job_id}/done.json",
            _done_bytes(job_id, exit_code, timed_out, conflicts, status, failures),
        )
        self.machines.gone(job_id)


def _done_bytes(
    job_id: str,
    exit_code: int | None = 0,
    timed_out: bool = False,
    conflicts: Iterable[str] = (),
    status: str | None = "ok",
    failures: Iterable[str] = (),
) -> bytes:
    """計算機の係（PR #324）が書く形の `done.json`（`status`・`exit_code` が None なら項目を
    書かない）。"""
    done: dict[str, object] = {
        "job_id": job_id,
        "failures": [
            {"kind": kind, "path": f"runs/{index}", "detail": "偽物"}
            for index, kind in enumerate(failures)
        ],
        "exit_code": exit_code,
        "timed_out": timed_out,
        "conflicts": [{"kind": kind, "path": ""} for kind in conflicts],
        "s3_trial_ledger": {"state": "unverified", "detail": "偽物"},
    }
    if status is not None:
        done["status"] = status
    if exit_code is None:
        del done["exit_code"]
    return json.dumps(done).encode()


def _aws_world(tmp_path: Path, **changes: object) -> AwsWorld:
    rig = make_rig(tmp_path)
    compute = _aws_yaml(**changes)
    rig.world.put_on_main({QUEUE: RAW, COMPUTE_PATH: compute})
    client = MemoryS3(page_size=50)
    places = PlaceStore(rig.paths.cloud_dir)
    import yaml

    settings = parse_compute(yaml.safe_load(compute))
    assert settings.aws is not None
    rig.stores = VersionStores(
        local=LocalStore(rig.world.repo),
        remote=memory_store(client),
        is_remote=lambda card_id: places.place_of(card_id) == PLACE_AWS,
        workcopy_root=tmp_path / "workcopy",
    )
    machines = FakeMachines()
    rig.cloud = CloudPorts(settings=settings.aws, machines=machines)
    ledger = FakeLedger()
    rig.ledger = ledger
    # 現行の研究ポリシーの幅の表（架空）は、研究の保存先に写してあることにする（D37 §6.5.5）。
    for name in ("manifest.json", "table.csv"):
        source = rig.world.spread_tables / rig.world.spread_table / name
        key = f"data/spread_tables/{rig.world.spread_table}/{name}"
        client.objects[key] = (source.read_bytes(), {})
    return AwsWorld(rig, client, machines, ledger)


def _to_c4(world: AwsWorld) -> None:
    for _ in range(4):
        world.rig.step()
        if world.phase() == "C4":
            return
    raise AssertionError(f"C4 に入らない: {world.phase()} {world.reasons()}")


# --- place: mac（切り替えの前の形。テストの中の Mac の設定） ----------------------------------


def test_the_mac_setting_keeps_every_card_on_the_mac(tmp_path: Path) -> None:
    import yaml

    mac = parse_compute(yaml.safe_load(MAC_COMPUTE))
    assert mac.place == "mac" and mac.research_bucket is None
    assert mac.aws is not None
    assert (mac.aws.max_machines, mac.aws.max_reviews) == (3, 1)
    assert mac.aws.monthly_budget_usd == 50
    rig = make_rig(tmp_path)
    rig.world.put_on_main({QUEUE: RAW, COMPUTE_PATH: MAC_COMPUTE})
    rig.step()
    rig.step()
    assert rig.card(CARD_ID)["phase"] == "C4"
    assert PlaceStore(rig.paths.cloud_dir).place_of(CARD_ID) == "mac"
    assert rig.wrapper.launched  # いまの包みで起動した
    assert not (rig.paths.cloud_dir / "jobs").exists()


def test_an_aws_setting_without_the_cloud_ports_does_not_take_cards(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    rig.world.put_on_main({QUEUE: RAW, COMPUTE_PATH: _aws_yaml()})
    notes = rig.step()
    assert any("AWS の口" in note for note in notes)
    assert rig.state()["cards"] == []


# --- place: aws の探索の run ------------------------------------------------------------------


def test_an_aws_run_launches_one_machine_and_comes_back_through_the_ledger(
    tmp_path: Path,
) -> None:
    world = _aws_world(tmp_path)
    _to_c4(world)
    assert PlaceStore(world.rig.paths.cloud_dir).place_of(CARD_ID) == "aws"
    assert not world.rig.wrapper.launched  # Mac の包みは呼ばない
    [request] = world.machines.launched
    assert request.job_id == JOB and request.research_bucket == BUCKET
    assert request.disk_gib == 30 + 4 * int(world.rig.card(CARD_ID)["trial_counts"]["1"])
    spec = json.loads(world.client.objects[f"jobs/{JOB}/job.json"][0])
    assert spec["kind"] == "run" and spec["output_prefix"] == ""
    assert spec["argv"][:2] == ["experiment", "run"]
    assert spec["argv"][-2:] == ["--variant-mode", "parallel"]
    # 図の段は止めた（D41 §5 の 3、仮置き 20）: 項目は残し、偽だけを書く。
    assert spec["inputs"]["experiment_bindings"] is True and spec["charts"] is False
    assert spec["time_limit_seconds"] == world.rig.card(CARD_ID)["run"]["limit_seconds"]
    launch = json.loads(world.client.objects[f"{VERSION_DIR}/launch.json"][0])
    assert launch["job_id"] == JOB
    assert world.job()["state"] == "J1"
    # 計算機の印が届く: J2 → 終わり（done.json）→ いまの拾い方（C6・実行記録）
    world.put(f"jobs/{JOB}/started.json", b"{}")
    world.rig.step()
    assert world.job()["state"] == "J2" and world.phase() == "C4"
    world.finish()
    world.rig.step()
    assert world.job()["state"] == "J5"
    assert world.phase() in {"C6", "C7"}
    assert world.rig.card(CARD_ID)["executions"]["1"]["execution"] == 1
    # S3 の台帳の新しい行が実行用の worktree に写った（D37 §5.4.3）
    assert (world.rig.world.exec_dir / TRIAL).read_bytes() == trial_ledger(2)


def test_an_ancestor_check_failure_stops_only_the_aws_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AWS の本番の起動の前に「祖先か」を見る git が失敗: 1 回やり直し、2 回目でカードを止めて問う
    （AWS の起動のツールの失敗と同じ。決定 D46-U24）。答えの後は起動する。"""
    world = _aws_world(tmp_path)

    def broken(self: FakeGit, first: str, second: str) -> bool:
        raise ToolFailure("git merge-base が失敗した: 人工の文")

    with monkeypatch.context() as patch:
        patch.setattr(FakeGit, "is_ancestor_checked", broken)
        for _ in range(8):
            world.rig.step()
            if world.rig.state()["cards"] and world.phase() == "C13":
                break
        assert world.phase() == "C13" and world.reasons() == ["TOOL_FAILURE"]
        assert world.rig.card(CARD_ID)["return_phase"] == "C3"
        assert world.machines.launched == [] and world.rig.state()["waiting_since"] == {}
        assert world.rig.state()["reasons"] == []
    world.rig.world.answer(world.rig.world.issue_for("TOOL_FAILURE").number, "1")
    for _ in range(2):
        world.rig.step()
    assert world.phase() == "C4" and len(world.machines.launched) == 1


def test_mac_slots_and_memory_do_not_hold_back_an_aws_run(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    world.rig.system.memory = 0
    world.rig.system.disk = 0
    _to_c4(world)
    assert world.machines.launched


def test_a_done_mark_without_an_exit_code_is_still_a_run_failure(tmp_path: Path) -> None:
    """終了コードの欠けた `done.json`: 記録には `None` のまま持ち、ふつうの終わりの読み方は 1 のまま
    （D37 §5.8.1 の表）。"""
    world = _aws_world(tmp_path)
    _to_c4(world)
    world.finish(exit_code=1)
    world.put(f"jobs/{JOB}/done.json", _done_bytes(JOB, None))
    world.rig.step()
    assert world.job()["exit_code"] is None
    assert world.phase() == "C13" and world.reasons() == ["RUN_FAILED"]
    assert "終了コード 1" in world.rig.card(CARD_ID)["reasons"][0]["detail"]


def test_a_timed_out_run_fails_and_the_rerun_gets_a_longer_limit(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    _to_c4(world)
    first_limit = int(world.rig.card(CARD_ID)["run"]["limit_seconds"])
    estimate = int(world.rig.card(CARD_ID)["run"]["estimate_seconds"])
    world.finish(exit_code=124, timed_out=True, rows=1)
    world.rig.step()
    assert world.phase() == "C13" and "RUN_FAILED" in world.reasons()
    issue = world.rig.world.issue_for("RUN_FAILED")
    assert "時間の上限で消した" in issue.body
    world.rig.world.answer(issue.number, "1")
    for _ in range(3):
        world.rig.step()
    second = f"{CARD_ID}-run-v1-a2"
    assert world.job(second)["time_limit_seconds"] == first_limit + estimate  # 仮置き 37
    # 再実行の前に包みのファイルを退避した（D25 §4.7）
    assert f"{VERSION_DIR}/runner_attempts/1/launch.json" in world.client.objects


def test_a_lost_machine_without_a_start_row_is_relaunched_once(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    _to_c4(world)
    world.machines.gone(JOB)
    world.rig.step()
    assert world.job()["state"] == "J5"
    assert world.phase() in {"C3", "C4"}
    assert world.reasons() == []
    world.rig.step()
    assert world.machines.launched[-1].job_id == f"{CARD_ID}-run-v1-a2"


def test_a_lost_machine_after_the_start_row_is_a_run_failure(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    _to_c4(world)
    world.ledger.data = (
        json.dumps(
            {
                "digest": "x",
                "entry": {
                    "event": "STARTED",
                    "experiment_name": EXPERIMENT,
                    "experiment_version": 1,
                },
                "prev": None,
            }
        ).encode()
        + b"\n"
    )
    world.machines.gone(JOB)
    world.rig.step()
    assert "RUN_FAILED" in world.reasons()


# --- 反映の計画があるまま計算機が消えた（D37 §5.3.3 の 2027-01-01 の注記） --------------------

_RESULT: dict[str, Any] = {
    "status": "ok",
    "failures": [],
    "exit_code": 0,
    "timed_out": False,
    "conflicts": [],
}


def _lose_with_plan(
    world: AwsWorld,
    job: str = JOB,
    *,
    version_dir: str = VERSION_DIR,
    result: dict[str, Any] | None = _RESULT,
    exit_code: int = 0,
    applied: int | None = None,
) -> list[str]:
    """計算機の係が計画を書き、先頭の `applied` 個の操作（`None` はすべて）を済ませ、`done.json` を
    書く前に消えた形を作る。計画の中身は計算機の係の関数で作る。計画の物の名前を返す。"""
    prefix = f"{version_dir}/"
    store = memory_store(world.client)
    infos = [store.info(info.key) for info in store.list(version_dir)]
    baseline = {
        info.key.removeprefix(prefix): AgentBaseline(sha256=info.sha256 or "", etag=info.etag)
        for info in infos
        if info is not None
    }
    files = {
        "started_at_utc.txt": b"2026-12-06T00:00:00Z\n",
        "finished_at_utc.txt": b"2026-12-06T01:00:00Z\n",
        "time.log": b"  1  maximum resident set size\n",
        "exit_code.txt": f"{exit_code}\n".encode(),
    }
    if exit_code == 0:
        files[MANIFEST_FILE] = NAME_ONLY
        files[OUTCOME_FILE] = origin_outcome(world.rig.world.main)
        files["search/ledger_execution.json"] = b'{"execution": 1}'
    local = {name: entry.sha256 for name, entry in baseline.items()}
    local |= {name: sha256_hex(data) for name, data in files.items()}
    ops = plan_ops(local, baseline)
    world.put(f"jobs/{job}/started.json", b"{}")
    world.put(f"jobs/{job}/reflect_plan.json", _plan_payload(prefix, baseline, ops, result))
    for op in ops[:applied]:
        world.put(prefix + op.name, files[op.name])
    world.ledger.data = trial_ledger(2)
    world.machines.gone(job)
    return [op.name for op in ops]


def _version_objects(world: AwsWorld) -> dict[str, bytes]:
    return {
        key: data
        for key, (data, _) in world.client.objects.items()
        if key.startswith(f"{VERSION_DIR}/")
    }


def test_a_fully_reflected_run_without_a_done_mark_is_taken(tmp_path: Path) -> None:
    """計画がすべて済んでいれば、反映し終わりとして結果を採る（計算し直さない）。"""
    world = _aws_world(tmp_path)
    _to_c4(world)
    _lose_with_plan(world)
    world.client.calls.clear()
    world.rig.step()
    job = world.job()
    assert (job["state"], job["status"], job["exit_code"]) == ("J5", "ok", 0)
    assert world.phase() in {"C6", "C7"}, world.rig.card(CARD_ID)["reasons"]
    assert world.reasons() == []
    assert world.rig.card(CARD_ID)["executions"]["1"]["execution"] == 1
    assert len(world.machines.launched) == 1
    # 照らしは読むだけで、計画は 1 回だけ読む。
    plan_reads = [
        kwargs["Key"]
        for name, kwargs in world.client.calls
        if name == "get_object" and kwargs["Key"].endswith("reflect_plan.json")
    ]
    assert plan_reads == [f"jobs/{JOB}/reflect_plan.json"]
    written = [
        k["Key"] for name, k in world.client.calls if name in {"put_object", "delete_object"}
    ]
    assert not any(key.startswith(f"{VERSION_DIR}/") for key in written)


@pytest.mark.parametrize(
    ("result", "exit_code", "said"),
    [
        ({**_RESULT, "exit_code": 6}, 6, "終了コード 6"),
        ({**_RESULT, "exit_code": 124, "timed_out": True}, 124, "時間の上限で消した"),
        (
            {**_RESULT, "status": "failed", "failures": [{"kind": "incomplete_run"}]},
            0,
            "上げきれず",
        ),
        # 結果を決められない: 終了コード 0 が正本にあっても採らない。
        (None, 0, "計画に仕事の結果が書かれていない"),
        ({**_RESULT, "exit_code": None}, 0, "終了コードが無い"),
        ({**_RESULT, "status": "partial"}, 0, "status が無いか知らない値"),
    ],
    ids=["exit", "timed_out", "failed", "no_result", "no_exit_code", "bad_status"],
)
def test_a_fully_reflected_run_that_failed_or_is_unclear_is_asked(
    tmp_path: Path, result: dict[str, Any] | None, exit_code: int, said: str
) -> None:
    world = _aws_world(tmp_path)
    _to_c4(world)
    _lose_with_plan(world, result=result, exit_code=exit_code)
    world.rig.step()
    assert world.phase() == "C13" and world.reasons() == ["RUN_FAILED"]
    assert said in world.rig.card(CARD_ID)["reasons"][0]["detail"]
    assert world.job()["state"] == "J5" and len(world.machines.launched) == 1


def test_a_fully_reflected_run_keeps_its_artifact_conflict(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    _to_c4(world)
    _lose_with_plan(world, result={**_RESULT, "conflicts": [{"kind": "RUN_ARTIFACT_CONFLICT"}]})
    world.rig.step()
    assert world.reasons() == ["RUN_ARTIFACT_CONFLICT"]


@pytest.mark.parametrize("case", ["partial", "untouched", "conflict", "unreadable", "other_dir"])
def test_a_partly_reflected_run_stops_without_touching_the_canonical_copy(
    tmp_path: Path, case: str
) -> None:
    """計画が済みきっていなければ、正本を変えずに `VERSION_DIR_CONFLICT` で止めて知らせる。"""
    world = _aws_world(tmp_path)
    _to_c4(world)
    _lose_with_plan(world, applied={"partial": 2, "untouched": 0}.get(case))
    if case == "conflict":
        world.put(f"{VERSION_DIR}/time.log", b"by someone else")
    plan_key = f"jobs/{JOB}/reflect_plan.json"
    if case == "unreadable":
        world.put(plan_key, b"{}")
    if case == "other_dir":
        raw = world.client.objects[plan_key][0]
        world.put(plan_key, raw.replace(b"/v1/", b"/v2/"))
    before = _version_objects(world)
    world.rig.step()
    assert world.phase() == "C13" and world.reasons() == ["VERSION_DIR_CONFLICT"]
    assert _version_objects(world) == before
    shown = {
        "partial": "照らし: 途中",
        "untouched": "照らし: 手つかず",
        "conflict": "照らし: 食い違い",
    }.get(case, "反映の計画を読めない")
    body = world.rig.world.issue_for("VERSION_DIR_CONFLICT").body
    assert "done.json を書く前に消えた" in body and shown in body
    assert world.job()["state"] == "J5" and len(world.machines.launched) == 1
    # 開始の行は e9 と同じく実行記録の PR で git に入れる。
    state = world.rig.state()
    asked = any(item["purpose"] == "ledger" for item in world.rig.card(CARD_ID)["exec_requests"])
    assert asked or state["exec_pr"] or state["exec_sending"]
    world.rig.step(minutes=60)
    assert world.reasons() == ["VERSION_DIR_CONFLICT"]  # 自動では外れない


def _unreadable_version_dir(world: AwsWorld, patch: pytest.MonkeyPatch) -> None:
    """版のディレクトリの物の頭を読む所だけ、研究の保存先に届かなくする。"""
    original = world.client.head_object

    def head_object(**kwargs: Any) -> Any:
        if str(kwargs["Key"]).startswith(f"{VERSION_DIR}/"):
            raise unreachable()
        return original(**kwargs)

    patch.setattr(world.client, "head_object", head_object)


#: 版のディレクトリの物の名前の代わりに入れる、特徴のある名前。
_MARK = "Q9OBJECTNAME"


def _everything_said(world: AwsWorld, notes: Iterable[str]) -> str:
    """問いと知らせの issue の題・本文・書き込み、カードの止まり、仕事の記録、1 歩の知らせの行。"""
    issues = [
        "\n".join([issue.title, issue.body, *(comment.body for comment in issue.comments)])
        for issue in world.rig.world.issues.values()
    ]
    return "\n".join(
        [*issues, json.dumps(world.rig.card(CARD_ID)), json.dumps(world.job()), *notes]
    )


@pytest.mark.parametrize(
    "broken",
    [
        "not_json",
        "key",
        "action",
        "sha",
        "baseline",
        "prefix",
        "result",
        "partial",
        "conflict",
    ],
)
def test_no_object_name_reaches_the_issue_when_the_plan_is_broken(
    tmp_path: Path, broken: str
) -> None:
    """止まりの問い・知らせ・状態に、計画と版のディレクトリの物の名前を出さない（issue は公開）。"""
    world = _aws_world(tmp_path)
    _to_c4(world)
    _lose_with_plan(world, applied=2 if broken == "partial" else None)
    plan_key = f"jobs/{JOB}/reflect_plan.json"
    plan = json.loads(world.client.objects[plan_key][0])
    extra = {"action": "put", "name": f"search/{_MARK}.json", "sha256": "0" * 64}
    if broken == "key":
        extra["name"] = f"../{_MARK}"
    elif broken == "action":
        extra["action"] = _MARK
    elif broken == "sha":
        extra["sha256"] = None  # type: ignore[assignment]
    elif broken == "baseline":
        plan["baseline"][f"search/{_MARK}.json"] = {}
    elif broken == "prefix":
        plan["remote_prefix"] = f"runs/experiments/{_MARK}/v1/"
    elif broken == "result":
        plan["result"] = {"status": _MARK, "failures": [{"kind": _MARK}]}
    if broken != "result":
        plan["ops"].append(extra)
    world.put(plan_key, _MARK.encode() if broken == "not_json" else json.dumps(plan).encode())
    if broken == "conflict":
        world.put(f"{VERSION_DIR}/search/{_MARK}.json", b"by someone else")
    said = _everything_said(world, world.rig.step())
    assert world.reasons() == ["RUN_FAILED" if broken == "result" else "VERSION_DIR_CONFLICT"]
    assert _MARK not in said


def test_no_object_name_is_said_while_the_store_is_unreachable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """照らしの途中で届かないときの知らせと、6 時間の後の問いにも、物の名前を出さない。"""
    world = _aws_world(tmp_path)
    _to_c4(world)
    _lose_with_plan(world)
    plan_key = f"jobs/{JOB}/reflect_plan.json"
    plan = json.loads(world.client.objects[plan_key][0])
    name = f"{_MARK}.json"
    plan["ops"].insert(0, {"action": "put", "name": name, "sha256": "0" * 64})
    world.put(plan_key, json.dumps(plan).encode())
    world.put(f"{VERSION_DIR}/{name}", b"x")
    _unreadable_version_dir(world, monkeypatch)
    said = _everything_said(world, world.rig.step())
    assert "照らしの途中で、研究の保存先に届かない" in said and _MARK not in said
    said = _everything_said(world, world.rig.step(minutes=6 * 60 + 5))
    assert world.reasons() == ["TOOL_FAILURE"] and _MARK not in said


def test_an_unreachable_store_while_comparing_the_plan_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """照らしの途中で届かなければ、記録を変えずに次の 1 歩でやり直す。"""
    world = _aws_world(tmp_path)
    _to_c4(world)
    world.put(f"jobs/{JOB}/started.json", b"{}")
    world.rig.step()
    _lose_with_plan(world)
    with monkeypatch.context() as patch:
        _unreadable_version_dir(world, patch)
        world.rig.step()
        assert world.job()["state"] == "J2" and world.reasons() == []
    world.rig.step()
    assert world.job()["state"] == "J5" and world.phase() in {"C6", "C7"}


def test_a_machine_never_ready_is_terminated_after_seventy_minutes(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    _to_c4(world)
    world.rig.step(minutes=71)
    assert world.machines.terminated  # e13: Voyager Research Engine が消した
    assert world.job()["state"] == "J5"


def test_six_hours_unreachable_stops_the_card(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    _to_c4(world)
    world.machines.unreachable = True
    notes = world.rig.step()
    assert any("6 時間まで変化なし" in note for note in notes)
    assert world.reasons() == [] and world.phase() == "C4"
    world.rig.step(minutes=60 * 5)
    assert world.reasons() == []
    world.rig.step(minutes=61)
    assert world.reasons() == ["TOOL_FAILURE"]


def test_three_machines_at_most_across_cards(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    jobs = JobStore(world.rig.paths.cloud_dir)
    for index in range(3):
        jobs.save(
            JobRecord(
                job_id=f"other-{index}",
                card_id="other",
                kind="run",
                version=1,
                attempt=1,
                state="J2",
                launched_at="2026-11-20T00:00:00Z",
                disk_gib=30,
            )
        )
    for _ in range(3):
        world.rig.step()
    assert world.phase() == "C3" and not world.machines.launched


def test_the_monthly_budget_stops_launching_and_lifts_next_month(tmp_path: Path) -> None:
    world = _aws_world(tmp_path, monthly_budget_usd=1)
    for _ in range(3):
        world.rig.step()
    assert "CLOUD_BUDGET" in world.global_reasons()
    assert not world.machines.launched and world.phase() == "C3"
    issue = world.rig.world.issue_for("CLOUD_BUDGET")
    world.rig.step(minutes=60)
    assert "CLOUD_BUDGET" in world.global_reasons()  # 同じ月の間は外れない
    # 翌月の 1 日（UTC）に自動で外れる（D37 §5.6）。上限の数え（設定）は人間の PR で上がった想定。
    assert world.rig.cloud is not None
    world.rig.cloud = replace(
        world.rig.cloud, settings=replace(world.rig.cloud.settings, monthly_budget_usd=50)
    )
    world.rig.clock.advance(days=40)
    world.rig.step()
    assert "CLOUD_BUDGET" not in world.global_reasons()
    assert world.rig.world.issues[issue.number].closed
    assert world.machines.launched


def test_launch_failures_for_an_hour_stop_the_card(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    world.machines.refuse = LaunchRefused("InsufficientInstanceCapacity", denied=False)
    for _ in range(3):
        world.rig.step()
    assert world.reasons() == [] and world.phase() == "C3"
    world.rig.step(minutes=61)
    assert world.reasons() == ["TOOL_FAILURE"]


def test_ending_the_card_terminates_its_machine(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    _to_c4(world)
    world.finish(exit_code=3, rows=1)
    world.rig.step()
    assert "RUN_FAILED" in world.reasons()
    world.machines.by_job[JOB] = [Machine("i-left", "running")]  # まだ消えていない計算機
    record = JobStore(world.rig.paths.cloud_dir).load(JOB)
    assert record is not None
    JobStore(world.rig.paths.cloud_dir).save(replace(record, state="J2", exit_code=None))
    issue = world.rig.world.issue_for("RUN_FAILED")
    world.rig.world.answer(issue.number, "2")
    for _ in range(2):
        world.rig.step()
    assert "i-left" in world.machines.terminated
    assert world.job()["state"] == "J5"


def test_a_run_artifact_conflict_keeps_the_card_stopped(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    _to_c4(world)
    world.finish(conflicts=("RUN_ARTIFACT_CONFLICT",))
    world.rig.step()
    assert world.phase() == "C13"
    assert world.reasons() == ["RUN_ARTIFACT_CONFLICT"]
    world.rig.step(minutes=60)
    assert world.reasons() == ["RUN_ARTIFACT_CONFLICT"]  # 自動では外れない


# --- 試行台帳の写し（D37 §5.4.3、仮置き 20・21・50） ------------------------------------------


def test_the_ledger_copy_refuses_a_different_head(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    (world.rig.world.exec_dir / TRIAL).write_bytes(trial_ledger(1, name="z"))
    world.ledger.data = trial_ledger(2)
    world.rig.step()
    assert "LEDGER_CHECK_FAILED" in world.global_reasons()
    assert (world.rig.world.exec_dir / TRIAL).read_bytes() == trial_ledger(1, name="z")
    world.rig.step()
    assert "LEDGER_CHECK_FAILED" in world.global_reasons()  # 直るまで外れない


def test_the_ledger_is_read_only_when_its_etag_changes(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    _to_c4(world)
    world.ledger.data = trial_ledger(2)
    world.rig.step()
    reads = world.ledger.reads
    world.rig.step()
    assert world.ledger.reads == reads  # 仮置き 50
    world.ledger.data = trial_ledger(4)
    world.rig.step()
    assert world.ledger.reads == reads + 1


def test_without_an_s3_ledger_an_aws_run_does_not_launch(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    world.rig.ledger = None
    for _ in range(4):
        world.rig.step()
    assert not world.machines.launched
    assert world.reasons() == ["TOOL_FAILURE"]


def test_moving_time_does_not_hold_back_the_machine_record(tmp_path: Path) -> None:
    """記録の時刻は計算機を起こした時刻（費用の数えの始まり）。"""
    world = _aws_world(tmp_path)
    _to_c4(world)
    record = world.job()
    assert record["launched_at"] and record["deadline_at"]
    assert str(record["deadline_at"]) > str(record["launched_at"])


# --- 審査・再現・関門のレポート・最終検証（AWS のカード） ----------------------------------------


EXPERIMENT_CONFIG = (
    b'snapshots:\n  standard: "' + b"1" * 64 + b'"\n  candidate: "' + b"2" * 64 + b'"\n'
    b'swap_table:\n  version_id: "' + b"3" * 64 + b'"\n'
)


def _aws_card(tmp_path: Path, phase: str, **fields: object) -> AwsWorld:
    world = _aws_world(tmp_path)
    _inject(world.rig, phase, **fields)
    world.rig.world.put_on_main(
        {experiment_path(EXPERIMENT, version): EXPERIMENT_CONFIG for version in (1, 2)}
    )
    PlaceStore(world.rig.paths.cloud_dir).fix(CARD_ID, "aws", "2026-12-06T00:00:00Z")
    if world.rig.card(CARD_ID)["repro"] is None:  # 再現の前: 版 1 の元の計算の記録を置く
        world.put(f"{VERSION_DIR}/{MANIFEST_FILE}", NAME_ONLY)
        world.put(f"{VERSION_DIR}/{OUTCOME_FILE}", origin_outcome(world.rig.world.main))
    return world


def _launched_jobs(world: AwsWorld) -> list[str]:
    return [request.job_id for request in world.machines.launched]


def _done(
    world: AwsWorld,
    job: str,
    exit_code: int = 0,
    *,
    timed_out: bool = False,
    status: str | None = "ok",
    failures: Iterable[str] = (),
) -> None:
    world.put(
        f"jobs/{job}/done.json",
        _done_bytes(job, exit_code, timed_out, (), status, failures),
    )
    world.machines.gone(job)


def test_gate_item_three_runs_as_one_report_job_per_version(tmp_path: Path) -> None:
    world = _aws_card(tmp_path, "C9")
    world.rig.step()
    jobs = _launched_jobs(world)
    assert jobs == [f"{CARD_ID}-report-v1-a1", f"{CARD_ID}-report-v2-a1"]
    spec = json.loads(world.client.objects[f"jobs/{jobs[1]}/job.json"][0])
    assert spec["kind"] == "report" and spec["charts"] is False
    assert spec["inputs"]["snapshots"] == ["1" * 64, "2" * 64]
    assert spec["inputs"]["swap_tables"] == ["3" * 64]
    assert spec["version_dir"]["version"] == 2
    assert world.rig.gate.calls == 0  # 終わるまで関門を当てない
    for job in jobs:
        world.put(f"jobs/{job}/started.json", b"{}")
        _done(world, job)
    world.rig.step()
    assert world.rig.gate.seen[0].report_codes == {"1": 0, "2": 0}
    assert not any(name.startswith("report-v") for name in world.rig.card(CARD_ID)["procs"])


def test_a_review_job_copies_back_only_an_appended_review_ledger(tmp_path: Path) -> None:
    world = _aws_card(tmp_path, "C10", reservations=["review"], checks={"gate_passed": True})
    world.rig.step()
    job = f"{CARD_ID}-review-v2-a1"
    assert _launched_jobs(world) == [job]
    proc = world.rig.card(CARD_ID)["procs"]["review"]
    assert proc["job_id"] == job and proc["slots"] == 0
    world.put(f"jobs/{job}/adoption_reviews.jsonl", review_ledger(1))
    _done(world, job)
    world.rig.step()
    assert (world.rig.world.exec_dir / REVIEW_LEDGER).read_bytes() == review_ledger(1)
    assert world.job(job)["state"] == "J5"


def test_a_review_copy_that_rewrites_the_ledger_stops_the_card(tmp_path: Path) -> None:
    world = _aws_card(tmp_path, "C10", reservations=["review"], checks={"gate_passed": True})
    world.rig.step()
    job = f"{CARD_ID}-review-v2-a1"
    (world.rig.world.exec_dir / REVIEW_LEDGER).write_bytes(review_ledger(2))
    world.put(f"jobs/{job}/adoption_reviews.jsonl", review_ledger(1))
    _done(world, job)
    world.rig.step()
    assert "LEDGER_CHECK_FAILED" in world.reasons()
    assert (world.rig.world.exec_dir / REVIEW_LEDGER).read_bytes() == review_ledger(2)


def test_one_review_at_a_time_on_aws(tmp_path: Path) -> None:
    world = _aws_card(tmp_path, "C10", reservations=["review"], checks={"gate_passed": True})
    JobStore(world.rig.paths.cloud_dir).save(
        JobRecord(
            job_id="other-review",
            card_id="other",
            kind="review",
            version=1,
            attempt=1,
            state="J2",
            launched_at="2026-11-20T00:00:00Z",
            disk_gib=30,
        )
    )
    world.rig.step()
    assert not world.machines.launched
    assert "review" in world.rig.card(CARD_ID)["reservations"]


def test_a_reproduction_runs_on_aws_and_its_exit_code_is_read_as_before(tmp_path: Path) -> None:
    world = _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    world.rig.step()
    job = f"{CARD_ID}-reproduce-v1-a1"
    assert job in _launched_jobs(world)
    spec = json.loads(world.client.objects[f"jobs/{job}/job.json"][0])
    assert spec["argv"][:2] == ["experiment", "reproduce"] and "--variant-mode" in spec["argv"]
    _done(world, job)
    world.rig.step()
    assert world.rig.card(CARD_ID)["repro"] == "MATCH"


def test_a_lost_reproduction_is_retried_once(tmp_path: Path) -> None:
    world = _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    world.rig.step()
    world.machines.gone(f"{CARD_ID}-reproduce-v1-a1")
    world.rig.step()
    world.rig.step()
    assert f"{CARD_ID}-reproduce-v1-a2" in _launched_jobs(world)


def test_a_card_keeps_its_place_when_the_setting_changes(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    world.rig.step()
    assert PlaceStore(world.rig.paths.cloud_dir).place_of(CARD_ID) == "aws"
    world.rig.world.put_on_main({COMPUTE_PATH: MAC_COMPUTE})
    _to_c4(world)
    assert world.machines.launched and not world.rig.wrapper.launched


def test_start_rows_go_to_git_while_the_run_is_running(tmp_path: Path) -> None:
    """開始の行も早く git に入る（D37 の仮置き 20）: 写した後に「台帳の行だけ」の実行記録を頼む。"""
    world = _aws_world(tmp_path)
    _to_c4(world)
    world.ledger.data = trial_ledger(1)
    world.rig.step()
    assert (world.rig.world.exec_dir / TRIAL).read_bytes() == trial_ledger(1)
    state = world.rig.state()
    requests = world.rig.card(CARD_ID)["exec_requests"]
    assert state["exec_pr"] is not None or any(item["purpose"] == "ledger" for item in requests)


def test_a_foreign_launch_mark_is_the_cards_tool_failure(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    world.put(f"{VERSION_DIR}/launch.json", b'{"job_id": "someone-else"}')
    for _ in range(3):
        world.rig.step()
    assert not world.machines.launched
    assert world.reasons() == ["TOOL_FAILURE"]


def test_six_hours_unreachable_before_launch_stops_the_card(tmp_path: Path) -> None:
    """起動待ちの段で S3 の台帳に届かない: 段が通信を試さない 1 歩でも時計は消えない
    （Codex 1 巡目）。"""
    world = _aws_world(tmp_path)
    world.ledger.unreachable = True
    for _ in range(3):
        world.rig.step()
    assert world.phase() == "C3" and world.reasons() == []
    world.rig.step(minutes=60 * 5)
    assert world.reasons() == []
    world.rig.step(minutes=61)
    assert world.reasons() == ["TOOL_FAILURE"]
    assert not world.machines.launched


def test_each_report_job_gets_its_own_version_directory(tmp_path: Path) -> None:
    """版 1 の仕事には版 1 の一覧のダイジェスト（いまの run の版ではない。Codex 2 巡目）。"""
    from tools.cloud.compute_agent.job import listing_digest
    from tools.ops.runner_ci.model import sha256_hex

    v2 = f"runs/experiments/{EXPERIMENT}/v2"
    world = _aws_card(
        tmp_path,
        "C9",
        run={"version": 2, "attempt": 1, "version_dir": str(world_dir(tmp_path, v2))},
    )
    world.put(f"{VERSION_DIR}/report.md", b"v1")
    world.put(f"{v2}/report.md", b"v2 differs")
    world.rig.step()
    for version, prefix in ((1, VERSION_DIR), (2, v2)):
        spec = json.loads(world.client.objects[f"jobs/{CARD_ID}-report-v{version}-a1/job.json"][0])
        names = {
            key[len(prefix) + 1 :]: sha256_hex(data)
            for key, (data, _meta) in world.client.objects.items()
            if key.startswith(prefix + "/")
        }
        assert spec["version_dir"]["listing_digest"] == listing_digest(names)


def world_dir(tmp_path: Path, prefix: str) -> Path:
    return tmp_path / "repo" / prefix


def test_a_stopped_card_does_not_relaunch_a_waiting_job(tmp_path: Path) -> None:
    """起こせないまま 1 時間で止まったカードは、空きが戻っても答えの前に起こさない
    （Codex 2 巡目）。"""
    world = _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    world.machines.refuse = LaunchRefused("InsufficientInstanceCapacity", denied=False)
    world.rig.step()
    world.rig.step(minutes=61)
    assert "TOOL_FAILURE" in world.reasons()
    world.machines.refuse = None
    for _ in range(3):
        world.rig.step()
    assert not world.machines.launched


def test_a_job_spec_not_yet_written_is_written_again_without_a_retry(tmp_path: Path) -> None:
    """書式を置く前に届かなくなった仕事は、置き直して起こす（失われた仕事のやり直しの回数を
    使わない。Codex 3 巡目）。"""
    world = _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    world.client.fail("put_object", times=1)
    notes = world.rig.step()
    assert any("届かない" in note for note in notes)
    job = f"{CARD_ID}-reproduce-v1-a1"
    assert f"jobs/{job}/job.json" not in world.client.objects
    world.rig.step()
    assert f"jobs/{job}/job.json" in world.client.objects
    assert _launched_jobs(world) == [job]
    retries = world.rig.card(CARD_ID)["retries"]
    assert "reproduce_lost" not in retries and not any(k.startswith("cloud_lost") for k in retries)
    assert world.reasons() == []


def test_conversion_snapshots_are_fetched_too(tmp_path: Path) -> None:
    """換算の snapshot も計算機が取ってくる（重複なし。Codex 4 巡目）。"""
    world = _aws_card(tmp_path, "C9")
    config = EXPERIMENT_CONFIG + (
        b'conversion_snapshots:\n  standard: "'
        + b"4" * 64
        + b'"\n  candidate: "'
        + b"1" * 64
        + b'"\n'
    )
    world.rig.world.put_on_main({experiment_path(EXPERIMENT, 1): config})
    world.rig.step()
    spec = json.loads(world.client.objects[f"jobs/{CARD_ID}-report-v1-a1/job.json"][0])
    assert spec["inputs"]["snapshots"] == ["1" * 64, "2" * 64, "4" * 64]


def test_review_rows_added_outside_the_runner_do_not_block_an_aws_review(tmp_path: Path) -> None:
    """Voyager Research Engine の外で審査台帳の行が main に入っても、安全な早送りの後に審査を
    起こす（Codex 5 巡目）。"""
    world = _aws_card(tmp_path, "C10", reservations=["review"], checks={"gate_passed": True})
    world.rig.world.put_on_main({REVIEW_LEDGER: review_ledger(1)})
    world.rig.step()
    assert (world.rig.world.exec_dir / REVIEW_LEDGER).read_bytes() == review_ledger(1)
    assert _launched_jobs(world) == [f"{CARD_ID}-review-v2-a1"]


def test_an_adopted_machine_uses_the_time_of_the_launch_request(tmp_path: Path) -> None:
    """応答が失われた起動を次の 1 歩で引き取るとき、起動時刻は起こす呼び出しの時刻（記録を
    作った時刻ではない）。準備中の計算機を 70 分の守りで誤って消さない（Codex 6 巡目）。"""
    world = _aws_world(tmp_path)
    world.rig.step()
    world.machines.lose_response = True
    for _ in range(3):
        world.rig.step()
        if world.machines.launched:
            break
    store = JobStore(world.rig.paths.cloud_dir)
    record = store.load(JOB)
    assert record is not None and record.state == "J0" and record.launch_requested_at
    store.save(replace(record, created_at="2026-01-01T00:00:00Z"))  # 記録はずっと前に作った
    _to_c4(world)
    adopted = world.job()
    assert adopted["launched_at"] == record.launch_requested_at
    world.rig.step(minutes=30)
    assert not world.machines.terminated


# --- done.json の結末（status・failures）と時間の上限（D37 §5.2.1 の 16） ----------------


def test_a_failed_status_with_exit_code_zero_is_a_run_failure(tmp_path: Path) -> None:
    """計算機の係が上げきれずに失敗として終わった run は、終了コードが 0 でも `RUN_FAILED`
    （成功として C6 へ進まない）。問いには上げきれなかった物の種類だけを書く。"""
    world = _aws_world(tmp_path)
    _to_c4(world)
    world.finish(exit_code=0, status="failed", failures=("incomplete_run", "unsupported_file"))
    world.rig.step()
    assert world.phase() == "C13" and world.reasons() == ["RUN_FAILED"]
    assert "1" not in world.rig.card(CARD_ID)["executions"]
    assert world.job()["state"] == "J5"
    assert world.job()["status"] == "failed"
    assert world.job()["failures"] == ["incomplete_run", "unsupported_file"]
    body = world.rig.world.issue_for("RUN_FAILED").body
    assert "status が failed" in body and "incomplete_run・unsupported_file" in body
    assert "runs/0" not in body and "偽物" not in body  # 場所と説明は書かない


def test_a_done_mark_without_status_is_a_tool_failure(tmp_path: Path) -> None:
    """`status` の無い・知らない値の印は読めない印（ツールの失敗）。その版の失敗にも成功にも
    しない。"""
    world = _aws_world(tmp_path)
    _to_c4(world)
    world.finish(exit_code=0, status=None)
    world.rig.step()  # ツールの失敗の 1 回目は同じ段のまま次の 1 歩でやり直す（D25 §4.6.1）
    assert world.phase() == "C4" and world.reasons() == []
    world.rig.step()
    assert world.reasons() == ["TOOL_FAILURE"]
    assert "1" not in world.rig.card(CARD_ID)["executions"]
    assert world.job()["state"] in {"J1", "J2"}  # 読めない印では仕事の状態を進めない


def test_an_unknown_status_is_a_tool_failure(tmp_path: Path) -> None:
    world = _aws_world(tmp_path)
    _to_c4(world)
    world.finish(exit_code=0, status="partial")
    world.rig.step()
    world.rig.step()
    assert world.reasons() == ["TOOL_FAILURE"]
    assert "1" not in world.rig.card(CARD_ID)["executions"]


def test_a_failed_reproduction_is_a_tool_failure_not_a_mismatch(tmp_path: Path) -> None:
    """計算機の係が失敗として終わった再現は、ツールの失敗（1 回やり直し → 止めて問う）。再現の不一致
    （`REPRO_MISMATCH`）とは分ける（人間の決定 2026-12-07。D37 §5.8.1 の 26）。"""
    world = _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    world.rig.step()
    first = f"{CARD_ID}-reproduce-v1-a1"
    _done(world, first, status="failed", failures=("incomplete_run",))
    world.rig.step()
    card = world.rig.card(CARD_ID)
    assert card["repro"] is None and world.reasons() == []
    second = f"{CARD_ID}-reproduce-v1-a2"
    assert second in _launched_jobs(world)  # 1 回目: 同じ仕事を新しい試みで起こし直した
    _done(world, second, status="failed", failures=("unsupported_file",))
    world.rig.step()
    card = world.rig.card(CARD_ID)
    assert card["repro"] is None and world.reasons() == ["TOOL_FAILURE"]
    assert "REPRO_MISMATCH" not in world.reasons()
    reason = card["reasons"][0]
    assert "status が failed" in reason["detail"] and "unsupported_file" in reason["detail"]
    assert "runs/0" not in reason["detail"] and "偽物" not in reason["detail"]


def test_a_timed_out_reproduction_is_not_a_match(tmp_path: Path) -> None:
    world = _aws_card(tmp_path, "C7", checks={"repro_wanted": True}, repro=None)
    world.rig.step()
    _done(world, f"{CARD_ID}-reproduce-v1-a1", 124, timed_out=True)
    world.rig.step()
    assert world.rig.card(CARD_ID)["repro"] == "MISMATCH"
    assert "REPRO_MISMATCH" in world.reasons()


def test_a_failed_report_job_is_retried_and_a_timed_out_one_fails_item_three(
    tmp_path: Path,
) -> None:
    """関門のレポート: 計算機の係が失敗として終わった仕事はツールの失敗（1 回やり直し。関門の
    不合格にしない）。時間の上限で消えた仕事は項目 3 の終了コード 124（不合格）。"""
    world = _aws_card(tmp_path, "C9")
    world.rig.step()
    _done(world, f"{CARD_ID}-report-v1-a1", status="failed", failures=("unsupported_file",))
    _done(world, f"{CARD_ID}-report-v2-a1", 124, timed_out=True)
    world.rig.step()
    assert world.rig.gate.calls == 0 and world.reasons() == []
    retry = f"{CARD_ID}-report-v1-a2"
    assert retry in _launched_jobs(world)
    _done(world, retry)
    world.rig.step()
    assert world.rig.gate.seen[0].report_codes == {"1": 0, "2": 124}


def test_a_report_job_failing_twice_stops_as_a_tool_failure(tmp_path: Path) -> None:
    world = _aws_card(tmp_path, "C9")
    world.rig.step()
    _done(world, f"{CARD_ID}-report-v2-a1")
    for attempt in (1, 2):
        _done(world, f"{CARD_ID}-report-v1-a{attempt}", status="failed")
        world.rig.step()
    assert world.reasons() == ["TOOL_FAILURE"]
    assert world.rig.gate.calls == 0  # 関門の不合格（棄却）にしない
    assert world.phase() == "C13"


def _review_world(tmp_path: Path) -> tuple[AwsWorld, str]:
    world = _aws_card(tmp_path, "C10", reservations=["review"], checks={"gate_passed": True})
    world.rig.step()
    job = f"{CARD_ID}-review-v2-a1"
    assert _launched_jobs(world) == [job]
    return world, job


def test_an_ancestor_check_failure_before_an_aws_review_stops_only_that_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AWS の審査の起動の前に「祖先か」を見る git が失敗: 本番の起動と同じに 1 回やり直し、2 回目で
    カードを止めて問う（決定 D46-U32）。答えの後は審査を起こす。"""
    world = _aws_card(tmp_path, "C10", reservations=["review"], checks={"gate_passed": True})
    world.rig.world.put_on_main({"docs/artificial.md": b"x"})  # worktree を最新にする検査を通す

    def broken(self: FakeGit, first: str, second: str) -> bool:
        raise ToolFailure("git merge-base が失敗した: 人工の文")

    with monkeypatch.context() as patch:
        patch.setattr(FakeGit, "is_ancestor_checked", broken)
        world.rig.step()
        assert world.phase() == "C10" and world.reasons() == []
        world.rig.step()
        assert world.phase() == "C13" and world.reasons() == ["TOOL_FAILURE"]
        assert world.rig.card(CARD_ID)["return_phase"] == "C10" and _launched_jobs(world) == []
        assert world.rig.state()["waiting_since"] == {} and world.rig.state()["reasons"] == []
    world.rig.world.answer(world.rig.world.issue_for("TOOL_FAILURE").number, "1")
    for _ in range(2):
        world.rig.step()
    assert _launched_jobs(world) == [f"{CARD_ID}-review-v2-a1"]


def test_a_timed_out_review_stops_without_an_automatic_retry(tmp_path: Path) -> None:
    """時間の上限で消えた審査は、結果として読まず、自動でやり直さずに `REVIEW_FAILED` で止めて
    問う（人間の決定 2026-12-07）。"""
    world, job = _review_world(tmp_path)
    _done(world, job, 0, timed_out=True)
    world.rig.step()
    card = world.rig.card(CARD_ID)
    assert card["review"] is None and world.reasons() == ["REVIEW_FAILED"]
    assert "review" not in card["procs"] and _launched_jobs(world) == [job]
    assert world.job(job)["state"] == "J5"


def test_a_review_with_an_unknown_exit_code_stops_without_an_automatic_retry(
    tmp_path: Path,
) -> None:
    world, job = _review_world(tmp_path)
    _done(world, job, 1)
    world.rig.step()
    assert world.reasons() == ["REVIEW_FAILED"] and _launched_jobs(world) == [job]


@pytest.mark.parametrize("copied", [True, False], ids=["with_ledger_copy", "without_it"])
def test_a_fully_reflected_review_needs_the_ledger_copy(tmp_path: Path, copied: bool) -> None:
    """審査台帳の写しは版のディレクトリの反映の後に上がる。写しがあれば結果を採り、無ければ結果を
    決められないので、採らずに止めて問う。"""
    world, job = _review_world(tmp_path)
    if copied:
        world.put(f"jobs/{job}/adoption_reviews.jsonl", review_ledger(1))
    _lose_with_plan(world, job, version_dir=f"runs/experiments/{EXPERIMENT}/v2")
    world.rig.step()
    assert world.job(job)["state"] == "J5" and _launched_jobs(world) == [job]
    local = world.rig.world.exec_dir / REVIEW_LEDGER
    if copied:
        assert world.job(job)["status"] == "ok" and local.read_bytes() == review_ledger(1)
        assert "REVIEW_FAILED" not in world.reasons()
    else:
        assert world.reasons() == ["REVIEW_FAILED"]
        assert "審査台帳の写しが上がっていない" in world.rig.world.issue_for("REVIEW_FAILED").body


def test_a_failed_review_keeps_its_ledger_rows_and_asks(tmp_path: Path) -> None:
    """計算機の係が失敗として終わった審査（終了コード 0 でも）: 書き足された審査台帳の行は手元に
    戻して実行記録の PR でコミットし、自動でやり直さずに止めて問う。答え「審査をやり直す」と PR
    の merge の後に、審査を起こし直す（問いも出さずに止まり続けない）。"""
    world, job = _review_world(tmp_path)
    world.put(f"jobs/{job}/adoption_reviews.jsonl", review_ledger(1))
    _done(world, job, 0, status="failed", failures=("unsupported_file",))
    world.rig.step()
    card = world.rig.card(CARD_ID)
    assert card["review"] is None and world.reasons() == ["REVIEW_FAILED"]
    assert (world.rig.world.exec_dir / REVIEW_LEDGER).read_bytes() == review_ledger(1)
    body = world.rig.world.issue_for("REVIEW_FAILED").body
    assert "status が failed" in body and "1 行は手元に戻し" in body
    state = world.rig.state()
    sent = state["exec_pr"] or state["exec_sending"]
    assert any(item["purpose"] == "ledger" for item in card["exec_requests"]) or sent
    world.rig.world.answer(world.rig.world.issue_for("REVIEW_FAILED").number, "2")
    for _ in range(6):
        for pr in world.rig.world.routine():
            if pr.state.name == "OPEN" and pr.branch == "runner/exec":
                world.rig.world.merge(pr.number)
        world.rig.step()
        if len(_launched_jobs(world)) == 2:
            break
    assert world.rig.world.files(world.rig.world.main)[REVIEW_LEDGER] == review_ledger(1)
    assert _launched_jobs(world) == [job, f"{CARD_ID}-review-v2-a2"]
    assert world.reasons() == []
