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
import random
import re
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Final

import pytest
import yaml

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
    # 17. format_version（36 で 1・2・3 に改めた。D51 第6.1節）
    ("17-missing", _delete(("format_version",)), "format_version は 1・2・3 のどれか"),
    ("17-four", _set(("format_version",), 4), "format_version は 1・2・3 のどれか"),
    ("17-bool", _set(("format_version",), True), "format_version は 1・2・3 のどれか"),
    # 31. 版 1 のデータに版 2 の欄を書けば「知らない欄」
    (
        "31-rec-by-in-v1",
        _set(("heavy_groups", 0, "items", 0, "rec_by"), "writer"),
        "知らない欄 'rec_by'",
    ),
    (
        "31-critical-in-v1",
        _set(("heavy_groups", 0, "items", 0, "critical"), True),
        "知らない欄 'critical'",
    ),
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


# ---------- 版 2（評価役の欄。D51 第5.4節・第6.1節の 27〜31） ----------


def test_float_format_version_still_passes() -> None:
    # 版 1 だけの頃から、等しいかで比べている（`1.0` も通る）。版 2 を足しても変えない。
    assert errors_after(_set(("format_version",), 1.0)) == []


def minimal_v2() -> Data:
    """検査に通る版 2 の最小のデータ（評価役が推奨を決め、書いた人の推奨と違う形）。"""
    data = minimal()
    data["format_version"] = 2
    _heavy_item(data).update(
        rec_by="evaluator",
        writer_rec="B",
        writer_view="今のままで困っていないと考えた。",
        against="変える手間が先に立つ。",
    )
    return data


def errors_after_v2(change: Callable[[Data], object]) -> list[str]:
    data = minimal_v2()
    change(data)
    return decision_page.check(data)


def _v2(**fields: object) -> Callable[[Data], None]:
    def change(data: Data) -> None:
        item = _heavy_item(data)
        for key, value in fields.items():
            if value is None:
                item.pop(key, None)
            else:
                item[key] = value

    return change


def test_minimal_v2_passes() -> None:
    assert decision_page.check(minimal_v2()) == []


V2_PASSING: Final[list[tuple[str, Callable[[Data], None]]]] = [
    ("same-rec-no-view", _v2(writer_rec="A", writer_view=None)),
    ("writer", _v2(rec_by="writer", writer_rec=None, against=None)),
    ("writer-with-against", _v2(rec_by="writer", writer_rec=None)),
    ("critical-codex", _v2(critical=True, codex={"rec": "B", "view": "意見。"})),
    ("critical-skipped", _v2(critical=True, codex={"skipped": "利用上限"})),
    ("critical-writer-no-codex", _v2(rec_by="writer", writer_rec=None, critical=True)),
    ("not-critical", _v2(critical=False)),
    ("sentence-120", _v2(against="あ" * 119 + "。")),
    ("codex-200", _v2(critical=True, codex={"rec": "A", "view": "あ" * 200})),
]


@pytest.mark.parametrize("change", [c for _, c in V2_PASSING], ids=[i for i, _ in V2_PASSING])
def test_v2_boundaries_pass(change: Callable[[Data], None]) -> None:
    assert errors_after_v2(change) == []


V2_FAILING: Final[list[tuple[str, Callable[[Data], object], str]]] = [
    # 27. rec_by
    ("27-missing", _v2(rec_by=None), "rec_by が無い"),
    ("27-value", _v2(rec_by="codex"), "rec_by は evaluator / writer"),
    # 28. rec_by に応じた欄
    ("28-no-writer-rec", _v2(writer_rec=None), "writer_rec が無い"),
    ("28-writer-rec-key", _v2(writer_rec="C"), "writer_rec は選択肢の記号"),
    ("28-no-view-when-differ", _v2(writer_view=None), "writer_view が無い"),
    ("28-view-when-same", _v2(writer_rec="A"), "推奨と同じときは書かない"),
    ("28-no-against", _v2(against=None), "against が無い"),
    ("28-writer-has-rec", _v2(rec_by="writer"), "rec_by が writer のときは書かない"),
    (
        "28-writer-no-view",
        _v2(rec_by="writer", writer_rec=None, writer_view=None),
        "writer_view が無い",
    ),
    (
        "28-codex-rec-key",
        _v2(critical=True, codex={"rec": "E", "view": "x"}),
        "rec は選択肢の記号",
    ),
    # 29. 1 文と字数
    ("29-long", _v2(against="あ" * 121), "120 字以内"),
    ("29-two-sentences", _v2(writer_view="一つ目。二つ目。"), "1 文で書く"),
    ("29-period-inside", _v2(against="一つ目。二つ目"), "1 文で書く"),
    ("29-view-long", _v2(critical=True, codex={"rec": "A", "view": "あ" * 201}), "200 字以内"),
    ("29-skipped-long", _v2(critical=True, codex={"skipped": "あ" * 41}), "40 字以内"),
    ("29-blank", _v2(against="  "), "against が空"),
    # 30. codex の有無と中身
    ("30-missing", _v2(critical=True), "codex が無い"),
    ("30-not-critical", _v2(codex={"skipped": "x"}), "critical が真で rec_by が evaluator"),
    (
        "30-both",
        _v2(critical=True, codex={"rec": "A", "view": "x", "skipped": "y"}),
        "一緒に書かない",
    ),
    ("30-empty", _v2(critical=True, codex={}), "どちらかで書く"),
    ("30-no-view", _v2(critical=True, codex={"rec": "A"}), "view が無い"),
    ("30-unknown", _v2(critical=True, codex={"skipped": "x", "note": "y"}), "知らない欄 'note'"),
    ("30-critical-type", _v2(critical="yes"), "critical は true か false"),
    # 18. 版 2 でも知らない欄は止める
    ("18-v2-unknown", _v2(writer_note="x"), "知らない欄 'writer_note'"),
]


@pytest.mark.parametrize(
    ("change", "expected"), [pytest.param(c, e, id=i) for i, c, e in V2_FAILING]
)
def test_v2_failing_examples(change: Callable[[Data], object], expected: str) -> None:
    errors = errors_after_v2(change)
    assert any(expected in e for e in errors), errors


def test_v2_wrong_types_never_raise() -> None:
    base = minimal_v2()
    _heavy_item(base).update(critical=True, codex={"rec": "B", "view": "意見。"})
    for path in _paths(base):
        for wrong in WRONG_VALUES:
            data = copy.deepcopy(base)
            _set(path, copy.deepcopy(wrong))(data)
            if decision_page.check(data) == []:
                decision_page.render(data)


def test_v2_page_shows_who_decided_and_the_other_views() -> None:
    data = minimal_v2()
    _heavy_item(data).update(critical=True, codex={"rec": "B", "view": "B が良い。"})
    page = _render(data)
    assert "<b>一番強い反対意見:</b> 変える手間が先に立つ。" in page
    assert "推奨を決めたのは: 別の Claude（評価役）" in page
    assert "<b>作業者の意見（案を書いた人の推奨は B）:</b> 今のままで困っていないと考えた。" in page
    assert "<b>Codex の意見（推奨は B）:</b> B が良い。" in page
    # 推奨の理由の後ろに出す（第20.9節）。
    assert (
        page.index("推奨の理由:") < page.index("一番強い反対意見:") < page.index("推奨を決めたのは")
    )


def test_v2_page_same_recommendations() -> None:
    data = minimal_v2()
    _heavy_item(data).update(writer_rec="A", critical=True, codex={"rec": "A", "view": "同じ。"})
    del _heavy_item(data)["writer_view"]
    page = _render(data)
    assert "案を書いた人の推奨も A" in page
    assert "Codex の推奨も A。同じ。" in page


def test_v2_page_writer_and_skipped() -> None:
    data = minimal_v2()
    _heavy_item(data).update(rec_by="writer", critical=True)
    del _heavy_item(data)["writer_rec"]
    page = _render(data)
    assert "推奨を決めたのは: 案を書いた Claude（評価役は動かなかった）" in page
    # 書いた人が推奨を決めたときは、作業者の意見を出さない（推奨の理由が書いた人の物なので）。
    assert "今のままで困っていないと考えた" not in page
    data = minimal_v2()
    _heavy_item(data).update(critical=True, codex={"skipped": "読む範囲を絞れない"})
    assert "Codex は未評価（読む範囲を絞れない）" in _render(data)


def test_v1_page_has_no_judges() -> None:
    page = _render(minimal())
    assert 'class="judges"' not in page
    assert "一番強い反対意見" not in page


# ---------- 版 3（D51 第5.4節・第6.1節の 32〜41。第21.4節） ----------


def minimal_v3() -> Data:
    """検査に通る版 3 の最小のデータ（評価役が推奨を決め、書いた人の推奨と割れた形）。"""
    data = minimal_v2()
    data["format_version"] = 3
    return data


def errors_after_v3(change: Callable[[Data], object]) -> list[str]:
    data = minimal_v3()
    change(data)
    return decision_page.check(data)


_SAME = {"writer_rec": "A", "writer_view": None, "eval_view": "評価役も A を推す。"}
_WRITER = {"rec_by": "writer", "writer_rec": None, "against": None}


def _append_raised(data: Data, short: str = "上げた項目（仮置き 9）") -> None:
    item = _heavy(short)
    item.update(rec_by="writer", writer_view="A が良い。", unevaluated="raised")
    data["heavy_groups"][0]["items"].append(item)


def _two_raised(data: Data) -> None:
    _append_raised(data)
    _append_raised(data, "上げた項目 2（仮置き 10）")


V3_PASSING: Final[list[tuple[str, Callable[[Data], None]]]] = [
    ("split-no-view", _v2()),
    ("same-with-view", _v2(**_SAME)),
    ("same-view-two-sentences", _v2(**{**_SAME, "eval_view": "一つ目。二つ目。"})),
    ("same-view-no-period", _v2(**{**_SAME, "eval_view": "句点の無い文"})),
    ("same-view-200", _v2(**{**_SAME, "eval_view": "あ" * 199 + "。"})),
    ("split-findings", _v2(eval_findings=["指摘 1", "指摘 2"])),
    ("same-findings", _v2(**_SAME, eval_findings=["指摘"])),
    # 件数と長さの上限は置かない（仮置き 81 = A）。
    ("findings-no-limit", _v2(eval_findings=["あ" * 2000] * 30)),
    ("not-called", _v2(**_WRITER, unevaluated="not_called")),
    ("raised", _v2(**_WRITER, unevaluated="raised")),
    # 上げた項目の特に重要の印は止めない（仮置き 79 = C）。
    ("raised-critical", _v2(**_WRITER, unevaluated="raised", critical=True)),
    ("failure-writer", _v2(**_WRITER)),
    ("critical-skipped", _v2(critical=True, codex={"skipped": "読む範囲を絞れない"})),
    ("two-raised", _two_raised),
]


@pytest.mark.parametrize("change", [c for _, c in V3_PASSING], ids=[i for i, _ in V3_PASSING])
def test_v3_boundaries_pass(change: Callable[[Data], None]) -> None:
    assert errors_after_v3(change) == []


def _mix_not_called_and_raised(data: Data) -> None:
    _v2(**_WRITER, unevaluated="not_called")(data)
    _append_raised(data)


V3_FAILING: Final[list[tuple[str, Callable[[Data], object], str]]] = [
    # 32. 版 3 にも 27〜30 を当てる
    ("32-rec-by", _v2(rec_by=None), "rec_by が無い"),
    ("32-against", _v2(against="一つ。二つ。"), "1 文で書く"),
    # 33. eval_view
    ("33-on-split", _v2(eval_view="理由。"), "同じ項目だけに書く"),
    ("33-missing", _v2(**{**_SAME, "eval_view": None}), "eval_view が無い"),
    ("33-on-writer", _v2(**_WRITER, eval_view="理由。"), "同じ項目だけに書く"),
    ("33-three", _v2(**{**_SAME, "eval_view": "一。二。三。"}), "1〜2 文で書く"),
    ("33-period-inside", _v2(**{**_SAME, "eval_view": "一つ。二つ"}), "1〜2 文で書く"),
    ("33-long", _v2(**{**_SAME, "eval_view": "あ" * 201}), "200 字以内"),
    ("33-blank", _v2(**{**_SAME, "eval_view": "  "}), "eval_view が空"),
    ("33-type", _v2(**{**_SAME, "eval_view": ["理由"]}), "eval_view は文で書く"),
    # 37. eval_findings
    ("37-on-writer", _v2(**_WRITER, eval_findings=["x"]), "rec_by が evaluator の項目だけ"),
    ("37-empty", _v2(eval_findings=[]), "1 件以上で書く"),
    ("37-blank", _v2(eval_findings=["x", "  "]), "eval_findings の 2 番目は空でない文"),
    ("37-type", _v2(eval_findings="指摘"), "eval_findings は並び"),
    # 38. unevaluated
    ("38-on-evaluator", _v2(unevaluated="raised"), "rec_by が writer の項目だけ"),
    ("38-value", _v2(**_WRITER, unevaluated="skipped"), "not_called / raised のどれか"),
    ("38-type", _v2(**_WRITER, unevaluated=["raised"]), "not_called / raised のどれか"),
    # 39. 呼ばないページの項目に特に重要の印は付けない
    (
        "39-critical",
        _v2(**_WRITER, unevaluated="not_called", critical=True),
        "critical を真にしない",
    ),
    # 40. not_called と raised を一緒に書かない
    ("40-mixed", _mix_not_called_and_raised, "一緒に書かない"),
    # 35. v0.4 案の review・dissent は知らない欄
    ("35-review", _v2(review="x"), "知らない欄 'review'"),
    ("35-dissent", _v2(dissent="x"), "知らない欄 'dissent'"),
]


@pytest.mark.parametrize(
    ("change", "expected"), [pytest.param(c, e, id=i) for i, c, e in V3_FAILING]
)
def test_v3_failing_examples(change: Callable[[Data], object], expected: str) -> None:
    errors = errors_after_v3(change)
    assert any(expected in e for e in errors), errors


@pytest.mark.parametrize(
    ("version", "field", "value"),
    [
        (1, "eval_view", "理由。"),
        (2, "eval_view", "理由。"),
        (1, "eval_findings", ["x"]),
        (2, "eval_findings", ["x"]),
        (1, "unevaluated", "raised"),
        (2, "unevaluated", "not_called"),
    ],
)
def test_v3_fields_are_unknown_in_v1_and_v2(version: int, field: str, value: object) -> None:
    # 34・41. 版 1・版 2 に版 3 の欄を書けば「知らない欄」。
    data = minimal() if version == 1 else minimal_v2()
    _heavy_item(data)[field] = value
    assert any(f"知らない欄 {field!r}" in e for e in decision_page.check(data))


def _render_v3(change: Callable[[Data], object]) -> str:
    data = minimal_v3()
    change(data)
    return _render(data)


def test_v3_page_split_item() -> None:
    page = _render_v3(_v2(eval_findings=["説明の誤り", "欠けた案"]))
    assert "推奨を決めたのは: 別の Claude（評価役）" in page
    assert "<b>作業者の意見（案を書いた人の推奨は B）:</b> 今のままで困っていないと考えた。" in page
    assert (
        '<div class="findings"><b>評価役の指摘:</b><ul><li>説明の誤り</li><li>欠けた案</li>' in page
    )
    assert decision_page.AUTHORED_NOTE not in page
    assert "評価役の理由" not in page
    # 推奨の理由 → 反対意見 → 指摘 → 札の並び（第21.6節）。
    order = ["推奨の理由:", "一番強い反対意見:", "評価役の指摘:", "推奨を決めたのは"]
    assert [page.index(x) for x in order] == sorted(page.index(x) for x in order)


def test_v3_page_agreed_item() -> None:
    page = _render_v3(_v2(**_SAME, eval_findings=["指摘"]))
    assert f'<p class="authored">{decision_page.AUTHORED_NOTE}</p>' in page
    assert "<b>評価役の理由:</b> 評価役も A を推す。" in page
    assert f'<span class="by agree">{decision_page.AGREED}</span>' in page
    assert "推奨を決めたのは" not in page
    assert "案を書いた人の推奨も" not in page
    order = [
        decision_page.AUTHORED_NOTE,
        "推奨の理由:",
        "評価役の理由:",
        "一番強い反対意見:",
        "評価役の指摘:",
        decision_page.AGREED,
    ]
    assert [page.index(x) for x in order] == sorted(page.index(x) for x in order)


def test_v3_page_not_called_item_shows_only_the_label() -> None:
    # 書いてはいけない against が残っていても、呼ばないページの項目は札だけ（第21.6節）。
    page = _render_v3(_v2(rec_by="writer", writer_rec=None, unevaluated="not_called"))
    assert (
        '<span class="by unseen">推奨を決めたのは: 案を書いた Claude'
        "（評価役は呼んでいない。重い項目が 2 件以下のページ）</span>"
    ) in page
    for absent in ("一番強い反対意見", "評価役の理由", "評価役の指摘", "作業者の意見"):
        assert absent not in page


@pytest.mark.parametrize("critical", [True, False])
def test_v3_page_raised_item(critical: bool) -> None:
    page = _render_v3(_v2(**_WRITER, unevaluated="raised", critical=critical))
    assert (
        '<span class="by unseen">評価役が軽い項目から上げた。推奨は案を書いた Claude'
        "（評価役は上げた後の形を見ていない）</span>"
    ) in page
    assert (f'<span class="by crit">{decision_page.RAISED_CRITICAL}</span>' in page) is critical
    assert "一番強い反対意見" not in page


def test_v3_page_failed_evaluator_is_unchanged() -> None:
    page = _render_v3(_v2(rec_by="writer", writer_rec=None))
    assert "推奨を決めたのは: 案を書いた Claude（評価役は動かなかった）" in page
    assert "<b>一番強い反対意見:</b> 変える手間が先に立つ。" in page


def test_v3_findings_are_escaped_except_marks() -> None:
    page = _render_v3(_v2(eval_findings=["<i>x</i> `code` **太字**"]))
    assert "<li>&lt;i&gt;x&lt;/i&gt; <code>code</code> <b>太字</b></li>" in page


def test_v2_page_has_no_v3_lines() -> None:
    data = minimal_v2()
    _heavy_item(data).update(writer_rec="A")
    del _heavy_item(data)["writer_view"]
    page = _render(data)
    for absent in (
        decision_page.AGREED,
        decision_page.AUTHORED_NOTE,
        "評価役の理由",
        'class="findings"',
        "by unseen",
    ):
        assert absent not in page
    assert "案を書いた人の推奨も A" in page


def test_v3_wrong_types_never_raise() -> None:
    base = minimal_v3()
    _heavy_item(base).update(writer_rec="A", eval_view="理由。", eval_findings=["指摘"])
    del _heavy_item(base)["writer_view"]
    _append_raised(base)
    for path in _paths(base):
        for wrong in WRONG_VALUES:
            data = copy.deepcopy(base)
            _set(path, copy.deepcopy(wrong))(data)
            if decision_page.check(data) == []:
                decision_page.render(data)


# ---------- 評価の段: --blind・--merge・--scan（D51 第6.2節・第20.5節〜第20.8節） ----------


def draft_v2() -> Data:
    """書いた人の下書き（版 2。rec_by は writer）。重い 2 件、うち 1 件が特に重要。"""
    data = minimal()
    data["format_version"] = 2
    first = _heavy_item(data)
    first.update(rec_by="writer", writer_view="A が設計に合うと考えた。")
    first["options"][0]["sub"] = "名前で渡す（設計書 D99 第3.2節）。推測。"
    first["options"][1]["sub"] = "今のまま（コードで確かめた）。"
    second = _heavy("受け渡しの形（仮置き 2）")
    second["options"] = [_option("A"), _option("B", current=True), _option("C", rec=True)]
    second["compare"] = _compare(3)
    second.update(rec_by="writer", writer_view="C が戻しやすい。", critical=True)
    data["heavy_groups"][0]["items"].append(second)
    return data


def _write(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


def _answers(tmp_path: Path) -> Path:
    path = tmp_path / "answers_verbatim.md"
    path.write_text(
        "# 控え\n\n- ページのデータ: ~/某所/data_1.json\n\n## 返信（原文）\n\n"
        "> 【返信】\n> 1. 架空: A\n",
        encoding="utf-8",
    )
    return path


def _blind(tmp_path: Path, draft: Data | None = None) -> tuple[Path, Path]:
    source = _write(tmp_path / "draft_1.json", draft_v2() if draft is None else draft)
    eval_dir = tmp_path / "eval" / "page_1"
    decision_page.blind(source, eval_dir, [_answers(tmp_path)], random.Random(7))
    return source, eval_dir


def _files(folder: Path) -> list[str]:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())


def test_blind_writes_only_the_listed_files(tmp_path: Path) -> None:
    _, eval_dir = _blind(tmp_path)
    assert _files(eval_dir) == [
        "codex/schema.json",
        "in/answers_verbatim.md",
        "in/items.json",
        "in/light_titles.json",
        "sent/items.json",
    ]
    assert (eval_dir / "out").is_dir()
    assert _files(decision_page.codex_dir_for(eval_dir)) == ["prompt.md"]
    # 人間の答えの控えは一字も変えずに写す。
    copied = (eval_dir / "in" / "answers_verbatim.md").read_bytes()
    assert copied == _answers(tmp_path).read_bytes()


def test_blind_removes_the_writers_view(tmp_path: Path) -> None:
    _, eval_dir = _blind(tmp_path)
    text = (eval_dir / "in" / "items.json").read_text(encoding="utf-8")
    items = json.loads(text)["items"]
    assert [set(item) for item in items] == [{"short", "title", "now", "example", "options"}] * 2
    for item in items:
        for option in item["options"]:
            assert set(option) <= {"key", "label", "sub", "current"}
    for leaked in ("rec_by", "writer_view", "critical", "compare", "reason", "weight", "推奨"):
        assert leaked not in text
    # 設計書の節を引く括弧書きは全部の選択肢から消す（仮置き 43）。ほかの括弧は残す。
    subs = {o["key"]: o["sub"] for o in items[0]["options"]}
    assert subs == {"A": "名前で渡す。推測。", "B": "今のまま（コードで確かめた）。"}
    light = json.loads((eval_dir / "in" / "light_titles.json").read_text(encoding="utf-8"))
    assert light == {"items": [{"key": "a", "title": "軽い項目 a（仮置き 9）"}]}


def test_blind_shuffles_options_but_keeps_the_sent_copy_in_order(tmp_path: Path) -> None:
    _, eval_dir = _blind(tmp_path)
    shown = json.loads((eval_dir / "in" / "items.json").read_text(encoding="utf-8"))["items"]
    sent = json.loads((eval_dir / "sent" / "items.json").read_text(encoding="utf-8"))["items"]
    for shown_item, sent_item in zip(shown, sent, strict=True):
        shown_keys = [o["key"] for o in shown_item["options"]]
        sent_keys = [o["key"] for o in sent_item["options"]]
        assert shown_keys != sent_keys
        assert sorted(shown_keys) == sorted(sent_keys)
    assert [o["key"] for o in sent[1]["options"]] == ["A", "B", "C"]


def test_blind_sends_only_critical_items_and_quotes_to_codex(tmp_path: Path) -> None:
    _, eval_dir = _blind(tmp_path)
    codex_dir = decision_page.codex_dir_for(eval_dir)
    prompt = (codex_dir / "prompt.md").read_text(encoding="utf-8")
    assert "受け渡しの形（仮置き 2）" in prompt
    assert "短い名前（仮置き 1）" not in prompt
    assert "> 1. 架空: A" in prompt
    # 控えの頭のファイルの場所は付けない。軽い項目の題も渡さない。
    assert "~/" not in prompt
    assert "軽い項目 a" not in prompt
    assert decision_page.scan(codex_dir, home_name="") == []


def test_blind_without_critical_items_makes_no_codex_folder(tmp_path: Path) -> None:
    draft = draft_v2()
    del draft["heavy_groups"][0]["items"][1]["critical"]
    _, eval_dir = _blind(tmp_path, draft)
    assert not (eval_dir / "codex").exists()
    assert not decision_page.codex_dir_for(eval_dir).exists()


def test_blind_skips_items_carried_over_from_the_previous_round(tmp_path: Path) -> None:
    draft = draft_v2()
    carried = draft["heavy_groups"][0]["items"][0]
    carried.update(rec_by="evaluator", writer_rec="A", against="反対。")
    del carried["writer_view"]
    _, eval_dir = _blind(tmp_path, draft)
    sent = json.loads((eval_dir / "sent" / "items.json").read_text(encoding="utf-8"))["items"]
    assert [s["short"] for s in sent] == ["受け渡しの形（仮置き 2）"]


def draft_v3() -> Data:
    """書いた人の下書き（版 3）。中身は draft_v2 と同じ（D51 第21.3節: 版 2 と同じに扱う）。"""
    data = draft_v2()
    data["format_version"] = 3
    return data


def test_blind_takes_a_v3_draft_like_a_v2_draft(tmp_path: Path) -> None:
    answers = _answers(tmp_path)
    written = {}
    for version, draft in ((2, draft_v2()), (3, draft_v3())):
        source = _write(tmp_path / f"draft_v{version}.json", draft)
        eval_dir = tmp_path / f"eval_v{version}"
        decision_page.blind(source, eval_dir, [answers], random.Random(7))
        folders = (eval_dir, decision_page.codex_dir_for(eval_dir))
        written[version] = {
            (i, name): (folder / name).read_bytes()
            for i, folder in enumerate(folders)
            for name in _files(folder)
        }
    assert written[2] == written[3]


def test_blind_v3_does_not_count_items(tmp_path: Path) -> None:
    # 評価役を呼ぶかは司令塔が数える（仮置き 75 = B）。重い 1 件でも止めず、軽い項目の題も書く。
    draft = draft_v3()
    del draft["heavy_groups"][0]["items"][1]
    _, eval_dir = _blind(tmp_path, draft)
    light = json.loads((eval_dir / "in" / "light_titles.json").read_text(encoding="utf-8"))
    assert light == {"items": [{"key": "a", "title": "軽い項目 a（仮置き 9）"}]}
    sent = json.loads((eval_dir / "sent" / "items.json").read_text(encoding="utf-8"))["items"]
    assert [s["short"] for s in sent] == ["短い名前（仮置き 1）"]


def _v1_draft(_: Data) -> Data:
    return minimal()


def _broken_draft(draft: Data) -> Data:
    del draft["ask"]
    return draft


def _dup_short_draft(draft: Data) -> Data:
    draft["heavy_groups"][0]["items"][1]["short"] = "短い名前（仮置き 1）"
    return draft


@pytest.mark.parametrize(
    ("make", "expected"),
    [
        (_v1_draft, "format_version 2"),
        (_broken_draft, "下書きが検査に通らない"),
        (_dup_short_draft, "short が重なっている"),
    ],
    ids=["v1", "broken", "dup-short"],
)
def test_blind_refuses_bad_drafts(
    tmp_path: Path, make: Callable[[Data], Data], expected: str
) -> None:
    source = _write(tmp_path / "draft.json", make(draft_v2()))
    with pytest.raises(decision_page.StageError, match=expected):
        decision_page.blind(source, tmp_path / "eval", [], random.Random(1))
    assert not (tmp_path / "eval").exists()


def test_blind_refuses_existing_folders(tmp_path: Path) -> None:
    source = _write(tmp_path / "draft.json", draft_v2())
    for folder in (tmp_path / "eval", tmp_path / "eval_codex"):
        folder.mkdir()
        with pytest.raises(decision_page.StageError, match="上書きしません"):
            decision_page.blind(source, tmp_path / "eval", [], random.Random(1))
        folder.rmdir()


def test_blind_refuses_clashing_answer_names(tmp_path: Path) -> None:
    source = _write(tmp_path / "draft.json", draft_v2())
    clash = tmp_path / "items.json"
    clash.write_text("x", encoding="utf-8")
    with pytest.raises(decision_page.StageError, match="重なる"):
        decision_page.blind(source, tmp_path / "eval", [clash], random.Random(1))


def test_strip_section_refs() -> None:
    strip = decision_page.strip_section_refs
    assert strip("案（D51 第20.13節）です") == "案です"
    assert strip("案(第3節)と（推測）") == "案と（推測）"
    assert strip("（model-routing §1.2。設計書 D51 第20.13節（案））") == ""
    assert strip("閉じない（第1節") == "閉じない（第1節"
    assert strip("節と第の無い（括弧）") == "節と第の無い（括弧）"


def _cells(keys: Sequence[str], marks: Sequence[str]) -> list[Data]:
    return [{"key": k, "mark": m} for k, m in zip(keys, marks, strict=True)]


def evaluation(*, second_rec: str = "C", second_critical: bool = True) -> Data:
    """評価役の答え（第20.6節の形）。比較表の欄は記号ごと（並びは下書きと違ってよい）。"""
    axes = decision_page.AXES_ALWAYS
    return {
        "format_version": 1,
        "items": [
            {
                "short": "短い名前（仮置き 1）",
                "compare": [{"axis": a, "cells": _cells("BA", "△◎")} for a in axes],
                "rec": "A",
                "reason": "1 段目で差が付いた。",
                "against": "評価役の反対意見。",
                "weight": "推奨が今の実装と違う。",
                "critical": False,
                "findings": ["説明の誤りの指摘"],
            },
            {
                "short": "受け渡しの形（仮置き 2）",
                "compare": [{"axis": a, "cells": _cells("CAB", "◎○×")} for a in axes],
                "rec": second_rec,
                "reason": "2 段目で差が付いた。",
                "against": "反対意見。",
                "weight": "部品の間の約束を変える。",
                "critical": second_critical,
                "findings": [],
            },
        ],
        "light_raise": [{"key": "a", "why": "設計書を変える"}],
        "facts": [{"claim": "事実", "result": "合っている", "source": "場所"}],
        "opened": ["docs/design/D99.md"],
    }


def _merge(tmp_path: Path, ev: Data, **kwargs: Any) -> tuple[Data, list[str]]:
    source, eval_dir = _blind(tmp_path)
    _write(eval_dir / "out" / "evaluation.json", ev)
    output = tmp_path / "data_1.json"
    notes = decision_page.merge(source, eval_dir, output, **kwargs)
    merged: Data = json.loads(output.read_text(encoding="utf-8"))
    return merged, notes


def test_merge_takes_the_evaluators_view(tmp_path: Path) -> None:
    merged, notes = _merge(tmp_path, evaluation(), codex_skipped="読む範囲を絞れない")
    assert decision_page.check(merged) == []
    first, second = merged["heavy_groups"][0]["items"]
    # 比較表の欄は下書きの選択肢の並び（A, B）に戻す。
    assert [c["mark"] for c in first["compare"][0]["cells"]] == ["◎", "△"]
    assert [c["mark"] for c in second["compare"][0]["cells"]] == ["○", "×", "◎"]
    assert [o.get("rec", False) for o in first["options"]] == [True, False]
    assert first["rec_by"] == "evaluator"
    assert first["writer_rec"] == "A"
    # 推奨が同じなら作業者の意見を消す。
    assert "writer_view" not in first
    assert first["against"] == "評価役の反対意見。"
    assert first["reason"] == "1 段目で差が付いた。"
    assert "critical" not in first
    assert second["writer_rec"] == "C"
    assert second["codex"] == {"skipped": "読む範囲を絞れない"}
    assert any("a（設計書を変える）" in n for n in notes)
    assert any("指摘 1 件" in n for n in notes)


def test_merge_keeps_the_writers_view_when_recommendations_differ(tmp_path: Path) -> None:
    merged, _ = _merge(tmp_path, evaluation(second_rec="B"), codex_skipped="利用上限")
    second = merged["heavy_groups"][0]["items"][1]
    assert second["writer_rec"] == "C"
    assert second["writer_view"] == "C が戻しやすい。"
    assert [o["key"] for o in second["options"] if o.get("rec")] == ["B"]


def test_merge_uses_the_codex_answer(tmp_path: Path) -> None:
    source, eval_dir = _blind(tmp_path)
    _write(eval_dir / "out" / "evaluation.json", evaluation())
    _write(
        eval_dir / "codex" / "answer.json",
        {
            "items": [{"short": "受け渡しの形（仮置き 2）", "rec": "B", "view": "B が良い。"}],
            "cross_conflicts": [],
            "fact_notes": [],
        },
    )
    decision_page.merge(source, eval_dir, tmp_path / "data.json")
    merged = json.loads((tmp_path / "data.json").read_text(encoding="utf-8"))
    assert merged["heavy_groups"][0]["items"][1]["codex"] == {"rec": "B", "view": "B が良い。"}


@pytest.mark.parametrize(
    "items",
    [
        [
            {"short": "受け渡しの形（仮置き 2）", "rec": "A", "view": "A が良い。"},
            {"short": "受け渡しの形（仮置き 2）", "rec": "B", "view": "B が良い。"},
        ],
        [{"short": ["受け渡しの形（仮置き 2）"], "rec": "B", "view": "x"}],
    ],
    ids=["duplicate-short", "unhashable-short"],
)
def test_merge_refuses_a_broken_codex_answer(tmp_path: Path, items: list[Data]) -> None:
    source, eval_dir = _blind(tmp_path)
    _write(eval_dir / "out" / "evaluation.json", evaluation())
    _write(
        eval_dir / "codex" / "answer.json",
        {"items": items, "cross_conflicts": [], "fact_notes": []},
    )
    with pytest.raises(decision_page.StageError, match="Codex の答え"):
        decision_page.merge(source, eval_dir, tmp_path / "data.json")
    assert not (tmp_path / "data.json").exists()


def test_merge_needs_a_codex_answer_or_a_reason(tmp_path: Path) -> None:
    source, eval_dir = _blind(tmp_path)
    _write(eval_dir / "out" / "evaluation.json", evaluation())
    with pytest.raises(decision_page.StageError, match="Codex の答え"):
        decision_page.merge(source, eval_dir, tmp_path / "data.json")
    decision_page.merge(
        source,
        eval_dir,
        tmp_path / "data.json",
        codex_skipped_items=["受け渡しの形（仮置き 2）=説明を直した後は未評価"],
    )


def test_merge_raises_critical_from_the_evaluator(tmp_path: Path) -> None:
    ev = evaluation()
    ev["items"][0]["critical"] = True
    merged, _ = _merge(tmp_path, ev, codex_skipped="評価の後に上げた")
    first = merged["heavy_groups"][0]["items"][0]
    assert first["critical"] is True
    assert first["codex"] == {"skipped": "評価の後に上げた"}


def test_merge_stops_when_the_material_changed(tmp_path: Path) -> None:
    source, eval_dir = _blind(tmp_path)
    _write(eval_dir / "out" / "evaluation.json", evaluation())
    draft = draft_v2()
    draft["heavy_groups"][0]["items"][1]["now"] = "直した後の説明"
    # 推奨の理由など、評価役に渡していない欄を直すだけなら材料は同じ。
    draft["heavy_groups"][0]["items"][0]["reason"] = "書いた人の理由を直した"
    _write(source, draft)
    with pytest.raises(decision_page.StageError, match="受け渡しの形（仮置き 2）"):
        decision_page.merge(source, eval_dir, tmp_path / "data.json", codex_skipped="x")
    assert not (tmp_path / "data.json").exists()


def _drop_last_item(ev: Data) -> None:
    ev["items"].pop()


def _drop_cell(ev: Data) -> None:
    ev["items"][0]["compare"][0]["cells"].pop()


def _reverse_axes(ev: Data) -> None:
    ev["items"][0]["compare"].reverse()


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (_drop_last_item, "評価が無い"),
        (lambda ev: ev["items"][0].update(rec="D"), "rec は選択肢の記号"),
        (_drop_cell, "記号ごとに 1 つずつ"),
        (lambda ev: ev["items"][0].update(short="知らない項目"), "渡していない"),
        (lambda ev: ev["facts"][0].update(result="たぶん"), "facts の 1 番目"),
        (lambda ev: ev["light_raise"][0].update(key="z"), "light_raise の 1 番目"),
        (lambda ev: ev.update(opened="x"), "opened は文の並び"),
        (lambda ev: ev["items"][0].update(note="x"), "欄は"),
        (lambda ev: ev["items"][0].update(against="一つ。二つ。"), "1 文で書く"),
        (_reverse_axes, "先頭 4 行"),
    ],
    ids=[
        "missing-item",
        "rec",
        "cells",
        "short",
        "fact",
        "raise",
        "opened",
        "unknown",
        "sentence",
        "axes",
    ],
)
def test_merge_stops_on_a_wrong_evaluation(
    tmp_path: Path, change: Callable[[Data], object], expected: str
) -> None:
    ev = evaluation()
    change(ev)
    with pytest.raises(decision_page.StageError, match=re.escape(expected)):
        _merge(tmp_path, ev, codex_skipped="x")
    assert not (tmp_path / "data_1.json").exists()


def test_merge_refuses_to_overwrite(tmp_path: Path) -> None:
    source, eval_dir = _blind(tmp_path)
    _write(eval_dir / "out" / "evaluation.json", evaluation())
    output = tmp_path / "data.json"
    output.write_text("前の回", encoding="utf-8")
    with pytest.raises(decision_page.StageError, match="上書きしません"):
        decision_page.merge(source, eval_dir, output, codex_skipped="x")
    assert output.read_text(encoding="utf-8") == "前の回"


def test_merged_page_renders(tmp_path: Path) -> None:
    merged, _ = _merge(tmp_path, evaluation(second_rec="B"), codex_skipped="利用上限")
    page = _render(merged)
    assert "作業者の意見（案を書いた人の推奨は C）" in page
    assert "Codex は未評価（利用上限）" in page


# ---------- 評価の答えの版 2 と --merge の版 3（D51 第21.3節・第21.5節） ----------


def evaluation_v2(*, second_rec: str = "C", raise_a: bool = False) -> Data:
    """評価役の答えの版 2（版 1 に項目ごとの view と最上位の missing を足した形）。"""
    ev = evaluation(second_rec=second_rec, second_critical=False)
    ev["format_version"] = 2
    for item in ev["items"]:
        item["view"] = f"{item['short']} を推す理由。"
    ev["missing"] = []
    if not raise_a:
        ev["light_raise"] = []
    return ev


def _raised_from_a(draft: Data) -> Data:
    """書き直した下書き: 評価役が上げた軽い項目 a を重い項目の形にした物（仮置き 67 = A）。"""
    fixed = copy.deepcopy(draft)
    raised = _heavy("上げた項目（仮置き 9）")
    raised.update(rec_by="writer", writer_view="A が良い。", unevaluated="raised", critical=True)
    raised["weight"] = "評価役が上げた理由: 設計書を変える"
    fixed["heavy_groups"][0]["items"].append(raised)
    del fixed["light"]
    return fixed


def _merge_v3(
    tmp_path: Path,
    ev: Data,
    *,
    draft: Data | None = None,
    fixed: Callable[[Data], Data] | None = None,
    **kwargs: Any,
) -> tuple[Data, list[str]]:
    base = draft_v3() if draft is None else draft
    source, eval_dir = _blind(tmp_path, base)
    _write(eval_dir / "out" / "evaluation.json", ev)
    if fixed is not None:
        source = _write(tmp_path / "draft_1_fixed.json", fixed(base))
    output = tmp_path / "data_1.json"
    kwargs.setdefault("codex_skipped", "読む範囲を絞れない")
    notes = decision_page.merge(source, eval_dir, output, **kwargs)
    merged: Data = json.loads(output.read_text(encoding="utf-8"))
    return merged, notes


def test_merge_v3_same_item_keeps_the_writers_table(tmp_path: Path) -> None:
    merged, notes = _merge_v3(tmp_path, evaluation_v2())
    assert decision_page.check(merged) == []
    assert merged["format_version"] == 3
    first = merged["heavy_groups"][0]["items"][0]
    draft_first = draft_v3()["heavy_groups"][0]["items"][0]
    # 割れない項目: 比較表・推奨の理由・重い理由は書いた人の物、評価役の推す理由を eval_view に。
    assert first["compare"] == draft_first["compare"]
    assert first["reason"] == draft_first["reason"]
    assert first["weight"] == draft_first["weight"]
    assert first["eval_view"] == "短い名前（仮置き 1） を推す理由。"
    assert "writer_view" not in first
    assert first["against"] == "評価役の反対意見。"
    assert first["eval_findings"] == ["説明の誤りの指摘"]
    assert (first["rec_by"], first["writer_rec"]) == ("evaluator", "A")
    assert any("指摘 1 件を、ページの「評価役の指摘」の行に写した" in n for n in notes)


def test_merge_v3_split_item_takes_the_evaluators_table(tmp_path: Path) -> None:
    merged, _ = _merge_v3(tmp_path, evaluation_v2(second_rec="B"))
    second = merged["heavy_groups"][0]["items"][1]
    # 割れた項目: 比較表（下書きの並びに戻す）・推奨の理由・重い理由は評価役の物。
    # eval_view は書かない。
    assert [c["mark"] for c in second["compare"][0]["cells"]] == ["○", "×", "◎"]
    assert second["reason"] == "2 段目で差が付いた。"
    assert second["weight"] == "部品の間の約束を変える。"
    assert second["writer_view"] == "C が戻しやすい。"
    assert "eval_view" not in second
    # 指摘が 0 件の項目には eval_findings を書かない。
    assert "eval_findings" not in second
    assert [o["key"] for o in second["options"] if o.get("rec")] == ["B"]
    assert second["codex"] == {"skipped": "読む範囲を絞れない"}


def test_merge_v3_writes_every_finding_verbatim(tmp_path: Path) -> None:
    ev = evaluation_v2(second_rec="B")
    findings = ["<b>一字も</b> 変えない `x`。", "あ" * 1000, "三つ目"]
    ev["items"][1]["findings"] = findings
    merged, _ = _merge_v3(tmp_path, ev)
    assert merged["heavy_groups"][0]["items"][1]["eval_findings"] == findings


def test_merge_v3_passes_raised_items(tmp_path: Path) -> None:
    merged, notes = _merge_v3(tmp_path, evaluation_v2(raise_a=True), fixed=_raised_from_a)
    assert decision_page.check(merged) == []
    raised = merged["heavy_groups"][0]["items"][2]
    # 上げた項目は渡した材料との比べから外し、そのまま通す（仮置き 78 = A）。
    assert raised == _raised_from_a(draft_v3())["heavy_groups"][0]["items"][2]
    assert any("上げた項目 1 件" in n for n in notes)
    assert any("a（設計書を変える）" in n for n in notes)


def test_merged_v3_page_renders(tmp_path: Path) -> None:
    merged, _ = _merge_v3(tmp_path, evaluation_v2(raise_a=True), fixed=_raised_from_a)
    page = _render(merged)
    # 渡した 2 件は割れない項目、上げた 1 件は札つき。
    assert page.count(decision_page.AGREED) == 2
    assert "作業者の意見" not in page
    assert decision_page.RAISED_CRITICAL in page
    assert "<li>説明の誤りの指摘</li>" in page


@pytest.mark.parametrize(
    ("raise_a", "fixed"),
    [(True, None), (False, _raised_from_a)],
    ids=["raised-missing", "raised-extra"],
)
def test_merge_v3_stops_when_the_raised_count_differs(
    tmp_path: Path, raise_a: bool, fixed: Callable[[Data], Data] | None
) -> None:
    with pytest.raises(decision_page.StageError, match="数が違う"):
        _merge_v3(tmp_path, evaluation_v2(raise_a=raise_a), fixed=fixed)
    assert not (tmp_path / "data_1.json").exists()


def test_merge_v3_stops_on_a_page_without_the_evaluator(tmp_path: Path) -> None:
    def not_called(draft: Data) -> Data:
        changed = copy.deepcopy(draft)
        changed["heavy_groups"][0]["items"][0]["unevaluated"] = "not_called"
        return changed

    with pytest.raises(decision_page.StageError, match="not_called"):
        _merge_v3(tmp_path, evaluation_v2(), fixed=not_called)


def test_merge_v3_checks_raised_keys_against_the_passed_titles(tmp_path: Path) -> None:
    source, eval_dir = _blind(tmp_path, draft_v3())
    # 2 件以下で呼ぶページ: 司令塔が --blind の後に題のファイルを空にする（第21.7節）。
    (eval_dir / "in" / "light_titles.json").write_text('{"items": []}', encoding="utf-8")
    _write(eval_dir / "out" / "evaluation.json", evaluation_v2(raise_a=True))
    fixed = _write(tmp_path / "draft_1_fixed.json", _raised_from_a(draft_v3()))
    with pytest.raises(decision_page.StageError, match="light_raise の 1 番目"):
        decision_page.merge(fixed, eval_dir, tmp_path / "data_1.json", codex_skipped="x")


def test_merge_v3_stops_when_the_material_changed(tmp_path: Path) -> None:
    def changed(draft: Data) -> Data:
        fixed = _raised_from_a(draft)
        # 評価役に渡した項目の説明は直さない（仮置き 65 = B）。直せば止まる。
        fixed["heavy_groups"][0]["items"][0]["now"] = "直した説明"
        return fixed

    with pytest.raises(decision_page.StageError, match="短い名前（仮置き 1）"):
        _merge_v3(tmp_path, evaluation_v2(raise_a=True), fixed=changed)


def test_merge_v3_reports_missing_questions(tmp_path: Path) -> None:
    ev = evaluation_v2()
    ev["missing"] = [{"title": "控えをいつ消すか", "why": "決めていない"}]
    _, notes = _merge_v3(tmp_path, ev)
    assert any("抜けた問い" in n and "控えをいつ消すか（決めていない）" in n for n in notes)


def test_merge_v3_keeps_items_carried_from_the_previous_round(tmp_path: Path) -> None:
    draft = draft_v3()
    carried = draft["heavy_groups"][0]["items"][0]
    carried.update(
        rec_by="evaluator",
        writer_rec="A",
        against="前の回の反対意見。",
        eval_view="前の回の理由。",
        eval_findings=["前の回の指摘"],
    )
    del carried["writer_view"]
    ev = evaluation_v2()
    del ev["items"][0]
    merged, _ = _merge_v3(tmp_path, ev, draft=draft)
    assert merged["heavy_groups"][0]["items"][0] == carried


def _no_view(ev: Data) -> None:
    del ev["items"][0]["view"]


def _v1_answer(ev: Data) -> None:
    ev["format_version"] = 1
    del ev["missing"]
    for item in ev["items"]:
        del item["view"]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (_no_view, "欄は"),
        (lambda ev: ev["items"][0].update(view="  "), "view は空でない文"),
        (lambda ev: ev["items"][0].update(view=["x"]), "view は空でない文"),
        (lambda ev: ev["items"][0].update(view="一。二。三。"), "1〜2 文で書く"),
        (lambda ev: ev["items"][0].update(view="あ" * 201), "200 字以内"),
        (lambda ev: ev.update(missing={}), "missing は並びで書く"),
        (lambda ev: ev.update(missing=[{"title": "x"}]), "missing の 1 番目"),
        (lambda ev: ev.update(missing=[{"title": " ", "why": "y"}]), "missing の 1 番目"),
        (_v1_answer, "format_version は 2"),
        (lambda ev: ev.update(note="x"), "知らない欄 'note'"),
    ],
    ids=[
        "no-view",
        "blank-view",
        "view-type",
        "view-sentences",
        "view-long",
        "missing-type",
        "missing-shape",
        "missing-blank",
        "v1-answer",
        "unknown",
    ],
)
def test_merge_v3_stops_on_a_wrong_evaluation(
    tmp_path: Path, change: Callable[[Data], object], expected: str
) -> None:
    ev = evaluation_v2()
    change(ev)
    with pytest.raises(decision_page.StageError, match="評価役の答えの形が違う") as excinfo:
        _merge_v3(tmp_path, ev)
    assert expected in str(excinfo.value)
    assert not (tmp_path / "data_1.json").exists()


# main（cddeba85）の assets/eval_task.md の要約値。
# 版 2 の下書き用のひな形は一字も変えずに写す（第21.5節）。
EVAL_TASK_V1_SHA256: Final = "c56c36338ceb27710379c8addb6f9115ab637416bf7f1a0ff83050d983ecea7d"


def test_eval_task_v1_is_the_old_template() -> None:
    raw = (SKILL_DIR / "assets" / "eval_task_v1.md").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == EVAL_TASK_V1_SHA256


@pytest.mark.parametrize(("name", "version"), [("eval_task_v1.md", 1), ("eval_task.md", 2)])
def test_eval_task_example_matches_the_answer_version(name: str, version: int) -> None:
    # 依頼の文の返す物の例が、その版の答えとして道具の確かめに通る（値は架空）。
    text = (SKILL_DIR / "assets" / name).read_text(encoding="utf-8")
    match = re.search(r"```json\n(.*?)\n```", text, flags=re.S)
    assert match is not None
    example = json.loads(match.group(1))
    short = example["items"][0]["short"]
    sent = {short: {"short": short, "options": [{"key": "A"}, {"key": "B"}]}}
    assert decision_page._check_evaluation(example, sent, {"a"}, version) == []


def test_evaluation_schema_has_both_versions() -> None:
    schema = json.loads((SKILL_DIR / "assets" / "evaluation.schema.json").read_text("utf-8"))
    defs = schema["$defs"]
    assert defs["answer_v1"]["properties"]["format_version"] == {"const": 1}
    assert defs["answer_v2"]["properties"]["format_version"] == {"const": 2}
    v1_fields = set(defs["item_v1"]["properties"])
    assert v1_fields == set(decision_page.EVAL_ITEM_FIELDS)
    assert set(defs["item_v2"]["properties"]) == set(decision_page.EVAL_ITEM_FIELDS_V2)
    assert set(defs["answer_v1"]["properties"]) == set(decision_page.EVAL_FIELDS)
    assert set(defs["answer_v2"]["properties"]) == set(decision_page.EVAL_FIELDS_V2)


def test_main_runs_the_stage_commands_for_a_v3_draft(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = _write(tmp_path / "draft.json", draft_v3())
    eval_dir = tmp_path / "eval"
    assert decision_page.main(["--blind", str(source), str(eval_dir)]) == 0
    # 知らせの文は変えない（仮置き 75 = B。版でひな形を選ぶのは Skill の手順）。
    assert "次: in/task.md を assets/eval_task.md から作り" in capsys.readouterr().out
    _write(eval_dir / "out" / "evaluation.json", evaluation_v2())
    output = tmp_path / "data.json"
    args = ["--merge", str(source), str(eval_dir), str(output), "--codex-skipped", "利用上限"]
    assert decision_page.main(args) == 0
    assert decision_page.main(["--check", str(output)]) == 0
    assert decision_page.main([str(output), str(tmp_path / "page.html")]) == 0


def test_merge_v2_draft_still_wants_the_v1_answer(tmp_path: Path) -> None:
    # 版 2 の下書きの道は v0.3.2 のまま。版 2 の答えは「評価役の答えの形が違う」で止める。
    with pytest.raises(decision_page.StageError, match="format_version は 1"):
        _merge(tmp_path, evaluation_v2(), codex_skipped="x")


def test_scan_finds_the_markers(tmp_path: Path) -> None:
    folder = tmp_path / "codex"
    folder.mkdir()
    (folder / "prompt.md").write_text(
        "一行目\n/Users/someone/x\n~/odyssey\nruns/abc と metadata/ は別\n"
        "data/raw\nresearch/loops/1\nresearch/ledger.jsonl\ndocs/data/x\ndocs/status/y\n"
        "example-user の名前\n",
        encoding="utf-8",
    )
    (folder / "extra.txt").write_text("x", encoding="utf-8")
    hits = decision_page.scan(folder, home_name="example-user")
    assert hits == [
        "extra.txt: 材料の prompt.md のほかの物がある",
        "prompt.md:2: /Users/",
        "prompt.md:3: ~/",
        "prompt.md:4: runs/",
        "prompt.md:5: data/",
        "prompt.md:6: research/loops/",
        "prompt.md:7: research/*.jsonl",
        "prompt.md:8: data/・docs/data/",
        "prompt.md:9: docs/status/",
        "prompt.md:10: 人間のアカウントの名前（ホームのフォルダの名前）",
    ]


def test_scan_passes_a_clean_folder(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = tmp_path / "codex"
    folder.mkdir()
    (folder / "prompt.md").write_text("架空の材料だけ。\n", encoding="utf-8")
    assert decision_page.scan(folder, home_name="example-user") == []
    assert decision_page.main(["--scan", str(tmp_path / "missing")]) == 1
    assert "フォルダでない" in capsys.readouterr().out


def test_main_runs_the_stage_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = _write(tmp_path / "draft.json", draft_v2())
    eval_dir = tmp_path / "eval"
    assert decision_page.main(["--blind", str(source), str(eval_dir)]) == 0
    assert "書きました" in capsys.readouterr().out
    assert decision_page.main(["--blind", str(source), str(eval_dir)]) == 1
    assert "上書きしません" in capsys.readouterr().out
    _write(eval_dir / "out" / "evaluation.json", evaluation())
    output = tmp_path / "data.json"
    args = ["--merge", str(source), str(eval_dir), str(output), "--codex-skipped", "利用上限"]
    assert decision_page.main(args) == 0
    assert decision_page.main(["--check", str(output)]) == 0


@pytest.mark.parametrize(
    "argv",
    [
        ["--blind", "a.json"],
        ["--merge", "a.json", "b"],
        ["--scan"],
        ["--check", "a.json", "--answers", "x.md"],
        ["--blind", "a.json", "b", "--codex-skipped", "x"],
        ["--check", "--scan", "a"],
        ["a.json", "b.html", "c"],
    ],
)
def test_main_rejects_wrong_arguments(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        decision_page.main(argv)
    assert excinfo.value.code == 2


# ---------- 評価役の定義と model-routing（D51 第20.13節） ----------

REPO_ROOT: Final = SKILL_DIR.parents[2]
EVALUATOR: Final = REPO_ROOT / ".claude" / "agents" / "decision-evaluator.md"
MODEL_ROUTING: Final = REPO_ROOT / ".claude" / "skills" / "model-routing" / "SKILL.md"


def _evaluator() -> tuple[dict[str, Any], str]:
    text = EVALUATOR.read_text(encoding="utf-8")
    matched = re.match(r"\A---\n(?P<front>.*?)\n---\n(?P<body>.*)\Z", text, re.DOTALL)
    assert matched is not None
    front = yaml.safe_load(matched["front"])
    assert isinstance(front, dict)
    return front, matched["body"]


def _tool_set(value: object) -> set[str]:
    return {t.strip() for t in str(value).split(",")}


def test_evaluator_definition_matches_the_design() -> None:
    front, body = _evaluator()
    assert set(front) == {"name", "description", "model", "tools"}
    assert front["name"] == "decision-evaluator"
    assert front["model"] == "fable"
    assert _tool_set(front["tools"]) == {"Read", "Glob", "Grep", "Write"}
    for place in (
        "`runs/`",
        "`data/`",
        "`research/loops/`",
        "`docs/data/`",
        "`.claude/worktrees/`",
    ):
        assert place in body
    assert "out/evaluation.json" in body
    assert "成績を読まない" in body
    # 推す理由の短い文と抜けた問い（第21.9節）。依頼の文の例に欄があるときだけ。
    assert "抜けた問い" in front["description"]
    assert "`view`" in body
    assert "`missing`" in body
    assert "依頼の文の返す物の例" in body


def _evaluation_reference() -> str:
    return (SKILL_DIR / "reference" / "evaluation.md").read_text(encoding="utf-8")


def test_skill_launch_command_matches_the_definition() -> None:
    skill = _evaluation_reference()
    assert "--agent decision-evaluator" in skill
    assert "CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 CLAUDE_CODE_DISABLE_CLAUDE_MDS=1" in skill
    tools = re.search(r'--tools "(?P<tools>[^"]+)"', skill)
    assert tools is not None
    front, _ = _evaluator()
    assert set(tools["tools"].split(",")) == _tool_set(front["tools"])
    denied = re.search(r'--disallowedTools "(?P<rules>[^"]+)"', skill)
    assert denied is not None
    rules = denied["rules"].split(",")
    for rule in (
        "Read(./runs/**)",
        "Read(./data/**)",
        "Read(./research/*.jsonl)",
        "Read(./research/loops/**)",
        "Read(./docs/data/**)",
        "Read(./docs/status/**)",
        "Read(./.claude/worktrees/**)",
        "Read(<EVAL>/codex/**)",
        "Read(<EVAL>/sent/**)",
    ):
        assert rule in rules


def test_skill_body_stays_short_and_points_to_the_references() -> None:
    skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    # 会話の圧縮の後に残るのは先頭の 5,000 トークンだけ（D51 第4.3節の 2026-12-28 の注記）。
    # 2026-12-28 の実測は 6,253 字で 4,869 トークン。上限を上げる前に、トークン数を測り直す。
    assert len(skill) <= 6300
    for path in sorted((SKILL_DIR / "reference").glob("*.md")):
        assert f"(reference/{path.name})" in skill
    # ほかの文書が番号で指す節（方針 §6.1 の第1節・第5節、評価役の定義の第9節）。
    assert "## 1. 使う場面と、問い方の選び方" in skill
    assert "## 5. 重い・軽いの分け方" in skill
    assert "## 9. 評価の段" in skill


def test_skill_describes_the_v3_steps() -> None:
    skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    evaluation = _evaluation_reference()
    items = (SKILL_DIR / "reference" / "items.md").read_text(encoding="utf-8")
    # 評価役を呼ぶかは司令塔が数え、呼ばないページは印を手で足して検査する（D51 第21.7節）。
    assert '"unevaluated": "not_called"' in skill
    assert '"unevaluated": "not_called"' in evaluation
    assert '{"items": []}' in evaluation
    assert "assets/eval_task.md" in evaluation
    assert "draft_<回>_fixed.json" in evaluation
    assert "draft_<回>_fixed.json" in items
    assert "evaluator_usage.md" in evaluation
    # 消した文（第21.9節）。
    for removed in ("重い項目が 0 件の回も通す", "その項目だけ評価役にもう 1 回渡す"):
        assert removed not in skill + evaluation + items


def test_new_examples_cover_the_v3_states() -> None:
    def items(name: str) -> list[Data]:
        data = json.loads((SKILL_DIR / "examples" / name).read_text(encoding="utf-8"))
        assert data["format_version"] == 3
        return [i for g in data["heavy_groups"] for i in g["items"]]

    called = items("sample_v3_called.json")
    assert any(
        i.get("writer_rec") not in (None, _rec(i)) and i.get("eval_findings") for i in called
    )
    assert any(i.get("writer_rec") == _rec(i) and i.get("eval_view") for i in called)
    assert any(i.get("unevaluated") == "raised" and i.get("critical") for i in called)
    not_called = items("sample_v3_not_called.json")
    assert sum(i.get("unevaluated") == "not_called" for i in not_called) == 2
    assert sum(i.get("rec_by") == "evaluator" for i in not_called) == 1


def _rec(item: Data) -> str:
    return str(next(o["key"] for o in item["options"] if o.get("rec")))


def test_model_routing_lists_the_evaluator() -> None:
    text = MODEL_ROUTING.read_text(encoding="utf-8")
    table = text[: text.index("### 1.1 ")]
    row = next((line for line in table.splitlines() if "**評価役**" in line), None)
    assert row is not None
    assert "Fable" in row
    assert "decision-evaluator" in row
    # 呼ぶ条件と 1 ページ 1 回、推す理由の短い文と抜けた問い（D51 第21.9節）。
    for words in ("3 件以上", "1 ページ 1 回", "推す理由の短い文", "抜けた問い"):
        assert words in row
    assert "確認ページの評価役（§1 の表。D51 第20.13節）だけ" in text
    # §1.1〜§1.3 は変えない（新しい小節を足さない。仮置き 39）。
    assert "### 1.4 " not in text
