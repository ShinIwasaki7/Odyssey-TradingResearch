"""片づけと見張り（D37 の実装 PR 7。D37 §4.3・§5.3.4・§5.6・§7・§12 の順 7、仮置き 28・29・33）の
テスト。AWS を呼ばない（偽物の S3 と偽物の計算機の口。EC2 の要求の形だけ botocore の Stubber）。

- D32 の経路 (1)（候補でない終わりのカードの全版）と経路 (3)（再現の一致の直後の `runs/`）を、
  研究の保存先（S3）に同じ条件・同じ記録・同じ 1 歩の枠で当てる。経路 (2)（下限の手前）は当てない。
- 消すのは `runs/<run_id>/` と `runs/reproductions/<実験>/v<版>/runs/` だけ。版のディレクトリ・
  照合の報告・封印の場所 `sealed/`・`data/`・`jobs/` には触れない。消す順は完成の印から。
- 残す版（ほかの実験・候補のカード）が使う run の詳細は消さない。AWS の計算機が実行されている間は
  run の詳細を消さない。S3 に届かない・読めないときは待つ（手元の片づけは止めない）。
- 取り残しの計算機: 記録にあり終わった仕事の計算機は消す、記録に無い計算機は知らせだけ（1 回）。
- 週の要約の月の費用の 1 行（月の上限の判定と同じ数え）。

成績の数値は扱わない（物の中身は意味の無いバイト列）。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import botocore.session
import pytest
import yaml
from botocore.stub import Stubber

from tests.fixtures.research_runner import START, Rig, make_rig
from tests.fixtures.research_store import BUCKET, MemoryS3, memory_store
from tools.ops.research_runner.cloud import (
    CloudUnavailable,
    Ec2Machines,
    JobRecord,
    JobStore,
    LaunchRequest,
    Machine,
    find_strays,
    month_spend,
    plan_launch,
    window_seconds,
)
from tools.ops.research_runner.cloud_tidy import (
    deletion_order,
    is_trial_units_record,
    repro_runs_prefix,
    run_prefix,
)
from tools.ops.research_runner.compute import (
    COMPUTE_PATH,
    PLACE_AWS,
    PlaceStore,
    parse_compute,
)
from tools.ops.research_runner.ports import RunIdsUnreadable
from tools.ops.research_runner.runner import CloudPorts, _Context
from tools.ops.research_runner.state import CardState, GlobalState, StateStore, format_time
from tools.ops.research_runner.store import LocalStore, ObjectInfo, VersionStores
from tools.ops.research_runner.texts import NOTICE_LABEL, STRAY_TITLE, WeeklyCounts, weekly_body

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

AWS_CARD = "h-20261206-aws-pullback"
MAC_CARD = "h-20261206-mac-breakout"
EXP = "c_h20261206_aws_pullback_usdjpy"
EXP_MAC = "c_h20261206_mac_breakout_eurusd"
OTHER = "c_migrated_old_experiment"
SHIPPED_COMPUTE = Path(__file__).resolve().parents[3].joinpath(COMPUTE_PATH).read_bytes()


@pytest.fixture(autouse=True)
def no_local_aws_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """手元の AWS の設定（`~/.aws/`）を読まない。"""
    for name in ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "absent-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "absent-credentials"))
    yield


def _hex(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()


def _aws_yaml(**changes: object) -> bytes:
    data = yaml.safe_load(SHIPPED_COMPUTE)
    data["place"] = "aws"
    data["aws"]["research_bucket"] = BUCKET
    data["aws"]["workcopy_root"] = "/unused"
    data["aws"].update(changes)
    return yaml.safe_dump(data).encode("utf-8")


@dataclass
class FakeMachines:
    """計算機の口の偽物（目印の計算機の一覧を手で置く）。"""

    machines: list[Machine] = field(default_factory=list)
    terminated: list[str] = field(default_factory=list)
    unreachable: bool = False

    def launch(self, request: LaunchRequest) -> str:  # pragma: no cover - このテストでは起こさない
        raise AssertionError("起こさない")

    def find(self, job_id: str) -> tuple[Machine, ...]:
        if self.unreachable:
            raise CloudUnavailable("偽物: 届かない")
        return tuple(m for m in self.machines if m.job_id == job_id)

    def terminate(self, instance_ids: Iterable[str]) -> None:
        if self.unreachable:
            raise CloudUnavailable("偽物: 届かない")
        for instance in instance_ids:
            self.terminated.append(instance)
            self.machines = [
                replace(m, state="terminated") if m.instance_id == instance else m
                for m in self.machines
            ]

    def tagged(self) -> tuple[Machine, ...]:
        if self.unreachable:
            raise CloudUnavailable("偽物: 届かない")
        return tuple(m for m in self.machines if m.live)


@dataclass
class World:
    rig: Rig
    client: MemoryS3
    machines: FakeMachines
    #: 版のディレクトリのパス（作業用の写し・手元）→ run の識別子（探索の記録の代わり）。
    runs_by_dir: dict[str, tuple[str, ...]] = field(default_factory=dict)
    unreadable: set[str] = field(default_factory=set)

    @property
    def cache(self) -> Path:
        return self.rig.world.repo.parent / "workcopy" / "tidy-index"

    def checks(self, card_id: str = AWS_CARD) -> dict[str, Any]:
        return dict(StateStore(self.rig.paths.state_dir).load_card(card_id).checks)

    def keys(self, prefix: str = "") -> set[str]:
        return {key for key in self.client.objects if key.startswith(prefix)}

    def put(self, key: str, data: bytes = b"x") -> None:
        memory_store(self.client).write(key, data)

    def version(self, experiment: str, version: int, ids: tuple[str, ...]) -> None:
        """研究の保存先の版のディレクトリ（探索の記録の表と記録票）と、その run の詳細。"""
        base = f"runs/experiments/{experiment}/v{version}"
        self.put(f"{base}/search/trial_units.parquet", f"{experiment}{version}".encode())
        self.put(f"{base}/record.json", b"{}")
        self.runs_by_dir[str(self.cache / base)] = ids
        for run_id in ids:
            self.run(run_id)

    def run(self, run_id: str) -> None:
        for name in (
            "manifest.json",
            "result.json",
            "trades.parquet",
            "eval/e1/evaluation.json",
            "eval/e1/metrics.parquet",
        ):
            self.put(f"runs/{run_id}/{name}")

    def deletes(self) -> list[str]:
        return [str(kwargs["Key"]) for name, kwargs in self.client.calls if name == "delete_object"]

    def listed(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for listing in sorted(self.rig.paths.deleted_dir.glob("*.jsonl")):
            rows += [json.loads(line) for line in listing.read_text().splitlines()]
        return rows


def _card(
    card_id: str,
    experiment: str,
    version: int,
    *,
    phase: str = "C14",
    review: str | None = "NOT_ADVANCE",
    repro: str | None = "MATCH",
) -> CardState:
    return CardState(
        card_id=card_id,
        mouth="human",
        phase=phase,
        taken_at=format_time(START),
        symbol="USDJPY",
        experiment=experiment,
        version=version,
        repro=repro,
        review=review,
        checks={"gate_passed": True},
        trial_counts={str(number): 1 for number in range(1, version + 1)},
    )


def _world(
    tmp_path: Path,
    *cards: CardState,
    aws: Iterable[str] = (AWS_CARD,),
    recorded: bool = True,
) -> World:
    rig = make_rig(tmp_path)
    if recorded:  # 終わったカードの一巡の記録が main に入った形
        rig.world.record_finished(*(card.card_id for card in cards if card.phase == "C14"))
    compute = _aws_yaml()
    rig.world.put_on_main({COMPUTE_PATH: compute})
    client = MemoryS3(page_size=7)
    places = PlaceStore(rig.paths.cloud_dir)
    for card_id in aws:
        places.fix(card_id, PLACE_AWS, "2026-11-20T00:00:00Z")
    settings = parse_compute(yaml.safe_load(compute))
    assert settings.aws is not None
    rig.stores = VersionStores(
        local=LocalStore(rig.world.repo),
        remote=memory_store(client),
        is_remote=lambda card_id: places.place_of(card_id) == PLACE_AWS,
        workcopy_root=rig.world.repo.parent / "workcopy",
    )
    machines = FakeMachines()
    rig.cloud = CloudPorts(settings=settings.aws, machines=machines)
    store = StateStore(rig.paths.state_dir)
    for card in cards:
        store.save_card(card)
    store.save_global(
        GlobalState(
            boot_id="boot-1",
            cards=[card.card_id for card in cards],
            weekly_last_week="2026-11-17",
        )
    )
    world = World(rig, client, machines)

    def run_ids(version_dir: Path) -> tuple[str, ...]:
        if str(version_dir) in world.unreadable:
            raise RunIdsUnreadable("試験: 読めない")
        return world.runs_by_dir.get(str(version_dir), ())

    rig.evaluation.run_ids = run_ids  # type: ignore[method-assign]
    return world


def _fenced(world: World) -> set[str]:
    """消してはいけない物（版のディレクトリ・照合の報告・封印・data・jobs）を置き、名前を返す。"""
    keys = [
        f"runs/reproductions/{EXP}/v1/reproduction.json",
        f"runs/reproductions/{EXP}/v1/notes.txt",
        "sealed/data/snapshots/s1/LEGACY_HOLDOUT/part.bin",
        "sealed/data/raw/oanda_mt5_sealed/a.csv",
        "data/snapshots/s1/manifest.json",
        "jobs/j-1/job.json",
        "migration/20261206T000000Z/list.json",
    ]
    for key in keys:
        world.put(key)
    return set(keys) | world.keys("runs/experiments/")


def _repro(world: World, experiment: str = EXP, version: int = 1) -> set[str]:
    base = f"runs/reproductions/{experiment}/v{version}/runs/{_hex('copy')}"
    for name in ("manifest.json", "trades.parquet"):
        world.put(f"{base}/{name}")
    return world.keys(f"runs/reproductions/{experiment}/v{version}/runs/")


# --- 経路 (1): 候補でない終わりの AWS のカードの全版を S3 から消す --------------------------------


def test_a_finished_aws_card_is_cleared_from_s3_one_place_per_step(tmp_path: Path) -> None:
    world = _world(tmp_path, _card(AWS_CARD, EXP, 2))
    v1 = (_hex("v1a"), _hex("v1b"))
    v2 = (_hex("v2a"),)
    world.version(EXP, 1, v1)
    world.version(EXP, 2, v2)
    repro = _repro(world)
    keep = _fenced(world)
    world.rig.step()
    # 1 歩目: run:v1 を消す（枠を使う）。再現の出力は枠が尽きたので次の歩。存在しない repro:v2 は
    # 枠を使わずに済みにする。
    assert world.checks()["deleted_places"] == ["run:v1", "repro:v2"]
    assert not world.keys(f"runs/{v1[0]}/") and not world.keys(f"runs/{v1[1]}/")
    assert repro <= world.keys()
    world.rig.step()
    assert world.checks()["deleted_places"] == ["run:v1", "repro:v2", "repro:v1"]
    world.rig.step()
    checks = world.checks()
    assert set(checks["deleted_places"]) == {"run:v1", "repro:v1", "run:v2", "repro:v2"}
    assert checks["deleted_versions"] == [1, 2]
    # 消えたのは run の詳細と再現の出力の runs/ だけ。
    assert world.keys() == keep
    # 一覧は S3 の物の名前・大きさ・ETag（同じ物を 2 回書かない）。
    rows = world.listed()
    assert {row["store"] for row in rows} == {"s3"}
    assert {row["path"] for row in rows} == {
        *(f"runs/{run_id}/{name}" for run_id in (*v1, *v2) for name in _RUN_FILES),
        *repro,
    }
    assert all(set(row) == {"store", "path", "size", "etag"} for row in rows)
    events = _events(world, "s3_deleted")
    assert [event["place"] for event in events] == ["run:v1", "repro:v1", "run:v2"]
    # もう消すものが無い: 何も呼ばない。
    calls = len(world.deletes())
    world.rig.step()
    assert len(world.deletes()) == calls


_RUN_FILES = (
    "manifest.json",
    "result.json",
    "trades.parquet",
    "eval/e1/evaluation.json",
    "eval/e1/metrics.parquet",
)


def _events(world: World, kind: str) -> list[dict[str, Any]]:
    path = world.rig.paths.events_path
    if not path.is_file():
        return []
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    return [row for row in rows if row["kind"] == kind]


def test_completion_marks_are_deleted_first(tmp_path: Path) -> None:
    world = _world(tmp_path, _card(AWS_CARD, EXP, 1, repro=None))
    ids = (_hex("a"), _hex("b"))
    world.version(EXP, 1, ids)
    world.rig.step()
    names = [key.rsplit("/", 1)[-1] for key in world.deletes()]
    assert names[:2] == ["manifest.json", "manifest.json"]
    assert names[2:4] == ["evaluation.json", "evaluation.json"]
    assert set(names[4:]) == {"result.json", "trades.parquet", "metrics.parquet"}


def test_deletion_order_and_prefixes() -> None:
    items = [
        ObjectInfo(key, 1, "e")
        for key in ("r/z.parquet", "r/eval/1/evaluation.json", "r/manifest.json")
    ]
    assert [item.key for item in deletion_order(items)] == [
        "r/manifest.json",
        "r/eval/1/evaluation.json",
        "r/z.parquet",
    ]
    assert run_prefix("a" * 64) == f"runs/{'a' * 64}"
    with pytest.raises(ValueError):
        run_prefix("not-a-run")
    assert repro_runs_prefix(EXP, 1) == f"runs/reproductions/{EXP}/v1/runs"
    assert is_trial_units_record(f"runs/experiments/{EXP}/v1/search/trial_units.parquet")
    assert is_trial_units_record(f"runs/experiments/{EXP}/v1/search/g/trial_units.parquet")
    assert not is_trial_units_record(f"runs/experiments/{EXP}/v1/search.1/trial_units.parquet")
    assert not is_trial_units_record("sealed/runs/experiments/x/v1/search/trial_units.parquet")


@pytest.mark.parametrize(
    ("review", "phase"),
    [("ADVANCE", "C14"), ("unrecorded", "C14"), ("NOT_ADVANCE", "C10")],
)
def test_cards_that_are_not_finished_non_candidates_keep_their_s3_runs(
    tmp_path: Path, review: str, phase: str
) -> None:
    """候補のカード・一巡の記録が main に無いカード・進行中のカードの S3 の上の出力は消えない。"""
    recorded = review != "unrecorded"
    card = _card(AWS_CARD, EXP, 1, review=review if recorded else None, phase=phase, repro=None)
    world = _world(tmp_path, card, recorded=recorded)
    world.version(EXP, 1, (_hex("a"),))
    before = world.keys()
    for _ in range(3):
        world.rig.step()
    assert world.keys() == before
    assert "deleted_places" not in world.checks()


@pytest.mark.parametrize(("gate", "review"), [(False, None), (True, "DEFERRED"), (True, None)])
def test_every_ending_that_is_not_a_candidate_is_cleared_from_s3(
    tmp_path: Path, gate: bool, review: str | None
) -> None:
    """D70-1 = A の広げた範囲は、AWS のカードの S3 の上の出力にも同じ条件で当たる。不一致の再現の
    出力・探索の記録が無い版は残し、残した理由を記録する（D70 §3.1、D37 の仮置き 33）。"""
    card = _card(AWS_CARD, EXP, 2, review=review, repro="MISMATCH")
    card.checks = {"gate_passed": True} if gate else {}
    world = _world(tmp_path, card)
    done = _hex("v1")
    world.version(EXP, 1, (done,))
    world.put(f"runs/experiments/{EXP}/v2/record.json", b"{}")
    failed = _hex("failed")
    world.run(failed)
    repro = _repro(world)
    keep = _fenced(world) | repro | world.keys(f"runs/{failed}/")
    for _ in range(3):
        world.rig.step()
    assert world.keys() == keep
    checks = world.checks()
    assert set(checks["deleted_places"]) == {"run:v1", "repro:v2"}
    assert {item["place"]: item["reason"] for item in checks["kept_places"]} == {
        "repro:v1": "REPRO_NOT_MATCHED",
        "run:v2": "NO_SEARCH_RECORD",
    }


def test_the_floor_deletion_never_touches_an_aws_card(tmp_path: Path) -> None:
    """経路 (2)（Mac の空きの下限の手前の削除）は AWS のカードに当てない（S3 を消しても Mac の空きは
    増えない）。経路 (1) の対象は全版。"""
    world = _world(tmp_path, _card(AWS_CARD, EXP, 2))
    runner = world.rig.runner()
    store = StateStore(world.rig.paths.state_dir)
    card, state = store.load_card(AWS_CARD), store.load_global()
    assert state is not None
    rig = world.rig
    ctx = _Context(state, {AWS_CARD: card}, rig.clock.now(), rig.world.main)
    assert runner._cleanable(ctx, card, low_disk=True) == []
    assert runner._cleanable(ctx, card, low_disk=False) == [1, 2]
    ongoing = replace(card, phase="C13", review="NOT_ADVANCE")
    assert runner._cleanable(ctx, ongoing, low_disk=True) == []


# --- 共有・待ち・読めない・届かない -------------------------------------------------------------


def test_runs_shared_with_a_kept_version_stay_in_s3(tmp_path: Path) -> None:
    """ほかの実験（移した古い実験・候補のカード）の版が使う run の詳細は消さない（D32 の
    仮置き 21）。使う版がすべて片づけの対象になれば、最後のカードで消える（D32 §3.14 の 1）。"""
    shared = _hex("shared")
    world = _world(
        tmp_path,
        _card(AWS_CARD, EXP, 1, repro=None),
        _card("h-20261206-aws-two", "c_h20261206_aws_two_gbpusd", 1, review="ADVANCE", repro=None),
        aws=(AWS_CARD, "h-20261206-aws-two"),
    )
    own = _hex("own")
    world.version(EXP, 1, (own, shared))
    world.version("c_h20261206_aws_two_gbpusd", 1, (shared,))
    world.version(OTHER, 1, ())
    world.rig.step()
    assert world.checks()["deleted_places"] == ["run:v1", "repro:v1"]
    assert not world.keys(f"runs/{own}/")
    assert world.keys(f"runs/{shared}/")  # 候補のカードが使う
    # 候補だったカードが後で候補でない終わりになれば（人工の書き換え）、そのカードの片づけで消える。
    store = StateStore(world.rig.paths.state_dir)
    other = store.load_card("h-20261206-aws-two")
    store.save_card(replace(other, review="NOT_ADVANCE"))
    world.rig.step()
    assert not world.keys(f"runs/{shared}/")


def test_a_version_dir_outside_the_cards_protects_its_runs(tmp_path: Path) -> None:
    """Voyager Research Engine のカードでない研究の保存先の版のディレクトリ（移した古い実験）
    の run の詳細は守る。"""
    shared = _hex("migrated")
    world = _world(tmp_path, _card(AWS_CARD, EXP, 1, repro=None))
    world.version(EXP, 1, (shared,))
    world.version(OTHER, 1, (shared,))
    for _ in range(2):
        world.rig.step()
    assert world.checks()["deleted_places"] == ["run:v1", "repro:v1"]
    assert world.keys(f"runs/{shared}/")


def test_run_details_wait_while_an_aws_machine_runs_but_the_reproduction_does_not(
    tmp_path: Path,
) -> None:
    world = _world(tmp_path, _card(AWS_CARD, EXP, 1))
    ids = (_hex("a"),)
    world.version(EXP, 1, ids)
    repro = _repro(world)
    jobs = JobStore(world.rig.paths.cloud_dir)
    running = JobRecord(
        job_id="h-20261206-other-run-v1-a1",
        card_id="h-20261206-other",
        kind="run",
        version=1,
        attempt=1,
        state="J2",
        launched_at=format_time(START),
        disk_gib=30,
    )
    jobs.save(running)
    world.machines.machines = [Machine("i-run", "running", running.job_id)]
    notes = world.rig.step()
    assert any("AWS の計算機が実行中の間" in note for note in notes)
    assert world.keys(f"runs/{ids[0]}/")
    assert not (repro & world.keys())  # 再現の出力は待たない（D32 の決定 20）
    assert world.checks()["deleted_places"] == ["repro:v1"]
    jobs.save(replace(running, state="J5"))
    world.machines.machines = []
    world.rig.step()
    assert not world.keys(f"runs/{ids[0]}/")
    assert world.checks()["deleted_places"] == ["repro:v1", "run:v1"]


def test_an_unreadable_search_record_keeps_the_place_with_its_reason(tmp_path: Path) -> None:
    world = _world(tmp_path, _card(AWS_CARD, EXP, 1, repro=None))
    ids = (_hex("a"),)
    world.version(EXP, 1, ids)
    world.unreadable.add(str(world.cache / f"runs/experiments/{EXP}/v1"))
    world.rig.step()
    checks = world.checks()
    assert checks["kept_places"] == [
        {
            "place": "run:v1",
            "reason": "RUN_IDS_UNREADABLE",
            "paths": [f"s3:runs/experiments/{EXP}/v1"],
        }
    ]
    assert world.keys(f"runs/{ids[0]}/")


def test_an_unreadable_kept_version_makes_the_run_details_wait(tmp_path: Path) -> None:
    world = _world(tmp_path, _card(AWS_CARD, EXP, 1, repro=None))
    ids = (_hex("a"),)
    world.version(EXP, 1, ids)
    world.version(OTHER, 1, ())
    world.unreadable.add(str(world.cache / f"runs/experiments/{OTHER}/v1"))
    notes = world.rig.step()
    assert any("共有を確かめられない" in note for note in notes)
    assert world.keys(f"runs/{ids[0]}/")
    assert (
        "deleted_places" not in world.checks() or "run:v1" not in world.checks()["deleted_places"]
    )


def test_an_unreachable_store_waits_and_the_mac_card_is_still_cleared(tmp_path: Path) -> None:
    mac = _card(MAC_CARD, EXP_MAC, 1, repro=None)
    world = _world(tmp_path, _card(AWS_CARD, EXP, 1, repro=None), mac)
    ids = (_hex("a"),)
    world.version(EXP, 1, ids)
    local_id = _hex("mac")
    local_run = world.rig.world.repo / "runs" / local_id / "trades.parquet"
    local_run.parent.mkdir(parents=True)
    local_run.write_text("tt")
    version_dir = world.rig.paths.version_dir(EXP_MAC, 1)
    (version_dir / "record.json").parent.mkdir(parents=True)
    (version_dir / "record.json").write_text("{}")
    world.runs_by_dir[str(version_dir)] = (local_id,)
    world.client.fail("list_objects_v2", times=100)
    notes = world.rig.step()
    assert any("研究の保存先" in note for note in notes)
    assert world.keys(f"runs/{ids[0]}/")
    assert "deleted_places" not in world.checks()
    assert not local_run.exists()  # 手元のカードの片づけは止まらない
    assert world.checks(MAC_CARD)["deleted_places"] == ["run:v1", "repro:v1"]
    world.client.faults.clear()
    world.rig.step()
    assert not world.keys(f"runs/{ids[0]}/")


class _FlakyS3(MemoryS3):
    """`fail_after` 回目の消す呼び出しから届かなくなる偽物（途中で止まった 1 歩を真似る）。"""

    def __init__(self, fail_after: int) -> None:
        super().__init__(page_size=7)
        self.fail_after = fail_after
        self.deleted = 0

    def delete_object(self, **kwargs: Any) -> Mapping[str, Any]:
        if self.fail_after >= 0 and self.deleted >= self.fail_after:
            self.fail_after = -1
            from tests.fixtures.research_store import unreachable

            raise unreachable()
        self.deleted += 1
        return super().delete_object(**kwargs)


def test_an_interrupted_place_resumes_without_reading_half_a_run(tmp_path: Path) -> None:
    world = _world(tmp_path, _card(AWS_CARD, EXP, 1, repro=None))
    flaky = _FlakyS3(fail_after=2)
    world.client = flaky
    assert world.rig.stores is not None
    world.rig.stores = replace(world.rig.stores, remote=memory_store(flaky))
    ids = (_hex("a"), _hex("b"))
    world.version(EXP, 1, ids)
    notes = world.rig.step()
    assert any("片づけられない" in note for note in notes)
    # 完成の印が先に消えたので、残った物は「無い」run と読まれる（manifest.json が無い）。
    assert not any(key.endswith("/manifest.json") for key in world.keys("runs/" + ids[0][:2]))
    assert world.keys(f"runs/{ids[0]}/") and "deleted_places" not in world.checks()
    world.rig.step()
    assert not world.keys(f"runs/{ids[0]}/") and not world.keys(f"runs/{ids[1]}/")
    assert world.checks()["deleted_places"] == ["run:v1", "repro:v1"]
    paths = [row["path"] for row in world.listed()]
    assert len(paths) > len(set(paths))  # やり直しで同じ物が 2 回載る（読む側は名前で重ねを除く）
    # 途中で届かなくなった歩で消せた物も出来事に残り、合計は消した物の数と大きさに合う
    # （Codex 1 巡目の指摘）。
    events = _events(world, "s3_deleted")
    assert [event["complete"] for event in events] == [False, True]
    assert sum(event["files"] for event in events) == len(set(paths)) == 10
    sizes = {row["path"]: row["size"] for row in world.listed()}
    assert sum(event["bytes"] for event in events) == sum(sizes.values())


# --- 経路 (3): 再現の一致の直後 -----------------------------------------------------------------


def test_a_matching_aws_reproduction_loses_only_its_runs_folder(tmp_path: Path) -> None:
    world = _world(tmp_path, _card(AWS_CARD, EXP, 1, phase="C10", review=None))
    ids = (_hex("a"),)
    world.version(EXP, 1, ids)
    repro = _repro(world)
    keep = _fenced(world)
    world.rig.step()
    assert not (repro & world.keys())
    assert f"runs/reproductions/{EXP}/v1/reproduction.json" in world.keys()
    assert keep <= world.keys()
    assert world.keys(f"runs/{ids[0]}/")  # run の詳細は残る（関門の後・審査の前）
    assert world.checks()["deleted_places"] == ["repro:v1"]


# --- 取り残しの計算機（D37 §5.6・§7、仮置き 28） ------------------------------------------------


def _job(job_id: str, state: str) -> JobRecord:
    return JobRecord(job_id=job_id, card_id="h-x", kind="run", version=1, attempt=1, state=state)


def test_find_strays_classifies_by_the_job_records() -> None:
    records = [_job("j-run", "J2"), _job("j-new", "J0"), _job("j-done", "J5"), _job("j-lost", "J4")]
    machines = [
        Machine("i-1", "running", "j-run"),
        Machine("i-2", "running", "j-new"),
        Machine("i-3", "running", "j-done"),
        Machine("i-4", "stopped", "j-lost"),
        Machine("i-5", "running", "j-unknown"),
        Machine("i-6", "pending", None),
        Machine("i-7", "terminated", "j-unknown"),
        Machine("i-8", "shutting-down", "j-done"),
    ]
    strays = find_strays(machines, records)
    assert [m.instance_id for m in strays.finished] == ["i-3", "i-4"]
    assert [m.instance_id for m in strays.unknown] == ["i-5", "i-6"]


def test_strays_are_terminated_or_noticed_once(tmp_path: Path) -> None:
    world = _world(tmp_path, _card(AWS_CARD, EXP, 1, review="ADVANCE", repro=None))
    jobs = JobStore(world.rig.paths.cloud_dir)
    jobs.save(_job("j-done", "J5"))
    jobs.save(_job("j-run", "J2"))
    world.machines.machines = [
        Machine("i-done", "running", "j-done"),
        Machine("i-run", "running", "j-run"),
        Machine("i-who", "running", "j-unknown"),
    ]
    world.rig.step()
    assert world.machines.terminated == ["i-done"]
    issues = [issue for issue in world.rig.world.issues.values() if issue.title == STRAY_TITLE]
    assert len(issues) == 1 and issues[0].label == NOTICE_LABEL
    assert "i-who" in issues[0].body and "i-run" not in issues[0].body
    assert not world.rig.state()["reasons"]  # 止まらない
    world.rig.step()
    assert not issues[0].comments  # 同じ計算機は 1 回だけ知らせる
    world.machines.machines.append(Machine("i-new", "pending", None))
    world.rig.step()
    assert len(issues[0].comments) == 1 and "i-new" in issues[0].comments[0].body
    assert "i-who" not in issues[0].comments[0].body
    assert world.machines.terminated == ["i-done"]  # 記録に無い計算機は消さない
    # 人間が閉じた後に新しく見つけたら新しい issue。
    issues[0].closed = True
    world.machines.machines.append(Machine("i-later", "running", "j-other"))
    world.rig.step()
    opened = [
        issue
        for issue in world.rig.world.issues.values()
        if issue.title == STRAY_TITLE and not issue.closed
    ]
    assert len(opened) == 1 and "i-later" in opened[0].body
    assert len(_events(world, "cloud_stray_noticed")) == 3
    assert len(_events(world, "cloud_stray_terminated")) == 1


def test_an_unreachable_ec2_only_leaves_a_note(tmp_path: Path) -> None:
    world = _world(tmp_path, _card(AWS_CARD, EXP, 1, review="ADVANCE", repro=None))
    world.machines.unreachable = True
    notes = world.rig.step()
    assert any("取り残しの計算機を確かめられない" in note for note in notes)
    assert not world.rig.state()["reasons"]
    assert not [i for i in world.rig.world.issues.values() if i.title == STRAY_TITLE]


def test_without_aws_ports_the_strays_are_not_checked(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    StateStore(rig.paths.state_dir).save_global(
        GlobalState(boot_id="boot-1", cards=[], weekly_last_week="2026-11-17")
    )
    rig.step()
    assert not (rig.paths.cloud_dir / "strays.json").exists()


def _ec2() -> tuple[Ec2Machines, Stubber]:
    client = botocore.session.get_session().create_client(
        "ec2",
        region_name="ap-northeast-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )
    return Ec2Machines(client_factory=lambda: client), Stubber(client)


def test_tagged_reads_every_live_project_machine_with_its_job_tag() -> None:
    machines, stub = _ec2()
    filters = [
        {"Name": "tag:Project", "Values": ["odyssey-compute"]},
        {"Name": "instance-state-name", "Values": ["pending", "running", "stopped", "stopping"]},
    ]
    first = {
        "Instances": [
            {
                "InstanceId": "i-2",
                "State": {"Name": "running"},
                "Tags": [{"Key": "OdysseyJobId", "Value": "job-2"}],
            }
        ]
    }
    stub.add_response(
        "describe_instances", {"Reservations": [first], "NextToken": "t"}, {"Filters": filters}
    )
    last = {"Instances": [{"InstanceId": "i-1", "State": {"Name": "pending"}}]}
    stub.add_response(
        "describe_instances",
        {"Reservations": [last]},
        {"Filters": filters, "NextToken": "t"},
    )
    with stub:
        found = machines.tagged()
    stub.assert_no_pending_responses()
    assert found == (Machine("i-1", "pending", None), Machine("i-2", "running", "job-2"))


# --- 週の要約の月の費用の 1 行（D37 §12 の順 7、仮置き 29） -------------------------------------


def test_the_weekly_line_is_absent_without_aws_and_present_with_it() -> None:
    quiet = weekly_body(start="a", end="b", counts=WeeklyCounts())
    assert "AWS" not in quiet
    loud = weekly_body(
        start="a",
        end="b",
        counts=WeeklyCounts(
            cloud_month="2026-12",
            cloud_used_usd=10.0,
            cloud_reserved_usd=1.25,
            cloud_storage_usd=5.0,
            cloud_budget_usd=50.0,
            s3_deleted_files=12,
            s3_deleted_gb=3.45,
        ),
    )
    assert (
        "AWS: 月の費用の数え（2026-12。UTC。Voyager Research Engine の数え）16.25 ドル／"
        "上限 50 ドル（使った分 10.00・実行中の仕事の残りの予約 1.25・保存先の見込み 5.00）、"
        "S3 で自動で消した 12・3.5 GB"
    ) in loud


def test_the_month_spend_is_the_budget_check_without_the_new_job() -> None:
    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    record = JobRecord(
        job_id="j",
        card_id="h",
        kind="run",
        version=1,
        attempt=1,
        state="J2",
        launched_at=format_time(now - timedelta(hours=2)),
        deadline_at=format_time(now + timedelta(hours=8)),
        disk_gib=30,
    )
    settings = parse_compute(yaml.safe_load(_aws_yaml())).aws
    assert settings is not None
    spend = month_spend([record], month="2026-12", now=now, prices=settings.prices)
    plan = plan_launch(
        [record], kind="run", disk_gib=30, time_limit_seconds=3600, now=now, settings=settings
    )
    hourly = (
        settings.prices.instance_hour
        + settings.prices.public_ip_hour
        + 30 * settings.prices.disk_gb_month / 730
    )
    assert spend.used == pytest.approx(2 * hourly)
    assert spend.reserved == pytest.approx(8 * hourly)
    assert spend.storage == settings.prices.storage_month
    assert plan.month_total == pytest.approx(spend.total + window_seconds(3600) / 3600 * hourly)
    assert month_spend([record], month="2026-11", now=now, prices=settings.prices).used == 0


def test_the_weekly_comment_has_the_month_of_the_week(tmp_path: Path) -> None:
    world = _world(tmp_path, _card(AWS_CARD, EXP, 1, review="ADVANCE", repro=None))
    jobs = JobStore(world.rig.paths.cloud_dir)
    launched = datetime(2026, 11, 20, 0, 0, tzinfo=UTC)
    jobs.save(
        JobRecord(
            job_id="j-week",
            card_id=AWS_CARD,
            kind="run",
            version=1,
            attempt=1,
            state="J5",
            launched_at=format_time(launched),
            ended_at=format_time(launched + timedelta(hours=4)),
            deadline_at=format_time(launched + timedelta(hours=10)),
            disk_gib=30,
        )
    )
    world.rig.world.issues.clear()
    store = StateStore(world.rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    store.save_global(replace(state, weekly_last_week="2026-11-10"))
    world.rig.step()
    weekly = [
        issue for issue in world.rig.world.issues.values() if issue.title == "[runner] 週の要約"
    ]
    assert len(weekly) == 1
    body = weekly[0].comments[-1].body
    line = next(line for line in body.splitlines() if line.startswith("AWS:"))
    assert line.startswith("AWS: 月の費用の数え（2026-11。UTC。Voyager Research Engine の数え）")
    assert "上限 50 ドル" in line
