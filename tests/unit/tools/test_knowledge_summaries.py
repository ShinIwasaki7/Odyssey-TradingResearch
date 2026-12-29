"""外部知識の要約集の検査のテスト（D47 §4.1・§4.2・§4.4・§4.5、実装 PR 2）。

すべて架空の要約（作り話の本・著者・市場）と一時ディレクトリで試す。成績・`runs/` を読まない。

- 書式: 前付けの項目と語彙・識別子とファイル名・本文の 3 つの節
  （決まり 1 つにつきテスト 1 つ以上）。
- 禁じられた中身: 発行年が 2023 年より後・2024〜2099 年の年の語・本文の数字・利用条件が未確認。
- 量: 1 本 2,000 字・全体 20 本・合計 30,000 字（決定 D47-P8）。
- 保存先: 要約でないファイル（元の資料の写し）・ディレクトリを落とす。README と `.gitkeep` は
  数えない。
- 版管理の中の要約集（`research/knowledge/`）が検査に合格する（CI の守り）。
- コマンドの終了コード。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Final

import pytest
import yaml

from tools.ops.knowledge import cli
from tools.ops.knowledge.summary import (
    BUILDABLE,
    KNOWLEDGE_DIR,
    MAX_CHARS,
    MAX_SUMMARIES,
    MAX_TOTAL_CHARS,
    char_count,
    check_place,
    check_summary,
    later_year_words,
)

pytestmark = pytest.mark.repo_inputs("research/knowledge/")

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
NAME: Final = "k-demo-alpha.md"

#: 架空の要約の前付け（作り話。実在しない本・著者・出版社）。
FRONT: Final[dict[str, Any]] = {
    "id": "k-demo-alpha",
    "title": "架空の星の市場の閉まる前の行き過ぎ",
    "source": {
        "author": "空野 仮名（架空）",
        "title": "架空の市場の手引き",
        "publisher": "架空の出版社",
        "year": 2012,
        "section": "第三章",
    },
    "acquisition": "OWN_BOOK",
    "terms_check": {"status": "CONFIRMED", "note": "人間が確かめた（架空の例）"},
    "idea_kinds": ["MEAN_REVERSION", "SESSION"],
    "buildable": {"status": "NO", "missing": "時刻で取引を許す条件の部品が無い"},
    "drafted_by": "SUMMARY_WRITER",
}
SECTIONS: Final[dict[str, str]] = {
    "要点": "閉まる前の短い時間に同じ向きの注文が重なると、値段が一時的に行き過ぎる。",
    "仕組み": "決まりで時刻を動かせない参加者は、値段より時刻を優先する。",
    "当てはまらない条件": "大きな知らせで流れそのものが変わった日は戻らない。",
}


def _body(sections: dict[str, str] | None = None) -> str:
    parts = [f"## {title}\n\n{text}\n" for title, text in (sections or SECTIONS).items()]
    return "\n" + "\n".join(parts)


def _text(front: dict[str, Any] | None = None, body: str | None = None) -> str:
    dumped = yaml.safe_dump(front or FRONT, allow_unicode=True, sort_keys=False)
    return f"---\n{dumped}---\n{_body() if body is None else body}"


def _without(key: str) -> dict[str, Any]:
    return {name: value for name, value in FRONT.items() if name != key}


def _with(**changes: Any) -> dict[str, Any]:
    return {**FRONT, **changes}


def _padded(target: int, identifier: str = "k-demo-alpha") -> str:
    """字数がちょうど `target` の合格する要約（要点の節を「あ」で伸ばす）。"""
    front = _with(id=identifier)
    base = _text(front)
    assert char_count(base) <= target
    sections = {**SECTIONS, "要点": SECTIONS["要点"] + "あ" * (target - char_count(base))}
    text = _text(front, _body(sections))
    assert char_count(text) == target
    return text


# --- 合格の形 ---------------------------------------------------------------------------


def test_a_complete_summary_passes() -> None:
    assert check_summary(NAME, _text()) == []


def test_an_optional_url_and_every_vocabulary_value_pass() -> None:
    source = {**FRONT["source"], "url": "https://example.invalid/fictional/page"}
    for acquisition in ("OWN_BOOK", "SAVED_FILE", "HUMAN_EXCERPT"):
        for drafter in ("HUMAN", "SUMMARY_WRITER"):
            front = _with(source=source, acquisition=acquisition, drafted_by=drafter)
            assert check_summary(NAME, _text(front)) == []
    kinds = ["TREND_FOLLOWING", "MEAN_REVERSION", "VOLATILITY_EXPANSION", "SESSION", "CARRY"]
    assert check_summary(NAME, _text(_with(idea_kinds=[*kinds, "OTHER"]))) == []
    assert check_summary(NAME, _text(_with(buildable={"status": "YES"}))) == []
    assert check_summary(NAME, _text(_with(buildable={"status": "NO", "missing": "無い"}))) == []


HANDWRITTEN: Final = """---
id: k-demo-alpha
title: 架空の星の市場の閉まる前の行き過ぎ
source:
  author: 空野 仮名（架空）
  title: 架空の市場の手引き
  publisher: 架空の出版社
  year: 2012
  section: 第三章
acquisition: OWN_BOOK
terms_check:
  status: CONFIRMED
  note: 人間が確かめた（架空の例）
idea_kinds: [MEAN_REVERSION]
buildable:
  status: {status}
{missing}drafted_by: HUMAN
---
"""


def _handwritten(**lines: str) -> str:
    text = HANDWRITTEN.format(status="YES", missing="")
    for old, new in lines.items():
        assert f"  {old}: " in text
        text = re.sub(rf"(?m)^  {old}: .*$", f"  {old}: {new}", text)
    return text + _body()


def test_a_date_like_value_is_read_as_text_without_an_exception() -> None:
    # 日付らしい値（書き間違いの日付を含む）を日付に変換せず、例外にしない（Codex 4 巡目）。
    assert any("`source.year`" in p for p in check_summary(NAME, _handwritten(year="2012-02-30")))
    assert any("`source.year`" in p for p in check_summary(NAME, _handwritten(year="2012-01-01")))
    assert check_summary(NAME, _handwritten(section="2012-02-30")) == []


@pytest.mark.parametrize(
    "front",
    [
        "id: [",
        "id: !!python/object:os.system x",
        "a: &a [*a]",
        "year: 2012-02-30 12:00:00",
        "? [a, b]\n: c",
        "- 1\n- 2",
        "",
    ],
)
def test_a_broken_front_matter_is_a_problem_not_an_exception(front: str, tmp_path: Path) -> None:
    # どんな前付けでも、検査は例外で止まらず食い違いを返す。保存先の検査も最後まで進む。
    text = f"---\n{front}\n---\n{_body()}"
    assert check_summary(NAME, text)
    place = _place(tmp_path, {NAME: text, "k-demo-beta.md": _text(_with(id="k-demo-beta"))})
    result = check_place(place)
    assert NAME in result.problems and "k-demo-beta.md" not in result.problems


@pytest.mark.parametrize("status", ["YES", "NO"])
def test_handwritten_unquoted_vocabulary_values_pass(status: str) -> None:
    # 引用符なしの YES・NO を YAML 1.1 の真偽値にせず、語彙の文字列として読む（Codex 1 巡目）。
    missing = "" if status == "YES" else "  missing: 時刻の条件の部品が無い\n"
    text = HANDWRITTEN.format(status=status, missing=missing) + _body()
    assert check_summary(NAME, text) == []


@pytest.mark.parametrize("status", ["yes", "No", "on", "true"])
def test_handwritten_values_outside_the_vocabulary_still_fail(status: str) -> None:
    text = HANDWRITTEN.format(status=status, missing="  missing: 無い\n") + _body()
    assert any("`buildable.status`" in p for p in check_summary(NAME, text))


@pytest.mark.parametrize(
    "saved",
    [
        lambda text: text.replace("\n", "\r\n"),  # Windows のエディタ（CRLF）
        lambda text: text.replace("\n", "\r"),  # 古い Mac の改行（CR）
        lambda text: "﻿" + text,  # 先頭の BOM
        lambda text: "﻿" + text.replace("\n", "\r\n"),
    ],
)
def test_a_summary_saved_with_other_line_ends_or_a_bom_passes(saved: Any) -> None:
    # 手で保存した要約の改行と BOM で区切りを見失わない（Codex 3 巡目）。
    assert check_summary(NAME, saved(_text())) == []
    readme = (REPO_ROOT / KNOWLEDGE_DIR / "README.md").read_text(encoding="utf-8")
    start = readme.index("```markdown\n") + len("```markdown\n")
    template = readme[start : readme.index("\n```\n", start) + 1]
    assert check_summary("k-demo-alpha.md", saved(template)) == []


def test_the_summaries_in_the_repository_pass_the_check() -> None:
    # CI の守り（D47 §4.4・決定 D47-P8）: 版管理の要約集が検査に通らなければ、このテストで落ちる。
    result = check_place(REPO_ROOT / KNOWLEDGE_DIR)
    assert result.passed, (result.problems, result.overall)


def test_the_template_in_the_place_readme_passes_the_check() -> None:
    # テンプレート（README の囲みの中の架空の要約）が、そのまま検査に通る形であること。
    readme = (REPO_ROOT / KNOWLEDGE_DIR / "README.md").read_text(encoding="utf-8")
    start = readme.index("```markdown\n") + len("```markdown\n")
    template = readme[start : readme.index("\n```\n", start) + 1]
    assert check_summary("k-demo-alpha.md", template) == []


# --- 前付けの書式（D47 §4.1） -----------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    [
        "id",
        "title",
        "source",
        "acquisition",
        "terms_check",
        "idea_kinds",
        "buildable",
        "drafted_by",
    ],
)
def test_a_missing_front_matter_item_fails(key: str) -> None:
    problems = check_summary(NAME, _text(_without(key)))
    assert any(f"`前付け.{key}`: 無い" in problem for problem in problems), problems


@pytest.mark.parametrize("key", ["author", "title", "publisher", "year", "section"])
def test_a_missing_source_item_fails(key: str) -> None:
    source = {name: value for name, value in FRONT["source"].items() if name != key}
    problems = check_summary(NAME, _text(_with(source=source)))
    assert any(f"`source.{key}`: 無い" in problem for problem in problems), problems


def test_an_item_outside_the_format_fails() -> None:
    assert any("書式に無い項目" in p for p in check_summary(NAME, _text(_with(status="ok"))))
    source = {**FRONT["source"], "isbn": "架空"}
    assert any("書式に無い項目" in p for p in check_summary(NAME, _text(_with(source=source))))


@pytest.mark.parametrize("key", ["title"])
def test_an_empty_text_fails(key: str) -> None:
    assert any("空" in p for p in check_summary(NAME, _text(_with(**{key: "  "}))))


def test_the_id_must_match_the_file_name() -> None:
    assert any("ファイル名の識別子" in p for p in check_summary(NAME, _text(_with(id="k-other"))))


@pytest.mark.parametrize("name", ["demo.md", "k-ab.md", "k-Demo.md", "k-demo.txt", "README2.md"])
def test_a_file_name_outside_the_pattern_fails(name: str) -> None:
    assert any("ファイル名" in p for p in check_summary(name, _text()))


def test_a_name_the_bundle_guard_treats_as_sealed_fails() -> None:
    # エージェント入力用ディレクトリの守り（`forbidden_reason`）は `sealed` を含む名前を
    # 写さずに止めるので、検査で先に落とす。
    from tools.ops.research_runner.bundle import forbidden_reason

    name = "k-sealed-bid.md"
    assert forbidden_reason(f"repo:{KNOWLEDGE_DIR}/{name}") is not None
    text = _text(_with(id="k-sealed-bid"))
    assert any("`sealed`" in p for p in check_summary(name, text))
    assert forbidden_reason(f"repo:{KNOWLEDGE_DIR}/{NAME}") is None


def test_no_front_matter_or_broken_yaml_fails() -> None:
    assert any("前付け" in p for p in check_summary(NAME, _body()))
    assert any("YAML" in p for p in check_summary(NAME, f"---\nid: [\n---\n{_body()}"))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("acquisition", "DOWNLOADED"),
        ("drafted_by", "IDEATOR"),
        ("idea_kinds", ["trend_following"]),
        ("idea_kinds", ["MOMENTUM"]),
    ],
)
def test_a_value_outside_the_vocabulary_fails(key: str, value: object) -> None:
    assert any("語彙の外" in p for p in check_summary(NAME, _text(_with(**{key: value}))))


def test_idea_kinds_must_be_a_nonempty_list_without_repeats() -> None:
    assert any("1 つ以上" in p for p in check_summary(NAME, _text(_with(idea_kinds=[]))))
    assert any("1 つ以上" in p for p in check_summary(NAME, _text(_with(idea_kinds="CARRY"))))
    repeated = _with(idea_kinds=["CARRY", "CARRY"])
    assert any("2 回" in p for p in check_summary(NAME, _text(repeated)))


def test_buildable_needs_the_missing_parts_only_when_not_buildable() -> None:
    no = _with(buildable={"status": "NO"})
    assert any("`buildable.missing`" in p for p in check_summary(NAME, _text(no)))
    yes = _with(buildable={"status": "YES", "missing": "無い"})
    assert any("`buildable.missing`" in p for p in check_summary(NAME, _text(yes)))
    other = _with(buildable={"status": "MAYBE", "missing": "無い"})
    assert any("語彙の外" in p for p in check_summary(NAME, _text(other)))


def test_buildable_has_only_the_two_values_of_the_design_table() -> None:
    # 設計 D47 第4.1節の表どおり「書ける」「書けない」の 2 つ（人間の決定 2026-12-18、仮置き 3）。
    # 一部だけ書ける資料は「書けない」と、足りない部品の文で表す。
    assert set(BUILDABLE) == {"YES", "NO"}
    partly = _with(buildable={"status": "PARTLY", "missing": "時刻の条件の部品が無い"})
    assert any("語彙の外" in p for p in check_summary(NAME, _text(partly)))


def _leaves(value: Any, path: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    if isinstance(value, dict):
        return [found for key, item in value.items() for found in _leaves(item, (*path, key))]
    if isinstance(value, list):
        return [
            found for index, item in enumerate(value) for found in _leaves(item, (*path, index))
        ]
    return [path]


def _replaced(front: Any, path: tuple[Any, ...], new: object) -> Any:
    if not path:
        return new
    head, *rest = path
    if isinstance(front, dict):
        return {
            key: _replaced(item, tuple(rest), new) if key == head else item
            for key, item in front.items()
        }
    return [
        _replaced(item, tuple(rest), new) if index == head else item
        for index, item in enumerate(front)
    ]


@pytest.mark.parametrize("wrong", [["YES"], {"k": "v"}, None, 3])
def test_a_value_of_the_wrong_type_anywhere_fails_without_an_exception(wrong: object) -> None:
    # 前付けのどの値を並び・物・空・数に変えても、例外にせず食い違いとして返す（Codex 2 巡目）。
    for path in _leaves(FRONT):
        front = _replaced(FRONT, path, wrong)
        if front == FRONT:
            continue
        problems = check_summary(NAME, _text(front))
        assert problems, path


def test_unconfirmed_terms_fail() -> None:
    # 利用条件が未確認のものは承認しない（D47 §4.1）。書けるが検査で不合格。
    front = _with(terms_check={"status": "UNCONFIRMED", "note": "人間の確かめが無い"})
    assert any("未確認" in p for p in check_summary(NAME, _text(front)))
    empty = _with(terms_check={"status": "CONFIRMED", "note": ""})
    assert any("`terms_check.note`" in p for p in check_summary(NAME, _text(empty)))


# --- 発行年と 2024 年以降（決定 D47-4、D47 §4.2・§4.4） ----------------------------------


def test_a_publication_year_after_2023_fails_and_2023_passes() -> None:
    later = _with(source={**FRONT["source"], "year": 2024})
    assert any("決定 D47-4" in p for p in check_summary(NAME, _text(later)))
    assert check_summary(NAME, _text(_with(source={**FRONT["source"], "year": 2023}))) == []


@pytest.mark.parametrize("year", ["二〇一二", "2012-01-01", True, 1700])
def test_a_publication_year_that_is_not_a_year_number_fails(year: object) -> None:
    front = _with(source={**FRONT["source"], "year": year})
    assert any("`source.year`" in p for p in check_summary(NAME, _text(front)))


@pytest.mark.parametrize(
    "words",
    ["2024", "２０２５", "2099年", "二〇二四年", "二〇三〇", "令和6年", "令和六年", "令和十年"],
)
def test_a_later_year_word_anywhere_fails(words: str) -> None:
    # 前付け（章の欄）に書いた形。本文の数字は別の検査でも落ちる。
    front = _with(source={**FRONT["source"], "section": f"第三章（{words}）"})
    assert any("2024 年以降の年の語" in p for p in check_summary(NAME, _text(front)))
    url = _with(source={**FRONT["source"], "url": f"https://example.invalid/{words}/x"})
    assert any("2024 年以降の年の語" in p for p in check_summary(NAME, _text(url)))


@pytest.mark.parametrize("words", ["2023", "2010年代", "二〇一〇", "令和五年", "令和元年", "12024"])
def test_earlier_years_and_longer_numbers_are_not_later_year_words(words: str) -> None:
    assert later_year_words(f"第三章（{words}）") == []


# --- 本文（D47 §4.1・§4.2） ----------------------------------------------------------------


@pytest.mark.parametrize("digit", ["3", "３", "〇", "Ⅲ"])
def test_a_digit_in_the_body_fails(digit: str) -> None:
    sections = {**SECTIONS, "仕組み": f"参加者は{digit}つの理由で値段より時刻を優先する。"}
    assert any("数字" in p for p in check_summary(NAME, _text(body=_body(sections))))


def test_digits_in_the_front_matter_are_allowed() -> None:
    front = _with(source={**FRONT["source"], "section": "第3章 第2節"})
    assert check_summary(NAME, _text(front)) == []


def test_the_three_sections_must_be_present_in_order() -> None:
    missing = {key: value for key, value in SECTIONS.items() if key != "仕組み"}
    assert any("3 つ" in p for p in check_summary(NAME, _text(body=_body(missing))))
    reordered = dict(reversed(list(SECTIONS.items())))
    assert any("3 つ" in p for p in check_summary(NAME, _text(body=_body(reordered))))
    doubled = _body() + "\n## 要点\n\nもう一度。\n"
    assert any("3 つ" in p for p in check_summary(NAME, _text(body=doubled)))


def test_an_extra_heading_or_text_before_the_first_section_fails() -> None:
    extra = _body() + "\n## 成績\n\n架空の文。\n"
    assert any("見出し" in p for p in check_summary(NAME, _text(body=extra)))
    level = _body().replace("## 仕組み", "### 仕組み")
    assert any("見出し" in p for p in check_summary(NAME, _text(body=level)))
    before = "前置きの文。\n" + _body()
    assert any("最初の見出しの前" in p for p in check_summary(NAME, _text(body=before)))


def test_an_empty_section_fails() -> None:
    sections = {**SECTIONS, "当てはまらない条件": "  "}
    assert any("空" in p for p in check_summary(NAME, _text(body=_body(sections))))


# --- 量（決定 D47-P8） -------------------------------------------------------------------


def test_one_summary_may_have_up_to_the_character_limit() -> None:
    assert check_summary(NAME, _padded(MAX_CHARS)) == []
    assert any("字数" in p for p in check_summary(NAME, _padded(MAX_CHARS + 1)))


def _place(tmp_path: Path, texts: dict[str, str]) -> Path:
    place = tmp_path / KNOWLEDGE_DIR
    place.mkdir(parents=True)
    for name, text in texts.items():
        (place / name).write_text(text, encoding="utf-8")
    return place


def _many(count: int, size: int) -> dict[str, str]:
    return {
        f"k-demo-{index:03d}.md": _padded(size, f"k-demo-{index:03d}") for index in range(count)
    }


def test_the_number_of_summaries_is_capped(tmp_path: Path) -> None:
    assert check_place(_place(tmp_path / "ok", _many(MAX_SUMMARIES, 600))).passed
    result = check_place(_place(tmp_path / "over", _many(MAX_SUMMARIES + 1, 600)))
    assert not result.passed and any("多すぎる" in p for p in result.overall)


def test_the_total_characters_are_capped(tmp_path: Path) -> None:
    size = MAX_TOTAL_CHARS // 15
    exact = _many(15, size)
    assert sum(map(char_count, exact.values())) == MAX_TOTAL_CHARS
    assert check_place(_place(tmp_path / "ok", exact)).passed
    over = {**exact, "k-demo-extra.md": _padded(600, "k-demo-extra")}
    result = check_place(_place(tmp_path / "over", over))
    assert not result.passed and any("合計の字数" in p for p in result.overall)


# --- 保存先（決定 D47-P7） -----------------------------------------------------------------


def test_the_readme_and_gitkeep_are_not_counted(tmp_path: Path) -> None:
    place = _place(tmp_path, {"README.md": "# 置き場\n\n2010年代の説明。\n", ".gitkeep": ""})
    result = check_place(place)
    assert result.passed and result.summaries == 0


def test_a_missing_place_passes_with_no_summaries(tmp_path: Path) -> None:
    result = check_place(tmp_path / KNOWLEDGE_DIR)
    assert result.passed and result.summaries == 0


@pytest.mark.parametrize("name", ["source.pdf", "notes.txt", "k-demo-alpha.md.orig"])
def test_a_file_that_is_not_a_summary_fails(tmp_path: Path, name: str) -> None:
    place = _place(tmp_path, {NAME: _text()})
    (place / name).write_bytes(b"\x89PDF fictional bytes \xff\xfe")
    result = check_place(place)
    assert not result.passed and name in result.problems


def test_a_directory_in_the_place_fails(tmp_path: Path) -> None:
    place = _place(tmp_path, {NAME: _text()})
    (place / "originals").mkdir()
    result = check_place(place)
    assert not result.passed and "originals" in result.problems


def test_a_broken_summary_is_reported_by_its_name(tmp_path: Path) -> None:
    place = _place(tmp_path, {NAME: _text(_with(drafted_by="IDEATOR"))})
    result = check_place(place)
    assert not result.passed and NAME in result.problems and result.summaries == 1


# --- コマンド -----------------------------------------------------------------------------


def test_the_command_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good = tmp_path / "good"
    _place(good, {NAME: _text()})
    assert cli.main(["--repo", str(good), "check"]) == 0
    assert "合格（要約 1 本" in capsys.readouterr().out
    bad = tmp_path / "bad"
    _place(bad, {NAME: _text(_with(source={**FRONT["source"], "year": 2030}))})
    assert cli.main(["--repo", str(bad), "check"]) == 1
    assert f"{KNOWLEDGE_DIR}/{NAME}" in capsys.readouterr().out
    assert cli.main(["--repo", str(tmp_path / "missing"), "check"]) == 2
