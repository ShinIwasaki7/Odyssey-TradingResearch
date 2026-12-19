"""比較の基準の実験をカードの run に渡す（D45 第18節、人間の決定 2026-12-19。実装 A-3a）。

決まり 1 つにつき試験 1 つ（仮置きの番号は PR 本文と同じ）:

1. どの基準を渡すか（仮置き 8）: カードの実験設定から作る鍵の識別子は、`experiment run` が探す
   基準の実験の名前と同じ。`baseline_definition` が無ければ渡さない。
2. AWS のカード（問い 3 = A）: AWS の基準（B2）は正本の接頭辞・一覧のダイジェスト・run の識別子で
   仕事の書式の版 2 に書く。Mac の基準（B2）は共有の写しの完了の印があれば共有の接頭辞で渡し、
   無ければ上げる道具を 1 回だけ起動してその仕事は版 1。B2 でない・定義が無い・作り直しの仕事は
   版 1。
3. Mac のカード（問い 2 = A）: AWS の基準（B2）は使い捨ての写しを取ってきて包みに渡し、run が
   終わったら消す。Mac の基準・取ってこられないときは渡さない。
4. 上げる道具（仮置き 1・3）: 上げる・同じ SHA-256 の物は上げ直さない・完了の印は最後・完了で
   ない基準は上げない・上げている間に手元が変われば印を書かない。
5. 許可の一覧は上げる道具だけを足す。実行の包みは `--baseline-root` を渡されたときだけ付ける。

本物の run・GitHub・AWS は使わない（人工の世界と人工のファイル。成績の数値は扱わない）。経路の区間の
run の識別子の読み（`baseline_path_run_ids`。本体の試験が確かめる）は人工の値に差し替える。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml

from odyssey_fx.app import baseline_source
from odyssey_fx.app.baseline_source import baseline_experiment_name
from tests.fixtures.hypothesis_cards import REPO_ROOT
from tests.fixtures.research_runner import CARD_ID, make_rig
from tests.fixtures.research_store import BUCKET, memory_store
from tests.unit.tools.test_research_runner_cloud_flow import (
    JOB,
    AwsWorld,
    _aws_world,
    _aws_yaml,
    _to_c4,
)
from tools.cloud.compute_agent.job import listing_digest, shared_baseline_prefix
from tools.ops.baselines import delivery, share
from tools.ops.baselines.prereg import BaselineKey, key_for
from tools.ops.research_runner.baseline_state import BaselineRecord, BaselineStore
from tools.ops.research_runner.commands import unlisted_command
from tools.ops.research_runner.compute import COMPUTE_PATH
from tools.ops.research_runner.runner import _Context
from tools.ops.research_runner.state import GlobalState
from tools.ops.research_runner.store import LocalStore, ObjectInfo, ObjectStore

DEFINITION = "configs/baselines/breakout_both_h1_v1.yaml"
DEFINITION_BYTES = (REPO_ROOT / DEFINITION).read_bytes()
#: 人工の run の識別子（経路の区間の run）。
RUN_ID = "b" * 64
ODYSSEY = ("uv", "run", "--frozen", "odyssey-fx")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def run_ids(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """`baseline_path_run_ids` を人工の値に差し替える（返す値は `[0]` を書き換えて変える）。"""
    value: list[tuple[str, ...]] = [(RUN_ID,)]
    monkeypatch.setattr(baseline_source, "baseline_path_run_ids", lambda directory: value[0])
    return value


# --- 1. どの基準を渡すか（仮置き 8） ----------------------------------------------------------


def _config(**extra: Any) -> bytes:
    data: dict[str, Any] = {
        "research_policy": {"id": "research_policy", "version": 5},
        "snapshots": {"standard": "1" * 64, "candidate": "2" * 64},
        "execution_series": "GBPJPY/15m/bid",
        **extra,
    }
    return yaml.safe_dump(data).encode("utf-8")


def test_the_card_key_names_the_baseline_that_experiment_run_looks_for() -> None:
    raw = _config(baseline_definition={"definition": "breakout_both_h1", "definition_version": 3})
    key = delivery.card_baseline_key(raw)
    assert key == BaselineKey("GBPJPY", 5, "1" * 64, "2" * 64, "breakout_both_h1", 3)
    assert key.experiment_id == baseline_experiment_name(
        definition="breakout_both_h1",
        symbol="GBPJPY",
        policy_version=5,
        definition_version=3,
        standard_snapshot="1" * 64,
        candidate_snapshot="2" * 64,
    )


def test_a_config_without_a_baseline_definition_names_no_baseline() -> None:
    assert delivery.card_baseline_key(_config()) is None
    with pytest.raises(ValueError, match="形でない"):
        delivery.card_baseline_key(_config(baseline_definition={"definition": "x"}))


# --- 2. AWS のカード（問い 3 = A。仮置き 2・5・6・7・10） ---------------------------------------


def _baseline_world(
    tmp_path: Path, *, place: str | None, phase: str = "B2", compute: bytes | None = None
) -> tuple[AwsWorld, str]:
    """研究の置き場のある世界に、基準の定義と（`place` があれば）その鍵の基準の記録を置く。"""
    world = _aws_world(tmp_path)
    files = {DEFINITION: DEFINITION_BYTES}
    if compute is not None:
        files[COMPUTE_PATH] = compute
    world.rig.world.put_on_main(files)
    key = key_for(world.rig.world.view(world.rig.world.main), "GBPUSD")
    assert key is not None
    if place is not None:
        BaselineStore(world.rig.paths.state_dir / "baselines").save(
            BaselineRecord(
                experiment_id=key.experiment_id,
                key=key.as_mapping(),
                phase=phase,
                attempts=1,
                place=place,
            )
        )
    return world, key.experiment_id


def _vd(experiment: str) -> str:
    return f"runs/experiments/{experiment}/v1"


#: 人工の基準の実験の版のディレクトリ（中身は数値を持たない）。
BASELINE_FILES = {"manifest.json": b'{"a": 1}', "search/outcome.json": b'{"b": 2}'}


def _put_aws_baseline(world: AwsWorld, experiment: str) -> str:
    """研究の置き場の正本に基準の実験と run の詳細を置き、一覧のダイジェストを返す。"""
    for name, data in BASELINE_FILES.items():
        world.put(f"{_vd(experiment)}/{name}", data)
    world.put(f"runs/{RUN_ID}/manifest.json", b"{}")
    world.put(f"runs/{RUN_ID}/result.json", b"{}")
    return listing_digest({name: _sha(data) for name, data in BASELINE_FILES.items()})


def _put_mac_baseline(world: AwsWorld, experiment: str) -> str:
    """手元に基準の実験（`console.log` を含む）と run の詳細を置き、一覧のダイジェストを返す。"""
    root = world.rig.world.repo
    for name, data in {**BASELINE_FILES, "console.log": b"log"}.items():
        path = root / _vd(experiment) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    run = root / "runs" / RUN_ID
    run.mkdir(parents=True)
    (run / "manifest.json").write_bytes(b"{}")
    return listing_digest({name: _sha(data) for name, data in BASELINE_FILES.items()})


def _job(world: AwsWorld, job_id: str = JOB) -> dict[str, Any]:
    raw = memory_store(world.client).read(f"jobs/{job_id}/job.json")
    assert raw is not None
    data: dict[str, Any] = json.loads(raw)
    return data


def _share_spawns(world: AwsWorld) -> list[dict[str, Any]]:
    return [
        item
        for item in world.rig.procs.spawned.values()
        if delivery.SHARE_MODULE in item["command"]
    ]


def test_an_aws_card_gets_the_canonical_aws_baseline(
    tmp_path: Path, run_ids: list[tuple[str, ...]]
) -> None:
    world, experiment = _baseline_world(tmp_path, place="aws")
    digest = _put_aws_baseline(world, experiment)
    _to_c4(world)
    job = _job(world)
    assert job["schema_version"] == 2
    assert job["baseline"] == {
        "experiment": experiment,
        "source_prefix": "",
        "listing_digest": digest,
        "runs": [RUN_ID],
    }
    assert not _share_spawns(world)


def test_an_aws_card_starts_the_uploader_once_for_a_mac_baseline_without_a_shared_copy(
    tmp_path: Path, run_ids: list[tuple[str, ...]]
) -> None:
    world, experiment = _baseline_world(tmp_path, place="mac")
    _put_mac_baseline(world, experiment)
    notes = _steps_to_c4(world)
    profile = _profile(world)
    job = _job(world)
    assert job["schema_version"] == 1 and "baseline" not in job
    (spawned,) = _share_spawns(world)
    assert spawned["command"] == [
        "uv",
        "run",
        "--frozen",
        "python",
        "-m",
        delivery.SHARE_MODULE,
        "--repo",
        str(world.rig.world.repo),
        "--experiment",
        experiment,
        "--bucket",
        BUCKET,
        *(["--profile", profile] if profile is not None else []),
    ]
    assert spawned["state_dir"] == (world.rig.paths.state_dir / "baselines" / "share" / experiment)
    assert spawned["cwd"] == world.rig.world.exec_dir
    assert any("共有の写しへ上げ始めた" in note for note in notes), notes
    world.rig.step()
    assert len(_share_spawns(world)) == 1


def _profile(world: AwsWorld) -> str | None:
    assert world.rig.cloud is not None
    return world.rig.cloud.settings.profile


def _steps_to_c4(world: AwsWorld) -> list[str]:
    notes: list[str] = []
    for _ in range(4):
        notes += world.rig.step()
        if world.phase() == "C4":
            return notes
    raise AssertionError(f"C4 に入らない: {world.phase()} {world.reasons()}")


def _context(world: AwsWorld) -> _Context:
    return _Context(
        state=GlobalState(), cards={}, now=world.rig.clock.now(), origin=world.rig.world.main
    )


def test_the_uploader_is_not_started_twice_while_it_runs_and_restarts_after_a_failure(
    tmp_path: Path,
) -> None:
    world, experiment = _baseline_world(tmp_path, place="mac")
    runner = world.rig.runner()
    ctx = _context(world)
    runner._start_share(ctx, BUCKET, experiment)
    runner._start_share(ctx, BUCKET, experiment)
    (first,) = _share_spawns(world)
    assert any("上げている途中" in note for note in ctx.notes)
    # 前の起動が失敗した: 次に要るときに起動し直す（道具は続きから上げる）。
    (first["state_dir"] / "exit_code.txt").write_text("1\n", encoding="utf-8")
    world.rig.procs.alive_pids.discard(first["pid"])
    runner._start_share(ctx, BUCKET, experiment)
    assert len(_share_spawns(world)) == 2
    assert not (first["state_dir"] / "exit_code.txt").exists()


def test_an_aws_card_gets_the_shared_copy_of_a_mac_baseline_once_it_is_complete(
    tmp_path: Path, run_ids: list[tuple[str, ...]]
) -> None:
    world, experiment = _baseline_world(tmp_path, place="mac")
    digest = _put_mac_baseline(world, experiment)
    world.put(
        delivery.complete_key(experiment, digest),
        delivery.complete_payload(
            experiment=experiment, digest=digest, runs=[RUN_ID], objects=3, finished_at="t"
        ),
    )
    _to_c4(world)
    job = _job(world)
    assert job["schema_version"] == 2
    assert job["baseline"] == {
        "experiment": experiment,
        "source_prefix": shared_baseline_prefix(experiment, digest),
        "listing_digest": digest,
        "runs": [RUN_ID],
    }
    assert not _share_spawns(world)


def test_a_complete_mark_for_another_digest_does_not_count(
    tmp_path: Path, run_ids: list[tuple[str, ...]]
) -> None:
    """手元の基準が変わった（ダイジェストが違う）: 古い写しを使わず、上げ直す。"""
    world, experiment = _baseline_world(tmp_path, place="mac")
    _put_mac_baseline(world, experiment)
    old = "c" * 64
    world.put(
        delivery.complete_key(experiment, old),
        delivery.complete_payload(
            experiment=experiment, digest=old, runs=[RUN_ID], objects=3, finished_at="t"
        ),
    )
    _to_c4(world)
    assert _job(world)["schema_version"] == 1
    assert len(_share_spawns(world)) == 1


def test_a_baseline_that_is_not_b2_is_not_handed_over(
    tmp_path: Path, run_ids: list[tuple[str, ...]]
) -> None:
    """B4（止まった。カードの取り出しは止めない）の基準は、置き場に物があっても渡さない。"""
    world, experiment = _baseline_world(tmp_path, place="aws", phase="B4")
    _put_aws_baseline(world, experiment)
    _to_c4(world)
    assert _job(world)["schema_version"] == 1


def test_a_card_config_without_a_baseline_definition_gets_no_baseline(
    tmp_path: Path, run_ids: list[tuple[str, ...]]
) -> None:
    """定義の無い main（A-3b の前と同じ実験設定）: 基準の記録があっても渡さない。"""
    world = _aws_world(tmp_path)
    key = key_for(world.rig.world.view(world.rig.world.main), "GBPUSD")
    assert key is None  # 定義が無い
    _to_c4(world)
    assert _job(world)["schema_version"] == 1
    assert not _share_spawns(world)


def test_a_re_prepared_job_gets_no_baseline(tmp_path: Path, run_ids: list[tuple[str, ...]]) -> None:
    """記録があって仕事の書式だけが無い仕事（作り直し）には渡さない（仮置き 7）。"""
    world, experiment = _baseline_world(tmp_path, place="aws")
    _put_aws_baseline(world, experiment)
    world.machines.unreachable = True  # 起こせない: 記録は J0 のまま
    for _ in range(3):
        world.rig.step()
    assert _job(world)["schema_version"] == 2
    memory_store(world.client).delete(f"jobs/{JOB}/job.json")
    world.machines.unreachable = False
    _to_c4(world)
    assert _job(world)["schema_version"] == 1


def test_without_a_research_bucket_nothing_is_handed_over(tmp_path: Path) -> None:
    """研究の置き場が無い実行器（仮置き 10）: 写しも起動の引数も作らない。"""
    rig = make_rig(tmp_path)
    rig.world.put_on_main({DEFINITION: DEFINITION_BYTES})
    runner = rig.runner()
    ctx = _Context(state=GlobalState(), cards={}, now=rig.clock.now(), origin=rig.world.main)
    from tools.ops.research_runner.state import CardState

    card = CardState(card_id=CARD_ID, mouth="human", phase="C3", taken_at="t", experiment="x")
    assert runner._baseline_bucket() is None
    assert runner._job_baseline(ctx, card, 1) is None
    assert runner._mac_baseline_root(ctx, card) is None


# --- 3. Mac のカード（問い 2 = A。仮置き 9） ------------------------------------------------


def _mac_compute() -> bytes:
    data = yaml.safe_load(_aws_yaml())
    data["place"] = "mac"
    return yaml.safe_dump(data).encode("utf-8")


def _mac_card_world(tmp_path: Path, *, place: str) -> tuple[AwsWorld, str]:
    """研究の置き場はあるが、カードは Mac で走る世界（基準は `place` で走った B2）。"""
    return _baseline_world(tmp_path, place=place, compute=_mac_compute())


def _launched_mac(world: AwsWorld) -> dict[str, Any]:
    for _ in range(4):
        world.rig.step()
        if world.rig.wrapper.launched:
            return world.rig.wrapper.launched[-1]
    raise AssertionError(f"Mac の run が起動しない: {world.phase()} {world.reasons()}")


def test_a_mac_card_gets_a_disposable_copy_of_an_aws_baseline_and_it_is_removed_after_the_run(
    tmp_path: Path, run_ids: list[tuple[str, ...]]
) -> None:
    world, experiment = _mac_card_world(tmp_path, place="aws")
    _put_aws_baseline(world, experiment)
    launched = _launched_mac(world)
    base = launched["baseline_root"]
    assert base == tmp_path / "workcopy" / "private" / f"{CARD_ID}--baseline"
    for name, data in BASELINE_FILES.items():
        assert (base / _vd(experiment) / name).read_bytes() == data
    assert (base / "runs" / RUN_ID / "result.json").is_file()
    world.rig.wrapper.finish(0)
    world.rig.step()
    assert not base.exists()


def test_a_mac_card_with_a_mac_baseline_gets_no_baseline_root(
    tmp_path: Path, run_ids: list[tuple[str, ...]]
) -> None:
    world, experiment = _mac_card_world(tmp_path, place="mac")
    _put_mac_baseline(world, experiment)
    assert _launched_mac(world)["baseline_root"] is None
    assert not _share_spawns(world)


def test_a_mac_card_launches_without_the_baseline_when_it_cannot_be_fetched(
    tmp_path: Path, run_ids: list[tuple[str, ...]]
) -> None:
    world, experiment = _mac_card_world(tmp_path, place="aws")
    # 研究の置き場に基準の実験が無い: 取ってこられない。
    launched = _launched_mac(world)
    assert launched["baseline_root"] is None
    assert world.phase() == "C4"
    assert not (tmp_path / "workcopy" / "private" / f"{CARD_ID}--baseline").exists()


def test_a_failed_mac_run_also_removes_the_copy(
    tmp_path: Path, run_ids: list[tuple[str, ...]]
) -> None:
    world, experiment = _mac_card_world(tmp_path, place="aws")
    _put_aws_baseline(world, experiment)
    base = _launched_mac(world)["baseline_root"]
    assert base.exists()
    world.rig.wrapper.finish(0, code=1)
    world.rig.step()
    assert not base.exists()


# --- 4. 上げる道具（仮置き 1・3） -------------------------------------------------------------


@dataclass
class Recording:
    """書き込みの順を残す置き場（中身は手元のディレクトリ）。"""

    inner: LocalStore
    writes: list[str] = field(default_factory=list)

    def read(self, key: str) -> bytes | None:
        return self.inner.read(key)

    def info(self, key: str) -> ObjectInfo | None:
        return self.inner.info(key)

    def list(self, prefix: str = "") -> tuple[ObjectInfo, ...]:
        return self.inner.list(prefix)

    def create(self, key: str, data: bytes) -> bool:
        self.writes.append(key)
        return self.inner.create(key, data)

    def write(self, key: str, data: bytes) -> ObjectInfo:
        self.writes.append(key)
        return self.inner.write(key, data)

    def delete(self, key: str) -> None:
        self.inner.delete(key)

    def move(self, source: str, target: str) -> bool:
        return self.inner.move(source, target)

    def local_root(self) -> Path | None:
        return self.inner.local_root()


EXPERIMENT = "baseline_breakout_both_h1_gbpusd_p5_d1_0123abcd"


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Path]:
    root = tmp_path / "repo"
    vd = root / _vd(EXPERIMENT)
    for name, data in {**BASELINE_FILES, "console.log": b"log"}.items():
        (vd / name).parent.mkdir(parents=True, exist_ok=True)
        (vd / name).write_bytes(data)
    (vd / "link.json").symlink_to(vd / "manifest.json")
    run = root / "runs" / RUN_ID
    (run / "evaluations").mkdir(parents=True)
    (run / "manifest.json").write_bytes(b"{}")
    (run / "evaluations" / "e.json").write_bytes(b"{}")
    yield root


def _bucket(tmp_path: Path) -> Recording:
    return Recording(LocalStore(tmp_path / "bucket"))


def test_the_uploader_puts_the_shared_copy_and_writes_the_complete_mark_last(
    tmp_path: Path, repo: Path, run_ids: list[tuple[str, ...]]
) -> None:
    store = _bucket(tmp_path)
    assert share.share(repo, EXPERIMENT, store, now=lambda: "2026-12-19T00:00:00Z") == 0
    digest = listing_digest({name: _sha(data) for name, data in BASELINE_FILES.items()})
    prefix = shared_baseline_prefix(EXPERIMENT, digest)
    assert sorted(store.writes[:-1]) == sorted(
        [
            f"{prefix}{_vd(EXPERIMENT)}/manifest.json",
            f"{prefix}{_vd(EXPERIMENT)}/search/outcome.json",
            f"{prefix}runs/{RUN_ID}/evaluations/e.json",
            f"{prefix}runs/{RUN_ID}/manifest.json",
        ]
    )
    assert store.writes[-1] == delivery.complete_key(EXPERIMENT, digest)
    raw = store.read(delivery.complete_key(EXPERIMENT, digest))
    assert raw is not None
    assert json.loads(raw) == {
        "experiment": EXPERIMENT,
        "listing_digest": digest,
        "runs": [RUN_ID],
        "objects": 4,
        "finished_at_utc": "2026-12-19T00:00:00Z",
    }
    assert delivery.parse_complete(raw, experiment=EXPERIMENT, digest=digest) == (RUN_ID,)
    # `console.log` とリンクは上げない（計算機の係が確かめる一覧のダイジェストと同じ物）。
    assert store.read(f"{prefix}{_vd(EXPERIMENT)}/console.log") is None
    assert store.read(f"{prefix}{_vd(EXPERIMENT)}/link.json") is None


def test_the_uploader_resumes_and_skips_objects_with_the_same_sha256(
    tmp_path: Path, repo: Path, run_ids: list[tuple[str, ...]]
) -> None:
    first = _bucket(tmp_path)
    assert share.share(repo, EXPERIMENT, first) == 0
    again = _bucket(tmp_path)
    assert share.share(repo, EXPERIMENT, again) == 0
    # 物はどれも上げ直さず、完了の印だけを書き直す。
    assert again.writes == [first.writes[-1]]


def test_the_uploader_refuses_an_incomplete_baseline(
    tmp_path: Path, repo: Path, run_ids: list[tuple[str, ...]]
) -> None:
    run_ids[0] = ()
    store = _bucket(tmp_path)
    assert share.share(repo, EXPERIMENT, store) == share.EXIT_REFUSED
    assert store.writes == []


def test_the_uploader_refuses_when_a_run_detail_is_missing(
    tmp_path: Path, repo: Path, run_ids: list[tuple[str, ...]]
) -> None:
    run_ids[0] = ("d" * 64,)
    store = _bucket(tmp_path)
    assert share.share(repo, EXPERIMENT, store) == share.EXIT_REFUSED
    assert store.writes == []


def test_the_uploader_writes_no_complete_mark_when_the_local_copy_changes(
    tmp_path: Path, repo: Path, run_ids: list[tuple[str, ...]]
) -> None:
    @dataclass
    class Changing(Recording):
        def write(self, key: str, data: bytes) -> ObjectInfo:
            (repo / _vd(EXPERIMENT) / "late.json").write_bytes(b"{}")
            return super().write(key, data)

    store = Changing(LocalStore(tmp_path / "bucket"))
    assert share.share(repo, EXPERIMENT, store) == share.EXIT_CHANGED
    assert not any(key.endswith(delivery.COMPLETE_FILE) for key in store.writes)


def test_the_uploader_main_builds_the_store_from_the_arguments(
    tmp_path: Path, repo: Path, run_ids: list[tuple[str, ...]]
) -> None:
    made: list[tuple[str, str | None]] = []

    def factory(bucket: str, profile: str | None) -> ObjectStore:
        made.append((bucket, profile))
        return LocalStore(tmp_path / "bucket")

    args = ["--repo", str(repo), "--experiment", EXPERIMENT, "--bucket", BUCKET]
    assert share.main([*args, "--profile", "runner"], store=factory) == 0
    assert made == [(BUCKET, "runner")]
    assert share.main(["--repo", str(repo), "--experiment", "../x", "--bucket", BUCKET]) == 2


# --- 5. 許可の一覧と実行の包み ---------------------------------------------------------------


def test_the_allowed_list_accepts_the_uploader_only() -> None:
    uploader = ["uv", "run", "--frozen", "python", "-m", delivery.SHARE_MODULE, "--repo", "x"]
    assert unlisted_command(uploader, ODYSSEY) is None
    other = ["uv", "run", "--frozen", "python", "-m", "tools.ops.other"]
    assert unlisted_command(other, ODYSSEY) == "python -m tools.ops.other"
    assert unlisted_command(["uv", "run", "--frozen", "python", "-m"], ODYSSEY) == "python -m"
    assert unlisted_command(["python", "-m", delivery.SHARE_MODULE], ODYSSEY) == "python"
    assert unlisted_command([*ODYSSEY, "experiment", "run"], ODYSSEY) is None


def test_the_run_wrapper_adds_the_baseline_root_only_when_given(tmp_path: Path) -> None:
    from tools.ops import run_experiment as wrapper

    worktree = tmp_path / "worktree"
    (worktree / "configs").mkdir(parents=True)
    (worktree / "configs" / "e.yaml").write_text("id: e\nversion: 1\n", encoding="utf-8")
    base = ["--experiment", "configs/e.yaml", "--repo", str(tmp_path), "--worktree", str(worktree)]
    plain = wrapper.plan_from_args(wrapper._parser().parse_args(base))
    assert "--baseline-root" not in wrapper.build_run_command(plain)
    assert "--baseline-root" not in wrapper.child_command(plain)
    given = wrapper.plan_from_args(
        wrapper._parser().parse_args([*base, "--baseline-root", str(tmp_path / "b")])
    )
    assert wrapper.build_run_command(given)[-2:] == ["--baseline-root", str(tmp_path / "b")]
    assert wrapper.build_run_command(given)[:-2] == wrapper.build_run_command(plain)
    child = wrapper.child_command(given)
    assert child[-3:] == ["--baseline-root", str(tmp_path / "b"), "--child"]
