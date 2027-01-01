"""比較の基準の実験をカードの run に渡す（D45 第18節。人間の決定 2026-12-19・12-20。実装 A-3a）。

決まり 1 つにつきテスト 1 つ（仮置きの番号は D45 第18.3節と同じ）:

1. どの基準を渡すか（仮置き A3a-9）: カードの実験設定から作る鍵の識別子は、`experiment run` が
   探す基準の実験の名前と同じ。`baseline_definition` が無ければ渡さない。
2. AWS のカード（問い 3 = A）: AWS の基準（B2）は正本の接頭辞・一覧のダイジェスト・run の識別子で
   仕事の書式の版 2 に書く。Mac の基準（B2）は、カードの場所が取り出しで AWS に決まった時と、
   仕事を作る時に完了の印が無ければ、上げる順番に入れる（仮置き A3a-2 = D）。完了の印があれば
   共有の接頭辞で渡し、無ければその仕事は版 1。B2 でない・定義が無い・作り直しの仕事は版 1。
3. Voyager Research Engine の 1 歩の中で上げる（仮置き A3a-3 = B）: 時間の枠を使い切るまで 1 つ
   ずつ上げて次の 1 歩で続ける・届かなければ記録を残して次の 1 歩でやり直す・手元が変われば
   ダイジェストを変えて上げ直す・同じ SHA-256 の物は上げ直さない・完了の印は最後・完了でない基準は
   上げない。
4. Mac のカード（問い 2 = A、仮置き A3a-10 = B）: AWS の基準（B2）は、取ってくる前に大きさを数えて
   空きの検査に足し、使い捨ての写しを取ってきて包みに渡し、run が終わったら消す。空きが足りない
   ときは今の空きの守りのまま待つ（人間の答え 2026-12-20）。Mac の基準のときは渡さない。大きさを
   数えられない・取ってこられないときは、その 1 歩では起動せず（C3 のまま・起動の印なし）次の
   1 歩で取り直し、`BASELINE_COPY_TRIES` 回目も失敗したら、理由のファイルだけの写しの
   ルートディレクトリを渡して起動する（仮置き A3a-20 = B とその残り = B、人間の答え 2026-12-20）。
   試みの回数は版ごとで、起動したら消す。渡す基準の実験が分からないときは今までどおり引数なしで
   起動する。
5. 共有の写しの保存先（仮置き A3a-1 = C。研究の保存先の `runs/` の下）を、`runs/` を一覧する
   Voyager Research Engine のツール（S3 の片づけ・束縛の記録の写し・S3 の run の索引・手元の
   ディスクの片づけ・移すツールの振り分け）が run や実験と取り違えない。
6. 実行の包みは `--baseline-root` を渡されたときだけ付ける。

本物の run・GitHub・AWS は使わない（人工の世界と人工のファイル。成績の数値は扱わない）。経路の区間の
run の識別子の読み（`baseline_path_run_ids`。本体のテストが確かめる）は人工の値に差し替える。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml

from odyssey_fx.app import baseline_source
from odyssey_fx.app.baseline_source import baseline_experiment_name
from odyssey_fx.evaluation.application.baseline_comparison import BaselineMissing
from odyssey_fx.evaluation.domain.baseline_comparison import BaselineKeyView, BaselineState
from odyssey_fx.evaluation.domain.variant import Variant
from tests.fixtures.hypothesis_cards import REPO_ROOT
from tests.fixtures.research_runner import CARD_ID, make_rig
from tests.fixtures.research_store import MemoryS3, memory_store
from tests.unit.tools.test_research_runner_cloud_flow import (
    JOB,
    AwsWorld,
    _aws_world,
    _aws_yaml,
    _to_c4,
)
from tools.cloud.compute_agent.job import listing_digest, shared_baseline_prefix
from tools.cloud.migration.classify import RESEARCH, Route, RouteFacts, classify
from tools.cloud.migration.inventory import group_of
from tools.ops.baselines import delivery
from tools.ops.baselines import share as share_module
from tools.ops.baselines.prereg import BaselineKey, key_for
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import runner as runner_module
from tools.ops.research_runner.baseline_state import BaselineRecord, BaselineStore
from tools.ops.research_runner.cloud_tidy import (
    index_dirs,
    is_trial_units_record,
    repro_runs_prefix,
    run_prefix,
)
from tools.ops.research_runner.compute import COMPUTE_PATH, PLACE_AWS, PLACE_MAC, PlaceStore
from tools.ops.research_runner.disk import BYTES_PER_TRIAL, is_run_id
from tools.ops.research_runner.resources import DISK_FLOOR_BYTES
from tools.ops.research_runner.runner import Runner, _Context
from tools.ops.research_runner.state import CardState, GlobalState, format_time
from tools.ops.research_runner.store import LocalStore, ObjectInfo, ObjectStore
from tools.ops.research_runner.workcopy import (
    EXPERIMENTS_PREFIX,
    binding_tree,
    is_binding_record,
    is_result_object,
    mirror_bindings,
    sync_tree,
)

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

DEFINITION = "configs/baselines/breakout_both_h1_v1.yaml"
DEFINITION_BYTES = (REPO_ROOT / DEFINITION).read_bytes()
#: 人工の run の識別子（経路の区間の run）。
RUN_ID = "b" * 64


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def run_ids(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...] | None]:
    """`baseline_path_run_ids` と `baseline_is_complete` を人工の値に差し替える（`[0]` を書き換えて
    変える。`None` は結末が完了でない基準、`()` は経路の区間の run の無い完了した基準）。"""
    value: list[tuple[str, ...] | None] = [(RUN_ID,)]
    monkeypatch.setattr(baseline_source, "baseline_path_run_ids", lambda directory: value[0] or ())
    monkeypatch.setattr(
        baseline_source, "baseline_is_complete", lambda directory: value[0] is not None
    )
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


# --- 2. AWS のカード（問い 3 = A。仮置き A3a-2・A3a-5・A3a-6・A3a-7・A3a-12） -------------------


def _baseline_world(
    tmp_path: Path, *, place: str | None, phase: str = "B2", compute: bytes | None = None
) -> tuple[AwsWorld, str]:
    """研究の保存先のある世界に、基準の定義と（`place` があれば）その鍵の基準の記録を置く。"""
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
    """研究の保存先の正本に基準の実験と run の詳細を置き、一覧のダイジェストを返す。"""
    for name, data in BASELINE_FILES.items():
        world.put(f"{_vd(experiment)}/{name}", data)
    world.put(f"runs/{RUN_ID}/manifest.json", b"{}")
    world.put(f"runs/{RUN_ID}/result.json", b"{}")
    return listing_digest({name: _sha(data) for name, data in BASELINE_FILES.items()})


def _put_mac_baseline(
    world: AwsWorld, experiment: str, files: Mapping[str, bytes] = BASELINE_FILES
) -> str:
    """手元に基準の実験（`console.log` を含む）と run の詳細を置き、一覧のダイジェストを返す。"""
    root = world.rig.world.repo
    for name, data in {**files, "console.log": b"log"}.items():
        path = root / _vd(experiment) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    run = root / "runs" / RUN_ID
    run.mkdir(parents=True, exist_ok=True)
    (run / "manifest.json").write_bytes(b"{}")
    return listing_digest({name: _sha(data) for name, data in files.items()})


def _job(world: AwsWorld, job_id: str = JOB) -> dict[str, Any]:
    raw = memory_store(world.client).read(f"jobs/{job_id}/job.json")
    assert raw is not None
    data: dict[str, Any] = json.loads(raw)
    return data


def _share_root(world: AwsWorld) -> Path:
    return world.rig.paths.state_dir / "baselines" / "share"


def _pending(world: AwsWorld, experiment: str) -> share_module.PendingShare | None:
    return share_module.load_pending(share_module.pending_path(_share_root(world), experiment))


def _no_pending(world: AwsWorld) -> bool:
    root = _share_root(world)
    return not root.is_dir() or not any(root.glob("*.json"))


def _complete(world: AwsWorld, experiment: str, digest: str) -> tuple[str, ...] | None:
    raw = memory_store(world.client).read(delivery.complete_key(experiment, digest))
    if raw is None:
        return None
    return delivery.parse_complete(raw, experiment=experiment, digest=digest)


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


def test_an_aws_card_gets_the_canonical_aws_baseline(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    world, experiment = _baseline_world(tmp_path, place="aws")
    digest = _put_aws_baseline(world, experiment)
    _to_c4(world)
    job = _job(world)
    assert job["schema_version"] == 3
    assert job["baseline"] == {
        "experiment": experiment,
        "source_prefix": "",
        "listing_digest": digest,
        "runs": [RUN_ID],
    }
    assert _no_pending(world)  # AWS の基準は上げない


def test_picking_up_an_aws_card_queues_a_completed_mac_baseline_and_the_job_gets_the_copy(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    """取り出しで場所が AWS に決まった時に上げ始め（仮置き A3a-2 = D）、事前登録の PR を待つ間の
    1 歩で上げ終えれば、最初の仕事から共有の写しを渡す。"""
    world, experiment = _baseline_world(tmp_path, place="mac")
    digest = _put_mac_baseline(world, experiment)
    notes = world.rig.step()  # 取り出し
    taken_at = world.rig.card(CARD_ID)["taken_at"]
    pending = _pending(world, experiment)
    assert pending is not None
    assert (pending.digest, pending.requested_at, pending.done) == (
        digest,
        taken_at,
        {},
    )
    assert any("上げる順番に入れた" in note and CARD_ID in note for note in notes), notes
    # 事前登録の PR を待つ間の 1 歩の上げる段（この人工の世界は次の 1 歩で仕事を作るので、その前に
    # 上げる段だけを当てる）。
    world.rig.runner()._baseline_share(_context(world))
    _steps_to_c4(world)
    assert _complete(world, experiment, digest) == (RUN_ID,)
    assert _no_pending(world)
    job = _job(world)
    assert job["schema_version"] == 3
    assert job["baseline"] == {
        "experiment": experiment,
        "source_prefix": shared_baseline_prefix(experiment, digest),
        "listing_digest": digest,
        "runs": [RUN_ID],
    }


def test_a_job_made_before_the_shared_copy_is_complete_gets_no_baseline_and_queues_it(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    """取り出しの時に手元の基準が読めず順番に入れられなかった: 仕事を作る時に順番に入れ、その
    仕事は待たずに基準なし（`baseline` が `null`）。同じ 1 歩の上げる段が上げ終える。"""
    world, experiment = _baseline_world(tmp_path, place="mac")
    first = world.rig.step()  # 取り出し（手元に基準の版のディレクトリが無い）
    assert any("上げる順番に入れられない" in note for note in first), first
    assert _no_pending(world)
    digest = _put_mac_baseline(world, experiment)
    notes = _steps_to_c4(world)
    job = _job(world)
    assert job["schema_version"] == 3 and job["baseline"] is None
    assert any("この仕事は基準なしで作る" in note for note in notes), notes
    assert _complete(world, experiment, digest) == (RUN_ID,)
    assert _no_pending(world)


def test_a_queued_baseline_is_not_queued_twice(tmp_path: Path) -> None:
    world, experiment = _baseline_world(tmp_path, place="mac")
    digest = _put_mac_baseline(world, experiment)
    runner = world.rig.runner()
    first = format_time(world.rig.clock.now())
    runner._request_share(_context(world), experiment, None, why="一")
    world.rig.clock.advance(hours=1)
    ctx = _context(world)
    runner._request_share(ctx, experiment, "c" * 64, why="二")
    assert any("上げている途中（二）" in note for note in ctx.notes), ctx.notes
    pending = _pending(world, experiment)
    assert pending is not None
    assert (pending.digest, pending.requested_at) == (digest, first)


def test_a_complete_mark_for_another_digest_does_not_count(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    """手元の基準が変わった（ダイジェストが違う）: 古い写しを使わず、今のダイジェストで上げる。"""
    world, experiment = _baseline_world(tmp_path, place="mac")
    digest = _put_mac_baseline(world, experiment)
    old = "c" * 64
    world.put(
        delivery.complete_key(experiment, old),
        delivery.complete_payload(
            experiment=experiment, digest=old, runs=[RUN_ID], objects=3, finished_at="t"
        ),
    )
    world.rig.step()  # 取り出し（上げる順番に入れる）
    world.rig.runner()._baseline_share(_context(world))
    _to_c4(world)
    assert _job(world)["baseline"]["listing_digest"] == digest
    assert _complete(world, experiment, digest) == (RUN_ID,)


def test_a_baseline_that_is_not_b2_is_not_handed_over(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    """B4（止まった。カードの取り出しは止めない）の基準は、保存先に物があっても渡さない。"""
    world, experiment = _baseline_world(tmp_path, place="aws", phase="B4")
    _put_aws_baseline(world, experiment)
    _to_c4(world)
    assert _job(world)["schema_version"] == 3 and _job(world)["baseline"] is None


def test_a_mac_baseline_that_is_not_b2_is_not_queued(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    world, experiment = _baseline_world(tmp_path, place="mac", phase="B4")
    _put_mac_baseline(world, experiment)
    _to_c4(world)
    assert _job(world)["schema_version"] == 3 and _job(world)["baseline"] is None
    assert _no_pending(world)


def test_a_card_config_without_a_baseline_definition_gets_no_baseline(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    """定義の無い main（A-3b の前と同じ実験設定）: 基準の記録があっても渡さない。"""
    world = _aws_world(tmp_path)
    key = key_for(world.rig.world.view(world.rig.world.main), "GBPUSD")
    assert key is None  # 定義が無い
    _to_c4(world)
    assert _job(world)["schema_version"] == 3 and _job(world)["baseline"] is None
    assert _no_pending(world)


def test_a_re_prepared_job_gets_no_baseline(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    """記録があって仕事の書式だけが無い仕事（作り直し）には渡さない（仮置き A3a-7）。"""
    world, experiment = _baseline_world(tmp_path, place="aws")
    _put_aws_baseline(world, experiment)
    world.machines.unreachable = True  # 起こせない: 記録は J0 のまま
    for _ in range(3):
        world.rig.step()
    assert _job(world)["schema_version"] == 3 and _job(world)["baseline"] is not None
    memory_store(world.client).delete(f"jobs/{JOB}/job.json")
    world.machines.unreachable = False
    _to_c4(world)
    assert _job(world)["schema_version"] == 3 and _job(world)["baseline"] is None


def test_without_a_research_bucket_nothing_is_handed_over(tmp_path: Path) -> None:
    """研究の保存先が無い Voyager Research Engine（仮置き A3a-12）: 写しも起動の引数も上げる順番も
    作らない。"""
    rig = make_rig(tmp_path)
    rig.world.put_on_main({DEFINITION: DEFINITION_BYTES})
    runner = rig.runner()
    ctx = _Context(state=GlobalState(), cards={}, now=rig.clock.now(), origin=rig.world.main)
    card = CardState(card_id=CARD_ID, mouth="human", phase="C3", taken_at="t", experiment="x")
    assert runner._baseline_bucket() is None
    assert runner._job_baseline(ctx, card, 1) is None
    assert runner._baseline_copy_plan(ctx, card) is None
    assert runner._mac_baseline_root(ctx, card, None) == (True, None, 0)
    runner._share_at_pickup(ctx, rig.world.view(rig.world.main), CARD_ID)
    runner._baseline_share(ctx)
    assert ctx.notes == []
    assert not (rig.paths.state_dir / "baselines" / "share").exists()


def test_the_disk_release_check_does_not_print_the_launch_without_baseline_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`DISK_LOW` の解除の検査（`_disk_enough_for_head`）は起動しないので、「比較の基準の実験を
    渡さずに起動する」の知らせの行を出さない（PR #517 の残りの小さい指摘）。起動の段の同じ検査
    （`_baseline_copy_plan` を `quiet` なしで呼ぶ）は今までどおり出す。返す計画は同じ。"""
    rig = make_rig(tmp_path)
    runner = rig.runner()
    card = CardState(card_id=CARD_ID, mouth="human", phase="C3", taken_at="t", experiment="x")
    state = GlobalState()
    state.cards = [CARD_ID]
    ctx = _Context(state=state, cards={CARD_ID: card}, now=rig.clock.now(), origin=rig.world.main)
    monkeypatch.setattr(Runner, "_baseline_bucket", lambda self: (object(), "bucket"))
    monkeypatch.setattr(Runner, "_baseline_copy_dir", lambda self, card: tmp_path / "copy")

    def unreadable(self: Runner, ctx: _Context, card: CardState, version: int) -> None:
        raise ToolFailure("カードの実験設定を読めない（人工）")

    monkeypatch.setattr(Runner, "_card_baseline", unreadable)
    assert runner._launch_queue(ctx) == [(card, "run")]
    runner._disk_enough_for_head(ctx)
    assert ctx.notes == []
    assert runner._baseline_copy_plan(ctx, card) is None
    assert [note for note in ctx.notes if "渡さずに起動する" in note] == [
        f"{CARD_ID}: 比較の基準の実験を渡さずに起動する（カードの実験設定を読めない（人工））"
    ]


@pytest.mark.parametrize("place", [PLACE_MAC, PLACE_AWS])
def test_the_disk_release_check_counts_the_copy_only_for_a_mac_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    """ディスク不足の止まりの解除の検査は、先頭が Mac のカードのときだけ基準の写しの大きさを足す
    （写しを取るのは Mac のカードだけ。D45 §18.5 の A3a-19）。"""
    world, experiment = _baseline_world(tmp_path, place="aws")
    PlaceStore(world.rig.paths.cloud_dir).fix(CARD_ID, place, format_time(world.rig.clock.now()))
    runner = world.rig.runner()
    card = CardState(card_id=CARD_ID, mouth="human", phase="C3", taken_at="t", experiment="x")
    state = GlobalState(cards=[CARD_ID])
    ctx = _Context(
        state=state, cards={CARD_ID: card}, now=world.rig.clock.now(), origin=world.rig.world.main
    )
    copy = runner_module._BaselineCopy(experiment=experiment, runs=(), size=COPY_BYTES)
    monkeypatch.setattr(Runner, "_baseline_copy_plan", lambda *args, **kwargs: copy)
    need = runner._disk_need(ctx, card, "run", 0)
    for free, mac_answer, aws_answer in (
        (need - 1, False, False),
        (need, False, True),
        (need + COPY_BYTES, True, True),
    ):
        world.rig.system.disk = free
        expected = mac_answer if place == PLACE_MAC else aws_answer
        assert runner._disk_enough_for_head(ctx) is expected


# --- 3. Voyager Research Engine の 1 歩の中で上げる（仮置き A3a-3 = B） -----------------------


#: 物の多い手元の基準（1 歩に上げきれない数）。
MANY_FILES = {f"search/part{index}.json": f'{{"p": {index}}}'.encode() for index in range(5)}


def _queued_world(
    tmp_path: Path, files: Mapping[str, bytes] = BASELINE_FILES
) -> tuple[AwsWorld, Runner, str, str]:
    """Mac の基準（B2）を手元に置いて上げる順番に入れた世界（カードは取り出さない）。"""
    world, experiment = _baseline_world(tmp_path, place="mac")
    digest = _put_mac_baseline(world, experiment, files)
    runner = world.rig.runner()
    runner._request_share(_context(world), experiment, None, why="試験")
    return world, runner, experiment, digest


def _slow_puts(monkeypatch: pytest.MonkeyPatch, world: AwsWorld, seconds: float) -> None:
    """保存先への書き込み 1 つごとに時計を `seconds` 進める。"""
    original = world.client.put_object

    def put_object(**kwargs: Any) -> Mapping[str, Any]:
        world.rig.clock.advance(seconds=seconds)
        return original(**kwargs)

    monkeypatch.setattr(world.client, "put_object", put_object)


def _put_keys(client: MemoryS3) -> list[str]:
    return [str(kwargs["Key"]) for name, kwargs in client.calls if name == "put_object"]


def test_the_runner_uploads_until_the_step_budget_is_used_and_continues_next_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_ids: list[tuple[str, ...] | None]
) -> None:
    assert share_module.SHARE_STEP_SECONDS == 120  # 仮の値
    world, runner, experiment, digest = _queued_world(tmp_path, MANY_FILES)
    _slow_puts(monkeypatch, world, 70)  # 2 つ目の後で枠（120 秒）を使い切る
    total = len(MANY_FILES) + 1  # 版のディレクトリの物と run の詳細 1 つ
    seen: list[int] = []
    for _ in range(4):
        ctx = _context(world)
        runner._baseline_share(ctx)
        pending = _pending(world, experiment)
        if pending is None:
            assert any("共有の写しを置いた" in note for note in ctx.notes), ctx.notes
            break
        assert any(f"済み {len(pending.done)}/{total}" in note for note in ctx.notes), ctx.notes
        seen.append(len(pending.done))
    assert seen == [2, 4]
    keys = _put_keys(world.client)
    assert keys[-1] == delivery.complete_key(experiment, digest)
    assert len(keys) == total + 1  # どの物も 1 回だけ上げた
    prefix = shared_baseline_prefix(experiment, digest)
    assert all(key.startswith(prefix) for key in keys)


def test_a_file_started_past_the_budget_is_finished_and_each_step_moves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_ids: list[tuple[str, ...] | None]
) -> None:
    """1 つの書き込みが枠より長くても上げ終え、1 歩に少なくとも 1 つは上げる（仮の決まり）。"""
    world, runner, experiment, _ = _queued_world(tmp_path)
    _slow_puts(monkeypatch, world, 500)
    runner._baseline_share(_context(world))
    pending = _pending(world, experiment)
    assert pending is not None and len(pending.done) == 1
    runner._baseline_share(_context(world))
    pending = _pending(world, experiment)
    assert pending is not None and len(pending.done) == 2


def test_an_unreachable_store_keeps_the_progress_and_retries_next_step(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    world, runner, experiment, digest = _queued_world(tmp_path)
    world.client.fail("put_object", times=1)
    ctx = _context(world)
    runner._baseline_share(ctx)
    assert any("上げられない（次の 1 歩で続ける）" in note for note in ctx.notes), ctx.notes
    assert _pending(world, experiment) is not None
    runner._baseline_share(_context(world))
    assert _no_pending(world)
    assert _complete(world, experiment, digest) == (RUN_ID,)


def test_a_local_change_while_uploading_restarts_with_the_new_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_ids: list[tuple[str, ...] | None]
) -> None:
    world, runner, experiment, digest = _queued_world(tmp_path)
    original = world.client.put_object

    def put_object(**kwargs: Any) -> Mapping[str, Any]:
        late = world.rig.world.repo / _vd(experiment) / "late.json"
        if not late.exists():
            late.write_bytes(b"{}")
        return original(**kwargs)

    monkeypatch.setattr(world.client, "put_object", put_object)
    ctx = _context(world)
    runner._baseline_share(ctx)
    assert any("新しい一覧のダイジェストで上げ直す" in note for note in ctx.notes), ctx.notes
    assert _complete(world, experiment, digest) is None  # 古いダイジェストの印は書かない
    pending = _pending(world, experiment)
    assert pending is not None and pending.digest != digest and pending.done == {}
    runner._baseline_share(_context(world))
    assert _no_pending(world)
    assert _complete(world, experiment, pending.digest) == (RUN_ID,)


def test_objects_already_in_the_store_with_the_same_sha256_are_not_uploaded_again(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    world, runner, experiment, digest = _queued_world(tmp_path)
    prefix = shared_baseline_prefix(experiment, digest)
    world.put(f"{prefix}{_vd(experiment)}/manifest.json", BASELINE_FILES["manifest.json"])
    world.put(f"{prefix}runs/{RUN_ID}/manifest.json", b"{}")
    world.client.calls.clear()
    runner._baseline_share(_context(world))
    assert _put_keys(world.client) == [
        f"{prefix}{_vd(experiment)}/search/outcome.json",
        delivery.complete_key(experiment, digest),
    ]


def test_an_already_complete_copy_only_drops_the_queue_entry(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    world, runner, experiment, digest = _queued_world(tmp_path)
    world.put(
        delivery.complete_key(experiment, digest),
        delivery.complete_payload(
            experiment=experiment, digest=digest, runs=[RUN_ID], objects=3, finished_at="t"
        ),
    )
    world.client.calls.clear()
    runner._baseline_share(_context(world))
    assert _no_pending(world)
    assert _put_keys(world.client) == []


def test_an_incomplete_baseline_is_not_uploaded_and_the_entry_is_dropped(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    world, runner, _, _ = _queued_world(tmp_path)
    run_ids[0] = None
    world.client.calls.clear()
    ctx = _context(world)
    runner._baseline_share(ctx)
    assert any("共有の写しを上げない" in note for note in ctx.notes), ctx.notes
    assert _no_pending(world)
    assert _put_keys(world.client) == []


def test_a_malformed_queue_entry_is_removed(tmp_path: Path) -> None:
    world, experiment = _baseline_world(tmp_path, place="mac")
    path = share_module.pending_path(_share_root(world), experiment)
    path.parent.mkdir(parents=True)
    path.write_text("[]", encoding="utf-8")
    ctx = _context(world)
    world.rig.runner()._baseline_share(ctx)
    assert not path.exists()
    assert any("形が違うので消した" in note for note in ctx.notes), ctx.notes


# --- 3b. 上げる部品（`share_step`。仮置き A3a-1・A3a-3・A3a-4） --------------------------------


@dataclass
class Recording:
    """書き込みの順を残す保存先（中身は手元のディレクトリ）。"""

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
DIGEST = listing_digest({name: _sha(data) for name, data in BASELINE_FILES.items()})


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


def _new_pending() -> share_module.PendingShare:
    return share_module.PendingShare(experiment=EXPERIMENT, digest=DIGEST, requested_at="t")


def _step(
    repo: Path,
    pending: share_module.PendingShare,
    store: ObjectStore,
    out_of_time: bool = False,
) -> share_module.ShareStep:
    return share_module.share_step(
        LocalStore(repo),
        pending,
        store,
        out_of_time=lambda: out_of_time,
        now=lambda: "2026-12-19T00:00:00Z",
    )


def test_the_share_step_puts_the_shared_copy_and_writes_the_complete_mark_last(
    tmp_path: Path, repo: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    store = _bucket(tmp_path)
    pending = _new_pending()
    result = _step(repo, pending, store)
    assert (result.status, result.uploaded, result.objects) == ("complete", 4, 4)
    prefix = shared_baseline_prefix(EXPERIMENT, DIGEST)
    assert sorted(store.writes[:-1]) == sorted(
        [
            f"{prefix}{_vd(EXPERIMENT)}/manifest.json",
            f"{prefix}{_vd(EXPERIMENT)}/search/outcome.json",
            f"{prefix}runs/{RUN_ID}/evaluations/e.json",
            f"{prefix}runs/{RUN_ID}/manifest.json",
        ]
    )
    assert store.writes[-1] == delivery.complete_key(EXPERIMENT, DIGEST)
    raw = store.read(delivery.complete_key(EXPERIMENT, DIGEST))
    assert raw is not None
    assert json.loads(raw) == {
        "experiment": EXPERIMENT,
        "listing_digest": DIGEST,
        "runs": [RUN_ID],
        "objects": 4,
        "finished_at_utc": "2026-12-19T00:00:00Z",
    }
    # `console.log` とリンクは上げない（計算機の係が確かめる一覧のダイジェストと同じ物）。
    assert store.read(f"{prefix}{_vd(EXPERIMENT)}/console.log") is None
    assert store.read(f"{prefix}{_vd(EXPERIMENT)}/link.json") is None


def test_the_share_step_skips_objects_with_the_same_sha256_after_a_lost_record(
    tmp_path: Path, repo: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    """記録を失った（Voyager Research Engine が保存の前に止まった）: 同じ SHA-256 の物は上げ
    直さない。"""
    first = _bucket(tmp_path)
    pending = _new_pending()
    assert _step(repo, pending, first, out_of_time=True).status == "partial"
    assert len(first.writes) == 1
    again = _bucket(tmp_path)
    result = _step(repo, _new_pending(), again)
    assert result.status == "complete" and result.uploaded == 3
    assert first.writes[0] not in again.writes


def test_the_share_step_stops_when_out_of_time_after_at_least_one_object(
    tmp_path: Path, repo: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    store = _bucket(tmp_path)
    pending = _new_pending()
    result = _step(repo, pending, store, out_of_time=True)
    assert (result.status, result.uploaded, result.finished, result.objects) == (
        "partial",
        1,
        1,
        4,
    )
    # 記録にある物は大きさと更新時刻が同じなら保存先に問い合わせずに飛ばす。
    result = _step(repo, pending, store, out_of_time=True)
    assert (result.uploaded, result.finished) == (1, 2)
    assert len(set(store.writes)) == 2


def test_the_share_step_refuses_an_incomplete_baseline(
    tmp_path: Path, repo: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    run_ids[0] = None
    store = _bucket(tmp_path)
    result = _step(repo, _new_pending(), store)
    assert result.status == "refused"
    assert "完了でないか、候補の組の結果が無い" in result.detail
    assert store.writes == []


def test_the_share_step_refuses_when_a_run_detail_is_missing(
    tmp_path: Path, repo: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    run_ids[0] = ("d" * 64,)
    store = _bucket(tmp_path)
    result = _step(repo, _new_pending(), store)
    assert result.status == "refused" and "手元に無い" in result.detail
    assert store.writes == []


def test_the_share_step_writes_no_complete_mark_when_the_local_copy_changes(
    tmp_path: Path, repo: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    @dataclass
    class Changing(Recording):
        def write(self, key: str, data: bytes) -> ObjectInfo:
            (repo / _vd(EXPERIMENT) / "late.json").write_bytes(b"{}")
            return super().write(key, data)

    store = Changing(LocalStore(tmp_path / "bucket"))
    pending = _new_pending()
    assert _step(repo, pending, store).status == "restarted"
    assert not any(key.endswith(delivery.COMPLETE_FILE) for key in store.writes)
    assert pending.digest != DIGEST and pending.done == {}


def test_the_queue_entry_round_trips_and_a_bad_one_reads_as_none(tmp_path: Path) -> None:
    path = share_module.pending_path(tmp_path, EXPERIMENT)
    pending = share_module.PendingShare(
        experiment=EXPERIMENT, digest=DIGEST, requested_at="t", done={"k": [1, 2, "s"]}
    )
    share_module.save_pending(path, pending)
    assert share_module.load_pending(path) == pending
    path.write_text(json.dumps({**pending.payload(), "listing_digest": "x"}), encoding="utf-8")
    assert share_module.load_pending(path) is None
    assert share_module.load_pending(tmp_path / "missing.json") is None


# --- 4. Mac のカード（問い 2 = A。仮置き A3a-10） ----------------------------------------------


def _mac_compute() -> bytes:
    data = yaml.safe_load(_aws_yaml())
    data["place"] = "mac"
    return yaml.safe_dump(data).encode("utf-8")


def _mac_card_world(tmp_path: Path, *, place: str) -> tuple[AwsWorld, str]:
    """研究の保存先はあるが、カードは Mac で実行する世界（基準は `place` で実行した B2）。"""
    return _baseline_world(tmp_path, place=place, compute=_mac_compute())


def _launched_mac(world: AwsWorld) -> dict[str, Any]:
    for _ in range(4):
        world.rig.step()
        if world.rig.wrapper.launched:
            return world.rig.wrapper.launched[-1]
    raise AssertionError(f"Mac の run が起動しない: {world.phase()} {world.reasons()}")


#: 研究の保存先の正本の基準の物の大きさの合計（版のディレクトリ ＋ run の詳細 2 つ）。
COPY_BYTES = sum(len(data) for data in BASELINE_FILES.values()) + len(b"{}") * 2


def test_a_mac_card_gets_a_disposable_copy_of_an_aws_baseline_and_it_is_removed_after_the_run(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    world, experiment = _mac_card_world(tmp_path, place="aws")
    _put_aws_baseline(world, experiment)
    launched = _launched_mac(world)
    base = launched["baseline_root"]
    assert base == tmp_path / "workcopy" / "private" / f"{CARD_ID}--baseline"
    for name, data in BASELINE_FILES.items():
        assert (base / _vd(experiment) / name).read_bytes() == data
    assert (base / "runs" / RUN_ID / "result.json").is_file()
    # 写しの大きさを、その run の見込みに足した（実行中の重い処理の残りに数える）。
    card = world.rig.card(CARD_ID)
    trials = int(card["trial_counts"][str(card["version"])])
    assert card["run"]["disk_estimate"] == BYTES_PER_TRIAL * trials + COPY_BYTES
    world.rig.wrapper.finish(0)
    world.rig.step()
    assert not base.exists()


def _tight_disk(monkeypatch: pytest.MonkeyPatch, world: AwsWorld) -> None:
    """空きを「25 GB ＋ 見込み」ちょうどにする（見込みを 0 にして、写しの分だけ足りない）。"""
    monkeypatch.setattr(runner_module, "BYTES_PER_TRIAL", 0)
    world.rig.system.disk = DISK_FLOOR_BYTES


def test_a_mac_card_waits_under_the_usual_disk_guard_when_the_copy_does_not_fit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_ids: list[tuple[str, ...] | None]
) -> None:
    """写しの大きさは今の空きの守りの式に足すだけ（決定 A3a-10 = B と、足りないときは待つという
    人間の答え 2026-12-20）。足りなければ今の守りのとおり起動せず、ほかに実行中の処理が無ければ
    下限の手前の削除の後に全体の停止（`DISK_LOW`）になる。空きが戻れば写しつきで起動する。"""
    world, experiment = _mac_card_world(tmp_path, place="aws")
    _put_aws_baseline(world, experiment)
    _tight_disk(monkeypatch, world)
    for _ in range(4):
        world.rig.step()
    assert not world.rig.wrapper.launched
    assert world.phase() == "C3"
    assert "DISK_LOW" in {item["reason"] for item in world.rig.state()["reasons"]}
    assert not (tmp_path / "workcopy" / "private" / f"{CARD_ID}--baseline").exists()
    world.rig.system.disk = DISK_FLOOR_BYTES + COPY_BYTES
    assert _launched_mac(world)["baseline_root"] is not None


def test_a_mac_card_with_a_mac_baseline_gets_no_baseline_root(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    world, experiment = _mac_card_world(tmp_path, place="mac")
    _put_mac_baseline(world, experiment)
    assert _launched_mac(world)["baseline_root"] is None
    assert _no_pending(world)  # Mac のカードは共有の写しを要しない


def _tries(world: AwsWorld) -> int:
    """カードの状態の、写しの試みの失敗の回数（D45 第18節の仮置き A3a-20 の残り = B）。"""
    record = world.rig.card(CARD_ID).get("checks", {}).get("baseline_copy_tries")
    return 0 if record is None else int(record["count"])


def _step_until_first_try(world: AwsWorld) -> list[str]:
    """カードが起動の段（C3）に入り、写しの試みが 1 回失敗するまで 1 歩ずつ進める。"""
    notes: list[str] = []
    for _ in range(6):
        notes += world.rig.step()
        if _tries(world):
            return notes
    raise AssertionError(f"写しの試みが数えられない: {world.phase()} {world.reasons()}")


def _assert_not_launched(world: AwsWorld, tmp_path: Path, notes: list[str], count: int) -> None:
    """取り直す 1 歩: 起動せず、カードは C3 のまま「起動する」の印も無く、写しも残らない。"""
    assert not world.rig.wrapper.launched
    assert world.phase() == "C3"
    run = world.rig.card(CARD_ID).get("run") or {}
    assert "launching_at" not in run and not run.get("launched_at")
    assert _tries(world) == count
    assert world.reasons() == []  # 止めない・失敗の続きに数えない
    assert not (tmp_path / "workcopy" / "private" / f"{CARD_ID}--baseline").exists()
    expected = f"次の 1 歩で取り直す（{count}/{runner_module.BASELINE_COPY_TRIES} 回目"
    assert any(expected in note for note in notes), notes


def test_the_copy_is_tried_three_times_in_all() -> None:
    """人間がページで見た「例 3 歩」（D45 第18節の仮置き A3a-21）。"""
    assert runner_module.BASELINE_COPY_TRIES == 3


def test_a_mac_card_retries_counting_the_copy_and_launches_with_the_full_copy(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    """大きさを数えられない 1 歩では起動せず、次の 1 歩で数え直す（仮置き A3a-20 の残り = B）。
    2 回失敗した後に数えられれば、3 歩目に写しつきで起動し、試みの回数を消す。"""
    world, experiment = _mac_card_world(tmp_path, place="aws")
    # 研究の保存先にまだ基準の実験が無い: 大きさを数えられない。
    notes = _step_until_first_try(world)
    _assert_not_launched(world, tmp_path, notes, 1)
    notes = list(world.rig.step())
    _assert_not_launched(world, tmp_path, notes, 2)
    _put_aws_baseline(world, experiment)
    world.rig.step()
    assert len(world.rig.wrapper.launched) == 1
    base = world.rig.wrapper.launched[0]["baseline_root"]
    assert (base / "runs" / RUN_ID / "result.json").is_file()
    assert not (base / _vd(experiment) / baseline_source.NOT_DELIVERED_FILE).exists()
    assert world.phase() == "C4"
    assert _tries(world) == 0
    card = world.rig.card(CARD_ID)
    trials = int(card["trial_counts"][str(card["version"])])
    assert card["run"]["disk_estimate"] == BYTES_PER_TRIAL * trials + COPY_BYTES


def _failing_fetch(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """写しを取ってくるところだけを失敗させる（研究の保存先の一覧で大きさは数えられる）。"""
    calls: list[int] = []

    def fail(self: Runner, remote: ObjectStore, copy: Any, base: Path) -> None:
        calls.append(1)
        (base / "partial").mkdir(parents=True, exist_ok=True)  # 書きかけ（消されること）
        raise ToolFailure("保存先に届かない")

    monkeypatch.setattr(Runner, "_fetch_baseline_copy", fail)
    return calls


def _key_view(experiment: str) -> BaselineKeyView:
    """比べる側が探す基準の鍵（理由のファイルは記録票より先に読むので、名前のほかは人工の値）。"""
    return BaselineKeyView(
        symbol="GBPUSD",
        research_policy_version=1,
        standard_snapshot="1" * 64,
        candidate_snapshot="2" * 64,
        definition="breakout_both_h1",
        definition_version=1,
        experiment_name=experiment,
    )


def test_a_mac_card_whose_copy_cannot_be_fetched_launches_with_only_the_reason_after_the_tries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_ids: list[tuple[str, ...] | None]
) -> None:
    """取ってこられない 1 歩・2 歩では起動しない（C3 のまま・起動の印なし）。3 回目も失敗したら、
    写しのルートディレクトリに理由のファイルだけを置いて `--baseline-root` で渡す（仮置き
    A3a-20 = B）。比べは「出せない（基準の実験を渡せなかった（理由））」になり、run が終われば写しの
    ルートディレクトリを消す。"""
    world, experiment = _mac_card_world(tmp_path, place="aws")
    _put_aws_baseline(world, experiment)
    calls = _failing_fetch(monkeypatch)
    notes = _step_until_first_try(world)
    _assert_not_launched(world, tmp_path, notes, 1)
    notes = list(world.rig.step())
    _assert_not_launched(world, tmp_path, notes, 2)
    notes = list(world.rig.step())
    assert len(calls) == 3
    assert len(world.rig.wrapper.launched) == 1
    base = world.rig.wrapper.launched[0]["baseline_root"]
    assert base == tmp_path / "workcopy" / "private" / f"{CARD_ID}--baseline"
    reason_file = base / _vd(experiment) / baseline_source.NOT_DELIVERED_FILE
    assert sorted(p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file()) == [
        reason_file.relative_to(base).as_posix()
    ]
    reason = "Mac のカードに基準の写しを取ってこられなかった: 取ってこられない: 保存先に届かない"
    payload = {"schema_version": 1, "experiment": experiment, "reason": reason}
    assert reason_file.read_text(encoding="utf-8") == (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    )
    assert any("理由のファイルだけを渡して起動する" in note for note in notes), notes
    # 比べる側は、写しのルートディレクトリでこの理由を読む（文はどちらの道にも当てはまる形。
    # D45 第18節）。
    found = baseline_source.FileSystemBaselineSource(
        artifacts_root=base, key=_key_view(experiment)
    ).lookup(Variant.STANDARD)
    assert isinstance(found, BaselineMissing)
    assert found.state is BaselineState.UNAVAILABLE
    assert found.detail == f"基準の実験を渡せなかった（{reason}）"
    card = world.rig.card(CARD_ID)
    assert world.phase() == "C4" and _tries(world) == 0
    trials = int(card["trial_counts"][str(card["version"])])
    assert card["run"]["disk_estimate"] == BYTES_PER_TRIAL * trials  # 写しの分は足さない
    world.rig.wrapper.finish(0)
    world.rig.step()
    assert not base.exists()


def test_a_mac_card_whose_copy_cannot_be_counted_launches_with_only_the_reason_after_the_tries(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    """研究の保存先に基準の実験が無いまま（大きさを数えられないまま）3 回目になっても、理由の
    ファイルだけのルートディレクトリを渡して起動する（仮置き A3a-20 = B。数えられないときも同じ
    扱い）。"""
    world, experiment = _mac_card_world(tmp_path, place="aws")
    _step_until_first_try(world)
    world.rig.step()
    assert not world.rig.wrapper.launched and _tries(world) == 2
    world.rig.step()
    base = world.rig.wrapper.launched[0]["baseline_root"]
    payload = json.loads(
        (base / _vd(experiment) / baseline_source.NOT_DELIVERED_FILE).read_text(encoding="utf-8")
    )
    assert payload["experiment"] == experiment and payload["schema_version"] == 1
    assert payload["reason"].startswith(
        "Mac のカードに基準の写しを取ってこられなかった: 大きさを数えられない: 研究の保存先に"
    )
    assert world.phase() == "C4"


def test_the_try_count_starts_again_on_a_new_version(tmp_path: Path) -> None:
    """試みの回数は版ごと（版が変われば 1 から。仮置き A3a-20 の残り = B）。"""
    world = _aws_world(tmp_path)
    runner = world.rig.runner()
    card = CardState(
        card_id=CARD_ID, mouth="human", phase="C3", taken_at="t", experiment="x", version=2
    )
    card.checks["baseline_copy_tries"] = {"version": 1, "count": 2}
    assert runner._count_baseline_copy_try(card) == 1
    assert card.checks["baseline_copy_tries"] == {"version": 2, "count": 1}
    assert runner._count_baseline_copy_try(card) == 2


def test_a_mac_card_whose_baseline_cannot_be_named_launches_without_the_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_ids: list[tuple[str, ...] | None]
) -> None:
    """渡す基準の実験が分からない（カードの実験設定の形が違う）ときは、取り直さず今までどおり
    引数なしで起動する（理由のファイルを置く先の名前が無い）。"""
    world, experiment = _mac_card_world(tmp_path, place="aws")
    _put_aws_baseline(world, experiment)

    def broken(raw: bytes) -> None:
        raise ValueError("形でない")

    monkeypatch.setattr(delivery, "card_baseline_key", broken)
    assert _launched_mac(world)["baseline_root"] is None
    assert _tries(world) == 0
    assert not (tmp_path / "workcopy" / "private" / f"{CARD_ID}--baseline").exists()


def test_a_copy_whose_runs_changed_after_counting_is_not_handed_over(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    """取ってきた版のディレクトリの経路の区間の run が計画と違えば、写しを消して取り直す（1 回目は
    起動しない）。"""
    world, experiment = _mac_card_world(tmp_path, place="aws")
    _put_aws_baseline(world, experiment)
    runner = world.rig.runner()
    ctx = _context(world)
    card = CardState(card_id=CARD_ID, mouth="human", phase="C3", taken_at="t", experiment="x")
    plan = runner_module._BaselineCopy(experiment=experiment, runs=("c" * 64,), size=1)
    assert runner._mac_baseline_root(ctx, card, plan) == (False, None, 0)
    assert any("数えた後に変わった" in note for note in ctx.notes), ctx.notes
    assert card.checks["baseline_copy_tries"] == {"version": card.version, "count": 1}
    assert not (tmp_path / "workcopy" / "private" / f"{CARD_ID}--baseline").exists()


def test_a_failed_mac_run_also_removes_the_copy(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    world, experiment = _mac_card_world(tmp_path, place="aws")
    _put_aws_baseline(world, experiment)
    base = _launched_mac(world)["baseline_root"]
    assert base.exists()
    world.rig.wrapper.finish(0, code=1)
    world.rig.step()
    assert not base.exists()


def test_a_refused_mac_launch_also_removes_the_copy(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    """包みが起動を拒否したときも写しを消す（次の 1 歩で写しを二重に数えない。PR #517 の Codex
    2 巡目の指摘）。"""
    world, experiment = _mac_card_world(tmp_path, place="aws")
    _put_aws_baseline(world, experiment)
    world.rig.wrapper.refuse = True
    for _ in range(4):
        world.rig.step()
    assert not world.rig.wrapper.launched
    assert not (tmp_path / "workcopy" / "private" / f"{CARD_ID}--baseline").exists()


# --- 5. 共有の写しの保存先を run や実験と取り違えない（仮置き A3a-1 = C） -----------------------


#: 共有の写しの保存先の人工のダイジェスト。
SHARED_DIGEST = "e" * 64


def _shared_area_keys() -> list[str]:
    """共有の写しの中の、版のディレクトリ・束縛の記録・探索の記録の表・run の詳細・完了の印の形の
    物の名前（中身は人工）。"""
    prefix = shared_baseline_prefix(EXPERIMENT, SHARED_DIGEST)
    inner = _vd(EXPERIMENT)
    return [
        f"{prefix}{inner}/manifest.json",
        f"{prefix}{inner}/search/ledger_execution.json",
        f"{prefix}{inner}/search/trial_units.parquet",
        f"{prefix}runs/{RUN_ID}/manifest.json",
        f"{prefix}runs/{RUN_ID}/result.json",
        delivery.complete_key(EXPERIMENT, SHARED_DIGEST),
    ]


def test_the_shared_area_is_under_runs_and_names_no_run_or_experiment() -> None:
    prefix = shared_baseline_prefix(EXPERIMENT, SHARED_DIGEST)
    top, area = prefix.split("/")[:2]
    assert top == "runs"  # 研究の保存先の `runs/` の下（人間の決定 2026-12-20 = C）
    assert not is_run_id(area)  # run の詳細の保存先と取り違えない（手元・S3 の片づけ）
    assert f"{area}/" != EXPERIMENTS_PREFIX.split("/", 1)[1] + "/"
    for key in _shared_area_keys():
        assert not is_binding_record(key), key
        assert not is_trial_units_record(key), key
        assert not is_result_object(key), key
    # S3 の run の詳細・再現の出力を消すときの接頭辞は共有の写しの中の同じ名前を含まない。
    for base in (run_prefix(RUN_ID), repro_runs_prefix(EXPERIMENT, 1)):
        assert not prefix.startswith(f"{base}/") and not f"{base}/".startswith(prefix)


def _store_with_shared_area(*extra: tuple[str, bytes]) -> tuple[MemoryS3, ObjectStore]:
    client = MemoryS3()
    store = memory_store(client)
    for key in _shared_area_keys():
        store.write(key, b"{}")
    for key, data in extra:
        store.write(key, data)
    return client, store


def test_the_s3_run_index_and_the_binding_copy_do_not_read_the_shared_area(tmp_path: Path) -> None:
    other = "strategy_x_usdjpy"
    _, store = _store_with_shared_area(
        (f"{_vd(other)}/search/trial_units.parquet", b"p"),
        (f"{_vd(other)}/search/ledger_execution.json", b"l"),
    )
    cache = tmp_path / "index"
    sync_tree(store, EXPERIMENTS_PREFIX, cache, select=is_trial_units_record)
    assert set(index_dirs(cache)) == {(other, 1)}
    found = sorted(
        path.relative_to(cache).as_posix() for path in cache.rglob("*") if path.is_file()
    )
    assert found == [".workcopy.json", f"{_vd(other)}/search/trial_units.parquet"]
    local = LocalStore(tmp_path / "repo")
    tree = binding_tree(local, store, tmp_path / "bindings-cache", tmp_path / "bindings")
    files = sorted(path.relative_to(tree).as_posix() for path in tree.rglob("*") if path.is_file())
    assert files == [f"{_vd(other)}/search/ledger_execution.json"]


def test_the_s3_run_deletion_listing_does_not_reach_the_shared_area() -> None:
    _, store = _store_with_shared_area((f"runs/{RUN_ID}/manifest.json", b"{}"))
    assert [info.key for info in store.list(run_prefix(RUN_ID))] == [f"runs/{RUN_ID}/manifest.json"]
    assert store.list(repro_runs_prefix(EXPERIMENT, 1)) == ()


def test_the_binding_mirror_ignores_the_shared_area(tmp_path: Path) -> None:
    """手元の束縛の記録と同じ実験の記録が共有の写しの中に別の中身であっても、食い違いにしない・
    共有の写しの物を書かない・消さない。"""
    repo = tmp_path / "repo"
    record = repo / _vd(EXPERIMENT) / "search" / "ledger_execution.json"
    record.parent.mkdir(parents=True)
    record.write_bytes(b'{"mine": 1}')
    client, store = _store_with_shared_area()
    before = dict(client.objects)
    written, removed = mirror_bindings(LocalStore(repo), store, tmp_path / "manifest.json")
    assert (written, removed) == (1, 0)
    assert store.read(f"{_vd(EXPERIMENT)}/search/ledger_execution.json") == b'{"mine": 1}'
    assert {key: client.objects[key] for key in before} == before


def test_the_migration_tool_routes_the_shared_area_to_the_same_name() -> None:
    """移すツールは手元の `runs/` の下を名前のまま研究の保存先へ移す（共有の写しは手元に置かない
    が、置かれても Voyager Research Engine の状態・最終検証の詳細とは取り違えない）。"""
    facts = RouteFacts(swap_table=lambda _version: False, final_run=lambda _run: False)
    for key in _shared_area_keys():
        assert classify(key, facts=facts) == (Route(RESEARCH, key, "runs"),), key
        assert group_of(key) != f"runs/{RUN_ID}/", key


# --- 6. 実行の包み ---------------------------------------------------------------------------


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


# --- 経路の区間の run の無い完了した基準（PR #517 の Codex 1 巡目の指摘） -------------------------


def test_an_aws_card_gets_a_completed_aws_baseline_without_path_runs(
    tmp_path: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    """両組の全区間で試行が選ばれなかった完了した基準も、版のディレクトリだけで渡す（比べの材料は
    run を読まずに作れる）。"""
    run_ids[0] = ()
    world, experiment = _baseline_world(tmp_path, place="aws")
    digest = _put_aws_baseline(world, experiment)
    _to_c4(world)
    job = _job(world)
    assert job["schema_version"] == 3
    assert job["baseline"] == {
        "experiment": experiment,
        "source_prefix": "",
        "listing_digest": digest,
        "runs": [],
    }


def test_the_share_step_puts_a_completed_baseline_without_path_runs(
    tmp_path: Path, repo: Path, run_ids: list[tuple[str, ...] | None]
) -> None:
    run_ids[0] = ()
    store = _bucket(tmp_path)
    result = _step(repo, _new_pending(), store)
    assert (result.status, result.objects) == ("complete", 2)
    raw = store.read(delivery.complete_key(EXPERIMENT, DIGEST))
    assert raw is not None
    assert json.loads(raw)["runs"] == []
    assert delivery.parse_complete(raw, experiment=EXPERIMENT, digest=DIGEST) == ()
