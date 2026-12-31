"""D47 実装 PR 3: 種類ごとの数と直近の並び・発想役の起動の文・週の要約・書けない種類の記録。

各テストは D47 の文と 1 対 1 に対応する（テストの名前の上の注に節を書く）。
カード・記録はすべて人工で、
値は架空。成績は扱わない。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.fixtures.hypothesis_cards import card_bytes, card_data, with_rationale
from tests.fixtures.research_runner import FakeGit, Rig, make_rig
from tools.ops.hypothesis_cards.card import IDEA_KINDS
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.ideas import (
    DISCARD_CHECK_FAILED,
    DISCARD_OVER_CAPACITY,
    RECENT_LIMIT,
    UNWRITABLE_DIR,
    UnwritableRecord,
    ai_kind_cards,
    ideas_of,
    kind_counts,
    kinds_for_launch,
    kinds_prompt,
    parse_unwritable,
    read_unwritable_records,
    recent_kinds,
    write_unwritable_record,
)
from tools.ops.research_runner.ports import IdeatorOutput, WorkerRequest
from tools.ops.research_runner.texts import WeeklyCounts, weekly_body
from tools.ops.research_runner.workers import worker_prompt

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

ZERO = dict.fromkeys(IDEA_KINDS, 0)
LEDGER_PATH = ("ledger/trial_ledger.jsonl",)


def _ai(
    title: str,
    *,
    kind: str = "TREND_FOLLOWING",
    symbol: str = "AUDUSD",
    idea_id: str | None = None,
    created_at: str = "2026-11-20T03:00:00Z",
) -> dict[str, Any]:
    data = with_rationale(
        card_data(mouth="ai", title=title, symbol=symbol, created_at=created_at), kind=kind
    )
    if idea_id is not None:
        data["idea_id"] = idea_id
    return data


def _path(place: str, data: dict[str, Any]) -> str:
    return f"research/hypotheses/{place}/{data['id']}.yaml"


def _put(rig: Rig, place: str, *cards: dict[str, Any]) -> None:
    """カードを main に置く（1 回の put が 1 つのコミット。初めて現れた時刻はいまの時計）。"""
    rig.world.put_on_main({_path(place, data): card_bytes(data) for data in cards})


def _main_view(rig: Rig) -> Any:
    return rig.world.view(rig.world.main)


def _events(rig: Rig, kind: str) -> list[dict[str, Any]]:
    path = rig.paths.events_path
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [item for item in map(json.loads, lines) if item.get("kind") == kind]


def _unwritable(*entries: tuple[str, str], version: object = 1) -> bytes:
    data = {
        "schema_version": version,
        "kinds": [{"idea_kind": kind, "missing": text} for kind, text in entries],
    }
    return yaml.safe_dump(data, allow_unicode=True).encode()


# --- 数え方（D47 §5.3 の 1、決定 D47-P5・D47-P11） ---


def test_only_ai_cards_with_a_kind_are_counted(tmp_path: Path) -> None:
    """§5.3 の 1: 人間の口のカードは数えない。種類の札の無い古いカード（版 1）は飛ばす。"""
    rig = make_rig(tmp_path)
    human = with_rationale(card_data(title="human-card"), kind="MEAN_REVERSION")
    old_ai = card_data(mouth="ai", title="old-ai-card", symbol="EURUSD")  # 版 1（札なし）
    _put(rig, "queue", human, old_ai, _ai("ai-card"))
    cards = ai_kind_cards(_main_view(rig))
    assert [card.card_id for card in cards] == ["a-20261120-ai-card"]
    assert kind_counts(ideas_of(cards)) == {**ZERO, "TREND_FOLLOWING": 1}


def test_all_three_places_are_counted_and_outcome_files_are_not_cards(tmp_path: Path) -> None:
    """§5.3 の 1: 仮説カードキュー・取り出し済み・終わりのすべて（終わり方は問わない）。"""
    rig = make_rig(tmp_path)
    queued = _ai("queued", kind="TREND_FOLLOWING")
    taken = _ai("taken", kind="MEAN_REVERSION", symbol="EURUSD")
    done = _ai("done", kind="VOLATILITY_EXPANSION", symbol="USDJPY")
    _put(rig, "queue", queued)
    _put(rig, "taken", taken)
    _put(rig, "done", done)
    rig.world.put_on_main(
        {f"research/hypotheses/done/{done['id']}.outcome.yaml": b"schema_version: 1\n"}
    )
    counts = kind_counts(ideas_of(ai_kind_cards(_main_view(rig))))
    assert counts == {
        **ZERO,
        "TREND_FOLLOWING": 1,
        "MEAN_REVERSION": 1,
        "VOLATILITY_EXPANSION": 1,
    }


def test_siblings_count_as_one_idea(tmp_path: Path) -> None:
    """§5.3 の 1: 兄弟のカード（同じ発想の識別子）は発想ごとに 1 つと数える。"""
    rig = make_rig(tmp_path)
    first = _ai("way-one", kind="CARRY", idea_id="idea-one")
    second = _ai("way-two", kind="CARRY", symbol="EURUSD", idea_id="idea-one")
    alone = _ai("alone", kind="CARRY", symbol="USDJPY")
    _put(rig, "queue", first, second, alone)
    ideas = ideas_of(ai_kind_cards(_main_view(rig)))
    assert len(ideas) == 2
    assert kind_counts(ideas)["CARRY"] == 2


def test_an_unreadable_card_is_skipped(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    rig.world.put_on_main({"research/hypotheses/queue/a-20261120-broken.yaml": b": : :\n"})
    _put(rig, "queue", _ai("fine"))
    assert [card.card_id for card in ai_kind_cards(_main_view(rig))] == ["a-20261120-fine"]


# --- 並び（§5.3 の 2） ---


def test_the_order_is_first_seen_on_main_then_the_identifier(tmp_path: Path) -> None:
    """§5.3 の 2: main に初めて現れた順（同じなら識別子の辞書順）。取り出し済み・終わりに移った
    カードも、初めて現れた時刻のまま（保存先の移動で並びが変わらない）。"""
    rig = make_rig(tmp_path)
    early = _ai("zz-early", kind="MEAN_REVERSION")
    _put(rig, "queue", early)
    rig.clock.advance(hours=1)
    same_b = _ai("bb-same", kind="CARRY", symbol="EURUSD")
    same_a = _ai("aa-same", kind="SESSION", symbol="USDJPY")
    _put(rig, "queue", same_b, same_a)
    rig.clock.advance(hours=1)
    # 早いカードが終わりに移る（初めて現れた時刻は仮説カードキューに入った時刻のまま）。
    rig.world.put_on_main({_path("queue", early): None, _path("done", early): card_bytes(early)})
    view = _main_view(rig)
    ideas = ideas_of(ai_kind_cards(view))
    times = FakeGit(rig.world).card_first_seen(rig.world.main, [i.cards[0] for i in ideas])
    assert recent_kinds(ideas, times) == ("MEAN_REVERSION", "SESSION", "CARRY")


def test_the_recent_list_is_oldest_first_and_capped(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    kinds = list(IDEA_KINDS) + ["TREND_FOLLOWING"]
    for index, kind in enumerate(kinds):
        _put(rig, "queue", _ai(f"card-{index}", kind=kind, symbol="AUDUSD"))
        rig.clock.advance(minutes=5)
    ideas = ideas_of(ai_kind_cards(_main_view(rig)))
    times = FakeGit(rig.world).card_first_seen(rig.world.main, [i.cards[0] for i in ideas])
    assert recent_kinds(ideas, times) == tuple(kinds[-RECENT_LIMIT:])


def test_a_sibling_idea_takes_the_place_of_its_earliest_card(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    _put(rig, "queue", _ai("first", kind="CARRY", idea_id="idea-x"))
    rig.clock.advance(minutes=5)
    _put(rig, "queue", _ai("middle", kind="SESSION", symbol="EURUSD"))
    rig.clock.advance(minutes=5)
    _put(rig, "queue", _ai("later", kind="CARRY", symbol="USDJPY", idea_id="idea-x"))
    ideas = ideas_of(ai_kind_cards(_main_view(rig)))
    times = FakeGit(rig.world).card_first_seen(
        rig.world.main, [card for idea in ideas for card in idea.cards]
    )
    assert recent_kinds(ideas, times) == ("CARRY", "SESSION")


# --- 起動の文（§5.3 の 3 の (a)・§5.3 の 4、決定 D47-5） ---


def test_the_prompt_has_counts_names_and_the_recent_order_only() -> None:
    text = kinds_prompt({**ZERO, "TREND_FOLLOWING": 2}, ("TREND_FOLLOWING", "TREND_FOLLOWING"))
    assert "順張り 2・逆張り 0・変動の拡大 0・時間帯 0・キャリー 0・その他 0" in text
    assert "順張り → 順張り" in text
    assert "まだ無い" in kinds_prompt(ZERO, ())
    assert "作れなかった" in kinds_prompt(ZERO, None)


def test_the_ideator_prompt_carries_the_kinds_text() -> None:
    request = WorkerRequest(
        role="ideator", attempt=1, extra={"capacity": "2", "kinds": "種類の文。"}
    )
    text = worker_prompt(request, now="2026-11-24T01:00:00Z")
    assert "capacity）: 2" in text and "種類の文。" in text
    assert text.endswith("DONE か NO_CARD の 1 語にする。")


def test_the_launch_gets_the_counts_built_from_main(tmp_path: Path) -> None:
    """§5.3 の 3 の (a): 発想役の起動の文に、種類ごとの数と直近の並び（古い順）を入れる。"""
    rig = make_rig(tmp_path)
    _put(rig, "done", _ai("old-trend", kind="TREND_FOLLOWING"))
    rig.workers.add("ideator", IdeatorOutput((), ()))
    rig.step()
    request = rig.workers.launched[-1]
    assert request.role == "ideator"
    kinds = request.extra["kinds"]
    assert "順張り 1" in kinds and "直近の発想の種類の並び（古い順。最大 5 つ）: 順張り。" in kinds
    assert worker_prompt(request, now="x").count(kinds) == 1


def test_the_counts_are_rebuilt_from_main_and_survive_a_restart(tmp_path: Path) -> None:
    """§5.3 の 4: 数と並びは毎回 main から作り直す（Voyager Research Engine の状態に数を
    持たない）。起動し直した Voyager Research Engine（作り直した `Runner`）が同じ main から作る
    文は、起動の文と同じ。"""
    rig = make_rig(tmp_path)
    _put(rig, "done", _ai("one", kind="MEAN_REVERSION"))
    rig.clock.advance(minutes=5)
    _put(rig, "done", _ai("two", kind="VOLATILITY_EXPANSION", symbol="EURUSD"))
    rig.workers.hold.add("ideator")
    rig.step()  # 起動（実行され続ける）
    launched = rig.workers.launched[-1].extra["kinds"]
    again, problem = kinds_for_launch(
        _main_view(rig), lambda cards: FakeGit(rig.world).card_first_seen(rig.world.main, cards)
    )
    assert problem is None and again == launched
    state = rig.state()
    assert state["ideator"]["running"]["extra"]["kinds"] == launched
    assert "kind_counts" not in json.dumps(state)


def test_a_missing_history_still_launches_with_the_counts(tmp_path: Path) -> None:
    """並びを作れなくても起動を止めない（表示だけ。数は出す）。"""
    rig = make_rig(tmp_path)
    _put(rig, "done", _ai("one", kind="CARRY"))

    def broken(cards: object) -> dict[str, int]:
        raise ToolFailure("履歴を読めない")

    text, problem = kinds_for_launch(_main_view(rig), broken)
    assert problem is not None and "キャリー 1" in text and "作れなかった" in text


def test_a_long_run_of_one_kind_does_not_discard_cards(tmp_path: Path) -> None:
    """決定 D47-5: 種類の札で受け取りを止めない（同じ種類が続いても捨てない）。"""
    rig = make_rig(tmp_path)
    for index in range(4):
        _put(rig, "done", _ai(f"past-{index}", kind="TREND_FOLLOWING", symbol="GBPUSD"))
        rig.clock.advance(minutes=5)
    new = (_ai("next-one"), _ai("next-two", symbol="USDJPY"))
    rig.workers.add("ideator", IdeatorOutput(tuple(map(card_bytes, new)), LEDGER_PATH))
    rig.step()
    rig.step()
    pulls = [pr for pr in rig.world.routine() if pr.branch.startswith("runner/cards-")]
    assert len(pulls) == 1
    assert all(data["id"] in pulls[0].body for data in new) and "カード 2" in pulls[0].body
    assert _events(rig, "cards_discarded")[-1]["count"] == 0


# --- 捨てた理由（§9 の週の要約の行、§11.1 の 4） ---


def test_discarded_cards_are_counted_by_reason(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    broken = card_data(mouth="ai", title="old-format", symbol="AUDJPY")  # 版 1: 検査に落ちる
    good = [
        _ai(f"good-{symbol.lower()}", symbol=symbol)
        for symbol in ("AUDUSD", "USDCHF", "USDJPY", "GBPJPY")
    ]
    output = IdeatorOutput(tuple(map(card_bytes, [broken, *good])), LEDGER_PATH)
    rig.workers.add("ideator", output)
    rig.step()
    rig.step()
    event = _events(rig, "cards_discarded")[-1]
    assert event["count"] == 2
    assert event["reasons"] == {DISCARD_CHECK_FAILED: 1, DISCARD_OVER_CAPACITY: 1}


def test_the_weekly_line_breaks_the_discards_down_by_reason() -> None:
    body = weekly_body(
        start="a",
        end="b",
        counts=WeeklyCounts(
            cards_discarded=4,
            discard_reasons={DISCARD_OVER_CAPACITY: 1, DISCARD_CHECK_FAILED: 2},
        ),
    )
    assert "捨てたカード 4（検査に落ちた 2・空きを超えた 1・理由の記録なし 1）" in body
    quiet = weekly_body(start="a", end="b", counts=WeeklyCounts())
    assert "捨てたカード 0、受け取った兄弟 0 組・0 枚、種類ごとの数" in quiet


def test_the_weekly_ideator_line_has_the_kind_counts() -> None:
    """§5.3 の 3 の (b): 週の要約の発想役の行に、種類ごとの数（件数と種類の名前だけ）を足す。"""
    body = weekly_body(
        start="a", end="b", counts=WeeklyCounts(idea_kinds={**ZERO, "MEAN_REVERSION": 3})
    )
    line = next(line for line in body.splitlines() if line.startswith("発想役: "))
    assert line.endswith(
        "、種類ごとの数（main の AI のカード。兄弟は 1 つ）順張り 0・逆張り 3・変動の拡大 0・"
        "時間帯 0・キャリー 0・その他 0"
    )
    assert "順張り 0" in weekly_body(start="a", end="b", counts=WeeklyCounts())


# --- 書けない種類（§5.4、決定 D47-P10、§11.1 の 6） ---


def test_the_unwritable_file_is_read_when_well_formed() -> None:
    kinds, problem = parse_unwritable(
        _unwritable(("SESSION", "時刻で取引を許す  条件"), ("CARRY", "金利差を読む条件"))
    )
    assert problem is None
    assert [(item.idea_kind, item.missing) for item in kinds] == [
        ("SESSION", "時刻で取引を許す 条件"),
        ("CARRY", "金利差を読む条件"),
    ]


@pytest.mark.parametrize(
    "raw",
    [
        b"not: [yaml\n",
        _unwritable(("SESSION", "時刻の条件"), version=2),
        _unwritable(("NIGHT", "夜の条件")),  # 語彙の外
        _unwritable(("SESSION", "条件"), ("SESSION", "別の条件")),  # 同じ種類が 2 つ
        _unwritable(("SESSION", "朝 9 時の後だけ")),  # 数字
        _unwritable(("SESSION", "朝 ９ 時の後だけ")),  # 全角の数字
        _unwritable(("SESSION", "   ")),  # 空
        _unwritable(("SESSION", "長" * 201)),  # 長すぎる
        b"schema_version: 1\nkinds: []\n",
        b"schema_version: 1\nkinds:\n- idea_kind: SESSION\n  missing: x\n  extra: y\n",
        b"schema_version: 1\nkinds:\n- idea_kind: SESSION\n  missing: x\nnote: y\n",
    ],
)
def test_a_malformed_unwritable_file_is_not_used(raw: bytes) -> None:
    kinds, problem = parse_unwritable(raw)
    assert kinds == () and problem is not None


def test_the_record_is_kept_per_launch_outside_version_control(tmp_path: Path) -> None:
    directory = tmp_path / "runs" / "runner" / UNWRITABLE_DIR
    kinds, _ = parse_unwritable(_unwritable(("SESSION", "時刻の条件")))
    record = UnwritableRecord("ideator-20261124T010000Z", "2026-11-24T01:10:00Z", kinds, None)
    path = write_unwritable_record(directory, record)
    assert path.name == "ideator-20261124T010000Z.json"
    start = datetime(2026, 11, 24, tzinfo=UTC)
    assert list(read_unwritable_records(directory, start, start + timedelta(days=1))) == [record]
    assert (
        list(
            read_unwritable_records(directory, start + timedelta(days=1), start + timedelta(days=2))
        )
        == []
    )


def test_the_runner_keeps_the_unwritable_kinds_and_the_week_lists_them(tmp_path: Path) -> None:
    """§5.4: Voyager Research Engine は形を検査し、版管理の外に起動ごとに残し、
    週の要約に「書けなかった種類」と足りない部品の文を出す。カードの受け取りは変わらない。"""
    rig = make_rig(tmp_path)
    card = _ai("with-note")
    raw = _unwritable(("SESSION", "時刻で取引を許す条件"))
    rig.workers.add("ideator", IdeatorOutput((card_bytes(card),), LEDGER_PATH, unwritable=raw))
    rig.step()
    rig.step()
    records = sorted((rig.paths.runner_dir / UNWRITABLE_DIR).glob("*.json"))
    assert len(records) == 1
    kept = json.loads(records[0].read_text(encoding="utf-8"))
    assert kept["kinds"] == [{"idea_kind": "SESSION", "missing": "時刻で取引を許す条件"}]
    assert kept["problem"] is None and kept["launch"].startswith("ideator-")
    pulls = [pr for pr in rig.world.routine() if pr.branch.startswith("runner/cards-")]
    assert len(pulls) == 1 and f"カード: {card['id']}" in pulls[0].body
    # 記録は版管理の外だけ（カードの PR に入らない）。
    assert all("unwritable" not in path for path in rig.world.files(pulls[0].commit))
    rig.step(minutes=7 * 24 * 60)  # 次の週の要約
    weekly = [issue for issue in rig.world.issues.values() if issue.label == "runner-weekly"]
    body = weekly[0].comments[-1].body
    # 各行の末尾に、その文を書いた発想役の起動の識別子を添える（D49 §5.5 の 1、
    # 実装 PR 2 の選択 4）。
    assert (
        "書けなかった種類: 1 件\n- 時間帯: 足りない部品 時刻で取引を許す条件"
        "（発想役の起動 ideator-20261124T010500Z）\n"
    ) in body
    assert "種類ごとの数（main の AI のカード。兄弟は 1 つ）順張り 1" in body


def test_a_malformed_unwritable_file_keeps_the_cards_and_is_counted(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    card = _ai("still-taken")
    raw = _unwritable(("SESSION", "朝 9 時の後"))
    rig.workers.add("ideator", IdeatorOutput((card_bytes(card),), LEDGER_PATH, unwritable=raw))
    rig.step()
    notes = rig.step()
    assert any("形が合わない" in note for note in notes)
    pulls = [pr for pr in rig.world.routine() if pr.branch.startswith("runner/cards-")]
    assert len(pulls) == 1
    kept = json.loads(
        next((rig.paths.runner_dir / UNWRITABLE_DIR).glob("*.json")).read_text(encoding="utf-8")
    )
    assert kept["kinds"] == [] and kept["problem"]
    rig.step(minutes=7 * 24 * 60)
    weekly = [issue for issue in rig.world.issues.values() if issue.label == "runner-weekly"]
    assert "書けなかった種類: なし（形が合わず使わなかった記録 1）" in weekly[0].comments[-1].body


def test_only_unwritable_kinds_on_an_empty_queue_still_stops_as_before(tmp_path: Path) -> None:
    """D47 §9: 止まりの理由と `QUEUE_EMPTY` の起こり方は今のまま（書けない種類だけでも止まる）。"""
    rig = make_rig(tmp_path)
    raw = _unwritable(("CARRY", "金利差を読む条件"))
    rig.workers.add("ideator", IdeatorOutput((), (), unwritable=raw))
    rig.step()
    rig.step()
    assert rig.world.issue_for("QUEUE_EMPTY")
    assert len(list((rig.paths.runner_dir / UNWRITABLE_DIR).glob("*.json"))) == 1


def test_the_weekly_unwritable_line_reads_none_without_records() -> None:
    body = weekly_body(start="a", end="b", counts=WeeklyCounts())
    assert "書けなかった種類: なし\n" in body
    assert body.rstrip().splitlines()[-1].startswith("ディスク")
