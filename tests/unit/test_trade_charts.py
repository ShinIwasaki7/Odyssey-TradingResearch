"""トレードの図（tools/viewer/trade_charts.py）のテスト。D30 §9 の T1〜T15・U4〜U6。

材料はすべて手書きの人工データ（実データ・本物の成績・2024 年以降の値には触れない。D30 の
仮置き 15）。足は手書きの 1 時間足、記録は次の形で作る。

- 選定記録と試行記録: 本物の型（`FoldSelection`・`TrialRunRecord`）を本物の書き手
  （`FileSystemExperimentStore`）で書く。読み手（`read_selections`・`read_unit_records`）と同じ形になる。
- 判断履歴の表と取引表: 列の名前と型を書く側のコード（`table_column_kinds`・`column_kinds`）から
  取り、`fs_store` と同じ物理型で Parquet にする（列の名前をコードで確かめる）。
- 記録票と run の記録: 読み手（`fs_store` の `_fold_of`・`_trial_plan_of`・`_run_config_of`）が
  読むキーだけを持つ最小の JSON。
- 部品の出力の表の `payload`: 本物の書き手（`flatten_row`）に本物の出力の記録（観測の包み
  `Observation` に包んだ `Price`・`PriceOffset`）を渡して作る（本物の run と同じ形の文字列）。
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from xml.etree import ElementTree

import polars as pl
import pytest

from odyssey_fx.backtest.trace.recorder import (
    TraceTable,
    column_kinds,
    flatten_row,
    table_column_kinds,
)
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.ids import (
    EvaluationId,
    ExperimentId,
    FillId,
    OpportunityId,
    OrderId,
    OutputId,
    PositionId,
    RunId,
)
from odyssey_fx.common.money import Price, PriceOffset
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.timeframe import TimeframeRef
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemExperimentStore,
    evaluation_directory,
    experiment_directory,
    run_directory,
)
from odyssey_fx.evaluation.application.manifest import RunEvaluationId
from odyssey_fx.evaluation.domain.metrics import TradeRecord
from odyssey_fx.evaluation.domain.research_policy import (
    PolicyCheck,
    PolicyCheckResult,
    PolicyCheckStage,
)
from odyssey_fx.evaluation.domain.search import (
    CandidateStatus,
    FoldSelection,
    TrialPhase,
    TrialRunRecord,
    TrialStatus,
    TrialUnitKey,
)
from odyssey_fx.evaluation.domain.status import CheckOutcome, EvaluationStatus
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.marketdata.domain.access import AccessClass
from odyssey_fx.marketdata.domain.bar import BarKey
from odyssey_fx.marketdata.domain.series import PriceBasis, SeriesId
from odyssey_fx.strategy.declarations.refs import OutputRef
from odyssey_fx.strategy.records.records import Observation, OutputRecord
from tests.fixtures.hypothesis_cards import card_bytes, card_data
from tools.cards import readback
from tools.ops.hypothesis_cards.generate import header_line
from tools.viewer import research_viewer as rv
from tools.viewer import trade_charts as tc

NAME = "synthetic_cross"
VERSION = 1
SYMBOL = "USDJPY"
#: 人工の足の始まり（研究期間の中の日付。値は作り物）。
BASE = datetime(2020, 1, 6, tzinfo=UTC)
HOUR = timedelta(hours=1)
#: 人工の金額（図にも標準出力にも出てはいけない値）。
SECRET_PROFITS = ("7777.25", "8888.75", "9999.5", "-3333.25", "-4444.75", "-5555.5")

STRATEGY = """# 合成の戦略（人工）。
schema_version: 1
strategy_id: "synthetic_cross"
version: 1
components:
  - instance_id: "breakout_level"
    component: "extreme_price"
    component_version: 1
    inputs:
      prices: ["market:USDJPY/1h/bid:HIGH"]
    parameters:
      lookback: {type: "INT", value: 10}
      mode: {type: "STR", value: "MAX"}
    triggers:
      - {name: "h1", when: "bar_close", series: "USDJPY/1h/bid"}
  - instance_id: "entry_trigger"
    component: "breakout_trigger"
    component_version: 1
    inputs:
      price: ["market:USDJPY/1h/bid:CLOSE"]
      level: ["output:breakout_level.level"]
    parameters:
      direction: {type: "STR", value: "LONG"}
    triggers:
      - {name: "h1", when: "bar_close", series: "USDJPY/1h/bid"}
  - instance_id: "h1_ema"
    component: "ema"
    component_version: 1
    inputs:
      prices: ["market:USDJPY/1h/bid:CLOSE"]
    parameters:
      period: {type: "INT", value: 20}
      window_bars: {type: "INT", value: 60}
    triggers:
      - {name: "h1", when: "bar_close", series: "USDJPY/1h/bid"}
  - instance_id: "d1_ema"
    component: "ema"
    component_version: 2
    inputs:
      prices: ["market:USDJPY/1d_ny17/bid:CLOSE"]
    parameters:
      period: {type: "INT", value: 50}
      window_bars: {type: "INT", value: 150}
    triggers:
      - {name: "d1", when: "bar_close", series: "USDJPY/1d_ny17/bid"}
  - instance_id: "take_profit"
    component: "fixed_rr_take_profit"
    component_version: 1
    inputs:
      position: ["runtime:POSITION"]
    parameters:
      reward_risk: {type: "FLOAT", value: 1.5}
    triggers:
      - {name: "filled", when: "runtime_event", event: "POSITION_OPENED"}
roles:
  trigger: "entry_trigger.opportunity"
  exit: "take_profit.action"
"""

#: 移動平均線も価格の単位の出力も持たない戦略（線が 1 本も無い）。
STRATEGY_NO_LINES = """schema_version: 1
strategy_id: "synthetic_plain"
version: 1
components:
  - instance_id: "entry_trigger"
    component: "breakout_trigger"
    component_version: 1
    inputs:
      price: ["market:USDJPY/1h/bid:CLOSE"]
      level: ["market:USDJPY/1h/bid:HIGH"]
    parameters:
      direction: {type: "STR", value: "LONG"}
    triggers:
      - {name: "h1", when: "bar_close", series: "USDJPY/1h/bid"}
roles:
  trigger: "entry_trigger.opportunity"
"""


# --- 人工の材料 -------------------------------------------------------------------------


def make_bars(count: int, start: datetime = BASE) -> list[tc.ChartBar]:
    """手書きの規則で作る 1 時間足（週末を飛ばさない人工の連続）。"""
    bars: list[tc.ChartBar] = []
    for index in range(count):
        base = Decimal("100") + Decimal(index % 50) / Decimal("100")
        bars.append(
            tc.ChartBar(
                start=start + index * HOUR,
                end=start + (index + 1) * HOUR,
                open=base,
                high=base + Decimal("0.15"),
                low=base - Decimal("0.15"),
                close=base + (Decimal("0.05") if index % 2 else Decimal("-0.05")),
            )
        )
    return bars


@dataclass
class FakeBars:
    """`BarSource` の人工版。全足を持ち、頼まれた区間に収まる足だけを返す。呼ばれ方を残す。"""

    all_bars: list[tc.ChartBar]
    calls: list[tuple[str, str, datetime, datetime]] = field(default_factory=list)

    def bars(
        self, snapshot_id: str, series: str, start: datetime, end: datetime
    ) -> Sequence[tc.ChartBar]:
        self.calls.append((snapshot_id, series, start, end))
        return [bar for bar in self.all_bars if bar.start >= start and bar.end <= end]


@dataclass(frozen=True)
class TradeSpec:
    """人工の取引 1 件（足の番号で時刻を決める）。"""

    seq: int
    outcome: str
    profit: str
    signal: int
    entry: int
    exit: int
    cause: str | None = "TAKE_PROFIT"


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _hex(char: str) -> str:
    return char * 64


def _dtype(kind: str) -> pl.DataType:
    return {
        "string": pl.String(),
        "int": pl.Int64(),
        "bool": pl.Boolean(),
        "list": pl.List(pl.String()),
    }.get(kind, pl.String())


def observed_payload(
    value: Decimal, series: str, start: datetime, end: datetime, *, offset: bool = False
) -> str:
    """本物の書き手が部品の出力の表の `payload` 列に書く文字列（観測の包みごと）。"""
    symbol, timeframe, basis = series.split("/")
    bar = BarKey(
        SeriesId(Symbol(symbol), TimeframeRef(timeframe, 1), PriceBasis(basis)),
        UtcTime.parse(_iso(start)),
    )
    at = UtcTime.parse(_iso(end))
    record = OutputRecord(
        output_id=OutputId(1),
        evaluation_id=EvaluationId(1),
        producer=OutputRef("x", "value"),
        decision_time=at,
        available_at=at,
        sequence=0,
        payload=Observation(
            value=PriceOffset(value) if offset else Price(value),
            subject=bar,
            observation_interval=Interval(UtcTime.parse(_iso(start)), at),
            freshness_time=at,
        ),
    )
    return str(flatten_row(record)["payload"])


def write_table(path: Path, kinds: Mapping[str, str], rows: Sequence[Mapping[str, Any]]) -> None:
    """書く側のコードの列と型で Parquet を書く（無い列は None）。知らない列は書かない。"""
    for row in rows:
        unknown = set(row) - set(kinds)
        assert not unknown, f"{path.name} に無い列 {unknown}"
    data = {name: [row.get(name) for row in rows] for name in kinds}
    schema = {name: _dtype(kind) for name, kind in kinds.items()}
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(data, schema=schema, strict=False).write_parquet(path)


def _post_run_checks() -> tuple[PolicyCheckResult, ...]:
    return tuple(
        PolicyCheckResult(
            check=check,
            stage=PolicyCheckStage.POST_RUN,
            outcome=CheckOutcome.PASSED,
            expected='"x"',
            observed='"x"',
        )
        for check in (PolicyCheck.RUN_MATCHES_PREREGISTRATION, PolicyCheck.EVALUATION_RULE_MATCHES)
    )


@dataclass
class Workspace:
    """人工の実験の版 1 つ（標準の組・fold 0 と 1・試行 0 と 1）。"""

    root: Path
    bars: list[tc.ChartBar]
    run_start: int = 0
    run_end: int = 600
    selected: int | None = 1
    strategy: str = STRATEGY
    name: str = NAME
    #: 記録票の実験設定の全文（無し = 記録票に入れない）。
    experiment_text: str | None = None
    #: 値幅の平均（ATR）の出力を書く使用箇所の名前（無し = 書かない）。
    atr: str | None = None
    run_id: RunId = field(default_factory=lambda: RunId(ContentDigest.sha256(_hex("a"))))
    evaluation: ContentDigest = field(default_factory=lambda: ContentDigest.sha256(_hex("e")))

    @property
    def directory(self) -> Path:
        return experiment_directory(self.root, self.name, VERSION)

    @property
    def run_dir(self) -> Path:
        return run_directory(self.root, self.run_id)

    @property
    def chart(self) -> Path:
        return self.directory / "charts" / "index.html"

    def write_records(self, *, run_end_time: datetime | None = None) -> None:
        start = self.bars[self.run_start].start
        end = run_end_time or self.bars[self.run_end - 1].end
        folds = [
            {
                "fold_index": index,
                "train": {"start": _iso(start), "end": _iso(end)},
                "validation": {"start": _iso(end), "end": _iso(end + 24 * HOUR)},
                "partial": False,
            }
            for index in (0, 1)
        ]
        resolved = [{"role": "strategy", "sha256": _hex("0"), "text": self.strategy}]
        if self.experiment_text is not None:
            resolved.append(
                {"role": "experiment", "sha256": _hex("0"), "text": self.experiment_text}
            )
        manifest = {
            "experiment_name": self.name,
            "experiment_version": VERSION,
            "resolved_files": resolved,
            "split": {"kind": "STANDARD", "folds": folds, "purge_seconds": 0},
            "trials": [
                {
                    "trial_index": trial,
                    "assignment": {
                        "values": [["h1_ema", "period", {"kind": "INT", "value": 20 + trial * 10}]]
                    },
                    "compiled_ref": None,
                    "compile_rejections": [],
                    "expected_config_digests": [],
                }
                for trial in (0, 1)
            ],
        }
        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / "experiment_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )
        store = FileSystemExperimentStore(
            root=self.root,
            experiment_name=self.name,
            experiment_version=VERSION,
            identity_of=lambda _: ExperimentId(ContentDigest.sha256(_hex("1"))),
        )
        digest = ContentDigest.sha256(_hex("d"))
        # fold 0 は別の試行（0）を選んでいる。図は最後の fold（1）の選定だけを使う。
        store.write_selection(
            Variant.STANDARD,
            FoldSelection(
                fold_index=0,
                selected_trial_index=0,
                selected_value=Decimal("1"),
                selected_train_trade_count=3,
                inputs=((0, digest, CandidateStatus.CANDIDATE),),
            ),
        )
        last = (
            FoldSelection(
                fold_index=1,
                selected_trial_index=self.selected,
                selected_value=Decimal("1"),
                selected_train_trade_count=3,
                inputs=(
                    (0, digest, CandidateStatus.EXCLUDED_METRIC_UNAVAILABLE),
                    (1, digest, CandidateStatus.CANDIDATE),
                ),
            )
            if self.selected is not None
            else FoldSelection(
                fold_index=1,
                selected_trial_index=None,
                selected_value=None,
                selected_train_trade_count=None,
                inputs=((0, None, CandidateStatus.EXCLUDED_NOT_COMPLETED),),
            )
        )
        store.write_selection(Variant.STANDARD, last)
        if self.selected is None:
            return
        for fold, trial, run_id in (
            (1, 1, self.run_id),
            (0, 0, RunId(ContentDigest.sha256(_hex("b")))),
            (1, 0, RunId(ContentDigest.sha256(_hex("c")))),
        ):
            store.write_trial_run(
                TrialRunRecord(
                    experiment_id=ExperimentId(ContentDigest.sha256(_hex("1"))),
                    unit=TrialUnitKey(
                        variant=Variant.STANDARD,
                        fold_index=fold,
                        phase=TrialPhase.TRAIN,
                        trial_index=trial,
                    ),
                    status=TrialStatus.COMPLETED,
                    expected_run_id=run_id,
                    run_id=run_id,
                    run_status=RunStatus.COMPLETED,
                    run_reused=False,
                    run_evaluation_id=self.evaluation,
                    evaluation_status=EvaluationStatus.COMPLETED,
                    result_digest=ContentDigest.sha256(_hex("f")),
                    outcome_checks=_post_run_checks(),
                )
            )
        config = {
            "run_interval": {"start": _iso(start), "end": _iso(end)},
            "snapshot_ref": {"snapshot_id": _hex("5")},
        }
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "manifest.json").write_text(
            json.dumps({"config": json.dumps(config)}), encoding="utf-8"
        )

    def write_trades(
        self,
        specs: Sequence[TradeSpec],
        *,
        stop_updates: Mapping[int, Sequence[tuple[int, str]]] | None = None,
        lines: bool = True,
    ) -> None:
        """取引表と判断履歴の表（取引機会・約定・注文・管理の適用・部品の出力）を書く。"""
        bars = self.bars
        trades: list[dict[str, Any]] = []
        transitions: list[dict[str, Any]] = []
        fills: list[dict[str, Any]] = []
        orders: list[dict[str, Any]] = []
        management: list[dict[str, Any]] = []
        for spec in specs:
            position = str(PositionId(spec.seq))
            opportunity = str(OpportunityId(spec.seq))
            entry_fill, close_fill = str(FillId(spec.seq * 2 - 1)), str(FillId(spec.seq * 2))
            order = str(OrderId(spec.seq))
            entry_price = bars[spec.entry].open
            exit_price = entry_price + (
                Decimal("0.30") if spec.outcome == "WIN" else Decimal("-0.20")
            )
            trades.append(
                {
                    "trade_seq": spec.seq,
                    "position_id": position,
                    "opportunity_id": opportunity,
                    "symbol": SYMBOL,
                    "side": "BUY",
                    "quantity": "10000",
                    "entry_fill_id": entry_fill,
                    "entry_price": str(entry_price),
                    "entry_at_time": _iso(bars[spec.entry].start),
                    "entry_at_phase": "FILL",
                    "entry_at_sequence": 1,
                    "close_fill_id": close_fill,
                    "exit_price": str(exit_price),
                    "exit_at_time": _iso(bars[spec.exit].start + timedelta(minutes=15)),
                    "exit_at_phase": "FILL",
                    "exit_at_sequence": 1,
                    "close_cause": spec.cause,
                    "realized_amount": spec.profit,
                    "realized_currency": "JPY",
                    "holding": "PT1H",
                    "outcome": spec.outcome,
                    "trade_profit_amount": spec.profit,
                    "trade_profit_currency": "JPY",
                }
            )
            # 合図の足が確定した時刻に取引機会が生まれ、その後に移り変わる。
            for step, moment in enumerate(
                (bars[spec.signal].end, bars[spec.entry].start + timedelta(minutes=1))
            ):
                transitions.append(
                    {
                        "run_id": str(self.run_id),
                        "opportunity_id": opportunity,
                        "from_state": None if step == 0 else "ACTIVE",
                        "to_state": "ACTIVE" if step == 0 else "ORDERED",
                        "at_time": _iso(moment),
                        "at_phase": "DECISION",
                        "at_sequence": step,
                    }
                )
            fills.append({"run_id": str(self.run_id), "fill_id": entry_fill, "order_id": order})
            fills.append(
                {"run_id": str(self.run_id), "fill_id": close_fill, "order_id": order + "9"}
            )
            orders.append(
                {
                    "run_id": str(self.run_id),
                    "order_id": order,
                    "terms_kind": "ENTRY",
                    "terms_initial_stop": str(entry_price - Decimal("0.40")),
                }
            )
            management.append(
                {
                    "run_id": str(self.run_id),
                    "position_id": position,
                    "action_kind": "SET_TAKE_PROFIT",
                    "action_price": str(entry_price + Decimal("0.61")),
                    "application_at_time": _iso(bars[spec.entry].start + timedelta(minutes=1)),
                    "application_applied": True,
                    "application_rounded_take_profit": str(entry_price + Decimal("0.60")),
                }
            )
            for bar_index, value in (stop_updates or {}).get(spec.seq, ()):
                management.append(
                    {
                        "run_id": str(self.run_id),
                        "position_id": position,
                        "action_kind": "UPDATE_STOP",
                        "action_stop_loss": value,
                        "application_at_time": _iso(bars[bar_index].end),
                        "application_applied": True,
                        "application_rounded_stop_loss": value,
                    }
                )
            # 適用されなかった要求は描かない。
            management.append(
                {
                    "run_id": str(self.run_id),
                    "position_id": position,
                    "action_kind": "UPDATE_STOP",
                    "action_stop_loss": "1.0",
                    "application_at_time": _iso(bars[spec.entry].end),
                    "application_applied": False,
                    "application_reason_code": "REJECTED",
                }
            )
        evaluation = evaluation_directory(self.root, self.run_id, RunEvaluationId(self.evaluation))
        write_table(evaluation / "TRADES.parquet", column_kinds(TradeRecord), trades)
        for table, rows in (
            (TraceTable.OPPORTUNITY_TRANSITIONS, transitions),
            (TraceTable.FILLS, fills),
            (TraceTable.ORDERS, orders),
            (TraceTable.MANAGEMENT_APPLICATIONS, management),
        ):
            write_table(self.run_dir / f"{table.value}.parquet", table_column_kinds(table), rows)
        outputs: list[dict[str, Any]] = []
        if lines:
            for index, bar in enumerate(bars):
                outputs.append(
                    {
                        "run_id": str(self.run_id),
                        "producer_instance_id": "h1_ema",
                        "producer_output_name": "value",
                        "producer_kind": "OUTPUT",
                        "decision_time": _iso(bar.end),
                        "available_at": _iso(bar.end),
                        "sequence": index,
                        "payload": observed_payload(
                            Decimal("100.2") + Decimal(index % 7) / 100,
                            "USDJPY/1h/bid",
                            bar.start,
                            bar.end,
                        ),
                    }
                )
                outputs.append(
                    {
                        "run_id": str(self.run_id),
                        "producer_instance_id": "breakout_level",
                        "producer_output_name": "level",
                        "producer_kind": "OUTPUT",
                        "decision_time": _iso(bar.end),
                        "available_at": _iso(bar.end),
                        "sequence": index,
                        "payload": observed_payload(
                            Decimal("100.6") + Decimal(index % 3) / 100,
                            "USDJPY/1h/bid",
                            bar.start,
                            bar.end,
                        ),
                    }
                )
                if index % 24 == 23:
                    outputs.append(
                        {
                            "run_id": str(self.run_id),
                            "producer_instance_id": "d1_ema",
                            "producer_output_name": "value",
                            "producer_kind": "OUTPUT",
                            "decision_time": _iso(bar.end),
                            "available_at": _iso(bar.end),
                            "sequence": index,
                            "payload": observed_payload(
                                Decimal("99.9") + Decimal(index // 24) / 10,
                                "USDJPY/1d_ny17/bid",
                                bar.end - 24 * HOUR,
                                bar.end,
                            ),
                        }
                    )
                outputs.extend(self.extra_outputs(index, bar))
        write_table(
            self.run_dir / "OUTPUTS.parquet", table_column_kinds(TraceTable.OUTPUTS), outputs
        )

    def extra_outputs(self, index: int, bar: tc.ChartBar) -> list[dict[str, Any]]:
        """足ごとに足す出力の行（既定は無し。値幅の平均の試験が使う）。"""
        if self.atr is None:
            return []
        return [
            {
                "run_id": str(self.run_id),
                "producer_instance_id": self.atr,
                "producer_output_name": "value",
                "producer_kind": "OUTPUT",
                "decision_time": _iso(bar.end),
                "available_at": _iso(bar.end),
                "sequence": index,
                "payload": observed_payload(
                    Decimal("0.3") + Decimal(index % 5) / 100,
                    "USDJPY/1h/bid",
                    bar.start,
                    bar.end,
                    offset=True,
                ),
            }
        ]


def workspace(tmp_path: Path, count: int = 700, **kwargs: Any) -> Workspace:
    return Workspace(root=tmp_path, bars=make_bars(count), **kwargs)


DEFAULT_TRADES = (
    TradeSpec(1, "WIN", "7777.25", 100, 101, 110),
    TradeSpec(2, "WIN", "8888.75", 150, 151, 160),
    TradeSpec(3, "WIN", "9999.5", 200, 201, 215),
    TradeSpec(4, "LOSS", "-3333.25", 250, 251, 255),
    TradeSpec(5, "LOSS", "-4444.75", 300, 301, 309),
    TradeSpec(6, "LOSS", "-5555.5", 350, 352, 360),
    TradeSpec(7, "BREAK_EVEN", "0", 400, 401, 405),
)


def build(ws: Workspace, source: FakeBars | None = None) -> tuple[tc.Result, str]:
    result = tc.build(ws.root, ws.name, VERSION, source or FakeBars(ws.bars), repo_root=ws.root)
    text = ws.chart.read_text(encoding="utf-8") if ws.chart.exists() else ""
    return result, text


def scene_html(page: str, kind: str) -> str:
    match = re.search(rf"<section class='scene' id='{kind}'>.*?</section>", page, re.S)
    assert match, f"場面 {kind} が無い"
    return match.group(0)


def mark_bar(section: str, mark: str) -> int:
    match = re.search(rf"data-mark='{mark}' data-bar='(\d+)'", section)
    assert match, f"矢印 {mark} が無い"
    return int(match.group(1))


def candle_count(section: str) -> int:
    return section.count("<g class='candle ")


# --- T1・T2: 場面の選び方 -----------------------------------------------------------------


def _trade(seq: int, outcome: str, profit: str) -> tc.Trade:
    moment = BASE + seq * HOUR
    return tc.Trade(
        seq=seq,
        position_id=f"POS:{seq}",
        opportunity_id=None,
        symbol=SYMBOL,
        side="BUY",
        entry_fill_id=f"FIL:{seq}",
        entry_price=Decimal("100"),
        entry_at=moment,
        exit_price=Decimal("101"),
        exit_at=moment + HOUR,
        close_cause=None,
        outcome=outcome,
        profit=Decimal(profit),
    )


def test_t1_median_of_odd_and_even_counts() -> None:
    assert tc.median([Decimal(3), Decimal(1), Decimal(2)]) == Fraction(2)
    assert tc.median([Decimal(4), Decimal(1), Decimal(2), Decimal(10)]) == Fraction(3)


@pytest.mark.parametrize("precision", [5, 28, 50])
def test_t1_tie_does_not_depend_on_the_decimal_context(precision: int) -> None:
    # 中央値 (a + b) / 2 は Decimal の精度 28 では丸まり、b に寄ってしまう値（Codex の 1 巡目）。
    trades = [
        _trade(1, "WIN", "1.000000000000000000000000001"),
        _trade(2, "WIN", "1.000000000000000000000000002"),
    ]
    with localcontext() as context:
        context.prec = precision
        chosen = tc.select_scene(trades, "WIN")
    assert chosen is not None and chosen.seq == 1


def test_t1_picks_trade_nearest_to_median_within_each_outcome() -> None:
    trades = [
        _trade(1, "WIN", "10"),
        _trade(2, "WIN", "40"),
        _trade(3, "WIN", "20"),
        _trade(4, "WIN", "100"),
        _trade(5, "LOSS", "-5"),
        _trade(6, "LOSS", "-50"),
        _trade(7, "LOSS", "-30"),
        _trade(8, "BREAK_EVEN", "0"),
    ]
    # 勝ち 4 件の中央値は (20 + 40) / 2 = 30。20 と 40 が同じ近さなので番号の小さい 2。
    win = tc.select_scene(trades, "WIN")
    assert win is not None and win.seq == 2
    # 負け 3 件の中央値は -30。引き分けは負けにも勝ちにも入らない。
    loss = tc.select_scene(trades, "LOSS")
    assert loss is not None and loss.seq == 7


def test_t1_tie_goes_to_smaller_trade_number_regardless_of_order() -> None:
    trades = [_trade(9, "WIN", "30"), _trade(3, "WIN", "10"), _trade(5, "WIN", "20")]
    trades += [_trade(4, "WIN", "40")]
    # 中央値 25。20（5 番）と 30（9 番）が同じ近さ → 5 番。
    chosen = tc.select_scene(trades, "WIN")
    assert chosen is not None and chosen.seq == 5


def test_t1_build_draws_median_win_and_loss(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    result, page = build(ws)
    assert result.code == tc.EXIT_OK and result.scenes == 2
    win, loss = scene_html(page, "win"), scene_html(page, "loss")
    assert "<th>取引の番号</th><td>2</td>" in win
    assert "<th>取引の番号</th><td>5</td>" in loss
    # 「選び方: …」の行は出さない（人間の指示。D30 §0.4 の 2026-12-01 12:31）。選び方は同じ。
    assert "選び方" not in page and "中央値" not in page


@pytest.mark.parametrize(
    ("specs", "expected", "scenes"),
    [
        (DEFAULT_TRADES[3:6], "勝ちの取引が無い。", 1),
        (DEFAULT_TRADES[:3], "負けの取引が無い。", 1),
        ((DEFAULT_TRADES[6],), "取引が無い。", 0),
        ((), "取引が無い。", 0),
    ],
)
def test_t2_missing_outcomes_are_stated(
    tmp_path: Path, specs: Sequence[TradeSpec], expected: str, scenes: int
) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(specs)
    source = FakeBars(ws.bars)
    result, page = build(ws, source)
    assert result.code == tc.EXIT_OK
    assert result.scenes == scenes
    assert f"<p class='missing'>{expected}</p>" in page
    assert page.count("<section class='scene'") == scenes
    if scenes == 0:
        assert source.calls == []  # 取引が無ければ足も読まない


# --- T3: 線 ---------------------------------------------------------------------------------


def test_t3_moving_average_lines_and_stepped_higher_timeframe(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    _, page = build(ws)
    win = scene_html(page, "win")
    h1 = re.search(r"<polyline class='line l\d' data-line='h1_ema.value' points='([^']*)'", win)
    d1 = re.search(
        r"<polyline class='line l\d stepped' data-line='d1_ema.value' points='([^']*)'", win
    )
    assert h1 and d1
    # 同じ時間足の線は足 1 本に点 1 つ、違う時間足の線は足 1 本に点 2 つ（階段）。
    h1_points = h1.group(1).split()
    d1_points = d1.group(1).split()
    assert len(h1_points) == candle_count(win)
    assert len(d1_points) == 2 * candle_count(win)  # 窓の全部の足に日足の値がある
    d1_levels = [point.split(",")[1] for point in d1_points]
    assert all(d1_levels[i] == d1_levels[i + 1] for i in range(0, len(d1_levels), 2))
    # 凡例に時間足と期間。期間は選ばれた試行（1）の割り当て 30 が宣言の 20 より優先。
    assert "移動平均線 EMA（1時間足・期間 30）（線）" in win
    assert "移動平均線 EMA（日足・期間 50）（階段の線）" in win
    # ほかの価格の単位の出力（高値）も線になる。
    assert "data-line='breakout_level.level'" in win
    assert "直近 10 本の高値（1時間足）（線）" in win


def test_t3_strategy_without_price_outputs_has_no_lines(tmp_path: Path) -> None:
    ws = workspace(tmp_path, strategy=STRATEGY_NO_LINES)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES, lines=False)
    _, page = build(ws)
    win = scene_html(page, "win")
    assert "class='line " not in win
    assert "移動平均線" not in page


def test_t3_line_values_come_from_recorded_outputs(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES, lines=False)  # 出力の表は空 → 線を描かない（計算し直さない）
    _, page = build(ws)
    win = scene_html(page, "win")
    assert "data-line=" not in win
    assert (
        "移動平均線 EMA（1時間足・期間 30） は、この窓の中に記録の出力が無いので描かない。" in win
    )
    assert "（線）" not in win and "（階段の線）" not in win  # 凡例にも出さない


# --- T4: 矢印 --------------------------------------------------------------------------------


def test_t4_arrows_on_signal_entry_and_exit_bars(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    _, page = build(ws)
    win, loss = scene_html(page, "win"), scene_html(page, "loss")
    # 取引 2: 合図 150・Entry 151・Exit 160。取引 5: 合図 300・Entry 301・Exit 309。
    assert (mark_bar(win, "signal"), mark_bar(win, "entry"), mark_bar(win, "exit")) == (
        150,
        151,
        160,
    )
    assert (mark_bar(loss, "signal"), mark_bar(loss, "entry"), mark_bar(loss, "exit")) == (
        300,
        301,
        309,
    )
    assert ">合図</text>" in win and ">Entry</text>" in win and ">Exit（利確に到達）</text>" in win


# --- T5: 損切り・利確 ------------------------------------------------------------------------


def test_t5_stop_and_take_profit_levels(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES, stop_updates={2: [(155, "100.21")]})
    _, page = build(ws)
    win = scene_html(page, "win")
    entry = ws.bars[151].open
    # 初期の損切りは受付条件、更新は管理の適用（適用されたものだけ）、利確は丸めた後の値。
    assert f"<th>損切り</th><td>{entry - Decimal('0.40')} → 100.21</td>" in win
    assert f"<th>利確</th><td>{entry + Decimal('0.60')}</td>" in win
    stop = re.search(r"<polyline class='level stop' points='([^']*)'", win)
    tp = re.search(r"<polyline class='level tp' points='([^']*)'", win)
    assert stop and tp
    stop_levels = {point.split(",")[1] for point in stop.group(1).split()}
    assert len(stop_levels) == 2  # 段が 1 つ変わる
    # 保有中の足（151〜160 の 10 本）だけに引く。
    assert len(stop.group(1).split()) == 2 * 10
    assert "1.0" not in {text for text in re.findall(r"<td>([^<]*)</td>", win)}


# --- T6: 2024 年以降の守り --------------------------------------------------------------------


def test_t6_run_reaching_2024_stops_with_code_2_and_writes_nothing(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records(run_end_time=datetime(2024, 1, 1, 0, 1, tzinfo=UTC))
    ws.write_trades(DEFAULT_TRADES)
    source = FakeBars(ws.bars)
    result, page = build(ws, source)
    assert result.code == tc.EXIT_SEALED
    assert page == "" and not ws.chart.exists()
    assert source.calls == []


def test_t6_run_ending_exactly_at_2024_is_allowed(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records(run_end_time=datetime(2024, 1, 1, tzinfo=UTC))
    ws.write_trades(DEFAULT_TRADES)
    source = FakeBars(ws.bars)
    result, _ = build(ws, source)
    assert result.code == tc.EXIT_OK
    assert all(end <= tc.SEALED_FROM for _, _, _, end in source.calls)


class _FakePartitionStore:
    """`ParquetSnapshotStore` の人工版（呼ばれ方を残す）。"""

    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    partitions: list[SimpleNamespace] = []
    bars: dict[str, list[SimpleNamespace]] = {}

    def __init__(self, root: Path) -> None:
        self.root = root

    def open_readable(self, snapshot_id: str) -> SimpleNamespace:
        return SimpleNamespace(manifest=SimpleNamespace(partitions=self.partitions))

    def read_partition(self, *args: object, **kwargs: object) -> list[SimpleNamespace]:
        type(self).calls.append((args, kwargs))
        partition = args[1]
        return self.bars[str(getattr(partition, "name", ""))]


def _ns_bar(start: datetime, price: str = "100") -> SimpleNamespace:
    value = SimpleNamespace(value=Decimal(price))

    def at(moment: datetime) -> SimpleNamespace:
        return SimpleNamespace(value=moment)

    return SimpleNamespace(
        interval=SimpleNamespace(start=at(start), end=at(start + HOUR)),
        open=value,
        high=value,
        low=value,
        close=value,
    )


def _ns_partition(name: str, series: str, access: AccessClass) -> SimpleNamespace:
    return SimpleNamespace(
        partition_id=SimpleNamespace(name=name, series=series, access_class=access),
        interval=SimpleNamespace(
            start=SimpleNamespace(value=datetime(2023, 12, 1, tzinfo=UTC)),
            end=SimpleNamespace(value=datetime(2024, 2, 1, tzinfo=UTC)),
        ),
    )


def test_t6_snapshot_reads_research_history_only_without_a_read_permit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    late = datetime(2023, 12, 31, 22, tzinfo=UTC)
    _FakePartitionStore.calls = []
    _FakePartitionStore.partitions = [
        _ns_partition("research", "USDJPY/1h/bid", AccessClass.RESEARCH_HISTORY),
        _ns_partition("other_series", "USDJPY/15m/bid", AccessClass.RESEARCH_HISTORY),
        _ns_partition("sealed", "USDJPY/1h/bid", AccessClass.HOLDOUT_SINCE_2024),
    ]
    _FakePartitionStore.bars = {
        "research": [_ns_bar(late), _ns_bar(late + HOUR), _ns_bar(late + 2 * HOUR)],
        "other_series": [_ns_bar(late)],
        "sealed": [_ns_bar(late + 3 * HOUR)],
    }
    monkeypatch.setattr(tc, "ParquetSnapshotStore", _FakePartitionStore)
    source = tc.SnapshotBars(Path("unused"))
    bars = source.bars(
        "snap", "USDJPY/1h/bid", datetime(2023, 12, 1, tzinfo=UTC), datetime(2024, 3, 1, tzinfo=UTC)
    )
    # 研究履歴の 1 系列だけを開き、読み取りの許可の値を渡さない。
    assert len(_FakePartitionStore.calls) == 1
    args, kwargs = _FakePartitionStore.calls[0]
    assert len(args) == 2 and kwargs == {}
    # 足の終わりが 2024-01-01 を越える足は捨てる。
    assert [bar.start for bar in bars] == [late, late + HOUR]
    assert all(bar.end <= tc.SEALED_FROM for bar in bars)


# --- T7: run のフォルダが無い・標準出力 ---------------------------------------------------------


def test_t7_missing_run_folder_keeps_existing_chart(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    ws.chart.parent.mkdir(parents=True, exist_ok=True)
    ws.chart.write_text("前に作った図", encoding="utf-8")
    for path in sorted(ws.run_dir.rglob("*"), reverse=True):
        path.unlink() if path.is_file() else path.rmdir()
    ws.run_dir.rmdir()
    code = tc.main(["--runs-root", str(ws.root), "--experiment", NAME, "--version", str(VERSION)])
    out = capsys.readouterr().out
    assert code == tc.EXIT_OK
    assert "run のフォルダが無いので作れない" in out
    assert ws.chart.read_text(encoding="utf-8") == "前に作った図"


def test_t7_stdout_has_only_place_and_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    monkeypatch.setattr(tc, "SnapshotBars", lambda root: FakeBars(ws.bars))
    code = tc.main(["--runs-root", str(ws.root), "--experiment", NAME, "--version", str(VERSION)])
    captured = capsys.readouterr()
    assert code == tc.EXIT_OK
    assert captured.out.strip() == (f"トレードの図を書き出した: {ws.chart.resolve()}（場面 2 件）")
    assert captured.err == ""
    page = ws.chart.read_text(encoding="utf-8")
    for secret in SECRET_PROFITS:
        assert secret not in captured.out
        assert secret not in page  # 図にも金額を出さない


def test_t7_input_error_prints_reason_without_exception_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    # 取引表が無い。
    code = tc.main(["--runs-root", str(ws.root), "--experiment", NAME, "--version", str(VERSION)])
    captured = capsys.readouterr()
    assert code == tc.EXIT_INPUT
    assert "取引表" in captured.err and "何も書かない" in captured.err
    assert not ws.chart.exists()


# --- T8: 選定区間の端 ---------------------------------------------------------------------------


def test_t8_window_is_cut_at_the_run_interval(tmp_path: Path) -> None:
    ws = workspace(tmp_path, count=700, run_start=100, run_end=400)
    ws.write_records()
    # 区間の始めの直後に合図が出た勝ちと、区間の終わりの直前に決済した負け。
    specs = (
        TradeSpec(1, "WIN", "7777.25", 105, 106, 112),
        TradeSpec(2, "LOSS", "-3333.25", 380, 381, 397),
    )
    ws.write_trades(specs)
    _, page = build(ws)
    start, end = ws.bars[100].start, ws.bars[399].end
    for kind in ("win", "loss"):
        section = scene_html(page, kind)
        assert "選定区間の端で切った（区間の外の足は描かない）。" in section
        shown = [
            datetime.strptime(stamp, "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
            for stamp in re.findall(r"<g class='candle \w+'><title>([\d\- :]+) UTC", section)
        ]
        assert shown and min(shown) >= start and max(shown) + HOUR <= end
    win = scene_html(page, "win")
    assert candle_count(win) == (112 + 10) - 100 + 1  # 区間の始めから Exit の 10 本後まで


def test_t8_inside_the_interval_is_not_marked(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    _, page = build(ws)
    win = scene_html(page, "win")
    assert "選定区間の端で切った" not in win
    assert candle_count(win) == (160 + 10) - (150 - 40) + 1


# --- T9: 選ばれた試行が無い ---------------------------------------------------------------------


def test_t9_no_selected_trial_writes_one_sentence_without_reading_units(tmp_path: Path) -> None:
    ws = workspace(tmp_path, selected=None)
    ws.write_records()
    # 試行記録の置き場を壊しておく（読めば構造エラーになる）。ほかの fold・試行を読まないこと。
    units = ws.directory / "search" / "standard" / "units"
    units.mkdir(parents=True, exist_ok=True)
    (units / "broken.json").write_text("{", encoding="utf-8")
    source = FakeBars(ws.bars)
    result, page = build(ws, source)
    assert result.code == tc.EXIT_OK and result.scenes == 0
    # 中身は 1 文だけ（下の研究の画面へ戻るリンクは道案内で、中身ではない。D30 実装 PR 2）。
    body = re.search(r"</h1>\n(.*)\n<nav class='back'>[^\n]*</nav>\n</body>", page, re.S)
    assert body and body.group(1) == (
        "<p class='missing'>最後の fold で選ばれた試行が無いので図が無い。</p>"
    )
    assert page.count(f"href='{BACK_TO_VIEWER}'") == 2
    assert source.calls == []


def test_last_fold_without_selection_record_is_an_input_error(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    (ws.directory / "search" / "standard" / "selection_f1.json").unlink()
    with pytest.raises(tc.ChartInputError, match="fold 1"):
        build(ws)
    assert not ws.chart.exists()


# --- 研究の画面へ戻るリンク（D30 実装 PR 2） ------------------------------------------------------

#: 図のページ（`runs/experiments/<実験>/v<版>/charts/index.html`）から研究の画面
#: （`runs/viewer/index.html`）のその版の「結果」への相対のリンク。
BACK_TO_VIEWER = f"../../../../viewer/index.html#{NAME}/{VERSION}/results"


def test_chart_page_links_back_to_the_viewer_at_top_and_bottom(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    _, page = build(ws)
    link = (
        f"<nav class='back'><a href='{BACK_TO_VIEWER}' target='_top' data-back>"
        "← 研究の画面へ戻る</a></nav>"
    )
    assert page.count(link) == 2
    assert f"<body>\n{link}\n<h1>" in page  # 上
    assert page.rstrip().endswith(f"{link}\n</body>\n</html>")  # 下
    # リンクの行き先は、図のページのフォルダから見て研究の画面の既定の置き場に当たる。
    target = (ws.chart.parent / BACK_TO_VIEWER.split("#", 1)[0]).resolve()
    assert target == (tmp_path / "runs" / "viewer" / "index.html").resolve()


def _page_script(page: str) -> str:
    scripts: list[str] = re.findall(r"<script>(.*?)</script>", page, re.S)
    assert len(scripts) == 1, "スクリプトは戻るためのもの 1 つだけ"
    return scripts[0]


def test_u5_back_link_closes_a_new_window_like_the_readback_page(tmp_path: Path) -> None:
    """受入テスト U5（D30 の仮置き 37）: 別窓ではタブを閉じ、閉じられなければ研究の画面へ移る。

    スクリプトは読み戻しのページ（実装 PR 8）と同じもの。外部へ通信しない。
    """
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    _, page = build(ws)
    script = _page_script(page)

    def code(text: str) -> list[str]:
        return [line for line in text.strip().splitlines() if not line.startswith("//")]

    assert code(script) == code(_page_script(readback._PAGE))
    assert "window.close()" in script and "window.history.length > 1" in script
    assert "a[data-back]" in script and "window.top !== window.self" in script
    for network in ("fetch", "XMLHttpRequest", "http:", "https:", "import(", "src="):
        assert network not in script
    # 図のページに外部への参照が無い（SVG の名前空間の宣言は通信ではないので図のページには無い）。
    assert "http" not in page
    # 同じ入力から同じバイト列（スクリプトを足しても保つ）。
    _, again = build(ws)
    assert page == again


@pytest.mark.skipif(shutil.which("node") is None, reason="node が無い")
def test_u5_back_script_parses(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    _, page = build(ws)
    path = tmp_path / "back.js"
    path.write_text(_page_script(page), encoding="utf-8")
    node = shutil.which("node")
    assert node is not None
    result = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_back_link_follows_the_output_place(tmp_path: Path) -> None:
    out = tmp_path / "elsewhere" / "chart.html"
    href = tc.viewer_href(tmp_path, out, "c_h20261120_dual_ema_gbpusd", 3)
    assert href == "../runs/viewer/index.html#c_h20261120_dual_ema_gbpusd/3/results"


def test_render_without_back_link_has_no_navigation() -> None:
    assert "<nav class='back'>" not in tc.render_empty("x 版 1", "文")
    assert "__BACK__" not in tc.render_empty("x 版 1", "文")


# --- T10: 長い取引の中略 ----------------------------------------------------------------------


def test_t10_plan_window_two_and_three_segments() -> None:
    # 合図から Exit まで 400 本・Entry は合図の直後 → 2 つの区切り。
    two = tc.plan_window(2000, 500, 502, 900)
    assert two.segments == ((460, 522), (880, 910))
    assert two.count <= tc.MAX_BARS
    # 合図から Entry までも長い → 3 つの区切り。
    three = tc.plan_window(2000, 500, 800, 1100)
    assert three.segments == ((460, 520), (780, 820), (1080, 1110))
    assert three.count <= tc.MAX_BARS
    # 重なる区切りはつなぐ。
    merged = tc.plan_window(2000, 500, 530, 840)
    assert merged.segments == ((460, 550), (820, 850))


def test_t10_long_trade_keeps_all_arrows_and_marks_gap(tmp_path: Path) -> None:
    ws = workspace(tmp_path, count=1200, run_end=1200)
    ws.write_records()
    specs = (
        TradeSpec(1, "WIN", "7777.25", 100, 102, 500),
        TradeSpec(2, "LOSS", "-3333.25", 600, 900, 1100),
    )
    ws.write_trades(specs)
    _, page = build(ws)
    win, loss = scene_html(page, "win"), scene_html(page, "loss")
    for section, (signal, entry, exit_) in ((win, (100, 102, 500)), (loss, (600, 900, 1100))):
        assert candle_count(section) <= tc.MAX_BARS
        assert mark_bar(section, "signal") == signal
        assert mark_bar(section, "entry") == entry
        assert mark_bar(section, "exit") == exit_
    assert win.count("<g class='gap'>") == 1 and loss.count("<g class='gap'>") == 2
    omitted = ws.bars[123].start.strftime("%Y-%m-%d %H:%M")
    assert f"中略 357 本: {omitted} UTC" in win  # 123〜479 の 357 本を省く


# --- そのほか ---------------------------------------------------------------------------------


def test_signal_series_is_the_shortest_timeframe_of_the_trigger_component() -> None:
    strategy = {
        "components": [
            {
                "instance_id": "trig",
                "inputs": {
                    "a": ["market:USDJPY/1h/bid:CLOSE"],
                    "b": ["market:USDJPY/15m/bid:CLOSE"],
                },
                "triggers": [{"when": "bar_close", "series": "USDJPY/1h/bid"}],
            }
        ],
        "roles": {"trigger": "trig.opportunity"},
    }
    assert tc.signal_series(strategy) == "USDJPY/15m/bid"


def test_signal_series_follows_upstream_when_trigger_has_no_bars() -> None:
    strategy = {
        "components": [
            {"instance_id": "trig", "inputs": {"c": ["output:cond.condition"]}, "triggers": []},
            {
                "instance_id": "cond",
                "inputs": {"x": ["market:EURUSD/4h_ny17/bid:CLOSE"]},
                "triggers": [{"when": "bar_close", "series": "EURUSD/4h_ny17/bid"}],
            },
        ],
        "roles": {"trigger": "trig.opportunity"},
    }
    assert tc.signal_series(strategy) == "EURUSD/4h_ny17/bid"
    with pytest.raises(tc.ChartInputError):
        tc.signal_series({"components": [], "roles": {}})


def test_same_inputs_give_the_same_bytes(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    _, first = build(ws)
    _, second = build(ws)
    assert first == second


def test_pips_and_holding_text() -> None:
    trade = _trade(1, "WIN", "1")
    assert tc.pips_text(trade) == "+100.0 pips"
    assert tc.holding_text(timedelta(days=1, hours=2, minutes=5)) == "1 日 2 時間 5 分"


def test_svg_is_well_formed_xml(tmp_path: Path) -> None:
    ws = workspace(tmp_path, count=1200, run_end=1200)
    ws.write_records()
    ws.write_trades((TradeSpec(1, "WIN", "7777.25", 600, 900, 1100),))
    _, page = build(ws)
    svgs = re.findall(r"<svg.*?</svg>", page, re.S)
    assert len(svgs) == 1
    for svg in svgs:
        ElementTree.fromstring(svg)


# --- 規則の文（読み戻しの Entry の条件・Exit の条件。D30 §5.4 の 5・7、試験 R7） --------------

CARD_ID = "h-20200106-synthetic-cross"
#: カードの識別子と通貨から作る実験の名前（`experiment_id_of`）。
CARD_EXPERIMENT = "c_h20200106_synthetic_cross_usdjpy"
#: 人工の規則の文（作り物。図には出てはいけない。R7）。
CARD_RULE = "人工の規則の印 RULE-TEXT-NOT-SHOWN: 短い移動平均が長い移動平均を上に抜けたら買う。"


def _card_text(symbol: str = SYMBOL, rule: str = CARD_RULE) -> str:
    """人工のカード（試験の既定のカードの識別子・通貨・規則の文を差し替えたもの）。"""
    data = card_data(symbol=symbol, title="synthetic-cross", created_at="2020-01-06T00:00:00Z")
    data["rule"] = rule
    return card_bytes(data).decode("utf-8")


def _readback_conditions(card: str) -> Any:
    """同じカードの読み戻しの章 1 の「Entry の条件」「Exit の条件」。"""
    return readback.build(card.encode("utf-8")).text.conditions


def card_workspace(
    tmp_path: Path,
    *,
    place: str | None = "done",
    card: str | None = None,
    stored: str | None = None,
) -> Workspace:
    """カードから作った実験の人工の版。`card` が実験を作ったときの中身、`stored` が今の中身。"""
    created = (card or _card_text()).encode("utf-8")
    header = "# " + header_line(CARD_ID, hashlib.sha256(created).hexdigest(), _hex("9"))
    if place is not None:
        path = tmp_path / "research" / "hypotheses" / place / f"{CARD_ID}.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(created if stored is None else stored.encode("utf-8"))
    ws = workspace(
        tmp_path,
        name=CARD_EXPERIMENT,
        experiment_text=header + "\n# 人工の生成物の説明。\n\nschema_version: 2\n",
    )
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    return ws


def rule_section(page: str) -> str:
    match = re.search(r"<section class='strategy-rule'.*?</section>", page, re.S)
    assert match, "規則の文の欄が無い"
    return match.group(0)


@pytest.mark.parametrize("place", ["queue", "taken", "done"])
def test_rule_comes_from_the_card_that_made_the_experiment(tmp_path: Path, place: str) -> None:
    ws = card_workspace(tmp_path, place=place)
    _, page = build(ws)
    section = rule_section(page)
    assert "<h3>Entry の条件</h3>" in section and "<h3>Exit の条件</h3>" in section
    assert f"<code>{CARD_ID}</code>" in section
    assert f"<code>research/hypotheses/{place}/</code>" in section
    assert "版 1 のときの文" not in section  # 版 1 には改善の注記を付けない


def test_r7_rule_section_shows_the_readback_conditions_not_the_card_rule(tmp_path: Path) -> None:
    """受入テスト R7: 規則の欄は読み戻しの機械の文「Entry の条件」「Exit の条件」そのもの。

    カードの `rule` の写しと仮の注記（`data-provisional`）が無い。PR 1 の試験
    `test_rule_section_stays_provisional_until_readback` をこの試験に置き換えた（D30 §9）。
    """
    ws = card_workspace(tmp_path)
    _, page = build(ws)
    section = rule_section(page)
    conditions = _readback_conditions(_card_text())
    assert conditions.entry and conditions.exit
    for heading, lines in (("Entry の条件", conditions.entry), ("Exit の条件", conditions.exit)):
        table = section.split(f"<h3>{heading}</h3>", 1)[1].split("</table>", 1)[0]
        for line in lines:
            # 読み戻しと同じ文・同じ言い換えを、そのままの順で出す（図の側で作り足さない）。
            assert f"<th>{html.escape(line.label)}</th><td>{html.escape(line.text)}" in table
            for alternative in line.alternatives:
                assert html.escape(alternative) in table
        assert table.count("<tr ") == len(lines)
    assert "RULE-TEXT-NOT-SHOWN" not in page  # カードの rule を写さない
    assert "data-provisional" not in page
    assert "（仮）" not in section and "仮の欄" not in section
    assert "AI は書いて" in section


def test_readback_and_chart_use_the_same_condition_function() -> None:
    card = _card_text().encode("utf-8")
    parsed = readback.build(card).card
    assert readback.card_conditions(parsed).entry == readback.build(card).text.conditions.entry
    assert readback.card_conditions(parsed).exit == readback.build(card).text.conditions.exit


@pytest.mark.parametrize(
    ("experiment_text", "reason"),
    [
        (None, "記録票に実験設定の全文が無い"),
        (
            "# 手で書いた実験設定（人工）。\nschema_version: 2\n",
            "この実験はカードから作られていない（カードより前の実験か、手で書いた実験設定）",
        ),
    ],
)
def test_experiment_without_a_card_says_there_is_no_rule(
    tmp_path: Path, experiment_text: str | None, reason: str
) -> None:
    ws = workspace(tmp_path, experiment_text=experiment_text)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    result, page = build(ws)
    assert result.code == tc.EXIT_OK and result.scenes == 2
    section = rule_section(page)
    assert f"<p class='missing'>規則の文が無い: {reason}。</p>" in section
    assert "Entry の条件" not in section and "data-provisional" not in section


def test_missing_or_changed_card_gives_no_rule(tmp_path: Path) -> None:
    missing = card_workspace(tmp_path / "missing", place=None)
    _, page = build(missing)
    assert "が置き場（research/hypotheses の queue・taken・done）に無い" in rule_section(page)
    # 実験を作った後に中身が変わったカードの文は写さない。
    other = "人工の別の規則: 売る。"
    changed = card_workspace(tmp_path / "changed", stored=_card_text(rule=other))
    _, page = build(changed)
    section = rule_section(page)
    assert "実験を作ったときの中身と違う" in section
    assert other not in page and "Entry の条件" not in section
    # 実験を作ったときの中身のまま、カードの書式に合わないファイルからは文を作らない。
    broken = "schema_version: 1\nid: x\n"
    unreadable = card_workspace(tmp_path / "broken", card=broken)
    _, page = build(unreadable)
    section = rule_section(page)
    assert "カードの書式に合わない（読み戻しを作れない）" in section
    assert "Entry の条件" not in section


def test_card_of_another_experiment_gives_no_rule(tmp_path: Path) -> None:
    ws = card_workspace(tmp_path, card=_card_text(symbol="GBPUSD"))
    _, page = build(ws)
    section = rule_section(page)
    assert "識別子と通貨が、この実験の名前と合わない" in section
    assert "Entry の条件" not in section


def test_rule_of_an_improved_version_is_marked_as_version_one_text() -> None:
    rule = tc.RuleText(_readback_conditions(_card_text()), None, CARD_ID, "done")
    improved = tc.rule_html(rule, 2)
    assert "カード（版 1 の戦略）から作った文で、その後の変更を反映していない" in improved
    assert "版 1 の戦略" not in tc.rule_html(rule, 1)


# --- 場面の説明と決済の理由（D30 v0.4 §5.4 の 5） ---------------------------------------------


@pytest.mark.parametrize(
    ("cause", "text"),
    [
        ("STOP_LOSS", "損切りに到達"),
        ("TAKE_PROFIT", "利確に到達"),
        ("STRATEGY_EXIT", "戦略の出口の部品が決済を指示"),
        ("EMERGENCY", "約定の直後の緊急決済（約定のずれが許容を超えた）"),
        ("SOMETHING_NEW", "SOMETHING_NEW"),  # 表に無い値は値のまま（推測の訳を付けない）
        (None, "決済の理由の記録なし"),
    ],
)
def test_close_cause_text(cause: str | None, text: str) -> None:
    assert tc.close_cause_text(cause) == text


def test_every_close_cause_of_the_engine_has_a_text() -> None:
    from odyssey_fx.backtest.domain.orders import CloseCause

    assert set(tc.CLOSE_CAUSE_TEXTS) == {cause.value for cause in CloseCause}


def test_story_reads_signal_entry_exit_in_order(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    specs = (
        TradeSpec(1, "WIN", "7777.25", 150, 151, 160, "TAKE_PROFIT"),
        TradeSpec(2, "LOSS", "-3333.25", 300, 301, 309, "STOP_LOSS"),
    )
    ws.write_trades(specs)
    _, page = build(ws)
    for kind, spec, cause in (("win", specs[0], "利確に到達"), ("loss", specs[1], "損切りに到達")):
        section = scene_html(page, kind)
        story = re.search(r"<ol class='story'>(.*?)</ol>", section, re.S)
        assert story
        items = re.findall(r"<li><b>(.*?)</b> (.*?)</li>", story.group(1))
        assert [name for name, _ in items] == ["合図", "Entry", "Exit"]
        entry = ws.bars[spec.entry].open
        assert ws.bars[spec.signal].end.strftime("%Y-%m-%d %H:%M UTC") in items[0][1]
        assert f"合図の足の終値 {tc._price_text(ws.bars[spec.signal].close)}" in items[0][1]
        assert f"{tc._price_text(entry)} で買い。" in items[1][1]
        assert items[2][1].endswith(f"で決済。理由: {cause}。")
        assert f">Exit（{cause}）</text>" in section
        # 合図・Entry・Exit は説明に出すので、表には重ねない。
        assert "<th>合図</th>" not in section and "<th>Entry</th>" not in section


def test_unknown_close_cause_is_shown_as_is(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades((TradeSpec(1, "WIN", "7777.25", 150, 151, 160, "SOMETHING_NEW"),))
    _, page = build(ws)
    assert "理由: SOMETHING_NEW。" in scene_html(page, "win")


# --- 条件の指標と足の名前（D30 v0.5 §5.4 の 8・9。人間の 2026-12-01 18:44 の感想） -------------

#: 値幅の平均（ATR。価格と目盛りの違う指標）を持つ人工の戦略。
STRATEGY_ATR = STRATEGY.replace(
    "roles:\n",
    """  - instance_id: "h1_atr"
    component: "atr"
    component_version: 1
    inputs:
      closes: ["market:USDJPY/1h/bid:CLOSE"]
      highs: ["market:USDJPY/1h/bid:HIGH"]
      lows: ["market:USDJPY/1h/bid:LOW"]
    parameters:
      period: {type: "INT", value: 14}
      window_bars: {type: "INT", value: 28}
    triggers:
      - {name: "h1", when: "bar_close", series: "USDJPY/1h/bid"}
roles:
""",
)

#: 人間の口のカードと同じ形の配線（日足の EMA で局面、1時間足で合図、15分足で確かめ）の人工の
#: 戦略。カタログに無い部品を 1 つ混ぜる。
STRATEGY_LAYERED = {
    "components": [
        {
            "instance_id": "daily_ema",
            "component": "ema",
            "component_version": 2,
            "inputs": {"prices": ["market:USDJPY/1d_ny17/bid:CLOSE"]},
            "parameters": {"period": {"type": "INT", "value": 20}},
            "triggers": [{"when": "bar_close", "series": "USDJPY/1d_ny17/bid"}],
        },
        {
            "instance_id": "daily_above",
            "component": "price_compare",
            "component_version": 2,
            "inputs": {
                "left": ["market:USDJPY/1d_ny17/bid:CLOSE"],
                "right": ["output:daily_ema.value"],
            },
            "triggers": [{"when": "bar_close", "series": "USDJPY/1d_ny17/bid"}],
        },
        {
            "instance_id": "h1_ema",
            "component": "ema",
            "component_version": 1,
            "inputs": {"prices": ["market:USDJPY/1h/bid:CLOSE"]},
            "parameters": {"period": {"type": "INT", "value": 20}},
            "triggers": [{"when": "bar_close", "series": "USDJPY/1h/bid"}],
        },
        {
            "instance_id": "entry_trigger",
            "component": "breakout_trigger",
            "component_version": 1,
            "inputs": {
                "price": ["output:h1_ema.value"],
                "level": ["market:USDJPY/1h/bid:CLOSE"],
            },
            "triggers": [{"when": "bar_close", "series": "USDJPY/1h/bid"}],
        },
        {
            "instance_id": "m15_ema",
            "component": "ema",
            "component_version": 1,
            "inputs": {"prices": ["market:USDJPY/15m/bid:CLOSE"]},
            "parameters": {"period": {"type": "INT", "value": 20}},
            "triggers": [{"when": "bar_close", "series": "USDJPY/15m/bid"}],
        },
        {
            "instance_id": "stop_level",
            "component": "extreme_price",
            "component_version": 1,
            "inputs": {"prices": ["market:USDJPY/1h/bid:LOW"]},
            "parameters": {"lookback": {"value": 20}, "mode": {"value": "MIN"}},
            "triggers": [{"when": "bar_close", "series": "USDJPY/1h/bid"}],
        },
        {
            "instance_id": "h1_atr",
            "component": "atr",
            "component_version": 1,
            "inputs": {"closes": ["market:USDJPY/1h/bid:CLOSE"]},
            "parameters": {"period": {"type": "INT", "value": 14}},
            "triggers": [{"when": "bar_close", "series": "USDJPY/1h/bid"}],
        },
        {
            "instance_id": "mystery",
            "component": "mystery_feature",
            "component_version": 1,
            "triggers": [{"when": "bar_close", "series": "USDJPY/1h/bid"}],
        },
        {
            "instance_id": "take_profit",
            "component": "fixed_rr_take_profit",
            "component_version": 1,
            "triggers": [{"when": "runtime_event", "event": "POSITION_OPENED"}],
        },
    ],
    "roles": {"trigger": "entry_trigger.opportunity", "exit": "take_profit.action"},
}


def test_condition_indicators_are_picked_from_the_declaration_and_catalog() -> None:
    picked = tc.indicator_lines(STRATEGY_LAYERED, "1h", {("h1_ema", "period"): 50})
    assert [
        (line.instance_id, line.output_name, line.timeframe, line.stepped, line.panel)
        for line in picked.lines
    ] == [
        ("daily_ema", "value", "1d_ny17", True, tc.PANEL_PRICE),  # 上の時間足 → 階段
        ("h1_ema", "value", "1h", False, tc.PANEL_PRICE),
        ("m15_ema", "value", "15m", False, tc.PANEL_PRICE),  # 図より短い時間足は階段にしない
        ("stop_level", "level", "1h", False, tc.PANEL_PRICE),
        ("h1_atr", "value", "1h", False, tc.PANEL_LOWER),  # 目盛りの違う指標 → 下の図
    ]
    # 条件の真偽（price_compare）・合図・利確は指標ではないので線にしない。
    assert [line.label for line in picked.lines] == [
        "移動平均線 EMA（日足・期間 20）",
        "移動平均線 EMA（1時間足・期間 50）",
        "移動平均線 EMA（15分足・期間 20）",
        "直近 20 本の安値（1時間足）",
        "値幅の平均 ATR（1時間足・期間 14）",
    ]
    assert picked.not_drawn == ("mystery（mystery_feature 版 1）: 部品のカタログに無い",)


def test_component_outside_the_catalog_is_named_on_the_page(tmp_path: Path) -> None:
    strategy = STRATEGY.replace(
        "roles:\n",
        """  - instance_id: "mystery"
    component: "mystery_feature"
    component_version: 1
    triggers:
      - {name: "h1", when: "bar_close", series: "USDJPY/1h/bid"}
roles:
""",
    )
    ws = workspace(tmp_path, strategy=strategy)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    _, page = build(ws)
    section = re.search(r"<section class='not-drawn'>.*?</section>", page, re.S)
    assert section and "図に出していない条件の指標" in section.group(0)
    assert "mystery（mystery_feature 版 1）: 部品のカタログに無い" in section.group(0)
    # カタログにある指標は今までどおり描く。
    assert "data-line='d1_ema.value'" in scene_html(page, "win")


def test_page_without_unknown_indicators_has_no_not_drawn_section(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    _, page = build(ws)
    assert "<section class='not-drawn'>" not in page


def test_output_value_reads_the_payload_the_recorder_writes() -> None:
    start, end = BASE, BASE + HOUR
    assert tc.output_value(
        observed_payload(Decimal("100.125"), "USDJPY/1h/bid", start, end)
    ) == Decimal("100.125")
    assert tc.output_value(
        observed_payload(Decimal("0.35"), "USDJPY/1h/bid", start, end, offset=True)
    ) == Decimal("0.35")
    assert tc.output_value("150.5") == Decimal("150.5")  # 包まれていない十進
    for broken in ("", "not a number", "NaN", '{"value": {"value": "x"}}', "[1, 2]"):
        assert tc.output_value(broken) is None


def test_unreadable_payload_is_noted_instead_of_silently_dropped(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    path = ws.run_dir / "OUTPUTS.parquet"
    frame = pl.read_parquet(path).with_columns(
        pl.when(pl.col("producer_instance_id") == "h1_ema")
        .then(pl.lit("{broken"))
        .otherwise(pl.col("payload"))
        .alias("payload")
    )
    frame.write_parquet(path)
    _, page = build(ws)
    win = scene_html(page, "win")
    assert (
        "移動平均線 EMA（1時間足・期間 30） は、記録の出力を数として読めないので描かない。" in win
    )
    assert "data-line='h1_ema.value'" not in win and "data-line='d1_ema.value'" in win


def test_partly_unreadable_payload_is_noted_while_the_line_is_drawn(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    path = ws.run_dir / "OUTPUTS.parquet"
    # 1 時間足の EMA の出力のうち 3 件（足 0〜2 の分）だけを読めない形にする。
    frame = pl.read_parquet(path).with_row_index("row")
    broken = frame.filter(pl.col("producer_instance_id") == "h1_ema")["row"].head(3)
    frame = frame.with_columns(
        pl.when(pl.col("row").is_in(broken.to_list()))
        .then(pl.lit("{broken"))
        .otherwise(pl.col("payload"))
        .alias("payload")
    ).drop("row")
    frame.write_parquet(path)
    _, page = build(ws)
    win = scene_html(page, "win")
    assert "data-line='h1_ema.value'" in win  # 読める値で線は描く
    assert (
        "移動平均線 EMA（1時間足・期間 30） は、記録の出力のうち 3 件を数として読めないので、"
        "その値を飛ばして描いた。" in win
    )


def test_higher_timeframe_step_starts_when_that_bar_is_confirmed() -> None:
    bars = make_bars(30)
    line = tc.LineSpec("d1", "value", "日足", "1d_ny17", stepped=True)
    same = tc.LineSpec("h1", "value", "1時間足", "1h", stepped=False)
    # 日足の値は足 23 の終わり（= 足 24 の始め）に確定した。
    series = [
        tc.LinePoint(bars[0].start, Decimal("1")),
        tc.LinePoint(bars[23].end, Decimal("2")),
    ]
    assert tc.line_value(line, series, bars[23]) == Decimal("1")  # 確定より前の足には描かない
    assert tc.line_value(line, series, bars[24]) == Decimal("2")
    assert tc.line_value(line, series, bars[29]) == Decimal("2")  # 次の確定まで同じ値
    # 同じ時間足の線は、ローソク足と同じくその足の終わりの値。
    assert tc.line_value(same, series, bars[23]) == Decimal("2")


def test_higher_timeframe_step_in_the_chart_does_not_look_ahead(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    _, page = build(ws)
    win = scene_html(page, "win")
    d1 = re.search(r"data-line='d1_ema.value' points='([^']*)'", win)
    assert d1
    # 勝ちの場面の窓は足 110〜170（合図 150 の 40 本前から Exit 160 の 10 本後）。日足の値は
    # 足 119・143・167 の終わりに確定するので、段は足 120・144・168（窓の 10・34・58 本目）で
    # 変わる。
    levels = [point.split(",")[1] for point in d1.group(1).split()[::2]]
    assert len(levels) == 61
    changes = [index for index in range(1, len(levels)) if levels[index] != levels[index - 1]]
    assert changes == [10, 34, 58]
    assert "確定より前の足には描かない（先の値を使わない）。" in win


def test_indicator_on_another_scale_goes_to_the_lower_panel(tmp_path: Path) -> None:
    ws = workspace(tmp_path, strategy=STRATEGY_ATR, atr="h1_atr")
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    _, page = build(ws)
    win = scene_html(page, "win")
    sub = re.search(r"<g class='sub' data-sub='h1_atr.value'>.*?</g>", win, re.S)
    assert sub, "下の小さな図が無い"
    assert "data-line='h1_atr.value'" in sub.group(0) and "data-panel='lower'" in sub.group(0)
    assert win.count("data-line='h1_atr.value'") == 1  # 価格の図には重ねない
    assert "data-line='h1_ema.value'" not in sub.group(0)
    assert "値幅の平均 ATR（1時間足・期間 14）（線、下の図）" in win
    # 価格の図の縦の目盛りは値幅の平均の値（0.3 前後）に引きずられない。
    price_ticks = [
        float(value)
        for value in re.findall(r"<text class='axis' x='[\d.]+' y='[\d.]+'>([\d.]+)</text>", win)
    ]
    assert min(price_ticks) < 1 and max(price_ticks) > 99  # 下の図の目盛りと価格の目盛りがある
    assert not any(1 < tick < 99 for tick in price_ticks)
    svg = re.search(r"<svg.*?</svg>", win, re.S)
    assert svg
    ElementTree.fromstring(svg.group(0))


def test_timeframe_names_use_arabic_numerals() -> None:
    assert tc.timeframe_name("15m") == "15分足"
    assert tc.timeframe_name("1h") == "1時間足"
    assert tc.timeframe_name("4h_ny17") == "4時間足"
    kanji = re.compile("[〇一二三四五六七八九十百千]")
    for name in tc._TIMEFRAME_NAMES.values():
        assert not kanji.search(name) and " " not in name


def test_rule_section_uses_arabic_timeframe_names(tmp_path: Path) -> None:
    """規則の欄の足の名前も算用数字（読み戻しの訳。カードの rule の漢数字はもう写さない）。"""
    ws = card_workspace(tmp_path, card=_card_text(rule="人工の規則: 十五分足と一時間足で買う。"))
    _, page = build(ws)
    section = rule_section(page)
    assert "1 時間足" in section or "1時間足" in section
    assert not re.search("[〇一二三四五六七八九十百千](分足|時間足)", section)


# --- 見た目: ローソク足を最も目立たせ、指標の線は薄くする（D30 §5.4 の 10） -----------------


def _css_rule(selector: str) -> dict[str, str]:
    """`_PAGE` の CSS から、選択子がちょうど `selector` の宣言を読む。"""
    match = re.search(rf"(?m)^{re.escape(selector)} \{{([^}}]*)\}}", tc._PAGE)
    assert match, f"CSS の規則 {selector} が無い"
    pairs = (item.split(":", 1) for item in match.group(1).split(";") if item.strip())
    return {name.strip(): value.strip() for name, value in pairs}


def _scheme_vars(block: str) -> dict[str, str]:
    return dict(re.findall(r"--([\w-]+):\s*([^;]+);", block))


def test_indicator_lines_are_thinner_and_fainter_than_candles() -> None:
    line = _css_rule("svg .line")
    wick = _css_rule("svg .candle line")
    body = _css_rule("svg .candle rect")
    assert float(line["stroke-width"]) < float(wick["stroke-width"])
    assert float(line["stroke-opacity"]) < 1
    assert float(wick["stroke-opacity"]) == 1
    assert float(body["fill-opacity"]) == 1 and float(body["stroke-opacity"]) == 1
    # 陽線も陰線も塗る（中抜きにしない）。
    assert _css_rule("svg .candle.up line, svg .candle.up rect")["fill"] == "var(--up)"
    assert _css_rule("svg .candle.down line, svg .candle.down rect")["fill"] == "var(--down)"
    # 薄くしても見分けられるように、線の種類も変える（色相に加えて）。
    assert "stroke-dasharray" not in _css_rule("svg .candle line")
    dashes = {css: _css_rule(f"svg .{css}").get("stroke-dasharray") for css in ("l3", "l4")}
    assert len({value for value in dashes.values() if value}) == 2


def test_light_and_dark_schemes_define_the_same_chart_colors() -> None:
    light = _scheme_vars(tc._PAGE[tc._PAGE.index(":root {") : tc._PAGE.index("@media")])
    dark_start = tc._PAGE.index(':root:not([data-theme="light"])')
    dark = _scheme_vars(tc._PAGE[dark_start : tc._PAGE.index("}", dark_start)])
    names = {"up", "down", "l0", "l1", "l2", "l3", "l4", "mark", "signal", "stop", "tp"}
    assert names <= light.keys() and names <= dark.keys()
    # 線の色はどれも違う（色相で見分ける）。
    for scheme in (light, dark):
        assert len({scheme[f"l{number}"] for number in range(5)}) == 5


def test_layer_order_lines_then_candles_then_levels_then_marks(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    _, page = build(ws)
    for kind in ("win", "loss"):
        section = scene_html(page, kind)
        price_lines = [m.start() for m in re.finditer(r"<polyline class='line ", section)]
        candles = [m.start() for m in re.finditer(r"<g class='candle ", section)]
        levels = [m.start() for m in re.finditer(r"<polyline class='level ", section)]
        marks = [m.start() for m in re.finditer(r"<g class='mark ", section)]
        assert price_lines and candles and levels and marks
        assert max(price_lines) < min(candles)  # 指標の線はローソク足の下
        assert max(candles) < min(levels) and max(levels) < min(marks)  # 矢印と印が最も上


# --- 縮小の図のファイル（受入テスト U4。D30-11 (a)、仮置き 41。D30 実装 PR 9） ---------------

_STANDALONE_OPEN = re.compile(
    r"^<svg xmlns='http://www\.w3\.org/2000/svg' width='\d+' height='\d+' "
)


def thumbnail(ws: Workspace, kind: str) -> Path:
    return ws.chart.parent / f"{kind}.svg"


def bare_svg(text: str) -> str:
    """縮小の図から、単体のファイルにするために足したもの（名前空間・大きさ・CSS）を除く。"""
    opened = _STANDALONE_OPEN.sub("<svg ", text, count=1)
    return re.sub(r"<style>.*?</style>", "", opened, count=1, flags=re.S).rstrip("\n")


def page_svg(page: str, kind: str) -> str:
    match = re.search(r"<svg.*?</svg>", scene_html(page, kind), re.S)
    assert match, f"場面 {kind} に図が無い"
    return match.group(0)


def test_u4_thumbnails_are_the_same_pictures_as_the_page(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    result, page = build(ws)
    assert result.code == tc.EXIT_OK and result.scenes == 2
    for kind in ("win", "loss"):
        text = thumbnail(ws, kind).read_text(encoding="utf-8")
        # 単体の SVG として読める（研究の画面が <img> で載せる）。
        root = ElementTree.fromstring(text)
        assert root.tag == "{http://www.w3.org/2000/svg}svg"
        # 絵は図のページの同じ場面と同じ: 開きのタグの名前空間と大きさ、中の CSS を除けば一致する。
        assert _STANDALONE_OPEN.match(text)
        width, height = root.get("width"), root.get("height")
        assert root.get("viewBox") == f"0 0 {width} {height}"
        assert bare_svg(text) == page_svg(page, kind)
        # 色と線の太さはファイルの中に持つ（明るい配色と暗い配色。図のページと同じ規則）。
        style = re.search(r"<style><!\[CDATA\[(.*?)\]\]></style>", text, re.S)
        assert style and tc._COLORS in style.group(1) and tc._SVG_CSS in style.group(1)
        assert tc._COLORS in tc._PAGE and tc._SVG_CSS in tc._PAGE
        assert "prefers-color-scheme: dark" in style.group(1)
        # 外のものを読まない（スクリプト・外部の参照が無い。矢じりは中の印 `url(#…)`）。
        for forbidden in ("<script", "href", "<image", "@import", "https:"):
            assert forbidden not in text
        assert text.count("http://") == 1  # 名前空間の宣言だけ
        # 金額は縮小の図にも出ない。
        for secret in SECRET_PROFITS:
            assert secret not in text


def test_u4_thumbnails_keep_candles_strong_and_indicator_lines_faint(tmp_path: Path) -> None:
    """人間の好み（D30 §5.4 の 10）は縮小の図でも同じ: 重ね順と、線の薄さの規則を中に持つ。"""
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    build(ws)
    text = thumbnail(ws, "win").read_text(encoding="utf-8")
    for rule in (
        "svg .line { fill: none; stroke-width: 1.1; stroke-opacity: 0.75; }",
        "svg .candle line { stroke-width: 1.4; stroke-opacity: 1; }",
        "svg .candle rect { stroke-width: 1; stroke-opacity: 1; fill-opacity: 1; }",
    ):
        assert rule in text
    lines = [m.start() for m in re.finditer(r"<polyline class='line ", text)]
    candles = [m.start() for m in re.finditer(r"<g class='candle ", text)]
    marks = [m.start() for m in re.finditer(r"<g class='mark ", text)]
    assert lines and candles and marks
    assert max(lines) < min(candles) and max(candles) < min(marks)


@pytest.mark.parametrize(
    ("specs", "written"),
    [
        (DEFAULT_TRADES[3:6], {"loss"}),
        (DEFAULT_TRADES[:3], {"win"}),
        ((DEFAULT_TRADES[6],), set()),
        ((), set()),
    ],
)
def test_u4_only_drawn_scenes_have_files_and_old_ones_are_removed(
    tmp_path: Path, specs: Sequence[TradeSpec], written: set[str]
) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    build(ws)
    assert thumbnail(ws, "win").is_file() and thumbnail(ws, "loss").is_file()
    # 同じ版の図を作り直したら、場面の無い方の古いファイルが残らない。
    ws.write_trades(specs)
    result, page = build(ws)
    assert result.code == tc.EXIT_OK
    assert {kind for kind in ("win", "loss") if thumbnail(ws, kind).exists()} == written
    for kind in written:
        assert bare_svg(thumbnail(ws, kind).read_text(encoding="utf-8")) == page_svg(page, kind)


@pytest.mark.parametrize("svg", ["", "<svg class='chart'>", "<g>x</g>", "<svg viewBox='a'>x</svg>"])
def test_u4_unreadable_scene_svg_gives_no_thumbnail_instead_of_failing(svg: str) -> None:
    """縮小の図を作れない形なら縮小の図だけを諦める（図のページ全体を落とさない）。"""
    assert tc.standalone_svg(svg) is None


def test_u4_scene_without_a_drawn_chart_has_no_file(tmp_path: Path) -> None:
    """Entry と Exit の足が選定区間の足に無い場面は図を描かないので、縮小の図も書かない。"""
    ws = workspace(tmp_path, run_start=100, run_end=400)
    ws.write_records()
    ws.write_trades(
        (
            TradeSpec(1, "WIN", "7777.25", 40, 41, 50),
            TradeSpec(2, "LOSS", "-3333.25", 250, 251, 255),
        )
    )
    thumbnail(ws, "win").parent.mkdir(parents=True, exist_ok=True)
    thumbnail(ws, "win").write_text("前に作った縮小の図", encoding="utf-8")
    _, page = build(ws)
    assert "Entry か Exit の足が選定区間の足の中に無いので、図を描かない。" in scene_html(
        page, "win"
    )
    assert not thumbnail(ws, "win").exists()
    assert thumbnail(ws, "loss").is_file()


def test_u4_no_selected_trial_removes_old_thumbnails(tmp_path: Path) -> None:
    ws = workspace(tmp_path, selected=None)
    ws.write_records()
    charts = ws.chart.parent
    charts.mkdir(parents=True, exist_ok=True)
    for kind in ("win", "loss"):
        (charts / f"{kind}.svg").write_text("前の図", encoding="utf-8")
    result, page = build(ws)
    assert result.code == tc.EXIT_OK and "選ばれた試行が無いので図が無い" in page
    assert not thumbnail(ws, "win").exists() and not thumbnail(ws, "loss").exists()


def test_u4_writing_nothing_leaves_the_thumbnails_alone(tmp_path: Path) -> None:
    """何も書かない結末（2024 年にかかる・run のフォルダが無い）は縮小の図にも触れない。"""
    ws = workspace(tmp_path)
    ws.write_records(run_end_time=datetime(2024, 1, 1, 0, 1, tzinfo=UTC))
    ws.write_trades(DEFAULT_TRADES)
    charts = ws.chart.parent
    for kind in ("win", "loss"):
        (charts / f"{kind}.svg").parent.mkdir(parents=True, exist_ok=True)
        (charts / f"{kind}.svg").write_text(f"前の {kind}", encoding="utf-8")
    result, _ = build(ws)
    assert result.code == tc.EXIT_SEALED
    for path in sorted(ws.run_dir.rglob("*"), reverse=True):
        path.unlink() if path.is_file() else path.rmdir()
    ws.run_dir.rmdir()
    result, _ = build(ws)
    assert result.code == tc.EXIT_OK and result.written is None
    for kind in ("win", "loss"):
        assert (charts / f"{kind}.svg").read_text(encoding="utf-8") == f"前の {kind}"


def test_u4_partial_page_name_gives_partial_thumbnail_names(tmp_path: Path) -> None:
    """run の直後の段が渡す書きかけの名前（`index.html.tmp`）なら、縮小の図も書きかけの名前。"""
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES[:3])
    charts = ws.chart.parent
    charts.mkdir(parents=True, exist_ok=True)
    (charts / "loss.svg").write_text("前の負け", encoding="utf-8")
    (charts / "loss.svg.tmp").write_text("前の書きかけ", encoding="utf-8")
    partial = charts / "index.html.tmp"
    result = tc.build(ws.root, ws.name, VERSION, FakeBars(ws.bars), partial, repo_root=ws.root)
    assert result.code == tc.EXIT_OK
    assert sorted(path.name for path in charts.iterdir()) == [
        "index.html.tmp",
        "loss.svg",
        "win.svg.tmp",
    ]
    # 書きかけの名前のときは、置き換え（と古い場面の始末）は段の側が行う。
    assert (charts / "loss.svg").read_text(encoding="utf-8") == "前の負け"
    assert tc.thumbnail_path(partial, "WIN") == charts / "win.svg.tmp"
    assert tc.thumbnail_path(ws.chart, "LOSS") == charts / "loss.svg"


def test_u4_the_viewer_shows_the_thumbnails_the_tool_wrote(tmp_path: Path) -> None:
    """図の道具が書いたファイルを、研究の画面がそのままの名前で見つけ、ページの場面へつなぐ。"""
    ws = workspace(tmp_path, experiment_text=f"schema_version: 2\nid: {NAME}\nversion: {VERSION}\n")
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    _, page = build(ws)
    view = next(
        version
        for experiment in rv.collect(ws.root, ws.root)
        for version in experiment.versions
        if version.name == NAME
    )
    assert view.charts_file == ws.chart
    assert list(view.chart_thumbs) == [
        ("win", thumbnail(ws, "win")),
        ("loss", thumbnail(ws, "loss")),
    ]
    chapter = rv.charts_html(view)
    for kind in ("win", "loss"):
        assert f"index.html#{kind}'" in chapter and f"charts/{kind}.svg'" in chapter
        assert f"<section class='scene' id='{kind}'>" in page  # 押した先の場面がある
    assert [kind for kind, _ in rv.CHART_SCENES] == list(tc.SCENE_FILES.values())


# --- 図のページの順（受入テスト U6。D30 の仮置き 40。D30 実装 PR 9） --------------------------


def _positions(page: str, *needles: str) -> list[int]:
    found = [page.find(needle) for needle in needles]
    assert all(index >= 0 for index in found), dict(zip(needles, found, strict=True))
    return found


def test_u6_page_order_is_rule_win_loss_then_about(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    _, page = build(ws)
    order = _positions(
        page,
        "<h1>",
        "<section class='strategy-rule'>",
        "<section class='scene' id='win'>",
        "<section class='scene' id='loss'>",
        "<details class='about' id='about'><summary>この図について</summary>",
    )
    assert order == sorted(order)
    # 前置き（組・fold・試行・run・時間足）は閉じた「この図について」の中だけ。
    about = page[order[-1] :]
    assert "標準の組・最後の fold（fold 1）で選ばれた試行 1 の" in about
    assert page.count("標準の組・最後の fold") == 1
    assert "<details class='about' id='about' open" not in page
    # 「この図について」の後は下の戻るリンクだけ。
    assert re.search(r"</details>\n<nav class='back'>[^\n]*</nav>\n</body>", page)
    # 図に出していない指標が無ければ、案内の行も欄も無い。
    assert tc.NOT_DRAWN_NOTE not in page and "<section class='not-drawn'>" not in page


def test_u6_not_drawn_indicators_are_announced_under_the_rule(tmp_path: Path) -> None:
    strategy = STRATEGY.replace(
        "roles:\n",
        """  - instance_id: "mystery"
    component: "mystery_feature"
    component_version: 1
    triggers:
      - {name: "h1", when: "bar_close", series: "USDJPY/1h/bid"}
roles:
""",
    )
    ws = workspace(tmp_path, strategy=strategy)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES)
    _, page = build(ws)
    note = f"<p class='not-drawn-note'>{html.escape(tc.NOT_DRAWN_NOTE)}</p></section>"
    assert rule_section(page).endswith(note)
    order = _positions(
        page,
        "<section class='strategy-rule'>",
        "<section class='scene' id='loss'>",
        "<details class='about' id='about'>",
        "<section class='not-drawn'>",
    )
    assert order == sorted(order)
    assert page.count("mystery（mystery_feature 版 1）: 部品のカタログに無い") == 1


def test_u6_missing_outcome_is_stated_between_the_rule_and_the_scenes(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    ws.write_records()
    ws.write_trades(DEFAULT_TRADES[3:6])
    _, page = build(ws)
    order = _positions(
        page,
        "<section class='strategy-rule'>",
        "<p class='missing'>勝ちの取引が無い。</p>",
        "<section class='scene' id='loss'>",
        "<details class='about' id='about'>",
    )
    assert order == sorted(order)
