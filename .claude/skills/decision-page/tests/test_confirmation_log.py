"""確認の効果の記録のツール（`scripts/confirmation_log.py`）のテスト（D66 第6節、方針 §6.2・§6.6）。

本物の記録（`~/odyssey_decision_pages/`）は開かない。どのテストも `tmp_path` の下だけを使う。
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Final

import pytest

SKILL_DIR: Final = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL_DIR / "scripts"))

import confirmation_log  # noqa: E402

NOW: Final = datetime(2026, 12, 28, 18, 0)
TOPIC: Final = "2026-12-28_example"
SOURCE: Final = "2026-12-28_example/answers_2026-12-28_verbatim.md"


def _at(text: str) -> datetime:
    parsed = confirmation_log.parse_at(text)
    assert parsed is not None
    return parsed


def _names(items: int, start: int = 1) -> list[str]:
    return [f"13-{number} 語{number}" for number in range(start, start + max(items, 1))]


class Log:
    """一時の場所の記録のファイルに、ツールの起動の口から書く。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def run(self, *argv: object, now: datetime = NOW) -> int:
        command, *rest = (str(a) for a in argv)
        return confirmation_log.main([command, "--log", str(self.path), *rest], now=now)

    def ask(
        self,
        at: str,
        *,
        topic: str = TOPIC,
        stage: str = "merge",
        individual: int = 0,
        provisional: int = 0,
        pr: int | None = None,
    ) -> int:
        argv: list[object] = ["ask", "--topic", topic, "--stage", stage, "--at", at]
        argv += ["--individual", individual, "--provisional", provisional]
        return self.run(*argv, *([] if pr is None else ["--pr", pr]))

    def answer(
        self, at: str, *, topic: str = TOPIC, individual: int = 0, provisional: int = 0
    ) -> int:
        argv: list[object] = ["answer", "--topic", topic, "--at", at]
        argv += ["--changed-individual", individual, "--changed-provisional", provisional]
        return self.run(*argv)

    def move(
        self,
        command: str,
        items: int,
        *,
        names: list[str] | None = None,
        topic: str = TOPIC,
        source: str = SOURCE,
    ) -> int:
        """数えから外す（reclassify）か、数えに戻す（recount）。名前を省けば 1 番から順に付ける。"""
        argv: list[object] = [command, "--topic", topic, "--items", items, "--source", source]
        argv += ["--reason", "wording"] if command == "reclassify" else []
        for name in _names(items) if names is None else names:
            argv += ["--name", name]
        return self.run(*argv)

    def records(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines()]

    @property
    def side(self) -> Path:
        """数えから外す・戻す行のファイル。名前を変えると、もう書いた行が読まれなくなる。"""
        return self.path.with_name("confirmation_log_reclassify.jsonl")

    def summary(self, topic: str | None = None) -> str:
        return "\n".join(confirmation_log.summary(self.path, topic))


@pytest.fixture
def log(tmp_path: Path) -> Log:
    return Log(tmp_path / "confirmation_log.jsonl")


# ---------- 書く ----------


def test_each_command_appends_one_line_without_free_text(log: Log) -> None:
    assert log.ask("2026-12-28 10:00", individual=2, provisional=5, pr=660) == 0
    assert log.answer("2026-12-28 10:30", individual=1, provisional=1) == 0
    assert log.run("rework", "--topic", TOPIC, "--items", 1, "--minutes", 25) == 0
    assert log.run("unneeded", "--topic", TOPIC, "--items", 1, "--at", "2026-12-28 11:00") == 0
    assert log.run("defect", "--topic", TOPIC, "--pr", 661) == 0
    assert log.records() == [
        {
            "kind": "ask",
            "topic": TOPIC,
            "at": "2026-12-28 10:00",
            "stage": "merge",
            "individual": 2,
            "provisional": 5,
            "pr": 660,
        },
        {
            "kind": "answer",
            "topic": TOPIC,
            "at": "2026-12-28 10:30",
            "changed_individual": 1,
            "changed_provisional": 1,
        },
        {"kind": "rework", "topic": TOPIC, "at": "2026-12-28 18:00", "items": 1, "minutes": 25},
        {"kind": "unneeded", "topic": TOPIC, "at": "2026-12-28 11:00", "items": 1},
        {"kind": "defect", "topic": TOPIC, "at": "2026-12-28 18:00", "pr": 661},
    ]


def test_time_defaults_to_now_in_japan(log: Log) -> None:
    argv = ("ask", "--topic", TOPIC, "--stage", "start", "--individual", 1, "--provisional", 0)
    assert log.run(*argv) == 0
    assert log.records()[0]["at"] == "2026-12-28 18:00"
    # 本物の時計は日本時間の分まで。
    assert confirmation_log.JST.utcoffset(None).total_seconds() == 9 * 3600
    assert confirmation_log.jst_now().second == 0


def test_default_place_is_outside_the_repository() -> None:
    assert confirmation_log.DEFAULT_LOG == "~/odyssey_decision_pages/confirmation_log.jsonl"


def test_ask_warns_over_the_limit(log: Log, capsys: pytest.CaptureFixture[str]) -> None:
    for hour in (10, 11, 12):
        log.ask(f"2026-12-28 {hour}:00")
        log.answer(f"2026-12-28 {hour}:30")
    out = capsys.readouterr().out
    assert "この PR の 2 回目の確認。" in out
    assert "この PR の 3 回目の確認（上限 2 回を超えた）" in out


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["answer", "--topic", "unknown"], "問うた記録（ask）が無い"),
        (["rework", "--topic", "unknown", "--items", 1, "--minutes", 1], "ask）が無い"),
        (["unneeded", "--topic", "unknown", "--items", 1], "ask）が無い"),
        (["defect", "--topic", "unknown"], "ask）が無い"),
        (["answer", "--topic", TOPIC, "--at", "2026-12-28 09:59"], "時刻が逆転している"),
        (["unneeded", "--topic", TOPIC, "--items", 1, "--at", "2026-12-28 09:59"], "逆転"),
        (["answer", "--topic", TOPIC, "--at", "2026-12-28 18:01"], "より先"),
        (["answer", "--topic", TOPIC, "--at", "2026-12-28"], "YYYY-MM-DD HH:MM"),
        (["answer", "--topic", TOPIC, "--at", "2026-13-01 10:00"], "YYYY-MM-DD HH:MM"),
        (["answer", "--topic", TOPIC, "--at", "2026-12-28 9:00"], "YYYY-MM-DD HH:MM"),
        (["answer", "--topic", TOPIC, "--changed-provisional", -1], "0〜"),
        (["answer", "--topic", TOPIC, "--changed-individual", 3], "（2 件）より多い"),
        (["answer", "--topic", TOPIC, "--changed-provisional", 6], "（5 件）より多い"),
        (["rework", "--topic", TOPIC, "--items", 0, "--minutes", 5], "items は 1〜"),
        (["rework", "--topic", TOPIC, "--items", 1, "--minutes", -5], "minutes は 0〜"),
        (["unneeded", "--topic", TOPIC, "--items", 3], "（2 件）より多い"),
        (["defect", "--topic", TOPIC, "--pr", 0], "PR の番号"),
        (["defect", "--topic", "問いの文を書く"], "保存先のフォルダの名前"),
        (["defect", "--topic", "a b"], "保存先のフォルダの名前"),
    ],
)
def test_refused_records_are_not_written(
    log: Log, capsys: pytest.CaptureFixture[str], argv: list[object], expected: str
) -> None:
    log.ask("2026-12-28 10:00", individual=2, provisional=5)
    before = log.path.read_bytes()
    capsys.readouterr()
    assert log.run(*argv) == 1
    out = capsys.readouterr().out
    assert "何も書いていません" in out
    assert expected in out
    assert log.path.read_bytes() == before


def test_a_second_answer_needs_a_new_ask(log: Log) -> None:
    log.ask("2026-12-28 10:00")
    assert log.answer("2026-12-28 10:10") == 0
    assert log.answer("2026-12-28 10:20") == 1
    assert log.ask("2026-12-28 10:05") == 1
    assert log.ask("2026-12-28 10:10") == 0


def test_late_findings_do_not_block_an_earlier_answer(log: Log) -> None:
    # 不要な確認などは、いつ分かっても書ける。その時刻は、問いと返事の順には関わらない。
    log.ask("2026-12-28 10:00", individual=1)
    assert log.run("unneeded", "--topic", TOPIC, "--items", 1) == 0
    assert log.answer("2026-12-28 10:30") == 0


def test_one_place_belongs_to_one_pr(log: Log) -> None:
    assert log.ask("2026-12-28 10:00", stage="start", individual=1) == 0
    log.answer("2026-12-28 10:10")
    assert log.ask("2026-12-28 11:00", pr=660) == 0
    assert log.ask("2026-12-28 12:00", pr=661) == 1
    assert "（PR #660）" in log.summary()


def test_place_must_exist(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    log = Log(tmp_path / "typo" / "log.jsonl")
    assert log.ask("2026-12-28 10:00") == 1
    assert "保存先" in capsys.readouterr().out
    assert not (tmp_path / "typo").exists()


def test_a_missing_last_newline_does_not_join_two_records(log: Log) -> None:
    log.ask("2026-12-28 10:00")
    log.path.write_text(log.path.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")
    assert log.answer("2026-12-28 10:10") == 0
    assert [r["kind"] for r in log.records()] == ["ask", "answer"]


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["ask", "--topic", "a", "--stage", "later", "--individual", "1", "--provisional", "1"],
        ["ask", "--topic", "a", "--stage", "start", "--provisional", "1"],
        # 不要な確認の数は、別の命令で書く。
        ["ask", "--topic", "a", "--stage", "start", "--individual", "1", "--provisional", "1"]
        + ["--unneeded", "1"],
        ["rework", "--topic", "a", "--items", "x", "--minutes", "1"],
        ["answer"],
    ],
)
def test_wrong_arguments(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        confirmation_log.main(argv, now=NOW)
    assert excinfo.value.code == 2


# ---------- 返事待ちと夜 ----------


@pytest.mark.parametrize(
    ("start", "end", "minutes", "daytime"),
    [
        ("2026-12-20 10:00", "2026-12-20 10:26", 26, 26),
        ("2026-12-20 10:00", "2026-12-20 10:00", 0, 0),
        # 夜をまたぐ: 23:00〜翌 9:00 は、23:00〜24:00 と 8:30〜9:00 だけが昼。
        ("2026-12-20 23:00", "2026-12-21 09:00", 600, 90),
        # 夜の中で始まって終わる。
        ("2026-12-20 01:00", "2026-12-20 03:00", 120, 0),
        # 境目: 8:30 ちょうどまでは夜、8:30 からは昼。
        ("2026-12-20 08:00", "2026-12-20 08:30", 30, 0),
        ("2026-12-20 08:30", "2026-12-20 08:45", 15, 15),
        ("2026-12-20 23:59", "2026-12-21 00:01", 2, 1),
        # 2 晩をまたぐ。
        ("2026-12-20 12:00", "2026-12-22 12:00", 2880, 2880 - 2 * 510),
    ],
)
def test_wait_without_the_night(start: str, end: str, minutes: int, daytime: int) -> None:
    wait = confirmation_log.wait_between(_at(start), _at(end))
    assert (wait.minutes, wait.daytime) == (minutes, daytime)


def test_unanswered_ask_is_waiting_and_not_in_the_total(log: Log) -> None:
    log.ask("2026-12-28 10:00", stage="start", individual=1, provisional=3)
    log.answer("2026-12-28 10:20")
    log.ask("2026-12-28 12:00", provisional=30)
    text = log.summary()
    assert "- 返事待ち: 20 分（夜を除くと 20 分）。待ち中（2026-12-28 12:00 から）" in text
    assert "中央値 20 分" in text
    assert "待ち中: 1 件" in text
    # まだ人間が見ていない仮決定は、割合の分母に入れない。
    assert "見せた 3 件のうち" in text


def test_asking_again_before_the_answer_is_not_counted_twice(log: Log) -> None:
    log.ask("2026-12-28 10:00", individual=1)
    log.ask("2026-12-28 10:30", individual=1)
    log.answer("2026-12-28 11:00", individual=2)
    text = log.summary()
    assert "- 確認の回数: 2 回" in text
    assert "- 返事待ち: 1 時間 0 分（" in text


# ---------- まとめ ----------


def test_summary_shows_the_four_numbers(log: Log) -> None:
    log.ask("2026-12-28 10:00", stage="start", individual=2, provisional=4)
    log.answer("2026-12-28 10:20", individual=1)
    log.ask("2026-12-28 13:00", stage="merge", individual=1, provisional=9, pr=660)
    log.answer("2026-12-28 13:40", provisional=1)
    log.ask("2026-12-28 14:00", stage="other")
    log.answer("2026-12-28 14:10")
    log.run("rework", "--topic", TOPIC, "--items", 1, "--minutes", 75)
    log.run("unneeded", "--topic", TOPIC, "--items", 1)
    text = log.summary()
    assert "- 確認の回数: 2 回（始める前 1・merge の前 1）。上限に数えない問い: 1 回" in text
    assert "- 個別の回答が要る項目: 3 件（うち不要な確認 1 件）。今の形と違う答え: 1 件" in text
    assert "- 返事待ち: 1 時間 10 分（夜を除くと 1 時間 10 分）" in text
    # 同じ仮決定を 2 回見せるので、足さずに多い方の 9 件。
    assert "見せた 9 件のうち、変えた物 1 件。手戻り: 1 件・1 時間 15 分" in text
    assert "上限（2 回）を超えた PR: 無し" in text


def test_summary_lists_prs_over_the_limit(log: Log) -> None:
    for number, count in (("a", 2), ("b", 3)):
        for hour in range(count):
            log.ask(f"2026-12-28 {10 + hour}:00", topic=number)
            log.answer(f"2026-12-28 {10 + hour}:30", topic=number)
    # 上限に数えない問いは、何回あっても超えたことにしない。
    for hour in range(4):
        log.ask(f"2026-12-28 {10 + hour}:00", topic="c", stage="other")
    text = log.summary()
    assert "上限（2 回）を超えた PR: b（3 回）" in text
    assert "合計 5 回、1 件あたり 1.7 回（前は 2.4 回）" in text


def test_summary_of_one_topic_still_judges_everything(log: Log) -> None:
    log.ask("2026-12-28 10:00", topic="a")
    log.ask("2026-12-28 10:00", topic="b")
    log.run("defect", "--topic", "b")
    text = log.summary("a")
    assert "## a（" in text
    assert "## b（" not in text
    assert "## 全体" not in text
    assert "すぐ戻す条件（方針 §6.6）: **当たる**" in text
    with pytest.raises(confirmation_log.LogError, match="記録が無い"):
        confirmation_log.summary(log.path, "c")


@pytest.mark.parametrize(
    ("judged", "changed", "hit"),
    [
        (19, 19, False),  # 20 件たまるまで見ない
        (20, 1, False),  # 5% ちょうどは超えていない
        (20, 2, True),
        (40, 2, False),
        (40, 3, True),
        (39, 2, True),  # 5.1%
        (0, 0, False),
    ],
)
def test_revert_rate_boundary(judged: int, changed: int, hit: bool) -> None:
    assert bool(confirmation_log.revert_reasons(judged, changed, 0)) is hit


def test_revert_rate_adds_up_over_topics(log: Log) -> None:
    for topic, changed in (("a", 1), ("b", 1)):
        log.ask("2026-12-28 10:00", topic=topic, provisional=10)
        log.answer("2026-12-28 10:10", topic=topic, provisional=changed)
    text = log.summary()
    assert "仮決定 20 件のうち、人間が変えた物が 2 件（10.0%）で、5% を超えた" in text
    assert "次の PR から、仮決定をすべて個別に問う項目として扱う" in text


def test_one_defect_is_enough_to_revert(log: Log) -> None:
    log.ask("2026-12-28 10:00", provisional=1)
    assert "当たらない" in log.summary()
    log.run("defect", "--topic", TOPIC)
    assert "仮決定が原因の不具合が、1 件 main に入った" in log.summary()


def test_review_is_due_after_ten_finished_prs(log: Log) -> None:
    for number in range(10):
        # 始める前の確認だけの PR は、まだ数えない。
        log.ask("2026-12-28 10:00", topic=f"t{number}", stage="start", individual=1)
        log.answer("2026-12-28 10:05", topic=f"t{number}")
        log.ask("2026-12-28 11:00", topic=f"t{number}")
        if number < 9:
            log.answer("2026-12-28 11:05", topic=f"t{number}")
    assert "PR 9 本／10 本。まだ" in log.summary()
    log.answer("2026-12-28 11:05", topic="t9")
    assert "PR 10 本／10 本。**次の merge の前の確認で伺う**" in log.summary()


# ---------- 言葉の選び方の変更（方針 §6.6 の 2026-12-29 の注記） ----------


@pytest.fixture
def wording_log(log: Log) -> Log:
    """40 件のうち 11 件を人間が変えた記録（27.5%）と、人間の答えの記録。"""
    source = log.path.parent / SOURCE
    source.parent.mkdir()
    source.write_text("架空の答え\n", encoding="utf-8")
    log.ask("2026-12-28 10:00", provisional=40)
    log.answer("2026-12-28 10:10", provisional=11)
    return log


def test_reclassify_takes_wording_out_of_the_revert_rate(wording_log: Log) -> None:
    before = wording_log.path.read_bytes()
    assert "**当たる**。仮決定 40 件のうち、人間が変えた物が 11 件（27.5%）" in (
        wording_log.summary()
    )
    assert "数えから外した物" not in wording_log.summary()
    assert not wording_log.side.exists()
    assert wording_log.move("reclassify", 10) == 0
    # 記録のファイルには触れず、隣のファイルに 1 行足すだけ。
    assert wording_log.path.read_bytes() == before
    assert json.loads(wording_log.side.read_text(encoding="utf-8")) == {
        "kind": "reclassify",
        "topic": TOPIC,
        "at": "2026-12-28 18:00",
        "items": 10,
        "names": _names(10),
        "reason": "wording",
        "source": SOURCE,
    }
    text = wording_log.summary()
    assert "当たらない（仮決定 40 件のうち、変えた物 1 件・2.5%）" in text
    # 外した件数・理由・元になった答え・外さないときの割合を、黙って消さない。
    assert "変えた物 11 件（うち言葉の選び方の変更 10 件）" in text
    assert "数えから外した物: 10 件（理由: 言葉の選び方の変更" in text
    assert "外さなければ、変えた物 11 件・27.5%" in text
    assert (
        f"- {TOPIC}: 10 件。外した 10 件（{'・'.join(_names(10))}）の元になった答え {SOURCE}"
        in text
    )


def test_what_is_left_can_still_hit(wording_log: Log) -> None:
    assert wording_log.move("reclassify", 8) == 0
    text = wording_log.summary()
    assert "**当たる**。仮決定 40 件のうち、人間が変えた物が 3 件（7.5%）" in text
    assert "数えから外した物: 8 件" in text


def test_recount_puts_wording_back(wording_log: Log) -> None:
    wording_log.move("reclassify", 10)
    # 外した物だけを、名前で戻せる。
    assert wording_log.move("recount", 11) == 1
    assert wording_log.move("recount", 1, names=["13-3 語3"]) == 0
    assert "当たらない（仮決定 40 件のうち、変えた物 2 件・5.0%）" in wording_log.summary()
    assert "数えに戻した 1 件（13-3 語3）の元になった答え" in wording_log.summary()
    assert wording_log.move("recount", 1, names=["13-3 語3"]) == 1
    assert wording_log.move("recount", 9, names=[n for n in _names(10) if n != "13-3 語3"]) == 0
    text = wording_log.summary()
    assert "**当たる**。仮決定 40 件のうち、人間が変えた物が 11 件" in text
    assert "数えから外した物: 0 件" in text


def test_wording_does_not_hide_a_defect(wording_log: Log) -> None:
    wording_log.move("reclassify", 11)
    wording_log.run("defect", "--topic", TOPIC)
    assert "**当たる**。仮決定が原因の不具合が、1 件 main に入った" in wording_log.summary()


def test_wording_more_than_changed_is_refused(
    wording_log: Log, capsys: pytest.CaptureFixture[str]
) -> None:
    wording_log.move("reclassify", 10)
    before = wording_log.side.read_bytes()
    capsys.readouterr()
    assert wording_log.move("reclassify", 2, names=_names(2, 11)) == 1
    assert "今数えている物（1 件）より多い" in capsys.readouterr().out
    assert wording_log.move("reclassify", 1) == 1
    assert "もう数えから外してある: 13-1 語1" in capsys.readouterr().out
    assert wording_log.move("reclassify", 0) == 1
    assert wording_log.move("reclassify", 1, topic="unknown") == 1
    assert "問うた記録（ask）が無い" in capsys.readouterr().out
    assert wording_log.side.read_bytes() == before


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("2026-12-28_example/answers_missing.md", "が無い"),
        ("2026-12-28_example/ask_1.md", "answers_"),
        ("../answers_x.md", "answers_"),
        ("人間が変えてよいと言った", "answers_"),
    ],
)
def test_moving_needs_the_answer_of_the_human(
    wording_log: Log, capsys: pytest.CaptureFixture[str], source: str, expected: str
) -> None:
    wording_log.move("reclassify", 1)
    before = wording_log.side.read_bytes()
    capsys.readouterr()
    for command, start in (("reclassify", 2), ("recount", 1)):
        assert wording_log.move(command, 1, names=_names(1, start), source=source) == 1
        assert expected in capsys.readouterr().out
    assert wording_log.side.read_bytes() == before


@pytest.mark.parametrize(
    ("items", "names", "expected"),
    [
        (2, ["1 語"], "名前の数（1 件）が、件数（items。2 件）と違う"),
        (1, ["1 語", "2 語"], "名前の数（2 件）が"),
        (2, ["1 語", "1 語"], "重なっている"),
        (1, ["番号の無い名前"], "<仮置きの番号>"),
        (1, ["1"], "<仮置きの番号>"),
        (1, ["1 " + "長" * 41], "<仮置きの番号>"),
        (1, ["1 改\n行"], "<仮置きの番号>"),
    ],
)
def test_names_say_which_items_moved(
    wording_log: Log,
    capsys: pytest.CaptureFixture[str],
    items: int,
    names: list[str],
    expected: str,
) -> None:
    capsys.readouterr()
    for command in ("reclassify", "recount"):
        assert wording_log.move(command, items, names=names) == 1
        assert expected in capsys.readouterr().out
    assert not wording_log.side.exists()
    assert wording_log.move("reclassify", 1, names=["1 " + "長" * 40]) == 0


def test_wording_is_the_only_reason(wording_log: Log) -> None:
    argv = ["reclassify", "--topic", TOPIC, "--items", "1", "--source", SOURCE]
    argv += ["--name", "1 語"]
    for extra in ([], ["--reason", "design"]):
        with pytest.raises(SystemExit):
            wording_log.run(*argv, *extra)
    row = {"kind": "reclassify", "topic": TOPIC, "at": "2026-12-28 11:00", "items": 1}
    row["names"] = _names(1)
    problem = confirmation_log.record_problem(
        {**row, "reason": "design", "source": SOURCE}, confirmation_log.SIDE_KINDS
    )
    assert problem is not None
    assert "wording" in problem


# 2026-12-28 の版（PR #655）のスクリプトが読める行の欄の全部。これより多くても少なくても止まる。
# 別の worktree の前の版が同じ記録のファイルを読み書きするので、今の版の都合で書き換えない。
OLD_FIELDS: Final = {
    "ask": {"kind", "topic", "at", "stage", "individual", "provisional", "pr"},
    "answer": {"kind", "topic", "at", "changed_individual", "changed_provisional"},
    "rework": {"kind", "topic", "at", "items", "minutes"},
    "unneeded": {"kind", "topic", "at", "items"},
    "defect": {"kind", "topic", "at", "pr"},
}


def test_the_old_script_can_still_read_the_log(wording_log: Log) -> None:
    wording_log.run("rework", "--topic", TOPIC, "--items", 1, "--minutes", 5)
    assert wording_log.move("reclassify", 10) == 0
    assert wording_log.move("recount", 1) == 0
    wording_log.ask("2026-12-28 11:00", individual=1, provisional=1, pr=1)
    wording_log.answer("2026-12-28 11:10", provisional=1)
    wording_log.run("unneeded", "--topic", TOPIC, "--items", 1)
    wording_log.run("defect", "--topic", TOPIC)
    records = wording_log.records()
    assert {record["kind"] for record in records} == set(OLD_FIELDS)
    for record in records:
        assert set(record) == OLD_FIELDS[record["kind"]]
    assert len(wording_log.side.read_text(encoding="utf-8").splitlines()) == 2


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("{", "JSON として読めない"),
        (json.dumps({"kind": "defect", "topic": TOPIC, "at": "2026-12-28 11:00", "pr": 1}), "種類"),
        (
            json.dumps(
                {
                    "kind": "recount",
                    "topic": "unknown",
                    "at": "2026-12-28 11:00",
                    "items": 1,
                    "names": ["1 語"],
                    "source": SOURCE,
                }
            ),
            "「unknown」には、問うた記録（ask）が無い",
        ),
    ],
)
def test_a_bad_side_file_stops_the_totals_but_not_the_log(
    wording_log: Log, capsys: pytest.CaptureFixture[str], line: str, expected: str
) -> None:
    wording_log.move("reclassify", 10)
    with wording_log.side.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    before = wording_log.side.read_bytes()
    capsys.readouterr()
    assert wording_log.run("summary") == 1
    out = capsys.readouterr().out
    assert "合計は出していません" in out
    assert "confirmation_log_reclassify.jsonl" in out
    assert "2 行目" in out
    assert expected in out
    assert wording_log.move("reclassify", 1, names=["99 別の語"]) == 1
    assert wording_log.side.read_bytes() == before
    # 共有の記録への書き足しは、隣のファイルの誤りでは止めない。
    assert wording_log.ask("2026-12-28 11:00") == 0


def test_side_rows_in_the_log_are_refused(wording_log: Log) -> None:
    wording_log.move("reclassify", 10)
    with wording_log.path.open("a", encoding="utf-8") as handle:
        handle.write(wording_log.side.read_text(encoding="utf-8"))
    assert wording_log.run("summary") == 1


# ---------- 読めない行 ----------

GOOD: Final = {
    "kind": "ask",
    "topic": TOPIC,
    "at": "2026-12-28 10:00",
    "stage": "merge",
    "individual": 1,
    "provisional": 1,
    "pr": None,
}


@pytest.mark.parametrize(
    "line",
    [
        "{",
        "",
        "[]",
        '"文"',
        "9" * 5000,
        "[" * 100_000,
        json.dumps({**GOOD, "kind": "note"}),
        json.dumps({**GOOD, "kind": ["ask"]}),
        json.dumps({**GOOD, "note": "余分な欄"}),
        json.dumps({k: v for k, v in GOOD.items() if k != "pr"}),
        json.dumps({**GOOD, "individual": -1}),
        json.dumps({**GOOD, "individual": True}),
        json.dumps({**GOOD, "individual": 1.5}),
        json.dumps({**GOOD, "stage": ["merge"]}),
        json.dumps({**GOOD, "topic": 3}),
        json.dumps({**GOOD, "at": 5}),
        json.dumps({**GOOD, "at": "2026-12-28 09:00"}),  # 前の行より前の時刻
        json.dumps({"kind": "defect", "topic": "other", "at": "2026-12-28 10:00", "pr": None}),
    ],
)
def test_a_bad_line_stops_the_totals_and_the_writing(
    log: Log, capsys: pytest.CaptureFixture[str], line: str
) -> None:
    good = json.dumps(GOOD)
    log.path.write_text(f"{good}\n{line}\n{good}\n", encoding="utf-8")
    before = log.path.read_bytes()
    assert log.run("summary") == 1
    out = capsys.readouterr().out
    assert "合計は出していません" in out
    assert "2 行目" in out
    assert "確認の回数" not in out
    assert log.answer("2026-12-28 11:00") == 1
    assert log.path.read_bytes() == before


def test_every_bad_line_is_listed(log: Log) -> None:
    log.path.write_text("{\n" + json.dumps(GOOD) + "\n}\n", encoding="utf-8")
    with pytest.raises(confirmation_log.LogError) as excinfo:
        confirmation_log.summary(log.path)
    assert "1 行目" in str(excinfo.value)
    assert "3 行目" in str(excinfo.value)
    assert "2 行目" not in str(excinfo.value)


def test_unreadable_files_stop(log: Log, capsys: pytest.CaptureFixture[str]) -> None:
    assert log.run("summary") == 1
    log.path.write_bytes(b"\xff\xfe")
    assert log.run("summary") == 1
    log.path.write_text("", encoding="utf-8")
    assert log.run("summary") == 1
    out = capsys.readouterr().out
    assert out.count("合計は出していません") == 3
    assert "記録が 1 件も無い" in out


def test_main_prints_the_summary(log: Log, capsys: pytest.CaptureFixture[str]) -> None:
    log.ask("2026-12-28 10:00")
    capsys.readouterr()
    assert log.run("summary") == 0
    out = capsys.readouterr().out
    assert out.startswith(f"## {TOPIC}（PR の番号なし）\n")
    assert "## 全体（1 件）" in out
