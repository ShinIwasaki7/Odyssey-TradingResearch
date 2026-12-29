"""カードの書式の版 3（理由の欄と種類の札。D47 §3・§5.1、D47 の実装 PR 1）のテスト。

- ツール（`card.parse_card`）が版 3 の両方の口を受け、理由の欄の欠け・数字・同じ文・語彙の外を
  落とす（決定 D47-P2・D47-P4）。
- 新しく足すカード（`new_card=True`。発想役のカードの受け取りと `check`）には版 3 を求め、段 1 の
  取り出し（既定）は版 1・2 をそのまま受ける（決定 D47-P3・D47-P11）。
- 関所 1 の PR の本文に種類の札と理由の欄を写す（決定 D47-1）。
- 研究の画面の「仮説」に種類の札と理由の欄を出す（版 1・2 は「理由の欄が無い」）。
- 詳しい説明の章 6 に「なぜ儲かるはずか」（種類の札と理由の欄）を出し、版 1・2 は「理由の欄が
  無い」、版 3 の AI の口の原文の欄は「AI が書いたカード」と出す（D47 §3.5・§10）。同じカードから
  同じバイト列。

カードはどれも人工（`tests/fixtures/hypothesis_cards.py`）。成績も snapshot も読まない。
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.hypothesis_cards import (
    RATIONALE,
    REPO_ROOT,
    card_bytes,
    card_data,
    with_rationale,
    with_request,
)
from tools.cards import readback
from tools.ops.hypothesis_cards import cli
from tools.ops.hypothesis_cards.card import (
    IDEA_KINDS,
    LATEST_SCHEMA_VERSION,
    RATIONALE_LABELS,
    CardFormatError,
    parse_card,
)
from tools.ops.hypothesis_cards.repo import DirView
from tools.ops.hypothesis_cards.screening import CARD_FORMAT, screen_card
from tools.ops.research_runner.texts import REASON_HEADING, card_reason_lines, fix_pull
from tools.viewer import research_viewer as rv

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
    "research/hypotheses/",
)


def _problems(data: dict[str, Any], *, new_card: bool = False) -> tuple[str, ...]:
    try:
        parse_card(card_bytes(data), new_card=new_card)
    except CardFormatError as exc:
        return exc.problems
    return ()


# --- ツールの書式の検査 ----------------------------------------------------------------------


@pytest.mark.parametrize("mouth", ["human", "ai"])
def test_version_3_cards_of_both_mouths_pass(mouth: str) -> None:
    data = with_rationale(card_data(mouth=mouth), kind="VOLATILITY_EXPANSION")
    card = parse_card(card_bytes(data), new_card=True)
    assert card.schema_version == LATEST_SCHEMA_VERSION == 3
    assert card.idea_kind == "VOLATILITY_EXPANSION"
    assert card.rationale is not None
    assert dict(card.rationale.items()) == RATIONALE
    assert (card.request is not None) is (mouth == "human")
    assert card.idea_id is None


def test_an_ai_card_may_carry_an_idea_id_but_a_human_card_may_not() -> None:
    ai = with_rationale(card_data(mouth="ai")) | {"idea_id": "g-one"}
    assert parse_card(card_bytes(ai)).idea_id == "g-one"
    assert any("idea_id" in item for item in _problems(ai | {"idea_id": "G 1"}))
    human = with_rationale(card_data()) | {"idea_id": "g-one"}
    assert any("`idea_id`: AI の口だけ" in item for item in _problems(human))


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"persistence": "流れは ２ 本の足で続く"}, "自由文 `rationale.persistence` に数字がある"),
        ({"persistence": "Ⅲ の局面で続く"}, "自由文 `rationale.persistence` に数字がある"),
        ({"falsification": "  "}, "`rationale.falsification`: 空でない文字列でない"),
        ({"falsification": 3}, "`rationale.falsification`: 空でない文字列でない"),
        (
            {"persistence": RATIONALE["counterparty"]},
            "`rationale.counterparty` と `rationale.persistence` が同じ文",
        ),
        (
            # 前後の空白（全角の空白を含む）の違いは同じ文として扱う（D47 §11.2 の PR1-4）。
            {"persistence": "  " + RATIONALE["counterparty"] + "\u3000"},
            "が同じ文",
        ),
        ({"falsification": card_data()["prediction"]}, "`prediction` と同じ文"),
        ({"falsification": card_data()["inspiration"]}, "`inspiration` と同じ文"),
        ({"counterparty": card_data()["rule"]}, "`rule` と同じ文"),
    ],
)
def test_the_rationale_checks(change: dict[str, Any], expected: str) -> None:
    rationale = {**RATIONALE, **change}
    problems = _problems(with_rationale(card_data(), rationale=rationale))
    assert any(expected in item for item in problems), problems


@pytest.mark.parametrize(
    "rationale",
    [
        {key: RATIONALE[key] for key in ("counterparty", "persistence")},
        {**RATIONALE, "extra": "足した文"},
        ["誰が損をするか"],
        "なぜ儲かるか",
    ],
    ids=["missing", "extra", "list", "string"],
)
def test_the_rationale_must_be_the_three_sentences(rationale: object) -> None:
    problems = _problems(with_rationale(card_data(), rationale=rationale))
    assert any("`rationale`: " in item for item in problems), problems


@pytest.mark.parametrize("kind", ["BREAKOUT", "trend_following", "順張り", None, 1])
def test_the_idea_kind_must_be_in_the_vocabulary(kind: object) -> None:
    problems = _problems(with_rationale(card_data(), kind=kind))  # type: ignore[arg-type]
    assert any("`idea_kind`: 語彙" in item for item in problems), problems


def test_the_vocabulary_is_the_six_kinds_of_the_design() -> None:
    """決定 D47-P4: 順張り・逆張り・変動の拡大・時間帯・キャリー・その他。"""
    assert list(IDEA_KINDS.values()) == [
        "順張り",
        "逆張り",
        "変動の拡大",
        "時間帯",
        "キャリー",
        "その他",
    ]
    assert list(RATIONALE_LABELS.values()) == [
        "誰が反対側で損をするか",
        "なぜ消えずに残るか",
        "何が起きたら仮説が誤りか",
    ]


def test_version_3_needs_both_new_items_and_request_only_for_a_human() -> None:
    no_kind = with_rationale(card_data())
    del no_kind["idea_kind"]
    assert any("必須の項目が無い（idea_kind）" in item for item in _problems(no_kind))
    no_request = with_rationale(card_data())
    del no_request["request"]
    assert any("必須の項目が無い（request）" in item for item in _problems(no_request))
    ai_request = with_rationale(card_data(mouth="ai")) | {"request": "人間の文"}
    assert any("`request`: 人間の口だけの項目" in item for item in _problems(ai_request))


@pytest.mark.parametrize("version", [1, 2])
def test_version_3_items_are_not_allowed_on_old_versions(version: int) -> None:
    data = card_data() if version == 1 else with_request(card_data())
    data["rationale"] = copy.deepcopy(RATIONALE)
    data["idea_kind"] = "TREND_FOLLOWING"
    problems = _problems(data)
    assert any("書式の版 3 の項目（版 1・2 のカードには書けない" in item for item in problems)


@pytest.mark.parametrize(
    "data",
    [card_data(), with_request(card_data()), card_data(mouth="ai")],
    ids=["v1-human", "v2-human", "v1-ai"],
)
def test_old_versions_pass_when_taken_but_fail_as_new_cards(data: dict[str, Any]) -> None:
    """決定 D47-P3・D47-P11: 版 1・2 は有効のまま。新しく足すカードには版 3 を求める。"""
    assert _problems(data) == ()
    problems = _problems(data, new_card=True)
    assert problems == (
        "`schema_version`: 新しく足すカードは版 3（理由の欄と種類の札を持つ版。D47 §3.2）",
    )


def test_screening_takes_an_old_queued_card_but_check_needs_version_3(tmp_path: Path) -> None:
    """段 1 の取り出し（既定）は古い書式のカードをそのまま検査し、カードを置く前の `check` は
    版 3 を求める（D47 §3.2・§10）。"""
    view = DirView(REPO_ROOT)
    assert screen_card(view, card_bytes(card_data())).passed
    old = screen_card(view, card_bytes(card_data()), new_card=True)
    assert old.reason == CARD_FORMAT
    assert screen_card(view, card_bytes(with_rationale(card_data())), new_card=True).passed
    queue = tmp_path / "research" / "hypotheses" / "queue"
    queue.mkdir(parents=True)
    (queue / "h-20261120-dual-ema.yaml").write_bytes(card_bytes(card_data()))
    path = "research/hypotheses/queue/h-20261120-dual-ema.yaml"
    assert cli.main(["--repo", str(tmp_path), "check", path]) == 1


# --- 関所 1 の PR の本文（決定 D47-1） --------------------------------------------------------


def test_the_gate_1_body_carries_the_kind_and_the_three_sentences() -> None:
    card = parse_card(card_bytes(with_rationale(card_data(), kind="MEAN_REVERSION")))
    lines = card_reason_lines(card)
    assert lines[0] == REASON_HEADING
    assert lines[1] == "- 案の種類: 逆張り"
    assert lines[2:] == [f"- {RATIONALE_LABELS[key]}: {text}" for key, text in RATIONALE.items()]
    text = fix_pull(
        card="h-20261120-dual-ema",
        experiment="c_h20261120_dual_ema_gbpusd",
        execution=1,
        at="2026-11-20T03:00:00Z",
        check_lines=["項目 1: PASS"],
        reason_lines=lines,
    )
    body = text.body
    assert body.index(REASON_HEADING) < body.index("固定の前の確かめの出力:")
    assert all(sentence in body for sentence in RATIONALE.values())


def test_the_gate_1_body_says_when_there_is_no_rationale() -> None:
    old = parse_card(card_bytes(card_data()))
    assert card_reason_lines(old) == [REASON_HEADING, "- 無い（書式の版 1・2 のカード）"]
    assert card_reason_lines(None)[1].startswith("- カードが読めなかった")
    multi = with_rationale(card_data(), rationale={**RATIONALE, "persistence": "一行目\n二行目"})
    assert "- なぜ消えずに残るか: 一行目 二行目" in card_reason_lines(parse_card(card_bytes(multi)))


def test_the_gate_1_body_without_reason_lines_is_unchanged() -> None:
    options: dict[str, Any] = {
        "card": "h-20261120-dual-ema",
        "experiment": "c_h20261120_dual_ema_gbpusd",
        "execution": 1,
        "at": "2026-11-20T03:00:00Z",
        "check_lines": ["項目 1: PASS"],
    }
    assert REASON_HEADING not in fix_pull(**options).body
    assert fix_pull(**options) == fix_pull(**options, reason_lines=())


# --- 研究の画面の「仮説」（D47 §3.5） --------------------------------------------------------


def _info(data: dict[str, Any] | None) -> rv.CardInfo:
    raw = None if data is None else card_bytes(data)
    rule = None if data is None else str(data["rule"])
    return rv.CardInfo(
        card_id="h-20261120-dual-ema", symbol="GBPUSD", place="queue", raw=raw, rule=rule
    )


def test_the_hypothesis_fold_shows_the_kind_and_the_rationale() -> None:
    html = rv.reason_html(_info(with_rationale(card_data(), kind="CARRY")))
    assert rv.REASON_TITLE in html
    assert "<th>案の種類</th><td>キャリー</td>" in html
    assert all(f"<th>{label}</th>" in html for label in RATIONALE_LABELS.values())
    assert rv.reason_html(_info(card_data())) == f"<p class='reason muted'>{rv.NO_REASON_TEXT}</p>"
    assert rv.reason_html(_info(None)) == ""
    assert rv.reason_html(None) == ""


def test_the_rationale_text_is_escaped() -> None:
    rationale = {**RATIONALE, "counterparty": "<b>参加者</b>が不利な値段を受け入れる"}
    html = rv.reason_html(_info(with_rationale(card_data(), rationale=rationale)))
    assert "&lt;b&gt;参加者&lt;/b&gt;" in html and "<b>参加者" not in html


# --- 詳しい説明の章 6（D47 §3.5・§10） ---------------------------------------------------


def _chapter_6(data: dict[str, Any]) -> str:
    page = readback.build(card_bytes(data)).html
    start = page.index("<section id='texts'>")
    return page[start : page.index("</section>", start)]


@pytest.mark.parametrize("mouth", ["human", "ai"])
def test_the_readback_shows_the_kind_and_the_rationale(mouth: str) -> None:
    data = with_rationale(card_data(mouth=mouth), kind="MEAN_REVERSION")
    chapter = _chapter_6(data)
    assert readback.REASON_HEADING in chapter
    assert "<th>案の種類（idea_kind）</th><td>逆張り</td>" in chapter
    for key, text in RATIONALE.items():
        assert f"<th>{RATIONALE_LABELS[key]}（rationale.{key}）</th><td>{text}</td>" in chapter
    assert readback.NO_REASON_TEXT not in chapter
    assert ("AI が書いたカード" in chapter) is (mouth == "ai")
    assert "書式の版 1 のカード" not in chapter
    assert readback.build(card_bytes(data)).html == readback.build(card_bytes(data)).html


@pytest.mark.parametrize(
    "data",
    [card_data(), with_request(card_data()), card_data(mouth="ai")],
    ids=["v1-human", "v2-human", "v1-ai"],
)
def test_the_readback_says_an_old_card_has_no_rationale(data: dict[str, Any]) -> None:
    chapter = _chapter_6(data)
    assert readback.REASON_HEADING in chapter and readback.NO_REASON_TEXT in chapter
    assert ("原文の項目が無い（書式の版 1 のカード）" in chapter) is (data["schema_version"] == 1)


@pytest.mark.parametrize(("written", "expected"), [(3.0, 3), (1.0, 1)])
def test_a_version_written_as_a_whole_float_is_read_as_that_version(
    written: float, expected: int
) -> None:
    """`schema_version: 3.0` は版 3 と同じに受け、整数の版に直す（例外で止まらない。CI の判定と
    同じ。Codex 1 巡目の指摘）。版 1 の `1.0` も今までどおり。"""
    data = with_rationale(card_data()) if expected == 3 else card_data()
    data["schema_version"] = written
    card = parse_card(card_bytes(data), new_card=expected == 3)
    assert card.schema_version == expected and type(card.schema_version) is int
    assert screen_card(DirView(REPO_ROOT), card_bytes(data), new_card=expected == 3).passed


@pytest.mark.parametrize("written", [3.5, "3", True])
def test_a_version_that_is_not_a_known_number_is_a_format_error(written: object) -> None:
    data = with_rationale(card_data())
    data["schema_version"] = written
    assert any("`schema_version`" in item for item in _problems(data))


# --- 人間の決定（D47 §11.2）を直接確かめるテスト ---------------------------------------------


@pytest.mark.parametrize("short", ["対", "対価"])
def test_a_one_or_two_character_sentence_passes(short: str) -> None:
    """PR1-3（字数の下限を置かない）: 1〜2 字の文も、空でなければ検査を通る。"""
    rationale = {**RATIONALE, "persistence": short}
    card = parse_card(card_bytes(with_rationale(card_data(), rationale=rationale)), new_card=True)
    assert card.rationale is not None and card.rationale.persistence == short


def test_sentences_differing_only_in_full_and_half_width_are_the_same() -> None:
    """PR1-4（全角と半角をそろえて比べる）: 全角と半角だけが違う同じ文は「同じ文」として止まる。"""
    rationale = {
        **RATIONALE,
        "counterparty": "ＥＵＲ を売る参加者が不利な値段を受け入れる",
        "persistence": "EUR を売る参加者が不利な値段を受け入れる",
    }
    problems = _problems(with_rationale(card_data(), rationale=rationale))
    assert "`rationale.counterparty` と `rationale.persistence` が同じ文（D47 §3.3）" in problems


def _gate_1_rig(tmp_path: Path, taken: bytes) -> Any:
    """C11（関所 1 待ち）のカードを置いた Voyager Research Engine のテスト台（`taken/` のカードの
    中身は `taken`）。"""
    from tests.fixtures.research_runner import make_rig
    from tools.ops.research_runner.state import CardState, GlobalState, StateStore, format_time

    card_id = "h-20261120-dual-ema"
    rig = make_rig(tmp_path)
    rig.world.put_on_main({f"research/hypotheses/taken/{card_id}.yaml": taken})
    store = StateStore(rig.paths.state_dir)
    store.save_card(
        CardState(
            card_id=card_id,
            mouth="human",
            phase="C11",
            taken_at=format_time(rig.clock.now()),
            symbol="GBPUSD",
            experiment="c_h20261120_dual_ema_gbpusd",
            version=2,
            executions={"2": {"experiment_id": "a" * 64, "execution": 1}},
            repro="MATCH",
        )
    )
    store.save_global(GlobalState(boot_id="boot-1", cards=[card_id], weekly_last_week="2026-11-16"))
    rig.step()  # 固定の前の検査を起動する
    record = rig.world.exec_dir / "research/candidate_fixes" / ("a" * 64) / "1" / "1.yaml"
    record.parent.mkdir(parents=True)
    record.write_text("schema_version: 1\n", encoding="utf-8")
    rig.procs.finish("fix", 0)
    rig.step()  # 関所 1 の PR を作る
    return rig


def _gate_1_body(rig: Any) -> str:
    fixes = [pr for pr in rig.world.prs.values() if pr.branch.startswith("candidate-fix/")]
    assert len(fixes) == 1, "関所 1 の PR が作られていない"
    return str(fixes[0].body)


def test_the_gate_1_pr_is_made_even_when_the_taken_card_is_unreadable(tmp_path: Path) -> None:
    """PR1-8: 取り出したカードが読めなくても関所 1 の PR は止めずに作り、本文に「読めなかった」の
    1 行を出す（Voyager Research Engine の側の経路）。"""
    rig = _gate_1_rig(tmp_path, b"schema_version: [\n")
    body = _gate_1_body(rig)
    assert f"{REASON_HEADING}\n- カードが読めなかった（理由の欄を写せない）\n" in body
    assert rig.card("h-20261120-dual-ema")["phase"] == "C11"
    assert not rig.card("h-20261120-dual-ema")["reasons"]


def test_the_gate_1_pr_carries_the_rationale_of_the_taken_card(tmp_path: Path) -> None:
    """PR1-8: 版 3 のカードなら、関所 1 の PR の本文に種類の札と 3 つの文が出る
    （Voyager Research Engine の側）。"""
    raw = card_bytes(with_rationale(card_data(), kind="CARRY"))
    body = _gate_1_body(_gate_1_rig(tmp_path, raw))
    assert "- 案の種類: キャリー" in body
    assert all(text in body for text in RATIONALE.values())
    assert body.index(REASON_HEADING) < body.index("固定の前の確かめの出力:")
