"""手元に持ち帰ったカードの読み方（D71 §3.3 の 6・7）のテスト。

持ち帰ったカードは、研究の保存先の設定が無ければ、手元のカードと同じに読む・片づける。設定がある
間（切り替えの前）の動きは変わらない。持ち帰っていない AWS のカードは、いままでどおりツールの失敗で
知らせる。

AWS を呼ばない: 組み立てた Voyager Research Engine を通すテストでは、S3 の client と計算機の口を、
触ると落ちる偽物に替える。成績の数値は扱わない。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.assembled_runner import assembled_steps
from tests.fixtures.research_runner import Rig, make_rig
from tests.fixtures.research_store import memory_store
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.baseline_state import BaselinePhase, BaselineRecord, BaselineStore
from tools.ops.research_runner.compute import MAC_ONLY, PlaceStore
from tools.ops.research_runner.runner import _Context
from tools.ops.research_runner.state import (
    CardState,
    GlobalState,
    OpenReason,
    StateStore,
    format_time,
)
from tools.ops.research_runner.store import LocalStore, VersionStores
from tools.ops.research_runner.texts import place_label
from tools.ops.screening_backfill.execute import runner_heavy
from tools.viewer.progress_data import _baseline_slots

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

AWS = "h-20270101-aws-done"
SWITCHED = "h-20270101-mac-switched"
MAC = "h-20270101-mac-plain"
EXP = {AWS: "c_aws_done", SWITCHED: "c_mac_switched", MAC: "c_mac_plain"}
BASELINE = "baseline_breakout_both_h1_gbpjpy_p6_d1_00000000"
AT = "2026-12-20T00:00:00Z"
HOME = "2027-01-02T00:00:00Z"


def _run(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()


# --- 場所の記録 ---------------------------------------------------------------------------


def _places(tmp_path: Path) -> PlaceStore:
    places = PlaceStore(tmp_path / "cloud")
    places.fix(AWS, "aws", AT, {"rule": "aws_first"})
    places.fix(SWITCHED, "mac", AT, mirror=True)
    places.switch_results(SWITCHED, AT)
    places.fix(MAC, "mac", AT)
    return places


def test_the_mark_keeps_where_the_card_was_computed(tmp_path: Path) -> None:
    places = _places(tmp_path)
    before = {card_id: places.record(card_id) for card_id in (AWS, SWITCHED)}
    for card_id in (AWS, SWITCHED):
        names = [f"runs/experiments/{EXP[card_id]}/v1"]
        assert places.brought_home(card_id) is None
        places.mark_brought_home(card_id, HOME, names)
        home = places.brought_home(card_id)
        assert home is not None and (home.at, home.version_dirs) == (HOME, tuple(names))
        record = places.record(card_id)
        assert record == {
            **(before[card_id] or {}),
            "brought_home": {"at": HOME, "version_dirs": names},
        }
    assert places.place_of(AWS) == "aws" and places.rule_of(AWS) == "aws_first"
    assert places.results_on_s3(SWITCHED)


@pytest.mark.parametrize("card_id", [MAC, "h-20270101-no-record"])
def test_a_card_that_is_not_on_the_store_gets_no_mark(tmp_path: Path, card_id: str) -> None:
    places = _places(tmp_path)
    with pytest.raises(ValueError, match="研究の保存先でない"):
        places.mark_brought_home(card_id, HOME, [])
    with pytest.raises(ValueError, match="mark_brought_home"):
        places.fix("h-20270101-new", "aws", AT, {"brought_home": {}})


def test_the_working_place_changes_only_without_the_store(tmp_path: Path) -> None:
    places = _places(tmp_path)
    for store in (True, False):  # 持ち帰る前は、設定があっても無くても同じ
        assert places.working_place(AWS, store=store) == "aws"
        assert places.results_away(SWITCHED, store=store)
    places.mark_brought_home(AWS, HOME, [])
    places.mark_brought_home(SWITCHED, HOME, [])
    assert places.working_place(AWS, store=True) == "aws"
    assert places.working_place(AWS, store=False) == "mac"
    assert places.results_away(SWITCHED, store=True)
    assert not places.results_away(SWITCHED, store=False)
    assert places.working_place(MAC, store=False) == "mac"
    assert not places.results_away(MAC, store=False)


@pytest.mark.parametrize("value", [None, True, {}, {"at": HOME}, {"at": "x", "version_dirs": []}])
def test_a_broken_mark_is_not_read_as_brought_home(tmp_path: Path, value: Any) -> None:
    places = _places(tmp_path)
    path = places.root / "places" / f"{AWS}.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "brought_home": value}))
    with pytest.raises(ToolFailure, match="brought_home"):
        places.working_place(AWS, store=False)
    assert places.working_place(AWS, store=True) == "aws"  # 設定がある間は見ない


def test_the_stores_keep_reading_s3_while_it_is_configured(tmp_path: Path) -> None:
    places = _places(tmp_path)
    places.mark_brought_home(AWS, HOME, [])
    remote = memory_store()
    stores = VersionStores(
        local=LocalStore(tmp_path / "repo"),
        remote=remote,
        is_remote=lambda card_id: places.place_of(card_id) == "aws",
        results_remote=places.results_on_s3,
    )
    assert stores.for_card(AWS) is remote and stores.for_card(SWITCHED) is remote


# --- 組み立てた Voyager Research Engine（研究の保存先の設定なし） ------------------------------


class Untouchable:
    """触ると落ちる、AWS の口の偽物。"""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"AWS を呼ばない: {name}")


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    """3 枚とも候補でない終わり。`shared` は 2 枚が使い、ほかは 1 枚だけが使う run。"""
    made = make_rig(tmp_path)
    places = PlaceStore(made.paths.cloud_dir)
    places.fix(AWS, "aws", AT)
    places.fix(SWITCHED, "mac", AT, mirror=True)
    places.switch_results(SWITCHED, AT)
    store = StateStore(made.paths.state_dir)
    for card_id, experiment in EXP.items():
        store.save_card(
            CardState(
                card_id=card_id,
                mouth="human",
                phase="C14",
                taken_at=AT,
                symbol="USDJPY",
                experiment=experiment,
                version=1,
                repro="MATCH",
                review="NOT_ADVANCE",
                checks={"gate_passed": True},
            )
        )
        folder = made.paths.version_dir(experiment, 1) / "search"
        folder.mkdir(parents=True)
        (folder / "trial_units.parquet").write_text(f"{_run(card_id)}\n{_run('shared')}\n")
        for name in (_run(card_id), _run("shared")):
            (made.world.repo / "runs" / name).mkdir(parents=True, exist_ok=True)
            (made.world.repo / "runs" / name / "manifest.json").write_bytes(b"{}")
    store.save_global(GlobalState(boot_id="boot-1", cards=list(EXP), weekly_last_week="2026-11-16"))
    made.world.record_finished(*EXP)

    def run_ids(version_dir: Path) -> tuple[str, ...]:
        units = version_dir / "search" / "trial_units.parquet"
        return tuple(units.read_text().split()) if units.is_file() else ()

    made.evaluation.run_ids = run_ids  # type: ignore[method-assign]
    return made


def _bring_home(rig: Rig, *card_ids: str) -> None:
    places = PlaceStore(rig.paths.cloud_dir)
    for card_id in card_ids:
        places.mark_brought_home(card_id, HOME, [f"runs/experiments/{EXP[card_id]}/v1"])


def _steps(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> Callable[..., tuple[str, ...]]:
    return assembled_steps(
        rig,
        monkeypatch,
        lambda: MAC_ONLY,
        client=Untouchable(),
        machines=Untouchable(),
    )


def _keep(rig: Rig, card_id: str) -> None:
    """候補のカード（出力を残す）にする。"""
    store = StateStore(rig.paths.state_dir)
    card = store.load_card(card_id)
    card.review = "ADVANCE"
    store.save_card(card)


def _exists(rig: Rig, seed: str) -> bool:
    return (rig.world.repo / "runs" / _run(seed)).is_dir()


def test_steps_run_without_aws_once_every_card_is_home(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """持ち帰ったカードは手元のカードと同じに片づき、1 歩は AWS を 1 回も呼ばない。"""
    _bring_home(rig, AWS, SWITCHED)
    step = _steps(rig, monkeypatch)
    notes = [note for _ in range(5) for note in step()]
    assert not [note for note in notes if "研究の保存先" in note or "ツールの失敗" in note], notes
    for card_id in EXP:
        assert set(rig.card(card_id)["checks"]["deleted_places"]) == {"run:v1", "repro:v1"}
        assert not _exists(rig, card_id)
    assert not _exists(rig, "shared")  # 3 枚とも手放した
    assert all((rig.paths.version_dir(name, 1) / "search").is_dir() for name in EXP.values())
    assert PlaceStore(rig.paths.cloud_dir).place_of(AWS) == "aws"


def test_a_run_used_by_a_kept_card_is_protected_by_its_local_record(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """残すカード（候補）の探索の記録は、持ち帰った手元の物から読む。"""
    _bring_home(rig, AWS, SWITCHED)
    _keep(rig, SWITCHED)
    step = _steps(rig, monkeypatch)
    for _ in range(5):
        step()
    assert _exists(rig, "shared") and _exists(rig, SWITCHED)
    assert not _exists(rig, AWS) and not _exists(rig, MAC)


def test_cards_that_are_not_home_wait_as_before(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """持ち帰っていないカードが残ったまま設定を消すと、いままでどおり、消さずに知らせる。"""
    _keep(rig, SWITCHED)
    step = _steps(rig, monkeypatch)
    notes = [note for _ in range(3) for note in step()]
    assert any(AWS in note and "研究の保存先の run:v1 を片づけられない" in note for note in notes)
    assert any(MAC in note and "共有を確かめられない" in note for note in notes)
    assert all(_exists(rig, card_id) for card_id in EXP)
    assert "deleted_places" not in rig.card(AWS)["checks"]


def test_the_ledger_check_reads_the_local_tree(rig: Rig) -> None:
    _bring_home(rig, AWS, SWITCHED)
    runner = rig.runner()
    assert runner._ledger_out() == rig.world.repo
    for card_id, experiment in EXP.items():
        found = runner.stores.version_dir(card_id, experiment, 1)
        assert found.local_path() == rig.paths.version_dir(experiment, 1)


def test_a_question_shows_where_the_card_was_computed(rig: Rig) -> None:
    """問いの issue の場所は、進行状況の画面・`status` と同じに、実行した場所（D71 の仮決定 7）。"""
    runner = rig.runner()
    before = {card_id: runner._place_label(card_id) for card_id in EXP}
    _bring_home(rig, AWS, SWITCHED)
    assert {card_id: runner._place_label(card_id) for card_id in EXP} == before
    assert before[AWS] == place_label("aws") != before[SWITCHED] == place_label("mac")


# --- 比較の基準 ---------------------------------------------------------------------------


def _baseline(rig: Rig, stage: BaselinePhase, **fields: Any) -> BaselineRecord:
    PlaceStore(rig.paths.cloud_dir).fix(BASELINE, "aws", AT)
    record = BaselineRecord(
        BASELINE, {"symbol": "GBPJPY"}, phase=stage.name, attempts=2, place="aws"
    )
    BaselineStore(rig.paths.state_dir / "baselines").save(record)
    card = CardState(BASELINE, "baseline", experiment=BASELINE, version=1, **fields)
    StateStore(rig.paths.state_dir).save_card(card)
    return record


@pytest.mark.parametrize("home", [True, False])
def test_a_baseline_that_is_home_is_built_again_on_the_mac(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, home: bool
) -> None:
    """やり直しの試みの場所は Mac になる。場所の記録の「実行した場所」は変えない。"""
    record = _baseline(rig, BaselinePhase.B3, phase="C14", run={"version": 1, "job_id": "j"})
    places = PlaceStore(rig.paths.cloud_dir)
    if home:
        places.mark_brought_home(BASELINE, HOME, [])
    runner = rig.runner()
    monkeypatch.setattr(runner, "_advance", lambda ctx, card: None)
    ctx = _Context(GlobalState(), {}, rig.clock.now(), rig.world.main)
    runner._baseline_retry(ctx, record)
    assert (record.phase, record.attempts) == ("B1", 3)
    assert record.place == ("mac" if home else "aws")
    assert runner._place(ctx, ctx.cards[BASELINE]) == record.place
    assert places.place_of(BASELINE) == "aws"


@pytest.mark.parametrize(("store", "slots"), [(True, 0), (False, 1)])
def test_the_screen_and_the_backfill_count_it_on_the_mac(rig: Rig, store: bool, slots: int) -> None:
    """研究の保存先の設定が無ければ、やり直しは Mac の枠を使うと数える。"""
    run = {"version": 1, "launched_at": format_time(rig.clock.now()), "slots": 1}
    _baseline(rig, BaselinePhase.B1, phase="C4", run=run)
    places = PlaceStore(rig.paths.cloud_dir)
    places.mark_brought_home(BASELINE, HOME, [])
    states = StateStore(rig.paths.state_dir)
    states.save_global(GlobalState(reasons=[OpenReason(reason="HUMAN_PAUSE")]))
    assert _baseline_slots(states, places, remote=store) == slots
    path = rig.world.repo / "configs" / "runner" / "compute.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    if store:
        shipped = Path(__file__).resolve().parents[3] / "configs" / "runner" / "compute.yaml"
        path.write_bytes(shipped.read_bytes())
    else:
        path.write_text("schema_version: 1\nplace: mac\n")
    assert runner_heavy(rig.paths.state_dir) is not store
