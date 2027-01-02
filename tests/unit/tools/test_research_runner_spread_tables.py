"""Voyager Research Engine の、幅の表を使うカードの起動の前の検査（D37 §6.5.4）。

手元の表の有無と SHA-256 を見る。人工の表だけを使う。
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from odyssey_fx.marketdata.domain import spread_table as sp
from tests.fixtures.research_runner import CARD_ID, EXPERIMENT, QUEUE, RAW, Rig, make_rig
from tests.fixtures.spread_table import write_spread_successor, write_spread_version
from tests.unit.tools.test_research_runner_intake_placement import (
    CONFIG_SNAPSHOTS,
    CONFIG_SWAPS,
    EXPERIMENT_CONFIG,
    _auto_mac_card,
    _launching,
    _place_local_data,
    _snapshots_for,
)
from tools.ops.hypothesis_cards.generate import experiment_path
from tools.ops.research_runner.spread_tables import (
    SpreadTableInvalid,
    experiment_spread_tables,
    local_table_problem,
)

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

REVIEW = {"reservations": ["review"], "checks": {"gate_passed": True}}
CASES = {
    "ok": None,
    "absent": "記録か値のファイルが無い",
    "no-values": "記録か値のファイルが無い",
    "changed": "値のファイルが記録の SHA-256 と違う",
    "broken-record": "記録の形が違う",
}


def _spoil(folder: Path, case: str) -> None:
    if case == "absent":
        shutil.rmtree(folder)
    elif case == "no-values":
        (folder / "table.csv").unlink()
    elif case == "changed":
        (folder / "table.csv").write_text("changed", encoding="utf-8")
    elif case == "broken-record":
        (folder / "manifest.json").write_text("{}", encoding="utf-8")


# --- 判定 -------------------------------------------------------------------------------------


@pytest.mark.parametrize("successor", [False, True])
@pytest.mark.parametrize("case", CASES)
def test_the_local_table_is_checked_against_its_record(
    tmp_path: Path, case: str, successor: bool
) -> None:
    """2024 年以降の部分を持つ後継の版も、手元の記録と値のファイルだけを見る。"""
    ref = write_spread_version(tmp_path)
    if successor:
        ref = write_spread_successor(tmp_path, ref)
    folder = tmp_path / ref.version_id
    _spoil(folder, case)
    assert local_table_problem(folder) == CASES[case]


@pytest.mark.parametrize("record", [b"\xff", b"[]", b'{"schema": 0}'])
def test_an_unreadable_record_is_a_problem(tmp_path: Path, record: bytes) -> None:
    folder = tmp_path / write_spread_version(tmp_path).version_id
    (folder / "manifest.json").write_bytes(record)
    assert local_table_problem(folder) == CASES["broken-record"]


def test_the_table_of_a_config_is_its_version_id() -> None:
    assert experiment_spread_tables({"id": "x"}) == ()
    assert experiment_spread_tables({"spread_table": {"version_id": "e" * 64}}) == ("e" * 64,)


@pytest.mark.parametrize("written", [None, {}, "x", {"version_id": "short"}, {"version_id": 1}])
def test_an_unreadable_spread_table_in_a_config_is_not_read_as_absent(written: object) -> None:
    with pytest.raises(SpreadTableInvalid):
        experiment_spread_tables({"spread_table": written})


# --- Voyager Research Engine の起動の前 ---------------------------------------------------------


def _use(rig: Rig, tables: Path, ref: sp.SpreadTableRef) -> None:
    """実験設定に幅の表を書き、版の記録と一緒に main に置く。"""
    config = EXPERIMENT_CONFIG + f'spread_table: {{version_id: "{ref.version_id}"}}\n'.encode()
    record = f"data/spread_tables/{ref.version_id}/manifest.json"
    rig.world.put_on_main(
        {
            **{experiment_path(EXPERIMENT, version): config for version in (1, 2)},
            record: (tables / ref.version_id / "manifest.json").read_bytes(),
        }
    )


@pytest.mark.parametrize("case", CASES)
def test_a_card_checks_the_local_spread_table(tmp_path: Path, case: str) -> None:
    rig = _auto_mac_card(tmp_path, "C10", **REVIEW)
    snapshots = rig.paths.snapshots
    _place_local_data(snapshots, CONFIG_SNAPSHOTS, CONFIG_SWAPS, series=("GBPUSD_1h_bid",))
    tables = snapshots.parent / "spread_tables"
    ref = write_spread_version(tables)
    _use(rig, tables, ref)
    _spoil(tables / ref.version_id, case)
    notes = rig.step()
    launched = any(key.startswith("review:") for key in rig.procs.spawned)
    assert launched is (case == "ok")
    assert any("幅の表の版" in note for note in notes) is (case != "ok")


def test_a_card_of_the_current_policy_stops_without_the_local_table(tmp_path: Path) -> None:
    """手元に幅の表だけが無ければ、起動せずに止まる（D37 §6.5.4）。"""
    rig = make_rig(tmp_path)
    rig.world.put_on_main({QUEUE: RAW})
    _launching(rig, auto=True)
    assert rig.card(CARD_ID)["phase"] == "C3"
    _snapshots_for(rig, CARD_ID, 1)
    table = rig.world.spread_table
    shutil.rmtree(rig.paths.snapshots.parent / "spread_tables" / table)
    for _ in range(3):
        rig.step()
    assert f"幅の表の版 {table}" in rig.world.issue_for("TOOL_FAILURE").body
    card = rig.card(CARD_ID)
    assert card["phase"] == "C13" and [r["reason"] for r in card["reasons"]] == ["TOOL_FAILURE"]
    assert not rig.wrapper.launched
