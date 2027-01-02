"""取り出しのときの振り分け（D40 §3.1、実装 PR 3）を、組み立てた Voyager Research Engine で
試す。

- 組み立てた Voyager Research Engine（`cli.build_runner` と同じ配線）を通す流れ（D40 §8.3 の
  流れ (1)〜(4)）。
- D40 §3.1.3 の判定の表の全行が、Voyager Research Engine を通しても表どおりの場所・理由に
  なること（行 9 は設定の形のツールの失敗）。
- 場所の記録の監査の項目（§3.1.4、仮置き 4）。いまの形の記録もいまと同じに読む。
- `place: mac`・`place: aws` のときは判定を呼ばず、いまと同じ動き（行 10・11）。
- Mac の起動の前のデータの検査（§3.6、仮置き 5。`auto` で Mac に固定したカードだけ）。
- 表示（§3.5、仮置き 6）: `status` のカードの行・止まりの問いの背景・週の要約・`card_taken`。

データはすべて人工。AWS を呼ばない（計算機・保存先・台帳の口は偽物）。
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from tests.fixtures.hypothesis_cards import card_bytes, card_data
from tests.fixtures.research_runner import (
    CARD_ID,
    EXPERIMENT,
    QUEUE,
    RAW,
    FakeGit,
    Rig,
    _inject,
    make_rig,
    open_global_reasons,
)
from tests.unit.tools.test_research_runner_cloud_flow import (
    EXPERIMENT_CONFIG,
    AwsWorld,
    _aws_world,
    _aws_yaml,
)
from tools.ops.hypothesis_cards.generate import experiment_path
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import cli
from tools.ops.research_runner import runner as runner_module
from tools.ops.research_runner.cloud import JobRecord, JobStore, job_id_for
from tools.ops.research_runner.compute import COMPUTE_PATH, PlaceStore, parse_compute
from tools.ops.research_runner.placement import REASONS, RULE_AWS_FIRST, decide_place
from tools.ops.research_runner.ports import IdeatorOutput
from tools.ops.research_runner.runner import Runner
from tools.ops.research_runner.state import (
    CardState,
    GlobalState,
    OpenReason,
    StateStore,
    format_time,
)
from tools.ops.research_runner.texts import WeeklyCounts, weekly_body

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

#: 仮説カードキューの 2 枚目のカード（人工。CARD_ID より新しい）。
SECOND = card_data(symbol="AUDUSD", title="mac-side", created_at="2026-11-21T03:00:00Z")
SECOND_ID = str(SECOND["id"])
SECOND_QUEUE = f"research/hypotheses/queue/{SECOND_ID}.yaml"


def _auto_yaml(**aws_changes: object) -> bytes:
    """`place: auto` の設定（AWS を使う形の設定の AWS の項目・研究の保存先は偽物の名前）。"""
    data = yaml.safe_load(_aws_yaml(**aws_changes))
    data["place"] = "auto"
    data["auto"] = {"rule": RULE_AWS_FIRST}
    return yaml.safe_dump(data).encode("utf-8")


def _place_yaml(place: str) -> bytes:
    data = yaml.safe_load(_aws_yaml())
    data["place"] = place
    return yaml.safe_dump(data).encode("utf-8")


# --- 組み立てた Voyager Research Engine（`cli.build_runner` の配線） -----------------------------
#
# 研究の保存先の口・AWS の口・台帳の口は `cli.build_runner` の配線をそのまま使い、git・GitHub・
# 起動・エージェントなどの口だけをテストの偽物に替える（実装 PR 2 のテストと同じ形。差し替えの口は
# 増やさない）。


def _assembled(
    world: AwsWorld, monkeypatch: pytest.MonkeyPatch, compute: bytes
) -> Callable[..., tuple[str, ...]]:
    """`compute` を `origin/main` の設定に置き、1 歩ごとに `cli.build_runner` で
    Voyager Research Engine を組み立てて 1 歩進める関数を返す。"""
    rig = world.rig
    rig.world.put_on_main({COMPUTE_PATH: compute})

    def settings() -> Any:
        data = yaml.safe_load(rig.world.files(rig.world.main)[COMPUTE_PATH])
        data["aws"]["workcopy_root"] = str(rig.world.repo.parent / "workcopy")
        return parse_compute(data)

    monkeypatch.setattr(
        cli, "origin_settings", lambda view, exec_worktree: (settings(), world.ledger)
    )
    monkeypatch.setattr(cli, "research_store_client", lambda *, profile: world.client)
    monkeypatch.setattr(
        cli, "Ec2Machines", SimpleNamespace(for_profile=lambda profile: world.machines)
    )

    def step(minutes: float = 5) -> tuple[str, ...]:
        rig.clock.advance(minutes=minutes)
        built = cli.build_runner(rig.world.repo, rig.world.exec_dir, rig.paths.snapshots)
        assert built.ports.cloud is not None and built.ports.stores is not None
        assert built.ports.cloud.machines is world.machines
        ports = replace(
            built.ports,
            clock=rig.clock,
            git=FakeGit(rig.world),
            github=rig.github,
            procs=rig.procs,
            system=rig.system,
            wrapper=rig.wrapper,
            evaluation=rig.evaluation,
            workers=rig.workers,
            gate=rig.gate,
        )
        return Runner(built.paths, ports).step().notes

    return step


def _record(rig: Rig, card_id: str) -> dict[str, Any]:
    data = PlaceStore(rig.paths.cloud_dir).record(card_id)
    assert data is not None, f"{card_id} の場所の記録が無い"
    return data


def _taken_events(rig: Rig) -> list[dict[str, Any]]:
    path = rig.paths.events_path
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return [item for item in map(json.loads, lines) if item["kind"] == "card_taken"]


def _spend_a_lot(rig: Rig, card_id: str = "h-20261101-old") -> None:
    """今月（2026-11、UTC）の数えを上限（50 ドル）の近くより上にする、終わった外の仕事の記録
    （人工。200 時間 × 1 時間の単価 約 0.27 ドル ≒ 54 ドル）。"""
    launched = rig.clock.now().replace(day=2, hour=0, minute=0)
    JobStore(rig.paths.cloud_dir).save(
        JobRecord(
            job_id=job_id_for(card_id, "run", 1, 1),
            card_id=card_id,
            kind="run",
            version=1,
            attempt=1,
            state="J5",
            created_at=format_time(launched),
            launched_at=format_time(launched),
            ended_at=format_time(launched + timedelta(hours=200)),
            disk_gib=54,
        )
    )


def _put_card(rig: Rig, card_id: str, phase: str, place: str | None, **fields: Any) -> CardState:
    """状態に 1 枚のカードを足す（人工）。C13 のカードには未解除の理由を 1 つ置き、段のまま
    待たせる。`place` が `aws` なら場所の記録を書く（`None`・`mac` は記録なしの Mac のカード）。"""
    at = format_time(rig.clock.now())
    card = CardState(
        card_id=card_id,
        mouth="human",
        phase=phase,
        taken_at=at,
        symbol="GBPUSD",
        experiment=f"c_{card_id.replace('-', '_')}_gbpusd",
        version=1,
    )
    if phase == "C13":
        card.reasons = [OpenReason("RUN_FAILED", None, "試験", at)]
    for key, value in fields.items():
        setattr(card, key, value)
    store = StateStore(rig.paths.state_dir)
    store.save_card(card)
    state = store.load_global() or GlobalState(boot_id="boot-1", weekly_last_week="2026-11-16")
    state.cards.append(card_id)
    store.save_global(state)
    if place == "aws":
        PlaceStore(rig.paths.cloud_dir).fix(card_id, "aws", at)
    return card


def _waiting_c3(rig: Rig, card_id: str, place: str | None) -> None:
    """起動待ち（C3）のまま動かないカード（再実行の時刻を先に置く。人工）。"""
    later = format_time(rig.clock.now() + timedelta(days=60))
    _put_card(rig, card_id, "C3", place, run={"version": 1, "retry_after": later})


def _three_aws_cards(rig: Rig) -> None:
    """AWS で進行中のカード 3 枚（止まった C13。H2 (a) で台数の 1 枠に数える）。"""
    for number in range(3):
        _put_card(rig, f"h-2026110{number + 1}-aws-{number}", "C13", "aws")


def _mac_card_for_review(rig: Rig, card_id: str) -> None:
    """Mac のカード（場所の記録なし）を審査の起動を待つ段に置く（同じ 1 歩の起動の順で審査が
    Mac の枠 1 つで起動する）。"""
    experiment = f"c_{card_id.replace('-', '_')}_gbpusd"
    rig.world.put_on_main(
        {experiment_path(experiment, version): b"snapshots: {}\n" for version in (1, 2)}
    )
    _put_card(
        rig,
        card_id,
        "C10",
        None,
        version=2,
        executions={"2": {"experiment_id": "a" * 64, "execution": 1}},
        repro="MATCH",
        reservations=["review"],
        checks={"gate_passed": True},
    )


def _place_local_data(
    snapshots_root: Path, snapshots: set[str], swaps: set[str], *, series: tuple[str, ...]
) -> None:
    """手元の保存先に人工の snapshot（`manifest.json` と系列ごとの研究期間の区分のディレクトリ）と
    スワップの値の版（`manifest.json` と `table.csv`）を名前だけ置く（中身は読まれない）。"""
    for name in snapshots:
        folder = snapshots_root / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "manifest.json").write_text("{}", encoding="utf-8")
        for item in series:
            (folder / item / "RESEARCH_HISTORY").mkdir(parents=True, exist_ok=True)
    for name in swaps:
        folder = snapshots_root.parent / "swap_tables" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "manifest.json").write_text("{}", encoding="utf-8")
        (folder / "table.csv").write_text("", encoding="utf-8")


def _snapshots_for(rig: Rig, card_id: str, version: int) -> None:
    """カードのその版の実験設定が読む snapshot とスワップの値の版を、手元の保存先に名前だけ置く。
    幅の表は、起動の前の検査が SHA-256 を見るので、架空の表のファイルごと置く。"""
    experiment = str(rig.card(card_id)["experiment"])
    raw = rig.world.files(rig.world.main)[experiment_path(experiment, version)]
    data = yaml.safe_load(raw)
    names: set[str] = set()
    for key in ("snapshots", "conversion_snapshots"):
        value = data.get(key)
        if isinstance(value, dict):
            names |= {str(item) for item in value.values()}
    for key in ("snapshot", "conversion_snapshot"):
        if isinstance(data.get(key), str):
            names.add(str(data[key]))
    swap = data.get("swap_table")
    swaps = (
        {str(swap["version_id"])} if isinstance(swap, dict) and swap.get("version_id") else set()
    )
    _place_local_data(rig.paths.snapshots, names, swaps, series=("GBPUSD_1h_bid",))
    if "spread_table" in data:
        table = str(data["spread_table"]["version_id"])
        shutil.copytree(
            rig.world.spread_tables / table, rig.paths.snapshots.parent / "spread_tables" / table
        )


# --- 組み立てた Voyager Research Engine を通す流れ（D40 §8.3 の流れ (1)〜(4)） -------------------


def test_the_assembled_runner_sends_cards_to_aws_then_to_the_mac_under_the_budget_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _aws_world(tmp_path)
    rig = world.rig
    step = _assembled(world, monkeypatch, _auto_yaml())
    # (1) 今月の数えが少ない: AWS に固定し、記録に決まり・理由・入力の値（成績は無い）。
    step()
    assert rig.state()["cards"] == [CARD_ID]
    record = _record(rig, CARD_ID)
    assert (record["place"], record["rule"], record["reason"]) == ("aws", "aws_first", "aws_free")
    inputs = record["inputs"]
    assert inputs["budget_stop"] is False and inputs["reachable"] is True
    assert inputs["aws_cards"] == 0 and inputs["max_machines"] == 3
    assert inputs["monthly_budget_usd"] == 50
    # 見込みは探索 1 本（試行 6）の枠（D40 §3.1.2 の b の【見積もり】約 6.1 ドルと同じ大きさ）。
    assert 5.5 < inputs["estimate_usd"] < 6.5
    assert set(record) == {"card_id", "place", "fixed_at", "rule", "reason", "inputs"}
    assert _taken_events(rig)[-1] | {"at": ""} == {
        "at": "",
        "kind": "card_taken",
        "card": CARD_ID,
        "mouth": "human",
        "place": "aws",
        "reason": "aws_free",
    }
    # (3) 今月の数えを上限より上にした後: AWS のカードは起こす前の検査で予算の止まりに当たり
    # C3 で待つ。同じ 1 歩で 2 枚目は Mac に固定（理由 budget_stop）され、Mac で起動する。
    _spend_a_lot(rig)
    rig.world.put_on_main({SECOND_QUEUE: card_bytes(SECOND)})
    for _ in range(4):
        step()
        if SECOND_ID in rig.state()["cards"]:
            break
    assert world.global_reasons() == ["CLOUD_BUDGET"]
    assert world.phase() == "C3" and not world.machines.launched
    second = _record(rig, SECOND_ID)
    assert (second["place"], second["reason"]) == ("mac", "budget_stop")
    assert second["inputs"]["budget_stop"] is True
    for _ in range(4):
        if rig.card(SECOND_ID)["phase"] == "C3":
            break
        step()
    assert rig.card(SECOND_ID)["phase"] == "C3"
    _snapshots_for(rig, SECOND_ID, 1)  # Mac に回ったカードが読むデータが手元にある（人工）
    step()
    assert rig.card(SECOND_ID)["phase"] == "C4"
    assert rig.wrapper.launched  # Mac の包みで起動した
    # 止まりの間も発想役は起動しうる。
    rig.workers.add("ideator", IdeatorOutput((), ()))
    step()
    assert "ideator" in [request.role for request in rig.workers.launched]
    assert world.phase() == "C3" and not world.machines.launched
    # (4) 翌月の 1 日（UTC）の 1 歩: 止まりが外れ、AWS のカードの計算機が起きる。
    rig.clock.advance(days=8)
    step()
    assert "CLOUD_BUDGET" not in world.global_reasons()
    assert [request.job_id for request in world.machines.launched] == [f"{CARD_ID}-run-v1-a1"]


def test_the_assembled_runner_sends_a_card_to_the_mac_when_the_budget_has_no_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(2) 今月の数えを上限の近くにした後の取り出し → Mac に固定、記録に理由 `budget_room`。"""
    world = _aws_world(tmp_path)
    rig = world.rig
    _spend_a_lot(rig)
    step = _assembled(world, monkeypatch, _auto_yaml())
    step()
    record = _record(rig, CARD_ID)
    assert (record["place"], record["reason"]) == ("mac", "budget_room")
    assert record["rule"] == "aws_first"
    inputs = record["inputs"]
    assert inputs["month_spend_usd"] + inputs["estimate_usd"] > inputs["monthly_budget_usd"]
    assert inputs["budget_stop"] is False
    assert _taken_events(rig)[-1]["place"] == "mac"
    assert not world.global_reasons()


# --- 判定の表の全行を Voyager Research Engine で（D40 §3.1.3） --------------------------------


def _row_world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compute: bytes
) -> tuple[AwsWorld, Callable[..., tuple[str, ...]]]:
    world = _aws_world(tmp_path)
    return world, _assembled(world, monkeypatch, compute)


def _set_row(row: int, rig: Rig, world: AwsWorld) -> None:
    if row == 1:  # 止まりなし、今月は少ない、AWS の進行中 1 枚、AWS の入口は空
        _put_card(rig, "h-20261101-aws-0", "C13", "aws")
    elif row == 2:  # 今月の数え ＋ 見込みが上限を超える、Mac の枠 0、Mac の入口は空
        _spend_a_lot(rig)
    elif row == 3:  # 予算の止まりが開いている、Mac の枠 1 使用（同じ 1 歩で審査が起動）
        open_global_reasons(rig, "CLOUD_BUDGET")
        _mac_card_for_review(rig, "h-20261102-mac-review")
    elif row == 4:  # AWS の進行中 3 枚（上限 3）、Mac の枠 0
        _three_aws_cards(rig)
    elif row == 5:  # AWS に空きあり、AWS の入口に起動待ちのカード
        _waiting_c3(rig, "h-20261102-aws-lane", "aws")
    elif row == 6:  # AWS に空きなし、Mac の枠 2 使用
        _three_aws_cards(rig)
        _mac_card_for_review(rig, "h-20261104-mac-a")
        _mac_card_for_review(rig, "h-20261105-mac-b")
    elif row == 7:  # AWS に空きなし、Mac の枠は空き、Mac の入口に起動待ちのカード
        _three_aws_cards(rig)
        _waiting_c3(rig, "h-20261104-mac-lane", None)
    elif row == 8:  # この 1 歩で研究の保存先に届かない
        world.client.fail("list_objects_v2", times=100)


#: 行 → （設定、取り出したときの場所（`None` = 取り出さない）、理由）。
ROWS: dict[int, tuple[bytes, str | None, str | None]] = {
    1: (_auto_yaml(), "aws", "aws_free"),
    2: (_auto_yaml(), "mac", "budget_room"),
    3: (_auto_yaml(), "mac", "budget_stop"),
    4: (_auto_yaml(), "mac", "machines"),
    5: (_auto_yaml(), None, None),
    6: (_auto_yaml(), None, None),
    7: (_auto_yaml(), None, None),
    8: (_auto_yaml(), None, None),
    10: (_place_yaml("mac"), "mac", "fixed"),
    11: (_place_yaml("aws"), "aws", "fixed"),
}


@pytest.mark.parametrize("row", sorted(ROWS), ids=[f"row{row}" for row in sorted(ROWS)])
def test_every_row_of_the_intake_table_through_the_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, row: int
) -> None:
    compute, place, reason = ROWS[row]
    world, step = _row_world(tmp_path, monkeypatch, compute)
    rig = world.rig
    _set_row(row, rig, world)
    step()
    taken = CARD_ID in rig.state()["cards"]
    assert taken is (place is not None), f"行 {row}"
    if place is None:
        assert PlaceStore(rig.paths.cloud_dir).record(CARD_ID) is None
        assert not rig.wrapper.launched and not world.machines.launched
        return
    record = _record(rig, CARD_ID)
    assert record["place"] == place
    event = _taken_events(rig)[-1]
    assert (event["place"], event["reason"]) == (place, reason)
    if reason == "fixed":
        # `mac`・`aws` の固定の記録はいまの形のまま（監査の項目は `auto` のときだけ）。
        assert set(record) == {"card_id", "place", "fixed_at"}
    else:
        assert (record["rule"], record["reason"]) == (RULE_AWS_FIRST, reason)
        assert reason in REASONS
    if row == 3:
        assert record["inputs"]["mac_used_slots"] == 1
    if row == 4:
        assert record["inputs"]["aws_cards"] == 3


def test_rows_five_to_eight_name_their_reason_in_the_judgement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """取り出さない行（5〜8）の理由は、Voyager Research Engine が作った入力で判定の関数が返す理由
    （記録は書かないので、判定の呼び出しを覗いて確かめる）。"""
    seen: list[tuple[int, str]] = []
    decide = decide_place
    for row, expected in ((5, "aws_lane_busy"), (6, "mac_full"), (7, "mac_lane_busy")):
        world, step = _row_world(tmp_path / f"row{row}", monkeypatch, _auto_yaml())
        _set_row(row, world.rig, world)

        def spy(place: str, rule: str | None, inputs: Any, row: int = row) -> Any:
            decided = decide(place, rule, inputs)
            seen.append((row, decided.reason))
            return decided

        monkeypatch.setattr(runner_module, "decide_place", spy)
        step()
        assert (row, expected) in seen
    # 行 8（届かない）は判定の順の (2) で、口ごとの上限と判定の前に取り出しをやめる。
    world, step = _row_world(tmp_path / "row8", monkeypatch, _auto_yaml())
    _set_row(8, world.rig, world)
    calls: list[object] = []
    monkeypatch.setattr(runner_module, "decide_place", lambda *args: calls.append(args))
    notes = step()
    assert calls == [] and world.rig.state()["cards"] == []
    assert any("研究の保存先に届かない" in note for note in notes)


@pytest.mark.parametrize(
    "auto",
    [{"rule": "spare_first"}, {}, None],
    ids=["unknown-rule", "no-rule", "no-item"],
)
def test_row_nine_a_broken_setting_never_falls_back_to_the_mac(
    tmp_path: Path, auto: object
) -> None:
    """行 9: 形が違う設定では取り出さない（ツールの失敗。Mac に倒さない。D37 §5.8.1 の 1）。"""
    data = yaml.safe_load(_auto_yaml())
    if auto is None:
        del data["auto"]
    else:
        data["auto"] = auto
    world = _aws_world(tmp_path)
    world.rig.world.put_on_main({COMPUTE_PATH: yaml.safe_dump(data).encode("utf-8")})
    notes = world.rig.step()
    assert any("ツールの失敗" in note and "auto" in note for note in notes)
    assert world.rig.state()["cards"] == []
    assert not (world.rig.paths.cloud_dir / "places").exists()
    assert not world.rig.wrapper.launched


def test_a_broken_setting_while_a_card_waits_is_as_quiet_as_today(tmp_path: Path) -> None:
    """起動待ちのカードがある間は、いまどおり設定を読まずに（読めなくても）黙って取り出さない。"""
    world = _aws_world(tmp_path)
    rig = world.rig
    _waiting_c3(rig, "h-20261102-mac-lane", None)
    rig.world.put_on_main({COMPUTE_PATH: b"place: [broken\n"})
    notes = rig.step()
    assert not any("compute.yaml" in note for note in notes)
    assert CARD_ID not in rig.state()["cards"]


def test_the_lanes_are_counted_per_place_under_auto(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """H13 (a): `auto` では起動待ちまでの段を場所ごとに数える。Mac の入口が埋まっていても AWS に
    空きがあれば AWS へ取り出す（`mac`・`aws` ではいまどおり 1 枚ずつで取り出さない）。"""
    world, step = _row_world(tmp_path, monkeypatch, _auto_yaml())
    _waiting_c3(world.rig, "h-20261102-mac-lane", None)
    step()
    assert _record(world.rig, CARD_ID)["place"] == "aws"


@pytest.mark.parametrize("place", ["mac", "aws"])
def test_a_waiting_card_still_holds_back_the_fixed_places(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    world, step = _row_world(tmp_path, monkeypatch, _place_yaml(place))
    _waiting_c3(world.rig, "h-20261102-mac-lane", None)
    step()
    assert CARD_ID not in world.rig.state()["cards"]


# --- 取り出さなかった 1 歩の理由の知らせ（人間の決定 2026-12-13。D40 §3.1.3 の行 5〜8） ----------


def _held(notes: tuple[str, ...]) -> list[str]:
    return [note for note in notes if note.startswith("取り出しを待つ")]


@pytest.mark.parametrize(
    ("row", "reason"),
    [(5, "aws_lane_busy"), (6, "mac_full"), (7, "mac_lane_busy"), (8, "unreachable")],
)
def test_a_held_intake_is_noted_once_until_its_reason_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, row: int, reason: str
) -> None:
    world, step = _row_world(tmp_path, monkeypatch, _auto_yaml())
    _set_row(row, world.rig, world)
    first = _held(step())
    assert len(first) == 1 and f"理由 {reason}" in first[0], first
    assert _held(step()) == []  # 同じ理由が続く間は書かない
    assert CARD_ID not in world.rig.state()["cards"]


def test_the_held_note_follows_changes_and_clears_when_the_queue_empties(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, step = _row_world(tmp_path, monkeypatch, _auto_yaml())
    rig = world.rig
    _set_row(7, rig, world)  # Mac の入口に起動待ちのカード
    assert ["理由 mac_lane_busy" in note for note in _held(step())] == [True]
    world.client.fail("list_objects_v2", times=1)  # 1 歩だけ届かない
    assert ["理由 unreachable" in note for note in _held(step())] == [True]
    assert ["理由 mac_lane_busy" in note for note in _held(step())] == [True]  # 変わった
    hold = rig.paths.cloud_dir / "intake_hold.json"
    assert hold.is_file()
    # 待つカードが無くなった 1 歩で前の理由を消す。
    rig.world.put_on_main({QUEUE: None})
    assert _held(step()) == [] and not hold.exists()
    # また待つカードが来れば、同じ理由でももう一度 1 行書く。
    rig.world.put_on_main({QUEUE: RAW})
    assert ["理由 mac_lane_busy" in note for note in _held(step())] == [True]


def test_the_held_note_clears_when_a_card_is_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, step = _row_world(tmp_path, monkeypatch, _auto_yaml())
    world.client.fail("list_objects_v2", times=1)
    assert len(_held(step())) == 1
    hold = world.rig.paths.cloud_dir / "intake_hold.json"
    assert hold.is_file()
    assert _held(step()) == []
    assert CARD_ID in world.rig.state()["cards"] and not hold.exists()


@pytest.mark.parametrize("place", ["mac", "aws"])
def test_the_fixed_places_add_no_held_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    """`place: mac`・`aws` では知らせを足さない（いまの動きのまま）。"""
    world, step = _row_world(tmp_path, monkeypatch, _place_yaml(place))
    _three_aws_cards(world.rig)
    _mac_card_for_review(world.rig, "h-20261104-mac-a")
    _mac_card_for_review(world.rig, "h-20261105-mac-b")
    open_global_reasons(world.rig, "CLOUD_BUDGET")
    world.client.fail("list_objects_v2", times=100)
    assert _held(step()) == [] and _held(step()) == []
    assert not (world.rig.paths.cloud_dir / "intake_hold.json").exists()


def test_an_unreachable_step_with_an_empty_queue_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """取り出せるカードが無い 1 歩は、届かなくても知らせを書かず、記録も残さない（PR3-8）。"""
    world, step = _row_world(tmp_path, monkeypatch, _auto_yaml())
    world.rig.world.put_on_main({QUEUE: None})
    world.client.fail("list_objects_v2", times=100)
    assert _held(step()) == [] and _held(step()) == []
    assert not (world.rig.paths.cloud_dir / "intake_hold.json").exists()
    # カードが来れば、届かない 1 歩に 1 行書く。
    world.rig.world.put_on_main({QUEUE: RAW})
    assert ["理由 unreachable" in note for note in _held(step())] == [True]


def test_a_broken_hold_file_is_read_as_no_previous_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, step = _row_world(tmp_path, monkeypatch, _auto_yaml())
    _set_row(7, world.rig, world)
    hold = world.rig.paths.cloud_dir / "intake_hold.json"
    hold.parent.mkdir(parents=True, exist_ok=True)
    hold.write_text("not json", encoding="utf-8")
    assert ["理由 mac_lane_busy" in note for note in _held(step())] == [True]
    assert json.loads(hold.read_text(encoding="utf-8"))["reason"] == "mac_lane_busy"
    assert _held(step()) == []


def test_a_hold_file_that_cannot_be_written_never_stops_the_intake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """記録を書けない（同じ名前のディレクトリがある）: 知らせを出して続ける。取り出しの段を
    落とさず、全体も止めず、Mac にも倒さない。待つ理由が無くなれば、いつもどおり取り出す。"""
    world, step = _row_world(tmp_path, monkeypatch, _auto_yaml())
    rig = world.rig
    _set_row(7, rig, world)
    hold = rig.paths.cloud_dir / "intake_hold.json"
    hold.mkdir(parents=True)
    notes = step()
    assert ["理由 mac_lane_busy" in note for note in _held(notes)] == [True]
    assert any(note.startswith("記録（intake_hold.json。") for note in notes)
    assert not any("ツールの失敗" in note for note in notes)
    assert CARD_ID not in rig.state()["cards"] and world.global_reasons() == []
    # 待つ理由が無くなった（Mac の入口のカードを外し、AWS に空きを戻した）: 取り出す。
    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    state.cards = []
    store.save_global(state)
    step()
    assert _record(rig, CARD_ID)["place"] == "aws"
    assert hold.is_dir()  # ディレクトリは消さない（ファイルだけを消す）


@pytest.mark.parametrize("place", ["mac", "aws"])
def test_the_fixed_places_never_touch_the_hold_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    """`place: mac`・`aws` では記録の読み・書き・消しを一切しない（取り出せた 1 歩・待つカードが
    無い 1 歩でも）。この PR だけを merge したときに、新しいファイル操作をしない。"""

    def refuse(self: Runner, ctx: Any, reason: str | None) -> None:
        raise AssertionError("控えに触った")

    monkeypatch.setattr(Runner, "_intake_held", refuse)
    world, step = _row_world(tmp_path, monkeypatch, _place_yaml(place))
    step()  # 取り出せた 1 歩
    assert CARD_ID in world.rig.state()["cards"]
    world.rig.world.put_on_main({QUEUE: None})
    step()  # 待つカードが無い 1 歩
    assert not (world.rig.paths.cloud_dir / "intake_hold.json").exists()


# --- place: mac・aws は判定を呼ばない（D40 §3.1.3 の行 10・11、仮置き 13） ----------------------


@pytest.mark.parametrize("place", ["mac", "aws"])
def test_the_fixed_places_never_call_the_judgement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    def refuse(*args: object) -> None:
        raise AssertionError("判定を呼んだ")

    monkeypatch.setattr(runner_module, "decide_place", refuse)
    world, step = _row_world(tmp_path, monkeypatch, _place_yaml(place))
    world.client.fail("list_objects_v2", times=100)  # 届かなくても、いまどおり取り出す
    step()
    assert PlaceStore(world.rig.paths.cloud_dir).place_of(CARD_ID) == place


def test_place_aws_still_waits_out_the_budget_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """実装 PR 2 の「`place: aws` で予算の止まりがあれば取り出さない」はそのまま。"""
    world, step = _row_world(tmp_path, monkeypatch, _place_yaml("aws"))
    open_global_reasons(world.rig, "CLOUD_BUDGET")
    step()
    assert world.rig.state()["cards"] == []


def test_a_fixed_record_is_never_rewritten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """固定した後は変えない（状態を保存する前に止まって取り出し直しても、前の記録のまま）。"""
    world, step = _row_world(tmp_path, monkeypatch, _auto_yaml())
    PlaceStore(world.rig.paths.cloud_dir).fix(CARD_ID, "mac", "2026-11-01T00:00:00Z")
    step()
    record = _record(world.rig, CARD_ID)
    assert record == {"card_id": CARD_ID, "place": "mac", "fixed_at": "2026-11-01T00:00:00Z"}
    event = _taken_events(world.rig)[-1]
    assert (event["place"], event["reason"]) == ("mac", "fixed")


# --- 場所の記録（D40 §3.1.4、仮置き 4） ------------------------------------------------------


def test_the_place_record_keeps_todays_shape_and_reads_added_items(tmp_path: Path) -> None:
    store = PlaceStore(tmp_path)
    folder = tmp_path / "places"
    folder.mkdir()
    (folder / "h-old.json").write_text(
        '{"card_id": "h-old", "place": "aws", "fixed_at": "2026-12-01T00:00:00Z"}',
        encoding="utf-8",
    )
    assert store.place_of("h-old") == "aws" and store.rule_of("h-old") is None
    # 知らない項目が足されても（実装 PR 4 の印など）、読み手は `place` だけを読む。
    (folder / "h-new.json").write_text(
        json.dumps(
            {
                "card_id": "h-new",
                "place": "mac",
                "fixed_at": "2026-12-01T00:00:00Z",
                "rule": "aws_first",
                "mirror": True,
            }
        ),
        encoding="utf-8",
    )
    assert store.place_of("h-new") == "mac" and store.rule_of("h-new") == "aws_first"
    assert store.place_of("h-none") == "mac" and store.record("h-none") is None
    store.fix("h-add", "mac", "2026-12-01T00:00:00Z", {"rule": "aws_first", "reason": "machines"})
    store.fix("h-add", "aws", "2026-12-02T00:00:00Z", {"rule": "other"})  # 既にあれば変えない
    assert store.record("h-add") == {
        "card_id": "h-add",
        "place": "mac",
        "fixed_at": "2026-12-01T00:00:00Z",
        "rule": "aws_first",
        "reason": "machines",
    }
    with pytest.raises(ValueError):
        store.fix("h-bad", "mac", "2026-12-01T00:00:00Z", {"place": "aws"})
    (folder / "h-broken.json").write_text("[1]", encoding="utf-8")
    with pytest.raises(ToolFailure):
        store.place_of("h-broken")


# --- Mac の起動の前のデータの検査（D40 §3.6、仮置き 5） --------------------------------------


def _mac_card_launching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compute: bytes
) -> tuple[AwsWorld, Callable[..., tuple[str, ...]], list[str]]:
    """Mac に固定したカードを、起動を試みる 1 歩まで進める（`auto` は予算に空きの無い月で Mac
    へ）。起動待ち（C3）に入った 1 歩の起動の順で、もう起動を試みる。その 1 歩までの知らせを
    返す。"""
    world = _aws_world(tmp_path)
    _spend_a_lot(world.rig)
    step = _assembled(world, monkeypatch, compute)
    notes: list[str] = []
    for _ in range(4):
        notes += step()
        if CARD_ID in world.rig.state()["cards"] and world.phase() in {"C3", "C4"}:
            break
    assert PlaceStore(world.rig.paths.cloud_dir).place_of(CARD_ID) == "mac"
    return world, step, notes


def test_an_auto_mac_card_without_local_data_stops_with_a_clear_tool_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, step, notes = _mac_card_launching(tmp_path, monkeypatch, _auto_yaml())
    assert any("Mac にデータが無い" in note for note in notes)
    assert world.phase() == "C3" and not world.rig.wrapper.launched  # 1 回目はやり直し
    step()
    assert world.phase() == "C13" and world.reasons() == ["TOOL_FAILURE"]
    assert not world.rig.wrapper.launched
    body = world.rig.world.issue_for("TOOL_FAILURE").body
    assert f"カード {CARD_ID}・場所 Mac・" in body
    assert "Mac にデータが無い（版 1: snapshot " in body  # 原因の分かる文（識別子だけ）


def test_an_auto_mac_card_with_local_data_launches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, step, _ = _mac_card_launching(tmp_path, monkeypatch, _auto_yaml())
    assert world.phase() == "C3"
    _snapshots_for(world.rig, CARD_ID, 1)
    step()
    assert world.phase() == "C4" and world.rig.wrapper.launched


def test_a_place_mac_card_is_not_checked_for_local_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`place: mac` で固定したカードには当てない（いまの動き。仮置き 13 の範囲を守る）。手元に
    データが無くても、起動待ちに入った 1 歩でいまどおり起動する。"""
    world, _, notes = _mac_card_launching(tmp_path, monkeypatch, _place_yaml("mac"))
    assert world.phase() == "C4" and world.rig.wrapper.launched
    assert not any("Mac にデータ" in note for note in notes)


def _auto_mac_card(tmp_path: Path, phase: str, **fields: Any) -> AwsWorld:
    """`auto` の振り分けで Mac に固定したカード（場所の記録に決まりの名前がある）を `phase` に
    置く（実験設定は人工の `EXPERIMENT_CONFIG`。版 1・2 とも同じ snapshot とスワップの値の版）。"""
    world = _aws_world(tmp_path)
    _inject(world.rig, phase, **fields)
    world.rig.world.put_on_main(
        {experiment_path(EXPERIMENT, version): EXPERIMENT_CONFIG for version in (1, 2)}
    )
    PlaceStore(world.rig.paths.cloud_dir).fix(
        CARD_ID, "mac", "2026-11-20T00:00:00Z", {"rule": RULE_AWS_FIRST, "reason": "machines"}
    )
    return world


#: `EXPERIMENT_CONFIG` が指す snapshot とスワップの値の版（人工の識別子）。
CONFIG_SNAPSHOTS = {"1" * 64, "2" * 64}
CONFIG_SWAPS = {"3" * 64}


@pytest.mark.parametrize(
    ("phase", "fields", "kind"),
    [
        ("C7", {"checks": {"repro_wanted": True}, "repro": None}, "reproduce"),
        ("C10", {"reservations": ["review"], "checks": {"gate_passed": True}}, "review"),
    ],
    ids=["reproduce", "review"],
)
@pytest.mark.parametrize("with_data", [False, True], ids=["no-data", "data"])
def test_reproductions_and_reviews_of_an_auto_mac_card_check_the_local_data(
    tmp_path: Path, phase: str, fields: dict[str, Any], kind: str, with_data: bool
) -> None:
    """元の実験の再現（版 1）と審査（いまの版）の Mac の起動の前にも、同じ検査を当てる。"""
    world = _auto_mac_card(tmp_path, phase, **fields)
    if with_data:
        _place_local_data(
            world.rig.paths.snapshots, CONFIG_SNAPSHOTS, CONFIG_SWAPS, series=("GBPUSD_1h_bid",)
        )
    notes = world.rig.step()
    launched = any(key.startswith(f"{kind}:") for key in world.rig.procs.spawned)
    assert launched is with_data
    assert any("Mac にデータが無い" in note for note in notes) is not with_data
    assert not world.machines.launched


@pytest.mark.parametrize(
    "case",
    ["ok", "no-manifest", "no-series", "series-without-research", "no-table", "no-swap"],
)
def test_the_local_data_check_looks_at_names_only(tmp_path: Path, case: str) -> None:
    """D40 §5.1 の 1・2: snapshot は `manifest.json` と、どの系列にも研究期間の区分のディレクトリ。
    スワップの値の版は `manifest.json` と研究期間の表。名前だけで見る（人工のディレクトリ）。"""
    snapshots = tmp_path / "data" / "snapshots"
    tables = tmp_path / "data" / "swap_tables"
    _place_local_data(snapshots, {"a" * 64}, {"b" * 64}, series=("GBPUSD_1h_bid", "USDJPY_1h_bid"))
    snapshot = snapshots / ("a" * 64)
    if case == "no-manifest":
        (snapshot / "manifest.json").unlink()
    elif case == "no-series":
        for item in snapshot.iterdir():
            if item.is_dir():
                (item / "RESEARCH_HISTORY").rmdir()
                item.rmdir()
    elif case == "series-without-research":
        (snapshot / "USDJPY_1h_bid" / "RESEARCH_HISTORY").rmdir()
        (snapshot / "USDJPY_1h_bid" / "LEGACY_HOLDOUT").mkdir()
    elif case == "no-table":
        (tables / ("b" * 64) / "table.csv").unlink()
    elif case == "no-swap":
        for item in (tables / ("b" * 64)).iterdir():
            item.unlink()
        (tables / ("b" * 64)).rmdir()
    inputs = runner_module._Inputs(("a" * 64,), ("b" * 64,), ())
    missing = runner_module._local_data_missing(snapshots, inputs)
    if case == "ok":
        assert missing == []
    elif case in {"no-table", "no-swap"}:
        assert missing == [f"スワップの値の版 {'b' * 64}"]
    else:
        assert missing == [f"snapshot {'a' * 64}（研究期間の区分 RESEARCH_HISTORY を含む）"]


def test_the_local_data_check_does_not_need_the_sealed_disk_image(tmp_path: Path) -> None:
    """2024 年以降の区分と、値の版の封印の部分が、閉じたイメージを指すリンクでも、研究期間のデータが
    そろっていれば「無い」と数えない（D71 第3.12節の 3、第9節の 10）。"""
    snapshots = tmp_path / "data" / "snapshots"
    _place_local_data(snapshots, {"a" * 64}, {"b" * 64}, series=("GBPUSD_1h_bid",))
    closed = tmp_path / "closed"
    for place in (
        snapshots / ("a" * 64) / "GBPUSD_1h_bid" / "LEGACY_HOLDOUT",
        tmp_path / "data" / "swap_tables" / ("b" * 64) / "sealed",
    ):
        place.symlink_to(closed / place.name, target_is_directory=True)
        assert not place.exists()
    inputs = runner_module._Inputs(("a" * 64,), ("b" * 64,), ())
    assert runner_module._local_data_missing(snapshots, inputs) == []


# --- 表示（D40 §3.5、仮置き 6） --------------------------------------------------------------


def test_status_shows_the_place_of_each_card(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = make_rig(tmp_path)
    _put_card(rig, "h-20261101-on-aws", "C13", "aws")
    _put_card(rig, "h-20261102-on-mac", "C14", None)
    _put_card(rig, "h-20261103-broken", "C14", None)
    broken = rig.paths.cloud_dir / "places" / "h-20261103-broken.json"
    broken.write_text("not json", encoding="utf-8")
    assert cli._status(rig.world.repo) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "- h-20261101-on-aws: C13 版 1 場所 AWS（未解除の理由: RUN_FAILED）" in lines
    assert "- h-20261102-on-mac: C14 版 1 場所 Mac（未解除の理由: なし）" in lines
    assert "- h-20261103-broken: C14 版 1 場所 不明（未解除の理由: なし）" in lines


def test_the_weekly_line_shows_the_places_of_the_taken_cards() -> None:
    quiet = weekly_body(start="a", end="b", counts=WeeklyCounts(taken_human=2))
    assert "カード: 取り出した 2（人間 2・AI 0）、" in quiet
    placed = weekly_body(
        start="a",
        end="b",
        counts=WeeklyCounts(taken_human=2, taken_ai=1, taken_places={"aws": 1, "mac": 1}),
    )
    assert "カード: 取り出した 3（人間 2・AI 1／場所 Mac 1・AWS 1・記録なし 1）、" in placed


def test_the_weekly_summary_counts_the_places_from_the_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, step = _row_world(tmp_path, monkeypatch, _auto_yaml())
    rig = world.rig
    step()  # AWS に固定
    rig.clock.advance(days=7)
    step()
    bodies = [
        comment.body
        for issue in rig.world.issues.values()
        if issue.label == "runner-weekly"
        for comment in issue.comments
    ]
    assert any("（人間 1・AI 0／場所 Mac 0・AWS 1）" in body for body in bodies)
