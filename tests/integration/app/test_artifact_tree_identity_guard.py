"""部品 16 の戦略の実験と、準備のやり直しの表に行が出る実験の、保存物の全ファイルを固定値と比べる
（D65 第5.5節の表の 1・2 行目。高速化の守り）。

`test_artifact_tree_identity.py` の 3 場面と同じ比べ方で、`experiment run` を 1 回通し、`--out` の
下に書かれた**全ファイル**の内容のダイジェストを、リポジトリに書いた期待値と比べる。今ある 3 場面は
部品の少ない戦略だけで、表22（`HISTORY_RESETS`）はどれも 0 行なので、次の 2 場面を足した（作り方は
`tests/fixtures/mt5/guard_scenes.py`）。

1. `pullback`: 部品 16 の押し目買いの戦略。4 時間足・1 時間足・15 分足の窓を読み、入りと手仕舞いが
   1 回ずつある。守る物は D65 第3.1節の 1〜5。
2. `history_resets`: 1 時間足が 1 本まるごと無記録の足と、遅れて届く足がある検証戦略 A。表22 に
   行が出る。守る物は D65 第3.1節の 5（と、窓に無記録の足があるときの 1）。

2 には、バックテストの始まりより前に終わり、遅れて中で公開される足がある形も 1 つ足した。これは
固定値を持たず、公開した足の表（表20 `PUBLICATIONS`）の行を、手で数えた足と比べる（D65 第3.2節の
10 の切り出しの守り）。

**比べないファイル**: バックテストごとの記録票 `runs/<run_id>/manifest.json` と結果
`runs/<run_id>/result.json` は、中身を比べず、あることだけを確かめる。この 2 つには階層の検査の
合格の記録が入っていて、D65 の実装 PR 3 が書式を変えた。そのとき固定値を取り直すファイルを、
今ある 3 場面の 6 つだけに保つために外した（D65 第5.5節）。この 2 つの中身は、今ある 3 場面の
固定値が見張る。

期待値の取り直し: 固定値が変わったら保存物が変わっている。D65 の実装 PR 1・2 では 1 バイトも
変えない決まりなので、取り直さずに直し方を疑う。保存物が変わることを設計で決めた変更のときだけ、
失敗の文に出る観測値の JSON を写し、差分の種類を `tests/golden/README.md` に書く。

人工データだけを使う（実価格・成績は読まない。値の中身は比べず、ダイジェストと行数だけを見る）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Final

import polars as pl
import pytest

from tests.fixtures.mt5 import guard_scenes as scenes
from tests.fixtures.mt5.workspace import Mt5Workspace
from tests.fixtures.strategy import pullback_path as pp
from tests.fixtures.synthetic import market
from tests.integration.app.test_artifact_tree_identity import GOLDEN, artifact_tree


@dataclass(frozen=True)
class _Ran:
    artifacts: Path

    def table(self, name: str) -> pl.DataFrame:
        """ただ 1 本のバックテストの、判断履歴の表。"""
        (path,) = self.artifacts.glob(f"runs/*/{name}.parquet")
        return pl.read_parquet(path)


def _run(build: Callable[[Path], Mt5Workspace], root: Path) -> _Ran:
    workspace = build(root / "workspace")
    artifacts = root / "artifacts"
    with scenes.fixed_fingerprints():
        scenes.run_command(workspace.run_argv(artifacts))
    return _Ran(artifacts=artifacts)


@pytest.fixture(scope="module")
def pullback(tmp_path_factory: pytest.TempPathFactory) -> _Ran:
    return _run(scenes.build_pullback, tmp_path_factory.mktemp("guard-pullback"))


@pytest.fixture(scope="module")
def history_resets(tmp_path_factory: pytest.TempPathFactory) -> _Ran:
    return _run(scenes.build_history_resets, tmp_path_factory.mktemp("guard-history-resets"))


def _assert_tree(ran: _Ran, name: str) -> None:
    observed = scenes.without_run_records(artifact_tree(ran.artifacts))
    # 外したのは、ただ 1 本のバックテストの 2 ファイルだけ。
    assert list(observed.values()).count(scenes.NOT_COMPARED) == 2
    difference = scenes.tree_difference(observed, GOLDEN / f"artifact_tree_{name}.json")
    if difference is not None:
        pytest.fail(difference)


# --- 場面 1: 部品 16 の戦略 --------------------------------------------------------------------


def test_the_sixteen_component_run_writes_the_same_files_as_the_golden(pullback: _Ran) -> None:
    _assert_tree(pullback, "pullback")


def test_every_component_of_the_strategy_is_evaluated_and_trades(pullback: _Ran) -> None:
    """確認の対象が空でないこと: 16 の部品がどれも出力を残し、入りと手仕舞いが約定している。"""
    components = {item["instance_id"] for item in pp.card_data()["strategy"]["components"]}
    assert len(components) == 16
    assert set(pullback.table("OUTPUTS")["producer_instance_id"]) == components
    requests = pullback.table("ORDER_REQUESTS")["payload_kind"].to_list()
    assert requests == ["ENTRY_REQUEST", "CLOSE_REQUEST"]
    assert pullback.table("FILLS").height == 2
    assert pullback.table("RESUMPTIONS").height > 0


def test_the_sixteen_component_run_reads_windows_with_and_without_a_missing_bar(
    pullback: _Ran,
) -> None:
    """15 分足・1 時間足のどちらにも、無記録の足が入る窓と入らない窓がある。

    窓の読み取りは、無記録の足があるかで道が分かれる（D65 第3.1節の 1）。無記録の足のせいで
    見送った評価と、出力のある評価の両方が、同じ部品にあることを見る。
    """
    evaluations = pullback.table("EVALUATIONS")
    for instance in ("m15_swing", "h1_wave", "h1_atr", "h1_swing"):
        kinds = set(evaluations.filter(pl.col("instance_id") == instance)["outcome_kind"])
        assert kinds == {"EVALUATED", "SKIPPED"}, instance


# --- 場面 2: 準備のやり直しの表に行が出る実験 --------------------------------------------------


def test_the_run_with_history_resets_writes_the_same_files_as_the_golden(
    history_resets: _Ran,
) -> None:
    _assert_tree(history_resets, "history_resets")


#: 場面 2 の表22 の行のうち、始まりより前から効く行・遅れて届く足で時刻が動いた行の
#: （無記録の足、準備不足になる時刻、戻る時刻）。公開は通常は足の終わりちょうどで、2025-12-10 の
#: 11 時の足と 12 時の足だけが 150 分遅れる（`guard_scenes.py` の `_RESETS_DELAYS`）。手で数えた値。
RESET_ROWS: Final = {
    # run の始まり（2025-12-09T14:00Z）より前の足。除く 1 本＋窓 20 本を出た時に戻る。
    ("BARS", "2025-12-09T04:00:00Z", "2025-12-09T05:00:00Z", "2025-12-10T02:00:00Z"),
    # 11 時の足は 14:30 に無記録と分かる。
    ("BARS", "2025-12-10T11:00:00Z", "2025-12-10T14:30:00Z", "2025-12-11T09:00:00Z"),
    # 最新足だけの読み取りは、12 時の足が遅れるので、13 時の足が終わる 14:00 に戻る。
    ("LATEST", "2025-12-10T10:00:00Z", "2025-12-10T11:00:00Z", "2025-12-10T14:00:00Z"),
    # 週末の直前の足。最新足だけの読み取りは、週明けの最初の足が終わる時に戻る。
    ("LATEST", "2025-12-12T21:00:00Z", "2025-12-12T22:00:00Z", "2025-12-14T23:00:00Z"),
}


def test_the_history_reset_table_has_rows(history_resets: _Ran) -> None:
    """確認の対象が空でないこと: 表22 に行があり、2 種類の窓と、時刻が動く行を含む。約定もある。"""
    table = history_resets.table("HISTORY_RESETS")
    assert table.height > 0
    assert set(table.select("window_kind", "window_bars", "exclude_latest_bars").rows()) == {
        ("BARS", 20, 1),
        ("LATEST", None, 0),
    }
    rows = table.select(
        "window_kind", "no_record_bar_key_bar_start", "insufficient_from", "ready_at"
    )
    assert set(rows.rows()) >= RESET_ROWS
    assert history_resets.table("FILLS").height > 0
    assert history_resets.table("INTRABAR_RESOLUTIONS").height > 0
    assert history_resets.table("RESUMPTIONS").height > 0


def test_bars_that_end_before_the_run_and_publish_inside_it_are_in_the_table(
    tmp_path: Path,
) -> None:
    """公開した足の表は、始まりより前に終わって遅れて届く足も 1 本ずつ持つ。

    バックテストの区間は 1 時間足の 40 番（2025-12-09T14:00Z）の始まりから 149 番の終わりまで。
    36 番（10 時の足）を 26 時間、38 番（12 時の足）を 4 時間遅らせる。
    """
    build = partial(scenes.build_history_resets, delays=((36, "1560m"), (38, "240m")))
    table = _run(build, tmp_path).table("PUBLICATIONS")
    hourly = table.filter(pl.col("bar_key_series") == "USDJPY/1h/bid")
    late = hourly.filter(pl.col("available_at") > pl.col("scheduled_at"))
    assert set(late.select("bar_key_bar_start", "available_at").rows()) == {
        ("2025-12-09T10:00:00Z", "2025-12-10T13:00:00Z"),
        ("2025-12-09T12:00:00Z", "2025-12-09T17:00:00Z"),
    }
    # 39 番は、始まりちょうどに公開される。無記録の 60・61・119・148 番は公開されない。
    published = {36, 38, *range(39, 150)} - {60, 61, 119, 148}
    starts = pp.hour_starts(market.calendar())
    assert sorted(hourly["bar_key_bar_start"]) == sorted(str(starts[hour]) for hour in published)
