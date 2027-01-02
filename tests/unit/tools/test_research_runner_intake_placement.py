"""取り出したカードの実行の場所（D37 §5.7、D71 §3.1）と、起動の前のデータの検査（D40 §3.6）の
テスト。

- 取り出したカードは、いつも `mac` に固定する。設定の形が違えば取り出さない（`mac` に倒さない）。
- 場所の記録に足された過去の項目（監査の記録・写しの印）があっても、読み手は読み飛ばす。
- 場所を自動で選んで Mac に固定した過去のカードは、起動の前に手元のデータの有無を見る。
- 表示（D40 §3.5）: `status` のカードの行・週の要約・`card_taken`。

データはすべて人工。
"""

from __future__ import annotations

import json
import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.fixtures.place_records import add_to_place
from tests.fixtures.research_runner import (
    CARD_ID,
    EXPERIMENT,
    QUEUE,
    RAW,
    Rig,
    _inject,
    make_rig,
)
from tools.ops.hypothesis_cards.generate import experiment_path
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import cli
from tools.ops.research_runner import runner as runner_module
from tools.ops.research_runner.compute import COMPUTE_PATH, PlaceStore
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

#: 実験設定の人工の中身（起動の前の検査が読む項目だけ）。
EXPERIMENT_CONFIG = (
    b"snapshots: {standard: '" + b"1" * 64 + b"', candidate: '" + b"2" * 64 + b"'}\n"
    b"swap_table: {version_id: '" + b"3" * 64 + b"'}\n"
)
#: 場所を自動で選んで Mac に固定した過去のカードの、監査の項目。
AUTO_MAC = {"rule": "aws_first", "reason": "machines"}


def _record(rig: Rig, card_id: str) -> dict[str, Any]:
    data = PlaceStore(rig.paths.cloud_dir).record(card_id)
    assert data is not None, f"{card_id} の場所の記録が無い"
    return data


def _taken_events(rig: Rig) -> list[dict[str, Any]]:
    path = rig.paths.events_path
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return [item for item in map(json.loads, lines) if item["kind"] == "card_taken"]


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


# --- 取り出し ------------------------------------------------------------------------------


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    """仮説カードキューに 1 枚ある世界。"""
    made = make_rig(tmp_path)
    made.world.put_on_main({QUEUE: RAW})
    return made


def test_a_taken_card_is_fixed_to_the_mac(rig: Rig) -> None:
    rig.step()
    record = _record(rig, CARD_ID)
    assert set(record) == {"card_id", "place", "fixed_at"} and record["place"] == "mac"
    event = _taken_events(rig)[-1]
    assert (event["place"], event["reason"]) == ("mac", "fixed")


def test_a_broken_setting_never_falls_back_to_the_mac(rig: Rig) -> None:
    """形が違う設定では取り出さない（ツールの失敗。`mac` に倒さない。D37 §5.8.1 の 1）。"""
    rig.world.put_on_main({COMPUTE_PATH: b"schema_version: 1\nplace: auto\n"})
    notes = rig.step()
    assert any("ツールの失敗" in note and COMPUTE_PATH in note for note in notes)
    assert rig.state()["cards"] == []
    assert not (rig.paths.cloud_dir / "places").exists()
    assert not rig.wrapper.launched


def test_a_broken_setting_while_a_card_waits_is_quiet(rig: Rig) -> None:
    """起動待ちのカードがある間は、設定を読まずに（読めなくても）黙って取り出さない。"""
    _waiting_c3(rig, "h-20261102-mac-lane", None)
    rig.world.put_on_main({COMPUTE_PATH: b"place: [broken\n"})
    notes = rig.step()
    assert not any("compute.yaml" in note for note in notes)
    assert CARD_ID not in rig.state()["cards"]


def test_a_waiting_card_holds_back_the_intake(rig: Rig) -> None:
    _waiting_c3(rig, "h-20261102-mac-lane", None)
    rig.step()
    assert CARD_ID not in rig.state()["cards"]


def test_a_fixed_record_is_never_rewritten(rig: Rig) -> None:
    """固定した後は変えない（状態を保存する前に止まって取り出し直しても、前の記録のまま）。"""
    places = PlaceStore(rig.paths.cloud_dir)
    places.fix(CARD_ID, "mac", "2026-11-01T00:00:00Z")
    add_to_place(places, CARD_ID, **AUTO_MAC)
    before = _record(rig, CARD_ID)
    rig.step()
    assert _record(rig, CARD_ID) == before
    event = _taken_events(rig)[-1]
    assert (event["place"], event["reason"]) == ("mac", "machines")


# --- 場所の記録 ---------------------------------------------------------------------------


def test_the_place_record_is_read_with_and_without_old_items(tmp_path: Path) -> None:
    store = PlaceStore(tmp_path)
    folder = tmp_path / "places"
    folder.mkdir()
    (folder / "h-old.json").write_text(
        '{"card_id": "h-old", "place": "aws", "fixed_at": "2026-12-01T00:00:00Z"}',
        encoding="utf-8",
    )
    assert store.place_of("h-old") == "aws" and store.rule_of("h-old") is None
    # 知らない項目が足されていても、読み手は `place` だけを読む。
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
    (folder / "h-broken.json").write_text("[1]", encoding="utf-8")
    with pytest.raises(ToolFailure):
        store.place_of("h-broken")


# --- 起動の前のデータの検査（D40 §3.6、仮置き 5） ------------------------------------------------


def _launching(rig: Rig, *, auto: bool) -> list[str]:
    """Mac に固定したカードを、起動を試みる 1 歩まで進め、その 1 歩までの知らせを返す（`auto` は
    場所を自動で選んで固定した過去のカードの記録を、先に置く）。"""
    if auto:
        add_to_place(PlaceStore(rig.paths.cloud_dir), CARD_ID, **AUTO_MAC)
    notes: list[str] = []
    for _ in range(4):
        notes += rig.step()
        if CARD_ID in rig.state()["cards"] and rig.card(CARD_ID)["phase"] in {"C3", "C4"}:
            break
    return notes


def test_an_old_auto_card_without_local_data_stops_with_a_clear_tool_failure(rig: Rig) -> None:
    notes = _launching(rig, auto=True)
    assert any("Mac にデータが無い" in note for note in notes)
    assert rig.card(CARD_ID)["phase"] == "C3" and not rig.wrapper.launched  # 1 回目はやり直し
    rig.step()
    card = rig.card(CARD_ID)
    assert card["phase"] == "C13" and [r["reason"] for r in card["reasons"]] == ["TOOL_FAILURE"]
    assert not rig.wrapper.launched
    body = rig.world.issue_for("TOOL_FAILURE").body
    assert f"カード {CARD_ID}・場所 Mac・" in body
    assert "Mac にデータが無い（版 1: snapshot " in body  # 原因の分かる文（識別子だけ）


def test_an_old_auto_card_with_local_data_launches(rig: Rig) -> None:
    _launching(rig, auto=True)
    assert rig.card(CARD_ID)["phase"] == "C3"
    _snapshots_for(rig, CARD_ID, 1)
    rig.step()
    assert rig.card(CARD_ID)["phase"] == "C4" and rig.wrapper.launched


def test_a_card_fixed_by_the_setting_is_not_checked_for_local_data(rig: Rig) -> None:
    """`place: mac` で固定したカードには当てない。"""
    notes = _launching(rig, auto=False)
    assert rig.card(CARD_ID)["phase"] == "C4" and rig.wrapper.launched
    assert not any("Mac にデータ" in note for note in notes)


def _auto_mac_card(tmp_path: Path, phase: str, **fields: Any) -> Rig:
    """場所を自動で選んで Mac に固定した過去のカードを `phase` に置く（実験設定は人工の
    `EXPERIMENT_CONFIG`。版 1・2 とも同じ snapshot とスワップの値の版）。"""
    rig = make_rig(tmp_path)
    _inject(rig, phase, **fields)
    rig.world.put_on_main(
        {experiment_path(EXPERIMENT, version): EXPERIMENT_CONFIG for version in (1, 2)}
    )
    add_to_place(PlaceStore(rig.paths.cloud_dir), CARD_ID, **AUTO_MAC)
    return rig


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
    """元の実験の再現（版 1）と審査（いまの版）の起動の前にも、同じ検査を当てる。"""
    rig = _auto_mac_card(tmp_path, phase, **fields)
    if with_data:
        _place_local_data(
            rig.paths.snapshots, CONFIG_SNAPSHOTS, CONFIG_SWAPS, series=("GBPUSD_1h_bid",)
        )
    notes = rig.step()
    launched = any(key.startswith(f"{kind}:") for key in rig.procs.spawned)
    assert launched is with_data
    assert any("Mac にデータが無い" in note for note in notes) is not with_data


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


def test_the_weekly_summary_counts_the_places_from_the_events(rig: Rig) -> None:
    """過去の週の出来事に AWS の取り出しがあれば、場所ごとの数に出す。"""
    rig.step()
    at = format_time(rig.clock.now())
    old = {"at": at, "kind": "card_taken", "card": "h-old", "mouth": "human", "place": "aws"}
    with rig.paths.events_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(old) + "\n")
    rig.clock.advance(days=7)
    rig.step()
    bodies = [
        comment.body
        for issue in rig.world.issues.values()
        if issue.label == "runner-weekly"
        for comment in issue.comments
    ]
    assert any("（人間 2・AI 0／場所 Mac 1・AWS 1）" in body for body in bodies)
    assert not any("S3" in body or "AWS: " in body for body in bodies)
