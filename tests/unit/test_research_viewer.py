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
from pathlib import Path
from typing import Any

import pytest

from tools.viewer import research_viewer as rv
from tools.viewer.markdown_html import convert, inline, split_cells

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


def test_main_writes_page_without_printing_numbers(tmp_path: Path, capsys: object) -> None:
    make_fixture(tmp_path)
    assert rv.main(["--runs-root", str(tmp_path), "--repo-root", str(tmp_path)]) == 0
    out = tmp_path / "runs" / "viewer" / "index.html"
    page = out.read_text(encoding="utf-8")
    payload = page.split('<script id="data" type="application/json">', 1)[1].split("</script>")[0]
    assert "</" not in payload.replace("<\\/", "")
    data = json.loads(payload)
    versions = data["experiments"][0]["versions"]
    assert [v["version"] for v in versions] == [1, 2]
    assert [s["title"] for s in versions[0]["sections"]] == ["1. 判定", "3. fold ごとの成績"]
    printed = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "実験 1 件・版 2 件" in printed
    assert "0.012345" not in printed


# --- カードの読み戻しの章（D30 §5.6、実装 PR 5） ------------------------------------------------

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


def test_card_ids_are_found_from_experiment_names_only_when_they_round_trip() -> None:
    assert rv.card_id_of_experiment(CARD_EXPERIMENT) == CARD_ID
    assert rv.card_id_of_experiment("c_a20261125_channel_trail_long_gbpjpy") == (
        "a-20261125-channel-trail-long"
    )
    assert rv.card_id_of_experiment("synthetic_cross") is None
    assert rv.card_id_of_experiment("c_h20261120_dual_ema_eurgbp") is None  # 研究の通貨でない
    assert rv.card_id_of_experiment("c_h20261120_x_gbpusd") is None  # 題が短すぎる


def test_the_readback_chapter_embeds_the_file_without_reading_it(tmp_path: Path) -> None:
    write_card_run(tmp_path, 1)
    write_card_run(tmp_path, 2)
    write_readback(tmp_path, "中身の印 MARKER-NOT-READ")
    assert rv.main(["--runs-root", str(tmp_path), "--repo-root", str(tmp_path)]) == 0
    page = (tmp_path / "runs" / "viewer" / "index.html").read_text(encoding="utf-8")
    assert "MARKER-NOT-READ" not in page
    payload = page.split('<script id="data" type="application/json">', 1)[1].split("</script>")[0]
    first, second = json.loads(payload)["experiments"][0]["versions"]
    assert f"<iframe class='readback-frame' src='cards/{CARD_ID}.html'" in first["strategy"]
    assert f"<a href='cards/{CARD_ID}.html' target='_blank'" in first["strategy"]
    assert "その後の変更を反映していない" not in first["strategy"]
    assert "カードの読み戻しの一覧" not in first["strategy"]  # 一覧のページが無いときは出さない
    assert "この版 2 は改善の変更を経た版" in second["strategy"]


def test_the_readback_chapter_says_missing_or_not_a_card(tmp_path: Path) -> None:
    write_card_run(tmp_path, 1)
    make_fixture(tmp_path)
    by_name = {exp.name: exp for exp in rv.collect(tmp_path, tmp_path)}
    card_view = by_name[CARD_EXPERIMENT].versions[0]
    assert (card_view.card_id, card_view.readback_file) == (CARD_ID, None)
    missing = rv.strategy_html(card_view)
    assert f"カード <code>{CARD_ID}</code> の読み戻しはまだ無い" in missing
    assert "python -m tools.cards.readback --all" in missing
    assert "<iframe" not in missing
    other = rv.strategy_html(by_name["synthetic_cross"].versions[0])
    assert "カードから作った形ではないので、読み戻しは無い" in other


def test_the_embedded_path_follows_the_output_folder(tmp_path: Path) -> None:
    write_card_run(tmp_path, 1)
    write_readback(tmp_path)
    out = tmp_path / "elsewhere" / "page.html"
    args = ["--runs-root", str(tmp_path), "--repo-root", str(tmp_path), "--out", str(out)]
    assert rv.main(args) == 0
    assert f"src='../runs/viewer/cards/{CARD_ID}.html'" in out.read_text(encoding="utf-8")


def test_the_readback_chapter_links_to_the_card_index_when_it_exists(tmp_path: Path) -> None:
    """版の章から読み戻しの一覧へ行ける（人間の画面の感想 2026-12-01）。中身は読まない。"""
    write_card_run(tmp_path, 1)
    write_readback(tmp_path)
    index = tmp_path / "runs" / "viewer" / "cards" / "index.html"
    index.write_text("一覧の中身の印 INDEX-NOT-READ", encoding="utf-8")
    assert rv.main(["--runs-root", str(tmp_path), "--repo-root", str(tmp_path)]) == 0
    page = (tmp_path / "runs" / "viewer" / "index.html").read_text(encoding="utf-8")
    assert "INDEX-NOT-READ" not in page
    payload = page.split('<script id="data" type="application/json">', 1)[1].split("</script>")[0]
    strategy = json.loads(payload)["experiments"][0]["versions"][0]["strategy"]
    link = "<a href='cards/index.html' target='_blank' rel='noopener'>カードの読み戻しの一覧</a>"
    assert link in strategy
    # 研究の画面の置き場（runs/viewer/）から見た相対パスが一覧のページを指す。
    assert (tmp_path / "runs" / "viewer" / "cards" / "index.html").is_file()
    view = rv.collect(tmp_path, tmp_path)[0].versions[0]
    elsewhere = rv.readback_html(view, tmp_path / "elsewhere")
    assert "<a href='../runs/viewer/cards/index.html'" in elsewhere


# --- トレードの図の章（D30 §5.6、実装 PR 2。受入テスト V1） ------------------------------------

#: 研究の画面の既定の置き場（runs/viewer/）から見た、版 1 の図のページ。
CHARTS_HREF = "../experiments/synthetic_cross/v1/charts/index.html"


def write_charts(root: Path, version: int = 1, text: str = "x") -> Path:
    path = root / "runs" / "experiments" / "synthetic_cross" / f"v{version}" / "charts"
    path.mkdir(parents=True)
    (path / "index.html").write_text(text, encoding="utf-8")
    return path / "index.html"


def page_versions(root: Path) -> list[dict[str, object]]:
    page = (root / "runs" / "viewer" / "index.html").read_text(encoding="utf-8")
    payload = page.split('<script id="data" type="application/json">', 1)[1].split("</script>")[0]
    versions: list[dict[str, object]] = json.loads(payload)["experiments"][0]["versions"]
    return versions


def test_v1_the_charts_chapter_embeds_and_links_the_page_without_reading_it(
    tmp_path: Path,
) -> None:
    make_fixture(tmp_path)
    chart = write_charts(tmp_path, text="図の中身の印 CHARTS-NOT-READ")
    assert rv.main(["--runs-root", str(tmp_path), "--repo-root", str(tmp_path)]) == 0
    page = (tmp_path / "runs" / "viewer" / "index.html").read_text(encoding="utf-8")
    assert "CHARTS-NOT-READ" not in page
    run, registered = page_versions(tmp_path)
    charts = str(run["charts"])
    assert run["hasCharts"] is True
    assert "<h3>トレードの図</h3>" in charts
    assert f"<iframe class='chart-frame' src='{CHARTS_HREF}' title='トレードの図'" in charts
    assert f"<a href='{CHARTS_HREF}' target='_blank' rel='noopener'>別窓で開く</a>" in charts
    assert "図はまだ無い" not in charts
    # 相対パスは、研究の画面の置き場から図のページそのものに当たる。
    assert (tmp_path / "runs" / "viewer" / CHARTS_HREF).resolve() == chart.resolve()
    # 事前登録だけの版には章を出さない。
    assert registered["charts"] == "" and registered["hasCharts"] is False


def test_v1_the_charts_chapter_says_missing_with_the_command(tmp_path: Path) -> None:
    make_fixture(tmp_path)
    view = rv.collect(tmp_path, tmp_path)[0].versions[0]
    assert view.charts_file is None
    missing = rv.charts_html(view)
    assert "図はまだ無い。作り方:" in missing
    assert (
        "uv run python -m tools.viewer.trade_charts --runs-root &lt;置き場&gt;"
        " --experiment synthetic_cross --version 1"
    ) in missing
    assert "<iframe" not in missing and "<a " not in missing


def test_v1_the_charts_path_follows_the_output_folder(tmp_path: Path) -> None:
    make_fixture(tmp_path)
    write_charts(tmp_path)
    out = tmp_path / "elsewhere" / "page.html"
    args = ["--runs-root", str(tmp_path), "--repo-root", str(tmp_path), "--out", str(out)]
    assert rv.main(args) == 0
    href = "../runs/experiments/synthetic_cross/v1/charts/index.html"
    assert f"src='{href}'" in out.read_text(encoding="utf-8")
    view = rv.collect(tmp_path, tmp_path)[0].versions[0]
    assert f"src='{CHARTS_HREF}'" in rv.charts_html(view)  # 既定の置き場（runs/viewer/）から


def test_v1_charts_open_the_results_tab_even_without_a_report(tmp_path: Path) -> None:
    """報告が無い版でも、図があれば「結果」の欄に図の章が出る（画面のスクリプトの条件）。"""
    directory = write_run(tmp_path, 1, [20, 50])
    (directory / "report.md").unlink()
    write_charts(tmp_path)
    assert rv.main(["--runs-root", str(tmp_path), "--repo-root", str(tmp_path)]) == 0
    (version,) = page_versions(tmp_path)
    assert version["sections"] == [] and version["hasCharts"] is True
    page = (tmp_path / "runs" / "viewer" / "index.html").read_text(encoding="utf-8")
    assert "const hasReport = ver.sections.length > 0 || ver.hasCharts;" in page
    assert "if (!ver.sections.length) return ver.charts;" in page


def test_v1_the_viewer_opens_no_parquet_run_folder_or_chart_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Parquet・run のフォルダ・図のページを開こうとすると落ちる形で確かめる（D30 §9 の V1）。"""
    make_fixture(tmp_path)
    chart = write_charts(tmp_path)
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
    assert rv.main(["--runs-root", str(tmp_path), "--repo-root", str(tmp_path)]) == 0
    monkeypatch.undo()
    run, _ = page_versions(tmp_path)
    assert run["hasCharts"] is True
