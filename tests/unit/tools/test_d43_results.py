"""研究の画面の見直し D43 の実装 PR 2 のテスト（戦略と結果: 一覧のページと戦略のページ）。

すべて人工のデータ（`tools.viewer.demo_screens` が一時のフォルダに作る架空の 45 戦略・カード・
実行基盤の状態と、このテストの中で作る人工の行）。本物の `runs/`・作業用の写し・`research/` は
開かない（D43 §10）。照合表（D43 §11.2）の R1〜R15・S1〜S11 をここで確かめる。

ページの中のスクリプトは、node があるときだけ、最小の作り物の DOM（`_LIST_HARNESS` など）の上で
動かして確かめる（無ければ飛ばす）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.unit.tools.test_d43_screens import _bar, _bar_shape
from tools.cards import figures
from tools.ops.research_runner.state import CardState, GlobalState, StateStore
from tools.viewer import demo_screens, research_viewer, style
from tools.viewer.card_states import (
    OTHER,
    RUNNING,
    UNREADABLE,
    WAITING,
    RunnerCard,
    fingerprint_part,
    runner_cards,
)
from tools.viewer.names import StrategyName
from tools.viewer.research_viewer import (
    CARD_NOT_HERE_TEXT,
    FIGURE_NOTE,
    LATER_VERSION_NOTE,
    NO_CARD_TEXT,
    CardInfo,
    ExperimentView,
    RunFacts,
    Strategy,
    VersionView,
    build_strategies,
)

NOW = datetime(2026, 12, 14, 11, 34, tzinfo=UTC)
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node が無い")


@pytest.fixture(scope="module")
def demo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("demo")
    demo_screens.build(out, now=NOW)
    return out


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _json_block(page: str, element: str) -> Any:
    return json.loads(
        page.split(f'<script id="{element}" type="application/json">', 1)[1].split("</script>", 1)[
            0
        ]
    )


def _index(demo: Path, where: str = "") -> dict[str, Any]:
    data: dict[str, Any] = _json_block(_read(demo / where / "index.html"), "index")
    return data


def _strategy(demo: Path, name: str) -> tuple[str, dict[str, Any]]:
    page = _read(demo / "strategies" / f"{name}.html")
    data: dict[str, Any] = _json_block(page, "data")
    return page, data


# --- node の上で動かす作り物の DOM ------------------------------------------------------------

_DOM = r"""
const fs = require("fs");
class El {
  constructor(id) {
    this.id = id; this.value = ""; this.textContent = ""; this.innerHTML = "";
    this.hidden = false; this.disabled = false; this.attrs = {}; this.handlers = {};
    this.classes = new Set(); this.dataset = {};
    this.classList = {toggle: (name, on) => {
      if (on) this.classes.add(name); else this.classes.delete(name);
    }};
  }
  setAttribute(key, value) { this.attrs[key] = String(value); }
  getAttribute(key) { return this.attrs[key]; }
  addEventListener(type, fn) { (this.handlers[type] = this.handlers[type] || []).push(fn); }
  fire(type) { for (const fn of this.handlers[type] || []) fn(); }
  querySelectorAll() { return []; }
  querySelector(selector) {
    const el = new El(selector);
    el.value = selector === "#cmp-left" ? "1" : "2";
    return el;
  }
}
"""

_LIST_HARNESS = (
    _DOM
    + r"""
const [scriptPath, indexPath, start, saved, stepsJson] = process.argv.slice(2);
const els = {};
const document = {getElementById(id) {
  if (id === "index") return {textContent: fs.readFileSync(indexPath, "utf8")};
  return els[id] = els[id] || new El(id);
}};
const entries = [start];
let hash = start;
let redirected = null;
const listeners = {};
const location = {get hash() { return hash; }, pathname: "/demo/index.html", search: "",
  replace(url) { redirected = url; }};
const setUrl = (url) => { hash = url.startsWith("#") ? url : ""; };
const history = {
  pushState(a, b, url) { setUrl(url); entries.push(hash); },
  replaceState(a, b, url) { setUrl(url); entries[entries.length - 1] = hash; },
};
const memory = saved === "-" ? {} : {"odyssey-results-conditions": saved};
const sessionStorage = {
  getItem: (k) => (k in memory ? memory[k] : null),
  setItem: (k, v) => { memory[k] = String(v); },
  removeItem: (k) => { delete memory[k]; },
};
const window = {addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); }};
const started = process.hrtime.bigint();
new Function("document", "location", "history", "sessionStorage", "window",
  fs.readFileSync(scriptPath, "utf8"))(document, location, history, sessionStorage, window);
const startMs = Number(process.hrtime.bigint() - started) / 1e6;
const $ = (id) => document.getElementById(id);
const snap = () => ({
  hash, redirected, stored: memory["odyssey-results-conditions"] || null,
  range: $("range").textContent, page: $("pagetext").textContent,
  labels: [...$("rows").innerHTML.matchAll(/<a href="[^"]*">([^<]*)<\/a>/g)].map((m) => m[1]),
  ids: [...$("rows").innerHTML.matchAll(/<small class="id">([^<]*)<\/small>/g)].map((m) => m[1]),
  texts: [...$("rows").innerHTML.matchAll(/<\/span>([^<]*)<\/span><\/td><td>/g)].map((m) => m[1]),
  listHidden: $("list").hidden, emptyHidden: $("empty").hidden,
  prev: $("prev").disabled, next: $("next").disabled,
  q: $("q").value, pair: $("pair").value, who: $("who").value, sort: $("sort").value,
});
const out = [Object.assign(snap(), {startMs})];
for (const [kind, id, value] of JSON.parse(stepsJson)) {
  if (kind === "back") {
    entries.pop(); hash = entries[entries.length - 1];
    for (const fn of listeners.popstate || []) fn();
  } else {
    if (value !== undefined) els[id].value = value;
    els[id].fire(kind);
  }
  out.push(snap());
}
console.log(JSON.stringify(out));
"""
)


def _script(page: str) -> str:
    return page.split("<script>", 1)[1].split("</script>", 1)[0]


def _run_list(
    tmp_path: Path,
    page: str,
    *,
    start: str = "",
    saved: str | None = None,
    steps: Sequence[Sequence[str]] = (),
) -> list[dict[str, Any]]:
    assert NODE is not None
    script, index, harness = tmp_path / "list.js", tmp_path / "index.json", tmp_path / "h.js"
    script.write_text(_script(page), encoding="utf-8")
    index.write_text(json.dumps(_json_block(page, "index")), encoding="utf-8")
    harness.write_text(_LIST_HARNESS, encoding="utf-8")
    args = [str(script), str(index), start, "-" if saved is None else saved, json.dumps(steps)]
    done = subprocess.run([NODE, str(harness), *args], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    result: list[dict[str, Any]] = json.loads(done.stdout)
    return result


# --- R1・R2・R6: 一覧のページの形 --------------------------------------------------------------


def test_r1_r2_r6_the_list_page_has_the_top_bar_heading_and_six_columns(demo: Path) -> None:
    page = _read(demo / "index.html")
    bar = _bar(page)
    assert _bar_shape(bar) == _bar_shape(_bar(_read(demo / "progress.html")))
    assert "<span class='tab' aria-current='page'>戦略と結果</span>" in bar
    assert "<a class='tab' href='progress.html'>進行状況</a>" in bar
    assert re.search(
        r"<span class='right' title='作成 [0-9-]+ \d\d:\d\d'>作成 \d\d:\d\d</span>", bar
    )
    assert "<h1>戦略と結果</h1>" in page
    assert (
        '<p class="lead">戦略の名前を押すと、その戦略のページ（戦略・結果・版の比較）を開きます。'
        "待ち・進行中のカードもここに並びます。</p>"
    ) in page
    head = re.findall(r'<th scope="col">([^<]*)</th>', page)
    assert head == ["戦略", "通貨ペア", "立案者", "版の数", "状態・最新の版の判定", "終わった日"]
    for word in ("口", "ひとことで", "カードの一覧", "読み戻し", "実行器"):
        assert word not in page.split("<script", 1)[0], word
    # 外部へ通信しない（fetch を使わない。仮置き 12）。
    assert "fetch(" not in page and "http://" not in page and "https://" not in page


def test_r3_r4_the_filters_and_the_state_buttons(demo: Path) -> None:
    page = _read(demo / "index.html")
    assert '<input type="search" id="q" placeholder="例: pullback、GBPJPY"' in page
    pairs = re.findall(r"<option value='([A-Z]{6})'>", page)
    assert pairs == sorted(set(pairs)) and "GBPJPY" in pairs and "USDCHF" in pairs
    assert "<option value='ai'>AI</option><option value='human'>岩﨑</option>" in page
    assert '<option value="new">終わった日が新しい順</option>' in page
    chip = (
        r"<button type='button' class='chip' id='st-(\w+)' data-st='\w+' "
        r"aria-pressed='false'><span class='dot \w+'></span>([^<]*)</button>"
    )
    chips = re.findall(chip, page)
    assert chips == [
        ("ok", "共通基準を満たす"),
        ("ng", "共通基準を満たさない"),
        ("warn", "証拠不足・判定できない"),
        ("run", "進行中"),
        ("wait", "待ち"),
        ("none", "結果なし"),  # 見本の 5 つのほか、行があるときだけ（仮置き 15）
    ]
    assert "条件をすべて満たした" not in page  # 機構の確認の行は無い
    # 色は D43 §4.3 の表（凡例を兼ねる）。
    for rule in (
        "--good: #1f7a4d",
        "--bad: #b42318",
        "--warn-dot: #c77700",
        "--ring-run: #14181f",
        "--ring-wait: #8a919e",
        "--ring-none: #b9bfca",
        ".dot.ok, .dot.mech { background: var(--good)",
    ):
        assert rule in page, rule
    assert ">条件をクリア</button>" in page


@needs_node
def test_r3_r4_r5_r9_r10_the_list_script(demo: Path, tmp_path: Path) -> None:
    page = _read(demo / "index.html")
    steps = [
        ["click", "next"],  # 1
        ["click", "next"],  # 2
        ["back"],  # 3: ブラウザの「戻る」
        ["input", "q", "pullback"],  # 4: 検索（表示名）
        ["click", "clear"],  # 5
        ["input", "q", "GBPJPY"],  # 6: 検索（通貨）
        ["input", "q", "c_h20261001"],  # 7: 検索（正式な識別子）
        ["input", "q", "ZZZ-none"],  # 8: 合う行が無い
        ["click", "clear"],  # 9
        ["change", "pair", "EURJPY"],  # 10
        ["change", "who", "human"],  # 11
        ["click", "clear"],  # 12
        ["click", "st-ng"],  # 13
        ["click", "st-warn"],  # 14: 複数は「どれか」
        ["click", "clear"],  # 15
        ["change", "sort", "name"],  # 16
    ]
    out = _run_list(tmp_path, page, steps=steps)
    first = out[0]
    assert first["range"] == "1–20 件 / 全 45 件" and first["page"] == "1 / 3 ページ"
    assert first["prev"] is True and first["next"] is False and first["hash"] == ""
    # 既定の並び: 進行中 → 待ち → 終わった日の新しい順（仮置き 17）。
    assert first["texts"][:3] == ["進行中", "進行中", "待ち"]
    assert first["labels"][:3] == [
        "ema_pullback（USDJPY）",
        "gap_fade（EURUSD）",
        "range_breakout（GBPJPY）",
    ]
    assert out[1]["range"] == "21–40 件 / 全 45 件" and out[1]["hash"] == "#p=2"
    assert out[2]["range"] == "41–45 件 / 全 45 件" and out[2]["next"] is True
    assert out[2]["page"] == "3 / 3 ページ" and out[2]["prev"] is False
    assert out[3]["hash"] == "#p=2" and out[3]["range"] == "21–40 件 / 全 45 件"  # 戻る
    assert all("pullback" in label for label in out[4]["labels"]) and out[4]["labels"]
    assert out[4]["hash"] == "#q=pullback" and out[4]["stored"] == "q=pullback"
    assert out[5]["hash"] == "" and out[5]["stored"] is None
    assert out[6]["labels"] and all("（GBPJPY）" in label for label in out[6]["labels"])
    assert out[7]["labels"] == ["trend_pullback（AUDJPY）"]
    assert out[8]["range"] == "0 件" and out[8]["listHidden"] and not out[8]["emptyHidden"]
    assert out[8]["prev"] and out[8]["next"]  # P = 1 で両方押せない
    assert out[10]["labels"] and all("（EURJPY）" in label for label in out[10]["labels"])
    assert out[11]["hash"] == "#pair=EURJPY&who=human"
    assert out[13]["texts"] and all(t.startswith("共通基準を満たさない") for t in out[13]["texts"])
    either = ("共通基準を満たさない", "証拠不足", "判定できない")
    assert out[14]["texts"] and all(t.startswith(either) for t in out[14]["texts"])
    assert out[14]["hash"] == "#st=ng,warn"
    assert len(out[14]["texts"]) >= len(out[13]["texts"])  # 「どれか」で広がる
    assert out[16]["labels"] == sorted(out[16]["labels"]) and out[16]["hash"] == "#sort=name"


@needs_node
def test_r9_the_hash_and_the_tab_record_restore_the_conditions(demo: Path, tmp_path: Path) -> None:
    page = _read(demo / "index.html")
    (opened,) = _run_list(tmp_path, page, start="#pair=GBPJPY&st=ng,bogus&p=9&who=x")
    # 知らない値は捨て、範囲の外のページは最後のページに寄せる（表 2-1）。
    assert opened["pair"] == "GBPJPY" and opened["who"] == ""
    assert opened["hash"] == "#pair=GBPJPY&st=ng" and opened["page"] == "1 / 1 ページ"
    # `#` の無い URL で開いたら、同じブラウザのタブの最後の条件を戻す（上のタブで戻ったとき）。
    (restored,) = _run_list(tmp_path, page, saved="q=trend&p=1")
    assert restored["q"] == "trend" and restored["hash"] == "#q=trend"
    (broken,) = _run_list(tmp_path, page, saved="%%%")
    assert broken["hash"] == "" and broken["range"] == "1–20 件 / 全 45 件"


@needs_node
def test_r14_old_links_move_to_the_strategy_page(demo: Path, tmp_path: Path) -> None:
    page = _read(demo / "index.html")
    name = "c_a20261205_trend_reclaim_eurjpy"
    (moved,) = _run_list(tmp_path, page, start=f"#{name}/2/results")
    assert moved["redirected"] == f"strategies/{name}.html#v2/results"
    (moved,) = _run_list(tmp_path, page, start=f"#{name}")
    assert moved["redirected"] == f"strategies/{name}.html"
    (unknown,) = _run_list(tmp_path, page, start="#no_such_experiment/1/results")
    assert unknown["redirected"] is None and unknown["range"] == "1–20 件 / 全 45 件"


# --- R5・R7・R8・R11・R12・R13: 索引の中身 ----------------------------------------------------


def test_r5_r8_r11_r12_the_index_rows(demo: Path) -> None:
    rows = _index(demo)["rows"]
    assert len(rows) == 45
    ids = {row["id"] for row in rows}
    assert not {"strategy_a_t01", "strategy_b_t01"} & ids  # 動作確認の実験は出ない（R8）
    pages = {path.stem for path in (demo / "strategies").glob("*.html")}
    assert pages == ids  # 戦略ごとに 1 ファイル。外した実験のページは作らない
    dup = [row for row in rows if row["dup"]]
    assert {row["label"] for row in dup} == {"trend_pullback（AUDJPY）"} and len(dup) == 2  # R11
    assert any(row["text"].endswith("（両組で割れた）") for row in rows)  # R12
    assert any(row["st"] == "none" and row["text"] == "結果なし" for row in rows)
    legacy = {row["id"]: row for row in rows if row["id"].startswith("h")}
    assert (
        legacy["h2_daily_uptrend_h1_ema_cross"]["label"] == "daily_uptrend_h1_ema_cross（USDJPY）"
    )
    assert {row["whoLabel"] for row in legacy.values()} == {"岩﨑"}
    # 終わった日: 今年は M/D、去年以前は YYYY/M/D。進行中・待ちは「–」、版の数も「–」（仮置き 17）。
    days = {row["day"] for row in rows}
    assert "–" in days and any(re.fullmatch(r"2025/12/2\d", day) for day in days)
    waiting = [row for row in rows if row["st"] == "wait"]
    assert [row["n"] for row in waiting] == [None] and waiting[0]["day"] == "–"
    # 1 件はおよそ 300 バイト（仮置き 12 の見積もり）。
    size = len(json.dumps(rows, ensure_ascii=False).encode("utf-8")) / len(rows)
    assert size < 400, size


def _view(version: int, verdict: str | None = None, *, finished: str | None = None) -> VersionView:
    plan = {"search_plan": {"kind": "GRID", "axes": []}, "execution_series": "USDJPY/1h/bid"}
    return VersionView(
        name="x",
        version=version,
        status="done" if verdict else "registered",
        status_label="",
        experiment=plan,
        experiment_text="",
        strategy=None,
        strategy_text="",
        strategy_path="",
        facts=RunFacts(finished_at=finished),
        verdict=verdict,
    )


def _card(card_id: str, place: str) -> CardInfo:
    return CardInfo(card_id, "USDJPY", place, b"x", "rule")


CARD = "a-20261210-sample-card"
EXPERIMENT = "c_a20261210_sample_card_usdjpy"


@pytest.mark.parametrize(
    ("place", "runner", "versions", "state", "fallback"),
    [
        ("taken", {CARD: RunnerCard(RUNNING, "USDJPY")}, [], "run", False),
        ("done", {CARD: RunnerCard(RUNNING, "USDJPY")}, [_view(1, "BELOW_STANDARD")], "run", False),
        ("queue", {CARD: RunnerCard(WAITING, "USDJPY")}, [], "wait", False),
        ("queue", {}, [], "wait", False),  # 状態に無く queue/ にある
        ("taken", {}, [], "none", False),  # 状態が読めて、状態に無い taken/ は進行中にしない
        ("done", {CARD: RunnerCard(OTHER, "USDJPY")}, [_view(1, "MEETS_STANDARD")], "ok", False),
        ("taken", None, [], "run", True),  # 状態が読めない: taken/ → 進行中
        ("queue", None, [], "wait", True),  # 状態が読めない: queue/ → 待ち
        ("done", None, [_view(1, "INCOMPLETE")], "warn", False),
        ("taken", {CARD: RunnerCard(UNREADABLE)}, [], "run", True),  # カードの状態だけ読めない
    ],
)
def test_r7_r13_the_row_state_follows_the_table(
    tmp_path: Path,
    place: str,
    runner: dict[str, RunnerCard] | None,
    versions: list[VersionView],
    state: str,
    fallback: bool,
) -> None:
    experiments = [ExperimentView(EXPERIMENT, versions)] if versions else []
    rows, used = build_strategies(experiments, {CARD: _card(CARD, place)}, runner, tmp_path)
    (row,) = rows
    assert (row.state, used) == (state, fallback)
    assert row.name.label == "sample_card（USDJPY）" and row.name.planner == "AI"


def test_r7_the_latest_judged_version_decides_and_carries_the_day(tmp_path: Path) -> None:
    versions = [
        _view(1, "MEETS_STANDARD", finished="2026-12-01T03:00:00Z"),
        _view(2, "BELOW_STANDARD", finished="2026-12-05T03:00:00Z"),
        _view(3),  # 事前登録だけの版（判定なし）
    ]
    (row,), _ = build_strategies(
        [ExperimentView("h7_h1_dual_ema_cross_eurusd", versions)], {}, {}, tmp_path
    )
    assert (row.state, row.state_text) == ("ng", "共通基準を満たさない")
    assert row.finished == datetime(2026, 12, 5, 3, tzinfo=UTC)
    assert research_viewer.day_text(row.finished, NOW) == "12/5"
    assert research_viewer.day_text(None, NOW) == "–"


def test_r7_a_runner_card_without_a_card_file_still_makes_a_row(tmp_path: Path) -> None:
    """カードがまだ主の worktree に無くても、状態のカードの識別子と通貨から行を作る（表 2-2）。"""
    rows, _ = build_strategies([], {}, {CARD: RunnerCard(RUNNING, "USDJPY")}, tmp_path)
    (row,) = rows
    assert (row.experiment, row.state, row.card) == (EXPERIMENT, "run", None)


def test_r13_the_fallback_note_and_rows(demo: Path) -> None:
    page = _read(demo / "variants" / "results_fallback" / "index.html")
    assert "<span class='muted'>進行中かどうかはカードの保存先から決めた</span>" in page
    rows = {row["id"]: row["st"] for row in _index(demo, "variants/results_fallback")["rows"]}
    assert rows["c_a20261210_ema_pullback_usdjpy"] == "run"  # taken/
    assert rows["c_h20261212_range_breakout_gbpjpy"] == "wait"  # queue/
    assert "c_a20261214_gap_fade_eurusd" not in rows  # 状態にだけあるカードは出せない
    assert "進行中かどうか" not in _read(demo / "index.html")


# --- R15: 写しの古さ --------------------------------------------------------------------------

_STALE_HARNESS = (
    _DOM
    + r"""
const [scriptPath, fetched, nowMs, laterMs] = process.argv.slice(2);
const right = new El("right");
right.attrs["data-fetched"] = fetched;
right.textContent = "作成 20:35";
const document = {querySelector: () => right};
const timers = [];
const setInterval = (fn, ms) => timers.push([fn, ms]);
Date.now = () => Number(nowMs);
new Function("document", "setInterval", fs.readFileSync(scriptPath, "utf8"))(document, setInterval);
const out = [{text: right.textContent, stale: right.classes.has("stale"), every: timers[0][1]}];
Date.now = () => Number(laterMs);
timers[0][0]();
out.push({text: right.textContent, stale: right.classes.has("stale")});
console.log(JSON.stringify(out));
"""
)


@needs_node
@pytest.mark.parametrize(
    ("opened", "later", "first", "second"),
    [
        (timedelta(hours=2), timedelta(hours=2, minutes=5), True, True),
        (timedelta(minutes=30), timedelta(minutes=58), False, False),
        (timedelta(minutes=58), timedelta(hours=1, minutes=3), False, True),  # 開いたまま越えた
    ],
)
def test_r15_the_stale_mark_uses_the_viewing_time(
    demo: Path, tmp_path: Path, opened: timedelta, later: timedelta, first: bool, second: bool
) -> None:
    assert NODE is not None
    page = _read(demo / "variants" / "results_stale" / "index.html")
    fetched = re.search(r"data-fetched='([^']+)'", page)
    assert fetched is not None
    script = page.split("<script>", 2)[2].split("</script>", 1)[0]
    assert (
        script.strip()
        == style.STALE_SCRIPT.removeprefix("<script>").removesuffix("</script>").strip()
    )
    (tmp_path / "stale.js").write_text(script, encoding="utf-8")
    (tmp_path / "h.js").write_text(_STALE_HARNESS, encoding="utf-8")
    base = datetime.fromisoformat(fetched[1])
    args = [str(int((base + delta).timestamp() * 1000)) for delta in (opened, later)]
    done = subprocess.run(
        [NODE, str(tmp_path / "h.js"), str(tmp_path / "stale.js"), fetched[1], *args],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    shown = json.loads(done.stdout)
    assert shown[0]["every"] == 300_000  # 開いている間 5 分ごと
    assert (shown[0]["stale"], shown[1]["stale"]) == (first, second)
    for item in shown:
        assert (
            item["text"].startswith("データは ") if item["stale"] else item["text"] == "作成 20:35"
        )
    # スクリプトが動かないときは常に出す（noscript）。
    # 右端の「作成」は隠し、橙の文だけを出す（右端に 2 つ並べない）。
    hidden = "<noscript><style>nav.topbar .right[data-fetched] { display: none; }</style>"
    assert re.search(
        re.escape(hidden) + r"<span class='right stale'>データは \d+/\d+ \d\d:\d\d 時点", page
    )
    assert "data-fetched" not in _read(demo / "index.html")  # 手元の画面には無い


# --- 1,000 件の人工の索引 ---------------------------------------------------------------------


def test_a_thousand_rows_open_quickly(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    names = [f"c_a2026{1001 + i // 30:04d}_synthetic_{i:04d}_usdjpy" for i in range(1000)]
    states = ("ok", "ng", "warn", "run", "wait", "none")
    strategies = [
        Strategy(
            experiment=name,
            name=StrategyName(f"synthetic_{i:04d}", "USDJPY", "AI"),
            versions=(),
            card_id=None,
            card=None,
            state=states[i % 6],
            state_text="人工の状態",
            finished=NOW - timedelta(days=i % 300),
            readback_file=None,
        )
        for i, name in enumerate(names)
    ]
    started = time.perf_counter()
    page = research_viewer.render_list_page(strategies, "2026-12-14 20:34", tmp_path, now=NOW)
    build_ms = (time.perf_counter() - started) * 1000
    size = len(page.encode("utf-8"))
    assert len(_json_block(page, "index")["rows"]) == 1000
    assert size < 600_000
    lines = [f"1,000 件の一覧のページ: 作成 {build_ms:.0f} ms・大きさ {size / 1024:.0f} KB"]
    if NODE is not None:
        out = _run_list(tmp_path, page, steps=[["input", "q", "0999"], ["click", "next"]])
        assert out[0]["range"] == "1–20 件 / 全 1000 件" and out[0]["page"] == "1 / 50 ページ"
        assert out[1]["labels"] == ["synthetic_0999（USDJPY）"]
        lines.append(
            f"ページの中のスクリプトの読み込みと最初の表示: {out[0]['startMs']:.1f} ms（node）"
        )
        assert out[0]["startMs"] < 2000
    with capsys.disabled():
        print("\n" + "\n".join(lines))


# --- S1〜S11: 戦略のページ -------------------------------------------------------------------


def test_s1_s2_the_strategy_page_bar_and_heading(demo: Path) -> None:
    page, data = _strategy(demo, "c_a20261205_trend_reclaim_eurjpy")
    bar = _bar(page)
    assert _bar_shape(bar) == _bar_shape(_bar(_read(demo / "index.html")))
    assert "<a class='tab' href='../index.html' aria-current='page'>戦略と結果</a>" in bar
    assert "<a class='tab' href='../progress.html'>進行状況</a>" in bar
    assert "戻る" not in page and "data-back" not in page and "window.close" not in page
    assert (
        data["label"] == "trend_reclaim（EURJPY）"
        and data["id"] == "c_a20261205_trend_reclaim_eurjpy"
    )
    head = data["versions"][-1]["head"]
    assert "<span class='badge warn'>証拠不足</span>" in head
    assert "<span>立案者 AI</span>" in head
    assert "<span>正式な識別子 <code>c_a20261205_trend_reclaim_eurjpy</code></span>" in head
    assert re.search(r"<span>終わった日 \d+/\d+</span>", head)


_STRATEGY_HARNESS = (
    _DOM
    + r"""
const [scriptPath, dataPath, start] = process.argv.slice(2);
const els = {};
const document = {getElementById(id) {
  if (id === "data") return {textContent: fs.readFileSync(dataPath, "utf8")};
  return els[id] = els[id] || new El(id);
}};
let hash = start;
const listeners = {};
const location = {get hash() { return hash; }, set hash(value) { hash = value; }};
const window = {scrollTo() {}, addEventListener(type, fn) {
  (listeners[type] = listeners[type] || []).push(fn);
}};
const setTimeout = () => {};
new Function("document", "location", "window", "setTimeout", fs.readFileSync(scriptPath, "utf8"))(
  document, location, window, setTimeout);
const snap = () => {
  const main = els.main.innerHTML;
  const active = /class="active"\s+aria-selected="true"\s*>([^<]*)</.exec(main);
  const disabled = [...main.matchAll(/aria-selected="false"\s+disabled>([^<]*)</g)]
    .map((m) => m[1]);
  const current = /aria-current="true"><span class="dot [a-z]+"><\/span>版 (\d+)</.exec(main);
  return {active: active && active[1], disabled, version: current && Number(current[1]),
    pane: els.pane ? els.pane.innerHTML : "", h1: /<h1>(.*?)<\/h1>/.exec(main)[1]};
};
const out = [snap()];
for (const next of ["#v1/results", "#v1/compare", "#v9/strategy", "#v1/bogus"]) {
  hash = next; for (const fn of listeners.hashchange || []) fn(); out.push(snap());
}
console.log(JSON.stringify(out));
"""
)


def _run_strategy(tmp_path: Path, page: str, start: str = "") -> list[dict[str, Any]]:
    assert NODE is not None
    (tmp_path / "s.js").write_text(_script(page), encoding="utf-8")
    (tmp_path / "d.json").write_text(json.dumps(_json_block(page, "data")), encoding="utf-8")
    (tmp_path / "h.js").write_text(_STRATEGY_HARNESS, encoding="utf-8")
    done = subprocess.run(
        [NODE, str(tmp_path / "h.js"), str(tmp_path / "s.js"), str(tmp_path / "d.json"), start],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    result: list[dict[str, Any]] = json.loads(done.stdout)
    return result


@needs_node
def test_s3_s4_the_strategy_tab_opens_first_and_the_hash_picks_version_and_tab(
    demo: Path, tmp_path: Path
) -> None:
    page, data = _strategy(demo, "c_a20261205_trend_reclaim_eurjpy")
    assert [v["tone"] for v in data["versions"]] == ["ng", "warn"]  # 版のボタンの判定の色
    opened, results, compare, unknown, bogus = _run_strategy(tmp_path, page)
    # 結果のある版でも最初は「戦略」。既定は最新の版（S4）。
    assert (opened["active"], opened["version"], opened["disabled"]) == ("戦略", 2, [])
    assert opened["pane"] == data["versions"][1]["strategy"]
    assert '<span class="ver">版 2</span>' in opened["h1"]
    assert (results["active"], results["version"]) == ("結果", 1)  # #v1/results（S3）
    assert '<details class="sec" open' in results["pane"]
    assert (compare["active"], compare["version"]) == ("版の比較", 1)
    assert (unknown["active"], unknown["version"]) == ("戦略", 2)  # 無い版は最新の版
    assert (bogus["active"], bogus["version"]) == ("戦略", 1)
    # 版のボタンは #v<版>/<今のタブ>。
    assert 'href="#v${v.version}/${tab}"' in page


@needs_node
def test_s4_s5_s6_a_waiting_card_shows_only_the_rule_part(demo: Path, tmp_path: Path) -> None:
    page, data = _strategy(demo, "c_h20261212_range_breakout_gbpjpy")
    assert data["versions"] == []
    (opened, *_) = _run_strategy(tmp_path, page)
    assert opened["active"] == "戦略" and opened["disabled"] == ["結果", "診断", "版の比較"]
    assert opened["version"] is None  # 版のボタンは出さない
    pane = data["pending"]["strategy"]
    assert "<span class='badge wait'>待ち</span>" in data["pending"]["head"]
    assert "GBPJPY の時間足の短い EMA が長い EMA を上抜けたら成行で買い" in pane  # カードの rule
    assert "<p class='figure-reason'>図はまだ無い（作成を待っている）</p>" in pane
    assert "<summary>" not in pane.replace("<summary>作り方</summary>", "")  # 折りたたみは出さない


def test_s5_s6_s7_s8_s9_the_strategy_tab_of_a_finished_card(demo: Path) -> None:
    page, data = _strategy(demo, "c_a20261205_trend_reclaim_eurjpy")
    first, second = (version["strategy"] for version in data["versions"])
    for pane in (first, second):
        # S5: ルールはカードの `rule` の文。
        assert "<h2>ルール</h2><p class='rule-text'>EURJPY の時間足の短い EMA が長い EMA" in pane
        # S6: 規則の図 3 つ（市場の状態・入る合図・出口）。部品の無い図は理由の 1 文。
        assert pane.count("<figure class='rule-fig") == 3
        assert "<figure class='rule-fig absent' id='figure-market-state'>" in pane
        assert pane.count("<svg viewBox='0 0 820 300'") == 2 and "<ol class='rule-steps'>" in pane
        # S8: 外へのリンクは「詳しい説明 ↗」の 1 つだけ。
        assert pane.count("<a ") == 1 and "target='_blank'" in pane and "詳しい説明 ↗</a>" in pane
        # S9: 閉じた折りたたみ「仮説」「前の版からの変更の要点」（版 1 は「探索する軸」）
        # 「詳しい中身」。
        folds = pane.split("<section class='folds'>", 1)[1]
        assert " open" not in folds
    assert "<summary>仮説</summary>" in first and "<summary>探索する軸</summary>" in first
    assert "<summary>前の版からの変更の要点</summary>" in second
    assert "<summary>探索する軸</summary>" not in second
    # S7: 図の下の注記（版 2 以降は版 1 のカードのもの。仮置き 19）。
    assert f"<p class='fig-note muted'>{FIGURE_NOTE}</p>" in first
    assert f"<p class='fig-note muted'>{FIGURE_NOTE}{LATER_VERSION_NOTE}</p>" in second
    # S6: 3 つを横に並べ、比を保って縮める。幅が 1,100px 未満なら縦に積む（仮置き 20）。
    assert ".strategy-figs .rule-figs { grid-template-columns: repeat(3, minmax(0, 1fr));" in page
    assert "@media (max-width: 1099px) { .strategy-figs .rule-figs" in page
    assert ".rule-fig-svg svg { display: block; width: 100%; height: auto;" in page
    # 図の番号の丸は戦略のページの中だけ見本の青（仮置き 37）。詳しい説明のページは紺のまま。
    assert research_viewer.FIGURE_MARK_COLOR == figures._C_MARK
    assert f"r='9' fill='{figures._C_MARK}'" in first  # 図の番号の丸（CSS で替える対象）
    assert f'.strategy-figs svg circle[fill="{figures._C_MARK}"] {{ fill: var(--accent); }}' in page
    assert ".strategy-figs .rule-steps li::before { background: var(--accent); }" in page
    # 部品の無い図は見本どおり「条件なし」の枠と理由の 1 文（D43 §5.4.1 の 6-2）。枠の文字は
    # HTML の文（CSS の `content` ではない。D43 v0.13）。
    for pane in (first, second):
        assert "<p><span class='absent-label'>条件なし</span>" in pane
    assert ".strategy-figs .rule-fig.absent .absent-label { display: flex; height: 120px;" in page
    assert 'content: "条件なし"' not in page


#: PR #414 の時点の「条件なし」の枠の CSS（`p::before` の `content`）の宣言。HTML の文に移しても
#: 枠の見た目の宣言は同じ（D43 v0.13）。
_OLD_ABSENT_RULE = (
    '.strategy-figs .rule-fig.absent p::before { content: "条件なし"; display: flex;'
    " height: 120px;\n"
    "  align-items: center; justify-content: center; margin-bottom: 8px; background: var(--soft);\n"
    "  border-radius: 4px; font-size: 14px; }"
)


def _declarations(rule: str) -> list[str]:
    body = rule.split("{", 1)[1].rsplit("}", 1)[0]
    return [part.strip() for part in body.split(";") if part.strip()]


def test_the_no_condition_box_keeps_its_look_as_html_text(demo: Path) -> None:
    """「条件なし」を CSS の文字から HTML の文に移しても見た目が変わらない（PR #414 の設計適合
    レビューの軽い指摘。D43 v0.13）: (1) 枠の宣言は前の `::before` から `content` を除いたものと
    同じ、(2) 枠は理由の段落の最初の子（`::before` と同じ場所）、(3) 詳しい説明のページは枠を
    出さないまま（前も出していない）、(4) 一覧のページには部品の無い図が出ない（変わらない）。"""
    page, data = _strategy(demo, "c_a20261205_trend_reclaim_eurjpy")
    (new_rule,) = re.findall(r"\.strategy-figs \.rule-fig\.absent \.absent-label \{[^}]*\}", page)
    old = [d for d in _declarations(_OLD_ABSENT_RULE) if not d.startswith("content:")]
    assert _declarations(new_rule) == old
    assert ".strategy-figs .rule-fig.absent p { font-size: 13px; }" in page  # 段落は前のまま
    pane = data["versions"][0]["strategy"]
    (paragraph,) = re.findall(r"<figure class='rule-fig absent'[^>]*>.*?</figure>", pane)
    label = r"</figcaption><p><span class='absent-label'>条件なし</span>[^<]+</p>"
    assert re.search(label, paragraph)
    readback = _read(demo / "cards" / "a-20261205-trend-reclaim.html")
    assert "<figure class='rule-fig absent'" in readback and "absent-label" not in readback
    assert "条件なし" not in readback
    assert "absent-label" not in _read(demo / "index.html")


@needs_node
def test_the_no_condition_box_survives_the_page_script(demo: Path, tmp_path: Path) -> None:
    """戦略のページのスクリプトが「戦略」のタブの中身を入れ替えても、枠の文字はそのまま出る。"""
    page, _ = _strategy(demo, "c_a20261205_trend_reclaim_eurjpy")
    (opened, *_) = _run_strategy(tmp_path, page)
    assert opened["active"] == "戦略"
    assert "<p><span class='absent-label'>条件なし</span>" in opened["pane"]


def test_s10_s11_strategies_without_a_card(demo: Path) -> None:
    _, legacy = _strategy(demo, "h2_daily_uptrend_h1_ema_cross")
    for version in legacy["versions"]:
        assert NO_CARD_TEXT in version["strategy"]
        assert "詳しい説明" not in version["strategy"] and "<a " not in version["strategy"]
        assert "<h2>ルール</h2>" not in version["strategy"]
    assert legacy["label"] == "daily_uptrend_h1_ema_cross（USDJPY）"
    _, missing = _strategy(demo, "c_a20261214_gap_fade_eurusd")
    assert CARD_NOT_HERE_TEXT in missing["pending"]["strategy"]
    assert "<span class='badge run'>進行中</span>" in missing["pending"]["head"]


def test_s_dup_names_show_the_formal_id_on_the_strategy_page(demo: Path) -> None:
    _, data = _strategy(demo, "c_h20261130_trend_pullback_audjpy")
    assert data["dup"] is True
    assert 'const title = esc(data.label) + (data.dup ? `<small class="id">' in _read(
        demo / "strategies" / "c_h20261130_trend_pullback_audjpy.html"
    )


# --- 書き出し・5 分ごとの処理 ------------------------------------------------------------------


def test_the_strategy_folder_is_replaced_whole(tmp_path: Path) -> None:
    """作り直しは `strategies.next/` に全部書いてから置き換える。消えた戦略のファイルは残らない
    （仮置き 24）。`--strategies-next` を渡したときは置き換えない（5 分ごとの処理が置き換える）。"""
    viewer = tmp_path / "runs" / "viewer"
    old = viewer / "strategies" / "gone.html"
    old.parent.mkdir(parents=True)
    old.write_text("x", encoding="utf-8")
    card = tmp_path / "research" / "hypotheses" / "queue" / "h-20261212-range-breakout.yaml"
    card.parent.mkdir(parents=True)
    card.write_bytes(demo_screens._card("h-20261212-range-breakout", "human", "GBPJPY"))
    staging = tmp_path / "staging"
    args = ["--runs-root", str(tmp_path), "--repo-root", str(tmp_path)]
    assert research_viewer.main([*args, "--strategies-next", str(staging)]) == 0
    assert old.is_file() and (staging / "c_h20261212_range_breakout_gbpjpy.html").is_file()
    assert research_viewer.main(args) == 0
    assert sorted(p.name for p in (viewer / "strategies").iterdir()) == [
        "c_h20261212_range_breakout_gbpjpy.html"
    ]
    # 書きかけ・退けたフォルダは残らない（残るのは排他の印のファイルと、「診断」のタブの材料の
    # キャッシュ（D48 §8.3・第9.4節の P4）だけ）。
    assert sorted(p.name for p in viewer.iterdir()) == [
        ".strategies.lock",
        "diagnostics_cache.json",
        "index.html",
        "strategies",
    ]


def _ended_pid() -> int:
    """もう無いプロセスの番号（すぐ終わる子のプロセスを起動して待つ）。"""
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def _plant_leftovers(viewer: Path) -> tuple[set[str], set[str]]:
    """強制終了されたツールが残す形の書きかけと、消してはいけないものを人工的に置く。
    （消えるべき名前, 残るべき名前）を返す。"""
    dead, alive = _ended_pid(), os.getppid()  # 親（このテストを実行しているもの）は生きている
    viewer.mkdir(parents=True, exist_ok=True)
    gone = {
        f"strategies.next.{dead}.ab_c12de",  # 戦略のページの書きかけ
        f"strategies.old.{dead}",  # 置き換えで退けた前のフォルダ
        f".index.html.{dead}.tmp",  # 一覧のページの書きかけ
    }
    for name in gone:
        if name.endswith(".tmp"):
            (viewer / name).write_text("half", encoding="utf-8")
        else:
            (viewer / name).mkdir()
            (viewer / name / "x.html").write_text("half", encoding="utf-8")
    kept_dirs = {
        f"strategies.next.{alive}.livewrit",  # 生きているプロセスの書きかけ
        "strategies.next.abcd_123",  # 番号の無い古い形（作ったプロセスを確かめられない）
        "notes",  # 人間や他のツールのもの
    }
    kept_files = {
        f".index.html.{alive}.tmp",
        f"strategies.old.{dead}x",  # 名前が合わない
        "index.next.html",  # 5 分ごとの処理の書きかけ（次の作り直しが上書きする）
        "memo.txt",
    }
    for name in kept_dirs:
        (viewer / name).mkdir()
    for name in kept_files:
        (viewer / name).write_text("keep", encoding="utf-8")
    # 種類の違うもの（書きかけのフォルダの名前のファイル）とリンクにも触れない。
    (viewer / f"strategies.next.{dead}.notadir1").write_text("keep", encoding="utf-8")
    (viewer / f"strategies.old.{dead}0").symlink_to(viewer / "notes")
    kept = kept_dirs | kept_files | {f"strategies.next.{dead}.notadir1", f"strategies.old.{dead}0"}
    return gone, kept


def test_leftovers_of_a_killed_run_are_swept_when_publishing(tmp_path: Path) -> None:
    """ツールが強制終了されると書きかけが画面のフォルダに残る（PR #414 の設計適合レビューの軽い
    指摘）。次にツールを単独で実行したとき、錠の中で、このツールがプロセス番号を入れて作った名前で
    そのプロセスがもう無いものだけを消す（D43 §5.1 の v0.13 の注記）。"""
    viewer = tmp_path / "runs" / "viewer"
    gone, kept = _plant_leftovers(viewer)
    card = tmp_path / "research" / "hypotheses" / "queue" / "h-20261212-range-breakout.yaml"
    card.parent.mkdir(parents=True)
    card.write_bytes(demo_screens._card("h-20261212-range-breakout", "human", "GBPJPY"))
    assert research_viewer.main(["--runs-root", str(tmp_path), "--repo-root", str(tmp_path)]) == 0
    names = {p.name for p in viewer.iterdir()}
    assert names.isdisjoint(gone)
    # 「診断」のタブの材料のキャッシュ（D48 §8.3・第9.4節の P4）も画面のフォルダに書かれる。
    assert names == kept | {
        ".strategies.lock",
        "diagnostics_cache.json",
        "index.html",
        "strategies",
    }
    assert (viewer / "notes").is_dir()  # リンクの先も消さない


def test_leftovers_are_swept_by_the_tick_too(tmp_path: Path) -> None:
    """5 分ごとの処理の置き換えも、同じ錠の中で同じ決まりで書きかけを消す。"""
    from tests.unit.tools.test_progress_page import _git
    from tools.viewer.progress_page import tick

    StateStore(tmp_path / "runs" / "runner" / "state").save_global(GlobalState())
    viewer = tmp_path / "runs" / "viewer"
    gone, kept = _plant_leftovers(viewer)

    def rebuild(command: Sequence[str], cwd: Path) -> tuple[int, str]:
        if command[2] == "tools.viewer.research_viewer":
            staging = Path(command[command.index("--strategies-next") + 1])
            staging.mkdir(parents=True)
            (staging / "new.html").write_text("new", encoding="utf-8")
            Path(command[command.index("--out") + 1]).write_text("new list", encoding="utf-8")
        return 0, ""

    assert tick(tmp_path, now=NOW, git=_git(), rebuild=rebuild) == 0
    names = {p.name for p in viewer.iterdir()}
    assert names.isdisjoint(gone)
    assert kept - {"index.next.html"} <= names  # 一覧の書きかけは今回の置き換えで入れ替わる
    assert (viewer / "index.html").read_text(encoding="utf-8") == "new list"


def test_the_sweep_keeps_what_it_cannot_prove_it_made(tmp_path: Path) -> None:
    """消すかどうかの見分け: 自分のプロセス・番号 0・確かめられない番号は消さない。"""
    viewer = tmp_path / "viewer"
    viewer.mkdir()
    for name in (f"strategies.next.{os.getpid()}.selfmade", "strategies.next.0.zeropid0"):
        (viewer / name).mkdir()
    assert research_viewer.sweep_leftovers(viewer) == []
    assert research_viewer.sweep_leftovers(tmp_path / "missing") == []  # フォルダが無い
    dead = _ended_pid()
    (viewer / f".progress.html.{dead}.tmp").write_text("x", encoding="utf-8")
    (viewer / f".index.html.{dead}.tmp").write_text("x", encoding="utf-8")
    # 一覧の名前を渡すと、その名前の書きかけだけを見る。
    swept = research_viewer.sweep_leftovers(viewer, "progress.html")
    assert swept == [f".progress.html.{dead}.tmp"]
    assert (viewer / f".index.html.{dead}.tmp").is_file()


def test_the_main_worktree_gives_cards_state_and_figures(tmp_path: Path) -> None:
    """実行の包みは実験の worktree を `--repo-root` に渡す。カード・実行基盤の状態・台本は
    `--main-root`（主の worktree）から読む（Codex 2 巡目の P1）。"""
    main, worktree = tmp_path / "main", tmp_path / "worktree"
    worktree.mkdir()
    card_id, symbol = "a-20261210-ema-pullback", "USDJPY"
    raw = demo_screens._card(card_id, "ai", symbol)
    card = main / "research" / "hypotheses" / "taken" / f"{card_id}.yaml"
    card.parent.mkdir(parents=True)
    card.write_bytes(raw)
    figures_dir = main / "runs" / "runner" / "figures"
    figures_dir.mkdir(parents=True)
    (figures_dir / f"{card_id}.figure.yaml").write_bytes(demo_screens._demo_script(card_id, raw))
    store = StateStore(main / "runs" / "runner" / "state")
    store.save_global(GlobalState(cards=[card_id]))
    store.save_card(CardState(card_id=card_id, mouth="ai", phase="C4", symbol=symbol))
    args = ["--runs-root", str(main), "--repo-root", str(worktree), "--main-root", str(main)]
    assert research_viewer.main(args) == 0
    index = _read(main / "runs" / "viewer" / "index.html")
    (row,) = _json_block(index, "index")["rows"]
    assert (row["st"], row["label"]) == ("run", "ema_pullback（USDJPY）")
    assert research_viewer.FALLBACK_NOTE not in index  # 状態が読めている
    page = _read(main / "runs" / "viewer" / "strategies" / "c_a20261210_ema_pullback_usdjpy.html")
    assert "<svg viewBox='0 0 820 300'" in page.replace("\\u003c", "<")  # 主の worktree の台本の図


def test_publishing_waits_for_a_concurrent_publisher(tmp_path: Path) -> None:
    """実行の包みと 5 分ごとの処理が同時に画面を作り直すとき、戦略のページのフォルダと一覧の
    ページは 1 組で錠の中で置き換える（Codex 1・3 巡目の P1: 片方の一覧と他方のフォルダが混ざると
    一覧のリンク先が欠ける）。錠を持たれている間は待ち、後に錠を取ったほうの組がそろって残る。"""
    card = tmp_path / "research" / "hypotheses" / "queue" / "h-20261212-range-breakout.yaml"
    card.parent.mkdir(parents=True)
    card.write_bytes(demo_screens._card("h-20261212-range-breakout", "human", "GBPJPY"))
    viewer = tmp_path / "runs" / "viewer"
    errors: list[BaseException] = []

    def run() -> None:
        try:
            assert (
                research_viewer.main(["--runs-root", str(tmp_path), "--repo-root", str(tmp_path)])
                == 0
            )
        except BaseException as exc:  # noqa: BLE001  別のスレッドの失敗をテストに返す
            errors.append(exc)

    with research_viewer.publish_lock(viewer):  # 5 分ごとの処理が公開している間
        thread = threading.Thread(target=run)
        thread.start()
        time.sleep(1.0)
        assert not (viewer / "index.html").exists()  # 一覧もフォルダも出さずに待っている
        assert not (viewer / "strategies").exists()
    thread.join(timeout=30)
    assert errors == []
    names = {p.name for p in viewer.iterdir()}
    assert names == {".strategies.lock", "diagnostics_cache.json", "index.html", "strategies"}
    index = _json_block(_read(viewer / "index.html"), "index")
    assert {row["file"] for row in index["rows"]} == {
        f"strategies/{p.name}" for p in (viewer / "strategies").iterdir()
    }


def test_the_runner_classes_enter_the_fingerprint(tmp_path: Path) -> None:
    """5 分ごとの処理の入力の指紋の 5 つ目の部分（D43 §5.3）: 段が C0 → C1 になると変わる。"""
    from tools.viewer.progress_data import fingerprint_local

    state = tmp_path / "runs" / "runner" / "state"
    assert fingerprint_part(state) == UNREADABLE and runner_cards(state) is None

    def head(_: Path) -> str:
        return "a" * 40

    store = StateStore(state)
    store.save_global(GlobalState(cards=["a-20261210-sample-card"]))
    store.save_card(CardState(card_id="a-20261210-sample-card", mouth="ai", phase="C0"))
    waiting = fingerprint_local(tmp_path, head)
    assert fingerprint_part(state) == [["a-20261210-sample-card", WAITING]]
    store.save_card(CardState(card_id="a-20261210-sample-card", mouth="ai", phase="C3"))
    assert fingerprint_part(state) == [["a-20261210-sample-card", RUNNING]]
    assert fingerprint_local(tmp_path, head) != waiting
    store.card_path("a-20261210-sample-card").write_text("{", encoding="utf-8")
    assert fingerprint_part(state) == [["a-20261210-sample-card", UNREADABLE]]


def test_the_tick_swaps_the_strategy_folder_with_the_list_page(tmp_path: Path) -> None:
    from tests.unit.tools.test_progress_page import _git
    from tools.viewer.progress_page import tick

    StateStore(tmp_path / "runs" / "runner" / "state").save_global(GlobalState())
    viewer = tmp_path / "runs" / "viewer"
    (viewer / "strategies").mkdir(parents=True)
    (viewer / "strategies" / "gone.html").write_text("old", encoding="utf-8")
    calls: list[list[str]] = []

    def rebuild(command: Sequence[str], cwd: Path) -> tuple[int, str]:
        calls.append(list(command))
        if command[2] == "tools.viewer.research_viewer":
            out = Path(command[command.index("--out") + 1])
            staging = Path(command[command.index("--strategies-next") + 1])
            staging.mkdir(parents=True)
            (staging / "new.html").write_text("new", encoding="utf-8")
            out.write_text("new list", encoding="utf-8")
        return 0, ""

    assert tick(tmp_path, now=NOW, git=_git(), rebuild=rebuild) == 0
    assert (viewer / "index.html").read_text(encoding="utf-8") == "new list"
    assert sorted(p.name for p in (viewer / "strategies").iterdir()) == ["new.html"]
    assert not (viewer / "strategies.next").exists()
    assert (viewer / research_viewer.PUBLISH_LOCK).is_file()  # 実行の包みと同じ錠で公開した
    assert calls[1][-2:] == ["--strategies-next", str(viewer / "strategies.next")]
