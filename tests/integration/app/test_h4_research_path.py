"""4 時間足を入力にしたカードを、カード → 事前登録 → `experiment run` → 記録 → ツールまで通す
（D36 §6 の 1・7・8。実装 PR 4 の前半 4a）。

1. **カードの機械の検査**（D36 §6 の 1）: 4 時間足の系列を入力と起動に書いた人工のカード
   （`tests/fixtures/strategy/h4_path.py`）が、本物のリポジトリの設定（現行の研究ポリシー・型板・
   部品のカタログ）に当てた検査を通り、格子の全試行がコンパイルできる。履歴窓は 4 時間足 1 本を
   4 時間で数える（窓 360 本 = 日足 60 本ちょうどは通り、361 本は落ちる）。
2. **事前登録 → run**（D36 §6 の 7）: 検査が作った事前登録の戦略の宣言（生成物のバイト列）を、
   人工の 1 分足から受け入れ・承認した MT5 経路の snapshot（4 時間足は 1 分足から作る）に対して、
   書式 v2 の単一実行の実験設定で `odyssey-fx experiment run` に通す（設定の読込 → コンパイル →
   実行 → 記録）。run の記録の表（ファイル）に 4 時間足の部品の出力が NY の区切りの時刻で残り、
   4 時間足の確定で手仕舞った取引が残る。
3. **読み戻し**（D36 §6 の 8）: カードの読み戻しは「4 時間足」と出す（読み戻しの既存の書き方。
   数字と「時間足」の間に空白を置く）。トレードの図のツールとその検査は消した（D41 §5 の 4、
   D41-5 (a)）。

生成物の探索の実験設定（研究ポリシー第 6 版・格子・fold）そのものは実行しない（スワップの値の版・
比較の前提の snapshot が要り、4 時間足の検証と関係が無い。PR 4a の仮置き）。値はすべて人工で、
成績の値は確かめない（件数・時刻・識別子・線の形だけを見る）。
"""

from __future__ import annotations

import io
from collections.abc import Mapping
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from odyssey_fx.app.cli.main import main
from odyssey_fx.app.config.loader import load_yaml_mapping
from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import UtcTime
from odyssey_fx.evaluation.adapters.fs_store import FileSystemResultRepository
from odyssey_fx.evaluation.application.ports import ColumnValueKind, TraceColumnSpec
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.domain.access import AccessClass
from tests.fixtures.hypothesis_cards import REPO_ROOT, card_bytes
from tests.fixtures.mt5.workspace import Mt5Workspace, build_mt5_workspace
from tests.fixtures.strategy import h4_path as hp
from tests.fixtures.synthetic import market
from tools.cards.sentences import describe_strategy
from tools.ops.hypothesis_cards.card import parse_card
from tools.ops.hypothesis_cards.history import measure_history
from tools.ops.hypothesis_cards.repo import DirView
from tools.ops.hypothesis_cards.screening import (
    CARD_HISTORY_TOO_LONG,
    Screening,
    screen_card,
)

pytestmark = pytest.mark.repo_inputs("research/hypotheses/")

NEW_YORK = ZoneInfo("America/New_York")
NY_ANCHOR_HOURS = frozenset({17, 21, 1, 5, 9, 13})
DROP_CLOSE = hp.DROP_BAR + timedelta(hours=4)
_S = ColumnValueKind.STRING
_T = ColumnValueKind.TIME


def _screen(h4_window: int = 12) -> Screening:
    return screen_card(DirView(REPO_ROOT), card_bytes(hp.card_data(h4_window=h4_window)))


# --- 1. カードの機械の検査（D36 §6 の 1） ------------------------------------------------


def test_the_card_with_4h_inputs_passes_the_check_and_every_trial_compiles() -> None:
    result = _screen()
    assert result.passed, (result.reason, result.problems)
    assert result.verification is not None
    assert (result.verification.trial_count, result.verification.rejected_count) == (4, 0)


@pytest.mark.parametrize(
    ("h4_window", "longest", "passed"),
    [
        (12, timedelta(hours=48), True),
        (360, timedelta(days=60), True),
        (361, timedelta(days=60, hours=4), False),
    ],
)
def test_the_history_window_counts_a_4h_bar_as_four_hours(
    h4_window: int, longest: timedelta, passed: bool
) -> None:
    """履歴窓 = 本数 × 4 時間（D36 §5.1）。上限は日足 60 本（1,440 時間）。"""
    result = _screen(h4_window)
    assert result.verification is not None
    loaded = result.verification.loaded
    assert loaded is not None
    timeframes = {item.ref: item for item in loaded.environment.timeframe_defs.values()}
    measures = {measure_history(item, timeframes) for item in result.verification.compiled}
    assert {item.longest for item in measures} == {longest}
    assert result.passed is passed
    if not passed:
        assert result.reason == CARD_HISTORY_TOO_LONG


# --- 2. 事前登録 → `experiment run` → 記録（D36 §6 の 7） ----------------------------------


@dataclass(frozen=True, slots=True)
class _Ran:
    workspace: Mt5Workspace
    artifacts: Path
    strategy: Mapping[str, Any]
    exit_code: int
    run_id: RunId


@pytest.fixture(scope="module")
def ran(tmp_path_factory: pytest.TempPathFactory) -> _Ran:
    result = _screen()
    assert result.prereg is not None
    strategy_path = result.prereg.strategy_path
    document = result.prereg.files[strategy_path]
    root = tmp_path_factory.mktemp("h4_research_path")
    workspace = build_mt5_workspace(
        root, data=hp.DATA, run=hp.RUN, prices=hp.minute_prices(market.calendar())
    )
    (workspace.repo / strategy_path).write_bytes(document)
    text = workspace.experiment.read_text(encoding="utf-8")
    for old, new in (
        ("configs/strategies/strategy_a_v1.yaml", strategy_path),
        ("id: strategy_a_mt5_synthetic", "id: h4_path_check"),
        (
            "人工データの MT5 経路で検証戦略 A の run を通す（識別子の固定値の確認用）",
            "人工データで 4 時間足を入力にしたカードの戦略を通す（D36 §6）",
        ),
    ):
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    experiment = workspace.repo / "configs/experiments/h4_path_check.yaml"
    experiment.write_text(text, encoding="utf-8")
    artifacts = root / "artifacts"
    argv = workspace.run_argv(artifacts)
    argv[argv.index("--experiment") + 1] = str(experiment)
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        code = main(argv)
    (run_dir,) = [path for path in (artifacts / "runs").iterdir() if path.name != "experiments"]
    return _Ran(
        workspace=workspace,
        artifacts=artifacts,
        strategy=load_yaml_mapping(Path(strategy_path), text=document.decode("utf-8")),
        exit_code=code,
        run_id=RunId(ContentDigest.sha256(run_dir.name)),
    )


def _rows(ran: _Ran, table: TraceTable, columns: list[str]) -> list[dict[str, str | None]]:
    specs = tuple(TraceColumnSpec(table=table, column=name, value_kind=_S) for name in columns)
    result = FileSystemResultRepository(root=ran.artifacts).read_table(ran.run_id, table, specs)
    assert result.table_present and not result.missing_columns, result
    return [dict(zip(columns, row, strict=True)) for row in result.rows]


def _output_rows(ran: _Ran) -> list[dict[str, str | None]]:
    return _rows(
        ran,
        TraceTable.OUTPUTS,
        ["producer_instance_id", "producer_output_name", "decision_time", "payload"],
    )


@dataclass(frozen=True)
class _Bar:
    """足の始まりと終わり（このテストが見るのは時刻だけ）。"""

    start: datetime
    end: datetime


def _bars(ran: _Ran, series: str) -> list[_Bar]:
    """snapshot の研究履歴の partition の足の時刻を読む（人工の 2026 年の足）。"""
    store = ParquetSnapshotStore(root=ran.workspace.snapshots)
    readable = store.open_readable(ran.workspace.snapshot_id)
    found: dict[datetime, _Bar] = {}
    for record in readable.manifest.partitions:
        partition = record.partition_id
        if partition.access_class is not AccessClass.RESEARCH_HISTORY:
            continue
        if str(partition.series) != series:
            continue
        for bar in store.read_partition(ran.workspace.snapshot_id, partition):
            found[bar.interval.start.value] = _Bar(
                start=bar.interval.start.value, end=bar.interval.end.value
            )
    return [found[key] for key in sorted(found)]


def test_the_experiment_run_completes_on_the_snapshot_with_the_4h_series(ran: _Ran) -> None:
    assert ran.exit_code == 0
    h4 = _bars(ran, hp.H4)
    assert h4, "snapshot に 4 時間足が無い"
    assert all(bar.end - bar.start == timedelta(hours=4) for bar in h4)
    assert all(bar.end.astimezone(NEW_YORK).hour in NY_ANCHOR_HOURS for bar in h4)


def test_the_records_hold_the_4h_outputs_at_the_4h_closes(ran: _Ran) -> None:
    times = sorted(
        str(row["decision_time"])
        for row in _output_rows(ran)
        if row["producer_instance_id"] == "h4_ema"
    )
    assert times
    assert times[0] == "2026-01-07T02:00:00Z"  # run の最初の 4 時間足の確定（準備は run の前の足）
    for text in times:
        moment = UtcTime.parse(text).value
        assert moment.astimezone(NEW_YORK).hour in NY_ANCHOR_HOURS, text
        assert (moment.minute, moment.second) == (0, 0), text


def test_the_records_hold_the_exit_at_the_4h_close(ran: _Ran) -> None:
    requests = _rows(
        ran, TraceTable.ORDER_REQUESTS, ["payload_kind", "created_at_time", "payload_cause"]
    )
    closes = [row for row in requests if row["payload_kind"] == "CLOSE_REQUEST"]
    assert closes == [
        {
            "payload_kind": "CLOSE_REQUEST",
            "created_at_time": str(DROP_CLOSE),
            "payload_cause": "STRATEGY_EXIT",
        }
    ]
    positions = _rows(ran, TraceTable.POSITIONS, ["status"])
    assert positions == [{"status": "CLOSED"}]


# --- 3. 読み戻し（D36 §6 の 8） -------------------------------------------------------


def test_the_readback_names_the_4h_timeframe() -> None:
    strategy = parse_card(card_bytes(hp.card_data())).strategy
    text = describe_strategy(strategy)
    assert text.timeframes == ("15 分足", "1 時間足", "4 時間足")
    (market_state,) = [line for line in text.conditions.entry if line.key == "market_state"]
    assert "4 時間足の終値（USDJPY bid）" in market_state.text
    (exit_line,) = [line for line in text.conditions.exit if line.key == "exit"]
    assert "4 時間足の終値（USDJPY bid）" in exit_line.text
