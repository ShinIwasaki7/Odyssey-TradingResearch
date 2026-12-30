"""基準の戦略（D45 §5.1・§5.1.1）の宣言を、人工の足で `experiment run` に通し、買いと売りの両方の
取引機会が 1 本の宣言から出ることを確かめる（実装 A-1。D45 第10節の A-1 のテスト）。

戦略は `configs/strategies/baseline_breakout_both_h1_usdjpy_v1.yaml` のバイト列そのもの（窓の本数は
宣言の値 = 格子の先頭の値）。探索の実験（研究ポリシー・格子・fold）は実行しない（基準の実験の
生成と実行は PR A-2）。

**人工の値動き**（押し目の戦略のテストと同じ作り。1 時間足 1 本 = 15 分足 4 本の値の差、単位 0.001。
`tests/fixtures/strategy/pullback_path.py` の `PricePath`）:

値動き A（`PATH`）:

1. 準備: 上げ 6 本・下げ 6 本の繰り返し（150.000〜150.240 の往復）。窓の外に出ない。
2. 上げ続ける（`long_break`）: 終値が直近の高値の最大を上抜けた足で、買いの合図 → 成行で買う。
   損切りは終値 − ATR の 2 倍で、上げの間は追従して引き上がる。
3. 下げ続ける: 引き上げた損切りで手仕舞い、さらに下げて直近の安値の最小を下抜けた足で、
   売りの合図 → 成行で売る。合図の足は、部品の規則を値動きから数え直して求める（`_first_break`）。

値動き B（`JUMP_PATH`。人間の決定 A1-2 (b) と A1-9）:

1. 準備: 上げ 1 本・下げ 1 本の繰り返し（150.000〜150.040 の往復）。
2. 小さな上げの足（`long_break`）で窓の上を抜けて買う。損切りは窓の下より下にある。
3. 次の 1 本（`jump`）で窓の下まで一気に下げる（損切りには届かない）。前の足で上に抜けていても、
   売りの合図は出る（取引機会が記録される）。買いの建玉があるので、新しい売りの建玉は持たない
   （A1-9: 同時に持つ建玉は 1 つ。新しい合図は見送る）。

値はすべて人工（実データ・成績ではない。2024-01-01 以降の相場の値でもない）。成績の値は確かめず、
注文の要求の種類・向き・時刻だけを見る。
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app.cli.main import main
from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import Interval
from odyssey_fx.evaluation.adapters.fs_store import FileSystemResultRepository
from odyssey_fx.evaluation.application.ports import ColumnValueKind, TraceColumnSpec
from tests.fixtures.hypothesis_cards import REPO_ROOT
from tests.fixtures.mt5.workspace import Mt5Workspace, build_mt5_workspace
from tests.fixtures.strategy import pullback_path as pp
from tests.fixtures.synthetic import market

STRATEGY: Final = "configs/strategies/baseline_breakout_both_h1_usdjpy_v1.yaml"
#: 1 時間足 1 本の値の差（15 分足ごとに ±0.010）。真の値幅は 0.040 で、ATR の 2 倍（0.080）が
#: 人工の作業場の売り買いの差より十分に広い（損切りが受付の向きの検査を通る）。
UP: Final[pp.Hour] = (10, 10, 10, 10)
DOWN: Final[pp.Hour] = (-10, -10, -10, -10)
_S = ColumnValueKind.STRING


def _path() -> pp.PricePath:
    path = pp.PricePath()
    # ATR の計算の窓 80 本が run の前の足で満ちるよう、準備を 96 本にする。
    for _ in range(8):
        path.add(UP, 6).add(DOWN, 6)
    # 上げ続ける: 1 本目の終値 150.040 は窓の最大 150.240 の内側。7 本目の終値 150.280 で上抜ける。
    path.add(UP, 7).mark("long_break")
    path.add(UP, 5).mark("top")
    # 下げ続ける: 損切りで手仕舞った後、直近 24 本の安値の最小を下抜けた足で売る（その足は
    # `_first_break` が値動きから求める）。
    path.add(DOWN, 20).add(DOWN, 6)
    return path


PATH: Final = _path()
#: 窓の上を少しだけ抜ける上げの足（+0.012。真の値幅が小さいので、損切りが窓の下より下に来る）。
SMALL_UP: Final[pp.Hour] = (3, 3, 3, 3)
#: 1 本で窓の全幅を下に抜ける足（−0.060。損切りの水準には届かない）。
JUMP_DOWN: Final[pp.Hour] = (-15, -15, -15, -15)


def _jump_path() -> pp.PricePath:
    path = pp.PricePath()
    for _ in range(50):
        path.add(UP).add(DOWN)
    path.add(UP).add(SMALL_UP).mark("long_break")
    path.add(JUMP_DOWN).mark("jump")
    path.add((0, 0, 0, 0), 6)
    return path


JUMP_PATH: Final = _jump_path()
#: run の始まり（ATR の窓 80 本と窓 24 本が、run の前の足で満ちる）。
RUN_START: Final = 84
#: 宣言の窓の本数（格子の先頭の値）。
LOOKBACK: Final = 24


def _first_break(path: pp.PricePath, start: int, *, above: bool) -> int:
    """`start` 以後で、終値が直近 `LOOKBACK` 本（今の足を除く）の高値の最大を上抜けた（`above`）、
    または安値の最小を下抜けた最初の 1 時間足の番号（部品の規則を値動きから手で数え直す）。

    1 時間足の高値・安値は、その足の 15 分足 4 本の値の最大・最小（1 分足は 15 分足と同じ値）。
    """
    for index in range(max(start, LOOKBACK), len(path.hours)):
        window = range(index - LOOKBACK, index)
        close = path.close(index)
        if above and close > max(path.quarter(i, q) for i in window for q in range(4)):
            return index
        if not above and close < min(path.quarter(i, q) for i in window for q in range(4)):
            return index
    raise AssertionError("the path never breaks out")  # pragma: no cover


CALENDAR: Final = market.calendar()
STARTS: Final = pp.hour_starts(CALENDAR)


@dataclass(frozen=True, slots=True)
class _Ran:
    artifacts: Path
    exit_code: int
    run_id: RunId
    workspace: Mt5Workspace


def _run(root: Path, path: pp.PricePath) -> _Ran:
    run = Interval(start=STARTS[RUN_START], end=STARTS[len(path.hours) - 2])
    workspace = build_mt5_workspace(
        root,
        data=pp.data_for(path),
        run=run,
        prices=pp.minute_prices(CALENDAR, path),
    )
    target = workspace.repo / STRATEGY
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes((REPO_ROOT / STRATEGY).read_bytes())
    text = workspace.experiment.read_text(encoding="utf-8")
    for old, new in (
        ("configs/strategies/strategy_a_v1.yaml", STRATEGY),
        ("id: strategy_a_mt5_synthetic", "id: baseline_both_sides_check"),
        (
            "人工データの MT5 経路で検証戦略 A の run を通す（識別子の固定値の確認用）",
            "人工データで基準の戦略の買いと売りの両方の合図を通す（D45 §5.1.1）",
        ),
    ):
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    experiment = workspace.repo / "configs/experiments/baseline_both_sides_check.yaml"
    experiment.write_text(text, encoding="utf-8")
    artifacts = root / "artifacts"
    argv = workspace.run_argv(artifacts)
    argv[argv.index("--experiment") + 1] = str(experiment)
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        code = main(argv)
    (run_dir,) = [item for item in (artifacts / "runs").iterdir() if item.name != "experiments"]
    return _Ran(
        artifacts=artifacts,
        exit_code=code,
        run_id=RunId(ContentDigest.sha256(run_dir.name)),
        workspace=workspace,
    )


@pytest.fixture(scope="module")
def ran(tmp_path_factory: pytest.TempPathFactory) -> _Ran:
    return _run(tmp_path_factory.mktemp("d45_baseline_both_sides"), PATH)


@pytest.fixture(scope="module")
def jumped(tmp_path_factory: pytest.TempPathFactory) -> _Ran:
    return _run(tmp_path_factory.mktemp("d45_baseline_jump"), JUMP_PATH)


def _rows(ran: _Ran, table: TraceTable, columns: list[str]) -> list[dict[str, str | None]]:
    specs = tuple(TraceColumnSpec(table=table, column=name, value_kind=_S) for name in columns)
    result = FileSystemResultRepository(root=ran.artifacts).read_table(ran.run_id, table, specs)
    assert result.table_present and not result.missing_columns, result
    return [dict(zip(columns, row, strict=True)) for row in result.rows]


def test_one_declaration_opens_a_long_and_then_a_short(ran: _Ran) -> None:
    """1 本の宣言から、上抜けの足で買い、下抜けの足で売りの新規の注文の要求が出る。"""
    assert ran.exit_code == 0
    requests = _rows(
        ran, TraceTable.ORDER_REQUESTS, ["payload_kind", "payload_side", "created_at_time"]
    )
    entries = [row for row in requests if row["payload_kind"] == "ENTRY_REQUEST"]
    long_break = _first_break(PATH, RUN_START, above=True)
    assert long_break == PATH.marks["long_break"]
    short_break = _first_break(PATH, PATH.marks["top"], above=False)
    assert entries == [
        {
            "payload_kind": "ENTRY_REQUEST",
            "payload_side": "BUY",
            "created_at_time": str(STARTS[long_break] + timedelta(hours=1)),
        },
        {
            "payload_kind": "ENTRY_REQUEST",
            "payload_side": "SELL",
            "created_at_time": str(STARTS[short_break] + timedelta(hours=1)),
        },
    ]


def test_the_long_is_closed_before_the_short_opens(ran: _Ran) -> None:
    """建玉は 2 つ（買い・売り）。買いは、引き上げた損切りで売りより先に閉じている。"""
    positions = _rows(ran, TraceTable.POSITIONS, ["side", "status", "protection_version"])
    assert [row["side"] for row in positions] == ["BUY", "SELL"]
    assert positions[0]["status"] == "CLOSED"
    # 買いの損切りは、上げの間にトレーリングストップで引き上がっている（版 1 が最初の損切り）。
    assert int(positions[0]["protection_version"] or 0) > 1


def test_a_jump_through_the_whole_channel_still_signals_a_short(jumped: _Ran) -> None:
    """前の足で上に抜けていても、次の 1 本で下に抜けた足で売りの合図が出る（決定 A1-2 (b)）。

    買いの建玉があるので、売りの新規の注文の要求は受付の「同時に持つ建玉の数」の検査で断られ、
    売りの建玉は持たない（決定 A1-9）。買いの建玉は損切りに届かず持ったまま。
    """
    assert jumped.exit_code == 0
    assert _first_break(JUMP_PATH, RUN_START, above=True) == JUMP_PATH.marks["long_break"]
    assert (
        _first_break(JUMP_PATH, JUMP_PATH.marks["long_break"] + 1, above=False)
        == (JUMP_PATH.marks["jump"])
    )
    requests = _rows(
        jumped, TraceTable.ORDER_REQUESTS, ["payload_kind", "payload_side", "created_at_time"]
    )
    assert requests == [
        {
            "payload_kind": "ENTRY_REQUEST",
            "payload_side": side,
            "created_at_time": str(STARTS[JUMP_PATH.marks[mark]] + timedelta(hours=1)),
        }
        for side, mark in (("BUY", "long_break"), ("SELL", "jump"))
    ]
    decisions = _rows(
        jumped, TraceTable.ATTEMPT_DECISIONS, ["kind", "reason_code", "reason_detail"]
    )
    assert [row["kind"] for row in decisions] == ["ACCEPTED", "REJECTED"]
    assert decisions[1]["reason_code"] == "RISK"
    assert '"check":"position_slot"' in (decisions[1]["reason_detail"] or "")
    positions = _rows(jumped, TraceTable.POSITIONS, ["side", "status"])
    assert positions == [{"side": "BUY", "status": "OPEN"}]
