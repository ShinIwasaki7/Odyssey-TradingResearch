"""研究の画面の見直し D43 の実装 PR 1 のテスト（上の帯・表示名・立案者・進行状況の画面の言葉）。

すべて人工のデータ（`tools.viewer.demo_screens` が一時のフォルダに作る架空のカード・状態）。本物の
`runs/`・作業用の写し・`research/` は開かない（D43 §10）。照合表（D43 §11.2）の P1〜P3・P7・P8 を
ここで確かめる（D1〜D3 は `test_cards_readback.py`）。
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tools.ops.research_runner.reasons import REASONS
from tools.viewer import demo_screens, names, progress_page, research_viewer, style
from tools.viewer.names import (
    StrategyName,
    card_id_of_experiment,
    card_strategy_name,
    experiment_strategy_name,
    is_research_experiment,
    planner_label,
    planner_of_card,
)

NOW = datetime(2026, 12, 14, 11, 34, tzinfo=UTC)


# --- 表示名・立案者・外す決まり（D43 §4） -------------------------------------------------------


def test_card_names_drop_the_date_and_the_prefix() -> None:
    name = card_strategy_name("a-20261125-channel-trail-long", "gbpjpy")
    assert name == StrategyName("channel_trail_long", "GBPJPY", "AI")
    assert name.label == "channel_trail_long（GBPJPY）"
    human = card_strategy_name("h-20261204-h4-dow-fib-pullback-2", "EURJPY")
    assert human.label == "h4_dow_fib_pullback_2（EURJPY）" and human.planner == "岩﨑"
    # 識別子の形でなければ識別子をそのまま名前にする。通貨が無ければ名前だけ。
    odd = card_strategy_name("not-a-card", None)
    assert (odd.label, odd.planner) == ("not-a-card", "—")


def test_experiment_names_follow_the_table_order() -> None:
    card = experiment_strategy_name("c_a20261125_channel_trail_long_gbpjpy")
    assert (card.label, card.planner) == ("channel_trail_long（GBPJPY）", "AI")
    legacy = {
        "h2_daily_uptrend_h1_ema_cross": "daily_uptrend_h1_ema_cross（USDJPY）",
        "h6_h1_breakout_m15_ema_confirm_eurusd": "h1_breakout_m15_ema_confirm（EURUSD）",
        "h7_h1_dual_ema_cross_eurusd": "h1_dual_ema_cross（EURUSD）",
    }
    for experiment, label in legacy.items():
        name = experiment_strategy_name(experiment)
        assert (name.label, name.planner) == (label, "岩﨑")
    other = experiment_strategy_name("some_new_shape", series_pair="AUDUSD")
    assert (other.label, other.planner) == ("some_new_shape（AUDUSD）", "—")
    assert experiment_strategy_name("some_new_shape").label == "some_new_shape"


def test_card_id_of_experiment_round_trips_and_rejects_other_shapes() -> None:
    assert card_id_of_experiment("c_h20261204_h4_dow_fib_pullback_2_eurjpy") == (
        "h-20261204-h4-dow-fib-pullback-2"
    )
    assert card_id_of_experiment("c_h20261204_x_eurjpy") is None  # title が短すぎる
    assert card_id_of_experiment("c_h20261204_abc_xxxyyy") is None  # 知らない通貨
    assert card_id_of_experiment("h2_daily_uptrend_h1_ema_cross") is None
    # 研究の画面からも同じ関数を使う（1 か所）。
    assert research_viewer.card_id_of_experiment is card_id_of_experiment


def test_planner_labels() -> None:
    assert (planner_label("human"), planner_label("ai"), planner_label(None)) == ("岩﨑", "AI", "—")
    assert planner_of_card("h-20261201-x-y") == "岩﨑"
    assert planner_of_card("a-20261201-x-y") == "AI"
    assert planner_of_card("z-20261201-x-y") == "—"


@pytest.mark.parametrize(
    ("experiment", "shown"),
    [
        ({"search_plan": {"kind": "GRID", "axes": []}}, True),
        ({"search_plan": "NONE"}, False),
        ({"schema_version": 1}, False),  # 書式 v1 で項目が無い動作確認の実験
        ({"search_plan": {"axes": []}}, False),
    ],
)
def test_check_experiments_are_left_out(experiment: dict[str, object], shown: bool) -> None:
    assert is_research_experiment(experiment) is shown


def test_vocabulary_moved_to_names_without_changing_the_words() -> None:
    """時間足と入力の参照の言い換えは names に移した（研究の画面と詳しい説明の輪を避ける。
    D43 §5.4.2）。"""
    assert names.timeframe_name("4h_ny17") == "4 時間足"
    assert names.timeframe_name("2h") == "2h"
    assert names.describe_ref("market:USDJPY/1h/bid:CLOSE") == "1 時間足の終値（USDJPY bid）"
    assert research_viewer.describe_ref is names.describe_ref


# --- 人工のデータの見本の画面（D43 §11.3） --------------------------------------------------------


@pytest.fixture(scope="module")
def demo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("demo")
    demo_screens.build(out, now=NOW)
    return out


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _bar(page: str) -> str:
    body = page.split("<body>", 1)[1].lstrip()
    assert body.startswith("<nav class='topbar'"), "上の帯は <body> の直下・最上部"
    return body.split("</nav>", 1)[0] + "</nav>"


def _bar_shape(bar: str) -> str:
    """今いる印・行き先・右端の文を除いた上の帯（D43 §3.2 のテスト）。"""
    shape = re.sub(r" aria-current='page'", "", bar)
    shape = re.sub(r"<a class='tab' href='[^']*'>([^<]*)</a>", r"<TAB>\1</TAB>", shape)
    shape = re.sub(r"<span class='tab(?: off)?'>([^<]*)</span>", r"<TAB>\1</TAB>", shape)
    shape = re.sub(r"（まだ無い）", "", shape)
    shape = re.sub(r"<span class='right'[^>]*>[^<]*</span>", "<RIGHT/>", shape)
    return shape


def test_the_demo_writes_every_kind_of_page(demo: Path) -> None:
    written = {path.relative_to(demo).as_posix() for path in demo.rglob("*.html")}
    assert {
        "cards/a-20261205-trend-reclaim.html",
        "cards/a-20261210-ema-pullback.html",
        "cards/h-20261212-range-breakout.html",
        "index.html",
        "progress.html",
        "strategies/c_a20261205_trend_reclaim_eurjpy.html",
        "variants/bill_denied.html",
        "variants/bill_missing.html",
        "variants/bill_new_month.html",
        "variants/bill_no_forecast.html",
        "variants/bill_stopped.html",
        "variants/bill_unreachable.html",
        "variants/cost_unreadable.html",
        "variants/intake_capped.html",
        "variants/runner_missing.html",
        "variants/runner_paused.html",
        "variants/runner_reasons.html",
        "variants/runner_stale.html",
        "variants/figure_gave_up/h-20261212-range-breakout.html",
        "variants/runner_unreadable.html",
        "variants/results_fallback/index.html",
        "variants/results_stale/index.html",
    } <= written
    # 戦略と結果（D43 §5。実装 PR 2）: 一覧 1 枚と、架空の 45 戦略の戦略のページ。
    assert len(list((demo / "strategies").glob("*.html"))) == 45
    assert len(list((demo / "cards").glob("*.html"))) == 41  # 主の worktree のカードの数


def test_p1_the_top_bar_is_the_same_on_every_page(demo: Path) -> None:
    """どのページでも上の帯は同じ形（今いる印・行き先・右端の文を除いて同じ文字列。D43 §3.2）。"""
    pages = [demo / "progress.html", demo / "index.html", *sorted((demo / "cards").iterdir())]
    bars = [_bar(_read(page)) for page in pages]
    assert len({_bar_shape(bar) for bar in bars}) == 1
    progress, index, card = bars[0], bars[1], bars[2]
    assert "<span class='tab' aria-current='page'>進行状況</span>" in progress
    assert "<a class='tab' href='index.html'>戦略と結果</a>" in progress
    assert re.search(r"<span class='right'>更新 \d\d:\d\d（5 分ごと）</span>", progress)
    assert "<span class='tab' aria-current='page'>戦略と結果</span>" in index
    assert re.search(r">作成 \d\d:\d\d</span>", index)
    assert "<a class='tab' href='../index.html' aria-current='page'>戦略と結果</a>" in card
    assert "<span class='right'></span>" in card
    for page in pages:
        text = _read(page)
        # 帯の CSS は全ページで同じ（ページの CSS の変数に頼らない）。
        assert "nav.topbar {" in text and "--tb-ink: #14181f;" in text
        assert "カードの一覧" not in text and "研究の画面" not in text


def test_p2_p7_the_progress_page_uses_the_new_words(demo: Path) -> None:
    page = _read(demo / "progress.html")
    running = "Voyager Research Engine は動いています"
    for word in (running, "最後に動いた時刻", "Mac で計算中", "0 / 2"):
        assert word in page
    assert "AWS で稼働中の計算機</dt><dd>1 / 3 台" in page
    for word in ("満杯", "実行器", "1 歩", "口", "取り出し", "この画面の更新", "待ち行列"):
        assert word not in page, word
    # 表示名と立案者。正式な識別子は title にだけ（仮置き 27）。
    assert "<div class='name' title='a-20261210-ema-pullback'>ema_pullback（USDJPY）</div>" in page
    assert "<span>立案者 AI</span>" in page
    assert ">range_breakout（GBPJPY）</span><span class='meta'>立案者 岩﨑</span>" in page
    assert re.search(r">a-20261210-ema-pullback<", page) is None
    # 最近終わったカードの表（戦略・立案者・計算の場所・終わった時刻）。通貨は done/ のカードから。
    assert (
        "<th scope='col'>戦略</th><th scope='col'>立案者</th><th scope='col'>計算の場所</th>"
        "<th scope='col'>終わった時刻</th>"
    ) in page
    assert ">trend_reclaim（EURJPY）</th><td>AI</td><td>AWS</td>" in page
    assert ">dow_fib_sample（AUDUSD）</th><td>岩﨑</td><td>Mac</td>" in page
    # 並びは見本の順（見出し → 動いている → 待っている → 最近終わった → 下の文）。
    order = [
        page.index("<h1>"),
        page.index("いま動いているカード"),
        page.index("待っているカード"),
        page.index("最近終わったカード"),
        page.index("<footer>"),
    ]
    assert order == sorted(order)
    assert (
        "<footer>成績と判定の値はこの画面に出ません。開いたままにすると 5 分ごとに読み直します。"
        "</footer>"
    ) in page


def test_p3_the_four_headlines(demo: Path) -> None:
    headlines = {
        "runner_paused": "Voyager Research Engine は全体の停止中です",
        "runner_stale": "Voyager Research Engine が 15 分動いていません",
        "runner_missing": "Voyager Research Engine の状態はまだありません",
        "runner_unreadable": "Voyager Research Engine の状態を読めません",
    }
    for name, headline in headlines.items():
        page = _read(demo / "variants" / f"{name}.html")
        assert f"<h1>{headline}</h1>" in page
        assert "実行器" not in page and "口" not in page


def test_p3_the_human_pause_reason_is_shown_in_words(demo: Path) -> None:
    """全体の停止の理由 `HUMAN_PAUSE` は「人間が止めています」と出す（D43 §9。2026-12-16 の人間の
    決定）。英字の識別子を画面に出さない。"""
    page = _read(demo / "variants" / "runner_paused.html")
    assert "<dt>未解除の理由</dt><dd class=warn>人間が止めています</dd>" in page
    assert "HUMAN_PAUSE" not in page


#: 止まりの理由の識別子・設計書の番号・「実行器」の字（画面に出さない。D43 §9・仮置き 18）。
_IDENTIFIER_LIKE = re.compile(r"[A-Z]{2,}_[A-Z_]+|\bD\d\d|§|実行器")


def test_every_runner_reason_has_screen_words_without_identifiers() -> None:
    """研究の実行基盤の理由の表のすべての識別子が画面の言葉を持つ（D43 §9 の決定 16・17）。

    実行基盤に理由が足されたら、ここが落ちて言葉の足し忘れに気づく。言葉には英字の識別子・
    設計書の番号・「実行器」を入れない。`HUMAN_PAUSE` は人間の決定 14 の言葉のまま。
    """
    words = progress_page._REASON_WORDS
    assert set(words) == set(REASONS)
    assert words["HUMAN_PAUSE"] == "人間が止めています"
    for identifier, word in words.items():
        assert word and not _IDENTIFIER_LIKE.search(word), (identifier, word)
        assert not word.endswith("。") and "／" not in word, (
            identifier
        )  # 並べるときは「／」で区切る
    assert len(set(words.values())) == len(words)  # 理由ごとに違う言葉


def test_a_reason_without_words_is_shown_as_its_identifier() -> None:
    """表に無い理由は今までどおり識別子のまま出す（言い換えを推し量らない）。"""
    assert progress_page._reasons_text(("SOMETHING_NEW", "HUMAN_PAUSE")) == (
        "SOMETHING_NEW／人間が止めています"
    )


def test_p3_stop_reasons_are_shown_in_words_in_all_three_places(demo: Path) -> None:
    """未解除の理由・AWS の起動・段の比較の起動・止まっているカードの行で、識別子でなく言葉を出す
    （D43 §9 の決定 16・17）。"""
    page = _read(demo / "variants" / "runner_reasons.html")
    words = progress_page._REASON_WORDS
    stop = "／".join(words[item] for item in ("SAME_FAILURE_TWICE", "USAGE_LIMIT"))
    assert f"<dt>未解除の理由</dt><dd class=warn>{stop}</dd>" in page
    launch = f"止まっている（{words['CLOUD_BUDGET']}）。Mac のカードは続く"
    assert f"<dt>AWS の起動</dt><dd class=warn>{launch}</dd>" in page
    stages = f"止まっている（{words['STAGE_FAILED_TWICE']}）。カードは進む"
    assert f"<dt>段の比較の起動</dt><dd class=warn>{stages}</dd>" in page
    assert f"<div class='why'><b>{words['HUMAN_CARD_STOP']}</b>" in page
    for identifier in (*REASONS, "TOOL_FAILURE"):
        assert identifier not in page, identifier


def test_d_the_gave_up_figure_says_what_happened_and_what_to_type(demo: Path) -> None:
    """図を作るのを諦めたときは、理由の言葉と、人間が打つコマンド（カードの識別子入り）を出す
    （D43 §9 の決定 16・17）。結果の識別子は出さない。"""
    card = "h-20261212-range-breakout"
    page = _read(demo / "variants" / "figure_gave_up" / f"{card}.html")
    assert (
        "<p class='figure-reason'>図を作るのを諦めた（理由: 台本が機械の検査に落ちた）。"
        "作り直すには、メインの worktree で次のコマンドを実行する: "
        f"uv run python -m tools.ops.research_runner figures-reset {card}</p>"
    ) in page
    assert "FIGURE_CHECK_FAILED" not in page


def test_d_the_machine_check_result_is_shown_in_words(demo: Path) -> None:
    """`--check` を付けた詳しい説明のページの 7 章は、検査に落ちた理由を識別子でなく言葉で出し、
    検査のツールの細かい説明を後ろに今のまま並べる。検査を呼べなかったときも識別子を出さない
    （D43 §9.2 の決定 18・19）。本物の検査を架空の世界に当てる。"""
    from tools.cards import readback

    card = "h-20261212-range-breakout"
    failed = _read(demo / "variants" / "card_check_failed" / f"{card}.html")
    chapter = failed.split("<h3>機械の検査の結果</h3>", 1)[1].split("</section>", 1)[0]
    words = readback._CHECK_REASON_WORDS["CARD_FORMAT"]
    assert chapter.startswith(
        f"<ul><li>不合格: {words}</li><li>同じ識別子のカードが既にある（"
        f"research/hypotheses/done/{card}.yaml）</li></ul>"
    )
    unavailable = _read(demo / "variants" / "card_check_unavailable" / f"{card}.html")
    chapter = unavailable.split("<h3>機械の検査の結果</h3>", 1)[1].split("</section>", 1)[0]
    assert chapter.startswith(
        "<ul><li>検査を呼べなかった（検査のツールか環境の失敗で、"
        "カードの中身の不合格ではありません: "
    )
    for page in (failed, unavailable):
        assert "TOOL_FAILURE" not in page
        assert not re.search(r"CARD_[A-Z_]+", page)
    # ふだんの形（検査を当てない）のページは、コマンドの名前の無い「未実行」の文（決定 19）。
    usual = _read(demo / "cards" / f"{card}.html")
    chapter = usual.split("<h3>機械の検査の結果</h3>", 1)[1].split("</section>", 1)[0]
    assert chapter == f"<p class='muted'>{readback._CHECK_NOT_RUN}</p>"
    assert "Voyager Research Engine が同じ検査を当てます" in chapter
    assert "--check" not in usual and "理由の識別子" not in usual


# --- 上の帯の今いるタブの太さと色（D43 §3.1・§9。2026-12-16 の人間の決定） ---------------


def _specificity(compound: str) -> tuple[int, int, int]:
    """`nav.topbar <compound>` の詳細度（id・class と属性と擬似クラス・要素）。"""
    ids = compound.count("#")
    classes = len(re.findall(r"\.[\w-]+", compound)) + compound.count("[") + compound.count(":")
    tags = 1 if re.match(r"[a-z]", compound) else 0
    return (ids, classes + 1, tags + 1)  # `nav.topbar` の分（class 1・要素 1）を足す


def _matches(compound: str, tag: str, classes: set[str], attrs: set[str]) -> bool:
    if ":" in compound:  # :hover・:focus-visible は押したとき・重ねたときだけ（常の見た目でない）
        return False
    head = re.match(r"[a-z]+", compound)
    if head and head.group(0) != tag:
        return False
    wanted = set(re.findall(r"\.([\w-]+)", compound))
    needed = set(re.findall(r"\[([\w-]+)", compound))
    return wanted <= classes and needed <= attrs


def _top_bar_value(prop: str, tag: str, classes: set[str], attrs: set[str]) -> str:
    """上の帯の CSS だけで決まる、その要素の `prop` の値（詳細度が高い方、同じなら後の規則が
    勝つ）。"""
    best: tuple[tuple[int, int, int], int, str] | None = None
    declared = re.compile(rf"(?<![\w-]){re.escape(prop)}:\s*([^;]+?)\s*(?:;|$)")
    rules = re.findall(r"([^{}]+)\{([^{}]*)\}", style.TOP_BAR_CSS)
    for order, (selectors, body) in enumerate(rules):
        value = declared.search(body.strip())
        if value is None:
            continue
        for selector in selectors.split(","):
            parts = selector.split()
            if len(parts) != 2 or parts[0] != "nav.topbar":
                continue
            if not _matches(parts[1], tag, classes, attrs):
                continue
            key = (_specificity(parts[1]), order, value.group(1))
            if best is None or key[:2] > best[:2]:
                best = key
    assert best is not None
    return best[2]


def test_the_current_tab_is_bold_and_ink_on_every_page(demo: Path) -> None:
    """今いるタブは、文字だけ（進行状況の画面・一覧のページの `<span>`）でもリンク（戦略のページ・
    詳しい説明のページの `<a>`）でも墨色の太字（700・`--tb-ink`）。今いないタブは灰色の普通の
    太さ（400・`--tb-sub`）。"""
    current = {"aria-current"}
    for tag in ("span", "a"):
        assert _top_bar_value("font-weight", tag, {"tab"}, current) == "700", tag
        assert _top_bar_value("color", tag, {"tab"}, current) == "var(--tb-ink)", tag
    assert _top_bar_value("font-weight", "a", {"tab"}, set()) == "400"
    assert _top_bar_value("font-weight", "span", {"tab", "off"}, set()) == "400"
    assert _top_bar_value("color", "a", {"tab"}, set()) == "var(--tb-sub)"
    assert _top_bar_value("color", "span", {"tab", "off"}, set()) == "var(--tb-sub)"
    # 4 種類のページは、この 2 つの形のどちらかで今いるタブを出す（上の CSS が全ページに入る）。
    progress = _bar(_read(demo / "progress.html"))
    index = _bar(_read(demo / "index.html"))
    strategy = _bar(_read(next((demo / "strategies").glob("*.html"))))
    assert "<span class='tab' aria-current='page'>" in progress
    assert "<span class='tab' aria-current='page'>" in index
    assert "<a class='tab' href='../index.html' aria-current='page'>" in strategy


def test_p8_caps_use_plain_words_and_disappear_when_null(demo: Path) -> None:
    capped = _read(demo / "variants" / "intake_capped.html")
    assert "<dt>始めたカード（岩﨑）</dt><dd>0 / 上限 3 枚</dd>" in capped
    assert (
        "<dt>始めたカード（AI）</dt><dd class=warn>2 / 上限 2 枚。上限に達したため、AI のカードは"
        "新しく始まりません（上限を上げると始まる）</dd>"
    ) in capped
    assert "<span class='capped'>上限で待っている</span>" in capped
    assert "満杯" not in capped and "取り出し" not in capped
    # 上限があるときは「自動で始まります」の文を出さない（待っているカードが無いときの文）。
    assert "自動で始まります" not in capped
    page = _read(demo / "progress.html")  # 上限が null（設定が無い）: 上限の行が無い
    # （「上限」の字は計算の見込みの箱の「/ 上限 $50」にあるので、上限の行の文で確かめる。）
    assert "始めたカード" not in page and "上限に達した" not in page
    assert "上限で待っている" not in page and "上限 $50" in page


def test_the_auto_start_sentence_only_when_no_cap_is_known(tmp_path: Path) -> None:
    """待っているカードが無いときの後ろの文「新しいカードは置かれしだい自動で始まります。」は、
    上限が無いと分かるときだけ出す（D43 §9）。状態が無いときは上限の有無が分からないので
    出さない。"""
    from tools.ops.research_runner.state import GlobalState, StateStore
    from tools.viewer.progress_data import Paths, collect
    from tools.viewer.progress_page import render

    sentence = "新しいカードは置かれしだい自動で始まります。"
    snapshot, _ = collect(Paths(tmp_path), NOW, None)  # 状態がまだ無い
    page = render(snapshot, results_href=None, issue_base=None)
    assert "待っているカードはありません。" in page and sentence not in page
    StateStore(tmp_path / "runs" / "runner" / "state").save_global(GlobalState())
    snapshot, _ = collect(Paths(tmp_path), NOW, None)  # 状態がある・上限の設定が無い
    assert sentence in render(snapshot, results_href=None, issue_base=None)
    config = tmp_path / "configs" / "runner" / "intake.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("schema_version: 1\nmax_cards_per_mouth:\n  human: 4\n", encoding="utf-8")
    snapshot, _ = collect(Paths(tmp_path), NOW, None)  # 上限がある
    assert sentence not in render(snapshot, results_href=None, issue_base=None)
