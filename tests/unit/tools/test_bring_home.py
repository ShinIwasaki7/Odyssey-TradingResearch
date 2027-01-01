"""研究の保存先（S3）から持ち帰るツール（`tools.ops.bring_home`。D71 §3.3）のテスト。

AWS を呼ばない。偽物の S3（`tests.fixtures.research_store`）の中身を、人間が下ろした退避の写しの形で
手元に書いて使う。物の中身は意味の無いバイト列で、成績・価格は扱わない。

- 照合が合わなければ置かない（名前・大きさ・SHA-256・封印の区分）。上書きしない。やり直せる。
- 戻す物の選び方（D70-1 で残すと決まった種類と、見分けられない物）。
- 場所の記録に持ち帰ったことを書き、実行した場所は変えない。入力データが足りなければ書かない。
- 持ち帰っていないカードが残っていれば、計算の場所の PR の前の検査に落ちる。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import polars as pl
import pytest
import yaml

from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.domain.access import AccessClass
from tests.fixtures.research_store import BUCKET, MemoryS3, memory_store
from tests.fixtures.spread_table import write_spread_version
from tests.fixtures.synthetic import snapshots
from tools.cloud.migration.inventory import Entry, Inventory
from tools.ops.bring_home import cli, place
from tools.ops.bring_home.stash import BUCKET_DIR, LISTING_FILE, Record, newest
from tools.ops.research_runner.baseline_state import BaselinePhase, BaselineRecord, BaselineStore
from tools.ops.research_runner.cli import EXEC_WORKTREE
from tools.ops.research_runner.cloud import JobRecord, JobState, JobStore
from tools.ops.research_runner.compute import PlaceStore
from tools.ops.research_runner.state import CardState, GlobalState, OpenReason, StateStore
from tools.ops.research_runner.store import LocalStore, sha256_hex
from tools.ops.research_runner.workcopy import binding_tree, local_binding_keys

AWS = "h-20270101-aws-done"
CANDIDATE = "h-20270101-aws-candidate"
SWITCHED = "h-20270101-mac-switched"
MAC = "h-20270101-mac-plain"
BASELINE = "baseline_breakout_both_h1_gbpjpy_p6_d1_00000000"
EXP = {
    AWS: "c_aws_done",
    CANDIDATE: "c_aws_candidate",
    SWITCHED: "c_mac_switched",
    MAC: "c_mac_plain",
    BASELINE: BASELINE,
}
TAKEN = "2026-12-20T00:00:00Z"
SWAP = "5" * 64
#: 一覧を保存した時刻（記録の時刻より後）。
LISTED = 1_798_800_000


def run_id(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()


@dataclass
class World:
    """ふだんのフォルダ・偽物の S3・リポジトリの外の場所の組。"""

    repo: Path
    stash: Path
    migration: Path
    client: MemoryS3 = field(default_factory=MemoryS3)
    free: int = 10**15

    @property
    def places(self) -> PlaceStore:
        return PlaceStore(self.repo / "runs" / "runner" / "state" / "cloud")

    @property
    def states(self) -> StateStore:
        return StateStore(self.repo / "runs" / "runner" / "state")

    def put(self, key: str, data: bytes = b"x") -> None:
        memory_store(self.client).write(key, data)

    def version(self, experiment: str, version: int, *runs: str) -> None:
        base = f"runs/experiments/{experiment}/v{version}"
        buffer = io.BytesIO()
        pl.DataFrame({"run_id": list(runs)}, schema={"run_id": pl.String}).write_parquet(buffer)
        self.put(f"{base}/search/standard/trial_units.parquet", buffer.getvalue())
        self.put(f"{base}/search/ledger_execution.json", f"{experiment} {version}".encode())
        self.put(f"{base}/manifest.json", b"{}")

    def run(self, name: str) -> None:
        for file in ("manifest.json", "result.json", "eval/e1/evaluation.json"):
            self.put(f"runs/{name}/{file}", f"{name} {file}".encode())

    def download(self) -> None:
        """人間が一覧を保存し、`sealed/` のほかを下ろした形にする。"""
        shutil.rmtree(self.stash, ignore_errors=True)
        (self.stash / BUCKET_DIR).mkdir(parents=True)
        rows = [{"Key": key, "Size": len(data)} for key, (data, _) in self.client.objects.items()]
        (self.stash / LISTING_FILE).write_text(json.dumps(rows), encoding="utf-8")
        os.utime(self.stash / LISTING_FILE, (LISTED, LISTED))
        for key, (data, _) in self.client.objects.items():
            if not key.startswith("sealed/"):
                path = self.stash / BUCKET_DIR / key
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)

    def call(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        where = cli.Surroundings(self.stash, self.migration, lambda path: self.free)
        code = cli.main([args[0], "--repo", str(self.repo), *args[1:]], where=where, out=out)
        return code, out.getvalue()

    def restore(self) -> tuple[int, str]:
        return self.call("restore", "--go", "--no-aws-machines")

    def tree(self) -> dict[str, bytes]:
        """`data/` と `runs/` の全部のファイル（Voyager Research Engine の状態を含む）。"""
        return {
            path.relative_to(self.repo).as_posix(): path.read_bytes()
            for top in ("data", "runs")
            for path in (self.repo / top).rglob("*")
            if path.is_file()
        }

    def has(self, key: str) -> bool:
        return (self.repo / key).is_file()


def _git(repo: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "-C", str(repo), *identity, *args], check=True, capture_output=True)


def _card(card_id: str, version: int, **changes: Any) -> CardState:
    values: dict[str, Any] = {
        "phase": "C14",
        "review": "NOT_ADVANCE",
        "repro": "MATCH",
        "experiment": EXP[card_id],
        **changes,
    }
    return CardState(card_id=card_id, mouth="human", taken_at=TAKEN, version=version, **values)


@pytest.fixture
def world(tmp_path: Path) -> World:
    repo = tmp_path / "repo"
    made = World(repo, tmp_path / "return", tmp_path / "migration")
    _inputs(made)
    _engine(made)
    _bucket(made)
    made.download()
    return made


def _ledger(*versions: tuple[str, int]) -> bytes:
    """人工の試行台帳の行（実験の名前・版・出来事だけ）。"""
    rows = (
        {"entry": {"event": "STARTED", "experiment_name": name, "experiment_version": version}}
        for name, version in versions
    )
    return "".join(f"{json.dumps(row)}\n" for row in rows).encode()


def _exec_ledger(world: World, data: bytes) -> None:
    """実行用の worktree の試行台帳（main に入る前の行を持ちうる）。"""
    path = world.repo / EXEC_WORKTREE / "research" / "trial_ledger.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _inputs(world: World) -> None:
    """設定・入力データ・一巡の記録（git で管理する物は目録と設定と `done/` だけ）。"""
    repo = world.repo
    (repo / "configs" / "experiments").mkdir(parents=True)
    (repo / "configs" / "policies" / "research").mkdir(parents=True)
    (repo / "configs" / "runner").mkdir(parents=True)
    settings = {
        "schema_version": 1,
        "place": "mac",
        "aws": {
            "research_bucket": BUCKET,
            "profile": "test",
            "launch_template": "test-template",
            "max_machines": 1,
            "max_reviews": 1,
            "monthly_budget_usd": 1,
            "prices_usd": {
                "instance_hour": 1,
                "disk_gb_month": 1,
                "public_ip_hour": 1,
                "storage_month": 1,
            },
            "workcopy_root": "/unused",
        },
    }
    (repo / "configs" / "runner" / "compute.yaml").write_text(yaml.safe_dump(settings))
    spread = write_spread_version(repo / "data" / "spread_tables")
    swap = repo / "data" / "swap_tables" / SWAP
    swap.mkdir(parents=True)
    (swap / "manifest.json").write_text("{}")
    (swap / "table.csv").write_text("artificial\n")
    (repo / "configs" / "experiments" / "c_example_v1.yaml").write_text(
        yaml.safe_dump(
            {
                "swap_table": {"version_id": SWAP},
                "costs": [{"spread_table": {"version_id": spread.version_id}}],
            }
        )
    )
    manifest = snapshots.manifest()
    name = str(manifest.snapshot_id())
    store = ParquetSnapshotStore(repo / "data" / "snapshots")
    store.write_manifest(name, manifest)
    done = repo / "research" / "hypotheses" / "done"
    done.mkdir(parents=True)
    for card_id in (AWS, SWITCHED, MAC):
        (done / f"{card_id}.yaml").write_text("{}")
        (done / f"{card_id}.outcome.yaml").write_text("{}")
    (repo / "research" / "trial_ledger.jsonl").write_bytes(
        _ledger(*((EXP[card_id], 1) for card_id in EXP))
    )
    _git(repo, "init", "-q")
    _git(repo, "add", "configs", "research", "data/snapshots")
    _git(repo, "commit", "-q", "-m", "artificial")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")


def research_file(world: World) -> str:
    manifest = snapshots.manifest()
    store = ParquetSnapshotStore(world.repo / "data" / "snapshots")
    (record,) = manifest.partitions
    path = store.partition_file(str(manifest.snapshot_id()), record.partition_id)
    return path.relative_to(world.repo.resolve()).as_posix()


def _engine(world: World) -> None:
    """Voyager Research Engine の状態（人間が止めていて、カードは全部終わっている）。"""
    cards = [
        _card(AWS, 2, repro="MISMATCH"),
        _card(CANDIDATE, 1, review="ADVANCE"),
        _card(SWITCHED, 1),
        _card(MAC, 1),
    ]
    for card in cards:
        world.states.save_card(card)
    world.states.save_global(
        GlobalState(
            cards=[card.card_id for card in cards], reasons=[OpenReason(reason="HUMAN_PAUSE")]
        )
    )
    for card_id in (AWS, CANDIDATE, BASELINE):
        world.places.fix(card_id, "aws", TAKEN)
    world.places.fix(SWITCHED, "mac", TAKEN, mirror=True)
    world.places.switch_results(SWITCHED, "2026-12-25T00:00:00Z")
    record = BaselineRecord(BASELINE, {"symbol": "GBPJPY"}, phase=BaselinePhase.B4.name)
    BaselineStore(world.states.root / "baselines").save(record)


def _bucket(world: World) -> None:
    """バケットの中身と、切り替えの記録。"""
    world.version(EXP[AWS], 1, run_id("aws-1"), run_id("shared"))
    world.put(f"runs/experiments/{EXP[AWS]}/v2/manifest.json", b"failed")  # 失敗した版
    world.version(EXP[CANDIDATE], 1, run_id("candidate"), run_id("shared"))
    world.version(EXP[SWITCHED], 1, run_id("switched"))
    world.version(BASELINE, 1, run_id("baseline"))
    world.version("h2_old_experiment", 1, run_id("old"))  # 移行で手元から消した、カードの無い実験
    for seed in ("aws-1", "shared", "candidate", "switched", "baseline", "old", "unknown"):
        world.run(run_id(seed))
    for experiment in (EXP[AWS], EXP[CANDIDATE]):
        base = f"runs/reproductions/{experiment}/v1"
        world.put(f"{base}/reproduction.json", b"{}")
        world.put(f"{base}/runs/{run_id('copy')}/manifest.json", b"{}")
    # 手元が正本の Mac のカードの、S3 にある古い写し。
    world.put(f"runs/experiments/{EXP[MAC]}/v1/manifest.json", b"old copy")
    local = world.repo / f"runs/experiments/{EXP[MAC]}/v1"
    (local / "search").mkdir(parents=True)
    (local / "manifest.json").write_bytes(b"local")
    (local / "search" / "ledger_execution.json").write_bytes(b"mac binding")
    world.put(research_file(world), b"artificial bars")
    world.put("data/raw/oanda_mt5/2026-10-16/manifest.json", b"raw")
    for key in (
        "jobs/j-1/job.json",
        "migration/1/inventory.json",
        "runs/shared-baselines/b/d/complete.json",
        "runs/viewer/cards/index.html",
        "sealed/data/raw/oanda_mt5_sealed/a.csv",
    ):
        world.put(key)
    _switch_record(world)


def _switch_record(world: World) -> None:
    prefix = f"runs/experiments/{EXP[SWITCHED]}/v1"
    matched = [
        {"path": key, "size": len(data), "sha256": sha256_hex(data)}
        for key, (data, _) in world.client.objects.items()
        if key.startswith(f"{prefix}/")
    ]
    path = world.repo / "runs" / "runner" / "switched" / f"{SWITCHED}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "card_id": SWITCHED,
                "switched_at": "2026-12-25T00:00:00Z",
                "version_dirs": [{"name": prefix, "matched_on_s3": matched}],
                "keep_version_dirs": [],
            }
        )
    )


# --- 戻す ---------------------------------------------------------------------------------


def test_the_dry_run_writes_nothing(world: World) -> None:
    before = world.tree()
    code, text = world.call("restore")
    assert code == 0 and "下見だけ" in text
    assert world.tree() == before


def test_restore_places_what_is_needed_and_marks_the_cards(world: World) -> None:
    code, text = world.restore()
    assert code == 0, text
    # 版のディレクトリ: 正本が S3 のカード・比較の基準・手元に無い、カードの無い実験。
    for name in (EXP[AWS], EXP[CANDIDATE], EXP[SWITCHED], BASELINE, "h2_old_experiment"):
        assert world.has(f"runs/experiments/{name}/v1/search/ledger_execution.json")
    assert world.has(f"runs/experiments/{EXP[AWS]}/v2/manifest.json")
    # 手元が正本の Mac のカードは、古い写しで置き換えも食い違いの止まりもしない。
    assert (world.repo / f"runs/experiments/{EXP[MAC]}/v1/manifest.json").read_bytes() == b"local"
    # 入力データ。
    assert world.has(research_file(world))
    assert world.has("data/raw/oanda_mt5/2026-10-16/manifest.json")
    # 照合の報告は全部、再現の出力は一致と記録されていない物だけ。
    for name in (EXP[AWS], EXP[CANDIDATE]):
        assert world.has(f"runs/reproductions/{name}/v1/reproduction.json")
    copy = f"v1/runs/{run_id('copy')}/manifest.json"
    assert world.has(f"runs/reproductions/{EXP[AWS]}/{copy}")
    assert not world.has(f"runs/reproductions/{EXP[CANDIDATE]}/{copy}")
    # 戻さない物。
    for key in ("jobs", "migration", "sealed", "runs/shared-baselines", "runs/viewer"):
        assert not (world.repo / key).exists()
    # 場所の記録: 実行した場所と切り替えの記録は変えずに、持ち帰ったことだけを足す。
    for card_id in (AWS, CANDIDATE, SWITCHED, BASELINE):
        home = world.places.brought_home(card_id)
        assert home is not None and f"runs/experiments/{EXP[card_id]}/v1" in home.version_dirs
    assert world.places.place_of(AWS) == "aws" and world.places.place_of(BASELINE) == "aws"
    assert world.places.results_on_s3(SWITCHED)
    assert world.places.record(MAC) is None
    assert not (world.repo / "runs/runner/step.lock").exists()
    assert world.call("check")[0] == 0


def test_only_the_kinds_to_keep_and_unknown_run_details_come_back(world: World) -> None:
    """D70-1 = A: 候補でない終わりのカードだけが使う run は戻さない。候補・比較の基準・カードの無い
    実験・どの版が使ったか分からない run（失敗した版の物を含む）は戻す。共有の run も戻す。"""
    assert world.restore()[0] == 0
    back = {
        seed
        for seed in ("aws-1", "shared", "candidate", "switched", "baseline", "old", "unknown")
        if world.has(f"runs/{run_id(seed)}/result.json")
    }
    assert back == {"shared", "candidate", "baseline", "old", "unknown"}


@pytest.mark.parametrize("case", ["not_recorded", "open_reason", "unreadable_ledger"])
def test_a_card_that_is_not_surely_finished_keeps_its_run_details(world: World, case: str) -> None:
    """一巡の記録が main に無い・未解除の理由がある・候補でないと確かめられないカードの run は
    戻す。"""
    if case == "not_recorded":
        (world.repo / f"research/hypotheses/done/{AWS}.outcome.yaml").unlink()
        _git(world.repo, "commit", "-q", "-a", "-m", "not recorded")
        _git(world.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    elif case == "open_reason":
        world.states.save_card(_card(AWS, 2, reasons=[OpenReason(reason="REPRO_MISMATCH")]))
    else:
        world.states.save_card(_card(AWS, 2, review=None))  # 審査台帳が無い
    assert world.restore()[0] == 0
    assert world.has(f"runs/{run_id('aws-1')}/result.json")
    assert not world.has(f"runs/{run_id('switched')}/result.json")


def test_an_unreadable_search_record_brings_every_run_back(world: World) -> None:
    world.put(f"runs/experiments/{EXP[CANDIDATE]}/v1/search/standard/trial_units.parquet", b"bad")
    world.download()
    code, text = world.restore()
    assert code == 0 and "run の詳細を全部戻す" in text
    assert world.has(f"runs/{run_id('aws-1')}/result.json")


def test_every_binding_record_is_read_from_the_local_tree_afterwards(
    world: World, tmp_path: Path
) -> None:
    """台帳の照合（D09 §10.12.2 の L11）に渡す木は、研究の保存先が無ければ手元のルートディレクトリ。
    持ち帰った後は、S3 にあった束縛の記録が全部そこにある（持ち帰る前は欠けている）。"""
    wanted = {key for key in world.client.objects if key.endswith("/ledger_execution.json")}
    wanted.add(f"runs/experiments/{EXP[MAC]}/v1/search/ledger_execution.json")
    local = LocalStore(world.repo)
    assert set(local_binding_keys(local)) < wanted
    assert world.restore()[0] == 0
    root = binding_tree(local, None, tmp_path / "cache", tmp_path / "tree")
    assert root == world.repo
    assert set(local_binding_keys(LocalStore(root))) == wanted


# --- 照合 ---------------------------------------------------------------------------------


def _truncate(world: World) -> None:
    (world.stash / BUCKET_DIR / f"runs/experiments/{EXP[AWS]}/v1/manifest.json").write_bytes(b"")


def _drop(world: World) -> None:
    (world.stash / BUCKET_DIR / "jobs/j-1/job.json").unlink()


def _extra(world: World) -> None:
    (world.stash / BUCKET_DIR / "jobs/j-1/extra.json").write_bytes(b"x")


def _tamper(world: World) -> None:
    """大きさは同じで、切り替えの記録の SHA-256 と違う中身。"""
    path = world.stash / BUCKET_DIR / f"runs/experiments/{EXP[SWITCHED]}/v1/manifest.json"
    path.write_bytes(b"[]")


def _sealed(world: World) -> None:
    (world.stash / BUCKET_DIR / "sealed").mkdir()


def _link(world: World) -> None:
    (world.stash / BUCKET_DIR / "jobs/j-1/link").symlink_to("job.json")


def _lost(world: World) -> None:
    """S3 が正本の物が、一覧にも写しにも無い。"""
    del world.client.objects[f"runs/experiments/{EXP[SWITCHED]}/v1/manifest.json"]
    world.download()


def _no_switch_record(world: World) -> None:
    (world.repo / f"runs/runner/switched/{SWITCHED}.json").unlink()


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (_truncate, "大きさが一覧と違う"),
        (_drop, "下ろしていない"),
        (_extra, "一覧に無い"),
        (_tamper, "SHA-256 が記録と違う"),
        (_sealed, "封印の区分"),
        (_link, "リンクか特別なファイル"),
        (_lost, "S3 が正本の物が、一覧に無い"),
        (_no_switch_record, "SHA-256 の記録"),
    ],
)
def test_nothing_is_placed_when_the_copy_does_not_match(
    world: World, damage: Callable[[World], None], message: str
) -> None:
    damage(world)
    before = world.tree()
    for args in (("verify",), ("restore", "--go", "--no-aws-machines")):
        code, text = world.call(*args)
        assert code == 1 and message in text, text
    assert world.tree() == before


def _migrated(world: World, key: str, data: bytes, status: str = "ok") -> None:
    """2026-12 の移行の一覧と照合の報告（1 つの物だけ）。"""
    folder = world.migration / "20261208-1"
    folder.mkdir(parents=True)
    entry = Entry(key, key, "research", "runs", len(data), sha256_hex(data), False)
    inventory = Inventory("2026-12-08T00:00:00Z", ("runs",), (entry,), ())
    (folder / "inventory.json").write_bytes(inventory.to_bytes())
    report = {
        "checked_at_utc": "2026-12-08T01:00:00Z",
        "statuses": [{"key": key, "status": status}],
    }
    (folder / "verify.json").write_text(json.dumps(report))


def test_the_migration_record_is_compared_too(world: World) -> None:
    _migrated(world, "data/raw/oanda_mt5/2026-10-16/manifest.json", b"abc")
    code, text = world.call("verify")
    assert code == 1 and "SHA-256 が記録と違う" in text


def test_migrated_input_data_that_is_nowhere_stops(world: World) -> None:
    """移行で S3 に上げた `data/` の物が一覧に無い: 手元にも無ければ失われているので止まる。手元に
    あれば続ける。`runs/` の物は、S3 の片づけで消えていることがあるので止まらない。"""
    key = "data/raw/oanda_mt5/2026-10-16/USDJPY/USDJPY_2020-01_m1.csv.gz"
    _migrated(world, key, b"raw minutes")
    before = world.tree()
    for args in (("verify",), ("restore", "--go", "--no-aws-machines")):
        code, text = world.call(*args)
        assert code == 1 and f"一覧にも手元にも無い: {key}" in text, text
    assert world.tree() == before
    path = world.repo / key
    path.parent.mkdir(parents=True)
    path.write_bytes(b"raw minutes")
    assert world.call("verify")[0] == 0


def test_a_migrated_run_detail_that_was_cleaned_up_does_not_stop(world: World) -> None:
    _migrated(world, f"runs/{run_id('cleaned')}/result.json", b"x")
    assert world.call("verify")[0] == 0


def test_an_entry_that_never_matched_on_s3_is_not_a_record(world: World) -> None:
    """移行の照合で一致しなかった物の行は、S3 の中身の記録ではないので比べない。"""
    _migrated(world, "data/raw/oanda_mt5/2026-10-16/manifest.json", b"abc", "size_mismatch")
    assert world.call("verify")[0] == 0


def test_the_newest_record_wins(world: World) -> None:
    """移行の後に書き直し、切り替えのときに一致した物は、切り替えの記録で比べる。"""
    _migrated(world, f"runs/experiments/{EXP[SWITCHED]}/v1/manifest.json", b"before the switch")
    assert world.call("verify")[0] == 0
    old = Record("a", "2026-12-08T00:00:00Z", "old", False)
    new = Record("b", "2026-12-25T00:00:00Z", "new", True)
    assert newest([{"k": old}, {"k": new}]) == newest([{"k": new}, {"k": old}]) == {"k": new}


# --- 実行した版がそろっているか（取りやめた仮決定 92: 知らせずに台帳の照合から外さない） ------


def _in_the_state(world: World) -> None:
    executions = {"3": {"experiment_id": "a" * 64, "execution": 1}}
    world.states.save_card(_card(AWS, 3, executions=executions))


def _in_the_exec_ledger(world: World) -> None:
    world.states.save_card(_card(AWS, 3))
    _exec_ledger(world, _ledger((EXP[AWS], 3)))


def _in_the_main_ledger(world: World) -> None:
    world.states.save_card(_card(AWS, 3))
    (world.repo / "research" / "trial_ledger.jsonl").write_bytes(_ledger((EXP[AWS], 3)))
    _git(world.repo, "commit", "-q", "-a", "-m", "ledger")
    _git(world.repo, "update-ref", "refs/remotes/origin/main", "HEAD")


@pytest.mark.parametrize("record", [_in_the_state, _in_the_exec_ledger, _in_the_main_ledger])
def test_an_executed_version_that_is_nowhere_stops(
    world: World, record: Callable[[World], None]
) -> None:
    """実行の記録がある版のディレクトリが、一覧にも手元にも無ければ、何も置かずに止まる。"""
    record(world)
    before = world.tree()
    name = f"runs/experiments/{EXP[AWS]}/v3"
    for args in (("restore",), ("restore", "--go", "--no-aws-machines")):
        code, text = world.call(*args)
        assert code == 1 and f"一覧にも手元にも無い: {name}" in text, text
    assert world.tree() == before
    text = world.call("check")[1]  # バケットの一覧を見ないので、手元のことだけを書く
    assert f"実行した版のディレクトリが、手元に無い: {name}" in text and "一覧にも" not in text
    (world.repo / name).mkdir(parents=True)  # 手元にあれば続ける
    assert world.restore()[0] == 0
    assert world.call("check")[0] == 0


def test_a_version_that_was_only_registered_is_shown_and_does_not_stop(world: World) -> None:
    world.states.save_card(_card(AWS, 3))
    code, text = world.restore()
    assert (
        code == 0 and f"版のディレクトリが無い版: {AWS}（runs/experiments/{EXP[AWS]}/v3）" in text
    )
    assert world.call("check")[0] == 0


def test_an_executed_baseline_that_is_nowhere_stops(world: World) -> None:
    for key in [key for key in world.client.objects if f"/{BASELINE}/" in key]:
        del world.client.objects[key]
    world.download()
    code, text = world.restore()
    assert code == 1 and f"{BASELINE}/v1" in text


@pytest.mark.parametrize("case", ["broken", "absent", "no_state"])
def test_executed_versions_that_cannot_be_confirmed_stop(world: World, case: str) -> None:
    if case == "broken":
        _exec_ledger(world, b"{half a row\n")
    elif case == "absent":
        _git(world.repo, "rm", "-q", "research/trial_ledger.jsonl")
        _git(world.repo, "commit", "-q", "-m", "no ledger")
        _git(world.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    else:
        world.places.fix("h-20270101-orphan", "aws", TAKEN)
    before = world.tree()
    for args in (("restore", "--go", "--no-aws-machines"), ("check",)):
        code, text = world.call(*args)
        assert code == 1 and "確かめられない" in text
    assert world.tree() == before


# --- 上書きしない・やり直せる ---------------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    [
        f"runs/experiments/{EXP[AWS]}/v1/manifest.json",
        "data/raw/oanda_mt5/2026-10-16/manifest.json",
        f"runs/{run_id('candidate')}/result.json",
    ],
)
def test_a_different_local_file_stops_everything(world: World, key: str) -> None:
    path = world.repo / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"local")
    before = world.tree()
    code, text = world.restore()
    assert code == 1 and f"中身が違う: {key}" in text
    assert world.tree() == before


def test_a_linked_folder_on_the_way_is_refused(world: World, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (world.repo / "data" / "raw").symlink_to(outside)
    code, text = world.restore()
    assert code == 1 and "リンク" in text
    assert not list(outside.iterdir())


def test_a_sealed_name_under_data_is_never_placed(world: World) -> None:
    name = AccessClass.HOLDOUT_SINCE_2024.value
    world.put(f"data/snapshots/s/USDJPY_1h_bid/{name}/w/bars.parquet")
    world.download()
    code, text = world.restore()
    assert code == 1 and "封印の区分の名前" in text
    assert not world.has(research_file(world))


def test_a_git_managed_file_is_compared_and_never_placed(world: World) -> None:
    """snapshot の目録は git が正本。S3 の写しと同じなら続け、違うか手元に無ければ止まる。"""
    name = str(snapshots.manifest().snapshot_id())
    key = f"data/snapshots/{name}/manifest.json"
    ours = (world.repo / key).read_bytes()
    world.put(key, b"another copy")
    world.download()
    code, text = world.restore()
    assert code == 1 and f"中身が違う: {key}" in text
    world.put(key, ours)
    world.download()
    (world.repo / key).unlink()
    code, text = world.restore()
    assert code == 1 and "git で管理するファイルが手元に無い" in text
    assert not world.has(key) and not world.has(research_file(world))
    (world.repo / key).write_bytes(ours)
    assert world.restore()[0] == 0


def test_an_interrupted_restore_continues(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.link
    done: list[Any] = []

    def stop_after_five(source: Any, target: Any) -> None:
        if len(done) == 5:
            raise OSError(28, "no space")
        done.append(target)
        real(source, target)

    monkeypatch.setattr(os, "link", stop_after_five)
    code, text = world.restore()
    assert code == 1 and "置けない" in text
    assert all(path.is_file() for path in done)
    assert world.places.brought_home(AWS) is None  # 途中では書かない
    monkeypatch.setattr(os, "link", real)
    code, text = world.restore()
    assert code == 0 and "もう手元にある物（SHA-256 が同じ）: 5 個" in text
    assert not [name for name in world.tree() if name.endswith(place.TEMPORARY_SUFFIX)]
    # もう一度実行しても何も変わらない（持ち帰った時刻も変えない）。
    before = world.tree()
    assert world.restore()[0] == 0
    assert world.tree() == before


def test_a_half_restored_version_dir_is_not_read_as_the_local_original(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """カードの無い実験の版のディレクトリは、手元にあれば手元が正本と読む。途中で止まってできた
    一部だけのフォルダは、次の実行で続きを戻す。"""
    folder = "runs/experiments/h2_old_experiment/v1"
    real = os.link
    placed: list[str] = []

    def stop_in_the_folder(source: Any, target: Any) -> None:
        if folder in str(target):
            if placed:
                raise OSError(28, "no space")
            placed.append(str(target))
        real(source, target)

    monkeypatch.setattr(os, "link", stop_in_the_folder)
    assert world.restore()[0] == 1
    assert (world.repo / folder).is_dir()
    monkeypatch.setattr(os, "link", real)
    assert world.restore()[0] == 0
    wanted = {key for key in world.client.objects if key.startswith(f"{folder}/")}
    assert len(wanted) == 3 and {key for key in world.tree() if folder in key} == wanted


def test_completion_marks_are_placed_last(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """途中で止まった run の詳細を「完成している」と読ませない。"""
    order: list[str] = []
    real = os.link

    def note(source: Any, target: Any) -> None:
        order.append(Path(target).name)
        real(source, target)

    monkeypatch.setattr(os, "link", note)
    assert world.restore()[0] == 0
    first = order.index("manifest.json")
    assert set(order[first:]) == {"manifest.json"}
    assert "evaluation.json" in order[:first]


def test_a_short_disk_places_nothing(world: World) -> None:
    world.free = 1000
    before = world.tree()
    code, text = world.restore()
    assert code == 1 and "ディスクの空きが足りない" in text
    assert world.tree() == before


# --- 入力データ ---------------------------------------------------------------------------


def _no_bars(world: World) -> None:
    del world.client.objects[research_file(world)]
    world.download()


def _no_swap(world: World) -> None:
    (world.repo / "data" / "swap_tables" / SWAP / "table.csv").unlink()


def _bad_spread(world: World) -> None:
    (path,) = (world.repo / "data" / "spread_tables").glob("*/table.csv")
    path.write_bytes(b"changed")


@pytest.mark.parametrize(
    ("damage", "message"),
    [(_no_bars, "研究期間のファイルが無い"), (_no_swap, "スワップ"), (_bad_spread, "幅の表")],
)
def test_missing_input_data_is_not_marked_as_brought_home(
    world: World, damage: Callable[[World], None], message: str
) -> None:
    damage(world)
    code, text = world.restore()
    assert code == 1 and message in text and "場所の記録に書いていない" in text
    assert world.places.brought_home(AWS) is None
    code, text = world.call("check")
    assert code == 1 and message in text


# --- 始める前の検査 -------------------------------------------------------------------------


def _running(world: World) -> None:
    state = world.states.load_global()
    assert state is not None
    state.reasons = []
    world.states.save_global(state)


def _step_lock(world: World) -> None:
    path = world.repo / "runs" / "runner" / "step.lock"
    path.write_text(json.dumps({"pid": os.getpid(), "created_at": "2000-01-01T00:00:00Z"}))


def _card_running(world: World) -> None:
    world.states.save_card(_card(AWS, 2, phase="C4"))


def _baseline_running(world: World) -> None:
    record = BaselineRecord(BASELINE, {"symbol": "GBPJPY"}, phase=BaselinePhase.B1.name)
    BaselineStore(world.states.root / "baselines").save(record)


def _job(world: World, state: JobState, at: str) -> None:
    record = JobRecord("j-9", AWS, "run", 1, 1, state=state.name, created_at=at)
    JobStore(world.places.root).save(record)


def _broken_place(world: World) -> None:
    (world.places.root / "places" / f"{AWS}.json").write_text('{"card_id":')


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_running, "全体の停止中でない"),
        (_step_lock, "step.lock"),
        (_card_running, "終わりの段（C14）でない"),
        (_baseline_running, "比較の基準を作っている途中"),
        (lambda world: _job(world, JobState.J2, TAKEN), "AWS の計算機の仕事"),
        (_broken_place, "読めない"),
    ],
)
def test_it_does_not_start_in_the_middle_of_work(
    world: World, change: Callable[[World], None], message: str
) -> None:
    change(world)
    before = world.tree()
    for args in (("commands", "--profile", "p"), ("restore",), ("restore", "--go")):
        extra = ("--no-aws-machines",) if "--go" in args else ()
        code, text = world.call(*args, *extra)
        assert code == 1 and message in text, text
    assert world.tree() == before


def test_a_job_after_the_listing_asks_for_a_new_copy(world: World) -> None:
    _job(world, JobState.J3, "2099-01-01T00:00:00Z")
    code, text = world.restore()
    assert code == 1 and "一覧と写しを取り直す" in text


def test_going_needs_the_humans_confirmation_about_the_machines(world: World) -> None:
    before = world.tree()
    with pytest.raises(SystemExit) as stopped:
        world.call("restore", "--go")
    assert stopped.value.code == 2
    assert world.tree() == before


def test_the_commands_exclude_the_sealed_area_and_call_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("外のコマンドを呼ばない")

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    code, text = world.call("commands", "--profile", "human-admin")
    assert code == 0
    (sync,) = [line for line in text.splitlines() if line.startswith("aws s3 sync")]
    assert "--exclude 'sealed/*'" in sync and "--delete" not in sync
    assert f"s3://{BUCKET}" in sync and "--profile human-admin" in sync
    lines = text.splitlines()
    listed = next(at for at, line in enumerate(lines) if "list-objects-v2" in line)
    assert listed < lines.index(sync)


def test_the_listing_shows_sizes_and_the_free_space(world: World) -> None:
    code, text = world.call("listing")
    assert code == 0 and "sealed/: 1 個（下ろさない）" in text
    world.free = 1000
    assert world.call("listing")[0] == 1


# --- 計算の場所の PR の前の検査 --------------------------------------------------------------


def test_the_check_fails_until_every_card_is_home(world: World) -> None:
    code, text = world.call("check")
    assert code == 1
    for card_id in (AWS, CANDIDATE, SWITCHED, BASELINE):
        assert f"{card_id}: 正本が研究の保存先（S3）にあり" in text
    assert f"{MAC}:" not in text
    assert world.restore()[0] == 0
    assert world.call("check")[0] == 0


def _later_job(world: World) -> None:
    _job(world, JobState.J3, "2099-01-01T00:00:00Z")


def _version_gone(world: World) -> None:
    shutil.rmtree(world.repo / f"runs/experiments/{EXP[AWS]}/v1")


def _half_mark(world: World) -> None:
    path = world.places.root / "places" / f"{AWS}.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "brought_home": {"at": "?"}}))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_later_job, "持ち帰り直す"),
        (_version_gone, "手元に無い"),
        (_half_mark, "場所の記録を読めない"),
        (_broken_place, "場所の記録を読めない"),
    ],
)
def test_the_check_fails_when_a_card_is_no_longer_home(
    world: World, change: Callable[[World], None], message: str
) -> None:
    assert world.restore()[0] == 0
    change(world)
    code, text = world.call("check")
    assert code == 1 and message in text


def test_claude_may_not_read_the_spread_values_in_the_copy() -> None:
    """退避の写しの、時間で変わるスプレッドの表の値のファイルは、下ろす前から Claude に読ませない
    （D71 §3.3 の 2）。リポジトリの中で断っている種類と同じ。"""
    root = Path(__file__).resolve().parents[3]
    denied = json.loads((root / ".claude" / "settings.json").read_text())["permissions"]["deny"]
    for name in ("table.csv", "correction.json", "sealed/**"):
        assert f"Read(//Users/sanchez/odyssey_s3_return/**/{name})" in denied
