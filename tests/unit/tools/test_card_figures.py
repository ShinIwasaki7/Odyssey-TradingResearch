"""規則の模式図の台本・機械の検査・描くツール（D41 §4.2〜§4.4。実装 PR 2）のテスト。

人工のカード（`tests.fixtures.hypothesis_cards` の既定のカードと、それに市場の状態の部品を
足したもの）と、人工の台本だけを使う。値動きはすべて架空。
"""

from __future__ import annotations

import copy
import html
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.fixtures.hypothesis_cards import card_bytes, card_data
from tools.cards import figure_script, figures
from tools.cards.figure_script import (
    FIGURE_KEYS,
    MAX_BARS,
    card_numbers,
    card_sentences,
    card_sha256,
    check,
)
from tools.cards.figures import figure_svg, figures_html, synth_bars
from tools.ops.hypothesis_cards.card import parse_card

CARD_ID = "h-20261120-dual-ema"


def _script() -> dict[str, Any]:
    """既定のカード（市場の状態の役割が無い）に合う台本。"""
    return {
        "schema_version": 1,
        "card": CARD_ID,
        "figures": {
            "market_state": {"absent": "この戦略には市場の状態の条件が無い"},
            "entry": {
                "title": "短い EMA が長い EMA を上に抜けたら買う",
                "timeframe": "1h",
                "path": [[0, 62], [10, 48], [18, 30], [26, 38], [34, 58], [44, 72]],
                "marks": [
                    {"kind": "average", "period": 20, "method": "EMA", "label": "短い EMA"},
                    {"kind": "average", "period": 50, "method": "SMA"},
                    {"kind": "trough", "at": 18, "label": "谷1"},
                    {"kind": "entry", "at": 34, "value": 58},
                    {"kind": "number", "n": 1, "at": 26, "value": 38, "place": "below"},
                    {"kind": "number", "n": 2, "at": 34, "value": 58},
                ],
                "steps": [
                    {
                        "text": "1 時間足の短い EMA（期間 20）と長い EMA（期間 50 か 100）",
                        "components": ["fast_ema", "slow_ema"],
                    },
                    {
                        "text": "短い EMA が長い EMA を上に抜けたら成行で買う",
                        "components": ["entry_trigger", "entry_order"],
                    },
                ],
            },
            "exit": {
                "title": "直近の安値に損切り、R 倍に利確",
                "timeframe": "1h",
                "path": [[0, 40], [6, 28], [12, 44], [26, 66], [30, 62]],
                "marks": [
                    {"kind": "trough", "at": 6, "label": "安値"},
                    {"kind": "level", "value": 28, "start": 6, "end": 30, "style": "stop"},
                    {"kind": "level", "value": 68, "start": 12, "end": 30, "style": "target"},
                    {"kind": "span", "at": 13, "low": 28, "high": 44, "label": "1R"},
                    {"kind": "stairs", "points": [[6, 28], [20, 40]], "label": "損切り"},
                    {"kind": "band", "start": 12, "end": 20, "low": 30, "high": 50},
                    {"kind": "shade", "start": 0, "end": 5, "tone": "deny", "label": "待つ"},
                    {"kind": "line", "from": [6, 28], "to": [26, 66], "label": "上げ"},
                    {"kind": "exit", "at": 26, "value": 66},
                    {"kind": "number", "n": 1, "at": 6, "value": 28, "place": "center"},
                    {"kind": "number", "n": 2, "at": 21, "value": 68, "place": "above"},
                ],
                "steps": [
                    {
                        "text": "直近 20 本の安値を損切りにする",
                        "components": ["stop_level", "initial_stop"],
                    },
                    {
                        "text": "損切りの幅の 1.5 倍か 3.0 倍に利確を置く",
                        "components": ["take_profit"],
                    },
                ],
            },
        },
    }


def _dump(script: dict[str, Any]) -> bytes:
    return yaml.safe_dump(script, allow_unicode=True, sort_keys=False).encode("utf-8")


def _card() -> bytes:
    return card_bytes(card_data())


def _failures(script: dict[str, Any], card: bytes | None = None, **kwargs: Any) -> list[str]:
    result = check(_dump(script), card if card is not None else _card(), fill_sha=True, **kwargs)
    return [failure.item + ": " + failure.detail for failure in result.failures]


def _market_state_card() -> bytes:
    """市場の状態の役割（日足の陽線のときだけ買う）を足した人工のカード。"""
    data = card_data()
    d1 = "GBPUSD/1d_ny17/bid"
    on_d1 = [{"name": "d1", "when": "bar_close", "series": d1}]
    data["strategy"]["components"].extend(
        [
            {
                "instance_id": "daily_up",
                "component": "price_compare",
                "component_version": 2,
                "inputs": {"left": [f"market:{d1}:CLOSE"], "right": [f"market:{d1}:OPEN"]},
                "parameters": {"operator": {"type": "STR", "value": "GT"}},
                "triggers": copy.deepcopy(on_d1),
            },
            {
                "instance_id": "no_short",
                "component": "constant_condition",
                "component_version": 1,
                "parameters": {"value": {"type": "BOOL", "value": False}},
                "triggers": copy.deepcopy(on_d1),
            },
            {
                "instance_id": "market_state",
                "component": "permission_from_condition",
                "component_version": 2,
                "inputs": {
                    "long_allowed": ["output:daily_up.condition"],
                    "short_allowed": ["output:no_short.condition"],
                },
                "triggers": copy.deepcopy(on_d1),
            },
        ]
    )
    data["strategy"]["roles"]["market_state"] = "market_state.permission"
    return card_bytes(data)


def _market_state_figure() -> dict[str, Any]:
    return {
        "title": "日足が陽線のときだけ買う",
        "timeframe": "1d_ny17",
        "path": [[0, 40], [8, 70], [12, 60]],
        "marks": [
            {"kind": "shade", "start": 0, "end": 8, "tone": "allow"},
            {"kind": "number", "n": 1, "at": 8, "value": 70},
        ],
        "steps": [
            {
                "text": "日足の終値が始値より上の間だけ買ってよい。売りはしない",
                "components": ["market_state", "daily_up", "no_short"],
            }
        ],
    }


# --- 合格と SHA-256 -------------------------------------------------------------------------


def test_a_matching_script_passes_and_gets_the_card_sha256() -> None:
    result = check(_dump(_script()), _card(), fill_sha=True)
    assert result.ok, result.failures
    assert result.script is not None
    assert result.script.card_sha256 == card_sha256(_card())
    assert [figure.key for figure in result.script.figures] == list(FIGURE_KEYS)


def test_the_writers_sha256_is_discarded_when_filling() -> None:
    script = _script()
    script["card_sha256"] = "0" * 64
    assert check(_dump(script), _card(), fill_sha=True).ok


def test_stored_mode_compares_the_scripts_sha256_with_the_current_card() -> None:
    script = _script()
    assert any("card_sha256" in text for text in _stored(script))
    script["card_sha256"] = card_sha256(_card())
    assert _stored(script) == []
    changed = card_data()
    changed["prediction"] = "別の予想"
    assert any("card_sha256" in text for text in _stored(script, card_bytes(changed)))


def _stored(script: dict[str, Any], card: bytes | None = None) -> list[str]:
    result = check(_dump(script), card or _card(), fill_sha=False)
    return [str(failure) for failure in result.failures]


def test_the_card_id_must_match() -> None:
    script = _script()
    script["card"] = "h-20261120-other"
    assert any(text.startswith("card: 台本の card") for text in _failures(script))


def test_an_unreadable_card_is_a_card_failure() -> None:
    result = check(_dump(_script()), b"schema_version: 1\n", fill_sha=True)
    assert not result.ok
    assert result.failures[0].item == "card"


# --- 形 -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda s: s.update(extra=1), "知らない項目 extra"),
        (lambda s: s.update(schema_version=2), "schema_version"),
        (lambda s: s["figures"].pop("exit"), "exit が無い"),
        (lambda s: s["figures"]["entry"].pop("steps"), "項目が無い steps"),
        (lambda s: s["figures"]["entry"]["marks"].append({"kind": "arrow"}), "知らない記号"),
        (
            lambda s: s["figures"]["entry"]["marks"].append({"kind": "peak", "at": 10}),
            "項目が無い label",
        ),
        (
            lambda s: s["figures"]["entry"]["marks"].append(
                {"kind": "peak", "at": 10, "label": "山", "date": "2020-01-01"}
            ),
            "知らない項目 date",
        ),
        (
            lambda s: s["figures"]["exit"]["marks"][1].update(style="dotted"),
            "のどれでもない",
        ),
        (lambda s: s["figures"]["entry"]["path"].reverse(), "最初の点の足の番号が 0 でない"),
        (lambda s: s["figures"]["entry"].update(path=[[0, 1]]), "2 つ以上の並びでない"),
        (lambda s: s["figures"]["entry"].update(title="改行\nあり"), "改行"),
        (lambda s: s["figures"]["entry"]["steps"][0].update(components=[]), "components"),
    ],
)
def test_form_failures(change: Any, expected: str) -> None:
    script = _script()
    change(script)
    texts = _failures(script)
    assert any(expected in text for text in texts), texts
    assert all(text.startswith("form: ") for text in texts)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda s: s["figures"]["entry"]["path"].append([50, float("nan")]), "path"),
        (lambda s: s["figures"]["exit"]["marks"][1].update(value=float("nan")), "数でない"),
        (lambda s: s["figures"]["exit"]["marks"][1].update(value=10**400), "数でない"),
        (lambda s: s["figures"]["entry"]["path"].append([50, 10**400]), "path"),
        (lambda s: s["figures"]["exit"]["marks"][1].update(style=["stop"]), "のどれでもない"),
        (lambda s: s["figures"]["exit"]["marks"][1].update(style={"a": 1}), "のどれでもない"),
        (lambda s: s.update(schema_version=True), "schema_version"),
        (
            lambda s: s["figures"]["exit"]["steps"][0].update(text="直近 2​0 本の安値"),
            "書式の文字",
        ),
    ],
)
def test_odd_values_fail_without_raising(change: Any, expected: str) -> None:
    script = _script()
    change(script)
    texts = _failures(script)
    assert texts and all(text.startswith("form: ") for text in texts), texts
    assert any(expected in text for text in texts), texts


def test_a_writers_odd_card_sha256_is_discarded_when_filling() -> None:
    script = _script()
    script["card_sha256"] = 123
    assert _failures(script) == []
    assert any("card_sha256" in text for text in _stored(script))


def test_yaml_on_is_not_a_placement() -> None:
    raw = _dump(_script()).replace(b"place: center", b"place: on")
    result = check(raw, _card(), fill_sha=True)
    assert [failure.item for failure in result.failures] == ["form"]


def test_text_that_is_not_yaml_is_a_form_failure() -> None:
    result = check(b"schema_version: 1\nfigures: [\n", _card(), fill_sha=True)
    assert [failure.item for failure in result.failures] == ["form"]


# --- 網羅と役割 -----------------------------------------------------------------------------


def test_every_component_must_appear_in_a_step() -> None:
    script = _script()
    script["figures"]["exit"]["steps"][1]["components"] = ["initial_stop"]
    assert any("take_profit" in text for text in _failures(script))


def test_a_step_cannot_name_a_component_outside_the_card() -> None:
    script = _script()
    script["figures"]["exit"]["steps"][1]["components"].append("ghost")
    assert any("カードに無い部品 ghost" in text for text in _failures(script))


def test_a_figure_whose_steps_name_only_other_roles_fails() -> None:
    script = _script()
    exit_steps = script["figures"]["exit"]["steps"]
    entry_steps = script["figures"]["entry"]["steps"]
    exit_steps[0]["components"], entry_steps[1]["components"] = (
        entry_steps[1]["components"],
        exit_steps[0]["components"],
    )
    exit_steps[1]["components"] = ["entry_order"]
    entry_steps[0]["components"].append("take_profit")
    texts = _failures(script)
    assert any("出口の図: 文がこの図の役割の部品を 1 つも指していない" in t for t in texts), texts


def test_absent_is_only_for_a_figure_without_role_components() -> None:
    script = _script()
    texts = _failures(script, _market_state_card())
    assert any("市場の状態の図: カードに役割の部品があるのに absent" in t for t in texts)
    script["figures"]["market_state"] = _market_state_figure()
    assert _failures(script, _market_state_card()) == []
    assert any("役割の部品が無いのに図を描いている" in t for t in _failures(script))


# --- 番号 -----------------------------------------------------------------------------------


def test_number_circles_and_steps_are_one_to_one() -> None:
    script = _script()
    script["figures"]["entry"]["marks"].append({"kind": "number", "n": 2, "at": 1, "value": 50})
    assert any(text.startswith("numbering: 入る合図の図") for text in _failures(script))
    script = _script()
    script["figures"]["exit"]["marks"] = [
        mark for mark in script["figures"]["exit"]["marks"] if mark.get("n") != 2
    ]
    assert any(text.startswith("numbering: 出口の図") for text in _failures(script))


# --- 数の照らし合わせ -----------------------------------------------------------------------


def test_a_number_outside_the_card_fails() -> None:
    script = _script()
    script["figures"]["exit"]["steps"][1]["text"] = "損切りの幅の 2.5 倍に利確を置く"
    texts = _failures(script)
    assert texts == ["numbers: 出口の図の文 2: カードに無い数 2.5"]


def test_numbers_in_titles_and_mark_labels_are_checked() -> None:
    script = _script()
    script["figures"]["entry"]["title"] = "EMA 21 を上に抜けたら買う"
    script["figures"]["exit"]["marks"][3]["label"] = "７R"
    texts = _failures(script)
    assert "numbers: 入る合図の図の見出し: カードに無い数 21" in texts
    assert any("記号 4（span）の名前: カードに無い数 7" in text for text in texts)


def test_the_cards_timeframe_words_and_swing_name_digits_are_not_checked() -> None:
    script = _script()
    script["figures"]["entry"]["steps"][0]["text"] = "1時間足と 1 時間足の短い EMA（期間 20）"
    script["figures"]["entry"]["marks"][2]["label"] = "谷7"
    assert _failures(script) == []


def test_timeframe_words_the_card_does_not_read_are_checked() -> None:
    script = _script()
    script["figures"]["entry"]["steps"][0]["text"] = "15 分足と 37時間足の短い EMA（期間 20）"
    texts = _failures(script)
    assert texts == ["numbers: 入る合図の図の文 1: カードに無い数 15, 37"]


def test_kanji_counts_must_be_written_in_digits() -> None:
    script = _script()
    for text, found in (
        ("損切りの幅の三倍に利確を置く", "三"),
        ("損切りの幅の三 倍に利確を置く", "三"),
        ("三として利確を置く", "三"),
        ("直近二十の安値", "二十"),
    ):
        script["figures"]["exit"]["steps"][1]["text"] = text
        assert any(f"漢数字 {found}" in t for t in _failures(script)), text
    script["figures"]["exit"]["steps"][1]["text"] = "同一の足で一致したら 1.5 倍か 3.0 倍に利確"
    assert _failures(script) == []


@pytest.mark.parametrize(
    "text",
    [
        "損切りの幅の .20 倍",
        "-1.5 倍",
        "+20 本",
        "直近 −20 本",
        "20-50 本",
        "1/3 の位置",
        "3e1 本",
        "1同一.5 倍",
        "1⁄3 の位置",
        "1∕3 の位置",
        "1÷3 の位置",
        "1⧸3 の位置",
        "1,000 本",
        "2×3 本",
    ],
)
def test_numbers_with_a_leading_point_or_a_sign_fail(text: str) -> None:
    script = _script()
    script["figures"]["exit"]["steps"][1]["text"] = text
    assert any("対応しない数の表記" in t for t in _failures(script)), text


@pytest.mark.parametrize("numeral", ["零", "廿", "伍", "萬", "壹", "參", "陸", "佰", "仟"])
def test_rare_kanji_numerals_fail(numeral: str) -> None:
    script = _script()
    script["figures"]["exit"]["steps"][1]["text"] = f"直近{numeral}本の安値"
    assert any(f"漢数字 {numeral}" in t for t in _failures(script))


@pytest.mark.parametrize(
    "text",
    [
        "長い EMA の期間は 50 / 100、短い EMA は 20",
        "長い EMA の期間は 50、100（探索する値）",
        "期間 50〜100 の EMA と 20 の EMA",
        "期間（20）の EMA と（50）の EMA",
    ],
)
def test_allowed_separators_between_numbers_pass(text: str) -> None:
    script = _script()
    script["figures"]["entry"]["steps"][0]["text"] = text
    assert _failures(script) == []


def test_a_yaml_value_that_cannot_be_built_is_a_form_failure() -> None:
    raw = _dump(_script()).replace(b"timeframe: 1h", b"timeframe: 2026-13-01", 1)
    result = check(raw, _card(), fill_sha=True)
    assert [failure.item for failure in result.failures] == ["form"]


def test_an_unexpected_error_inside_the_check_is_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("想定外")

    monkeypatch.setattr(figure_script, "_check_scale", broken)
    result = check(_dump(_script()), _card(), fill_sha=True)
    assert [str(failure) for failure in result.failures] == [
        "台本の形: 台本を検査できない（RuntimeError）"
    ]


@pytest.mark.parametrize("place", ["below", "above"])
def test_number_circles_and_labels_stay_inside_the_figure(place: str) -> None:
    script = _script()
    low = place == "below"
    script["figures"]["exit"].update(
        path=[[0, 80], [5, 20], [10, 80]] if low else [[0, 20], [5, 80], [10, 20]],
        marks=[
            {"kind": "trough" if low else "peak", "at": 5, "label": "直近 20 本の安値"},
            {"kind": "level", "value": 20 if low else 80, "start": 0, "end": 10, "label": "損切り"},
            {"kind": "number", "n": 1, "at": 5, "value": 20 if low else 80, "place": place},
            {"kind": "number", "n": 2, "at": 5, "value": 20 if low else 80, "place": place},
        ],
    )
    svg = figure_svg(_checked(script).figure("exit"))
    circles = [float(y) for y in re.findall(r"<circle cx='[^']+' cy='([^']+)' r='9'", svg)]
    assert len(circles) == 2
    assert all(11 <= y <= 300 - 11 for y in circles), circles
    baselines = [float(y) for y in re.findall(r"<text x='[^']+' y='([^']+)'", svg)]
    assert all(0 < y <= 300 for y in baselines), baselines


def _text_spans(svg: str) -> list[tuple[float, float]]:
    """SVG の名前の左右の端（描くツールと同じ文字の幅の見積もり: どの文字も 12）。"""
    spans: list[tuple[float, float]] = []
    pattern = (
        r"<text x='([^']+)' y='[^']+' text-anchor='([a-z]+)' font-size='12'[^>]*>([^<]*)</text>"
    )
    for x_text, anchor, body in re.findall(pattern, svg):
        text = html.unescape(body)
        width = 12.0 * len(text)
        x = float(x_text)
        left = x if anchor == "start" else x - width if anchor == "end" else x - width / 2
        spans.append((left, left + width))
    return spans


def test_labels_stay_inside_the_figure_sideways() -> None:
    script = _script()
    long_label = "最後の足に置いた長い名前の横線のラベル"
    wide_label = "W" * 24
    script["figures"]["exit"].update(
        path=[[0, 40], [15, 60], [30, 50]],
        marks=[
            {
                "kind": "level",
                "value": 45,
                "start": 0,
                "end": 30,
                "label": "損切り",
                "label_side": "left",
            },
            {"kind": "level", "value": 55, "start": 0, "end": 30, "label": long_label},
            {"kind": "average", "period": 20, "method": "EMA", "label": wide_label},
            {"kind": "number", "n": 1, "at": 0, "value": 45},
            {"kind": "number", "n": 2, "at": 30, "value": 55},
        ],
    )
    spans = _text_spans(figure_svg(_checked(script).figure("exit")))
    assert len(spans) >= 4
    assert all(0 <= left and right <= 820 for left, right in spans), spans


def test_checked_marks_cannot_be_changed_afterwards() -> None:
    figure = _checked().figure("exit")
    stairs = next(mark for mark in figure.marks if mark.kind == "stairs")
    assert stairs.get("points") == ((6, 28), (20, 40))
    with pytest.raises(TypeError):
        stairs.fields["points"] = ()
    with pytest.raises(AttributeError):
        stairs.get("points").clear()


def test_invisible_characters_cannot_split_a_number() -> None:
    for mark in ("͏", "️", "​", "ㅤ", "\U000e0080", "", " "):
        script = _script()
        script["figures"]["exit"]["steps"][1]["text"] = f"損切りの幅の 1{mark}1.5 倍"
        texts = _failures(script)
        assert texts and all("目に見えない文字" in t for t in texts), (mark, texts)


def test_parameter_values_grid_values_and_sentence_numbers_are_allowed() -> None:
    allowed = {format(n, "f") for n in card_numbers(parse_card(_card()))}
    assert {"20", "60", "50", "100", "300", "1.5", "3", "1"} <= allowed
    assert "4" not in allowed


def test_the_average_period_must_be_a_card_number() -> None:
    script = _script()
    script["figures"]["entry"]["marks"][0]["period"] = 21
    assert any("期間 21 がカードに無い" in text for text in _failures(script))


def test_unreadable_digits_fail() -> None:
    script = _script()
    script["figures"]["exit"]["steps"][0]["text"] = "直近 Ⅻ 本の安値"
    assert any("読めない数字" in text for text in _failures(script))


def test_the_sentences_are_the_readback_sentences() -> None:
    sentences = card_sentences(parse_card(_card()))
    assert "合図が出たら、確認を待たずに注文へ進む" in sentences
    assert "最大 1 件" in sentences


# --- 目盛り ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda s: s["figures"]["entry"]["path"].append([50, 101]), "値が 0〜100 の外"),
        (lambda s: s["figures"]["entry"]["marks"][3].update(at=99), "足の番号が図の外"),
        (
            lambda s: s["figures"]["entry"]["path"].append([MAX_BARS, 50]),
            f"足が {MAX_BARS} 本を超える",
        ),
        (lambda s: s["figures"]["entry"]["marks"][2].update(at=19), "要所の点でない"),
        (lambda s: s["figures"]["entry"].update(timeframe="15m"), "時間足 15m"),
        (lambda s: s["figures"]["exit"]["marks"][1].update(start=31), "start が end より後"),
        (lambda s: s["figures"]["exit"]["marks"][3].update(low=50), "low が high より大きい"),
    ],
)
def test_scale_failures(change: Any, expected: str) -> None:
    script = _script()
    change(script)
    texts = _failures(script)
    assert any(text.startswith("scale: ") and expected in text for text in texts), texts


# --- 描くツール -------------------------------------------------------------------------------


def _checked(script: dict[str, Any] | None = None) -> Any:
    result = check(_dump(script or _script()), _card(), fill_sha=True)
    assert result.ok and result.script is not None
    return result.script


def test_the_same_script_gives_the_same_bytes() -> None:
    assert figures_html(_checked()) == figures_html(_checked())
    script = _script()
    script["figures"]["entry"]["path"][1] = [10, 47]
    changed = _checked(script)
    assert figure_svg(changed.figure("entry")) != figure_svg(_checked().figure("entry"))
    assert figure_svg(changed.figure("exit")) == figure_svg(_checked().figure("exit"))


def test_peaks_and_troughs_sit_on_the_bar_extremes() -> None:
    path = [(0, 40), (6, 80), (12, 20), (20, 60)]
    bars = synth_bars(path, seed=7)
    assert len(bars) == 21
    assert bars[6][1] == 80 and all(bar[1] < 80 for bar in bars[:6] + bars[7:12])
    assert bars[12][2] == 20 and all(bar[2] > 20 for bar in bars[6:12] + bars[13:])
    assert all(lo <= min(o, c) <= max(o, c) <= hi for o, hi, lo, c in bars)


def test_the_html_has_three_figures_and_the_absent_sentence() -> None:
    page = figures_html(_checked())
    assert page.count("<figure") == 3
    assert "この戦略には市場の状態の条件が無い" in page
    assert page.count("<svg") == 2
    assert page.count("<li>") == 4
    assert "http" not in page.replace("http://www.w3.org/2000/svg", "")


def test_text_is_escaped() -> None:
    script = _script()
    script["figures"]["entry"]["marks"][2]["label"] = "<谷>"
    script["figures"]["entry"]["steps"][1]["text"] = "抜けたら<b>買う</b>"
    page = figures_html(_checked(script))
    assert "<谷>" not in page and "&lt;谷&gt;" in page
    assert "<b>" not in page


def test_every_mark_kind_is_drawn() -> None:
    exit_svg = figure_svg(_checked().figure("exit"))
    for fragment in (
        "stroke='#b0413e' stroke-width='1.5' stroke-dasharray='5 4'",  # 損切りの横線
        "stroke='#2f6f4f' stroke-width='1.5' stroke-dasharray='5 4'",  # 利確の横線
        "fill='#e9c46a' opacity='0.28'",  # 帯
        "fill='#7a7f87' opacity='0.16'",  # 塗り（しない）
        "stroke-dasharray='6 4'",  # 2 点を結ぶ線
        "stroke-width='1.6'",  # 階段の線
        "stroke-width='1.3'",  # 幅の括弧
        "<path d='M",  # 出る点
        "r='5.5'",  # 谷
    ):
        assert fragment in exit_svg, fragment
    assert exit_svg.count("r='9'") == 2
    entry_svg = figure_svg(_checked().figure("entry"))
    assert entry_svg.count("<polyline") == 2


# --- コマンド -------------------------------------------------------------------------------


def test_the_check_command_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    card = tmp_path / "card.yaml"
    card.write_bytes(_card())
    good = tmp_path / "good.yaml"
    good.write_bytes(_dump(_script()))
    assert figures.main(["check", str(good), "--card", str(card)]) == 0
    assert capsys.readouterr().out.strip() == "合格"
    assert figures.main(["check", str(good), "--card", str(card), "--as-stored"]) == 1
    assert "card_sha256" in capsys.readouterr().out
    assert figures.main(["check", str(tmp_path / "none.yaml"), "--card", str(card)]) == 2


def test_the_render_command_writes_only_a_checked_script(tmp_path: Path) -> None:
    card = tmp_path / "card.yaml"
    card.write_bytes(_card())
    good = tmp_path / "good.yaml"
    good.write_bytes(_dump(_script()))
    out = tmp_path / "out" / "sample.html"
    assert figures.main(["render", str(good), "--card", str(card), "--out", str(out)]) == 0
    page = out.read_text(encoding="utf-8")
    # 既にあるファイル（見本・入力の台本）は上書きしない。
    assert figures.main(["render", str(good), "--card", str(card), "--out", str(out)]) == 2
    assert out.read_text(encoding="utf-8") == page
    assert figures.main(["render", str(good), "--card", str(card), "--out", str(good)]) == 2
    assert good.read_bytes() == _dump(_script())
    assert page.startswith("<!DOCTYPE html>") and "規則の図（見本）" in page
    bad_script = _script()
    bad_script["figures"]["exit"]["steps"][1]["text"] = "2.5 倍"
    bad = tmp_path / "bad.yaml"
    bad.write_bytes(_dump(bad_script))
    other = tmp_path / "other.html"
    assert figures.main(["render", str(bad), "--card", str(card), "--out", str(other)]) == 1
    assert not other.exists()
