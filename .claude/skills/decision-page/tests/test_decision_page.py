"""確認ページの道具（`scripts/decision_page.py`）の試験（D51 第16節の試験の観点）。

- 第6.1節の検査ごとに、通る例と落ちる例を 1 つ以上。
- `examples/` の 2 つが検査に通り、組み立てた HTML に検索用の説明・入力の復元のスクリプト・
  「返信する文をコピー」のボタンがあり、ラジオボタンが選ばれていない状態で始まること。
- 本文の印（`コード`・**太字**・[文](https://…)）以外の HTML がエスケープされること。
- 同じデータから同じ HTML ができること。
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

import pytest

SKILL_DIR: Final = Path(__file__).resolve().parent.parent
# Skill の tests/ は __init__.py を持たない。道具を `decision_page` として読むために、
# scripts/ を探す場所に足す（D51 第14節。読み方は実装の仮置き）。
sys.path.insert(0, str(SKILL_DIR / "scripts"))

import decision_page  # noqa: E402

EXAMPLES: Final = sorted((SKILL_DIR / "examples").glob("*.json"))
# 入力の復元のスクリプトは Artifact の公開の決まりの文のまま。一字も変えない（D51 第4.1節）。
HOT_JS_SHA256: Final = "78bb6fd501151466e38a40779fb52e701d97ba7c38763d7b1791135b055006e3"

Data = dict[str, Any]


def _flow(*texts: str) -> Data:
    return {"kind": "flow", "caption": "流れ", "steps": [{"text": t} for t in texts]}


def _option(key: str, *, rec: bool = False, current: bool = False) -> Data:
    option: Data = {"key": key, "label": f"案 {key}", "sub": f"案 {key} の説明（推測）"}
    if rec:
        option["rec"] = True
    if current:
        option["current"] = True
    return option


def _compare(count: int, axes: tuple[str, ...] = decision_page.AXES_ALWAYS) -> list[Data]:
    return [{"axis": axis, "cells": [{"mark": "○"} for _ in range(count)]} for axis in axes]


def _heavy(short: str = "短い名前（仮置き 1）") -> Data:
    return {
        "short": short,
        "title": "どちらにするか",
        "now": "今は B",
        "example": "架空の例",
        "weight": "推奨が今の実装と違う。",
        "options": [_option("A", rec=True), _option("B", current=True)],
        "compare": _compare(2),
        "reason": "理由",
    }


def _light(key: str) -> Data:
    return {"key": key, "title": f"軽い項目 {key}（仮置き 9）", "note": "根拠"}


def minimal() -> Data:
    """検査に通る最小のデータ。"""
    return {
        "format_version": 1,
        "page": {"name": "名前（1 回目）", "title": "題", "lead": "小さな文", "search": "説明。"},
        "conclusion": ["結論"],
        "ask": "やること",
        "overview": [_flow("Claude が書く", "あなたが選ぶ")],
        "heavy_groups": [{"title": "重い項目 1 件", "items": [_heavy()]}],
        "light": {"items": [_light("a")]},
    }


def errors_after(change: Callable[[Data], object]) -> list[str]:
    data = minimal()
    change(data)
    return decision_page.check(data)


def _heavy_item(data: Data) -> Data:
    item: Data = data["heavy_groups"][0]["items"][0]
    return item


def _first_step(data: Data) -> Data:
    step: Data = data["overview"][0]["steps"][0]
    return step


# ---------- 通る例 ----------


def test_minimal_passes() -> None:
    assert decision_page.check(minimal()) == []


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_examples_pass(path: Path) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    assert decision_page.check(data) == []


def _set(path: tuple[str | int, ...], value: object) -> Callable[[Data], None]:
    def change(data: Data) -> None:
        target: Any = data
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return change


def _delete(path: tuple[str | int, ...]) -> Callable[[Data], None]:
    def change(data: Data) -> None:
        target: Any = data
        for key in path[:-1]:
            target = target[key]
        del target[path[-1]]

    return change


def _add_full_context(data: Data) -> None:
    data["context"] = [
        {
            "title": "背景",
            "lead": "文",
            "tiles": [{"num": "18", "cap": "件"}],
            "figures": [
                {
                    "kind": "mini",
                    "caption": "縮図",
                    "items": [
                        {
                            "caption": "1 枚目",
                            "blocks": [
                                {"t": "band", "tone": "write"},
                                {"t": "card", "n": 2, "frame": True},
                                {"t": "card", "stripe": "muted"},
                                {"t": "row", "n": 3, "tone": "muted"},
                                {"t": "choice", "tone": "write"},
                                {"t": "table"},
                                {"t": "title"},
                                {"t": "gap"},
                            ],
                        }
                    ],
                },
                {
                    "kind": "bars",
                    "caption": "帯",
                    "rows": [{"label": "重い", "value": 0}, {"label": "軽い", "value": 100}],
                },
            ],
            "table": {"head": ["列 1", "列 2"], "rows": [["a", "b"]]},
            "list": ["箇条"],
        }
    ]


def _add_pair_and_next(data: Data) -> None:
    data["overview"].append(
        {
            "kind": "pair",
            "caption": "前と後",
            "before": {"title": "前", "figure": _flow("一", "二")},
            "after": {
                "title": "後",
                "figure": {"kind": "bars", "rows": [{"label": "x", "value": 50, "show": "5 件"}]},
            },
        }
    )
    data["next"] = {
        "kind": "flow",
        "caption": "この後",
        "steps": [
            {"text": "あなたが返信する", "who": "human", "now": True, "sub": "今ここ"},
            {"text": "Claude が直す", "pins": ["1", "a"]},
        ],
    }
    data["notes"] = {"sources": ["資料"], "unverified": ["未確認の点"]}


def _three_conclusions(data: Data) -> None:
    data["conclusion"] = ["一", "二", "三"]


def _seven_steps(data: Data) -> None:
    data["overview"][0]["steps"] = [{"text": "あ" * 30} for _ in range(7)]


def _five_heavy(data: Data) -> None:
    data["heavy_groups"][0]["items"] = [_heavy(f"項目（仮置き {i}）") for i in range(5)]


def _four_options_and_extras(data: Data) -> None:
    item = _heavy_item(data)
    item["options"] = [_option("A", rec=True), _option("B"), _option("C"), _option("D")]
    axes = (*decision_page.AXES_ALWAYS, *decision_page.AXES_WHEN_DIFFERENT)
    item["compare"] = _compare(4, axes)
    item["compare"][0]["cells"][0] = {"text": "文だけ"}
    item["compare"][1]["cells"][1] = {"mark": "", "text": "約 30 分"}


def _no_heavy_only_light(data: Data) -> None:
    del data["heavy_groups"]


def _only_heavy(data: Data) -> None:
    del data["light"]


def _twenty_eight_light(data: Data) -> None:
    keys = [chr(ord("a") + i) for i in range(26)] + ["aa", "ab"]
    data["light"]["items"] = [_light(k) for k in keys]


def _optional_page_labels(data: Data) -> None:
    data["page"].update(current_label="今の案", other_label="道具の番", comment_label="意見")


@pytest.mark.parametrize(
    "change",
    [
        _three_conclusions,
        _seven_steps,
        _five_heavy,
        _four_options_and_extras,
        _no_heavy_only_light,
        _only_heavy,
        _twenty_eight_light,
        _add_full_context,
        _add_pair_and_next,
        _optional_page_labels,
    ],
)
def test_boundaries_pass(change: Callable[[Data], None]) -> None:
    assert errors_after(change) == []


# ---------- 落ちる例（第6.1節の検査の番号ごと） ----------


def _append_heavy_group(data: Data) -> None:
    data["heavy_groups"].append({"title": "空", "items": []})


FAILING: Final[list[tuple[str, Callable[[Data], object], str]]] = [
    # 1. page の 4 つの欄
    ("1-name", _delete(("page", "name")), "page: name が無い"),
    ("1-search-empty", _set(("page", "search"), " "), "page: search が空"),
    ("1-search-long", _set(("page", "search"), "あ" * 600), "600 字未満"),
    ("1-no-page", _delete(("page",)), "page が無い"),
    # 2. 結論は 1〜3 行
    ("2-zero", _set(("conclusion",), []), "1〜3 行（今は 0 行）"),
    ("2-four", _set(("conclusion",), ["一", "二", "三", "四"]), "1〜3 行（今は 4 行）"),
    # 3. ask と overview
    ("3-ask", _delete(("ask",)), "やること（ask）が無い"),
    ("3-overview", _set(("overview",), []), "全体の図（overview）が 1 枚も無い"),
    # 4. 図の種類と caption
    ("4-kind", _set(("overview", 0, "kind"), "chart"), "図の種類（kind）"),
    ("4-caption", _delete(("overview", 0, "caption")), "caption が無い"),
    # 5. 流れの図の歩
    ("5-one-step", _set(("overview", 0, "steps"), [{"text": "一"}]), "2〜7 歩"),
    ("5-eight-steps", _set(("overview", 0, "steps"), [{"text": "歩"}] * 8), "2〜7 歩"),
    ("5-long", _set(("overview", 0, "steps", 0, "text"), "あ" * 31), "30 字を超える"),
    ("5-no-text", _delete(("overview", 0, "steps", 0, "text")), "text が無い"),
    # 9. まとまりの重い項目は 1〜5 件
    (
        "9-six",
        _set(("heavy_groups", 0, "items"), [_heavy(f"x{i}") for i in range(6)]),
        "1〜5 件",
    ),
    ("9-empty", _append_heavy_group, "1〜5 件（今は 0 件）"),
    # 10. 重い項目の文の欄
    ("10-example", _delete(("heavy_groups", 0, "items", 0, "example")), "example が無い"),
    ("10-weight", _set(("heavy_groups", 0, "items", 0, "weight"), ""), "weight が空"),
    # 11. 選択肢
    (
        "11-one",
        _set(("heavy_groups", 0, "items", 0, "options"), [_option("A", rec=True)]),
        "2〜4 個",
    ),
    (
        "11-dup",
        _set(("heavy_groups", 0, "items", 0, "options", 1, "key"), "A"),
        "記号が重なっている",
    ),
    (
        "11-no-rec",
        _delete(("heavy_groups", 0, "items", 0, "options", 0, "rec")),
        "ちょうど 1 つ",
    ),
    (
        "11-two-current",
        _set(("heavy_groups", 0, "items", 0, "options", 0, "current"), True),
        "1 つまで",
    ),
    (
        "11-sub",
        _delete(("heavy_groups", 0, "items", 0, "options", 1, "sub")),
        "sub が無い",
    ),
    # 12. 比較表の先頭 4 行の順
    (
        "12-order",
        _set(("heavy_groups", 0, "items", 0, "compare", 0, "axis"), "実装コスト"),
        "先頭 4 行",
    ),
    # 13. 足せる行
    (
        "13-extra",
        lambda d: _heavy_item(d)["compare"].append(
            {"axis": "見た目", "cells": [{"mark": "○"}, {"mark": "○"}]}
        ),
        "足せる行は",
    ),
    # 14. 欄の数・印・空の欄
    (
        "14-count",
        _set(("heavy_groups", 0, "items", 0, "compare", 0, "cells"), [{"mark": "○"}]),
        "選択肢の数（2）と違う",
    ),
    (
        "14-mark",
        _set(("heavy_groups", 0, "items", 0, "compare", 0, "cells", 0, "mark"), "★"),
        "印は ◎ ○ △ ×",
    ),
    (
        "14-empty",
        _set(("heavy_groups", 0, "items", 0, "compare", 0, "cells", 0), {"mark": ""}),
        "印も文も無い",
    ),
    # 15. 軽い項目
    ("15-dup", lambda d: d["light"]["items"].append(_light("a")), "記号が重なっている"),
    ("15-note", _delete(("light", "items", 0, "note")), "note が無い"),
    # 16. 決める項目が 1 件以上
    (
        "16-none",
        lambda d: (d.pop("heavy_groups"), d.pop("light")),
        "決める項目が 1 件も無い",
    ),
    # 17. format_version
    ("17-missing", _delete(("format_version",)), "format_version は 1"),
    ("17-two", _set(("format_version",), 2), "format_version は 1"),
    ("17-bool", _set(("format_version",), True), "format_version は 1"),
    # 18. 知らない欄
    ("18-top", _set(("colour",), "red"), "知らない欄 'colour'"),
    ("18-option", _set(("heavy_groups", 0, "items", 0, "options", 0, "note"), "x"), "知らない欄"),
    ("18-step", _set(("overview", 0, "steps", 0, "who_is"), "human"), "知らない欄 'who_is'"),
    # 19. 番号札
    ("19-heavy", _set(("overview", 0, "steps", 0, "pins"), ["2"]), "重い項目が無い"),
    ("19-light", _set(("overview", 0, "steps", 0, "pins"), ["b"]), "軽い項目が無い"),
    ("19-form", _set(("overview", 0, "steps", 0, "pins"), ["A"]), "番号札は"),
    # 22. 取りうる値
    ("22-who", _set(("overview", 0, "steps", 0, "who"), "claude"), "who は"),
    (
        "22-option-key",
        _set(("heavy_groups", 0, "items", 0, "options", 1, "key"), "E"),
        "key は A / B / C / D",
    ),
    ("22-light-key-form", _set(("light", "items", 0, "key"), "a1"), "英小文字 1〜2 字"),
    ("22-light-key-order", _set(("light", "items", 0, "key"), "b"), "並びの順の記号"),
    ("22-rec-type", _set(("heavy_groups", 0, "items", 0, "options", 0, "rec"), "yes"), "true か"),
]


def _with_figure(figure: Data) -> Callable[[Data], None]:
    def change(data: Data) -> None:
        data["overview"].append(figure)

    return change


def _with_heavy_figure(figure: Data) -> Callable[[Data], None]:
    def change(data: Data) -> None:
        _heavy_item(data)["figure"] = figure

    return change


def _with_context(section: Data) -> Callable[[Data], None]:
    def change(data: Data) -> None:
        data["context"] = [section]

    return change


def _mini(*blocks: Data, items: int = 1) -> Data:
    return {
        "kind": "mini",
        "caption": "縮図",
        "items": [{"caption": "枚", "blocks": list(blocks)} for _ in range(items)],
    }


FIGURE_FAILING: Final[list[tuple[str, Callable[[Data], object], str]]] = [
    # 6. 前と後の図
    (
        "6-no-after",
        _with_figure(
            {"kind": "pair", "caption": "c", "before": {"title": "前", "figure": _flow("一", "二")}}
        ),
        "after に title と figure が要る",
    ),
    (
        "6-nested",
        _with_figure(
            {
                "kind": "pair",
                "caption": "c",
                "before": {"title": "前", "figure": {"kind": "pair"}},
                "after": {"title": "後", "figure": _flow("一", "二")},
            }
        ),
        "前と後の図は入れられない",
    ),
    (
        "6-no-title",
        _with_figure(
            {
                "kind": "pair",
                "caption": "c",
                "before": {"figure": _flow("一", "二")},
                "after": {"title": "後", "figure": _flow("一", "二")},
            }
        ),
        "title が無い",
    ),
    # 7. 縮図
    ("7-five", _with_figure(_mini({"t": "band"}, items=5)), "縮図は 1〜4 枚"),
    ("7-no-blocks", _with_figure(_mini()), "blocks が空"),
    # 8. 帯の図
    (
        "8-value",
        _with_figure({"kind": "bars", "caption": "c", "rows": [{"label": "x", "value": 101}]}),
        "0〜100",
    ),
    (
        "8-seven-rows",
        _with_figure({"kind": "bars", "caption": "c", "rows": [{"label": "x", "value": 1}] * 7}),
        "1〜6 行",
    ),
    (
        "8-bool",
        _with_figure({"kind": "bars", "caption": "c", "rows": [{"label": "x", "value": True}]}),
        "0〜100",
    ),
    # 20. 背景の節と重い項目の図も検査する
    (
        "20-context-figure",
        _with_context(
            {"title": "背景", "figures": [{"kind": "flow", "caption": "c", "steps": []}]}
        ),
        "背景の節 1 の図 1: 流れの図は 2〜7 歩",
    ),
    (
        "20-heavy-figure",
        _with_heavy_figure({"kind": "flow", "steps": [{"text": "一"}, {"text": "二"}]}),
        "重い項目 1 の図: caption が無い",
    ),
    # 21. 足す行の重なり・背景の表の列の数
    (
        "21-dup-extra",
        lambda d: _heavy_item(d).update(
            compare=_compare(2, (*decision_page.AXES_ALWAYS, "運用への影響", "運用への影響"))
        ),
        "足す行が重なっている",
    ),
    (
        "21-table-columns",
        _with_context({"title": "背景", "table": {"head": ["一", "二"], "rows": [["x"]]}}),
        "列の数（1）が head の数（2）と違う",
    ),
    # 22. 取りうる値（縮図の形）
    ("22-t", _with_figure(_mini({"t": "circle"})), "t は band"),
    ("22-tone", _with_figure(_mini({"t": "band", "tone": "red"})), "tone は write"),
    ("22-n", _with_figure(_mini({"t": "row", "n": 0})), "n は 1〜20 の整数"),
    ("22-n-large", _with_figure(_mini({"t": "row", "n": 21})), "n は 1〜20 の整数"),
    ("22-stripe-on-band", _with_figure(_mini({"t": "band", "stripe": "warn"})), "card の形にだけ"),
]


@pytest.mark.parametrize(
    ("change", "expected"),
    [pytest.param(c, e, id=i) for i, c, e in FAILING + FIGURE_FAILING],
)
def test_failing_examples(change: Callable[[Data], object], expected: str) -> None:
    errors = errors_after(change)
    assert any(expected in e for e in errors), errors


def test_non_object_top_level_fails() -> None:
    assert decision_page.check([]) == ["最上位: 物（{...}）で書く"]


def test_all_errors_are_listed_together() -> None:
    def change(data: Data) -> None:
        del data["ask"]
        data["conclusion"] = []
        data["format_version"] = 0

    assert len(errors_after(change)) == 3


@pytest.mark.parametrize(
    ("position", "key"), [(1, "a"), (26, "z"), (27, "aa"), (52, "az"), (53, "ba"), (702, "zz")]
)
def test_light_key_sequence(position: int, key: str) -> None:
    assert decision_page.light_key_for(position) == key


def test_light_key_sequence_ends() -> None:
    assert decision_page.light_key_for(703) is None
    assert decision_page.light_key_for(0) is None


# ---------- 組み立てた HTML ----------


def _render(data: Data) -> str:
    assert decision_page.check(data) == []
    return decision_page.render(data)


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_example_html_shape(path: Path) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    page = _render(data)
    hot = (SKILL_DIR / "assets" / "hot.js").read_text(encoding="utf-8").strip()
    assert page.startswith("<!DOCTYPE html>")
    assert '<meta name="claude:search" content="' in page
    assert f'<script type="module">{hot}</script>' in page
    assert '<button type="button" id="copy-btn">返信する文をコピー</button>' in page
    radios = re.findall(r'<input type="radio"[^>]*>', page)
    heavy = sum(len(g["items"]) for g in data.get("heavy_groups", []))
    options = sum(len(i["options"]) for g in data.get("heavy_groups", []) for i in g["items"])
    assert len(radios) == options
    assert not any("checked" in r for r in radios)
    assert len(re.findall(r'<article class="card" id="q\d+">', page)) == heavy
    light = len(data.get("light", {}).get("items", []))
    assert len(re.findall(r'<input type="checkbox" id="l[a-z]+-chg">', page)) == light
    assert "__CFG__" not in page
    # 外のファイルを読み込まない（Artifact の公開の決まり）。
    assert not re.search(r"<(script|link|img)[^>]*\s(src|href)=", page)


def test_hot_js_is_unchanged() -> None:
    raw = (SKILL_DIR / "assets" / "hot.js").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == HOT_JS_SHA256


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_same_data_same_html(path: Path) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    first = decision_page.render(copy.deepcopy(data))
    second = decision_page.render(json.loads(path.read_text(encoding="utf-8")))
    assert first == second


@pytest.mark.parametrize("name", ["名前 </script> の回", "HTML の <!--<script> の扱い（1 回目）"])
def test_page_config_carries_name_and_short_names(name: str) -> None:
    data = minimal()
    data["page"]["name"] = name
    page = _render(data)
    match = re.search(r"var CFG = (\{.*?\});", page)
    assert match is not None
    assert json.loads(match.group(1)) == {
        "name": name,
        "heavy": [{"id": "q1", "short": "短い名前（仮置き 1）"}],
        "light": ["a"],
    }
    # script の中身に `<` が生のまま入らない（`</script>` や `<!--` で script が閉じなくならない）。
    script = page.split("<script>\n", 1)[1].split("</script>", 1)[0]
    assert "<" not in script


def test_link_url_is_not_read_as_bold() -> None:
    data = minimal()
    data["conclusion"] = ["[資料](https://example.com/a**b**c) と **[太字の](https://x.example)**"]
    page = _render(data)
    assert '<a href="https://example.com/a**b**c">資料</a>' in page
    assert '**<a href="https://x.example">太字の</a>**' in page


@pytest.mark.parametrize(
    "text",
    ['{"n": ' + "9" * 5000 + "}", "[" * 100_000 + "]" * 100_000],
    ids=["huge-int", "deep-nesting"],
)
def test_main_reports_unloadable_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    source = tmp_path / "data.json"
    source.write_text(text, encoding="utf-8")
    assert decision_page.main(["--check", str(source)]) == 1
    assert "JSON として読めない" in capsys.readouterr().out


def test_code_span_is_not_read_as_marks() -> None:
    data = minimal()
    data["conclusion"] = ["`tests/**` と `src/**` を対象にする。`**x**` と **太字**"]
    page = _render(data)
    assert (
        "<li><code>tests/**</code> と <code>src/**</code> を対象にする。"
        "<code>**x**</code> と <b>太字</b></li>"
    ) in page


def test_text_is_escaped_except_three_marks() -> None:
    data = minimal()
    data["conclusion"] = [
        "<script>alert(1)</script> `code` **太字** [リンク](https://example.com/a?b=1&c=2) "
        "[だめ](javascript:alert(1))"
    ]
    page = _render(data)
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<code>code</code>" in page
    assert "<b>太字</b>" in page
    assert '<a href="https://example.com/a?b=1&amp;c=2">リンク</a>' in page
    assert 'href="javascript:' not in page


def test_attribute_values_are_escaped() -> None:
    data = minimal()
    data["page"]["search"] = 'a" onload="x'
    _heavy_item(data)["options"][0]["label"] = 'x" onclick="y'
    page = _render(data)
    assert 'content="a&quot; onload=&quot;x"' in page
    assert 'data-label="x&quot; onclick=&quot;y"' in page


def test_pins_link_to_items_and_legend() -> None:
    data = minimal()
    data["overview"][0]["steps"][0]["pins"] = ["1", "a"]
    data["overview"][0]["steps"][1]["who"] = "human"
    page = _render(data)
    assert '<a href="#q1">1</a><a class="lt" href="#light">a</a>' in page
    assert "あなたの番" in page
    assert "重い項目の番号" in page
    assert "軽い項目の記号" in page


def test_recommended_option_differs_from_current_gets_change_pill() -> None:
    page = _render(minimal())
    assert '<span class="pill chg">今の実装から変える</span>' in page
    assert '<span class="pill cur">今の実装</span>' in page
    assert '<th class="rec">A（推奨）</th>' in page


def test_no_select_all_button() -> None:
    page = _render(minimal())
    assert page.count("<button") == 1


def test_full_shapes_render() -> None:
    data = minimal()
    _add_full_context(data)
    _add_pair_and_next(data)
    page = _render(data)
    for expected in (
        '<div class="thumbs top">',
        '<div class="bars"',
        '<div class="sess"',
        '<div class="pair">',
        '<table class="learn">',
        '<div class="tiles">',
        '<h2 id="next">この後の進め方</h2>',
        '<h2 id="notes">調べた資料と、確かめられなかったこと</h2>',
    ):
        assert expected in page
    # 図の番号は上から順に 1 から振る。
    assert re.findall(r"<figcaption>図 (\d+)\.", page) == ["1", "2", "3", "4", "5"]


# ---------- 起動 ----------


def test_main_check_and_build(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "data.json"
    source.write_text(json.dumps(minimal(), ensure_ascii=False), encoding="utf-8")
    assert decision_page.main(["--check", str(source)]) == 0
    output = tmp_path / "page.html"
    assert decision_page.main([str(source), str(output)]) == 0
    assert output.read_text(encoding="utf-8") == decision_page.render(minimal())
    assert "検査に通り" in capsys.readouterr().out


def test_main_refuses_broken_data(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = minimal()
    del data["ask"]
    source = tmp_path / "data.json"
    source.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "page.html"
    assert decision_page.main([str(source), str(output)]) == 1
    assert not output.exists()
    assert "ページは作っていません" in capsys.readouterr().out


def test_main_reports_unreadable_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "data.json"
    source.write_text("{", encoding="utf-8")
    assert decision_page.main(["--check", str(source)]) == 1
    assert "JSON として読めない" in capsys.readouterr().out


def test_main_needs_output_or_check(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as excinfo:
        decision_page.main([str(tmp_path / "data.json")])
    assert excinfo.value.code == 2


def test_reference_example_passes() -> None:
    text = (SKILL_DIR / "reference" / "data_format.md").read_text(encoding="utf-8")
    match = re.search(r"```json\n(.*?)\n```", text, flags=re.S)
    assert match is not None
    assert decision_page.check(json.loads(match.group(1))) == []


# ---------- 型の違う値でも例外で止まらない ----------

WRONG_VALUES: Final[tuple[object, ...]] = (
    [],
    {},
    None,
    True,
    7,
    1.5,
    "文",
    [[]],
    [{}],
    10**5000,  # repr() も float() もできない桁の整数
    "9" * 5000,  # int() にできない桁の数字の文
    ["9" * 5000],
    float("nan"),
)


def _full() -> Data:
    data = minimal()
    _add_full_context(data)
    _add_pair_and_next(data)
    _heavy_item(data)["figure"] = _mini({"t": "card", "tone": "write", "stripe": "fixed"})
    return data


def _paths(value: object, prefix: tuple[str | int, ...] = ()) -> list[tuple[str | int, ...]]:
    found: list[tuple[str | int, ...]] = [prefix] if prefix else []
    if isinstance(value, dict):
        for key, child in value.items():
            found += _paths(child, (*prefix, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found += _paths(child, (*prefix, index))
    return found


def test_full_data_passes_and_renders() -> None:
    assert _render(_full()).startswith("<!DOCTYPE html>")


def test_wrong_types_never_raise() -> None:
    """どの欄にどの型の値を入れても、検査は例外ではなく落ちた点の並びを返す（D51 第6節）。"""
    base = _full()
    checked = 0
    for path in _paths(base):
        for wrong in WRONG_VALUES:
            data = copy.deepcopy(base)
            _set(path, copy.deepcopy(wrong))(data)
            errors = decision_page.check(data)
            assert isinstance(errors, list), path
            if errors == []:
                # 検査に通ったなら、組み立ても例外で止まらない。
                decision_page.render(data)
            checked += 1
    assert checked > 500


def test_main_refuses_to_overwrite(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "data.json"
    source.write_text(json.dumps(minimal(), ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "page.html"
    output.write_text("前の回", encoding="utf-8")
    assert decision_page.main([str(source), str(output)]) == 1
    assert output.read_text(encoding="utf-8") == "前の回"
    assert "上書きしません" in capsys.readouterr().out


def test_main_does_not_replace_its_own_data(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    text = json.dumps(minimal(), ensure_ascii=False)
    source.write_text(text, encoding="utf-8")
    assert decision_page.main([str(source), str(source)]) == 1
    assert source.read_text(encoding="utf-8") == text
