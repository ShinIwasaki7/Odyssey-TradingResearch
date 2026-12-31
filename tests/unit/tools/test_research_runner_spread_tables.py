"""Voyager Research Engine の、幅の表を使うカードの起動の前の検査（D37 §6.5.3・§6.5.4）。

AWS のカードは、渡してよい版で、研究の保存先に 2 つのファイルがあるときだけ仕事を作る。Mac の
カードは、手元の表の有無と SHA-256 を見る。人工の表と偽物の保存先だけを使う。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from odyssey_fx.marketdata.domain import spread_table as sp
from tests.fixtures.research_runner import CARD_ID, EXPERIMENT
from tests.fixtures.research_store import memory_store
from tests.fixtures.spread_table import write_spread_successor, write_spread_version
from tests.unit.tools.test_research_runner_cloud_flow import (
    EXPERIMENT_CONFIG,
    AwsWorld,
    _aws_card,
    _aws_world,
    _launched_jobs,
)
from tests.unit.tools.test_research_runner_intake_placement import (
    CONFIG_SNAPSHOTS,
    CONFIG_SWAPS,
    _auto_mac_card,
    _auto_yaml,
    _mac_card_launching,
    _place_local_data,
    _snapshots_for,
)
from tools.ops.hypothesis_cards.generate import experiment_path
from tools.ops.research_runner import runner as runner_module

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

FILES = ("manifest.json", "table.csv")
REVIEW = {"reservations": ["review"], "checks": {"gate_passed": True}}


def _use(world: AwsWorld, tables: Path, ref: sp.SpreadTableRef) -> None:
    """実験設定に幅の表を書き、版の記録と一緒に main に置く。"""
    config = EXPERIMENT_CONFIG + f'spread_table:\n  version_id: "{ref.version_id}"\n'.encode()
    record = f"data/spread_tables/{ref.version_id}/manifest.json"
    world.rig.world.put_on_main(
        {
            **{experiment_path(EXPERIMENT, version): config for version in (1, 2)},
            record: (tables / ref.version_id / "manifest.json").read_bytes(),
        }
    )


def _send(world: AwsWorld, tables: Path, ref: sp.SpreadTableRef) -> None:
    for name in FILES:
        key = f"data/spread_tables/{ref.version_id}/{name}"
        world.put(key, (tables / ref.version_id / name).read_bytes())


def _jobs_written(world: AwsWorld) -> list[str]:
    return [name for name in world.client.objects if name.endswith("/job.json")]


def test_an_aws_job_names_the_spread_table(tmp_path: Path) -> None:
    tables = tmp_path / "tables"
    ref = write_spread_version(tables)
    world = _aws_card(tmp_path, "C10", **REVIEW)
    _use(world, tables, ref)
    _send(world, tables, ref)
    world.rig.step()
    (job,) = _launched_jobs(world)
    spec = json.loads(world.client.objects[f"jobs/{job}/job.json"][0])
    assert spec["schema_version"] == 3
    assert spec["inputs"]["spread_tables"] == [ref.version_id]


@pytest.mark.parametrize("case", ["successor", "not-sent", "half-sent", "no-record"])
def test_no_machine_starts_without_a_table_that_may_be_sent(tmp_path: Path, case: str) -> None:
    """計算機を起こさず、仕事の書式も書かず、そのカードだけを止める（全体は止めない）。"""
    tables = tmp_path / "tables"
    ref = write_spread_version(tables)
    if case == "successor":
        ref = write_spread_successor(tables, ref)
    world = _aws_card(tmp_path, "C10", **REVIEW)
    _use(world, tables, ref)
    if case in {"successor", "no-record"}:
        _send(world, tables, ref)
    if case == "half-sent":
        world.put(f"data/spread_tables/{ref.version_id}/manifest.json", b"{}")
    if case == "no-record":
        world.rig.world.put_on_main({f"data/spread_tables/{ref.version_id}/manifest.json": None})
    said = {"successor": "2024 年以降", "no-record": "origin/main に無い"}.get(case, "起こさない")
    assert any(said in note for note in world.rig.step())
    world.rig.step()
    assert world.reasons() == ["TOOL_FAILURE"]
    assert _launched_jobs(world) == [] and _jobs_written(world) == []
    assert "review" in world.rig.card(CARD_ID)["reservations"]  # 答えの後にやり直せる


def test_a_run_without_its_table_leaves_no_job_and_no_failure_streak(tmp_path: Path) -> None:
    """探索の run でも、仕事の記録を残さず、失敗の連続（全体の停止）に数えない。"""
    tables = tmp_path / "tables"
    ref = write_spread_version(tables)
    world = _aws_card(tmp_path, "C3")
    _use(world, tables, ref)
    for _ in range(3):
        world.rig.step()
    assert world.phase() != "C4" and world.reasons() == ["TOOL_FAILURE"]
    assert _launched_jobs(world) == [] and _jobs_written(world) == []
    _send(world, tables, ref)  # 写した後に人間が「続ける」と答えれば起こせる
    world.rig.world.answer(world.rig.world.issue_for("TOOL_FAILURE").number, "1")
    for _ in range(2):
        world.rig.step()
    assert len(_launched_jobs(world)) == 1
    state = json.loads((world.rig.paths.state_dir / "global.json").read_text(encoding="utf-8"))
    assert not any(state["failure_streaks"].values())


@pytest.mark.parametrize("case", ["ok", "absent", "no-values", "changed", "broken-record"])
def test_a_mac_card_checks_the_local_spread_table(tmp_path: Path, case: str) -> None:
    world = _auto_mac_card(tmp_path, "C10", **REVIEW)
    snapshots = world.rig.paths.snapshots
    _place_local_data(snapshots, CONFIG_SNAPSHOTS, CONFIG_SWAPS, series=("GBPUSD_1h_bid",))
    tables = snapshots.parent / "spread_tables"
    ref = write_spread_version(tables)
    _use(world, tables, ref)
    folder = tables / ref.version_id
    if case == "absent":
        shutil.rmtree(folder)
    elif case == "no-values":
        (folder / "table.csv").unlink()
    elif case == "changed":
        (folder / "table.csv").write_text("changed", encoding="utf-8")
    elif case == "broken-record":
        (folder / "manifest.json").write_text("{}", encoding="utf-8")
    notes = world.rig.step()
    launched = any(key.startswith("review:") for key in world.rig.procs.spawned)
    assert launched is (case == "ok")
    assert any("幅の表の版" in note for note in notes) is (case != "ok")


def test_an_aws_card_of_the_current_policy_stops_until_the_table_is_sent(tmp_path: Path) -> None:
    """現行の研究ポリシーから作った実験設定のカードは、幅の表を AWS に写すまで、計算機を起こさずに
    止まる（登録 → 写し → 再開の順の守り。D37 §6.5.5）。写した後の答えで起動する。"""
    world = _aws_world(tmp_path)
    table = world.rig.world.spread_table
    keys = [f"data/spread_tables/{table}/{name}" for name in FILES]
    for key in keys:
        memory_store(world.client).delete(key)
    notes = [note for _ in range(5) for note in world.rig.step()]
    assert any(f"研究の置き場に幅の表の版 {table} が無い" in note for note in notes)
    assert (world.phase(), world.reasons()) == ("C13", ["TOOL_FAILURE"])
    assert _launched_jobs(world) == [] and _jobs_written(world) == []
    _send(world, world.rig.world.spread_tables, sp.SpreadTableRef(table, "0" * 64))
    world.rig.world.answer(world.rig.world.issue_for("TOOL_FAILURE").number, "1")
    for _ in range(2):
        world.rig.step()
    (job,) = _launched_jobs(world)
    spec = json.loads(world.client.objects[f"jobs/{job}/job.json"][0])
    assert spec["inputs"]["spread_tables"] == [table]


def test_a_mac_card_of_the_current_policy_stops_without_the_local_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mac のカードも、手元に幅の表だけが無ければ、起動せずに止まる（D37 §6.5.4）。"""
    world, step, _ = _mac_card_launching(tmp_path, monkeypatch, _auto_yaml())
    assert world.phase() == "C3"
    _snapshots_for(world.rig, CARD_ID, 1)
    table = world.rig.world.spread_table
    shutil.rmtree(world.rig.paths.snapshots.parent / "spread_tables" / table)
    for _ in range(3):
        step()
    assert f"幅の表の版 {table}" in world.rig.world.issue_for("TOOL_FAILURE").body
    assert (world.phase(), world.reasons()) == ("C13", ["TOOL_FAILURE"])
    assert not world.rig.wrapper.launched


def test_the_redo_check_sees_a_missing_table_in_the_store(tmp_path: Path) -> None:
    world = _aws_card(tmp_path, "C10")
    inputs = runner_module._Inputs((), (), ("e" * 64,))
    runner = world.rig.runner()
    assert runner._store_inputs_missing(inputs, ()) == [
        f"研究の置き場に幅の表の版 {'e' * 64} が無い"
    ]
    for name in FILES:
        world.put(f"data/spread_tables/{'e' * 64}/{name}", b"x")
    assert runner._store_inputs_missing(inputs, ()) == []
