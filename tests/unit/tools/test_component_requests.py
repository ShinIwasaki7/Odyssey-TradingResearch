"""足りない部品の一覧の正本の検査と、一覧のページのツール（D49 §5.5、実装 PR 2）。

部品の名前・識別子・日付はすべて人工。成績の数値は扱わない。版管理の中の正本にも同じ検査を当てる
（CI で落ちれば、正本を書いた docs の PR が merge できない）。
"""

from __future__ import annotations

import copy
from datetime import date, datetime
from pathlib import Path
from typing import Any, Final

import pytest
import yaml

from tools.ops.components.cli import main
from tools.ops.components.page import render_page, week_label
from tools.ops.components.requests import (
    REQUESTS_PATH,
    TEXT_LIMIT,
    RequestList,
    candidate,
    parse_requests,
    read_requests,
)

pytestmark = pytest.mark.repo_inputs("docs/components/requests.yaml")

REPO_ROOT: Final = Path(__file__).resolve().parents[3]


def _record(source_id: str, day: str = "2026-12-01", **extra: str) -> dict[str, Any]:
    return {
        "source": "ideator",
        "source_id": source_id,
        "date": day,
        "missing": "相対力指数を計算する部品",
        **extra,
    }


def _item(item_id: str, name: str, *records: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "id": item_id,
        "name": name,
        "state": "requested",
        "expected_type": "catalog_only",
        "dates": {"requested": "2026-12-01"},
        "requests": list(records) or [_record(f"ideator-{item_id.lower()}")],
        **extra,
    }


def _sample() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "items": [
            _item(
                "R-0001",
                "RSI（相対力指数）",
                _record("ideator-a"),
                _record("ideator-a", purpose="行き過ぎた動きの戻りを狙う"),  # 同じ起動は 1
                _record("issue-x", "2026-12-02", alternative="なし"),
            ),
            _item("R-0002", "終値と平均の離れを値幅の何倍かで表す線", _record("ideator-b")),
            _item(
                "R-0003",
                "RSI の上下の線で出す取引機会",
                _record("ideator-c"),
                _record("ideator-d"),
                _record("ideator-e"),
                blocked_by="RSI の部品が先に要る",
            ),
            _item(
                "R-0004",
                "指値注文",
                state="long_road",
                expected_type="long_road",
                blocked_by="エンジンの設計が要る",
            ),
            _item(
                "R-0005",
                "単純移動平均",
                state="usable",
                dates={"requested": "2026-11-01", "pr_merged": "2026-11-20"},
            ),
            _item("R-0006", "相対力指数の線", state="combined", combined_into="R-0001"),
            _item("R-0007", "週足の終値の線", state="declined", declined_reason="今は使わない"),
        ],
    }


def _parse(data: dict[str, Any]) -> tuple[RequestList | None, list[str]]:
    return parse_requests(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))


def _ok(data: dict[str, Any]) -> RequestList:
    parsed, problems = _parse(data)
    assert parsed is not None, problems
    return parsed


def test_the_request_list_in_the_repository_passes() -> None:
    parsed, problems = read_requests(REPO_ROOT)
    assert parsed is not None, problems


def test_counts_use_distinct_source_ids_and_combined_items() -> None:
    requests = _ok(_sample())
    rsi = requests.item("R-0001")
    # 自分の 3 件（同じ起動 2 件は 1）と、まとめた R-0006 の 1 件。
    assert requests.count(rsi) == 3
    assert requests.first_date(rsi) == "2026-12-01"
    assert requests.count(requests.item("R-0003")) == 3


def test_the_question_count_and_the_answer_rounds_are_separate_optional_numbers() -> None:
    """問いの件数と答えた回数は別の欄で、片方だけでも、どちらも無くても通る（決定 D49-14）。"""
    data = _sample()
    data["items"][0] |= {"questions": 9, "answer_rounds": 3}
    data["items"][1]["questions"] = 2
    data["items"][2]["answer_rounds"] = 0
    requests = _ok(data)
    read = [(item.questions, item.answer_rounds) for item in requests.items[:4]]
    assert read == [(9, 3), (2, None), (None, 0), (None, None)]


def test_a_checked_item_cannot_be_changed_afterwards() -> None:
    """検査に通った一覧の項目は、日付も含めて後から書き換えられない（凍結した型の中身を
    可変のまま公開しない。PR #525 の Codex 1 巡目の指摘）。"""
    item = _ok(_sample()).item("R-0005")
    with pytest.raises(TypeError):
        item.dates["requested"] = "2026-01-01"  # type: ignore[index]
    assert isinstance(item.records, tuple)
    assert dict(item.dates) == {"requested": "2026-11-01", "pr_merged": "2026-11-20"}


def test_the_candidate_skips_blocked_unknown_and_non_requested_items() -> None:
    requests = _ok(_sample())
    picked = candidate(requests)
    assert picked is not None and picked.id == "R-0001"
    data = _sample()
    data["items"][0]["expected_type"] = "unknown"  # 型の見込みが分からない項目は候補にしない
    picked = candidate(_ok(data))
    assert picked is not None and picked.id == "R-0002"
    data["items"][1]["state"] = "selected"
    assert candidate(_ok(data)) is None  # 止めているもののある R-0003 は候補にしない


def test_ties_go_to_the_earlier_request_then_the_identifier() -> None:
    data = {
        "schema_version": 1,
        "items": [
            _item("R-0002", "二つ目の線", _record("ideator-b", "2026-12-03")),
            _item("R-0003", "三つ目の線", _record("ideator-c", "2026-12-02")),
            _item("R-0001", "一つ目の線", _record("ideator-a", "2026-12-02")),
        ],
    }
    picked = candidate(_ok(data))
    assert picked is not None and picked.id == "R-0001"


def _broken(change: str) -> dict[str, Any]:
    data = copy.deepcopy(_sample())
    first = data["items"][0]
    record = first["requests"][0]
    if change == "digit_name":
        first["name"] = "期間 14 の RSI"
    elif change == "fullwidth_digit":
        record["missing"] = "期間 １４ の線"
    elif change == "digit_purpose":
        record["purpose"] = "朝 9 時の後だけ"
    elif change == "digit_blocked":
        first["blocked_by"] = "版 7 の登録待ち"
    elif change == "long":
        record["missing"] = "長" * (TEXT_LIMIT + 1)
    elif change == "control":
        record["missing"] = "鳴る\x07線"
    elif change == "empty":
        record["missing"] = "   "
    elif change == "unknown_key":
        first["count"] = 3
    elif change == "state":
        first["state"] = "waiting"
    elif change == "source":
        record["source"] = "orchestrator"
    elif change == "source_id":
        record["source_id"] = "起動 a"
    elif change == "date":
        record["date"] = "2026-13-01"
    elif change == "no_requested_date":
        first["dates"] = {"selected": "2026-12-02"}
    elif change == "no_records":
        first["requests"] = []
    elif change == "duplicate":
        data["items"][1]["id"] = "R-0001"
    elif change == "combined_missing":
        data["items"][5].pop("combined_into")
    elif change == "combined_target":
        data["items"][5]["combined_into"] = "R-0099"
    elif change == "combined_chain":
        data["items"][5]["combined_into"] = "R-0006"
    elif change == "declined_reason":
        data["items"][6].pop("declined_reason")
    elif change == "questions":
        first["questions"] = -1
    elif change == "answer_rounds":
        first["answer_rounds"] = -1
    elif change == "answer_rounds_bool":
        first["answer_rounds"] = True
    elif change == "answer_rounds_null":
        first["answer_rounds"] = None
    elif change == "answer_rounds_text":
        first["answer_rounds"] = "3"
    elif change == "answer_rounds_fraction":
        first["answer_rounds"] = 2.5
    elif change == "version":
        data["schema_version"] = 2
    return data


@pytest.mark.parametrize(
    "change",
    [
        "digit_name",
        "fullwidth_digit",
        "digit_purpose",
        "digit_blocked",
        "long",
        "control",
        "empty",
        "unknown_key",
        "state",
        "source",
        "source_id",
        "date",
        "no_requested_date",
        "no_records",
        "duplicate",
        "combined_missing",
        "combined_target",
        "combined_chain",
        "declined_reason",
        "questions",
        "answer_rounds",
        "answer_rounds_bool",
        "answer_rounds_null",
        "answer_rounds_text",
        "answer_rounds_fraction",
        "version",
    ],
)
def test_a_broken_request_list_fails(change: str) -> None:
    parsed, problems = _parse(_broken(change))
    assert parsed is None and problems


def test_unquoted_dates_are_read_as_days() -> None:
    text = (
        "schema_version: 1\nitems:\n  - id: R-0001\n    name: 単純移動平均\n    state: requested\n"
        "    expected_type: catalog_only\n    dates: {requested: 2026-12-01}\n    requests:\n"
        "      - {source: human, source_id: answers_x.md, date: 2026-12-01,\n"
        "         missing: 単純移動平均}\n"
    )
    parsed, problems = parse_requests(text)
    assert parsed is not None, problems
    assert parsed.items[0].records[0].date == "2026-12-01"


def test_the_page_puts_the_conclusion_first_and_one_table() -> None:
    page = render_page(_ok(_sample()), as_of=date(2026, 12, 21))
    assert page == render_page(_ok(_sample()), as_of=date(2026, 12, 21))  # 同じ入力から同じ出力
    assert f"求められた部品の一覧（{week_label(date(2026, 12, 21))}）" in page
    assert page.index("いま選ぶとよい候補: RSI（相対力指数）") < page.index("<table>")
    assert "理由: 求めが一番多く（3 回）、今のカタログだけで足せる見込みです。" in page
    assert "<dt>止めているもの</dt><dd>RSI の上下の線で出す取引機会は、RSI の部品が先に要る" in page
    assert page.count("<table>") == 1
    assert '<meta name="claude:search"' in page
    # 使える・見送り・まとめたは表に出さない。
    for hidden in ("単純移動平均", "相対力指数の線", "週足の終値の線"):
        assert hidden not in page
    assert '<td>指値注文</td><td class="num">1</td><td>長い道へ</td>' in page


def test_the_reason_line_does_not_claim_the_most_when_a_blocked_item_has_more() -> None:
    data = _sample()
    data["items"][2]["requests"].append(_record("ideator-f"))  # R-0003 が 4 回で一番多い
    page = render_page(_ok(data), as_of=date(2026, 12, 21))
    assert "止めているもののない部品のうち、求めが一番多い部品です（3 回）" in page


def test_an_empty_list_has_no_candidate_and_no_table() -> None:
    page = render_page(_ok({"schema_version": 1, "items": []}), as_of=date(2026, 12, 21))
    assert "いま選ぶとよい候補: なし" in page
    assert "<table>" not in page and "表に出す部品はまだありません。" in page
    assert "<dt>どこまで</dt><dd>選ぶ物なし</dd>" in page


def test_text_is_escaped() -> None:
    data = _sample()
    data["items"][1]["name"] = "<b>線</b>"
    page = render_page(_ok(data), as_of=date(2026, 12, 21))
    assert "<b>線</b>" not in page and "&lt;b&gt;線&lt;/b&gt;" in page


def _repo(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / REQUESTS_PATH
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return tmp_path


def test_the_commands_check_write_and_refuse_to_overwrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(_repo(tmp_path, _sample()))
    assert main(["check"]) == 0
    out = tmp_path / "page.html"
    assert main(["page", "--as-of", "2026-12-21", str(out)]) == 0
    assert "RSI（相対力指数）" in out.read_text(encoding="utf-8")
    assert main(["page", "--as-of", "2026-12-21", str(out)]) == 1  # 上書きしない
    assert main(["page", "--as-of", "21/12/2026", str(tmp_path / "x.html")]) == 2


def test_a_broken_list_makes_no_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(_repo(tmp_path, _broken("digit_name")))
    assert main(["check"]) == 1
    out = tmp_path / "page.html"
    assert main(["page", "--as-of", "2026-12-21", str(out)]) == 1
    assert not out.exists()


# --- どんな形の入力でも落ちずに問題の一覧になる（PR #525 の Codex 2 巡目） ---

_WEIRD: Final[tuple[object, ...]] = (
    None,
    True,
    1,
    1.5,
    "",
    "x",
    [],
    {},
    [1],
    {"a": 1},
    date(2026, 1, 1),
    datetime(2026, 1, 1, 1, 1),
)


def _paths(value: object, path: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
    found: list[tuple[object, ...]] = []
    children: list[tuple[object, object]] = (
        list(value.items())
        if isinstance(value, dict)
        else list(enumerate(value))
        if isinstance(value, list)
        else []
    )
    for key, child in children:
        found.append((*path, key))
        found += _paths(child, (*path, key))
    return found


@pytest.mark.parametrize("weird", _WEIRD, ids=repr)
def test_any_value_in_any_field_gives_problems_not_a_crash(weird: object) -> None:
    """正本のどの欄（入れ子を含む）をどんな型の値に変えても、例外で落ちずに、合格か問題の一覧になる。
    語彙の欄（状態・型の見込み・出どころ）に並びや mapping を書いても落ちない。"""
    base = _sample()
    for path in _paths(base):
        data = copy.deepcopy(base)
        parent: Any = data
        for key in path[:-1]:
            parent = parent[key]
        parent[path[-1]] = weird
        parsed, problems = _parse(data)
        assert (parsed is None) == bool(problems), path


@pytest.mark.parametrize("field", ["state", "expected_type"])
@pytest.mark.parametrize("weird", [[], {}, ["requested"]], ids=repr)
def test_a_vocabulary_field_that_is_not_text_is_a_problem(field: str, weird: object) -> None:
    data = _sample()
    data["items"][0][field] = weird
    parsed, problems = _parse(data)
    assert parsed is None and f"items[0].{field}: 文字列でない" in problems
    data = _sample()
    data["items"][0]["requests"][0]["source"] = weird
    parsed, problems = _parse(data)
    assert parsed is None and "items[0].requests[0].source: 文字列でない" in problems


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        "- 1",
        "a: [",
        "schema_version: 1",
        "schema_version: 1\nitems: 3",
        "schema_version: 1\nitems:\n  - 1\n",
        "schema_version: 1\nitems:\n  - 1: 2\n",
        "schema_version: true\nitems: []\n",
        "schema_version: 1\nitems: []\nitems: []\n",
        "!!python/object:os.system x",
        "a: &x 1\nb: *x",
        "1: 2",
    ],
)
def test_broken_text_gives_problems_not_a_crash(text: str) -> None:
    parsed, problems = parse_requests(text)
    assert parsed is None and problems


def test_a_file_that_is_not_utf8_gives_a_problem(tmp_path: Path) -> None:
    path = tmp_path / REQUESTS_PATH
    path.parent.mkdir(parents=True)
    path.write_bytes(b"schema_version: 1\nitems: []\n# \xff\xfe\n")
    parsed, problems = read_requests(tmp_path)
    assert parsed is None and "UTF-8" in problems[0]


@pytest.mark.parametrize("as_of", ["2026-W52-1", "20261221", "2026-13-01", "", "x"])
def test_a_date_not_in_the_day_form_is_an_input_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, as_of: str
) -> None:
    monkeypatch.chdir(_repo(tmp_path, _sample()))
    assert main(["page", "--as-of", as_of, str(tmp_path / "page.html")]) == 2
    assert not (tmp_path / "page.html").exists()


def test_an_unwritable_output_place_is_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(_repo(tmp_path, _sample()))
    assert main(["page", "--as-of", "2026-12-21", str(tmp_path / "no_dir" / "page.html")]) == 1


_LOADER_BREAKERS: Final = {
    "bad_day": "schema_version: 1\nitems:\n  - id: R-0001\n    dates: {requested: 2026-13-01}\n",
    "bad_time": "schema_version: 1\nitems: []\nx: 2026-02-30 10:00:00\n",
    "bad_hour": "schema_version: 1\nitems: []\nx: 2026-01-01T25:00:00Z\n",
    "bad_offset": "schema_version: 1\nitems: []\nx: 2026-01-01T01:00:00+99:00\n",
    "deep_list": "schema_version: 1\nitems: " + "[" * 5000 + "]" * 5000 + "\n",
    "deep_map": "schema_version: 1\nitems: " + "{a: " * 3000 + "1" + "}" * 3000 + "\n",
    "huge_int": "schema_version: 1\nitems: " + "9" * 5000 + "\n",
    "int_tag": "schema_version: 1\nitems: !!int abc\n",
    "float_tag": "schema_version: 1\nitems: !!float abc\n",
    "timestamp_tag": "schema_version: 1\nitems: !!timestamp abc\n",
    "bool_tag": "schema_version: 1\nitems: !!bool abc\n",
    "binary_tag": "schema_version: 1\nitems: !!binary '@'\n",
    "python_tag": "schema_version: 1\nitems: !!python/object:os.system x\n",
    "duplicate_key": "schema_version: 1\nitems: []\nitems: []\n",
    "anchor_alias": "schema_version: 1\nx: &a 1\nitems: *a\n",
    "merge_key": "schema_version: 1\nitems: []\nx: {<<: {a: 1}}\n",
    "number_key": "schema_version: 1\nitems: []\n1: 2\n",
    "sexagesimal_version": "schema_version: 1:00\nitems: []\n",
    "tab": "schema_version: 1\n\titems: []\n",
    "empty": "",
    "only_comment": "# 何も無い\n",
}


@pytest.mark.parametrize("name", sorted(_LOADER_BREAKERS))
def test_the_commands_report_any_yaml_breakage_as_problems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    """YAML の読み込みそのものが出しうる例外（日付・時刻の構築、深い入れ子、大きすぎる数、型の札、
    重なった鍵、アンカーと別名など）も、命令の入口から通して落ちずに問題の一覧になる（PR #525 の
    Codex 3 巡目）。"""
    path = tmp_path / REQUESTS_PATH
    path.parent.mkdir(parents=True)
    path.write_text(_LOADER_BREAKERS[name], encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert main(["check"]) == 1
    assert "不合格" in capsys.readouterr().out
    out = tmp_path / "page.html"
    assert main(["page", "--as-of", "2026-12-21", str(out)]) == 1
    assert not out.exists()
