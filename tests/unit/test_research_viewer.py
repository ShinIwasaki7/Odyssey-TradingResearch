"""研究の画面（tools/viewer）のテスト。

実験の版のディレクトリは手書きの合成データで作る（実データ・実際の成績には触れない）。記録票は
実行のときの実験設定と戦略宣言の全文（`resolved_files`）だけを持つ最小の形にする。レポートは
`search_report.py` と同じ見出しの並びで、値は作り物。
"""

from __future__ import annotations

import builtins
import io
import json
import os
import re
import shutil
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import yaml

from odyssey_fx.evaluation.adapters import search_report as writer
from odyssey_fx.evaluation.adapters.fs_store import experiment_manifest_payload
from odyssey_fx.evaluation.domain.experiment import ResolvedFile
from odyssey_fx.evaluation.domain.search import StandardPurpose
from tests.fixtures.evaluation.experiments import make_manifest
from tests.fixtures.hypothesis_cards import card_bytes, card_data, workspace
from tools.cards import readback
from tools.ops.hypothesis_cards.generate import generate
from tools.ops.hypothesis_cards.repo import DirView
from tools.viewer import research_viewer as rv
from tools.viewer.markdown_html import convert, inline, split_cells

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

STRATEGY_V1 = """# 合成の戦略。日足の上昇局面で 1 時間足の
# 移動平均を上抜けたら買う。
#
# - 部品は `ema` と `breakout_trigger`。
#   続きの行。

schema_version: 1
strategy_id: "synthetic_cross"
version: 1
components:
  - instance_id: "h1_ema"
    component: "ema"
    component_version: 1
    inputs:
      prices:
        - "market:USDJPY/1h/bid:CLOSE"
    parameters:
      period: {type: "INT", value: 20}
      window_bars: {type: "INT", value: 150}
    triggers:
      - {name: "h1", when: "bar_close", series: "USDJPY/1h/bid"}
  - instance_id: "take_profit"
    component: "fixed_rr_take_profit"
    component_version: 1
    inputs:
      position:
        - "runtime:POSITION"
    parameters:
      reward_risk: {type: "FLOAT", value: 1.5}
    triggers:
      - {name: "filled", when: "runtime_event", event: "POSITION_OPENED"}
roles:
  trigger: "h1_ema.value"
  exit: "take_profit.action"
"""


def experiment_text(version: int, periods: list[int], lineage: bool = False) -> str:
    lineage_text = (
        "lineage:\n"
        '  derived_from: {experiment_id: "abc123def4567890", execution: 1}\n'
        "  change_kinds: [PARAMETERS]\n"
        '  note: "期間の軸を上側へ動かす <理由>"\n'
        if lineage
        else ""
    )
    return (
        f"# 合成の実験設定 版 {version}\n"
        "schema_version: 2\n"
        "id: synthetic_cross\n"
        f"version: {version}\n"
        f"{lineage_text}"
        'hypothesis: "合成の仮説の文"\n'
        "research_policy: {id: research_policy, version: 3}\n"
        'strategy: "configs/strategies/synthetic_cross_v1.yaml"\n'
        'execution_series: "USDJPY/15m/bid"\n'
        'account: {currency: JPY, initial_balance: "1000000"}\n'
        "search_plan:\n"
        "  kind: GRID\n"
        "  max_trials: 4\n"
        "  axes:\n"
        f"    - {{instance: h1_ema, parameter: period, values: {periods}}}\n"
        "    - {instance: take_profit, parameter: reward_risk, values: [1.5, 3.0]}\n"
        "split: STANDARD\n"
        "final_holdout: NONE\n"
    )


REPORT = """# 実験レポート: synthetic_cross 版 1

保存済みの成果物だけから作った表示である（記録票・結末記録）。正本はそれらの
成果物であり、このファイルは結果のダイジェストに入らない。

## 1. 判定

用途: 共通基準の判定

| 組 | 判定 | 収益性 |
|---|---|---|
| 標準 | 共通基準を満たさない | 満たさない |
| 候補 | 共通基準を満たさない | 満たさない |

### 標準の組（standard）

- 判定: 共通基準を満たさない
  - 理由: `NET_RETURN_RATE` が条件を割った
- 証拠: 十分

## 3. fold ごとの成績

| fold | 純収益率 | 取引件数 | 注記 |
|---|---|---|---|
| 0 | -0.012345 | 12 | a \\| b |
| 1 | 0.034567 | 9 | x<y |
"""


def write_run(root: Path, version: int, periods: list[int], lineage: bool = False) -> Path:
    directory = root / "runs" / "experiments" / "synthetic_cross" / f"v{version}"
    directory.mkdir(parents=True)
    manifest = {
        "experiment_id": f"{version}" * 64,
        "experiment_name": "synthetic_cross",
        "experiment_version": version,
        "git_commit": "e521f56568da33aabfaa2d84bad4070b429d8d18",
        "resolved_files": [
            {"role": "experiment", "text": experiment_text(version, periods, lineage)},
            {"role": "strategy", "text": STRATEGY_V1},
        ],
    }
    (directory / "experiment_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    outcome = {"status": "COMPLETED", "search": {"combined": {"verdict": "BELOW_STANDARD"}}}
    (directory / "experiment_outcome.json").write_text(json.dumps(outcome), encoding="utf-8")
    (directory / "report.md").write_text(REPORT, encoding="utf-8")
    (directory / "exit_code.txt").write_text("0\n", encoding="utf-8")
    (directory / "started_at_utc.txt").write_text("2026-10-26T15:04:38Z\n", encoding="utf-8")
    (directory / "time.log").write_text(
        "      5200000000  maximum resident set size\n", encoding="utf-8"
    )
    return directory


def write_registered(repo: Path, version: int, periods: list[int]) -> None:
    configs = repo / "configs" / "experiments"
    configs.mkdir(parents=True, exist_ok=True)
    (configs / f"synthetic_cross_v{version}.yaml").write_text(
        experiment_text(version, periods, lineage=True), encoding="utf-8"
    )
    strategies = repo / "configs" / "strategies"
    strategies.mkdir(parents=True, exist_ok=True)
    (strategies / "synthetic_cross_v1.yaml").write_text(STRATEGY_V1, encoding="utf-8")


def make_fixture(root: Path) -> None:
    """版 1 は実行済み、版 2 は事前登録だけ（未実行）。"""
    write_run(root, 1, [20, 50])
    write_registered(root, 1, [20, 50])
    write_registered(root, 2, [50, 75])


# --- Markdown の変換 ---------------------------------------------------------------


def test_split_cells_unescapes_pipe_and_backslash() -> None:
    assert split_cells("| a \\| b | c\\\\d |") == ["a | b", "c\\d"]


def test_inline_escapes_html_and_keeps_code_literal() -> None:
    assert inline("x<y **太字** `**a**<b>`") == (
        "x&lt;y <strong>太字</strong> <code>**a**&lt;b&gt;</code>"
    )


def test_convert_splits_sections_and_builds_tables_and_nested_lists() -> None:
    document = convert(REPORT)
    assert document.title == "実験レポート: synthetic_cross 版 1"
    assert [section.title for section in document.sections] == ["1. 判定", "3. fold ごとの成績"]
    first = document.sections[0].html
    assert "<table>" in first and "<th>判定</th>" in first
    assert "<ul><li>判定: 共通基準を満たさない<ul><li>理由:" in first
    assert "</li></ul></li><li>証拠: 十分</li></ul>" in first
    folds = document.sections[1].html
    assert '<td class="num">-0.012345</td>' in folds
    assert "<td>a | b</td>" in folds
    assert "<td>x&lt;y</td>" in folds


def test_interval_columns_show_dates_only() -> None:
    document = convert(
        "## 節\n\n| fold | 選定区間 | 検証区間 | 注記 |\n|---|---|---|---|\n"
        "| 0 | [2017-03-25T12:00:00Z, 2019-03-23T12:00:00Z) | "
        "[2019-03-23T12:00:00Z, 2020-03-21T12:00:00Z) | [2017-03-25T12:00:00Z, x) |\n"
        "| 1 | 対象外 | なし | |\n"
        "\n| 単位 | 実行区間 |\n|---|---|\n| f0 | [2017-01-01T00:00:00Z, 2017-02-01T00:00:00Z) |\n"
    )
    body = document.sections[0].html
    assert "<td>2017-01-01 〜 2017-02-01</td>" in body
    assert "<td>2017-03-25 〜 2019-03-23</td>" in body
    assert "<td>2019-03-23 〜 2020-03-21</td>" in body
    assert "T12:00:00Z, x)" in body  # 対象の列でなければ変えない
    assert "<td>対象外</td>" in body  # 区間の形でなければ変えない


def test_pipe_lines_without_separator_are_text_and_terminate() -> None:
    """区切り行の無い `|` の行（途中で切れた表など）は文字として出し、止まる（Codex 1 巡目）。"""
    for source, expected in (
        ("## 節\n\n| 見出し |\n", "<p>| 見出し |</p>"),
        ("## 節\n\n| a | b |\n| 1 | 2 |\n", "<p>| a | b |<br>| 1 | 2 |</p>"),
        ("## 節\n\n本文\n| x |\n", "<p>本文<br>| x |</p>"),
        ("## 節\n\n本文\n| h |\n|---|\n| 1 |\n", '<p>本文</p>\n<div class="table-wrap">'),
    ):
        assert convert(source).sections[0].html.startswith(expected), source


def test_convert_keeps_unknown_syntax_as_text() -> None:
    document = convert("## 節\n\n> 引用\n1. 番号\n")
    assert "&gt; 引用<br>1. 番号" in document.sections[0].html


# --- 集める・画面 -------------------------------------------------------------------


def test_collect_reads_run_and_registered_versions(tmp_path: Path) -> None:
    make_fixture(tmp_path)
    experiments = rv.collect(tmp_path, tmp_path)
    assert [exp.name for exp in experiments] == ["synthetic_cross"]
    versions = experiments[0].versions
    assert [(view.version, view.status) for view in versions] == [(1, "done"), (2, "registered")]
    assert versions[0].verdict == "BELOW_STANDARD"
    assert versions[0].facts.max_memory_bytes == 5200000000
    assert versions[1].report is None
    report = versions[0].report
    assert report is not None and report.preamble == ""  # 「保存済みの成果物…」は出さない
    assert "保存済みの成果物" in convert(REPORT).preamble  # 変換そのものは落とさない


def test_unrelated_configs_are_not_listed(tmp_path: Path) -> None:
    make_fixture(tmp_path)
    other = tmp_path / "configs" / "experiments" / "other.yaml"
    other.write_text(experiment_text(1, [5]).replace("synthetic_cross", "other"), encoding="utf-8")
    assert [exp.name for exp in rv.collect(tmp_path, tmp_path)] == ["synthetic_cross"]


def test_stopped_run_is_marked(tmp_path: Path) -> None:
    directory = write_run(tmp_path, 1, [20, 50])
    (directory / "experiment_outcome.json").unlink()
    (directory / "exit_code.txt").write_text("1\n", encoding="utf-8")
    view = rv.collect(tmp_path, tmp_path)[0].versions[0]
    assert view.status == "stopped" and view.verdict is None
    assert "終了コード 1" in view.status_label


def test_strategy_html_shows_comment_components_and_axes(tmp_path: Path) -> None:
    make_fixture(tmp_path)
    view = rv.collect(tmp_path, tmp_path)[0].versions[0]
    page = rv.strategy_html(view)
    assert "合成の戦略。日足の上昇局面で 1 時間足の移動平均を上抜けたら買う。" in page
    assert "<li>部品は <code>ema</code> と <code>breakout_trigger</code>。続きの行。</li>" in page
    assert "1 時間足の終値（USDJPY bid）" in page
    assert "探索 20 / 50" in page
    assert "保有中のポジション" in page


def test_conditions_are_shown_in_japanese_with_units() -> None:
    experiment = {
        "execution_series": "USDJPY/15m/bid",
        "account": {"account_id": "ACC1", "currency": "JPY", "initial_balance": "1000000"},
        "risk_policy": {"trial_risk_rate": "0.02", "account_risk_cap": "0.20"},
        "cost_model": {
            "commission_per_unit": "0.001",
            "entry_slippage": "0.01",
            "close_slippage": "0.01",
            "spread_offset": "0.02",
        },
        "execution_policy": {
            "entry_delay_bars": 0,
            "entry_valid_for": "PT20M",
            "close_valid_for": "PT20M",
            "adverse_fill_limits": {"USDJPY": "0.05"},
            "reference_quote_source": "EXECUTION_SERIES_LAST_CLOSE",
            "new_key": "x",
        },
    }
    page = rv._conditions_table(experiment)
    for expected in (
        "<td title='account_id'>口座名</td><td>ACC1</td>",
        "<td title='initial_balance'>初期残高</td><td>1,000,000 円</td>",
        "<td title='trial_risk_rate'>1取引のリスク上限</td><td>残高の 2%</td>",
        "<td>残高の 20%</td>",
        "<td>1 通貨あたり 0.001 円（片道）</td>",
        "1 万通貨なら片道 10 円",
        "<td>0.02 円（2 pip）固定</td>",
        "<td>0.01 円（1 pip）</td>",
        "最初の15 分足の始値で約定する",
        "<td>20 分</td>",
        "<td>USDJPY 0.05 円（5 pip）</td>",
        "<td>直前に確定した15 分足の終値</td>",
        "<td title='new_key'>new_key</td><td>x</td>",
        "<th>執行の系列</th><td>USDJPY/15m/bid</td>",
    ):
        assert expected in page, expected


def test_change_html_shows_lineage_and_changed_axis(tmp_path: Path) -> None:
    make_fixture(tmp_path)
    first, second = rv.collect(tmp_path, tmp_path)[0].versions
    change = rv.change_html(second, first)
    assert "格子の値・軸の変更（PARAMETERS）" in change
    assert "期間の軸を上側へ動かす &lt;理由&gt;" in change
    assert re.search(
        r"<tr class='changed'><td><code>h1_ema.period</code>.*20 / 50.*50 / 75", change
    )
    assert "変わっていない" in change
    assert rv.change_html(first, None) == ""


def test_main_shows_when_the_work_copy_was_fetched(tmp_path: Path) -> None:
    """研究の保存先の作業用の写しから作った画面は、取ってきた時刻を上の帯の右端に埋め込む（D37
    仮置き 53、D43 の仮置き 10）。写しの記録が無い（手元の `runs/`）ときは埋め込まない。"""
    make_fixture(tmp_path)
    out = tmp_path / "runs" / "viewer" / "index.html"
    strategy = tmp_path / "runs" / "viewer" / "strategies" / "synthetic_cross.html"
    assert rv.main(["--runs-root", str(tmp_path), "--repo-root", str(tmp_path)]) == 0
    for page in (out, strategy):
        assert "data-fetched" not in page.read_text(encoding="utf-8")
    (tmp_path / ".workcopy.json").write_text(
        json.dumps({"fetched_at": "2026-12-06T01:02:03Z", "objects": {}}), encoding="utf-8"
    )
    assert rv.main(["--runs-root", str(tmp_path), "--repo-root", str(tmp_path)]) == 0
    for page in (out, strategy):
        text = page.read_text(encoding="utf-8")
        assert "data-fetched='2026-12-06T01:02:03Z'" in text
        assert re.search(
            r"<noscript><style>[^<]*</style><span class='right stale'>データは 12/6 \d\d:\d\d 時点",
            text,
        )
        assert "研究の保存先から取得した時刻" in _bar(text)  # マウスを重ねたときの文


def test_main_writes_page_without_printing_numbers(tmp_path: Path, capsys: object) -> None:
    make_fixture(tmp_path)
    assert rv.main(["--runs-root", str(tmp_path), "--repo-root", str(tmp_path)]) == 0
    page = strategy_page_text(tmp_path, "synthetic_cross")
    payload = page.split('<script id="data" type="application/json">', 1)[1].split("</script>")[0]
    assert "</" not in payload.replace("<\\/", "")
    data = json.loads(payload)
    versions = data["versions"]
    assert [v["version"] for v in versions] == [1, 2]
    assert [s["title"] for s in versions[0]["sections"]] == ["1. 判定", "3. fold ごとの成績"]
    printed = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "戦略 1 件・版 2 件・戦略のページ 1 枚" in printed
    assert "0.012345" not in printed


# --- 「戦略」の「詳しい説明 ↗」（D43 §5.4.1 の 6-4、仮置き 11。D30-10 (a) を置き換え） --------

CARD_EXPERIMENT = "c_h20261120_dual_ema_gbpusd"
CARD_ID = "h-20261120-dual-ema"


def write_card_run(root: Path, version: int, name: str = CARD_EXPERIMENT) -> None:
    """カードから作った名前の実験の版（記録票だけの最小の形。人工の値）。"""
    directory = root / "runs" / "experiments" / name / f"v{version}"
    directory.mkdir(parents=True)
    text = experiment_text(version, [20, 50]).replace("synthetic_cross", name)
    manifest = {
        "experiment_name": name,
        "experiment_version": version,
        "resolved_files": [
            {"role": "experiment", "text": text},
            {"role": "strategy", "text": STRATEGY_V1},
        ],
    }
    (directory / "experiment_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def write_readback(root: Path, text: str = "x") -> None:
    readback = root / "runs" / "viewer" / "cards" / f"{CARD_ID}.html"
    readback.parent.mkdir(parents=True)
    readback.write_text(text, encoding="utf-8")


def write_card_index(root: Path, text: str = "x") -> None:
    index = root / "runs" / "viewer" / "cards" / "index.html"
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_text(text, encoding="utf-8")


def page_text(root: Path) -> str:
    """一覧のページ。"""
    return (root / "runs" / "viewer" / "index.html").read_text(encoding="utf-8")


def strategy_page_text(root: Path, name: str = CARD_EXPERIMENT) -> str:
    """戦略のページ（`strategies/<実験の名前>.html`）。"""
    path = root / "runs" / "viewer" / "strategies" / f"{name}.html"
    return path.read_text(encoding="utf-8")


def page_versions(root: Path, name: str = CARD_EXPERIMENT) -> list[dict[str, object]]:
    payload = strategy_page_text(root, name).split('<script id="data" type="application/json">')
    data = json.loads(payload[1].split("</script>")[0])
    versions: list[dict[str, object]] = data["versions"]
    return versions


def run_viewer(root: Path, *extra: str) -> None:
    assert rv.main(["--runs-root", str(root), "--repo-root", str(root), *extra]) == 0


def test_card_ids_are_found_from_experiment_names_only_when_they_round_trip() -> None:
    assert rv.card_id_of_experiment(CARD_EXPERIMENT) == CARD_ID
    assert rv.card_id_of_experiment("c_a20261125_channel_trail_long_gbpjpy") == (
        "a-20261125-channel-trail-long"
    )
    assert rv.card_id_of_experiment("synthetic_cross") is None
    assert rv.card_id_of_experiment("c_h20261120_dual_ema_eurgbp") is None  # 研究の通貨でない
    assert rv.card_id_of_experiment("c_h20261120_x_gbpusd") is None  # 題が短すぎる


DETAILS_LINK = (
    "<a class='btn' href='../cards/{card}.html' target='_blank' rel='noopener'"
    " title='カード {card} の詳しい説明を別窓で開く'>詳しい説明 ↗</a>"
)


def test_u1_the_strategy_tab_links_the_details_page_once_without_reading_it(
    tmp_path: Path,
) -> None:
    """「詳しい説明 ↗」は別窓。ファイルの有無だけを見て、中身（とやめたカードの一覧）は読まない。
    外へのリンクはこの 1 つだけ（D43 §5.4.1 の 6-4、照合表 S8）。"""
    write_card_run(tmp_path, 1)
    write_card_run(tmp_path, 2)
    write_readback(tmp_path, "中身の印 MARKER-NOT-READ")
    write_card_index(tmp_path, "一覧の中身の印 INDEX-NOT-READ")
    run_viewer(tmp_path)
    page = strategy_page_text(tmp_path)
    assert "MARKER-NOT-READ" not in page and "INDEX-NOT-READ" not in page
    first, second = (str(v["strategy"]) for v in page_versions(tmp_path))
    link = DETAILS_LINK.format(card=CARD_ID)
    for strategy in (first, second):
        assert link in strategy
        assert strategy.count("<a ") == 1  # このタブから外へのリンクはこの 1 つだけ
        assert "読み戻し" not in strategy and "規則の図 ↗" not in strategy
        assert "カードの一覧" not in strategy and "cards/index.html" not in strategy
        assert "作り方" not in strategy  # あるときは作り方を出さない
    assert "<iframe" not in page
    # 相対パスは戦略のページの保存先のフォルダ（runs/viewer/strategies/）から
    # 詳しい説明のページに当たる。
    strategies = tmp_path / "runs" / "viewer" / "strategies"
    assert (strategies / f"../cards/{CARD_ID}.html").resolve().is_file()


def test_u1_a_missing_details_page_is_grey_with_a_closed_command(tmp_path: Path) -> None:
    write_card_run(tmp_path, 1)
    make_fixture(tmp_path)
    by_name = {exp.name: exp for exp in rv.collect(tmp_path, tmp_path)}
    card_view = by_name[CARD_EXPERIMENT].versions[0]
    assert (card_view.card_id, card_view.readback_file) == (CARD_ID, None)
    missing = rv.readback_link(card_view.card_id, card_view.readback_file, None)
    assert "<span class='btn off'>詳しい説明（まだ無い）</span>" in missing
    assert "<details class='raw how'><summary>作り方</summary>" in missing
    assert "python -m tools.cards.readback --all" in missing
    assert "<a " not in missing and "<iframe" not in missing
    write_readback(tmp_path)
    view = rv.collect(tmp_path, tmp_path)[0].versions[0]
    present = rv.readback_link(view.card_id, view.readback_file, None)
    assert "詳しい説明 ↗" in present and "作り方" not in present
    assert f"href='cards/{CARD_ID}.html'" in present  # 既定の保存先（runs/viewer/）から
    # カードから作った名前でない実験には「詳しい説明 ↗」を出さず、ルールと図の代わりに 1 文
    # （D43 の仮置き 21、照合表 S10）。
    other = rv.strategy_html(by_name["synthetic_cross"].versions[0])
    assert rv.readback_link(None, None, None) == ""
    assert "詳しい説明" not in other and "<a " not in other
    assert rv.NO_CARD_TEXT in other


def test_u1_the_link_paths_follow_the_output_folder(tmp_path: Path) -> None:
    write_card_run(tmp_path, 1)
    write_readback(tmp_path)
    write_card_index(tmp_path)
    out = tmp_path / "elsewhere" / "page.html"
    run_viewer(tmp_path, "--out", str(out))
    text = (out.parent / "strategies" / f"{CARD_EXPERIMENT}.html").read_text(encoding="utf-8")
    assert f"href='../../runs/viewer/cards/{CARD_ID}.html'" in text
    assert "cards/index.html" not in text
    assert f"href='strategies/{CARD_EXPERIMENT}.html'" not in out.read_text(encoding="utf-8")
    assert f'"file":"strategies/{CARD_EXPERIMENT}.html"' in out.read_text(encoding="utf-8")


# --- 「戦略」と「結果」の粒度と順（D43 §5.4、D30-12 (a)。受入テスト U2・U3） -------------------


def test_u2_the_strategy_tab_shows_the_rule_part_the_link_and_three_closed_folds(
    tmp_path: Path,
) -> None:
    make_fixture(tmp_path)
    write_card_run(tmp_path, 1)
    write_readback(tmp_path)
    by_name = {exp.name: exp for exp in rv.collect(tmp_path, tmp_path)}
    view = by_name[CARD_EXPERIMENT].versions[0]
    page = rv.strategy_html(view)
    order = [
        page.index(rv.CARD_NOT_HERE_TEXT),  # カードのファイルを渡していない（仮置き 38）
        page.index("詳しい説明 ↗"),
        page.index("<summary>仮説</summary>"),
        page.index("<summary>探索する軸</summary>"),
        page.index("<details class='sec more'>"),
    ]
    assert order == sorted(order)
    assert " open" not in page.split("<section class='folds'>", 1)[1]  # すべて閉じる
    details = page.split("<details class='sec more'>", 1)[1]
    titles = [
        "<h3>戦略の説明",
        "<h3>部品の組み合わせ</h3>",
        "<h4>役割</h4>",
        "<h3>実験の条件（全実験で揃える前提）</h3>",
        "戦略宣言の全文",
        "実験設定の全文",
        "<h3>実行の記録</h3>",
    ]
    positions = [details.index(title) for title in titles]
    assert positions == sorted(positions)  # 今の順のまま
    # 中身と字句は変えない（今までの章の文がそのまま入る）。
    assert "合成の戦略。日足の上昇局面で 1 時間足の移動平均を上抜けたら買う。" in details
    assert "1 時間足の終値（USDJPY bid）" in details
    assert "<th>状態</th><td>実行済み</td>" not in details  # 記録票だけの版は「実行中…」
    assert "<th>状態</th>" in details


def test_u2_later_versions_show_the_change_summary_instead_of_the_axes_fold(
    tmp_path: Path,
) -> None:
    make_fixture(tmp_path)
    first, second = rv.collect(tmp_path, tmp_path)[0].versions
    page = rv.strategy_html(second, previous=first)
    assert "<summary>前の版からの変更の要点</summary>" in page
    assert "<h3>版 1 からの変更</h3>" in page
    assert "<summary>探索する軸</summary>" not in page  # 同じ表を 2 回出さない
    assert "版 2: 格子（GRID）・試行数の上限 4" in page
    assert page.index("<summary>仮説</summary>") < page.index("<h3>版 1 からの変更</h3>")
    assert page.index("<h3>版 1 からの変更</h3>") < page.index("<details class='sec more'>")
    # 戦略宣言の差分は閉じた折りたたみに入れる。同じなら 1 行だけ。
    assert "戦略宣言は変わっていない（注記の行を除いて同じ）。" in page
    changed = replace(second, strategy_text=STRATEGY_V1.replace("value: 20", "value: 25"))
    change = rv.change_html(changed, first)
    assert "<details class='raw strategy-diff'><summary>戦略宣言の差分（注記の行を除く）" in change
    assert "<details class='raw strategy-diff' open" not in change


def test_u2_u3_the_strategy_page_opens_the_strategy_tab_first(tmp_path: Path) -> None:
    """最初に開くタブは「戦略」（D43 の決定 4。D30-13 (a) を置き換え）。「結果」は今のまま。"""
    make_fixture(tmp_path)
    run_viewer(tmp_path)
    page = strategy_page_text(tmp_path, "synthetic_cross")
    payload = page.split('<script id="data" type="application/json">', 1)[1].split("</script>")[0]
    assert json.loads(payload)["openSections"] == rv.OPEN_REPORT_SECTIONS == 2
    assert ': "strategy";' in page and 'hasResults(ver) ? "results"' not in page
    # D48 により「診断」を「結果」と「版の比較」の間に足した（前提の決定 3）。
    assert (
        'const TABS = [["strategy", "戦略"], ["results", "結果"], ["diagnostics", "診断"],\n'
        '    ["compare", "版の比較"]];'
    ) in page
    # 判定の要点（開く）→ ほかの節（閉じる）。トレードの図は出さない（D41 §5 の 1）。
    assert "${sectionsHtml(head, 0, true)}${sectionsHtml(rest, head.length, false)}" in page
    assert "const hasResults = (ver) => ver.sections.length > 0;" in page
    assert 'if (!ver.sections.length) return "";' in page
    assert "ver.charts" not in page and "hasCharts" not in page
    # 「版の比較」では戦略宣言の差分を開く（このタブは変えない）。
    assert 'pane.querySelectorAll("details.strategy-diff")) d.open = true;' in page
    assert "<iframe" not in page


def test_u3_the_viewer_scripts_parse(tmp_path: Path) -> None:
    """一覧のページと戦略のページのスクリプトの文法（node があるときだけ）。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node が無い")
    make_fixture(tmp_path)
    run_viewer(tmp_path)
    for index, text in enumerate(
        (page_text(tmp_path), strategy_page_text(tmp_path, "synthetic_cross"))
    ):
        script = text.split("<script>", 1)[1].split("</script>", 1)[0]
        path = tmp_path / f"viewer{index}.js"
        path.write_text(script, encoding="utf-8")
        result = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


# --- トレードの図はやめた（D41 §5 の 1、D41 の仮置き 2） ----------------------------------------


def write_charts(
    root: Path, version: int = 1, text: str = "x", thumbs: tuple[str, ...] = ()
) -> Path:
    """前に作った図のフォルダ（D41 の前の run が残したもの）。研究の画面はもう見ない。"""
    path = root / "runs" / "experiments" / "synthetic_cross" / f"v{version}" / "charts"
    path.mkdir(parents=True)
    (path / "index.html").write_text(text, encoding="utf-8")
    for kind in thumbs:
        (path / f"{kind}.svg").write_text(f"<svg>{kind.upper()}-NOT-READ</svg>", encoding="utf-8")
    return path / "index.html"


def test_d41_the_results_have_no_trade_chart_chapter_even_when_old_charts_exist(
    tmp_path: Path,
) -> None:
    make_fixture(tmp_path)
    write_charts(tmp_path, text="図の中身の印 CHARTS-NOT-READ", thumbs=("win", "loss"))
    run_viewer(tmp_path)
    page = strategy_page_text(tmp_path, "synthetic_cross")
    for marker in ("CHARTS-NOT-READ", "WIN-NOT-READ", "LOSS-NOT-READ", "<iframe"):
        assert marker not in page
    assert "トレードの図" not in page
    assert "charts/" not in page and "class='thumbs'" not in page
    for version in page_versions(tmp_path, "synthetic_cross"):
        assert "charts" not in version and "hasCharts" not in version
    assert not hasattr(rv, "charts_html")
    # 既にある図のフォルダは消さない（画面から外すだけ）。
    assert (tmp_path / "runs/experiments/synthetic_cross/v1/charts/index.html").is_file()


def test_d41_old_charts_do_not_open_the_results_tab_without_a_report(tmp_path: Path) -> None:
    """報告が無い版は、図のフォルダがあっても「結果」を開けない（「戦略」を最初に開く）。"""
    directory = write_run(tmp_path, 1, [20, 50])
    (directory / "report.md").unlink()
    write_charts(tmp_path)
    run_viewer(tmp_path)
    (version,) = page_versions(tmp_path, "synthetic_cross")
    assert version["sections"] == [] and "hasCharts" not in version
    page = strategy_page_text(tmp_path, "synthetic_cross")
    assert "const hasResults = (ver) => ver.sections.length > 0;" in page


def test_v1_the_viewer_opens_no_parquet_run_folder_or_chart_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Parquet・run のフォルダ・前に作った図のページ・縮小の図を開こうとすると落ちる形で確かめる。

    受入テスト V1（D41 で図の章を消した後も、図のファイルを開かない）。
    """
    make_fixture(tmp_path)
    chart = write_charts(tmp_path, thumbs=("win", "loss"))
    pictures = {(chart.parent / f"{kind}.svg").resolve() for kind in ("win", "loss")}
    run_dir = tmp_path / "runs" / "run_synthetic"
    (run_dir / "eval" / "e1").mkdir(parents=True)
    (run_dir / "OUTPUTS.parquet").write_bytes(b"PAR1")
    (run_dir / "eval" / "e1" / "TRADES.parquet").write_bytes(b"PAR1")
    (tmp_path / "runs" / "experiments" / "synthetic_cross" / "v1" / "X.parquet").write_bytes(b"P")

    def forbidden(path: object) -> bool:
        resolved = Path(os.fsdecode(path)).resolve()  # type: ignore[arg-type]
        return (
            resolved.suffix == ".parquet"
            or resolved == chart.resolve()
            or resolved in pictures
            or resolved.is_relative_to(run_dir.resolve())
        )

    real_open, real_path_open = builtins.open, Path.open
    real_scandir, real_listdir = os.scandir, os.listdir

    def guarded_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(file, (str, bytes, os.PathLike)) and forbidden(file):
            raise AssertionError(f"開いてはならない: {file!r}")
        return real_open(file, *args, **kwargs)

    def guarded_path_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if forbidden(self):
            raise AssertionError(f"開いてはならない: {self}")
        return real_path_open(self, *args, **kwargs)

    def guarded_scandir(path: Any = ".") -> Any:
        if forbidden(path):
            raise AssertionError(f"一覧を取ってはならない: {path}")
        return real_scandir(path)

    def guarded_listdir(path: Any = ".") -> Any:
        if forbidden(path):
            raise AssertionError(f"一覧を取ってはならない: {path}")
        return real_listdir(path)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(io, "open", guarded_open)
    monkeypatch.setattr(Path, "open", guarded_path_open)
    monkeypatch.setattr(os, "scandir", guarded_scandir)
    monkeypatch.setattr(os, "listdir", guarded_listdir)
    with pytest.raises(AssertionError, match="開いてはならない"):
        chart.read_text(encoding="utf-8")  # 守りが効いていること
    run_viewer(tmp_path)
    monkeypatch.undo()
    run, _ = page_versions(tmp_path, "synthetic_cross")
    assert "charts" not in run and "hasCharts" not in run


# --- 実験設定の `search_plan` の取りうる形（本物の書き手で書いた記録票） ---------------------
#
# 研究の画面は記録票の `resolved_files` の実験設定の本文（設定ファイルをそのまま写したもの）を読む。
# `search_plan` は、探索の実験では対応表（カードからは生成のツールが書く）、単一実行の実験では文字列
# `NONE`、書式 v1 の実験設定では項目が無い（`app.config.experiment_v2`）。手で書いた対応表だけの
# テストでは、文字列の形で画面全体が落ちるのを見逃した。

REPO_ROOT = Path(__file__).resolve().parents[2]


def write_real_manifest(
    root: Path, name: str, version: int, experiment: str, strategy: str
) -> None:
    """本物の記録票の書き手（`experiment_manifest_payload`）で版のフォルダに記録票を書く。"""
    files = (
        ResolvedFile.of("experiment", experiment),
        ResolvedFile.of("strategy", strategy),
        *(
            ResolvedFile.of(role, "schema_version: 1\n")
            for role in ("research_policy", "calendar", "timeframes", "symbol:USDJPY")
        ),
    )
    manifest = replace(
        make_manifest(resolved_files=files), experiment_name=name, experiment_version=version
    )
    directory = root / "runs" / "experiments" / name / f"v{version}"
    directory.mkdir(parents=True)
    payload = json.dumps(experiment_manifest_payload(manifest))
    (directory / "experiment_manifest.json").write_text(payload, encoding="utf-8")


def strategy_texts(root: Path, name: str) -> list[str]:
    """版ごとの「戦略」の欄。画面のツールを通して（落ちないこと）から、同じ関数で作る（動作確認の
    実験は画面に出ないため。D43 §4.4）。"""
    run_viewer_at(root)
    (exp,) = (e for e in rv.collect(root, root / "empty_repo") if e.name == name)
    return [
        rv.strategy_html(view, previous=exp.versions[index - 1] if index else None)
        for index, view in enumerate(exp.versions)
    ]


def listed(root: Path, name: str) -> bool:
    """一覧の索引と戦略のページに出たか（照合表 R8）。"""
    index = page_text(root)
    page = root / "runs" / "viewer" / "strategies" / f"{name}.html"
    assert (f'"id":"{name}"' in index) is page.is_file()
    return page.is_file()


def run_viewer_at(root: Path) -> None:
    repo = root / "empty_repo"  # 事前登録の版を混ぜない
    repo.mkdir(exist_ok=True)
    assert rv.main(["--runs-root", str(root), "--repo-root", str(repo)]) == 0


def test_a_single_run_experiment_with_search_plan_none_does_not_break_the_page(
    tmp_path: Path,
) -> None:
    """単一実行の実験（`search_plan: "NONE"`）の版 2 で画面全体が落ちた不具合の再現と直し。"""
    experiment = (REPO_ROOT / "configs/experiments/strategy_a_t01_v2.yaml").read_text("utf-8")
    assert 'search_plan: "NONE"' in experiment  # 本物の実験設定の形
    strategy = (REPO_ROOT / "configs/strategies/strategy_a_v1.yaml").read_text("utf-8")
    for version in (1, 2):
        write_real_manifest(tmp_path, "strategy_a_t01", version, experiment, strategy)
    first, second = strategy_texts(tmp_path, "strategy_a_t01")
    assert "探索の軸はない。" in first
    assert "<h3>版 1 からの変更</h3>" in second
    assert "<p class='muted'>版 2: 探索しない（単一実行）</p>" in second
    assert not listed(tmp_path, "strategy_a_t01")  # 動作確認の実験は出さない（D43 §4.4）


def test_a_schema_v1_experiment_without_search_plan_shows_no_grid_line(tmp_path: Path) -> None:
    experiment = (REPO_ROOT / "configs/experiments/strategy_a_t01.yaml").read_text("utf-8")
    assert "search_plan" not in experiment and "schema_version: 1" in experiment
    strategy = (REPO_ROOT / "configs/strategies/strategy_a_v1.yaml").read_text("utf-8")
    for version in (1, 2):
        write_real_manifest(tmp_path, "strategy_a_t01", version, experiment, strategy)
    first, second = strategy_texts(tmp_path, "strategy_a_t01")
    assert "探索の軸はない。" in first
    assert "<h3>版 1 からの変更</h3>" in second and "版 2: " not in second
    assert not listed(tmp_path, "strategy_a_t01")  # 書式 v1 で項目の無い実験も出さない


def test_a_card_experiment_written_by_the_generator_shows_the_grid_line(tmp_path: Path) -> None:
    root = workspace(tmp_path / "repo")
    prereg = generate(DirView(root), card=card_bytes(card_data()), version=1)
    experiment = prereg.files[prereg.experiment_path].decode("utf-8")
    strategy = prereg.files[prereg.strategy_path].decode("utf-8")
    name = str(yaml.safe_load(experiment)["id"])
    runs = tmp_path / "runs_root"
    for version in (1, 2):
        write_real_manifest(runs, name, version, experiment, strategy)
    first, second = strategy_texts(runs, name)
    assert listed(runs, name)  # 格子の探索の実験は出す
    assert re.search(r"<p>格子（GRID）・試行数の上限 \d+</p>", first)
    assert re.search(r"<p class='muted'>版 2: 格子（GRID）・試行数の上限 \d+</p>", second)


@pytest.mark.parametrize(
    ("plan", "expected"),
    [
        ({"kind": "GRID", "max_trials": 4, "axes": []}, "格子（GRID）・試行数の上限 4"),
        ("NONE", "探索しない（単一実行）"),
        (None, None),
        ("GRID", None),
        ({"kind": "GRID"}, None),
        ({"kind": "GRID", "max_trials": "4"}, None),
        ({"kind": "GRID", "max_trials": True}, None),
        (["GRID"], None),
    ],
)
def test_the_grid_line_is_omitted_for_unknown_shapes(plan: object, expected: str | None) -> None:
    experiment = {} if plan is None else {"search_plan": plan}
    assert rv._grid_text(experiment) == expected


@pytest.mark.parametrize(
    "plan",
    [
        "NONE",
        {"kind": "GRID", "axes": "x"},
        {"kind": "GRID", "axes": ["x", {"instance": "a", "parameter": "p", "values": 3}]},
    ],
)
def test_odd_axes_are_skipped_without_breaking_the_tables(plan: object) -> None:
    experiment = {"search_plan": plan}
    assert rv._axis_values(experiment) == {}
    assert rv._axes_table(experiment) == "<p class='muted'>探索の軸はない。</p>"


# --- 判定の節で出さない注記（D30-15、D30 §13.3。2026-12-02 夜の人間の指示）-----------------

#: レポートの書き手（`search_report.py`）が判定の節に書く、画面に出さない注記 5 つの全文。書き手の
#: 定数から取るので、書き手の字句が変わると下のテストが落ちる（画面の書き出しを直す合図）。
_WRITER_HIDDEN = (
    f"{writer._FIXED_NOTES[StandardPurpose.STANDARD]}。",
    f"{writer._NOT_INDEPENDENT_NOTE}。",
    f"{writer._PROCEDURE_NOTE}。",
    f"{writer._MINIMUM_NOTE}。",
    writer._final_validation_line(cast(Any, SimpleNamespace(outcome=None))),
)
#: 人間が挙げていないので出し続ける判定の節の文（D30 の仮置き 45）。
_WRITER_KEPT = (
    f"{writer._FIXED_NOTES[StandardPurpose.MECHANISM_CHECK]}。",
    f"{writer._LINEAGE_UNKNOWN_NOTE}。",
)

_NOTES_REPORT = """# 実験レポート: synthetic_cross 版 2

## 1. 判定

用途: 共通基準の判定

- 組の判定: 共通基準を満たさない
- 研究ポリシー: `research_policy` 版 6（現行）
- {fixed}
- {lineage}
- {procedure}
- {minimum}
- {final}
  続きの行
  - 入れ子の箇条
- {kept}

### 標準の組（standard）

- 判定: 共通基準を満たさない

## 2. 判定の理由

- {procedure}
"""


def _notes_report() -> str:
    fixed, lineage, procedure, minimum, final = _WRITER_HIDDEN
    return _NOTES_REPORT.format(
        fixed=fixed,
        lineage=lineage,
        procedure=procedure,
        minimum=minimum,
        final=final,
        kept=_WRITER_KEPT[1],
    )


def test_d30_15_the_hidden_prefixes_match_the_report_writer() -> None:
    """書き出しは書き手の今の文の先頭と同じで、出し続ける文には当たらない。"""
    for prefix, text in zip(rv.HIDDEN_VERDICT_NOTES, _WRITER_HIDDEN, strict=True):
        assert text.startswith(prefix), (prefix, text)
    for text in _WRITER_KEPT:
        assert not text.startswith(rv.HIDDEN_VERDICT_NOTES), text


def test_d30_15_the_final_validation_line_is_hidden_in_every_form() -> None:
    """最終検証に進める条件の行は、満たす・満たさない・理由に関わらず出さない（数に頼らない）。"""
    label = _WRITER_HIDDEN[4].split(":")[0]
    tails = (": 満たす（…）", ": 満たさない（判定が BELOW_STANDARD）（…）", ": 満たさない（x）")
    for tail in tails:
        report = f"## 1. 判定\n\n- 組の判定: 証拠不足\n- {label}{tail}\n"
        html_text = rv._report(report).sections[0].html
        assert "最終検証" not in html_text
        assert "組の判定: 証拠不足" in html_text


def test_d30_15_the_verdict_section_hides_the_five_notes_and_keeps_the_rest() -> None:
    document = rv._report(_notes_report())
    first = document.sections[0].html
    for text in _WRITER_HIDDEN:
        assert text.rstrip("。")[:20] not in first, text
    assert "続きの行" not in first and "入れ子の箇条" not in first
    for kept in (
        "組の判定: 共通基準を満たさない",
        "研究ポリシー:",
        "用途: 共通基準の判定",
        "判定: 共通基準を満たさない",
        writer._LINEAGE_UNKNOWN_NOTE[:20],
    ):
        assert kept in first, kept
    # 2 節目からは変えない（同じ字句でも判定の節の外なら出す）。
    assert writer._PROCEDURE_NOTE[:20] in document.sections[1].html


@pytest.mark.parametrize(
    "report",
    [
        "",
        "前置きだけ",
        "## 1. 判定\n\n- 最終検証に進める条件（x）: 満たす\n",
        "## 1. 判定\n\n- 最終検証に進める条件（x）: 満たす\n## 2. 理由\n\n本文\n",
        "- 最終検証に進める条件（節の前）\n",
    ],
)
def test_d30_15_odd_shapes_do_not_break_the_page(report: str) -> None:
    """箇条が 0 個になる節・節の無い報告・節の前の箇条でも落ちない（節の前は変えない）。"""
    document = rv._report(report)
    if document.sections:
        assert "最終検証" not in document.sections[0].html
    assert ("最終検証" in document.preamble) is report.startswith("- ")


def test_screens_row_links_only_to_pages_that_exist(tmp_path: Path) -> None:
    """上の帯（D43 §3）。ほかのページはあるかどうかだけを見る。カードの一覧のタブは無い。"""
    page = list_page([], tmp_path)
    assert "<span class='tab off'>進行状況（まだ無い）</span>" in page
    assert "<span class='tab' aria-current='page'>戦略と結果</span>" in page
    assert "<span class='right' title='作成 2026-12-13 10:25'>作成 10:25</span>" in page
    assert "カードの一覧" not in page and "研究の画面" not in page
    (tmp_path / "progress.html").write_text("x", encoding="utf-8")
    page = list_page([], tmp_path)
    assert "<a class='tab' href='progress.html'>進行状況</a>" in page
    # 上の帯は本体の外、`<body>` の直下・最上部（D43 の仮置き 9）。
    body = page.split("<body>", 1)[1].lstrip()
    assert body.startswith("<nav class='topbar'")
    assert body.index("</nav>") < body.index('<div class="wrap">')


def list_page(strategies: list[rv.Strategy], out_dir: Path) -> str:
    now = datetime(2026, 12, 13, 1, 25, tzinfo=UTC)
    return rv.render_list_page(strategies, "2026-12-13 10:25", out_dir, now=now)


# --- 写しの画面と `--readback-root`（D41 §6、仮置き 16。実装 PR 5） ------------------------------
#
# すべて人工のデータ（tmp_path の中の偽の作業用の写し・人工のカード）。本物の写しと `runs/` は
# 開かない（D41 §8）。


def _hrefs(html_text: str) -> dict[str, str]:
    """`<a href='…'>名前</a>` の名前 → 行き先（上の帯と「戦略」のリンク行）。"""
    found: dict[str, str] = {}
    for href, label in re.findall(r"<a [^>]*href='([^']+)'[^>]*>([^<]+)</a>", html_text):
        found.setdefault(label, href)
    return found


def _bar(html_text: str) -> str:
    return html_text.split("class='topbar'", 1)[1].split("</nav>", 1)[0]


def _store_world(tmp_path: Path) -> tuple[Path, Path, Path]:
    """主の worktree（カード 1 枚・手元の画面・進行状況の画面）と、偽の作業用の写し（カードから
    作った名前の実験の版 2 つと取ってきた時刻の記録）。
    写しの画面の保存先のルートディレクトリを返す。"""
    repo, store = tmp_path / "repo", tmp_path / "store"
    places = repo / "research" / "hypotheses" / "queue"
    places.mkdir(parents=True)
    (places / f"{CARD_ID}.yaml").write_bytes(card_bytes(card_data()))
    viewer = repo / "runs" / "viewer"
    viewer.mkdir(parents=True)
    (viewer / "progress.html").write_text("progress", encoding="utf-8")
    (viewer / "index.html").write_text("local screen", encoding="utf-8")
    write_card_run(store, 1)
    write_card_run(store, 2)
    (store / ".workcopy.json").write_text(
        json.dumps({"fetched_at": "2026-12-14T01:02:03Z", "objects": {}}), encoding="utf-8"
    )
    return repo, store, repo / "runs" / "viewer_store"


def _build_store_screen(repo: Path, store: Path, out_root: Path) -> Path:
    """5 分ごとの処理と同じ引数で、読み戻し → 写しの画面を作る（D41 §3.4）。"""
    code = readback.main(["--all", "--runs-root", str(out_root), "--repo-root", str(repo)])
    assert code == 0
    out = out_root / "runs" / "viewer" / "index.html"
    args = ["--runs-root", str(store), "--readback-root", str(out_root)]
    assert rv.main([*args, "--repo-root", str(repo), "--out", str(out)]) == 0
    return out


def test_d41_store_screen_links_reach_its_readback_and_versions(tmp_path: Path) -> None:
    """写しの画面の戦略のページから詳しい説明へのリンクが張れ、版は写しから読む。上の帯は進行
    状況の画面へ届き、手元の画面を出さない（1 つの研究の画面。D41 §6、D43 §3.1）。戦略のページの
    「戦略と結果」は一覧へのリンクに今いる印を付ける（見本どおり）。"""
    repo, store, out_root = _store_world(tmp_path)
    out = _build_store_screen(repo, store, out_root)
    cards = out_root / "runs" / "viewer" / "cards"
    page = out.read_text(encoding="utf-8")
    strategies = out.parent / "strategies"

    # 版のディレクトリは写しから読む（主の worktree には `runs/experiments/` が無い）。
    versions = page_versions(out_root)
    assert [v["version"] for v in versions] == [1, 2]
    assert "data-fetched='2026-12-14T01:02:03Z'" in page
    # 「詳しい説明 ↗」は写しの画面の分（runs/viewer_store）。
    links = _hrefs(str(versions[0]["strategy"]))
    card_page = (cards / f"{CARD_ID}.html").resolve()
    assert (strategies / links["詳しい説明 ↗"]).resolve() == card_page
    assert sorted(links) == ["詳しい説明 ↗"]
    # 上の帯: 進行状況の画面は主の worktree の runs/viewer/、戦略と結果は今の画面（写しの画面）。
    row = _bar(page)
    nav = _hrefs(row)
    viewer = repo / "runs" / "viewer"
    assert (out.parent / nav["進行状況"]).resolve() == (viewer / "progress.html").resolve()
    assert "<span class='tab' aria-current='page'>戦略と結果</span>" in row
    assert sorted(nav) == ["進行状況"]
    assert "手元" not in row
    strategy_row = _bar(strategy_page_text(out_root))
    nav = _hrefs(strategy_row)
    assert (strategies / nav["進行状況"]).resolve() == (viewer / "progress.html").resolve()
    assert (strategies / nav["戦略と結果"]).resolve() == out.resolve()
    assert "aria-current='page'>戦略と結果</a>" in strategy_row
    # 写しの中には何も書かない。
    assert sorted(p.name for p in store.iterdir()) == [".workcopy.json", "runs"]
    assert not (store / "runs" / "viewer").exists()


def test_d41_store_readback_points_its_top_bar_at_the_store_screen(tmp_path: Path) -> None:
    """写しの画面の分の詳しい説明のページの上の帯は、進行状況の画面と写しの画面に届く（手元の画面は
    出さない。D41 §6、D43 §3.1・§6.1）。戻る用のリンクとカードの一覧のページは無い。"""
    repo, store, out_root = _store_world(tmp_path)
    out = _build_store_screen(repo, store, out_root)
    cards = out_root / "runs" / "viewer" / "cards"
    card_page = (cards / f"{CARD_ID}.html").read_text(encoding="utf-8")
    assert "data-back" not in card_page and not (cards / "index.html").exists()
    row = _bar(card_page)
    nav = _hrefs(row)
    viewer = repo / "runs" / "viewer"
    assert (cards / nav["進行状況"]).resolve() == (viewer / "progress.html").resolve()
    assert (cards / nav["戦略と結果"]).resolve() == out.resolve()
    assert sorted(nav) == ["戦略と結果", "進行状況"]
    assert "aria-current='page'>戦略と結果</a>" in row


def test_d41_the_local_screen_points_its_bar_at_the_store_screen_once_it_exists(
    tmp_path: Path,
) -> None:
    """手元の画面の上の帯は、写しの画面が無ければ今と同じ（手元の画面が今の画面）。写しの画面が
    できたら、「戦略と結果」は写しの画面を指し、手元の画面は今の画面の印を持たない（D41 §6、
    D43 §3.1）。"""
    write_card_run(tmp_path, 1)
    run_viewer(tmp_path)
    before = _bar(page_text(tmp_path))
    assert "<span class='tab' aria-current='page'>戦略と結果</span>" in before
    store_dir = tmp_path / "runs" / "viewer_store" / "runs" / "viewer"
    store_page = store_dir / "index.html"
    store_page.parent.mkdir(parents=True)
    store_page.write_text("store screen", encoding="utf-8")
    run_viewer(tmp_path)
    after = _bar(page_text(tmp_path))
    nav = _hrefs(after)
    out_dir = tmp_path / "runs" / "viewer"
    assert "aria-current" not in after and "手元" not in after
    assert (out_dir / nav["戦略と結果"]).resolve() == store_page.resolve()


def test_d41_the_local_card_page_points_its_bar_at_the_store_screen(tmp_path: Path) -> None:
    """手元の分の詳しい説明のページの上の帯も、写しの画面があれば写しの画面を指す。写しの画面が
    無ければ手元の画面（まだファイルが無くても張る。研究の画面はこのページの後に作るため）。"""
    repo, store, out_root = _store_world(tmp_path)
    local_cards = repo / "runs" / "viewer" / "cards"

    def local_bar() -> str:
        assert readback.main(["--all", "--runs-root", str(repo), "--repo-root", str(repo)]) == 0
        return _bar((local_cards / f"{CARD_ID}.html").read_text(encoding="utf-8"))

    before = local_bar()
    assert _hrefs(before)["戦略と結果"] == "../index.html"
    out = _build_store_screen(repo, store, out_root)
    after = local_bar()
    nav = _hrefs(after)
    assert (local_cards / nav["戦略と結果"]).resolve() == out.resolve()


def test_d41_without_readback_root_the_screen_is_unchanged(tmp_path: Path) -> None:
    """`--readback-root` を渡さないときは、今と同じく `--runs-root` の下で読み戻しを探す。渡した
    ルートディレクトリが `--runs-root` と同じなら同じ画面になる。"""
    write_card_run(tmp_path, 1)
    write_readback(tmp_path)
    write_card_index(tmp_path)
    default = rv.collect_screen(tmp_path, tmp_path)
    same = rv.collect_screen(tmp_path, tmp_path, tmp_path)
    assert default == same
    (item,) = default.strategies
    assert item.readback_file == tmp_path / "runs" / "viewer" / "cards" / f"{CARD_ID}.html"
    # 別のルートディレクトリを渡したときだけ、そちらで探す（手元の読み戻しは見ない）。
    other = rv.collect(tmp_path, tmp_path, tmp_path / "elsewhere")
    assert other[0].versions[0].readback_file is None
    (elsewhere,) = rv.collect_screen(tmp_path, tmp_path, tmp_path / "elsewhere").strategies
    assert elsewhere.readback_file is None
    run_viewer(tmp_path)
    assert f"href='../cards/{CARD_ID}.html'" in strategy_page_text(tmp_path)
